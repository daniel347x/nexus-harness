# Program and session View: `Room`, pure engine decoders, `workflowy_endpoint`, and `oc.sh view --wait`

**Beacon tags:** `opc-view`, `opc-pane`.
**Related diagrams:** [Boom](opc-boom.md) (`opc-boom`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [Manager App surface](opc-app-surface.md) (`opc-app-surface`).
**Status:** Replaced whole against joined `346e1db56` source (Unit 9 `9b`/`9c`: `scripts/workflowy_endpoint.py`, `scripts/oc_view.py`, `scripts/oc_view_sources.py`, `scripts/oc_view_find.py`, `scripts/{opencode,claude,agy}_records.py`). Consumer-pending for `10d`: `O3` Boom `Room.await_boom_runs` wiring and `9h` Manager App desktop/`/m` View UI.

`oc.sh view` ("one boom") is strictly **observation-only**: it never mutates state or sends messages. All program, seat, report, and session metadata across OpenCode, Claude Code, and Antigravity (Neon) comes strictly from `Room` (`engine.sqlite3`, `I-4`); conversation bodies come strictly from each engine's pure native decoder; and Workflowy connections read the single declared endpoint in `scripts/workflowy_endpoint.py` (`~/.config/opencode/opencode.json`), with zero local `_mcp_url` fallback.

## 1. `oc_view` read-only data flow, `workflowy_endpoint`, search index, and kept `--wait`

```mermaid
flowchart TB
    subgraph CLI["Read-Only CLI Surface · scripts/oc_view*.py (Observation Only)"]
        VIEW["scripts/oc_view.py<br/>oc.sh view [ap:P] | --find QUESTION | --wait<br/>(never sends a message · zero local _mcp_url fallback)"]
        FIND["scripts/oc_view_find.py<br/>oc.sh view --find QUESTION<br/>room_programs · room_fork_results · history_programs ·<br/>merged_index -> names zero, one, or a few programs"]
        SRC["scripts/oc_view_sources.py<br/>stage_entries · policy_entries · consolidate ·<br/>decision_references · session_lines · curated_decisions"]
    end

    subgraph AUTH["First-Class Read Authorities (Zero Side Caches)"]
        ROOM["Room (I-4, scripts/engine/room.py)<br/>Room.program · Room.program_kind · Room.programs<br/>Room.seat · Room.reports · Room.open_sessions<br/>Room.sessions_born · Room.session · Room.session_by_prefix<br/>Room.fork_reports · Room.boom / boom_run"]
        WFEP["scripts/workflowy_endpoint.py (U9-P1 / U9-P8)<br/>single declared Workflowy endpoint reader<br/>mcp_url · token · endpoint · broker_url<br/>reads ~/.config/opencode/opencode.json (fail-closed WorkflowyEndpointError)"]
        DEC["Pure Engine Decoders (Unit 9 · read-only, zero state)<br/>scripts/opencode_records.py · scripts/claude_records.py · scripts/agy_records.py"]
        HIST["archive.sqlite3 (read-only reduced History)<br/>history_programs / read_history for --find"]
    end

    subgraph WAIT["Kept Await & Boom Coupling (O3 client & 9h App UI pending 10d)"]
        BWAIT["Kept: oc.sh view ... --wait<br/>awaits Boom run TERMINAL_STATES (ready | failed | cancelled)<br/>via post-COMMIT boom.wake (O3 Room.await_boom_runs pending 10d)"]
        APP["Manager App desktop & /m View pane (9h pending 10d)<br/>NEXUS View render controller + refresh observer"]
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

## 2. Verified invariants (`346e1db56`)

- **Single Workflowy endpoint (`scripts/workflowy_endpoint.py`):** sole source of `mcp_url`, `token`, `endpoint`, and `broker_url`; raises `WorkflowyEndpointError` fail-closed when unconfigured (`oc_view._mcp_url` fallback removed — 0 occurrences in `scripts/oc_view.py`).
- **Room-only state across all 3 engines:** `oc_view.py` and `oc_view_find.py` never read retired `meta_*` tables, `host.sqlite3`, or Workflowy `#prog-root` tag scrapes to resolve live programs or sessions.
- **Kept `oc.sh view --wait`:** retained per Dan's ruling (`[ap:J0UN2I]`); Boom's `O3` client and `9h` Manager App frontend remain explicitly held for `10d`.
