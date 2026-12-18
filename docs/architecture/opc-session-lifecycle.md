# Session lifecycle: core state rows, Mail/Ring delivery, O22 stuck-session deadlines, and close

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [return loop](opc-return-loop.md) (`opc-return-loop`), [engine supervision](opc-engine-check.md) (`opc-engine-check`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/engine/state/{schema,sessions,messages,programs}.py`, `scripts/engine/msg/{store,worker}.py`, `scripts/engine/room.py`, `scripts/oc_seat.py`, `scripts/oc_quick.py`, `scripts/oc_ring.py`, `scripts/oc_steer.py`, `scripts/oc_ask.py`, `scripts/oc_room.py`, `scripts/oc_card.py`, `scripts/engine/supervision/{schema,deadlines,hooks}.py`, `scripts/session_kinds.py`, `scripts/oc_neon_switch.py`; includes Wave 30 Unit 4 Chain 1 chunk 3 `913b04213` Dan cuts `[ap:CDRNX9]`, `state` v9), updated narrowly for `[ap:AOSNVP]` Item 2 (`sessions.record_output` committed-close reply fence). Unlanded `[ap:AOSNVP]` Items 3–4 remain as documented before Stage 2.

A session's managed lifecycle is recorded strictly in `engine.sqlite3:sessions` (`state` v9: `sessions` 50 cols, `Room.session` exposes 49 non-secret cols excluding `binding_sha256`; `messages` 36 cols incl. `ref`). Every state transition is written by its single owning act at the moment it occurs: start/seat, message delivery (`Mail`), ring/check-in (`oc.sh ring` / `oc.sh checkin`), stop verb (`oc.sh card --covers M-‹n›`), and explicit close (`request_close` + `I-8` engine stop). There is no Switchboard, no polling wait loop, and no inferred idle/stall detector. At `a5ee68ab0`, Neon's `neon_prompt_open` (`worker.check_claim_predicates:237-246`) holds later `delivery='steer'` rows until `replied_at IS NOT NULL`, `sessions.stop` sets `close_requested_at` / quick-lead auto-seals without checking waiting mail, `Mail.step` Step 2 returns waiting rows to closed sessions as `returned_why = 'session_closed'` with zero sender notice, `oc_steer.py` and `oc_room._mail_answer` emit no `neon_prompt_open` warning, and `oc_quick.py` launches fresh/fork Neon workers concurrently with `close_on_done=1` before the Conductor can gate Stage 1.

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

## 2. Message, Ask, Ring, Quick Launch, and Check-in boundaries (`a5ee68ab0`)

```mermaid
flowchart LR
    subgraph SENDERS["Attested Senders (I-3)"]
        STEER["oc_steer.py (Unit 4 C1c · [ap:CDRNX9] applied)<br/>--manager NNN · --queue · --about (messages.ref)<br/>--wait/--max/--deliver-wait (read-only Room.message observer)<br/>(zero neon_prompt_open notice at a5ee68ab0)"]
        ASK["oc_ask.py + oc_room._mail_answer<br/>G7 context_guard over Room.session + context_profiles<br/>--wait/--wait-on -> strictly read-only Room observer (G6)<br/>answer via oc.sh room answer M-n --file F (zero neon_prompt_open note today)"]
        QUICK["oc_quick.py (_run_quick)<br/>fresh/fork launches worker concurrently with close_on_done=1<br/>(no concurrent-Neon opt-in gate at a5ee68ab0)"]
        RING["oc_ring.py<br/>ring on ‹session› (I-10) · ring at ‹time› · checkin [--until T]"]
        STOP["oc_card.py -> sessions.stop (stop verb I-7)<br/>--done|--partial|--failed|--halted|--waiting|--handoff --covers M-n [--close]<br/>(self-close / quick-lead auto-seal does NOT check waiting mail at a5ee68ab0)"]
    end

    subgraph CORE["engine.sqlite3 (state v9 + supervision v1)"]
        MSG[("messages (36 cols · 12 core indexes incl. idx_messages_to_state_id & idx_messages_sender_id)<br/>state: waiting -> passing -> passed | returned | not known<br/>delivery: steer | queue")]
        SUP[("session_supervision<br/>deadline_n · deadline_id · base_gone_id<br/>auto_resume_on_mail · last_checkin_at")]
        SESS[("sessions (50 cols; Room.session = 49 non-secret)<br/>open: close_requested_at IS NULL<br/>idx_sessions_parent_id · idx_sessions_open_label · idx_sessions_daily_counted")]
    end

    subgraph LOOP["Single Delivery Loop & Close"]
        KPR["oc-engine.service (Keeper · Mail.step)<br/>Step 2: returns session_closed with ZERO sender notice at a5ee68ab0<br/>Step 3: neon_prompt_open holds Neon steers while prompt open · F6 X14 schedules inbox/desk"]
        CLOSE["Manager close act (O22)<br/>oc.sh seat close S | oc.sh room close S<br/>-> request_close + oc_seat._stop_session_engine"]
    end

    STEER & ASK & QUICK & RING --> MSG
    RING --> SUP
    STOP --> SESS & SUP
    MSG --> KPR --> SESS
    SUP -. "deadline / base-gone surfaced" .-> CLOSE --> SESS
```

## 3. Core session facts & honest engine differences (`a5ee68ab0`)

| Fact | Claude Code | Antigravity (Neon) | OpenCode |
|---|---|---|---|
| **OS process witness (`I-9`)** | `pid`, `pid_start`, `boot_id` verified via `/proc` & pidfd | `pid`, `pid_start`, `boot_id` + `run_scope` in `engine-room.slice` | None (`process = 'not known'`; server-owned `ses_` row) |
| **Native delivery** | `steer` and `queue` | `steer` only, one prompt at a time (`neon_prompt_open`) | `steer` (next step) and `queue` (next turn) |
| **Stuck-session surfacing (`O22`)** | Initial deadline ring (`F5 X1/X2`) + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` |
| **Interrupt (`oc-tripwire` / App)** | `Host.interrupt_all` / `controls.interrupt` | Honest `not_available` (Cut 6 `[ap:CDRNX9]`: no fabricated interrupt) | `oc_client.oc_interrupt` (`/api/session/:id/abort`) |
| **Neon account switch** | N/A (`engine.login` + `Host.use_account`) | `oc_neon_switch.py` + `engine.neon_gate` singleton (`id=1`) | `oc_chatgpt_accounts.py` |

**Committed-close Neon error-reply fence (`sessions.record_output`, `[ap:AOSNVP]` Item 2):** Inside `sessions.record_output`'s existing R32-1 two-case generation/spool CAS transaction, committed `sessions.close_requested_at` is read before applying `neon_replies`. When `close_requested_at IS NOT NULL` and `reply_error is not None`, valid `read_offset` and `context_*` progress still commits, message updates preserve `native_id`, `generation`, and `passed_to` fences with `AND state != 'passed'` (leaving settled `passed` rows and any earlier error untouched while preserving `passing` §5.2:36 dead-claimer settlement and `not known` reply display), and zero `neon-reply-error:` notices are emitted. Open-session error replies (`close_requested_at IS NULL`) and closed-session normal replies (`reply_error is None`) remain unchanged. *(Tolerated: an unobserved `live_replacement=True` old-generation error with `close_requested_at IS NULL` is outside this fence. Unlanded `[ap:AOSNVP]` Items 3–4—`sessions.stop` waiting-mail guard, `Mail.step` Step 2 sender notice, `oc_steer`/`oc_room` `neon_prompt_open` warnings, and `oc_quick` concurrent-Neon opt-in—remain held.)*
