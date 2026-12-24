// Paid access: start a Stripe Checkout for one plan (form POST from /keys/), then send the buyer to Stripe's page.
import { html, esc, plans, priceFor, stripe } from "../_paid.js";

export async function onRequestPost(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const form = await request.formData().catch(() => null);
  const plan = form ? String(form.get("plan") || "") : "";
  const available = await plans(env, url.origin);
  const price = priceFor(env, plan);
  if (!env.STRIPE_SECRET_KEY || !env.KEYS_DB || !available[plan] || !price) {
    return html("Not open yet", `<h1>Not open yet</h1><p>Paid access is not open yet. Please try again later.</p><p><a href="/keys/">Back</a></p>`, 503);
  }
  try {
    const session = await stripe(env, "POST", "checkout/sessions", {
      mode: "subscription", "line_items[0][price]": price, "line_items[0][quantity]": "1",
      "metadata[plan]": plan, "subscription_data[metadata][plan]": plan,
      success_url: `${url.origin}/keys/done?session_id={CHECKOUT_SESSION_ID}`, cancel_url: `${url.origin}/keys/`,
    });
    return Response.redirect(session.url, 303);
  } catch (e) {
    return html("Payment page unavailable", `<h1>Payment page unavailable</h1><p>${esc(e.message)}</p><p><a href="/keys/">Back</a></p>`, 502);
  }
}
