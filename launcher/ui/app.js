// Atlas launcher screens. Plain JavaScript: hash routing, every dynamic text escaped, typed values kept across
// re-renders, nothing re-rendered while an input has focus, failed tasks never retried automatically.
"use strict";
const TOKEN = document.querySelector('meta[name="launcher-token"]').content;
const S = { status: null, task: null, view: "new", form: {}, error: "", busy: false, result: null, mode: "section" };

const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const $ = (sel) => document.querySelector(sel);
const KIND = { condition: "Condition", related_condition: "Related condition", anatomy: "Body part" };

async function api(path, body) {
  const opt = { headers: { "X-Launcher-Token": TOKEN, "Content-Type": "application/json" } };
  if (body !== undefined) { opt.method = "POST"; opt.body = JSON.stringify(body); }
  const r = await fetch("/api/" + path, opt);
  const data = await r.json().catch(() => ({ error: "No answer from the launcher. Is it still running?" }));
  if (!r.ok) throw new Error(data.error || "The launcher refused the request.");
  return data;
}

async function run(name, body) {
  S.busy = true; S.error = ""; render();
  try {
    await api(name, body);
    for (;;) {
      await new Promise((res) => setTimeout(res, 700));
      const t = await api("task");
      if (t.state === "done") { S.busy = false; return t.result; }
      if (t.state === "failed") throw new Error(t.error);
    }
  } catch (e) {
    S.busy = false; S.error = e.message; render(); throw e;
  }
}

async function refresh() {
  try { S.status = await api("status"); S.error = S.error || ""; }
  catch (e) { S.error = e.message; }
  render();
}

function keep() {
  document.querySelectorAll("[data-f]").forEach((el) => { S.form[el.dataset.f] = el.value; });
}
function val(k, d) { return S.form[k] != null ? S.form[k] : (d == null ? "" : d); }

function statusLine(ok, text) {
  const cls = ok === true ? "success" : ok === false ? "danger" : "warning";
  return `<span class="cn-status cn-status--${cls}"><span class="cn-dot cn-dot--${cls}"></span>${esc(text)}</span>`;
}

function errorBox() {
  if (!S.error) return "";
  return `<div class="cn-callout cn-callout--warning" role="alert"><span>${esc(S.error)}</span></div>
    <details class="cn-details"><summary>Show technical log</summary><pre class="cn-log" id="log">Loading…</pre></details>`;
}

// ---- Connect ----------------------------------------------------------------------------------------------------
function viewConnect() {
  const st = S.status || { settings: {} };
  const s = st.settings || {};
  return `<div><p class="cn-eyebrow">Connect</p><h1 class="cn-h1">Connect the model and GitHub</h1>
    <p class="cn-lede">The launcher asks a language model to propose a new section, then opens one pull request on GitHub.
    Keys are kept in this computer's keychain and never shown again.</p></div>
    ${errorBox()}
    <section class="cn-card"><h2 class="cn-h2">Language model</h2>
      <div class="cn-field"><label class="cn-label" for="mu">Model server address</label>
        <input class="cn-input" id="mu" data-f="model_url" value="${esc(val("model_url", s.model_url))}" placeholder="e.g. http://localhost:1234/v1">
        <span class="cn-help">Any OpenAI-compatible server. Hosted, with a key: for example https://openrouter.ai/api/v1. On this computer: for example http://localhost:1234/v1 (LM Studio) or http://localhost:11434/v1 (Ollama).</span></div>
      <div class="cn-field"><label class="cn-label" for="mn">Model name</label>
        <input class="cn-input" id="mn" data-f="model_name" value="${esc(val("model_name", s.model_name))}" placeholder="the model id as the server lists it"></div>
      <div class="cn-field"><label class="cn-label" for="mk">Model key (only if the server asks for one)</label>
        <input class="cn-input" id="mk" type="password" data-f="model_key" value="${esc(val("model_key"))}" placeholder="${st.model_key ? "saved" : "none"}"></div>
    </section>
    <section class="cn-card"><h2 class="cn-h2">GitHub</h2>
      <div class="cn-field"><label class="cn-label" for="rp">Repository</label>
        <input class="cn-input" id="rp" data-f="repo" value="${esc(val("repo", s.repo))}" placeholder="owner/name"></div>
      <div class="cn-field"><label class="cn-label" for="gk">GitHub key</label>
        <input class="cn-input" id="gk" type="password" data-f="github_key" value="${esc(val("github_key"))}" placeholder="${st.github_key ? "saved" : "paste the key here"}">
        <span class="cn-help">A fine-grained key for this repository only, with Contents and Pull requests set to Read and write.</span></div>
      <a class="cn-btn cn-btn--secondary" href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">Create a key on GitHub</a>
    </section>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="cn-btn cn-btn--primary" id="save" ${S.busy ? "disabled" : ""}>Save and check</button>
    </div>
    ${s.repo && st.github_key ? `<section class="cn-card"><h2 class="cn-h2">Nightly drafting on this computer</h2>
      <p>Once a day this computer drafts new summaries for ${esc(s.repo)} with the model above and sends them to the site for your review: at ${esc(st.job_time || "03:37")} if it is on, otherwise as soon as it is on. Keep the model server running.</p>
      <div class="cn-field"><label class="cn-label" for="hc">Checking model (recommended, another model family on the same server)</label>
        <input class="cn-input" id="hc" data-f="hub_checker" value="${esc(val("hub_checker"))}" placeholder="a model from another family than the drafting model"></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="cn-btn ${st.hub_job && st.hub_job.installed ? "cn-btn--secondary" : "cn-btn--primary"}" id="hubjob" ${S.busy || !(st.connections && st.connections.ok) ? "disabled" : ""}>${st.hub_job && st.hub_job.installed ? "Set up again" : "Set up the nightly job"}</button>
        <button class="cn-btn cn-btn--secondary" id="hubrun" ${S.busy || !(st.connections && st.connections.ok) ? "disabled" : ""}>Draft now</button></div>
      ${st.connections && st.connections.ok ? "" : `<p class="cn-help">Available once Save and check shows both connections working.</p>`}
      <p>${st.hub_job && st.hub_job.installed ? statusLine(true, "Nightly job set up on this computer") : ""}</p>
      ${localLine(st.hub_job && st.hub_job.last)}
    </section>` : ""}
    ${S.result && S.result.kind === "connections" ? `<section class="cn-card"><h2 class="cn-h2">Check</h2>
      <p>${statusLine(S.result.model === "ok", S.result.model === "ok" ? "Model answers" : S.result.model)}</p>
      <p>${statusLine(S.result.github === "ok", S.result.github === "ok" ? "GitHub repository reachable" : S.result.github)}</p></section>` : ""}`;
}

async function saveConnect() {
  keep();
  const body = { model_url: S.form.model_url || "", model_name: S.form.model_name || "", repo: S.form.repo || "",
                 github_key: S.form.github_key || "", model_key: S.form.model_key || "" };
  try {
    await run("settings", body);
    S.form.github_key = ""; S.form.model_key = "";
    const res = await run("check-connections", {});
    S.result = { kind: "connections", ...res };
  } catch (e) { /* shown */ }
  await refresh();
}

// ---- New section: step 1 Topic, step 5 First build -------------------------------------------------------------
function stepRow(n, title, note, state) {
  if (state === "done") return `<li class="cn-step"><svg class="cn-icon-done" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5 9-10"></path></svg><span class="cn-step-text"><strong>${esc(title)}</strong><span class="cn-step-note"> · ${esc(note)}</span></span></li>`;
  if (state === "current") return `<li class="cn-step cn-card--current"><span class="cn-step-num">${n}</span><span class="cn-step-text"><strong>${esc(title)}</strong><span class="cn-step-note"> · ${esc(note)}</span></span></li>`;
  return `<li class="cn-step cn-step--todo"><span class="cn-ring"></span><span class="cn-step-text"><strong>${esc(title)}</strong> · ${esc(note)}</span></li>`;
}

function checksTable(p) {
  const rows = (p.checks || []).map((c) => {
    const ok = c.status === "exact" ? true : c.blocks ? false : null;
    return `<tr><td>${esc(c.item)}</td><td>${statusLine(ok, c.status)}</td><td>${esc(c.note)}</td></tr>`;
  }).join("");
  return `<div class="cn-table-wrap"><table class="cn-table"><thead><tr><th>Item</th><th>Check</th><th>What it means</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function proposalForm(p) {
  const f = (k, label, v, help) => `<div class="cn-field"><label class="cn-label" for="p-${k}">${esc(label)}</label>
    <input class="cn-input" id="p-${k}" data-f="p.${k}" value="${esc(val("p." + k, v))}">${help ? `<span class="cn-help">${esc(help)}</span>` : ""}</div>`;
  const related = (p.related || []).map((r, i) => `<tr><td><input class="cn-input" data-f="p.related.${i}.name" value="${esc(val(`p.related.${i}.name`, r.name))}" aria-label="Name"></td>
      <td><input class="cn-input" data-f="p.related.${i}.code" value="${esc(val(`p.related.${i}.code`, r.code))}" aria-label="Code"></td>
      <td>${esc(KIND[r.kind] || r.kind)}</td></tr>`).join("");
  return `<section class="cn-card"><h2 class="cn-h2">Review the proposal</h2>
      ${f("title", "Site title", p.title)}${f("tagline", "Tagline", p.tagline)}${f("subject", "Subject (short)", p.subject)}
      ${f("central.name", "Central record", p.central.name)}${f("central.code", "Its standard code", p.central.code, "MONDO, HP or UBERON; checked in the Ontology Lookup Service.")}
      ${f("trials_query", "ClinicalTrials.gov search", p.trials_query)}${f("paper_terms", "Paper title terms (comma-separated)", (p.paper_terms || []).join(", "))}
      ${f("urgent_care.text", "When to seek urgent care", p.urgent_care.text, "Plain words from a public-health page; leave empty only if the topic is not a medical condition.")}
      ${f("urgent_care.source_url", "Its source page", p.urgent_care.source_url)}
      <h3 class="cn-h3">Related records</h3>
      <div class="cn-table-wrap"><table class="cn-table"><thead><tr><th>Name</th><th>Code</th><th>Kind</th></tr></thead><tbody>${related}</tbody></table></div>
      <div><button class="cn-btn cn-btn--secondary" id="recheck" ${S.busy ? "disabled" : ""}>Check codes again</button></div>
    </section>
    <section class="cn-card"><h2 class="cn-h2">Checks</h2>${checksTable(p)}</section>`;
}

function editedProposal(p) {
  keep();
  const q = JSON.parse(JSON.stringify(p));
  const g = (k, d) => (S.form["p." + k] != null ? S.form["p." + k] : d);
  q.title = g("title", q.title); q.tagline = g("tagline", q.tagline); q.subject = g("subject", q.subject);
  q.central.name = g("central.name", q.central.name); q.central.code = g("central.code", q.central.code);
  q.trials_query = g("trials_query", q.trials_query);
  q.paper_terms = String(g("paper_terms", (q.paper_terms || []).join(", "))).split(",").map((t) => t.trim()).filter(Boolean);
  q.urgent_care.text = g("urgent_care.text", q.urgent_care.text); q.urgent_care.source_url = g("urgent_care.source_url", q.urgent_care.source_url);
  (q.related || []).forEach((r, i) => { r.name = g(`related.${i}.name`, r.name); r.code = g(`related.${i}.code`, r.code); });
  return q;
}

function viewNew() {
  const p = S.status && S.status.proposal;
  const seg = `<div class="cn-segmented" role="group" aria-label="What to create">
      <button class="cn-segment" aria-pressed="${S.mode === "section"}" data-mode="section">Add a section to this hub</button>
      <button class="cn-segment" aria-pressed="${S.mode === "site"}" data-mode="site">Create a new site</button></div>`;
  if (S.mode === "site") {
    return `<div><p class="cn-eyebrow">New site</p><h1 class="cn-h1">Create a new Atlas site</h1>
      <p class="cn-lede">A complete site like this one, with its own repository, nightly checks, editor and website. You create the accounts and paste the keys; the launcher does the rest.</p></div>
      ${seg}${errorBox()}${viewSiteSteps(p)}${topicCard(p)}${p ? proposalForm(p) : ""}`;
  }
  const built = S.result && S.result.kind === "build";
  const steps = `<ol class="cn-steps">
    ${stepRow(1, "Topic", p ? `${p.title}: ${p.ready ? "checks passed" : "checks need attention"}` : "name the topic; the model proposes the section", p && p.ready ? "done" : "current")}
    ${stepRow(2, "First build", built ? "pull request opened" : "one pull request; tick Ship it to switch the section on", built ? "done" : p && p.ready ? "current" : "todo")}
  </ol>`;
  const topic = topicCard(p);
  const build = p ? `<section class="cn-card ${p.ready && !built ? "cn-card--decision" : ""}"><h2 class="cn-h2">First build</h2>
      ${built ? `<p>${statusLine(true, "Pull request opened")}: <a href="${esc(S.result.url)}" target="_blank" rel="noopener">${esc(S.result.url)}</a></p>
        <p class="cn-help">Tick Ship it on that page. The section goes live on the next deploy, and its nightly checks, drafts and backfill start the next night.</p>`
      : p.ready ? `<p>Creates the section's settings, its evidence fields, ${esc((p.related || []).filter((r) => r.code).length + 1)} starter records and switches it on in the hub, as one pull request.</p>
        <button class="cn-btn cn-btn--primary" id="build" ${S.busy ? "disabled" : ""}>Create the pull request</button>`
      : `<p>${statusLine(false, "Blocked")}: fix the checks marked in red above, then check the codes again.</p>`}
    </section>` : "";
  return `<div><p class="cn-eyebrow">New section</p><h1 class="cn-h1">Add a section to the hub</h1>
    <p class="cn-lede">Name a topic. The launcher proposes its settings and starter records, checks every standard code, and opens one pull request.</p></div>
    ${seg}${errorBox()}${steps}${topic}${p ? proposalForm(p) : ""}${build}`;
}

function topicCard(p) {
  return `<section class="cn-card"><h2 class="cn-h2">1. Topic</h2>
      <div class="cn-field"><label class="cn-label" for="tp">Topic</label><input class="cn-input" id="tp" data-f="topic" value="${esc(val("topic"))}" placeholder="e.g. long COVID"></div>
      <div class="cn-field"><label class="cn-label" for="cd">Standard code, if you know it</label><input class="cn-input" id="cd" data-f="code" value="${esc(val("code"))}" placeholder="e.g. UBERON:0035818"></div>
      <div class="cn-field"><label class="cn-label" for="sid">Short address name</label><input class="cn-input" id="sid" data-f="section_id" value="${esc(val("section_id"))}" placeholder="e.g. long COVID"></div>
      <div><button class="cn-btn ${p ? "cn-btn--secondary" : "cn-btn--primary"}" id="propose" ${S.busy ? "disabled" : ""}>${S.busy ? "Working…" : p ? "Propose again" : "Propose"}</button></div>
    </section>`;
}

// ---- New site: steps 2 GitHub, 3 Hosting, 4 Approvals, 5 First build ------------------------------------------------
function copyField(label, value) {
  return `<div class="cn-field"><span class="cn-label">${esc(label)}</span><div class="cn-copy"><code>${esc(value)}</code>
    <button class="cn-btn cn-btn--secondary cn-btn--sm" data-copy="${esc(value)}">Copy</button></div></div>`;
}

function localLine(r) {
  if (!r) return "";
  if (r.error) return `<p>${statusLine(false, "Last run " + esc(r.time) + ": " + esc(r.error))}</p>`;
  const parts = (r.sections || []).map((x) => x.error ? `${esc(x.id)}: ${esc(x.error)}` : x.note ? `${esc(x.id)}: ${esc(x.note)}`
    : `${esc(x.id)}: ${x.drafts || 0} drafts${x.uploaded ? " sent for review" : ""}`);
  const bad = (r.sections || []).some((x) => x.error);
  return `<p>${statusLine(!bad, "Last run " + esc(r.time) + " — " + (parts.join("; ") || "nothing to draft"))}</p>`;
}

function viewSiteSteps(p) {
  const st = S.status || {};
  const site = st.site || {};
  const ready = p && p.ready;
  const model = site.model || null;
  const step = !ready ? 1 : !site.github ? 2 : !site.live ? 3 : !site.editor ? 4 : !model ? 5 : !site.first_run ? 7 : 8;
  const rows = `<ol class="cn-steps">
    ${stepRow(1, "Topic", p ? `${p.title}: ${p.ready ? "checks passed" : "checks need attention"}` : "name the topic; the model proposes the site", ready ? "done" : "current")}
    ${stepRow(2, "GitHub", site.github ? `${site.repo} filled with the engine and the topic` : "your account and a key; the launcher creates the repository", site.github ? "done" : step === 2 ? "current" : "todo")}
    ${stepRow(3, "Hosting", site.live ? `live at ${site.address}` : "connect Cloudflare Pages (free) to the repository", site.live ? "done" : step === 3 ? "current" : "todo")}
    ${stepRow(4, "Editor", site.editor ? "editor key checked; sign in at /admin/" : "a key for the editor, limited to this site", site.editor ? "done" : step === 4 ? "current" : "todo")}
    ${stepRow(5, "Model", model ? `${model.where === "hosted" ? "hosted service" : "this computer"}: ${model.model}` : "the language model that drafts summaries: hosted or on this computer", model ? "done" : step === 5 ? "current" : "todo")}
    ${stepRow(6, "Approvals (optional)", "one-tick merging with the Ship it app", st.wizard ? "done" : "todo")}
    ${stepRow(7, "First build", site.first_run ? "first nightly run started" : "start the first nightly check and review", site.first_run ? "done" : step === 7 ? "current" : "todo")}
  </ol>`;
  if (!ready) return rows;
  const gh = `<section class="cn-card ${step === 2 ? "cn-card--current" : ""}"><h2 class="cn-h2">2. GitHub</h2>
      <p>You need a free GitHub account and a key that lets the launcher create the site's repository.</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <a class="cn-btn cn-btn--secondary" href="https://github.com/signup" target="_blank" rel="noopener">Create a GitHub account</a>
        <a class="cn-btn cn-btn--secondary" href="${esc(st.site_key_url || "#")}" target="_blank" rel="noopener">Create a key on GitHub</a></div>
      <p class="cn-help">On GitHub's page: under Repository access choose <strong>All repositories</strong>; the permissions are filled in. Click Generate token and copy it.</p>
      <div class="cn-field"><label class="cn-label" for="sk">Paste the key</label>
        <input class="cn-input" id="sk" type="password" data-f="site_key" value="${esc(val("site_key"))}" placeholder="${st.site_key ? "saved" : "paste the key here"}"></div>
      <div><button class="cn-btn cn-btn--secondary" id="sitekey" ${S.busy ? "disabled" : ""}>Check the key</button>
        ${site.login ? statusLine(true, `Signed in as ${site.login}`) : ""}</div>
      <div class="cn-field"><label class="cn-label" for="rn">Repository name</label>
        <input class="cn-input" id="rn" data-f="repo_name" value="${esc(val("repo_name", p.id))}"></div>
      <div class="cn-field"><label class="cn-label" for="ro">Organisation (leave empty for your own account)</label>
        <input class="cn-input" id="ro" data-f="repo_owner" value="${esc(val("repo_owner"))}"></div>
      <label class="cn-check"><input type="checkbox" id="rpriv" ${val("repo_private", "true") === "true" ? "checked" : ""}> Private repository (the website is public either way)</label>
      <div><button class="cn-btn ${step === 2 ? "cn-btn--primary" : "cn-btn--secondary"}" id="sitegh" ${S.busy ? "disabled" : ""}>${site.github ? "Fill the repository again" : "Create the repository"}</button></div>
      ${site.github ? `<p>${statusLine(true, "Repository ready")}: <a href="https://github.com/${esc(site.repo)}" target="_blank" rel="noopener">${esc(site.repo)}</a></p>` : ""}
    </section>`;
  const h = st.hosting;
  const host = site.github && h ? `<section class="cn-card ${step === 3 ? "cn-card--current" : ""}"><h2 class="cn-h2">3. Hosting</h2>
      <ol>${h.steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>
      <a class="cn-btn cn-btn--secondary" href="${esc(h.open)}" target="_blank" rel="noopener">Open Cloudflare Pages</a>
      ${Object.entries(h.values).map(([k, v]) => copyField(k, v)).join("")}
      <div><button class="cn-btn ${step === 3 ? "cn-btn--primary" : "cn-btn--secondary"}" id="sitelive" ${S.busy ? "disabled" : ""}>Check the site</button>
        ${site.live === false ? statusLine(null, `Not answering yet at ${site.address}; wait for the first deploy and check again`) : site.live ? statusLine(true, `Live at ${site.address}`) : ""}</div>
    </section>` : "";
  const editor = site.github ? `<section class="cn-card ${step === 4 ? "cn-card--current" : ""}"><h2 class="cn-h2">4. Editor</h2>
      <p>The editor at <strong>/admin/</strong> is where you change records and texts in the browser. It signs in with its own GitHub key that can only touch this site's repository.</p>
      <a class="cn-btn cn-btn--secondary" href="${esc(st.editor_key_url || "#")}" target="_blank" rel="noopener">Create the editor key on GitHub</a>
      <p class="cn-help">On GitHub's page: under Repository access choose <strong>Only select repositories</strong> and pick <strong>${esc((site.repo || "").split("/")[1] || "")}</strong>. Contents and Pull requests are already set to Read and write (Pull requests lets the editor approve drafts). Click Generate token and copy it. Keep it in your password manager: you paste it again when the editor asks you to sign in.</p>
      <div class="cn-field"><label class="cn-label" for="ek">Paste the editor key to check it (not kept here)</label>
        <input class="cn-input" id="ek" type="password" data-f="editor_key" value="${esc(val("editor_key"))}" placeholder="paste the key here"></div>
      <div><button class="cn-btn ${step === 4 ? "cn-btn--primary" : "cn-btn--secondary"}" id="siteed" ${S.busy ? "disabled" : ""}>Check the editor key</button>
        ${site.editor ? statusLine(true, "Key opens the repository; the editor saves to the edits branch") : ""}</div>
      ${site.editor && site.address ? `<p>Open the editor: <a href="${esc(site.address)}/admin/" target="_blank" rel="noopener">${esc(site.address)}/admin/</a>, choose Sign in with token and paste the key. Approve the nightly drafts at <a href="${esc(site.address)}/admin/review/" target="_blank" rel="noopener">${esc(site.address)}/admin/review/</a>.</p>` : ""}
    </section>` : "";
  const places = st.model_places || {};
  const where = val("model_where", model ? model.where : "hosted");
  const pl = places[where] || {};
  const mdl = site.github ? `<section class="cn-card ${step === 5 ? "cn-card--current" : ""}"><h2 class="cn-h2">5. Model</h2>
      <p>A language model drafts the plain-language summaries every night; a person approves each one before it is published. Choose where it runs.</p>
      <div class="cn-segmented" role="group" aria-label="Where the model runs">
        <button class="cn-segment" aria-pressed="${where === "hosted"}" data-where="hosted">A hosted model service</button>
        <button class="cn-segment" aria-pressed="${where === "local"}" data-where="local">A model on this computer</button></div>
      <p class="cn-help">${where === "hosted"
        ? "Any OpenAI-compatible service you have a key for, for example OpenRouter. Drafting then runs every night on GitHub's servers; this computer can be off."
        : "A model server on this computer, for example LM Studio or Ollama. Drafting then needs this computer on, with the model server running."}</p>
      <div class="cn-field"><label class="cn-label" for="mwu">Model service address</label>
        <input class="cn-input" id="mwu" data-f="model_where_url" value="${esc(val("model_where_url", model ? model.url : pl.url))}"></div>
      <div class="cn-field"><label class="cn-label" for="mwm">Model name</label>
        <input class="cn-input" id="mwm" data-f="model_where_name" value="${esc(val("model_where_name", model ? model.model : ""))}" placeholder="exactly as the service lists it"></div>
      <div class="cn-field"><label class="cn-label" for="mwc">Checking model (recommended)</label>
        <input class="cn-input" id="mwc" data-f="model_where_checker" value="${esc(val("model_where_checker", model ? model.checker || "" : ""))}" placeholder="${where === "hosted" ? "a second model on the same service" : "a second model on the same model server"}">
        <span class="cn-help">Every night a second model, from another model family (one family drafts, another checks), compares each published summary with its sources and flags differences for you. ${where === "hosted" ? "It uses the same key." : "Both models run on this computer; the server must have both loaded or able to load them."}</span></div>
      <div class="cn-field"><label class="cn-label" for="mwk">Model key ${where === "hosted" ? "" : "(only if your model server asks for one)"}</label>
        <input class="cn-input" id="mwk" type="password" data-f="model_where_key" value="${esc(val("model_where_key"))}" placeholder="${where === "hosted" ? "sent to GitHub encrypted, not kept here" : "kept in this Mac's Keychain"}">
        ${pl.key_page ? `<span class="cn-help"><a href="${esc(pl.key_page)}" target="_blank" rel="noopener">Create a key on the service</a></span>` : ""}</div>
      <div><button class="cn-btn ${step === 5 ? "cn-btn--primary" : "cn-btn--secondary"}" id="sitemodel" ${S.busy ? "disabled" : ""}>Test and save</button>
        ${model ? statusLine(true, "Model answers; saved on the repository") : ""}</div>
      ${model && model.where === "hosted" ? `<h3 class="cn-h3">Model key on GitHub</h3>
        ${model.secret === true ? "" : `<p>Paste the key above and click Test and save: the launcher sends it to GitHub encrypted. If that does not work on this computer, use GitHub's page: paste the name below, paste the key under Secret, then click Add secret.</p>
        <a class="cn-btn cn-btn--secondary" href="${esc(st.secret_page)}" target="_blank" rel="noopener">Open GitHub's secret page</a>
        ${copyField("Name", st.secret_name || "DRAFTER_API_KEY")}`}
        <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="cn-btn cn-btn--secondary" id="sitesecret" ${S.busy ? "disabled" : ""}>Check it is saved</button>
          <button class="cn-btn cn-btn--secondary" id="sitedraft" ${S.busy || model.secret === false ? "disabled" : ""}>Draft now</button></div>
        <p>${model.secret === true ? statusLine(true, "Key saved on GitHub") : model.secret === false ? statusLine(false, "Not saved yet") : statusLine(null, "Could not check; make sure you clicked Add secret")}
          ${site.drafted ? statusLine(true, "Drafting run started") : ""}</p>` : ""}
      ${model && model.where === "local" ? `<h3 class="cn-h3">Nightly drafting on this computer</h3>
        <p>Once a day this computer drafts new summaries with your model and sends them to the site for your review: at ${esc(st.job_time || "03:37")} if it is on, otherwise as soon as it is on. Keep the model server running.</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="cn-btn ${site.local_job ? "cn-btn--secondary" : "cn-btn--primary"}" id="sitelocaljob" ${S.busy ? "disabled" : ""}>${site.local_job ? "Set up again" : "Set up the nightly job"}</button>
          <button class="cn-btn cn-btn--secondary" id="sitelocalrun" ${S.busy ? "disabled" : ""}>Draft now</button></div>
        <p>${site.local_job ? statusLine(true, "Nightly job set up on this computer") : ""} ${site.local_started ? statusLine(true, "Drafting started; the result shows here when it ends") : ""}</p>
        ${localLine(st.local_status)}` : ""}
    </section>` : "";
  const appr = site.github ? `<section class="cn-card"><h2 class="cn-h2">6. Approvals (optional)</h2>
      <p>Lets you publish reviewed changes with one tick (the Ship it app). Without it, you merge with GitHub's own Merge button.</p>
      <div><button class="cn-btn cn-btn--secondary" id="siteappr" ${S.busy ? "disabled" : ""}>Open the Ship it setup</button>
        ${st.wizard ? `<a href="${esc(st.wizard)}" target="_blank" rel="noopener">${esc(st.wizard)}</a>` : ""}</div>
    </section>` : "";
  const run = site.github ? `<section class="cn-card ${step === 7 ? "cn-card--decision" : ""}"><h2 class="cn-h2">7. First build</h2>
      <p>Runs the first nightly check now: it reads the trial and paper sources and opens the first review pull request.</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="cn-btn ${step === 7 ? "cn-btn--primary" : "cn-btn--secondary"}" id="siterun" ${S.busy ? "disabled" : ""}>Start the first run</button>
        <button class="cn-btn cn-btn--secondary" id="siterunst" ${S.busy || !site.first_run ? "disabled" : ""}>Check its progress</button></div>
      ${site.run ? `<p>${statusLine(site.run.result === "success" ? true : site.run.result === "failure" ? false : null, site.run.result || site.run.status)} <a href="${esc(site.run.url)}" target="_blank" rel="noopener">open the run</a></p>` : ""}
      ${site.live ? `<p>Your site: <a href="${esc(site.address)}" target="_blank" rel="noopener">${esc(site.address)}</a> (test mode: hidden from search engines until you launch it).</p>` : ""}
    </section>` : "";
  return rows + gh + host + editor + mdl + appr + run;
}

// ---- Sections (control page) -------------------------------------------------------------------------------------
function viewSections() {
  const c = S.status && S.status.control;
  if (!c) return `<div><p class="cn-eyebrow">Sections</p><h1 class="cn-h1">Sections</h1></div>${errorBox()}
    <section class="cn-card"><p>Connect GitHub first to see the sections. <a href="#connect">Connect</a></p></section>`;
  const rows = c.sections.map((s) => `<tr><td><strong>${esc(s.id)}</strong></td>
      <td>${statusLine(s.enabled ? true : null, s.enabled ? "On" : "Off")}</td>
      <td class="cn-num">${s.records == null ? "not read" : esc(s.records)}</td>
      <td>${s.reviews.length ? s.reviews.map((r) => `<a href="${esc(r.url)}" target="_blank" rel="noopener">#${esc(r.number)}</a>`).join(" ") : "none"}</td></tr>`).join("");
  const n = c.nightly;
  return `<div><p class="cn-eyebrow">Sections</p><h1 class="cn-h1">Sections</h1>
    <p class="cn-lede">Every section of the hub, its records and the reviews waiting for you.</p></div>${errorBox()}
    <div class="cn-grid">
      <section class="cn-card"><p class="cn-eyebrow">Live</p><p class="cn-h3">${esc(c.sections.filter((s) => s.enabled).length)} sections on</p></section>
      <section class="cn-card"><p class="cn-eyebrow">Last nightly run</p><p>${n ? `${statusLine(n.result === "success" ? true : n.result === "failure" ? false : null, n.result)} <a href="${esc(n.url)}" target="_blank" rel="noopener">${esc((n.when || "").replace("T", " ").slice(0, 16))} UTC</a>` : "none yet"}</p></section>
      <section class="cn-card"><p class="cn-eyebrow">Waiting for you</p><p class="cn-h3">${esc(c.sections.reduce((a, s) => a + s.reviews.length, 0))} reviews</p></section>
    </div>
    <div class="cn-table-wrap"><table class="cn-table"><thead><tr><th>Section</th><th>State</th><th>Records</th><th>Open reviews</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${c.errors.length ? `<details class="cn-details"><summary>Some parts could not be read</summary><pre class="cn-log">${esc(c.errors.join("\n"))}</pre></details>` : ""}`;
}

// ---- shell ---------------------------------------------------------------------------------------------------------
function render() {
  keep();
  S.view = (location.hash || "#new").slice(1);
  if (!["new", "sections", "connect"].includes(S.view)) S.view = "new";
  document.querySelectorAll("[data-nav]").forEach((a) => { if (a.dataset.nav === S.view) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
  const st = S.status;
  // Done only after Save and check passed both connections with the current settings.
  const cx = st && st.connections;
  $("#nav-connect").textContent = !st ? "" : cx && cx.ok ? "Done" : cx ? "Check failed" : "To do";
  $("#main").innerHTML = S.view === "connect" ? viewConnect() : S.view === "sections" ? viewSections() : viewNew();
  S.rendered = true;
  bind();
  if (S.error && $("#log")) api("log").then((l) => { if ($("#log")) $("#log").textContent = l.lines.join("\n"); }).catch(() => {});
}

function bind() {
  const on = (id, fn) => { const el = $("#" + id); if (el) el.addEventListener("click", fn); };
  on("save", saveConnect);
  on("propose", async () => { keep(); S.result = null; try { await run("propose", { topic: S.form.topic, code: S.form.code, section_id: S.form.section_id }); Object.keys(S.form).filter((k) => k.startsWith("p.")).forEach((k) => delete S.form[k]); } catch (e) { /* shown */ } refresh(); });
  on("recheck", async () => { const q = editedProposal(S.status.proposal); try { await run("check", { proposal: q }); } catch (e) { /* shown */ } refresh(); });
  on("build", async () => { try { const r = await run("build", {}); S.result = { kind: "build", ...r }; } catch (e) { /* shown */ } refresh(); });
  document.querySelectorAll("[data-mode]").forEach((b) => b.addEventListener("click", () => { keep(); S.mode = b.dataset.mode; S.error = ""; render(); }));
  document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", () => { navigator.clipboard && navigator.clipboard.writeText(b.dataset.copy); b.textContent = "Copied"; }));
  const task = (id, name, body) => on(id, async () => { keep(); try { await run(name, typeof body === "function" ? body() : body || {}); } catch (e) { /* shown */ } refresh(); });
  task("sitekey", "site-key", () => ({ key: S.form.site_key || "" }));
  task("sitegh", "site-github", () => ({ name: S.form.repo_name || "", owner: S.form.repo_owner || "", private: ($("#rpriv") || {}).checked !== false }));
  task("sitelive", "site-live");
  task("siteappr", "site-approvals");
  task("siterun", "site-first-run");
  task("siterunst", "site-run-status");
  task("siteed", "site-editor-key", () => { const k = S.form.editor_key || ""; S.form.editor_key = ""; if ($("#ek")) $("#ek").value = ""; return { key: k }; });
  task("sitemodel", "site-model", () => { const k = S.form.model_where_key || ""; S.form.model_where_key = ""; if ($("#mwk")) $("#mwk").value = "";
    return { where: S.form.model_where || ((S.status.site || {}).model || {}).where || "hosted", url: S.form.model_where_url || "", model: S.form.model_where_name || "", checker: S.form.model_where_checker || "", key: k }; });
  task("sitelocaljob", "site-local-job");
  task("hubjob", "hub-local-job", () => ({ checker: S.form.hub_checker || "" }));
  task("hubrun", "hub-local-run", () => ({ checker: S.form.hub_checker || "" }));
  task("sitelocalrun", "site-local-run");
  task("sitesecret", "site-model-secret");
  task("sitedraft", "site-draft-now");
  document.querySelectorAll("[data-where]").forEach((b) => b.addEventListener("click", () => { keep(); S.form.model_where = b.dataset.where;
    const pl = ((S.status || {}).model_places || {})[b.dataset.where] || {}; S.form.model_where_url = pl.url || ""; if ($("#mwu")) $("#mwu").value = pl.url || ""; render(); }));
}

window.addEventListener("hashchange", () => { S.error = ""; render(); });
refresh();
