# Host persistence, durability and retained history

Beacon topic: `opc-host-store`. Related topics: `opc-rows` for the detailed
[raw-backed row projection](opc-rows.md), `opc-history` for permanent
conversation copies and trimming, and `opc-seat-lifecycle` for runtime state.

This describes the existing implementation. Closing a process, retaining a
conversation, deleting its working journal and shrinking a database file are
different operations. The host's `events` table is a working journal inside
`host.sqlite3`, not a separate events database on the current source baseline.
Neon shares this SQLite connection and durability machinery, but not Claude's
session tables, event cursors, row projector or forget operation. OpenCode's
native database belongs to its own service.

## Stores and write owners

```mermaid
flowchart TB
    Claude["Claude Code process<br/>native transcript in ~/.claude/projects"]
    CIn["NativeSession and Supervisor<br/>read, Send, permission, control,<br/>result, incident and recovery steps"]
    Raw["Host generation files<br/>stdin.bin, stdout.bin, stderr.bin<br/>prompt and launch settings"]
    Store["Store.batch / Store.commit<br/>one host SQLite connection"]
    subgraph HostDB["host.sqlite3"]
        Sessions["sessions<br/>Claude registry and archived tombstones"]
        Journal["events<br/>global seq, time, kind, detail,<br/>raw stream byte coordinates"]
        Effects["receipts, permissions, controls,<br/>incidents, recoveries, results<br/>exact delivery and operating evidence"]
        Service["quota_checks, observations,<br/>observer_recoveries<br/>service operations, often sid = empty"]
        Derived["stream_ends, task_inputs<br/>byte ends and task frame pointers"]
        Catalog["cards, catalog_meta<br/>indexed Claude inventory and versions"]
        Agenda["agenda<br/>only journal work still owed"]
        Legacy["Six legacy row tables<br/>frozen in file mode"]
        Meta["meta, sqlite_sequence<br/>identity, modes, epochs and watermarks"]
        NeonDB["agy_records, agy_events,<br/>agy_versions, agy_meta<br/>independent Neon records and change feed"]
    end
    Neon["Neon Runtime / Native / Delivery / Transcript<br/>ACP, hooks and native source observation"]
    NFiles["antigravity execution folders<br/>ACP captures, delivery chunks,<br/>native source and transcript evidence"]
    Projection["Inline Host.append_rows / backfill_rows<br/>or separate file Projector"]
    Rows["rows.sqlite3<br/>rows, row_parts, row_keys,<br/>row_diagnostics, row_incidents, row_sets<br/>plus rows_meta"]
    Reads["Core or read-only Reader processes<br/>Catalog questions, replay, raw,<br/>receipts and projector.answer"]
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
    Store --> Meta
    Sessions -->|"record_hook, same transaction"| Catalog
    Effects -->|"journal_hook, same transaction"| Agenda
    Service -->|"journal_hook, same transaction"| Agenda
    Neon --> NFiles
    Neon -->|"agy_put / agy_event, same commit funnel"| Store
    Store --> NeonDB
    Journal --> Projection
    Effects --> Projection
    Raw --> Projection
    Projection -->|"inline only"| Legacy
    Projection -->|"file mode only"| Rows
    Legacy -->|"seed copy, not a move"| Rows
    Catalog --> Reads
    Journal --> Reads
    Effects --> Reads
    Legacy --> Reads
    Rows --> Reads
    Raw --> Reads
    Reads --> App
    NeonDB -->|"Neon stored pages or state route"| App
    NFiles -->|"Neon observation and hydration"| App
    OC -->|"native API reader"| App
```

`Store.__init__` creates the base tables and indexes. Catalog and Agenda attach
their derived tables separately. The six row tables are `rows`, `row_parts`,
`row_keys`, `row_diagnostics`, `row_incidents` and `row_sets`; their file-mode
schema is copied from the host's own `sqlite_master`, not maintained twice.
`rows_meta` identifies the store, epoch and reconstruction progress.
An older live store can also retain `watch_coverage` and `watch_notices`
tables even though the current source does not create or reference them.
Their presence is not proof of a current writer or an automatic cleanup
path; published source and the resident host's source can differ.

`events.detail` for a native frame is small metadata, not its entire body.
That is not true of every event: incident bodies are also stored in
`incidents.body`, and permission records currently duplicate raw request,
input and response material. See `opc-rows` for the exact payload seams.

## Commit is not always durable acceptance

```mermaid
flowchart TD
    Write["Host operation or native read"]
    Bytes["Raw files written or native channel bytes read"]
    Batch["Store.batch<br/>events, effects, session and derived hooks<br/>one outer transaction"]
    Commit["SQLite commit<br/>publish committed hooks and counters<br/>advance commit_seq"]
    Mode{"Sync mode at this start"}
    Full["Inline mode<br/>raw fsync before indexing<br/>SQLite WAL synchronous FULL"]
    Group["Group mode<br/>SQLite WAL synchronous NORMAL<br/>wal_autocheckpoint = 0"]
    Defer{"Deferred batch or deferred scope?"}
    Inline["Syncer._sync_hook → _inline<br/>sync owed raw and new files, then WAL<br/>on the calling core thread"]
    Round["Syncer thread, _cycle / _log_round<br/>capture target, sync raw obligations,<br/>then WAL and publish boundary"]
    Barrier["Syncer.durable<br/>wait for commit target and required channel bytes<br/>before external effect or acceptance"]
    Fence["Reader acceptance fence<br/>end read transaction, then wait for<br/>this run's published sync boundary"]
    Reply["CLI write, process spawn or acknowledged reply"]
    Checkpoint["Checkpoint thread: PASSIVE<br/>core _finish_log tail<br/>copies WAL pages, does not delete records"]

    Write --> Bytes --> Batch --> Commit --> Mode
    Mode -->|"inline"| Full --> Reply
    Mode -->|"group"| Group --> Defer
    Defer -->|"no"| Inline --> Reply
    Defer -->|"yes"| Round --> Barrier --> Reply
    Commit -->|"acceptance read in another process"| Fence --> Reply
    Round --> Checkpoint
```

Group mode batches pending durability work at least every 25 ms and wakes
channel readers using inotify with a 50 ms fallback sweep. Ordinary data
reads coalesce for 100 ms; control frames and results wake promptly.
`_Records` coalesces only Claude session-record volatile keys, normally
flushing within about 250 ms. It does not suppress Neon record writes.
Projection passes into the separate rows file use WAL with `synchronous=NORMAL`:
those rows are derived, not the acceptance journal.

The important Neon path is still synchronous:
`Runtime.state` → `Delivery.reconcile` → `Delivery.put` → `Store.agy_put`
→ non-deferred `Store.batch` → `Syncer._sync_hook` → `_inline`.
Reconciliation writes result records even when their observed disposition
did not change; each write advances the backend version. A top-level read
can therefore perform many durable commits on the shared core loop.
`context_report` asks `agy_records('native', host_uuid)` and JSON-decodes
every matching retained native record for that execution before choosing
the current generation's latest completed invocation. This is not an
unqualified scan of every table or every Neon execution.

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
    Plan["History trim_plan / verified / prune<br/>native ended evidence, structural holds,<br/>fresh witness and current backup"]
    Originals["Library full originals, read back before deletion<br/>Claude transcript, run files and host record<br/>or OpenCode session and all message parts"]
    Forget["Claude Host.forget<br/>proved-gone owner only<br/>archived tombstone and forget_pending"]
    Delete["OpenCode native DELETE<br/>children first"]
    Worker["Claude run_forgets<br/>file projection first, then indexed table slices,<br/>run folder and native transcript files"]
    Done["Observed completed deletion<br/>stamp History pruned_at and export again"]
    Exempt["Neon live copy retained<br/>no full original or native restore implementation"]

    CS --> Capture
    OS --> Capture
    NS --> Capture
    CS --> Remember -->|"trim-only inventory summaries"| Plan
    Capture --> History --> Images
    History --> Viewer
    History --> Plan
    Plan -->|"Claude or OpenCode"| Originals
    Originals --> Forget --> Worker --> Done
    Originals --> Delete --> Done
    Plan -->|"Neon"| Exempt
    Done --> History
```

History's `bodies` are intentionally reduced: prompts, answers, native item
identities and tool previews, not reasoning or tool outputs. Optional `facts`
hold a usage-ledger copy including full tool inputs and clocks, but missing
facts do not block capture or trim verification. A compact archive can exist
while its source is running; neither archive existence nor the History
view's read-only presentation proves native termination.

History's `host-rows.sqlite3` is a separate derived inventory cache, not
another display-row database or permanent archive. The App's
`conversation_rows` semantics and optional `lean_rows.lean_page` outline run
after source readers; reducing wire bodies does not avoid their upstream
raw reads or reclaim persistent storage.

Claude forget retains the session tombstone and deletes exactly the
per-session tables in `FORGET_TABLES`. It does not delete global
`quota_checks`, `observations` or `observer_recoveries`; those service journals
have no age cleanup here. The separate empty-sid selector deletes only the
six derived row tables. Interrupted deletion retains its pending marker.
The Projector confirms file-set deletion after its commit before the core
removes source-side data. Full originals do not contain the deleted host
database rows; restoring files and the host record is not restoration of
the former event replay, stream clocks or display-row identities.

There is no ordinary event-age pruning, obsolete-part collection, Neon
record expiry or database VACUUM on this baseline. Superseded `row_parts`
and file-mode legacy rows remain until whole-conversation deletion.
SQLite can reuse freed pages without shrinking the file. A checkpoint
only transfers WAL pages; it is not logical retention or compaction.

## What must survive a reap

- **Process collection with future resume:** native session identity and
  transcript, launch prompt/settings and attribution, committed Send and
  permission decisions, outstanding control/recovery obligations and
  generation/ownership evidence. Closing a process does not archive these.
- **Existing raw-backed conversation readers and reconstruction:** event
  coordinates and retained raw bytes, stream skeleton and active fragments,
  receipt witnesses and row identity/epoch metadata. A complete row set
  alone does not replace its source; the detailed dependencies are in
  `opc-rows`.
- **Permanent conversation after deliberate trim:** verified reduced History,
  native item keys, ownership and source clocks, a current Library image,
  plus a verified full original when native restoration is supported.
  Native files and host record alone do not reproduce old host arrival clocks.
- **Neon:** committed conversation rows, native/source continuity, execution
  and receipt identities, delivery evidence and native transcript/capture
  files currently remain live. History supports its compact conversation,
  not an implemented universal original/restore/delete cycle.

## In-flight working-store cleanup, not this baseline

The separate events-cleanup implementation adds Claude stream retirement,
collection of superseded parts and obsolete legacy copies, explicit replay
retention/completeness metadata, canonical permission/incident references
and a `working_store` ledger. Its guarded compaction step is separate from
ongoing maintenance. Raw source files still matter and are not deleted by
stream-row retirement. The physical database and common Host durability
and reclamation infrastructure are shared by Claude and Neon; that does
not make their logical retention paths identical. This does not implement
compaction of `agy_records`
or OpenCode's native messages, Neon full originals, or idle Neon process
reaping. The same create → retain → compact → delete lifecycle therefore
does not yet exist for all three runtimes.

## Source owners

- `scripts/claude_headless/store.py`: `Store`, `batch`, `commit`, `put`,
  `append_bytes`, `event`, `agy_put`, `agy_records`, `agy_event`,
  `forget_batch`.
- `scripts/claude_headless/syncer.py`: `attach`, `_Records`, `Syncer`,
  `_sync_hook`, `_inline`, `_log_round`, `durable`, `reader_fence`,
  `wait_fence`, `_checkpoints`, `_fall_back`.
- `scripts/claude_headless/rows.py` and `projector.py`: `SqliteRows`,
  `RowProjector`, `project_through`, `attach`, `answer`, `_Projector._make`,
  `run_pass`, `seed`, `rebuild_sets`.
- `scripts/claude_headless/host.py`: `NativeSession.frame`, `Host.forget`,
  `run_forgets`, `remove_forget_files`; `catalog/cards.py`: record hooks;
  `agenda.py`: journal hooks and due work.
- `scripts/oc_history.py`: `write_session`, `archive`, `verified`,
  `write_originals`, `trim_plan`, `prune`, `restore`, `export_archive`;
  `transcription-pane/history_archive.py`: `HistoryArchive`;
  `history_sweep.py`: `HistorySweep`.

The maintained operating details are in
[the host manual](../claude-headless-host.md) and
[History's contract](../session-history.md). Database and raw-file backup
cadences are separate; see [backup groups](../backup.md).
