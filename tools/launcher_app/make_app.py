#!/usr/bin/env python3
"""Build "Atlas Launcher.app" (a double-click Mac app) and a zip of it, from this repository, on any computer.

The app holds the launcher, the engine a new site starts from, and the base settings new topics are made from.
Its starter (Contents/MacOS/start) uses the app's own Python (added by bundle_python.py; otherwise Python 3.10 or
newer on the Mac), keeps the engine in ~/Library/Application Support/Atlas Launcher, reuses a launcher that is already running at the same version,
replaces an older one, and opens the launcher in the browser.

Usage: python3 tools/launcher_app/make_app.py [--out dist]
"""
from __future__ import annotations

import argparse
import io
import plistlib
import stat
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from launcher import server, template  # noqa: E402

APP = "Atlas Launcher"
BUNDLE_ID = "org.atlas.launcher"
HERE = Path(__file__).resolve().parent


def engine_files() -> dict[str, bytes]:
    """The engine a new site starts from, plus the base settings (main section's settings and evidence fields) that
    new topics are made from. No records, reports or tests."""
    import yaml
    files = template.local_files(ROOT)
    hub = yaml.safe_load((ROOT / "hub.yaml").read_text(encoding="utf-8"))
    main = next(s for s in hub["sections"] if s["id"] == hub.get("legacy_root"))
    cfg = yaml.safe_load((ROOT / main["config"]).read_text(encoding="utf-8"))
    base = {"hub.yaml": (ROOT / "hub.yaml").read_bytes(), main["config"]: (ROOT / main["config"]).read_bytes()}
    if cfg.get("fields_file"):
        fp = str(Path(main["config"]).parent / cfg["fields_file"]).removeprefix("./")
        base[fp] = (ROOT / fp).read_bytes()
    files.update(base)
    for p in [p for p in files if p.startswith("tools/launcher_app/")]:
        files.pop(p)
    import re
    # The engine inside the app always carries the app's own version (the starter checks they match).
    files["launcher/server.py"] = re.sub(rb'VERSION = "[^"]*"', f'VERSION = "{server.VERSION}"'.encode(),
                                         files["launcher/server.py"], count=1)
    return files


def icon_png(size: int) -> bytes:
    """The app icon: the launcher's mark (an arrow rising from a line) on a rounded square, Console's blue."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = int(size * 0.22)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=(0, 78, 133, 255))
    w = max(2, int(size * 0.08))
    cx = size // 2
    d.line([(int(size * 0.28), int(size * 0.24)), (int(size * 0.72), int(size * 0.24))], fill="white", width=w)
    d.line([(cx, int(size * 0.78)), (cx, int(size * 0.38))], fill="white", width=w)
    d.line([(int(size * 0.33), int(size * 0.55)), (cx, int(size * 0.36)), (int(size * 0.67), int(size * 0.55))], fill="white",
           width=w, joint="curve")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def icns() -> bytes:
    """Draw the icon file (needs Pillow). Run once when the mark changes and commit tools/launcher_app/icon.icns."""
    from PIL import Image
    img = Image.open(io.BytesIO(icon_png(1024)))
    buf = io.BytesIO()
    img.save(buf, "ICNS")
    return buf.getvalue()


def info_plist() -> bytes:
    return plistlib.dumps({
        "CFBundleName": APP, "CFBundleDisplayName": APP, "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleVersion": server.VERSION, "CFBundleShortVersionString": server.VERSION,
        "CFBundleExecutable": "start", "CFBundleIconFile": "icon", "CFBundlePackageType": "APPL",
        "LSMinimumSystemVersion": "11.0", "LSUIElement": True, "NSHighResolutionCapable": True})


def build(out: Path) -> Path:
    """Write the .app folder and the zip (with the starter's run permission kept). Returns the zip's path."""
    out.mkdir(parents=True, exist_ok=True)
    entries: dict[str, tuple[bytes, bool]] = {
        f"{APP}.app/Contents/Info.plist": (info_plist(), False),
        f"{APP}.app/Contents/MacOS/start": ((HERE / "start.sh").read_text(encoding="utf-8")
                                           .replace("__VERSION__", server.VERSION).encode("utf-8"), True),
        f"{APP}.app/Contents/Resources/icon.icns": ((HERE / "icon.icns").read_bytes(), False),   # drawn by icns()
    }
    for path, data in engine_files().items():
        entries[f"{APP}.app/Contents/Resources/engine/{path}"] = (data, path.endswith(".sh"))
    app_dir = out / f"{APP}.app"
    for rel, (data, exe) in entries.items():
        f = out / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        if exe:
            f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    zpath = out / f"Atlas-Launcher-{server.VERSION}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, (data, exe) in sorted(entries.items()):
            info = zipfile.ZipInfo(rel, date_time=(2026, 12, 1, 0, 0, 0))
            info.external_attr = ((0o755 if exe else 0o644) | stat.S_IFREG) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    print(f"Built {app_dir} and {zpath} ({len(entries)} files)")
    return zpath


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "dist"))
    build(Path(ap.parse_args(argv).out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
