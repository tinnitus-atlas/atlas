# Atlas launcher

Two things, from one local app:

- **Create a new site**: a complete Atlas site of its own (repository, nightly checks, editor, website) in seven
  steps. The person creates the accounts (GitHub, Cloudflare, a model service if wanted) and pastes the keys; the
  launcher does the rest:
  1. Topic (as below). 2. GitHub: checks the key, creates the repository and fills it with the engine and the topic
  in one commit, makes the editor's `edits` branch, and lets its automation open review pull requests. 3. Hosting:
  the exact values to paste into Cloudflare Pages (free plan), then checks that the site answers. 4. Editor: a
  pre-filled GitHub page for the editor's own key (Contents read and write, this repository only), a check that the
  key opens the repository (the key is not kept), and the link to sign in at /admin/. 5. Model: where summaries are
  drafted. A hosted service (any OpenAI-compatible one, for example OpenRouter): tested from the launcher, address
  and model saved as repository variables, the key saved by the person as the repository secret `DRAFTER_API_KEY`
  on GitHub's page (the launcher checks it is there), drafting every night on GitHub's servers, and "Draft now";
  a recommended second "checking model" from another model family on the same service for the nightly summary
  check (it reuses the same key).
  A model on this computer (for example LM Studio or Ollama): tested, its key (if any) kept in the keychain, and a
  nightly job installed on this computer (a macOS launch agent at 03:37 that runs the app in job mode,
  `launcher/jobs.py`): it downloads the site's files, drafts with the site's own drafting code and the local model,
  with a checking model (another family, same model server) also runs the nightly summary check here, uploads the
  drafts and check results to a short-lived `drafts-upload/` branch and asks the site's Drafting workflow to publish them,
  so the review pull request is opened by GitHub's automation account exactly like drafts made on GitHub's servers.
  Nothing else is installed on the computer (no git, no command-line tools). "Draft now" runs it at once. 6. Approvals (optional): the Ship it setup for one-tick publishing. 7. First build:
  starts the first nightly run and shows its progress.
- **Add a section to this hub** in two steps:

1. **Topic**: type the topic. A language model proposes the section's title, tagline, search terms, central record,
   related records and when-to-seek-urgent-care wording. Every standard code (MONDO, HP, UBERON and others) is looked
   up in the Ontology Lookup Service and graded exact, close or not found. You edit anything and check again.
2. **First build**: one pull request with the section's settings, its evidence fields, starter records (each sourced
   to its ontology term) and the hub entry that switches it on. Tick Ship it on that pull request to publish.

The **Sections** page shows every section, its records, the reviews waiting for you and the last nightly run.

## Run it

Download **Atlas-Launcher-<version>.dmg** from the repository's Releases page, double-click it, drag Atlas Launcher onto Applications and open it from there. The first time,
macOS asks whether to open an app downloaded from the internet: click Open (or, if macOS blocks it, System
Settings > Privacy & Security > Open Anyway). Nothing else to install: the app carries its own Python (Apple silicon
and Intel), and it opens the launcher in your browser. Opening it again reuses the running launcher. Build the app
from this repository with `python3 tools/launcher_app/make_app.py`, then add its own Python with
`python3 tools/launcher_app/bundle_python.py --app "dist/Atlas Launcher.app"` (downloads pinned, fingerprint-checked
builds from python-build-standalone and PyYAML at its pinned release commit). An app built without that step falls
back to Python 3.10 or newer on the Mac.

Without the app: `python3 -m launcher.server`, then open http://127.0.0.1:8765/.

Then fill in **Connect**: the model server's address and model name (any
OpenAI-compatible server, local or hosted), the repository (owner/name) and a fine-grained GitHub key for that
repository with Contents and Pull requests set to Read and write.

## How it is built

- `engine.py`: every action as a plain function; talks to GitHub through its web API only, so the same engine can
  run behind a hosted page.
- `server.py`: a standard-library web server on 127.0.0.1; every call carries a per-launch token; one task at a time.
- `store.py`: settings in the app's folder; keys in the macOS keychain, or in environment variables on a server.
- `ui/`: the screens (plain HTML and JavaScript, Console design system, light and dark).

Not in this version: payment.
