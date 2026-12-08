"""Evidence extraction: fill the fields named in the settings file for trial and paper records.

The field list (the field registry) lives in the settings file under `fields:`, or in its own file named by
`fields_file:` (edited in the browser editor at /admin/). It changes without code:
each field has a key, a label, an instruction for the extractor, a type (text, number, choice, list), optional
choice options, the record kinds it applies to, and a status:
  draft   tried on a small test set and reported for review; nothing is proposed for the records
  active  filled on every run and proposed in the review pull request like any other change
  off     ignored

For each target record, up to --cap per run, this command:
  1. fetches the source text (trial: the registry entry; paper: the Europe PMC abstract);
  2. asks the extractor (any OpenAI-compatible chat endpoint; EXTRACTOR_* or else DRAFTER_* environment variables)
     for every field that is still empty on the record;
  3. runs the gate: known keys only, type and choice checks, and every quote word for word in the source text;
  4. writes passing values of active fields as proposals of type "evidence" (a person ticks them; the apply step
     writes them), and all results, draft fields included, to the run report.

Nothing is written to the records here. Usage:
  python3 -m kgkit.extract --config kit.yaml --records records/x.json --reports reports [--cap 10]
      [--trial NCT01234567 ...] [--test]
--test treats every draft and active field as a test: report only, no proposals.
Exit codes: 0 done; 2 bad input or no extractor configured.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Callable

from . import doi_check
from .common import FetchError, Http, KitError, load_config, load_records, normalise, write_report
from .draft import parse, test_entry, trial_source

PROMPT_FILE = Path(__file__).resolve().parents[1] / "prompts" / "extract_v1.md"
PROMPT_VERSION = "extract_v1"
TYPES = {"text", "number", "choice", "list"}
STATUSES = {"draft", "active", "off"}
NOT_REPORTED = "not reported"
MAX_QUOTE_WORDS = 25
DEFAULT_CAP = 10

Extractor = Callable[[list[dict]], str]


# --- field registry -----------------------------------------------------------------------------------------

def registry(cfg: dict) -> list[dict]:
    """The fields named in the settings file, checked. Raises KitError on a malformed entry."""
    out, seen = [], set()
    for i, f in enumerate(cfg.get("fields") or [], 1):
        if not isinstance(f, dict):
            raise KitError(f"fields entry {i} is not a mapping")
        key = str(f.get("key") or "")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise KitError(f"fields entry {i}: key '{key}' must be lower case letters, digits and underscores")
        if key in seen:
            raise KitError(f"fields: key '{key}' appears twice")
        seen.add(key)
        typ = f.get("type", "text")
        if typ not in TYPES:
            raise KitError(f"fields '{key}': type must be one of {', '.join(sorted(TYPES))}")
        status = f.get("status", "draft")
        if status not in STATUSES:
            raise KitError(f"fields '{key}': status must be one of {', '.join(sorted(STATUSES))}")
        if typ == "choice" and not f.get("options"):
            raise KitError(f"fields '{key}': a choice field needs options")
        if not f.get("instruction"):
            raise KitError(f"fields '{key}': instruction is missing")
        out.append({"key": key, "label": f.get("label") or key.replace("_", " "), "instruction": str(f["instruction"]),
                    "type": typ, "options": [str(o) for o in f.get("options") or []],
                    "applies_to": list(f.get("applies_to") or ["trial", "paper"]), "status": status})
    return out


def fields_for(record: dict, fields: list[dict], include_draft: bool) -> list[dict]:
    have = record.get("evidence") or {}
    wanted = {"active", "draft"} if include_draft else {"active"}
    return [f for f in fields if f["status"] in wanted and record.get("kind") in f["applies_to"] and f["key"] not in have]


# --- source text --------------------------------------------------------------------------------------------

def paper_ids(r: dict) -> list[tuple[str, str]]:
    ids = []
    for x in r.get("xrefs") or []:
        k = doi_check.norm_id(str(x))
        if k:
            ids.append(k)
    for s in r.get("sources") or []:
        for field in ("doi", "pmid"):
            if s.get(field):
                k = doi_check.norm_id(f"{field}:{s[field]}")
                if k:
                    ids.append(k)
    return ids


def paper_source(r: dict, http: Http) -> tuple[str, str] | None:
    for kind, value in paper_ids(r):
        meta = doi_check.resolve(http, kind, value)
        if meta.get("status") == "unreachable":
            raise FetchError(meta.get("error") or "Europe PMC unreachable")
        if meta.get("status") == "indexed" and meta.get("abstract"):
            text = re.sub(r"<[^>]+>", " ", f"{meta.get('title', '')}.\n{meta['abstract']}")
            url = f"https://doi.org/{value}" if kind == "doi" else f"https://pubmed.ncbi.nlm.nih.gov/{value}/"
            return re.sub(r"[ \t]+", " ", text).strip(), url
    return None


def source_text(r: dict, http: Http) -> tuple[str, str] | None:
    if r.get("kind") == "trial":
        return trial_source(r, http)
    if r.get("kind") == "paper":
        return paper_source(r, http)
    return None


# --- extractor ----------------------------------------------------------------------------------------------

def openai_compatible() -> Extractor | None:
    base = os.environ.get("EXTRACTOR_BASE_URL") or os.environ.get("DRAFTER_BASE_URL")
    model = os.environ.get("EXTRACTOR_MODEL") or os.environ.get("DRAFTER_MODEL")
    if not (base and model):
        return None
    key = os.environ.get("EXTRACTOR_API_KEY") or os.environ.get("DRAFTER_API_KEY")

    def call(messages: list[dict]) -> str:
        body = json.dumps({"model": model, "messages": messages, "temperature": 0,
                           "response_format": {"type": "json_object"}}).encode()
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
        req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.loads(resp.read().decode())["choices"][0]["message"]["content"]
    call.model = model  # type: ignore[attr-defined]
    return call


def describe(f: dict) -> str:
    line = f"- {f['key']} ({f['type']}): {f['instruction']}"
    if f["type"] == "choice":
        line += " Options: " + "; ".join(f["options"]) + "."
    return line


def prompt(record: dict, fields: list[dict], text: str) -> str:
    return (PROMPT_FILE.read_text(encoding="utf-8")
            .replace("{name}", str(record.get("name"))).replace("{kind}", str(record.get("kind")))
            .replace("{fields}", "\n".join(describe(f) for f in fields)).replace("{source}", text))


# --- gate ---------------------------------------------------------------------------------------------------

def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", normalise(s or "")).strip()


def check_value(f: dict, entry, text: str) -> tuple[dict | None, str | None]:
    """Return (clean entry, None) or (None, reason)."""
    if not isinstance(entry, dict):
        return None, f"{f['key']}: answer is not an object with value and quote"
    value, quote = entry.get("value"), str(entry.get("quote") or "").strip()
    if isinstance(value, str) and value.strip().lower() == NOT_REPORTED:
        return {"value": NOT_REPORTED, "quote": ""}, None
    if value in (None, "", []):
        return None, f"{f['key']}: empty value (use \"not reported\")"
    if f["type"] == "number":
        if not re.fullmatch(r"\d+", str(value).replace(",", "").strip()):
            return None, f"{f['key']}: not a whole number"
        value = int(str(value).replace(",", "").strip())
    elif f["type"] == "choice":
        match = [o for o in f["options"] if o.lower() == str(value).strip().lower()]
        if not match:
            return None, f"{f['key']}: '{value}' is not one of the options"
        value = match[0]
    elif f["type"] == "list":
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            return None, f"{f['key']}: not a list of short texts"
        value = [v.strip() for v in value]
    else:
        value = str(value).strip()
    if not quote:
        return None, f"{f['key']}: a quote is required"
    if len(quote.split()) > MAX_QUOTE_WORDS:
        return None, f"{f['key']}: quote longer than {MAX_QUOTE_WORDS} words"
    if _flat(quote) not in _flat(text):
        return None, f"{f['key']}: quote not found word for word in the source"
    return {"value": value, "quote": quote}, None


def gate(answer: dict, fields: list[dict], text: str) -> tuple[dict, dict]:
    """Split an answer into passing values and failure reasons per key. Unknown keys are ignored."""
    got = (answer or {}).get("fields") or {}
    ok, failed = {}, {}
    for f in fields:
        if f["key"] not in got:
            failed[f["key"]] = "no answer"
            continue
        clean, reason = check_value(f, got[f["key"]], text)
        if clean is None:
            failed[f["key"]] = reason
        else:
            ok[f["key"]] = clean
    return ok, failed


# --- run ----------------------------------------------------------------------------------------------------

def today_iso() -> str:
    return dt.date.today().isoformat()


def to_proposal(record: dict, values: dict, url: str, model: str, h: str, labels: dict) -> dict:
    shown = "; ".join(f"{labels.get(k, k)}: {v['value']}" + (f" (\"{v['quote']}\")" if v["quote"] else "")
                      for k, v in values.items())
    day = today_iso()
    return {
        "type": "evidence", "record": record["id"],
        "claim": f"Add evidence fields to {record['id']}: {record.get('name')}",
        "why": "The extraction step read the source and every value passed the quote check",
        "evidence": shown, "source": url,
        "wrong_if": "a value says more than its quote, or the quote is from background rather than this study",
        "confidence": "medium",
        "apply": {"record": record["id"],
                  "fields": {k: {**v, "source": url, "checked": day} for k, v in values.items()},
                  "provenance": {"extracted_by": model, "prompt": PROMPT_VERSION, "extracted_on": day, "source_hash": h}},
        "origin": "extraction_step", "tier": "B", "auto_apply": False,
    }


def run(records: list[dict], cfg: dict, http: Http, extractor: Extractor, model: str, reports_dir, cap: int,
        test: bool = False) -> dict:
    fields = registry(cfg)
    labels = {f["key"]: f["label"] for f in fields}
    props, results = [], []
    targets = [r for r in records if fields_for(r, fields, include_draft=True)]
    for r in targets[:cap]:
        wanted = fields_for(r, fields, include_draft=True)
        try:
            src = source_text(r, http)
        except FetchError as exc:
            results.append({"record": r["id"], "error": f"source unreachable: {exc}"})
            continue
        if not src:
            results.append({"record": r["id"], "error": "no usable source text"})
            continue
        text, url = src
        h = hashlib.sha256(text.encode()).hexdigest()
        messages = [{"role": "user", "content": prompt(r, wanted, text)}]
        try:
            ok, failed = gate(parse(extractor(messages)), wanted, text)
        except (ValueError, json.JSONDecodeError) as exc:
            results.append({"record": r["id"], "url": url, "error": f"answer could not be read: {exc}"})
            continue
        except Exception as exc:  # noqa: BLE001 - an extractor outage must not stop the run
            results.append({"record": r["id"], "url": url, "error": f"extractor error: {exc}"})
            continue
        results.append({"record": r["id"], "url": url, "passed": ok, "failed": failed})
        active = {k: v for k, v in ok.items() if not test and next(f for f in fields if f["key"] == k)["status"] == "active"}
        if active:
            props.append(to_proposal(r, active, url, model, h, labels))
    reports = Path(reports_dir)
    reports.mkdir(parents=True, exist_ok=True)
    summary = {"model": model, "prompt": PROMPT_VERSION, "test": test, "cap": cap, "targets": len(targets),
               "records_read": len(results), "proposals": len(props), "results": results}
    write_report(reports, "extract_run", summary)
    if props:
        from . import proposals as proposals_mod
        write_report(reports, "proposals", {"check": "proposals", "mode": "evidence", "count": len(props),
                                            "auto_apply": 0, "already_reviewed_skipped": 0, "proposals": props})
        (reports / "proposals.md").write_text(proposals_mod.to_markdown(props), encoding="utf-8")
    (reports / "extract_run.md").write_text(to_markdown(summary, fields), encoding="utf-8")
    return summary


def to_markdown(s: dict, fields: list[dict]) -> str:
    labels = {f["key"]: f["label"] for f in fields}
    passed = sum(len(r.get("passed") or {}) for r in s["results"])
    failed = sum(len(r.get("failed") or {}) for r in s["results"])
    reported = sum(1 for r in s["results"] for v in (r.get("passed") or {}).values() if v["value"] != NOT_REPORTED)
    lines = [f"# Evidence extraction {'test ' if s['test'] else ''}run {today_iso()}", "",
             f"Records read: {s['records_read']} of {s['targets']} waiting (cap {s['cap']}). Prompt {s['prompt']}.",
             f"Values that passed the quote check: {passed} ({reported} with a stated value, "
             f"{passed - reported} not reported). Values that failed: {failed}.",
             f"Proposals for review: {s['proposals']}.", ""]
    for r in s["results"]:
        lines.append(f"## {r['record']}")
        if r.get("url"):
            lines.append(f"Source: {r['url']}")
        if r.get("error"):
            lines += [f"Not read: {r['error']}", ""]
            continue
        for k, v in (r.get("passed") or {}).items():
            val = ", ".join(v["value"]) if isinstance(v["value"], list) else v["value"]
            lines.append(f"- {labels.get(k, k)}: {val}" + (f" — \"{v['quote']}\"" if v["quote"] else ""))
        for k, why in (r.get("failed") or {}).items():
            lines.append(f"- {labels.get(k, k)}: failed ({why})")
        lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, extractor: Extractor | None = None, http: Http | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kgkit.extract", description="Fill evidence fields for trial and paper records")
    ap.add_argument("--config", required=True)
    ap.add_argument("--records", required=True)
    ap.add_argument("--reports", default="reports")
    ap.add_argument("--cap", type=int, default=DEFAULT_CAP)
    ap.add_argument("--cache", default=".cache/http")
    ap.add_argument("--trial", action="append", default=[], metavar="NCT",
                    help="also read this registry trial (testing; nothing is saved to the records)")
    ap.add_argument("--test", action="store_true", help="report only: no proposals, even for active fields")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
        records = load_records(args.records)
        registry(cfg)
    except KitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for nct in args.trial:
        if not re.fullmatch(r"NCT\d{8}", nct.upper()):
            print(f"error: {nct} is not a registry number like NCT01234567", file=sys.stderr)
            return 2
        records.append(test_entry(nct.upper(), cfg))
    extractor = extractor or openai_compatible()
    if extractor is None:
        print("error: no extractor configured; set EXTRACTOR_BASE_URL and EXTRACTOR_MODEL (or the DRAFTER_ ones)",
              file=sys.stderr)
        return 2
    model = getattr(extractor, "model", "stand-in")
    run(records, cfg, http or Http(cache_dir=args.cache), extractor, model, args.reports, args.cap, args.test)
    print((Path(args.reports) / "extract_run.md").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
