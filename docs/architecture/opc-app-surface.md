# Manager App metadata surface, marks registry, browser storage & JS mirrors

**Beacon tag:** `opc-app-surface`.
Related tags: `opc-pane`, `opc-marks`, `opc-programs`, `opc-view`, `opc-rounds`, `opc-conversation`,
`opc-program-core`, `opc-agents-prompts`, `opc-manager`, `opc-v2-reader`.
Neighbouring diagrams keep their own depth: [Programs server & Hub](opc-programs.md), [Manager App v2](opc-v2.md),
[View page](opc-view.md), [Manager launch & presses](opc-manager.md), [host store](opc-host-store.md),
[data map](opc-data-map.md), and [stores](opc-stores.md).

**Scope (current state at commit `28dab6a91`):**
1. Manager App frontend metadata contract (`GET /api/app/metadata`, 12 descriptor families, commit-pinned `ETag`), declarative `marks.Registry.descriptors()`, promoted typed columns on `opencode-managers.sqlite3:operations`, discriminated `/api/glimpse/*` envelopes, and the actual surviving browser consumers after Stage B deletions.
2. Honest inventory of unconsumed metadata families, browser `localStorage`/`sessionStorage` journal keys, and current classification mismatches between `app_metadata._STORAGE_FAMILIES`, `drafts.js:journalHeld`, and the live writers.

---

## 1. Manager App metadata, marks, Glimpse, and browser storage surface

`GET /api/app/metadata` (`transcription-pane/app_metadata.py` behind `server.py`) is the ONE frontend metadata route (`schema_version: 1`, strong commit-pinned `ETag` with `304 Not Modified`, fail-closed HTTP `503 models_catalog_unavailable` / `500 metadata_unavailable`, and zero `/api/models`, `/api/marks/metadata`, or `/api/app/descriptors` twins). The **5** live HTML templates (`index.html`, `m.html`, `sessions.html`, `glimpse.html`, `tokens.html`; `m-programs.html` was deleted in Stage B, and `manager-v2/static/index.html` loads none) place downstream consumer scripts inside an inert `<template data-opc-defer>` and load `static/app-metadata.js`, which performs the single fetch and then clones the deferred scripts sequentially (`app-metadata.js:11-25`).

```mermaid
flowchart LR
    subgraph PY_SHARED["Shared Python &amp; Engine Vocabularies (Single-Source, Fail-Closed)"]
        SC["scripts/session_card.py:L42<br/>DECIDER_KINDS (sole authority)"]
        HL["scripts/engine/meta/holds.py<br/>imports DECIDER_KINDS from session_card"]
        OHS["scripts/oc_history_settings.py<br/>MARK_STORAGE aligned 1:1 with marks.KINDS"]
        REG["Single-Source Configs &amp; H19 Codecs<br/>models.json · allocator-providers.json (v2) · stamp_rows.json<br/>standing_roles.toml · workflowy_pointers.toml · native_surface.toml<br/>anchor_ids · memory.ids · manager_session_ids"]
        MKDB["scripts/engine/mark/store.py<br/>MarkStore.reader() (read-only Store.reader preserved)<br/>mark_marks · mark_notes · mark_views · mark_history"]
    end

    subgraph PANE_PY["Manager App Server (:9911 · transcription-pane/)"]
        META["app_metadata.py:build_metadata() -> GET /api/app/metadata<br/>12 families (schema_version=1, commit-pinned ETag)<br/>UNCONSUMED in static JS: stamp_rows.role_colors &amp; tool_diff"]
        SRV["server.py:Handler<br/>_app_metadata_route · _marks_route · _glimpse_route · _standing_agents_route<br/>_require_mark_migration(:284-287): Hub readiness gate (marks_migrated; no rev check)"]
        MKS["marks.py:Registry &amp; KINDS (10 kinds) + Registry.descriptors()<br/>note_saves.NOTE_LIMIT=16000 sole authority"]
        OCM["opencode_managers.py:OpenCodeManagers<br/>opencode-managers.sqlite3:operations (0600, FULL)<br/>+ 4 indexed typed cols (manager_ordinal, manager_sub_ordinal, intent_kind, target_session_id)"]
        GLC["glimpse_client.py:GlimpseClient<br/>POST /api/glimpse/render (discriminated render_request) + typed view_resolution<br/>GET /api/glimpse/catalog · direct broker /_nexus/refresh-activity"]
        SA["standing_agents.py:StandingAgents (Hub RAM health_snapshot + inbox-log child)<br/>WORDS=('covering','in_wake','starting','overdue','stopped','unknown')"]
        VR["view_roots.py:ViewRoots (Hub RAM projection · 10 VIEW_SUMMARY_SKIP_HEADINGS)"]
        TD["tool_diff.py:capabilities_descriptor() (native_surface.toml; tests only)"]
        CRDR["claude_reader.py: project_short_title(:167) &amp; project_command_waits(:223)<br/>(V1 sessions.js consumer gone; feeds ClaudeFacade/exact-row/V2 projections)"]
    end

    subgraph BROWSER["Live Browser Consumers (5 HTML Templates · 12 opcAppMetadata JS Readers)"]
        BOOT["static/app-metadata.js<br/>1 boot GET /api/app/metadata -> clones &lt;template data-opc-defer&gt; in order"]
        MJS["static/marks.js (hydrated from opcAppMetadata.marks; 5 pure-JS client hooks)<br/>Not loaded in sessions.html or m.html (Stage B moved those to v2-marks-client.js)"]
        BSJ["static/browser-storage.js<br/>Classifies localStorage via storage_families (MISMATCHES below!)<br/>wrapRecord/unwrapRecord v1"]
        JS1["tokens-core.js (family_display) · boom.js (stamp_rows.roles)<br/>standing-agents.js (standing_agents + in_wake)"]
        JS2["seen-latest.js (sole semantic_kinds reader; noteSummary at L1175)<br/>note-editor.js (note_parts) · desk-history.js (identities.memory.patterns.DR)"]
        JS3["view-history.js (note_limit, identities, 10 skip_headings; local view_trail)<br/>glimpse.js (discriminated render_request) · handle-links.js · item-stars.js"]
        DEL["Stage B DELETED (0 files on disk):<br/>m-programs.html · running-gauges.js · conversation-row.js<br/>conversation-presenter.js · running-strip.js<br/>(sessions.js now V2 direct-mount shell with ZERO opcAppMetadata refs)"]
    end

    SC --> HL
    MKDB --> MKS --> META
    REG & SA & VR & TD --> META --> SRV
    OCM & GLC & MKS --> SRV
    OHS -.->|"1:1 aligned storage keys"| MKS
    SRV -->|"GET /api/app/metadata (ETag/304)"| BOOT --> MJS & BSJ & JS1 & JS2 & JS3
    SRV -.->|"GET/POST /api/marks/‹kind›"| MJS
    SRV -.->|"POST /api/glimpse/render"| JS3
```

---

## 2. Server-side Python authority inventory (`28dab6a91`)

| File | Symbol / constant | Current behavior at `28dab6a91` |
|---|---|---|
| `transcription-pane/app_metadata.py` | `build_metadata()`, `_STORAGE_FAMILIES` (`:79-96`) | Assembles `schema_version: 1` across 12 families (`models`, `providers`, `family_display`, `marks`, `stamp_rows`, `identities`, `semantic_kinds`, `note_parts`, `view_summary`, `standing_agents`, `storage_families`, `tool_diff`) with commit-pinned `ETag`; fails closed (`503 models_catalog_unavailable` or `500 metadata_unavailable`). |
| `transcription-pane/server.py` | `_app_metadata_route`, `_marks_route`, `_glimpse_route`, `_standing_agents_route`, `_require_mark_migration` (`:284-287`) | Serves `GET /api/app/metadata` (`If-None-Match` → `304`), discriminated `POST /api/glimpse/render`, and `/api/marks/<kind>`. `_require_mark_migration` checks `get_hub().require_ready().marks_migrated` (Hub RAM gate; no rev short-circuit or direct `Store.reader()`). |
| `transcription-pane/marks.py` | `ENTITY`, `KINDS` (10 kinds), `Registry.descriptors()` | Declarative descriptors only; server handlers stay Python and preserve read-only `Store.reader()` / Hub RAM reads. |
| `scripts/oc_history_settings.py` | `MARK_STORAGE` | Declarative legacy storage-key map aligned 1:1 with `marks.KINDS` without importing `transcription-pane/`. |
| `scripts/engine/meta/holds.py` | `DECIDER_KINDS` | Imports and re-exports `DECIDER_KINDS` from `scripts/session_card.py:L42`. |
| `transcription-pane/opencode_managers.py` | `OpenCodeManagers` | Owns `opencode-managers.sqlite3:operations` (`0600`, `synchronous=FULL`) with 4 indexed promoted columns (`manager_ordinal`, `manager_sub_ordinal`, `intent_kind`, `target_session_id`) for OpenCode Manager send/control/launch intents (see [opc-manager.md](opc-manager.md)). |
| `transcription-pane/glimpse_client.py` | `GlimpseClient`, `validate_render_request`, `normalize_view_resolution` | Validates discriminated `render_request` and returns typed `view_resolution` + `notices[]`; reads broker `GET /_nexus/refresh-activity` directly. |
| `transcription-pane/standing_agents.py` | `WORDS`, `room_status`, `StandingAgents` | Reads held roles (`config/standing_roles.toml`) from `AppRoomHub.health_snapshot` in RAM (15 s reuse) + spawns `oc.sh inbox_agent log --json` (60 s cap, 10 s reuse). |
| `transcription-pane/view_roots.py` | `VIEW_SUMMARY_SKIP_HEADINGS`, `ViewRoots` | Sole authority for the 10 skip headings; reads from `AppRoomHub` RAM projection; mutations run in one mark transaction and wake the Hub. |
| `transcription-pane/tool_diff.py` | `capabilities_descriptor()` | Projects `config/native_surface.toml` into `app_metadata.tool_diff`; currently read only by tests (zero browser JS consumers). |
| `transcription-pane/claude_reader.py` | `project_short_title` (`:167`), `project_command_waits` (`:223`) | Server-side short-title and shell-wait projections; V1 `sessions.js` row consumer is gone, remaining callers are `ClaudeFacade`/exact-row/V2 projections. |

---

## 3. Surviving browser JS consumers, unconsumed families, and storage mismatches

- **12 surviving `opcAppMetadata` JS consumers (`transcription-pane/static/`):** `app-metadata.js`, `boom.js` (`stamp_rows.roles`), `browser-storage.js` (`storage_families`), `desk-history.js` (`identities.memory.patterns.DR`), `handle-links.js` (`identities`), `item-stars.js` (`identities`), `marks.js` (`marks` descriptors + 5 pure-JS client hooks), `note-editor.js` (`note_parts`), `seen-latest.js` (`semantic_kinds`; `noteSummary` at `:1175`), `standing-agents.js` (`standing_agents` + `in_wake`), `tokens-core.js` (`family_display`), `view-history.js` (`note_parts.note_limit`, `identities`, `view_summary.skip_headings`; local `view_trail` never uploaded).
- **Stage B deletions & non-consumers:** `m-programs.html`, `running-gauges.js`, `conversation-row.js`, `conversation-presenter.js`, and `running-strip.js` are deleted (the phone's running strip is now `tool-reading.js`, `m.js:27`). `sessions.js` (1,467 lines) is now the desktop V2 direct-mount shell with **zero** `opcAppMetadata` references. Two metadata families have **zero** browser consumers at `28dab6a91`: `stamp_rows.role_colors` (30 colours; `running-gauges.js` deleted) and `tool_diff` (only tests read it).
- **Browser-storage classification mismatches (`app_metadata.py:79-96` vs live writers; full journal table in [opc-manager.md](opc-manager.md)):**
  1. `pane_claude_launch_v1` (`app.js:43, 2371-2396`) is a live localStorage launch/first-message journal **missing** from `_STORAGE_FAMILIES` → misclassified as `settings_and_other`.
  2. The phone's live OpenCode intent journal prefix is `pane_m_v1:composer-operations:opencode:` (`m.js:26, 1945`), whereas `_STORAGE_FAMILIES` (`app_metadata.py:84-85`) declares `pane_m_v1:manager:opencode:` → misclassified as `settings_and_other`, AND `drafts.js:289` (`journalHeld`) matches `pane_(m_v1:manager|manager_v1):opencode:` so it sees desktop OpenCode journals (`pane_manager_v1:opencode:`) but **misses** phone OpenCode journals.
  3. Declared `phone_send_journals` prefix `pane_m_v1:send:` (`app_metadata.py:80`) has **zero writers** anywhere in `static/` (matched only by `drafts.js:289`); phone `/m` has no Claude Send journal at all.
  4. `account-switch.js` (`pane_claude_account_switch_v1`) and `claude-renewal.js` (`pane_claude_login_alerts_v1`, `pane_claude_annual_alerts_v1`) live in `sessionStorage`, not `localStorage`.
