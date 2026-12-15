# The Desk's ruling store, custody chain (`desk_relays`), and read paths

**Beacon tag:** `opc-desk-rulings`.
**Related diagrams:** [Desk intake and run flow](opc-desk.md) (`opc-desk-delivery`, `opc-memory`), [memory stores](opc-memory.md) (`opc-memory`), [nexus-data export](opc-export.md) (`opc-export`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): F6 LOCK `[ap:HFMW0X]` (`CH-F6-1` `X18`, `desk_runs`/`desk_run_items`/`desk_relays`) and Unit 8 LOCK `[ap:22G3A3]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

Every Desk ruling and its delivering message commit together in **one** `Store.write(("desk", "state"))` transaction under the calling session's `I-3` identity. There is no post-commit sweep, no mirror loop, no Docket table, and no legacy proxy table.

## 1. Single-transaction `("desk", "state")` writers, `CH-F6-1` (`X18`), and Room readers

```mermaid
flowchart TB
    subgraph ACTS["Desk CLI & Store Acts · scripts/oc_desk.py + scripts/engine/desk/store.py"]
        A_RUN["oc.sh desk run -> Desk.start_run (X8)<br/>opens desk_runs + desk_run_items by root"]
        A_RULE["oc.sh desk rule -> Desk.commit_ruling<br/>--deliver answer | to-manager | to-program<br/>--answer-found · --revises · grill: {used, proxy_session, rounds}<br/>followed synchronously by foreground oc.sh mem ingest --levels 5 --no-embed"]
        A_FATE["Desk.record_fate (confirm | overrule | close | wipe)<br/>writes fate + withdrawal/overrule desk_relays row"]
        A_FIN["oc.sh desk finish -> Desk.finish_run<br/>escalate + --for-dan + desk-cards + marks explanations owed<br/>then runs oc.sh desk explain --write-report"]
        A_REL["oc.sh inbox relay · oc.sh desk relay<br/>writes custody-validated steer + desk_relays(seq)"]
        A_EXP["oc.sh desk explain DR-... (read-only lookup default)<br/>--write-report opt-in: claim_explanation -> point.capture (report_ap)<br/>-> U2-P5 desk-explain -> attach_explanation -> --record-done | restart"]
    end

    subgraph TX["Single-Transaction Write Boundary · Store.write(('desk', 'state'))"]
        X18["CH-F6-1 (X18) · Answer-Obligation Gate<br/>REQUIRED whenever 'desk' is statically 'kept' (Rule 7)<br/>reads desk_relays custody + Room.active_answer_for (bound 100)<br/>admits send_message(kind='answer') ONLY for sole custody owner"]
        INS["I-5 Mail.send / insert_answer<br/>writes answer:root / revN or desk:ruling steer/notice<br/>in the SAME transaction as desk_* rows"]
    end

    subgraph TABLES["engine.sqlite3 · desk module tables + core messages"]
        T_RUL[("desk_rulings + desk_fates + desk_modes<br/>ruling_id · grill JSON · explain_state<br/>report_ap (post-C7 ONLY) · pre_c7_report (display only)")]
        T_RUN[("desk_runs + desk_run_items<br/>run lifecycle · per-root item tracking")]
        T_CUST[("desk_relays · custody chain<br/>inbox_relay · ruling_to_manager · ruling_to_program<br/>escalate · fate_overrule · primary_relay · primary_revision")]
        T_MSG[("state.messages<br/>answer:root · revN · desk:ruling · desk-cards")]
    end

    subgraph READ["One Read Path · Room (I-4) & Kept Desk Readers"]
        R_ROOM["Room.rulings · Room.desk_run · Room.desk_open_runs<br/>Room.desk_run_items · Room.desk_open_item_for_root<br/>Room.desk_items_for_source · Room.desk_explanations_active<br/>Room.desk_relay_for_root · Room.desk_relays_for_message<br/>Room.active_answer_for · Room.answers_for (bound 100)"]
        R_KEEP["Kept read-only Desk queries (via Room):<br/>settled_since · history · ruling_by_id<br/>changes_since · seq_witness · get_modes"]
        R_CONS["Consumers:<br/>oc.sh desk status | history | cards | settled | conversation | explain<br/>Unit 9 memory Level-5 ingest · Manager App program_bar & /api/desk/explain"]
    end

    A_RUN --> T_RUN
    A_RULE --> X18 --> INS
    A_FATE --> X18
    A_FIN --> INS
    A_REL --> INS
    A_EXP --> T_RUL
    INS --> T_RUL
    INS --> T_CUST
    INS --> T_MSG
    T_RUL --> R_ROOM
    T_RUN --> R_ROOM
    T_CUST --> R_ROOM
    T_MSG --> R_ROOM
    R_ROOM --> R_KEEP --> R_CONS
```

## 2. Explanation report state machine (`oc.sh desk explain`)

```mermaid
stateDiagram-v2
    [*] --> owed: desk finish (post-C7 rulings) or --start on null/carried
    owed --> claimed: claim_explanation (writes I-9 witness; captures report_ap if NULL)
    claimed --> started: U2-P5 spawns role=desk-explain + attach_explanation CAS
    claimed --> owed: transient F1/F3 refusal (+ desk-retry:explain:T ring) or dead-claimer takeover
    started --> done: worker runs oc.sh desk explain DR-... --record-done (M1 target only)
    started --> owed: --owed restart when explain_session closed or I-9 gone (attempt+1, reuses report_ap)
    done --> owed: explicit --write-report --again (attempt+1, reuses report_ap)
```

- **Pre-C7 cohort isolation:** pre-C7 rulings migrate to `carried` with `pre_c7_report` display-only (`status` prints both state and pre-C7 page). No post-C7 explanation attempt adopts or writes a `pre_c7_report` page; `claim_explanation`'s `point.capture` is the sole writer of `report_ap` (passing zero record-kind metadata per Dan `[ap:ERM79I]`).
- **Deleted whole:** `engine/dk/**` (Docket), `engine/desk/sweep.py`, `desk_deliveries`, legacy Grill Me proxy tables, `mirror_mail`, `_canonical_asker`/`_canonical_recipient` prose parsers, `require_live`/`CutoverNotLive`, and detached Level-5 ingest spawning.
