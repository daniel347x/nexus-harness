# Sentinel tripwire: Route (a) halt, ONE unit registry, `X-13` (`X21`) halted delivery, and watcher resume

**Beacon tag:** `opc-tripwire` (cross-tagged `opc-history` on `halt_in_force`, `opc-pty` on `plan_freeze`, `opc-runtime-code` on `install`).
**Related diagrams:** [backup and custody](opc-backup.md) (`opc-backup`), [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [runtime code and memory cap](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Reconciled against joined `346e1db56` source (`scripts/engine/operations/{schema,store,fillers}.py` F8 `X1`/`X21` & `halt_recovery_sessions`, `scripts/oc_seat.py:4090,4110` `--override-context`, `scripts/engine/identity.py` `SO_PEERPIDFD` opt 77). Consumer-pending for `10d`: `O9`/`O10` tripwire client rebuild (`scripts/oc_tripwire.py`).

The tripwire detects sentinel loss on Linux and Windows, freezes already-running agent scopes and zone-local processes, pauses `pause`-class scheduled units from ONE pinned unit registry, interrupts active turns, and lets the Manager (`role:primary`) and its recovery worker operate through the ordinary memory-capped shell and CLI (**Route (a)**) while halted.

## 1. Detection, Route (a) halt sequence, ONE unit registry, and watcher-owned resume (`O9`/`O10` client pending `10d`)

```mermaid
flowchart TB
    subgraph DETECT["Two Watchers · Zero Shared Poll Loops"]
        W_LIN["oc-tripwire.service (root, Type=notify, NotifyAccess=main)<br/>inotify + 60 s quiet wake -> WATCHDOG=1<br/>literal deadline (Dan [ap:ERSQ0A]) + ExecStopPost=<br/>serialized by /var/lib/oc-tripwire/tripwire.lock"]
        W_WIN["oc-tripwire-e (Windows Task Scheduler, ExecutionTimeLimit = 0)<br/>arms all E: sentinels or exits · named pipe answers 'armed' to status"]
    end

    subgraph HALT["Watcher.trip (under tripwire.lock) · Route (a) Sequence"]
        H1["1. Write /var/lib/oc-tripwire/halt.lock + incidents/<iid>.json WAL"]
        H2["2. freeze_scopes PASS 1<br/>freeze each existing leaf oc-mem-*.scope (cgroup.freeze=1 -> frozen 1)<br/>parent engine-room-tools.slice STAYS UNFROZEN (Route (a))<br/>memory_cap_exec.shim carries ZERO halt.lock refusal"]
        H3["3. stop_zone (b): pidfd_open + /proc/self/fdinfo Pid: + I-9 -> SIGSTOP<br/>processes outside tools slice with cwd/fd in tripped zone<br/>SPARES: tripwire tree · Claude host (host.sock peer) + direct children ·<br/>OpenCode PID · core daemons · ALL pinned registry units (pause & run)<br/>(host peer read failure skips (b) and says so plainly in trip notice)"]
        H4["4. pause_timers via ONE pinned unit registry (DEFAULT_TIMERS deleted)<br/>pauses pause-class units (incl. wsl-backup-*, oc-archive-daily, oc-session-recover)<br/>SPARES run-class observers: usage-db-sample · oc-upgrade-watch · oc-infra-watch"]
        H5["5. Interrupt active turns<br/>OpenCode: GET /api/session/active -> POST /api/session/<id>/interrupt<br/>Claude/Neon: Host.dispatch('interrupt_all') attested via<br/>attested_peer_unit (SO_PEERPIDFD opt 77 alone, P1 [ap:NT5SPK]) as job:oc-tripwire"]
        H6["6. freeze_scopes PASS 2 (catches any scope spawned during interrupt)"]
        H7["7. Direct Mail.send as job:oc-tripwire (key tripwire:<iid> -> role:primary)<br/>names Route (a) operator commands (--kill-pid; zero --kill-culprits)<br/>zero oc_tripwire_mcp.py"]
    end

    subgraph REG["ONE Pinned Unit Registry · oc.sh tripwire check-unit"]
        CHK_EN["Enable / update gate on ALL registered timers<br/>verifies unit pinned, manager matches, halt_class matches"]
        CHK_PRE["ExecStartPre= STRICTLY on the 3 run-class services:<br/>usage-db-sample · oc-upgrade-watch · oc-infra-watch<br/>NEVER on pause-class or wsl-backup-* services (Desk D-568 pt 1)"]
    end

    subgraph RESUME["Watcher-Owned Resume (under tripwire.lock)"]
        REQ["oc.sh tripwire resume (terminal or Manager/worker shell)<br/>writes request into watcher inbox & waits on incident record"]
        WRES["Watcher.resume_requested<br/>1) intent notice tripwire-resume:<iid> (job:oc-tripwire)<br/>2) thaw ALL frozen scopes + frozen services (system & user) + restore timers<br/>3) outcome notice tripwire-resume-outcome:<iid> (lists interrupted sessions)<br/>4) unlink halt.lock ONLY when incident_id matches"]
    end

    W_WIN -- "sentinel loss -> root trip" --> W_LIN
    W_LIN --> H1 --> H2 --> H3 --> H4 --> H5 --> H6 --> H7
    H4 -. "pinned SHA-256 verified by status" .-> REG
    REQ --> WRES
```

## 2. `X-13` halted-recovery delivery (`F8` `X1`/`X21`, joined in `scripts/engine/operations/fillers.py`)

```mermaid
flowchart LR
    HL["/var/lib/oc-tripwire/halt.lock<br/>read outside SQLite by read_halt_recovery_preflight<br/>(absent | active + incident_id | unreadable -> fail closed)"]
    HRS[("operations.halt_recovery_sessions(incident_id, session_id, granted_by, granted_at)<br/>recorded by F8 X1 on role:primary halt_recovery=True manager_fork<br/>or child start of an existing halt_recovery_sessions(I) row")]
    X21{"F8 X21 x21_halt_delivery_gate (Rule 7 while halted)<br/>at §7 step 3 pick & pass-one --halt-incident I claim<br/>1) holds(tx, R, 'role:primary') OR<br/>2) Room.halt_recovery_session(I, R, tx)?"}
    PASS["Admitted -> oc-pass-recovery-<id>-<k><br/>(no ConditionPathExists=)<br/>pass-one --halt-incident I rechecks halt.lock + X21 in tx"]
    HELD["Refused (halt_in_force) -> waits until halt.lock lifts<br/>ordinary pass-one exits 0 on halt.lock"]

    HL -->|"F8 X1 start (with --override-context on oc.sh seat quick --fork-self / fork --self)"| HRS
    HL --> X21
    HRS --> X21
    X21 -- "Case 1 or Case 2 holds" --> PASS
    X21 -- "neither holds" --> HELD
```

## 3. Recovery reporting and Tolerated lines (`[ap:HAOAN5]`, Desk D-676 pt 3)

- **Recovery worker deadlines & joined `--override-context` flag (`scripts/oc_seat.py:4090,4110`):** `F`/`FL` (`manager_fork`, started with `--override-context` when overriding `fork_context_limit` or `not known` context) report deadlines and `gone:` rings to `role:primary` (`X21` Case 1); a child recovery quick worker `W` (`quick-opus55-max`) keeps locked `§3.15:30` `role:inbox` (held until halt lifts) while `FL`'s `covered:M1`/`gone:W` rings reach `FL` (`X21` Case 2) and `FL`'s own `role:primary` deadline bounds the leg.
- **Tolerated lines (`packet-chrsw-b` §6):**
  - Ordinary waiting mail addressed to `role:primary` (or directly to the current primary session) delivers during a halt (`X21` Case 1, Desk D-676 pt 3).
  - A halted OpenCode recovery pass dying after marking a message, or a rare crash-after-mark `not known` notice during halt, waits for `halt.lock` to lift or explicit `oc.sh room mail resolve`.
  - If `role:primary` dies while `oc-session-recover` is paused (`halt_class = 'pause'`), Dan or an operator starts or re-seats `role:primary` directly.
- **Deleted at `O9`/`O10` (`10d`):** `DEFAULT_TIMERS`, `MAIL_UNITS`, `scripts/oc_tripwire_mcp.py`, `memory_cap_exec.shim` halt refusal, `--kill-culprits`, `argv`/culprit-scoring selectors, `os.kill` without `pidfd`, `armed.json` / `state.json` as halt truth, and legacy tripwire steer flags.
