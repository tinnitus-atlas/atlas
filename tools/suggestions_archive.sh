#!/usr/bin/env bash
# Suggestions archive for one run (kgkit/archive.py). Uses the "suggestions" branch through a separate worktree, so
# the run's own checkout is never touched.
#   tools/suggestions_archive.sh requested   before the checks: writes $REPORTS/requested.json (the editor's requests)
#   tools/suggestions_archive.sh known       before a backfill: writes $REPORTS/known_suggestions.json only
#   tools/suggestions_archive.sh save        after the proposals: adds them to the archive and pushes the branch
# "requested" also writes $REPORTS/known_suggestions.json and $REPORTS/open_reviews.json (needs CONFIG) for the
# repeat check (kgkit/duplicates.py).
# Env: RECORDS, REPORTS, BRANCH_SECTION ("" or "<id>/"), NO_GIT=1 does nothing. Prints one summary line on stdout.
# Never fails the run: problems print a line and exit 0.
set -uo pipefail
cd "$(dirname "$0")/.."
[ "${NO_GIT:-0}" = "1" ] && exit 0
RECORDS="${RECORDS:-records/records.json}"
REPORTS="${REPORTS:-reports}"
SEC="${BRANCH_SECTION:-}"; SEC="${SEC%/}"; SEC="${SEC:-main}"
DEC="$(dirname "$RECORDS")/decisions.jsonl"
DIR=".cache/suggestions-$SEC"
LOG="${LOG:-/dev/null}"

open_archive() {
  git worktree remove --force "$DIR" >/dev/null 2>&1 || rm -rf "$DIR"
  git worktree prune >/dev/null 2>&1 || true
  mkdir -p .cache
  if git fetch -q origin "+refs/heads/suggestions:refs/remotes/origin/suggestions" >>"$LOG" 2>&1; then
    git worktree add -q --detach "$DIR" origin/suggestions >>"$LOG" 2>&1
  else                                  # first run: start the branch empty
    git worktree add -q --detach "$DIR" HEAD >>"$LOG" 2>&1 &&
      (cd "$DIR" && git checkout -q --orphan suggestions-start && git rm -rqf . && mkdir -p suggestions) >>"$LOG" 2>&1
  fi
}

case "${1:-}" in
  requested)
    rm -f "$REPORTS/requested.json" "$REPORTS/known_suggestions.json" "$REPORTS/open_reviews.json"
    [ -n "${CONFIG:-}" ] && python3 -m kgkit.duplicates open-reviews --config "$CONFIG" --out "$REPORTS/open_reviews.json" >>"$LOG" 2>&1
    open_archive || { echo "Suggestions archive: not reachable"; exit 0; }
    python3 -m kgkit.archive requested --dir "$DIR" --section "$SEC" --decisions "$DEC" --out "$REPORTS/requested.json" \
      --known "$REPORTS/known_suggestions.json" 2>>"$LOG" || echo "Suggestions archive: requests not read"
    ;;
  known)
    rm -f "$REPORTS/known_suggestions.json"
    open_archive || { echo "Suggestions archive: not reachable"; exit 0; }
    python3 -m kgkit.archive known --dir "$DIR" --section "$SEC" --decisions "$DEC" --known "$REPORTS/known_suggestions.json" \
      2>>"$LOG" || echo "Suggestions archive: earlier suggestions not read"
    ;;
  save)
    [ -f "$REPORTS/proposals.json" ] || exit 0
    [ -d "$DIR" ] || open_archive || { echo "Suggestions archive: not reachable"; exit 0; }
    LINE="$(python3 -m kgkit.archive add --dir "$DIR" --section "$SEC" --proposals "$REPORTS/proposals.json" --decisions "$DEC" 2>>"$LOG")" \
      || { echo "Suggestions archive: could not update"; exit 0; }
    (
      cd "$DIR" && git add -A suggestions &&
      { git diff --cached --quiet || git commit -qm "[CF-Pages-Skip] Suggestions archive: $SEC $(date +%Y-%m-%d)"; } &&
      { git push -q origin HEAD:refs/heads/suggestions ||
        { git fetch -q origin suggestions && git rebase -q FETCH_HEAD && git push -q origin HEAD:refs/heads/suggestions; }; }
    ) >>"$LOG" 2>&1 || LINE="Suggestions archive: could not save (see the log)"
    git worktree remove --force "$DIR" >/dev/null 2>&1 || true
    echo "$LINE"
    ;;
  *) echo "usage: tools/suggestions_archive.sh requested|known|save" >&2; exit 2;;
esac
exit 0
