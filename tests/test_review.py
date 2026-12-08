"""Tests for one merge per review (kgkit/review.py, review-sync workflow, nightly and drafting integration)."""
import json
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kgkit import apply as ap  # noqa: E402
from kgkit import proposals, review, screener  # noqa: E402

CFG = yaml.safe_load((ROOT / "kit.tinnitus.yaml").read_text())


def trial(n, title="Tinnitus sound therapy trial"):
    return proposals.from_feeds({"trials": {"candidates": [{"nct": n, "title": title, "url": f"https://clinicaltrials.gov/study/{n}"}]}})[0]


def setup(tmp_path, props):
    rec_dir = tmp_path / "records"
    rec_dir.mkdir()
    shutil.copy(ROOT / "tests" / "fixtures" / "tinnitus.records.json", rec_dir / "r.json")
    main_copy = tmp_path / "main_records"
    shutil.copytree(rec_dir, main_copy)
    (tmp_path / "p.json").write_text(json.dumps({"proposals": props}))

    def runner(args):
        assert args[:2] == ["git", "checkout"] and args[2] == "origin/main"
        # Like git: restores the files main has and leaves files that exist only on the branch in place.
        rec_dir.mkdir(exist_ok=True)
        for f in main_copy.iterdir():
            shutil.copy(f, rec_dir / f.name)
        return ""
    return rec_dir / "r.json", runner


def ids(rec):
    return {r["id"] for r in json.loads(rec.read_text())["records"]}


def test_sync_puts_ticked_items_on_the_branch_and_unticking_undoes_it(tmp_path):
    props = screener.screen([trial("NCT05000001"), trial("NCT05000002")], CFG)
    rec, runner = setup(tmp_path, props)
    body = tmp_path / "body.md"
    body.write_text(proposals.to_markdown(props).replace("- [x] Approved", "- [ ] Approved").replace("- [ ] Approved", "- [x] Approved", 1))
    assert review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 23, str(body), str(tmp_path / "p.json"), "origin/main", runner) == 0
    assert len([i for i in ids(rec) if i.startswith("tin:trial-nct0500000")]) == 1
    assert json.loads((rec.parent / "applied_prs.json").read_text()) == [23]
    body.write_text(proposals.to_markdown(props).replace("- [x] Approved", "- [ ] Approved"))
    review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 23, str(body), str(tmp_path / "p.json"), "origin/main", runner)
    assert not [i for i in ids(rec) if i.startswith("tin:trial-nct0500000")]
    assert not (rec.parent / "applied_prs.json").exists()  # nothing ticked: the nightly still sees it as open


def test_nightly_skips_a_synced_pull_request_after_the_merge(tmp_path):
    props = [trial("NCT05000001")]
    rec_dir = tmp_path / "records"
    rec_dir.mkdir()
    shutil.copy(ROOT / "tests" / "fixtures" / "tinnitus.records.json", rec_dir / "r.json")
    (rec_dir / "applied_prs.json").write_text("[23]")
    body = proposals.to_markdown(props).replace("- [ ] Approved", "- [x] Approved")

    def runner(args):
        if args[:3] == ["gh", "pr", "list"]:
            return json.dumps([{"number": 23, "title": "Nightly proposals 2026-11-30 (1)", "body": body,
                                "mergeCommit": {"oid": "abc"}, "author": {"login": "example-bot"}}])
        raise AssertionError(args)
    assert ap.main(["--config", str(ROOT / "kit.tinnitus.yaml"), "--records", str(rec_dir / "r.json"), "--from-github"], runner=runner) == 0


def test_append_keeps_existing_ticks_and_numbers_new_items_after_them(tmp_path):
    old = screener.screen([trial("NCT05000001")], CFG)
    body = proposals.to_markdown(old).replace("- [ ] Maybe later", "- [x] Maybe later") + "\nReason: keep this note\n"
    new = [trial("NCT05000002", "Another tinnitus trial")]
    text, merged = review.append(body, {"proposals": old, "count": 1}, new)
    assert text.startswith(body.rstrip()) and "- [x] Maybe later" in text and "Reason: keep this note" in text
    assert "## 2. Add trial NCT05000002" in text and merged["count"] == 2
    rec, runner = setup(tmp_path, merged["proposals"])
    f = tmp_path / "b.md"
    f.write_text(text.replace("- [ ] Approved", "- [x] Approved"))
    review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 30, str(f), str(tmp_path / "p.json"), "origin/main", runner)
    assert {"tin:trial-nct05000001", "tin:trial-nct05000002"} <= ids(rec)


def test_review_sync_runs_only_for_the_owner_on_bot_proposals_from_this_repository():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "review-sync.yml").read_text())
    on = wf.get("on", wf.get(True))
    assert on == {"workflow_run": {"workflows": ["Pull request relay"], "types": ["completed"]}}  # GitHub blocks pull_request_target
    pre = wf["jobs"]["relay"]["if"]
    for needle in ("triggering_actor.login == vars.REVIEW_OWNER", "head_repository.full_name == github.repository"):
        assert needle in pre
    assert wf["jobs"]["relay"]["steps"][0]["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert wf["jobs"]["relay"]["steps"][-1]["run"] == "python3 -m kgkit.relay"  # -I would drop the checkout from the import path
    cond = wf["jobs"]["sync"]["if"]
    for needle in ("needs.relay.outputs.sender == vars.REVIEW_OWNER", "startsWith(needs.relay.outputs.title, 'Nightly proposals')",
                   "needs.relay.outputs.ok == 'true'", "needs.relay.outputs.author == vars.REVIEW_BOT"):
        assert needle in cond
    run = wf["jobs"]["sync"]["steps"][-1]["run"]
    assert "${{" not in run
    pushes = [line.strip() for line in run.splitlines() if " push " in line]
    assert len(pushes) == 1 and pushes[0].endswith('push -q origin "HEAD:refs/heads/$HEAD_REF"')  # never main


def test_review_sync_runs_mains_code_and_treats_the_branch_as_data():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "review-sync.yml").read_text())
    steps = wf["jobs"]["sync"]["steps"]
    co = steps[0]["with"]
    assert co["ref"] == "${{ github.event.repository.default_branch }}" and co["persist-credentials"] is False
    assert all(v == "read" for v in wf["permissions"].values())
    run = steps[-1]["run"]
    assert "python3 -I" in run and '--config "$GITHUB_WORKSPACE/main/$CONFIG"' in run
    # The section and its allowed files come from main's own hub code and hub.yaml, never the branch's.
    assert 'hubcli for-title "$PR_TITLE"' in run and 'hubcli disallowed "$PR_TITLE"' in run
    assert '"$GITHUB_WORKSPACE/main" "$@" --root "$GITHUB_WORKSPACE/main"' in run and "core.hooksPath=/dev/null" in run
    assert "pip install pyyaml==6.0.2" in [s.get("run") for s in steps]
    assert 'find "$RECORDS_DIR" "$REPORTS" -type l' in run and "Records reset: the sync failed" in run


def test_nightly_and_drafting_use_the_one_merge_path():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "nightly.yml").read_text())
    env = next(s for s in wf["jobs"]["nightly"]["steps"] if s.get("id") == "nightly")["env"]
    assert env["SYNC_ON_OPEN"] == "1"
    assert "kgkit.review sync" in (ROOT / "run_nightly.sh").read_text()
    assert "kgkit.review append" in (ROOT / "run_drafts.sh").read_text()


def test_sync_rebuilds_the_applied_list_from_the_ticks_only(tmp_path):
    """Every file the apply step writes is rebuilt from main plus the ticks: a planted list marking reviews as
    already applied (which would make the nightly skip them) or a planted queue never survives a sync."""
    props = screener.screen([trial("NCT05000001")], CFG)
    rec, runner = setup(tmp_path, props)
    (rec.parent / "applied_prs.json").write_text("[23, 24, 25]")
    (rec.parent / "seen_proposals.json").write_text('[{"key": "planted"}]')
    (rec.parent / "draft_queue.json").write_text("[]")
    body = tmp_path / "body.md"
    body.write_text(proposals.to_markdown(props).replace("- [x] Approved", "- [ ] Approved"))
    review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 23, str(body), str(tmp_path / "p.json"), "origin/main", runner)
    assert not (rec.parent / "applied_prs.json").exists()
    assert "planted" not in (rec.parent / "seen_proposals.json").read_text() if (rec.parent / "seen_proposals.json").exists() else True
    assert (rec.parent / "draft_queue.json").exists()               # not the apply step's file: kept
    body.write_text(proposals.to_markdown(props).replace("- [ ] Approved", "- [x] Approved"))
    review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 23, str(body), str(tmp_path / "p.json"), "origin/main", runner)
    assert json.loads((rec.parent / "applied_prs.json").read_text()) == [23]


def test_repeated_syncs_never_pile_up(tmp_path):
    """Tick an item, sync, then change it to Maybe later and sync again: it must not stay approved anywhere."""
    props = screener.screen([trial("NCT05000001")], CFG)
    rec, runner = setup(tmp_path, props)
    body = tmp_path / "body.md"
    md = proposals.to_markdown(props).replace("- [x] Approved", "- [ ] Approved")
    body.write_text(md.replace("- [ ] Approved", "- [x] Approved"))
    review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 23, str(body), str(tmp_path / "p.json"), "origin/main", runner,
                today="2026-11-25")
    assert "tin:trial-nct05000001" in ids(rec)
    body.write_text(md.replace("- [ ] Maybe later", "- [x] Maybe later"))
    review.sync(str(ROOT / "kit.tinnitus.yaml"), str(rec), 23, str(body), str(tmp_path / "p.json"), "origin/main", runner,
                today="2026-11-25")
    assert "tin:trial-nct05000001" not in ids(rec)
    hist = (rec.parent / "decisions.jsonl").read_text() if (rec.parent / "decisions.jsonl").exists() else ""
    assert '"decision": "approved"' not in hist
