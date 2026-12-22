#!/usr/bin/env python3
"""Verify that every munhiny/berty-cicd reusable workflow reference is pinned.

Accepts major release tags (@v1, @v2, ...) and full 40-char lowercase hex commit
SHAs. Rejects @main, @master, branch names, short SHAs, missing refs, and
symlinks under .github/workflows/.

Exit codes:
  0: all checked references are pinned
  1: one or more unpinned or malformed references found
  2: filesystem, symlink, or encoding error
"""

from __future__ import annotations

import argparse
import re
import stat
import sys
from pathlib import Path

USES_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")
BERTY_CICD_PREFIX = "munhiny/berty-cicd/.github/workflows/"
VALID_REF_RE = re.compile(r"^@(?:v[1-9][0-9]*|[0-9a-f]{40})$")


def check_workflow_file(path: Path) -> tuple[list[str], int]:
    """Return (error_lines, ref_count) for a single workflow file."""
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    ref_count = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = USES_RE.match(line)
        if not match:
            continue
        target = match.group(1).strip("\"'")
        if not target.startswith(BERTY_CICD_PREFIX):
            continue
        ref_count += 1
        rest = target.removeprefix(BERTY_CICD_PREFIX)
        wf_name, at, ref = rest.partition("@")
        full_ref = f"{at}{ref}" if at else ""
        if not wf_name or not VALID_REF_RE.match(full_ref):
            errors.append(
                f"{path.name}:{lineno}: unpinned reference {target!r} "
                "(expected @v<N> or 40-char lowercase commit SHA)"
            )
    return errors, ref_count


def scan_workflows(root: Path) -> tuple[list[str], int, int]:
    """Scan .github/workflows/*.{yml,yaml} under root.

    Returns (errors, file_count, ref_count). Raises ValueError/OSError on
    symlinks, non-regular files, or unreadable UTF-8.
    """
    wf_dir = root / ".github" / "workflows"
    if not wf_dir.exists():
        return [], 0, 0
    if wf_dir.is_symlink() or not wf_dir.is_dir():
        raise ValueError(f"{wf_dir} is a symlink or not a directory")

    wf_files = sorted(p for p in wf_dir.iterdir() if p.suffix in {".yml", ".yaml"})
    all_errors: list[str] = []
    total_refs = 0
    for wf in wf_files:
        st = wf.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink in workflows directory: {wf}")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"refusing non-regular file in workflows directory: {wf}")
        errors, count = check_workflow_file(wf)
        all_errors.extend(errors)
        total_refs += count
    return all_errors, len(wf_files), total_refs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify munhiny/berty-cicd workflow references are pinned."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Repository root to inspect (default: current working directory)",
    )
    args = parser.parse_args(argv)
    try:
        errors, file_count, ref_count = scan_workflows(args.root)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"check-workflow-pins: error: {exc}", file=sys.stderr)
        return 2

    if errors:
        for err in errors:
            print(f"check-workflow-pins: {err}", file=sys.stderr)
        return 1

    print(
        f"check-workflow-pins: checked {file_count} workflow file(s), "
        f"{ref_count} berty-cicd reference(s) OK"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
