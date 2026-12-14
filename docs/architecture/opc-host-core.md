# Claude host core, read front door, restart seams and health

**Beacon tags:** `opc-host-core`, `opc-claude-host-sessions`.
**Related diagrams:** [host store, tables, meta keys and durability](opc-host-store.md) (`opc-host-store`),
[Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`),
[Neon host](opc-neon-host.md) (`opc-neon-host`),
[Claude seats](opc-claude-seats.md) (`opc-claude-seats`),
[runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`).

**Drawn from:** committed `opencode-companion` baseline `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (source facts only, not an attestation of code loaded by resident processes). This page describes the current implementation honestly — including every present private receipt file, flock probe, in-memory scan, stale health advertisement, and swallowed error — and proposes no new mechanism. Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

## Processes, IPC front door and ownership

```mermaid
flowchart TB
    CLI["CLI, Engine and App clients<br/>client.Client.request: fresh Unix socket, SO_PEERCRED,<br/>8-byte length prefix (64 MiB wire.IPC_LIMIT), caller label"]
    Socket["One owner-only Unix listener (0600)<br/>wire.read_packet and SO_PEERCRED"]
    Door["claude-door (frontdoor.door_main)<br/>accepts beside core; no Store/lock/sessions;<br/>DOOR_WAIT=1 s; DoorPage shared memory"]
    CoreAccept["Core FrontDoor.listen / take / route<br/>one-pass accept; answers reader_switch locally"]
    Core["Host.connection → Host.dispatch<br/>one asyncio loop; sole host.sqlite3 writer"]
    Forker["reader.fork_parent (claude-forker)<br/>forked in claude_host.py:83 before Host/Store;<br/>owns child pidfds (kills door immediately, others 2 s at core EOF)"]
    Front["claude-reader (reader._Reader)<br/>queue 256, HELD_MAX=1024, FENCED_MAX=128;<br/>20 ms PRAGMA data_version watcher; 1 ms fence_covered check;<br/>stamps post-fence CorePage writer age (R8)"]
    Query["4 claude-rq-* query workers (QUERY_PROCESSES=4)<br/>reader._worker_main: mode=ro autocommit,<br/>7M-step StatementBudget (~200 ms SQLite cut)"]
    Bulk["1 claude-rbulk worker<br/>inventory by all; Neon changes from 0"]
    Tick["reader.CorePage (1 memfd)<br/>Host.serve creates; measure_loop_lag writes every 1 s;<br/>stalled above 10,000 ms (no Store write)"]
    Catalog["Catalog: cards + catalog_meta<br/>Cards.record_hook in Store txn; card_writer.claude_card<br/>Cards.step: 12 ms inline / 6 ms group"]
    Agenda["Agenda: agenda table + meta.agenda_through<br/>Store.journal_hook on recoveries/quota_checks/<br/>observer_recoveries/observations"]
    DB["host.sqlite3 (control-only WAL DB)<br/>27 tables, NO events/rows/working_store/rows.sqlite3"]
    Native["Resident Claude NativeSession tasks<br/>sole FIFO writer, stdout/stderr, exit, controls"]
    Sup["Supervisor.tick (1 s asyncio loop)<br/>lifecycle_tick, quota_wake, conductor_notices, login_warnings,<br/>observe_silence, consider_quota_close, consider_recovery"]
    Col["collector.Collector (read-only telemetry)<br/>health(), memory_snapshot_inputs(), check_automatic()<br/>NO tick() and NO automatic reaping"]
    Neon["Antigravity Runtime.dispatch<br/>mutations, native boundaries, neon_gate, drain, quota_read;<br/>stored reads via agy_reads.answer when Reader off"]
    AgyObs["agy_observer_worker (1 child process)<br/>off-loop stat + shadow reconcile_owned → apply_frame"]
    AgyReads["agy_reads.answer<br/>stored Neon control reads (no writes/cards);<br/>turn_reply reads transcript_full.jsonl directly"]
    Sync["Optional Syncer thread (meta.sync_mode='group')<br/>deferred log round, PASSIVE checkpoints, sync-boundary;<br/>explicit _unhealthy failure (no silent mode flip)"]
    Start["Start / Restart processes outside core<br/>claude_host.py start + host_start.py (host.lock, host-start-receipt.json)<br/>restart.py / restart_state.py (flock lock_free probes, observer_recoveries)<br/>oc_claude_restart.py (--warm spawns detached --_worker)<br/>start_after_reboot.sh:81-107 (reads host-start-receipt.json)"]

    CLI --> Socket
    Socket --> Door
    Socket --> CoreAccept
    Door -->|"reader_bound and ready"| Front
    Door -->|"Every other packet (send_fds)"| CoreAccept
    CoreAccept -->|"Reader on and reader_bound"| Front
    CoreAccept -->|"Core verb or Reader off"| Core
    Front --> Query
    Front --> Bulk
    Query --> Catalog
    Query --> DB
    Query -->|"antigravity stored reads"| AgyReads
    Bulk --> Catalog
    Bulk --> AgyReads
    Neon -->|"stored reads when Reader off"| AgyReads
    AgyReads --> DB
    Core -->|"1 s write"| Tick
    Tick -.->|"unfenced decorate_writer"| Query
    Tick -.->|"unfenced decorate_writer"| Bulk
    Tick -.->|"post-fence decorate_writer"| Front
    Core --> Native
    Core --> Sup
    Core --> Col
    Core --> Neon
    Neon --> AgyObs
    Core --> DB
    DB -->|"record_hook"| Catalog
    DB -->|"journal_hook"| Agenda
    Core --> Sync
    Sync -.->|"sync-boundary releases fenced answers"| Front
    Forker -.-> Door
    Forker -.-> Front
    Forker -.-> Query
    Forker -.-> Bulk
    Start -.->|"admits via host.lock / transition_lock / RO host.sqlite3"| DB
    Start -.->|"spawns / stops / polls health"| Core
```

`reader.fork_parent` (`reader.py:608`, invoked only from `scripts/claude_host.py:83` before `Host.__init__`) preloads bound published modules and owns every Reader and door child by pidfd. There is **no `claude-projector` child process and no `rows.sqlite3` database** at `28dab6a91`: `Store.__init__` (`store.py:447–459`) drops the retired payload tables (`events`, `working_store`, `rows`, `row_parts`, `row_keys`, `row_diagnostics`, `row_incidents`, `row_sets`, `inventory_duplicates_seen`) and unlinks `rows.sqlite3*`. The Reader switch lives in `catalog_meta.reader` (default `'off'`). An in-process `Host` built without a fork parent has no Reader or door.

`Host.serve` (`host.py:6409`) creates one memory-only `reader.CorePage` memfd handed by descriptor to every Reader child; `Host.measure_loop_lag` (`host.py:3713`) updates it every 1 s with no SQLite write. Unfenced Reader answers stamp `writer.tick_age_ms` / `stalled` (> `10,000 ms`) in the worker via `reader.decorate_writer`; fenced answers leave `writer` unstamped until `reader._Reader` releases them after `syncer.fence_covered` (R8).

## Exact IPC routing, retired routes and health discrepancies

`reader.reader_bound(packet)` (`reader.py:108–121`) is the sole routing predicate used by `FrontDoor.route`, `frontdoor.door_main`, and `reader._Reader._admit`. A non-string `method` returns `False` (never raising `TypeError`), and `Host.connection` / `Host.dispatch` / `FrontDoor.route` answer typed `INVALID_REQUEST`.

| Route (Reader on) | Methods / Operations | Where decided / notes |
|---|---|---|
| Reader; Catalog must serve (`CATALOG_VERBS`, 9) | `session`, `live`, `inventory`, `changes`, `quota`, `seat_facts`, `list`, `state`, `program_activity` | `reader.py:90, 95`. `inventory` with selector `all` goes to `claude-rbulk`; others to `claude-rq-*`. While Catalog is not serving, stays on core (`QUESTIONS` raise `QUESTIONS_NOT_READY`; `list`/`program_activity` await `Host.catalog_built`; `state` uses record path). |
| Reader; no Catalog dependency (`READER_VERBS - CATALOG_VERBS`, 8) | `receipt`, `inputs`, `background_task_input`, `raw`, `raw_frames`, `incident`, `recoveries`, `quota_checks` | `reader.py:91–93`. `raw` and `raw_frames` (`store.py:2170–2194`) now return typed unavailability for retired conversation cursors without reading `stdout.bin`. |
| Reader; stored Neon reads (`NEON_READER_OPERATIONS` 10 + unbound `context`) | `antigravity` with `operation` in `state`, `card`, filtered `list`, `changes` (`from 0` on `claude-rbulk`), `select`, `inputs`, `turn_reply`, `receipt`, `resolve`, `delivery`, or `context` without `binding` | `reader.py:97–99, 121` -> `agy_reads.answer` (`agy_reads.py:1192–1227`). **`delivery` is implemented and advertised** in `agy_reads.OPERATIONS` (`agy_reads.py:29–30`) and `Runtime.health`. |
| Front door local switch | `reader_switch` | Answered locally by `FrontDoor.route` (`frontdoor.py:202`); updates `catalog_meta.reader`. |
| Core (`Host.dispatch`, Claude & shared) | `health` (optional `lifecycle_memory`, `neon_quiet`), `drain` (alias to `antigravity.drain`), `launch`, `use_account`, `account_status`, `sync_switch`, `admit_account`, `release_account_admission`, `forget` (Claude & Neon), `reinstate` (Claude only), `quota_check_control`, `observer_inventory`, `retire_observer_owner`, `observer_switch_inventory`, `prepare_observer_switch`, `finish_observer_switch`, `observer_recoveries`, `observer_retirement`, `observations`, `resume`, `reconnect`, `send`, `steer`, `begin_control`, `get_context_usage`, `context_status`, `control_receipt`, `close_session`, `seed_readback`, `close_input`, `hold`, `release`, `settle_for_restart`, `interrupt`, `set_model`, `apply_effort`, `apply_flag_settings`, `get_settings`, `stop_task`, `resolve_incident`, `resolve_recovery`, `release_input`, `clear_infrastructure_error` | `host.py:5851–6247`. When Reader is off, all Reader verbs also run here on the core loop. |
| Core (`Host.dispatch` -> `Runtime.dispatch`, Neon mutations & boundaries) | `antigravity` with `launch`, `send`, `close`, `hold`, `release`, `fork`, `resume`, `load`, `fork_call`, `_hook`, `_hook_emitted`, bound `context`, `neon_gate`, `drain`, `quota_read` | `antigravity.py:6415–6504`. During `Host.stopping`, `host.py:5863–5868` allows `state`, `list`, `receipt`, `context`, `changes`, `select`, `inputs`, `turn_reply`, `card`, `resolve` and `neon_gate(action='status')` — **`delivery` is omitted from the stopping allowlist**. |

**Retired routes (absent at `28dab6a91`):**
- Claude: `replay`, `rows`, `rows_changed`, `row_witnesses`, `row_diagnostics`, `working_store_status`, `subscribe`, `incidents` (plural), `permission_receipt`, `tool_snapshot`, `rows_switch`.
- Neon: `events`, `tool_step`, `export_original`, `reinstate_neon`. (`Host.dispatch` at `host.py:6021` retains a dead `if str(execution_id).startswith('agy-'): await syncer.durable()` branch after `Host.reinstate`, which rejects `agy-` via `native_id()` at `host.py:3182`.)

**Health advertisement discrepancies on disk (`host.py:5887–5946`):**
- `health['implemented']` lists `'mcp_status'`, `'mcp_reconnect'`, `'context_tool_rebind'` and `'forget_neon'`, none of which has a top-level `if method == ...` branch in `Host.dispatch` (`mcp_status`/`mcp_reconnect` are internal to `controls.py`; `forget_neon` is dispatched inside `forget` for `agy-` IDs; `context_tool_rebind` has no handler in `Host.dispatch`).
- `health['collection_scope']` (`host.py:5941`) still prints `'card-change and deadline collector over Claude and Neon'` and `collection_threshold_seconds` / `collection_cadence_seconds` even though `Collector` has no `tick()` and initiates no automatic closes.

## What runs on the core loop, and what only waits

There is no general per-verb CPU or wall-time deadline in `Host.dispatch`. Synchronous Python, file I/O, SQLite work, and inline sync hold the asyncio loop until the next `await`.

| Work | Execution boundary at `28dab6a91` |
|---|---|
| Native Claude frames | `NativeSession.stdout` -> `frame` -> `project` runs on the core loop; persists direct control tables + `Catalog.record_hook` in one `Store.batch`. |
| Neon boundaries & reads | Stored reads use `agy_reads.answer` on Reader workers (or core when Reader off). Mutations and boundaries (`_hook`, bound `context`, `prompt_response`, `launch`, `send`, `close`, `fork`, `resume`, `load`, `neon_gate`, `drain`, `quota_read`) run on core; `card_publisher`, `order_plan`, `neon_quiet` `/proc` scan and `quota_read` subprocess wait off-loop; `agy_observer_worker` runs shadow `reconcile_owned` in a separate child process and core `apply_frame` applies checked frames. |
| Claude Catalog cards | `Cards.record_hook` derives cards in the record transaction; `Cards.step` runs cooperative background build/repair/restage slices (12 ms inline / 6 ms group target; non-preemptive). |
| Channel tail | `channels.tail_tick` polls resident channel readers every 50 ms in inline mode; group mode uses `Syncer`'s inotify + 50 ms sweep thread instead. |
| 1 s Supervision & Lifecycle tick | `Supervisor.run` sleeps 1 s between `Supervisor.tick` passes (`supervision.py:1014–1062`): calls `Host.lifecycle_tick` (`host.py:5110–5149`: `close_task.release_tick` for both runtimes, `native_register.flush()`, one-time `settled_stamp`/`drop_inventory`/`malloc_trim`, `store.keep_live()`, `channel_storage_tick()`, `Host.maintain_working_store()`, `antigravity.backfill_tick()`, `antigravity.observer_tick()`, `publish_observer_reports()`, 60 s `recheck_orphans()`), then `quota_wake.tick`, `conductor_notices.tick`, `login_warnings.tick`, per-live-session `observe_silence` and `consider_quota_close`, and `agenda.due()` -> `consider_recovery`. **Does not call `Collector.tick()` or `collection.collect_session`.** |
| Control-store maintenance | `Host.maintain_working_store` (`host.py:3449–3470`, 20 ms `ROW_SLICE_MS` cooperative slice per 1 s tick): runs Neon `closure_slice` (half budget, 64-row windows), `maintain_once_slices` (`_forgotten_observations_slice` via `meta.observations_owner_pass`, hourly 1-row `expire_finished_recovery`, 1-row-per-table `expire_control_step`), and `_reclaim_working_store_step` (`Store.reclaim_pages`, write-quiet adaptive 5 ms target). Deferred under group sync; no Projector or conversation table exists. |
| Background forgets | `Host.run_forgets` (`host.py:3382–3435`) deletes Claude `FORGET_TABLES` (8 tables + `observations` via `observations_by_owner`) or Neon `NEON_FORGET_TABLES` (6 tables) in adaptive 3 ms / up to 2,000-row batches yielding 8 loop turns, removes files off-loop, then clears pending tombstone. |
| Durability & Reader fences | Inline mode fsyncs on core; group mode defers tagged batches (including all Neon and maintenance commits) to `Syncer._log_round`. Reader workers capture `syncer.reader_fence` inside their snapshot and return immediately; `reader._Reader` holds up to `FENCED_MAX=128` fenced replies until non-blocking `syncer.fence_covered` passes (1 ms timer + wakes; reads 128 B `sync-boundary`, `-shm` if unknown, and `meta.sync_run` at most every 50 ms with 0 busy timeout). |
| Shutdown (`SIGTERM`) | `Host.begin_shutdown` (`host.py:6347`) sets `self.stopping=True`, stops listener/door, cancels `supervisor_task` and `collector.tasks`, pauses channel readers; `drain_and_exit` (`host.py:6370`) drains admitted stdin buffers up to `HOST_DRAIN_SECONDS`, runs `syncer.close()` (deleting `meta.sync_run`), and calls `os._exit(0)` (never closing native stdin or signalling native sessions). |

## Reader queues, holds and refusals

- **Admission & refusals:** foreign `SO_PEERCRED` UID is dropped silently; non-string `method` returns `INVALID_REQUEST`; Reader queue > `QUEUE_MAX=256` or core hand-off backlog > `IN_FLIGHT_MAX=256` or fenced overflow > `FENCED_MAX=128` or dead Reader returns `ReaderUnavailable` (no fallback onto the core loop; `client.Client.request` retries only when `connect_wait=True`). Handed-off connections serve one request only.
- **Held waits (`reader._Reader`):** supports Catalog `since`/`wait` (max 60 s) and Neon `changes` `hold_ms` (max 30 s) up to `HELD_MAX=1024` (excess answers immediately). **No `subscribe` hold path exists.** Watcher polls `PRAGMA data_version` every 20 ms (`WATCH_EVERY`) and re-asks at most 20/s (`REASK_EVERY=0.05`).
- **Timeouts & recovery:** `StatementBudget` aborts SQLite statements after `7,000,000` VM steps (non-preemptive for Python/JSON/raw I/O); `SLOW_CALLER=30 s` drops stalled senders; `START_BOUND=5 s` bounds startup wait for Reader readiness; ended children restart with 1–30 s backoff; `ChildLink._from_child` uses `recvmsg(65536)` and fails visibly on `MSG_TRUNC` or malformed JSON.

## Health clocks and observations

| Source | What it measures (and does not) |
|---|---|
| `metrics.Metrics` / `VerbCounters` (`Host.connection`) | Core-executed verbs: counts, errors/lost replies, total/max latency, buckets and bytes by `verbs`, `verbs_by_operation`, `verbs_by_caller`. Includes `await` time; excludes Reader-handled requests. |
| `metrics.StepRecorder` | Wraps `asyncio.Handle._run` to record callbacks holding the core loop >= 50 ms with coroutine, verb, operation, caller and peer PID. |
| `Host.measure_loop_lag` & `Host.load_health` | Independent 1 s scheduling delay (60 s window) + startup timings, WAL/DB size, disk free space, resident session counts, and `CorePage` updates. |
| `ReaderLink.health` & `DoorLink` | Reader hand-offs, refusals, queues, `held`/`fenced`/`running`/`sending` counts, worker RSS/CPU, door `to_core`/`to_reader` from `DoorPage`, stage histograms (`door`, `flush`, `transit`, `queue`, `to_worker`, `run`), and Reader per-operation/per-caller counters. |
| `call_timing.CallTimings` | Appends per-model-call send/first-token/end timestamps from parsed Claude frames to the `call-timings.jsonl` sidecar read by `usage_db` (swallows write errors). |
| `Collector.health` / `measure_lifecycle_memory` | Reads in-memory `host.sessions` and `antigravity.sessions` to compute `resident`, `past_grace`, `causes_open`, `close_stuck`, `defunct_children` (zero Store reads); `lifecycle_memory=True` reads `/proc/<pid>/smaps_rollup` off-loop. `Host.dispatch` merges `antigravity.neon_lifecycle_health()` into `health.lifecycle.neon`. |

## Honest ledger: private state, flock probes, receipts, scans and swallows in host-core & restart

| Mechanism | File & lines (`28dab6a91`) | What it actually does today |
|---|---|---|
| Private start receipt file | `host_start.py:71–83`, `claude_host.py:127, 151–155`, `restart.py:1132–1144`, `scripts/start_after_reboot.sh:81–107` | Writes `~/.local/state/opencode-companion/claude-headless/host-start-receipt.json` (`claude-host-start/1`) with `host_pid`, `process_witness`, `phase` (`initializing`/`bound`/`initialization_failed`); read by `restart.py` and `start_after_reboot.sh` (which catches `(OSError, ValueError, KeyError, TypeError, AttributeError)` -> `'unknown'`; `claude_host.py:154` swallows receipt write errors). |
| Flock probes for process exit | `restart_state.py:288–305` (`lock_free`), `restart.py:648, 662, 897–905, 954–958, 1041–1065, 1190, 1238, 2095` | Probes non-blocking `fcntl.flock(LOCK_EX | LOCK_NB)` on `host.lock` and `<native>/owner.lock` to decide whether old host or Claude processes have exited (`observe_native_exits` skips `OSError` at `restart.py:659–660`; `compact_store` checks Claude owners + `host.lock` only, ignoring live Neon ACP processes). |
| Direct RO SQLite & `sqlite_master` probes | `restart_state.py:59–123`, `host_start.py:28–48` | `read_operations` / `read_operations_owed` open `host.sqlite3?mode=ro` directly, probe `sqlite_master` (`:65, :86`, defaulting absent tables to `None`/`[]`), read `meta.agenda_through` (`:91`) and `agenda` (`kind='transition'`), and fall back to reading a private `control_path` JSON gate file (`physical_pending:157–163`, where missing/unreadable file returns `True`). |
| `finalize_service` side writes & swallow | `restart_state.py:400–448` | Writes `quota_checks` episode status (`:441–447`) and catches `except Exception` on `conductor_notice.stage` (`:436–439`), storing only a truncated string in `conductor_notice_problem`. |
| Detached warm-restart worker | `scripts/oc_claude_restart.py:242–260` | `--warm` spawns a detached `--_worker` subprocess (`start_new_session=True`) logging to a private file and retrying pre-stop holds every 15 s up to 3600 s. |
| In-memory session scans in core | `host.py:4215–4236` (`account_status`), `supervision.py:1022–1034`, `collector.py:256–263`, `antigravity.py:4083–4094, 4638` | `account_status` scans `cards` where `settled=0 AND phase!='tombstone'` plus `self.sessions` with raw `witness(pid)`; `Supervisor.tick` loops `host.sessions.values()`; `Collector._live_index` loops both `host.sessions` and `antigravity.sessions`; `Runtime.drain` loops `antigravity.sessions.values()`. |
| Broad exception swallows on core loop | `host.py:3100, 3427, 3466, 4910, 5141`, `supervision.py:1025, 1031, 1055`, `native_register.py:105, 164, 174`, `agenda.py:147, 172, 259`, `catalog/cards.py:315, 321, 349, 517` | `maintain_working_store` swallows `Exception` into a discarded summary dict (`:3466`); `lifecycle_tick` swallows `antigravity.observer_tick` errors into `observer.tick_error` (`:5141`); `warn_stdio` swallows `Exception` (`:4910`); `native_register` swallows storage errors outside open transactions and retries on tick; `Supervisor.tick` swallows per-session errors into `supervision_attention`. |
