# Trimming a conversation out of the live stores: one rule, one executor, three runtimes

**Beacon tags:** `opc-history` (the rule, the executor, the three runtime adapters, the full
original and the restore, all in `scripts/oc_history.py`) and `opc-stores` (each store's
retention owner). Neighbours: `opc-host-store` and `opc-neon-host` (the host's side of a
forget), `opc-delete-guard` (what an agent's own shell delete meets). The trim has no tag
of its own: `sift` `opc-history` for `trim`, or start from `prune` and `trim_plan`.

**Scope:** how a finished conversation leaves the live stores of Claude Code, OpenCode and
Neon (Antigravity) today: who decides, in what order, under which locks, what each runtime's
delete really removes, and what no code path reaches. It draws the architecture as it is,
its faults included. The capture and archive side is in
[opc-host-store.md](opc-host-store.md), *Retention and permanent copies*; the host's Neon
execution is in [opc-neon-host.md](opc-neon-host.md).

## The trim path

```mermaid
flowchart TD
    Timer["oc-history-sweep.timer, daily<br/>oc.sh history sweep"]
    Hand["By hand: oc.sh history prune [--dry-run]<br/>oc.sh sessions --prune"]
    Sweep["oc_history.sweep<br/>archive, export, then the trim<br/>only when settings.trim_enabled and no tripwire halt"]
    Prune["oc_history.prune: the one executor<br/>history_lock serializes executors, never captures"]
    Plan["oc_history.trim_plan: the one rule R1-R7<br/>sealed program: 7 days after its seal and after the Keep rule's start,<br/>held by Keep, the program star, #oc-persist or anything live<br/>unsealed program: ended and idle 7 days before the program's newest activity<br/>no program: ended and idle 7 days, unless starred, waited on or a standing seat"]
    Adapters["_trim_adapters: _ClaudeTrimAdapter, _OpenCodeTrimAdapter, _NeonTrimAdapter<br/>members, live, ended, activity, socket, labels, bytes,<br/>can_trim, can_forget, original_members, observe, restore"]
    Locks["history_session_locks over the whole removal closure<br/>then a fresh trim_plan for this one key"]
    Orig["write_originals: adapter.original_members<br/>_publish_original: temp file, fsync, replace, read back<br/>ManagerLibrary/history/full-originals/YYYY-MM/"]
    Gate["verified again for every removed key<br/>the fresh whole live witness against the stored one"]
    Branch{"backend?<br/>a branch inside prune,<br/>not an adapter method"}
    OCDel["_moved_since_verified, then<br/>oc_sessions._delete: OpenCode's native DELETE"]
    Forget["host.call forget, execution_ids = one id<br/>with History's typed decider"]
    Observe["adapter.observe<br/>Claude: state archived and no forget_pending<br/>Neon: card forgotten without pending<br/>OpenCode: the DELETE returned"]
    Stamp["_mark_pruned: sessions.pruned_at<br/>export_archive, then conductor_bookkeeping.pack_finished"]
    Pending["pending: the next run observes<br/>the tombstone again"]

    Timer --> Sweep --> Prune
    Hand --> Prune
    Prune --> Plan
    Plan --- Adapters
    Plan -->|"each eligible key, children first"| Locks --> Orig --> Gate --> Branch
    Branch -->|"opencode"| OCDel --> Stamp
    Branch -->|"claude or antigravity"| Forget --> Observe
    Observe -->|"complete"| Stamp
    Observe -->|"not yet"| Pending
```

- **One rule, one executor, one file.** `trim_plan` and `prune` serve the daily sweep, the
  by-hand `prune` and `sessions --prune`. Both, with the originals, the restore and all three
  adapters, live inside `scripts/oc_history.py` (about 5,400 lines; the trim is roughly its
  lines 2,500 to 5,075) beside capture, archive, export and the commands. There is no
  separate trim module.
- **The adapters carry per-row decisions, not the inventory and not the delete.**
  `trim_plan` asks an adapter whether a row is live or ended, for its labels, activity,
  socket and bytes, and whether its runtime can be trimmed at all; `write_originals` asks it
  for the original's members; `prune` asks it whether the host can forget and to observe a
  completed forget; `restore` asks it to put one back. Enumeration is not behind it:
  `trim_plan` reads the Claude, OpenCode and Neon inventories itself, in three separate
  stretches, and the adapters' `members` and the base `witness` have no caller. The delete
  is not behind it either: `prune` branches on the backend and calls OpenCode's DELETE or
  the host's `forget` directly.
- **Automatic trimming is a setting** (`trim_enabled` in History's settings, off by default,
  on in production). With it off the sweep still archives and exports.
- **What the locks cover.** `history_lock` admits one maintenance run; the per-session
  publication locks keep a capture from publishing a key while it is trimmed. Neither stops
  a native writer: between the last `verified` and the delete a backend may still resume.
  OpenCode's window is narrowed by re-reading `time.updated` just before the DELETE. For the
  host's runtimes the forget itself re-checks that the owner is gone.

## What each runtime's trim reads, writes and removes

| | Claude Code (`cc-`) | OpenCode (`ses_`) | Neon (`agy-`) |
|---|---|---|---|
| Members of a program | `Sources.host_list(programs=…)` | the session list by `metadata.program` | `Sources.antigravity_select('program', …)`, stored cards |
| Ended | `owner_proved_gone(record)` | status `idle` | the stored `card/1` reads closed with proof (`_neon_closed_with_proof`) |
| Extra gate | host advertises `forget` | none | host advertises `export_original` and lists `forget_neon`; else held under R3 |
| The full original | the transcript, its folder, the run folder, `host-record.json` | `session.json`, `messages.json` | the run folder, the native `conversations/‹id›.db` (with `-wal`, `-shm`) and `brain/‹id›/`, and `agy-records.json` + `agy-events.json` read through the host's `export_original` pages under one `cut` |
| The delete | `Host.forget`: tombstone, then the background deleter (rows, run folder, transcript) | `DELETE /api/session/‹id›` | `Host.forget` → `forget_neon`: tombstone, then `run_neon_forget` (rows, the run folder) |
| Left behind on purpose | the tombstone | nothing | the tombstone and its `agy_versions` row |
| Left behind with no owner | — | — | the native conversation's files and its entries in Antigravity's shared files (below) |
| Restore | files back without replacement, then `reinstate` | re-import, parents first | files back without replacement (under `~/.gemini` too), then paged `reinstate` and its commit |

## A Neon conversation lives in five places

```mermaid
flowchart LR
    subgraph Writers
        Host["the host: Runtime, Store.agy_put, agy_event"]
        Agy["the agy binary<br/>acp generations, usage reads,<br/>agy -p by hand"]
        Seat["oc_seat.record_first_input"]
    end
    subgraph Places["One conversation on disk"]
        Rows[("1 · host.sqlite3<br/>agy_records, agy_events<br/>+ derived cards, versions, order, backfill")]
        Run[("2 · claude-headless/antigravity/‹host_uuid›/<br/>generation-N: hooks.bin, transcript-N.bin,<br/>stdio captures, native-acp.log, results/<br/>workspace/")]
        Native[("3 · ~/.gemini/antigravity-cli/<br/>conversations/‹conversationId›.db<br/>brain/‹conversationId›/")]
        Shared[("4 · ~/.gemini/antigravity-cli/ shared files<br/>conversation_summaries.db: a row and its full-text chunks<br/>cache/conversation_metadata.json, jetbox_summaries_proto.pb,<br/>annotations/‹id›.pbtxt, cache/last_conversations.json")]
        First[("5 · first-inputs/agy-‹eid›.json")]
    end
    subgraph Removes["What removes it today"]
        Closure["Host.closure_slice: a closed generation's hook,<br/>hook_sha, delivered batch and responded control rows"]
        Deleter["Host.run_neon_forget after forget_neon:<br/>Store.forget_batch slices, then agy_forget_finish"]
        Rm["Host.remove_neon_files: the run folder, nothing else"]
        Nothing["nothing of ours<br/>agy's own conversations clean is never called"]
        Age["a 7-day sweep by file age,<br/>at every later first-input write"]
    end
    Host --> Rows
    Host --> Run
    Agy --> Run
    Agy --> Native
    Agy --> Shared
    Seat --> First
    Rows --> Closure
    Rows --> Deleter
    Run --> Rm
    Native --> Nothing
    Shared --> Nothing
    First --> Age
```

- **Places 1 and 2 have an end.** The closure point runs inside
  `Host.maintain_working_store`; the forget is admitted by `Host.forget_neon` only for an
  execution whose stored card reads closed with proof, under the launch lock and the
  session's command lock, and leaves the execution record as its tombstone
  (`forgotten {at, decider, pending}`). The tombstone keeps the recorded native conversation
  id; a resume, load or fork of it is refused `forgotten` before any launch.
- **Places 3 and 4 have none.** Our code only reads them: History's original copies the
  conversation's own files (`_neon_native_files`, `_read_unchanged`), the trim plan sizes
  them, the census reads `conversation_summaries.db`'s 100-byte header and counts the `.db`
  names in `conversations/`. The one writer of ours is the restore, which puts archived
  files back without replacing any. No code opens the summaries index, the metadata cache,
  the jetbox file or the annotations. After a Neon forget the native files stay on disk,
  named only by a tombstone.
- **Antigravity owns its index, and what we know of it is observation.** On the two `agy`
  starts examined on 2026-12-07 its log showed a startup reconciliation of the summaries
  store that checked every saved conversation. Its own `agy conversations clean ‹id›`, run
  on two conversations, removed the `.db`, the summary row and the annotation and left
  `brain/‹id›/`, the jetbox entry and the freed pages; after a later `agy` start each
  summary row was present again. Which retained file it was rebuilt from was not isolated.
  Neither subject had full-text chunks or a metadata entry, and three cases were not run:
  `brain/` gone as well, populated chunks and metadata, and a restore followed by a resume.
  Nothing in this repository calls `clean`, or `agy conversations list`.
- **A conversation no host record names** (an `agy -p` run by hand, or the files of a
  forgotten execution) is seen by nothing but the census's name count.
- **No backup holds places 3 and 4.** Backup group C takes `claude-headless` (the run
  folders); nothing under `~/.gemini` is in any group.

## The Neon forget, end to end

```mermaid
sequenceDiagram
    participant H as History (prune)
    participant S as Host core
    participant D as Host background deleter
    participant F as Files
    H->>S: health (forget_neon, export_original, hold)
    H->>S: export_original pages, records then events, one cut
    H->>F: read the run folder, conversations/‹id›.db, brain/‹id›/
    H->>H: live witness unchanged, original published and read back, verified again
    H->>S: forget [agy-…] with decider history
    S->>S: forget_neon: card closed with proof, under launch and command locks
    S->>S: one transaction: tombstone pending, card at a new version,<br/>kept order deleted, agy_backfill.forgotten
    S-->>H: accepted
    D->>S: Store.forget_batch slices: other agy_records, agy_events
    D->>F: remove_neon_files: rmtree of the run folder, off the loop
    D->>S: agy_forget_finish: pending cleared, card republished
    H->>S: card by id
    S-->>H: forgotten without pending
    H->>H: _mark_pruned, export
    Note over F: conversations/‹id›.db, brain/‹id›/ and the shared entries remain
```

The host's forget takes an id and a decider, no witness: nothing of the original (its `cut`,
its files' sizes and times) is compared at the delete. What stands between History's last
check and the tombstone is the closed-with-proof card and the two locks. Those locks
exclude the host's own launch, resume, load, send and close of that execution. They do not
exclude a writer outside the host: an `agy` run by hand on the same conversation, or any
`agy` start's work on the shared files.

## Who walks every Neon record

| Reader | What it reads | Bound |
|---|---|---|
| The host's `list` | stored cards | refused unfiltered; a page is at most 200 rows and 1 MiB |
| `Sources.antigravity_list()` with no role (`oc_history.archive` on every capture, sweep and seal; `trim_plan` on every full plan) | every `changes` page from version 0, held in memory | **none in total; no cursor is kept** |
| `oc_neon_close.census` | every `changes` page from 0, 10 cards a page | 5,000 pages |
| The engine's feed (`engine/meta/feeds.read_antigravity`) | `changes` from its own cursor | 5 pages of 200 a pass |
| The host's start (`Host.__init__`) | `Store.agy_records('execution')`, each one reconstructed | **none: every execution not yet forgotten** |
| `Sources.antigravity_select`, the doorbells, the freeze, the Managers list | `select` pages by program, role, parent or socket | the selection's size |
| The census (`oc_census._saved_conversations`) | one directory listing of `conversations/`, names only | one listing; its tree walk stops at 200,000 entries |
| Antigravity itself | every saved conversation, in the startup reconciliation its log showed on the starts examined | Antigravity's own |

## Faults today

- **Neon's native store never shrinks.** The conversation files and the shared index have no
  deleter. The first automatic Neon forgets will leave their native files behind.
- **The shared index grows with every conversation and its length**, is reconciled by
  `agy` at its starts, and is rewritten by nothing of ours.
- **The forget has no witness at the effect.** A conversation that changed between its
  original and its forget is protected only by its card and the locks.
- **The delete is outside the adapter.** A fourth runtime, or a second Neon mechanism, means
  another branch in `prune`.
- **History's Neon inventory is a full drain** every 15 minutes, with no cursor and no
  ceiling.
- **The hourly quota read is outside the host's spawn lock.** `oc_usage_neon` runs
  `agy usage --json` itself; `Runtime.quota_read` runs the same command under
  `Runtime.spawn_lock`. So "no `agy` process is running" is not something the host alone
  can hold.
- **A hand delete has no right way.** An agent's `rm -r` under `~/.gemini` or the host's
  state is refused by the delete guard and sent to a reviewer
  ([opc-delete-guard.md](opc-delete-guard.md)); a plain `rm` of one file there is not seen
  by the guard at all.
