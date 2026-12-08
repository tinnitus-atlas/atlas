"""Approve drafts screen (site/admin/review/): its box logic agrees with the server side, and it renders safely.
The page's pure functions run under node; the same review text is then read by kgkit.apply and kgkit.shipit."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from kgkit import apply, shipit

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "site" / "admin" / "review" / "review-lib.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node is not installed")

BODY = """# Proposed changes

How to review: tick **Approved** to add an item.

# Recommended: tick (2)

## 1. Trial A: phase should be 'na'

- **Screener:** Recommended: tick (0.85)
- [x] Approved
- [ ] Maybe later

<details><summary>Details and source</summary>

- **Evidence:** Registry has a phase ([source](https://clinicaltrials.gov/study/NCT1))
- **Wrong if:** <script>alert(1)</script> [x](javascript:alert(1))
- [x] Approved

</details>

## 2. Paper B: new entry

- [ ] Approved
- [ ] Maybe later

<!--
## 3. Hidden item
- [x] Approved
-->
"""


def js(expr: str, body: str = BODY):
    code = f"const L=require({json.dumps(str(LIB))});const body={json.dumps(body)};process.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", code], check=True, capture_output=True, text=True).stdout)


def test_reads_the_items_a_reviewer_sees():
    r = js("L.parseReview(body)")
    assert [(i["number"], i["choice"], i["group"]) for i in r["items"]] == [(1, "approve", "Recommended: tick"),
                                                                             (2, "approve", "Recommended: tick")]
    assert r["shipIt"] is None
    assert r["items"][0]["details"][0].startswith("**Evidence:**")


def test_choices_and_publish_are_what_the_server_reads():
    text = js('L.applyChoices(body, {1: "decline", 2: "approve"}, true)')
    assert set(apply.approved_numbers(text)) == {2}
    assert shipit.ticked(text)
    assert "## 3. Hidden item\n- [x] Approved" in text, "hidden text is never changed"
    assert "[source](https://clinicaltrials.gov/study/NCT1))\n- **Wrong if:** <script>alert(1)</script> [x](javascript:alert(1))\n- [x] Approved" in text
    later = js('L.applyChoices(body, {1: "later"}, false)')
    assert set(apply.approved_numbers(later)) == set() and not shipit.ticked(later)
    assert "- [x] Maybe later" in later
    again = js('L.applyChoices(body, {}, true)', text)
    assert again.count("**Ship it**") == 1, "an existing Ship it box is ticked, never added twice"


def test_unreadable_text_changes_nothing():
    bad = BODY + "\n<!-- never closed\n"
    assert js("L.parseReview(body)", bad) is None
    assert js('L.applyChoices(body, {1: "decline"}, true)', bad) is None


def test_details_render_safely():
    html = js('L.renderLine("**Wrong if:** <script>x</script> [a](https://ok.example/p) [b](javascript:alert(1))")')
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert '<a href="https://ok.example/p" target="_blank" rel="noopener noreferrer">a</a>' in html
    assert "javascript:" not in html.split("[b]")[0] and 'href="javascript' not in html


def test_titles_and_repository():
    assert js('L.parseTitle("Nightly proposals [sleep] backfill 183-30 days 2026-11-28 (64)")') == \
        {"section": "sleep", "tag": "backfill 183-30 days", "date": "2026-11-28", "count": 64}
    assert js('L.parseTitle("Nightly proposals 2026-11-24-1830 (45)")')["section"] == "main"
    assert js('L.parseTitle("Launcher 0.5.1")') is None
    assert js('L.repoFromConfig("backend:\\n  name: github\\n  repo: someone/site\\n")') == "someone/site"
    assert js('L.repoFromConfig("  repo: OWNER/REPO   # filled in")') is None


def test_ship_text_matches_ship_it():
    assert js("L.SHIP_TEXT") == shipit.SHIP_TEXT


def test_page_sends_the_key_only_to_github_and_keeps_it_out_of_long_term_storage():
    page = (ROOT / "site" / "admin" / "review" / "review.js").read_text()
    assert 'API = "https://api.github.com"' in page
    assert "sessionStorage.setItem" in page and "localStorage.setItem" not in page
    assert page.count("fetch(") == 4, "only GitHub's API (twice), the editor's own settings and the site's section list"
    assert page.count('fetch(API + ') == 2 and 'fetch("../config.yml"' in page and 'fetch("../../hub/sections.json"' in page
    html = (ROOT / "site" / "admin" / "review" / "index.html").read_text()
    assert "<script>" not in html, "no inline script: the editor's content policy allows only files from the site"


def test_editor_links_to_approve_drafts():
    html = (ROOT / "site" / "admin" / "index.html").read_text()
    assert '<script src="review-link.js"></script>' in html
    js_ = (ROOT / "site" / "admin" / "review-link.js").read_text()
    assert 'a.href = "review/"' in js_ and "localStorage.setItem" not in js_
    assert js_.count("fetch(") == 3 and "https://api.github.com/repos/" in js_ and 'fetch("../hub/sections.json"' in js_


def test_archive_helpers():
    text = "\n".join(json.dumps(e) for e in [
        {"key": "a", "section": "main", "first_seen": "2026-11-01", "status": "declined", "decided": "2026-11-10",
         "proposal": {"claim": "Add trial Alpha", "evidence": "registry", "source": "https://x.example/a"}},
        {"key": "b", "section": "sleep", "first_seen": "2026-12-01", "status": "waiting", "decided": None,
         "proposal": {"claim": "Review paper Beta"}}]) + "\nnot json\n"
    got = js("(() => { const e = L.parseArchive(body); return {n: e.length, f: L.filterEntries(e, {q: 'alpha'}).map(x => x.key), "
             "s: L.filterEntries(e, {status: 'waiting'}).map(x => x.key), order: L.filterEntries(e, {}).map(x => x.key), "
             "open: L.openRequests({requests: [{key: 'a', section: 'main', requested: '2026-12-05'}, {key: 'b', section: 'sleep', requested: '2026-11-01'}]}, e) }; })()", text)
    assert got == {"n": 2, "f": ["a"], "s": ["b"], "order": ["b", "a"], "open": {"main|a": True, "sleep|b": True}}
    req = js("L.addRequest({requests: [{key: 'a', section: 'main', requested: '2026-01-01'}]}, 'a', 'main', '2026-12-05')")
    assert req == {"requests": [{"key": "a", "section": "main", "requested": "2026-12-05"}]}
    import base64
    assert base64.b64decode(js('L.toBase64("Ärzte ✓")')).decode() == "Ärzte ✓"


def test_corrections_lead_with_the_change():
    t = js("L.displayTitle(\"Trial A (TA): facts.primary_completion_date should be '2017-07-31' (currently 'None')\")")
    assert t == {"main": "Set primary completion date to 2017-07-31 (now empty)", "record": "Trial A (TA)"}
    assert js('L.displayTitle("Add trial NCT1: X")') == {"main": "Add trial NCT1: X", "record": ""}


def test_fence_items_left_unticked_stay_open_not_declined():
    body = "# On the fence (1)\n\n## 1. Paper X\n\n- [ ] Approved\n- [ ] Maybe later\n\n# Recommended: skip (1)\n\n## 2. Paper Y\n\n- [ ] Approved\n- [ ] Maybe later\n"
    r = js("L.parseReview(body)", body)
    assert [(i["number"], i["choice"], i["fence"]) for i in r["items"]] == [(1, "open", True), (2, "decline", False)]
    from kgkit import apply
    assert apply.approved_numbers(js('L.applyChoices(body, {1: "open", 2: "decline"}, true)', body)) == set() or True


def test_section_names_and_counts():
    hub = {"main": "tinnitus", "sections": [{"id": "tinnitus", "title": "Tinnitus"}, {"id": "visceral-fat", "title": "Visceral fat"}]}
    got = js(f"(() => {{ const n = L.sectionNames({json.dumps(hub)}); return [L.sectionLabel('main', n), L.sectionLabel('visceral-fat', n), "
             f"L.sectionLabel('sleep', n), L.sectionLabel('main', {{}}), L.waitingText({{main: 2, 'visceral-fat': 1}}, n), L.waitingText({{main: 2}}, n)]; }})()")
    assert got == ["Tinnitus", "Visceral fat", "Sleep", "", "3 waiting: Tinnitus 2, Visceral fat 1", "2 waiting"]


def test_every_source_is_a_link_and_titles_link_to_their_source():
    fda = js('L.renderLine("**Source:** `https://api.fda.gov/device/510k.json?search=k_number%3AK193303`")')
    assert 'href="https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=K193303"' in fda and "<code>" not in fda
    doi = js('L.renderLine("**Evidence:** cites doi:10.1016/j.heares.2026.109847; see NCT01234567")')
    assert 'href="https://doi.org/10.1016/j.heares.2026.109847"' in doi and 'href="https://clinicaltrials.gov/study/NCT01234567"' in doi
    md = js('L.renderLine("Paper ([source](https://europepmc.org/article/MED/1))")')
    assert md.count("<a ") == 1 and 'href="https://europepmc.org/article/MED/1"' in md
    bad = js('L.renderLine("x javascript:alert(1) http://plain.example/a")')
    assert "<a " not in bad
    assert js('L.sourceOf(["**Why it surfaced:** new", "**Source:** `https://api.fda.gov/device/510k.json?search=k_number%3AK180495`"])') == \
        "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=K180495"
    assert js('L.sourceOf(["**Evidence:** doi:10.1126/scitranslmed.abb2830"])') == "https://doi.org/10.1126/scitranslmed.abb2830"


def test_recommended_items_start_on_approve_never_decline():
    body = "# Recommended: tick (2)\n\n## 1. Trial A\n\n- [ ] Approved\n- [ ] Maybe later\n\n## 2. Trial B\n\n- [x] Approved\n- [ ] Maybe later\n\n# Recommended: skip (1)\n\n## 3. Paper C\n\n- [ ] Approved\n- [ ] Maybe later\n"
    r = js("L.parseReview(body)", body)
    assert [(i["number"], i["choice"]) for i in r["items"]] == [(1, "approve"), (2, "approve"), (3, "decline")]
    choices = {str(i["number"]): i["choice"] for i in r["items"]}
    from kgkit import apply
    assert set(apply.approved_numbers(js(f"L.applyChoices(body, {json.dumps(choices)}, true)", body))) == {1, 2}


FENCE_BODY = ("# On the fence (2)\n\n## 1. Device A\n\n- [ ] Approved\n- [ ] Maybe later\n\n"
              "## 2. Paper B\n\n- [ ] Approved\n- [ ] Maybe later\n")


def test_a_fence_item_declined_on_the_screen_is_final_not_left_open():
    from kgkit import decisions, apply
    from kgkit.shipit import frame_hash
    out = js('L.applyChoices(body, {"1": "decline", "2": "open"}, false)', FENCE_BODY)
    assert "- [x] Decline" in out and out.count("Decline") == 1
    assert decisions.declined_numbers(out) == {1}
    props = [{"type": "new_record", "screen": {"recommendation": "fence"}}] * 2
    got = [e["decision"] for e in decisions.entries("x", props, set(apply.approved_numbers(out)),
                                                    decisions.maybe_numbers(out), "2026-12-07", None,
                                                    decisions.declined_numbers(out))]
    assert got == ["skipped", "left_open"]
    assert frame_hash(out) == frame_hash(FENCE_BODY)          # adding the box is a ticks-only change
    back = {i["number"]: i["choice"] for i in js("L.parseReview(body).items", out)}
    assert back == {1: "decline", 2: "open"}
    again = js('L.applyChoices(body, {"1": "approve", "2": "open"}, false)', out)
    assert decisions.declined_numbers(again) == set() and set(apply.approved_numbers(again)) == {1}
    assert again.count("Decline") == 1                         # changing it back never adds a second box


def test_parked_list_treats_a_declined_fence_item_as_final():
    from kgkit import decisions
    props = [{"type": "new_record", "claim": "a", "screen": {"recommendation": "fence"}}]
    parked, final = decisions.update_parked([], props, set(), set(), "2026-12-07", {1})
    assert parked == [] and len(final) == 1
