# The Series Relay: `engine/relay` v2 (16 tables), `oc.sh ring`, `dev_roots`, and `I-15` guard

**Beacon tag:** `opc-relay-series` (related: `opc-room-api`, `opc-program-core`, `opc-delete-guard`).
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [trim and History](opc-trim.md) (`opc-trim`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_relay.py`, `scripts/oc_relay_marker.py`, `scripts/engine/relay/{__init__,schema,store}.py` v2 floors 2/2, `scripts/relay_file_records.py`, `scripts/relay_piece_checks.py`, `scripts/engine/room.py`, `plugins/relay-leg-guard.ts`; `O5` Legs 1–2, `O11` `relay_meta` drop, `F2` `dev_roots`, and Dan `[ap:ERM79I]` applied).

The Series Relay stores every series, stage, piece check, and audit verdict in `engine.sqlite3` (`relay` schema **v2**, floors 2/2, **16 physical `relay_*` tables** with `relay_meta` and legacy owner columns dropped in `O11`), wakes the Conductor through `oc.sh ring` (zero polling loops), records worktrees in F2 `dev_roots`, and enforces leg process boundaries directly on ordinary bash `kill` via `I-15` (`plugins/relay-leg-guard.ts`).

## 1. Relay orchestration (`O5`), `relay` v2 (`O11`), `oc.sh ring` wakes, `dev_roots`, and `I-15` leg guard

```mermaid
flowchart LR
    subgraph COND["Program Conductor · program:[ap:P] (I-3 check_caller + holds)"]
        CLI["scripts/oc_relay.py (13 top-level verbs · O5)<br/>start · resume · step · status · wait (ring-and-exit)<br/>seats · cancel · prescreen · evidence · artifacts<br/>land · piece-check submit · audit finder-complete | verdict"]
    end

    subgraph CORE["One Store (engine.sqlite3) & Room (I-4 / I-15)"]
        REL[("relay module (v2 · floors 2/2 · 16 tables · O11)<br/>RelayStore sole CAS writer:<br/>relay_series · relay_standing_lines · relay_pieces ·<br/>relay_legs · relay_leg_{attempts,refs,handups} · relay_unstarted_legs ·<br/>relay_evaluations · relay_piece_checks · relay_piece_check_phases ·<br/>relay_audits · relay_work_order_items · relay_test_runs ·<br/>relay_acceptance_recordings · relay_series_orders<br/>(relay_meta & engine/relay/migrate.py deleted)")]
        ROOM["Room.relay_series · Room.relay_roots (oc.sh room relay roots)<br/>Room.session · Room.message · Room.rings · Room.program<br/>Room.session_chain(ids) (I-15)"]
        DEV[("F2 dev_roots table<br/>recorded worktrees & artifacts<br/>(oc.sh relay artifacts)")]
        MAIL["Unit 4 Mail.send & oc.sh ring<br/>covered:M1 ring -> program:[ap:P]<br/>(zero polling waits · zero timers)"]
    end

    subgraph LEGS["Stage Sessions · U2-P5 (role=relay-leg | relay-auditor)"]
        LEG["Relay Leg / Auditor Session<br/>first deadline written at start -> role:inbox<br/>ends with typed row + oc.sh card --covers M1"]
        GUARD["plugins/relay-leg-guard.ts (Effect-native C2 guard)<br/>walks session parentID chain via ctx.session.get (cycle-checked) -> ONE<br/>oc.sh room relay roots --chain <ids> --json via plugins/index.ts runScopedJSON<br/>O(1) /proc/<id> same-UID + OPENCODE_SESSION_ID + pgrp==pgid;<br/>admits own-family kill PID/PGID via I-15; fails closed on other/unknown/-1/leaderless"]
        MRK["scripts/oc_relay_marker.py (pure formatter · O5)<br/>formats proxy-reported fields only (reply_kind · relay_marker · backoff_note ·<br/>observer_note · relay_footer · relay_count; zero latency thresholds or 600 s window)"]
    end

    RT["Runtime.start_stage<br/>Existing M1-key recovery and chooser"]
    PREP["prepare_launch_inputs<br/>Role-matched cast profile on every engine"]
    WD["Existing shared worker Location<br/>OpenCode default CAST_CWD alias"]
    DISP["dispatch_two_tx -> _start_engine_session<br/>Existing program authority and explicit delivery owner"]

    CLI -->|"start/step orchestration"| RT
    RT -->|"chosen engine, cast mode and selected inputs"| PREP
    WD --> PREP
    PREP --> DISP
    DISP --> LEG
    CLI -->|"RelayStore CAS"| REL
    CLI -->|"read-only status & roots"| ROOM
    CLI -->|"artifacts"| DEV
    CLI -->|"cancel -> I-8 close"| LEG
    LEG -->|"existing stop and ring contract"| MAIL
    MAIL -->|"ring (covered / gone / closed)"| COND
    LEG -. "ordinary bash kill" .-> GUARD
    GUARD -->|"I-15 parentID chain"| ROOM
    MRK -. "display formatting" .-> CLI
```

## 2. Kept vs. retired relay surfaces (`O5`, `O11`, `[ap:ERM79I]`)

- **Kept modules & schema v2:** `engine/relay/{__init__,schema,store}.py` (`RelayStore`, v2 floors 2/2 over the 16 `relay_*` tables), `scripts/oc_relay.py` (13 top-level verbs; `wait` records a ring on the active stage's M1 to `program:[ap:P]` and exits immediately), `scripts/oc_relay_marker.py` (pure display formatter), `scripts/relay_file_records.py` (fail-closed lock/I/O), `scripts/relay_piece_checks.py`, `oc.sh room relay roots`, and `plugins/relay-leg-guard.ts` (ordinary bash `kill` verified via `I-15`, no custom kill wrapper).
- **Deleted whole:** `engine/relay/migrate.py`, `relay_meta` table and format 1–2 migrations (`O11`), legacy owner columns, `Runtime.stall`, `process_owners`, legacy `ledger` / `--owner` / polling wait loops, `start_with_fallback`, `stop_kind` release heuristics, `oc_relay_marker` threshold constants (`TEXT_REPLY_S`, `UNKNOWN_REPLY_S`, `TOOL_REPLY_S`, `ABNORMAL_S`), and all retired record-kind parameters on Workflowy calls (`[ap:ERM79I]`).
- **Launch seam (`[ap:B4PRIO]` rev 2.1):** `Runtime.start_stage` prepares the cast launch through `oc_seat.prepare_launch_inputs` on every engine and forwards the prepared fields to `dispatch_two_tx -> _start_engine_session`; OpenCode's default `CAST_CWD` aliases the shared outside-home worker Location, and its worker doctrine arrives as one native `launch-doctrine` entry rather than a missing-prompt or cwd-derived carrier. Missing Claude `relay-leg` / `relay-auditor` role entries remain the separate sibling role-policy contract.
