# Program Cards, Owed Items, HTML Reports & Bookkeeping Rows (Current State)

**Beacon tag:** `opc-cards-reports`.
Related tags: `opc-basic`, `opc-html-report`, `opc-engage`, `opc-archive`, `opc-program-core`,
`opc-programs`, `opc-pane`, `opc-export`, `opc-room-api`.
Neighbouring diagrams keep their own depth: [Program Core](opc-program-core.md),
[Programs pane](opc-programs.md), [nexus-data export](opc-export.md),
[Workflowy archiving](opc-archive.md), [data map](opc-data-map.md), and [stores](opc-stores.md).

**Drawn from:** committed `origin/main` at `c7d57c6eb9ba0a3c35333d1cff6c30c40ff127e8` (tree
`3cf368bad4eb606e8cf34e2819c6b9bd455775e7`, including `[ap:R8N6LO]`'s `SnapshotBuilder` Room
close-per-lap and `progress()` `_read_raw` fast path). This page describes what the codebase
actually does today — Workflowy-first card/report writes with prose scraping (`Dan:`/`Manager:`,
`SEAL_ONLY`, `HTML report →` / `Also on →` / `Full record →`), `Needs you` treating every Owed
line alike, `config/actors.toml` carrying 5 mailbox tables without `[owed_actors]`, and
`conductor_bookkeeping.py` still using `note.count(search) == 1` exact-substring locks beside
W4-D's `prog.bookkeeping` SQLite tables. It draws no unbuilt future architecture.

---

## 1. Current split authority across Workflowy, local JSON cache, `engine.sqlite3`, and `nexus-data`

Today `scripts/engine/prog/` already owns three SQLite schema namespaces (`prog.records`,
`prog.boom`, and W4-D's `prog.bookkeeping`), but **zero** `prog.cards`, `prog.reports`, or
`prog.rows` tables exist. Authored card parts (`Purpose`, `Progress`, `Result`, `Owed`, `Reports`,
`Seal`), HTML report heads/links, and Workflowy bookkeeping/ledger row edits still treat Workflowy
notes (and rebuildable `program-cards/CORE.json` caches) as their live source of truth.

```mermaid
flowchart TB
    ACT["config/actors.toml (5 live tables)<br/>authorities · actors · sender_classes · author_kinds · policy_kinds<br/>Loaded ONLY by engine/msg/vocab.py (NO [owed_actors])"]

    subgraph WF["Live Workflowy Notes (Current Write-First Authority)"]
        WFC["📇 Card note<br/>Purpose · Progress · Result · Owed ('Dan:'/'Manager:') · Reports · Seal"]
        WFH["🖼️ HTML report · &lt;name&gt; (#prog-html)<br/>**HTML report** · landed/being written · About/Home/For the human/Also on →"]
        WFB["Conductor bookkeeping &amp; ledger notes<br/>Edited via exact substring note.count(search) == 1 witnesses"]
    end

    subgraph LOCAL["Local Caches &amp; Git Artifacts"]
        JSON["ManagerLibrary/app-marks/program-cards/CORE.json<br/>Rebuildable Workflowy card cache (flock per core)"]
        GIT["~/nexus-data/ (artifacts/&lt;ID&gt;/index.html + lead.json)<br/>Committed via MemoryWriter durable artifact request (writer.lock)"]
    end

    subgraph SQLITE["engine.sqlite3 · module 'prog' (Existing Schemas Only)"]
        PR["prog.records (schema.py): prog_meta · prog_records<br/>Local-only card sections: stop · waits · milestones · resumed_at/how"]
        PB["prog.bookkeeping (bookkeeping.py): prog_conductor_state ·<br/>prog_conductor_items · prog_operation_journals · meta · reclaim"]
        PBM["prog.boom (boom.py): 8 prog_boom_* tables"]
    end

    subgraph CLI_APP["Writers &amp; Readers Scraping Prose Today"]
        PC["scripts/program_cards.py · scripts/oc_card.py<br/>_owed() ^(Dan|Manager): · parse_note() · render_note()<br/>surface_group() &amp; group(): ANY owed.items -&gt; needs_you"]
        CF["scripts/oc_carry_forward.py<br/>SEAL_ONLY regex (L74) · seal_only() (L296)"]
        ENG["scripts/oc_engage.py<br/>owed_question() Dan: prefix regex (L453-468)"]
        HTML["scripts/oc_html.py · phone_links_server.py (:8505)<br/>read_head() · _name_of() · link_human() Full record → scan"]
        CB["scripts/conductor_bookkeeping.py<br/>_exact_edit() · _apply_edit() · exact_edit() (note.count==1)<br/>record_row() title/artifact classification"]
        PPC["transcription-pane/pane_program_cards.py<br/>SnapshotBuilder (closes Room per lap) · progress() _read_raw fast path"]
    end

    PC -->|"1. edit note"| WFC
    PC -->|"2. publish cache"| JSON
    PC <-->|"local-only sections"| PR
    JSON & PR --> PPC
    JSON --> CF & ENG
    HTML <-->|"read_head / edit"| WFH
    HTML -->|"artifact request"| GIT
    HTML -->|"replace_parts(report_add)"| PC
    CB <-->|"prog_conductor_*"| PB
    CB <-->|"exact_edit note.count==1"| WFB
```

---

## 2. Program Cards, Owed actors, and `Needs you` (`@c7d57c6eb`)

| File | Symbol / regex (line) | Current `@c7d57c6eb` behavior |
|---|---|---|
| `config/actors.toml` | `[authorities]`, `[actors]`, `[sender_classes]`, `[author_kinds]`, `[policy_kinds]` (`L4–28`) | Loaded only by `scripts/engine/msg/vocab.py` (`@lru_cache`). No `[owed_actors]` table and no shared `scripts/actors_vocab.py` module. |
| `scripts/program_cards.py` | `_owed` (`L139–147`) | Validates each Owed line with `re.match(r'^(Dan|Manager):\s*\S', item)` (or `'none'`). No structured actor tuple, joint ownership, action kind, or urgency fields. |
| `scripts/program_cards.py` | `parse_note` (`L282`), `render_note` (`L341`), `replace_parts` (`L371`) | Parses/renders Workflowy `📇 Card` prose sections (`Purpose`, `Progress`, `Result`, `Owed`, `Reports`, `Seal`); `REPORT_LINES = 10`, `DONE_NEEDS_REPORT = True`. |
| `scripts/program_cards.py` | `surface_group` (`L561–579`), `group` (`L588–661`) | **Live over-broad `Needs you` rule:** both `surface_group` (`L570–571`) and `group` (`L646–648`) return `'needs_you'` whenever `owed.get('items')` is non-empty — even if every Owed item starts with `Manager:` rather than `Dan:`. |
| `scripts/program_cards.py` | `ProgramCards` (`L866`), `load` (`L927`), `_read_raw` (`L960`), `all` (`L991`), `write` (`L1048`), `sync` (`L1192`), `resume`/`stop`/`scheduled_wait`/`typed_wait`/`milestone` | Splits card storage: Workflowy `📇 Card` + rebuildable `program-cards/CORE.json` hold authored sections (`purpose`, `progress`, `result`, `owed`, `reports`, `seal`), while `engine.sqlite3` `prog_records` holds local-only sections (`stop`, `waits`, `milestones`, `resumed_at`, `resumed_how`). |
| `scripts/oc_card.py` | `validate_birth` (`L26`), `run_wait` (`L114`), `require_hold` (`L151`), `run` (`L172`), `main` (`L239`) | CLI door for `oc.sh card`: accepts raw prose `--owed` lines (parsed via `_owed`); `oc.sh card wait` delegates to `ProgramCards.typed_wait` (`("prog", "msg")` atomic tx). |
| `scripts/oc_carry_forward.py` | `SEAL_ONLY` (`L74–75`), `seal_only` (`L296–297`), `Planner` (`L326`, filter at `L387–388`) | Decides archival blocking by running `SEAL_ONLY` regex (`^\W*(?:dan\s*[:—–-]\s*)?(?:please\s+)?(?:the\s+)?seal(?:\s+it)?...`) over `card['owed']['items']` strings. |
| `scripts/oc_engage.py` | `owed_question` (`L453–468`), `build_card` (`L701`), `main` (`L914`) | Falls back behind formal Room decisions by matching `str(item).startswith("Dan:")` and stripping `^Dan:\s*(?:answer\s*[—-]\s*)?` (`L466–467`) from card Owed prose. |
| `transcription-pane/pane_program_cards.py` | `snapshot` (`L506`), `SnapshotBuilder` (`L608`), `progress` (`L1014`), `fresh` (`L1075`) | Singleflight builder follows `Room.changes(PROGRAM_CARD_EVENT_KINDS)` and closes its `Room` reader after every lap (`[ap:R8N6LO]`); joins Room program projections with local `ProgramCards` JSON cache + `prog_records`. `progress()` uses a `_read_raw` fast path (`L1020–1031`) after one `require_prog_migrated()` check to skip N+1 `Store.reader()` opens. |

---

## 3. HTML Reports & Bookkeeping Rows (`@c7d57c6eb`)

| File | Symbol / regex (line) | Current `@c7d57c6eb` behavior |
|---|---|---|
| `scripts/oc_html.py` | `TITLE` (`L57`), `FIRST` (`L59`), `read_head` (`L192–222`), `head_block` (`L225`), `_name_of` (`L280`), `gather_words` (`L335`), `_card_lines` (`L435`), `open_report` (`L475`), `lead_markdown` (`L827`), `link_human` (`L839–856`), `land_report` (`L867`) | Parses report state, trigger, writer, `Home →`, `Also on →`, and `For the human →` directly out of Workflowy page notes (`read_head`); scrapes `Full record →` line positions in `link_human`; submits `lead.json` + HTML folder through `MemoryWriter` (`writer.lock` S10.2 artifact request) and updates cards via `ProgramCards.write(report_add=...)`. |
| `scripts/oc_export.py` · `scripts/phone_links_server.py` | `artifact_dir`, `Exporter.folder_for`, `Exporter.commit_artifact`; `serve` (:8505), `address` | Resolves report folders in `~/nexus-data` by 6-char AP-ID / 8-hex token and serves `/r/<ID>/` read-only. |
| `scripts/conductor_bookkeeping.py` | `record_row` (`L1643`), `_exact_edit` (`L2584`, `note.count` `L2587`), `_apply_edit` (`L2663`, `note.count` `L2664`), `_after_witness` (`L4939`, `note.count` `L4940`), `exact_edit` (`L4950`, `note.count` `L4959, L4974`), `execute_step` (`L6770`) | W4-D already stores Conductor state (`prog_conductor_state`), open items (`prog_conductor_items`), and operation journals (`prog_operation_journals`) in `engine.sqlite3` (`prog.bookkeeping`). However, Workflowy bookkeeping/state/ledger note updates still rely on exact-substring `note.count(search) == 1` optimistic locks and `record_row` title-head parsing; no `prog_bookkeeping_rows` or `prog_ledger_items` tables exist yet. |

---

## 4. Current drift seams and preserved deliberate policies

### Structural drift seams in `@c7d57c6eb`
1. **Owed owner ambiguity & `Needs you` false positives:** `program_cards._owed` validates only `Dan:` or `Manager:` prefixes, and `surface_group`/`group` classify *any* non-empty Owed list as `needs_you`, pushing Manager-only obligations into Dan's attention queue.
2. **Duplicate prose scrapers across CLIs:** `oc_carry_forward.py` (`SEAL_ONLY`), `oc_engage.py` (`Dan:`), `program_cards.py` (`_owed`, `_report_item`), and `oc_html.py` (`read_head`, `_name_of`, `link_human`) each re-parse Workflowy prose strings independently.
3. **Brittle exact-substring Workflowy locks:** `conductor_bookkeeping.py` enforces optimistic concurrency on bookkeeping/ledger notes via `note.count(search) == 1`, failing with `state_conflict` on benign prose formatting edits or repeated phrases.
4. **Dual card storage:** `program-cards/CORE.json` and `prog_records` must be merged on every full `ProgramCards.load()`/`all()` call, and `oc_html` has no SQLite report/link index.

### Deliberate policies enforced today
1. **W4-B / W4-D SQLite migration gates:** `ProgramCards` and `pane_program_cards` fail closed (`ProgNotMigrated` / HTTP `503 prog_migration_pending`) before `prog_meta['records_migrated_at']` is set, and `conductor_bookkeeping` keeps `prog_conductor_*` + `prog_operation_journals` in `prog.bookkeeping`.
2. **Done rule & 10-report card cap:** `DONE_NEEDS_REPORT = True` requires done Results to name their report or `--no-report` reason; `REPORT_LINES = 10` caps card report lines while counting earlier reports.
3. **S10.2 writer-lock serialization for HTML reports:** `oc_html.land_report` commits `index.html` and `lead.json` solely through `MemoryWriter` under `nexus-data`'s `Repo.foreground()` `writer.lock`.
4. **Read-only App card builder (`[ap:R8N6LO]`):** `SnapshotBuilder` closes its `Room` reader at the end of every lap (zero idle FDs) and skips unchanged snapshot rebuilds.
