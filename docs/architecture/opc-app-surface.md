# Manager App Metadata Surface, Marks Registry, Browser Storage & JS Mirrors (Current State)

**Beacon tag:** `opc-app-surface`.
Related tags: `opc-pane`, `opc-marks`, `opc-programs`, `opc-view`, `opc-rounds`, `opc-conversation`,
`opc-program-core`, `opc-agents-prompts`.
Neighbouring diagrams keep their own depth: [Programs pane](opc-programs.md), [View page](opc-view.md),
[Manager launch](opc-manager.md), [durable rows](opc-rows.md), [data map](opc-data-map.md), and
[stores](opc-stores.md).

**Drawn from:** committed `origin/main` at `c7d57c6eb9ba0a3c35333d1cff6c30c40ff127e8` (tree
`3cf368bad4eb606e8cf34e2819c6b9bd455775e7`, strictly advancing `@a271f5ce` by `[ap:R8N6LO]`'s
Manager App read-only marks/follower fix). This page describes what the codebase actually does
today — scattered settings/defaults routes with no `/api/app/metadata` endpoint, duplicated
Python/JS mark and entity vocabularies, `holds.py:DECIDER_KINDS` duplicating `session_card`,
JSON-blob-only `opencode-managers.sqlite3:operations`, untyped `/api/glimpse/*` parcel/estate
envelopes, and hardcoded regex/enum mirrors across 15+ browser JS modules. It draws no unbuilt
future architecture.

---

## 1. Current Manager App metadata, marks, and Glimpse route surface

Today there is **no** `GET /api/app/metadata` endpoint in `transcription-pane/server.py`. Each
page bootstraps from static HTML `<script>` loads (6 templates: `index.html`, `m.html`,
`sessions.html`, `glimpse.html`, `tokens.html`, `m-programs.html`), reads separate per-concern
routes where server data exists, and otherwise hardcodes display tables, regexes, key prefixes,
and enum lists directly in browser JS. Error envelopes vary across routes
(`{schemaVersion, status, error}` vs `{schemaVersion, ok: false, error}`).

```mermaid
flowchart LR
    subgraph PY_SHARED["Shared Python & Engine Vocabularies"]
        SC["scripts/session_card.py:L42<br/>DECIDER_KINDS (authoritative)"]
        HL["scripts/engine/meta/holds.py:L28<br/>DECIDER_KINDS (duplicate literal)"]
        OHS["scripts/oc_history_settings.py:L54-70<br/>MARK_FILES (13) · FOLDER_MARKS (2)"]
        SRT["config/standing_roles.toml<br/>inbox · allocator · primary · watch"]
        MKDB["scripts/engine/mark/store.py<br/>MarkStore.reader() (read-only Store.reader)<br/>mark_marks · mark_notes · mark_views · mark_history"]
    end

    subgraph PANE_PY["Manager App Server (:9911 · transcription-pane/)"]
        SRV["server.py:Handler<br/>NO /api/app/metadata route<br/>/api/marks/&lt;kind&gt; · /api/glimpse/* · /api/standing-agents<br/>/api/claude/launch-defaults · /api/opencode/launch-defaults<br/>/api/read-aloud/settings · /api/tokens · /api/backup/status"]
        MKS["marks.py:Registry &amp; KINDS (10 kinds)<br/>ENTITY (6 patterns) · NO descriptors() method<br/>Read-only Store.reader() rev short-circuits"]
        OCM["opencode_managers.py:OpenCodeManagers<br/>opencode-managers.sqlite3<br/>operations(id TEXT PK, value TEXT JSON blob)<br/>clock(id, stamp, counter)"]
        GLC["glimpse_client.py:GlimpseClient<br/>POST /api/glimpse/render {kind: parcel|estate, value, options}<br/>GET /api/glimpse/catalog · POST /docks|/ancestors|/writer<br/>GET /refresh-activity (direct broker read)"]
        SA["standing_agents.py:StandingAgents<br/>WORDS=('covering','starting','overdue','stopped','unknown')<br/>(no 'in_wake')"]
        VR["view_roots.py:ViewRoots<br/>L58 10-heading skip regex (duplicated in view-history.js)"]
        TD["tool_diff.py:claude_diff · opencode_diff<br/>COORDS · SHELL_REASON (no capabilities_descriptor)"]
    end

    subgraph BROWSER["Browser JS (15+ Modules · Hardcoded Regex/Enum Mirrors)"]
        MJS["static/marks.js<br/>SHAPES (10 kinds; 5 code hooks)<br/>CADENCE_MS=10000 · BATCH=2000 · DOCUMENT_BATCH=100"]
        BSJ["static/browser-storage.js<br/>families (14 key-prefix matchers)<br/>measure() · write() (no typed wrapper helper)"]
        JS1["tokens-core.js (FAMILY_NAMES)<br/>running-gauges.js (30 ROLE_COLORS)<br/>standing-agents.js (AGENTS[2], WORDS[4])"]
        JS2["sessions.js (WAIT_RECOGNISERS, shortTitle)<br/>conversation-row.js (SEMANTIC_KINDS)<br/>conversation-presenter.js (taskLine scraper)"]
        JS3["note-editor.js (NOTE_PART_KINDS, ---, header)<br/>seen-latest.js (noteSummary BREAK)<br/>desk-history.js (DR- regex)"]
        JS4["view-history.js (AP/HEX, L135 skip regex, view_trail v1)<br/>glimpse.js (PARCEL_FORMS, ARCHIVES_LINE)<br/>handle-links.js · item-stars.js · running-strip.js"]
    end

    MKDB --> MKS --> SRV
    SRT --> SA --> SRV
    OCM & GLC & VR & TD --> SRV
    SRV -.->|"GET/POST /api/marks/&lt;kind&gt;"| MJS
    SRV -.->|"POST /api/glimpse/*"| JS4
    SRV -.->|"GET /api/standing-agents"| JS1
    OHS -.->|"legacy Library paths"| MKS
```

### 1.1 Marks layer read path post-`[ap:R8N6LO]` (`@c7d57c6eb`)
Since `c7d57c6eb`, every read-only Manager App mark check (`mark_document.open_marks(read_only=True)`, `MarksStore.reader()`, `StarsKind.read`, `PinsKind.read`, `ViewRootsKind.read`, `ItemStars._index` with `include_captured=False`, and `server._require_mark_migration`) uses read-only `Store.reader()` with revision short-circuits so idle 10 s browser polls execute zero SQLite write transactions or `WAL_WRITE_LOCK` acquisitions.

---

## 2. Server-side Python inventory (`@c7d57c6eb`)

| File | Symbol / constant (line) | Current `@c7d57c6eb` behavior / duplication |
|---|---|---|
| `transcription-pane/server.py` | `Handler._marks_route` (`L4568`), `_glimpse_route` (`L6322`), `_standing_agents_route` (`L4771`), `_backup_status_route` (`L4867`), `_program_cards_route` (`L5345`), `_opencode_route` (`L5625`), `_claude_launch_route` (`L4154`), `_read_aloud_route` (`L6199`) | No `/api/app/metadata` route. `/api/glimpse/render` takes `{kind: 'parcel'\|'estate', value, options}` and returns `{schemaVersion: 1, markdown, bytes, renderedAt, request, rows?, render_spec?, notices?, archivesLeftOut?}` (no `view_resolution`). Error shapes vary (`{schemaVersion, status, error}` vs `{schemaVersion, ok: false, error}`). |
| `transcription-pane/marks.py` | `ENTITY` (`L47–54`), `KINDS` (`L979–980`), `Registry` (`L989–1004`), 10 `*Kind` classes (`L88–976`) | Declares 6 entity regexes (`program`, `session`, `item`, `view`, `model`, `tag`) and 10 kinds (`round-reads`, `view-saved`, `model-choices`, `item-tags`, `stars`, `showcase`, `bookmarks`, `session-notes`, `view-roots`, `item-favorites`). No `Kind.descriptor()` or `Registry.descriptors()` method; cadence/batch constants live only in JS. |
| `scripts/oc_history_settings.py` | `MARK_FILES` (`L54–68`), `FOLDER_MARKS` (`L70`) | Hardcodes 13 legacy Library mark filenames/folders (`stars`, `showcase`, `bookmarks`, `session_notes`, `names`, `first_messages`, `view_roots`, `cards`, `seals`, `round_reads`, `view_saved`, `model_choices`, `item_tags`) plus `item_favorites_dir` property (`L108`), independent of `marks.KINDS`. |
| `scripts/engine/meta/holds.py` | `DECIDER_KINDS` (`L28`) | Exact duplicate tuple `("collector", "keeper", "watch_seat", "manager", "dan", "history", "session", "unknown")` copied from `scripts/session_card.py:L42`. |
| `transcription-pane/opencode_managers.py` | `OpenCodeManagers._db` (`L105–112`), `_read` (`L115`), `_write` (`L120`) | `opencode-managers.sqlite3` has only `operations(id TEXT PRIMARY KEY, value TEXT NOT NULL)` and `clock(id INTEGER PRIMARY KEY, stamp INTEGER, counter INTEGER)`. No promoted `manager_ordinal`, `manager_sub_ordinal`, `intent_kind`, or `target_session_id` columns or indexes; metadata lives inside the `value` JSON string. |
| `transcription-pane/glimpse_client.py` | `GlimpseClient` (`L201`), `read_refresh_activity` (`L226`), `_rpc` (`L298`), `call` (`L403`) | Request-local stdlib MCP HTTP client + direct broker `GET /_nexus/refresh-activity`; forwards daemon replies without a discriminated `render_request` or `view_resolution` contract. |
| `transcription-pane/tool_diff.py` | `SHELL_REASON` (`L9`), `HEADER` (`L10`), `COORDS` (`L11`), `claude_diff` (`L85`), `opencode_diff` (`L167`) | Hardcodes diff coords and shell fallback string; no `capabilities_descriptor()` reading `config/native_surface.toml`. |
| `transcription-pane/standing_agents.py` | `WORDS` (`L32`), `standing_roles` (`L36`), `room_status` (`L57`), `StandingAgents` (`L148`) | Reads held roles dynamically from `config/standing_roles.toml` via `usage_db_sources.standing_roles`, but `WORDS` omits `in_wake` (only `covering`, `starting`, `overdue`, `stopped`, `unknown`). |
| `transcription-pane/view_roots.py` | `_description` (`L45–61`), `ViewRoots` (`L127`) | Duplicates the 10-heading skip regex (`Task\|Purpose\|Result\|Overview\|Description\|Contents\|Summary\|Context\|Background\|Introduction`) at `L58`, mirrored verbatim in `static/view-history.js:L135`. |
| `transcription-pane/note_saves.py` · `item_stars.py` · `session_notes.py` | `NOTE_LIMIT = 16000` (`note_saves.py:L16`, `item_stars.py:L22`, `session_notes.py:L15`) | 16,000-char limit duplicated across 3 Python modules and `static/view-history.js:L24` (`NOTE_MAX`). |

---

## 3. Browser JS regex & enum mirror inventory (`transcription-pane/static/`, `@c7d57c6eb`)

| JS Module | Hardcoded constants / regexes (lines) | Live notes & drift |
|---|---|---|
| `static/marks.js` | `CADENCE_MS = 10000`, `BATCH = 2000`, `DOCUMENT_BATCH = 100` (`L15`); `SHAPES` (`L18–90`) | Mixes declarative metadata (`shape`, `prefix`, `what`: note `view-roots` = `'Recent roots change'`, `item-favorites` = `'Star'`) with client-side **code hooks on 5 kinds**: `project()` on `view-saved` (`L20`), `session-notes` (`L32`), `item-favorites` (`L41`), `model-choices` (`L68`), `item-tags` (`L80`), plus `writeBody()` (`L58`) and `normalize()` (`L61`) on `item-favorites`. |
| `static/browser-storage.js` | `families` (`L5–20`, 14 prefix/exact predicates); `measure` (`L28`), `write` (`L58`) | Classifies `localStorage` keys via inline closures; no shared `wrapRecord`/`unwrapRecord` v1 envelope helper (only `view-history.js` wraps `view_trail` v1 locally). |
| `static/tokens-core.js` | `FAMILY_NAMES` (`L31–32`, 11 entries), `familyName` (`L33`) | Hardcodes subscription display labels (`claude`, `chatgpt`, `grok`, `kimi`, `glm`, `go`, `openrouter`, `ollama`, `cmdcode`, `opendesign`, `other`) instead of reading `allocator-providers.json`. |
| `static/running-gauges.js` | `ROLE_COLORS` (`L34–39`, **30 entries**), `SPARE` (`L40`), `roleColor` (`L42`), `matchEntry` (`L78`) | Hardcodes 30 seat-role colors in display-label order; standing-lane matching already reads server `g.standing` (no title regex). |
| `static/standing-agents.js` | `AGENTS` (`L12–17`, 2 entries: `allocator`, `inbox`), `WORDS` (`L18`: 4 words) | Hardcodes the 2 standing agents' icons, Docks (`[ap:5HJ140]`, `5d596123`), and descriptions; `WORDS` omits `in_wake` and ignores any additional role in `config/standing_roles.toml`. |
| `static/sessions.js` | `HISTORY_KEY` (`L27`), `shortTitle` (`L638–643`), `WAIT_RECOGNISERS` (`L890–893`), `[ap:...]` regexes (`L3017`, `L3024`) | `shortTitle` strips `[ap:...]`, `Manager-Session-\d{1,6}(?:-[A-Za-z])?`, and `🚜 forklift`/`quick fork worker`/`🍴 Conductor fork` prefixes; `WAIT_RECOGNISERS` matches `oc_seat` wait for `cc-` and `ses_` only (**omits `agy-`**) and `oc_map_refresh.sh`. |
| `static/conversation-row.js` | `SEMANTIC_KINDS` (`L4`, 9 kinds), `legacySemanticKind` (`L7–19`), `projectEvent` (`L56`) | Mirrors `conversation_rows.semantic_kind` inline for pre-U12/lean/History rows. |
| `static/conversation-presenter.js` | `RAIL_SLOTS` (`L6`), `CALL_STATUS` (`L11`), `taskLine` (`L104–107`) | Scrapes `description:`, `summary:`, `task_id:`, `status:` lines out of `event.text` prose for task rows (`L104–107`). |
| `static/seen-latest.js` | `RULE` (`L1100`), `BREAK` / `UNDERLINE` / `FENCE` / `BLOCK_START` (`L1163–1164`), `noteSummary` (`L1165–1180`) | Splits on Markdown horizontal rules (`---`/`***`/`___`) solely to extract a 6-line fold preview before the first section break (does not parse `note_parts` authorship). |
| `static/note-editor.js` | `NOTE_PART_KINDS` (`L353`: `['dan', 'summary', 'overview']`), `NOTE_PART_SOURCES` (`L353`), `NOTE_PARTS_SEPARATOR` (`L372`: `/^\s*---\s*$/`), `NOTE_PARTS_HEADER` (`L372`), `strictParts` (`L390–431`) | Actual browser owner of `note_parts` kinds/sources and `---`/HTML-comment checksum envelope splitting alongside `note_writer.py`. |
| `static/desk-history.js` | `LEVELS` (`L26`), `normalizeId` (`L60`: `/^DR-\d{8}-\d+$/`) | Inline `DR-YYYYMMDD-N+` regex (already unbounded `\d+`, not bound to `memory.ids`). |
| `static/view-history.js` | `NOTE_MAX = 16000` (`L24`), `AP` & `HEX` (`L25`), 10-heading skip regex (`L135`), `view_trail` wrapper (`L289`, `L329`, `L358`) | Duplicates `view_roots.py:L58` skip-heading regex (`Task\|Purpose\|Result\|Overview\|Description\|Contents\|Summary\|Context\|Background\|Introduction`) and AP/UUID handle regexes; already writes typed `schema_version: 1, record_kind: 'view_trail'` records to `localStorage`. |
| `static/glimpse.js` | `ARCHIVES_LINE` (`L212`), `PARCEL_FORMS` / `BLOB_KEYS` / `PARCEL_SETTINGS` / `SPEC_KINDS` / `PARCEL_HANDLE` (`L1307–1309`), `render` (`L285`) | Posts untyped `{kind: 'parcel'\|'estate', value, options}` to `/api/glimpse/render` and inspects parcel/estate shapes client-side (`estateParcels`). |
| `static/handle-links.js` | `SOURCE` (`L27`), `findHandles` (`L38`) | Inline global regex matching `[ap:...]`, `DR-\d{8}-\d+`, full/8-hex UUIDs, and bare 6-char uppercase base36 AP cores. |
| `static/item-stars.js` | `managerIndex` (`L531–532`: `/^(?:Manager-Session-)?(\d+(?:-[a-z]+)?)$/i`) | Inline `Manager-Session-NNN` regex for item origin badges and sorting. |
| `static/running-strip.js` | `KIND` / `PLURAL` (`L28–29`), `PERCENT` (`L38`), `[ap:...]` regex (`L485`: `/^\[ap:([A-Z0-9]{6})\]$/`) | Inline 6-char AP core extraction and kind labels. |

---

## 4. Current drift seams and preserved deliberate policies

### Structural drift seams in `@c7d57c6eb`
1. **No single metadata projection:** Adding a mark kind, standing role, subscription family, seat-role color, or ID grammar requires coordinated hand-edits across Python and multiple browser JS modules (e.g., `standing-agents.js` still hardcodes 2 agents and 4 status words; `tokens-core.js` duplicates provider names; `view_roots.py:L58` and `view-history.js:L135` duplicate the skip-heading regex).
2. **Code and declarative metadata intertwined in `marks.js`:** `SHAPES` mixes static prefixes/labels with 5 kinds' client-side projection/serialization hooks (`project`, `writeBody`, `normalize`).
3. **Opaque JSON/prose wire & storage seams:** `opencode-managers.sqlite3:operations` stores only `(id, value)` JSON blobs; `/api/glimpse/render` uses untyped `parcel|estate` + `value` polymorphism; `sessions.js:WAIT_RECOGNISERS` misses `agy-`; `conversation-presenter.js` scrapes `key: value` task prose.
4. **Duplicate Python constants:** `holds.py:L28` duplicates `session_card.py:L42` `DECIDER_KINDS`; `NOTE_LIMIT = 16000` is defined in 4 places.

### Deliberate policies enforced today
1. **Read-only mark & follower polling (`[ap:R8N6LO]`):** All read-only mark routes use `Store.reader()` with revision short-circuits, keeping idle engine FD and write-lock counts at zero.
2. **Client-side optimistic projections stay code:** `marks.js` executes pure JS projection functions (`view-saved`, `session-notes`, `item-favorites`, `model-choices`, `item-tags`) locally — never serialized code over HTTP.
3. **Browser-local View trails stay off the server:** `view-history.js` stores `view_trail` v1 exclusively in `localStorage` and never uploads inner navigation trails to `mark_views`.
4. **Loopback/Serve origin guard & no credential leakage:** `server.py:_claude_origin` and `GlimpseClient.safe_error` enforce origin boundaries and keep bearer/API tokens strictly server-side.
