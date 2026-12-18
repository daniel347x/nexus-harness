# Program cards, stop verb, pause, seal (`X7`/`CH-W`), promote, and HTML reports

**Beacon tags:** `opc-cards-reports`, `opc-html-report`.
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [programs](opc-programs.md) (`opc-programs`), [boom](opc-boom.md) (`opc-boom`), [Workflowy archiving](opc-archive.md) (`opc-archive`), [nexus-data export](opc-export.md) (`opc-export`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Writer and one-way sync coverage (§1–§2) replaced whole against merged `2a578068a` source (`scripts/oc_{card,pause,seal,promote,html,records_check,ledger}.py`, `scripts/program_cards.py`, `scripts/engine/prog/{store,cards,reports}.py`, `scripts/engine/app/pairings.py` `is_dan_door`, `scripts/engine/operations/fillers.py` `X5`/`X7`, `scripts/engine/alloc/fillers.py` `X7`, `transcription-pane/static/*`; `9h` App UI, Wave 26 `oc_seal.py` `_stop_session_engine` routing, `[ap:95BZJ7]`, and `[ap:ERM79I]` applied). Current card read and projection seam (§3) grounded against `019f4860e` source (`scripts/program_cards.py`, `scripts/oc_card.py`, `scripts/oc_view_now.py`, `transcription-pane/pane_program_cards.py`, `transcription-pane/server.py`, `scripts/engine/room.py`, `scripts/engine/prog/cards.py`).

Unit 5 owns the stop verb (`oc_card.py`), program pause (`oc_pause.py`), single-act seal (`oc_seal.py`), promotion (`oc_promote.py`), one-way card rendering (`ProgramCards.sync`), pure HTML report store (`oc_html.py` / `ReportsStore`), and syntax-only `oc_records_check.py`. Manager App Seal and Pause presses (`9h` frontend) are admitted strictly through F4's Dan-door predicate (`engine/app/pairings.py:is_dan_door`). Non-OpenCode engine stops during `oc_seal.finish` route through `oc_seat._stop_session_engine`. Workflowy is strictly a one-way display surface for cards and reports — zero state is read back from Workflowy.

## 1. Stop verb, pause, seal (`X7` + `CH-W`), promote, cards, and HTML reports

```mermaid
flowchart LR
    S["Session Caller (I-3 check_caller + holds)"]
    AP["Manager App (app:oc-manager-app, I-3 · 9h UI landed)<br/>admitted via engine/app/pairings.py is_dan_door:<br/>cloudflare_access:<email> | paired:<credential_id>"]

    S -->|"oc.sh card --done|--partial|--failed|--halted|--waiting|--handoff<br/>--covers M [--close] [--pin]"| OC["oc_card.main (U5-P1)"]
    OC -->|"I-7 stop(): cover, stance, finish notice, F8 X5 (clears program_waits<br/>on non-sealing done-stop when holds(tx, caller, program:P));<br/>quick lead --done: I-11 auto-seal; own close (--close / close_on_done)"| ST[("engine.sqlite3<br/>programs · sessions · messages<br/>alloc_* · operations.program_waits")]
    OC -->|"after commit: oc_seal.finish(seal) / oc_seat._stop_session_engine (own last)"| ENG["Unit 3 engine stop"]
    OC -. "--pin (with --halted): loud U7-P2 pin_node" .-> WF[("Workflowy<br/>one-way display only")]

    S -->|"oc.sh pause --until|--forever [--why --ref] | --clear"| OP["oc_pause (U5-P3)"]
    AP -->|"pause"| OP
    OP -->|"I-11 set_pause"| ST
    OP -->|"after commit: ProgramCards.sync (no seat; zero root-note mirror)"| PC["program_cards / CardsStore (U5-P7)"]

    S -->|"oc.sh seal [ap:P]"| SEAL["oc_seal.seal (U5-P4)"]
    AP -->|"Seal press (is_dan_door verified; door passed to seal account)"| SEAL
    RS["oc.sh room seal (Unit 2)"] --> SEAL
    SEAL -->|"Store.write(seal_write_modules()): lifecycle='sealed', return waiting,<br/>X6 purge pending, end tenures, F3 X7 Allocator.on_program_sealed,<br/>F8 X7 DELETE operations.program_waits"| ST
    SEAL -->|"oc_seal.finish: record landed writes, oc_seat._stop_session_engine<br/>for returned non-OpenCode cohort & OpenCode stop, own last"| ENG

    S -->|"oc.sh promote [ap:P]"| OPR["oc_promote (U5-P5 · quick -> full)"]
    OPR -->|"I-11 promote"| ST

    S -->|"oc.sh card [ap:P] text / Owed"| PC
    S -->|"oc.sh html open | land (--program, --words)"| OH["oc_html / ReportsStore (U5-P11)<br/>I-3 checked inside each write"]
    PC & OH -->|"Store.write('prog')"| PR[("prog_cards · prog_owed · prog_owed_owners<br/>prog_reports · prog_report_briefs · prog_report_links")]
    OH -->|"after commit: ProgramCards.sync (report lines from Room.reports)"| PC
    PC -. "card page: whole render, one way" .-> WF
    SEAL & OH -. "read_note + NEXUS search/replace on own region<br/>(report head, human line, board row); never read back" .-> WF
    SEAL -. "seal account: capture, one way" .-> WF

    RC["oc_records_check.py (U5-P6)<br/>YAML syntax of caller-named handles ONLY"] -.-> WF
    LDG["oc_ledger.py (pure)"] -. "read-only" .-> PR
```

## 2. Single-schema stores and retired modules (`2a578068a`)

- **Kept/rebuilt modules:** `scripts/oc_card.py`, `scripts/program_cards.py`, `scripts/oc_pause.py`, `scripts/oc_seal.py` (routes non-OpenCode `stop_session_engine` through `oc_seat._stop_session_engine`), `scripts/oc_promote.py`, `scripts/oc_html.py`, `scripts/oc_records_check.py`, `scripts/oc_ledger.py`, `scripts/engine/prog/{store,cards,reports}.py`, `scripts/oc_baton_publish.py` (one-time C7 7b publisher, deleted at C7 step 11).
- **Door admission (`[ap:95BZJ7]` + `9h` UI):** `is_dan_door` (`cloudflare_access:<email>` | `paired:<credential_id>`) gates App Seal presses and passes `door` into `oc_seal.seal` / `oc_seal.finish` (display-only `close_door`/`sealed_door` columns stay removed).
- **Deleted whole:** legacy bookkeeping/rows/migration modules, `scripts/oc_seal_ledger.py`, `scripts/oc_policy.py`, `prog_cards.kind` / `CardsNotMigrated`, `prog_meta`, `last_rendered_sha256`, pause root-note mirrors, seal quiescence/archive spawns, HTML Workflowy tag/ancestor scrapes, and retired Workflowy type-label metadata (`[ap:ERM79I]`).

## 3. Current card read and projection seam (Before · `019f4860e`)

`prog_cards`, `prog_owed` (`ON DELETE CASCADE` to `prog_cards`), and `prog_reports*` carry **zero foreign key** to `programs(id)` (`scripts/engine/prog/cards.py:30-58`), so retained historical cards can exist without a current `programs` row. On current `019f4860e` source, card reads split across **two divergent paths** over `Room` (`scripts/engine/room.py`):

1. **Shared loader (`scripts/program_cards.py` `ProgramCards.load` / `.all`):** reads untruncated Owed and Reports (with `briefs`), then calls `room_data(room.program(handle, live=False))` **without `missing=True`** (`program_cards.py:358`), raising `StateRefused("not_found")` whenever no `programs` row exists — crashing `oc.sh card --show`, `ProgramCards.all()`, and `oc.sh view` (`program_rows`, `starred_beyond`, `_named_row`, `history_rows`).
2. **Second direct App reader (`transcription-pane/pane_program_cards.py` `_card`):** bypasses `ProgramCards.load()` and calls `Room.card()` + `typed_card()` directly (`pane_program_cards.py:62-65`), inheriting `Room.card()`'s hardcoded `owed` cap (`limit=100`) and `reports` cap (`limit=10`, no `prog_report_briefs`, so writing-report `by` is always `None`); `_entry()` skips `display_card()` when `row is None` (`:70-73`), and `progress()` (`:146-159`) performs **no `Room.program` read and no `display_card()` call**.

```mermaid
flowchart LR
    subgraph CLI_VIEW["CLI & View Readers (via ProgramCards.load · CRASH on absent programs row)"]
        OCC["oc.sh card [ap:P] --show [--json]<br/>scripts/oc_card.py:run (:560-578, :668-679)<br/>calls ProgramCards(store=active_store).load(prog_id)<br/>main() catches StateRefused -> exit 1"]
        VIEW["oc.sh view (bare / -v / named / History)<br/>scripts/oc_view_now.py<br/>program_rows (:789) · starred_beyond (:1038)<br/>_named_row (:1379) · history_rows (:1458 -> roots or {})<br/>+ fill_kinds (:632 rejects no_program & not_recorded)<br/>+ _classify_program (:747 emits 'idle' when info=None & result empty)"]
        FIND["oc.sh view --find<br/>scripts/oc_view_find.py:room_programs (:228-265)<br/>iterates Room.programs(include_sealed=True) -> ProgramCards.load (existing programs rows only)"]
    end

    subgraph LOADER["Path A · Shared Card Loader · scripts/program_cards.py"]
        LOAD["ProgramCards.load(root, strict=False, store=None, room=None) (:347-362)<br/>& ProgramCards.all() (:364-373 loops Room.program_cards -> self.load)<br/>& ProgramCards._mirror() (:388-401 calls self.load; requires Room.program if card=None)<br/>room_data / room_items (:113-124, no envelope-shape guard)<br/>1) Room.card(H) missing=True -> None if absent<br/>2) Room.owed(limit=_ALL_ROWS) + Room.reports(include_also=True, include_briefs=True)<br/>3) Room.program(H, live=False) WITHOUT missing=True -> CRASH StateRefused('not_found')"]
        TYPED["typed_card(row, owed, reports) (:143-188)<br/>projects prose, Owed, Reports (briefs -> writing 'by')"]
        DISP["display_card(card, program=None) (:278-287)<br/>attaches pause_line, shows, title only if program is not None<br/>(no program_row_present field)"]
    end

    subgraph APP["Path B · Second Direct Card Reader · transcription-pane/pane_program_cards.py"]
        SRV["server.py:_program_cards_route (:3029-3039)<br/>opens request-scoped serialized Room via request_room(self)"]
        SNAP["snapshot(room) (:110-128 · GET /api/program-cards)<br/>drain_programs(include_sealed=True) + _starred -> _card -> _entry"]
        PCARD["program_card(room, core) (:131-137 · ?core=)<br/>_optional_data(Room.program) + _card + _starred -> _entry"]
        PROG["progress(room, cores) (:146-159 · /progress)<br/>calls _card(room, core) ONLY (ZERO Room.program read · ZERO display_card)"]
        ACARD["_card(room, core) (:62-65) · BYPASSES ProgramCards.load<br/>_optional_data(Room.card) -> typed_card(data) directly<br/>inherits Room.card caps (100 owed · 10 reports · no briefs -> writing by=None)"]
        AENTRY["_entry(core, row, card) (:68-82)<br/>row is None -> raw card (SKIPS display_card)<br/>row is not None -> display_card(card, row)"]
    end

    subgraph ROOM["Single Read Authority · Room (I-4 · scripts/engine/room.py)"]
        RC["Room.card(H) (:5103-5116)<br/>prog_cards PK + _attach_program_kind (no_program/not_recorded -> kind=None)<br/>+ TRUNCATED owed (limit=100) + TRUNCATED reports (limit=10, NO briefs)"]
        RCALL["Room.program_cards / .cards (:5125-5194)<br/>Room.owed(limit=_ALL_ROWS) (:5197-5216)<br/>Room.reports(include_also=True, include_briefs=True) (:5251-5296)"]
        RP["Room.program(H, live=...) (:1212-1236) -> dict | not_found<br/>Room.programs(include_sealed=True) (:1270-1368)<br/>Room.program_kind(H) (:1245-1261) -> kind | no_program | not_recorded"]
    end

    OCC & VIEW & FIND --> LOAD
    LOAD -->|"missing=True"| RC
    LOAD -->|"full Owed & Reports+briefs"| RCALL
    LOAD -->|"NO missing=True -> StateRefused if absent"| RP
    LOAD --> TYPED --> DISP
    VIEW -. "program_rows / starred_beyond / _named_row / fill_kinds" .-> RP

    SRV --> SNAP & PCARD & PROG
    SNAP -->|"drain_programs"| RP
    PCARD -->|"Room.program (not_found -> None)"| RP
    SNAP & PCARD --> ACARD --> AENTRY
    PROG -->|"no Room.program read"| ACARD
    ACARD -->|"truncated direct read"| RC
    ACARD --> TYPED
    AENTRY -. "only when row is not None" .-> DISP
```

| Current seam / caller (`019f4860e`) | Actual `Room` reads | Current behavior when `programs` row is absent | Other current divergence / defect |
|---|---|---|---|
| `scripts/program_cards.py` `ProgramCards.load` (`:347-362`), `.all` (`:364-373`) | `Room.card` (`missing=True`), `Room.owed(_ALL_ROWS)`, `Room.reports(include_also=True, include_briefs=True, _ALL_ROWS)`, `Room.program(live=False)` (no `missing=True`) | **Crashes** (`StateRefused: not_found`) at `:358` | Unused `strict=False`; `room_data`/`room_items` (`:113-124`) do not guard malformed `{"ok": True, "data": None}` envelopes; `display_card` (`:278-287`) has no `program_row_present` field |
| `scripts/oc_card.py` `run` (`:560-578`, `:668-679`) | Via `ProgramCards(store=active_store).load` | **Crashes** (`card: not_found: program not found`, exit 1) | Label fallback (`:576, 678, 692`) duplicates `[ap:P]` (`📇 Card · [ap:P] · [ap:P]`) when `title` is absent |
| `scripts/oc_view_now.py` `program_rows` (`:789`), `starred_beyond` (`:1038`), `_named_row` (`:1379`), `history_rows` (`:1458`), `fill_kinds` (`:632`), `_classify_program` (`:747`) | `Room.programs` / `Room.program` / `Room.marks` / `Room.program_kind` + `ProgramCards().load` | **Crashes** bare `oc.sh view` (`starred_beyond`) and named `oc.sh view "[ap:P]"` (`_named_row` then `fill_kinds`); `history_rows` passes `info={}` | Duplicate `Room.program` reads; `fill_kinds:632` rejects `no_program` and `not_recorded`; `_classify_program:747` emits `"idle"` when `info is None` and `result_state` is empty |
| `transcription-pane/pane_program_cards.py` `_card` (`:62-65`), `_entry` (`:68-82`), `snapshot` (`:110-128`), `program_card` (`:131-137`), `progress` (`:146-159`) | Direct `Room.card()` + `typed_card()` (`_card`); `drain_programs(include_sealed=True)` (`snapshot`); `Room.program` (`program_card`); **none** (`progress`) | Does **not** crash (`snapshot`/`program_card` pass `row=None`; `progress` reads no program row) | Bypasses `ProgramCards.load()` — inherits `Room.card()` 100-owed / 10-report cap and missing `briefs` (writing-report `by=None`); `_entry` skips `display_card` when `row is None`; `_optional_data` (`:39-45`) coerces `{"ok": True, "data": None}` to `None` |
| Other direct `Room.card` callers (context only) | `manager-v2/reader.py:program_card` (`:1048-1075`), `oc_engage.py:_read_card_and_owed` (`:159-171`), `oc_export.py:449`, `oc_room.py:1112` | V2 returns `404 not_found` and `oc_engage.read_program` (`:183-186`) returns `not_found` (`Room.program` checked first); `oc_room` / `oc_export` read `Room.card` directly | Outside the shared `ProgramCards.load` / V1 card-projection seam |
