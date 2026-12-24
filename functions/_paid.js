// Paid access (keyed API): shared helpers. Nothing here is a route (the file name starts with "_").
// Storage: a Cloudflare D1 database bound as KEYS_DB. Only SHA-256 hashes of keys are stored, never the keys,
// and no names or email addresses (Stripe keeps the customer details).
// Payment: Stripe Checkout and Stripe webhooks over Stripe's HTTPS API (no packages). Settings, all in the Pages
// project's environment: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PRICE_<PLAN ID IN CAPITALS>.
// Plans (names, daily limits) come from the site's own /api/plans.json, written at build time from the settings file.

export const JSON_HEADERS = { "Content-Type": "application/json", "Cache-Control": "no-store",
  "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type" };

export function json(body, status = 200, extra = {}) {
  return new Response(JSON.stringify(body), { status, headers: Object.assign({}, JSON_HEADERS, extra) });
}

export function html(title, body, status = 200) {
  const page = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">`
    + `<meta name="robots" content="noindex"><title>${esc(title)}</title><link rel="stylesheet" href="/assets/style.css"></head>`
    + `<body><main><div class="wrap">${body}</div></main></body></html>`;
  return new Response(page, { status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff" } });
}

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export async function sha256(text) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export function newKey() {
  const b = crypto.getRandomValues(new Uint8Array(32));
  return "atl_" + btoa(String.fromCharCode(...b)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export const SCHEMA = [
  "CREATE TABLE IF NOT EXISTS api_keys (hash TEXT PRIMARY KEY, plan TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL, stripe_customer TEXT, stripe_sub TEXT)",
  "CREATE TABLE IF NOT EXISTS api_usage (hash TEXT NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY (hash, day))",
  "CREATE TABLE IF NOT EXISTS api_sessions (session TEXT PRIMARY KEY, created TEXT NOT NULL)",
  "CREATE INDEX IF NOT EXISTS api_keys_sub ON api_keys (stripe_sub)",
];

let ready = null;
export async function db(env) {
  if (!env.KEYS_DB) return null;
  if (!ready) ready = (async () => { for (const q of SCHEMA) await env.KEYS_DB.prepare(q).run(); })();
  await ready;
  return env.KEYS_DB;
}
export function _resetSchema() { ready = null; }

export async function plans(env, base) {
  try {
    const r = await env.ASSETS.fetch(new URL("/api/plans.json", base));
    if (!r.ok) return {};
    const data = await r.json();
    return Object.fromEntries((data.plans || []).map((p) => [p.id, p]));
  } catch (e) { return {}; }
}

export function priceFor(env, plan) {
  return env[`STRIPE_PRICE_${String(plan).toUpperCase().replace(/[^A-Z0-9]/g, "_")}`] || "";
}

export async function stripe(env, method, path, form) {
  const body = form ? new URLSearchParams(form).toString() : undefined;
  const r = await fetch(`https://api.stripe.com/v1/${path}`, { method,
    headers: { Authorization: `Bearer ${env.STRIPE_SECRET_KEY}`, "Content-Type": "application/x-www-form-urlencoded" }, body });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((data.error && data.error.message) || `Stripe answered ${r.status}`);
  return data;
}

// Stripe's signature: header "t=<time>,v1=<hex HMAC-SHA256 of '<time>.<raw body>'>", within five minutes.
export async function verifyStripe(raw, header, secret, now = Date.now()) {
  if (!header || !secret) return false;
  const parts = Object.fromEntries(header.split(",").map((kv) => kv.split("=").map((x) => x.trim())).filter((kv) => kv.length === 2 && kv[0] !== "v1"));
  const sigs = header.split(",").map((kv) => kv.trim()).filter((kv) => kv.startsWith("v1=")).map((kv) => kv.slice(3));
  const t = Number(parts.t);
  if (!t || Math.abs(now / 1000 - t) > 300 || !sigs.length) return false;
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${t}.${raw}`));
  const hex = [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, "0")).join("");
  return sigs.some((s) => s.length === hex.length && [...s].reduce((acc, c, i) => acc | (c.charCodeAt(0) ^ hex.charCodeAt(i)), 0) === 0);
}

export function today() { return new Date().toISOString().slice(0, 10); }
