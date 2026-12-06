# The Conductor's return loop: custody, lanes 1 and 2, the queue and clock starts

**Beacon tags:** `opc-engine`, `opc-basic`, `opc-claude-seats`.
**Scope:** how a program that has adopted the return loop hands its Conductor's
waits to the Switchboard, how each completed return is routed (a rule the
Conductor armed, or the current Conductor with its queue), the quiet-note and
question-digest queue, scheduled starts and the warmth of armed waits. The fork
lane behind the lane-3 slot has its own page: [the fork lane](opc-fork-lane.md).
Operator reference: [conductor-return-loop.md](../conductor-return-loop.md).

As built at companion main `50181da5`; a later piece updates these diagrams.
These are source facts, not an attestation of the code loaded by resident services.

## The adoption rule

```mermaid
flowchart TD
    POL["Program policy field: return_loop adopted"] --> RULE["conductor_return_rules.return_loop_adopted(policy, switch)"]
    SW["oc.sh switchboard return-status --json: the switch field"] --> LIVE["return_loop_live(switch): opted in, not off, stage 2"]
    LIVE --> RULE
    READ["conductor_bookkeeping._context: quick policy, root policy, else StageConfiguration"] --> POL
    RULE --> STEP["BookkeepingRuntime.return_loop_enabled: oc.sh step"]
    RULE --> ASK["oc_ask.digest_adopted: the question's digest"]
    RULE --> FORK["conductor_forks.adoption: the fork lane"]
    RULE -. "false" .-> OLD["Unadopted: then and on_return stored unexecuted, caller-owned background wait, no question digest"]
```

Adoption is one function with three callers. Each reads the switch first and the
policy only when the switch is live; a missing or unreadable field, an unknown
switch or a failed read is simply not adopted, with no refusal and no warning. The
stage-2 switch alone never adopts, and nothing in the code writes the policy field.

Sources: `scripts/conductor_return_rules.py:return_loop_adopted,return_loop_live`;
`scripts/conductor_bookkeeping.py:BookkeepingRuntime.return_loop_enabled,_context`;
`scripts/oc_ask.py:digest_adopted,QuestionDigest`;
`scripts/engine/switchboard/conductor_forks.py:adoption`.

## Custody: the step hands its waits to the Switchboard

```mermaid
sequenceDiagram
    participant C as Conductor
    participant S as oc.sh step
    participant V as oc.sh switchboard return-arm
    participant L as ReturnLanes on the engine store
    participant W as oc_base_warm
    C->>S: one return page, run in the foreground when adopted
    S->>S: starts recorded with native ids, then _step_wait
    S->>S: return_loop_enabled(program)
    alt adopted
        S->>V: arm_returns with _return_arm_request, through oc_switchboard.run_verb
        V->>L: ReturnLanes.arm(request)
        L->>L: parse_then refuses a malformed then before any effect
        L->>L: one return_route watch per target, owner conductor:[ap:P]
        L->>L: one return_start commitment per authored start, schedule items stored
        L->>W: reconcile_warmth: one watch:ID claim per open watch
        L-->>S: receipts naming every target, armed or adopted
        S-->>C: Wait owner: Switchboard, waits.watches listed
    else not adopted, or custody not acknowledged for every target
        S-->>C: Wait owner: caller, arming_failure when arming was tried, bounded waits with their re-arm commands
    end
```

An identical repeat of the same arming adopts the earlier watches and commitments;
a different request under the same `(program, operation, label)` is an input
conflict with nothing written. The watch rows live in `sb_watches`; their body
holds the armed requests, the episode claims, each episode's snapshot and the
processing cursor. A return-loop watch carries no `landing`, so the older
held-landing machinery never routes it.

Sources: `scripts/conductor_bookkeeping.py:_step_wait,_return_arm_request,BookkeepingRuntime.arm_returns`;
`scripts/oc_switchboard.py:run_verb,main`;
`scripts/engine/switchboard/return_lanes.py:ReturnLanes.arm,_open_target,_commit_then,_commit_start,_schedule_authored_clock,reconcile_warmth`.

## A return's route: lane 1, the slot and lane 2

```mermaid
flowchart TD
    PASS["Keeper pass: ReturnLanes.step, store and /proc only"] --> EV["ReturnLanes.event: one route_return action per completion episode"]
    EV --> SPAWN["return_actions.spawn: detached oc.sh switchboard return-action --id"]
    SPAWN --> CLAIM["return_actions.run: compare-and-set claim before any effect"]
    CLAIM --> RA["route_action: _snapshot, _establish_return_id, check return_outcome_available"]
    RA --> MATCH{"each arm's then rules: extract_outcome, match_rule"}
    MATCH -- "first match" --> L1["_matched: lane 1"]
    L1 --> NONE["none: queued line, handler script"]
    L1 --> REARM["rearm: watch kept, no paid re-arm"]
    L1 --> WAKE["wake: deliver, lane 2"]
    L1 --> PAGE["page: _fire_action, run_page child"]
    L1 --> START["start: fire_start on its armed commitment"]
    MATCH -- "no match" --> B["_boundary: _policy_map read fresh in the child"]
    B -- "policy unreadable" --> L2["deliver: lane 2 with the reason"]
    B -- "conductor_fork off" --> OFF["lane3_off: The fork lane is off."]
    OFF --> L2
    B -- "otherwise" --> PROV["lane3_provider(sb): LANE3_PROVIDER"]
    PROV -- "none installed, or it fails" --> L2
    PROV --> ROUTE["provider.route(_context_map)"]
    ROUTE -- "conductor" --> L2
    ROUTE -- "owned" --> OWN["owned_return proves the action names this watch and return id"]
    OWN -- "holds" --> OWNED["episode state owned: nothing delivered, its owner settles it"]
    OWN -- "does not hold" --> L2
    NONE --> AFTER["publish_observations, then _warm"]
    L2 --> AFTER
    OWNED --> AFTER
```

A rule matches fixed evidence (`note_last_line`, `native_last_line`,
`gate_record`, `wait`, `clock`) and runs exactly the armed action; it never reads
free prose or chooses a next step. A start that cannot run, a commitment that is
no longer armed, or a matched kind with no dispatch goes back through
`_boundary` with its reason. Every effect happens in a detached action child that
claimed its row first; a dead child's row is settled from its receipts, never run
again. A relay target's watch reads the series' own state in the pass
(`_relay`): a running piece check is still work, an exposed stop or a finished
series is the return, and a dead owner gives one queued recovery line.

Sources: `scripts/engine/switchboard/return_lanes.py:ReturnLanes.step,ReturnLanes.event,ReturnLanes._relay,route_action,_matched,_fire_action,_boundary,_context_map,owned_return,lane3_off,lane3_provider,_policy_map,_is_off,publish_observations`;
`scripts/engine/switchboard/return_actions.py:spawn,run,settle`;
`scripts/conductor_return_rules.py:parse_then,extract_outcome,match_rule,compile_then_start`.

## Lane 2: one notice to the current address

```mermaid
flowchart LR
    D["deliver(sb, program, text)"] --> M["sb.meta.program(fresh=True), acting_conductor"]
    M -- "a live bound Conductor" --> P["_prepare_notice, then sb._wake through the Door with the digest attached"]
    P --> R{"wake receipt"}
    R -- "delivered or pending" --> OK["episode handled, receipt kept"]
    R -- "refused or unproved" --> HOLD["_retain_delivery: held on the watch with its evidence"]
    M -- "UNKNOWN" --> U["_hold: held on the watch, never a death or a resend"]
    M -- "none live, or sealed" --> G["digest.add held=True: one keyed line for the successor"]
```

The address is `conductor:[ap:P]`, resolved at the send from Program Core's
qualified answer (the newest registry row bound to a session, only when that
session is live), so a new Conductor seated between observation and delivery
receives it. The Manager hears about a Conductor that is gone through the engine's
own `conductor_gone` route; lane 2 starts no successor and no fork.

Sources: `scripts/engine/switchboard/return_lanes.py:deliver,_record_notice,_held_notice,_prepare_notice,_hold,_retain_delivery,_finish_delivery`;
`scripts/engine/meta/rules.py:acting_conductor`.

## The queue: quiet notes and the question's digest

```mermaid
flowchart TD
    subgraph LINES["Lines enter the engine's one digest, each under a deterministic source key"]
        RL["a rule's none, a fired action, a commitment outcome"]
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
    A->>A: after at: one stored schedule item per rule, page or start only
    K->>L: due_items on or after the instant, a restart fires the same key once
    alt start item
        L->>L: fire_start through its commitment's own checks: switch, suspension, admission, one per socket, cap
    else page item
        L->>X: run_page child with the stored plan
    end
    L-->>C: an item that cannot run: one lane-2 notice naming the failed check
```

No Conductor timer, `oc_timer` or background sleep is involved. `none`, `wake`
and `rearm` clock rules pass the grammar and are not scheduled. A held or
suspended scheduled start is not fired again by `confirm` or `resume`; its line
is queued for the Conductor.

Sources: `scripts/engine/switchboard/return_lanes.py:ReturnLanes._schedule_authored_clock,ReturnLanes.clock,ReturnLanes.fire_start,ReturnLanes._scheduling_failed,due_items,return_clock_due`.

## Warmth: keeping the base from a cold wake

```mermaid
flowchart LR
    ARM["after ReturnLanes.arm"] --> RW["reconcile_warmth(sb, program)"]
    CHILD["end of every route child: _warm"] --> RW
    RW --> CUR["acting_conductor: the current Conductor's base"]
    CUR -- "native Claude cc-" --> RET["oc_base_warm.retain_wait: one watch:ID claim per open deliver-mode return watch"]
    CUR -- "OpenCode" --> NA["not applicable: native Claude sender"]
    CUR -- "UNKNOWN" --> NOMOVE["nothing moves"]
    RW --> REL["release_wait: claims on any other base, or for a closed watch"]
    RET --> TICK["oc_base_warm.tick_one: the only sender, one idle-only ping after 50 quiet minutes on the base's own clock"]
```

While an adopted program's watches are armed, its native Claude Conductor's base
stays eligible for the existing warmer, so the lane-2 wake that eventually reaches
it can read a warm cache instead of a cold one. Retention is measured, never
guaranteed. Warmth is maintenance, never a gate: a failure of `_warm` changes no
route. Claims move to a successor at the next arming or routed return; the
keeper's pass never runs the reconciler.

Sources: `scripts/engine/switchboard/return_lanes.py:reconcile_warmth,_wait_claims,_warm`;
`scripts/oc_base_warm.py:retain_wait,release_wait,tick_one,INTERVAL`.
