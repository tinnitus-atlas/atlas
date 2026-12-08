#!/bin/bash
# Starter of Atlas Launcher.app (version __VERSION__). Opens the launcher in the browser, starting it if needed.
# Every decision is written to the app's log: ~/Library/Application Support/Atlas Launcher/app.log
set -u
VERSION="__VERSION__"
PORT="${ATLAS_LAUNCHER_PORT:-8765}"
SUPPORT="${ATLAS_LAUNCHER_HOME:-$HOME/Library/Application Support/Atlas Launcher}"
OPEN_CMD="${ATLAS_LAUNCHER_OPEN:-open}"
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_PATH="$(cd "$HERE/../.." && pwd)"
mkdir -p "$SUPPORT"
LOG="$SUPPORT/app.log"
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }
say() {  # a dialog on a Mac; the log elsewhere
  log "MESSAGE: $1"
  if command -v osascript >/dev/null 2>&1; then
    osascript -e "display dialog \"$1\" with title \"Atlas Launcher\" buttons {\"OK\"} default button 1" >/dev/null 2>&1
  fi
}
# Job mode (the nightly schedule on this computer): "start --job drafting --repo ...". Prepares Python and the engine
# like a normal start, then runs the job; it never opens the browser or touches a running launcher.
JOB=""
if [ "${1:-}" = "--job" ]; then JOB=1; shift; fi
log "start $VERSION from $APP_PATH${JOB:+ (job: $*)}"

# 1. Apple silicon: macOS may start apps opened from scripts in Intel emulation; run natively instead.
if [ "$(uname)" = "Darwin" ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ] && [ -z "${ATLAS_LAUNCHER_NATIVE:-}" ]; then
  log "running under Rosetta: restarting natively"
  if [ -n "$JOB" ]; then ATLAS_LAUNCHER_NATIVE=1 exec arch -arm64 /bin/bash "$0" --job "$@"; fi
  ATLAS_LAUNCHER_NATIVE=1 exec arch -arm64 /bin/bash "$0" "$@"
fi

# 2. Opened from a temporary copy that macOS makes for downloaded apps: use the copy in Applications instead.
case "$APP_PATH" in
  */AppTranslocation/*)
    if [ -d "/Applications/Atlas Launcher.app" ]; then
      log "opened from a temporary copy: clearing the download flag and opening /Applications/Atlas Launcher.app"
      xattr -dr com.apple.quarantine "/Applications/Atlas Launcher.app" 2>/dev/null
      "$OPEN_CMD" "/Applications/Atlas Launcher.app"
    else
      say "Move Atlas Launcher to your Applications folder, then open it from there."
    fi
    exit 0;;
esac

# 2b. One start at a time: opening the app twice quickly must not start two launchers on the same port.
LOCK="$SUPPORT/start.lock"
# Taken only when this start's own number is still in the lock a moment later, so two starts at the same instant
# can never both go on (seen on some file systems).
take_lock() {
  mkdir "$LOCK" 2>/dev/null || return 1
  echo $$ > "$LOCK/pid"; sleep 0.3
  [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ]
}
if take_lock; then
  log "start lock taken ($$)"
else
  log "another start is in progress: waiting for it ($$)"
  # Wait while the other start is alive (preparing Python the first time can take a minute); a lock whose
  # process has gone is left over from a crash and is taken over.
  for _ in $(seq 1 240); do
    take_lock && break
    HOLDER="$(cat "$LOCK/pid" 2>/dev/null)"
    if [ -n "$HOLDER" ] && ! kill -0 "$HOLDER" 2>/dev/null; then
      log "left-over start lock from $HOLDER: taking it over ($$)"; rm -rf "$LOCK"; continue
    fi
    sleep 0.5
  done
  [ -d "$LOCK" ] && [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] && log "start lock taken ($$)" \
    || { say "Atlas Launcher is still starting. Try again in a minute."; exit 1; }
fi
trap '[ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] && rm -rf "$LOCK"' EXIT

# 3. Already running at this version: just open it. An older version: stop it first. (Not for a job.)
#    The port it runs on is in control.json (another program may hold the usual port, so the launcher moves on).
CTL_FILE="$SUPPORT/control.json"
ctl_get() { sed -n "s/.*\"$1\": *\"\{0,1\}\([^\",}]*\).*/\1/p" "$CTL_FILE" 2>/dev/null; }
if [ -z "$JOB" ]; then
  SAVED_PORT="$(ctl_get port)"
  case "$SAVED_PORT" in ''|*[!0-9]*) SAVED_PORT="$PORT";; esac
  URL="http://127.0.0.1:$SAVED_PORT/"
  PING="$(/usr/bin/curl -s --max-time 2 "${URL}ping" 2>/dev/null || true)"
  case "$PING" in
    "atlas-launcher $VERSION "*)
      ENGINE_DIR="${PING#atlas-launcher $VERSION }"
      if [ -d "$ENGINE_DIR" ]; then log "already running ($VERSION): opening"; "$OPEN_CMD" "$URL"; exit 0; fi;;
    "atlas-launcher "*)
      log "older launcher running ($PING): stopping it"
      CTL="$(ctl_get token)"
      /usr/bin/curl -s --max-time 3 -X POST -H "X-Control-Token: $CTL" "${URL}api/quit" >/dev/null 2>&1
      for _ in $(seq 1 10); do /usr/bin/curl -s --max-time 1 "${URL}ping" >/dev/null 2>&1 || break; sleep 0.5; done;;
  esac
fi

# 4. Python: the private copy inside the app (nothing to install). Copied out of the app once per version, with
#    macOS's "downloaded from the internet" flag cleared (the person already allowed the app with Open Anyway).
PY=""
BUNDLED=""
CHIP="$(uname -m)"
RT_SRC="$HERE/../Resources/python-$CHIP"
if [ -x "$RT_SRC/bin/python3" ]; then
  RUNTIME="$SUPPORT/runtime-$VERSION-$CHIP"
  if [ ! -x "$RUNTIME/bin/python3" ]; then
    log "copying the app's own Python to $RUNTIME"
    TMP_RT="$RUNTIME.tmp.$$"
    rm -rf "$TMP_RT"
    if command -v ditto >/dev/null 2>&1; then ditto "$RT_SRC" "$TMP_RT"; else cp -R "$RT_SRC" "$TMP_RT"; fi \
      && { command -v xattr >/dev/null 2>&1 && xattr -dr com.apple.quarantine "$TMP_RT" 2>/dev/null; true; } \
      && { [ -x "$RUNTIME/bin/python3" ] || mv "$TMP_RT" "$RUNTIME"; } \
      || { rm -rf "$TMP_RT"; say "Could not unpack the launcher's own Python. Details: $LOG"; exit 1; }
    rm -rf "$TMP_RT"
    for old in "$SUPPORT"/runtime-*; do [ "$old" = "$RUNTIME" ] || rm -rf "$old"; done
  fi
  if "$RUNTIME/bin/python3" -c 'import sys, yaml; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >> "$LOG" 2>&1; then
    PY="$RUNTIME/bin/python3"; BUNDLED=1
    # The private Python trusts the same web certificates as the Mac itself (needed to reach GitHub and Cloudflare).
    if [ -z "${SSL_CERT_FILE:-}" ] && [ -f /etc/ssl/cert.pem ]; then export SSL_CERT_FILE=/etc/ssl/cert.pem; fi
  else
    log "the app's own Python did not start: falling back to a Python on this Mac"
  fi
fi

# 4b. Fallback (an app built without its own Python, or one that would not start): Python 3.10 or newer on this Mac.
if [ -z "$PY" ]; then
  for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/bin/python3 "$(command -v python3 2>/dev/null)"; do
    [ -n "$c" ] && [ -x "$c" ] || continue
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="$c"; break; fi
  done
fi
if [ -z "$PY" ]; then
  say "Atlas Launcher needs Python 3.10 or newer. Install it from python.org (Downloads), then open Atlas Launcher again."
  "$OPEN_CMD" "https://www.python.org/downloads/macos/" 2>/dev/null
  exit 1
fi
log "python: ${BUNDLED:+bundled }$PY ($("$PY" -c 'import sys; print(sys.version.split()[0])'))"

# 5. The engine of this version, copied out of the app (macOS may remove a temporary app copy while it runs).
ENGINE="$SUPPORT/engine-$VERSION"
if [ ! -f "$ENGINE/launcher/server.py" ]; then
  log "copying the engine to $ENGINE"
  TMP_EN="$ENGINE.tmp.$$"
  rm -rf "$TMP_EN" && cp -R "$HERE/../Resources/engine" "$TMP_EN" \
    && { [ -f "$ENGINE/launcher/server.py" ] || mv "$TMP_EN" "$ENGINE"; }
  rm -rf "$TMP_EN"
fi

# 6. Fallback only: a private Python environment with the one library the engine needs (needs the internet once).
RUN_PY="$PY"
if [ -z "$BUNDLED" ]; then
  PYVER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  VENV="$SUPPORT/python-$PYVER"
  RUN_PY="$VENV/bin/python"
  if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c 'import yaml' 2>/dev/null; then
    log "preparing the Python environment in $VENV"
    "$PY" -m venv "$VENV" >> "$LOG" 2>&1 && "$VENV/bin/python" -m pip install -q pyyaml==6.0.2 >> "$LOG" 2>&1 \
      || { say "Could not prepare Python for the launcher (needs the internet once). Details: $LOG"; exit 1; }
  fi
fi

# 6b. Job mode: release the start lock and run the job in the engine folder.
if [ -n "$JOB" ]; then
  cd "$ENGINE" || { log "job: the launcher files are missing in $ENGINE"; exit 1; }
  [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] && rm -rf "$LOCK"
  trap - EXIT
  exec "$RUN_PY" -m launcher.jobs "$@"
fi

# 7. Start it (on the next free port if another program holds $PORT) and open the browser once it answers.
log "starting launcher $VERSION on port $PORT (or the next free one)"
cd "$ENGINE" || { say "The launcher files are missing in $ENGINE."; exit 1; }
rm -f "$CTL_FILE"
ATLAS_APP_PATH="$APP_PATH" nohup "$RUN_PY" -m launcher.server --port "$PORT" --any-port >> "$LOG" 2>&1 < /dev/null &
for _ in $(seq 1 80); do
  NEW_PORT="$(ctl_get port)"
  if [ -n "$NEW_PORT" ] && [ "$(ctl_get version)" = "$VERSION" ]; then
    URL="http://127.0.0.1:$NEW_PORT/"
    if /usr/bin/curl -s --max-time 1 "${URL}ping" 2>/dev/null | grep -q "^atlas-launcher $VERSION "; then
      log "ready: opening $URL"; "$OPEN_CMD" "$URL"; exit 0
    fi
  fi
  sleep 0.5
done
say "The launcher did not start. Details are in $LOG"
exit 1
