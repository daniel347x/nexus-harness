# Session lifecycle: core state rows, Mail/Ring delivery, O22 stuck-session deadlines, and close

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [return loop](opc-return-loop.md) (`opc-return-loop`), [engine supervision](opc-engine-check.md) (`opc-engine-check`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/engine/state/{schema,sessions,messages,programs}.py`, `scripts/engine/msg/{store,worker}.py`, `scripts/engine/room.py`, `scripts/oc_seat.py`, `scripts/oc_seat_posture.py`, `scripts/oc_quick.py`, `scripts/oc_ring.py`, `scripts/oc_steer.py`, `scripts/oc_ask.py`, `scripts/oc_room.py`, `scripts/oc_card.py`, `scripts/engine/supervision/{schema,deadlines,hooks}.py`, `scripts/session_kinds.py`, `scripts/oc_neon_switch.py`; includes Wave 30 Unit 4 Chain 1 chunk 3 `913b04213` Dan cuts `[ap:CDRNX9]`, `state` v10 incl. step-10 `sessions.app_act`), updated for `[ap:AOSNVP]` Item 2 (`sessions.record_output` committed-close reply fence), `[ap:AOSNVP]` Items 3–4 (B2/B7 turn-boundary stop guard & `due_waiting_messages`, R1 `Mail.step` Step 2 sender return notice, R3 pre-birth concurrent-Neon admission & single chooser/effects owner, and read-only CLI visibility in `oc_card`/`oc_steer`/`oc_room`), and `[ap:OTCZEW]` rev 4 Split B (single `engine/state/messages.py` failure-supervisor router & committed-close-fenced emitter shared by OpenCode `plugins/turn-failure-notice.ts` → `oc.sh room report-turn-failure` (with off-tx `Room.opencode_live_context` enrichment) → `sessions.report_native_turn_failure`, Neon `sessions.record_output`, and Claude F1 `login/fillers.py::x13_hook`; capture-gated Split C Claude `result.is_error` remains excluded / unbuilt on this branch).

A session's managed lifecycle is recorded strictly in `engine.sqlite3:sessions` (`state` v10: `sessions` 51 cols incl. `app_act`, `Room.session` exposes 50 non-secret cols excluding `binding_sha256`; `messages` 36 cols incl. `ref`). Every state transition is written by its single owning act at the moment it occurs: start/seat, message delivery (`Mail`), ring/check-in (`oc.sh ring` / `oc.sh checkin`), stop verb (`oc.sh card --covers M-‹n›`), and explicit close (`request_close` + `I-8` engine stop). There is no Switchboard or inferred idle/stall detector.

Every message kind, including a correlated ask, defaults to steering delivery. Neon uses supported overlapping ACP `session/prompt` requests at the next native pause; explicit queue rows wait for all outstanding same-generation prompt replies. Passing writes and uncertain deliveries remain serialized or held, and an older waiting queue cannot strand a later steer. Exact native request-id replies are not semantic answers or evidence that the whole running turn ended.

Turn-boundary preservation stays with its existing owners: `sessions.stop` guards closing or quick-auto-sealing Neon sessions against `_owed_messages` and `messages.due_waiting_messages` (`waiting_mail_pending` full rollback); `Mail.step` emits the existing keyed sender notice on qualifying `session_closed` returns; launch admission retains the single chooser and background-seat policy. CLI visibility reads Room and reports an explicit queued Neon hold or direct `target_closed`, never a false hold on ordinary steering.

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

## 2. Message, Ask, Ring, Quick Launch, and Check-in boundaries (`[ap:AOSNVP]` Items 3–4)

```mermaid
flowchart LR
    subgraph SENDERS["Attested Senders (I-3)"]
        STEER["oc_steer.py (Unit 4 C1c · [ap:CDRNX9] · AOSNVP)<br/>--manager NNN · --queue · --about (messages.ref)<br/>--wait/--max/--deliver-wait (read-only Room.message observer)<br/>read-only Room neon_prompt_open / target_closed note after commit & keyed retry"]
        ASK["oc_ask.py + oc_room._mail_answer<br/>G7 context_guard over Room.session + context_profiles<br/>--wait/--wait-on -> strictly read-only Room observer (G6, unchanged)<br/>answer via oc.sh room answer M-n --file F + read-only neon_prompt_open / target_closed note"]
        QUICK["oc_quick.py + oc_seat._choose_seat_with_effects + oc_seat_posture.choose_seat<br/>explicit Neon & background_seat_policy ABOVE check_runtimes; --allow-concurrent-neon<br/>pre-birth fork check or single _choose_seat_with_effects -> _walk_choose_seat_and_start(initial_choice)<br/>truthful --dry-run (explicit store-supplied fork check vs zero-I/O store-less deferral)"]
        RING["oc_ring.py<br/>ring on ‹session› (I-10) · ring at ‹time› · checkin [--until T]"]
        STOP["oc_card.py -> sessions.stop (stop verb I-7 · B2/B7)<br/>--done|--partial|--failed|--halted|--waiting|--handoff --covers M-n [--close]<br/>Neon closing_self / will_auto_seal_quick guards _owed_messages & due_waiting_messages<br/>(skip if current-gen not known) -> waiting_mail_pending full rollback & details"]
    end

    subgraph CORE["engine.sqlite3 (state v10 + supervision v1)"]
        MSG[("messages (36 cols · 12 core indexes incl. idx_messages_to_state_id & idx_messages_sender_id)<br/>state: waiting -> passing -> passed | returned | not known<br/>delivery: steer | queue")]
        SUP[("session_supervision<br/>deadline_n · deadline_id · base_gone_id<br/>auto_resume_on_mail · last_checkin_at")]
        SESS[("sessions (51 cols incl. app_act; Room.session = 50 non-secret)<br/>open: close_requested_at IS NULL<br/>idx_sessions_parent_id · idx_sessions_open_label · idx_sessions_daily_counted")]
    end

    subgraph LOOP["Single Delivery Loop & Close"]
        KPR["oc-engine.service (Keeper · Mail.step · R1)<br/>Step 2: qualifying session_closed returns emit the existing atomic sender notice<br/>Step 3: Neon steers use native overlapping prompts; explicit queues wait for outstanding replies<br/>passing and uncertain writes stay held; older queues do not strand steers<br/>F6 X14 schedules inbox/desk independently of native delivery"]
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
| **Native delivery** | `steer` at the next pause; explicit `queue` uses native later priority | `steer` uses overlapping ACP prompts; explicit `queue` waits in Mail for outstanding replies | `steer` at the next step; explicit `queue` at the next turn |
| **Stuck-session surfacing (`O22`)** | Initial deadline ring (`F5 X1/X2`) + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` |
| **Interrupt (`oc-tripwire` / App)** | `Host.interrupt_all` / `controls.interrupt` | Honest `not_available` (Cut 6 `[ap:CDRNX9]`: no fabricated interrupt) | `oc_client.oc_interrupt` (`/api/session/:id/abort`) |
| **Neon account switch** | N/A (`engine.login` + `Host.use_account`) | `oc_neon_switch.py` + `engine.neon_gate` singleton (`id=1`) | `oc_chatgpt_accounts.py` |

**Committed-close Neon error-reply fence (`sessions.record_output`, `[ap:AOSNVP]` Item 2):** Inside `sessions.record_output`'s existing R32-1 two-case generation/spool CAS transaction, committed `sessions.close_requested_at` is read before applying `neon_replies`. When `close_requested_at IS NOT NULL` and `reply_error is not None`, valid `read_offset` and `context_*` progress still commits, message updates preserve `native_id`, `generation`, and `passed_to` fences with `AND state != 'passed'` (leaving settled `passed` rows and any earlier error untouched while preserving `passing` §5.2:36 dead-claimer settlement and `not known` reply display), and zero `neon-reply-error:` notices are emitted. Open-session error replies (`close_requested_at IS NULL`) delegate to `messages.emit_turn_failure_notice`, and closed-session normal replies (`reply_error is None`) remain unchanged. *(Tolerated: an unobserved `live_replacement=True` old-generation error with `close_requested_at IS NULL` is outside this fence.)*

## 4. Unified 3-runtime failure-supervisor seam (`[ap:OTCZEW]` rev 4 Split B)

```mermaid
flowchart LR
    subgraph ENGINES["Three Native Failure Producers (Committed-Close Fenced · Built Split B)"]
        OC_E["OpenCode<br/>plugins/turn-failure-notice.ts (volatile Bus, immediate best-effort)<br/>session.execution.failed (evt_...)<br/>-> oc.sh room report-turn-failure (O21 I-3)<br/>-> sessions.report_native_turn_failure"]
        NEON_E["Antigravity / Neon<br/>claude_headless/antigravity.py<br/>ACP prompt reply error<br/>-> sessions.record_output"]
        CL_E["Claude Code<br/>claude_headless/host.py<br/>rate_limit_event -> F1 login/fillers.py::x13_hook<br/>(claude-refusal:<sid>:<gen>:<off>:<target>, close-fenced)<br/>(Split C durable stdout.bin result.is_error remains excluded / capture-gated)"]
    end

    subgraph CORE["Single Routing & Notice Authority (engine/state/messages.py · 3 Built Callers -> 1 Emitter)"]
        ROUTER["resolve_sender_notice_target + resolve_supervisor_targets + emit_turn_failure_notice<br/>0. same-tx fence: absent row or close_requested_at IS NOT NULL -> []<br/>1. role:primary -> [] (human boundary, zero self-loop)<br/>2. standing seat/role -> role:primary (unconditional)<br/>3. coupled message_row ONLY (Neon) -> carry_of chain waiting covered: rings (non-superseded; absent/closed waiters normalized)<br/>4. birth cols: desk-run -> role:desk (uncond.) · desk-explain/grill/manager_* -> role:primary<br/>   conductor -> role:inbox (uncond.) · workers/helpers -> sessions.parent -> resolve_sender_notice_target -> open program:P -> role:primary<br/>5. self-address dropped · zero emit-time down-seat probe · zero uncoupled messages scan · zero deadlines import"]
        MSG[("engine.sqlite3:messages<br/>kind='notice' · delivery='steer' · wake=None (F6 X14)<br/>UNIQUE key (<prefix>:<target>) prevents duplicates<br/>zero covered_seq mutation · zero auto-close · Mail admission unblocked")]
    end

    OC_E --> ROUTER
    NEON_E --> ROUTER
    CL_E --> ROUTER
    ROUTER --> MSG
```

- **Shared failure router & emitter (`scripts/engine/state/messages.py`):** `resolve_sender_notice_target`, `resolve_supervisor_targets`, and `emit_turn_failure_notice` form the sole core routing and emission seam (`state` v10 unchanged, zero `sessions.last_turn_error*` cache, zero `deadlines` import). All three built failure producers delegate strictly to `emit_turn_failure_notice`: OpenCode (`sessions.report_native_turn_failure`, key `turn-error:<sid>:<event_id>:<target>`), Neon (`sessions.record_output`, key `neon-reply-error:<mid>:<target>`, deleting the old inline raw-sender fallback), and Claude F1 wire refusal (`login/fillers.py::x13_hook`, key `claude-refusal:<sid>:<gen>:<offset>:<target>`, deleting the old direct `insert_message` / hardcoded `role:inbox` / `wake='now'` path). Off-tx notice enrichment in `scripts/oc_room.py::_report_turn_failure` calls published `Room.opencode_live_context(sid)` (falling back to honest `not known` on absence/failure without blocking notice emission); capture-gated Split C Claude `result.is_error` remains excluded / unbuilt on this branch.

**Neon turn-boundary delivery, Mail return notification & launch admission (`[ap:AOSNVP]` Items 3–4):**
- **B2/B7 (`sessions.py`, `messages.py`):** `messages.due_waiting_messages` replaces deleted `first_due_waiting_message` as the sole due-waiting scanner (shared by `sessions.recovery_work`/`Room.recovery_work` at `limit=1` and `sessions.stop`), and `sessions._owed_messages` is the single indexed source shared by `sessions.owes_work(limit=1)` and `sessions.stop`. Inside `sessions.stop`'s `BEGIN IMMEDIATE` transaction—after the uncommitted cover CAS and `check_tx_modules`, before stance/notice/seal/close/X5—closing or quick-auto-sealing Neon sessions (unless current generation has `state='not known'`) refuse `waiting_mail_pending` with full rollback when any non-warm uncovered/in-flight row or due waiting `steer`/`ask`/`answer`/`carry` on caller or held seat exists, naming the non-closing `--waiting --covers M-‹n›` remedy.
- **R1 (`engine/msg/store.py`):** Inside `Mail.step` Step 2 `_return_one`, after returning a waiting non-warm `steer`/`ask`/`answer`/`carry` as `session_closed`, resolve one sender target from `sessions.{id, seat, holds_seat, program, close_requested_at}` and `programs.lifecycle` (skipping `target == fresh['to']`), check waiting non-superseded `covered:` rings via `idx_messages_carry_of` + `idx_messages_to_state_id` across the full `carry_of` chain for `[target]` plus `sender_row['id']` strictly when the sender is open and currently holds `target`, and otherwise insert atomic keyed `session-closed:<mid>:<target>` via public `state_messages.notice`.
- **R3 (`oc_seat_posture.py`, `oc_seat.py`, `oc_quick.py`):** `concurrent_neon_allowed: bool = True` is separate from background `neon_allowed` (`neon_forbidden_for_background` wins over `concurrent_neon_worker_requires_opt_in`) across all candidate and explicit-model paths. `oc_quick` adds `--allow-concurrent-neon`, checks explicit Neon and `background_seat_policy` strictly above `check_runtimes`, keeps `--dry-run --route fork` truthful (checking supplied `store`/`room` or deferring zero-I/O with `deferred_no_store_in_dry_run` when absent), and runs pre-birth fork-base admission or single `oc_seat._choose_seat_with_effects` before `create_home`/`birth_program`, handing `initial_choice` once into `_walk_choose_seat_and_start` with shared `seen_passed`/`sent_meter_keys`. *(Tolerated: residual post-birth walk exhaustion on movable runtime refusals; unused `--allow-concurrent-neon` on `--full`/`--route scouted`; natural non-ring `covered:` wakes in rolled-back stop; synchronous `oc.sh ask --wait` Turn-2 refusal with strictly read-only `oc_ask.py`.)*
- **CLI visibility (`oc_card.py`, `oc_steer.py`, `oc_room.py`):** `oc_card` surfaces `waiting_mail_pending` structured IDs, kinds, addresses, and non-closing remedy without swallowing genuine errors; message and answer receipts preserve their primary JSON/display and report direct `target_closed` or `neon_prompt_open` only for an explicitly queued row. An ordinary steer is not described as held until the turn ends.
