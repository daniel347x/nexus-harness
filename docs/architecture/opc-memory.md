# Manager memory: `index.sqlite3`, `claims.sqlite3`, hourly claims cutoff, `J2` X-12 units, and L1–L5 ingestion

**Beacon tags:** `opc-memory`, `opc-memory-time`, `opc-desk-rulings`.
**Related diagrams:** [memory event dates](opc-memory-time.md) (`opc-memory-time`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [Desk flow](opc-desk.md) (`opc-desk-delivery`), [nexus-data export](opc-export.md) (`opc-export`), [trim and History](opc-trim.md) (`opc-history`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_mem.py`, `scripts/memory/**`, `scripts/memory/units.py`, `scripts/systemd/oc-mem-{ingest,claims}.{service,timer}`, `config/field_ownership.toml`; `U9-P5`/`U9-P7`/`U9-P11`, `J2` X-12 `check_timer_registry_for_enable` installer gate, Dan `[ap:MGS0KW]`, and Dan `[ap:ERM79I]` applied); updated in place for Option C-lite Step 2 (`[ap:T97NBK]` rev 2: `memory/l3_nexus.py` excludes `/artifacts/*.md` attachments while retaining HTML reports and program Markdown; `memory/gitwriter.py` adds `"repo_report"` JSON `html_text` dispatch alongside `"artifact"` without weakening `_paths()`) and L3 closeout (`[ap:S2RG8B]` rev 2, LOCKED `[ap:T38M3K]`: exact `units_by_folder` unit-manifest match for LG-274, paged `Room.reports(limit=200)` HTML report attribution by exact `artifact_path` with zero path inference, in-memory `docs`/`index["units"]`/`units_by_core` program titles, and one-time `source_watermarks('l3_nexus', 'report_attribution_version')` HTML re-projection).

Manager Memory builds searchable episodic and semantic indexes (`index.sqlite3`, `vectors/`, `claims.sqlite3`) strictly from first-class sources: `Room` (`engine.sqlite3`), read-only `archive.sqlite3` (reduced History), and native engine records. Both scheduled units (`oc-mem-ingest` and `oc-mem-claims`) install through `scripts/memory/units.py` gated by O9's X-12 `oc_tripwire.check_timer_registry_for_enable` (`J2`). Every retired type-label tag/title scraper, `require_live` cutover gate, and regex mid-turn classifier is deleted whole.

## 1. Ingestion levels (L1–L5), `J2` X-12 units, hourly claims pass, and read-only search

```mermaid
flowchart TB
    subgraph SCHED["Scheduled Units · scripts/memory/units.py (J2 X-12 gated · Dan [ap:ERSQ0A] & [ap:MGS0KW])"]
        ING_U["oc-mem-ingest.{service,timer} (pause-class)<br/>installed via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>per-level ingest & oc.sh mem prune · literal systemd deadline + ExecStopPost="]
        CLM_U["oc-mem-claims.{service,timer} (hourly, pause-class, act 5 · X-12 gated J2)<br/>starts bounded claim-writer session via U2-P5<br/>1 h cutoff (Dan [ap:MGS0KW]) via oc_seat.stop_session;<br/>timed_out drain: Claude/Neon process gone, OpenCode live_state stopped;<br/>finished_at_ms remains the claims run's completion fact;<br/>session ends with oc.sh card --... --covers M1 --close"]
    end

    subgraph INPUTS["First-Class Sources (Zero Type-Label Scrapers · Zero Regex Classifiers)"]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.programs (L2/L3 filter) · Room.reports (L3 HTML report attribution) · Room.running_sessions ·<br/>L1 message provenance (author_kind, original_text,<br/>reply_segments_json, native_id) ·<br/>Desk L5 ingestion: Room.desk_seq_witness / Room.desk_changes_since"]
        ARCH["archive.sqlite3 (read-only · Unit 7 sole writer)<br/>memory/manager_turns.py reads reduced History<br/>(zero live-state inference)"]
        NAT["Pure engine readers (Unit 9):<br/>claude_records.queued_delivery · opencode_records · agy_records"]
    end

    subgraph STORES["Memory Stores · scripts/oc_mem.py + scripts/memory/**"]
        IDX[("index.sqlite3 + vectors/<br/>L1 Manager turns (typed provenance)<br/>L2 session & program records (Room.programs)<br/>L3 nexus-data records (exact unit-folder match) & HTML reports (Room.reports attribution, one-time source_watermarks re-projection; excludes /artifacts/*.md)<br/>L4 claims · L5 Desk rulings & maintained docs<br/>(foreground L5 ingest after oc.sh desk rule)")]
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

## 1b. L3 Git ingest: exact unit-folder match (LG-274) and Room-backed HTML report attribution (`[ap:S2RG8B]` rev 2)

`scripts/memory/l3_nexus.py::ingest` and `document(..., report_row=None)` resolve both open parts of `[ap:IPSHGJ]` (`[ap:2YZP8U]` §3; LG-274 on `[ap:9O92UN]`):

1. **LG-274 (exact unit-folder match):** `ingest()` builds `units_by_folder` from `index["units"]` and matches changed `*/manifest.json` parent folders strictly by exact equality (`units_by_folder.get(folder)`), ignoring nested non-unit `<unit>/artifacts/.../manifest.json` files while keeping genuinely registered nested child units and leaving `oc_export_manifest.unit_ident_for_path` untouched for record/artifact callers.
2. **Room-backed HTML report attribution:** Whenever `paths` contains HTML files (including once on upgrade via `source_watermarks('l3_nexus', 'report_attribution_version') = "1"`, preserving `modified_ts` and existing prose vectors), `ingest()` lazily shares one `Room` reader with `stream_roots()`, pages `Room.reports(limit=200)` until `has_more` is false (cursor-stall checked, fail-closed via `pages._check_room`), and matches `reports_by_path.get(path)` strictly by exact `artifact_path` for `repository in (None, "nexus-data")` with zero path/folder-name inference. Program titles come strictly from in-memory `docs`, `index["units"]`, and `units_by_core` (never-exported programs keep exact `program` without a title in chunk 0).

```mermaid
flowchart TB
    subgraph GIT["nexus-data Git at pinned HEAD · GitRead"]
        CHG["changed = reader.changed(previous, full, since)<br/>ROOTS = (programs, reports, docks)"]
        ROOTM["root manifest.json (nexus-export-index/1)<br/>units_by_folder = {entry.folder: core}"]
    end

    subgraph L3_MAN["l3_nexus.ingest · Exact Unit-Folder Match (LG-274 Fixed)"]
        MANP["Changed */manifest.json<br/>folder = path[:-len('/manifest.json')]"]
        EXACT["core = units_by_folder.get(folder)<br/>EXACT folder equality only"]
        IGN["Nested &lt;unit&gt;/artifacts/.../manifest.json -> None (ignored)<br/>Registered unit or child unit -> validated &amp; diffed"]
    end

    subgraph ROOM["engine.sqlite3 · Room (lazy single Reader shared with stream_roots)"]
        RR["Room.reports(limit=200) paged until has_more=false (cursor-stall check)<br/>-> reports_by_path[artifact_path] · repository in (None, 'nexus-data') · fail-closed"]
    end

    subgraph L3_HTML["l3_nexus.ingest &amp; document(report_row=...)"]
        REPROJ["One-time source_watermarks('l3_nexus', 'report_attribution_version' = '1')<br/>merges indexed HTML paths once before folders (preserves modified_ts &amp; vectors)"]
        MATCH["report_row = reports_by_path.get(path)<br/>ZERO path or &lt;CORE&gt;--&lt;slug&gt; inference"]
        DOC_R["report_row present:<br/>program = home_program (None on standalone &amp; Desk S1GYXQ)<br/>event_ts = landed_at or created_at · report_ap · report_kind"]
        DOC_U["report_row absent (unrowed legacy):<br/>reports/... -> program=None · programs/.../artifacts/ -> unit_manifest"]
    end

    CHG --> MANP --> EXACT --> IGN
    ROOTM --> EXACT
    CHG & REPROJ --> MATCH
    RR -- "only when paths has HTML" --> MATCH
    MATCH -- "found" --> DOC_R
    MATCH -- "absent" --> DOC_U
```

## 2. Deleted memory mechanisms (`2a578068a`, `[ap:ERM79I]`)

- **Deleted type-label & title scrapers (`[ap:ERM79I]`):** `memory/labels.py` `_stored_kind` and `kind_of_title`, `memory/l2_sessions.py` `is_program_subtree`, and every Workflowy tag/title type-label fallback.
- **Deleted `/artifacts/*.md` L3 admission (`[ap:T97NBK]` rev 2):** `memory/l3_nexus.py::_record_path` and `_unit_markdown_paths` reject any `.md` path carrying an `/artifacts/` segment while continuing to index HTML reports (`reports/programs/...`, `reports/standalone/...`, legacy `.../artifacts/<ID>/index.html`) and normal program Markdown. `memory/gitwriter.py` dispatches `"repo_report"` (`oc.sh html file`) alongside `"artifact"` inside `drain()` without altering `_APPLIERS` or `_paths()`'s `memory/`-only invariant.
