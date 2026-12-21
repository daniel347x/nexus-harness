# Engine single-job loop, declared-unit registry, supervision notices, retention, and Windows duties

**Beacon tags:** `opc-engine-check`, `opc-engine`, `opc-runtime-code`.
**Related diagrams:** [return loop](opc-return-loop.md) (`opc-return-loop`), [tripwire](opc-tripwire.md) (`opc-tripwire`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [data map](opc-data-map.md) (`opc-data-map`), [stores](opc-stores.md) (`opc-stores`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_engine.py`, `scripts/engine/keeper.py`, `scripts/engine/supervision/{schema,notices,deadlines,hooks}.py`, `scripts/engine/windows_duties.py`, `scripts/oc_engine_retention.py`, `scripts/oc_standing.py`, `scripts/oc_tripwire.py`, `scripts/oc_memory_cap.py`, `config/field_ownership.toml`, `config/windows_watch.toml`, `scripts/systemd/*.{service,timer}`). Seam `pending final changed-dependency check`: `Unit 4 Chain 1 chunk 1 [ap:A8I9P0]` (remaining `oc_engine.py` / `keeper.py` / `windows_duties.py` / `supervision/deadlines.py` edits not yet merged in Wave 30).

The minute-polling check timer, private `engine-check.json` state, and retired sweep/mail/strand units are gone. In Destination 2, **`oc-engine.service`** runs one single-job delivery loop (`Keeper`) under systemd's 1-hour `Type=notify` watchdog. `config/field_ownership.toml` declares watched units and non-session actors separately: 44 `[[units]]` rows and 42 `[[non_session_actors]]` rows. Stop reporting uses `ExecStopPost=oc.sh engine stopped`, engine failure uses `OnFailure=oc-engine-alert.service`, and `UnitNotices` publishes single-head notices into `engine.sqlite3:unit_notices` + `messages`.

## 1. Single-job engine loop, supervision hooks, and declared-unit watch topology

```mermaid
flowchart TB
    subgraph REG["One Unit & Actor Registry (config/field_ownership.toml)"]
        U42["44 [[units]] (all manager='system'):<br/>3 watchdog_daemon (oc-engine · oc-tripwire · oc-memory-cap-watch)<br/>5 continuous_service (oc-manager-app · oc-payload-proxy · oc-phone-links · oc-cgroup-ns-pin · oc-opencode)<br/>36 timer_job (30 halt_class='pause' · 6 halt_class='run')<br/>42 [[non_session_actors]] (41 job:* + app:oc-manager-app)"]
    end

    subgraph LOOP["Single-Job Engine Loop (oc-engine.service -> oc.sh engine run)"]
        KPR["scripts/engine/keeper.py · Keeper<br/>Type=notify · NotifyAccess=main · WatchdogSec=3600 ([ap:GFLHZS])<br/>Timeout{Start,Stop,Abort}Sec=3600 · RestartPreventExitStatus=75 (StaleBuildError)<br/>READY=1 once -> Mail.step pass every PASS_SECONDS (SQLite + /proc I-9 + halt.lock)<br/>WATCHDOG=1 ONLY from main thread after a zero-error pass"]
        PASS["Per-claim pass & settle workers (oc_engine.py)<br/>pass-one · settle-one · stop-pass (pidfd SIGKILL, role:primary)<br/>capture · restart (capture first + synchronous systemctl restart)"]
    end

    subgraph SUP["Supervision & Outage Reporting (oc_engine.py + engine/supervision/)"]
        STOP["ExecStopPost=/bin/bash .../oc.sh engine stopped<br/>SERVICE_RESULT/EXIT_CODE/EXIT_STATUS -> UnitNotices.stopped() / completed_run()<br/>(clean exit-0 all-clear strictly for timer_job units)"]
        ALERT["OnFailure=oc-engine-alert.service -> oc.sh engine alert<br/>reads MONITOR_* env only (zero systemctl show)<br/>job:oc-engine-alert -> Mail.send notice to role:primary (unit-final:)<br/>launches that notice's pass unit explicitly"]
        IW["oc-infra-watch.{service,timer} (*/5 · halt_class='run')<br/>oc.sh engine infra-watch (job:oc-infra-watch)<br/>observes declared units via owner manager (never self) -> UnitNotices.observe()"]
        F5["F5 CoreExtensions (engine/supervision/hooks.py + deadlines.py)<br/>X1,X2,X3,X5,X6,X13,X19,X20 -> session_supervision · recovered_generations<br/>Deadlines.issue() / issue_base_gone() / checkin() (config/seat_roles.toml [check_in_s])"]
    end

    subgraph JOBS["Unit 4 & Sister Scheduled Supervision Duties"]
        DAILY["oc-engine-daily.{service,timer} (11:30 UTC) -> oc.sh engine daily<br/>act-5 seat via choose_seat + dispatch_two_tx<br/>Room.running_sessions(live=False) supplies cutoff candidates"]
        CUT["oc-lifecycle.{service,timer} (5m) -> oc.sh lifecycle run<br/>Reconcile engine facts; route due standing-holder replacement<br/>Stop overdue unseated Desk runs; apply configured inactivity limits"]
         WIN["scripts/engine/windows_duties.py (config/windows_watch.toml · halt_class='run')<br/>oc-access-heal (Tailscale/Serve 1-shot heal) · oc-workflowy-tab (1-attempt tab)<br/>oc-windows-watch (WSL HTTP/mounts, Tailscale, NEXUS, Task Scheduler)"]
         WSL["engine/wsl_integration.py + windows/wsl_integration_probe.ps1<br/>Parallel Windows/WSL App GETs (20 s) · Windows 4096 control<br/>Fresh and witnessed keeper C:/E: byte reads · no repair"]
         EVID["Engine captures/wsl-integration/<br/>First-fault JSON + SHA-256 · latest successful sample (diagnostics only)<br/>Same duty removes bundles older than 30 days"]
        RET["oc-engine-retention.{service,timer} (daily · oc_engine_retention.py)<br/>3 independent single-module steps: messages.drop_body + incremental_vacuum,<br/>proxy_exchanges prune, refusals_events 30d prune"]
        STND["oc-standing-recover, oc-check-in & oc-allocator-check-in (oc_standing.py)<br/>oc-tripwire.service (oc_tripwire.py) · oc-memory-cap-watch.service (oc_memory_cap.py)"]
    end

    STORE[("engine.sqlite3 · Store.write(('state','supervision'))<br/>unit_notices (1 head per manager,unit) + messages (to='role:primary')<br/>session_supervision · recovered_generations")]

    U42 --> IW & STND
    KPR --> PASS
    KPR -- "ExecStopPost" --> STOP
    KPR -- "OnFailure" --> ALERT
     STOP & ALERT & IW & WIN --> STORE
     WIN --> WSL
     WSL -- "UnitNotices.same_fault over Room.unit_notice predecessor" --> EVID
    F5 --> STORE
    DAILY & CUT & RET --> STORE
```

## 2. Dan's four approved timeout exceptions (sole allowed runtime deadlines)

| Exception | Authority | Exact unit / mechanism on `2a578068a` |
|---|---|---|
| **1. Engine loop watchdog** | `[ap:GFLHZS]` | `oc-engine.service` & `oc-memory-cap-watch.service`: `Type=notify`, `WatchdogSec=3600` (with explicit `TimeoutStartSec=3600`, `TimeoutStopSec=3600`, `TimeoutAbortSec=3600`); `WATCHDOG=1` fires only on a clean pass. |
| **2. Per-run unit deadlines** | `[ap:ERSQ0A]` | Literal `TimeoutStartSec=` (oneshot timer services) or `RuntimeMaxSec=72000` (`oc-archive-daily.service`, `Type=exec`) in `scripts/systemd/*.service`; hung runs fail to `ExecStopPost=oc.sh engine stopped`. (`oc-engine-alert.service`, `oc-base-warm.service`, `oc-opencode-restart.service`, `oc-upgrade-watch.service`, `oc-login-watch.service` carry no start timeout.) |
| **3. Command memory-cap & OOM watch** | `[ap:MGS0KW]` | `scripts/oc_memory_cap.py` + `oc-memory-cap-watch.service` (`WatchdogSec=3600`), enforcing per-command cgroups under `engine-room-tools.slice`. |
| **4. Bounded 1h seat cutoff** | `[ap:53D8V2]` | `oc-seat-cutoff.{service,timer}` (`oc.sh engine seat-cutoff`) + `F5` `X19` gate (`supervision/hooks.py`). |

## 3. Engine installer units (`scripts/oc_engine.py::UNITS`, 17 files) & single-head `UnitNotices`

- **17 installed system unit files (`oc.sh engine install`):** `oc-engine.service`, `oc-engine-alert.service`, `oc-infra-watch.{service,timer}`, `oc-engine-daily.{service,timer}`, `oc-lifecycle.{service,timer}`, `oc-access-heal.{service,timer}`, `oc-workflowy-tab.{service,timer}`, `oc-windows-watch.{service,timer}` (every timer validated against `config/field_ownership.toml` `[[units]]`), the root boot pin `oc-cgroup-ns-pin.service`, `oc-opencode.service` and `oc-claude-host@.service`. Full installation enables and starts the pin and six timers, and enables the engine without starting it. The two runtime units are installed without enable or start; their existing launch owners start them. The pin is read back through `engine.identity.pinned_init_cgroup_ns`, with exit 2 on refusal; its `continuous_service` row lets infra-watch judge active/exited as all-clear.
- **Four `UnitNotices` verbs (`engine/supervision/notices.py`):** `stopped` (unconditional non-success publish), `completed_run`/`completed_pass` (all-clear only when an open fault stands), `observe` (dedup over canonical fault identity excluding `invocation_id`), and `final_failure` (independent `unit-final:` escalation that never touches `unit_notices`).
- **Display-only status (`oc.sh engine status --json`):** queries live `systemctl show` and loopback probes (`_probe_loopback`); zero heartbeat files and zero side stores.

## 4. WSL integration recorder (revision 1, [ap:X2LJEU])

The existing five-minute `windows_watch` owns the recorder and its cleanup. Direct outcomes alone form the existing core fault identity; timestamps, raw errors, sockets and evidence paths stay in notice detail. Unavailable observations remain faults and never clear one. The latest successful compact sample is evidence only, never a live status reader. Windows capture may be unavailable when C: prevents interop; Linux evidence and Room Mail still run. No new daemon, native Windows task, private latch or repair path is added.

Each GET has a 20-second budget; its subprocess has a 25-second launch/collection envelope. Diagnostic Linux commands have 20 seconds each, in parallel; the native Windows evidence collection has a 60-second envelope. Expiry means unavailable evidence, not a root-cause judgment or a repair. Existing infrastructure observations retain their original execution policy. The installed unit's compact journal output now names the validated executing source commit. Publication to `origin/main` activates the new code on the next timer pass; a worker branch alone does not. Build, upgrade preparation and the Manager's activation checks are recorded in [ap:69WP3T].
