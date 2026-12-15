# Seat lifecycle architecture

- **Beacon slice tag:** `opc-seat-lifecycle`
- **Current committed Before (`d2/part2` `b39b91edf`, tree `42aef8e7a5ab37686349bfc4be84aaceb4177b3e`):** Unit 2 2b/2c built the first-class `sessions` state writers (`scripts/engine/state/sessions.py`), three-value OS process oracle (`scripts/engine/state/process.py`), static extension registry (`CoreExtensions` / `load_extension_fillers` for `X1–X10, X12–X15`; `X11` core; **no `X16`/`X17` or F8 tables yet**), and read-only `Room` I-4 (`scripts/engine/room.py`); Unit 8 8c deleted `scripts/engine/meta/*` and legacy `scripts/engine/seats/*` (keeping only `seats/__init__.py` and `seats/forks.py`). See §0 below for this committed Before; §1–§4 retain the pre-cutover `seat_turn` / `session_card` / host `card/1` baseline (noting `subgraph META` in §1 and `engine/meta/*` entries in §4 are deleted on `d2/part2`).
- **Prior contract baseline (§1–§4):** P3 `[ap:Y1I5DT]` rev 2.5, W1; build records `[ap:BP7FXY]`, `[ap:1NTTH4]`, and `[ap:BQENZD]` (P3 W1+W2 landed on `main` after `card1` went live in all three stores alongside H2 and E2.1).
- **Scope:** How callers learn and mutate a seat's lifecycle, occupancy, or send-admission state across all three backends — Claude Code (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`) — covering both the committed `d2/part2` core state-writer/Room/OS-process seam (§0) and the surviving `seat_turn.py` / `session_card.py` / host `card/1` seam (§1–§4).

---

## 0. Current committed Before (`d2/part2` `b39b91edf`): `engine.state.sessions`, `read_process`, `CoreExtensions`, and `Room` I-4

At `b39b91edf`, core session birth, seating, stop, close, generation advance, spawn/output commit, and socket declaration live in `scripts/engine/state/sessions.py` over `engine.sqlite3`'s 41-column `sessions` table (9 secondary indexes; `STATE_SCHEMA` in `scripts/engine/state/schema.py`), backed by `scripts/engine/state/process.py` (`read_process`: `alive | gone | not known` over `/proc/<pid>/stat` + kernel `boot_id`), `CoreExtensions` (`VALID_EXTENSION_INTERFACES = X1..X10, X12..X15`, `extension_fillers = []` in `config/field_ownership.toml`), and strictly read-only `Room` I-4 (`scripts/engine/room.py`). `sessions.next_generation` advances generation only and does not alter `program` or `socket`; `sessions.stop` checks Keep in-transaction via `Room(tx.store).marks(kind="keep", subject=f"program:{held_program}", tx=tx)` before quick-lead auto-seal; `sessions.declare_socket` writes `socket` once (`WHERE socket IS NULL`) with no extension hook yet. **No `X16` archive fence, `X17` reopen gate, or F8 archive table exists at `b39b91edf`** (unimplemented After; full Store/state/Keep details in [data map](opc-data-map.md)).

```mermaid
flowchart LR
    subgraph STATE_WR["scripts/engine/state/sessions.py (@ b39b91edf · NO X16/X17)"]
        PRE["pre_effect_start (OpenCode)<br/>F1/X1 on manager_fork · X12(pre_effect) · X1"]
        START["start (41 core cols)<br/>F1/X1 on Claude &amp; manager_fork · core X11 ·<br/>X12(start/outcome) · X1(gate/record) ·<br/>post_create_refusal_mode → closed row + X6 + X12"]
        SEAT["seat (5 authority cases, CAS)<br/>core X11 protected · X12(session_fence) ·<br/>first_input · carries · gone: ring · optional X6 · X2"]
        STOP["stop (no-timeout level wait on passing covers)<br/>seal_write_modules() on done · already-covered no-op first ·<br/>CAS covered_seq · set_stance · quick-lead Room.marks(keep, tx=tx) → seal ·<br/>close/close_on_done → X6 · owes_work → X5"]
        CLOSE["request_close (4 actors, expect_seat CAS) /<br/>close_failed_start ('claude-host') → X6"]
        NGEN["next_generation (Claude/Neon CAS; program/socket unchanged)<br/>F1/X1 on Claude · drain/boot_id proof · X11 · carries · X1"]
        HOST_WR["record_process (never writes boot_id) ·<br/>clear_run_scope_after_drain · record_output (X13) ·<br/>confirm_model · clear_model · declare_socket (CAS NULL; no hook)"]
    end

    subgraph ORACLE_D2["OS Process Oracle &amp; Read-Only Room I-4 (@ b39b91edf)"]
        PROC["engine.state.process.read_process<br/>/proc/&lt;pid&gt;/stat + boot_id → alive | gone | not known"]
        ROOM["Room (scripts/engine/room.py · Store.reader)<br/>session · seat · seat_holders · open_sessions ·<br/>session_by_{prefix,label} · sessions_born · session_chain ·<br/>session_owes_work (delegates to state.sessions.owes_work) · trim_facts"]
        DB[("engine.sqlite3<br/>sessions (41 cols, 9 idx) · programs · messages · cutover")]
    end

    PRE & START & SEAT & STOP & CLOSE & NGEN & HOST_WR --> DB
    DB --> ROOM
    PROC --> ROOM
    PROC -.->|"_holder_cannot_act"| SEAT
```

---

## Key (pre-cutover `seat_turn` / `card/1` seam retained below)

- **Single orthogonal oracle (`scripts/session_card.py`):** `assess` keeps lifecycle, work, process presence, strict settlement and collection separate. `seat_turn.TurnEnd` and its headline consume that reading and the sole imported `LIVE_PHASES`; a non-live turn never implies settled. `ended_class` / `return_phase` give return consumers the same ended/live/unknown vocabulary.
- **Primary CLI (`oc.sh seat state ‹id› [--json]`):** Non-blocking stored-card verdict across Claude, OpenCode, and Antigravity (exit `0` for known phases including `gone`, `5` for `unknown`, `1` for `HandleError`). `read_state` reaches `turn_end`, then `session_card.phase` and the predicates; no caller-side backend phase adapter remains. It observes existing execution and does not start or stop it; Neon reads stored evidence without reconciliation or writes. `oc.sh seat info` calls `seat_turn.read_state` once, prints its canonical lifecycle headline after any independent OpenCode proxy observations, and delegates secondary diagnostics with `turn=turn`.
- **One wait loop:** `seat_turn.follow` yields the current card and new versions, holding through `changes`. The five wait owners retain their presentation and collection rules. Empty holds refresh read-path writer age and check Manager doorbells without inventing heartbeat versions. OpenCode terminal message evidence is read once for accounting and completion identity, not for phase.
- **Claude collection failure:** a card that says `done` keeps that phase when its final receipt cannot be read. The wait reports an `unknown` collection outcome at its existing deadline, not a phase of its own (Conductor -003's ruling in `[ap:BP7FXY]`, implementation `6e0042e3`).
- **Three distinct Antigravity invariants:** (1) lifecycle (`session_card.phase`, through `antigravity.work_status` at publication), (2) writer-exclusion occupancy (`oc_agy.socket_occupied`), and (3) send-admission gating (`antigravity.idle_blocker` delegating to `session_card.may_send`/`may_close`, plus `has_background_work`).
- **Stored lifecycle seam (`card/1`, P2 [ap:DSXMTG] §3):** the Claude Catalog's `cards.derive` stores
  `card_writer.claude_card` under `card1` (`CARD_FORMAT` 3, one background restage); the Neon publisher already
  stores `card_writer.neon_card`. Readers add the core's shared tick age after their durability fence, never in the
  store. `session_card.from_claude_row` accepts either the stored `cards` row or the flat Catalog body with
  `version`, `record_rowid`, `session_rowid`, `resident` and `settled_at`. Both stored adapters preserve writer age:
  stale or stalled reads are `unknown`, not stale idle. This is the additive H2.1-wire landing, not yet a replacement
  of every caller below. The Neon phase piece calls `session_card.phase(neon_card(...))` from `work_status` and deletes
  both `_phase_with_flags` and its phase-only wrapper. The 16 legacy readings ([ap:W43TUI], [ap:5LNKM2]) are confirmed
  and locked in P2 [ap:DSXMTG] rev 2.6 ([ap:FJWW5U]), and this piece goes live at H2's activation.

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
        C_SB["Switchboard (Watches._facts / _native, return_lanes._snapshot;<br/>death.stalled retains its private Neon branch)"]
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
        PURE["session_card.assess + LIVE_PHASES;<br/>owned watches promote done to waiting;<br/>strict settlement stays separate from turn_live"]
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
        AG_STATE["agy_reads.stored_state on the Reader (or the core with Reader off); never observes or reconciles"]
        AG_BG["agy_context.Transcript.background_settlement + task_completion -> Native.reconcile_background_tasks (populates record.tasks & wake_pending)"]
        AG_CARD["Stored Neon card publication: agy_reads.card_body (tasks, delivery, occupied and card1)"]
        AG_PHASE["Invariant 1 — Lifecycle: work_status → card_writer.neon_card → session_card.phase"]
        AG_OCC["Invariant 2 — Writer Exclusion:<br/>oc_agy.socket_occupied delegates from_neon_body + session_card.socket_occupied"]
        AG_GATE["Invariant 3 — Send Admission: idle_blocker -> session_card.may_send; oc_steer.agy_gate<br/>NEON_BG_PROMPT_SUPPORTED = True: idle turn + consumed inputs + bg work can admit with an open RPC;<br/>wake/retry/currency gates still apply; no bg work + open episode -> episode_open;<br/>Native.writer pre_write_gate is synchronous, after durable(), with 0 awaits before stdin.write"]
        AG_STOP["Runtime.hook: Stop alone changes a running own turn to idle;<br/>fullyIdle=False keeps bg work; CF-32 bounds qualified consumed receipts"]
        AG_OMIT["Omitted Stop: planner/PostInvocation alone leaves own_turn=running;<br/>final reply without Stop can mark unknown, never idle; no secondary completion owner"]
        AG_STALL["death.stalled Neon branch: stored card turn.state=in_progress + boundary_at.at;<br/>age at least max(2 min, HANG_MINUTES) diagnoses a stall, not death"]

        AG_WAIT --> FO
        AG_WAIT --> AG_COLL
        AG_COLL --> LAND
        AG_TURN --> PURE
        AG_BG --> AG_CARD
        AG_CARD -->|"stored phase and metadata"| AG_STATE
        AG_CARD --> AG_PHASE
        AG_CARD --> AG_OCC
        AG_STATE -.->|"Native.send -> idle_blocker delegate"| AG_GATE
        AG_STOP --> AG_CARD
        AG_OMIT --> AG_CARD
        AG_CARD --> AG_STALL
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
    C_STAND -->|"Room.session lifecycle; holder_exists vs resumable_holder"| C_META
    C_PRE -->|"agy- busy = turn_end + socket_occupied"| ST
    C_PRE --> AG_OCC
    C_STEER --> AG_GATE
    C_SB -->|"return_lanes._snapshot (3-backend identity)"| ST
    C_SB -->|"Watches._facts / _native"| C_META
    C_SB --> AG_COLL
    C_SB --> AG_STALL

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

## 2. One `card/1` phase function

`card_writer.neon_card` maps the stored execution, source and delivery facts;
`session_card.phase` alone decides their phase (P2 [ap:DSXMTG] rev 2.6 §3.3,
LOCK [ap:FJWW5U]). `work_status` keeps the legacy ready, error, reason and
delivery-attention fields, but no second phase tree. Under rev 2.6, P4 excludes
both absent processes and unknown owners (unknown owners fall to P6 `unknown`),
and P7 maps absent processes with non-closed episodes (including `episode.state
== 'none'`), unfinished turns/inputs/work/wakes, or permanent unknown work/wake
coverage to `attention`, while transient `observation_pending` falls through to
P9 `unknown` until part 1's observer completes. Background reconciliation runs
at native boundaries or in the owner-side observer, never on a read. A stale or
pending read projects `unknown` directly and computes no card.

```mermaid
flowchart TD
    Facts["Stored record, source and delivery"] --> Writer["card_writer.neon_card"]
    Writer --> Card["card/1"]
    Page["Reader CorePage age, added after the durability fence"] --> Card
    Card --> P1{"Writer stalled or behind; invalid format?"}
    P1 -->|"yes"| Unknown["unknown"]
    P1 -->|"no"| P2{"Forgotten?"}
    P2 -->|"yes"| Gone["gone"]
    P2 -->|"no"| P3{"Process starting?"}
    P3 -->|"yes"| Starting["starting"]
    P3 -->|"no"| P4{"Turn in progress (incl. runtime-started) and process not absent/unknown?"}
    P4 -->|"yes"| Running["running"]
    P4 -->|"no"| P5{"Recovery pending?"}
    P5 -->|"yes"| Recovering["recovering"]
    P5 -->|"no"| P6{"Process unknown; or unknown turn on a non-absent process?"}
    P6 -->|"yes"| Unknown
    P6 -->|"no"| P7{"Absent process with non-closed episode, unfinished turn/input/work/wake, or permanent unknown work/wake (not observation_pending)?"}
    P7 -->|"yes"| Attention["attention"]
    P7 -->|"no"| P8{"Task, wake, non-idle native work, input or open episode?"}
    P8 -->|"yes"| Waiting["waiting"]
    P8 -->|"no"| P9{"Work coverage or wake unknown (incl. transient observation_pending)?"}
    P9 -->|"yes"| Unknown
    P9 -->|"no"| P10{"Failed or interrupted episode; or faults?"}
    P10 -->|"yes"| Attention
    P10 -->|"no"| Done["done: resident or absent"]
```

---

### W1-F3 launch blocker and non-destructive observation faults

`Room.active_conductor_blocker(program, caller_session)` is the one active-Conductor launch guard: a total
7-rule predicate over the current open holder only. A retired tenure surfaces only in `retired_draining` and
never blocks; an active holder with `turn_live` or `socket_occupied` blocks; `(closed, False, True)` blocks;
`unknown` coverage, an unreadable store or a holder whose observation is not current returns `None` (fail
closed); and a caller that is this program's own Conductor holder returns `caller_is_holder`. The full
`lifecycle × turn_live × socket_occupied` matrix (36 cells) is covered by the P3a acceptance suite.
`watch.FORCED` and `watch.OPENCODE_ITEMS` no longer contain `work_unknown` (it stays in `STUCK`):
`default_for` routes it to the owner (or Dan for a Manager, a non-session subject or an unknown class with no
program), `judge` stores `deadline=None`, `_owner_words` names `oc.sh room session`/`oc.sh native status`, and
`final_abort` never aborts it. `session_card.may_close(mode='handover')` admits a retired Conductor's
lingering waits, stale retired own turn and compacted pre-invocation receipt while an active non-retired turn
remains protected; `Close.step` keeps `work_unknown` out of `mode='final'`.

## 3. Three Distinct Antigravity Invariants

| Invariant | Location | Authority |
|---|---|---|
| **1 · Lifecycle (`session_card.phase`)** | `scripts/session_card.py`, mapped by `scripts/claude_headless/card_writer.py` | The `card/1` first-match table above (P2 `[ap:DSXMTG]` rev 2.6). `work_status` delegates to it. Neither an absent process nor an unknown owner reads `running` (P4 -> P7 `attention` or P6 `unknown`); absent processes with non-closed episodes, unfinished turn/input/work/wake, or permanent unknown coverage/wake read `attention` while transient `observation_pending` falls through to P9 `unknown`; a failed idle episode can read `attention` while settled. Writer age and record currency are read-path facts, never stored heartbeats. |
| **2 · Writer exclusion (`oc_agy.socket_occupied`)** | `scripts/oc_agy.py` | Fail-closed occupancy. Gone-owner release needs matching generation, run directory and process witness, with `process_checked`, `process_absent=True` and `lock_held=False`. Owned-idle release needs an idle own turn, no active response, positively empty pending inputs and pending message UUIDs, complete empty tasks, no wake and `fully_idle=True`. Lifecycle done alone proves neither release nor process exit. |
| **3 · Send Admission (`antigravity.idle_blocker` & `session_card.may_send`)** | `scripts/session_card.py`, `scripts/claude_headless/antigravity.py`, `scripts/claude_headless/host.py`, `scripts/oc_steer.py` | Unified `only_if_idle` authority: `idle_blocker` delegates to `may_send` (or `may_close(mode='operator')` when `include_tasks=True`) over `neon_card`; `Native.writer()` rechecks synchronously after final `durable()`, with zero `await`s before `stdin.write(raw)` and pre-input `SendBusy` rollback. Claude delegates to `may_send(claude_card(...))`. With `NEON_BG_PROMPT_SUPPORTED = True`, an idle-turn Neon background wait with consumed inputs can admit despite an open RPC; wake, retry, readiness and card currency still gate it. `bg_rpc_open` remains only for an explicit false setting. No background work with an open episode refuses `episode_open`; unconsumed inputs refuse `pending_input` (including pre-H4 uncertainty). An in-progress own turn, not an open episode alone, refuses `own_turn`. `Native.idle_blocker` is deleted. |

A parked wait can therefore read lifecycle `waiting`, retain writer-exclusion occupancy,
and admit a Send. This is not the omitted-Stop case: `Runtime.hook`'s `Stop` is the only
hook that changes a running own turn to idle. Planner completion and `PostInvocation`
alone leave it running; a final ACP reply lacking Stop can make it unknown, not idle.
The observer reconciles retained evidence but supplies no secondary idle transition.
`engine.switchboard.death.stalled` still has a private Neon branch over stored
`turn.state` and wall-clock `boundary_at.at`, with the existing `max(2.0, HANG_MINUTES)`
minute threshold. Claude/OpenCode instead retain the conditional Relay probe.

---

## 4. Lifecycle slice and hydration entry points

The topic covers entry points, lifecycle decisions, occupancy/send gates and evidence parsers. The original core has 35 symbols; scoped hydration adds handle resolution, vocabulary translation, native collection and ownership evidence without tagging every helper:

- **Shared oracle (`scripts/seat_turn.py`):** `TurnEnd`, `card`, `changes`, `follow`, `turn_end`, `_card_turn`, `read_state`
- **CLI routers & OpenCode (`scripts/oc_seat.py`):** `do_wait`, `cmd_wait`, `socket_wait`, `cmd_state`, `cmd_info`; `wait_phase` and `_turn_end` are deleted.
- **Claude adapter & CLI (`scripts/oc_claude.py`, `scripts/claude_headless/catalog/rules.py`):** `_read_turn` is a thin central-verdict delegate, `status`, `wait`, `is_busy`, `is_waiting`; `_turn_end` is deleted and `_seat_phase_typed` is no longer called from a read.
- **Antigravity/Neon adapter, host & invariants (`scripts/oc_agy.py`, `scripts/claude_headless/antigravity.py`, `scripts/claude_headless/agy_context.py`, `scripts/oc_steer.py`):** `socket_occupied`, `collection`, `wait`, `wait_turn`, `work_status`, `idle_blocker`, `Native.reconcile_background_tasks`, `Runtime.state`, `Runtime.card`, `Transcript.background_settlement`, `agy_gate`, `owner_evidence`, `Native.exited`, `Runtime.reconstruct`; the caller's `_turn_end` is deleted, and lifecycle facts and the one phase function are `card_writer.neon_card` and `session_card.phase`.
- **Socket note doorbells (`scripts/oc_socket_wait.py`, `scripts/oc_landing.py`):** `watch`, `read_landing`
- **Engine Meta, Switchboard & Standing (`scripts/engine/meta/__init__.py`, `scripts/engine/meta/feeds.py`, `scripts/engine/switchboard/watches.py`, `scripts/engine/switchboard/death.py`, `scripts/engine/switchboard/return_lanes.py`, `scripts/oc_standing.py`):** `Meta.session`, `Meta._busy_now`, `_state`, `_agy_state`, `_ended`, `Watches._facts`, `Watches._native`, `stalled`, `_snapshot`, `read_session`
- **Operator-run measurement entry points (`scripts/lifecycle_probes/`):** `claude_probe.Probe.run`, `claude_probe.main`, `neon_probe.main`, `opencode_probe.census` and `opencode_probe.run_probe` also carry this tag. These explicitly invoked commands measure probe lifecycles and read-only fleet counts across host metrics epochs; they are not additional resident lifecycle owners. The Claude probe measures an owned Haiku launch or native reattachment through idle follow-up and normal close; the native Neon watch defaults to 5 s process observations and 30 s host observations and follows host incarnation changes while its close uses the supplied execution id; OpenCode observations follow an explicit two-turn timeline and deletion of the id that probe allocated.

*Out of `opc-seat-lifecycle` (thin pass-through wrappers, secondary diagnostic formatters, or transport helpers):*
- *Unbeaconing / deleted symbols:* `oc_agy._live_work` (deleted), `oc_preflight._agy_state_busy` (deleted; `oc_preflight.py` leaves the slice), `TurnEnd.word` (deleted), `oc_claude._seat_phase` (deleted), `oc_agy.info` (untagged secondary formatter matching untagged `oc_claude.info`), `Native.idle_blocker` (deleted; `Native.send` calls `antigravity.idle_blocker`, which delegates to `session_card.may_send`/`may_close`), `oc_seat.wait_phase` / `oc_seat._turn_end` / `oc_claude._turn_end` / `oc_agy._turn_end` (deleted under P3 W1 NP1).
- *Thin helpers / adapters:* `seat_turn.state_dict`, `seat_turn.format_state_line`, `antigravity.has_background_work`, `catalog/rules.card_of`, `oc_seat.wait_any`, `oc_seat.own_shells`, `oc_seat.agy_session_rows`, `oc_claude._busy_items`, `oc_claude.info`, `oc_agy.wait_turn`, `oc_agy.info`, `feeds.HostClaude.phase`, `feeds.ServerOpenCode.phase`, `feeds.ServerOpenCode.shells`, `feeds.HostAntigravity.phase`. The deleted Neon `_phase_with_flags` and `phase` have no surviving oracle.

## Evidence qualifications

- Lifecycle `done`, an attributed socket Result, strict settlement, writer release and OS resource reclamation are separate facts. Native exit waits for output readers, releases the owner lock and stores ownership evidence; reconstruction rechecks the same process and lock without replaying uncertain input. Historical Q4 standing Neon records carry `labels.standing_role` and `labels.result_required='false'` without a `result_boundary`, so `oc_agy.collection` still refuses them; readers use receipts or `turn_reply` instead. Existing `background_seat_policy` remains unchanged.
- Native background parsing prefers typed fields but has explicit anchored English-text fallbacks for task starts and completions. Pending wake is derived from transcript step ordering and the Stop frontier. The phase decision is typed over retained facts; its entire evidence chain is not an independent deterministic runtime API.
- Fresh Meta is not a universal parity promise with `seat state`: single fresh Neon session reads select its stored card twice, batch refresh selects once per id, and neither observes live transcript state. `_ended` translates recorded non-interruption errors to `failed`; Meta then applies its operational vocabulary. Multiple reads are not an atomic snapshot.
- `read_landing` intentionally parses exact report headings outside code fences. That is authored artifact evidence, not accidental prose used as a native process signal. A collected PARTIAL can leave contract work owed.
- Polling owners, rates and idle fan-out are documented separately in [Host callers](opc-host-callers.md).
