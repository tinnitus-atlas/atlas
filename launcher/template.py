"""The template a new standalone site starts from: this repository's engine (checks, site builder, editor, workflows,
launcher) without any topic's content, plus the files generated for the new topic.

Content that never goes into a new site: records, reports, topic settings, the hub file, tests (they test this
repository's own topic), working notes and documents written about this repository's own topic.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]

EXCLUDE_PREFIXES = ("records/", "reports/", "topics/", "tests/", "examples/",
                    ".pipeline/", ".git/", ".github/workflows/tests.yml", "public/", "exports/", ".cache/", "dist/",
                    "tools/launcher_app/")
EXCLUDE_FILES = {"hub.yaml", "README.md", "docs/maxo-term-requests.md",
                 "functions/_connector_keys.js"}   # this site's connector keys; new sites start with none
EXCLUDE_SUFFIXES = (".pyc",)
EXCLUDE_PARTS = ("__pycache__", ".pytest_cache")
# Topic files of this repository's own main section: listed in its hub.yaml, never copied.


def topic_paths(hub: dict) -> set[str]:
    out = set()
    for s in hub.get("sections") or []:
        out.update({str(s.get("config") or ""), str(s.get("records") or "")})
    return {p for p in out if p}


def keep(path: str, topic_files: set[str], fields_files: set[str]) -> bool:
    if path in EXCLUDE_FILES or path in topic_files or path in fields_files:
        return False
    if path.startswith(EXCLUDE_PREFIXES) or path.endswith(EXCLUDE_SUFFIXES):
        return False
    return not any(part in EXCLUDE_PARTS for part in path.split("/"))


def local_files(root: Path = ROOT) -> dict[str, bytes]:
    """Engine files from a local copy of this repository."""
    import yaml
    hub = yaml.safe_load((root / "hub.yaml").read_text(encoding="utf-8")) if (root / "hub.yaml").exists() else {}
    topics = topic_paths(hub)
    fields = set()
    for s in hub.get("sections") or []:
        try:
            cfg = yaml.safe_load((root / s["config"]).read_text(encoding="utf-8")) or {}
        except OSError:
            continue
        if cfg.get("fields_file"):
            fields.add(str(Path(s["config"]).parent / cfg["fields_file"]).removeprefix("./"))
    out: dict[str, bytes] = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".pytest_cache", "node_modules")]
        for name in files:
            full = Path(dirpath) / name
            rel = str(full.relative_to(root)).replace(os.sep, "/")
            if keep(rel, topics, fields):
                out[rel] = full.read_bytes()
    return out


TESTS_WORKFLOW = """# Builds the website on every change, so a broken change never reaches the site.
name: Tests
on:
  push:
  pull_request:
permissions:
  contents: read
jobs:
  tests:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
      - run: python3 site/build_site.py --out public
"""


def readme(p: dict, repo: str, site_url: str) -> str:
    return (f"# {p['title']}\n\n{p['tagline']}\n\n"
            f"An open, cited knowledge base that checks itself every night. Site: {site_url}\n\n"
            "- `topics/" + p["id"] + "/`: the topic's settings (`kit.yaml`), evidence fields (`fields.yaml`) and records.\n"
            "- `hub.yaml`: the sections of this site. Add more with the launcher (`python3 -m launcher.server`).\n"
            "- Edit records in the browser at `/admin/`; every change is published through a pull request.\n"
            "- Nightly checks, drafts and reviews run in GitHub Actions (`.github/workflows/`).\n\n"
            f"Repository: https://github.com/{repo}\n")


def hub_file(p: dict, site_url: str) -> str:
    return ("# Hub: one site, one section per topic. Read by kgkit/hub.py and site/build_site.py.\n"
            f"title: {p['title']!r}\ntagline: {p['tagline']!r}\nbase_url: {site_url}\nlegacy_root: {p['id']}\n"
            f"sections:\n  - id: {p['id']}\n    config: topics/{p['id']}/kit.yaml\n"
            f"    records: topics/{p['id']}/records.json\n    enabled: true\n")


def new_site_files(p: dict, engine_files: dict[str, bytes], section_files: dict[str, str], repo: str,
                   site_url: str) -> dict[str, bytes]:
    """Everything the new repository's first commit holds: the engine, the topic's files, its hub file, README and
    the site-build check."""
    files = dict(engine_files)
    for path, text in section_files.items():
        if path != "hub.yaml":
            files[path] = text.encode("utf-8")
    files["hub.yaml"] = hub_file(p, site_url).encode("utf-8")
    files["README.md"] = readme(p, repo, site_url).encode("utf-8")
    files[".github/workflows/tests.yml"] = TESTS_WORKFLOW.encode("utf-8")
    files["functions/_connector_keys.js"] = (
        "// Access keys for the hosted AI connector (/mcp/<key>): SHA-256 hashes only, never the keys themselves.\n"
        "// Add one with `python3 tools/connector_key.py new`; remove a line to switch that key off. New sites start empty.\n"
        "export default [\n];\n").encode("utf-8")
    return own_accounts(files, repo.split("/")[0])


# The engine's fallback account names (used only when the repository variables REVIEW_OWNER and REVIEW_BOT are not
# set) are this source repository's own; a new site gets its own owner and GitHub's automation account instead.
SOURCE_OWNER, SOURCE_BOT = os.environ.get("ATLAS_SOURCE_OWNER", ""), os.environ.get("ATLAS_SOURCE_BOT", "")


def own_accounts(files: dict[str, bytes], owner: str) -> dict[str, bytes]:
    out = {}
    for path, data in files.items():
        if SOURCE_OWNER and is_text(data) and SOURCE_OWNER.encode() in data:
            text = data.decode("utf-8").replace(SOURCE_BOT, "github-actions[bot]").replace(SOURCE_OWNER, owner)
            data = text.encode("utf-8")
        out[path] = data
    return out


def is_text(data: bytes) -> bool:
    try:
        data.decode("utf-8")
        return b"\x00" not in data
    except UnicodeDecodeError:
        return False


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def describe(files: dict[str, bytes]) -> dict:
    return {"files": len(files), "bytes": sum(len(v) for v in files.values()),
            "folders": sorted({f.split("/")[0] for f in files if "/" in f})}


Reader = Callable[[str], bytes]
