# Seat lifecycle architecture: admission, three-engine dispatch, standing seats, and close

**Beacon tag:** `opc-seat-lifecycle`.
**Related diagrams:** [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`), [host core](opc-host-core.md) (`opc-host-core`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [seat allocator](opc-allocator.md) (`opc-allocator`), [fork lane](opc-fork-lane.md) (`opc-fork-lane`).
**Status:** Joined lifecycle, Part C [ap:9GJKVO] rev 2 (lock [ap:31O55P]) and locked stop path [ap:4OSGL7] rev 3 (lock [ap:RHRGEO]); state version 18, writer floor 18 / reader floor 17. Admission, typed stop receipts, prompt snapshots and engine containment stay at their existing owners. Source is not activation evidence.

Every seat start across **Claude Code**, **OpenCode**, and **Antigravity (Neon)** passes through one backend resolver (`oc_backend.backend_for`), Core `X11` admission (`engine/state/sessions.py`), and `engine.sqlite3` single-store writes. Retired seat-wait polling loops, legacy seatbase JSON files, and duplicate engine-stop paths are gone: M1 confirmation uses `Room.open_state_watch()` (zero timer/poll), completion wakes use `oc.sh ring`, and engine stops delegate to `oc_seat._stop_session_engine`.

## 1. Fresh start, fork, standing seating, and close flow

```mermaid
flowchart TB
    subgraph CLI["Seat Entrypoints (scripts/)"]
        SEAT["oc_seat.py (K2 L1 + K2e)<br/>create (sessions.label) · fork · fork-self (R9/R22)<br/>dispatch · quick · resume [--replace-live] · close · cancel<br/>state · info · list · socket · forks · resolve · report<br/>(+ K2e rowed one-shot sealed Claude writer passthrough)"]
        STAND["oc_standing.py (6 kept verbs)<br/>holder · hand-over · recover · stop · wait-on · check-in"]
        REL["oc_relay.py · oc_step.py · oc_launch.py · oc_quick.py"]
    end

    subgraph ADMIT["Single Admission & Engine Routing"]
        BK["oc_backend.py::backend_for() (called once per fresh start)<br/>session_kinds.py (declarative kind catalog)<br/>oc_seat_posture.py::choose_seat() (pooled DeepSeek / allocator)"]
        ST["Core state acts and admission<br/>start / seat / next_generation / mark_running / mark_stopped<br/>one stop door: oc_seat.stop_session; stop cards keep coverage and stance<br/>_record_stop admits session_stop_receipts (actor, origin, stop ID, witness, finish_mode)"]
        FILL["F1 and F3 count running and gate admitting resumes<br/>F5 X22 retires base-gone on act stop; F5 X7 retires both pointers at seal<br/>F8 operations and all other admission checks remain"]
    end

    subgraph ENGINES["Three Engines & First-Input Confirmation"]
        CL["Claude host (host.py launch/fork/resume/close_session)"]
        OC["OpenCode service (:4096 oc_client.py · R22 --before)"]
        AG["Neon / Antigravity (host.py antigravity dispatch)"]
        WAIT["oc_seat.await_first_input_delivery()<br/>arms Room.open_state_watch() before read (zero poll/timer)<br/>oc_seat.stop_session() -> oc_seat._stop_session_engine() (one act-stop door, stop ID carried)"]
    end

    subgraph PROBES["Lifecycle Probes & Fork Records"]
        PRB["scripts/lifecycle_probes/{claude,neon,opencode}_probe.py"]
        FRK[("engine.sqlite3 · seats_fork_{reports,programs} (seats.forks v1)<br/>programs · sessions · messages · operations.standing_stand_downs")]
    end

    SEAT & STAND & REL --> BK --> ST
    FILL -. "inside Store.write tx" .-> ST
    ST --> CL & OC & AG
    CL & OC & AG --> WAIT
    ST --> FRK
    PRB -. "read-only OS/engine inspection" .-> CL & OC & AG
```

Stopping and resuming use recorded live state and the independent purge fact.

```mermaid
flowchart LR
    COVERED["restart preparation"] --> RUNNING["Room.running_sessions"] --> OWES["session_owes_work"]
    OWES -->|"false"| STOP["stop_session: admitted stop act + stop receipt ID"]
    RESUME["explicit resume [--replace-live], due mail, or oc-session-recover replace_deaf"] --> AUTH["existing caller authority (or SO_PEERPIDFD job:oc-session-recover + host-proved deaf)"] --> DELETED{"purged?"}
    DELETED -->|"yes"| REFUSE["session_deleted"]
    DELETED -->|"no; Claude or Neon"| GUARD["drain proof, old live-process stop guard, or host-verified live/deaf replacement"] --> NEXT["next_generation: running, clear cause, touch activity<br/>deaf_replacement=True: non-crash (no X20, standing seats kept)"]
    DELETED -->|"no; OpenCode"| MARK["mark_running admitting arm"] --> PROMPT["oc_prompt"]
    NEXT & MARK --> X1["X1 resume gate: F1 and F3 running caps"]
    STAND["standing stop records stand_down at the current seat_number"] --> STOP
    STAND --> HOLD["seat mail held; direct mail still wakes"]
    CLOSE["seat close / Room close / App Close / Claude cancel / Neon close<br/>explicit_close=True; exact self is after_turn"] --> STOP
    PAGE["session close: curation and force checks<br/>page emoji, badge and watch report first"] --> LABEL["Room.session_by_label: exact recorded NNN-x<br/>missing row: engine close not recorded, partial result"]
    LABEL --> CLOSE
    STOP --> CORE["mark_stopped: admission + purge + X22<br/>_record_stop admits session_stop_receipts in the same transaction<br/>explicit act only: explicit_closed NULL to 1 once; no coverage write"]
    CORE --> CHOICE{"Admitted actor is exact target?"}
    CHOICE -->|"No: external or other target"| NATIVE["existing native actuator using original target descriptor<br/>Claude/Neon: same stop_generation, attempts/results in stop receipt<br/>OpenCode external: real oc_interrupt, actual HTTP result in receipt<br/>unsettled native result never erases the authored fact"]
    CHOICE -->|"Yes: Claude or Neon"| ARM["after_turn deferred: record native boundary and return accepted<br/>Claude: generation/spool + physical stdout byte boundary in close RPC<br/>Neon: current-generation message-row set in the Core stop transaction"]
    ARM --> COMPLETE["native final prose/result/replies reach durable output<br/>record_output commits positive completion with the output cursor"]
    COMPLETE --> READY["ready stop ID + original target descriptor"] --> TASK["independent actuator task<br/>settles passing Mail; sets resident closing; same stop_generation"] --> NATIVE
    CHOICE -->|"Yes: OpenCode"| SELFOC["no oc_interrupt; record actual no-abort disposition<br/>native finishes; no completion pass"]
    EXTERNAL["intentional external close/replacement: own receipt"] --> NATIVE
```

## 2. Kept `oc_seat.py` & `oc_standing.py` invariants (`2a578068a`)

| Mechanism | Source path | Verified contract |
|---|---|---|
| Two-tx dispatch & M1 confirmation | `oc_seat.py::cmd_dispatch`, `await_first_input_delivery` | Writes `sessions.start`, then `M1` + dispatcher's `I-10` ring; confirms `M1` delivery via `Room.open_state_watch()` (zero `seat wait` or timer loops). |
| Self-forks (`R9`, `R22`) | `oc_seat.py::cmd_fork_self`, `start_manager_fork`, `start_conductor_self_fork` | Reads `fork_context_limit` directly from `scripts/.oc_config.json` (`--override-context` explicit opt-in); OpenCode requires `--before <messageID>` (`before_message_required`). |
| Rowed one-shot sealed writer (`K2e`) | `oc_seat.py` (`4d8e250dc`) + `host.py`/`launch.py` (`af075771f`) | Passthrough for rowed one-shot sealed Claude writer seats with `output_tokens` and private-store boundaries. |
| One act-stop door | `oc_seat.py::{stop_session,_stop_session_engine}` | Explicit close adapters opt in with `explicit_close=True`; lifecycle, standing stop and cutoffs retain false. Commit admitted `mark_stopped` and X22; `_record_stop` admits the stop receipt in the same transaction and the caller carries its stop ID. An admitted actor closing that exact session returns deferred (`after_turn`): Claude/Neon wait for the recorded native boundary and OpenCode records no abort; other targets settle passing Mail and actuate the committed generation immediately. `sessions.record_stop_actuation` retains actual attempts and results; administrative close does not replace covering outcomes; unsettled native stops retain their Desk receipts. |
| Standing seats (`O1`/`O5`) | `oc_standing.py` | Strictly 6 verbs: `holder`, `hand-over`, `recover` (`job:oc-standing-recover`), `stop` (`standing_stand_downs` N-1), `wait-on` (`program_waits` N-2, `role:primary` writes), `check-in` (`job:oc-check-in`). |
| Session discovery (`B1–B3, B9`) | `oc_seat.py::cmd_{list,socket,forks,resolve}` | Reads `Room.running_sessions`, stopped pages and exact prefix lookup; stopped sessions are resumable, with no private roster or host scan. |
