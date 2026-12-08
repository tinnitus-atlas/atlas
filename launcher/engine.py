"""Launcher engine: stand up a new section of the hub (step 1 Topic, step 5 First build, and the control page).

Every action is a plain function: all input arrives with the call, nothing is asked mid-run, and errors are plain
English with what to do next (LauncherError). The engine has no Mac-only parts and talks to GitHub through its web
API only (no git, no gh), so the same code can run behind a hosted page later.

  propose(topic, ...)        ask a language model (any OpenAI-compatible server) for the section's settings and
                             starter records, as a proposal the owner reviews and edits
  check(proposal, http)      look every standard code up in the Ontology Lookup Service (EBI) and grade it
                             exact, close or not found; check the urgent-care source
  section_files(...)         the files the section needs: settings, evidence fields, starter records, hub entry
  open_pull_request(...)     one pull request with those files; the owner ticks Ship it to switch the section on
  status(...)                the control page: each section, its records, open reviews and last nightly run
"""
from __future__ import annotations

import base64
import copy
import datetime as dt
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

import yaml

ROOT = Path(__file__).resolve().parents[1]
OLS = "https://www.ebi.ac.uk/ols4/api"
ONTOLOGY_OF = {"MONDO": "mondo", "HP": "hp", "UBERON": "uberon", "MAXO": "maxo", "CHEBI": "chebi", "DOID": "doid"}
# Public-health sources accepted for the urgent-care wording (the owner confirms the text on the page itself).
HEALTH_SOURCES = ("nhs.uk", "cdc.gov", "nih.gov", "medlineplus.gov", "who.int", "nice.org.uk", "mayoclinic.org",
                  "healthdirect.gov.au", "gesundheitsinformation.de")
CODE = re.compile(r"^[A-Z][A-Z0-9]*:\d+$")
SECTION_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
KINDS_FOR_CODES = {"condition": ["MONDO", "HP"], "related_condition": ["MONDO", "HP"], "anatomy": ["UBERON"]}


class LauncherError(Exception):
    """A problem the person can fix; the message says how."""


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40]


# ---- step 1: the proposal -----------------------------------------------------------------------------------

PROMPT = """You help set up a new section of an open, cited knowledge base about a health topic.
Topic: {topic}
{hint}
Answer with ONE JSON object and nothing else, with these keys:
  "title": the section's site title (2-4 words, ending in "Atlas"),
  "tagline": one plain sentence saying what the section maps,
  "subject": a short noun phrase for the topic (lower case),
  "central": {{"name": ..., "kind": "condition" | "anatomy" | "related_condition", "code": a standard code such as
             MONDO:0005015, HP:0012743 or UBERON:0035818, or "" if you are not sure}},
  "related": a list of up to 6 {{"name", "kind", "code", "relation"}} for closely related conditions or body parts;
             relation is one of "related_to", "has_phenotype", "located_in", "subtype_of",
  "trials_query": the term to search ClinicalTrials.gov with,
  "paper_terms": 1-5 phrases a paper title would contain,
  "urgent_care": {{"text": when to seek urgent care, in plain words, or "" if not a medical condition,
                  "source_url": the public-health page (for example nhs.uk) that says so, or ""}}
Use only codes you are sure of; an empty code is better than a wrong one. Never invent a source address."""


def ask_model(prompt: str, base_url: str, model: str, api_key: str = "",
              post: Callable[[str, dict, dict], dict] | None = None) -> dict:
    """One chat request to an OpenAI-compatible server (a local model server or a hosted one); returns the JSON
    object the model answered with."""
    if not base_url or not model:
        raise LauncherError("No model is set: enter the model server address and the model name under Connect.")
    body = {"model": model, "temperature": 0.2, "messages": [{"role": "user", "content": prompt}]}
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {api_key}"} if api_key else {})}
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        data = (post or _post_json)(url, body, headers)
        text = data["choices"][0]["message"]["content"]
    except LauncherError:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure becomes a plain message
        if "refused" in str(exc).lower():
            raise LauncherError(f"Nothing answers at {base_url}. Start the model server (in LM Studio: the Developer tab, "
                                "server switched on), then copy the address it shows into Model server address under "
                                "Connect. The Launcher must run on the same computer, or use that computer's network "
                                "address.") from exc
        raise LauncherError(f"The model server did not answer ({exc}). Check that it is running and the address "
                            "and model name under Connect are right.") from exc
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise LauncherError("The model did not answer with a proposal. Try again, or try a larger model.")
    try:
        return json.loads(m.group(0))
    except ValueError as exc:
        raise LauncherError("The model's answer was not valid JSON. Try again, or try a larger model.") from exc


def propose(topic: str, model_call: Callable[[str], dict], code_hint: str = "", section_id: str = "") -> dict:
    """Step 1: the proposal for a new section, cleaned up and with every field present, ready for review."""
    topic = (topic or "").strip()
    if len(topic) < 3:
        raise LauncherError("Type the topic, for example: long COVID, endometriosis, migraine.")
    hint = f"The owner says its standard code is {code_hint}." if code_hint else ""
    raw = model_call(PROMPT.format(topic=topic, hint=hint))
    return clean_proposal(raw, topic, code_hint, section_id)


def _code(v) -> str:
    v = str(v or "").strip().upper().replace("_", ":")
    return v if CODE.match(v) else ""


def clean_proposal(raw: dict, topic: str, code_hint: str = "", section_id: str = "") -> dict:
    raw = raw if isinstance(raw, dict) else {}
    central = raw.get("central") if isinstance(raw.get("central"), dict) else {}
    sid = slug(section_id or topic)
    if not SECTION_ID.match(sid):
        raise LauncherError("The section address must be 2-40 lower-case letters, digits or dashes.")
    kinds = {"condition", "anatomy", "related_condition"}
    related = []
    for r in (raw.get("related") or [])[:6]:
        if isinstance(r, dict) and str(r.get("name") or "").strip():
            related.append({"name": str(r["name"]).strip()[:80],
                            "kind": r.get("kind") if r.get("kind") in kinds else "related_condition",
                            "code": _code(r.get("code")),
                            "relation": r.get("relation") if r.get("relation") in
                            ("related_to", "has_phenotype", "located_in", "subtype_of") else "related_to"})
    urgent = raw.get("urgent_care") if isinstance(raw.get("urgent_care"), dict) else {}
    terms = [str(t).strip() for t in (raw.get("paper_terms") or []) if str(t).strip()][:5] or [topic]
    return {
        "id": sid,
        "prefix": "".join(w[0] for w in sid.split("-") if w)[:4] or sid[:3],
        "title": str(raw.get("title") or f"{topic.title()} Atlas").strip()[:60],
        "tagline": str(raw.get("tagline") or f"An open, cited map of what is known about {topic}.").strip()[:200],
        "subject": str(raw.get("subject") or topic).strip().lower()[:80],
        "central": {"name": str(central.get("name") or topic).strip()[:80],
                    "kind": central.get("kind") if central.get("kind") in kinds else "condition",
                    "code": _code(code_hint) or _code(central.get("code"))},
        "related": related,
        "trials_query": str(raw.get("trials_query") or topic).strip()[:80],
        "paper_terms": terms,
        "urgent_care": {"text": str(urgent.get("text") or "").strip()[:600],
                        "source_url": str(urgent.get("source_url") or "").strip()[:300]},
    }


# ---- step 1 continued: checks ---------------------------------------------------------------------------------

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def lookup(code: str, get_json: Callable[[str], dict]) -> dict | None:
    """The term behind a code in the Ontology Lookup Service: label, synonyms, definition and its page. None when
    the code is not found."""
    prefix = code.split(":", 1)[0]
    onto = ONTOLOGY_OF.get(prefix)
    if not onto:
        return None
    url = f"{OLS}/ontologies/{onto}/terms?obo_id={urllib.parse.quote(code)}"
    try:
        data = get_json(url)
    except Exception:  # noqa: BLE001 - the caller reports "could not check"
        raise
    terms = ((data or {}).get("_embedded") or {}).get("terms") or []
    if not terms:
        return None
    t = terms[0]
    desc = t.get("description") or []
    return {"code": code, "label": t.get("label") or "", "synonyms": t.get("synonyms") or [],
            "definition": (desc[0] if isinstance(desc, list) and desc else str(desc or "")),
            "url": f"https://purl.obolibrary.org/obo/{code.replace(':', '_')}"}


def check(proposal: dict, get_json: Callable[[str], dict]) -> dict:
    """Grade every code: exact (the term's name or a synonym is the record's name), close (the code exists but names
    something else), not found, or not checked. Also checks the urgent-care source. Returns the proposal with a
    `checks` list and `ready` (True when nothing blocks the first build)."""
    p = copy.deepcopy(proposal)
    checks = []
    for item in [p["central"], *p["related"]]:
        code = item.get("code") or ""
        central = item is p["central"]
        if not code:
            checks.append({"item": item["name"], "status": "no code", "blocks": central,
                           "note": "Add the standard code (MONDO, HP or UBERON); look it up at www.ebi.ac.uk/ols4."
                                   + ("" if central else " Without one this record is left out.")})
            continue
        try:
            term = lookup(code, get_json)
        except Exception as exc:  # noqa: BLE001
            checks.append({"item": item["name"], "status": "not checked", "blocks": True,
                           "note": f"The lookup service did not answer ({exc}); try again."})
            continue
        if term is None:
            checks.append({"item": item["name"], "status": "not found", "blocks": central,
                           "note": f"{code} does not exist; correct it" + (" before the first build." if central
                                   else ", or the record is left out.")})
            item["code"] = ""
            continue
        item["term"] = term
        names = {_norm(term["label"]), *(_norm(s) for s in term["synonyms"])}
        exact = _norm(item["name"]) in names
        item["match"] = "exact" if exact else "close"
        checks.append({"item": item["name"], "status": "exact" if exact else "close", "blocks": False,
                       "note": f"{code} is \"{term['label']}\"" + ("" if exact else
                               "; kept as a close match only, not as the record's own code")})
    uc = p["urgent_care"]
    host = (urllib.parse.urlparse(uc.get("source_url") or "").hostname or "").lower()
    if p["central"]["kind"] in ("condition", "related_condition") or uc.get("text"):
        if not uc.get("text"):
            checks.append({"item": "Urgent-care wording", "status": "missing", "blocks": True,
                           "note": "Add when to seek urgent care, from a public-health page, or say it does not apply."})
        elif not any(host == d or host.endswith("." + d) for d in HEALTH_SOURCES):
            checks.append({"item": "Urgent-care wording", "status": "source not accepted", "blocks": True,
                           "note": "Give a public-health page as the source (for example nhs.uk or medlineplus.gov)."})
        else:
            checks.append({"item": "Urgent-care wording", "status": "to confirm", "blocks": False,
                           "note": f"Open {uc['source_url']} and confirm the wording matches it before switching on."})
    p["checks"] = checks
    p["ready"] = not any(c["blocks"] for c in checks)
    return p


# ---- step 5: the files -----------------------------------------------------------------------------------------

def _record(p: dict, item: dict, today: str) -> dict:
    rid = f"{p['prefix']}:{slug(item['name'])}"
    term = item.get("term") or {}
    defn = (term.get("definition") or "").strip()
    rec = {"id": rid, "kind": item["kind"], "name": item["name"][:1].upper() + item["name"][1:],
           "tldr": (defn[:240].rsplit(" ", 1)[0] + "...") if len(defn) > 240 else (defn or f"{item['name']}."),
           "asOf": today, "xrefs": [], "sources": []}
    if item.get("code") and term:
        if item.get("match") == "exact":
            rec["xrefs"] = [item["code"]]
        else:
            rec["closeMatches"] = [{"id": item["code"], "label": term.get("label", "")}]
        rec["sources"].append({"url": term["url"], "label": f"{item['code'].split(':')[0]} ontology term {item['code']}, "
                                                           f"{term.get('label', '')}"})
    return rec


def starter_records(p: dict, today: str) -> list[dict]:
    """The central record plus the related ones, each sourced to its ontology term; related records link to the
    central one. Records without a verified code get no source and are left out (they would be held)."""
    central = _record(p, p["central"], today)
    out = [central] if central["sources"] else []
    for r in p["related"]:
        rec = _record(p, r, today)
        if not rec["sources"] or rec["id"] == central["id"]:
            continue
        if central["sources"]:
            rec["relations"] = [{"predicate": r["relation"], "object": central["id"], "knowledgeLevel": "not_provided",
                                 "agentType": "manual_agent", "publications": [], "quote": ""}]
        out.append(rec)
    return out


def section_settings(p: dict, base: dict, hub_base_url: str = "", repo_url: str = "", standalone: bool = False) -> dict:
    """The section's settings file: the main section's settings with only the topic-specific parts replaced."""
    cfg = copy.deepcopy(base)
    sid, prefix = p["id"], p["prefix"]
    cfg["project"] = {**cfg.get("project", {}), "name": p["title"], "prefix": prefix,
                      "primary_knowledge_source": f"infores:{sid}-kg"}
    cfg.pop("fields", None)
    cfg["fields_file"] = "fields.yaml"
    cfg["extraction"] = {"test_cap": 10, "test_trials": []}
    feeds = cfg.setdefault("feeds", {})
    central_id = f"{prefix}:{slug(p['central']['name'])}"
    if "trials" in feeds:
        feeds["trials"] = {**feeds["trials"], "condition": p["trials_query"], "condition_record": central_id}
    if "papers" in feeds:
        feeds["papers"] = {**feeds["papers"], "query": "(" + " OR ".join(f'TITLE:"{t}"' for t in p["paper_terms"]) + ")"}
    feeds.pop("devices", None)                 # device feeds are topic-specific; add one later in the settings
    codes = cfg.setdefault("codes", {})
    req = dict(codes.get("required") or {})
    for kind in {p["central"]["kind"], *(r["kind"] for r in p["related"])}:
        req.setdefault(kind, KINDS_FOR_CODES.get(kind, []))
    codes["required"] = {k: v for k, v in req.items() if v}
    codes["other_records"] = []
    site = cfg.setdefault("site", {})
    if standalone:
        site["base_url"] = hub_base_url.rstrip("/")                  # the whole site
        for k in ("contact_email", "analytics_token"):
            site[k] = ""                                             # the new owner's own, set later
        site["clinical_review"] = False
    elif hub_base_url:
        site["base_url"] = f"{hub_base_url.rstrip('/')}/{sid}"     # the section's address inside the hub
    if repo_url:
        site["repo_url"] = repo_url
    site.update({"title": p["title"], "tagline": p["tagline"], "subject": p["subject"], "test_site": True,
                 "urgent_care": p["urgent_care"]["text"], "urgent_care_source": p["urgent_care"]["source_url"]})
    return cfg


def hub_text(current: str, sid: str, config: str, records: str) -> str:
    """hub.yaml with the section listed and switched on (comments and other sections kept as they are)."""
    data = yaml.safe_load(current) or {}
    ids = [s.get("id") for s in data.get("sections") or []]
    if sid in ids:
        pattern = re.compile(rf"(-\s*id:\s*{re.escape(sid)}\s*\n(?:\s+(?!-).*\n)*?\s+enabled:\s*)false\b[^\n]*")
        new, n = pattern.subn(r"\1true", current)
        if n == 0 and not re.search(rf"-\s*id:\s*{re.escape(sid)}\s*\n(?:\s+(?!-).*\n)*?\s+enabled:\s*true", current):
            raise LauncherError(f"Could not switch on section {sid} in hub.yaml; set enabled: true there by hand.")
        return new
    entry = f"  - id: {sid}\n    config: {config}\n    records: {records}\n    enabled: true\n"
    return current.rstrip("\n") + "\n" + entry


def local_reader(root: Path) -> Callable[[str], str | None]:
    """Read repository files from a local copy (tests, or a launcher running inside a clone)."""
    def read(path: str) -> str | None:
        f = Path(root) / path
        return f.read_text(encoding="utf-8") if f.is_file() else None
    return read


def section_files(p: dict, read: Callable[[str], str | None] | Path, today: str | None = None) -> dict[str, str]:
    """Every file the first build writes, as {path: text}. Needs a checked proposal (`ready`). `read` returns a
    repository file's text (GitHub.file on the main branch, or local_reader for a local copy)."""
    if not p.get("ready"):
        raise LauncherError("Some checks still block the first build; fix them in step 1 first.")
    if isinstance(read, Path):
        read = local_reader(read)
    today = today or dt.date.today().isoformat()
    sid = p["id"]
    folder = f"topics/{sid}"
    hub_raw = read("hub.yaml")
    if not hub_raw:
        raise LauncherError("The repository has no hub.yaml; this launcher adds sections to a hub.")
    hub = yaml.safe_load(hub_raw)
    main = next(s for s in hub["sections"] if s["id"] == hub.get("legacy_root")) if hub.get("legacy_root") else hub["sections"][0]
    base = yaml.safe_load(read(main["config"]) or "")
    if not isinstance(base, dict):
        raise LauncherError(f"Could not read the main section's settings ({main['config']}).")
    fields_path = str(Path(main["config"]).parent / str(base.get("fields_file") or "")) if base.get("fields_file") else ""
    fields_text = read(fields_path.removeprefix("./")) if fields_path else None
    files = {
        f"{folder}/kit.yaml": f"# Settings for the {p['title']} section, made by the launcher on {today}.\n"
                              "# Copied from the main section's settings; only the topic-specific parts differ.\n"
                              + yaml.safe_dump(section_settings(p, base, hub.get("base_url") or ""), sort_keys=False,
                                               allow_unicode=True, width=110),
        f"{folder}/records.json": json.dumps({"_note": f"Starter records for the {p['title']} section (launcher, {today}): "
                                                       "each sourced to its standard ontology term.",
                                              "records": starter_records(p, today)}, ensure_ascii=False, indent=1) + "\n",
        "hub.yaml": hub_text(hub_raw, sid, f"{folder}/kit.yaml", f"{folder}/records.json"),
    }
    if fields_text:
        body = "\n".join(ln for ln in fields_text.splitlines() if not ln.startswith("#")).lstrip("\n")
        files[f"{folder}/fields.yaml"] = (f"# Evidence fields for the {p['title']} section: what the extraction step looks for in\n"
                                          "# each trial or paper. status: draft = tested only, active = shown and proposed, off = not\n"
                                          "# used. Edit them in the editor at /admin/ (Evidence fields).\n" + body + "\n")
    return files


# ---- a new standalone site (steps 2 GitHub, 3 Hosting, 5 First build) -----------------------------------------------

# What the key for a new site may do: create the repository, write its files and automation, open pull requests and
# start the first nightly run. Chosen under "All repositories" because the repository does not exist yet.
SITE_KEY_PERMISSIONS = {"administration": "write", "contents": "write", "workflows": "write",
                        "pull_requests": "write", "actions": "write", "variables": "write", "secrets": "read"}
# The editor's own key: it only reads and writes the site's files (the editor saves to the edits branch). Chosen under
# "Only select repositories" with just the site's repository, so a lost key cannot touch anything else.
EDITOR_KEY_PERMISSIONS = {"contents": "write", "pull_requests": "write"}   # pull requests: Approve drafts (/admin/review/)
# Where drafting runs. "hosted": a model service reached with a key (for example OpenRouter), drafting runs every
# night on GitHub's servers. "local": a model server on this computer (for example LM Studio or Ollama).
MODEL_PLACES = {
    "hosted": {"label": "A hosted model service", "url": "https://openrouter.ai/api/v1",
               "key_page": "https://openrouter.ai/settings/keys"},
    "local": {"label": "A model on this computer", "url": "http://localhost:1234/v1", "key_page": ""},
}
DRAFTER_SECRET = "DRAFTER_API_KEY"
BUILD_COMMAND = "pip install pyyaml==6.0.2 && python3 site/build_site.py --out public"


def site_key_url(owner: str = "", days: int = 7) -> str:
    """GitHub's page for a new fine-grained key, with the permissions a new site needs filled in."""
    params = {"name": "Atlas launcher", "description": "Creates and sets up a new Atlas site; delete when done",
              "expires_in": str(days), **SITE_KEY_PERMISSIONS, **({"target_name": owner} if owner else {})}
    return "https://github.com/settings/personal-access-tokens/new?" + urllib.parse.urlencode(params)


def site_files(p: dict, engine_files: dict, read: Callable[[str], str | None], repo: str, site_url: str,
               today: str | None = None) -> dict[str, bytes]:
    """Every file of a new standalone site: the engine plus the topic (settings, fields, starter records)."""
    from . import template
    if not p.get("ready"):
        raise LauncherError("Some checks still block the first build; fix them in step 1 first.")
    today = today or dt.date.today().isoformat()
    sec = section_files(p, read, today)
    hub = yaml.safe_load(read("hub.yaml") or "") or {}
    main = next((s for s in hub.get("sections") or [] if s["id"] == hub.get("legacy_root")), None) or (hub.get("sections") or [{}])[0]
    base = yaml.safe_load(read(main.get("config", "")) or "") or {}
    sec[f"topics/{p['id']}/kit.yaml"] = (f"# Settings for {p['title']}, made by the launcher on {today}.\n"
                                         + yaml.safe_dump(section_settings(p, base, site_url, f"https://github.com/{repo}", True),
                                                          sort_keys=False, allow_unicode=True, width=110))
    return template.new_site_files(p, engine_files, sec, repo, site_url)


def editor_key_url(owner: str = "", repo: str = "", days: int = 90) -> str:
    """GitHub's page for the editor's key, filled in: name, 90 days, Contents and Pull requests read and write. The person chooses
    'Only select repositories' and picks the site's repository (GitHub's page cannot preselect it)."""
    name = "Atlas editor" + (f" ({repo.split('/')[-1]})" if repo else "")
    params = {"name": name, "description": "Signs in to the site's editor at /admin/; only this site's repository",
              "expires_in": str(days), **EDITOR_KEY_PERMISSIONS, **({"target_name": owner} if owner else {})}
    return "https://github.com/settings/personal-access-tokens/new?" + urllib.parse.urlencode(params)


def ensure_branch(gh: "GitHub", name: str, source: str = "main") -> bool:
    """Create a branch from main if it is missing (the editor saves to 'edits'). True when it was created."""
    if gh.request("GET", f"/repos/{gh.repo}/git/ref/heads/{name}"):
        return False
    ref = gh.request("GET", f"/repos/{gh.repo}/git/ref/heads/{source}")
    if not ref:
        raise LauncherError(f"The repository has no {source} branch yet. Wait a few seconds and try again.")
    gh.request("POST", f"/repos/{gh.repo}/git/refs", {"ref": f"refs/heads/{name}", "sha": ref["object"]["sha"]})
    return True


def check_editor_key(repo: str, key: str, request: Callable | None = None) -> dict:
    """Check the editor's key opens the site's repository and its edits branch. The key is not kept: the person pastes
    it again at the editor's sign-in page."""
    key = (key or "").strip()
    if len(key) < 20 or any(c.isspace() for c in key):
        raise LauncherError("That does not look like a GitHub key. Copy the whole key and paste it again.")
    gh = GitHub(repo, key, request)
    if not gh.get(""):
        raise LauncherError(f"This key cannot open {repo}. On GitHub's key page choose 'Only select repositories', "
                            f"pick {repo.split('/')[-1]}, keep Contents on Read and write, and create the key again.")
    return {"repo": repo, "edits": bool(gh.get("/git/ref/heads/edits"))}


def set_variable(gh: "GitHub", name: str, value: str) -> None:
    """Create or update a repository variable (settings the nightly jobs read; never secrets)."""
    if gh.request("GET", f"/repos/{gh.repo}/actions/variables/{name}"):
        gh.request("PATCH", f"/repos/{gh.repo}/actions/variables/{name}", {"name": name, "value": value})
    else:
        gh.request("POST", f"/repos/{gh.repo}/actions/variables", {"name": name, "value": value})


def check_model_settings(where: str, base_url: str, model: str) -> tuple[str, str]:
    if where not in MODEL_PLACES:
        raise LauncherError("Choose where the model runs: a hosted service or this computer.")
    base_url, model = (base_url or "").strip().rstrip("/"), (model or "").strip()
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LauncherError("Enter the model service address, for example https://openrouter.ai/api/v1.")
    if where == "hosted" and parsed.scheme != "https":
        raise LauncherError("A hosted model service must be reached over https (the key travels with each request).")
    if not model or any(c.isspace() for c in model):
        raise LauncherError("Enter the model's name exactly as the service lists it, for example provider/model-name.")
    return base_url, model


def model_setup(gh: "GitHub", where: str, base_url: str, model: str, checker: str = "") -> dict:
    """Record the drafting model on the site's repository. Hosted: the nightly drafting runs on GitHub's servers with
    this address and model (the key is a repository secret the person saves on GitHub's page). Local: drafting on
    GitHub's servers stays off; drafting runs on the computer that has the model."""
    base_url, model = check_model_settings(where, base_url, model)
    checker = check_checker(model, checker)
    if where == "hosted":
        set_variable(gh, "DRAFTER_BASE_URL", base_url)
        set_variable(gh, "DRAFTER_MODEL", model)
        if checker:  # the nightly summary check on GitHub's servers: a second model on the same service, same key
            set_variable(gh, "CHECKER_BASE_URL", base_url)
            set_variable(gh, "CHECKER_MODEL", checker)
    # A model on this computer: the nightly job here drafts and, with a checking model, also runs the summary check.
    set_variable(gh, "DRAFTING_ON_GITHUB", "true" if where == "hosted" else "false")
    return {"where": where, "url": base_url, "model": model, "checker": checker}


def check_checker(drafter: str, checker: str) -> str:
    """The checking model must come from another model family than the drafting model, so no model marks its own
    work (kgkit/summary_check.py skips records otherwise). Refused here so the owner never gets a silent no-op."""
    checker = (checker or "").strip()
    if not checker:
        return ""
    if any(c.isspace() for c in checker):
        raise LauncherError("Enter the checking model's name exactly as the service lists it.")
    from kgkit.summary_check import family
    fc, fd = family(checker), family(drafter)
    if fc is None:
        raise LauncherError(f"The checking model's family is not recognised from its name ({checker}), so its "
                            "independence cannot be shown. Choose a model whose name says its family, for example "
                            "a Gemma, Llama, Mistral or Qwen model.")
    if fc == fd:
        raise LauncherError(f"The checking model must come from another family than the drafting model (both are "
                            f"{fc}). For example: one family drafts, another checks.")
    return checker


JOB_TIME = (3, 37)   # local time on the owner's computer


def job_label(repo: str) -> str:
    return "org.atlas-launcher.drafting." + re.sub(r"[^a-z0-9-]+", "-", repo.lower().replace("/", "."))


def local_job_plist(app_start: str, repo: str, url: str, model: str, log_path: str, cap: int = 20,
                    checker: str = "", extra: list[str] | None = None) -> bytes:
    """A macOS schedule (launch agent) that runs the drafting job once a day through the app's own starter, so it
    keeps working when the app is updated. It is tried at 03:37, when the owner logs in, and every hour after that;
    the job itself skips when it already ran in the last 20 hours. So a computer that is off at night drafts as soon
    as it is on."""
    import plistlib
    return plistlib.dumps({
        "Label": job_label(repo),
        "ProgramArguments": [app_start, "--job", "drafting", "--repo", repo, "--url", url, "--model", model,
                             "--cap", str(cap)] + (["--checker", checker] if checker else []) + (extra or []),
        "StartCalendarInterval": {"Hour": JOB_TIME[0], "Minute": JOB_TIME[1]},
        "RunAtLoad": True, "StartInterval": 3600,
        "StandardOutPath": log_path, "StandardErrorPath": log_path, "ProcessType": "Background",
    })


def save_secret(gh: "GitHub", name: str, value: str) -> bool:
    """Save a repository secret from the launcher: the value is encrypted on this computer with the repository's
    public key (libsodium sealed box, as GitHub requires) and only the encrypted form is sent. False when the
    encryption package is not available (the owner then uses GitHub's secret page)."""
    try:
        from nacl import encoding, public  # type: ignore
    except ImportError:
        return False
    import base64
    key = gh.request("GET", f"/repos/{gh.repo}/actions/secrets/public-key")
    box = public.SealedBox(public.PublicKey(key["key"].encode(), encoding.Base64Encoder()))
    sealed = base64.b64encode(box.encrypt(value.encode())).decode()
    gh.request("PUT", f"/repos/{gh.repo}/actions/secrets/{name}", {"encrypted_value": sealed, "key_id": key["key_id"]})
    return True


def secret_page(repo: str) -> str:
    return f"https://github.com/{repo}/settings/secrets/actions/new"


def secret_saved(gh: "GitHub", name: str = DRAFTER_SECRET) -> bool | None:
    """True when the repository has the secret (its value is never readable), False when not, None when the key may
    not look (then the person checks on GitHub's page)."""
    try:
        return bool(gh.request("GET", f"/repos/{gh.repo}/actions/secrets/{name}"))
    except LauncherError:
        return None


def draft_now(gh: "GitHub") -> None:
    """Start the drafting run on GitHub's servers now instead of waiting for the night."""
    gh.request("POST", f"/repos/{gh.repo}/actions/workflows/drafting.yml/dispatches",
               {"ref": "main", "inputs": {"mode": "draft"}})


def account(gh: "GitHub") -> str:
    user = gh.request("GET", "/user")
    if not user or not user.get("login"):
        raise LauncherError("GitHub did not accept the key. Create it again from the Create a key button and paste it.")
    return user["login"]


def create_repository(gh: "GitHub", owner: str, name: str, private: bool, description: str) -> str:
    """Create the new site's repository (with a first commit, so files can be added in one go). Returns owner/name.
    If GitHub refuses, the message says how to create it by hand; the next step then fills it."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name or ""):
        raise LauncherError("Choose a repository name of letters, digits, dashes or dots.")
    login = account(gh)
    if gh.request("GET", f"/repos/{owner or login}/{name}"):
        return f"{owner or login}/{name}"                      # already there (created by hand, or a second try)
    body = {"name": name, "private": private, "auto_init": True, "description": description[:300]}
    path = "/user/repos" if not owner or owner == login else f"/orgs/{owner}/repos"
    try:
        made = gh.request("POST", path, body)
    except LauncherError as exc:
        raise LauncherError(f"GitHub did not let the key create the repository ({exc}). Create it yourself: open "
                            f"github.com/new, name it {name}, tick 'Add a README file', click Create repository, then "
                            "press this button again.") from exc
    return made["full_name"]


def push_files(gh: "GitHub", files: dict[str, bytes], message: str) -> str:
    """Add every file in one commit on main (blobs, one tree, one commit). Returns the commit's id."""
    from . import template
    ref = gh.request("GET", f"/repos/{gh.repo}/git/ref/heads/main")
    if not ref:
        raise LauncherError("The new repository has no main branch yet. Wait a few seconds and press the button again.")
    parent = ref["object"]["sha"]
    base_tree = gh.request("GET", f"/repos/{gh.repo}/git/commits/{parent}")["tree"]["sha"]
    entries = []
    for path, data in sorted(files.items()):
        blob = gh.request("POST", f"/repos/{gh.repo}/git/blobs", {"content": template.b64(data), "encoding": "base64"})
        entries.append({"path": path, "mode": "100755" if path.endswith(".sh") else "100644", "type": "blob",
                        "sha": blob["sha"]})
    tree = gh.request("POST", f"/repos/{gh.repo}/git/trees", {"base_tree": base_tree, "tree": entries})
    commit = gh.request("POST", f"/repos/{gh.repo}/git/commits", {"message": message, "tree": tree["sha"], "parents": [parent]})
    gh.request("PATCH", f"/repos/{gh.repo}/git/refs/heads/main", {"sha": commit["sha"]})
    return commit["sha"]


def allow_automation(gh: "GitHub", owner_login: str = "") -> None:
    """Let the site's own workflows write and open pull requests (the nightly review needs both), and record who
    reviews (the site owner) and who opens the nightly pull requests (GitHub's built-in automation account), so
    the review steps trust exactly these two accounts on this site."""
    gh.request("PUT", f"/repos/{gh.repo}/actions/permissions/workflow",
               {"default_workflow_permissions": "write", "can_approve_pull_request_reviews": True})
    for name, value in (("REVIEW_OWNER", owner_login), ("REVIEW_BOT", "github-actions[bot]")):
        if not value:
            continue
        set_variable(gh, name, value)


def hosting_steps(repo: str, project: str) -> dict:
    """What to click and paste in Cloudflare Pages (free plan), with the values to copy."""
    return {"open": "https://dash.cloudflare.com/?to=/:account/workers-and-pages/create/pages",
            "steps": ["Sign in to Cloudflare (or create a free account).",
                      "Workers & Pages > Create application > the Pages tab > Import an existing Git repository.",
                      f"Connect GitHub when asked, choose {repo}, then Begin setup.",
                      "Paste the values below, then Save and Deploy. The first build takes about a minute."],
            "values": {"Project name": project, "Production branch": "main", "Framework preset": "None",
                       "Build command": BUILD_COMMAND, "Build output directory": "public"},
            "address": f"https://{project}.pages.dev"}


def site_live(url: str, get: Callable[[str], int] | None = None) -> bool:
    """True when the site's address answers (the first deploy finished)."""
    def head(u: str) -> int:
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "atlas-launcher"}), timeout=20) as r:
                return r.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except Exception:  # noqa: BLE001
            return 0
    return (get or head)(url.rstrip("/") + "/") == 200


def start_first_run(gh: "GitHub") -> None:
    """Start the nightly job now (checks, feeds, first review pull request) instead of waiting for the night."""
    gh.request("POST", f"/repos/{gh.repo}/actions/workflows/nightly.yml/dispatches", {"ref": "main"})


def last_run(gh: "GitHub") -> dict | None:
    runs = (gh.get("/actions/workflows/nightly.yml/runs?per_page=1") or {}).get("workflow_runs") or []
    if not runs:
        return None
    r = runs[0]
    return {"when": r.get("created_at"), "status": r.get("status"), "result": r.get("conclusion"), "url": r.get("html_url")}


# ---- GitHub (web API only) -------------------------------------------------------------------------------------

class GitHub:
    """The few GitHub calls the launcher makes, with a token the owner pasted under Connect. Tests pass `request`."""

    def __init__(self, repo: str, token: str, request: Callable | None = None):
        if repo != "" and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
            raise LauncherError("Enter the repository as owner/name, for example my-org/my-atlas.")
        if not token:
            raise LauncherError("No GitHub key: create one under Connect (repository contents and pull requests: "
                                "read and write) and paste it there.")
        self.repo, self.token, self.request = repo, token, request or self._request

    def _request(self, method: str, path: str, body: dict | None = None):
        req = urllib.request.Request("https://api.github.com" + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "atlas-launcher"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and method == "GET":
                return None
            if exc.code in (401, 403):
                raise LauncherError("GitHub refused the key: it may have expired or lack 'Contents' and 'Pull requests' "
                                    "(read and write) on this repository. Create a new one under Connect.") from exc
            raise LauncherError(f"GitHub answered {exc.code} for {path}.") from exc

    def get(self, path: str):
        return self.request("GET", f"/repos/{self.repo}{path}")

    def file(self, path: str, ref: str = "main") -> str | None:
        data = self.get(f"/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref)}")
        return base64.b64decode(data["content"]).decode("utf-8") if data and "content" in data else None


def open_pull_request(gh: GitHub, p: dict, files: dict[str, str], today: str | None = None) -> str:
    """Step 5: one branch, one commit per file, one pull request. Returns the pull request's address. Switching the
    section on happens only when the owner ticks Ship it on that pull request."""
    today = today or dt.date.today().isoformat()
    main = gh.get("/git/ref/heads/main")
    if not main:
        raise LauncherError("Could not read the main branch; check the repository name under Connect.")
    branch = f"launcher/{p['id']}-{today}"
    if gh.get(f"/git/ref/heads/{branch}") is None:
        gh.request("POST", f"/repos/{gh.repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": main["object"]["sha"]})
    for path, text in files.items():
        old = gh.get(f"/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(branch)}")
        body = {"message": f"Launcher: {p['title']} section, {path}", "branch": branch,
                "content": base64.b64encode(text.encode("utf-8")).decode()}
        if old and old.get("sha"):
            body["sha"] = old["sha"]
        gh.request("PUT", f"/repos/{gh.repo}/contents/{urllib.parse.quote(path)}", body)
    checks = "\n".join(f"- {c['item']}: {c['status']}. {c['note']}" for c in p.get("checks") or [])
    text = (f"Adds the **{p['title']}** section to the hub and switches it on: {p['tagline']}\n\n"
            f"Made by the launcher. Starter records: {len(json.loads(files[f'topics/{p['id']}/records.json'])['records'])}, "
            "each sourced to its standard ontology term. The nightly checks, drafts and backfill run for this section "
            "from the next night.\n\nChecks:\n" + checks +
            "\n\n- [ ] **Ship it**: tick when you are done here. The pull request is then brought up to date, tested and "
            "merged for you.\n")
    existing = gh.get(f"/pulls?head={gh.repo.split('/')[0]}:{branch}&state=open") or []
    if existing:
        return existing[0]["html_url"]
    pr = gh.request("POST", f"/repos/{gh.repo}/pulls", {"title": f"Launcher: add the {p['title']} section",
                                                         "head": branch, "base": "main", "body": text})
    return pr["html_url"]


# ---- control page -------------------------------------------------------------------------------------------------

def status(gh: GitHub) -> dict:
    """The control page: every hub section with its records, open review pull requests and the last nightly run.
    Each part is read on its own, so one failing lookup never blanks the page."""
    out = {"sections": [], "nightly": None, "errors": []}
    try:
        hub = yaml.safe_load(gh.file("hub.yaml") or "") or {}
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"hub.yaml: {exc}")
        hub = {}
    try:
        prs = gh.get("/pulls?state=open&per_page=100") or []
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"pull requests: {exc}")
        prs = []
    main_id = hub.get("legacy_root")
    for s in hub.get("sections") or []:
        row = {"id": s.get("id"), "enabled": bool(s.get("enabled", True)), "records": None, "reviews": []}
        try:
            data = json.loads(gh.file(s["records"]) or "{}")
            row["records"] = len(data.get("records", data) if isinstance(data, dict) else data)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"{s.get('id')} records: {exc}")
        tag = None if s.get("id") == main_id else f"[{s.get('id')}]"
        for pr in prs:
            title = pr.get("title") or ""
            if title.startswith("Nightly proposals") and ((tag and f" {tag} " in title) or (not tag and " [" not in title)):
                row["reviews"].append({"number": pr["number"], "title": title, "url": pr.get("html_url")})
        out["sections"].append(row)
    try:
        runs = (gh.get("/actions/workflows/nightly.yml/runs?per_page=1") or {}).get("workflow_runs") or []
        if runs:
            out["nightly"] = {"when": runs[0].get("created_at"), "result": runs[0].get("conclusion") or runs[0].get("status"),
                              "url": runs[0].get("html_url")}
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"nightly run: {exc}")
    return out


def _post_json(url: str, body: dict, headers: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode("utf-8"))
