# Host callers and session-state readers

- **Beacon tags:** `opc-host-callers`; related views: `opc-seat-lifecycle`,
  `opc-engine`, `opc-manager`, `opc-history` and `opc-rows`.
- **Scope:** Existing clients of the Claude host and the three session runtimes,
  their polling owners, and stored reads separated from native boundary
  observation. H1 ([ap:NQ6Z23]) changes the host path, not these polling cadences.
- **Lifecycle decisions:** [Seat lifecycle](opc-seat-lifecycle.md).
- **Resident versus published code:** [Runtime code](opc-runtime-code.md).

## One host endpoint, several independent observers

```mermaid
flowchart TD
    subgraph APP["Manager App process and connected browser pages"]
        BROWSER["Desktop and phone readers"]
        LIST["ClaudeList follower thread"]
        LANE["ClaudeList.lookup: exact-row lookup lane on the asking request"]
        FACADE["ClaudeFacade request readers and controls"]
        TELEMETRY_MEMO["PaneTelemetry: immediate memo answer and pure live marking; no source read"]
        BROWSER --> LIST
        BROWSER --> LANE
        BROWSER --> FACADE
        BROWSER --> TELEMETRY_MEMO
    end

    subgraph COMMANDS["Separate CLI processes"]
        WAIT["oc_seat.cmd_wait"]
        CW["oc_claude.wait: 5 s sleep between observations"]
        AW["oc_agy.wait / wait_turn: 5 s sleep"]
        OW["oc_seat.do_wait: initial 3 s, then 5 s sleep"]
        SOCKET["oc_socket_wait.watch: note and holder reads every 90 s"]
        BOOM["oc_socket_wait.boom_wait: local receipt every 5 s"]
        HISTORY["oc_history capture / sweep / archive"]
        SWEEP["oc-history-sweep.timer: the daily sweep, without the App"]
        CHECK["oc_engine check: system timer every minute"]
        TELEMETRY["oc.sh telemetry --pane-batch --json: one niced batch child"]
        WAIT --> CW
        WAIT --> AW
        WAIT --> OW
        WAIT --> SOCKET
        WAIT --> BOOM
        SWEEP --> HISTORY
    end

    subgraph ENGINE["One keeper process"]
        PASS["keeper.run_pass: 5 s target period"]
        META["Meta.step: incremental backend feeds"]
        WATCH["Switchboard watches and return lanes"]
        SEATS["Standing Seats: holder and recovery reads"]
        PASS --> META
        PASS --> WATCH
        PASS --> SEATS
    end

    subgraph NATIVE["Native session subprocesses"]
        HOOK["agy_hooks: native callback, not a timer"]
        MCP["agy_context_mcp: explicit context_status call"]
    end

    IPC["Unix socket: one request per connection<br/>method, params and the caller label"]
    FRONT["Host front door: reader_bound(packet)"]
    READER["Reader processes: Claude catalog, state and replay; stored Neon reads"]
    CORE["Host core asyncio loop"]
    AGY["Runtime.dispatch: native mutations and bound context"]
    STORED["agy_reads.answer: state, card, filtered list, changes, select,<br/>inputs, events, turn_reply, receipt, resolve, export_original, unbound context"]
    OWNED["Runtime.reconcile_owned: one sequence at native boundaries"]
    OBSERVER["Owner-side observer worker: same sequence on a shadow snapshot;<br/>core applies version-checked frames"]
    RECORDS["agy_records: one core writer; changed records mark the card"]
    PUBLISH["Runtime.card_publisher: card_body off the loop;<br/>core compare-and-set publication"]
    CARDS["Published agy_cards and kept event/receipt order"]
    PREFIX["oc_agy.resolve_id: exact ID locally; prefix is one resolve request"]
    OC["OpenCode service API"]
    WF["Workflowy node reads"]
    LOCAL["Local receipt files"]
    TELEMETRY_SOURCES["Program Core and local telemetry sources; disposable parse cache"]

    LIST --> IPC
    LANE --> IPC
    FACADE --> IPC
    TELEMETRY_MEMO -.->|"at most one run a minute; recent 120 s demand"| TELEMETRY
    TELEMETRY --> TELEMETRY_SOURCES
    CW --> IPC
    AW --> IPC
    HISTORY --> IPC
    META --> IPC
    WATCH --> IPC
    SEATS --> IPC
    CHECK --> IPC
    HOOK --> IPC
    MCP --> IPC
    SOCKET --> WF
    SOCKET -->|"Claude Manager holder inventory"| IPC
    BOOM --> LOCAL
    OW --> OC
    META --> OC
    IPC --> FRONT
    PREFIX --> IPC
    FRONT -->|"reader_bound and Reader on"| READER
    FRONT -->|"mutations, bound context; stored fallback only with Reader off"| CORE
    CORE --> AGY
    READER --> STORED
    CORE -->|"same stored answer when Reader off"| STORED
    STORED -->|"read only, pages bounded by rows and bytes"| CARDS
    AGY --> OWNED
    OWNED --> RECORDS
    CORE -->|"one candidate a tick"| OBSERVER
    OBSERVER -->|"checked frames applied by core"| RECORDS
    RECORDS --> PUBLISH --> CARDS
```

An `antigravity` request count is **not** a `state` count. It combines stored
feeds, stored state, bound context, hooks, receipts and native controls. Stored
Neon operations use the Reader while its switch is on and attached; with it off,
the core calls the same `agy_reads.answer`, never an observing fallback. `list`
requires a socket or execution ID filter and pages stored states. A prefix is
one keyed `resolve`, never a feed walk; exact reply IDs make no resolution call.
`seat_turn.read_state` maps the host's `prefix_ambiguous` to its existing
ambiguous-handle error and `prefix_not_found` to gone. The resolver itself
preserves the host's coded `SeatError`.

The `delivery` page contract is routed but not implemented or advertised by
the combined host yet. C1 asks for it only when advertised; until then its
display reads the stored report and its counts. This does not add a scan,
change a wait decision or restore the retired prefix pager.

## The observation owners

Intervals below are source constants, not measured rates. Unless a loop
explicitly compensates for work time, its interval is a sleep **after** the
request: host latency makes the actual period longer. Each independent waiter,
browser page, archive child or keeper has its own budget and cursor.

| Owner | Read surface | Cadence and fan-out | What happens while idle |
|---|---|---|---|
| App list follower, `ClaudeList._run` / `follow` | Claude catalog `changes`; Neon `changes` / `select`; host `health` | At most one follower lap per second; health has its own 10 s refresh; refill and membership's exact-row selection add reads; serves no page's exact-row request | Follows while requests keep its demand timestamp fresh; sleeps after 60 s without demand |
| App lookup lane, `ClaudeList.lookup` (P3 W2.6) | Claude `list` by `execution_ids`; Neon `antigravity select` by `execution_id` (stored cards) | One read per exact-row request (`executionId=` / `uuid=`) for an id the list snapshot lacks, on the asking request; one in flight per id, at most four across the App; never waits on the follower's lap | No read without a page's exact-row request; the follower drains its rows at each lap's start |
| App telemetry, `PaneTelemetry` (P3 W2.5a and W2.8) | Requests read only the memo and apply pure live marking; one niced `oc.sh telemetry --pane-batch --json` child owns inventory, signatures, probes, computation and sweep | At most one child and one run a minute, for program and session-group demand within 120 s; unchanged signatures skip computation; each completed JSON line publishes independently | A cold ask starts the first eligible batch immediately; no recent demand means no child. At 120 s send SIGTERM, then SIGKILL 10 s later; preserve finished lines and prior memos, mark unfinished keys with the failure and put them first next time |
| Desktop conversation, `sessions.js:poll` | Events HTTP route; Neon ordinary delta is two `state` plus one `events` | Selected host conversation every 600 ms from read start; failure waits increase linearly from 3 to 15 s; initial newest acquisition can add an events call | Still reads an idle selected conversation; pauses for hidden document or hidden frame |
| Phone conversation, `m.js:poll` | Same events route | Visible one-second clock with one in-flight Chat poll; ordinary Neon page costs three host requests | Continues in idle Chat; pauses outside Chat or with hidden document |
| Desktop composer, `app.js:pollClaudeManager` | Selected Manager `state`; each unresolved Send/control entry has identity `state` plus receipt | Every 2 s, with no overlap; about 0.5 state requests/s plus one host request/s per unresolved receipt entry under fast responses | No document-hidden check in this composer observer |
| Phone composer, `m.js:poll` | Selected Manager `state`, independently of the conversation being viewed | Once per Chat lap; every 3 s outside Chat; controls and pending Sends keep their own observers | Idle selected Manager still read; normal hidden-page clock pauses |
| Context meters, `m.js:phoneReadContexts` | One empty events page per eligible Claude Manager; separate OpenCode manager API | Every 10 s after completion per execution; parallel fan-out | Native Neon Managers are excluded from this meter lane |
| Refine/context, `ClaudeFacade._agy_context` | Two exact state checks around a full events walk of pages of 200 | Each context action reads all pages before selecting budgeted prose; no length-based page cap | User/action driven, not an independent recurring poll |
| Tool inspector, `tool-inspector.js:readInspection` | One held tool-record snapshot, including source-dependent host reads | Success waits 2 s on a 700 ms tick; exponential failure waits 3, 6, 12 and 15 s | Stops for terminal, History, disconnected or hidden views; phone tool disclosures instead refresh on open and conversation patches |
| Claude seat wait, `oc_claude.wait` | `state`, conditional recovery, receipt and undelivered-input reads | One selected session per loop, then 5 s sleep; new connection wrapper reads health once and after a gap | Stops on a terminal verdict or observer deadline; waiting background work remains observable |
| Neon seat wait, `oc_agy.wait` / `wait_turn` | `antigravity state`; terminal collection or `turn_reply` | One selected execution per loop, then 5 s sleep; `wait_ready` uses 0.25 s during launch only | Stops on done, attention, gone or deadline; unknown is not success |
| Native ask wait, `oc_ask.wait_agy` | Receipt plus state while unfinished; receipt plus turn reply when complete | Direct asks sleep 2 s between looks, normally two requests per look; keeper batch calls use an immediate deadline for one look per pass | Continues while the exact answer is owed; no new Send or idle reaping |
| Native steer queue, `oc_steer.agy_queue` | Outer state plus nested `oc_agy.wait` state reads | Default 3 s nested window includes immediate and deadline observations, normally roughly three state reads per blocked 3 s cycle; early nested returns change this | Only an explicitly queued command; no hidden host input queue or Send in the observer |
| OpenCode seat wait, `oc_seat.do_wait` | Session record, active inventory, inbox, messages, shells and owned watches; proxy retry read | Initial 3 s delay, then 5 s sleep; global active inventory is repeated by each waiter | A background shell or watch keeps the waiter alive; one extra settle lap follows waiting |
| Socket fallback, `oc_socket_wait.watch` | One Workflowy note and possible Claude Manager holder inventory | Every 90 s; local handover check between reads every 5 s | Stable Result/PARTIAL on two reads is collection evidence, not native process exit |
| Typed boom wait, `oc_socket_wait.boom_wait` | Local run receipt, with socket fallback if it disappears | Every 5 s | Observes publication, not session idleness |
| Keeper Meta feed, `Meta.step` | Claude changes and inventory, OpenCode sessions and messages, Neon changes/select/inputs, NEXUS journal | Keeper targets a 5 s pass; backend pages and changed-session input reads multiply requests | Continues when no model turn is active; unavailable feeds remain unknown |
| Fresh Meta views, `Meta.session` / `_busy_now` / `_fresh_program` | Stored cards or backend lifecycle reads, depending on question and backend | Single fresh Neon session selects its card twice; fresh batch selects once per id; fresh program selects all backends plus missing linked records | Caller driven; fresh does not uniformly mean live transcript observation |
| Standing recovery and health | `oc_standing.read_session` through `seat_turn.turn_end`; `oc_seat_posture.pick_standing` | Held-role recovery once per minute after boot readiness; each explicit health display reads each holder; new standing Neon tenures and launch choices are forbidden independently of capability, posture and ladders; App standing view uses a 20 s visible clock with 15 s server reuse | Historical records remain readable; retained background Neon executions cannot create new resume/load generations |
| Outstanding inbox batch, `seats.batch` | Exact receipt plus Neon state until complete, then receipt plus turn reply; busy standing-role relays retry through the Door | Each eligible keeper pass per outstanding batch (up to 0.4 Neon requests/s per batch under fast passes); `_settle` retries busy standing-role relays every 30 s (`relay_retry_at`) | Continues while waiting for an answer or a busy standing-role relay even with no other active work |
| Unresolved Door intent, `Keeper._settle` / `Door.settle` | Exact receipt; absent trace additionally asks lifecycle | Each pass after the 60 s settlement threshold, per unresolved message | Up to 0.4 Neon requests/s per unresolved intent, not per seat |
| Door delivery, `AgyAdapter.send` | Receipt, live state admission, send or same-execution resume | Due wake, nudge, batch, alert or direct Antigravity inbox arrival (`oc_steer.run_inbox`); unsent busy duty, batch, standing-role relay (`seats.batch._settle`) and inbox-arrival (`seats.clock.retry_arrivals` via `clock.nudge`) retries wait 30 s | No request without something due; retained retry work (including queued `arrival_retry` items) can persist while holders rest |
| Switchboard watches and return lanes | Mainly Meta index/events; detached return children use fresh lifecycle snapshots; detached fork-lane children (`conductor_forks.ForkLane.step_action`) read Claude base `state` and fork `turn_end` | Ordinary watches do not unconditionally read each native session; hang/context checks run on their own five-minute eligibility; `reconcile_warmth` runs after `arm` and at route-child end, never in the keeper pass | No native Neon stall reader; the context watchdog currently lacks an `agy-` route and falls through to OpenCode |
| History, `Sources` / `archive` / `reduce_antigravity` | Claude catalog questions, OpenCode API, Neon changes then stored events/inputs/receipts | Capture timer at minutes 10, 25, 40 and 55; daily sweep timer `oc-history-sweep` (00:00 local); explicit/seal archive children; session and page fan-out | Scheduled capture and the daily sweep run without the App (its sweep thread is gone); capture includes open conversations |
| Engine external check, `oc_engine` | Host health, OpenCode info and other component health | System timer every minute; not the keeper's 5 s pass | Continues without active sessions; health is separate from native session state |
| Neon native hooks, `agy_hooks.main` | `antigravity _hook` and, unless duplicate response owner, `_hook_emitted` | Native hook events; ordinarily two host calls per invocation, no polling interval | No model activity means no event traffic, except late native callbacks |
| Neon context MCP, `agy_context_mcp.handle` | `antigravity context` | One host call per explicit bound `context_status` tool request | An idle MCP process is not a polling process |

### The App alone can request roughly six Neon operations per second

With one visible desktop on a selected idle Neon Manager, fast successful reads,
warm inventory and no pending receipts or tool inspector, the source-derived
demand is approximately:

- one shared follower Neon `changes` per second;
- three Neon operations per conversation delta every 0.6 s: one state before
  events, one stored events page, and a second state in
  `Handler._claude_route` → `ClaudeFacade.target_info` after rendering;
- one selected Manager state every 2 s from the independent composer.

That is about **6.5 Neon requests/s**, including about **3.83 stored state
reads/s**. None observes or reconciles a transcript. This is a static example,
not an attribution of any measured
host total. Latency, in-flight sharing and browser scheduling reduce the actual
rate; page continuation and extra actions can add bursts. Phone Chat can add up
to four Neon operations per second for its own conversation and selected state,
but does not create another server-side list follower.

Warm Programs list GETs every 3 s are snapshot requests, not host list IPC.
The desktop Manager family refresh is every 10 s; phone Manager chips refresh
every 3 s. These renew follower demand but are not per-row native state polls.
The follower's 60 s sleep rule is separate from its 600 s held-view expiry.
An ordinary follower lap is one Claude changes plus one Neon changes, not two
Neon changes.

The shared non-lean HTTP state recheck is outside the facade's shared in-flight
events read. Lean Rounds pages skip it and normally cost one Neon state plus
one events request per page. Unread counts recount on invalidation or incomplete
outline, not by scanning every unchanged Manager on every tick. Glance and turn
label routes use local transcript data rather than host IPC.

## Engine scheduling and observation multiplicity

```mermaid
flowchart TD
    K["Keeper: serial pass every max of 5 s and pass duration"]
    F["Meta.step: Claude and Neon changes; OpenCode list and active; local NEXUS journal"]
    D["Changed tracked sessions: input boundary and conditional phase"]
    V["External fresh or cold Meta question"]
    V1["Fresh Neon session: phase select plus record select"]
    VN["Fresh Neon sessions: one select per requested id"]
    R["Held-role recovery: each holder once per minute"]
    I["Unresolved intent older than 60 s: receipt and conditional state"]
    B["Sent outstanding batch: receipt and state or turn reply; 30 s relay retry"]
    A["Clock nudge: 30 s retry_arrivals for busy inbox holders"]
    W["Switchboard ordinary watches: index and durable events"]
    CHILD["Claimed return / fork-lane event: detached child with fresh lifecycle reads"]
    CHECK["External minute check: host health and live Claude inventory"]
    K --> F --> D
    K --> R
    K --> I
    K --> B
    K --> A
    K --> W --> CHILD
    V --> V1
    V --> VN
```

Claude and Neon feeds read at most five pages of 200 cards per ordinary pass;
a changed store identity can add a reset request. The OpenCode feed reads at most
three foreground pages plus the active set, and up to two older backfill pages
while draining. Adapters retain lazy connections per Meta lifetime, not one
connection per pass, but each IPC request still opens its own socket.

Empty Neon feed traffic is normally 0.2 requests/s per keeper. Changed inputs,
unknown turn-end retries, outstanding batches, unresolved intents and external
fresh views add independent fan-out. Feed failures retry next pass without
exponential backoff. Workflowy has a per-call and total pass waiting budget,
and Claude-host calls have their own on the same `PassDeadline` (10 s a call,
`oc_backend._pass_window`; a miss reads "unknown, retry next pass"). Held-role
recovery and Switchboard seat starts run in detached children, never inside
the pass (`Keeper`, `actions.start_seat`).

## History is a burst source, not a constant-frequency state poll

```mermaid
flowchart LR
    TRIGGER["15 min capture / daily sweep / seal / explicit archive"]
    CENSUS["Sources.antigravity_list<br/>changes from version 0, pages of 200"]
    EACH["Each selected Neon execution"]
    EVENTS["reduce_antigravity<br/>events pages of 200 to the first committed total"]
    INPUTS["inputs: complete receipt interval, following continuation if present"]
    RECEIPTS["receipt for each automation-stamped input"]
    REDUCE["Classify stored rows and compute witness"]
    SAVE["Compare previous witness and publish changed archive"]
    TRIGGER --> CENSUS --> EACH --> EVENTS --> INPUTS --> RECEIPTS --> REDUCE --> SAVE
```

For a selected execution with `R` stored rows, `P` input pages and `A` automation-stamped inputs,
the reducer makes the event-page count plus `P + A` host requests. Event pages hold
at most 200 rows and 1 MiB (at least one row), so bytes can add pages beyond
`max(1, ceil(R / 200))`. An unchanged
archive witness is recognized **after** those stored reads and reduction.
The Neon loop does not apply the sweep's idle cutoff before reduction: the
shared `save` function applies it afterward. Thus a quiet or excluded session
can still cost a complete stored conversation walk on every capture or sweep.
Native memory also reuses this reducer; its caller's trigger determines its
cadence.

History's Claude summary inventory uses `session`, `inventory`, and remembered
`changes`, not one live `state` per Claude session. Neon archival reads are
stored-only and do not launch, wake, close or reap native execution.

## State and collection are different evidence

`seat_turn.turn_end` dispatches by backend and returns a typed `TurnEnd`.
It does not poll by itself. CLI waits, fresh Meta reads, return lanes and
standing holders decide when to call it. Cached Meta state, batch fresh cards
and a single fresh lifecycle read are different observation paths.

The host owns native records and processes; a caller's `done` does not close
them. Neon socket collection additionally requires complete required delivery
and a Result/PARTIAL attributed to the exact execution and input. The ID-less
socket fallback can only observe note stability and weak possible writers.
`read_landing` is a literal heading parser, not a runtime-state oracle.
History retains conversations without a retention cap. Neon live copies are
trim-exempt because full native originals and a verified restore round trip
are not implemented; neither capture nor a completed waiter reaps them.

## What the existing measurements can attribute

Every packet writer sends `method`, `params` and a `caller` label (P1
[ap:NQ6Z23] §5.1): the shared client `OC_HOST_CALLER` or its entry script's stem
(`oc_seat`, `hook`, `context_mcp`, `oc_engine` for the keeper), the App `app`,
`oc_vitals`, `oc_tripwire`, the rig `callers`; a label refuses nothing.
`metrics.VerbCounters.begin` counts each core request by its top-level `method`,
by operation (`health.verbs_by_operation`: `antigravity.<operation>` for an
advertised Neon operation) and by caller (`health.verbs_by_caller`; a missing
label is `(unlabelled)`, a malformed one `(invalid)`), each map at most 64 keys.
The peer PID (`SO_PEERCRED`) is kept only on `health.slow_steps` entries, beside
their `operation` and `caller`. Reader answers have their own
`health.reader.verbs_by_operation` and `verbs_by_caller` maps with the same keys and fields.
Native model `call_timing.py` measures model calls and is
not a host-IPC caller log. This counting is host code: a host started before it
has none, and a process started before the labels counts as `(unlabelled)`.

Two host-health samples on an H1 host therefore establish core and Reader deltas per
operation and per caller, while `ps` identifies resident processes and their
loaded commit paths. They cannot attribute anything before that host loaded the
counters. A process count is not a request-rate measurement. Any census must label those gaps,
keep source-derived ceilings separate from live measurements, and compare
resident files with published source before claiming the live code is current.
