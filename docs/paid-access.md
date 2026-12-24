# Paid access (keyed API)

A site can sell keys for its query API (`/api/v2/`). Buyers choose a plan on `/keys/`, pay through Stripe Checkout,
and get a key that is shown once. The free data files under `/api/v1/` stay free.

## What runs where
- `functions/api/v2/[[path]].js`: the query tools of the AI connector over plain HTTP, with a key, a daily limit per
  plan and usage counting (`/api/v2/usage`).
- `functions/keys/checkout.js`, `done.js`, `webhook.js`: start a payment, show the key after payment, and switch keys
  off or on when a subscription ends or resumes.
- Storage: a Cloudflare D1 database bound to the Pages project as `KEYS_DB`. Only SHA-256 hashes of keys are stored,
  never the keys, and no names or email addresses; Stripe keeps the customer details.

## Settings
- Plans: `site.paid_api.plans` in the settings file (id, name, daily_requests, description). Prices are set in Stripe.
- Pages project environment (Settings > Variables and Secrets): `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET`
  (as secrets), and one `STRIPE_PRICE_<PLAN ID IN CAPITALS>` per plan (the Stripe price ID of a recurring price).
- Stripe webhook endpoint: `<site address>/keys/webhook`, events `customer.subscription.updated` and
  `customer.subscription.deleted`.

Until the database and the Stripe settings exist, `/api/v2/` answers "not open yet" and no key is sold.
Start with Stripe's test mode keys; switch to live keys once a test purchase works end to end.
