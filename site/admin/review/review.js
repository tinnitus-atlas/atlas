// Approve drafts: one screen per section; each nightly run listed with its date; open a run to see every proposal
// with its screener note, evidence and source links, and choose Approve, Maybe later or Decline. "Save and publish"
// sets the boxes in the run's review and ticks Ship it, so the approved items go live through the usual checks.
// Signs in with the editor's own key (the one the editor uses); the key stays in this browser tab and is sent only
// to GitHub's API.
(function () {
  "use strict";
  var L = window.ReviewLib, app = document.getElementById("app"), signout = document.getElementById("signout");
  var KEY = "approve-drafts.key", API = "https://api.github.com";
  var state = { repo: null, token: null, runs: {}, names: {} };

  function el(html) { var d = document.createElement("div"); d.innerHTML = html; return d.firstElementChild; }
  function esc(s) { return L.escapeHtml(s); }

  function storedToken() {
    try { var k = sessionStorage.getItem(KEY); if (k) { return k; } } catch (e) {}
    // The editor (Sveltia CMS) keeps its own sign-in in this browser; reuse it so there is nothing to sign in twice.
    try { var u = JSON.parse(localStorage.getItem("sveltia-cms.user") || "null"); if (u && u.token) { return u.token; } } catch (e) {}
    return null;
  }

  function call(method, path, body) {
    return fetch(API + path, {
      method: method,
      headers: { "Authorization": "Bearer " + state.token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined, cache: "no-store"
    }).then(function (r) {
      if (!r.ok) { var e = new Error("GitHub answered " + r.status); e.status = r.status; throw e; }
      return r.status === 204 ? {} : r.json();
    });
  }

  function keyHelp() {
    var name = state.repo ? state.repo.split("/")[1] : "this site";
    return '<p class="muted">The key needs <strong>Contents</strong> and <strong>Pull requests</strong>, both ' +
      '<strong>Read and write</strong>, for the repository <strong>' + esc(name) + '</strong> only. To add ' +
      '<strong>Pull requests</strong> to your editor key: open <a href="https://github.com/settings/personal-access-tokens" ' +
      'target="_blank" rel="noopener">GitHub, Fine-grained tokens</a>, click the editor key, click <strong>Edit</strong>, ' +
      'under <strong>Permissions</strong> click <strong>Add permissions</strong>, choose <strong>Pull requests</strong>, ' +
      'set it to <strong>Read and write</strong>, then click <strong>Update</strong>.</p>';
  }

  function showSignIn(message) {
    signout.hidden = true;
    app.innerHTML = "";
    var box = el('<div class="card" style="padding:18px 20px"><h2 style="margin-top:0">Sign in</h2>' +
      (message ? '<p class="msg bad">' + esc(message) + "</p>" : "") +
      '<p>Paste the editor key (the same key you use to sign in to the editor).</p>' +
      '<p><input type="password" id="key" autocomplete="off" placeholder="github_pat_…"></p>' +
      '<p><button class="btn primary" id="go">Sign in</button></p>' + keyHelp() + "</div>");
    app.appendChild(box);
    box.querySelector("#go").onclick = function () {
      var k = box.querySelector("#key").value.trim();
      if (!k) { return; }
      state.token = k;
      try { sessionStorage.setItem(KEY, k); } catch (e) {}
      load();
    };
  }

  function tabs(active) {
    var bar = el('<div class="tabs"><button class="tab" data-t="runs">Runs to review</button>' +
      '<button class="tab" data-t="all">All suggestions</button></div>');
    bar.querySelectorAll(".tab").forEach(function (b) {
      if (b.dataset.t === active) { b.classList.add("on"); }
      b.onclick = function () { location.hash = b.dataset.t === "all" ? "all" : ""; if (b.dataset.t === "all") { loadArchive(); } else { load(); } };
    });
    return bar;
  }

  function load() {
    app.innerHTML = '<p class="muted">Loading the open reviews…</p>';
    call("GET", "/repos/" + state.repo + "/pulls?state=open&per_page=100").then(function (prs) {
      signout.hidden = false;
      render(prs.filter(function (p) { return L.parseTitle(p.title); }));
      app.insertBefore(tabs("runs"), app.firstChild);
    }).catch(function (e) {
      if (e.status === 401 || e.status === 403 || e.status === 404) {
        try { sessionStorage.removeItem(KEY); } catch (x) {}
        showSignIn("That key cannot read this site's repository. Check that it is the editor key and has not expired.");
      } else {
        app.innerHTML = '<p class="msg bad">Could not reach GitHub (' + esc(e.message) + '). Try again in a minute.</p>';
      }
    });
  }

  function render(prs) {
    app.innerHTML = "";
    if (!prs.length) {
      app.appendChild(el('<div class="card" style="padding:18px 20px"><p style="margin:0">Nothing to approve. ' +
        "New drafts appear here after the nightly run.</p></div>"));
      return;
    }
    var bySection = {};
    prs.forEach(function (p) {
      var t = L.parseTitle(p.title);
      (bySection[t.section] = bySection[t.section] || []).push({ pr: p, t: t });
    });
    var order = Object.keys(bySection).sort(function (a, b) { return a === "main" ? -1 : b === "main" ? 1 : a.localeCompare(b); });
    if (order.length > 1) {
      // One line per section with its count, each a jump link, so ten sections stay easy to scan.
      app.appendChild(el('<nav class="sections">' + order.map(function (sec) {
        return '<a href="#sec-' + esc(sec) + '">' + esc(L.sectionLabel(sec, state.names) || "Main section") +
          ' <span class="pill">' + bySection[sec].length + "</span></a>"; }).join("") + "</nav>"));
    }
    order.forEach(function (section) {
        var label = L.sectionLabel(section, state.names);
        if (label || order.length > 1) { app.appendChild(el('<h2 id="sec-' + esc(section) + '">' + esc(label || "Main section") + "</h2>")); }
        bySection[section].sort(function (a, b) { return b.t.date.localeCompare(a.t.date); }).forEach(function (r) {
          app.appendChild(runCard(r.pr, r.t));
        });
      });
  }

  function runCard(pr, t) {
    var label = t.date + (t.tag ? " · " + t.tag : "");
    var card = el('<details class="card run"><summary><span class="run-title">' + esc(label) + '</span>' +
      '<span class="pill">' + t.count + " drafts</span></summary><div class=\"body\"></div></details>");
    card.id = "run-" + pr.number;
    card.addEventListener("toggle", function () {
      if (card.open) { history.replaceState(null, "", "#run-" + pr.number); }
      if (card.open && !card.dataset.loaded) { card.dataset.loaded = "1"; fillRun(card.querySelector(".body"), pr.number); }
    });
    if (location.hash === "#run-" + pr.number) { setTimeout(function () { card.open = true; card.scrollIntoView(); }, 0); }
    return card;
  }

  function fillRun(body, number) {
    body.innerHTML = '<p class="muted" style="padding:0 16px">Loading…</p>';
    call("GET", "/repos/" + state.repo + "/pulls/" + number).then(function (pr) {
      var review = L.parseReview(pr.body);
      if (!review) {
        body.innerHTML = '<p class="msg bad" style="padding:0 16px">This review has hidden text that cannot be read safely. ' +
          "Open it on GitHub instead.</p>";
        return;
      }
      state.runs[number] = { body: pr.body || "", review: review, choices: {} };
      review.items.forEach(function (it) { state.runs[number].choices[it.number] = it.choice; });
      body.innerHTML = "";
      var group = null;
      review.items.forEach(function (it) {
        if (it.group !== group) { group = it.group; body.appendChild(el('<div class="group">' + esc(group || "Drafts") + "</div>")); }
        body.appendChild(itemRow(number, it));
      });
      body.appendChild(saveBar(number, review));
    }).catch(function (e) {
      body.innerHTML = '<p class="msg bad" style="padding:0 16px">Could not load this run (' + esc(e.message) + ").</p>";
    });
  }

  function itemRow(number, it) {
    var name = "c" + number + "-" + it.number;
    var details = it.details.length ? '<ul class="details">' + it.details.map(function (d) {
      return "<li>" + L.renderLine(d) + "</li>"; }).join("") + "</ul>" : "";
    var t = L.displayTitle(it.title);
    var src = L.sourceOf(it.details);
    var row = el('<div class="item"><div class="item-title">' + it.number + ". " + (src ? '<a href="' + esc(src) +
      '" target="_blank" rel="noopener noreferrer">' + esc(t.main) + "</a>" : esc(t.main)) + "</div>" +
      (t.record ? '<div class="item-record">' + esc(t.record) + "</div>" : "") +
      (it.note ? '<div class="note">' + esc(it.note) + "</div>" : "") + details +
      '<div class="choices" role="radiogroup" aria-label="Decision">' +
      (it.fence ? ["approve:Approve", "later:Maybe later", "open:Undecided", "decline:Decline"] : ["approve:Approve", "later:Maybe later", "decline:Decline"]).map(function (o) {
        var v = o.split(":")[0];
        return '<label><input type="radio" name="' + name + '" value="' + v + '"' + (it.choice === v ? " checked" : "") +
          "><span>" + (it.choice === v && v === "approve" ? "✓ " : "") + o.split(":")[1] + "</span></label>";
      }).join("") + "</div></div>");
    function paint() {
      row.querySelectorAll(".choices label").forEach(function (lab) {
        var inp = lab.querySelector("input");
        lab.className = inp.checked ? "on-" + inp.value : "";
        lab.querySelector("span").textContent = (inp.checked ? "✓ " : "") + lab.querySelector("span").textContent.replace(/^✓ /, "");
      });
    }
    row.querySelectorAll("input").forEach(function (inp) {
      inp.addEventListener("change", function () { state.runs[number].choices[it.number] = inp.value; paint(); counts(number); });
    });
    paint();
    return row;
  }

  function saveBar(number, review) {
    var bar = el('<div class="bar"><span class="msg" id="count-' + number + '"></span>' +
      '<button class="btn primary" data-publish="1">Save and publish</button>' +
      '<button class="btn" data-publish="0">Save, publish later</button><span class="msg" id="msg-' + number + '"></span></div>');
    bar.querySelectorAll("button").forEach(function (b) {
      b.onclick = function () { save(number, b.dataset.publish === "1", bar); };
    });
    setTimeout(function () { counts(number); }, 0);
    return bar;
  }

  function counts(number) {
    var c = { approve: 0, later: 0, decline: 0, open: 0 }, ch = state.runs[number].choices;
    Object.keys(ch).forEach(function (k) { c[ch[k]]++; });
    var node = document.getElementById("count-" + number);
    if (node) { node.textContent = c.approve + " approved · " + c.later + " later · " + c.decline + " declined · " + c.open + " undecided (stay open)"; }
  }

  function save(number, publish, bar) {
    var run = state.runs[number], msg = bar.querySelector("#msg-" + number);
    bar.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
    msg.className = "msg"; msg.textContent = "Saving…";
    // Never overwrite a change made elsewhere since this screen loaded the run.
    call("GET", "/repos/" + state.repo + "/pulls/" + number).then(function (pr) {
      if ((pr.body || "") !== run.body) { var e = new Error("changed"); e.changed = true; throw e; }
      if (pr.state !== "open") { var c = new Error("closed"); c.closed = true; throw c; }
      var text = L.applyChoices(run.body, run.choices, publish);
      if (text === null) { throw new Error("hidden text"); }
      return call("PATCH", "/repos/" + state.repo + "/pulls/" + number, { body: text }).then(function (done) {
        run.body = done.body || text;
      });
    }).then(function () {
      msg.className = "msg ok";
      msg.textContent = publish ? "Saved. The approved drafts go live after the checks, usually within 15 minutes."
                                : "Saved. Choose Save and publish when you are done with this run.";
    }).catch(function (e) {
      msg.className = "msg bad";
      if (e.changed) { msg.textContent = "This run changed since you opened it. Reload the page and choose again."; }
      else if (e.closed) { msg.textContent = "This run is already published or closed."; }
      else if (e.status === 403 || e.status === 404) { msg.innerHTML = "The key cannot change reviews yet." + keyHelp(); }
      else { msg.textContent = "Not saved (" + e.message + "). Try again."; }
    }).then(function () {
      bar.querySelectorAll("button").forEach(function (b) { b.disabled = false; });
    });
  }

  // All suggestions: the archive on the "suggestions" branch (kgkit/archive.py). Approve any suggestion at any time:
  // it is added to suggestions/requests.json and joins the next run of its section, ticked.
  var ARCH = { entries: [], requests: { requests: [] }, sha: null, open: {}, shown: 50 };

  function raw(path) {
    return fetch(API + "/repos/" + state.repo + "/contents/" + path + "?ref=suggestions", {
      headers: { "Authorization": "Bearer " + state.token, "Accept": "application/vnd.github.raw+json",
                 "X-GitHub-Api-Version": "2022-11-28" }, cache: "no-store"
    }).then(function (r) { if (r.status === 404) { return null; } if (!r.ok) { var e = new Error("GitHub answered " + r.status); e.status = r.status; throw e; } return r.text(); });
  }

  function loadRequests() {
    return call("GET", "/repos/" + state.repo + "/contents/suggestions/requests.json?ref=suggestions").then(function (f) {
      ARCH.sha = f.sha;
      try { ARCH.requests = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(f.content.replace(/\n/g, "")), function (c) { return c.charCodeAt(0); }))); }
      catch (e) { ARCH.requests = { requests: [] }; }
    }).catch(function (e) { if (e.status === 404) { ARCH.sha = null; ARCH.requests = { requests: [] }; } else { throw e; } });
  }

  function loadArchive() {
    app.innerHTML = '<p class="muted">Loading all suggestions…</p>';
    call("GET", "/repos/" + state.repo + "/contents/suggestions?ref=suggestions").then(function (files) {
      var names = (files || []).filter(function (f) { return /\.jsonl$/.test(f.name); }).map(function (f) { return f.path; });
      return Promise.all(names.map(raw)).then(function (texts) {
        ARCH.entries = [].concat.apply([], texts.map(L.parseArchive));
        return loadRequests();
      });
    }).then(function () {
      ARCH.open = L.openRequests(ARCH.requests, ARCH.entries);
      ARCH.shown = 50;
      renderArchive({ q: "", status: "", section: "" });
    }).catch(function (e) {
      app.innerHTML = "";
      app.appendChild(tabs("all"));
      app.appendChild(el('<div class="card" style="padding:18px 20px"><p style="margin:0">' + (e.status === 404
        ? "No suggestions saved yet. The archive starts with the next nightly run."
        : "Could not load the suggestions (" + esc(e.message) + ").") + "</p></div>"));
    });
  }

  function renderArchive(f) {
    app.innerHTML = "";
    app.appendChild(tabs("all"));
    var sections = {};
    ARCH.entries.forEach(function (e) { sections[e.section] = true; });
    var bar = el('<div class="filters"><input type="search" id="aq" placeholder="Search suggestions" value="' + esc(f.q) + '">' +
      '<select id="as"><option value="">All statuses</option><option value="waiting">Waiting</option>' +
      '<option value="declined">Declined</option><option value="later">Maybe later</option><option value="approved">Approved</option></select>' +
      (Object.keys(sections).length > 1 ? '<select id="ase"><option value="">All sections</option>' + Object.keys(sections).sort().map(function (s) {
        return '<option value="' + esc(s) + '">' + esc(L.sectionLabel(s, state.names) || "Main section") + "</option>"; }).join("") + "</select>" : "") + "</div>");
    app.appendChild(bar);
    bar.querySelector("#as").value = f.status;
    if (bar.querySelector("#ase")) { bar.querySelector("#ase").value = f.section; }
    var redraw = function () {
      renderArchive({ q: bar.querySelector("#aq").value, status: bar.querySelector("#as").value,
                      section: bar.querySelector("#ase") ? bar.querySelector("#ase").value : "" });
    };
    var timer;
    bar.querySelector("#aq").oninput = function () { clearTimeout(timer); timer = setTimeout(function () { ARCH.shown = 50; redraw(); setTimeout(function () { var q = document.getElementById("aq"); if (q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }, 0); }, 300); };
    bar.querySelector("#as").onchange = function () { ARCH.shown = 50; redraw(); };
    if (bar.querySelector("#ase")) { bar.querySelector("#ase").onchange = function () { ARCH.shown = 50; redraw(); }; }
    var list = L.filterEntries(ARCH.entries, f);
    app.appendChild(el('<p class="muted">' + list.length + " suggestions</p>"));
    var card = el('<div class="card"></div>');
    list.slice(0, ARCH.shown).forEach(function (e) { card.appendChild(archiveRow(e)); });
    app.appendChild(card);
    if (list.length > ARCH.shown) {
      var more = el('<p><button class="btn">Show more</button></p>');
      more.querySelector("button").onclick = function () { ARCH.shown += 50; redraw(); };
      app.appendChild(more);
    }
  }

  var STATUS = { waiting: "Waiting", declined: "Declined", later: "Maybe later", approved: "Approved" };

  function archiveRow(e) {
    var p = e.proposal, id = e.section + "|" + e.key, requested = ARCH.open[id];
    var asrc = /^https:\/\//.test(String(p.source || "")) ? L.humanUrl(p.source) : "";
    var src = asrc ? ' · <a href="' + esc(asrc) + '" target="_blank" rel="noopener noreferrer">source</a>' : "";
    var row = el('<div class="item"><div class="item-title">' + (asrc ? '<a href="' + esc(asrc) + '" target="_blank" rel="noopener noreferrer">' +
      esc(p.claim || e.key) + "</a>" : esc(p.claim || e.key)) + "</div>" +
      '<div class="note">' + esc(STATUS[e.status] || e.status) + " · found " + esc(e.first_seen || "") +
      (L.sectionLabel(e.section, state.names) ? " · " + esc(L.sectionLabel(e.section, state.names)) : "") + src + "</div>" +
      (p.evidence ? '<div class="note">' + esc(p.evidence) + "</div>" : "") +
      '<div class="choices"><span class="msg"></span></div></div>');
    var slot = row.querySelector(".choices");
    if (e.status === "approved") { slot.querySelector(".msg").textContent = "Approved"; return row; }
    if (requested) { slot.querySelector(".msg").textContent = "Added to the next run, on Approve"; return row; }
    var b = el('<button class="btn primary">Add to next run</button>');
    slot.insertBefore(b, slot.firstChild);
    b.onclick = function () {
      b.disabled = true;
      var msg = slot.querySelector(".msg");
      msg.className = "msg"; msg.textContent = "Saving…";
      loadRequests().then(function () {
        var next = L.addRequest(ARCH.requests, e.key, e.section, new Date().toISOString().slice(0, 10));
        var body = { message: "[CF-Pages-Skip] Request: " + String(p.claim || e.key).slice(0, 60), branch: "suggestions",
                     content: L.toBase64(JSON.stringify(next, null, 1) + "\n") };
        if (ARCH.sha) { body.sha = ARCH.sha; }
        return call("PUT", "/repos/" + state.repo + "/contents/suggestions/requests.json", body).then(function (res) {
          ARCH.sha = res.content && res.content.sha; ARCH.requests = next; ARCH.open[id] = true;
        });
      }).then(function () {
        b.remove(); msg.className = "msg ok"; msg.textContent = "Added to the next run, on Approve";
      }).catch(function (err) {
        b.disabled = false; msg.className = "msg bad";
        msg.innerHTML = err.status === 403 || err.status === 404 ? "The key cannot save this yet." + keyHelp() : "Not saved (" + esc(err.message) + "). Try again.";
      });
    };
    return row;
  }

  signout.onclick = function () {
    try { sessionStorage.removeItem(KEY); } catch (e) {}
    state.token = null;
    showSignIn("");
  };

  fetch("../config.yml", { cache: "no-store" }).then(function (r) { return r.text(); }).then(function (text) {
    state.repo = L.repoFromConfig(text);
    if (!state.repo) { app.innerHTML = '<p class="msg bad">The editor is not set up for a repository yet.</p>'; return; }
    state.token = storedToken();
    return fetch("../../hub/sections.json", { cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; }).then(function (hub) {
        state.names = L.sectionNames(hub);
        if (!state.token) { showSignIn(""); } else if (location.hash === "#all") { signout.hidden = false; loadArchive(); } else { load(); }
      });
  }).catch(function () {
    app.innerHTML = '<p class="msg bad">Could not read the editor settings. Reload the page.</p>';
  });
})();
