# Manager memory: `index.sqlite3`, `claims.sqlite3`, hourly claims cutoff, and L1–L5 ingestion

**Beacon tags:** `opc-memory`, `opc-memory-time`, `opc-desk-rulings`.
**Related diagrams:** [memory event dates](opc-memory-time.md) (`opc-memory-time`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [Desk flow](opc-desk.md) (`opc-desk-delivery`), [nexus-data export](opc-export.md) (`opc-export`), [trim and History](opc-trim.md) (`opc-history`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 9 LOCK `[ap:NDZTU4]` (`U9-P5`/`U9-P7`/`U9-P11`), Dan `[ap:MGS0KW]` (1 h `oc-mem-claims.timer` cutoff), and Dan `[ap:ERM79I]` (zero record-kind metadata / zero Workflowy write-log reader). Pending `10d` final source-edge check against merged `d2/part2` tip.

Manager Memory builds searchable episodic and semantic indexes (`index.sqlite3`, `vectors/`, `claims.sqlite3`) strictly from first-class sources: `Room` (`engine.sqlite3`), read-only `archive.sqlite3` (reduced History), and native engine records. Every record-kind tag/title scraper, `require_live` cutover gate, and regex mid-turn classifier is deleted whole.

## 1. Ingestion levels (L1–L5), hourly claims pass, and read-only search

```mermaid
flowchart TB
    subgraph SCHED["Scheduled Units (Unit 9 · Dan [ap:ERSQ0A] & [ap:MGS0KW])"]
        ING_U["oc-mem-ingest.{service,timer}<br/>per-level ingest & oc.sh mem prune<br/>literal systemd deadline + ExecStopPost="]
        CLM_U["oc-mem-claims.{service,timer} (hourly, act 5)<br/>starts bounded claim-writer session via U2-P5<br/>1 h cutoff (Dan [ap:MGS0KW], close_requested_at / I-9 gone + finished_at_ms);<br/>session ends with oc.sh card --... --covers M1 --close"]
    end

    subgraph INPUTS["First-Class Sources (Zero record-kind Scrapers · Zero Regex Classifiers)"]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.programs (L2 filter) · Room.open_sessions ·<br/>L1 message provenance (author_kind, original_text,<br/>reply_segments_json, engine_turn_id) ·<br/>Desk rulings (Desk.settled_since / history via Room, L5)"]
        ARCH["archive.sqlite3 (read-only · Unit 7 sole writer)<br/>memory/manager_turns.py reads reduced History<br/>(zero live-state inference)"]
        NAT["Pure engine readers (Unit 9):<br/>claude_records.queued_delivery · opencode_records · agy_records"]
    end

    subgraph STORES["Memory Stores · scripts/oc_mem.py + scripts/memory/**"]
        IDX[("index.sqlite3 + vectors/<br/>L1 Manager turns (typed provenance)<br/>L2 session & program records (Room.programs)<br/>L4/L5 Desk rulings & maintained docs<br/>(foreground L5 ingest after oc.sh desk rule)")]
        CLM[("claims.sqlite3<br/>extracted claims · claim run rows<br/>(no pre-launch digest attribution;<br/>prunable on timed_out cutoff)")]
    end

    subgraph QUERY["Read-Only Search & Retrieval"]
        SRCH["oc.sh mem search | context | status<br/>reads index.sqlite3 + vectors/ + claims.sqlite3<br/>(zero require_live / CutoverNotLive · zero caller_details)"]
    end

    ING_U --> IDX
    ROOM --> ING_U
    ARCH --> ING_U
    NAT --> ING_U
    CLM_U --> CLM
    IDX --> CLM_U
    IDX --> SRCH
    CLM --> SRCH
```

## 2. Deleted memory mechanisms (`[ap:ERM79I]`, Unit 9 LOCK)

- **Deleted record-kind & title scrapers (`[ap:ERM79I]`):** `memory/labels.py` `_stored_kind` and `kind_of_title`, `memory/l2_sessions.py` `is_program_subtree`, and every Workflowy tag/title record-kind fallback.
- **Deleted cutover gates & legacy readers:** `require_live` / `CutoverNotLive` (all 5 call sites across `oc_mem.py`, `l45_files.py`, `retention.py`, `search.py`), `caller_details`, `claims_store.import_from_git` / `_stage_legacy_run`, `l1_history.live_turns` folder scans, regex mid-turn classifiers, `st_mtime` prune fallbacks, and `suppress(Exception)` swallows.
