# Program lifecycle, CLI writers, Room/App stateless program projection, and archiving

**Beacon tags:** `opc-programs`, `opc-room-api`, `opc-pane`.
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`), [cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [archive](opc-archive.md) (`opc-archive`), [App surface](opc-app-surface.md) (`opc-app-surface`), [Manager](opc-manager.md) (`opc-manager`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/state/{schema,programs}.py` v6, `scripts/engine/prog/{schema,store,cards,reports,boom}.py`, `scripts/engine/operations/{schema,store}.py`, `scripts/oc_{launch,quick,card,pause,seal,promote,archive,archive_daily,archive_sealed,room,managers,standing}.py`, and stateless App `opc-programs` adapters `transcription-pane/{app_room_hub,opencode_programs,pane_program_cards,pane_room,universe}.py`). Seam `pending final changed-dependency check`: `App consumer [ap:SSQI4H]` (`transcription-pane/app_metadata.py` and browser callers). §1a and the §3 birth row describe the launch order at `243b84163` (`oc_launch.py`, `claude_headless/{host,antigravity}.py`, `engine/state/sessions.py`).

Managed program state has **one** database ground truth (`engine.sqlite3`: core `state` v12 `programs`, `prog` schemas, and `operations` v1) and **one** read path (`Room`). Every CLI lifecycle act writes its owned table inside a single attested `Store.write(...)` transaction; on the Manager App side (`transcription-pane/`), all former followers, RAM snapshots, `SnapshotBuilder`, and `SealQueue` are deleted — every request opens one short serialized read-only `Room` via `app_room_hub.open_room()`.

## 1. Program lifecycle writers, core/feature tables, and `Room`

```mermaid
flowchart LR
    subgraph CLI["Attested CLI Program Lifecycle Writers (scripts/oc_*.py · I-3)"]
        BIRTH["oc_launch.py (--birth / --seeded / --resume)<br/>oc_quick.py (--full | quick)<br/>native Conductor start, then programs.birth + Conductor sessions.seat(case 3, M1) in 1 tx<br/>(order and the Claude/Neon start: §1a)"]
        STOP["oc_card.py (stop verb I-7 · card prose · Owed)<br/>sessions.stop() -> oc_seal.finish() or I-8 stops"]
        MUT["oc_pause.py (set_pause) · oc_promote.py (quick->full)<br/>oc_seal.py (single-door seal + X6/X7 + oc_seal.finish)<br/>oc_standing.py (holder · hand-over · recover · stop · wait-on · check-in)"]
        ARCH["oc_archive_daily.py (job:oc-archive-daily)<br/>oc_archive_sealed.py (verified NEXUS export + delete receipt)<br/>oc_archive.py (read-only measurement/census)"]
        ROOMCLI["oc_room.py (Room CLI)<br/>program · programs · session(s) · seat · policy · close<br/>pause · unpause · seal · reopen · program-meta · session-meta · mail · send<br/>withdraw · answer · allocator · marks/notes/views · boom<br/>record · rulings · cards · card · owed · fork · reports · relay · cutover"]
    end

    subgraph STORE["engine.sqlite3 Single Store (current state declaration)"]
        ST[("state (v12 · 22 programs cols)<br/>programs · sessions · messages · cutover<br/>(+ export_opt_out; parked_reason / parked_generation / parked_at / idle_at;<br/>logical-open indexes; daily-counted open arm active; floors 12/12)")]
        PRG[("prog (4 schemas)<br/>prog_records (v3, 7 EXTENDED_KINDS)<br/>prog_cards · prog_owed · prog_owed_owners (v2)<br/>prog_reports · prog_report_{briefs,links} (v1)<br/>prog_boom_* (v3, breaking floors 3/3)")]
        OPS[("operations (v1 · 9 tables)<br/>program_waits (Dan waits on) · standing_stand_downs<br/>archive_targets · program_archives · backup_deadlines<br/>delete_guard_mode · halt_recovery_sessions<br/>opencode_restart_{runs,requests}")]
    end

    subgraph READ["One Read Path (I-4) & Read-Only Operational Views"]
        ROOM["scripts/engine/room.py · Room<br/>bounded keyset-paged reads · zero side tables"]
        MGRS["scripts/oc_managers.py (oc.sh managers)<br/>Room.seat · session · deadline · standing_stand_down<br/>program_waits · open_sessions · program views"]
    end

    BIRTH --> ST
    STOP --> ST & PRG
    MUT --> ST & OPS
    ARCH --> OPS
    ROOMCLI --> ST & PRG & ROOM
    ST & PRG & OPS --> ROOM --> MGRS
```

### 1a. Conductor birth and `--seeded` seating: the current order

`oc_launch.birth_program` (called by `oc.sh quick` on every route and `--full`, and by `oc.sh launch --birth`) starts the native Conductor **before** it writes the program row. OpenCode's native create writes no managed row, so the later transaction births the program and then starts and seats the session. Claude's `Host.launch` and Neon's `Runtime.launch` instead commit `sessions.start` in the host's own transaction during the native start; `sessions.start` reads the program row (lifecycle and `excluded_families`), which a birth has not written yet. A Claude or Neon Conductor birth therefore refuses `no_program` there and never reaches the birth transaction. `launch_seeded` seats a program whose row already exists, so every engine completes on that path.

```mermaid
flowchart TB
    Q["oc_quick._run_quick (quick routes | --full)<br/>checks · create_home: Workflowy root + job"]
    LB["oc_launch.main --birth"]
    BP["oc_launch.birth_program<br/>X11 pre-admission · Room.program pre-read (already_exists)<br/>compose session title and ignition"]
    LS["oc_launch.launch_seeded (--seeded)<br/>Room.program_kind == kind · lifecycle open<br/>exclusions recorded · X11 admission"]
    NS["_start_conductor_no_input: native start, no input"]
    OC["OpenCode: oc_client.oc_create_session<br/>native session only · no sessions row"]
    HS["Claude Host.launch · Neon Runtime.launch<br/>own Store.write(start_write_modules()):<br/>sessions.start(core_row.program = P)"]
    PR{"sessions.start reads programs row P<br/>(lifecycle · excluded_families)"}
    NP["refuse no_program: program P has no row<br/>host SendBusy -> SeatError · no session row · no seat"]
    PP["_build_protected_proof<br/>(host reply on Claude/Neon · requested_model on OpenCode)"]
    TX["one Store.write(birth_write_modules()):<br/>birth only: seed_program_birth -> programs.birth<br/>OpenCode only: sessions.start<br/>sessions.seat(case 3, expect_holder None, M1 birth:P:S or seeded:P:S)<br/>queue_act when given"]
    CU["refusal in proof or tx -> _close_unseated_session<br/>(row_committed = engine is not OpenCode)"]
    DW["oc_seat.await_first_input_delivery (unless --no-wait)"]

    Q --> BP
    LB --> BP
    BP --> NS
    LS --> NS
    NS --> OC --> PP
    NS --> HS --> PR
    PR -- "row present (seeded)" --> PP
    PR -- "row absent (birth: written only later in TX)" --> NP
    PP --> TX --> DW
    PP -. refusal .-> CU
    TX -. refusal .-> CU
```

## 2. Stateless Manager App `opc-programs` projection (`transcription-pane/`)

```mermaid
flowchart TB
    REQ["Manager App (:9911) HTTP request<br/>(no follower thread · no RAM snapshot · no SealQueue)"]
    HUB["transcription-pane/app_room_hub.py<br/>open_room(): short Store.reader(raise_on_stale=True) under pane_room.SQLITE_READ_LOCK<br/>engine_status(): live systemctl show oc-engine (never stored)<br/>failure -> RoomUnavailableError / StaleBuildError / EngineStatusError"]
    PR["transcription-pane/pane_room.py<br/>SerializedConnection · SerializedCursor<br/>bounded keyset drains: drain_programs · drain_socket · drain_marks · drain_program_sessions<br/>(raises RoomDrainError on failed page or repeated cursor)"]
    PC["transcription-pane/pane_program_cards.py<br/>seal_block(room) · snapshot(room) · program_card(room, core) · progress(room, cores)<br/>delegates card reads/projection to ProgramCards.load on caller's borrowed request_room Room<br/>(snapshot/program_card pass verified row|None; progress omits program -> _UNSET PK lookup;<br/>full Owed + 10 visible Reports with earlier count &amp; briefs; StateRefused/ValueError -> CardReadError)"]
    UNI["transcription-pane/universe.py<br/>project(room, view, now_ms, claude_rows, opencode_rows)<br/>membership(room) & sealed_cores(room) per request (zero backend/Workflowy reads)"]
    OCP["transcription-pane/opencode_programs.py<br/>OpenCodePrograms: membership from Room open OpenCode IDs,<br/>display facts from live GET /api/session, glances from opencode_records.read_conversation<br/>(zero cache; raises Unavailable on error)"]

    REQ --> HUB --> PR
    HUB --> PC & UNI & OCP
    PR --> PC & UNI
```

## 3. Key invariants verified on `2a578068a`

| Boundary | Authoritative module(s) | Post-D2 invariant |
|---|---|---|
| Program birth & quick birth | `oc_launch.py`, `oc_quick.py`, `engine/state/programs.py` | After the native Conductor start, `programs.birth` + [OpenCode `sessions.start`] + Conductor `sessions.seat(case 3, M1)` commit in one `Store.write(birth_write_modules())` tx; M1 confirmed via `oc_seat.await_first_input_delivery`. This holds for OpenCode Conductors only: Claude and Neon hosts commit `sessions.start` in their own transaction during the native start, it reads the not-yet-written program row, and the birth refuses `no_program` (§1a). `--seeded` seating finds its row and completes on every engine. |
| Seal & pause & promote | `oc_seal.py`, `oc_pause.py`, `oc_promote.py` | Single-door `oc_seal.seal` commits lifecycle + `X6`/`X7` in one tx then runs `oc_seal.finish`; `oc_pause` writes `programs(paused_until, pause_why, pause_ref)` with non-fatal card sync. |
| Archiving | `oc_archive_daily.py`, `oc_archive_sealed.py`, `engine/operations/store.py` | Writes `archive_targets` / `program_archives`; refuses open programs or programs with any `close_requested_at IS NULL` session or active `keep` mark; verifies NEXUS export before delete. |
| Standing seats & waits | `oc_standing.py` (6 kept verbs), `oc_managers.py` | `holder`, `hand-over`, `recover`, `stop`, `wait-on` (`operations.program_waits`), `check-in`; `oc.sh managers` reads Room directly. |
| App projection | `app_room_hub.py`, `pane_program_cards.py`, `opencode_programs.py`, `universe.py`, `pane_room.py` | Stateless per-request `Store.reader` reads; retired `SnapshotBuilder`, `SealQueue`, `SealScan`, and RAM followers are gone. |
