# The Desk: its start from the engine, its ruling, fate and finish paths

**Beacon tags:** `opc-desk-delivery` (the engine's side: the inbox batch, its offer to the Desk, the keeper's pass),
`opc-memory` (the Desk's commands in `scripts/oc_desk.py`), with `opc-engine` for the keeper and its store, and
`opc-export` for the writer lock every Desk write waits on ([diagram](opc-export.md)). The memory's stores:
[opc-memory](opc-memory.md).
**Drawn from:** `main` at `5d6ad841`. This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** how a batch of inbox items reaches a Desk seat (the engine's Desk start), what the Desk's commands write
and read (`desk rule`, `desk close` and the other fates, `desk finish`), where their writes wait, and the engine's
retention, which runs in the same keeper pass. How the Desk rules: `docs/memory.md`, *The Desk acts as the Manager*.

## The engine's Desk start: detached child, reconciled across passes (P3 E3.1)

The keeper (`engine.keeper.Keeper`) runs one serial pass every 5 s for every program: intents, Meta, holds, the
Switchboard, recovery, the standing seats' duties, and hourly housekeeping. The inbox role's batch duty
(`engine.seats.batch.advance`) starts Desk offers in a detached transient systemd user unit (`oc-desk-offer-<token>`)
so the pass never waits on `oc.sh desk run` and a keeper restart neither kills a running offer nor loses its folder.

```mermaid
sequenceDiagram
    autonumber
    participant K as Keeper.run_pass, every 5 s
    participant B as batch.reconcile_offers, advance, offer_to_desk
    participant Q as engine store, the inbox queue
    participant U as the wrapper, its own transient unit oc-desk-offer-
    participant R as oc_desk.cmd_run
    participant F as the offer's folder
    K->>B: seats step
    B->>Q: reconcile first: read every unreconciled offering, claimed, accepted or released row with a token
    B->>Q: queue.edit, CAS by token: settle accepted (preserving state+token), stop hung claimed past DESK_TIMEOUT, withdraw dead/unaccepted
    B->>Q: queue.edit, claim a new batch: desk state offering, its token and folder
    B->>U: start the wrapper, never awaited
    K->>K: the pass goes on: returns, watches, duties, one retention step
    U->>F: started with pid, start time and unit name
    U->>R: desk run --batch-file F --offer-token T --offer-role R --offer-batch B --json
    R->>R: modes, Dan's recent turns, allocate Desk-NNN, preallocate eid + first_input_uuid, write run folder
    R->>Q: CAS offering(T) to claimed(T) with run, eid, first_input_uuid and items
    R->>R: start_seat(message_uuid=first_input_uuid), only if the claim held
    R->>Q: CAS claimed(T) to accepted(T) on launch success, or released(T) on SeatError
    R->>F: its reply, for the pass to read
    U->>F: exit, written whole
    Note over B,Q: confirm_offer (accepted, or atomic claimed to accepted) and withdrawal (claimed to withdrawn) serialize in one queue.edit transaction, enforced by desk rule, S10 gitwriter.drain before commit, and desk finish
```

- **Monotonic ownership (CAS on `seats_batches`):** `offer_to_desk` commits `offering` with a UUID `token`, folder
  (`engine/desk-offers/<token>/`, beside the store on WSL ext4) and unit name (`oc-desk-offer-<token>`) before
  spawning `offer_wrapper.py`. `oc_desk.cmd_run` preallocates `eid` and `first_input_uuid`, records `offer: {role,
  batch, token, run}` in `run.json`, executes `offering(T) → claimed(T)` inside `queue.edit` before calling
  `start_seat(..., message_uuid=first_input_uuid)`, and promotes `claimed(T) → accepted(T)` on launch success or
  `released(T)` on `SeatError`. If the claim loses, no seat starts, `run.json` is marked `withdrawn`, and it exits 1.
  `batch.confirm_offer` is the single shared linearization point (`accepted` → `"ok"`, `claimed` → atomically
  promoted to `accepted` and `"ok"`, else `"withdrawn"`) enforced by `oc_desk.cmd_rule` and `oc_desk.cmd_finish` (and
  by P4 S10 `gitwriter.drain` before commit). Hand-started runs record `offer: null` and skip offer checks.
- **Reconciliation and timeouts (`batch.reconcile_offers`):** runs first on every pass before composing or sending.
  `accepted` settles Desk items while preserving `desk["state"] == "accepted"`, `token` and `run` so later
  `confirm_offer` calls stay authorized. An `offering` child waits while alive up to `DESK_TIMEOUT` (120 s), or
  `DESK_CLAIM` (180 s) if it never wrote `started`; past that or on a dead wrapper without `exit`, it becomes
  `unknown` and the whole batch goes to the primary. A `claimed` child waits up to `DESK_TIMEOUT` from `claimed_at`;
  if still live past that, the reconciler queries the Claude host receipt for `(session, first_input_uuid)`
  (accepted → promotes to `accepted`, stops the hung unit and removes the folder; else stops the hung unit by name
  and retains the folder). For an inactive/dead `claimed` wrapper, the reconciler queries the same host receipt
  (error waits without incrementing the absence count; two positive absences with the unit inactive CAS
  `claimed(T) → withdrawn`, serialized against `confirm_offer`). Terminal reconciliation stops the wrapper unit by
  name and removes the offer folder; hourly `Seats.housekeeping` prunes unreferenced orphan folders older than a day.
- **The order is kept:** a batch whose only urgent items are the Desk's first (the allocator's notices, a question)
  is offered before the primary sees it; a batch with another urgent item sends its at-once copy first, and the offer
  follows on the sent batch (`_copy_first`, `_owe_note`, `_desk_note`). `OC_ENGINE_SENDS=off` starts no child. An
  `offering` batch never blocks an urgent batch, reply reads, or composing new work.
- **What the start can touch: nexus-data's lock.** `cmd_run` itself takes no lock and writes no Git, but
  `oc_desk.main` runs first, and for any command but the read-only ones (`run` included) whose caller category is
  desk, manager or terminal it syncs every finished, unsynced run's receipts through `MemoryWriter` (`writer.lock`,
  2 s polls up to 900 s) before `cmd_run` starts. Because the offer now runs in its own transient unit, an old
  unsynced run can still stall that child (up to `DESK_TIMEOUT`), but it no longer stalls the keeper's pass.

## The engine's retention, in the same pass

`Keeper._housekeeping` runs at most one retention step or one hourly piece per keeper pass in round-robin (P3 [ap:Y1I5DT] rev 2.6 §E3.2). The five age-pruned tables — `seats_deliveries` and `seats_recoveries` (7 days), `meta_sessions` (30 days, expression index on `COALESCE(recency, created, 0)`), settled `engine_once` (7 days) and `engine_events` (30 days) — each delete at most 500 rows chosen from at most 2,000 bare-index entries in `(age, rowid)` order inside one `BEGIN IMMEDIATE … COMMIT`, evaluating eligibility (`busy`, the program filter, `settled`, `state <> 'sending'`) inside the deleting transaction. Each rule resumes after its last examined key, restarts from the oldest key only when it reaches its end (never on a clock), and sleeps one hour after a cycle that deleted nothing. Each role's `queue.edit` prune, `policy.prune`, `Seats.prune_offers` (`batch.prune_offer_folders`), `Switchboard.housekeeping`, `Meta._history_facts` and Meta's kinds-and-carriers pass each run in a pass of their own (Meta's kinds inserts and carrier updates are stepped in 500-row `ap`-ordered batches over one hourly snapshot's compact carrier map; the once-hourly snapshot JSON read still runs on one pass).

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
    RFATE["read_rulings(ruling_id=…)<br/>one day folder, one file"]
    RFIN["read_rulings(paths=run items)<br/>one cat-file --batch of this run's blobs"]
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
    FATE --> RFATE --> MW
    FIN --> SYNC --> RFIN
    RFIN --> CNOTE
    PROXY --> EV
```

`desk close` and the other fates are called by the Manager or Dan's own turn, not only by the seat.

| Command | Reads first | Writes | Waits on | When the wait runs out |
|---|---|---|---|---|
| any command but the read-only ones, `desk run` included, by a Desk, Manager or terminal caller (the keeper's child is terminal) (`oc_desk.main`) | every `desk/runs/DK-*/run.json` ever written | each finished, unsynced run's receipts | `writer.lock`, once per such run, before the command itself | the command fails before it starts |
| `desk rule` | the run, its batch, the draft; `batch.confirm_offer` on offered runs; the index for the quotation check; the day's ruling folder at HEAD | one ruling file (`MemoryWriter`), then the message, `run.json` | SQLite up to 10 s; the counters `flock` (no limit); `writer.lock` up to 900 s; the delivery; the level-5 ingest child up to 900 s | `REFUSED: offer withdrawn` (exit 1, zero writes) when withdrawn; `FAILED: nexus-data busy` (exit 1): the DR id is spent, nothing is committed or sent |
| `desk close`, `confirm`, `overrule`, `wipe` (`cmd_fate`) | one day folder and one file (`read_rulings(cfg, ruling_id=…)`) | the ruling's state and fate, re-read at HEAD under the lock | `writer.lock` up to 900 s | exit 1, the ruling keeps its old state |
| `desk finish` | `batch.confirm_offer` on offered runs; only this run's rulings (`read_rulings(cfg, paths=…)` from `run.json`) | receipt fields of the run's rulings (`sync_receipts`), then `run.json` | `writer.lock` up to 900 s | `REFUSED: offer withdrawn` (exit 1, never marks finished) when withdrawn; on lock busy the run stays `finished` and unsynced; the next writing command syncs it |
| `desk run` | modes, Dan's recent turns; CAS `offering(T) → claimed(T)` when offered | the run folder (`offer`, `first_input_uuid`), `counters.json`, CAS `claimed(T) → accepted(T) \| released(T)` | the seat's start (`message_uuid=first_input_uuid`) | lost claim → exit 1, no seat started, `run.json` `withdrawn`; `SeatError` → exit 3, `released`, recorded in `run.json` |

**Where the Desk's writes queue:** nowhere that outlives the command. A write waits inside its own process, in
`MemoryWriter._lock`'s loop; its intent file is written only once the lock is held. If the command's wait runs out or
its caller kills it, the request is gone; the run's `run.json` item simply has no ruling, and `desk finish` refuses
until one is written again.

## Where it is fragile today

- **Meta's hourly snapshot read still stalls one pass:** while E3.2 bounds every retention and record-carrier write transaction to <= 500 rows per pass, the once-hourly `records.read_snapshot` read of the ~260 MiB Workflowy JSON snapshot off `/mnt/c` still runs inside one keeper pass (~5–7 s).
- **A one-line write waits for bulk work** on nexus-data's lock, with a 2 s poll and no turn ([diagram](opc-export.md)).
- **A Desk write can be dropped.** Nothing is persisted before the wait; `Busy` after 900 s is an exit 1.
- **Reads that grow with history:** `oc_desk.main` still reads every run folder before each write. (Ruling reads no longer spawn per-file `git show` subprocesses: `cmd_fate` uses `ruling_id=`, `cmd_finish` uses `run.json` item paths, `cmd_settled` uses `since_day=`, and general/filtered reads use `desk-rulings.sqlite3` keyed by `HEAD:memory/rulings` and blob SHAs with an uncached `ls-tree` + `git cat-file --batch` fallback.)
- **`desk rule` returns only after derived indexing:** its level-5 ingest child, up to 900 s.

Code: `scripts/engine/keeper.py` (`Keeper`, `Keeper.run_pass`, `Keeper._housekeeping`),
`scripts/engine/seats/batch.py` (`advance`, `_send`, `offer_to_desk`, `_offer`, `_desk`, `reconcile_offers`,
`confirm_offer`, `claim_offer`, `accept_offer`, `release_offer`, `prune_offer_folders`, `DESK_TIMEOUT`,
`DESK_CLAIM`), `scripts/engine/seats/offer_wrapper.py`, `scripts/engine/seats/__init__.py` (`Seats.housekeeping`,
`Seats.prune_offers`), `scripts/engine/meta/index.py` (`prune`), `scripts/oc_desk.py` (`main`, `cmd_run`, `cmd_rule`, `cmd_fate`,
`cmd_finish`, `sync_receipts`, `read_rulings`, `allocate`, `ingest_level5`), `scripts/memory/gitwriter.py`
(`MemoryWriter`).
