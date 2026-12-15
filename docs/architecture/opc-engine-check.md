# Engine minute check, background-job watch, and daily pass

**Beacon tags:** `opc-engine-check` (`scripts/oc_engine.py`, `scripts/engine/msg/store.py` and `scripts/engine/room.py`, also in umbrella `opc-engine`), `opc-runtime-code` (`docs/architecture/opc-runtime-code.md`), and `opc-basic` (`scripts/oc_card.py`, `scripts/program_cards.py`, `scripts/oc_starred.py`).

**Scope:** How `scripts/oc_engine.py` monitors the Engine Room keeper and all 43 background jobs (`JOBS`), how alarms and recoveries reach the primary Manager through durable Mail with an immediate worker kick even while the keeper is stopped, how the `mail-health` row watches the mailbox, how `desk-health` and `mail-health` share the one `Room.mail_health` delivery oracle (alarming `overdue_pending`/`returned` versus informational `waiting_no_holder_count`/`sealed_returned_count`/`durable_uncertain_count`), how the `native-surface` row tells every unreviewed runtime-compatibility item at once (and starts an unchecked runtime's static check as its own transient unit), how `_job_verdict` distinguishes missing/uninstalled units (`LoadState=not-found`) from omitted readings and deliberately switched-off units, how the `claude-host` row counts unowned processes, policy-overdue eligible owners, and stranded unblocked ineligible sessions (with top `collection_refusal` reasons) in one leak path, how Tailscale and actual Serve GETs share one Windows snapshot and repair path, how `oc-engine-daily.timer` / `daily_brief` surfaces landed-vs-live activation drift and dated policy expiries, and which additive versioned JSON envelopes and witnessed process identities the status and check surfaces carry.

For how published `origin/main` code reaches scripts, timers, startup-pinned daemons, and commit-addressed root installs (`/usr/local/lib/oc-tripwire/commits/<C>`, `/usr/local/lib/oc-memory-cap/commits/<C>`, plus the command memory-cap shim/execution/watcher flow), see `docs/architecture/opc-runtime-code.md`. For the Sentinel tripwire itself (`oc-tripwire.service`, `halt.lock` vs `state.json`, selectors, aftermath and resume), see `docs/architecture/opc-tripwire.md`. For program cards and `Owed` lines (`oc.sh card`, `oc.sh starred`), see `docs/program-cards.md`.

**Warm-timer Staging Before identity (`origin/d2/part2` `931c3d0f13b0b5c550c9d0c8dea4a684da59b72b`, tree `de4f65e394d2be1010aa687025abc9daaee22e75`):** sections §§1–8 below reflect the `origin/main` (`8aeb5de559eeba719d48e4bca9aad075ad2ed636`) `oc_engine.py` check loop; on staging `931c3d0f1`, Unit 3 `3f` (`199b4aded`) rebuilt `scripts/oc_base_warm.py` as a **system** unit under `/etc/systemd/system/oc-base-warm.{service,timer}` (no start deadline; `job:oc-base-warm` in `config/field_ownership.toml:50–54`), while unported `scripts/oc_engine.py:441` (`JOBS`) still probes `oc-base-warm` with `user=True` (details in §§3–4 below; full committed Before warm diagram in [opc-return-loop.md](opc-return-loop.md) and Store/Room readers in [opc-data-map.md](opc-data-map.md) lines 989–1014, 1095–1119).

## 1. Two-phase minute check and daily pass

Every minute, `oc-engine-check.timer` runs `oc.sh engine check` as a fresh process from published `origin/main` (`published_source.stable_entry`). Under `_alone()` (`engine-check.json.lock`), `_reconcile_pending()` runs before both judges; Phase 1 then judges and tells the keeper first so no job probe can block a keeper alarm; Phase 2 then probes all 43 `JOBS` rows (systemd and component readings, zero Git history reads per minute), retries and repairs Tailscale if needed and updates `engine-check.json`. Each owed alarm or recovery is one durable `Mail.send` row for `role:primary`, followed by an immediate `Mail.launch_worker` kick, so the word leaves even while the keeper is stopped; `advance()` stays pure and each job tells its own row (§5).

```mermaid
flowchart TB
    subgraph MinuteCheck["Minute check: oc-engine-check.timer (every minute) -> oc_engine.check()"]
        Lock["_alone() non-blocking flock on engine-check.json.lock"]
        Recall["recall() reads engine-check.json"]
        Halt["_halt() reads oc_tripwire.halt_in_force()"]

        subgraph Phase1["Phase 1: Keeper health (runs and sends first)"]
            KRead["unit_state('oc-engine.service') + keeper_reading(patience=5s)"]
            KJudge["judge(now, unit, reading, halt, memory)"]
            KAdv["advance(now, verdict, memory)"]
            KSend["send(alarm_text / recovery_text) -> _settle()"]
            KRead --> KJudge --> KAdv --> KSend
        end

        subgraph Phase2["Phase 2: 43 Background JOBS (runs after keeper word is out)"]
            JRead["job_readings(known): 27 systemd-backed jobs + 16 answer rows"]
            TS["repair_tailscale: pause, reread, repair a down service or missing Serve entry, verify; journal every action"]
            JJudge["judge_jobs() -> _job_verdict() per Job"]
            Tab["replace_workspace_tab() once per episode if workflowy-tab requests launch"]
            Native["start_native_checks(): one detached oc-native-check-‹runtime›-‹sha12› unit per unchecked runtime"]
            JTell["_tell_jobs(): advance() per job -> _within_cap(MANAGER_CAP=1500) -> send() -> _settle()"]
            JRead --> TS --> JJudge --> Tab --> Native --> JTell
        end

        Save["remember(new) atomic write to engine-check.json (skipped on --dry-run)"]
        Lock --> Recall --> Halt --> Phase1 --> Phase2 --> Save
    end

    subgraph Delivery["Primary Manager delivery through durable Mail (section 5)"]
        MailSend["Mail.send(sender=engine, recipient=role:primary) + Room.holder('primary') -> Mail.launch_worker(runtime)"]
        KSend --> MailSend
        JTell --> MailSend
    end

    subgraph StatusAndDaily["Status readback and daily frontier pass"]
        Status["oc.sh engine status --json (engine-status/1 + source_mode): keeper heartbeat + /proc cmdline source + engine-check.json + last daily run"]
        DailyTimer["oc-engine-daily.timer (11:30 UTC) -> oc_engine.daily()"]
        DailyBrief["daily_brief() [incl. landed-vs-live unit/pinned-copy/daemon/policy-expiry drift] + agents/memory/engine-daily.md -> memory.seats.start_seat (Opus xhigh)"]
        DailyOut["report.md + docs-only commits + oc.sh steer --manager --asks (inbox batch)"]
        Save -.-> Status
        Save -.-> DailyBrief
        DailyTimer --> DailyBrief --> DailyOut
    end
```

## 2. `_job_verdict` decision path for systemd-backed `JOBS` (27 rows)

`_job_verdict` separates three distinct `installed` cases on systemd-backed `JOBS`:
- **Positive absence (`installed is False`, `LoadState=not-found`)** on either the timer or the service enters sustained trouble (`watching` for `STALE_AFTER` = 5 m, then `kind='uninstalled'`), raising `BACKGROUND JOB UNINSTALLED` once via `_tell_jobs` and recovering via `BACKGROUND JOB BACK` once installed and active (`timer active since` if no run has completed yet, or `its last good run`).
- **Omitted partial reading (`installed is None`)** — partial-world test fixtures only (`unit_state` always returns a boolean `installed` when `error` is absent) — returns silent `off` (`not read at this look`).
- **Installed and deliberately disabled (`installed is True`, `active != 'active'`, `enabled not in ENABLED`)** returns silent `off` (`switched off (...)`), preserving any already-open outage in `advance()` without falsely announcing recovery.

Scheduled jobs normally use `<name>.timer`; `Job.timer` lets a row name an explicit timer unit when needed (for example `wsl-backup-library` names its own `wsl-backup-library.timer`, so both its timer and service are checked independently like any other scheduled timer). An inactive disabled timer is quiet; missing either the service or timer still raises `UNINSTALLED`. Failure, recovery, calm and daily lateness use the same scheduled-job rules below.

```mermaid
flowchart TB
    Start["_job_verdict(now, job, seen, halt, memory) for systemd Job"]
    H{"halt in force?"}
    Start --> H
    H -- "yes" --> Halted["state='halted', kind=None (quiet; carries prior timers)"]
    H -- "no" --> ErrCheck["error = switch.error or service.error or runs.error"]

    Missing{"not error and any checked unit has installed is False?"}
    ErrCheck --> Missing
    Missing -- "yes, < STALE_AFTER (5m)" --> WatchUninst["state='watching', kind=None (uninstalled grace)"]
    Missing -- "yes, >= STALE_AFTER (5m)" --> AlarmUninst["state='uninstalled', kind='uninstalled' -> advance() alarm once; clears on ok"]

    Omit{"not error and switch.get('installed') is None?"}
    Missing -- "no" --> Omit
    Omit -- "yes (omitted partial-world test dict)" --> OffOmit["state='off', reason='not read at this look', kind=None (SILENT)"]

    SwOff{"not error and active != 'active' and enabled not in ENABLED?"}
    Omit -- "no" --> SwOff
    SwOff -- "yes (installed, disabled / masked / static)" --> OffDis["state='off', reason='switched off (...)', kind=None (SILENT; preserves open outage)"]

    Fault{"error or active != 'active' or continuous service restarted?"}
    SwOff -- "no" --> Fault
    Fault -- "yes, < STALE_AFTER (5m)" --> Watch1["state='watching', kind=None"]
    Fault -- "yes, >= STALE_AFTER (5m)" --> Alarm1["kind='unreadable' | 'stopped' | 'down' -> advance() alarm"]

    Cont{"continuous service (job.every is None)?"}
    Fault -- "no" --> Cont
    Cont -- "yes" --> OkSvc["state='ok' (running since active timestamp -> closes open outage / recovery)"]

    TimerRuns["Own or declared timer active: journalctl job_runs() for this service (unit_last_run() fallback) + optional export_positions()"]
    Cont -- "no (timer)" --> TimerRuns
    TimerCheck{"failing (15m, >=2 runs if <=1h else 1) or late/hung (every + max(every/4, 1h)) or stuck (1h)?"}
    TimerRuns --> TimerCheck
    TimerCheck -- "yes" --> Alarm2["kind='failing' | 'hung' | 'late' | 'stuck' -> advance() alarm"]
    TimerCheck -- "no, recent failure within CALM_AFTER (15m)" --> Watch2["state='watching', kind=None"]
    TimerCheck -- "no" --> OkTmr["state='ok' (last good run or no run yet -> closes open outage / recovery)"]
```

## 3. `JOBS` inventory (43 rows in `scripts/oc_engine.py`)

| Category | Count | Units in `JOBS` | Probe / verdict path |
|---|---:|---|---|
| System systemd timers | 17 | `oc-export` (`bookmark=True`), `oc-vitals`, `oc-history-capture`, `oc-census`, `oc-history-sweep`, `oc-mem-ingest`, `oc-mem-claims`, `wsl-backup-15m`, `wsl-backup-1h`, `wsl-backup-6h`, `wsl-backup-daily`, `wsl-backup-library` (`timer="wsl-backup-library.timer"`), `wsl-backup-weekly`, `oc-archive-daily`, `oc-engine-daily`, `oc-optimizer`, `oc-desk-sweep` (`oc.sh desk sweep`) | `unit_state` (service + timer), `job_runs` (with `unit_last_run` fallback), `export_positions` for `oc-export` |
| System systemd services | 3 | `oc-tripwire`, `oc-memory-cap-watch`, `cloudflared` (vendor) | `unit_state` (service active + `NRestarts`) |
| User systemd timers | 6 | `usage-db-sample`, `usage-db-build`, `usage-db-backup`, `oc-strands`, `oc-upgrade-watch`, `oc-base-warm` *(unported `user=True` row at `scripts/oc_engine.py:441` — see Staging Before note below)* | `unit_state(user=True)` (`XDG_RUNTIME_DIR`), `job_runs(user=True)` |
| User systemd services | 1 | `oc-phone-links` | `unit_state(user=True)` |
| Real-answer watchdogs (`WATCHDOG_ANSWERS`) | 7 | `opencode`, `claude-host`, `claude-host-health`, `nexus-daemon`, `workflowy-tab`, `native-surface`, `mail-health` | `answer()` within `REAL_ANSWER_WAIT` (5 s), `FAILING_AFTER`/`CALM_AFTER` (15 m); `claude-host` and `claude-host-health` share one call (`claude-host-health` judges latency; `claude-host` judges `leaks = max(0, processes - live) + overdue + ineligible_overdue` with top 1–2 `collection_refusal` reasons); `workflowy-tab` triggers one `replace_workspace_tab()` per episode; `native-surface` tells any item at once and triggers one `start_native_checks()` per unchecked runtime; `mail-health` reads `Room.mail_health()` in one snapshot beside each mail unit's `systemctl is-failed` (§5) |
| Engine answer rows (not `WATCHDOG_ANSWERS`) | 1 | `desk-health` | `answer()` → `desk_health_reading()`: silent `off` until the exact `(1, "live")` Desk protocol; then `Room.mail_health(sender='desk', kinds=('ruling', 'notice'), overdue_pending_s=600.0)` in one snapshot — zero raw `msg_messages` SQL in `oc_engine.py`, falling back to `desk_rulings.delivery_state` only while `mail_health` reports `available: False` (a pre-mailbox store) — and every `abandoned` run (no legacy filter on runs: the runs the cutover imported as `abandoned` count too) beside the sweep heartbeat; the shared reader alarms `overdue_pending` and non-sealed `returned` and reports the informational counts (§5); once the store records an `archive_commit`, read-only `git ls-tree -z --name-only HEAD` under `nexus_data` (5 s timeout) flags the retired `memory/rulings` / `memory/desk-modes.yaml` paths; `STALE_AFTER` (5 m) before an alarm |
| Connection-only ports | 2 | `payload-proxy` (`127.0.0.1:4097`), `manager-app` (`127.0.0.1:9911`) | TCP connect (`ANSWER_WAIT` 3 s), `STALE_AFTER` (5 m) |
| Windows task files (`file:`) | 2 | `oc-tripwire-e`, `wsl-backup-watchdog` | File mtime `<= 2 * every + 60s`, `STALE_AFTER` (5 m); missing parent dir returns silent `off` |
| Windows Tailscale and Serve | 4 | `tailscale`, `tailscale-443`, `tailscale-8501`, `tailscale-8505` | One `tailscale_read()` within `TAILSCALE_WAIT` (12 s): service, backend, health, online state, Serve config and parallel complete Windows HTTPS GETs (5 s each), plus loopback `/m`; independent five-minute outage/recovery episodes |

`check()` owns Tailscale recovery outside the read-only answer thread. After a failed reading, `repair_tailscale()`
pauses three seconds and rereads before acting. It restarts a non-running Windows service and reapplies only missing
Serve entries, then pauses and verifies; every attempt, result and verification goes to the existing check journal.
HTTP errors and health warnings alone do not reset a healthy service or restart the App/A100. Windows service-control
permission errors remain failures. The Mail send path tells the primary without Tailscale; its alarm names
the Cloudflare backup door `https://mgr.example-app.test/m`. This is conversation delivery, not an external phone push,
and an App outage can make both App doors unreadable. See `docs/REFERENCE.md`, *The engine check*.

`wsl-backup-daily.service` (`wsl-backup-daily.timer` at 05:15, 1-hour limit) runs the daily base and local Git set, while `wsl-backup-library.service` runs on its own independent `wsl-backup-library.timer` (05:35, 3-hour `TimeoutStartSec=10800`, waiting up to 3600 s on `run.lock`) with no `OnSuccess=` chaining. The minute check watches both timers and services independently; `oc.sh backup status` reads `receipts/health.json` and all six backup service states.

**`oc-base-warm` Staging Before (`d2/part2` `931c3d0f1`) vs Production Before (`origin/main` `8aeb5de55`):** on `origin/main` (`8aeb5de55`), `oc-base-warm` is a user timer (`systemctl --user`), matching `scripts/oc_engine.py:441`. On staging `931c3d0f1` (post-Unit-3 `3f` `199b4aded`), `scripts/oc_base_warm.py:50, 596–641` installs and disables `oc-base-warm.{service,timer}` as a **system** unit under `/etc/systemd/system/` (`Type=oneshot`, explicit `User=`/`HOME=`/`PATH=` from OS passwd + `native_surface.path_config()['base_posix_path']`, `ExecStart=/bin/bash "<stable_entry scripts/oc.sh>" base_warm tick`, systemd default oneshot start behavior with **no `TimeoutStartSec=` / no start deadline**; registered as `job:oc-base-warm` → `oc-base-warm.service` in `config/field_ownership.toml:50–54`). Unported `scripts/oc_engine.py:441` (`JOBS`, `user=True`) and `scripts/oc_tripwire.py:103` (`DEFAULT_TIMERS['user']`) still carry the legacy user-timer entry at `931c3d0f1` until their owning units update or replace them. Full committed Before warm diagram: [opc-return-loop.md](opc-return-loop.md); Store/Room readers: [opc-data-map.md](opc-data-map.md) (lines 989–1014, 1095–1119).

### `native-surface` row (`oc_native.reading()`)

The row reads `oc_native.reading()` once a look (`answer()`, within `REAL_ANSWER_WAIT`), which opens nothing and starts nothing; the look judges `items` and `unread` and tells the items through the engine check's own job tell (the same `Mail.send` path, §5). Three verdicts:

- **`ok`** — no item and no unread source. Ends the standing outage and sends one recovery: `🧬 RUNTIME COMPATIBILITY CLEARED: … (it was unreviewed).`
- **`watching`** — the reading is not a reading (raises, times out, or is not the six-key shape) or only `unread` sources are listed. Nothing new is told, and the standing outage (`trouble_since`) is held: an unread source is never read as clean.
- **`failing`, `kind = "unreviewed"`** — any item at all, told at the first look that sees it (no `FAILING_AFTER` wait). The alarm is the row's own block, through `_within_cap`: `🧬 RUNTIME COMPATIBILITY: <total> unreviewed item(s) on the native surface (since …)`, one `- <say>` line per item (20 items and 200 characters per `say` at most in the memory; `- and N more` beyond), then `Review: oc.sh native status · docs/native-surface.md`. The outage's `facts` carry `open` (sorted keys), the bounded `items`, `total` and `unread`, so `engine-check.json` stays small and NP8 holds (no environment value, ever).

**Retell and recovery.** `_settle()` records every open key an alarm handed over in `keys_told` (`{"keys": [...], "at": <epoch>}`); a key the alarm did not hand over tells at once, and the same items tell once more every 24 hours. A refused send stays owed and leaves `keys_told` untouched. When the last item closes the row is `ok` and one recovery goes out.

**Its one act.** For each `check` item whose `state` is `unchecked`, `check()` calls `start_native_checks()`: the runtime's wrapper (`stable_entry("scripts/claude_version.sh" | "scripts/agy_version.sh")`) runs as a detached transient user unit `oc-native-check-‹runtime›-‹sha12›`, with `timeout 600` in front and `check` as its verb (never `agy` itself, never a model). A start that succeeds is recorded for that `sha12` at both `memory["jobs"]["native-surface"]["check_started"]` and the top-level `memory["native-surface"]["check_started"]` in `engine-check.json` (`oc_native.py` reads the latter without importing `oc_engine`); a start that raises records nothing, is said in the row's reason, and is retried at the next look. `running`, `failed_to_run` and an `unchecked` item whose `sha12` is already recorded all start nothing.

### `claude-host` leak verdict (`answer()` + `_job_verdict()`)

`job_readings()` queries the Claude host once per minute (`ask_live(..., fields="record")` plus `claude_processes()`). `claude-host-health` judges only whether that answer arrived within `REAL_ANSWER_WAIT` (5 s); `claude-host` judges leaks on the same answer, folding settled unblocked collector-ineligible sessions into the existing leak count instead of opening a second threshold or exemption list (any session meant to be kept is marked a settlement blocker at its source):

```mermaid
flowchart LR
    Inv["One paged ask_live() + claude_processes(): validate cadence, eligibility, age, threshold, check flag"]
    Inv --> Split{"row.collection_eligible"}
    Inv -- "missing / unreadable field" --> Hold["watching: count unreadable (holds standing episode)"]
    Split -- "True" --> PastE{"settled_age >= threshold + cadence, not checking, no settlement_blockers(require_native=True)"}
    Split -- "False (ineligible += 1)" --> PastI{"settled_age >= threshold + cadence, not checking, no settlement_blockers(require_native=True)"}
    PastE -- "yes" --> Ov["overdue += 1"]
    PastI -- "yes" --> InOv["ineligible_overdue += 1; count top 1-2 collection_refusal reasons"]
    PastE -- "no" --> Keep["not a leak (within grace, active, or blocked)"]
    PastI -- "no" --> Keep
    Ov --> Leaks["leaks = max(0, processes - live) + overdue + ineligible_overdue (expose ineligible, ineligible_overdue and top refusals)"]
    InOv --> Leaks
    Leaks --> Alarm["existing alarm path: CLAUDE_PROCESS_EXCESS (20), FAILING_AFTER/CALM_AFTER (15m), 3-look climb, retelling at +20"]
```

## 4. Install and off/uninstall paths across `JOBS`

The systemd-backed units use two off mechanisms:
- **Disable in place (unit files remain installed; `LoadState=loaded`, `UnitFileState=disabled`):** `oc.sh export timer --off` (`scripts/oc_export.py`), `oc.sh mem timers --off` (`scripts/memory/units.py`), `oc.sh base_warm off` (`scripts/oc_base_warm.py:606–608`; runs `systemctl disable --now oc-base-warm.timer` on the **system** unit at `d2/part2` `931c3d0f1` — vs `systemctl --user` on `origin/main` `8aeb5de55` — leaving `warm_bases` rows untouched). Stays silent `off`.
- **Delete unit files (`LoadState=not-found`, raises `UNINSTALLED` after 5 m while listed in `JOBS`):** `oc.sh vitals --uninstall` (`scripts/oc_vitals.py`), `oc.sh upgrade_watch --uninstall` (`scripts/oc_upgrade_watch.py`), `oc.sh usage_db timers --uninstall` (`scripts/oc_usage_db.py`). A permanent removal drops its `JOBS` row; a temporary pause disables in place.
- **Installers with no uninstall verb:** `oc.sh engine install` (`scripts/oc_engine.py`), `oc.sh backup units --install`, `oc.sh history install-capture` (`scripts/history_capture_units.py`: `oc-history-capture`, `oc-history-sweep`, `oc-census`), `oc.sh archive_schedule --install`, `oc.sh optimizer install`, `oc.sh tripwire install`, `oc.sh memory_cap --install`, `oc.sh strands --install`, `scripts/phone_links_server.py --install-unit`.

### Engine unit set, install and halt coverage (W2-C)

`oc.sh engine install` writes **every** Engine template from `scripts/systemd/` — `oc-engine.service`, `oc-engine-check.{service,timer}`, `oc-engine-daily.{service,timer}`, `oc-desk-sweep.{service,timer}` and the three on-demand `oc-mail-{claude,opencode,antigravity}.service` — all `chmod 0644`; before it writes one it runs the read-only `sudo -n -l` preflight for the three literal worker starts and never writes `/etc/sudoers.d` (the rule is installed once per machine by root bootstrap; `docs/install.md` step 11). It enables the keeper at boot and enables and starts the check, daily and **`oc-desk-sweep.timer`**, while the three `oc-mail-*.service` templates stay **installed but never enabled or started**: each mail send starts one through the root-bootstrapped `92-oc-mail-workers` rule, and each carries `ConditionPathExists=!/var/lib/oc-tripwire/halt.lock`. The unit list is `oc_engine.UNITS`; `oc_tripwire.DEFAULT_TIMERS['system']` covers `oc-engine`, `oc-desk-sweep` and `oc-mail-{claude,opencode,antigravity}`, so a sentinel halt pauses and freezes all of them, writes the halt lock and runtime-masks the three mail workers (§5) without any private halt path: **zero** production file under `scripts/engine/` (including `desk/sweep.py` and `msg/worker.py`) imports `oc_tripwire` or reads `/etc/oc-tripwire`, and the static guard in `test_engine_guards.py` fails if either reappears. `oc-engine.service` also carries `RestartPreventExitStatus=75`: when the keeper meets a breaking-epoch `StaleBuildError` it closes its store and exits `75`, so systemd never restarts a stale build into an out-of-order loop; CLIs exit `75` through the CLI-only `scripts/_oc_cli_run.py`, and the Apps answer HTTP `503` (§5, [stores](opc-stores.md)).

## 5. Engine-down alarms, mail workers and the two halt layers

The check must reach the primary while the keeper is stopped, so it delivers through the mailbox rather than a side channel or the keeper's Door. Each owed alarm or recovery is one `Mail.send` row (`sender=engine`, `recipient=role:primary`), followed by one immediate worker kick: `Room.holder('primary')` resolves the holder behind `role:primary`, and, when a live primary holder exists, `Mail.launch_worker(runtime)` starts that runtime's on-demand `oc-mail-*.service` at once. `MailWorker` claims and settles the row in `engine.sqlite3`, and `Door.send_prepared` remains the sole native send.

```mermaid
flowchart LR
    K["oc-engine.service (Keeper · system)<br/>Mail.step Phase 5"] -->|"Mail.launch_worker(rt)"| SUDO["sudo -n systemctl start --no-block<br/>(root-bootstrapped 92-oc-mail-workers: 3 literal units;<br/>engine install preflight sudo -n -l;<br/>live default ALWAYS even w/o INVOCATION_ID;<br/>fail-closed systemctl_refused; 0 --user/Popen)"]
    CHK["oc-engine-check.timer (system · outside keeper)<br/>check(): _reconcile_pending AHEAD of BOTH judge() &amp; judge_jobs()<br/>oc_engine.send() + per-job _tell_jobs + pure advance() + JOBS['mail-health']"] -->|"1. Direct Mail.send (sender=engine, recipient=role:primary,<br/>monotonic key=engine-alarm/recovery:scope:opened_ms:seq)<br/>outage/recovery['pending'] + 60s re-kick + seq++ on again/returned (0 dupes)"| DB[("engine.sqlite3<br/>msg_messages + msg_attempts")]
    CHK -->|"2. Room.holder('primary') -> Mail.launch_worker(rt)<br/>(matches role:primary; works while oc-engine stopped; 0 native fallback)"| SUDO
    CHK -->|"mail-health: Room.mail_health()<br/>+ desk-health: same oracle (sender=desk)<br/>(alarms overdue_pending/returned/stuck_sending;<br/>informs waiting_no_holder/sealed_returned/durable uncertain)"| DB
    SUDO --> MW["oc-mail-{claude,opencode,antigravity}.service<br/>(system Type=oneshot · ProtectSystem=full<br/>ConditionPathExists=!/var/lib/oc-tripwire/halt.lock -> exit 0, 0 runs)"]
    MW <-->|"claim &amp; settle"| DB
    MW -->|"Door.send_prepared (SOLE native send)"| PM["Primary Manager (role:primary)"]
    TW["oc-tripwire.service (root)<br/>zero /etc/oc-tripwire reads in scripts/engine/"] -. "1. write halt.lock if not cfg.drill (Layer 2)<br/>2. freeze active + mask --runtime if not dry_run (Layer 1 -> non-zero)<br/>(resume: unmask --runtime + unlink if not cfg.drill)" .-> K & MW
```

### One delivery oracle for `mail-health` and `desk-health`

Both rows delegate to `Room.mail_health`; `oc_engine.desk_health_reading` holds no raw `msg_messages` SQL (the C23
static guard in `scripts/test_engine_guards.py` fails if it returns), and a recipient resolved once is cached for its
`(recipient, program)` pair.

```mermaid
flowchart LR
    MH["oc.sh engine check<br/>mail-health (15m)"] --> RMH["Room.mail_health<br/>COALESCE(not_before, created_at)<br/>cache key (recipient, program)"]
    DH["oc.sh engine check<br/>desk-health (10m, sender='desk')"] --> RMH
    RMH -->|"live / not_live / unheld role:*"| RED["overdue_pending (ALARM)"]
    RMH -->|"program:* NO_ROW"| INFO["waiting_no_holder_count (INFO)"]
    RMH -->|"returned (why != program_sealed)"| RET["returned (desk-health ALARM)"]
    RMH -->|"why == program_sealed"| SRET["sealed_returned_count (INFO)"]
    RMH -->|"coverage unknown"| UNK["unknown_coverage (FAIL CLOSED)"]
```

- **Reconcile, then judge.** `_reconcile_pending()` runs ahead of both `judge()` and `judge_jobs()`; `advance()` is pure (state and pending only, never a send). A row left `pending` is re-kicked after 60 s instead of being committed again.
- **Monotonic keys, symmetric pending.** An alarm key is `engine-alarm:‹scope›:‹opened_ms›:‹seq›`; a recovery's says `engine-recovery`. `seq` increments only on an `again` alarm or a returned row, so retries and re-kicks reuse the same key (0 duplicates), and the outage and its recovery carry `pending` alike.
- **Each job tells its own.** The keeper's alarm and every `JOBS` row's alarm or recovery is its own `Mail.send` row and its own kick, so one job's retry never holds another's word.
- **The worker path is fail-closed.** The live default always starts the system unit with `sudo -n /usr/bin/systemctl start --no-block`, with or without `INVOCATION_ID`; a refusal is `systemctl_refused` and stays owed, never `systemd-run --user` or a `Popen`. Only an explicit isolated test store may spawn a detached worker.
- **`mail-health` and `desk-health` read one oracle.** Both rows call `Room.mail_health` (`mail-health` beside each mail unit's `systemctl is-failed`, `desk-health` beside the Desk sweep heartbeat): `mail-health` with no sender filter, `desk-health` with `sender='desk'`, `kinds=('ruling', 'notice')` and `overdue_pending_s=600.0`. The snapshot uses `COALESCE(not_before, created_at)`, `legacy = 0`, one cache key per `(recipient, program)`, and separates what alarms from what only informs: `overdue_pending` alarms for a live holder, a `not_live` open tenure, or an unheld/dead `role:*`, while `waiting_no_holder_count` narrows strictly to `program:*`/`conductor:*` `NO_ROW`; non-sealed `returned` alarms and `sealed_returned_count` informs; `durable_uncertain_count` and `active_work_count` never alarm. A stuck `sending` attempt, an overdue scheduled `uncertain` probe and a failed worker unit still alarm, and an unreadable mailbox is `unknown_coverage`, never healthy. A durable uncertainty with `next_look_at IS NULL` (or still in the future) is informational and never an alarm.
- **Two halt layers, one drill guard.** A real halt writes `/var/lib/oc-tripwire/halt.lock` before it freezes or pauses anything (Layer 2: `ConditionPathExists=!` makes a start exit 0 with zero `ExecStart` runs, also after a reboot clears the runtime masks) and runtime-masks the three mail workers (Layer 1: a start exits non-zero while the mask stands). Resume unmasks them and unlinks the lock before thawing. Every lock write and mask is guarded by `not cfg.drill`, so `oc.sh tripwire drill` creates neither, and `scripts/engine/` reads no `/etc/oc-tripwire` state.

## 6. Activation-drift boundaries

- **Per-minute check (`oc-engine-check.timer`, deterministic systemd state only):** detects any systemd-backed `JOBS` row whose `.timer` or `.service` reads `LoadState=not-found` within `STALE_AFTER` (5 m) with zero Git reads per minute.
- **Daily pass (`oc-engine-daily.timer`, frontier-model seat launched via `daily_brief()`):** inspects what systemd state cannot show — drifted installed unit templates vs `scripts/systemd/`, root-installed pinned copies (`oc-tripwire`, `oc-memory-cap`), startup-pinned resident daemons (gated by `git log <C>..origin/main -- <component paths>` and cross-checked against `oc.sh starred` `Owed`), and expired dated policy exceptions (`SEAT LADDERS`, `CAST`, Field Notes, starred `Owed`). Because `daily()` launches a model seat on a daily schedule (subject to skip/halt/start-failure behavior), it is a recurring inspection rather than a deterministic proof; live handoff authority remains on `#prog-card` `Owed` (`oc.sh card --owed`, plus `oc.sh steer --manager --asks` when immediate).

## 7. Versioned health envelopes and witnessed process identity

The health surfaces are **additive and versioned**: each JSON envelope names its schema beside
every existing key, and no caller's keys, exit codes or text output change.

| Surface | Envelope | Additive fields | Existing contract |
|---|---|---|---|
| `oc.sh engine status --json` | `"schema": "engine-status/1"` | `source_mode` = `"published"` / `"checkout_local"` / `"unknown"` (the heartbeat identity's mode; anything else reads `unknown`) | `heartbeat`, `source`, `fresh`, `store_error`, `unit`, `check`, `daily`; exit `2` when the keeper heartbeat is stale or unreadable |
| `oc.sh engine check --json` | `"schema": "engine-check/1"` | the schema key itself | `state`, `reason`, `told`, `sent`, `owed`, `memory` |
| `oc.sh managers --json` | `"schema": "managers-status/1"` | the schema key itself | the fifteen public keys (`current`, `sessions`, `programs_ask`, `watch`, `allocator`, `inbox_agent`, `standing`, `claude_logins`, `caller`, `may_steer`, `notes`, `archive`, `workflowy_size`, `stores`, `reaping`); exit `1` when the primary is unknown |

`oc_engine.process_cpu` takes its **process identity from the shared witness** rather than
re-parsing `/proc/<pid>/stat` and `boot_id` itself: `proc_witness(pid)` supplies `pid`, `state`,
`start_ticks` and `boot_id`, and a saved identity is accepted only when
`witness_matches(saved)` is `True`. An interval percentage is therefore computed only from the
previous minute's *same* process; a replaced, exited or unreadable process (including a zombie
and a `comm` carrying spaces or parentheses) reads unavailable and never becomes an alarm.

## 8. The loop and what supervises it (at `28dab6a91`)

What the sections above watch from outside: the keeper's own loop, the one row it writes about itself, and the four things that act on it. Each acts on a different fact. None is a watchdog in systemd's sense at the pin: no unit carries `WatchdogSec`, and nothing under `scripts/` calls `sd_notify`.

```mermaid
flowchart TD
    Unit["oc-engine.service · system unit (scripts/systemd/oc-engine.service)<br/>Type=simple · ExecStart=bash oc.sh engine run<br/>Restart=always · RestartSec=10 · RestartPreventExitStatus=75 · Nice=5 · ProtectSystem=full"]
    Run["oc.sh engine run -> oc_engine._main<br/>Store.open() · SourceKeeper(store, identity_from_file)<br/>capture.arm(): answers SIGUSR2 with every thread's stack; armed before the first pass"]
    Loop["Keeper.run: pass after pass<br/>sleep(5 s minus the pass's own time) (PASS_SECONDS)<br/>StaleBuildError: close the store, exit 75, systemd does not restart it"]
    Pass["Keeper.run_pass: one pass, its steps in order<br/>table · intents · meta · mirror · holds · closes · switchboard · boom<br/>recovery (when due) · seats · mail · alloc · docket · housekeeping (when due)<br/>every Workflowy and Claude-host call under one PassDeadline (25 s a call, 60 s a pass)"]
    Beat[("engine.sqlite3 · engine_heartbeat, one row (id=1)<br/>pass · started_at · ended_at · pid · steps (JSON) · errors (JSON)")]
    Start["Keeper._beat as the pass starts: ended_at NULL,<br/>the last pass's errors said again"]
    End["Keeper._beat as the pass ends: the pass's steps and errors<br/>(workflowy · claude host · delivery table · each step that raised)"]
    Systemd["systemd: restarts the keeper only when its process EXITS<br/>(10 s later; NRestarts counts them)"]
    Check["oc-engine-check.timer, every minute -> oc.sh engine check<br/>unit_state() from systemctl show · keeper_reading() from the row (Store.open, health.keeper) · _halt()<br/>judge(): silent when no pass for 5 min (STALE_AFTER) -> stopped · unreadable · restarting · frozen · hung<br/>or passing with: table · workflowy (15 min) · step"]
    Alarm["advance() + send(): one Mail row to role:primary per outage, one on recovery<br/>sudo -n systemctl start --no-block oc-mail-‹runtime›.service; receipt read back for 10 s<br/>memory: engine-check.json"]
    Restart["oc.sh engine restart, by hand: capture_keeper (the heartbeat's pid and systemd's MainPID, verified from /proc)<br/>then sudo -n systemctl restart oc-engine; waits up to 15 s for the new keeper's source"]
    Halt["The tripwire's halt: pause_timers lists oc-engine (DEFAULT_TIMERS['system'])<br/>and freezes the unit; judge() reads FreezerState=frozen with a halt standing"]

    Unit --> Run --> Loop --> Pass
    Pass --> Start --> Beat
    Pass --> End --> Beat
    Loop -. "the process exits" .-> Systemd -. "a new process" .-> Run
    Beat --> Check
    Systemd --> Check
    Halt -.-> Check
    Check --> Alarm
    Restart -.-> Systemd
```

**The loop (`scripts/engine/keeper.py`).** `oc.sh engine run` opens the store, builds one `Keeper` carrying the source identity it started from (`SourceKeeper` puts it on every heartbeat as `steps.source`), arms the capture, and calls `Keeper.run`. `run` calls `run_pass`, prints a line only when a step did something or raised, sleeps the rest of five seconds, and repeats; `--passes N` stops after N passes. A `StaleBuildError` (the store's breaking floor, raised by a newer build) ends the loop with exit 75, the one exit status `RestartPreventExitStatus` keeps systemd from restarting. A pass is serial: `_step` wraps each step and records what it did or the error it raised; the Workflowy and Claude-host calls share one `PassDeadline` (25 s per call, 60 s per pass), and when it is spent the rest of the pass runs without Workflowy and `errors["workflowy"]` says why. The heartbeat row is written twice a pass by the keeper itself and by nothing else: `started_at` with `ended_at` NULL as the pass starts, `ended_at` when it ends.

**What acts on the loop, each on its own fact:**

| Actor | The fact it reads | Its act | What it does not do |
|---|---|---|---|
| `systemd` (`oc-engine.service`) | the keeper process's exit | starts it again 10 s later (`Restart=always`), except on exit 75 | nothing for a process that stays alive but stops passing |
| `oc_engine.check` (the minute check, §1) | `unit_state()` (systemd's own unit record), the heartbeat row the keeper wrote, the tripwire's halt | tells `role:primary` once per outage and once at recovery (§5) | never restarts, stops or thaws `oc-engine`; never writes the store (its memory is `engine-check.json` beside it) |
| `oc.sh engine restart` | the heartbeat's `pid` and systemd's `MainPID`, each verified from `/proc` | a capture first (`engine.capture.take`), then `sudo -n systemctl restart oc-engine`, then the new keeper's source read back for up to 15 s when started from a published snapshot | nothing runs it by itself at the pin: a person or the Manager does |
| the tripwire (`opc-tripwire`) | its own halt | pauses the unit and freezes it while the halt stands | the check reads a frozen unit with a halt standing as `halted` and stays quiet |

**How silence is decided.** `judge` counts from the later of the newest pass it has seen (the row's `at`, the greater of `started_at` and `ended_at`) and the unit's last start. Past `STALE_AFTER` (5 min, `scripts/engine/seats/health.py`) the keeper is silent, and `diagnose` names why from systemd's record and the store: stopped (not installed, inactive, failed) · unreadable (the store cannot be opened in 5 s) · restarting (`NRestarts` grew since the last look, or `SubState=auto-restart`) · frozen (`FreezerState`) · hung (the rest). A keeper that passes can still be told on when its row says it cannot read its delivery table, that no pass has reached Workflowy for 15 minutes, or that one step raised at one look and still raises two passes later. The rule is a time threshold over a row the keeper writes about itself: a pass blocked inside a step leaves `ended_at` NULL, and five minutes later the primary Manager is told.

**Readback.** `oc.sh engine status [--json]` prints the row's pass, times, steps and errors, the source line (the heartbeat's commit against `/proc/‹MainPID›/cmdline` through `commit_from_cmdline`), the unit's state, the check's last look and the daily pass's; it exits 2 when the newest beat is older than five minutes.
