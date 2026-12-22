#!/usr/bin/env python3
"""Offline checks that reusable workflows in berty-cicd use local relative paths
(./.github/workflows/<name>.yml) rather than remote @main self-references.

Run: uv run --no-project --python 3.12 scripts/test_workflow_pins.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO / ".github" / "workflows"
USES_RE = re.compile(r"^\s*uses:\s*([^\s#]+)")
REMOTE_SELF_RE = re.compile(r"^munhiny/berty-cicd/\.github/workflows/")


def check_workflow_text(text: str, *, workflows_dir: Path) -> list[str]:
    """Return errors for remote self-references or missing local workflow targets."""
    errors: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        m = USES_RE.match(line)
        if not m:
            continue
        target = m.group(1).strip("\"'")
        if REMOTE_SELF_RE.match(target):
            errors.append(
                f"line {lineno}: remote self-reference {target!r}; use ./.github/workflows/<name>.yml"
            )
        elif target.startswith("./.github/workflows/"):
            rel = target.removeprefix("./.github/workflows/")
            if not (workflows_dir / rel).is_file():
                errors.append(
                    f"line {lineno}: local workflow target {target!r} does not exist"
                )
    return errors


class TestWorkflowLocalRefs(unittest.TestCase):
    def test_no_remote_berty_cicd_self_references(self) -> None:
        wf_files = sorted([*WORKFLOWS_DIR.glob("*.yml"), *WORKFLOWS_DIR.glob("*.yaml")])
        self.assertTrue(wf_files, "no workflow files found")
        failures: list[str] = []
        for wf in wf_files:
            for err in check_workflow_text(
                wf.read_text(encoding="utf-8"), workflows_dir=WORKFLOWS_DIR
            ):
                failures.append(f"{wf.name}: {err}")
        self.assertEqual(failures, [], f"workflow self-reference errors: {failures}")

    def test_validator_rejects_remote_self_ref_and_missing_local_target(self) -> None:
        bad_remote = "jobs:\n  build:\n    uses: munhiny/berty-cicd/.github/workflows/build-and-push.yml@main\n"
        self.assertTrue(check_workflow_text(bad_remote, workflows_dir=WORKFLOWS_DIR))
        bad_local = (
            "jobs:\n  build:\n    uses: ./.github/workflows/does-not-exist.yml\n"
        )
        self.assertTrue(check_workflow_text(bad_local, workflows_dir=WORKFLOWS_DIR))
        good_local = (
            "jobs:\n  build:\n    uses: ./.github/workflows/build-and-push.yml\n"
        )
        self.assertEqual(
            check_workflow_text(good_local, workflows_dir=WORKFLOWS_DIR), []
        )


if __name__ == "__main__":
    unittest.main()
