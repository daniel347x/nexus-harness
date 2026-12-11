# The Desk: its start from the engine, its ruling, fate and finish paths

**Beacon tags:** `opc-desk-delivery` (the engine's side: the inbox batch, its offer to the Desk, the keeper's pass),
`opc-memory` (the Desk's commands in `scripts/oc_desk.py`), with `opc-engine` for the keeper and its store,
`opc-mail` for the mailbox every ruling is committed to, and `opc-export` for the writer lock every Desk write takes a
turn on ([diagram](opc-export.md)). The memory's stores: [opc-memory](opc-memory.md).
**Drawn from:** `main` after P4 S10 (S10.1–S10.6 landed, before M1; live move via `oc.sh export relocate --apply`),
plus W2-B's Desk cutover: `Desk.commit_ruling`/`Desk.finish_run` write their Desk rows and the ruling's `msg_messages`
row in ONE `("desk", "msg")` transaction, and every migrated sender stays fail-closed (`exit 75`) behind
`msg_counters.cutover_state` until W2-C.
This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** how a batch of inbox items reaches a Desk seat (the engine's Desk start), what the Desk's commands write
and read (`desk rule`, `desk close` and the other fates, `desk finish`, `desk cards --open`, `desk resolve-delivery`),
where their writes queue, and the engine's retention, which runs in the same keeper pass. How the Desk rules:
`docs/memory.md`, *The Desk acts as the Manager*.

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
  promoted to `accepted` and `"ok"`, else `"withdrawn"`) enforced by `oc_desk.cmd_rule`, `gitwriter.drain` before
  committing any offered rule request, and `oc_desk.cmd_finish`. Hand-started runs record `offer: null` and skip offer
  checks.
- **Reconciliation and timeouts (`batch.reconcile_offers`):** runs first on every pass before composing or sending.
  `accepted` settles Desk items while preserving `desk["state"] == "accepted"`, `token` and `run` so later
  `confirm_offer` calls stay authorized. An `offering` child waits while alive up to `DESK_TIMEOUT` (120 s), or
  `DESK_CLAIM` (180 s) if it never wrote `started`; past that or on a dead wrapper without `exit`, it becomes
  `unknown` and the whole batch goes to the primary. A `claimed` child waits up to `DESK_TIMEOUT` from `claimed_at`;
   if still live past that, the reconciler queries the native Claude or OpenCode receipt for `(session, first_input_uuid)`
  (accepted → promotes to `accepted`, stops the hung unit and removes the folder; else stops the hung unit by name
  and retains the folder). For an inactive/dead `claimed` wrapper, the reconciler queries the same host receipt
  (error waits without incrementing the absence count; two positive absences with the unit inactive CAS
  `claimed(T) → withdrawn`, serialized against `confirm_offer`). Terminal reconciliation stops the wrapper unit by
  name and removes the offer folder; hourly `Seats.housekeeping` prunes unreferenced orphan folders older than a day.
- **The order is kept:** a batch whose only urgent items are the Desk's first (the allocator's notices, a question)
  is offered before the primary sees it; a batch with another urgent item sends its at-once copy first, and the offer
  follows on the sent batch (`_copy_first`, `_owe_note`, `_desk_note`). `OC_ENGINE_SENDS=off` starts no child. An
  `offering` batch never blocks an urgent batch, reply reads, or composing new work.
- **No `writer.lock` or run-folder scan at Desk start:** `oc_desk.main` runs zero repair preamble; `cmd_run` never
  reads older run folders and never touches `writer.lock`. Any pre-S10 unsynced runs are migrated once into durable
  `receipts` requests by `oc_export.cmd_run` (`migrate_unsynced_runs_once`).

## The engine's retention, in the same pass

`Keeper._housekeeping` runs at most one retention step or one hourly piece per keeper pass in round-robin (P3 [ap:Y1I5DT] rev 2.6 §E3.2). The five age-pruned tables — `seats_deliveries` and `seats_recoveries` (7 days), `meta_sessions` (30 days, expression index on `COALESCE(recency, created, 0)`), settled `engine_once` (7 days) and `engine_events` (30 days) — each delete at most 500 rows chosen from at most 2,000 bare-index entries in `(age, rowid)` order inside one `BEGIN IMMEDIATE … COMMIT`, evaluating eligibility (`busy`, the program filter, `settled`, `state <> 'sending'`) inside the deleting transaction. Each rule resumes after its last examined key, restarts from the oldest key only when it reaches its end (never on a clock), and sleeps one hour after a cycle that deleted nothing. Each role's `queue.edit` prune, `policy.prune`, `Seats.prune_offers` (`batch.prune_offer_folders`), `Switchboard.housekeeping`, `Meta._history_facts` and Meta's kinds-and-carriers pass each run in a pass of their own (Meta's kinds inserts and carrier updates are stepped in 500-row `ap`-ordered batches over one hourly snapshot's compact carrier map; the once-hourly snapshot JSON read still runs on one pass).

## The Desk seat's commands

```mermaid
flowchart TB
    SEAT["the Desk seat, started by desk run"]
    RULE["desk rule"]
    FATE["desk close, confirm, overrule, wipe<br/>cmd_fate"]
    FIN["desk finish"]
    PROXY["desk ask-proxy, Grill Me"]
    EV["desk_records.evaluate<br/>opens index.sqlite3 (read-only after M1)"]
    ID["the DR id, allocated once per run and item,<br/>recorded in run.json before any wait"]
    REQ["MemoryWriter.submit: the request,<br/>persisted before any wait"]
    TURN["Repo.foreground: at most one export apply ahead"]
    DRAIN["gitwriter.drain: confirm_offer for offered rules; commit with Request trailer;<br/>non-delivering to requests/done/; delivering rules claim exclusively under requests.lock,<br/>bind target+message_id via on_dispatch, reconcile via Door adapters (or retain uncertain)"]
    L5["level-5 ingest: a detached child, never awaited"]
    ONE["read_rulings by ruling id: one day folder, one file,<br/>one cat-file --batch"]
    OWN["this run's rulings, by the ids in its run.json"]
    CARDS["open-cards.json, kept in the same commit"]
    SEAT --> PROXY
    SEAT --> RULE
    SEAT --> FIN
    SEAT -.-> FATE
    RULE --> EV --> ID --> REQ --> TURN --> DRAIN --> L5
    FATE --> ONE --> REQ
    FIN --> OWN --> REQ
    DRAIN --> CARDS
    PROXY --> EV
```

`desk close` and the other fates are called by the Manager or Dan's own turn, not only by the seat. `oc_desk.main`
carries no preamble: no command reads another run's folder or takes `writer.lock` before its own work.

| Command | Reads first | Writes | Waits on | When the wait runs out |
|---|---|---|---|---|
| `desk rule` | the run, its batch, the draft; `batch.confirm_offer` on offered runs; the index for the quotation check; the day's ruling folder at HEAD | allocates DR id once per `(run, item)` in `run.json` under `<run_dir>/run.lock`; submits durable `rule` request; `drain` commits ruling + `open-cards.json` (`Request:` trailer); delivers exclusively with `on_dispatch` target+`message_id`+`message_sha256`; spawns detached `oc-desk-ingest-*` | SQLite up to 10 s; counters `flock`; `Repo.foreground()` up to 900 s (at most one export apply ahead); steer delivery (never level-5 ingest) | `REFUSED: offer withdrawn` (exit 1, zero writes) when withdrawn; on lock timeout prints `queued · <identity>`, exit 4, with the request standing in `requests/active/` |
| `desk close`, `confirm`, `overrule`, `wipe` (`cmd_fate`) | one day folder and one file (`read_rulings(cfg, ruling_id=…)`) | submits durable `fate` request; `drain` re-reads ruling at HEAD and updates ruling + `open-cards.json` in one commit | `Repo.foreground()` up to 900 s | prints `queued · <identity>`, exit 4, with the request standing in `requests/active/` |
| `desk finish` | `batch.confirm_offer` on offered runs; only this run's rulings (`read_rulings(cfg, paths=… / ruling_ids=…)` from `run.json`) | submits durable `receipts` request (`drain` updates receipt fields at HEAD); marks `run.json` finished under `<run_dir>/run.lock`; card notice + detached `desk explain` (none while `config/claude-crunch.json` says `desk_reports_auto: false`: the run stays enrolled and owed, `claude_crunch`) | `Repo.foreground()` up to 900 s | `REFUSED: offer withdrawn` (exit 1, never marks finished) when withdrawn; on lock timeout prints `queued · <identity>`, exit 4, with the `receipts` request standing for the next drain |
| `desk cards --open` | `HEAD:memory/rulings/open-cards.json`, then one `git cat-file --batch` of only those open card paths (bootstraps once if missing) | read-only | none | N/A |
| `desk resolve-delivery` | the named `uncertain` request in `requests/active/` | `--confirmed` marks delivered + submits `receipts`; `--resend-to <sid>` resets claim and re-delivers pinned to `<sid>` | steer delivery (if `--resend-to`) | exit 1 on bad state or failed resend |
| `desk run` | modes, Dan's recent turns; CAS `offering(T) → claimed(T)` when offered | the run folder (`offer`, `first_input_uuid`), `counters.json`, CAS `claimed(T) → accepted(T) \| released(T)` | the seat's start (`message_uuid=first_input_uuid`) | lost claim → exit 1, no seat started, `run.json` `withdrawn`; `SeatError` → exit 3, `released`, recorded in `run.json` |

**Where the Desk's writes queue:** in `<memory state dir>/requests/active/`, one file per active operation
(single-file atomic publication serialized by `requests.lock`, deduped against `active/` + `run.json`), moved
atomically to `requests/done/` once terminal (`done` or `failed`); `uncertain` deliveries remain in `active/` until
reconciled via target-bound `engine.door` adapters (`look()` + UTF-8 `message_sha256`) or explicitly resolved through
`oc.sh desk resolve-delivery`.

**W2-B: the ruling's delivery is a mailbox row, not a seam.** `Desk.commit_ruling` and `Desk.finish_run` commit the
Desk rows and the ruling's `msg_messages` row (`kind='ruling'`, `when='now'` by default, `--when idle` the explicit
opt-in, `key='desk:…'`, `wake_landed=0`) in ONE atomic `("desk", "msg")` transaction, and the delivery state the Desk
prints is read back from `engine.desk.{message_key, delivery_valid, project_delivery_state, mirror_mail}` (the
`round(s*1000)` sequence witness and `desk_seq_log`, including `'held'` and `'returned'`). The retired owners are
`DeliverySeam` and `engine/desk/delivery.py`, `oc_desk.cmd_deliver`, `Desk.resolve_legacy_delivery` and the sweep's
delivery loop; the offer-transfer, explain-run and abandoned-run sweep work stays, and `desk_deliveries` stays until
W2-C drops it. A deferred Desk wake is now a row — `oc.sh desk wake --at <ISO-UTC>` sets `not_before` — never a
`desk-wakes/*.sh` file.

## Where it is fragile today

- **Meta's hourly snapshot read still stalls one pass:** while E3.2 bounds every retention and record-carrier write transaction to <= 500 rows per pass, the once-hourly `records.read_snapshot` read of the ~260 MiB Workflowy JSON snapshot off `/mnt/c` still runs inside one keeper pass (~5–7 s).
- **The quotation check still opens `index.sqlite3` read-write (until M1):** `desk_records.evaluate` still uses `memory.store.open_index` rather than a read-only opener.
- **Live Git commits cross WSL's 9P bridge until the Manager runs `oc.sh export relocate --to ~/nexus-data --apply`:** S10.5 is landed on `main`; foreground turns already wait for at most one export apply and never drop requests, and commit latency drops to ext4 speed once that one quiet-moment move completes.

Code: `scripts/engine/keeper.py` (`Keeper`, `Keeper.run_pass`, `Keeper._housekeeping`),
`scripts/engine/seats/batch.py` (`advance`, `_send`, `offer_to_desk`, `_offer`, `_desk`, `reconcile_offers`,
`confirm_offer`, `claim_offer`, `accept_offer`, `release_offer`, `prune_offer_folders`, `DESK_TIMEOUT`,
`DESK_CLAIM`), `scripts/engine/seats/offer_wrapper.py`, `scripts/engine/seats/__init__.py` (`Seats.housekeeping`,
`Seats.prune_offers`), `scripts/engine/meta/index.py` (`prune`), `scripts/oc_desk.py` (`main`, `cmd_run`, `cmd_rule`,
`cmd_fate`, `cmd_finish`, `cmd_cards`, `cmd_resolve_delivery`, `deliver_rule_request`, `sync_receipts`, `read_rulings`,
`allocate`, `steer`, `ingest_level5`), `scripts/memory/gitwriter.py` (`MemoryWriter`, `drain`, `claim_delivery`,
`reconcile_delivery`, `resolve_delivery`, `advance_active`, `migrate_unsynced_runs_once`),
`scripts/memory/l45_files.py`, `scripts/oc_steer.py` (`dispatch_hook`).
