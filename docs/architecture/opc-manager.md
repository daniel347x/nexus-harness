# Manager launch, operational view, standing seats, App presses, and Claude account switch

**Beacon tags:** `opc-manager`, `opc-pane`, `opc-app-surface`, `opc-composer`, `opc-mail`.
**Related diagrams:** [App surface](opc-app-surface.md) (`opc-app-surface`), [Addressing](opc-addressing.md) (`opc-addressing`, `opc-mail`), [Programs](opc-programs.md) (`opc-programs`), [V2 in-process observation](opc-v2.md) (`opc-v2`), [host core](opc-host-core.md) (`opc-host-core`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`).
**Status:** Replaced whole against merged `2a578068a` source (`transcription-pane/{server,claude_accounts,claude_renewal,claude_launch,claude_live}.py`, `transcription-pane/static/{app,account-switch,sessions,m}.js`, `scripts/oc_managers.py`, `scripts/oc_standing.py`, `scripts/oc_claude_restart.py`, `scripts/oc_steer.py`, `scripts/claude_headless/manager.py`, `scripts/claude_manager_headless.py`; Dan's Cut 4 `[ap:CDRNX9]` applied — cancel route removed from `server.py`, zero private switch JSON, zero idle-close restart flag). Seams `pending final changed-dependency check`: `B1 C3` and `account-switch [ap:UC8EUD]` (`static/account-switch.js` cancel-button cleanup). Send revision 3 (`[ap:OL185V]`, Leg 1 HTTP → Mail adapter + Leg 2 browser/V2 selection, OpenCode Room normalization, and phone delivery) replaced in place in §§2–3 (`docs/architecture/opc-v2.md` §4 holds the paired Room-to-App projection After seam).

The primary Manager (`role:primary`), its sub-sessions (`NNN-x`), and the three standing seats (`role:inbox`, `role:desk`, `role:allocator`) are governed strictly by `engine.sqlite3` (`Room.seat`, `Room.session`, `Room.seat_by_number`). Manager App presses route through `transcription-pane/server.py` under `app:oc-manager-app` + `is_dan_door`, while CLI inspection and seating run through `oc_managers.py` (`O2`), `oc_standing.py` (`O1`/`O5`), and `oc_claude_restart.py`.

## 1. Manager launch, App presses, and Claude account switch (`2a578068a`)

```mermaid
flowchart TB
    subgraph UI["Manager App Browser UI (transcription-pane/static/)"]
        DESK_UI["app.js · sessions.js (desktop /) · m.js (phone /m)<br/>New Manager · Send (POST /api/send · #send-target-select / #m-send-target) · Close · Seal/Reopen/Pause<br/>Effort control · Claude & ChatGPT account switchers"]
        AC_JS["account-switch.js · claude-renewal.js · chatgpt-accounts.js<br/>(account-switch.js cancel-button cleanup: [ap:UC8EUD] pending)"]
    end

    subgraph APP["Manager App Server (:9911 · app:oc-manager-app + is_dan_door)"]
        LAUNCH_R["POST /api/launch-manager · GET /api/claude/launch-defaults<br/>claude_launch.py -> model_catalog + claude_headless/manager.py"]
        LIVE_R["claude_live.py (stateless per-request)<br/>ClaudeFacade · PaneHostClient · PaneManagerClient<br/>room_session() · room_open_managers() · shared_history_read()"]
        ACC_R["GET/POST /api/claude/{accounts,account-default,account-switch,account-renewal}<br/>(Cut 4 [ap:CDRNX9]: cancel route deleted from server.py)<br/>claude_accounts.py::AccountSwitch -> engine.login + oc_claude_restart.py<br/>claude_renewal.py::LoginRenewals -> Room.login_watch_health + browser flow"]
        SEND_R["POST /api/send (_send_route -> Mail.send, Class B · F4 X14)<br/>POST /api/session/close · POST /api/program-seal"]
    end

    subgraph CLI["CLI Manager Operations (scripts/)"]
        MGRS["oc_managers.py (oc.sh managers · Unit 8 O2)<br/>read-only operational view: Room.seat · session · deadline<br/>standing_stand_down (N-1) · program_waits (N-2) · seat_latest_number<br/>calls read-only oc_steer.manager_admission (X-8)"]
        STND["oc_standing.py (6 kept verbs · Unit 8 O1/O5)<br/>holder · hand-over · recover · stop · wait-on · check-in"]
        CRST["oc_claude_restart.py (synchronous warm restart)<br/>oc.sh claude_restart [--compact-store] [--status ID | --operations] [--close-covered]<br/>delegates to claude_headless/restart.py"]
        CBOOT["claude_manager_headless.py (case-4 cold bootstrap)"]
    end

    subgraph STORE["Authoritative Core & Host"]
        DB[("engine.sqlite3 · Room + Store.write<br/>sessions · programs · messages · login_* · operations.*")]
        HOST["Claude & Neon Host (host.py)<br/>use_account · launch · fork · resume · send · close_session"]
    end

    DESK_UI --> LAUNCH_R & LIVE_R & SEND_R
    AC_JS --> ACC_R
    LAUNCH_R & LIVE_R & ACC_R & SEND_R --> DB & HOST
    ACC_R --> CRST
    MGRS & STND --> DB
    CRST & CBOOT --> HOST & DB
    CATCH["oc_away.launch_writer (shared loop; pre-M1 admission refusal moves on via oc_seat._WALK_ADMISSION_REFUSAL_CODES)<br/>record writer: quick-neon-xhigh then quick-sol61-xhigh<br/>Dan's writer: quick-opus56-xhigh then quick-neon-xhigh (never GPT)<br/>existing chooser + live start/quota gates<br/>prepare_launch_inputs(mode=quick) + dispatch_two_tx<br/>role catch-up · row MGR_TOOL.catch_up · programless<br/>check_in_s=3600 · close_on_done=1 · no primary ring"] --> HOST & DB
    CLOSE["App Close / seat close / Room close / dedicated close APIs<br/>explicit_close=True"] --> STOP["shared stop_session -> admitted mark_stopped<br/>_record_stop writes explicit_closed once; X22 unchanged"]
    PAGE["session close: page and badge projection reported first"] --> LABEL["Room.session_by_label: exact NNN-x"] --> CLOSE
    STOP --> DB
    STOP --> NATIVE["after commit: settle passing Mail, then native stop receipt"]
    DB --> PILLS["Room.manager_pills: R union T union U<br/>exclude manager_sub with explicit_closed=1 globally before projection<br/>label-only siblings include omitted closed rows"]
```

## 2. Key Manager boundaries verified on `2a578068a`

Hold Manager Mail adds two light writers, not another Manager: the record writer (`quick-neon-xhigh` then `quick-sol61-xhigh`, `agents/prompts/catch_up.md`, operation/revision/chunk/member identities and exact packet/live/digest paths) and Dan's Simple English report writer (`quick-opus56-xhigh` then `quick-neon-xhigh`, never GPT, `agents/prompts/catch_up_dan.md`, full packet, current and previous primary conversations from Room through `oc_claude_view.conversation`, and background live input). Dan's report is sent first and alone as soon as his half is settled, and the full record follows as its own one-line message. Both share `oc_away.launch_writer` (moving to the next model on pre-M1 admission refusals in `oc_seat._WALK_ADMISSION_REFUSAL_CODES`), publish their output atomically and make a covering done stop. The product uses the sole public per-input Room readers (`opencode_input_turn`, `neon_input_turn`, `claude_input_turn`) for continuation; lifecycle/Mail owns stopped-writer wake.

| Surface | Source path | Verified Destination 2 behavior |
|---|---|---|
| Claude account switch | `server.py`, `claude_accounts.py`, `oc_claude_restart.py` | Serves `/api/claude/{accounts,account-default,account-switch,account-renewal}` only (Cut 4 cancel route removed from `server.py`); commits via `engine.login` + synchronous `oc_claude_restart.py` (no private switch JSON or idle-close flag). |
| Claude login renewal | `transcription-pane/claude_renewal.py` | Reads `Room.login_watch_health` directly (never infers login health); drives Unit 3's single browser sign-in flow. |
| Manager operational view | `scripts/oc_managers.py` | Strictly read-only over `Room` (`seat`, `session`, `deadline`, `standing_stand_down`, `program_waits`) plus read-only `oc_steer.manager_admission` (X-8). |
| Stopped and purged Manager rows | `scripts/oc_steer.py`, public Room lifecycle projection | Stopped non-purged targets retain ordinary Mail wake. Purged targets report deletion. Authored page labels are not a lifecycle or away signal. |
| Explicitly closed Manager rows | Core `sessions._record_stop`, Room and shared stop door | `explicit_closed` is independent of coverage and process state. Closed sub-sessions leave pills even after resume, but remain reachable by exact id, Mail and History. Primary Managers keep their five-recent eligibility. Page/badge projection and engine close are separate effects; a missing label row or refused engine act is reported, not inferred successful from an emoji. |
| Standing seats | `scripts/oc_standing.py` | 6 kept verbs (`holder`, `hand-over`, `recover`, `stop`, `wait-on`, `check-in`); `oc-standing-recover.service` and `oc-check-in.service` run as declared system timers. |
| App Send HTTP → Mail boundary | `transcription-pane/server.py`, shared Mail and Room | The existing Class B route validates the exact target, preserves genuine absence, and reports purged targets as `409 target_deleted`. Stopped non-purged targets use existing resume or Mail wake. F4 records actual provenance and `messageUuid` supplies idempotence. Locked ordinary held-primary Send initiates release after its insert, while explicit emergency Send bypasses the hold without releasing it. A committed Send with a release error retains its M-id. Line B owns this route and its tests. |
| Desktop & phone Send selection / delivery (Send rev 3) | `transcription-pane/static/{app,m,sessions,opencode-manager}.js`, `{index,m}.html` | Desktop `#send-target-select` and phone `#m-send-target` offer `role:primary`, `role:inbox`, `role:desk`, plus readable `‹title› (‹short›)` for `selectedSendableManager()` (excluding read-only/closed/archived targets). Current primary (`is_primary === true`) defaults to `role:primary` (preserving §5.6 handover carry); open former primaries and sub-sessions (`is_primary === false`) default to exact `session:‹sid›`; manual overrides stick while selection is unchanged; same-session primary demotion advances an untouched default to `session:‹sid›`; deselection resets stale `session:*` to `role:primary`. Desktop OpenCode validation (`opencode-manager.js::{same,valid,validate}`, `app.js::roomOpenCodeTargetFromSession`) uses strictly live Room `GET /api/v2/sessions/‹sid›` `data.session` (zero `data.target`/`witness`). Desktop `freezeRefineTarget`, `sendWithStructure`, `moveToCurrentManager` (awaiting `open()` and using `sessions.js::currentManager().isPrimary`), and phone `capturedSendTarget` capture explicit target at press time; desktop `send()` refuses visibly during `pendingTarget`/`targetValidationAbort`; Reply pins exact `session:‹sid›`; phone `sendBodyFor` defaults delivery to `'steer'` with explicit `'queue'` only (`sendDeliveryFor` / `turnLive` heuristic deleted). |

## 3. App Send & target-selection seam (Send rev 3 implemented)

Room-projected `holds_seat` / `is_primary` (`docs/architecture/opc-v2.md` §4), desktop/phone Room-backed selector defaulting and press-time intent, strict single-shape live Room OpenCode normalization, and the `POST /api/send` HTTP → Mail bare-recipient adapter all run on one Room and Mail contract.

```mermaid
flowchart TB
    subgraph DESKTOP["Desktop Browser (transcription-pane/static/app.js · sessions.js · opencode-manager.js · index.html)"]
        D_SEL["sessions.js::browse / useTarget / currentManager (incl. isPrimary)<br/>app.js::opcTargetIntent -> acceptClaudeTarget / acceptOpenCodeManager<br/>roomTargetFromSession & roomOpenCodeTargetFromSession read Room holds_seat/is_primary<br/>strictly from GET /api/v2/sessions/‹sid› data.session (zero data.target/witness; honest null on archive)"]
        D_DROP["app.js::ensureSendTargetOptions (#send-target-select · selectedSendableManager)<br/>role:primary|inbox|desk + readable ‹title› (‹short›)<br/>current primary -> default role:primary (carries); former primary/sub-session -> default session:‹sid›<br/>manual overrides sticky; same-sid demotion updates untouched default; read-only/closed excluded"]
        D_SEND["app.js::send / sendWithStructure / refineAndSend / moveToCurrentManager / deliverCoreReply<br/>press-time capture via origin.sendTarget (RA&S/Reply) & pressed.target (Structure-Send/Move);<br/>send() & sendWithStructure() guard pendingTarget/targetValidationAbort; Reply pins exact session:‹sid›"]
    end

    subgraph PHONE["Phone /m Browser (transcription-pane/static/m.js · m.html)"]
        P_SEL["phoneLoadManagers (/api/v2/managers -> managerRow: seat, holdsSeat, isPrimary)<br/>selectManager / refreshRoomState (/api/v2/sessions/‹sid› -> sessionTarget: Room holdsSeat/isPrimary)<br/>fresh Room read wins unconditionally on merge (zero meta.seat inference, zero stale-OR merge);<br/>read-only state.viewing leaves selected Manager & #m-send-target untouched"]
        P_DROP["m.js::ensureSendTargetOptions (#m-send-target · selectedSendableManager)<br/>current primary -> default role:primary; former primary/sub-session -> default session:‹sid›<br/>readable ‹title› (‹short›); manual overrides sticky; renderTarget reports Send → ‹label›"]
        P_SEND["capturedSendTarget -> phoneSendDelivery -> sendBodyFor<br/>press-time capture via composer-core p.to; delivery = explicit 'queue' or default 'steer'<br/>(sendDeliveryFor / turnLive heuristic deleted); Reply pins exact session:‹sid›"]
    end

    subgraph SERVER["Manager App Server (transcription-pane/server.py · :9911)"]
        ROUTE["Handler._route (door + write_class 'B' in MUTATION_PATHS)<br/>maps ReaderError / ToolError / InvalidRecipient (400 invalid_target) /<br/>InvalidEnvelope (400 invalid_argument) / StateRefused / StaleBuildError / record errors"]
        S_ROUTE["Handler._send_route (POST /api/send)<br/>validates bare ‹sid› via vocab.parse_recipient before Room.session<br/>purged -> 409 target_deleted; stopped non-purged -> existing resume / Mail wake<br/>ordinary held primary Send begins catch-up; emergency Send does not release<br/>translates session:‹sid› -> bare ‹sid›; normalizes null delivery -> steer"]
    end

    subgraph MAIL["Core Mail Authority (scripts/engine/msg/)"]
        MSEND["Mail.send -> vocab.parse_recipient(to)<br/>accepts role:primary|inbox|desk|allocator, program:[ap:CORE], bare ‹sid›<br/>(receives canonical bare ‹sid› or standing role from _send_route)"]
        MWORK["state.messages.send_message + F4 X14 provenance<br/>MailWorker.resolve_target_session (holds_seat=1 for role:*, id=‹sid› for bare id;<br/>§5.6 handover carry applies strictly to to='role:primary')"]
    end

    D_SEL --> D_DROP --> D_SEND
    P_SEL --> P_DROP --> P_SEND
    D_SEND --> ROUTE
    P_SEND --> ROUTE
    ROUTE --> S_ROUTE --> MSEND --> MWORK
```
