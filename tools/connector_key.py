#!/usr/bin/env python3
"""Access keys for the hosted AI connector (/mcp/<key>).

  python3 tools/connector_key.py new      make a key: prints it once, stores only its SHA-256 hash
  python3 tools/connector_key.py list     the stored keys (hash start and date)
  python3 tools/connector_key.py remove <hash start>    switch a key off

Keys live in functions/_connector_keys.js as hashes; the change goes live with the next site build.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import secrets
import sys
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "functions" / "_connector_keys.js"
HEAD = ("// Access keys for the hosted AI connector (/mcp/<key>): SHA-256 hashes only, never the keys themselves.\n"
        "// Add one with `python3 tools/connector_key.py new`; remove a line to switch that key off. New sites start empty.\n")
ENTRY = re.compile(r'\{\s*"hash":\s*"([0-9a-f]{64})",\s*"added":\s*"([0-9-]+)"\s*\}')


def read() -> list[dict]:
    text = FILE.read_text(encoding="utf-8") if FILE.exists() else ""
    return [{"hash": h, "added": d} for h, d in ENTRY.findall(text)]


def write(keys: list[dict]) -> None:
    body = "".join(f"  {json.dumps(k)},\n" for k in keys)
    FILE.write_text(HEAD + "export default [\n" + body + "];\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "list"
    keys = read()
    if cmd == "new":
        key = "kg_" + secrets.token_urlsafe(32)
        keys.append({"hash": hashlib.sha256(key.encode()).hexdigest(), "added": dt.date.today().isoformat()})
        write(keys)
        print(key)
        return 0
    if cmd == "list":
        for k in keys:
            print(k["hash"][:12], k["added"])
        return 0
    if cmd == "remove" and len(argv) == 2 and len(argv[1]) >= 8:
        left = [k for k in keys if not k["hash"].startswith(argv[1])]
        if len(left) == len(keys):
            print("No such key", file=sys.stderr)
            return 1
        write(left)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
