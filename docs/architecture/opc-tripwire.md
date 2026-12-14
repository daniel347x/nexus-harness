# Sentinel tripwire: detection, halt layers, selectors, resume and installed copies

**Beacon tag:** `opc-tripwire` (cross-tagged `opc-history` on `halt_in_force`, `opc-pty` on `plan_freeze`, `opc-runtime-code` on `install`).

**Drawn from:** committed source at `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (`scripts/oc_tripwire.py`, `scripts/oc_tripwire_drill.py`, `scripts/windows/oc_tripwire_watch.ps1`, plus callers `scripts/oc_history.py`, `scripts/oc_engine.py`, `scripts/oc_optimizer.py`, `scripts/oc_steer.py`, and `scripts/systemd/oc-mail-*.service`). This describes the current implementation as-is, faults, heuristics, private files and crash windows included; it proposes no fix or after-state.

**Scope:** how the root Linux inotify watcher and the Windows `E:` `FileSystemWatcher` detect sentinel loss, the exact ordering of `halt.lock`, `freeze()`, `state.json`, timer pausing, runtime mail-unit masking and the fire-and-forget `aftermath` thread (culprit scoring, Claude `host.list` / `running_turn` + OpenCode interrupts, Windows popup and `oc.sh steer --tripwire`), the `resume` path, external halt readers, and commit-addressed installation.

## 1. Detection, halt layers, aftermath and resume ordering

```mermaid
flowchart TB
    subgraph Detect["Two independent watchers (zero shared lock)"]
        WWin["Windows logon task: oc-tripwire-e<br/>C:\\ProgramData\\oc-tripwire\\oc_tripwire_watch.ps1 -Run<br/>Mutex Local\\oc-tripwire-hash · FileSystemWatcher on windows_folders<br/>(+OC-SENTINEL-DO-NOT-DELETE, parent, pending, config.json)<br/>60s per-path debounce · 300s heartbeat -> state.json (UTF-8 BOM)"]
        Fwd["Invoke-Trip -> wsl.exe -d distro -u root -e /usr/bin/python3 -I<br/>&lt;trip_script&gt; --config /etc/oc-tripwire/sentinels.toml trip --source windows<br/>(30s timeout; fallback Windows popup if WSL unreachable)"]
        Inbox[("/var/lib/oc-tripwire/trips/<br/>&lt;stamp&gt;-&lt;pid&gt;.json<br/>(also CLI oc.sh tripwire trip)")]
        WLin["Root system service: oc-tripwire.service (uid 0, Nice=-5, OOMScoreAdjust=-900)<br/>/usr/bin/python3 -I /usr/local/lib/oc-tripwire/commits/&lt;C&gt;/oc_tripwire.py watch<br/>flock /var/lib/oc-tripwire/watch.lock · libc inotify_init1<br/>watches folders, OC-SENTINEL-DO-NOT-DELETE, pending ancestors, config_dir, trips/"]
        WWin --> Fwd --> Inbox --> WLin
    end

    subgraph Trip["Watcher.trip() synchronous sequence (under self.lock; mode == 'halt')"]
        T1["1. Layer 2 gate FIRST (if not cfg.drill):<br/>write_atomic(/var/lib/oc-tripwire/halt.lock)"]
        T2["2. Layer 1 process freeze (freeze: up to 6 fixpoint passes):<br/>scan(/proc) -> plan_freeze() -> stop_exact(SIGSTOP)<br/>first_match(argv) for claude / opencode serve / services / exempt / passthrough;<br/>walkers: is_deleter(argv) + proc_links OR non-root dirfds, minus system_proc;<br/>read_proc(pid) start check then os.kill(pid, SIGSTOP) (no pidfd, no boot_id)"]
        T3["3. Save incident:<br/>incidents/&lt;iid&gt;.json + .md"]
        T4["4. Second halt file written AFTER freeze:<br/>write_atomic(&lt;state_dir&gt;/state.json = 'halted')"]
        T5["5. pause_timers(dry_run=cfg.drill):<br/>unit_states(is-active; missing lines -> 'unknown') -> stop active .timer,<br/>freeze active/activating/reloading .service (16 system + 3 user defaults),<br/>Layer 1: systemctl mask --runtime oc-mail-{claude,opencode,antigravity}.service"]
        T6["6. Save incident again (with timers)<br/>spawn fire-and-forget daemon thread: self.aftermath(incident)"]
        T1 --> T2 --> T3 --> T4 --> T5 --> T6
    end

    subgraph Aftermath["Watcher.aftermath() daemon thread (NOT retried across watcher crash/restart)"]
        A1["name_culprits(frozen, zone): heuristic score 1..4<br/>(4=deleter+zone, 3=deleter, 2=dirfds, 1=cwd_in_zone)<br/>reads /proc/&lt;pid&gt;/environ: CC_CONTEXT_EXECUTION_ID, OPENCODE_SESSION_ID (no AGY)"]
        A2["interrupt_turns():<br/>Claude: run_as_user _claude-interrupt -> host.list (up to 100 pages, ReaderUnavailable retry)<br/>-> running_turn(card predicates) -> parallel host.interrupt(cancel_queued=True)<br/>OpenCode: GET /api/session/active + POST /interrupt (cached service.json password)<br/>Neon/Antigravity: NO interrupt path"]
        A3["compose_messages() -> write_atomic(incidents/&lt;iid&gt;.manager.md)<br/>-> popup() detached powershell.exe WScript.Shell.Popup<br/>-> steer_manager(): run_as_user bash &lt;cfg.repo&gt;/scripts/oc.sh steer --manager --tripwire --asks (3060s)"]
        A4["except Exception -> append incident['errors']; save incident (once)"]
        A1 --> A2 --> A3 --> A4
    end

    subgraph Resume["oc.sh tripwire resume (re-execs sudo -n python3 -I)"]
        R1["1. read_json(state.json) [FAIL-OPEN -> {}]:<br/>if state != 'halted' or no record -> clear_halt_lock(), exit 0"]
        R2["2. alive check via read_proc(pid).start == f['start'] (unreadable /proc -> dead)<br/>gate: any culprit with score >= 3 alive -> exit 3 unless --kill-culprits or --force"]
        R3["3. --kill-culprits: walk frozen parents -> stop_exact(SIGKILL) on tree<br/>4. reversed(frozen): stop_exact(SIGCONT)"]
        R4["5. clear_halt_lock() unlinks /var/lib/oc-tripwire/halt.lock BEFORE restore/state write<br/>6. restore_timers(): unmask --runtime MAIL_UNITS -> thaw services -> start timers<br/>7. place() missing sentinels -> write_atomic(state.json = 'armed') + save incident"]
        R1 --> R2 --> R3 --> R4
    end

    WLin -->|"sentinel/folder gone or inbox note"| T1
    T6 -.->|"daemon thread"| A1
    T1 -.->|"ConditionPathExists=!"| MailUnits["oc-mail-{claude,opencode,antigravity}.service<br/>(exit 0, zero ExecStart runs while halt.lock exists)"]
    T4 -.->|"read_json (fail-open)"| Readers["halt_in_force() callers:<br/>oc_history.tripwire_halt · oc_engine._halt · oc_optimizer"]
```

### Who calls what, where each fact lives, and who decides each refusal

- **Two separate halted files and crash windows:**
  - `/var/lib/oc-tripwire/halt.lock` (`HALT_LOCK`, fixed path, written only when `cfg.mode == 'halt'` and `not cfg.drill`) is written **before** `freeze()` and unlinked **before** `restore_timers()` and `state.json = 'armed'`. Systemd reads it through `ConditionPathExists=!/var/lib/oc-tripwire/halt.lock` on `oc-mail-{claude,opencode,antigravity}.service`.
  - `<state_dir>/state.json` (default `/var/lib/oc-tripwire/state.json`, overridable via `$OC_TRIPWIRE_STATE` in `halt_in_force` and `state_dir` in TOML) is written **after** `freeze()` and updated to `'armed'` **after** `clear_halt_lock()` and `restore_timers()`.
  - A crash between `halt.lock` and `state.json` on halt — or between `clear_halt_lock()` and `state.json = 'armed'` on resume — leaves systemd mail units and `halt_in_force()`/`resume()` disagreeing on whether a halt stands.
- **Process selection (`plan_freeze`, `scripts/oc_tripwire.py:503–576`):**
  - Identifies session roots (`DEFAULT_SESSIONS`: `claude`, `opencode serve`), services (`claude_host.py`, `oc_payload_proxy.py`, `transcription-pane/server.py`), direct-child exemptions (`claude_context_mcp.py`), passthroughs (`opencode-pty daemon`), and `service_work` (`oc_history.py sweep`, `oc.sh history`) strictly by `first_match(..., procs[pid].argv)` (no cgroup, systemd `MainPID`, or engine session witness).
  - Outside agent/service trees (`walkers`), skips `system_proc(p)` (hardcoded basename prefix tuple `SYSTEM_PROCS` + `Relay(` / `SessionLead` + `/init`), and freezes any process matching `is_deleter(p.argv)` with a `proc_links` zone link (`cwd_in_zone`, `arg`, or `fds`) OR any non-root process holding open directory fds (`dirfds > 0`) inside the tripped zone, plus all descendants.
  - **Neon/Antigravity gap:** `DEFAULT_SESSIONS` names only `claude` and `opencode serve` (not `agy`), `environ_ids` reads only `CC_CONTEXT_EXECUTION_ID` and `OPENCODE_SESSION_ID` (not `AGY_CONTEXT_EXECUTION_ID`), and `interrupt_turns` interrupts only Claude and OpenCode.
- **Read-to-signal race (`stop_exact`, `:579–594`):** reads `/proc/<pid>/stat` (`read_proc`), compares `p.start == target['start']` (no `boot_id`, no `pidfd`), then sends `os.kill(pid, sig)`. A target exiting and its PID being reused between `read_proc` and `os.kill` signals the wrong process. Unreadable `/proc/<pid>` is returned as `None` and treated as `'gone'`.
- **Refusal owner on `resume` (`:1439–1497`):** `oc_tripwire.resume` decides refusal (exit `3`) solely from `incident['culprits']` entries with `score >= 3` whose `(pid, start)` still matches `read_proc(pid)`. Passing `--kill-culprits` walks frozen ancestors up to the top frozen parent and sends `SIGKILL` via `stop_exact` to that frozen subtree; `--force` bypasses the refusal and `SIGCONT`s every frozen process.
- **Restart behaviour (`Watcher.run`, `:1152–1157`):** on startup, if `state.json` says `'halted'` (and `not cfg.drill`), it re-runs `pause_timers` only when `inc.get('timers', {}).get('stopped')` is truthy. It never re-runs `aftermath` (`interrupt_turns`, `popup`, `steer_manager`), so a watcher crash or transient `oc.sh steer --tripwire` failure drops the Manager notice permanently.
- **Timers paused (`DEFAULT_TIMERS`, `:99–104`):** `system` lists 16 names (`wsl-backup-{15m,1h,6h,daily,weekly}`, `oc-history-capture`, `oc-history-sweep`, `oc-census`, `oc-archive-daily`, `oc-export`, `oc-engine`, `oc-desk-sweep`, `oc-mail-{claude,opencode,antigravity}`, `oc-mem-claims`); `user` lists 3 (`usage-db-backup`, `oc-strands`, `oc-base-warm`). Note that `wsl-backup-library`, `oc-mem-ingest`, `oc-vitals`, `oc-upgrade-watch`, `usage-db-build`, `oc-engine-daily` and `oc-optimizer` are not listed in `DEFAULT_TIMERS` at `28dab6a91`, and there is no `oc-pass-*` freeze logic yet.

## 2. Commit-addressed installation, status readback and drill

```mermaid
flowchart LR
    CLI["oc.sh tripwire install<br/>(re-execs sudo -n python3 -I)<br/>requires 40-hex published_source.identity_from_file"]
    Copy["/usr/local/lib/oc-tripwire/commits/&lt;C&gt;/oc_tripwire.py<br/>(unlinks legacy unversioned copy;<br/>old commits/&lt;old&gt;/ never pruned)"]
    Cfg["/etc/oc-tripwire/sentinels.toml<br/>(updates mode + trip_script; preserves folders)"]
    Unit["/etc/systemd/system/oc-tripwire.service<br/>ExecStart=/usr/bin/python3 -I .../commits/&lt;C&gt;/oc_tripwire.py watch"]
    Sysctl["systemctl daemon-reload / enable --now / restart<br/>(prints stderr on failure; ALWAYS returns 0)"]
    WinDep["deploy_windows() -> C:\\ProgramData\\oc-tripwire\\<br/>{oc_tripwire_watch.ps1, config.json}<br/>+ powershell.exe -File ... -Install<br/>(kills prior PID from state.json + Win32_Process cmdline match;<br/>registers logon task oc-tripwire-e)"]

    CLI --> Copy & Cfg & Unit
    Unit --> Sysctl --> WinDep

    Status["oc.sh tripwire status"] -->|"armed.json + os.kill(pid, 0) [PID-reuse]"| WAlive["WSL watcher liveness"]
    Status -->|"systemctl show MainPID -> /proc/pid/cmdline -> file_sha256"| Copy
    Status -->|"C:\\ProgramData\\oc-tripwire\\state.json (age &lt; 660s)<br/>+ schtasks.exe /Query + file_sha256(.ps1)"| WinDep

    Drill["oc.sh tripwire drill (oc_tripwire_drill.py)<br/>scope_pid-bounded dummy tree + FakeHost (list/interrupt) + fake_opencode<br/>runs real watch + real Windows oc_tripwire_watch.ps1 -Run<br/>env: OC_TRIPWIRE_DRILL_{DIR,EXT4,WINDIR}"] -.->|"drill=true: skips halt.lock, timer pause, mail mask, steer"| WAlive
```

## 3. Plain-words ledger of current stores, heuristics, overrides and faults (`28dab6a91`)

| Kind | Exact site (`scripts/oc_tripwire.py` unless noted) | Current behaviour at `28dab6a91` |
|---|---|---|
| Dual halt state + crash gaps | `HALT_LOCK` (`:56`, `:1260–1262`, `:1425–1430`, `:1478–1479`) vs `state.json` (`:208–209`, `:1273–1274`, `:1482`) | Two files written/removed in opposite order around `freeze()` and `restore_timers()`; crash in either gap splits systemd `ConditionPathExists=!` from `halt_in_force()`/`resume()`. |
| Fail-open halt & resume reads | `read_json` (`:246–251`), `halt_in_force` (`:260–267`), `resume` (`:1440–1448`), `oc_history.tripwire_halt` (`oc_history.py:2584–2590`) | `OSError` / `ValueError` returns `{}` → `halt_in_force` returns `None` (no halt) and `resume` calls `clear_halt_lock()` and exits `0`. |
| Ambient env overrides | `STATE_ENV = 'OC_TRIPWIRE_STATE'` (`:57`, `:262`), `OC_TRIPWIRE_CONFIG` (`:216`, `:1810`), `OC_TRIPWIRE_DRILL_{DIR,EXT4,WINDIR}` (`oc_tripwire_drill.py:33–36`) | Ambient env vars redirect state/config paths without caller restriction. |
| Command-text freeze selectors | `plan_freeze` (`:503–576`), `rule_matches` (`:392–402`), `is_deleter` (`:409–436`), `system_proc` (`:487–490`) | Session roots, services, exemptions, passthroughs, service work and outside deleters are selected by `/proc/<pid>/cmdline` `argv` text and hardcoded basename lists rather than cgroup/unit or engine witnesses. |
| Heuristic culprit scoring & kill gate | `name_culprits` (`:637–668`), `resume` (`:1452–1471`) | Scores frozen processes `1..4` from `is_deleter(argv)` and `proc_links`; `score >= 3` gates `resume` and selects `--kill-culprits` `SIGKILL` subtrees. |
| Read-to-signal PID-reuse race & `/proc` coercion | `stop_exact` (`:579–594`), `resume` (`:1451`), `watcher_alive` (`:1500–1510`) | `read_proc` → `os.kill` has no `pidfd` or `boot_id`; unreadable `/proc` becomes `None`/`'gone'`; `watcher_alive` uses `os.kill(pid, 0)` on `armed.json` (treating `PermissionError` as alive). |
| Claude host listing & card predicates | `host_call` (`:704–742`), `host_rows` (`:745–755`), `running_turn` (`:758–760`), `claude_interrupt_child` (`:763–791`) | Pages `host.list` (up to 100 pages, retrying `ReaderUnavailable` via `claude_headless.errors`), filters by `owner`/`state`/`native_session_state`/`primary_turn_open` card fields, then calls `host.interrupt`; no Neon interrupt. |
| Fire-and-forget aftermath & swallow | `Watcher.trip` (`:1280`), `Watcher.aftermath` (`:1282–1303`), `steer_manager` (`:1045–1053`), `Watcher.run` (`:1152–1157`) | Runs once in a daemon thread with broad `except Exception`; crash or failed `oc.sh steer --tripwire` (invoked via `cfg.repo`, not `stable_entry`, 3060 s timeout) is never retried on watcher restart. |
| Timer state coercion & install swallow | `unit_states` (`:850–855`), `pause_timers` (`:864–902`), `install` (`:1715–1726`), `Log.__call__` (`:282–283`) | Missing `systemctl is-active` output lines coerce to `'unknown'` (skipped); `install` prints `systemctl` errors and unconditionally returns `0`; `Log` swallows `OSError`. |
| Private files & runtime masks | `/var/lib/oc-tripwire/{watch.lock,armed.json,state.json,halt.lock,tripwire.log,incidents/*,trips/*}`, `C:\ProgramData\oc-tripwire\{config.json,state.json,watch.log}`, `MAIL_UNITS` (`:106`) | Private JSON/lock files outside `engine.sqlite3`; `systemctl mask --runtime` on the 3 `oc-mail-*` services; old `/usr/local/lib/oc-tripwire/commits/<old>/` copies are never pruned. |
| Windows watcher kill & clock | `oc_tripwire_watch.ps1:215–221`, `oc_tripwire.py:1377–1381` | `-Install` stops prior watcher by `state.json.pid` + `Win32_Process.CommandLine` wildcard match; `windows_status` computes heartbeat age with `time.mktime(...) + time.timezone` (DST-unaware, 660 s threshold) and swallows parse errors. |
