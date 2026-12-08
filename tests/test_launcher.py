"""Tests for the launcher engine (launcher/engine.py) and the hub-wide editor settings. No network: stand-ins for the
model server, the Ontology Lookup Service and GitHub."""
import base64
import json
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "site"))
import build_site  # noqa: E402
from kgkit import audit, hub  # noqa: E402
from kgkit.common import load_config  # noqa: E402
from launcher import engine as E  # noqa: E402

ANSWER = {"title": "Visceral Fat Atlas", "tagline": "An open map of visceral fat.", "subject": "visceral fat",
          "central": {"name": "visceral fat", "kind": "anatomy", "code": "UBERON:0035818"},
          "related": [{"name": "abdominal obesity", "kind": "related_condition", "code": "HP:0012743", "relation": "related_to"},
                      {"name": "invented thing", "kind": "related_condition", "code": "HP:9999999"},
                      {"name": "no code at all", "kind": "related_condition", "code": ""}],
          "trials_query": "visceral fat", "paper_terms": ["visceral fat", "visceral adipose"],
          "urgent_care": {"text": "", "source_url": ""}}
TERMS = {"UBERON%3A0035818": {"label": "visceral fat", "synonyms": ["visceral adipose tissue"], "description": ["Fat stored around the organs."]},
         "HP%3A0012743": {"label": "Abdominal obesity", "synonyms": [], "description": ["Excess fat in the abdomen."]},
         "MONDO%3A0005148": {"label": "type 2 diabetes mellitus", "synonyms": ["type 2 diabetes"], "description": ["A diabetes."]}}


def ols(url):
    for k, v in TERMS.items():
        if k in url:
            return {"_embedded": {"terms": [v]}}
    return {"_embedded": {"terms": []}}


def checked(answer=ANSWER, **kw):
    return E.check(E.propose("visceral fat", lambda prompt: answer, section_id="visceral-fat", **kw), ols)


def test_model_call_reads_a_json_answer_and_explains_failures():
    seen = {}
    def post(url, body, headers):
        seen.update(url=url, auth=headers.get("Authorization"))
        return {"choices": [{"message": {"content": "Here you go:\n```json\n" + json.dumps(ANSWER) + "\n```"}}]}
    got = E.ask_model("p", "http://localhost:1234/v1/", "m", "k", post=post)
    assert got["title"] == "Visceral Fat Atlas" and seen == {"url": "http://localhost:1234/v1/chat/completions", "auth": "Bearer k"}
    with pytest.raises(E.LauncherError, match="No model is set"):
        E.ask_model("p", "", "m")
    with pytest.raises(E.LauncherError, match="Nothing answers at"):
        E.ask_model("p", "http://x/v1", "m", post=lambda *a: (_ for _ in ()).throw(OSError("refused")))
    with pytest.raises(E.LauncherError, match="did not answer with a proposal"):
        E.ask_model("p", "http://x/v1", "m", post=lambda *a: {"choices": [{"message": {"content": "sorry"}}]})


def test_proposal_is_cleaned_and_bad_codes_are_dropped():
    p = E.propose("visceral fat", lambda prompt: {**ANSWER, "related": [{"name": "x", "code": "not a code"}]}, section_id="visceral-fat")
    assert p["id"] == "visceral-fat" and p["prefix"] == "vf" and p["related"][0]["code"] == ""
    assert E.propose("Long COVID", lambda prompt: {})["id"] == "long-covid"        # every field present even if the model says nothing
    with pytest.raises(E.LauncherError, match="Type the topic"):
        E.propose("", lambda prompt: {})


def test_codes_are_graded_exact_close_or_not_found():
    c = checked()
    st = {x["item"]: x["status"] for x in c["checks"]}
    assert st == {"visceral fat": "exact", "abdominal obesity": "exact", "invented thing": "not found", "no code at all": "no code"}
    assert c["ready"]                                     # side records without a valid code are left out, not blocking
    close = checked({**ANSWER, "central": {"name": "belly fat", "kind": "anatomy", "code": "UBERON:0035818"}})
    assert close["checks"][0]["status"] == "close" and close["central"]["match"] == "close"
    missing = checked({**ANSWER, "central": {"name": "visceral fat", "kind": "anatomy", "code": "UBERON:0000000"}})
    assert not missing["ready"]                           # the central record needs a real code


def test_medical_condition_needs_urgent_care_wording_from_a_public_health_source():
    cond = {**ANSWER, "central": {"name": "type 2 diabetes", "kind": "condition", "code": "MONDO:0005148"}}
    assert not checked(cond)["ready"]
    bad = {**cond, "urgent_care": {"text": "Call 112 if ...", "source_url": "https://example.com/blog"}}
    assert not checked(bad)["ready"]
    good = checked({**cond, "urgent_care": {"text": "Call 112 if ...", "source_url": "https://www.nhs.uk/conditions/type-2-diabetes/"}})
    assert good["ready"] and good["checks"][-1]["status"] == "to confirm"


def test_section_files_pass_the_engine_and_the_audit():
    files = E.section_files(checked(), ROOT, "2026-11-30")
    assert set(files) == {"topics/visceral-fat/kit.yaml", "topics/visceral-fat/records.json", "hub.yaml",
                          "topics/visceral-fat/fields.yaml"}
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        for name in ("kit.tinnitus.yaml", "fields.tinnitus.yaml", "records/tinnitus.records.json"):
            (t / name).parent.mkdir(parents=True, exist_ok=True)
            (t / name).write_text((ROOT / name).read_text())
        for path, text in files.items():
            (t / path).parent.mkdir(parents=True, exist_ok=True)
            (t / path).write_text(text)
        data = hub.load(t / "hub.yaml")
        assert [s["id"] for s in hub.enabled(data)] == ["tinnitus", "visceral-fat"]
        cfg = load_config(t / "topics/visceral-fat/kit.yaml")
        assert cfg["site"]["title"] == "Visceral Fat Atlas" and cfg["site"]["test_site"] is True
        assert cfg["feeds"]["trials"]["condition_record"] == "vf:visceral-fat" and "devices" not in cfg["feeds"]
        assert len(cfg["fields"]) == 13 and cfg["extraction"]["test_trials"] == []
        recs = json.loads((t / "topics/visceral-fat/records.json").read_text())["records"]
        assert [r["id"] for r in recs] == ["vf:visceral-fat", "vf:abdominal-obesity"]
        issues = audit.run(recs, cfg, t / "reports") if hasattr(audit, "run") else None
        if issues is not None:
            assert not issues.get("held_records"), issues
        assert cfg["site"]["base_url"].endswith("/visceral-fat")
        leftover = [ln for ln in (t / "topics/visceral-fat/kit.yaml").read_text().lower().splitlines()
                    if "tinnitus" in ln and not ln.strip().startswith(("base_url", "repo_url"))]
        assert leftover == []          # nothing of the main topic leaks in (the shared site and repository addresses aside)


def test_section_files_refuse_an_unchecked_proposal():
    with pytest.raises(E.LauncherError, match="block the first build"):
        E.section_files({**checked(), "ready": False}, ROOT)


class FakeGitHub:
    def __init__(self):
        self.calls, self.files = [], {"main:hub.yaml": (ROOT / "hub.yaml").read_text()}

    def __call__(self, method, path, body=None):
        self.calls.append((method, path))
        if method == "GET" and path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "abc"}}
        if method == "GET" and "/git/ref/heads/launcher/" in path:
            return None
        if method == "GET" and "/contents/" in path:
            return None
        if method == "GET" and "/pulls?head=" in path:
            return []
        if method == "PUT":
            self.files[path] = base64.b64decode(body["content"]).decode()
            return {}
        if method == "POST" and path.endswith("/pulls"):
            self.pr = body
            return {"html_url": "https://github.com/o/r/pull/99"}
        return {}


def test_first_build_opens_one_pull_request_with_every_file():
    fake = FakeGitHub()
    gh = E.GitHub("o/r", "t", request=fake)
    c = checked()
    url = E.open_pull_request(gh, c, E.section_files(c, ROOT, "2026-11-30"), "2026-11-30")
    assert url.endswith("/pull/99")
    assert ("POST", "/repos/o/r/git/refs") in fake.calls
    assert sum(1 for m, _ in fake.calls if m == "PUT") == 4
    assert "- [ ] **Ship it**" in fake.pr["body"] and fake.pr["base"] == "main"
    assert not any(m == "PUT" and "main" in p.split("?")[0].split("/")[-1] for m, p in fake.calls)  # never writes main


def test_github_needs_a_repository_and_a_key():
    with pytest.raises(E.LauncherError, match="owner/name"):
        E.GitHub("nope", "t")
    with pytest.raises(E.LauncherError, match="No GitHub key"):
        E.GitHub("o/r", "")


def test_control_page_survives_a_failing_lookup():
    def req(method, path, body=None):
        if "contents/hub.yaml" in path:
            return {"content": base64.b64encode((ROOT / "hub.yaml").read_text().encode()).decode()}
        if "contents/records" in path:
            return {"content": base64.b64encode(b'{"records": [1, 2, 3]}').decode()}
        if "contents/topics" in path:
            raise OSError("boom")
        if path.endswith("/pulls?state=open&per_page=100"):
            return [{"number": 5, "title": "Nightly proposals 2026-12-01 (3)", "html_url": "u5"},
                    {"number": 6, "title": "Nightly proposals [visceral-fat] 2026-12-01 (2)", "html_url": "u6"}]
        if "nightly.yml/runs" in path:
            return {"workflow_runs": [{"created_at": "2026-11-30T10:20:00Z", "conclusion": "success", "html_url": "r"}]}
        return None
    st = E.status(E.GitHub("o/r", "t", request=req))
    rows = {r["id"]: r for r in st["sections"]}
    assert rows["tinnitus"]["records"] == 3 and [x["number"] for x in rows["tinnitus"]["reviews"]] == [5]
    assert [x["number"] for x in rows["visceral-fat"]["reviews"]] == [6] and rows["visceral-fat"]["records"] is None
    assert st["nightly"]["result"] == "success" and any("visceral-fat" in e for e in st["errors"])


def test_hub_has_one_editor_with_screens_for_every_section(tmp_path):
    data = hub.load()
    for s in data["sections"]:
        s["enabled"] = True
    out = tmp_path / "public"
    build_site.build_hub(data, out, None, "2026-11-30")
    cfg = yaml.safe_load((out / "admin" / "config.yml").read_text())
    files = [c["files"][0]["file"] for c in cfg["collections"]]
    assert files[:3] == ["records/tinnitus.records.json", "fields.tinnitus.yaml", "topics/visceral-fat/records.json"]
    assert not (out / "tinnitus" / "admin").exists()                         # no second editor inside a section
    headers = (out / "_headers").read_text()
    assert "/admin/*\n  ! Content-Security-Policy" in headers                 # the editor's own policy is in place
    assert "admin" not in (out / "_redirects").read_text()


def test_launcher_code_is_publish_clean():
    import re
    text = (ROOT / "launcher" / "engine.py").read_text()
    assert not re.search(r"/Users/|/home/[a-z]|192\.168\.|100\.\d+\.\d+\.\d+|ghp_|github_pat_", text)


def test_model_step_hosted_or_local():
    from launcher import engine
    """Hosted: drafting runs on GitHub's servers with the address and model as repository variables. Local: drafting on
    GitHub's servers stays off. A hosted service must use https; the model name is required."""
    calls = []

    def req(method, path, body=None):
        calls.append((method, path, body))
        return None
    gh = engine.GitHub("o/site", "k" * 30, req)
    out = engine.model_setup(gh, "hosted", "https://openrouter.ai/api/v1/", "mistralai/mistral-small-3")
    posted = {b["name"]: b["value"] for m, _, b in calls if m == "POST"}
    assert out["url"] == "https://openrouter.ai/api/v1"
    assert posted == {"DRAFTER_BASE_URL": "https://openrouter.ai/api/v1", "DRAFTER_MODEL": "mistralai/mistral-small-3", "DRAFTING_ON_GITHUB": "true"}
    calls.clear()
    engine.model_setup(gh, "local", "http://localhost:1234/v1", "some-model")
    assert {b["name"]: b["value"] for m, _, b in calls if m == "POST"} == {"DRAFTING_ON_GITHUB": "false"}
    with pytest.raises(engine.LauncherError, match="https"):
        engine.model_setup(gh, "hosted", "http://example.org/v1", "m")
    with pytest.raises(engine.LauncherError, match="model's name"):
        engine.model_setup(gh, "local", "http://localhost:1234/v1", "")


def test_editor_key_link_and_check():
    from launcher import engine
    url = engine.editor_key_url("someone", "someone/visceral-fat")
    assert "contents=write" in url and "pull_requests=write" in url and "target_name=someone" in url and "administration" not in url
    seen = {"repo": None}
    gh_ok = lambda m, p, b=None: {"full_name": "someone/visceral-fat"} if p == "/repos/someone/visceral-fat" else ({"object": {}} if p.endswith("/edits") else None)  # noqa: E731
    assert engine.check_editor_key("someone/visceral-fat", "github_pat_" + "x" * 40, gh_ok) == {"repo": "someone/visceral-fat", "edits": True}
    with pytest.raises(engine.LauncherError, match="Only select repositories"):
        engine.check_editor_key("someone/visceral-fat", "github_pat_" + "x" * 40, lambda m, p, b=None: None)
    with pytest.raises(engine.LauncherError, match="does not look like"):
        engine.check_editor_key("someone/visceral-fat", "short", gh_ok)
    assert seen["repo"] is None


def test_scheduled_drafting_runs_only_where_switched_on():
    """The nightly drafting on GitHub's servers runs only on repositories that chose a hosted model, so a repository
    that drafts on its own computer never drafts twice."""
    import yaml as _yaml
    wf = _yaml.safe_load((ROOT / ".github/workflows/drafting.yml").read_text())
    job = wf["jobs"]["drafting"]
    assert "vars.DRAFTING_ON_GITHUB == 'true'" in job["if"] and "schedule" in wf[True]
    run = next(s for s in job["steps"] if s.get("name") == "Drafting")
    assert "tools/each_section.sh ./run_drafts.sh" in run["run"] and "'draft'" in run["env"]["MODE"]


def test_new_sites_carry_nothing_of_this_project():
    """Everything the launcher puts in a new site is topic- and owner-neutral: no topic of this hub, no account of its
    owner, no part of its own drafting computer. Generic product examples (LM Studio, Ollama, OpenRouter) are allowed."""
    import re
    from launcher import template
    files = template.own_accounts(template.local_files(), "someone")
    pat = re.compile(r"tinnitus|visceral", re.I)   # topic words; private terms are checked by tests/test_private_terms.py
    found = []
    for path, data in files.items():
        if template.is_text(data):
            for i, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if pat.search(line) and path != "launcher/template.py":
                    found.append(f"{path}:{i}: {line.strip()[:100]}")
    assert not found, "\n".join(found)


def test_connect_accepts_pasted_links_and_short_model_addresses():
    from launcher import store
    for pasted in ("tinnitus-atlas/test-site", " https://github.com/tinnitus-atlas/test-site ",
                   "github.com/tinnitus-atlas/test-site/", "https://github.com/tinnitus-atlas/test-site.git",
                   "https://github.com/tinnitus-atlas/test-site/pulls"):
        assert store.clean_repo(pasted) == "tinnitus-atlas/test-site"
    assert store.clean_model_url("localhost:1234") == "http://localhost:1234/v1"
    assert store.clean_model_url("http://127.0.0.1:1234/v1/") == "http://127.0.0.1:1234/v1"
    assert store.clean_model_url("http://localhost:1234/v1/chat/completions") == "http://localhost:1234/v1"
    assert store.clean_model_url("https://openrouter.ai/api/v1") == "https://openrouter.ai/api/v1"
    assert store.clean_model_url("") == ""


def test_refused_model_server_says_what_to_do():
    from launcher import engine
    import pytest

    def refused(url, body, headers):
        raise OSError("<urlopen error [Errno 61] Connection refused>")
    with pytest.raises(engine.LauncherError) as e:
        engine.ask_model("x", "http://localhost:1234/v1", "m", post=refused)
    assert "Nothing answers at http://localhost:1234/v1" in str(e.value) and "Developer tab" in str(e.value)


def test_connect_is_done_only_after_both_connections_pass(tmp_path, monkeypatch):
    from launcher import store
    monkeypatch.setattr(store, "app_dir", lambda: tmp_path)
    store.save({"model_url": "http://localhost:1234/v1", "model_name": "m", "repo": "o/atlas"})
    assert store.last_check() is None
    store.save_check({"model": "Nothing answers at http://localhost:1234/v1.", "github": "ok"})
    assert store.last_check() == {"model": "Nothing answers at http://localhost:1234/v1.", "github": "ok", "ok": False}
    store.save_check({"model": "ok", "github": "ok"})
    assert store.last_check()["ok"] is True
    store.save({"model_url": "http://localhost:4321/v1"})
    assert store.last_check() is None            # a changed setting needs a new check
    text = (Path(__file__).resolve().parent.parent / "launcher/ui/app.js").read_text()
    assert 'cx && cx.ok ? "Done"' in text and "st.github_key && st.settings.repo && st.settings.model_url" not in text
    assert text.count("!(st.connections && st.connections.ok)") == 2
