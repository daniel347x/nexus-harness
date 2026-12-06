# Memory time bounds

Beacon tags: `opc-memory-time` (this focused slice), `opc-memory` (parent topic).

## Current read architecture

The memory is a mutable index of the latest ingested source text, not a store
of past versions. Search's `--since` and `--until` select documents by their
stored `event_ts`. They do not reconstruct the memory available at that time.

```mermaid
flowchart TD
    sources["History, Workflowy pages, nexus-data, App notes"]
    ingest["Source readers assign event_ts and current text"]
    index["upsert_doc replaces the indexed document, chunks and owned edges"]
    cli["mem search: Query.since / Query.until"]
    dates["date_bound: Eastern dates and naive timestamps; explicit offsets honored"]
    retrieval["Current FTS and meaning lists: at most 200 candidates per list"]
    filter["passes: event_ts window; undated notes bypass it; other search filters"]
    fusion["Accumulate RRF on up to 50 passing candidates per list"]
    expansion["Named context and canonical substitution reuse passes"]
    rank["Collapse copies; current copy boost; recency and stale state"]
    live["--for decide / --live: current Manager transcripts"]
    livefilter["Keyword-match transient hits; apply passes"]
    merge["Merge transient hits after indexed scoring; select level blocks"]
    enrich["attach_context: climbs_to, carried_into, newer_than; no date window"]
    output["Labelled results; ages, claim validity and index footer use today's state"]
    show["mem show: current indexed context, edges and History source"]
    walk["mem walk: current edge traversal"]
    sources --> ingest --> index
    cli --> dates --> filter
    index --> retrieval --> filter --> fusion --> expansion --> rank --> merge
    live --> livefilter --> merge
    dates --> livefilter
    merge --> enrich --> output
    index --> enrich
    index --> show
    index --> walk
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

## Bounds and bypasses

- Lower bound is inclusive. Timestamp upper bound is exclusive. A date-only
  upper bound includes the entire named Eastern calendar day. Relative values
  (`14d`, `6h`, `2w`) are measured from the search clock.
- Naive timestamps are interpreted as America/New_York. A UTC cut must carry
  `Z` or an explicit offset.
- Parsing is lazy: a malformed search bound fails when a candidate reaches
  `passes`, but an empty candidate set can finish without parsing it.
- Candidate limits precede the date filter. Many newer matches can crowd older
  matches out before filtering; the result is not exhaustive.
- Named source expansion and canonical-copy substitution use `passes`, as do
  transient live hits. Live hits enter after indexed copy and recency scoring,
  not through the ordinary RRF lists. Evidence climbs, incoming carry links, freshness
  signposts and copy counts do not share the date window.
- `show` and `walk` accept no date bounds. `show` may also resolve a named source
  through current History. Search's footer is the current index watermark;
  recency, stale claims and displayed ages use the real search clock.

A historical replay needs a separately selected, frozen memory source and an
explicit account of its capture time and live reads. A date filter over today's
index cannot supply missing past versions.
