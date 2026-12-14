# Manager launch, App presses, operation identity, sub-sessions, and Neon projection

**Beacon topics:** `opc-manager`, with `opc-pane`, `opc-app-surface` ([diagram](opc-app-surface.md)),
`opc-programs` ([diagram](opc-programs.md)), `opc-v2-reader` ([diagram](opc-v2.md)),
`opc-claude-seats` (`docs/architecture/opc-claude-seats.md` on `origin/d2/curation-claude-seats`), `opc-seat-lifecycle` ([diagram](opc-seat-lifecycle.md)),
`opc-provider-billing` ([diagram](opc-provider-billing.md)), `opc-neon-host` ([diagram](opc-neon-host.md)),
`opc-history` ([diagram](opc-trim.md)), and `opc-memory` ([diagram](opc-memory.md)).

**Scope (current state at commit `28dab6a91`):**
1. Manager launch, prompt single-sourcing, Host/CLI/fork topology, and Manager doorbells.
2. **All Manager App press paths** end to end: all 7 Send paths, Control/Stop/Interrupt, Reconnect (pre-Send only), Resolve-Incident, New Manager Launch/Rename/`FirstMessages`, and Account default / full-restart switch / OAuth renewal — including all 4 distinct operation-identity implementations, every browser `localStorage`/`sessionStorage` journal, every server store/lock, and every refusal decider.
3. **Actual Neon on-disk conversation projection** (`scripts/adapters/agy_transcript.py`; host `events`/`tool_step` RPCs `agy_reads.events_page`/`tool_step_read` are **retired and deleted** at `28dab6a91`).

---

## 1. Manager App presses, operation identity, and browser retention (`28dab6a91`)

```mermaid
flowchart LR
    subgraph DESKTOP["Desktop Browser (index.html · sessions.html · app.js · reply.js)"]
        D_SEND["sendClaude (app.js:3935) / sendOpening (:3095)<br/>Journals pane_claude_send_v1 (+ pane_claude_launch_v1) BEFORE POST<br/>Calls /api/claude/reconnect first when sleeping (no standalone Reconnect button!)<br/>Corrupt journal -> claudeJournalError blocks Send until Export &amp; clear"]
        D_CTRL["controlClaude (app.js:4118) -> pane_claude_control_v1<br/>resolveClaudeIncident (:3658, desktop-only, Claude-only)"]
        D_OC["sendOpenCodeManager (app.js:2220) -> pane_manager_v1:opencode:‹kind›:‹sid›:‹opid›<br/>Legacy CodeNomad Send (app.js:4280) -> POST /api/send (ZERO journal, ZERO receipt!)"]
        D_COMP["Shared Composer (composer.js: pane_composer_v1 · composer-delivery.js)<br/>Reply Send (reply.js:394) · retained context.sendId · NO Send journal by design"]
        D_LNCH["New Manager (app.js:2619-2649) -> pane_claude_launch_v1 (browser UUID BEFORE POST)"]
        D_ACC["Account Switch &amp; Renewal (index.html &amp; m.html ONLY; NOT sessions.html)<br/>account-switch.js (sessionStorage pane_claude_account_switch_v1; 2 s/60 s poll)<br/>claude-renewal.js (sessionStorage alert ledgers)"]
    end

    subgraph PHONE["Phone /m Browser (m.html · m.js)"]
        P_SEND["Phone Main &amp; Reply Send (m.js:122,282) -> shared composer (NO Claude Send journal)<br/>On-demand authority: GET /api/claude/target?executionId= · /api/opencode/manager?id=<br/>Phone OC intents -> pane_m_v1:composer-operations:opencode: (mismatches storage_families!)"]
        P_CTRL["Phone Control (m.js:2629-2666) -> pane_m_v1:control:‹slot› (separate interrupt slot)<br/>2 s poll on /api/claude/control-receipt (NO resolve-incident UI)"]
        P_LNCH["Phone Launch (m.js:3208,3286) -> pane_m_v1:composer-launch"]
    end

    subgraph ROUTES["Manager App :9911 Routes &amp; Owners (transcription-pane/)"]
        R_MGR["Handler._claude_manager_route (server.py:4063 · UNBEACONED!)<br/>/api/claude/{send,control,reconnect,resolve-incident,state,receipt,control-receipt}<br/>-> ClaudeFacade.manager_operation(:4340) -> _manager_identity(:4236, 409s)<br/>-> PaneManagerClient (fresh Unix socket, 12 s budget)"]
        R_LNCH["Handler._claude_launch_route (server.py:4147)<br/>/api/claude/{launch-manager,launch-defaults,rename,first-messages}<br/>-> claude_launch.launch_manager(:468 · _launch_lock · writes SessionNames BEFORE host)<br/>-> FirstMessages (ManagerLibrary/app-marks/first-messages.json + lock)"]
        R_OC["Handler._opencode_route (server.py:5630) -> OpenCodeManagers (opencode-managers.sqlite3)<br/>/api/opencode/{intent,send,control} (operationId 409 conflict)<br/>Legacy POST /api/send -> send_prompt(:2775 · _send_lock) -> :4096"]
        R_ACC["Handler._claude_accounts_route (server.py:5510)<br/>/api/claude/{accounts,account-default,account-switch,account-switch/cancel,account-renewal}<br/>-> AccountSwitch (claude_accounts.py:388): claude-account-switch.json + RestartControl flock gate;<br/>   spawns oc_claude_restart.py --_worker --close-idle --resume ‹newest host Manager› (/proc witness)<br/>-> LoginRenewals (claude_renewal.py:131): server-RAM _attempts (lost on pane restart!)"]
    end

    subgraph BACKENDS["Native Runtime &amp; Engine Owners"]
        HOST["Claude/Neon Host (host.sqlite3 receipts · NativeSession.send · Host.reconnect · Runtime.send/resume)"]
        OCS["OpenCode Service (:4096)"]
        CLI_AC["oc.sh claude_accounts (status/use) &amp; oc_claude_restart.py --_worker"]
    end

    D_SEND & D_CTRL & D_COMP & P_SEND & P_CTRL --> R_MGR --> HOST
    D_LNCH & P_LNCH --> R_LNCH --> HOST
    D_OC & P_SEND --> R_OC --> OCS
    D_ACC --> R_ACC --> CLI_AC --> HOST
```

### The 4 distinct operation-identity implementations at `28dab6a91`

| Mechanism | Identity token | Durable store(s) | Lost-reply / reload behavior |
|---|---|---|---|
| Desktop Claude/Neon Send | Browser `messageUuid` | `localStorage` `pane_claude_send_v1` (index v2 + `<uuid>/<gen>` slots, 512 KiB/50 cap) + `host.sqlite3` receipts | Reload blocks new UUIDs on that conversation until receipt-only query resolves or Dan clicks "I checked, release it" (`app.js:3246-3272`). Corrupt slot blocks Send until Export & clear. |
| Desktop & Phone Control | Browser `requestId` | Desktop `pane_claude_control_v1`; Phone `pane_m_v1:control:<slot>` (separate interrupt slot) | Receipt-only poll `/api/claude/control-receipt` (phone polls every 2 s); `interrupt` settles on `state='replied'`; phone ignores unreadable records without clearing them. |
| Shared Composer Send (desktop Reply & phone `/m` main) | Retained `context.sendId` | `localStorage` `pane_composer_v1` (words/pills/owner token); **no Send journal by design** (`composer-delivery.js:1-5`) | Reload shows "It may have arrived. Send again uses the same saved id." Typing clears `sendId`; ack comes only from exact host/OpenCode receipt. |
| OpenCode Manager intents & Account switches | Server/browser `operationId` | OC: `opencode-managers.sqlite3:operations` + `pane_manager_v1:opencode:*` (desktop) / `pane_m_v1:composer-operations:opencode:*` (phone). Switch: `claude-account-switch.json` + `<stem>-<opid>.control.json` (`flock`) + `sessionStorage` `pane_claude_account_switch_v1`. Renewal: server-RAM `LoginRenewals._attempts[flowId]` ONLY (lost on pane restart). | OC refuses mismatched payload with HTTP 409; switch resumes the **newest** host Manager (`_manager_uuid` swallows errors to `None`, not necessarily the selected chat) and can cancel only while `waiting`. |

---

## 2. Host, CLI, Manager self-fork, and actual on-disk Neon projection (`28dab6a91`)

```mermaid
flowchart TD
    UI["Desktop &amp; phone: New Manager or sub-session"] --> Route["Handler._claude_launch_route"]
    Route --> Launch["claude_launch.launch_manager: UUID, name, typed Manager number"]
    Launch --> Prompt["compose_manager_prompt ('claude_manager')"] --> CC["Claude host: Manager, cc-UUID"]
    Launch --> NeonPrompt["compose_agy_manager_prompt ('agy_manager')"] --> Native["Antigravity Runtime: agy-UUID (ACP -> host.sqlite3 control tables)"]
    UI --> OC["OpenCodeManagers: Manager, ses_ID"]
    CC & Native --> Bridge["ClaudeHostObserver (alias ClaudeList) &amp; ClaudeFacade"] --> View["V2 direct-mount Conversation &amp; Rounds (opc-v2.md) + Dictation shell"]
    CC & OC & Native --> Identity["oc_managers: Room-backed discovery, typed Manager identity &amp; primary"]
    Identity --> Steer["oc_steer (Mail.send; agy_queue retired)"] & Door["Engine Door &amp; Inbox reply reader"] & Bells["oc_doorbells"]
    UIFork["Manager self-fork"] --> Call["Runtime.pre_tool &amp; bound fork_call (immutable original shell words)"] --> Fork["oc_seat.start_manager_fork"]
    Fork --> CCFork["Claude native fork"] & OCFork["OpenCode Manager fork"] & Native

    subgraph NEON_PROJ["Actual Neon Conversation Projection at 28dab6a91 (Host events/tool_step RPCs DELETED)"]
        NLOG["On disk: ~/.gemini/.../brain/‹native›/transcript_full.jsonl<br/>+ generation hooks.bin + retained original.bin (SHA-256)"]
        HRO[("host.sqlite3 (?mode=ro)<br/>agy_sends · agy_sources (read_synthetic_steps)<br/>agy_reads.turn_reply_page reads transcript_full.jsonl directly")]
        ADAP["SOLE shared on-disk Neon adapter: scripts/adapters/agy_transcript.py<br/>read_session() · tool_step() · read_synthetic_steps()<br/>(agy_reads.events_page &amp; tool_step_read are DELETED at 28dab6a91!)"]
        FRAME["agy_delivery_evidence.result_frame: exact v1/v2 BTRD frame predicate"]
        APP_N["ClaudeFacade._agy_events / _agy_event / witness / snapshot<br/>+ manager-v2/parsers.py &amp; tool_fetch.py (direct adapter callers)"]
        CLI_N["oc_agy.{events_all,events_tail_until,tool_step} (oc_agy.py:257-281)<br/>oc_claude_view.agy_messages (:841-850) -> peek, search, boom, telemetry, info --tail"]
        HIST_N["oc_history.reduce_antigravity + memory.l1_history / manager_turns.AntigravityLive<br/>(History originals &amp; Host.forget_neon trimming live; ~/.gemini files untouched; see opc-trim.md)"]
        NLOG & HRO --> ADAP
        FRAME --> APP_N & CLI_N
        ADAP --> APP_N & CLI_N & HIST_N
    end
```

### Owners, prompt single-sourcing, and current caveats (`28dab6a91`)
- **Prompts & catalogs:** `agents/prompts/manager.md` (plus `manager_gpt/`) is assembled by `prompt_composer` (`claude_manager`, `agy_manager`, `opencode_manager*` in `config/prompt_slots.toml`); `config/agents.toml` owns 146 `[agents.*]` definitions; `config/models.json` owns model choices and `GET /api/app/metadata` `models` (see [opc-agents-prompts.md](opc-agents-prompts.md)).
- **Host vs App ownership:** the host owns native execution, durable input receipts (`host.sqlite3`), process generations, and native fork/resume. Manager self-fork binds execution, generation, native conversation, and current active ACP call via `Runtime.bound`/`pre_tool`; `snapshot_fork_provenance` keeps proved parent delivery provenance-only and never fabricates child delivery.
- **Neon conversation & trimming correction:** host verbs `events`, `tool_step`, `export_original`, and `reinstate_neon` (`agy_reads.events_page`, `agy_reads.tool_step_read`) are **deleted** at `28dab6a91` (see [opc-neon-host.md](opc-neon-host.md) and [opc-host-core.md](opc-host-core.md)). Every App, V2, History, Memory, and CLI Neon conversation reader goes through the pure on-disk adapter `scripts/adapters/agy_transcript.py` (`read_session`, `tool_step`, `read_synthetic_steps`), while `agy_reads.turn_reply_page` (`agy_reads.py:588`) reads `transcript_full.jsonl` directly for `oc_agy.info --tail`. History captures verified full originals and trims Neon executions via `Host.forget_neon` (leaving `~/.gemini` native files untouched; see [opc-trim.md](opc-trim.md)).
- **Swallows & gaps in Manager App presses:** `AccountSwitch._manager_uuid` (`claude_accounts.py:493-496`) swallows lookup errors into `None`; `LoginRenewals` (`claude_renewal.py:170-178, 193-199`) collapses any exception to `phase='failed'` and keeps attempts in server RAM only; `POST /api/send` (legacy CodeNomad path, `server.py:2775`) writes no journal and no receipt; `Handler._claude_manager_route` (`server.py:4063`) is currently unbeaconed.

## Standing seating: handover, bind, stop, recovery and primary adoption (at `28dab6a91`)

Beacon topics: `opc-manager` and `opc-engine` (with `opc-allocator-agent` on `oc_standing.main`, `opc-program-core` and `opc-addressing` on `tenures.bind`/`end`). Drawn from committed source at `28dab6a91` (`config/standing_roles.toml`, `scripts/engine/seats/{roles,__init__,handover,tenures,recover}.py`, `scripts/oc_standing.py`, `scripts/oc_managers.py`, `scripts/engine/keeper.py`, `scripts/engine/seats/batch.py`); describes today's implementation as-is, faults included.

```mermaid
flowchart TB
    Config["config/standing_roles.toml<br/>loaded by roles.load() (honors $OC_STANDING_ROLES)<br/>held: inbox, allocator (with fallback agent)<br/>adopted: primary (manager-sessions)<br/>elected: watch (mgr-watch -> fallback inbox)<br/>address: manager (inbox-if-covering-else-primary)"]

    subgraph Callers["Standing CLI, Manager directory and Keeper recovery"]
        CLI["oc.sh standing (oc_standing.py)<br/>13 verbs: holder, hand-over, stop, health, done, ack,<br/>ensure, wait-on, delivery, items, item, migrate<br/>caller_session(): env via nearest_runtime<br/>hand-over: str(to).startswith('agy-') prefix check,<br/>oc_agy.exact_id + read_session (Room.open not closed)<br/>stop: NO caller check, NO expect guard"]
        Mgr["oc_managers.py: manager_state()<br/>read_pages() [Workflowy cached_children] +<br/>read_conversations() [Room.sessions + live Claude/Neon/OpenCode;<br/>reads $CC_CONTEXT_HOST_SOCKET / $AGY_CONTEXT_HOST_SOCKET]<br/>side-effect reconciles: adopt_primary() + elect_watch()<br/>(batch._adopted_primary also calls adopt_primary)"]
        Keep["Keeper._recovery_look (keeper.py, every 60s)<br/>spawns detached bash oc.sh standing ensure<br/>private witness recovery-look.json + .log<br/>-> ensure_result() under PassDeadline (_seats_with_mail)<br/>-> recover.step_result()"]
    end

    subgraph Handover["Orchestration (engine/seats/__init__.py & handover.py)"]
        SH["Seats.hand_over -> handover.hand_over()<br/>1. check_launch (str(to).startswith('agy-')) for non-adopted<br/>2. Prepare (outside tx when to is None): RealStarter<br/>   pick: oc_seat_posture.standing_seat (fallback role.agent)<br/>   template: Workflowy read_note + fill()<br/>   page: point.capture + node.edit {{new session page}}<br/>   start: bash &lt;snapshot&gt;/scripts/oc.sh seat quick (OC_SEAT_POSTURE=off)<br/>   [NOT stable_entry; stdout read_receipt; orphan NOT closed on CAS conflict!]"]
        SD["Seats.stand_down -> handover.stand_down()<br/>tenures.stand_down (NO expect, NO session close)<br/>-> _tell() Mail notice to old session (swallows errors)"]
        Tell["handover._tell() [post-commit, outside tx]<br/>Mail.send(key=role:retired:N | role:stood-down:N)<br/>broad except Exception -> 'not told: ...'"]
    end

    subgraph Persistence["One tenure table (engine/seats/tenures.py -> engine.sqlite3)"]
        Ensure["tenures.ensure(): schema + align_primary_ordinals()<br/>(one-time seats_meta latch remapping historical primary numbers)"]
        Bind["tenures.bind() [Store.write('seats') or ('seats','msg')]<br/>backend_of(to) via session_ids.parse_session_id<br/>background_seat_policy.check_launch (non-adopted)<br/>CAS on expect / expect_session; closes open row + inserts open row<br/>workflowy_adopted: idempotent refresh; concurrent primary sub_ordinal a..z<br/>(nullable session/backend ONLY for adopted primary sub-sessions)"]
        End["tenures.end() [Store.write('seats')]<br/>state='ended', ended_at, ending, version+1<br/>(never stops or closes native session process)"]
        DB[("engine.sqlite3<br/>seats_tenures (26 cols; PK scope,role,number,sub_ordinal;<br/>unique open index seats_tenures_open_single)<br/>seats_meta · seats_recoveries (30m WINDOW)")]
    end

    Config --> SH & SD & Ensure & Mgr & Keep
    CLI -->|"hand-over"| SH
    CLI -->|"stop"| SD
    Mgr -->|"adopt_primary -> Seats.hand_over(source='workflowy_adopted')<br/>+ bind_sub_session / end_sub_session"| SH
    Mgr -->|"adopt_primary sub-sessions"| Bind
    Mgr -->|"adopt_primary closed subs"| End
    Mgr -->|"elect_watch -> hand_over('watch') or stand_down('watch')"| SH & SD
    Keep -->|"proved dead or family wall (Walls 300s cache);<br/>at most 1/role/30m; records seats_recoveries"| SH
    SH -->|"3. Commit: tenures.hand_over"| Bind --> DB
    SH -->|"4. Tell (post-commit)"| Tell
    SD --> End --> DB
    SD --> Tell
    Ensure --> DB
```

### Who calls what, where each fact lives, and current faults (`28dab6a91`)

- **Authority store:** `engine.sqlite3` holds `seats_tenures` (standing roles use `scope=''`, program Conductors use `scope='program:[ap:P]'`, primary sub-sessions use `sub_ordinal='a'..'z'`), `seats_meta` (`primary_ordinals_aligned_v1` latch), and `seats_recoveries` (30-minute per-role recovery throttle). `tenures.bind` and `tenures.end` are the only tenure writers; neither closes or stops any native session process.
- **Prepared handover sequence (`engine/seats/handover.py`):** `RealStarter` reads the ladder (`oc_seat_posture.standing_seat`, falling back to `standing_roles.toml`'s `agent`), reads the Workflowy launch template (`WorkflowyHTTP.read_note`), creates the new session page (`point.capture` + `node.edit` substituting `{{new session page}}`), and starts the seat (`bash <snapshot>/scripts/oc.sh seat quick --no-wait --json`, passing `OC_SEAT_POSTURE=off` unless `--agent` was explicit and parsing stdout via `oc_receipt.read_receipt`) — all outside any SQLite transaction. Then `tenures.hand_over` commits the CAS on `expect`, and `_tell` sends one post-commit Mail notice (`except Exception` swallowed into a string).
- **Orphan & race seams:**
  - If two prepared `hand_over` calls race and the loser already created a page and started a session before `tenures.hand_over` raises `HandoverConflict`, `handover.hand_over` leaves the newly started session running (`handover.py:124–125` only appends `holds nothing: end it` to the error text).
  - `oc_standing.py` `stop` (`:491–494`) calls `Seats.stand_down(role)` directly with **no caller authority check** and **no `expect` / `expect_session` CAS**, and `tenures.stand_down` only marks the tenure `ended` (`ending='stood_down'`) without closing the underlying native session.
- **Prefix checks, env overrides, unclosed readers & side-effect writes:**
  - `oc_standing.py:72, :497, :514` and `handover.py:97` inspect `session.startswith("agy-")` / `str(to).startswith("agy-")` to detect Neon sessions before calling `background_seat_policy.check_launch` or `oc_agy.exact_id`.
  - `roles.py:29, :118` (and `engine/meta/__init__.py:135`) allow ambient `$OC_STANDING_ROLES` to override `config/standing_roles.toml`.
  - `oc_standing.read_session` (`:108`) calls `Room.open().session(session, fresh=True)` without closing the opened `Store` reader.
  - `oc_managers.manager_state` (`:668–675`) mutates `seats_tenures` as a side effect of reading the directory by calling `adopt_primary` (reconciling the newest `Manager-Session-NNN` Workflowy Dock and open/closed sub-session pages against live 3-backend `read_conversations`, swallowing errors at `:670` and `:705`) and `elect_watch` (reconciling `#mgr-watch` pages via `hand_over`/`stand_down`, swallowing errors at `:674`).
  - `recover.py` (`Walls.__call__:74`, `_now:194`, `_later:203, :217`) swallows posture-read and Mail-notify errors; `RealStarter.start` (`handover.py:198`) resolves `oc.sh` relative to `__file__` (snapshot-pinned) rather than `published_source.stable_entry`.
  - `Keeper._housekeeping` (`scripts/engine/keeper.py:798–831, :966–975`) schedules **9 `_RetentionSlot`s** (`seats:recoveries`, `meta:sessions`, `engine:once`, `engine:events`, `mail:retention`, `prog:boom_runs`, `prog:bookkeeping_items`, `prog:bookkeeping_journals`, `alloc:retention`) and **`6 + len(queue_roles)` `_PieceSlot`s** (`seats:queue:<role>`, `seats:policy`, `seats:offers`, `switchboard`, `meta:history`, `meta:kinds`, `prog:boom_blobs`) — **there is no Marks slot** (see [opc-desk.md](opc-desk.md), *The engine's retention, in the same pass*).
