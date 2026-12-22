"""Offline tests for the :latest tag push guard in build-and-push.yml."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-and-push.yml"

SAMPLE_REGISTRY = "10.96.0.50:5000"
SAMPLE_IMAGE = "demo-app"
SAMPLE_SHA = "a" * 40
SAMPLE_PLATFORMS = "linux/amd64,linux/arm64"
SAMPLE_DOCKERFILE = "./Dockerfile"
SAMPLE_CONTEXT = "."


def extract_step_run(workflow_text: str, step_name: str) -> str:
    """Extract the `run:` block of a named step from build-and-push.yml."""
    pattern = re.compile(
        rf"(?m)^      - name: {re.escape(step_name)}\n"
        r"(?:        .*\n)*?"
        r"        run: \|\n"
        r"((?:          [^\n]*\n|\n)+)"
    )
    match = pattern.search(workflow_text)
    if not match:
        raise AssertionError(
            f"Could not locate `run: |` block for step {step_name!r} in build-and-push.yml"
        )
    return textwrap.dedent(match.group(1))


def extract_step_env(workflow_text: str, step_name: str) -> dict[str, str]:
    """Extract key/value pairs from the `env:` mapping of a named step."""
    step_pattern = re.compile(
        rf"(?m)^      - name: {re.escape(step_name)}\n"
        r"((?:        [^\n]*\n|\n)+)"
    )
    match = step_pattern.search(workflow_text)
    if not match:
        raise AssertionError(f"Could not locate step {step_name!r}")
    body = match.group(1)
    env_match = re.search(
        r"(?m)^        env:\n((?:          [^\n]*\n)+)",
        body,
    )
    if not env_match:
        return {}
    result: dict[str, str] = {}
    for line in env_match.group(1).splitlines():
        key, _, val = line.strip().partition(":")
        result[key.strip()] = val.strip()
    return result


def substitute_expressions(
    text: str,
    *,
    event_name: str,
    git_ref: str,
    sha: str = SAMPLE_SHA,
    registry: str = SAMPLE_REGISTRY,
    image_name: str = SAMPLE_IMAGE,
    platforms: str = SAMPLE_PLATFORMS,
    dockerfile: str = SAMPLE_DOCKERFILE,
    context: str = SAMPLE_CONTEXT,
    audit_result: str = "success",
) -> str:
    replacements = {
        "${{ github.event_name }}": event_name,
        "${{ github.ref }}": git_ref,
        "${{ github.sha }}": sha,
        "${{ inputs.registry }}": registry,
        "${{ inputs.image-name }}": image_name,
        "${{ inputs.platforms }}": platforms,
        "${{ inputs.dockerfile }}": dockerfile,
        "${{ inputs.context }}": context,
        "${{ needs.audit.result }}": audit_result,
    }
    for token, value in replacements.items():
        text = text.replace(token, value)
    return text


def run_step(
    step_name: str,
    *,
    event_name: str,
    git_ref: str,
    workflow_text: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str], str]:
    """Run a build-and-push.yml step with a fake docker binary recording all args."""
    wf = (
        WORKFLOW_PATH.read_text(encoding="utf-8")
        if workflow_text is None
        else workflow_text
    )
    raw_run = extract_step_run(wf, step_name)
    raw_env = extract_step_env(wf, step_name)

    script = substitute_expressions(raw_run, event_name=event_name, git_ref=git_ref)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        log_file = tmp / "docker.log"
        summary_file = tmp / "summary.md"
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        docker_stub = bin_dir / "docker"
        docker_stub.write_text(
            f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{log_file}"\n',
            encoding="utf-8",
        )
        docker_stub.chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        env["GITHUB_STEP_SUMMARY"] = str(summary_file)
        for k, v in raw_env.items():
            env[k] = substitute_expressions(v, event_name=event_name, git_ref=git_ref)

        proc = subprocess.run(
            ["bash", "-e", "-c", script],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        invocations = (
            log_file.read_text(encoding="utf-8").splitlines()
            if log_file.exists()
            else []
        )
        summary = (
            summary_file.read_text(encoding="utf-8") if summary_file.exists() else ""
        )
        return proc, invocations, summary


class LatestTagGuardTests(unittest.TestCase):
    def test_single_arch_build_does_not_tag_latest(self) -> None:
        proc, calls, _ = run_step(
            "Build image",
            event_name="pull_request",
            git_ref="refs/pull/42/merge",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn(f"{SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}", calls[0])
        self.assertNotIn(":latest", calls[0])

    def test_single_arch_push_on_main_pushes_sha_and_latest(self) -> None:
        proc, calls, _ = run_step(
            "Push image",
            event_name="push",
            git_ref="refs/heads/main",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        expected_sha = f"{SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}"
        expected_latest = f"{SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:latest"
        self.assertIn(f"push {expected_sha}", calls)
        self.assertIn(f"tag {expected_sha} {expected_latest}", calls)
        self.assertIn(f"push {expected_latest}", calls)

    def test_single_arch_push_on_non_main_events_never_pushes_latest(self) -> None:
        cases = [
            ("pull_request", "refs/pull/42/merge"),
            ("pull_request", "refs/heads/main"),
            ("workflow_dispatch", "refs/heads/main"),
            ("push", "refs/heads/feat/something"),
            ("push", "refs/heads/main-evil"),
            ("push", "refs/tags/v1"),
            ("push", "refs/heads/main; touch pwned"),
            ("", "refs/heads/main"),
            ("push", ""),
        ]
        expected_sha = f"{SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}"
        for event_name, git_ref in cases:
            with self.subTest(event_name=event_name, git_ref=git_ref):
                proc, calls, _ = run_step(
                    "Push image",
                    event_name=event_name,
                    git_ref=git_ref,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(calls, [f"push {expected_sha}"])
                for call in calls:
                    self.assertNotIn(":latest", call)

    def test_multi_arch_push_on_main_tags_sha_and_latest(self) -> None:
        proc, calls, _ = run_step(
            "Build and push image (multi-arch)",
            event_name="push",
            git_ref="refs/heads/main",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn(f"-t {SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}", calls[0])
        self.assertIn(f"-t {SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:latest", calls[0])
        self.assertIn("--push", calls[0])

    def test_multi_arch_push_on_non_main_events_never_tags_latest(self) -> None:
        cases = [
            ("pull_request", "refs/pull/42/merge"),
            ("workflow_dispatch", "refs/heads/main"),
            ("push", "refs/heads/feature"),
            ("push", "refs/heads/main-evil"),
            ("push", "refs/heads/main; touch pwned"),
        ]
        for event_name, git_ref in cases:
            with self.subTest(event_name=event_name, git_ref=git_ref):
                proc, calls, _ = run_step(
                    "Build and push image (multi-arch)",
                    event_name=event_name,
                    git_ref=git_ref,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(len(calls), 1)
                self.assertIn(
                    f"-t {SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}", calls[0]
                )
                self.assertNotIn(":latest", calls[0])
                self.assertIn("--push", calls[0])

    def test_summary_reports_sha_only_on_pr_and_latest_on_main(self) -> None:
        proc_pr, _, summary_pr = run_step(
            "Summary",
            event_name="pull_request",
            git_ref="refs/pull/42/merge",
        )
        self.assertEqual(proc_pr.returncode, 0, proc_pr.stderr)
        self.assertIn(f"{SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}", summary_pr)
        self.assertNotIn(":latest", summary_pr)

        proc_main, _, summary_main = run_step(
            "Summary",
            event_name="push",
            git_ref="refs/heads/main",
        )
        self.assertEqual(proc_main.returncode, 0, proc_main.stderr)
        self.assertIn(f"{SAMPLE_REGISTRY}/{SAMPLE_IMAGE}:{SAMPLE_SHA}", summary_main)
        self.assertIn(":latest", summary_main)


if __name__ == "__main__":
    unittest.main()
