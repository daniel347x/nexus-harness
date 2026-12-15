# The Series Relay: `engine.sqlite3` authority, `oc.sh ring`, `dev_roots`, and `I-15` guard

**Beacon tag:** `opc-relay-series` (related: `opc-room-api`, `opc-program-core`, `opc-delete-guard`).
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [trim and History](opc-trim.md) (`opc-trim`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 8 LOCK `[ap:22G3A3]` (`U8-P6`, `U8-P10`, `U8-P12`), Unit 2 `2n` (`oc.sh room relay roots` built `@8fec78172`), F2 LOCK `[ap:ZY46P7]` (`dev_roots`), Unit 3 `U3H-T1` (`plugins/relay-leg-guard.ts`), and Dan `[ap:ERM79I]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

The Series Relay stores every series, stage, piece check, and audit verdict in `engine.sqlite3` (`relay` module), wakes the Conductor through `oc.sh ring` (zero polling loops), records worktrees in F2 `dev_roots`, and enforces leg process boundaries directly on ordinary bash `kill` via `I-15`.

## 1. Relay orchestration, `oc.sh ring` wakes, `dev_roots`, and `I-15` leg guard

```mermaid
flowchart LR
    subgraph COND["Program Conductor · program:[ap:P] (I-3 check_caller + holds)"]
        CLI["scripts/oc_relay.py (13 kept verbs)<br/>start · resume · step · status · wait (ring-and-exit)<br/>seats · cancel · prescreen · evidence · artifacts<br/>land · piece-check submit · audit finder-complete | verdict"]
    end

    subgraph CORE["One Store (engine.sqlite3) & Room (I-4 / I-15)"]
        REL[("relay module tables<br/>series · stages · piece_checks · verdicts<br/>(relay_meta & format 1-2 retired)")]
        ROOM["Room.relay_series · Room.relay_roots (oc.sh room relay roots)<br/>Room.session · Room.message · Room.rings · Room.program<br/>Room.session_chain(ids) (I-15)"]
        DEV[("F2 dev_roots table<br/>recorded worktrees & artifacts<br/>(oc.sh relay artifacts)")]
        MAIL["Unit 4 Mail.send & oc.sh ring<br/>covered:M1 ring -> program:[ap:P]<br/>(zero polling waits · zero timers)"]
    end

    subgraph LEGS["Stage Sessions · U2-P5 (role=relay-leg | relay-auditor)"]
        LEG["Relay Leg / Auditor Session<br/>first deadline written at start -> role:inbox<br/>ends with typed row + oc.sh card --covers M1"]
        GUARD["plugins/relay-leg-guard.ts (Unit 3 U3H-T1)<br/>Effect-native execute.before Tool.Error on literal bash kill PID/PGID<br/>O(1) /proc/<id> same-UID + OPENCODE_SESSION_ID + pgrp==pgid<br/>admits own-family PID/PGID via I-15 Room.session_chain;<br/>fails closed on other / unknown / no_row / -1 / leaderless PGID"]
        MRK["oc_relay_marker.py (pure formatter)<br/>formats proxy-reported fields only<br/>(zero latency thresholds or 600 s window)"]
    end

    CLI -->|"U2-P5 start + one seat ring"| MAIL
    CLI --> REL
    CLI -->|"read-only status & roots"| ROOM
    CLI -->|"artifacts"| DEV
    CLI -->|"cancel -> I-8 close"| LEG
    MAIL -->|"M1"| LEG
    LEG -->|"stop verb + cover"| MAIL
    MAIL -->|"ring (covered / gone / closed)"| COND
    LEG -. "ordinary bash kill" .-> GUARD
    GUARD -->|"I-15 parentID chain"| ROOM
    MRK -. "display formatting" .-> CLI
```

## 2. Kept vs. retired relay surfaces

- **Kept verbs & modules:** `engine/relay/{__init__,schema,store}.py`, `scripts/oc_relay.py` (13 verbs; its `wait` subcommand simply records a ring on the active stage's M1 to `program:[ap:P]` and exits immediately), `scripts/oc_relay_marker.py` (pure formatter), `scripts/relay_file_records.py` (fail-closed lock/I/O), `scripts/relay_piece_checks.py`, `oc.sh room relay roots` (Unit 2 `2n`), and `plugins/relay-leg-guard.ts` (ordinary bash `kill` verified via `I-15`, no custom kill wrapper).
- **Deleted whole:** `engine/relay/migrate.py`, `relay_meta`, `Runtime.stall`, `process_owners`, legacy `ledger` / `--owner` / polling wait loops, `start_with_fallback`, `stop_kind` release heuristics, `oc_relay_marker` threshold constants (`TEXT_REPLY_S`, `UNKNOWN_REPLY_S`, `TOOL_REPLY_S`, `ABNORMAL_S`), and all retired record-kind parameters on Workflowy calls (`[ap:ERM79I]`).
