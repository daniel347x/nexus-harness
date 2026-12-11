# The Engine Room's data today: every store by entity, and where tools ask about sessions, programs and messages

**Beacon tags:** `opc-data-map` (the entry points that write or own each store's truth, by entity) and
`opc-data-questions` (the call sites that answer *which session is this program's*, *is it alive*, *what is still
undelivered* and *is this card open*). Neighbouring diagrams keep their own depth: [stores and retention](opc-stores.md)
(`opc-stores`), [Program Core](opc-program-core.md) (`opc-program-core`, `opc-room-api`), [addressing](opc-addressing.md)
(`opc-addressing`), [backups](opc-backup.md) (`opc-backup`), [host store](opc-host-store.md), [Neon host](opc-neon-host.md),
[Desk rulings](opc-desk-rulings.md).

**Drawn from:** committed `origin/main` at `0a974099` (2026-12-10), with live read-only checks of every database named
here on 2026-12-07, the joined W1-G close/release authority delta shown below (R1 engine ledger, R2 host, Syncer and
App actuators), the post-D-4 Desk cutover (`desk_*` in `engine.sqlite3`, 2026-12-10), and the W1-F2b Room
Conductor-tenure projection and Manager App C6 observation delta (`Meta._session_view` → `Room._session_data`,
`pane_room.drain_programs`, `ClaudeList`, `OpenCodePrograms`, `sessions.js`, `running-strip.js`). This is the system as
it actually runs, landed `Room` reads and remaining gaps included; it draws no unbuilt future proposals. The other
inventory paths retain their recorded baseline; joined publication and resident activation are separate. Row counts,
sizes and growth live in the program's inventory ([ap:8J9OSE]), not here. The additive W2-A mailbox consumer (`msg_*`,
`strand_losses`, `engine_restore_receipts`, `MailWorker`, `oc-mail-*`, `Room.mail_*`) is landed; W2-B then moved every
live producer onto it — `msg_counters.cutover_state`, `seats_batch_replies`, `sb_unsettled_episodes` and the seven-pair
`OUTBOX_WRITES` — fail-closed (`exit 75` pre-flip) until W2-C Step 5 flips the cutover to `(1,'live')` (invariant A3). The W4-B
program-records delta is woven below: `engine.sqlite3` `prog_records` + `prog_meta` behind `ProgRecords` are the truth
for the card's local sections, the seal ledger and the Seal Queue, while `program-cards/CORE.json` is only a rebuildable
Workflowy card cache and `program-seals.jsonl` and `seal-queue.json` are retired; the atomic seal's Docket leg joins
W3-A's real `engine.dk`.
The W4-C Boom cutover ([ap:0OECIY]) makes `prog_boom_*` the one standing-account, run, operation and waiter authority
(`scripts/engine/prog/boom.py`), read through read-only `Room.boom*` and `BoomBridge` and written only by `Boom`,
and retires the per-program `entry.json`, `run.json` and `program.json`.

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
        PROGREC["ProgRecords (scripts/engine/prog/)<br/>sole prog_* writer: card locals, seal ledger, SealQueue;<br/>atomic seal Store.write(('prog','seats','msg','dk'))"]
        WFD["NEXUS daemon<br/>(every Workflowy write)"]
        EXP["oc_export (1 min)"]
        STRW["oc_strands.sweep<br/>(oc-strands.timer, 2 min)"]
        BAK["oc.sh backup<br/>(backup.engine, backup.decisions)"]
    end

    subgraph SES["Sessions and conversation turns"]
        NAT[("native truth: ~/.claude/projects/*.jsonl ·<br/>opencode.db session_v2 / session_message / session_part ·<br/>~/.gemini/antigravity-cli brain/ + conversations/*.db")]
        HOSTDB[("host.sqlite3: sessions, cards, receipts, events ·<br/>agy_records, agy_cards, agy_versions, agy_event_order<br/>(truth for Claude/Neon host state)")]
        ROWS[("rows.sqlite3 (Claude display rows; derived)")]
        HISTDB[("history/archive.sqlite3: sessions, bodies, facts, units<br/>(truth after a trim)")]
        USE[("usage.sqlite: sessions, calls, turns, tool_calls<br/>(turns/tool_calls: Claude + OpenCode only)")]
        META[("engine.sqlite3 meta_sessions<br/>assignment_at + accepted qualifying_assignments<br/>(rebuildable index, all three runtimes)")]
        CLOSE[("engine.sqlite3 meta_session_closes<br/>(truth for per-generation close and release)")]
        ACT["Door lifecycle transport<br/>close/seed futures · OpenCode shell DELETE"]
        CLOSEHEALTH["Room.closes / session / health<br/>read-only generation receipts and durability"]
        REAP["oc_managers.reaping_health → server._reaping_status<br/>→ App paintReaping (numeric/boolean, non-green)"]
    end

    subgraph PRG["Programs"]
        ROOT[("Workflowy program root: authored truth<br/>(program_interface.sessions ≤2-row human MIRROR + frozen pre-cutover sessions_archive parts,<br/>ConductorState, quick_state, program_pause, card, seal note)")]
        MPROG[("engine.sqlite3 meta_programs, meta_legs<br/>(rebuildable projection; tenures live in seats_tenures)")]
        CARDS[("Library app-marks/program-cards/CORE.json<br/>(rebuildable Workflowy card cache only;<br/>zero local sections)")]
        PROGDB[("engine.sqlite3 prog_records + prog_meta (truth):<br/>6 lean kinds · CAS version · zero json_extract ·<br/>records_migrated_at cutover gate · seal_queue_meta")]
        BKDB[("engine.sqlite3 SCHEMA prog.bookkeeping (W4-D truth):<br/>prog_bookkeeping_meta (migrated_at gate, exit 75) ·<br/>prog_conductor_state · prog_conductor_items ·<br/>prog_operation_journals · prog_bookkeeping_reclaim")]
        ND[("nexus-data Git programs/ (readable copy)")]
        ALLOC[("engine.sqlite3 alloc_program_policy + alloc_look_state<br/>truth for live policy and look closures; Allocator sole writer")]
        ROOM["Room.program: work_facts + clock_passes + allocator<br/>Room.allocator: SQLite union and exact provenance"]
        OPT[("optimizer/programs/CORE.json: wallclock-state/2<br/>cadence only; per-program flock and pass-session CAS")]
    end

    subgraph REC["Sockets and records (anchor points)"]
        SOCK[("Workflowy sockets, steers, Q&A, results (truth)")]
        KINDS[("engine.sqlite3 meta_records, meta_retypes<br/>(truth for record kind)")]
        JOUR[("Library workflowy/state: activity-YYYY-MM.jsonl,<br/>freeze-register.jsonl; archive JSON + archive_catalog")]
    end

    subgraph MSG["Messages"]
        HELD[["held oc.sh steer --queue: process memory<br/>(Claude/Neon, logical per-lap re-resolve);<br/>OpenCode: server queue"]]
        INBOX[("engine.sqlite3 seats_items, seats_batches (7 days)<br/>+ inbox-agent/log.jsonl (permanent)")]
        DOOR[("engine.sqlite3 engine_once, seats_deliveries")]
        SB[("engine.sqlite3 sb_watches, sb_digest, sb_actions, sb_commitments")]
        FILES[("asks/*.json · doorbells/*.json ·<br/>desk-wakes/*.sh + systemd user timers")]
        STR[("strands/ledger.json + last.json: OpenCode shell-loss<br/>wakes, saved before send, reconciled by message id<br/>(a specialized durable outbox)")]
        RCPT[("host.sqlite3 receipts / agy_records kind=receipt ·<br/>opencode.db session_message")]
    end

    subgraph BOOM["Boom standing accounts and build runs (W4-C)"]
        WAITB["oc_socket_wait.boom_wait<br/>Room.boom_run + prog_boom_waiters every 5 s"]
        BRIDGEB["BoomBridge + server.py Handler._boom_route<br/>read-only Room; 503 + Retry-After pre-migration; operation_id dedup"]
        BOOMW["Boom (scripts/engine/prog/boom.py)<br/>sole writer · claim/publish/failure fences · zero-I/O Keeper step"]
        ROOMB["Room.boom / boom_run / boom_runs<br/>(Store.reader · retry eligibility · owner_alive)"]
        BOOMDB[("engine.sqlite3 prog_boom_meta · prog_boom_programs/aliases<br/>prog_boom_accounts · prog_boom_runs · prog_boom_operations<br/>prog_boom_waiters · prog_boom_reclaim")]
        BOOMBLOB[("view-summaries/v2/‹uuid›/blobs/‹run_id›.md (immutable)<br/>questions/‹record_id›.json (permanent) · cut_path · scratch")]
    end

    subgraph DSK["Desk rulings and cards"]
        RUL[("engine.sqlite3 desk_* (truth):<br/>desk_rulings + bodies/notes/evidence/fates,<br/>desk_runs · desk_run_items · desk_deliveries ·<br/>desk_modes · desk_seq_log · desk_counters")]
        RUNS[("memory/desk/runs/DK-*/ scratch (never scanned)<br/>· requests/active/ for non-Desk kinds")]
        RULARC[("nexus-data memory/archive/rulings-pre-db/ ·<br/>desk-modes-pre-db.yaml (read-only pre-D-4)")]
    end

    subgraph MRK["Browser-local drafts and trails (per device)"]
        BROWSER[("browser localStorage: unsent composer words,<br/>Send journals, View trail and drafts (per device)")]
    end

    subgraph MEM["Dan's memory"]
        IDX[("~/.cache memory/index.sqlite3 (L1-L6 index; derived)")]
        CLAIMS[("nexus-data memory/claims/*.md, horizon.md (truth)")]
    end

    subgraph SEAT["Seats and standing roles"]
        TEN[("engine.sqlite3 seats_tenures, seats_duties,<br/>seats_coverage, seats_waits (truth)")]
    end

    subgraph USG["Usage and backups"]
        LED[("usage.sqlite calls, quota_readings, refusals<br/>(truth once native sessions are trimmed)")]
        BDEC[("backup/decisions/ + shrink-credits.json ·<br/>E:\\WSL-Backup\\receipts\\{health,alarms}.json")]
    end

    CCH --> HOSTDB --> ROWS
    CCH --> NAT
    AGY --> NAT
    OCS --> NAT
    HIST --> HISTDB
    UDB --> USE
    UDB --> LED
    KEEP --> META
    CLI -->|"Allocator.set_policy / record_look"| ALLOC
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
    CLI --> HELD
    CLI --> FILES
    CLI --> SOCK
    CLI -->|"room boom · view_run"| ROOMB
    WFD --> ROOT
    WFD --> SOCK
    WFD --> JOUR
    DESK --> RUL
    DESK --> RUNS
    DESK --> CLAIMS
    APP --> CARDS
    APP -->|"SealQueue / card locals (ProgRecords)"| PROGREC
    APP --> BROWSER
    CLI -->|"oc.sh seal / room seal / card wait"| PROGREC
    PROGREC --> PROGDB
    KEEP -.->|"Watches.step / MailWorker.deliver (read-only SELECT)"| PROGDB

    APP -->|"POST /api/boom"| BRIDGEB

    EXP --> ND
    BAK --> BDEC
    HELD --> RCPT
    DOOR --> RCPT
    STRW --> STR
    STR -->|"wake by exact message id"| NAT

    ROOT -.->|"registry rows"| MPROG
    HOSTDB -.->|"HostClaude / HostAntigravity feeds"| META
    NAT -.->|"ServerOpenCode feed"| META
    META -.->|"read-only Room / Store.reader (pane_room.py, oc_meta.py)"| APP
    MPROG -.->|"read-only Room / engine.meta.index (zero meta_* SQL)"| APP
    PROGDB -.->|"Room.prog_records / seal* (Store.reader)"| ROOM
    PROGDB -.->|"ProgRecords.card_locals on load/all"| APP
    RUL -.-> IDX
    HISTDB -.-> IDX
```

### 1a. Marks, notes and views: one engine store, no JSON fallback (W5-A)

Every star, Keep, showcase entry, bookmark, item star, round read, tag, model choice, session
name, note and saved/recent view lives in `engine.sqlite3` `mark_*` through ONE `MarkStore`
(writes) and `Room` (reads). The Library `app-marks/` documents, `round-reads/`,
`item-favorites/` and `app-marks/recovery/` are one-time import inputs only
(`oc.sh room mark import-legacy` → `parity` → `--archive-legacy`); the four co-residents
(`program-cards/`, `program-seals.jsonl`, `seal-queue.json`, `first-messages.json`) are not part
of this cutover. Until the import records `mark_meta.migrated_at`, every live mark path fails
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
        JS -->|"/api/marks/* & /api/claude/rename"| MK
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
    MIG["One-Time Idempotent Import<br/>oc.sh room mark import-legacy → parity → --archive-legacy<br/>(excludes program-cards/, program-seals.jsonl, seal-queue.json, first-messages.json)"]
    MK --> MS
    PINS --> MS
    RM --> HT & MN & PINS
    MIG -. "single tx version=1" .-> MS
```

## 2. Program and session: the copies, and who answers "which session is live"

`usage.sqlite` stays outside `engine.sqlite3` and tracks accounting units (`lane:`, `job:`, `session:`, `manager:`,
`unattributed:`) alongside program roots; `usage_db_sources.classify_sessions`, `oc_view_usage.run_usage`, and
`oc_posture.outside_lane` attribute non-program sessions from their birth-stamped `accounting_owner` (inheriting a
parent's program or stamped lane for helpers/subagents) with display names from `config/session_kinds.toml` and
`config/standing_roles.toml` while pre-cutover rows stay unchanged.

`Room` (`scripts/engine/room.py`, read-only verbs over `Store.reader()` plus explicit close/hold commands), `Meta`
(`Meta._session_view` → `Room._session_data`, projecting `tenure`, `conductor_n`, `is_conductor`, and
`kind='conductor'` from 6-column `meta_tenures` in registry order across Claude, OpenCode, and Neon while excluding
Conductor self-forks and codebook workers and keeping Neon's `role=worker` host wire stamp untouched; plus
`rules.acting_conductor`, `rules.conductor_now`, `rules.current_conductor`, `oc_common.current_conductor`), and
`Seats.resolve` (`engine/seats/address.py`) provide the shared three-runtime read layer across Claude, OpenCode, and
Neon. Manager App readers (`ClaudeList`, `OpenCodePrograms` via `pane_room.py` incl. `drain_programs(running=True)`,
`sessions.js`, and `running-strip.js` on desktop and `/m`) consume Room Conductor tenure and C6 `observation`
envelopes directly. W1-F3 closes the policy and blocker gaps: `Room.policy(P)` (indexed cache, read-only fresh
fallback, fail-closed `unknown`) is the one policy reader for Groups 1–7, `Room.active_conductor_blocker` is the one
active-Conductor launch guard (7 rules over 36 cells, retired tenures drained), and `scripts/oc_policy.py` is the
only Workflowy-writing policy orchestrator while `Meta.upsert_program_policy` owns the SQLite write.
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
        AGYREC["host.sqlite3 agy_records kind=execution + agy_versions<br/>(program, socket, parent; a Conductor is role=worker)"]
    end
    subgraph COPIES["Copies made later"]
        MS["engine.sqlite3 meta_sessions / meta_programs<br/>(Meta.step; rebuildable index, read-only toward seats_tenures)"]
        US["usage.sqlite sessions.program_root, socket"]
        HS["history archive.sqlite3 sessions.program_core, units"]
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
        ADDR["Seats.resolve / deliver (engine/seats/address.py) · Switchboard._resolve"]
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
        PANE["Manager App via pane_room.py (Room / Store.reader + drain_programs):<br/>ClaudeList, OpenCodePrograms (Conductor slots + C6 observation),<br/>sessions.js + running-strip.js (desktop & /m), SnapshotBuilder,<br/>view_writer, ClaudeGlance & /api/claude/turns (zero meta_* SQL)"]
        FRZ["oc_freeze.live_sessions · oc_seal.quiescence<br/>(Room + native durability/in-flight diagnostics)"]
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

## 3. Where a message waits until it is delivered

```mermaid
flowchart LR
    SEND["oc.sh steer --queue"] --> RES["Seats.resolve (engine/seats/address.py)<br/>+ logical reresolve callback per lap & pre-admission"]
    RES -->|"cc- / agy-"| HQ[["claude_queue / agy_queue: held in process memory;<br/>watches turn/card and re-resolves logical target per lap<br/>(follows live handovers across backends; refuses retired/sealed)"]]
    RES -->|"ses_"| OQ[["OpenCode server queue for that ses_ id<br/>(delivery=queue)"]]
    HQ -->|"target retired / sealed"| REF["REFUSED while waiting: nothing sent"]
    HQ -->|"turn ends & pre-admission re-resolve ok"| RC[("host receipts / agy_records receipt")]
    DSEND["Door.send (engine: inbox batches, rulings relays,<br/>watches, standing-role deliveries)"] --> ONCE[("engine_once + seats_deliveries")]
    ONCE -->|"admitted, not yet consumed when settled"| PEND["outcome = 'pending' (not NULL): never rewritten;<br/>Keeper._settle selects only outcome IS NULL;<br/>Door.receipt re-reads on demand; pruned after 7 days"]
    NOTE["oc.sh steer --note"] --> DIG[("sb_digest: untaken until the next send<br/>to that program's Conductor")]
    WAKE["Desk one-shot wake (hand-made)"] --> TIMER[("desk-wakes/*.sh + systemd user timer:<br/>a fixed [ap:PROG] in a script; no code owns it")]
    ASKQ["oc.sh ask"] --> ASKS[("asks/MID.json (answered or not)")]
    DRUL["oc_desk.cmd_rule"] --> STATE[("engine.desk one atomic desk transaction:<br/>desk_rulings + desk_deliveries, delivered by DeliverySeam")]
    SWEEP["oc_strands.sweep (2 min)"] --> SLED[("strands/ledger.json: wake saved before send,<br/>reconciled and retried by its exact message id")]
```

### W2-A additive mailbox consumer & Group N restore quarantine (live senders stay on legacy paths until W2-B/W2-C)

```mermaid
flowchart TB
    subgraph BACKUP["Group N In-Place Restore (vault.py + backup.json)"]
        V_RIP["restore_in_place: is_clean_group_receipt kept\nwrite+fsync restore-marker.json (phase='linking', 0600) + dir fsync\nBEFORE move-aside & os.link -> quick_check -> phase='linked'"]
    end
    subgraph STORE["engine.sqlite3 — Store Outbox + Restore Quarantine"]
        S_OPEN["Store.open(): deterministic receipt_id (valid/malformed/unreadable)\nStep 1 BEGIN IMMEDIATE: hold sweep -> corrupt alert -> engine_restore_receipts\nStep 2 post-commit: consumed_at ack OR atomic rename to quarantined_path"]
        S_RO["Store.reader() / Room.open(): zero mutation\nfail-closed coverage['store'] = restore_pending | restore_marker_corrupt"]
        S_WRITE["Store.write(module | set): subset-only nesting + strict _authorize prefixes\nMODULES += ('msg', 'strand')"]
    end
    subgraph MAIL["Additive Mailbox Consumer (W2-A — zero live senders migrated yet)"]
        M_DB["scripts/engine/msg/: msg_messages, msg_records, msg_attempts, msg_handover_obligations\nscripts/engine/strand/: strand_losses (declared ('strand','msg') outbox)\nconfig/actors.toml -> msg/vocab.py"]
        M_STEP["Keeper.run_pass -> Mail.step (index-only, 0 native I/O)\ndead custody · 900s pending-now-overdue · finite wrap handover review/rearm · spawn workers"]
        M_WORK["oc-mail-{claude,opencode,antigravity} -> MailWorker\nper-(session,when) busy-skip · landed-socket redirect/pinning · write_started_at CAS"]
        M_ROOM["Room.mail_* + oc_room (mail*, send, withdraw, answer, resolve, resolve-handover)"]
    end
    subgraph DOOR["Additive Door & Runtime Gates (A3: legacy Door.send/Keeper._settle intact until W2-C)"]
        D_PREP["Door.send_prepared (mail_meta, resume=True, no OpenCode queue) + Door.look"]
        D_OC["OpenCodeAdapter (once_per_id=True; look zero-output HTTP 400 consumed guard)"]
        D_CC["ClaudeAdapter (once_per_id=False; validated receipt['mail'])"]
        D_AGY["AgyAdapter (once_per_id=False; agy resume-frontend reopen=False;\nP0 probe-gated active mid-turn: may_send + Native.send/prompt_response + agy_delivery:535)"]
    end
    V_RIP --> S_OPEN
    S_OPEN --> S_WRITE --> M_DB
    S_RO --> M_ROOM
    M_DB --> M_STEP --> M_WORK --> D_PREP
    D_PREP --> D_OC & D_CC & D_AGY
    M_DB --> M_ROOM
```

### W2-B live-producer cutover, 7-pair OUTBOX_WRITES & batch reply separation (fail-closed until W2-C)

```mermaid
flowchart TB
    subgraph OUT["The closed outbox: one Store.write may cross these modules, and only these"]
        OW["OUTBOX_WRITES (10 pairs)<br/>strand↔msg · desk↔msg · seats↔msg · sb↔msg · alloc↔msg<br/>W3-A adds dk↔msg · dk↔desk · desk↔dk<br/>literal string/tuple modules only; no other pair is declared"]
    end
    subgraph GATE["Fail-closed authority"]
        MC["msg_counters.cutover_state<br/>(0,'pre_cutover') until W2-C Step 5 → (1,'live')<br/>Mail.require_live() exits 75 before any write"]
    end
    subgraph MSG["The mailbox (engine.msg)"]
        MM["msg_messages: one durable message<br/>30d body clear / 90d tombstone prune"]
        MR["msg_records: a question's qa/qa_pointer/asker_pointer"]
        MA["msg_attempts: one worker attempt"]
        MHO["msg_handover_obligations: finite wrap review"]
        SB["seats_batch_replies(batch_id,item_id) + idx(message_id)<br/>reply_state='answered_enqueued'"]
        SUE["sb_unsettled_episodes<br/>600 s · +1800 s Conductor · +3600 s/absent → Manager"]
    end
    subgraph RETIRED["Retired file stores and seams (W2-B; tables stay until W2-C)"]
        R1["asks/*.json · doorbells/*.json · desk-wakes/*.sh · strands/ledger.json"]
        R2["DeliverySeam + engine/desk/delivery.py · oc_desk.cmd_deliver"]
        R3["claude_queue/agy_queue/dispatch_hook/resolve_conductor<br/>ask_dir/ledger_save/busy_refusal · _deferred_wakes · Digest writes"]
        R4["_held_until/relay_retry_at/_relay_one/relay_send"]
    end
    subgraph A4["The exact A4 remainder (deleting either is W2-C)"]
        A41["address.deliver — its two Door sends"]
        A42["Seats.deliver — defined, zero callers"]
        A43["actions.py:161 — the retained non-message wake"]
    end
    MC --> MM
    OW --> MM
    MM --> MA
    MM --> SB
    MM --> MR
    SB -->|"batch.on_mail_returned via Mail.settle<br/>('msg','seats')"| MM
    MM --> SUE
    RETIRED -.->|"replaced by"| MM
```

Every migrated producer commits its own state and its message row in ONE transaction under the closed outbox; nothing
writes a retired file path, and the exact A4 remainder stays defined for W2-C to delete.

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
| Sessions | `claude-headless/host.sqlite3` `sessions`, `cards`, `receipts`, `events`, … | one Claude conversation record / card / send receipt / event | truth for host state | Claude host `Store` |
| Sessions | `host.sqlite3` `agy_records`, `agy_cards`, `agy_versions`, `agy_event_order`, `agy_events` | one Neon execution record (by kind) / card / ordered step | truth for Neon host state | Claude host `Store.agy_put` |
| Session closes | `engine.sqlite3` `meta_session_closes` (`meta.closes`) | one generation's admission, teardown, absence and release receipt; old generations remain visible | truth | `Close.admit` / `Close.step`; host `close_task` and natural exit write the `card/1` release evidence; read by `Room` through Meta only. By-hand `oc.sh seat close` / `oc_agy.close` ask the host directly and write no row |
| Turns | `claude-headless/rows.sqlite3` `rows`, `row_keys`, … | one Claude display row | derived (rebuilt) | host projector |
| Turns | `usage.sqlite` `turns`, `tool_calls`, `calls` | one input turn / tool call / model call | derived; truth for calls once natives are trimmed | `oc_usage_db.build` |
| Turns | `history/archive.sqlite3` `sessions`, `bodies`, `facts`, `units` | one archived conversation | truth after a trim | `oc_history.write_session` |
| Programs | Workflowy program root (`program_interface.sessions` ≤2-row human mirror, `sessions_archive` parts, ConductorState, card, seal note) | one program's authored record + a one-way mirror of the tenure authority | truth (authored) / mirror (W4-A) | `tenures.bind` + `oc_registry.sync_root_mirror` (mirror), `oc_launch`, Conductors, `oc_seal` |
| Programs | `engine/engine.sqlite3` `meta_programs`, `meta_legs`, `meta_sessions`, `meta_cursors`, and `seats_tenures` as the one tenure authority | one program / socket leg / session / Conductor tenure | rebuildable projection (`seats_tenures` projects Conductor `tenure`/`conductor_n`/`is_conductor`/`kind='conductor'` via `Meta._session_view` → `Room._session_data` in registry order; `meta_programs` carries Migration #8's eight policy-cache columns and its `session.context` fingerprint; read via read-only `Room` / `Store.reader` / `Room.policy` in `oc_meta.py`, `pane_room.py` and the Groups 1–7 consumers, zero direct `meta_*` SQL in App readers) | `Meta.step` (read-only toward `seats_tenures`), `Meta.seed_program_policy`, `Meta.upsert_program_policy` |
| Policy | `engine.sqlite3` `alloc_program_policy`, `alloc_look_state` | one program policy / global or program look | truth after explicit legacy cutover | `Allocator` only; Room reads without migration |
| Optimizer | `optimizer/programs/<CORE>.json` `wallclock-state/2` | clock start/done, assessed work snapshot, skip, releases and bounded Tower history | local cadence state, never work identity | `oc_optimizer.mutate_state`, per-program flock and pass-session CAS |
| Programs | `engine/engine.sqlite3` `prog_records`, `prog_meta` | one program record (wait, milestone, stop, resume), one program's seal-ledger row, or one SealQueue entry / the cutover gate and queue counters | truth (6 lean kinds, CAS `version`, zero `json_extract`; `program-seals.jsonl` and `seal-queue.json` retired) | `ProgRecords` (sole `prog_*` writer); read by `ProgramCards`, `oc_seal_ledger`, `SealQueue`, `Room.seal*` and the pane witnesses |
| Programs | `engine/engine.sqlite3` `prog_bookkeeping_meta`, `prog_conductor_state`, `prog_conductor_items`, `prog_operation_journals`, `prog_bookkeeping_reclaim` (`SCHEMA_NAME = "prog.bookkeeping"`) | one program's cutover gate / Conductor baton / tracked item / operation journal row / queued terminal journal directory | truth for Conductor state and operation journals after cutover (90-day item and row retention; open items are never pruned) | `engine.prog.bookkeeping.Bookkeeping` (sole writer; `Bookkeeping.on_program_seal` runs inside `ProgRecords.seal`'s atomic transaction); the `Keeper` SQLite-only slots start at most one detached `oc.sh room bookkeeping reclaim` per store |
| Programs | `engine/engine.sqlite3` plus Workflowy: `⚙️ ConductorState` (`<= 8 KiB`), `#pinned` `📁 Conductor history` Dock (`Conductor log ·` / `Conductor Report · NNN` / `Conductor run ·`, `<= 2 KiB` receipts), `Handoff facts` (`<= 512 B`) | one program's one-way human projections | mirror / projection only (SQLite is the authority once `migrated_at` is set) | `Bookkeeping.render_conductor_state` and the Phase-3 keyed projection; `render_handoff_facts`; the Dock is `#pinned` and connective, its frozen children archive individually |
| Programs | `ManagerLibrary/app-marks/program-cards/<CORE>.json` | one card copy | rebuildable Workflowy card cache only (zero local sections) | `ProgramCards.write` / `sync` |

| Booms | `engine.sqlite3` `prog_boom_programs`, `prog_boom_aliases`, `prog_boom_accounts` | one Boom program identity / alias / standing or question account | truth | `Boom.register_program` / `Boom.publish_account` (sole writer; read via read-only `Room.boom`) |
| Booms | `engine.sqlite3` `prog_boom_runs`, `prog_boom_operations`, `prog_boom_waiters`, `prog_boom_reclaim`, `prog_boom_meta` | one build run / operation / live waiter witness / queued reclaim path / the `migrated_v2_at` gate | truth (30-day run retention; a live waiter or `published_run_id` blocks pruning) | `Boom.*` (sole writer); `Boom.register_waiter`/`unregister_waiter`; `Keeper` → `Boom.reclaim_step` → `oc.sh boom reclaim` |
| Booms | `view-summaries/v2/<uuid>/blobs/<run_id>.md`, `cut_path`, `gathering.md`/`gathering.json`, `threads.json`, `questions/<record_id>.json` | one immutable answer body / diff cut / rebuildable content or memo / permanent question record | content referenced by SQLite path + SHA-256; `questions/*.json` permanent history | `oc_view_run` (write+fsync before publish), `oc_view_cache` blob helpers; reclamation never removes question files |
| Records | `engine.sqlite3` `meta_records`, `meta_retypes` | one anchor point's record kind / one retype | truth | `engine/meta/records.py` |
| Records | `ManagerLibrary/workflowy/state/activity-YYYY-MM.jsonl`, `freeze-register.jsonl`; `ManagerLibrary/workflowy/*.json` | one daemon write / freeze event / archived subtree | truth | NEXUS daemon |
| Messages | `engine.sqlite3` `seats_items`, `seats_batches`, `seats_batch_replies`, `seats_deliveries`, `engine_once`, `sb_watches`, `sb_digest`, `sb_actions`, `sb_commitments`, `sb_unsettled_episodes` | one inbox item / batch / Manager-answer reply / standing delivery / once-only send / watch / note / action / commitment / idle-unsettled episode | truth (7- to 30-day retention; `sb_digest` takes no new row since W2-B and drops in W2-C) | keeper, `oc_inbox_agent`, `oc_steer`, `batch.on_mail_returned` |
| Messages | `inbox-agent/log.jsonl`; `asks/<mid>.json`; `doorbells/<sid>.json`; `desk-wakes/` + `~/.config/systemd/user/desk-wake-*` | one inbox event / ask / shell-wait claim / deferred wake | truth (files) | `oc_inbox_agent.log_event`, `oc_ask`, `oc_doorbell.arm`, by hand |
| Messages | process memory of `oc_steer.py --queue` | one held send (with per-lap logical target re-resolution) | nowhere on disk | `claude_queue`, `agy_queue` |
| Messages | `~/.local/state/opencode-companion/strands/ledger.json`, `last.json`, `ledger.lock` | one lost OpenCode shell (`entries`) / one wake message saved before it is sent, reconciled by exact message id (`wakes`) / the latest sweep | truth (a specialized outbox) | `oc_strands.sweep` (`oc-strands.timer`); `held_notices` reads `opencode.db` `session_inbox` |
| Messages | `engine.sqlite3` `msg_messages`, `msg_records`, `msg_attempts`, `msg_handover_obligations`, `msg_counters`, `strand_losses` (W2-A's consumer, now every live producer's one mailbox behind `msg_counters.cutover_state`; the closed 7-pair `OUTBOX_WRITES` is the only way a write crosses modules) | one durable message / linked record / worker attempt / handover obligation / cutover counter / Strand loss | truth (30d body clear, 90d tombstone prune; open/unanswered/review-referenced retained) | `engine.msg.Mail`, `MailWorker`, `engine.strand.Strand`, `oc_room` |
| Memory | `~/.cache/opencode-companion/memory/vectors/` | one level's packed vector matrix, chunk-id array and generation manifest | derived (rebuilt during a search when stale) | `memory/vectors.build_matrix` |
| Sessions | `~/.local/share/opencode/{shell,tool-output,snapshot,log}/` | shell outputs / retained tool outputs / snapshots / service log | truth (native) | OpenCode service; `plugins/tool-output-stub.ts` |
| Source | `/var/lib/opencode-companion/runtime/` (commit trees, `blobs/`, `.published-source.json`) | one published commit of a repository | derived from published Git | `published_source.SourceStore.materialize`; read by launchers and resident services |
| Accounts | `~/.config/opencode-companion/{claude-accounts,chatgpt-accounts,subscriptions}.json`, `state/claude-account.json` | account identities, credential references, the selected Claude account | truth | account commands |
| Manager | `engine.sqlite3` `seats_tenures` (`scope=''`, `role='primary'`) | the acting Manager tenure — number, sub-ordinal and dock from the typed row | truth (W4-A absorbed the `.oc_config.json` `manager_session` pointer; `.oc_config.json` keeps only the Claude settings) | `tenures.bind`/`tenures.end`; read by `Room.holder("primary")` / `oc_common.primary_manager_session` |
| Programs | `nexus-data/.git/nexus-export/{state.json,render/}` and `.git/nexus-export-locks/{run,writer}.lock` | the exporter's journal cursor and watched units / shared writer lock / render staging | truth (local, not in Git history) | `oc_export.Exporter`, `oc_export_git.Repo`, `oc_export_relocate` |
| Operations | `~/.local/state/opencode-companion/upgrade-watch/` | latest upgrade check, history, per-version reports | truth (operational) | `oc_upgrade_watch.check` (weekly timer) |
| Backups | `~/.local/state/opencode-companion/backup/decisions/` (`active/`, `consumed/`, `receipts/`, `shrink-credits.json`) and `E:\WSL-Backup\receipts\{health,alarms,deletes}` | one backup delete/ignore/allowlist decision, shrink credit, health verdict, or domain alarm | truth (90-day retention on consumed/applied) | `backup.decisions`, `backup.engine`, `backup.health`, `backup.vault` |
| Backups | `engine.sqlite3` `engine_restore_receipts` + `restore-marker.json` (Group N write-before-link) | one consumed or quarantined Group N restore marker receipt | truth (deterministic crash-stable quarantine) | `backup.vault.restore_in_place`, `engine.store.Store.open` |
| Desk | `engine.sqlite3` `desk_*` (`desk_rulings`, `desk_ruling_bodies`, `desk_ruling_notes`, `desk_ruling_evidence`, `desk_ruling_fates`, `desk_runs`, `desk_run_items`, `desk_deliveries`, `desk_modes`, `desk_seq_log`, `desk_counters`) | one ruling / body / note / evidence / fate / run / item / delivery / mode / sequence witness / counter | truth (W2-B: `commit_ruling`/`finish_run` also commit the ruling's `msg_messages` row in ONE `("desk","msg")` transaction, and delivery reads `message_key`/`delivery_valid`/`project_delivery_state`/`mirror_mail`; `desk_deliveries` stays until W2-C drops it) | `engine.desk` (`oc_desk`), `oc-desk-sweep`; `import-legacy` for the one-time import |
| Desk (pre-D-4 archive) | `nexus-data/memory/archive/rulings-pre-db/` and `desk-modes-pre-db.yaml` | one pre-cutover ruling file / the old modes file | read-only history | none (archived at the D-4 cutover) |
| Marks | `engine.sqlite3` `mark_*` (`mark_marks`, `mark_tag_defs`, `mark_notes`, `mark_note_parts`, `mark_views`, `mark_history`, `mark_meta`) | one star, Keep, showcase entry, bookmark, item star, round read, tag, model choice, session name, note or saved/recent view | truth (no age deletion: an explicit clear/delete only; every version stays in `mark_history`) | `engine.mark.MarkStore` (writes) and `Room` (reads); the retired `ManagerLibrary/app-marks/*.json`, `round-reads/` and `item-favorites/` are one-time import inputs of `oc.sh room mark import-legacy` |
| Memory | `~/.cache/opencode-companion/memory/index.sqlite3`; `nexus-data/memory/claims/` | one indexed document, chunk, vector, edge / one claim | derived / truth | `oc.sh mem ingest`, claim writer |
| Seats | `engine.sqlite3` `seats_tenures`, `seats_duties`, `seats_coverage`, `seats_waits` (with `seats_batch_replies` and `sb_unsettled_episodes` beside them) | one tenure (program Conductor or standing role) / duty / coverage / waited-on mark / Manager-answer reply / idle-unsettled episode | truth (W2-B: every Seats message producer commits through the injected `seats.mail`, never a native Door send; `Seats.deliver` stays defined with zero callers for W2-C) | `engine/seats/*`, `oc_managers.adopt_primary` |

| Usage | `usage.sqlite` `calls`, `quota_readings`, `refusals`, `prices` | one model call / meter reading / refusal / rate | truth for readings and old calls | usage timers |
| Decisions | `engine.sqlite3` `dk_decisions`, `dk_counters`, `dk_handover_watermarks` | one decision / counter / handover watermark | truth | `engine.dk.Docket`, `oc_desk`, `oc_inbox_agent`, `oc_room`, `Keeper` |

## 5. What the slices select

- **`opc-data-map` (23 entry points):** `engine.store.Store`, `Meta.step`, `engine.seats.tenures.bind`,
  `oc_launch.bind_row`, the host's `Store.put` and `Store.agy_put`, `oc_history.write_session`,
  `usage_db_turns.ingest_turns`, `usage_db_sources.classify_sessions`, `oc_posture.outside_lane`,
  `oc_view_usage.run_usage`, `ProgramCards`, `oc_seal_ledger.append`, `MemoryWriter` (`scripts/memory/gitwriter.py`),
  `oc_export.Exporter`, `engine.seats.queue.admit`, `oc_inbox_agent.log_event`, `oc_doorbell.arm`,
  `oc_strands.sweep`, `SessionPins` (`scripts/oc_pins.py`), `ItemStars` (`transcription-pane/item_stars.py`),
  `RoundReads` (`transcription-pane/round_reads.py`), and `SessionNames` (`transcription-pane/claude_launch.py`).
- **`opc-data-questions` (28 entry points):** `engine.room.Room`, `rules.acting_conductor`, `rules.conductor_now`,
  `rules.current_conductor`, `oc_common.current_conductor`, `engine.seats.address.resolve` and `deliver`,
  `Switchboard._resolve`, `oc_steer.run_manager`, `oc_ask.resolve`, `oc_seat.conductor_of` and
  `start_conductor_fork`, `oc_manager_fork.start_conductor`, `oc_engage.conductor_card`, `oc_view_now.window_inventory`
  and `program_sessions`, `oc_running.collect_running`, `oc_claude_view.conversation`, `oc_freeze.live_sessions`,
  `oc_sessions.programs_from_meta`, `oc_standing.read_session`, `ClaudeList._fill`, `oc_steer.run_note`,
  `_enqueue_target` and `run_opencode`, `Door._settle`, `Keeper._settle`, `oc_strands.held_notices`.
- **`opc-mail` (W2-A additive mailbox, W2-B's live cutover):** `Mail`, `Mail.require_live`,
  `Mail.send`/`step`/`withdraw`/`answer`/`resolve`/`resolve_handover`/`settle`,
  `MailWorker` (`take`/`deliver`/`look`), `Strand` (`record_losses_and_notify`), `oc_mail_worker.main`,
  `Door.send_prepared`, `OpenCodeAdapter.send_prepared`/`look`, `AgyAdapter.send_prepared`, `Keeper`, `Room`,
  `oc_room.main`, and the W2-B entry points: `engine.desk.mirror_mail`, `batch._settle`/`batch.on_mail_returned`,
  `queue.RETAIN_UNTIL_CLEARED`, `oc_inbox_agent.{seats,dismiss,requeue}`, `oc_steer.{run,run_manager}`,
  `oc_ask.ask`, `Switchboard._wake`, `Watches.step`, `ProgramCards.scheduled_wait`, `oc_strands.sweep`,
  `Allocator.set_policy_and_notify`, `oc_optimizer.ring_conductor`, `oc_archive_schedule.deliver_notice` and
  `ConductorNotices`.
- **`opc-decisions` (W3-A Decisions):** `engine.dk.Docket` (`open`/`answer`/`applied`/`effective`/`instruction_valid`/
  `close`/`close_for_seal`/`step`/`backfill_cohort`), `Room.decisions`/`decision`/`cards`/`program`, `oc_room`
  (`decisions`/`decision`/`cards`/`decide`), `Desk.create_run`/`commit_ruling`/`record_fate`, `oc_inbox_agent.admit`/
  `hold`, `engine.seats.batch._as_offered`, `Keeper.run_pass`, `oc_engage.owed_question`/`build_card`, and
  `MailWorker` instruction validity.
- **`opc-boom` (W4-C):** `Boom`, `Room.resolve_boom_program`/`boom`/`boom_run`/`boom_runs`, `BoomBridge`,
  `oc_view_run.main` (`--publish-only`), `oc_boom.main`, and `oc_socket_wait.boom_wait` — the typed Boom authority
  and its read-only readers named above.
