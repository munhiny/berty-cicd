#!/usr/bin/env python3
"""Weekly repository health audit (stdlib Python).

Scans a repository for structural hygiene and maintenance drift:
  - Files exceeding --max-loc lines (default 800)
  - Python functions with AST cyclomatic complexity exceeding --max-cc (default 15)
  - .vuln-ignore entries expired or expiring within --expiring-days (default 14)
  - Remaining entries in .github/dead-code-baseline.txt
  - Floating Docker :latest tags in Dockerfiles
  - Unpinned GitHub Action tags (e.g. @v4, @v5) in .github/workflows/
  - Jobs with runs-on missing timeout-minutes in .github/workflows/

Writes a Markdown report to stdout, to --summary-file if specified, and appends
to $GITHUB_STEP_SUMMARY when running inside GitHub Actions.
"""

import argparse
import ast
import datetime
import os
import re
import sys
from pathlib import Path

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "vendor",
    "dist",
    "build",
    "__pycache__",
    ".berty-cicd",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}

SKIP_LOC_FILES = {
    "package-lock.json",
    "uv.lock",
    "go.sum",
    "Cargo.lock",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
}

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*['\"]?([^'\"#\s]+)['\"]?")
JOB_KEY_RE = re.compile(r"^([ \t]+)([A-Za-z0-9_-]+):\s*(?:#.*)?$")


def iter_repo_files(root):
    root_path = Path(root)
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(
            n for n in dirnames if n not in SKIP_DIRS and not n.startswith(".venv")
        )
        here = Path(dirpath)
        for name in sorted(filenames):
            yield here / name


def _is_binary(raw):
    return b"\x00" in raw[:8192]


def find_large_files(root, max_loc=800):
    root_path = Path(root)
    out = []
    for path in iter_repo_files(root_path):
        if path.name in SKIP_LOC_FILES or not path.is_file():
            continue
        raw = path.read_bytes()
        if _is_binary(raw):
            continue
        loc = raw.count(b"\n") + (1 if raw and not raw.endswith(b"\n") else 0)
        if loc > max_loc:
            out.append({"path": path.relative_to(root_path).as_posix(), "loc": loc})
    out.sort(key=lambda item: (-item["loc"], item["path"]))
    return out


def _branch_increment(node):
    if isinstance(
        node, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler)
    ):
        return 1
    if isinstance(node, ast.comprehension):
        return 1 + len(node.ifs)
    if isinstance(node, ast.BoolOp):
        return max(0, len(node.values) - 1)
    if hasattr(ast, "match_case") and isinstance(node, ast.match_case):
        is_wild = (
            isinstance(node.pattern, ast.MatchAs)
            and node.pattern.name is None
            and node.guard is None
        )
        return 0 if is_wild else 1
    return 0


def _function_cc(fn_node):
    cc = 1
    stack = list(fn_node.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        cc += _branch_increment(node)
        stack.extend(ast.iter_child_nodes(node))
    return cc


def find_high_cc(root, max_cc=15):
    root_path = Path(root)
    out = []
    for path in iter_repo_files(root_path):
        if path.suffix != ".py" or not path.is_file():
            continue
        rel = path.relative_to(root_path).as_posix()
        try:
            tree = ast.parse(
                path.read_text(encoding="utf-8", errors="replace"), filename=rel
            )
        except SyntaxError as exc:
            print(
                f"weekly-health: skipping unparseable python file {rel}: {exc}",
                file=sys.stderr,
            )
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                cc = _function_cc(node)
                if cc > max_cc:
                    out.append(
                        {"path": rel, "line": node.lineno, "name": node.name, "cc": cc}
                    )
    out.sort(key=lambda item: (-item["cc"], item["path"], item["line"]))
    return out


def scan_vuln_ignores(root, today, expiring_days=14):
    path = Path(root) / ".vuln-ignore"
    out = []
    if not path.is_file():
        return out
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split(None, 2)
        advisory_id = parts[0]
        try:
            expires = datetime.date.fromisoformat(parts[1])
        except (IndexError, ValueError):
            out.append(
                {
                    "line": lineno,
                    "id": advisory_id,
                    "status": "invalid",
                    "detail": "invalid date format",
                }
            )
            continue
        if len(parts) < 3:
            out.append(
                {
                    "line": lineno,
                    "id": advisory_id,
                    "status": "invalid",
                    "detail": "missing reason",
                }
            )
        elif expires < today:
            out.append(
                {
                    "line": lineno,
                    "id": advisory_id,
                    "status": "expired",
                    "detail": f"expired on {expires}",
                }
            )
        else:
            remaining = (expires - today).days
            if remaining <= expiring_days:
                out.append(
                    {
                        "line": lineno,
                        "id": advisory_id,
                        "status": "expiring",
                        "detail": f"expires on {expires} (in {remaining} day(s))",
                    }
                )
    return out


def scan_dead_code_baseline(root):
    path = Path(root) / ".github" / "dead-code-baseline.txt"
    if not path.is_file():
        return []
    entries = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        ln = raw.strip()
        if ln and not ln.startswith("#"):
            entries.append(ln)
    return entries


def _is_dockerfile(path):
    name = path.name
    return (
        name == "Dockerfile"
        or name.startswith("Dockerfile.")
        or name.endswith(".Dockerfile")
    )


def _parse_from_image(line):
    tokens = line.split()
    idx = 1
    while idx < len(tokens) and tokens[idx].startswith("--"):
        idx += 1
    if idx >= len(tokens):
        return None, None
    image = tokens[idx]
    alias = None
    if idx + 2 < len(tokens) and tokens[idx + 1].upper() == "AS":
        alias = tokens[idx + 2].lower()
    return image, alias


def _is_floating_image(image, aliases):
    lower_img = image.lower()
    if lower_img == "scratch" or lower_img in aliases or "$" in image:
        return False
    if "@sha256:" in lower_img:
        return False
    base_part = image.split("@", 1)[0]
    return lower_img.endswith(":latest") or ":" not in base_part.rsplit("/", 1)[-1]


def find_floating_docker(root):
    root_path = Path(root)
    out = []
    for path in iter_repo_files(root_path):
        if not _is_dockerfile(path) or not path.is_file():
            continue
        rel = path.relative_to(root_path).as_posix()
        aliases = set()
        for lineno, raw in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            ln = raw.strip()
            if not ln.upper().startswith("FROM "):
                continue
            image, alias = _parse_from_image(ln)
            if not image:
                continue
            if alias:
                aliases.add(alias)
            if _is_floating_image(image, aliases):
                out.append({"path": rel, "line": lineno, "image": image})
    return out


def _scan_workflow_jobs_for_timeouts(rel, lines):
    missing = []
    state = {
        "in_jobs": False,
        "job_indent": None,
        "job": None,
        "runs_on": False,
        "timeout": False,
    }

    def flush():
        if state["job"] and state["runs_on"] and not state["timeout"]:
            missing.append({"path": rel, "job": state["job"]})

    def reset_job(name=None):
        flush()
        state["job"] = name
        state["runs_on"] = False
        state["timeout"] = False

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            reset_job()
            state["in_jobs"] = stripped == "jobs:"
            state["job_indent"] = None
            continue
        if not state["in_jobs"]:
            continue
        m = JOB_KEY_RE.match(raw)
        if state["job_indent"] is None and m:
            state["job_indent"] = indent
        if indent == state["job_indent"]:
            if m:
                reset_job(m.group(2))
        elif state["job"] and indent > state["job_indent"]:
            state["runs_on"] = state["runs_on"] or stripped.startswith("runs-on:")
            state["timeout"] = state["timeout"] or stripped.startswith(
                "timeout-minutes:"
            )
    flush()
    return missing


def scan_workflows(root):
    root_path = Path(root)
    wf_dir = root_path / ".github" / "workflows"
    unpinned = []
    missing_timeouts = []
    if not wf_dir.is_dir():
        return unpinned, missing_timeouts
    wf_files = sorted(
        p for p in wf_dir.iterdir() if p.is_file() and p.suffix in (".yml", ".yaml")
    )
    for path in wf_files:
        rel = path.relative_to(root_path).as_posix()
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for lineno, raw in enumerate(lines, 1):
            m = USES_RE.match(raw)
            if not m:
                continue
            target = m.group(1)
            if (
                target.startswith(("./", "docker://"))
                or "/.github/workflows/" in target
            ):
                continue
            ref = target.rsplit("@", 1)[1] if "@" in target else ""
            if not SHA40_RE.match(ref):
                unpinned.append({"path": rel, "line": lineno, "uses": target})
        missing_timeouts.extend(_scan_workflow_jobs_for_timeouts(rel, lines))
    return unpinned, missing_timeouts


def scan_repo(root, today=None, max_loc=800, max_cc=15, expiring_days=14):
    today = today or datetime.date.today()
    unpinned, missing_timeouts = scan_workflows(root)
    return {
        "large_files": find_large_files(root, max_loc=max_loc),
        "high_cc": find_high_cc(root, max_cc=max_cc),
        "vuln_ignores": scan_vuln_ignores(
            root, today=today, expiring_days=expiring_days
        ),
        "dead_code_baseline": scan_dead_code_baseline(root),
        "floating_docker": find_floating_docker(root),
        "unpinned_actions": unpinned,
        "missing_timeouts": missing_timeouts,
    }


def _total_findings(report):
    return sum(len(v) for v in report.values())


def render_markdown(report, max_loc=800, max_cc=15, expiring_days=14):
    lines = [
        "## Weekly Health Report",
        "",
        "| Check | Count |",
        "|-------|-------|",
        f"| Files > {max_loc} LOC | {len(report['large_files'])} |",
        f"| Python functions CC > {max_cc} | {len(report['high_cc'])} |",
        f"| .vuln-ignore expired/expiring ({expiring_days}d) | {len(report['vuln_ignores'])} |",
        f"| Dead-code baseline entries | {len(report['dead_code_baseline'])} |",
        f"| Floating Docker tags | {len(report['floating_docker'])} |",
        f"| Unpinned GitHub Actions | {len(report['unpinned_actions'])} |",
        f"| Jobs missing timeout-minutes | {len(report['missing_timeouts'])} |",
        "",
    ]
    if _total_findings(report) == 0:
        lines.append("All weekly health checks are clean.")
        return "\n".join(lines) + "\n"

    sections = [
        (
            f"Files > {max_loc} LOC",
            [f"- `{x['path']}` ({x['loc']} LOC)" for x in report["large_files"]],
        ),
        (
            f"Python functions with CC > {max_cc}",
            [
                f"- `{x['path']}:{x['line']}` `{x['name']}` (CC={x['cc']})"
                for x in report["high_cc"]
            ],
        ),
        (
            f".vuln-ignore expired or expiring within {expiring_days} days",
            [
                f"- `.vuln-ignore:{x['line']}` `{x['id']}` [{x['status']}] {x['detail']}"
                for x in report["vuln_ignores"]
            ],
        ),
        (
            "Remaining .github/dead-code-baseline.txt entries",
            [f"- `{entry}`" for entry in report["dead_code_baseline"][:25]],
        ),
        (
            "Floating Docker tags",
            [
                f"- `{x['path']}:{x['line']}` `{x['image']}`"
                for x in report["floating_docker"]
            ],
        ),
        (
            "Unpinned GitHub Actions",
            [
                f"- `{x['path']}:{x['line']}` `{x['uses']}`"
                for x in report["unpinned_actions"]
            ],
        ),
        (
            "Workflow jobs missing timeout-minutes",
            [f"- `{x['path']}` job `{x['job']}`" for x in report["missing_timeouts"]],
        ),
    ]
    for title, bullets in sections:
        if bullets:
            lines.append(f"### {title}")
            lines.append("")
            lines.extend(bullets)
            lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Generate a weekly repository health Markdown report."
    )
    ap.add_argument("--root", default=".")
    ap.add_argument("--max-loc", type=int, default=800)
    ap.add_argument("--max-cc", type=int, default=15)
    ap.add_argument("--expiring-days", type=int, default=14)
    ap.add_argument(
        "--today", default="", help="Override date as YYYY-MM-DD (for testing)"
    )
    ap.add_argument(
        "--summary-file", default="", help="Optional path to write the Markdown report"
    )
    ap.add_argument(
        "--github-output", default="", help="Optional path to write key=value outputs"
    )
    args = ap.parse_args(argv)

    today = (
        datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
    )
    root = Path(args.root).resolve()
    report = scan_repo(
        root,
        today=today,
        max_loc=args.max_loc,
        max_cc=args.max_cc,
        expiring_days=args.expiring_days,
    )
    markdown = render_markdown(
        report,
        max_loc=args.max_loc,
        max_cc=args.max_cc,
        expiring_days=args.expiring_days,
    )
    print(markdown, end="")

    if args.summary_file:
        Path(args.summary_file).write_text(markdown, encoding="utf-8")

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(markdown)

    if args.github_output:
        total = _total_findings(report)
        expired = sum(
            1 for item in report["vuln_ignores"] if item["status"] == "expired"
        )
        expiring = sum(
            1 for item in report["vuln_ignores"] if item["status"] == "expiring"
        )
        with open(args.github_output, "a", encoding="utf-8") as fh:
            fh.write(f"has_findings={'true' if total > 0 else 'false'}\n")
            fh.write(f"total_findings={total}\n")
            fh.write(f"expired_ignores={expired}\n")
            fh.write(f"expiring_ignores={expiring}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
