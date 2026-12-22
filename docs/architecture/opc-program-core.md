# Program Core: managed vs. unmanaged plane, `state` v16, `prog.*`, `Room`, and `C0`/`C1`/`K1`/`K2`

**Beacon tags:** `opc-program-core`, `opc-room-api`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Workflowy archiving](opc-archive.md) (`opc-archive`).
**Status:** Updated in place for Authority Track 2 (`[ap:5PS34L]` rev 6, Pieces 2 & 5) over `state` v10 (`c6e0b45c9` `sessions.app_act`, 51 cols; `Room.session` 50 non-secret cols): adds indexed `Room.desk_open_run_for_session` (`UNIQUE desk_runs_open_session`), ONE core Desk-run/program authority owner (`sessions.{active_desk_run, holds_program_authority, check_program_authority_snapshot, caller_can_seat_program_case2}`) across `sessions.seat` program Case 2 + `handoff_close_outgoing` (Option 3A; standing `role:*` seats unchanged), `oc_launch.resume_program` pre-effect check, optimizer (`_require_holder`, `record_pass_event`, `resume_seat`), `CardsStore._authorize_write`, and `Allocator.commit_directive_and_notify`, plus ONE core wake-destination owner `sessions.waiter_address_for` shared by `oc_ring`, `oc_seat` (`dispatch_two_tx`, `_run_opencode_self_fork`, `_start_self_fork`), and `oc_optimizer.resume_seat`.

By SkyView `[ap:GWFTUU]` rev 5, a program's own internal Workflowy records (briefs, specs, working notes, results) remain **unmanaged** so programs run on their own; everything needed to **manage** programs externally has **one** ground truth in `engine.sqlite3` (`state` v16 + `prog` + feature modules) opened under U8-P9's shared `<store>.maintenance.lock` flock (`C0`) and read strictly through `Room` (`I-4`). Per Dan `[ap:ERM79I]`, there is **zero** `records` table and **zero** record-type metadata parameter on Workflowy calls.

## 1. Core `state` v16 writers, `C0`/`C1`/`K1`/`K2` callers, `prog.*` stores, `G1` archiving, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph CALLERS["Landed Program-Core Callers (C0 · C1 · C3 · G1 · K1 · K2 · O3)"]
        ROOM_CLI["scripts/oc_room.py (C1 · one JSON envelope)<br/>program | programs | session | sessions | seat | policy | close | pause | unpause | seal | reopen<br/>program-meta set (--kind|--exclusions|--export-opt-out|--title/--title-file) | session-meta set (--socket|--program-kind|--transcript-path)<br/>mail send/withdraw | answer | allocator | marks/notes/views | boom | prog record | rulings | cards | owed | fork | reports | relay roots/series | cutover"]
        LIFE["Birth, Seat & Lifecycle CLIs (C1 · K2 L1/K2e)<br/>oc_launch.py (prompt_source · resume_program pre-effect check via caller_can_seat_program_case2) · oc_quick.py ·<br/>oc_seat.py (14 verbs · _walk_choose_seat_and_start · waiter_address_for auto-ring · 18-field Contract C receipt ·<br/>sealed_writer one-shot passthrough) · oc_card · oc_pause · oc_seal · oc_promote · oc_html"]
        C3["C3 Step & Loads + G1 Archival + C0 Retention<br/>oc_step.py (page-blind keyed dispatch) · conductor_loads.py (pure U3 v1)<br/>oc_archive_sealed.py (G1 -> operations.program_archives, archive_program act)<br/>oc_engine_retention.py (C0 -> drop_body + prune_older_than + prune_refusals)"]
        CUT["One-Time C7 Cutover · scripts/engine/state/cutover.py<br/>apply_7a · apply_7b · apply_7c (count_remaining_baton_rows)"]
    end

    subgraph CORE["Core state Module (v16 · C0 opener flock) · scripts/engine/state/{programs,sessions,messages}.py"]
        W_PROG["programs.py (I-11)<br/>birth · declare_kind · declare_title · promote · set_exclusions · set_pause ·<br/>declare_notes_ap · set_pointers · set_stance · seal · reopen · set_export_opt_out"]
        W_SESS["sessions.py (I-3 / I-7 / I-8 / X11)<br/>check_caller · holds · active_desk_run · holds_program_authority · check_program_authority_snapshot ·<br/>caller_can_seat_program_case2 · waiter_address_for · owes_work · pre_effect_start · start ·<br/>seat (program:P case 2 & handoff_close_outgoing: role:primary | role:desk Option 3A | active open desk-run | allocator on gone/closing; role:* standing unchanged)<br/>declare_socket · declare_program_kind · declare_transcript_path (-> record_transcript_path) · declare_label · stop · mark_stopped · ended_by_act · recovery_work · next_generation · clear_run_scope_after_drain"]
        W_MSG["messages.py (I-5)<br/>insert_message · send_message · root_of · carry · notice ·<br/>mark_restored · drop_body · withdraw_waiting · resolve_not_known"]
        T_CORE[("engine.sqlite3 · state tables (schema v16)<br/>programs · sessions · messages · cutover<br/>session identity and attribution plus live_state, last_activity_at and stop_act_generation<br/>indexes include idx_messages_to_wake_id, idx_messages_ref, idx_messages_sender_id,<br/>idx_sessions_parent_id, idx_sessions_daily_counted and stopped-activity indexes (ZERO records table [ap:ERM79I])")]
    end

    subgraph PROG["Kept prog & operations Archive Modules"]
        T_REC[("prog.records (v3 · floors 3/3 · prog_records)<br/>strictly 7 EXTENDED_KINDS:<br/>archive_cut · dev_artifact · dev_artifact_cleanup ·<br/>curation_checkpoint · tether · carry_container · launch_clearance<br/>(8 cut control-plane kinds & prog_meta dropped)")]
        T_CRD[("prog.cards (v2): prog_cards · prog_owed · prog_owed_owners<br/>prog.reports (v1): prog_reports · prog_report_{briefs,links}<br/>prog.boom (v4 · floors 4/4): 8 prog_boom_* tables<br/>operations (v1 · G1): archive_targets · program_archives")]
    end

    subgraph READ["One Read Path & Unmanaged Workflowy Boundary"]
        ROOM["Room (I-4 · scripts/engine/room.py · K1)<br/>Room.program · Room.program_kind · Room.programs · Room.seat_latest_number · Room.desk_open_run_for_session<br/>Room.session (non-secret current facts) · Room.running_sessions · Room.stopped_sessions · Room.seat · Room.seat_holders<br/>Room.prog_records · Room.card · Room.cards · Room.owed · Room.reports · Room.program_archive"]
        WF["Workflowy (unmanaged program records · one-way card/report display)<br/>StageConfiguration · specs · briefs · results stay program-internal;<br/>managed state is NEVER scraped from Workflowy titles or tags"]
    end

    ROOM_CLI --> W_PROG
    ROOM_CLI --> W_SESS
    ROOM_CLI --> W_MSG
    ROOM_CLI --> ROOM
    LIFE --> W_PROG
    LIFE --> W_SESS
    LIFE --> W_MSG
    LIFE --> T_CRD
    C3 --> W_SESS
    C3 --> W_MSG
    C3 --> T_CRD
    CUT --> T_CORE
    W_PROG --> T_CORE
    W_SESS --> T_CORE
    W_MSG --> T_CORE
    T_CORE --> ROOM
    T_REC --> ROOM
    T_CRD --> ROOM
    LIFE -. "one-way display only" .-> WF
```

**Session metadata declaring acts (`[ap:P653SR]` rev 2 · unchanged `ROOM_CLI -> W_SESS -> T_CORE -> ROOM` spine, zero schema/floor/table/module-composition/Room-method changes):** `oc.sh room session-meta set <SID>` routes mutually exclusive `--socket` (`sessions.declare_socket`), `--program-kind freestanding` (`sessions.declare_program_kind`: `role:primary`, `Room.purge` guard, CAS `program IS NULL AND program_kind IS NULL`), and `--transcript-path <PATH>` (`sessions.declare_transcript_path`: `role:primary`, `Room.purge` guard, exact-UUID regular-file proof, delegating unconditionally to sole SQL writer `sessions.record_transcript_path`) inside `Store.write("state")` so `Room.trim_facts` and existing History/purge gates read the recorded facts directly.

## 2. Retired Program-Core machinery (`2a578068a`, `[ap:ERM79I]`, `C0`/`C1`)

- **Deleted whole:** `scripts/engine/meta/**`, legacy program bookkeeping and row modules, `prog_meta`, all 8 retired control-plane kinds in `prog_records` (`wait`, `milestone`, `stop`, `resume`, `seal`, `seal_request`, `pause`, `program_config`), retired `oc.sh room` legacy verbs (purged in `C1`), and any `records` table or Workflowy type-label metadata (`[ap:ERM79I]`).
- **Store opener safety (`C0`):** `Store.open(path=None, *, create=False)` and `Store.reader(path=None)` enforce F1's live-store refusals, hold U8-P9's shared non-blocking `flock` on `<resolved_store>.maintenance.lock`, and refuse `store_missing` unless `create=True`.

## 3. `sessions.row` birth, explicit forwarding, and converged `Room` consumers

Explicit `--row` arguments reach `sessions.start` across Claude, OpenCode, and Antigravity (including self-forks), where F1 `X1(phase='gate')` validates non-empty trimmed strings before `_insert_row` and `_record_f1_session_columns` writes `row` once at `mode == 'start'` (birth-immutable on resume, honest `NULL` when omitted). All consumers — including F1's `X1` resume admission gate (the one-input-per-generation hold `X3`/`X4 send`/`X15` is deleted per `[ap:DDYLG4]` rev 3 / `[ap:GJKLY3]`) — read `sessions.row` strictly through `Room`.

```mermaid
flowchart TB
    subgraph PROD["Producers & Explicit-Argument Paths (After)"]
        P_FWD["Forward explicit row:<br/>oc_quick (fresh/fork first worker) · oc_step (job.row)<br/>oc_seat (cmd_dispatch, cmd_fork --base|--self, cmd_quick, start_manager_fork, start_conductor_self_fork)<br/>oc_optimizer (ANALYST.wallclock/tower/veto) · oc_desk · oc_html · oc_standing"]
        P_NULL["Intentional NULL / no cast row:<br/>oc_launch.birth_program (role=conductor) · oc_seat.cmd_create (role=base)<br/>oc_relay.Runtime.start_stage (role=relay-leg|relay-auditor; no row arg)<br/>any caller omitting --row (honest NULL)"]
    end

    subgraph WIRE["Engine Start Hops"]
        SE["oc_seat._start_engine_session & _run_opencode_self_fork<br/>OpenCode: start_args['row'] -> sessions.start<br/>Claude/Neon: wire_start_args['row'] -> Host/Runtime launch|fork"]
        HOST["Claude: Host.launch / Host.fork<br/>Neon: Runtime.launch / Runtime.fork<br/>forward start_args -> sessions.start"]
    end

    subgraph TX["Birth & Resume Transactions (sessions.py + F1)"]
        S_START["sessions.start (rejects row in core_row; Rule 7 requires F1 on Claude/manager_fork)<br/>runs X1(phase='gate', mode='start'), inserts 43 core cols,<br/>calls X1(phase='record', mode='start', start_args) in same tx"]
        S_NEXT["sessions.next_generation (Claude/Neon resume)<br/>X1(mode='resume') reads immutable existing['row'] via Room.session(..., tx=tx, live=False); never writes row"]
        F1_OK["F1 fillers.py (AFTER)<br/>1) phase='gate' (mode='start'): validates non-empty trimmed row across all 3 engines<br/>2) _record_f1_session_columns (mode='start'): writes row & context_target across all 3 engines<br/>3) mode='resume' (X1): reads sessions.row via Room.over(store) on active tx (F1 registers X1/X4 initialize/X13; X3/X4 send/X15 deleted)"]
    end

    subgraph CONS["Single Read API (Room) & Consumers (After)"]
        ROOM["room._project_session_core -> Room._project_session_view<br/>Room.session / running_sessions / stopped_sessions / sessions + Room.messages<br/>non-secret current facts include row, app_act, live_state, last_activity_at and the cause helper"]
        OPT["oc_optimizer (cmd_start / cmd_resume / program_status) & optimizer/store.py<br/>enforce sessions.row == ANALYST.{wallclock,tower,veto}<br/>-> new Claude/OpenCode/Neon seats persist row; pre-fix NULL rows stay honestly refused"]
        CLI_INFO["oc_seat.cmd_info (projects row beside role)<br/>oc_room / oc_telemetry / background_seat_policy / F1 X1 (all via Room)"]
    end

    P_FWD --> SE
    P_NULL -. "row=None (stored NULL)" .-> SE
    SE --> HOST --> S_START
    SE --> S_START
    S_START --> F1_OK --> ROOM
    S_NEXT --> F1_OK
    ROOM --> OPT & CLI_INFO
```

## 4. `programs.title` writers, `program-meta set`, `Room` readers, and typed Workflowy identity client

`programs.title` (nullable `TEXT`, zero SQL default; `state` v9 unchanged) has one owner module (`scripts/engine/state/programs.py`): `programs.birth` (at birth), `programs.promote` (optional `--title` on `quick -> full`), and the Manager-only set-once act `programs.declare_title` (checks `sessions.check_caller` + `role:primary` hold inside `BEGIN IMMEDIATE`, CAS `WHERE id = ? AND title IS NULL`, idempotent on equal title, refuses `conflict` on different recorded title and `not_found` if absent). `oc.sh room program-meta set` (`oc_room._program_meta_set`) exposes `--title` / `--title-file` (read outside `Store.write`) beside `--kind`, `--exclusions`, and `--export-opt-out`. The removable one-time Manager client `scripts/oc_program_titles.py` (`oc.sh program_titles`, dry-run by default) drains `Room.programs(include_sealed=True, live=False)` keyset pages before I/O, resolves each selected null-title root once off-transaction through NEXUS's non-raising `anchor.point.resolve(ap_id=pid)` over `oc_common.WorkflowyHTTP` + full-envelope `workflowy_invocation` error decoding (zero `node.scry` or error-prose inference), extracts plain display titles deterministically using shared `anchor_ids` / `oc_export_layout` / `workflowy_read` rules and documented archive provenance, and declares per row via `programs.declare_title` (separating post-COMMIT `StateWakeSignalError` from pre-COMMIT `StoreError`). All display readers continue reading strictly through `Room.program` / `Room.programs` with zero dynamic Workflowy fallback.

```mermaid
flowchart TB
    subgraph WRITERS["All programs.title Writers (After · Single Owner Module)"]
        BIRTH["oc_quick.seed_program_birth · oc_launch.seed_program_birth<br/>-> programs.birth (optional title at row insert)"]
        PROMO["oc_promote.main (--title)<br/>-> programs.promote (quick -> full CAS; optional title update)"]
        PM_CLI["oc.sh room program-meta set (oc_room._program_meta_set)<br/>mutually exclusive --kind | --exclusions | --export-opt-out | --title | --title-file<br/>(--title-file read outside Store.write)"]
        ONE_TIME["One-time Manager client: oc.sh program_titles (oc_program_titles.py)<br/>dry-run default · reads Room.programs(title IS NULL) + resolve_program_root<br/>-> extract_program_title -> programs.declare_title (removable post-pass)"]
        DECL["programs.declare_title (scripts/engine/state/programs.py)<br/>role:primary hold in tx · CAS WHERE title IS NULL<br/>idempotent on equal · conflict on different · not_found if absent"]
    end

    subgraph STORE["Core state Table (v9, unchanged)"]
        T_PROG[("programs.title TEXT (nullable, zero SQL default)<br/>no schema change · missing/ambiguous/unavailable roots stay NULL")]
    end

    subgraph READERS["Single Read Path (Room) & Display Readers"]
        ROOM_P["Room.program / Room.programs (room.py:1177)<br/>projects programs.title directly; zero dynamic fallback"]
        CONS_P["Display consumers:<br/>oc_room · oc_running · oc_starred · oc_human · oc_freeze · oc_view_now<br/>oc_archive_sealed · oc_seal_status · pane_program_cards · pane_tokens"]
    end

    subgraph WF_SRC["Typed Workflowy Identity Read (Read-Only, Outside SQLite Tx)"]
        RESOLVE["oc_program_titles.resolve_program_root(wf, pid) over WorkflowyHTTP + workflowy_invocation<br/>anchor.point.resolve(ap_id=pid) -> typed 0/1/N match_count + resolved_via=='anchor_point'<br/>+ ap_id/resolved_ap_id/uuid + documented archived/archive_warning provenance (no root.note body)"]
    end

    BIRTH --> T_PROG
    PROMO --> T_PROG
    PM_CLI --> DECL --> T_PROG
    RESOLVE --> ONE_TIME --> DECL
    ROOM_P -. "enumerates title IS NULL" .-> ONE_TIME
    T_PROG --> ROOM_P --> CONS_P
```
