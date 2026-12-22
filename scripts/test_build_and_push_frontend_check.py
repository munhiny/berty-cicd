"""Offline tests for the Go+Node frontend build check in build-and-push.yml."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-and-push.yml"


def extract_frontend_build_snippet(workflow_text: str) -> str:
    lines = workflow_text.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if "Build frontend first if it exists" in line:
            start = idx
            break
    if start is None:
        raise AssertionError(
            "Could not locate frontend build check step in build-and-push.yml"
        )
    block: list[str] = []
    for line in lines[start:]:
        if line.strip().startswith("go vet"):
            break
        block.append(line)
    return textwrap.dedent("\n".join(block)) + "\n"


def run_snippet(
    tmp_path: Path, node_dir: str, workflow_text: str | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    text = (
        WORKFLOW_PATH.read_text(encoding="utf-8")
        if workflow_text is None
        else workflow_text
    )
    log_file = tmp_path / "npm.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    npm_stub = bin_dir / "npm"
    npm_stub.write_text(
        f'#!/usr/bin/env bash\necho "$PWD: npm $*" >> "{log_file}"\n',
        encoding="utf-8",
    )
    npm_stub.chmod(0o755)

    snippet = extract_frontend_build_snippet(text).replace(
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
        check=False,
    )
    invocations = (
        log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
    )
    return proc, invocations


class FrontendBuildCheckTests(unittest.TestCase):
    def test_runs_frontend_build_when_build_script_present(self) -> None:
        for node_dir in ("web", "./web", "apps/frontend"):
            with self.subTest(node_dir=node_dir):
                with tempfile.TemporaryDirectory() as td:
                    tmp_path = Path(td)
                    target = tmp_path / node_dir
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "package.json").write_text(
                        '{"name": "demo", "scripts": {"build": "vite build"}}\n',
                        encoding="utf-8",
                    )
                    proc, invocations = run_snippet(tmp_path, node_dir)
                    self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
                    self.assertEqual(
                        invocations,
                        [
                            f"{target.resolve()}: npm ci --ignore-scripts",
                            f"{target.resolve()}: npm run build",
                        ],
                    )

    def test_skips_frontend_build_when_no_build_script(self) -> None:
        for node_dir in ("app", "./app", "mobile/app"):
            with self.subTest(node_dir=node_dir):
                with tempfile.TemporaryDirectory() as td:
                    tmp_path = Path(td)
                    target = tmp_path / node_dir
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "package.json").write_text(
                        '{"name": "demo", "scripts": {"test": "jest"}}\n',
                        encoding="utf-8",
                    )
                    proc, invocations = run_snippet(tmp_path, node_dir)
                    self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
                    self.assertEqual(invocations, [])

    def test_fails_loudly_on_invalid_json_package_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            target = tmp_path / "web"
            target.mkdir()
            (target / "package.json").write_text("{not valid json\n", encoding="utf-8")
            proc, invocations = run_snippet(tmp_path, "web")
            self.assertNotEqual(
                proc.returncode,
                0,
                "invalid package.json must fail the step, not skip silently",
            )
            self.assertIn("web/package.json", proc.stderr)
            self.assertEqual(invocations, [])

    def test_fails_loudly_on_unreadable_package_json(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores chmod 000")
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            target = tmp_path / "web"
            target.mkdir()
            pkg = target / "package.json"
            pkg.write_text('{"scripts": {"build": "vite build"}}\n', encoding="utf-8")
            pkg.chmod(0)
            try:
                proc, invocations = run_snippet(tmp_path, "web")
            finally:
                pkg.chmod(stat.S_IRUSR | stat.S_IWUSR)
            self.assertNotEqual(
                proc.returncode,
                0,
                "unreadable package.json must fail the step, not skip silently",
            )
            self.assertIn("web/package.json", proc.stderr)
            self.assertEqual(invocations, [])

    def test_fails_loudly_on_non_object_json_package_json(self) -> None:
        for payload in ("null\n", "[]\n", "42\n"):
            with self.subTest(payload=payload.strip()):
                with tempfile.TemporaryDirectory() as td:
                    tmp_path = Path(td)
                    target = tmp_path / "web"
                    target.mkdir()
                    (target / "package.json").write_text(payload, encoding="utf-8")
                    proc, invocations = run_snippet(tmp_path, "web")
                    self.assertNotEqual(
                        proc.returncode,
                        0,
                        f"non-object package.json ({payload.strip()}) must fail, not skip",
                    )
                    self.assertIn("web/package.json", proc.stderr)
                    self.assertEqual(invocations, [])

    def test_uncaught_node_exit_1_is_never_treated_as_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            target = tmp_path / "web"
            target.mkdir()
            (target / "package.json").write_text('{"scripts": {}}\n', encoding="utf-8")
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir(exist_ok=True)
            node_stub = bin_dir / "node"
            node_stub.write_text(
                "#!/usr/bin/env bash\necho 'simulated uncaught error' >&2\nexit 1\n",
                encoding="utf-8",
            )
            node_stub.chmod(0o755)
            proc, invocations = run_snippet(tmp_path, "web")
            self.assertEqual(
                proc.returncode,
                1,
                "node exit code 1 (uncaught error) must fail the step, not skip",
            )
            self.assertEqual(invocations, [])


if __name__ == "__main__":
    unittest.main()
