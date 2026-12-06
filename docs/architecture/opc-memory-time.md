# Memory event dates and current reads

Beacon tags: `opc-memory-time` (this focused slice), `opc-memory` (parent topic).

## Current read architecture

The memory is a mutable index of the latest ingested source text, not a store
of past versions. Search's only date selector, `--event-since`, admits candidate
hits by their stored `event_ts` lower bound. There is no upper event-date bound
or historical as-of mode.

```mermaid
flowchart TD
    sources["History, Workflowy pages, nexus-data, App notes"]
    ingest["Existing source readers assign event_ts and current text"]
    index["Existing replacement index: one ingested version per document"]
    cli["mem search: event_since only; no upper bound or as-of mode"]
    dates["Existing date_bound: lower date, offset or relative duration"]
    retrieval["Current FTS and meaning: at most 200 candidates per list"]
    filter["passes: inclusive event_since; undated notes stay included; other filters unchanged"]
    fusion["RRF on up to 50 passing candidates per list"]
    expansion["Named context and canonical substitution reuse passes"]
    scoring["Copy collapse and boost; recency and validity from search clock"]
    live["Current recent Manager transcripts"]
    livefilter["Keyword-match transient hits; apply passes"]
    merge["Merge live hits after indexed scoring; select level blocks"]
    enrich["Current context, climbs, carry links and freshness; no temporal snapshot"]
    output["Labelled current-source answers, ages and index footer"]
    direct["show and walk remain separate current reads"]
    sources --> ingest --> index --> retrieval --> filter --> fusion
    cli --> dates --> filter
    fusion --> expansion --> scoring --> merge --> enrich --> output
    live --> livefilter --> merge
    dates --> livefilter
    index --> enrich
    index --> direct
```

`search.search` owns retrieval and filtering. `date_bound` and `passes` are its
helpers. `attach_context` and `climb` enrich selected hits from the current
index. `oc_mem.build_parser`, `cmd_show` and `walk_data` own the CLI's separate
read surfaces. `l1_history.live_turns` shares `make_doc` with archived turns.

## What the stored date means

| Source | `event_ts` assigned at ingest | Not a historical availability date |
|---|---|---|
| L1 History turn | Turn `ts`, with session creation as the existing fallback | Later backfill and context/classification changes are not rolled back |
| L1 App words / L3 App summary | Note's `noted` date | Legacy undated notes carry `date_unknown`; edited notes retain current text |
| L2 Manager page / L6 Dock page | Root page creation | Descendant modification maximum is stored separately as `modified_ts` |
| L3 program record | Exported creation date, including program creation for a book record; modification time when creation is absent | The current Git blob supplies the text |
| L3 HTML report | File's latest commit time | No version selection |
| L3 Manager stream page | Page/subtree modification time | No per-line date |
| L3 assistant turn / Reply context | Native message / replying turn timestamp | Current ingested message or generated context |
| L4 claim | `said_at` | Not the claim's `written.at` composition time |
| L5 ruling | `written.at` | Current ruling state and evidence edges can change later |

`store.upsert_doc` replaces a changed document; `ingested_ts` is the last
replacement, not a first-seen ledger. No index version history is retained.

## Selection and current context

- `--event-since` is inclusive. A date-only value starts at Eastern midnight.
  There is no upper selector or compatibility alias. Relative values
  (`14d`, `6h`, `2w`) are measured from the search clock.
- Naive timestamps are interpreted as America/New_York. A UTC instant must carry
  `Z` or an explicit offset.
- Parsing is lazy: a malformed lower bound fails when a candidate reaches
  `passes`, but an empty candidate set can finish without parsing it.
- Candidate limits precede the lower filter. Many older matches can crowd newer
  matches out before filtering; the result is not exhaustive.
- Named source expansion and canonical-copy substitution use `passes`, as do
  transient live hits. Live hits enter after indexed copy and recency scoring,
  not through the ordinary RRF lists. Evidence climbs, incoming carry links, freshness
  signposts and copy counts do not share the event lower bound.
- `show` and `walk` accept no date bounds. `show` may also resolve a named source
  through current History. Search's footer is the current index watermark;
  recency, stale claims and displayed ages use the real search clock.

A historical replay needs a separately selected, frozen memory source and an
explicit account of its actual capture time, missing versions and every live
source it can read. A frozen index alone does not make History resolution or
live transcripts historical. Neither the event selector nor `--history`
supplies a historical-availability contract.
