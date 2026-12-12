# Manager App version two (`opc-v2`)

**Beacon umbrella tag:** `opc-v2` (focused sub-tags: `opc-v2-store`, `opc-v2-updater`, `opc-v2-reader`, `opc-v2-conversation`, `opc-v2-programs`, `opc-v2-toggle`).

Manager App v2 is an independent, low-CPU conversation and programs viewer running on `127.0.0.1:9912`, fronted by V1's thin authenticated reverse proxy on `127.0.0.1:9911` (`/v2/...` and `/api/v2/...`) and exposed inside V1's existing Programs and Conversation panes via tiny V1/V2 toggles that share V1's single session selection.

```mermaid
flowchart TB
    subgraph Browser["Browser (desktop :9911 · phone /m · standalone :9912)"]
        V1UI["V1 Manager App UI<br/>Dictation + Tool + V1/V2 toggles<br/>(owns single selected session ID)"]
        V2Prog["V2 Programs iframe<br/>/v2/?embed=programs<br/>(opc-v2-programs)"]
        V2Conv["V2 Conversation iframe<br/>/v2/?embed=conversation<br/>(opc-v2-conversation)"]
        V1UI <-->|"postMessage: v2-active-session / v2-select-session"| V2Prog & V2Conv
    end

    subgraph V1["V1 Server (:9911 · transcription-pane/server.py)"]
        Auth["V1 Auth Gate (_claude_origin)<br/>loopback · Tailscale · Cloudflare Access JWT"]
        Proxy["Thin Stateless Proxy (_v2_proxy)<br/>/v2/* (GET/HEAD) and /api/v2/* (+ JSON writes)<br/>(opc-v2-toggle · zero V2 logic)"]
        Auth --> Proxy
    end

    subgraph V2["V2 Server (:9912 · manager-v2/server.py · own process & start.sh)"]
        HTTP["V2Handler (ThreadingHTTPServer)<br/>/api/v2/{health,programs,marks,sessions,turns,tools}"]
        Reader["V2Reader (opc-v2-reader)<br/>1 serialized mode=ro SQLite conn<br/>20-chat RAM LRU + in-memory Room programs & marks"]
        Marks["marks_bridge.py (opc-v2-reader · opc-marks)<br/>Room.marks read · engine.mark.MarkStore write<br/>exact V1 subjects (incl. Neon UUIDv5) · 0 idle FDs"]
        ToolFetch["tool_fetch.py (opc-v2-reader)<br/>O(1) native seek/PK fetch (2 MB cap)<br/>never writes to v2.sqlite3"]
        Updater["V2Updater (opc-v2-updater)<br/>1 writer thread · 3 s delta tick<br/>on-demand single-session ingest · daily prune"]
        HTTP --> Reader & ToolFetch & Marks
        Updater -->|"notify(changed_seqs, programs, marks)"| Reader
    end

    subgraph Stores["Storage Boundaries"]
        V2DB[("manager-v2/v2.sqlite3 (opc-v2-store)<br/>3 tables only: sessions, turns, cursors<br/>WAL · zlib thinking >512B · Group V backup")]
        Lib[("ManagerLibrary/manager-v2/<br/>v2-YYYY-MM.jsonl.gz (30d prune)")]
        Claude["~/.claude*/projects/*.jsonl<br/>(dir-mtime + byte offset)"]
        OC[("opencode.db (mode=ro)<br/>rowid > cursor · closed/tick")]
        Neon["~/.gemini/.../brain/*/transcript_full.jsonl<br/>+ native-acp.log (0 host.sqlite3 reads)"]
        Room[("engine.sqlite3 via Room.open()<br/>Room.changes() · closed/tick (0 idle FDs)")]
        Host["host.sqlite3 & rows.sqlite3<br/>NEVER READ"]
    end

    V2Prog & V2Conv --> Auth
    Proxy --> HTTP
    Updater -->|"sole RW conn"| V2DB
    Updater -->|"verified export + batch delete"| Lib
    Reader -->|"sole RO conn + Lock"| V2DB
    Updater -.->|"delta read-only"| Claude & OC & Neon & Room
    Marks -.->|"Room.marks / MarkStore (closed immediately)"| Room
    ToolFetch -.->|"O(1) read-only"| Claude & OC & Neon
```

## Architectural invariants

- **One writer (`V2Updater`):** sole RW SQLite connection, 3 s delta tick with a persisted `bootstrap:v1` floor `cutoff_ms` enforced across restarts (zero historical backfill on restart), realpath-deduplicated `.claude*/projects` roots, OpenCode `opencode.db` (RO, closed per tick), Antigravity `transcript_full.jsonl` + `native-acp.log`, and `Room` opened strictly via `engine.store.default_path()` (closed per tick: `0` idle engine store FDs; archived/sealed programs excluded; canonical Room `status`, `turn_live`, session `context`, and `Room.marks` global program/session marks + shared `tag_defs` passed through without V2 derivation).
- **One serialized reader (`V2Reader`):** single `mode=ro` connection guarded by one `threading.Lock` (no Python 3.12 multi-thread `_sqlite3` GIL convoy), bounded 20-conversation RAM LRU, and in-memory Room programs/context/marks snapshot refreshed by `Updater.notify()`, immediate V2 mark writebacks, and on-demand `Room.session(sid, index_only=True)` + `Room.marks(kind="name", subject="session:<sid>")` enrichment for direct or older session opens (zero reader timer threads, zero stored `programs` table).
- **Shared V1/V2 marks (`marks_bridge.py`):** resolves the engine store strictly via `engine.store.default_path()`, reads strictly through `Room.marks` (conversation name from `Room.marks(kind="name", subject="session:<sid>")`) and `Room.session` (context `occupancy_tokens`, `window_tokens`, `measured_at`, `model` with zero alternate derivation), and writes strictly through `engine.mark.MarkStore` (always closing immediately in `finally:` for `0` idle engine store FDs) using V1's exact canonical subjects (`turn:<sid>@<msg>`, `program:[ap:CORE]`, `session:<sid>`), including deterministic Neon UUIDv5 row IDs (`uuid5(UUID(host_uuid), canonical([native_brain_uuid, step_index]))`) with zero `host.sqlite3`/`rows.sqlite3` reads, and writing V1-compatible `mark_notes('turn')` captured bodies on turn stars.
- **Zero `host.sqlite3` / `rows.sqlite3` reads:** Neon `agy-<host>` ↔ `brain/<native>` resolves 100% from `native-acp.log` + line 0, and Neon turn keys derive deterministically from `(host_uuid, brain_uuid, step_index)`.
- **Zero V2 logic in V1:** V1 only forwards `/v2/*` (`GET`/`HEAD`) and `/api/v2/*` (`GET`/`HEAD` plus bounded JSON `POST`/`PUT`/`DELETE` behind `_claude_origin` + `Content-Type: application/json` CSRF), mounts the tiny V1/V2 toggles wired to V1's single selection state (cleanly resuming/repainting V1 on toggle back), and lets V2's `＋ New` / `↳ Sub` buttons open V1's existing session/sub-session dialogs. In V2's Programs pane, clicking any program opens a dedicated Program Sessions view (`← Programs` back) rather than expanding in place.
