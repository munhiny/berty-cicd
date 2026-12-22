"""Tests for the Go+Node frontend build check in build-and-push.yml."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-and-push.yml"


def _extract_frontend_build_snippet() -> str:
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps = data["jobs"]["audit"]["steps"]
    for step in steps:
        run = step.get("run", "")
        if "Build frontend first if it exists" in run:
            lines = run.splitlines()
            snippet: list[str] = []
            for line in lines:
                if line.strip().startswith("go vet"):
                    break
                snippet.append(line)
            return "\n".join(snippet) + "\n"
    raise AssertionError("Could not locate frontend build check step in build-and-push.yml")


def _run_snippet(
    tmp_path: Path, node_dir: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    log_file = tmp_path / "npm.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    npm_stub = bin_dir / "npm"
    npm_stub.write_text(
        f'#!/usr/bin/env bash\necho "$PWD: npm $*" >> "{log_file}"\n',
        encoding="utf-8",
    )
    npm_stub.chmod(0o755)

    snippet = _extract_frontend_build_snippet().replace(
        "${{ inputs.node-working-directory }}", node_dir
    )
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

    proc = subprocess.run(
        ["bash", "-e", "-c", snippet],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    invocations = (
        log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
    )
    return proc, invocations


@pytest.mark.parametrize("node_dir", ["web", "./web", "apps/frontend"])
def test_runs_frontend_build_when_build_script_present(
    tmp_path: Path, node_dir: str
) -> None:
    target = tmp_path / node_dir
    target.mkdir(parents=True, exist_ok=True)
    (target / "package.json").write_text(
        '{"name": "demo", "scripts": {"build": "vite build"}}\n',
        encoding="utf-8",
    )

    proc, invocations = _run_snippet(tmp_path, node_dir)
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    assert invocations == [
        f"{target.resolve()}: npm ci --ignore-scripts",
        f"{target.resolve()}: npm run build",
    ]


@pytest.mark.parametrize("node_dir", ["app", "./app", "mobile/app"])
def test_skips_frontend_build_when_no_build_script(
    tmp_path: Path, node_dir: str
) -> None:
    target = tmp_path / node_dir
    target.mkdir(parents=True, exist_ok=True)
    (target / "package.json").write_text(
        '{"name": "demo", "scripts": {"test": "jest"}}\n',
        encoding="utf-8",
    )

    proc, invocations = _run_snippet(tmp_path, node_dir)
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    assert invocations == []


def test_fails_loudly_on_invalid_json_package_json(tmp_path: Path) -> None:
    target = tmp_path / "web"
    target.mkdir()
    (target / "package.json").write_text("{not valid json\n", encoding="utf-8")

    proc, invocations = _run_snippet(tmp_path, "web")
    assert proc.returncode != 0, "invalid package.json must fail the step, not skip silently"
    assert "web/package.json" in proc.stderr
    assert invocations == []


def test_fails_loudly_on_unreadable_package_json(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root ignores chmod 000")
    target = tmp_path / "web"
    target.mkdir()
    pkg = target / "package.json"
    pkg.write_text('{"scripts": {"build": "vite build"}}\n', encoding="utf-8")
    pkg.chmod(0)
    try:
        proc, invocations = _run_snippet(tmp_path, "web")
    finally:
        pkg.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert proc.returncode != 0, "unreadable package.json must fail the step, not skip silently"
    assert "web/package.json" in proc.stderr
    assert invocations == []
