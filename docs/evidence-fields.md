# Evidence fields: specification (draft for approval)

Status: approved 28 Nov 2026. Field registry and extraction step built (kgkit/extract.py, settings `fields:`);
all fields start as draft and run daily on a fixed test set of 10 records before any is made active.

## Why

Trial and paper records today say what a study is and what it links to. They do not say what it found, for whom,
at what cost in side effects, or what the authors think should be studied next. These fields add that, so readers,
the API and AI tools can filter by results ("helped people with hearing loss", "no serious side effects"), not only
by topic.

## How every field works

- Each value is taken from the study itself (abstract or open full text). Nothing is inferred or added.
- Each value carries a supporting quote and the source address, the same way facts and relationships already do.
- "Not reported" is a valid value and is shown as such. A blank never means "no effect".
- A second model from a different family checks each value against its quote before it goes to review
  (the same check as summaries, see docs/summary-check.md). Values that fail the check are not proposed.
- A person approves every proposal, as today. Nothing merges by itself.

Value shape (one entry):

```json
{ "value": "...", "quote": "exact words from the source", "source": "https://...", "checked": "2026-11-28" }
```

## Fields are a preset, not fixed

The list below is the starting preset for medical topics. Each topic's settings file holds its own field list,
so a topic can change, remove or replace every field. A topic outside medicine (for example carbon removal or AI
models) starts from its own preset or from an empty list. The engine reads whatever fields the settings file names;
no field name is written into the code.

## Medical preset (trial and paper records)

| Key | What it holds | Type |
| --- | --- | --- |
| study_design | randomised trial, cohort, case series, case report, systematic review, meta-analysis, animal or lab study, other | choice |
| sample_size | number of people (or animals) studied | number |
| population | who was studied, in plain words, with standard codes where they exist (age group, sex, hearing status, duration of the condition) | text + codes |
| intervention | what was tried; links to the intervention, drug or device record | link |
| comparison | what it was compared with (placebo, waiting list, usual care, another treatment, none) | text |
| outcomes | each measured outcome: the measure (links to a measure record), the result, the direction (better, worse, no difference, mixed), the effect size as reported, the time point | list |
| subgroups | each subgroup result the authors report: who, the result, the direction | list |
| adverse_events | each reported side effect or adverse event: what, how often (as reported), serious or not | list |
| did_not_work | outcomes or approaches the study found no benefit for | text |
| surprising_findings | results the authors themselves call unexpected | text |
| limitations | limitations the authors state | text |
| future_research | studies the authors recommend next | text |
| funding_conflicts | who funded the study and the conflicts the authors declare | text |
| certainty | the certainty or evidence grade the authors or a review report (for example GRADE); never computed by the engine | text |

Shown on record pages, included in the open files and the API, and filterable by every key.

## Adding fields later (field registry)

Fields are edited in the browser editor at /admin/, screen "Evidence fields" (file `fields.<topic>.yaml`, named by
`fields_file` in the settings). A save goes to the edits branch and goes live when the owner ticks Ship it. Ship it
refuses any editor save that would remove information from a data file (for example a record's facts or evidence).

New fields are added in the settings file, under `fields:`, which the browser editor can change:

```yaml
fields:
  - key: hearing_aid_use
    label: Hearing aid use
    instruction: "Did participants use hearing aids during the study? Answer yes, no, mixed or not reported."
    type: choice            # text, number, choice, list, link
    applies_to: [trial, paper]
    status: draft           # draft: tried on 10 records and shown for review; active: filled every night
```

A new field starts as draft, is tried on 10 records, and becomes active once its results are approved. Existing
records are filled gradually by the backfill, newest first.

## Custom questions from readers (later)

A reader can type any question ("results for people over 60 with hearing loss, sound therapy only"). Two layers:

1. Instant: the question is turned into filters over the fields above plus a text search, and shows matching
   records with their quotes. Cheap; no new extraction.
2. On request: the question becomes a temporary column, answered per matching record with a quote (the way
   reading tools such as Elicit work). Limited per key or per day; results are cached. Questions asked often are
   offered as new fields in the registry.

## Next after this

- A Mondo code on every condition record, and a check that fails the build when a condition record has no Mondo
  or HP code, or when two hub sections use different codes for the same thing.
- The extraction step for the fields above, on 10 records, then the backfill.
