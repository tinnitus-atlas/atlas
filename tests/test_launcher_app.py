"""End-to-end test of the launcher app: the real server and screens in a headless browser, with stand-ins for the
model server, the Ontology Lookup Service and GitHub. Covers Connect, step 1 (propose, edit, re-check), step 5 (the
pull request) and the Sections page, plus the failure path (model server down)."""
import re
import base64
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
pw = pytest.importorskip("playwright.sync_api")

from launcher import engine, server, store  # noqa: E402

ANSWER = {"title": "Visceral Fat Atlas", "tagline": "An open map of visceral fat.", "subject": "visceral fat",
          "central": {"name": "visceral fat", "kind": "anatomy", "code": "UBERON:0035818"},
          "related": [{"name": "abdominal obesity", "kind": "related_condition", "code": "HP:0012743", "relation": "related_to"}],
          "trials_query": "visceral fat", "paper_terms": ["visceral fat"], "urgent_care": {"text": "", "source_url": ""}}
TERMS = {"UBERON%3A0035818": {"label": "visceral fat", "synonyms": [], "description": ["Fat around the organs."]},
         "HP%3A0012743": {"label": "Abdominal obesity", "synonyms": [], "description": ["Excess abdominal fat."]}}


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("LAUNCHER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LAUNCHER_NO_KEYCHAIN", "1")
    monkeypatch.setenv("LAUNCHER_NO_LAUNCHCTL", "1")
    monkeypatch.setenv("LAUNCHER_LAUNCH_AGENTS", str(tmp_path / "agents"))
    monkeypatch.setenv("ATLAS_APP_PATH", str(tmp_path / "Atlas Launcher.app"))
    secrets = {}
    monkeypatch.setattr(store, "get_secret", lambda n: secrets.get(n, ""))
    monkeypatch.setattr(store, "set_secret", lambda n, v: secrets.__setitem__(n, v))
    state = {"model_up": True, "pr": None, "puts": []}

    def post(url, body, headers):
        if not state["model_up"]:
            raise OSError("connection refused")
        text = body["messages"][0]["content"]
        return {"choices": [{"message": {"content": '{"ok": true}' if '"ok"' in text else json.dumps(ANSWER)}}]}
    real_ask = engine.ask_model
    monkeypatch.setattr(engine, "ask_model", lambda prompt, base_url, model, api_key="", post_=None: real_ask(prompt, base_url, model, api_key, post=post))

    def ols(url):
        for k, v in TERMS.items():
            if k in url:
                return {"_embedded": {"terms": [v]}}
        return {"_embedded": {"terms": []}}
    monkeypatch.setattr(server, "Http", lambda: type("H", (), {"get_json": staticmethod(ols)})())

    def gh_request(self, method, path, body=None):
        if path.endswith("/repos/o/atlas") or path == "/repos/o/atlas":
            return {"full_name": "o/atlas"}
        if "/contents/" in path and method == "GET" and "ref=main" in path:
            name = path.split("/contents/")[1].split("?")[0].replace("%2F", "/")
            f = ROOT / name
            return {"content": base64.b64encode(f.read_bytes()).decode()} if f.is_file() else None
        if method == "GET" and path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "abc"}}
        if method == "GET":
            return [] if "/pulls" in path else None
        if method == "PUT":
            state["puts"].append(path)
            return {}
        if method == "POST" and path.endswith("/pulls"):
            state["pr"] = body
            return {"html_url": "https://github.com/o/atlas/pull/7"}
        return {}
    monkeypatch.setattr(engine.GitHub, "_request", gh_request)
    monkeypatch.setattr(engine.GitHub, "__init__", lambda self, repo, token, request=None: (setattr(self, "repo", repo), setattr(self, "token", token), setattr(self, "request", lambda m, p, b=None: gh_request(self, m, p, b)))[0])
    server.PROPOSAL.clear() if isinstance(server.PROPOSAL, dict) else None
    server.PROPOSAL = {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/", state
    srv.shutdown()


def test_whole_flow_in_the_browser(app):
    url, state = app
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path="/usr/bin/google-chrome") if Path("/usr/bin/google-chrome").exists() else p.chromium.launch()
        page = b.new_page()
        page.goto(url + "#connect")
        page.fill("#mu", "http://localhost:1234/v1")
        page.fill("#mn", "some-model")
        page.fill("#rp", "o/atlas")
        page.fill("#gk", "key-value")
        page.click("#save")
        page.wait_for_selector("text=GitHub repository reachable", timeout=15000)
        assert page.is_visible("text=Model answers")
        page.click("a[data-nav=new]")
        page.fill("#tp", "visceral fat")
        page.fill("#sid", "visceral-fat")
        page.click("#propose")
        page.wait_for_selector("text=Review the proposal", timeout=15000)
        assert page.input_value("#p-title") == "Visceral Fat Atlas"
        assert page.locator("td", has_text="exact").count() == 2
        page.fill("#p-tagline", "Edited tagline.")
        page.click("#recheck")
        page.wait_for_selector("#build", timeout=15000)
        page.click("#build")
        page.wait_for_selector("text=Pull request opened", timeout=15000)
        assert state["pr"]["title"] == "Launcher: add the Visceral Fat Atlas section"
        assert "- [ ] **Ship it**" in state["pr"]["body"] and len(state["puts"]) == 4
        page.click("a[data-nav=sections]")
        page.wait_for_selector("text=Open reviews", timeout=15000)
        assert page.is_visible("text=tinnitus")
        b.close()


def test_model_down_shows_the_reason_and_the_log(app):
    url, state = app
    state["model_up"] = False
    store.save({"model_url": "http://localhost:1234/v1", "model_name": "m", "repo": "o/atlas"})
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path="/usr/bin/google-chrome") if Path("/usr/bin/google-chrome").exists() else p.chromium.launch()
        page = b.new_page()
        page.goto(url + "#new")
        page.fill("#tp", "visceral fat")
        page.click("#propose")
        page.wait_for_selector("[role=alert]", timeout=15000)
        assert re.search("did not answer|Nothing answers at", page.inner_text("[role=alert]"))
        assert page.is_visible("text=Show technical log")
        b.close()


def test_server_refuses_other_hosts_and_missing_token(app):
    import urllib.error
    import urllib.request
    url, _ = app
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "api/status")
    assert e.value.code == 403
    req = urllib.request.Request(url + "api/status", headers={"Host": "evil.example", "X-Launcher-Token": server.TOKEN})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403


def test_new_site_flow_in_the_browser(app, monkeypatch, tmp_path):
    """Create a new site: topic, key, repository filled in one commit, hosting values, live check, editor key, model
    (hosted, then on this computer with its nightly job), first run."""
    url, state = app
    agents = tmp_path / "agents"
    made = {"blobs": 0, "tree": None, "ref": None, "repo": None, "dispatch": False, "perm": None, "vars": {},
            "edits": False, "secret": False, "drafting": None}

    def gh_request(self, method, path, body=None):
        if path == "/user":
            return {"login": "someone"}
        if method == "GET" and path == "/repos/someone/visceral-fat":
            return {"full_name": "someone/visceral-fat"} if made["repo"] else None
        if method == "GET" and path.endswith("/git/ref/heads/edits"):
            return {"object": {"sha": "c1"}} if made["edits"] else None
        if method == "POST" and path.endswith("/git/refs"):
            made["edits"] = body["ref"] == "refs/heads/edits"
            return {}
        if method == "GET" and "/actions/variables/" in path:
            return {"name": path.rsplit("/", 1)[1]} if path.rsplit("/", 1)[1] in made["vars"] else None
        if method == "PATCH" and "/actions/variables/" in path:
            made["vars"][body["name"]] = body["value"]
            return {}
        if method == "GET" and path.endswith("/actions/secrets/DRAFTER_API_KEY"):
            return {"name": "DRAFTER_API_KEY"} if made["secret"] else None
        if method == "POST" and path.endswith("/drafting.yml/dispatches"):
            made["drafting"] = body
            return {}
        if method == "POST" and path == "/user/repos":
            made["repo"] = body
            return {"full_name": "someone/visceral-fat"}
        if method == "GET" and path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "c0"}}
        if method == "GET" and "/git/commits/" in path:
            return {"tree": {"sha": "t0"}}
        if method == "POST" and path.endswith("/git/blobs"):
            made["blobs"] += 1
            return {"sha": f"b{made['blobs']}"}
        if method == "POST" and path.endswith("/git/trees"):
            made["tree"] = body
            return {"sha": "t1"}
        if method == "POST" and path.endswith("/git/commits"):
            return {"sha": "c1"}
        if method == "PATCH" and path.endswith("/git/refs/heads/main"):
            made["ref"] = body
            return {}
        if method == "PUT" and path.endswith("/actions/permissions/workflow"):
            made["perm"] = body
            return {}
        if method == "POST" and path.endswith("/actions/variables"):
            made["vars"][body["name"]] = body["value"]
            return {}
        if method == "POST" and path.endswith("/dispatches"):
            made["dispatch"] = True
            return {}
        if "nightly.yml/runs" in path:
            return {"workflow_runs": [{"created_at": "2026-12-01T10:00:00Z", "status": "completed", "conclusion": "success", "html_url": "r"}]}
        return None
    monkeypatch.setattr(engine.GitHub, "__init__", lambda self, repo, token, request=None: (setattr(self, "repo", repo), setattr(self, "token", token), setattr(self, "request", lambda m, p, b=None: gh_request(self, m, p, b)))[0])
    monkeypatch.setattr(engine, "site_live", lambda address, get=None: True)
    store.save({"model_url": "http://localhost:1234/v1", "model_name": "m", "repo": "o/atlas"})
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path="/usr/bin/google-chrome") if Path("/usr/bin/google-chrome").exists() else p.chromium.launch()
        page = b.new_page()
        page.goto(url + "#new")
        page.click("[data-mode=site]")
        page.fill("#tp", "visceral fat")
        page.fill("#sid", "visceral-fat")
        page.click("#propose")
        page.wait_for_selector("#sk", timeout=15000)
        page.fill("#sk", "github_pat_" + "x" * 40)
        page.click("#sitekey")
        page.wait_for_selector("text=Signed in as someone", timeout=15000)
        page.click("#sitegh")
        page.wait_for_selector("text=Repository ready", timeout=30000)
        assert made["repo"]["name"] == "visceral-fat" and made["repo"]["auto_init"] is True and made["repo"]["private"] is True
        paths = {e["path"]: e["mode"] for e in made["tree"]["tree"]}
        assert "topics/visceral-fat/kit.yaml" in paths and "hub.yaml" in paths and "kgkit/hub.py" in paths
        assert paths["run_nightly.sh"] == "100755" and not any(p.startswith(("records/", "tests/", "reports/")) for p in paths)
        assert "kit.tinnitus.yaml" not in paths and made["ref"] == {"sha": "c1"}
        assert made["perm"]["default_workflow_permissions"] == "write"
        assert made["vars"] == {"REVIEW_OWNER": "someone", "REVIEW_BOT": "github-actions[bot]"}   # the new site trusts its own owner
        assert page.is_visible("text=pip install pyyaml==6.0.2 && python3 site/build_site.py --out public")
        page.click("#sitelive")
        page.wait_for_selector("text=Live at https://visceral-fat.pages.dev", timeout=15000)
        assert made["edits"]                                    # the editor's branch was made with the repository
        assert "contents=write" in page.get_attribute("text=Create the editor key on GitHub", "href")
        page.fill("#ek", "github_pat_" + "e" * 40)
        page.click("#siteed")
        page.wait_for_selector("text=Key opens the repository; the editor saves to the edits branch", timeout=15000)
        assert page.is_visible("a[href='https://visceral-fat.pages.dev/admin/']")
        assert page.input_value("#mwu") == "https://openrouter.ai/api/v1"          # hosted is the default
        page.fill("#mwm", "some/model")
        page.fill("#mwk", "sk-test")
        page.click("#sitemodel")
        page.wait_for_selector("text=Model answers; saved on the repository", timeout=15000)
        assert made["vars"]["DRAFTER_BASE_URL"] == "https://openrouter.ai/api/v1" and made["vars"]["DRAFTER_MODEL"] == "some/model"
        assert made["vars"]["DRAFTING_ON_GITHUB"] == "true" and page.input_value("#mwk") == ""   # the key is not kept
        assert page.is_visible("text=Not saved yet") and page.is_disabled("#sitedraft")
        made["secret"] = True
        page.click("#sitesecret")
        page.wait_for_selector("text=Key saved on GitHub", timeout=15000)
        page.click("#sitedraft")
        page.wait_for_selector("text=Drafting run started", timeout=15000)
        assert made["drafting"] == {"ref": "main", "inputs": {"mode": "draft"}}
        # The other option: a model on this computer, with the nightly job installed here.
        page.click("[data-where=local]")
        assert page.input_value("#mwu") == "http://localhost:1234/v1" and page.is_visible("#mwc")
        page.fill("#mwm", "local-model")
        page.click("#sitemodel")
        page.wait_for_selector("text=Nightly drafting on this computer", timeout=15000)
        assert made["vars"]["DRAFTING_ON_GITHUB"] == "false"
        page.click("#sitelocaljob")
        page.wait_for_selector("text=Nightly job set up on this computer", timeout=15000)
        assert any(p.name.endswith("visceral-fat.plist") for p in agents.iterdir())
        page.click("#siterun")
        page.wait_for_selector("#siterunst:not([disabled])", timeout=15000)
        assert made["dispatch"]
        page.click("#siterunst")
        page.wait_for_selector("text=open the run", timeout=15000)
        b.close()


def test_new_site_files_are_complete_and_topic_clean():
    """The files of a new site build a working site of their own, with nothing of this repository's topic."""
    import subprocess
    import yaml as _yaml
    from launcher import template
    p = engine.check(engine.propose("visceral fat", lambda prompt: ANSWER, section_id="visceral-fat"),
                     lambda u: next(({"_embedded": {"terms": [v]}} for k, v in TERMS.items() if k in u), {"_embedded": {"terms": []}}))
    files = engine.site_files(p, template.local_files(), engine.local_reader(ROOT), "someone/visceral-fat",
                              "https://visceral-fat.pages.dev", "2026-12-01")
    with tempfile_dir() as t:
        for path, data in files.items():
            (t / path).parent.mkdir(parents=True, exist_ok=True)
            (t / path).write_bytes(data)
        r = subprocess.run([sys.executable, "site/build_site.py", "--out", str(t / "public")], cwd=t, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        admin = _yaml.safe_load((t / "public/admin/config.yml").read_text())
        assert admin["backend"]["repo"] == "someone/visceral-fat" and admin["site_url"] == "https://visceral-fat.pages.dev"
        assert [c["files"][0]["file"] for c in admin["collections"]] == ["topics/visceral-fat/records.json", "topics/visceral-fat/fields.yaml"]
        cfg = _yaml.safe_load((t / "topics/visceral-fat/kit.yaml").read_text())
        assert cfg["site"]["repo_url"] == "https://github.com/someone/visceral-fat" and cfg["site"]["contact_email"] == ""
        env = subprocess.run([sys.executable, "-m", "kgkit.hub", "env"], cwd=t, capture_output=True, text=True,
                             env={"PYTHONPATH": str(t), "PATH": "/usr/bin:/bin"})
        assert "topics/visceral-fat/kit.yaml" in env.stdout
        leaks = [p for p, d in files.items() if template.is_text(d) and b"tinnitus" in d.lower()
                 and not p.startswith("docs/") and p not in ("kgkit/extract.py", "kgkit/launch_check.py", "kgkit/summary_check.py",
                                                            "export_biolink.py", "site/build_site.py", "launcher/engine.py")]
        assert leaks == [], leaks


class tempfile_dir:
    def __enter__(self):
        import tempfile
        self.d = tempfile.TemporaryDirectory()
        return Path(self.d.name)

    def __exit__(self, *a):
        self.d.cleanup()
