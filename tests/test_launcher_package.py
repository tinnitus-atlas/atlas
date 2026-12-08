"""The double-click app: built from the repository, then its starter run like a user opening it: first start,
opening it again (reuses the running launcher), and a newer version replacing an older one."""
import json
import os
import subprocess
import sys
import time
import urllib.request
import venv
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "launcher_app"))


def build(tmp, version=None, monkeypatch=None):
    import make_app
    if version:
        monkeypatch.setattr(make_app.server, "VERSION", version)
    return make_app.build(tmp)


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def ping(port):
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{port}/ping", timeout=2).read().decode()
    except Exception:  # noqa: BLE001
        return ""


@pytest.fixture()
def env(tmp_path):
    home = tmp_path / "support"
    home.mkdir()
    pyver = "%d.%d" % sys.version_info[:2]
    venv.create(home / f"python-{pyver}", system_site_packages=True, with_pip=False)   # no internet here: pyyaml comes from the system
    opened = tmp_path / "opened.txt"
    opener = tmp_path / "open.sh"
    opener.write_text(f"#!/bin/sh\necho \"$1\" >> {opened}\n")
    opener.chmod(0o755)
    port = free_port()
    e = {**os.environ, "ATLAS_LAUNCHER_HOME": str(home), "ATLAS_LAUNCHER_OPEN": str(opener), "ATLAS_LAUNCHER_PORT": str(port),
         "LAUNCHER_HOME": str(home), "LAUNCHER_NO_KEYCHAIN": "1", "HOME": str(tmp_path)}
    yield e, port, opened, home
    ctl = home / "control.json"
    if ctl.exists():
        import json
        c = json.loads(ctl.read_text())
        req = urllib.request.Request(f"http://127.0.0.1:{c['port']}/api/quit", method="POST",
                                     headers={"X-Control-Token": c["token"], "Host": "127.0.0.1"})
        try:
            urllib.request.urlopen(req, timeout=2)
        except Exception:  # noqa: BLE001
            pass


def start(app, e):
    return subprocess.run(["bash", str(app / "Contents/MacOS/start")], env=e, capture_output=True, text=True, timeout=60)


def test_app_bundle_holds_the_engine_and_no_content(tmp_path, monkeypatch):
    z = build(tmp_path / "dist")
    names = zipfile.ZipFile(z).namelist()
    eng = "Atlas Launcher.app/Contents/Resources/engine/"
    assert f"{eng}launcher/server.py" in names and f"{eng}kgkit/hub.py" in names and f"{eng}hub.yaml" in names
    assert not any(n.startswith((f"{eng}records/", f"{eng}tests/", f"{eng}reports/", f"{eng}tools/launcher_app/")) for n in names)
    info = zipfile.ZipFile(z).getinfo("Atlas Launcher.app/Contents/MacOS/start")
    assert (info.external_attr >> 16) & 0o111                       # the starter keeps its run permission in the zip
    assert "Atlas Launcher.app/Contents/Resources/icon.icns" in names


def test_starter_starts_reuses_and_replaces(tmp_path, env, monkeypatch):
    e, port, opened, home = env
    build(tmp_path / "dist")
    app = tmp_path / "dist" / "Atlas Launcher.app"
    r = start(app, e)
    assert r.returncode == 0, r.stdout + r.stderr + (home / "app.log").read_text()
    from launcher import server
    assert ping(port).startswith(f"atlas-launcher {server.VERSION} ")
    assert opened.read_text().strip().endswith(f"127.0.0.1:{port}/")
    first = ping(port)
    r = start(app, e)                                                 # opened again: reuses, no second launcher
    assert r.returncode == 0 and ping(port) == first and "already running" in (home / "app.log").read_text()
    build(tmp_path / "dist2", "9.9.9", monkeypatch)                   # a newer version replaces the running one
    r = start(tmp_path / "dist2" / "Atlas Launcher.app", e)
    assert r.returncode == 0, (home / "app.log").read_text()
    for _ in range(20):
        if ping(port).startswith("atlas-launcher 9.9.9 "):
            break
        time.sleep(0.5)
    assert ping(port).startswith("atlas-launcher 9.9.9 ") and "older launcher running" in (home / "app.log").read_text()


def fake_runtime(folder: Path) -> Path:
    """A stand-in for the app's own Python: a private environment that sees this computer's PyYAML."""
    venv.create(folder, system_site_packages=True, with_pip=False, symlinks=True)
    return folder


def test_starter_uses_the_apps_own_python_and_installs_nothing(tmp_path, env):
    """With a Python inside the app, the starter uses it: no Python on the Mac needed, no download, no environment."""
    e, port, opened, home = env
    import shutil
    shutil.rmtree(home / ("python-%d.%d" % sys.version_info[:2]))   # no prepared environment to fall back on
    build(tmp_path / "dist")
    app = tmp_path / "dist" / "Atlas Launcher.app"
    chip = os.uname().machine
    fake_runtime(app / "Contents" / "Resources" / f"python-{chip}")
    r = start(app, e)
    log = (home / "app.log").read_text()
    assert r.returncode == 0, r.stdout + r.stderr + log
    from launcher import server
    assert ping(port).startswith(f"atlas-launcher {server.VERSION} ")
    assert "python: bundled " in log and "preparing the Python environment" not in log
    assert (home / f"runtime-{server.VERSION}-{chip}" / "bin" / "python3").exists()
    assert not (home / ("python-%d.%d" % sys.version_info[:2])).exists()


def test_bundler_verifies_prunes_and_adds_pyyaml(tmp_path, monkeypatch):
    """The build step that puts Python in the app: refuses a changed download, removes unused parts, adds PyYAML."""
    import hashlib
    import io
    import tarfile
    import bundle_python as bp
    # A stand-in archive shaped like a python-build-standalone download.
    arc = tmp_path / "py.tar.gz"
    with tarfile.open(arc, "w:gz") as t:
        for name, data in {"python/bin/python3": b"#!/bin/sh\n", "python/lib/python3.13/os.py": b"",
                           "python/lib/python3.13/test/t.py": b"", "python/lib/python3.13/tkinter/__init__.py": b"",
                           "python/lib/tcl8.6/init.tcl": b"", "python/include/python3.13/Python.h": b"",
                           "python/lib/libpython3.13.dylib": b""}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            t.addfile(info, io.BytesIO(data))
    # A stand-in PyYAML checkout, pinned to its own commit.
    src = tmp_path / "pyyaml"
    (src / "lib" / "yaml").mkdir(parents=True)
    (src / "lib" / "yaml" / "__init__.py").write_text("__version__ = '6.0.2'\n")
    (src / "LICENSE").write_text("MIT\n")
    g = {"cwd": src, "check": True, "capture_output": True}
    subprocess.run(["git", "init", "-q"], **g)
    subprocess.run(["git", "add", "."], **g)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x"], **g)
    head = subprocess.run(["git", "rev-parse", "HEAD"], text=True, **g).stdout.strip()
    monkeypatch.setattr(bp, "PYYAML_COMMIT", head)
    app = tmp_path / "Atlas Launcher.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    # A download whose fingerprint differs from the pinned one is refused.
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / f"cpython-{bp.PY_VERSION}-{bp.PBS_RELEASE}-{bp.BUILDS['arm64'][0]}.tar.gz").write_bytes(arc.read_bytes())
    monkeypatch.setattr(bp.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(arc.read_bytes()))
    with pytest.raises(SystemExit, match="pinned fingerprint"):
        bp.bundle(app, cache, str(src), chips=("arm64",))
    # With the archive's real fingerprint pinned, it is unpacked, trimmed and given PyYAML.
    monkeypatch.setitem(bp.BUILDS, "arm64", (bp.BUILDS["arm64"][0], hashlib.sha256(arc.read_bytes()).hexdigest()))
    import zipfile

    def fake_download(cmd):
        d = Path(cmd[cmd.index("--dest") + 1])
        assert "pynacl==1.6.2" in cmd and "macosx_11_0_arm64" in cmd
        with zipfile.ZipFile(d / "pynacl-1.6.2-cp38-abi3-macosx_11_0_arm64.whl", "w") as z:
            z.writestr("nacl/__init__.py", "")
    rt = bp.bundle(app, cache, str(src), chips=("arm64",), download=fake_download)[0]
    assert (rt / "lib" / "python3.13" / "site-packages" / "nacl" / "__init__.py").exists()
    assert "pynacl-1.6.2-cp38-abi3-macosx_11_0_arm64.whl" in (rt / "BUNDLED").read_text()
    assert rt == app / "Contents" / "Resources" / "python-arm64"
    assert (rt / "bin" / "python3").exists() and (rt / "lib" / "libpython3.13.dylib").exists()
    assert not (rt / "lib" / "python3.13" / "test").exists() and not (rt / "lib" / "python3.13" / "tkinter").exists()
    assert not (rt / "lib" / "tcl8.6").exists() and not (rt / "include").exists()
    assert (rt / "lib" / "python3.13" / "site-packages" / "yaml" / "__init__.py").exists()
    assert (rt / "lib" / "python3.13" / "site-packages" / "yaml" / "LICENSE").exists()
    # A PyYAML checkout at another commit is refused.
    monkeypatch.setattr(bp, "PYYAML_COMMIT", "0" * 40)
    with pytest.raises(SystemExit, match="pinned commit"):
        bp.bundle(app, cache, str(src), chips=("arm64",), download=fake_download)


def test_starter_moves_to_a_free_port_when_another_program_holds_the_usual_one(tmp_path, env):
    """Another program on this computer listens on the launcher's port: the launcher starts on the next free one."""
    import json
    import socket
    e, port, opened, home = env
    other = socket.socket()
    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    other.bind(("127.0.0.1", port))
    other.listen(1)
    try:
        build(tmp_path / "dist")
        app = tmp_path / "dist" / "Atlas Launcher.app"
        r = start(app, e)
        log = (home / "app.log").read_text()
        assert r.returncode == 0, r.stdout + r.stderr + log
        new = json.loads((home / "control.json").read_text())["port"]
        from launcher import server
        assert new != port and ping(new).startswith(f"atlas-launcher {server.VERSION} ")
        assert opened.read_text().strip().endswith(f"127.0.0.1:{new}/")
        assert "is used by another program" in log
        r = start(app, e)                                             # opened again: finds it on the new port
        assert r.returncode == 0 and "already running" in (home / "app.log").read_text()
    finally:
        other.close()


def test_opening_the_app_twice_at_once_starts_one_launcher(tmp_path, env):
    """As shipped: the app carries its own Python, so nothing is prepared on first start."""
    e, port, opened, home = env
    build(tmp_path / "dist")
    app = tmp_path / "dist" / "Atlas Launcher.app"
    fake_runtime(app / "Contents" / "Resources" / f"python-{os.uname().machine}")
    procs = [subprocess.Popen(["bash", str(app / "Contents/MacOS/start")], env=e, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for _ in range(2)]
    codes = [p.wait(timeout=90) for p in procs]
    log = (home / "app.log").read_text()
    assert codes == [0, 0], log
    assert "Address already in use" not in log and log.count("starting launcher") == 1, log
    assert len(opened.read_text().split()) == 2                      # both opens reach the browser


def test_start_waits_for_a_live_start_and_takes_over_a_dead_ones_lock(tmp_path, env):
    """A start still preparing holds the lock: the next one waits for it. A lock left by a crashed start is taken over."""
    e, port, opened, home = env
    build(tmp_path / "dist")
    app = tmp_path / "dist" / "Atlas Launcher.app"
    lock = home / "start.lock"
    dead = subprocess.Popen(["true"]); dead.wait()                  # a process id that no longer runs
    lock.mkdir(); (lock / "pid").write_text(str(dead.pid))
    r = start(app, e)
    log = (home / "app.log").read_text()
    assert r.returncode == 0 and f"left-over start lock from {dead.pid}" in log, log
    import threading
    holder = subprocess.Popen(["sleep", "3"])                         # a live start that finishes in 3 seconds
    threading.Thread(target=holder.wait, daemon=True).start()        # reaped when it ends, as the system does
    lock.mkdir(); (lock / "pid").write_text(str(holder.pid))
    t = time.time()
    r = start(app, e)
    assert r.returncode == 0 and time.time() - t >= 2.5               # it waited for the live one
    assert not lock.exists()                                          # and cleaned up after itself


def test_job_mode_runs_the_job_and_never_opens_the_browser(tmp_path, env):
    """The nightly schedule starts the app in job mode: Python and the engine are prepared, the job runs (here it stops
    for want of a key and records why), no launcher starts and no browser opens."""
    e, port, opened, home = env
    build(tmp_path / "dist")
    app = tmp_path / "dist" / "Atlas Launcher.app"
    e = {**e, "LAUNCHER_HOME": str(home), "LAUNCHER_NO_KEYCHAIN": "1"}
    r = subprocess.run(["bash", str(app / "Contents/MacOS/start"), "--job", "drafting", "--repo", "someone/site",
                        "--url", "http://localhost:1/v1", "--model", "m"], env=e, capture_output=True, text=True, timeout=120)
    log = (home / "app.log").read_text()
    assert r.returncode == 1 and "(job: drafting --repo someone/site" in log and "starting launcher" not in log
    assert not opened.exists() and ping(port) == ""
    status = json.loads((home / "jobs" / "drafting-someone-site.json").read_text())
    assert "No GitHub key" in status["error"]
    assert not (home / "start.lock").exists()
