# Memory event dates and `--event-since` search reads

**Beacon tags:** `opc-memory-time`, `opc-memory`.
**Related diagrams:** [memory stores](opc-memory.md) (`opc-memory`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [trim and History](opc-trim.md) (`opc-history`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 9 LOCK `[ap:NDZTU4]` (`memory/**`) and Dan `[ap:ERM79I]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

The memory index stores the latest ingested text of each source alongside its recorded event timestamp. `--event-since` admits candidates strictly from recorded event timestamps carried by `archive.sqlite3`, `Room`, and native engine records — never from filesystem `st_mtime`, epoch-0 fallbacks, or scraped record-kind labels.

## 1. Authoritative event-date sources and `--event-since` query path

```mermaid
flowchart LR
    subgraph SRC["Authoritative Recorded Event-Date Sources (Zero st_mtime / Epoch-0 Fallbacks)"]
        S_ARCH["archive.sqlite3 (read-only)<br/>reduced History turn timestamps<br/>(NULL / 'unknown' when source omitted a timestamp)"]
        S_ROOM["Room (I-4, engine.sqlite3)<br/>sessions.started_at · messages.created_at ·<br/>desk_rulings / desk_fates recorded timestamps"]
        S_NAT["Pure native readers (Unit 9)<br/>claude_records · opencode_records · agy_records<br/>native turn timestamps only"]
    end

    subgraph STORE["Memory Index & Claims Stores · scripts/memory/**"]
        ING["oc_mem.py ingest (per-level)<br/>stores recorded event_at verbatim;<br/>missing date stays NULL (never coerced to mtime or 1970-01)"]
        IDX[("index.sqlite3 + claims.sqlite3<br/>event_at column per document / claim")]
    end

    subgraph READ["Current Read Path (Zero require_live / CutoverNotLive)"]
        Q["oc.sh mem search --event-since <ISO-date><br/>filters strictly on recorded event_at >= cutoff<br/>(unrecorded event_at rows never fabricated into range)"]
    end

    S_ARCH --> ING
    S_ROOM --> ING
    S_NAT --> ING
    ING --> IDX --> Q
```

## 2. Invariants and retired fallbacks

- **No fabricated timestamps:** absent source timestamps stay `NULL` rather than falling back to file `st_mtime`, `now`, or epoch `0`.
- **Zero cutover or record-kind gates (`[ap:ERM79I]`):** `require_live`, `CutoverNotLive`, `labels.kind_of_title`, and `_stored_kind` are deleted whole.
- **Bounded retention (`oc.sh mem prune`):** prunes strictly on recorded timestamps (zero file-time prune fallback; `timed_out` claim runs are prunable once ended).
