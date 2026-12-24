"""Command line: python3 -m kgkit --config kit.yaml --records records.json --reports reports/ [--only ...] [--offline]

Run order: feeds, factcheck, doi, retractions, audit, codes, freshness, proposals. Writes one JSON report per check, plus
held_records.json (records the site must not publish), summary.json and summary.md (a short digest).

Exit codes: 0 nothing blocking; 1 blocking findings (held records or a freshness breach); 2 bad input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import audit, codes, doi_check, factcheck, feeds, freshness, proposals, retractions
from .common import Http, KitError, load_config, load_records, write_report

ORDER = ["feeds", "factcheck", "doi", "retractions", "audit", "codes", "freshness", "proposals"]
NETWORK = {"feeds", "factcheck", "doi", "retractions"}


def summarise(results: dict) -> tuple[dict, str]:
    held = sorted(set((results.get("doi") or {}).get("held_records", [])) |
                  set((results.get("audit") or {}).get("held_records", [])) |
                  set((results.get("retractions") or {}).get("held_records", [])))
    fr = results.get("freshness") or {}
    cd = results.get("codes") or {}
    blocking = bool(held) or bool(fr.get("breach")) or bool(cd.get("blocking"))
    s = {
        "blocking": blocking,
        "held_records": held,
        "doi": (results.get("doi") or {}).get("counts"),
        "audit": (results.get("audit") or {}).get("counts"),
        "factcheck": (results.get("factcheck") or {}).get("counts"),
        "codes": cd.get("counts"),
        "freshness": {k: fr.get(k) for k in ("critical_stale", "critical_records", "critical_stale_share", "breach")} if fr else None,
        "new_trials": len(((results.get("feeds") or {}).get("trials") or {}).get("candidates") or []),
        "new_papers": len(((results.get("feeds") or {}).get("papers") or {}).get("candidates") or []),
        "new_devices": len(((results.get("feeds") or {}).get("devices") or {}).get("candidates") or []),
        "proposals": (results.get("proposals") or {}).get("count"),
        "already_reviewed_skipped": (results.get("proposals") or {}).get("already_reviewed_skipped", 0),
        "skipped_checks": [c for c in ORDER if c not in results],
    }
    doi = results.get("doi") or {}
    unreachable = []
    n = (doi.get("counts") or {}).get("unreachable", 0)
    if n:
        unreachable.append(f"Europe PMC ({n} citations not checked)")
    n = len((results.get("factcheck") or {}).get("unreachable") or [])
    if n:
        unreachable.append(f"ClinicalTrials.gov ({n} trials not checked)")
    for feed in ("trials", "papers", "devices"):
        if (((results.get("feeds") or {}).get(feed)) or {}).get("status") == "unreachable":
            unreachable.append(f"{feed} feed")
    n = ((results.get("retractions") or {}).get("counts") or {}).get("unreachable", 0)
    if n:
        unreachable.append(f"Crossref ({n} papers not checked for retraction)")
    s["unreachable"] = unreachable
    status = "BLOCKING ISSUES" if blocking else ("INCOMPLETE (services unreachable)" if unreachable else "all clear")
    lines = [f"Status: {status}"]
    if unreachable:
        lines.append("Could not reach: " + "; ".join(unreachable))
    rt = results.get("retractions") or {}
    if rt:
        c = rt.get("counts") or {}
        line = f"Retraction check: {rt.get('papers', 0)} cited papers, {c.get('retracted', 0)} retracted, {c.get('flagged', 0)} flagged"
        for f in (rt.get("found") or [])[:5]:
            line += f"; {f['doi']} ({f['notice'].replace('_', ' ')}, cited by {', '.join(f['records'])})"
        lines.append(line)
    if held:
        lines.append(f"Held back from publishing ({len(held)}): " + ", ".join(held[:10]) + (" ..." if len(held) > 10 else ""))
    if cd.get("configured"):
        c = cd.get("counts") or {}
        line = f"Standard codes: {c.get('errors', 0)} errors, {c.get('warnings', 0)} warnings"
        errs = [i for i in cd.get("issues") or [] if i["level"] == "error"]
        if errs:
            line += "; " + "; ".join(f"{i['record']}: {i['issue']}" for i in errs[:5])
        lines.append(line)
    if fr:
        lines.append(f"Freshness: {fr.get('critical_stale')} of {fr.get('critical_records')} critical records stale"
                     + (" (limit exceeded)" if fr.get("breach") else ""))
    if s["factcheck"]:
        fc = s["factcheck"]
        lines.append(f"Registry mismatches: {fc.get('high', 0)} high, {fc.get('medium', 0)} medium, {fc.get('low', 0)} low")
    lines.append(f"Feeds: {s['new_trials']} new trials, {s['new_papers']} new papers, {s['new_devices']} new FDA device decisions")
    lines.append(f"Proposals awaiting approval: {s['proposals'] or 0}")
    if s["already_reviewed_skipped"]:
        lines.append(f"Not proposed again (already reviewed): {s['already_reviewed_skipped']}")
    pr = results.get("proposals") or {}
    if pr.get("parked_waiting") or pr.get("parked_due"):
        lines.append(f"Maybe later: {pr.get('parked_due', 0)} due again in this list, {pr.get('parked_waiting', 0)} still parked")
    if pr.get("pre_ticked"):
        lines.append(f"Pre-ticked by the screener (untick if you disagree): {pr['pre_ticked']}")
    if s["skipped_checks"]:
        lines.append("Not run: " + ", ".join(s["skipped_checks"]))
    return s, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kgkit", description="Knowledge Quality Kit checks")
    ap.add_argument("--config", required=True)
    ap.add_argument("--records", required=True)
    ap.add_argument("--reports", default="reports")
    ap.add_argument("--only", help="comma-separated subset of: " + ",".join(ORDER))
    ap.add_argument("--offline", action="store_true", help="skip checks that need the network")
    ap.add_argument("--cache", default=".cache/http", help="HTTP cache folder")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        records = load_records(args.records)
    except KitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    wanted = [c for c in ORDER if not args.only or c in args.only.split(",")]
    if args.offline:
        wanted = [c for c in wanted if c not in NETWORK]
    http = Http(cache_dir=args.cache)
    reports = Path(args.reports)
    results: dict = {}
    for check in wanted:
        if check == "feeds":
            results[check] = feeds.run(records, cfg, http, reports)
        elif check == "factcheck":
            results[check] = factcheck.run(records, cfg, http, reports)
        elif check == "retractions":
            results[check] = retractions.run(records, http, reports)
        elif check == "doi":
            results[check] = doi_check.run(records, http, reports)
        elif check == "audit":
            results[check] = audit.run(records, cfg, reports)
        elif check == "codes":
            results[check] = codes.run(records, cfg, reports, base=Path(args.config).resolve().parent, cfg_path=args.config)
        elif check == "freshness":
            results[check] = freshness.run(records, cfg, reports)
        elif check == "proposals":
            seen_file = Path(args.records).parent / "seen_proposals.json"
            seen = {e["key"] for e in json.loads(seen_file.read_text())} if seen_file.exists() else set()
            from .decisions import load_history, load_parked
            req_file = reports / "requested.json"   # written by run_nightly.sh from the suggestions archive
            try:
                data = json.loads(req_file.read_text()) if req_file.exists() else {}
                req = (data.get("requested") or []) + (data.get("carried") or [])   # carried: offered again, not ticked
            except (OSError, ValueError):
                req = []
            from .duplicates import load_inputs   # written by tools/suggestions_archive.sh requested
            open_rv, known = load_inputs(reports)
            results[check] = proposals.run(records, cfg, reports, seen, load_parked(args.records), load_history(args.records),
                                           requested=req, open_reviews=open_rv, known=known)
        print(f"ran {check}")

    summary, text = summarise(results)
    write_report(reports, "summary", summary)
    write_report(reports, "held_records", {"held_records": summary["held_records"]})
    (reports / "summary.md").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 1 if summary["blocking"] else 0


if __name__ == "__main__":
    sys.exit(main())
