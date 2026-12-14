# Program Cards, Owed Items, HTML Reports & Bookkeeping Rows

**Beacon tags:** `opc-cards-reports`, `opc-html-report`.
Related tags: `opc-basic`, `opc-engage`, `opc-archive`, `opc-program-core`,
`opc-programs`, `opc-pane`, `opc-export`, `opc-room-api`.
Neighbouring diagrams keep their own depth: [Program Core](opc-program-core.md),
[Programs pane](opc-programs.md), [nexus-data export](opc-export.md),
[Workflowy archiving](opc-archive.md), [data map](opc-data-map.md), and [stores](opc-stores.md).

**Code base:** `origin/d2/part2` (`075bed7dd`, P1 merged; describes the committed Before behavior on
disk, including live Workflowy root/ancestor/note reads, compatibility JSON mirrors, and swallows —
never an unbuilt specification).

**Scope:** Unified SQLite authority in `engine.sqlite3` (`prog.cards`, `prog.reports`,
`prog.rows` beside `prog.records`, `prog.boom`, and W4-D's `prog.bookkeeping`),
additive `config/actors.toml` `[owed_actors]` behind `scripts/actors_vocab.py`, Dan-only
`Needs you` SQL predicate, the remaining live Workflowy root/ancestor/note reads on Card write and
HTML open/land/gather paths, compatibility `program-cards/<CORE>.json` mirror writes, App Room Hub
RAM-backed `SnapshotBuilder` / `progress()`, and S10.2 `MemoryWriter` `nexus-data` HTML report
commits.

---

## 1. Unified authority in `engine.sqlite3` (`prog.*`), remaining live Workflowy reads, mirrors, and `nexus-data`

All Program Card state (`prog_cards_meta`, `prog_cards`, `prog_owed`, `prog_owed_owners`), HTML
report metadata/links/briefs (`prog_reports`, `prog_report_links`, `prog_report_briefs`), and
bookkeeping/ledger rows (`prog_bookkeeping_rows`, `prog_ledger_items`) live authoritatively in
`engine.sqlite3` under module `"prog"` (zero table overlap with `prog.records`, `prog.boom`, or
W4-D's `prog.bookkeeping`; at `075bed7dd`, `Store.MODULES` holds 9 kept modules after P1, while
`prog/{cards,reports,rows,cards_migrate}.py` still invoke `tx.event(...)` removed by P1 pending
Unit 5). Writers commit SQLite FIRST (failing closed `exit 75` before
`prog_cards_meta.migrated_at` is stamped by `oc.sh room cards migrate --apply`), then render
Workflowy notes — **however, live Workflowy reads remain on the Before write/open/land paths**:
- `ProgramCards.write` (`scripts/program_cards.py`) scries the program root (`_terrain`, `node.scry`
  depth=1), calls `_state()` (`:860-910`) which reads `kind` from `Room.program(..., index_only=True)`
  (swallowing errors to `None`, or falling back to `policy` YAML when the root name has no `[ap:...]`)
  and for `kind == 'quick'` **scrapes the root note's `policy` / `quick_state` YAML** into
  `replace_parts(state_seen=seen)` so a bare `--result` infers `done`/`halted`, checks
  `oc_seal_status.parse_root(identity['note'])`, locates the card child via `find_card(children)`
  before `stored['card_ap']`, exports the card leaf (`node.export`), and still publishes a
  compatibility JSON file (`ManagerLibrary/app-marks/program-cards/<CORE>.json`) via `_save()`
  (while `load()`/`all()` read SQLite only).
- `scripts/oc_html.py` still discovers report home via `find_home()` (`:313-332`, called by
  `open_report`, `land_report`, and `_programs`): `chain()` (`node.ancestors`) scans ancestor names
  for `#prog-root` and `#git--none`, scries depth=1 (`_terrain`), and calls
  `oc_seal_status.sealed_now` on the root note; `writable()` (`:302-310`) checks `#frozen` tags and
  archive flags via `node.ancestors`; `gather_words()` (`:439-520`) runs a whole-tree `node.scry`
  scraping `↪ Follow-up`/`Ruling` title regexes and `#oc-steer` notes (`oc_steer.dans_words`,
  swallowing non-`ProgNotMigrated` errors into inline warning text); `open_report` reads the live
  report note on `--reuse` (`:612-614`) to preserve the post-briefing tail and calls
  `Exporter.folder_for` (which walks `node.ancestors` for `#prog-root`/`#git--nexus`); `land_report`
  reads the live report note (`:1012-1015`, `:1045`, `:1128`) to preserve the authored body, check
  `oc_landing.read_landing`, and extract `_writer_result` into `ReportsStore`, and branches on
  `#git--none` to write/unlink `lead.json` directly outside `MemoryWriter`; `_project_human_link`
  reads the live For-the-human note to preserve its body and insert above `Full record →`.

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

    subgraph CLI_APP["Writers &amp; Room Readers (SQLite Truth + Remaining Before Workflowy Reads · Pre-Migration exit 75)"]
        PC["scripts/program_cards.py · scripts/oc_card.py<br/>_owed() regex DELETED · commits CardsStore FIRST (incl. passive seal_request)<br/>BEFORE READS: _terrain (scry d=1) + _state() root quick_state YAML -> replace_parts(state_seen)<br/>+ parse_root(note) warning + find_card(children) + node.export + _save() JSON compat mirror<br/>surface_group() &amp; group(): Dan-only open Owed SQL + rules.lifecycle(seal_request)"]
        CF["scripts/oc_carry_forward.py<br/>SEAL_ONLY &amp; seal_only() DELETED · queries Room.owed(exclude seal_only)<br/>still reads sealed_now + Residue/Board Workflowy notes"]
        ENG["scripts/oc_engage.py<br/>owed_question() Dan: regex DELETED · queries Room.card / Room.owed<br/>read_program() still parses root note (program_interface, quick_state) &amp; sealed_now"]
        HTML["scripts/oc_html.py · phone_links_server.py (:8505)<br/>read_head/link_human/_name_of DELETED · reads Room.report/reports(briefs) · commits ReportsStore FIRST<br/>BEFORE READS: find_home() (node.ancestors #prog-root/#git--none + scry d=1 + sealed_now) ·<br/>writable() (node.ancestors #frozen) · gather_words() (whole-tree scry titles/#oc-steer) ·<br/>folder_for() (ancestors) · live report/human note reads (--reuse tail, read_landing/_writer_result, body preserve)"]
        CB["scripts/conductor_bookkeeping.py<br/>commits RowsStore CAS (run.returned + memory.owed diff) · W4-D untouched"]
        ROOM["Room.card · Room.cards · Room.owed · Room.report · Room.reports(also,briefs) ·<br/>Room.bookkeeping_rows · Room.ledger_items (O(1) batched SQL)"]
        PPC["transcription-pane/pane_program_cards.py<br/>SnapshotBuilder &amp; progress() read App Room Hub RAM publication (zero direct SQLite/Room opens);<br/>_cards_mark / _core_in_universe still stat compat program-cards/*.json when folder set"]
    end

    subgraph OUT["Workflowy Pages, Compat JSON Mirror &amp; Git Artifacts"]
        WFR["Workflowy Program Root &amp; Ancestors<br/>(read by ProgramCards._state/parse_root,<br/>oc_html.find_home/writable/gather_words, folder_for)"]
        WFC["Workflowy 📇 Card note (rendered mirror; REPORT_LINES=10;<br/>find_card + read_note + node.export on write)"]
        WFH["Workflowy 🖼️ HTML report · &lt;name&gt; &amp; For-the-human<br/>(rendered head/briefs/line; live note read for --reuse tail, body &amp; _writer_result)"]
        WFB["Workflowy bookkeeping &amp; ledger notes (rendered mirror)"]
        JSONM["ManagerLibrary/app-marks/program-cards/&lt;CORE&gt;.json<br/>(load/all read SQLite only; ProgramCards._save() still writes compat mirror)"]
        GIT["~/nexus-data/ (oc_export.artifact_dir: programs|docks|reports/.../index.html + lead.json)<br/>Committed via MemoryWriter durable artifact request (writer.lock preserved; #git--none writes lead.json directly)"]
    end

    ACT --> PC
    PC -->|"Store.write('prog')"| PCARDS
    HTML -->|"Store.write('prog')"| PREPS
    CB -->|"Store.write('prog')"| PROWS
    CB <-->|"W4-D untouched"| PB
    PCARDS & PREPS & PROWS & PR --> ROOM --> PPC & CF & ENG
    WFR -->|"scry d=1: _state quick_state &amp; parse_root"| PC
    WFR -->|"ancestors (#prog-root/#git--none/#frozen), scry, sealed_now"| HTML
    PCARDS -.->|"render mirror"| WFC
    PC -.->|"_save() compat mirror"| JSONM
    PREPS -.->|"render head/briefs/line"| WFH
    WFH -.->|"--reuse tail, body, read_landing/_writer_result"| HTML
    PROWS -.->|"render mirror"| WFB
    HTML -->|"S10.2 artifact request (or direct lead.json if #git--none)"| GIT
```

---

## 2. Program Cards, Owed actors, and Dan-only `Needs you`

| File | Symbol / schema | Actual committed behavior at `075bed7dd` |
|---|---|---|
| `config/actors.toml` · `scripts/actors_vocab.py` | 5 preserved mailbox tables + additive `[owed_actors]` | Pure stdlib `tomllib` loader (`InvalidActorsConfig` fail-closed, asserting `owed_actors ⊆ actors`); `scripts/engine/msg/vocab.py` delegates to it while `W7` `backup/decisions.py` keeps reading `[authorities].order` unchanged; `normalize_owed_owners` supports atomic & joint ownership (e.g. `('dan', 'manager')`). |
| `scripts/engine/prog/cards.py` | `SCHEMA_NAME = "prog.cards"`, `CardsStore` | Sole CAS writer for `prog_cards_meta`, `prog_cards` (`last_rendered_sha256`, `result_report_ap`, passive `seal_request_{why,at,by}` with all-or-none CHECK isolated from `prog_records` Seal Queue), `prog_owed` (`action_kind`, `state`, `urgency`), and `prog_owed_owners` (`actor`); projects `"seal_request": {"why","at","by"} | None` on `CardsStore` & `Room.card`/`Room.cards`; enforces `migrated_at` (`exit 75` pre-cutover). At `075bed7dd`, methods still call `tx.event(...)` removed from `Tx` by P1 (pending Unit 5). |
| `scripts/engine/prog/cards_migrate.py` | `oc.sh room cards migrate` | Quarantined one-time single-tx importer resolving `default_cards_dir()` via `oc_history_settings.load().mark_path("cards")` (`ManagerLibrary/app-marks/program-cards`; failing closed on missing production default dir while keeping explicit test `cards_dir` isolated), importing `program-cards/*.json` (incl. `result_report_ap`/`result_no_report_reason` & `card["seal_request"]`, failing closed on malformed dicts), active uncompleted `#prog-html` reports/links/briefs read-only from `engine.meta.records.read_snapshot()` resolved via `oc_export.artifact_dir(repo_dir, core) / "index.html"` (canonical repo-relative POSIX `artifact_path`; `YYYY-MM-DD HH:MM` `<STAMP>` parsed in `America/New_York` → UTC epoch, no `"UTC"` token; non-fabricating `created_at`/nullable `opened_by`/`words_since_at`, quarantined under `N9`), and legacy `Dan:`/`Manager:`/`SEAL_ONLY` Owed lines (aborting with zero writes on ambiguous lines or malformed heads) before stamping `prog_cards_meta.migrated_at`. |
| `scripts/program_cards.py` · `scripts/oc_card.py` | `ProgramCards.write`, `_state`, `replace_parts`, `surface_group`, `group`, `oc.sh card` | `write` checks `CardsStore.require_migrated`, scries the root (`_terrain`, depth=1), calls `_state()` (`:860-910`: reads `kind` via `Room.program(..., index_only=True)` swallowing exceptions, or scrapes `policy` YAML when root has no `[ap:...]`; when `kind == 'quick'`, **scrapes root-note `policy`/`quick_state` YAML** and passes `state_seen` to `replace_parts()` so bare `--result` infers `done`/`halted`), commits `CardsStore` FIRST (including `--seal-request WHY|none`), checks `oc_seal_status.parse_root(identity['note'])`, locates the Card child via `find_card(children)` before `stored['card_ap']`, renders Workflowy `📇 Card` (`REPORT_LINES = 10`, `DONE_NEEDS_REPORT = True`), exports the card leaf (`node.export`), publishes the compatibility JSON mirror via `_save()` (`load`/`all` read SQLite only), and swallows `oc_allocator_queue.card_done` errors into warnings. `oc_card.run` uses `oc_freeze.mark_quietly` for `--pin`. `_owed()` regex is deleted; `surface_group`/`group` classify `needs_you` strictly when an open `prog_owed` row has `actor = 'dan'` in `prog_owed_owners`. |
| `scripts/oc_carry_forward.py` | `Planner` archival blocker check | `SEAL_ONLY` regex and `seal_only()` deleted; queries `Room.owed(program=P, state='open', actor='dan', exclude_action_kinds=('seal_only',))`; still calls `oc_seal_status.sealed_now` and reads Residue/Board Workflowy notes (`:374`, `:1178-1179`). |
| `scripts/oc_engage.py` | `owed_question`, `build_card`, `read_program` | `Dan:` string prefix/regex deleted; `owed_question`/`build_card` read `Room.card(P)` and `Room.owed(program=P, state='open', actor='dan')`; `read_program` still reads the Workflowy root note (`parse_root` for `program_interface`/`quick_state`) and `sealed_now` (swallowing `Room.program`/`Room.policy` errors). |
| `transcription-pane/pane_program_cards.py` | `SnapshotBuilder`, `progress`, `snapshot` | `SnapshotBuilder._lap` and `progress()` read strictly from the App Room Hub's immutable RAM publication (`get_hub().snapshot()`: `cards_by_program`, `programs_by_handle`, `seals_latest`, `pauses_by_program`) with zero direct SQLite or `Room` opens (`HubUnavailableError` -> HTTP 503); `_cards_mark` and `_core_in_universe` still stat compatibility `program-cards/<CORE>.json` when `cards.folder` is set. |

---

## 3. HTML Reports & Bookkeeping/Ledger Rows

| File | Symbol / schema | Actual committed behavior at `075bed7dd` |
|---|---|---|
| `scripts/engine/prog/reports.py` · `scripts/oc_html.py` | `SCHEMA_NAME = "prog.reports"`, `ReportsStore`, `Room.report`, `Room.reports`, `find_home`, `writable`, `gather_words`, `open_report`, `land_report`, `_project_human_link` | `ReportsStore` owns `prog_reports` (`TRIGGER_KINDS = ('stop','wave','discretion','request','desk')`, `landed_by`, immutable `landed_at` CHECK, mutable `updated_at`, atomic optional `links` on `land_report`) + `Room.report`/`Room.reports(include_also, include_briefs)` (at `075bed7dd`, `ReportsStore` still calls `tx.event(...)` removed by P1). `oc_html` deletes `read_head`/`_name_of`/`link_human` and commits `ReportsStore` before rendering head/briefs/cards/human links, **but still performs live Workflowy reads**: `find_home()` (`:313-332`) walks `node.ancestors` (`chain`) for `#prog-root` & `#git--none`, scries depth=1 (`_terrain`), and calls `oc_seal_status.sealed_now` on the root note; `writable()` (`:302-310`) walks `node.ancestors` for `#frozen`/archive flags; `gather_words()` (`:439-520`) runs a whole-tree `node.scry` scraping `↪ Follow-up`/`Ruling` title regexes and `#oc-steer` notes (`oc_steer.dans_words`, swallowing non-`ProgNotMigrated` errors into inline warning prose); `open_report` reads the live report note on `--reuse` (`:612-614`) to preserve the post-briefing tail and calls `Exporter.folder_for` (`node.ancestors` walk); `land_report` reads the live report note (`:1012-1015`, `:1045`, `:1128`) to preserve the authored body, check `oc_landing.read_landing`, and extract `_writer_result` into `ReportsStore`, and branches on `#git--none` (`home['git_none']`) to write/unlink `lead.json` directly instead of `MemoryWriter`; `_project_human_link` reads the live For-the-human note to preserve its body and insert above `Full record →`. |
| `scripts/oc_export.py` · `scripts/phone_links_server.py` | `artifact_dir`, `Exporter.folder_for`, `Exporter.commit_artifact`, `serve` (:8505) | `artifact_dir` locates report folders via manifests/globs; `Exporter.folder_for` checks `artifact_dir` then walks `node.ancestors` for `#prog-root`/`#git--nexus` and reads records (`is_quick`) to compute new folder paths; `serve` serves `/r/<ID>/` read-only from `~/nexus-data/`. |
| `scripts/engine/prog/rows.py` · `scripts/conductor_bookkeeping.py` | `SCHEMA_NAME = "prog.rows"`, `RowsStore.{put_row,put_ledger_item,commit_batch,get_row,get_ledger_item}`, `record_row`, `execute_step` | Enforces insert-only CAS (`expected_version=0` requires `existing is None`, else `ProgConflict`) and atomic ONE-tx `commit_batch` (with upfront in-memory duplicate-key preflight rejecting duplicate `(program, ap)`/`(program, item_id)`) so `conductor_bookkeeping` commits `prog_bookkeeping_rows` (from `run.returned` + `_Tree.record_row`) and `prog_ledger_items` (from `state_plan.before` vs `after` `memory.owed` diff) with journaled `basis` (`0|v`) CAS + crash-idempotent `version == basis + 1` replay after `_commit_sqlite_step`, leaving W4-D's `prog.bookkeeping` (`prog_conductor_*`, `prog_operation_journals`) untouched (at `075bed7dd`, `RowsStore` still calls `tx.event(...)` removed by P1). |

---

## 4. Retired seams, remaining Before reads, and preserved deliberate policies (`075bed7dd`)

### Retired drift seams (enforced by `scripts/test_t3_guards.py` `N8–N11`)
1. **Owed owner ambiguity & `Needs you` false positives:** Atomic + joint actors in `prog_owed_owners`; Dan-only `Needs you` SQL predicate fixes live `L570/L647`.
2. **Legacy Owed & report-head scrapers:** `_owed`, `SEAL_ONLY`/`seal_only`, `Dan:` regexes in `oc_engage.owed_question`, and `oc_html` `read_head`/`_name_of`/`link_human` deleted from live runtime (quarantined to `cards_migrate.py`).
3. **Brittle exact-substring Workflowy locks on bookkeeping rows:** `note.count(search) == 1` row locks on bookkeeping/ledger mutations replaced by CAS `version` in `prog_bookkeeping_rows`/`prog_ledger_items`.
4. **JSON Card read authority:** `ProgramCards.load`/`all` read `engine.sqlite3` only (`program-cards/<CORE>.json` is no longer read as authority).

### Remaining Before reads, mirrors and swallows (actual behavior at `075bed7dd`)
1. **Card write root-note `quick_state` scrape (`program_cards.py:_state`, `:860-910`, called by `write` `:1263`):** Reads `kind` from `Room.program(..., index_only=True)` (swallowing exceptions to `None`; falls back to `policy` YAML if root name has no `[ap:...]`) and for `kind == 'quick'` scrapes root-note `policy`/`quick_state` YAML into `replace_parts(state_seen=seen)` so a bare `--result` infers `done`/`halted`. Also runs `oc_seal_status.parse_root(identity['note'])`, `find_card(children)`, and `node.export`, and swallows `oc_allocator_queue.card_done` exceptions into warnings.
2. **Compatibility JSON mirror write (`program_cards.py:_save`, `:1182-1190`, called by `write` `:1386`):** Continues publishing `ManagerLibrary/app-marks/program-cards/<CORE>.json`; `pane_program_cards._cards_mark` / `_core_in_universe` still stat that folder when `cards.folder` is set.
3. **HTML home/tag/note discovery (`oc_html.py:find_home`, `writable`, `gather_words`, `open_report`, `land_report`, `_project_human_link`, plus `oc_export.Exporter.folder_for`):** `find_home` walks `node.ancestors` for `#prog-root` and `#git--none`, scries depth=1, and calls `oc_seal_status.sealed_now` on the root note; `writable` walks `node.ancestors` for `#frozen`/archive flags; `gather_words` scries the whole program tree scraping `↪ Follow-up`/`Ruling` titles and `#oc-steer` notes (swallowing non-`ProgNotMigrated` errors); `folder_for` walks `node.ancestors` for `#prog-root`/`#git--nexus`; `open_report --reuse`, `land_report` (authored body, `read_landing`, `_writer_result`), and `_project_human_link` read live Workflowy notes to preserve/extract non-metadata text; `#git--none` bypasses `MemoryWriter` for direct `lead.json` write/unlink.
4. **P1 base-commit transition seam:** At `075bed7dd`, `prog/{cards,reports,rows,cards_migrate}.py` still call `tx.event(...)` removed from `engine.store.Tx` by P1 (`fcb2fe560`), pending Unit 5 migration.

### Preserved deliberate policies
1. **Fail-closed migration gates:** `prog_meta['records_migrated_at']`, `prog_bookkeeping_meta.migrated_at`, and `prog_cards_meta.migrated_at` all gate pre-migration writers (`exit 75` / HTTP `503`).
2. **Done rule & 10-report card cap:** `DONE_NEEDS_REPORT = True` and `REPORT_LINES = 10` preserved verbatim.
3. **S10.2 writer-lock serialization for HTML reports:** `oc_html.land_report` commits `index.html` and `lead.json` solely through `MemoryWriter` under `nexus-data`'s `writer.lock` (except `#git--none` programs, which write/unlink `lead.json` directly without committing).
4. **App Room Hub RAM card builder (`[ap:R8N6LO]`):** `SnapshotBuilder._lap` and `progress()` read strictly from the Hub's immutable RAM publication with zero direct SQLite/Room opens.
