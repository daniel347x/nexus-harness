# Manager memory: `index.sqlite3`, `claims.sqlite3`, hourly claims cutoff, `J2` X-12 units, and L1–L5 ingestion

**Beacon tags:** `opc-memory`, `opc-memory-time`, `opc-desk-rulings`.
**Related diagrams:** [memory event dates](opc-memory-time.md) (`opc-memory-time`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [Desk flow](opc-desk.md) (`opc-desk-delivery`), [nexus-data export](opc-export.md) (`opc-export`), [trim and History](opc-trim.md) (`opc-history`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_mem.py`, `scripts/memory/**`, `scripts/memory/units.py`, `scripts/systemd/oc-mem-{ingest,claims}.{service,timer}`, `config/field_ownership.toml`; `U9-P5`/`U9-P7`/`U9-P11`, `J2` X-12 `check_timer_registry_for_enable` installer gate, Dan `[ap:MGS0KW]`, and Dan `[ap:ERM79I]` applied); updated in place for Option C-lite Step 2 (`[ap:T97NBK]` rev 2: `memory/l3_nexus.py` excludes `/artifacts/*.md` attachments while retaining HTML reports and program Markdown; `memory/gitwriter.py` adds `"repo_report"` JSON `html_text` dispatch alongside `"artifact"` without weakening `_paths()`).

Manager Memory builds searchable episodic and semantic indexes (`index.sqlite3`, `vectors/`, `claims.sqlite3`) strictly from first-class sources: `Room` (`engine.sqlite3`), read-only `archive.sqlite3` (reduced History), and native engine records. Both scheduled units (`oc-mem-ingest` and `oc-mem-claims`) install through `scripts/memory/units.py` gated by O9's X-12 `oc_tripwire.check_timer_registry_for_enable` (`J2`). Every retired type-label tag/title scraper, `require_live` cutover gate, and regex mid-turn classifier is deleted whole.

## 1. Ingestion levels (L1–L5), `J2` X-12 units, hourly claims pass, and read-only search

```mermaid
flowchart TB
    subgraph SCHED["Scheduled Units · scripts/memory/units.py (J2 X-12 gated · Dan [ap:ERSQ0A] & [ap:MGS0KW])"]
        ING_U["oc-mem-ingest.{service,timer} (pause-class)<br/>installed via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>per-level ingest & oc.sh mem prune · literal systemd deadline + ExecStopPost="]
        CLM_U["oc-mem-claims.{service,timer} (hourly, pause-class, act 5 · X-12 gated J2)<br/>starts bounded claim-writer session via U2-P5<br/>1 h cutoff (Dan [ap:MGS0KW]) via oc_seat.stop_session;<br/>timed_out drain: Claude/Neon process gone, OpenCode live_state stopped;<br/>finished_at_ms remains the claims run's completion fact;<br/>session ends with oc.sh card --... --covers M1 --close"]
    end

    subgraph INPUTS["First-Class Sources (Zero Type-Label Scrapers · Zero Regex Classifiers)"]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.programs (L2 filter) · Room.running_sessions ·<br/>L1 message provenance (author_kind, original_text,<br/>reply_segments_json, native_id) ·<br/>Desk L5 ingestion: Room.desk_seq_witness / Room.desk_changes_since"]
        ARCH["archive.sqlite3 (read-only · Unit 7 sole writer)<br/>memory/manager_turns.py reads reduced History<br/>(zero live-state inference)"]
        NAT["Pure engine readers (Unit 9):<br/>claude_records.queued_delivery · opencode_records · agy_records"]
    end

    subgraph STORES["Memory Stores · scripts/oc_mem.py + scripts/memory/**"]
        IDX[("index.sqlite3 + vectors/<br/>L1 Manager turns (typed provenance)<br/>L2 session & program records (Room.programs)<br/>L3 nexus-data records & HTML reports (excludes /artifacts/*.md)<br/>L4 claims · L5 Desk rulings & maintained docs<br/>(foreground L5 ingest after oc.sh desk rule)")]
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

## 2. Deleted memory mechanisms (`2a578068a`, `[ap:ERM79I]`)

- **Deleted type-label & title scrapers (`[ap:ERM79I]`):** `memory/labels.py` `_stored_kind` and `kind_of_title`, `memory/l2_sessions.py` `is_program_subtree`, and every Workflowy tag/title type-label fallback.
- **Deleted `/artifacts/*.md` L3 admission (`[ap:T97NBK]` rev 2):** `memory/l3_nexus.py::_record_path` and `_unit_markdown_paths` reject any `.md` path carrying an `/artifacts/` segment while continuing to index HTML reports (`reports/programs/...`, `reports/standalone/...`, legacy `.../artifacts/<ID>/index.html`) and normal program Markdown. `memory/gitwriter.py` dispatches `"repo_report"` (`oc.sh html file`) alongside `"artifact"` inside `drain()` without altering `_APPLIERS` or `_paths()`'s `memory/`-only invariant.
