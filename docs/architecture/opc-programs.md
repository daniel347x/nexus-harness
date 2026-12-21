# Program lifecycle, CLI writers, Room/App stateless program projection, and archiving

**Beacon tags:** `opc-programs`, `opc-room-api`, `opc-pane`.
**Related diagrams:** [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`), [cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [archive](opc-archive.md) (`opc-archive`), [App surface](opc-app-surface.md) (`opc-app-surface`), [Manager](opc-manager.md) (`opc-manager`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/state/{schema,programs}.py` v6, `scripts/engine/prog/{schema,store,cards,reports,boom}.py`, `scripts/engine/operations/{schema,store}.py`, `scripts/oc_{launch,quick,card,pause,seal,promote,archive,archive_daily,archive_sealed,room,managers,standing}.py`, and stateless App `opc-programs` adapters `transcription-pane/{app_room_hub,opencode_programs,pane_program_cards,pane_room,universe}.py`). Seam `pending final changed-dependency check`: `App consumer [ap:SSQI4H]` (`transcription-pane/app_metadata.py` and browser callers). §1a and the §3 birth row describe birth-first launch and shared first seating, replacing the committed current-order baseline `35e5274ba` / `36659447d` in place. Lifecycle schema and reader labels updated in place for `[ap:40QKKD]` rev 5 (`state` v16, floors 16/16, `Room.running_sessions`, `X7`/`X22`).

Managed program state has **one** database ground truth (`engine.sqlite3`: core `state` v16 `programs`, `prog` schemas, and `operations` v1) and **one** read path (`Room`). Each core lifecycle act writes its owned table inside an attested `Store.write(...)` transaction; program birth and first seating are two acts (§1a). On the Manager App side (`transcription-pane/`), all former followers, RAM snapshots, `SnapshotBuilder`, and `SealQueue` are deleted. The V1 and V2 hot request doors open one short read-only `Room` via `app_room_hub.open_room()`, using the existing per-operation serialized SQLite connection. Native/file/provider work holds no request-wide SQL lock. Other direct App openers are unchanged; this is not a claim of universal opener convergence.

## 1. Program lifecycle writers, core/feature tables, and `Room`

```mermaid
flowchart LR
    subgraph CLI["Attested CLI Program Lifecycle Writers (scripts/oc_*.py · I-3)"]
        BIRTH["oc_launch.py (--birth / --seeded / --resume)<br/>oc_quick.py (--full | quick)<br/>programs.birth (own tx) -> native start -> [OpenCode sessions.start +] sessions.seat(case 3, M1) in 1 tx<br/>first seating shared with --seeded (§1a); --resume uses case 2"]
        STOP["oc_card.py (stop verb I-7 · card prose · Owed)<br/>sessions.stop() -> oc_seal.finish() or I-8 stops"]
        MUT["oc_pause.py (set_pause) · oc_promote.py (quick->full)<br/>oc_seal.py (single-door seal + X7/X22 + oc_seal.finish)<br/>oc_standing.py (holder · hand-over · recover · stop · wait-on · check-in)"]
        ARCH["oc_archive_daily.py (job:oc-archive-daily)<br/>oc_archive_sealed.py (verified NEXUS export + delete receipt)<br/>oc_archive.py (read-only measurement/census)"]
        ROOMCLI["oc_room.py (Room CLI)<br/>program · programs · session(s) · seat · policy · close<br/>pause · unpause · seal · reopen · program-meta · session-meta · mail · send<br/>withdraw · answer · allocator · marks/notes/views · boom<br/>record · rulings · cards · card · owed · fork · reports · relay · cutover"]
    end

    subgraph STORE["engine.sqlite3 Single Store (current state declaration)"]
        ST[("state (v16 · 22 programs cols)<br/>programs · sessions · messages · cutover<br/>(+ export_opt_out; live_state / last_activity_at / stop_act_generation; six retired park/close columns cleared NULL;<br/>running partial indexes; stopped activity/undrained &amp; program live-state indexes; messages admits away, session_deleted, deleted; floors 16/16)")]
        PRG[("prog (4 schemas)<br/>prog_records (v3, 7 EXTENDED_KINDS)<br/>prog_cards · prog_owed · prog_owed_owners (v2)<br/>prog_reports · prog_report_{briefs,links} (v1)<br/>prog_boom_* (v3, breaking floors 3/3)")]
        OPS[("operations (v1 · 9 tables)<br/>program_waits (Dan waits on) · standing_stand_downs<br/>archive_targets · program_archives · backup_deadlines<br/>delete_guard_mode · halt_recovery_sessions<br/>opencode_restart_{runs,requests}")]
    end

    subgraph READ["One Read Path (I-4) & Read-Only Operational Views"]
        ROOM["scripts/engine/room.py · Room<br/>bounded keyset-paged reads · zero side tables"]
        MGRS["scripts/oc_managers.py (oc.sh managers)<br/>Room.seat · session · deadline · standing_stand_down<br/>program_waits · running_sessions · program views"]
    end

    BIRTH --> ST
    STOP --> ST & PRG
    MUT --> ST & OPS
    ARCH --> OPS
    ROOMCLI --> ST & PRG & ROOM
    ST & PRG & OPS --> ROOM --> MGRS
```

### 1a. Conductor birth and `--seeded` seating: birth first, root before Conductor, then shared seating

`oc_launch.birth_program` (called by `oc.sh quick` on `--route scouted` and `--full` after `create_home` and acknowledged `write_root`, and by `oc.sh launch --birth`) commits `programs.birth` in its own state transaction after pre-effect admission and **before any Conductor start**. On `oc.sh quick --route fresh|fork`, after pre-effect worker and Conductor admission and `create_home`, `oc_quick._run_quick` commits `seed_program_birth`, dispatches the initial worker first (`oc_seat.dispatch_two_tx`), writes and acknowledges the Workflowy root note once with `worker_res["session"]` and `state: "running"` (`write_root`), and seats the Conductor through `oc_launch.launch_seeded(..., engine=conductor_backend)`. The transactional duplicate refusal is the only duplicate guard. Both `birth_program` and `launch_seeded` share `_seat_first_conductor`: native start without input → protected proof → one transaction of [OpenCode `sessions.start` +] `sessions.seat(case 3, M1)` and optional `queue_act`. Claude's `Host.launch` and Neon's `Runtime.launch` commit their own `sessions.start` during the native start; on both doors, its program-row read now finds the committed row.

The shared helper returns committed session, seat number and M1 facts; it raises only before the seat transaction commits. Each caller then watches M1 delivery unless `--no-wait`. Only `birth_program` extends a helper `SeatError` with the fact that this launch birthed the program and seated no Conductor, preserving error metadata and leaving the current holder to Room. Raw exceptions and post-commit delivery errors pass unchanged. A born unseated program is durable: with no holder, `--seeded` seats it; an explicit `oc.sh room seal` ends it. There is no automatic retry or recovery phase.

```mermaid
flowchart TB
    QS["oc_quick._run_quick (scouted | --full)<br/>checks · create_home · write_root (once, acknowledged)"]
    QW["oc_quick._run_quick (fresh | fork)<br/>checks + Conductor X11 · create_home · seed_program_birth<br/>-> worker dispatch_two_tx -> write_root (once: worker_sid + running)"]
    LB["oc_launch.main --birth"]
    BP["oc_launch.birth_program<br/>pre-effect checks · shared X11 admission"]
    BT["own Store.write(state):<br/>seed_program_birth -> programs.birth<br/>caller attestation · transactional duplicate refusal"]
    LS["oc_launch.launch_seeded (--seeded | fresh/fork Conductor)<br/>Room.program_kind == kind · lifecycle open<br/>exclusions recorded · shared X11 admission · optional engine"]
    subgraph FIRST["_seat_first_conductor: program row already exists"]
        NS["_start_conductor_no_input: native start, no input"]
        OC["OpenCode: oc_client.oc_create_session<br/>native session only · no sessions row"]
        HS["Claude Host.launch · Neon Runtime.launch<br/>own Store.write(start_write_modules()):<br/>sessions.start(core_row.program = P)<br/>reads existing row P: lifecycle · excluded_families"]
        PP["_build_protected_proof<br/>(host reply on Claude/Neon · requested_model on OpenCode)"]
        TX["one Store.write(birth_write_modules()):<br/>OpenCode only: sessions.start<br/>sessions.seat(case 3, expect_holder None, M1 birth:P:S or seeded:P:S)<br/>queue_act when given"]
        CU["failure in proof or tx -> _close_unseated_session<br/>(row_committed = engine is not OpenCode)<br/>StateRefused -> SeatError; raw exceptions unchanged"]
        FACTS["return session · seat_number · seat_input<br/>seat transaction committed"]
    end
    DW["caller: oc_seat.await_first_input_delivery<br/>(unless --no-wait), then payload"]

    QS --> BP
    QW --> LS
    LB --> BP
    BP --> BT --> NS
    LS --> NS
    NS --> OC --> PP
    NS --> HS --> PP
    PP --> TX --> FACTS --> DW
    PP -. refusal .-> CU
    TX -. refusal .-> CU
```

## 2. Stateless Manager App `opc-programs` projection (`transcription-pane/`)

The shared V2 Programs pane (desktop, `/m` and `/v2/`) requests
`GET /api/v2/programs?view=24h` by default. The other views are `1h`, `6h`, `7d`, `all`,
`starred`, `pinned` and `bookmarked`. Window views retain every program with a recorded
running session; mark views select only that mark, independently of time. Room.programs
selects membership through the existing running, stopped-activity and active-mark indexes,
then batches `MAX(sessions.last_activity_at)` and running membership for each returned
page of at most 500 programs via the program index. Only selected programs' running session
bodies (plus freestanding rows) are projected. Stopped history bodies remain on demand.
The server orders running programs first and each group by newest session activity; missing
activity stays unknown, never replaced by birth, stance or context timestamps.
The browser displays “Last active” with a UTC hover and keeps that order without sorting.
Opening, refresh, filter changes and relevant actions read again; Programs installs no polling
timer. This V2 path does not call the older V1 `universe.project` session display projection.

The older V1 membership projection selects only program/session star and showcase subjects.
Its seal readers ask Room for sealed programs; its card snapshot merges starred programs with
the complete sealed inventory instead of projecting unstarred open program bodies. An exact
card checks its exact program star subject. History names and pins use their actual subject
namespaces, and the Boom bridge no longer requests run history that its reply discards.
The sessions CLI omits the general program inventory for explicit handles; otherwise it unions
open Room programs with its already known native groups. History reads its own labelled map,
then joins exact Room metadata only for listed or actually added program identities, without
a second Anchor Point length rule. A History-map-only caller performs no program inventory read.

```mermaid
flowchart TB
    REQ["Manager App (:9911) HTTP request<br/>(no follower thread · no RAM snapshot · no SealQueue)"]
    HUB["transcription-pane/app_room_hub.py<br/>V1/V2 owned hot doors -> open_room(): short Store.reader(raise_on_stale=True, factory=SerializedConnection)<br/>execute/fetch/iteration serialization only; no request-wide lock<br/>engine_status(): live systemctl show oc-engine (never stored)<br/>failure -> RoomUnavailableError / StaleBuildError / EngineStatusError"]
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
| Program birth & quick birth | `oc_launch.py`, `oc_quick.py`, `engine/state/programs.py` | On `scouted`/`--full`, `create_home` → acknowledged `write_root` → `birth_program` (`programs.birth` own state tx → native start → [OpenCode `sessions.start` +] `sessions.seat(case 3, M1)` in one `Store.write(birth_write_modules())` tx). On `fresh`/`fork`, pre-write Conductor X11 admission → `create_home` → `seed_program_birth` → worker `dispatch_two_tx` → acknowledged `write_root` (`worker_sid` + `state: "running"`) → `launch_seeded(..., engine=conductor_backend)`. Both Conductor paths share `_seat_first_conductor`, and the caller confirms M1 via `oc_seat.await_first_input_delivery` (§1a). |
| Seal & pause & promote | `oc_seal.py`, `oc_pause.py`, `oc_promote.py` | Single-door `oc_seal.seal` commits lifecycle + `X7`/`X22` in one tx then runs `oc_seal.finish`; `oc_pause` writes `programs(paused_until, pause_why, pause_ref)` with non-fatal card sync. |
| Archiving | `oc_archive_daily.py`, `oc_archive_sealed.py`, `engine/operations/store.py` | Writes `archive_targets` / `program_archives`; refuses open programs or programs with any `live_state = 'running'` (`Room.running_sessions`) session or active `keep` mark; verifies NEXUS export before delete. |
| Standing seats & waits | `oc_standing.py` (6 kept verbs), `oc_managers.py` | `holder`, `hand-over`, `recover`, `stop`, `wait-on` (`operations.program_waits`), `check-in`; `oc.sh managers` reads Room directly. |
| App projection | `app_room_hub.py`, `pane_program_cards.py`, `opencode_programs.py`, `universe.py`, `pane_room.py` | Stateless per-request `Store.reader` reads; retired `SnapshotBuilder`, `SealQueue`, `SealScan`, and RAM followers are gone. |
