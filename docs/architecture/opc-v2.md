# Manager App V2 in-process observation: Room reads, pure engine decoders, and direct-mount panes

**Beacon tags:** `opc-v2`, `opc-v2-reader`, `opc-v2-toggle`, `opc-v2-programs`, `opc-v2-conversation`, `opc-v2-rounds`.
**Related diagrams:** [App surface](opc-app-surface.md) (`opc-app-surface`), [Programs](opc-programs.md) (`opc-programs`), [Manager](opc-manager.md) (`opc-manager`), [view](opc-view.md) (`opc-view`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Kept and replaced whole against merged `2a578068a` source (`manager-v2/{server,reader,marks_bridge}.py`, `manager-v2/static/*.js`, `scripts/{claude,agy,opencode}_records.py`, `transcription-pane/{server,claude_live,history_archive}.py`, `transcription-pane/static/{m,sessions,tag-filter,tool-inspector}.js`). Seam `pending final changed-dependency check`: `App consumer [ap:SSQI4H]`. Room-to-App Manager and session projection (§4 diagram and notes) replaced in place for Send revision 3 (`[ap:OL185V]`: `holds_seat` & `is_primary` projection in `session_meta`, honest `None` in `history_meta`, `seat`/`holds_seat` parity on `managers_payload`, and Room-backed desktop/phone consumers; `docs/architecture/opc-manager.md` §§2–3 hold the paired Send seam).

The legacy standalone V2 daemon (`:9912`), private V2 SQLite store, updater threads, and caches are **retired**. What survives — carrying the live `opc-v2*` beacons — is an **in-process stateless dispatcher** (`manager-v2/server.py`) called directly from `transcription-pane/server.py` on `:9911` behind the same verified Dan door, answering every `/api/v2/*` request live from `Room`, the three pure engine record decoders, `history_archive.select_copy`, and `engine.mark.MarkStore`.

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
        RDR["manager-v2/reader.py (one live read per request)<br/>per-engine read positions:<br/>Claude -> last record uuid · Neon -> last step_index · OpenCode -> whole list<br/>(missing position -> 409 position_unknown; missing fact -> named refusal)"]
        MBR["manager-v2/marks_bridge.py<br/>canonical V1 subjects: program:[ap:CORE] · session:‹sid› · turn:‹sid›@‹msg›<br/>Neon row UUIDv5 -> agy_records.agy_row_uuid()"]
    end

    subgraph AUTH["Authoritative Data Sources"]
        ROOM[("engine.sqlite3 · Room (I-4) & engine.mark.MarkStore<br/>programs · sessions · prog_* · mark_{marks,notes,meta} · desk_rulings")]
        DEC["Pure Engine Decoders (opc-v2-reader)<br/>scripts/claude_records.py · scripts/agy_records.py · scripts/opencode_records.py"]
        HIST["transcription-pane/history_archive.py::select_copy()<br/>labelled historical copy chosen strictly from recorded purge/close/archive facts"]
    end

    SHELL --> V2JS --> GATE --> V2SRV
    V2SRV --> RDR & MBR
    RDR --> ROOM & DEC & HIST
    MBR --> ROOM
    MBR -. "Neon UUIDv5" .-> DEC
```

## 2. Live `opc-v2*` beacon inventory verified on `2a578068a`

| Beacon label(s) | Live files on `2a578068a` | Role in Destination 2 |
|---|---|---|
| `opc-v2-reader` | `manager-v2/reader.py`, `scripts/claude_records.py`, `scripts/agy_records.py`, `scripts/opencode_records.py`, `transcription-pane/history_archive.py` | Stateless Room/session payload builders (`session_meta`, `programs_payload`, `managers_payload`, `rounds_payload`, `session_payload`, `turns_payload`, `tool_payload`, `turn_capture`) and pure engine decoders over each engine's native records and History archive copies (shared with `oc_view`, `usage_db`, and `oc_mem`). |
| `opc-v2`, `opc-v2-toggle` | `transcription-pane/claude_live.py`, `transcription-pane/static/{m,sessions}.js` | Stateless Manager/session read adapters and direct-mount shell wiring (`wireV2Direct`) over `/api/v2/managers` and `/api/v2/sessions/<sid>`. |
| `opc-v2-programs` | `transcription-pane/static/{m,sessions}.js` → `manager-v2/static/v2-programs-pane.js` | Desktop `#v2-programs-host` and phone `#m-programs-host` program cards and session trees read live from `/api/v2/programs`. |
| `opc-v2-conversation` | `transcription-pane/static/{m,sessions,tool-inspector}.js` → `manager-v2/static/v2-conversation-core.js` | Live conversation turns and `showV2Tool` inspector over `/api/v2/sessions/<sid>` and pure decoders. |
| `opc-v2-rounds` | `transcription-pane/static/{m,sessions,tag-filter}.js` → `manager-v2/static/v2-rounds-pane.js` | Unified rounds and starred items read live from `/api/v2/rounds` and `marks_bridge.py`. |

## 3. Programs-pane session role/row projection

`Room.open_sessions()` and `Room.session()` project `sessions.row` verbatim (or `null`), `manager-v2/reader.py::session_meta()` forwards `row` into `/api/v2/programs` and `/api/v2/sessions/<sid>`, and `manager-v2/static/v2-programs-pane.js` displays non-null `row` verbatim beside `role` while preserving `displayName`, `label`, marks, and all controls.

```mermaid
flowchart LR
    ROOM["Room.open_sessions() / Room.session()<br/>projects 49 non-secret cols<br/>incl. role, row, label, seat"]
    MARKS["marks_bridge.read_global_marks()<br/>mark_marks kind='name', starred, pinned, tags"]
    META["manager-v2/reader.py::session_meta()<br/>projects role, row (exact or null), seat, label/title, marks.name, display_name"]
    PROG["manager-v2/reader.py::programs_payload()<br/>builds programs[].sessions[], seat_cards[] ([:3]), recent[]<br/>all projected via session_meta()"]
    UI["manager-v2/static/v2-programs-pane.js (After)<br/>buildSessionRow: [sess.role, sess.row, sess.state, ...]<br/>inline seat_cards: [seat.role || seat.kind, seat.row, ...]<br/>hover seat_cards: [seat.role, seat.row, seat.state, ...]<br/>(verbatim row when non-null, omitted when null; preserves displayName & renameBtn)"]

    ROOM --> META
    MARKS --> META
    META --> PROG --> UI
```

## 4. Room-to-App Manager & session projection seam (Send rev 3 implemented)

`manager-v2/reader.py::session_meta()` projects Room's stored `holds_seat` and derived `is_primary` (`seat == 'role:primary' and holds_seat is True`) uniformly across `/api/v2/sessions/<sid>`, `/api/v2/programs`, and `/api/v2/rounds`; `history_meta()` preserves honest `None` for archived unrowed records; `managers_payload()` forwards `seat` and `holds_seat` beside `is_primary` for exact parity; and both desktop and phone consumers read these Room facts directly with zero `meta.seat` inference and zero retired `data.target`/`witness` branches.

```mermaid
flowchart LR
    ROOM_CORE["Room._project_session_core (room.py)<br/>exports 49 non-secret cols incl.<br/>seat · seat_number · holds_seat (bool) · close_requested_at<br/>(UNIQUE idx_sessions_seat_held)"]
    ROOM_SEAT["Room.seat('role:primary') & Room.open_sessions(role)<br/>held primary holder + seat_number<br/>(fallback Room.seat_latest_number when no_holder)"]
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
