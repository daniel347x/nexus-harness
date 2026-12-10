# The Engine Room's data today: every store by entity, and where tools ask about sessions, programs and messages

**Beacon tags:** `opc-data-map` (the entry points that write or own each store's truth, by entity) and
`opc-data-questions` (the call sites that answer *which session is this program's*, *is it alive*, *what is still
undelivered* and *is this card open*). Neighbouring diagrams keep their own depth: [stores and retention](opc-stores.md)
(`opc-stores`), [Program Core](opc-program-core.md) (`opc-program-core`, `opc-room-api`), [addressing](opc-addressing.md)
(`opc-addressing`), [backups](opc-backup.md) (`opc-backup`), [host store](opc-host-store.md), [Neon host](opc-neon-host.md),
[Desk rulings](opc-desk-rulings.md).

**Drawn from:** committed `origin/main` at `0a974099` (2026-12-10), with live read-only checks of every database named
here on 2026-12-07, and the joined W1-G close/release authority delta shown below (R1 engine ledger, R2 host, Syncer
and App actuators); the Desk rows and diagram reflect the post-D-4 cutover (live `desk_*` in `engine.sqlite3`,
2026-12-10). This is the system as it actually runs, landed `Room` reads and remaining gaps included; it draws
no unbuilt future proposals. The other inventory paths retain their recorded baseline; joined publication and resident
activation are separate. Row counts, sizes and growth live in the program's inventory ([ap:8J9OSE]), not here. The additive W2-A mailbox consumer (`msg_*`, `strand_losses`, `engine_restore_receipts`, `MailWorker`, `oc-mail-*`, `Room.mail_*`) is landed alongside the existing senders; live senders remain untouched until W2-B/W2-C (invariant A3).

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
        APP["Manager App :9911<br/>(marks, notes, stars, seal queue)"]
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
        ROOT[("Workflowy program root (truth):<br/>program_interface.sessions registry + sessions_archive parts,<br/>ConductorState, quick_state, program_pause, card, seal note")]
        MPROG[("engine.sqlite3 meta_programs, meta_tenures, meta_legs<br/>(rebuildable projection)")]
        CARDS[("Library app-marks/program-cards/CORE.json<br/>(card copy + local-only stop, typed_wait, milestone)")]
        SEALS[("Library program-seals.jsonl + seal-queue.json")]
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

    subgraph DSK["Desk rulings and cards"]
        RUL[("engine.sqlite3 desk_* (truth):<br/>desk_rulings + bodies/notes/evidence/fates,<br/>desk_runs · desk_run_items · desk_deliveries ·<br/>desk_modes · desk_seq_log · desk_counters")]
        RUNS[("memory/desk/runs/DK-*/ scratch (never scanned)<br/>· requests/active/ for non-Desk kinds")]
        RULARC[("nexus-data memory/archive/rulings-pre-db/ ·<br/>desk-modes-pre-db.yaml (read-only pre-D-4)")]
    end

    subgraph MRK["Dan's marks, notes and views"]
        MARKS[("Library app-marks/: session-pins, session-notes,<br/>session-names, view-roots, view-saved, item-tags,<br/>round-reads/ · item-favorites/ (turn notes, stars)")]
        BROWSER[("browser localStorage: unsent composer words,<br/>Send journals, View history (per device)")]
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
    CLI --> ROOT
    CLI --> HELD
    CLI --> FILES
    CLI --> SOCK
    WFD --> ROOT
    WFD --> SOCK
    WFD --> JOUR
    DESK --> RUL
    DESK --> RUNS
    DESK --> CLAIMS
    APP --> MARKS
    APP --> CARDS
    APP --> SEALS
    APP --> BROWSER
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
    RUL -.-> IDX
    HISTDB -.-> IDX
```

## 2. Program and session: the copies, and who answers "which session is live"

`usage.sqlite` stays outside `engine.sqlite3` and tracks accounting units (`lane:`, `job:`, `session:`, `manager:`,
`unattributed:`) alongside program roots; `usage_db_sources.classify_sessions`, `oc_view_usage.run_usage`, and
`oc_posture.outside_lane` attribute non-program sessions from their birth-stamped `accounting_owner` (inheriting a
parent's program or stamped lane for helpers/subagents) with display names from `config/session_kinds.toml` and
`config/standing_roles.toml` while pre-cutover rows stay unchanged.

On `0a974099`, `Room` (`scripts/engine/room.py`, 17 read-only verbs over `Store.reader()`), `Meta`
(`rules.acting_conductor`, `rules.conductor_now`, `rules.current_conductor`, `oc_common.current_conductor`), and
`Seats.resolve` (`engine/seats/address.py`) provide the shared three-runtime read layer across Claude, OpenCode, and
Neon. Remaining gaps: `oc_launch` and `oc_preflight` still inspect native busy/occupancy beside `Room`,
program policy reads are still scattered across callers (`Room.policy` not yet built), and `meta_tenures.since`/`until`
are not yet populated.

```mermaid
flowchart TD
    subgraph STAMP["Written at launch (the stamps)"]
        REG["Workflowy root: program_interface.sessions<br/>(oc_launch.bind_row; oc_registry.read_registry reads it)"]
        OCMD["opencode.db session_v2.metadata<br/>(program, socket, parent_seat, conductor_n)"]
        CCREC["host.sqlite3 sessions.record + cards<br/>(program, socket, parent, role)"]
        AGYREC["host.sqlite3 agy_records kind=execution + agy_versions<br/>(program, socket, parent; a Conductor is role=worker)"]
    end
    subgraph COPIES["Copies made later"]
        MS["engine.sqlite3 meta_sessions / meta_tenures / meta_programs<br/>(Meta.step; meta_tenures.since and until are empty)"]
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
        ROOM["Room (scripts/engine/room.py, 17 read-only verbs over Store.reader)<br/>oc_meta.open_room / room_holder / members / on_sockets · oc.sh room"]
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
        PANE["Manager App via pane_room.py (Room / Store.reader):<br/>ClaudeList, OpenCodePrograms, SnapshotBuilder, view_writer,<br/>ClaudeGlance & /api/claude/turns (zero meta_* SQL)"]
        FRZ["oc_freeze.live_sessions · oc_seal.quiescence<br/>(Room + native durability/in-flight diagnostics)"]
        FORK["oc_seat.conductor_of / start_conductor_fork ·<br/>oc_manager_fork.start_conductor · seat_turn.read_state · oc_standing.read_session"]
        SNAP["oc_sessions.programs_from_meta · oc_telemetry · oc_doorbells · oc_optimizer"]
        LPRE["oc_launch / oc_preflight (Room holder + private native busy/occupancy checks)"]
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
| Programs | Workflowy program root (`program_interface`, `sessions_archive` parts, ConductorState, card, seal note) | one program's authored record | truth | `oc_launch`, `oc_registry`, Conductors, `oc_seal` |
| Programs | `engine/engine.sqlite3` `meta_programs`, `meta_tenures`, `meta_legs`, `meta_sessions`, `meta_cursors` | one program / registry row / socket leg / session | rebuildable projection (read via read-only `Room` / `Store.reader` in `oc_meta.py` and `pane_room.py`, zero direct `meta_*` SQL in App readers) | `Meta.step` |
| Policy | `engine.sqlite3` `alloc_program_policy`, `alloc_look_state` | one program policy / global or program look | truth after explicit legacy cutover | `Allocator` only; Room reads without migration |
| Optimizer | `optimizer/programs/<CORE>.json` `wallclock-state/2` | clock start/done, assessed work snapshot, skip, releases and bounded Tower history | local cadence state, never work identity | `oc_optimizer.mutate_state`, per-program flock and pass-session CAS |
| Programs | `ManagerLibrary/app-marks/program-cards/<CORE>.json`, `program-seals.jsonl`, `seal-queue.json` | one card copy / seal line / App seal job | copy; truth for local-only card fields and the App queue | `ProgramCards`, `oc_seal_ledger.append`, App |
| Records | `engine.sqlite3` `meta_records`, `meta_retypes` | one anchor point's record kind / one retype | truth | `engine/meta/records.py` |
| Records | `ManagerLibrary/workflowy/state/activity-YYYY-MM.jsonl`, `freeze-register.jsonl`; `ManagerLibrary/workflowy/*.json` | one daemon write / freeze event / archived subtree | truth | NEXUS daemon |
| Messages | `engine.sqlite3` `seats_items`, `seats_batches`, `seats_deliveries`, `engine_once`, `sb_watches`, `sb_digest`, `sb_actions`, `sb_commitments` | one inbox item / batch / standing delivery / once-only send / watch / note / action / commitment | truth (7- to 30-day retention) | keeper, `oc_inbox_agent`, `oc_steer` |
| Messages | `inbox-agent/log.jsonl`; `asks/<mid>.json`; `doorbells/<sid>.json`; `desk-wakes/` + `~/.config/systemd/user/desk-wake-*` | one inbox event / ask / shell-wait claim / deferred wake | truth (files) | `oc_inbox_agent.log_event`, `oc_ask`, `oc_doorbell.arm`, by hand |
| Messages | process memory of `oc_steer.py --queue` | one held send (with per-lap logical target re-resolution) | nowhere on disk | `claude_queue`, `agy_queue` |
| Messages | `~/.local/state/opencode-companion/strands/ledger.json`, `last.json`, `ledger.lock` | one lost OpenCode shell (`entries`) / one wake message saved before it is sent, reconciled by exact message id (`wakes`) / the latest sweep | truth (a specialized outbox) | `oc_strands.sweep` (`oc-strands.timer`); `held_notices` reads `opencode.db` `session_inbox` |
| Messages | `engine.sqlite3` `msg_messages`, `msg_records`, `msg_attempts`, `msg_handover_obligations`, `strand_losses` (additive W2-A consumer; zero live senders migrated until W2-B) | one durable message / linked record / worker attempt / handover obligation / Strand loss | truth (30d body clear, 90d tombstone prune; open/unanswered/review-referenced retained) | `engine.msg.Mail`, `MailWorker`, `engine.strand.Strand`, `oc_room` |
| Memory | `~/.cache/opencode-companion/memory/vectors/` | one level's packed vector matrix, chunk-id array and generation manifest | derived (rebuilt during a search when stale) | `memory/vectors.build_matrix` |
| Sessions | `~/.local/share/opencode/{shell,tool-output,snapshot,log}/` | shell outputs / retained tool outputs / snapshots / service log | truth (native) | OpenCode service; `plugins/tool-output-stub.ts` |
| Source | `/var/lib/opencode-companion/runtime/` (commit trees, `blobs/`, `.published-source.json`) | one published commit of a repository | derived from published Git | `published_source.SourceStore.materialize`; read by launchers and resident services |
| Accounts | `~/.config/opencode-companion/{claude-accounts,chatgpt-accounts,subscriptions}.json`, `state/claude-account.json` | account identities, credential references, the selected Claude account | truth | account commands |
| Manager | `<repo>/scripts/.oc_config.json` | the acting Manager session pointer | truth, kept in step with the newest Manager-Session Dock | `oc_common.save_config`, `verify_manager_session` |
| Programs | `nexus-data/.git/nexus-export/{state.json,render/}` and `.git/nexus-export-locks/{run,writer}.lock` | the exporter's journal cursor and watched units / shared writer lock / render staging | truth (local, not in Git history) | `oc_export.Exporter`, `oc_export_git.Repo`, `oc_export_relocate` |
| Operations | `~/.local/state/opencode-companion/upgrade-watch/` | latest upgrade check, history, per-version reports | truth (operational) | `oc_upgrade_watch.check` (weekly timer) |
| Backups | `~/.local/state/opencode-companion/backup/decisions/` (`active/`, `consumed/`, `receipts/`, `shrink-credits.json`) and `E:\WSL-Backup\receipts\{health,alarms,deletes}` | one backup delete/ignore/allowlist decision, shrink credit, health verdict, or domain alarm | truth (90-day retention on consumed/applied) | `backup.decisions`, `backup.engine`, `backup.health`, `backup.vault` |
| Backups | `engine.sqlite3` `engine_restore_receipts` + `restore-marker.json` (Group N write-before-link) | one consumed or quarantined Group N restore marker receipt | truth (deterministic crash-stable quarantine) | `backup.vault.restore_in_place`, `engine.store.Store.open` |
| Desk | `engine.sqlite3` `desk_*` (`desk_rulings`, `desk_ruling_bodies`, `desk_ruling_notes`, `desk_ruling_evidence`, `desk_ruling_fates`, `desk_runs`, `desk_run_items`, `desk_deliveries`, `desk_modes`, `desk_seq_log`, `desk_counters`) | one ruling / body / note / evidence / fate / run / item / delivery / mode / sequence witness / counter | truth | `engine.desk` (`oc_desk`), `oc-desk-sweep`; `import-legacy` for the one-time import |
| Desk (pre-D-4 archive) | `nexus-data/memory/archive/rulings-pre-db/` and `desk-modes-pre-db.yaml` | one pre-cutover ruling file / the old modes file | read-only history | none (archived at the D-4 cutover) |
| Marks | `ManagerLibrary/app-marks/*.json`, `round-reads/`, `item-favorites/` | one star, pin, note, name, view, tag or read mark | truth | Manager App (`SessionPins`, `ItemStars`, `RoundReads`, `SessionNames`) |
| Memory | `~/.cache/opencode-companion/memory/index.sqlite3`; `nexus-data/memory/claims/` | one indexed document, chunk, vector, edge / one claim | derived / truth | `oc.sh mem ingest`, claim writer |
| Seats | `engine.sqlite3` `seats_tenures`, `seats_duties`, `seats_coverage`, `seats_waits` | one standing-role tenure / duty / coverage / waited-on mark | truth | `engine/seats/*`, `oc_managers.adopt_primary` |
| Usage | `usage.sqlite` `calls`, `quota_readings`, `refusals`, `prices` | one model call / meter reading / refusal / rate | truth for readings and old calls | usage timers |
| Decisions | `engine.sqlite3` `dk_decisions`, `dk_counters`, `dk_handover_watermarks` | one decision / counter / handover watermark | truth | `engine.dk.Docket`, `oc_desk`, `oc_inbox_agent`, `oc_room`, `Keeper` |

## 5. What the slices select

- **`opc-data-map` (23 entry points):** `engine.store.Store`, `Meta.step`, `oc_registry.read_registry`,
  `oc_launch.bind_row`, the host's `Store.put` and `Store.agy_put`, `oc_history.write_session`,
  `usage_db_turns.ingest_turns`, `usage_db_sources.classify_sessions`, `oc_posture.outside_lane`,
  `oc_view_usage.run_usage`, `ProgramCards`, `oc_seal_ledger.append`, `MemoryWriter` (`scripts/memory/gitwriter.py`),
  `oc_export.Exporter`, `engine.seats.queue.admit`, `oc_inbox_agent.log_event`, `oc_doorbell.arm`,
  `oc_strands.sweep`, `SessionPins` (`scripts/oc_pins.py`), `ItemStars` (`transcription-pane/item_stars.py`),
  `RoundReads` (`transcription-pane/round_reads.py`), and `SessionNames` (`transcription-pane/claude_launch.py`).
- **`opc-data-questions` (31 entry points):** `engine.room.Room`, `rules.acting_conductor`, `rules.conductor_now`,
  `rules.current_conductor`, `oc_common.current_conductor`, `engine.seats.address.resolve` and `deliver`,
  `Switchboard._resolve`, `oc_steer.resolve_conductor`, `oc_ask.resolve`, `oc_seat.conductor_of` and
  `start_conductor_fork`, `oc_manager_fork.start_conductor`, `oc_engage.conductor_card`, `oc_view_now.window_inventory`
  and `program_sessions`, `oc_running.collect_running`, `oc_claude_view.conversation`, `oc_freeze.live_sessions`,
  `oc_sessions.programs_from_meta`, `oc_standing.read_session`, `ClaudeList._fill`, `oc_steer.claude_queue`,
  `agy_queue` and `run_opencode`, `Door._settle`, `Keeper._settle`, `oc_strands.held_notices`.
- **`opc-mail` (W2-A additive mailbox):** `Mail`, `Mail.send`/`step`/`withdraw`/`answer`/`resolve`/`resolve_handover`/`settle`,
  `MailWorker` (`take`/`deliver`/`look`), `Strand` (`record_losses_and_notify`), `oc_mail_worker.main`,
  `Door.send_prepared`, `OpenCodeAdapter.send_prepared`/`look`, `AgyAdapter.send_prepared`, `Keeper`, `Room`,
  and `oc_room.main`.
- **`opc-decisions` (W3-A Decisions):** `engine.dk.Docket` (`open`/`answer`/`applied`/`effective`/`instruction_valid`/
  `close`/`close_for_seal`/`step`/`backfill_cohort`), `Room.decisions`/`decision`/`cards`/`program`, `oc_room`
  (`decisions`/`decision`/`cards`/`decide`), `Desk.create_run`/`commit_ruling`/`record_fate`, `oc_inbox_agent.admit`/
  `hold`, `engine.seats.batch._as_offered`, `Keeper.run_pass`, `oc_engage.owed_question`/`build_card`, and
  `MailWorker` instruction validity.
