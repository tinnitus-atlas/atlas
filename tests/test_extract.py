"""Tests for the field registry and the evidence extraction step (kgkit/extract.py). Offline, stand-in extractor."""
import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kgkit import apply, extract  # noqa: E402
from kgkit.common import FetchError, KitError, load_config  # noqa: E402

CFG = load_config(ROOT / "kit.tinnitus.yaml")  # reads the field registry from fields_file too
SOURCE = ("A randomised trial of sound therapy in 120 adults with chronic tinnitus.\n"
          "Participants were compared with a waiting list group.\n"
          "Tinnitus loudness fell more in the sound therapy group at 12 weeks.\n"
          "Two participants reported headache.")


class NoHttp:
    def get_json(self, url):
        raise FetchError("offline")


def trial():
    return {"id": "t:trial-1", "kind": "trial", "name": "Sound therapy trial", "tldr": "x", "asOf": "2026-11-01",
            "xrefs": ["CLINICALTRIALS:NCT00000001"], "sources": [{"url": "https://example.org", "label": "x"}]}


def cfg_with(status="draft"):
    c = copy.deepcopy(CFG)
    for f in c["fields"]:
        f["status"] = status
    return c


def answer(**over):
    base = {"study_design": {"value": "randomised trial", "quote": "A randomised trial of sound therapy"},
            "sample_size": {"value": "120", "quote": "in 120 adults with chronic tinnitus"},
            "comparison": {"value": "waiting list", "quote": "compared with a waiting list group"},
            "adverse_events": {"value": ["headache in two participants"], "quote": "Two participants reported headache."}}
    base.update(over)
    return json.dumps({"fields": base})


@pytest.fixture
def patched(monkeypatch):
    monkeypatch.setattr(extract, "source_text", lambda r, http: (SOURCE, "https://clinicaltrials.gov/study/NCT00000001"))


def test_registry_reads_the_preset():
    keys = [f["key"] for f in extract.registry(CFG)]
    assert "outcomes" in keys and "adverse_events" in keys and len(keys) == len(set(keys))


@pytest.mark.parametrize("bad, msg", [
    ({"key": "Bad Key", "instruction": "x"}, "lower case"),
    ({"key": "a", "instruction": "x", "type": "colour"}, "type"),
    ({"key": "a", "instruction": "x", "type": "choice"}, "options"),
    ({"key": "a", "instruction": "x", "status": "live"}, "status"),
    ({"key": "a"}, "instruction"),
])
def test_registry_rejects_bad_entries(bad, msg):
    with pytest.raises(KitError, match=msg):
        extract.registry({"fields": [bad]})


def test_registry_rejects_duplicates():
    with pytest.raises(KitError, match="twice"):
        extract.registry({"fields": [{"key": "a", "instruction": "x"}, {"key": "a", "instruction": "y"}]})


def test_empty_registry_is_fine_for_other_topics():
    assert extract.registry({}) == []


def test_gate_accepts_quoted_values_and_rejects_others():
    fields = extract.registry(CFG)
    ok, failed = extract.gate(json.loads(answer(
        population={"value": "children", "quote": "children aged five"},
        did_not_work={"value": "not reported", "quote": ""})), fields, SOURCE)
    assert ok["sample_size"]["value"] == 120
    assert ok["study_design"]["value"] == "randomised trial"
    assert ok["did_not_work"]["value"] == "not reported"
    assert "population" in failed and "word for word" in failed["population"]
    assert failed["outcomes"] == "no answer"


def test_gate_type_checks():
    fields = extract.registry(CFG)
    _, failed = extract.gate(json.loads(answer(
        study_design={"value": "a guess", "quote": "A randomised trial"},
        sample_size={"value": "about a hundred", "quote": "120 adults"})), fields, SOURCE)
    assert "options" in failed["study_design"] and "whole number" in failed["sample_size"]


def test_test_mode_reports_without_proposals(tmp_path, patched):
    s = extract.run([trial()], cfg_with("active"), NoHttp(), lambda m: answer(), "stand-in", tmp_path, 10, test=True)
    assert s["proposals"] == 0 and s["records_read"] == 1
    assert (tmp_path / "extract_run.md").exists() and not (tmp_path / "proposals.json").exists()


def test_draft_fields_never_become_proposals(tmp_path, patched):
    s = extract.run([trial()], cfg_with("draft"), NoHttp(), lambda m: answer(), "stand-in", tmp_path, 10)
    assert s["proposals"] == 0 and s["results"][0]["passed"]


def test_active_fields_become_an_evidence_proposal_that_applies(tmp_path, patched):
    rec = trial()
    s = extract.run([rec], cfg_with("active"), NoHttp(), lambda m: answer(), "stand-in", tmp_path, 10)
    assert s["proposals"] == 1
    prop = json.loads((tmp_path / "proposals.json").read_text())["proposals"][0]
    assert prop["type"] == "evidence" and prop["auto_apply"] is False
    records = [rec]
    res = apply.apply_selected(records, [prop], {1: prop["claim"]}, CFG, [], "2026-11-29")
    assert res["applied"] and records[0]["evidence"]["sample_size"]["value"] == 120
    assert records[0]["evidence"]["sample_size"]["source"].startswith("https://clinicaltrials.gov/")


def test_filled_fields_are_not_asked_again(tmp_path, patched):
    rec = trial()
    rec["evidence"] = {f["key"]: {"value": "not reported", "quote": ""} for f in extract.registry(CFG)}
    s = extract.run([rec], cfg_with("active"), NoHttp(), lambda m: answer(), "stand-in", tmp_path, 10)
    assert s["targets"] == 0


def test_extractor_outage_does_not_stop_the_run(tmp_path, patched):
    def broken(m):
        raise OSError("connection refused")
    s = extract.run([trial(), dict(trial(), id="t:trial-2")], cfg_with("active"), NoHttp(), broken, "x", tmp_path, 10)
    assert s["records_read"] == 2 and all("extractor error" in r["error"] for r in s["results"])


def test_apply_refuses_to_overwrite_a_different_value():
    rec = trial()
    rec["evidence"] = {"sample_size": {"value": 99, "quote": "99"}}
    prop = {"type": "evidence", "claim": "c", "apply": {"record": rec["id"], "fields": {"sample_size": {"value": 120, "quote": "120"}}}}
    res = apply.apply_selected([rec], [prop], {1: "c"}, CFG, [], "2026-11-29")
    assert res["conflicts"] and rec["evidence"]["sample_size"]["value"] == 99


def test_cli_needs_an_extractor(tmp_path, monkeypatch):
    for v in ("EXTRACTOR_BASE_URL", "EXTRACTOR_MODEL", "DRAFTER_BASE_URL", "DRAFTER_MODEL"):
        monkeypatch.delenv(v, raising=False)
    code = extract.main(["--config", str(ROOT / "kit.tinnitus.yaml"), "--records",
                         str(ROOT / "records" / "tinnitus.records.json"), "--reports", str(tmp_path)])
    assert code == 2


def test_settings_carry_a_test_set_of_ten():
    ex = CFG["extraction"]
    assert len(ex["test_trials"]) + 2 >= ex["test_cap"] == 10


def test_record_page_shows_evidence(tmp_path):
    sys.path.insert(0, str(ROOT / "site"))
    import build_site  # noqa: E402
    records = json.loads((ROOT / "records" / "tinnitus.records.json").read_text())["records"]
    rec = next(r for r in records if r["kind"] == "trial")
    rec["evidence"] = {"sample_size": {"value": 120, "quote": "in 120 adults", "source": "https://example.org/s"}}
    site = build_site.Site(CFG, records, set(), "2026-11-29")
    html = site.record_page(rec)
    assert "What this study reports" in html and "Sample size" in html and "in 120 adults" in html
