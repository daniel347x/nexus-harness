# Seat lifecycle architecture: admission, three-engine dispatch, standing seats, and close

**Beacon tag:** `opc-seat-lifecycle`.
**Related diagrams:** [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`), [host core](opc-host-core.md) (`opc-host-core`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [seat allocator](opc-allocator.md) (`opc-allocator`), [fork lane](opc-fork-lane.md) (`opc-fork-lane`).
**Status:** Joined lifecycle and Part C [ap:9GJKVO] rev 2 (lock [ap:31O55P]), state version 17 and floors 17/17. Admission, typed receipts, prompt snapshots and engine containment stay at their existing owners. Source is not activation evidence.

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
        ST["Core state acts and admission<br/>start / seat / next_generation / mark_running / mark_stopped<br/>one stop door: oc_seat.stop_session; stop cards keep coverage and stance"]
        FILL["F1 and F3 count running and gate admitting resumes<br/>F5 X22 retires base-gone on act stop; F5 X7 retires both pointers at seal<br/>F8 operations and all other admission checks remain"]
    end

    subgraph ENGINES["Three Engines & First-Input Confirmation"]
        CL["Claude host (host.py launch/fork/resume/close_session)"]
        OC["OpenCode service (:4096 oc_client.py · R22 --before)"]
        AG["Neon / Antigravity (host.py antigravity dispatch)"]
        WAIT["oc_seat.await_first_input_delivery()<br/>arms Room.open_state_watch() before read (zero poll/timer)<br/>oc_seat.stop_session() -> oc_seat._stop_session_engine() (one act-stop door)"]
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
    OWES -->|"false"| STOP["stop_session: mark_stopped cause act, then always stop engine"]
    RESUME["explicit resume [--replace-live], due mail, or oc-session-recover replace_deaf"] --> AUTH["existing caller authority (or SO_PEERPIDFD job:oc-session-recover + host-proved deaf)"] --> DELETED{"purged?"}
    DELETED -->|"yes"| REFUSE["session_deleted"]
    DELETED -->|"no; Claude or Neon"| GUARD["drain proof, old live-process stop guard, or host-verified live/deaf replacement"] --> NEXT["next_generation: running, clear cause, touch activity<br/>deaf_replacement=True: non-crash (no X20, standing seats kept)"]
    DELETED -->|"no; OpenCode"| MARK["mark_running admitting arm"] --> PROMPT["oc_prompt"]
    NEXT & MARK --> X1["X1 resume gate: F1 and F3 running caps"]
    STAND["standing stop records stand_down at the current seat_number"] --> STOP
    STAND --> HOLD["seat mail held; direct mail still wakes"]
    CLOSE["seat close / Room close / App Close / Claude cancel / Neon close<br/>explicit_close=True"] --> STOP
    PAGE["session close: curation and force checks<br/>page emoji, badge and watch report first"] --> LABEL["Room.session_by_label: exact recorded NNN-x<br/>missing row: engine close not recorded, partial result"]
    LABEL --> CLOSE
    STOP --> CORE["mark_stopped: admission + purge + X22<br/>explicit act only: _record_stop, NULL to 1 once<br/>no coverage write; independent close receipt"]
    CORE --> NATIVE["passing Mail settles, then native stop of committed generation<br/>unsettled native receipt never erases the authored fact"]
```

## 2. Kept `oc_seat.py` & `oc_standing.py` invariants (`2a578068a`)

| Mechanism | Source path | Verified contract |
|---|---|---|
| Two-tx dispatch & M1 confirmation | `oc_seat.py::cmd_dispatch`, `await_first_input_delivery` | Writes `sessions.start`, then `M1` + dispatcher's `I-10` ring; confirms `M1` delivery via `Room.open_state_watch()` (zero `seat wait` or timer loops). |
| Self-forks (`R9`, `R22`) | `oc_seat.py::cmd_fork_self`, `start_manager_fork`, `start_conductor_self_fork` | Reads `fork_context_limit` directly from `scripts/.oc_config.json` (`--override-context` explicit opt-in); OpenCode requires `--before <messageID>` (`before_message_required`). |
| Rowed one-shot sealed writer (`K2e`) | `oc_seat.py` (`4d8e250dc`) + `host.py`/`launch.py` (`af075771f`) | Passthrough for rowed one-shot sealed Claude writer seats with `output_tokens` and private-store boundaries. |
| One act-stop door | `oc_seat.py::{stop_session,_stop_session_engine}` | Explicit close adapters opt in with `explicit_close=True`; lifecycle, standing stop and cutoffs retain false. Commit admitted `mark_stopped` and X22, settle passing Mail, then actuate the committed generation. Administrative close does not replace covering outcomes; unsettled native stops retain their Desk receipts. |
| Standing seats (`O1`/`O5`) | `oc_standing.py` | Strictly 6 verbs: `holder`, `hand-over`, `recover` (`job:oc-standing-recover`), `stop` (`standing_stand_downs` N-1), `wait-on` (`program_waits` N-2, `role:primary` writes), `check-in` (`job:oc-check-in`). |
| Session discovery (`B1–B3, B9`) | `oc_seat.py::cmd_{list,socket,forks,resolve}` | Reads `Room.running_sessions`, stopped pages and exact prefix lookup; stopped sessions are resumable, with no private roster or host scan. |
