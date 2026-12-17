# The Desk's ruling store, custody chain (`desk_relays`), and read paths

**Beacon tag:** `opc-desk-rulings`.
**Related diagrams:** [Desk intake and run flow](opc-desk.md) (`opc-desk-delivery`, `opc-memory`), [memory stores](opc-memory.md) (`opc-memory`), [nexus-data export](opc-export.md) (`opc-export`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/desk/{schema,store,fillers}.py` v4 floors 4/4, `scripts/oc_desk.py`, `scripts/engine/room.py`, `transcription-pane/static/*`; `9h` Manager App Desk UI and `[ap:95BZJ7]` removals applied).

Every Desk ruling and its delivering message commit together in **one** `Store.write(("desk", "state"))` transaction under the calling session's `I-3` identity. `desk` schema step 4 drops legacy delivery, proxy, and import-error tables and introduces `desk_relays` with exactly six closed `transfer_kind` values. There is no post-commit sweep, no Docket table, no legacy proxy table, no stateful explanation-claim lifecycle, and no multi-hop answer-revision chain.

## 1. Single-transaction `("desk", "state")` writers, `X18` custodian gate, and `Room` readers

```mermaid
flowchart TB
    subgraph ACTS["Desk CLI & Store Acts · scripts/oc_desk.py + scripts/engine/desk/store.py"]
        A_RUN["oc.sh desk run -> U2-P5 Tx1 + X8 x8_start_run<br/>opens desk_runs(open) + desk_run_items(open) by root"]
        A_RULE["oc.sh desk rule -> Desk.commit_ruling<br/>--deliver answer | to-manager | to-program | recorded<br/>--answer-found · --revises · grill_json<br/>followed synchronously by foreground oc.sh mem ingest --levels 5 --no-embed"]
        A_FATE["oc.sh desk fate -> Desk.record_fate (close | confirm | overrule | wipe)<br/>close/confirm never touch messages;<br/>overrule/wipe with ruling_message_id sends superseding notice desk:fate:<id>:<rev>"]
        A_FIN["oc.sh desk finish -> Desk.finish_run · oc.sh desk run-close -> Desk.close_run<br/>escalate + for_dan_json + desk-cards:<run_id> notice (+ I-8 close on run-close)"]
        A_REL["Desk.record_inbox_relay · Desk.relay_from_primary<br/>writes custody-validated steer + desk_relays(seq)"]
        A_EXP["oc.sh desk explain DR-... (read-only lookup default)<br/>--write-report | --start | --owed: Room.desk_explanations_active (report_ap IS NULL)<br/>-> capture page -> Desk.record_report_ap -> oc_seat.dispatch_two_tx(role='desk-explain')"]
    end

    subgraph TX["Single-Transaction Write Boundary · Store.write(('desk', 'state'))"]
        X18["F6 X18 x18_answer_custodian · 4-Case Custodian Gate<br/>reads desk_relays, desk_run_items, desk_runs & caller via bounded Room queries on tx<br/>admits kind='answer' ONLY for sole custodian:<br/>(A) role:desk -> open desk-run session W · (B) role:primary ·<br/>(C) program:[ap:P] · (D) direct custodian (role:inbox / role:allocator / session)"]
        INS["I-5 core messages.send_message<br/>writes answer, desk:ruling steer/notice, desk-escalate,<br/>desk-cards, or desk:fate superseding notice in the SAME transaction"]
    end

    subgraph TABLES["engine.sqlite3 · desk module v4 (floors 4/4) + core messages"]
        T_RUL[("desk_rulings + desk_ruling_{bodies,notes,evidence,fates}<br/>desk_modes · desk_counters · desk_seq_log<br/>report_ap (post-C7 ONLY) · pre_c7_report (read-only JSON) · legacy_imported")]
        T_RUN[("desk_runs (open | finished | superseded)<br/>desk_run_items (open | done | released; exit: ruled | escalated)")]
        T_CUST[("desk_relays · exact 6 transfer_kind values<br/>inbox_relay · escalate · ruling_to_manager ·<br/>ruling_to_program · primary_relay · primary_revision")]
        T_MSG[("state.messages<br/>answer · desk:ruling · desk-escalate · desk-cards · desk:fate (supersedes)")]
    end

    subgraph READ["One Read Path · Room (I-4) & Kept Desk Readers"]
        R_ROOM["Room.rulings · Room.desk_ruling · Room.desk_run · Room.desk_open_runs<br/>Room.desk_run_items · Room.desk_open_item_for_root · Room.desk_items_for_source<br/>Room.desk_explanations_active (report_ap IS NULL) · Room.desk_relay_for_root<br/>Room.desk_relays_for_message · Room.desk_seq_witness · Room.desk_settled_since<br/>Room.desk_history · Room.desk_changes_since · Room.desk_modes<br/>Room.active_answer_for · Room.answers_for"]
        R_CONS["Consumers:<br/>oc.sh desk status | history | cards | settled | conversation | explain<br/>Unit 9 memory Level-5 ingest · Manager App Desk views (9h landed)"]
    end

    A_RUN --> T_RUN
    A_RULE --> X18 --> INS
    A_FATE --> INS
    A_FIN --> INS
    A_REL --> INS
    A_EXP -->|"Store.write('desk')"| T_RUL
    INS --> T_RUL
    INS --> T_CUST
    INS --> T_MSG
    T_RUL --> R_ROOM
    T_RUN --> R_ROOM
    T_CUST --> R_ROOM
    T_MSG --> R_ROOM
    R_ROOM --> R_CONS
```

## 2. Explanation report path and pre-C7 isolation (`Desk.record_report_ap`)

- **Simple report-page rule (`[ap:95BZJ7]`):** `desk_rulings` carries one `report_ap` column (`NULL` until written) plus read-only `pre_c7_report` JSON for `legacy_imported = 1` rows. `Room.desk_explanations_active` pages `desk_rulings WHERE report_ap IS NULL` over `desk_rulings_explain_owed`.
- **Single writer (`Desk.record_report_ap`):** validates a canonical `[ap:CORE]` handle, sets `report_ap` once (idempotent on exact repeat; refuses `report_ap_already_set` on conflict), advances `ruling_seq`, and never touches `pre_c7_report`.
- **Zero removed machinery:** legacy Docket, Desk sweep, Desk delivery and proxy tables, `mirror_mail`, prose asker/recipient parsers, detached Level-5 ingest, stateful explanation claim/takeover columns, retry rings, and multi-hop answer-revision chains are all deleted.
