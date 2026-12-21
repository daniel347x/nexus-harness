# Session lifecycle: engine facts, one closing loop, resume on mail, separate deletion

**Beacon tag:** `opc-session-lifecycle`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md), [data map](opc-data-map.md), [History](opc-trim.md), [usage](opc-usage-store.md), [Claude host](opc-claude-host-sessions.md), [Neon host](opc-neon-host.md), [OpenCode](opc-opencode-sessions.md), [Desk](opc-desk-rulings.md).
**Contract:** [ap:40QKKD] rev 3, locked by [ap:3JEL1B]. State steps 14–16 and floors 16/16 follow the carrier's step 13 ([ap:YO65YU]). This is the joined source contract, not a publication or activation receipt.

## 1. The three session facts and one deletion owner

```mermaid
flowchart TB
    subgraph FACTS["engine.sqlite3 · sessions · state version 16"]
        LS["live_state: running or stopped<br/>start, next_generation, mark_running, mark_stopped"]
        LA["last_activity_at: newest chat turn, tool call or our act<br/>monotonic; host record_output plus Core acts<br/>OpenCode: the loop's engine API read"]
        CAUSE["stop_act_generation<br/>our native-generation stop writes the generation<br/>only sessions.ended_by_act interprets it"]
    end
    PURGE[("purges.state<br/>pending, planned, deleting, purged and existing recovery states")]
    LOOP["job:oc-lifecycle · every five minutes<br/>one loop for all three engines"]
    RECON["Phase 1: running rows, native act-stopped undrained rows,<br/>and OpenCode active ids<br/>observed alive corrects stopped; observed gone corrects running<br/>reconcile admits no new process and preserves the stop cause"]
    RULES["Phase 2 on running rows, in order<br/>A: replace a stuck standing holder through oc_standing<br/>B: stop an overdue unseated desk-run<br/>C: stop idle sessions past their role limit, unless mid-turn or retained warm bases"]
    STOP["oc_seat.stop_session<br/>mark_stopped cause act; wait for passing writes; always stop engine<br/>Claude and Neon: stop_generation · OpenCode: oc_interrupt<br/>already stopped remains stopped"]
    DESK["one keyed ask to role:desk<br/>lifecycle-unsettled:S:g:reason<br/>existing sender attestation; no guessed substitute fact"]
    LOOP --> RECON --> RULES --> STOP
    RECON --> LS
    STOP --> LS & CAUSE
    RECON & RULES & STOP -. "unsettled" .-> DESK
    LS -->|"stopped and activity older than configured D"| PURGE
    LA --> RULES
```

Claude and Neon inactivity reads only `last_activity_at`, never a transcript tail.
An unknown process or overdue unknown turn is a Desk item, not an inferred idle
proof. OpenCode makes one active-roster call, then one recent-message call per
running session. An unreachable server is skipped for that pass and gets its
existing daily keyed Desk item.

Workers and equivalent short roles use 900 seconds; Conductors, Managers and
standing seats use 10,800 seconds, as configured in `seat_roles.toml`. The daily,
optimizer once-over and claims one-hour cutoffs remain at their domain owners,
including their existing notices and claims transitions. They use the same stop
door. The old park and seat-cutoff timers are replaced, not retained alongside it.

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
    CRASH -. "crash loop or missing wake facts" .-> DESK["one lifecycle-unsettled ask"]
```

An act-stopped session with owed work alone does not wake, avoiding an
eviction-and-wake cycle. Its F5 deadline still reaches its supervisor. `gone:`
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
    CARD -->|"closing card"| ACT["mark_stopped cause act"]
    ACT --> X22["F5 X22: retire waiting base_gone_id as retired<br/>deadline_id is untouched"]
    CARD --> X5["F5 X5: arm or preserve while owing work<br/>cancel only when coverage leaves no owed work"]
    SEAL["programs._seal_attested<br/>seal lifecycle, release tenure, return member and program mail"] --> X7["F5 X7: retire each member's waiting deadline and base-gone rings as sealed"]
    X7 --> MEMBERS["mark running members stopped by act"]
    MEMBERS --> FINISH["oc_seal.finish: post-commit engine stops<br/>failed stops remain warnings; committed writes remain"]
    CAUSE["Room ended_by_act or purge state"] --> FENCE["suppress late-generation failure notices and Neon error-reply effects"]
```

A closing done lead that did not seal retires its waiting program-seat gone
ring as `retired`; quick seal keeps `sealed`. The process-gone display is `done`
only with the stored done card and an act-ended generation. Process truth stays
independent. Input coverage is not whole-program completion: a held lead uses a
waiting card while the program continues, and its done card declares the
program finished.

Failure routing keeps stopped senders and waiters on their own addresses; only
purged subjects are rerouted. F5 no longer reissues reports after recipient
close: stopped recipients keep their mail and wake to take it.

## 4. Deletion stays orthogonal

History alone selects automatic purge candidates by stopped activity age.
`retention_days` is left unset for Dan, with no numeric default. Explicit purge
stops a running target and skips age, not the existing nine facts. The purge
keeps its own quiescence, drain, archive, mark, mail, use and lock checks.

Pending and planned sessions can resume. The next sweep then withdraws an
ineligible plan without unlinking. No new fence is added around deletion; the
rare collision with an unlink surfaces the engine's own error. Only `purged`
refuses a resume and releases an uncovered direct-session body. Permanent usage
settlement likewise requires `purged`; stopped native generations get only a
reversible per-generation read mark.
