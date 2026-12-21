# OpenCode sessions: native ownership, restart gating, record decoding, and companion callers

**Beacon tag:** `opc-opencode-sessions`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [PTY daemon](opc-pty.md) (`opc-pty`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** Ground truth Before for `[ap:KAP9LR]` on `d2/followup-awayretry-before` cut from `d2/followup-carrier-integration` `d2f3e6e7c`: §2 documents all current Room OpenCode live reads (`_read_opencode_active`, `_read_opencode_live_state`, `Room.session(live=True)`, `Room.opencode_live_context`, and the absence of any Room per-input `messages.native_id` reader over `/inbox` and `/message`). Preserves Launch Phase B (`[ap:X7XMQ5]` rev 3/4), Programs rev 6 canonical effort / selected-session Location discovery / Model.Ref+204 switch, Context Split A, and published Split B failure router/emitter. Source publication, installation and resident activation remain separate. Existing account-switch seam `[ap:UC8EUD]` retains its own changed-dependency review.

OpenCode runs as its own WSL background service (`opencode serve`, loopback origin from `config/transport_routes.json` `opencode_base`, Basic auth from `~/.config/opencode/service.json`). Companion scripts address it solely through `scripts/oc_client.py` (mutations/prompts/live probes) and `scripts/opencode_records.py` (pure conversation/usage decoding), while every managed-state fact lives in `engine.sqlite3` (`Room`).

## 1. Creation, native prompt delivery, and pure observation

```mermaid
flowchart TD
    SH["scripts/oc.sh · oc_seat.sh (published snapshot)"]
    SEAT["scripts/oc_seat.py<br/>fresh _start_engine_session: directory=cwd, no native parentID<br/>explicit system_prompt -> InstructionEntry before Tx1/M1<br/>native oc_fork --before and warm lifetimes preserved"]
    LAUNCH["oc_launch · oc_quick · oc_step · oc_engine · oc_relay · memory/seats<br/>explicit role directory; managed lineage only in sessions.parent"]
    STEER["scripts/oc_steer.py · engine.msg.worker<br/>native delivery='steer' or 'queue' · exact msg_ ID"]
    PACK["scripts/oc_pack.py (stateless library)<br/>manifest compose · warm park · fork_session"]
    CLI["scripts/oc_client.py<br/>config/transport_routes.json origin · Basic auth · cursor paging<br/>oc_create_session(directory=...) · oc_session · oc_fork(before=...)<br/>oc_switch_model · oc_models · oc_put_instruction_entry (raw status, 204 required)<br/>oc_prompt · oc_interrupt · oc_messages · oc_recent_messages (type=assistant|idle)<br/>oc_inbox · oc_status · probe_delete"]
    REC["scripts/opencode_records.py (pure decoder)<br/>read_conversation() · read_usage_delta()<br/>used by App, oc_view, and usage_db"]
    CHG["scripts/oc_chatgpt_accounts.py<br/>use_account() · _status_payload()<br/>activates ChatGPT login route via Room + OpenCode"]
    CD["oc_launch.CONDUCTOR_CWD<br/>Existing Conductor home choice, named once"]
    WD["oc_seat.QUICK_DIR<br/>Existing quick-worker destination"]
    RUN["oc_quick._run_quick<br/>Read owner destinations before existing preflight<br/>Capture worker_directory for fresh OpenCode create"]
    CHECK["check_runtimes -> validate_quick_runtime<br/>Existing Conductor and optional installed-worker checks only<br/>Required separate directories; optional agent before exact model check"]
    COND["birth_program -> _start_conductor_no_input<br/>POST session: directory = str(CONDUCTOR_CWD)"]

    subgraph OC["OpenCode Background Service (127.0.0.1:4096)"]
        API["POST /api/session: location.directory, no managed parentID<br/>PUT /api/experimental/session/ID/instructions/entries/KEY<br/>Native fork: parent_id=NULL, fork_session_id=source, copied entries<br/>/api/model?location[directory]=… · /api/session/ID · /api/session/ID/{fork,model,prompt,message?type=assistant|idle,inbox,abort}<br/>/api/session/active · /api/info · /api/mcp"]
        DISC["ConfigInstructionPlugin discovers by Location<br/>QUICK_WORKER_DIR outside home -> quick AGENTS.md only<br/>home -> worker AGENTS.md; Manager -> manager-sessions"]
        CATALOG["Native Location middleware<br/>Model and agent services at the explicit directory<br/>No default catalog substitution"]
        EXEC["RunCoordinator / Execution<br/>native inbox (steer: next step · queue: next turn)<br/>directory plugins C/plugins/*.ts (incl. runon-safeguard.ts)"]
        DB[("OpenCode SQLite store<br/>persistent ses_ records & typed messages")]
    end

    PRX["Payload proxy :4097 (proxy/oc_payload_proxy.py)<br/>prompt-cache control · 429 backoff · proxy_exchanges ledger"]

    SH --> SEAT & LAUNCH & STEER & CHG
    SEAT --> PACK --> CLI
    LAUNCH & STEER & CHG --> CLI
    CLI --> API --> DISC --> EXEC --> DB
    EXEC --> PRX
    DB --> REC
    CD & WD --> RUN --> CHECK
    CHECK -->|"oc_models(directory=...) and encoded agent GET"| CLI
    API --> CATALOG
    CD --> COND --> CLI
    RUN --> COND
    RUN -->|"fresh worker: captured worker_directory"| SEAT
```
OpenCode park, resume and model-switch guards (close spec `[ap:8A9S5O]` rev 14). OpenCode parks `everyday` only, never `idle`; its "only when a turn is live" fact is the interrupt's own answer, never a Room turn read. The model-switch guards delegate to Core `sessions.row_is_closed`, so an unparked row keeps the existing no-live-turn switch.

```mermaid
flowchart LR
    RESUME["oc.sh seat resume"] --> AUTH["existing 3-caller authority"] --> BRANCH{"parked_reason?"}
    BRANCH -->|"set"| GUARD["stop guard"] --> UNPARK["sessions.unpark<br/>resume_write_modules; X1 gate while parked<br/>generation=None; no X12 or birth rewrite"]
    BRANCH -->|"null"| REFUSE["not_offered after authority"]
    APPSEND["App POST /api/send"] --> DAN["existing Dan-door authority"] --> UNPARK
    UNPARK --> F3["F3 pool_start_gate resume-from-parked"]
    MODEL["begin/complete_opencode_model_switch"] --> CLOSED{"sessions.row_is_closed?"}
    CLOSED -->|"flag or everyday"| STOP["refuse"]
    CLOSED -->|"idle"| SWITCH["existing two-tx no-live-turn model switch"]
    PARK["sessions.park"] -->|"committed first; only a live turn"| INTERRUPT["oc_interrupt"]
```


- **Base labels & warming (`I-1`, `F7`):** legacy `seatbases` JSON files are gone; open base labels live on `engine.sqlite3:sessions.label` (partial unique index `idx_sessions_open_label WHERE close_requested_at IS NULL AND (parked_reason IS NULL OR parked_reason = 'idle')`, the logical-open predicate: an idle row keeps its label, an everyday-closed row's label may be replaced). Note that `oc_base_warm.py` (`warm_bases` v2) retains and warms **Claude** fork bases (`_require_claude_session`); OpenCode bases use `oc_pack.warm` + `sessions.label` without `warm_bases`.
- **Exact delivery & `I-8`/`I-9`:** OpenCode exposes no per-session OS PID; `Room` records `sessions.engine = 'opencode'` with exact `msg_` prompt IDs matched against native inbox/history, native `delivery = 'queue'` / `'steer'`, and `oc_seat._stop_session_engine` delegating session abort on close.
- **OpenCode effort, fork overrides, selected-session Location discovery & model switch (`[ap:8N52GQ]` rev 6):** `sessions.start` records validated canonical requested `sessions.effort` when sent in `oc_create_session`'s `model.variant` (honestly `NULL` when model/agent has none); every native `oc_fork` inherits `base_row.get("effort")` (`NULL` if parent had `NULL`); explicit `cmd_fork --base --variant <V>` overrides (when `V != base_row.get("effort")`) require recorded base `requested_model` pre-effect (`model_not_known` otherwise) and execute the existing two-tx `begin_opencode_model_switch` → `oc_client.oc_switch_model` → `complete_opencode_model_switch` act inside `dispatch_two_tx`'s existing `try:` strictly after Tx1 and before Tx2 M1 (writing `effort = V` strictly on 2xx, closing/interrupting with zero M1 and `NULL` provenance on failure); desktop OpenCode model discovery resolves the selected session's actual native `Location` via `oc_client.oc_session(sid)["location"]["directory"]` (`GET /api/session/:id`, URL-quoted, zero default timeout, fail-closed `dict` validation) and reads live `GET /api/model?location[directory]=…` through `oc_client.oc_models(directory=...)` (fail-closed `list[dict]` validation, zero default timeout) via stateless `GET /api/opencode/models?id=<sid>` inside `server.py::_opencode_route` (deleting the obsolete default-Location `directory=None` assumption; zero fallback to `process.cwd()`), intersected in `app.js` with `GET /api/app/metadata`'s `models.efforts` (matching OpenCode's per-Location `ModelResolver.withVariant` and `_opencode_model_route`); App `POST /api/opencode/model` (`transcription-pane/server.py::_opencode_model_route`, invoked by desktop `app.js::controlOpenCodeManager` forwarding `selected.variant`) validates `provider/id[#variant]` + optional canonical `variant` pre-Tx1 via `oc_client.parse_model_ref` & `model_catalog.canonical_efforts()`, clears `requested_*` & `effort = NULL` in Tx1, invokes shared `oc_client.oc_switch_model(sid, Model.Ref)` outside SQLite lock (accepting empty `204 No Content` cleanly via `oc_raw`), writes canonical `requested_model` & `effort` strictly on 2xx in Tx2, and maps non-2xx native rejections to `404`/`400`/`503` `opencode_switch_failed` (`503` on transport failure) with `NULL` provenance; OpenCode `--fork-self` and `seat quick --fork-from` inherit parent `effort` unchanged; `sessions.model` stays `NULL` on OpenCode by design (`[ap:JN7YK8]`).
- **Launch Phase B After:** Room-managed fresh creates forward the caller's absolute directory and omit native `parentID`, eliminating native subagent wakes and Location override while retaining Room `sessions.parent`. Native `oc_fork` is unchanged, including explicit `before`, full context, copied entries and top-level fork lineage. An explicit memory system prompt uses `oc_put_instruction_entry(..., "memory-doctrine", ...)`, requiring 204 before Tx1 and M1; a failed PUT leaves no managed row or input and only a best-effort-interrupted empty native remnant. UP-20 pins that experimental route. This source view does not prove Manager activation or provider-bound bytes.
- **Revision 4 private After extension:** each already checked role's decoded model GET directory equals its actual fresh POST `location.directory`; the optional worker agent GET uses the same worker directory. The Conductor uses `CONDUCTOR_CWD`, and the fresh worker reuses `_run_quick`'s captured `worker_directory`. Native forks, previously unchecked routes, allocator attempts, Model.Ref, variant rules and native later errors are unchanged. Catalog observation is not a reservation. No stored OpenCode cwd or Location, fallback catalog, new gate or move is introduced. The selected-session Programs reader and Context extractor remain separate owners. This private source view is neither held main publication nor running adoption proof.

## 2. Live `(b)` OpenCode reads in Room (Before: session-wide turn, context, unanchored idle; no per-input read)

```mermaid
flowchart TB
    subgraph OC_LIVE["OpenCode Native API (:4096 · pinned in oc_upgrade_checks.py UP-03/UP-04/UP-13)"]
        ACT_API["GET /api/session/active<br/>in-memory active session ID map (session-wide only)"]
        INBOX_API["GET /api/session/{id}/inbox via oc_client.oc_inbox<br/>pending unpromoted prompts (currently called only by settle_one, history_trim, smoke;<br/>ZERO Room callers)"]
        MSG_API["GET /api/session/{id}/message?order=desc&type=assistant&limit=10<br/>Session.Message.Assistant (model, finish, error, tokens, time.completed)<br/>GET /api/session/{id}/message?order=desc&type=idle&limit=1<br/>Session.Message.Idle (outcome, error, time.created; unanchored, no seq/native_id)<br/>(seq-ordered unfiltered /message stream is not read by Room)"]
        SESSION_API["GET /api/session/{id} via existing oc_session<br/>validated exact ID · current native location.directory"]
        MOD_API["GET /api/model?location[directory]=… via existing oc_models<br/>native directory unchanged · exact executed (providerID, id) · limit.input & limit.context"]
    end

    subgraph ROOM_A["Single Live (b) Authority · scripts/engine/room.py (never stored in SQLite)"]
        ACT_H["_read_opencode_active()<br/>used by Room.session(live=True) and bulk Room.{programs,sessions,active_sessions,open_sessions}<br/>turn = running | idle | not known (uncorrelated with messages.native_id; blind to inbox)"]
        LIVE_H["_read_opencode_live_state(sid, exclude_message_id, include_idle)<br/>off-snapshot helper behind Room.session(live=True) & Room.opencode_live_context<br/>input + cache.read + cache.write · exact session Location -> scoped oc_models<br/>unanchored last_turn_outcome from n=1 type=idle (or assistant error)<br/>stored OpenCode sessions.{model,context_tokens,context_window,context_at} remain NULL"]
        EXTR["Room.session(sid, live=True) & Room.opencode_live_context(sid, before=...)<br/>NO per-input OpenCode turn reader correlating messages.native_id<br/>(contrast Neon: Room._neon_turn reads current-generation messages.replied_at/reply_error)"]
    end

    subgraph CALLERS_A["Converged Split A Consumers"]
        CS["plugins/context-status.ts<br/>1 door: oc.sh room session --json -> data.live_context<br/>aligned seat_roles.toml roles · standing handover wording · failed last_turn_outcome"]
        FORK["scripts/oc_seat.py<br/>_read_opencode_self_fork_fill_detail -> Room.opencode_live_context (incl. cache.write)<br/>cmd_info projects live_context & last_turn_outcome"]
        G7["scripts/oc_claude.py · oc_ask.py · oc_steer.py (G7)<br/>OpenCode: fraction = tokens / live_context.window (NO profile.window cap)<br/>all 6 direct routes upgrade missing live_context via Room.session(to, live=True)<br/>Claude/Neon window and role composition: opc-context-module.md"]
        STAND["config/standing_roles.toml & scripts/oc_standing.py<br/>validated context_target (Inbox 0.30; Desk/Allocator unset) -> CH-F1-1 at birth<br/>oc.sh inbox_agent wording · holder() displays live_context & last_turn_outcome"]
        DISP["Display pass-throughs<br/>oc_room.py session text · transcription-pane/{standing_agents,claude_live}.py"]
    end

    ACT_API --> ACT_H --> EXTR
    MSG_API --> LIVE_H
    SESSION_API -- "exact current directory" --> LIVE_H
    LIVE_H -- "explicit native directory only" --> MOD_API
    MOD_API -- "scoped limit or reasoned unknown" --> LIVE_H
    LIVE_H --> EXTR
    INBOX_API -. "unwired in Room today" .-> EXTR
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

## 5. Where the OpenCode server is started, and its cgroup

Companion-owned starts converge on `opencode_server.start_service` and one fixed `oc-opencode.service` under `engine-room.slice` (`[ap:7A95H3]` rev 1). The unit is installed before any old-server stop and is never enabled. OpenCode's own readiness runs inside its ExecStart; no caller-owned production starter remains.

```mermaid
flowchart TB
    CALLERS["restart_oc_server.sh modes · oc_upgrade.sh · c7_rollback.sh<br/>oc-opencode-restart --drain-ready"]
    BOOT["start_after_reboot.sh -> --start<br/>existing server: check only; absent: install and start"]
    RS["replace_service · install unit first<br/>old stop: stop_service_warm or opencode service stop"]
    OWN["start_service: sudo -n systemctl start oc-opencode.service<br/>one unit_state + one /api/info read<br/>MainPID == api pid and cgroup(MainPID) == ControlGroup"]
    UNIT["oc-opencode.service · engine-room.slice<br/>Type=notify · KillMode=process · Restart=no"]
    US["--unit-start: native service start (service_env, 120 s)<br/>MAINPID=api pid, READY=1"]
    SRV["opencode serve --service + MCP children (+ pty daemon it forks)"]
    CLIENT["raw native start or client autostart while absent<br/>manual bypass: owner reports a mismatch, never stops it"]
    CALLERS --> RS --> OWN --> UNIT --> US --> SRV
    BOOT --> OWN
    CLIENT -.-> OWN
```

| Companion caller's cgroup | The new server's cgroup |
|---|---|
| `engine-room-tools.slice` or below | systemd's actual `ControlGroup` for `oc-opencode.service` |
| an `oc-neon-*.scope` | the same OpenCode unit, never the Neon scope |
| `oc-opencode-restart.service` (the drain) | the same OpenCode unit, outside the drain's `KillMode=control-group` |
| `/non-systemd` or `/init.scope` | the same OpenCode unit |

The kernel's `0::` membership must equal systemd's actual `ControlGroup`; no path is constructed. A failed or timed-out native start maps to the existing exceptions, and an incomplete read remains not known; nothing retries or stops a foreign server. `KillMode=process` preserves MCP children and a forked PTY daemon across main-process replacement. An already-existing PTY daemon stays where it was and is re-adopted through today's ticket (`opc-pty.md` §1).

The supported manual start is `restart_oc_server.sh --start`. Raw native `service start|restart` and native client autostart while the server is absent remain upstream manual bypasses. The owner detects, but does not prevent or repair, that placement. Upgrade smoke reads use non-autostarting `oc_client.oc_info`; only the isolated handoff check supplies its own `start_fn`.
