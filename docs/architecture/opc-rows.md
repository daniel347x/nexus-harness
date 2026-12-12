# Native events and durable conversation rows

Beacon topic: `opc-rows`. Related topics: `opc-host-store` for the full
[host persistence, Syncer durability and cross-runtime retention matrix](opc-host-store.md),
`opc-pane` for presentation, `opc-history` for permanent conversation copies,
`opc-claude-restart` for native ownership and recovery, and `opc-engine` for
the input feed.

A stored display row is an index of raw witnesses, not a self-contained message
body. Unfinished text, thinking, and tool input keep all exact witnesses. Once
a streamed message stops, every observed block has its matching final frame,
and the selected projection commits that closure, content-block deltas leave
the event index while a reconstruction skeleton, coalesced thinking-count
notices, and all operating events remain. Raw generation files stay intact
until existing verified History capture, full-original readback, and
proved-gone `forget`.

## Storage and working-store lifecycle

```mermaid
flowchart TD
    Native["Native Claude process"]
    Raw["Unchanged raw generation files / launch evidence"]
    Ingress["NativeSession.frame / project<br/>all live frames, source tags, native state and clocks"]
    Store["Core Store.batch<br/>retained lifecycle/finals/operating events,<br/>local revisions and explicit coverage"]
    Canon["Canonical v2 decisions / incidents<br/>exact response + original association,<br/>typed request_ref; one flat-routed incident detail<br/>(v1 readable until whole forget)"]
    Interpreter["One project_through / RowProjector<br/>committed closure and source completeness"]
    Inline["Inline row writer"]
    File["Projector / rows.sqlite3<br/>seeds complete idle legacy sets too"]
    Link["Existing Projector link (61,440 B budget)<br/>bounded committed candidates and seed proofs"]
    Maintain["Core bounded maintenance<br/>direct transient historical classification/deletion,<br/>legacy/source progress"]
    Legacy["Frozen legacy copy<br/>temporary seed/fallback, then collected"]
    Readers["App / telemetry / Engine<br/>domain coverage, local revision, typed unavailable"]
    History["Existing History verify / originals / forget"]
    Backup["Existing F host and C raw backups<br/>restore discards derived rows and rebuilds"]
    Reclaim["Existing writer + Syncer checkpoint owner<br/>reuse and incremental reclamation"]
    Compact["Existing guarded maintenance boundary<br/>optional initial conversion, not warm"]

    Native --> Raw --> Ingress --> Store
    Ingress --> Canon
    Store --> Interpreter
    Raw --> Interpreter
    Interpreter --> Inline
    Interpreter --> File
    Legacy --> File
    File --> Link --> Maintain
    Inline --> Maintain
    Maintain --> Store
    Maintain -->|"remove obsolete copy"| Legacy
    Store --> Readers
    Canon --> Readers
    File --> Readers
    Inline --> Readers
    Raw --> Readers
    Raw --> History --> Maintain
    Store --> Backup
    Raw --> Backup
    Backup --> Interpreter
    Maintain --> Reclaim
    File --> Reclaim
    Compact --> Reclaim
```

On pipe transport the host appends and syncs raw bytes before indexing them.
On channel transport the native process writes the files and the host reads
their committed suffix. Inline sync and group sync retain the same native-read
transaction boundary; group sync adds the existing durability barrier before
an acknowledged effect. A projection-only failure is isolated by a savepoint,
marks that set unreadable, and does not discard its raw event.

### Canonical records and indexed ingress

- **`NativeSession.frame` (`events` for native frames):** journals small frame
  metadata (`type`, `subtype`, `uuid`, `session_id`, `parent_tool_use_id`),
  `detail.source_index` (via shared `stream_header`), and raw byte coordinates
  (`stream`, `offset`, `length`); raw JSON frames stay in `stdout.bin`.
- **`Supervisor.incident` (canonical v2 incidents):** atomically inserts one
  v2 `incidents.body` (flat current SQL routing fields at the root, immutable
  `_event` original metadata, and one immutable `detail` replacing
  `request_raw` with typed `request_ref` on permission requests) plus a tiny
  reference event `{"storage_version": 2, "incident_id": ...}` inside one
  `Store.batch` before the synchronous row hook runs. Default `Store.replay`
  and `Store.incidents` hydrate original metadata with zero raw-file opens;
  only explicit `Store.incident(..., include_request_raw=True)` hydrates
  verified `request_raw` (raising coded `raw_unavailable` if missing).
  `resolve_incident` updates only flat disposition/escalation. Pre-existing v1
  incidents remain readable without migration until whole `forget`.
- **`permissions.body` (`NativeSession.permission` and `hook_callback`):** new
  writes persist compact canonical v2 (`response_raw`, original Workflowy
  `association` once, and typed outer-frame `request_ref` + SHA-256 across
  standalone and `response`/`response.response` pending arrays). Duplicate
  checks and `adoption.invocation_facts` use `decode_permission(..., view='decision')`
  without raw reads; public `permission_receipt` uses `view='receipt'` and
  reconstructs lexical `request_raw`/`input_raw`/`updated_input_raw` from
  verified raw bytes or raises coded `raw_unavailable`. Pre-existing v1
  permissions remain readable without migration until whole `forget`.

### Cursors, local revisions, coverage and collection

- `events.seq` is global; `Store.event_head()` reads committed `sqlite_sequence`
  so the allocation ceiling never retreats after deletion and cursors are never
  reused. Per-session maintenance state lives in `working_store(sid, body)`
  with local monotonic `revision` and conservative `retired_through`; global
  `meta.working_store_revision` and frontier serve unscoped replay/status only.
- `Store.replay` returns schema-1 `retention` coverage (`rows`, `activity`,
  `inputs`, `incidents`, `raw_events: false` on loss). `replay_complete(page, domain)`
  admits only no-gap pages or recognized schema-1 domain coverage. Whole
  `forget` records `reason: "conversation_forgotten"` with all domain flags
  `false`.
- `Store.raw` raises coded `event_not_retained` for valid allocated cursors
  whose event was retired, coded `ValueError` `raw_unavailable` for missing raw
  files (mapped to `RowsSource` numeric 502), and keeps `OSError(ENODATA)` for
  short reads (`410 short-read` diagnostic setting `source_complete=False`
  without masking by `status='complete'`).
- `RowProjector` records `stream_stop_cursor` and `closed_through` when stop
  and all matching finals commit cleanly with no active fragments or conflicts.
  `Store.retire_stream_batch` deletes closed-stream content-block deltas (using
  `source_index` directly on tagged ingress and transient raw reads with zero
  `UPDATE` on doomed deltas for untagged history), coalesces same-scope
  `system/thinking_tokens` runs between retained events, and marks only
  retained `content_block_stop` events whose `input_json_delta`s left with
  `detail.working_store = {"schema": 1, "deltas_collected": true}`.
- `SqliteRows.collect_parts` reuses `SqliteRows.decode`'s exact active-list
  predicates to remove obsolete entries and rewrite mixed `row_parts` rows in
  order without changing row positions, epoch, or changed cursors.

### Projection modes, legacy retirement, backup restore and compaction

- In file mode, `_Projector.legacy_debt` seeds every readable non-tombstoned
  legacy set (including complete idle sets) into `rows.sqlite3`, using a
  one-time `rows_meta` version reset and `working_store_compaction_generation`
  tracking. `_Projector.working_store_candidates` + `legacy_collectible` send
  61,440-byte-bounded compact ASCII JSON pages over `_Link` (with `recvmsg`
  `MSG_TRUNC` detection on both `_Link` and `reader._Child`). Core
  `Host.maintain_working_store` deletes superseded legacy tables (`row_sets`
  last, marking `legacy_deleting` so half-deleted sets are never served) before
  retiring source deltas.
- Backup restore keeps existing group F (`host.sqlite3`) and group C (raw run
  folders/transcripts): delete unbacked `rows.sqlite3` and its `-wal`/`-shm`
  before starting the restored Host so retained skeletons and covering group C
  raw files rebuild rows cleanly; missing or short raw reports explicit
  incomplete or unavailable status.
- Fresh core and Projector databases enable `PRAGMA auto_vacuum = INCREMENTAL`.
  Existing populated databases convert via guarded `claude_restart --compact-store`
  (`RestartLifecycle.compact_store` on `owner.store.db` outside a transaction,
  bumping `working_store_compaction_generation` before `VACUUM`, once-only on
  the forward path and bypassed on recovery; invalid with `--warm`). Ongoing
  page reuse runs bounded `Store.reclaim_pages(64)` (ordinary tracked commit
  under Syncer checkpoint ownership in group mode) and `_Projector.reclaim_pages(64)`.
  See [opc-host-store.md](opc-host-store.md) for the full `host.sqlite3` table
  inventory, Syncer durability rounds and what physical compaction versus
  Claude-only logical retirement covers across Claude, Neon and OpenCode.

## Existing whole-conversation removal

```mermaid
sequenceDiagram
    participant H as History prune executor
    participant L as Library
    participant C as Host
    participant P as File Projector
    participant S as Host store and raw files
    H->>H: Existing eligibility and fresh archive/witness verification
    H->>L: Write full original and read back member hashes
    H->>C: forget exact ended execution
    C->>S: Commit archived tombstone with final revision/loss fact and forget_pending
    C-->>H: Admission, not completion
    C->>P: Delete this conversation's rows and confirm after commit
    Note over C,P: Only in file mode
    C->>S: Bounded per-session table deletion batches (incl. working_store)
    C->>S: Remove run folder, native transcript and subagent folder
    C->>S: Clear forget_pending after files are gone
    H->>C: Observe completed tombstone on a later run
    H->>L: Publish History trim mark and monthly image
```

History's existing planner owns trim eligibility. The host admits only a
proved-gone owner; its forget worker removes per-session operating tables,
legacy row tables, and `working_store` row while leaving the archived tombstone
(carrying the final revision/loss fact).

## Source entry points

`scripts/claude_headless/host.py`: `NativeSession.frame`, `NativeSession.project`,
`NativeSession.permission`, `NativeSession.hook_callback`, `Host.append_rows`,
`Host.maintain_working_store`, `Host.forget`, `Host.run_forgets`.
`scripts/claude_headless/supervision.py`: `Supervisor.incident`,
`Supervisor.resolve_incident`.
`store.py`: `Store.event`, `Store.event_head`, `Store.replay`, `Store.raw`,
`Store.raw_frames`, `Store.incidents`, `Store.incident`, `Store.permission`,
`Store.request_raw`, `Store.retire_stream_batch`, `Store.working_store_status`,
`Store.reclaim_pages`, `Store.migrate_rows`, `Store.forget_batch`.
`rows.py`: `stream_header`, `retirement_plan`, `replay_complete`, `SqliteRows`,
`SqliteRows.collect_parts`, `RowProjector`, `project_through`.
`projector.py`: `attach`, `answer`, `ready`, `_Projector.open`, `run_pass`,
`seed`, `legacy_debt`, `rebuild_sets`, `legacy_collectible`,
`_Projector.working_store_candidates`, `_Projector.reclaim_pages`.
`restart.py`: `RestartLifecycle.compact_store`.
`transcription-pane/claude_live.py`: `PaneReplaySource`, `ClaudeFacade._row_set`,
`ClaudeFacade._rows_activity_tail`, `ClaudeFacade._observe_activity`, `events`,
`_prose`, `_thinking`, `witness`, `snapshot`.
`scripts/oc_history.py`: `reduce_claude`, `verified`, `write_originals`, `prune`.
Operational input readers no longer consume these conversation artifacts. Claude
phase telemetry reports `phases unavailable`; JSONL-based `usage_db_phases` remains independent.
