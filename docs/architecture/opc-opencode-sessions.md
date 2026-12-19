# OpenCode sessions: native ownership, restart gating, record decoding, and companion callers

**Beacon tag:** `opc-opencode-sessions`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [PTY daemon](opc-pty.md) (`opc-pty`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/opencode_server.py`, `scripts/restart_oc_server.sh`, `scripts/oc_client.py`, `scripts/oc_pack.py`, `scripts/opencode_records.py`, `scripts/oc_seat.py`, `scripts/oc_launch.py`, `scripts/oc_steer.py`, `scripts/oc_chatgpt_accounts.py`, `scripts/engine/operations/{schema,store,fillers}.py`, `scripts/systemd/oc-opencode-restart.{service,timer}`, `scripts/oc_base_warm.py`). Before grounding updated at `64af68c13` with a narrow current-carriage note on live `parentID`/omitted-`directory` session creation and OpenCode `v2.5.1`'s unwired `instructions/entries/:key` endpoint (no proposed carriage fix drawn as live). Updated for `[ap:OTCZEW]` rev 4 Split A (`scripts/engine/room.py` ONE live `(b)` OpenCode context & turn-outcome extractor, `plugins/context-status.ts`, `scripts/oc_seat.py` self-fork delegation & `cmd_info`, `scripts/oc_claude.py`/`oc_ask.py`/`oc_steer.py` exact OpenCode G7 native denominator & 6 direct routes, `config/standing_roles.toml` + `scripts/oc_standing.py` birth `context_target` via `CH-F1-1`, `scripts/oc_room.py`, `transcription-pane/{standing_agents,claude_live}.py`, and `scripts/oc_upgrade_checks.py` Split A OpenAPI pins; unbuilt Split B `turn-failure-notice.ts` / `messages.emit_turn_failure_notice` are not drawn as live). §1 OpenCode effort, executed fork `--variant` override, selected-session native `Location` discovery (`oc_session` → `oc_models(directory=...)`), and `Model.Ref`/`204` switch updates applied in place for `[ap:8N52GQ]` rev 6 (building on accepted Phase A `7c99f3e8f` and preserving the live Before carriage note verbatim). Seam `pending final changed-dependency check`: `account-switch [ap:UC8EUD]` (any restart/account coordination overlap).

OpenCode runs as its own WSL background service (`opencode serve`, loopback origin from `config/transport_routes.json` `opencode_base`, Basic auth from `~/.config/opencode/service.json`). Companion scripts address it solely through `scripts/oc_client.py` (mutations/prompts/live probes) and `scripts/opencode_records.py` (pure conversation/usage decoding), while every managed-state fact lives in `engine.sqlite3` (`Room`).

## 1. Creation, native prompt delivery, and pure observation

```mermaid
flowchart TD
    SH["scripts/oc.sh · oc_seat.sh (published snapshot)"]
    SEAT["scripts/oc_seat.py<br/>cmd_create (sessions.label) · cmd_fork · cmd_fork_self<br/>cmd_dispatch · cmd_quick · cmd_resume · cmd_close"]
    LAUNCH["scripts/oc_launch.py · oc_quick.py<br/>programs.birth + Conductor sessions.seat(case 3, M1)"]
    STEER["scripts/oc_steer.py · engine.msg.worker<br/>native delivery='steer' or 'queue' · exact msg_ ID"]
    PACK["scripts/oc_pack.py (stateless library)<br/>manifest compose · warm park · fork_session"]
    CLI["scripts/oc_client.py<br/>config/transport_routes.json origin · Basic auth · cursor paging<br/>oc_create_session · oc_session · oc_fork · oc_switch_model · oc_models<br/>oc_prompt · oc_interrupt · oc_messages · oc_recent_messages (type=assistant|idle)<br/>oc_inbox · oc_status · probe_delete"]
    REC["scripts/opencode_records.py (pure decoder)<br/>read_conversation() · read_usage_delta()<br/>used by App, oc_view, and usage_db"]
    CHG["scripts/oc_chatgpt_accounts.py<br/>use_account() · _status_payload()<br/>activates ChatGPT login route via Room + OpenCode"]

    subgraph OC["OpenCode Background Service (127.0.0.1:4096)"]
        API["/api/model?location[directory]=… · /api/session · /api/session/ID · /api/session/ID/{fork,model,prompt,message?type=assistant|idle,inbox,abort}<br/>/api/session/active · /api/info · /api/mcp<br/>/api/experimental/session/ID/instructions/entries/KEY (v2.5.1; unwired in oc_client)"]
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
- **OpenCode effort, fork overrides, selected-session Location discovery & model switch (`[ap:8N52GQ]` rev 6):** `sessions.start` records validated canonical requested `sessions.effort` when sent in `oc_create_session`'s `model.variant` (honestly `NULL` when model/agent has none); every native `oc_fork` inherits `base_row.get("effort")` (`NULL` if parent had `NULL`); explicit `cmd_fork --base --variant <V>` overrides (when `V != base_row.get("effort")`) require recorded base `requested_model` pre-effect (`model_not_known` otherwise) and execute the existing two-tx `begin_opencode_model_switch` → `oc_client.oc_switch_model` → `complete_opencode_model_switch` act inside `dispatch_two_tx`'s existing `try:` strictly after Tx1 and before Tx2 M1 (writing `effort = V` strictly on 2xx, closing/interrupting with zero M1 and `NULL` provenance on failure); desktop OpenCode model discovery resolves the selected session's actual native `Location` via `oc_client.oc_session(sid)["location"]["directory"]` (`GET /api/session/:id`, URL-quoted, zero default timeout, fail-closed `dict` validation) and reads live `GET /api/model?location[directory]=…` through `oc_client.oc_models(directory=...)` (fail-closed `list[dict]` validation, zero default timeout) via stateless `GET /api/opencode/models?id=<sid>` inside `server.py::_opencode_route` (deleting the obsolete default-Location `directory=None` assumption; zero fallback to `process.cwd()`), intersected in `app.js` with `GET /api/app/metadata`'s `models.efforts` (matching OpenCode's per-Location `ModelResolver.withVariant` and `_opencode_model_route`); App `POST /api/opencode/model` (`transcription-pane/server.py::_opencode_model_route`, invoked by desktop `app.js::controlOpenCodeManager` forwarding `selected.variant`) validates `provider/id[#variant]` + optional canonical `variant` pre-Tx1 via `oc_client.parse_model_ref` & `model_catalog.canonical_efforts()`, clears `requested_*` & `effort = NULL` in Tx1, invokes shared `oc_client.oc_switch_model(sid, Model.Ref)` outside SQLite lock (accepting empty `204 No Content` cleanly via `oc_raw`), writes canonical `requested_model` & `effort` strictly on 2xx in Tx2, and maps non-2xx native rejections to `404`/`400`/`503` `opencode_switch_failed` (`503` on transport failure) with `NULL` provenance; OpenCode `--fork-self` and `seat quick --fork-from` inherit parent `effort` unchanged; `sessions.model` stays `NULL` on OpenCode by design (`[ap:JN7YK8]`).
- **Live Before session-creation carriage seam (`64af68c13`):** `oc_seat._start_engine_session` (`scripts/oc_seat.py:1871–1877`) and `oc_launch._start_conductor_no_input` (`scripts/oc_launch.py:317–322`) currently pass native `parentID` via `_opencode_native_parent(parent)` (`scripts/oc_seat.py:1050–1053`, except `role == "manager_sub"` in `_start_engine_session`) and omit `directory=` (dropping `cwd` and `system_prompt` on OpenCode). In OpenCode `v2.5.1`, passing `parentID` on `POST /api/session` silently discards `location` (`packages/server/src/handlers/session.ts:138–140`) and causes native subagent completion to inject `<background-result kind="subagent">` wakes into the parent outside Room (`packages/core/src/session/execution/subagent-report.ts:157–216`, `subagent-completion.ts:84–93`). By contrast, `oc_client.oc_fork` (`scripts/oc_client.py:472–473` → `POST /api/session/:id/fork`) projects `parent_id = NULL`, `fork_session_id = parent`, and copied `instructionEntries` (`packages/core/src/session/projector.ts:187–188, 216–217`) without emitting `<background-result>`. OpenCode `v2.5.1`'s `PUT /api/experimental/session/:sessionID/instructions/entries/:key` (`packages/protocol/src/groups/session.ts:722–739`, `handlers/session.ts:641–647`) is not yet called by `oc_client.py` at `64af68c13`.

## 2. Live `(b)` OpenCode context truth & converged Split A callers (`[ap:OTCZEW]` Split A)

```mermaid
flowchart TB
    subgraph OC_LIVE["OpenCode Native API (:4096 · pinned in oc_upgrade_checks.py UP-03/UP-04/UP-13)"]
        MSG_API["GET /api/session/{id}/message?order=desc&type=assistant&limit=10<br/>Session.Message.Assistant (model, finish, error, tokens, time.completed)<br/>GET /api/session/{id}/message?order=desc&type=idle&limit=1<br/>Session.Message.Idle (outcome, error, time.created)"]
        SESSION_API["GET /api/session/{id} via existing oc_session<br/>validated exact ID · current native location.directory"]
        MOD_API["GET /api/model?location[directory]=… via existing oc_models<br/>native directory unchanged · exact executed (providerID, id) · limit.input & limit.context"]
    end

    subgraph ROOM_A["Single Live (b) Authority · scripts/engine/room.py (never stored in SQLite)"]
        EXTR["Room.session(sid, live=True) & Room.opencode_live_context(sid, before=...)<br/>off-snapshot: bounded assistant + optional idle, exact native session, then scoped catalog<br/>bulk gains zero per-session context HTTP; existing batched active observation unchanged<br/>input + cache.read + cache.write · existing positive input/context rule<br/>same live_context; partial tokens/model/time survive unavailable Location or limits<br/>current Location is not historical assistant attribution; independent last_turn_outcome<br/>stored OpenCode sessions.{model,context_tokens,context_window,context_at} remain NULL"]
    end

    subgraph CALLERS_A["Converged Split A Consumers"]
        CS["plugins/context-status.ts<br/>1 door: oc.sh room session --json -> data.live_context<br/>aligned seat_roles.toml roles · standing handover wording · failed last_turn_outcome"]
        FORK["scripts/oc_seat.py<br/>_read_opencode_self_fork_fill_detail -> Room.opencode_live_context (incl. cache.write)<br/>cmd_info projects live_context & last_turn_outcome"]
        G7["scripts/oc_claude.py · oc_ask.py · oc_steer.py (G7)<br/>OpenCode: fraction = tokens / live_context.window (NO profile.window cap)<br/>all 6 direct routes upgrade missing live_context via Room.session(to, live=True)<br/>Claude/Neon stored-column min(window, prof_win) & overrides preserved"]
        STAND["config/standing_roles.toml & scripts/oc_standing.py<br/>validated context_target (Inbox 0.30; Desk/Allocator unset) -> CH-F1-1 at birth<br/>oc.sh inbox_agent wording · holder() displays live_context & last_turn_outcome"]
        DISP["Display pass-throughs<br/>oc_room.py session text · transcription-pane/{standing_agents,claude_live}.py"]
    end

    MSG_API --> EXTR
    SESSION_API -- "exact current directory" --> EXTR
    EXTR -- "explicit native directory only" --> MOD_API
    MOD_API -- "scoped limit or reasoned unknown" --> EXTR
    EXTR --> CS & FORK & G7 & STAND & DISP
```

## 3. Stop-gated OpenCode restart (`F8` · `opencode_server.py` · `oc-opencode-restart.{service,timer}`)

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

## 4. Operational controls (incl. Split A)

| Control | Source path | Behavior |
|---|---|---|
| Candidate probe & install | `opencode_server.py::probe_candidate_config`, `install_files` | Validates all 12 `prompt_slots.toml` profiles (`strict=True`), renders 145 agents in memory from `config/agents.toml`, loads `C/plugins` directory package, refuses bad candidate config before touching running service. |
| Native contract upgrade pins | `scripts/oc_upgrade_checks.py` (`UP-04`, `UP-13`) | Reference-resolved OpenAPI pins protecting type-filtered `GET /api/session/{sessionID}/message` (`assistant`/`idle`), `Session.Message.Assistant.{model,finish,error,tokens}`, `Session.Message.Idle.{outcome,error}`, `Session.StructuredError`, and `GET /api/model` `Model.Info.limit.{context,input}`. |
| Stop-gated restart CLI | `restart_oc_server.sh` → `opencode_server.py` | `--after-stop --key KEY`, `--cancel-request ID --reason TEXT`, `--recover-run RUN_ID`, `--request-status [ID]`, `--drain-ready`, `--install-restart-unit` (`scripts/systemd/oc-opencode-restart.{service,timer}`). Read status exclusively via `Room.opencode_restart_request(s)`. |
| ChatGPT account switch | `scripts/oc_chatgpt_accounts.py` | `use_account` / `_status_payload` over `Room` and OpenCode activation routes (zero private switch database). |
| Probe cleanup safety | `oc_client.py::probe_delete` | Checks `_require_unrowed_in_room` before deleting a throwaway probe session so no managed `engine.sqlite3` session can be removed. |
