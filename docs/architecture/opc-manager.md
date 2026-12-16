# Manager launch, operational view, standing seats, App presses, and Claude account switch

**Beacon tags:** `opc-manager`, `opc-pane`, `opc-app-surface`.
**Related diagrams:** [App surface](opc-app-surface.md) (`opc-app-surface`), [Programs](opc-programs.md) (`opc-programs`), [V2 in-process observation](opc-v2.md) (`opc-v2`), [host core](opc-host-core.md) (`opc-host-core`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`).
**Status:** Replaced whole against merged `2a578068a` source (`transcription-pane/{server,claude_accounts,claude_renewal,claude_launch,claude_live}.py`, `transcription-pane/static/{app,account-switch,sessions,m}.js`, `scripts/oc_managers.py`, `scripts/oc_standing.py`, `scripts/oc_claude_restart.py`, `scripts/oc_steer.py`, `scripts/claude_headless/manager.py`, `scripts/claude_manager_headless.py`; Dan's Cut 4 `[ap:CDRNX9]` applied — cancel route removed from `server.py`, zero private switch JSON, zero idle-close restart flag). Seams `pending final changed-dependency check`: `B1 C3` and `account-switch [ap:UC8EUD]` (`static/account-switch.js` cancel-button cleanup).

The primary Manager (`role:primary`), its sub-sessions (`NNN-x`), and the three standing seats (`role:inbox`, `role:desk`, `role:allocator`) are governed strictly by `engine.sqlite3` (`Room.seat`, `Room.session`, `Room.seat_by_number`). Manager App presses route through `transcription-pane/server.py` under `app:oc-manager-app` + `is_dan_door`, while CLI inspection and seating run through `oc_managers.py` (`O2`), `oc_standing.py` (`O1`/`O5`), and `oc_claude_restart.py`.

## 1. Manager launch, App presses, and Claude account switch (`2a578068a`)

```mermaid
flowchart TB
    subgraph UI["Manager App Browser UI (transcription-pane/static/)"]
        DESK_UI["app.js · sessions.js (desktop /) · m.js (phone /m)<br/>New Manager · Send (POST /api/send) · Close · Seal/Reopen/Pause<br/>Effort control · Claude & ChatGPT account switchers"]
        AC_JS["account-switch.js · claude-renewal.js · chatgpt-accounts.js<br/>(account-switch.js cancel-button cleanup: [ap:UC8EUD] pending)"]
    end

    subgraph APP["Manager App Server (:9911 · app:oc-manager-app + is_dan_door)"]
        LAUNCH_R["POST /api/launch-manager · GET /api/claude/launch-defaults<br/>claude_launch.py -> model_catalog + claude_headless/manager.py"]
        LIVE_R["claude_live.py (stateless per-request)<br/>ClaudeFacade · PaneHostClient · PaneManagerClient<br/>room_session() · room_open_managers() · shared_history_read()"]
        ACC_R["GET/POST /api/claude/{accounts,account-default,account-switch,account-renewal}<br/>(Cut 4 [ap:CDRNX9]: cancel route deleted from server.py)<br/>claude_accounts.py::AccountSwitch -> engine.login + oc_claude_restart.py<br/>claude_renewal.py::LoginRenewals -> Room.login_watch_health + browser flow"]
        SEND_R["POST /api/send -> Mail.send (F4 X14 door & provenance)<br/>POST /api/session/close · POST /api/program-seal"]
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
```

## 2. Key Manager boundaries verified on `2a578068a`

| Surface | Source path | Verified Destination 2 behavior |
|---|---|---|
| Claude account switch | `server.py`, `claude_accounts.py`, `oc_claude_restart.py` | Serves `/api/claude/{accounts,account-default,account-switch,account-renewal}` only (Cut 4 cancel route removed from `server.py`); commits via `engine.login` + synchronous `oc_claude_restart.py` (no private switch JSON or idle-close flag). |
| Claude login renewal | `transcription-pane/claude_renewal.py` | Reads `Room.login_watch_health` directly (never infers login health); drives Unit 3's single browser sign-in flow. |
| Manager operational view | `scripts/oc_managers.py` | Strictly read-only over `Room` (`seat`, `session`, `deadline`, `standing_stand_down`, `program_waits`) plus read-only `oc_steer.manager_admission` (X-8). |
| Core-closed Manager rows | `scripts/oc_steer.py` (Cut 3 `[ap:CDRNX9]`) | Open and `🔚` page-closed (`close_requested_at IS NULL`) `NNN` / `NNN-x` sessions stay addressable; core-closed (`close_requested_at IS NOT NULL`) Manager rows refuse `target_closed` (zero continuation tip). |
| Standing seats | `scripts/oc_standing.py` | 6 kept verbs (`holder`, `hand-over`, `recover`, `stop`, `wait-on`, `check-in`); `oc-standing-recover.service` and `oc-check-in.service` run as declared system timers. |
