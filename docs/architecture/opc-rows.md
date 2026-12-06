# Native events and durable conversation rows

Beacon topic: `opc-rows`. Related topics: `opc-pane` for presentation,
`opc-history` for permanent conversation copies, `opc-claude-restart` for
native ownership and recovery, and `opc-engine` for the input feed.

This is the current architecture, not a proposed retention policy. A stored
display row is an index of raw witnesses, not a self-contained message body.
The host event table contains metadata and raw byte locations; it does not
contain a second complete JSON body for every native frame.

## Storage and readers

```mermaid
flowchart TD
    Native["Native Claude process"]
    Transcript["Native transcript and subagent files<br/>~/.claude/projects"]
    Raw["Per-session generation folders<br/>stdout.bin, stderr.bin, stdin.bin<br/>prompt.md and launch settings"]
    Frame["NativeSession.frame<br/>parse, journal metadata, then project native state"]
    Event["Store.event<br/>events: seq, sid, generation, time,<br/>kind, detail, stream, offset, length"]
    State["Host operating state<br/>sessions, receipts, permissions, controls,<br/>incidents, results, recoveries, task_inputs"]
    Ends["stream_ends<br/>committed byte checkpoints"]
    Inline["Inline mode<br/>Host.append_rows and backfill_rows"]
    File["File mode<br/>separate Projector.run_pass"]
    Project["Shared project_through and RowProjector"]
    Legacy["Six legacy row tables in host.sqlite3<br/>rows, row_parts, row_keys,<br/>row_diagnostics, row_incidents, row_sets"]
    Derived["Same six row tables in rows.sqlite3<br/>plus rows_meta"]
    Answer["projector.answer<br/>core or read-only Reader process"]
    Replay["Store.replay and raw/raw_frames<br/>core or read-only Reader process"]
    App["ClaudeFacade.events<br/>stored rows when complete;<br/>otherwise retained forward replay"]
    Hydrate["One App renderer<br/>prose, thinking, selected tool input/output<br/>validated against raw-frame hashes"]
    UI["Desktop and phone conversation<br/>Rounds, Refine, stars and note contexts"]
    Timing["oc_telemetry.claude_phase_steps<br/>event arrival clocks and exact stdout slices"]
    Meta["HostClaude.inputs<br/>replay stdin_intent and read exact receipts"]
    Usage["oc_claude_usage.read_host<br/>prior launch times, initialize intent<br/>and retained generation authentication files"]
    History["oc_history.reduce_claude<br/>compact prompts, answers, tool previews,<br/>native ids, attribution and compact facts"]
    Permanent["History archive.sqlite3<br/>monthly Library images"]

    Native --> Transcript
    Native --> Raw
    Raw --> Frame --> Event
    Frame --> State
    Event --> Ends
    Event --> Inline --> Project
    Event --> File --> Project
    Project --> Legacy
    Project --> Derived
    Legacy --> Answer
    Derived --> Answer
    Event --> Replay
    Raw --> Replay
    Answer --> App
    Replay --> App
    App --> Hydrate
    Replay --> Hydrate
    Hydrate --> UI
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

### Row ownership and cursors

- `events.seq` is global. A durable event cursor is `store identity:seq`.
  `Store.parse_cursor` checks identity and the current global event head.
  Replay seeks strictly after the cursor; today it always returns `gap: false`.
- Display `seq` is dense within a scope and stable across generations.
  `ordinal` orders rows across scopes. `origin` is the creating event cursor;
  a streamed assistant row can retain its message-start origin after final
  blocks arrive. `changed`, `body_changed` and `built_through` are event seqs,
  not display positions or counts of events.
- `row_parts` holds append-only cursor/hash witnesses for streamed text,
  thinking and tool input. `SqliteRows.decode` hydrates only still-active
  lists and checks their counts. Final blocks supersede the corresponding
  active lists; their old `row_parts` records are not deleted.
- `RowProjector.project` uses message and block lifecycle, generation, scope
  and tool identities to join partial and final blocks. Native transcripts
  alone are not a byte-identical replacement for this stream.
- The App reads raw bytes even on the stored-row path. `_prose`, `_thinking`
  and `snapshot` use final-frame witnesses or the remaining partial-frame
  witnesses, with `_validated_raw` checking hashes. A complete row set is not
  proof that its source events or raw files are dispensable.

## Projection modes and reconstruction

Inline mode writes rows in the event batch and uses bounded background
backfill for queued sets. File mode writes no new legacy rows in the core:
the separate Projector reads the host store and commits derived rows in
bounded passes. The same interpreter is used by both modes and App replay.

In file mode `projector.answer` uses a rows-file set if present, otherwise the
legacy set. Its `as_of` is `built_through`; a complete set that trails by more
than 250 events or 2 seconds answers queued. Missing, queued or unreadable
sets make the App try the original replay path, not a transcript substitute
for an arbitrary raw cursor.

`rows.sqlite3` can be rebuilt only while the corresponding source events,
raw files and required receipt witnesses remain. `_Projector.seed` copies a
legacy set when available; `rebuild_sets` starts conversations without one
from their events. A foreign, damaged or ahead-of-store file is set aside as
`rows.sqlite3.bad-<time>` and replaced. Those set-aside files are not read as
fallbacks or automatically collected.

Other event readers matter independently of row projection:

- Native-state projection consumes stream boundaries for usage, tool
  tracking, settlement and context revisions. `thinking_tokens` is recognized
  as a system notice, not a displayed thinking-body delta.
- Adoption reconstructs pending permissions and Workflowy invocation facts,
  resolves unwritten inputs and reads committed channel checkpoints.
  Permission decisions can be looked up across generations by request id.
- Task observation uses indexed assistant and task/run frames plus raw
  inputs. Receipt settlement checks named result or delivery event cursors.
- Telemetry reconstructs stream, thinking, tool-input and dispatch clocks.
  Compact History does not preserve those original host arrival clocks.
- The Engine's input feed uses event ordering and `stdin_intent` message
  UUIDs, not streaming prose. Prior-generation usage attribution uses launch
  events and retained authentication evidence, not tick content.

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
`Host.append_rows`, `Host.forget`, `Host.run_forgets`, `Host.tool_snapshot`.
`store.py`: `Store.event`, `Store.replay`, `Store.raw`, `Store.raw_frames`,
`Store.permission`, `Store.forget_batch`.
`rows.py`: `SqliteRows`, `RowProjector`, `project_through`.
`projector.py`: `answer`, `_Projector.open`, `run_pass`, `seed`, `rebuild_sets`.
`transcription-pane/claude_live.py`: `PaneReplaySource`, `ClaudeFacade._row_set`,
`events`, `_prose`, `_thinking`, `snapshot`.
`scripts/oc_telemetry.py`: `claude_phase_steps`, `ClaudePhaseParser.feed`.
`scripts/oc_history.py`: `reduce_claude`, `verified`, `write_originals`, `prune`.
`scripts/engine/meta/feeds.py`: `HostClaude.inputs`.
