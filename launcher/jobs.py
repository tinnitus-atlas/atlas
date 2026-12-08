"""Jobs the launcher runs on this computer on a schedule, for a site whose drafting model runs here (a model server on
this computer, for example LM Studio or Ollama). Nothing else is needed on the computer: no git, no command-line tools.

Nightly drafting, step by step:
1. Download the site's current files from GitHub (one archive, with the site's own key from the keychain).
2. For every switched-on section, draft finished entries for bare records with the site's own drafting code and the
   model on this computer (the same code and checks as the drafting on GitHub's servers).
3. Upload the drafts to a short-lived branch (drafts-upload/...); that push starts the site's Drafting workflow, which
   publishes them.
   The workflow opens (or extends) the review pull request as GitHub's automation account, exactly like the drafting
   on GitHub's servers, so the review steps and Ship it treat the drafts the same way. A person approves every draft.

With a checking model (--checker, another model family on the same model server) the job also runs the nightly summary
check here: the second model compares each published summary with its sources, and the results are sent with the
drafts (the site publishes them like the summary check on GitHub's servers).

Usage: python -m launcher.jobs drafting --repo owner/name --url http://localhost:1234/v1 --model NAME [--cap 20]
       [--checker NAME]
The status of the last run is kept in the app's folder (jobs/drafting-<owner>-<name>.json) for the launcher to show.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

from . import engine, store

UPLOAD_PREFIX = "drafts-upload/"


def slug(repo: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", repo.lower().replace("/", "-")).strip("-")


def status_file(repo: str) -> Path:
    d = store.app_dir() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"drafting-{slug(repo)}.json"


ONCE_A_DAY_HOURS = 20


def ran_recently(repo: str, now: dt.datetime | None = None) -> bool:
    """True when a run finished without error in the last 20 hours (the schedule tries hourly; one run a day)."""
    st = last_status(repo) or {}
    if st.get("error") or any(s.get("error") for s in st.get("sections", [])):
        return False
    try:
        t = dt.datetime.fromisoformat(st["time"])
    except (KeyError, ValueError):
        return False
    return ((now or dt.datetime.now(dt.timezone.utc)) - t).total_seconds() < ONCE_A_DAY_HOURS * 3600


def last_status(repo: str) -> dict | None:
    try:
        return json.loads(status_file(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def download(gh: engine.GitHub, dest: Path, fetch: Callable | None = None) -> Path:
    """The site's main branch as files in `dest` (GitHub's archive of the branch). Returns the folder with the files."""
    def _fetch(url: str) -> bytes:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {gh.token}", "User-Agent": "atlas-launcher",
                                                   "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    data = (fetch or _fetch)(f"https://api.github.com/repos/{gh.repo}/tarball/main")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        t.extractall(dest, filter="data")
    tops = [p for p in dest.iterdir() if p.is_dir()]
    if len(tops) != 1:
        raise engine.LauncherError("The site's files did not download as expected; try again later.")
    return tops[0]


def open_reviews(gh: engine.GitHub) -> list[str]:
    pulls = gh.request("GET", f"/repos/{gh.repo}/pulls?state=open&per_page=100") or []
    return [p.get("title", "") for p in pulls]


def upload(gh: engine.GitHub, branch: str, files: dict[str, bytes], message: str) -> None:
    """One commit with `files` on a new branch made from main."""
    from . import template
    main = gh.request("GET", f"/repos/{gh.repo}/git/ref/heads/main")
    if not main:
        raise engine.LauncherError("Could not read the site's main branch.")
    parent = main["object"]["sha"]
    tree = gh.request("GET", f"/repos/{gh.repo}/git/commits/{parent}")["tree"]["sha"]
    entries = []
    for path, data in sorted(files.items()):
        blob = gh.request("POST", f"/repos/{gh.repo}/git/blobs", {"content": template.b64(data), "encoding": "base64"})
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    new_tree = gh.request("POST", f"/repos/{gh.repo}/git/trees", {"base_tree": tree, "tree": entries})["sha"]
    commit = gh.request("POST", f"/repos/{gh.repo}/git/commits", {"message": message, "tree": new_tree, "parents": [parent]})
    gh.request("POST", f"/repos/{gh.repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})


def _env_of(snap: Path, sid: str, run: Callable) -> dict:
    r = run([sys.executable, "-m", "kgkit.hub", "env", "--id", sid], cwd=snap, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": str(snap)})
    out = {}
    for line in (r.stdout or "").splitlines():
        m = re.match(r"export (\w+)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip("'\"")
    return out


def drafting(repo: str, url: str, model: str, cap: int = 20, checker: str = "", key_name: str = "site_key",
             model_key_name: str = "drafter_key", *, gh: engine.GitHub | None = None,
             run: Callable = subprocess.run, fetch: Callable | None = None, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    day, stamp = now.strftime("%Y-%m-%d"), now.strftime("%Y%m%d-%H%M")
    gh = gh or engine.GitHub(repo, store.get_secret(key_name))
    result = {"time": now.isoformat(timespec="minutes"), "repo": repo, "sections": []}
    titles = open_reviews(gh)
    key = store.get_secret(model_key_name)
    env = {**os.environ, "DRAFTER_BASE_URL": url, "DRAFTER_MODEL": model, "DRAFTER_API_KEY": key}
    if checker:
        env.update(CHECKER_BASE_URL=url, CHECKER_MODEL=checker, CHECKER_API_KEY=key)
    with tempfile.TemporaryDirectory() as tmp:
        snap = download(gh, Path(tmp), fetch)
        ids = run([sys.executable, "-m", "kgkit.hub", "ids"], cwd=snap, capture_output=True, text=True,
                  env={**os.environ, "PYTHONPATH": str(snap)}).stdout.split() or [""]
        for sid in ids:
            sec = _env_of(snap, sid, run) if sid else {}
            tag, bs = sec.get("SECTION_TAG", ""), sec.get("BRANCH_SECTION", "")
            config, records = sec.get("CONFIG", "kit.yaml"), sec.get("RECORDS", "records/records.json")
            reports = sec.get("REPORTS", "reports")
            entry = {"id": sid or "main"}
            files: dict[str, bytes] = {}
            if checker:
                state = Path(records).parent / "summary_checks.json"
                before = (snap / state).read_bytes() if (snap / state).exists() else b""
                c = run([sys.executable, "-m", "kgkit.summary_check", "--config", config, "--records", records,
                         "--state", str(state), "--reports", reports], cwd=snap, capture_output=True, text=True,
                        env={**env, "PYTHONPATH": str(snap)})
                after = (snap / state).read_bytes() if (snap / state).exists() else b""
                entry["check"] = ((c.stdout or "").strip().splitlines() or ["Summary check: no result"])[-1]
                if c.returncode == 0 and after and after != before:
                    files[str(state)] = after
            busy = next((t for t in titles if t.startswith(f"Nightly proposals {tag}2")
                         or t.startswith(f"Nightly proposals {tag}drafts")), None)
            if busy:
                entry["note"] = f"waiting for your review: {busy}"
            else:
                r = run([sys.executable, "-m", "kgkit.draft", "--config", config, "--records", records, "--reports",
                         reports, "--cap", str(cap)], cwd=snap, capture_output=True, text=True,
                        env={**env, "PYTHONPATH": str(snap)})
                if r.returncode != 0:
                    entry["error"] = "drafting failed: " + ((r.stderr or r.stdout or "").strip().splitlines() or ["no detail"])[-1]
                else:
                    try:
                        count = int(json.loads((snap / reports / "proposals.json").read_text(encoding="utf-8")).get("count", 0))
                    except (OSError, ValueError):
                        count = 0
                    entry["drafts"] = count
                    if count:
                        files.update({f"{reports}/{n}": (snap / reports / n).read_bytes()
                                      for n in ("proposals.json", "proposals.md", "draft_run.md") if (snap / reports / n).exists()})
                        queue = Path(records).parent / "draft_queue.json"
                        if (snap / queue).exists():
                            files[str(queue)] = (snap / queue).read_bytes()
            if files:
                branch = f"{UPLOAD_PREFIX}{bs}{stamp}"
                upload(gh, branch, files, f"From this computer {day}: {entry.get('drafts', 0)} drafts"
                       + (", summary check results" if any(k.endswith("summary_checks.json") for k in files) else ""))
                # The push of this branch starts the site's Drafting workflow, which publishes it for review.
                entry["uploaded"] = branch
            result["sections"].append(entry)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="launcher.jobs")
    ap.add_argument("job", choices=["drafting"])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--cap", type=int, default=20)
    ap.add_argument("--checker", default="")
    ap.add_argument("--key", default="site_key", choices=["site_key", "github_key"],
                    help="which saved GitHub key to use: a new site's key, or the launcher's key for an existing site")
    ap.add_argument("--model-key", default="drafter_key", choices=["drafter_key", "model_key"])
    ap.add_argument("--now", action="store_true", help="run even if the job already ran in the last 20 hours")
    a = ap.parse_args(argv)
    if not a.now and ran_recently(a.repo):
        print("already ran in the last 20 hours")
        return 0
    try:
        res = drafting(a.repo, a.url, a.model, a.cap, a.checker, a.key, a.model_key)
    except Exception as exc:  # the launcher shows the reason; the schedule tries again the next night
        res = {"time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "repo": a.repo, "error": str(exc)}
    status_file(a.repo).write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res))
    return 1 if res.get("error") or any(s.get("error") for s in res.get("sections", [])) else 0


if __name__ == "__main__":
    sys.exit(main())
