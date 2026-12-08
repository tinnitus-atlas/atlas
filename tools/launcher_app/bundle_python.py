#!/usr/bin/env python3
"""Put a private copy of Python inside "Atlas Launcher.app", so the person opening the app installs nothing.

For each Mac chip type (Apple silicon "arm64", Intel "x86_64") it downloads a self-contained Python build
(python-build-standalone, the builds the uv tool uses), checks it against the fingerprint (SHA-256) pinned below,
unpacks it into Contents/Resources/python-<chip>/, removes parts the launcher never uses (tests, the Tk desktop
toolkit, the IDLE editor, C headers), and adds the one library the engine needs (PyYAML, pure-Python part, from its
pinned release commit) and PyNaCl (compiled wheels, pinned version) for saving keys as GitHub secrets. Nothing is
fetched when the app is opened.

Usage: python3 tools/launcher_app/bundle_python.py --app "dist/Atlas Launcher.app" [--cache DIR] [--pyyaml DIR]
       --pyyaml takes an existing checkout of PyYAML at the pinned commit (otherwise it is cloned).
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

PBS_RELEASE = "20261124"
PY_VERSION = "3.13.18"
# Fingerprints from the release's SHA256SUMS file (checked 1 Dec 2026). A changed download fails the build.
BUILDS = {
    "arm64": ("aarch64-apple-darwin", "296f0903cccda15a5c9d3d8393cd2204718aeffd9b095a00f812d75c7b1c0967"),
    "x86_64": ("x86_64-apple-darwin", "bb16e167ec9e38368118ce3e43ba2c7852fea2cdba16e1852555a8997747f78a"),
}
# PyNaCl (owner approved 2 Dec 2026): encrypts a key with GitHub's public key for the repository before the launcher
# saves it as a GitHub secret. Compiled wheels from PyPI for each chip type, version pinned; pip checks each file
# against the fingerprint PyPI publishes, and every fingerprint is printed and written to BUNDLED for review.
PYNACL = "pynacl==1.6.2"
WHEEL_PLATFORM = {"arm64": "macosx_11_0_arm64", "x86_64": "macosx_10_13_x86_64"}
PYYAML_URL = "https://github.com/yaml/pyyaml"
PYYAML_TAG = "6.0.2"
PYYAML_COMMIT = "41309b0bcb4559edb1d691d47199035ef539d785"
# Parts of the standard library the launcher never uses (it runs a local web server and talks to web services).
PRUNE_LIB = ["test", "idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip", "lib2to3", "pydoc_data"]
PRUNE_TOP = ["include", "share"]


def build_url(chip: str) -> str:
    triple = BUILDS[chip][0]
    return (f"https://github.com/astral-sh/python-build-standalone/releases/download/{PBS_RELEASE}/"
            f"cpython-{PY_VERSION}%2B{PBS_RELEASE}-{triple}-install_only_stripped.tar.gz")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(chip: str, cache: Path) -> Path:
    """The verified archive for one chip type (downloaded once into the cache)."""
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / f"cpython-{PY_VERSION}-{PBS_RELEASE}-{BUILDS[chip][0]}.tar.gz"
    if not dest.exists() or sha256(dest) != BUILDS[chip][1]:
        print(f"downloading Python {PY_VERSION} for {chip}")
        tmp = dest.with_suffix(".part")
        with urllib.request.urlopen(build_url(chip), timeout=300) as r, tmp.open("wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(dest)
    got = sha256(dest)
    if got != BUILDS[chip][1]:
        raise SystemExit(f"Python download for {chip} does not match its pinned fingerprint ({got}); refusing to bundle it.")
    return dest


def unpack(archive: Path, target: Path) -> None:
    """Unpack the archive's python/ folder as `target`, refusing any entry that would land outside it."""
    staging = target.parent / (target.name + ".unpack")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as t:
        t.extractall(staging, filter="data")
    src = staging / "python"
    if not (src / "bin").is_dir():
        raise SystemExit(f"{archive.name}: no python/bin folder inside; not a python-build-standalone archive.")
    shutil.rmtree(target, ignore_errors=True)
    src.rename(target)
    shutil.rmtree(staging)


def stdlib(runtime: Path) -> Path:
    found = sorted(p for p in (runtime / "lib").glob("python3.*") if p.is_dir())
    if not found:
        raise SystemExit(f"{runtime}: no lib/python3.x folder")
    return found[0]


def prune(runtime: Path) -> None:
    lib = stdlib(runtime)
    for name in PRUNE_LIB:
        p = lib / name
        shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
    for name in PRUNE_TOP:
        shutil.rmtree(runtime / name, ignore_errors=True)
    for p in (runtime / "lib").iterdir():                                # the Tk toolkit's own libraries
        if p.name.startswith(("tcl", "tk", "itcl", "thread", "libtcl", "libtk")):
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    for p in list(lib.rglob("__pycache__")):
        shutil.rmtree(p, ignore_errors=True)


def pyyaml_source(given: str | None, cache: Path) -> Path:
    """A PyYAML checkout at the pinned commit."""
    src = Path(given) if given else cache / f"pyyaml-{PYYAML_TAG}"
    if not given and not (src / ".git").is_dir():
        shutil.rmtree(src, ignore_errors=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", PYYAML_TAG, PYYAML_URL, str(src)], check=True)
    head = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    if head != PYYAML_COMMIT:
        raise SystemExit(f"PyYAML checkout is at {head}, expected the pinned commit {PYYAML_COMMIT}; refusing to bundle it.")
    return src


def add_pyyaml(runtime: Path, src: Path) -> None:
    site = stdlib(runtime) / "site-packages"
    site.mkdir(exist_ok=True)
    shutil.rmtree(site / "yaml", ignore_errors=True)
    shutil.copytree(src / "lib" / "yaml", site / "yaml")
    shutil.copy2(src / "LICENSE", site / "yaml" / "LICENSE")


def add_pynacl(runtime: Path, chip: str, cache: Path, download=None) -> list[str]:
    """Unpack the PyNaCl wheels (and the ones it needs) for this chip into the bundled Python. Returns 'file sha256'
    lines for the record."""
    import zipfile
    dest = cache / f"wheels-{chip}"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    cmd = [sys.executable, "-m", "pip", "download", PYNACL, "--dest", str(dest), "--only-binary=:all:",
           "--platform", WHEEL_PLATFORM[chip], "--python-version", PY_VERSION.rsplit(".", 1)[0],
           "--implementation", "cp", "--no-cache-dir"]
    (download or (lambda c: subprocess.run(c, check=True)))(cmd)
    site = stdlib(runtime) / "site-packages"
    site.mkdir(exist_ok=True)
    lines = []
    for whl in sorted(dest.glob("*.whl")):
        lines.append(f"{whl.name} {sha256(whl)}")
        with zipfile.ZipFile(whl) as z:
            for name in z.namelist():
                if name.startswith("/") or ".." in Path(name).parts:
                    raise SystemExit(f"{whl.name}: unsafe path {name}")
            z.extractall(site)
    if not any(n.lower().startswith("pynacl") for n in lines):
        raise SystemExit(f"PyNaCl wheel for {chip} not downloaded")
    for line in lines:
        print(f"bundled wheel {chip}: {line}")
    return lines


def bundle(app: Path, cache: Path, pyyaml: str | None = None, chips=tuple(BUILDS), archives: dict | None = None,
           download=None) -> list[Path]:
    """Add python-<chip>/ to the app's Resources for each chip. `archives` (tests) maps a chip to a local archive."""
    res = app / "Contents" / "Resources"
    if not res.is_dir():
        raise SystemExit(f"{app}: not an app built by make_app.py (no Contents/Resources)")
    src = pyyaml_source(pyyaml, cache)
    made = []
    for chip in chips:
        archive = (archives or {}).get(chip) or fetch(chip, cache)
        target = res / f"python-{chip}"
        unpack(archive, target)
        prune(target)
        add_pyyaml(target, src)
        wheels = add_pynacl(target, chip, cache, download)
        (target / "BUNDLED").write_text(f"python-build-standalone {PBS_RELEASE}, CPython {PY_VERSION}, {chip}; "
                                        f"PyYAML {PYYAML_TAG} ({PYYAML_COMMIT[:12]})\n" + "\n".join(wheels) + "\n",
                                        encoding="utf-8")
        made.append(target)
        print(f"bundled {target}")
    return made


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--app", required=True)
    ap.add_argument("--cache", default=str(Path.home() / ".cache" / "atlas-launcher-python"))
    ap.add_argument("--pyyaml")
    a = ap.parse_args(argv)
    bundle(Path(a.app), Path(a.cache), a.pyyaml)
    return 0


if __name__ == "__main__":
    sys.exit(main())
