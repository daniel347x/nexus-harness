# Sentinel tripwire: Route (a) halt, ONE unit registry, `X-13` (`X21`) halted delivery, and watcher resume

**Beacon tag:** `opc-tripwire` (cross-tagged `opc-history` on `halt_in_force`, `opc-pty` on `plan_freeze`, `opc-runtime-code` on `install`).
**Related diagrams:** [backup and custody](opc-backup.md) (`opc-backup`), [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [runtime code and memory cap](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Replaced whole against merged `2a578068a` source and updated §2 for wired tripwire halt-recovery (`[ap:FR3XSC]`, `[ap:HH6HI5]` rev 3, `[ap:K321HV]`: `scripts/oc_tripwire.py`, `scripts/oc_seat.py`, `scripts/claude_headless/host.py`, `scripts/claude_headless/antigravity.py`, `scripts/oc_launch.py`, `scripts/oc_handoff.py`, `scripts/engine/state/sessions.py`, `scripts/engine/operations/fillers.py`; `O6`, `O9`/`O10`, `M3`, `J1`/`J2`, and Dan Cut 6 `[ap:CDRNX9]` applied).

The tripwire detects sentinel loss on Linux and Windows, freezes already-running agent scopes and zone-local processes, pauses `pause`-class scheduled units from ONE pinned unit registry (`config/field_ownership.toml` `[[units]]`), interrupts active Claude and OpenCode turns (recording Neon honestly as `not_available` per Dan Cut 6 `[ap:CDRNX9]`), and lets the Manager (`role:primary`) and its recovery worker operate through the ordinary memory-capped shell and CLI (**Route (a)**) while halted.

## 1. Detection, Route (a) halt sequence, ONE unit registry, memory cap (`O6`), and watcher-owned resume (`O9`/`O10`)

```mermaid
flowchart TB
    subgraph DETECT["Two Watchers + Memory-Cap Watcher · Zero Shared Poll Loops"]
        W_LIN["oc-tripwire.service (root, Type=notify, NotifyAccess=main)<br/>scripts/oc_tripwire.py (commit-addressed closure · verify_closure_top_imports)<br/>inotify + QUIET_WAKE_S=60 s -> WATCHDOG=1 · WatchdogSec/Timeout*Sec=3600 (Dan [ap:ERSQ0A])<br/>ExecStopPost=oc_tripwire.py _stop-report · serialized by tripwire.lock"]
        W_WIN["oc-tripwire-e (scripts/windows/oc_tripwire_watch.ps1, Windows logon task)<br/>arms ALL configured E: sentinels or exits · user-ACL named pipe \\\\.\\pipe\\<cfg.pipe><br/>answers 'armed' directly (zero state files/heartbeats) · status checks pipe + schtasks.exe"]
        W_CAP["oc-memory-cap-watch.service (Type=notify · WatchdogSec/Timeout*Sec=3600 [ap:ERSQ0A])<br/>scripts/oc_memory_cap.py (--install | --watch | --status | --lab | --test-notice)<br/>ExecStopPost=oc.sh engine stopped · scripts/systemd/journald-oc-oom.conf (90d / 2G)<br/>memory_cap_exec.py (zero halt.lock refusal) · memory_cap_host.py (escape_host)"]
    end

    subgraph HALT["Watcher.trip (under tripwire.lock) · Route (a) Sequence"]
        H1["1. Write incidents/<iid>.json WAL first, then /var/lib/oc-tripwire/halt.lock"]
        H2["2. freeze_scopes PASS 1<br/>freeze each existing leaf oc-mem-*.scope (cgroup.freeze=1 -> frozen 1)<br/>parent engine-room-tools.slice STAYS UNFROZEN (Route (a))<br/>memory_cap_exec.shim carries ZERO halt.lock refusal"]
        H3["3. stop_zone (b): pidfd_open + /proc/self/fdinfo Pid: + I-9 -> SIGSTOP<br/>processes outside tools slice with cwd/fd in tripped zone<br/>SPARES: tripwire tree · Claude host (SO_PEERCRED peer) + direct children ·<br/>OpenCode PID · core daemons · ALL pinned registry units (pause & run)<br/>(host peer read failure skips (b) and says so plainly in trip notice)"]
        H4["4. pause_timers via ONE pinned unit registry (config/field_ownership.toml [[units]])<br/>pauses all 29 pause-class units (incl. 6 wsl-backup-*, oc-archive-daily, oc-session-recover, oc-boom)<br/>SPARES all 6 run-class observers: oc-upgrade-watch · usage-db-sample ·<br/>oc-infra-watch · oc-access-heal · oc-workflowy-tab · oc-windows-watch"]
        H5["5. Interrupt active turns (oc_tripwire.interrupt_turns · Cut 6 [ap:CDRNX9])<br/>OpenCode: GET /api/session/active -> POST /api/session/<id>/interrupt<br/>Claude: claude_interrupt_all -> Host.dispatch('interrupt_all') attested via<br/>SO_PEERPIDFD as job:oc-tripwire inside oc-tripwire.service cgroup<br/>Neon: honest not_available (interrupted: []; X-7 cut by Dan [ap:CDRNX9])"]
        H6["6. freeze_scopes PASS 2 (catches any scope spawned during interrupt)"]
        H7["7. Direct Mail.send as job:oc-tripwire (key tripwire:<iid> -> role:primary)<br/>compose_messages quotes Dan's ruling verbatim & names Route (a) CLI<br/>(--halt-recovery fork · backup · seat close · resume --kill-pid/--force · mode off)"]
    end

    subgraph REG["ONE Pinned Unit Registry · oc_tripwire.check_timer_registry_for_enable (X-12)"]
        CHK_EN["Reusable enable/update-time gate called by timer installers (J1/J2:<br/>backup/engine · oc_export · oc_optimizer · oc_usage_db · history_capture_units · memory/units)<br/>loads config/field_ownership.toml [[units]] (41 units) fail-closed;<br/>refuses undeclared timers or system/user manager mismatches"]
        DRILL["scripts/oc_tripwire_drill.py (oc.sh tripwire drill)<br/>FakeHost + fake_opencode + isolated E:/Linux drill proving Route (a) & --kill-pid"]
    end

    subgraph RESUME["Watcher-Owned Resume (under tripwire.lock)"]
        REQ["oc.sh tripwire resume [--kill-pid P ...] [--force]<br/>enqueues request into watcher inbox (refuses if oc-tripwire.service inactive)"]
        WRES["Watcher.resume_requested<br/>1) intent notice tripwire-resume:<iid> (job:oc-tripwire)<br/>2) thaw ALL frozen scopes + frozen services + restore timers<br/>3) outcome notice tripwire-resume-outcome:<iid> (lists interrupted sessions)<br/>4) unlink halt.lock ONLY when incident_id matches"]
    end

    W_WIN -- "sentinel loss -> oc_tripwire.py trip" --> W_LIN
    W_LIN --> H1 --> H2 --> H3 --> H4 --> H5 --> H6 --> H7
    H4 -. "pinned SHA-256 verified by status" .-> REG
    REQ --> WRES
```

## 2. `X-13` halted-recovery admission & delivery (`[ap:HH6HI5]` rev 3 · `F8` `X1`/`X21`)

```mermaid
flowchart LR
    subgraph START["Wired Production Start Boundaries (One Halt-Lock Reader · Zero Caller Preflight)"]
        CMD["oc_tripwire.fork_commands &amp; compose_messages<br/>Claude-only Opus 5.6 max --fork-self --halt-recovery<br/>+ one-line note: non-Claude primary forks its own way with --halt-recovery"]
        SEAT["oc_seat.py (build_parser · cmd_quick · start_manager_fork ·<br/>_start_self_fork · dispatch_two_tx · _start_engine_session · _run_opencode_self_fork)<br/>parses --halt-recovery, threads start_args.halt_recovery=True;<br/>OpenCode unconditionally sets preflight['halt_lock'] via read_halt_recovery_preflight()"]
        HOST["host.py::Host.{__init__,launch,fork} &amp; antigravity.py::Runtime.{__init__,launch,dispatch}<br/>Host.dispatch &amp; Runtime.dispatch forbid IPC 'preflight'<br/>hosts read self.halt_lock_path via read_halt_recovery_preflight outside lock &amp; SQLite"]
        LNCH["oc_launch.{_start_conductor_no_input,_seat_first_conductor,resume_program}<br/>&amp; oc_handoff.execute_handoff<br/>Claude/Neon: forward _ipc_caller_check(caller_id, env)<br/>OpenCode: pass preflight={'halt_lock': read_halt_recovery_preflight()} outside SQLite"]
        SESS["engine/state/sessions.py (pre_effect_start &amp; start)<br/>requires ('F8','X1') whenever start_args.halt_recovery is true<br/>(fails closed required_piece_missing:F8)"]
    end

    subgraph ENGINE["F8 X1 Admission &amp; X21 Delivery (scripts/engine/operations/fillers.py)"]
        HL["/var/lib/oc-tripwire/halt.lock<br/>sole parser: read_halt_lock -&gt; read_halt_recovery_preflight<br/>(absent | active + incident_id | unreadable -&gt; fail closed)"]
        HRS[("operations.halt_recovery_sessions(incident_id, session_id, granted_by, granted_at)<br/>F8 X1: role:primary manager_fork --halt-recovery OR<br/>attested child/Conductor/handoff start of an admitted row")]
        X21{"F8 X21 x21_halt_delivery_gate (Rule 7 while halted)<br/>at Mail.step pick &amp; pass_one --halt-incident I claim<br/>1) holds(tx, R, 'role:primary') OR<br/>2) Room.halt_recovery_session(I, R, tx)?"}
        PASS["Admitted -&gt; oc-pass-recovery-&lt;id&gt;-&lt;k&gt;<br/>pass_one --halt-incident I rechecks halt.lock + X21 in tx"]
        HELD["Refused (halt_in_force) -&gt; waits until halt.lock lifts<br/>ordinary pass-one exits 0 on halt.lock"]
    end

    CMD --> SEAT
    SEAT -- "Claude/Neon IPC: wire_start_args.halt_recovery + caller_check" --> HOST
    SEAT -- "OpenCode: start_args.halt_recovery + halt_lock preflight" --> SESS
    LNCH -- "Claude/Neon IPC: caller_check" --> HOST
    LNCH -- "OpenCode: halt_lock preflight" --> SESS
    HL -- "outside lock &amp; SQLite" --> HOST
    HL -- "outside SQLite" --> SEAT
    HL -- "outside SQLite" --> LNCH
    HOST --> SESS
    SESS -- "F8 X1 gate + record" --> HRS
    HL --> X21
    HRS --> X21
    X21 -- "Case 1 or Case 2 holds" --> PASS
    X21 -- "neither holds" --> HELD
```

## 3. Cut 6 (`[ap:CDRNX9]`), recovery reporting, and Tolerated lines

- **Dan Cut 6 (`[ap:CDRNX9]`, X-7 cut):** Neon has **no** fabricated interrupt verb and **no** per-command Neon tool wrapper in `engine-room-tools.slice`. `oc_tripwire.interrupt_turns` calls `Host.dispatch('interrupt_all')` for **Claude only**, interrupts active OpenCode sessions via HTTP, and records Neon honestly as `{"status": "not_available", "interrupted": []}`. Neon keeps its session-level `run_scope` in `engine-room.slice`.
- **Recovery worker deadlines & flags:** `F`/`FL` (`manager_fork`, using `--override-context` in `scripts/oc_seat.py` when overriding `fork_context_limit` or `not known` context) report deadlines and `gone:` rings to `role:primary` (`X21` Case 1); a child recovery quick worker `W` keeps locked `§3.15:30` `role:inbox` (held until halt lifts) while `FL`'s `covered:M1`/`gone:W` rings reach `FL` (`X21` Case 2).
- **Tolerated lines (`packet-chrsw-b` §6, `[ap:HAOAN5]`):** ordinary waiting mail to `role:primary` delivers during a halt (`X21` Case 1, Desk D-676 pt 3); a halted OpenCode recovery pass dying after mark waits for `halt.lock` to lift or `oc.sh room mail resolve`; if `role:primary` dies while `oc-session-recover` is paused (`halt_class = 'pause'`), Dan or an operator re-seats `role:primary` directly.
- **Deleted/absent:** `DEFAULT_TIMERS`, `MAIL_UNITS`, `scripts/oc_tripwire_mcp.py`, `memory_cap_exec.shim` halt refusal, `--kill-culprits`, `argv`/culprit-scoring selectors, `os.kill` without `pidfd`, `armed.json` / `state.json` as halt truth, Neon `interrupt_all`, and legacy tripwire steer flags.
