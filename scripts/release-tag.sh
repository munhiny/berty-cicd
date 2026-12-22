#!/usr/bin/env bash
# Move the berty-cicd release tag (default: v1) to a verified commit on origin/main.
# Refuses unless:
#   - the target commit is a 40-char SHA on origin/main
#   - the tag does not already point to that commit
#   - berty-cicd's own .github/workflows/ci.yml is completed+success for that exact commit
#   - (unless --rollback) a named caller workflow run (same owner as --cicd-repo) is
#     completed+success and EVERY referenced workflow from this repo ran at that exact SHA
#   - (for --rollback) the target commit is an ancestor of the commit the tag points at now
# Pushes with --force-with-lease=refs/tags/<tag>:<previous_object> (plain create when new).
set -euo pipefail

TAG="v1"
CICD_REPO="munhiny/berty-cicd"
TARGET_SHA=""
CALLER_REPO=""
CALLER_RUN=""
ROLLBACK=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage:
  scripts/release-tag.sh --caller-repo OWNER/REPO --caller-run RUN_ID [--sha SHA] [--tag v1] [--cicd-repo OWNER/REPO] [--dry-run]
  scripts/release-tag.sh --rollback SHA [--tag v1] [--cicd-repo OWNER/REPO] [--dry-run]
EOF
}

die() {
  echo "release-tag: $*" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --tag)
      [ $# -ge 2 ] || die "--tag requires a value"
      TAG="$2"
      shift 2
      ;;
    --sha)
      [ $# -ge 2 ] || die "--sha requires a value"
      TARGET_SHA="$2"
      shift 2
      ;;
    --cicd-repo)
      [ $# -ge 2 ] || die "--cicd-repo requires a value"
      CICD_REPO="$2"
      shift 2
      ;;
    --caller-repo)
      [ $# -ge 2 ] || die "--caller-repo requires a value"
      CALLER_REPO="$2"
      shift 2
      ;;
    --caller-run)
      [ $# -ge 2 ] || die "--caller-run requires a value"
      CALLER_RUN="$2"
      shift 2
      ;;
    --rollback)
      [ $# -ge 2 ] || die "--rollback requires a 40-character commit SHA"
      ROLLBACK=1
      TARGET_SHA="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "unknown argument: $1"
      ;;
  esac
done

# Validate tag name and repo slugs.
if ! [[ "$TAG" =~ ^v[0-9]+(\.[0-9]+)*$ ]]; then
  die "invalid tag name '$TAG' (expected v<major>[.<minor>...], e.g. v1)"
fi
if ! [[ "$CICD_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  die "invalid --cicd-repo '$CICD_REPO' (expected owner/repo)"
fi

if [ "$ROLLBACK" -eq 0 ]; then
  [ -n "$CALLER_REPO" ] || die "--caller-repo and --caller-run are required (or use --rollback <sha>)"
  [ -n "$CALLER_RUN" ] || die "--caller-repo and --caller-run are required (or use --rollback <sha>)"
  if ! [[ "$CALLER_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    die "invalid --caller-repo '$CALLER_REPO' (expected owner/repo)"
  fi
  CICD_OWNER="${CICD_REPO%%/*}"
  CALLER_OWNER="${CALLER_REPO%%/*}"
  if [ "$CALLER_OWNER" != "$CICD_OWNER" ]; then
    die "caller repo owner '$CALLER_OWNER' does not match --cicd-repo owner '$CICD_OWNER'"
  fi
  if ! [[ "$CALLER_RUN" =~ ^[0-9]+$ ]]; then
    die "invalid --caller-run '$CALLER_RUN' (expected numeric run id)"
  fi
fi

# 1. Fetch origin main and tags (--force so local tag reflects origin's current object).
git fetch origin main --tags --force --quiet

# 2. Resolve and validate target SHA.
if [ -z "$TARGET_SHA" ]; then
  TARGET_SHA="$(git rev-parse origin/main)"
fi
if ! [[ "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  die "--sha must be a 40-character lowercase hex commit SHA (got '$TARGET_SHA')"
fi
if ! git rev-parse --verify "${TARGET_SHA}^{commit}" >/dev/null 2>&1; then
  die "commit $TARGET_SHA does not exist locally after fetching origin/main"
fi
if ! git merge-base --is-ancestor "$TARGET_SHA" origin/main; then
  die "commit $TARGET_SHA is not on origin/main"
fi

# 3. Inspect current tag state (commit and exact object SHA for --force-with-lease).
PREV_OBJECT=""
PREV_COMMIT=""
if PREV_OBJECT="$(git rev-parse --verify "refs/tags/${TAG}" 2>/dev/null)"; then
  PREV_COMMIT="$(git rev-parse --verify "refs/tags/${TAG}^{commit}")"
  if [ "$PREV_COMMIT" = "$TARGET_SHA" ]; then
    die "tag $TAG already points to $TARGET_SHA"
  fi
fi

if [ "$ROLLBACK" -eq 1 ]; then
  if [ -z "$PREV_COMMIT" ]; then
    die "tag $TAG does not exist on origin; nothing to roll back"
  fi
  if ! git merge-base --is-ancestor "$TARGET_SHA" "$PREV_COMMIT"; then
    die "rollback target $TARGET_SHA is not an ancestor of current $TAG ($PREV_COMMIT)"
  fi
fi

# 4. Require green berty-cicd CI (.github/workflows/ci.yml) at TARGET_SHA.
CI_JSON="$(gh api "repos/${CICD_REPO}/actions/runs?head_sha=${TARGET_SHA}&per_page=50")" \
  || die "failed to query CI runs for ${CICD_REPO}@${TARGET_SHA}"

python3 -c '
import json, sys

target_sha = sys.argv[1]
try:
    data = json.loads(sys.stdin.read())
except ValueError as exc:
    sys.stderr.write(f"release-tag: invalid JSON from gh api for CI runs: {exc}\n")
    sys.exit(1)

if not isinstance(data, dict):
    sys.stderr.write("release-tag: invalid JSON from gh api: expected object\n")
    sys.exit(1)

runs = data.get("workflow_runs")
if not isinstance(runs, list):
    sys.stderr.write("release-tag: invalid JSON from gh api: missing workflow_runs list\n")
    sys.exit(1)

for run in runs:
    if (
        isinstance(run, dict)
        and run.get("path") == ".github/workflows/ci.yml"
        and run.get("head_sha") == target_sha
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
    ):
        sys.exit(0)

sys.stderr.write(
    f"release-tag: no completed+success .github/workflows/ci.yml run found for {target_sha}\n"
)
sys.exit(1)
' "$TARGET_SHA" <<<"$CI_JSON"

# 5. Unless rolling back, require a green caller run where EVERY referenced workflow from
#    this repo executed at TARGET_SHA, and print which workflows were exercised.
EXERCISED_WORKFLOWS=""
if [ "$ROLLBACK" -eq 0 ]; then
  CALLER_JSON="$(gh api "repos/${CALLER_REPO}/actions/runs/${CALLER_RUN}")" \
    || die "failed to query caller run ${CALLER_REPO}#${CALLER_RUN}"

  EXERCISED_WORKFLOWS="$(python3 -c '
import json, sys

cicd_repo, target_sha, caller_repo, caller_run = sys.argv[1:5]
try:
    data = json.loads(sys.stdin.read())
except ValueError as exc:
    sys.stderr.write(f"release-tag: invalid JSON from gh api for caller run: {exc}\n")
    sys.exit(1)

if not isinstance(data, dict):
    sys.stderr.write("release-tag: invalid JSON from gh api for caller run: expected object\n")
    sys.exit(1)

status = data.get("status")
conclusion = data.get("conclusion")
if status != "completed" or conclusion != "success":
    sys.stderr.write(
        f"release-tag: caller run {caller_repo}#{caller_run} is not green "
        f"(status={status!r}, conclusion={conclusion!r})\n"
    )
    sys.exit(1)

refs = data.get("referenced_workflows")
if not isinstance(refs, list):
    sys.stderr.write(
        f"release-tag: caller run {caller_repo}#{caller_run} has no referenced_workflows list\n"
    )
    sys.exit(1)

prefix = f"{cicd_repo}/.github/workflows/"
ours = [
    r for r in refs
    if isinstance(r, dict)
    and isinstance(r.get("path"), str)
    and r["path"].startswith(prefix)
]
if not ours:
    sys.stderr.write(
        f"release-tag: caller run {caller_repo}#{caller_run} did not execute any workflow from {cicd_repo}\n"
    )
    sys.exit(1)

mismatched = [r for r in ours if r.get("sha") != target_sha]
if mismatched:
    details = ", ".join(
        "{} ({})".format(r.get("path"), r.get("sha")) for r in mismatched
    )
    sys.stderr.write(
        f"release-tag: caller run {caller_repo}#{caller_run} had workflows not at {target_sha}: {details}\n"
    )
    sys.exit(1)

names = sorted(
    {r["path"][len(prefix):].split("@", 1)[0] for r in ours}
)
script_fetchers = {"code-health.yml", "vuln-check.yml", "weekly-health.yml"}
if not (set(names) & script_fetchers):
    want = ", ".join(sorted(script_fetchers))
    got = ", ".join(names)
    sys.stderr.write(
        f"release-tag: caller run {caller_repo}#{caller_run} did not exercise any "
        f"script-fetching workflow (need at least one of {want}; exercised: {got})\n"
    )
    sys.exit(1)
print(", ".join(names))
' "$CICD_REPO" "$TARGET_SHA" "$CALLER_REPO" "$CALLER_RUN" <<<"$CALLER_JSON")"
fi

PREV_LABEL="${PREV_COMMIT:-none}"
if [ "$ROLLBACK" -eq 1 ]; then
  TAG_MSG="Rollback ${TAG} to ${TARGET_SHA} (previous: ${PREV_LABEL})"
else
  TAG_MSG="Release ${TAG} at ${TARGET_SHA} (previous: ${PREV_LABEL}; verified by ${CALLER_REPO} run ${CALLER_RUN}; workflows: ${EXERCISED_WORKFLOWS})"
fi

echo "release-tag: ${TAG} previous: ${PREV_LABEL} -> target: ${TARGET_SHA}"
if [ -n "$EXERCISED_WORKFLOWS" ]; then
  echo "release-tag: caller ${CALLER_REPO}#${CALLER_RUN} exercised workflows: ${EXERCISED_WORKFLOWS}"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: would create annotated tag ${TAG} at ${TARGET_SHA} (${TAG_MSG})"
  if [ -n "$PREV_OBJECT" ]; then
    echo "dry-run: would push origin refs/tags/${TAG} with --force-with-lease=refs/tags/${TAG}:${PREV_OBJECT}"
  else
    echo "dry-run: would create origin refs/tags/${TAG}"
  fi
  exit 0
fi

git tag -f -a "$TAG" "$TARGET_SHA" -m "$TAG_MSG"
if [ -n "$PREV_OBJECT" ]; then
  git push origin "refs/tags/${TAG}" "--force-with-lease=refs/tags/${TAG}:${PREV_OBJECT}"
else
  git push origin "refs/tags/${TAG}"
fi
echo "release-tag: moved ${TAG} to ${TARGET_SHA} (${TAG_MSG})"
