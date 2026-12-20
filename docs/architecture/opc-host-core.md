# Claude host core, Unix IPC dispatch, peer attestation, and restart store

**Beacon tags:** `opc-host-core`, `opc-claude-host-sessions`, `opc-claude-restart`.
**Related diagrams:** [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [host store](opc-host-store.md) (`opc-host-store`), [host callers](opc-host-callers.md) (`opc-host-callers`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Host start, containment and warm handoff checked at `8dca464c6`, with the same lifecycle code as `origin/main` at `cebc92e86`. This is the implemented Before, not a proposed systemd host service. The separate close integration `d2/followup-close-integration` at `01c60d583` is a pending baseline, not assumed to be on main. The IPC overview retains its earlier `2a578068a` baseline.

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
        V_CORE["health · launch (incl. H6 sealed one-shot writer)<br/>fork · resume · send · close_session (pidfd stop)<br/>kept CONTROL_VERBS (interrupt, effort; in-place model switch cut)"]
        V_SYS["interrupt_all · use_account · account_status<br/>antigravity (Neon dispatch) · drain<br/>during host exit: ONLY health, close_session, antigravity close"]
    end

    subgraph SUB["Host Internals & Stores"]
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

## 2. Host start and inherited containment

`restart.run_restart` is the lifecycle driver for start, warm restart, account switch and offline compaction. It holds `restart.lock` and records its operation in `host.sqlite3`. `_default_spawn_host` builds `service_environment('claude-host')`, then calls `Popen(host_argv(...))` with `--operation-id`, `--_ready-fd`, `--env-built`, `pass_fds=(ready_fd,)` and `start_new_session=True`. Environment cleaning and `setsid` do not change cgroup membership.

```mermaid
flowchart TB
    ENTRY["claude_host.sh start / oc.sh claude_restart<br/>published source entry -> restart.run_restart"]
    DRIVER["restart.lock + restart_operations row<br/>target commit and operation id held by this driver"]
    SPAWN["restart._default_spawn_host<br/>service_environment('claude-host')<br/>Popen(host_argv(...), start_new_session=True)"]
    CHECK{"memory_cap_host.host_argv<br/>caller in engine-room-tools.slice<br/>or a descendant?"}
    ESCAPE["memory_cap_host.py child<br/>escape_host rechecks cgroup<br/>sudo -n tee /sys/fs/cgroup/init.scope/cgroup.procs<br/>then exec; migration error exits"]
    INHERIT["Unwrapped argv<br/>host inherits caller's cgroup unchanged<br/>including a Neon generation scope"]
    HOST["claude_host.py --env-built serve<br/>Host takes host.lock; adoption reads recorded witnesses<br/>serve starts adopted I/O, binds socket, writes ready pipe"]
    CLAUDE["channels.spawn without scoped spawner<br/>Claude child uses setsid, inherits host cgroup<br/>no dedicated Claude generation scope"]
    NEON["Neon scoped spawner<br/>gated child moved to its own engine-room.slice scope<br/>see opc-neon-host.md"]
    ENTRY --> DRIVER --> SPAWN --> CHECK
    CHECK -->|"yes"| ESCAPE --> HOST
    CHECK -->|"no"| INHERIT --> HOST
    HOST --> CLAUDE
    HOST --> NEON
```

The escape is tools-slice-only, not a general host placement guarantee. A restart launched from a Neon generation can therefore leave the new host and later Claude children in that generation's scope. Neither the host nor its Claude children are moved merely by cleaning environment variables or creating a new process session. No systemd host template or notify readiness exists on this path.

## 3. Warm handoff: stop the host, not its native generations

```mermaid
sequenceDiagram
    participant D as restart.run_restart
    participant R as restart_record / host.sqlite3
    participant H as Old Host
    participant K as Kernel pidfd
    participant N as Successor Host
    D->>R: Under restart.lock, record operation and health's whole old-host witness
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
    D->>N: Popen via host_argv, operation id and ready-pipe write fd
    par Driver records witness before reading ready
        D->>R: Record captured whole successor witness
        D->>D: Block on ready-pipe read without deadline
    and Successor initializes concurrently
        N->>R: adopted_drained_streams(operation id); match successor witness only when populated
        N->>N: Adopt recorded generations; start I/O; bind Unix socket
        N-->>D: Ready-pipe JSON, possibly buffered before parent reads
    end
    D->>D: Validate ready JSON and matching operation id
    D->>R: phase = completed, or aborted for a retained account-selection refusal
```

`mark_drained` writes the stopping operation found by its old-host witness; the host's own start operation is only a fallback. `restart_drained_streams` permits successor input only for explicitly named streams with valid warm-drain evidence. This host handoff is not `close_task.stop_generation`, and does not set a session's `drained_generation`. Session exit readers own that separate drain receipt.

The driver records start/readiness errors through `record_error`. Only `spawn_failed` or `ready_pipe_eof`, after the old host stopped, cause `restart.main` to attempt one plain `start_host` operation. Witness uncertainty, pipe read errors and mismatched ready JSON do not trigger that recovery. Account switch holds the account-transition lock, checks the target before stopping and records its selection answer at `old_stopped`; even a selection refusal proceeds through replacement start.

### Session close baseline, separate from host warm drain

| Baseline | Close route into the unchanged generation stop |
|---|---|
| Current main | Ordinary close uses `sessions.request_close`, waits for no passing writes, then calls the host stop actuator. A closing `sessions.stop` writes the terminal close through its existing close writer. |
| Pending `d2/followup-close-integration` at `01c60d583` | Ordinary close uses `oc_seat.park_session` and the sole `sessions.park(reason='everyday')` writer before the passing wait and existing stop. A closing `sessions.stop` parks unless quick sealing already closed it. `park_stop_owed` reads the stored parked generation and `drained_generation` to offer the same stop again until drain is proved. Terminal close remains separate. |

That pending baseline changes close admission and stored progress, not host creation, the ready pipe, warm stream handoff, Neon scope creation, `close_task.stop_generation` or `census.scope_emptied`.

## 4. Other host boundaries

| Component | Source path | Verified contract |
|---|---|---|
| Startup & env | `claude_host.sh`, `restart._default_spawn_host`, `claude_host.main` | Published-source launcher; starter builds `service_environment('claude-host')` and passes `--env-built`. Direct production `serve` rebuilds and execs that environment when not already built. This does not move cgroups. |
| Peer attestation | `host.py::connection`, `host.py::dispatch` | Rejects caller-supplied `attested_peer`, `auto_initialize`, and IPC resume `cwd`/`system_prompt`; attests privileged unit peers solely via `SO_PEERPIDFD`. |
| Sealed one-shot writer | `host.py` (`one_shot_future`), `launch.py` (`output_tokens`) | Merged in Wave 30 H6 (`af075771f`); single-source `writer_result` and `CLAUDE_CODE_MAX_OUTPUT_TOKENS` forwarding. |
| Delete guard | `claude_headless/delete_guard.py`, `host.py` | Enforces scratch/temp/worktree containment; emits I-3 attested denial notice with `call_id` to `role:desk` without overturning the denial. |
| Restart & C7 transfer | `store.py`, `restart_record.py`, `restart.py`, `transfer.py` | `host.sqlite3` holds strictly restart-operation tables (`drop_legacy_tables`); `transfer_host_at_c7` maps live legacy Claude/Neon rows into `engine.sqlite3` at C7 step 8. |
