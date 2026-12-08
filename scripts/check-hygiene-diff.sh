#!/usr/bin/env bash
# Diff hygiene gate - checks files changed since a base ref for:
#   1. Non-ASCII bytes in text files (prevents emojis, smart quotes, em/en dashes)
#   2. Disallowed tooling/vendor names and internal plan IDs in checked-in files
#
# Usage:
#   check-hygiene-diff.sh [--allow-vendor-names] [base-ref]
#
# Exit codes:
#   0 - clean
#   1 - one or more hygiene violations found
#   2 - misuse (not a git repo, unknown flag, or missing base ref)

set -euo pipefail

ALLOW_VENDOR_NAMES=false
BASE_REF="main"
BASE_SET=false

while [ $# -gt 0 ]; do
  case "$1" in
    --allow-vendor-names)
      ALLOW_VENDOR_NAMES=true
      shift
      ;;
    --*)
      echo "check-hygiene-diff: unknown flag '$1'" >&2
      exit 2
      ;;
    *)
      if [ "$BASE_SET" = true ]; then
        echo "check-hygiene-diff: unexpected extra argument '$1'" >&2
        exit 2
      fi
      BASE_REF="$1"
      BASE_SET=true
      shift
      ;;
  esac
done

if ! git rev-parse --git-dir >/dev/null 2>&1; then
  echo "check-hygiene-diff: not in a git repository" >&2
  exit 2
fi

if ! git rev-parse --verify "$BASE_REF" >/dev/null 2>&1; then
  echo "check-hygiene-diff: base ref '$BASE_REF' not found (fetch it, or pass the right ref)" >&2
  exit 2
fi

CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)
if [ "$CURRENT_BRANCH" = "$BASE_REF" ]; then
  DIFF_RANGE="HEAD~1..HEAD"
else
  DIFF_RANGE="${BASE_REF}...HEAD"
fi

# Collect text-only changed files via numstat (binary files start with "-	-	").
CHANGED_TEXT=$(git diff --numstat --diff-filter=ACMR "$DIFF_RANGE" -- 2>/dev/null \
  | awk -F '\t' '$1 != "-" && $2 != "-" { print $3 }' || true)

if [ -z "$CHANGED_TEXT" ]; then
  echo "check-hygiene-diff: no changed text files vs $BASE_REF - OK"
  exit 0
fi

# Patterns use bracketed classes so this script itself stays free of literal matches.
VENDOR_RE='\b[c]laude\b|\b[a]nthropic\b|\.[c]laude/'
PLAN_ID_RE='\b(DEC|ADR|RISK|TASK|PATCH|ASM)-[0-9]+\b'
EXEMPT_PATH_RE='^(\.[c]laude/|[C]LAUDE\.md$|docs/.*/(plan|handoff|patch).*\.md$)'

VIOLATIONS=0
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT

while IFS= read -r f; do
  [ -n "$f" ] || continue
  [ -f "$f" ] || continue

  # 1. Plain ASCII check on all changed text files.
  if LC_ALL=C grep -nE '[^[:print:][:space:]]' "$f" > "$TMP"; then
    echo "FAIL non-ASCII characters in $f:"
    sed 's/^/    /' "$TMP"
    VIOLATIONS=$((VIOLATIONS + 1))
  fi

  # 2. Disallowed vendor / plan-ID references (outside exempt local/plan paths).
  if ! printf '%s\n' "$f" | grep -Eq "$EXEMPT_PATH_RE"; then
    if [ "$ALLOW_VENDOR_NAMES" != true ] && grep -nEi "$VENDOR_RE" "$f" > "$TMP"; then
      echo "FAIL disallowed reference in $f:"
      sed 's/^/    /' "$TMP"
      VIOLATIONS=$((VIOLATIONS + 1))
    fi
    if grep -nE "$PLAN_ID_RE" "$f" > "$TMP"; then
      echo "FAIL disallowed reference in $f:"
      sed 's/^/    /' "$TMP"
      VIOLATIONS=$((VIOLATIONS + 1))
    fi
  fi
done <<< "$CHANGED_TEXT"

if [ "$VIOLATIONS" -gt 0 ]; then
  echo ""
  echo "FAIL $VIOLATIONS hygiene violation(s) vs $BASE_REF."
  exit 1
fi

echo "OK diff hygiene clean vs $BASE_REF"
exit 0
