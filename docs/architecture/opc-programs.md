# Manager App `:9911` Programs server, AppRoomHub, host observers, cards, and seal queue

**Beacon tag:** `opc-programs` (this page). `opc-pane` is the Manager App umbrella; `opc-room-api` covers the App's single engine reader (`app_room_hub.py`).
**Scope boundary (resolves Stage B overlap with [opc-v2.md](opc-v2.md)):**
- **Browser Programs UI:** lives in [opc-v2.md](opc-v2.md) (`manager-v2/static/v2-programs-pane.js`, direct-mounted into desktop `#v2-programs-host`, phone `#m-programs-host`, and standalone `:9912`). Stage B deleted `m-programs.html` and excised the V1 browser polling stack from `sessions.js` and `m.js` (no 600 ms `poll()`, no 3 s `/api/claude/sessions` list, no 15 s `ocList()`, no 10 s `loadProgramCards`/`item-favorites`, no `conversation-rounds.js`).
- **This page (current state at `28dab6a91`):** owns the surviving `:9911` V1 server routes (`transcription-pane/server.py`), the sole engine reader (`AppRoomHub`), the host/OpenCode observers (`ClaudeHostObserver`, alias `ClaudeList`; `OpenCodeNativeObserver`), `SnapshotBuilder`, `SealQueue`, `SealScan`, the surviving narrow browser callers (composer-only `/api/cards` hold, exact-row `/api/claude/sessions`), and the **orphaned** server routes (`/api/program-seal`, `/api/opencode/programs`).
- Related: [opc-v2.md](opc-v2.md), [opc-host-callers.md](opc-host-callers.md), [opc-manager.md](opc-manager.md), [opc-app-surface.md](opc-app-surface.md), [opc-view.md](opc-view.md).

---

## 1. Surviving `:9911` callers vs orphaned V1 routes, and the single-reader Hub topology

```mermaid
flowchart LR
    subgraph CALLERS["Actual Callers of :9911 Programs / Card / Seal Routes at 28dab6a91"]
        COMP["Desktop composer-only hold (sessions.js:865-934)<br/>GET /api/cards?ids=‹1 id›&amp;since=V&amp;hold=25 (composer ONLY, not conversation)"]
        EXACT["Exact-row lookups &amp; Standing Agents<br/>GET /api/claude/sessions?executionId=|uuid= (app.js:589,3145; standing-agents.js:271)<br/>GET /api/claude/target?executionId= · /api/claude/turns · /api/claude/glance"]
        PC_CALL["Remaining /api/program-cards callers ONLY:<br/>context-service.js:234 (?core=) · scripts/oc_starred.py:25"]
        ORPHAN["ZERO BROWSER CALLERS (Server alive, UI excised in Stage B):<br/>GET/POST /api/program-seal (dead CSS sessions.css:562-583; stale help-content.js:7508)<br/>GET /api/opencode/programs (comments only in m.js)<br/>(Browser Programs pane now mounts V2 v2-programs-pane.js -> :9912; see opc-v2.md)"]
    end

    subgraph ENG["engine.sqlite3 (WAL · single mutators per module)"]
        EV["engine_events<br/>SESSION + PROG + TENURE + MARK_EVENT_KINDS"]
        MT["meta_* · seats_tenures · prog_cards/owed/reports/records/meta · mark_*"]
    end

    subgraph HUB["Manager App · sole engine reader (app_room_hub.py)"]
        ARH["AppRoomHub: 1 daemon · 1 non-reentrant _io_lock (HubReentrancyError)<br/>1 shared Store.reader -> Room + MarkStore · table_census · 0 idle FDs<br/>5 s demand-driven health · closed named reads · unavailable -> HTTP 503"]
        SNAP["Frozen CoW HubSnapshot (MappingProxyType)<br/>sessions · programs · cards_by_program · marks · seals_latest · seal_queue<br/>pauses_by_program · primary_holder · placements · names · migration flags"]
        ARH --> SNAP
    end

    subgraph OBS["Observers, Builder &amp; Seal Queue (:9911 · transcription-pane/)"]
        CHO["ClaudeHostObserver (claude_live.py:701; alias ClaudeList :2540)<br/>Thread 'claude-host-observer' (:889) · 10 s host health · seat_turn(room_evidence=SNAP)<br/>10-min since-delta log · watched card/1 map · exact-row lookup lane (≤4 in flight)<br/>Note: claude_reader.context_readout_for_uuid(:1689) IS STILL ALIVE"]
        ONO["OpenCodeNativeObserver (opencode_programs.py:493)<br/>Hub RAM maps + optional :4096 HTTP enrich (httpDegraded on outage)"]
        BLD["SnapshotBuilder (pane_program_cards.py)<br/>RAM-only projection over Hub cards_by_program, stars, seals, pauses &amp; SealScan;<br/>requires BOTH prog_meta['records_migrated_at'] AND prog_cards_meta['migrated_at']"]
        SQ["SealQueue (seal_queue.py:156) &amp; SealScan (:545)<br/>GET /api/program-seal reads Hub RAM seal_block (zero request-thread SQL!)<br/>POST writes prog_records(kind='seal_request') -> 1 worker spawns oc.sh seal|release|pause<br/>(--reopen/--revoke/--undo; 2 s gap, 10 m timeout, PR_SET_PDEATHSIG)<br/>SealScan: 30-min nice-19 child 'oc.sh seal --unsealed' -> child-owned seal-roots.json"]
    end

    SEP["Separate stores (SerializedConnection retained)<br/>usage.sqlite · history/archive.sqlite3 · opencode-managers.sqlite3"]

    EV & MT --> ARH
    SNAP --> CHO & ONO & BLD & SQ
    COMP & EXACT --> CHO
    PC_CALL --> BLD
    ORPHAN -. "reachable only by hand-crafted HTTP" .-> SQ & ONO
    SQ -->|"POST mutator -> refresh_domain_sync (2 s -> 503 if timeout)"| MT
```

---

## 2. Host observer (`ClaudeHostObserver`), single-carrier projection, and seal queue details

```mermaid
flowchart TD
    Follower["ClaudeHostObserver (claude_live.py:701; alias ClaudeList :2540)<br/>Thread 'claude-host-observer' (:889); ≤1 lap/s while active within 600 s; sleeps after 60 s"]
    Lap["ClaudeHostObserver.follow (one lap)"]
    Health["Host health every 10 s (10 s backoff on outage)"]
    Changes["AppRoomHub RAM snapshot (zero Room/Store opens inside observer)"]
    Cards["_sync_cards: watched card/1 map (600 s); overlays A7 Room-unknown precedence"]
    Fill["_fill: Hub session/program maps + narrow host display enrichment;<br/>Room Conductor tenure wins over native role (forks excluded)"]
    Members["_membership: universe() per view; admits running Room programs to week;<br/>Room-unknown excluded from live view"]
    Project["_refresh_projections: held rows reconciled from Hub RAM _room_items"]
    Build["_build: immutable snapshot + 10-min delta log + cards/card_rev"]
    Lane["ClaudeHostObserver.lookup (request-thread exact row, ≤4 in flight)<br/>Hub snapshot + optional seat_turn.card -> locked lookup table drained by _drain_lookups"]
    Client["PaneHostClient.call: 1 method per fresh Unix socket, 12 s budget, caller: app"]
    Host["Claude host (core loop + Reader)"]

    Follower --> Lap
    Lap --> Health & Changes & Cards & Fill & Members
    Health & Cards & Fill --> Client --> Host
    Lap --> Project --> Build
    Lane --> Client
    Lane -->|"_drain_lookups"| Build
```

### Single-carrier session context (`card/1` → `Meta` → `Room` → observers)
- `card_writer._claude_context` and `_neon_context` pack `context` (`<= 512 B`), `display`, public `account`, and `prompt_drift` onto `card/1`; `Meta._plan` writes `facts['card1']` and emits `engine_events('session.context')` (suppressed if `seat.ended` fired); `Room._session_data` projects `generation`, `account`, `manager_session`, `display`, `prompt_drift`, and `context`.
- `ClaudeHostObserver.follow` refreshes `lastContext`/`contextReadout` on `session.context` events without `_fill()`. **Correction from prior diagram:** `_learn_windows` and `_host_context_windows` are deleted, but `ClaudeReader.context_readout_for_uuid` (`transcription-pane/claude_reader.py:1689`) **still exists and reads the native JSONL transcript tail**.

### Seal / Unseal / Release / Revoke / Pause / Unpause (`Handler._program_seal_route` & `SealQueue`)
- **HTTP route (`server.py:5259-5319`):** `GET /api/program-seal` answers from `self._seal_block()` (`pane_program_cards.py:220-232`) — strictly **Hub RAM** (`HubSnapshot.seals_latest`, `HubSnapshot.seal_queue`, plus `SealScan.status()`), making zero request-thread SQL reads. `POST /api/program-seal` validates `schemaVersion=1` and dispatches `seal | release | release_revoke | pause | unpause` (pause/unpause single-item only), `unseal`, `cancel`, `resume`, or `dismiss` to `SealQueue`, then waits up to 2 s on `get_hub().refresh_domain_sync(event_id)`. Pre-cutover (`ProgNotMigrated`) answers HTTP `503 prog_migration_pending` with `Retry-After: 5`.
- **Worker (`seal_queue.py:156, 350-366, 515`):** persists entries in `engine.sqlite3:prog_records(kind='seal_request')` and pause/deadline/dock state in `prog_meta('seal_queue_meta')` (legacy `seal-queue.json`, `.lock`, and `program-seals.jsonl` survive only as one-time migration inputs in `scripts/engine/prog/migrate.py:6, 17, 227, 317`). One worker thread drains one child at a time (`oc.sh seal|release|pause` with `--json`, `--reopen`, `--revoke`, `--undo`; 2 s gap; 10-minute process-group deadline; `PR_SET_PDEATHSIG`).
- **Orphaned UI status at `28dab6a91`:** **zero** browser scripts fetch `/api/program-seal` (`sessions.css:562-583` retains dead `.program-card*`/`.program-seal-*` CSS rules; `help-content.js:7508` still tells Dan he can seal "from the App"). `v2-programs-pane.js` renders read-only Room cards and reports only.

### Batch Room reads & cost growth (`28dab6a91`)
- `Room.sessions(programs=[...], include_history=True)` chunks at 500 handles under one global `(COALESCE(recency, created, 0), id)` cursor and unions live rows with History-pruned rows (`LibraryHistory.pruned_for_programs`, excluding `kind='warm'`); `Room.program_reach` uses one RO `archive.sqlite3` open; `open_tenure` carries 5 statuses (`live`, `not_live`, `NO_ROW`, `SEALED`, `UNKNOWN`).
- `SealScan` runs every 30 min as a `nice -19` child (`oc.sh seal --unsealed --json --root-cache PATH --changed-since MARK`), owning `$XDG_STATE_HOME/opencode-companion/pane/seal-roots.json`; a full scan reads every unsealed Workflowy root at startup, daily, or on unreadable cache/Program Core.
- `AppRoomHub` follows `Room.changes` (7 columns) with CoW subtree reuse; mutations open `Store.open()` and wait up to 2 s on `refresh_domain_sync` (timeout answers no-store HTTP `503` with `committed: true, snapshot_fresh: false`). `SerializedConnection` (`pane_room.py:57`) remains only for `usage.sqlite`, `history/archive.sqlite3`, and `opencode-managers.sqlite3`.
