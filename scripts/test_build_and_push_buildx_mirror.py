"""Offline tests for the multi-arch Buildx Docker Hub mirror in build-and-push.yml."""

from __future__ import annotations

import re
import textwrap
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-and-push.yml"
EXPECTED_MIRROR = "10.96.0.51:5000"
SAMPLE_REGISTRY = "10.96.0.50:5000"

# Captured verbatim from origin/main at cb20173 (.github/workflows/build-and-push.yml).
# Any change to the single-arch steps (name, if, env, or run) must fail the test.
SINGLE_ARCH_FIXTURE_CB20173: dict[str, str] = {
    "Build image": textwrap.dedent(
        """\
        - name: Build image
          if: inputs.platforms == ''
          run: |
            docker build \\
              -t ${{ inputs.registry }}/${{ inputs.image-name }}:${{ github.sha }} \\
              -f ${{ inputs.dockerfile }} \\
              ${{ inputs.context }}
        """
    ).rstrip(),
    "Check image packages": textwrap.dedent(
        """\
        - name: Check image packages
          if: inputs.platforms == '' && steps.pkg_lock.outputs.present == 'true'
          env:
            LOCK_PATH: ${{ inputs.package-lock-path }}
            ALLOW_NO_DB: ${{ inputs.allow-no-pkg-db }}
          run: |
            set -euo pipefail
            EXTRA_ARGS=()
            if [ "$ALLOW_NO_DB" = "true" ]; then
              EXTRA_ARGS+=(--allow-no-pkg-db)
            fi
            python3 "${RUNNER_TEMP}/check-image-packages.py" \\
              --image "${{ inputs.registry }}/${{ inputs.image-name }}:${{ github.sha }}" \\
              --lock "$LOCK_PATH" \\
              "${EXTRA_ARGS[@]}"
        """
    ).rstrip(),
    "Push image": textwrap.dedent(
        """\
        - name: Push image
          if: inputs.platforms == ''
          env:
            EVENT_NAME: ${{ github.event_name }}
            GIT_REF: ${{ github.ref }}
            IMAGE_BASE: ${{ inputs.registry }}/${{ inputs.image-name }}
            IMAGE_SHA: ${{ github.sha }}
          run: |
            set -euo pipefail
            docker push "${IMAGE_BASE}:${IMAGE_SHA}"
            if [ "$EVENT_NAME" = "push" ] && [ "$GIT_REF" = "refs/heads/main" ]; then
              docker tag "${IMAGE_BASE}:${IMAGE_SHA}" "${IMAGE_BASE}:latest"
              docker push "${IMAGE_BASE}:latest"
            fi
        """
    ).rstrip(),
}


def extract_dockerhub_mirror_default(workflow_text: str) -> str | None:
    lines = workflow_text.splitlines()
    in_input = False
    for line in lines:
        if re.match(r"^\s{6}dockerhub-mirror:\s*$", line):
            in_input = True
            continue
        if in_input:
            if re.match(r"^\s{6}[a-z0-9-]+:\s*$", line) or (
                line and not line.startswith(" ")
            ):
                break
            m = re.match(r"^\s+default:\s*['\"]?([^'\"\s]+)['\"]?\s*$", line)
            if m:
                return m.group(1)
    return None


def extract_step_block(workflow_text: str, step_name: str) -> str:
    lines = workflow_text.splitlines()
    marker = f"- name: {step_name}"
    start = None
    for idx, line in enumerate(lines):
        if line.strip() == marker:
            start = idx
            break
    if start is None:
        raise ValueError(f"step {step_name!r} not found")
    indent = len(lines[start]) - len(lines[start].lstrip())
    block = [lines[start]]
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if (
            stripped.startswith("- name:")
            and (len(line) - len(line.lstrip())) == indent
        ):
            break
        if stripped.startswith("#") and (len(line) - len(line.lstrip())) == indent:
            break
        if line and not line.startswith(" " * indent):
            break
        block.append(line)
    return textwrap.dedent("\n".join(block)).rstrip()


def extract_buildkitd_config_inline(step_block: str) -> str:
    lines = step_block.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if line.strip() == "buildkitd-config-inline: |":
            start = idx + 1
            break
    if start is None:
        raise ValueError("buildkitd-config-inline not found in Set up Buildx step")
    base_indent = len(lines[start - 1]) - len(lines[start - 1].lstrip())
    body: list[str] = []
    for line in lines[start:]:
        if line.strip() and (len(line) - len(line.lstrip())) <= base_indent:
            break
        body.append(line)
    return textwrap.dedent("\n".join(body))


def validate_buildx_mirror(workflow_text: str) -> list[str]:
    errors: list[str] = []
    default_mirror = extract_dockerhub_mirror_default(workflow_text)
    if default_mirror != EXPECTED_MIRROR:
        errors.append(
            f"inputs.dockerhub-mirror.default must be {EXPECTED_MIRROR!r}, got {default_mirror!r}"
        )

    literal_hits = workflow_text.count(EXPECTED_MIRROR)
    if literal_hits != 1:
        errors.append(
            f"{EXPECTED_MIRROR} must be defined once in build-and-push.yml, found {literal_hits} occurrences"
        )

    # Single-arch steps must match the cb20173 baseline fixture verbatim (name, if, env, run).
    for step_name, want_block in SINGLE_ARCH_FIXTURE_CB20173.items():
        try:
            blk = extract_step_block(workflow_text, step_name)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if blk != want_block:
            errors.append(
                f"single-arch step {step_name!r} drifted from cb20173 fixture"
            )

    try:
        buildx_blk = extract_step_block(workflow_text, "Set up Buildx")
    except ValueError as exc:
        errors.append(str(exc))
        return errors

    if "if: inputs.platforms != ''" not in buildx_blk:
        errors.append("Set up Buildx must stay gated on if: inputs.platforms != ''")

    try:
        raw_toml = extract_buildkitd_config_inline(buildx_blk)
    except ValueError as exc:
        errors.append(str(exc))
        return errors

    if "${{ inputs.dockerhub-mirror }}" not in raw_toml:
        errors.append(
            "buildkitd-config-inline must reference ${{ inputs.dockerhub-mirror }}"
        )

    rendered_toml = raw_toml.replace("${{ inputs.registry }}", SAMPLE_REGISTRY).replace(
        "${{ inputs.dockerhub-mirror }}", default_mirror or EXPECTED_MIRROR
    )
    try:
        parsed = tomllib.loads(rendered_toml)
    except tomllib.TOMLDecodeError as exc:
        errors.append(f"buildkitd-config-inline is invalid TOML: {exc}")
        return errors

    regs = parsed.get("registry") or {}
    if (regs.get(SAMPLE_REGISTRY) or {}).get("http") is not True:
        errors.append("cluster registry must keep http = true")
    docker_io = regs.get("docker.io") or {}
    if docker_io.get("mirrors") != [EXPECTED_MIRROR]:
        errors.append(
            f'registry."docker.io".mirrors must be [{EXPECTED_MIRROR!r}], got {docker_io.get("mirrors")!r}'
        )
    if docker_io.get("http") is True:
        errors.append(
            'registry."docker.io" must not set http = true (would break HTTPS fallback)'
        )
    if (regs.get(EXPECTED_MIRROR) or {}).get("http") is not True:
        errors.append(f"registry.{EXPECTED_MIRROR!r} must set http = true")

    return errors


class BuildxMirrorWorkflowTests(unittest.TestCase):
    def test_workflow_meets_buildx_mirror_contract(self) -> None:
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertEqual(validate_buildx_mirror(text), [])

    def test_break_probes_catch_missing_wrong_duplicate_or_broken_mirror_config(
        self,
    ) -> None:
        base = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertEqual(validate_buildx_mirror(base), [])

        # Break 1: wrong mirror address.
        wrong_addr = base.replace(EXPECTED_MIRROR, "10.96.0.99:5000")
        self.assertTrue(any("default" in e for e in validate_buildx_mirror(wrong_addr)))

        # Break 2: address typed twice instead of referenced via inputs.dockerhub-mirror.
        dup_addr = base.replace(
            'mirrors = ["${{ inputs.dockerhub-mirror }}"]',
            f'mirrors = ["{EXPECTED_MIRROR}"]',
        )
        self.assertTrue(
            any("defined once" in e for e in validate_buildx_mirror(dup_addr))
        )

        # Break 3: drop http = true on the mirror (would fail plain-HTTP connect).
        no_http = re.sub(
            r'(\[registry\."\$\{\{ inputs\.dockerhub-mirror \}\}"\]\n\s+)http = true',
            r"\1http = false",
            base,
        )
        self.assertTrue(
            any("must set http = true" in e for e in validate_buildx_mirror(no_http))
        )

        # Break 4: set http = true on docker.io (would break HTTPS fallback when mirror is down).
        bad_fallback = base.replace(
            '[registry."docker.io"]\n',
            '[registry."docker.io"]\n              http = true\n',
        )
        self.assertTrue(
            any("HTTPS fallback" in e for e in validate_buildx_mirror(bad_fallback))
        )

        # Break 5: remove platforms != '' gate from Set up Buildx (would affect single-arch callers).
        ungated = base.replace("if: inputs.platforms != ''", "if: always()", 1)
        self.assertTrue(any("gated on" in e for e in validate_buildx_mirror(ungated)))

        # Break 6: malformed TOML.
        bad_toml = base.replace('[registry."docker.io"]', '[registry."docker.io')
        self.assertTrue(
            any("invalid TOML" in e for e in validate_buildx_mirror(bad_toml))
        )

        # Break 7: single-arch if condition edited (reviewer probe: == '' -> == '' && true).
        bad_single_if = base.replace(
            "if: inputs.platforms == ''", "if: inputs.platforms == '' && true"
        )
        errs_if = validate_buildx_mirror(bad_single_if)
        for step_name in SINGLE_ARCH_FIXTURE_CB20173:
            self.assertTrue(
                any(step_name in e and "drifted" in e for e in errs_if),
                f"expected drift error for {step_name}, got {errs_if!r}",
            )

        # Break 8: single-arch run command edited.
        bad_single_run = base.replace("docker build \\", "docker build --pull \\")
        self.assertTrue(
            any(
                "Build image" in e and "drifted" in e
                for e in validate_buildx_mirror(bad_single_run)
            )
        )


if __name__ == "__main__":
    unittest.main()
