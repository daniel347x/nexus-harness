# Claude host core, read front door and health

**Beacon tags:** `opc-host-core`, `opc-claude-host-sessions`.
The session lifecycle is detailed in [opc-claude-host-sessions.md](opc-claude-host-sessions.md);
persistence, Syncer durability and cross-runtime retention in
[opc-host-store.md](opc-host-store.md); and row projection/working-store
retirement in [opc-rows.md](opc-rows.md).
This is the existing implementation, not a proposed isolation design.
Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

## Processes and ownership

```mermaid
flowchart TB
    CLI["CLI and App clients<br/>client.Client: fresh length-prefixed Unix connection"]
    Socket["One owner-only Unix listener<br/>wire.read_packet and SO_PEERCRED"]
    Door["claude-door<br/>frontdoor.door_main<br/>accepts beside the core; no Store"]
    CoreAccept["Core FrontDoor.listen / take / route"]
    Core["Host.connection → Host.dispatch<br/>one asyncio loop; sole host Store writer"]
    Forker["reader.fork_parent<br/>forked before Host opens Store or starts threads<br/>fixed startup modules; owns child pidfds"]
    Front["claude-reader<br/>reader._Reader<br/>queue, held callers, bounded fenced answers (FENCED_MAX=128)<br/>and nonblocking reply sender; stamps post-fence CorePage writer age (R8)"]
    Query["Four claude-rq workers by default<br/>reader._WorkerProcess<br/>one interpreter and read-only connection each"]
    Bulk["One claude-rbulk worker<br/>inventory by all; Neon changes from 0"]
    Catalog["Committed Claude cards and catalog_meta<br/>cards.derive adds card_writer.claude_card as card1<br/>CARD_FORMAT 3: one background restage"]
    Tick["reader.CorePage: one memfd, core writer<br/>tick_mono_ns, tick_wall_ms, ticks"]
    DB["host.sqlite3<br/>Store records, events, receipts and journals"]
    Native["Resident Claude NativeSession tasks<br/>writer, stdout, stderr, exit and controls"]
    Neon["Antigravity Runtime.dispatch<br/>mutations and native boundaries; stored reads only while the Reader is off"]
    AgyReads["agy_reads.answer<br/>stored Neon reads: never writes, never computes a card;<br/>paged inventories and events; one large record whole"]
    Sync["Optional Syncer thread<br/>durability barriers and channel tail"]
    Projector["Optional claude-projector process<br/>rows.sqlite3"]

    CLI --> Socket
    Socket --> Door
    Socket --> CoreAccept
    Door -->|"reader_bound and ready route"| Front
    Door -->|"Every other packet"| CoreAccept
    CoreAccept -->|"Reader on and reader_bound"| Front
    CoreAccept -->|"Core verb or Reader off"| Core
    Front --> Query
    Front --> Bulk
    Query -->|"Short read snapshot"| Catalog
    Query --> DB
    Query -->|"method antigravity"| AgyReads
    Bulk --> AgyReads
    Neon -->|"stored reads, Reader off"| AgyReads
    AgyReads --> DB
    Bulk --> Catalog
    Core -->|"serve creates; measure_loop_lag writes each wake"| Tick
    Tick -.->|"descriptor handed at child spawn; unfenced age read in worker"| Query
    Tick -.->|"post-fence age stamped on fenced card/changes release (R8)"| Front
    Tick -.-> Bulk
    Core --> Native
    Core --> Neon
    Core --> DB
    DB -->|"record hook in the same transaction"| Catalog
    Core --> Sync
    Sync -.->|"published boundary releases fenced answers via fence_covered (R8)"| Front
    Core --> Projector
    Forker -.-> Door
    Forker -.-> Front
    Forker -.-> Query
    Forker -.-> Bulk
    Forker -.-> Projector
```

The fork parent owns only its exact children; the core remains the native
session owner. A Reader never launches or controls a native process.
`reader.fork_parent`, `reader._Children`, `reader.ReaderLink` and
`reader.read_host` establish these boundaries. `host_start.start_admission`
and `Host.__init__` retain the host lock and startup operation identity.
The Reader switch is stored in `catalog_meta.reader`, defaulting to off;
`FrontDoor.route` also requires a serving Catalog for card-based verbs.
An in-process Host without a fork parent has no Reader service.

`Host.serve` creates `reader.CorePage` before starting the attached parts.
Its descriptor reaches every Reader child, including the Reader front and any
replacement child, through the fork parent's descriptor handoff.
`Host.measure_loop_lag` writes the page at every one-second wake; it writes no
store row. Unfenced answers stamp `writer.tick_age_ms` in the worker via shared
`reader.decorate_writer`; fenced writer-age carriers (`session`, and
`antigravity` `card`/`changes`/`select`/`list`, including unchanged held
`changes` deadline answers) leave `writer` unstamped in the worker so the
Reader front (`_Reader`, mapping `core_page_fd` read-only via `CorePage`)
stamps post-fence `writer` via `decorate_writer` immediately after
`syncer.fence_covered` releases the entry (part 1 R8). Host card writers are
stalled above 10,000 ms; the `session_card` store-kind table also defines the
engine's 30,000 ms bound. A Reader never asks or waits for the core to supply
that age.

Card answers carrying `card1` gain `writer` on the body and on `card1`.
Every `changes` answer also carries top-level `writer`, including empty and
held-deadline answers. The stored card remains unchanged. Filtered Neon
`list` rows are state projections without `card1` and gain neither key;
callers needing the lifecycle card read `card`. The stored-form adapters
preserve answer-time age, so `session_card.phase` reads a stalled card
`unknown`. Neon's `work_status` reads its `phase` directly from
`session_card.phase(neon_card(...))` (H2).

## Exact routing, not a generic read/write split

`reader.reader_bound(packet)` is the one routing predicate, asked by
`FrontDoor.route`, the door's `_Door._route` and the Reader's `_admit`: a
method in `reader.READER_VERBS`, or `antigravity` with an operation in
`reader.NEON_READER_OPERATIONS` or `context` without a `binding` (part 1 R4,
[ap:NQ6Z23] §6). `CATALOG_VERBS` adds the Catalog's readiness:

| Route with Reader on | Methods |
|---|---|
| Reader; Catalog must serve | `state`, `list`, `program_activity`, `session`, `live`, `inventory`, `changes`, `quota`, `seat_facts` |
| Reader; no Catalog readiness dependency | `receipt`, `permission_receipt`, `replay`, `subscribe`, `raw`, `raw_frames`, `rows`, `rows_changed`, `row_witnesses`, `row_diagnostics`, `incidents`, `incident`, `recoveries`, `quota_checks`, `working_store_status` |
| Reader; stored Neon reads (`antigravity`) | `state`, `card`, filtered `list`, `changes`, `select`, `inputs`, `events`, `turn_reply`, `receipt`, `resolve`, `export_original`, and `context` without a `binding`: answered by `agy_reads.answer` on the worker's read-only connection; `changes` from 0 on the bulk worker |
| Routed but not implemented or advertised | Neon `delivery` is in `NEON_READER_OPERATIONS`, but `agy_reads.answer` currently rejects it as not a stored read; callers check `antigravity_operations` before using it. |
| Front door switch operation | `reader_switch` |
| Core | Every other method, including `health` (with `lifecycle` and on-demand `lifecycle_memory`), `hold`, `release`, `close_input`, `control_receipt`, `tool_snapshot`, launch/resume/reconnect, Send/steer, controls, context reads, account and observer operations, forget/reinstate, rows/sync switches, and every `antigravity` mutation or native boundary (`launch`, `send`, `close`, `hold`, `release`, `fork`, `resume`, `load`, `_hook`, `_hook_emitted`, `fork_call`, the bound `context`) |

When the Reader is off, reads run in the core. While the Catalog is not
serving, its methods stay on the core: questions return `questions_not_ready`,
`list` and `program_activity` await the background build, and `state` can use
the record path (`Host.dispatch`, `Host.catalog_built`).
Reader failure after an eligible handoff returns `ReaderUnavailable`; there
is no load-dependent fallback to the core. A handed-off connection permits
one request only. `inventory by all` uses the separate bulk worker; other
inventory selectors use ordinary query workers.

With the Reader off, `Host.dispatch` awaits `Runtime.dispatch` for every
`antigravity` operation, and its stored reads run `agy_reads.answer` on the core
connection: the same function, so the same bytes, but on the loop. A Neon
`receipt` or `state` the Reader answers takes the durability fence Claude's
`receipt` takes (`syncer.reader_fence` in the worker, held in the Reader front
until non-blocking `syncer.fence_covered` releases it; part 1 R8). Bounds are
`agy_reads.answer`'s own: `limit` and the id lists at most 200
(`limit_too_large`); `changes`, `select`, `list`, `events` and `export_original`
apply the 1 MiB page rule with at least one whole row. Continue by `next_after`,
by `changes.version`, or by `events.next_offset`, according to the operation.
An indivisible large row and a single-record answer travel whole. `resolve`
uses a primary-key UUID range with `LIMIT 2`, not an inventory walk.
Claude context and control operations remain
core-owned because they can issue native controls or depend on live owner state.

## What can hold the core, and what only waits

`Host.connection` dispatches a request on the core and serializes its reply.
An async wait releases the loop; synchronous Python, file operations, SQLite
work and inline sync before the next await do not. There is no general
per-verb CPU or wall-time deadline in `Host.dispatch`.

| Work | Existing execution boundary and timing |
|---|---|
| Native frames | `NativeSession.stdout` → `frame` → `project`; state projection and its transaction execute on the core. Raw retention and inline durability can hold it. |
| Neon methods | Stored operations use the Reader's `agy_reads.answer`, or the same function on the core while routing is off or unattached. Native boundaries still run their sequence synchronously; observer reconciliation runs in its worker process and applies version-checked frames on the core. |
| Claude cards | `Cards.record_hook` / `stage_record` derive cards in the record transaction. `Cards.step` targets 12 ms of work inline or 6 ms in group mode; that is not a preemptive SQLite or commit deadline. |
| Channel tail | `channels.tail_tick` checks resident readers every 50 ms in inline mode. Group mode uses the Syncer thread's tail and read coalescing instead. |
| Lifecycle | `Supervisor.run` sleeps one second between passes; `Supervisor.tick` visits live sessions and due agenda work. `Host.lifecycle_tick` drives `close_task.release_tick` on both runtimes, `Host.maintain_working_store`, bounded Neon backfill/observer ticks, and `collector.Collector.tick()` (card-change and deadline judgements over Claude and Neon, capped at 16 judgements/tick and 4 closes in flight, zero observing calls; no 180 s sweep). Card computation belongs to the separate publisher. |
| Working-store maintenance | `Host.maintain_working_store` runs a cooperative 20 ms / 250-entry slice per 1 s `lifecycle_tick` on the core loop: fetches 61,440 B `SOCK_SEQPACKET` candidate/legacy pages from the Projector link in file mode (or scans inline), deletes obsolete legacy sets, retires closed-stream deltas (`Store.retire_stream_batch`), collects inline `row_parts`, and runs `Store.reclaim_pages(64)`. Batches use deferred durability under group sync (one `Syncer.durable()` fence per file-mode pass); individual SQLite/raw slices remain synchronous on the core thread. |
| Forget | `Host.run_forgets` deletes up to 2,000 rows per batch across `FORGET_TABLES` (including `working_store`) with an adaptive 3 ms transaction target, yields eight loop turns, and removes files in an executor. Individual database work is still synchronous. |
| Durability | Inline mode syncs synchronously. Group mode defers Neon record, offset and retained-raw writes to the existing `Syncer` round; spawn, prompt frames, ACP close and hook responses await durability. Acceptance reads end their snapshot and return their fence immediately to the Reader front, which holds fenced answers (bounded by `FENCED_MAX`) until `syncer.fence_covered` releases them (part 1 R8). See [opc-host-store.md](opc-host-store.md), [opc-rows.md](opc-rows.md) and the host manual. |

These are code budgets and cadences, not measured latency guarantees.
External observations must name the answering host's startup commit and their
measurement interval; current source alone cannot assign a duration to a verb.

## Reader queues, holds and release

`reader._Reader` has a 256-waiting-request queue, four query workers by
default and one bulk worker. Each worker runs the same read implementation
in a short read-only transaction and ends the snapshot before sending.
`reader.StatementBudget` cuts each SQLite statement after 7 million VM
steps, the configured approximation of 200 ms of database work; it does not
preempt arbitrary Python, raw-file reads or JSON encoding.

Held `subscribe` and supported `since`/`wait` requests live in the front,
not in occupied workers. Its `PRAGMA data_version` watcher runs every 20 ms,
rechecks are scheduled at most 20 times per second, `wait` is at most 60 s,
and at most 1,024 callers are held (`catalog/waits.py:hold_terms`,
`hold_ready`; `reader._Reader`, `_Wake`). A Neon `changes` with `hold_ms`
(at most 30 s) is held the same way: one look, a wake on registration, a
re-query on each `data_version` wake (`agy_reads.changed_since`), and its last
query's answer at `hold_ms`. Held `subscribe` callers also record
their initial local `source_revision` (`subscribe_rev`) and wake/reply
immediately when that session's `working_store` revision advances or it is
tombstoned by `forget` (never spuriously on unrelated sessions' allocation
heads). Both `reader.ChildLink._from_child` and `projector._Link._from_projector`
read with `recvmsg(65536)` and fail the link visibly on `MSG_TRUNC` or
malformed packets. An abandoned sender is dropped
after 30 s. A query unanswered for 30 s loses that caller; this is not an
execution kill. Ended children use individual restart backoff of 1–30 s.
Startup waits at most 5 s for Reader readiness,
then the host serves regardless. The door waits at most 1 s for an incomplete
first packet before handing it to the core.

Under group sync, receipt-bearing reads capture their durability fence inside
the read snapshot (`syncer.reader_fence`) and return immediately to the Reader
front so the query worker stays free for unrelated reads (part 1 R8). The front
holds fenced answers in its own set beside held callers (outside `HELD_MAX`,
bounded by `FENCED_MAX=128`, answering `busy` on overflow without reporting an
admission; no timer releases a fenced answer; disconnects drop and decrement
`fenced`; reported in `health.reader.fenced` with count and oldest age). On
each wake and every 1 ms while any fenced answer is held, one shared
`syncer.fence_covered` check reads the 128-byte published boundary (plus `-shm`
only while any fence position is unknown, and `meta.sync_run` at most every
50 ms with zero busy timeout on the watcher connection). Neon answers use that
same fence: an unwritten receipt, or a state/card/inventory row carrying a
pending input, waits in the front for the round; held `changes` whose re-query
is fenced moves from `held` to `fenced` and counts once.

At core EOF the fork parent kills its exact door children immediately, gives
its other exact children 2 s to end, then reaps them; it never signals a native
session (`reader._Children.end_with_core`). Native sessions and their retained
channels have a different lifetime.

## Health is several different observations

| Source | What it measures, and what it does not |
|---|---|
| `metrics.VerbCounters` via `Host.connection` | Parsed core request through written reply: counts, errors/lost replies, total/max latency, latency buckets and reply bytes, per method (`verbs`), per operation (`verbs_by_operation`) and per caller label (`verbs_by_caller`; P1 [ap:NQ6Z23] §5.2). It includes await time; it is not core CPU time and excludes requests routed before the timer starts. |
| `metrics.StepRecorder` | Individual event-loop callbacks holding the thread at least 50 ms, coroutine/verb/operation/caller and peer-pid attribution and busy fraction. It is not a complete end-to-end request trace. |
| `Host.measure_loop_lag` | Loop scheduling delay sampled independently; load/startup evidence is exposed by `Host.load_health`. Each wake also writes the memory-only `CorePage` that Readers use for card writer age. |
| `reader.ReaderLink.health`, `DoorLink` | Reader handoffs, refusals, queues, held/fenced/running/sending work (`health.reader.fenced` count, peak and oldest age), process RSS/CPU, door `to_core` / `to_reader`, stage histograms, and the Reader's answers per operation and per caller (`health.reader.verbs_by_operation`, `verbs_by_caller`: the core's fields and keys, every front since the core started; a held request is timed from its last look). These calls do not enter the core verb timer. |
| `call_timing.CallTimings.observe` | Native model-call send/first-token/last-token clocks, with late-read qualification. This is not the host IPC latency meter. |
| `collector.Collector.health` / `measure_lifecycle_memory` | `health.lifecycle` summarizes resident counts by class, `past_grace` (`count`, `by_class`, `without_item`), `causes_open`, `oldest_cause_age_s`, `closes_in_flight`, `close_stuck`, `defunct_children`, `deadlines` and `judged_last_minute` from the collector's in-memory index with zero store reads; `health` with `lifecycle_memory: true` computes `/proc/*/smaps_rollup` RSS/PSS per class and over past-grace sessions in a worker thread. |
| `metrics.render`, `render_reader`; `scripts/oc_claude.py:main` | `oc.sh claude health` presents the above counters; `--json` retains the underlying fields. Health capability flags do not certify native work, collection or feature acceptance. |

The stage clocks start when the front door takes a request, not when a client
first attempts to connect. Add client timing to measure that missing interval.
