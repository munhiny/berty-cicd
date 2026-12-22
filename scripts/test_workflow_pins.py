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


def check_build_and_push_skip_build(text: str) -> list[str]:
    """Verify build-and-push.yml exposes boolean skip-build (default false) and gates jobs.build."""
    errors: list[str] = []
    input_block = re.search(
        r"(?m)^      skip-build:\n((?:        [^\n]*\n)+)",
        text,
    )
    if not input_block:
        errors.append("missing workflow_call input 'skip-build'")
    else:
        block = input_block.group(1)
        if not re.search(r"(?m)^        type:\s*boolean\s*$", block):
            errors.append("skip-build input must have type: boolean")
        if not re.search(r"(?m)^        required:\s*false\s*$", block):
            errors.append("skip-build input must have required: false")
        if not re.search(r"(?m)^        default:\s*false\s*$", block):
            errors.append("skip-build input must have default: false")

    build_job = re.search(r"(?ms)^  build:\n((?:    .*\n|\n)+)", text)
    if not build_job:
        errors.append("missing jobs.build section")
    else:
        if_match = re.search(r"(?m)^    if:\s*(.+)$", build_job.group(1))
        if not if_match:
            errors.append("jobs.build is missing an 'if:' condition")
        else:
            cond = if_match.group(1)
            if "!inputs.skip-build" not in cond:
                errors.append(
                    f"jobs.build.if must gate on !inputs.skip-build, got: {cond!r}"
                )
            if (
                "needs.audit.result == 'success'" not in cond
                or "needs.audit.result == 'skipped'" not in cond
            ):
                errors.append(
                    f"jobs.build.if must preserve audit success/skipped check, got: {cond!r}"
                )
    return errors


class TestBuildAndPushSkipBuild(unittest.TestCase):
    def test_build_and_push_has_skip_build_guard(self) -> None:
        wf = (WORKFLOWS_DIR / "build-and-push.yml").read_text(encoding="utf-8")
        self.assertEqual(check_build_and_push_skip_build(wf), [])

    def test_validator_catches_missing_or_wrong_skip_build(self) -> None:
        wf = (WORKFLOWS_DIR / "build-and-push.yml").read_text(encoding="utf-8")
        self.assertTrue(
            check_build_and_push_skip_build("jobs:\n  build:\n    runs-on: x\n")
        )
        bad_default = re.sub(
            r"(skip-build:\n(?:        .*\n)*?        default:\s*)false",
            r"\1true",
            wf,
        )
        self.assertNotEqual(bad_default, wf)
        self.assertTrue(check_build_and_push_skip_build(bad_default))
        no_gate = wf.replace("!inputs.skip-build && ", "")
        self.assertNotEqual(no_gate, wf)
        self.assertTrue(check_build_and_push_skip_build(no_gate))


SELF_CHECKOUT_STEP_RE = re.compile(
    r"(?ms)^      - name:[^\n]*\n        uses: actions/checkout@[^\n]+\n        with:\n((?:          [^\n]*\n)+)"
)
FLOATING_RAW_URL_RE = re.compile(
    r"(?:raw\.githubusercontent\.com/munhiny/berty-cicd/main|github\.com/munhiny/berty-cicd/(?:raw|blob)/main)"
)


def check_self_checkout_pins(text: str) -> list[str]:
    """Verify workflows that check out berty-cicd use job.workflow_repository + job.workflow_sha and verify HEAD."""
    errors: list[str] = []
    if re.search(r"(?m)^\s+cicd-ref:\s*$", text):
        errors.append("unused cicd-ref input must be removed; use job.workflow_sha")
    if "inputs.cicd-ref" in text:
        errors.append("must not reference inputs.cicd-ref; use job.workflow_sha")
    if FLOATING_RAW_URL_RE.search(text):
        errors.append("must not download berty-cicd files from floating main URL")

    has_self_checkout = False
    for match in SELF_CHECKOUT_STEP_RE.finditer(text):
        with_block = match.group(1)
        is_self = (
            "munhiny/berty-cicd" in with_block
            or "job.workflow_repository" in with_block
            or re.search(r"(?m)^\s+path:\s*\.berty-cicd\s*$", with_block) is not None
        )
        if not is_self:
            continue
        has_self_checkout = True
        repo_match = re.search(r"(?m)^\s+repository:\s*(.+?)\s*$", with_block)
        ref_match = re.search(r"(?m)^\s+ref:\s*(.+?)\s*$", with_block)
        if not repo_match or repo_match.group(1) != "${{ job.workflow_repository }}":
            errors.append(
                f"self-checkout must set repository: ${{{{ job.workflow_repository }}}}, got: {repo_match.group(1) if repo_match else None!r}"
            )
        if not ref_match or ref_match.group(1) != "${{ job.workflow_sha }}":
            errors.append(
                f"self-checkout must set ref: ${{{{ job.workflow_sha }}}}, got: {ref_match.group(1) if ref_match else None!r}"
            )

    if has_self_checkout:
        if "git -C .berty-cicd rev-parse HEAD" not in text:
            errors.append(
                "self-checkout must be followed by a step checking git -C .berty-cicd rev-parse HEAD against job.workflow_sha"
            )
        if 'rev-parse --verify "${EXPECTED_SHA}^{commit}"' not in text:
            errors.append(
                'self-checkout verification step must peel EXPECTED_SHA to a commit via rev-parse --verify "${EXPECTED_SHA}^{commit}" (annotated tag support)'
            )
        if not re.search(r"EXPECTED_SHA:\s*\$\{\{\s*job\.workflow_sha\s*\}\}", text):
            errors.append(
                "self-checkout verification step must bind EXPECTED_SHA to ${{ job.workflow_sha }}"
            )
    return errors


class TestSelfCheckoutPins(unittest.TestCase):
    def test_all_workflows_pin_self_checkouts_to_job_workflow_sha(self) -> None:
        wf_files = sorted([*WORKFLOWS_DIR.glob("*.yml"), *WORKFLOWS_DIR.glob("*.yaml")])
        self.assertTrue(wf_files, "no workflow files found")
        failures: list[str] = []
        for wf in wf_files:
            for err in check_self_checkout_pins(wf.read_text(encoding="utf-8")):
                failures.append(f"{wf.name}: {err}")
        self.assertEqual(failures, [], f"self-checkout pin errors: {failures}")

    def test_validator_catches_self_checkout_mutations(self) -> None:
        wf = (WORKFLOWS_DIR / "vuln-check.yml").read_text(encoding="utf-8")
        self.assertEqual(check_self_checkout_pins(wf), [])

        bad_ref = wf.replace("ref: ${{ job.workflow_sha }}", "ref: main")
        self.assertNotEqual(bad_ref, wf)
        self.assertTrue(check_self_checkout_pins(bad_ref))

        missing_ref = wf.replace("          ref: ${{ job.workflow_sha }}\n", "")
        self.assertNotEqual(missing_ref, wf)
        self.assertTrue(check_self_checkout_pins(missing_ref))

        hardcoded_repo = wf.replace(
            "repository: ${{ job.workflow_repository }}",
            "repository: munhiny/berty-cicd",
        )
        self.assertNotEqual(hardcoded_repo, wf)
        self.assertTrue(check_self_checkout_pins(hardcoded_repo))

        no_verify = wf.replace("git -C .berty-cicd rev-parse HEAD", "echo ok")
        self.assertNotEqual(no_verify, wf)
        self.assertTrue(check_self_checkout_pins(no_verify))

        no_peel = wf.replace(
            'rev-parse --verify "${EXPECTED_SHA}^{commit}"', "echo $EXPECTED_SHA"
        )
        self.assertNotEqual(no_peel, wf)
        self.assertTrue(check_self_checkout_pins(no_peel))

        with_cicd_ref = wf.replace(
            "      all-deps:",
            "      cicd-ref:\n        default: main\n      all-deps:",
        )
        self.assertNotEqual(with_cicd_ref, wf)
        self.assertTrue(check_self_checkout_pins(with_cicd_ref))

        with_raw_url = (
            wf
            + "\n# https://raw.githubusercontent.com/munhiny/berty-cicd/main/scripts/check-vulns.py\n"
        )
        self.assertTrue(check_self_checkout_pins(with_raw_url))


if __name__ == "__main__":
    unittest.main()
