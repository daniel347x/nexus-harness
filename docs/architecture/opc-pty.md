# The OpenCode PTY daemon and the warm shell handoff

**Beacon tag:** `opc-pty`. Related: `opc-opencode-sessions`
([diagram](opc-opencode-sessions.md), diagram 3: identity, transport and service
replacement) and `opc-runtime-code` for how the restart script itself is loaded.

**Scope:** the shared shell-host process OpenCode runs for every OpenCode shell
(`opencode-pty daemon`), what this repository does with it (only the warm handoff
across an OpenCode restart, the tripwire's exemption and the checks), and what nothing
does with it (supervise, measure or release it). The daemon's own source is upstream
OpenCode; only the pinned excerpts under `scripts/fixtures/upgrade_source/` are here.

## Processes and ownership

```mermaid
flowchart TD
    Service["opencode serve (the OpenCode service, port 4096)<br/>registration: ~/.local/state/opencode/service.json"]
    PtySvc["PersistentPty service inside the server<br/>(upstream core/src/shell.ts)"]
    Daemon["opencode-pty daemon<br/>~/.cache/opencode/bin/opencode-pty/‹version›/<br/>parent: init, not the service<br/>runtime dir ~/.local/state/opencode/pty/‹name›/<br/>(service.lock, service.json: socket, token, instance_id)"]
    Sock["Unix socket /tmp/opencode-pty-‹uid›/‹hash›.sock"]
    Shells["every OpenCode shell (bash tool, background jobs)<br/>stdout/stderr pipes held by the daemon"]
    Out["~/.local/share/opencode/shell/‹session›/sh_‹id›.out<br/>(kept after session DELETE)"]
    Ours["opencode-companion: no unit, no config,<br/>no start, stop, signal or health check"]

    Service --> PtySvc
    PtySvc -- "starts on the first local shell" --> Daemon
    PtySvc <-- "connects" --> Sock
    Daemon --- Sock
    Daemon --> Shells --> Out
    Ours -.-> Service
```

The daemon outlives every OpenCode restart: the restart signals only the service
process, and the daemon is re-adopted by the next server through the handoff below.

## The warm restart: one ticket, 120 seconds

```mermaid
sequenceDiagram
    participant R as restart_oc_server.sh → opencode_server.main
    participant S as old OpenCode service
    participant F as service.json.pty-handoff
    participant N as new OpenCode service
    participant P as opencode-pty daemon
    R->>R: clean_env (drop the caller's session identity)
    R->>S: POST /api/experimental/persistent-pty/handoff (request_pty_handoff)
    S-->>R: {directory, instanceID, ticket, expiresAt} or null
    R->>S: GET /api/experimental/job?kind=shell (running_shell_jobs)
    R->>S: SIGTERM by pidfd, wait for exit (stop_service_warm)
    Note over S,P: handoffPrepared(): the old server leaves its shells running
    R->>R: ensure_service_settings (opencode service set …)
    R->>F: publish_pty_handoff (0600, atomic, refuses an expired ticket)
    R->>N: opencode service start
    N->>F: read the ticket (OPENCODE_PTY_HANDOFF)
    N->>P: reattach with ticket + instanceID; shells keep running
    R->>N: report_handoff: every handed job listed again (≤ 30 s)
```

`replace_service` holds this order. With no ticket (no route, `null`, a refusal, a
timeout, an expired ticket) the same stop and start run without it: the outgoing
server stops the shells it owns, their completion notices are lost, and
`sweep_strands` (with the `oc.sh strands` timer) wakes their idle owners.

## Who else touches it

| Code | What it does with the daemon |
|---|---|
| `oc_tripwire.plan_freeze` (`DEFAULT_SESSION_PASSTHROUGH`) | a halt freezes the daemon's children, never the daemon, so OpenCode can still end them |
| `oc_upgrade_checks.check_pty_handoff` | static pins on the upstream route, ticket schema, sidecar file and "leave handed shells running" code before an upgrade |
| `oc_warm_handoff_check.main` | live proof on a throwaway service that a shell survives a restart and its completion notice arrives |
| `opencode_probe.process_sample` | measures the daemon as a shared parent outside the service tree (memory, descriptors) |
| `claude_headless.launch.sanitize_environment` | strips a stale `OPENCODE_PTY_HANDOFF` from Claude host children |

## What grows, and what releases it

- Grows with shells ever run, not shells running: open pipe descriptors, threads and
  resident memory (observed about 1.75 GiB, about 1,500 descriptors and threads after
  six days, two live shells), and the `.out` files.
- A shell ends by finishing, by `DELETE /api/shell/‹id›`, by a job cancel, by its
  session's DELETE, or by a restart without a ticket. Archiving a session ends nothing.
- Nothing in this repository or in its timers stops, restarts, measures or reports the
  daemon, and nothing removes its runtime directory or the `.out` files. Its memory and
  descriptors are released only when the process exits, which no code path asks for.
