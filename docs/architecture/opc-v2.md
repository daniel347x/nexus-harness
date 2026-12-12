# Manager App version two (`opc-v2`)

**Beacon umbrella tag:** `opc-v2` (focused sub-tags: `opc-v2-store`, `opc-v2-updater`, `opc-v2-reader`, `opc-v2-conversation`, `opc-v2-programs`, `opc-v2-rounds`, `opc-v2-toggle`).

Manager App v2 is an independent, low-CPU conversation, programs, and unified rounds/starred viewer running on `127.0.0.1:9912`, fronted by V1's thin authenticated reverse proxy on `127.0.0.1:9911` (`/v2/<filename>` and `/api/v2/...`). Desktop `sessions.html` direct-mounts V2's shared vanilla-JS Conversation and unified Rounds+Starred modules (`/v2/{v2-marks-client.js,v2-conversation-core.js,v2-rounds-pane.js,markdown.js}` + strictly `.v2-mount`-scoped `/v2/v2-widgets.css`) with **zero Conversation/Rounds iframes** and removes desktop V1's superseded conversation pane and `★ Starred` column. Standalone `:9912` (`manager-v2/static/index.html` + `app.js`) mounts the exact same modules. Desktop Programs keeps its temporary `#v2-programs-toggle` / `#v2-programs-frame` (`/v2/?embed=programs`) until Stage B; phone `/m` (`m.html`, `m.js`, `m-programs.html`, `glare.css`, shared `conversation*.js` / `item-stars.js`) stays untouched until Track 2 direct-mount adoption.

```mermaid
flowchart TB
    subgraph Browser["Browser (desktop :9911 · standalone :9912 · phone /m next in Track 2)"]
        V1UI["Desktop Host Shell (sessions.html + sessions.js)<br/>Dictation target + Tool Inspector + opcNoteEditor + reply.js + read-aloud.js + View<br/>(V1 desktop conv & ★ Starred removed · /m untouched until Track 2)"]
        V2Marks["Shared Client (/v2/v2-marks-client.js)<br/>1 in-memory client over /api/v2/* + shared tag popover + C8 inline editor + 503 state"]
        V2Conv["Direct-Mount Conversation (/v2/v2-conversation-core.js)<br/>(opc-v2-conversation · keyed in-place patcher · reset_epoch · D1 Manager-only read dots · Desk render · opc-glare)"]
        V2Rounds["Direct-Mount Unified Rounds+Starred (/v2/v2-rounds-pane.js)<br/>(opc-v2-rounds · This conv / All · ⚖️ Desk filter · OR/NOT tags · C8 notes · selection/editor-safe polling)"]
        V2Prog["V2 Programs iframe (/v2/?embed=programs)<br/>(opc-v2-programs · temporary until Stage B)"]
        V1UI <-->|"direct JS callbacks & shared DOM (zero conv/rounds iframes)"| V2Conv & V2Rounds
        V2Conv & V2Rounds --> V2Marks
        V1UI <-->|"narrow postMessage: v2-active-session / v2-select-session / v2-marks-changed"| V2Prog
    end

    subgraph V1["V1 Server (:9911 · transcription-pane/server.py)"]
        Auth["V1 Auth Gate (_claude_origin)<br/>loopback · Tailscale · Cloudflare Access JWT"]
        Proxy["Thin Stateless Proxy (_v2_proxy)<br/>/v2/* (GET/HEAD) and /api/v2/* (+ JSON writes)<br/>(opc-v2-toggle · zero V2 logic · clean 503 when :9912 is down)"]
        Auth --> Proxy
    end

    subgraph V2["V2 Server (:9912 · manager-v2/server.py · own process & start.sh)"]
        HTTP["V2Handler (ThreadingHTTPServer)<br/>/v2/<filename> (ALLOWED_STATIC, no-cache)<br/>/api/v2/{health,programs,managers,rounds,decisions/<ruling_id>,notes/<kind>/<id>,marks,sessions,turns,tools}"]
        Reader["V2Reader (opc-v2-reader)<br/>1 serialized mode=ro SQLite conn<br/>20-chat gen-safe RAM LRU · min_dirty_seq & reset_epoch · Room.turns fallback · Room snapshots"]
        Marks["marks_bridge.py (opc-v2-reader · opc-marks)<br/>Room reads (marks w/ include_cleared=True, notes, note w/ include_captured=True, turns, decision, tenures, sessions)<br/>MarkStore writes (marks & full C8 turn notes) · exact V1 subjects · 0 idle FDs"]
        ToolFetch["tool_fetch.py (opc-v2-reader)<br/>O(1) native seek/PK fetch (2 MB cap)<br/>never writes to v2.sqlite3"]
        Updater["V2Updater (opc-v2-updater)<br/>1 writer thread · 3 s delta tick · witness-only marks refresh<br/>Room/LRU Claude watchlist · on-demand ingest · atomic prune"]
        HTTP --> Reader & ToolFetch & Marks
        Updater -->|"notify(changed_seqs, programs, marks, managers, turn_items)"| Reader
    end

    subgraph Stores["Storage Boundaries"]
        V2DB[("manager-v2/v2.sqlite3 (opc-v2-store)<br/>3 tables only: sessions, turns, cursors<br/>WAL · zlib thinking >512B · Group V backup")]
        Lib[("ManagerLibrary/manager-v2/<br/>v2-YYYY-MM.jsonl.gz (30d prune)")]
        Claude["~/.claude*/projects/*.jsonl<br/>(dir-mtime + Room-active/LRU watchlist + byte offset)"]
        OC[("opencode.db (mode=ro)<br/>rowid > cursor · closed/tick")]
        Neon["~/.gemini/.../brain/*/transcript_full.jsonl<br/>+ native-acp.log (0 host.sqlite3 reads)"]
        Room[("engine.sqlite3 via engine.store.default_path() -> Room.open()<br/>Room.{changes,programs,sessions,turns,tenures,marks,notes,note,decision}<br/>closed per call/tick (0 idle FDs) · zero raw archive.sqlite3 SQL")]
        Host["host.sqlite3 & rows.sqlite3<br/>NEVER READ"]
    end

    V2Marks & V2Prog --> Auth
    Proxy --> HTTP
    Updater -->|"sole RW conn"| V2DB
    Updater -->|"verified export + batch delete"| Lib
    Reader -->|"sole RO conn + Lock"| V2DB
    Updater -.->|"delta read-only"| Claude & OC & Neon & Room
    Marks -.->|"Room / MarkStore (closed immediately)"| Room
    ToolFetch -.->|"O(1) read-only"| Claude & OC & Neon
```

## Architectural invariants

- **One direct-mount shared browser core (`v2-marks-client.js`, `v2-conversation-core.js`, `v2-rounds-pane.js`, `v2-widgets.css`):** served at universal `/v2/<filename>` URLs (`ALLOWED_STATIC`, `Cache-Control: no-cache`, `X-Content-Type-Options: nosniff`) identically across loopback, Tailscale Serve, Cloudflare Access, and standalone `:9912`. `v2-widgets.css` is strictly `.v2-mount`-scoped with zero top-level element resets (`:root`, `html`, `body`, `*`, `a`, `button`, `input`, `select`), inheriting host CSS variables with dark standalone fallbacks and GOTCHA #20-compliant tables. `manager-v2/static/app.js` is only the thin standalone `:9912` + `/v2/?embed=programs` shell mounting those exact modules.
- **Direct-mounted desktop integration & `:9912`-down resilience (`sessions.html`, `sessions.js`):** desktop Conversation (`#v2-conv-host`) and Rounds (`#v2-rounds-host`) mount directly with zero Conversation/Rounds iframes, zero cross-iframe conv/rounds `postMessage` relays, zero V1 `conversation*.js` / `conversation-presenter.css` script/link tags loaded on desktop, and dead desktop V1 conversation/rounds DOM/polling/code removed (`#v2-conversation-*`, `#v2-rounds-*`, `#history-events`, `#history-ribbon`, `#history-more-info`, `resumeV1Conversation` deleted; shared V1 `.js` files remain on disk untouched for Track 2 `/m`). Desktop callbacks wire straight into shared host services (`onInspectTool`, `onEditNote` → `opcNoteEditor` omitting `expected_version` when `base` is supplied so C8 merge/keep-both `'displaced'`/retry run cleanly and surfacing `afterSave` C8 notices, `onReply` → `reply.js`, `onReadAloud` → `read-aloud.js`, `onOpenView` → View, `onSelectSession` → Dictation target sync + `#v2-programs-frame` sync, `onNewSession` → V1 dialog overlay). Canonical `jumpToTurn({ sessionId, subject, seq })` is the sole jump signature across all callers. When `:9912` is down (HTTP 503), bootstrap renders a calm non-modal notice and retries `/api/v2/health` to dynamically inject `/v2/*` once up; runtime 503 keeps rendered turns/rounds visible with zero blind mutations and auto-recovers on the 3 s tick.
- **Keyed in-place turn DOM patcher (`patchTurnNode`) & Track 2 `/m` stability:** never replaces unchanged turn nodes; patches streaming prose, thinking, keyed tool cards, and marks in place without collapsing open `<details>` or clearing active user text selections; converges cleanly on file truncation/inode `reset_epoch` changes; guards programmatic scrolls (`programmaticScroll`) and snaps bottom before invoking `afterPatch({ follow, followed })`; makes `setSession(sid)` idempotent with monotonic `pollSeq`; renders Desk-stamped turns via `opcMessageMarkdown.render(..., { desk: true })`; exposes `.v2-mark-btn` / `.v2-read-btn` / `.v2-reply-btn` semantic classes; gates `●/○` read dots, unread counts, and `Mark all read` (with 10 s inline Undo) strictly by D1 canonical Manager identity; and listens to `window` `'opc-glare'`. Rounds includes a per-item read-bit digest in its render signature and defers DOM replacement while an inline note editor or active text selection is inside the list.
- **One writer (`V2Updater`) & one serialized reader (`V2Reader`):** `V2Updater` holds the sole RW connection to `v2.sqlite3` (3 tables only: `sessions`, `turns`, `cursors`) on a 3 s delta tick with persisted `bootstrap:v1` floor `cutoff_ms`, keeps Room non-`ended`/touched and `V2Reader._lru` Claude paths on its direct-stat watchlist regardless of idle age, refreshes Room marks **strictly** on witness change or reset (never on periodic/program ticks), pages `Room.sessions` cleanly and rebuilds `_room_sessions` bounded on full refresh, surfaces Room failures via `_log_error` + `/api/v2/health`, atomically prunes `sessions` + matching `cursors` + caches + reader LRU, and closes `opencode.db` and `Room` every tick (`0` idle FDs). `V2Reader` holds one Lock-serialized `mode=ro` connection, a generation-safe 20-conversation RAM LRU tracking exact `min_dirty_seq` and `reset_epoch`, centralized `Room.turns` fallback (zero raw `archive.sqlite3` SQL), and in-memory Room snapshots (`programs`, `managers`, `marks`, `turn_items`), overlaying inline turn notes into `GET /api/v2/marks?session=<sid>` from RAM with zero extra DB scans.
- **Shared V1/V2 Room & MarkStore bridge (`marks_bridge.py`):** resolves the engine store strictly via `engine.store.default_path()` (zero hardcoded store filenames in `manager-v2/`), hosts the single shared `compact_room_session`, `is_program_archived_or_sealed`, and D1 `is_manager_session` helpers, reads strictly through `Room` (with only the isolated Ticket 1 `read_marks_witness` / `_read_round_reads_since` `MarkStore` revision-check seam until Destination Train 3 `W5-B.5` lands `Room.mark_revisions` on `main`, auto-preferred when present), and closes every handle in `finally:`:
  - **Recent Managers (`GET /api/v2/managers`):** `Room.tenures("primary", limit=12)` + `Room.sessions(kind="manager", limit=20)` + `Room.marks(kind="name", subject_prefix="session:")`, filtered to canonical Room states `starting`, `open`, `closed` and forwarding Room `generation`, `manager_session`, `display`, `context`, `account`, `resumable`, and `can_receive_now` for desktop and Track 2 `/m`.
  - **Unified Rounds + Starred (`GET /api/v2/rounds?scope=conversation|all`):** `This conv` joins active LRU turns with fresh `Room.marks(subject_prefix="turn:<sid>@")` (authoritative for stars/tags with zero stale RAM resurrection) + RAM notes and gates read dots strictly on D1 Manager identity; `All` projects `Room.marks(kind="star", subject_prefix="turn:", include_cleared=True, include_tag_defs=True)` + `Room.marks(kind="tag", subject_prefix="turn:")` + `Room.notes(subject_kind="turn")` — keeping `starred = (cleared_at is None)` and attaching cleared-star metadata ONLY to subjects with a live note or active tag (restoring unstarred-but-noted turns with zero fake stars).
  - **Desk decisions (`⚖️` filter + `GET /api/v2/decisions/<ruling_id>`):** `⚖️` filters Desk-stamped turns across both `This conv` and `All` using `opcMessageMarkdown.deskMessageEntries` (with standalone fallback), renders cobalt/burnt-orange `DR-…` chips + `View ↗` (only when `onOpenView` is provided), and fetches live ruling details on demand via `Room.decision(ruling_id)`.
  - **Full C8 turn notes (`POST /api/v2/marks` + `GET /api/v2/notes/<subject_kind>/<subject_id>`):** `v2-marks-client.js` classifies HTTP 4xx/5xx refusals (`received: true, status`) vs transport/unavailable errors (`received: false, status: 0`) for `note-editor.js`'s `replyReceived(error)`; desktop `opcNoteEditor` and the shared `opcV2Marks.openInlineNoteEditor` send `action: 'set'` with `base`, `operation_id`, `retry`, `parts` and omit `expected_version` so `MarkStore.put_note` runs C8 merge, `'displaced'` keep-both, and empty-clear `base` checks cleanly; `GET /api/v2/notes/<kind>/<id>` reads `Room.note(..., include_captured=True)` on demand so `All` scope stays compact while supporting on-demand saved body expansion.
  - **Archived / unindexed turn fallback (`read_room_turns`):** falls back strictly through `Room.turns(sid, body=True)` (plus `Room.session(sid, index_only=True)`) with zero direct `archive.sqlite3` SQL.
- **Zero `host.sqlite3` / `rows.sqlite3` reads & zero V2 logic in V1:** Neon `agy-<host>` ↔ `brain/<native>` resolves 100% from `native-acp.log` + line 0 with deterministic UUIDv5 row IDs. V1 (`transcription-pane/server.py`) only reverse-proxies `/v2/*` and `/api/v2/*` behind `_claude_origin` + `Content-Type: application/json` CSRF.
