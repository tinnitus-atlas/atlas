// Hosted AI connector: the Model Context Protocol (MCP) over the web, read-only, for any AI app that supports
// connectors. Address: /mcp/<key> (or /mcp with "Authorization: Bearer <key>"). It answers from the site's own
// published data (the same files as /api/v1/), so it can never show anything that is not already public and approved.
// Keys: functions/_connector_keys.js holds SHA-256 hashes; a key that is not listed gets 401.
import KEYS from "../_connector_keys.js";

const SERVER = { name: "knowledge-graph", version: "1.1.0" };
const VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"];
const MAX_TEXT = 120000;
const CACHE_MS = 10 * 60 * 1000;
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version",
  "Access-Control-Expose-Headers": "Mcp-Session-Id",
};

const TOOLS = [
  { name: "list_sections", description: "List the sections (topics) of this atlas with their record counts.",
    inputSchema: { type: "object", properties: {} } },
  { name: "list_kinds", description: "List the kinds of records (for example intervention, trial, paper) and how many of each exist, optionally in one section.",
    inputSchema: { type: "object", properties: { section: { type: "string" } } } },
  { name: "search_records", description: "Search records by words in their name or summary, across all sections or in one. Optionally limit to one kind.",
    inputSchema: { type: "object", properties: { query: { type: "string" }, kind: { type: "string" }, section: { type: "string" },
      limit: { type: "integer", minimum: 1, maximum: 50 } }, required: ["query"] } },
  { name: "filter_records", description: "Find records by any field. 'where' maps a field path (dots for nested fields, for example facts.phase, evidence.subgroups, codes) to text the field must contain (case-insensitive; any list item counts), to \"=text\" for an exact value, or to \"*\" for 'has this field'. Combine with kind and section. Use it to compare across sections and to find records sharing a property.",
    inputSchema: { type: "object", properties: { where: { type: "object", additionalProperties: { type: "string" } }, kind: { type: "string" },
      section: { type: "string" }, limit: { type: "integer", minimum: 1, maximum: 100 } }, required: ["where"] } },
  { name: "get_record", description: "Get one record in full, with its sourced relationships, quotes, evidence and sources. Accepts the record id.",
    inputSchema: { type: "object", properties: { id: { type: "string" } }, required: ["id"] } },
  { name: "related_records", description: "List records linked to or from a record, with the relationship and its evidence level, including links into other sections.",
    inputSchema: { type: "object", properties: { id: { type: "string" } }, required: ["id"] } },
  { name: "find_paths", description: "How two records are connected: the shortest chains of relationships between them (up to 4 steps), in either direction, across sections. Each step names the relationship and its evidence level.",
    inputSchema: { type: "object", properties: { from: { type: "string" }, to: { type: "string" }, max_steps: { type: "integer", minimum: 1, maximum: 4 },
      limit: { type: "integer", minimum: 1, maximum: 10 } }, required: ["from", "to"] } },
  { name: "shared_links", description: "Records linked to every one of the given records (2 to 6 ids), for example what two treatments or two conditions have in common, with the relationships on each side.",
    inputSchema: { type: "object", properties: { ids: { type: "array", items: { type: "string" }, minItems: 2, maxItems: 6 } }, required: ["ids"] } },
  { name: "neighbourhood", description: "Everything within 1 or 2 steps of a record, grouped by distance, with the relationship that reaches each one. Use it to explore around a record and spot unexpected links.",
    inputSchema: { type: "object", properties: { id: { type: "string" }, steps: { type: "integer", minimum: 1, maximum: 2 }, limit: { type: "integer", minimum: 1, maximum: 200 } }, required: ["id"] } },
];

let cache = null;

// Both directions of every relationship, as an adjacency list: id -> [{id, predicate, direction, level}].
function edges(data) {
  if (data.edges) return data.edges;
  const adj = new Map();
  const add = (a, e) => { if (!adj.has(a)) adj.set(a, []); adj.get(a).push(e); };
  for (const r of data.records) {
    for (const rel of r.relations || []) {
      if (!rel || !rel.object) continue;
      add(r.id, { id: rel.object, predicate: rel.predicate, direction: "outgoing", level: rel.knowledgeLevel || null });
      add(rel.object, { id: r.id, predicate: rel.predicate, direction: "incoming", level: rel.knowledgeLevel || null });
    }
  }
  for (const [k, list] of adj) {
    const seen = new Set();
    adj.set(k, list.filter((e) => { const key = `${e.id}|${e.predicate}|${e.direction}`; if (seen.has(key)) return false; seen.add(key); return true; }));
  }
  data.edges = adj;
  return adj;
}

function label(data, id) {
  const r = data.byId.get(id);
  return r ? { id, name: r.name, kind: r.kind, section: r.section, url: r.url } : { id, name: null };
}

function need(data, id) {
  if (!data.byId.has(String(id || ""))) throw new Error(`No record with id ${id}`);
  return String(id);
}

async function sha256(text) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function keyFrom(request, params) {
  const p = params && params.key;
  const inPath = Array.isArray(p) ? p[0] : p;
  if (inPath) return inPath;
  const auth = request.headers.get("Authorization") || "";
  return auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
}

async function allowed(key, keys) {
  if (!key || key.length < 20 || key.length > 200) return false;
  const h = await sha256(key);
  return keys.some((k) => k && k.hash === h);
}

async function readJson(env, base, path) {
  const r = await env.ASSETS.fetch(new URL(path, base));
  return r.ok ? r.json() : null;
}

// Every section's records, tagged with the section; a single-topic site is one section, "main".
async function load(env, base, now = Date.now()) {
  if (cache && now - cache.at < CACHE_MS) return cache;
  const hub = await readJson(env, base, "/hub/sections.json");
  const sections = hub && Array.isArray(hub.sections)
    ? hub.sections.map((s) => ({ id: s.id, title: s.title, url: s.url, records: `/${s.id}/api/v1/records.json` }))
    : [{ id: "main", title: "", url: "/", records: "/api/v1/records.json" }];
  const records = [], byId = new Map(), out = [];
  let attribution = "";
  for (const s of sections) {
    const payload = await readJson(env, base, s.records);
    if (!payload) continue;
    attribution = attribution || payload.attribution || "";
    const list = payload.records || [];
    for (const r of list) {
      const rec = Object.assign({ section: s.id }, r);
      records.push(rec);
      if (!byId.has(rec.id)) byId.set(rec.id, rec);
    }
    out.push({ id: s.id, title: s.title || payload.title || s.id, url: s.url, records: list.length });
  }
  cache = { at: now, sections: out, records, byId, attribution };
  return cache;
}

function brief(r) {
  return { id: r.id, name: r.name, kind: r.kind, section: r.section, tldr: r.tldr, url: r.url, asOf: r.asOf };
}

function valuesAt(obj, path) {
  let cur = [obj];
  for (const part of path.split(".")) {
    const next = [];
    for (const c of cur) {
      if (c == null) continue;
      const v = Array.isArray(c) ? c.flatMap((x) => (x && typeof x === "object" ? [x[part]] : [])) : c[part];
      if (v === undefined) continue;
      if (Array.isArray(v)) next.push(...v); else next.push(v);
    }
    cur = next;
  }
  return cur.filter((v) => v !== undefined && v !== null && v !== "");
}

function matches(values, want) {
  if (want === "*") return values.length > 0;
  if (String(want).startsWith("=")) {
    const exact = String(want).slice(1).toLowerCase();
    return values.some((v) => typeof v !== "object" && String(v).toLowerCase() === exact);
  }
  const w = String(want).toLowerCase();
  return values.some((v) => (typeof v === "object" ? JSON.stringify(v) : String(v)).toLowerCase().includes(w));
}

function inScope(r, a) {
  return (!a.kind || r.kind === a.kind) && (!a.section || r.section === a.section);
}

function runTool(data, name, a) {
  a = a || {};
  if (name === "list_sections") return data.sections;
  if (name === "list_kinds") {
    const counts = {};
    for (const r of data.records) if (inScope(r, { section: a.section })) counts[r.kind] = (counts[r.kind] || 0) + 1;
    return counts;
  }
  if (name === "search_records") {
    const q = String(a.query || "").toLowerCase().trim();
    if (!q) throw new Error("query is required");
    const words = q.split(/\s+/);
    const limit = Math.min(Math.max(parseInt(a.limit || 10, 10) || 10, 1), 50);
    const scored = [];
    for (const r of data.records) {
      if (!inScope(r, a)) continue;
      const hay = `${r.name || ""} ${r.tldr || ""}`.toLowerCase();
      let score = words.reduce((n, w) => n + hay.split(w).length - 1, 0);
      if ((r.name || "").toLowerCase().includes(q)) score += 3;
      if (score) scored.push([score, r]);
    }
    scored.sort((x, y) => y[0] - x[0]);
    return scored.slice(0, limit).map(([, r]) => brief(r));
  }
  if (name === "filter_records") {
    const where = a.where && typeof a.where === "object" ? a.where : null;
    if (!where || !Object.keys(where).length) throw new Error("where needs at least one field");
    const limit = Math.min(Math.max(parseInt(a.limit || 25, 10) || 25, 1), 100);
    const out = [];
    let total = 0;
    for (const r of data.records) {
      if (!inScope(r, a)) continue;
      const found = {};
      let ok = true;
      for (const [path, want] of Object.entries(where)) {
        const vals = valuesAt(r, path);
        if (!matches(vals, want)) { ok = false; break; }
        found[path] = vals.slice(0, 5);
      }
      if (!ok) continue;
      total++;
      if (out.length < limit) out.push(Object.assign(brief(r), { matched: found }));
    }
    return { total, shown: out.length, records: out };
  }
  if (name === "get_record" || name === "related_records") {
    const r = data.byId.get(String(a.id || ""));
    if (!r) throw new Error(`No record with id ${a.id}`);
    if (name === "get_record") return r;
    const out = (r.relations || []).map((rel) => ({ direction: "outgoing", predicate: rel.predicate, id: rel.object,
      name: (data.byId.get(rel.object) || {}).name, section: (data.byId.get(rel.object) || {}).section,
      knowledgeLevel: rel.knowledgeLevel, quote: rel.quote }));
    for (const l of r.linkedFrom || []) {
      out.push({ direction: "incoming", predicate: l.predicate, id: l.id, name: (data.byId.get(l.id) || {}).name,
        section: (data.byId.get(l.id) || {}).section });
    }
    return out;
  }
  if (name === "find_paths") {
    const from = need(data, a.from), to = need(data, a.to);
    const max = Math.min(Math.max(parseInt(a.max_steps || 4, 10) || 4, 1), 4);
    const limit = Math.min(Math.max(parseInt(a.limit || 5, 10) || 5, 1), 10);
    const adj = edges(data), paths = [];
    let frontier = [[{ id: from }]];
    for (let depth = 0; depth < max && !paths.length && frontier.length; depth++) {
      const next = [];
      for (const path of frontier) {
        const onPath = new Set(path.map((p) => p.id));
        for (const e of adj.get(path[path.length - 1].id) || []) {
          if (onPath.has(e.id)) continue;
          const p2 = path.concat([e]);
          if (e.id === to) { if (paths.length < limit) paths.push(p2); } else if (next.length < 20000) next.push(p2);
        }
      }
      frontier = next;
    }
    return { from: label(data, from), to: label(data, to), steps: paths.length ? paths[0].length - 1 : null,
      paths: paths.map((p) => p.slice(1).map((e, i) => Object.assign({ from: p[i].id, predicate: e.predicate, direction: e.direction,
        evidenceLevel: e.level }, label(data, e.id)))), note: paths.length ? undefined : `No connection within ${max} steps` };
  }
  if (name === "shared_links") {
    const ids = Array.isArray(a.ids) ? [...new Set(a.ids.map(String))] : [];
    if (ids.length < 2 || ids.length > 6) throw new Error("Give 2 to 6 record ids");
    ids.forEach((id) => need(data, id));
    const adj = edges(data);
    const per = ids.map((id) => { const m = new Map(); for (const e of adj.get(id) || []) { if (!m.has(e.id)) m.set(e.id, []); m.get(e.id).push(e); } return m; });
    const common = [...per[0].keys()].filter((k) => !ids.includes(k) && per.every((m) => m.has(k)));
    return { records: ids.map((id) => label(data, id)), shared: common.map((k) => Object.assign(label(data, k), {
      links: Object.fromEntries(ids.map((id, i) => [id, per[i].get(k).map((e) => ({ predicate: e.predicate, direction: e.direction, evidenceLevel: e.level }))])) })) };
  }
  if (name === "neighbourhood") {
    const start = need(data, a.id);
    const steps = Math.min(Math.max(parseInt(a.steps || 1, 10) || 1, 1), 2);
    const limit = Math.min(Math.max(parseInt(a.limit || 100, 10) || 100, 1), 200);
    const adj = edges(data), seen = new Set([start]), out = { 1: [], 2: [] };
    let frontier = [start], total = 0;
    for (let d = 1; d <= steps; d++) {
      const next = [];
      for (const id of frontier) {
        for (const e of adj.get(id) || []) {
          if (seen.has(e.id)) continue;
          seen.add(e.id); next.push(e.id); total++;
          if (out[1].length + out[2].length < limit) out[d].push(Object.assign({ via: id, predicate: e.predicate, direction: e.direction, evidenceLevel: e.level }, label(data, e.id)));
        }
      }
      frontier = next;
    }
    return { record: label(data, start), total, oneStep: out[1], twoSteps: steps > 1 ? out[2] : undefined };
  }
  const e = new Error(`Unknown tool ${name}`);
  e.unknown = true;
  throw e;
}

async function handle(msg, env, base) {
  const id = msg && msg.id;
  const method = msg && msg.method;
  if (id === undefined || id === null) return null;               // a notification: no reply
  const ok = (result) => ({ jsonrpc: "2.0", id, result });
  const err = (code, message) => ({ jsonrpc: "2.0", id, error: { code, message } });
  if (method === "initialize") {
    const asked = (msg.params || {}).protocolVersion;
    return ok({ protocolVersion: VERSIONS.includes(asked) ? asked : VERSIONS[0], capabilities: { tools: {} }, serverInfo: SERVER,
      instructions: "Open, cited knowledge graph across several topics. Read-only. Not medical advice. Cite each record's url and the attribution line. Use find_paths, shared_links and neighbourhood to see how records connect, across sections." });
  }
  if (method === "ping") return ok({});
  if (method === "tools/list") return ok({ tools: TOOLS });
  if (method === "tools/call") {
    const p = msg.params || {};
    let data;
    try { data = await load(env, base); } catch (e) { return ok({ content: [{ type: "text", text: "The atlas data could not be read. Try again in a minute." }], isError: true }); }
    try {
      const result = runTool(data, p.name, p.arguments);
      let text = JSON.stringify({ attribution: data.attribution, result }, null, 1);
      if (text.length > MAX_TEXT) text = text.slice(0, MAX_TEXT) + "\n… (cut: ask for fewer records)";
      return ok({ content: [{ type: "text", text }], isError: false });
    } catch (e) {
      if (e.unknown) return err(-32602, e.message);
      return ok({ content: [{ type: "text", text: e.message }], isError: true });
    }
  }
  return err(-32601, `Method not found: ${method}`);
}

function json(body, status, extra) {
  return new Response(body === null ? null : JSON.stringify(body), { status,
    headers: Object.assign({ "Content-Type": "application/json", "Cache-Control": "no-store" }, CORS, extra || {}) });
}

export async function onRequest(context, keys = KEYS) {
  const { request, env, params } = context;
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
  if (!(await allowed(keyFrom(request, params), keys))) {
    return json({ error: "A valid access key is needed. Ask the site owner for one." }, 401);
  }
  if (request.method === "GET") return json({ error: "Use POST (MCP over HTTP). This connector does not stream." }, 405, { Allow: "POST, OPTIONS" });
  if (request.method !== "POST") return json({ error: "Method not allowed" }, 405, { Allow: "POST, OPTIONS" });
  let msg;
  try { msg = await request.json(); } catch (e) { return json({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }, 400); }
  const base = new URL(request.url).origin;
  if (Array.isArray(msg)) {
    const replies = (await Promise.all(msg.map((m) => handle(m, env, base)))).filter(Boolean);
    return replies.length ? json(replies, 200) : json(null, 202);
  }
  const reply = await handle(msg, env, base);
  return reply ? json(reply, 200) : json(null, 202);
}

export const _test = { runTool, valuesAt, sha256, load, reset: () => { cache = null; } };
// Shared with the keyed API (functions/api/v2/): the same tools over plain HTTP.
export const engine = { runTool, load, TOOLS };
