# Session lifecycle: engine facts, one closing loop, resume on mail, separate deletion

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md), [data map](opc-data-map.md), [History](opc-trim.md), [usage](opc-usage-store.md), [Claude host](opc-claude-host-sessions.md), [Neon host](opc-neon-host.md), [OpenCode](opc-opencode-sessions.md), [Desk](opc-desk-rulings.md).
**Contract:** [ap:40QKKD] rev 8, locked by [ap:QU599U] (rev 7 [ap:PA86LX]; rev 6 [ap:ZRARMH]; rev 4 idle override [ap:Y832I8] / [ap:0G71TF]; `retention_days = 7` in `config/session-history.json` per [ap:RIDRPO]). State steps 14–16 and floors 16/16 follow the carrier's step 13 ([ap:YO65YU]); rev 7 appends additive `operations` step 2 (`lifecycle_dispositions`, floors 1/1); rev 8 adds no schema step. Part C ([ap:9GJKVO], lock [ap:31O55P]) adds state step 17 (`explicit_closed`, floors 17/17); locked stop path [ap:4OSGL7] rev 3 (lock [ap:RHRGEO]) appends state step 18 (`session_stop_receipts`, writer floor 18 / reader floor 17); [ap:MTAN2E] rev 2 (lock [ap:30EQI7]) appends data-only state step 19 (OpenCode `stop_act_generation = 0` backfill, floors 19/19), Phase 1 OpenCode post-turn settlement, and reconciled-running explicit resume. This is the joined source contract, not a publication or activation receipt.

## 1. Independent session facts and one deletion owner

```mermaid
flowchart TB
    subgraph FACTS["engine.sqlite3 · sessions · state version 19 · floors 19/19"]
        LS["live_state: running or stopped<br/>start, next_generation, mark_running, mark_stopped"]
        LA["last_activity_at: newest chat turn, tool call or our act<br/>monotonic; host record_output plus Core acts<br/>OpenCode: the loop's engine API read"]
        CAUSE["stop_act_generation (sole cause column across all 3 engines)<br/>NULL: none · >=1: Claude/Neon generation · 0: OpenCode<br/>only sessions.ended_by_act interprets it (independent of live_state)"]
        CLOSED["explicit_closed: NULL or integer 1<br/>only _record_stop at admitted administrative close<br/>no coverage, process-exit or purge meaning"]
    end
    PURGE[("purges.state<br/>pending, planned, deleting, purged and existing recovery states")]
    DISP[("operations.lifecycle_dispositions (operations step 2; floors 1/1)<br/>Claude and Neon only · (session, generation >= 1): settled or kept + reason<br/>sole owner: engine.operations.store via Store.write('operations')<br/>drained_generation stays host-only")]
    LOOP["job:oc-lifecycle · every five minutes<br/>one loop for all three engines · reads Room.lifecycle_dispositions(active_only=True) once"]
    RECON["Phase 1: running rows, native act-stopped undrained rows excluding purged,<br/>and OpenCode active ids (UP-04 GET /api/session/active)<br/>always probes read_process and reconciles alive/gone (settled and kept included)<br/>OpenCode running + ended_by_act absent from active: re-check inside Store.write('state')<br/>-> mark_stopped cause='gone' (execution absence only; unreachable stays not known, zero settlement)<br/>active disposition (settled or kept) suppresses only process_not_known escalation<br/>reconcile admits no new process and preserves stop_act_generation"]
    RULES["Phase 2 on running rows, in order<br/>A: replace a stuck standing holder through oc_standing (runs even if kept)<br/>B: stop an overdue unseated desk-run (runs even if kept)<br/>C: stop idle sessions past their idle limit (Claude 3 h override; else role limit),<br/>unless mid-turn, retained warm bases, or active kept disposition (settled does NOT skip Rule C)"]
    STOP["oc_seat.stop_session (sole stop door)<br/>explicit_close defaults false for lifecycle and automatic callers<br/>mark_stopped cause act with admitted stop receipt<br/>immediate: settle passing Mail, then call engine owner<br/>exact self after_turn: Claude/Neon deferred; OpenCode no_abort"]
    EXPLICIT["seat / Room / App / dedicated close APIs / curated page<br/>explicit_close=True"] --> STOP
    STOP -->|"admitted explicit act only"| CLOSED
    CLOSED --> PILLS["Room.manager_pills excludes closed manager_sub globally<br/>exact-id browsing, Mail, resume and History stay independent"]
    DESK["one keyed item to role:desk<br/>lifecycle-unsettled:S:g:reason[:fault_code]<br/>attested non-session caller: notice; session caller: ask<br/>names oc.sh seat close first, then oc.sh lifecycle handle --settle | --keep"]
    HANDLE["oc.sh lifecycle handle S (--settle | --keep | --clear)<br/>active desk-run or role:primary · Claude and Neon only · Store.write('operations') only<br/>--settle requires stopped (else refuse session_not_stopped -> oc.sh seat close)<br/>+ real OS/scope/binding live-absence checks; --keep and --clear need authority only"]
    LOOP --> RECON --> RULES --> STOP
    DISP --> RECON & RULES
    RECON --> LS
    STOP --> LS & CAUSE
    RECON & RULES & STOP -. "unsettled" .-> DESK
    DESK -. "physical look: live stray" .-> STOP
    DESK -. "physical look: stopped gone / unsafe to close" .-> HANDLE
    HANDLE --> DISP
    LS -->|"stopped and activity older than retention_days (7)"| PURGE
    LA --> RULES
```

Claude and Neon inactivity reads only `last_activity_at`, never a transcript tail.
An unknown process or overdue unknown turn is a Desk item, not an inferred idle
proof. OpenCode makes one `UP-04` active-roster call (`oc_client.oc_status` →
`GET /api/session/active`): active stopped rows reconcile to `running` while
preserving `stop_act_generation = 0`, and running rows with `ended_by_act`
absent from the active roster re-verify inside `Store.write("state")` and settle
back to `stopped` via `mark_stopped(cause="gone")` (execution absence only,
skipping Phase 2). Remaining running OpenCode rows take one recent-message call
each; HTTP 404 records `cause="gone"` without setting `stop_act_generation`. An
unreachable or erroring server stays `not known` (skipping Phase 1 settlement
and Phase 2) and gets its existing daily keyed Desk item.

`Room.stopped_undrained_sessions` excludes only recorded `purges.state = 'purged'`
through the stopped-undrained index and a purge primary-key join, projecting
`purge_state`; missing purge coverage fails as `unknown_coverage`. Under rev 7,
`Room.stopped_undrained_sessions` and host-owned `sessions.drained_generation`
stay unchanged. `oc_lifecycle.run_pass` reads `Room.lifecycle_dispositions(active_only=True)`
once at pass start, always probes `read_process` and reconciles `alive`/`gone`
for both `settled` and `kept` rows, suppresses only `process_not_known` escalation
when a matching `(session, generation)` disposition is active, and skips Rule C
only for active `kept` rows (Rules A and B run untouched; reconciled-alive `settled`
rows still evict under Rule C). `oc.sh lifecycle handle S --settle | --keep | --clear`
(attested `role:primary` or active open non-legacy `desk-run`; Claude/Neon only;
`--settle` requires `stopped` plus physical live-absence checks) writes solely
through `engine.operations.store` inside `Store.write("operations")`. No process
witness is reinterpreted, and no second stop door or drain writer is introduced.

In `config/seat_roles.toml`, `[lifecycle.idle_s]` sets 900 seconds for workers
and equivalent short roles and 10,800 seconds for Conductors, Managers and
standing seats; `[lifecycle.idle_s_engine]` overrides every Claude Code session
(`engine = 'claude'`), of any role, to 10,800 seconds (three hours; rev 4,
[ap:0G71TF]), while Neon and OpenCode keep `[lifecycle.idle_s]`. Both tables
load fail-closed together with no code default. The daily, optimizer once-over
and claims one-hour cutoffs remain at their domain owners, including their
existing notices and claims transitions. They use the same stop door. The old
park and seat-cutoff timers are replaced, not retained alongside it.

## 2. Mail and the two kinds of wake

```mermaid
flowchart LR
    SEND["Mail stores the message<br/>sealed programs retain sealed returns"] --> INSPECT["inspect_recipient<br/>purged first; then standing stand-down; then engine facts"]
    INSPECT -->|"purged"| DELETED["returned session_deleted<br/>one keyed sender notice; App reports target_deleted"]
    INSPECT -->|"stood-down standing seat address"| HOLD["held stood_down<br/>same seat_number; direct mail still wakes"]
    INSPECT -->|"running and deliverable"| DELIVER["claim and native delivery; touch_activity"]
    INSPECT -->|"OpenCode stopped or reconciled-running ended_by_act"| OC["mark_running(reconcile=False) with X1 and F3 admission<br/>clears stop_act_generation=NULL"] --> DELIVER
    INSPECT -->|"Claude or Neon stopped or gone"| WAIT["message remains waiting"]
    WAIT --> RECOVER["oc-session-recover · 60 seconds<br/>Room.wake_candidates; carrier away holds excluded"]
    RECOVER -->|"ended_by_act and due mail"| ORDINARY["ordinary wake<br/>no X20; no recovered_generations row"]
    RECOVER -->|"not ended_by_act, process gone, due mail or owed work"| CRASH["existing X20 crash gate<br/>one-shot guard; standing crash goes to replacement owner"]
    ORDINARY & CRASH --> NEXT["next_generation<br/>keep drain, cwd, effort and snapshot checks<br/>set running, clear cause, touch activity"] --> DELIVER
    CRASH -. "crash loop or missing wake facts" .-> DESK["one lifecycle-unsettled notice from the attested recovery job"]
```

An act-stopped session with owed work alone does not wake, avoiding an
eviction-and-wake cycle. Explicit stops (`oc.sh seat close`, `room close`, App
Close, `card --close`, `standing stop`, handoff, owner cutoffs) retire
`deadline_id` immediately; only `job:oc-lifecycle` Rule C idle eviction when
`owes_work` holds keeps its already-armed F5 deadline once, with no further
recurrence while act-stopped and immediate retirement on any later explicit
close. Seated askers receive `kind='answer'` replies (and Desk CQ-2 revisions)
at their recorded `sessions.seat` via `messages.resolve_answer_target`, so late
answers reach the current holder without waking a displaced predecessor. `gone:`
and `covered:` rings fire `gone` only for a native crash, and `deleted` for a
purged subject; an ordinary act stop does not forgive uncovered input.

Seat tenure survives a stop. A recorded standing-seat stand-down holds mail to
the seat before either engine's delivery branch, including a running holder.
Direct session mail is not held by that fact. A new seat number is not the old
stand-down.

## 3. F5, cards, seal and late output

```mermaid
flowchart TB
    CARD["sessions.stop<br/>coverage, stop_kind, stopped_at, current stop_note<br/>lead stance and stop-done; quick auto-seal unchanged"] --> ACTIVITY["touch last_activity_at"]
    CARD --> COVER["evaluate_wake / delivered text keep covered:kind and current note"]
    EXPLICIT["administrative close adapter: explicit_close=True"] --> CORE["mark_stopped: existing authority, scope and purge checks"]
    CORE --> RECORD["_record_stop: same transaction as the admitted act<br/>explicit close: NULL to 1 once, first activity touch (affirmative adapters only)<br/>every admitted cause='act': immutable session_stop_receipts admission<br/>actor, entry point, door, stop_id, original target witness, finish_mode<br/>Neon exact self-close also arms its message-row set; before already-stopped return"]
    RECORD --> FACT[("explicit_closed: independent of covering record")]
    RECORD --> RECEIPT[("session_stop_receipts (Core step 18)<br/>record_stop_actuation later records boundary, completion, attempts and results")]
    FACT --> PILLS["Room.manager_pills: exclude closed manager_sub before projection"]
    CORE --> ACT
    CARD -->|"closing card"| ACT["mark_stopped cause act"]
    ACT --> RECORD
    ACT --> X22["F5 X22: retire waiting base_gone_id as retired<br/>retire waiting deadline_id on every explicit close and unowed stop;<br/>keep single-shot deadline_id only for job:oc-lifecycle Rule C idle eviction while owes_work holds"]
    CARD --> X5["F5 X5: preserve an armed deadline while owing work<br/>fresh issue only when not ended_by_act<br/>cancel when coverage leaves no owed work"]
    SEAL["programs._seal_attested<br/>seal lifecycle, release tenure, return member and program mail"] --> X7["F5 X7: retire each member's waiting deadline and base-gone rings as sealed"]
    X7 --> MEMBERS["mark running members stopped by act"]
    MEMBERS --> FINISH["oc_seal.finish: post-commit consumer returns each member's stop ID<br/>exact own member is after_turn deferred (Claude/Neon boundary, OpenCode no abort)<br/>other members settle passing Mail then stop engine; failed stops remain warnings; committed writes remain"]
    CAUSE["Room ended_by_act or purge state"] --> FENCE["suppress late-generation failure notices and Neon error-reply effects"]
    CAUSE -->|"ended_by_act"| NO_REARM["no automatic deadline rings for ended_by_act coverage/adoption/X5 or displaced_from_seat (X1 resume, X3, X5, coverage, adoption)<br/>explicit close retires deadline_id immediately (incl. repeat close after Rule C);<br/>Rule C single-shot alarm reaches supervisor once; non-displaced resume or claim re-arms normally"]
```

Part C ([ap:9GJKVO], lock [ap:31O55P]) never replaces a genuine covering
outcome. Closing cards, `close_on_done`, handoff, seal, idle/gone reconciliation
and cleanup keep `explicit_close=False`. Administrative close records no
coverage, stance or done notice; an identical retry does not refresh activity.
A first close of an already act-stopped row can return `changed=False` and
`explicit_close_recorded=True`, while repeated X22 retirement still runs.
Native-stop failure after commit retains the fact and its real unsettled receipt.
The marker never clears on resume or later coverage; a resumed closed sub-session
stays out of pills, not out of Mail or exact-id access. Existing rows start NULL;
page emojis and legacy process states are not migration inputs.

A closing done lead that did not seal retires its waiting program-seat gone
ring as `retired`; quick seal keeps `sealed`. Under rev 8 (§11), `owes_work`
excludes carried-away seat mail (`"to" = seat`) and relinquished `seat_input`
for `displaced_from_seat` holders (`seat IS NOT NULL AND seat_number IS NOT NULL
AND holds_seat = 0`); automatic F5 deadline issuance skips `displaced_from_seat`
alongside `role:primary` through `Deadlines._automatic_exempt`; and
`x22_act_stop` retires `deadline_id` as `retired` on every explicit close
(`oc.sh seat close`, `room close`, App Close, `card --close`, `standing stop`,
handoff, owner cutoffs — including an explicit close after an earlier
`job:oc-lifecycle` stop) while preserving the single-shot O22 alarm strictly for
`job:oc-lifecycle` Rule C idle eviction while `owes_work` holds. The
process-gone display is `done` only with the stored done card and an act-ended
generation. Process truth stays independent. Input coverage is not whole-program
completion: a held program lead covers an input with
`oc.sh card --waiting --covers M-‹n›` while the program continues, and uses
`--done` only when the whole program is finished (writing
`programs.stance = 'done'` and emitting `stop-done` to `role:inbox`).

Failure routing keeps stopped senders and waiters on their own addresses; only
purged subjects are rerouted. F5 no longer reissues reports after recipient
close: stopped recipients keep their mail and wake to take it.

Report coverage, startup adoption and X5's fresh-issue arm read the existing
`sessions.ended_by_act` predicate and issue no further deadline for an act-stopped
subject. Running and crashed subjects keep recurrence; X22's one-shot owed-work
alarm and the ordinary resume/claim re-arm remain unchanged.

### 3.1. Stop receipts and deferred self-close (locked [ap:4OSGL7] rev 3)

This is the source After contract of locked stop path rev 3 ([ap:4OSGL7],
lock [ap:RHRGEO]), not live activation evidence. It replaces the committed
Before at `064d644a4`; the independent Part C administrative-close fact
([ap:9GJKVO]) remains unchanged beneath it.

```mermaid
flowchart TB
    DOORS["Card, explicit close and seal"] --> CORE["Existing admitted Core transaction"]
    CORE --> RECORD["_record_stop: actor, origin, stop ID and original target witness; Part C marker independent"]
    RECORD --> RECEIPT[("Core session_stop_receipts")]
    CORE --> NS["Neon self: current-generation message IDs and arm write in the same transaction"]
    NS --> RECEIPT
    INTERNAL["Existing native cleanup, guard, replacement and named drain"] --> OWNER["Private evidence-only native owner; no actor-string permission"]
    OWNER --> RECORD
    RECEIPT --> CHOICE{"Admitted actor is exact target?"}
    CHOICE -->|"No / native-owned immediate act"| ACT["Same original-generation actuator"]
    CHOICE -->|"Yes, Claude"| CF["Existing RPC: physical spool boundary"]
    CF --> CR["Main-chain native result starts at or after boundary"]
    NS --> NR["Exact raw neon_replies counted before semantic suppression; no byte-position test"]
    CR & NR --> COMMIT["record_output: positive completion and durable cursor commit together"]
    COMMIT --> READY["Return ready stop ID and original target descriptor"]
    READY --> TASK["Independent actuator task; no subscription or reread"]
    TASK --> ACT
    CHOICE -->|"Yes, OpenCode"| OC["Record no abort; native finishes; no completion pass"]
    EXTERNAL["Intentional external close or replacement: its own receipt"] --> ACT
    ACT --> EVIDENCE["record_stop_actuation: actual attempts and observed results"]
    EVIDENCE --> RECEIPT
    RECEIPT --> ROOM["Room: one public read path"]
```

**Receipt and owners.** Core state step 18 adds `session_stop_receipts` to
`engine.sqlite3`, registered as an exact-owned state table, with an
exact-target/history index and a partial native pending index
(`engine IN ('claude','antigravity') AND finish_mode='after_turn' AND
result_json IS NULL`), writer floor 18 and reader floor 17. Immutable admission
holds `stop_id`, exact target (`session_id`, `engine`, nullable `generation`,
`target_witness_json`), `intent_kind` (`core_act` or `native_act`), `actor`,
code-declared `entry_point`, verified App `door` when present, UTC
`recorded_at`, `source_commit` when available, nullable `requester_json`, and
`finish_mode` (`immediate` or `after_turn`). Nullable `boundary_json`,
`completion_json`, `actuation_json` and `result_json` carry typed native
evidence; missing evidence means unrecorded, not success. There is no session
foreign key (pre-birth cleanup can have a real native target without a
committed managed row, and retained receipts stay readable after native
purge), no expiry and no new session/message column. `sessions._record_stop`
is the sole admission SQL owner, extended from Part C to insert the immutable
admission for every actual admitted `cause='act'` invocation inside that
transaction; an already-covered card retry stays a total no-op (a finishing
stop on the caller's own waiting input is a real stop, not a retry) and gone
reconciliation creates no intent. Existing host-internal acts invoke the same
insertion as evidence-only `native_act`, with no live state, cause, coverage,
stance or administrative-marker write. `sessions.record_stop_actuation` alone
writes arming, collected raw ends, positive completion, actual attempts and
observed results; it never changes immutable admission, coverage or
`explicit_closed`. `Room.stop_receipt(stop_id)`, paged
`Room.stop_receipts(session_id, ...)` and the exact-target native pending read
are the public read path; `last_stop` remains the four-field covering record.

**Producer and trust contract.** Core-admitted producers record the actor and
stop ID where admission already occurred (`mark_stopped`, `sessions.stop`,
handoff, `_seal_attested`, failed start). Existing native-owner acts (startup
or setup cleanup, conflict, live/deaf replacement, guard retry, named drain
and unrowed OpenCode cleanup) record through the private evidence-only
constructor; its actor is the defined identity of the actual responsible
process/source, never caller-supplied text or a permission token. `Host.dispatch`
builds its internal origin context from the chosen method and actual kernel
peer, never from `params.actor`, `params.origin` or an attested packet field;
diagnostic `caller` text is not actor attestation. Guard and dispatch/refusal
cleanup keep an already verified initiating actor in `requester_json`. A
receipt-bearing RPC binds the exact target tuple and saved generation witness
through Room; internal fallback lookups are generation-qualified on both
native engines, removing the old unqualified Neon witness/scope read for an
old requested generation. Generation g never acquires g + 1's witness.

**Deferred self-close (`after_turn`).** Selected when the admitted actor is
closing that exact session, including the caller's member in a quick-seal
cohort; other targets and native-owner cleanup stay `immediate`. Actor
equality selects the branch but proves neither arming nor completion. Core
still commits the stop mark, cause, genuine coverage and X22 at their existing
moments. Part C's `explicit_closed` marker stays independent and only its
affirmative explicit-close surfaces set it; deferring does not set resident
`closing`, and the self-close tool does not synchronously wait for passing
Mail, native end or drain. Passing-write settlement remains for immediate
other targets and actual later actuation.

**Claude boundary.** The existing close RPC records the actual
generation/spool identity and physical stdout byte boundary before returning
deferred. Completion requires that exact armed generation/spool, a main-chain
native `type == "result"` with neither sidechain marker, and a complete frame
whose start offset is at or after the armed physical byte boundary. Prior or
straddling results, tool results, assistant chunks and `message_stop` cannot
satisfy it. An unavailable boundary is `arming not known`, not completion or
permission for a synchronous self-signal.

**Neon existing-row set.** No protocol field, native writer bookkeeping or arm
queue is added. In the same Core stop transaction as the receipt and act-stop
mark, read the exact target's current-generation candidates — `messages` rows
with `passed_to = session`, `generation`, `state IN ('passing','passed','not
known')`, `native_id IS NOT NULL`, `replied_at IS NULL`, ordered by
`native_id` — and persist that immutable S in `boundary_json` through
`record_stop_actuation`. The close RPC only acknowledges it and takes no later
snapshot. An empty or unavailable set records no proved arm and no completion;
it is never a vacuous all-ID success. In `record_output`, after its
generation/spool CAS succeeds, the raw `(native_id, replied_at, reply_error)`
values pass to `record_stop_actuation` before the existing message-update
suppression branch; `completion_json` (`collecting`/`ended` plus the exact-ID
reply map) becomes `ended` only when S is nonempty and every member has a raw
reply. An actual error is an observed native end with its real error, not
successful confirmation. Residual: an error already consumed under an earlier
act-stop can leave `replied_at` NULL and be selected by a later
same-generation arm, and a selected member refused after the snapshot may
never reply; that receipt can remain `collecting` under the tolerated
unreplying-member line. No field, earlier-spool/receipt scan, semantic-fence
change or recovery loop eliminates it.

**Output commit and actuator.** For either native engine the positive
collecting-to-ended write and the durable output cursor commit in the same
existing generation-fenced output transaction. That transition returns the
ready stop ID and its original immutable target descriptor; the normal output
continuation schedules the existing independent generation actuator directly.
No in-memory action subscription, registration set, reread-before-acting,
preemption status or link, startup ready scan, adoption restoration,
unfinished-attempt replay or reliable queue exists. The independent task never
awaits its own stdout reader; it uses the original descriptor, settles passing
writes outside the reader, sets ordinary resident closing at actual actuation,
and calls the same `stop_generation`. A host exit may lose an already returned
ready notification; the existing reconcile/idle path remains. For Neon the
arm is already durable at Core commit even if the close-RPC acknowledgement is
lost; for Claude a Core act without a recorded physical boundary is not armed.

**OpenCode.** Self-close records the accepted Core stop and the adapter's
actual no-abort disposition, then lets native execution finish. It does not
call `oc_interrupt`, schedule pending-receipt completion, guard a delivered
sequence, reassert a roster state or record overtaken. Any optional existing
Room observation is exactly session-wide running, idle or not known; idle
means absent from the readable active roster, not input-correlated completion,
final prose, process exit or native deletion. External OpenCode close still
calls the real abort and records its actual HTTP outcome.

**Actual effect and failure meanings.** The native owner records its actual
responsible process/source, original verified target witness or recorded
scope, signal/action, UTC attempt time, observed syscall/bus outcome and
existing final `stop_generation` result through `sessions.record_stop_actuation`.
The seven-key result meanings, verified pidfd/census/scope rules, graces,
off-loop KillUnit and separate drain ownership are unchanged. CLI printing is
not the authoritative signal record; OpenCode records HTTP evidence, never
fictional PID signals. An admitted but unarmed act, a recorded arm, positive
native completion, an attempted effect and an observed result are distinct.
If an evidence write fails before the effect, report the actual failure
without claiming the signal; if it fails after the effect, preserve
attempted/outcome-unknown evidence and surface the recording failure. Every
actual external close or replacement keeps its own receipt; history can show
an earlier self-close still collecting or a late original-target attempt
already absent, without a synthesized successful disposition.

**Schema, loading and tolerated limits.** Part C's state step 17 remains
unchanged. The receipt table and both indexes are the ordinary additive step
18 after it — 18 only if nothing else intervenes — with no rebuild,
retired-column reuse or historical backfill. The Part C carrier/schema/feature
boundary completes first. The receipt carrier then uses the same Manager
maintenance route: quiet actual holders, verified backup, exclusive
`oc.sh engine schema-apply state` and durable readback, then feature
publication and supported host/resident loading verified before accepted work;
source publication, schema application and loaded code are recorded
separately. No rollout coordinator, compatibility shim, feature flag or
missing-table fallback is introduced. Tolerated: a lifecycle pass inside
OpenCode's final turn reconciles the closed row to `running` while active
(preserving `stop_act_generation = 0`) and settles it back to `stopped` on the
next 5-minute pass once absent from `UP-04` `/api/session/active` (step 19
backfills pre-migration stopped OpenCode rows to `0`—preserving v16–v18
`ended_by_act` classification, including legacy 404/failed-birth rows—and leaves
pre-migration stranded-running rows to Rule C / `seat close`); a host exit inside
the native self-close/final-effect window leaves the process to existing
reconcile and Rule C idle eviction; a member that
never replies leaves the receipt collecting until existing reconcile and idle
eviction; an external close during a deferred final turn leaves the self-close
receipt uncompleted or its late attempt records the target already absent.
Tolerated (host unreachable during ordinary lifecycle pass): if `oc-claude-host`
is unexpectedly unreachable outside a quiet window during `job:oc-lifecycle`
Phase 2, overdue Claude/Neon stops still commit Core `mark_stopped(cause='act')`
and one `session_stop_receipts` row before dialing `host.sock`, file one
per-session keyed `lifecycle-unsettled:<sid>:<gen>:stop_not_known:host_unreachable`
Desk notice (distinct from later native-stop failure codes), and heal on the
next 5-minute pass via Phase 1 `read_process` reconciliation once the host
returns (`oc-session-recover` surfaces host unavailability within 60 s).
Receipt evidence is not coverage, a done card, an answer, process-exit proof or
purge permission.

## 4. Deletion stays orthogonal

History alone selects automatic purge candidates by stopped activity age
(`config/session-history.json` sets `retention_days = 7` under Desk ruling
[ap:RIDRPO], with no code default; an unset `retention_days` plans nothing).
Explicit purge stops a running target and skips age, not the existing nine
facts. The purge keeps its own quiescence, drain, archive, mark, mail, use and
lock checks. Retained stop receipts are deliberate durable metadata: they are
not expired by a timer and remain readable after native purge.

Pending and planned sessions can resume. The next sweep then withdraws an
ineligible plan without unlinking. No new fence is added around deletion; the
rare collision with an unlink surfaces the engine's own error. Only `purged`
refuses a resume and releases an uncovered direct-session body. Permanent usage
settlement likewise requires `purged`; stopped native generations get only a
reversible per-generation read mark.
