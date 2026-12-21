# Seat lifecycle architecture: admission, three-engine dispatch, standing seats, and close

**Beacon tag:** `opc-seat-lifecycle`.
**Related diagrams:** [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`), [host core](opc-host-core.md) (`opc-host-core`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [seat allocator](opc-allocator.md) (`opc-allocator`), [fork lane](opc-fork-lane.md) (`opc-fork-lane`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_seat.py`, `scripts/oc_backend.py`, `scripts/session_kinds.py`, `scripts/engine/state/sessions.py`, `scripts/engine/seats/forks.py`, `scripts/oc_standing.py`, `scripts/oc_seat_posture.py`, `scripts/oc_claude_restart.py`, `scripts/oc_relay.py`, `scripts/oc_step.py`, `scripts/lifecycle_probes/{claude,neon,opencode}_probe.py`; includes Wave 29 K2e `4d8e250dc` one-shot sealed Claude writer passthrough and Wave 30 H6 `af075771f`). Seams `pending final changed-dependency check`: `retained seams [ap:OG7C7M]` and `B1 C3`.

Every seat start across **Claude Code**, **OpenCode**, and **Antigravity (Neon)** passes through one backend resolver (`oc_backend.backend_for`), Core `X11` admission (`engine/state/sessions.py`), and `engine.sqlite3` single-store writes. Retired seat-wait polling loops, legacy seatbase JSON files, and duplicate engine-stop paths are gone: M1 confirmation uses `Room.open_state_watch()` (zero timer/poll), completion wakes use `oc.sh ring`, and engine stops delegate to `oc_seat._stop_session_engine`.

## 1. Fresh start, fork, standing seating, and close flow

```mermaid
flowchart TB
    subgraph CLI["Seat Entrypoints (scripts/)"]
        SEAT["oc_seat.py (K2 L1 + K2e)<br/>create (sessions.label) · fork · fork-self (R9/R22)<br/>dispatch · quick · resume · close · cancel<br/>state · info · list · socket · forks · resolve · report<br/>(+ K2e rowed one-shot sealed Claude writer passthrough)"]
        STAND["oc_standing.py (6 kept verbs)<br/>holder · hand-over · recover · stop · wait-on · check-in"]
        REL["oc_relay.py · oc_step.py · oc_launch.py · oc_quick.py"]
    end

    subgraph ADMIT["Single Admission & Engine Routing"]
        BK["oc_backend.py::backend_for() (called once per fresh start)<br/>session_kinds.py (declarative kind catalog)<br/>oc_seat_posture.py::choose_seat() (pooled DeepSeek / allocator)"]
        ST["engine/state/sessions.py (Store.write + CoreExtensions)<br/>x11_admit_request · x11_prove_claim · x11_prove_protected_seating<br/>pre_effect_start -> start() / seat() / next_generation()<br/>close_failed_start · stop() (I-7) · request_close() (I-8)<br/>park() (sole park writer) / unpark() (sole clear) · row_is_closed()"]
        FILL["In-tx Fillers: F1 login (X1/X3/X4/X13/X15) · F3 alloc (X1/X7)<br/>F5 supervision (X1/X2/X3/X5/X6/X13/X19/X20/X22) · F8 operations (X1/X5/X7/X21)<br/>F1/F3 caps gate start OR resume-from-parked; F3 keeps its pre_effect admission"]
    end

    subgraph ENGINES["Three Engines & First-Input Confirmation"]
        CL["Claude host (host.py launch/fork/resume/close_session)"]
        OC["OpenCode service (:4096 oc_client.py · R22 --before)"]
        AG["Neon / Antigravity (host.py antigravity dispatch)"]
        WAIT["oc_seat.await_first_input_delivery()<br/>arms Room.open_state_watch() before read (zero poll/timer)<br/>oc_seat._stop_session_engine() (shared park / terminal-close stop path)"]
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

Restart prep and the resume authority ordering (close spec `[ap:8A9S5O]` rev 14): `--close-covered` reads only the active contract, so it never upgrades an idle-parked kept-open seat to everyday, and resume runs the existing three-caller authority before any engine branch.

```mermaid
flowchart LR
    COVERED["close_covered"] --> ACTIVE["Room.active_sessions(engine, live=False)"] --> OWES["session_owes_work"]
    OWES -->|"false"| PARK["oc_seat.park_session(reason='everyday')"]
    RESUME["oc_seat.resume_session"] --> AUTH["existing 3-caller authority<br/>role:primary / program:P · App Dan resume<br/>login-watch Claude non-Manager only"]
    AUTH -->|"OpenCode parked"| GUARD["parked stop guard"] --> UNPARK["sessions.unpark"]
    AUTH -->|"OpenCode unparked"| REFUSE["not_offered"]
    UNPARK -->|"Store.write(resume_write_modules())<br/>target still parked; start_key=None; no X12/birth write"| X1["bound X1 gate, mode=resume"]
    X1 --> F1["F1 seat/fork caps"] & F3["F3 pool cap"]
    COUNT["Room.open_counted + oc_seat fork prechecks"] --> ACTIVE
    CURATE["Room.open_forks_for_curation"] --> LOGICAL["Room.open_sessions"]
```

## 2. Kept `oc_seat.py` & `oc_standing.py` invariants (`2a578068a`)

| Mechanism | Source path | Verified contract |
|---|---|---|
| Two-tx dispatch & M1 confirmation | `oc_seat.py::cmd_dispatch`, `await_first_input_delivery` | Writes `sessions.start`, then `M1` + dispatcher's `I-10` ring; confirms `M1` delivery via `Room.open_state_watch()` (zero `seat wait` or timer loops). |
| Self-forks (`R9`, `R22`) | `oc_seat.py::cmd_fork_self`, `start_manager_fork`, `start_conductor_self_fork` | Reads `fork_context_limit` directly from `scripts/.oc_config.json` (`--override-context` explicit opt-in); OpenCode requires `--before <messageID>` (`before_message_required`). |
| Rowed one-shot sealed writer (`K2e`) | `oc_seat.py` (`4d8e250dc`) + `host.py`/`launch.py` (`af075771f`) | Passthrough for rowed one-shot sealed Claude writer seats with `output_tokens` and private-store boundaries. |
| Everyday park and terminal close share engine stop | `oc_seat.py::{park_session,close_session,_stop_session_engine}` | Everyday `cmd_close` uses `park_session`; terminal `close_session` uses `sessions.request_close`. Both wait for passing Mail before delegating to `_stop_session_engine`. A flagged target takes the existing terminal-close stop retry instead of a new park. |
| Standing seats (`O1`/`O5`) | `oc_standing.py` | Strictly 6 verbs: `holder`, `hand-over`, `recover` (`job:oc-standing-recover`), `stop` (`standing_stand_downs` N-1), `wait-on` (`program_waits` N-2, `role:primary` writes), `check-in` (`job:oc-check-in`). |
| Open-session discovery (`B1–B3, B9`) | `oc_seat.py::cmd_{list,socket,forks,resolve}` | Reads `Room.open_sessions` and unique PK prefix lookup directly; no `seatbases` file or host scan. |
