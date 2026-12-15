# The Engine Room's data today: every store by entity, and where tools ask about sessions, programs and messages

**Beacon tags:** `opc-data-map` (the entry points that write or own each store's truth, by entity) and
`opc-data-questions` (the call sites that answer *which session is this program's*, *is it alive*, *what is still
undelivered* and *is this card open*). Neighbouring diagrams keep their own depth: [stores and retention](opc-stores.md)
(`opc-stores`), [Program Core](opc-program-core.md) (`opc-program-core`, `opc-room-api`), [addressing](opc-addressing.md)
(`opc-addressing`), [backups](opc-backup.md) (`opc-backup`), [host store](opc-host-store.md), [Claude host sessions](opc-claude-host-sessions.md)
(`opc-claude-host-sessions`), [Neon host](opc-neon-host.md), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`,
`opc-fork-lane`), [Desk rulings](opc-desk-rulings.md).

**Session close / stop / carry / Room-reader seam baseline (`d2/part2` `6faeb5fc4c69891d85d6eaa115f0852c9766d44d`, tree
`00f586742e12c329da53db7191d108b72cd18013`):** the built core close/stop/seating/carry writers
(`scripts/engine/state/sessions.py` `request_close`, `stop`, `seat`, `_holder_cannot_act`, `close_failed_start`,
`wait_for_no_passing`, `owes_work`, `next_generation`; `scripts/engine/state/messages.py` `_carry_impl`/`carry`,
`_return_waiting_bound`) and the `Room` reader entry points those use (`scripts/engine/room.py` `open_sessions`,
`session`, `seat`, `seat_holders`, `session_owes_work`, `messages`, `marks`, `warm_bases`) are drawn at the bottom of
this page under **Session close, stop, carry, and Room-reader seam**. The host-side I-8 / U3-P7 stop actuator
(`Host.stop_session` → `close_task.stop_generation`) at the same `6faeb5fc4` commit is drawn in
[opc-claude-host-sessions.md](opc-claude-host-sessions.md) §0. For the companion CH-A/CH-P `Store`, `CoreExtensions`,
`Keep`/`Undo`, and `opc-program-core.md` Before, see `origin/d2/part2` `73b1ebcec` (`ef87fb3ba`, grounded at `b39b91edf`,
whose `engine/state/*` and `claude_headless/*` bytes match `6faeb5fc4` identically; `6faeb5fc4` adds `Room.warm_bases`).
Unbuilt design (`CH-CUT`, `job:oc-seat-cutoff`, `seat_cutoff_close`, F5 `last_checkin_at`, paged `Room.open_sessions`)
is excluded from the Before.

**Committed core-state, Store, extension-registry, and Keep seam baseline (`d2/part2` `b39b91edf`, tree `42aef8e7a5ab37686349bfc4be84aaceb4177b3e`):**
`scripts/engine/store.py` (static literal `SCHEMA_CODE_VERSIONS`: **12 kept** incl. `"state": (1, "kept")` and
`"prog.records": (3, "kept")`, + **21 retired**; exact-table authorization for `state` =
`{programs, sessions, messages, cutover}`, `warm`, and `seats`; writer-floor enforcement at `Store.__init__` and
inside outermost `Store.write` `BEGIN IMMEDIATE`), `scripts/engine/state/schema.py` (`STATE_SCHEMA` 4-table core DDL:
95 managed fact columns + structural `cutover.id`, 18 secondary indexes; no production `ensure()` caller yet),
`scripts/engine/state/__init__.py` & `scripts/engine/identity.py` (`CoreExtensions`, `BoundFillerContext`,
`load_extension_fillers`, `seal_write_modules`, `session_identity`, `attested_unit`, and `config/field_ownership.toml`
with `extension_fillers = []`, `message_key_families = []`, 9 verified `[[non_session_actors]]`, and 95 static
`[[fields]]` rows), Unit 2 2c core state writers (`scripts/engine/state/{programs,sessions,messages}.py`), Unit 2 2b
strictly read-only `Room` I-4 (`scripts/engine/room.py`, zero `restore_marker_state` calls), three-value OS process
oracle (`scripts/engine/state/process.py`), and the Keep / Star / `retained_keep` / multi-program Undo write seam
(`MarkStore.set_mark`/`batch`, `scripts/oc_pins.py`, `scripts/oc_starred.py`, `scripts/oc_room.py`,
`transcription-pane/{marks,server}.py`, `manager-v2/marks_bridge.py`; no `scripts/oc_mark.py` exists) are drawn from
committed `d2/part2` at `b39b91edff412b8e1b95f8e52ec2e11e3cdbdae4`. Unit 8 8c deleted `scripts/engine/meta/*` and
legacy `scripts/engine/seats/*` (keeping only `seats/__init__.py` and `seats/forks.py`); Unit 5 retired
`prog.bookkeeping` and `prog.rows` and stripped `prog.records` (v3) to 7 `EXTENDED_KINDS`. **Unimplemented After
(not built at `b39b91edf`, never drawn as present):** F8 archive tables (`archive_operations`, `archived_programs`,
etc.) and core hooks `X16` / `X17` do not exist yet; `VALID_EXTENSION_INTERFACES` holds only `X1–X10, X12–X15`
(`X11` is core). Tag-to-diagram pointers: `opc-data-map` → `docs/architecture/opc-data-map.md`; `opc-marks` → §1a
below (no separate `opc-marks.md`); `opc-stores` → `docs/architecture/opc-stores.md`; `opc-program-core` →
`docs/architecture/opc-program-core.md`; `opc-seat-lifecycle` → `docs/architecture/opc-seat-lifecycle.md`;
`opc-archive` → `docs/architecture/opc-archive.md`. Non-migrated historical sections below retain their prior recorded
`origin/main` baseline until their owning units replace them.

**Drawn from (prior non-Store baseline):** committed `origin/main` at `0a974099` (2026-12-10), with live read-only checks of every database named
here on 2026-12-07, the joined W1-G close/release authority delta (R1 engine ledger, R2 host, Syncer and
App actuators), the post-D-4 Desk cutover (`desk_*` in `engine.sqlite3`, 2026-12-10), and the W1-F2b Room
Conductor-tenure projection and Manager App C6 observation delta (`Meta._session_view` → `Room._session_data`,
`pane_room.drain_programs`, `ClaudeList`, `OpenCodePrograms`, `sessions.js`, `running-strip.js`). This is the system as
it actually runs, landed `Room` reads and remaining gaps included; it draws no unbuilt future proposals. The other
inventory paths retain their recorded baseline; joined publication and resident activation are separate. Row counts,
sizes and growth live in the program's inventory ([ap:8J9OSE]), not here. The W2-A mailbox consumer (`msg_*`,
`strand_losses`, `MailWorker`, `oc-mail-*`, `Room.mail_*`) is the live authority after the
W2-C flip: `msg_counters.cutover_state` reads `(1,'live')`, and `desk_deliveries`, `seats_deliveries` and
`sb_digest` are dropped (at `d2/part2` `075bed7dd`, P1 removes `OUTBOX_WRITES` and `Store.open`'s restore-marker
read, drops `engine_once`, `engine_heartbeat`, `engine_events`, and `engine_restore_receipts` at `ENGINE_SCHEMA`
Step 10, and restricts `Store.write` to 9 single `MODULES` or the 2 static `ALLOWED_MODULE_PAIRS`). The
retired file stores (`asks/*.json`, `doorbells/*.json`, `desk-wakes/*.sh`, `strands/ledger.json`,
`inbox-agent/log.jsonl`) have no live writer; a pre-cutover `log.jsonl` stays readable as history only. The W4-B
program-records delta is woven below: `engine.sqlite3` `prog_records` + `prog_meta` behind `ProgRecords` are the truth
for the card's local sections, the seal ledger and the Seal Queue; `prog.{cards,reports,rows}`, `seats.forks`, and module
`relay` (16 tables) in `engine.sqlite3` are truth; `program-cards/CORE.json` and `relay/*.json`+`.lock` are retired
one-time migration inputs; Workflowy cards/reports/fork receipts/relay pages render strictly one-way;
`GET /api/app/metadata` serves all 12 App descriptor families. `program-seals.jsonl` and `seal-queue.json` are retired; the atomic seal's Docket leg joins
W3-A's real `engine.dk`.
The W4-C Boom cutover ([ap:0OECIY]) makes `prog_boom_*` the one standing-account, run, operation and waiter authority
(`scripts/engine/prog/boom.py`), read through read-only `Room.boom*` and `BoomBridge` and written only by `Boom`,
and retires the per-program `entry.json`, `run.json` and `program.json`.
The W5-B.5 delta moves V2's mark reads wholly onto `Room` (`mark_revisions`, `notes(subject_prefix,
capture_meta)`, `note_versions`, `rulings`), gives each program a `card_summary` in
`meta_program_summaries` v2, puts the 11-row `rules.program_status` back under one owner, and records
`manager-v2/v2.sqlite3` as Companion Store #10 (Group `V`, derived UI read model, never an authority).
The W5-B.6 delta reads NOW through one shared `Room` per run: exact indexed session windows
(`Room.sessions(since=…, programs=…, launched_by=…, include_history=…)` over `meta_sessions_age`,
`meta_sessions_program` and the partial `meta_sessions_launched_by`), `Room.program_reach(handles)` over one
`history/archive.sqlite3` read (`COALESCE(kind, '') != 'warm'`, exact live ∪ archive ids), and the retired
`oc_meta._room_watch_wait` probe deleted from all six callers. At `d2/part2` `b39b91edf`, `Store`'s schema, version and ownership seam uses static literal `SCHEMA_CODE_VERSIONS`
(12 kept incl. `"state": (1, "kept")` and `"prog.records": (3, "kept")`, + 21 retired; no lazy import, no default `0`),
`ENGINE_SCHEMA` Step 10 (`engine` floors `10/10`), `_EXACT_MODULE_TABLES["state"]` including `cutover`, and B2
writer-floor enforcement inside the outermost `Store.write` `BEGIN IMMEDIATE` (with `Act.intend/done/release` removed),
drawn alongside Unit 2 2b/2c's `engine.state` writers, `CoreExtensions`, and `Room` I-4 in the final section below.

**Single-source identity codecs and structured codes (H19).** Five zero-dependency stdlib codecs are the only
parsers and formatters for every identity stored here — `anchor_ids.py` (AP handles), `session_ids.py` (runtime
session ids), `manager_session_ids.py` (Manager-Session ids), `memory/ids.py` (Desk/Memory ids) and
`engine/seats/address.py` (the eight logical addresses) — and each exports a JSON-serializable
`grammar_descriptor()` for `H20`'s `GET /api/app/metadata`; their grammar and `AddressKind` forms are drawn in
[addressing](opc-addressing.md). Every machine reason, error and problem they feed is one closed, non-English code
(`reason_obj`, `problem_obj`, `END_REASONS`, `PROBLEM_CODES`, `ROOM_ERROR_CODES`, `HOLD_REFUSAL_CODES`,
`POLICY_ERROR_CODES`, `RESOLVE_REASON_CODES`), never an English substring or a colon-packed string, and the C23
static guards in `scripts/test_engine_guards.py` keep every migrated file delegating to those codecs.

## 1. Stores grouped by entity, with their writers

Solid arrows write; dotted arrows are the main readers. "truth" marks the one store whose loss loses the fact; every
other box for the same entity is a copy or projection.

```mermaid
flowchart LR
    subgraph W["Writers"]
        CCH["Claude host<br/>(claude_host.sh: Store.put, Store.agy_put)"]
        OCS["OpenCode service :4096"]
        AGY["Antigravity CLI (Neon)"]
        CLI["oc.sh launch / seat / room / steer / ask<br/>(oc_launch.bind_row, oc_room, oc_steer, oc_ask)"]
        KEEP["oc-engine keeper, 5 s<br/>(Meta.step, Close.step, Seats, Switchboard, Door)"]
        DESK["Desk seat + oc_desk<br/>(engine.desk)"]
        HIST["oc_history.capture (15 min)"]
        UDB["oc_usage_db.build (15 min)<br/>usage_db_quota.sample (5 min)"]
        APP["Manager App :9911<br/>(marks, notes, stars; SealQueue over prog_records)"]
        HUB["AppRoomHub · sole App engine reader<br/>one short shared Store → Room + MarkStore<br/>frozen RAM publications · zero idle engine FDs"]
        PROGREC["ProgRecords (scripts/engine/prog/)<br/>sole prog_* writer: card locals, seal ledger, SealQueue;<br/>atomic seal Store.write(('prog','seats','msg','dk'))"]
        WFD["NEXUS daemon<br/>(every Workflowy write)"]
        EXP["oc_export (1 min)"]
        STRW["oc_strands.sweep<br/>(oc-strands.timer, 2 min)"]
        BAK["oc.sh backup<br/>(backup.engine, backup.decisions)"]
        ISL["engine.meta.islands (one-way mirror writer)<br/>oc_pause · oc_policy · oc_records_check --sync-mirrors"]
    end

    subgraph SES["Sessions and conversation turns"]
        NAT[("native truth: ~/.claude/projects/*.jsonl ·<br/>opencode.db session_v2 / session_message / session_part ·<br/>~/.gemini/antigravity-cli brain/ + conversations/*.db")]
        HOSTDB[("host.sqlite3 (control-only): sessions, cards, receipts, controls, escalations ·<br/>agy_sessions, agy_sends, agy_sources, agy_delivery, agy_live + typed satellites<br/>(truth for Claude/Neon host control state)")]
        HISTDB[("history/archive.sqlite3 (v3/v4): sessions (lowercase role, H19 ids/ordinals,<br/>is_subagent/agent_id), bodies, session_turns (author_kind, segments_json), facts, units<br/>(truth after a trim)")]
        USE[("usage.sqlite v6: sessions, calls, turns, tool_calls<br/>(turns/tool_calls: Claude + OpenCode only; additive typed columns,<br/>tap_observations.match_kind, tap_state; config/{tool_taxonomy,repo_path_kinds}.toml)")]
        META[("engine.sqlite3 meta_sessions (+7 typed cols, has_card1)<br/>assignment_at + accepted qualifying_assignments<br/>(rebuildable index, all three runtimes)")]
        CLOSE[("engine.sqlite3 meta_session_closes<br/>(truth for per-generation close and release)")]
        ACT["Door lifecycle transport<br/>close/seed futures · OpenCode shell DELETE"]
        CLOSEHEALTH["Room.closes / session / health<br/>read-only generation receipts and durability"]
        REAP["oc_managers.reaping_health → server._reaping_status<br/>→ App paintReaping (numeric/boolean, non-green)"]
    end

    subgraph PRG["Programs"]
        ROOT[("Workflowy program root: program_interface · policy · quick_state · program_pause<br/>(ONE-WAY human mirrors via engine.meta.islands; program_interface.sessions ≤2-row mirror<br/>+ frozen pre-cutover sessions_archive parts; ConductorState, card, seal note)")]
        MPROG[("engine.sqlite3 meta_programs (+8 typed cols; legacy policy frozen after cutover), meta_legs (rebuilt: reuses status)<br/>(rebuildable projection; tenures live in seats_tenures)")]
        TRUTH[("engine.sqlite3 meta_program_truth + meta_leg_landings<br/>(DURABLE: meta.records, OUTSIDE meta.index.TABLES, so oc.sh meta rebuild never erases it)<br/>sensitivity_class · job/card/SkyView/Brief/ProjectMap pointers · source_commit<br/>leg status/outcome/landing_seq (CAS) · result episode · note_revision<br/>Step 3 episode_settled ONLY on meta_leg_landings; all three reopen writers clear it")]
        SUMS[("engine.sqlite3 meta_program_summaries + engine_events kind_id<br/>(meta/ owner; per-program listing summaries with semantic<br/>coverage_fingerprint and dual next_transition_at; the change feed)")]
        CARDS[["RETIRED: Library app-marks/program-cards/CORE.json<br/>(one-time oc.sh room cards migrate input; zero live writer)"]]
        CARDSDB[("engine.sqlite3 prog.cards · prog.reports · prog.rows (truth):<br/>prog_cards + prog_owed/owed_owners + prog_reports* + prog_bookkeeping_rows/ledger_items<br/>CardsStore/ReportsStore/RowsStore CAS · migrated_at gates")]
        FORKDB[("engine.sqlite3 seats.forks (truth): seats_fork_reports · seats_fork_programs<br/>ForkReports CAS · fork.reported event; Workflowy 🍴 Result/🚜 Forklift one-way mirrors")]
        RELAYDB[("engine.sqlite3 relay (truth; 12th module): relay_* (16 tables) + relay_meta<br/>RelayStore CAS · relay/*.json + .lock RETIRED (one-time oc.sh relay migrate input)<br/>return_lanes.py · conductor_bookkeeping.py · plugins/relay-leg-guard.ts read Room.relay_status/roots")]
        PROGDB[("engine.sqlite3 prog_records + prog_meta (truth):<br/>15 closed kinds · program_config = sole policy authority · pause until→due_at ·<br/>CAS version · zero json_extract · records_migrated_at gate ·<br/>engine_typed_migrated_at/verified_at + cutover_digests · seal_queue_meta")]
        BKDB[("engine.sqlite3 SCHEMA prog.bookkeeping (W4-D truth):<br/>prog_bookkeeping_meta (migrated_at gate, exit 75) ·<br/>prog_conductor_state · prog_conductor_items ·<br/>prog_operation_journals · prog_bookkeeping_reclaim")]
        ND[("nexus-data Git programs/ & docks/ (readable copy)<br/>+ root & unit manifest.json (nexus-export-index/1, nexus-export-unit/1)")]
        ALLOC[("engine.sqlite3 alloc_* (17 tables: policy, look_state, queue, holds, blockers,<br/>spikes, spike_programs, spike_families, ladders, ladder_rungs, directives,<br/>directive_seats, actuations, price_runs, price_cells, artifacts, notices)<br/>truth for the queue, holds, ladders, policy and every look; Allocator sole writer")]
        ROOM["Room.program: meta_programs + prog_records(pause) through rules.pause_now + work_facts + clock_passes + allocator<br/>Room.allocator: SQLite union + oc_seat_posture.neon_validation_closed() (neon-native-quota.json)"]
        OPT[("optimizer/programs/CORE.json: wallclock-state/2<br/>cadence only; per-program flock and pass-session CAS")]
    end

    subgraph REC["Sockets and records (anchor points)"]
        SOCK[("Workflowy sockets, steers, Q&A, results (truth)")]
        KINDS[("engine.sqlite3 meta_records (+10 typed cols), meta_retypes<br/>(truth for record kind)")]
        JOUR[("Library workflowy/state: activity-YYYY-MM.jsonl,<br/>freeze-register.jsonl; archive JSON + archive_catalog")]
    end

    subgraph MSG["Messages"]
        HELD[["RETIRED at W2-C: oc.sh steer --queue process memory<br/>(a held send is now a msg_messages row with when='idle')"]]
        MAIL[("engine.sqlite3 msg_messages · msg_records · msg_attempts<br/>(W2-C's one live mailbox)")]
        INBOX[("engine.sqlite3 seats_items (typed subject/reason + unique ingress mail_id)<br/>seats_batches (7 days): desk_state · offer_token · item_count/message_id<br/>+ engine_events (log.jsonl is read-only history)")]
        DOOR[["DROPPED at P1 Step 10: engine_once<br/>(Act.intend/done/release &amp; Store.once removed from Store)"]]
        SB[("engine.sqlite3 sb_watches (owner/target kind+ref) · sb_switch (after_kind/return_source)<br/>sb_actions (return_page_*) · sb_commitments (seat_kind/parent_seat/model_pinned/pinned_model)")]
        FILES[("RETIRED at W2-C: asks/*.json · doorbells/*.json ·<br/>desk-wakes/*.sh + user timers (no live writer)")]
        STR[("engine.sqlite3 strand_losses + strands/last.json:<br/>OpenCode shell losses, one notice through Mail<br/>(ledger.json/ledger.lock retired)")]
        RCPT[("host.sqlite3 receipts / agy_sends ·<br/>opencode.db session_message")]
    end

    subgraph BOOM["Boom standing accounts and build runs (W4-C)"]
        WAITB["oc_socket_wait.boom_wait<br/>Room.boom_run + prog_boom_waiters every 5 s"]
        BRIDGEB["BoomBridge + server.py Handler._boom_route<br/>read-only Room; 503 + Retry-After pre-migration; operation_id dedup"]
        BOOMW["Boom (scripts/engine/prog/boom.py)<br/>sole writer · claim/publish/failure fences · zero-I/O Keeper step"]
        ROOMB["Room.boom / boom_run / boom_runs<br/>(Store.reader · retry eligibility · owner_process &amp; waiter_process_counts via read_process)"]
        BOOMDB[("engine.sqlite3 prog_boom_meta · prog_boom_programs/aliases<br/>prog_boom_accounts · prog_boom_runs · prog_boom_operations<br/>prog_boom_waiters · prog_boom_reclaim")]
        BOOMBLOB[("view-summaries/v2/‹uuid›/blobs/‹run_id›.md (immutable)<br/>questions/‹record_id›.json (permanent) · cut_path · scratch")]
    end

    subgraph DSK["Desk rulings and cards"]
        RUL[("engine.sqlite3 desk_* (truth):<br/>desk_rulings + bodies/notes/evidence/fates,<br/>desk_runs · desk_run_items · desk_proxy_rounds/desk_proxy_answers ·<br/>desk_modes · desk_seq_log · desk_counters<br/>(desk_deliveries DROPPED at W2-C; rounds/pending.json gone)")]
        RUNS[("memory/desk/runs/DK-*/ scratch (never scanned)<br/>· requests/active/ for non-Desk kinds")]
        RULARC[("nexus-data memory/archive/rulings-pre-db/ ·<br/>desk-modes-pre-db.yaml (read-only pre-D-4)")]
    end

    subgraph MRK["Browser-local drafts and trails (per device)"]
        BROWSER[("browser localStorage: unsent composer words,<br/>Send journals, View trail and drafts (per device)")]
    end

    subgraph MEM["Dan's memory"]
        IDX[("~/.cache memory/index.sqlite3 (v3 L1-L6 index; derived)")]
        CLAIMS[("~/.local/state memory/claims.sqlite3 (truth: 9 tables, Group P)<br/>→ one-way S10 nexus-data memory/claims/*.md, horizon.md")]
    end

    subgraph SEAT["Seats and standing roles"]
        TEN[("engine.sqlite3 seats_tenures, seats_duties,<br/>seats_coverage, seats_waits (truth)")]
    end

    subgraph USG["Usage and backups"]
        LED[("usage.sqlite calls, quota_readings, refusals<br/>(truth once native sessions are trimmed; v6 additive typed columns,<br/>tap_observations.match_kind, tap_state; read via connect(..., readonly=True))")]
        BDEC[("backup/decisions/ + shrink-credits.json ·<br/>E:\\WSL-Backup\\receipts\\{health,alarms}.json")]
    end

    CCH --> HOSTDB
    CCH --> NAT
    AGY --> NAT
    OCS --> NAT
    HIST --> HISTDB
    UDB --> USE
    UDB --> LED
    KEEP --> META
    CLI -->|"Allocator: commit_directive_and_notify / commit_look_checkpoint"| ALLOC
    ALLOC -.-> ROOM
    META -.->|"accepted work; Tower-filtered clock passes"| ROOM
    ROOM -.-> OPT
    KEEP -->|"Close.step"| CLOSE
    CLI -->|"Room.close / handover"| CLOSE
    CLOSE -.->|"injected Door close/seed futures"| ACT
    ACT -->|"Host.close_session → close_task.admit<br/>via Runtime.close for Neon · exact close identity"| HOSTDB
    ACT -->|"OpenCode handover: DELETE shell + interrupt"| OCS
    HOSTDB -.->|"card/1 release.previous + health.syncer"| CLOSE
    CLOSE -.-> CLOSEHEALTH
    CLOSEHEALTH -.->|"Room.health().data.closes"| REAP
    KEEP --> MPROG
    KEEP --> TRUTH
    KEEP --> SUMS
    KEEP --> KINDS
    KEEP --> INBOX
    KEEP --> DOOR
    KEEP --> SB
    KEEP --> TEN
    KEEP -->|"Boom.step + prog:boom_runs / prog:boom_blobs slots"| BOOMDB
    BOOMW --> BOOMDB
    ROOMB -->|"SELECT only"| BOOMDB
    BOOMW -. "verified body blobs" .-> BOOMBLOB
    BRIDGEB --> ROOMB
    WAITB --> ROOMB
    BRIDGEB -->|"CAS rebuild / ask"| BOOMW
    CLI --> ROOT
    CLI --> MAIL
    CLI --> SOCK
    CLI -->|"room boom · view_run"| ROOMB
    WFD --> ROOT
    WFD --> SOCK
    WFD --> JOUR
    DESK --> RUL
    DESK --> RUNS
    DESK --> CLAIMS
    APP -.->|"Room.card* / owed / reports (Store.reader)"| CARDSDB
    APP -->|"SealQueue / card locals (ProgRecords)"| PROGREC
    APP --> BROWSER
    CLI -->|"oc.sh seal / room seal / card wait"| PROGREC
    PROGREC --> PROGDB
    KEEP -.->|"Watches.step / MailWorker.deliver (read-only SELECT)"| PROGDB

    APP -->|"POST /api/boom"| BRIDGEB

    EXP --> ND
    BAK --> BDEC
    MAIL --> RCPT
    DOOR --> RCPT
    STRW --> STR
    ISL --> ROOT
    PROGDB -.->|"pause/policy rows"| ISL

    TRUTH -.->|"index.put_program / put_leg overlay"| MPROG
    TRUTH -.->|"Room.program_sensitivity / Room.leg"| ROOM
    ROOT -.->|"registry rows"| MPROG
    HOSTDB -.->|"HostClaude / HostAntigravity feeds"| META
    NAT -.->|"ServerOpenCode feed"| META
    META -.->|"Room sessions and exact-ID evidence"| HUB
    MPROG -.->|"Room programs and single-snapshot seals"| HUB
    PROGDB -.->|"Room.policy / prog_records / seal* (Store.reader)"| ROOM
    PROGDB -.->|"shared-Store card locals, seals and queue"| HUB
    CARDSDB -.->|"shared-Store Room.card* / owed / reports (zero CORE.json reads)"| HUB
    CLI -->|"oc.sh seat report · room fork"| FORKDB
    CLI -->|"oc.sh relay *"| RELAYDB
    FORKDB -.->|"Room.fork_report / fork_reports"| ROOM
    RELAYDB -.->|"Room.relay_*"| ROOM
    SUMS -.->|"Room.programs and Room.changes"| HUB
    HUB -.->|"immutable RAM and closed named reads"| APP
    RUL -.-> IDX
    HISTDB -.-> IDX
    CLAIMS -.->|"changed_since"| IDX
```

### 1a. Marks, notes and views: one engine store, no JSON fallback (W5-A)

Every star, Keep, showcase entry, bookmark, item star, round read, tag, model choice, session
name, note and saved/recent view lives in `engine.sqlite3` `mark_*` through ONE `MarkStore`
(writes) and `Room` (reads). Mark mutations emit `MARK_EVENT_KINDS` in the same transaction:
`mark.changed`, `mark.note_changed`, `mark.view_changed`, `mark.tag_def_changed` and
`mark.meta_changed`, with `subject = domain_kind:entity_id`; these are record-only notifications,
not inbox news. `Store.last_tx_event_id` becomes visible only after the outer commit, including
nested effects, and is `None` after rollback or an event-free write. `MarkStore.last_event_id`
exposes it; `SessionPins.last_event_id` retains each calling thread's own commit.
The App reads through `AppRoomHub`, sharing one short read-only Store between Room
and MarkStore, never opening a separate SessionPins reader. It applies non-tag events
with entity lookups; `tag:<subject>` invalidates one indexed subject-scoped tag cohort,
not an ambiguous assignment PK. Frozen `MappingProxyType` snapshots contain the ten
mark route kinds, names, sessions/programs/cards, seals, pauses, placements and queue.
Post-commit App writes wait up to 2 s for their event cursor; failure is a no-store
HTTP 503 with `committed: true` and `snapshot_fresh: false`.
The Library `app-marks/` documents, `round-reads/`,
`item-favorites/` and `app-marks/recovery/` are one-time import inputs only
(`oc.sh room mark import-legacy` → `parity` → `--archive-legacy`); the four co-residents
(`program-cards/`, `program-seals.jsonl`, `seal-queue.json`, `first-messages.json`) were outside this cutover, and
Tail Packet 3 now retires `program-cards/` too (`oc.sh room cards migrate` one-time input; `program-seals.jsonl` and
`seal-queue.json` already moved into `prog_records`/`prog_cards`), leaving only `first-messages.json` outside
`engine.sqlite3`. Until the import records `mark_meta.migrated_at`, every live mark path fails
closed (CLI exit 75, App HTTP 503). W2–W4 tables are not claimed live here.

```mermaid
flowchart LR
    subgraph CLI["CLI & Memory Consumers (Zero JSON Fallback)"]
        HT["history_trim.py (plan/trim_one)<br/>oc_carry_forward.py"]
        MN["memory/app_notes.py<br/>(L1 dan / L3 summary,overview)"]
        PINS["oc_pins.SessionPins (13 callers)<br/>SessionNames (4 callers)"]
    end
    subgraph APP["Manager App :9911 (Desktop & /m)"]
        JS["static/marks.js · view-history.js · item-tags.js · note-editor.js<br/>(opaque view_id · structured note_parts ·<br/>per-device localStorage view_trail wrapper)"]
        MK["marks.py Registry (10 *Kind adapters)<br/>ItemStars · RoundReads · SessionNames · ViewRoots<br/>Showcase · Bookmarks · SessionNotes · MarkDocument · note_saves"]
        HUB["AppRoomHub · immutable RAM<br/>marks + sessions/programs/cards + seals/pauses/queue<br/>body/version reads are closed named methods"]
        JS -->|"/api/marks/* & /api/claude/rename"| MK
        HUB -->|"RAM reads"| MK
    end
    subgraph ENG["engine.sqlite3 · scripts/engine/mark/ (Group N 15m+daily)"]
        MS["MarkStore (Store.write('mark') · CAS version · migrated_at gate)"]
        T1["mark_marks (star|keep|showcase|bookmark|tag|read|name|model)<br/>prefixed cc-/agy-/ses_ (F16 gone) · B-tree read range"]
        T2["mark_tag_defs (8-color vocab · atomic delete cascade)"]
        T3["mark_notes + mark_note_parts (dan|summary|overview · captured)"]
        T4["mark_views (opaque view_id · root_kind/root_ref/render_spec_json)"]
        T5["mark_history (absorbs app-marks/recovery/ & C8 versions)"]
        T6["mark_meta (migrated_at · round_reads_since · view_roots_limit · rev:*)"]
        RM["Room.marks / notes / note / views / view / mark_history<br/>(Store.reader() · narrow limit=20 · oc.sh room)"]
        MS --> T1 & T2 & T3 & T4 & T5 & T6
        T1 & T2 & T3 & T4 & T5 & T6 --> RM
    end
    MIG["One-Time Idempotent Import<br/>oc.sh room mark import-legacy → parity → --archive-legacy<br/>(mark-only; program-cards/ retired separately by Tail Packet 3's oc.sh room cards migrate; first-messages.json stays)"]
    MK --> MS
    PINS --> MS
    RM --> HT & MN & PINS
    RM -->|"App's one reader boundary"| HUB
    MIG -. "single tx version=1" .-> MS
```

#### Keep, Star, `retained_keep`, and Multi-Program Undo write seam (committed Before at `d2/part2` `b39b91edf`)

All Keep and program-star writes converge on one SQLite mutator, `MarkStore.set_mark`
(`scripts/engine/mark/store.py:485–558`), inside `Store.write("mark")` (or an enclosing `MarkStore.batch(fn)`
transaction, `:1192–1196`, zero network/filesystem I/O). Two distinct paths activate `mark_marks(kind='keep')` inside
`set_mark`: (1) direct `set_mark(subject, "keep")` (requires an active `star` row, else `MarkNotFoundError`), and
(2) `retained_keep` restar (`:522–536`): calling `set_mark(subject, "star")` on a cleared row whose
`meta.retained_keep == True` reactivates the cleared `kind='keep'` row (`cleared_at = NULL`, version bump,
`mark_history` `restored_from: "retained_keep"`) **in the same transaction before updating the `star` row**.

No `scripts/oc_mark.py` file exists. All six real production Keep / Undo adapters at `b39b91edf` are:
1. `scripts/oc_pins.py`: `SessionPins.set` & `SessionPins.mark` (each one `ms.batch`), `SessionPins.apply_batch`
   (`:240–260`, ONE outer `ms.batch` over multi-key changes), `SessionPins.restore` (`:283–312`, multi-program Undo in
   ONE outer `ms.batch` skipping active stars and calling `set_mark(star, set_at=..., preserve_set_at=False)` — which
   still fires `retained_keep` restoration if present — plus `set_mark(keep)` when `entry.mark == 'keep'`), and
   `star_new_program`.
2. `scripts/oc_starred.py`: `run` (`:152–157`, CLI `--keep`/`--unkeep` → `SessionPins.mark` per core; `--clear` →
   `SessionPins.remove_many`).
3. `transcription-pane/marks.py`: `PinsKind` / `StarsKind` (`:632`, `:705`, behind `POST /api/marks/stars` → `SessionPins.apply_batch`).
4. `transcription-pane/server.py`: `Handler._pins_route` (`:4240–4279`, `POST /api/pins` → `SessionPins.mark`/`set`)
   and `Handler._program_cards_route` (`:5405–5440`, `POST /api/program-cards/restore` → `SessionPins.restore`).
5. `manager-v2/marks_bridge.py`: `mutate_mark` (`:1685–1986`, `POST /api/v2/marks`, bypasses `SessionPins` and calls
   `MarkStore.set_mark` directly for `kind='star'` at `:1804–1809` via `_star_program_or_session` and `kind='keep'` at
   `:1812–1822`).
6. `scripts/oc_room.py`: `_mark_cli` (`:2455–2492`, `oc.sh room mark set|clear` → `MarkStore.set_mark` directly).

**Committed Before qualifications at `b39b91edf`:** `MarkStore.set_mark` has **no archive fence or `X16` hook** yet
(unimplemented After). `engine.state.sessions.stop` reads Keep marks in-transaction via
`Room(tx.store).marks(kind="keep", subject=f"program:{held_program}", tx=tx)`; `Room.trim_facts`,
`oc_archive_sealed.keep_marks`, and `oc_carry_forward._room_marks` read Keep marks read-only via `Room.marks`.
`MarkStore` still carries pre-P1 `tx.event(...)` and `self._store.last_tx_event_id` calls (removed from `Store` at
`ENGINE_SCHEMA` Step 10), and `scripts/engine/mark/addresses.py` still imports deleted `engine.seats.address` —
pre-port `d2/part2` seams retained on disk until the marks unit lands.

```mermaid
flowchart LR
    subgraph CALLERS["Real Keep / Star / Undo Adapters at b39b91edf (no oc_mark.py)"]
        STAR_CLI["scripts/oc_starred.py:run<br/>--keep/--unkeep → SessionPins.mark<br/>--clear → SessionPins.remove_many"]
        PINS_ROUTE["transcription-pane/server.py<br/>_pins_route → SessionPins.mark / set<br/>_program_cards_route /restore → SessionPins.restore"]
        MARKS_ROUTE["transcription-pane/marks.py:StarsKind<br/>POST /api/marks/stars → SessionPins.apply_batch"]
        V2_BRIDGE["manager-v2/marks_bridge.py:mutate_mark<br/>direct MarkStore.set_mark (star &amp; keep)<br/>bypasses SessionPins"]
        ROOM_CLI["scripts/oc_room.py:_mark_cli<br/>oc.sh room mark set/clear → direct MarkStore.set_mark"]
    end

    subgraph PINS["scripts/oc_pins.py · SessionPins (single-tx MarkStore.batch wrappers)"]
        SP_SINGLE["set(key, pinned) / mark(key, keep|None)<br/>one ms.batch per call"]
        SP_BATCH["apply_batch(changes) (:240-260)<br/>ONE outer ms.batch over multi-key changes"]
        SP_RESTORE["restore(entries) (:283-312) · Multi-program Undo<br/>ONE outer ms.batch; skips active stars;<br/>set_mark(star, preserve_set_at=False) + set_mark(keep)"]
    end

    subgraph MARK_OWNER["scripts/engine/mark/store.py · MarkStore (Store.write('mark'), zero network I/O)"]
        MBATCH["MarkStore.batch(fn) (:1192-1196)<br/>opens outer Store.write('mark')"]
        SETMARK["MarkStore.set_mark (:485-558)<br/>1) kind='keep': requires active star (else MarkNotFoundError)<br/>2) kind='star' on cleared row w/ retained_keep=True (:522-536):<br/>   reactivates kind='keep' BEFORE updating star in same tx<br/>(no archive fence / X16 at b39b91edf)"]
        MDB[("engine.sqlite3<br/>mark_marks · mark_history · mark_meta")]
    end

    subgraph KEEP_RD["Keep Readers"]
        STOP_RD["engine.state.sessions.stop<br/>Room(tx.store).marks(kind='keep', tx=tx)"]
        TRIM_RD["Room.trim_facts · oc_archive_sealed.keep_marks ·<br/>oc_carry_forward._room_marks (Room.marks)"]
    end

    STAR_CLI --> SP_SINGLE
    PINS_ROUTE --> SP_SINGLE
    PINS_ROUTE --> SP_RESTORE
    MARKS_ROUTE --> SP_BATCH
    SP_SINGLE & SP_BATCH & SP_RESTORE --> MBATCH --> SETMARK
    V2_BRIDGE --> SETMARK
    ROOM_CLI --> SETMARK
    SETMARK --> MDB
    MDB -.-> STOP_RD & TRIM_RD
```

### 1b. The Manager App V2 boundary: Room-only reads, Companion Store #10 (W5-B.5)

V2 asks the engine only through `Room` and writes only through `MarkStore` mutators (opened via
`engine.store.default_path()`, closed in `finally:`: `0` idle engine FDs). Its five read extensions are
`Room.mark_revisions` (canonical `round_reads_since` + `rev:round-reads:<shard>`), `Room.notes(subject_prefix=...)`
with `capture_meta_json` (≤ 1024 B, allowlisted keys), `Room.note_versions`, `Room.rulings` (newest-first
composite cursor, `sent.receiptChars`), and the 5-key session `display` (`cwd`, `actual_model`,
`actual_effort`, `workflowy_ready`, `quota_halt`). `manager-v2/v2.sqlite3` is Companion Store #10, a derived UI
read model (`sessions`, `turns`, `cursors`; Group `V`, 30-day rolling export) that never backs `Room.turns`; V2
never reads `host.sqlite3`.

Status and card summaries are forwarded, never re-derived: `Room.programs` serves the 11-row
`rules.program_status` (`turn_live` Row 4 before `done`/`halted` Row 5, unfulfilled `seal_requested` Row 6a and
an active `scheduled_wait` Row 6b before `open_legs` Row 7, with no `open_work` parameter anywhere) and the
materialized `card_summary` (`meta_program_summaries` v2, ≤ 200 chars, `None` while the program's records are
unread) to the V2 Programs pane and the updater's `notify()`.

## 2. Program and session: the copies, and who answers "which session is live"

`usage.sqlite` stays outside `engine.sqlite3` and tracks accounting units (`lane:`, `job:`, `session:`, `manager:`,
`unattributed:`) alongside program roots; `usage_db_sources.classify_sessions`, `oc_view_usage.run_usage`, and
`oc_posture.outside_lane` attribute non-program sessions from their birth-stamped `accounting_owner` (inheriting a
parent's program or stamped lane for helpers/subagents) with display names from `config/session_kinds.toml` and
`config/standing_roles.toml` while pre-cutover rows stay unchanged.

The row codes themselves have one owner: `config/stamp_rows.json`, declared as JSON (`schema_version` 1) and loaded
only by `scripts/oc_stamp.py` through the standard library's `json`, with a stat-keyed cache and live reload;
`oc_stamp.ROWS` is a read-only mapping over it. Every role-code projection reads that registry rather than a table of
its own: `usage_db_sources.role` (the ledger seat role), `usage_db_lines.kind_of` (the work kind),
`oc_telemetry._row_to_role`, `oc_allocator`'s solver seat kinds, and `rules.role_group`/`role_block` for posture's
display groups and the allocator's seven blocks. Structured word and label readers likewise delegate to
`oc_stamp.resolve_word_row` / `canonical_label_role`: explicit alias `row_code`, generic `audit_position_rows`
and `declared_role_labels` live in this same JSON registry; Meta keeps no private role dictionaries. These additive
fields do not change the read-only `stamp_rows` metadata projection. The separation is strict (A5): `config/session_kinds.toml` keeps
session kinds (`lifetime_class`, `accounting_owner`, `default_row`), `config/standing_roles.toml` keeps standing roles
(`row`, duties), neither declares row codes, both validate their row references against `oc_stamp.ROWS`, and
`oc_stamp` imports none of them — nor `engine`, nor `tomllib`.

`Room` (`scripts/engine/room.py`, read-only verbs over `Store.reader()` plus explicit close/hold commands), `Meta`
(`Meta._session_view` → `Room._session_data`, projecting `tenure`, `conductor_n`, `is_conductor`, and
`kind='conductor'` from the open `seats_tenures` rows in registry order across Claude, OpenCode, and Neon — Meta keeps
no tenure table of its own, its index step 9 drops `meta_tenures` — while excluding
Conductor self-forks and codebook workers and keeping Neon's `role=worker` host wire stamp untouched; plus
`rules.acting_conductor`, `rules.conductor_now`, `rules.current_conductor`, `oc_common.current_conductor`), and
`Seats.resolve` (`engine/seats/address.py`) provide the shared three-runtime read layer across Claude, OpenCode, and
Neon. Manager App observers (`ClaudeHostObserver`, `OpenCodeNativeObserver`) consume Room
Conductor tenure and C6 observation through AppRoomHub's immutable RAM; desktop and `/m`
keep their existing browser projections. W1-F3 closes the policy and blocker gaps: `Room.policy(P)` (typed
`prog_records(program_config)`, zero live Workflowy HTTP, fail-closed `unknown`) is the one policy reader for Groups 1–7,
`Room.active_conductor_blocker` is the one
active-Conductor launch guard (7 rules over 36 cells, retired tenures drained), and `scripts/oc_policy.py` is the
only Workflowy-writing policy orchestrator while `ProgRecords.set_program_config` owns the SQLite write.
`seats_tenures` is the sole tenure authority; `Meta.step` observes each program root's raw `program_interface.sessions`
rows read-only (never a write), and the Keeper adopts forward rows and repairs the bounded two-row root mirror one way
through `engine/seats/mirror.py`. Migration #8 adds the eight policy columns to `meta_programs`
(`stage_config_handle`, `policy_source`, `policy_json`, `policy_coverage`, `policy_revision`,
`superseded_root_policy`, `policy_as_of`, `policy_last_error`), `Meta._plan` coalesces a 12-field
`_card_context_fingerprint` into one `session.context` event (`oc_inbox_agent.RECORD_ONLY`; suppressed when
`seat.ended` fires in the same transaction), the fat `AGY_FACTS['context']` copy is deleted, and `card/1` carries the
single-carrier `context` (≤ 512 B), `display`, public `account` (`{label, identity, epoch?}`, zero `config_dir`) and
`prompt_drift` projected through `Room._session_data`.


```mermaid
flowchart TD
    subgraph STAMP["Written at launch (the stamps)"]
        REG["Workflowy root: program_interface.sessions MIRROR<br/>(written one way by tenures.bind + oc_registry.sync_root_mirror; repaired by the Keeper)"]
        OCMD["opencode.db session_v2.metadata<br/>(program, socket, parent_seat, conductor_n)"]
        CCREC["host.sqlite3 sessions.record + cards<br/>(program, socket, parent, role)"]
        AGYREC["host.sqlite3 agy_sessions + agy_versions<br/>(program, socket, parent; a Conductor is role=worker)"]
    end
    subgraph COPIES["Copies made later"]
        MS["engine.sqlite3 meta_sessions / meta_programs<br/>(Meta.step; rebuildable index, read-only toward seats_tenures)"]
        US["usage.sqlite sessions.program_root, socket"]
        HS["history archive.sqlite3 v3/v4:<br/>sessions (lowercase role, H19 native_uuid & manager_ordinal/sub_ordinal,<br/>is_subagent/agent_id), session_turns, units"]
    end
    REG --> MS
    OCMD --> MS
    CCREC --> MS
    AGYREC --> MS
    OCMD --> US
    CCREC --> US
    AGYREC --> US
    CCREC --> HS
    OCMD --> HS

    subgraph ANS["Shared three-runtime read layer on 0a974099"]
        ROOM["Room (scripts/engine/room.py, read-only verbs over Store.reader + close/hold commands)<br/>_session_data projects Conductor tenure/conductor_n/is_conductor across 3 runtimes;<br/>oc_meta.open_room / room_holder / members / on_sockets · oc.sh room"]
        META_ANS["Meta & rules: acting_conductor, conductor_now,<br/>rules.current_conductor & oc_common.current_conductor (delegate to Meta)"]
        ADDR["Seats.resolve (engine/seats/address.py) · Switchboard._resolve"]
        COPY["oc_claude_view.conversation (sole 3-runtime copy reader beneath Room.turns)"]
    end
    MS --> META_ANS --> ROOM
    META_ANS --> ADDR
    CCREC -.-> COPY
    AGYREC -.-> COPY
    OCMD -.-> COPY
    HS -.-> COPY
    COPY --> ROOM

    subgraph RD["Readers (migrated to Room / Seats.resolve + exact-ID native joins)"]
        STEER["oc_steer.run (Seats.resolve + per-lap logical re-resolve;<br/>resolve_conductor legacy fallback) · oc_ask.resolve (Seats.resolve)"]
        ENG["oc_engage.conductor_card / build_card (Room, 3 runtimes)"]
        VIEW["oc_view_now.window_inventory / program_sessions ·<br/>oc_running.collect_running (Room + exact-ID native joins)"]
        PEEK["oc_peek / oc_search (Room membership + oc_claude_view.conversation)"]
        PANE["AppRoomHub: sole Manager App engine reader<br/>ClaudeHostObserver and OpenCodeNativeObserver over RAM<br/>cards, marks/pins, View, shape, turns, launch defaults, health and queue<br/>desktop and /m · zero idle engine FDs"]
        FRZ["oc_freeze.live_sessions · oc_seal.quiescence<br/>(Room + assessment; zero private 3-runtime calls)"]
        FORK["oc_seat.conductor_of / start_conductor_fork ·<br/>oc_manager_fork.start_conductor · seat_turn.read_state · oc_standing.read_session"]
        SNAP["oc_sessions.programs_from_meta · oc_telemetry · oc_doorbells · oc_optimizer"]
        LPRE["oc_launch / oc_preflight (Room.active_conductor_blocker + Room.policy; zero private native busy/occupancy probes)"]
    end
    ADDR --> STEER
    ROOM --> ENG
    ROOM --> VIEW
    ROOM --> PEEK
    ROOM --> PANE
    ROOM --> FRZ
    ROOM --> FORK
    ROOM --> SNAP
    ROOM --> LPRE
    CCREC -.->|"card/1 & native metadata"| PANE
    AGYREC -.->|"card/1 & native metadata"| PANE
    OCMD -.->|"exact-ID metadata"| VIEW
```

### W4-A: seats_tenures is the one tenure authority (Component After-Diagram)

```mermaid
flowchart LR
    BF["One-Time Backfill (tenures_backfill.py)<br/>reads root sessions: + ALL sessions_archive parts<br/>populates seats_tenures (version=1 + report_ap/briefs/authority/<br/>entry_action/human_present/model/variant)"]
    ST["seats_tenures (SOLE AUTHORITY)<br/>(scope, role, number, sub_ordinal) + version CAS + dock_ap<br/>+ report_ap (substr/NOT GLOB CHECK) + briefs_json + authority<br/>+ entry_action + human_present + model + variant"]
    RM["Room.tenures / Room.tenure / Room.holder / Room.holds"]
    MIR["Workflowy Root Mirror (ONE-WAY, &lt;=2 rows)<br/>current open + immediately preceding closed<br/>(repaired by Keeper via seats/mirror.py)"]
    CALLERS["ALL 25 Production Files Migrated<br/>17 External + oc_freeze_sweep + oc_archive_cut + 3 Meta + 3 Registry/Common/Quick<br/>(oc_common.extract_yaml_block raw YAML · oc_view.cached_registry deleted)"]
    FRZ["Frozen Pre-Cutover sessions_archive Parts<br/>archived by oc_archive_daily<br/>(oc_view_story._registry_fixture skip-only)"]
    BF --> ST --> RM --> CALLERS
    ST -. "one-way mirror repair (Keeper)" .-> MIR
```

### W4-D: `prog.bookkeeping` is the Conductor state authority (Component After-Diagram)

`engine.sqlite3`'s `prog.bookkeeping` schema (`SCHEMA_NAME = "prog.bookkeeping"`, `OWNERS["prog"] = "prog"`) is the
sole operational authority for a program Conductor's baton and operation ledger after `migrated_at`; the Workflowy
`⚙️ ConductorState`, the `#pinned` `📁 Conductor history` Dock and the `Handoff facts` header are one-way projections.

Every live producer's message waits in ONE place: a `msg_messages` row in `engine.sqlite3`, committed behind
`Mail.require_live()` (exit 75 until W2-C flips the cutover to `(1,'live')`). No live sender holds a message in process
memory, in one file per target, or in a Git commit. A row's `when` says which turn it takes — `now`, `idle` (the
recipient's next turn) or `with_next` (a note that rides the next send) — and `not_before` delays a Desk wake. A
settled row is never rewritten, and a superseded one is withdrawn, never re-sent.

```mermaid
flowchart LR
    BK[("engine.sqlite3 SCHEMA prog.bookkeeping<br/>prog_bookkeeping_meta · prog_conductor_state · prog_conductor_items<br/>prog_operation_journals · prog_bookkeeping_reclaim")]
    LC["_light_context (root depth 1) · scope_inventory (named scopes only)<br/>0 history_dock_ap children read"]
    SAGA["OperationJournal saga<br/>conductor-bookkeeping/&lt;core&gt;/&lt;digest&gt;/<br/>Phase 0 → 2 (one SQLite commit) → 4"]
    WF["One-way Workflowy projection<br/>⚙️ ConductorState &lt;= 8 KiB · 📁 Conductor history Dock (#pinned, connective)<br/>Conductor log · / Report · NNN / run · (&lt;= 2 KiB) · Handoff facts &lt;= 512 B"]
    REC["Keeper SQLite-only &lt; 5 ms retention →<br/>detached oc.sh room bookkeeping reclaim (30d terminal journal_dir, 90d rows)"]
    TEN["seats_tenures.report_ap + version CAS (W4-A)"]
    BK --> LC --> SAGA --> BK
    TEN --> LC
    SAGA -->|"Phase 3 keyed"| WF
    BK --> REC
```

`prog_bookkeeping_meta.migrated_at` gates every writer and every `--baton` read with exit `75`
(`bookkeeping_migration_pending`); `Bookkeeping.on_program_seal` runs inside `ProgRecords.seal`'s atomic
`("prog","seats","msg","dk")` transaction and is installed as a default seal hook by `engine.prog`.

## 3. Where a message waits until it is delivered: the W2-C Mail authority

After the W2-C flip (`msg_counters.cutover_state = (1,'live')`) every producer commits one `msg_messages` row and only
`MailWorker` sends natively: no second queue, file store or delivery seam remains.

```mermaid
flowchart LR
    subgraph Producers["All Live Engine Room Producers (canonical scripts/oc.sh · zero fallbacks)"]
        STEER["oc_steer (run*, run_manager, run_inbox)"]
        ASK["oc_ask (when='now' default, Mail.answer)"]
        DESK["engine.desk (commit_ruling, finish_run)<br/>("desk","msg") outbox"]
        SB["Switchboard._wake / Watches.step<br/>("sb","msg") outbox"]
        SEATS["Seats batch/clock/health/handover/recover<br/>("seats","msg") outbox"]
        STRAND["oc_strands.sweep<br/>("strand","msg") outbox"]
        ALLOC["Allocator: commit_directive_and_notify · commit_look_checkpoint<br/>begin/attach/finish/resolve_external_actuation<br/>("alloc","msg") outbox"]
        CNOT["Claude/Neon Host ConductorNotices<br/>(warm-restarted on Mail)"]
    end

    subgraph Core["engine.sqlite3 — Live Mail Authority (msg_counters.cutover_state = (1,'live'))"]
        MSG["msg_messages · msg_attempts<br/>msg_handover_obligations · msg_records<br/>msg_counters · strand_losses"]
        CUT["engine/msg/cutover.py (one-time flip)<br/>• run_cutover_census (0 /proc/*/fd reads)<br/>• import_and_flip (5 cohorts idempotent)<br/>• Store.drop_retired_tables (closed allowlist)"]
        KEEP["Keeper.run_pass (5 s)<br/>• Mail.step (zero native I/O, spawns workers)<br/>• Keeper._settle: sb: non-message acts ONLY"]
        ROOM["Room + oc.sh room mail*<br/>(sole read/resolve/cutover API)"]
        EVT["engine_events + msg_messages<br/>(sole inbox digest/publish source)"]
    end

    subgraph Workers["Detached Runtime Workers & Retained Door Seam"]
        MW["oc-mail-{claude,opencode,antigravity}<br/>MailWorker.take -> write_started_at -> Door.send_prepared -> Door.look"]
        SBA["Switchboard actions.py:161 (retained sb: act)<br/>-> Door.send (key.startswith('sb:') ONLY)<br/>settled by Switchboard.settle"]
    end

    subgraph Retired["DELETED / RETIRED AT W2-C"]
        DEL_T["DROPPED TABLES:<br/>desk_deliveries · seats_deliveries · sb_digest"]
        DEL_C["DELETED CODE:<br/>Seats.deliver · address.deliver · address.elsewhere<br/>4-file OnceCancelled/guard chain · Door.settle<br/>Keeper._settle msg branch · seats:deliveries slot<br/>desk/migrate.py · sb_digest SQL"]
        DEL_F["RETIRED FILE WRITES:<br/>asks/*.json · doorbells/*.json · desk-wakes/*.sh<br/>strands/ledger.json + ledger.lock<br/>inbox-agent/log.jsonl (read-only history only)"]
    end

    STEER & ASK & DESK & SB & SEATS & STRAND & ALLOC & CNOT --> MSG
    CUT -. "one-time import + atomic drop + flip" .-> MSG
    CUT -. "drops" .-> DEL_T
    KEEP --> MSG
    KEEP --> MW
    MSG --> ROOM
    MSG --> EVT
    SBA -. "non-message sb: only" .-> KEEP
```

`MailWorker` is the only native sender: `take` commits custody, `deliver` stamps `write_started_at` in a fresh
`BEGIN IMMEDIATE`, and `Door.send_prepared`/`Door.look` perform and read the native send. The one retained `Door.send`
is Switchboard's `sb:` wake act (`actions.py:161`), settled by `Switchboard.settle`; the one-time
`engine/msg/cutover.py` importer ran the five cohorts, dropped the three retired tables and flipped the counter
atomically.

### Inbox ingress: admission is not arrival

`oc_steer.run_inbox` uses the single `_enqueue_mail` seam. Mail liveness and explicit key / about / resend
deduplication precede a counter-only `reserve_item_number`; external Workflowy capture runs with no SQLite lock.
`commit_inbox_enqueue` then commits `msg_messages`, `msg_records` and `seats_items(state='sending', mail_id)`
in one `("seats","msg")` transaction. Only a pending row emits `on_dispatch`; no sender callback claims delivery.
A typed question opens or reuses one post-commit `D-n` with both `message=mail_id` and `key=inbox:<n>`.

```mermaid
flowchart TD
    STEER["run_inbox -> _enqueue_mail<br/>preflight / dedup -> reserve n -> external record"] --> COMMIT["commit_inbox_enqueue<br/>one seats + msg transaction"]
    COMMIT --> DB[("seats_items sending + mail_id<br/>msg_messages + msg_records")]
    DB --> OUTCOME["Mail / MailWorker outcome transaction<br/>nine outcome paths; six composition seams"]
    OUTCOME -->|"delivered"| NEW["queue.on_mail_settled<br/>sending -> new"]
    OUTCOME -->|"withdrawn / returned"| TERMINAL["sending -> undelivered<br/>outside OPEN and KEEP; prune by settled_at"]
    OUTCOME -->|"pending / delivering / held / uncertain"| WAIT["No ingress change"]
    OUTCOME --> MIRRORS["Desk -> outgoing batch return -> ingress<br/>non-shadowing, declared upfront"]
    SIBLINGS["meter check / memory cap / History Keep plan"] -->|"Room.mail_get by id or deterministic key"| DB
```

`seats.queue` Step 5 is additive with zero reader/writer floor bump. Its partial unique `seats_items_mail` index
is the sole steady-state ingress join; native message ids, displayed `M-n`, outgoing batch reply ids and `D-n`
are distinct. Every item write uses `_upsert_item_row` to keep JSON and SQL synchronized.
Real outcome settlement is atomic, leaves unattempted admitted resolution's `delivered_to` honestly `None`,
and never reopens non-`sending` work or closes a question. Queue events use dedicated `SEATS_QUEUE_KINDS`,
not the tenure / fork `SEATS_KINDS` subscriber family.

### W3-A Decisions layer (`dk_decisions`, authority fence, `Docket.applied` & `Docket.step`)

The W3-A decisions layer gives one module the single ownership of every Engine Room decision: `engine.dk.Docket` writes `dk_decisions` in the same SQLite transaction as the Desk fate and the Mail message, while `Keeper` advances resume debt and handover state on its indexed 5-second pass with zero Workflowy HTTP.

```mermaid
flowchart LR
    subgraph CALLERS["Producers & Readers (One API, Zero Second Store)"]
        INBOX["oc_inbox_agent (admit/hold)<br/>→ Docket.open → seats_items.decision_id<br/>→ batch._as_offered (pure pass-through)"]
        DESKCLI["oc_desk (run/rule/fate)<br/>Desk.create_run · commit_ruling · record_fate"]
        ROOMCLI["oc.sh room decisions · decision D-n|DR-… · cards<br/>room decide open|answer|applied|close|backfill<br/>(exit 5 on stale holder / superseded rev / unknown)"]
        ENGAGE["oc_engage.owed_question / build_card<br/>→ Room.decisions(program=P, open_only=True)"]
    end

    subgraph DK["scripts/engine/dk/ (Module 'dk' · OWNERS['dk']='dk')"]
        DKSCHEMA[("engine.sqlite3<br/>dk_decisions (+refs_json, CHECK json_valid)<br/>dk_counters · dk_handover_watermarks<br/>partial idx: open · resume_owed")]
        DOCKET["Docket<br/>open · effective (computed, dan&gt;manager&gt;desk)<br/>instruction_valid · answer · applied (§6.11 4 tests)<br/>close · close_for_seal · on_desk_* · backfill_cohort"]
        DKSTEP["Docket.step (Keeper 5 s pass · 0 WF HTTP · 0 resume)<br/>30m resume-reminder:D-n · 60m resume-review:D-n<br/>moot/paid/sealed auto-close · paused quiet<br/>pre-W4 handover:program:[ap:P]:N backstop"]
    end

    subgraph PEERS["Shared engine.sqlite3 Modules & Locks"]
        DESKDB[("scripts/engine/desk/<br/>desk_run_items.decision_id<br/>desk_rulings.decision_id · desk_ruling_fates<br/>desk_rulings_open_cards (parity)")]
        MSGDB[("scripts/engine/msg/ (W2)<br/>msg_messages (about=D-n, about_rev, fenced/supersedes)<br/>Mail.send · Mail.withdraw · MailWorker")]
        ROOM["Room Facade (Store.reader read-only)<br/>decisions · decision · cards · program · holds"]
        LOCKS["Docket.applied ONLY (outside SQLite write tx):<br/>oc_seal.program_lock → ProgramCards.sync →<br/>Meta.program(fresh=True) → 4 tests →<br/>ProgramCards.resume + read-back verify"]
    end

    INBOX -->|"Store.write('dk')"| DOCKET
    DESKCLI -->|"Store.write(('desk','dk','msg'))"| DOCKET & DESKDB & MSGDB
    ROOMCLI -->|"read-only"| ROOM
    ROOMCLI -->|"Store.write(('dk','desk','msg')|('dk','msg'))"| DOCKET
    ENGAGE -->|"read-only"| ROOM
    DOCKET --> DKSCHEMA
    DOCKET -->|"Mail.send / withdraw (tx=tx)"| MSGDB
    DOCKET -->|"Desk.record_fate (tx=tx)"| DESKDB
    DOCKET -->|"applied only"| LOCKS
    DKSTEP -->|"Store.write(('dk','msg'))"| DKSCHEMA & MSGDB
    MSGDB -. "MailWorker take & write-mark calls instruction_valid(tx, msg)" .-> DOCKET
    DKSCHEMA & DESKDB & MSGDB --> ROOM
```

## 4. Every store at a glance

| Entity | Store and location | One row / file is | Truth or copy | Written by |
|---|---|---|---|---|
| Sessions | `~/.claude/projects/<slug>/<uuid>.jsonl` | one Claude conversation | truth (prose) | Claude Code |
| Sessions | `~/.local/share/opencode/opencode.db` `session_v2`, `session_message`, `session_part` | one OpenCode session / message / part | truth | OpenCode service |
| Sessions | `~/.gemini/antigravity-cli/{brain,conversations}/<native-uuid>` | one Neon native conversation | truth (prose) | Antigravity CLI |
| Sessions | `claude-headless/host.sqlite3` `sessions`, `cards` (incl. `cards_by_quota`), `receipts`, `controls`, `escalations`, … | one Claude conversation record (incl. per-session `last_rate_limit_*` frame fields) / card / send receipt / control or attention alert | truth for host control state; per-session rate-limit frames and `busy` predicates also feed Claude start admission ([opc-claude-seats.md](opc-claude-seats.md)) | Claude host `Store` |
| Sessions | `host.sqlite3` `agy_sessions`, `agy_sends`, `agy_sources`, `agy_delivery`, `agy_live`, `agy_events`, `agy_event_order`, `agy_cards`, `agy_versions` | one Neon execution / Send / native source / retained delivery pointer / active-generation binding; native-hook offsets, byte-ordered steps, card and version | truth for Neon host control state | Claude host `Store.agy_put` |
| Session closes | `engine.sqlite3` `meta_session_closes` (`meta.closes`) | one generation's admission, teardown, absence and release receipt; old generations remain visible | truth | `Close.admit` / `Close.step`; host `close_task` and natural exit write the `card/1` release evidence; read by `Room` through Meta only. By-hand `oc.sh seat close` / `oc_agy.close` ask the host directly and write no row |
| Turns | `usage.sqlite` `turns`, `tool_calls`, `calls` (v6 additive typed columns: `calls.billing_provider`/`billing_account_label`/`billing_account_kind`, `sessions.is_subagent`/`seat_role_id`/`work_kind`/`attribution_kind`/`attribution_source`/`launched_by`; `config/{tool_taxonomy,repo_path_kinds}.toml`; readers on `connect(..., readonly=True)`) | one input turn / tool call / model call | derived; truth for calls once natives are trimmed | `oc_usage_db.build` |
| Turns | `history/archive.sqlite3` `sessions`, `bodies`, `session_turns`, `facts`, `units` | one archived conversation, and one persisted turn authorship (`author_kind`, offset-addressed `segments_json` with no prose duplicated) | truth after a trim (v3/v4: closed lowercase `role`, H19 `native_uuid` + manager ordinals, subagent flags; `oc.sh history migrate` metadata-only v2→v3 and `oc.sh history backfill-turns`; an unmigrated v2 fails closed with `ArchiveMigrationRequired`) | `oc_history.write_session` |
| Programs | Workflowy program root (`program_interface.sessions` ≤2-row human mirror, `sessions_archive` parts, the `program_interface`/`policy`/`quick_state`/`program_pause` islands, ConductorState, card, seal note; 📇 cards, 🖼️ HTML reports, bookkeeping/ledger rows and relay pages are one-way mirrors) | one program's authored human notes plus the one-way human mirror of the tenure, policy, pause, card, report, bookkeeping and relay authorities | mirror / projection only (the typed authorities are SQLite; islands via `engine.meta.islands`; never read back as authority after the typed cutover) | `oc_launch`, `oc_registry`, Conductors, `oc_seal`; `tenures.bind` + `oc_registry.sync_root_mirror` (tenure rows); `oc_pause` / `oc_policy` / `oc_records_check --sync-mirrors` (islands); `oc_card`, `oc_html`, `conductor_bookkeeping`, relay renderers |
| Programs | `engine/engine.sqlite3` `meta_programs` (+8 typed columns; the eight W1-F3 policy columns frozen after cutover), `meta_legs` (rebuilt: reuses `status`), `meta_sessions` (+7 typed columns, `has_card1`, `launched_by`), `meta_cursors` (typed bookmark columns), `meta_index_meta` (singleton; `meta_tenures` dropped at W4-A), and `seats_tenures` as the one tenure authority | one program / socket leg / session / typed cursor / index singleton / Conductor tenure | rebuildable projection (`seats_tenures` projects Conductor `tenure`/`conductor_n`/`is_conductor`/`kind='conductor'` via `Meta._session_view` → `Room._session_data` in registry order; the policy authority is `prog_records(program_config)`; read via read-only `Room` / `Store.reader` / `Room.policy` in `oc_meta.py`, `pane_room.py` and the Groups 1–7 consumers, zero direct `meta_*` SQL in App readers) | `Meta.step` (read-only toward `seats_tenures`); `ProgRecords.set_program_config` through `oc_policy` for the policy row |
| Listing summaries | `engine.sqlite3` `meta_program_summaries` (`meta.index`, schema v3) | one program's listing summary, its semantic `coverage_fingerprint`, its dual-boundary `next_transition_at` and its `card_summary` (≤ 200 chars, display prose only; `None` while the program's records are unread) | rebuildable (rebuilt by `Meta.step`; never migrated) | `Meta.step` / `engine/meta/index.py` (Part B one-time v3 card refresh and the pre-commit `prog.card_changed`/`prog.owed_changed` refresh); read by `Room.programs` only |
| Events | `engine.sqlite3` `engine_events` (**dropped at P1**, `ENGINE_SCHEMA` Step 10) | formerly change-feed rows (`Store.event`/`Tx.event`/`EVENT_KINDS` deleted from `scripts/engine/store.py` at `075bed7dd`) | dropped from `Store` at P1 (unmigrated `Room.changes` / producer callers remain for later units) | none in `Store` |
| Policy | `engine.sqlite3` `alloc_program_policy`, `alloc_look_state` and the 15 extended `alloc_*` tables (`alloc_queue`, `alloc_holds`, `alloc_hold_blockers`, `alloc_spikes`, `alloc_spike_programs`, `alloc_spike_families`, `alloc_ladders`, `alloc_ladder_rungs`, `alloc_directives`, `alloc_directive_seats`, `alloc_actuations`, `alloc_price_runs`, `alloc_price_cells`, `alloc_artifacts`, `alloc_notices`) | one program policy / global or program look / one queue entry, hold, spike, ladder, directive, actuation, price run and cell, artifact or notice | truth after explicit legacy cutover; `actions.sqlite3`, `state.json`, `statements.json` and `settings.json` carry no allocator authority (each `perform_look` still writes `looks/<stamp>[-N].json`, `looks/<stamp>-problem-input.json`, and non-atomic `cockpit.txt` under `$OC_ALLOCATOR_STATE`, registered in `alloc_artifacts`, and `latest_record` reads `look_snapshot` back from disk) | `Allocator` only (`commit_directive_and_notify`, `commit_look_checkpoint`, `begin/attach/finish/resolve_external_actuation`, `reconcile_step`, `prune_step`, `reclaim_artifacts`); `Room.allocator*` reads one WAL snapshot without migrating (`Room.allocator()` additionally folds in `oc_seat_posture.neon_validation_closed()`, reading private `api-key-usage/neon-native-quota.json` and `antigravity.login_account()`), and `[ap:153CP4]`/`[ap:UM3CSW]` are strictly one-way post-commit mirrors |
| Optimizer | `optimizer/programs/<CORE>.json` `wallclock-state/2` | clock start/done, assessed work snapshot, skip, releases and bounded Tower history | local cadence state, never work identity | `oc_optimizer.mutate_state`, per-program flock and pass-session CAS |
| Programs | `engine/engine.sqlite3` `prog_records`, `prog_meta` | one program record (wait, milestone, stop, resume, pause, program_config, the seven extended kinds), one program's seal-ledger row, or one SealQueue entry / the cutover gate and queue counters | truth (15 closed kinds; `program_config` is the sole policy authority and `pause` carries `until` as `due_at`; CAS `version`, zero `json_extract`; `program-seals.jsonl` and `seal-queue.json` retired) | `ProgRecords` (sole `prog_*` writer); read by `ProgramCards`, `oc_seal_ledger`, `SealQueue`, `Room.prog_records`, `Room.policy`, `Room.program` and the pane witnesses |
| Programs | `engine/engine.sqlite3` `meta_program_truth`, `meta_leg_landings` (`meta/records.py`, **outside** `meta.index.TABLES`) | one program's durable truth row / one socket's durable landing row | truth (survives `oc.sh meta rebuild`: sensitivity class, job/card/SkyView/Brief/ProjectMap pointers, source commit; leg status, outcome, landing source/sequence, episode ids, note revision, `episode_settled` solely on the landing row) | `Meta.step`, `Meta.land_leg` / `Meta.reopen_leg`, one-time `typed_migrate` (non-empty complete all-closed running marked cohort only); read by `Room.program`, `Room.program_sensitivity` and `Room.leg` |
| Programs | `engine/engine.sqlite3` `prog_bookkeeping_meta`, `prog_conductor_state`, `prog_conductor_items`, `prog_operation_journals`, `prog_bookkeeping_reclaim` (`SCHEMA_NAME = "prog.bookkeeping"`) | one program's cutover gate / Conductor baton / tracked item / operation journal row / queued terminal journal directory | truth for Conductor state and operation journals after cutover (90-day item and row retention; open items are never pruned) | `engine.prog.bookkeeping.Bookkeeping` (sole writer; `Bookkeeping.on_program_seal` runs inside `ProgRecords.seal`'s atomic transaction); the `Keeper` SQLite-only slots start at most one detached `oc.sh room bookkeeping reclaim` per store |
| Programs | `engine/engine.sqlite3` plus Workflowy: `⚙️ ConductorState` (`<= 8 KiB`), `#pinned` `📁 Conductor history` Dock (`Conductor log ·` / `Conductor Report · NNN` / `Conductor run ·`, `<= 2 KiB` receipts), `Handoff facts` (`<= 512 B`) | one program's one-way human projections | mirror / projection only (SQLite is the authority once `migrated_at` is set) | `Bookkeeping.render_conductor_state` and the Phase-3 keyed projection; `render_handoff_facts`; the Dock is `#pinned` and connective, its frozen children archive individually |
| Programs | `engine/engine.sqlite3` `prog_cards`, `prog_owed`, `prog_owed_owners`, `prog_reports`, `prog_report_links`, `prog_report_briefs`, `prog_bookkeeping_rows`, `prog_ledger_items` (`prog.cards`/`prog.reports`/`prog.rows` beside `prog.records`/`prog.boom`/`prog.bookkeeping`) | one program card / Owed item and its owners / HTML report with links and briefs / bookkeeping row / ledger item | truth (CardsStore/ReportsStore/RowsStore CAS; `migrated_at` gates exit 75; no age deleter) | `CardsStore`/`ReportsStore`/`RowsStore` (`Store.write('prog')`); read by `Room.card*`/`owed`/`reports`/`bookkeeping_rows`/`ledger_items` |
| Programs | `ManagerLibrary/app-marks/program-cards/<CORE>.json` | one card copy | **retired** (one-time `oc.sh room cards migrate` input only; zero live writer and zero live reader) | none |

| Booms | `engine.sqlite3` `prog_boom_programs`, `prog_boom_aliases`, `prog_boom_accounts` | one Boom program identity / alias / standing or question account | truth | `Boom.register_program` / `Boom.publish_account` (sole writer; read via read-only `Room.boom`) |
| Booms | `engine.sqlite3` `prog_boom_runs`, `prog_boom_operations`, `prog_boom_waiters`, `prog_boom_reclaim`, `prog_boom_meta` | one build run / operation / live waiter witness / queued reclaim path / the `migrated_v2_at` gate | truth (30-day run retention; a live waiter or `published_run_id` blocks pruning) | `Boom.*` (sole writer); `Boom.register_waiter`/`unregister_waiter`; `Keeper` → `Boom.reclaim_step` → `oc.sh boom reclaim` |
| Booms | `view-summaries/v2/<uuid>/blobs/<run_id>.md`, `cut_path`, `gathering.md`/`gathering.json`, `threads.json`, `questions/<record_id>.json` | one immutable answer body / diff cut / rebuildable content or memo / permanent question record | content referenced by SQLite path + SHA-256; `questions/*.json` permanent history | `oc_view_run` (write+fsync before publish), `oc_view_cache` blob helpers; reclamation never removes question files |
| Records | `engine.sqlite3` `meta_records` (+10 typed columns), `meta_retypes` | one anchor point's record kind / one retype | truth | `engine/meta/records.py` |
| Records | `ManagerLibrary/workflowy/state/activity-YYYY-MM.jsonl`, `freeze-register.jsonl`; `ManagerLibrary/workflowy/*.json` | one daemon write / freeze event / archived subtree | truth | NEXUS daemon |
| Record kinds | `config/record_kinds.toml` → `scripts/record_kinds.py` | one record kind's family, test, tags and L3 retrieval projection | config (single source) | `scripts/record_kinds.py` (read-only projection; no shadow dict) |
| Dock vocabulary | `config/nexus_vocab.toml` → `scripts/nexus_vocab.py` | one NEXUS Dock base/postfix snapshot and its live `system.config.get` decoder | config (single source; live decode only on explicit fetch) | `scripts/nexus_vocab.py` (pure local classifier; zero per-node RPC) |
| Memory vocab | `config/memory_vocab.toml` → `scripts/memory/vocab.py` | the seven document-key prefixes, the closed enums and the claim default days | config (single source, stat-cached frozen loader) | `scripts/memory/vocab.py` (`load_vocab`, `split_doc_key`, `format_doc_key`, `validate_enum`) |
| Messages | `engine.sqlite3` `seats_items`, `seats_batches`, `seats_batch_replies`, `sb_watches`, `sb_actions`, `sb_commitments`, `sb_unsettled_episodes` (`engine_once` dropped at P1 Step 10; `Act` and `Store.once` deleted from `Store`) | one inbox item / batch / Manager-answer reply / watch / action / commitment / idle-unsettled episode | truth (7- to 30-day retention; `seats_deliveries` and `sb_digest` dropped at W2-C; `engine_once` dropped at P1 Step 10) | keeper, `oc_inbox_agent`, `oc_steer`, `batch.on_mail_returned` |
| Messages | `inbox-agent/log.jsonl`; `asks/<mid>.json`; `doorbells/<sid>.json`; `desk-wakes/` + `~/.config/systemd/user/desk-wake-*` | one inbox event / ask / shell-wait claim / deferred wake | **retired at W2-C**: no live writer; a pre-cutover `log.jsonl` is read-only history | none (the Mail rows are truth) |
| Messages | process memory of `oc_steer.py --queue` (**retired at W2-C**) | a held send is a `msg_messages` row (`when='idle'`) | truth is the Mail row | `Mail.send` / `MailWorker` |
| Messages | `~/.local/state/opencode-companion/strands/last.json` | the latest sweep report (the `ledger.json`/`ledger.lock` outbox is retired; losses live in `strand_losses`) | report only | `oc_strands.sweep` (`oc-strands.timer`) |
| Messages | `engine.sqlite3` `msg_messages`, `msg_records`, `msg_attempts`, `msg_handover_obligations`, `msg_counters`, `strand_losses` (W2-A's consumer, now every live producer's one mailbox behind `msg_counters.cutover_state`; at P1 `075bed7dd`, `OUTBOX_WRITES` is deleted from `Store` and `Store.write` admits only the 9 single `MODULES` or the 2 static `ALLOWED_MODULE_PAIRS`: `("desk","state")` and `("alloc","state")`) | one durable message / linked record / worker attempt / handover obligation / cutover counter / Strand loss | truth (30d body clear, 90d tombstone prune; open/unanswered/review-referenced retained) | `engine.msg.Mail`, `MailWorker`, `engine.strand.Strand`, `oc_room` |
| Memory | `~/.cache/opencode-companion/memory/vectors/` | one level's packed vector matrix, chunk-id array and generation manifest | derived (rebuilt during a search when stale) | `memory/vectors.build_matrix` |
| Sessions | `~/.local/share/opencode/{shell,tool-output,snapshot,log}/` | shell outputs / retained tool outputs / snapshots / service log | truth (native) | OpenCode service; `plugins/tool-output-stub.ts` |
| Source | `/var/lib/opencode-companion/runtime/` (commit trees, `blobs/`, `.published-source.json`) | one published commit of a repository | derived from published Git | `published_source.SourceStore.materialize`; read by launchers and resident services |
| Accounts | `~/.config/opencode-companion/{claude-accounts,chatgpt-accounts,subscriptions}.json`, `state/claude-account.json`, `scripts/.oc_config.json` (`claude_max_seats`, live `50`), plus Claude admission sidecars (`<sock_dir>/seat-start.lock`, `<sock>.failed-fork-inputs/<eid>`, `manager-forks/<mgr>.{lock,json}`, `seat-refusals.jsonl`, `claude-usage/<sha256>.json` 120 s OAuth cache; see [opc-claude-seats.md](opc-claude-seats.md)) | account identities, credential references, selected Claude account, Claude seat-cap config, and client-side admission locks/caches/journals | truth (configs/accounts) · local sidecars/caches (locks, failure markers, refusal journal, OAuth cache) | account commands, `oc_backend`, `oc_claude`, `oc_manager_fork`, `oc_usage` |
| Manager | `engine.sqlite3` `seats_tenures` (`scope=''`, `role='primary'`) | the acting Manager tenure — number, sub-ordinal and dock from the typed row | truth (W4-A absorbed the `.oc_config.json` `manager_session` pointer; `.oc_config.json` keeps only the Claude settings) | `tenures.bind`/`tenures.end`; read by `Room.holder("primary")` / `oc_common.primary_manager_session` |
| Programs | `nexus-data/.git/nexus-export/{state.json,render/}` and `.git/nexus-export-locks/{run,writer}.lock` | the exporter's journal cursor and watched units / shared writer lock / render staging | truth (local, not in Git history) | `oc_export.Exporter`, `oc_export_git.Repo`, `oc_export_relocate` |
| Programs | `nexus-data/manifest.json` (`nexus-export-index/1`) and `‹unit›/manifest.json` (`nexus-export-unit/1`) | one deterministic validated export unit / record / dock / artifact manifest (record kinds via H05 `record_kinds.is_known_record_kind`, Dock vocabulary via H16 `nexus_vocab`, AP identity via H19 `anchor_ids`) | truth for machine-read export identity and structure; committed atomically by `oc_export` + `oc_export_manifest` (`oc.sh export manifest-backfill` for a pre-manifest history); read O(1) by `oc_export`, `oc_desk.proxy_context` and `memory.l3_nexus` (fail-closed `ManifestMissingError`) | `oc_export`, `oc_export_manifest` |
| Operations | `~/.local/state/opencode-companion/upgrade-watch/` | latest upgrade check, history, per-version reports | truth (operational) | `oc_upgrade_watch.check` (weekly timer) |
| Backups | `~/.local/state/opencode-companion/backup/decisions/` (`active/`, `consumed/`, `receipts/`, `shrink-credits.json`) and `E:\WSL-Backup\receipts\{health,alarms,deletes}` | one backup delete/ignore/allowlist decision, shrink credit, health verdict, or domain alarm | truth (90-day retention on consumed/applied) | `backup.decisions`, `backup.engine`, `backup.health`, `backup.vault` |
| Backups | `engine.sqlite3` `engine_restore_receipts` (**dropped at P1**, `ENGINE_SCHEMA` Step 10) + `restore-marker.json` | formerly consumed/quarantined Group N restore receipts; at `b39b91edf`, `backup.vault.restore_in_place` still writes `restore-marker.json` (`engine-restore-marker/1`), while `Store.open` and `Room` read no restore marker (`Store.restore_marker_state` removed; zero calls in `scripts/engine/room.py`) | marker written by backup restore; no Store/Room reader | `backup.vault.restore_in_place` (writes marker); `Store`/`Room` read none |
| Store schema & actor registry | `engine.sqlite3` `engine_schema` + `config/field_ownership.toml` | one schema row (`name`, `version`, `min_writer_version`, `min_reader_version`) validated against literal `SCHEMA_CODE_VERSIONS` (**12 kept** incl. `"state": (1, "kept")` and `"prog.records": (3, "kept")`, + **21 retired**); 9 verified `[[non_session_actors]]` rows (`app:oc-manager-app` excluded), empty `extension_fillers = []` / `message_key_families = []`, and 95 static `plane = "managed"` `[[fields]]` rows (test-verified only; zero runtime reads) | truth for schema floors, non-session unit attestation, and extension-filler declarations | `engine.store.Store` (`Store.__init__`/`schema`); `engine.identity.{session_identity,attested_unit,load_extension_fillers}` → immutable `engine.state.CoreExtensions` |
| Core first-class state (Destination 2) | `engine.sqlite3` `programs` (21 cols), `sessions` (41 cols), `messages` (31 cols), `cutover` (2 fact cols + structural `id=1`); 18 core secondary indexes (9 `sessions` + 9 `messages`); **zero F8 archive tables** | one program / session / message / cutover boot record (`STATE_SCHEMA` in `scripts/engine/state/schema.py`; 95 core managed fact cols, zero defaults/FKs/triggers/piece columns/`records` table) | truth for core state writers (`engine/state/schema.py:ensure` has no production caller yet; `Mail.send`, `oc_steer`/`oc_ask` `check_caller`, `Room` I-4, and `read_process` consumers are wired) | `scripts/engine/state/{programs,sessions,messages}.py` (`Store.write("state")` or `("alloc","state")` via `seal_write_modules`); read-only `Room` (`scripts/engine/room.py`) |
| OS process liveness | `scripts/engine/state/process.py` (`read_process`, `capture_witness`) over `/proc/<pid>/stat` + kernel `boot_id` | one live OS three-value process verdict (`alive \| gone \| not known`, never a boolean) | first-class OS read (not persisted as a store) | read by `proc_witness.py` CLI, `Room._project_boom_run` (`owner_process`, `waiter_process_counts`), and `Room.relay_status` (`owner_process`) |
| Desk | `engine.sqlite3` `desk_*` (`desk_rulings`, `desk_ruling_bodies`, `desk_ruling_notes`, `desk_ruling_evidence`, `desk_ruling_fates`, `desk_runs`, `desk_run_items`, `desk_proxy_rounds`, `desk_proxy_answers`, `desk_modes`, `desk_seq_log`, `desk_counters`) | one ruling / body / note / evidence / fate / run / item / proxy round / proxy answer / mode / sequence witness / counter | truth (W2-C: `commit_ruling`/`finish_run` also commit the ruling's `msg_messages` row in ONE `("desk","msg")` transaction; `desk_rulings.delivery_state` mirrors the Mail state; `desk_deliveries` is dropped; `rounds/pending.json` is gone) | `engine.desk` (`oc_desk`), `oc-desk-sweep` |
| Desk (pre-D-4 archive) | `nexus-data/memory/archive/rulings-pre-db/` and `desk-modes-pre-db.yaml` | one pre-cutover ruling file / the old modes file | read-only history | none (archived at the D-4 cutover) |
| Marks | `engine.sqlite3` `mark_*` (`mark_marks`, `mark_tag_defs`, `mark_notes`, `mark_note_parts`, `mark_views`, `mark_history`, `mark_meta`) | one star, Keep, showcase entry, bookmark, item star, round read, tag, model choice, session name, note (with its ≤ 1024 B `capture_meta_json`) or saved/recent view | truth (no age deletion: an explicit clear/delete only; every version stays in `mark_history`) | `engine.mark.MarkStore` (writes) and `Room` (reads, incl. `Room.mark_revisions`/`note_versions`); the retired `ManagerLibrary/app-marks/*.json`, `round-reads/` and `item-favorites/` are one-time import inputs of `oc.sh room mark import-legacy` |
| Manager App | `~/.local/state/opencode-companion/transcription-pane/opencode-managers.sqlite3` `operations`, `clock` | one OpenCode manager row — promoted typed columns `manager_ordinal`/`manager_sub_ordinal`/`intent_kind`/`target_session_id` beside the JSON value — or the durable counter | truth | `OpenCodeManagers._write` (H19 codecs, `BEGIN IMMEDIATE`); read by the App's OpenCode route and `app_metadata` |
| Session display | `engine.sqlite3` `meta_sessions`, projected by `Room.sessions(kind='manager')` | one session's 5-key `display` (`cwd`, `actual_model`, `actual_effort`, `workflowy_ready`, `quota_halt`) | projection of `card/1` (OpenCode cards populate it; `Meta._plan` carries a mid-turn model/effort forward) | host `card/1` writes; projected by `Meta._session_view` → `Room._session_data` |
| Manager App V2 | `manager-v2/v2.sqlite3` (`sessions`, `turns`, `cursors`) | one V2 session / turn / cursor | derived UI read model — Companion Store #10, Group `V` 15m+daily backup, 30-day rolling export | `V2Updater` (sole RW conn); never read outside V2, never backs `Room.turns`, zero `MarkStore` reads and zero idle engine FDs |
| Memory | `~/.local/state/opencode-companion/memory/claims.sqlite3` (9 tables, `0600`, Group `P`); `~/.cache/opencode-companion/memory/index.sqlite3` (v3); `nexus-data/memory/claims/*.md`, `horizon.md` | one claim / claim run / S10 render receipt; one indexed document, chunk, vector, edge; one strictly one-way rendered copy | truth (`claims.sqlite3`; no persisted topic header or per-quote metadata) / derived (`index.sqlite3`) / rendered copy (the Markdown) | `ClaimsStore` + `oc.sh mem claims`, `oc.sh mem ingest`, `gitwriter`'s S10 renderer |
| Seats | `engine.sqlite3` `seats_tenures`, `seats_duties`, `seats_coverage`, `seats_waits` (with `seats_batch_replies` and `sb_unsettled_episodes` beside them) | one tenure (program Conductor or standing role) / duty / coverage / waited-on mark / Manager-answer reply / idle-unsettled episode | truth (every Seats message producer commits through the injected `seats.mail`, never a native Door send; `Seats.deliver` is deleted at W2-C) | `engine/seats/*`, `oc_managers.adopt_primary` |
| Seats | `engine.sqlite3` `seats_fork_reports`, `seats_fork_programs` (`SCHEMA_NAME = "seats.forks"`) | one committed fork report (ring/route/receipt APs, CAS version) / one forked program disposition | truth (Workflowy 🍴 Result and 🚜 Forklift pages are strictly one-way mirrors; `fork.reported` event) | `ForkReports.record` (`Store.write('seats')`) via `oc_seat.cmd_report`; read by `Room.fork_report`/`fork_reports` |
| Usage | `usage.sqlite` `calls`, `quota_readings`, `refusals`, `prices` (v6 additive typed columns, incl. `quota_readings.(meter_kind, window_kind, parent_window, rollup_kind, window_scope_model, budget_period_kind)`; `tap_observations.match_kind`; `tap_state`; readers on `connect(..., readonly=True)`) | one model call / meter reading / refusal / rate | truth for readings and old calls | usage timers |
| Decisions | `engine.sqlite3` `dk_decisions`, `dk_counters`, `dk_handover_watermarks` | one decision / counter / handover watermark | truth | `engine.dk.Docket`, `oc_desk`, `oc_inbox_agent`, `oc_room`, `Keeper` |
| Relay | `engine.sqlite3` `relay_*` (16 tables) + `relay_meta` (module `relay`) | one series / standing line / piece / leg / attempt / unstarted leg / hand-up / evaluation / piece check / audit / work order / test run / acceptance recording / series order / the `migrated_at` gate | truth (`RelayStore` CAS; `~/.local/state/opencode-companion/relay/<CORE>.json` + `.lock` retired to one-time `oc.sh relay migrate` input; immutable format-3 evidence under `SCRATCH/relay/<CORE>/` by SHA-256) | `RelayStore` (`Store.write('relay')`) and `proc_witness` (delegating to `engine.state.process`); read by `Room.relay_*` (`owner_process` via `read_process`), `return_lanes.py`, `conductor_bookkeeping.py` and `plugins/relay-leg-guard.ts` (`Room.relay_roots`) |
| Plugin & provider configs | `config/allocator-providers.json` (`allocator-providers/2`), `config/transport_routes.json` (`transport-routes/1`), `config/proxy_wire_contract.json` (`proxy-wire-contract/1`), and the plugin JSON configs (`session_metadata.schema.json`, `context_profiles.json`, `lifecycle_commands.json`, `command_memory_cap.json`, `prompt_rules.json`, `config/stamp_rows.json`) | one single-source typed config, read through zero-dependency `plugins/companion-schema.ts` and the Python `@lru_cache` loaders | truth (one copy; zero TOML twin, zero npm dependency) | `allocator_providers` / `transport_routes` (Python) and the 8 OpenCode TS plugins via `plugins/companion-schema.ts` |

Both vocabularies are distinct from W7's `scripts/nexus_adapter.py`, which decodes snapshot and export JSON; neither
row routes through it.

**Two external adapter boundaries (`W7-Backup-Archive`).** `scripts/nexus_adapter.py` (pure
stdlib) is the ONE decoder of the daemon's coherence manifest, `nodes_export` snapshots and
verified archive exports: `read_manifest_snapshot`, `snapshot_identity`, `parse_snapshot_v1`,
`parse_archive_export`/`read_archive_export`, and the isolated historical
`parse_inventory_snapshot`; no other script keeps a `nodes_export` decoder. `scripts/adapters/os_probes.py`
(pure stdlib) is the ONE `/proc/<pid>/fd`, Chromium `SingletonLock`, `/proc/locks` and process
RSS sampler used by `delete_guard`/`backup.decisions`, `backup.vault` and `oc_census`
(`pid_is_alive` delegates strictly to `proc_witness.proc_witness`). Neither adapter imports
`engine.*`, `Room` or `Mail`, so WSL backup capture/restore and the delete guards stay usable
with `oc-engine.service` stopped; they read raw files and the OS, never the rows above.

**Configuration stores.** Model, agent and prompt definitions are repository configuration
truth, not runtime state: `config/models.json` (read by `scripts/model_catalog.py`,
`plugins/companion-schema.ts` and `scripts/agent_catalog.py`), `config/agents.toml` (146
agents, read by `scripts/agent_catalog.py`), and `config/prompt_slots.toml` with
`agents/prompts/**` (read by `scripts/prompt_composer.py`). No per-runtime copy is
authoritative; the browser reads the model descriptors through `GET /api/app/metadata`
under `models`. See [opc-agents-prompts.md](opc-agents-prompts.md).

## 5. What the slices select

- **`opc-data-map` (91 on-disk beacon blocks across 29 files at `d2/part2` `b39b91edf`, before this pass's beacon additions):**
  Store/seam entries in `scripts/engine/store.py` (`SCHEMA_CODE_VERSIONS`, `StaleBuildError`, `Store`, `Store.schema`,
  `Store.check_reader_floors`, `Store.drop_retired_tables`, `Store.rebuild_table_drop_fk`, `Store.write`), core DDL &
  extension registry (`engine.state.schema.{STATE_SCHEMA,ensure}`, `engine.state.{CoreExtensions,seal_write_modules}`,
  `engine.identity.{session_identity,attested_unit,load_extension_fillers}`, `engine.state.process.read_process`),
  Unit 2 2c core state writers (`engine.state.programs.{birth,declare_kind,promote,set_exclusions,set_pause,seal,reopen}`,
  `engine.state.sessions.{check_caller,holds,owes_work,x11_admit_request,pre_effect_start,start,begin_opencode_model_switch,complete_opencode_model_switch,close_failed_start,seat,stop,request_close,next_generation,clear_run_scope_after_drain,record_process,record_output}`
  plus `declare_socket`, and `engine.state.messages.{insert_message,send_message,carry,mark_restored,drop_body,resolve_not_known}`),
  Unit 2 2b read-only `Room` core state query methods (`Room` + 19 core query methods in `scripts/engine/room.py`),
  plus `ProgRecords` (`scripts/engine/prog/store.py`, stripped to 7 `EXTENDED_KINDS`), `engine.desk.Desk`,
  `oc_launch.bind_row`, the host's `Store.put` and `Store.agy_put`, `oc_history.write_session`,
  `usage_db_turns.ingest_turns`, `usage_db_sources.classify_sessions`, `oc_stamp.{catalog,work_kind,allocator_seat_kind}`,
  `oc_posture.outside_lane`, `oc_view_usage.run_usage`, `ProgramCards`, `oc_seal_ledger.{append,get,latest}`,
  `MemoryWriter`, `oc_export.Exporter`, `oc_doorbell.arm`, `oc_strands.sweep`, `SessionPins` (`scripts/oc_pins.py`),
  `ItemStars`, `RoundReads`, and `SessionNames`. (`Meta.step`, `engine.seats.queue.admit`, and
  `engine.msg.cutover.*` were deleted on `d2/part2`.)
- **`opc-data-questions` (28 entry points):** `engine.room.Room`, `rules.acting_conductor`, `rules.conductor_now`,
  `rules.current_conductor`, `oc_common.current_conductor`, `engine.seats.address.resolve`,
  `Switchboard._resolve`, `oc_steer.run_manager`, `oc_ask.resolve`, `oc_seat.conductor_of` and
  `start_conductor_fork`, `oc_manager_fork.start_conductor`, `oc_engage.conductor_card`, `oc_view_now.window_inventory`
  and `program_sessions`, `oc_running.collect_running`, `oc_claude_view.conversation`, `oc_freeze.live_sessions`,
  `oc_sessions.programs_from_meta`, `oc_standing.read_session`, `ClaudeList._fill`, `oc_steer.run_note`,
  `_enqueue_target` and `run_opencode`, `Keeper._settle`, `oc_strands.held_notices`.
- **`opc-mail` (W2-A additive mailbox, W2-B's live cutover):** `Mail`, `Mail.require_live`,
  `Mail.send`/`step`/`withdraw`/`answer`/`resolve`/`resolve_handover`/`settle`,
  `MailWorker` (`take`/`deliver`/`look`), `Strand` (`record_losses_and_notify`), `oc_mail_worker.main`,
  `Door.send_prepared`, `OpenCodeAdapter.send_prepared`/`look`, `AgyAdapter.send_prepared`, `Keeper`, `Room`,
  `oc_room.main`, and the W2-B entry points: `engine.desk.mirror_mail`, `batch._settle`/`batch.on_mail_returned`,
  `queue.RETAIN_UNTIL_CLEARED`, `oc_inbox_agent.{seats,dismiss,requeue}`, `oc_steer.{run,run_manager}`,
  `oc_ask.ask`, `Switchboard._wake`, `Watches.step`, `ProgramCards.scheduled_wait`, `oc_strands.sweep`,
  `Allocator.commit_directive_and_notify`, `Allocator.commit_look_checkpoint`, `Allocator.set_policy_and_notify`,
  `oc_optimizer.ring_conductor`, and both notice producers
  (`oc_archive_schedule.deliver_notice` and `oc_wfsize.deliver_notice`, each via the shared
  `commit_notice_to_mail` → `Mail.send`), plus `ConductorNotices`.
- **H19 single-source codecs and structured codes:** `anchor_ids.parse_handle` and `ap_core`,
  `session_ids.parse_session_id` and `prefix_claude_host_uuid`, `manager_session_ids.parse_manager_session`,
  `memory/ids.parse_id`, `format_id` and `format_run_id`, `engine.seats.address.parse_address` and
  `format_address` (`opc-addressing`); `session_card.reason_obj` and `phase_reason_codes`,
  `meta.views.END_REASONS`, `PROBLEM_CODES` and `problem_obj`, `room.ROOM_ERROR_CODES`, `HOLD_REFUSAL_CODES` and
  `POLICY_ERROR_CODES`, and `seats.address.RESOLVE_REASON_CODES` (`opc-engine`, `opc-session-lifecycle`).
- **`opc-decisions` (W3-A Decisions):** `engine.dk.Docket` (`open`/`answer`/`applied`/`effective`/`instruction_valid`/
  `close`/`close_for_seal`/`step`/`backfill_cohort`), `Room.decisions`/`decision`/`cards`/`program`, `oc_room`
  (`decisions`/`decision`/`cards`/`decide`), `Desk.create_run`/`commit_ruling`/`record_fate`, `oc_inbox_agent.admit`/
  `hold`, `engine.seats.batch._as_offered`, `Keeper.run_pass`, `oc_engage.owed_question`/`build_card`, and
  `MailWorker` instruction validity.
- **`opc-boom` (W4-C):** `Boom`, `Room.resolve_boom_program`/`boom`/`boom_run`/`boom_runs`, `BoomBridge`,
  `oc_view_run.main` (`--publish-only`), `oc_boom.main`, and `oc_socket_wait.boom_wait` — the typed Boom authority
  and its read-only readers named above.

  and `oc_room.main`.
- **Tail Packet 3 surfaces (post-cutover):** [Manager App metadata](opc-app-surface.md) (`opc-app-surface`),
  [program cards, Owed, HTML reports and rows](opc-cards-reports.md) (`opc-cards-reports`),
  [the Series Relay](opc-relay-series.md) (`opc-relay-series`),
  [Manager quick-forks and seat-role registries](opc-fork-lane.md) (`opc-fork-lane`), and
  [Claude seats start admission, quota/cap sources and self-fork invocation](opc-claude-seats.md) (`opc-claude-seats`).

## The W4-E component after-diagram

`[ap:HO3JKL]` §6.6's component diagram after `W4-E`, over the stores above: `Meta.step` materializes
`meta_program_summaries`, `engine_events` carries the one change feed, `Room` reads both under the constant-SQL
guard, and the App followers read only immutable snapshots.

```mermaid
flowchart LR
    subgraph WRITERS["Single-Writer SQLite Producers (Zero Cross-Module Violations)"]
        MS["Meta.step (5 s, Store.write('meta'))<br/>dirty-set D + coverage_fingerprint change<br/>+ next_transition_at&lt;=now (pause.until, due_at, due_at+QUIET_GRACE)<br/>upserts changed meta_program_summaries · 0 churn on healthy heartbeats<br/>emits META_KINDS 'program.changed' on bundle change"]
        PR["W4-B ProgRecords (Store.write('prog'))<br/>emits PROG_KINDS (incl. seal_request_changed)"]
        ST["W4-A Seats Tenures (Store.write('seats'))<br/>emits SEATS_KINDS 'tenure.changed'"]
    end
    subgraph STORE["engine.sqlite3 (Indexed O(1) Query Surface)"]
        SUM[("meta_program_summaries<br/>PK handle · idx(is_running DESC, handle)<br/>coverage_fingerprint (semantic only)<br/>partial idx(next_transition_at)<br/>summary_json (0 json_extract)")]
        EV[("engine_events<br/>idx(kind, id) · RECORD_ONLY<br/>program.changed · prog.* · tenure.changed · seat.*")]
        MS --> SUM & EV
        PR & ST --> EV
    end
    subgraph ROOM["Room Facade (Store.reader · O(1) SQL Trace Guard · listing_revision DELETED)"]
        RP["Room.programs(handles/keyset · 1 read_snapshot)<br/>check semantic coverage_fingerprint first (0 stale positive fields)<br/>1 SQL page &lt;2 ms + &lt;5 s read-only overlay for un-folded prog.*/tenure.*<br/>&amp; due boundaries (pause.until, due_at, due_at+QUIET_GRACE)"]
        RC["Room.changes(since, limit, kinds)<br/>head cursor on 0 matches · reset on prune"]
        RS["Room.program(sessions=True) batched<br/>Room._session_data['fork_at']<br/>Meta._seals _SEALS_FAILED (LG-106)"]
        SUM --> RP
        EV --> RP & RC
    end
    subgraph APP["Manager App — Zero Request-Thread Drains · Zero meta.index · Zero PRAGMA data_version"]
        SB["SnapshotBuilder (background follower)<br/>Room.changes(PROGRAM_CARD_KINDS) → Room.programs(handles)<br/>0 drains on idle heartbeats · _EnginePauseCache DELETED"]
        OCP["OpenCodePrograms (background follower)<br/>Room.changes(SESSION_KINDS) · HTTP reads immutable snapshot"]
        VW["view_writer.managers → Room.sessions(kind='manager')<br/>server.py:3757 → Room.session['fork_at']"]
        RC --> SB & OCP
        RP --> SB
        RS --> VW
    end
```

## The committed Store, core state writers, extension registry, and Room seam (at `d2/part2` `b39b91edf`)

**Committed Store seam (`scripts/engine/store.py` at `d2/part2` `b39b91edff412b8e1b95f8e52ec2e11e3cdbdae4`, tree
`42aef8e7a5ab37686349bfc4be84aaceb4177b3e`):**
- **Open & Step 10:** `Store.open` enforces F1's three live-store refusals (`/mnt/`, test process, unadmitted Git
  checkout) before any `mkdir`, `sqlite3.connect`, pragmas, or schema work, and reads no restore marker.
  `Store.__init__` hydrates `engine_schema` first without mutating a pre-v9 DB, validates **every** existing row name
  against `SCHEMA_CODE_VERSIONS` (`StoreError` on any unlisted name) and **every** positive `min_writer_version` across
  all rows (`StaleBuildError`), then adds missing floor columns and runs `ENGINE_SCHEMA` Step 10 (steps 1–9 empty;
  drops `engine_once`, `engine_heartbeat`, `engine_events`, `engine_restore_receipts`; sets `engine` floors to `10/10`).
  `Act` (`intend`/`done`/`release`), `Store.once`, `Store.event`/`Tx.event`, `Store.last_tx_event_id`, `OUTBOX_WRITES`,
  and `CODE_SCHEMA_MODULES` are removed.
- **Static literal versions:** `SCHEMA_CODE_VERSIONS` (`scripts/engine/store.py:56–92`) maps **12 `"kept"`** schemas
  (`engine: 10`, **`state: 1`**, `seats.forks: 1`, `desk: 3`, `alloc: 3`, `mark: 2`, **`prog.records: 3`**,
  `prog.boom: 2`, `prog.cards: 1`, `prog.reports: 1`, `relay: 1`, `warm: 1`) and **21 `"retired"`** schemas at pin
  versions, with no lazy import and no default `0`. No F8 archive schema (`operations` or similar) is listed at
  `b39b91edf`.
- **Module/pair writes, exact-table authorizer, and B2 writer-floor scope (`scripts/engine/store.py:970–989`):**
  `Store.write` accepts only one single module in `MODULES` (9: `engine`, `state`, `seats`, `desk`, `alloc`, `mark`,
  `prog`, `relay`, `warm`) or one exact 2-tuple in `ALLOWED_MODULE_PAIRS` (`("desk", "state")`, `("alloc", "state")`),
  validated before `BEGIN IMMEDIATE`, with subset-only nesting. Inside the outermost `BEGIN IMMEDIATE`,
  `_enforce_writer_floors(wanted_set)`:
  1. checks **every** `engine_schema` row's name against `SCHEMA_CODE_VERSIONS` (`StoreError` if unlisted — so an old
     build that does not list a newly added schema name is refused once that schema row exists), and
  2. checks positive `min_writer_version` **only** where `name == "engine"` or `name.split(".", 1)[0] in wanted`
     (`:985–986`), skipping any other module's positive writer floor (e.g., `Store.write("state")` or
     `Store.write("mark")` checks `"engine"` and `"state"` or `"mark"`, not another module's floor).
  `Store.schema` requires status `"kept"` in `SCHEMA_CODE_VERSIONS` and commits steps + floor updates atomically inside
  `Store.write(module)`. `Store._authorize` enforces exact-table ownership for `state`
  (`{"programs", "sessions", "messages", "cutover"}`), `warm` (`{"warm_bases"}`), and `seats`
  (`{"seats_fork_reports", "seats_fork_programs"}`), and `<module>_*` prefix ownership for the other 6 modules;
  `SQLITE_REINDEX` is authorized via `_stmt_created_indexes` and a pre-prepare `sqlite_master` `index -> tbl_name`
  lookup before any `sqlite_` skip.
- **Reader floors & downstream handling:** `Store.reader()` (`mode=ro`) and every `@_query` method on `Room` call
  `Store.check_reader_floors()` before domain SQL: pass 1 validates every `engine_schema` row against
  `SCHEMA_CODE_VERSIONS` (`StoreError`, closing `db` in `Store.reader`), and pass 2 checks every positive
  `min_reader_version` across all rows (`StaleBuildError`, keeping `db` open unless `raise_on_stale=True` so `Room`
  answers `unknown_coverage` with `coverage: {"store": "stale_build"}`). `Room` has zero `restore_marker_state` calls.

**Committed core state DDL, extension registry, and Unit 2 2b/2c writers (at `b39b91edf`):**
- **Core DDL (`scripts/engine/state/schema.py`):** `STATE_SCHEMA` defines ONLY the 4 core tables — `programs` (21 cols),
  `sessions` (41 cols), `messages` (31 cols), and one-row `cutover` (2 fact cols + structural `id = 1`) — totaling 95
  core managed fact columns (matching the 95 `[[fields]]` rows in `config/field_ownership.toml`), closed-set/form CHECK
  constraints, and 18 core secondary indexes (9 `sessions` + 9 `messages`), with zero silent defaults, zero foreign
  keys, zero triggers, zero piece columns/tables, zero `records` table, and **zero F8 archive tables**.
  `ensure(store)` calls `store.schema("state", STATE_SCHEMA, min_writer_version=1, min_reader_version=1)`; no
  production caller invokes `ensure()` yet at `b39b91edf`.
- **Caller identity & `CoreExtensions` (`scripts/engine/identity.py`, `scripts/engine/state/__init__.py`):**
  - `session_identity`: strict single non-empty env var among `CC_CONTEXT_EXECUTION_ID`, `AGY_CONTEXT_EXECUTION_ID`,
    `OPENCODE_SESSION_ID` (zero precedence/fallback/process-tree walk).
  - `attested_unit`: Linux cgroup-v2 in caller's own process (`cgroup:[4026531835]`, single
    `0::/system.slice/<unit>.service` line, no session env var, listed in `config/field_ownership.toml`'s 9 verified
    `[[non_session_actors]]` `job:*` rows; `app:oc-manager-app` excluded).
  - `load_extension_fillers()`: zero-parameter fresh read of `DEFAULT_OWNERSHIP_CONFIG` (`config/field_ownership.toml`,
    where `extension_fillers = []` and `message_key_families = []` at `b39b91edf`), validating declared interfaces
    strictly against `VALID_EXTENSION_INTERFACES` = `{"X1".."X10", "X12".."X15"}` (**`X11` is core; `X16`/`X17` do not
    exist yet**) and `store_modules` against `VALID_FILLER_STORE_MODULES` = `{"alloc", "desk"}`, importing
    `module.path:callable` factories, and returning immutable `CoreExtensions` plus per-piece `BoundFillerContext`
    (whose sole mutator is `return_waiting(tx, key=..., why=...)` scoped to the piece's declared `key_prefixes`).
    `require_executable_filler(piece, interface)` enforces Rule 7 (`F1` `X1` on Claude starts/resumes and
    `manager_fork`; `F1` `X15` on Claude `resolve_not_known`). `seal_write_modules()` returns `("alloc", "state")` iff
    `F3` `X7` is bound with `"alloc"` in `store_modules`, else `"state"`.
- **Core state writers (`scripts/engine/state/{programs,sessions,messages}.py`):**
  - `programs.py`: `birth` (open row, caller check, no hook), `declare_kind` (`role:primary` CAS `kind IS NULL`),
    `promote` (`program:id` CAS `quick -> full`), `set_exclusions` (`role:primary`), `set_pause` (display-only, session
    or attested app `pause`), `declare_notes_ap`, `set_pointers`, `set_stance`, `seal` / `_seal_attested` (verifies
    `("alloc","state")` if `F3` `X7` bound, ends tenure, carries uncovered passed messages, returns `gone:` + waiting
    messages, closes open sessions via `_close_session_attested` → `X6`, runs `X7`), and **`reopen`** (`role:primary`
    or attested app `reopen`: **short-circuits `lifecycle == 'open'` as `reopened=False` no-op BEFORE invoking bound
    `X12(phase='program_fence')`**, then commits CAS `lifecycle = 'open'` clearing `sealed_at`/`sealed_by`; **no `X17`
    post-archive reopen gate exists yet**).
  - `sessions.py`: `check_caller` (in-tx open row + Claude/Neon generation & `binding_sha256`; already called by
    `oc_steer` and `oc_ask`), `holds`, `owes_work` (shared with `Room.session_owes_work`), core `X11`
    (`x11_admit_request`, `x11_prove_claim`, `x11_prove_protected_seating`), `pre_effect_start` (OpenCode-only: `F1`/`X1`
    on `manager_fork`, `X12(pre_effect)`, `X1(gate/record)`), `start` (41 core cols; `F1`/`X1` on Claude & `manager_fork`,
    `X11`, `X12(start)` on Claude/Neon with `native_source`, `X1(gate)` → insert → `X1(record)`, `X12(outcome='created')`
    on OpenCode; `post_create_refusal_mode` catches `StateRefused` from `_run_gates()`, inserts closed row, runs `X6` +
    `X12(outcome='refused:<code>')`), `begin_opencode_model_switch` / `complete_opencode_model_switch`,
    `close_failed_start`, `seat` (5 authority cases, `X11` protected seating, `X12(session_fence)`, O(log N)
    `seat_number`, CAS swap, `first_input`, carries, `gone:` ring or OpenCode superseded return, optional
    `handoff_close_outgoing` → `X6`, `X2`), `stop` (no-timeout level wait on passing `covers`, `seal_write_modules()` on
    `done`, already-covered total no-op first, CAS `covered_seq`, `set_stance`, quick-lead auto-seal checking
    `Room(tx.store).marks(kind='keep', subject=f'program:{held_program}', tx=tx)` before own close/`close_on_done`, `X5`),
    `request_close` (4 exact actors, `expect_seat` CAS, `X6`), `next_generation` (`F1`/`X1` on Claude, drain/`boot_id`
    proof, `sessions.model` default, `X11`, `X1(gate/record)`, generation carries; does not alter `program` or `socket`),
    `clear_run_scope_after_drain`, `record_process`, `record_output` (two-case spool CAS, Neon replies + error notices,
    `X13`), `confirm_model`, `clear_model`, `record_transcript_path`, `record_drained`, and `declare_socket` (CAS
    `socket IS NULL` by self or `role:primary`; no hook yet).
  - `messages.py`: `insert_message` (sole SQL INSERT into `messages`, key idempotency, explicit `delivery`, `no_program`
    check, `ring` `X12(session_fence)`, `X14(wake/record)`, sealed-program `returned`/`sealed`), `send_message` (already
    delegated to by `engine.msg.store.Mail.send`), `carry`, `notice`, `mark_restored`, `drop_body`
    (`job:oc-engine-retention`), `withdraw_waiting`, `resolve_not_known` (`F1`/`X15` on Claude, Neon generation hold),
    and `_return_waiting_bound` (solely via `BoundFillerContext.return_waiting`).
- **OS process oracle & `Room` I-4 (`scripts/engine/state/process.py`, `scripts/engine/room.py`):** `read_process` /
  `capture_witness` (`/proc/<pid>/stat` + `boot_id` → `alive | gone | not known`) is consumed by `Room`,
  `sessions._holder_cannot_act`, `proc_witness.py`, `claude_headless/{close_task,census}.py`, and `adapters/os_probes.py`.
  `Room` serves strictly read-only indexed queries over `programs`, `sessions`, `messages`, `cutover`, and cleaned
  retained subsystems (`alloc`, `desk`, `mark`, `prog.{records,boom,cards,reports}`, `relay`, `seats.forks`), with
  optional `tx=` on `Room.marks` for in-transaction callers. **None of the core writers or `MarkStore.set_mark` invoke
  any archive fence (`X16`/`X17`) at `b39b91edf`.**

```mermaid
flowchart LR
    subgraph STORE_SEAM["Committed Store Seam (scripts/engine/store.py @ b39b91edf)"]
        OPEN["Store.open (F1 refusals before mkdir/connect · no restore-marker read)<br/>Store.__init__: hydrate + check ALL rows in SCHEMA_CODE_VERSIONS (StoreError)<br/>+ ALL positive min_writer_version (StaleBuildError) → Step 10 (engine 10/10)"]
        WR["Store.schema (status=='kept') / Store.write<br/>9 MODULES or 2 ALLOWED_MODULE_PAIRS: (desk,state) | (alloc,state)<br/>Outermost BEGIN IMMEDIATE → _enforce_writer_floors:<br/>1) ALL rows in SCHEMA_CODE_VERSIONS (StoreError)<br/>2) positive min_writer_version ONLY for 'engine' + wanted modules (StaleBuildError)"]
        SCV["SCHEMA_CODE_VERSIONS (static literal)<br/>12 kept (incl. state:1, prog.records:3) + 21 retired<br/>no lazy import · no default 0 · no F8 schema"]
        AUTH["Store._authorize<br/>exact: state{programs,sessions,messages,cutover},<br/>warm{warm_bases}, seats{seats_fork_reports,seats_fork_programs}<br/>prefix &lt;mod&gt;_*: engine, desk, alloc, mark, prog, relay"]
        ERR_SE["StoreError (unlisted / retired in schema())"]
        ERR_SB["StaleBuildError (CLI/Keeper 75 · App 503)"]
        DB[("engine.sqlite3 WAL<br/>engine_schema + 4 core state tables + kept subsystems")]
        OPEN --> SCV
        WR --> SCV
        SCV -->|"unlisted"| ERR_SE
        SCV -->|"floor &gt; code"| ERR_SB
        WR -->|"admitted"| AUTH --> DB
    end

    subgraph READERS["Room I-4 &amp; OS Process Seam (@ b39b91edf)"]
        RM["Room (scripts/engine/room.py · Store.reader · zero restore_marker_state)<br/>@_query calls check_reader_floors(): ALL rows membership + ALL min_reader_version<br/>core queries: program*, session*, seat*, open_sessions, session_owes_work,<br/>message*, rings, cutover, trim_facts + marks(tx=)"]
        PROC["engine.state.process.read_process<br/>/proc/&lt;pid&gt;/stat + boot_id → alive | gone | not known<br/>used by Room · sessions._holder_cannot_act · proc_witness · close_task · census · os_probes"]
        RM --> SCV
        RM -->|"current"| DB
        RM -->|"stale floor"| COV["coverage: store = stale_build"]
        PROC -.-> RM
    end
```

```mermaid
flowchart TD
    subgraph CFG["config/field_ownership.toml (@ b39b91edf)"]
        ACTORS["9 non_session_actors (job:* only; app:oc-manager-app excluded)<br/>95 static plane='managed' [[fields]] rows (test-only)<br/>extension_fillers = [] · message_key_families = []"]
    end

    subgraph REG["Identity &amp; Extension Registry (engine/identity.py · engine/state/__init__.py)"]
        ID["session_identity (3 env vars) · attested_unit (cgroup-v2 init ns + system.slice)"]
        LOAD["load_extension_fillers() (0 args, fresh read)<br/>VALID_EXTENSION_INTERFACES = X1..X10, X12..X15 (X11 core · NO X16/X17)<br/>VALID_FILLER_STORE_MODULES = {alloc, desk}"]
        EXT["CoreExtensions (immutable) + BoundFillerContext.return_waiting<br/>require_executable_filler · seal_write_modules() → ('alloc','state') | 'state'"]
        ACTORS --> ID
        ACTORS --> LOAD --> EXT
    end

    subgraph WRITERS["Unit 2 2c Core State Writers (scripts/engine/state/ · NO X16/X17 yet)"]
        DDL["schema.py: STATE_SCHEMA &amp; ensure() (floors 1/1; no prod caller yet)"]
        PRG["programs.py:<br/>birth · declare_kind · promote · set_exclusions · set_pause · declare_notes_ap ·<br/>set_pointers · set_stance · seal (X6, X7) ·<br/>reopen (open no-op BEFORE X12 program_fence; no X17)"]
        SES["sessions.py:<br/>check_caller · holds · owes_work · core X11 · pre_effect_start (F1/X1, X12) ·<br/>start (F1/X1, X11, X12, post_create_refusal → X6/X12) · seat (5 cases, X11, X12, X6, X2) ·<br/>stop (seal_write_modules, Room.marks(keep, tx=tx), X6, X5) · request_close (X6) ·<br/>next_generation (F1/X1, X11; program/socket unchanged) · record_process ·<br/>record_output (X13) · declare_socket (CAS NULL; no hook)"]
        MSG["messages.py:<br/>insert_message (X12 ring fence, X14 wake/record, sealed→returned) ·<br/>send_message (called by Mail.send) · carry · notice · mark_restored ·<br/>drop_body · withdraw_waiting · resolve_not_known (F1/X15)"]
    end

    subgraph TABLES["Core Tables in engine.sqlite3 (ZERO F8 archive tables at b39b91edf)"]
        T_PRG[("programs (21 cols)")]
        T_SES[("sessions (41 cols · 9 idx)")]
        T_MSG[("messages (31 cols · 9 idx)")]
        T_CUT[("cutover (id=1 · boot_id · recorded_at)")]
    end

    ID --> PRG & SES & MSG
    EXT --> PRG & SES & MSG
    DDL -.-> T_PRG & T_SES & T_MSG & T_CUT
    PRG --> T_PRG
    PRG -->|"seal: holds_seat=0, close, carries, returns"| T_SES & T_MSG
    SES --> T_SES
    SES -->|"stop: stance/quick seal; seat/next_gen/output: msgs"| T_PRG & T_MSG
    MSG --> T_MSG
```

## Session close, stop, carry, and Room-reader seam (committed Before at `d2/part2` `6faeb5fc4`)

**Committed Before identity:** `d2/part2` `6faeb5fc4c69891d85d6eaa115f0852c9766d44d` (tree
`00f586742e12c329da53db7191d108b72cd18013`). Source files read directly from `6faeb5fc4`:
`scripts/engine/state/sessions.py`, `scripts/engine/state/messages.py`, `scripts/engine/state/process.py`,
`scripts/engine/state/schema.py`, `scripts/engine/room.py`, `config/field_ownership.toml` (and host-side
`Host.stop_session` → `close_task.stop_generation` in [opc-claude-host-sessions.md](opc-claude-host-sessions.md) §0).

### A. Core close, stop, seating/carry, and `_holder_cannot_act` (`scripts/engine/state/sessions.py`)

```mermaid
flowchart TD
    subgraph CLOSE["request_close (sessions.py:1613) &amp; _close_session_attested (:1067)"]
        RC_ACT["4 exact close actors at 6faeb5fc4:<br/>1. failed_start_by_host → 'claude-host' (close_failed_start :1120)<br/>2. attested_actor=True → identity.attested_unit + field_ownership.toml 'close':<br/>   app:* (excluded at 6faeb5fc4) or job:* STRICTLY requiring sessions.started_by_job == actor<br/>   (only job:oc-engine-daily &amp; job:oc-mem-claims list 'close'; zero timeout/cutoff logic)<br/>3. session check_caller(by, env)<br/>Optional expect_seat CAS: session caller holding role:primary or expect_seat only"]
        RC_WR["Once-only UPDATE sessions SET close_requested_at, close_requested_by<br/>WHERE id = ? AND close_requested_at IS NULL [AND started_by_job = ?]<br/>+ bound X6 hooks · DOES NOT return or carry messages directly"]
        WNP["wait_for_no_passing (sessions.py:1698)<br/>separate no-timeout poll: SELECT 1 FROM messages WHERE passed_to=? AND state='passing' LIMIT 1"]
        HOST_STOP["Native process stop (separate step):<br/>Host.stop_session → close_task.stop_generation<br/>(opc-claude-host-sessions.md §0)"]
        RC_ACT --> RC_WR
        WNP -.->|"caller waits before native stop"| HOST_STOP
        RC_WR -.->|"durable close fence"| HOST_STOP
    end

    subgraph STOP["stop (sessions.py:1461)"]
        ST_WAIT["No-timeout level wait while covers is 'passing' to caller<br/>Store.write(seal_write_modules() if kind=='done' else 'state')"]
        ST_NOOP["Requires msg.state=='passed' &amp; passed_to==caller<br/>Already-covered TOTAL NO-OP FIRST (covered_seq &gt;= passed_seq):<br/>returns changed=False · zero writes · stopped_at untouched · zero hooks"]
        ST_CAS["CAS UPDATE sessions SET covered_seq, stop_kind, stopped_at<br/>WHERE id=? AND close_requested_at IS NULL AND covered_seq &lt; ?<br/>[AND generation=? for claude/antigravity]"]
        ST_POST["If holding program:&lt;P&gt;: programs.set_stance<br/>If kind=='done' &amp; quick open program: check Room(tx.store).marks(kind='keep', tx=tx)<br/>→ empty ⇒ programs._seal_attested BEFORE own close/close_on_done (_close_session_attested + X6)<br/>owes_work(tx, caller) → bound X5"]
        ST_WAIT --> ST_NOOP --> ST_CAS --> ST_POST
    end

    subgraph SEAT_CARRY["seat (sessions.py:1154), _holder_cannot_act (:1131), &amp; carry scope"]
        HCA["_holder_cannot_act(holder, expect_holder_generation) (:1131)<br/>True if holder is None or close_requested_at IS NOT NULL;<br/>False if engine=='opencode' or expect_holder_generation missing/bool/mismatch;<br/>else read_process(pid, pid_start, boot_id) == 'gone' ONLY (not 'not known')"]
        SEAT_AUTH["5 exact authority cases in tx:<br/>1 self-handoff · 2 role:primary | role:desk (program:) | role:allocator (program: + HCA)<br/>3 birth_program · 4 role:primary recovery (+ HCA) · 5 job:oc-standing-recover (+ HCA)<br/>Core X11 (protected program:) · bound X12 session_fence · O(log N) seat_number · first_input"]
        CARRY_SEAT["Seat carry (sessions.py:1381–1390):<br/>SELECT id FROM messages WHERE passed_to=expect_holder AND state='passed'<br/>AND &quot;to&quot;=seat AND passed_seq &gt; current_holder.covered_seq<br/>→ messages._carry_impl (key='carry:&lt;id&gt;', copies root sender/record/delivery, skips superseded)<br/>DOES NOT carry passed direct-session messages (&quot;to&quot;=expect_holder)!"]
        CARRY_GEN["Contrast · next_generation (sessions.py:1873–1884):<br/>carries same-session earlier-gen rows (passed_to=session, generation &lt; new_gen, passed_seq &gt; covered_seq)"]
        SEAT_END["Program-seat gone: ring (claude/antigravity) or OpenCode superseded return;<br/>optional handoff_close_outgoing=True → _close_session_attested (X6); bound X2"]
        HCA --> SEAT_AUTH --> CARRY_SEAT --> SEAT_END
        CARRY_SEAT -.-> CARRY_GEN
    end
```

### B. Room reader entry points used by close / stop / carry (`scripts/engine/room.py` at `6faeb5fc4`)

```mermaid
flowchart LR
    subgraph ROOM_READERS["Strictly Read-Only Room Queries (scripts/engine/room.py @ 6faeb5fc4; @_query → check_reader_floors)"]
        OS["Room.open_sessions (:1372)<br/>WHERE close_requested_at IS NULL<br/>(+ engine IN 3 engines when engine/parent/socket/program all None)<br/>indexes: idx_sessions_open_{engine,parent}_role, socket, program<br/>FETCHES &amp; PYTHON-SORTS ALL MATCHING ROWS BY id:<br/>NO limit · NO cursor · defaults live=True<br/>(_project_session_view: read_process, passing, rings, refused, turn;<br/>batches OpenCode active-list ≤1 call, skips OC messages; NO owes_work)"]
        SES["Room.session (:1233)<br/>PK sessions(id) · 40 core cols (no binding_sha256)<br/>_project_session_view + owes_work (delegates to sessions.owes_work)<br/>live turn/idle_since/tokens only when live=True &amp; tx is None"]
        SEAT_R["Room.seat (:1263) &amp; Room.seat_holders (:1295)<br/>INDEXED BY idx_sessions_seat_held (holds_seat=1)<br/>returns id, seat, seat_number, engine, program, close_requested_at, seat_input<br/>zero live probes"]
        OWES["Room.session_owes_work (:1605)<br/>PK check → engine.state.sessions.owes_work<br/>(idx_messages_passing_passed_to + idx_messages_owes_work;<br/>excludes job:oc-base-warm, keeps null-sender carries)"]
        MSGS["Room.messages (:1672)<br/>5 index-bounded paths: to, passed_to (passing/state), carry_of, supersedes, active state<br/>historical states (passed/returned) require positive limit"]
        MARKS["Room.marks (:2503)<br/>supports tx= for in-tx reads (used by sessions.stop Keep check)<br/>zero nested snapshots"]
        WARM["Room.warm_bases (:1335 · added before 6faeb5fc4)<br/>direct read of warm_bases (all by session ASC or exact PK)"]
    end

    DB[("engine.sqlite3<br/>sessions (9 idx) · messages (9 idx)<br/>mark_marks · warm_bases")]
    PROC["engine.state.process.read_process<br/>alive | gone | not known"]

    DB --> OS & SES & SEAT_R & OWES & MSGS & MARKS & WARM
    PROC -.->|"process verdict"| OS & SES
```

**Not built at `6faeb5fc4` (unimplemented After — strictly excluded from Before):**
- `CH-CUT` (`request_close` extension for `job:oc-seat-cutoff` / act `seat_cutoff_close`) and the seat-cutoff system job itself do not exist at `6faeb5fc4`.
- F5 `session_supervision.last_checkin_at`, `oc.sh checkin`, and any core check-in/cutoff extension hook do not exist at `6faeb5fc4`.
- Bounded `limit`/`cursor` paging on `Room.open_sessions` does not exist at `6faeb5fc4` (`open_sessions` fetches and sorts all matching rows in memory and defaults to `live=True`).
- Waiting direct-session messages are not returned by `request_close` / `_close_session_attested` (only `BoundFillerContext.return_waiting` accepts `why='session_closed'` for a filler's own key prefix, and `programs.seal` returns waiting rows with `returned_why='sealed'`).

