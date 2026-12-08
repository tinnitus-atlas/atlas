# Hub: one site, one section per topic

The engine is shared; each topic (a "section") has its own settings file and records file. `hub.yaml` at the
repository root lists the sections.

- A section with `enabled: false` is listed but not built or run (for example a topic still being set up).
- With one enabled section, the site builds exactly as before (the single-topic site at the root).
- With two or more enabled sections, the same build command builds the hub: a front page listing the sections, and
  each section under its own address (for example `/topic-a/`, `/topic-b/`). Shared files (styles, logo,
  scripts) stay at `/assets/`. `/hub/sections.json` lists the sections as data, and `/llms.txt` points AI tools to
  each section's own guide.
- The section named in `legacy_root` used to be the whole site. Its old addresses (for example `/treatments/...`)
  redirect permanently into its section, so existing links keep working.
- Each section's settings decide its record types, codes, sources, wording and evidence fields; nothing about a
  topic is written into the engine code.

## Jobs per section

Every switched-on section gets its own nightly checks, drafts, backfill chain, summary check and extraction test.
`tools/each_section.sh <script>` runs a job once per section, main section first, with that section's settings
(`python3 -m kgkit.hub env --id <id>`).

| | Main section (`legacy_root`) | Any other section, for example `topic-b` |
| --- | --- | --- |
| Pull request titles | `Nightly proposals 2026-12-01 (5)` (unchanged) | `Nightly proposals [topic-b] 2026-12-01 (5)` |
| Branches | `proposals/2026-12-01`, `nightly/apply-...` | `proposals/topic-b/2026-12-01`, `nightly/topic-b/apply-...` |
| Reports, exports | `reports/`, `exports/` | `reports/topic-b/`, `exports/topic-b/` |
| What a review may change | `records/`, `reports/` | its records folder's data files (.json, .jsonl) and `reports/topic-b/`; never its settings file |

- A pull request belongs to the section named in its title tag; no tag means the main section. An unknown tag is
  never synced or merged.
- Each section's reviews, applied list, decision history and backfill stages are its own: one section's open review
  never holds up another's.
- The nightly digest is one message with a heading per section.
- The shared-code check compares every section with every other one listed in `hub.yaml` (on or off), unless a
  section's settings list `codes.other_records` themselves.
- Each section's records sit in a folder of their own (for example `topics/<id>/`), so reviews are checked by folder.

Still to come: the launcher's first run adds a section and switches it on.
