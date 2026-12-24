"""Hosted AI connector (functions/mcp/[[key]].js): runs under node against a real site build, with a stand-in for
Cloudflare's static files. Checks keys, the MCP handshake, every tool, and that new sites get no keys."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node is not installed")
KEY = "kg_" + "t" * 40

HARNESS = r"""
import { onRequest, _test } from "./functions/mcp/[[key]].js";
import fs from "node:fs";
import path from "node:path";
const [pub, keyHash, script] = process.argv.slice(2);
const env = { ASSETS: { fetch: async (u) => {
  const f = path.join(pub, new URL(u).pathname);
  return fs.existsSync(f) && fs.statSync(f).isFile() ? new Response(fs.readFileSync(f)) : new Response("", { status: 404 });
} } };
const keys = [{ hash: keyHash, added: "2026-01-01" }];
async function call(url, opts, params) {
  const r = await onRequest({ request: new Request(url, opts), env, params: params || {} }, keys);
  const text = await r.text();
  return { status: r.status, body: text ? JSON.parse(text) : null, headers: Object.fromEntries(r.headers) };
}
const steps = JSON.parse(script);
const out = [];
for (const s of steps) out.push(await call(s.url, s.opts, s.params));
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    work = tmp_path_factory.mktemp("conn")
    pub = work / "public"
    subprocess.run(["python3", str(ROOT / "site" / "build_site.py"), "--config", "kit.tinnitus.yaml", "--records",
                    "records/tinnitus.records.json", "--out", str(pub), "--single"], cwd=ROOT, check=True,
                   capture_output=True)
    shutil.copytree(ROOT / "functions", work / "functions")
    (work / "package.json").write_text('{"type": "module"}')
    (work / "harness.js").write_text(HARNESS)
    return work


def run(site, steps):
    out = subprocess.run([NODE, "harness.js", str(site / "public"), hashlib.sha256(KEY.encode()).hexdigest(),
                          json.dumps(steps)], cwd=site, check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def rpc(method, params=None, id_=1, key=KEY):
    return {"url": f"https://site.example/mcp/{key}", "params": {"key": [key]},
            "opts": {"method": "POST", "headers": {"Content-Type": "application/json"},
                     "body": json.dumps({"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}})}}


def tool(name, args, id_=2):
    r = rpc("tools/call", {"name": name, "arguments": args}, id_)
    return r


def text(reply):
    return json.loads(reply["body"]["result"]["content"][0]["text"])


def test_keys_are_required_and_only_hashes_are_stored(site):
    wrong, none, header = run(site, [rpc("ping", key="kg_" + "x" * 40),
                                    {"url": "https://site.example/mcp", "opts": {"method": "POST", "body": "{}"}},
                                    {"url": "https://site.example/mcp", "opts": {"method": "POST", "headers": {
                                        "Authorization": f"Bearer {KEY}"}, "body": json.dumps(
                                        {"jsonrpc": "2.0", "id": 1, "method": "ping"})}}])
    assert wrong["status"] == 401 and none["status"] == 401
    assert header["status"] == 200 and header["body"]["result"] == {}
    keys = (ROOT / "functions" / "_connector_keys.js").read_text()
    assert "kg_" not in keys.split("export default")[1], "only hashes, never keys"


def test_handshake_and_tool_list(site):
    init, note, tools, get = run(site, [
        rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}),
        {"url": f"https://site.example/mcp/{KEY}", "params": {"key": [KEY]},
         "opts": {"method": "POST", "body": json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})}},
        rpc("tools/list"),
        {"url": f"https://site.example/mcp/{KEY}", "params": {"key": [KEY]}, "opts": {"method": "GET"}}])
    assert init["body"]["result"]["protocolVersion"] == "2025-06-18"
    assert init["body"]["result"]["capabilities"] == {"tools": {}}
    assert note["status"] == 202
    names = {t["name"] for t in tools["body"]["result"]["tools"]}
    assert names == {"list_sections", "list_kinds", "search_records", "filter_records", "get_record", "related_records",
                     "find_paths", "shared_links", "neighbourhood"}
    assert get["status"] == 405
    assert init["headers"]["access-control-allow-origin"] == "*"


def test_tools_answer_from_the_published_records(site):
    records = json.loads((site / "public" / "api" / "v1" / "records.json").read_text())["records"]
    first = records[0]
    kind = first["kind"]
    # Search for the record with the longest name, by its whole name: short names ("Tinnitus") appear in more records
    # than the result limit once the atlas grows.
    target = max(records, key=lambda r: len(r["name"]))
    word = target["name"]
    secs, kinds, found, filtered, full, rel, bad = run(site, [
        tool("list_sections", {}), tool("list_kinds", {}), tool("search_records", {"query": word, "limit": 50}),
        tool("filter_records", {"where": {"kind": "=" + kind}}), tool("get_record", {"id": first["id"]}),
        tool("related_records", {"id": first["id"]}), tool("get_record", {"id": "nope:none"})])
    assert text(secs)["result"][0]["records"] == len(records)
    assert sum(text(kinds)["result"].values()) == len(records)
    assert any(r["id"] == target["id"] for r in text(found)["result"])
    f = text(filtered)["result"]
    assert f["total"] == sum(1 for r in records if r["kind"] == kind) and f["records"][0]["matched"]["kind"] == [kind]
    assert text(full)["result"]["id"] == first["id"] and text(full)["attribution"]
    assert isinstance(text(rel)["result"], list)
    assert bad["body"]["result"]["isError"] is True


def test_routes_keep_static_files_free(site):
    routes = json.loads((site / "public" / "_routes.json").read_text())
    # Functions run only for the connector and paid access; every static page and data file is served as a file.
    assert routes == {"version": 1, "include": ["/mcp", "/mcp/*", "/api/v2/*", "/keys/checkout", "/keys/done", "/keys/webhook"],
                      "exclude": []}


def test_new_sites_start_without_keys():
    from launcher import template
    assert "functions/_connector_keys.js" in template.EXCLUDE_FILES
    assert "functions/mcp/[[key]].js" in template.local_files()


def test_connection_tools_follow_the_published_relationships(site):
    records = json.loads((site / "public" / "api" / "v1" / "records.json").read_text())["records"]
    ids = {r["id"] for r in records}
    pairs = [(r["id"], rel["object"]) for r in records for rel in r.get("relations") or [] if rel.get("object") in ids]
    assert pairs, "the test build has relationships"
    a, b = pairs[0]
    two_hop = None
    for x, y in pairs:
        for y2, z in pairs:
            if y2 == y and z not in (x, y) and (x, z) not in pairs and (z, x) not in pairs:
                two_hop = (x, z)
                break
        if two_hop:
            break
    steps = [tool("find_paths", {"from": a, "to": b}), tool("neighbourhood", {"id": a, "steps": 2}),
             tool("find_paths", {"from": a, "to": "nope:none"})]
    if two_hop:
        steps.append(tool("find_paths", {"from": two_hop[0], "to": two_hop[1]}))
        steps.append(tool("shared_links", {"ids": list(two_hop)}))
    out = run(site, steps)
    direct = text(out[0])["result"]
    assert direct["steps"] == 1 and direct["paths"][0][0]["id"] == b
    near = text(out[1])["result"]
    assert b in {n["id"] for n in near["oneStep"]}
    assert out[2]["body"]["result"]["isError"] is True
    if two_hop:
        p = text(out[3])["result"]
        assert p["steps"] == 2 and p["paths"][0][-1]["id"] == two_hop[1]
        shared = text(out[4])["result"]["shared"]
        assert shared and all(set(s["links"]) == set(two_hop) for s in shared)
