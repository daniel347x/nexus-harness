# The OpenCode PTY daemon and the warm shell handoff

**Beacon tag:** `opc-pty`.
**Related diagrams:** [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [tripwire](opc-tripwire.md) (`opc-tripwire`).
**Status:** Reconciled against merged `2a578068a` source (`scripts/opencode_server.py`, `scripts/oc_tripwire.py`, `scripts/oc_upgrade_checks.py`, `scripts/oc_warm_handoff_check.py`, `scripts/lifecycle_probes/opencode_probe.py`, `scripts/claude_headless/launch.py`).

**Scope:** the shared shell-host process OpenCode runs for every OpenCode shell (`opencode-pty daemon`), what this repository does with it (only the warm handoff across an OpenCode restart, environment sanitization, upgrade checks, and probe sampling), and what releases it: OpenCode's own hourly shell-output cleanup, never this repository.

## 1. Processes and ownership

```mermaid
flowchart TD
    Service["opencode serve (OpenCode background service, port 4096)<br/>registration: ~/.local/state/opencode/service.json"]
    PtySvc["PersistentPty service inside the server<br/>(upstream core/src/shell.ts)"]
    Daemon["opencode-pty daemon<br/>~/.cache/opencode/bin/opencode-pty/‹version›/<br/>parent: init, not the service<br/>runtime dir ~/.local/state/opencode/pty/‹name›/<br/>(service.lock, service.json: socket, token, instance_id)"]
    Sock["Unix socket /tmp/opencode-pty-‹uid›/‹hash›.sock"]
    Shells["every OpenCode shell (bash tool, background jobs)<br/>stdout/stderr pipes held by the daemon"]
    Out["~/.local/share/opencode/shell/*/sh_‹id›.out<br/>(outlive session DELETE; removed after 7 days)"]
    Clean["shell-output-cleanup (upstream core/src/shell.ts)<br/>hourly in server: deletes .out past 7 days by mtime,<br/>pty.terminatePipe on finished shells past 7 days"]
    Ours["opencode-companion: server unit uses KillMode=process<br/>no daemon lifecycle owner, config, stop, signal or recycle"]

    Service --> PtySvc
    PtySvc -- "starts on first local shell" --> Daemon
    PtySvc <-- "connects" --> Sock
    Daemon --- Sock
    Daemon --> Shells --> Out
    PtySvc --> Clean
    Clean -- "delete" --> Out
    Clean -- "terminatePipe" --> Daemon
    Ours -.-> Service
```

The daemon outlives a handed OpenCode restart: the restart signals only the service process, and the daemon is re-adopted by the next server through the handoff below. Newly forked daemons inherit `oc-opencode.service`; an existing daemon stays in its original cgroup.

## 2. The warm restart: one ticket, 120 seconds

```mermaid
sequenceDiagram
    participant R as restart_oc_server.sh -> opencode_server.main
    participant S as old OpenCode service
    participant F as service.json.pty-handoff
    participant N as new OpenCode service
    participant P as opencode-pty daemon
    R->>R: install oc-opencode.service before any stop
    R->>S: POST /api/experimental/persistent-pty/handoff (request_pty_handoff)
    S-->>R: {directory, instanceID, ticket, expiresAt} or null
    R->>S: GET /api/experimental/job?kind=shell (running_shell_jobs)
    R->>S: SIGTERM by pidfd, wait for exit (stop_service_warm)
    Note over S,P: handoffPrepared(): old server leaves shells running
    R->>R: ensure_service_settings (opencode service set ...)
    R->>F: publish_pty_handoff (0600, atomic, refuses expired ticket)
    R->>N: start_service -> oc-opencode.service -> native service start (service_env)
    N->>F: read ticket (OPENCODE_PTY_HANDOFF)
    N->>P: reattach with ticket + instanceID; shells keep running
    R->>N: report_handoff: handed jobs listed again (<= 30 s)
```

`opencode_server.replace_service` holds this order. With no ticket (no route, `null`, a refusal, a timeout, or an expired ticket), the same stop and start run without it: the outgoing server cancels the shells it owns, `replace_service` prints `no PTY handoff (<why>). In-flight shells are cancelled and may need to be redone.`, and any session whose work stalls or awaits follow-up surfaces through Destination 2 first-class `Room` / `oc.sh ring` / session deadline supervision (retired strand-sweeper timers are gone).

## 3. Who else touches the daemon boundary

| Code | What it does with the daemon boundary |
|---|---|
| `scripts/oc_tripwire.py::freeze_scopes` | Freezes ONLY leaf `engine-room-tools-*.slice/oc-mem-*.scope` cgroups on halt (never freezes the `opencode-pty` daemon itself or parent `engine-room-tools.slice`). |
| `scripts/oc_upgrade_checks.py::check_pty_handoff` | Static pins on the upstream route, ticket schema, sidecar file, and "leave handed shells running" behavior before an upgrade. |
| `scripts/oc_warm_handoff_check.py::main` | Live proof on a throwaway service that a shell survives a restart and its completion notice arrives. |
| `scripts/lifecycle_probes/opencode_probe.py::process_sample` | Measures the daemon as a shared parent outside the service tree (memory, descriptors). |
| `scripts/claude_headless/launch.py::sanitize_environment` | Strips any stale `OPENCODE_PTY_HANDOFF` from Claude host children. |

## 4. What grows, and what releases it

- Growth scales with shells run within the last 7 days (pipe descriptors, threads, resident memory, and `.out` files under `~/.local/share/opencode/shell/`).
- A shell ends by finishing, `DELETE /api/shell/‹id›`, job cancel, session `DELETE`, or a restart without a ticket; session `DELETE` leaves `.out` files until OpenCode's hourly `shell-output-cleanup` drops files past 7 days by mtime and calls `pty.terminatePipe` (up to 25 exited shells kept in memory for results).
- Nothing in `opencode-companion` or its systemd timers stops, restarts, or recycles `opencode-pty`, nor removes its runtime directory or `.out` files.
