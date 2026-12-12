"""Tests for the hub: one site with one section per topic (kgkit/hub.py, site/build_site.py hub mode)."""
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "site"))
import build_site  # noqa: E402
from kgkit import hub  # noqa: E402
from kgkit.common import KitError  # noqa: E402


def write_hub(tmp_path, sections, legacy="tinnitus"):
    p = tmp_path / "hub.yaml"
    p.write_text(yaml.safe_dump({"title": "Test hub", "tagline": "Two sections", "base_url": "https://example.org",
                                 "legacy_root": legacy, "sections": sections}))
    return p


TWO = [{"id": "tinnitus", "config": str(ROOT / "kit.tinnitus.yaml"), "records": str(ROOT / "records/tinnitus.records.json")},
       {"id": "visceral-fat", "config": str(ROOT / "topics/visceral-fat/kit.yaml"),
        "records": str(ROOT / "topics/visceral-fat/records.json")}]


def test_repository_hub_file_is_valid():
    data = hub.load()
    assert [s["id"] for s in data["sections"]][:2] == ["tinnitus", "visceral-fat"]
    assert hub.default_paths() == ("kit.tinnitus.yaml", "records/tinnitus.records.json")


@pytest.mark.parametrize("sections, msg", [
    ([{"id": "Bad Id", "config": "a", "records": "b"}], "lower-case"),
    ([{"id": "a", "config": "x", "records": "y"}, {"id": "a", "config": "x", "records": "y"}], "twice"),
    ([{"id": "assets", "config": "x", "records": "y"}], "reserved"),
    ([{"id": "a", "records": "y"}], "config"),
    ([], "no sections"),
])
def test_hub_rejects_bad_files(tmp_path, sections, msg):
    with pytest.raises(KitError, match=msg):
        hub.load(write_hub(tmp_path, sections, legacy=None))


def test_single_enabled_section_keeps_the_single_site():
    data = hub.load()
    assert len(hub.enabled(data)) == 1  # visceral fat is switched on by the launcher, not yet


def build(tmp_path):
    out = tmp_path / "public"
    code = build_site.main(["--hub", str(write_hub(tmp_path, TWO)), "--out", str(out), "--exports", str(tmp_path / "none")])
    assert code == 0
    return out


def test_hub_builds_sections_and_front_page(tmp_path):
    out = build(tmp_path)
    assert (out / "tinnitus" / "index.html").exists() and (out / "visceral-fat" / "index.html").exists()
    front = (out / "index.html").read_text()
    assert 'href="/tinnitus/"' in front and 'href="/visceral-fat/"' in front
    sections = json.loads((out / "hub" / "sections.json").read_text())["sections"]
    assert [s["id"] for s in sections] == ["tinnitus", "visceral-fat"]
    assert not (out / "tinnitus" / "assets").exists() and (out / "assets" / "style.css").exists()
    assert "Disallow: /" in (out / "robots.txt").read_text()  # test sites stay hidden
    assert "/tinnitus/api/*" in (out / "_headers").read_text()


def test_every_internal_link_resolves(tmp_path):
    out = build(tmp_path)
    missing = []
    for f in out.rglob("*.html"):
        for href in re.findall(r'(?:href|src)="(/[^"#?]*)', f.read_text()):
            if href.startswith("//"):
                continue
            target = out / href.lstrip("/")
            if not (target.exists() or (target / "index.html").exists()):
                missing.append(f"{f.relative_to(out)} -> {href}")
    assert not missing, missing[:10]


def test_old_addresses_redirect_into_the_legacy_section(tmp_path):
    out = build(tmp_path)
    rules = (out / "_redirects").read_text().splitlines()
    assert "/treatments/* /tinnitus/treatments/:splat 301" in rules
    assert "/feed.xml /tinnitus/feed.xml 301" in rules
    first_dynamic = next(i for i, r in enumerate(rules) if "*" in r)
    assert all("*" in r for r in rules[first_dynamic:])  # static rules first
    assert sum("*" in r for r in rules) <= 100


def test_section_data_points_into_its_section(tmp_path):
    out = build(tmp_path)
    index = json.loads((out / "tinnitus" / "api/v1/index.json").read_text())["records"]
    assert all(r["url"].startswith("/tinnitus/") for r in index)
    assert "](/tinnitus/" in (out / "tinnitus" / "llms.txt").read_text()
    page = next((out / "tinnitus" / "conditions").glob("*/index.html")).read_text()
    assert 'rel="canonical" href="https://example.org/tinnitus/' in page


def test_section_pages_link_back_to_the_hub(tmp_path):
    out = build(tmp_path)
    page = (out / "visceral-fat" / "index.html").read_text()
    assert '<a href="/">Test hub: all sections</a>' in page


def test_hub_home_searches_all_topics_and_every_page_has_the_topics_menu(tmp_path):
    out = build(tmp_path)
    idx = json.loads((out / "hub" / "index.json").read_text())["records"]
    assert idx and all(r["url"].startswith(("/tinnitus/", "/visceral-fat/")) for r in idx)
    assert idx[0]["kind_label"].startswith(("Tinnitus", "Visceral"))
    front = (out / "index.html").read_text()
    assert 'data-index="/hub/index.json"' in front and "Explore a topic" in front and "Recently checked across topics" in front
    assert front.count('class="topics-menu"') == 1
    section = (out / "tinnitus" / "index.html").read_text()
    assert section.count('class="topics-menu"') == 1 and 'href="/visceral-fat/"' in section
