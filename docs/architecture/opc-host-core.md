# Claude host core, Unix IPC dispatch, peer attestation, and restart store

**Beacon tags:** `opc-host-core`, `opc-claude-host-sessions`, `opc-claude-restart`.
**Related diagrams:** [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [host store](opc-host-store.md) (`opc-host-store`), [host callers](opc-host-callers.md) (`opc-host-callers`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Host start, containment and warm handoff implement KCOMXG rev 5 on the accepted close baseline `01c60d583`, replacing the committed Before `40a3a8377`. The IPC overview retains its earlier `2a578068a` baseline. Publication and live activation are separate from this source diagram.

One local supervisor (`claude_host.sh` → `claude_host.py` → `claude_headless/host.py::Host`) owns native Claude Code and Antigravity child processes over a length-prefixed Unix domain socket (`wire.py`). Every managed session state lives in `engine.sqlite3` (`Room`), while `host.sqlite3` (`claude_headless/store.py`) holds strictly the two restart-lifecycle tables (`restart_record.py`).

## 1. Host IPC front door, kernel peer attestation, and dispatch

```mermaid
flowchart LR
    subgraph CALLERS["Same-UID Unix Socket Callers (client.py / wire.py)"]
        CLI["oc_seat.py · oc_launch.py · oc_claude_restart.py<br/>oc_login_watch.py · oc_session_recover.py · oc_tripwire.py"]
        APP["Manager App (:9911)<br/>claude_live.py · claude_accounts.py · note_writer.py (B1 C3 pending)"]
        RIG["scripts/claude_rig/host_main.py<br/>isolated timing & store instrumentation harness"]
    end

    subgraph AUTH["Host.connection (host.py:3034) · Kernel Boundary"]
        CRED["SO_PEERCRED uid == os.getuid() (every connection)"]
        PIDFD["SO_PEERPIDFD (option 77) -> engine.identity.attested_peer_unit<br/>refuses not_attested / act_not_listed before any store or spawn touch:<br/>- interrupt_all -> job:oc-tripwire ONLY<br/>- use_account -> role:primary | role:allocator | job:oc-login-watch<br/>- recovery=True resume -> job:oc-session-recover<br/>- attested_job_start=True launch -> declared job:* with scheduled_start|standing_recover"]
    end

    subgraph DISP["Host.dispatch (host.py:2958) · Surviving Verbs Only"]
        V_CORE["health (live input_not_known + reader_errors) · launch (incl. H6 sealed one-shot writer)<br/>fork · resume (optional recovery-only replace_deaf) · send · close_session (pidfd stop)<br/>antigravity resume accepts the same optional replace_deaf<br/>kept CONTROL_VERBS (interrupt, effort; in-place model switch cut)"]
        V_SYS["interrupt_all · use_account · account_status<br/>antigravity (Neon dispatch) · drain<br/>during host exit: ONLY health, close_session, antigravity close"]
    end

    subgraph SUB["Host Internals & Stores · Host._db_executor host-db max_workers=1 serializes all off-loop engine_store calls"]
        LCH["launch.py (build_launch, prompt.md, output_tokens)<br/>channels.py (FIFO stdio, I-9 OS reads) · metrics.py"]
        DG["delete_guard.py + host.py:873<br/>denies uncontained recursive delete -> I-3 attested notice (call_id) to role:desk"]
        HDB[("host.sqlite3 (store.py · 2 restart tables only)<br/>restart_record.py · restart.py · transfer.py (C7 transfer)")]
        EDB[("engine.sqlite3 (Store.write / Room)<br/>core sessions + F1 login_selection (accounts.commit_selection)")]
    end

    CLI & APP & RIG --> CRED --> PIDFD --> V_CORE & V_SYS
    V_CORE --> LCH & DG
    V_SYS --> HDB & EDB
    LCH --> EDB
    DG --> EDB
```

## 2. Host start and instance containment

`restart.run_restart` remains the start, warm, account and compact owner under `restart.lock`, recording its operation in `host.sqlite3`. Before stopping an old host, it renders and installs the template through `oc_engine.install_commands`: `sudo -n tee`, `chmod 0644`, then completed `daemon-reload`. The template is not enabled. The starter uses `sudo -n systemctl start` only, never `systemctl stop`.

```mermaid
flowchart TB
    ENTRY["claude_host.sh start / oc.sh claude_restart<br/>published source entry -> restart.run_restart"]
    DRIVER["restart.lock + restart_operations row<br/>target commit and operation id held by this driver"]
    INSTALL["oc_engine.install_commands<br/>render and install template; daemon-reload<br/>before the old-main pidfd stop"]
    SPAWN["restart._default_spawn_host<br/>sudo -n systemctl start oc-claude-host@id.service<br/>id is the driver's held operation id"]
    UNIT["Type=notify · NotifyAccess=main<br/>Slice=engine-room.slice · KillMode=process<br/>Restart=no · TimeoutStartSec=infinity<br/>ExecStart claude_host.sh --operation-id %i serve"]
    HOST["claude_host.py serve<br/>service_environment('claude-host') across exec keeps NOTIFY_SOCKET<br/>host.lock; adoption; adopted I/O; socket bind; READY=1"]
    RESULT["One direct unit-state read<br/>ActiveState, SubState, Result, MainPID, InvocationID, ControlGroup<br/>match MainPID kernel cgroup to ControlGroup<br/>capture witness after notify; record before completion"]
    CLAUDE["channels.spawn without scoped spawner<br/>Claude child uses setsid, inherits host cgroup<br/>no dedicated Claude generation scope"]
    NEON["Neon scoped spawner<br/>gated child moved to its own engine-room.slice scope<br/>see opc-neon-host.md"]
    ENTRY --> DRIVER --> INSTALL --> SPAWN --> UNIT --> HOST --> RESULT
    HOST --> CLAUDE
    HOST --> NEON
```

The instance's kernel cgroup under `engine-room.slice` is independent of the caller's Neon scope, tools slice or `/init.scope`. The starter compares the one MainPID's kernel cgroup with that instance's systemd-reported `ControlGroup` from the same unit read, without constructing a slice path or scanning processes. `escape_host` remains for the proxy and Manager App only. No production host `Popen`, ready pipe, per-start environment file or phase-based operation lookup remains; `spawn_fn` and the rig's pipe are test-only. A missing `health.operation_id` is a named refusal, not a phase lookup.

## 3. Warm handoff: stop the host, not its native generations

```mermaid
sequenceDiagram
    participant D as restart.run_restart
    participant R as restart_record / host.sqlite3
    participant H as Old Host
    participant K as Kernel pidfd
    participant S as systemd instance
    participant N as Successor Host
    D->>R: Under restart.lock, record operation and health's whole old-host witness
    D->>D: Install template and complete daemon-reload before old stop
    D->>R: phase = stopping_old
    D->>K: Open verified pidfd; SIGTERM this host main process only
    K->>H: begin_shutdown
    Note over H: Keep health and I-8 closes available; pause readers and queued writes
    H->>H: Await started stdin frames and Neon hook / conflict-stop work, without deadline
    H->>R: stopping_operation_for(whole witness), then mark_drained with known non-closing live streams
    H->>K: Exit host main; leave native generations running
    K-->>D: pidfd exit event
    D->>K: I-9 read_process must say gone
    D->>R: phase = old_stopped; account CAS or compaction if requested
    D->>R: phase = starting_new
    D->>S: sudo -n systemctl start oc-claude-host@held-id.service
    S->>N: ExecStart with --operation-id %i in the instance cgroup
    N->>R: adopted_drained_streams(passed operation id); match new_host witness only when populated
    N->>N: Adopt recorded generations; start I/O; bind Unix socket
    N-->>S: READY=1 through NOTIFY_SOCKET
    S-->>D: Synchronous start job outcome, without deadline
    D->>S: One read of ActiveState, SubState, Result, MainPID, InvocationID, ControlGroup
    D->>K: Match this MainPID's kernel cgroup to the reported ControlGroup
    D->>K: Capture whole witness from this MainPID
    D->>R: record_successor_witness before completion
    D->>R: phase = completed, or aborted for a retained account-selection refusal
```

`mark_drained` writes the stopping operation found by its old-host witness; the host's own start operation is only a fallback. `restart_drained_streams` permits successor input only for explicitly named streams with valid warm-drain evidence. This host handoff is not `close_task.stop_generation`, and does not set a session's `drained_generation`. Session exit readers own that separate drain receipt.

The same verified-pidfd stop works for the already-running Popen host at first activation; its old operation id is not presumed to name a loaded unit. `KillMode=process` leaves setsid native children alive after main exit or a unit stop. No Claude per-session scope is added.

The driver records start outcomes through `record_error`. The command return code and one direct unit result, never message text, distinguish failed-before-active (`spawn_failed`) from main-exited-before-notify (`ready_pipe_eof`). Only those existing codes after old stop permit `restart.main`'s one plain-start recovery. Lost outcome, absent unit read and witness or container uncertainty do not. Account selection and compaction keep their existing owners and ordering.

### Session close, separate from host warm drain

The accepted close baseline `01c60d583` uses `oc_seat.park_session` and the sole `sessions.park(reason='everyday')` writer before passing-write wait and generation stop. `park_stop_owed` reads stored parked and drained generations to retry that existing stop; terminal close remains separate. KCOMXG changes scope escalation inside that actuator, not park or drain ownership. Activation remains Manager-owned, including template authorization and the recorded ending of the four Claude generations already trapped in old Neon scopes; no actuator branch reads that record.

## 4. Other host boundaries

| Component | Source path | Verified contract |
|---|---|---|
| Startup & env | `claude_host.sh`, `restart._default_spawn_host`, `claude_host.main` | The published-source launcher runs the operation's `oc-claude-host@id.service` through synchronous `systemctl start`; the template passes `--operation-id %i serve`, without a ready pipe or `--env-built`. `serve` builds and re-execs `service_environment('claude-host')`, retaining `NOTIFY_SOCKET`, then binds and notifies READY=1. Systemd supplies containment. |
| Peer attestation | `host.py::connection`, `host.py::dispatch` | Rejects caller-supplied `attested_peer`, `auto_initialize`, and IPC resume `cwd`/`system_prompt`; attests privileged unit peers solely via `SO_PEERPIDFD`. |
| Sealed one-shot writer | `host.py` (`one_shot_future`), `launch.py` (`output_tokens`) | Merged in Wave 30 H6 (`af075771f`); single-source `writer_result` and `CLAUDE_CODE_MAX_OUTPUT_TOKENS` forwarding. |
| Delete guard | `claude_headless/delete_guard.py`, `host.py` | Enforces scratch/temp/worktree containment; emits I-3 attested denial notice with `call_id` to `role:desk` without overturning the denial. |
| Restart & C7 transfer | `store.py`, `restart_record.py`, `restart.py`, `transfer.py` | `host.sqlite3` holds strictly restart-operation tables (`drop_legacy_tables`); `transfer_host_at_c7` maps live legacy Claude/Neon rows into `engine.sqlite3` at C7 step 8. |
