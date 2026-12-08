"""Repeats are marked skip with a note naming what they repeat (kgkit/duplicates.py)."""
import json
import re
from pathlib import Path

from kgkit import duplicates, proposals

ROOT = Path(__file__).resolve().parent.parent


def device(num, name, company, date="2020-01-01"):
    return {"type": "new_record", "claim": f"Add device {num}: {name} ({company})", "origin": "openfda_device",
            "confidence": "medium", "why": "", "evidence": "", "source": "", "wrong_if": "",
            "apply": {"new_record": {"kind": "device", "name": name, "key": num,
                                     "facts": {"fda_submission_number": {"value": num},
                                               "fda_decision_date": {"value": date}}}}}


def trial(nct, name="A trial"):
    return {"type": "new_record", "claim": f"Add trial {nct}: {name}", "origin": "clinicaltrials_gov_v2",
            "confidence": "medium", "why": "", "evidence": "", "source": "", "wrong_if": "",
            "apply": {"new_record": {"kind": "trial", "name": name, "key": nct, "xrefs": [f"CLINICALTRIALS:{nct}"]}}}


def paper(doi, title="A paper"):
    return {"type": "review_paper", "claim": f"Review new paper for relevant claims: {title}", "origin": "europe_pmc",
            "confidence": "medium", "why": "", "evidence": "", "source": "", "wrong_if": "", "apply": {"cite": f"doi:{doi}"}}


def screened(*props):
    for p in props:
        p["screen"] = {"score": 0.85, "recommendation": "tick", "pre_ticked": True, "reason": "x"}
    return list(props)


def test_already_in_the_atlas_by_number_or_by_device_name():
    records = [{"id": "x:trial", "kind": "trial", "name": "Big trial", "xrefs": ["CLINICALTRIALS:NCT01"]},
               {"id": "x:dev", "kind": "device", "name": "Quiet Box", "facts": {"fda_submission_number": {"value": "K1"}}}]
    props = screened(trial("NCT01"), device("K2", "Quiet Box (2.0)", "Acme Inc."), device("K1", "Other", "Acme"),
                     trial("NCT99"))
    assert duplicates.mark(props, records) == 3
    notes = [p["screen"]["reason"] for p in props]
    assert notes[0] == "Repeat: already in the atlas as Big trial"
    assert notes[1] == "Repeat: same device as Quiet Box, already in the atlas"
    assert notes[2] == "Repeat: already in the atlas as Quiet Box"
    assert all(p["screen"]["recommendation"] == "skip" and not p["screen"]["pre_ticked"] for p in props[:3])
    assert props[3]["screen"]["recommendation"] == "tick"


def test_same_device_waiting_in_another_open_review_names_the_run_and_item():
    open_rv = [{"number": 49, "title": "Nightly proposals backfill", "proposals": [trial("NCT5"), device("K260413", "Levo Gen 2", "Levo Medical Corporation")]}]
    props = screened(device("K140845", "Levo Gen 2", "Levo Medical, Inc."))
    duplicates.mark(props, [], open_rv)
    assert props[0]["screen"]["reason"] == "Repeat: repeats item 2 in run #49 (K260413 Levo Gen 2), still waiting there"


def test_renamed_company_still_matches_and_a_different_company_does_not():
    known = [{"key": "new_record:device:k193303", "status": "approved", "decided": "2026-12-07",
              "proposal": device("K193303", "Tinnitus Sound Generator Module", "GN Hearing A/S")}]
    props = screened(device("K150171", "Tinnitus Sound Generator Module", "Gn Resound A/S"),
                     device("K999", "Tinnitus Sound Generator Module", "Other Company"))
    assert duplicates.mark(props, [], None, known) == 1
    assert props[0]["screen"]["reason"] == ("Repeat: same device as K193303 Tinnitus Sound Generator Module, "
                                            "approved on 7 Dec")
    assert props[1]["screen"]["recommendation"] == "tick"


def test_left_open_or_maybe_later_suggestions_are_not_repeats():
    known = [{"key": "k", "status": "waiting", "proposal": device("K1", "Quiet Box", "Acme")},
             {"key": "k2", "status": "later", "proposal": device("K2", "Calm Box", "Acme")}]
    props = screened(device("K3", "Quiet Box", "Acme"), device("K4", "Calm Box", "Acme"))
    assert duplicates.mark(props, [], None, known) == 0


def test_same_paper_twice_in_one_run_and_requested_items_are_never_marked():
    a, b, c = paper("10.1/ABC"), paper("10.1/abc"), paper("10.1/abc")
    c["requested"] = True
    props = screened(a, b, c)
    assert duplicates.mark(props, []) == 1
    assert props[1]["screen"]["reason"].startswith("Repeat: same as doi:10.1/ABC")
    assert props[2]["screen"]["recommendation"] == "tick"


def test_nightly_leaves_out_exact_copies_waiting_in_an_open_review_and_marks_near_copies(tmp_path):
    cfg = {"site": {"subject": "tinnitus"}, "proposals": {}}
    (tmp_path / "feeds.json").write_text(json.dumps({"check": "feeds"}))
    props_in = [trial("NCT7"), device("K10", "Hush", "Acme"), trial("NCT8")]
    import kgkit.proposals as P
    orig = P.from_feeds
    P.from_feeds = lambda rep, subject: [dict(p) for p in props_in]
    try:
        rv = [{"number": 30, "title": "Nightly proposals", "proposals": [trial("NCT7"), device("K11", "Hush", "Acme")]}]
        rep = P.run([], cfg, tmp_path, set(), [], [], today="2026-12-08", open_reviews=rv)
    finally:
        P.from_feeds = orig
    claims = {p["claim"]: p["screen"] for p in rep["proposals"]}
    assert "Add trial NCT7: A trial" not in claims and rep["waiting_in_open_review"] == 1
    assert claims["Add device K10: Hush (Acme)"]["recommendation"] == "skip"
    assert "item 2 in run #30" in claims["Add device K10: Hush (Acme)"]["reason"]
    assert rep["repeats"] == 1
    md = (tmp_path / "proposals.md").read_text()
    assert "Repeat: repeats item 2 in run #30" in md


def test_open_reviews_reads_only_this_sections_reviews():
    calls = []

    def runner(args):
        calls.append(args)
        if args[:3] == ["gh", "pr", "list"]:
            return json.dumps([{"number": 30, "headRefName": "proposals/a", "title": "Nightly proposals 2026-11-24 (45)"},
                               {"number": 31, "headRefName": "proposals/vf/a", "title": "Nightly proposals [visceral-fat] 2026-12-01 (3)"}])
        if args[:2] == ["git", "show"]:
            return json.dumps({"proposals": [trial("NCT1")]})
        return ""
    got = duplicates.open_reviews(runner)
    assert [r["number"] for r in got] == [30] and duplicates.waiting_keys(got) == {"new_record:trial:nct1"}


def test_nightly_keeps_the_checks_exit_code_before_the_archive_step():
    text = (ROOT / "run_nightly.sh").read_text()
    lines = [l for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    i = next(n for n, l in enumerate(lines) if l.startswith("python3 -m kgkit --config"))
    assert lines[i + 1].startswith("CHECKS=$?")


def test_repeat_inputs_never_go_into_the_review_branch():
    text = (ROOT / "run_nightly.sh").read_text()
    rm = text.index('rm -f "$REPORTS/open_reviews.json" "$REPORTS/known_suggestions.json"')
    assert rm < text.index('git add -f "$REPORTS"/*.json')
