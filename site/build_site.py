#!/usr/bin/env python3
"""
Build the public website, JSON API and agent-readable files from the records.

Output (default folder public/):
  index.html, about/, graph/, <kind>/ (filterable table), <kind>/<slug>/ (one page per record),
  api/v1/{index,records,graph}.json, api/v1/records/<slug>.json, api/v1/kgx/ (if exports/ exists),
  context/<slug>.md and llms.txt (for AI agents), sitemap.xml, robots.txt, _headers, 404.html.

Records held back by the quality checks are not published: the builder runs the audit itself and also
reads records/held_records.json (written by the nightly run) when present.

Usage: python3 site/build_site.py --config kit.yaml --records records/records.json --out public
Exit codes: 0 built; 2 bad input.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import shutil
import sys
import tempfile

import yaml
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kgkit import hub as hub_load
from kgkit import audit, freshness as freshness_rules  # noqa: E402
from kgkit.common import KitError, load_config, load_records, summary_hash  # noqa: E402

ASSETS = Path(__file__).resolve().parent / "assets"
AGENT_LABEL = {
    "manual_agent": "written by a person",
    "manual_validation_of_automated_agent": "drafted by an agent and checked by a person",
    "automated_agent": "drafted by an agent; not yet checked by a person",
    "text_mining_agent": "extracted automatically from a registry or database",
    "data_analysis_pipeline": "produced by an automated analysis",
    "computational_model": "predicted by a model",
}
LEVEL_LABEL = {
    "knowledge_assertion": "Sourced statement",
    "prediction": "Hypothesis",
    "observation": "Observation",
    "statistical_association": "Statistical association",
    "not_provided": "Link",
}
OBO = {"HP", "MONDO", "MAXO", "UBERON", "CHEBI", "GO", "CL", "DOID"}


def e(text) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def ext(url) -> str:
    """Escaped outside link, or '#' unless it is plain http(s): blocks javascript: and data: links in record data."""
    u = str(url or "").strip()
    return e(u) if re.match(r"https?://", u, re.I) else "#"


def script_json(obj) -> str:
    """JSON safe to place inside a <script> element."""
    return (json.dumps(obj, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


TREATMENT_KINDS = {"intervention", "drug", "device", "app"}


def resolver(curie: str) -> str | None:
    prefix, _, local = curie.partition(":")
    if not local:
        return None
    if prefix.upper() in OBO:
        return f"http://purl.obolibrary.org/obo/{prefix.upper()}_{local}"
    if prefix.upper() == "CLINICALTRIALS":
        return f"https://clinicaltrials.gov/study/{local}"
    if prefix.upper() == "PMID":
        return f"https://pubmed.ncbi.nlm.nih.gov/{local}/"
    if prefix.lower() == "doi":
        return f"https://doi.org/{local}"
    if prefix.upper() == "ORCID":
        return f"https://orcid.org/{local}"
    return f"https://bioregistry.io/{curie}"


# Static site, no logins or forms: these headers stop the pages being framed, sniffed or made to run outside scripts.
ANALYTICS_SCRIPT = "https://static.cloudflareinsights.com"
ANALYTICS_CONNECT = "https://cloudflareinsights.com"


# Hosted AI connector (functions/mcp/): only these addresses run code; everything else stays a free static file.
ROUTES = json.dumps({"version": 1, "include": ["/mcp", "/mcp/*", "/api/v2/*", "/keys/checkout", "/keys/done", "/keys/webhook"],
                     "exclude": []})


def security_headers(analytics: bool = False) -> str:
    script = "'self'" + (f" {ANALYTICS_SCRIPT}" if analytics else "")
    connect = "'self'" + (f" {ANALYTICS_CONNECT}" if analytics else "")
    return ("/*\n"
            f"  Content-Security-Policy: default-src 'self'; script-src {script}; style-src 'self'; img-src 'self' data:; "
            f"connect-src {connect}; frame-ancestors 'none'; base-uri 'self'; form-action 'none'; object-src 'none'\n"
            "  X-Content-Type-Options: nosniff\n"
            "  Referrer-Policy: strict-origin-when-cross-origin\n"
            "  Permissions-Policy: camera=(), microphone=(), geolocation=()\n"
            "  Strict-Transport-Security: max-age=31536000\n")


SECURITY_HEADERS = security_headers()
CORS = ("/api/*\n  Access-Control-Allow-Origin: *\n/context/*\n  Access-Control-Allow-Origin: *\n"
        # The paid access page posts its plan form to /keys/checkout, which sends the buyer on to Stripe's payment page.
        "/keys/\n  ! Content-Security-Policy\n  Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self' https://checkout.stripe.com; object-src 'none'\n")
# The editor page (/admin/) loads the pinned Sveltia CMS script from unpkg and talks to GitHub from the browser, so it
# gets its own policy; this rule comes after /* so its "!" removes the site-wide policy first.
# Fonts: the pinned editor (0.173.0) loads its icon font and UI fonts from Google Fonts (newer versions use jsDelivr);
# without them its icons show as words ("arrow_back") and the layout breaks. Allowed on /admin/ only.
ADMIN_HEADERS = ("/admin/*\n  ! Content-Security-Policy\n"
                 "  Content-Security-Policy: default-src 'self'; script-src 'self' https://unpkg.com; "
                 "style-src 'self' 'unsafe-inline' https://unpkg.com https://fonts.googleapis.com; img-src 'self' data: blob: https:; "
                 "font-src 'self' data: https://fonts.gstatic.com https://cdn.jsdelivr.net; "
                 "connect-src 'self' blob: data: https://api.github.com https://*.githubusercontent.com https://unpkg.com https://www.githubstatus.com; "
                 "worker-src 'self' blob:; "
                 "frame-ancestors 'none'; base-uri 'self'; object-src 'none'\n  X-Robots-Tag: noindex, nofollow\n")


class Site:
    def __init__(self, cfg: dict, records: list[dict], held: set[str], today: str, summary_checks: dict | None = None):
        self.cfg, self.today = cfg, today
        self.summary_checks = summary_checks or {}
        self.s = cfg.get("site") or {}
        self.kinds = self.s.get("kinds") or {}
        self.labels = self.s.get("predicate_labels") or {}
        self.base = (self.s.get("base_url") or "").rstrip("/")
        # Test mode: hidden from search engines and AI crawlers, no data licence granted, labelled as unreviewed.
        self.test = bool(self.s.get("test_site"))
        if self.test:
            self.s = {**self.s, "licence_data": "not yet licensed (test site)"}
        token = str(self.s.get("analytics_token") or "").strip()
        # Analytics only on the launched site, and only with a well-formed token (it is printed into every page).
        self.analytics = token if (not self.test and re.fullmatch(r"[A-Za-z0-9]{16,64}", token)) else ""
        self.pilot = not self.test and not self.s.get("clinical_review")
        self.contact = str(self.s.get("contact_email") or "").strip()
        if self.contact and not re.fullmatch(r"[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}", self.contact):
            self.contact = ""
        self.held = held
        self.records = [r for r in records if r.get("id") not in held]
        self.by_id = {r["id"]: r for r in self.records}
        self.slugs = self._slugs()
        self.incoming = defaultdict(list)
        for r in self.records:
            for rel in r.get("relations") or []:
                if rel.get("object") in self.by_id:
                    self.incoming[rel["object"]].append((r, rel))

    # ---- naming --------------------------------------------------------------
    def _slugs(self) -> dict:
        out, used = {}, set()
        for r in self.records:
            base = re.sub(r"[^a-z0-9]+", "-", r["id"].split(":", 1)[-1].lower()).strip("-") or "record"
            slug, n = base, 2
            while (r["kind"], slug) in used:
                slug, n = f"{base}-{n}", n + 1
            used.add((r["kind"], slug))
            out[r["id"]] = slug
        return out

    def kind_meta(self, kind: str) -> dict:
        m = self.kinds.get(kind) or {}
        return {"label": m.get("label", kind.replace("_", " ").title()), "plural": m.get("plural", kind.replace("_", " ").title() + "s"),
                "path": m.get("path", kind.replace("_", "-")), "schema": m.get("schema", "Thing")}

    def key(self, kind: str) -> str:
        """The record kind's colour key, the same in the legend, on record pages and in lists."""
        present = {r["kind"] for r in self.records}
        order = [k for k in self.kinds if k in present] + sorted(present - set(self.kinds))
        n = (order.index(kind) if kind in order else sum(map(ord, kind))) % 8 + 1
        return f'<i class="key k{n}" aria-hidden="true"></i>'

    def url(self, r: dict) -> str:
        return f"/{self.kind_meta(r['kind'])['path']}/{self.slugs[r['id']]}/"

    def phrase(self, predicate: str, reverse=False) -> str:
        pair = self.labels.get(predicate) or [predicate.replace("_", " "), predicate.replace("_", " ") + " (reverse)"]
        return pair[1 if reverse else 0]

    # ---- page frame ----------------------------------------------------------
    def page(self, title: str, body: str, description: str = "", jsonld: dict | None = None, path: str = "/") -> str:
        t = self.s.get("title", "Knowledge graph")
        ld = f'<script type="application/ld+json">{script_json(jsonld)}</script>' if jsonld else ""
        canon = f'<link rel="canonical" href="{e(self.base + path)}">' if self.base else ""
        desc = description or self.s.get("tagline", "")
        social = (f'<meta property="og:site_name" content="{e(t)}"><meta property="og:title" content="{e(title)}">'
                  f'<meta property="og:description" content="{e(desc)}"><meta property="og:type" content="website">'
                  + (f'<meta property="og:url" content="{e(self.base + path)}">' if self.base else "")
                  + '<meta name="twitter:card" content="summary">')
        beacon = (f'<script defer src="{ANALYTICS_SCRIPT}/beacon.min.js" data-cf-beacon=\'{{"token": "{e(self.analytics)}"}}\'></script>'
                  if self.analytics else "")
        paid_link = '<a href="/keys/">Paid access</a>' if (self.s.get("paid_api") or {}).get("plans") else ""
        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}{' · ' + e(t) if title != t else ''}</title><meta name="description" content="{e(desc)}">
{social}{canon}{'<meta name="robots" content="noindex, nofollow">' if self.test else ''}<link rel="icon" href="/assets/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/assets/style.css">{ld}</head>
<body><a class="skip" href="#main">Skip to content</a>
<header class="site"><div class="wrap"><a class="brand" href="/"><img src="/assets/logo.svg" alt="" width="28" height="28"><span>{e(t)}</span></a>
<nav class="top" aria-label="Main">{self.nav()}</nav></div></header>
<main id="main"><div class="wrap">{body}</div></main>
<footer class="site"><div class="wrap foot-grid">
<div class="foot-note"><p><strong>Not medical advice.</strong> Every statement links to its source; check anything that matters there.</p>
<p>Data: {e(self.s.get('licence_data', ''))}. Code: {e(self.s.get('licence_code', ''))}. Built {e(self.today)}.</p></div>
<nav class="foot-col" aria-label="This atlas"><h2>This atlas</h2><a href="/about/">Method and licence</a><a href="/changes/">Recent changes</a><a href="/digest/">Weekly digest</a><a href="/gaps/">What's missing</a></nav>
<nav class="foot-col" aria-label="Help"><h2>Help</h2><a href="/corrections/">Report an error</a><a href="/suggest/">Suggest an edit</a><a href="/disclaimer/">Disclaimer</a><a href="/privacy/">Privacy</a></nav>
<nav class="foot-col" aria-label="Data"><h2>Data</h2><a href="/api/">API guide</a>{paid_link}<a href="/llms.txt">For AI tools</a><a href="/schema/">Data dictionary</a><a href="/data-sources/">Data sources</a><a href="/freshness/">Re-check dates</a></nav>
</div></footer>
<script src="/assets/app.js" defer></script>{beacon}</body></html>
"""

    def nav(self) -> str:
        """Top menu: the record kinds named in site.nav (default treatments and trials) that have records, then Graph and About."""
        present = {r["kind"] for r in self.records}
        links = [f'<a href="/{e(self.kind_meta(k)["path"])}/">{e(self.kind_meta(k)["plural"])}</a>'
                 for k in (self.s.get("nav") or ["intervention", "trial"]) if k in present]
        return "".join(links) + '<a href="/graph/">Graph</a><a href="/about/">About</a>'

    def banner(self) -> str:
        what = ("This site gathers published research and writes short plain-English summaries of it. "
                "The banner is about this site's summaries and choices, not about the trials, papers or products themselves.")
        if self.test:
            return ('<p class="banner"><strong>Test version. Not medical advice.</strong> ' + what +
                    ' The summaries here were written by automated tools to test the process and nobody has checked them yet. '
                    'Do not rely on anything here.</p>')
        if self.pilot:
            return ('<p class="banner"><strong>Pilot. Not medical advice.</strong> ' + what +
                    ' Automated tools write and check the summaries and a person approves every change, but no clinician has '
                    'checked them yet, so a summary can miss or misstate what its source says. Always read the linked source. '
                    '<a href="/disclaimer/">Read the disclaimer</a>.</p>')
        return ('<p class="banner"><strong>Not medical advice.</strong> ' + what +
                ' Summaries are checked nightly by automated tools and reviewed by a clinician. '
                'Talk to a clinician about your own situation.</p>')

    # ---- pages -----------------------------------------------------------------
    def record_page(self, r: dict) -> str:
        km = self.kind_meta(r["kind"])
        head = [f'<p class="kindline">{self.key(r["kind"])}{e(km["label"])}</p><h1>{e(r["name"])}</h1>',
                f'<p class="lede">{e(r.get("tldr"))}</p>']
        if r.get("summary"):
            head.append(f'<p class="summary">{e(r["summary"])}</p>')
        head.append('<p class="meta"><span>Last checked ' + e(r.get("asOf")) + '</span>'
                    + (f'<span>Status: {e(str(r["status"]).replace("_", " "))}</span>' if r.get("status") else "") + "</p>")
        head.append(self.banner())
        parts = []                      # main column: what the evidence says
        side = [self.trust_panel(r)]    # margin notes: how the page was made, facts, identifiers, sources
        facts = r.get("facts") or {}
        if facts:
            rows = []
            for k, v in facts.items():
                val, src = (v.get("value"), v.get("source")) if isinstance(v, dict) else (v, None)
                link = f' <a href="{ext(src)}" rel="nofollow noopener">source</a>' if src else ""
                label = re.sub(r"\b(Fda|Ema|Mhra|Ce)\b", lambda m: m.group(1).upper(), k.replace("_", " ").capitalize())
                rows.append(f"<tr><th scope=\"row\">{e(label)}</th><td>{e(val)}{link}</td></tr>")
            side.append('<section class="note"><h2>Key facts</h2><table class="facts">' + "".join(rows) + "</table></section>")
        evidence = r.get("evidence") or {}
        if evidence:
            labels = {f.get("key"): f.get("label") or f.get("key") for f in self.cfg.get("fields") or []}
            rows = []
            for k, v in evidence.items():
                v = v if isinstance(v, dict) else {"value": v}
                val = v.get("value")
                val = "; ".join(map(str, val)) if isinstance(val, list) else val
                quote = f'<br><span class="meta">"{e(v["quote"])}"</span>' if v.get("quote") else ""
                link = f' <a href="{ext(v["source"])}" rel="nofollow noopener">source</a>' if v.get("source") else ""
                rows.append(f"<tr><th scope=\"row\">{e(labels.get(k, k.replace('_', ' ').capitalize()))}</th>"
                            f"<td>{e(val)}{link}{quote}</td></tr>")
            parts.append("<h2>What this study reports</h2><div class=\"table-scroll\"><table>" + "".join(rows) + "</table></div>")
        rels = [rel for rel in r.get("relations") or [] if rel.get("object") in self.by_id]
        if rels:
            parts.append("<h2>What the evidence says</h2>")
            for rel in rels:
                parts.append(self.rel_block(r, rel, self.by_id[rel["object"]], reverse=False))
        inc = self.incoming.get(r["id"]) or []
        if inc:
            parts.append("<h2>Linked from</h2>")
            for src, rel in inc:
                parts.append(self.rel_block(src, rel, src, reverse=True))
        if r.get("xrefs"):
            items = []
            for x in r["xrefs"]:
                href = resolver(x)
                items.append(f'<li><a href="{ext(href)}" rel="nofollow noopener"><code>{e(x)}</code></a></li>' if href else f"<li><code>{e(x)}</code></li>")
            side.append('<section class="note"><h2>Identifiers</h2><ul class="plain ids">' + "".join(items) + "</ul></section>")
        if r.get("closeMatches"):
            items = [f'<li><code>{e(m.get("id"))}</code> {e(m.get("label"))}: <span class="meta">{e(m.get("note"))}</span></li>' for m in r["closeMatches"]]
            side.append('<section class="note"><h2>Close matches in standard vocabularies</h2><ul class="plain">' + "".join(items) + "</ul></section>")
        srcs = r.get("sources") or []
        side.append('<section class="note"><h2>Sources</h2><ul class="sources">' + "".join(
            f'<li><a href="{ext(s.get("url"))}" rel="nofollow noopener">{e(s.get("label") or s.get("url"))}</a></li>' for s in srcs) + "</ul></section>")
        repo = self.s.get("repo_url")
        if repo:
            side.append(f'<p class="meta stack"><a href="/suggest/?record={e(r["id"])}">Suggest a correction</a>'
                        f'<a href="/api/v1/records/{e(self.slugs[r["id"]])}.json">This record as data</a></p>')
        if not parts:
            parts.append('<p class="meta">No sourced statements yet. The sources in the margin are where this record comes from.</p>')
        body = ('<header class="record-head">' + "\n".join(head) + '</header><div class="record-grid"><div class="record-main">'
                + "\n".join(parts) + '</div><aside class="record-side" aria-label="About this record">' + "\n".join(side) + "</aside></div>")
        return self.page(r["name"], body, r.get("tldr", ""), self.jsonld(r), self.url(r))

    def trust_panel(self, r: dict) -> str:
        """How this page was made, in plain words: who wrote the summary, how many sources, what is checked, and
        whether a clinician has reviewed it. Never names tools, models or people behind the scenes."""
        srcs = [s for s in r.get("sources") or [] if s.get("url")]
        quotes = sum(1 for rel in r.get("relations") or [] if rel.get("quote"))
        prov = r.get("provenance") or {}
        if prov.get("drafted_by"):
            summary = ("Draft summary written by an AI model from the registry entry, checked automatically against "
                       "the source and approved by the site's editor")
        else:
            summary = "Summary written from the sources listed below"
        reviewer = r.get("reviewedBy")
        review = (f'<span class="badge ok">Reviewed by {e(reviewer)}</span>' if reviewer
                  else '<span class="badge warn">Summary not yet checked by a clinician</span>')
        sc = self.summary_check(r)
        if sc and sc.get("status") == "flagged":
            review = ('<span class="badge warn">Summary under review: an automated check found a point its sources may '
                      'not support. Read the sources before relying on it.</span> ' + review)
        checks = [f"{len(srcs)} primary source{'s' if len(srcs) != 1 else ''}"]
        if quotes:
            checks.append(f"{quotes} quote{'s' if quotes != 1 else ''} checked against the source every night")
        if r.get("kind") == "trial":
            checks.append("status compared with the trial registry every night")
        if sc and sc.get("status") == "ok":
            checks.append(f"summary compared with its sources by an independent automated check on {sc.get('checked_on', '')}")
        return ('<aside class="trust" aria-label="How this page was made"><h2>How this page was made</h2><ul class="plain">'
                f"<li>{e(summary)}.</li><li>{e(', '.join(checks))}.</li><li>{review}</li></ul></aside>")

    def summary_check(self, r: dict) -> dict | None:
        """The latest summary check for this record, only if it checked the summary as it reads now."""
        sc = self.summary_checks.get(r["id"])
        return sc if isinstance(sc, dict) and sc.get("summary_hash") == summary_hash(r) else None

    def evidence_counts(self, r: dict) -> tuple:
        """(linked trials, sources) for a treatment-like record."""
        trials = {rel["object"] for rel in r.get("relations") or [] if (self.by_id.get(rel.get("object")) or {}).get("kind") == "trial"}
        trials |= {src["id"] for src, _ in self.incoming.get(r["id"]) or [] if src.get("kind") == "trial"}
        return len(trials), len([s for s in r.get("sources") or [] if s.get("url")])

    def rel_block(self, subject: dict, rel: dict, other: dict, reverse: bool) -> str:
        if reverse:
            stmt = f'<a href="{e(self.url(other))}">{e(other["name"])}</a> {e(self.phrase(rel["predicate"]))} this'
        else:
            stmt = f'{e(self.phrase(rel["predicate"]))} <a href="{e(self.url(other))}">{e(other["name"])}</a>'
        level = LEVEL_LABEL.get(rel.get("knowledgeLevel"), "Link")
        bits = [f'<div class="rel"><div class="stmt">{stmt}</div><div class="meta">{e(level)} · {e(AGENT_LABEL.get(rel.get("agentType"), "origin not recorded"))}</div>']
        if rel.get("quote") and not reverse:
            bits.append(f"<blockquote>“{e(rel['quote'])}”</blockquote>")
        links = []
        for p in rel.get("publications") or []:
            href = resolver(p) if ":" in p else None
            links.append(f'<a href="{ext(href)}" rel="nofollow noopener">{e(p)}</a>' if href else e(p))
        if rel.get("sourceUrl"):
            links.append(f'<a href="{ext(rel["sourceUrl"])}" rel="nofollow noopener">source</a>')
        if links and not reverse:
            bits.append(f'<div class="meta">Evidence: {" · ".join(links)}</div>')
        bits.append("</div>")
        return "".join(bits)

    def jsonld(self, r: dict) -> dict:
        ld = {"@context": "https://schema.org", "@type": self.kind_meta(r["kind"])["schema"], "name": r["name"],
              "description": r.get("tldr", ""), "dateModified": r.get("asOf")}
        if self.base:
            ld["url"] = self.base + self.url(r)
        same = [resolver(x) for x in r.get("xrefs") or [] if resolver(x)]
        if same:
            ld["sameAs"] = same
        cites = [s.get("url") for s in r.get("sources") or [] if s.get("url")]
        if cites:
            ld["citation"] = cites
        return ld

    def kind_index(self, kind: str, recs: list[dict]) -> str:
        km = self.kind_meta(kind)
        show_status = any(r.get("status") for r in recs)
        treatment = kind in TREATMENT_KINDS
        head = ("<tr><th>Name</th><th>What the evidence says</th>" + ("<th>Trials linked</th><th>Sources</th>" if treatment else "")
                + "<th>Last checked</th>" + ("<th>Status</th>" if show_status else "") + "</tr>")
        rows = []
        for r in sorted(recs, key=lambda x: x["name"].lower()):
            status = f"<td>{e(str(r.get('status') or '').replace('_', ' '))}</td>" if show_status else ""
            counts = ""
            if treatment:
                t, n = self.evidence_counts(r)
                counts = f"<td>{t}</td><td>{n}</td>"
            rows.append(f'<tr><td><a href="{e(self.url(r))}">{e(r["name"])}</a></td><td>{e(r.get("tldr"))}</td>{counts}<td>{e(r.get("asOf"))}</td>{status}</tr>')
        intro = (" Each summary says what the best available evidence found, including when it found little or no effect."
                 " This is a map of published evidence, not a recommendation: talk to a clinician before trying anything."
                 if treatment else "")
        body = (f"<h1>{e(km['plural'])}</h1><p class=\"lede\">{len(recs)} records. Every row links to a page with its sources.{e(intro)}</p>"
                f'<label for="flt" class="meta">Filter this list</label><input id="flt" type="search" data-filter-table="#tbl" placeholder="Type to filter">'
                f'<div class="table-scroll"><table id="tbl"><thead>{head}</thead><tbody>{"".join(rows)}</tbody></table></div>')
        return self.page(km["plural"], body, f"{km['plural']} in the {self.s.get('title', '')}", path=f"/{km['path']}/")

    def home(self, groups: dict) -> str:
        legend = "".join(f'<li><a href="/{e(self.kind_meta(k)["path"])}/">{self.key(k)}<span class="lg-name">{e(self.kind_meta(k)["plural"])}</span>'
                         f'<span class="lg-n">{len(v)}</span></a></li>' for k, v in groups.items())
        recent = "".join(f'<li><a href="{e(self.url(c["record"]))}">{e(c["record"]["name"])}</a>'
                         f'<span class="meta">{self.key(c["record"]["kind"])}{e(self.kind_meta(c["record"]["kind"])["label"])}, checked {e(c["asOf"])}</span></li>'
                         for c in self.change_list()[:6])
        body = (f'<section class="plate"><div class="plate-main"><h1 class="atlas-title">{e(self.s.get("title", ""))}</h1>'
                f'<p class="lede">{e(self.s.get("tagline", ""))}</p>'
                f'<label for="site-search" class="field-label">Search the atlas</label>'
                f'<input id="site-search" type="search" data-index="/api/v1/index.json" placeholder="Try: sound therapy, CBT, trial">'
                f'<ul id="search-results" class="results"></ul>{self.banner()}</div>'
                f'<aside class="legend-panel" aria-label="What this atlas holds"><h2>In this atlas</h2><ul class="legend-list">{legend}</ul>'
                f'<p class="plate-foot">Re-checked every night. Last built <span class="nowrap">{e(self.today)}</span>.</p></aside></section>'
                f'<section class="method"><h2>How every page is checked</h2><ul class="checks">'
                f'<li><strong>Sourced.</strong> Every statement links to a primary source, with a short quote where it states a finding.</li>'
                f'<li><strong>Re-checked nightly.</strong> Quotes are found again in their source, trial statuses are compared with the registry, and stale records are flagged.</li>'
                f'<li><strong>Approved by a person.</strong> Changes found overnight are proposed, never applied, until someone approves them.</li></ul>'
                f'<p class="links"><a href="/graph/">Explore the graph</a><a href="/about/">Method and licence</a></p></section>'
                + (f'<section class="recent"><h2>Recently checked</h2><ul class="recent-list">{recent}</ul>'
                   f'<p class="links"><a href="/changes/">All recent changes</a></p></section>' if recent else ""))
        return self.page(self.s.get("title", "Knowledge graph"), body, self.s.get("tagline", ""), self.dataset_ld(), "/")

    def dataset_ld(self) -> dict:
        ld = {"@context": "https://schema.org", "@type": "Dataset", "name": self.s.get("title", ""),
              "description": f"{self.s.get('tagline', '')} Open, cited records on conditions, treatments, trials, devices and papers, with every statement linked to its source.",
              "license": (self.s.get("licence_data_url") if not self.test else None) or self.s.get("licence_data"), "dateModified": self.today, "isAccessibleForFree": True}
        if self.base:
            ld["url"] = self.base + "/"
            ld["distribution"] = [{"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": self.base + "/api/v1/records.json"}]
        return ld

    def about(self) -> str:
        body = (f"<h1>About</h1><p class=\"lede\">{e(self.s.get('tagline', ''))}</p>{self.banner()}"
                "<h2>Method</h2><p>Records are collected from public sources such as Europe PMC, ClinicalTrials.gov and FDA device data, "
                "structured by automated agents, and published only after passing automated checks. Statements of fact carry a short quote "
                "copied from the source. Each statement shows whether it was drafted by an agent, extracted from a registry, or checked by a person.</p>"
                "<h2>Nightly checks</h2><ul><li>Cited papers are looked up and compared with the claim that cites them.</li>"
                "<li>Quotes must appear word for word in the cited abstract.</li><li>Trial details are compared with ClinicalTrials.gov.</li>"
                "<li>Regulatory claims must cite the regulator, not only the manufacturer.</li><li>Records older than their freshness limit are flagged.</li>"
                "<li>Records failing a blocking check are withheld until fixed.</li></ul>"
                f"<h2>Licence</h2><p>Data: {self.licence_link()}. Code: {e(self.s.get('licence_code', ''))}. Quotes remain the work of their authors, "
                "and facts copied from public registries stay as free as their source.</p>"
                + (f"<p>{e(self.s['licence_commercial'])} " + (f'<a href="mailto:{e(self.contact)}">{e(self.contact)}</a>' if self.contact
                   else "A contact address will be published here before launch.") + "</p>" if self.s.get("licence_commercial") and not self.test else "")
                + ("<h2>Nightly summary check</h2><p>An AI model from a different family from the one that wrote a summary compares it with "
                "the source text every night. A summary it finds at odds with its source is marked \"Summary under review\" until a person fixes it.</p>" if self.summary_checks else "")
                + "<h2>For developers and AI agents</h2><p><a href=\"/api/\">API guide</a> · <a href=\"/api/v1/index.json\">JSON index</a> · <a href=\"/api/v1/records.json\">all records</a> · "
                "<a href=\"/api/v1/graph.json\">graph</a> · <a href=\"/llms.txt\">llms.txt</a>"
                + (" · <a href=\"/api/v1/kgx/\">Biolink KGX files</a>" if self._kgx_present else "") + "</p>")
        return self.page("About", body, "Method, checks and licence", path="/about/")

    def licence_link(self) -> str:
        url = self.s.get("licence_data_url")
        name = e(self.s.get("licence_data", ""))
        return f'<a href="{ext(url)}" rel="license noopener">{name}</a>' if url and not self.test else name

    def _contact_line(self, what: str) -> str:
        if self.contact:
            return f'<p>Email <a href="mailto:{e(self.contact)}">{e(self.contact)}</a> {e(what)}</p>'
        return "<p>A contact address will be published here before launch.</p>"

    def disclaimer(self) -> str:
        review = ("The summaries on this site are written by automated tools. A person approves every change and automated checks "
                  "run every night, but no clinician has checked the summaries yet, so one can miss or misstate what its source says."
                  if self.pilot or self.test else
                  "Summaries are checked by automated tools every night, changes are approved by a person, and a clinician reviews them.")
        body = ("<h1>Disclaimer</h1>" + self.banner() +
                f"<h2>What this site is</h2><p>A map of published evidence about {e(self.s.get('subject', 'this condition'))}: what has been studied, "
                "what the studies found, and where to read them. It is not medical advice, a diagnosis or a treatment recommendation.</p>"
                f"<h2>How far to trust it</h2><p>{e(review)} Summaries can be incomplete or out of date, and a study finding an effect "
                "does not mean a treatment will work for you. Including a trial, paper or product says it is relevant, not that it is good: "
                "this site does not rate the quality of the research itself. Every statement links to its source: check the source before relying on anything.</p>"
                "<h2>Your own health</h2><p>Talk to a qualified clinician about your own situation.</p>"
                + (f"<p>{e(self.s['urgent_care'])}" + (f' <a href="{ext(self.s["urgent_care_source"])}" rel="nofollow noopener">Source</a>'
                   if self.s.get("urgent_care_source") else "") + "</p>" if self.s.get("urgent_care") else
                   "<p>Seek urgent care if your symptoms change suddenly or come with other new symptoms.</p>") +
                "<h2>No endorsements</h2><p>Listing a product, device, app or organisation is not an endorsement. The site carries no adverts "
                "and receives no payment from anything it lists.</p>")
        return self.page("Disclaimer", body, "What this site is and is not", path="/disclaimer/")

    def privacy(self) -> str:
        stats = ("<p>The site counts visits with Cloudflare Web Analytics, which records page views and page speed without cookies "
                 "or local storage, according to Cloudflare. The counts are used only to see which pages people use.</p>"
                 if self.analytics else "<p>The site does not use analytics, cookies or tracking scripts.</p>")
        body = ("<h1>Privacy</h1><p class=\"lede\">This site has no accounts, no forms, no adverts and no cookies.</p>"
                "<h2>Visit statistics</h2>" + stats +
                "<h2>Hosting</h2><p>The site is hosted on Cloudflare Pages. Like any web host, Cloudflare processes your IP address "
                "to deliver pages and protect the site; see <a href=\"https://www.cloudflare.com/privacypolicy/\" rel=\"nofollow noopener\">"
                "Cloudflare's privacy policy</a>.</p>"
                "<h2>If you email us</h2><p>Your message and address are used only to answer you and fix the record you reported. "
                "They are not published, shared or used for marketing, and are deleted once the correction is closed. "
                "Please do not send details about your own health.</p>"
                "<h2>Searching</h2><p>Search on this site runs in your browser; what you type is not sent anywhere.</p>")
        return self.page("Privacy", body, "What this site collects: almost nothing", path="/privacy/")

    def corrections(self) -> str:
        body = ("<h1>Report an error</h1><p class=\"lede\">Found a wrong claim, a broken source or something missing? Tell us.</p>"
                + self._contact_line("with the page address and what is wrong. A source link helps most.") +
                "<h2>What happens next</h2><ol><li>The report is checked against the cited source.</li>"
                "<li>A fix is proposed and approved by a person before it goes live.</li>"
                "<li>The record's \"Last checked\" date changes when the fix is published.</li></ol>"
                "<p>Please do not send details about your own health; we cannot give personal advice.</p>")
        return self.page("Report an error", body, "How to report an error and what happens next", path="/corrections/")

    def graph_page(self) -> str:
        body = ('<h1>Graph</h1><p class="lede">Every record is a dot; every line is a sourced or linked relationship. '
                'Drag to rearrange, click a dot to open its page.</p><div id="graph-legend" class="legend"></div>'
                '<svg id="graph" data-src="/api/v1/graph.json" role="img" aria-label="Graph of records and relationships"></svg>'
                '<script src="/assets/graph.js" defer></script>'
                '<p class="meta">Prefer a list? <a href="/api/v1/index.json">Browse the index</a>.</p>')
        return self.page("Graph", body, "Interactive graph of the knowledge base", path="/graph/")

    # ---- data outputs ------------------------------------------------------------
    # ---- Extra read-only API files (all static: no server, no key) ----
    API_FILES = [
        ("/api/v1/index.json", "Every record: id, name, kind, one-line summary, page address, date last checked."),
        ("/api/v1/records.json", "Every record in full, with relationships, quotes and sources."),
        ("/api/v1/records/{slug}.json", "One record in full."),
        ("/api/v1/graph.json", "Nodes and links, for drawing the graph."),
        ("/api/v1/changes.json", "Every record with the date it was last checked, newest first. Keep the newest date you saw and read down to it."),
        ("/feed.xml", "The same changes as an Atom feed, for feed readers and alert services."),
        ("/api/v1/trials.json", "Every trial with its registry number, status, phase, enrolment and dates."),
        ("/api/v1/relations.json", "Every relationship as one row: subject, relationship, object, evidence level, quote and the papers behind it."),
        ("/api/v1/sources.json", "Every source once, with the records that cite it."),
        ("/api/v1/sources.ris", "The sources as a RIS file for reference managers (Zotero, EndNote, Mendeley)."),
        ("/api/v1/sources.bib", "The sources as a BibTeX file."),
        ("/api/v1/records.csv", "Every record as a spreadsheet row."),
        ("/api/v1/relations.csv", "Every relationship as a spreadsheet row."),
        ("/api/v1/openapi.json", "Machine-readable description of these files (OpenAPI 3.1)."),
    ]

    def api_extras(self, out: Path, api: Path, attribution: str, pub: list[dict]) -> None:
        import csv
        import io
        dump = lambda name, obj: (api / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
        base = self.base or ""
        # Changes, newest first, and an Atom feed of the same
        ch = sorted(({"id": r["id"], "name": r["name"], "kind": r["kind"], "asOf": r.get("asOf") or "",
                      "url": base + self.url(r), "tldr": r.get("tldr", "")} for r in self.records),
                    key=lambda x: (x["asOf"], x["name"]), reverse=True)
        dump("changes.json", {"attribution": attribution, "built": self.today, "changes": ch})
        title = self.s.get("title", "")
        entries = "".join(
            f"<entry><title>{e(c['name'])}</title><id>{e(base + '/' + c['id'])}:{e(c['asOf'])}</id>"
            f"<link href=\"{e(c['url'])}\"/><updated>{e(c['asOf'] or self.today)}T00:00:00Z</updated>"
            f"<summary>{e(c['tldr'])}</summary></entry>" for c in ch[:50])
        (out / "feed.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><title>{e(title)}: changes</title>'
            f'<id>{e(base or title)}/feed.xml</id><updated>{e(ch[0]["asOf"] if ch and ch[0]["asOf"] else self.today)}T00:00:00Z</updated>'
            f'<link rel="self" href="{e(base)}/feed.xml"/><author><name>{e(title)}</name></author>{entries}</feed>\n', encoding="utf-8")
        # Trials
        trials = []
        for r in self.records:
            if r["kind"] != "trial":
                continue
            facts = r.get("facts") or {}
            fv = lambda k: (facts.get(k) or {}).get("value") if isinstance(facts.get(k), dict) else facts.get(k)
            reg = [x.split(":", 1)[1] for x in r.get("xrefs") or [] if x.upper().startswith("CLINICALTRIALS:")]
            trials.append({"id": r["id"], "name": r["name"], "registry_id": reg[0] if reg else None,
                           "status": r.get("status") or fv("status"), "phase": r.get("phase") or fv("phase"),
                           "enrollment": fv("enrollment"), "start_date": fv("start_date"),
                           "primary_completion_date": fv("primary_completion_date"),
                           "asOf": r.get("asOf"), "url": base + self.url(r)})
        dump("trials.json", {"attribution": attribution, "built": self.today, "trials": trials})
        # Relations, one row each
        rels = []
        for r in self.records:
            for rel in r.get("relations") or []:
                if rel.get("object") not in self.by_id:
                    continue
                rels.append({"subject": r["id"], "subject_name": r["name"], "predicate": rel["predicate"],
                             "relationship": self.phrase(rel["predicate"]), "object": rel["object"],
                             "object_name": self.by_id[rel["object"]]["name"],
                             "evidence_level": LEVEL_LABEL.get(rel.get("knowledgeLevel"), "Link"),
                             "quote": rel.get("quote", ""), "publications": rel.get("publications") or [],
                             "made_by": rel.get("agentType", "")})
        dump("relations.json", {"attribution": attribution, "built": self.today, "relations": rels})
        # Sources, each once
        srcs: dict = {}
        for r in self.records:
            for s_ in r.get("sources") or []:
                key = s_.get("doi") or s_.get("pmid") or s_.get("url")
                if not key:
                    continue
                item = srcs.setdefault(key, {"label": s_.get("label") or s_.get("url"), "url": s_.get("url"),
                                             "doi": s_.get("doi"), "pmid": s_.get("pmid"), "cited_by": []})
                if r["id"] not in item["cited_by"]:
                    item["cited_by"].append(r["id"])
        sources = sorted(srcs.values(), key=lambda x: (x["label"] or "").lower())
        dump("sources.json", {"attribution": attribution, "built": self.today, "sources": sources})
        ris, bib = [], []
        for i, s_ in enumerate(sources, 1):
            ris += ["TY  - GEN", f"TI  - {s_['label']}"] + ([f"UR  - {s_['url']}"] if s_.get("url") else []) \
                + ([f"DO  - {s_['doi']}"] if s_.get("doi") else []) + ([f"AN  - PMID:{s_['pmid']}"] if s_.get("pmid") else []) + ["ER  - ", ""]
            fields = [f"  title = {{{s_['label']}}}"] + ([f"  url = {{{s_['url']}}}"] if s_.get("url") else []) \
                + ([f"  doi = {{{s_['doi']}}}"] if s_.get("doi") else []) + ([f"  note = {{PMID {s_['pmid']}}}"] if s_.get("pmid") else [])
            bib.append(f"@misc{{source{i},\n" + ",\n".join(fields) + "\n}\n")
        (api / "sources.ris").write_text("\n".join(ris), encoding="utf-8")
        (api / "sources.bib").write_text("\n".join(bib), encoding="utf-8")
        # Spreadsheets
        def to_csv(name: str, header: list[str], rows: list[list]) -> None:
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(header)
            w.writerows(rows)
            (api / name).write_text(buf.getvalue(), encoding="utf-8")
        to_csv("records.csv", ["id", "kind", "name", "summary", "last_checked", "url", "sources"],
               [[r["id"], r["kind"], r["name"], r.get("tldr", ""), r.get("asOf", ""), base + self.url(r),
                 " | ".join(s_.get("url", "") for s_ in r.get("sources") or [])] for r in self.records])
        to_csv("relations.csv", ["subject", "subject_name", "relationship", "object", "object_name", "evidence_level", "quote", "publications"],
               [[x["subject"], x["subject_name"], x["relationship"], x["object"], x["object_name"], x["evidence_level"],
                 x["quote"], " | ".join(x["publications"])] for x in rels])
        # OpenAPI description and a human guide
        paths = {}
        for path, desc in self.API_FILES:
            if path == "/feed.xml":
                continue
            mt = "text/csv" if path.endswith(".csv") else "application/x-research-info-systems" if path.endswith(".ris") \
                else "application/x-bibtex" if path.endswith(".bib") else "application/json"
            op = {"summary": desc, "responses": {"200": {"description": "OK", "content": {mt: {}}}}}
            if "{slug}" in path:
                op["parameters"] = [{"name": "slug", "in": "path", "required": True, "schema": {"type": "string"},
                                     "description": "The last part of the record's page address, for example cbt."}]
            paths[path] = {"get": op}
        dump("openapi.json", {"openapi": "3.1.0",
                              "info": {"title": f"{title} API", "version": "1",
                                       "description": f"Read-only, static JSON, CSV and citation files, rebuilt every night. {attribution}. No key needed."},
                              "servers": [{"url": base or "/"}], "paths": paths})
        rows = "".join(f'<tr><td><code>{e(p_)}</code></td><td>{e(d_)}</td></tr>' for p_, d_ in self.API_FILES)
        licence = e(self.s.get("licence_data", ""))
        body = (f"<h1>API</h1><p class=\"lede\">Free, read-only files, rebuilt every night. No key or sign-up. "
                f"Data licence: {licence}; commercial use needs a separate licence (see <a href=\"/about/\">About</a>).</p>"
                f'<div class="table-scroll"><table><thead><tr><th>Address</th><th>What it holds</th></tr></thead><tbody>{rows}</tbody></table></div>'
                f"<h2>For AI agents</h2><p>A short guide for language models is at <a href=\"/llms.txt\">/llms.txt</a>, and every record has a plain-text "
                f"page under <code>/context/</code>. A connector for AI tools (MCP) is in the repository's <code>mcp</code> folder.</p>"
                f'<p class="meta">Machine-readable description: <a href="/api/v1/openapi.json">/api/v1/openapi.json</a>.</p>')
        (out / "api" / "index.html").write_text(self.page("API", body, f"Free data files from {title}", path="/api/"), encoding="utf-8")
        self.paid_pages(out, api)

    def paid_pages(self, out: Path, api: Path) -> None:
        """Paid access (keyed API): /api/plans.json for the server side and the /keys/ page. Prices live in Stripe."""
        paid = self.s.get("paid_api") or {}
        plans = [{"id": str(p["id"]), "name": str(p.get("name") or p["id"]), "daily_requests": int(p.get("daily_requests") or 0),
                  "description": str(p.get("description") or "")} for p in paid.get("plans") or [] if p.get("id")]
        (api.parent / "plans.json").write_text(json.dumps({"plans": plans}, ensure_ascii=False, indent=1), encoding="utf-8")
        if not plans:
            return
        title = self.s.get("title", "")
        cards = "".join(
            f'<li><h2>{e(p_["name"])}</h2><p>{e(p_["description"])}</p><p class="meta">Up to {p_["daily_requests"]:,} requests a day. '
            f'Price shown at checkout.</p><form method="post" action="/keys/checkout"><input type="hidden" name="plan" value="{e(p_["id"])}">'
            f'<button type="submit">Get a {e(p_["name"])} key</button></form></li>' for p_ in plans)
        tools = ("search_records", "filter_records", "get_record", "related_records", "find_paths", "shared_links", "neighbourhood",
                 "list_sections", "list_kinds")
        body = (f'<h1>Paid access</h1><p class="lede">Query {e(title)} from your own app or service with a key: search, filters on any '
                f'field and links between records, answered from the published, approved data.</p>'
                f'<ul class="topic-list">{cards}</ul>'
                '<h2>What a key includes</h2><ul><li>The query API at <code>/api/v2/</code>, with the daily limit of your plan.</li>'
                f'<li>Use of the data in a product or paid service while the key is active ({e(self.s.get("licence_data", ""))} '
                'covers everything else).</li><li>Cancel any time; the key stops working at the end of the paid period.</li></ul>'
                '<h2>How to use it</h2><p>Send the key in a header: <code>Authorization: Bearer &lt;key&gt;</code>.</p>'
                '<div class="table-scroll"><table><thead><tr><th>Address</th><th>What it does</th></tr></thead><tbody>'
                + "".join(f"<tr><td><code>/api/v2/{t}</code></td><td>{e(d)}</td></tr>" for t, d in (
                    ("search_records?query=…", "Records whose name or summary matches the words."),
                    ("filter_records?where.kind==trial", "Records by any field (POST a JSON body for several fields)."),
                    ("get_record?id=…", "One record in full, with sources and quotes."),
                    ("related_records?id=…", "Records linked to or from a record."),
                    ("find_paths?from=…&to=…", "How two records are connected."),
                    ("usage", "Requests used today and your daily limit.")))
                + "</tbody></table></div>"
                f'<p class="meta">Tools: {", ".join(tools)}. The free data files on the <a href="/api/">API page</a> stay free.</p>')
        (out / "keys").mkdir(parents=True, exist_ok=True)
        (out / "keys" / "index.html").write_text(self.page("Paid access", body, f"Paid access to {title}", path="/keys/"), encoding="utf-8")

    def public_record(self, r: dict) -> dict:
        out = {k: v for k, v in r.items()}
        out["relations"] = [rel for rel in r.get("relations") or [] if rel.get("object") in self.by_id]
        out["url"] = (self.base or "") + self.url(r)
        out["linkedFrom"] = [{"id": s["id"], "predicate": rel["predicate"]} for s, rel in self.incoming.get(r["id"], [])]
        return out

    def context_md(self, r: dict) -> str:
        lines = [f"# {r['name']}", "", f"Kind: {self.kind_meta(r['kind'])['label']}. Last checked: {r.get('asOf')}.", "", r.get("tldr", ""), ""]
        for rel in r.get("relations") or []:
            if rel.get("object") in self.by_id:
                q = f' Quote: "{rel["quote"]}"' if rel.get("quote") else ""
                lines.append(f"- {self.phrase(rel['predicate'])} {self.by_id[rel['object']]['name']}.{q}")
        lines += ["", "Sources:"] + [f"- {s.get('label') or ''} {s.get('url')}" for s in r.get("sources") or []]
        lines += ["", f"Attribution: Data from {self.s.get('title', '')} ({self.base or 'site'}), {self.s.get('licence_data', '')}. Not medical advice."]
        return "\n".join(lines) + "\n"

    _kgx_present = False

    # ---- recent changes, suggest an edit, digest ----------------------------
    def change_list(self) -> list[dict]:
        return sorted(({"record": r, "asOf": r.get("asOf") or ""} for r in self.records),
                      key=lambda x: (x["asOf"], x["record"]["name"]), reverse=True)

    def changes_page(self) -> str:
        days: dict = defaultdict(list)
        for c in self.change_list():
            days[c["asOf"] or "undated"].append(c["record"])
        parts = []
        for day, recs in list(days.items())[:60]:
            items = "".join(f'<li><a href="{e(self.url(r))}">{e(r["name"])}</a> <span class="meta">{e(self.kind_meta(r["kind"])["label"])}</span>'
                            f'<br><span class="meta">{e(r.get("tldr", ""))}</span></li>' for r in recs)
            parts.append(f"<h2>{e(day)}</h2><ul class=\"plain\">{items}</ul>")
        body = ("<h1>Recent changes</h1><p class=\"lede\">Records added or re-checked, newest first.</p>"
                "<p>Follow along: <a href=\"/feed.xml\">feed for news readers</a> · <a href=\"/digest/\">weekly digest</a> · "
                "<a href=\"/api/v1/changes.json\">changes as data</a>.</p>" + "".join(parts))
        return self.page("Recent changes", body, "Records added or re-checked, newest first", path="/changes/")

    def suggest_page(self) -> str:
        repo = self.s.get("repo_url") or ""
        options = "".join(f'<option value="{e(r["id"])}">{e(r["name"])} ({e(self.kind_meta(r["kind"])["label"])})</option>'
                          for r in sorted(self.records, key=lambda x: x["name"].lower()))
        email = (f' Or email <a href="mailto:{e(self.contact)}">{e(self.contact)}</a>.' if self.contact else "")
        body = ("<h1>Suggest an edit</h1><p class=\"lede\">Spotted an error, a missing study or a better source? Tell us here. "
                "A person reviews every suggestion before anything changes.</p>"
                f'<div id="suggest" data-repo="{e(repo)}">'
                "<p><label for=\"sg-record\">Which record?</label><br><select id=\"sg-record\"><option value=\"\">A new record, or not sure</option>"
                f"{options}</select></p>"
                "<p><label for=\"sg-type\">What kind of change?</label><br><select id=\"sg-type\">"
                "<option>Correction</option><option>Missing or better source</option><option>New study or trial</option>"
                "<option>Missing topic or section</option><option>Other</option></select></p>"
                "<p><label for=\"sg-details\">Details</label><br><textarea id=\"sg-details\" rows=\"6\" cols=\"60\" "
                "placeholder=\"What is wrong or missing, and what should it say?\"></textarea></p>"
                "<p><label for=\"sg-source\">Source address (optional)</label><br><input id=\"sg-source\" type=\"url\" size=\"60\" "
                "placeholder=\"https://\"></p>"
                f'<p><a id="sg-send" class="button" href="{e(repo)}/issues/new" rel="nofollow noopener">Send the suggestion</a></p>'
                "</div>"
                "<p class=\"meta\">Sending opens a pre-filled public issue on GitHub, so you need a free GitHub account and what you "
                "write will be public. Do not include personal health details. This site does not store anything you type here."
                f"{email}</p>")
        return self.page("Suggest an edit", body, "Suggest a correction, source or new study", path="/suggest/")

    def digest(self, days: int = 7) -> dict:
        try:
            end = dt.date.fromisoformat(self.today)
        except ValueError:
            end = dt.date.today()
        start = (end - dt.timedelta(days=days)).isoformat()
        recs = [c["record"] for c in self.change_list() if c["asOf"] and c["asOf"] > start]
        title = self.s.get("title", "")
        subject = f"{title}: {len(recs)} updates in the week to {end.isoformat()}"
        base = self.base or ""
        lines = [subject, "", "Records added or re-checked this week. Every statement links to its source. Not medical advice.", ""]
        for r in recs:
            lines += [f"- {r['name']} ({self.kind_meta(r['kind'])['label']}): {r.get('tldr', '')}", f"  {base}{self.url(r)}"]
        if not recs:
            lines.append("No changes this week.")
        lines += ["", f"All changes: {base}/changes/", f"Suggest an edit: {base}/suggest/"]
        items = "".join(f'<li><a href="{e(base + self.url(r))}">{e(r["name"])}</a> ({e(self.kind_meta(r["kind"])["label"])})<br>'
                        f'{e(r.get("tldr", ""))}</li>' for r in recs) or "<li>No changes this week.</li>"
        html_body = (f"<h1>{e(subject)}</h1><p>Records added or re-checked this week. Every statement links to its source. "
                     f"Not medical advice.</p><ul>{items}</ul><p><a href=\"{e(base)}/changes/\">All changes</a> · "
                     f"<a href=\"{e(base)}/suggest/\">Suggest an edit</a></p>")
        return {"subject": subject, "from": start, "to": end.isoformat(), "count": len(recs),
                "records": [r["id"] for r in recs], "text": "\n".join(lines) + "\n", "html": html_body}

    def digest_page(self, d: dict) -> str:
        body = ("<h1>Weekly digest</h1><p class=\"lede\">What changed in the last seven days, in one page. "
                "The same text is ready to send as an email newsletter.</p>"
                f"<div class=\"digest\">{d['html']}</div>"
                "<p class=\"meta\">Email sign-up is coming. Until then, follow the <a href=\"/feed.xml\">feed</a> in any news reader.</p>")
        return self.page("Weekly digest", body, "What changed in the last seven days", path="/digest/")

    # ---- reference pages (data dictionary, sources, freshness, gaps) ----------
    SOURCE_INFO = {
        "clinicaltrials_gov_v2": ("ClinicalTrials.gov", "https://clinicaltrials.gov", "trial registry entries"),
        "europe_pmc": ("Europe PMC", "https://europepmc.org", "papers and abstracts"),
        "openfda_device": ("openFDA (devices)", "https://open.fda.gov", "FDA device decisions"),
        "openfda_label": ("openFDA (drug labels)", "https://open.fda.gov", "drug label facts"),
    }

    def schema_page(self) -> str:
        kinds = self.cfg.get("kinds") or {}
        rows = []
        for k, meta in kinds.items():
            km = self.kind_meta(k)
            cats = ", ".join((meta or {}).get("category") or []) or "website only"
            n = sum(1 for r in self.records if r["kind"] == k)
            rows.append(f"<tr><td><code>{e(k)}</code></td><td>{e(km['label'])}</td><td>{e(cats)}</td><td>{n}</td></tr>")
        preds = []
        for name, target in (self.cfg.get("predicates") or {}).items():
            preds.append(f"<tr><td><code>{e(name)}</code></td><td>{e(self.phrase(name))}</td><td><code>{e(target)}</code></td></tr>")
        fields = [("id", "Stable identifier of the record"), ("kind", "Record type (table above)"), ("name", "Display name"),
                  ("tldr", "One-sentence plain-English summary"), ("summary", "Longer plain-English summary"),
                  ("asOf", "Date the record was last checked"), ("status", "Trial status, where relevant"),
                  ("xrefs", "Exact codes in standard vocabularies"), ("closeMatches", "Related but not exact codes, with a note"),
                  ("facts", "Named facts, each with its own source"), ("relations", "Links to other records, each with a quote and an evidence level"),
                  ("evidence", "What a study reports (evidence fields below), each with a quote and its source"),
                  ("sources", "Every source the record relies on")]
        frows = "".join(f"<tr><td><code>{e(k)}</code></td><td>{e(v)}</td></tr>" for k, v in fields)
        ev = self.cfg.get("fields") or []
        evrows = "".join(f"<tr><td><code>{e(f.get('key'))}</code></td><td>{e(f.get('label'))}</td><td>{e(f.get('type', 'text'))}</td>"
                         f"<td>{e(f.get('status', 'draft'))}</td><td>{e(f.get('instruction'))}</td></tr>" for f in ev)
        req = ((self.cfg.get("codes") or {}).get("required") or {})
        crows = "".join(f"<tr><td><code>{e(k)}</code></td><td>{e(', '.join(v))}</td></tr>" for k, v in req.items())
        body = ("<h1>Data dictionary</h1><p class=\"lede\">What each record type, link and field means. The same definitions apply to the "
                "website, the open files and the API.</p>"
                "<h2>Record types</h2><div class=\"table-scroll\"><table><thead><tr><th>Key</th><th>Shown as</th><th>Biolink category</th><th>Records</th></tr></thead>"
                f"<tbody>{''.join(rows)}</tbody></table></div>"
                "<h2>Links between records</h2><div class=\"table-scroll\"><table><thead><tr><th>Key</th><th>Reads as</th><th>Biolink predicate</th></tr></thead>"
                f"<tbody>{''.join(preds)}</tbody></table></div>"
                "<h2>Fields on every record</h2><div class=\"table-scroll\"><table><thead><tr><th>Field</th><th>Meaning</th></tr></thead>"
                f"<tbody>{frows}</tbody></table></div>")
        if evrows:
            body += ("<h2>Evidence fields</h2><p>Draft fields are being tested and are not yet shown on records.</p>"
                     "<div class=\"table-scroll\"><table><thead><tr><th>Key</th><th>Label</th><th>Type</th><th>Status</th><th>What it asks</th></tr></thead>"
                     f"<tbody>{evrows}</tbody></table></div>")
        if crows:
            body += ("<h2>Standard codes required</h2><div class=\"table-scroll\"><table><thead><tr><th>Record type</th><th>Vocabularies</th></tr></thead>"
                     f"<tbody>{crows}</tbody></table></div>")
        return self.page("Data dictionary", body, "What each record type, link and field means", path="/schema/")

    def sources_page(self) -> str:
        items = []
        for name, conf in (self.cfg.get("feeds") or {}).items():
            src = (conf or {}).get("source", "")
            label, url, what = self.SOURCE_INFO.get(src, (src, "", "records"))
            look = conf.get("since_days")
            link = f'<a href="{ext(url)}" rel="nofollow noopener">{e(label)}</a>' if url else e(label)
            items.append(f"<tr><td>{link}</td><td>New {e(name)} ({e(what)})</td><td>Every night"
                         + (f", looking back {e(look)} days" if look else "") + "</td></tr>")
        for reg in self.cfg.get("registries") or []:
            if reg.get("enabled") is False:
                continue
            label, url, what = self.SOURCE_INFO.get(reg.get("source", ""), (reg.get("source", ""), "", ""))
            link = f'<a href="{ext(url)}" rel="nofollow noopener">{e(label)}</a>' if url else e(label)
            items.append(f"<tr><td>{link}</td><td>Checks existing {e(reg.get('kind'))} records against the registry "
                         f"({e(', '.join(reg.get('compare') or []))})</td><td>Every night</td></tr>")
        if (self.cfg.get("doi_check") or {}).get("resolver"):
            items.append('<tr><td><a href="https://europepmc.org" rel="nofollow noopener">Europe PMC</a></td>'
                         "<td>Confirms that every cited paper exists and that quotes match</td><td>Every night</td></tr>")
        body = ("<h1>Data sources</h1><p class=\"lede\">Where the records come from and how often each source is read. "
                "New items arrive as proposals; a person approves every change before it is published.</p>"
                "<div class=\"table-scroll\"><table><thead><tr><th>Source</th><th>What we take</th><th>How often</th></tr></thead>"
                f"<tbody>{''.join(items)}</tbody></table></div>"
                "<p class=\"meta\">Each source's own terms apply to its content. Our summaries link back to the source.</p>")
        return self.page("Data sources", body, "Where the records come from", path="/data-sources/")

    def freshness_rows(self) -> list[dict]:
        rules = self.cfg.get("freshness") or []
        out = []
        for r in self.records:
            rule = freshness_rules.rule_for(r, rules)
            try:
                last = dt.date.fromisoformat(str(r.get("asOf")))
            except ValueError:
                last = None
            due = (last + dt.timedelta(days=rule["days"])).isoformat() if (last and rule) else None
            out.append({"record": r, "last": r.get("asOf"), "due": due,
                        "overdue": bool(due and due < self.today), "critical": bool(rule and rule.get("critical"))})
        return sorted(out, key=lambda x: (x["due"] or "9999"))

    def freshness_page(self) -> str:
        rows = "".join(
            f'<tr><td><a href="{e(self.url(x["record"]))}">{e(x["record"]["name"])}</a></td>'
            f'<td>{e(self.kind_meta(x["record"]["kind"])["label"])}</td><td>{e(x["last"])}</td>'
            f'<td>{e(x["due"] or "no rule")}{" (overdue)" if x["overdue"] else ""}</td></tr>' for x in self.freshness_rows())
        body = ("<h1>Re-check dates</h1><p class=\"lede\">When each record was last checked and when it is due again. "
                "Records past their date are flagged in the nightly checks.</p>"
                "<div class=\"table-scroll\"><table><thead><tr><th>Record</th><th>Type</th><th>Last checked</th><th>Due</th></tr></thead>"
                f"<tbody>{rows}</tbody></table></div>")
        return self.page("Re-check dates", body, "When each record was last checked", path="/freshness/")

    def gaps(self) -> dict:
        kinds = list((self.cfg.get("kinds") or {}).keys())
        empty = [k for k in kinds if not any(r["kind"] == k for r in self.records)]
        no_links = [r for r in self.records if not (r.get("relations") or self.incoming.get(r["id"]))]
        one_source = [r for r in self.records if len(r.get("sources") or []) < 2 and r["kind"] not in ("trial", "paper")]
        req = (self.cfg.get("codes") or {}).get("required") or {}
        no_code = [r for r in self.records if r["kind"] in req
                   and not any(str(x).split(":", 1)[0].upper() in {v.upper() for v in req[r["kind"]]} for x in r.get("xrefs") or [])]
        questions = [r for r in self.records if r["kind"] == "open_question"]
        return {"empty": empty, "no_links": no_links, "one_source": one_source, "no_code": no_code, "questions": questions}

    def gaps_page(self) -> str:
        g = self.gaps()

        def lst(recs):
            if not recs:
                return "<p>None.</p>"
            return "<ul>" + "".join(f'<li><a href="{e(self.url(r))}">{e(r["name"])}</a></li>' for r in recs) + "</ul>"
        empty = ("<ul>" + "".join(f"<li>{e(self.kind_meta(k)['plural'])}</li>" for k in g["empty"]) + "</ul>") if g["empty"] else "<p>None.</p>"
        body = ("<h1>What's missing</h1><p class=\"lede\">Known gaps in this knowledge base, listed so that anyone can help fill them. "
                "This list is rebuilt every night.</p>"
                "<h2>Sections with no records yet</h2>" + empty
                + "<h2>Records not linked to anything</h2>" + lst(g["no_links"])
                + "<h2>Records resting on a single source</h2>" + lst(g["one_source"])
                + "<h2>Records without a standard code</h2>" + lst(g["no_code"])
                + "<h2>Open research questions</h2>" + lst(g["questions"])
                + (f'<p class="meta">Can you fill a gap? <a href="{ext(self.s.get("repo_url"))}/issues/new?title=Gap">Suggest a source</a>.</p>'
                   if self.s.get("repo_url") else ""))
        return self.page("What's missing", body, "Known gaps in this knowledge base", path="/gaps/")

    def build(self, out: Path, exports: Path | None):
        if out.exists():
            shutil.rmtree(out)
        (out / "assets").mkdir(parents=True)
        admin = Path(__file__).resolve().parent / "admin"
        if admin.is_dir():
            shutil.copytree(admin, out / "admin")
        for f in ASSETS.iterdir():
            shutil.copy(f, out / "assets" / f.name)
        if exports and exports.exists():
            kgx = list(exports.glob("core_*.jsonl"))
            if kgx:
                self._kgx_present = True
                (out / "api/v1/kgx").mkdir(parents=True)
                for f in kgx:
                    shutil.copy(f, out / "api/v1/kgx" / f.name)
                (out / "api/v1/kgx/index.html").write_text(self.page("Biolink KGX files", "<h1>Biolink KGX files</h1><ul>" + "".join(
                    f'<li><a href="{e(f.name)}">{e(f.name)}</a></li>' for f in kgx) + "</ul>", path="/api/v1/kgx/"), encoding="utf-8")

        groups: dict = {}
        order = list(self.kinds) + sorted({r["kind"] for r in self.records} - set(self.kinds))
        for k in order:
            recs = [r for r in self.records if r["kind"] == k]
            if recs:
                groups[k] = recs
        urls = ["/", "/about/", "/graph/", "/disclaimer/", "/privacy/", "/corrections/", "/changes/", "/suggest/", "/digest/",
                "/schema/", "/data-sources/", "/freshness/", "/gaps/"]
        for k, recs in groups.items():
            d = out / self.kind_meta(k)["path"]
            d.mkdir(parents=True, exist_ok=True)
            (d / "index.html").write_text(self.kind_index(k, recs), encoding="utf-8")
            urls.append(f"/{self.kind_meta(k)['path']}/")
            for r in recs:
                p = out / self.url(r).strip("/")
                p.mkdir(parents=True, exist_ok=True)
                (p / "index.html").write_text(self.record_page(r), encoding="utf-8")
                urls.append(self.url(r))
        (out / "index.html").write_text(self.home(groups), encoding="utf-8")
        for name, content in (("about", self.about()), ("graph", self.graph_page()), ("disclaimer", self.disclaimer()),
                              ("privacy", self.privacy()), ("corrections", self.corrections()),
                              ("changes", self.changes_page()), ("suggest", self.suggest_page()),
                              ("schema", self.schema_page()), ("data-sources", self.sources_page()),
                              ("freshness", self.freshness_page()), ("gaps", self.gaps_page())):
            (out / name).mkdir(exist_ok=True)
            (out / name / "index.html").write_text(content, encoding="utf-8")
        (out / "404.html").write_text(self.page("Not found", "<h1>Page not found</h1><p><a href=\"/\">Back to the start</a></p>"), encoding="utf-8")

        api = out / "api/v1"
        (api / "records").mkdir(parents=True, exist_ok=True)
        attribution = f"Data from {self.s.get('title', '')} ({self.base or 'this site'}), {self.s.get('licence_data', '')}"
        pub = [self.public_record(r) for r in self.records]
        index = [{"id": r["id"], "name": r["name"], "kind": r["kind"], "kind_label": self.kind_meta(r["kind"])["label"],
                  "tldr": r.get("tldr", ""), "url": self.url(r), "asOf": r.get("asOf")} for r in self.records]
        (api / "index.json").write_text(json.dumps({"attribution": attribution, "built": self.today, "records": index}, ensure_ascii=False), encoding="utf-8")
        (api / "records.json").write_text(json.dumps({"attribution": attribution, "built": self.today, "records": pub}, ensure_ascii=False, indent=1), encoding="utf-8")
        for r, p in zip(self.records, pub):
            (api / "records" / f"{self.slugs[r['id']]}.json").write_text(json.dumps({"attribution": attribution, "record": p}, ensure_ascii=False, indent=1), encoding="utf-8")
        degree: dict = defaultdict(int)
        edges = []
        for r in self.records:
            for rel in r.get("relations") or []:
                if rel.get("object") in self.by_id:
                    edges.append({"source": r["id"], "target": rel["object"], "label": self.phrase(rel["predicate"])})
                    degree[r["id"]] += 1
                    degree[rel["object"]] += 1
        nodes = [{"id": i["id"], "name": i["name"], "kind_label": i["kind_label"], "url": i["url"], "degree": degree[i["id"]]} for i in index]
        (api / "graph.json").write_text(json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False), encoding="utf-8")
        self.api_extras(out, api, attribution, pub)
        d = self.digest()
        (out / "digest").mkdir(exist_ok=True)
        (out / "digest" / "index.html").write_text(self.digest_page(d), encoding="utf-8")
        (out / "digest" / "email.txt").write_text(d["text"], encoding="utf-8")
        (out / "digest" / "email.html").write_text(f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{e(d['subject'])}</title></head>"
                                                   f"<body>{d['html']}</body></html>\n", encoding="utf-8")
        (api / "digest.json").write_text(json.dumps({"attribution": attribution, **{k: v for k, v in d.items() if k != "html"}},
                                                    ensure_ascii=False, indent=1), encoding="utf-8")

        ctx = out / "context"
        ctx.mkdir()
        for r in self.records:
            (ctx / f"{self.slugs[r['id']]}.md").write_text(self.context_md(r), encoding="utf-8")
        llms = [f"# {self.s.get('title', '')}", "", f"> {self.s.get('tagline', '')}", "",
                "Open, cited knowledge graph. Not medical advice. Every statement links to its source.", "",
                "## Data", "- [API guide](/api/)", "- [All records (JSON)](/api/v1/records.json)", "- [Index (JSON)](/api/v1/index.json)",
                "- [Graph (JSON)](/api/v1/graph.json)", "- [Changes, newest first (JSON)](/api/v1/changes.json)", "- [Trials (JSON)](/api/v1/trials.json)",
                "- [Relations with evidence levels (JSON)](/api/v1/relations.json)", "- [Sources (JSON)](/api/v1/sources.json)"]
        if self._kgx_present:
            llms.append("- [Biolink KGX files](/api/v1/kgx/)")
        llms += ["", "## Records"] + [f"- [{r['name']}](/context/{self.slugs[r['id']]}.md): {r.get('tldr', '')}" for r in self.records]
        (out / "llms.txt").write_text("\n".join(llms) + "\n", encoding="utf-8")

        if self.base:
            sm = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
            sm += [f"<url><loc>{e(self.base + u)}</loc></url>" for u in urls]
            sm.append("</urlset>")
            (out / "sitemap.xml").write_text("\n".join(sm) + "\n", encoding="utf-8")
        if self.test:
            (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
            (out / "_headers").write_text(SECURITY_HEADERS.replace("/*\n", "/*\n  X-Robots-Tag: noindex, nofollow\n", 1) + CORS + ADMIN_HEADERS, encoding="utf-8")
        else:
            (out / "robots.txt").write_text("User-agent: *\nAllow: /\nDisallow: /admin/\n" + (f"Sitemap: {self.base}/sitemap.xml\n" if self.base else ""), encoding="utf-8")
            (out / "_headers").write_text(security_headers(bool(self.analytics)) + CORS + ADMIN_HEADERS, encoding="utf-8")
        (out / "_routes.json").write_text(ROUTES + "\n", encoding="utf-8")
        return {"pages": len(urls), "records": len(self.records), "withheld": sorted(self.held)}


def held_records(records: list[dict], cfg: dict, held_file: Path | None) -> set[str]:
    with tempfile.TemporaryDirectory() as tmp:
        held = set(audit.run(records, cfg, tmp)["held_records"])
    if held_file and held_file.exists():
        held |= set(json.loads(held_file.read_text(encoding="utf-8")).get("held_records", []))
    return held


# ---- hub: one site, one section per topic -------------------------------------------------------------------

LINK_ATTR = re.compile(r'((?:href|src|data-index)=")/(?!/|assets/)')
MD_LINK = re.compile(r"\]\(/(?!/|assets/)")
JSON_URL = re.compile(r'("url":\s*")/(?!/)')


def prefix_section(folder: Path, sid: str) -> None:
    """Point every site-relative link in a section's output at /<sid>/; shared assets stay at /assets/."""
    for f in folder.rglob("*"):
        if not f.is_file():
            continue
        if f.suffix in (".html", ".xml"):
            f.write_text(LINK_ATTR.sub(rf"\1/{sid}/", f.read_text(encoding="utf-8")), encoding="utf-8")
        elif f.suffix in (".md", ".txt"):
            f.write_text(MD_LINK.sub(f"](/{sid}/", f.read_text(encoding="utf-8")), encoding="utf-8")
        elif f.suffix == ".json":
            f.write_text(JSON_URL.sub(rf"\1/{sid}/", f.read_text(encoding="utf-8")), encoding="utf-8")


def load_section_data(cfg_path: Path, rec_path: Path) -> tuple[dict, list[dict], set[str], dict]:
    cfg = load_config(cfg_path)
    records = load_records(rec_path)
    held = held_records(records, cfg, rec_path.parent / "held_records.json")
    checks_file = rec_path.parent / "summary_checks.json"
    checks = {}
    if checks_file.exists():
        try:
            checks = json.loads(checks_file.read_text(encoding="utf-8")).get("records") or {}
        except (ValueError, AttributeError):
            checks = {}
    return cfg, records, held, checks


def admin_config(hub_data: dict, root: Path | None = None) -> dict:
    """Editor settings for the whole hub: the single-topic screens (site/admin/config.yml) repeated for every enabled
    section, each pointed at that section's records file and, when it has one, its evidence fields file. The record
    kinds offered come from the section's own settings. One editor at /admin/ then covers every section."""
    import copy
    root = root or Path(__file__).resolve().parents[1]
    base = yaml.safe_load((Path(__file__).resolve().parent / "admin" / "config.yml").read_text(encoding="utf-8"))
    data_t = next(c for c in base["collections"] if c["name"] == "data")
    fields_t = next((c for c in base["collections"] if c["name"] == "settings"), None)
    out = {k: v for k, v in base.items() if k != "collections"}
    out["collections"] = []
    # The editor saves to this site's own repository and links to this site (read from the main section's settings).
    main = next((s for s in hub_data["sections"] if s["id"] == hub_data.get("legacy_root")), None) or hub_load.enabled(hub_data)[0]
    repo_url = str(((load_config(main["config"]).get("site") or {}).get("repo_url")) or "")
    m = re.match(r"https://github\.com/([^/]+/[^/#?]+)", repo_url)
    if m:
        out["backend"] = {**out.get("backend", {}), "repo": m.group(1).removesuffix(".git")}
    if hub_data.get("base_url"):
        out["site_url"] = hub_data["base_url"]
    for sec in hub_load.enabled(hub_data):
        cfg = load_config(sec["config"])
        title = (cfg.get("site") or {}).get("title") or sec["id"]
        rel = lambda p: str(Path(p).resolve().relative_to(root.resolve()))  # noqa: E731
        d = copy.deepcopy(data_t)
        d["name"], d["label"] = f"data_{sec['id'].replace('-', '_')}", f"Records: {title}"
        d["files"][0]["file"] = rel(sec["records"])
        d["files"][0]["name"] = f"records_{sec['id'].replace('-', '_')}"
        for f in d["files"][0]["fields"]:
            if f.get("name") == "records":
                for sub in f["fields"]:
                    if sub.get("name") == "kind":
                        sub["options"] = list((cfg.get("kinds") or {}).keys()) or sub["options"]
        out["collections"].append(d)
        if fields_t and cfg.get("fields_file"):
            fc = copy.deepcopy(fields_t)
            fc["name"], fc["label"] = f"fields_{sec['id'].replace('-', '_')}", f"Evidence fields: {title}"
            fc["files"][0]["name"] = f"fields_{sec['id'].replace('-', '_')}"
            fc["files"][0]["label"] = f"{title} evidence fields"
            fc["files"][0]["file"] = rel(Path(sec["config"]).resolve().parent / str(cfg["fields_file"]))
            out["collections"].append(fc)
    return out


def build_hub(hub_data: dict, out: Path, exports: Path | None, today: str) -> dict:
    """Build every enabled section into /<id>/ and a hub front page, shared assets and routing files at the root."""
    if out.exists():
        shutil.rmtree(out)
    (out / "assets").mkdir(parents=True)
    for f in ASSETS.iterdir():
        shutil.copy(f, out / "assets" / f.name)
    base = hub_data["base_url"]
    built, test_any, analytics = [], False, False
    for sec in hub_load.enabled(hub_data):
        cfg, records, held, checks = load_section_data(sec["config"], sec["records"])
        cfg = {**cfg, "site": {**(cfg.get("site") or {}), **({"base_url": f"{base}/{sec['id']}"} if base else {})}}
        site = Site(cfg, records, held, today, checks)
        with tempfile.TemporaryDirectory() as tmp:
            res = site.build(Path(tmp) / "s", exports if sec["id"] == hub_data["legacy_root"] else None)
            target = out / sec["id"]
            shutil.copytree(Path(tmp) / "s", target)
        for name in ("assets", "_headers", "robots.txt", "admin"):
            p = target / name
            shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
        prefix_section(target, sec["id"])
        for f in target.rglob("*.html"):
            f.write_text(f.read_text(encoding="utf-8").replace('<footer class="site"><div class="wrap foot-grid">',
                         f'<footer class="site"><p class="wrap foot-hub"><a href="/">{e(hub_data["title"])}: all sections</a></p>'
                         '<div class="wrap foot-grid">', 1), encoding="utf-8")
        test_any = test_any or site.test
        analytics = analytics or bool(site.analytics)
        built.append({"id": sec["id"], "title": site.s.get("title", sec["id"]), "tagline": site.s.get("tagline", ""),
                      "records": len(site.records), "pages": res["pages"], "url": f"/{sec['id']}/",
                      "api": f"/{sec['id']}/api/v1/index.json", "test": site.test, "withheld": res["withheld"]})
    front_cfg = {"site": {"title": hub_data["title"], "tagline": hub_data["tagline"], "base_url": base, "test_site": test_any}}
    front = Site(front_cfg, [], set(), today)
    # One search index across all topics: every section's own index, each entry labelled with its topic.
    combined = []
    for n, b in enumerate(built):
        try:
            recs = json.loads((out / b["id"] / "api" / "v1" / "index.json").read_text(encoding="utf-8")).get("records") or []
        except (OSError, ValueError):
            recs = []
        for r in recs:
            combined.append({**r, "kind_label": f'{b["title"]}, {str(r.get("kind_label") or "").lower()}', "topic": b["id"], "key": n % 8 + 1})
    keys = {b["id"]: n % 8 + 1 for n, b in enumerate(built)}
    # The Topics menu: every topic, on every page of the hub; scales to any number of topics.
    menu = ('<details class="topics-menu"><summary>Topics</summary><div class="menu">'
            + "".join(f'<a href="{e(b["url"])}"><i class="key k{keys[b["id"]]}" aria-hidden="true"></i>{e(b["title"])}</a>' for b in built)
            + "</div></details>")
    nav = menu
    total = sum(b["records"] for b in built)
    shown = built[:9]
    cards = ("" if hub_data.get("topic_cards", True) is False else
             '<section><h2>Explore a topic</h2><ul class="topic-list">'
             + "".join(f'<li><a class="topic" href="{e(b["url"])}"><span class="topic-name"><i class="key k{keys[b["id"]]}" aria-hidden="true"></i>{e(b["title"])}</span>'
                       f'<span class="topic-tag">{e(b["tagline"])}</span><span class="meta">{b["records"]} records</span></a></li>' for b in shown)
             + "</ul>" + (f'<p class="meta">{len(built) - len(shown)} more in the Topics menu at the top of every page.</p>' if len(built) > len(shown) else "")
             + "</section>")
    recent = sorted(combined, key=lambda r: str(r.get("asOf") or ""), reverse=True)[:6]
    recent_html = "".join(f'<li><a href="{e(r["url"])}">{e(r["name"])}</a><span class="meta"><i class="key k{r["key"]}" aria-hidden="true"></i>'
                          f'{e(r["kind_label"])}, checked {e(r.get("asOf"))}</span></li>' for r in recent)
    body = (f'<section class="plate"><div class="plate-main"><h1 class="atlas-title">{e(hub_data["title"])}</h1>'
            f'<p class="lede">{e(hub_data["tagline"])}</p>'
            '<label for="site-search" class="field-label">Search all topics</label>'
            '<input id="site-search" type="search" data-index="/hub/index.json" placeholder="Try: sound therapy, inflammation, trial">'
            '<ul id="search-results" class="results"></ul>' + front.banner() + '</div>'
            '<aside class="legend-panel" aria-label="Topics"><h2>Topics</h2><ul class="legend-list">'
            + "".join(f'<li><a href="{e(b["url"])}"><i class="key k{keys[b["id"]]}" aria-hidden="true"></i>'
                      f'<span class="lg-name">{e(b["title"])}</span><span class="lg-n">{b["records"]}</span></a></li>' for b in built)
            + f'</ul><p class="plate-foot">{total} records across {len(built)} topics. Re-checked every night.</p></aside></section>'
            + cards
            + '<section class="method"><h2>How every page is checked</h2><ul class="checks">'
              '<li><strong>Sourced.</strong> Every statement links to a primary source, with a short quote where it states a finding.</li>'
              '<li><strong>Re-checked nightly.</strong> Quotes are found again in their source, trial statuses are compared with the registry, and stale records are flagged.</li>'
              '<li><strong>Approved by a person.</strong> Changes found overnight are proposed, never applied, until someone approves them.</li></ul></section>'
            + (f'<section class="recent"><h2>Recently checked across topics</h2><ul class="recent-list">{recent_html}</ul></section>' if recent_html else "")
            + '<p class="meta">Every topic uses the same open engine, standard codes and nightly checks, so links '
              'between topics can be found. Data for AI tools: <a href="/llms.txt">llms.txt</a>, '
              '<a href="/hub/sections.json">topics as data</a>.</p>')
    # Every section page gets the Topics menu first in its top bar.
    for b in built:
        for f in (out / b["id"]).rglob("*.html"):
            t = f.read_text(encoding="utf-8")
            f.write_text(t.replace('<nav class="top" aria-label="Main">', '<nav class="top" aria-label="Main">' + menu, 1), encoding="utf-8")

    def chrome(page: str) -> str:
        page = re.sub(r'<nav class="top" aria-label="Main">.*?</nav>', f'<nav class="top" aria-label="Main">{nav}</nav>', page, count=1, flags=re.S)
        return re.sub(r'<footer class="site">.*?</footer>', '<footer class="site"><div class="wrap">Not medical advice. Every statement '
                      'links to its source. Each topic has its own disclaimer, privacy and corrections pages.</div></footer>',
                      page, count=1, flags=re.S)
    (out / "index.html").write_text(chrome(front.page(hub_data["title"], body, hub_data["tagline"], path="/")), encoding="utf-8")
    (out / "404.html").write_text(chrome(front.page("Not found", '<h1>Page not found</h1><p><a href="/">Back to the start</a></p>')),
                                  encoding="utf-8")
    (out / "hub").mkdir()
    (out / "hub" / "index.json").write_text(json.dumps({"built": today, "records": combined}, ensure_ascii=False), encoding="utf-8")
    (out / "hub" / "sections.json").write_text(json.dumps({"title": hub_data["title"], "built": today,
                                                          "main": hub_data.get("legacy_root") or (built[0]["id"] if built else None),
                                                          "sections": built},
                                                         ensure_ascii=False, indent=1), encoding="utf-8")
    llms = [f"# {hub_data['title']}", "", f"> {hub_data['tagline']}", "", "Open, cited knowledge graphs, one per section. Not medical advice.", "",
            "## Sections"] + [f"- [{b['title']}](/{b['id']}/llms.txt): {b['tagline']}" for b in built]
    (out / "llms.txt").write_text("\n".join(llms) + "\n", encoding="utf-8")
    cors = "".join(f"/{b['id']}/api/*\n  Access-Control-Allow-Origin: *\n/{b['id']}/context/*\n  Access-Control-Allow-Origin: *\n" for b in built)
    cors += "/hub/*\n  Access-Control-Allow-Origin: *\n"
    if test_any:
        (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
        (out / "_headers").write_text(SECURITY_HEADERS.replace("/*\n", "/*\n  X-Robots-Tag: noindex, nofollow\n", 1) + cors, encoding="utf-8")
    else:
        sm = "".join(f"Sitemap: {base}/{b['id']}/sitemap.xml\n" for b in built) if base else ""
        (out / "robots.txt").write_text("User-agent: *\nAllow: /\nDisallow: /admin/\n" + sm, encoding="utf-8")
        (out / "_headers").write_text(security_headers(analytics) + cors, encoding="utf-8")
    (out / "_routes.json").write_text(ROUTES + "\n", encoding="utf-8")
    # One editor for the whole hub at /admin/, with screens for every section (the per-section copies were removed).
    admin_src = Path(__file__).resolve().parent / "admin"
    if admin_src.is_dir():
        shutil.copytree(admin_src, out / "admin")
        (out / "admin" / "config.yml").write_text(
            "# Generated from hub.yaml by site/build_site.py: one Records screen (and Evidence fields screen) per section.\n"
            + yaml.safe_dump(admin_config(hub_data), sort_keys=False, allow_unicode=True), encoding="utf-8")
        with open(out / "_headers", "a", encoding="utf-8") as h:
            h.write(ADMIN_HEADERS)
    legacy = hub_data["legacy_root"]
    if legacy and (out / legacy).exists():
        rules = []
        for p in sorted((out / legacy).iterdir()):
            if p.is_dir():
                rules += [f"/{p.name} /{legacy}/{p.name}/ 301", f"/{p.name}/* /{legacy}/{p.name}/:splat 301"]
            elif p.name in ("feed.xml", "sitemap.xml"):
                rules.append(f"/{p.name} /{legacy}/{p.name} 301")
        static = [r for r in rules if "*" not in r]
        dynamic = [r for r in rules if "*" in r]
        (out / "_redirects").write_text("\n".join(static + dynamic) + "\n", encoding="utf-8")
    return {"sections": built, "pages": 2 + sum(b["pages"] for b in built), "records": sum(b["records"] for b in built)}


def hub_mode(args) -> dict | None:
    """The hub to build, or None for a single-topic build: --hub given, or hub.yaml at the repository root with two
    or more enabled sections (unless --single)."""
    if args.single:
        return None
    path = Path(args.hub) if args.hub else hub_load.HUB_FILE
    if not path.exists():
        return None
    data = hub_load.load(path)
    if args.hub or len(hub_load.enabled(data)) >= 2:
        return data
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the website from the records")
    ap.add_argument("--config", help="single topic: its settings file")
    ap.add_argument("--records", help="single topic: its records file")
    ap.add_argument("--hub", help="hub file (default: hub.yaml, used when it lists two or more enabled sections)")
    ap.add_argument("--single", action="store_true", help="build only the topic given by --config and --records")
    ap.add_argument("--out", default="public")
    ap.add_argument("--held", help="held_records.json from the nightly checks (default: next to the records file)")
    ap.add_argument("--exports", default="exports", help="folder with Biolink KGX exports to publish, if present")
    args = ap.parse_args(argv)
    try:
        hub_data = hub_mode(args)
    except KitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if hub_data:
        try:
            res = build_hub(hub_data, Path(args.out), Path(args.exports) if args.exports else None, dt.date.today().isoformat())
        except KitError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"Built hub with {len(res['sections'])} sections, {res['pages']} pages, {res['records']} records into {args.out}")
        return 0
    if not (args.config and args.records) and hub_load.HUB_FILE.exists():
        try:
            args.config, args.records = (str(hub_load.ROOT / p) for p in hub_load.default_paths())   # one section on
        except KitError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if not (args.config and args.records):
        print("error: give --config and --records, or a hub file", file=sys.stderr)
        return 2
    try:
        cfg = load_config(args.config)
        records = load_records(args.records)
    except KitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    held_file = Path(args.held) if args.held else Path(args.records).parent / "held_records.json"
    held = held_records(records, cfg, held_file)
    checks_file = Path(args.records).parent / "summary_checks.json"
    summary_checks = {}
    if checks_file.exists():
        try:
            summary_checks = json.loads(checks_file.read_text(encoding="utf-8")).get("records") or {}
        except (ValueError, AttributeError):
            summary_checks = {}
    site = Site(cfg, records, held, dt.date.today().isoformat(), summary_checks)
    result = site.build(Path(args.out), Path(args.exports) if args.exports else None)
    if hub_load.HUB_FILE.exists() and (Path(args.out) / "admin").is_dir():
        # The editor's screens and repository come from this site's own hub file, not from the template.
        (Path(args.out) / "admin" / "config.yml").write_text(
            "# Generated from hub.yaml by site/build_site.py.\n"
            + yaml.safe_dump(admin_config(hub_load.load()), sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"Built {result['pages']} pages from {result['records']} records into {args.out}"
          + (f"; withheld {len(result['withheld'])}: {', '.join(result['withheld'])}" if result["withheld"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
