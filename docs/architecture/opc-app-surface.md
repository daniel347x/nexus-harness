# Manager App Metadata Surface, Marks Registry, Browser Storage & JS Mirrors

**Beacon tag:** `opc-app-surface`.
Related tags: `opc-pane`, `opc-marks`, `opc-programs`, `opc-view`, `opc-rounds`, `opc-conversation`,
`opc-program-core`, `opc-agents-prompts`.
Neighbouring diagrams keep their own depth: [Programs pane](opc-programs.md), [View page](opc-view.md),
[Manager launch](opc-manager.md), [durable rows](opc-rows.md), [data map](opc-data-map.md), and
[stores](opc-stores.md).

**Scope:** Post-cutover Manager App frontend metadata contract (`GET /api/app/metadata`, all 12
descriptor families), declarative `marks.Registry.descriptors()` preserving `[ap:R8N6LO]`'s
zero-FD read-only `Store.reader()` mark polling and all 5 client-side JS hooks, deduplicated
Python constants (`session_card.DECIDER_KINDS`, `note_saves.NOTE_LIMIT`, `VIEW_SUMMARY_SKIP_HEADINGS`,
`standing_agents.WORDS` with `in_wake`), promoted typed columns on `opencode-managers.sqlite3:operations`,
discriminated `/api/glimpse/*` envelopes, typed browser-storage record wrappers, and browser JS
consumers hydrated strictly from `opcAppMetadata.get()`.

---

## 1. Manager App metadata, marks, and Glimpse route surface

`GET /api/app/metadata` (`transcription-pane/app_metadata.py` behind `server.py`) is the ONE
authoritative frontend metadata route (`schema_version: 1`, strong commit-pinned `ETag` with
`304 Not Modified`, fail-closed HTTP `500 metadata_unavailable` on any unreadable backing config,
and zero `/api/models`, `/api/marks/metadata`, or `/api/app/descriptors` twins). All 6 HTML
templates (`index.html`, `m.html`, `sessions.html`, `glimpse.html`, `tokens.html`, `m-programs.html`)
load `static/app-metadata.js` before consumer scripts. Error routes emit the uniform envelope
`{ok: false, error: {code, severity, message, details}}`.

```mermaid
flowchart LR
    subgraph PY_SHARED["Shared Python &amp; Engine Vocabularies (Single-Source, Fail-Closed)"]
        SC["scripts/session_card.py:L42<br/>DECIDER_KINDS (sole authority)"]
        HL["scripts/engine/meta/holds.py<br/>imports DECIDER_KINDS from session_card<br/>(duplicate literal deleted)"]
        OHS["scripts/oc_history_settings.py<br/>MARK_STORAGE aligned 1:1 with marks.KINDS"]
        REG["Single-Source Configs &amp; H19 Codecs<br/>models.json · allocator-providers.json (v2) · stamp_rows.json<br/>standing_roles.toml · workflowy_pointers.toml · native_surface.toml<br/>anchor_ids · memory.ids · manager_session_ids"]
        MKDB["scripts/engine/mark/store.py<br/>MarkStore.reader() (R8N6LO read-only Store.reader preserved)<br/>mark_marks · mark_notes · mark_views · mark_history"]
    end

    subgraph PANE_PY["Manager App Server (:9911 · transcription-pane/)"]
        META["app_metadata.py:build_metadata() -&gt; GET /api/app/metadata<br/>ONE endpoint (schema_version=1, commit-pinned ETag, 12 families)<br/>Fail-closed 500 · ZERO /api/models or /api/marks/metadata"]
        SRV["server.py:Handler<br/>GET /api/app/metadata · /api/marks/&lt;kind&gt; · /api/glimpse/*<br/>Uniform structured {ok:false, error:{code,severity,message,details}}"]
        MKS["marks.py:Registry &amp; KINDS (10 kinds) + Registry.descriptors()<br/>Descriptors only (behavior stays code; R8N6LO Store.reader() preserved)<br/>note_saves.NOTE_LIMIT=16000 sole authority (item_stars/session_notes alias)"]
        OCM["opencode_managers.py:OpenCodeManagers<br/>opencode-managers.sqlite3:operations + 4 indexed typed columns<br/>(manager_ordinal · manager_sub_ordinal · intent_kind · target_session_id)"]
        GLC["glimpse_client.py:GlimpseClient<br/>POST /api/glimpse/render (discriminated render_request)<br/>Typed view_resolution + notices[] · GET /api/glimpse/catalog"]
        SA["standing_agents.py:StandingAgents<br/>WORDS=('covering','in_wake','starting','overdue','stopped','unknown')"]
        VR["view_roots.py:ViewRoots<br/>Shared VIEW_SUMMARY_SKIP_HEADINGS (exact 10 live headings)"]
        TD["tool_diff.py:capabilities_descriptor()<br/>reads config/native_surface.toml · COORDS · SHELL_REASON"]
    end

    subgraph BROWSER["Browser Clients (16 Modules · Zero Hardcoded Regex/Enum Mirrors)"]
        BOOT["static/app-metadata.js (boot fetch once -&gt; opcAppMetadata)<br/>Loaded before consumer scripts in all 6 HTML templates"]
        MJS["static/marks.js<br/>Descriptors hydrated from opcAppMetadata.marks (SHAPES deleted)<br/>ALL 5 client code hooks kept as pure JS (view-saved, session-notes,<br/>item-favorites project/writeBody/normalize, model-choices, item-tags)"]
        BSJ["static/browser-storage.js<br/>server storage_families (hardcoded families deleted)<br/>wrapRecord/unwrapRecord v1 (transparent pre-cutover draft unwrap)"]
        JS1["tokens-core.js (family_display)<br/>running-gauges.js (30 role_colors from stamp_rows)<br/>standing-agents.js (standing_agents + in_wake)"]
        JS2["sessions.js (server row.wait incl. cc-/ses_/agy- · WAIT_RECOGNISERS/shortTitle deleted)<br/>conversation-row.js (semantic_kinds)<br/>conversation-presenter.js (typed task · taskLine deleted)"]
        JS3["note-editor.js (opcAppMetadata.note_parts kinds/sources/limit)<br/>seen-latest.js (noteSummary 6-line fold preview preserved)<br/>desk-history.js (identities.memory.patterns.DR)"]
        JS4["view-history.js (note_limit · identities · 10 skip_headings)<br/>glimpse.js (discriminated render_request)<br/>handle-links.js · item-stars.js · running-strip.js (identities)"]
    end

    SC --> HL
    MKDB --> MKS --> META
    REG & SA & VR & TD --> META --> SRV
    OCM & GLC & MKS --> SRV
    OHS -.->|"1:1 aligned storage keys"| MKS
    SRV -->|"GET /api/app/metadata (ETag/304)"| BOOT --> MJS & BSJ & JS1 & JS2 & JS3 & JS4
    SRV -.->|"GET/POST /api/marks/&lt;kind&gt;"| MJS
    SRV -.->|"POST /api/glimpse/render"| JS4
```

### 1.1 Marks layer read path (`[ap:R8N6LO]` preserved)
Every read-only Manager App mark check (`mark_document.open_marks(read_only=True)`, `MarksStore.reader()`, `StarsKind.read`, `PinsKind.read`, `ViewRootsKind.read`, `ItemStars._index(include_captured=False)`, all 7 mark adapters, and `server._require_mark_migration` rev short-circuits) uses strictly read-only `Store.reader()` with revision short-circuits so idle 10 s browser polls execute zero SQLite write transactions or `WAL_WRITE_LOCK` acquisitions.

---

## 2. Server-side Python authority inventory

| File | Symbol / constant | Authoritative post-cutover behavior |
|---|---|---|
| `transcription-pane/app_metadata.py` | `build_metadata()` | Assembles `schema_version: 1` payload across all **12** top-level families (`models`, `providers`, `family_display`, `marks`, `stamp_rows`, `identities`, `semantic_kinds`, `note_parts`, `view_summary`, `standing_agents`, `storage_families`, `tool_diff`) with commit-pinned `ETag`; fails closed (`500 metadata_unavailable`) on any corrupt/missing backing config. |
| `transcription-pane/server.py` | `Handler._app_metadata_route`, `_marks_route`, `_glimpse_route`, `_standing_agents_route`, `_backup_status_route`, `_program_cards_route`, `_opencode_route`, `_claude_launch_route`, `_read_aloud_route` | Serves `GET /api/app/metadata` (honoring `If-None-Match` → `304`, zero `/api/models` or `/api/marks/metadata` twins); validates discriminated `POST /api/glimpse/render` and typed `GET /api/glimpse/catalog`; emits uniform `{ok: false, error: {code, severity, message, details}}` error envelopes; preserves `[ap:R8N6LO]` read-only `_require_mark_migration` short-circuit. |
| `transcription-pane/marks.py` | `ENTITY`, `KINDS`, `Kind.descriptor()`, `Registry.descriptors()` | Exports declarative metadata only (`name`, `shape`, `prefixes`, `entity_kinds`, `what` preserving `'Recent roots change'`/`'Star'`, `ops`, `storage_key`, `cadence_ms`, `batch_limit`, `document_batch_limit`); server handlers stay pure Python code and preserve read-only `Store.reader()` polling. |
| `scripts/oc_history_settings.py` | `MARK_STORAGE` | Declarative legacy storage-key map aligned 1:1 with `marks.KINDS` storage keys (verified by unit/guard tests without importing `transcription-pane/` at module load; bare `python3 -I` & `claude_host.sh` safe). |
| `scripts/engine/meta/holds.py` | `DECIDER_KINDS` | Imports and re-exports `DECIDER_KINDS` directly from `scripts/session_card.py:L42` (duplicate literal deleted). |
| `transcription-pane/opencode_managers.py` | `OpenCodeManagers._db`, `_read`, `_write` | `opencode-managers.sqlite3:operations` carries indexed promoted columns `manager_ordinal`, `manager_sub_ordinal`, `intent_kind`, `target_session_id` (atomically backfilled via `H19` codecs inside `BEGIN IMMEDIATE` and populated on every `_write`). |
| `transcription-pane/glimpse_client.py` | `GlimpseClient`, `read_refresh_activity`, `_rpc`, `call` | Validates discriminated `render_request` (`node|subtree|dock|group|tags|symbols|estate|modal`) and returns typed `view_resolution` + `notices[]` while keeping direct broker `GET /_nexus/refresh-activity`. |
| `transcription-pane/tool_diff.py` | `capabilities_descriptor()`, `COORDS`, `SHELL_REASON`, `claude_diff`, `opencode_diff` | Projects diff capabilities from `config/native_surface.toml` into `app_metadata.tool_diff`. |
| `transcription-pane/standing_agents.py` | `WORDS`, `standing_roles`, `room_status`, `StandingAgents` | Reads held roles from `config/standing_roles.toml` and projects full 6-word `WORDS = ('covering', 'in_wake', 'starting', 'overdue', 'stopped', 'unknown')` into `app_metadata.standing_agents`. |
| `transcription-pane/view_roots.py` | `VIEW_SUMMARY_SKIP_HEADINGS`, `_description`, `ViewRoots` | Sole authority for the exact 10 live skip headings (`task`, `purpose`, `result`, `overview`, `description`, `contents`, `summary`, `context`, `background`, `introduction`), projected into `app_metadata.view_summary`. |
| `transcription-pane/note_saves.py` · `item_stars.py` · `session_notes.py` | `NOTE_LIMIT = 16000` | `note_saves.NOTE_LIMIT` is sole Python authority; `item_stars.NOTE_LIMIT` and `session_notes.NOTE_LIMIT` alias it directly, and `app_metadata.note_parts.note_limit` projects it to the browser. |

---

## 3. Browser JS consumer inventory (`transcription-pane/static/`)

| JS Module | Authoritative post-cutover behavior |
|---|---|
| `static/app-metadata.js` | Loads `GET /api/app/metadata` once per page boot (included before consumers in all 6 HTML templates), exposing `opcAppMetadata.ready()` / `opcAppMetadata.get()` and honoring synchronous Node/jsdom injection. |
| `static/marks.js` | Hydrates all 10 kind descriptors, `cadence_ms`, `batch_limit`, and `document_batch_limit` strictly from `opcAppMetadata.marks` (`SHAPES` declarative literals deleted); retains all **5** client-side code hooks (`project()` on `view-saved`, `session-notes`, `model-choices`, `item-tags`, plus `project()`/`writeBody()`/`normalize()` on `item-favorites`) as pure JS code. |
| `static/browser-storage.js` | Classifies `localStorage` keys from `opcAppMetadata.get().storage_families` (hardcoded `families` deleted); exports `wrapRecord`/`unwrapRecord` v1 envelope helpers (transparently reading pre-cutover unsent drafts without data loss). |
| `static/tokens-core.js` | Reads subscription labels from `opcAppMetadata.get().family_display` (`FAMILY_NAMES` deleted). |
| `static/running-gauges.js` | Reads all 30 seat-role colors from `opcAppMetadata.get().stamp_rows.role_colors` with deterministic hash fallback (`ROLE_COLORS` deleted); preserves server `g.standing` lane matching. |
| `static/standing-agents.js` | Renders standing agents and status words (including `in_wake`) from `opcAppMetadata.get().standing_agents` (`AGENTS`/`WORDS` deleted). |
| `static/sessions.js` | Renders server-projected `row.wait` (covering `cc-`, `ses_`, AND `agy-`), `row.wake`, `row.display.shortTitle`, and `opcAppMetadata.get().identities.anchor` (`WAIT_RECOGNISERS` and `shortTitle` regex/glyph sniffers deleted). |
| `static/conversation-row.js` | Reads `opcAppMetadata.get().semantic_kinds` (`SEMANTIC_KINDS` deleted). |
| `static/conversation-presenter.js` | Renders server-typed `task` objects (`taskLine` `key: value` prose scraper deleted). |
| `static/seen-latest.js` | Reads `opcAppMetadata.get().semantic_kinds`; preserves `noteSummary` Markdown horizontal-rule 6-line fold preview (`L1163–1180`) intact. |
| `static/note-editor.js` | Reads `opcAppMetadata.get().note_parts` (`kinds`, `sources`, `labels`, `note_limit`) and server-typed `note_parts` envelopes (hardcoded `NOTE_PART_KINDS`/`NOTE_PART_SOURCES`/`---`/header authorship parsing deleted). |
| `static/desk-history.js` | Validates Desk IDs with compiled `opcAppMetadata.get().identities.memory.patterns.DR` (`/^DR-\d{8}-\d+$/` deleted). |
| `static/view-history.js` | Reads `note_parts.note_limit`, `identities`, and exact 10 `view_summary.skip_headings` from `opcAppMetadata` (`NOTE_MAX = 16000` and inline skip regex deleted); keeps browser-local `view_trail` v1 records off the server. |
| `static/glimpse.js` | Sends discriminated `render_request` payloads to `POST /api/glimpse/render` and renders typed `view_resolution` + `notices[]` (ad-hoc parcel/estate string sniffing deleted). |
| `static/handle-links.js` · `static/item-stars.js` · `static/running-strip.js` | Match `[ap:...]`, `DR-...`, UUIDs, and `Manager-Session-NNN` strictly via `opcAppMetadata.get().identities` (inline regexes deleted). |

---

## 4. Retired drift seams and preserved deliberate policies

### Retired drift seams (enforced by `scripts/test_t3_guards.py` `N1–N5`)
1. **Scattered metadata & duplicate JS mirrors:** Retired onto ONE `GET /api/app/metadata` surface (12 families) and `static/app-metadata.js`.
2. **Intertwined `marks.js` descriptors:** Static metadata moved to `marks.Registry.descriptors()`; only pure JS client hooks stay in `marks.js`.
3. **Opaque JSON/prose wire & storage seams:** `opencode-managers.sqlite3:operations` promoted to indexed typed columns; `/api/glimpse/render` discriminated; `sessions.js` `WAIT_RECOGNISERS`/`shortTitle` (including missing `agy-`) and `conversation-presenter.js` `taskLine` deleted.
4. **Duplicate Python constants:** `holds.py:DECIDER_KINDS`, duplicate `NOTE_LIMIT = 16000` literals, and duplicated skip-heading regexes deleted.

### Preserved deliberate policies
1. **Read-only mark & follower polling (`[ap:R8N6LO]`):** All read-only mark routes use `Store.reader()` with revision short-circuits, keeping idle engine FD and write-lock counts at zero.
2. **Client-side optimistic projections stay code:** `marks.js` executes pure JS projection functions (`view-saved`, `session-notes`, `item-favorites`, `model-choices`, `item-tags`) locally — never serialized code over HTTP.
3. **Browser-local View trails stay off the server:** `view-history.js` stores `view_trail` v1 exclusively in `localStorage` and never uploads inner navigation trails to `mark_views`.
4. **Loopback/Serve origin guard & no credential leakage:** `server.py:_claude_origin` and `GlimpseClient.safe_error` enforce origin boundaries and keep bearer/API tokens strictly server-side.
