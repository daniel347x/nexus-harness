# The Conductor's return loop: custody, lanes 1 and 2, the queue and clock starts

**Beacon tags:** `opc-engine`, `opc-basic`, `opc-claude-seats`.
**Scope:** how a program that has adopted the return loop hands its Conductor's
waits to the Switchboard, how each completed return is routed (a rule the
Conductor armed, or the current Conductor with its queue), the quiet-note and
question-digest queue, scheduled starts and the warmth of armed waits. The fork
lane behind the lane-3 slot has its own page: [the fork lane](opc-fork-lane.md).
Operator reference: [conductor-return-loop.md](../conductor-return-loop.md).

These are source facts at the paths below, not an attestation of the code loaded
by resident services.

## The adoption rule

```mermaid
flowchart TD
    POL["Program policy field: return_loop adopted"] --> RULE["conductor_return_rules.return_loop_adopted(policy, switch)"]
    SW["oc.sh switchboard return-status --json: the switch field"] --> LIVE["return_loop_live(switch): opted in, not off, stage 2"]
    LIVE --> RULE
    READ["conductor_bookkeeping._context: Room.policy(P) (quick/full; no root-stub or seed fallback)"] --> POL
    RULE --> STEP["BookkeepingRuntime.return_loop_enabled: oc.sh step"]
    RULE --> ASK["oc_ask.digest_adopted: the question's digest"]
    RULE --> FORK["conductor_forks.adoption: the fork lane"]
    RULE -. "false" .-> OLD["Unadopted: then and on_return stored unexecuted, caller-owned background wait, no question digest"]
```

Adoption is one function with three callers. The step and the question's digest
read the switch first and the policy only when the switch is live; the fork lane
decides over the policy the no-rule boundary already read fresh, with the switch
read beside it. A missing or unreadable field, an unknown switch or a failed read
is simply not adopted, with no refusal and no warning. The stage-2 switch alone
never adopts, and nothing in the code writes the policy field.

W1-F3 removes the last host-RPC context read from the path: `engine.switchboard.checks.context_of` passes
`card/1.context` straight to `oc_ask.context_reading` for BOTH Claude (`claude_host`) and Neon (`neon_host`), with
`state == 'measured'` and a non-negative int occupancy; window is a positive `window_tokens`, else Neon-only
`planning_reference.tokens`/`498303`, and a Claude card without a positive window returns `None` rather than
inventing one. There is zero live Claude host RPC and zero `facts['context']` fallback. `oc_inbox_agent.RECORD_ONLY`
includes `session.context`, so a coalesced context event is retained without inbox ring or default-log duplication.

Sources: `scripts/conductor_return_rules.py:return_loop_adopted,return_loop_live`;
`scripts/conductor_bookkeeping.py:BookkeepingRuntime.return_loop_enabled,_context`;
`scripts/oc_ask.py:digest_adopted,context_reading,QuestionDigest`;
`scripts/engine/switchboard/conductor_forks.py:adoption`.

## Custody: the step hands its waits to the Switchboard

```mermaid
sequenceDiagram
    participant C as Conductor
    participant S as oc.sh step
    participant V as oc.sh switchboard return-arm
    participant L as ReturnLanes on the engine store (typed sb_watches / sb_commitments)
    participant W as oc_base_warm
    C->>S: one return page, run in the foreground when adopted
    S->>S: starts recorded with native ids, then _step_wait
    S->>S: return_loop_enabled(program)
    alt adopted
        S->>V: arm_returns with _return_arm_request, through oc_switchboard.run_verb
        V->>L: ReturnLanes.arm(request)
        L->>L: parse_then refuses a malformed then before any effect
        L->>L: one return_route watch per target, owner conductor:[ap:P]: each job, each then.waits entry as wait:KEY, a clock holder for scheduled work with no other target
        L->>L: typed owner_kind/owner_ref/target_kind/target_ref from address.parse_address; one live row per (owner, target, rule)
        L->>L: each page rule's target page planned once, _plan_page: its operation, input digest and jobs
        L->>L: each target commits only the starts whose after names it, after at rules stored once each as schedule items
        L->>L: each start's commitment stores seat_kind, parent_seat, model_pinned, pinned_model (zero argv sniff)
        L->>W: reconcile_warmth: one watch:ID claim per open watch
        L-->>S: receipts naming every target or the clock holder, armed or adopted; empty custody when there are no obligations
        S-->>C: Wait owner: Switchboard, waits.watches listed
    else not adopted, or custody not acknowledged for every target
        S-->>C: Wait owner: caller, arming_failure when arming was tried, bounded waits with their re-arm commands
    end
```

An identical repeat of the same arming adopts the earlier watches and commitments;
a different request under the same `(program, operation, label)` is an input
conflict with nothing written. The watch rows live in `sb_watches`, their typed `owner_kind`/`owner_ref` and
`target_kind`/`target_ref` columns beside the body; their body holds the armed requests, the episode claims, each
episode's snapshot and the processing cursor. A return-loop watch carries no `landing`, so the older
held-landing machinery never routes it.

A rule's `after` names the one target whose return it acts on: `job:KEY`,
`wait:KEY` (a `then.waits` entry, watched as its own target) or `rule:ID` (the
worker an earlier start or PAGE produced, armed on that worker's watch once its
start is established: `_chained_arm`, `chain_after_page`). Each target's arm
commits only the starts authored on its own return, with that target's session as
`$event_session`. A page rule's target page is planned at arming, so its PAGE later
runs, counts and labels under that page's own operation and jobs.

Sources: `scripts/conductor_bookkeeping.py:_step_wait,_return_arm_request,BookkeepingRuntime.arm_returns`;
`scripts/oc_switchboard.py:run_verb,main`;
`scripts/engine/switchboard/return_lanes.py:ReturnLanes.arm,_open_target,_commit_then,_commit_start,_schedule_authored_clock,_wait_targets,_page_rule_plans,_plan_page,ReturnLanes._chained_arm,ReturnLanes.chain_after_page,reconcile_warmth`.

## A return's route: lane 1, the slot and lane 2

```mermaid
flowchart TD
    PASS["Keeper pass: ReturnLanes.step, store and /proc only"] --> EV["ReturnLanes.event: one route_return action per completion episode"]
    EV --> SPAWN["return_actions.spawn: detached oc.sh switchboard return-action --id"]
    SPAWN --> CLAIM["return_actions.run: compare-and-set claim before any effect"]
    CLAIM --> RA["route_action: _snapshot, _establish_return_id, check return_outcome_available"]
    RA --> MATCH{"the rules whose after names this target, _names_target: extract_outcome, match_rule, an attention or failed end matches none"}
    MATCH -- "first match" --> L1["_matched: lane 1"]
    L1 --> NONE["none: queued line, handler script"]
    L1 --> REARM["rearm: watch kept, no paid re-arm"]
    L1 --> WAKE["wake: deliver, lane 2"]
    L1 --> PAGE["page: _fire_action, run_page child under the target page's plan, then chain_after_page"]
    L1 --> START["start: fire_start on its armed commitment, source watch settled"]
    L1 -- "Switchboard off, page or wake" --> SWOFF["_switched_off: nothing started or woken, the return's line queued"]
    MATCH -- "no match" --> B["_boundary"]
    B -- "Switchboard off for the program" --> SWOFF
    B -- "live" --> POL["_policy_map read fresh in the child"]
    POL -- "policy unreadable" --> L2["deliver: lane 2 with the reason"]
    POL -- "conductor_fork off" --> OFF["lane3_off: The fork lane is off."]
    OFF --> L2
    POL -- "otherwise" --> PROV["lane3_provider(sb): LANE3_PROVIDER"]
    PROV -- "none installed, or it fails" --> L2
    PROV --> ROUTE["provider.route(_context_map)"]
    ROUTE -- "conductor" --> L2
    ROUTE -- "owned" --> OWN["owned_return proves the action names this watch and return id"]
    OWN -- "holds" --> OWNED["episode state owned: nothing delivered, its owner settles it"]
    OWN -- "does not hold" --> L2
    NONE --> AFTER["publish_observations, then _warm"]
    L2 --> AFTER
    OWNED --> AFTER
    SWOFF --> AFTER
```

A rule matches fixed evidence (`note_last_line`, `native_last_line`,
`gate_record`, `wait`, `clock`) and runs exactly the armed action; it never reads
free prose or chooses a next step. Only the rules whose `after` names the
returning target are evaluated; an attention or failed end satisfies none
(`_unclean_end`), and lane 2's notice says why no rule matched. A start that
cannot run, a commitment that is no longer armed, a PAGE whose page cannot be
planned, or a matched kind with no dispatch goes back through `_boundary` with its
reason. A `return_start` commitment fires only from its matched rule, or re-armed
after that match (`ReturnLanes.rearmed`); `Switchboard._commitments` never fires it
on a raw turn end. While the Switchboard is off for the program a matched page or
wake and the boundary start and wake nothing: `_switched_off` records what would
have run and queues the return's line, and switching on replays nothing; a matched
start's own checks suspend its commitment instead. A mirrored (stage-1) watch only
records what it would have routed. Every effect happens in a detached action child
that claimed its row first; a dead child's row is settled from its receipts, never
run again. A relay target's watch reads the series' own state in the pass
(`_relay`): a running piece check is still work, an exposed stop or a finished
series is the return, and a dead owner gives one queued recovery line.

Sources: `scripts/engine/switchboard/return_lanes.py:ReturnLanes.step,ReturnLanes.event,ReturnLanes._relay,ReturnLanes.rearmed,route_action,_names_target,_unclean_end,_matched,_fire_action,_switched_off,_plan_page,page_action,_boundary,_context_map,owned_return,lane3_off,lane3_provider,_policy_map,_is_off,publish_observations`;
`scripts/engine/switchboard/__init__.py:Switchboard._commitments,Switchboard._rearmed`;
`scripts/engine/switchboard/return_actions.py:spawn,run,settle`;
`scripts/conductor_return_rules.py:parse_then,extract_outcome,match_rule,compile_then_start`.

## Lane 2: one notice to the current address

```mermaid
flowchart LR
    D["deliver(sb, program, text)"] --> M["the program's Meta view, fresh in a route child, the indexed view for the pass's own notices: acting_conductor"]
    M -- "a live bound Conductor" --> P["_prepare_notice, then sb._wake commits ONE Mail row on the injected mailbox<br/>(zero engine.msg import here, Guard 2; the digest and the Door wake are retired)"]
    P --> R{"wake receipt"}
    R -- "committed or pending" --> OK["episode handled, receipt kept"]
    R -- "refused or unproved" --> HOLD["_retain_delivery: held on the watch with its evidence"]
    M -- "UNKNOWN" --> U["_hold: held on the watch, never a death or a resend"]
    M -- "none live, or sealed" --> G["one keyed held line for the successor<br/>(sb_unsettled_episodes escalates at 600 s, +1800 s, +3600 s)"]
```

The address is `conductor:[ap:P]`, resolved at the send from Program Core's
qualified answer (the newest registry row bound to a session, only when that
session is live), so a new Conductor seated between observation and delivery
receives it. The Manager hears about a Conductor that is gone through the engine's
own `conductor_gone` route; lane 2 starts no successor and no fork.

The notice is `_notice_text`'s one paragraph, outcome first: what returned and why
it reached the Conductor, the return id (or why none is established), the target
and its output with the report's status, the source page, operation, label and
rule, the fixed fields read, and the unresolved work: each prepared alternative
still armed for the target with its cancel command, and the same operation's other
targets still running. The pass's own notices (a start that did not start, a
scheduled item suspended or unable to run) go through `ReturnLanes._tell` or
`_scheduling_failed`: the same delivery on the engine's indexed view, never a fresh
read inside the pass, held for nobody as one keyed line.

Sources: `scripts/engine/switchboard/return_lanes.py:deliver,_notice_text,_record_notice,_held_notice,_prepare_notice,_hold,_retain_delivery,_finish_delivery,ReturnLanes._tell,ReturnLanes._not_started,ReturnLanes._scheduling_failed`;
`scripts/engine/meta/rules.py:acting_conductor`.

**W2-B: the wake is a mailbox row.** `sb._wake` no longer reaches the Door: it commits one `Mail.send` (`kind='wake'`,
`when='now'`, one deterministic `sb:wake:…` key) on the mailbox injected into the `Switchboard` by the keeper — this
package never imports `engine.msg` (Guard 2), and `oc_switchboard.py` injects the same builder for the boards it
builds. A wake for a retired Conductor is addressed to its program; `Room.holds` cleanup in `owner_of`/`Watches.step`
and `sb_unsettled_episodes` carry the durable idle-unsettled escalation (`QUIET_GRACE = 600 s`, a `+1800 s` Conductor
notice in `("sb","msg")`, and a `+3600 s` or absent-holder Manager escalation; a positive settlement is never nudged).
`oc.sh card wait` takes its three participants in one order: `ProgramCards._locked` (`flock`) FIRST, the SQLite
`BEGIN IMMEDIATE` SECOND.

## The queue: quiet notes and the question's digest

```mermaid
flowchart TD
    subgraph LINES["Lines enter the engine's one digest, each under a deterministic source key"]
        RL["a rule's none, a fired action, a commitment outcome, a return while switched off"]
        RP["a relay recovery pointer"]
        HN["a held lane-2 notice"]
        NP["a quiet note's pointer"]
    end
    RL --> DQ["digest.add with _line_key: a repeat returns the first line"]
    RP --> DQ
    HN --> DQ
    NP --> DQ
    NOTE["oc.sh steer --note --note-id: oc_steer.run_note"] --> NV["oc.sh switchboard note: ReturnLanes.note"]
    NV --> REC["one Note record in the program's Working notes, read back, frozen"]
    NV --> NP
    IMM["a ruling, Dan's words, the inbox's relay, a relayed question"] --> NI["note_immediate: sent at once as an ordinary steer"]
    DQ --> CARRY{"the next message that reaches the Conductor"}
    CARRY --> C1["a Switchboard delivery: deliver"]
    CARRY --> C2["a program steer: oc_steer.program_digest"]
    CARRY --> C3["a successor's ignition"]
    CARRY --> C4["a question, adopted program only: QuestionDigest"]
    C4 --> QM["return-message: ReturnLanes.prepare_message, attachment kept in the ask ledger first"]
    QM --> QR["return-message-receipt: ReturnLanes.take_message on a delivered or pending receipt"]
```

A quiet note sends nothing: no Send, steer, prompt, resume or ask. It works in
every program. A question to an unadopted program's Conductor, or to an ordinary
worker, carries no digest and goes exactly as before. Lines are taken only on a
delivered or pending receipt; a refused or unknown send leaves them queued. There
is no queue cap, age drain or count-based wake.

**W2-B: the digest is retired; notes and questions are mailbox rows.** The diagram above is the U2 design and no longer
writes: `digest.add` is a no-op returning `0` and `sb_digest` takes no new row (the table is read-safe and drops in
W2-C), and the `Digest.attach`/`prepare`/`take` hooks the Door and `oc_steer` still inject mark nothing. `oc.sh steer
--note` now composes once and commits `Mail.send(..., kind='note', when='with_next', about='note:[ap:…]')` behind
`Mail.require_live()`, its record written through `meta_records`; `oc.sh ask` moved onto `Mail.send(..., kind='ask',
when='now', --wait)` with its Q&A in `msg_records` (`qa`/`qa_pointer`/`asker_pointer`) and first-settlement-wins:
whatever settles first — `Mail.answer(M)` or the asker's own-turn reply boundary — wins, and `state/asks/*.json` is
gone with `ask_dir`/`ledger_save`.

Sources: `scripts/engine/switchboard/return_lanes.py:ReturnLanes.note,ReturnLanes.prepare_message,ReturnLanes.take_message,_line_key,message_action`;
`scripts/engine/switchboard/digest.py:Digest.prepare,Digest.take`;
`scripts/oc_steer.py:run_note,note_immediate,program_digest`;
`scripts/oc_ask.py:QuestionDigest,digest_adopted`.

## Clock starts

```mermaid
sequenceDiagram
    participant A as ReturnLanes.arm
    participant K as Keeper pass, return_clock rule
    participant L as ReturnLanes.clock
    participant X as Action child
    participant C as Conductor
    A->>A: after at: one stored schedule item per rule, page or start only, on its own arm's watch
    A->>A: a start's commitment armed with no after-session, a page item keeps its target page's plan
    K->>L: due_items on or after the instant, a restart fires the same key once
    alt start item
        L->>L: fire_start through its commitment's own checks: switch, suspension, admission, one per socket, cap
    else page item, no Manager's word since arming
        L->>X: run_page child with the stored plan
    else page item after a Manager's word
        L->>L: item suspended, nothing run
    end
    L-->>C: a start or PAGE suspended by a Manager's word: one wake through _tell, naming confirm N or the page to step
    L-->>C: an item that cannot run: one lane-2 notice naming the failed check
```

No Conductor timer, `oc_timer` or background sleep is involved. `none`, `wake`
and `rearm` clock rules pass the grammar and are not scheduled. A start or PAGE
suspended at its firing by a Manager's word wakes its Conductor once, keyed by its
commitment or item, state and cause, as the engine's own suspension does; while
the Switchboard is off that line is queued for the Conductor's next message
instead. `confirm` or `resume` fires a suspended or held scheduled start once more
under the same key (`ReturnLanes.rearmed`); a suspended PAGE has no commitment, so
its line names the page to step. The item records what became of it: fired,
suspended, held or failed. A watch holding a waiting item stays open; a clock
holder closes once none of its items is waiting.

Sources: `scripts/engine/switchboard/return_lanes.py:ReturnLanes._schedule_authored_clock,ReturnLanes.schedule,ReturnLanes.clock,ReturnLanes.fire_start,ReturnLanes.rearmed,ReturnLanes._tell,ReturnLanes._scheduled_commitment,ReturnLanes._mark_scheduled,ReturnLanes._reflect_scheduled,ReturnLanes._scheduling_failed,_finish_delivery,due_items,return_clock_due`.

## Warmth: keeping the base from a cold wake

```mermaid
flowchart LR
    ARM["after ReturnLanes.arm"] --> RW["reconcile_warmth(sb, program)"]
    CHILD["end of every route child: _warm"] --> RW
    FORKS["the fork lane, after its page runs and its returns settle: _warm"] --> RW
    RW --> CUR["acting_conductor: the current Conductor's base"]
    CUR -- "native Claude cc-" --> RET["oc_base_warm.retain_wait: one watch:ID claim per open deliver-mode return watch"]
    CUR -- "OpenCode or Antigravity" --> NA["not applicable: native Claude sender"]
    CUR -- "UNKNOWN" --> NOMOVE["nothing moves"]
    RW --> REL["release_wait: claims on any other base, or for a closed watch"]
    RET --> TICK["oc_base_warm.tick_one: the only sender, one idle-only ping after 50 quiet minutes on the base's own clock"]
```

While an adopted program's watches are armed, its native Claude Conductor's base
stays eligible for the existing warmer, so the lane-2 wake that eventually reaches
it can read a warm cache instead of a cold one. Retention is measured, never
guaranteed. Warmth is maintenance, never a gate: a failure of `_warm` changes no
route. Claims move to a successor at the next arming, routed return or fork-lane
settlement; the keeper's pass never runs the reconciler.

Sources: `scripts/engine/switchboard/return_lanes.py:reconcile_warmth,_wait_claims,_warm`;
`scripts/engine/switchboard/conductor_forks.py:ForkLane._phase_execute,ForkLane._settle_returns`;
`scripts/oc_base_warm.py:retain_wait,release_wait,tick_one,INTERVAL`.

## W2-B inbox batch reply separation & return mirror

```mermaid
flowchart LR
    MGR["Manager Batch Reply<br/>room batch settle / batch._settle<br/>(atomic offer_wrapper.py exit.json)"]
    TX_ENQ["ONE Store.write(('seats','msg')) tx<br/>OUTBOX_WRITES + injected mail.send(..., tx=tx)"]
    SBR["seats_batch_replies<br/>(batch_id, item_id) + idx(message_id)<br/>reply_state='answered_enqueued'"]
    ITEM_A["seats_items[n]<br/>state='answered' (exits queue.OPEN forever)"]
    ITEM_U["seats_items[n] (unanswered, message_id IS NULL)<br/>unanswered_asked += 1 (held=0)<br/>cap MAX_UNANSWERED_REASKS=3 → stalled_unanswered<br/>(queue.RETAIN_UNTIL_CLEARED until dismiss/requeue)"]
    MSG["msg_messages (M)<br/>key=batch:B:item:n:hash · program=[ap:P]<br/>(W2-A 30d body / 90d row retention)"]
    MW["MailWorker + Mail.step (5 s)"]
    LIVE["LIVE / SEND_BUSY retry<br/>or LANDED program→Conductor<br/>or pending(waiting_for='no_live_holder')"]
    RET["Standalone NOT_LIVE → Mail.settle<br/>extra_modules=('seats',), mirror_fn=batch.on_mail_returned<br/>1 ('msg','seats') tx: returned + delivery_returned<br/>+ 1 notice (inline answer + room mail M --body within 30d)"]
    MGR -->|"parsed answer line"| TX_ENQ
    MGR -->|"genuinely no answer line"| ITEM_U
    TX_ENQ --> SBR & ITEM_A & MSG
    MSG --> MW
    MW -->|"program-owned or live"| LIVE
    MW -->|"standalone landed"| RET
```

A Manager's reply settles a batch: its answer line enqueues the reply once in the same `("seats","msg")` transaction
that marks the item `answered` and records `seats_batch_replies`, while a reply with genuinely no answer line counts
once against `MAX_UNANSWERED_REASKS` and then stalls for a human. A landed standalone worker's message returns to its
sender through `Mail.settle` and `batch.on_mail_returned`, in one `("msg","seats")` transaction, with one notice.

Sources: `scripts/engine/seats/batch.py` (`_settle`, `on_mail_returned`, `advance`), `scripts/engine/seats/queue.py`
(`OPEN`, `RETAIN_UNTIL_CLEARED`), `scripts/engine/msg/worker.py` (`MailWorker.take`, `deliver`, `_dispose_unlive`),
`scripts/engine/msg/store.py` (`Mail.settle`), `scripts/oc_inbox_agent.py` (`seats`, `dismiss`, `requeue`),
`scripts/oc_room.py`.
