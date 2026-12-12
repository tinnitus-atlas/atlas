"""The launcher's local web app: a small standard-library server on 127.0.0.1 that serves the screens (ui/) and runs
the engine's actions one at a time in a background thread.

Run: python3 -m launcher.server [--port 8765]   then open the address it prints.
Safety: listens on this computer only; every API call must carry the per-launch token written into the page, and
the Host header must be 127.0.0.1 or localhost (so other web pages cannot drive it). Keys never reach the page.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import secrets
import subprocess
import urllib.parse
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from kgkit.common import Http

from . import engine, store

VERSION = "0.5.5"
UI = Path(__file__).resolve().parent / "ui"
TOKEN = secrets.token_urlsafe(24)
CONTROL = secrets.token_urlsafe(24)    # for the app's starter only; written to control.json in the app's folder
LOG: list[str] = []
TASK = {"id": 0, "name": "", "state": "idle", "result": None, "error": ""}
LOCK = threading.Lock()
PROPOSAL: dict = {}
SITE: dict = {}        # the new standalone site being set up: repo, project, address, steps done
WIZARD = {"proc": None, "url": ""}


def log(msg: str) -> None:
    LOG.append(f"{dt.datetime.now().strftime('%H:%M:%S')} {msg}")
    del LOG[:-300]


def github() -> engine.GitHub:
    s = store.load()
    return engine.GitHub(s["repo"], store.get_secret("github_key"))


def model_call(prompt: str) -> dict:
    s = store.load()
    return engine.ask_model(prompt, s["model_url"], s["model_name"], store.get_secret("model_key"))


# ---- actions (all input arrives with the request) ------------------------------------------------------------------

def act_status(_: dict) -> dict:
    s = store.load()
    out = {"version": VERSION, "settings": s, "github_key": bool(store.get_secret("github_key")),
           "model_key": bool(store.get_secret("model_key")), "site_key": bool(store.get_secret("site_key")),
           "site_key_url": engine.site_key_url(), "model_places": engine.MODEL_PLACES,
           "editor_key_url": engine.editor_key_url((SITE.get("repo") or "/").split("/")[0], SITE.get("repo", "")),
           "secret_name": engine.DRAFTER_SECRET, "job_time": "%02d:%02d" % engine.JOB_TIME,
           "local_status": _local_status(),
           "hub_job": _hub_job(s),
           "secret_page": engine.secret_page(SITE["repo"]) if SITE.get("repo") else "", "proposal": PROPOSAL or None, "site": SITE or None,
           "hosting": engine.hosting_steps(SITE["repo"], SITE["project"]) if SITE.get("repo") else None,
           "wizard": WIZARD["url"] or None, "control": None, "errors": [],
           "connections": store.last_check(s)}
    if s["repo"] and out["github_key"]:
        try:
            out["control"] = engine.status(github())
        except Exception as exc:  # noqa: BLE001 - the page shows the reason instead of going blank
            out["errors"].append(str(exc))
    return out


def act_settings(body: dict) -> dict:
    store.save({k: body[k] for k in store.PLAIN if k in body})
    for name in ("github_key", "model_key"):
        if body.get(name):
            store.set_secret(name, body[name])
    log("Settings saved.")
    return act_status({})


def act_check_connections(_: dict) -> dict:
    res = {"model": "", "github": ""}
    try:
        engine.ask_model('Answer with {"ok": true} and nothing else.', **_model_kwargs())
        res["model"] = "ok"
    except engine.LauncherError as exc:
        res["model"] = str(exc)
    try:
        gh = github()
        res["github"] = "ok" if gh.get("") else "The repository was not found with this key."
    except engine.LauncherError as exc:
        res["github"] = str(exc)
    log(f"Connections checked: model {res['model'][:40]}, GitHub {res['github'][:40]}.")
    store.save_check(res)
    return res


def _model_kwargs() -> dict:
    s = store.load()
    return {"base_url": s["model_url"], "model": s["model_name"], "api_key": store.get_secret("model_key")}


def act_propose(body: dict) -> dict:
    global PROPOSAL
    log(f"Asking the model for a proposal: {body.get('topic', '')}")
    PROPOSAL = engine.propose(body.get("topic", ""), model_call, body.get("code", ""), body.get("section_id", ""))
    PROPOSAL = engine.check(PROPOSAL, Http().get_json)
    log("Proposal ready; codes checked.")
    return PROPOSAL


def act_check(body: dict) -> dict:
    global PROPOSAL
    edited = engine.clean_proposal(body.get("proposal") or {}, body.get("proposal", {}).get("subject") or "topic",
                                   section_id=(body.get("proposal") or {}).get("id", ""))
    PROPOSAL = engine.check(edited, Http().get_json)
    log("Codes checked again after edits.")
    return PROPOSAL


def act_build(_: dict) -> dict:
    if not PROPOSAL or not PROPOSAL.get("ready"):
        raise engine.LauncherError("Run step 1 first: the proposal is missing or still has blocking checks.")
    gh = github()
    files = engine.section_files(PROPOSAL, lambda path: gh.file(path))
    log(f"Opening the pull request with {len(files)} files.")
    url = engine.open_pull_request(gh, PROPOSAL, files)
    log(f"Pull request ready: {url}")
    return {"url": url, "files": sorted(files)}


def site_github() -> engine.GitHub:
    key = store.get_secret("site_key")
    if not key:
        raise engine.LauncherError("Paste the key for the new site first (step 2).")
    return engine.GitHub(SITE.get("repo", ""), key)


def act_site_key(body: dict) -> dict:
    key = (body.get("key") or "").strip()
    if len(key) < 20 or any(c.isspace() for c in key):
        raise engine.LauncherError("That does not look like a GitHub key. Copy the whole key and paste it again.")
    login = engine.account(engine.GitHub("", key))
    store.set_secret("site_key", key)
    SITE["login"] = login
    log(f"Key for the new site accepted (account {login}).")
    return {"login": login}


def act_site_github(body: dict) -> dict:
    """Step 2: create the repository and fill it with the engine and the topic, in one commit."""
    from . import template
    if not PROPOSAL or not PROPOSAL.get("ready"):
        raise engine.LauncherError("Finish step 1 first: the proposal is missing or still has blocking checks.")
    name = (body.get("name") or PROPOSAL["id"]).strip()
    owner = (body.get("owner") or "").strip()
    gh = site_github()
    repo = engine.create_repository(gh, owner, name, bool(body.get("private", True)), PROPOSAL["tagline"])
    gh.repo = repo
    project = engine.slug(name) or PROPOSAL["id"]
    site_url = f"https://{project}.pages.dev"
    log(f"Repository ready: {repo}. Copying the engine and the topic.")
    files = engine.site_files(PROPOSAL, template.local_files(), engine.local_reader(template.ROOT), repo, site_url)
    engine.push_files(gh, files, f"Start {PROPOSAL['title']} (made by the Atlas launcher)")
    engine.allow_automation(gh, SITE.get("login") or engine.account(gh))
    engine.ensure_branch(gh, "edits")                  # where the editor saves its changes
    SITE.update(repo=repo, project=project, address=site_url, github=True)
    log(f"{len(files)} files added; automation allowed to open review pull requests.")
    return dict(SITE)


def act_site_live(_: dict) -> dict:
    if not SITE.get("address"):
        raise engine.LauncherError("Finish step 2 first.")
    SITE["live"] = engine.site_live(SITE["address"])
    log(f"Site address {'answers' if SITE['live'] else 'does not answer yet'}: {SITE['address']}")
    return dict(SITE)


def _site_gh() -> engine.GitHub:
    gh = site_github()
    gh.repo = SITE.get("repo", "")
    if not gh.repo:
        raise engine.LauncherError("Finish step 2 first.")
    return gh


def _hub_job(s: dict) -> dict | None:
    if not s.get("repo"):
        return None
    from . import jobs
    return {"installed": (launch_agents_dir() / f"{engine.job_label(s['repo'])}.plist").exists(),
            "last": jobs.last_status(s["repo"])}


def _local_status() -> dict | None:
    if not SITE.get("repo"):
        return None
    from . import jobs
    return jobs.last_status(SITE["repo"])


def act_site_editor_key(body: dict) -> dict:
    """Step 4: the editor's own key. Makes sure the edits branch exists, then checks the pasted key opens the site's
    repository. The key is not kept: it is pasted again at the editor's sign-in page."""
    gh = _site_gh()
    if engine.ensure_branch(gh, "edits"):
        log("Created the edits branch (where the editor saves).")
    res = engine.check_editor_key(gh.repo, body.get("key") or "")
    SITE["editor"] = bool(res["edits"])
    log(f"Editor key opens {gh.repo}; edits branch {'ready' if res['edits'] else 'missing'}.")
    return dict(SITE)


def act_site_model(body: dict) -> dict:
    """Step 5: test the drafting model from this computer, then record it on the site's repository. A hosted model's
    key is used for the test only (the owner saves it as a repository secret on GitHub's page). A model on this
    computer: its key, if it needs one, goes to the keychain for the nightly job on this computer."""
    where = body.get("where") or ""
    url, name = engine.check_model_settings(where, body.get("url") or "", body.get("model") or "")
    key = (body.get("key") or "").strip()
    engine.ask_model('Answer with {"ok": true} and nothing else.', url, name, key)
    log(f"Model answers ({'hosted service' if where == 'hosted' else 'this computer'}).")
    checker = engine.check_checker(name, body.get("checker") or "")
    if checker:
        engine.ask_model('Answer with {"ok": true} and nothing else.', url, checker, key)
        log("Checking model answers.")
    SITE["model"] = {**engine.model_setup(_site_gh(), where, url, name, checker), "tested": True}
    if where == "hosted":
        # The key goes to GitHub encrypted, from here; GitHub's secret page stays as the fallback.
        if key and engine.save_secret(_site_gh(), engine.DRAFTER_SECRET, key):
            log("Model key saved on GitHub (encrypted).")
        SITE["model"]["secret"] = engine.secret_saved(_site_gh())
    elif key:
        store.set_secret("drafter_key", key)
    log("Drafting model recorded on the repository.")
    return dict(SITE)


def launch_agents_dir() -> Path:
    return Path(os.environ.get("LAUNCHER_LAUNCH_AGENTS") or Path.home() / "Library" / "LaunchAgents")


def act_site_local_job(_: dict) -> dict:
    """Model on this computer: install the nightly drafting job on this computer (a macOS launch agent that runs the
    app's starter in job mode at 03:37)."""
    m = SITE.get("model") or {}
    if m.get("where") != "local":
        raise engine.LauncherError("The job on this computer is for a model on this computer (step 5).")
    _install_job(SITE["repo"], m["url"], m["model"], m.get("checker", ""), [])
    label = engine.job_label(SITE["repo"])
    SITE["local_job"] = True
    log(f"Nightly drafting job installed on this computer ({label}).")
    return dict(SITE)


def _install_job(repo: str, url: str, model: str, checker: str, extra: list[str]) -> Path:
    app = os.environ.get("ATLAS_APP_PATH", "")
    start = str(Path(app) / "Contents" / "MacOS" / "start") if app else ""
    if not start or not (Path(start).exists() or os.environ.get("LAUNCHER_NO_LAUNCHCTL")):
        raise engine.LauncherError("Open the launcher from the Atlas Launcher app to set up the job on this computer.")
    from . import jobs
    label = engine.job_label(repo)
    d = launch_agents_dir()
    d.mkdir(parents=True, exist_ok=True)
    plist = d / f"{label}.plist"
    log_path = str(jobs.status_file(repo).with_suffix(".log"))
    plist.write_bytes(engine.local_job_plist(start, repo, url, model, log_path, checker=checker, extra=extra))
    if not os.environ.get("LAUNCHER_NO_LAUNCHCTL"):
        dom = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", dom, str(plist)], capture_output=True, timeout=30)
        r = subprocess.run(["launchctl", "bootstrap", dom, str(plist)], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise engine.LauncherError("macOS did not accept the nightly job: " + (r.stderr.strip() or "no reason given"))
    return plist


HUB_JOB_ARGS = ["--key", "github_key", "--model-key", "model_key"]


def act_hub_local_job(body: dict) -> dict:
    """This site (Connect screen): install the nightly drafting job on this computer with the saved model and key."""
    s = store.load()
    if not s.get("repo") or not store.get_secret("github_key"):
        raise engine.LauncherError("Save the repository and the GitHub key first (Save and check).")
    url, name = engine.check_model_settings("local" if urllib.parse.urlparse(s.get("model_url", "")).hostname in
                                            ("localhost", "127.0.0.1") else "hosted", s.get("model_url", ""),
                                            s.get("model_name", ""))
    checker = engine.check_checker(name, body.get("checker") or "")
    _install_job(s["repo"], url, name, checker, HUB_JOB_ARGS)
    log(f"Nightly drafting job installed on this computer for {s['repo']}.")
    return act_status({})


def act_hub_local_run(body: dict) -> dict:
    s = store.load()
    if not s.get("repo"):
        raise engine.LauncherError("Save the repository first.")
    checker = (body.get("checker") or "").strip()
    subprocess.Popen([sys.executable, "-m", "launcher.jobs", "drafting", "--repo", s["repo"], "--url", s["model_url"],
                      "--model", s["model_name"], "--now"] + HUB_JOB_ARGS + (["--checker", checker] if checker else []),
                     cwd=str(Path(__file__).resolve().parents[1]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    log("Drafting job started on this computer.")
    return act_status({})


def act_site_local_run(_: dict) -> dict:
    """Run the drafting job on this computer now (in the background); its result shows under step 5."""
    m = SITE.get("model") or {}
    if m.get("where") != "local":
        raise engine.LauncherError("Running here is for a model on this computer (step 5).")
    subprocess.Popen([sys.executable, "-m", "launcher.jobs", "drafting", "--repo", SITE["repo"], "--url", m["url"],
                      "--model", m["model"], "--now"] + (["--checker", m["checker"]] if m.get("checker") else []), cwd=str(Path(__file__).resolve().parents[1]),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    SITE["local_started"] = True
    log("Drafting job started on this computer.")
    return dict(SITE)


def act_site_model_secret(_: dict) -> dict:
    if not SITE.get("model"):
        raise engine.LauncherError("Test the model first.")
    SITE["model"]["secret"] = engine.secret_saved(_site_gh())
    log(f"Model key on GitHub: {'saved' if SITE['model']['secret'] else 'not found' if SITE['model']['secret'] is False else 'could not check'}.")
    return dict(SITE)


def act_site_draft_now(_: dict) -> dict:
    m = SITE.get("model") or {}
    if m.get("where") != "hosted":
        raise engine.LauncherError("Drafting on GitHub's servers needs a hosted model (step 5).")
    if m.get("secret") is False:
        raise engine.LauncherError(f"Save the model key on GitHub first (name {engine.DRAFTER_SECRET}).")
    engine.draft_now(_site_gh())
    SITE["drafted"] = True
    log("Drafting run started on GitHub's servers.")
    return dict(SITE)


def act_site_approvals(_: dict) -> dict:
    """Step 4: start the Ship it setup (its own small page) for the new repository."""
    import subprocess
    import sys
    if not SITE.get("repo"):
        raise engine.LauncherError("Finish step 2 first.")
    if WIZARD["proc"] is None or WIZARD["proc"].poll() is not None:
        port = free_port(8766)
        WIZARD["proc"] = subprocess.Popen([sys.executable, "-m", "tools.launcher.setup_wizard.server", "--repo", SITE["repo"],
                                           "--port", str(port), "--no-browser"], cwd=str(Path(__file__).resolve().parents[1]))
        WIZARD["url"] = f"http://127.0.0.1:{port}/"
    log(f"Ship it setup page: {WIZARD['url']}")
    return {"url": WIZARD["url"]}


def act_site_first_run(_: dict) -> dict:
    gh = site_github()
    gh.repo = SITE.get("repo", "")
    if not gh.repo:
        raise engine.LauncherError("Finish step 2 first.")
    engine.start_first_run(gh)
    SITE["first_run"] = True
    log("First nightly run started.")
    return dict(SITE)


def act_site_run_status(_: dict) -> dict:
    gh = site_github()
    gh.repo = SITE.get("repo", "")
    SITE["run"] = engine.last_run(gh)
    return dict(SITE)


ACTIONS = {"settings": act_settings, "check-connections": act_check_connections, "propose": act_propose,
           "check": act_check, "build": act_build, "site-key": act_site_key, "site-github": act_site_github,
           "site-live": act_site_live, "site-approvals": act_site_approvals, "site-first-run": act_site_first_run,
           "site-run-status": act_site_run_status, "site-editor-key": act_site_editor_key, "site-model": act_site_model,
           "site-model-secret": act_site_model_secret, "site-draft-now": act_site_draft_now,
           "site-local-job": act_site_local_job, "site-local-run": act_site_local_run,
           "hub-local-job": act_hub_local_job, "hub-local-run": act_hub_local_run}
SYNC = {"status": act_status}


def run_task(name: str, body: dict) -> None:
    try:
        result = ACTIONS[name](body)
        with LOCK:
            TASK.update(state="done", result=result, error="")
    except engine.LauncherError as exc:
        log(f"Stopped: {exc}")
        with LOCK:
            TASK.update(state="failed", result=None, error=str(exc))
    except Exception as exc:  # noqa: BLE001 - shown on the page with the log
        log("Unexpected error: " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
        with LOCK:
            TASK.update(state="failed", result=None, error=f"Something went wrong ({exc}). See the log below.")


class Handler(BaseHTTPRequestHandler):
    server_version = "AtlasLauncher"

    def log_message(self, *a):  # quiet console
        pass

    def _send(self, code: int, body, ctype: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if not ctype.startswith("image") else ""))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
                                                    "img-src 'self' data:; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):  # noqa: N802
        try:
            if not self._allowed():
                return self._send(403, {"error": "Open the launcher from this computer's own address."})
            path = self.path.split("?")[0]
            if path == "/ping":
                return self._send(200, f"atlas-launcher {VERSION} {Path(__file__).resolve().parent}", "text/plain")
            if path in ("/", "/index.html"):
                html = (UI / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
                return self._send(200, html, "text/html")
            if path in ("/app.js", "/console.css"):
                ctype = "text/javascript" if path.endswith(".js") else "text/css"
                return self._send(200, (UI / path.lstrip("/")).read_text(encoding="utf-8"), ctype)
            if self.headers.get("X-Launcher-Token") != TOKEN:
                return self._send(403, {"error": "Reload the page: the launcher was restarted."})
            if path == "/api/status":
                return self._send(200, act_status({}))
            if path == "/api/task":
                with LOCK:
                    return self._send(200, dict(TASK))
            if path == "/api/log":
                return self._send(200, {"lines": LOG[-80:]})
            return self._send(404, {"error": "Not found"})
        except Exception as exc:  # noqa: BLE001 - always answer
            return self._send(500, {"error": str(exc)})

    def do_POST(self):  # noqa: N802
        try:
            if not self._allowed() or (self.headers.get("X-Launcher-Token") != TOKEN and self.path != "/api/quit"):
                return self._send(403, {"error": "Reload the page: the launcher was restarted."})
            if self.path == "/api/quit":
                # Used by the app's starter to replace an older running version: needs the control token written to
                # the app's own folder (readable only by this account), not the page's token.
                if self.headers.get("X-Control-Token") != CONTROL:
                    return self._send(403, {"error": "not allowed"})
                self._send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return None
            name = self.path.split("?")[0].removeprefix("/api/")
            if name not in ACTIONS:
                return self._send(404, {"error": "Unknown action"})
            length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
            body = json.loads(self.rfile.read(length) or b"{}")
            with LOCK:
                if TASK["state"] == "running":
                    return self._send(409, {"error": f"Still working on: {TASK['name']}. Wait for it to finish."})
                TASK.update(id=TASK["id"] + 1, name=name, state="running", result=None, error="")
                task_id = TASK["id"]
            threading.Thread(target=run_task, args=(name, body), daemon=True).start()
            return self._send(202, {"task": task_id})
        except Exception as exc:  # noqa: BLE001
            return self._send(500, {"error": str(exc)})


def free_port(start: int, tries: int = 30) -> int:
    """The first port from `start` that nothing on this computer listens on (another app may hold the usual one)."""
    import socket
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # as the server itself binds: a just-closed port counts as free
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:   # all taken: let the system pick one
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Atlas launcher: add a section to the hub")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--any-port", action="store_true", help="if the port is taken, use the next free one")
    args = ap.parse_args(argv)
    port = free_port(args.port) if args.any_port else args.port
    if port != args.port:
        print(f"Port {args.port} is used by another program on this computer: using {port}", flush=True)
    for attempt in range(10):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            if not args.any_port or attempt == 9:
                raise
            port = free_port(port + 1)       # taken between the check and the start: take the next free one
    ctl = store.app_dir() / "control.json"
    ctl.write_text(json.dumps({"port": port, "version": VERSION, "token": CONTROL}), encoding="utf-8")
    ctl.chmod(0o600)
    print(f"Atlas launcher {VERSION}: open http://127.0.0.1:{port}/", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
