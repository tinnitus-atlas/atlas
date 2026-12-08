#!/usr/bin/env python3
"""Before opening a pull request: find open pull requests that would conflict with the current branch.

Overlapping pull requests conflict once one of them merges, and fixing the conflict voids the owner's Ship it tick.
Build on top of the open pull request instead, or put both changes in one.

Usage: python3 tools/pr_overlap.py [--base main]   (needs gh signed in; run inside the repository)
Exit codes: 0 no overlap; 1 overlap found; 2 could not check.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys


def run(args: list[str]) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="main")
    args = ap.parse_args(argv)
    try:
        mine = set(run(["git", "diff", "--name-only", f"origin/{args.base}...HEAD"]).split())
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip()
        prs = json.loads(run(["gh", "api", "repos/{owner}/{repo}/pulls?state=open&per_page=100"]))
    except (subprocess.CalledProcessError, ValueError) as exc:
        print(f"could not check: {exc}", file=sys.stderr)
        return 2
    clashes = []
    for pr in prs:
        if pr["head"]["ref"] == branch:
            continue
        files = {f["filename"] for f in json.loads(run(["gh", "api", f"repos/{{owner}}/{{repo}}/pulls/{pr['number']}/files?per_page=100"]))}
        both = sorted(mine & files)
        if not both:
            continue
        ref = f"refs/remotes/origin/{pr['head']['ref']}"
        subprocess.run(["git", "fetch", "-q", "--depth=50", "origin", f"+refs/heads/{pr['head']['ref']}:{ref}"], capture_output=True)
        clean = subprocess.run(["git", "merge-tree", "--write-tree", "HEAD", ref], capture_output=True).returncode == 0
        if clean:
            print(f"#{pr['number']} {pr['title']}: same files ({', '.join(both)}) but merges cleanly")
        else:
            clashes.append((pr["number"], pr["title"], both))
    for n, title, both in clashes:
        print(f"CONFLICT #{n} {title}: {', '.join(both)}")
    if not clashes:
        print("no conflict with open pull requests")
    return 1 if clashes else 0


if __name__ == "__main__":
    sys.exit(main())
