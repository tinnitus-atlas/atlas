#!/usr/bin/env bash
# Drafting step: drafts finished entries for bare records and opens one pull request titled
# "Nightly proposals drafts <date> (<n>)", reviewed and applied like every other proposals pull request.
# Runs where the drafting model is reachable (for example the agent server); needs DRAFTER_BASE_URL and
# DRAFTER_MODEL (and DRAFTER_API_KEY for a hosted model) in the environment, plus git and gh with push access.
# Usage: ./run_drafts.sh [cap]   (default from the configuration, drafting.cap)
# Standard output: the run report (Markdown) plus the pull request line. Exit 0 done, 2 failed.
set -uo pipefail
cd "$(dirname "$0")"

CAP_ARG=""
if [ -n "${1:-}" ]; then
  case "$1" in *[!0-9]*) echo "Drafting FAILED: cap must be a whole number"; exit 2;; esac
  CAP_ARG="--cap $1"
fi

# Default: the hub's main section (hub.yaml); tools/each_section.sh sets these for every section.
[ -n "${CONFIG:-}" ] || eval "$(python3 -m kgkit.hub env 2>/dev/null | grep -E '^export (CONFIG|RECORDS)=')"
CONFIG="${CONFIG:-kit.yaml}"
RECORDS="${RECORDS:-records/records.json}"
REPORTS="${REPORTS:-reports}"
TAG="${SECTION_TAG:-}"            # "" for the main section, "[<id>] " for another hub section (kgkit/hub.py)
BS="${BRANCH_SECTION:-}"
DAY="$(date -u +%Y-%m-%d)"
LOG="$REPORTS/drafts.log"
mkdir -p "$REPORTS"
: > "$LOG"

if [ "${NO_GIT:-0}" != "1" ]; then
  git checkout -q main >>"$LOG" 2>&1 && git pull -q --ff-only origin main >>"$LOG" 2>&1 \
    || { echo "Drafting FAILED: git pull failed (see $LOG)"; exit 2; }
fi

if [ -n "${DRAFTS_FROM:-}" ]; then
  # Drafts made on the owner's computer (launcher/jobs.py) and uploaded to a short-lived branch: publish them like
  # drafts made here. Only branches under drafts-upload/ are accepted; the branch is deleted once it is read.
  case "$DRAFTS_FROM" in drafts-upload/*) ;; *) echo "Drafting FAILED: uploads come from drafts-upload/ branches only"; exit 2;; esac
  git fetch -q origin "$DRAFTS_FROM" >>"$LOG" 2>&1 || { echo "Drafting FAILED: upload branch $DRAFTS_FROM not found"; exit 2; }
  for f in proposals.json proposals.md draft_run.md; do
    git show "origin/$DRAFTS_FROM:$REPORTS/$f" > "$REPORTS/$f" 2>>"$LOG" || { echo "Drafting FAILED: $REPORTS/$f missing in the upload"; exit 2; }
  done
  QUEUE="$(dirname "$RECORDS")/draft_queue.json"
  git show "origin/$DRAFTS_FROM:$QUEUE" > "$QUEUE.upload" 2>/dev/null && mv "$QUEUE.upload" "$QUEUE" || rm -f "$QUEUE.upload"
  git push -q origin --delete "$DRAFTS_FROM" >>"$LOG" 2>&1 || true
else
  python3 -m kgkit.draft --config "$CONFIG" --records "$RECORDS" --reports "$REPORTS" $CAP_ARG >>"$LOG" 2>&1 \
    || { echo "Drafting FAILED: see $LOG"; tail -n 20 "$LOG"; exit 2; }
fi

cat "$REPORTS/draft_run.md"
COUNT="$(python3 -c "import json;print(json.load(open('$REPORTS/proposals.json')).get('count',0))" 2>/dev/null || echo 0)"

if [ "${NO_GIT:-0}" = "1" ]; then
  echo "Pull request: none (git disabled for this run)"
  exit 0
fi
if [ "$COUNT" -eq 0 ]; then
  echo "Pull request: none (no proposals)"
  exit 0
fi

# One merge per review: if a review pull request is open, add the drafts to its end instead of opening another.
OPEN="$(gh pr list --state open --search "Nightly proposals in:title" --json number,headRefName,title \
        -q "[.[] | select(.title | startswith(\"Nightly proposals ${TAG}2\"))][0] | \"\\(.number) \\(.headRefName)\"" 2>>"$LOG" || true)"
if [ -n "$OPEN" ] && [ "$OPEN" != "null null" ]; then
  NUM="${OPEN%% *}"; HEAD="${OPEN#* }"
  cp "$REPORTS/proposals.json" "$REPORTS/drafts_new.json"
  {
    gh pr view "$NUM" --json body -q .body > "$REPORTS/review_body.md" &&
    git fetch -q origin "$HEAD" && git checkout -q -B "$HEAD" "origin/$HEAD" &&
    python3 -m kgkit.review append --body-file "$REPORTS/review_body.md" --proposals "$REPORTS/proposals.json" \
      --new "$REPORTS/drafts_new.json" --out-body "$REPORTS/review_body_new.md" &&
    git add -f "$REPORTS/proposals.json" && git commit -q -m "Add $COUNT drafts for review" &&
    git push -q origin "$HEAD" &&
    gh pr edit "$NUM" --body-file "$REPORTS/review_body_new.md"
  } >>"$LOG" 2>&1 || { echo "Pull request: could not add the drafts to #$NUM (see $LOG)"; git checkout -q main >>"$LOG" 2>&1; exit 2; }
  echo "Pull request: $COUNT drafts added to the open review pull request #$NUM"
  git checkout -q main >>"$LOG" 2>&1 || true
  exit 0
fi

BRANCH="proposals/${BS}drafts-$DAY"
TITLE="Nightly proposals ${TAG}drafts $DAY ($COUNT)"
{
  git checkout -q -B "$BRANCH" &&
  git add -f "$REPORTS/proposals.json" "$REPORTS/proposals.md" "$REPORTS/draft_run.md" &&
  { [ ! -f "$(dirname "$RECORDS")/draft_queue.json" ] || git add "$(dirname "$RECORDS")/draft_queue.json"; } &&
  git commit -q -m "$TITLE" &&
  git push -q -f origin "$BRANCH"
} >>"$LOG" 2>&1 || { echo "Pull request: could not push branch $BRANCH (see $LOG)"; exit 2; }

URL="$(gh pr view "$BRANCH" --json url -q .url 2>/dev/null || gh pr create --head "$BRANCH" --base main \
       --title "$TITLE" --body-file "$REPORTS/proposals.md" 2>>"$LOG" | tail -n 1)"
echo "Pull request: ${URL:-could not be created (see $LOG)}"
git checkout -q main >>"$LOG" 2>&1 || true
[ -n "$URL" ] || exit 2
exit 0
