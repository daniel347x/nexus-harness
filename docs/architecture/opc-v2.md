# Manager App version two (`opc-v2`)

**Beacon umbrella tag:** `opc-v2` (focused sub-tags: `opc-v2-store`, `opc-v2-updater`, `opc-v2-reader`, `opc-v2-conversation`, `opc-v2-programs`, `opc-v2-rounds`, `opc-v2-toggle`).

Manager App v2 is an independent, low-CPU conversation, programs, and unified rounds/starred viewer running on `127.0.0.1:9912`, fronted by V1's thin authenticated reverse proxy on `127.0.0.1:9911` (`/v2/...` and `/api/v2/...`) and exposed inside V1's existing Programs, Conversation, and Rounds panes via tiny V1/V2 toggles that share V1's single session selection. Desktop V1's separate `★ Starred` panel is absorbed into V2's unified Rounds pane; phone `/m` (`#m-starred`, `item-stars.js`, `/api/marks/*`) stays intact.

```mermaid
flowchart TB
    subgraph Browser["Browser (desktop :9911 · phone /m · standalone :9912)"]
        V1UI["V1 Manager App UI<br/>Dictation + Tool + V1/V2 toggles<br/>(owns single selected session ID · desktop ★ Starred removed · phone /m intact)"]
        V2Prog["V2 Programs iframe<br/>/v2/?embed=programs<br/>(opc-v2-programs)"]
        V2Conv["V2 Conversation iframe<br/>/v2/?embed=conversation<br/>(opc-v2-conversation · Recent Managers dropdown)"]
        V2Rounds["V2 Rounds iframe<br/>/v2/?embed=rounds<br/>(opc-v2-rounds · unified Rounds + Starred)"]
        V1UI <-->|"postMessage: v2-active-session / v2-select-session / v2-jump-turn / v2-jump-latest / v2-marks-changed"| V2Prog & V2Conv & V2Rounds
    end

    subgraph V1["V1 Server (:9911 · transcription-pane/server.py)"]
        Auth["V1 Auth Gate (_claude_origin)<br/>loopback · Tailscale · Cloudflare Access JWT"]
        Proxy["Thin Stateless Proxy (_v2_proxy)<br/>/v2/* (GET/HEAD) and /api/v2/* (+ JSON writes)<br/>(opc-v2-toggle · zero V2 logic)"]
        Auth --> Proxy
    end

    subgraph V2["V2 Server (:9912 · manager-v2/server.py · own process & start.sh)"]
        HTTP["V2Handler (ThreadingHTTPServer)<br/>/api/v2/{health,programs,managers,rounds,decisions,marks,sessions,turns,tools}"]
        Reader["V2Reader (opc-v2-reader)<br/>1 serialized mode=ro SQLite conn<br/>20-chat RAM LRU + in-memory Room programs, managers, marks & turn items"]
        Marks["marks_bridge.py (opc-v2-reader · opc-marks)<br/>Room reads (marks, notes, tenures, sessions, cards, decisions)<br/>MarkStore writes (marks & turn notes) · exact V1 subjects · 0 idle FDs"]
        ToolFetch["tool_fetch.py (opc-v2-reader)<br/>O(1) native seek/PK fetch (2 MB cap)<br/>never writes to v2.sqlite3"]
        Updater["V2Updater (opc-v2-updater)<br/>1 writer thread · 3 s delta tick<br/>on-demand single-session ingest · daily prune"]
        HTTP --> Reader & ToolFetch & Marks
        Updater -->|"notify(changed_seqs, programs, marks, managers, turn_items)"| Reader
    end

    subgraph Stores["Storage Boundaries"]
        V2DB[("manager-v2/v2.sqlite3 (opc-v2-store)<br/>3 tables only: sessions, turns, cursors<br/>WAL · zlib thinking >512B · Group V backup")]
        Lib[("ManagerLibrary/manager-v2/<br/>v2-YYYY-MM.jsonl.gz (30d prune)")]
        Claude["~/.claude*/projects/*.jsonl<br/>(dir-mtime + byte offset)"]
        OC[("opencode.db (mode=ro)<br/>rowid > cursor · closed/tick")]
        Neon["~/.gemini/.../brain/*/transcript_full.jsonl<br/>+ native-acp.log (0 host.sqlite3 reads)"]
        Room[("engine.sqlite3 via engine.store.default_path() -> Room.open()<br/>Room.{changes,programs,sessions,tenures,marks,notes,cards,decisions}<br/>closed per call/tick (0 idle FDs)")]
        Host["host.sqlite3 & rows.sqlite3<br/>NEVER READ"]
    end

    V2Prog & V2Conv & V2Rounds --> Auth
    Proxy --> HTTP
    Updater -->|"sole RW conn"| V2DB
    Updater -->|"verified export + batch delete"| Lib
    Reader -->|"sole RO conn + Lock"| V2DB
    Updater -.->|"delta read-only"| Claude & OC & Neon & Room
    Marks -.->|"Room / MarkStore (closed immediately)"| Room
    ToolFetch -.->|"O(1) read-only"| Claude & OC & Neon
```

## Architectural invariants

- **One writer (`V2Updater`):** sole RW SQLite connection, 3 s delta tick with a persisted `bootstrap:v1` floor `cutoff_ms` enforced across restarts (zero historical backfill on restart), realpath-deduplicated `.claude*/projects` roots, OpenCode `opencode.db` (RO, closed per tick), Antigravity `transcript_full.jsonl` + `native-acp.log`, and `Room` opened strictly via `engine.store.default_path()` (closed per tick: `0` idle engine store FDs; archived/sealed programs excluded; canonical Room `status`, `turn_live`, session `context`, recent Manager tenures/sessions, global marks + shared `tag_defs`, and witness-gated turn items passed through without V2 derivation).
- **One serialized reader (`V2Reader`):** single `mode=ro` connection guarded by one `threading.Lock` (no Python 3.12 multi-thread `_sqlite3` GIL convoy), bounded 20-conversation RAM LRU, and in-memory Room snapshots (`programs`, `managers`, `marks`, `turn_items`) refreshed by `Updater.notify()`, immediate V2 mark/note writebacks, and on-demand `Room.session(sid, index_only=True)` + `Room.marks(kind="name", subject="session:<sid>")` enrichment for direct or older session opens (zero reader timer threads, zero stored `programs`/`marks`/`managers` tables).
- **Shared V1/V2 Room & MarkStore bridge (`marks_bridge.py`):** resolves the engine store strictly via `engine.store.default_path()` (zero hardcoded store filenames anywhere in `manager-v2/`), reads strictly through `Room`:
  - Conversation header: `Room.marks(kind="name", subject="session:<sid>")` and `Room.session(sid)` (`occupancy_tokens`, `window_tokens`, `measured_at`, `model` with zero alternate derivation).
  - Recent Managers dropdown (`GET /api/v2/managers`): `Room.tenures("primary", limit=12)` + `Room.sessions(kind="manager", limit=20)` + `Room.marks(kind="name", subject_prefix="session:")`, filtered strictly to canonical Room states `starting`, `open`, `closed` (`ended`/`unknown` excluded; dropdown hidden when empty).
  - Unified Rounds + Starred (`GET /api/v2/rounds?scope=conversation|all`): `This conv` joins the active conversation's LRU turns with `Room.marks(subject_prefix="turn:<sid>@")` + `Room.notes(subject_kind="turn")`; `All` projects the witness-gated RAM snapshot of `Room.marks(kind="star"|"tag", subject_prefix="turn:")` + `Room.notes(subject_kind="turn")` + shared `tag_defs` (witness keys: `stars`, `showcase`, `bookmarks`, `item-tags`, `session-names`, `item-favorites`, `turn`, `round_reads_since`).
  - Desk decisions (`GET /api/v2/decisions`, `⚖️` toggle): on-demand `Room.cards()` + `Room.decisions(open_only=True)` (zero transcript regex scraping, zero direct `desk_rulings` reads).
  - Writes (`POST /api/v2/marks`): strictly through `engine.mark.MarkStore` (`set_mark`, `clear_mark`, `put_note("turn", ...)`, `delete_note("turn", ...)`, `put_tag_def`), always closing immediately in `finally:` for `0` idle engine store FDs, using V1's exact canonical subjects (`turn:<sid>@<msg>`, `program:[ap:CORE]`, `session:<sid>`), including deterministic Neon UUIDv5 row IDs (`uuid5(UUID(host_uuid), canonical([native_brain_uuid, step_index]))`) with zero `host.sqlite3`/`rows.sqlite3` reads.
- **Unified V2 Rounds pane (`opc-v2-rounds`):** combines Rounds and Starred into one pane (`/v2/?embed=rounds`, defaulting to V2 in desktop V1's Rounds column, and toggleable standalone) with `This conv` vs `All` scope switch, star/unstar, inline add/edit/delete turn notes, `Collapse notes` toggle, shared tags (multi-select OR + right-click or 450 ms press-and-hold for NOT where NOT always wins), `●`/`○` read dots + `Mark all read`, `⚖️` Room decisions view, and `v2-jump-turn` / `v2-marks-changed` cross-iframe sync. Desktop V1's separate `★ Starred` toggle and column (`#stars-pane`, `#pane-stars`, `#ribbon-stars`, `#stars-divider`) are removed; phone `/m` (`m.html`/`m.js`/`m-programs.html`/`item-stars.js`/`/api/marks/*`) remains untouched.
- **Zero `host.sqlite3` / `rows.sqlite3` reads:** Neon `agy-<host>` ↔ `brain/<native>` resolves 100% from `native-acp.log` + line 0, and Neon turn keys derive deterministically from `(host_uuid, brain_uuid, step_index)`.
- **Zero V2 logic in V1:** V1 only forwards `/v2/*` (`GET`/`HEAD`) and `/api/v2/*` (`GET`/`HEAD` plus bounded JSON `POST`/`PUT`/`DELETE` behind `_claude_origin` + `Content-Type: application/json` CSRF), mounts the tiny V1/V2 toggles on Programs, Conversation, and Rounds wired to V1's single selection state (pausing V1 conversation polling and V1 rounds outline while V2 owns those panes, cleanly resuming/repainting V1 on toggle back), and lets V2's `＋ New` / `↳ Sub` buttons open V1's existing session/sub-session dialogs. In V2's Programs pane, clicking any program opens a dedicated Program Sessions view (`← Programs` back) rather than expanding in place.
