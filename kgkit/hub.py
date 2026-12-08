"""Hub: one site with one section per topic. Reads hub.yaml at the repository root.

Each section has its own settings file and records file; the engine code is shared. A section with
`enabled: false` is kept in the list but not built or run (for example a topic still being set up).

hub.yaml:
  title: <hub name>
  tagline: <one line>
  base_url: <site address, no trailing slash>
  legacy_root: <section id whose old single-site addresses redirect into its section>
  sections:
    - { id: <lower-case-id>, config: <settings file>, records: <records file>, enabled: true }
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .common import KitError

ROOT = Path(__file__).resolve().parents[1]
HUB_FILE = ROOT / "hub.yaml"
DEFAULT = {"config": "kit.yaml", "records": "records/records.json"}   # only when there is no hub.yaml


def load(path: str | Path | None = None) -> dict:
    p = Path(path) if path else HUB_FILE
    if not p.exists():
        raise KitError(f"Hub file not found: {p}")
    hub = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    base = p.resolve().parent
    seen = set()
    sections = []
    for i, s in enumerate(hub.get("sections") or [], 1):
        sid = str(s.get("id") or "")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", sid):
            raise KitError(f"hub section {i}: id '{sid}' must be lower-case letters, digits and dashes")
        if sid in seen:
            raise KitError(f"hub section id '{sid}' appears twice")
        if sid in {"assets", "api", "hub", "context"}:
            raise KitError(f"hub section id '{sid}' is reserved")
        seen.add(sid)
        for key in ("config", "records"):
            if not s.get(key):
                raise KitError(f"hub section '{sid}': {key} is missing")
        sections.append({"id": sid, "config": base / s["config"], "records": base / s["records"],
                         "enabled": bool(s.get("enabled", True))})
    if not sections:
        raise KitError("hub file lists no sections")
    dirs = [s["records"].resolve().parent for s in sections]
    if len(set(dirs)) != len(dirs):
        raise KitError("each hub section needs its own records folder (review pull requests are checked by folder)")
    legacy = hub.get("legacy_root")
    if legacy and legacy not in seen:
        raise KitError(f"hub legacy_root '{legacy}' is not a section id")
    return {"title": hub.get("title") or "Atlas", "tagline": hub.get("tagline") or "",
            "base_url": (hub.get("base_url") or "").rstrip("/"), "legacy_root": legacy, "sections": sections, "path": p}


def enabled(hub: dict) -> list[dict]:
    return [s for s in hub["sections"] if s["enabled"]]


def default_paths(root: str | Path | None = None) -> tuple[str, str]:
    """Settings and records of the hub's main section (legacy_root, else the first enabled one), relative to
    the repository root. Falls back to the original single-topic paths when there is no hub file."""
    base = Path(root) if root else ROOT
    p = base / "hub.yaml"
    if not p.exists():
        return DEFAULT["config"], DEFAULT["records"]
    hub = load(p)
    pick = next((s for s in hub["sections"] if s["id"] == hub["legacy_root"]), None) or enabled(hub)[0]
    return (str(pick["config"].relative_to(base.resolve())), str(pick["records"].relative_to(base.resolve())))


# ---------------------------------------------------------------------------
# Jobs per section. The main section (legacy_root) keeps the single-topic names exactly, so nothing about the existing
# topic changes: reports in reports/, branches like proposals/<date>, titles like "Nightly proposals <date> (n)".
# Every other section gets its own: reports/<id>/, exports/<id>/, branches proposals/<id>/<date>, and titles tagged
# "Nightly proposals [<id>] <date> (n)". Pull requests are matched to their section by that tag only.

REVIEW_PREFIX = "Nightly proposals"
_TAG = re.compile(r"^[A-Za-z][A-Za-z ]*? \[([a-z0-9][a-z0-9-]*)\] ")
# Files a review pull request may change inside its section's records folder: data, never settings or code.
DATA_SUFFIXES = (".json", ".jsonl")


def _info(sec: dict | None, legacy: bool, base: Path) -> dict:
    if sec is None:
        return {"id": None, "legacy": True, "tag": "", "branch": "", "reports": "reports", "exports": "exports",
                "config": DEFAULT["config"], "records": DEFAULT["records"], "records_dir": "records"}
    rel = lambda p: str(Path(p).resolve().relative_to(base.resolve()))  # noqa: E731
    config, records = rel(sec["config"]), rel(sec["records"])
    sid = sec["id"]
    top = Path(records).parts[0] if Path(records).parts else ""
    if not legacy and (len(Path(records).parts) < 2 or top in ("records", "reports", "exports", "site", ".github")):
        raise KitError(f"hub section '{sid}': its records must sit in a folder of their own (for example topics/{sid}/)")
    return {"id": sid, "legacy": legacy, "tag": "" if legacy else f"[{sid}] ", "branch": "" if legacy else f"{sid}/",
            "reports": "reports" if legacy else f"reports/{sid}", "exports": "exports" if legacy else f"exports/{sid}",
            "config": config, "records": records, "records_dir": str(Path(records).parent)}


def _main_id(hub: dict) -> str:
    return hub["legacy_root"] or enabled(hub)[0]["id"]


def section(sid: str | None = None, root: str | Path | None = None) -> dict:
    """Job settings of one section (default: the main one). Without a hub file: the original single-topic names."""
    base = Path(root) if root else ROOT
    p = base / "hub.yaml"
    if not p.exists():
        if sid:
            raise KitError("no hub file, so there are no sections")
        return _info(None, True, base)
    hub = load(p)
    main_id = _main_id(hub)
    sid = sid or main_id
    sec = next((s for s in hub["sections"] if s["id"] == sid), None)
    if sec is None:
        raise KitError(f"hub has no section '{sid}'")
    return _info(sec, sid == main_id, base)


def section_for(config: str | Path, root: str | Path | None = None) -> dict:
    """The section whose settings file is `config`. A settings file the hub does not list counts as the main
    section, so single-topic use and older command lines keep working."""
    base = Path(root) if root else ROOT
    p = base / "hub.yaml"
    if not p.exists():
        return _info(None, True, base)
    hub = load(p)
    want = Path(config).resolve()
    sec = next((s for s in hub["sections"] if Path(s["config"]).resolve() == want), None)
    return section(sec["id"] if sec else None, base)


def title_section(title: str) -> str | None:
    """Section id tagged in a pull request title ("Nightly proposals [<id>] ..."), or None when untagged (main)."""
    m = _TAG.match(title or "")
    return m.group(1) if m else None


def owns_title(title: str, sec: dict) -> bool:
    """True when a job pull request title belongs to this section."""
    return title_section(title) == (None if sec["legacy"] else sec["id"])


def section_for_title(title: str, root: str | Path | None = None) -> dict:
    """The section a pull request belongs to, from its title tag. An unknown tag raises KitError (fails closed)."""
    return section(title_section(title), root)


def review_file_allowed(path: str, sec: dict) -> bool:
    """May a review pull request of this section change `path`? The main section keeps the original rule (anything
    under reports/ or records/). Other sections: their own reports folder, and data files (.json, .jsonl) in their
    records folder, never the settings file, code or anything else."""
    path = path or ""
    if ".." in Path(path).parts or path.startswith("/"):
        return False
    if sec["legacy"]:
        return path.split("/", 1)[0] in ("reports", "records")
    if path.startswith(sec["reports"] + "/"):
        return True
    return (path.startswith(sec["records_dir"] + "/") and "/" not in path[len(sec["records_dir"]) + 1:]
            and path.endswith(DATA_SUFFIXES) and path != sec["config"])


def other_records(config: str | Path, root: str | Path | None = None) -> dict:
    """Records files of every other hub section (on or off), for the shared-code check: {section id: path}."""
    base = Path(root) if root else ROOT
    p = base / "hub.yaml"
    if not p.exists():
        return {}
    me = section_for(config, base)["id"]
    return {s["id"]: s["records"] for s in load(p)["sections"] if s["id"] != me}


def _shell(info: dict) -> str:
    import shlex
    pairs = {"SECTION_ID": info["id"] or "", "SECTION_TAG": info["tag"], "BRANCH_SECTION": info["branch"],
             "CONFIG": info["config"], "RECORDS": info["records"], "RECORDS_DIR": info["records_dir"],
             "REPORTS": info["reports"], "OUT": info["exports"], "SECTION_MAIN": "1" if info["legacy"] else "0"}
    return "\n".join(f"export {k}={shlex.quote(v)}" for k, v in pairs.items())


def main(argv: list[str] | None = None) -> int:
    """Command line for the job scripts:
      python3 -m kgkit.hub ids                 enabled section ids, main section first, one per line
      python3 -m kgkit.hub env [--id ID]       shell exports for one section's job (default: the main section)
      python3 -m kgkit.hub for-title TITLE     shell exports for the section a pull request title belongs to
      python3 -m kgkit.hub disallowed TITLE    reads file paths (one per line) and prints those a review of that
                                               section may not change
    Add --root DIR to read another copy's hub.yaml. Exit 2 on a bad hub file or an unknown section."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="kgkit.hub")
    ap.add_argument("command", choices=["ids", "env", "for-title", "disallowed"])
    ap.add_argument("title", nargs="?")
    ap.add_argument("--id")
    ap.add_argument("--root")
    args = ap.parse_args(argv)
    try:
        if args.command == "ids":
            base = Path(args.root) if args.root else ROOT
            if not (base / "hub.yaml").exists():
                print("main")
                return 0
            hub = load(base / "hub.yaml")
            main_id = _main_id(hub)
            ids = [s["id"] for s in enabled(hub)]
            print("\n".join(sorted(ids, key=lambda i: i != main_id)))
        elif args.command == "env":
            print(_shell(section(None if args.id in (None, "", "main") else args.id, args.root)))
        elif args.command == "for-title":
            print(_shell(section_for_title(args.title or "", args.root)))
        else:
            sec = section_for_title(args.title or "", args.root)
            bad = [ln.strip() for ln in sys.stdin if ln.strip() and not review_file_allowed(ln.strip(), sec)]
            if bad:
                print("\n".join(bad))
    except KitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
