"""Apply approved proposals to the records. Closes the approval loop.

How approval works: the nightly pull request carries proposals.md as its description. Each proposal has a
"- [ ] Approved" box. A person ticks the boxes they accept (GitHub lets you tick them directly in the pull
request description) and merges. This script then reads the merged pull request's description, finds the
ticked proposals, and applies only those.

Rules:
  update        sets the field only if the record still holds the value the proposal expected ("from");
                otherwise it is reported as a conflict and skipped. The record's asOf becomes today and the
                evidence URL is added to its sources.
  new_record    adds a draft record (for example a new trial) linked to the configured condition record;
                skipped if a record with the same id or registry identifier already exists.
  review_paper  adds the paper to records/review_queue.json for a person or agent to read; it never edits
                the records directly.
  draft         writes a drafted TL;DR, summary and quoted relationships into a bare entry, only if the entry
                still holds the placeholder TL;DR the draft was written against; marks the relationships as
                checked by a person (the person ticked the box).
Each pull request is applied once; its number is stored in records/applied_prs.json.
Every feed proposal (new record or paper) in a merged pull request with at least one ticked box, ticked or
not, is added to records/seen_proposals.json so that ignored items are not proposed again, except items ticked
"Maybe later": those go to records/parked.json and come back when due (see kgkit/decisions.py). Every decision
is added to records/decisions.jsonl. A merged pull
request with no box ticked is skipped entirely: nothing is applied, it is not marked as applied, and its
items stay open (they are proposed again, and ticking a box later still counts). The skip is written to the
notes file (--notes) so the nightly digest can say so.

Usage:
  python3 -m kgkit.apply --config kit.yaml --records records/x.json --from-github
  python3 -m kgkit.apply --config kit.yaml --records records/x.json --body pr_body.md --proposals proposals.json --label manual-1
Exit codes: 0 applied or nothing to do; 1 applied changes broke the audit (nothing written); 2 bad input.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from . import audit, decisions, hub
from .common import KitError, load_config, load_records, visible
from .proposals import SEEN_TYPES, proposal_key

HEADING = re.compile(r"^## (\d+)\. (.+)$")
HELD_REASON = ("the details shown in the review differ from the data that would be applied; not applied and left "
               "open for the next review")
TICK = re.compile(r"^- \[([ xX])\] Approved\s*$")


def approved_numbers(body: str) -> dict[int, str]:
    """Map proposal number -> heading text for every section whose Approved box is ticked. Reads only the visible
    text (see common.visible); a number whose heading appears twice is ambiguous and never counts."""
    text = visible(body)
    counts: dict[int, int] = {}
    for line in text.splitlines():
        h = HEADING.match(line.strip())
        if h:
            counts[int(h.group(1))] = counts.get(int(h.group(1)), 0) + 1
    out, current = {}, None
    for line in text.splitlines():
        h = HEADING.match(line.strip())
        if h:
            current = (int(h.group(1)), h.group(2).strip())
            continue
        t = TICK.match(line.strip())
        if t and current:
            if t.group(1).lower() == "x" and counts.get(current[0]) == 1:
                out[current[0]] = current[1]
            current = None
    return out


def _flat(text: str) -> str:
    return " ".join(text.split())


def shown_details(body: str, number: int) -> str | None:
    """The folded details of item `number` as the reviewer sees them (whitespace collapsed), or None when the item is
    not shown exactly once or has no details block."""
    text = visible(body, keep_details=True)
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if (h := HEADING.match(line.strip())) and int(h.group(1)) == number]
    if len(starts) != 1:
        return None
    rest = lines[starts[0] + 1:]
    end = next((i for i, line in enumerate(rest) if line.startswith("## ") or line.startswith("# ")), len(rest))
    section = "\n".join(rest[:end])
    m = re.search(r"<details><summary>[^<]*</summary>(.*?)</details>", section, flags=re.S)
    return _flat(m.group(1)) if m else None


def shown_matches(body: str, number: int, proposal: dict) -> bool:
    from .proposals import detail_lines
    shown = shown_details(body, number)
    try:
        return shown is not None and shown in {_flat("\n".join(detail_lines(proposal))),
                                               _flat("\n".join(detail_lines(proposal, legacy=True)))}
    except KeyError:
        return False


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def set_field(record: dict, field: str, value, source: str | None):
    if field.startswith("facts."):
        key = field.split(".", 1)[1]
        record.setdefault("facts", {})[key] = {"value": value, "source": source}
    else:
        record[field] = value


def get_field(record: dict, field: str):
    if field.startswith("facts."):
        fact = (record.get("facts") or {}).get(field.split(".", 1)[1])
        return fact.get("value") if isinstance(fact, dict) else fact
    return record.get(field)


def apply_selected(records: list[dict], proposals: list[dict], approved: dict[int, str], cfg: dict,
                   review_queue: list[dict], today: str, body: str | None = None) -> dict:
    by_id = {r["id"]: r for r in records}
    prefix = cfg["project"].get("prefix", "kg")
    condition = ((cfg.get("feeds") or {}).get("trials") or {}).get("condition_record")
    result = {"applied": [], "skipped": [], "conflicts": []}
    for number, heading in sorted(approved.items()):
        if number < 1 or number > len(proposals):
            result["skipped"].append({"number": number, "reason": "no proposal with this number"})
            continue
        p = proposals[number - 1]
        if p.get("claim", "").strip() != heading:
            result["skipped"].append({"number": number, "reason": "heading does not match the proposal; list was edited or reordered"})
            continue
        if body is not None and not shown_matches(body, number, p):
            result["skipped"].append({"number": number, "reason": HELD_REASON})
            continue
        a = p.get("apply") or {}
        if p["type"] == "update":
            rec = by_id.get(a.get("record"))
            if rec is None:
                result["skipped"].append({"number": number, "reason": f"record {a.get('record')} no longer exists"})
            elif get_field(rec, a["field"]) != a.get("from"):
                result["conflicts"].append({"number": number, "record": rec["id"], "field": a["field"],
                                            "expected": a.get("from"), "found": get_field(rec, a["field"])})
            else:
                set_field(rec, a["field"], a["to"], p.get("source"))
                rec["asOf"] = today
                if p.get("source") and all(s.get("url") != p["source"] for s in rec.get("sources") or []):
                    rec.setdefault("sources", []).append({"url": p["source"], "label": "Registry entry (applied proposal)"})
                result["applied"].append({"number": number, "record": rec["id"], "field": a["field"], "to": a["to"]})
        elif p["type"] == "new_record":
            draft = copy.deepcopy(a.get("new_record") or {})
            xrefs = draft.get("xrefs") or []
            kind = draft.get("kind", "trial")
            key = draft.get("key") or (xrefs[0].split(":", 1)[1] if xrefs else draft.get("name", "record"))
            new_id = f"{prefix}:{kind}-{slug(key)}"
            known = {x for r in records for x in r.get("xrefs") or []}
            known_keys = {str((r.get("facts") or {}).get(draft.get("key_fact"), {}).get("value"))
                          for r in records if draft.get("key_fact")}
            if new_id in by_id or any(x in known for x in xrefs) or (draft.get("key") and str(draft["key"]) in known_keys):
                result["skipped"].append({"number": number, "reason": f"{new_id} or its identifier already exists"})
                continue
            record = {"id": new_id, "kind": kind, "name": draft.get("name") or new_id,
                      "tldr": "Draft record from a registry feed; summary still to be written.", "asOf": today,
                      "sources": [{"url": p.get("source"), "label": "Registry entry"}]}
            if xrefs:
                record["xrefs"] = xrefs
            if draft.get("status"):
                record["status"] = draft["status"]
            if draft.get("facts"):
                record["facts"] = draft["facts"]
            if condition:
                record["relations"] = [{"predicate": draft.get("link_predicate", "studies_condition"), "object": condition,
                                        "knowledgeLevel": "not_provided",
                                        "agentType": "manual_validation_of_automated_agent"}]
            records.append(record)
            by_id[new_id] = record
            result["applied"].append({"number": number, "record": new_id, "created": True})
        elif p["type"] == "review_paper":
            cite = a.get("cite")
            if any(q.get("cite") == cite for q in review_queue):
                result["skipped"].append({"number": number, "reason": f"{cite} is already in the review queue"})
                continue
            review_queue.append({"cite": cite, "title": p.get("claim", "").replace("Review new paper for relevant claims: ", ""),
                                 "url": p.get("source"), "added": today, "status": "to_read"})
            result["applied"].append({"number": number, "queued": cite})
        elif p["type"] == "draft":
            rec = by_id.get(a.get("record"))
            if rec is None:
                result["skipped"].append({"number": number, "reason": f"record {a.get('record')} no longer exists"})
            elif (rec.get("tldr") or "").strip() != (a.get("expect_tldr") or "").strip():
                result["conflicts"].append({"number": number, "record": rec["id"], "field": "tldr",
                                            "expected": a.get("expect_tldr"), "found": rec.get("tldr")})
            else:
                rec["tldr"], rec["summary"], rec["asOf"] = a["tldr"].strip(), a["summary"].strip(), today
                existing = {(x.get("predicate"), x.get("object"), x.get("quote")) for x in rec.get("relations") or []}
                for rel in a.get("relations") or []:
                    if (rel["predicate"], rel["object"], rel["quote"]) in existing:
                        continue
                    rec.setdefault("relations", []).append({
                        "predicate": rel["predicate"], "object": rel["object"], "quote": rel["quote"].strip(),
                        **({"sourceUrl": a["source_url"]} if a.get("source_url") else {}),
                        "knowledgeLevel": "knowledge_assertion", "agentType": "manual_validation_of_automated_agent"})
                if a.get("provenance"):
                    rec["provenance"] = dict(a["provenance"], approved_on=today)
                result["applied"].append({"number": number, "record": rec["id"], "drafted": True})
        elif p["type"] == "evidence":
            rec = by_id.get(a.get("record"))
            if rec is None:
                result["skipped"].append({"number": number, "reason": f"record {a.get('record')} no longer exists"})
                continue
            have = rec.setdefault("evidence", {})
            clash = [k for k in (a.get("fields") or {}) if k in have and have[k] != a["fields"][k]]
            if clash:
                result["conflicts"].append({"number": number, "record": rec["id"], "field": "evidence." + ",".join(clash),
                                            "expected": None, "found": {k: have[k] for k in clash}})
                continue
            for k, v in (a.get("fields") or {}).items():
                have[k] = v
            if a.get("provenance"):
                rec.setdefault("provenance", {})["evidence"] = dict(a["provenance"], approved_on=today)
            rec["asOf"] = today
            result["applied"].append({"number": number, "record": rec["id"], "evidence": sorted(a.get("fields") or {})})
        else:
            result["skipped"].append({"number": number, "reason": f"unknown proposal type {p.get('type')}"})
    return result


# ---------------------------------------------------------------------------
# GitHub mode
# ---------------------------------------------------------------------------

Runner = Callable[[list[str]], str]


def run_cmd(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


TRUSTED_AUTHORS = ",".join(filter(None, (os.environ.get("REVIEW_OWNER", ""), os.environ.get("REVIEW_BOT", ""))))  # untrusted-text rule: only these accounts' pull requests are read


def trusted_default() -> str:
    """The site's owner and bot from the repository settings (REVIEW_OWNER, REVIEW_BOT; the launcher sets them for
    every new site), else this repository's original accounts. A bot like github-actions[bot] is also matched in the
    form the GitHub command line reports it (app/github-actions)."""
    owner, bot = os.environ.get("REVIEW_OWNER", "").strip(), os.environ.get("REVIEW_BOT", "").strip()
    app = os.environ.get("SHIPIT_APP_LOGIN", "").strip()   # the site's own app, which signs the automation in
    if not (owner or bot or app):
        return TRUSTED_AUTHORS
    names = [n for n in (owner, bot, app) if n]
    for b in (bot, app):
        if b.endswith("[bot]"):
            names.append("app/" + b[: -len("[bot]")])
    return ",".join(dict.fromkeys(names))


def merged_proposal_prs(runner: Runner, limit: int = 30, section: dict | None = None) -> list[dict]:
    """Merged review pull requests by trusted accounts, oldest first. With `section` (kgkit.hub job settings): only
    that section's, matched by the title tag; without: only untagged ones (the main section)."""
    out = runner(["gh", "pr", "list", "--state", "merged", "--search", "Nightly proposals in:title",
                  "--limit", str(limit), "--json", "number,title,body,mergeCommit,author,mergedAt"])
    trusted = {a.strip() for a in os.environ.get("NIGHTLY_TRUSTED_AUTHORS", trusted_default()).split(",") if a.strip()}
    prs = [p for p in json.loads(out or "[]")
           if (p.get("author") or {}).get("login") in trusted and (p.get("title") or "").startswith("Nightly proposals")
           and hub.title_section(p.get("title") or "") == (None if section is None or section["legacy"] else section["id"])]
    return sorted(prs, key=lambda p: p["number"])


EDIT_QUERY = ("query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
              "{pullRequest(number:$number){lastEditedAt mergedAt}}}")


def edited_after_merge(runner: Runner, number: int, merged_at: str | None) -> bool | None:
    """True when the pull request's text was edited after it was merged (then it is no longer what was approved),
    False when not, None when GitHub could not say. Reads GitHub's own edit time, which nobody can set."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    try:
        if "/" not in repo:
            repo = runner(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"]).strip()
        owner, name = repo.split("/", 1)
        out = runner(["gh", "api", "graphql", "-f", f"query={EDIT_QUERY}", "-f", f"owner={owner}", "-f",
                      f"name={name}", "-F", f"number={number}"])
        pr = json.loads(out)["data"]["repository"]["pullRequest"]
    except Exception:  # noqa: BLE001 - an unknown answer is reported, never guessed
        return None
    edited, merged = pr.get("lastEditedAt"), pr.get("mergedAt") or merged_at
    return bool(edited and merged and edited > merged)


def proposals_at(runner: Runner, commit: str, section: dict | None = None) -> list[dict]:
    return report_at(runner, commit, section).get("proposals", [])


def report_at(runner: Runner, commit: str, section: dict | None = None) -> dict:
    """The proposals file a review pull request carried (reports/proposals.json, or reports/<id>/ for a section)."""
    folder = section["reports"] if section else "reports"
    return json.loads(runner(["git", "show", f"{commit}:{folder}/proposals.json"]))


# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None, runner: Runner = run_cmd) -> int:
    ap = argparse.ArgumentParser(prog="kgkit.apply", description="Apply approved proposals to the records")
    ap.add_argument("--config", required=True)
    ap.add_argument("--records", required=True)
    ap.add_argument("--from-github", action="store_true", help="read merged nightly pull requests with the gh tool")
    ap.add_argument("--body", help="pull request description file (manual mode)")
    ap.add_argument("--proposals", help="proposals.json file (manual mode)")
    ap.add_argument("--label", default="manual", help="identifier stored in applied_prs.json for manual mode")
    ap.add_argument("--notes", help="file to write one line per notice for the nightly digest")
    ap.add_argument("--today", help="date to record (YYYY-MM-DD); default today")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        records = load_records(args.records)
        sec = hub.section_for(args.config)
    except KitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    folder = Path(args.records).parent
    applied_path, queue_path = folder / "applied_prs.json", folder / "review_queue.json"
    seen_path = folder / "seen_proposals.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else []
    applied_prs = json.loads(applied_path.read_text()) if applied_path.exists() else []
    queue = json.loads(queue_path.read_text()) if queue_path.exists() else []
    today = args.today or dt.date.today().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", today):
        print("error: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2

    batches = []
    replaced: list[int] = []
    held_notes: list[str] = []
    if args.from_github:
        try:
            for pr in merged_proposal_prs(runner, section=sec):
                if pr["number"] in applied_prs:
                    continue
                commit = (pr.get("mergeCommit") or {}).get("oid")
                if not commit:
                    continue
                edited = edited_after_merge(runner, pr["number"], pr.get("mergedAt"))
                if edited is not False:
                    why = ("its text was edited after the merge, so it is no longer what was approved"
                           if edited else "GitHub could not say whether its text was edited after the merge")
                    msg = f"pull request #{pr['number']} not applied: {why}; use Re-review to bring its items back"
                    print(f"Skipped: {msg}")
                    held_notes.append(msg)
                    continue
                rep = report_at(runner, commit, sec)
                batches.append((pr["number"], pr.get("body") or "", rep.get("proposals", [])))
                replaced += [n for n in rep.get("replaces") or [] if isinstance(n, int)]
        except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError) as exc:
            print(f"error: could not read merged pull requests: {exc}", file=sys.stderr)
            return 2
    else:
        if not (args.body and args.proposals):
            print("error: give --from-github, or both --body and --proposals", file=sys.stderr)
            return 2
        if args.label.isdigit():
            args.label = int(args.label)  # a pull request number, as the GitHub mode stores it
        if args.label in applied_prs:
            print(f"Already applied: {args.label}")
            return 0
        try:
            body = Path(args.body).read_text(encoding="utf-8")
            props = json.loads(Path(args.proposals).read_text(encoding="utf-8")).get("proposals", [])
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        batches.append((args.label, body, props))

    notes = list(held_notes)
    kept = []
    for label, body, props in batches:
        if approved_numbers(body) or decisions.maybe_numbers(body) or decisions.declined_numbers(body):
            kept.append((label, body, props))
        else:
            ref = f"pull request #{label}" if isinstance(label, int) else f"batch {label}"
            notes.append(f"{ref} was merged with no box ticked; its items stay open")
    batches = kept
    if args.notes:
        Path(args.notes).write_text("".join(n + "\n" for n in notes), encoding="utf-8")
    for n in notes:
        print(f"Skipped: {n}")

    if not batches:
        print("Nothing to apply")
        return 0

    work = copy.deepcopy(records)
    report = []
    for label, body, props in batches:
        res = apply_selected(work, props, approved_numbers(body), cfg, queue, today, body=body)
        report.append({"source": label, **res})

    with tempfile.TemporaryDirectory() as tmp:
        after = set(audit.run(work, cfg, tmp)["held_records"])
        before = set(audit.run(records, cfg, tmp)["held_records"])
    new_blocking = after - before
    if new_blocking:
        print(json.dumps({"error": "applied changes would break the audit; nothing written",
                          "records": sorted(new_blocking), "report": report}, indent=2))
        return 1

    data = json.loads(Path(args.records).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data["records"] = work
    else:
        data = work
    Path(args.records).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    queue_path.write_text(json.dumps(queue, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    known = {e["key"] for e in seen}
    parked = decisions.load_parked(args.records)
    history = []
    held_by = {r["source"]: {x["number"] for x in r["skipped"] if x.get("reason") == HELD_REASON} for r in report}
    for label, body, props in batches:
        held = held_by.get(label, set())
        approved, maybe = set(approved_numbers(body)) - held, decisions.maybe_numbers(body) - held
        declined = decisions.declined_numbers(body) - held
        # Items held back by the details check are neither decided nor seen: they come back in the next review.
        visible_props = [p if i not in held else dict(p, _held=True) for i, p in enumerate(props, 1)]
        parked, final = decisions.update_parked(parked, visible_props, approved, maybe, today, declined)
        history += [e for i, e in enumerate(decisions.entries(label, visible_props, approved, maybe, today,
                                                               decisions.reasons(body), declined), 1) if i not in held]
        for pr_ in props:
            k = proposal_key(pr_) if pr_.get("type") in SEEN_TYPES else None
            if k and k not in known and decisions.key_of(pr_) in final:
                seen.append({"key": k, "reviewed": today})
                known.add(k)
    seen_path.write_text(json.dumps(seen, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    decisions.write_parked(args.records, parked)
    decisions.write_history(args.records, history)
    done = applied_prs + [b[0] for b in batches]
    done += [n for n in replaced if n not in done]  # a re-review settles the pull request it replaces
    applied_path.write_text(json.dumps(done, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
