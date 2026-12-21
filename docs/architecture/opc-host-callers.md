# Host callers, engine readers, and telemetry surfaces

**Beacon tags:** `opc-host-callers`, `opc-seat-lifecycle`, `opc-engine`, `opc-manager`, `opc-pane`.
**Related diagrams:** [host core](opc-host-core.md) (`opc-host-core`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`), [Manager](opc-manager.md) (`opc-manager`), [App surface](opc-app-surface.md) (`opc-app-surface`), [context module](opc-context-module.md) (bound context read, recorded sizes and send-time G7).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_{seat,steer,ask,tripwire,login_watch,session_recover,seal,telemetry,vitals}.py`, `scripts/agy_context_mcp.py`, `scripts/claude_headless/{agy_hooks,metrics}.py`, `transcription-pane/{server,claude_live,claude_launch,pane_telemetry,pane_sampler}.py`, `transcription-pane/static/m.js`; includes Wave 29/30 K2e, H6, and Unit 4 Chain 1 chunks 2–3). Seams `pending final changed-dependency check`: `Unit 4 Chain 1 chunk 1 [ap:A8I9P0]`, `B1 C3`, `account-switch [ap:UC8EUD]`, and `retained seams [ap:OG7C7M]`. The `oc_login_watch.py` and `server.py` `/api/usage` entries in §1 and §2 were re-checked against the current source at `97c972d16`.

Every caller separates **state reads** (always `engine.sqlite3` through `Room`, `I-4`) from **engine actuation** (Claude/Neon Unix IPC via `claude_headless/client.py`, or OpenCode HTTP via `oc_client.py`). No caller uses host RAM, Workflowy notes, or process scans as a substitute for `Room`.

## 1. CLI, system-job, and Manager App callers of `Room` and the two engine hosts

```mermaid
flowchart LR
    subgraph CLI["CLI & System-Job Callers (scripts/)"]
        SEAT["oc_seat.py (K2 L1 + K2e)<br/>create · fork · dispatch · quick · resume · close · cancel<br/>state · info · list · socket · forks · resolve · report"]
        MSG["oc_steer.py · oc_ask.py (Unit 4 C1c)<br/>Mail.send + Room.message / answers_for observers<br/>(zero check-answer/check-model/fallback-program/note flags)"]
        SEAL["oc_seal.py<br/>programs.seal -> oc_seal.finish -> oc_seat._stop_session_engine"]
        JOBS["SO_PEERPIDFD-attested system jobs<br/>oc_tripwire.py (interrupt_all)<br/>oc_login_watch.py run_once (use_account · resume via oc_seat.resume_session · Mail.send notices)<br/>oc_session_recover.py (recovery=True resume)"]
        TEL["oc_telemetry.py · oc_vitals.py<br/>read-only metrics & health telemetry (Room + engine decoders)"]
        USAGE["oc_usage.py (oc.sh usage)<br/>Room.login_selection + per-account auth status and bound reads"]
    end

    subgraph APP["Manager App Callers (:9911 · transcription-pane/)"]
        SRV["server.py (90 /api/* routes + in-process manager-v2)<br/>+ static/m.js (phone shell, /api/send, /api/v2/*)"]
        CLIVE["claude_live.py (stateless per-request)<br/>ClaudeFacade · PaneHostClient · PaneManagerClient<br/>room_session() · room_open_managers() · shared_history_read()"]
        CLAUNCH["claude_launch.py (POST /api/launch-manager · launch-defaults)<br/>pane_telemetry.py · pane_sampler.py"]
    end

    subgraph AGY["Neon Context & Hook Callers"]
        AGYM["agy_context_mcp.py (bound native context_status MCP)<br/>shared claude_context_mcp tool_result -> bound_call<br/>I-3 check_caller + Room.session(live=False)"]
        AGYH["claude_headless/agy_hooks.py<br/>native hook callback bridge"]
    end

    subgraph AUTH["Authoritative Targets"]
        ROOM[("engine.sqlite3 · Room (I-4 · 135 methods)<br/>sole managed-state reader")]
        CHOST["Claude & Neon Host (Unix IPC · host.py)<br/>SO_PEERCRED + SO_PEERPIDFD · metrics.py"]
        OCHOST["OpenCode Service (:4096 · oc_client.py)"]
        PROV["Anthropic GET /api/oauth/profile + /api/oauth/usage<br/>accounts.read_bound_usage_and_profile · one 60 s memo per stored token"]
    end

    SEAT & MSG & SEAL & JOBS & TEL & USAGE --> ROOM
    SEAT & SEAL & JOBS --> CHOST
    SEAT & SEAL --> OCHOST
    JOBS & USAGE --> PROV
    SRV --> CLIVE & CLAUNCH
    SRV -- "GET /api/usage: one oc.sh usage --json child per request" --> USAGE
    CLIVE & CLAUNCH --> ROOM & CHOST
    AGYM --> ROOM
    AGYH --> CHOST
```

The bound context tool returns recorded context columns through one read-only
Room snapshot, not a host context RPC and not a G7 evaluation. The native hook
bridge remains a separate host caller. Their context ownership and the
recorded-versus-effective denominators are drawn in the
[context module](opc-context-module.md).

## 2. Caller authority matrix (`2a578068a`)

| Caller | Managed state read | Engine/host write or RPC | Attestation |
|---|---|---|---|
| `oc_seat.py` / `oc_seal.py` | `Room.session`, `Room.running_sessions`, `Room.program`; the seal preview also pages `Room.stopped_sessions(program=…)`. `oc_seat.py` uses `Room.running_sessions` for OpenCode pool-start and caller's `manager_fork` running-session counts | `launch`, `fork`, `resume`, `close_session`, `antigravity`, OpenCode HTTP | `I-3` caller identity (`sessions.check_caller`) |
| `oc_steer.py` / `oc_ask.py` | `Room.session`, `Room.seat`, `Room.seat_by_number`, `Room.message`, `Room.answers_for` | None directly (writes `messages` via `Mail.send`; `Keeper` delivers) | `I-3` + validated `--tripwire`/`--desk NNN`/`--allocator` |
| `oc_tripwire.py` | `Room` / `halt.lock` | `Host.interrupt_all` (Claude only; Neon answers honest `not_available`) | `SO_PEERPIDFD` `job:oc-tripwire` |
| `oc_login_watch.py` (`run_once`, every 15 min) | `Room.login_signins`, `Room.login_selection` (again after each switch), `Room.running_sessions(engine='claude', login=…, live=False)`, `Room.recovery_work`, and `Room.program` cached per pass; through `oc_seat.resume_session`: `Room.session`, `Room.program`; `status`: `Room.login_watch_health` | `Store.write('login')` (`login_watch_registry` / `login_watch_health`); selected-login switch first via `Host.use_account`; hard-tier eligible live work only via `oc_seat.resume_session` → host `resume` (`expect_login`, `expect_generation`, `live_replacement=True`); `Mail.send` keyed notices to `role:inbox` only, no post-resume input (atomic carries and `Mail.step` continue work); per enrolled login `claude auth status --json` and the classified bound provider read | `SO_PEERPIDFD` `job:oc-login-watch` (`use_account` at the host; authority first and `session_stopped` refusal for `login_resume` in `resume_session`) |
| `oc_session_recover.py` | `Room` (`recovery_work`) | `Host.resume(recovery=True)` / `antigravity(resume)` | `SO_PEERPIDFD` `job:oc-session-recover` |
| `claude_live.py` / `server.py` | `app_room_hub.open_room()` per request; `GET /api/usage` instead spawns one `oc.sh usage --json [--account]` child per request, whose `Room.login_selection` and provider reads run in that child | `PaneHostClient` / `PaneManagerClient` (`send`, `interrupt`, `effort`, `launch`, `close`) | `app:oc-manager-app` + verified Dan door (`is_dan_door`) |
| `oc_usage.py` (`oc.sh usage`) | `Room.login_selection` through a short `Store.reader()` | None; per enrolled Claude login `claude auth status --json` and the bound provider read (shared 60 s memo), plus ChatGPT and registered providers | None (read-only CLI) |
| `agy_context_mcp.py` / `claude_context_mcp.py` | Shared `bound_call`: `Room.session(live=False)` in the same read snapshot as caller verification | None; no host socket or profile evaluation | Bound startup identity, generation and private binding verified by `sessions.check_caller` |
