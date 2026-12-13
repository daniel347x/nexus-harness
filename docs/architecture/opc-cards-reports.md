# Program Cards, Owed Items, HTML Reports & Bookkeeping Rows

**Beacon tag:** `opc-cards-reports`.
Related tags: `opc-basic`, `opc-html-report`, `opc-engage`, `opc-archive`, `opc-program-core`,
`opc-programs`, `opc-pane`, `opc-export`, `opc-room-api`.
Neighbouring diagrams keep their own depth: [Program Core](opc-program-core.md),
[Programs pane](opc-programs.md), [nexus-data export](opc-export.md),
[Workflowy archiving](opc-archive.md), [data map](opc-data-map.md), and [stores](opc-stores.md).

**Scope:** Post-cutover unified authority in `engine.sqlite3` (`prog.cards`, `prog.reports`,
`prog.rows` beside untouched `prog.records`, `prog.boom`, and W4-D's `prog.bookkeeping`),
additive `config/actors.toml` `[owed_actors]` behind `scripts/actors_vocab.py`, Dan-only
`Needs you` SQL predicate (fixing live `L570/L647`), strictly one-way Workflowy card/report/row
mirrors, preserved `[ap:R8N6LO]` zero-FD `SnapshotBuilder` / `progress()` invariants, and
S10.2 `MemoryWriter` `nexus-data` HTML report commits.

---

## 1. Unified authority in `engine.sqlite3` (`prog.*`), one-way Workflowy mirrors, and `nexus-data`

All Program Card state (`prog_cards_meta`, `prog_cards`, `prog_owed`, `prog_owed_owners`), HTML
report metadata/links/briefs (`prog_reports`, `prog_report_links`, `prog_report_briefs`), and
bookkeeping/ledger rows (`prog_bookkeeping_rows`, `prog_ledger_items`) live authoritatively in
`engine.sqlite3` under module `"prog"` (zero table overlap with `prog.records`, `prog.boom`, or
W4-D's `prog.bookkeeping`). Writers commit SQLite FIRST (failing closed `exit 75` before
`prog_cards_meta.migrated_at` is stamped by `oc.sh room cards migrate --apply`) and render
Workflowy notes strictly one-way. `ManagerLibrary/app-marks/program-cards/<CORE>.json` is retired
to one-time migration input only.

```mermaid
flowchart TB
    ACT["config/actors.toml (+ additive [owed_actors]; 5 live tables preserved)<br/>scripts/actors_vocab.py (shared with engine/msg/vocab.py &amp; W7 backup/decisions.py)"]

    subgraph SQLITE["engine.sqlite3 · module 'prog' (3 Disjoint Schemas beside W4-B/C/D)"]
        PR["prog.records (existing W4-B): prog_meta · prog_records"]
        PB["prog.bookkeeping (existing W4-D, UNTOUCHED): prog_conductor_* · prog_operation_journals"]
        PBM["prog.boom (existing W4-C, UNTOUCHED): 8 prog_boom_* tables"]
        PCARDS["prog.cards: prog_cards_meta (migrated_at gate) ·<br/>prog_cards (+ passive seal_request_{why,at,by} isolated from Seal Queue) ·<br/>prog_owed (action_kind, urgency) · prog_owed_owners (joint actors)"]
        PREPS["prog.reports: prog_reports (5 live triggers · landed_by · landed_at CHECK · updated_at · atomic links) ·<br/>prog_report_links · prog_report_briefs"]
        PROWS["prog.rows: prog_bookkeeping_rows · prog_ledger_items (expected_version=0 CAS + atomic commit_batch w/ dup-key preflight + PK readers)"]
    end

    subgraph CLI_APP["Writers &amp; Room Readers (Zero Live Prose Scrapers · Pre-Migration exit 75)"]
        PC["scripts/program_cards.py · scripts/oc_card.py<br/>_owed() regex DELETED · commits CardsStore FIRST (incl. passive seal_request)<br/>surface_group() &amp; group(): Dan-only open Owed SQL + rules.lifecycle(seal_request)"]
        CF["scripts/oc_carry_forward.py<br/>SEAL_ONLY &amp; seal_only() (:296) DELETED · queries Room.owed(exclude seal_only)"]
        ENG["scripts/oc_engage.py<br/>owed_question() Dan: regex (:466) DELETED · queries Room.card / Room.owed"]
        HTML["scripts/oc_html.py · phone_links_server.py (:8505)<br/>read_head/link_human/_name_of DELETED · reads Room.report/reports(briefs) · commits ReportsStore FIRST"]
        CB["scripts/conductor_bookkeeping.py<br/>commits RowsStore CAS (run.returned + memory.owed diff) · W4-D untouched"]
        ROOM["Room.card · Room.cards · Room.owed · Room.report · Room.reports(also,briefs) ·<br/>Room.bookkeeping_rows · Room.ledger_items (O(1) batched SQL)"]
        PPC["transcription-pane/pane_program_cards.py<br/>reads Room.card/owed/reports (incl. seal_request) · R8N6LO preserved:<br/>SnapshotBuilder closes Room per lap · progress() batched read-only fast path"]
    end

    subgraph OUT["Strictly One-Way Workflowy Mirrors &amp; Git Artifacts (Local JSON Card Authority Retired)"]
        WFC["Workflowy 📇 Card note (ONE-WAY rendered mirror; REPORT_LINES=10)"]
        WFH["Workflowy 🖼️ HTML report · &lt;name&gt; (ONE-WAY rendered mirror)"]
        WFB["Workflowy bookkeeping &amp; ledger notes (ONE-WAY rendered mirror)"]
        GIT["~/nexus-data/ (oc_export.artifact_dir: programs|docks|reports/.../index.html + lead.json)<br/>Committed via MemoryWriter durable artifact request (writer.lock preserved)"]
    end

    ACT --> PC
    PC -->|"Store.write('prog')"| PCARDS
    HTML -->|"Store.write('prog')"| PREPS
    CB -->|"Store.write('prog')"| PROWS
    CB <-->|"W4-D untouched"| PB
    PCARDS & PREPS & PROWS & PR --> ROOM --> PPC & CF & ENG
    PCARDS -.->|"one-way render"| WFC
    PREPS -.->|"one-way render"| WFH
    PROWS -.->|"one-way render"| WFB
    HTML -->|"S10.2 artifact request"| GIT
```

---

## 2. Program Cards, Owed actors, and Dan-only `Needs you`

| File | Symbol / schema | Authoritative post-cutover behavior |
|---|---|---|
| `config/actors.toml` · `scripts/actors_vocab.py` | 5 preserved mailbox tables + additive `[owed_actors]` | Pure stdlib `tomllib` loader (`InvalidActorsConfig` fail-closed, asserting `owed_actors ⊆ actors`); `scripts/engine/msg/vocab.py` delegates to it while `W7` `backup/decisions.py` keeps reading `[authorities].order` unchanged; `normalize_owed_owners` supports atomic & joint ownership (e.g. `('dan', 'manager')`). |
| `scripts/engine/prog/cards.py` | `SCHEMA_NAME = "prog.cards"`, `CardsStore` | Sole CAS writer for `prog_cards_meta`, `prog_cards` (`last_rendered_sha256`, `result_report_ap`, passive `seal_request_{why,at,by}` with all-or-none CHECK isolated from `prog_records` Seal Queue), `prog_owed` (`action_kind`, `state`, `urgency`), and `prog_owed_owners` (`actor`); emits `prog.card_changed` / `prog.owed_changed`; projects `"seal_request": {"why","at","by"} | None` on `CardsStore` & `Room.card`/`Room.cards`; enforces `migrated_at` (`exit 75` pre-cutover). |
| `scripts/engine/prog/cards_migrate.py` | `oc.sh room cards migrate` | Quarantined one-time single-tx importer resolving `default_cards_dir()` via `oc_history_settings.load().mark_path("cards")` (`ManagerLibrary/app-marks/program-cards`; failing closed on missing production default dir while keeping explicit test `cards_dir` isolated), importing `program-cards/*.json` (incl. `result_report_ap`/`result_no_report_reason` & `card["seal_request"]`, failing closed on malformed dicts), active uncompleted `#prog-html` reports/links/briefs read-only from `engine.meta.records.read_snapshot()` resolved via `oc_export.artifact_dir(repo_dir, core) / "index.html"` (canonical repo-relative POSIX `artifact_path`; `YYYY-MM-DD HH:MM` `<STAMP>` parsed in `America/New_York` → UTC epoch, no `"UTC"` token; non-fabricating `created_at`/nullable `opened_by`/`words_since_at`, quarantined under `N9`), and legacy `Dan:`/`Manager:`/`SEAL_ONLY` Owed lines (aborting with zero writes on ambiguous lines or malformed heads) before stamping `prog_cards_meta.migrated_at`. |
| `scripts/program_cards.py` · `scripts/oc_card.py` | `ProgramCards.write`, `replace_parts`, `surface_group`, `group`, `oc.sh card` | Commits `CardsStore` FIRST (including `--seal-request WHY|none` passive Seal part, never an Owed line or Seal Queue entry) then renders Workflowy `📇 Card` one-way (`REPORT_LINES = 10`, `DONE_NEEDS_REPORT = True`); `_owed()` regex deleted; `surface_group`/`group` classify `needs_you` strictly when an open `prog_owed` row has `actor = 'dan'` in `prog_owed_owners`, while `rules.lifecycle(..., request=card["seal_request"])` derives seal fulfillment from SQLite. |
| `scripts/oc_carry_forward.py` | `Planner` archival blocker check | `SEAL_ONLY` regex and `seal_only()` deleted; queries `Room.owed(program=P, state='open', actor='dan', exclude_action_kinds=('seal_only',))`. |
| `scripts/oc_engage.py` | `owed_question`, `build_card` | `Dan:` string prefix/regex deleted; reads `Room.card(P)` and `Room.owed(program=P, state='open', actor='dan')`. |
| `transcription-pane/pane_program_cards.py` | `SnapshotBuilder`, `progress`, `snapshot` | Reads cards (including `seal_request`), typed Owed items, and report links strictly from `Room.{card,cards,owed,reports}` (JSON card cache reads deleted) while preserving `[ap:R8N6LO]`: `SnapshotBuilder` closes its `Room` reader per lap and `progress()` executes a single batched read-only `Room.cards()` query (zero N+1 `Store.reader()` opens). |

---

## 3. HTML Reports & Bookkeeping/Ledger Rows

| File | Symbol / schema | Authoritative post-cutover behavior |
|---|---|---|
| `scripts/engine/prog/reports.py` · `scripts/oc_html.py` | `SCHEMA_NAME = "prog.reports"`, `ReportsStore`, `Room.report`, `Room.reports`, `open_report`, `land_report` | Reconciles `TRIGGER_KINDS = ('stop','wave','discretion','request','desk')`, adds `landed_by`, immutable `landed_at` (`CHECK(state != 'landed' OR landed_at IS NOT NULL)`), mutable `updated_at`, atomic optional `links` on `land_report`, and O(1)-batched `ReportsStore.{get_briefs,get_report,list_reports}` + `Room.report` / `Room.reports(include_also, include_briefs)`; `oc_html` reads strictly from `Room`, commits `ReportsStore` FIRST (preserving `MemoryWriter` `Queued` exit 4 before SQLite commit), then renders Workflowy `🖼️ HTML report · <title>`, briefs, card report lines, `Also on →`, and `For the human →` strictly one-way (`read_head`/`_name_of`/`link_human` deleted). |
| `scripts/oc_export.py` · `scripts/phone_links_server.py` | `artifact_dir`, `Exporter.commit_artifact`, `serve` (:8505) | Unchanged artifact storage and read-only `/r/<ID>/` HTTP serving from `~/nexus-data/`. |
| `scripts/engine/prog/rows.py` · `scripts/conductor_bookkeeping.py` | `SCHEMA_NAME = "prog.rows"`, `RowsStore.{put_row,put_ledger_item,commit_batch,get_row,get_ledger_item}`, `record_row`, `execute_step` | Enforces insert-only CAS (`expected_version=0` requires `existing is None`, else `ProgConflict`) and atomic ONE-tx `commit_batch` (with upfront in-memory duplicate-key preflight rejecting duplicate `(program, ap)`/`(program, item_id)`) so `conductor_bookkeeping` commits `prog_bookkeeping_rows` (from `run.returned` + `_Tree.record_row`) and `prog_ledger_items` (from `state_plan.before` vs `after` `memory.owed` diff) with journaled `basis` (`0|v`) CAS + crash-idempotent `version == basis + 1` replay + `prog.row_changed` after `_commit_sqlite_step`, leaving W4-D's `prog.bookkeeping` (`prog_conductor_*`, `prog_operation_journals`) untouched. |

---

## 4. Retired drift seams and preserved deliberate policies

### Retired drift seams (enforced by `scripts/test_t3_guards.py` `N8–N11`)
1. **Owed owner ambiguity & `Needs you` false positives:** Atomic + joint actors in `prog_owed_owners`; Dan-only `Needs you` SQL predicate fixes live `L570/L647`.
2. **Duplicate prose scrapers across CLIs:** `_owed`, `SEAL_ONLY`/`seal_only`, `Dan:` regexes, and `oc_html` `read_head`/`_name_of`/`link_human` deleted from live runtime (quarantined to `cards_migrate.py`).
3. **Brittle exact-substring Workflowy locks:** `note.count(search) == 1` row locks on bookkeeping/ledger mutations replaced by CAS `version` in `prog_bookkeeping_rows`/`prog_ledger_items`.
4. **Dual card storage:** Local `program-cards/CORE.json` authority retired; `engine.sqlite3` `prog.*` is sole truth behind O(1) batched `Room.*` readers.

### Preserved deliberate policies
1. **Fail-closed migration gates:** `prog_meta['records_migrated_at']`, `prog_bookkeeping_meta.migrated_at`, and `prog_cards_meta.migrated_at` all gate pre-migration writers (`exit 75` / HTTP `503`).
2. **Done rule & 10-report card cap:** `DONE_NEEDS_REPORT = True` and `REPORT_LINES = 10` preserved verbatim.
3. **S10.2 writer-lock serialization for HTML reports:** `oc_html.land_report` commits `index.html` and `lead.json` solely through `MemoryWriter` under `nexus-data`'s `writer.lock`.
4. **Read-only App card builder (`[ap:R8N6LO]`):** `SnapshotBuilder` closes its `Room` reader at the end of every lap (zero idle FDs) and `progress()` executes O(1) batched read-only queries.
