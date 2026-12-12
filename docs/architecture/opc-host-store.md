# Host persistence, durability and retained history

Beacon topic: `opc-host-store`. Related topics: `opc-rows` for the detailed
[raw-backed row projection](opc-rows.md), `opc-history` for permanent
conversation copies and trimming, and `opc-seat-lifecycle` for runtime state.

This describes the Phase 2 control-store cutover. Closing a process, retaining a
conversation, retiring closed-stream event deltas, deleting a conversation's
working journal and shrinking a database file are different operations. The
host's `events` table is a working journal inside `host.sqlite3`, not a separate
events database. Neon shares `host.sqlite3`'s physical file, SQLite connection,
durability machinery and physical page-reclamation/compaction path, but not
Claude's logical working-store retirement, v2 payload slimming, row projector
or `forget` operation. OpenCode's native database belongs to its own service.

## Stores and write owners

```mermaid
flowchart TB
    Claude["Claude Code process<br/>native transcript in ~/.claude/projects"]
    CIn["NativeSession and Supervisor<br/>read, Send, permission, control,<br/>result, incident and recovery steps"]
    Raw["Host generation files<br/>stdin.bin, stdout.bin, stderr.bin<br/>prompt and launch settings"]
    Store["Store.batch / Store.commit<br/>one host SQLite connection"]
    subgraph HostDB["host.sqlite3"]
        Sessions["sessions<br/>Claude registry, first turn, input close,<br/>open request coordinates and generation auth witnesses"]
        Journal["events<br/>global seq, time, kind, detail,<br/>raw stream byte coordinates"]
        Effects["receipts, controls, escalations,<br/>workflowy_invocations, recoveries, results<br/>exact delivery and active control evidence"]
        Service["quota_checks, observations,<br/>observer_recoveries<br/>service operations, often sid = empty"]
        Derived["stream_ends, background_task_inputs<br/>direct byte ends and exact active-generation task inputs"]
        Catalog["cards, catalog_meta<br/>indexed Claude inventory and versions"]
        Agenda["agenda<br/>only journal work still owed"]
        Legacy["Legacy row payload tables retained untouched<br/>host row_sets and inline projection retired"]
        Working["working_store<br/>per-sid local revisions, retired_through,<br/>counters, continuations and limitations"]
        Meta["meta, sqlite_sequence<br/>identity, modes, epochs, compaction gen,<br/>global revision and non-retreating event_head"]
        NeonDB["agy_records, agy_events,<br/>agy_versions, agy_meta<br/>independent Neon records and change feed<br/>(no logical retirement or forget)"]
        NeonCards["agy_cards, agy_backfill<br/>stored Neon cards and their persistent card and order marks;<br/>agy_meta.derived_version"]
        NeonOrder["agy_event_order<br/>the kept order: each execution's conversation<br/>in the pin's order, under order epochs;<br/>agy_receipts_by_acceptance index"]
    end
    Neon["Neon Runtime / Native / Delivery / Transcript<br/>ACP, hooks and native source observation"]
    NFiles["antigravity execution folders<br/>ACP captures, delivery chunks,<br/>native source and transcript evidence"]
    Projection["Separate file Projector<br/>transitional until Phase 3 removal"]
    Rows["rows.sqlite3<br/>rows, row_parts, row_keys,<br/>row_diagnostics, row_incidents, row_sets<br/>plus rows_meta (incremental auto_vacuum)"]
    Maintain["Host.maintain_working_store<br/>20 ms / 250-entry slice per 1 s tick<br/>delta retirement, legacy delete, parts, reclaim"]
    Compact["Guarded claude_restart --compact-store<br/>offline auto_vacuum=INCREMENTAL + VACUUM<br/>(never --warm; Claude native_absence only)"]
    Reads["Core or read-only Reader processes<br/>Catalog questions, replay, raw, receipts,<br/>working_store_status, projector.answer and agy_reads.answer"]
    App["Manager App<br/>ClaudeFacade, conversation_rows,<br/>lean_rows and selected-call readers"]
    OC["OpenCode service<br/>opencode.db sessions, messages and parts<br/>separate native storage owner"]

    Claude --> CIn
    Claude --> Raw
    Raw --> CIn --> Store
    Store --> Sessions
    Store --> Journal
    Store --> Effects
    Store --> Service
    Store --> Derived
    Store --> Working
    Store --> Meta
    Sessions -->|"record_hook, same transaction"| Catalog
    Effects -->|"journal_hook, same transaction"| Agenda
    Service -->|"journal_hook, same transaction"| Agenda
    Neon --> NFiles
    Neon -->|"agy_put / agy_event, same commit funnel"| Store
    Store --> NeonDB
    Store -->|"a changed agy_put marks card = 0, same transaction"| NeonCards
    NeonCards -->|"marked executions, newest write first"| Publisher["Runtime.card_publisher / backfill_tick<br/>card_body in a worker thread,<br/>own read-only connection"]
    Publisher -->|"Runtime.store_card: compare-and-set,<br/>deferred batch"| Store
    Store -->|"a native agy_put writes its order row, same transaction;<br/>out of order marks ordered = 0"| NeonOrder
    NeonCards -->|"ordered = 0, newest write first"| Rebuild["Runtime.backfill_tick → Store.agy_order_rebuild<br/>plan in a worker thread; batches of ≤ 500 rows,<br/>catch-up and flip, deferred; agy_order_sweep"]
    Rebuild --> NeonOrder
    Journal --> Projection
    Effects --> Projection
    Raw --> Projection
    Projection -->|"file mode only"| Rows
    Rows -->|"working_store_candidates over _Link"| Maintain
    Maintain -->|"retire closed-stream deltas, deferred"| Journal
    Maintain -->|"local/global revisions and counters"| Working
    Maintain -->|"reclaim_pages(64), deferred"| Store
    Compact -->|"offline VACUUM on shared file"| HostDB
    Compact -->|"offline VACUUM"| Rows
    Catalog --> Reads
    Journal --> Reads
    Effects --> Reads
    Working --> Reads
    Legacy --> Reads
    Rows --> Reads
    Raw --> Reads
    Reads --> App
    NeonDB --> Reads
    NeonCards --> Reads
    NeonOrder --> Reads
    NFiles -->|"native boundary or shadow observer; never a stored read"| Neon
    OC -->|"native API reader"| App
```

`Store.__init__` creates the base tables and indexes, including `working_store`,
and sets `PRAGMA auto_vacuum = INCREMENTAL` on fresh `host.sqlite3` files.
Catalog and Agenda attach their derived tables separately. On open, one explicit
`Store.batch` transfers only the incident bodies named by session
`pending_escalations` into `escalations` and strictly active-generation Workflowy
associations and exact decisions/outcomes into `workflowy_invocations`, then directly drops `permissions`,
`incidents`, `watch_coverage`, `watch_notices` and `row_sets`, and deletes
`meta.stream_ends_through`. No v2 migration rewrites event, Neon or row bodies.
The row payload tables and the Projector source remain unchanged for Phase 3.
Inline projection is retired and file rows are the default. This branch-only
intermediate state is not a standalone Projector activation: its legacy-schema
dependencies are removed at the later unit join.
The active control projection preserves a live invocation's original recovery
key; no permission row or historical generation is migrated or retained.

`events.detail` for a native frame is small metadata (including
`detail.source_index` via `stream_header` on new ingress), not its full JSON
body. Native permission dedupe is generation-local memory; only active Workflowy
associations, exact response decisions and outcomes persist in
`workflowy_invocations`, wiped at generation exit. Attention alone creates an
`escalations` row. Singular `incident` and `resolve_incident` keep their live
Manager shape over that table; ordinary operational notices remain journal events.
Plural `incidents`, `permission_receipt` and host IPC `subscribe` are retired.

Legacy `receipts` are recreated atomically while `events` still exists. An exact
original is stored once, an equal submission is null on disk, a distinct submission
is kept, and `body_sha256` hashes the original UTF-8 bytes. Existing intent cursors
or matching user-intent events backfill `queued` and `accepted_seq`; `receipt_seq`
starts at the maximum event or backfilled acceptance sequence. Every new admission
increments it inside the same transaction before enqueueing stdin. Only the Store
read boundary restores `submitted = original`, exposing every existing status flag
unchanged to Door, Desk, recovery and IPC readers.

Phase 2 adds typed first-turn, primary-result and receipt-delivery facts.
Existing raw-gap evidence survives as a session fact for empty-history proof,
not a new protocol hold for an otherwise valid stdin intent.
`inputs(execution_id, seen, newest, after_seq, limit)` pages the indexed
`queued = 1` acceptance interval `(seen, newest]`; a missing or forgotten endpoint
or session returns `complete: false`. Meta reads this verb rather than replaying
conversation events. Adoption reads `stdin_closed_generation` and tiny
`pending_native_requests_json` coordinates, plus active `workflowy_invocations`,
without querying the event journal.

`sessions.prior_generations_json` keeps one compact verified `auth_witness`
for every initialized generation, including generation one and the current
generation. Live initialize and primary init upsert the same pure witness shape
as startup backfill; rollover stamps the old interval before replacing its
account-bearing record. A host change between those two initialization facts
retains the SDK response in its control receipt and a tiny primary init proof
only until the complete witness is persisted. One startup transfer reads retained history while it
still exists. `ensure_generation_auth_witness` is the reusable raw-only
pre-truncation seam; no truncation runs in Phase 2. `oc_claude_usage.read_host`
reads only session records and those persisted witnesses.

`background_task_inputs` stores exact lexical primary Bash and explicit
background tool inputs outside `sessions.record`. Payloads up to 65,536 UTF-8
bytes are retained; larger ones store `oversize = 1, input_raw = NULL`.
Task/run correlation works in either native frame order. Generation exit and
forget remove the rows. Observations and doorbell previews read this table
through the getter or read-only `background_task_input` IPC, with no event or
raw-file fallback. The old `task_inputs` index, coverage trigger and
`tool_snapshot` IPC are removed; active task summaries stay lean.
Pre-cutover observation rows remain actionable: revalidation compares the same
semantic input, scope and tool identity, ignoring only their retired event cursor.

Bounded maintenance expires receipts 30 days after session closure, resolved
escalations after 30 days, quota checks after 90 days, finished observer reports
after seven days and Neon events after 30 days. Responded or terminal Claude
controls retire with their generation. ACP-frame and stderr copies no longer
write Neon event rows; native-hook offset pointers remain.

## Commit is not always durable acceptance

```mermaid
flowchart TD
    Write["Host operation or native read"]
    Bytes["Raw files written or native channel bytes read<br/>Store.append_raw / sync_raw: under group sync<br/>the raw hook hands each file to the round"]
    Batch["Store.batch<br/>events, effects, session and derived hooks<br/>one outer transaction"]
    Commit["SQLite commit<br/>publish committed hooks and counters<br/>advance commit_seq"]
    Mode{"Sync mode at this start"}
    Full["Inline mode<br/>raw fsync before indexing<br/>SQLite WAL synchronous FULL"]
    Group["Group mode<br/>SQLite WAL synchronous NORMAL<br/>wal_autocheckpoint = 0"]
    Defer{"Deferred batch or deferred scope?<br/>every Neon batch and agy_event: yes (part 1 R5)"}
    Inline["Syncer._sync_hook → _inline<br/>sync owed raw and new files, then WAL<br/>on the calling core thread"]
    Round["Syncer thread, _cycle / _log_round<br/>capture target, sync raw obligations,<br/>then WAL and publish boundary"]
    Barrier["Syncer.durable<br/>wait for commit target and required channel bytes<br/>before external effect or acceptance"]
    Fence["Acceptance fence: unsynced_acceptance<br/>(antigravity by operation: an unwritten receipt,<br/>a row with a pending input); core awaits durable,<br/>Reader worker returns fence to Reader front (FR),<br/>which holds up to FENCED_MAX until fence_covered releases it (R8)"]
    Reply["CLI write, process spawn or acknowledged reply"]
    Checkpoint["Checkpoint thread: PASSIVE<br/>core _finish_log tail<br/>copies WAL pages, does not delete records"]

    Write --> Bytes --> Batch --> Commit --> Mode
    Mode -->|"inline"| Full --> Reply
    Mode -->|"group"| Group --> Defer
    Defer -->|"no"| Inline --> Reply
    Defer -->|"yes"| Round --> Barrier --> Reply
    Commit -->|"an answer reporting an admission"| Fence --> Reply
    Round -.->|"published boundary releases fenced answers (R8)"| Fence
    Round --> Checkpoint
```

Group mode batches pending durability work at least every 25 ms and wakes
channel readers using inotify with a 50 ms fallback sweep. Ordinary data
reads coalesce for 100 ms; control frames and results wake promptly.
`_Records` retains bounded activity and non-null subagent cursor coalescing.
Adoption keeps the committed timestamps; no event-history re-derivation runs.
Projection passes into the separate rows file use WAL with `synchronous=NORMAL`:
those rows are derived, not the acceptance journal.

Under group sync, Claude working-store maintenance (`Host.maintain_working_store`,
`Store.retire_stream_batch(defer_sync=True)`
and `Store.reclaim_pages(defer_sync=True)`) runs through **deferred**
`Store.batch` / tracked commits so it rides on `Syncer`'s background log round
and existing `PASSIVE` checkpoint / `_finish_log` tail without inline
core-thread `fsync` (file-mode maintenance awaits `Syncer.durable()` once per
pass before mutating `host.sqlite3`).

Neon reads write nothing ([ap:NQ6Z23] N1): `state`, `card`, filtered `list`,
`changes`, `select`, `inputs`, `events`, `tool_step`, `turn_reply`, `receipt`,
`resolve`, `export_original` and unbound `context` use the one `agy_reads.answer`, on the
Reader while enabled and attached, otherwise on the core. Record, card and
receipt come from one read transaction; no read computes a card or report.
Neon writes run at native boundaries
(`Runtime.reconcile_owned` → `Delivery.reconcile` → `Delivery.put` → `Store.agy_put`), in hooks,
ACP frames and mutations, for each record whose JSON text changed (`Store.agy_put` returns with no
statement, commit, version bump or sync when the text is equal, part 1 R1, [ap:HD87GC]). A
changed `agy_put` also sets `agy_backfill.card = 0` and `agy_meta.derived_version` in
the same transaction, then wakes the card publisher; it never publishes.
`agy_put_encoded` accepts `AgyEncodedPut` or legacy five-tuples and compares all
texts before opening a batch, including intra-frame rewrites. An unchanged frame
makes no commit, version increment, sync or wake. A changed frame bumps the shared
version once by its changed-host count and updates each host's metadata once;
card wakes follow the outer commit.

Every Neon write commits **deferred** (part 1 R5): `Store.agy_put`'s own batch, `agy_put_encoded`,
`agy_event` and every outer batch the Neon code opens (`defer_sync=True`), so under group sync no
Neon site reaches `Syncer._inline` and the group round syncs them. The retained raw files (`hooks.bin`,
`stdin.bin`, a pipe's `stdout.bin`/`stderr.bin`) are appended by `Store.append_raw`, Claude's raw path; a
channel file read up to an offset commit and the transcript capture are synced by `Store.sync_raw`: the
Syncer's raw hook takes each into the next round, before the log sync covering the commit that names the
bytes. A newly created capture's parent directory goes through `Store.created_hook`
to `Syncer._made` strictly while the Syncer is running; otherwise it is fsynced
inline. Delivery's retained originals go
through `Store.agy_file_put` to the Syncer's group file variants (`Store.group_files`). Each effect waits
at `Syncer.durable` first: `Native.send` after its receipt commits and before the prompt frame, the
`closing` record before ACP `session/close`, the launch facts before the spawn, the `_hook` response
before it is returned. `Host.dispatch` fences its own Neon answers by
`syncer.unsynced_acceptance('antigravity', answer, operation)`; the Reader worker captures the
same fence inside its snapshot (`syncer.reader_fence`) and returns immediately to the Reader
front, which holds fenced answers (up to `FENCED_MAX=128`) until non-blocking
`syncer.fence_covered` releases them and stamps post-fence `CorePage` writer age via
`reader.decorate_writer` on card/`changes` carriers (part 1 R8).

`Runtime.card_publisher` (one task, at most two computations, one per execution) and
`Runtime.backfill_tick` (from `Host.lifecycle_tick`, one marked execution a tick) run
`agy_reads.card_body` in a worker thread over a `mode=ro` connection, in one read
transaction. `Runtime.store_card` then writes on the loop only if
`agy_versions.version` is unchanged: one **deferred** batch of plain statements (never
`agy_put`, so it marks nothing) takes a new `agy_meta.version`, sets the execution's
version and `agy_cards` row to it, advances `derived_version` and clears the mark. The
card is derived: the mark's clearing and the card commit together, so a crash before the
group round's sync loses both and leaves the mark set. At open, `Store.mark_underived_agy`
re-marks (`card = 0, ordered = 0`) every execution written past `derived_version`, so
cards an older writer left unpublished are backfilled. The card's context report
decodes every retained native record of that one execution, in the publisher's
thread, not on the loop.

The kept order (part 1 §6 R3) is derived the same way. A native `agy_put` writes its
`agy_event_order` row in its own transaction, under the execution's `order_epoch` (a new
execution starts with epoch 1); a row out of the pin's order marks `ordered = 0`.
`Runtime.backfill_tick` orders one marked execution at a time: `agy_reads.order_plan`
reads every native row's order facts by SQL in a worker thread (one read transaction of
a `mode=ro` connection, with the snapshot's high-water rowid), and
`Store.agy_order_rebuild` writes the new epoch in deferred batches of at most 500 rows
(a batch stops early past 12 ms), then flips `order_epoch` in one small deferred
transaction that first appends the rows written since the high-water mark (refused, and
rebuilt from a new snapshot, if one sorts before the new epoch's end). Old, refused and
interrupted epochs are deleted in batches by `Store.agy_order_sweep`, whose first call
(the first backfill tick, never the host's start) finds them. The builds live in memory:
a crash leaves `building_epoch` set, and the sweep deletes that epoch and the backfill
builds again. Reads use `order_epoch` throughout.

`export_original` is a stored read, not a new archive or restore owner: it pages
one execution's `agy_records` and `agy_events` under a shared `cut`
(`records_version`, `events_through`), with no derived tables or files. A consumer
restarts from the first page if any page's cut differs. History archive/reinstate
and Neon forget live in their own owners (`oc_history`/`oc_archive` and `Host.forget`),
never inside `export_original`.

The owner-side observer (part 1 §5.6, [ap:4T4TPY]) writes through the same funnel, one frame per loop step:
`Store.agy_put_encoded` executes a frame's already-encoded puts in one transaction with `agy_put`'s
write-on-change (`_agy_write`, the one statement that writes `agy_records`; a test pins that list).
`agy_versions.records_version` is moved by three triggers on `agy_records` (insert, update, delete), so every
writer of an execution's records moves it and a card publication does not; the frame guard compares it.
`Store.agy_file_put` is the one seam for Delivery's retained originals and manifests (immutable; the observer's
apply creates exclusively and reads nothing, its sync handed to the Syncer's round under group sync), and
`Store.agy_raw_append` appends a transcript capture at its committed offset after cutting any uncommitted tail,
its sync the raw hook's under group sync (R5).

## Retention and permanent copies

```mermaid
flowchart TD
    CS["Claude transcript and host attribution"]
    OS["OpenCode session info and full messages"]
    NS["Neon committed host conversation pages<br/>stored prefix, not state reconciliation"]
    Capture["oc_history.archive / write_session<br/>15-minute capture; also sweep and seal paths"]
    History["History archive.sqlite3<br/>sessions, bodies, units, facts, meta<br/>WAL, synchronous FULL"]
    Remember["History host-rows.sqlite3<br/>host_rows and remembered<br/>droppable inventory token/version cache"]
    Images["Manager Library monthly JSONL gzip images<br/>reduced bodies and optional compact facts"]
    Viewer["HistoryArchive<br/>read-only lists, glance and events<br/>no live runtime authority"]
    Sweep["oc-history-sweep.timer, daily<br/>Keep clock and one-time dated Manager notice<br/>trim-status.json for the census"]
    Plan["History trim_plan / verified / prune<br/>max(seal-age deadline, activation + 7 days),<br/>Keep or program star; no birth stars,<br/>native ended evidence, fresh witness and backup"]
    Originals["Library full originals, read back before deletion<br/>Claude transcript, run files and host record;<br/>OpenCode session and all message parts;<br/>Neon run folder, native files and export_original rows"]
    Forget["Host.forget (Claude; Neon once N1 advertises forget_neon)<br/>proved-gone / closed-with-proof owner only<br/>tombstone and pending deletion"]
    Delete["OpenCode native DELETE<br/>History outer plan orders children first<br/>(oc_history._trim_descendants); native<br/>Session.remove removes parent before children"]
    Worker["Host background deleter<br/>Claude: file projection, tables, run &amp; transcript;<br/>Neon (N1.2): agy_records, agy_events &amp; run folder (no ~/.gemini delete)"]
    Done["Observed completed deletion<br/>stamp History pruned_at and export again"]
    Gate["Neon held under R3 until host advertises<br/>closed-with-proof card/1, export_original &amp; forget_neon"]

    CS --> Capture
    OS --> Capture
    NS --> Capture
    CS --> Remember -->|"trim-only inventory summaries"| Plan
    Capture --> History --> Images
    History --> Viewer
    History --> Plan
    Sweep --> Plan
    Plan -->|"Claude, OpenCode or eligible Neon"| Originals
    Originals --> Forget --> Worker --> Done
    Originals --> Delete --> Done
    Plan -->|"Neon before N1"| Gate
    Done --> History
```

History's `bodies` are intentionally reduced: prompts, answers, native item
identities and tool previews, not reasoning or tool outputs. Optional `facts`
hold a usage-ledger copy including full tool inputs and clocks, but missing
facts do not block capture or trim verification. A compact archive can exist
while its source is running; neither archive existence nor the History
view's read-only presentation proves native termination.

Neon telemetry reads every generation's hook payloads from that generation's
`hooks.bin`, using the retained `agy_events` native-hook byte pointers, never
the redundant working hook rows. Its probe and cache share the generation-file
signature. Missing, short or mismatched bytes are counted: readable steps carry
partial coverage; no readable invocation is explicitly unavailable, and a
forgotten execution says it was trimmed. The pure hook-to-step reducer is
unchanged. These reads introduce no History delete or restore path.

History's `host-rows.sqlite3` is a separate derived inventory cache, not
another display-row database or permanent archive. The App's
`conversation_rows` semantics and optional `lean_rows.lean_page` outline run
after source readers; reducing wire bodies does not avoid their upstream
raw reads or reclaim persistent storage.

The daily system timer runs without the App (S1: `4b5148fb`; build record
[ap:6VEZ55]). Its first Keep sweep writes
`meta.keep_rule_since`, so already-sealed programs get seven days from that
clock; an active Keep or a program ★ holds a sealed program. New programs are
not starred automatically, and old birth stars remain Dan's to clear.
Session ★s retain their unsealed and freestanding holds. An unreadable or
lineage-less mark store still holds everything. The actual first plan, including
eligibility dates, is sent once through `oc_steer.run_manager`
(`meta.keep_rule_card_at`), not through the standing-item intake.
The maintenance lock serializes sweeps, while capture has separate admission
and each trim action releases its per-session publication locks before the next
conversation. `last_trim_at`, counts by rule and atomic `trim-status.json`
make a stopped or failed daily rule visible to the census. The shared unit
installer carries capture, sweep and census; the App's scheduler is removed.

Claude forget retains the session tombstone (stamped via
`Store.record_forget_tombstone` with the final local `working_store` revision
and `reason: 'conversation_forgotten'` loss fact with all domain flags `false`,
and advancing the global `forgotten_through` frontier) and deletes exactly the
16 per-session tables in `FORGET_TABLES` (now including `working_store`).
`Host.reinstate` clears any tombstone `working_store` field when restoring a
record. Forget also deletes the session's `sid=''` `observations` rows by owner
(`'cc-' + sid`, through the partial index `observations_by_owner`; P4 N2);
`quota_checks` stay. `Host.maintain_working_store`'s N2 slices
(`Host.maintain_once_slices`) remove, once, the stored duplicate
`observation_inventoried` events below the 12-07 01:13Z restart's floor (the
newest row of each observation kept; a by-seq read of a removed one answers
`event_not_retained`), a forgotten session's observations in one pass, and a
finished `observer_recoveries` row 30 days after its last write. The
separate empty-sid selector deletes only the six derived row tables.
Interrupted deletion retains its pending marker. The Projector confirms
file-set deletion after its commit before the core removes source-side data.
Full originals do not contain the deleted host database rows; restoring files
and the host record is not restoration of the former event replay, stream
clocks or display-row identities.

There is still no arbitrary event-age pruning and no Neon logical record/event
expiry. For Claude conversations, bounded working-store maintenance now runs
continuously on `main`: `Host.maintain_working_store` (20 ms / 250-entry
cooperative slice on each 1 s `Host.lifecycle_tick`) retires closed-stream
content-block deltas and coalesces `system/thinking_tokens` runs via
`Store.retire_stream_batch` once stop + matching finals commit in the selected
projection, deletes superseded file-mode legacy row copies (`legacy_deleting`
mark first, `row_sets` last) after `_Projector.legacy_debt` seeds every
readable non-tombstoned legacy set (including complete idle sets) and
`_Projector.working_store_candidates` / `legacy_collectible` confirm replacement
over `_Link`, and collects obsolete `row_parts` (`SqliteRows.collect_parts`
inline on core and in `_Projector.run_pass` in file mode, both with persisted
within-origin `after` cursors). `Store.event_head()` reads committed
`sqlite_sequence` so cursor ceilings never retreat and retired cursors are
never reused; detailed projection and reader-coverage contracts live in
[opc-rows.md](opc-rows.md).

Physical space reclamation is distinct from logical deletion. Fresh
`host.sqlite3` and `rows.sqlite3` enable `PRAGMA auto_vacuum = INCREMENTAL`,
and ongoing bounded `Store.reclaim_pages(64)` (core, deferred under group sync)
and `_Projector.reclaim_pages(64)` (Projector idle path) run
`PRAGMA incremental_vacuum(64)`. A `PASSIVE` checkpoint still only transfers
WAL pages and never deletes rows or runs `VACUUM`; after `incremental_vacuum`,
`Syncer._checkpoints` and `_finish_log` publish OS file truncation once held
readers release snapshots (so `working_store_status` and `reclaim_pages` report
logical freed pages, `checkpoint_pending`, and main/WAL bytes separately).
Pre-incremental databases convert and shrink on disk only via an explicitly
approved guarded `claude_restart --compact-store` boundary
(`RestartLifecycle.compact_store`, invalid with `--warm`, once-only forward
path, bypassed on recovery).

## What must survive a reap

- **Process collection with future resume:** native session identity and
  transcript, launch prompt/settings and attribution, committed Send and
  permission decisions, outstanding control/recovery obligations and
  generation/ownership evidence. Closing a process does not archive these.
- **Existing raw-backed conversation readers and reconstruction:** retained
  stream skeleton (message/block starts and stops, final frames, coalesced
  thinking notices) and active fragments, event coordinates and intact raw
  generation files, operating/receipt/permission/incident records, local
  `source_revision` and explicit `source_complete`, and row identity/epoch
  metadata. Closed-stream deltas may leave `events` once committed closure is
  proved, while raw bytes survive until whole `forget`; see
  [opc-rows.md](opc-rows.md).
- **Permanent conversation after deliberate trim:** verified reduced History,
  native item keys, ownership and source clocks, a current Library image,
  plus a verified full original when native restoration is supported.
  Native files and host record alone do not reproduce old host arrival clocks.
- **Neon:** committed conversation rows, native/source continuity, execution
  and receipt identities, delivery evidence and native transcript/capture
  files remain live until History's per-backend Neon trim adapter (S2) writes
  and reads back the verified three-part original (run folder, native
  `conversations/<id>.db` with `-wal`/`-shm` and `brain/<id>/`, and
  `agy_records`/`agy_events` from P1's `export_original` under one `cut`) and
  the host advertises `export_original` and `forget_neon` (N1). History's
  `restore` writes files without replacement and sends paged `reinstate` rows
  followed by its commit.

## Runtime lifecycle matrix (Claude vs Neon vs OpenCode)

What is now true on `main` after the working-store cleanup:

| Capability | Claude (`cc-`) | Neon (`agy-`) | OpenCode (`ses_`) |
|---|---|---|---|
| Primary working store | `host.sqlite3` (`sessions`, `events`, operating tables, `working_store`) + `rows.sqlite3` + raw run folders | Same physical `host.sqlite3` (`agy_records`, `agy_events`, `agy_versions`, `agy_meta`, derived `agy_cards`, `agy_backfill` and `agy_event_order`) + `antigravity/` folders | Separate OpenCode service `opencode.db` |
| Shared durability & physical compaction | `Store.batch` / `Syncer`, fresh `auto_vacuum=INCREMENTAL`, `Store.reclaim_pages(64)`, guarded `--compact-store` `VACUUM` | **Shares the same physical `host.sqlite3` file**, `Store.batch` / `Syncer`, fresh `auto_vacuum=INCREMENTAL`, `reclaim_pages(64)` and offline `--compact-store` `VACUUM` (note: `RestartLifecycle.native_absence()` checks Claude owners and `host.lock` only, not live Neon ACP processes) | Separate store; untouched by host reclamation or `--compact-store` |
| Logical working-store retirement & v2 slimming | Yes: closed-stream delta retirement, thinking-token coalescing, `row_parts` & legacy-set deletion, canonical v2 permissions/incidents (`Store.retire_stream_batch`, `Host.maintain_working_store`) | **No:** zero logical retirement, slimming or `working_store` tracking of `agy_records`, `agy_events`, `agy_versions`, `agy_meta` or `antigravity/` artifacts | **No** (separate store; no host event-row cleanup) |
| Idle process reaping | Yes: `collection.collect_session` (180 s cadence, 10,800 s settled threshold) | **No:** explicit close only, no idle reaper | Service-owned execution; no idle reaper in host |
| Permanent compact History | Yes (`reduce_claude`) | Yes (`reduce_antigravity`) | Yes (`reduce_opencode`) |
| Full original / restore / whole-conversation delete | Yes: verified full originals, `Host.forget` (`FORGET_TABLES` + raw/transcript delete), `Host.reinstate` | **History side built (S2), gated on N1:** per-backend Neon trim adapter (`_NeonTrimAdapter`), 3-part verified original from P1 `export_original` + run folder + native files, `Host.forget` routing and paged `reinstate` restore (`antigravity:agy-…`). Neon rows stay held under R3 until the host advertises closed-with-proof `card/1`, `export_original` and `forget_neon` (N1) | Yes: verified full originals, restore, and native `DELETE` — History's outer plan orders removals children first (`oc_history._trim_descendants`), whereas native `Session.remove` removes the parent aggregate before recursively removing its native children (see [opc-opencode-sessions.md](opc-opencode-sessions.md)) |

Claude and Neon share `host.sqlite3`'s physical durability and page-reclamation/compaction infrastructure; History's trim, verified full original, `forget` routing and paged `reinstate` restore now run through one per-backend adapter for Claude, OpenCode and Neon, while Neon's host-side forget (`forget_neon`, N1.2: a closed-with-proof card, then the tombstone and its card at a new version in one transaction; the deleter removes the other `agy_records` and `agy_events` rows and the run folder; nothing under `~/.gemini` is touched, since the native conversation's deletion is N1.4 and not cleared; a resume, load or fork of the tombstone is refused `forgotten` before any launch) is built and live. So is its `reinstate` branch (N1.3, `Host.reinstate_neon`): the original's rows in pages of at most 200 rows and 1 MiB, each one transaction under the tombstone, the first marking `forgotten.reinstating` (readers still meet the tombstone), events renumbered at the end of the global sequence in their `seq` order; then a commit that puts the execution row back and sets `agy_backfill` to `card = 0, ordered = 0, forgotten = 0`, so the publisher and the backfill rebuild what is derived. A restore that stops before its commit (a page that does not continue it, or a host start) is removed by the forget's deleter, rows only, and starts again. Its closure point (N1.1, `Host.closure_slice` inside `maintain_working_store`) is also built and live: once a generation's current stored card reads closed-with-proof (`agy_reads.closure_bound`), bounded 64-row deferred slices retire that generation's `hook`, `hook_sha`, delivered `batch` and answered `control` rows and stamp `retired`, leaving `hooks.bin` and kept kinds intact. OpenCode remains in its separate native store.

## Source owners

- `scripts/claude_headless/store.py`: `Store`, `batch`, `commit`, `put`,
  `append_bytes`, `event`, `event_head`, `replay`, `raw`, `raw_frames`,
  `permission`, `incident`, `incidents`, `request_raw`, `retire_stream_batch`,
  `working_store_status`, `reclaim_pages`, `agy_put`, `agy_put_encoded`,
  `agy_file_put`, `agy_raw_append`, `agy_records_version_schema`, `agy_records`,
  `agy_event`, `mark_underived_agy`, `agy_order_rebuild`, `agy_order_sweep`,
  `record_forget_tombstone`, `forget_batch`.
- `scripts/claude_headless/agy_reads.py`: every Neon read statement, `card_body`,
  `stored_state`, `answer`, the kept order's `order_plan` and range reads; `antigravity.py`: `Runtime.card_publisher`,
  `store_card`, `backfill_tick`; the observer's `Runtime.observer_tick`, `apply_frame`,
  `agy_shadow.py` and `agy_observer_worker.py`.
- `scripts/claude_headless/syncer.py`: `attach`, `_Records`, `Syncer`,
  `_sync_hook`, `_inline`, `_log_round`, `durable`, `reader_fence`,
  `fence_covered`, `_checkpoints`, `_fall_back`.
- `scripts/claude_headless/rows.py` and `projector.py`: `SqliteRows`,
  `SqliteRows.collect_parts`, `RowProjector`, `project_through`,
  `stream_header`, `retirement_plan`, `replay_complete`, `attach`, `answer`,
  `_Projector._make`, `run_pass`, `legacy_debt`, `seed`, `rebuild_sets`,
  `working_store_candidates`, `legacy_collectible`, `_Projector.reclaim_pages`.
- `scripts/claude_headless/host.py`: `NativeSession.frame`, `permission`,
  `Host.maintain_working_store`, `Host.forget`, `run_forgets`,
  `remove_forget_files`, `Host.reinstate`, `Host.reinstate_neon`; `supervision.py`:
  `Supervisor.incident`, `resolve_incident`; `restart.py`:
  `RestartLifecycle.compact_store`; `catalog/cards.py`: record hooks;
  `agenda.py`: journal hooks and due work.
- `scripts/oc_history.py`: `write_session`, `archive`, `verified`,
  `write_originals`, `trim_plan`, `prune`, `restore`, `export_archive`;
  `transcription-pane/history_archive.py`: `HistoryArchive`;
   the daily scheduler is `scripts/systemd/oc-history-sweep.{service,timer}`.

The maintained operating details are in
[the host manual](../claude-headless-host.md) and
[History's contract](../session-history.md). Database and raw-file backup
cadences are separate; see [backup groups](../backup.md).
