# Manager App version two (`opc-v2`)

**Beacon umbrella tag:** `opc-v2` (focused sub-tags: `opc-v2-store`, `opc-v2-updater`, `opc-v2-reader`, `opc-v2-conversation`, `opc-v2-programs`, `opc-v2-rounds`, `opc-v2-toggle`).

Manager App v2 is an independent, low-CPU conversation, programs, and unified rounds/starred viewer running on `127.0.0.1:9912`, fronted by V1's thin authenticated reverse proxy on `127.0.0.1:9911` (`/v2/<filename>` and `/api/v2/...`). Desktop `sessions.html` direct-mounts V2's shared vanilla-JS Conversation and unified Rounds+Starred modules (`/v2/{v2-marks-client.js,v2-conversation-core.js,v2-rounds-pane.js,markdown.js}` + strictly `.v2-mount`-scoped `/v2/v2-widgets.css`) with **zero Conversation/Rounds iframes** and removes desktop V1's superseded conversation pane and `★ Starred` column. Standalone `:9912` (`manager-v2/static/index.html` + `app.js`) mounts the exact same modules. Desktop Programs keeps its temporary `#v2-programs-toggle` / `#v2-programs-frame` (`/v2/?embed=programs`) until Stage B; phone `/m` (`m.html`, `m.js`, `m-programs.html`, `glare.css`, shared `conversation*.js` / `item-stars.js`) stays untouched until Track 2 direct-mount adoption. Its own store, `manager-v2/v2.sqlite3`, is **Companion Store #10** ([ap:QFDR6V] §3.7): a derived UI read model with a Group `V` 15-minute and daily backup, never an authority.

```mermaid
flowchart TB
    subgraph Browser["Browser (desktop :9911 · standalone :9912 · phone /m next in Track 2)"]
        V1UI["Desktop Host Shell (sessions.html + sessions.js)<br/>Dictation target + Tool Inspector + opcNoteEditor + reply.js + read-aloud.js + View<br/>(V1 desktop conv & ★ Starred removed · /m untouched until Track 2)"]
        V2Marks["Shared Client (/v2/v2-marks-client.js)<br/>1 in-memory client over /api/v2/* + shared tag popover + 503 state"]
        V2Conv["Direct-Mount Conversation (/v2/v2-conversation-core.js)<br/>(opc-v2-conversation · keyed in-place patcher · Recent Managers w/ quota_halt + OC parity · Desk render · opc-glare)"]
        V2Rounds["Direct-Mount Unified Rounds+Starred (/v2/v2-rounds-pane.js)<br/>(opc-v2-rounds · This conv / All · capture_meta + note_versions · ⚖️ Room.decision/rulings · OR/NOT tags · C8 notes)"]
        V2Prog["V2 Programs iframe (/v2/?embed=programs)<br/>(opc-v2-programs · card_summary + canonical status from Room.programs() · temporary until Stage B)"]
        V1UI <-->|"direct JS callbacks & shared DOM (zero conv/rounds iframes)"| V2Conv & V2Rounds
        V2Conv & V2Rounds --> V2Marks
        V1UI <-->|"narrow postMessage: v2-active-session / v2-select-session / v2-marks-changed"| V2Prog
    end

    subgraph V1["V1 Server (:9911 · transcription-pane/server.py)"]
        Auth["V1 Auth Gate (_claude_origin)<br/>loopback · Tailscale · Cloudflare Access JWT"]
        Proxy["Thin Stateless Proxy (_v2_proxy)<br/>/v2/* (GET/HEAD) and /api/v2/* (+ JSON writes; /api/claude/target for process-local targetRef)<br/>(opc-v2-toggle · zero V2 logic · clean 503 when :9912 is down)"]
        Auth --> Proxy
    end

    subgraph V2["V2 Server (:9912 · manager-v2/server.py · own process & start.sh)"]
        HTTP["V2Handler (ThreadingHTTPServer)<br/>/v2/<filename> (ALLOWED_STATIC, no-cache)<br/>/api/v2/{health,programs,managers,rounds,decisions/<ruling_id>,notes/<kind>/<id>,marks,sessions,turns,tools}"]
        Reader["V2Reader (opc-v2-reader)<br/>1 serialized mode=ro SQLite conn<br/>20-chat RAM LRU + in-memory Room programs, managers, marks & turn items"]
        Marks["marks_bridge.py (100% Room-ONLY reads · 0 MarkStore reads)<br/>Reads: Room.{mark_revisions,marks(include_cleared),notes(subject_prefix+capture_meta),note(include_captured),note_versions,tenures,sessions,cards,decision,rulings}<br/>Writes: MarkStore mutators ONLY (marks & full C8 turn notes) · exact V1 subjects · 0 idle FDs"]
        ToolFetch["tool_fetch.py (opc-v2-reader)<br/>O(1) native seek/PK fetch (2 MB cap)<br/>never writes to v2.sqlite3"]
        Updater["V2Updater (opc-v2-updater)<br/>1 writer thread · 3 s delta tick<br/>on-demand single-session ingest · daily 30 d prune"]
        HTTP --> Reader & ToolFetch & Marks
        Updater -->|"notify(changed_seqs, programs+card_summary, marks, managers, turn_items)"| Reader
    end

    subgraph Stores["Storage Boundaries (Companion Store #10 · Strictly Derived UI Read Model — NEVER backs Room.turns)"]
        V2DB[("manager-v2/v2.sqlite3 (Companion Store #10 · §3.7)<br/>3 tables only: sessions, turns, cursors<br/>WAL · zlib thinking >512B · Group V 15m+daily backup")]
        Lib[("ManagerLibrary/manager-v2/<br/>v2-YYYY-MM.jsonl.gz (30 d prune)")]
        Claude["~/.claude*/projects/*.jsonl<br/>(dir-mtime + byte offset)"]
        OC[("opencode.db (mode=ro)<br/>rowid > cursor · closed/tick")]
        AgyParse["scripts/adapters/agy_transcript.py (SOLE shared Neon parser · §3.7 #9)<br/>~/.gemini/.../brain/*/transcript_full.jsonl + native-acp.log + Room map"]
        Room[("engine.sqlite3 via engine.store.default_path() -> Room.open()<br/>Room.{changes,programs(+card_summary),sessions(+quota_halt/OC display),tenures,mark_revisions,marks,notes,note,note_versions,cards,decision,rulings}<br/>closed per call/tick (0 idle FDs)")]
        Host["host.sqlite3 & rows.sqlite3<br/>NEVER READ BY V2"]
    end

    V2Marks & V2Prog --> Auth
    Proxy --> HTTP
    Updater -->|"sole RW conn"| V2DB
    Updater -->|"verified export + batch delete"| Lib
    Reader -->|"sole RO conn + Lock"| V2DB
    Updater -.->|"delta read-only"| Claude & OC & AgyParse & Room
    Marks -.->|"Room reads + MarkStore writes ONLY (closed immediately)"| Room
    ToolFetch -.->|"O(1) read-only"| Claude & OC & AgyParse
```

## Architectural invariants

- **One direct-mount shared browser core (`v2-marks-client.js`, `v2-conversation-core.js`, `v2-rounds-pane.js`, `v2-widgets.css`):** served at universal `/v2/<filename>` URLs (`ALLOWED_STATIC`, `Cache-Control: no-cache`, `X-Content-Type-Options: nosniff`) identically across loopback, Tailscale Serve, Cloudflare Access, and standalone `:9912`. `v2-widgets.css` is strictly `.v2-mount`-scoped with zero top-level element resets (`:root`, `html`, `body`, `*`, `a`, `button`, `input`, `select`), inheriting host CSS variables with dark standalone fallbacks and GOTCHA #20-compliant tables. `manager-v2/static/app.js` is only the thin standalone `:9912` + `/v2/?embed=programs` shell mounting those exact modules.
- **Direct-mounted desktop integration & `:9912`-down resilience (`sessions.html`, `sessions.js`):** desktop Conversation (`#v2-conv-host`) and Rounds (`#v2-rounds-host`) mount directly with zero Conversation/Rounds iframes, zero cross-iframe conv/rounds `postMessage` relays, and desktop V1 conversation DOM/polling removed (`#v2-conversation-*`, `#v2-rounds-*`, `#history-events`, `#history-ribbon`, `#history-more-info`, `resumeV1Conversation` deleted). Desktop callbacks wire straight into shared host services (`onInspectTool`, `onEditNote` → `opcNoteEditor` keeping dictation/Refine/RA&S/`?versions=1`, `onReply` → `reply.js`, `onReadAloud` → `read-aloud.js`, `onOpenView` → View, `onSelectSession` → Dictation target sync + `#v2-programs-frame` sync, `onNewSession` → V1 dialog overlay). When `:9912` is down (HTTP 503), bootstrap renders a calm non-modal notice and retries `/api/v2/health` to dynamically inject `/v2/*` once up; runtime 503 keeps rendered turns/rounds visible with zero blind mutations and auto-recovers on the 3 s tick.
- **Keyed in-place turn DOM patcher (`patchTurnNode`):** never replaces unchanged turn nodes; patches streaming prose, thinking, keyed tool cards, and marks in place without collapsing open `<details>` or clearing active user text selections; invokes `beforePatch`/`afterPatch` hooks for host reading anchors (e.g. Track 2 `/m`), renders Desk-stamped turns via `opcMessageMarkdown.render(..., { desk: true })`, exposes `.v2-mark-btn` / `.v2-read-btn` / `.v2-reply-btn` semantic classes, and listens to `window` `'opc-glare'`.
- **One writer (`V2Updater`):** sole RW SQLite connection, 3 s delta tick with a persisted `bootstrap:v1` floor `cutoff_ms` enforced across restarts (zero historical backfill on restart), realpath-deduplicated `.claude*/projects` roots, OpenCode `opencode.db` (RO, closed per tick), Antigravity `transcript_full.jsonl` + `native-acp.log`, and `Room` opened strictly via `engine.store.default_path()` (closed per tick: `0` idle engine store FDs; archived/sealed programs excluded; canonical 11-row `rules.program_status` status, `turn_live`, `card_summary` (≤ 200 chars), session `context`, recent Manager tenures/sessions, global marks + shared `tag_defs`, and witness-gated turn items passed through without V2 derivation). `Room.programs()` rows travel whole: `notify()` forwards each program's `card_summary` beside its status, never recomputing either.
- **One serialized reader (`V2Reader`):** single `mode=ro` connection guarded by one `threading.Lock` (no Python 3.12 multi-thread `_sqlite3` GIL convoy), bounded 20-conversation RAM LRU, and in-memory Room snapshots (`programs`, `managers`, `marks`, `turn_items`) refreshed by `Updater.notify()`, immediate V2 mark/note writebacks, RAM inline-note overlay into `GET /api/v2/marks?session=<sid>`, and on-demand `Room.session(sid, index_only=True)` + `Room.marks(kind="name", subject="session:<sid>")` enrichment for direct or older session opens (zero reader timer threads, zero stored `programs`/`marks`/`managers` tables).
- **Companion Store #10 (`manager-v2/v2.sqlite3`):** three tables only (`sessions`, `turns`, `cursors`), WAL, `zlib`-compressed `thinking` above 512 B, Group `V` 15-minute and daily backup with a 30-day rolling export to `ManagerLibrary/manager-v2/v2-YYYY-MM.jsonl.gz`. It is a strictly derived UI read model: nothing outside V2 reads it, and it **never backs `Room.turns`** (native transcripts and `engine.sqlite3` remain the conversation authority).
- **Shared V1/V2 Room & MarkStore bridge (`marks_bridge.py`), reads 100% through `Room`:** resolves the engine store strictly via `engine.store.default_path()` (zero hardcoded store filenames anywhere in `manager-v2/`), makes **zero `MarkStore` read calls**, and closes every handle in `finally:`:
  - **Conversation header:** `Room.marks(kind="name", subject="session:<sid>")` and `Room.session(sid)` (`occupancy_tokens`, `window_tokens`, `measured_at`, `model` with zero alternate derivation).
  - **Change witness and round-read cursor:** `Room.mark_revisions()` (`round_reads_since` from `mark_meta` and each `rev:<kind>` revision, with `rev:round-reads:<shard>` when a shard is named) — the retired `MarkStore(room.store).get_meta/revision` reads and the dead `"round-reads-since"` key are gone.
  - **Recent Managers (`GET /api/v2/managers`):** `Room.tenures("primary", limit=12)` + `Room.sessions(kind="manager", limit=20)` + `Room.marks(kind="name", subject_prefix="session:")`, filtered strictly to canonical Room states `starting`, `open`, `closed` (`ended`/`unknown` excluded; only root open `sub_ordinal == ""` tenure is primary) and forwarding Room `generation`, `manager_session`, `display`, `context`, `account`, `resumable`, and `can_receive_now` for desktop and Track 2 `/m`.
  - **Unified Rounds + Starred (`GET /api/v2/rounds?scope=conversation|all`):** `This conv` joins active LRU turns with `Room.marks(subject_prefix="turn:<sid>@")` + RAM notes; `All` projects the witness-gated RAM snapshot of `Room.marks(kind="star", subject_prefix="turn:", include_cleared=True, include_tag_defs=True)` + `Room.marks(kind="tag", subject_prefix="turn:")` + `Room.notes(subject_kind="turn")` — keeping `starred = (cleared_at is None)` and attaching cleared-star metadata ONLY to subjects with a live note or active tag (restoring unstarred-but-noted turns with zero fake stars). Turn notes carry their `capture_meta` (`role`, `time`, `excerpt`, `seq`, `backend`, `label`; ≤ 1024 B) from `Room.notes`; note versions come from `Room.note_versions(subject_kind, subject_id)`.
  - **Desk decisions (`⚖️` filter + `GET /api/v2/decisions/<ruling_id>`):** `⚖️` filters Desk-stamped turns across both `This conv` and `All` using `opcMessageMarkdown.deskMessageEntries` (with standalone fallback), renders cobalt/burnt-orange `DR-…` chips + `View ↗`, and fetches live ruling details on demand via `Room.decision(ruling_id)` (with `Room.cards()` / `Room.decisions(open_only=True)` / `Room.rulings(...)` available on `Room` and zero direct `desk_rulings` reads).
  - **Full C8 turn notes & writes (`POST /api/v2/marks` + `GET /api/v2/notes/<subject_kind>/<subject_id>`):** pre-state reads go strictly through `Room.marks` and `Room` tag definitions (`Room.over` inside the turn-star transaction), and writes go strictly through `engine.mark.MarkStore` mutators forwarding full C8 fields (`base`, `operation_id`, `retry`, `parts`, `expected_version`) into `MarkStore.put_note` (preserving C8 conflict outcomes on empty-text clears with `base`) and attaching compact turn metadata on `kind="tag"` writes for never-starred turns; `GET /api/v2/notes/<kind>/<id>` reads `Room.note(..., include_captured=True)` on demand so `All` scope stays compact while supporting on-demand saved body expansion. Always closed in `finally:` for `0` idle engine store FDs.
- **5-key session display parity (`Room.sessions(kind='manager')`):** `display` carries `cwd`, `actual_model`, `actual_effort`, `workflowy_ready` and `quota_halt` (`{generation, status}` only). OpenCode cards populate cwd/model/effort from the session record and the newest assistant message; a mid-turn OpenCode card without a live answer carries the prior turn's last known model/effort forward in `Meta._plan`.
- **Zero `host.sqlite3` / `rows.sqlite3` reads & zero V2 logic in V1:** Neon `agy-<host>` ↔ `brain/<native>` resolves 100% from `native-acp.log` + line 0 with deterministic UUIDv5 row IDs. V1 (`transcription-pane/server.py`) only reverse-proxies `/v2/*` and `/api/v2/*` behind `_claude_origin` + `Content-Type: application/json` CSRF.
