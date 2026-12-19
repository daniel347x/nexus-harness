# The Desk's ruling store, custody chain (`desk_relays`), and read paths

**Beacon tag:** `opc-desk-rulings`.
**Related diagrams:** [Desk intake and run flow](opc-desk.md) (`opc-desk-delivery`, `opc-memory`), [memory stores](opc-memory.md) (`opc-memory`), [nexus-data export](opc-export.md) (`opc-export`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Updated in place for Authority Track 2 (`[ap:5PS34L]` rev 6, Pieces 2–6), Mail Range 4A (`[ap:TDTYRZ]` rev 4 Range 4A), and Mail Range 4B (`[ap:TDTYRZ]` rev 4 Range 4B): adds indexed `Room.desk_open_run_for_session` over existing `UNIQUE desk_runs_open_session` feeding ONE core `sessions.active_desk_run` predicate for delegated open non-legacy `desk-run` authority across program resume (`sessions.seat` / `oc_launch`), optimizer (`_require_holder` / `record_pass_event` / `resume_seat`), narrow `CardsStore` `manager`/`desk`-owned Owed closure (Option 2.1a), and routine Allocator directives (`Allocator.commit_directive_and_notify`, Option 5A); converges Desk/Room ruling projection on ONE owner-backed `engine.desk.store.hydrate_rulings` + `ruling_to_dict` (`scripts/engine/desk/{schema,store,fillers,__init__}.py` v4 floors 4/4, `scripts/engine/room.py`, `scripts/memory/desk_records.py`, `transcription-pane/static/desk-history.js`) with honest CLI/memory/App presentation; and completes Range 4B closed-sender Desk write consumers in `Desk.commit_ruling` / `oc_desk.cmd_rule` (`ask_sender_closed` refusal on `deliver='answer'`, non-bouncing `deliver='recorded'` with `NULL` answer/found IDs when no active answer exists and the ask sender is closed, explicit `deliver='to-program'` read-only `Room.recipient_disposition(..., live=False, tx=tx)`, and single answer-chain resolution via `Room.active_answer_for(tx=tx)` with `_active_answer_in_tx` deleted), while `desk` v4 tables, standing `role:*` seats, non-directive Allocator acts, `9h` Manager App Desk UI, and `[ap:95BZJ7]` removals remain unchanged.

Every Desk ruling and its delivering message commit together in **one** `Store.write(("desk", "state"))` transaction under the calling session's `I-3` identity. `desk` schema step 4 drops legacy delivery, proxy, and import-error tables and introduces `desk_relays` with exactly six closed `transfer_kind` values. There is no post-commit sweep, no Docket table, no legacy proxy table, no stateful explanation-claim lifecycle, and no multi-hop answer-revision chain.

## 1. Single-transaction `("desk", "state")` writers, `X18` custodian gate, and `Room` readers

```mermaid
flowchart TB
    subgraph ACTS["Desk CLI & Store Acts · scripts/oc_desk.py + scripts/engine/desk/store.py"]
        A_RUN["oc.sh desk run -> U2-P5 Tx1 + X8 x8_start_run<br/>opens desk_runs(open) + desk_run_items(open) by root"]
        A_RULE["oc.sh desk rule -> Desk.commit_ruling<br/>--deliver answer (refuses ask_sender_closed) | to-manager | to-program (returns Room.recipient_disposition) | recorded (admits closed-sender ask with NULL answer/found IDs when no active answer)<br/>Room.active_answer_for(tx=tx) · --answer-found · --revises · grill_json<br/>followed synchronously by foreground oc.sh mem ingest --levels 5 --no-embed"]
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

    subgraph READ["One Read & Hydration Path · Room (I-4), Kept Desk Readers & Single hydrate_rulings Owner"]
        R_HYD["ONE engine.desk.store.hydrate_rulings(reader, rows) + ruling_to_dict<br/>shared 1-line delegate for Room._hydrate_desk_rulings AND Desk._hydrate<br/>batched PK messages read for non-null answer_message_id/ruling_message_id<br/>zero messages query on NULL IDs · honest state='not known' on missing rows · SQL errors fail closed"]
        R_ROOM["Room.rulings · Room.desk_ruling · Room.desk_run · Room.desk_open_runs · Room.desk_open_run_for_session<br/>Room.desk_run_items · Room.desk_open_item_for_root · Room.desk_items_for_source<br/>Room.desk_explanations_active (report_ap IS NULL) · Room.desk_relay_for_root<br/>Room.desk_relays_for_message · Room.desk_seq_witness · Room.desk_settled_since<br/>Room.desk_history · Room.desk_changes_since · Room.desk_modes<br/>Room.active_answer_for · Room.answers_for · Room.recipient_disposition · Room.ask_obligation"]
        R_CONS["Consumers:<br/>oc.sh desk status | history | cards | settled | conversation | explain (desk_records.render_ruling_record)<br/>Core sessions.active_desk_run (program resume · optimizer · CardsStore Option 2.1a Owed close · Allocator directives Option 5A)<br/>Unit 9 memory Level-5 ingest · Manager App Desk History (desk_history.py + desk-history.js)"]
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
    T_RUL --> R_HYD
    T_MSG --> R_HYD
    R_HYD --> R_ROOM
    T_RUN --> R_ROOM
    T_CUST --> R_ROOM
    T_MSG --> R_ROOM
    R_ROOM --> R_CONS
```

## 2. Explanation report path and pre-C7 isolation (`Desk.record_report_ap`)

- **Simple report-page rule (`[ap:95BZJ7]`):** `desk_rulings` carries one `report_ap` column (`NULL` until written) plus read-only `pre_c7_report` JSON for `legacy_imported = 1` rows. `Room.desk_explanations_active` pages `desk_rulings WHERE report_ap IS NULL` over `desk_rulings_explain_owed`.
- **Single writer (`Desk.record_report_ap`):** validates a canonical `[ap:CORE]` handle, sets `report_ap` once (idempotent on exact repeat; refuses `report_ap_already_set` on conflict), advances `ruling_seq`, and never touches `pre_c7_report`.
- **Single owner-backed ruling hydration (`engine.desk.store.hydrate_rulings` + `ruling_to_dict`, `[ap:TDTYRZ]` rev 4 Range 4A):** Both `Desk._hydrate` and `Room._hydrate_desk_rulings` are one-line delegates to `hydrate_rulings(reader, rows)` (exported from `engine.desk`), giving byte-identical ruling dicts across all five Room ruling verbs (`rulings`, `desk_ruling`, `desk_settled_since`, `desk_history`, `desk_changes_since`) and kept Desk readers. Each 200-row chunk fetches child tables and executes at most one bounded PK query on `messages` when any row carries a non-null `answer_message_id` or `ruling_message_id` (`found_answer_id` is never coerced into `sent`, `NULL` IDs run zero `messages` queries, missing linked rows project honest `state='not known'`, real SQL errors propagate and fail closed as `unknown_coverage` in `Room`, `sent.at` is derived strictly from non-null `passed_at`, and `sent.returned_why` appears only when set). `scripts/memory/desk_records.py::render_ruling_record` and `transcription-pane/static/desk-history.js::sentText`/`times` render real `state`, `M-<message_id>`, `returned_why`, `(not known)`, and `deliver='recorded'` disposition while preserving `to-dan` and legacy pre-C7 wording.
- **Closed-sender ask disposition and single answer-chain consumer (`Desk.commit_ruling` / `oc_desk.cmd_rule`, `[ap:TDTYRZ]` rev 4 Range 4B):** Active answers resolve solely through `Room.active_answer_for(tx=tx)` (`_active_answer_in_tx` deleted). Inside `commit_ruling`, `root["sender"]` is read strictly via `Room.session(..., tx=tx, live=False)` (never guessing death on absent/non-session senders or silently redirecting `kind='answer'`). On `deliver='answer'` (initial or CQ-2 revision), a sender with `close_requested_at IS NOT NULL` refuses `ask_sender_closed` before allocating `ruling_id` or inserting any message, keeping the item open (`oc_desk.cmd_rule` surfaces structured `details` and explicit `--deliver to-program | to-manager | recorded` choices). On `deliver='recorded'` for an ask, existing active-answer rules stay intact; when no active answer exists (including after a bounced `returned` answer) and the sender is closed, omitting `--answer-found` commits `deliver='recorded'` with `NULL` answer/found/ruling IDs, zero manufactured messages, retry-fingerprint parity, and `sender_closed=True` metadata (moving `Room.ask_obligation` to Priority 5 `recorded_sender_closed` while preserving returned-answer evidence separately; a bogus `--answer-found` or an open/non-session sender still refuses `answer_not_found`). Explicit `deliver='to-program'` attaches read-only `recipient_disposition` via `Room.recipient_disposition(target_seat, delivery=sent_msg["delivery"], live=False, tx=tx)`.
- **Zero removed machinery:** legacy Docket, Desk sweep, Desk delivery and proxy tables, `mirror_mail`, prose asker/recipient parsers, detached Level-5 ingest, stateful explanation claim/takeover columns, retry rings, multi-hop answer-revision chains, duplicated Desk/Room ruling hydrators, and `desk/store._active_answer_in_tx` are all deleted.
