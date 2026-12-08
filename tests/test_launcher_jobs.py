"""The launcher's drafting job on the owner's computer (launcher/jobs.py) and its publishing on GitHub (run_drafts.sh,
publish mode of the Drafting workflow)."""
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from launcher import engine, jobs, server, store  # noqa: E402


def archive(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo("someone-site-abc123/" + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LAUNCHER_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(store, "get_secret", lambda n: {"site_key": "k" * 30, "drafter_key": "local-key"}.get(n, ""))
    return tmp_path


def test_drafts_made_here_are_uploaded_and_published_by_the_site(home):
    """Two sections: one with drafts (uploaded to a drafts-upload/ branch, then the site's Drafting workflow is asked to
    publish them), one with an open review (skipped tonight). The model settings reach the drafting code."""
    calls, seen_env = [], {}

    def req(method, path, body=None):
        calls.append((method, path, body))
        if path.endswith("/pulls?state=open&per_page=100"):
            return [{"title": "Nightly proposals [b] 2026-12-01 (3)"}]
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "m1"}}
        if "/git/commits/m1" in path:
            return {"tree": {"sha": "t1"}}
        if path.endswith("/git/blobs"):
            return {"sha": "b%d" % len(calls)}
        if path.endswith("/git/trees"):
            return {"sha": "t2"}
        if path.endswith("/git/commits"):
            return {"sha": "c2"}
        return {}
    gh = engine.GitHub("someone/site", "k" * 30, req)

    def run(cmd, cwd=None, env=None, **kw):
        snap = Path(cwd)
        if cmd[1:4] == ["-m", "kgkit.hub", "ids"]:
            return subprocess.CompletedProcess(cmd, 0, "a\nb\n", "")
        if cmd[1:4] == ["-m", "kgkit.hub", "env"]:
            sid = cmd[-1]
            return subprocess.CompletedProcess(cmd, 0, f"export SECTION_TAG='[{sid}] '\nexport BRANCH_SECTION={sid}/\n"
                                               f"export CONFIG=topics/{sid}/kit.yaml\nexport RECORDS=topics/{sid}/records.json\n"
                                               f"export REPORTS=reports/{sid}\n", "")
        if cmd[1:3] == ["-m", "kgkit.summary_check"]:
            seen_env["CHECKER_MODEL"] = env["CHECKER_MODEL"]
            st = snap / cmd[cmd.index("--state") + 1]
            st.parent.mkdir(parents=True, exist_ok=True)
            st.write_text('{"r1": {"result": "ok"}}')
            return subprocess.CompletedProcess(cmd, 0, "Summary check: 1 checked, 1 ok\n", "")
        if cmd[1:3] == ["-m", "kgkit.draft"]:
            seen_env.update({k: env[k] for k in ("DRAFTER_BASE_URL", "DRAFTER_MODEL", "DRAFTER_API_KEY")})
            rep = snap / cmd[cmd.index("--reports") + 1]
            rep.mkdir(parents=True, exist_ok=True)
            (rep / "proposals.json").write_text(json.dumps({"count": 2}))
            (rep / "proposals.md").write_text("two drafts")
            (rep / "draft_run.md").write_text("run")
            (snap / "topics/a").mkdir(parents=True, exist_ok=True)
            (snap / "topics/a/draft_queue.json").write_text("[]")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)

    res = jobs.drafting("someone/site", "http://localhost:1234/v1", "local-model", 5, "llama-3.1-8b-instruct", gh=gh, run=run,
                        fetch=lambda url: archive({"hub.yaml": "x"}), now=dt.datetime(2026, 12, 2, 1, 37, tzinfo=dt.timezone.utc))
    assert seen_env == {"DRAFTER_BASE_URL": "http://localhost:1234/v1", "DRAFTER_MODEL": "local-model",
                        "DRAFTER_API_KEY": "local-key", "CHECKER_MODEL": "llama-3.1-8b-instruct"}
    a, b = res["sections"]
    assert a == {"id": "a", "check": "Summary check: 1 checked, 1 ok", "drafts": 2, "uploaded": "drafts-upload/a/20261202-0137"}
    # Section b waits for its review, but its summary check results still go up.
    assert b["id"] == "b" and b["note"].startswith("waiting for your review") and b["uploaded"] == "drafts-upload/b/20261202-0137"
    trees = [body for m, p, body in calls if p.endswith("/git/trees")]
    assert sorted(e["path"] for e in trees[0]["tree"]) == ["reports/a/draft_run.md", "reports/a/proposals.json",
                                                           "reports/a/proposals.md", "topics/a/draft_queue.json",
                                                           "topics/a/summary_checks.json"]
    assert [e["path"] for e in trees[1]["tree"]] == ["topics/b/summary_checks.json"]
    ref = next(body for m, p, body in calls if m == "POST" and p.endswith("/git/refs"))
    assert ref == {"ref": "refs/heads/drafts-upload/a/20261202-0137", "sha": "c2"}
    # No Actions call: the push of the upload branch starts the site's publishing.
    assert not any("/dispatches" in p for m, p, body in calls)


def test_job_status_is_kept_for_the_launcher(home, monkeypatch):
    monkeypatch.setattr(jobs, "drafting", lambda *a, **k: (_ for _ in ()).throw(engine.LauncherError("model server not answering")))
    assert jobs.main(["drafting", "--repo", "someone/site", "--url", "http://localhost:1234/v1", "--model", "m"]) == 1
    assert jobs.last_status("someone/site")["error"] == "model server not answering"


def test_publish_accepts_only_upload_branches(tmp_path):
    r = subprocess.run(["bash", str(ROOT / "run_drafts.sh")], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "NO_GIT": "1", "DRAFTS_FROM": "main", "REPORTS": str(tmp_path / "rep")})
    assert r.returncode == 2 and "drafts-upload/" in r.stdout


def test_publish_mode_and_checker_key_are_guarded():
    wf = yaml.safe_load((ROOT / ".github/workflows/drafting.yml").read_text())
    run = next(s for s in wf["jobs"]["drafting"]["steps"] if s.get("name") == "Drafting")["run"]
    assert 'case "$UPLOAD" in drafts-upload/*)' in run and 'DRAFTS_FROM="$UPLOAD" ./run_drafts.sh' in run
    assert 'tools/publish_via_pr.sh "nightly/${BRANCH_SECTION}summary-checks-$DAY"' in run
    on = wf.get("on", wf.get(True))
    assert on["push"]["branches"] == ["drafts-upload/**"] and "github.event.deleted != true" in wf["jobs"]["drafting"]["if"]
    assert 'SECTION_IN="${rest%/*}"' in run
    nightly = (ROOT / ".github/workflows/nightly.yml").read_text()
    # The drafting key goes to the checker only when both are the same service.
    assert "vars.CHECKER_BASE_URL == vars.DRAFTER_BASE_URL && secrets.DRAFTER_API_KEY" in nightly


def test_nightly_job_on_this_computer_is_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("LAUNCHER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LAUNCHER_LAUNCH_AGENTS", str(tmp_path / "agents"))
    monkeypatch.setenv("LAUNCHER_NO_LAUNCHCTL", "1")
    monkeypatch.setenv("ATLAS_APP_PATH", "/Applications/Atlas Launcher.app")
    monkeypatch.setattr(server, "SITE", {"repo": "someone/site", "model": {"where": "local", "url": "http://localhost:1234/v1", "model": "m"}})
    out = server.act_site_local_job({})
    import plistlib
    pl = plistlib.loads((tmp_path / "agents" / "org.atlas-launcher.drafting.someone-site.plist").read_bytes())
    assert out["local_job"] and pl["StartCalendarInterval"] == {"Hour": 3, "Minute": 37}
    assert pl["RunAtLoad"] is True and pl["StartInterval"] == 3600     # a computer off at night drafts once it is on
    assert pl["ProgramArguments"][:3] == ["/Applications/Atlas Launcher.app/Contents/MacOS/start", "--job", "drafting"]
    assert "--repo" in pl["ProgramArguments"] and "someone/site" in pl["ProgramArguments"]
    monkeypatch.setattr(server, "SITE", {"repo": "someone/site", "model": {"where": "hosted", "url": "https://x/v1", "model": "m"}})
    with pytest.raises(engine.LauncherError, match="model on this computer"):
        server.act_site_local_job({})


def test_checker_model_is_recorded_for_a_hosted_service():
    calls = []
    gh = engine.GitHub("o/site", "k" * 30, lambda m, p, b=None: calls.append((m, p, b)))
    out = engine.model_setup(gh, "hosted", "https://openrouter.ai/api/v1", "mistralai/mistral-small-3", "google/llama-3.1-8b-instruct")
    posted = {b["name"]: b["value"] for m, _, b in calls if m == "POST"}
    assert posted["CHECKER_BASE_URL"] == "https://openrouter.ai/api/v1" and posted["CHECKER_MODEL"] == "google/llama-3.1-8b-instruct"
    assert out["checker"] == "google/llama-3.1-8b-instruct"
    # Same family, or a family the summary check cannot recognise: refused (it would check nothing).
    with pytest.raises(engine.LauncherError, match="another family"):
        engine.model_setup(gh, "local", "http://localhost:1234/v1", "mistral-small-3", "mixtral-8x7b")
    with pytest.raises(engine.LauncherError, match="not recognised"):
        engine.model_setup(gh, "local", "http://localhost:1234/v1", "mistral-small-3", "some-checker")
    # A model on this computer keeps its checking model for the job here (nothing set on GitHub for it).
    calls.clear()
    out = engine.model_setup(gh, "local", "http://localhost:1234/v1", "mistral-small-3", "llama-3.1-8b-instruct")
    assert out["checker"] == "llama-3.1-8b-instruct" and not any(b["name"].startswith("CHECKER") for m, _, b in calls if m == "POST")


def test_job_runs_once_a_day(home, monkeypatch):
    """The schedule tries hourly; the job skips while a good run is less than 20 hours old, and retries after an error."""
    ran = []
    monkeypatch.setattr(jobs, "drafting", lambda *a, **k: ran.append(1) or {"time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "sections": []})
    args = ["drafting", "--repo", "someone/site", "--url", "http://localhost:1234/v1", "--model", "m"]
    assert jobs.main(args) == 0 and jobs.main(args) == 0 and len(ran) == 1
    assert jobs.main(args + ["--now"]) == 0 and len(ran) == 2
    jobs.status_file("someone/site").write_text(json.dumps({"time": dt.datetime.now(dt.timezone.utc).isoformat(), "error": "x"}))
    assert jobs.main(args) == 0 and len(ran) == 3


def test_model_key_is_saved_encrypted_from_the_launcher(monkeypatch):
    """With PyNaCl (bundled in the app) the key is sealed with the repository's public key and only the sealed form is
    sent; without it the launcher falls back to GitHub's secret page."""
    import types
    sealed_with = {}

    class Box:
        def __init__(self, pk):
            sealed_with["pk"] = pk

        def encrypt(self, data):
            return b"SEALED:" + data[:2]
    fake = types.ModuleType("nacl")
    fake.public = types.SimpleNamespace(SealedBox=Box, PublicKey=lambda k, enc: ("pk", k))
    fake.encoding = types.SimpleNamespace(Base64Encoder=object)
    monkeypatch.setitem(sys.modules, "nacl", fake)
    calls = []

    def req(method, path, body=None):
        calls.append((method, path, body))
        return {"key": "cHVibGlj", "key_id": "k1"} if path.endswith("/public-key") else {}
    assert engine.save_secret(engine.GitHub("o/site", "k" * 30, req), "DRAFTER_API_KEY", "sk-secret")
    put = next(b for m, p, b in calls if m == "PUT")
    assert put["key_id"] == "k1" and "sk-secret" not in json.dumps(put) and sealed_with["pk"] == ("pk", b"cHVibGlj")
    monkeypatch.setitem(sys.modules, "nacl", None)
    assert engine.save_secret(engine.GitHub("o/site", "k" * 30, req), "DRAFTER_API_KEY", "x") is False


def test_nightly_job_for_this_site_uses_the_launchers_key(tmp_path, monkeypatch):
    """The Connect screen's job (the owner's existing site) uses the launcher's own GitHub key and model key."""
    monkeypatch.setenv("LAUNCHER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LAUNCHER_LAUNCH_AGENTS", str(tmp_path / "agents"))
    monkeypatch.setenv("LAUNCHER_NO_LAUNCHCTL", "1")
    monkeypatch.setenv("ATLAS_APP_PATH", "/Applications/Atlas Launcher.app")
    monkeypatch.setattr(store, "load", lambda: {"repo": "owner/hub", "model_url": "http://localhost:1234/v1", "model_name": "mistral-small-3"})
    monkeypatch.setattr(store, "get_secret", lambda n: "k" * 30 if n == "github_key" else "")
    monkeypatch.setattr(server, "act_status", lambda _: {"ok": True})
    server.act_hub_local_job({"checker": "llama-3.1-8b-instruct"})
    import plistlib
    args = plistlib.loads((tmp_path / "agents" / "org.atlas-launcher.drafting.owner-hub.plist").read_bytes())["ProgramArguments"]
    assert args[args.index("--key") + 1] == "github_key" and args[args.index("--model-key") + 1] == "model_key"
    assert args[args.index("--checker") + 1] == "llama-3.1-8b-instruct" and args[args.index("--model") + 1] == "mistral-small-3"
