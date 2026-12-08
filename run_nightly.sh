#!/usr/bin/env bash
# Nightly run: update the repository, run feeds and checks, export to Biolink, open a pull request with
# the proposals, and write reports/nightly.md for the scheduler to post.
#
# Env (all optional):
#   CONFIG, RECORDS  default: the hub's main section (hub.yaml)
#   REPORTS, OUT, SECTION_TAG, BRANCH_SECTION  set per hub section by tools/each_section.sh (python3 -m kgkit.hub env);
#            empty for the main section, which keeps its original names
#   NO_GIT=1 skip git pull, branch and pull request (local runs and tests)
# Exit: 0 all clear; 1 blocking findings (records held, freshness breach or export errors); 2 the run itself failed
set -uo pipefail
cd "$(dirname "$0")"

# Default: the hub's main section (hub.yaml); tools/each_section.sh sets these for every section.
[ -n "${CONFIG:-}" ] || eval "$(python3 -m kgkit.hub env 2>/dev/null | grep -E '^export (CONFIG|RECORDS)=')"
CONFIG="${CONFIG:-kit.yaml}"
RECORDS="${RECORDS:-records/records.json}"
REPORTS="${REPORTS:-reports}"
TAG="${SECTION_TAG:-}"            # "" for the main section, "[<id>] " for another hub section
BS="${BRANCH_SECTION:-}"          # "" or "<id>/"
DAY="$(date +%Y-%m-%d)"
# jq test for "this section's pull request": untagged titles belong to the main section, tagged ones to theirs.
if [ -n "$TAG" ]; then MINE="(.title | contains(\"$TAG\"))"; else MINE="(.title | test(\" \\\\[[a-z0-9-]+\\\\] \") | not)"; fi
mkdir -p "$REPORTS"
LOG="$REPORTS/nightly.log"
: > "$LOG"

fail() { echo "RUN FAILED: $1" | tee -a "$LOG"; { echo "Status: RUN FAILED"; echo "$1"; echo; tail -n 20 "$LOG"; } > "$REPORTS/nightly.md"; exit 2; }

APPLY_LINE="Approved proposals: not checked (git disabled)"
if [ "${NO_GIT:-0}" != "1" ]; then
  # Reports are regenerated every night; discard last night's local copies so the update cannot conflict.
  git checkout -q -- "$REPORTS" 2>/dev/null || true
  git checkout -q main >>"$LOG" 2>&1 && git pull -q --ff-only origin main >>"$LOG" 2>&1 || fail "git pull failed"

  # Do not apply the same proposals twice while the previous apply pull request is still open.
  OPEN_APPLY=0
  if command -v gh >/dev/null 2>&1; then
    OPEN_APPLY="$(gh pr list --state open --search "Apply approved proposals in:title" --json number,title \
                  -q "[.[] | select($MINE)] | length" 2>/dev/null || echo 0)"
  fi
  case "$OPEN_APPLY" in
    ''|*[!0-9]*) OPEN_APPLY=0;;
  esac

  if [ "$OPEN_APPLY" -gt 0 ]; then
    APPLY_LINE="Approved proposals: waiting, the previous apply pull request is still open"
  else
    # Apply proposals ticked and merged since the last run, then publish them through a pull request.
    # First run with the decision history: fill it from every merged proposals pull request (ticked and skipped items).
    if [ ! -f "$(dirname "$RECORDS")/decisions.jsonl" ]; then
      python3 -m kgkit.decisions --config "$CONFIG" --records "$RECORDS" --rebuild-from-github >>"$LOG" 2>&1 || true
    fi
    APPLY_NOTES="$REPORTS/apply_notes.txt"
    rm -f "$APPLY_NOTES"
    python3 -m kgkit.apply --config "$CONFIG" --records "$RECORDS" --from-github --notes "$APPLY_NOTES" >>"$LOG" 2>&1
    APPLY_CODE=$?
    APPLY_NOTE=""
    if [ -s "$APPLY_NOTES" ]; then
      APPLY_NOTE=" Note: $(paste -sd ';' "$APPLY_NOTES" | sed 's/;/; /g')."
    fi
    case $APPLY_CODE in
      0)
        if [ -n "$(git status --porcelain -- "$(dirname "$RECORDS")")" ]; then
          URL="$(tools/publish_via_pr.sh "nightly/${BS}apply-$DAY" "Apply approved proposals ${TAG}$DAY" "$(dirname "$RECORDS")" 2>>"$LOG")"
          case $? in
            0) APPLY_LINE="Approved proposals: applied; pull request $URL merges itself once the checks pass.$APPLY_NOTE";;
            3) APPLY_LINE="Approved proposals: applied; pull request $URL needs a manual merge (auto-merge unavailable).$APPLY_NOTE";;
            *) fail "could not publish applied proposals";;
          esac
        else
          APPLY_LINE="Approved proposals: none newly approved.$APPLY_NOTE"
        fi;;
      1) APPLY_LINE="Approved proposals: NOT applied, they would break the audit (see reports/nightly.log)";;
      *) APPLY_LINE="Approved proposals: could not read merged pull requests (see reports/nightly.log)";;
    esac
  fi
fi

# Suggestions archive: the editor's requests ("Approve drafts" > "All suggestions") join this run, ticked.
REQ_LINE="$(LOG="$LOG" CONFIG="$CONFIG" RECORDS="$RECORDS" REPORTS="$REPORTS" tools/suggestions_archive.sh requested)"
python3 -m kgkit --config "$CONFIG" --records "$RECORDS" --reports "$REPORTS" >>"$LOG" 2>&1
CHECKS=$?   # right after the checks: the archive step below always exits 0, so it must not overwrite this
# Every suggestion of this run is kept for good on the "suggestions" branch.
ARCHIVE_LINE="$(LOG="$LOG" RECORDS="$RECORDS" REPORTS="$REPORTS" tools/suggestions_archive.sh save)"
rm -f "$REPORTS/open_reviews.json" "$REPORTS/known_suggestions.json"   # inputs of the repeat check, not for the review
[ "$CHECKS" -eq 2 ] && fail "checks could not read the configuration or records"

# Publish the held list next to the records so the website build withholds the same records.
HELD_LINE="Website: held list unchanged"
HELD_DEST="$(dirname "$RECORDS")/held_records.json"
python3 -c "import json,sys;d=json.load(open(sys.argv[1]));json.dump({'held_records':d.get('held_records',[])},open(sys.argv[2],'w'),indent=2)" \
  "$REPORTS/held_records.json" "$HELD_DEST" >>"$LOG" 2>&1
if [ "${NO_GIT:-0}" != "1" ] && [ -n "$(git status --porcelain -- "$HELD_DEST")" ]; then
  URL="$(tools/publish_via_pr.sh "nightly/${BS}held-$DAY" "Update held records ${TAG}$DAY" "$HELD_DEST" 2>>"$LOG")"
  case $? in
    0) HELD_LINE="Website: held list goes through pull request $URL, which merges itself once the checks pass";;
    3) HELD_LINE="Website: held list goes through pull request $URL and needs a manual merge (auto-merge unavailable)";;
    *) HELD_LINE="Website: could not publish the held list (see reports/nightly.log)";;
  esac
fi

# Summary check: an independent model compares each summary with its sources (only when a checker is configured).
SUMMARY_LINE="Summary check: not configured"
if [ -n "${CHECKER_BASE_URL:-}" ] && [ -n "${CHECKER_MODEL:-}" ]; then
  SC_DEST="$(dirname "$RECORDS")/summary_checks.json"
  SUMMARY_LINE="$(python3 -m kgkit.summary_check --config "$CONFIG" --records "$RECORDS" --state "$SC_DEST" --reports "$REPORTS" 2>>"$LOG" | tail -n 1)"
  [ -n "$SUMMARY_LINE" ] || SUMMARY_LINE="Summary check: failed to run (see reports/nightly.log)"
  if [ "${NO_GIT:-0}" != "1" ] && [ -n "$(git status --porcelain -- "$SC_DEST")" ]; then
    URL="$(tools/publish_via_pr.sh "nightly/${BS}summary-checks-$DAY" "Update summary checks ${TAG}$DAY" "$SC_DEST" 2>>"$LOG")"
    case $? in
      0|3) SUMMARY_LINE="$SUMMARY_LINE (website update: $URL)";;
      *) SUMMARY_LINE="$SUMMARY_LINE (could not publish the results, see reports/nightly.log)";;
    esac
  fi
fi

OUT="${OUT:-exports}" CONFIG="$CONFIG" ./run_validation.sh "$RECORDS" >>"$LOG" 2>&1
EXPORT=$?
case "$EXPORT" in
  0) EXPORT_LINE="Biolink export: valid (KGX passed)";;
  1) EXPORT_LINE="Biolink export: ERRORS, see exports/export_report.json and exports/kgx_validation.json";;
  3) EXPORT_LINE="Biolink export: precheck only (KGX not installed)";;
  *) EXPORT_LINE="Biolink export: FAILED to run (exit $EXPORT)";;
esac

COUNT="$(python3 -c "import json;print(json.load(open('$REPORTS/proposals.json')).get('count',0))" 2>/dev/null || echo 0)"
{
  echo "Nightly run ${TAG}$DAY"
  if [ "$EXPORT" -eq 0 ] || [ "$EXPORT" -eq 3 ]; then cat "$REPORTS/summary.md"
  else sed 's/^Status: all clear$/Status: Biolink export problems (checks otherwise clear)/' "$REPORTS/summary.md"; fi
  echo "$APPLY_LINE"
  echo "$HELD_LINE"
  echo "$SUMMARY_LINE"
  echo "$EXPORT_LINE"
  echo
  echo "Top proposals:"
  python3 - "$REPORTS/proposals.json" <<'EOF'
import json, sys
props = json.load(open(sys.argv[1])).get("proposals", [])
for i, p in enumerate(props[:10], 1):
    print(f"{i}. [{p['confidence']}] {p['claim'][:140]}")
if len(props) > 10:
    print(f"... and {len(props) - 10} more in the pull request")
if not props:
    print("none")
EOF
} > "$REPORTS/nightly.md"


PR_LINE="No pull request (no proposals)"
# Weekly review: with REVIEW_WEEKDAY set (for example "monday"), the proposals pull request opens only on that day
# (or when FORCE_PROPOSALS is true, as on a manual run), and never while an earlier one is still open.
WAIT_LINE=""
if [ -n "${REVIEW_WEEKDAY:-}" ] && [ "${NO_GIT:-0}" != "1" ] && [ "$COUNT" -gt 0 ]; then
  TODAY_NAME="$(date -u +%A | tr '[:upper:]' '[:lower:]')"
  OPEN_REVIEW=""
  command -v gh >/dev/null 2>&1 && OPEN_REVIEW="$(gh pr list --state open --search "Nightly proposals in:title" --json url,title \
    -q "[.[] | select($MINE)][0].url // empty" 2>/dev/null || true)"
  if [ -n "$OPEN_REVIEW" ]; then
    WAIT_LINE="Review pull request still open: $OPEN_REVIEW ($COUNT items collected for the next one)"
  elif [ "${FORCE_PROPOSALS:-false}" != "true" ] && [ "$TODAY_NAME" != "$(echo "$REVIEW_WEEKDAY" | tr '[:upper:]' '[:lower:]')" ]; then
    WAIT_LINE="$COUNT items collected; the review pull request opens on $REVIEW_WEEKDAY"
  fi
fi
if [ -n "$WAIT_LINE" ]; then
  PR_LINE="$WAIT_LINE"
elif [ "${NO_GIT:-0}" != "1" ] && [ "$COUNT" -gt 0 ]; then
  BRANCH="proposals/${BS}$DAY"
  # A review closed earlier the same day keeps its branch name: open the new one on a fresh branch, or GitHub would
  # point at the closed pull request and no new review would open.
  if command -v gh >/dev/null 2>&1; then
    OLD_STATE="$(gh pr view "$BRANCH" --json state -q .state 2>/dev/null || true)"
    if [ -n "$OLD_STATE" ] && [ "$OLD_STATE" != "OPEN" ]; then BRANCH="proposals/${BS}$DAY-$(date -u +%H%M)"; fi
  fi
  {
    git checkout -q -B "$BRANCH" &&
    git add -f "$REPORTS"/*.json "$REPORTS"/proposals.md &&  # reports/ is ignored; kgkit.apply reads reports/proposals.json from the merged pull request
    git commit -q -m "Nightly proposals ${TAG}$DAY ($COUNT)" &&
    git push -q -f origin "$BRANCH"
  } >>"$LOG" 2>&1 || PR_LINE="Pull request: could not push branch $BRANCH (see reports/nightly.log)"
  if [ "$PR_LINE" = "No pull request (no proposals)" ]; then
    if command -v gh >/dev/null 2>&1; then
      URL="$(gh pr view "$BRANCH" --json url -q .url 2>/dev/null || gh pr create --head "$BRANCH" --base main \
             --title "Nightly proposals ${TAG}$DAY ($COUNT)" --body-file "$REPORTS/proposals.md" 2>>"$LOG" | tail -n 1)"
      PR_LINE="Pull request: ${URL:-could not be created (see reports/nightly.log)}"
      # One merge per review: put the record changes for pre-ticked items on the branch, so merging is going live.
      if [ "${SYNC_ON_OPEN:-0}" = "1" ] && [ -n "$URL" ]; then
        NUMBER="${URL##*/}"
        if python3 -m kgkit.review sync --config "$CONFIG" --records "$RECORDS" --pr "$NUMBER" \
             --body-file "$REPORTS/proposals.md" --proposals "$REPORTS/proposals.json" --base origin/main >>"$LOG" 2>&1; then
          if [ -n "$(git status --porcelain -- "$(dirname "$RECORDS")")" ]; then
            { git add -- "$(dirname "$RECORDS")" && git commit -q -m "Ticked items ready to go live with the merge" &&
              git push -q origin "$BRANCH"; } >>"$LOG" 2>&1 || PR_LINE="$PR_LINE (could not add the ticked items; they apply after the merge instead)"
          fi
        else
          PR_LINE="$PR_LINE (could not add the ticked items; they apply after the merge instead)"
        fi
      fi
    else
      PR_LINE="Pull request: branch $BRANCH pushed; GitHub CLI not installed, open the pull request by hand"
    fi
  fi
  git checkout -q main >>"$LOG" 2>&1
fi

[ "${NO_GIT:-0}" = "1" ] && [ "$COUNT" -gt 0 ] && PR_LINE="No pull request (git disabled for this run)"
echo "$PR_LINE" >> "$REPORTS/nightly.md"
{ [ -n "$ARCHIVE_LINE" ] && echo "$ARCHIVE_LINE"; [ -n "$REQ_LINE" ] && echo "$REQ_LINE"; } >> "$REPORTS/nightly.md" || true

cat "$REPORTS/nightly.md"
if [ "$CHECKS" -eq 1 ] || [ "$EXPORT" -eq 1 ]; then exit 1; fi
exit 0
