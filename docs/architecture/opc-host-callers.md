# Host callers and session-state readers

- **Beacon tags:** `opc-host-callers`; related views: `opc-seat-lifecycle`,
  `opc-engine`, `opc-manager`, `opc-history` and `opc-rows`.
- **Scope:** Existing clients of the Claude host and the three session runtimes,
  their polling owners, and the difference between stored inventory and live
  lifecycle observation. This is current architecture, not a polling redesign.
- **Lifecycle decisions:** [Seat lifecycle](opc-seat-lifecycle.md).
- **Resident versus published code:** [Runtime code](opc-runtime-code.md).

## One host endpoint, several independent observers

```mermaid
flowchart TD
    subgraph APP["Manager App process and connected browser pages"]
        BROWSER["Desktop and phone readers"]
        LIST["ClaudeList follower thread"]
        FACADE["ClaudeFacade request readers and controls"]
        SWEEP["HistorySweep thread"]
        BROWSER --> LIST
        BROWSER --> FACADE
        SWEEP --> HISTORY
    end

    subgraph COMMANDS["Separate CLI processes"]
        WAIT["oc_seat.cmd_wait"]
        CW["oc_claude.wait: 5 s sleep between observations"]
        AW["oc_agy.wait / wait_turn: 5 s sleep"]
        OW["oc_seat.do_wait: initial 3 s, then 5 s sleep"]
        SOCKET["oc_socket_wait.watch: note and holder reads every 90 s"]
        BOOM["oc_socket_wait.boom_wait: local receipt every 5 s"]
        HISTORY["oc_history capture / sweep / archive"]
        CHECK["oc_engine check: system timer every minute"]
        WAIT --> CW
        WAIT --> AW
        WAIT --> OW
        WAIT --> SOCKET
        WAIT --> BOOM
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

    IPC["Unix socket: one request per connection<br/>method and params; no caller label"]
    FRONT["Host front door"]
    READER["Claude Reader process: catalog, state and replay reads"]
    CORE["Host core asyncio loop"]
    AGY["antigravity Runtime.dispatch"]
    STORED["changes / select / inputs / events / turn_reply<br/>stored facts, not Runtime.state"]
    LIVE["state: transcript, delivery and background reconciliation<br/>context and usage projection"]
    MANY["list: Runtime.state for each selected execution"]
    OC["OpenCode service API"]
    WF["Workflowy node reads"]
    LOCAL["Local receipt files"]

    LIST --> IPC
    FACADE --> IPC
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
    FRONT -->|"supported Claude reads"| READER
    FRONT -->|"antigravity and core operations"| CORE
    CORE --> AGY
    AGY --> STORED
    AGY --> LIVE
    AGY --> MANY
```

An `antigravity` request count is **not** a `state` count. It combines stored
feeds, live state, context, hooks, receipts and native controls. Even stored
operations enter the host core rather than the Claude Reader. `list` is one
wire request with potentially many live state observations inside it.

## The observation owners

Intervals below are source constants, not measured rates. Unless a loop
explicitly compensates for work time, its interval is a sleep **after** the
request: host latency makes the actual period longer. Each independent waiter,
browser page, archive child or keeper has its own budget and cursor.

| Owner | Read surface | Cadence and fan-out | What happens while idle |
|---|---|---|---|
| App list follower, `ClaudeList._run` / `follow` | Claude catalog `changes`; Neon `changes` / `select`; host `health` | At most one follower lap per second; health has its own 10 s refresh; refill and exact-row selection add reads | Follows while requests keep its demand timestamp fresh; sleeps after 60 s without demand |
| App conversation and context, `ClaudeFacade` | Claude rows / replay / raw witnesses; Neon `state` and `events` | Request driven; conversation paging and Refine can add several requests per selected conversation | Only when a browser or action asks; independent of the list follower |
| Claude seat wait, `oc_claude.wait` | `state`, conditional recovery, receipt and undelivered-input reads | One selected session per loop, then 5 s sleep; new connection wrapper reads health once and after a gap | Stops on a terminal verdict or observer deadline; waiting background work remains observable |
| Neon seat wait, `oc_agy.wait` / `wait_turn` | `antigravity state`; terminal collection or `turn_reply` | One selected execution per loop, then 5 s sleep; `wait_ready` uses 0.25 s during launch only | Stops on done, attention, gone or deadline; unknown is not success |
| OpenCode seat wait, `oc_seat.do_wait` | Session record, active inventory, inbox, messages, shells and owned watches; proxy retry read | Initial 3 s delay, then 5 s sleep; global active inventory is repeated by each waiter | A background shell or watch keeps the waiter alive; one extra settle lap follows waiting |
| Socket fallback, `oc_socket_wait.watch` | One Workflowy note and possible Claude Manager holder inventory | Every 90 s; local handover check between reads every 5 s | Stable Result/PARTIAL on two reads is collection evidence, not native process exit |
| Typed boom wait, `oc_socket_wait.boom_wait` | Local run receipt, with socket fallback if it disappears | Every 5 s | Observes publication, not session idleness |
| Keeper Meta feed, `Meta.step` | Claude changes and inventory, OpenCode sessions and messages, Neon changes/select/inputs, NEXUS journal | Keeper targets a 5 s pass; backend pages and changed-session input reads multiply requests | Continues when no model turn is active; unavailable feeds remain unknown |
| Switchboard and standing Seats | Cached Meta views, fresh `seat_turn.turn_end` for particular callers, role-holder state | Keeper pass plus explicit command calls; return-lane and holder reads are per session | Watches and role duties continue independently of model activity |
| History, `Sources` / `archive` / `reduce_antigravity` | Claude catalog questions, OpenCode API, Neon changes then stored events/inputs/receipts | Capture timer at minutes 10, 25, 40 and 55; delayed daily sweep and explicit/seal archive children; session and page fan-out | Scheduled capture runs without the App and includes open conversations |
| Engine external check, `oc_engine` | Host health, OpenCode info and other component health | System timer every minute; not the keeper's 5 s pass | Continues without active sessions; health is separate from native session state |
| Neon native hooks, `agy_hooks.main` | `antigravity _hook` and, unless duplicate response owner, `_hook_emitted` | Native hook events; ordinarily two host calls per invocation, no polling interval | No model activity means no event traffic, except late native callbacks |
| Neon context MCP, `agy_context_mcp.handle` | `antigravity context` | One host call per explicit bound `context_status` tool request | An idle MCP process is not a polling process |

## History is a burst source, not a constant-frequency state poll

```mermaid
flowchart LR
    TRIGGER["15 min capture / daily sweep / seal / explicit archive"]
    CENSUS["Sources.antigravity_list<br/>changes from version 0, pages of 200"]
    EACH["Each selected Neon execution"]
    EVENTS["reduce_antigravity<br/>events pages of 200 to the first committed total"]
    INPUTS["inputs once"]
    RECEIPTS["receipt for each automation-stamped input"]
    REDUCE["Classify stored rows and compute witness"]
    SAVE["Compare previous witness and publish changed archive"]
    TRIGGER --> CENSUS --> EACH --> EVENTS --> INPUTS --> RECEIPTS --> REDUCE --> SAVE
```

For a selected execution with `R` stored rows and `A` automation-stamped inputs,
the reducer makes `max(1, ceil(R / 200)) + 1 + A` host requests. An unchanged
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

The shared client and App adapter send only `method` and `params`. The host
checks the Unix peer's UID but does not retain the peer PID as a caller label.
`metrics.VerbCounters.begin` keys counters by the top-level `method` only:
all Neon operations share `antigravity`. Reader handoffs have separate aggregate
counters, not per-caller rates. Native model `call_timing.py` measures model
calls and is not a host-IPC caller log.

Two host-health samples can therefore establish total verb deltas and core
work, while `ps` identifies resident processes and their loaded commit paths.
They cannot retrospectively assign those deltas to the App, engine, History,
waiters, hooks or MCP tools, or split Neon state from stored reads. A process
count is not a request-rate measurement. Any census must label those gaps,
keep source-derived ceilings separate from live measurements, and compare
resident files with published source before claiming the live code is current.
