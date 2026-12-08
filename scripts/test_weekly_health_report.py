"""Offline unit tests for scripts/weekly-health-report.py. Run: python3 scripts/test_weekly_health_report.py"""

import contextlib
import datetime
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("weekly-health-report.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("weekly_health_report", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WeeklyHealthReportTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def test_large_files_detected_and_lockfiles_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "big.py").write_text("x = 1\n" * 805, encoding="utf-8")
            (root / "small.py").write_text("x = 1\n" * 10, encoding="utf-8")
            (root / "package-lock.json").write_text("{}\n" * 1000, encoding="utf-8")
            (root / "uv.lock").write_text("x\n" * 1000, encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "dep.js").write_text(
                "a\n" * 1000, encoding="utf-8"
            )

            report = self.mod.scan_repo(root, today=datetime.date(2026, 12, 8))
            paths = [item["path"] for item in report["large_files"]]
            self.assertEqual(paths, ["big.py"])
            self.assertEqual(report["large_files"][0]["loc"], 805)

    def test_high_cyclomatic_complexity_detected(self):
        branches = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(16))
        src = (
            "def simple(x):\n"
            "    return x + 1\n\n"
            "def complex_fn(x):\n"
            f"{branches}\n"
            "    return -1\n"
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "mod.py").write_text(src, encoding="utf-8")
            report = self.mod.scan_repo(
                root, today=datetime.date(2026, 12, 8), max_cc=15
            )
            self.assertEqual(len(report["high_cc"]), 1)
            entry = report["high_cc"][0]
            self.assertEqual(entry["path"], "mod.py")
            self.assertEqual(entry["name"], "complex_fn")
            self.assertGreater(entry["cc"], 15)

    def test_vuln_ignore_expired_and_expiring_soon(self):
        today = datetime.date(2026, 12, 8)
        content = (
            "# comment\n"
            "GHSA-expired 2026-12-01 old waiver\n"
            "GHSA-soon 2026-12-20 expires in 12 days\n"
            "GHSA-ok 2027-02-01 plenty of time\n"
            "GHSA-bad not-a-date broken\n"
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / ".vuln-ignore").write_text(content, encoding="utf-8")
            report = self.mod.scan_repo(root, today=today, expiring_days=14)
            by_id = {item["id"]: item["status"] for item in report["vuln_ignores"]}
            self.assertEqual(by_id["GHSA-expired"], "expired")
            self.assertEqual(by_id["GHSA-soon"], "expiring")
            self.assertEqual(by_id["GHSA-bad"], "invalid")
            self.assertNotIn("GHSA-ok", by_id)

    def test_dead_code_baseline_counted(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / ".github").mkdir()
            (root / ".github" / "dead-code-baseline.txt").write_text(
                "# tracked legacy symbols\n\nsrc/a.py:12: unused function 'old_fn'\nsrc/b.py:44: unused var 'OLD'\n",
                encoding="utf-8",
            )
            report = self.mod.scan_repo(root, today=datetime.date(2026, 12, 8))
            self.assertEqual(len(report["dead_code_baseline"]), 2)

    def test_floating_docker_latest_tags_detected(self):
        dockerfile = (
            "FROM python:3.12-slim AS builder\n"
            "FROM alpine:latest AS runtime\n"
            "FROM --platform=$BUILDPLATFORM golang:1.23 AS gobuild\n"
            "FROM scratch\n"
            "FROM builder\n"
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "Dockerfile").write_text(dockerfile, encoding="utf-8")
            report = self.mod.scan_repo(root, today=datetime.date(2026, 12, 8))
            self.assertEqual(len(report["floating_docker"]), 1)
            self.assertIn("alpine:latest", report["floating_docker"][0]["image"])

    def test_unpinned_actions_and_missing_timeouts_detected(self):
        wf_bad = (
            "name: Bad\n"
            "on: [push]\n"
            "jobs:\n"
            "  lint:\n"
            "    runs-on: arc-runner-app\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "      - uses: actions/setup-go@v5\n"
            "  good:\n"
            "    runs-on: arc-runner-app\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            "      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5\n"
            "  caller:\n"
            "    uses: munhiny/berty-cicd/.github/workflows/vuln-check.yml@main\n"
            "    with:\n"
            "      runner-label: arc-runner-app\n"
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "ci.yml").write_text(wf_bad, encoding="utf-8")

            report = self.mod.scan_repo(root, today=datetime.date(2026, 12, 8))
            unpinned_uses = [u["uses"] for u in report["unpinned_actions"]]
            self.assertEqual(
                unpinned_uses, ["actions/checkout@v4", "actions/setup-go@v5"]
            )
            missing_jobs = [m["job"] for m in report["missing_timeouts"]]
            self.assertEqual(missing_jobs, ["lint"])

    def test_cli_writes_step_summary_and_github_output(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "Dockerfile").write_text("FROM ubuntu:latest\n", encoding="utf-8")
            step_summary = root / "step_summary.md"
            gh_output = root / "gh_output.txt"
            summary_file = root / "report.md"

            buf = io.StringIO()
            old_env = os.environ.get("GITHUB_STEP_SUMMARY")
            os.environ["GITHUB_STEP_SUMMARY"] = str(step_summary)
            try:
                with contextlib.redirect_stdout(buf):
                    rc = self.mod.main(
                        [
                            "--root",
                            str(root),
                            "--today",
                            "2026-12-08",
                            "--summary-file",
                            str(summary_file),
                            "--github-output",
                            str(gh_output),
                        ]
                    )
            finally:
                if old_env is None:
                    os.environ.pop("GITHUB_STEP_SUMMARY", None)
                else:
                    os.environ["GITHUB_STEP_SUMMARY"] = old_env

            self.assertEqual(rc, 0)
            self.assertIn(
                "Weekly Health Report", step_summary.read_text(encoding="utf-8")
            )
            self.assertIn("ubuntu:latest", summary_file.read_text(encoding="utf-8"))
            out_kv = gh_output.read_text(encoding="utf-8")
            self.assertIn("has_findings=true", out_kv)
            self.assertIn("total_findings=1", out_kv)


if __name__ == "__main__":
    unittest.main()
