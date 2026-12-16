# Program Core: managed vs. unmanaged plane, `state` tables, `prog.*`, `Room`, and `C3` step/loads

**Beacon tags:** `opc-program-core`, `opc-room-api`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Workflowy archiving](opc-archive.md) (`opc-archive`).
**Status:** Replaced whole against joined `346e1db56` source (`scripts/engine/state/{schema,programs,sessions,messages,cutover,cohort,process}.py`, `scripts/engine/prog/{schema,store,cards,reports}.py`, `scripts/engine/room.py`, `scripts/oc_step.py`, `scripts/conductor_loads.py`; Dan `[ap:ERM79I]` & SkyView `[ap:GWFTUU]` rev 5 applied). Consumer-pending for `10d`: `C1` `oc_room.py` (`2f`/`2q` CLI updates) and `O3` Boom client.

By SkyView `[ap:GWFTUU]` rev 5, a program's own internal Workflowy records (briefs, specs, working notes, results) remain **unmanaged** so programs run on their own; everything needed to **manage** programs externally has **one** ground truth in `engine.sqlite3` (`state` + `prog` modules) read strictly through `Room` (`I-4`). Per Dan `[ap:ERM79I]`, there is **zero** `records` table and **zero** record-type metadata parameter on Workflowy calls.

## 1. Core `state` writers, `prog.*` stores, `C3` step/loads, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph CALLERS["Joined Program-Core Callers (C1 oc_room.py & O3 Boom pending 10d)"]
        LIFE["Birth & Lifecycle CLIs<br/>oc_launch · oc_quick · oc_card · oc_pause · oc_seal · oc_promote · oc_html"]
        C3["C3 Joined Step & Loads (727400dbd)<br/>scripts/oc_step.py (page-blind --return --jobs-file keyed dispatch)<br/>scripts/conductor_loads.py (pure U3 v1 manifest selection & summary_card)"]
        CUT["One-Time C7 Cutover · scripts/engine/state/cutover.py<br/>apply_7a · apply_7b · apply_7c (count_remaining_baton_rows)"]
    end

    subgraph CORE["Core state Module (v5) · scripts/engine/state/{programs,sessions,messages}.py"]
        W_PROG["programs.py (I-11)<br/>birth · declare_kind · promote · set_exclusions · set_pause ·<br/>declare_notes_ap · set_pointers · set_stance · seal · reopen · set_export_opt_out"]
        W_SESS["sessions.py (I-3 / I-7 / I-8 / X11)<br/>check_caller · holds · owes_work · pre_effect_start · start · seat ·<br/>stop · request_close · recovery_work · next_generation · clear_run_scope_after_drain"]
        W_MSG["messages.py (I-5)<br/>insert_message · send_message · root_of · carry · notice ·<br/>mark_restored · drop_body · withdraw_waiting · resolve_not_known"]
        T_CORE[("engine.sqlite3 · state tables<br/>programs (22 cols) · sessions (48 cols) · messages · cutover<br/>(ZERO records table [ap:ERM79I])")]
    end

    subgraph PROG["Kept prog Modules · scripts/engine/prog/"]
        T_REC[("prog.records (v3 · floors 3/3 · prog_records)<br/>strictly 7 EXTENDED_KINDS:<br/>archive_cut · dev_artifact · dev_artifact_cleanup ·<br/>curation_checkpoint · tether · carry_container · launch_clearance<br/>(8 cut control-plane kinds & prog_meta dropped)")]
        T_CRD[("prog.cards (v2): prog_cards · prog_owed · prog_owed_owners<br/>prog.reports (v1): prog_reports · prog_report_{briefs,links}<br/>prog.boom (v2): prog_boom_* (O3 client pending 10d)")]
    end

    subgraph READ["One Read Path & Unmanaged Workflowy Boundary"]
        ROOM["Room (I-4 · scripts/engine/room.py)<br/>Room.program · Room.program_kind · Room.programs<br/>Room.session · Room.open_sessions · Room.seat · Room.seat_holders<br/>Room.prog_records · Room.card · Room.cards · Room.owed · Room.reports"]
        WF["Workflowy (unmanaged program records · one-way card/report display)<br/>StageConfiguration · specs · briefs · results stay program-internal;<br/>managed state is NEVER scraped from Workflowy titles or tags"]
    end

    LIFE --> W_PROG
    LIFE --> W_SESS
    LIFE --> W_MSG
    LIFE --> T_CRD
    C3 --> W_SESS
    C3 --> W_MSG
    CUT --> T_CORE
    W_PROG --> T_CORE
    W_SESS --> T_CORE
    W_MSG --> T_CORE
    T_CORE --> ROOM
    T_REC --> ROOM
    T_CRD --> ROOM
    LIFE -. "one-way display only" .-> WF
```

## 2. Retired Program-Core machinery (`346e1db56`, `[ap:ERM79I]`)

- **Deleted whole:** `scripts/engine/meta/**`, legacy program bookkeeping and row modules, `prog_meta`, all 8 retired control-plane kinds in `prog_records` (`wait`, `milestone`, `stop`, `resume`, `seal`, `seal_request`, `pause`, `program_config`), and any `records` table or Workflowy type-label metadata (`[ap:ERM79I]`).
- **Pending `10d`:** `C1` `oc_room.py` (`2f`/`2q` CLI updates) and `O3` Boom client rebuild.
