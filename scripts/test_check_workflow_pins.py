#!/usr/bin/env python3
"""Offline tests for scripts/check-workflow-pins.py and its vuln-check.yml wiring."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check-workflow-pins.py"
VULN_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "vuln-check.yml"


def run_check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


class CheckWorkflowPinsTests(unittest.TestCase):
    def test_accepts_major_release_tags_and_full_commit_shas(self) -> None:
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "ci.yml").write_text(
                f"""name: ci
jobs:
  a:
    uses: munhiny/berty-cicd/.github/workflows/app-ci.yml@v1
  b:
    uses: 'munhiny/berty-cicd/.github/workflows/vuln-check.yml@v12' # comment
  c:
    uses: "munhiny/berty-cicd/.github/workflows/code-health.yml@{sha}"
  d:
    # uses: munhiny/berty-cicd/.github/workflows/app-ci.yml@main
    uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5
""",
                encoding="utf-8",
            )
            proc = run_check(root)
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
            self.assertIn("3 berty-cicd reference(s)", proc.stdout)

    def test_rejects_unpinned_and_malformed_refs(self) -> None:
        bad_refs = [
            "@main",
            "@master",
            "@HEAD",
            "",
            "@feat/branch",
            "@v0",
            "@v1.2.3",
            "@v1-beta",
            "@" + "a" * 39,
            "@" + "a" * 41,
            "@" + "A" * 40,
            "@deadbeef",
        ]
        for suffix in bad_refs:
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    wf_dir = root / ".github" / "workflows"
                    wf_dir.mkdir(parents=True)
                    (wf_dir / "ci.yaml").write_text(
                        f"jobs:\n  ci:\n    uses: munhiny/berty-cicd/.github/workflows/app-ci.yml{suffix}\n",
                        encoding="utf-8",
                    )
                    proc = run_check(root)
                    self.assertEqual(
                        proc.returncode,
                        1,
                        f"expected exit 1 for {suffix!r}, got {proc.returncode}, stderr={proc.stderr}",
                    )
                    self.assertIn("ci.yaml:3:", proc.stderr)

    def test_rejects_yaml_shape_case_and_action_path_bypasses(self) -> None:
        cases = [
            (
                "mixed_case_owner_repo",
                "jobs:\n  ci:\n    uses: Munhiny/Berty-CICD/.github/workflows/x.yml@main\n",
            ),
            (
                "flow_mapping",
                "jobs:\n  a: {uses: munhiny/berty-cicd/.github/workflows/x.yml@main}\n",
            ),
            (
                "quoted_key",
                'jobs:\n  ci:\n    "uses": munhiny/berty-cicd/.github/workflows/x.yml@main\n',
            ),
            (
                "action_subpath_at_main",
                "jobs:\n  ci:\n    steps:\n      - uses: munhiny/berty-cicd/actions/foo@main\n",
            ),
            (
                "bare_repo_at_main",
                "jobs:\n  ci:\n    steps:\n      - uses: munhiny/berty-cicd@main\n",
            ),
            (
                "bare_repo_no_path_even_with_v1",
                "jobs:\n  ci:\n    steps:\n      - uses: munhiny/berty-cicd@v1\n",
            ),
        ]
        for label, content in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    wf_dir = root / ".github" / "workflows"
                    wf_dir.mkdir(parents=True)
                    (wf_dir / "ci.yml").write_text(content, encoding="utf-8")
                    proc = run_check(root)
                    self.assertEqual(
                        proc.returncode,
                        1,
                        f"expected exit 1 for {label}, got {proc.returncode}, stdout={proc.stdout}, stderr={proc.stderr}",
                    )

    def test_accepts_pinned_mixed_case_flow_mapping_and_action_subpath(self) -> None:
        sha = "b" * 40
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "ci.yml").write_text(
                f"""jobs:
  a: {{uses: Munhiny/Berty-CICD/.github/workflows/app-ci.yml@v1}}
  b:
    "uses": munhiny/berty-cicd/actions/helper@{sha}
  c:
    steps:
      - run: SRC="https://raw.githubusercontent.com/munhiny/berty-cicd/v1/scripts/check-secrets.sh"
""",
                encoding="utf-8",
            )
            proc = run_check(root)
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
            self.assertIn("3 berty-cicd reference(s)", proc.stdout)

    def test_rejects_unpinned_raw_and_blob_urls(self) -> None:
        cases = [
            (
                "raw_main",
                "jobs:\n  c:\n    steps:\n      - run: curl https://raw.githubusercontent.com/munhiny/berty-cicd/main/scripts/x.sh\n",
            ),
            (
                "raw_branch",
                "jobs:\n  c:\n    steps:\n      - run: curl https://raw.githubusercontent.com/munhiny/berty-cicd/feat/foo/scripts/x.sh\n",
            ),
            (
                "raw_short_sha",
                "jobs:\n  c:\n    steps:\n      - run: curl https://raw.githubusercontent.com/munhiny/berty-cicd/deadbeef/scripts/x.sh\n",
            ),
            (
                "raw_mixed_case_main",
                "jobs:\n  c:\n    steps:\n      - run: curl https://raw.githubusercontent.com/Munhiny/Berty-CICD/main/scripts/x.sh\n",
            ),
            (
                "github_raw_main",
                "jobs:\n  c:\n    steps:\n      - run: curl https://github.com/munhiny/berty-cicd/raw/main/scripts/x.sh\n",
            ),
            (
                "github_blob_branch",
                'jobs:\n  c:\n    steps:\n      - run: echo "https://github.com/munhiny/berty-cicd/blob/dev/scripts/x.sh"\n',
            ),
        ]
        for label, content in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    wf_dir = root / ".github" / "workflows"
                    wf_dir.mkdir(parents=True)
                    (wf_dir / "ci.yml").write_text(content, encoding="utf-8")
                    proc = run_check(root)
                    self.assertEqual(
                        proc.returncode,
                        1,
                        f"expected exit 1 for {label}, got {proc.returncode}, stdout={proc.stdout}, stderr={proc.stderr}",
                    )

    def test_accepts_pinned_raw_and_blob_urls(self) -> None:
        sha = "c" * 40
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "ci.yml").write_text(
                f"""jobs:
  c:
    steps:
      - run: |
          SRC="https://raw.githubusercontent.com/munhiny/berty-cicd/v1/scripts/check-secrets.sh"
          ALT="https://raw.githubusercontent.com/munhiny/berty-cicd/{sha}/scripts/check-secrets.sh"
          RAW="https://github.com/munhiny/berty-cicd/raw/v2/scripts/check-secrets.sh"
          BLOB="https://github.com/munhiny/berty-cicd/blob/{sha}/scripts/check-secrets.sh"
""",
                encoding="utf-8",
            )
            proc = run_check(root)
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
            self.assertIn("4 berty-cicd reference(s)", proc.stdout)

    def test_missing_workflows_dir_passes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = run_check(Path(td))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("0 berty-cicd reference(s)", proc.stdout)

    def test_rejects_symlink_in_workflows_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            outside = root / "outside.yml"
            outside.write_text(
                "jobs:\n  ci:\n    uses: munhiny/berty-cicd/.github/workflows/app-ci.yml@v1\n",
                encoding="utf-8",
            )
            (wf_dir / "link.yml").symlink_to(outside)
            proc = run_check(root)
            self.assertEqual(proc.returncode, 2, f"stderr: {proc.stderr}")
            self.assertIn("symlink", proc.stderr.lower())

    def test_fails_loudly_on_invalid_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "broken.yml").write_bytes(b"\xff\xfeinvalid")
            proc = run_check(root)
            self.assertEqual(proc.returncode, 2, f"stderr: {proc.stderr}")

    def test_vuln_check_workflow_wires_pin_check_with_no_override_input(self) -> None:
        text = VULN_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("check-workflow-pins.py", text)
        self.assertNotIn("skip-workflow-pins", text)
        self.assertNotIn("allow-unpinned", text)
        self.assertNotIn("ignore-workflow-pins", text)


if __name__ == "__main__":
    unittest.main()
