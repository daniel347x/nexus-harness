# Destination 2 data map: `engine.sqlite3` single store, 20 write modules, 23 kept schemas, and `Room`

**Beacon tags:** `opc-data-map`, `opc-engine`, `opc-room-api`.
**Related diagrams:** [stores and retention](opc-stores.md) (`opc-stores`), [program core](opc-program-core.md) (`opc-program-core`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [Desk rulings](opc-desk-rulings.md) (`opc-desk-rulings`), [seat allocator](opc-allocator.md) (`opc-allocator`), [host store](opc-host-store.md) (`opc-host-store`).
**Status:** Keeper flood guard After view, locked `[ap:0PMKJE]` rev 2 (`[ap:4ADJDY]`) over lifecycle `[ap:40QKKD]` rev 8 (`[ap:QU599U]`; rev 7 `[ap:PA86LX]`; rev 6 `[ap:ZRARMH]`). The carrier's state step 13 and lifecycle steps 14–16 (`[ap:YO65YU]`) are followed by Part C's additive state step 17 (`[ap:9GJKVO]`, `17/17`), locked stop path `[ap:4OSGL7]` rev 3 additive state step 18 (`session_stop_receipts`, `18/17`), `[ap:MTAN2E]` rev 2 data-only state step 19 (`stop_act_generation = 0`, `19/19`), and Option C-lite Step 2 `[ap:T97NBK]` rev 2 (lock `[ap:SDGRG4]`) additive **state step 20** (`programs.folder_name` + `idx_programs_folder_name`, floors `20/19`) and **prog.reports step 2** (`report_kind`, `repository`, `socket_ap`, `session_id` + `prog_reports_kind_idx`, floors `2/1`, zero SQL default, zero historical backfill); rev 7 added `operations` step 2 (`lifecycle_dispositions`, floors `1/1`), rev 8 adds no schema step, and flood guard rev 2 adds `operations` step 3 (`flood_holds`, v3, 11 tables, floors `1/1`). This describes source, not publication, migration or resident activation.
**WAL file-size policy:** `[ap:D6Q8XM]` rev 3 adds `Store.open`'s 64 MiB reset limit without changing the busy bound or SQLite's checkpoint ownership. This source view does not claim live activation.

One SQLite file (`engine.sqlite3`, WAL, `PRAGMA synchronous = FULL`, `PRAGMA foreign_keys = ON`, `Store.open` F1 live-store refusals and U8-P9 shared or exclusive `<store>.maintenance.lock` flock) holds every managed-state table under single-module write authorization (`Store.write`). Write-lock waiting has one bound, `BUSY_SECONDS` = 30 s, on every engine connection. `Store.open` sets it through `sqlite3.connect(timeout=BUSY_SECONDS)` and `PRAGMA busy_timeout`, and then runs its WAL, `synchronous = FULL`, `journal_size_limit = WAL_LIMIT` (64 MiB) and `foreign_keys` pragmas. `Store.reader` sets it through `sqlite3.connect(timeout=BUSY_SECONDS)` alone and runs none of `Store.open`'s pragmas. `patience()` is a per-process override with no production caller. A `BEGIN IMMEDIATE` that cannot take the writer lock within that bound raises `database is locked`. Checkpointing is SQLite's automatic PASSIVE checkpoint (default `wal_autocheckpoint`, 1,000 pages), run after COMMIT by whichever connection committed. No engine code checkpoints the store; the reused WAL file is truncated to at most 64 MiB at each log reset. This is file-size policy, not a fairness guarantee. Every managed-state read flows through **one** read path (`scripts/engine/room.py` `Room`, including the stop-receipt reads, `I-4`). There is **zero** `records` table (`[ap:ERM79I]`), **zero** Switchboard or Docket table (`[ap:U2PV19]`), and **zero** removed `[ap:95BZJ7]` or `[ap:CDRNX9]` table.

## 1. The one store (`Store`), write authorization, extension fillers, and `Room` (`I-4`)

```mermaid
flowchart TB
    subgraph AUTH["Store Authority · scripts/engine/store.py + config/field_ownership.toml"]
        OPEN["Store.open(path=None, create=False, exclusive=False) / Store.reader / Store.memory<br/>F1 live-store refusals (/mnt/, test process, unadmitted checkout)<br/>U8-P9 non-blocking flock on <store>.maintenance.lock<br/>shared by default (store_maintenance); exclusive=True (store_in_use)<br/>store_missing unless create=True; validates every engine_schema row vs static SCHEMA_CODE_VERSIONS<br/>(23 kept + 23 retired until C7 step 7c) -> StoreError | StaleBuildError<br/>one busy bound, 30 s on every connection: Store.open connect(timeout=BUSY_SECONDS) + PRAGMA busy_timeout;<br/>Store.reader connect(timeout=BUSY_SECONDS) only, none of Store.open's pragmas<br/>Store.open: WAL · synchronous=FULL · foreign_keys=ON · journal_size_limit = 64 MiB (WAL_LIMIT)"]
        WRITE["Store.write(module | composition) inside BEGIN IMMEDIATE<br/>20 write modules (MODULES) · 17 ALLOWED_MODULE_COMPOSITIONS<br/>(5 ALLOWED_MODULE_PAIRS: alloc+state · desk+state · operations+state ·<br/>purge+state · state+supervision; desk combines with state or close-filler modules; warm solo)<br/>exact-table or <module>_ prefix SQLite authorizer · post-COMMIT state.wake"]
        CKPT["SQLite automatic PASSIVE checkpoint (wal_autocheckpoint default 1000 pages)<br/>run after COMMIT by the committing connection, without the writer lock<br/>no engine checkpoint caller · WAL file truncated to 64 MiB at each log reset"]
        FILL["Registered fillers in config/field_ownership.toml<br/>F1 login · F2 purge X12 only · F3 allocation · F4 App<br/>F5 supervision: act-stop X22 and seal X7; no X6 routing close<br/>F6 Desk · F8 operations"]
    end

    subgraph CORE["Core state module · version 20 · five tables"]
        T_ST[("programs (+immutable folder_name + idx_programs_folder_name) · sessions · messages · cutover · session_stop_receipts<br/>sessions: live_state, last_activity_at, stop_act_generation (NULL | >=1 Claude/Neon | 0 OpenCode), explicit_closed<br/>six retired columns remain NULL; all 17 explicit sessions indexes unchanged<br/>messages keep 36 columns, away, all ids and 12 indexes<br/>session_stop_receipts: stop_id PK, exact target, intent_kind, actor/entry_point/door, requester_json,<br/>finish_mode, boundary/completion/actuation/result JSON; no session FK<br/>target/history index + partial native pending index; step 20 programs.folder_name; floors 20/19")]
    end

    subgraph FEAT["Feature Modules in engine.sqlite3 (19 kept feature write modules / 22 kept schemas)"]
        T_OPS[("operations (v3 · 11 tables; floors 1/1)<br/>opencode_restart_{runs,requests} · standing_stand_downs<br/>program_waits · delete_guard_mode · backup_deadlines<br/>archive_targets · program_archives · halt_recovery_sessions<br/>lifecycle_dispositions (step 2: Claude/Neon settled|kept per generation)<br/>flood_holds (+ idx_flood_holds_state_target, step 3: Keeper flood guard)")]
        T_DESK[("desk (v4 · floors 4/4 · 11 tables)<br/>desk_runs · desk_run_items · desk_rulings<br/>desk_ruling_{bodies,notes,evidence,fates}<br/>desk_modes · desk_relays (6 kinds) · desk_counters · desk_seq_log")]
        T_ALLOC[("alloc (v4 · floors 4/4 · 11 tables)<br/>alloc_program_policy · alloc_queue · alloc_holds · alloc_hold_blockers<br/>alloc_spikes · alloc_spike_{programs,families} · alloc_ladders<br/>alloc_ladder_rungs · alloc_directives · alloc_directive_seats")]
        T_PROG[("prog (4 schemas) · seats.forks (v1) · relay (v2 · 16 tables)<br/>prog_records (v3, 7 EXTENDED_KINDS) · prog_cards/owed/owed_owners (v2)<br/>prog_reports/briefs/links (v2 · floors 2/1 · +report_kind, repository, socket_ap, session_id) · prog_boom_* (v4 · floors 4/4 · 8 tables)<br/>seats_fork_{reports,programs} · relay_* (v2, relay_meta dropped)")]
        T_SUP[("supervision · purge · dev_roots · snapshots · warm (v2) · optimizer<br/>session_supervision · recovered_generations · unit_notices<br/>purges · purge_uses · history_captures · dev_roots · snapshots<br/>warm_bases (+ idx_warm_bases_active_until) · optimizer_passes")]
        T_EDGE[("login · neon_gate · app · refusals · proxy · mark<br/>login_{selection,signins,watch_registry,watch_health}<br/>neon_gate (singleton id=1) · app_pairings<br/>refusals_events (30 d) · proxy_exchanges (R11) · mark_* (7 tables)")]
    end

    subgraph READ["One Read Path · scripts/engine/room.py (I-4)"]
        ROOM["Room.open / Room.over(store)<br/>running_sessions · stopped_sessions · stopped_undrained_sessions · wake_candidates<br/>stopped_sessions: engine/role/program/inactivity selection before projection; activity/id keyset unchanged<br/>lifecycle_disposition · lifecycle_dispositions (active_only: d.generation = s.generation)<br/>flood_status · recipient_disposition (+ flood_hold projection via FloodGuard.active_hold_summary)<br/>stopped_undrained_sessions: indexed purge PK join, exclude purged, project purge_state (unchanged in rev 7)<br/>stop_receipt(stop_id) · stop_receipts(session_id, pending=..., ...) paged exact-target/pending read<br/>last_stop remains the four-field covering record, not the receipt history<br/>sessions_overlapping uses running or stopped activity overlap<br/>session projects live state, activity, ended_by_act and purge_state; no retired facts"]
        ROOM_LIVE["Single-session live (b) overlays (Context revision 5 + [ap:7VG0E5] rev 2 · never stored in engine.sqlite3)<br/>Room.session(live=True) & Room.opencode_live_context; Room.opencode_input_turn (off-snapshot OpenCode HTTP)<br/>Room.neon_input_turn(message_id): per-input PK snapshot over messages.replied_at / reply_error + sessions.drained_generation<br/>Room.claude_input_turn(message_id): per-input PK snapshot over sessions.drained_generation, claude_records.read_conversation(transcript_path), and shared off-snapshot I-9 read_process<br/>off-snapshot I-9 read_process only when undrained; zero writes and zero HTTP<br/>n=10 assistant + optional idle (only when UP-04 turn=='idle'); executed model → exact oc_session → validated current location.directory<br/>only oc_models(directory=directory), native string unchanged; input + cache.read + cache.write<br/>same JSON and partial tokens/model/time on unavailable denominator; no Location mirror or fallback<br/>current Location is not historical assistant attribution; bulk gains zero per-session context HTTP<br/>last_turn_outcome is a session-wide ended-turn observation gated to None while OpenCode turn=='running' or Neon turn=='prompt open'<br/>(not_known when active-turn state is unknown), shared by Room.session and Room.recipient_disposition (duplicate Neon reply SQL deleted)"]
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

Lifecycle steps 14–16 use the carrier's existing rebuild owner. Part C
([ap:9GJKVO], locked [ap:31O55P]) appends ordinary state step 17: one
`ALTER TABLE sessions ADD COLUMN explicit_closed INTEGER` with an inline
NULL-or-integer-1 CHECK, no default, backfill, index or sessions rebuild.
The original 59 columns and six-value covering CHECK remain unchanged.
`state.schema.ensure` commits version and floors 17/17 together. Writer floor
17 excludes old close adapters that omit the fact; reader floor 17 excludes
the old pills population that includes every sub-session.

The schema-only carrier is maintenance preparation, not a runtime feature
release. For Part C, the Conductor publishes the carrier first. The Manager
quiets actual store users, takes and verifies snapshot S, then runs `oc.sh
engine schema-apply state --json` through the real launcher under the exclusive
Store hold. Required readback is `outcome='v17'`, row `[17, 17, 17]`, foreign
keys enabled. Only then may the Conductor publish the Part C feature landing
and the Manager load and verify affected residents, restart timers and admit
ordinary work. Before that boundary the existing snapshot recovery rules
apply; afterwards fix forward on v17.

Locked stop path [ap:4OSGL7] rev 3 (lock [ap:RHRGEO]) appends the ordinary
additive receipt step after Part C's accepted step 17 — step 18 only if nothing
else intervenes. It creates `session_stop_receipts` with its exact-target/history
index and partial native pending index for `engine IN ('claude','antigravity')
AND finish_mode='after_turn' AND result_json IS NULL`, registers the table in
`_EXACT_MODULE_TABLES`, and adds no sessions/messages column, table rebuild,
retired-column reuse, historical backfill or native prompt-state migration.
`sessions._record_stop` is the sole admission SQL owner: inside the admitted
`cause='act'` transaction it inserts the immutable admission (stop ID, exact
target and original witness, `intent_kind` `core_act` or `native_act`, actor,
entry point, verified App door, `requester_json`, finish mode); for a Neon
exact self-close it also arms the current-generation message-row set through
`sessions.record_stop_actuation` in that transaction. That second writer alone
records boundary, collected raw ends, positive completion, actual attempts and
observed results, never changing admission, coverage or `explicit_closed`.
`Room.stop_receipt(stop_id)`, paged `Room.stop_receipts(session_id, ...)` and
the exact-target native pending read serve public consumers; `last_stop` stays
the covering record. `state.schema.ensure` commits version 18 with writer
floor 18 and reader floor 17: old Core writers cannot participate in the
receipt-aware contract, while existing readers do not misinterpret any earlier
field and keep floor 17.

The receipt step follows the same Manager maintenance route only after Part
C's carrier/schema/feature boundary completes: quiet actual holders, verified
snapshot backup, exclusive Store schema act and durable readback
(`outcome='v18'`, row `[18, 18, 17]`, foreign keys enabled), then feature
publication and supported host/resident loading verified before accepted work.
Source publication, schema application and actual loaded code are recorded
separately; no rollout coordinator, compatibility shim, feature flag or
missing-table fallback is introduced. Branch tests are not live activation
evidence.

Locked stop-act survival `[ap:MTAN2E]` rev 2 (lock `[ap:30EQI7]`) appends
data-only **state step 19** strictly after step 17 (`explicit_closed`, `17/17`)
and step 18 (`session_stop_receipts`, `18/17`): one `UPDATE sessions SET
stop_act_generation = 0 WHERE engine = 'opencode' AND live_state = 'stopped'
AND stop_act_generation IS NULL` with zero DDL, zero column/index change, and
floors **19/19** (excluding v18 stop writers that write `NULL` on OpenCode stops
and v17/v18 readers that infer OpenCode `ended_by_act` from `live_state`). Step
19 preserves the v16–v18 `ended_by_act` classification on stopped OpenCode rows
rather than reconstructing historical authorship (Tolerated: pre-migration 404
and failed-birth stopped rows receive `0`, while prospective 404 and failed-birth
rows keep `NULL`; pre-migration stranded-running rows remain untouched for
Rule C / `seat close`). Live activation follows the same Manager maintenance
route after step 18: carrier publication → quiet store users, verified daily
snapshot, exclusive `oc.sh engine schema-apply state --json` (`outcome='v19'`,
row `[19, 19, 19]`, foreign keys enabled) → feature publication → resident
reload and loaded-source verification.

`sessions._record_stop` alone actively writes `explicit_closed` inside admitted
`mark_stopped(explicit_close=True)`, and under locked stop path rev 3 also
inserts the `session_stop_receipts` admission for every admitted `cause='act'`
invocation in that same transaction. Birth requires NULL; a first close touches
activity but never the covering kind/time/note/sequence. Room projects the raw
fact separately. The existing `Room.manager_pills` selected-read SQL door selects
running Manager roles, five recent non-purged stopped primary Managers and
non-purged sub-sessions with `explicit_closed IS NULL`, then excludes closed
sub-sessions from the entire union before projection. Existing exact seat readers
and the parent index supply primary number and label-only sibling metadata,
including closed siblings, in the same snapshot. Exact-id browsing, the stopped
census, History, Mail and resume remain independent.
`Room.sessions_born` composes exact role and engine selection before its existing birth-time
keyset and projection. Fork discovery passes its recorded role; Manager-memory window reads
select only their two supported engines and primary Manager role; Neon inventory selects its
engine at the overlap owner. Complete unfiltered birth and overlap inventories stay complete.
The Neon capture read selects recorded purge engine and rowed targets through
`Room.purges_active` before hydration, without narrowing the genuine stopped-Neon inventory.
Optimizer status asks `Room.running_sessions(rows=...)` for its exact stored codebook rows;
an omitted set keeps the complete running default and an empty set selects nothing.
Program lookup passes its exact Unicode casefold substring question to the raw-row program
selection loop before projection. Null-title enumeration uses `title IS NULL` before paging
and stops consuming at the caller's requested count. Steer following uses the existing message
primary-key read or exact stored `record` selection, then its unchanged answer/watch owner.
Desk explanation readers pass the configured outcome-or-show-Dan selection before paging;
uncovered-mail status combines exact recipient and passed-to predicates through the existing
passed-to/state index. Empty explanation selection stays empty, without changing ruling or
report authority.
The Manager-memory sender join selects non-empty native ids and non-carries at Room. The V1
History sender join keeps its weaker non-null native-id contract, including an empty string.
Both preserve the existing stored sender facts rather than classifying message prose.
`Room.boom_request_run` returns the actual active or publication-recovery winner for an exact
account/configuration question; the complete `boom_runs` history remains unchanged.
`Room.unanswered_asks` owns the existing bounded page merge and uses the one ask-obligation
algorithm in the same snapshot, preserving cursor progress through filtered pages.
Boom metadata uses exact requested program and seat reads. Forklift classification retains
the complete distinct `programs.started_by` set through a narrow column-only Room read.
Allocator queue, hold, raw-ladder and directive readers accept exact stored identities before
projection or limit. Ladder JSON and rungs are selected for the actual raw scope or enabled
global/overlay/program resolution population before composition; raw versions remain intact.
Auxiliary blockers and directive seats follow their actual selected parent ids. Spike family
membership is selected before JSON hydration, preserving the existing global scope of an empty
recorded family relation; program/family attachments follow only those selected spikes.
Proxy readers select the existing refusal candidate set or recorded wire kind/states before
hydration. Login ingest exhausts selected account pages; newest account evidence asks separately
for its completed and failed winner instead of scanning successes to establish a missing failure.
`Store.reader(factory=...)` changes only SQLite connection construction; its default connection,
read-only authorizer, busy setting, floors, maintenance flock and cleanup remain unchanged.
The V1/V2 hot App doors choose the existing serialized connection and hold its lock only during
SQLite operations, never across the request's native or file work.
Rev 6 changes no schema: F5 issues no further deadline rings for `ended_by_act`
subjects, attested non-session lifecycle escalations are notices, and
`Desk.commit_ruling(deliver='recorded')` admits stored non-session asks without
an answer. Session-sent unanswered asks retain their active-answer requirement.

```mermaid
flowchart TB
    BASE["carrier step 13; away kind retained"] --> ADD["step 14: nullable lifecycle columns"]
    ADD --> REBUILD["step 15: Store-owned RebuildTable messages<br/>returned_why admits session_deleted; rang_on admits deleted<br/>same ids, allocation, 12 indexes and four inbound foreign keys"]
    REBUILD --> BACKFILL["step 16: deterministic backfills; clear retired six columns<br/>rebuild running indexes; add stopped and program indexes; floors 16/16"]
    BACKFILL --> ACTS["start / next_generation / mark_running / mark_stopped<br/>touch_activity and record_output activity_at"]
    BACKFILL --> CLOSE_SCHEMA["landing 1: additive step 17, explicit_closed NULL or integer 1<br/>same 59 original columns and 17 explicit indexes; floors 17/17"]
    CLOSE_SCHEMA --> APPLY["Manager: quiet users, verified S, exclusive schema act<br/>durable v17 / 17 / 17 with foreign keys enabled"]
    APPLY --> FEATURE["landing 2: explicit adapters -> mark_stopped -> _record_stop<br/>independent Room projection and pills predicate; Manager loads residents"]
    FEATURE --> RECEIPT_SCHEMA["stop path rev 3 (lock RHRGEO): additive step 18<br/>session_stop_receipts + exact-target/history and partial native pending indexes<br/>no sessions/messages change; writer floor 18 / reader floor 17"]
    RECEIPT_SCHEMA --> RECEIPT_APPLY["Manager: quiet actual holders, verified backup, exclusive schema act<br/>durable v18 / 18 / 17 with foreign keys enabled"]
    RECEIPT_APPLY --> RECEIPT_FEATURE["stop path landing: receipt admission, deferred self-close, actual effect evidence<br/>Manager loads/verifies supported host and resident code before accepted work"]
    RECEIPT_FEATURE --> STEP19_SCHEMA["stop-act rev 2 (lock 30EQI7): data-only step 19 (zero DDL)<br/>UPDATE sessions SET stop_act_generation = 0 WHERE engine='opencode'<br/>AND live_state='stopped' AND stop_act_generation IS NULL · floors 19/19"]
    STEP19_SCHEMA --> STEP19_APPLY["Manager: quiet store users, verified backup, exclusive schema act<br/>durable v19 / 19 / 19 with foreign keys enabled"]
    STEP19_APPLY --> STEP19_FEATURE["stop-act feature landing: OpenCode stop_act_generation=0, ended_by_act,<br/>Phase 1 settlement, oc_seat resume gate; Manager reloads residents"]
    STEP19_FEATURE --> STEP20_SCHEMA["Option C-lite Step 2 ([ap:T97NBK] rev 2 · lock SDGRG4): additive state step 20<br/>programs.folder_name TEXT + UNIQUE idx_programs_folder_name (floors 20/19)<br/>+ prog.reports step 2 (report_kind, repository, socket_ap, session_id; floors 2/1; zero backfill)"]
    STEP20_SCHEMA --> STEP20_APPLY["Manager: quiet store users, verified backup, exclusive schema-apply state (v20 [20,20,19])<br/>and schema-apply prog.reports (v2 [2,2,1]) -> reload residents + oc-phone-links"]
    ACTS --> X22["act stop: F5 X22 retires base_gone_id and retires deadline_id on explicit close or unowed stop<br/>Rule C idle eviction keeps one owed-work alarm; displaced_from_seat drops carried seat mail/seat_input from owes_work and skips automatic F5 rings<br/>seal: F5 X7 retires member deadline_id and base_gone_id"]
    ACTS --> CAPS["F1 / F3 count running; admitting resume runs X1<br/>observed reconcile runs no new cap admission"]
    BACKFILL --> TIMER["job:oc-lifecycle replaces the park and seat-cutoff jobs"]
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
| `state` | `state` (20) | `programs` (23 cols incl. immutable `folder_name` + `idx_programs_folder_name`, step 20, floors 20/19), `sessions`, `messages`, `cutover`, `session_stop_receipts`; steps 14–19 preserved unchanged (step 17 `explicit_closed` 17/17, step 18 `session_stop_receipts` 18/17, step 19 OpenCode `stop_act_generation = 0` backfill 19/19). Purge scheduling belongs to History retention, never a stop hook. |
| `operations` | `operations` (3) | `opencode_restart_runs`, `opencode_restart_requests`, `standing_stand_downs`, `program_waits`, `delete_guard_mode`, `backup_deadlines`, `archive_targets`, `program_archives`, `halt_recovery_sessions`, `lifecycle_dispositions` (rev 7 additive step 2, floors 1/1), `flood_holds` (+ `idx_flood_holds_state_target`, flood guard rev 2 additive step 3, floors 1/1) |
| `desk` | `desk` (4) | `desk_runs`, `desk_run_items`, `desk_rulings`, `desk_ruling_{bodies,notes,evidence,fates}`, `desk_modes`, `desk_relays`, `desk_counters`, `desk_seq_log` |
| `alloc` | `alloc` (4) | `alloc_program_policy`, `alloc_queue`, `alloc_holds`, `alloc_hold_blockers`, `alloc_spikes`, `alloc_spike_{programs,families}`, `alloc_ladders`, `alloc_ladder_rungs`, `alloc_directives`, `alloc_directive_seats` |
| `prog` | `prog.records` (3), `prog.boom` (4, floors 4/4), `prog.cards` (2), `prog.reports` (2, floors 2/1) | `prog_records` (7 extended kinds), `prog_boom_{accounts,aliases,meta,operations,programs,reclaim,runs,waiters}`, `prog_cards`, `prog_owed`, `prog_owed_owners`, `prog_reports` (+nullable `report_kind`, `repository`, `socket_ap`, `session_id` + `prog_reports_kind_idx`, zero backfill), `prog_report_{briefs,links}` |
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

`sessions.row` is an additive nullable `TEXT` column added in `STATE_SCHEMA` step 2 (`scripts/engine/state/schema.py:188`, zero SQL default), excluded from `sessions._CORE_SESSION_COLUMNS`, and assigned by Design §12.3 to `F1` (`store_modules = []`, executing inside `sessions.start`'s enclosing `"state"` transaction). Zero core predicates in `scripts/engine/state/` read `sessions.row`. `scripts/engine/login/fillers.py` validates and writes `row` beside `context_target` once at `mode == 'start'` across all three engines (immutable on resume, honest `NULL` when omitted — with Split A wiring `oc_standing.py` `hand_over`/`recover` to pass validated optional `config/standing_roles.toml` `context_target`, `[role.inbox] = 0.30`, into that same birth writer without backfilling older standing holders), and every `sessions.row` reader — including F1's own `X1` resume gate (`_check_claude_gate`, which keeps `HELD_TO_SUBSCRIPTION_ROOM_ROWS = {"RESEARCH.explain"}` subscription-only; the one-input-per-generation hold `X3`/`X4 send`/`X15` is deleted per `[ap:DDYLG4]` rev 3 / `[ap:GJKLY3]`) — reads strictly through `Room.over(store)` on the active transaction (`Room.session(..., tx=reader_tx, live=False)`):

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
    end

    subgraph READERS["All sessions.row Readers Converged Through Room"]
        F1_R["F1 X1 resume (_check_claude_gate)<br/>reads sessions.row strictly via Room.over(store) on active tx (X3/X4 send/X15 one-input hold deleted)"]
        F4_R["F4 oc_optimizer & engine/optimizer/store.py<br/>ANALYST.{wallclock,tower,veto} guards"]
        F3_R["F3 background_seat_policy<br/>one-hop parent_row check (oc_seat, oc_desk, desk/store)"]
        DISP["Room clients: manager-v2/reader.py::session_meta · oc_seat.cmd_info<br/>oc_room · oc_telemetry · oc_view_sources"]
    end

    SCHEMA --> BIRTH & CLAUDE_ONLY
    TOML -. "matches Design §3.1" .-> BIRTH
    BIRTH --> ROOM_SESS
    ROOM_SESS --> F1_R & F4_R & F3_R & DISP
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
