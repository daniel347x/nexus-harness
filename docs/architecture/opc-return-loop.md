# The return loop: Mail (`I-5`), `oc.sh steer`/`ask`/`ring`, `oc.sh engine` (`M2`/`M3`), standing (`O1`), Desk intake, and `fork_return`

**Beacon tags:** `opc-mail`, `opc-away`, `opc-engine`, `opc-basic`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Desk flow](opc-desk.md) (`opc-desk-delivery`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Updated with Keeper flood guard (`[ap:0PMKJE]` rev 2, Dan M-30413, `operations.flood_holds` step 3 / v3, floors 1/1) over `origin/main` `7aa379de2`, preserving Range 2A/2B (`[ap:TDTYRZ]` rev 4), `M2`/`M3`/`O1`/`O5`, Wave 30 Unit 4 Chain 1 cuts, `[ap:SDBV8V]` `38d5b2e59` next-pause delivery, and the run-on safeguard.
**Away seam After (`[ap:KAP9LR]` rev 1):** Built over Before `978a31df3` and carrier integration `d2f3e6e7c` (`[ap:H4SQYT]` rev 2). `ManagerAway.retry_catch_up(operation, expected_revision)` appends an attested retry revision on the existing carrier while the report is absent; `Room.manager_away` projects `revision`, `control_id`, `control_sender` and `control_created_at`. The immutable descriptor and shared passed transition are unchanged. Product report production and user controls remain separate work; publication follows the Floor-13 carrier.
**Completion wake:** `[ap:XDW0MR]` rev 3 uses the existing Core pass, coverage and Part C administrative-close facts; waiting retains the one ring, with the selected-input predicate below.
**F1 deliverability convergence (`[ap:DDYLG4]` rev 3, LOCK `[ap:GJKLY3]`):** F1's one-input-per-generation hold (`X3`, `X4(phase="send")`, `X15`) is deleted whole while `HELD_TO_SUBSCRIPTION_ROOM_ROWS = {"RESEARCH.explain"}` stays for `X1` admission. `inspect_recipient` is the sole deliverability owner shared by `Room.recipient_disposition` (including `oc_engage` Conductor + workers), `check_claim_predicates`, `Mail.step`, and `pass_one` (sole remaining `X3` hook is F5 `x3_claim` O22 deadlines); `oc_engine pass-one` logs `reason`/`refused_why`/`returned_why` and `detail`. No polling or timer is added (existing 5s `Keeper.run` and 60s `oc-session-recover.timer` stay).

All message passing, worker-return wakes, timers, standing-seat check-ins, and Conductor handoffs run through **one** table (`state.messages`), **one** send/loop path (`Mail.send` + `Mail.step`, with `MailWorker.pass_one` / `settle_one` units and in-loop dead-claim settlement), **one** wake verb (`oc.sh ring`), and **one** page-blind Conductor dispatch step (`oc.sh step`). Switchboard, legacy bookkeeping, G-U10-12 automatic PAGE/COMMITMENT starts (`[ap:U2PV19]`), and Dan's Cuts 1/2/3/5/7 (`[ap:CDRNX9]`) are removed; the `fork_return` lane, Dan's 5-minute Desk intake flow, and the rebuilt run-on safeguard (`plugins/runon-safeguard.ts`, `runon_detector.py`, `oc_runon_alert.py`, `config/runon-vocabulary.json`) stay intact.

## 1. End-to-end Mail loop, `M1`–`M3` clients, `O1` standing, `O5` relay, and 5-minute Desk intake

```mermaid
flowchart TB
    subgraph PROD["Producers · I-3 Attested Callers & Landed M1 / M2 / C3 / O1 / O5 CLIs"]
        STEER["scripts/oc_steer.py (M2 · Range 2A)<br/>--manager | --sid | --socket | --queue | --record | --about | --key<br/>Room.recipient_disposition + advisory program G7 · --wait/--max/--deliver-wait<br/>manager_admission (X-8) · ZERO duplicate visibility helper or fallback-program"]
        ASK["scripts/oc_ask.py (Range 2A)<br/>Mail.send(kind='ask') · steer default, explicit --queue<br/>Room.recipient_disposition + advisory program G7 · --wait/--wait-on -> Room.active_answer_for<br/>oc.sh room answer M-<n> --file F (with Room.recipient_disposition)"]
        RING["scripts/oc_ring.py (M1 · I-10 & F5)<br/>oc.sh ring --on M-<n> (wake='covered:<n>') · --at <time> (wake='at:<canonical>')<br/>oc.sh checkin [--until T] -> Deadlines.checkin ('state','supervision')"]
        STEP["scripts/oc_step.py + conductor_loads.py (C3) · scripts/oc_relay.py (O5)<br/>oc.sh step [ap:P] --return [ap:R] --jobs-file F (page-blind keyed dispatch)<br/>oc.sh relay start | step | wait (ring-and-exit) | status | cancel"]
        INB["scripts/oc_inbox_agent.py (M1) · scripts/oc_standing.py (O1)<br/>inbox_agent: status | beat | show | queue | log | relay (Desk.record_inbox_relay)<br/>standing (6 kept verbs): holder | hand-over | recover | stop | wait-on | check-in"]
        RUNON["Kept Run-On Safeguard (NOT cut [ap:CDRNX9] · O21)<br/>plugins/runon-safeguard.ts + runon_detector.py + config/runon-vocabulary.json<br/>-> scripts/oc_runon_alert.py (M2: validate repair_status, admit declared writers, notify)"]
        STOP["Worker Stop & Return (Unit 5 oc_card.py)<br/>card --waiting keeps the launch ring armed<br/>later non-waiting outcome cover releases it once with --note<br/>covered:M1 ring -> waiting Conductor / fork_return lane"]
    end

    subgraph MAIL["Core Mail Engine · engine/msg/{vocab,store,worker,away,flood}.py + oc_engine.py (M3)"]
        SEND["Mail.send (I-5 · Store.write('state'))<br/>public kinds: steer | ask | answer | ring | notice · kind='answer' -> messages.resolve_answer_target (recorded sessions.seat when seated, else sender)<br/>deliveries: steer | queue · existing wakes and F4/F6 gates<br/>emergency=True -> send_message -> emergency_key after attestation"]
        AWAY["ManagerAway.set_hold · begin_catch_up · retry_catch_up · insert_report<br/>explicit attested acts (explicit door for app: callers) -> state.messages sole INSERT<br/>kind away controls and descriptors; notice catch-up report"]
        FLOOD_N["FloodGuard (scripts/engine/msg/flood.py · §3b)<br/>operations.flood_holds (v3, floors 1/1) · reconcile · O(1) delivery_hold<br/>is_flood_exempt + co-located waiting_exempt_rows · active_hold_summary · release"]
        TBL[("engine.sqlite3 · state.messages (state v17)<br/>states: waiting | passing | passed | not known | returned<br/>idx_messages_to_wake_id · post-COMMIT 0-byte state.wake")]
        LOOP["scripts/oc_engine.py (M3 · oc-engine.service · Type=notify WatchdogSec=3600 [ap:GFLHZS] · Range 2B)<br/>run | pass | pass-one | settle-one | stop-pass | stopped | alert | status | capture | daily<br/>Step 2a: superseded &amp; purged session_deleted returns · Step 2b: fail-closed FloodGuard.reconcile<br/>Step 2c: program-blocked: notices (skipping flood-held targets) · Step 3: waiting_exempt_rows when held<br/>checks read_halt_lock + F8 X21 while halted -> spawns per-claim unit"]
        DUTIES["M3 Scheduled Units & Windows Duties (engine/windows_duties.py + config/windows_watch.toml)<br/>oc-lifecycle (pause, lifecycle run: reconciliation, standing replacement, unseated Desk cutoff and inactivity) · oc-infra-watch (run, [[units]] registry)<br/>oc-access-heal (run, Tailscale fail-closed empty_serve_status_output) ·<br/>oc-workflowy-tab (run) · oc-windows-watch (run) · oc-standing-recover & oc-check-in (O1)"]
        WORK["MailWorker (scripts/engine/msg/worker.py)<br/>claim: away_internal first · existing recipient/native gates · wake · ManagerAway · FloodGuard.delivery_hold · FIFO<br/>inspect_recipient + format_delivery_disposition (incl. flood_held / flood_global_stop) are the sole recipient owner (no F1 X3 contradiction)<br/>pass_one (sole X3 hook: F5 x3_claim; oc_engine pass-one logs reason/detail) · settle_one · shared _record_passed (§2)"]
    end

    subgraph CONS["Recipients & Kept Lanes"]
        COND["program:[ap:P] Conductor & Kept fork_return Lane<br/>receives covered:M1 / gone: rings & steers<br/>(G-U10-12 auto PAGE/COMMITMENT starts cut [ap:U2PV19])"]
        DESK["5-Minute Desk Intake (config/seat_roles.toml period_s=300)<br/>role:inbox -> role:desk (dispatcher -> fresh desk-run) -> role:primary<br/>(opc-desk.md)"]
        ROOM["Room (I-4 · 134 public methods · Range 2A + Flood Guard)<br/>Room.recipient_disposition (+ flood_hold) · Room.flood_status · Room.ask_obligation (Priority 1-7) · _resolve_answer_chain<br/>Room.message · Room.messages · Room.active_answer_for · Room.answers_for · Room.rings · open_state_watch<br/>oc.sh room flood status|drop|release · mail obligation M-<n> · mail asks --unanswered · _format_mail_row stored reply_to"]
    end

    STEER --> SEND
    ASK --> SEND
    RING --> SEND
    STEP --> SEND
    INB --> SEND
    RUNON --> SEND
    STOP --> SEND
    DUTIES --> SEND
    SEND --> TBL --> LOOP
    AWAY --> TBL
    FLOOD_N --> LOOP
    FLOOD_N --> WORK
    FLOOD_N --> ROOM
    LOOP -->|"claim or OpenCode settle unit"| WORK
    LOOP -->|"in-loop dead-claim outcome (§2)"| TBL
    WORK --> COND
    WORK --> DESK
    TBL --> ROOM
```

`oc.sh steer --record`, a recorded `oc.sh ask` and `inbox_agent log --publish` take the captured page's handle only from the acknowledged reply's `detail.ap_id` through `oc_common.captured_ap`; `messages.record` is that handle, a reply without `success: true` and `detail.ap_id` refuses before `Mail.send`, and `oc.sh steer --record` freezes that page at send time only for non-ask sends (`steer`, `notice`) while leaving `--asks --record` unfrozen (matching `oc.sh ask`) so `oc_room._mail_answer` → `_append_answer_display` appends initial and revised/superseding answers cleanly (`[ap:MTAN2E]` rev 2, lock `[ap:30EQI7]`).

```mermaid
flowchart LR
    STEER["oc_steer._run_impl(--record)"] --> SEND["Mail.send(kind=steer|notice|ask, record=record_ap)"]
    SEND --> DEDUP{"created?"}
    DEDUP -->|"false"| ORPH["log deduplicated orphan; never freeze"]
    DEDUP -->|"true & kind != 'ask'"| FRZ["loud node.freeze(basis='steer', basis_ref='M-<id>')<br/>EXIT_FREEZE_FAILED=6 on refusal"]
    DEDUP -->|"true & kind == 'ask'"| OPEN["leave record_ap unfrozen (same as oc.sh ask)"]
    OPEN --> ANS["oc_room._mail_answer -> _append_answer_display<br/>node.append_note '## Answer (M-<id>)' (initial & revised/superseding)<br/>zero target_frozen / zero answer-time freeze"]
```

### Covered-input wake predicate

```mermaid
flowchart TD
    R["Existing covered:M ring in state.messages"] --> E["evaluate_wake: resolve root and newest carry"]
    E --> T{"Selected target returned?"}
    T -->|yes| RET["Due: returned"]
    T -->|no| C{"Passed target covered, with non-waiting stop?"}
    C -->|yes| COV["Due: covered:kind"]
    C -->|no| P{"Room.purge records purged?"}
    P -->|yes| DEL["Due: deleted"]
    P -->|no| A{"Existing current-generation ended_by_act fact?"}
    A -->|yes| X{"explicit_closed is 1 AND selected target has a recorded pass to this session?"}
    X -->|yes| CLS["Due: closed"]
    X -->|no| HOLD["Keep the ring waiting"]
    A -->|no| G{"Qualifying Claude or Neon I-9 gone?"}
    G -->|yes| GONE["Due: gone, with existing detail"]
    G -->|no| HOLD
    RET & COV & DEL & CLS & GONE --> W["Existing Mail claim and passed transition"]
    W --> N["Existing delivery annotation; covering wakes carry current stop_note"]
```

The close guard reads the same selected target as coverage: `state='passed'`, `passed_to == session.id` and non-NULL `passed_seq`. Those are Mail's existing delivery facts, not completion. A warm resume's waiting or passing input cannot reuse the previous run's close. Time and separate `gone:` wakes, recipient gates and Mail ownership are unchanged. No second completion sender is needed.

## 2. Dead-claim outcomes through one passed transition

`Mail.step` Step 1 reads `passing` rows and the target's recorded engine, then checks the **claim process** through `I-9`; this is not a recipient-turn verdict. In-loop outcomes revalidate the claim witness, state and mark in independent `Store.write('state')` transactions. A lost CAS changes nothing.

```mermaid
flowchart TB
    SCAN["Mail.step Step 1: passing rows"] --> PROC{"I-9 claim process"}
    PROC -->|"alive or not known"| KEEP["Leave passing unchanged"]
    PROC -->|"gone"| MARK{"marked_at is set?"}
    MARK -->|"no"| UNMARK["In-loop _settle_unmarked<br/>clear claim, target, generation, native_id, rang_on and mark"]
    UNMARK -->|"target program sealed"| RETURNED["returned / sealed"]
    UNMARK -->|"otherwise"| WAIT["waiting"]
    MARK -->|"yes"| ENGINE{"Recorded target engine"}
    ENGINE -->|"Claude"| UNKNOWN["not known + keyed engine notice to role:primary<br/>key emergency:engine:not-known:… when the row's root is emergency: or catch-up:"]
    ENGINE -->|"Neon / antigravity"| NEON{"In-loop _settle_neon<br/>replied_at IS NOT NULL?"}
    NEON -->|"no"| UNKNOWN
    NEON -->|"yes, including an error reply"| REC
    ENGINE -->|"OpenCode; halt lock absent"| UNIT["oc-settle unit -> MailWorker.settle_one<br/>recheck dead marked claim; read native inbox"]
    ENGINE -->|"OpenCode; halted or lock unreadable"| KEEP
    ENGINE -->|"missing or other engine"| KEEP
    UNIT --> EXACT{"Exact native_id match?"}
    EXACT -->|"yes"| REC
    EXACT -->|"no"| UNKNOWN
    LIVE["pass_one outcome: adapter written"] --> REC
    REC["msg.worker._record_passed: the one passed transition<br/>under the caller's witness CAS"] --> BATCH{"root key catch-up:&lt;op&gt;[:dan]<br/>and passed_to holds role:primary?"}
    BATCH -->|"yes"| BLOCK["ManagerAway.batch_outcome_rows: the record's waiting members, then aliases; none for his report<br/>each: passed, passed_to, passed_at, next passed_seq<br/>the message itself passed last, highest passed_seq<br/>ManagerAway.complete: a control still catching_up on op -> not_holding"]
    BATCH -->|"no"| ONE["passed, passed_at, next passed_seq"]
    BLOCK --> CARRY["Same transaction: _maybe_carry_on_holder_change"]
    ONE --> CARRY
```

The three evidence adapters now call **one** `msg.worker._record_passed` inside their existing outcome transactions:

| Caller | Evidence for `passed` | CAS retained by the caller |
|---|---|---|
| `engine.msg.worker.pass_one` | Adapter outcome `written` | `passing` plus its own claim witness |
| `engine.msg.worker.settle_one` | Dead marked OpenCode claim and exact native inbox ID | Dead claim witness and non-null mark |
| `Mail.step._settle_neon` in `engine/msg/store.py` | Dead marked Neon claim with recorded `replied_at`, including errors | Dead claim witness, non-null mark and recorded reply |

`_record_passed` reads the witness CAS before any member write, assigns each passed row its one per-recipient sequence, and runs the existing holder-change carry. Dan's report (`catch-up:<op>:dan`) passes with no member and ends the hold. A catch-up record message (`catch-up:<op>`) to the current primary passes its waiting members in descriptor order, then aliases in id order, then the record message last, and completes any matching catching_up control. All effects share the existing `BEGIN IMMEDIATE` transaction; a failure rolls them all back. No native witness or generation is copied to members or aliases, and no passed sequence is rewritten.

A recorded Neon reply may be successful or erroneous: this settlement still checks `replied_at`, not `reply_error`. Passed delivery, native reply, coverage and semantic answering remain separate facts. OpenCode settlement alone calls the native inbox; `Mail.step` makes no engine/host calls.

## 3. Hold Manager Mail

```mermaid
flowchart TB
    ACT["Explicit acts: role:primary holder, or attested unit act away_control<br/>ManagerAway.set_hold (any mode but holding) · begin_catch_up(op, before=) · retry_catch_up(op, expected_revision) · insert_dan_report · insert_report<br/>explicit caller-set door forwarded for app: callers (None for non-App); F4 X14 validates &amp; writes messages.door"] --> INS["state.messages._insert_message_impl (sole INSERT)<br/>reserved families away: · away-batch: · catch-up: · emergency:"]
    SEND["Mail.send(…, emergency=True)<br/>send_message -> emergency_key after attestation, wake now"] --> INS
    INS --> CTRL[("kind='away' control away:&lt;n&gt;<br/>supersedes chain; current = not superseded<br/>the mode says only whether ordinary Mail is held<br/>a Retry repeats the current mode and adds retry=op")]
    INS --> DESC[("kind='away' descriptor away-batch:&lt;op&gt;<br/>through + members[]; waiting, permanent")]
    INS --> REP[("notice catch-up:&lt;op&gt;:dan = Dan's report, no ref, no members<br/>notice catch-up:&lt;op&gt; = one line, ref = record AP, carries the batch")]
    CTRL --> HOLD["ManagerAway.delivery_hold(tx, row)<br/>not current-primary · holder's seat_input · emergency:/catch-up: root -> none<br/>member or carry:&lt;id&gt; alias -> batch_alias_pending<br/>holding or catching_up -> away_held"]
    DESC --> HOLD
    HOLD --> CLAIM["check_claim_predicates<br/>kind away -> away_internal · existing gates · evaluate_wake<br/>hold -> manager_away / batch_alias_pending<br/>FIFO skips kind away and every held row, for every candidate"]
    HOLD --> RECOV["due_waiting_messages(exclude_away_held) &lt;- sessions.recovery_work"]
    HOLD --> ROOM["Room.manager_away (+ revision, control_id, control_sender, control_created_at, record)<br/>Room.manager_away_batch"]
    REP --> CLAIM
    CLAIM --> PASS["pass_one -> _record_passed (§2)"]
    DESC --> PASS
    DESC & CTRL & REP --> PEND["ManagerAway.pending_record<br/>descriptor without its catch-up:&lt;op&gt; message, in any mode<br/>newest Release or Retry first"]
    PEND --> KEEP["Keeper.run_pass after Mail, outside SQLite<br/>pending release + actual unit<br/>failed unit: exact chunk-0 M1 of its revision only"]
    PEND --> ROOM
    KEEP -->|"loaded inactive; or stable failed with exact M1 not_found"| UNIT["oc-catch-up.service · on_demand_job · no timer<br/>systemd transient retry: exit 1 / 300 s<br/>terminal PARTIAL: exit 2 / explicit revision Retry"]
    UNIT --> PACK["oc_away.run: Room descriptor + stable original rows<br/>canonical JSON + SHA-256 · whole-message 96 KiB chunks<br/>mutable outcomes and bypasses in separate manifests"]
    PACK --> DANW["Dan's writer, one per revision, started first<br/>none once catch-up:&lt;op&gt;:dan exists<br/>hold-manager-writer:operation:revision:dan:m1<br/>quick-opus56-xhigh, then quick-neon-xhigh · never GPT<br/>agents/prompts/catch_up_dan.md · atomic report.md + covering done stop"]
    PACK --> WR["Record writers, one per chunk, all started in part order before waiting<br/>hold-manager-writer:operation:revision:chunk:m1<br/>waited in part order, after his half; atomic digest + covering done stop"]
    TALK["Room.seat(role:primary) + Room.seat_by_number(N-1)<br/>oc_claude_view.conversation: one decoder per engine<br/>user + assistant prose with times · unreadable = labelled unavailable"] --> DANW
    WR & DANW --> INPUT["Armed Room watch, then off-snapshot public per-input read<br/>newest input = keyed M1 / continuation, then its exact carry:&lt;id&gt; chain<br/>OpenCode: Room.opencode_input_turn · Neon: Room.neon_input_turn · Claude: Room.claude_input_turn<br/>turn_open / in_inbox wait · first ended turn: one ordinary continuation<br/>record writer: not_known exits 1, ended continuation = terminal PARTIAL<br/>Dan's writer: either one = his half missing, the record goes on"]
    INPUT --> WR & DANW
    DANW -->|"verified report.md, or the exact reason it is missing"| MSG["First message, at once: his report, or the line that it is missing<br/>record follows · count of arrivals since release · one line for the Manager"]
    MSG -->|"ManagerAway.insert_dan_report only"| REP
    WR -->|"all chunks verified; stable packet rebuilt before capture"| HOME["Room.seat(role:primary) -> Room.session(holder, live=False).socket<br/>read now · missing/unresolvable = terminal PARTIAL exit 2"]
    HOME --> CAP["Immutable report AP under current primary holder's declared socket<br/>capture error incl frozen_target = exit 2 · no fallback<br/>complete manifest + verbatim packet + live inputs<br/>exact NEXUS note readback and hash"]
    CAP -->|"second stable rebuild before insertion; ManagerAway.insert_report only"| REP
```

The release fences `MAX(messages.id)` (or `before - 1` when an App Send releases, leaving that Send out of the batch) and records only due, non-superseded, away-held rows in one immutable descriptor. Future wakes remain intact; arrivals after release wait until Dan's report has passed, then use ordinary Mail with no next batch, while the held members wait for the record's message. His first message says how many arrivals follow it. Member aliases use the existing deterministic `carry:<id>` chain and wait for the record carry. Exact former-primary addresses are never rewritten.

Every `kind='away'` body is durable control or membership state, not delivered content: `drop_body` and `Room.droppable_bodies` exclude it even after withdrawal or supersession. `mark_restored` excludes away records from its uncertainty snapshot, so waiting internal rows stay waiting and receive no `restored:` notice. This is the owner clarification in [ap:7KTLPM]; ordinary Mail retention and restore treatment are unchanged.

`state.messages.emergency_key(sender, caller_key)` is the one canonical builder, including for dedupe prechecks ([ap:AMHI6K]). Emergency declaration bypasses only the away hold, never recipient, native, halt or wake gates. An uncertain bypass message gets an engine-minted emergency notice; an active catch-up message (`catch-up:<op>` or `catch-up:<op>:dan`) can be resent through existing uncertainty resolution but cannot be dropped while its operation is catching up or while any member or alias of its release still waits.

`retry_catch_up` admits the existing primary or attested `away_control` actor, then checks the release descriptor, absent record message and expected revision in one state transaction (regardless of current mode). It appends `away:<rev+1>` repeating the current control's mode, operation and `away_since` with `retry=<operation>`, without changing the release population. Once the record message exists, Mail owns delivery and uncertainty resolution; `_record_passed` completes any matching catching_up control. All five public `ManagerAway` acts (`set_hold`, `begin_catch_up`, `retry_catch_up`, `insert_dan_report`, `insert_report`) accept explicit keyword-only `door` for attested `app:` callers (`None` for non-App callers and engine-internal `complete`) and pass it to `state.messages.insert_message`, leaving F4 X14 (`x14_record_door_and_provenance`) as the sole door validator and writer (`[ap:E76DXE]`).

`oc_away.status` is the shared App/CLI adapter: shared away facts remain unchanged, while unit, writer Mail/session/public-input-turn and report diagnostics remain separately labelled. `oc_away.retry` invokes the existing expected-revision CAS act, preserving its accepted control separately from the later status read. Keeper does not call this rich adapter or scan writer history.

Explicit CLI and Inbox emergency choices use the canonical sender-key mint before capture or custody insertion. Tripwire trip/recovery, the engine alert, actual OOM incidents and required run-on alerts declare emergencies. Generic `UnitNotices.final_failure` remains ordinary held Mail. Every existing purge, generation, native and halt gate remains.

No presence, browser-local state, second delivery owner or raw-backlog fallback is introduced. The published actual-door carrier from [ap:E76DXE] is consumed explicitly by `oc_away.retry(door=...)` and the existing ManagerAway acts. App route integration and activation remain separate. The existing Mail outcome alone settles the originals and completes the control.

## 3b. Keeper flood guard (`[ap:0PMKJE]` rev 2 · `operations.flood_holds` v3, floors 1/1)

```mermaid
flowchart TB
    subgraph FLOOD["Keeper Flood Guard · scripts/engine/msg/flood.py + operations.flood_holds (v3, floors 1/1)"]
        REC["Mail.step Step 2b: FloodGuard.reconcile(store, now)<br/>if global:* held -> O(1) return · else precheck: GROUP BY to HAVING COUNT(*) >= 50<br/>(healthy pass: 0 rows -> 0 Python checks, 0 writes · zero evaluate_wake)<br/>count: waiting & kind!='away' & id>eff_rel & !is_flood_exempt & (primary: !ManagerAway)<br/>fail-closed on error (errors -> withhold WATCHDOG, pick 0)"]
        L2{"distinct flooded recipients >= 5?<br/>(checked BEFORE Level 1)"}
        L1{"any unheld recipient >= 50<br/>eligible waiting rows?"}
        TX2["Store.write(('operations','state')) revalidate + commit:<br/>flood_holds('global:*', state='held', episode+=1)<br/>+ ONE emergency:engine:flood-stop:<E> (_FLOOD_STOP_MINT) to role:primary<br/>0 Level 1 notices · 0 program-blocked notices"]
        TX1["Store.write(('operations','state')) revalidate + commit:<br/>flood_holds(target, state='held', episode+=1)<br/>+ ONE flood-hold:<target>:<E> (_FLOOD_HOLD_MINT) to role:primary"]
        FH[("operations.flood_holds (step 3, v3, floors 1/1)<br/>PK target ('global:*' | canonical to) · idx_flood_holds_state_target(state, target)<br/>state (held|clear) · episode · held_at · trigger_count · notice_message_id<br/>released_through · released_at · released_by (durable until release)")]
        HOLD["FloodGuard.delivery_hold(tx, row) — O(1) sole hold reader<br/>1. global:* held -> none if is_flood_exempt(global_only=True) else flood_global_stop<br/>2. target held -> none if is_flood_exempt(global_only=False) else flood_recipient_held<br/>3. else -> none (zero messages scan, zero pre-latch fence)"]
        EXEMPT["FloodGuard.waiting_exempt_rows(tx, to?, before_id?, global_only)<br/>co-located beside is_flood_exempt · existing B-tree indexes only<br/>post-filtered through is_flood_exempt (zero exemption SQL in store/worker)"]
        ACTS["role:primary I-3 acts (oc.sh room flood status|drop|release · no --release on drop)<br/>drop -> state.messages.withdraw_waiting_bulk -> _mark_waiting_dropped (sole drop writer)<br/>release -> FloodGuard.release -> _clear_hold_row (sole clear & released_through writer)"]
    end

    MSG[("state.messages (v16, unchanged)<br/>idx_messages_{state,to_state_id,key,sender_id,carry_of}")] --> REC
    REC --> L2
    L2 -->|"yes"| TX2 --> FH
    L2 -->|"no"| L1
    L1 -->|"yes (1..4)"| TX1 --> FH
    TX2 & TX1 --> MSG
    FH --> HOLD
    EXEMPT --> CLAIM["Mail.step Step 3 + check_claim_predicates (step 11 O(1) hold + step 12 exempt FIFO)"]
    HOLD --> CLAIM
    HOLD --> DUE["due_waiting_messages(exclude_flood_held=True)<br/>-> sessions.recovery_work · oc_session_recover · Neon stop guard"]
    FH --> ROOM["Room.flood_status + Room.recipient_disposition / format_delivery_disposition<br/>(surfaces active holds incl. empty pile across steer/ask/room/desk/engage)"]
    ACTS --> FH & MSG
```

## 4. Removals, kept features, and remaining final check (`2a578068a`)

- **Deleted whole (`M2`/`M3`/`O1`, `[ap:U2PV19]`, `[ap:CDRNX9]`):** `scripts/engine/switchboard/**`, `scripts/engine/dk/**`, `scripts/oc_doorbell.py`, `scripts/oc_doorbells.py`, `scripts/oc_landing.py`, `scripts/oc_socket_wait.py`, `scripts/oc_stamp.py`, `scripts/oc_timer.py`, `scripts/stallwatch/*`, retired legacy delivery/type/stamp config files, G-U10-12 automatic PAGE/COMMITMENT execution, steer offer flag (`[ap:U2PV19]`), and Dan Cuts 1/2/3/5/7 (`[ap:CDRNX9]`: ask check flags, steer fallback-program/note flags, D4-24 core-closed Manager continuation, and `O12` handoff-line timer).
- **Kept intact:** `fork_return` lane, correlated `oc.sh ask` answers/offers/`--wait`/`--wait-on`, `oc.sh steer --asks`/explicit `--queue`/`--about`/`--wait`/`--deliver-wait`/speaker labels, `NNN-x` & `🔚` page reopening, `oc.sh standing` 6 kept verbs, and the rebuilt **run-on safeguard** (`plugins/runon-safeguard.ts`, `runon_detector.py`, `oc_runon_alert.py`, `config/runon-vocabulary.json`).
- **Pending final changed-dependency check:** any post-Wave-30 Unit 4 Chain 1 updates to `engine/msg/*`, `keeper.py`, `oc_engine.py`, `oc_ask.py`, `oc_steer.py`, or `oc_ring.py` (including removing the one residual comment/token at `oc_steer.py:581`).
