"""Offline checks for check-vulns.py: the ignore file, lock detection, and
what blocks. Run: python3 scripts/test_check_vulns.py"""

import contextlib
import datetime
import hashlib
import importlib.util
import io
import re
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

spec = importlib.util.spec_from_file_location(
    "check_vulns", Path(__file__).with_name("check-vulns.py")
)
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)


def finding(severity, shipped=True, ids=("GHSA-aaaa-bbbb-cccc",), fix=""):
    return cv.Finding(
        ".", "pypi", "pkg", "1.0", list(ids), severity, shipped, "title", fix
    )


class Blocking(unittest.TestCase):
    def test_high_critical_and_unknown_block_when_shipped(self):
        for sev in ("high", "critical", "unknown"):
            self.assertTrue(finding(sev).blocks(False), sev)
        for sev in ("moderate", "low"):
            self.assertFalse(finding(sev).blocks(False), sev)

    def test_dev_only_blocks_only_with_all_deps(self):
        f = finding("critical", shipped=False)
        self.assertFalse(f.blocks(False))
        self.assertTrue(f.blocks(True))

    def test_an_ignored_finding_never_blocks(self):
        f = finding("critical")
        f.ignored = "accepted"
        self.assertFalse(f.blocks(True))

    def test_a_group_takes_the_worst_severity_and_the_highest_fix(self):
        g = cv.Group(
            [
                finding("moderate", fix="2.9.0"),
                finding("critical", ids=("GHSA-x",), fix="2.10.1"),
            ]
        )
        self.assertEqual(g.severity, "critical")
        self.assertTrue(g.blocks(False))
        self.assertIn("fix: 2.10.1", g.line())

    def test_finding_has_no_dead_line_method(self):
        self.assertFalse(hasattr(cv.Finding, "line"))

    def test_proj_hash_is_deterministic_sha256_prefix(self):
        expected = hashlib.sha256(b"services/api").hexdigest()[:16]
        self.assertEqual(cv.proj_hash("services/api"), expected)
        self.assertEqual(cv.proj_hash("services/api"), cv.proj_hash("services/api"))


class NpmAdvisories(unittest.TestCase):
    VULNS: ClassVar[dict[str, dict[str, object]]] = {
        "expo": {"severity": "high", "via": ["@expo/cli"], "range": "*"},
        "@expo/cli": {"severity": "high", "via": ["node-forge", "zod"], "range": "*"},
        "node-forge": {
            "severity": "high",
            "via": [
                {
                    "url": "https://github.com/advisories/GHSA-aaaa",
                    "title": "forge",
                    "severity": "high",
                    "name": "node-forge",
                }
            ],
        },
        "zod": {
            "severity": "high",
            "via": [
                {
                    "url": "https://github.com/advisories/GHSA-bbbb",
                    "title": "zod",
                    "severity": "high",
                    "name": "zod",
                },
                {
                    "url": "https://github.com/advisories/GHSA-cccc",
                    "title": "zod2",
                    "severity": "moderate",
                    "name": "zod",
                },
            ],
        },
    }

    def test_a_package_flagged_through_others_carries_their_advisories(self):
        urls = sorted(
            a["url"].rsplit("/", 1)[-1] for a in cv.npm_advisories(self.VULNS, "expo")
        )
        self.assertEqual(urls, ["GHSA-aaaa", "GHSA-bbbb", "GHSA-cccc"])

    def test_cycles_terminate(self):
        vulns = {"a": {"via": ["b"]}, "b": {"via": ["a"]}}
        self.assertEqual(cv.npm_advisories(vulns, "a"), [])


class IgnoreFile(unittest.TestCase):
    def read(self, text, today=datetime.date(2026, 10, 25), expiring_days=0):
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".vuln-ignore").write_text(text)
            if expiring_days:
                return cv.read_ignores(d, today, expiring_days=expiring_days)
            return cv.read_ignores(d, today)

    def test_active_entry(self):
        active, problems = self.read(
            "GHSA-1 2026-12-01 not reachable from the server\n"
        )
        self.assertEqual(problems, [])
        self.assertIn("GHSA-1", active)

    def test_expired_entry_is_reported_and_inactive(self):
        active, problems = self.read("GHSA-1 2026-10-01 old reason\n")
        self.assertEqual(active, {})
        self.assertIn("expired", problems[0])

    def test_expiring_soon_reported_when_flag_enabled_and_stays_active(self):
        today = datetime.date(2026, 10, 25)
        text = (
            "GHSA-today 2026-10-25 expires today\n"
            "GHSA-soon 2026-11-08 expires in 14 days\n"
            "GHSA-later 2026-11-09 expires in 15 days\n"
        )
        # Default (off) emits no expiry warnings.
        active_default, problems_default = self.read(text, today=today, expiring_days=0)
        self.assertEqual(
            sorted(active_default), ["GHSA-later", "GHSA-soon", "GHSA-today"]
        )
        self.assertEqual(problems_default, [])

        # Enabled for 14 days warns on 0-day and 14-day entries, stays silent on 15-day entry,
        # and keeps all three entries active.
        active, problems = self.read(text, today=today, expiring_days=14)
        self.assertEqual(sorted(active), ["GHSA-later", "GHSA-soon", "GHSA-today"])
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("GHSA-today" in p and "expires" in p for p in problems))
        self.assertTrue(any("GHSA-soon" in p and "expires" in p for p in problems))
        self.assertFalse(any("GHSA-later" in p for p in problems))

    def test_cli_check_expiring_days_exits_zero_and_warns(self):
        soon = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".vuln-ignore").write_text(
                f"GHSA-soon {soon} pending upstream release\n"
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cv.main(["--root", d, "--check-expiring-days", "14"])
            self.assertEqual(rc, 0)
            self.assertIn("GHSA-soon", buf.getvalue())
            self.assertIn("WARN", buf.getvalue())

    def test_missing_reason_or_bad_date(self):
        _, p1 = self.read("GHSA-1 2026-12-01\n")
        _, p2 = self.read("GHSA-1 soon because\n")
        self.assertIn("reason is required", p1[0])
        self.assertIn("expected", p2[0])

    def test_comments_and_blank_lines(self):
        active, problems = self.read("# accepted risks\n\nGHSA-1 2026-12-01 reason\n")
        self.assertEqual((len(active), problems), (1, []))


class Locks(unittest.TestCase):
    def test_a_hashed_lock_is_used_as_written(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "requirements.txt")
            p.write_text(
                "# lock\ntorch==2.8.0+cpu --hash=sha256:aa \\\n    --hash=sha256:bb\nidna==3.20 --hash=sha256:cc\n"
                "--extra-index-url https://download.pytorch.org/whl/cpu\n"
            )
            self.assertEqual(cv.pinned_lines(p), ["torch==2.8.0+cpu", "idna==3.20"])

    def test_a_file_without_hashes_is_resolved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "requirements.txt")
            p.write_text("fastapi==0.115.0\n")
            self.assertIsNone(cv.pinned_lines(p))

    def test_discovery_skips_vendored_trees(self):
        with tempfile.TemporaryDirectory() as d:
            for rel in (
                "package-lock.json",
                "web/package-lock.json",
                "node_modules/x/package-lock.json",
                "svc/uv.lock",
                "svc/requirements.txt",
                "tools/requirements-dev.txt",
                ".venv/lib/go.mod",
                "go.mod",
            ):
                Path(d, rel).parent.mkdir(parents=True, exist_ok=True)
                Path(d, rel).write_text("")
            node, uv, reqs, go = cv.discover(Path(d))

            def names(ps):
                return sorted(str(Path(p).relative_to(d)) for p in ps)

            self.assertEqual(names(node), [".", "web"])
            self.assertEqual(names(uv), ["svc"])
            self.assertEqual(names(reqs), ["tools/requirements-dev.txt"])
            self.assertEqual(names(go), ["."])


class ToolPinningTests(unittest.TestCase):
    """Guardrails ensuring shared workflows and check-vulns.py pin all tool versions."""

    EXACT_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
    EXACT_VULTURE_OR_TOOL_RE = re.compile(
        r"^[a-z0-9_-]+(?:@|==)[0-9]+\.[0-9]+(?:\.[0-9]+)?$"
    )
    DIGEST_IMAGE_RE = re.compile(r"@sha256:[0-9a-f]{64}$")

    def test_check_vulns_pins_pip_audit_and_govulncheck(self) -> None:
        src = (Path(__file__).resolve().parent / "check-vulns.py").read_text(
            encoding="utf-8"
        )
        m_pa = re.search(r'"uvx",\s*"([^"]+)"', src)
        self.assertIsNotNone(m_pa, "check-vulns.py missing uvx pip-audit call")
        self.assertRegex(
            m_pa.group(1),
            r"^pip-audit==[0-9]+\.[0-9]+\.[0-9]+$",
            f"pip-audit must be pinned to exact X.Y.Z, got {m_pa.group(1)!r}",
        )
        m_gv = re.search(r'"(golang\.org/x/vuln/cmd/govulncheck@[^"]+)"', src)
        self.assertIsNotNone(m_gv, "check-vulns.py missing govulncheck call")
        self.assertRegex(
            m_gv.group(1),
            r"^golang\.org/x/vuln/cmd/govulncheck@v[0-9]+\.[0-9]+\.[0-9]+$",
            f"govulncheck must be pinned to exact @vX.Y.Z, got {m_gv.group(1)!r}",
        )

    def test_workflows_pin_uv_node_go_uvx_and_docker_linters(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        wf_files = sorted((repo / ".github" / "workflows").glob("*.yml"))
        self.assertTrue(wf_files)

        uv_steps = 0
        node_steps = 0
        go_steps = 0
        uvx_calls = 0
        docker_linters = 0
        for wf in wf_files:
            lines = wf.read_text(encoding="utf-8").splitlines()
            for idx, line in enumerate(lines):
                if re.search(r"uses:\s*astral-sh/setup-uv@", line):
                    uv_steps += 1
                    indent = len(line) - len(line.lstrip())
                    block = []
                    for nxt in lines[idx + 1 : idx + 10]:
                        if (
                            nxt.strip()
                            and (len(nxt) - len(nxt.lstrip())) <= indent
                            and nxt.lstrip().startswith("- ")
                        ):
                            break
                        block.append(nxt)
                    m_ver = re.search(
                        r'^\s*version:\s*["\']?([^"\'\s#]+)["\']?',
                        "\n".join(block),
                        flags=re.MULTILINE,
                    )
                    self.assertIsNotNone(
                        m_ver, f"{wf.name}:{idx + 1}: setup-uv missing with.version"
                    )
                    self.assertRegex(
                        m_ver.group(1),
                        self.EXACT_SEMVER_RE,
                        f"{wf.name}:{idx + 1}: bad uv version",
                    )

                m_node = re.search(
                    r'^\s*node-version:\s*["\']?([^"\'\s#]+)["\']?', line
                )
                if m_node:
                    node_steps += 1
                    self.assertRegex(
                        m_node.group(1),
                        self.EXACT_SEMVER_RE,
                        f"{wf.name}:{idx + 1}: bad node-version",
                    )

                m_go = re.search(r'^\s*go-version:\s*["\']?([^"\'\s#]+)["\']?', line)
                if m_go:
                    go_steps += 1
                    self.assertRegex(
                        m_go.group(1),
                        self.EXACT_SEMVER_RE,
                        f"{wf.name}:{idx + 1}: bad go-version",
                    )

                for m_uvx in re.finditer(r"\buvx\s+([^\s)\"']+)", line):
                    uvx_calls += 1
                    self.assertRegex(
                        m_uvx.group(1),
                        self.EXACT_VULTURE_OR_TOOL_RE,
                        f"{wf.name}:{idx + 1}: unpinned uvx tool {m_uvx.group(1)!r}",
                    )

                if re.search(r"\bnpx\s+tsc\b", line):
                    self.fail(
                        f"{wf.name}:{idx + 1}: use npx --no-install tsc instead of bare npx tsc"
                    )

                for m_img in re.finditer(
                    r"\b((?:koalaman/shellcheck-alpine|hadolint/hadolint):[^\s\"']+)",
                    line,
                ):
                    docker_linters += 1
                    self.assertRegex(
                        m_img.group(1),
                        self.DIGEST_IMAGE_RE,
                        f"{wf.name}:{idx + 1}: linter image {m_img.group(1)!r} missing @sha256 digest",
                    )

        self.assertGreaterEqual(uv_steps, 5)
        self.assertGreaterEqual(node_steps, 3)
        self.assertGreaterEqual(go_steps, 1)
        self.assertGreaterEqual(uvx_calls, 4)
        self.assertGreaterEqual(docker_linters, 3)

    def test_pin_regexes_reject_floating_specs(self) -> None:
        for bad in ("22", "22.x", "stable", "latest", ""):
            self.assertIsNone(self.EXACT_SEMVER_RE.match(bad))
        for bad_tool in ("ruff", "mypy", "vulture", "pip-audit", "ruff>=0.13"):
            self.assertIsNone(self.EXACT_VULTURE_OR_TOOL_RE.match(bad_tool))
        self.assertIsNone(
            self.DIGEST_IMAGE_RE.search("koalaman/shellcheck-alpine:v0.10.0")
        )


if __name__ == "__main__":
    unittest.main()
