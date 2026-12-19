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

# Detectors that need no list: they catch whole kinds of private material, whatever the words.
GENERIC = {
    "personal email address": re.compile(r"[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com|noreply\.github\.com|anthropic\.com|example\.(?:com|org|net|invalid)|[a-z0-9-]+\.example\b)[A-Za-z0-9-]+\.[A-Za-z0-9.-]*[a-z]{2,}"),
    "computer name on a local network": re.compile(r"\b[A-Za-z0-9-]+\.local\b"),
    "home folder path": re.compile(r"/Users/(?!runner\b|<)[A-Za-z0-9._-]+|/home/(?!runner\b|<)[a-z][A-Za-z0-9._-]+"),
    "private network address": re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"),
    "link to a private chat or session": re.compile(r"claude\.ai/(?:code|chat|artifact|project)/|chatgpt\.com/(?:c|share)/"),
    "conversation transcript": re.compile(r"^(?:Human|Assistant|User|AI):\s", re.M),
}
GENERIC_SKIP = ("tests/test_private_terms.py",)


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


def test_no_private_material_of_any_kind():
    """Runs without the list: e-mail addresses, local computer names, home folders, private network addresses,
    chat links and transcripts never belong in a public repository. Research data is exempt only from the e-mail rule
    (published papers list corresponding authors)."""
    hits = []
    for name in tracked_files():
        if name in GENERIC_SKIP:
            continue
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for kind, pat in GENERIC.items():
            if kind == "personal email address" and name.startswith(DATA):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if pat.search(line):
                    hits.append(f"{name}:{n} ({kind})")
    assert not hits, "private material found at: " + ", ".join(hits[:50])


def test_no_private_terms_in_recent_commit_messages():
    every, text_only = load_terms()
    out = subprocess.run(["git", "-C", str(ROOT), "log", "-50", "--format=%H%x00%an%x00%ae%x00%B%x00%cn%x00%ce%x01"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        pytest.skip("no git history available")
    # On pull requests GitHub tests a temporary merge commit ("Merge <sha> into <sha>") whose author is the account
    # that opened the pull request. That commit never reaches main (pull requests are merged by rebase), so only its
    # message is checked; every real commit is checked in full.
    on_pr = os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    temp_merge = re.compile(r"^Merge [0-9a-f]{40} into [0-9a-f]{40}\s*$")
    bad = []
    for n, rec in enumerate(r for r in out.stdout.split("\x01") if r.strip()):
        sha, name, email, body = (rec.strip().split("\x00") + ["", "", ""])[:4]
        # The committer counts too: merging a pull request by hand on GitHub records the merging account as committer.
        checked = body if (n == 0 and on_pr and temp_merge.match(body.strip())) else rec
        if any(p.search(checked) for p in every + text_only):
            bad.append(sha[:8])
    assert not bad, "private terms in commits: " + ", ".join(bad)
