# The Desk: its start from the engine, its ruling, fate and finish paths

**Beacon tags:** `opc-desk-delivery` (the engine's side: the inbox batch, its offer to the Desk, the keeper's pass),
`opc-memory` (the Desk's commands in `scripts/oc_desk.py`), with `opc-engine` for the keeper and its store, and
`opc-export` for the writer lock every Desk write waits on ([diagram](opc-export.md)). The memory's stores:
[opc-memory](opc-memory.md).
**Drawn from:** `main` at `5d6ad841`. This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** how a batch of inbox items reaches a Desk seat (the engine's Desk start), what the Desk's commands write
and read (`desk rule`, `desk close` and the other fates, `desk finish`), where their writes wait, and the engine's
retention, which runs in the same keeper pass. How the Desk rules: `docs/memory.md`, *The Desk acts as the Manager*.

## The engine's Desk start: synchronous, inside the keeper's one pass

The keeper (`engine.keeper.Keeper`) runs one serial pass every 5 s for every program: intents, Meta, holds, the
Switchboard, recovery, the standing seats' duties, and hourly housekeeping. The inbox role's batch duty is one of
those seats steps, and it starts the Desk.

```mermaid
sequenceDiagram
    autonumber
    participant K as Keeper.run_pass, every 5 s
    participant S as Seats.step, the inbox batch duty
    participant B as batch.advance, _send, offer_to_desk
    participant Q as engine store, the inbox queue, BEGIN IMMEDIATE
    participant D as _desk, oc.sh desk run as a child
    participant R as oc_desk.cmd_run
    K->>K: intents, Meta, holds, Switchboard
    K->>S: seats step
    S->>B: advance the inbox batch
    B->>Q: queue.edit, claim the batch, desk state offering
    B->>D: _offer, subprocess.run, timeout DESK_TIMEOUT 120 s
    D->>R: desk run --batch-file F --json
    R->>R: load_modes, desk-modes.yaml from the working copy on the Windows disk
    R->>R: conversation_feed, Dan's recent Manager turns from History and live transcripts
    R->>R: allocate Desk-NNN under the counters flock
    R->>R: write the run folder, then start_seat, a fresh Claude seat
    R-->>D: desk-run/1, exit 0, or 3 for a seat that failed to start
    D-->>B: exit code, stdout, or none after 120 s
    Note over K,R: the whole pass waits here. Every other program's returns, watches and seat duties wait with it
    B->>Q: queue.edit, items the Desk took become desk, the rest go to the primary
    K->>K: hourly housekeeping, then the end heartbeat
```

- **The claim:** the batch's `desk` record is `offering` (with its time) before the child starts; another pass that
  sees it waits. An `offering` older than `DESK_CLAIM` (180 s) is read as an offer whose process died: `unknown`, the
  whole batch goes to the primary. No outcome is retried.
- **The order is kept:** a batch whose only urgent items are the Desk's first (the allocator's notices, a question)
  is offered before the primary sees it; a batch with another urgent item sends its at-once copy first, and the offer
  follows on the sent batch (`_copy_first`, `_owe_note`, `_desk_note`).
- **What the start can touch: nexus-data's lock.** `cmd_run` itself takes no lock and writes no Git, but
  `oc_desk.main` runs first, and for any command but the read-only ones (`run` included) whose caller category is
  desk, manager or terminal it syncs every finished, unsynced run's receipts through `MemoryWriter` (`writer.lock`,
  2 s polls up to 900 s) before `cmd_run` starts. A keeper-started child is a **terminal** caller: `oc-engine.service`
  sets no `CC_CONTEXT_EXECUTION_ID`, `OPENCODE_SESSION_ID` or `AGY_CONTEXT_EXECUTION_ID`, and no Claude, OpenCode or
  Antigravity process is its ancestor (`oc_doorbells.calling_runtime`, `oc_managers.caller_of`,
  `memory.seats.caller_details`). So an old unsynced run can hold the keeper's pass behind the export's lock until
  the 120 s timeout kills the child, before any Desk seat starts. Observed 12-07 about 09:55Z: 394 run folders, none
  finished and unsynced, so the path was idle then; it is source-derived, not seen to fire.
- **What the timeouts establish:** exit None after 120 s says only that the child gave no exit in 120 s and was
  killed; it does not say whether a seat had already started (a started seat keeps running, and its `run.json` exists
  in the run folder). The batch then gets that outcome recorded by this pass. The 180 s `DESK_CLAIM` is a different
  case: a later pass finding `offering` still on the row (the offering pass died before recording anything) marks it
  `unknown` and gives the whole batch to the primary, again with no knowledge of any seat.

## The engine's retention, in the same pass

`Keeper._housekeeping` runs at most one retention step or one hourly piece per keeper pass in round-robin (P3 [ap:Y1I5DT] rev 2.6 §E3.2). The five age-pruned tables — `seats_deliveries` and `seats_recoveries` (7 days), `meta_sessions` (30 days, expression index on `COALESCE(recency, created, 0)`), settled `engine_once` (7 days) and `engine_events` (30 days) — each delete at most 500 rows chosen from at most 2,000 bare-index entries in `(age, rowid)` order inside one `BEGIN IMMEDIATE … COMMIT`, evaluating eligibility (`busy`, the program filter, `settled`, `state <> 'sending'`) inside the deleting transaction. Each rule resumes after its last examined key, restarts from the oldest key only when it reaches its end (never on a clock), and sleeps one hour after a cycle that deleted nothing. Each role's `queue.edit` prune, `policy.prune`, `Switchboard.housekeeping`, `Meta._history_facts` and Meta's kinds-and-carriers pass each run in a pass of their own (Meta's kinds inserts and carrier updates are stepped in 500-row `ap`-ordered batches over one hourly snapshot's compact carrier map; the once-hourly snapshot JSON read still runs on one pass).

## The Desk seat's commands

```mermaid
flowchart TB
    SEAT["the Desk seat, started by desk run"]
    MAIN["oc_desk.main<br/>before any writing command:<br/>reads every desk/runs/DK-*/run.json,<br/>syncs each finished, unsynced run<br/>through MemoryWriter"]
    RULE["desk rule"]
    FATE["desk close, confirm, overrule, wipe<br/>cmd_fate"]
    FIN["desk finish"]
    PROXY["desk ask-proxy, Grill Me"]
    EV["desk_records.evaluate<br/>opens index.sqlite3 read-write"]
    ID["allocate DR id<br/>counters flock, git ls-tree of the day folder"]
    MW["MemoryWriter.commit<br/>writer.lock, 2 s polls up to 900 s"]
    SEND["steer or the Manager:<br/>oc_steer, after the commit"]
    RUNJ["run.json: outcome, receipt"]
    L5["ingest_level5 child<br/>mem ingest --levels 5, waited up to 900 s"]
    RALL["read_rulings(cfg)<br/>git ls-files, then one git show<br/>per ruling ever written"]
    SYNC["sync_receipts<br/>MemoryWriter"]
    CNOTE["card notice to the Manager,<br/>detached desk explain"]
    SEAT --> PROXY
    SEAT --> RULE
    SEAT --> FIN
    SEAT -.-> FATE
    RULE --> MAIN
    FATE --> MAIN
    FIN --> MAIN
    RULE --> EV --> ID --> MW --> SEND --> RUNJ --> L5
    FATE --> RALL --> MW
    FIN --> SYNC --> RALL
    RALL --> CNOTE
    PROXY --> EV
```

`desk close` and the other fates are called by the Manager or Dan's own turn, not only by the seat.

| Command | Reads first | Writes | Waits on | When the wait runs out |
|---|---|---|---|---|
| any command but the read-only ones, `desk run` included, by a Desk, Manager or terminal caller (the keeper's child is terminal) (`oc_desk.main`) | every `desk/runs/DK-*/run.json` ever written | each finished, unsynced run's receipts | `writer.lock`, once per such run, before the command itself | the command fails before it starts |
| `desk rule` | the run, its batch, the draft; the index for the quotation check; the day's ruling folder at HEAD | one ruling file (`MemoryWriter`), then the message, `run.json` | SQLite up to 10 s; the counters `flock` (no limit); `writer.lock` up to 900 s; the delivery; the level-5 ingest child up to 900 s | `FAILED: nexus-data busy`, exit 1: the DR id is spent, nothing is committed or sent, the item keeps no ruling |
| `desk close`, `confirm`, `overrule`, `wipe` (`cmd_fate`) | every ruling ever written (`read_rulings(cfg)`, 734 at the 12-07 incident), to find one id | the ruling's state and fate, re-read at HEAD under the lock | `writer.lock` up to 900 s | exit 1, the ruling keeps its old state |
| `desk finish` | every ruling ever written, to find this run's | receipt fields of the run's rulings (`sync_receipts`), then `run.json` | `writer.lock` up to 900 s | the run stays `finished` and unsynced; the next writing command syncs it |
| `desk run` | modes, Dan's recent turns | the run folder, `counters.json` | the seat's start | exit 3, recorded in `run.json` |

**Where the Desk's writes queue:** nowhere that outlives the command. A write waits inside its own process, in
`MemoryWriter._lock`'s loop; its intent file is written only once the lock is held. If the command's wait runs out or
its caller kills it, the request is gone; the run's `run.json` item simply has no ruling, and `desk finish` refuses
until one is written again.

## Where it is fragile today

- **One Desk start holds the engine.** `_desk` runs `oc.sh desk run` synchronously in the keeper's pass, up to 120 s,
  so every program's returns, watches and seat duties wait for one Desk seat to start.
- **Meta's hourly snapshot read still stalls one pass:** while E3.2 bounds every retention and record-carrier write transaction to <= 500 rows per pass, the once-hourly `records.read_snapshot` read of the ~260 MiB Workflowy JSON snapshot off `/mnt/c` still runs inside one keeper pass (~5–7 s).
- **A one-line write waits for bulk work** on nexus-data's lock, with a 2 s poll and no turn ([diagram](opc-export.md)).
- **A Desk write can be dropped.** Nothing is persisted before the wait; `Busy` after 900 s is an exit 1.
- **Reads that grow with history:** `cmd_fate` and `cmd_finish` read every ruling (one `git show` each on the Windows
  disk) to find one id or one run; `cmd_cards` and `cmd_settled` parse every ruling before they filter, though
  `read_rulings(ruling_id=…)` and `since_day` exist; `oc_desk.main` reads every run folder before each write.
- **`desk rule` returns only after derived indexing:** its level-5 ingest child, up to 900 s.

Code: `scripts/engine/keeper.py` (`Keeper`, `Keeper.run_pass`, `Keeper._housekeeping`),
`scripts/engine/seats/batch.py` (`advance`, `_send`, `offer_to_desk`, `_offer`, `_desk`, `DESK_TIMEOUT`,
`DESK_CLAIM`), `scripts/engine/seats/__init__.py` (`Seats.housekeeping`), `scripts/engine/meta/index.py` (`prune`),
`scripts/oc_desk.py` (`main`, `cmd_run`, `cmd_rule`, `cmd_fate`, `cmd_finish`, `sync_receipts`, `read_rulings`,
`allocate`, `ingest_level5`), `scripts/memory/gitwriter.py` (`MemoryWriter`).
