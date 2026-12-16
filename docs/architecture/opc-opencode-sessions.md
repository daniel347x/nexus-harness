# OpenCode sessions: native ownership, restart gating, record decoding, and companion callers

**Beacon tag:** `opc-opencode-sessions`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [PTY daemon](opc-pty.md) (`opc-pty`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/opencode_server.py`, `scripts/restart_oc_server.sh`, `scripts/oc_client.py`, `scripts/oc_pack.py`, `scripts/opencode_records.py`, `scripts/oc_seat.py`, `scripts/oc_launch.py`, `scripts/oc_steer.py`, `scripts/oc_chatgpt_accounts.py`, `scripts/engine/operations/{schema,store,fillers}.py`, `scripts/systemd/oc-opencode-restart.{service,timer}`, `scripts/oc_base_warm.py`). Seam `pending final changed-dependency check`: `account-switch [ap:UC8EUD]` (any restart/account coordination overlap).

OpenCode runs as its own WSL background service (`opencode serve`, loopback origin from `config/transport_routes.json` `opencode_base`, Basic auth from `~/.config/opencode/service.json`). Companion scripts address it solely through `scripts/oc_client.py` (mutations/prompts/live probes) and `scripts/opencode_records.py` (pure conversation/usage decoding), while every managed-state fact lives in `engine.sqlite3` (`Room`).

## 1. Creation, native prompt delivery, and pure observation

```mermaid
flowchart TD
    SH["scripts/oc.sh · oc_seat.sh (published snapshot)"]
    SEAT["scripts/oc_seat.py<br/>cmd_create (sessions.label) · cmd_fork · cmd_fork_self<br/>cmd_dispatch · cmd_quick · cmd_resume · cmd_close"]
    LAUNCH["scripts/oc_launch.py · oc_quick.py<br/>programs.birth + Conductor sessions.seat(case 3, M1)"]
    STEER["scripts/oc_steer.py · engine.msg.worker<br/>native delivery='steer' or 'queue' · exact msg_ ID"]
    PACK["scripts/oc_pack.py (stateless library)<br/>manifest compose · warm park · fork_session"]
    CLI["scripts/oc_client.py<br/>config/transport_routes.json origin · Basic auth · cursor paging<br/>oc_create_session · oc_fork · oc_prompt · oc_interrupt<br/>oc_messages · oc_inbox · oc_status · probe_delete"]
    REC["scripts/opencode_records.py (pure decoder)<br/>read_conversation() · read_usage_delta()<br/>used by App, oc_view, and usage_db"]
    CHG["scripts/oc_chatgpt_accounts.py<br/>use_account() · _status_payload()<br/>activates ChatGPT login route via Room + OpenCode"]

    subgraph OC["OpenCode Background Service (127.0.0.1:4096)"]
        API["/api/session · /api/session/ID/{fork,prompt,message,inbox,abort}<br/>/api/session/active · /api/info · /api/mcp"]
        EXEC["RunCoordinator / Execution<br/>native inbox (steer: next step · queue: next turn)<br/>directory plugins C/plugins/*.ts (incl. runon-safeguard.ts)"]
        DB[("OpenCode SQLite store<br/>persistent ses_ records & typed messages")]
    end

    PRX["Payload proxy :4097 (proxy/oc_payload_proxy.py)<br/>prompt-cache control · 429 backoff · proxy_exchanges ledger"]

    SH --> SEAT & LAUNCH & STEER & CHG
    SEAT --> PACK --> CLI
    LAUNCH & STEER & CHG --> CLI
    CLI --> API --> EXEC --> DB
    EXEC --> PRX
    DB --> REC
```

- **Base labels & warming (`I-1`, `F7`):** legacy `seatbases` JSON files are gone; open base labels live on `engine.sqlite3:sessions.label` (partial unique index `idx_sessions_open_label WHERE close_requested_at IS NULL`). Note that `oc_base_warm.py` (`warm_bases` v2) retains and warms **Claude** fork bases (`_require_claude_session`); OpenCode bases use `oc_pack.warm` + `sessions.label` without `warm_bases`.
- **Exact delivery & `I-8`/`I-9`:** OpenCode exposes no per-session OS PID; `Room` records `sessions.engine = 'opencode'` with exact `msg_` prompt IDs matched against native inbox/history, native `delivery = 'queue'` / `'steer'`, and `oc_seat._stop_session_engine` delegating session abort on close.

## 2. Stop-gated OpenCode restart (`F8` · `opencode_server.py` · `oc-opencode-restart.{service,timer}`)

```mermaid
sequenceDiagram
    participant Mgr as role:primary (in-turn caller)
    participant Srv as restart_oc_server.sh / opencode_server.py
    participant Ops as engine.sqlite3 (operations v1)
    participant F8 as F8 X5 Stop Filler (operations/fillers.py)
    participant Unit as oc-opencode-restart.{service,timer} (job:oc-opencode-restart)
    participant OC as OpenCode Service + PTY Daemon

    Mgr->>Srv: restart_oc_server.sh --after-stop --key KEY
    Srv->>Ops: create_opencode_restart_request() -> admission_state='waiting'
    Note over Mgr,F8: Caller finishes turn and runs stop verb (oc.sh card --covers M-n)
    F8->>Ops: X5 promotes requester's 'waiting' request -> 'ready' inside stop tx
    Unit->>Srv: OnUnitActiveSec=60s -> --drain-ready (drain_ready_opencode_restarts)
    Srv->>Ops: mark_interrupted_opencode_restart_runs() (prior started -> 'not known')
    Srv->>Ops: claim_ready_opencode_restart_cohort() -> 1 'started' opencode_restart_runs row
    Srv->>OC: probe_candidate_config() -> install_files() -> replace_service(warm=True, PTY handoff)
    Srv->>Ops: finish_opencode_restart_run() -> terminal outcome (outside restart I/O tx)
```

## 3. Operational controls on `2a578068a`

| Control | Source path | Behavior |
|---|---|---|
| Candidate probe & install | `opencode_server.py::probe_candidate_config`, `install_files` | Validates all 12 `prompt_slots.toml` profiles (`strict=True`), renders 145 agents in memory from `config/agents.toml`, loads `C/plugins` directory package, refuses bad candidate config before touching running service. |
| Stop-gated restart CLI | `restart_oc_server.sh` → `opencode_server.py` | `--after-stop --key KEY`, `--cancel-request ID --reason TEXT`, `--recover-run RUN_ID`, `--request-status [ID]`, `--drain-ready`, `--install-restart-unit` (`scripts/systemd/oc-opencode-restart.{service,timer}`). Read status exclusively via `Room.opencode_restart_request(s)`. |
| ChatGPT account switch | `scripts/oc_chatgpt_accounts.py` | `use_account` / `_status_payload` over `Room` and OpenCode activation routes (zero private switch database). |
| Probe cleanup safety | `oc_client.py::probe_delete` | Checks `_require_unrowed_in_room` before deleting a throwaway probe session so no managed `engine.sqlite3` session can be removed. |
