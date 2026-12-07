# Engine minute check, background-job watch, and daily pass

**Beacon tags:** `opc-engine` (13 curated symbols in `scripts/oc_engine.py`), `opc-runtime-code` (`docs/architecture/opc-runtime-code.md`), and `opc-basic` (`scripts/oc_card.py`, `scripts/program_cards.py`, `scripts/oc_starred.py`).

**Scope:** Current ground truth (Before state) of how `scripts/oc_engine.py` monitors the Engine Room keeper and all 34 background jobs (`JOBS`), how alarms reach the primary Manager, how `oc-engine-daily.timer` runs the daily frontier pass, and where unit-installation, pinned-copy, and startup-pinned runtime drift currently fall between checks.

For how published `origin/main` code reaches scripts, timers, startup-pinned daemons, and commit-addressed root installs (`/usr/local/lib/oc-tripwire/commits/<C>`, `/usr/local/lib/oc-memory-cap/commits/<C>`), see `docs/architecture/opc-runtime-code.md`. For program cards and `Owed` lines (`oc.sh card`, `oc.sh starred`), see `docs/program-cards.md`.

## 1. Two-phase minute check and daily pass

Every minute, `oc-engine-check.timer` runs `oc.sh engine check` as a fresh process from published `origin/main` (`published_source.stable_entry`). Under `_alone()` (`engine-check.json.lock`), Phase 1 judges and tells the keeper first so no job probe can block a keeper alarm; Phase 2 then probes all 34 `JOBS` rows, updates `engine-check.json`, and sends at most one combined at-once notice to the primary Manager via `oc_steer.run_manager` (`ENGINE_CHECK` label, bypassing the inbox batch).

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

        subgraph Phase2["Phase 2: 34 Background JOBS (runs after keeper word is out)"]
            JRead["job_readings(known): 25 systemd units + 9 answers probes"]
            JJudge["judge_jobs() -> _job_verdict() per Job"]
            Tab["replace_workspace_tab() once per episode if workflowy-tab requests launch"]
            JTell["_tell_jobs(): advance() per job -> _within_cap(MANAGER_CAP=1500) -> send() -> _settle()"]
            JRead --> JJudge --> Tab --> JTell
        end

        Save["remember(new) atomic write to engine-check.json (skipped on --dry-run)"]
        Lock --> Recall --> Halt --> Phase1 --> Phase2 --> Save
    end

    subgraph Delivery["Primary Manager direct delivery (outside keeper Door)"]
        Steer["oc_managers.manager_state(env={}) + local_duty() -> oc_steer.run_manager(ENGINE_CHECK)"]
        KSend --> Steer
        JTell --> Steer
    end

    subgraph StatusAndDaily["Status readback and daily frontier pass"]
        Status["oc.sh engine status: keeper heartbeat + /proc cmdline source + engine-check.json + last daily run"]
        DailyTimer["oc-engine-daily.timer (11:30 UTC) -> oc_engine.daily()"]
        DailyBrief["daily_brief() + agents/memory/engine-daily.md -> memory.seats.start_seat (Opus xhigh)"]
        DailyOut["report.md + docs-only commits + oc.sh steer --manager --asks (inbox batch)"]
        Save -.-> Status
        Save -.-> DailyBrief
        DailyTimer --> DailyBrief --> DailyOut
    end
```

## 2. Current `_job_verdict` decision path for systemd-backed `JOBS` (25 rows)

Today, `_job_verdict` evaluates `switch = timer if job.every else service` (`unit_state` via `systemctl [--user] show --timestamp=unix`). Both an **uninstalled unit** (`LoadState=not-found`, `installed=False`) and a **deliberately switched-off unit** (`installed=True`, `active != "active"`, `enabled not in ENABLED`) return silent `off` with `kind=None`, so `advance` opens no outage and `_tell_jobs` sends nothing.

```mermaid
flowchart TB
    Start["_job_verdict(now, job, seen, halt, memory) for systemd Job"]
    H{"halt in force?"}
    Start --> H
    H -- "yes" --> Halted["state='halted', kind=None (quiet; carries prior timers)"]
    H -- "no" --> ErrCheck["error = switch.error or service.error or runs.error"]

    Inst{"not error and not switch.get('installed')?"}
    ErrCheck --> Inst
    Inst -- "yes (LoadState=not-found or omitted dict)" --> OffUninst["state='off', reason='not installed here', kind=None (SILENT)"]

    SwOff{"not error and active != 'active' and enabled not in ENABLED?"}
    Inst -- "no" --> SwOff
    SwOff -- "yes (disabled / masked / static)" --> OffDis["state='off', reason='switched off (...)', kind=None (SILENT)"]

    Fault{"error or active != 'active' or continuous service restarted?"}
    SwOff -- "no" --> Fault
    Fault -- "yes, < STALE_AFTER (5m)" --> Watch1["state='watching', kind=None"]
    Fault -- "yes, >= STALE_AFTER (5m)" --> Alarm1["kind='unreadable' | 'stopped' | 'down' -> advance() alarm"]

    Cont{"continuous service (job.every is None)?"}
    Fault -- "no" --> Cont
    Cont -- "yes" --> OkSvc["state='ok' (running since active timestamp)"]

    TimerRuns["Timer active: journalctl job_runs() (fallback unit_last_run() when journal empty) + optional export_positions()"]
    Cont -- "no (timer)" --> TimerRuns
    TimerCheck{"failing (15m, >=2 runs if <=1h else 1) or late/hung (every + max(every/4, 1h)) or stuck (1h)?"}
    TimerRuns --> TimerCheck
    TimerCheck -- "yes" --> Alarm2["kind='failing' | 'hung' | 'late' | 'stuck' -> advance() alarm"]
    TimerCheck -- "no, recent failure within CALM_AFTER (15m)" --> Watch2["state='watching', kind=None"]
    TimerCheck -- "no" --> OkTmr["state='ok' (last good run; ends open outage -> recovery)"]
```

## 3. Current `JOBS` inventory (34 rows in `scripts/oc_engine.py`)

| Category | Count | Units in `JOBS` | Probe / verdict path |
|---|---:|---|---|
| System systemd timers | 15 | `oc-export` (`bookmark=True`), `oc-vitals`, `oc-history-capture`, `oc-census`, `oc-history-sweep`, `oc-mem-ingest`, `oc-mem-claims`, `wsl-backup-15m`, `wsl-backup-1h`, `wsl-backup-6h`, `wsl-backup-daily`, `wsl-backup-weekly`, `oc-archive-daily`, `oc-engine-daily`, `oc-optimizer` | `unit_state` (service + timer), `job_runs` (with `unit_last_run` fallback), `export_positions` for `oc-export` |
| System systemd services | 3 | `oc-tripwire`, `oc-memory-cap-watch`, `cloudflared` (vendor) | `unit_state` (service active + `NRestarts`) |
| User systemd timers | 6 | `usage-db-sample`, `usage-db-build`, `usage-db-backup`, `oc-strands`, `oc-upgrade-watch`, `oc-base-warm` | `unit_state(user=True)` (`XDG_RUNTIME_DIR`), `job_runs(user=True)` |
| User systemd services | 1 | `oc-phone-links` | `unit_state(user=True)` |
| Real-answer watchdogs (`WATCHDOG_ANSWERS`) | 5 | `opencode`, `claude-host`, `claude-host-health`, `nexus-daemon`, `workflowy-tab` | `answer()` within `REAL_ANSWER_WAIT` (5 s), `FAILING_AFTER`/`CALM_AFTER` (15 m); `claude-host` and `claude-host-health` share one call; `workflowy-tab` triggers one `replace_workspace_tab()` per episode |
| Connection-only ports | 2 | `payload-proxy` (`127.0.0.1:4097`), `manager-app` (`127.0.0.1:9911`) | TCP connect (`ANSWER_WAIT` 3 s), `STALE_AFTER` (5 m) |
| Windows task files (`file:`) | 2 | `oc-tripwire-e`, `wsl-backup-watchdog` | File mtime `<= 2 * every + 60s`, `STALE_AFTER` (5 m); missing parent dir returns silent `off` |

## 4. Install and off/uninstall paths across `JOBS`

The systemd-backed units use two distinct off mechanisms today:
- **Disable in place (unit files remain installed; `LoadState=loaded`, `UnitFileState=disabled`):** `oc.sh export timer --off` (`scripts/oc_export.py`), `oc.sh mem timers --off` (`scripts/memory/units.py`), `oc.sh base_warm off` (`scripts/oc_base_warm.py`).
- **Delete unit files (`LoadState=not-found`, indistinguishable from never installed):** `oc.sh vitals --uninstall` (`scripts/oc_vitals.py`), `oc.sh upgrade_watch --uninstall` (`scripts/oc_upgrade_watch.py`), `oc.sh usage_db timers --uninstall` (`scripts/oc_usage_db.py`).
- **Installers with no uninstall verb:** `oc.sh engine install` (`scripts/oc_engine.py`), `oc.sh backup units --install` + `oc.sh history install-capture` (`scripts/history_capture_units.py`: `oc-history-capture`, `oc-history-sweep`, `oc-census`), `oc.sh archive_schedule --install`, `oc.sh optimizer install`, `oc.sh tripwire install`, `oc.sh memory_cap --install`, `oc.sh strands --install`, `scripts/phone_links_server.py --install-unit`.

## 5. Current ground-truth gaps (Before state)

1. **Uninstalled unit conflated with switched-off:** In `_job_verdict` (`scripts/oc_engine.py`), `not switch.get("installed")` returns `said("off", "not installed here")`, identical in state and silence to a deliberately disabled unit. When a builder lands a new `JOBS` entry and unit template on `origin/main` without running its installer (barred from live acts), `oc-engine-check.timer` stays silent indefinitely.
2. **No systematic installed-unit, pinned-copy, or daemon-commit drift check:** The minute check inspects systemd state and liveness only (no Git reads, by design). `daily_brief()` inspects `[ap:813C0E]`, unit files, status commands, sentinels, and Git, but does not explicitly compare running resident commits (`/api/pane-quiet`, `claude_host.sh call health`, `oc-tripwire.service` `/usr/local/lib/oc-tripwire/commits/<C>`, `oc-memory-cap`, `opencode-companion.source/status`, `oc.sh engine status`, NEXUS `system.ping`) or rendered unit templates against published `origin/main`.
3. **Activation steps sit outside Manager-read surfaces:** Program cards (`scripts/oc_card.py`, `scripts/program_cards.py`) already support repeatable `--owed "Manager: …"` / `"Dan: …"` lines surfaced by `oc.sh starred` and Manager App cards, and Desk cards surface via `oc.sh desk cards --open`, but builder briefs, Conductor procedures, and quick-worker rules do not require recording landed-but-unactivated steps there or keeping superseded schedulers live until their replacement is installed.
