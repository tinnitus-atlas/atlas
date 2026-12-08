#!/usr/bin/env bash
# Runs one job script once for every switched-on hub section (hub.yaml), main section first.
# Each run gets that section's settings, records, reports folder, export folder, title tag and branch prefix
# (python3 -m kgkit.hub env). The main section keeps its original names, so with one section on nothing changes.
#
# Usage: tools/each_section.sh [--digest] <script> [arguments...]
#   --digest  after the runs, combine each section's reports/<id>/nightly.md into reports/nightly.md (one heading
#             per section) so the digest step posts one message. Only with two or more sections on.
# Exit: the highest exit code of the runs (0 all clear, 1 findings, 2 or more failed). A section that cannot be read
# counts as 2.
set -uo pipefail
cd "$(dirname "$0")/.."

DIGEST=0
[ "${1:-}" = "--digest" ] && { DIGEST=1; shift; }
[ $# -ge 1 ] || { echo "usage: tools/each_section.sh [--digest] <script> [arguments...]" >&2; exit 2; }

IDS="$(python3 -m kgkit.hub ids --root "$PWD")" || { echo "Sections: could not read hub.yaml" >&2; exit 2; }
COUNT="$(printf '%s\n' "$IDS" | grep -c .)"
worst=0
for id in $IDS; do
  ENV_LINES="$(python3 -m kgkit.hub env --id "$id" --root "$PWD")" || { echo "Section $id: could not read its settings" >&2; worst=2; continue; }
  [ "$COUNT" -gt 1 ] && echo "== Section: $id =="
  ( eval "$ENV_LINES"; "$@" )
  code=$?
  [ "$code" -gt "$worst" ] && worst=$code
done

if [ "$DIGEST" -eq 1 ] && [ "$COUNT" -gt 1 ]; then
  OUT="$(mktemp)"
  echo "Nightly run $(date +%Y-%m-%d)" > "$OUT"
  for id in $IDS; do
    REP="$(python3 -m kgkit.hub env --id "$id" --root "$PWD" | sed -n "s/^export REPORTS=//p" | tr -d "'")"
    # Each section's report minus its own first line ("Nightly run <date>"), under a heading with the section id.
    { echo; echo "## $id"; tail -n +2 "$REP/nightly.md" 2>/dev/null || echo "Status: RUN FAILED"; } >> "$OUT"
    [ "$REP" != "reports" ] && [ -f "$REP/nightly.log" ] && { echo "== $id =="; cat "$REP/nightly.log"; } >> reports/nightly.log
  done
  mkdir -p reports
  mv "$OUT" reports/nightly.md
fi
exit "$worst"
