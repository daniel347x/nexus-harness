# Destination 2 data map: `engine.sqlite3` single store, 20 write modules, 23 kept schemas, and `Room`

**Beacon tags:** `opc-data-map`, `opc-engine`, `opc-room-api`.
**Related diagrams:** [stores and retention](opc-stores.md) (`opc-stores`), [program core](opc-program-core.md) (`opc-program-core`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [seat allocator](opc-allocator.md) (`opc-allocator`), [host store](opc-host-store.md) (`opc-host-store`).
**Status:** Replaced whole against joined `346e1db56` source (`scripts/engine/store.py`, `config/field_ownership.toml`, `scripts/engine/room.py`, and all 23 kept `scripts/engine/*/schema.py` modules; `[ap:ERM79I]`, `[ap:U2PV19]`, and `[ap:95BZJ7]` applied). Consumer-pending for `10d`: `C0` residual opener/retention closure, `O1–O11`/`M2`/`M3`/`H4`/`A2–A4`/`9h` client convergence, and C7 step 7c retirement drop of the 23 retired schema entries.

One SQLite file (`engine.sqlite3`, WAL, `PRAGMA synchronous = FULL`, `PRAGMA foreign_keys = ON`, `Store.open` live-store test refusals) holds every managed-state table under single-module write authorization (`Store.write`). Every managed-state read flows through **one** read path (`scripts/engine/room.py` `Room`, 124 public methods, `I-4`). There is **zero** `records` table (`[ap:ERM79I]`), **zero** Switchboard or Docket table (`[ap:U2PV19]`), and **zero** removed `[ap:95BZJ7]` table.

## 1. The one store (`Store`), write authorization, extension fillers, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph AUTH["Store Authority · scripts/engine/store.py + config/field_ownership.toml"]
        OPEN["Store.open / Store.reader / Store.memory<br/>F1 live-store refusals (/mnt/, test process, unadmitted checkout)<br/>validates every engine_schema row against static SCHEMA_CODE_VERSIONS<br/>(23 kept + 23 retired until C7 step 7c) -> StoreError | StaleBuildError"]
        WRITE["Store.write(module | composition) inside BEGIN IMMEDIATE<br/>20 write modules (MODULES) · 16 ALLOWED_MODULE_COMPOSITIONS<br/>(5 ALLOWED_MODULE_PAIRS: alloc+state · desk+state · operations+state ·<br/>purge+state · state+supervision; desk combines only with state; warm solo)<br/>exact-table or <module>_ prefix SQLite authorizer · post-COMMIT state.wake"]
        FILL["7 Registered [[extension_fillers]] (config/field_ownership.toml)<br/>F1 login (X1,X3,X4,X13,X15) · F2 purge (X6,X12) · F3 alloc (X1,X7) ·<br/>F4 app (X14) · F5 supervision (X1,X2,X3,X5,X6,X13,X19,X20) ·<br/>F6 desk (X8,X14,X18) · F8 operations (X1,X5,X7,X21)"]
    end

    subgraph CORE["Core state Module (schema v5 · 4 tables · ZERO records table)"]
        T_ST[("programs (22 cols incl. export_opt_out)<br/>sessions (48 cols incl. F1/F3 + cwd, effort)<br/>messages (incl. F4 door, original_text, reply_segments_json, author_kind)<br/>cutover")]
    end

    subgraph FEAT["Feature Modules in engine.sqlite3 (19 kept feature write modules / 22 kept schemas)"]
        T_OPS[("operations (v1 · 9 tables)<br/>opencode_restart_{runs,requests} · standing_stand_downs<br/>program_waits · delete_guard_mode · backup_deadlines<br/>archive_targets · program_archives · halt_recovery_sessions")]
        T_DESK[("desk (v4 · floors 4/4)<br/>desk_runs · desk_run_items · desk_rulings<br/>desk_ruling_{bodies,notes,evidence,fates}<br/>desk_modes · desk_relays (6 kinds) · desk_counters · desk_seq_log")]
        T_ALLOC[("alloc (v4 · floors 4/4 · 11 tables)<br/>alloc_program_policy · alloc_queue · alloc_holds · alloc_hold_blockers<br/>alloc_spikes · alloc_spike_{programs,families} · alloc_ladders<br/>alloc_ladder_rungs · alloc_directives · alloc_directive_seats")]
        T_PROG[("prog (4 schemas) · seats.forks (v1) · relay (v1)<br/>prog_records (v3, 7 EXTENDED_KINDS) · prog_cards/owed/owed_owners (v2)<br/>prog_reports/briefs/links (v1) · prog_boom_* (v2, O3 pending 10d)<br/>seats_fork_{reports,programs} · relay_* (O11 pending 10d)")]
        T_SUP[("supervision · purge · dev_roots · snapshots · warm · optimizer<br/>session_supervision · recovered_generations · unit_notices<br/>purges · purge_uses · history_captures · dev_roots · snapshots<br/>warm_bases · optimizer_passes")]
        T_EDGE[("login · neon_gate · app · refusals · proxy · mark<br/>login_{selection,signins,watch_registry,watch_health}<br/>neon_gate (singleton id=1) · app_pairings<br/>refusals_events (30 d) · proxy_exchanges (R11) · mark_* (7 tables)")]
    end

    subgraph READ["One Read Path · scripts/engine/room.py (I-4 · 124 public methods)"]
        ROOM["Room.open / Room.over(store)<br/>bounded indexed queries ONLY · zero side tables<br/>Room.session returns 47 non-secret cols (excludes binding_sha256)"]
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

## 2. Kept `SCHEMA_CODE_VERSIONS` inventory (`scripts/engine/store.py` at `346e1db56`)

| Write module (`MODULES`) | Kept schema key(s) & version | Owned tables (`_EXACT_MODULE_TABLES` or `<module>_*`) |
|---|---|---|
| `engine` | `engine` (11) | `engine_schema` (step 10 dropped `engine_once`, `engine_heartbeat`, `engine_events`, `engine_restore_receipts`) |
| `state` | `state` (5) | `programs`, `sessions`, `messages`, `cutover` |
| `operations` | `operations` (1) | `opencode_restart_runs`, `opencode_restart_requests`, `standing_stand_downs`, `program_waits`, `delete_guard_mode`, `backup_deadlines`, `archive_targets`, `program_archives`, `halt_recovery_sessions` |
| `desk` | `desk` (4) | `desk_runs`, `desk_run_items`, `desk_rulings`, `desk_ruling_{bodies,notes,evidence,fates}`, `desk_modes`, `desk_relays`, `desk_counters`, `desk_seq_log` |
| `alloc` | `alloc` (4) | `alloc_program_policy`, `alloc_queue`, `alloc_holds`, `alloc_hold_blockers`, `alloc_spikes`, `alloc_spike_{programs,families}`, `alloc_ladders`, `alloc_ladder_rungs`, `alloc_directives`, `alloc_directive_seats` |
| `prog` | `prog.records` (3), `prog.boom` (2), `prog.cards` (2), `prog.reports` (1) | `prog_records` (7 extended kinds), `prog_boom_*`, `prog_cards`, `prog_owed`, `prog_owed_owners`, `prog_reports`, `prog_report_{briefs,links}` |
| `seats` | `seats.forks` (1) | `seats_fork_reports`, `seats_fork_programs` |
| `relay` | `relay` (1) | `relay_series`, `relay_legs`, `relay_leg_{attempts,refs,handups}`, `relay_pieces`, `relay_piece_checks`, `relay_piece_check_phases`, `relay_audits`, `relay_evaluations`, `relay_standing_lines`, `relay_test_runs`, `relay_series_orders`, `relay_unstarted_legs`, `relay_work_order_items`, `relay_acceptance_recordings` (`O11` drops `relay_meta`) |
| `mark` | `mark` (2) | `mark_marks`, `mark_history`, `mark_meta`, `mark_notes`, `mark_note_parts`, `mark_tag_defs`, `mark_views` |
| `supervision` | `supervision` (1) | `session_supervision`, `recovered_generations`, `unit_notices` |
| `purge` | `purge` (1) | `purges`, `purge_uses`, `history_captures` |
| `dev_roots` / `snapshots` / `warm` / `optimizer` | `dev_roots` (1), `snapshots` (1), `warm` (1), `optimizer` (1) | `dev_roots`, `snapshots`, `warm_bases`, `optimizer_passes` |
| `login` / `neon_gate` | `login` (1), `neon_gate` (1) | `login_{selection,signins,watch_registry,watch_health}`, `neon_gate` |
| `app` / `refusals` / `proxy` | `app` (1), `refusals` (1), `proxy` (1) | `app_pairings`, `refusals_events`, `proxy_exchanges` |

- **23 retired schema names** (`seats.{tenures,duties,coverage,recoveries,mirror,waits,queue}`, `meta.{index,closes,records}`, `sb.{cursor,switch,actions,commitments,mirror,watches}`, `msg`, `strand`, `dk`, `prog.{bookkeeping,rows}`, `desk.w4e_fixture`, `mark.w4e_fixture`) remain listed in `SCHEMA_CODE_VERSIONS` strictly as `"retired"` until C7 step 7c drops them; zero live writers exist for them.
- **23 `[[non_session_actors]]`** declared in `config/field_ownership.toml` (`job:oc-boom` through `job:oc-payload-proxy`, attested via `I-3`/`I-13`).
