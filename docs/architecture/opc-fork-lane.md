# Forks, `fork_return` lane, whole-conversation self-forks, and `seats.forks` reports

**Beacon tags:** `opc-fork-lane`, `opc-engine`, `opc-claude-seats`.
**Related diagrams:** [return loop](opc-return-loop.md) (`opc-mail`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against joined `346e1db56` source (`scripts/oc_seat.py`, `scripts/oc_fork_packet.py`, `scripts/engine/seats/forks.py`, `scripts/engine/login/fillers.py`, `scripts/engine/room.py`; Switchboard deleted; Dan's settled cuts `[ap:U2PV19]` applied). Consumer-pending for `10d`: `H4` native carrier & retirement cleanup for the cut Manager native-subagent route.

Dan's settled cuts (`[ap:U2PV19]`) remove the retired Switchboard package (`scripts/engine/switchboard/**`), remove automatic PAGE/COMMITMENT execution (`G-U10-12`), and retire the Manager's native-subagent route, while **keeping** whole-conversation Manager self-forks (`oc.sh seat quick --fork-self`), top-level quick seats (`oc.sh seat quick --agent ...`), Conductor self-forks and base forks (`oc.sh seat fork`), and the automatic `fork_return` lane on a worker's return.

## 1. Whole-conversation self-forks, base forks, `oc_fork_packet`, and `seats.forks`

```mermaid
flowchart TB
    subgraph CALLERS["Kept Fork & Quick-Seat Entry Points · scripts/oc_seat.py"]
        MFORK["Manager Self-Fork (kept [ap:U2PV19])<br/>oc.sh seat quick --fork-self [--before <msgID> on OpenCode]<br/>[--override-context] [--title ...]<br/>(enforces Dan's max_live_manager_forks = 12 in F1 X1)"]
        CFORK["Conductor Self-Fork & fork_return Lane (kept [ap:U2PV19])<br/>oc.sh seat fork --self [--return [ap:OUTPUT]] [--note ...]<br/>[--before <msgID> on OpenCode] [--override-context]"]
        BFORK["Base Fork & Top-Level Quick Seats (kept [ap:U2PV19])<br/>oc.sh seat fork --base <S> --socket [ap:SOCKET]<br/>oc.sh seat quick --agent <A> --socket [ap:SOCKET] [--helper]<br/>(engine read from Room.session, zero prefix guessing)"]
    end

    subgraph PACKET["Fork Packet & Doctrine · scripts/oc_fork_packet.py"]
        PKT["oc_fork_packet.gather / Packet.save / menu<br/>always group inline in first message · on-demand reads saved on disk<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md"]
    end

    subgraph ENGINES["Three-Engine Native Fork Mechanics"]
        CL_AG["Claude Code & Antigravity (Neon)<br/>whole-conversation native fork on host<br/>Claude admission via F1 X1 (cap 50, D5 quota, fork limit 12)<br/>Neon admission via F3 X1 (neon_gate.require_open) + background_seat_policy"]
        OC_FK["OpenCode<br/>forks at explicit --before <calling messageID><br/>supplied by oc_self_fork plugin tool (no implicit cut guessing)"]
    end

    subgraph STORE["engine.sqlite3 · state + seats.forks (v1) + Room (I-4)"]
        ST[("state.sessions + state.messages<br/>sessions.parent · sessions.role · sessions.program<br/>U2-P5 Tx1 (row + X1/X12 gates) + Tx2 (M1 + covered:M1 ring)")]
        SF[("seats.forks (scripts/engine/seats/forks.py)<br/>seats_fork_reports · seats_fork_programs<br/>sole writer: ForkReports.record")]
        ROOM["Room (I-4)<br/>Room.open_sessions · Room.open_forks_for_curation<br/>Room.fork_report · Room.fork_reports · Room.session"]
    end

    MFORK --> PKT
    MFORK --> CL_AG
    MFORK --> OC_FK
    CFORK --> CL_AG
    CFORK --> OC_FK
    BFORK --> CL_AG
    BFORK --> OC_FK
    CL_AG --> ST
    OC_FK --> ST
    MFORK -. "records fork report" .-> SF
    ST --> ROOM
    SF --> ROOM
```

## 2. Settled `[ap:U2PV19]` dispositions and invariants (`346e1db56`)

- **Kept:** Manager self-forks (`oc.sh seat quick --fork-self`, forklifts included), top-level quick seats (`oc.sh seat quick --agent ...`), Conductor self-forks and base forks (`oc.sh seat fork`), the `fork_return` lane on a worker's return, `--override-context` (`scripts/oc_seat.py:4090,4110`), Dan's `max_live_manager_forks = 12` cap (`F1` `X1` from `scripts/.oc_config.json`), and `seats.forks` (`seats_fork_reports` / `seats_fork_programs`).
- **Deleted / cut (`[ap:U2PV19]`):** `scripts/engine/switchboard/**` (deleted on `346e1db56`), Switchboard commitments and automatic PAGE/COMMITMENT starts (`G-U10-12`), and the Manager's native-subagent quick route (code/prompt retirement in `H4`/`D2`/`D3` pending `10d`; native subagents stay forbidden inside programs).
