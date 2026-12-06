# Seat Lifecycle Architecture (Ground Truth — Before)

- **Beacon slice tag:** `opc-seat-lifecycle` (30 curated symbols across 12 files under `scripts/`)
- **Baseline commit:** `965312be` (`opencode-companion` `main`)
- **Scope:** How a Conductor (or any CLI/engine caller) learns a seat's lifecycle state **today** across all three backends — Claude Code (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`) — and all four caller paths (`oc.sh seat wait`, `oc.sh seat info` / `claude status`, `oc.sh meta session`, and `oc_standing` / `engine.switchboard`).
- **Ground-truth rule:** This document describes **today's code as committed at `965312be`**, including every live split, blind spot, and single-sample hazard. It does not describe any proposed future design.

## Key

- **Caller paths (top layer):** CLI entry points and engine consumers that ask whether a seat is running, paused between steps, finished, needing attention, gone, or unknown.
- **Shared oracle (`seat_turn.py`):** Half-wired cross-backend dispatcher returning `TurnEnd(phase, error, reasons, evidence)`. No Conductor CLI command exposes it directly yet.
- **Backend adapters & state readers:** Per-backend modules computing live or stored lifecycle facts (`oc_claude.py` + `catalog/rules.py`, `oc_seat.py` + `oc_client.py`, `oc_agy.py` + `claude_headless/antigravity.py`).
- **`[BUG]` / `[SPLIT]` markers:** Verified behavioral defects or caller-specific workarounds present on `965312be`.

---

## 1. End-to-End Caller Paths and Backend Split (Today)

```mermaid
flowchart TD
    subgraph CALLERS["Four Caller Paths Today (No Unified Non-Blocking State CLI)"]
        direction TB
        C_WAIT["Path 1: oc.sh seat wait (oc_seat.cmd_wait)"]
        C_SWAIT["oc_seat.socket_wait (--socket ap:JOB)"]
        C_INFO["Path 2: oc.sh seat info (oc_seat.cmd_info)"]
        C_CSTAT["oc.sh claude status (oc_claude.status)"]
        C_META["Path 3: oc.sh meta session (Meta.session, cached SQLite; no --fresh)"]
        C_MBUSY["Meta.sessions fresh=True (Meta._busy_now)"]
        C_STAND["Path 4a: oc_standing.read_session"]
        C_SB["Path 4b: engine.switchboard (Watches._facts / _native, death.stalled)"]
    end

    subgraph ORACLE["Shared Oracle (Internal Only)"]
        ST["seat_turn.turn_end (dispatches agy-, cc-, else ses_)"]
        TE["TurnEnd (phase, error, reasons, evidence)"]
        TEW["[BUG 1] TurnEnd.word erases waiting -> running"]
        ST --> TE
        TE --> TEW
    end

    subgraph SOCKET["Socket Note / Doorbell Landing"]
        SW_WATCH["oc_socket_wait.watch (Case 3: two 90s reads + weak subagent_holders)"]
        SW_OC["oc_socket_wait.opencode_quick_child (Case 2: prompt regex)"]
        LAND["oc_landing.read_landing (## Result / ## PARTIAL / ## Continuation)"]
        SW_WATCH --> LAND
    end

    subgraph CLAUDE["Backend 1: Claude Code (cc-)"]
        CL_WAIT["oc_claude.wait (polls _read_turn; uses TurnEnd.word)"]
        CL_INFO["oc_claude.info (prose wrapper over status)"]
        CL_TURN["oc_claude._turn_end -> _read_turn"]
        CL_PHASE["oc_claude._seat_phase_typed + rules.is_busy + owned_watches"]
        CL_WAIT --> CL_TURN
        CL_TURN --> CL_PHASE
        CL_INFO --> C_CSTAT
    end

    subgraph OPENCODE["Backend 2: OpenCode (ses_)"]
        OC_WAIT["oc_seat.do_wait (holds wait-only post-shell settle lap)"]
        OC_TURN["oc_seat._turn_end"]
        OC_PHASE["oc_seat.wait_phase (/api/session/active, inbox, msgs, own_shells, owned_watches)"]
        OC_BUG["[BUG 4] shell-registry error -> done; 0-msg never-ignited -> running"]
        OC_WAIT --> OC_TURN
        OC_TURN --> OC_PHASE
        OC_PHASE -.-> OC_BUG
    end

    subgraph AGY["Backend 3: Antigravity / Neon (agy-)"]
        AG_WAIT["oc_agy.wait & wait_turn (blocks; calls collection / turn_reply)"]
        AG_LW["[SPLIT] Private oc_agy._live_work (wait-only patch over attention)"]
        AG_COLL["oc_agy.collection (delivery + read_landing + attribution; refuses result_required=false)"]
        AG_INFO["[BUG 3] oc_agy.info (dumps raw work/delivery/context JSON, no verdict)"]
        AG_TURN["oc_agy._turn_end (projects record phase verbatim, no _live_work)"]
        AG_STATE["antigravity.Runtime.state (live transcript observe + reconcile)"]
        AG_CARD["antigravity.Runtime.card (stored-only; no observe; busy omits waiting)"]
        AG_PHASE["[BUG 2 & 7] antigravity.phase (delivery compaction masks live work; tasks only on manage_task list; wake_pending never True)"]

        AG_WAIT --> AG_TURN
        AG_WAIT --> AG_LW
        AG_WAIT --> AG_COLL
        AG_COLL --> LAND
        AG_TURN --> AG_STATE
        AG_INFO --> AG_STATE
        AG_STATE --> AG_PHASE
        AG_CARD --> AG_PHASE
    end

    subgraph META["Engine Meta State Projection"]
        MF_CL["feeds.HostClaude.phase"]
        MF_OC["feeds.ServerOpenCode.phase"]
        MF_AG["feeds.HostAntigravity.phase (stored card only)"]
        M_STATE["engine.meta._state"]
        M_AGY["[BUG 6] engine.meta._agy_state (collapses clean & crashed owner=gone -> ended; ignores raw work fields)"]
        M_STATE --> M_AGY
    end

    %% Caller Path 1: seat wait
    C_WAIT -->|"cc-"| CL_WAIT
    C_WAIT -->|"ses_"| OC_WAIT
    C_WAIT -->|"agy-"| AG_WAIT
    C_WAIT -->|"--socket"| C_SWAIT
    C_SWAIT -->|"Case 1 sessions"| C_WAIT
    C_SWAIT -->|"Case 2 OpenCode quick child"| SW_OC
    C_SWAIT -->|"Case 3 Claude manager-quick"| SW_WATCH

    %% Caller Path 2: seat info & claude status
    C_INFO -->|"cc-"| CL_INFO
    C_INFO -->|"agy-"| AG_INFO
    C_INFO -->|"ses_ (prose BUSY/idle/? + own_shells)"| OC_PHASE
    C_CSTAT -->|"reads _read_turn; outputs TurnEnd.word JSON"| CL_TURN
    C_CSTAT -.-> TEW
    CL_WAIT -.-> TEW

    %% Shared oracle routing
    ST -->|"cc-"| CL_TURN
    ST -->|"ses_"| OC_TURN
    ST -->|"agy-"| AG_TURN

    %% Caller Path 3: Engine Meta
    C_META --> M_STATE
    C_MBUSY -->|"cc- card"| CL_PHASE
    C_MBUSY -->|"ses_ /api/session/active only (skips shells & watches)"| OC_PHASE
    C_MBUSY -->|"agy- stored card"| AG_CARD
    MF_CL --> ST
    MF_OC --> ST
    MF_AG -->|"passes stored card to turn_end"| AG_CARD
    MF_AG --> ST

    %% Caller Path 4: Standing & Switchboard
    C_STAND -->|"cc- host state"| CL_PHASE
    C_STAND -->|"ses_ & [BUG 5] agy- falls through to OpenCode 404 -> false gone"| OC_PHASE
    C_SB -->|"Watches._facts reads Meta + _native calls collection"| C_META
    C_SB --> AG_COLL
    C_SB -->|"death.stalled: cc-/ses_ via RelayRuntime; agy- returns None"| M_STATE
```

---

## 2. Antigravity / Neon Decision Split (`phase()` vs. `_live_work()` vs. `info()`)

This zoom-in shows the exact ordering defect inside `scripts/claude_headless/antigravity.py:phase` and how each caller reacts differently to the same live host record:

```mermaid
flowchart LR
    REC["Host record + Delivery report"] --> P1{"owner in (owned, gone) & durability == verified?"}
    P1 -->|"No"| OUT_UNK1["phase = unknown"]
    P1 -->|"Yes"| P2{"terminal_error or native_model_mismatch?"}
    P2 -->|"Yes"| OUT_ATT1["phase = attention"]
    P2 -->|"No"| P3{"[BUG 2] Any current-turn required delivery in (incomplete, unknown, compacted)?"}
    P3 -->|"Yes (evaluated BEFORE live work!)"| OUT_ATT2["phase = attention (masks running & waiting!)"]
    P3 -->|"No"| P4{"owner == gone?"}
    P4 -->|"Yes"| P4B{"all settled: final_response + idle + tasks complete/empty + wake_pending=False + fully_idle=True + delivery complete?"}
    P4B -->|"Yes"| OUT_DONE1["phase = done"]
    P4B -->|"No"| OUT_ATT3["phase = attention (unsettled gone)"]
    P4 -->|"No (owner == owned)"| P5{"state starting OR own_turn == running?"}
    P5 -->|"Yes"| OUT_RUN["phase = starting / running"]
    P5 -->|"No"| P6{"[BUG 7] tasks.items OR wake_pending is True OR fully_idle is False?"}
    P6 -->|"Yes"| OUT_WAIT["phase = waiting"]
    P6 -->|"No"| P7{"pending_inputs / observation_pending / delivery / final_response settled?"}
    P7 -->|"settled"| OUT_DONE2["phase = done"]
    P7 -->|"incomplete / unverified"| OUT_UNK2["phase = unknown / attention"]

    %% How callers diverge on the same record
    OUT_ATT2 --> SPLIT_WAIT["oc_agy.wait & wait_turn: checks private _live_work(record) -> keeps waiting (exit 2 at max)"]
    OUT_ATT2 --> SPLIT_TURN["oc_agy._turn_end & seat_turn.turn_end: returns attention verbatim (hides live work)"]
    OUT_ATT2 --> SPLIT_INFO["oc_agy.info: dumps raw JSON (own_turn=idle, tasks=[], fully_idle=false) with NO verdict -> single-sample trap"]
    OUT_DONE1 --> SPLIT_META["Runtime.card -> Meta._agy_state: collapses BOTH settled done & unsettled crashed owner=gone into ended"]
    OUT_ATT3 --> SPLIT_META
    OUT_WAIT --> SPLIT_META2["Runtime.card sets busy=False for phase=waiting (no transcript observe)"]
```

---

## 3. Verified Live Gaps and Splits (at `965312be`)

| # | Defect / Split | Exact Location (`965312be`) | Today's Behavior |
|---|---|---|---|
| **1** | **`TurnEnd.word` erases `waiting` → `"running"`** | `scripts/seat_turn.py:62-64`, `oc_claude.py:440`, `oc_claude.py:1456` | `oc.sh claude status` (the only JSON status CLI) and `oc_claude.wait` project `turn.word`, hiding paused-between-steps (`waiting`) inside `"running"`. |
| **2** | **`antigravity.phase()` masks live work behind `attention`** | `scripts/claude_headless/antigravity.py:282-285` vs. `scripts/oc_agy.py:540-552, 734, 822` | Current-turn compacted/incomplete required deliveries return `"attention"` *before* checking `own_turn == "running"` or `waiting`. Only `oc_agy.wait` / `wait_turn` patch around it via private `_live_work(record)`; `seat_turn.turn_end`, `oc_agy._turn_end`, `oc_agy.info`, and `Meta` stay masked. |
| **3** | **`oc_agy.info` dumps raw JSON with no lifecycle verdict** | `scripts/oc_agy.py:841-861`, `scripts/oc_seat.py:6530-6586` | `oc.sh seat info` prints three incompatible formats across backends; on `agy-` it prints raw `work`/`delivery`/`context` JSON and raw `record["phase"]` with no verdict. No `oc.sh seat state` / `status` command exists for any backend. |
| **4** | **OpenCode shell-error fallthrough & 0-message `"running"`** | `scripts/oc_seat.py:5633-5640, 5720-5728` | `wait_phase` catches any `own_shells` error and falls through to `"done"` instead of `"unknown"`, reports 0-message never-ignited sessions as `"running"`, ignores async child sessions, and keeps the post-shell one-lap `settle` guard only inside blocking `do_wait`. |
| **5** | **`oc_standing.read_session` missing `agy-` branch** | `scripts/oc_standing.py:58-112` | Only checks `session.startswith("cc-")`, then queries OpenCode `GET /api/session/{session}` — so any live Neon `agy-` seat gets HTTP 404 and is declared `"gone"` (`alive=False`). `switchboard/death.py:143` also returns `None` (no stall reader) for `agy-`. |
| **6** | **`Meta._agy_state` & `Meta._busy_now` blind spots** | `scripts/engine/meta/__init__.py:1078-1182, 1820-1855`, `antigravity.py:1507-1532` | `Meta.session` reads cached SQLite (no `--fresh` flag); `Meta._busy_now` checks OpenCode `/api/session/active` only (skipping shells/watches) and calls Antigravity's stored-only `Runtime.card()` (no transcript observation, `busy` omits `waiting`); `_agy_state` collapses *both* cleanly settled and crashed/unsettled `owner == "gone"` into `"ended"`. |
| **7** | **Antigravity `tasks` & `wake_pending` observation holes** | `scripts/claude_headless/antigravity.py:921-940, 1726-1731` | `tasks.items` is populated *only* when the agent explicitly calls `manage_task(Action="list")` (not when `run_command` backgrounds a task or `schedule` sets a timer), and `wake_pending` is never set `True` anywhere in `antigravity.py` (only `False` on `Stop(fullyIdle=true)` or `None`). |

---

## 4. Curated `opc-seat-lifecycle` Slice Inventory (30 Symbols · 12 Files)

The `opc-seat-lifecycle` beacon tag selects the 30 entry points and decision functions that implement the architecture drawn above:

- **Shared oracle (`scripts/seat_turn.py`):** `TurnEnd`, `turn_end`
- **CLI routers & OpenCode (`scripts/oc_seat.py`):** `wait_phase`, `_turn_end`, `do_wait`, `cmd_wait`, `socket_wait`, `cmd_info`
- **Claude adapter & CLI (`scripts/oc_claude.py`, `scripts/claude_headless/catalog/rules.py`):** `_seat_phase_typed`, `_read_turn`, `status`, `wait`, `is_busy`
- **Antigravity/Neon adapter & host (`scripts/oc_agy.py`, `scripts/claude_headless/antigravity.py`):** `_turn_end`, `_live_work`, `collection`, `wait`, `info`, `phase`, `Runtime.state`, `Runtime.card`
- **Socket note doorbells (`scripts/oc_socket_wait.py`, `scripts/oc_landing.py`):** `watch`, `read_landing`
- **Engine Meta, Switchboard & Standing (`scripts/engine/meta/__init__.py`, `scripts/engine/switchboard/watches.py`, `scripts/engine/switchboard/death.py`, `scripts/oc_standing.py`):** `Meta.session`, `Meta._busy_now`, `_state`, `_agy_state`, `Watches._facts`, `stalled`, `read_session`

*Intentionally left out of `opc-seat-lifecycle` (thin pass-through wrappers or transport helpers already reachable from the symbols above):* `oc_seat.wait_any`, `oc_seat.own_shells`, `oc_seat.agy_session_rows`, `oc_claude._turn_end`, `oc_claude._busy_items`, `oc_claude.info`, `oc_agy.wait_turn`, `oc_agy.socket_occupied`, `antigravity.work_status`, `antigravity.Native.idle_blocker`, `agy_context.Transcript.background_settlement`, `catalog/rules.card_of`, `oc_client.oc_status`, `oc_client.oc_running_shells`, `oc_socket_wait.landed`, `oc_socket_wait.subagent_holders`, `oc_socket_wait.opencode_quick_child`, `feeds.HostClaude.phase`, `feeds.ServerOpenCode.phase`, `feeds.HostAntigravity.phase`, `watches.Watches._native`.
