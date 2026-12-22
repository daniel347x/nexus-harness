# OpenCode sessions: native ownership, restart gating, record decoding, and companion callers

**Beacon tag:** `opc-opencode-sessions`.
**Related diagrams:** [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [PTY daemon](opc-pty.md) (`opc-pty`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** After `[ap:KAP9LR]` rev 1 over Before `978a31df3` and carrier integration `d2f3e6e7c` plus locked `[ap:7VG0E5]` rev 2 (`[ap:3DT500]`, lock `[ap:RJDWX3]`): §2 adds `Room.opencode_input_turn(message_id)`, reading inbox first and correlating `messages.native_id` with the descending native message stream outside the state snapshot, and gates session-wide `last_turn_outcome` and `idle_since` in `Room.session` / `_project_session_view` strictly on `UP-04` `turn` (`running` → `None` with `include_idle=False`, `not known` → `not_known` / `None` with `include_idle=False`, `idle` → newest `SessionMessage.Idle` with one Tolerated line for shutdown-without-idle). Preserves Programs rev 6 canonical effort / selected-session Location discovery / Model.Ref+204 switch, Context Split A, and published Split B failure router/emitter, and carries `[ap:B4PRIO]` rev 2.1 role-matched launch doctrine through the one native `launch-doctrine` InstructionEntry owner with the shared outside-home worker Location. **Stop path & stop-act After:** locked [ap:4OSGL7] rev 3 (lock [ap:RHRGEO]) adds Core state step 18 `session_stop_receipts` (writer floor 18 / reader floor 17): an exact OpenCode self-close records the accepted Core stop and the adapter's actual no-abort disposition; external close still calls `oc_interrupt` and records its actual HTTP outcome, with no pending-receipt completion pass. Locked [ap:MTAN2E] rev 2 (lock [ap:30EQI7]) appends data-only state step 19 (backfilling stopped OpenCode rows to `stop_act_generation = 0`, floors 19/19): OpenCode `cause='act'` stops record `stop_act_generation = 0`, `sessions.ended_by_act` reads `stop_act_generation == 0` strictly independently of `live_state`, `oc_lifecycle.run_pass` Phase 1 settles reconciled-running act-stopped rows absent from `UP-04` `/api/session/active` (re-checked inside `Store.write('state')`; unreachable stays `not known`), and `oc_seat.resume_session` + admitting `mark_running(reconcile=False)` clear `stop_act_generation = NULL` from both `stopped` and reconciled-`running` rows. Source publication, installation and resident activation remain separate. Existing account-switch seam `[ap:UC8EUD]` retains its own changed-dependency review.

OpenCode runs as its own WSL background service (`opencode serve`, loopback origin from `config/transport_routes.json` `opencode_base`, Basic auth from `~/.config/opencode/service.json`). Companion scripts address it solely through `scripts/oc_client.py` (mutations/prompts/live probes) and `scripts/opencode_records.py` (pure conversation/usage decoding), while every managed-state fact lives in `engine.sqlite3` (`Room`).

## 1. Creation, native prompt delivery, and pure observation

```mermaid
flowchart TD
    SH["oc.sh / oc_seat.sh · published snapshot"]
    LAUNCH["Existing launch adapters<br/>Chosen engine, declared mode and explicit/captured inputs"]
    PREP["prepare_launch_inputs<br/>Role-matched doctrine and actual session Location"]
    SEAT["_start_engine_session<br/>Fresh create: directory=cwd, no native parentID<br/>One launch-doctrine PUT for explicit prepared text"]
    STEER["Mail / oc_steer<br/>Ordinary exact M1 and later input"]
    CLI["oc_client<br/>Existing create, entry, fork, prompt and interrupt adapters"]
    REC["opencode_records<br/>Pure conversation and usage decoding"]
    CHG["Existing account/model controls<br/>Unchanged owners"]
    CD["Conductor home Location<br/>Existing home guidance preserved"]
    WD["Shared worker Location outside home<br/>QUICK_DIR = CAST_CWD owner alias<br/>Default quick/cast/standing/daily; no quick AGENTS file"]
    RUN["oc_quick captures checked worker directory"]
    CHECK["Existing model/agent checks at actual role directories"]
    EVID["Daily folder beside engine store<br/>Evidence and absolute report path, not session Location"]
    DAILY["OpenCode daily launch<br/>Shared quick default plus explicit evidence assignment"]
    EXPLICIT["Explicit cwd remains unchanged<br/>Home discovery coexistence is precisely tolerated"]
    subgraph OC["OpenCode Native Ownership"]
        API["Existing session creation and InstructionEntry PUT<br/>Managed lineage remains in Room"]
        CATALOG["Location-scoped native model, agent and MCP catalogs"]
        DISC["ConfigInstructionPlugin / InstructionDiscovery<br/>Project guidance and remaining home readers preserved"]
        ENTRY["InstructionEntry.load<br/>api/launch-doctrine"]
        AGENT["AgentInstructions<br/>Short selected agent body"]
        SELECT["SessionContext.select<br/>Adds discovery + entries + agent<br/>No text filtering, exclusion or automatic override"]
        EXEC["Native execution, history and instruction epochs"]
        DB["Native persistent sessions and entries"]
    end
    PRX["Existing payload proxy / declared direct routes"]
    SH --> LAUNCH --> PREP --> SEAT --> CLI --> API
    STEER --> CLI
    CHG --> CLI
    WD --> PREP
    EVID -->|"absolute report/evidence paths"| DAILY --> PREP
    WD --> DAILY
    EXPLICIT --> PREP
    API --> CATALOG & DISC & ENTRY & AGENT
    CD --> DISC
    DISC & ENTRY & AGENT --> SELECT --> EXEC --> DB
    EXEC --> PRX
    DB --> REC
    CD & WD --> RUN --> CHECK
    RUN -->|"captured fresh worker cwd"| PREP
    CHECK --> CLI
```
Lifecycle After, [ap:40QKKD] rev 3 + [ap:MTAN2E] rev 2 (lock [ap:30EQI7]): OpenCode keeps its native session on disk
while the companion roster says running or stopped. It has no per-session
process witness or native-generation crash recovery. State steps 14–16 use
floors 16/16; Part C [ap:9GJKVO] rev 2 adds step 17 and floors 17/17; locked
stop path [ap:4OSGL7] rev 3 adds step 18 `session_stop_receipts` (writer floor
18, reader floor 17); [ap:MTAN2E] rev 2 adds data-only step 19 (`stop_act_generation = 0`
backfill, floors 19/19). Source publication and live activation remain separate.

```mermaid
flowchart TB
    STOP_ACT["Any OpenCode stop act: handoff · card --close / close_on_done ·<br/>stop_session · standing · seal · Rule C"] --> MARK_STOP["sessions._mark_stopped_attested(cause='act')<br/>live_state='stopped' · stop_act_generation=0<br/>+ stop receipt (external close -> oc_interrupt; exact self-close -> no_abort)"]
    MARK_STOP --> FACT[("sessions.stop_act_generation (sole cause column)<br/>NULL: none · >=1: Claude/Neon generation · 0: OpenCode<br/>sole reader: sessions.ended_by_act (independent of live_state)")]
    LOOP["oc_lifecycle.run_pass Phase 1<br/>oc_client.oc_status() -> GET /api/session/active (UP-04)"]
    LOOP -->|"OSError / OpenCodeError"| UNREACH["not known: escalate unreachable<br/>skip else-arm; zero settlement"]
    LOOP -->|"sid in active & live_state='stopped'"| RECON_UP["sessions.mark_running(reconcile=True)<br/>live_state='running' · stop_act_generation preserved (0)<br/>touch_activity; no cap admission"]
    LOOP -->|"running & ended_by_act & sid not in active"| RECHECK["Store.write('state'): re-read Room.session in tx<br/>still running & ended_by_act?"]
    RECHECK -->|"yes (current execution absence only)"| RECON_DOWN["sessions.mark_stopped(cause='gone')<br/>live_state='stopped' · stop_act_generation preserved (0)<br/>drop from Phase 2"]
    RECHECK -->|"no (admitted resume won tx)"| KEEP["keep running; preserve admission"]
    LOOP -->|"remaining running rows not in active"| RECENT["one recent-message read per running row<br/>idle past role limit -> stop door; 404 -> mark_stopped(cause='gone', stop_act_generation untouched)"]
    MAIL["MailWorker.pass_one (every OpenCode delivery)"] --> DELETED{"purged?"}
    RES["oc_seat.resume_session (explicit OpenCode resume)<br/>admits stopped OR reconciled-running ended_by_act"] --> DELETED
    DELETED -->|"yes"| REFUSE["session_deleted; App target_deleted"]
    DELETED -->|"no"| ADMIT["sessions.mark_running(reconcile=False)<br/>X1 & F3 gate · live_state='running' · stop_act_generation=NULL<br/>(runs even if live_state='running' & ended_by_act)"] --> PROMPT["oc_prompt; exact native message id"]
    MODEL["two-transaction model switch"] --> RUNNING["existing no-live-turn switch requires running state"]
    FACT --> READ["ended_by_act readers & Room.running_sessions<br/>archive_daily sees stopped within one 5-min tick"]
```

Idle in any optional existing Room observation means absent from the readable
active roster, not an input-correlated completion, final prose, process exit or
native deletion; no stop-receipt completion pass uses it. An exact self-close
records the accepted Core stop and the adapter's actual no-abort disposition;
external close still interrupts the current turn under existing authority.


- **Base labels and warming:** `idx_sessions_open_label` is unique on recorded running rows. A stopped labelled session may resume unless a newer running row has taken its label; that conflict is reported, not guessed away. Claude retained bases remain owned by `warm_bases`; OpenCode uses its existing native warm and label acts.
- **Exact delivery & `I-8`/`I-9`:** OpenCode exposes no per-session OS PID; `Room` records `sessions.engine = 'opencode'` with exact `msg_` prompt IDs matched against native inbox/history, native `delivery = 'queue'` / `'steer'`, and `oc_seat._stop_session_engine` delegating the real session abort on external close and recording its actual HTTP outcome in `session_stop_receipts`; an exact self-close returns the accepted stop receipt, records the adapter's actual no-abort disposition and lets native execution finish, with no pending-receipt completion pass.
- **OpenCode effort, fork overrides, selected-session Location discovery & model switch (`[ap:8N52GQ]` rev 6):** `sessions.start` records validated canonical requested `sessions.effort` when sent in `oc_create_session`'s `model.variant` (honestly `NULL` when model/agent has none); every native `oc_fork` inherits `base_row.get("effort")` (`NULL` if parent had `NULL`); explicit `cmd_fork --base --variant <V>` overrides (when `V != base_row.get("effort")`) require recorded base `requested_model` pre-effect (`model_not_known` otherwise) and execute the existing two-tx `begin_opencode_model_switch` → `oc_client.oc_switch_model` → `complete_opencode_model_switch` act inside `dispatch_two_tx`'s existing `try:` strictly after Tx1 and before Tx2 M1 (writing `effort = V` strictly on 2xx, closing/interrupting with zero M1 and `NULL` provenance on failure); desktop OpenCode model discovery resolves the selected session's actual native `Location` via `oc_client.oc_session(sid)["location"]["directory"]` (`GET /api/session/:id`, URL-quoted, zero default timeout, fail-closed `dict` validation) and reads live `GET /api/model?location[directory]=…` through `oc_client.oc_models(directory=...)` (fail-closed `list[dict]` validation, zero default timeout) via stateless `GET /api/opencode/models?id=<sid>` inside `server.py::_opencode_route` (deleting the obsolete default-Location `directory=None` assumption; zero fallback to `process.cwd()`), intersected in `app.js` with `GET /api/app/metadata`'s `models.efforts` (matching OpenCode's per-Location `ModelResolver.withVariant` and `_opencode_model_route`); App `POST /api/opencode/model` (`transcription-pane/server.py::_opencode_model_route`, invoked by desktop `app.js::controlOpenCodeManager` forwarding `selected.variant`) validates `provider/id[#variant]` + optional canonical `variant` pre-Tx1 via `oc_client.parse_model_ref` & `model_catalog.canonical_efforts()`, clears `requested_*` & `effort = NULL` in Tx1, invokes shared `oc_client.oc_switch_model(sid, Model.Ref)` outside SQLite lock (accepting empty `204 No Content` cleanly via `oc_raw`), writes canonical `requested_model` & `effort` strictly on 2xx in Tx2, and maps non-2xx native rejections to `404`/`400`/`503` `opencode_switch_failed` (`503` on transport failure) with `NULL` provenance; OpenCode `--fork-self` and `seat quick --fork-from` inherit parent `effort` unchanged; `sessions.model` stays `NULL` on OpenCode by design (`[ap:JN7YK8]`).
- **Launch doctrine carriage (`[ap:B4PRIO]` rev 2.1):** Room-managed fresh creates forward the caller's chosen directory unchanged and omit native `parentID`, eliminating native subagent wakes and Location override while retaining Room `sessions.parent`. `prepare_launch_inputs` is the one validation, cwd and composition interface; `_compose_system_prompt` selects the role-matched profile for quick, cast, Desk run and Desk Grill on every engine. `_start_engine_session` is the single explicit delivery implementation: a fresh OpenCode session receives the prepared text as one `launch-doctrine` InstructionEntry PUT after fresh native creation and before managed birth/M1, requiring HTTP 204; the same neutral key covers existing custom memory prompts. A failed PUT best-effort interrupts the empty native remnant and leaves no managed row or M1 input, never a fallback channel. Default OpenCode quick, cast, standing and daily sessions share the outside-home worker Location (`QUICK_DIR` = `CAST_CWD`); default Desk run/Grill use `REPO`, explicit cwd is forwarded unchanged, and Conductor/TUI home guidance is retained. Native discovery and entries are additive: default workers have the role entry, not a home file; an explicit cwd at or under home also discovers the retained home AGENTS file, with cast duplicating its worker doctrine while quick and Desk modes receive it alongside their role-matched launch doctrine (precisely tolerated). No text filtering, exclusion, plugin, new gate, retry, timeout or fallback carrier is added. Native `oc_fork` inherits native entries and top-level fork lineage; resumes do not resend doctrine and existing sessions are not renamed or backfilled. OpenCode `sessions.prompt_source` remains `NULL` honestly: companion has no OpenCode row attestation write for prepared doctrine, which is neither absence of an explicit entry nor a provider-loading receipt. UP-20 pins that experimental route. This source view does not prove Manager activation or provider-bound bytes.
- **Location alignment:** each already checked role's decoded model GET directory equals its actual fresh POST `location.directory`; the optional worker agent GET uses the same worker directory. The Conductor uses `CONDUCTOR_CWD`, and the fresh worker reuses `_run_quick`'s captured `worker_directory`. Native forks, previously unchecked routes, allocator attempts, Model.Ref, variant rules and native later errors are unchanged. Catalog observation is not a reservation. No stored OpenCode cwd or Location, fallback catalog, new gate or post-create move is introduced. The selected-session Programs reader and Context extractor remain separate owners. This private source view is neither held main publication nor running adoption proof.

## 2. Live `(b)` OpenCode reads in Room: session-wide context and per-input turn

```mermaid
flowchart TB
    subgraph OC_LIVE["OpenCode Native API (:4096 · pinned in oc_upgrade_checks.py UP-03/UP-04/UP-13)"]
        ACT_API["GET /api/session/active<br/>in-memory active session ID map (session-wide only)"]
        INBOX_API["GET /api/session/{id}/inbox via oc_client.oc_inbox<br/>pending unpromoted prompts (checked FIRST for monotonic per-input turn read)"]
        MSG_API["GET /api/session/{id}/message?order=desc&type=assistant&limit=10 (context)<br/>GET /api/session/{id}/message?order=desc&type=idle&limit=1 (only when UP-04 turn == 'idle')<br/>GET /api/session/{id}/message?order=desc&limit=200 (unfiltered seq-ordered pages, stop on native_id)"]
        SESSION_API["GET /api/session/{id} via existing oc_session<br/>validated exact ID · current native location.directory"]
        MOD_API["GET /api/model?location[directory]=… via existing oc_models<br/>native directory unchanged · exact executed (providerID, id) · limit.input & limit.context"]
    end

    subgraph ROOM_A["Single Live (b) Authority · scripts/engine/room.py (never stored in SQLite)"]
        ACT_H["_read_opencode_active()<br/>session-wide turn (running | idle | not known) for Room.session & bulk lists"]
        LIVE_H["_read_opencode_live_state(sid, exclude_message_id, include_idle=(turn=='idle'))<br/>off-snapshot context & UP-04-gated session-wide last_turn_outcome / idle_since"]
        TURN_H["_read_opencode_input_turn(sid, native_id)<br/>off-snapshot: oc_inbox first -> in_inbox; else desc seq /message until user(id=native_id)<br/>-> turn_open (no later idle) | turn_ended(first idle after user) | not_known"]
        EXTR["Room.session(sid, live=True) · Room.opencode_live_context(sid, before=...)<br/>Room.opencode_input_turn(message_id) (PK snapshot -> off-snapshot native correlation)<br/>(Neon session-wide turn/outcome & advisories share the one Room._neon_turn owner)"]
    end

    subgraph CALLERS_A["Converged Consumers"]
        CS["plugins/context-status.ts · oc_seat · oc_claude/ask/steer (G7) · standing · display"]
        AWAY_C["Per-input turn consumers (e.g., BDPNHH catch-up writer recovery)"]
    end

    ACT_API --> ACT_H --> EXTR
    MSG_API --> LIVE_H
    SESSION_API -- "exact current directory" --> LIVE_H
    LIVE_H -- "explicit native directory only" --> MOD_API
    MOD_API -- "scoped limit or reasoned unknown" --> LIVE_H
    LIVE_H --> EXTR
    INBOX_API -- "1. inbox first" --> TURN_H
    MSG_API -- "2. desc seq until native_id" --> TURN_H
    TURN_H --> EXTR
    EXTR --> CS
    EXTR --> AWAY_C
```

```mermaid
flowchart TB
    ACT["UP-04 GET /api/session/active -> _read_opencode_active()<br/>turn: running | idle | not known"]
    RUN["turn == 'running'<br/>_read_opencode_live_state(include_idle=False)<br/>live_context & tokens kept · idle_since = None · last_turn_outcome = None"]
    IDLE["turn == 'idle'<br/>_read_opencode_live_state(include_idle=True): n=10 assistant + n=1 idle<br/>idle_since = newest_completed_s · last_turn_outcome = newest Idle (or assistant error)"]
    UNK["turn == 'not known'<br/>_read_opencode_live_state(include_idle=False)<br/>idle_since = None · last_turn_outcome = not_known"]
    INPUT["Room.opencode_input_turn(message_id) (unchanged)<br/>exact per-input correlation via oc_inbox + desc unfiltered /message"]

    ACT -->|"running"| RUN
    ACT -->|"idle"| IDLE
    ACT -->|"not known"| UNK
```

Session-wide `Room.session(live=True).last_turn_outcome` is an ended-turn observation gated strictly on `UP-04` `turn` (`running` suppresses stale prior outcomes and `idle_since` without fetching `type=idle`; `not known` returns explicit `not_known`; `idle` returns the newest ended-turn outcome). Tolerated (`[ap:UD010Y]`): after a server shutdown leaves a newer turn without an `idle` row (or in the brief race between `UP-04` and `/message`), session-wide `Room.session` may still display the prior ended turn's `SessionMessage.Idle`; exact per-input turn correlation lives on `Room.opencode_input_turn(message_id)`.

The single-input read stores nothing. It closes its messages/sessions PK snapshot before HTTP, returns `in_inbox` immediately for a pending input, and otherwise pages unfiltered native messages in descending sequence order until the exact user ID. The nearest subsequent `idle` supplies that input's turn outcome, including shared native turn boundaries for coalesced steer inputs. Shutdown without an `idle` remains `turn_open`; missing or unreadable facts return `not_known` with a reason. The per-input consumer edge is an interface available for later product work, not an implemented BDPNHH consumer.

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
| Candidate probe & install | `opencode_server.py::probe_candidate_config`, `install_files` | Validates all 19 `prompt_slots.toml` profiles (`strict=True`), renders 145 agents in memory from `config/agents.toml`, loads `C/plugins` directory package, refuses bad candidate config before touching running service. |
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
