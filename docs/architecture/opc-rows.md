# Native events and durable conversation rows

Beacon topic: `opc-rows`. Related topics: `opc-pane` for presentation,
`opc-history` for permanent conversation copies, `opc-claude-restart` for
native ownership and recovery, and `opc-engine` for the input feed.

This is the current architecture, not a proposed retention policy. A stored
display row is an index of raw witnesses, not a self-contained message body.
For `native_frame` rows, the host `events` table stores small metadata and raw
byte locations rather than a second complete JSON body. That metadata-only
statement does not apply uniformly to every event kind or host table:
`Supervisor.incident` dual-writes full incident bodies (including `request_raw`
on permission requests) into both `events.detail` and `incidents.body`, and
`permissions.body` stores repeated raw request, input and response copies plus
`hook_callback` records.

## Storage and readers

```mermaid
flowchart TD
    Native["Native Claude process"]
    Transcript["Native transcript and subagent files<br/>~/.claude/projects"]
    Raw["Per-session generation folders<br/>stdout.bin, stderr.bin, stdin.bin<br/>prompt.md and launch settings"]
    Frame["NativeSession.frame<br/>parse, journal native metadata,<br/>then project native state"]
    Incident["Supervisor.incident<br/>dual-write full incident body<br/>(incl. permission request_raw)"]
    Event["Store.event<br/>events: seq, sid, generation, time, kind,<br/>detail (native metadata or incident body),<br/>stream, offset, length"]
    State["Host operating state<br/>sessions, receipts, permissions (raw copies<br/>& hook callbacks), controls, incidents,<br/>results, recoveries, task_inputs"]
    Ends["stream_ends<br/>committed byte checkpoints"]
    Inline["Inline mode<br/>Host.append_rows and backfill_rows"]
    File["File mode<br/>separate Projector.run_pass"]
    Project["Shared project_through and RowProjector"]
    Legacy["Six legacy row tables in host.sqlite3<br/>rows, row_parts, row_keys, row_diagnostics,<br/>row_incidents, row_sets<br/>(frozen in file mode; uncollected)"]
    Derived["Same six row tables in rows.sqlite3<br/>plus rows_meta"]
    Answer["projector.answer and projector.ready<br/>core or read-only Reader process"]
    Replay["Store.replay and raw/raw_frames<br/>core or read-only Reader process"]
    App["ClaudeFacade.events<br/>stored rows when complete;<br/>otherwise retained forward replay"]
    Tail["ClaudeFacade._rows_activity_tail<br/>replay via Store.replay from newest origin - 1<br/>into _observe_activity (system/thinking_tokens<br/>estimated_tokens, stream lifecycle, permissions)"]
    Hydrate["One App renderer & inspection<br/>prose, thinking, tool snapshot and witness<br/>validated against raw-frame hashes"]
    UI["Desktop and phone conversation<br/>Rounds, Refine, live activity, stars and note contexts"]
    Timing["oc_telemetry.claude_phase_steps<br/>event arrival clocks and exact stdout slices"]
    Meta["HostClaude.inputs<br/>replay stdin_intent and read exact receipts"]
    Usage["oc_claude_usage.read_host<br/>prior launch times, initialize intent<br/>and retained generation authentication files"]
    History["oc_history.reduce_claude<br/>compact prompts, answers, tool previews,<br/>native ids, attribution and compact facts"]
    Permanent["History archive.sqlite3<br/>monthly Library images"]

    Native --> Transcript
    Native --> Raw
    Raw --> Frame --> Event
    Frame --> State
    Frame --> Incident
    Incident --> Event
    Incident --> State
    Event --> Ends
    Event --> Inline --> Project
    Event --> File --> Project
    Project --> Legacy
    Project --> Derived
    Legacy -->|"seed copy (_Projector.seed)"| Derived
    Legacy -->|"inline or fallback"| Answer
    Derived -->|"file mode when present"| Answer
    Event --> Replay
    Raw --> Replay
    Answer --> App
    Replay --> App
    App -->|"stored path: newest origin seq - 1"| Tail
    Replay --> Tail
    App --> Hydrate
    Replay --> Hydrate
    Hydrate --> UI
    Tail --> UI
    Event --> Timing
    Raw --> Timing
    Event --> Meta
    State --> Meta
    Event --> Usage
    Raw --> Usage
    Transcript --> History --> Permanent
    State -->|"host attribution and send stamps"| History
```

On pipe transport the host appends and syncs raw bytes before indexing them.
On channel transport the native process writes the files and the host reads
their committed suffix. Inline sync and group sync retain the same native-read
transaction boundary; group sync adds the existing durability barrier before
an acknowledged effect. A projection-only failure is isolated by a savepoint,
marks that set unreadable, and does not discard its raw event.

### Native frame metadata versus duplicated payloads

- **`NativeSession.frame` (`events` for native frames):** journals only small
  frame metadata (`type`, `subtype`, `uuid`, `session_id`, `parent_tool_use_id`)
  and raw byte coordinates (`stream`, `offset`, `length`); the raw JSON frame
  remains in the generation folder (`stdout.bin`).
- **`Supervisor.incident` (dual-written incident bodies):** every incident is
  written twice — once into `events.detail` (`kind='incident'`, read in cursor
  order by `Store.incidents`) and once into keyed `incidents.body` (with the
  event cursor added, used for stable-key deduplication, exact lookup,
  escalations and `resolve_incident`). On permission requests
  (`NativeSession.permission`), the incident detail embeds `request_raw` (the
  full raw request JSON subtree, including tool input) in both copies. Row
  projection (`RowProjector.project`) strips `detail` and keeps only a
  restricted incident summary.
- **`permissions.body` (`NativeSession.permission` and `hook_callback`):** for
  `can_use_tool` decisions, `permissions.body` stores repeated raw copies
  alongside `stdout.bin`/`stdin.bin`: `request_raw` (compared on duplicate
  request ids to flag `changed_request`), `input_raw` (duplicating the input
  subtree of `request_raw`), `response_raw` (exact allow/deny JSON re-enqueued
  verbatim on duplicate request ids, embedding `updatedInput` on allow), and
  `updated_input_raw` (for Workflowy invocations, duplicating the transformed
  input inside `response_raw`; the nested `workflowy_invocation` record also
  keeps original input and signature). `NativeSession.hook_callback` records
  live in the same `permissions` table (`kind='hook_callback'`) with
  `request_raw` (including `tool_input`) and `response_raw`. `Store.permission`
  checks `(sid, generation, rid)` first and falls back across earlier
  generations for the same `rid`; rows stay until whole-conversation `forget`.

### Row ownership and cursors

- `events.seq` is global. A durable event cursor is `store identity:seq`.
  `Store.parse_cursor` checks identity and the current global event head
  (`seq <= MAX(events.seq)`). Replay seeks strictly after the cursor; today it
  always returns `gap: false`, so interior missing sequence numbers are
  indistinguishable from ordinary global sequence gaps.
- Display `seq` is dense within a scope and stable across generations.
  `ordinal` orders rows across scopes. `origin` is the creating event cursor;
  a streamed assistant row retains its `message_start` `stream_event` origin
  (and `origin_hash`/`start_hash`) even after all blocks are finalized.
  `changed`, `body_changed` and `built_through` are event seqs, not display
  positions or counts of events.
- `origin` is not strictly an opaque row identifier. Besides serving as a row
  key (`row_keys`, `row_parts` lookup, subagent `after_origin` and record/call
  handles), two live interfaces interpret or dereference it directly:
  1. `ClaudeFacade._rows_activity_tail` parses `newest['origin']`'s integer
     sequence and replays `events` from `origin_seq - 1` so exclusive replay
     includes the creating event. If `origin_seq - 1` exceeds remaining
     `MAX(events.seq)`, `Store.parse_cursor` refuses the replay and the
     auxiliary tail clears its observations; missing events inside a retained
     range are skipped silently with `gap: false`.
  2. `ClaudeFacade.witness` directly calls
     `_validated_raw(row['origin'], row['origin_hash'], {})` to reopen the
     immutable creating raw frame even after every block of a finalized tool
     call's row has final representations.
- `row_parts` holds append-only cursor/hash witnesses for streamed text,
  thinking and tool input. `SqliteRows.decode` queries `row_parts` only when
  at least one active expected part count is nonzero, hydrating only
  still-active lists and checking their counts. Final blocks supersede the
  corresponding active lists; their old `row_parts` records are not deleted.
- `RowProjector.project` relies on active `stream_event` lifecycle
  (`message_start`, `content_block_start`), generation, scope, message id,
  block type and tool identity to join Claude Code's single-block final
  `assistant` frames into one assistant row. Provider `message.id` alone never
  authorizes that join. Rebuilding from events without `stream_event`
  (`rebuild_sets` or App fallback replay) splits multi-block assistant turns
  into separate rows, changing row boundaries, dense per-scope `seq`,
  cross-scope `ordinal`, `origin`, `row_keys` mappings and positional anchors
  (including subagent anchor placement and positional handles; permanent native
  star keys still use provider message/tool ids, so they do not make the
  rebuild transparent). Final frames alone — like native transcripts alone —
  are not an interchangeable reconstruction source today.
- The App reads raw bytes even on the stored-row path. `_prose`, `_thinking`
  and `snapshot` use final-frame witnesses or the remaining partial-frame
  witnesses, and `witness` validates the raw `row['origin']` frame even after
  finalization, all with `_validated_raw` checking hashes. A complete row set
  is not proof that its source events or raw files are dispensable.

## Projection modes and reconstruction

Inline mode writes rows in the event batch and uses bounded background
backfill for queued sets. File mode writes no new legacy rows in the core:
the separate Projector reads the host store and commits derived rows in
bounded passes. The same interpreter is used by both modes and App replay.

In file mode the six legacy row tables in `host.sqlite3` become frozen
source-side projection state; they are not collected automatically after a
conversation is seeded into `rows.sqlite3`. Today those retained legacy
tables serve three roles:

- **Fallback reads:** `projector.answer` and `projector.ready` (for held
  `rows_changed`) read the rows-file set when present and fall back to the
  legacy set otherwise. File-mode `as_of` is `built_through`; a complete set
  that trails by more than 250 events or 2 seconds answers queued. Missing,
  queued or unreadable sets make the App try the original replay path, not a
  transcript substitute for an arbitrary raw cursor.
- **Seed and rebuild support:** `_Projector.seed` copies a conversation's six
  legacy tables whole into `rows.sqlite3` (preserving epoch, positions and
  `built_through`, committing `row_sets` last) without deleting the legacy
  copy. If `rows.sqlite3` is recreated after a set-aside, conversations with
  legacy sets can seed from them again; `rebuild_sets` reconstructs
  file-mode-born conversations without a legacy set from their retained events.
- **Return to inline mode:** switching back to inline causes
  `Store.migrate_rows` to requeue legacy sets that fell behind during file
  mode rather than rebuilding every legacy conversation from scratch. Otherwise
  legacy sets are removed only by whole-conversation `Host.forget` (after
  file-set deletion confirms) or the separate empty-sid junk selector.

`rows.sqlite3` can be rebuilt only while the corresponding source events
(including `stream_event` frames to preserve multi-block joins and row
identities), raw files and required receipt witnesses remain. A foreign,
damaged or ahead-of-store file is set aside as `rows.sqlite3.bad-<time>` and
replaced. Those set-aside files are not read as fallbacks or automatically
collected.

Other event readers matter independently of row projection:

- **App live activity (`_rows_activity_tail` and `_observe_activity`):** on
  fallback replay, `ClaudeFacade._refresh` feeds `_observe_activity` directly
  through its retained `MemoryRows` observer. Even on the complete stored-rows
  path, `ClaudeFacade.events` calls `ClaudeFacade._rows_activity_tail`, which
  clears current-generation activity observations and replays `events` from
  `newest['origin'] - 1` into a throwaway `MemoryRows` within the drain budget
  (no throwaway rows are served and no tail cursor is retained; failure or
  incomplete drain clears observations). `_observe_activity` consumes
  `system/thinking_tokens` (`estimated_tokens` -> `thinkingTokens` and
  `state='thinking'`), `stream_event` lifecycle (`message_start` resets,
  block starts/deltas for thinking, writing and tool input), native
  status/retry/result frames, and permission transitions (`control_request`,
  `control_response`, and `stdin_written` permission replies).
- **Native-state projection (`NativeSession.project`):** consumes stream
  boundaries for usage (`completed_call`), early tool tracking
  (`track_tool_use`), settlement resets, context revisions and annual-turn
  activity proof. `system/thinking_tokens` is not a displayed thinking-body
  delta and is ignored by `NativeSession.project` and `CallTimings`, but it
  is actively consumed by `_observe_activity` above.
- **Adoption and permission recovery:** reconstructs pending permissions and
  Workflowy invocation facts, resolves unwritten inputs and reads committed
  channel checkpoints. `Store.permission` looks up prior decisions across
  generations by request id.
- **Task observation and receipt settlement:** task observation uses indexed
  assistant and task/run frames plus raw inputs. Receipt settlement checks
  named result or delivery event cursors.
- **Telemetry:** `oc_telemetry.claude_phase_steps` reconstructs stream,
  thinking, tool-input and dispatch clocks from event arrival times and exact
  stdout slices. Compact History does not preserve those original host arrival
  clocks.
- **Engine input feed and usage attribution:** `HostClaude.inputs` uses event
  ordering and `stdin_intent` message UUIDs, not streaming prose.
  Prior-generation usage attribution uses launch events and retained
  authentication evidence, not tick content.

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
    C->>S: Commit archived tombstone and forget_pending
    C-->>H: Admission, not completion
    C->>P: Delete this conversation's rows and confirm after commit
    Note over C,P: Only in file mode
    C->>S: Bounded per-session table deletion batches
    C->>S: Remove run folder, native transcript and subagent folder
    C->>S: Clear forget_pending after files are gone
    H->>C: Observe completed tombstone on a later run
    H->>L: Publish History trim mark and monthly image
```

History's existing planner owns trim eligibility. The host admits only a
proved-gone owner; it does not decide archive policy. Its one forget worker
deletes per-session events, receipts, permissions, controls, incidents,
recoveries, results, task-input pointers, stream ends and the six legacy row
tables. The archived session tombstone remains. An interruption leaves
`forget_pending` for restart. Empty-sid junk removal is a separate existing
selector over exactly the six row tables, with no session or file deletion.

The reduced History copy omits thinking and tool outputs. Before a trim the
full original retains the native transcripts, run files and host record, but
not the deleted host database rows. Restoring reinstates the record and
files; it does not rebuild pre-trim display rows. Earlier turns remain
readable from the transcript or History. A missing launch prompt prevents
host resume/fork and directs new work to a fresh session.

There is no automatic event-age pruning, obsolete-part collection or
database compactor in this path. SQLite reuses freed pages; forget does not
shrink the database file. The database backup and raw-file backup are
separate copies, not a replacement for the host's operating state.

## Source entry points

`scripts/claude_headless/host.py`: `NativeSession.frame`, `NativeSession.project`,
`NativeSession.permission`, `NativeSession.hook_callback`, `Host.append_rows`,
`Host.forget`, `Host.run_forgets`, `Host.tool_snapshot`.
`scripts/claude_headless/supervision.py`: `Supervisor.incident`,
`Supervisor.resolve_incident`.
`store.py`: `Store.event`, `Store.replay`, `Store.raw`, `Store.raw_frames`,
`Store.incidents`, `Store.permission`, `Store.migrate_rows`,
`Store.forget_batch`.
`rows.py`: `SqliteRows`, `RowProjector`, `project_through`.
`projector.py`: `attach`, `answer`, `ready`, `_Projector.open`, `run_pass`,
`seed`, `rebuild_sets`.
`transcription-pane/claude_live.py`: `PaneReplaySource`, `ClaudeFacade._row_set`,
`ClaudeFacade._rows_activity_tail`, `ClaudeFacade._observe_activity`, `events`,
`_prose`, `_thinking`, `witness`, `snapshot`.
`scripts/oc_telemetry.py`: `claude_phase_steps`, `ClaudePhaseParser.feed`.
`scripts/oc_history.py`: `reduce_claude`, `verified`, `write_originals`, `prune`.
`scripts/engine/meta/feeds.py`: `HostClaude.inputs`.
