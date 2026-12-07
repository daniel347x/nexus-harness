# Seat lifecycle architecture

- **Beacon slice tag:** `opc-seat-lifecycle`
- **Contract:** P3 `[ap:Y1I5DT]` rev 2.5, W1; build record `[ap:BP7FXY]`. The stored-read foundation is commit `3cd4f633`; activation waits for `card1` in all three stores.
- **Scope:** How callers learn a seat's lifecycle, occupancy, or send-admission state across all three backends — Claude Code (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`) — converging on one deep lifecycle module (`scripts/seat_turn.py`) and one non-blocking CLI (`oc.sh seat state ‹id› [--json]`), while keeping writer-exclusion occupancy (`oc_agy.socket_occupied`) and send-admission gating (`antigravity.idle_blocker` / `oc_steer.agy_gate`) cleanly separated as distinct invariants.

## Key

- **Single deep lifecycle module (`scripts/seat_turn.py`):** One frozen `TurnEnd(phase, error, reasons, evidence, owner, resumable, delivery_attention)` verdict (`live` property derived from `LIVE_PHASES`), one typed handle resolver (`seat_turn.read_state`), one JSON projection (`seat-state/1` via `state_dict`), and one canonical Line 1 headline (`format_state_line`).
- **Primary CLI (`oc.sh seat state ‹id› [--json]`):** Non-blocking stored-card verdict across the three runtimes (exit `0` for known phases including `gone`, `5` for `unknown`, `1` for `HandleError`). `read_state` reaches `turn_end`, then `session_card.phase` and the predicates; no caller-side backend phase adapter remains. Info adds secondary diagnostics, never a second phase decision.
- **One wait loop:** `seat_turn.follow` yields the current card and new versions, holding through `changes`. The five wait owners retain their presentation and collection rules. Empty holds refresh read-path writer age and check Manager doorbells without inventing heartbeat versions. OpenCode terminal message evidence is read once for accounting and completion identity, not for phase.
- **Claude collection failure:** a card that says `done` keeps that phase when its final receipt cannot be read. The wait reports an `unknown` collection outcome at its existing deadline, not a phase of its own (Conductor -003's ruling in `[ap:BP7FXY]`, implementation `6e0042e3`).
- **Three distinct Antigravity invariants:** (1) lifecycle (`antigravity.phase`), (2) writer-exclusion occupancy (`oc_agy.socket_occupied`), and (3) send-admission gating (`antigravity.idle_blocker` + `has_background_work`).
- **Stored lifecycle seam (`card/1`, P2 [ap:DSXMTG] §3):** the Claude Catalog's `cards.derive` stores
  `card_writer.claude_card` under `card1` (`CARD_FORMAT` 3, one background restage); the Neon publisher already
  stores `card_writer.neon_card`. Readers add the core's shared tick age after their durability fence, never in the
  store. `session_card.from_claude_row` accepts either the stored `cards` row or the flat Catalog body with
  `version`, `record_rowid`, `session_rowid`, `resident` and `settled_at`. Both stored adapters preserve writer age:
  stale or stalled reads are `unknown`, not stale idle. This is the additive H2.1-wire landing, not yet a replacement
  of every caller below. The Neon `work_status` phase switch and deletion of its old oracle wait for H2's activation
  and H2.3's absent-process amendment ([ap:W43TUI]).

---

## 1. Unified End-to-End 3-Backend / Caller Architecture (After P22)

```mermaid
flowchart TD
    subgraph CALLERS["Shared Lifecycle Adapters with Caller-Specific Freshness and Projections"]
        direction TB
        C_STATE["oc.sh seat state id --json (oc_seat.cmd_state: primary non-blocking CLI)"]
        C_INFO["oc.sh seat info id (one lifecycle headline via read_state + secondary diagnostics)"]
        C_WAIT["oc.sh seat wait (oc_seat.cmd_wait: blocking 0/2/4/5/9)"]
        C_SWAIT["oc_seat.socket_wait (--socket ap:JOB)"]
        C_CSTAT["oc.sh claude status (oc_claude.status: real phase, no .word)"]
        C_META["oc.sh meta session id --fresh (Meta.session) & Meta._busy_now"]
        C_STAND["oc_standing.read_session (keeper, seats/recover, seats/health, hand-over --to agy-)"]
        C_SB["Switchboard (Watches._facts / _native, return_lanes._snapshot; death.stalled agy- deferred)"]
        C_PRE["oc_preflight (prior_session & other_busy_conductors; _agy_state_busy DELETED)"]
        C_STEER["oc_steer.agy_gate & oc_ask (send-admission callers)"]
        C_AWAIT["oc_ask.wait_agy: exact question receipt and stored reply"]
        C_QWAIT["oc_steer.agy_queue: local route authority and send gate"]
    end

    subgraph ORACLE["Single Deep Lifecycle Module (scripts/seat_turn.py)"]
        RS["seat_turn.read_state (typed handle resolution, zero prose match, zero OpenCode list fetch)"]
        ST["seat_turn.turn_end: card/1, plus stored evidence"]
        FO["seat_turn.follow(session, deadline): one held version loop"]
        FEEDS["Host Reader held feeds:<br/>Claude changes(wait), Neon changes(hold_ms)"]
        PURE["session_card.phase and predicates;<br/>rules.reading(card, watched=n) for Program Core's watch fact"]
        TE["TurnEnd (phase, live, owner, resumable, delivery_attention, error, reasons, evidence; .word DELETED)"]
        FMT["seat_turn.state_dict & format_state_line (seat-state/1 JSON + canonical Line 1)"]
        RS --> ST
        ST --> PURE --> TE
        TE --> FMT
    end

    subgraph SOCKET["Socket Note / Doorbell Landing (Orthogonal to Native Phase)"]
        SW_WATCH["oc_socket_wait.watch (Case 3 ID-less subagents)"]
        SW_OC["oc_socket_wait.opencode_quick_child (Case 2)"]
        LAND["oc_landing.read_landing (## Result / ## PARTIAL / ## Continuation)"]
        SW_WATCH --> LAND
    end

    subgraph CLAUDE["Backend 1: Claude Code (cc-)"]
        CL_WAIT["oc_claude.wait (uses TurnEnd.phase directly; 0/2/4/5/9 intact)"]
        CL_TURN["Reader: Catalog session(fields=card), flat row unchanged;<br/>stored record, receipt and recovery for evidence"]
        CL_RULES["catalog/rules.is_busy, is_waiting & card_of (Meta card busy & waiting parity)"]
        CL_WAIT --> FO
        CL_TURN --> PURE
    end

    subgraph OPENCODE["Backend 2: OpenCode (ses_)"]
        OC_WAIT["oc_seat.do_wait: terminal accounting and final text"]
        OC_TURN["Store.reader: Meta facts.card1 and recorded watch count"]
        OC_PHASE["index.session_changes; autocommit data_version every 0.5 s;<br/>stale or unindexed only: one shared writer observation"]
        OC_WAIT --> FO
        OC_TURN --> PURE
    end

    subgraph AGY["Backend 3: Antigravity / Neon (agy-) — 3 Distinct Invariants (_live_work DELETED)"]
        AG_WAIT["oc_agy.wait & wait_turn: socket collection or exact turn reply"]
        AG_COLL["oc_agy.collection (called after done: delivery + landing + attribution; refuses result_required=false)"]
        AG_TURN["Reader: stored Neon card and held changes;<br/>select, receipt and turn_reply for terminal evidence"]
        AG_STATE["antigravity.Runtime.state & Runtime.hook (transcript observe + receipts + post-handler reconcile_background_tasks)"]
        AG_BG["agy_context.Transcript.background_settlement + task_completion -> Native.reconcile_background_tasks (populates record.tasks & wake_pending)"]
        AG_CARD["antigravity.Runtime.card (stored-only; carries reconciled tasks, wake_pending, delivery_attention, occupied)"]
        AG_PHASE["Invariant 1 — Lifecycle: work_status calls _phase_with_flags (phase is a phase-only wrapper)"]
        AG_OCC["Invariant 2 — Writer Exclusion: oc_agy.socket_occupied (fail-closed owner_evidence & empty work)"]
        AG_GATE["Invariant 3 — Send Admission: antigravity.idle_blocker & has_background_work (shared by Native.idle_blocker 1-line delegate & oc_steer.agy_gate; admits waiting)"]

        AG_WAIT --> FO
        AG_WAIT --> AG_COLL
        AG_COLL --> LAND
        AG_TURN --> PURE
        AG_STATE --> AG_BG
        AG_STATE --> AG_PHASE
        AG_CARD --> AG_PHASE
        AG_CARD --> AG_OCC
        AG_STATE -.->|"Native.idle_blocker 1-line delegate"| AG_GATE
    end

    subgraph META["Engine Meta State Projection"]
        MF_CL["feeds.HostClaude.phase"]
        MF_OC["feeds.ServerOpenCode.phase & shells()"]
        MF_AG["feeds.HostAntigravity.phase (stored card)"]
        M_END["feeds._ended (non-interrupted error becomes failed; other phases retained)"]
        M_STATE["engine.meta._state"]
        M_AGY["engine.meta._agy_state (gone+occupied -> busy; gone+done -> ended; gone+attention -> attention; owned+attention -> attention; waiting preserved)"]
        M_STATE --> M_AGY
    end

    %% Primary lifecycle reads use shared adapters; projections and admission remain distinct
    C_STATE --> RS
    C_INFO --> RS
    C_CSTAT --> ST
    C_WAIT -->|"cc-"| CL_WAIT
    C_WAIT -->|"ses_"| OC_WAIT
    C_WAIT -->|"agy-"| AG_WAIT
    C_WAIT -->|"--socket"| C_SWAIT
    C_SWAIT -->|"Case 1"| C_WAIT
    C_SWAIT -->|"Case 2"| SW_OC
    C_SWAIT -->|"Case 3"| SW_WATCH

    ST -->|"cc-"| CL_TURN
    ST -->|"ses_"| OC_TURN
    ST -->|"agy-"| AG_TURN
    C_AWAIT --> FO
    C_QWAIT --> FO
    FO -->|"initial card, then new versions"| ST
    FO --> FEEDS
    FO -->|"OpenCode component"| OC_PHASE

    %% Standing, Preflight, Steer & Switchboard
    C_STAND -->|"all 3 backends via TurnEnd.phase/owner/resumable"| ST
    C_PRE -->|"agy- busy = turn_end + socket_occupied"| ST
    C_PRE --> AG_OCC
    C_STEER --> AG_GATE
    C_SB -->|"return_lanes._snapshot (3-backend identity)"| ST
    C_SB -->|"Watches._facts / _native"| C_META
    C_SB --> AG_COLL

    %% Meta fresh & cached paths
    C_META --> M_STATE
    C_META -->|"fresh: feed.phase plus separate feed.session, then Meta vocabulary"| M_END
    C_META -->|"batch _busy_now: agy- card refreshes phase+facts"| AG_CARD
    C_META -->|"batch _busy_now: ses_ active+shells+watches"| MF_OC
    C_META -->|"batch _busy_now: cc- card is_waiting+watches"| CL_RULES
    MF_CL --> ST
    MF_OC --> ST
    MF_AG --> AG_CARD
    MF_AG -->|"turn_end(record=card); no live state observation"| ST
    ST --> M_END
    M_END --> M_STATE
```

---

## 2. `_phase_with_flags` decision tree and background-task wiring

```mermaid
flowchart LR
    subgraph OBS["Transcript + Hook Reconciliation (Runtime.hook post-handler & Runtime.state)"]
        TR["agy_context.Transcript.observe (background_settlement + task_completion)"] --> REC_BG["Native.reconcile_background_tasks (runs AFTER hook handlers; updates record.tasks & wake_pending)"]
        MT["observe_other_boundary manage_task (filters terminal rows; preserves unknown)"] --> REC_BG
        ST_HOOK["Stop hook (fullyIdle=True records fully_idle_step, clears tasks & wake_pending=False)"] --> REC_BG
    end

    REC_BG --> P1{"1. owner in (owned, gone) & durability == verified?"}
    P1 -->|"No"| OUT_UNK1["unknown"]
    P1 -->|"Yes"| P2{"2. terminal_error or native_model_mismatch?"}
    P2 -->|"Yes"| OUT_ATT1["attention"]
    P2 -->|"No"| P3{"3. owner == gone? (history is never live work)"}
    P3 -->|"Yes & all settled + no bad delivery + choices ok"| OUT_DONE1["done (owner=gone)"]
    P3 -->|"Yes & unsettled / bad delivery"| OUT_ATT2["attention (owner=gone, GONE_UNSETTLED_REASON)"]
    P3 -->|"No (owner == owned)"| P4{"4a. own_turn == running?"}
    P4 -->|"Yes"| OUT_RUN["running (delivery_attention=bool(bad))"]
    P4 -->|"No"| P4B{"4b. tasks.items or wake_pending or fully_idle == False?"}
    P4B -->|"Yes"| OUT_WAIT["waiting (delivery_attention=bool(bad))"]
    P4B -->|"No"| P4C{"4c. active_response?"}
    P4C -->|"Yes"| OUT_RUN
    P4C -->|"No"| P4D{"4d. clean starting without protocol or start failure?"}
    P4D -->|"Yes"| OUT_START["starting (delivery_attention=bool(bad))"]
    P4D -->|"No"| P5{"5. Post-work faults? (bad delivery -> attention; protocol_unknown / unverified choices / pending_inputs -> unknown)"}
    P5 -->|"bad current-turn delivery"| OUT_ATT3["attention"]
    P5 -->|"protocol_unknown / unverified choices / pending_inputs"| OUT_UNK2["unknown"]
    P5 -->|"None"| P6{"6a. observation_pending?"}
    P6 -->|"Yes"| OUT_UNK3["unknown"]
    P6 -->|"No"| P6B{"6b. required_incomplete?"}
    P6B -->|"Yes, with final_response"| OUT_ATT4["attention"]
    P6B -->|"Yes, without final_response"| OUT_UNK3
    P6B -->|"No"| P6C{"6c. delivery complete?"}
    P6C -->|"No"| OUT_UNK3
    P6C -->|"Yes"| P6D{"6d. final_response and own_turn idle and tasks complete and empty and wake_pending False and fully_idle True?"}
    P6D -->|"Yes"| OUT_DONE2["done (owner=owned)"]
    P6D -->|"No"| OUT_UNK3

    %% Consumers preserve evidence but expose different observation policies and vocabulary
    OUT_WAIT --> ALL_CALLERS["Lifecycle adapters share this decision tree; Meta cards can lag live observation and apply their own vocabulary"]
    OUT_RUN --> ALL_CALLERS
    OUT_ATT1 --> META_OWNED["Meta._agy_state (owned): attention -> attention (Bug-2 occupied mask DELETED)"]
    OUT_ATT3 --> META_OWNED
    OUT_ATT2 --> META_GONE["Meta._agy_state (gone): occupied!=False -> busy; done -> ended; attention -> attention"]
    OUT_DONE1 --> META_GONE
```

---

## 3. Three Distinct Antigravity Invariants

| Invariant | Location | Authority |
|---|---|---|
| **1 · Lifecycle (`_phase_with_flags`)** | `scripts/claude_headless/antigravity.py` | Six-value decision (`starting`/`running`/`waiting`/`done`/`attention`/`unknown`) used by `work_status` for state and cards, and by the phase-only wrapper `phase`. Ownership, durability, terminal faults and gone-owner settlement precede owned live work. `own_turn=="running"` precedes background waiting, which precedes `active_response`; post-work delivery/protocol faults follow live work. |
| **2 · Writer exclusion (`oc_agy.socket_occupied`)** | `scripts/oc_agy.py` | Fail-closed occupancy. Gone-owner release needs matching generation, run directory and process witness, with `process_checked`, `process_absent=True` and `lock_held=False`. Owned-idle release needs an idle own turn, no active response, positively empty pending inputs and pending message UUIDs, complete empty tasks, no wake and `fully_idle=True`. Lifecycle done alone proves neither release nor process exit. |
| **3 · Send Admission (`antigravity.idle_blocker` & `has_background_work`)** | `scripts/claude_headless/antigravity.py`, `scripts/oc_steer.py` | Shared send-admission gate (`only_if_idle`, `include_tasks=False`): admits steers while own turn is idle and background tasks run (`waiting`), blocking only on `not_ready`, `own_turn`, `active_response`, `pending_inputs`, `wake_pending`, or `native_retry_active` (`include_tasks=True` adds, for bounded close, a retained native `schedule` call (`schedule`: its timer or cron starts turns by itself after `fullyIdle`) and background work). `Native.idle_blocker` is a 1-line delegate. |

---

## 4. Lifecycle slice and hydration entry points

The topic covers entry points, lifecycle decisions, occupancy/send gates and evidence parsers. The original core has 35 symbols; scoped hydration adds handle resolution, vocabulary translation, native collection and ownership evidence without tagging every helper:

- **Shared oracle (`scripts/seat_turn.py`):** `TurnEnd`, `card`, `changes`, `follow`, `turn_end`, `_card_turn`, `read_state`
- **CLI routers & OpenCode (`scripts/oc_seat.py`):** `do_wait`, `cmd_wait`, `socket_wait`, `cmd_state`, `cmd_info`; `wait_phase` and `_turn_end` are deleted.
- **Claude adapter & CLI (`scripts/oc_claude.py`, `scripts/claude_headless/catalog/rules.py`):** `_read_turn` is a thin central-verdict delegate, `status`, `wait`, `is_busy`, `is_waiting`; `_turn_end` is deleted and `_seat_phase_typed` is no longer called from a read.
- **Antigravity/Neon adapter, host & invariants (`scripts/oc_agy.py`, `scripts/claude_headless/antigravity.py`, `scripts/claude_headless/agy_context.py`, `scripts/oc_steer.py`):** `socket_occupied`, `collection`, `wait`, `wait_turn`, `idle_blocker`, `Native.reconcile_background_tasks`, `Runtime.state`, `Runtime.card`, `Transcript.background_settlement`, `agy_gate`, `owner_evidence`, `Native.exited`, `Runtime.reconstruct`; the caller's `_turn_end` is deleted.
- **Socket note doorbells (`scripts/oc_socket_wait.py`, `scripts/oc_landing.py`):** `watch`, `read_landing`
- **Engine Meta, Switchboard & Standing (`scripts/engine/meta/__init__.py`, `scripts/engine/meta/feeds.py`, `scripts/engine/switchboard/watches.py`, `scripts/engine/switchboard/death.py`, `scripts/engine/switchboard/return_lanes.py`, `scripts/oc_standing.py`):** `Meta.session`, `Meta._busy_now`, `_state`, `_agy_state`, `_ended`, `Watches._facts`, `Watches._native`, `stalled`, `_snapshot`, `read_session`
- **Operator-run measurement entry points (`scripts/lifecycle_probes/`):** `claude_probe.Probe.run`, `claude_probe.main`, `neon_probe.main`, `opencode_probe.census` and `opencode_probe.run_probe` also carry this tag. These explicitly invoked commands measure probe lifecycles and read-only fleet counts across host metrics epochs; they are not additional resident lifecycle owners. The Claude probe measures an owned Haiku launch or native reattachment through idle follow-up and normal close; the native Neon watch defaults to 5 s process observations and 30 s host observations and follows host incarnation changes while its close uses the supplied execution id; OpenCode observations follow an explicit two-turn timeline and deletion of the id that probe allocated.

*Out of `opc-seat-lifecycle` (thin pass-through wrappers, secondary diagnostic formatters, or transport helpers):*
- *Unbeaconing / deleted symbols:* `oc_agy._live_work` (deleted), `oc_preflight._agy_state_busy` (deleted; `oc_preflight.py` leaves the slice), `TurnEnd.word` (deleted), `oc_claude._seat_phase` (deleted), `oc_agy.info` (untagged secondary formatter matching untagged `oc_claude.info`), `Native.idle_blocker` (1-line delegate to `antigravity.idle_blocker`).
- *Thin helpers / adapters:* `seat_turn.state_dict`, `seat_turn.format_state_line`, `antigravity.phase`, `antigravity.work_status`, `antigravity.has_background_work`, `catalog/rules.card_of`, `oc_seat.wait_any`, `oc_seat.own_shells`, `oc_seat.agy_session_rows`, `oc_claude._turn_end`, `oc_claude._busy_items`, `oc_claude.info`, `oc_agy.wait_turn`, `oc_agy.info`, `feeds.HostClaude.phase`, `feeds.ServerOpenCode.phase`, `feeds.ServerOpenCode.shells`, `feeds.HostAntigravity.phase`.

## Evidence qualifications

- Lifecycle `done`, an attributed socket Result, writer release and OS resource reclamation are four separate facts. Native exit waits for output readers, releases the owner lock and stores ownership evidence; reconstruction rechecks the same process and lock without replaying uncertain input. Historical Q4 standing Neon records carry `labels.standing_role` and `labels.result_required='false'` without a `result_boundary`, so `oc_agy.collection` still refuses them; readers use receipts or `turn_reply` instead. New standing/background Neon launches, tenures and resume/load generations are now forbidden by `background_seat_policy`; ordinary program work and the human primary Manager are unchanged.
- Native background parsing prefers typed fields but has explicit anchored English-text fallbacks for task starts and completions. Pending wake is derived from transcript step ordering and the Stop frontier. The phase decision is typed over retained facts; its entire evidence chain is not an independent deterministic runtime API.
- Fresh Meta is not a universal parity promise with `seat state`: single fresh Neon session reads select its stored card twice, batch refresh selects once per id, and neither observes live transcript state. `_ended` translates recorded non-interruption errors to `failed`; Meta then applies its operational vocabulary. Multiple reads are not an atomic snapshot.
- `read_landing` intentionally parses exact report headings outside code fences. That is authored artifact evidence, not accidental prose used as a native process signal. A collected PARTIAL can leave contract work owed.
- Polling owners, rates and idle fan-out are documented separately in [Host callers](opc-host-callers.md).
