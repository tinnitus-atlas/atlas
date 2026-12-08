"""Tests for jobs per hub section (engine split part 2): each switched-on section gets its own nightly checks,
drafts, backfill chain, extraction test and review pull requests, and the main section keeps its original names.
No network: stand-ins for GitHub."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from kgkit import apply, backfill, backfill_plan, codes, hub, shipit  # noqa: E402
from kgkit.common import KitError  # noqa: E402

MAIN = hub.section()
VF = hub.section("visceral-fat")


def test_main_section_keeps_the_single_topic_names():
    assert MAIN["legacy"] and MAIN["tag"] == "" and MAIN["branch"] == ""
    assert MAIN["reports"] == "reports" and MAIN["exports"] == "exports" and MAIN["records_dir"] == "records"
    assert hub.section_for("kit.tinnitus.yaml") == MAIN
    assert hub.section_for("some-other-settings.yaml") == MAIN   # unlisted settings: main, as before


def test_other_section_gets_its_own_names():
    assert not VF["legacy"] and VF["tag"] == "[visceral-fat] " and VF["branch"] == "visceral-fat/"
    assert VF["reports"] == "reports/visceral-fat" and VF["exports"] == "exports/visceral-fat"
    assert VF["records_dir"] == "topics/visceral-fat" and VF["config"] == "topics/visceral-fat/kit.yaml"
    assert hub.section_for("topics/visceral-fat/kit.yaml") == VF


@pytest.mark.parametrize("title, sid", [
    ("Nightly proposals 2026-12-01 (3)", None),
    ("Nightly proposals backfill 183-30 days 2026-12-01 (3)", None),
    ("Nightly proposals [visceral-fat] 2026-12-01 (3)", "visceral-fat"),
    ("Nightly proposals [visceral-fat] drafts 2026-12-01 (3)", "visceral-fat"),
    ("Apply approved proposals [visceral-fat] 2026-12-01", "visceral-fat"),
    ("Nightly proposals [Bad Id] 2026", None),
])
def test_titles_name_their_section(title, sid):
    assert hub.title_section(title) == sid


def test_unknown_section_tag_fails_closed():
    with pytest.raises(KitError):
        hub.section_for_title("Nightly proposals [nope] 2026-12-01 (1)")
    assert shipit.review_section("Nightly proposals [nope] 2026-12-01 (1)", str(ROOT)) is None
    assert shipit.review_outside([{"filename": "reports/proposals.json"}], None)


@pytest.mark.parametrize("path, main_ok, vf_ok", [
    ("records/tinnitus.records.json", True, False),
    ("reports/proposals.json", True, False),
    ("reports/visceral-fat/proposals.json", True, True),
    ("topics/visceral-fat/records.json", False, True),
    ("topics/visceral-fat/seen_proposals.json", False, True),
    ("topics/visceral-fat/decisions.jsonl", False, True),
    ("topics/visceral-fat/kit.yaml", False, False),          # settings never change in a review
    ("topics/visceral-fat/notes.md", False, False),
    ("topics/visceral-fat/sub/records.json", False, False),
    ("topics/visceral-fat/../../kit.tinnitus.yaml", False, False),
    ("kit.tinnitus.yaml", False, False),
    (".github/workflows/x.yml", False, False),
])
def test_review_file_rules_per_section(path, main_ok, vf_ok):
    assert hub.review_file_allowed(path, MAIN) is main_ok
    assert hub.review_file_allowed(path, VF) is vf_ok


def test_hub_rejects_shared_or_unsafe_records_folders(tmp_path):
    def write(sections):
        p = tmp_path / "hub.yaml"
        p.write_text(yaml.safe_dump({"legacy_root": "a", "sections": sections}))
        return p
    with pytest.raises(KitError, match="own records folder"):
        hub.load(write([{"id": "a", "config": "a.yaml", "records": "records/a.json"},
                        {"id": "b", "config": "b.yaml", "records": "records/b.json"}]))
    write([{"id": "a", "config": "a.yaml", "records": "records/a.json"},
           {"id": "b", "config": "b.yaml", "records": "b.json"}])
    with pytest.raises(KitError, match="folder of their own"):
        hub.section("b", tmp_path)


def gh_list(prs):
    def run(args):
        if args[:3] == ["gh", "pr", "list"]:
            return json.dumps(prs)
        raise AssertionError(args)
    return run


def pr(n, title):
    return {"number": n, "title": title, "body": "", "author": {"login": "example-bot"}, "mergeCommit": {"oid": "c"}}


def test_apply_reads_only_its_own_sections_reviews():
    prs = [pr(1, "Nightly proposals 2026-12-01 (3)"), pr(2, "Nightly proposals [visceral-fat] 2026-12-01 (2)"),
           pr(3, "Nightly proposals [other] 2026-12-01 (2)")]
    assert [p["number"] for p in apply.merged_proposal_prs(gh_list(prs))] == [1]
    assert [p["number"] for p in apply.merged_proposal_prs(gh_list(prs), section=MAIN)] == [1]
    assert [p["number"] for p in apply.merged_proposal_prs(gh_list(prs), section=VF)] == [2]


def test_proposals_are_read_from_the_sections_reports_folder():
    seen = []
    def run(args):
        seen.append(args)
        return json.dumps({"proposals": []})
    apply.report_at(run, "c")
    apply.report_at(run, "c", VF)
    assert seen[0][-1] == "c:reports/proposals.json" and seen[1][-1] == "c:reports/visceral-fat/proposals.json"


def test_open_review_keys_stay_within_the_section():
    fetched = []
    def run(args):
        if args[:3] == ["gh", "pr", "list"]:
            return json.dumps([{"number": 1, "headRefName": "proposals/2026-12-01", "title": "Nightly proposals 2026-12-01 (1)"},
                               {"number": 2, "headRefName": "proposals/visceral-fat/2026-12-01",
                                "title": "Nightly proposals [visceral-fat] 2026-12-01 (1)"}])
        if args[:2] == ["git", "fetch"]:
            fetched.append(args[-1])
            return ""
        if args[:2] == ["git", "show"]:
            fetched.append(args[-1])
            return json.dumps({"proposals": []})
        raise AssertionError(args)
    backfill.open_proposal_keys(run, VF)
    assert fetched == ["proposals/visceral-fat/2026-12-01", "FETCH_HEAD:reports/visceral-fat/proposals.json"]


def test_each_section_runs_its_own_backfill_chain():
    tag = backfill_plan.tag
    prs = [{"number": 1, "title": f"Nightly proposals {tag(183, 30)} 2026-12-01 (3)", "state": "MERGED"},
           {"number": 2, "title": "Nightly proposals [visceral-fat] 2026-12-01 (3)", "state": "OPEN"}]
    assert backfill_plan.next_stage(prs, section=MAIN) == (365, 183)   # the other section's open review does not block
    assert backfill_plan.next_stage(prs, section=VF) == "a review is open"
    prs[1]["state"] = "MERGED"
    assert backfill_plan.next_stage(prs, section=VF) == (183, 30)      # its own chain starts at stage one


def test_shared_code_check_reads_every_other_section_from_the_hub():
    assert hub.other_records("kit.tinnitus.yaml") == {"visceral-fat": ROOT / "topics/visceral-fat/records.json"}
    assert "tinnitus" in hub.other_records("topics/visceral-fat/kit.yaml")
    records = [{"id": "c1", "kind": "condition", "name": "Tinnitus", "xrefs": ["MONDO:9999999"]}]
    res = codes.run(records, {"codes": {"blocking": True}}, "/tmp/codes-test",
                    cfg_path=str(ROOT / "topics/visceral-fat/kit.yaml"))
    assert any("in tinnitus but no shared code" in i["issue"] for i in res["issues"])


def test_shipit_skips_only_the_sections_records_in_the_fingerprint():
    files = [{"filename": "topics/visceral-fat/records.json", "status": "modified", "sha": "1", "patch": "+a"},
             {"filename": "reports/visceral-fat/proposals.json", "status": "modified", "sha": "2", "patch": "+b"}]
    a = shipit.fingerprint("main", {"files": files}, skip_records="topics/visceral-fat")
    b = shipit.fingerprint("main", {"files": [files[1]]}, skip_records="topics/visceral-fat")
    assert a == b
    assert shipit.fingerprint("main", {"files": files}, skip_records=True) != b   # main rule skips records/ only
    assert not shipit.review_outside(files, VF) and shipit.review_outside(files, MAIN)


def test_hub_command_line_gives_shell_settings():
    run = lambda *a: subprocess.run([sys.executable, "-m", "kgkit.hub", *a], cwd=ROOT, capture_output=True, text=True)  # noqa: E731
    ids = run("ids")
    assert ids.returncode == 0 and ids.stdout.split()[0] == "tinnitus"
    env = run("env", "--id", "visceral-fat").stdout
    assert "export SECTION_TAG='[visceral-fat] '" in env and "export REPORTS=reports/visceral-fat" in env
    assert "export SECTION_TAG=''" in run("for-title", "Nightly proposals 2026-12-01 (3)").stdout
    assert run("for-title", "Nightly proposals [nope] x").returncode == 2
    bad = subprocess.run([sys.executable, "-m", "kgkit.hub", "disallowed", "Nightly proposals [visceral-fat] x"], cwd=ROOT,
                         input="topics/visceral-fat/records.json\ntopics/visceral-fat/kit.yaml\n", capture_output=True, text=True)
    assert bad.stdout.split() == ["topics/visceral-fat/kit.yaml"]


def test_each_section_runner_runs_every_switched_on_section(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "kgkit").symlink_to(ROOT / "kgkit")
    (repo / "tools" / "each_section.sh").write_text((ROOT / "tools" / "each_section.sh").read_text())
    for sid in ("main-topic", "second"):
        d = repo / "topics" / sid
        d.mkdir(parents=True)
        (d / "kit.yaml").write_text("x: 1\n")
        (d / "records.json").write_text("[]")
    (repo / "hub.yaml").write_text(yaml.safe_dump({"legacy_root": "main-topic", "sections": [
        {"id": "second", "config": "topics/second/kit.yaml", "records": "topics/second/records.json"},
        {"id": "main-topic", "config": "topics/main-topic/kit.yaml", "records": "topics/main-topic/records.json"},
        {"id": "off", "config": "topics/off/kit.yaml", "records": "topics/off/records.json", "enabled": False}]}))
    job = repo / "job.sh"
    job.write_text('#!/usr/bin/env bash\nmkdir -p "$REPORTS"\nprintf "Nightly run x\\nStatus: ok %s\\n" "$SECTION_ID" > "$REPORTS/nightly.md"\n'
                   'echo "ran $SECTION_ID tag=[$SECTION_TAG] reports=$REPORTS"\n[ "$SECTION_ID" = second ] && exit 1\nexit 0\n')
    job.chmod(0o755)
    r = subprocess.run(["bash", "tools/each_section.sh", "--digest", "./job.sh"], cwd=repo, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(repo)})
    assert r.returncode == 1, r.stderr                                    # worst exit code of the runs
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("ran ")]
    assert lines == ["ran main-topic tag=[] reports=reports", "ran second tag=[[second] ] reports=reports/second"]
    digest = (repo / "reports" / "nightly.md").read_text()
    assert digest.startswith("Nightly run ") and "## main-topic\nStatus: ok main-topic" in digest
    assert "## second\nStatus: ok second" in digest and "off" not in digest


def test_digest_keeps_each_sections_lines_and_pull_requests():
    import post_digest
    text = post_digest.build_digest("Nightly run 2026-12-01\n\n## tinnitus\nStatus: all clear\nPull request: https://x/1\n\n"
                                    "## visceral-fat\nStatus: all clear\nPull request: https://x/2\n", 0)
    assert "**tinnitus**" in text and "**visceral-fat**" in text
    assert "https://x/1" in text and "https://x/2" in text and text.count("To approve") == 1


def test_field_registry_lives_in_its_own_file_and_loads_as_before():
    from kgkit.common import load_config
    from kgkit import extract
    raw = yaml.safe_load((ROOT / "kit.tinnitus.yaml").read_text())
    assert raw["fields_file"] == "fields.tinnitus.yaml" and "fields" not in raw
    cfg = load_config(ROOT / "kit.tinnitus.yaml")
    assert len(cfg["fields"]) == 13 and cfg["fields"][0]["key"] == "study_design"
    assert len(extract.registry(cfg)) == 13


def test_fields_file_rules(tmp_path):
    from kgkit.common import load_config
    base = yaml.safe_load((ROOT / "kit.tinnitus.yaml").read_text())
    def cfg_with(extra, fields_text=None):
        c = {**base, "fields_file": "f.yaml", **extra}
        (tmp_path / "kit.yaml").write_text(yaml.safe_dump(c))
        if fields_text is not None:
            (tmp_path / "f.yaml").write_text(fields_text)
        return tmp_path / "kit.yaml"
    assert load_config(cfg_with({}, "fields:\n- {key: a, status: off}\n"))["fields"][0]["status"] == "off"   # bare off
    with pytest.raises(KitError, match="both"):
        load_config(cfg_with({"fields": []}))
    with pytest.raises(KitError, match="next to"):
        load_config(cfg_with({"fields_file": "../x.yaml"}))
    with pytest.raises(KitError, match="must hold"):
        load_config(cfg_with({}, "- a\n- b\n"))


def test_editor_has_an_evidence_fields_screen_matching_the_registry_rules():
    from kgkit import extract
    admin = yaml.safe_load((ROOT / "site" / "admin" / "config.yml").read_text())
    screen = next(c for c in admin["collections"] if c["name"] == "settings")["files"][0]
    assert screen["file"] == "fields.yaml" and screen["format"] == "yaml"   # the template; real paths come from hub.yaml
    sys.path.insert(0, str(ROOT / "site"))
    import build_site
    gen = build_site.admin_config(hub.load())
    assert [c["files"][0]["file"] for c in gen["collections"]][:2] == ["records/tinnitus.records.json", "fields.tinnitus.yaml"]
    assert gen["backend"]["repo"] == "tinnitus-atlas/test-site"
    sub = {f["name"]: f for f in screen["fields"][0]["fields"]}
    assert set(sub["type"]["options"]) == extract.TYPES
    assert {o["value"] for o in sub["status"]["options"]} == extract.STATUSES
    # every key a field entry uses is on the screen, so a save never drops one
    used = {k for f in yaml.safe_load((ROOT / "fields.tinnitus.yaml").read_text())["fields"] for k in f}
    assert used <= set(sub)


def test_lost_keys_finds_data_the_editor_would_drop():
    old = {"records": [{"id": "a", "name": "A", "facts": {"x": 1}, "sources": [{"url": "u", "accessed": "d"}]},
                       {"id": "b", "name": "B"}]}
    same = json.loads(json.dumps(old))
    assert shipit.lost_keys(old, same) == []
    edited = json.loads(json.dumps(old))
    del edited["records"][0]["facts"]
    del edited["records"][0]["sources"][0]["accessed"]
    edited["records"][1]["name"] = "B2"
    assert shipit.lost_keys(old, edited) == ["records[a].facts", "records[a].sources[0].accessed"]
    removed = {"records": [old["records"][1]]}             # a record removed on purpose is not a loss
    assert shipit.lost_keys(old, removed) == []


def test_editor_save_that_drops_data_is_never_merged():
    pr = {"head": {"ref": "edits", "sha": "h", "repo": {"full_name": "o/r"}}, "base": {"ref": "main", "repo": {"full_name": "o/r"}},
          "user": {"login": "owner"}, "title": "Edits from the editor"}
    assert shipit.decide(pr, default_branch="main", bot="bot", approved="f", current="f", behind_by=0,
                         touches_workflows=False, tests="success", dropped=True) == ("note", "dropped-h")
    assert shipit.decide(pr, default_branch="main", bot="bot", approved="f", current="f", behind_by=0,
                         touches_workflows=False, tests="success")[0] == "merge"
    assert shipit.edit_losses(None, dict(pr, head=dict(pr["head"], ref="other")), {}) == []
    assert shipit.edit_losses(None, pr, {}) == ["(could not find where the edit started)"]   # fails closed


def test_editor_page_allows_the_editors_fonts_only_there():
    """The pinned editor loads its icon font from Google Fonts; blocked, its icons show as words ("arrow_back")."""
    sys.path.insert(0, str(ROOT / "site"))
    from build_site import ADMIN_HEADERS, SECURITY_HEADERS
    admin_csp = [line for line in ADMIN_HEADERS.splitlines() if line.strip().startswith("Content-Security-Policy:")][0]
    assert "style-src 'self' 'unsafe-inline' https://unpkg.com https://fonts.googleapis.com" in admin_csp
    assert "https://fonts.gstatic.com" in admin_csp and "https://cdn.jsdelivr.net" in admin_csp
    assert "fonts.googleapis.com" not in SECURITY_HEADERS            # the public pages stay as strict as before
