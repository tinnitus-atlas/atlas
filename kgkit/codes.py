"""Shared-code check: standard identifiers on records, so every topic joins one graph.

Reads the `codes:` section of the settings file. For each record kind listed under `required`, a record must
carry at least one identifier (in `xrefs`) from the allowed vocabularies. The check also catches:
- identifiers that do not match the vocabulary's format (for example MONDO:123 instead of MONDO:0000123);
- one identifier given as an exact code on two different records (they would merge into one node);
- an identifier listed both as exact (`xrefs`) and as a close match on the same record;
- two records with the same name but different codes, across this topic and any other topic listed in
  `codes.other_records` (hub sections that must agree).

Topics outside medicine set their own vocabularies (or none) in their settings file; nothing here is specific to
one field. Runs offline.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .common import normalise, write_report

# Format of common vocabularies. Unknown prefixes are accepted as long as they look like PREFIX:local-id.
FORMATS = {
    "MONDO": r"^MONDO:\d{7}$",
    "HP": r"^HP:\d{7}$",
    "MAXO": r"^MAXO:\d{7}$",
    "UBERON": r"^UBERON:\d{7}$",
    "CHEBI": r"^CHEBI:\d+$",
    "CLINICALTRIALS": r"^CLINICALTRIALS:NCT\d{8}$",
    "DOID": r"^DOID:\d+$",
    "WIKIDATA": r"^WIKIDATA:Q\d+$",
}
GENERIC = r"^[A-Za-z][A-Za-z0-9_.-]*:\S+$"


def prefix(code: str) -> str:
    return code.split(":", 1)[0].upper() if ":" in code else ""


def well_formed(code: str) -> bool:
    pattern = FORMATS.get(prefix(code), GENERIC)
    return bool(re.match(pattern, code))


def close_ids(record: dict) -> set[str]:
    out = set()
    for m in record.get("closeMatches") or []:
        out.add(m.get("id") if isinstance(m, dict) else m)
    return {x for x in out if x}


def load_other(paths: list[str], base: Path) -> dict[str, list[dict]]:
    sections = {}
    for p in paths or []:
        path = (base / p) if not Path(p).is_absolute() else Path(p)
        if not path.exists():
            sections[str(p)] = None
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        sections[str(p)] = data["records"] if isinstance(data, dict) else data
    return sections


def check(records: list[dict], conf: dict, others: dict[str, list[dict] | None] | None = None) -> dict:
    required: dict = conf.get("required") or {}
    issues: list[dict] = []

    def issue(level, rid, what, fix):
        issues.append({"level": level, "record": rid, "issue": what, "fix": fix})

    exact_owner: dict[str, str] = {}
    for r in records:
        rid, xrefs = r.get("id"), list(r.get("xrefs") or [])
        for x in xrefs:
            if not well_formed(x):
                issue("error", rid, f"identifier {x} is not in the expected format",
                      "correct it from the vocabulary's own release file")
            if x in exact_owner and exact_owner[x] != rid:
                issue("error", rid, f"identifier {x} is also the exact code of {exact_owner[x]}",
                      "decide which record the term describes; give the other a close match instead")
            exact_owner.setdefault(x, rid)
        both = set(xrefs) & close_ids(r)
        for x in sorted(both):
            issue("error", rid, f"identifier {x} is listed as both exact and close",
                  "keep it in one place only")
        allowed = required.get(r.get("kind"))
        if allowed:
            allowed_up = {a.upper() for a in allowed}
            if not any(prefix(x) in allowed_up for x in xrefs):
                near = sorted(x for x in close_ids(r) if prefix(x) in allowed_up)
                if near:
                    issue("warning", rid, f"no exact {'/'.join(allowed)} code; close match only ({', '.join(near)})",
                          "fine if no exact term exists; consider a term request")
                else:
                    issue("error", rid, f"no {'/'.join(allowed)} code",
                          "look the term up in the vocabulary's release file and add it to xrefs")
        preferred = (conf.get("preferred") or {}).get(r.get("kind"))
        if preferred and not any(prefix(x) == preferred.upper() for x in xrefs):
            near = [x for x in close_ids(r) if prefix(x) == preferred.upper()]
            issue("warning", rid, f"no exact {preferred} code" + (f" (close match: {', '.join(near)})" if near else ""),
                  f"add the {preferred} code when an exact term exists, so other topics link to this record")

    # Same name, different codes across hub sections.
    for section, recs in (others or {}).items():
        if recs is None:
            issue("warning", None, f"other section {section} not found", "fix the path in codes.other_records")
            continue
        mine = {normalise(r.get("name", "")): r for r in records}
        for o in recs:
            r = mine.get(normalise(o.get("name", "")))
            if not r or r.get("kind") != o.get("kind"):
                continue
            a, b = set(r.get("xrefs") or []), set(o.get("xrefs") or [])
            if a and b and not (a & b):
                issue("error", r.get("id"), f"same name as {o.get('id')} in {section} but no shared code",
                      "agree one code for both sections")

    errors = sum(1 for i in issues if i["level"] == "error")
    return {"issues": issues, "counts": {"errors": errors, "warnings": len(issues) - errors},
            "blocking": bool(conf.get("blocking", True)) and errors > 0}


def _read(path) -> list[dict] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("records", data) if isinstance(data, dict) else data


def run(records: list[dict], cfg: dict, reports_dir, base: Path | None = None, cfg_path=None) -> dict:
    conf = cfg.get("codes") or {}
    if not conf:
        result = {"issues": [], "counts": {"errors": 0, "warnings": 0}, "blocking": False, "configured": False}
    else:
        listed = conf.get("other_records")
        if not listed and cfg_path is not None:
            from . import hub
            others = {sid: _read(p) for sid, p in hub.other_records(cfg_path).items()}
        else:
            others = load_other(listed or [], base or Path("."))
        result = check(records, conf, others)
        result["configured"] = True
    write_report(reports_dir, "codes", result)
    return result
