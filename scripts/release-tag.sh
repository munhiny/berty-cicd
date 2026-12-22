#!/usr/bin/env bash
# Move the berty-cicd release tag (default: v1) to a verified commit on origin/main.
# Refuses unless:
#   - the working tree is clean
#   - the target commit is a 40-char SHA on origin/main
#   - the tag does not already point to that commit
#   - berty-cicd's own .github/workflows/ci.yml is completed+success for that exact commit
#   - (unless --rollback) a named caller workflow run is completed+success and executed
#     a workflow from this repo at that exact commit SHA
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

# Validate tag name (avoid arbitrary refs).
if ! [[ "$TAG" =~ ^v[0-9]+(\.[0-9]+)*$ ]]; then
  die "invalid tag name '$TAG' (expected v<major>[.<minor>...], e.g. v1)"
fi

if [ "$ROLLBACK" -eq 0 ]; then
  [ -n "$CALLER_REPO" ] || die "--caller-repo and --caller-run are required (or use --rollback <sha>)"
  [ -n "$CALLER_RUN" ] || die "--caller-repo and --caller-run are required (or use --rollback <sha>)"
  if ! [[ "$CALLER_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    die "invalid --caller-repo '$CALLER_REPO' (expected owner/repo)"
  fi
  if ! [[ "$CALLER_RUN" =~ ^[0-9]+$ ]]; then
    die "invalid --caller-run '$CALLER_RUN' (expected numeric run id)"
  fi
fi

# 1. Require a clean working tree.
if [ -n "$(git status --porcelain)" ]; then
  die "working tree is not clean; commit or remove local changes first"
fi

# 2. Fetch origin main and tags so ancestry and existing tag state are current.
git fetch origin main --tags --quiet

# 3. Resolve and validate target SHA.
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

# 4. Refuse no-op move if tag already points to TARGET_SHA.
if CURRENT_TAG_SHA="$(git rev-parse --verify "refs/tags/${TAG}^{commit}" 2>/dev/null)"; then
  if [ "$CURRENT_TAG_SHA" = "$TARGET_SHA" ]; then
    die "tag $TAG already points to $TARGET_SHA"
  fi
fi

# 5. Require green berty-cicd CI (.github/workflows/ci.yml) at TARGET_SHA.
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

# 6. Unless rolling back, require a green caller run that executed this repo at TARGET_SHA.
if [ "$ROLLBACK" -eq 0 ]; then
  CALLER_JSON="$(gh api "repos/${CALLER_REPO}/actions/runs/${CALLER_RUN}")" \
    || die "failed to query caller run ${CALLER_REPO}#${CALLER_RUN}"

  python3 -c '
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
matched = [
    r for r in refs
    if isinstance(r, dict)
    and isinstance(r.get("path"), str)
    and r["path"].startswith(prefix)
    and r.get("sha") == target_sha
]
if not matched:
    seen = sorted(
        {
            "{} ({})".format(r.get("path"), r.get("sha"))
            for r in refs
            if isinstance(r, dict)
            and isinstance(r.get("path"), str)
            and r["path"].startswith(prefix)
        }
    )
    sys.stderr.write(
        f"release-tag: caller run {caller_repo}#{caller_run} did not execute "
        f"{cicd_repo} at {target_sha} (saw: {seen})\n"
    )
    sys.exit(1)
' "$CICD_REPO" "$TARGET_SHA" "$CALLER_REPO" "$CALLER_RUN" <<<"$CALLER_JSON"
fi

if [ "$ROLLBACK" -eq 1 ]; then
  TAG_MSG="Rollback ${TAG} to ${TARGET_SHA}"
else
  TAG_MSG="Release ${TAG} at ${TARGET_SHA} (verified by ${CALLER_REPO} run ${CALLER_RUN})"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: would create annotated tag ${TAG} at ${TARGET_SHA} (${TAG_MSG})"
  echo "dry-run: would push origin refs/tags/${TAG} with --force"
  exit 0
fi

git tag -f -a "$TAG" "$TARGET_SHA" -m "$TAG_MSG"
git push origin "refs/tags/${TAG}" --force
echo "release-tag: moved ${TAG} to ${TARGET_SHA} (${TAG_MSG})"
