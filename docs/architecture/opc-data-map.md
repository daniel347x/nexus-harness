# Destination 2 data map: `engine.sqlite3` single store, 20 write modules, 23 kept schemas, and `Room`

**Beacon tags:** `opc-data-map`, `opc-engine`, `opc-room-api`.
**Related diagrams:** [stores and retention](opc-stores.md) (`opc-stores`), [program core](opc-program-core.md) (`opc-program-core`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [seat allocator](opc-allocator.md) (`opc-allocator`), [host store](opc-host-store.md) (`opc-host-store`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/store.py`, `config/field_ownership.toml`, `scripts/engine/room.py`, and all 23 kept `scripts/engine/*/schema.py` & `prog/*.py` modules; `C0`, `O3`, `O5`/`O11`, `W1`, `K1`, `K2`, `[ap:ERM79I]`, `[ap:U2PV19]`, `[ap:95BZJ7]`, and `[ap:CDRNX9]` applied). Only the 23 retired schema entries remain in `SCHEMA_CODE_VERSIONS` until C7 step 7c drops them.

One SQLite file (`engine.sqlite3`, WAL, `PRAGMA synchronous = FULL`, `PRAGMA foreign_keys = ON`, `Store.open` F1 live-store refusals and U8-P9 shared `<store>.maintenance.lock` flock) holds every managed-state table under single-module write authorization (`Store.write`). Every managed-state read flows through **one** read path (`scripts/engine/room.py` `Room`, `135` public methods, `I-4`). There is **zero** `records` table (`[ap:ERM79I]`), **zero** Switchboard or Docket table (`[ap:U2PV19]`), and **zero** removed `[ap:95BZJ7]` or `[ap:CDRNX9]` table.

## 1. The one store (`Store`), write authorization, extension fillers, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph AUTH["Store Authority · scripts/engine/store.py + config/field_ownership.toml"]
        OPEN["Store.open(path=None, create=False) / Store.reader / Store.memory<br/>F1 live-store refusals (/mnt/, test process, unadmitted checkout)<br/>U8-P9 shared non-blocking flock on <store>.maintenance.lock<br/>(refuses store_maintenance on exclusive lock; store_missing unless create=True)<br/>validates every engine_schema row vs static SCHEMA_CODE_VERSIONS<br/>(23 kept + 23 retired until C7 step 7c) -> StoreError | StaleBuildError"]
        WRITE["Store.write(module | composition) inside BEGIN IMMEDIATE<br/>20 write modules (MODULES) · 16 ALLOWED_MODULE_COMPOSITIONS<br/>(5 ALLOWED_MODULE_PAIRS: alloc+state · desk+state · operations+state ·<br/>purge+state · state+supervision; desk combines only with state; warm solo)<br/>exact-table or <module>_ prefix SQLite authorizer · post-COMMIT state.wake"]
        FILL["7 Registered [[extension_fillers]] (config/field_ownership.toml)<br/>F1 login (X1,X3,X4,X13,X15) · F2 purge (X6,X12) · F3 alloc (X1,X7) ·<br/>F4 app (X14) · F5 supervision (X1,X2,X3,X5,X6,X13,X19,X20) ·<br/>F6 desk (X8,X14,X18) · F8 operations (X1,X5,X7,X21)"]
    end

    subgraph CORE["Core state Module (schema v6 · 4 tables · ZERO records table)"]
        T_ST[("programs (22 cols incl. export_opt_out)<br/>sessions (50 cols incl. F1/F3, pool, pool_read, cwd, effort)<br/>messages (35 cols incl. F4 door, original_text, reply_segments_json, author_kind)<br/>cutover (3 cols) · step-6 indexes idx_messages_to_wake_id & idx_sessions_parent_id")]
    end

    subgraph FEAT["Feature Modules in engine.sqlite3 (19 kept feature write modules / 22 kept schemas)"]
        T_OPS[("operations (v1 · 9 tables)<br/>opencode_restart_{runs,requests} · standing_stand_downs<br/>program_waits · delete_guard_mode · backup_deadlines<br/>archive_targets · program_archives · halt_recovery_sessions")]
        T_DESK[("desk (v4 · floors 4/4 · 11 tables)<br/>desk_runs · desk_run_items · desk_rulings<br/>desk_ruling_{bodies,notes,evidence,fates}<br/>desk_modes · desk_relays (6 kinds) · desk_counters · desk_seq_log")]
        T_ALLOC[("alloc (v4 · floors 4/4 · 11 tables)<br/>alloc_program_policy · alloc_queue · alloc_holds · alloc_hold_blockers<br/>alloc_spikes · alloc_spike_{programs,families} · alloc_ladders<br/>alloc_ladder_rungs · alloc_directives · alloc_directive_seats")]
        T_PROG[("prog (4 schemas) · seats.forks (v1) · relay (v2 · 16 tables)<br/>prog_records (v3, 7 EXTENDED_KINDS) · prog_cards/owed/owed_owners (v2)<br/>prog_reports/briefs/links (v1) · prog_boom_* (v3 · 8 tables)<br/>seats_fork_{reports,programs} · relay_* (v2, relay_meta dropped)")]
        T_SUP[("supervision · purge · dev_roots · snapshots · warm (v2) · optimizer<br/>session_supervision · recovered_generations · unit_notices<br/>purges · purge_uses · history_captures · dev_roots · snapshots<br/>warm_bases (+ idx_warm_bases_active_until) · optimizer_passes")]
        T_EDGE[("login · neon_gate · app · refusals · proxy · mark<br/>login_{selection,signins,watch_registry,watch_health}<br/>neon_gate (singleton id=1) · app_pairings<br/>refusals_events (30 d) · proxy_exchanges (R11) · mark_* (7 tables)")]
    end

    subgraph READ["One Read Path · scripts/engine/room.py (I-4 · 135 public methods)"]
        ROOM["Room.open / Room.over(store)<br/>bounded indexed queries ONLY · zero side tables<br/>Room.session projects 49 non-secret cols (excludes binding_sha256)"]
    end

    OPEN --> WRITE
    FILL -. "run inside core tx" .-> WRITE
    WRITE --> T_ST
    WRITE --> T_OPS
    WRITE --> T_DESK
    WRITE --> T_ALLOC
    WRITE --> T_PROG
    WRITE --> T_SUP
    WRITE --> T_EDGE
    T_ST --> ROOM
    T_OPS --> ROOM
    T_DESK --> ROOM
    T_ALLOC --> ROOM
    T_PROG --> ROOM
    T_SUP --> ROOM
    T_EDGE --> ROOM
```

## 2. Kept `SCHEMA_CODE_VERSIONS` inventory (`scripts/engine/store.py` at `2a578068a`)

| Write module (`MODULES`) | Kept schema key(s) & version | Owned tables (`_EXACT_MODULE_TABLES` or `<module>_*`) |
|---|---|---|
| `engine` | `engine` (11) | `engine_schema` (step 10 dropped `engine_once`, `engine_heartbeat`, `engine_events`, `engine_restore_receipts`) |
| `state` | `state` (6) | `programs` (22 cols), `sessions` (50 cols), `messages` (35 cols), `cutover` (3 cols); step 6 adds `idx_messages_to_wake_id` & `idx_sessions_parent_id` |
| `operations` | `operations` (1) | `opencode_restart_runs`, `opencode_restart_requests`, `standing_stand_downs`, `program_waits`, `delete_guard_mode`, `backup_deadlines`, `archive_targets`, `program_archives`, `halt_recovery_sessions` |
| `desk` | `desk` (4) | `desk_runs`, `desk_run_items`, `desk_rulings`, `desk_ruling_{bodies,notes,evidence,fates}`, `desk_modes`, `desk_relays`, `desk_counters`, `desk_seq_log` |
| `alloc` | `alloc` (4) | `alloc_program_policy`, `alloc_queue`, `alloc_holds`, `alloc_hold_blockers`, `alloc_spikes`, `alloc_spike_{programs,families}`, `alloc_ladders`, `alloc_ladder_rungs`, `alloc_directives`, `alloc_directive_seats` |
| `prog` | `prog.records` (3), `prog.boom` (3), `prog.cards` (2), `prog.reports` (1) | `prog_records` (7 extended kinds), `prog_boom_{accounts,aliases,meta,operations,programs,reclaim,runs,waiters}`, `prog_cards`, `prog_owed`, `prog_owed_owners`, `prog_reports`, `prog_report_{briefs,links}` |
| `seats` | `seats.forks` (1) | `seats_fork_reports`, `seats_fork_programs` |
| `relay` | `relay` (2) | `relay_series`, `relay_legs`, `relay_leg_{attempts,refs,handups}`, `relay_pieces`, `relay_piece_checks`, `relay_piece_check_phases`, `relay_audits`, `relay_evaluations`, `relay_standing_lines`, `relay_test_runs`, `relay_series_orders`, `relay_unstarted_legs`, `relay_work_order_items`, `relay_acceptance_recordings` (`relay_meta` dropped in v2) |
| `mark` | `mark` (2) | `mark_marks`, `mark_history`, `mark_meta`, `mark_notes`, `mark_note_parts`, `mark_tag_defs`, `mark_views` |
| `supervision` | `supervision` (1) | `session_supervision`, `recovered_generations`, `unit_notices` |
| `purge` | `purge` (1) | `purges`, `purge_uses`, `history_captures` |
| `dev_roots` / `snapshots` / `warm` / `optimizer` | `dev_roots` (1), `snapshots` (1), `warm` (2), `optimizer` (1) | `dev_roots`, `snapshots`, `warm_bases` (v2 adds `idx_warm_bases_active_until`), `optimizer_passes` |
| `login` / `neon_gate` | `login` (1), `neon_gate` (1) | `login_{selection,signins,watch_registry,watch_health}`, `neon_gate` |
| `app` / `refusals` / `proxy` | `app` (1), `refusals` (1), `proxy` (1) | `app_pairings`, `refusals_events`, `proxy_exchanges` |

## 3. Declarative registry counts (`config/field_ownership.toml` at `2a578068a`)

- **41 `[[non_session_actors]]`** attested via `I-3`/`I-13`: `app:oc-manager-app` plus 40 `job:*` actors (`job:oc-boom`, `job:oc-allocator-loop`, `job:oc-memory-cap-watch`, `job:oc-tripwire`, `job:usage-db-{build,sample,backup}`, `job:oc-upgrade-watch`, `job:oc-base-warm`, `job:oc-engine-daily`, `job:oc-mem-{claims,ingest}`, `job:oc-optimizer`, `job:oc-engine-alert`, `job:oc-infra-watch`, `job:oc-history-{sweep,capture}`, `job:oc-engine-retention`, `job:oc-archive-daily`, `job:oc-phone-links`, `job:oc-login-watch`, `job:oc-session-recover`, `job:oc-payload-proxy`, `job:oc-standing-recover`, `job:oc-check-in`, `job:oc-seat-cutoff`, `job:oc-access-heal`, `job:oc-workflowy-tab`, `job:oc-windows-watch`, `job:oc-opencode-restart`, `job:wsl-backup-{15m,1h,6h,daily,library,weekly}`, `job:oc-census`, `job:oc-export`, `job:oc-vitals`, `job:oc-wfsize`).
- **41 `[[units]]`** declared in ONE registry: `3` `continuous_service`, `3` `watchdog_daemon` (`oc-engine`, `oc-tripwire`, `oc-memory-cap-watch`), and `35` `timer_job` (`29` `pause`-class + `6` `run`-class: `oc-upgrade-watch`, `usage-db-sample`, `oc-infra-watch`, `oc-access-heal`, `oc-workflowy-tab`, `oc-windows-watch`).
- **494 `[[fields]]`**, **7 `[[extension_fillers]]`**, and **2 `[[message_key_families]]`** (`F5`: `deadline:`, `base-gone:`; `F1`: `login-expiring:`, `signin-age:`, `login-config-missing:`, `login-recover:`, `claude-refusal:`).
- **23 retired schema names** (`seats.{tenures,duties,coverage,recoveries,mirror,waits,queue}`, `meta.{index,closes,records}`, `sb.{cursor,switch,actions,commitments,mirror,watches}`, `msg`, `strand`, `dk`, `prog.{bookkeeping,rows}`, `desk.w4e_fixture`, `mark.w4e_fixture`) remain listed in `SCHEMA_CODE_VERSIONS` strictly as `"retired"` until C7 step 7c drops them; zero live writers exist for them.

## 4. Current `sessions.row` ownership, F1 X1 write seam, and actual readers (Before, `b4b8514e2`)

`sessions.row` is an additive nullable `TEXT` column added in `STATE_SCHEMA` step 2 (`scripts/engine/state/schema.py:188`, zero SQL default), excluded from `sessions._CORE_SESSION_COLUMNS`, and assigned by Design §12.3 to `F1` (`store_modules = []`, executing inside the enclosing `"state"` transaction). Zero core predicates in `scripts/engine/state/` read `sessions.row`. Current code and `config/field_ownership.toml:1633-1640` disagree with Design §3.1's engine-agnostic immutable-birth rule, and `scripts/engine/login/fillers.py` neither imports nor calls `Room` today: F1's `sessions.row` and held-input readers execute direct in-transaction `tx.execute` SQL against `sessions` and `messages` (contradicting Design §12.3 Rules 4 and 6), unlike `F4`, `F3`, and the CLI/display Room clients that read `sessions.row` through `Room._project_session_core`:

```mermaid
flowchart LR
    subgraph CONTRACT["Declared vs. Actual Ownership (Before)"]
        TOML["config/field_ownership.toml:1633-1640<br/>owner_script = F1 X1(phase='record')<br/>moment = Claude start or resume (stale vs Design §3.1 birth-immutable)"]
        SCHEMA["schema.py step 2 (CH-F1-1 / [ap:8F4HCI])<br/>sessions.row TEXT (nullable, zero default)<br/>beside sessions.context_target REAL"]
    end

    subgraph WRITER["Sole Writer Today: scripts/engine/login/fillers.py (F1 X1)"]
        CT["context_target (_record_f1_session_columns)<br/>mode == 'start' · ALL 3 engines<br/>gate-validated in x1_hook(phase='gate')"]
        ROW["row (_record_f1_session_columns) — CURRENT WRITE BUG<br/>nested inside if engine == 'claude':<br/>omits mode == 'start' (resume overwrite seam)<br/>not validated in x1_hook(phase='gate')"]
    end

    subgraph DIRECT_READERS["F1 Direct In-Tx SQL Readers — BEFORE DEFECT (NOT Room)"]
        F1_GATE["F1 _check_claude_gate (X1 resume, :255-258 & :306)<br/>direct tx.execute SELECT row,login,login_dir,login_scope FROM sessions<br/>+ args['row'] shadows existing['row'] on resume"]
        F1_HOLD["F1 _check_held_generation_one_input (X3/X4, :114 & :124-138)<br/>direct tx.execute SELECT engine,row,generation FROM sessions<br/>+ direct SELECT id,state FROM messages (passed / not known)"]
        F1_X15["F1 x15_hook (X15 resolve, :583)<br/>direct tx.execute SELECT row FROM sessions"]
    end

    subgraph ROOM_READERS["Actual Room Readers via Room._project_session_core"]
        F4_R["F4 oc_optimizer & engine/optimizer/store.py<br/>ANALYST.{wallclock,tower,veto} guards"]
        F3_R["F3 background_seat_policy<br/>one-hop parent_row check (oc_seat, oc_desk, desk/store)"]
        DISP["Room clients: oc_room · oc_telemetry · oc_view_sources<br/>OMITTED by manager-v2/reader.py::session_meta & oc_seat.cmd_info"]
    end

    SCHEMA --> CT & ROW
    TOML -. "documents Before discrepancy" .-> ROW
    ROW -. "direct tx.execute (bypasses Room)" .-> F1_GATE & F1_HOLD & F1_X15
    ROW --> F4_R & F3_R & DISP
```
