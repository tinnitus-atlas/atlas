// Paid access: after payment, Stripe sends the buyer here. The key is created and shown once; only its hash is kept.
import { html, esc, db, sha256, newKey, stripe, plans } from "../_paid.js";

export async function onRequestGet(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const id = url.searchParams.get("session_id") || "";
  const store = await db(env);
  if (!store || !env.STRIPE_SECRET_KEY || !/^cs_[A-Za-z0-9_]{10,200}$/.test(id)) {
    return html("Key not available", `<h1>Key not available</h1><p>This link is not valid. Start again at <a href="/keys/">/keys/</a>.</p>`, 400);
  }
  let s;
  try { s = await stripe(env, "GET", `checkout/sessions/${encodeURIComponent(id)}`); } catch (e) {
    return html("Payment not found", `<h1>Payment not found</h1><p>${esc(e.message)}</p>`, 502);
  }
  if (s.status !== "complete" || !["paid", "no_payment_required"].includes(s.payment_status)) {
    return html("Payment not finished", `<h1>Payment not finished</h1><p>The payment has not gone through. Start again at <a href="/keys/">/keys/</a>.</p>`, 402);
  }
  const plan = (s.metadata && s.metadata.plan) || "";
  const available = await plans(env, url.origin);
  if (!available[plan]) return html("Plan not found", `<h1>Plan not found</h1><p>Please contact the site.</p>`, 400);
  const sessionHash = await sha256(id);
  const first = await store.prepare("INSERT OR IGNORE INTO api_sessions (session, created) VALUES (?, ?) RETURNING session")
    .bind(sessionHash, new Date().toISOString()).first();
  if (!first) {
    return html("Key already shown", `<h1>Key already shown</h1><p>The key for this payment was shown once and is not stored, so it cannot be shown again. If you lost it, contact the site through the corrections page.</p>`, 409);
  }
  const key = newKey();
  await store.prepare("INSERT INTO api_keys (hash, plan, status, created, stripe_customer, stripe_sub) VALUES (?, ?, 'active', ?, ?, ?)")
    .bind(await sha256(key), plan, new Date().toISOString(), String(s.customer || ""), String(s.subscription || "")).run();
  const p = available[plan];
  return html("Your key", `<h1>Your key</h1><p class="lede">Copy it now: it is shown only once and is not stored.</p>`
    + `<p><code style="user-select:all;font-size:16px">${esc(key)}</code></p>`
    + `<p>Plan: ${esc(p.name)}, up to ${esc(p.daily_requests)} requests a day.</p>`
    + `<h2>Try it</h2><pre><code>curl -H "Authorization: Bearer ${esc(key)}" "${esc(url.origin)}/api/v2/search_records?query=sound+therapy"</code></pre>`
    + `<p><a href="/keys/">Plans and guide</a></p>`);
}
