"""Sign the automation in as the site's GitHub app (the Ship it app): a one-hour key limited to this repository,
made fresh on every run, so no personal key has to be stored or renewed.

Writes `token` and `login` to the step outputs and points this checkout's git pushes at the new key. When the app is
not set up (SHIPIT_APP_ID or SHIPIT_APP_KEY missing) or the sign-in fails, it writes nothing and the workflow falls
back to NIGHTLY_TOKEN or the built-in token, as before.
"""
import base64
import os
import subprocess
import sys

from kgkit.shipit import app_token


def main() -> int:
    app_id, key, repo = (os.environ.get(k, "").strip() for k in ("SHIPIT_APP_ID", "SHIPIT_APP_KEY", "GITHUB_REPOSITORY"))
    if not (app_id and key and repo):
        print("App sign-in: not set up (SHIPIT_APP_ID or SHIPIT_APP_KEY missing); using the stored key instead.")
        return 0
    try:
        token, login = app_token(repo, app_id, key)
    except Exception as e:  # fall back, never block the run
        print(f"App sign-in failed ({type(e).__name__}); using the stored key instead.")
        return 0
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"token={token}\nlogin={login}\n")
    secret = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    print(f"::add-mask::{secret}")
    header = "AUTHORIZATION: basic " + secret
    paths = [] if "--no-git" in sys.argv else (sys.argv[1:] or ["."])
    for path in paths:
        if os.path.isdir(os.path.join(path, ".git")):
            subprocess.run(["git", "-C", path, "config", "--local", "--unset-all",
                            "http.https://github.com/.extraheader"], check=False)
            subprocess.run(["git", "-C", path, "config", "--local", "http.https://github.com/.extraheader", header],
                           check=True)
    print(f"App sign-in: signed in as {login} (one-hour key).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
