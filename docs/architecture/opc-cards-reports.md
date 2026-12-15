# Program cards, stop verb, pause, seal (`X7`/`CH-W`), promote, and HTML reports

**Beacon tags:** `opc-cards-reports`, `opc-html-report`.
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [Workflowy archiving](opc-archive.md) (`opc-archive`), [nexus-data export](opc-export.md) (`opc-export`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 5 LOCK `[ap:98SM36]` (`5d`/`5h`/`5e` built), `chrsw-b` LOCK `[ap:G9N051]` (`CH-W` `X7`/`X5`), F1+F3 LOCK `[ap:8F4HCI]` (`("alloc", "state")` seal pair), F5+F8 LOCK `[ap:TH5013]` (loud `node.freeze`/`pin_node`), and Dan `[ap:ERM79I]`. App Seal button `admitting_door` is explicitly marked `PENDING F4`. Pending `10d` final source-edge check against merged `d2/part2` tip.

Unit 5 owns the stop verb (`oc_card.py`), program pause (`oc_pause.py`), single-act seal (`oc_seal.py`), promotion (`oc_promote.py`), one-way card rendering (`ProgramCards.sync`), pure HTML report store (`oc_html.py` / `ReportsStore`), and syntax-only `oc_records_check.py`. Workflowy is strictly a one-way display surface for cards and reports — zero state is read back from Workflowy.

## 1. Stop verb, pause, seal (`X7` + `CH-W`), promote, cards, and HTML reports

```mermaid
flowchart LR
    S["Session Caller (I-3 check_caller + holds)"]
    AP["Manager App (app:oc-manager-app, I-3)<br/>Seal press admitting_door: PENDING F4"]

    S -->|"oc.sh card --done|--partial|--failed|--halted|--waiting|--handoff<br/>--covers M [--close] [--pin]"| OC["oc_card.main (U5-P1)"]
    OC -->|"I-7 stop(): cover, stance, finish notice, X5 (CH-W clears program_waits<br/>on non-sealing done-stop when holds(tx, caller, program:P));<br/>quick lead --done: I-11 auto-seal; own close (--close / close_on_done)"| ST[("engine.sqlite3<br/>programs · sessions · messages<br/>alloc_* · operations.program_waits")]
    OC -->|"after commit: oc_seal.finish(seal) / I-8 closes (own last)"| ENG["Unit 3 engine stop"]
    OC -. "--pin (with --halted): loud U7-P2 pin_node" .-> WF[("Workflowy<br/>one-way display only")]

    S -->|"oc.sh pause --until|--forever [--why --ref] | --clear"| OP["oc_pause (U5-P3)"]
    AP -->|"pause"| OP
    OP -->|"I-11 set_pause"| ST
    OP -->|"after commit: ProgramCards.sync (no seat; zero root-note mirror)"| PC["program_cards / CardsStore (U5-P7)"]

    S -->|"oc.sh seal [ap:P]"| SEAL["oc_seal.seal (U5-P4)"]
    AP -->|"Seal press (admitting_door: PENDING F4)"| SEAL
    RS["oc.sh room seal (Unit 2)"] --> SEAL
    SEAL -->|"I-11 seal: lifecycle='sealed', return waiting, X6 closes, end tenures,<br/>X7: ('alloc','state') Allocator.on_program_sealed + CH-W DELETE program_waits"| ST
    SEAL -->|"oc_seal.finish: I-8 stop returned cohort ONLY, own last"| ENG

    S -->|"oc.sh promote [ap:P]"| OPR["oc_promote (U5-P5 · quick -> full)"]
    OPR -->|"I-11 promote"| ST

    S -->|"oc.sh card [ap:P] text / Owed"| PC
    S -->|"oc.sh html open | land (--program, --words)"| OH["oc_html / ReportsStore (U5-P11)<br/>I-3 checked inside each write"]
    PC & OH -->|"Store.write('prog')"| PR[("prog_cards (single schema, no kind)<br/>prog_owed · prog_reports")]
    OH -->|"after commit: ProgramCards.sync (report lines from Room.reports)"| PC
    PC -. "card page: whole render, one way" .-> WF
    SEAL & OH -. "read_note + NEXUS search/replace on own region<br/>(report head, human line, board row); never read back" .-> WF
    SEAL -. "seal account: capture, one way (zero record-kind metadata)" .-> WF

    RC["oc_records_check.py (U5-P6)<br/>YAML syntax of caller-named handles ONLY"] -.-> WF
    LDG["oc_ledger.py (pure)"] -. "read-only" .-> PR
```

## 2. Single-schema stores and deleted modules

- **Kept/rebuilt modules:** `scripts/oc_card.py`, `scripts/program_cards.py`, `scripts/oc_pause.py`, `scripts/oc_seal.py`, `scripts/oc_promote.py`, `scripts/oc_html.py`, `scripts/oc_records_check.py`, `scripts/oc_ledger.py`, `scripts/engine/prog/{store,cards,reports}.py`, `scripts/oc_baton_publish.py` (one-time C7 7b publisher, deleted at C7 step 11).
- **Deleted whole:** `engine/prog/{bookkeeping,rows,migrate,cards_migrate,bookkeeping_migrate}.py`, `scripts/oc_seal_ledger.py`, `scripts/oc_policy.py`, `prog_cards.kind` / `CardsNotMigrated`, `prog_meta`, `last_rendered_sha256`, `oc_pause.write_block` root-note mirrors, `oc_seal.quiescence` / detached archive spawns, `oc_html` Workflowy ancestor/scry/tag scrapes, and all retired record-kind metadata (`[ap:ERM79I]`).
