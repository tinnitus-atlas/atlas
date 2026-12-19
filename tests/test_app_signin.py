import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kgkit import apply, app_signin, shipit  # noqa: E402


def test_review_pr_trusts_bot_and_app():
    pr = {"user": {"login": "site-app[bot]"}, "title": "Nightly proposals 2026-12-21"}
    assert shipit.is_review_pr(pr, "old-bot,site-app[bot]")
    assert not shipit.is_review_pr(pr, "old-bot")
    assert not shipit.is_review_pr({"user": {"login": "stranger"}, "title": "Nightly proposals x"}, "old-bot,site-app[bot]")


def test_trusted_authors_include_the_app(monkeypatch):
    monkeypatch.setenv("REVIEW_OWNER", "owner")
    monkeypatch.setenv("REVIEW_BOT", "old-bot")
    monkeypatch.setenv("SHIPIT_APP_LOGIN", "site-app[bot]")
    names = apply.trusted_default().split(",")
    assert {"owner", "old-bot", "site-app[bot]", "app/site-app"} <= set(names)


def test_signin_falls_back_when_not_set_up(monkeypatch, tmp_path, capsys):
    for k in ("SHIPIT_APP_ID", "SHIPIT_APP_KEY"):
        monkeypatch.delenv(k, raising=False)
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    assert app_signin.main() == 0
    assert not out.exists() and "not set up" in capsys.readouterr().out


def test_signin_writes_outputs_and_git_key(monkeypatch, tmp_path):
    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("SHIPIT_APP_ID", "1")
    monkeypatch.setenv("SHIPIT_APP_KEY", "k")
    monkeypatch.setattr(app_signin, "app_token", lambda r, i, k: ("tok123", "site-app[bot]"))
    monkeypatch.setattr(sys, "argv", ["x", str(repo)])
    assert app_signin.main() == 0
    assert "token=tok123" in out.read_text() and "login=site-app[bot]" in out.read_text()
    hdr = subprocess.run(["git", "-C", str(repo), "config", "--get", "http.https://github.com/.extraheader"],
                         capture_output=True, text=True).stdout
    assert hdr.startswith("AUTHORIZATION: basic ")


def test_signin_failure_falls_back(monkeypatch, tmp_path):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("SHIPIT_APP_ID", "1")
    monkeypatch.setenv("SHIPIT_APP_KEY", "k")
    def boom(*a):
        raise RuntimeError("no")
    monkeypatch.setattr(app_signin, "app_token", boom)
    assert app_signin.main() == 0 and not out.exists()


def test_every_automation_signs_in_as_the_app():
    for name in ("nightly", "backfill", "drafting", "rereview", "review-sync"):
        text = (ROOT / ".github" / "workflows" / f"{name}.yml").read_text()
        wf = yaml.safe_load(text)
        steps = [s for j in wf["jobs"].values() for s in j.get("steps", [])]
        assert any(s.get("id") == "app" for s in steps), name
        assert "steps.app.outputs.token ||" in text, name


def test_review_text_fits_githubs_limit_requested_first():
    from kgkit import proposals as P
    def item(i, req, score):
        return {"type": "review_paper", "claim": f"Paper {i} " + "x" * 400, "confidence": "low", "origin": "pubmed",
                "why": "w", "evidence": "e", "source": f"https://doi.org/10.1/{i}", "wrong_if": "w",
                "apply": {"cite": f"doi:10.1/{i}"}, "requested": req, "screen": {"score": score, "recommendation": "tick", "reason": "r", "pre_ticked": req}}
    props = [item(i, i % 3 == 0, i / 1000) for i in range(300)]
    kept, held = P.fit_review(props, limit=60000)
    assert held and len(P.to_markdown(kept)) <= 60000 and len(kept) + len(held) == 300
    if any(not p.get("requested") for p in kept):          # requested items are kept before any other
        assert not any(p.get("requested") for p in held)
    small = props[:3]
    assert P.fit_review(small) == (small, [])
def test_shipit_rebases_ordinary_prs_and_squashes_review_runs():
    src = (ROOT / "kgkit" / "shipit.py").read_text()
    i = src.index('"merge_method": "squash"')
    block = src[i - 400:i + 400]
    assert '"merge_method": "rebase"' in block and "if review" in block
