"""Tests for the shared-code check (kgkit/codes.py). Offline."""
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kgkit import codes  # noqa: E402

CFG = yaml.safe_load((ROOT / "kit.tinnitus.yaml").read_text())
REAL = json.loads((ROOT / "records" / "tinnitus.records.json").read_text())["records"]
CONF = CFG["codes"]


def rec(id_, kind="condition", **kw):
    return {"id": id_, "kind": kind, "name": kw.pop("name", id_.split(":")[1]), **kw}


def errors(result):
    return [i for i in result["issues"] if i["level"] == "error"]


def test_real_records_pass():
    result = codes.check(REAL, CONF)
    assert errors(result) == [], result["issues"]
    assert result["blocking"] is False


def test_tinnitus_has_mondo_code():
    tinnitus = next(r for r in REAL if r["id"] == "tin:tinnitus")
    assert "MONDO:0700322" in tinnitus["xrefs"]


def test_missing_code_is_an_error():
    result = codes.check([rec("t:a", xrefs=[])], CONF)
    assert errors(result) and result["blocking"]


def test_close_match_only_is_a_warning():
    r = rec("t:a", xrefs=[], closeMatches=[{"id": "MONDO:0005365", "note": "broader"}])
    result = codes.check([r], CONF)
    assert errors(result) == []
    assert result["counts"]["warnings"] >= 1


def test_bad_format_is_an_error():
    result = codes.check([rec("t:a", xrefs=["MONDO:123"])], CONF)
    assert any("format" in i["issue"] for i in errors(result))


def test_same_exact_code_on_two_records():
    result = codes.check([rec("t:a", xrefs=["HP:0000360"]), rec("t:b", xrefs=["HP:0000360"])], CONF)
    assert any("also the exact code" in i["issue"] for i in errors(result))


def test_exact_and_close_at_once():
    r = rec("t:a", xrefs=["HP:0000360"], closeMatches=[{"id": "HP:0000360"}])
    assert any("both exact and close" in i["issue"] for i in errors(codes.check([r], CONF)))


def test_sections_must_share_a_code():
    mine = [rec("t:a", name="Tinnitus", xrefs=["HP:0000360"])]
    other = {"other.json": [rec("o:a", name="Tinnitus", xrefs=["MONDO:0700322"])]}
    assert any("no shared code" in i["issue"] for i in errors(codes.check(mine, CONF, other)))
    other_ok = {"other.json": [rec("o:a", name="Tinnitus", xrefs=["MONDO:0700322", "HP:0000360"])]}
    assert errors(codes.check(mine, CONF, other_ok)) == []


def test_topic_without_codes_section_is_not_checked(tmp_path):
    result = codes.run([rec("t:a", xrefs=[])], {}, tmp_path)
    assert result["blocking"] is False and result["configured"] is False


def test_non_medical_vocabulary(tmp_path):
    conf = {"required": {"method": ["WIKIDATA"]}}
    ok = codes.check([rec("c:dac", kind="method", xrefs=["WIKIDATA:Q1"])], conf)
    bad = codes.check([rec("c:dac", kind="method", xrefs=["WIKIDATA:1"])], conf)
    assert errors(ok) == [] and errors(bad)
