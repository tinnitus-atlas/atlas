// Approve drafts: pure functions shared by the page (review.js) and the tests (tests/test_review_screen.py runs
// them with node). They read and change only the boxes a reviewer can see in a review pull request's text, the same
// way the server side does (kgkit/apply.py approved_numbers, kgkit/common.py visible, kgkit/shipit.py BOX).
(function (root) {
  "use strict";

  var SHIP_TEXT = "**Ship it**: tick when you are done here. The pull request is then brought up to date, tested and " +
    "merged for you.";
  var HEADING = /^## (\d+)\. (.+)$/;
  var GROUP = /^# (.+)$/;
  var APPROVED = /^- \[([ xX])\] Approved\s*$/;
  var LATER = /^- \[([ xX])\] Maybe later\s*$/;
  var DECLINE = /^- \[([ xX])\] Decline\s*$/;   // read by kgkit/decisions.declined_numbers
  var SHIP = /^- \[([ xX])\] \*\*Ship it\*\*: /;
  var TITLE = /^Nightly proposals (?:\[([a-z0-9-]+)\] )?(.*?)(\d{4}-\d{2}-\d{2})(?:-\d{4})? \((\d+)\)\s*$/;

  // Lines the reviewer cannot see on GitHub (HTML comments, fenced code, folded details) are marked hidden; boxes are
  // read and changed only on visible lines. An unclosed comment or fence makes the whole text unusable (null), as on
  // the server side, so hidden text can never tick anything.
  function visibility(body) {
    var lines = String(body || "").replace(/\r\n/g, "\n").split("\n");
    var hidden = [], inComment = false, fence = null, inDetails = false;
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i], hide = inComment || fence !== null || inDetails;
      if (!inComment && fence === null && !inDetails) {
        var f = line.match(/^[ \t]*(```|~~~)/);
        if (f) { fence = f[1]; hide = true; }
        else if (/^[ \t]*<details\b/i.test(line)) { inDetails = !/<\/details>/i.test(line); hide = true; }
        else if (line.indexOf("<!--") !== -1) {
          var rest = line.slice(line.indexOf("<!--"));
          if (rest.indexOf("-->") === -1) { inComment = true; }
          hide = true;
        }
      } else if (inComment) {
        if (line.indexOf("-->") !== -1) { inComment = false; }
      } else if (fence !== null) {
        if (new RegExp("^[ \\t]*" + fence.replace(/([`~])/g, "\\$1") + "[ \\t]*$").test(line)) { fence = null; }
      } else if (inDetails) {
        if (/<\/details>/i.test(line)) { inDetails = false; }
      }
      hidden.push(hide);
    }
    if (inComment || fence !== null) { return null; }
    return { lines: lines, hidden: hidden };
  }

  function detailsOf(lines, start, end) {
    var out = [], inside = false;
    for (var i = start; i < end; i++) {
      if (/^[ \t]*<details\b/i.test(lines[i])) { inside = true; continue; }
      if (/<\/details>/i.test(lines[i])) { inside = false; continue; }
      // "To apply" is the machine form of the change, kept in the review for the checks; not shown here.
      if (inside && /^\s*- /.test(lines[i]) && !/^\s*- \*\*To apply:\*\*/.test(lines[i])) {
        out.push(lines[i].replace(/^\s*- /, ""));
      }
    }
    return out;
  }

  // The review as items: number, title, group, screener note, details lines, and the current choice
  // ("approve", "later" or "decline"). Numbers shown twice are ambiguous and left out, as on the server side.
  function parseReview(body) {
    var v = visibility(body);
    if (!v) { return null; }
    var lines = v.lines, items = [], group = "", counts = {}, shipped = null, i;
    for (i = 0; i < lines.length; i++) {
      if (v.hidden[i]) { continue; }
      var hm = lines[i].trim().match(HEADING), sm = lines[i].trim().match(SHIP);
      if (hm) { counts[hm[1]] = (counts[hm[1]] || 0) + 1; }
      if (sm) { shipped = sm[1].toLowerCase() === "x"; }
    }
    for (i = 0; i < lines.length; i++) {
      if (v.hidden[i]) { continue; }
      var t = lines[i].trim(), g = t.match(GROUP), h = t.match(HEADING), s = t.match(SHIP);
      if (s) { continue; }
      if (g && !h) { group = g[1].replace(/\s*\(\d+\)\s*$/, ""); continue; }
      if (!h || counts[h[1]] !== 1) { continue; }
      var end = i + 1;
      while (end < lines.length && !(!v.hidden[end] && /^#{1,2} /.test(lines[end]))) { end++; }
      var item = { number: Number(h[1]), title: h[2].trim(), group: group, note: "", details: [], approved: null, later: null, declined: false };
      for (var j = i + 1; j < end; j++) {
        if (v.hidden[j]) { continue; }
        var line = lines[j].trim(), a = line.match(APPROVED), l = line.match(LATER);
        if (a && item.approved === null) { item.approved = a[1].toLowerCase() === "x"; }
        else if (l && item.later === null) { item.later = l[1].toLowerCase() === "x"; }
        else if (DECLINE.test(line)) { item.declined = item.declined || line.match(DECLINE)[1].toLowerCase() === "x"; }
        else if (/^- \*\*Screener:\*\*/.test(line)) { item.note = line.replace(/^- \*\*Screener:\*\*\s*/, ""); }
      }
      item.details = detailsOf(lines, i + 1, end);
      if (item.approved === null) { continue; }
      // Left unticked, an "On the fence" item stays open for a later run (kgkit/decisions.left_open); any other
      // unticked item is declined.
      item.fence = /^On the fence/i.test(group);
      // The screen starts from the screener's advice: a "Recommended: tick" item left unticked starts on Approve (so
      // publishing never declines what the screener recommends), "On the fence" on Undecided, anything else on Decline.
      item.recommended = /^Recommended: tick/i.test(group);
      item.choice = item.approved ? "approve" : (item.later ? "later" : (item.declined ? "decline" :
        (item.fence ? "open" : (item.recommended ? "approve" : "decline"))));
      items.push(item);
      i = end - 1;
    }
    return { items: items, shipIt: shipped };
  }

  // The text with each item's boxes set from choices ({number: "approve"|"later"|"decline"}) and, when publish is
  // true, the Ship it box ticked (added at the end when the review has none). Nothing else in the text changes.
  function applyChoices(body, choices, publish) {
    var v = visibility(body);
    if (!v) { return null; }
    var lines = v.lines.slice(), current = null, doneA = {}, doneL = {}, hasShip = false, fence = false, laterAt = {};
    var hasDecline = {};
    for (var i = 0; i < lines.length; i++) {
      if (v.hidden[i]) { continue; }
      var t = lines[i].trim(), h = t.match(HEADING), g = t.match(GROUP);
      if (h) { current = Number(h[1]); continue; }
      if (/^# /.test(t)) { current = null; fence = g ? /^On the fence/i.test(g[1]) : false; continue; }
      if (current !== null && DECLINE.test(t)) {
        hasDecline[current] = true;
        if (current in choices) { lines[i] = lines[i].replace(/\[[ xX]\]/, choices[current] === "decline" ? "[x]" : "[ ]"); }
        continue;
      }
      if (SHIP.test(t)) {
        hasShip = true;
        if (publish) { lines[i] = lines[i].replace(/\[[ xX]\]/, "[x]"); }
        continue;
      }
      if (current === null || !(current in choices)) { continue; }
      if (APPROVED.test(t) && !doneA[current]) {
        lines[i] = lines[i].replace(/\[[ xX]\]/, choices[current] === "approve" ? "[x]" : "[ ]");
        doneA[current] = true;
      } else if (LATER.test(t) && !doneL[current]) {
        lines[i] = lines[i].replace(/\[[ xX]\]/, choices[current] === "later" ? "[x]" : "[ ]");
        doneL[current] = true;
        if (fence) { laterAt[current] = i; }
      }
    }
    // Unticked, an On the fence item stays open; declining it needs its own box, added under Maybe later.
    var add = Object.keys(laterAt).filter(function (n) { return choices[n] === "decline" && !hasDecline[n]; })
      .sort(function (a, b) { return laterAt[b] - laterAt[a]; });
    add.forEach(function (n) {
      var at = laterAt[n], indent = lines[at].match(/^\s*/)[0];
      lines.splice(at + 1, 0, indent + "- [x] Decline");
    });
    var text = lines.join("\n");
    if (publish && !hasShip) { text = text.replace(/\s*$/, "") + "\n\n- [x] " + SHIP_TEXT + "\n"; }
    return text;
  }

  // A correction reads as the change first, then the record: "Set enrollment to 326 (now empty)" and
  // "Treatment Evaluation of ... (TENT-A)", so several corrections to one record no longer look identical.
  function displayTitle(title) {
    var m = String(title || "").match(/^(.*): ([A-Za-z0-9_.]+) should be '(.*)' \(currently '(.*)'\)$/);
    if (!m) { return { main: String(title || ""), record: "" }; }
    var field = m[2].replace(/^facts\./, "").replace(/_/g, " ");
    var now = m[4] === "None" || m[4] === "" ? "empty" : m[4];
    return { main: "Set " + field + " to " + m[3] + " (now " + now + ")", record: m[1] };
  }

  // "Nightly proposals [sleep] backfill 183-30 days 2026-11-28 (64)" -> section, kind, date, count.
  function parseTitle(title) {
    var m = String(title || "").match(TITLE);
    if (!m) { return null; }
    return { section: m[1] || "main", tag: m[2].trim(), date: m[3], count: Number(m[4]) };
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // One details line as safe HTML: everything escaped first; then **bold**, `code` and [text](https://...) links.
  // Only https links become links.
  // The page a person can read for a source address: an FDA clearance's public page instead of the raw data feed.
  function humanUrl(url) {
    var u = String(url || ""), m = u.match(/^https:\/\/api\.fda\.gov\/device\/510k\.json\?search=k_number(?:%3A|:)([A-Z0-9]+)/i);
    if (m) { return "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=" + m[1].toUpperCase(); }
    m = u.match(/^https:\/\/clinicaltrials\.gov\/api\/v2\/studies\/(NCT\d{8})/i);
    if (m) { return "https://clinicaltrials.gov/study/" + m[1].toUpperCase(); }
    return u;
  }

  function link(url, text) {
    return '<a href="' + humanUrl(url) + '" target="_blank" rel="noopener noreferrer">' + text + "</a>";
  }

  // One details line as safe HTML: everything escaped first; then every source becomes a link: [text](https://...),
  // bare https addresses (also inside `code`), DOIs (doi:10.x) and trial ids (NCT12345678). Only https links.
  function renderLine(line) {
    var s = escapeHtml(line), keep = [];
    var hold = function (html) { keep.push(html); return "\u0000" + (keep.length - 1) + "\u0000"; };
    s = s.replace(/\[([^\]]+)\]\((https:\/\/[^\s)"<>]+)\)/g, function (_, text, url) { return hold(link(url, text)); });
    s = s.replace(/`(https:\/\/[^`\s"<>]+)`/g, function (_, url) { return hold(link(url, "open source")); });
    s = s.replace(/https:\/\/[^\s"<>`)]+/g, function (url) { return hold(link(url, "open source")); });
    s = s.replace(/\bdoi:(10\.\d{4,9}\/[^\s"<>`),;]+)/gi, function (_, d) { return hold(link("https://doi.org/" + d, "doi:" + d)); });
    s = s.replace(/\b(NCT\d{8})\b/g, function (_, id) { return hold(link("https://clinicaltrials.gov/study/" + id, id)); });
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    return s.replace(/\u0000(\d+)\u0000/g, function (_, i) { return keep[Number(i)]; });
  }

  // The first source address in an item's details, made readable: the title links there.
  function sourceOf(details) {
    for (var i = 0; i < (details || []).length; i++) {
      var m = String(details[i]).match(/\((https:\/\/[^\s)"<>]+)\)|`?(https:\/\/[^\s"<>`)]+)`?/);
      if (m) { return humanUrl(m[1] || m[2]); }
      var d = String(details[i]).match(/\bdoi:(10\.\d{4,9}\/[^\s"<>`),;]+)/i);
      if (d) { return "https://doi.org/" + d[1]; }
    }
    return "";
  }

  // The repository from the editor's own generated settings (/admin/config.yml): "  repo: owner/name".
  function repoFromConfig(text) {
    var m = String(text || "").match(/^\s*repo:\s*["']?([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)["']?\s*(?:#.*)?$/m);
    return m && m[1] !== "OWNER/REPO" ? m[1] : null;
  }

  // Suggestions archive (kgkit/archive.py): one JSON object per line.
  function parseArchive(text) {
    return String(text || "").split("\n").map(function (l) { l = l.trim(); if (!l) { return null; }
      try { return JSON.parse(l); } catch (e) { return null; } }).filter(function (e) { return e && e.key && e.proposal; });
  }

  // Requests still open: a request counts until the suggestion is decided again after it.
  function openRequests(requests, entries) {
    var byKey = {};
    (entries || []).forEach(function (e) { byKey[e.section + "|" + e.key] = e; });
    var out = {};
    ((requests && requests.requests) || []).forEach(function (r) {
      var e = byKey[(r.section || "main") + "|" + r.key];
      if (!e || (e.decided && String(e.decided) >= String(r.requested || ""))) { return; }
      out[(r.section || "main") + "|" + r.key] = true;
    });
    return out;
  }

  function filterEntries(entries, f) {
    var q = String(f.q || "").toLowerCase().trim();
    return entries.filter(function (e) {
      if (f.section && e.section !== f.section) { return false; }
      if (f.status && e.status !== f.status) { return false; }
      if (!q) { return true; }
      var p = e.proposal;
      return (String(p.claim || "") + " " + String(p.evidence || "") + " " + String(p.source || "")).toLowerCase().indexOf(q) !== -1;
    }).sort(function (a, b) { return String(b.first_seen).localeCompare(String(a.first_seen)) || a.key.localeCompare(b.key); });
  }

  function addRequest(requests, key, section, day) {
    var list = ((requests && requests.requests) || []).filter(function (r) {
      return !(r.key === key && (r.section || "main") === section); });
    list.push({ key: key, section: section, requested: day });
    return { requests: list };
  }

  function toBase64(text) {
    var bytes = new TextEncoder().encode(text), bin = "";
    for (var i = 0; i < bytes.length; i++) { bin += String.fromCharCode(bytes[i]); }
    return typeof btoa === "function" ? btoa(bin) : Buffer.from(bin, "binary").toString("base64");
  }

  // Section display names from the site's own /hub/sections.json; runs without a section tag belong to the main
  // section. A site with one topic has no list: its runs need no section heading.
  function sectionNames(hub) {
    var names = {};
    ((hub && hub.sections) || []).forEach(function (s) { if (s && s.id) { names[s.id] = s.title || s.id; } });
    if (hub && hub.main && names[hub.main]) { names.main = names[hub.main]; }
    return names;
  }

  function sectionLabel(id, names) {
    if (names && names[id]) { return names[id]; }
    if (id === "main") { return ""; }
    var t = String(id).replace(/-/g, " ");
    return t.charAt(0).toUpperCase() + t.slice(1);
  }

  // "3 waiting: Sleep 2, Hearing 1" (one section: "2 waiting").
  function waitingText(sections, names) {
    var ids = Object.keys(sections), total = 0;
    ids.forEach(function (k) { total += sections[k]; });
    if (!total) { return ""; }
    if (ids.length < 2) { return total + " waiting"; }
    return total + " waiting: " + ids.sort().map(function (k) { return (sectionLabel(k, names) || "Main") + " " + sections[k]; }).join(", ");
  }

  var api = { sectionNames: sectionNames, sectionLabel: sectionLabel, waitingText: waitingText, parseArchive: parseArchive, openRequests: openRequests, filterEntries: filterEntries, addRequest: addRequest,
              toBase64: toBase64, displayTitle: displayTitle, sourceOf: sourceOf, humanUrl: humanUrl, parseReview: parseReview, applyChoices: applyChoices, parseTitle: parseTitle, renderLine: renderLine,
              escapeHtml: escapeHtml, repoFromConfig: repoFromConfig, SHIP_TEXT: SHIP_TEXT };
  if (typeof module !== "undefined" && module.exports) { module.exports = api; } else { root.ReviewLib = api; }
})(typeof self !== "undefined" ? self : this);
