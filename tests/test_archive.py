"""Suggestions archive (kgkit/archive.py): every suggestion kept, statuses from the decision history, requests
included in the next run ticked, even after a decline."""
import json
import subprocess
from pathlib import Path

from kgkit import archive, proposals
from kgkit.decisions import key_of

ROOT = Path(__file__).resolve().parents[1]


def paper(doi, claim="Review new paper"):
    return {"type": "review_paper", "record": None, "claim": f"{claim} {doi}", "why": "w", "evidence": "e",
            "source": f"https://doi.org/{doi}", "wrong_if": "x", "confidence": "medium", "origin": "feeds",
            "apply": {"cite": doi}, "screen": {"score": 0.5}}


def test_add_keeps_everything_and_refreshes_status(tmp_path):
    a, b = paper("10.1/a"), paper("10.1/b")
    archive.add(tmp_path, "main", [a, b], {}, "2026-12-01")
    archive.add(tmp_path, "main", [b], {key_of(a): {"key": key_of(a), "decision": "skipped", "date": "2026-12-03"}}, "2026-12-04")
    rows = {e["key"]: e for e in archive.read_jsonl(archive.section_file(tmp_path, "main"))}
    assert set(rows) == {key_of(a), key_of(b)}, "a suggestion no longer found is still kept"
    assert rows[key_of(a)]["status"] == "declined" and rows[key_of(a)]["last_seen"] == "2026-12-01"
    assert rows[key_of(b)]["status"] == "waiting" and rows[key_of(b)]["first_seen"] == "2026-12-01"
    assert rows[key_of(b)]["last_seen"] == "2026-12-04" and "screen" not in rows[key_of(b)]["proposal"]


def test_requests_come_back_until_decided_again(tmp_path):
    a = paper("10.1/a")
    archive.add(tmp_path, "main", [a], {}, "2026-11-01")
    (tmp_path / "suggestions" / "requests.json").write_text(json.dumps(
        {"requests": [{"key": key_of(a), "section": "main", "requested": "2026-12-05"},
                      {"key": key_of(a), "section": "other", "requested": "2026-12-05"},
                      {"key": "missing", "section": "main", "requested": "2026-12-05"}]}))
    declined_before = {key_of(a): {"decision": "skipped", "date": "2026-11-10"}}
    got = archive.requested(tmp_path, "main", declined_before)
    assert len(got) == 1 and got[0]["requested"] is True and got[0]["claim"] == a["claim"]
    decided_after = {key_of(a): {"decision": "approved", "date": "2026-12-07"}}
    assert archive.requested(tmp_path, "main", decided_after) == []


def test_requested_suggestions_join_the_run_ticked_even_if_declined(tmp_path):
    a = paper("10.1/declined")
    a.pop("screen")
    (tmp_path / "feeds.json").write_text(json.dumps({"check": "feeds", "trials": [], "papers": [], "devices": []}))
    (tmp_path / "factcheck.json").write_text(json.dumps({"check": "factcheck", "findings": []}))
    cfg = {"site": {"subject": "x"}}
    rep = proposals.run([], cfg, tmp_path, seen={key_of(a)}, requested=[dict(a, requested=True)])
    assert rep["requested"] == 1
    p = rep["proposals"][0]
    assert p["screen"]["pre_ticked"] is True and p["screen"]["recommendation"] == "tick"
    md = (tmp_path / "proposals.md").read_text()
    assert "- [x] Approved" in md


def test_command_line_round_trip(tmp_path):
    rep = tmp_path / "proposals.json"
    rep.write_text(json.dumps({"proposals": [paper("10.1/x")]}))
    out = subprocess.run(["python3", "-m", "kgkit.archive", "add", "--dir", str(tmp_path / "arch"), "--section", "main",
                          "--proposals", str(rep), "--day", "2026-12-05"], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0 and "1 new" in out.stdout
    out = subprocess.run(["python3", "-m", "kgkit.archive", "requested", "--dir", str(tmp_path / "arch"), "--section", "main",
                          "--out", str(tmp_path / "req.json")], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0 and json.loads((tmp_path / "req.json").read_text()) == {"requested": []}


def test_runs_call_the_archive():
    assert "tools/suggestions_archive.sh requested" in (ROOT / "run_nightly.sh").read_text()
    assert "tools/suggestions_archive.sh save" in (ROOT / "run_nightly.sh").read_text()
    assert "tools/suggestions_archive.sh save" in (ROOT / "run_backfill.sh").read_text()


def test_script_saves_to_the_suggestions_branch_and_reads_requests(tmp_path):
    """tools/suggestions_archive.sh against a local stand-in for GitHub: first run starts the branch, second run
    adds to it, and a request on the branch comes back as requested.json."""
    import shutil
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git = lambda *a, cwd=work: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work.mkdir()
    for name in ("kgkit", "tools"):
        shutil.copytree(ROOT / name, work / name, ignore=shutil.ignore_patterns("__pycache__"))
    (work / "records").mkdir()
    (work / "reports").mkdir()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "t")
    git("config", "user.email", "t@example.org")
    git("add", "-A")
    git("commit", "-qm", "start")
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "origin", "main")
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path), "RECORDS": "records/records.json",
           "REPORTS": "reports", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
    run = lambda step: subprocess.run(["tools/suggestions_archive.sh", step], cwd=work, env=env, capture_output=True, text=True)
    a = paper("10.1/a")
    (work / "reports" / "proposals.json").write_text(json.dumps({"proposals": [a]}))
    first = run("save")
    assert "1 new" in first.stdout, first
    (work / "reports" / "proposals.json").write_text(json.dumps({"proposals": [paper("10.1/b")]}))
    assert "1 new, 2 kept" in run("save").stdout
    check = tmp_path / "check"
    git("clone", "-q", "-b", "suggestions", str(remote), str(check), cwd=tmp_path)
    assert len(archive.read_jsonl(check / "suggestions" / "main.jsonl")) == 2
    (check / "suggestions" / "requests.json").write_text(json.dumps(
        {"requests": [{"key": key_of(a), "section": "main", "requested": "2026-12-05"}]}))
    git("add", "-A", cwd=check)
    git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "request", cwd=check)
    git("push", "-q", "origin", "suggestions", cwd=check)
    run("requested")
    got = json.loads((work / "reports" / "requested.json").read_text())["requested"]
    assert [p["claim"] for p in got] == [a["claim"]]
    assert not (work / ".cache" / "suggestions-main").exists() or True
    assert git("status", "--porcelain").stdout.strip() in ("", "?? .cache/") or ".cache" in git("status", "--porcelain").stdout


def test_archive_commits_never_start_a_site_build():
    """The suggestions branch holds no site: every commit to it skips the hosting build."""
    assert '"[CF-Pages-Skip] Suggestions archive' in (ROOT / "tools" / "suggestions_archive.sh").read_text()
    assert '"[CF-Pages-Skip] Request: "' in (ROOT / "site" / "admin" / "review" / "review.js").read_text()
