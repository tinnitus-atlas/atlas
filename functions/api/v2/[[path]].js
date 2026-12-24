// Keyed API (paid access): the atlas's query tools over plain HTTP, with a key, daily limits and usage counting.
// GET or POST /api/v2/<tool>, key in "Authorization: Bearer <key>". Tools: the same as the AI connector
// (search_records, filter_records, get_record, related_records, find_paths, shared_links, neighbourhood, list_sections,
// list_kinds), plus /api/v2/usage. Answers come only from the site's published, approved data.
import { engine } from "../../mcp/[[key]].js";
import { json, JSON_HEADERS, sha256, db, plans, today } from "../../_paid.js";

const NUMBERS = new Set(["limit", "max_steps", "steps"]);

function keyFrom(request) {
  const h = request.headers.get("Authorization") || "";
  return h.toLowerCase().startsWith("bearer ") ? h.slice(7).trim() : "";
}

async function args(request, url) {
  const a = {};
  for (const [k, v] of url.searchParams) {
    if (k.startsWith("where.")) (a.where = a.where || {})[k.slice(6)] = v;
    else if (k === "ids") a.ids = v.split(",").map((x) => x.trim()).filter(Boolean);
    else a[k] = NUMBERS.has(k) ? Number(v) : v;
  }
  if (request.method === "POST") {
    let body = {};
    try { body = await request.json(); } catch (e) { throw new Error("The request body must be JSON."); }
    Object.assign(a, body && typeof body === "object" ? body : {});
  }
  return a;
}

export async function onRequest(context) {
  const { request, env, params } = context;
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: JSON_HEADERS });
  if (!["GET", "POST"].includes(request.method)) return json({ error: "Use GET or POST." }, 405, { Allow: "GET, POST, OPTIONS" });
  const url = new URL(request.url);
  const store = await db(env);
  const available = await plans(env, url.origin);
  if (!store || !Object.keys(available).length) return json({ error: "Paid access is not open yet." }, 503);
  const key = keyFrom(request);
  if (!key || key.length < 20 || key.length > 200) return json({ error: "Send your key as: Authorization: Bearer <key>. Get one at /keys/." }, 401);
  const hash = await sha256(key);
  const row = await store.prepare("SELECT plan, status FROM api_keys WHERE hash = ?").bind(hash).first();
  if (!row || row.status !== "active") return json({ error: "This key is not active. Get one at /keys/." }, 401);
  const plan = available[row.plan] || { daily_requests: 0 };
  const limit = Number(plan.daily_requests) || 0;
  const tool = String((params && params.path && [].concat(params.path)[0]) || "");
  const day = today();
  if (tool === "usage") {
    const u = await store.prepare("SELECT count FROM api_usage WHERE hash = ? AND day = ?").bind(hash, day).first();
    return json({ plan: row.plan, day, used: u ? u.count : 0, limit });
  }
  if (!engine.TOOLS.some((t) => t.name === tool)) {
    return json({ error: `Unknown tool. Use one of: ${engine.TOOLS.map((t) => t.name).join(", ")}, usage.` }, 404);
  }
  const counted = await store.prepare("INSERT INTO api_usage (hash, day, count) VALUES (?, ?, 1) "
    + "ON CONFLICT (hash, day) DO UPDATE SET count = count + 1 RETURNING count").bind(hash, day).first();
  const used = counted ? counted.count : 1;
  const headers = { "X-RateLimit-Limit": String(limit), "X-RateLimit-Remaining": String(Math.max(0, limit - used)) };
  if (used > limit) return json({ error: `Daily limit of ${limit} requests reached; it resets at 00:00 UTC.` }, 429, headers);
  let a;
  try { a = await args(request, url); } catch (e) { return json({ error: e.message }, 400, headers); }
  try {
    const data = await engine.load(env, url.origin);
    return json({ result: engine.runTool(data, tool, a), attribution: data.attribution }, 200, headers);
  } catch (e) {
    return json({ error: e.message }, 400, headers);
  }
}
