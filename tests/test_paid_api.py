"""Paid access (keyed API): /api/v2/, /keys/checkout, /keys/done and /keys/webhook run under node against a real site
build, with a real SQL database standing in for Cloudflare D1 and a stand-in for Stripe's API (no network)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node is not installed")

HARNESS = r"""
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import * as api from "./functions/api/v2/[[path]].js";
import * as checkout from "./functions/keys/checkout.js";
import * as done from "./functions/keys/done.js";
import * as webhook from "./functions/keys/webhook.js";
import { sha256 } from "./functions/_paid.js";

const [pub, script] = process.argv.slice(2);
const sql = new DatabaseSync(":memory:");
// Cloudflare D1's interface (prepare/bind/first/run) over a real SQLite database.
const D1 = { prepare(q) { let vals = []; const st = {
  bind(...v) { vals = v; return st; },
  async first() { return sql.prepare(q).get(...vals) ?? null; },
  async run() { if (/RETURNING/i.test(q)) return { results: sql.prepare(q).all(...vals) }; sql.prepare(q).run(...vals); return { success: true }; },
}; return st; } };
const stripeCalls = [];
const sessions = { cs_test_paid_1234567890: { status: "complete", payment_status: "paid", metadata: { plan: "researcher" },
                                             customer: "cus_1", subscription: "sub_1" },
                   cs_test_open_1234567890: { status: "open", payment_status: "unpaid", metadata: { plan: "researcher" } } };
globalThis.fetch = async (url, opts = {}) => {
  stripeCalls.push({ url: String(url), method: opts.method, auth: (opts.headers || {}).Authorization, body: opts.body || "" });
  const u = new URL(url);
  if (u.pathname === "/v1/checkout/sessions" && opts.method === "POST") return new Response(JSON.stringify({ url: "https://checkout.stripe.com/c/pay/test" }));
  const m = u.pathname.match(/^\/v1\/checkout\/sessions\/(.+)$/);
  if (m && sessions[m[1]]) return new Response(JSON.stringify(sessions[m[1]]));
  return new Response(JSON.stringify({ error: { message: "No such session" } }), { status: 404 });
};
const assets = { fetch: async (u) => {
  const f = path.join(pub, new URL(u).pathname);
  return fs.existsSync(f) && fs.statSync(f).isFile() ? new Response(fs.readFileSync(f)) : new Response("", { status: 404 });
} };
const full = { ASSETS: assets, KEYS_DB: D1, STRIPE_SECRET_KEY: "sk_test_x", STRIPE_WEBHOOK_SECRET: "whsec_test",
               STRIPE_PRICE_RESEARCHER: "price_r" };
async function sign(body, secret, t = Math.floor(Date.now() / 1000)) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${t}.${body}`));
  return `t=${t},v1=` + [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
const mods = { api, checkout, done, webhook };
const out = {};
for (const s of JSON.parse(script)) {
  const env = s.env === "bare" ? { ASSETS: assets } : full;
  const opts = Object.assign({}, s.opts || {});
  if (s.sign) opts.headers = Object.assign({}, opts.headers, { "Stripe-Signature": await sign(opts.body, s.sign, s.t) });
  if (s.useKey) opts.headers = Object.assign({}, opts.headers, { Authorization: `Bearer ${out[s.useKey].key}` });
  const mod = mods[s.mod];
  const fn = mod.onRequest || (opts.method === "POST" ? mod.onRequestPost : mod.onRequestGet);
  const r = await fn({ request: new Request(s.url, opts), env, params: s.params || {} });
  const text = await r.text();
  let body = text; try { body = JSON.parse(text); } catch (e) {}
  const key = typeof body === "string" ? (body.match(/atl_[A-Za-z0-9_-]{20,}/) || [null])[0] : null;
  out[s.name] = { status: r.status, body, key, location: r.headers.get("Location"), headers: Object.fromEntries(r.headers) };
}
out._stripe = stripeCalls;
out._rows = sql.prepare("SELECT plan, status, stripe_sub, length(hash) AS n FROM api_keys").all();
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    work = tmp_path_factory.mktemp("paid")
    subprocess.run(["python3", str(ROOT / "site" / "build_site.py"), "--config", "kit.tinnitus.yaml", "--records",
                    "records/tinnitus.records.json", "--out", str(work / "public"), "--single"], cwd=ROOT, check=True,
                   capture_output=True)
    shutil.copytree(ROOT / "functions", work / "functions")
    (work / "package.json").write_text('{"type": "module"}')
    (work / "harness.js").write_text(HARNESS)
    return work


def run(site, steps):
    out = subprocess.run([NODE, "--no-warnings", "harness.js", str(site / "public"), json.dumps(steps)], cwd=site,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def form(plan):
    return {"method": "POST", "headers": {"Content-Type": "application/x-www-form-urlencoded"}, "body": f"plan={plan}"}


S = "https://site.example"


def test_site_publishes_plans_and_the_keys_page(site):
    plans = json.loads((site / "public" / "api" / "plans.json").read_text())["plans"]
    assert [p["id"] for p in plans] == ["researcher", "commercial"] and plans[0]["daily_requests"] > 0
    page = (site / "public" / "keys" / "index.html").read_text()
    assert 'action="/keys/checkout"' in page and "Price shown at checkout" in page
    routes = json.loads((site / "public" / "_routes.json").read_text())["include"]
    assert {"/api/v2/*", "/keys/checkout", "/keys/done", "/keys/webhook"} <= set(routes)
    headers = (site / "public" / "_headers").read_text()
    assert "form-action 'self' https://checkout.stripe.com" in headers


def test_buy_a_key_use_it_and_cancel(site):
    r = run(site, [
        {"name": "closed", "mod": "api", "env": "bare", "url": f"{S}/api/v2/search_records?query=x", "params": {"path": ["search_records"]}},
        {"name": "go", "mod": "checkout", "url": f"{S}/keys/checkout", "opts": form("researcher")},
        {"name": "noprice", "mod": "checkout", "url": f"{S}/keys/checkout", "opts": form("commercial")},
        {"name": "unpaid", "mod": "done", "url": f"{S}/keys/done?session_id=cs_test_open_1234567890"},
        {"name": "paid", "mod": "done", "url": f"{S}/keys/done?session_id=cs_test_paid_1234567890"},
        {"name": "again", "mod": "done", "url": f"{S}/keys/done?session_id=cs_test_paid_1234567890"},
        {"name": "nokey", "mod": "api", "url": f"{S}/api/v2/search_records?query=tinnitus", "params": {"path": ["search_records"]}},
        {"name": "search", "mod": "api", "url": f"{S}/api/v2/search_records?query=tinnitus&limit=3", "params": {"path": ["search_records"]}, "useKey": "paid"},
        {"name": "filter", "mod": "api", "url": f"{S}/api/v2/filter_records?where.kind==trial", "params": {"path": ["filter_records"]}, "useKey": "paid"},
        {"name": "unknown", "mod": "api", "url": f"{S}/api/v2/drop_tables", "params": {"path": ["drop_tables"]}, "useKey": "paid"},
        {"name": "usage", "mod": "api", "url": f"{S}/api/v2/usage", "params": {"path": ["usage"]}, "useKey": "paid"},
        {"name": "forged", "mod": "webhook", "url": f"{S}/keys/webhook", "sign": "whsec_wrong",
         "opts": {"method": "POST", "body": json.dumps({"type": "customer.subscription.deleted", "data": {"object": {"object": "subscription", "id": "sub_1", "status": "canceled"}}})}},
        {"name": "after_forged", "mod": "api", "url": f"{S}/api/v2/usage", "params": {"path": ["usage"]}, "useKey": "paid"},
        {"name": "stale", "mod": "webhook", "url": f"{S}/keys/webhook", "sign": "whsec_test", "t": 1000,
         "opts": {"method": "POST", "body": json.dumps({"type": "customer.subscription.deleted", "data": {"object": {"object": "subscription", "id": "sub_1", "status": "canceled"}}})}},
        {"name": "cancel", "mod": "webhook", "url": f"{S}/keys/webhook", "sign": "whsec_test",
         "opts": {"method": "POST", "body": json.dumps({"type": "customer.subscription.deleted", "data": {"object": {"object": "subscription", "id": "sub_1", "status": "canceled"}}})}},
        {"name": "after_cancel", "mod": "api", "url": f"{S}/api/v2/usage", "params": {"path": ["usage"]}, "useKey": "paid"},
    ])
    assert r["closed"]["status"] == 503
    assert r["go"]["status"] == 303 and r["go"]["location"].startswith("https://checkout.stripe.com/")
    sent = [c for c in r["_stripe"] if c["method"] == "POST"][0]
    assert sent["auth"] == "Bearer sk_test_x" and "price_r" in sent["body"] and "metadata%5Bplan%5D=researcher" in sent["body"]
    assert r["noprice"]["status"] == 503, "a plan without a Stripe price is not sold"
    assert r["unpaid"]["status"] == 402 and not r["unpaid"]["key"]
    assert r["paid"]["status"] == 200 and r["paid"]["key"], "the key is shown once after payment"
    assert r["again"]["status"] == 409 and not r["again"]["key"], "the same payment never shows a second key"
    assert r["paid"]["key"] not in json.dumps(r["_rows"]) and r["_rows"][0]["n"] == 64, "only the key's hash is stored"
    assert r["nokey"]["status"] == 401
    assert r["search"]["status"] == 200 and r["search"]["body"]["result"] and r["search"]["headers"]["x-ratelimit-limit"] == "1000"
    assert r["filter"]["status"] == 200 and all(x["kind"] == "trial" for x in r["filter"]["body"]["result"]["records"])
    assert r["unknown"]["status"] == 404
    assert r["usage"]["body"] == {"plan": "researcher", "day": r["usage"]["body"]["day"], "used": 2, "limit": 1000}
    assert r["forged"]["status"] == 400 and r["after_forged"]["status"] == 200, "an unsigned event changes nothing"
    assert r["stale"]["status"] == 400, "an old signed event is refused"
    assert r["cancel"]["status"] == 200 and r["after_cancel"]["status"] == 401 and r["_rows"][0]["status"] == "inactive"


def test_daily_limit(site, tmp_path):
    pub = tmp_path / "public"
    shutil.copytree(site / "public", pub)
    plans = json.loads((pub / "api" / "plans.json").read_text())
    plans["plans"][0]["daily_requests"] = 2
    (pub / "api" / "plans.json").write_text(json.dumps(plans))
    for f in ("functions", "package.json", "harness.js"):
        src = site / f
        (shutil.copytree if src.is_dir() else shutil.copy)(src, tmp_path / f)
    call = {"mod": "api", "url": f"{S}/api/v2/list_sections", "params": {"path": ["list_sections"]}, "useKey": "paid"}
    out = subprocess.run([NODE, "--no-warnings", "harness.js", str(pub), json.dumps([
        {"name": "paid", "mod": "done", "url": f"{S}/keys/done?session_id=cs_test_paid_1234567890"},
        dict(call, name="one"), dict(call, name="two"), dict(call, name="three")])], cwd=tmp_path, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout)
    assert [r[n]["status"] for n in ("one", "two", "three")] == [200, 200, 429]
    assert r["three"]["headers"]["x-ratelimit-remaining"] == "0"
