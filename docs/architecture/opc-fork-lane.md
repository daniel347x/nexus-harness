# The Conductor fork lane: lane 3 of the return loop

**Beacon tags:** `opc-fork-lane`, `opc-engine`, `opc-claude-seats`.
**Scope:** the provider in the return loop's lane-3 slot: how a return the
Conductor wrote no rule for is selected for a Conductor fork, the one handling
action that carries it, the return proof and the native doors, the one page each
action settles, and retry and hand-back, plus Manager fork reports and seat-role /
launch-mode registries. Custody, lanes 1 and 2 and the queue are on
[the return loop](opc-return-loop.md); Claude start admission, quota/cap sources,
Manager fork counting, host PreToolUse vs `can_use_tool` paths, and the full
self-fork invocation proof path are drawn in
[Claude seats](opc-claude-seats.md).

These are source facts at the paths below, not an attestation of the code loaded
by resident services.

## The seam in lane 3

```mermaid
flowchart TD
    B["return_lanes._boundary: no rule matched"] --> LIVE{"the Switchboard live for the program"}
    LIVE -- "off" --> SWOFF["_switched_off: no provider called, nobody woken, the return's line queued"]
    LIVE -- "live" --> POL["_policy_map, read fresh in the child"]
    POL -- "unreadable" --> L2
    POL --> OFF{"_is_off(conductor_fork)"}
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

While the Switchboard is off for the program, the boundary calls no provider at
all. `off` is decided before any provider is imported. Every other path into lane 3
asks the provider, and the provider sends an unadopted program straight back to
lane 2 before any selection, live read or claim. Answering `owned` happens only
after the handling action's row and once key are durable; any failure before
that leaves lane 2 responsible. The same episode again joins its existing action.
The ReturnContext's `current` fields (`_current_fields`: the output's landing, a
relay's terminal reason, the last gate record's verdict, findings and outcome) feed
the dial's third heavy signal.

Sources: `scripts/engine/switchboard/return_lanes.py:_boundary,_switched_off,_policy_map,_is_off,lane3_off,lane3_provider,LANE3_PROVIDER,owned_return,_context_map,_current_fields`;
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
    launch --> launch: boundary moved, _rebind re-arms the same attempt, none spent
    launch --> launch_unknown: create or send outcome unknown
    launch_unknown --> running: the door settles the same id
    running --> page: the fork ended with a CONDUCTOR PAGE line
    page --> execute: _validate_page holds
    execute --> delta: the page's bookkeeping operation completed
    delta --> settle: one keyed digest line
    settle --> wake: episodes handled, handling slot released
    wake --> settled: named wake delivered, a fork_batch wake, or none
    wake --> wake: held or unknown, original decision and native identity retained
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
existing settler: a base whose turn is open, a manual attempt 1 waiting for its own
door's call, a fork still running or unknown after one bounded observation
(`FORK_WAIT_S`, 540 seconds), or a held wake. A base that settled but whose
history moved past the arm before any fork was made (the OpenCode door's
`BoundaryMoved`) is re-armed on its current boundary for the same attempt
(`_rebind`); an unchanged or unreadable boundary stays pending. A program's oldest
unfinished handling action is its one head; every other handling action waits
behind it with its once key durable and no child running. A settled page's pending
wake reconciles independently and holds no handling slot. An existing wake intent
is still reconciled if another real delivery takes the queued deltas first; an
unsent held batch whose deltas were taken needs no later wake.

Sources: `scripts/engine/switchboard/conductor_forks.py:action,ForkLane.step_action,ForkLane._phase_queued,ForkLane._phase_arm,ForkLane._phase_launch,ForkLane._rebind,ForkLane._phase_running,ForkLane._phase_page,ForkLane._phase_execute,ForkLane._phase_delta,ForkLane._phase_settle,ForkLane._phase_wake,ForkLane._attempt_done,ForkLane._transfer,ForkLane._finish,head,waiting_behind,FORK_WAIT_S,ATTEMPTS`;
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
    A->>S: _write_arm: return_fork in the first return watch's body, a manual retry's on the action's own row, phase armed
    A->>S: ForkLane.proof binds the candidate once, an identical repeat adopts
    A->>D: _phase_launch with the action id
    D->>R: resolve_return_action reads the arm read-only: a live watch's body, else a manual action's retry arm on its own row
    alt the base's turn is open
        D-->>A: conductor_fork_return.Pending: no attempt spent, the action stays pending
    else Claude base
        D->>R: action_receipts: a retained id for this attempt is adopted or reported unknown, never relaunched
        D->>N: launch with proof_facts as the return proof and the return labels, first message conductor_fork_return_prompt with the stored packet
    else Antigravity base
        D->>N: _start_return_conductor_fork_agy: oc_agy.fork of the idle base with the return labels and receipts, the same first message
    else OpenCode base
        D->>N: oc_manager_fork.start_conductor_return behind the same interface
        D-->>A: a settled base whose history moved past the arm: BoundaryMoved, the chain re-binds
    end
    D-->>A: execution_id, or adopted on replay
```

The proof carries identity facts only and has no TTL: a settled action or a
superseded attempt invalidates it by identity, and a different candidate for the
same attempt is an input conflict. A lost launch reply keeps the allocated id, so
a replay queries that id and never creates a second fork. Outside callers reach
the proof through `oc.sh switchboard return-fork-proof`, a thin adapter over
`ForkLane.proof`.

A Conductor's own manual self-fork first requires its local, index-only `Room.holds`
authority (exit 5 on retirement or unreadable authority), never a Workflowy registry
fallback. **Self-fork invocation proof differs by runtime** (drawn in full in
[opc-claude-seats.md](opc-claude-seats.md) §2): Claude's `oc_seat.start_conductor_fork`
proves the calling Bash invocation via `oc_seat.manager_fork_call` (JSONL transcript-tail
search over `1/8/64 MiB`, `600 s` max age, `2 s/5 s` settle, `0.25 s/120 s` poll,
`labels.fork_call` claim skip, and `subagents/*.jsonl` scan) and launches with
`role="worker"`, generation-scoped `CC_CONTEXT_BINDING`, and `fork_source: "conductor"`
label; Antigravity's `_start_conductor_fork_agy` skips `manager_fork_call` and uses
`AGY_CONTEXT_BINDING` with call key `agy:<last_input_uuid>`; OpenCode's
`oc_manager_fork.start_conductor` proves the calling shell via `call_proof` (`own_shell`
PID ancestry + `shellID` in settled assistant history). It joins the same lane in an adopted program, on
Claude, Antigravity and OpenCode alike: `oc_seat._manual_transfer` submits the
current wake through `switchboard return-fork-manual`, whose `ForkLane.manual_entry`
selects exactly the episodes lane 2 delivered to that input. `transfer_manual`
retains their complete contexts, previous instructions and current policy,
including `fork_batch`. The call waits only for that action's serial turn
(`_wait_manual_turn`), launches attempt 1 itself with the common page prompt and
records it through the same verb (`manual_launched`), then returns without its own
completion wait or base doorbell. Its automatic retry goes through the return door,
reading the retry arm the chain wrote on the action's own row (its lane-2 watch
closed at delivery). The engine owns page settlement and every named or batch
wake. The seat process never opens an engine-store connection. With nothing
delivered, or an unadopted program, the manual fork and its caller-owned wait are
unchanged.

Sources: `scripts/engine/switchboard/conductor_forks.py:ForkLane._phase_arm,ForkLane._write_arm,ForkLane.proof,ForkLane._launch,ForkLane._manual_door_launch,ForkLane.manual_entry,ForkLane.transfer_manual,ForkLane.manual_record,ForkLane.manual_launched,delivered_to,has_deliveries,manual_attempt_of`;
`scripts/conductor_fork_return.py:resolve_return_action,_engine_arm,_manual_action_arm,proof_facts,action_receipts,conductor_fork_return_prompt,Pending,BoundaryMoved`;
`scripts/oc_seat.py:manager_fork_call,fork_precheck,live_manager_forks,start_return_conductor_fork,_start_return_conductor_fork_claude,_start_return_conductor_fork_agy,start_conductor_fork,_manual_transfer,_manual_fork_call,_wait_manual_turn,_start_adopted_manual_fork,_start_adopted_manual_fork_agy,cmd_fork_self`;
`scripts/oc_manager_fork.py:call_proof,start_lock,start_conductor_return,start_conductor`;
`scripts/oc_switchboard.py:_return_fork_manual,main`.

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
    RUN --> WARM["_warm: the page's newly armed watches retain the base"]
    RUN --> DELTA["_publish_delta: digest.add key fork:ID:delta"]
    DELTA --> SET["_settle_returns: handler fork, fork_session, base_session and fork_cost_fields: entry, fork_attempts, the call-id union, a named gap for an attempt with no join"]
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
queue, poller, timer or starter. Settlement writes the action's whole fork cost
into each episode's `returns.jsonl` record (`fork_cost_fields`): its entry
(`automatic` or `manual`, a manual one with the lane-2 first look's input), every
launched attempt with its session, outcome and paid-call join or named gap, and
the union of their call ids; a hand-back carries the same fields beside the base's
own Door receipt.

Sources: `scripts/engine/switchboard/conductor_forks.py:PAGE_LINE,WAKES,FORK_BATCH,ForkLane._validate_page,ForkLane._run_operation,ForkLane._phase_execute,ForkLane._start_rows,ForkLane._publish_delta,ForkLane._settle_returns,ForkLane._wake_text,ForkLane._notice,fork_calls,fork_cost_fields,_door_receipt`;
`scripts/conductor_bookkeeping.py:parse_return_page,_record`;
`scripts/engine/switchboard/return_lanes.py:_invoke_operation,_finish_page_jobs,_resume_notice,_observe_receipt,_warm`.

## Retry and fallback

| What happened | What the chain does |
|---|---|
| The door refused: nothing started | No retry. The return is handed back to the base with the exact refusal. |
| Attempt 1 failed, or ended without a page | The one automatic retry (`ATTEMPTS = 2`): a fresh candidate, and a packet naming what the earlier attempt produced. |
| A failed attempt had already landed its page | That page is found, validated as this action's and attempt's, and adopted; it is never judged again. |
| Attempt 2 failed | Handed back: one notice to the base naming the returns, every attempt and the failure. No third attempt and no replacement fork. |
| The launch's outcome is unknown | `launch_unknown`: the candidate and owner are kept, one notice is queued, and only the door settles the same id. Nothing is relaunched. |
| The base's turn is open | Pending: no attempt is spent; the action waits for that turn. |
| The base settled but its history moved past the arm before any fork was made | `BoundaryMoved`: the same attempt is re-armed on the base's current boundary and launched again; no attempt is spent. |
| The page is valid but its bookkeeping operation is not completed after one resume | Handed back with the page kept and the operation's receipt named. |
| The hand-back notice cannot be delivered | Pending with the reason; the episodes stay owned until it is delivered. |

Handing back settles the episodes as the base's (handler `Conductor`), with every
attempt's cost and the hand-back's Door receipt, and frees the program's head for
its next queued action.

Sources: `scripts/engine/switchboard/conductor_forks.py:ForkLane._attempt_done,ForkLane._find_page,ForkLane._attempt_packet,ForkLane._unknown_launch,ForkLane._rebind,ForkLane._transfer,ForkLane._settle_returns,ForkLane._finish,landed_pages`.

## The packet

`ForkLane._packet` assembles, once per action: every return's current
Result/PARTIAL/Continuation, never its preserved prompt, with its report-detail
children in source order and their handles, revisions, digests and line boundaries;
the current baton; the decisions queued since the base's last accepted
delivery (read, not taken); the standing sources that changed since the base's
recorded inventory; the previous job's *For the next seat* section from the
thread's page; and the act's mechanical material. The baton, the standing deltas
and the act chunk come from `conductor_loads.packet_material`, measured against
what the base is recorded to hold (`_base_inventory`): the inventory the
ReturnContext carries, else the base's startup record (`record_base_inventory`,
written by `oc.sh conductor_loads summary --record`), else the one an earlier fork
action of that base used. The baton is identified when the base already holds it
and sent whole when it changed; with no recorded inventory nothing is presumed
resident. The packet's witness and the inventory it used are kept on the action,
and a fork's reads never update the base's inventory. When that material cannot
be assembled, the packet carries the whole baton from U1's state and says the act's
material was not assembled, so the fork reads what the act needs as its index
directs. If a required return, its detail inventory or the whole baton cannot be
obtained, `_phase_queued` records `packet_gap` and hands the owned return to the
base through `_transfer`, without launching an incomplete packet. The door wraps
the stored packet unchanged in the fork's one first
message (`conductor_fork_return_prompt`): the fork's identity as the current
Conductor for those returns above it, and below it the one work instruction (judge
the return, write one return page, stop) ending in the `CONDUCTOR PAGE · [ap:PAGE]`
transport line.

Sources: `scripts/engine/switchboard/conductor_forks.py:ForkLane._packet,ForkLane._packet_sources,ForkLane._report_details,ForkLane._documents,ForkLane._children,ForkLane._phase_queued,RequiredSourceGap,ForkLane._material,ForkLane._material_context,ForkLane._base_inventory,ForkLane._live_relay,ForkLane._state,ForkLane._read,record_base_inventory,startup_record`;
`scripts/conductor_loads.py:packet_material,startup_material`;
`scripts/oc_conductor_loads.py:main`;
`scripts/conductor_fork_return.py:conductor_fork_return_prompt`.

---

## Manager quick-forks, forklifts, and seat-role / launch-mode registries

Alongside the Conductor's lane-3 return forks above, Manager quick-forks and forklifts
(`oc.sh seat quick --fork-self`, `oc.sh seat report`, `oc.sh seat wait --fork`) and seat-role /
launch-mode checks use two Python-only TOML registries (`config/seat_roles.toml`,
`config/launch_modes.toml` behind pure stdlib `scripts/seat_roles.py`, zero JSON twins) and two
typed SQLite tables in `engine.sqlite3` (`SCHEMA_NAME = "seats.forks"` in
`scripts/engine/seats/forks.py`: `seats_fork_reports`, `seats_fork_programs`). Workflowy
`🍴 Result` / `🚜 Forklift` pages render strictly one-way from SQLite, and `oc_seat.fork_wait`
decides strictly from `Room.fork_report` (failing closed non-zero with no ring if the committed
row is absent). One-time pre-cutover in-flight fork receipt import is quarantined strictly inside
`scripts/engine/seats/forks_migrate.py` (`oc.sh room fork import-inflight`); zero prose regexes
or fallbacks remain in `scripts/oc_seat.py` or `scripts/oc_manager_fork.py`.

```mermaid
flowchart LR
    subgraph REG["Single-Source Python-Only TOML Registries (Zero JSON Twins · MasterSpec §9:741)"]
        SRT["config/seat_roles.toml (v1)<br/>SEAT_ROLES · LAUNCH_ROLES · conductor fork exclusion"]
        LMT["config/launch_modes.toml (v1)<br/>modes · fork_doorbells · fork_kinds · route_kinds · dispositions"]
        SRM["scripts/seat_roles.py (pure stdlib tomllib · python3 -I &amp; claude_host.sh safe)"]
        BE["scripts/oc_backend.py &amp; oc_claude.py<br/>import SEAT_ROLES &amp; LAUNCH_ROLES"]
        CAT["scripts/claude_headless/catalog/launch.py<br/>imports SEAT_ROLES (duplicate deleted)"]
        AC["scripts/oc_allocator_compile.py<br/>uses seat_roles launch-mode helpers"]
        SRT & LMT --> SRM --> BE & CAT & AC
    end

    subgraph FORKS["Manager Quick-Fork &amp; Forklift Flow (scripts/oc_seat.py &amp; oc_manager_fork.py)"]
        START["oc_seat.start_manager_fork (cc- / _start_manager_fork_agy / oc_manager_fork.start)<br/>invocation proof: manager_fork_call (Claude JSONL tail / Neon fork_call witness) · call_proof (OpenCode)<br/>count &amp; dedup: fork_precheck + live_manager_forks (MAX_LIVE_MANAGER_FORKS=12) · see opc-claude-seats.md"]
        REP["oc_seat.cmd_report<br/>1. ForkReports.record() commits SQLite FIRST<br/>2. one-way render_report_markdown() to Workflowy"]
        RET["oc_seat.retitle_launched<br/>typed fork_kind / pending_program_ap + launched_conductors<br/>covers cc-, ses_, AND agy- (zero ^Worker: regex)"]
        WAIT["oc_seat.fork_wait (A1 REQUIRED CUTOVER)<br/>reads committed row via Room.fork_report<br/>ring_mode='at_end'-&gt;program · 'now'-&gt;launch · route_kind + programs<br/>FAIL-CLOSED non-zero no-ring if row absent<br/>RING_LINE/PROGRAMS_BLOCK/FORK_REPORT/inline ROUTE: DELETED"]
        SIDECARS["Retained Disk Sidecars (Outside engine.sqlite3)<br/>packages/seatbases.json · first-inputs/ · manager-forks/*.json<br/>&lt;sock_dir&gt;/seat-start.lock · &lt;sock&gt;.failed-fork-inputs/&lt;eid&gt;"]
    end

    subgraph STORE["engine.sqlite3 · module 'seats' (SCHEMA_NAME='seats.forks')"]
        FR["seats_fork_reports (CAS version · fork.reported event)<br/>ring_mode · ring_reason · route_kind · receipt_ap · human_page_ap"]
        FP["seats_fork_programs (FK CASCADE · dispositions)"]
        MIG["scripts/engine/seats/forks_migrate.py (quarantined one-time cutover)<br/>oc.sh room fork import-inflight (unsettled pre-cutover cohort only)"]
        ROOM["Room.fork_report · Room.fork_reports (O(1) SQL)<br/>oc.sh room fork get|list|report|import-inflight"]
        WF["Workflowy 🍴 Result / 🚜 Forklift (STRICTLY ONE-WAY mirror)<br/>(oc_view_find.page_facts remains compatible on rendered ROUTE:/Programs:)"]
    end

    SRM --> START & REP & WAIT
    START --> REP --> RET
    REP -->|"Store.write('seats')"| FR --> FP
    MIG -.->|"one-time pre-cutover import"| FR
    FR & FP --> ROOM --> WAIT
    ROOM --> START
    FR -.->|"one-way render_report_markdown()"| WF
    START -.-> SIDECARS
```

### Authoritative inventory of Manager fork stores & role registries

| File | Symbol / surface | Authoritative post-cutover behavior |
|---|---|---|
| `config/seat_roles.toml` · `config/launch_modes.toml` | `schema_version = 1` registries | Single-source Python-only TOML registries for `SEAT_ROLES`, `LAUNCH_ROLES`, conductor fork exclusion, launch modes, `fork_doorbells`, `fork_kinds` + receipt tags, `route_kinds`, and `program_dispositions` (zero JSON twins; verified 0 `plugins/*.ts` consumers). |
| `scripts/seat_roles.py` | `SEAT_ROLES`, `LAUNCH_ROLES`, `normalize_launch_modes`, `ladder_launch_mode`, `cast_launch_mode`, `fork_doorbells`, `fork_receipt_tag` | Pure stdlib `tomllib` loader (stat-keyed cache, bare `python3 -I` & `claude_host.sh` safe, zero `engine.*` imports, fail-closed `InvalidSeatRolesConfig`/`InvalidLaunchModesConfig`). |
| `scripts/oc_backend.py` · `scripts/claude_headless/catalog/launch.py` · `scripts/oc_claude.py` · `scripts/oc_allocator_compile.py` | Role/cap & launch-mode consumers | Import `SEAT_ROLES`, `LAUNCH_ROLES`, and launch-mode helpers from `seat_roles` (duplicate literals and inline `"quick"`/`"conductor"` checks deleted). |
| `scripts/engine/seats/forks.py` | `SCHEMA_NAME = "seats.forks"`, `ForkReports.record`, `render_report_markdown` | Sole writer for `seats_fork_reports` (`ring_mode`, `ring_reason`, `route_kind`, `receipt_ap`, `human_page_ap`, CAS `version`) + `seats_fork_programs` + `"fork.reported"` event inside `Store.write("seats")`, plus deterministic one-way Workflowy renderer preserving `ROUTE:`/`Programs:` for historical `oc_view_find.page_facts`. |
| `scripts/engine/seats/forks_migrate.py` | `import_inflight` (`oc.sh room fork import-inflight`) | Quarantined one-time idempotent pre-cutover cohort importer implementing the 5-way classifier (`already_imported`/`still_running`/`settled`/`crashed_unreported`/`unsettled`), deterministic mapping for real `ROUTE: PROCEED`/`PROCEED+NOTE`/restated/free-form `Programs:`/birth-metadata `manager_session`+`forked_from`, and 3-runtime native final-message `RING: AT END` precedence; skips `settled` & `crashed_unreported` non-fatally while failing loudly on `still_running`/unparseable unsettled receipts; zero runtime fallback in `oc_seat.py`. |
| `scripts/oc_seat.py` | `start_manager_fork`, `_start_manager_fork_agy`, `manager_fork_call`, `fork_precheck`, `live_manager_forks`, `cmd_report`, `retitle_launched`, `fork_wait` | Self-fork invocation proof (`manager_fork_call`: Claude JSONL tail search with `FORK_CALL_*` rules vs Neon host-bound `native_witness`) and live fork count (`live_manager_forks` / `fork_precheck` against `MAX_LIVE_MANAGER_FORKS = 12`, `oc_claude.UNSENT_GRACE = 3900 s`, `_fork_input_failure` marker; detailed in [opc-claude-seats.md](opc-claude-seats.md)). `cmd_report` commits `ForkReports.record(...)` FIRST then renders Workflowy one-way; `retitle_launched` uses typed fork state + `launched_conductors` covering `cc-`, `ses_`, and `agy-`; `fork_wait` reads committed rows strictly via `Room.fork_report` (`ring_mode='at_end'→'program'`, `'now'→'launch'`, absent row fails closed `EXIT_ATTENTION` non-zero with no ring). All `RING_LINE`, `PROGRAMS_BLOCK`, `FORK_REPORT`, inline `ROUTE:`, `^Worker:.*forklift of`, and `^Worker:` regexes deleted; `ring_choice` is pure over the committed row. |
| `scripts/oc_manager_fork.py` | `start_lock`, `call_proof`, `start`, `start_conductor`, `start_conductor_return` | Proves OpenCode self-fork calls via `call_proof` (`own_shell` PID ancestry + `shellID`), reads doorbells/modes from `seat_roles` and fork status/dispositions from `Room.fork_report`; retains per-Manager `manager-forks/<manager>.{lock,json}` start claim lock (shared with Neon Manager forks), `packages/seatbases.json`, and `first-inputs/` outside `engine.sqlite3`. |
