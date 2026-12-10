# The Engine Room's data today: every store by entity, and where tools ask about sessions, programs and messages

**Beacon tags:** `opc-data-map` (the entry points that write or read each store's truth, by entity) and
`opc-data-questions` (the call sites that answer *which session is this program's*, *is it alive*, *what is still
undelivered* and *is this card open*). Neighbouring diagrams keep their own depth: [stores and retention](opc-stores.md)
(`opc-stores`), [Program Core](opc-program-core.md) (`opc-program-core`), [addressing](opc-addressing.md)
(`opc-addressing`), [host store](opc-host-store.md), [Neon host](opc-neon-host.md), [Desk rulings](opc-desk-rulings.md).

**Drawn from:** `origin/main` at `d33ffaa5` (2026-12-07), with live read-only checks of every database named here the
same day, with the joined W1-G close/release authority delta shown below (R1 engine ledger, R2 host, Syncer and App
actuators). The other inventory paths retain their recorded baseline; joined publication and resident activation are
separate. Row counts, sizes and growth live in the program's inventory ([ap:8J9OSE]), not here.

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
        DESK["Desk seat + oc_desk<br/>(MemoryWriter)"]
        HIST["oc_history.capture (15 min)"]
        UDB["oc_usage_db.build (15 min)<br/>usage_db_quota.sample (5 min)"]
        APP["Manager App :9911<br/>(marks, notes, stars, seal queue)"]
        WFD["NEXUS daemon<br/>(every Workflowy write)"]
        EXP["oc_export (1 min)"]
        STRW["oc_strands.sweep<br/>(oc-strands.timer, 2 min)"]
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
        HELD[["held oc.sh steer --queue: process memory only<br/>(Claude/Neon); OpenCode: its server's own queue"]]
        INBOX[("engine.sqlite3 seats_items, seats_batches (7 days)<br/>+ inbox-agent/log.jsonl (permanent)")]
        DOOR[("engine.sqlite3 engine_once, seats_deliveries")]
        SB[("engine.sqlite3 sb_watches, sb_digest, sb_actions, sb_commitments")]
        FILES[("asks/*.json · doorbells/*.json ·<br/>desk-wakes/*.sh + systemd user timers")]
        STR[("strands/ledger.json + last.json: OpenCode shell-loss<br/>wakes, saved before send, reconciled by message id<br/>(a specialized durable outbox)")]
        RCPT[("host.sqlite3 receipts / agy_records kind=receipt ·<br/>opencode.db session_message")]
    end

    subgraph DSK["Desk rulings and cards"]
        RUL[("nexus-data memory/rulings/**/DR-*.md (truth;<br/>open/closed lives in each file)")]
        RCACHE[("~/.cache memory/desk-rulings.sqlite3 (cache)")]
        RUNS[("memory/desk/runs/DK-*/run.json")]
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

    subgraph USG["Usage"]
        LED[("usage.sqlite calls, quota_readings, refusals<br/>(truth once native sessions are trimmed)")]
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
    HELD --> RCPT
    DOOR --> RCPT
    STRW --> STR
    STR -->|"wake by exact message id"| NAT

    ROOT -.->|"registry rows"| MPROG
    HOSTDB -.->|"HostClaude / HostAntigravity feeds"| META
    NAT -.->|"ServerOpenCode feed"| META
    META -.->|"read-only Room / Store.reader (pane_room.py)"| APP
    MPROG -.->|"read-only Room / engine.meta.index (pane_room.py; zero meta_* SQL)"| APP
    RUL -.-> RCACHE
    RUL -.-> IDX
    HISTDB -.-> IDX
```

## 2. Program and session: the copies, and who answers "which session is live"

The stored copies of a session's program barely disagree: on 2026-12-07 Meta matched the host cards and History on
every shared session, and `usage.sqlite` differed on 5 (OpenCode sessions Meta assigns to one program that the
ledger files as `unattributed:openai-tap`). `usage.sqlite` stays outside `engine.sqlite3` (§3.7, F23), and its
other values where Meta has none are accounting units (`lane:`, `job:`, `session:`, `manager:`, `unattributed:`), not
programs; `usage_db_sources`, `oc_view_usage`, and `oc_posture` attribute non-program sessions from their birth-stamped
`accounting_owner` (inheriting a parent's program or stamped lane for helpers/subagents) with display names from
`config/session_kinds.toml` and `config/standing_roles.toml` while pre-cutover rows remain unchanged, and test-host
Claude runs isolate their transcripts outside `~/.claude/projects/`. The failures sit in the readers: three answers to "the current Conductor", several readers that
judge liveness from two backends, and a queued send bound to one instance.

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

    subgraph ANS["Answers to 'which session is this program's Conductor, and is it alive'"]
        A1["rules.acting_conductor / conductor_now<br/>(Meta; three runtimes)"]
        A2["rules.current_conductor<br/>(registry; liveness by cc- or else OpenCode)"]
        A3["oc_common.current_conductor<br/>(registry; agy- by host record existence)"]
    end
    MS --> A1
    REG --> A2
    REG --> A3

    subgraph RD["Readers"]
        STEER["oc_steer.resolve_conductor -> run_agy / run_claude / run_opencode"]
        ASK["oc_ask.resolve (raw ids verbatim; socket rows; then A3)"]
        ENG["oc_engage.conductor_card -> live_status<br/>(re-judges A1's answer over a two-backend window)"]
        VIEW["oc_view_now.window_inventory / program_sessions,<br/>oc_running.collect_running (no Neon source)"]
        PEEK["oc_claude_view.conversation (peek, search:<br/>non-cc- read as OpenCode)"]
        PANE["App readers via pane_room.py (read-only Room / Store.reader):<br/>ClaudeList, OpenCodePrograms, SnapshotBuilder/_EnginePauseCache,<br/>view_writer, ClaudeGlance &amp; /api/claude/turns fallbacks<br/>(all three runtimes including non-Manager Neon; zero meta_* SQL)"]
        FRZ["oc_freeze.live_sessions (hosts directly, not Meta)"]
        FORK["launch and fork currency: oc_seat.conductor_of,<br/>start_conductor_fork, oc_manager_fork.start_conductor"]
        SNAP["oc_sessions.programs_from_meta (snapshot)"]
    end
    A1 --> STEER
    A1 --> ENG
    A3 --> ASK
    A3 --> FORK
    MS --> SNAP
    OCMD -.->|"read directly"| VIEW
    CCREC -.->|"read directly"| VIEW
    CCREC -.-> PEEK
    OCMD -.-> PEEK
    MS -.->|"read-only Room / engine.meta.index"| PANE
    CCREC -.->|"card/1 &amp; native enrichment"| PANE
    AGYREC -.->|"card/1 &amp; native enrichment"| PANE
    CCREC -.-> FRZ
    AGYREC -.-> FRZ
    OCMD -.-> FRZ
```

## 3. Where a message waits until it is delivered

```mermaid
flowchart LR
    SEND["oc.sh steer --queue<br/>(the Desk always queues: oc_desk.steer_argv)"] --> RES["oc_steer.resolve_conductor<br/>ONCE, at send time"]
    RES -->|"cc- / agy-"| HQ[["claude_queue / agy_queue: the message<br/>in this process's memory; polls that one session<br/>every 3 s up to --max (3000 s)"]]
    RES -->|"ses_"| OQ[["OpenCode server queue for that ses_ id<br/>(delivery=queue)"]]
    HQ -->|"session ends (owner gone)"| REF["REFUSED while waiting: nothing sent<br/>(a Manager route resumes the old session)"]
    HQ -->|"turn ends"| RC[("host receipts / agy_records receipt")]
    DSEND["Door.send (engine: inbox batches, rulings relays,<br/>watches, standing-role deliveries)"] --> ONCE[("engine_once + seats_deliveries")]
    ONCE -->|"admitted, not yet consumed when settled"| PEND["outcome = 'pending' (not NULL): never rewritten;<br/>Keeper._settle selects only NULL; Door.receipt re-reads<br/>on demand without storing; pruned after 7 days"]
    NOTE["oc.sh steer --note"] --> DIG[("sb_digest: untaken until the next send<br/>to that program's Conductor")]
    WAKE["Desk one-shot wake (hand-made)"] --> TIMER[("desk-wakes/*.sh + systemd user timer:<br/>a fixed [ap:PROG] in a script; no code owns it")]
    ASKQ["oc.sh ask"] --> ASKS[("asks/MID.json (answered or not)")]
    DRUL["oc_desk.cmd_rule"] --> STATE[("ruling file sent.state from send_state:<br/>'queued' if the word appears in the output")]
    SWEEP["oc_strands.sweep (2 min)"] --> SLED[("strands/ledger.json: wake saved before send,<br/>reconciled and retried by its exact message id")]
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
| Programs | `engine/engine.sqlite3` `meta_programs`, `meta_tenures`, `meta_legs`, `meta_sessions`, `meta_cursors` | one program / registry row / socket leg / session | rebuildable projection (Manager App readers access via read-only `Room` / `Store.reader` in `pane_room.py`, zero direct `meta_*` SQL in `pane_program_cards.py`) | `Meta.step` |
| Policy | `engine.sqlite3` `alloc_program_policy`, `alloc_look_state` | one program policy / global or program look | truth after explicit legacy cutover | `Allocator` only; Room reads without migration |
| Optimizer | `optimizer/programs/<CORE>.json` `wallclock-state/2` | clock start/done, assessed work snapshot, skip, releases and bounded Tower history | local cadence state, never work identity | `oc_optimizer.mutate_state`, per-program flock and pass-session CAS |
| Programs | `ManagerLibrary/app-marks/program-cards/<CORE>.json`, `program-seals.jsonl`, `seal-queue.json` | one card copy / seal line / App seal job | copy; truth for local-only card fields and the App queue | `ProgramCards`, `oc_seal_ledger.append`, App |
| Records | `engine.sqlite3` `meta_records`, `meta_retypes` | one anchor point's record kind / one retype | truth | `engine/meta/records.py` |
| Records | `ManagerLibrary/workflowy/state/activity-YYYY-MM.jsonl`, `freeze-register.jsonl`; `ManagerLibrary/workflowy/*.json` | one daemon write / freeze event / archived subtree | truth | NEXUS daemon |
| Messages | `engine.sqlite3` `seats_items`, `seats_batches`, `seats_deliveries`, `engine_once`, `sb_watches`, `sb_digest`, `sb_actions`, `sb_commitments` | one inbox item / batch / standing delivery / once-only send / watch / note / action / commitment | truth (7- to 30-day retention) | keeper, `oc_inbox_agent`, `oc_steer` |
| Messages | `inbox-agent/log.jsonl`; `asks/<mid>.json`; `doorbells/<sid>.json`; `desk-wakes/` + `~/.config/systemd/user/desk-wake-*` | one inbox event / ask / shell-wait claim / deferred wake | truth (files) | `oc_inbox_agent.log_event`, `oc_ask`, `oc_doorbell.arm`, by hand |
| Messages | process memory of `oc_steer.py --queue` | one held send | nowhere on disk | `claude_queue`, `agy_queue` |
| Messages | `~/.local/state/opencode-companion/strands/ledger.json`, `last.json`, `ledger.lock` | one lost OpenCode shell (`entries`) / one wake message saved before it is sent, reconciled by exact message id (`wakes`) / the latest sweep | truth (a specialized outbox) | `oc_strands.sweep` (`oc-strands.timer`); read by `Ledger.load` (from `sweep`) and `render`, and `status` for `last.json`; `held_notices` feeds the sweep from `opencode.db` `session_inbox`, not from the ledger |
| Memory | `~/.cache/opencode-companion/memory/vectors/` | one level's packed vector matrix, chunk-id array and generation manifest | derived (rebuilt during a search when stale) | `memory/vectors.build_matrix` |
| Sessions | `~/.local/share/opencode/{shell,tool-output,snapshot,log}/` | shell outputs / retained tool outputs / snapshots / service log | truth (native) | OpenCode service; `plugins/tool-output-stub.ts` |
| Source | `/var/lib/opencode-companion/runtime/` (commit trees, `blobs/`, `.published-source.json`) | one published commit of a repository | derived from published Git | `published_source.SourceStore.materialize`; read by launchers and resident services |
| Accounts | `~/.config/opencode-companion/{claude-accounts,chatgpt-accounts,subscriptions}.json`, `state/claude-account.json` | account identities, credential references, the selected Claude account | truth | account commands |
| Manager | `<repo>/scripts/.oc_config.json` | the acting Manager session pointer | truth, kept in step with the newest Manager-Session Dock | `oc_common.save_config`, `verify_manager_session` |
| Programs | `nexus-data/.git/nexus-export/{state.json,writer.lock,render/}` | the exporter's journal cursor and watched units / shared writer lock / render staging | truth (local, not in Git history) | `oc_export.Exporter`, `oc_export_git.Repo` |
| Operations | `~/.local/state/opencode-companion/upgrade-watch/` | latest upgrade check, history, per-version reports | truth (operational) | `oc_upgrade_watch.check` (weekly timer) |
| Desk | `nexus-data/memory/rulings/YYYY/MM/DD/DR-*.md`; `~/.cache/opencode-companion/memory/desk-rulings.sqlite3`; `memory/desk/runs/DK-*/` | one ruling / its cached row / one Desk run | truth / cache / truth for the run | `MemoryWriter`, `oc_desk` |
| Marks | `ManagerLibrary/app-marks/*.json`, `round-reads/`, `item-favorites/` | one star, pin, note, name, view, tag or read mark | truth | Manager App |
| Memory | `~/.cache/opencode-companion/memory/index.sqlite3`; `nexus-data/memory/claims/` | one indexed document, chunk, vector, edge / one claim | derived / truth | `oc.sh mem ingest`, claim writer |
| Seats | `engine.sqlite3` `seats_tenures`, `seats_duties`, `seats_coverage`, `seats_waits` | one standing-role tenure / duty / coverage / waited-on mark | truth | `engine/seats/*`, `oc_managers.adopt_primary` |
| Usage | `usage.sqlite` `calls`, `quota_readings`, `refusals`, `prices` | one model call / meter reading / refusal / rate | truth for readings and old calls | usage timers |
| Program designs | `docket_*` tables | none: the Docket ([ap:T10QLX]) is designed, not built | — | — |

## 5. What the slices select

- `opc-data-questions`: `rules.acting_conductor`, `rules.conductor_now`, `rules.current_conductor`,
  `oc_common.current_conductor`, `oc_steer.resolve_conductor`, `agy_queue`, `claude_queue`, `run_opencode`,
  `oc_ask.resolve`, `engine.seats.address.resolve` and `deliver`, `Switchboard._resolve`, `oc_engage.live_status` and
  `conductor_card`, `oc_view_now.window_inventory` and `program_sessions`, `oc_running.collect_running`,
  `oc_claude_view.conversation`, `oc_freeze.live_sessions`, `Door._settle`, `Keeper._settle`, `oc_desk.steer_argv`,
  `send_state` and `read_rulings`, the App's `ClaudeList._fill`, `oc_strands.held_notices`,
  `oc_sessions.programs_from_meta`, `oc_standing.read_session`, `oc_seat.conductor_of` and `start_conductor_fork`,
  and `oc_manager_fork.start_conductor`.
- `opc-data-map`: `Meta.step`, `oc_registry.read_registry`, `oc_launch.bind_row`, the host's `Store.put` and
  `Store.agy_put`, `oc_history.write_session`, `usage_db_turns.ingest_turns`, `ProgramCards`, `oc_seal_ledger.append`,
  `MemoryWriter`, `engine.seats.queue.admit`, `oc_inbox_agent.log_event`, `oc_doorbell.arm`, `SessionPins`,
  `oc_strands.sweep`, and the App's `ItemStars`, `RoundReads` and `SessionNames`.
