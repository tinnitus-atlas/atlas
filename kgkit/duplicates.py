"""Repeats: a draft that is already in the atlas, already waiting in another open review, or the same device as one
decided before, is marked "Recommended: skip" with a note naming what it repeats, so the reviewer never has to spot
repeats by eye.

What counts as the same:
  - the same identifier: trial number, device clearance number, DOI or other paper id, or record id;
  - the same device: the same name (ignoring version numbers in brackets) from the same company (first word of the
    company name, so a company that renamed itself still matches, e.g. "Acme Hearing" and "Acme Sound").
Compared with: the published records, every draft in the other open reviews of the same section, and the decided
suggestions in the archive (kgkit/archive.py). Drafts requested from the archive are never marked.

Inputs from the run (written by tools/suggestions_archive.sh requested, both optional; missing files mean "nothing
to compare with"):
  <reports>/open_reviews.json      {"reviews": [{"number", "title", "proposals": [...]}]}
  <reports>/known_suggestions.json {"known": [{"key", "status", "first_seen", "decided", "decision", "proposal"}]}

Exact copies of a draft still waiting in an open review are left out of the run altogether (waiting_keys); the
nightly and the backfill both do this.

Command line (needs gh and git; never fails the run):
  python3 -m kgkit.duplicates open-reviews --config <settings file> --out <reports>/open_reviews.json
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SKIP_SCORE = 0.3
COMPANY_WORDS = re.compile(r"\b(inc|ltd|llc|gmbh|ag|ab|a s|as|co|corp|corporation|company|limited|sa|srl|bv|oy|plc|"
                           r"the|medical|laboratories|labs)\b")


def norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def _rec(p: dict) -> dict:
    return (p.get("apply") or {}).get("new_record") or {}


def _tail(ident) -> str:
    """"CLINICALTRIALS:NCT0123" and "NCT0123" are the same identifier; so are "doi:10.1/x" and "10.1/x"."""
    s = str(ident or "").strip().lower()
    return s.split(":", 1)[1] if re.match(r"^[a-z_]+:", s) and not s.startswith("10.") else s


def ids_of_proposal(p: dict) -> set[str]:
    a, r = p.get("apply") or {}, _rec(p)
    out = {_tail(x) for x in [a.get("cite"), r.get("key"), *(r.get("xrefs") or [])] if x}
    if p.get("type") == "update" and a.get("record"):
        out.add(f"update:{a.get('record')}:{a.get('field')}:{a.get('to')}".lower())
    return {x for x in out if x}


def ids_of_record(r: dict) -> set[str]:
    out = {_tail(x) for x in [r.get("key"), *(r.get("xrefs") or [])] if x}
    for name, fact in (r.get("facts") or {}).items():
        if name.endswith(("_number", "_id")):
            v = fact.get("value") if isinstance(fact, dict) else fact
            if v:
                out.add(_tail(v))
    return {x for x in out if x}


def company_of(p: dict) -> str:
    m = re.search(r"\(([^()]*)\)\s*$", p.get("claim") or "")
    return m.group(1) if m else ""


def company_word(company: str) -> str:
    words = COMPANY_WORDS.sub(" ", norm(company)).split()
    return words[0] if words else ""


def device_name(name) -> str:
    return norm(re.sub(r"\([^()]*\)", " ", str(name or "")))


def device_sig(p: dict) -> tuple[str, str] | None:
    r = _rec(p)
    if p.get("type") != "new_record" or r.get("kind") != "device" or not r.get("name"):
        return None
    name = device_name(r["name"])
    return (name, company_word(company_of(p))) if name else None


def label_of(p: dict) -> str:
    r = _rec(p)
    key = r.get("key") or (p.get("apply") or {}).get("cite") or ""
    name = r.get("name") or re.sub(r"^[^:]*:\s*", "", p.get("claim") or "")
    return f"{key} {name}".strip() if key and str(key) not in str(name) else str(name)


def _day(s) -> str:
    import datetime as dt
    try:
        d = dt.date.fromisoformat(str(s)[:10])
        return f"{d.day} {d.strftime('%b')}"
    except ValueError:
        return str(s or "")


def _skip(p: dict, why: str) -> None:
    sc = p.setdefault("screen", {})
    sc.update({"score": min(SKIP_SCORE, sc.get("score", SKIP_SCORE)), "recommendation": "skip", "pre_ticked": False,
               "reason": why[:320], "repeat": True})


def mark(props: list[dict], records: list[dict], open_reviews: list[dict] | None = None,
         known: list[dict] | None = None) -> int:
    """Mark repeats as skip with a note naming what they repeat. Returns how many were marked."""
    by_id: dict[str, dict] = {}
    for r in records:
        for i in ids_of_record(r):
            by_id.setdefault(i, r)
    rec_dev = {device_name(r.get("name")): r for r in records if r.get("kind") == "device" and r.get("name")}
    waiting_id: dict[str, tuple[dict, int, dict]] = {}
    waiting_dev: dict[tuple[str, str], tuple[dict, int, dict]] = {}
    for rv in open_reviews or []:
        for n, q in enumerate(rv.get("proposals") or [], 1):
            for i in ids_of_proposal(q):
                waiting_id.setdefault(i, (rv, n, q))
            s = device_sig(q)
            if s:
                waiting_dev.setdefault(s, (rv, n, q))
    decided_dev: dict[tuple[str, str], dict] = {}
    for e in known or []:
        if e.get("status") in ("approved", "declined") and isinstance(e.get("proposal"), dict):
            s = device_sig(e["proposal"])
            if s:
                decided_dev.setdefault(s, e)
    seen_here: dict[str, dict] = {}
    marked = 0
    for p in props:
        if p.get("requested"):
            continue
        ids, sig, why = ids_of_proposal(p), device_sig(p), None
        hit = next((by_id[i] for i in ids if i in by_id), None)
        if hit:
            why = f"already in the atlas as {hit.get('name') or hit.get('id')}"
        elif sig and sig[0] in rec_dev:
            why = f"same device as {rec_dev[sig[0]].get('name')}, already in the atlas"
        else:
            w = next((waiting_id[i] for i in ids if i in waiting_id), None) or (waiting_dev.get(sig) if sig else None)
            if w:
                rv, n, q = w
                why = f"repeats item {n} in run #{rv.get('number')} ({label_of(q)}), still waiting there"
            elif sig and sig in decided_dev:
                e = decided_dev[sig]
                why = (f"same device as {label_of(e['proposal'])}, {e['status']} on "
                       f"{_day(e.get('decided') or e.get('first_seen'))}")
            else:
                first = next((seen_here[i] for i in ids if i in seen_here), None)
                if first is not None:
                    why = f"same as {label_of(first)}, earlier in this run"
        for i in ids:
            seen_here.setdefault(i, p)
        if why:
            _skip(p, f"Repeat: {why}")
            marked += 1
    return marked


def _load(path: Path, field: str) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        got = data.get(field) if isinstance(data, dict) else None
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def load_inputs(reports) -> tuple[list[dict], list[dict]]:
    reports = Path(reports)
    return _load(reports / "open_reviews.json", "reviews"), _load(reports / "known_suggestions.json", "known")


def _run(args: list[str]) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=120).stdout


def open_reviews(runner=_run, section: dict | None = None) -> list[dict]:
    """Drafts of this section's open reviews (default: main), read from each review branch's proposals file."""
    from . import hub
    sec = section or {"legacy": True, "id": None, "reports": "reports"}
    prs = json.loads(runner(["gh", "pr", "list", "--state", "open", "--search", "Nightly proposals in:title",
                             "--json", "number,headRefName,title"]) or "[]")
    out = []
    for pr in prs:
        head = pr.get("headRefName")
        if not head or ("title" in pr and not hub.owns_title(pr.get("title") or "", sec)):
            continue
        try:
            runner(["git", "fetch", "-q", "origin", head])
            data = json.loads(runner(["git", "show", f"FETCH_HEAD:{sec['reports']}/proposals.json"]) or "{}")
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        props = data.get("proposals") if isinstance(data, dict) else None
        if isinstance(props, list):
            out.append({"number": pr.get("number"), "title": pr.get("title"), "proposals": props})
    return out


def waiting_keys(reviews: list[dict]) -> set[str]:
    """Keys of the feed drafts already waiting in an open review: a run leaves exact copies out altogether."""
    from . import proposals
    return {k for rv in reviews for p in rv.get("proposals") or []
            for k in [proposals.proposal_key(p) if p.get("type") in proposals.SEEN_TYPES else None] if k}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kgkit.duplicates", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=["open-reviews"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        from . import hub
        got = open_reviews(_run, hub.section_for(a.config))
    except (subprocess.SubprocessError, ValueError, OSError, Exception) as exc:  # noqa: BLE001 - never fails the run
        print(f"open reviews not read: {exc}", file=sys.stderr)
        got = []
    Path(a.out).write_text(json.dumps({"reviews": got}, ensure_ascii=False), encoding="utf-8")
    print(f"Open reviews to compare with: {len(got)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
