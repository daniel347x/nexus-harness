# Session lifecycle: core state rows, Mail/Ring delivery, O22 stuck-session deadlines, and close

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [return loop](opc-return-loop.md) (`opc-return-loop`), [engine supervision](opc-engine-check.md) (`opc-engine-check`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/state/{schema,sessions,messages}.py`, `scripts/engine/room.py`, `scripts/oc_seat.py`, `scripts/oc_ring.py`, `scripts/oc_steer.py`, `scripts/oc_ask.py`, `scripts/oc_card.py`, `scripts/engine/supervision/{schema,deadlines,hooks}.py`, `scripts/session_kinds.py`, `scripts/oc_neon_switch.py`; includes Wave 30 Unit 4 Chain 1 chunk 3 `913b04213` Dan cuts `[ap:CDRNX9]`). Seams `pending final changed-dependency check`: `Unit 4 Chain 1 chunk 1 [ap:A8I9P0]` and `retained seams [ap:OG7C7M]`.

A session's managed lifecycle is recorded strictly in `engine.sqlite3:sessions` (`state` v6, 50 columns; `Room.session` exposes 47 non-secret columns excluding `binding_sha256`). Every state transition is written by its single owning act at the moment it occurs: start/seat, message delivery (`Mail`), ring/check-in (`oc.sh ring` / `oc.sh checkin`), stop verb (`oc.sh card --covers M-‹n›`), and explicit close (`request_close` + `I-8` engine stop). There is no Switchboard, no polling wait loop, and no inferred idle/stall detector.

## 1. Session state machine, Mail/Ring delivery, and O22 deadline supervision

```mermaid
stateDiagram-v2
    [*] --> Open: sessions.start() / sessions.seat()<br/>(F5 X1/X2 writes initial check-in deadline ring<br/>from config/seat_roles.toml [check_in_s])

    state Open {
        [*] --> WaitingInput: covered_seq == latest passed_seq
        WaitingInput --> OwesWork: Keeper Mail.step passes M-n<br/>(passed_seq > covered_seq · F5 X3 claim)
        OwesWork --> OwesWork: oc.sh checkin [--until T]<br/>(Deadlines.checkin refreshes deadline ring & last_checkin_at)
        OwesWork --> WaitingInput: oc.sh card --‹kind› --covers M-n<br/>(sessions.stop I-7 · F5 X5 / F8 X5)
        OwesWork --> DeadlineRung: deadline ring M-d fires at until<br/>(surfaced to reporting_seat_for -> Manager / Conductor · O22)
        WaitingInput --> BaseGone: I-9 OS process gone (Claude/Neon)<br/>(wake='gone:‹session›' · base-gone: ring)
    }

    Open --> CloseRequested: oc.sh seat close / oc.sh room close /<br/>oc.sh card --close / oc_seal.seal / oc-seat-cutoff (X19)<br/>(sessions.request_close sets close_requested_at · F5 X6)
    CloseRequested --> Closed: oc_seat._stop_session_engine (I-8)<br/>+ clear_run_scope_after_drain
    Closed --> [*]
```

## 2. Message, Ask, Ring, and Check-in boundaries (`2a578068a`)

```mermaid
flowchart LR
    subgraph SENDERS["Attested Senders (I-3)"]
        STEER["oc_steer.py (Unit 4 C1c · [ap:CDRNX9] applied)<br/>--manager NNN · --queue (Claude/OpenCode) · --about (messages.ref)<br/>--wait/--max/--deliver-wait (read-only Room.message observer)<br/>--tripwire · --desk NNN · --allocator · --follow-up [ap:X]<br/>(core-closed Manager rows refuse target_closed; no continuation)"]
        ASK["oc_ask.py (Unit 4 C1c · [ap:CDRNX9] applied)<br/>G7 context_reading/context_guard over Room.session + context_profiles<br/>--wait/--wait-on -> Room.answers_for observer (G6)<br/>target replies via oc.sh room answer M-n --file F"]
        RING["oc_ring.py<br/>ring on ‹session› (I-10) · ring at ‹time›<br/>checkin [--until T] (Deadlines.checkin sole writer of last_checkin_at)<br/>namespaced --key parity on (kind, to, wake, delivery)"]
        STOP["oc_card.py (stop verb I-7)<br/>--done|--partial|--failed|--halted|--waiting|--handoff --covers M-n [--close]"]
    end

    subgraph CORE["engine.sqlite3 (state v6 + supervision v1)"]
        MSG[("messages (18+ core indexes + step-6 idx_messages_to_wake_id)<br/>state: waiting -> passing -> passed | returned | not known<br/>delivery: steer | queue | pull")]
        SUP[("session_supervision<br/>deadline_n · deadline_id · base_gone_id<br/>auto_resume_on_mail · last_checkin_at")]
        SESS[("sessions (50 cols; Room.session = 47 non-secret)<br/>open: close_requested_at IS NULL<br/>idx_sessions_parent_id · idx_sessions_open_label")]
    end

    subgraph LOOP["Single Delivery Loop & Close"]
        KPR["oc-engine.service (Keeper · Mail.step)<br/>passes messages once · F6 X14 schedules inbox/desk"]
        CLOSE["Manager close act (O22)<br/>oc.sh seat close S | oc.sh room close S<br/>-> request_close + oc_seat._stop_session_engine"]
    end

    STEER & ASK & RING --> MSG
    RING --> SUP
    STOP --> SESS & SUP
    MSG --> KPR --> SESS
    SUP -. "deadline / base-gone surfaced" .-> CLOSE --> SESS
```

## 3. Core session facts & honest engine differences (`2a578068a`)

| Fact | Claude Code | Antigravity (Neon) | OpenCode |
|---|---|---|---|
| **OS process witness (`I-9`)** | `pid`, `pid_start`, `boot_id` verified via `/proc` & pidfd | `pid`, `pid_start`, `boot_id` + `run_scope` in `engine-room.slice` | None (`process = 'not known'`; server-owned `ses_` row) |
| **Native delivery** | `steer` and `queue` | `steer` only (no native queue) | `steer` (next step) and `queue` (next turn) |
| **Stuck-session surfacing (`O22`)** | Initial deadline ring (`F5 X1/X2`) + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` |
| **Interrupt (`oc-tripwire` / App)** | `Host.interrupt_all` / `controls.interrupt` | Honest `not_available` (Cut 6 `[ap:CDRNX9]`: no fabricated interrupt) | `oc_client.oc_interrupt` (`/api/session/:id/abort`) |
| **Neon account switch** | N/A (`engine.login` + `Host.use_account`) | `oc_neon_switch.py` + `engine.neon_gate` singleton (`id=1`) | `oc_chatgpt_accounts.py` |
