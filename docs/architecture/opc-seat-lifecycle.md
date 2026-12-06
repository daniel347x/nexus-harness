# Seat Lifecycle Architecture (Ground Truth — Before)

- **Beacon slice tag:** `opc-seat-lifecycle` (36 curated symbols across 16 files under `scripts/`)
- **Baseline commit:** `4586c519` (`opencode-companion` `main`; seat-lifecycle runtime code unchanged since `965312be`)
- **Scope:** How callers learn a seat's lifecycle, occupancy, or send-admission state **today** across all three backends — Claude Code (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`) — covering all four caller paths (`oc.sh seat wait`, `oc.sh seat info` / `claude status`, `oc.sh meta session`, and `oc_standing` / `engine.switchboard`) plus the competing Antigravity predicates (`socket_occupied`, `Native.idle_blocker` / `oc_steer.agy_gate`, `oc_preflight._agy_state_busy`) and Switchboard return-lane snapshots (`return_lanes._snapshot`).
- **Ground-truth rule:** This document describes **today's code as committed on `main`**, including every live split, call-graph divergence, blind spot, and single-sample hazard. It does not describe any proposed future design.

## Key

- **Caller paths (top layer):** CLI entry points and engine consumers that ask whether a seat is running, paused between steps, finished, needing attention, gone, or unknown.
- **Shared oracle (`seat_turn.py`):** Half-wired internal cross-backend dispatcher returning `TurnEnd(phase, error, reasons, evidence)`. No Conductor CLI exposes it directly today.
- **Backend adapters & competing readers:** Distinct per-backend implementations — notably, several callers (`oc_seat.cmd_info` for OpenCode, `Meta._busy_now`, `oc_standing.read_session`, `oc_preflight._agy_state_busy`, `oc_steer.agy_gate`) bypass `seat_turn.turn_end` and enforce separate invariants over raw host/server endpoints.
- **`[BUG]` / `[SPLIT]` markers:** Verified behavioral defects or caller-specific workarounds present on disk today.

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
        C_STAND["Path 4a: oc_standing.read_session (called by keeper, seats/recover, seats/health)"]
        C_SB["Path 4b: Switchboard (Watches._facts / _native, death.stalled, return_lanes._snapshot)"]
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

    subgraph CLAUDE["Backend 1: Claude Code (cc-) — Three Separate Readers"]
        CL_WAIT["oc_claude.wait (polls _read_turn; uses TurnEnd.word)"]
        CL_INFO["oc_claude.info (prose wrapper over status)"]
        CL_TURN["oc_claude._turn_end -> _read_turn (native_wake_pending stays running, not waiting)"]
        CL_PHASE["oc_claude._seat_phase_typed + _busy_items + owned_watches"]
        CL_BUSY["catalog/rules.card_of -> rules.is_busy (omits watches & undelivered; owner=unknown -> busy=True)"]
        CL_RAW["Raw Claude host.call state (read directly by oc_standing; owner=draining -> unknown)"]
        CL_WAIT --> CL_TURN
        CL_TURN --> CL_PHASE
        CL_TURN --> CL_BUSY
        CL_INFO --> C_CSTAT
    end

    subgraph OPENCODE["Backend 2: OpenCode (ses_) — Three Separate Readers"]
        OC_WAIT["oc_seat.do_wait (holds wait-only post-shell settle lap)"]
        OC_TURN["oc_seat._turn_end"]
        OC_PHASE["oc_seat.wait_phase (/api/session/active, inbox, msgs idle marker, own_shells, owned_watches)"]
        OC_BUG["[BUG 4] shell-registry error -> done; 0-msg never-ignited -> running"]
        OC_INFO_READ["oc_seat.cmd_info inline OpenCode reader (skips inbox, idle marker, owned_watches; prints idle on shells; swallows shell errors)"]
        OC_RAW["Raw OpenCode HTTP (/api/session/active or GET /api/session/id)"]
        OC_WAIT --> OC_TURN
        OC_TURN --> OC_PHASE
        OC_PHASE -.-> OC_BUG
    end

    subgraph AGY["Backend 3: Antigravity / Neon (agy-) — Four Competing Predicates"]
        AG_WAIT["oc_agy.wait & wait_turn (blocks; calls collection / turn_reply)"]
        AG_LW["[SPLIT] Predicate 2: oc_agy._live_work (wait-only patch over attention)"]
        AG_COLL["oc_agy.collection (delivery + read_landing + attribution; refuses result_required=false)"]
        AG_INFO["[BUG 3] oc_agy.info (dumps raw work/delivery/context JSON, no verdict)"]
        AG_TURN["oc_agy._turn_end (projects record phase verbatim, no _live_work)"]
        AG_STATE["antigravity.Runtime.state (live transcript observe + reconcile)"]
        AG_CARD["antigravity.Runtime.card (stored-only; no observe; busy omits waiting; sets occupied)"]
        AG_PHASE["[BUG 2 & 7] Predicate 1: antigravity.phase (delivery compaction & protocol_unknown mask live work; tasks only via manage_task; wake_pending never True)"]
        AG_OCC["Predicate 3: oc_agy.socket_occupied (fail-closed occupancy; called by Runtime.card, preflight._agy_state_busy, launch, optimizer, freeze, seat)"]
        AG_GATE["Predicate 4: Native.idle_blocker / oc_steer.agy_gate (send-admission gate: open while waiting on bg tasks)"]
        AG_BG["agy_context.Transcript.background_settlement (extracts async starts & completions; unwired to record tasks/wake)"]

        AG_WAIT --> AG_TURN
        AG_WAIT --> AG_LW
        AG_WAIT --> AG_COLL
        AG_COLL --> LAND
        AG_TURN --> AG_STATE
        AG_INFO --> AG_STATE
        AG_STATE --> AG_PHASE
        AG_STATE -.->|"observe() seals transcript only"| AG_BG
        AG_CARD --> AG_PHASE
        AG_CARD --> AG_OCC
    end

    subgraph META["Engine Meta State Projection"]
        MF_CL["feeds.HostClaude.phase"]
        MF_OC["feeds.ServerOpenCode.phase"]
        MF_AG["feeds.HostAntigravity.phase (stored card only)"]
        M_STATE["engine.meta._state"]
        M_AGY["[BUG 6] engine.meta._agy_state (reads work indirectly via facts.occupied; line 1871 short-circuits owner=gone -> ended; stale row.phase overrides fresh card)"]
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

    %% Caller Path 2: seat info & claude status (NO edge from C_INFO to OC_PHASE)
    C_INFO -->|"cc-"| CL_INFO
    C_INFO -->|"agy-"| AG_INFO
    C_INFO -->|"ses_ (inline reader, bypasses wait_phase)"| OC_INFO_READ
    C_CSTAT -->|"reads _read_turn; outputs TurnEnd.word JSON"| CL_TURN
    C_CSTAT -.-> TEW
    CL_WAIT -.-> TEW

    %% Shared oracle routing
    ST -->|"cc-"| CL_TURN
    ST -->|"ses_"| OC_TURN
    ST -->|"agy-"| AG_TURN

    %% Caller Path 3: Engine Meta (NO edges to CL_PHASE or OC_PHASE)
    C_META --> M_STATE
    C_MBUSY -->|"cc- feeds.claude.session (card_of)"| CL_BUSY
    C_MBUSY -->|"ses_ /api/session/active only (skips shells & watches)"| OC_RAW
    C_MBUSY -->|"agy- stored card (updates busy & facts only, not row.phase)"| AG_CARD
    MF_CL --> ST
    MF_OC --> ST
    MF_AG -->|"passes stored card to turn_end"| AG_CARD
    MF_AG --> ST

    %% Caller Path 4: Standing & Switchboard (NO edges from C_STAND to CL_PHASE or OC_PHASE)
    C_STAND -->|"cc- raw host state (own liveness rules)"| CL_RAW
    C_STAND -->|"ses_ & [BUG 5] agy- hits OpenCode GET -> 404 false gone"| OC_RAW
    C_SB -->|"Watches._facts reads Meta + _native calls collection"| C_META
    C_SB --> AG_COLL
    C_SB -->|"return_lanes._snapshot calls _turn_end (no agy- identity branch)"| ST
    C_SB -->|"death.stalled: cc-/ses_ via RelayRuntime; agy- returns None"| M_STATE
```

---

## 2. Antigravity / Neon Decision Split (`antigravity.phase()` Exact Branch Order vs. Callers)

This zoom-in shows the exact branch ordering inside `scripts/claude_headless/antigravity.py:phase` (`:274–320`) and how callers diverge on the same record:

```mermaid
flowchart LR
    REC["Host record + Delivery report"] --> P1{"1. owner in (owned, gone) & durability == verified? (:276)"}
    P1 -->|"No"| OUT_UNK1["phase = unknown"]
    P1 -->|"Yes"| P2{"2. terminal_error or native_model_mismatch? (:278-281)"}
    P2 -->|"Yes"| OUT_ATT1["phase = attention"]
    P2 -->|"No"| P3{"3. [BUG 2] Any current-turn required delivery in (incomplete, unknown, compacted)? (:282-285)"}
    P3 -->|"Yes (BEFORE live work!)"| OUT_ATT2["phase = attention (masks running & waiting!)"]
    P3 -->|"No"| P4{"4. owner == gone? (:286-295)"}
    P4 -->|"Yes"| P4B{"all settled + no protocol_unknown_reason + choices verified?"}
    P4B -->|"Yes"| OUT_DONE1["phase = done"]
    P4B -->|"No"| OUT_ATT3["phase = attention (unsettled gone)"]
    P4 -->|"No (owner == owned)"| P4C{"5. protocol_unknown_reason OR (setup_complete & not choices.verified)? (:296-299)"}
    P4C -->|"Yes (BEFORE live work!)"| OUT_UNK_PROTO["phase = unknown (masks running & waiting!)"]
    P4C -->|"No"| P5{"6. state starting/registered/initializing OR own_turn == running? (:300-303)"}
    P5 -->|"Yes"| OUT_RUN["phase = starting / running"]
    P5 -->|"No"| P6{"7. [BUG 7] tasks.items OR wake_pending is True OR fully_idle is False? (:304-306)"}
    P6 -->|"Yes"| OUT_WAIT["phase = waiting"]
    P6 -->|"No"| P7{"8. pending_inputs non-empty? (:307-309)"}
    P7 -->|"Yes & active_response"| OUT_RUN2["phase = running"]
    P7 -->|"Yes & no active_response"| OUT_UNK2["phase = unknown"]
    P7 -->|"No"| P8{"9. observation_pending / required_incomplete / delivery.complete / settled? (:310-320)"}
    P8 -->|"all settled"| OUT_DONE2["phase = done"]
    P8 -->|"required_incomplete & final_response"| OUT_ATT4["phase = attention"]
    P8 -->|"else"| OUT_UNK3["phase = unknown"]

    %% How callers diverge on the same record
    OUT_ATT2 --> SPLIT_WAIT["oc_agy.wait & wait_turn: checks private _live_work(record) -> keeps waiting (exit 2 at max)"]
    OUT_ATT2 --> SPLIT_TURN["oc_agy._turn_end & seat_turn.turn_end: returns attention verbatim (hides live work)"]
    OUT_ATT2 --> SPLIT_INFO["oc_agy.info: dumps raw JSON (own_turn=idle, tasks=[], fully_idle=false) with NO verdict -> single-sample trap"]
    OUT_ATT2 --> SPLIT_META_ATT["Runtime.card -> socket_occupied -> Meta._agy_state: maps attention + occupied!=False -> busy"]
    OUT_DONE1 --> SPLIT_META["Meta._agy_state (:1871): owner==gone & not busy short-circuits BEFORE occupied/phase -> ended for settled, crashed & unverified gone"]
    OUT_ATT3 --> SPLIT_META
    OUT_WAIT --> SPLIT_META2["Runtime.card (:1531): busy=False for phase=waiting; Meta._busy_now leaves stale row.phase UNREAD -> UNKNOWN"]
```

---

## 3. Verified Live Gaps, Splits, and Competing Predicates (at `4586c519`)

### 3.1 Seven Verified Live Gaps

| # | Defect / Split | Exact Location (`4586c519`) | Today's Behavior |
|---|---|---|---|
| **1** | **`TurnEnd.word` erases `waiting` → `"running"` (+ Claude `native_wake_pending`)** | `scripts/seat_turn.py:62-64`, `oc_claude.py:102-105, 373-377, 440, 1456`, `oc_doorbells.py:890` | `oc.sh claude status`, `oc_claude.wait`, and `oc_doorbells` project `turn.word`, hiding `waiting` inside `"running"`. In addition, `oc_claude._read_turn` promotes `background_tasks`/`watches` to `"waiting"` but leaves `native_wake_pending` as `"running"` (unlike `oc_claude_view.status_token`, which displays `"bg-wait"`). |
| **2** | **`antigravity.phase()` masks live work behind `attention` and `unknown`** | `scripts/claude_headless/antigravity.py:282-285, 296-299` vs. `scripts/oc_agy.py:552-564, 734, 822` | Current-turn compacted/incomplete required deliveries return `"attention"` (`:282-285`) and `protocol_unknown_reason` / unverified `choices` return `"unknown"` (`:296-299`) *before* checking `own_turn == "running"` or `waiting`. Only `oc_agy.wait`/`wait_turn` patch over `attention` via private `_live_work(record)`; `seat_turn.turn_end`, `oc_agy._turn_end`, `oc_agy.info`, `oc_view_research._settled`, and `Meta` stay masked. |
| **3** | **`oc_agy.info` raw JSON dump & divergent `oc_seat.cmd_info` (no unified CLI)** | `scripts/oc_agy.py:841-861`, `scripts/oc_seat.py:6536-6592` | No `oc.sh seat state` / `status` CLI exists. `cmd_info` produces three incompatible formats: raw JSON on `agy-` with no verdict, prose over `status()` on `cc-`, and an inline OpenCode reader that bypasses `wait_phase` (skipping `oc_inbox`, closing `idle` marker, and `owned_watches`, printing headline `idle` even when `own_shells` is non-empty, and silently swallowing `own_shells` exceptions). |
| **4** | **OpenCode shell-error fallthrough, 0-msg `"running"`, and wait-only `settle`** | `scripts/oc_seat.py:5639-5646, 5726-5734` | `wait_phase` catches any `own_shells` error and falls through to `"done"` instead of `"unknown"`, reports 0-message never-ignited sessions as `"running"`, ignores async child sessions, and strands the post-shell one-lap `settle` guard inside blocking `do_wait`. |
| **5** | **`oc_standing.read_session` & `return_lanes._snapshot` missing `agy-` (+ `death.stalled`)** | `scripts/oc_standing.py:64-118`, `scripts/engine/switchboard/return_lanes.py:1041-1076`, `death.py:140-159` | `oc_standing.read_session` (called by `keeper.py`, `seats/recover.py`, `seats/health.py`) checks only `cc-` (with bespoke rules where `draining` → `unknown`), then queries OpenCode `GET /api/session/{id}`, so live `agy-` seats hit 404 → false `"gone"`. `return_lanes._snapshot` lacks an `agy-` identity branch (`:1057-1068`), and `death.stalled` returns `None` for `agy-`. |
| **6** | **`Meta._agy_state` `owner == "gone"` short-circuit & `Meta._busy_now` stale `row["phase"]`** | `scripts/engine/meta/__init__.py:1078-1194, 1838-1880`, `antigravity.py:1514-1532` | `Meta.session` reads cached SQLite (no `--fresh`). `Meta._busy_now` reads OpenCode `/api/session/active` only (skipping shells/watches), Claude `card_of`/`is_busy` (omitting watches & `undelivered`), and Antigravity stored `Runtime.card` (no transcript observe, `busy` omits `waiting`), updating only `busy` & `facts` on indexed `agy-` rows — so stale `row["phase"] == "gone"` traps fresh live cards in `"ended"` (`:1871`) and stale `UNREAD` traps fresh `"waiting"`/`"done"` cards in `UNKNOWN` (`:1875`). And `:1871` (`owner == "gone" and not busy`) unconditionally short-circuits before `occupied` and `facts["phase"]`, collapsing settled, crashed, and unverified-absence `gone` seats into `"ended"`. |
| **7** | **Antigravity `tasks`, `wake_pending`, and unwired `Transcript.background_settlement`** | `scripts/claude_headless/antigravity.py:921-940, 1726-1731`, `agy_context.py:232-289, 357-358` | Non-`manage_task` tools (`run_command`, `schedule`, `invoke_subagent`) return early at `:921` and never touch `record['tasks']`. Any `manage_task(..., TaskId=...)` (including `kill`/`status`/`send_input`, `:924-929`) upserts `state='unknown'` into `tasks.items` with `coverage='unknown'`; only `manage_task(Action='list')` (`:934-939`) sets `coverage='complete'` (and `Stop(fullyIdle=True)` clears it). `wake_pending` is never set `True` anywhere in `antigravity.py`. Meanwhile `Transcript.background_settlement` (`agy_context.py:246-289`) already extracts native async starts and matching `SYSTEM_MESSAGE` completions into `entry['background_settlement']` without `antigravity.py` wiring them into `record['tasks']` or `wake_pending`. |

### 3.2 Four Competing Antigravity Predicates Today

| Predicate | Location | Invariant Enforced Today |
|---|---|---|
| **`antigravity.phase(record, delivery)`** | `scripts/claude_headless/antigravity.py:274-320` | Six-value lifecycle + delivery-integrity oracle (`starting`/`running`/`waiting`/`done`/`attention`/`unknown`); evaluates delivery compaction (`:282`) and `protocol_unknown_reason`/unverified `choices` (`:296`) ahead of live work. |
| **`oc_agy._live_work(record)`** | `scripts/oc_agy.py:552-564` | Private wait-loop rescue boolean (`owner=="owned"`, no `terminal_error`/`start_failure`, active `own_turn`/`active_response`/`wake_pending`/`fully_idle==False`/`tasks.items`); ignores `durability`, `pending_inputs`, `tasks.coverage`, and `delivery`. |
| **`oc_agy.socket_occupied(record)`** | `scripts/oc_agy.py:494-523` | Fail-closed writer-exclusion invariant (called by `Runtime.card`, `oc_preflight._agy_state_busy`, `oc_launch`, `oc_optimizer`, `oc_freeze`, `oc_seat`); stays `True` unless `owner=="gone"` carries matching checked `owner_evidence` (`process_absent=True`, `lock_held=False`) or `owner=="owned"` proves every work field positively empty (`own_turn=="idle"`, `tasks.coverage=="complete"` & `items==[]`, `wake_pending is False`, `fully_idle is True`). |
| **`Native.idle_blocker` / `oc_steer.agy_gate`** | `antigravity.py:1063-1081`, `oc_steer.py:1398-1442` | Send-admission gate (`only_if_idle`, `include_tasks=False`): deliberately returns `open` while own turn is idle and background tasks run (`waiting`), blocking only on `not_ready`, `own_turn`, `pending_inputs`, `wake_pending`, or `native_retry_active` (`include_tasks=True` adds background work for bounded close). |

---

## 4. Curated `opc-seat-lifecycle` Slice Inventory (36 Symbols · 16 Files)

The `opc-seat-lifecycle` beacon tag selects the **36** entry points, decision functions, competing predicates, and transcript/snapshot parsers that implement the architecture drawn above:

- **Shared oracle (`scripts/seat_turn.py`):** `TurnEnd`, `turn_end`
- **CLI routers & OpenCode (`scripts/oc_seat.py`):** `wait_phase`, `_turn_end`, `do_wait`, `cmd_wait`, `socket_wait`, `cmd_info`
- **Claude adapter & CLI (`scripts/oc_claude.py`, `scripts/claude_headless/catalog/rules.py`):** `_seat_phase_typed`, `_read_turn`, `status`, `wait`, `is_busy`
- **Antigravity/Neon adapter, host & competing predicates (`scripts/oc_agy.py`, `scripts/claude_headless/antigravity.py`, `scripts/claude_headless/agy_context.py`, `scripts/oc_steer.py`, `scripts/oc_preflight.py`):** `_turn_end`, `socket_occupied`, `_live_work`, `collection`, `wait`, `info`, `phase`, `Native.idle_blocker`, `Runtime.state`, `Runtime.card`, `Transcript.background_settlement`, `agy_gate`, `_agy_state_busy`
- **Socket note doorbells (`scripts/oc_socket_wait.py`, `scripts/oc_landing.py`):** `watch`, `read_landing`
- **Engine Meta, Switchboard & Standing (`scripts/engine/meta/__init__.py`, `scripts/engine/switchboard/watches.py`, `scripts/engine/switchboard/death.py`, `scripts/engine/switchboard/return_lanes.py`, `scripts/oc_standing.py`):** `Meta.session`, `Meta._busy_now`, `_state`, `_agy_state`, `Watches._facts`, `stalled`, `_snapshot`, `read_session`

*Out of `opc-seat-lifecycle` (thin pass-through wrappers, transport helpers, or downstream domain consumers):*
- *Thin pass-through wrappers / helpers reachable from the 36 tagged symbols:* `oc_seat.wait_any`, `oc_seat.own_shells`, `oc_seat.agy_session_rows`, `oc_claude._turn_end`, `oc_claude._busy_items`, `oc_claude.info`, `oc_agy.wait_turn`, `antigravity.work_status`, `catalog/rules.card_of`, `oc_client.oc_status`, `oc_client.oc_running_shells`, `oc_socket_wait.landed`, `oc_socket_wait.subagent_holders`, `oc_socket_wait.opencode_quick_child`, `feeds.HostClaude.phase`, `feeds.ServerOpenCode.phase`, `feeds.HostAntigravity.phase`, `watches.Watches._native`.
- *Downstream callers consuming `seat_turn` (outside core lifecycle definitions):* `oc_doorbells.py:890` (`TurnEnd.word`), `oc_claude_view.py:64-90` (`_turn_info`/`status_token`), `oc_view_research._settled` (`opc-boom`), `oc_ask.claude_answer` (single-input receipt reader).
