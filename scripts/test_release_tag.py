#!/usr/bin/env python3
"""Offline tests (including break tests) for scripts/release-tag.sh."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release-tag.sh"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _make_fake_gh(bin_dir: Path, responses: dict[str, tuple[int, str]]) -> Path:
    """Create a fake `gh` CLI that answers `gh api <endpoint>` from a JSON map."""
    resp_file = bin_dir / "gh_responses.json"
    resp_file.write_text(json.dumps(responses), encoding="utf-8")
    gh_path = bin_dir / "gh"
    gh_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"data = json.loads(open({str(resp_file)!r}, encoding='utf-8').read())\n"
        "args = sys.argv[1:]\n"
        "if len(args) >= 2 and args[0] == 'api':\n"
        "    endpoint = args[1]\n"
        "    if endpoint in data:\n"
        "        rc, out = data[endpoint]\n"
        "        sys.stdout.write(out)\n"
        "        sys.exit(rc)\n"
        "    sys.stderr.write(f'fake gh: unexpected endpoint {endpoint}\\n')\n"
        "    sys.exit(1)\n"
        "sys.stderr.write(f'fake gh: unexpected args {args!r}\\n')\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    gh_path.chmod(gh_path.stat().st_mode | stat.S_IXUSR)
    return gh_path


class ReleaseTagTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="release-tag-test-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.origin = self.base / "origin.git"
        self.repo = self.base / "work"
        self.bin_dir = self.base / "bin"
        self.bin_dir.mkdir()

        self.git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test Author",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test Author",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "GUARD_PUSH_MAIN_ALLOW": "1",
        }
        _git(
            self.base,
            "init",
            "--bare",
            "--initial-branch=main",
            str(self.origin),
            env=self.git_env,
        )
        _git(self.base, "clone", str(self.origin), str(self.repo), env=self.git_env)

        (self.repo / "README.md").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "README.md", env=self.git_env)
        _git(self.repo, "commit", "-m", "initial", env=self.git_env)
        self.sha1 = _git(self.repo, "rev-parse", "HEAD", env=self.git_env)

        (self.repo / "README.md").write_text("v2\n", encoding="utf-8")
        _git(self.repo, "add", "README.md", env=self.git_env)
        _git(self.repo, "commit", "-m", "second", env=self.git_env)
        self.sha2 = _git(self.repo, "rev-parse", "HEAD", env=self.git_env)
        _git(self.repo, "push", "origin", "main", env=self.git_env)

        # Create a commit on a feature branch that is NOT on origin/main.
        _git(self.repo, "checkout", "-b", "feat/unmerged", env=self.git_env)
        (self.repo / "feature.txt").write_text("unmerged\n", encoding="utf-8")
        _git(self.repo, "add", "feature.txt", env=self.git_env)
        _git(self.repo, "commit", "-m", "unmerged feature", env=self.git_env)
        self.unmerged_sha = _git(self.repo, "rev-parse", "HEAD", env=self.git_env)
        _git(self.repo, "checkout", "main", env=self.git_env)

    def _cicd_runs_payload(
        self,
        sha: str,
        *,
        status: str = "completed",
        conclusion: str = "success",
        path: str = ".github/workflows/ci.yml",
    ) -> str:
        return json.dumps(
            {
                "total_count": 1,
                "workflow_runs": [
                    {
                        "id": 51093869650,
                        "name": "CI",
                        "path": path,
                        "head_sha": sha,
                        "status": status,
                        "conclusion": conclusion,
                    }
                ],
            }
        )

    def _caller_run_payload(
        self,
        run_id: int,
        cicd_sha: str,
        *,
        status: str = "completed",
        conclusion: str = "success",
        workflow_path: str = "munhiny/berty-cicd/.github/workflows/app-ci.yml@main",
    ) -> str:
        return json.dumps(
            {
                "id": run_id,
                "name": "CI",
                "head_sha": "ff6db15c02cec4c7e0121f252e629ea87188d67f",
                "status": status,
                "conclusion": conclusion,
                "referenced_workflows": [
                    {
                        "path": workflow_path,
                        "ref": "refs/heads/main",
                        "sha": cicd_sha,
                    }
                ],
            }
        )

    def _run_script(
        self,
        args: list[str],
        responses: dict[str, tuple[int, str]],
    ) -> subprocess.CompletedProcess[str]:
        _make_fake_gh(self.bin_dir, responses)
        env = {
            **self.git_env,
            "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}",
        }
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _good_responses(
        self,
        sha: str,
        caller_repo: str = "munhiny/berty-api",
        run_id: int = 51090191501,
    ) -> dict[str, tuple[int, str]]:
        return {
            f"repos/munhiny/berty-cicd/actions/runs?head_sha={sha}&per_page=50": (
                0,
                self._cicd_runs_payload(sha),
            ),
            f"repos/{caller_repo}/actions/runs/{run_id}": (
                0,
                self._caller_run_payload(run_id, sha),
            ),
        }

    def test_happy_path_moves_annotated_tag_on_origin_and_refuses_noop(self) -> None:
        res = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            self._good_responses(self.sha2),
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        origin_tag = _git(self.origin, "rev-parse", "v1^{commit}", env=self.git_env)
        self.assertEqual(origin_tag, self.sha2)
        obj_type = _git(self.origin, "cat-file", "-t", "refs/tags/v1", env=self.git_env)
        self.assertEqual(obj_type, "tag")

        # Re-running when v1 already points to sha2 must refuse a no-op force-push.
        res_dup = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            self._good_responses(self.sha2),
        )
        self.assertNotEqual(res_dup.returncode, 0)
        self.assertIn("already points", res_dup.stderr)

    def test_dry_run_validates_without_mutating_tags(self) -> None:
        res = self._run_script(
            [
                "--dry-run",
                "--caller-repo",
                "munhiny/berty-api",
                "--caller-run",
                "51090191501",
            ],
            self._good_responses(self.sha2),
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("dry-run", res.stdout.lower())
        tags = _git(self.origin, "tag", "-l", env=self.git_env)
        self.assertEqual(tags, "")

    def test_refuses_dirty_working_tree(self) -> None:
        (self.repo / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        res = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            self._good_responses(self.sha2),
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("working tree is not clean", res.stderr)
        self.assertEqual(_git(self.origin, "tag", "-l", env=self.git_env), "")

    def test_refuses_commit_not_on_origin_main(self) -> None:
        res = self._run_script(
            [
                "--sha",
                self.unmerged_sha,
                "--caller-repo",
                "munhiny/berty-api",
                "--caller-run",
                "51090191501",
            ],
            self._good_responses(self.unmerged_sha),
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("origin/main", res.stderr)
        self.assertEqual(_git(self.origin, "tag", "-l", env=self.git_env), "")

    def test_refuses_invalid_sha_format(self) -> None:
        res = self._run_script(
            [
                "--sha",
                "not-a-sha",
                "--caller-repo",
                "munhiny/berty-api",
                "--caller-run",
                "51090191501",
            ],
            {},
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("40-character", res.stderr)

    def test_refuses_red_or_missing_cicd_ci(self) -> None:
        bad_ci = {
            f"repos/munhiny/berty-cicd/actions/runs?head_sha={self.sha2}&per_page=50": (
                0,
                self._cicd_runs_payload(self.sha2, conclusion="failure"),
            ),
            "repos/munhiny/berty-api/actions/runs/51090191501": (
                0,
                self._caller_run_payload(51090191501, self.sha2),
            ),
        }
        res = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            bad_ci,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ci.yml", res.stderr)
        self.assertEqual(_git(self.origin, "tag", "-l", env=self.git_env), "")

    def test_refuses_red_caller_run(self) -> None:
        bad_caller = {
            f"repos/munhiny/berty-cicd/actions/runs?head_sha={self.sha2}&per_page=50": (
                0,
                self._cicd_runs_payload(self.sha2),
            ),
            "repos/munhiny/berty-api/actions/runs/51090191501": (
                0,
                self._caller_run_payload(51090191501, self.sha2, conclusion="failure"),
            ),
        }
        res = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            bad_caller,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("caller run", res.stderr)

    def test_refuses_caller_run_for_different_commit(self) -> None:
        wrong_sha_caller = {
            f"repos/munhiny/berty-cicd/actions/runs?head_sha={self.sha2}&per_page=50": (
                0,
                self._cicd_runs_payload(self.sha2),
            ),
            "repos/munhiny/berty-api/actions/runs/51090191501": (
                0,
                self._caller_run_payload(51090191501, self.sha1),
            ),
        }
        res = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            wrong_sha_caller,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("did not execute", res.stderr)
        self.assertEqual(_git(self.origin, "tag", "-l", env=self.git_env), "")

    def test_refuses_missing_caller_flags_without_rollback(self) -> None:
        res = self._run_script([], self._good_responses(self.sha2))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("--caller-repo", res.stderr)

    def test_rollback_moves_tag_back_and_still_enforces_main_and_green_ci(self) -> None:
        # First release sha2.
        res1 = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            self._good_responses(self.sha2),
        )
        self.assertEqual(res1.returncode, 0, res1.stderr + res1.stdout)
        self.assertEqual(
            _git(self.origin, "rev-parse", "v1^{commit}", env=self.git_env), self.sha2
        )

        # Rollback to unmerged commit must be refused.
        res_bad = self._run_script(
            ["--rollback", self.unmerged_sha],
            {
                f"repos/munhiny/berty-cicd/actions/runs?head_sha={self.unmerged_sha}&per_page=50": (
                    0,
                    self._cicd_runs_payload(self.unmerged_sha),
                ),
            },
        )
        self.assertNotEqual(res_bad.returncode, 0)
        self.assertEqual(
            _git(self.origin, "rev-parse", "v1^{commit}", env=self.git_env), self.sha2
        )

        # Rollback to sha1 with green CI succeeds without requiring a fresh caller run.
        res_rb = self._run_script(
            ["--rollback", self.sha1],
            {
                f"repos/munhiny/berty-cicd/actions/runs?head_sha={self.sha1}&per_page=50": (
                    0,
                    self._cicd_runs_payload(self.sha1),
                ),
            },
        )
        self.assertEqual(res_rb.returncode, 0, res_rb.stderr + res_rb.stdout)
        self.assertEqual(
            _git(self.origin, "rev-parse", "v1^{commit}", env=self.git_env), self.sha1
        )

    def test_refuses_malformed_gh_json(self) -> None:
        res = self._run_script(
            ["--caller-repo", "munhiny/berty-api", "--caller-run", "51090191501"],
            {
                f"repos/munhiny/berty-cicd/actions/runs?head_sha={self.sha2}&per_page=50": (
                    0,
                    "{not valid json",
                ),
            },
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("invalid JSON", res.stderr)
        self.assertEqual(_git(self.origin, "tag", "-l", env=self.git_env), "")


if __name__ == "__main__":
    unittest.main()
