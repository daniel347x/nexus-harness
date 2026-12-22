# Manager App V2 in-process observation: Room reads, pure engine decoders, and direct-mount panes

**Beacon tags:** `opc-v2`, `opc-v2-reader`, `opc-v2-toggle`, `opc-v2-programs`, `opc-v2-conversation`, `opc-v2-rounds`.
**Related diagrams:** [App surface](opc-app-surface.md) (`opc-app-surface`), [Programs](opc-programs.md) (`opc-programs`), [Manager](opc-manager.md) (`opc-manager`), [view](opc-view.md) (`opc-view`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Kept and replaced whole against merged `2a578068a` source (`manager-v2/{server,reader,marks_bridge}.py`, `manager-v2/static/*.js`, `scripts/{claude,agy,opencode}_records.py`, `transcription-pane/{server,claude_live,history_archive}.py`, `transcription-pane/static/{m,sessions,tag-filter,tool-inspector}.js`). Seam `pending final changed-dependency check`: `App consumer [ap:SSQI4H]`. Programs-pane provenance, recorded times, on-demand closed sessions, and closed-unpurged OpenCode `select_copy` (§3 diagram and notes) replaced in place for `[ap:8N52GQ]` rev 4 Phase A. Room-to-App Manager and session projection (§4 diagram and notes) replaced in place for Send revision 3 (`[ap:OL185V]`: `holds_seat` & `is_primary` projection in `session_meta`, honest `None` in `history_meta`, `seat`/`holds_seat` parity on `managers_payload`, and Room-backed desktop/phone consumers; `docs/architecture/opc-manager.md` §§2–3 hold the paired Send seam). Before grounding (§5) replaced in place with Step 1 After (`[ap:Z1UFJ7]` rev 1.2): `GET /api/v2/reports` parses `include_also` fail-closed, `manager-v2/reader.py::_project_report_item` attaches `phone_links_server.address(core_of(report_ap))` for landed reports (`None` otherwise) across both `reports_payload` and `program_card`, and `v2-programs-pane.js` renders clickable `/r/<ID>/` links in both `openReportsPopover` and `openHoverCard`.

The legacy standalone V2 daemon (`:9912`), private V2 SQLite store, updater threads, and caches are **retired**. What survives — carrying the live `opc-v2*` beacons — is an **in-process stateless dispatcher** (`manager-v2/server.py`) called directly from `transcription-pane/server.py` on `:9911` behind the same verified Dan door, answering every `/api/v2/*` request live from `Room`, the three pure engine record decoders, `history_archive.select_copy`, and `engine.mark.MarkStore`.

Owned V1/V2 request opens use `app_room_hub.open_room` and the existing
`pane_room.SerializedConnection` through `Store.reader(factory=...)`. Only SQLite
execute/fetch/iteration is serialized, not native decoders, provider reads or the request yield.
Explicit borrowed test Rooms/stores retain their ownership. V2 marks still borrow that request's
Room; other direct App and CLI openers keep their existing behavior.

## 1. In-process `:9911` V2 dispatch, pure record decoders, and direct-mount browser panes

```mermaid
flowchart TB
    subgraph BROWSER["Direct-Mount Browser Panes (Single :9911 Origin)"]
        SHELL["transcription-pane/static/sessions.js (desktop: wireV2Direct)<br/>transcription-pane/static/m.js (phone /m)<br/>tag-filter.js · tool-inspector.js (showV2Tool)"]
        V2JS["manager-v2/static/<br/>v2-programs-pane.js · v2-conversation-core.js<br/>v2-rounds-pane.js · v2-marks-client.js · app.js"]
    end

    subgraph HTTP["One HTTP Process · transcription-pane/server.py (:9911)"]
        GATE["Verified door (_request_door / _admit_write · is_dan_door)<br/>routes /v2, /v2/‹asset›, /api/v2/* -> importlib manager-v2.server.dispatch()"]
        V2SRV["manager-v2/server.py::dispatch() (in-process · zero second port)<br/>/api/v2/health · /api/v2/managers · /api/v2/programs[/…] · /api/v2/sessions/…<br/>/api/v2/rounds · /api/v2/reports · /api/v2/decisions/… · /api/v2/notes/… · /api/v2/marks"]
    end

    subgraph READ["Stateless Request-Scoped Readers & Marks Bridge (Zero Store · Zero Cache)"]
        RDR["manager-v2/reader.py (one live read per request)<br/>per-engine read positions:<br/>Claude -> last record uuid · Neon -> last step_index (include_tool_bodies=False on /turns; single-call read_tool_call on /tools/&lt;call_id&gt;) · OpenCode -> whole list<br/>(missing position -> 409 position_unknown; missing fact -> named refusal)"]
        MBR["manager-v2/marks_bridge.py<br/>canonical V1 subjects: program:[ap:CORE] · session:‹sid› · turn:‹sid›@‹msg›<br/>selected subject sets and conversation prefixes before hydration<br/>Neon row UUIDv5 -> agy_records.agy_row_uuid()"]
    end

    subgraph AUTH["Authoritative Data Sources"]
        ROOM[("engine.sqlite3 · Room (I-4) & engine.mark.MarkStore<br/>programs · sessions · prog_* · mark_{marks,notes,meta} · desk_rulings<br/>marks(subjects) and messages(native_ids) select before projection")]
        DEC["Pure Engine Decoders (opc-v2-reader)<br/>scripts/claude_records.py · scripts/agy_records.py · scripts/opencode_records.py"]
        HIST["transcription-pane/history_archive.py::select_copy()<br/>copy chosen from recorded purge, engine, live_state and transcript_path facts;<br/>an unrowed id requires its verified History record"]
    end

    SHELL --> V2JS --> GATE --> V2SRV
    V2SRV --> RDR & MBR
    RDR --> ROOM & DEC & HIST
    MBR --> ROOM
    MBR -. "Neon UUIDv5" .-> DEC
```

Programs, Manager lists, and program-session pages pass their selected identities to the same marks
facade; the global marks endpoint keeps its complete default. Session metadata, turn capture, and
ordinary turns polling read session marks without an unused turn-mark map. Conversation rounds
select their exact turn-subject prefix for marks and notes, while All retains every real item.
Session names are read only for resulting turn items.

Manager pills use one `Room.manager_pills` snapshot: every running Manager role, the five most
recently active non-purged stopped primary Managers, and every non-purged `manager_sub`.
Until the separate explicit-close fact is implemented, no sub-session close is inferred.
Room orders the union by held primary first, then recorded activity and id descending, with
unknown activity last. `recency` is that activity, not creation time. The same read returns
the held-or-latest `primary_seat_number` and label-only `sub_session_labels` from the primary's
recorded children, including siblings omitted from pills. Both sub-session forms use those
labels for display-letter suggestions. The phone preserves Room's list without a week cutoff,
name sort or selected-id insertion; an unlisted selection still uses its exact-session read.

The existing engine decoder supplies the native ids for the returned user turns before the Mail
sender join. A positioned empty slice performs no historical sender query; full/reset reads retain
all required senders, authored metadata, and task-notification fallbacks. Exact subject/native-id
sets are bound as JSON arrays in Room, so selection introduces no bind-count or total-result cap.

## 2. Live `opc-v2*` beacon inventory verified on `2a578068a`

| Beacon label(s) | Live files on `2a578068a` | Role in Destination 2 |
|---|---|---|
| `opc-v2-reader` | `manager-v2/reader.py`, `scripts/claude_records.py`, `scripts/agy_records.py`, `scripts/opencode_records.py`, `transcription-pane/history_archive.py` | Stateless Room/session payload builders (`session_meta`, `programs_payload`, `managers_payload`, `rounds_payload`, `session_payload`, `turns_payload` with lightweight `include_tool_bodies=False, retained=None` Neon card reads, `tool_payload` with single-call `agy_records.read_tool_call` on click, `turn_capture`) and pure engine decoders over each engine's native records and History archive copies (shared with `oc_view`, `usage_db`, and `oc_mem`). |
| `opc-v2`, `opc-v2-toggle` | `transcription-pane/claude_live.py`, `transcription-pane/static/{m,sessions}.js` | Stateless Manager/session read adapters and direct-mount shell wiring (`wireV2Direct`) over `/api/v2/managers` and `/api/v2/sessions/<sid>`. |
| `opc-v2-programs` | `transcription-pane/static/{m,sessions}.js` → `manager-v2/static/v2-programs-pane.js` | Desktop `#v2-programs-host` and phone `#m-programs-host` program cards and session trees read live from `/api/v2/programs`. |
| `opc-v2-conversation` | `transcription-pane/static/{m,sessions,tool-inspector}.js` → `manager-v2/static/v2-conversation-core.js` | Live conversation turns and `showV2Tool` inspector over `/api/v2/sessions/<sid>` and pure decoders. |
| `opc-v2-rounds` | `transcription-pane/static/{m,sessions,tag-filter}.js` → `manager-v2/static/v2-rounds-pane.js` | Unified rounds and starred items read live from `/api/v2/rounds` and `marks_bridge.py`. |

## 3. Programs-pane provenance, hierarchy, times, and on-demand closed sessions

`Room.programs(with_activity=True, …)` and `Room.running_sessions(programs=…)` feed the selected `GET /api/v2/programs` view without an eager stopped-session inventory; `session_meta()` projects `parent`/`parent_id`, raw engine-confirmed `model` (never sourced from `session_context`), `requested_model`, `effort`, `row`, `holds_seat`, `is_primary`, and recorded timestamps with explicit `last_recorded_basis`; `programs_payload()` derives each card's `seat_cards` (up to 3 entries) from the top-level roots of its already-fetched open sessions using recorded `parent` only; `GET /api/v2/programs/<handle>/sessions` (`program_sessions_payload()`) serves program-bounded `Room.sessions(program=handle, …)` slices (`scope=open` with `live=True`, `scope=closed` with `live=False`, optional `newest_first=1`, and bounded open-first `scope=all` up to 300 rows returning open sessions plus newest closed sessions filling the remaining budget without querying closed rows if open rows fill the bound); `v2-programs-pane.js` reads `scope=open` on detail open to render the open forest from recorded `parent`, loads `scope=all` on demand into ONE unified open+closed forest with honest cap/unloaded-closed notices, refreshes only the one visible detail view via a single-shot 60 s timer (stopped on close, hide, `doc.hidden`, and `destroy()`), and preserves `display_name`, provenance, marks, and `history_archive.select_copy()` behavior. The wire scopes remain `open` / `closed` / `all`, mapped to `running` / `stopped` facts rather than a close flag.

```mermaid
flowchart LR
    ROOM_P["Room.programs(with_activity=True, ...) + Room.running_sessions(programs=...)<br/>selected request: running members + batched activity;<br/>no eager stopped-session inventory"]
    ROOM_C["Room.sessions(program=P, live_state='stopped', limit=limit, cursor=cursor)<br/>idx_sessions_program_live_state · limit at most 500 (ONLY on explicit user tap)"]
    MARKS["marks_bridge.read_global_marks() / session marks<br/>name · starred · pinned · tags"]
    META["manager-v2/reader.py::session_meta() (After)<br/>raw model (confirmed or null) · requested_model · effort · holds_seat · is_primary<br/>role · row · started_at · stopped_at · stop_kind · context_at<br/>live_state · last_activity_at · stop_act_generation · ended_by_act · purge_state<br/>last_recorded_at + last_recorded_basis · display_name"]
    PROG["GET /api/v2/programs -> programs_payload()<br/>open_count · first_recorded_* · last_recorded_* (program + open sessions)<br/>capabilities.program_sessions = true · sessions[] (open only)"]
    LAZY["GET /api/v2/programs/‹P›/sessions?scope=closed&limit=..&cursor=..<br/>program_sessions_payload(): verifies Room.program(P) (404 if absent),<br/>maps scope=closed to Room.sessions(program=P, live_state='stopped', ...) through session_meta"]
    UI["manager-v2/static/v2-programs-pane.js (After)<br/>Cards: 'N open' (never '0s') · seat_cards display_name + role/row/model/effort/age<br/>Program times: Started + Last recorded (basis) · Per-program Closed tap button<br/>Detail: Open (M) + explicit 'Load closed sessions' looping cursor to has_more=false<br/>(ephemeral per-view state · zero eager poll · visible errors & pre-C7 History note)"]
    COPY["history_archive.select_copy (After)<br/>purged -> historical (archive.sqlite3)<br/>unpurged OpenCode -> live (opencode_records)<br/>Claude/Neon recorded path -> live; stopped without path -> historical"]

    ROOM_P --> META --> PROG --> UI
    MARKS --> META
    ROOM_C --> META --> LAZY --> UI
    UI -. "click any open/closed/purged row" .-> COPY
```

## 4. Room-to-App Manager & session projection seam (Send rev 3 implemented)

`manager-v2/reader.py::session_meta()` projects Room's stored `holds_seat` and derived `is_primary` (`seat == 'role:primary' and holds_seat is True`) uniformly across `/api/v2/sessions/<sid>`, `/api/v2/programs`, and `/api/v2/rounds`; `history_meta()` preserves honest `None` for archived unrowed records; `managers_payload()` forwards `seat` and `holds_seat` beside `is_primary` for exact parity; and both desktop and phone consumers read these Room facts directly with zero `meta.seat` inference and zero retired `data.target`/`witness` branches.

```mermaid
flowchart LR
    ROOM_CORE["_project_session_core (scripts/engine/room.py)<br/>projects current non-secret facts incl. seat · seat_number · holds_seat (bool)<br/>live_state · last_activity_at · stop_act_generation · ended_by_act;<br/>omits binding_sha256 and retired close / park fields"]
    ROOM_SEAT["Room.manager_pills(roles=manager_conversation_roles())<br/>running Managers + recent stopped primaries + non-purged sub-sessions<br/>primary_id · primary_seat_number · sub_session_labels"]
    S_META["manager-v2/reader.py::session_meta()<br/>projects id, runtime, role, row, seat, seat_number,<br/>holds_seat: bool | None, is_primary: (seat=='role:primary' and holds_seat is True),<br/>state, process, turn, turn_live, context, model, label, is_manager"]
    H_META["manager-v2/reader.py::history_meta()<br/>archived unrowed fallback: honest None for<br/>seat, seat_number, holds_seat, is_primary (copy='historical', archived=True)"]
    S_PAY["session_payload() -> GET /api/v2/sessions/‹sid›<br/>returns {ok, session, context, source, copy, rev}<br/>(single live Room contract; never emits retired target, top-level title, or witness)"]
    M_PAY["managers_payload() -> GET /api/v2/managers<br/>forwards seat & holds_seat beside is_primary = (entry.id == primary)<br/>(exact parity with /api/v2/sessions/‹sid›)"]
    CONS_D["Desktop consumers (app.js · sessions.js · opencode-manager.js)<br/>roomTargetFromSession & roomOpenCodeTargetFromSession read seat/holds_seat/is_primary<br/>(strict live data.session; honest null on archive); currentManager forwards isPrimary;<br/>ensureSendTargetOptions defaults primary -> role:primary, non-primary -> session:‹sid›"]
    CONS_P["Phone consumers (m.js)<br/>managerRow maps seat, holds_seat, is_primary;<br/>sessionTarget reads Room holds_seat/is_primary (honest null; zero meta.seat inference);<br/>refreshRoomState & phoneLoadManagers let fresh Room facts win unconditionally"]

    ROOM_CORE --> S_META
    S_META --> S_PAY
    H_META --> S_PAY
    ROOM_SEAT --> M_PAY
    S_META --> M_PAY
    S_PAY --> CONS_D
    S_PAY --> CONS_P
    M_PAY --> CONS_D
    M_PAY --> CONS_P
```

## 5. Programs-pane HTML reports read & link seam (Step 1 · `[ap:Z1UFJ7]` rev 1.2)

`manager-v2/server.py` parses `include_also` fail-closed on `GET /api/v2/reports` (`400 schema` on non-boolean values) and forwards it to `manager-v2/reader.py::reports_payload`. Both `reports_payload` and `program_card` project every report row through `_project_report_item`, setting `address` via `phone_links_server.address(core_of(item["report_ap"]))` when `state == "landed"` and `None` otherwise (exact parity with `program_cards.typed_card`; zero `address_error` guard). In `manager-v2/static/v2-programs-pane.js`, `openReportsPopover` fetches `/api/v2/reports?program=<handle>&include_also=1`, uses `safeReportHref(item.address)` for clickable title and `HTML ↗` link beside `Page ↗`, marks cross-program links with `also`, displays `updated_at || landed_at || created_at`, and keeps `artifact_path` as non-link metadata; `openHoverCard` renders `Reports (N)` after open `Owed` with clickable `/r/<ID>/` links for landed reports and non-clickable `(being written)` rows for unlanded reports.

```mermaid
flowchart LR
    ROOM["Room.reports(include_also) · Room.card(include_also=True, limit=10)"] --> V2R["manager-v2/reader.py<br/>_project_report_item · reports_payload · program_card"]
    PLS["scripts/phone_links_server.py<br/>address(ident) · /r/&lt;ID&gt;/"] -->|"address(ident) for landed, else None"| V2R
    V2SRV["manager-v2/server.py::dispatch<br/>/api/v2/reports (strict boolean include_also)<br/>/api/v2/programs/&lt;P&gt;/card"] --> V2R
    V2R --> POP["v2-programs-pane.js::openReportsPopover<br/>?program=&amp;include_also=1 · clickable title + HTML ↗ beside Page ↗<br/>also chip · updated_at||landed_at||created_at · non-link artifact_path"]
    V2R --> HOV["v2-programs-pane.js::openHoverCard<br/>timestamps + open Owed + Reports (N) clickable landed links"]
    POP & HOV -. "click /r/&lt;ID&gt;/" .-> PLS
```
