# Program and session View: `Room`, pure engine decoders (`B1 L1`), `workflowy_endpoint`, Boom (`O3`), and `9h` UI

**Beacon tags:** `opc-view`, `opc-pane`.
**Related diagrams:** [Boom](opc-boom.md) (`opc-boom`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [Manager App surface](opc-app-surface.md) (`opc-app-surface`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/workflowy_endpoint.py`, `scripts/oc_view.py`, `scripts/oc_view_sources.py`, `scripts/oc_view_find.py`, `scripts/oc_boom.py`, `scripts/engine/prog/boom.py` v3, `scripts/{opencode,claude,agy}_records.py`, `transcription-pane/claude_glance.py`, `transcription-pane/static/{glimpse,boom,boom-question}.js`; `9b`/`9c`, `O3` Boom, `9h` App View UI, and `B1 L1` `claude_records.read_tail_records` applied).

`oc.sh view` ("one boom") is strictly **observation-only**: it never mutates state or sends messages. All program, seat, report, and session metadata across OpenCode, Claude Code, and Antigravity (Neon) comes strictly from `Room` (`engine.sqlite3`, `I-4`); conversation bodies come strictly from each engine's pure native decoder (including byte-bounded `claude_records.read_tail_records` wired to `claude_glance.py` in `B1 L1`); and Workflowy connections read the single declared endpoint in `scripts/workflowy_endpoint.py` (`~/.config/opencode/opencode.json`), with zero local `_mcp_url` fallback.

## 1. `oc_view` read-only data flow, `workflowy_endpoint`, search index, Boom (`O3`), and `9h` App View

```mermaid
flowchart TB
    subgraph CLI["Read-Only CLI Surface · scripts/oc_view*.py (Observation Only)"]
        VIEW["scripts/oc_view.py<br/>oc.sh view [ap:P] | --find QUESTION | --wait | --running --json<br/>(never sends a message · zero local _mcp_url fallback · oc_running_accounts A6)"]
        FIND["scripts/oc_view_find.py<br/>oc.sh view --find QUESTION<br/>room_programs · room_fork_results · history_programs ·<br/>merged_index -> names zero, one, or a few programs"]
        SRC["scripts/oc_view_sources.py<br/>stage_entries · policy_entries · consolidate ·<br/>decision_references · session_lines · curated_decisions"]
    end

    subgraph AUTH["First-Class Read Authorities (Zero Side Caches)"]
        ROOM["Room (I-4, scripts/engine/room.py · 135 public methods)<br/>Room.program · Room.program_kind · Room.programs<br/>Room.seat · Room.reports · Room.open_sessions<br/>Room.sessions_born · Room.session · Room.session_by_prefix<br/>Room.fork_reports · Room.boom / boom_run / await_boom_runs"]
        WFEP["scripts/workflowy_endpoint.py (U9-P1 / U9-P8)<br/>single declared Workflowy endpoint &amp; pointer reader<br/>mcp_url · token · endpoint · broker_url · state_dir<br/>reads ~/.config/opencode/opencode.json &amp; config/workflowy_pointers.toml (fail-closed WorkflowyEndpointError)"]
        DEC["Pure Engine Decoders (read-only, zero state)<br/>scripts/opencode_records.py · scripts/claude_records.py (+ read_tail_records, B1 L1)<br/>scripts/agy_records.py -> transcription-pane/claude_glance.py"]
        HIST["archive.sqlite3 (read-only reduced History)<br/>history_programs / read_history for --find"]
    end

    subgraph WAIT["Kept Await & Boom Coupling (O3 & 9h Landed)"]
        BWAIT["Kept: oc.sh view ... --wait<br/>awaits Boom run TERMINAL_STATES (ready | failed | cancelled)<br/>via post-COMMIT boom.wake & Room.await_boom_runs (O3 · prog.boom v3)"]
        APP["Manager App desktop & /m View pane (9h landed)<br/>transcription-pane/static/{glimpse,boom,boom-question}.js<br/>NEXUS View render controller + refresh observer"]
    end

    VIEW --> ROOM
    VIEW --> WFEP
    VIEW --> DEC
    VIEW --> SRC
    VIEW --> FIND
    FIND --> ROOM
    FIND --> HIST
    SRC --> WFEP
    VIEW -. "--wait" .-> BWAIT
    WFEP -. "shared endpoint contract" .-> APP
```

## 2. Verified invariants (`2a578068a`)

- **Single Workflowy endpoint & pointer reader (`scripts/workflowy_endpoint.py`):** sole source of `mcp_url`, `token`, `endpoint`, `broker_url`, and `state_dir`; raises `WorkflowyEndpointError` fail-closed when unconfigured (`oc_view._mcp_url` fallback removed — 0 occurrences in `scripts/oc_view.py`).
- **Room-only state across all 3 engines:** `oc_view.py`, `oc_view_find.py`, and `oc_running_accounts.py` (`A6`) never read retired `meta_*` tables, `host.sqlite3`, or Workflowy `#prog-root` tag scrapes to resolve live programs or sessions.
- **Byte-bounded Claude glance tail (`B1 L1`):** `scripts/claude_records.py:read_tail_records` serves `transcription-pane/claude_glance.py` without full-transcript scans.
- **Kept `oc.sh view --wait` (`O3` & `9h` landed):** retained per Dan's ruling (`[ap:J0UN2I]`), awaiting `prog.boom` v3 terminal states over post-COMMIT `boom.wake` via `Room.await_boom_runs`.
