# The Conductor fork lane: lane 3 of the return loop

**Beacon tags:** `opc-engine`, `opc-claude-seats`.
**Scope:** the provider in the return loop's lane-3 slot: how a return the
Conductor wrote no rule for is selected for a Conductor fork, the one handling
action that carries it, the return proof and the native doors, the one page each
action settles, and retry and hand-back. Custody, lanes 1 and 2 and the queue are
on [the return loop](opc-return-loop.md).

As built at companion main `50181da5`; a later piece updates these diagrams.
These are source facts, not an attestation of the code loaded by resident services.

## The seam in lane 3

```mermaid
flowchart TD
    B["return_lanes._boundary: no rule matched"] --> OFF{"_is_off(conductor_fork)"}
    OFF -- "off or YAML false" --> L3OFF["lane3_off: lane 2, The fork lane is off."]
    OFF -- "any other value, or absent" --> SLOT["lane3_provider: LANE3_PROVIDER = engine.switchboard.conductor_forks:ForkLane"]
    SLOT --> ROUTE["ForkLane.route(context)"]
    ROUTE --> AD{"ForkLane._adoption: adoption, return_loop_adopted"}
    AD -- "not adopted" --> L2["route conductor: lane 2 with the reason"]
    AD -- "adopted" --> SEL["conductor_fork_policy.select_fork, unmeasured first"]
    SEL -- "heavy and an observation unavailable" --> MEAS["select_fork again, measured: _base_context, _output_size"]
    SEL -- "not eligible" --> L2
    MEAS -- "not eligible" --> L2
    SEL -- "eligible" --> CL["ForkLane._claim, _create"]
    MEAS -- "eligible" --> CL
    CL --> ROW["actions.intend fork_return, rule fork:CORE:hash, evidence annotated, intend_once"]
    ROW --> OWNED["route owned with the action id"]
    OWNED --> CHECK["return_lanes.owned_return: the action names this watch and return id"]
    CHECK -- "holds" --> EP["episode owned: no lane-2 delivery, the action settles it"]
    CHECK -- "does not hold" --> L2
```

`off` is decided before any provider is imported. Every other path into lane 3
asks the provider, and the provider sends an unadopted program straight back to
lane 2 before any selection, live read or claim. Answering `owned` happens only
after the handling action's row and once key are durable; any failure before
that leaves lane 2 responsible. The same episode again joins its existing action.

Sources: `scripts/engine/switchboard/return_lanes.py:_boundary,_is_off,lane3_off,lane3_provider,LANE3_PROVIDER,owned_return,_context_map`;
`scripts/engine/switchboard/conductor_forks.py:ForkLane.route,ForkLane._adoption,ForkLane._selection_context,ForkLane._base_context,ForkLane._output_size,ForkLane._claim,ForkLane._create,adoption`.

## The dial

```mermaid
flowchart TD
    RAW["policy conductor_fork"] --> NORM["normalize_mode: absent or on or true = heavy, false = off, else off, heavy or all"]
    NORM -- "off" --> NO["not eligible: the ordinary Conductor route"]
    NORM --> PRE{"adopted and provider installed, otherwise eligible, hint act not HANDOVER"}
    PRE -- "no" --> NO
    PRE -- "all" --> YES["eligible"]
    PRE -- "heavy" --> CTX{"measured base context below 0.45"}
    CTX -- "no, or unavailable" --> NO
    CTX -- "yes" --> SIG{"at least one heavy-return signal"}
    SIG -- "authored hint route fork" --> YES
    SIG -- "output subtree at least 30,000 UTF-8 bytes" --> YES
    SIG -- "current outcome blocked, contract or PARTIAL, or a verdict with findings" --> YES
    SIG -- "none" --> NO
```

A scoped dial is consumed only as a selection the existing reader already
established for this return. The selection never reads free prose or guesses a
difficulty. `select_fork_level` keeps the base's model and raises the variant by
one supported step, with an `xhigh` floor, only for a blocked or contract outcome
or an explicit prior stop; otherwise the fork inherits the base's level.

Sources: `scripts/conductor_fork_policy.py:select_fork,select_fork_level,normalize_mode,parse_on_return,MODES,HEAVY_CONTEXT,HEAVY_BYTES`.

## One handling action, one phase at a time

```mermaid
stateDiagram-v2
    [*] --> queued: ForkLane._create
    queued --> arm: _phase_queued assembles the packet
    arm --> launch: _phase_arm reserves the candidate and nonce, proof binds it
    launch --> running: the door returns a native id
    launch --> launch_unknown: create or send outcome unknown
    launch_unknown --> running: the door settles the same id
    running --> page: the fork ended with a CONDUCTOR PAGE line
    page --> execute: _validate_page holds
    execute --> delta: the page's bookkeeping operation completed
    delta --> settle: one keyed digest line
    settle --> wake: episodes handled
    wake --> settled: named wake delivered, a fork_batch wake, or none
    launch --> retry_or_hand_back: refused
    running --> retry_or_hand_back: failed, or ended without a page
    page --> retry_or_hand_back: not this action's page
    retry_or_hand_back --> arm: attempt 1 failed, the one retry
    retry_or_hand_back --> page: a page that attempt already landed is adopted
    retry_or_hand_back --> handed_back: refused, or attempt 2 failed
    execute --> handed_back: still not completed after one resume
    settled --> [*]
    handed_back --> [*]
```

The chain runs only in the return loop's detached action child
(`oc.sh switchboard return-action --id`), as the registered `fork_return`
handler. Each phase either advances once or leaves the action pending for the
existing settler: a base whose turn is open, a fork still running or unknown
after one bounded observation (`FORK_WAIT_S`, 540 seconds), or a held wake. A
program's oldest unfinished action is its one head; every other action of the
program waits behind it with its once key durable and no child running.

Sources: `scripts/engine/switchboard/conductor_forks.py:action,ForkLane.step_action,ForkLane._phase_queued,ForkLane._phase_arm,ForkLane._phase_launch,ForkLane._phase_running,ForkLane._phase_page,ForkLane._phase_execute,ForkLane._phase_delta,ForkLane._phase_settle,ForkLane._phase_wake,ForkLane._attempt_done,ForkLane._transfer,ForkLane._finish,head,waiting_behind,FORK_WAIT_S,ATTEMPTS`;
`scripts/engine/switchboard/return_actions.py:ACTION_KINDS,settle`.

## The return proof and the doors

```mermaid
sequenceDiagram
    participant A as ForkLane chain
    participant S as Engine store
    participant D as oc_seat.start_return_conductor_fork
    participant R as conductor_fork_return
    participant N as Native fork
    A->>A: _phase_arm: select_fork_level, candidate and one-use nonce reserved
    A->>S: _write_arm: return_fork in the first return watch's body, phase armed
    A->>S: ForkLane.proof binds the candidate once, an identical repeat adopts
    A->>D: _phase_launch with the action id
    D->>R: resolve_return_action reads the arm read-only
    alt the base's turn is open
        D-->>A: conductor_fork_return.Pending: no attempt spent, the action stays pending
    else Claude base
        D->>R: action_receipts: a retained id for this attempt is adopted or reported unknown, never relaunched
        D->>N: launch with proof_facts as the return proof and the return labels, first message conductor_fork_return_prompt with the stored packet
    else OpenCode base
        D->>N: oc_manager_fork.start_conductor_return behind the same interface
    end
    D-->>A: execution_id, or adopted on replay
```

The proof carries identity facts only and has no TTL: a settled action or a
superseded attempt invalidates it by identity, and a different candidate for the
same attempt is an input conflict. A lost launch reply keeps the allocated id, so
a replay queries that id and never creates a second fork. Outside callers reach
the proof through `oc.sh switchboard return-fork-proof`, a thin adapter over
`ForkLane.proof`.

A Conductor's own manual self-fork joins the same lane in an adopted program:
`oc_seat.start_conductor_fork` asks `ForkLane.manual_entry` for the episodes lane 2
delivered to the base's current input; with some, and the program adopted,
`transfer_manual` moves them into the program's handling action, the manual door
launches attempt 1 itself and records it (`manual_launched`), and any retry goes
through the return door. With none, or an unadopted program, the manual fork is
unchanged.

Sources: `scripts/engine/switchboard/conductor_forks.py:ForkLane._phase_arm,ForkLane._write_arm,ForkLane.proof,ForkLane._launch,ForkLane._manual_door_launch,ForkLane.manual_entry,ForkLane.transfer_manual,ForkLane.manual_launched,delivered_to`;
`scripts/conductor_fork_return.py:resolve_return_action,proof_facts,action_receipts,conductor_fork_return_prompt,Pending`;
`scripts/oc_seat.py:start_return_conductor_fork,start_conductor_fork`;
`scripts/oc_manager_fork.py:start_conductor_return`;
`scripts/oc_switchboard.py:main`.

## One page per action

```mermaid
flowchart TD
    FIN["the fork's final message: CONDUCTOR PAGE line"] --> VAL["ForkLane._validate_page"]
    VAL --> P1["conductor_bookkeeping.parse_return_page: the six sections and the run envelope"]
    VAL --> P2["producer kind fork, base_session this action's base"]
    VAL --> P3["conductor_fork_return mapping in Decided, read by _record: same action, attempt and ordered returns"]
    VAL --> P4["wake one of none, halt, manager, dan, unit, wave, a question only for manager or dan"]
    P1 --> RUN["_run_operation: the return loop's _invoke_operation, the page's one execute_step operation"]
    P2 --> RUN
    P3 --> RUN
    P4 --> RUN
    RUN --> STARTS["_start_rows: one start_seat row per job, targeted at the job's socket"]
    RUN --> DELTA["_publish_delta: digest.add key fork:ID:delta"]
    DELTA --> SET["_settle_returns: handler fork, fork_session, base_session, fork_call_ids when the usage join was read"]
    SET --> WAKE{"_phase_wake"}
    WAKE -- "a named wake" --> NOTICE["_resume_notice through the Door, with the question when there is one"]
    WAKE -- "none, and pending fork deltas reach fork_batch" --> BATCH["one batch wake, default fork_batch 3"]
    WAKE -- "none, below fork_batch" --> QUIET["done: the deltas wait in the queue"]
```

The fork reads and judges; the engine only carries its page. Nothing is
re-parsed by a second grammar: the page is the ordinary return page of
[conductor-bookkeeping.md](../conductor-bookkeeping.md), executed by the bookkeeping's
own executor (`execute_step`; resumed once if its outcome is not yet completed). Every wake
goes through the return loop's notice path and the Door; there is no private
queue, poller, timer or starter.

Sources: `scripts/engine/switchboard/conductor_forks.py:PAGE_LINE,WAKES,FORK_BATCH,ForkLane._validate_page,ForkLane._run_operation,ForkLane._start_rows,ForkLane._publish_delta,ForkLane._settle_returns,ForkLane._wake_text,ForkLane._notice,fork_calls`;
`scripts/conductor_bookkeeping.py:parse_return_page,_record`;
`scripts/engine/switchboard/return_lanes.py:_invoke_operation,_finish_page_jobs,_resume_notice`.

## Retry and fallback

| What happened | What the chain does |
|---|---|
| The door refused: nothing started | No retry. The return is handed back to the base with the exact refusal. |
| Attempt 1 failed, or ended without a page | The one automatic retry (`ATTEMPTS = 2`): a fresh candidate, and a packet naming what the earlier attempt produced. |
| A failed attempt had already landed its page | That page is found, validated as this action's and attempt's, and adopted; it is never judged again. |
| Attempt 2 failed | Handed back: one notice to the base naming the returns, every attempt and the failure. No third attempt and no replacement fork. |
| The launch's outcome is unknown | `launch_unknown`: the candidate and owner are kept, one notice is queued, and only the door settles the same id. Nothing is relaunched. |
| The base's turn is open | Pending: no attempt is spent; the action waits for that turn. |
| The page is valid but its bookkeeping operation is not completed after one resume | Handed back with the page kept and the operation's receipt named. |
| The hand-back notice cannot be delivered | Pending with the reason; the episodes stay owned until it is delivered. |

Handing back settles the episodes as the base's (handler `Conductor`) and frees
the program's head for its next queued action.

Sources: `scripts/engine/switchboard/conductor_forks.py:ForkLane._attempt_done,ForkLane._find_page,ForkLane._attempt_packet,ForkLane._unknown_launch,ForkLane._transfer,ForkLane._finish,landed_pages`.

## The packet

`ForkLane._packet` assembles, once per action: the return's output note with its
SHA-256; the current baton whole; the decisions queued since the base's last
accepted delivery (read, not taken); the previous job's *For the next seat*
section from the thread's page; and a closing line saying the act's mechanical
material is not assembled by the engine here, so the fork reads what the act
needs as its index directs. A section that cannot be read is named as a gap,
never left looking complete. The door wraps the stored packet unchanged in the
fork's one first message (`conductor_fork_return_prompt`): the fork's identity as
the current Conductor for those returns above it, and below it the one work
instruction (judge the return, write one return page, stop) ending in the
`CONDUCTOR PAGE · [ap:PAGE]` transport line.

Sources: `scripts/engine/switchboard/conductor_forks.py:ForkLane._packet,ForkLane._state,ForkLane._read`;
`scripts/conductor_fork_return.py:conductor_fork_return_prompt`.
