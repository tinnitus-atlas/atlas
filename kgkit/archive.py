"""Suggestions archive: every suggestion the nightly or a backfill ever made, kept for good, and any of them can be
approved again at any time.

Where: the "suggestions" branch (never merged, never on the website), one file per section,
suggestions/<section>.jsonl, one line per suggestion:
  {"key", "section", "first_seen", "last_seen", "status", "decided", "proposal"}
status: waiting (not decided yet), approved, declined (reviewed, not ticked) or later ("Maybe later"); taken from the
section's decision history (records/decisions.jsonl) each time the archive is updated.

Requests: suggestions/requests.json, {"requests": [{"key", "section", "requested"}]}, written by the editor's
Approve drafts screen ("All suggestions" > Approve). The next run of that section includes every requested suggestion,
ticked, even if it was declined before or the sources no longer list it; a request ends once a later review decides
the suggestion again. Suggestions never decided ("waiting") are written beside them as "carried": the next reviews offer
them again, not ticked, so nothing found is left unseen.

Command line (used by run_nightly.sh and run_backfill.sh; standard library only):
  python3 -m kgkit.archive add --dir <suggestions checkout> --section <id> --proposals reports/proposals.json
                               [--decisions records/decisions.jsonl] [--day YYYY-MM-DD]
  python3 -m kgkit.archive requested --dir <suggestions checkout> --section <id> --out reports/requested.json
                               [--decisions records/decisions.jsonl] [--known reports/known_suggestions.json]
  python3 -m kgkit.archive known --dir <suggestions checkout> --section <id> --known reports/known_suggestions.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

BRANCH = "suggestions"
STATUS = {"approved": "approved", "skipped": "declined", "maybe_later": "later"}


def key_of(p: dict) -> str:
    """The suggestion's stable identity: the same key as the decision history and the seen list (trial, device or
    paper id; for record updates the record, field and new value)."""
    from kgkit.decisions import key_of as decision_key
    return decision_key(p)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def decisions_by_key(path: str | Path | None) -> dict[str, dict]:
    """Latest decision per suggestion key from a section's decision history."""
    out: dict[str, dict] = {}
    for d in read_jsonl(Path(path)) if path else []:
        k = d.get("key")
        if k:
            out[k] = d
    return out


def section_file(root: Path, section: str) -> Path:
    return root / "suggestions" / f"{section}.jsonl"


def add(root: Path, section: str, proposals: list[dict], decisions: dict[str, dict], day: str) -> dict:
    """Merge one run's suggestions into the section's archive and refresh every status. Nothing is ever removed."""
    path = section_file(root, section)
    entries = {e["key"]: e for e in read_jsonl(path) if e.get("key")}
    new = 0
    for p in proposals:
        p = {k: v for k, v in p.items() if k not in ("screen", "requested")}
        k = key_of(p)
        if k in entries:
            entries[k]["last_seen"] = day
            entries[k]["proposal"] = p
        else:
            entries[k] = {"key": k, "section": section, "first_seen": day, "last_seen": day, "status": "waiting",
                          "decided": None, "proposal": p}
            new += 1
    for k, e in entries.items():
        d = decisions.get(k)
        if d:
            e["status"] = STATUS.get(d.get("decision"), e.get("status") or "waiting")
            e["decided"] = d.get("date") or e.get("decided")
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(entries.values(), key=lambda e: (e.get("first_seen") or "", e["key"]))
    path.write_text("".join(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n" for e in ordered), encoding="utf-8")
    return {"new": new, "total": len(ordered)}


def read_requests(root: Path) -> list[dict]:
    try:
        data = json.loads((root / "suggestions" / "requests.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [r for r in data.get("requests") or [] if isinstance(r, dict) and r.get("key")]


def requested(root: Path, section: str, decisions: dict[str, dict]) -> list[dict]:
    """The section's requested suggestions still to include: requested after their last decision (or never decided)."""
    entries = {e["key"]: e for e in read_jsonl(section_file(root, section)) if e.get("key")}
    out = []
    for r in read_requests(root):
        if (r.get("section") or "main") != section or r["key"] not in entries:
            continue
        d = decisions.get(r["key"])
        if d and str(d.get("date") or "") >= str(r.get("requested") or ""):
            continue                                   # decided again since the request: the request is done
        p = dict(entries[r["key"]]["proposal"])
        p["requested"] = True
        out.append(p)
    return out


def carried(root: Path, section: str, decisions: dict[str, dict]) -> list[dict]:
    """The section's suggestions never decided and not requested: offered again in the next reviews, not ticked."""
    taken = {r["key"] for r in read_requests(root) if (r.get("section") or "main") == section}
    out = []
    for e in read_jsonl(section_file(root, section)):
        k = e.get("key")
        if k and e.get("status") == "waiting" and k not in decisions and k not in taken and e.get("proposal"):
            out.append(dict(e["proposal"], carried=True))
    return out


def known(root: Path, section: str, decisions: dict[str, dict]) -> list[dict]:
    """Every archived suggestion with its status and latest decision, for the repeat check (kgkit/duplicates.py)."""
    out = []
    for e in read_jsonl(section_file(root, section)):
        if e.get("key"):
            d = decisions.get(e["key"]) or {}
            out.append(dict(e, decision=d.get("decision")))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kgkit.archive", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=["add", "requested", "known"])
    ap.add_argument("--dir", required=True, help="checkout of the suggestions branch")
    ap.add_argument("--section", default="main")
    ap.add_argument("--proposals", help="add: the run's proposals.json")
    ap.add_argument("--decisions", help="the section's decisions.jsonl")
    ap.add_argument("--out", help="requested: where to write the requested suggestions")
    ap.add_argument("--known", help="requested, known: where to write every archived suggestion (repeat check)")
    ap.add_argument("--day", default=dt.date.today().isoformat())
    a = ap.parse_args(argv)
    root, section = Path(a.dir), a.section or "main"
    decisions = decisions_by_key(a.decisions)
    if a.action == "add":
        try:
            props = json.loads(Path(a.proposals).read_text(encoding="utf-8")).get("proposals") or []
        except (OSError, json.JSONDecodeError, AttributeError):
            props = []
        res = add(root, section, props, decisions, a.day)
        print(f"Suggestions archive: {res['new']} new, {res['total']} kept for {section}")
        return 0
    if a.known:
        Path(a.known).parent.mkdir(parents=True, exist_ok=True)
        Path(a.known).write_text(json.dumps({"known": known(root, section, decisions)}, ensure_ascii=False), encoding="utf-8")
    if a.action == "known":
        return 0
    got = requested(root, section, decisions)
    back = carried(root, section, decisions)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"requested": got, "carried": back}, ensure_ascii=False), encoding="utf-8")
    print(f"Requested from the archive: {len(got)} for {section}; offered again: {len(back)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
