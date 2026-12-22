# Program cards, stop verb, pause, seal (`X7`/`CH-W`), promote, and HTML reports

**Beacon tags:** `opc-cards-reports`, `opc-html-report`.
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [programs](opc-programs.md) (`opc-programs`), [boom](opc-boom.md) (`opc-boom`), [Workflowy archiving](opc-archive.md) (`opc-archive`), [nexus-data export](opc-export.md) (`opc-export`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Writer and one-way sync coverage (§1–§2) updated in place for Authority Track 2 (`[ap:5PS34L]` rev 6, Piece 3): all five `CardsStore` write entry points (`commit_card`, `upsert_card`, `put_owed`, `close_owed`, `record_card_page(require_hold=True)`) now converge through ONE in-transaction `_authorize_write` gate inside `Store.write('prog')` (removing the unauthenticated `oc.sh room card set` / `owed put|close` bypass and `oc_card`'s duplicate snapshot hold check, threading `env` through `ProgramCards.{write,set_card_page,_mirror,sync}`, and admitting settled Option 2.1a active open non-legacy `desk-run` closure of verified `manager`/`desk`-owned Owed items via core `sessions.active_desk_run`). Range 1 (`[ap:TDTYRZ]` rev 4 / `[ap:8YMOOA]`) updated the `F8 X5`/`X7` `operations.program_waits` edges in §1 in place: `X5` no longer deletes `program_waits`, and `X7` clears it strictly when `caller` is `app:*` or holds `role:primary`. Shared card read and projection seam (§3) preserved unchanged for Track A (`[ap:V7FB2T]` rev 2). Report placement, repository-scope filing, `ReportsStore` immutability, and `/r/<ID>/` serving (§4) replaced in place with Step 2 Option C-lite After (`[ap:T97NBK]` rev 2): immutable `programs.folder_name` (`state` v20 `[20/19]`), `prog.reports` v2 `[2/1]` (`report_kind`, `repository`, `socket_ap`, `session_id`; NULL on history), one `report_taxonomy` reader contract across `oc.sh export dir`, `oc.sh html`, `phone_links_server`, and `MemoryWriter` (`repo_report`), and zero-DB/zero-Workflowy `oc.sh html file`.

Unit 5 owns the stop verb (`oc_card.py`), program pause (`oc_pause.py`), single-act seal (`oc_seal.py`), promotion (`oc_promote.py`), one-way card rendering (`ProgramCards.sync`), pure HTML report store (`oc_html.py` / `ReportsStore`), and syntax-only `oc_records_check.py`. Manager App Seal and Pause presses (`9h` frontend) are admitted strictly through F4's Dan-door predicate (`engine/app/pairings.py:is_dan_door`). Non-OpenCode engine stops during `oc_seal.finish` route through `oc_seat._stop_session_engine`. Card pages are whole one-way renders; retained card and report facts are not imported from Workflowy. Report heads and generated human lines are read for exact content-preserving edits.

## 1. Stop verb, pause, seal (`X7` + `CH-W`), promote, cards, and HTML reports

```mermaid
flowchart LR
    S["Session Caller (I-3 check_caller + holds)"]
    AP["Manager App (app:oc-manager-app, I-3 · 9h UI landed)<br/>admitted via engine/app/pairings.py is_dan_door:<br/>cloudflare_access:<email> | paired:<credential_id>"]

    S -->|"oc.sh card --done|--partial|--failed|--halted|--waiting|--handoff<br/>--covers M [--close] [--pin]"| OC["oc_card.main (U5-P1)"]
    OC -->|"I-7 stop(): cover, stance, finish notice (X14 5-min wake to role:inbox),<br/>F8 X5 (opencode_restart_requests only; leaves program_waits intact);<br/>quick lead --done: I-11 auto-seal (X7 no-op on program_waits for non-primary); own close (--close / close_on_done)"| ST[("engine.sqlite3<br/>programs · sessions · messages<br/>alloc_* · operations.program_waits")]
    OC -->|"after commit: oc_seal.finish(seal) / oc_seat._stop_session_engine (own last)"| ENG["Unit 3 engine stop"]
    OC -. "--pin (with --halted): loud U7-P2 pin_node" .-> WF[("Workflowy<br/>one-way display only")]

    S -->|"oc.sh pause --until|--forever [--why --ref] | --clear"| OP["oc_pause (U5-P3)"]
    AP -->|"pause"| OP
    OP -->|"I-11 set_pause"| ST
    OP -->|"after commit: ProgramCards.sync (no seat; zero root-note mirror)"| PC["program_cards / CardsStore (U5-P7)"]

    S -->|"oc.sh seal [ap:P]"| SEAL["oc_seal.seal (U5-P4)"]
    AP -->|"Seal press (is_dan_door verified; door passed to seal account)"| SEAL
    RS["oc.sh room seal (Unit 2)"] --> SEAL
    SEAL -->|"Store.write(seal_write_modules()): lifecycle='sealed', return waiting,<br/>X6 purge pending, end tenures, F3 X7 Allocator.on_program_sealed,<br/>F8 X7 DELETE operations.program_waits iff caller is app:* or holds role:primary"| ST
    SEAL --> FINISH["oc_seal.finish with the fresh SealAnswer<br/>step 1: every non-caller stop; failed stop or session-read receipts are warnings<br/>step 2: account, optional Board strip and star clear<br/>step 3: caller stop last; failed receipt is a warning<br/>committed seal stands; already_sealed refuses before finish"]
    FINISH -->|"existing stop actuator; no widened seat-close success"| ENG

    S -->|"oc.sh promote [ap:P]"| OPR["oc_promote (U5-P5 · quick -> full)"]
    OPR -->|"I-11 promote"| ST

    S -->|"oc.sh card [ap:P] text / Owed<br/>preflight -> CardsStore.check_write_authority · threads env"| PC
    RCW["oc.sh room card set | owed put|close<br/>(oc_room.py · passes caller=None, env=env directly)"] -->|"CardsStore.upsert_card / put_owed / close_owed"| CS_AUTH
    S -->|"oc.sh html open --about REF --name-file N --trigger KIND<br/>[--program P] [--words H ...]<br/>oc.sh html land REPORT [--human H] [--also P]"| OH["oc_html / ReportsStore (U5-P11)<br/>I-3 checked inside each write"]
    PC --> CS_AUTH["CardsStore._authorize_write (ONE gate inside Store.write('prog'))<br/>program:P | role:primary -> all card prose, Owed put/clear/close, card_page<br/>active open desk-run (Option 2.1a via core sessions.active_desk_run) -> manager/desk-owned Owed close ONLY"]
    CS_AUTH & OH -->|"Store.write('prog')"| PR[("prog_cards · prog_owed · prog_owed_owners<br/>prog_reports · prog_report_briefs · prog_report_links")]
    OH -->|"after commit: ProgramCards.sync (report lines from Room.reports)"| PC
    PC -. "card page: whole render, one way" .-> WF
    SEAL & OH -. "read_note + NEXUS search/replace on own region<br/>(report head, human line, board row); never derive retained facts from the note" .-> WF
    FINISH -. "same-call account and requested Board strip: one way despite failed stops" .-> WF

    RC["oc_records_check.py (U5-P6)<br/>YAML syntax of caller-named handles ONLY"] -.-> WF
    LDG["oc_ledger.py (pure)"] -. "read-only" .-> PR
```

## 2. Single-schema stores and retired modules (`2a578068a`)

- **Kept/rebuilt modules:** `scripts/oc_card.py`, `scripts/program_cards.py`, `scripts/oc_pause.py`, `scripts/oc_seal.py` (routes non-OpenCode `stop_session_engine` through `oc_seat._stop_session_engine`), `scripts/oc_promote.py`, `scripts/oc_html.py`, `scripts/oc_records_check.py`, `scripts/oc_ledger.py`, `scripts/engine/prog/{store,cards,reports}.py`, `scripts/oc_baton_publish.py` (one-time C7 7b publisher, deleted at C7 step 11).
- **Door admission (`[ap:95BZJ7]` + `9h` UI):** `is_dan_door` (`cloudflare_access:<email>` | `paired:<credential_id>`) gates App Seal presses and passes `door` into `oc_seal.seal` / `oc_seal.finish` (display-only `close_door`/`sealed_door` columns stay removed).
- **Same-call finish:** The fresh `SealAnswer` supplies the cohort. Every non-caller stop is attempted before account capture and requested Board strip / star clear; caller stop is last. Failed native stops, transport errors, and unreadable session rows remain failed-receipt warnings (session, status, code, pids, detail), not successful stops and not a rollback of the committed seal. A re-run refuses `already_sealed` before `finish`: no second capture, stop retry, account pointer, or Workflowy search. An already-dead finish, including `[ap:FT4PUG]`, has no clean recovery fact in this data model and is not completed by this repair.
- **Unified single-owner Card/Owed write authority (`[ap:5PS34L]` rev 6, Piece 3):** ALL five `CardsStore` mutators (`commit_card`, `upsert_card`, `put_owed`, `close_owed`, `record_card_page(require_hold=True)`) enforce ONE in-transaction gate (`CardsStore._authorize_write` inside `Store.write('prog')`, backed by core `sessions.holds_program_authority` and `sessions.active_desk_run`). `oc.sh card` delegates preflight to `CardsStore.check_write_authority` (deleting `oc_card`'s duplicate snapshot hold check) and threads `env` through `ProgramCards.{write,set_card_page,_mirror,sync}`; `oc.sh room card set` and `owed put|close` invoke `CardsStore` directly with `caller=None, env=env` (closing the unauthenticated bypass). Under settled Option 2.1a (`DR-20261218-118`), an attested open non-legacy `desk-run` may close existing `manager`/`desk`-owned Owed items only (Dan-owned Owed, card prose, `upsert_card`, `put_owed`, `clear_open_owed`, and `record_card_page(require_hold=True)` refuse `no_authority`).
- **Deleted whole:** legacy bookkeeping/rows/migration modules, `scripts/oc_seal_ledger.py`, `scripts/oc_policy.py`, `prog_cards.kind` / `CardsNotMigrated`, `prog_meta`, `last_rendered_sha256`, pause root-note mirrors, seal quiescence/archive spawns, HTML Workflowy tag/ancestor scrapes, and retired Workflowy type-label metadata (`[ap:ERM79I]`).

## 3. Shared card read and projection seam (Track A · `[ap:V7FB2T]` rev 2)

`prog_cards`, `prog_owed` (`ON DELETE CASCADE` to `prog_cards`), and `prog_reports*` carry **zero foreign key** to `programs(id)` (`scripts/engine/prog/cards.py`), so retained historical cards can exist without a current `programs` row. Every CLI, view, and V1 Manager App card reader delegates to **one shared loader and projection contract** in `scripts/program_cards.py` over `Room` (`scripts/engine/room.py`), forwarding any already-open borrowed request `Room` (opening no second reader or lock and never closing a borrowed `Store`; production `server.py:request_room` opens `Room.open()` and closes it in `finally`, with per-query snapshots allowing bounded display staleness rather than cross-call atomicity; borrowed stores may be writable while the loader is read-only by its invoked Room methods):

```mermaid
flowchart LR
    subgraph CALLERS["Shared Card Read Callers (One Contract · Zero Second Loader)"]
        CLI["oc.sh card [ap:P] --show [--json]<br/>scripts/oc_card.py (program=_UNSET)<br/>honest header '(no current program row)' when absent"]
        VIEW["oc.sh view (bare / -v / named / History)<br/>scripts/oc_view_now.py<br/>starred_beyond · _named_row · program_rows (verified row|None)<br/>history_rows (roots.get(core), program=_UNSET)<br/>fill_kinds accepts no_program|not_recorded · _classify_program honest absent reason"]
        APP["Manager App V1 (/api/program-cards, ?core=, /progress)<br/>transcription-pane/pane_program_cards.py (forwards request_room Room)<br/>snapshot · program_card (verified row|None)<br/>progress (omits program -> _UNSET; StateRefused/ValueError -> CardReadError)"]
    end

    subgraph OWNER["One Card Read & Projection Owner · scripts/program_cards.py"]
        LOAD["ProgramCards.load(root, store=None, room=None, program=_UNSET) &amp; .all()<br/>strict envelope checks (room_data / room_items)<br/>not_found -> None · Room error -> StateRefused · malformed -> ValueError<br/>program=_UNSET reads Room.program(H, live=False) by PK (missing=True)<br/>_mirror keeps missing-card + missing-program refusal"]
        PROJ["typed_card(raw, owed, reports) -> display_card(card, program)<br/>full Owed + 10 visible Reports with earlier count &amp; brief 'by'<br/>program dict -> program_row_present=True, pause_line, shows, title<br/>verified program None -> program_row_present=False, pause_line=None, shows=None, title=None"]
    end

    subgraph ROOM["Single Read Authority · Room (I-4 · scripts/engine/room.py)"]
        RC["Room.card(H) + Room.owed(H, _ALL_ROWS) + Room.reports(H, include_also=True, include_briefs=True, _ALL_ROWS)<br/>(prog_cards / prog_owed / prog_reports — independent of programs)"]
        RP["Room.program(H, live=False) -> dict | not_found (PK lookup when _UNSET)<br/>Room.programs(include_sealed=True) · Room.program_kind(H) -> kind | no_program | not_recorded"]
    end

    CLI & VIEW & APP --> LOAD --> PROJ
    LOAD --> RC
    LOAD -. "PK lookup whenever program=_UNSET" .-> RP
```

| Reader seam | `Room` reads & `program` contract | Behavior when `programs` row is absent | Failure / boundary semantics |
|---|---|---|---|
| `scripts/program_cards.py` `ProgramCards.load` / `.all` / `display_card` | `Room.card` (`missing=True`), full `Room.owed(_ALL_ROWS)`, full `Room.reports(include_also=True, include_briefs=True, _ALL_ROWS)` (projected as 10 visible + `earlier` count); `Room.program(live=False)` (`missing=True`) when `program is _UNSET` | Returns canonical `display_card` with `program_row_present=False`, `pause_line=None`, `shows=None`, `title=None`, `kind=None` (missing card returns `None`) | Room errors raise `StateRefused`; malformed envelopes / non-mapping `program` raise `ValueError`; `_mirror` still refuses missing card + missing program (`StateRefused("not_found")`) |
| `scripts/oc_card.py` `run` | `ProgramCards(store=active_store).load(prog_id)` (`program=_UNSET`) | Exits `0`; prints `📇 Card · [ap:P] (no current program row)` (or JSON with `program_row_present: false`); missing card exits `1` (`not_found`) | Write/sync/stop paths and `waiting_mail_pending` lifecycle diagnostics unchanged |
| `scripts/oc_view_now.py` `program_rows`, `starred_beyond`, `_named_row`, `history_rows`, `fill_kinds`, `_classify_program` | `program_rows`/`starred_beyond`/`_named_row` pass verified `program` row or `None`; `history_rows` passes `roots.get(core)` to classification and leaves `load`'s `program=_UNSET`; `fill_kinds` accepts strictly `("no_program", "not_recorded")` | Bare/named/History views succeed over historical cards; halted orphan stars surface in `needs_you`; done and null-result orphans stay in existing `finished` bucket (`"done"` / `"no program row"`, zero invented `"idle"` or lifecycle) | Malformed `{"ok": True, "data": None}`, stale `"not_found"` on `program_kind`, and Room errors raise `RuntimeError` |
| `transcription-pane/pane_program_cards.py` `_card`, `_entry`, `snapshot`, `program_card`, `progress` | `_card` delegates to `ProgramCards().load(..., room=room, program=program)` on the caller's borrowed `request_room` `Room`; `snapshot` and `program_card` pass verified row/`None`; `progress` omits `program` (`_UNSET`, never synthetic `program=None`) | Identical `display_card` projection for `row is None` and `row is not None`; full Owed (>100) and 10 visible Reports + `earlier` count + writing-report brief `by`; missing card adds no progress line | `StateRefused` → `CardReadError` preserving `error_code`; `ValueError` → `CardReadError(..., code='malformed_room_answer')`; malformed `_optional_data` raises `CardReadError`; borrowed `Store` never closed |
| Other direct `Room.card` callers (context only) | `manager-v2/reader.py:program_card`, `oc_engage.py:_read_card_and_owed`, `oc_export.py`, `oc_room.py` | V2 returns `404 not_found` and `oc_engage.read_program` returns `not_found` (`Room.program` checked first); `oc_room` / `oc_export` read `Room.card` directly | Unchanged; outside the shared `ProgramCards.load` / V1 card-projection seam |

## 4. Option C-lite HTML report placement, repository-scope filing, owner immutability, and `/r/<ID>/` serving (Step 2 · `[ap:T97NBK]` rev 2)

Option C-lite replaces Step 1's `programs/.../artifacts/` and `docks/.../artifacts/` new-report placement (deleting `oc_export.resolve_report_parent` and `oc_export.match_opted_in_dock`) so `programs/` and `docks/` stay exclusively `oc_export`'s Markdown tree alone. New tracked reports require explicit `--kind program | standalone` (`oc.sh html open`), route to `reports/programs/<programs.folder_name>/<YYYYMM>/<ID>/index.html` (from immutable `programs.folder_name`, `state` v20 `[20/19]`, set once at `programs.birth` or frozen once via `programs.ensure_folder_name` CAS and never moved by `promote`) or `reports/standalone/<YYYYMM>/<ID>/index.html`, and record `(report_kind, repository, socket_ap, session_id, artifact_path)` at open in `prog.reports` v2 (`[2/1]`, zero SQL default, zero historical backfill). `ReportsStore` enforces column immutability directly in `Store.write('prog')` (`ProgConflict` on disagreement; `COALESCE` stamping historical NULL `artifact_path` once at landing). Repository-scope reports (`--kind beacon_slice`, extensible via `config/report_taxonomy.toml`) file through zero-DB/zero-Workflowy `oc.sh html file`, committing through `MemoryWriter`'s `"repo_report"` JSON `html_text` kind in `nexus-data` or `Repo.foreground()` in another declared `[repos]` checkout. Every tracked-report reader (`oc.sh export dir`, `oc.sh html open --reuse`, `oc.sh html land`, and `phone_links_server.Handler.report_head` `/r/<ID>/`, which drops `oc_export.artifact_dir` completely) resolves `(repository, artifact_path)` through ONE shared `scripts/report_taxonomy.py` contract over `Room.report`.

```mermaid
flowchart LR
    CALLER["Caller (I-3)"] -->|"oc.sh html open --kind program|standalone<br/>[--program P] [--repo R] [--reuse ID]<br/>emits --ladder prose_writers --key html-report:ID:brief:seq"| OH["scripts/oc_html.py<br/>open_report / land_report<br/>(normalizes not_recorded on reuse · File -&gt; path, in repo)"]
    CALLER -->|"oc.sh html file --kind beacon_slice<br/>--file relpath [--source F|-] [--repo R]<br/>(ZERO DB · ZERO Workflowy)"| OHF["scripts/oc_html.py<br/>file_report (strict UTF-8 html_text)"]

    TAX["config/report_taxonomy.toml + scripts/report_taxonomy.py<br/>resolve_repo (nexus-data -&gt; export.json; [repos] -&gt; .git check)<br/>resolve_artifact_folder · resolve_repo_report_path · validate_repo_report_rel_path"]

    OH -->|"if folder_name IS NULL: Store.write('state')"| PROG["programs.ensure_folder_name<br/>(set once at birth or CAS from title;<br/>never moved by promote)"]
    PROG --> ST_P[("engine.sqlite3 · state v20 [20/19]<br/>programs.folder_name")]
    OH -->|"report_folder (C-lite paths only;<br/>resolve_report_parent &amp; match_opted_in_dock deleted)"| LOC["scripts/oc_export.py<br/>report_folder · commit_artifact"]
    OH -->|"Store.write('prog') · check_caller -&gt; session_id, socket_ap"| RS["scripts/engine/prog/reports.py · ReportsStore<br/>INSERT: kind, repo, artifact_path REQUIRED<br/>reuse UPDATE: all 5 immutable (ProgConflict)<br/>land_report: COALESCE + ProgConflict (6 legacy NULLs stamp once)"]
    RS --> PR[("engine.sqlite3 · prog.reports v2 [2/1]<br/>prog_reports (+report_kind, repository,<br/>socket_ap, session_id; NULL on history)")]

    OH -->|"nexus-data: MemoryWriter('artifact') -&gt; commit_artifact<br/>other repo: Repo.foreground() single-folder commit"| REPOS[("nexus-data OR declared [repos] Git repo<br/>reports/programs/&lt;folder_name&gt;/&lt;YYYYMM&gt;/&lt;ID&gt;/index.html<br/>reports/standalone/&lt;YYYYMM&gt;/&lt;ID&gt;/index.html<br/>&lt;repo_kind_root&gt;/&lt;relpath&gt; (zero manifest)")]
    OHF -->|"nexus-data: MemoryWriter('repo_report', JSON html_text)<br/>other repo: Repo.foreground() single-file commit"| GW["scripts/memory/gitwriter.py<br/>VALID_KINDS + PURE_GIT_KINDS += 'repo_report'<br/>drain(): elif kind == 'repo_report' -&gt; _apply_repo_report<br/>(_APPLIERS &amp; _paths memory-only invariant unchanged)"]
    GW --> REPOS

    PR --> ROOM["Room.report / Room.reports"]
    ST_P --> ROOM

    DIR["oc.sh export dir [ap:&lt;ID&gt;]<br/>cmd_dir (Store.reader) / Exporter.folder_for"] -->|"Room.report -&gt; (repository, artifact_path)"| ROOM
    PLS["scripts/phone_links_server.py<br/>/r/&lt;ID&gt;/ (per-request Store.reader · ZERO artifact_dir)"] -->|"Room.report -&gt; (repository, artifact_path)"| ROOM
    OH -->|"reuse &amp; land -&gt; (repository, artifact_path)"| ROOM

    DIR & OH & OHF & PLS & GW -->|"ONE repo + path resolver"| TAX
    DIR & PLS -->|"same folder in recorded repo"| REPOS
```
