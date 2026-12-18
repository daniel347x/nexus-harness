# Program Core: managed vs. unmanaged plane, `state` v9, `prog.*`, `Room` (130 methods), and `C0`/`C1`/`K1`/`K2`

**Beacon tags:** `opc-program-core`, `opc-room-api`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Workflowy archiving](opc-archive.md) (`opc-archive`).
**Status:** Ground truth verified at `173201ba2` (`scripts/engine/state/schema.py` v9, `scripts/engine/state/programs.py`, `scripts/engine/state/sessions.py`, `scripts/engine/room.py` 130 public methods, `scripts/oc_room.py`, `scripts/oc_seal_status.py`, `scripts/workflowy_invocation.py`; `C0`, `C1`, `G1`, `K1`, `K2 L1/K2e`, `O3`, Dan `[ap:ERM79I]`, and SkyView `[ap:GWFTUU]` rev 5 applied).

By SkyView `[ap:GWFTUU]` rev 5, a program's own internal Workflowy records (briefs, specs, working notes, results) remain **unmanaged** so programs run on their own; everything needed to **manage** programs externally has **one** ground truth in `engine.sqlite3` (`state` v9 + `prog` + feature modules) opened under U8-P9's shared `<store>.maintenance.lock` flock (`C0`) and read strictly through `Room` (`I-4`, `130` public methods). Per Dan `[ap:ERM79I]`, there is **zero** `records` table and **zero** record-type metadata parameter on Workflowy calls.

## 1. Core `state` v9 writers, `C0`/`C1`/`K1`/`K2` callers, `prog.*` stores, `G1` archiving, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph CALLERS["Landed Program-Core Callers (C0 · C1 · C3 · G1 · K1 · K2 · O3)"]
        ROOM_CLI["scripts/oc_room.py (C1 · one JSON envelope)<br/>program | programs | session | sessions | seat | policy | close | pause | unpause | seal | reopen<br/>program-meta set | session-meta set | mail send/withdraw | answer | allocator | marks/notes/views<br/>boom | prog record | rulings | cards | owed | fork | reports | relay roots/series | cutover"]
        LIFE["Birth, Seat & Lifecycle CLIs (C1 · K2 L1/K2e)<br/>oc_launch.py (prompt_source) · oc_quick.py · oc_seat.py (14 verbs · _walk_choose_seat_and_start ·<br/>sealed_writer one-shot passthrough) · oc_card · oc_pause · oc_seal · oc_promote · oc_html"]
        C3["C3 Step & Loads + G1 Archival + C0 Retention<br/>oc_step.py (page-blind keyed dispatch) · conductor_loads.py (pure U3 v1)<br/>oc_archive_sealed.py (G1 -> operations.program_archives, archive_program act)<br/>oc_engine_retention.py (C0 -> drop_body + prune_older_than + prune_refusals)"]
        CUT["One-Time C7 Cutover · scripts/engine/state/cutover.py<br/>apply_7a · apply_7b · apply_7c (count_remaining_baton_rows)"]
    end

    subgraph CORE["Core state Module (v9 · C0 opener flock) · scripts/engine/state/{programs,sessions,messages}.py"]
        W_PROG["programs.py (I-11)<br/>birth · declare_kind · promote · set_exclusions · set_pause ·<br/>declare_notes_ap · set_pointers · set_stance · seal · reopen · set_export_opt_out"]
        W_SESS["sessions.py (I-3 / I-7 / I-8 / X11)<br/>check_caller · holds · owes_work · pre_effect_start · start · seat ·<br/>declare_socket · declare_label · stop · request_close · recovery_work · next_generation · clear_run_scope_after_drain"]
        W_MSG["messages.py (I-5)<br/>insert_message · send_message · root_of · carry · notice ·<br/>mark_restored · drop_body · withdraw_waiting · resolve_not_known"]
        T_CORE[("engine.sqlite3 · state tables (schema v9)<br/>programs (22 cols) · sessions (50 cols incl. pool, pool_read) · messages (36 cols incl. ref) · cutover (3 cols)<br/>additive indexes incl. idx_messages_to_wake_id, idx_messages_ref, idx_messages_sender_id,<br/>idx_sessions_parent_id & idx_sessions_daily_counted (ZERO records table [ap:ERM79I])")]
    end

    subgraph PROG["Kept prog & operations Archive Modules"]
        T_REC[("prog.records (v3 · floors 3/3 · prog_records)<br/>strictly 7 EXTENDED_KINDS:<br/>archive_cut · dev_artifact · dev_artifact_cleanup ·<br/>curation_checkpoint · tether · carry_container · launch_clearance<br/>(8 cut control-plane kinds & prog_meta dropped)")]
        T_CRD[("prog.cards (v2): prog_cards · prog_owed · prog_owed_owners<br/>prog.reports (v1): prog_reports · prog_report_{briefs,links}<br/>prog.boom (v3 · O3): 8 prog_boom_* tables<br/>operations (v1 · G1): archive_targets · program_archives")]
    end

    subgraph READ["One Read Path & Unmanaged Workflowy Boundary"]
        ROOM["Room (I-4 · scripts/engine/room.py · 130 public methods · K1)<br/>Room.program · Room.program_kind · Room.programs · Room.seat_latest_number<br/>Room.session (49 non-secret cols) · Room.open_sessions · Room.seat · Room.seat_holders<br/>Room.prog_records · Room.card · Room.cards · Room.owed · Room.reports · Room.program_archive"]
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

## 2. Retired Program-Core machinery (`2a578068a`, `[ap:ERM79I]`, `C0`/`C1`)

- **Deleted whole:** `scripts/engine/meta/**`, legacy program bookkeeping and row modules, `prog_meta`, all 8 retired control-plane kinds in `prog_records` (`wait`, `milestone`, `stop`, `resume`, `seal`, `seal_request`, `pause`, `program_config`), retired `oc.sh room` legacy verbs (purged in `C1`), and any `records` table or Workflowy type-label metadata (`[ap:ERM79I]`).
- **Store opener safety (`C0`):** `Store.open(path=None, *, create=False)` and `Store.reader(path=None)` enforce F1's live-store refusals, hold U8-P9's shared non-blocking `flock` on `<resolved_store>.maintenance.lock`, and refuse `store_missing` unless `create=True`.

## 3. `sessions.row` birth, explicit forwarding, and converged `Room` consumers

Explicit `--row` arguments reach `sessions.start` across Claude, OpenCode, and Antigravity (including self-forks), where F1 `X1(phase='gate')` validates non-empty trimmed strings before `_insert_row` and `_record_f1_session_columns` writes `row` once at `mode == 'start'` (birth-immutable on resume, honest `NULL` when omitted). All consumers — including F1's resume admission, held-input, and resolve gates — read `sessions.row` strictly through `Room`.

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
        F1_OK["F1 fillers.py (AFTER)<br/>1) phase='gate' (mode='start'): validates non-empty trimmed row across all 3 engines<br/>2) _record_f1_session_columns (mode='start'): writes row & context_target across all 3 engines<br/>3) mode='resume', X3/X4 held-input & X15: read sessions & messages via Room.over(store) on active tx/snapshot"]
    end

    subgraph CONS["Single Read API (Room) & Consumers (After)"]
        ROOM["Room._project_session_core -> Room.session / open_sessions / sessions + Room.messages<br/>projects all 49 non-secret cols INCLUDING row"]
        OPT["oc_optimizer (cmd_start / cmd_resume / program_status) & optimizer/store.py<br/>enforce sessions.row == ANALYST.{wallclock,tower,veto}<br/>-> new Claude/OpenCode/Neon seats persist row; pre-fix NULL rows stay honestly refused"]
        CLI_INFO["oc_seat.cmd_info (projects row beside role)<br/>oc_room / oc_telemetry / background_seat_policy / F1 X1/X3/X4/X15 (all via Room)"]
    end

    P_FWD --> SE
    P_NULL -. "row=None (stored NULL)" .-> SE
    SE --> HOST --> S_START
    SE --> S_START
    S_START --> F1_OK --> ROOM
    S_NEXT --> F1_OK
    ROOM --> OPT & CLI_INFO
```

## 4. `programs.title` writers, `program-meta set`, `Room` readers, and existing Workflowy source reads (Before, `173201ba2`)

Today `programs.title` (nullable `TEXT`, zero SQL default) is written only by `programs.birth` (at program birth) and `programs.promote` (optional `--title` on `quick -> full`); **no `declare_title` act exists**, and `oc.sh room program-meta set` (`oc_room._program_meta_set`) accepts only `--kind`, `--exclusions`, or `--export-opt-out`. Carried pre-C7 programs therefore remain `title = NULL` even though `Room.program` / `Room.programs` already project `title` to all CLI and App readers. On the Workflowy client side (`oc_common.WorkflowyHTTP` + `workflowy_invocation`), two read-safe surfaces already exist without wiring to `programs.title`: `oc_seal_status.read_root` calls `node.scry(depth=0, size_limit=1, allow_anchor_dock=True)` — which walks the cached subtree, returns full `root.note` alongside `name`/`parent_id`/`id`, and collapses non-`not_found` errors (including live NEXUS `operation_failed` misses/duplicates) into `"transient"` with stripped `detail[:300]` — while `workflowy_invocation.READ_SAFE["anchor"]` already admits `"point.resolve"` beside full-envelope `tool_error` / `tool_error_code` decoding (used today only by `oc_preflight.resolve_handle` with a 90-char crop, calling NEXUS's non-raising 0/1/N `anchor.point.resolve(ap_id)` identity verb with read-only archive provenance and no `root.note` body).

```mermaid
flowchart TB
    subgraph WRITERS["Current programs.title Writers & Set-Once Patterns (Before)"]
        BIRTH["oc_quick.seed_program_birth · oc_launch.seed_program_birth<br/>-> programs.birth (optional title at row insert)"]
        PROMO["oc_promote.main (--title)<br/>-> programs.promote (quick -> full CAS; optional title update)"]
        PM_CLI["oc.sh room program-meta set (oc_room._program_meta_set)<br/>mutually exclusive --kind | --exclusions | --export-opt-out ONLY<br/>(no --title / --title-file; no declare_title act)"]
        TWINS["Existing set-once twins in programs.py (no title twin yet)<br/>declare_kind (role:primary in tx, CAS WHERE kind IS NULL)<br/>declare_notes_ap (lead or role:primary, CAS WHERE notes_ap IS NULL)"]
    end

    subgraph STORE["Core state Table (v9, unchanged)"]
        T_PROG[("programs.title TEXT (nullable, zero SQL default)<br/>post-C7 births titled · 799 carried rows title = NULL")]
    end

    subgraph READERS["Single Read Path (Room) & Display Readers"]
        ROOM_P["Room.program / Room.programs (room.py:1177)<br/>projects programs.title directly; zero fallback"]
        CONS_P["Display consumers:<br/>oc_room · oc_running · oc_starred · oc_human · oc_freeze · oc_view_now<br/>oc_archive_sealed · oc_seal_status · pane_program_cards · pane_tokens"]
    end

    subgraph WF_SRC["Existing Workflowy Read Surfaces (Before · Unconnected to programs.title)"]
        SCRY["oc_seal_status.read_root(wf, handle) over oc_common.WorkflowyHTTP<br/>node.scry(depth=0, size_limit=1, allow_anchor_dock=True): walks cached subtree + full root.note<br/>returns {name, note, parent_id, id, archived, error: unreadable(not_found only)|transient, detail[:300]}"]
        RESOLVE["oc_common.WorkflowyHTTP + workflowy_invocation (READ_SAFE['anchor'] incl. 'point.resolve')<br/>full-envelope tool_error/tool_error_code · NEXUS anchor.point.resolve(ap_id) 0/1/N identity record<br/>(no root.note body; read-only archive provenance; used today only by oc_preflight.resolve_handle [:90])"]
    end

    BIRTH --> T_PROG
    PROMO --> T_PROG
    PM_CLI --> TWINS
    TWINS -. "writes kind / notes_ap only" .-> T_PROG
    T_PROG --> ROOM_P --> CONS_P
    SCRY -. "display/archive reads only; not wired to programs.title" .-> CONS_P
```
