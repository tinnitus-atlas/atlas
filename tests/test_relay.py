"""Pull request relay (kgkit/relay.py): facts come from GitHub, never from the relay run itself."""
import io
from pathlib import Path

import yaml

from kgkit import relay

ROOT = Path(__file__).resolve().parents[1]


def run(**kw):
    r = {"name": relay.RELAY, "event": "pull_request", "triggering_actor": {"login": "owner"}, "head_sha": "a" * 40,
         "head_repository": {"full_name": "o/r"}, "pull_requests": [{"number": 5}]}
    r.update(kw)
    return r


def api(merged=False, head_repo="o/r", title="Nightly proposals 2026-12-01 (3)"):
    return lambda method, path, token, body=None: {"title": title, "state": "closed" if merged else "open",
                                                    "merged": merged, "user": {"login": "bot"},
                                                    "head": {"ref": "nightly/x", "repo": {"full_name": head_repo}}}


def test_facts_come_from_github():
    f = relay.facts(run(), "o/r", "t", call=api(merged=True))
    assert f == {"number": "5", "sender": "owner", "head_sha": "a" * 40, "title": "Nightly proposals 2026-12-01 (3)",
                 "head_ref": "nightly/x", "author": "bot", "state": "closed", "merged": "true"}


def test_forks_other_workflows_and_odd_runs_give_nothing():
    assert relay.facts(run(head_repository={"full_name": "x/r"}), "o/r", "t", call=api()) is None
    assert relay.facts(run(name="Tests"), "o/r", "t", call=api()) is None
    assert relay.facts(run(event="push"), "o/r", "t", call=api()) is None
    assert relay.facts(run(pull_requests=[]), "o/r", "t", call=api()) is None
    assert relay.facts(run(pull_requests=[{"number": 1}, {"number": 2}]), "o/r", "t", call=api()) is None
    assert relay.facts(run(head_sha="x"), "o/r", "t", call=api()) is None
    assert relay.facts(run(), "o/r", "t", call=api(head_repo="x/r")) is None


def test_outputs_cannot_be_injected_through_a_title():
    out = io.StringIO()
    relay.write_outputs({"title": "a\nok=true\nnumber=1"}, out)
    lines = out.getvalue().splitlines()
    assert lines[0] == "ok=true" and lines[2] == "a ok=true number=1" and len(lines) == 4
    out = io.StringIO()
    relay.write_outputs(None, out)
    assert out.getvalue() == "ok=false\n"


def test_relay_workflow_has_no_permissions_and_runs_nothing():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "pr-relay.yml").read_text())
    assert wf["name"] == relay.RELAY and wf["permissions"] == {}
    on = wf.get("on", wf.get(True))
    assert on == {"pull_request": {"types": ["edited", "closed"]}}
    steps = wf["jobs"]["relay"]["steps"]
    assert steps == [{"run": 'echo "Relayed."'}]


def test_no_workflow_relies_on_pull_request_target():
    for p in (ROOT / ".github" / "workflows").glob("*.yml"):
        on = yaml.safe_load(p.read_text()).get(True) or yaml.safe_load(p.read_text()).get("on") or {}
        assert "pull_request_target" not in on, p.name


def test_workflow_commands_find_the_module_from_the_checkout():
    """The relay jobs run their command from main's checkout (friction 4 Dec: `python3 -I` dropped the checkout from
    the import path and both jobs failed). Run each command as written, with no event: it must fail on the missing
    event, not on a missing module."""
    import os
    import subprocess
    for name in ("review-sync.yml", "backfill.yml"):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
        cmd = wf["jobs"]["relay"]["steps"][-1]["run"]
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_EVENT_PATH", "PYTHONPATH")}
        out = subprocess.run(cmd, shell=True, cwd=ROOT, env=env, capture_output=True, text=True)
        assert "No module named" not in out.stderr, (name, out.stderr)
