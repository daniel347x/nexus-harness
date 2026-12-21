# Destination 2 data map: `engine.sqlite3` single store, 20 write modules, 23 kept schemas, and `Room`

**Beacon tags:** `opc-data-map`, `opc-engine`, `opc-room-api`.
**Related diagrams:** [stores and retention](opc-stores.md) (`opc-stores`), [program core](opc-program-core.md) (`opc-program-core`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [seat allocator](opc-allocator.md) (`opc-allocator`), [host store](opc-host-store.md) (`opc-host-store`).
**Status:** Carrier rev 3 After view ([ap:AZQ9CC]): state v13 adds only `away` to `messages.kind` through the Store-owned rebuild and named exclusive maintenance act. State retains 56 session columns and the Step 12 park semantics, with no other message column, index or row change. Context Split A live overlays, published Split B routing, Mail and unrelated ownership remain unchanged. The inventory's other subsystem counts retain their cited baseline; this source view is not live activation evidence.
**WAL file-size policy:** `[ap:D6Q8XM]` rev 3 adds `Store.open`'s 64 MiB reset limit without changing the busy bound or SQLite's checkpoint ownership. This source view does not claim live activation.

One SQLite file (`engine.sqlite3`, WAL, `PRAGMA synchronous = FULL`, `PRAGMA foreign_keys = ON`, `Store.open` F1 live-store refusals and U8-P9 shared or exclusive `<store>.maintenance.lock` flock) holds every managed-state table under single-module write authorization (`Store.write`). Write-lock waiting has one bound, `BUSY_SECONDS` = 30 s, on every engine connection. `Store.open` sets it through `sqlite3.connect(timeout=BUSY_SECONDS)` and `PRAGMA busy_timeout`, and then runs its WAL, `synchronous = FULL`, `journal_size_limit = WAL_LIMIT` (64 MiB) and `foreign_keys` pragmas. `Store.reader` sets it through `sqlite3.connect(timeout=BUSY_SECONDS)` alone and runs none of `Store.open`'s pragmas. `patience()` is a per-process override with no production caller. A `BEGIN IMMEDIATE` that cannot take the writer lock within that bound raises `database is locked`. Checkpointing is SQLite's automatic PASSIVE checkpoint (default `wal_autocheckpoint`, 1,000 pages), run after COMMIT by whichever connection committed. No engine code checkpoints the store; the reused WAL file is truncated to at most 64 MiB at each log reset. This is file-size policy, not a fairness guarantee. Every managed-state read flows through **one** read path (`scripts/engine/room.py` `Room`, `131` public methods, `I-4`). There is **zero** `records` table (`[ap:ERM79I]`), **zero** Switchboard or Docket table (`[ap:U2PV19]`), and **zero** removed `[ap:95BZJ7]` or `[ap:CDRNX9]` table.

## 1. The one store (`Store`), write authorization, extension fillers, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph AUTH["Store Authority · scripts/engine/store.py + config/field_ownership.toml"]
        OPEN["Store.open(path=None, create=False, exclusive=False) / Store.reader / Store.memory<br/>F1 live-store refusals (/mnt/, test process, unadmitted checkout)<br/>U8-P9 non-blocking flock on <store>.maintenance.lock<br/>shared by default (store_maintenance); exclusive=True (store_in_use)<br/>store_missing unless create=True; validates every engine_schema row vs static SCHEMA_CODE_VERSIONS<br/>(23 kept + 23 retired until C7 step 7c) -> StoreError | StaleBuildError<br/>one busy bound, 30 s on every connection: Store.open connect(timeout=BUSY_SECONDS) + PRAGMA busy_timeout;<br/>Store.reader connect(timeout=BUSY_SECONDS) only, none of Store.open's pragmas<br/>Store.open: WAL · synchronous=FULL · foreign_keys=ON · journal_size_limit = 64 MiB (WAL_LIMIT)"]
        WRITE["Store.write(module | composition) inside BEGIN IMMEDIATE<br/>20 write modules (MODULES) · 17 ALLOWED_MODULE_COMPOSITIONS<br/>(5 ALLOWED_MODULE_PAIRS: alloc+state · desk+state · operations+state ·<br/>purge+state · state+supervision; desk combines with state or close-filler modules; warm solo)<br/>exact-table or <module>_ prefix SQLite authorizer · post-COMMIT state.wake"]
        CKPT["SQLite automatic PASSIVE checkpoint (wal_autocheckpoint default 1000 pages)<br/>run after COMMIT by the committing connection, without the writer lock<br/>no engine checkpoint caller · WAL file truncated to 64 MiB at each log reset"]
        FILL["7 Registered [[extension_fillers]] (config/field_ownership.toml)<br/>F1 login (X1,X3,X4,X13,X15) · F2 purge (X6,X12) · F3 alloc (X1,X7) ·<br/>F4 app (X14) · F5 supervision (X1,X2,X3,X5,X6,X13,X19,X20) ·<br/>F6 desk (X8,X14,X18) · F8 operations (X1,X5,X7,X21)"]
    end

    subgraph CORE["Core state Module (schema v13 · 4 tables · ZERO records table)"]
        T_ST[("state v13 · programs (22 cols incl. export_opt_out)<br/>sessions (56 cols: + four additive park columns parked_reason/parked_generation/parked_at/idle_at)<br/>messages (36 cols incl. F4 provenance and ref; kind also admits away) · cutover (3 cols)<br/>logical-open general indexes; idx_sessions_daily_counted open arm active; overlap indexes unchanged; floors 13/13")]
    end

    subgraph FEAT["Feature Modules in engine.sqlite3 (19 kept feature write modules / 22 kept schemas)"]
        T_OPS[("operations (v1 · 9 tables)<br/>opencode_restart_{runs,requests} · standing_stand_downs<br/>program_waits · delete_guard_mode · backup_deadlines<br/>archive_targets · program_archives · halt_recovery_sessions")]
        T_DESK[("desk (v4 · floors 4/4 · 11 tables)<br/>desk_runs · desk_run_items · desk_rulings<br/>desk_ruling_{bodies,notes,evidence,fates}<br/>desk_modes · desk_relays (6 kinds) · desk_counters · desk_seq_log")]
        T_ALLOC[("alloc (v4 · floors 4/4 · 11 tables)<br/>alloc_program_policy · alloc_queue · alloc_holds · alloc_hold_blockers<br/>alloc_spikes · alloc_spike_{programs,families} · alloc_ladders<br/>alloc_ladder_rungs · alloc_directives · alloc_directive_seats")]
        T_PROG[("prog (4 schemas) · seats.forks (v1) · relay (v2 · 16 tables)<br/>prog_records (v3, 7 EXTENDED_KINDS) · prog_cards/owed/owed_owners (v2)<br/>prog_reports/briefs/links (v1) · prog_boom_* (v4 · floors 4/4 · 8 tables)<br/>seats_fork_{reports,programs} · relay_* (v2, relay_meta dropped)")]
        T_SUP[("supervision · purge · dev_roots · snapshots · warm (v2) · optimizer<br/>session_supervision · recovered_generations · unit_notices<br/>purges · purge_uses · history_captures · dev_roots · snapshots<br/>warm_bases (+ idx_warm_bases_active_until) · optimizer_passes")]
        T_EDGE[("login · neon_gate · app · refusals · proxy · mark<br/>login_{selection,signins,watch_registry,watch_health}<br/>neon_gate (singleton id=1) · app_pairings<br/>refusals_events (30 d) · proxy_exchanges (R11) · mark_* (7 tables)")]
    end

    subgraph READ["One Read Path · scripts/engine/room.py (I-4 · 131 public methods)"]
        ROOM["Room.open / Room.over(store)<br/>bounded indexed queries ONLY · zero side tables<br/>three reads: Room.active_sessions · logical-open Room.open_sessions · keyset Room.parked_sessions<br/>plus Room.sessions_overlapping (un-flag-closed time window) and Room.session_is_closed (delegates to Core)<br/>Room.session projects the non-secret cols incl. the park columns; binding_sha256 excluded"]
        ROOM_LIVE["Single-session live (b) overlays (Context revision 5 · never stored in engine.sqlite3)<br/>Room.session(live=True) & Room.opencode_live_context (off-snapshot OpenCode HTTP)<br/>n=10 assistant + optional idle; executed model → exact oc_session → validated current location.directory<br/>only oc_models(directory=directory), native string unchanged; input + cache.read + cache.write<br/>same JSON and partial tokens/model/time on unavailable denominator; no Location mirror or fallback<br/>current Location is not historical assistant attribution; bulk gains zero per-session context HTTP<br/>independent last_turn_outcome (OpenCode idle/assistant error + Neon messages.reply_error)"]
    end

    OPEN --> WRITE
    WRITE -. "after COMMIT" .-> CKPT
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

State step 12, the floor-12 activation boundary, the one close-semantics helper and the bound resume gates (close spec `[ap:8A9S5O]` rev 14). X22 sits beside `sessions.park`: the one new interface, filled only by F5.

```mermaid
flowchart TB
    STEP12["state step 12 · one Store.schema tx<br/>add columns; DROP INDEX IF EXISTS + recreate six changed indexes<br/>idx_sessions_open_label UNIQUE, idx_sessions_open_engine_role, idx_sessions_open_parent_role,<br/>sessions_open_login_idx, sessions_open_pool_idx, idx_sessions_daily_counted<br/>keep idx_sessions_open_started_at and idx_sessions_close_requested_at unchanged"] --> FLOOR["min_reader_version=12; min_writer_version=12"]
    V11["v11 oc-engine, Claude/Neon host, Manager App, oc-tripwire"] -->|"stop/quiesce"| STEP12
    FLOOR -->|"start v12 residents only"| V12["coordinated activation boundary"]
    CORE["sessions.row_is_closed(row)<br/>flag set OR parked_reason='everyday'"] --> ROOMCLOSED["Room.session_is_closed delegates"]
    CORE --> WRITERS["sessions.seat · begin/complete model switch · messages.drop_body"]
    F1["F1 claude_max_seats / max_live_manager_forks"] -. "X1 resume-from-parked" .-> UNPARK["sessions.unpark"]
    F3["F3 pool_start_gate"] -. "X1 resume-from-parked" .-> UNPARK
    PARK["sessions.park (sole park writer)"] -. "everyday, after the park columns change" .-> X22["X22 · everyday park · sole filler F5<br/>_routing_close: deadline_id/base_gone_id + Deadlines.after_recipient_close<br/>F2 declares no X22: no History purge-pending"]
```

The `messages` kind carrier (state v13, [ap:AZQ9CC] rev 3). The one Store-owned `RebuildTable` step replaces the unused `rebuild_table_drop_fk` helper and its allowlist; `_authorize` is unchanged. The maintenance hold proves quiet, and the durable schema readback is the activation verdict.

```mermaid
flowchart TB
    LOCK["store.maintenance.lock<br/>Store.open and Store.reader: shared flock for the connection life<br/>Store.open(exclusive=True) and Group N restore_in_place: exclusive flock<br/>each holder refuses the others (store_maintenance · store_in_use)"] --> OPEN
    OPEN["Store.open: per connection PRAGMA foreign_keys=ON · WAL · synchronous FULL"] --> SCH
    SCH["Store.schema(name, steps, floors) under _held<br/>ordinary steps: inside the module's one write transaction<br/>RebuildTable pending: foreign_keys OFF before BEGIN (read back 0) · ON after commit, rollback or wake error (read back 1)"] --> RB
    RB["RebuildTable(table, create_sql, index_sql) · table owned by the schema's module<br/>foreign_key_check empty · CREATE table__rebuild AS SELECT · DROP table · create_sql verbatim<br/>same column definitions in order · copy back · DROP table__rebuild · index_sql<br/>same row count, inventory and index definitions · foreign_key_check empty · integrity_check ok<br/>caller DDL under the module rule · floors in the same transaction"] --> MSG
    MSG[("state v13 · messages · same 36 columns, 12 indexes, rows and ids<br/>kind CHECK: steer · ask · answer · ring · notice · carry · away<br/>declares zero foreign keys")]
    SS["supervision.session_supervision<br/>deadline_id UNIQUE · base_gone_id"] -->|"REFERENCES messages(id)"| MSG
    UN["supervision.unit_notices<br/>message_id NOT NULL"] -->|"REFERENCES messages(id)"| MSG
    BD["operations.backup_deadlines<br/>message_id NOT NULL UNIQUE"] -->|"REFERENCES messages(id)"| MSG
    BK["oc.sh backup run --tier daily: snapshot S (raw read-only copy), then due_ring's Store write<br/>oc.sh backup verify S"] --> ACT
    ACT["Floor-13 · oc.sh engine schema-apply state<br/>Store.open(exclusive=True) · state.schema.ensure · readback engine_schema state = 13/13/13 is the verdict · close<br/>then residents and timers start: the accepted-work boundary"] --> SCH
    REST["before the boundary: oc.sh backup restore N --from S --in-place (existing)<br/>after the boundary: fix forward on v13"] -.-> MSG
```

SQLite cannot change a `CHECK` in place, and foreign keys must be switched outside the transaction. The rebuild copies twice without a rename, preserving child references. Floor-13 activation and recovery follow [ap:AZQ9CC] §§4–5, after Floor-12 and compatible reader exclusions: stop the declared store users, take and verify daily snapshot S, apply, then restart what was stopped (the proxy included). A `store_in_use` refusal requires a new verified S before retrying.

## 2. Kept `SCHEMA_CODE_VERSIONS` inventory (`scripts/engine/store.py` at `2a578068a`)

| Write module (`MODULES`) | Kept schema key(s) & version | Owned tables (`_EXACT_MODULE_TABLES` or `<module>_*`) |
|---|---|---|
| `engine` | `engine` (11) | `engine_schema` (step 10 dropped `engine_once`, `engine_heartbeat`, `engine_events`, `engine_restore_receipts`) |
| `state` | `state` (13) | `programs` (22 cols), `sessions` (56 cols: Step 12 adds nullable `parked_reason` (CHECK null/idle/everyday), `parked_generation`, `parked_at`, `idle_at`), `messages` (36 cols including `ref`), `cutover` (3 cols); Step 12 narrows six partial indexes and keeps the two overlap indexes; Step 13 adds only `away` to `messages.kind` through `RebuildTable`, preserving all 12 message indexes and raising floors to 13/13 |
| `operations` | `operations` (1) | `opencode_restart_runs`, `opencode_restart_requests`, `standing_stand_downs`, `program_waits`, `delete_guard_mode`, `backup_deadlines`, `archive_targets`, `program_archives`, `halt_recovery_sessions` |
| `desk` | `desk` (4) | `desk_runs`, `desk_run_items`, `desk_rulings`, `desk_ruling_{bodies,notes,evidence,fates}`, `desk_modes`, `desk_relays`, `desk_counters`, `desk_seq_log` |
| `alloc` | `alloc` (4) | `alloc_program_policy`, `alloc_queue`, `alloc_holds`, `alloc_hold_blockers`, `alloc_spikes`, `alloc_spike_{programs,families}`, `alloc_ladders`, `alloc_ladder_rungs`, `alloc_directives`, `alloc_directive_seats` |
| `prog` | `prog.records` (3), `prog.boom` (4, floors 4/4), `prog.cards` (2), `prog.reports` (1) | `prog_records` (7 extended kinds), `prog_boom_{accounts,aliases,meta,operations,programs,reclaim,runs,waiters}`, `prog_cards`, `prog_owed`, `prog_owed_owners`, `prog_reports`, `prog_report_{briefs,links}` |
| `seats` | `seats.forks` (1) | `seats_fork_reports`, `seats_fork_programs` |
| `relay` | `relay` (2) | `relay_series`, `relay_legs`, `relay_leg_{attempts,refs,handups}`, `relay_pieces`, `relay_piece_checks`, `relay_piece_check_phases`, `relay_audits`, `relay_evaluations`, `relay_standing_lines`, `relay_test_runs`, `relay_series_orders`, `relay_unstarted_legs`, `relay_work_order_items`, `relay_acceptance_recordings` (`relay_meta` dropped in v2) |
| `mark` | `mark` (2) | `mark_marks`, `mark_history`, `mark_meta`, `mark_notes`, `mark_note_parts`, `mark_tag_defs`, `mark_views` |
| `supervision` | `supervision` (1) | `session_supervision`, `recovered_generations`, `unit_notices` |
| `purge` | `purge` (1) | `purges`, `purge_uses`, `history_captures` |
| `dev_roots` / `snapshots` / `warm` / `optimizer` | `dev_roots` (1), `snapshots` (1), `warm` (2), `optimizer` (1) | `dev_roots`, `snapshots`, `warm_bases` (v2 adds `idx_warm_bases_active_until`), `optimizer_passes` |
| `login` / `neon_gate` | `login` (1), `neon_gate` (1) | `login_{selection,signins,watch_registry,watch_health}`, `neon_gate` |
| `app` / `refusals` / `proxy` | `app` (1), `refusals` (1), `proxy` (1) | `app_pairings`, `refusals_events`, `proxy_exchanges` |

## 3. Declarative registry counts (`config/field_ownership.toml` at `173201ba2`)

- **42 `[[non_session_actors]]`** attested via `I-3`/`I-13`: `app:oc-manager-app` plus 41 `job:*` actors (`job:oc-boom`, `job:oc-allocator-loop`, `job:oc-memory-cap-watch`, `job:oc-tripwire`, `job:usage-db-{build,sample,backup}`, `job:oc-upgrade-watch`, `job:oc-base-warm`, `job:oc-engine-daily`, `job:oc-mem-{claims,ingest}`, `job:oc-optimizer`, `job:oc-engine-alert`, `job:oc-infra-watch`, `job:oc-history-{sweep,capture}`, `job:oc-engine-retention`, `job:oc-archive-daily`, `job:oc-phone-links`, `job:oc-login-watch`, `job:oc-session-recover`, `job:oc-payload-proxy`, `job:oc-standing-recover`, `job:oc-check-in`, `job:oc-allocator-check-in`, `job:oc-seat-cutoff`, `job:oc-access-heal`, `job:oc-workflowy-tab`, `job:oc-windows-watch`, `job:oc-opencode-restart`, `job:wsl-backup-{15m,1h,6h,daily,library,weekly}`, `job:oc-census`, `job:oc-export`, `job:oc-vitals`, `job:oc-wfsize`).
- **42 `[[units]]`** declared in ONE registry: `3` `continuous_service`, `3` `watchdog_daemon` (`oc-engine`, `oc-tripwire`, `oc-memory-cap-watch`), and `36` `timer_job` (`30` `pause`-class + `6` `run`-class: `oc-upgrade-watch`, `usage-db-sample`, `oc-infra-watch`, `oc-access-heal`, `oc-workflowy-tab`, `oc-windows-watch`).
- **495 `[[fields]]`** (including 112 `engine.state.*` managed rows: 22 `programs`, 52 `sessions`, 36 `messages`, 2 `cutover`), **7 `[[extension_fillers]]`**, and **2 `[[message_key_families]]`** (`F5`: `deadline:`, `base-gone:`; `F1`: `login-expiring:`, `signin-age:`, `login-config-missing:`, `login-recover:`, `claude-refusal:`).
- **23 retired schema names** (`seats.{tenures,duties,coverage,recoveries,mirror,waits,queue}`, `meta.{index,closes,records}`, `sb.{cursor,switch,actions,commitments,mirror,watches}`, `msg`, `strand`, `dk`, `prog.{bookkeeping,rows}`, `desk.w4e_fixture`, `mark.w4e_fixture`) remain listed in `SCHEMA_CODE_VERSIONS` strictly as `"retired"` until C7 step 7c drops them; zero live writers exist for them.

## 4. `sessions.row` ownership, sole F1 X1 birth writer, and converged `Room` readers

`sessions.row` is an additive nullable `TEXT` column added in `STATE_SCHEMA` step 2 (`scripts/engine/state/schema.py:188`, zero SQL default), excluded from `sessions._CORE_SESSION_COLUMNS`, and assigned by Design §12.3 to `F1` (`store_modules = []`, executing inside `sessions.start`'s enclosing `"state"` transaction). Zero core predicates in `scripts/engine/state/` read `sessions.row`. `scripts/engine/login/fillers.py` validates and writes `row` beside `context_target` once at `mode == 'start'` across all three engines (immutable on resume, honest `NULL` when omitted — with Split A wiring `oc_standing.py` `hand_over`/`recover` to pass validated optional `config/standing_roles.toml` `context_target`, `[role.inbox] = 0.30`, into that same birth writer without backfilling older standing holders), and every `sessions.row` and held-input reader — including F1's own `X1` resume, `X3`/`X4` held-input, and `X15` resolve hooks — reads strictly through `Room.over(store)` on the active transaction or read snapshot (`Room.session(..., tx=reader_tx, live=False)` and `Room.messages(..., tx=reader_tx)`):

```mermaid
flowchart LR
    subgraph CONTRACT["Aligned Ownership (After)"]
        TOML["config/field_ownership.toml:1633-1640<br/>owner_script = F1 X1(phase='record')<br/>moment = once at session birth inside sessions.start across all engines (immutable, nullable)"]
        SCHEMA["schema.py step 2 (CH-F1-1 / [ap:8F4HCI])<br/>sessions.row TEXT (nullable, zero default)<br/>beside sessions.context_target REAL"]
    end

    subgraph WRITER["Sole Writer: scripts/engine/login/fillers.py (F1 X1, store_modules=[])"]
        BIRTH["mode == 'start' · ALL 3 engines (Claude, OpenCode, Antigravity)<br/>gate-validated in x1_hook(phase='gate') before _insert_row<br/>writes context_target and row once at birth; never mutates row on resume"]
        CLAUDE_ONLY["engine == 'claude' only<br/>writes login, login_dir, login_scope on start/resume"]
    end

    subgraph ROOM_API["Single Authorized Read API: scripts/engine/room.py (Room)"]
        ROOM_SESS["Room.session(sid, tx=reader_tx, live=False)<br/>projects 51 non-secret cols incl. row/app_act/stop_note/engine/generation/login*<br/>over active Tx or _SnapshotTx"]
        ROOM_MSG["Room.messages(passed_to, state, generation, limit, tx=reader_tx)<br/>indexed over idx_messages_passed_to_state (passed / not known)"]
    end

    subgraph READERS["All sessions.row Readers Converged Through Room"]
        F1_R["F1 X1 resume (_check_claude_gate) · X3/X4 (_check_held_generation_one_input) · X15 (x15_hook)<br/>read sessions.row & held-input messages strictly via Room.over(store) on active tx/snapshot"]
        F4_R["F4 oc_optimizer & engine/optimizer/store.py<br/>ANALYST.{wallclock,tower,veto} guards"]
        F3_R["F3 background_seat_policy<br/>one-hop parent_row check (oc_seat, oc_desk, desk/store)"]
        DISP["Room clients: manager-v2/reader.py::session_meta · oc_seat.cmd_info<br/>oc_room · oc_telemetry · oc_view_sources"]
    end

    SCHEMA --> BIRTH & CLAUDE_ONLY
    TOML -. "matches Design §3.1" .-> BIRTH
    BIRTH --> ROOM_SESS
    ROOM_SESS --> F1_R & F4_R & F3_R & DISP
    ROOM_MSG --> F1_R
```

## 5. `programs.title` ownership, single writer module, and converged `Room` readers

`programs.title` is an existing nullable core `TEXT` column (`scripts/engine/state/schema.py:40`, zero SQL default, zero index, zero trigger; `config/field_ownership.toml:743–750`). It is display-only metadata: zero control-plane decider, seal, lifecycle transition, or purge/trim predicate reads it. All writes flow strictly through the single owner module `scripts/engine/state/programs.py` (`Store.write("state")`): `programs.birth` at program birth, `programs.promote` when `--title` is supplied on `quick -> full`, and Manager-only `programs.declare_title` (CAS `WHERE title IS NULL`, called by `oc_room._program_meta_set` and the removable one-time `oc_program_titles.apply_titles` client). All display consumers read `programs.title` strictly through `Room.program` / `Room.programs` with zero dynamic Workflowy fallback.

```mermaid
flowchart LR
    subgraph CONTRACT["Aligned Ownership (After)"]
        TOML_T["config/field_ownership.toml:743-750<br/>owner_script = oc_launch.seed_program_birth; oc_quick.seed_program_birth;<br/>oc_promote; oc_room._program_meta_set; oc_program_titles.apply_titles<br/>moment = at birth; on promote --title; once from null by role:primary"]
        SCHEMA_T["schema.py programs.title (unchanged in state v11)<br/>nullable TEXT, zero default, zero index"]
    end

    subgraph WRITERS_T["Sole Writer Module: scripts/engine/state/programs.py (Store.write('state'))"]
        W_B["programs.birth (unchanged)"]
        W_P["programs.promote (unchanged; quick -> full --title kept)"]
        W_D["programs.declare_title (role:primary in tx · CAS WHERE title IS NULL)"]
    end

    subgraph READ_T["Single Authorized Read API: scripts/engine/room.py"]
        R_P["Room.program / Room.programs (room.py:1177)<br/>projects row['title'] verbatim · zero Workflowy fallback"]
    end

    subgraph CONS_T["Display-Only Consumers (Zero Control-Plane Deciders)"]
        CLI_T["oc_room · oc_running · oc_starred · oc_human · oc_freeze · oc_view_now<br/>oc_archive_sealed · oc_seal_status"]
        APP_T["pane_program_cards · pane_tokens._fast_program_names"]
    end

    SCHEMA_T --> W_B & W_P & W_D
    TOML_T -. "matches Design §2.1 + Stage 4 grant" .-> W_B & W_P & W_D
    W_B & W_P & W_D --> R_P --> CLI_T & APP_T
```
