"""Pull request relay: trusted facts about a pull request event, without pull_request_target.

GitHub no longer starts pull_request_target workflows in public repositories unless an Actions policy allows them
(enforced from 2 December 2026). The relay workflow (.github/workflows/pr-relay.yml) is a plain pull_request
workflow that does nothing and holds no secrets. Ship it, Review sync and Backfill start when it finishes
(workflow_run, always main's own code) and read everything they rely on from GitHub itself, never from the relay:

- who caused the event: the run's triggering actor, set by GitHub;
- which pull request and which commit: the run's pull request list and head commit, set by GitHub;
- title, branch, author, state and merge status: read fresh from the pull requests API.

A run from a fork, a run for anything other than one pull request, or a run of another workflow gives no facts.
The relay's own code can be changed by a pull request, but nothing it does or prints is ever read.

Command line (used by the workflows): `python3 -m kgkit.relay` with GITHUB_EVENT_PATH, GITHUB_REPOSITORY and
GH_TOKEN (read access is enough) writes the facts to GITHUB_OUTPUT, plus ok=true when there are any.
Standard library only, so it runs before any package is installed.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.request

RELAY = "Pull request relay"
API = "https://api.github.com"
SHA = re.compile(r"[0-9a-f]{40}")


def _call(method: str, path: str, token: str, body: dict | None = None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "pr-relay"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path.split('?')[0]} failed: HTTP {e.code}") from None


def run_facts(run: dict, repo: str) -> tuple[int, str, str] | None:
    """(pull request number, triggering actor, head commit) from a finished relay run, or None. GitHub sets every
    field read here; a fork's run, or a run naming no single pull request, gives nothing."""
    if run.get("name") != RELAY or run.get("event") != "pull_request":
        return None
    if (run.get("head_repository") or {}).get("full_name") != repo:
        return None
    actor = (run.get("triggering_actor") or {}).get("login") or ""
    numbers = {p.get("number") for p in run.get("pull_requests") or [] if isinstance(p.get("number"), int)}
    sha = run.get("head_sha") or ""
    if not actor or len(numbers) != 1 or not SHA.fullmatch(sha):
        return None
    return numbers.pop(), actor, sha


def facts(run: dict, repo: str, token: str, call=_call) -> dict | None:
    """Everything the workflows use about the relayed event, read from GitHub; None when the run gives nothing."""
    base = run_facts(run, repo)
    if not base:
        return None
    number, actor, sha = base
    pr = call("GET", f"/repos/{repo}/pulls/{number}", token)
    if ((pr.get("head") or {}).get("repo") or {}).get("full_name") != repo:
        return None
    return {"number": str(number), "sender": actor, "head_sha": sha, "title": pr.get("title") or "",
            "head_ref": (pr.get("head") or {}).get("ref") or "", "author": (pr.get("user") or {}).get("login") or "",
            "state": pr.get("state") or "", "merged": "true" if pr.get("merged") else "false"}


def write_outputs(found: dict | None, out) -> None:
    """GitHub step outputs; each value in a random-delimiter block, so no title can add an output of its own."""
    if not found:
        out.write("ok=false\n")
        return
    out.write("ok=true\n")
    for key, value in found.items():
        mark = f"EOF_{secrets.token_hex(8)}"
        out.write(f"{key}<<{mark}\n{value.replace(chr(13), ' ').replace(chr(10), ' ')}\n{mark}\n")


def main() -> int:
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"]))
    found = facts(event.get("workflow_run") or {}, os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        write_outputs(found, out)
    print(f"Relayed pull request #{found['number']} by {found['sender']}" if found else "Nothing to relay.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
