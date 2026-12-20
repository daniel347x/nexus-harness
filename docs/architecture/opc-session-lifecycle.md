# Session lifecycle: core state rows, Mail/Ring delivery, O22 stuck-session deadlines, and close

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [return loop](opc-return-loop.md) (`opc-return-loop`), [engine supervision](opc-engine-check.md) (`opc-engine-check`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Updated over published main `c320b4f79` (Launch Phase B `3a027e8e3` current last-stop `stop_note` on `state` v11 / 52 session columns / floors 9/9) with accepted `[ap:2NMN5L]` rev 3 core F5 supervision deadline ownership and the approved false-alarm package (`[ap:YAEPLV]` M-20327: `x5_stop` arms/preserves deadlines only while `owes_work` is true and cancels idle stops with `returned_why='covered'`; 50-minute Allocator systemd check-in timer `oc-allocator-check-in.{service,timer}`; `oc.sh standing hand-over` closing outgoing holders + `x2_seating` retiring previous holders' waiting deadlines and `role:primary` birth deadlines with `returned_why='retired'`; headless Manager launch with `seat='role:primary'`; seat-aware `check_in_seconds` with `helper` and `desk` at 3600 s; Item 4 satisfied by Launch `3a027e8e3`'s four-fact separation), beside Mail Range 2B (`[ap:TDTYRZ]` rev 4), `[ap:OTCZEW]` rev 4 Split B (`3f7962897`), next-pause delivery, `[ap:AOSNVP]` Items 2–4, and Wave 30 Unit 4 Chain 1 cuts. *(Capture-gated Context Split C Claude `result.is_error` remains excluded / unbuilt; no activation is implied.)*
**Close-composed baseline:** The park paths in §2, reply fence in §3 and router fence in §4 describe unpublished `d2/followup-close-integration` at `01c60d583`; they are not claims about published main or activation.

A session's managed lifecycle is recorded strictly in `engine.sqlite3:sessions` (`state` v11: 52 session columns including Step 10 `app_act` and nullable Step 11 `stop_note`; `Room.session` exposes 51 non-secret columns excluding `binding_sha256`; `messages` has 36 columns including `ref`). Every state transition is written by its single owning act at the moment it occurs: start/seat, message delivery (`Mail`), ring/check-in (`oc.sh ring` / `oc.sh checkin`), stop verb (`oc.sh card --covers M-‹n›`), and explicit close (`request_close` + `I-8` engine stop). There is no Switchboard or inferred idle/stall detector.

**Launch Phase B After (`[ap:X7XMQ5]` revision 3):** the existing covering-stop CAS atomically writes normalized `stop_note` with coverage, outcome and timestamp for every session, preserving lead `programs.stance_note`, total no-op retries and Neon rollback. Omitted or blank notes write NULL. Room exposes the current scalar and `last_stop.stop_note`; seat info projects it. MailWorker reads it in the claim snapshot and appends it only on `covered:<stop_kind>` rings, never on `gone`, `closed`, `returned` or `time`. It is the current last stop, not historical input truth. Schema/carrier staging and actual Manager Act 1 precede these consumers; source publication is not Manager Act 2 activation proof.

**Input coverage is not whole-program completion.** A held program lead uses `oc.sh card --waiting --covers M-‹n›`
while the program continues. Its `--done` declares the whole program finished: `sessions.stop` writes
`programs.stance='done'` and emits `stop-done` to `role:inbox` even without `--close` or with waiting rings.
An open, unpaused quick program with no Keep mark also auto-seals. Non-lead workers retain ordinary `--done`
input coverage and finished-worker closes; the shared coverage edge below does not erase those lead effects.

Every message kind, including a correlated ask, defaults to steering delivery. Neon uses supported overlapping ACP `session/prompt` requests at the next native pause; explicit queue rows wait for all outstanding same-generation prompt replies. Passing writes and uncertain deliveries remain serialized or held, and an older waiting queue cannot strand a later steer. Exact native request-id replies are not semantic answers or evidence that the whole running turn ended.

Turn-boundary preservation stays with its existing owners: `sessions.stop` guards closing or quick-auto-sealing Neon sessions against `_owed_messages` and `messages.due_waiting_messages` (`waiting_mail_pending` full rollback); `Mail.step` Step 2 delegates sender-target resolution to `state_messages.resolve_sender_notice_target` for both qualifying `session_closed` returns and post-acceptance `program-blocked:` notices on open `holder_closed`/`no_holder` programs (leaving waiting program mail strictly `waiting`); launch admission retains the single chooser and background-seat policy. Recipient eligibility lives in ONE delivery-aware evaluator (`engine.msg.worker.inspect_recipient`, shared by `MailWorker.check_claim_predicates` and `Room.recipient_disposition`) paired with `format_delivery_disposition`: `oc_steer`, `oc_ask`, `oc_room` (`_mail_answer` / `_mail_send`), and `oc_engage` converge on it (surfacing closed/absent holders, explicit `--queue` Neon turn-boundary holds, and `not known`/`passing` holds without false holds on ordinary steering). `Room.ask_obligation` separates `mail_state`, `covered`, `custodian`, `sender_disposition`, answer chain (`_resolve_answer_chain`), and qualifying recorded rulings under the Priority 1–7 precedence table (never reading `replied_at` as answeredness); `compose_delivered_text` and `oc_room._format_mail_row` expose stored `messages.reply_to` directly.

## 1. F5 deadline ownership, coverage/close recurrence, and finite startup adoption

```mermaid
flowchart TB
    INIT[Existing Keeper.run initialization] --> CAP[Existing arm_capture]
    CAP --> SELECT[F5 finite snapshot: current heads and exact root plus carry sets; close reader]
    SELECT --> ADOPT[F5 owner transaction: recheck pointer, complete report set, actual coverage, current holds and owed input]
    ADOPT -->|covered member and no current Mail work; original at time| F5[F5 Deadlines.issue: one monotonic current head]
    ADOPT -->|current Mail work or uncertainty remains| MAIL
    ADOPT --> READY[Existing READY notification, then ordinary Mail passes]
    READY --> MAIL[Existing Mail loop and native delivery / carries]
    START[Existing start / seat / claim hooks] --> F5
    PLAN[Standing caller deliberately chooses its permitted wait and check-in intention] --> CHECK[checkin --until D: explicit intention; sole last_checkin_at writer]
    CHECK --> F5
    WAKE[Existing authorized wake or scheduled notice] --> CALLER[Caller handles actual input]
    CALLER --> PLAN
    STOP[Core sessions.stop: old and new coverage sequence in one transaction] --> X5[F5 X5: handle newly covered current reports before own exemptions; arm/preserve own deadline only while owes_work is true]
    X5 -->|subject still owes work| F5
    X5 -->|no work owed on any stop kind| RETIRE[Waiting-head cancellation: returned_why=covered]
    F5 --> ROUTE[Workers/helpers: existing shared supervisor router; other destinations unchanged]
    ROUTE --> RING[Existing deadline ring to canonical supervisor address]
    RING --> MAIL
    MAIL --> SUP[Actual current supervisor]
    SUP --> STOP
    MAIL -->|current F5 report blocked on open unheld / closed-holder program| BLOCK[Existing keyed program-blocked notice to role:primary; original stays waiting]
    MAIL -->|uncertain write| UNKNOWN[Existing not known outcome and primary notice]
    CLOSE[Explicit Manager or normal self close] --> X6[Existing X6: preserve current reports stranded by recipient close; retire own heads]
    X6 -->|still owed subject; original due time| F5
    X6 --> RETIRE
    ROOM[Existing Room deadline and Mail readback] -.-> F5
```

F5 `Deadlines` owns one monotonic current head per subject (`session_supervision.deadline_n`/`deadline_id`), exact report recognition (`Deadlines.current_report` via `root_of` + UNIQUE `deadline_id`), seat-aware `check_in_seconds(role, seat=...)` (reading `[check_in_s].<name>` for `role='standing'` on `role:<name>`, with `helper=3600` and `desk=3600`), worker/helper routing via `state.messages.resolve_supervisor_targets(..., message_row=None)` (non-worker `reporting_seat_for`, `role:primary` automatic exemption, and `base-gone:` unchanged), `X2` retirement of any displaced predecessor's waiting deadline and any `role:primary` birth deadline (`returned_why='retired'`), `X5` deadline preservation/arming strictly while `owes_work` is true (cancelling idle stops of any kind, including `--waiting`, with `returned_why='covered'` so `X3` re-arms on the next arrival), coverage-interval re-arm (`after_report_coverage`, using `previous_covered_seq` before own exemptions), recipient-close preservation at the original `at:` time (`after_recipient_close`), and finite startup adoption (`adopt_covered_reports`, once in `Keeper.run` after `arm_capture` and before `READY=1`, reading `{R} ∪ {carry_of = R.id}` via `idx_messages_carry_of`, closing its snapshot before per-candidate owner transactions that recheck the complete set, coverage, holds, and `owes_work`, with current Mail work taking priority). `oc.sh checkin [--until T]` remains the sole `last_checkin_at` writer; `card --waiting --until T` remains program stance; `BoundFillerContext.send_ring` validates recipients via `engine.msg.vocab.parse_recipient`; and `_evaluate_program_blocked_notice` admits owner-verified current F5 reports directly to `role:primary` without CLI-warning suppression while leaving ordinary rings and non-F5 mail unchanged. *(Tolerated D2-022: unrecorded repeated holder reuse around the one-shot startup snapshot can leave a newly eligible omitted head without a guaranteed act; ordinary handover carries, tolerated X6 replacement on outgoing close, and historical delivered notices add no registry or recall subsystem.)*

## 2. Message, Ask, Disposition, Obligation, Quick Launch, and Check-in boundaries (`[ap:AOSNVP]` + Range 2 `[ap:TDTYRZ]`)

```mermaid
flowchart LR
    subgraph SENDERS["Converged Attested Callers (I-3 · Zero Duplicate Visibility/Context Helpers)"]
        STEER["oc_steer.py (Unit 4 C1c · Range 2A)<br/>--manager NNN · --queue · --about (messages.ref)<br/>--wait/--max/--deliver-wait (read-only Room.message observer)<br/>Room.recipient_disposition + format_delivery_disposition + advisory program G7"]
        ASK["oc_ask.py + oc_room._mail_answer / _mail_send<br/>direct-session G7 via oc_claude.evaluate_context_guard; program advisory G7<br/>--wait/--wait-on -> Room.message + Room.active_answer_for (_resolve_answer_chain)<br/>Room.recipient_disposition + format_delivery_disposition · mail obligation &amp; asks --unanswered"]
        ENG["oc_engage.py (Range 2A)<br/>read_program -> Room.recipient_disposition(delivery='steer')<br/>conductor_card/workers_of -> oc_claude.evaluate_context_guard<br/>holder_closed/no_holder -> live=False, opens resume"]
        QUICK["oc_quick.py + oc_seat._choose_seat_with_effects + oc_seat_posture.choose_seat<br/>explicit Neon &amp; background_seat_policy ABOVE check_runtimes; --allow-concurrent-neon<br/>pre-birth fork check or single _choose_seat_with_effects -> _walk_choose_seat_and_start(initial_choice)<br/>truthful --dry-run (explicit store-supplied fork check vs zero-I/O store-less deferral)"]
        RING["oc_ring.py<br/>ring on ‹session› (I-10) · ring at ‹time› · checkin [--until T]"]
        STOP["oc_card.py -> sessions.stop (stop verb I-7 · B2/B7)<br/>--done|--partial|--failed|--halted|--waiting|--handoff --covers M-n [--close]<br/>Neon closing_self / will_auto_seal_quick guards _owed_messages &amp; due_waiting_messages<br/>(skip if current-gen not known) -> waiting_mail_pending full rollback &amp; details"]
    end

    subgraph CORE["engine.sqlite3 (state v11 + supervision v1) &amp; Single Evaluators"]
        MSG[("messages (36 cols · 12 core indexes incl. idx_messages_to_state_id &amp; idx_messages_sender_id)<br/>state: waiting -> passing -> passed | returned | not known<br/>delivery: steer | queue · stored reply_to exposed on answers &amp; CLI rows")]
        SUP[("session_supervision<br/>deadline_n · deadline_id · base_gone_id<br/>auto_resume_on_mail · last_checkin_at")]
        SESS[("sessions · state v12: parked_reason/parked_generation/parked_at/idle_at; active, logical-open, parked; sessions.row_is_closed<br/>sessions.stop CAS: coverage, kind, timestamp and current stop_note; its own close is an everyday park")]
        EVAL["engine/msg/worker.py (ONE evaluator + formatter)<br/>inspect_recipient + format_delivery_disposition<br/>claim snapshot reads current last-stop note for covered rings only<br/>stored reply_to on answers and carried answers preserved"]
        ROOM["Room (I-4 · engine/room.py)<br/>Room.recipient_disposition -> inspect_recipient + scheduled_period_s + advisories<br/>Room._resolve_answer_chain -> active_answer_for / answers_for / ask_obligation (Priority 1-7)"]
    end

    subgraph LOOP["Single Delivery Loop &amp; Close"]
        KPR["oc-engine.service (Keeper · F5 startup adoption + Mail.step)<br/>Startup: arm_capture -> Deadlines.adopt_covered_reports (finite root+carry set, current-Mail priority) -> READY=1<br/>Step 2: qualifying session_closed returns -> resolve_sender_notice_target -> session-closed:<mid>:<target>;<br/>open program: waiting &amp; due &amp; holder_closed/no_holder (non-F5 mail + owner-verified current F5 reports -> role:primary)<br/>-> KEEP waiting + snapshot key precheck -> tx-revalidated program-blocked:<mid>:<holder_token>:<target><br/>Step 3: check_claim_predicates -> inspect_recipient (Neon steers overlap passed prompts;<br/>explicit queues hold; passing/not known hold; older queues never strand steers)<br/>F6 X14 schedules inbox/desk independently of native delivery"]
        CLOSE["Manager close act (O22) · everyday park<br/>oc.sh seat close S | oc.sh room close S | App Close | oc_claude.cancel | oc_agy.close<br/>-> oc_seat.park_session -> sessions.park(reason='everyday') -> oc_seat._stop_session_engine<br/>Defect 3: flag set AND process alive -> oc_seat.close_session stop retry (no park write, no flag clear)"]
    end

    STEER &amp; ASK &amp; QUICK &amp; RING --> MSG
    STEER &amp; ASK &amp; ENG --> ROOM
    EVAL --> ROOM &amp; KPR
    RING --> SUP
    STOP --> SESS &amp; SUP
    MSG --> KPR --> SESS
    SUP -. "deadline / base-gone surfaced" .-> CLOSE --> SESS
```

Park, its stop and its retry (close spec `[ap:8A9S5O]` rev 14). Active is `close_requested_at IS NULL AND parked_reason IS NULL`; logical-open adds `parked_reason = 'idle'`; everyday is closed for routing while its flag stays unset until the existing terminal-close path (the History sweep, seal, or an explicit purge) sets it. Purge still requires the flag.

```mermaid
flowchart LR
    ACTIVE["Room.active_sessions"] -->|"new idle candidates"| PARKJOB["job:oc-park"]
    PARKED["Room.parked_sessions(reason='idle')"] -->|"committed g alive or undrained"| PARKJOB
    PARKJOB -->|"bound idle-turn proof"| PARK["sessions.park (sole park writer)"]
    PARKJOB -->|"existing attested stop retry; no park rewrite or flag clear"| STOP["oc_seat._stop_session_engine"]
    EVERYDAY["five everyday doors"] --> PARK --> STOP
    STOP --> EXIT["Native.exited"] --> DRAIN["record_drained only"]
    PARK -->|"reason=idle; exact engine idle proof"| MAIL["idle remains logically open and recoverable"]
    PARK -->|"reason=everyday; retire heads + after_recipient_close"| CLOSED["Mail/routing closed; flag still unset"]
    PARK -. "everyday only, after the park columns change" .-> X22["X22 · everyday park · sole filler F5<br/>deadline_id/base_gone_id retired + Deadlines.after_recipient_close<br/>no History purge-pending; a repeat retires nothing"]
```

## 2.1 Lead done-close notice and Room shows order (published pin `55a57f2e6`)

Read on `origin/main` `55a57f2e6`. This is the current split, not a proposed repair. The park writer and X22 above are on this pin; X22 retires the supervision `base-gone:` ring only.

A held lead's `sessions.stop(kind='done')` writes `covered_seq`, `stop_kind='done'`, `stopped_at`, and `stop_note`, then `programs.stance='done'` with `stance_by` that lead, and inserts `stop-done:<program>:<lead>:<passed_seq>` (`kind='notice'`, `to='role:inbox'`). F6 X14 paces that notice to the next `role:inbox` tick (`config/seat_roles.toml`, 300s) because it is not a ring. A closing stop (`--close`, or `--done` with `close_on_done=1`) then parks `everyday` unless quick auto-seal already sealed. The flag stays unset.

`sessions.seat` arms one program-seat ring for a Claude or Neon holder: key `gone:<program seat>:<holder>`, wake `gone:<holder>`, `to='role:inbox'`, body `<holder> (<seat>) process gone`. OpenCode gets no such ring. `programs._seal_attested` returns a waiting ring of that key as `sealed`. Everyday park does not. `messages.evaluate_wake` then finds the still-waiting ring due at once (`rang_on='closed'`) because `sessions.row_is_closed` is true. Rings skip the inbox pace, so inbox receives that ring before `stop-done`. A death with no stop leaves the ring waiting; `evaluate_wake` then fires `rang_on='gone'` from I-9. Idle park does not fire it.

`Room._session_shows` returns `gone` when I-9 process state is `gone`, before `stop_kind`, `parked_reason`, or the close flag. `Room._program_shows` copies that lead `shows` before `programs.stance`. An open full program whose lead done-close has exited therefore shows `gone` on both views while `stance` is `done`.

```mermaid
flowchart TB
    DONE["sessions.stop kind=done and closing<br/>full program; quick auto-seal skipped"] --> REC["records stop_kind=done, stopped_at, stop_note, covered_seq"]
    REC --> STANCE["programs.stance=done, stance_by=lead"]
    STANCE --> NOTICE["stop-done notice to role:inbox<br/>X14 wake at: next 300s tick"]
    NOTICE --> PARK["everyday park; flag unset"]
    PARK --> X22["X22 retires base-gone only"]
    X22 --> RING["gone:program:P:lead stays waiting"]
    RING --> EVAL["evaluate_wake: row_is_closed -> rang_on closed, unpaced"]
    EVAL --> TWO["inbox gets the ring now and stop-done at the tick"]
    PARK --> SHOWS["Room._session_shows: process gone -> gone"]
    SHOWS --> PROG["Room._program_shows copies gone before stance"]
    DIE["process gone, no stop, row not closed"] --> REAL["same ring stays waiting; evaluate_wake rang_on gone; shows stays gone"]
```

## 3. Core session facts & honest engine differences (`a5ee68ab0`)

| Fact | Claude Code | Antigravity (Neon) | OpenCode |
|---|---|---|---|
| **OS process witness (`I-9`)** | `pid`, `pid_start`, `boot_id` verified via `/proc` & pidfd | `pid`, `pid_start`, `boot_id` + `run_scope` in `engine-room.slice` | None (`process = 'not known'`; server-owned `ses_` row) |
| **Native delivery** | `steer` at the next pause; explicit `queue` uses native later priority | `steer` uses overlapping ACP prompts; explicit `queue` waits in Mail for outstanding replies | `steer` at the next step; explicit `queue` at the next turn |
| **Stuck-session surfacing (`O22`)** | Initial deadline ring (`F5 X1/X2`) + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` + `gone:` wake on death | Initial deadline ring + `oc.sh checkin` |
| **Interrupt (`oc-tripwire` / App)** | `Host.interrupt_all` / `controls.interrupt` | Honest `not_available` (Cut 6 `[ap:CDRNX9]`: no fabricated interrupt) | `oc_client.oc_interrupt` (`/api/session/:id/abort`) |
| **Neon account switch** | N/A (`engine.login` + `Host.use_account`) | `oc_neon_switch.py` + `engine.neon_gate` singleton (`id=1`) | `oc_chatgpt_accounts.py` |

**Committed-close or parked Neon error-reply fence (`sessions.record_output`, `[ap:AOSNVP]` Item 2):** Inside the existing R32-1 two-case generation/spool CAS transaction, `record_output` reads both `close_requested_at` and `parked_reason` before applying `neon_replies`. When **the flag is set or any park is recorded** (`close_requested_at IS NOT NULL OR parked_reason IS NOT NULL`, including idle) and `reply_error is not None`, valid `read_offset` and `context_*` progress still commits. Reply updates retain the exact `native_id`, `generation` and `passed_to` fences and add `AND state != 'passed'`: settled `passed` rows keep any earlier error untouched, while `passing` dead-claimer settlement and `not known` reply display remain possible. No `neon-reply-error:` notice is emitted. Only active-row error replies (flag unset and `parked_reason IS NULL`) delegate to `messages.emit_turn_failure_notice`; normal replies (`reply_error is None`) retain their existing update path even on flagged or parked rows. This local reply fence is broader than the emitter's `sessions.row_is_closed` fence below: the emitter suppresses flagged or everyday-parked subjects, not idle alone. *(Tolerated: an unobserved `live_replacement=True` old-generation error on an active row remains outside this fence.)*

## 4. Unified 3-runtime failure-supervisor seam (`[ap:OTCZEW]` rev 4 Split B)

```mermaid
flowchart LR
    subgraph ENGINES["Three Native Failure Producers (Committed-Close Fenced · Built Split B)"]
        OC_E["OpenCode<br/>plugins/turn-failure-notice.ts (volatile Bus, immediate best-effort)<br/>session.execution.failed (evt_...)<br/>-> oc.sh room report-turn-failure (O21 I-3)<br/>-> sessions.report_native_turn_failure"]
        NEON_E["Antigravity / Neon<br/>claude_headless/antigravity.py<br/>ACP prompt reply error<br/>-> sessions.record_output"]
        CL_E["Claude Code<br/>claude_headless/host.py<br/>rate_limit_event -> F1 login/fillers.py::x13_hook<br/>(claude-refusal:<sid>:<gen>:<off>:<target>, close-fenced)<br/>(Split C durable stdout.bin result.is_error remains excluded / capture-gated)"]
    end

    subgraph CORE["Single Routing & Notice Authority (engine/state/messages.py · 3 Built Callers -> 1 Emitter)"]
        ROUTER["resolve_sender_notice_target + resolve_supervisor_targets + emit_turn_failure_notice<br/>0. same-tx emitter fence: absent row or sessions.row_is_closed -> []<br/>(flag set or everyday park; idle alone does not suppress)<br/>Neon record_output separately fences error replies on any park or flag (§3)<br/>1. role:primary -> [] (human boundary, zero self-loop)<br/>2. standing seat/role -> role:primary (unconditional)<br/>3. coupled message_row ONLY (Neon) -> carry_of chain waiting covered: rings (non-superseded; absent/closed waiters normalized)<br/>4. birth cols: desk-run -> role:desk (uncond.) · desk-explain/grill/manager_* -> role:primary<br/>   conductor -> role:inbox (uncond.) · workers/helpers -> sessions.parent -> resolve_sender_notice_target -> open program:P -> role:primary<br/>5. self-address dropped · zero emit-time down-seat probe · zero uncoupled messages scan · zero deadlines import"]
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
- **R1 & Range 2B (`engine/msg/store.py`):** Inside `Mail.step` Step 2 `_return_one`, after returning a waiting non-warm `steer`/`ask`/`answer`/`carry` as `session_closed`, delegate sender resolution to `state_messages.resolve_sender_notice_target(cur_tx, sender, exclude_to=fresh['to'], fallback_if_excluded=None)`, check waiting non-superseded `covered:` rings via `idx_messages_carry_of` + `idx_messages_to_state_id` across the full `carry_of` chain for `[target]` plus `sender_row['id']` strictly when the sender is open and currently holds `target`, and otherwise insert atomic keyed `session-closed:<mid>:<target>` via public `state_messages.notice`. Beside direct returns, for due non-superseded non-warm `steer`/`ask`/`answer`/`carry` rows waiting on open `program:[ap:P]` seats (excluding standing seats) where `inspect_recipient` reports `holder_closed` or `no_holder` and either `holder.close_requested_at >= row.created_at` or the sender is closed/non-session, Step 2 resolves the destination via `resolve_sender_notice_target(..., exclude_to=row['to'], fallback_if_excluded='role:primary')`, prechecks `program-blocked:<mid>:<holder_token>:<target>` via `UNIQUE idx_messages_key` in the read snapshot (zero repeat write transactions once emitted), revalidates inside `Store.write('state')`, and inserts the notice while leaving the original waiting program message untouched for automatic delivery after successor startup.
- **R3 (`oc_seat_posture.py`, `oc_seat.py`, `oc_quick.py`):** `concurrent_neon_allowed: bool = True` is separate from background `neon_allowed` (`neon_forbidden_for_background` wins over `concurrent_neon_worker_requires_opt_in`) across all candidate and explicit-model paths. `oc_quick` adds `--allow-concurrent-neon`, checks explicit Neon and `background_seat_policy` strictly above `check_runtimes`, keeps `--dry-run --route fork` truthful (checking supplied `store`/`room` or deferring zero-I/O with `deferred_no_store_in_dry_run` when absent), and runs pre-birth fork-base admission or single `oc_seat._choose_seat_with_effects` before `create_home`/`birth_program`, handing `initial_choice` once into `_walk_choose_seat_and_start` with shared `seen_passed`/`sent_meter_keys`. *(Tolerated: residual post-birth walk exhaustion on movable runtime refusals; unused `--allow-concurrent-neon` on `--full`/`--route scouted`; natural non-ring `covered:` wakes in rolled-back stop; synchronous `oc.sh ask --wait` Turn-2 refusal with strictly read-only `oc_ask.py`.)*
- **CLI visibility & obligation/correlation convergence (`oc_card.py`, `oc_steer.py`, `oc_ask.py`, `oc_room.py`, `oc_engage.py`):** `oc_card` surfaces `waiting_mail_pending` structured IDs, kinds, addresses, and non-closing remedy without swallowing genuine errors; `oc_steer`, `oc_ask`, `oc_room._mail_answer`, and `oc_room._mail_send` all read `Room.recipient_disposition(..., delivery=row['delivery'], live=True)` via `format_delivery_disposition` (reporting `holder_closed`, `no_holder`, `program_sealed`, `target_closed`, explicit-queue `neon_prompt_open` turn-boundary holds, and `not known`/`passing` holds without false holds on ordinary steering, plus advisory-only program-holder context notes); `oc_engage` uses `Room.recipient_disposition(delivery='steer')` + `oc_claude.evaluate_context_guard` so closed OpenCode Conductors never appear live; `oc_room` adds `mail obligation M-<n>`, `mail asks --unanswered`, and stored `reply_to` display in `_format_mail_row`; `compose_delivered_text` appends stored `reply_to` correlation on `kind='answer'` and carried answers.
