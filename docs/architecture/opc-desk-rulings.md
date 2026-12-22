# The Desk's ruling store, custody chain (`desk_relays`), and read paths

**Beacon tag:** `opc-desk-rulings`.
**Related diagrams:** [Desk intake and run flow](opc-desk.md) (`opc-desk-delivery`, `opc-memory`), [memory stores](opc-memory.md) (`opc-memory`), [nexus-data export](opc-export.md) (`opc-export`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Joined lifecycle After view, [ap:40QKKD] rev 6 ([ap:ZRARMH]). Preserve Desk v4 tables, the single owner-backed ruling hydration path, X18 custody, exact retries and delegated Desk-run authority. The sender refusal reads purged deletion; stopped sessions remain resumable, and stored non-session asks can be recorded without an answer.

Every Desk ruling and its delivering message commit together in **one** `Store.write(("desk", "state"))` transaction under the calling session's `I-3` identity. `desk` schema step 4 drops legacy delivery, proxy, and import-error tables and introduces `desk_relays` with exactly six closed `transfer_kind` values. There is no post-commit sweep, no Docket table, no legacy proxy table, no stateful explanation-claim lifecycle, and no multi-hop answer-revision chain.

**Lifecycle After:** [ap:40QKKD] rev 6 replaces the closed-sender distinction
below with the stored purge fact. Stopped askers receive answers and wake.
Only `purged` produces `ask_sender_deleted` or `recorded_sender_deleted`.
Incoming `lifecycle-unsettled:S:g:reason` items use the existing Desk custody
path: attested non-session callers send notices, while session callers send
answerable asks. Historical non-session asks admit `deliver='recorded'` with no
active answer. No new queue or delivery mode is added. This is a source contract,
not activation evidence.

## 1. Single-transaction `("desk", "state")` writers, `X18` custodian gate, and `Room` readers

```mermaid
flowchart TB
    subgraph ACTS["Desk CLI & Store Acts · scripts/oc_desk.py + scripts/engine/desk/store.py"]
        A_RUN["Desk run -> Tx1 and X8<br/>require running, unpurged desk-run child<br/>insert open run and exact items by root"]
        A_RULE["Desk.commit_ruling<br/>answer: running or stopped sender; purged alone refuses ask_sender_deleted<br/>recorded: deleted or non-session asker may have NULL answer and found ids<br/>Room.active_answer_for owns the answer chain; revisions and recipient disposition preserved<br/>post-commit memory ingest remains"]
        A_FATE["oc.sh desk close DR-...<br/>confirm, overrule and wipe take the same ruling operand<br/>-> Desk.record_fate<br/>close/confirm never touch messages;<br/>overrule/wipe with ruling_message_id sends superseding notice desk:fate:<id>:<rev>"]
        A_FIN["finish or run-close<br/>preserve ruled items, release unexited items and surviving cards<br/>run-close: mark_stopped cause act with X22 in the Desk transaction"]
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
- **Sender forms and one answer-chain owner:** `Desk.commit_ruling` reads the sender through transactional `Room.session`. Running and stopped senders accept `answer`; a purged sender refuses `ask_sender_deleted` before allocation. With no active answer, `recorded` admits deleted or non-session senders with NULL answer ids and no manufactured message. Only the purged form reports `sender_deleted=True`, including exact retries; `Room.ask_obligation` retains its `recorded_sender_deleted` projection and returned-answer evidence. Session-sent unanswered asks still require an active answer. Existing active-answer and `answer_found` checks, custody, revisions and explicit program delivery are unchanged.
- **Zero removed machinery:** legacy Docket, Desk sweep, Desk delivery and proxy tables, `mirror_mail`, prose asker/recipient parsers, detached Level-5 ingest, stateful explanation claim/takeover columns, retry rings, multi-hop answer-revision chains, duplicated Desk/Room ruling hydrators, and `desk/store._active_answer_in_tx` are all deleted.
