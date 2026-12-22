#!/usr/bin/env python3
"""Compare installed OS packages in a Docker image against a committed lockfile.

Supports Alpine (/lib/apk/db/installed), Debian/Ubuntu (/var/lib/dpkg/status),
and Arch Linux (/var/lib/pacman/local/*/desc). Reads package databases directly
from the image filesystem via `docker create` + `docker cp` (never executes code
inside the container).

Exit codes:
  0  package set matches the lockfile (or --dump succeeded, or --allow-no-pkg-db)
  1  drift detected between lockfile and image package set
  2  usage, I/O, malformed lockfile, or missing package database error
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

LOCK_LINE_RE = re.compile(r"^[A-Za-z0-9._+-]+=[A-Za-z0-9._:~+-]+$")
NOT_FOUND_MARKERS = (
    "could not find the file",
    "no such file or directory",
    "not found in container",
)


def _assert_regular_file(path: Path) -> None:
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"refusing non-regular package database file: {path}")


def _assert_real_dir(path: Path) -> None:
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"refusing non-regular package database directory: {path}")


def parse_apk_db(path: Path) -> list[str]:
    packages: set[str] = set()
    name = ""
    version = ""
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.startswith("P:"):
            name = raw[2:].strip()
        elif raw.startswith("V:"):
            version = raw[2:].strip()
        elif raw == "":
            if name and version:
                packages.add(f"{name}={version}")
            name = ""
            version = ""
    if name and version:
        packages.add(f"{name}={version}")
    return sorted(packages)


def parse_dpkg_status(path: Path) -> list[str]:
    packages: set[str] = set()
    name = ""
    version = ""
    installed = False
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.startswith("Package:"):
            name = raw.split(":", 1)[1].strip()
        elif raw.startswith("Version:"):
            version = raw.split(":", 1)[1].strip()
        elif raw.startswith("Status:"):
            installed = "installed" in raw.split(":", 1)[1].split()
        elif raw == "":
            if name and version and installed:
                packages.add(f"{name}={version}")
            name = ""
            version = ""
            installed = False
    if name and version and installed:
        packages.add(f"{name}={version}")
    return sorted(packages)


def parse_pacman_local(local_dir: Path) -> list[str]:
    packages: set[str] = set()
    for entry in sorted(local_dir.iterdir()):
        if entry.name == "ALPM_DB_VERSION":
            continue
        _assert_real_dir(entry)
        desc = entry / "desc"
        if not desc.exists() and not desc.is_symlink():
            continue
        _assert_regular_file(desc)
        lines = desc.read_text(encoding="utf-8", errors="replace").splitlines()
        name = ""
        version = ""
        for idx, line in enumerate(lines):
            if line == "%NAME%" and idx + 1 < len(lines):
                name = lines[idx + 1].strip()
            elif line == "%VERSION%" and idx + 1 < len(lines):
                version = lines[idx + 1].strip()
        if name and version:
            packages.add(f"{name}={version}")
    return sorted(packages)


def read_packages_from_rootfs(rootfs: Path) -> tuple[str, list[str]] | None:
    apk_db = rootfs / "lib" / "apk" / "db" / "installed"
    if apk_db.exists() or apk_db.is_symlink():
        _assert_regular_file(apk_db)
        return ("alpine", parse_apk_db(apk_db))

    dpkg_status = rootfs / "var" / "lib" / "dpkg" / "status"
    if dpkg_status.exists() or dpkg_status.is_symlink():
        _assert_regular_file(dpkg_status)
        return ("debian", parse_dpkg_status(dpkg_status))

    pacman_local = rootfs / "var" / "lib" / "pacman" / "local"
    if pacman_local.exists() or pacman_local.is_symlink():
        _assert_real_dir(pacman_local)
        pkgs = parse_pacman_local(pacman_local)
        if pkgs:
            return ("arch", pkgs)

    return None


def _is_docker_cp_not_found(stderr: str) -> bool:
    low = stderr.lower()
    return any(marker in low for marker in NOT_FOUND_MARKERS)


def extract_pkg_dbs_from_image(image: str, dest: Path) -> None:
    created = subprocess.run(
        ["docker", "create", image, "/nonexistent-drift-check"],
        capture_output=True,
        text=True,
        check=False,
    )
    if created.returncode != 0:
        raise RuntimeError(
            f"docker create {image} failed (exit {created.returncode}): {created.stderr.strip()}"
        )
    container_id = created.stdout.strip()
    try:
        targets = [
            ("/lib/apk/db/installed", dest / "lib" / "apk" / "db" / "installed"),
            ("/var/lib/dpkg/status", dest / "var" / "lib" / "dpkg" / "status"),
            ("/var/lib/pacman/local", dest / "var" / "lib" / "pacman" / "local"),
        ]
        for src_path, dst_path in targets:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            cp = subprocess.run(
                ["docker", "cp", f"{container_id}:{src_path}", str(dst_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if cp.returncode == 0:
                break
            if not _is_docker_cp_not_found(cp.stderr):
                raise RuntimeError(
                    f"docker cp {src_path} failed (exit {cp.returncode}): {cp.stderr.strip()}"
                )
    finally:
        subprocess.run(
            ["docker", "rm", "-f", container_id],
            capture_output=True,
            text=True,
            check=False,
        )


def read_lockfile(lock_path: Path) -> list[str]:
    try:
        raw_text = lock_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read lockfile {lock_path}: {exc}") from exc

    lines: list[str] = []
    for lineno, raw in enumerate(raw_text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not LOCK_LINE_RE.match(stripped):
            raise ValueError(
                f"malformed lockfile line {lineno} in {lock_path}: {stripped!r} "
                "(expected name=version)"
            )
        lines.append(stripped)

    if not lines:
        raise ValueError(f"lockfile {lock_path} is empty")
    return sorted(set(lines))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare installed OS packages in an image against a lockfile."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="Local Docker image tag or ID to inspect")
    src.add_argument(
        "--rootfs", help="Directory containing extracted rootfs (offline testing)"
    )
    parser.add_argument("--lock", help="Path to committed package lockfile")
    parser.add_argument(
        "--dump",
        action="store_true",
        help="Print sorted name=version package list to stdout and exit 0",
    )
    parser.add_argument(
        "--allow-no-pkg-db",
        action="store_true",
        help="Exit 0 instead of 2 when the image has no supported package database",
    )
    args = parser.parse_args(argv)

    if not args.dump and not args.lock:
        print(
            "check-image-packages: --lock is required unless --dump is set",
            file=sys.stderr,
        )
        return 2

    expected: list[str] = []
    if args.lock:
        try:
            expected = read_lockfile(Path(args.lock))
        except ValueError as exc:
            print(f"check-image-packages: {exc}", file=sys.stderr)
            return 2

    try:
        if args.rootfs:
            found = read_packages_from_rootfs(Path(args.rootfs))
        else:
            with tempfile.TemporaryDirectory() as td:
                extract_pkg_dbs_from_image(args.image, Path(td))
                found = read_packages_from_rootfs(Path(td))
    except RuntimeError as exc:
        print(f"check-image-packages: {exc}", file=sys.stderr)
        return 2

    if found is None:
        if args.allow_no_pkg_db:
            print(
                "check-image-packages: no package database found; skipping (--allow-no-pkg-db)"
            )
            return 0
        print(
            "check-image-packages: no supported package database found "
            "(checked alpine, debian, arch); pass --allow-no-pkg-db if intended",
            file=sys.stderr,
        )
        return 2

    distro, actual = found
    if args.dump:
        for line in actual:
            print(line)
        return 0

    if actual == expected:
        print(
            f"check-image-packages: {len(actual)} packages match {args.lock} ({distro})"
        )
        return 0

    diff = list(
        difflib.unified_diff(
            expected,
            actual,
            fromfile=str(args.lock),
            tofile=f"image ({distro})",
            lineterm="",
        )
    )
    print(
        f"check-image-packages: package drift detected against {args.lock} ({distro}):",
        file=sys.stderr,
    )
    for line in diff:
        print(line, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
