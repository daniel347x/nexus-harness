# Neon host: execution, evidence, read cost and process lifetime

Beacon topic: `opc-neon-host`. Related topics reviewed: `opc-seat-lifecycle`
([lifecycle diagram](opc-seat-lifecycle.md)) and `opc-neon-usage`
([usage diagram](opc-neon-usage.md)). This describes existing behavior, not a target design.
Source baseline: `4b5f1b6d21d3f65cb1badb906b965fa4d836ad3d`.

## One host, a separate native owner

`agy-<host UUID>` identifies a host execution. `native_session_id` identifies the
Antigravity conversation; `generation` identifies its frontend attachment. These are
not Claude `cc-` identities or OpenCode `ses_` identities.

```mermaid
flowchart TD
    CLI["oc_seat / oc_launch / oc_agy"]
    App["Manager App: list, conversation, Refine, Send"]
    Engine["Program Core: HostAntigravity feed and seat_turn"]
    Host["Host.dispatch: antigravity method"]
    Runtime["Runtime.dispatch on the core asyncio loop"]
    Stored["changes / select / inputs / events / turn_reply / receipt"]
    Live["state / context: observation and reconciliation"]
    Owner["Native: one ACP writer, stdout and stderr drains, exit observer"]
    DB["Store: agy_records, agy_events, agy_meta, agy_versions"]
    Sync["Store batch commit to Syncer: inline durability on ordinary commits"]
    Front["agy acp --process-per-session"]
    Worker["Native conversation worker: agy acp --worker"]
    Context["Per-generation context_mcp.py process"]
    Hook["Per-callback hook.py process"]
    NativeFiles["Native transcript_full.jsonl and background-task artifacts"]
    Retained["Generation files: channels, exact transcript bytes, hooks, result artifacts"]

    CLI --> Host
    App --> Host
    Engine --> Host
    Host --> Runtime
    Runtime --> Stored
    Runtime --> Live
    Runtime --> Owner
    Stored --> DB
    Live --> NativeFiles
    Live --> DB
    Live --> Retained
    Owner --> DB
    Owner --> Retained
    DB --> Sync
    Owner <-->|"ACP frames over FIFO and files, or legacy pipes"| Front
    Front --> Worker
    Worker --> Context
    Worker --> Hook
    Worker --> NativeFiles
    Context -->|"bound context operation"| Host
    Hook -->|"_hook, then _hook_emitted"| Host
```

All Antigravity requests reach the core loop, not the Claude Reader processes.
Synchronous parsing, JSON decoding, projection, file I/O and ordinary commit syncs
occupy that loop. Async lifecycle operations also run there, but yield while awaiting
ACP, locks or durability; they are not entirely synchronous calls.

### Birth, attachment and retained ownership

`Runtime.launch` persists immutable launch facts and a registered execution before
creating `Native.setup`. It creates a private workspace and `generation-1`, takes
`owner.lock`, snapshots the prompt and hook, and copies **`scripts/agy_context_mcp.py`
to `generation-N/context_mcp.py`**. The latter is a deployed copy, not another source module.

`build_launch` passes the private execution, generation and binding in the environment,
the Workflowy HTTP MCP server and the local context MCP command. It requests native
compaction at `100%`; effective threshold readback is unavailable.
`Native.setup` starts the frontend, records its PID/start/boot witness and channel
identities, starts four asyncio tasks, runs ACP `initialize` and `session/new`, then
verifies model and thought-level readback. The native worker and context MCP belong to
that native conversation's process tree, not four Python asyncio tasks.

Fresh channel transport uses `stdin.fifo`, `stdout.bin` and `stderr.bin`.
The frontend inherits the owner lock. Legacy pipe fallback is allowed only after a
proved pre-spawn channel preparation failure.
Warm `Runtime.reconstruct` checks the exact process witness, inherited lock, channel
identities and committed offsets, then reattaches the same frontend and generation.
It sends no prompt, setup replay or native resume operation.

Native `fork` creates another host UUID, workspace, frontend, binding and native
conversation through ACP `session/fork`. `resume` and `load` instead use `_attach`:
same host and native identities, new generation and frontend after checked absence,
retained prior evidence and a history reconciliation. These paths are distinct from
warm observer attachment; load replay is excluded from live spend and delivery.

## Which facts mean running, idle, done or gone?

The complete phase decision tree and the separate occupancy and Send invariants live
in [the existing lifecycle diagram](opc-seat-lifecycle.md), not a second oracle here.

| Fact | Producer and authority | Qualification |
| --- | --- | --- |
| Registered, starting, initializing, ready | `Runtime.launch`, `Native.setup`; host bookkeeping and ACP setup/config replies | Ready is setup readiness, not completion or a certified MCP tool catalog. |
| Own turn running | `Native.prompt` sets it on admitted prompt; `Runtime.hook` sets it on native `PreInvocation` | Host intent and a native hook are separate witnesses. |
| Own turn idle, fully idle | Native `Stop` hook and its typed `fullyIdle` field | Idle alone does not prove empty background work, delivery or a positive prompt response. |
| Background tasks and wake pending | `Transcript.background_settlement`, native task artifacts and `SYSTEM_MESSAGE` completion, `manage_task` observations, `Native.reconcile_background_tasks` | A matched completion can make a wake due; it does not prove the wake turn finished. |
| Final response | Correlated ACP `session/prompt` response with `stopReason == end_turn` | Receipt completion also needs an exact native input consumption witness. |
| Input consumed | `Native.reconcile_receipts` inside each receipt's step boundaries | Typed IDs/cursors first; typed payload comparison next; native 1.5.25 has a flagged exact-text / `USER_REQUEST` wrapper fallback. |
| Required tool data delivered | Retained result bytes, normalized transcript ranges and a subsequent completed model invocation | Hook stdout is emission only; a later checkpoint changes residency, not historical delivery. |
| Gone owner | `Native.exited` or `Runtime.reconstruct`, plus `owner_evidence` | Positive frontend process absence and an unheld matching owner lock are distinct from the label `gone`. |
| Phase done | Pure `phase` / `_phase_with_flags` over the above evidence | A settled turn can be done with an owned, still-live frontend. An unsettled gone owner is attention, never running history. |
| Socket Result collected | `oc_agy.collection` after phase done, required delivery and an execution/input-attributed Result or PARTIAL | This is report collection, **not process collection**. It sends no close. |

Protocol enums, hooks, process witnesses and strict transcript prefixes provide
runtime-level evidence. The phase is their host projection, not a native single status
API. Current compatibility parsers still match native text wrappers and task markers;
the design must not describe all present evidence as typed or inference-free.

## Delivery and its read-that-writes path

```mermaid
flowchart LR
    Post["PostToolUse: exact Workflowy result or retained file"]
    Retain["Delivery.retain: immutable original and optional chunk manifest"]
    Prepare["PreInvocation: Delivery.prepare commits ordered injectSteps"]
    Emit["_hook response, then _hook_emitted"]
    Observe["Transcript.observe: strict completed prefix and checkpoints"]
    Proof["verify_native_delivery: exact ranges and consuming invocation"]
    Reconcile["Delivery.reconcile: result and batch state"]
    Put["Delivery.put"]
    Store["Store.agy_put: on change only: JSON body, version and commit"]
    Sync["Syncer._sync_hook to _inline: raw files and log fsync"]
    Read["Runtime.state or bound context"]
    Post --> Retain --> Prepare --> Emit
    Observe --> Proof --> Reconcile
    Read --> Observe
    Read --> Reconcile
    Reconcile --> Put --> Store --> Sync
```

`Delivery.reconcile` rewrites result observation fields even without new native
progress, scans every batch, rechecks result ranges, and writes batch states.
Its `reconcile_inline` path also rereads retained originals to verify inline delivery.
`Delivery.put` is intentionally visible in this slice despite being a thin wrapper:
it is the consequential boundary from a status read into durable writes.
`Store.agy_put` writes only on change: it reads the stored body by key first, and a
body whose JSON text equals it returns with no statement, commit, version bump or sync
(part 1 R1, [ap:HD87GC]). Each changed write advances the execution's backend change
version. Ordinary batch commits invoke the shared sync hook; `_inline` may wait on its
raw lock and fsync on the calling thread.

`Transcript.observe` reads and verifies the native file prefix, retaining exact bytes
and normalized native records. `context_report` then decodes **all native records for
this execution**, filters the current generation and chooses its latest completed
planner invocation. It is not an all-execution native-record scan on every context
call. The generic unscoped `agy_records(kind)` does scan all executions of that kind.

Context occupancy is one completed invocation's input plus cache read, not cumulative
traffic, ACP prompt aggregate usage, an account quota or a guaranteed native capacity.
The planning reference is 498,303 tokens, with advisory preparation at 0.90 and strong
landing concern at 0.95 unless the launch supplies its own preparation target.
The separate usage topic owns account observations and the pooled token diagnostic.

## Every Antigravity operation and its cost

All rows below enter `Runtime.dispatch` on the host core loop. Cost classes describe
static work, **not newly measured latency**. Let E be execution count, N one execution's
retained native history, R its result history, B its batches and U its input receipts.
`Store sync` means a synchronous commit path can run, not a separate explicit RPC.

| Operation | Reads | Writes | Store sync | Cost class and known callers |
| --- | --- | --- | --- | --- |
| `state` | Execution; native transcript; native/result/batch/call/receipt histories; context | Source/native records, reconciliation, receipts and execution saves when attached to an observed owner | Yes, conditional on reconciliation | History scans and proof work, file I/O and reply copying. `oc_agy.wait`, readiness, info, seat lifecycle; App conversation, authority, Refine and reconnect. |
| `list` | Only its matches: `execution_ids` by key, or `socket` through the `agy_versions_by_socket` index (Catalog-normalized), then `state` for each | Same as each selected `state` | Yes, conditional | At most 200 rows of multiplied live-state work; neither filter is refused `unfiltered_list` before any read, and more than 200 ids or socket matches `limit_too_large` (part 1 R1, [ap:HD87GC]). `oc_agy.records` with a socket or id filter only (it also refuses an unfiltered call client-side): socket lookup. |
| `changes` | Indexed changed execution page and each card's stored delivery history | None | No | Indexed page plus result-report work per row, not constant-size metadata only. App list follower, Program Core feed and agy- prefix resolution (`oc_agy.resolve_id`, pages of 200). |
| `select` | Indexed stored role/program/socket/parent/execution selection and card delivery reports | None | No | Selected rows plus their result histories; no implicit cap. App inventory, Program Core feed, and `oc_agy.select` for launches, Conductor forks and `seat forks` (a host without `select` is refused, never listed whole). |
| `inputs` | Execution and all U receipts, sorted by acceptance and UUID | None | No | O(U log U) work and O(U) memory even for an interval. Program Core input observation. |
| `events` | Execution and all N stored native rows across generations | None | No | O(N log N) sorting and O(N) memory before paging; empty call arrays in this baseline. App conversation and Refine; History adapter. |
| `turn_reply` | Receipt plus receipt/native histories for turn boundaries and planner text | None | No | History decode and sorting, not a point read. `oc_agy.turn_reply` and socketless `wait_turn` / forks. |
| `receipt` | Exact execution/message receipt | None | No | Point read plus body size. Send reconciliation and App retained Send. |
| `context` | Bound/current generation; same transcript and delivery path when attached; completed invocation history | Reconciliation and receipts when attached with a hook reference | Yes, conditional | History/proof/file work; compact output still scans history. Per-session context MCP, `oc_agy.context_of` / info. |
| `fork_call` | Private generation binding, exact call/control evidence | None | No | Binding validation and stored call evidence. Native Manager self-fork proof. |
| `launch` | Immutable launch facts, source and executable files | Workspace, generation snapshots, registered execution; scheduled ACP setup | Yes | File creation/hashing plus asynchronously awaited native startup; duplicate launch returns `state`. Seat quick and native Manager/Conductor adapters. |
| `send` | Exact receipt, current owner/generation, optional idle gate | Durable input receipt and execution, then scheduled prompt/control/raw writes | Yes | Durable admission followed by ACP round trip; duplicate input reads its receipt without replay. `oc_agy.deliver`, steer/ask and App Send. |
| `_hook` | Bound native hook, transcript, calls and delivery histories | Raw hook, source/native evidence, work state, hook response and result/batch evidence | Yes | Boundary-driven history scans, proof work and durable response; not a timer poll. Copied `agy_hooks.main`. |
| `_hook_emitted` | Bound hook response and exact response hash | Hook state and emitted batch/result state | Yes | Stored batch/result updates; stdout emission is not native acceptance. Copied `agy_hooks.main`. |
| `close` | Current record, owner, optional idle gate and process evidence | Closing/closed/timeout records; ACP close and exit evidence | Yes | Native round trip, drains and process wait, bounded by default 30 s. Explicit `oc_agy.close`; internal failed-start close uses `Native.close`. |
| `fork` | Source state, fork admissibility, transcript and delivery provenance | Child execution, unresolved child delivery, workspace and frontend setup | Yes | Source history/proof scan plus new native session; `oc_agy.fork` and seat fork/self-fork. |
| `resume` | Ended owner evidence and prior native history | New generation, snapshots and attachment reconciliation; same execution/conversation | Yes | History validation and native startup via `_attach`; explicit reconnect/resume. |
| `load` | Same attachment evidence and stored native history | Same generation machinery; suppresses loaded history as new spend | Yes | History validation and native startup via `_attach`; explicit load adapter. |

`card` is an internal projection, not a separate dispatch verb. It uses
`Delivery(create=False).report`, `work_status` and `socket_occupied`, with no native
file read, context calculation, reconciliation or write. It still scans that
execution's result history and computes its report before projecting compact fields.

### Pollers and boundary triggers

`oc_agy.wait` and `wait_turn` default to one state read per 5 s; startup readiness
polls every 0.25 s. The App list follower can run every 1 s while recently requested;
the engine keeper runs a 5 s pass and pages the stored feed. Conversation and Refine
requests add live state and history reads; Refine can walk the whole conversation.
These are static call structures, not attribution of the observed aggregate rate.

`agy_hooks.py` is copied to each generation's `hook.py`. Native configured hook events
start it, and it calls `_hook` once, emits the retained response, then acknowledges
`_hook_emitted` unless another callback process owns that response.
`agy_context_mcp.handle` makes one bound `context` host call per `context_status`
tool call, on a fresh client connection. Neither script has a periodic polling loop.

## What actually releases processes?

```mermaid
flowchart TD
    End["ACP end_turn, Stop fullyIdle and required delivery settled"]
    Done["phase done; frontend can remain owned and alive"]
    Collect["oc_agy.collection: attributed Result returned to caller"]
    Explicit["Explicit Runtime.close, or internal failed-start Native.close"]
    Close["ACP session/close retires conversation worker"]
    Front["Close local input; channel frontend also receives exact-process terminate"]
    Exit["Native.exited: wait, drain output, release local lock, record owner evidence"]
    Gone["Positive frontend absence and unheld owner lock"]
    Keep["Host records, generation files and native history remain"]
    Restart["Runtime.stop: observer descriptors/tasks only on channels"]
    Survives["Existing native owner and its actual work state survive"]
    End --> Done --> Collect
    Done -.->|"No automatic close edge"| Explicit
    Explicit --> Close --> Front --> Exit --> Gone --> Keep
    Restart -->|"Same native frontend survives for warm attachment"| Survives
```

No idle Neon collector is wired in this baseline. `Host.lifecycle_tick` iterates
`Host.sessions`, not `Host.antigravity.sessions`. `Runtime.stop` deliberately preserves
channel frontends and native work; a host restart is not a reap.
Natural exit records gone ownership, but leaves the execution and `Native` object
registered until an explicit close or later attachment replaces/removes it.
The setup-task dictionary also retains finished tasks; no periodic eviction exists.

`Runtime.close` reports success only after checked frontend absence and an unheld
owner lock. That evidence is not a process-tree census: it does not independently
prove every worker, MCP child, background tool or zombie has disappeared.
The live lifecycle probes must establish descendant and RAM release separately.
There is no Neon forget/retention executor here; close does not delete database rows,
raw files, immutable result artifacts or native conversation history.

## Scaling and neighboring work

The main scaling boundaries are history-sized parsing and proof work on the shared
loop; full-history card reports
behind otherwise indexed feeds; state/list reply size; native file and artifact
retention; and one process tree plus host descriptors/tasks per frontend with no
idle reap. Large output limits do not bound these internal costs.

The morning diagnosis [ap:G4DHFE] reported about 6 Antigravity calls/s, 8,100 s of
15,600 s in those calls, a 42.9 s maximum and about 5 GB of replies; 152 live Neon
sessions comprised 525 processes and about 73 GB RSS. Those are cited historical
measurements, not a measurement performed for this diagram.

- **Standing seats core / Neon Piece 1, [ap:KAGHVA]:** its stored `changes`, `select`
  and `inputs` feed and its `oc_agy.collection`-based watch occupy the indexed
  observation and Result-collection boxes above, not the live state reconciler or
  process reaper. Its newer landing decision [ap:5KH3SI] records Piece 1 live on
  `91b01d95`; the worktree names in earlier briefs are historical, not proof it is
  still unmerged.
- **Held tool-call projection, [ap:JAH8L8]:** locked interface [ap:8WPOBJ] and Q&A
  [ap:S4RF17] extend stored events with tool evidence and a `tool_step` snapshot seam.
  Its saved producer/consumer branch is held, not this diagram's baseline. That
  seam belongs beside stored `events`, not inside `state`, and its future read
  cost still matters on the same host loop. The current empty call arrays are not
  evidence that no native tools ran.
- **Halted read-path fix, [ap:JT3L2U]:** its incomplete static caller census
  [ap:6X1ZM9] and final reconnaissance Result [ap:LI1A3Q] identify App, CLI,
  hooks, context MCP and engine paths above. The final Result corrects the
  census's ordinary App Neon estimate to one changes request per lap, or
  60 requests/min at a one-second cadence before extra pages and selections;
  it is not 120 Neon requests/min merely because Claude is also polled.
  It made no production fix, live rate measurement or accepted replacement read
  architecture. Its proposed work is not present behavior.

The account quota subprocess and App usage cache are separate from all of these
per-session context reads. Reuse [the maintained usage architecture](opc-neon-usage.md)
for the provider-wide hourly quota attempt, original observation clocks, named
accounts and pooled estimate; none of those makes an idle session collectible.
