"""Offline tests for scripts/check-image-packages.py and build-and-push.yml wiring."""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check-image-packages.py"
FIXTURES_DIR = REPO_ROOT / "scripts" / "fixtures" / "image-packages"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-and-push.yml"


def load_module():
    spec = importlib.util.spec_from_file_location("check_image_packages", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise AssertionError(f"Could not load {SCRIPT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class CheckImagePackagesTests(unittest.TestCase):
    def test_alpine_debian_arch_real_fixtures_pass_matching_lockfile(self) -> None:
        cases = [
            ("alpine", 17, "tzdata="),
            ("debian", 10, "base-files="),
            ("arch", 5, "archlinux-keyring="),
        ]
        for distro, expected_count, must_contain in cases:
            with self.subTest(distro=distro):
                rootfs = FIXTURES_DIR / distro
                dump = run_cli("--rootfs", str(rootfs), "--dump")
                self.assertEqual(dump.returncode, 0, f"stderr: {dump.stderr}")
                lines = [ln for ln in dump.stdout.splitlines() if ln]
                self.assertEqual(len(lines), expected_count)
                self.assertTrue(
                    any(ln.startswith(must_contain) for ln in lines),
                    f"expected {must_contain} in {lines}",
                )
                with tempfile.TemporaryDirectory() as td:
                    lock = Path(td) / "image-packages.lock"
                    lock.write_text(dump.stdout, encoding="utf-8")
                    check = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
                    self.assertEqual(check.returncode, 0, f"stderr: {check.stderr}")
                    self.assertIn(f"{expected_count} packages match", check.stdout)

    def test_break_one_line_changed_fails_with_diff(self) -> None:
        rootfs = FIXTURES_DIR / "alpine"
        dump = run_cli("--rootfs", str(rootfs), "--dump")
        self.assertEqual(dump.returncode, 0)
        lines = dump.stdout.splitlines()
        mutated = [
            "tzdata=1999a-r0" if ln.startswith("tzdata=") else ln for ln in lines
        ]
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "image-packages.lock"
            lock.write_text("\n".join(mutated) + "\n", encoding="utf-8")
            proc = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("-tzdata=1999a-r0", proc.stdout + proc.stderr)
            self.assertIn("+tzdata=", proc.stdout + proc.stderr)

    def test_break_one_line_removed_fails_with_diff(self) -> None:
        rootfs = FIXTURES_DIR / "debian"
        dump = run_cli("--rootfs", str(rootfs), "--dump")
        self.assertEqual(dump.returncode, 0)
        lines = dump.stdout.splitlines()
        removed_line = lines[0]
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "image-packages.lock"
            lock.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
            proc = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
            self.assertEqual(proc.returncode, 1)
            self.assertIn(f"+{removed_line}", proc.stdout + proc.stderr)

    def test_break_one_line_added_fails_with_diff(self) -> None:
        rootfs = FIXTURES_DIR / "arch"
        dump = run_cli("--rootfs", str(rootfs), "--dump")
        self.assertEqual(dump.returncode, 0)
        lines = sorted(dump.stdout.splitlines() + ["extra-pkg=1.0.0-1"])
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "image-packages.lock"
            lock.write_text("\n".join(lines) + "\n", encoding="utf-8")
            proc = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("-extra-pkg=1.0.0-1", proc.stdout + proc.stderr)

    def test_break_empty_lockfile_fails(self) -> None:
        rootfs = FIXTURES_DIR / "alpine"
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "image-packages.lock"
            lock.write_text("\n", encoding="utf-8")
            proc = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("empty", proc.stderr.lower())

    def test_break_unreadable_lockfile_fails(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores chmod 000")
        rootfs = FIXTURES_DIR / "alpine"
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "image-packages.lock"
            lock.write_text("tzdata=2026f-r0\n", encoding="utf-8")
            lock.chmod(0)
            try:
                proc = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
            finally:
                lock.chmod(stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("image-packages.lock", proc.stderr)

    def test_break_no_package_db_fails_unless_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty_rootfs = Path(td) / "rootfs"
            empty_rootfs.mkdir()
            lock = Path(td) / "image-packages.lock"
            lock.write_text("tzdata=2026f-r0\n", encoding="utf-8")

            denied = run_cli("--rootfs", str(empty_rootfs), "--lock", str(lock))
            self.assertEqual(denied.returncode, 2)
            self.assertIn("no supported package database", denied.stderr.lower())

            allowed = run_cli(
                "--rootfs",
                str(empty_rootfs),
                "--lock",
                str(lock),
                "--allow-no-pkg-db",
            )
            self.assertEqual(allowed.returncode, 0, f"stderr: {allowed.stderr}")
            self.assertIn("allow-no-pkg-db", allowed.stdout.lower())

    def test_break_malformed_lockfile_line_fails(self) -> None:
        rootfs = FIXTURES_DIR / "alpine"
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "image-packages.lock"
            lock.write_text("tzdata-without-equals\n", encoding="utf-8")
            proc = run_cli("--rootfs", str(rootfs), "--lock", str(lock))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("malformed", proc.stderr.lower())

    def test_build_and_push_wires_drift_check_before_push(self) -> None:
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("check-image-packages.py", text)
        self.assertIn("package-lock-path", text)
        build_idx = text.index("- name: Build image")
        check_idx = text.index("check-image-packages.py")
        push_idx = text.index("- name: Push image")
        self.assertLess(build_idx, check_idx)
        self.assertLess(check_idx, push_idx)


if __name__ == "__main__":
    unittest.main()
