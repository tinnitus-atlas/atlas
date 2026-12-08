"""Public repository hygiene: no tracked file contains a term from the maintainers' private list.

The list is never stored in the repository. It is read from the PRIVATE_TERMS environment variable (one term or
regular expression per line), set from a repository secret in the checks. A line starting with "text:" applies only
to non-data files (research data under records/, reports/ and topics/ may name places and people legitimately).
In the checks the list is required; locally the test is skipped when the variable is not set. Hits are reported by
file and line only, never by the matched text.
"""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATA = ("records/", "reports/", "topics/", "tests/fixtures/")


def load_terms():
    raw = os.environ.get("PRIVATE_TERMS", "")
    if not raw.strip():
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("PRIVATE_TERMS is not set: add the repository secret before running the checks")
        pytest.skip("PRIVATE_TERMS not set (local run)")
    every, text_only = [], []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        (text_only if line.startswith("text:") else every).append(re.compile(line.removeprefix("text:").strip(), re.I))
    return every, text_only


def tracked_files():
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True)
    names = out.stdout.splitlines() if out.returncode == 0 else [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if p.is_file()]
    return [n for n in names if not n.startswith(".git/")]


def test_no_private_terms_in_tracked_files():
    every, text_only = load_terms()
    hits = []
    for name in tracked_files():
        path = ROOT / name
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        pats = every + ([] if name.startswith(DATA) else text_only)
        for n, line in enumerate(text.splitlines(), 1):
            if any(p.search(line) for p in pats):
                hits.append(f"{name}:{n}")
    assert not hits, "private terms found at: " + ", ".join(hits[:50])


def test_no_private_terms_in_recent_commit_messages():
    every, text_only = load_terms()
    out = subprocess.run(["git", "-C", str(ROOT), "log", "-50", "--format=%H%x00%an%x00%ae%x00%B%x01"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        pytest.skip("no git history available")
    bad = []
    for rec in out.stdout.split("\x01"):
        if rec.strip() and any(p.search(rec) for p in every + text_only):
            bad.append(rec.strip().split("\x00", 1)[0][:8])
    assert not bad, "private terms in commits: " + ", ".join(bad)
