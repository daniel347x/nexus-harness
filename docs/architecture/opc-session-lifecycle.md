# Session lifecycle: engine facts, one closing loop, resume on mail, separate deletion

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md), [data map](opc-data-map.md), [History](opc-trim.md), [usage](opc-usage-store.md), [Claude host](opc-claude-host-sessions.md), [Neon host](opc-neon-host.md), [OpenCode](opc-opencode-sessions.md), [Desk](opc-desk-rulings.md).
**Contract:** [ap:40QKKD] rev 8, locked by [ap:QU599U] (rev 7 [ap:PA86LX]; rev 6 [ap:ZRARMH]; rev 4 idle override [ap:Y832I8] / [ap:0G71TF]; `retention_days = 7` in `config/session-history.json` per [ap:RIDRPO]). State steps 14–16 and floors 16/16 follow the carrier's step 13 ([ap:YO65YU]); rev 7 appends additive `operations` step 2 (`lifecycle_dispositions`, floors 1/1); rev 8 adds no schema step. This is the joined source contract, not a publication or activation receipt.

## 1. Independent session facts and one deletion owner

```mermaid
flowchart TB
    subgraph FACTS["engine.sqlite3 · sessions · state version 17 · floors 17/17"]
        LS["live_state: running or stopped<br/>start, next_generation, mark_running, mark_stopped"]
        LA["last_activity_at: newest chat turn, tool call or our act<br/>monotonic; host record_output plus Core acts<br/>OpenCode: the loop's engine API read"]
        CAUSE["stop_act_generation<br/>our native-generation stop writes the generation<br/>only sessions.ended_by_act interprets it"]
        CLOSED["explicit_closed: NULL or integer 1<br/>only _record_stop at admitted administrative close<br/>no coverage, process-exit or purge meaning"]
    end
    PURGE[("purges.state<br/>pending, planned, deleting, purged and existing recovery states")]
    DISP[("operations.lifecycle_dispositions (operations step 2; floors 1/1)<br/>Claude and Neon only · (session, generation >= 1): settled or kept + reason<br/>sole owner: engine.operations.store via Store.write('operations')<br/>drained_generation stays host-only")]
    LOOP["job:oc-lifecycle · every five minutes<br/>one loop for all three engines · reads Room.lifecycle_dispositions(active_only=True) once"]
    RECON["Phase 1: running rows, native act-stopped undrained rows excluding purged,<br/>and OpenCode active ids<br/>always probes read_process and reconciles alive/gone (settled and kept included)<br/>active disposition (settled or kept) suppresses only process_not_known escalation<br/>reconcile admits no new process and preserves the stop cause"]
    RULES["Phase 2 on running rows, in order<br/>A: replace a stuck standing holder through oc_standing (runs even if kept)<br/>B: stop an overdue unseated desk-run (runs even if kept)<br/>C: stop idle sessions past their idle limit (Claude 3 h override; else role limit),<br/>unless mid-turn, retained warm bases, or active kept disposition (settled does NOT skip Rule C)"]
    STOP["oc_seat.stop_session (sole stop door)<br/>explicit_close defaults false for lifecycle and automatic callers<br/>mark_stopped cause act; wait for passing writes; always stop engine<br/>Claude and Neon: stop_generation · OpenCode: oc_interrupt"]
    EXPLICIT["seat / Room / App / dedicated close APIs / curated page<br/>explicit_close=True"] --> STOP
    STOP -->|"admitted explicit act only"| CLOSED
    CLOSED --> PILLS["Room.manager_pills excludes closed manager_sub globally<br/>exact-id browsing, Mail, resume and History stay independent"]
    DESK["one keyed item to role:desk<br/>lifecycle-unsettled:S:g:reason<br/>attested non-session caller: notice; session caller: ask<br/>names oc.sh seat close first, then oc.sh lifecycle handle --settle | --keep"]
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
proof. OpenCode makes one active-roster call, then one recent-message call per
running session. An unreachable server is skipped for that pass and gets its
existing daily keyed Desk item.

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
    INSPECT -->|"OpenCode stopped"| OC["mark_running with X1 and F3 admission"] --> DELIVER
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
    CORE --> RECORD["_record_stop: NULL to 1 once, first activity touch<br/>before already-stopped return, same transaction as X22"]
    RECORD --> FACT[("explicit_closed: independent of covering record")]
    FACT --> PILLS["Room.manager_pills: exclude closed manager_sub before projection"]
    CORE --> ACT
    CARD -->|"closing card"| ACT["mark_stopped cause act"]
    ACT --> X22["F5 X22: retire waiting base_gone_id as retired<br/>retire waiting deadline_id on every explicit close and unowed stop;<br/>keep single-shot deadline_id only for job:oc-lifecycle Rule C idle eviction while owes_work holds"]
    CARD --> X5["F5 X5: preserve an armed deadline while owing work<br/>fresh issue only when not ended_by_act<br/>cancel when coverage leaves no owed work"]
    SEAL["programs._seal_attested<br/>seal lifecycle, release tenure, return member and program mail"] --> X7["F5 X7: retire each member's waiting deadline and base-gone rings as sealed"]
    X7 --> MEMBERS["mark running members stopped by act"]
    MEMBERS --> FINISH["oc_seal.finish: post-commit engine stops<br/>failed stops remain warnings; committed writes remain"]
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

### 3.1. Current closing-card actuation and the missing receipt

This is the source Before at `064d644a4`, not a proposed stop policy. The
independent administrative-close fact in locked Part C revision 2
([ap:9GJKVO]) is not present at that pin.

```mermaid
sequenceDiagram
    participant Native as Current native turn
    participant Card as oc_card.run_stop
    participant Core as sessions.stop / _mark_stopped_attested
    participant Cohort as oc_seal.stop_cohort
    participant Actuator as oc_seat._stop_session_engine
    participant Engine as Claude or Neon host / OpenCode API
    Native->>Card: card --close, or done with close_on_done
    Card->>Core: covering CAS, optional quick seal, act-stop mark and X22
    Note over Core: Actor is admitted but not retained as stop provenance
    Core-->>Card: committed closes, or seal.closed
    Card->>Cohort: stop the returned cohort, caller last
    Note over Cohort: wait_for_no_passing waits for delivery writes, not native completion
    Cohort->>Actuator: recorded engine, exact session and generation
    Actuator->>Engine: close_session / antigravity close / oc_interrupt
    Note over Engine: Host stop_generation verifies pidfds before SIGTERM; OpenCode aborts the session
    Engine-->>Actuator: structured native result, or HTTP status and body
    Note over Native,Engine: A self-close can terminate its still-running tool call before final prose
    Note over Core,Engine: No durable correlation joins the admitted stop to verified signal outcomes
```

`oc_card.run_stop` sends a quick seal through `oc_seal.finish`; that consumer
uses the same `stop_cohort` path. A regular explicit close instead enters
`oc_seat.stop_session`, commits `sessions.mark_stopped`, waits for passing
Mail writes and calls the same engine actuator. Its idempotent state branch
still attempts the native stop. Neither path keeps an actor-to-signal receipt.

The host's Claude `NativeSession._frame_facts` already recognizes main-chain
`result` frames, and Neon's `Native._frame_facts` recognizes exact ACP prompt
reply IDs. Both use generation-fenced `sessions.record_output`; native
completion remains distinct from coverage. No current consumer uses those
facts to defer a self-close. `stop_act_generation` is a current cause marker,
not retained history: `next_generation` clears it.

The host also calls `close_task.stop_generation` directly for startup cleanup,
replacement and Neon path conflicts. Those origins must not be attributed to
an agent close merely because the target is the same. The actuator's returned
`pids` and final status do not retain the time and outcome of each individual
signal. The forensic evidence and unknown historical authorship are recorded
in [ap:9TQEDA]; no wrong-target kill is established by that record.

## 4. Deletion stays orthogonal

History alone selects automatic purge candidates by stopped activity age
(`config/session-history.json` sets `retention_days = 7` under Desk ruling
[ap:RIDRPO], with no code default; an unset `retention_days` plans nothing).
Explicit purge stops a running target and skips age, not the existing nine
facts. The purge keeps its own quiescence, drain, archive, mark, mail, use and
lock checks.

Pending and planned sessions can resume. The next sweep then withdraws an
ineligible plan without unlinking. No new fence is added around deletion; the
rare collision with an unlink surfaces the engine's own error. Only `purged`
refuses a resume and releases an uncovered direct-session body. Permanent usage
settlement likewise requires `purged`; stopped native generations get only a
reversible per-generation read mark.
