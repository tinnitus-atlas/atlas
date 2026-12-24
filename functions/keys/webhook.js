// Paid access: Stripe tells us when a subscription changes. A cancelled or unpaid subscription switches its key off;
// an active one switches it back on. Only events with a valid Stripe signature are acted on.
import { json, db, verifyStripe } from "../_paid.js";

const ON = new Set(["active", "trialing"]);

export async function onRequestPost(context) {
  const { request, env } = context;
  const raw = await request.text();
  if (!(await verifyStripe(raw, request.headers.get("Stripe-Signature"), env.STRIPE_WEBHOOK_SECRET))) {
    return json({ error: "bad signature" }, 400);
  }
  const store = await db(env);
  if (!store) return json({ error: "not set up" }, 503);
  let event;
  try { event = JSON.parse(raw); } catch (e) { return json({ error: "bad body" }, 400); }
  const sub = event && event.data && event.data.object;
  if (sub && sub.object === "subscription" && sub.id && /^customer\.subscription\./.test(event.type || "")) {
    const status = event.type === "customer.subscription.deleted" ? "inactive" : (ON.has(sub.status) ? "active" : "inactive");
    await store.prepare("UPDATE api_keys SET status = ? WHERE stripe_sub = ?").bind(status, sub.id).run();
  }
  return json({ received: true });
}
