"""Offline tests for scripts/check-secrets.sh. Run: python3 scripts/test_check_secrets.py"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("check-secrets.sh").resolve()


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
    _git(root, "checkout", "-b", "feat/test")


def _commit_file(root, rel_path, content):
    target = Path(root, rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(root, "add", rel_path)
    _git(root, "commit", "-m", f"add {rel_path}")


def _run_scanner(cwd, *args):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


class CheckSecretsTests(unittest.TestCase):
    def test_clean_change_passes(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(d, "src/app.py", 'greeting = "hello world"\n')
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("OK No secrets detected", res.stdout)

    def test_literal_secret_assignment_fails(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(d, "src/config.py", 'api_key = "live_token_abc123456"\n')
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("FAIL Potential secret assignment", res.stdout)

    def test_placeholders_and_env_lookups_pass(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            content = "\n".join(
                [
                    'api_key = "<api-key>"',
                    'password = "REPLACE_ME"',
                    'client_secret = "{{.ClientSecret}}"',
                    'auth_token = os.getenv("AUTH_TOKEN")',
                    "jwt_secret = process.env.JWT_SECRET",
                    "passwd = $DB_PASSWORD",
                ]
            )
            _commit_file(d, "src/settings.py", content + "\n")
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_private_key_block_fails_even_in_test_files(self):
        pem = (
            "-----BEGIN "
            + "RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END "
            + "RSA PRIVATE KEY-----\n"
        )
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(d, "tests/test_auth.py", f'KEY = """\n{pem}"""\n')
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("FAIL Private key block", res.stdout)

    def test_test_files_exempt_from_assignment_check(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(
                d, "tests/test_login.py", 'password = "fake_password_for_tests"\n'
            )
            _commit_file(
                d, "scripts/test_helper.py", 'api_key = "fake_key_for_unit_test"\n'
            )
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_network_profile_flags_mac_and_psk_but_allows_zero_and_broadcast(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(
                d, "net/safe.txt", "zero=00:00:00:00:00:00 bcast=ff:ff:ff:ff:ff:ff\n"
            )
            res_safe = _run_scanner(d, "--profile", "network", "main")
            self.assertEqual(res_safe.returncode, 0, res_safe.stdout + res_safe.stderr)

            _commit_file(d, "net/switch.cfg", "mac=aa:bb:cc:dd:ee:ff\n")
            # Code profile ignores MAC addresses.
            res_code = _run_scanner(d, "--profile", "code", "main")
            self.assertEqual(res_code.returncode, 0, res_code.stdout + res_code.stderr)
            # Network profile flags MAC addresses.
            res_net = _run_scanner(d, "--profile", "network", "main")
            self.assertEqual(res_net.returncode, 1, res_net.stdout + res_net.stderr)
            self.assertIn("FAIL MAC address", res_net.stdout)

    def test_network_profile_flags_psk(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(d, "net/wifi.cfg", 'psk="supersecretwifi123"\n')
            res = _run_scanner(d, "--profile=network", "main")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("FAIL Potential secret assignment", res.stdout)

    def test_excluded_secret_filenames_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            _commit_file(d, ".env", 'password="literal_value_12345"\n')
            _commit_file(d, "k8s/app-secret.yaml", 'api_key: "literal_value_12345"\n')
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_unknown_profile_exits_two(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            res = _run_scanner(d, "--profile", "unknown", "main")
            self.assertEqual(res.returncode, 2)
            self.assertIn("unknown profile", res.stderr)

    def test_missing_base_ref_exits_two(self):
        with tempfile.TemporaryDirectory() as d:
            _init_repo(d)
            res = _run_scanner(d, "does-not-exist")
            self.assertEqual(res.returncode, 2)
            self.assertIn("not found", res.stderr)

    def test_non_git_directory_exits_two(self):
        with tempfile.TemporaryDirectory() as d:
            res = _run_scanner(d, "main")
            self.assertEqual(res.returncode, 2)
            self.assertIn("not in a git repository", res.stderr)


if __name__ == "__main__":
    unittest.main()
