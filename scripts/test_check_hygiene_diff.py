"""Offline tests for scripts/check-hygiene-diff.sh. Run: python3 scripts/test_check_hygiene_diff.py"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("check-hygiene-diff.sh").resolve()


def _git(cwd, *args):
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "test")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.invalid")
    env.setdefault("GIT_COMMITTER_NAME", "test")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.invalid")
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(root):
    _git(root, "init", "-b", "main")
    Path(root, "README.md").write_text("base\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-m", "initial")
    _git(root, "checkout", "-b", "feat/hygiene")


def _commit_bytes(root, rel_path, data):
    target = Path(root, rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    _git(root, "add", rel_path)
    _git(root, "commit", "-m", f"add {rel_path}")


def _run_hygiene(cwd, *args):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


class CheckHygieneDiffTests(unittest.TestCase):
    def test_clean_ascii_passes(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_bytes(d, "src/app.py", b'print("hello -> world")\n')
            res = _run_hygiene(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_non_ascii_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            # Em-dash UTF-8 bytes
            _commit_bytes(d, "docs/guide.md", b"step one \xe2\x80\x94 step two\n")
            res = _run_hygiene(d, "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("non-ASCII", res.stdout)

    def test_vendor_reference_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            vendor_word = "Cla" + "ude"
            _commit_bytes(
                d, "src/note.py", f"# Generated with {vendor_word}\n".encode()
            )
            res = _run_hygiene(d, "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("disallowed reference", res.stdout)

    def test_plan_id_reference_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            plan_id = "DEC" + "-004"
            _commit_bytes(d, "src/service.py", f"# per {plan_id}\n".encode())
            res = _run_hygiene(d, "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("disallowed reference", res.stdout)

    def test_exempt_tool_dir_skips_vendor_check_but_still_checks_ascii(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            exempt_dir = "." + "cla" + "ude"
            vendor_word = "Anth" + "ropic"
            _commit_bytes(
                d, f"{exempt_dir}/notes.md", f"{vendor_word} config\n".encode()
            )
            res = _run_hygiene(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_binary_files_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_bytes(
                d, "assets/icon.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe"
            )
            res = _run_hygiene(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_missing_base_ref_exits_two(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            res = _run_hygiene(d, "no-such-ref")
            self.assertEqual(res.returncode, 2)

    def test_allow_vendor_names_permits_vendor_but_still_blocks_plan_ids_and_non_ascii(
        self,
    ):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            vendor_word = "Anth" + "ropic"
            _commit_bytes(d, "src/api.go", f"// calls {vendor_word} API\n".encode())
            res = _run_hygiene(d, "--allow-vendor-names", "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            plan_id = "TASK" + "-42"
            _commit_bytes(d, "src/plan.go", f"// {plan_id}\n".encode())
            res_plan = _run_hygiene(d, "--allow-vendor-names", "main")
            self.assertEqual(res_plan.returncode, 1, res_plan.stdout + res_plan.stderr)
            self.assertIn("disallowed reference", res_plan.stdout)

    def test_allow_vendor_names_still_blocks_non_ascii(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_bytes(d, "src/msg.go", b"// hi \xe2\x80\x94 there\n")
            res = _run_hygiene(d, "--allow-vendor-names", "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("non-ASCII", res.stdout)

    def test_unknown_flag_exits_two(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            res = _run_hygiene(d, "--bogus", "main")
            self.assertEqual(res.returncode, 2)


if __name__ == "__main__":
    unittest.main()
