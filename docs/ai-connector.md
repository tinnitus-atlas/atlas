# AI connector (hosted)

Any AI app that supports MCP connectors (the Model Context Protocol, a standard way to plug a data source into an
AI app) can query the whole atlas, across every section, with one link:

    https://<your site>/mcp/<access key>

Read-only. It answers only from the site's published, approved records (the same data as `/api/v1/`), with the
record links and the attribution line, so every answer can be checked.

## What the AI can do

| Tool | What it does |
| --- | --- |
| `list_sections` | the sections (topics) and their record counts |
| `list_kinds` | record kinds and counts, optionally per section |
| `search_records` | words in names and summaries, across sections or in one |
| `filter_records` | any field: `{"facts.phase": "3"}`, `{"evidence.subgroups": "*"}` (has the field), `{"kind": "=trial"}` (exact) |
| `get_record` | one record in full: relationships, quotes, evidence, sources |
| `related_records` | links to and from a record, including into other sections |
| `find_paths` | how two records connect: the shortest chains of relationships (up to 4 steps), with evidence levels |
| `shared_links` | what 2 to 6 records have in common (records linked to all of them) |
| `neighbourhood` | everything within 1 or 2 steps of a record, to explore around it |

## Which apps

Any app that can add a remote MCP server by its address: for example Claude (custom connector), LM Studio with a
model on your own computer (remote servers in its mcp.json), Cursor, OpenCode, or MCP chat apps that use any
OpenRouter model. The app supplies the model; the connector supplies the atlas. Small local models call tools less
reliably than large ones.

Good questions combine sections: "which interventions appear in more than one section, and what evidence level do
they have in each?"

## Access keys

- Make a key: `python3 tools/connector_key.py new` prints the key once and stores only its SHA-256 hash in
  `functions/_connector_keys.js`. It works after the next site build.
- Switch a key off: `python3 tools/connector_key.py remove <hash start>` (see `list`).
- New sites made with the launcher start with no keys.
- Coming next (keyed API): self-serve keys, usage limits and payment.

## Cost

Only `/mcp` runs code (`_routes.json`, written by the build); every other address stays a free static file. On
Cloudflare's free plan, code requests count against the daily Workers allowance.
