# Program cards, stop verb, pause, seal (`X7`/`CH-W`), promote, and HTML reports

**Beacon tags:** `opc-cards-reports`, `opc-html-report`.
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [Workflowy archiving](opc-archive.md) (`opc-archive`), [nexus-data export](opc-export.md) (`opc-export`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_{card,pause,seal,promote,html,records_check,ledger}.py`, `scripts/program_cards.py`, `scripts/engine/prog/{store,cards,reports}.py`, `scripts/engine/app/pairings.py` `is_dan_door`, `scripts/engine/operations/fillers.py` `X5`/`X7`, `scripts/engine/alloc/fillers.py` `X7`, `transcription-pane/static/*`; `9h` App UI, Wave 26 `oc_seal.py` `_stop_session_engine` routing, `[ap:95BZJ7]`, and `[ap:ERM79I]` applied).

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
