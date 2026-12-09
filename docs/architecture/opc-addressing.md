# Addressing, 3-backend holder liveness, and launcher paths

**Status:** Current architecture (promoted from `docs/architecture/opc-addressing-after.md` on final Unit U06 behavioral leg `U06-L3`; contract `UnitSpec · U06 addresses, never instances · rev 4 · LOCKED`, `[ap:C7MJ6Y]`, cleared by Takeoff Tower `[ap:Q6SMR7]` and Landing Tower `[ap:5LCTIQ]`).
**Beacon tag:** `opc-addressing` (with `opc-engine`, `opc-engage`, `opc-program-core`, `opc-seat-lifecycle`, `opc-desk-delivery`, `opc-runtime-code`, `opc-room-api`).
**Explicit seam (outside U06, never duplicated):** deferred sends as durable rows, obligation carryover across seal/handover (Case 2 `FYTPUR → X0TAAY`), fenced late rulings/deploy versions, and Docket's 3-runtime coverage belong to Docket (`[ap:T10QLX]`, `[ap:3X5TLR]`). Docket calls this engine's unified resolver and Meta liveness layer; no third resolver exists.

---

## 1. Unified engine address resolution

Every stored or sent target is an **address** (`manager`, `role:<r>`, `program:[ap:P]`, `socket:[ap:S]`, or `session:<id>` with fallback), resolved in **one** engine module (`engine.seats.address.resolve`, backed by `Seats` + `Meta`). Instance IDs and old pages are accepted at the door only as records that resolve visibly to their current holder or Conductor. `Switchboard._resolve`, `oc_steer`, `oc_ask`, `batch`, and `oc_desk` all consume this one resolver.

W1-A's branch adds defaulted `Resolved.holder_state`, `holder_phase`,
`holder_state_at`, `holder_state_source` and `end_reason`. `LIVE` continues to mean
a deliverable or resumable holder, not a running process: a closed Conductor remains
`LIVE` and displays `closed (resumable)`. An ended newest bound tenure yields
`NOT_LIVE`, no target session and its own ended provenance, never an older holder.
Missing lifecycle or silent source evidence is `UNKNOWN`, not idle or live.
Fresh socket absence is answer-only `ended` with `fresh_socket_gone`, never closed.
For sockets, the current resolver returns `LIVE` for the newest known lifecycle state
other than `ended`, including `closed` or a session whose turn is `done`. It does not
treat a landed Result or a done phase as a separate routing disposition. `LIVE` target
selection is not proof that a runtime Send gate will admit the message.

```mermaid
flowchart TD
    subgraph PROD["Producers Emit Reusable Addresses (Never Bare Instance IDs)"]
        M_LINE["oc_managers.render + allocator/inbox line<br/>prints reusable role address (role:allocator, role:inbox) beside holder title<br/>(oc_seat.py fork prompt uses: oc.sh ask allocator)"]
        M_ID["oc_managers.identity_of<br/>stores canonical address in who[reply]: program:[ap:PROG] / socket:[ap:SOCK] / session:SID<br/>(oc_steer._reply_hint formats runnable 'oc.sh steer ...' prose tails; ZERO --sid minted)"]
        ST_OUT["oc_steer.run_standing / run_claude / run_agy / run_opencode<br/>prints reusable address (role:R, program:[ap:P], socket:[ap:S]) alongside delivery receipt"]
        B_OFF["batch._as_offered<br/>passes role:allocator directly to Desk (NO [ap:PAGE] materialization workaround)"]
        B_REP["batch.reply_target<br/>preserves role:, program:, socket: prefixes (legacy program+sid+socket -> socket/session + fallback_program)"]
    end

    subgraph CALLERS["Every Caller Enters One Seam"]
        STEER["oc_steer.run (oc.sh steer)<br/>positional manager/role:primary/role:inbox -> run_manager (policy.py);<br/>non-Manager targets -> Seats.resolve(..., meta, fresh=True);<br/>revalidates after --queue wait before first native write; no --sid override remedies"]
        ASK["oc_ask.ask -> oc_ask.resolve (oc.sh ask)<br/>--wait-on bypasses resolve (exact receipt sid+mid);<br/>fresh ask uses Seats.resolve(..., meta, fresh=True) + revalidates after --when-idle wait<br/>(Case 1 CLOSED: raw cc- or session:cc- of retired Allocator-127 redirects visibly)"]
        DESK["oc_desk.target_of -> steer_argv<br/>accepts socket:[ap:S] and offered role:allocator; carries fallback_program<br/>NO --sid --force branch"]
        SB["Switchboard._resolve + _wake + _deferred_wakes (index_only=True, SQLite only — zero hot-loop I/O)<br/>thin delegate to address.resolve; wake inserts keep immutable evidence.wake (text+prepared) across deferred->intended;<br/>ResolveStatus.UNKNOWN writes sb_actions state='deferred' (zero Door intent); step()._deferred_wakes drains<br/>state IN ('deferred','intended') with evidence.wake and zero engine_once row, using CAS wake_claim PID+ticks witness<br/>(return_actions._witness/claimant_alive) so live overlapping drains yield, dead crashes recover, and uncertain Door rows stay query-only"]
        DOCK["Docket [ap:T10QLX] (EXTERNAL SEAM)<br/>owns durable deferred rows + seal/handover transfer (Case 2)<br/>calls Seats.resolve + Meta at execution time"]
        ROOM["Room.resolve / holder / program (W1-A branch)<br/>oc.sh room: read-only facade over existing owners<br/>uniform coverage, as_of and stale reasons; UNKNOWN exits 5"]
    end

    subgraph ONE["ONE Engine Address Resolver (engine/seats/address.py)"]
        RES["Seats.resolve(address, meta=..., fresh=..., index_only=..., fallback_program=...) -> Resolved<br/>Real ResolveStatus Enum (default UNRESOLVED; LIVE iff session is not None)<br/>1. manager -> role inbox/primary (delivery gated by policy.py)<br/>2. role:R / bare role -> Seats.holder(R)<br/>3. strip session: prefix -> tenure_of(page/session) -> standing holder + .redirect<br/>4. program:[ap:P] / conductor:[ap:P] -> Meta.program(fresh/index_only) acting_conductor (3 backends, newest only)<br/>5. socket:[ap:S] -> Meta.socket(fresh/index_only, fresh overlaid onto indexed rows so ended/tombstoned B never revives A):<br/>any silent backend -> UNKNOWN (subset never routes to potentially superseded A); conflicting programs -> CONFLICT;<br/>newest session ONLY -> LIVE / UNKNOWN / ended fallback to program Conductor<br/>6. session:ID / bare id -> Meta.session(fresh/index_only): socket set -> delegate to Step 5;<br/>program set + unreadable registry/UNKNOWN -> UNKNOWN (never falls through to LIVE sid);<br/>Conductor (current or retired) -> Step 4 canonicalized to program:[ap:P];<br/>socketless non-Conductor ended -> program Conductor (or fallback_program); live standalone -> session:ID"]
    end

    subgraph DEL["Policy Gate & Once-Only Delivery"]
        POL["engine/seats/policy.py (config/delivery.toml)<br/>gates manager ingress (at once / batch / log only);<br/>Seats.deliver continues refusing literal manager"]
        DOOR["engine/door.py (Door.send / receipt / settle)<br/>+ runtime gates (claude_gate, agy_gate, OpenCode)<br/>3-backend exact receipts & handover re-delivery"]
    end

    M_LINE --> ASK
    ST_OUT --> ASK
    M_ID -->|"socket:[ap:S]"| B_OFF
    M_ID -->|"socket:[ap:S]"| B_REP
    B_OFF --> DESK
    B_REP --> STEER
    DESK --> STEER

    STEER --> RES
    ASK --> RES
    SB --> RES
    DOCK -.->|"future consumer"| RES
    ROOM --> RES

    RES -->|"manager ingress"| POL --> DOOR
    RES -->|"role / program / socket / live session"| DOOR
```

---

## 2. Three-backend holder and liveness reading

Program Core (`Meta`) is the **sole** authority for both a program's current Conductor and session liveness across Claude (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`). `oc_view_now`, `oc_engage`, `oc_common`, `oc_managers`, `oc_optimizer`, `observer_recovery`, `allocator_actuation`, and `oc_registry` delete their 2-backend (`cc-` vs OpenCode) splits and respect Neon forget tombstones (`fd5a15d3`).

```mermaid
flowchart TD
    subgraph FEEDS["Three Live Runtime Backends + Records"]
        F_CC["Claude Host (cc-)"]
        F_OC["OpenCode Server (ses_)"]
        F_AGY["Antigravity / Neon Host (agy-)<br/>respects forgotten tombstones (fd5a15d3)"]
        F_WF["Workflowy Registry + Seals"]
    end

    subgraph META["Program Core / Meta (Sole 3-Backend Authority)"]
        M_PROG["Meta.program / Meta.socket / Meta.session (*, fresh=False, index_only=False)<br/>default fresh=False preserves cold readers (incl. actions._sessions_on);<br/>fresh=True overlays native reads on indexed rows (CLI); index_only=True is strict SQLite-only (keeper)"]
        M_ACT["rules.acting_conductor -> rules.conductor_now<br/>LIVE / NOT_LIVE / SEALED / NO_ROW / UNKNOWN<br/>(2-backend rules.current_conductor DELETED)"]
        M_ST["card/1 session_card.phase -> rules.session_state<br/>Meta.step alone persists lifecycle and class; Meta.holder_live is index-only<br/>closed is resumable, ended is not, silent or missing card is UNKNOWN"]
        M_CALL["Meta.calling_session + oc_switchboard._caller<br/>reads CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID, OPENCODE_SESSION_ID"]
    end

    subgraph READERS["3-Backend Readers (Zero cc- vs OpenCode Splits)"]
        VN["oc_view_now.window_inventory / program_sessions / session_status / program_rows<br/>3-BACKEND Window: opencode + claude + antigravity (Meta index + paged oc_agy.select)<br/>positive BUSY_STATES; executable non-retired-member filter; per-program relevant coverage<br/>(agy- on not_offered host -> UNKNOWN); Meta acting_conductor lead<br/>(Case 4 bare view CLOSED)"]
        RUN["oc_running.collect_running / lean_row + oc_running_accounts.build_running_json / session_pool<br/>3-BACKEND --running / --json / --records: reads OpenCode, Claude, and Neon independently;<br/>OpenCode down + live Neon/Claude -> shows live sessions (exit 2, JSON status='partial', note);<br/>all sources down or OpenCode down with zero observed -> explicit UNKNOWN error (exit 2);<br/>backend from rules.backend_of(sid) (Case 4 --running routes CLOSED)"]
        ENG["oc_engage.conductor_card / build_card / workers_of / Rooms.reading<br/>Liveness STRICTLY from one Meta.program(P, fresh=True) acting_conductor (NO caller-owned override;<br/>2-backend live_status DELETED); phase projected from same ProgramView; room read separately<br/>(unreadable room keeps LIVE, room.past=False); OpenCode outage never breaks live Neon Conductor<br/>(Case 3 CLOSED: [ap:HP182G] / [ap:2250HK] show live + Neon workers)"]
        SIB["Sibling callers unified on rules.backend_of (3-backend):<br/>oc_common.current_conductor (agy- shim DELETED -> Meta)<br/>oc_managers._inbox_entry / inbox_conversation (unlocks agy- inbox)<br/>oc_optimizer.ring_conductor (routes agy- via run_agy / oc_steer)<br/>observer_recovery._route + ConductorNotices (clean agy- handling)<br/>allocator_actuation._steer_receipt + oc_registry.register"]
    end

    F_CC --> M_PROG
    F_OC --> M_PROG
    F_AGY --> M_PROG
    F_WF --> M_PROG
    M_PROG --> M_ACT
    M_PROG --> M_ST

    F_CC --> VN
    F_OC --> VN
    F_AGY --> VN
    M_PROG --> VN
    F_CC --> RUN
    F_OC --> RUN
    F_AGY --> RUN
    M_PROG --> RUN
    M_ACT --> ENG
    M_ST --> ENG
    VN --> ENG
    M_ACT --> SIB
```

`Room.open` uses `Store.reader()` without migration or a write transaction.
Index-only program resolution also reads the local seal ledger, never Workflowy,
runtime IPC or History, so a sealed program has no live holder and a local reopen
is visible immediately. `oc.sh room --fresh` refreshes source-backed questions;
the strictly indexed `sessions`, `tenures` and `changes` verbs reject it with
`invalid_argument` and exit 2 rather than silently serving stale rows.
`Room.program`, `sessions`, `tenures`, `socket` and `turns` default to 20 rows and
accept larger explicit limits with cursors. `Room.changes` follows event IDs with
default 100 and a retention `reset` flag. Turns use only the existing three-runtime
`oc_claude_view.conversation` router; unreadable copies produce `copy_unavailable`,
not an empty transcript, and full bodies require `--body`.
The existing `oc.sh` auto-dispatch discovers `oc_room.py`; no launcher change is needed.
These branch changes are not activation evidence and do not migrate existing CLI or App
callers; K1's `operator_force_closed` card latch reads `ended` / `force_closed`, never a resumable holder until explicit operator reopen clears it.

---

## 3. Canonical launcher path in every prompt and printed command

Every script that writes a reusable command into a prompt, socket, message, or terminal output resolves `scripts/oc.sh` and `scripts/oc_seat.sh` through `published_source.stable_entry(..., origin=__file__)`. Internal same-snapshot subprocess calls keep `HERE` for within-invocation code consistency. A static regression test guards against new snapshot-path leaks.

```mermaid
flowchart LR
    SNAP["Running script inside published snapshot<br/>/var/lib/opencode-companion/runtime/opencode-companion/SHA/scripts/*.py"]

    subgraph REUSE["Reusable Prompts, Sockets & Printed Commands"]
        W_ALL["oc_optimizer (compose_prompt, ring_text, fleet_brief, _wait_cmd)<br/>oc_engine (daily_brief incl. 95a5d8ae systemd path, main wait)<br/>Boom (oc_view_answer, oc_view_research, oc_view_find, oc_view_now, oc_view)<br/>oc_html.open_report, memory/claims._first_message,<br/>oc_launch, oc_quick, oc_relay, oc_allocator_plan, oc_archive_cut,<br/>conductor_bookkeeping, oc_ask.OC_SH / OC_ASK"]
        SE["published_source.stable_entry('scripts/oc.sh' | 'scripts/oc_seat.sh', origin=__file__)"]
        CANON["Canonical checkout /mnt/e/.../opencode-companion/scripts/oc.sh<br/>(no .published-source.json -> source_entry.sh -> local refs/remotes/origin/main)"]
    end

    subgraph INTERNAL["Internal Same-Snapshot Subprocesses (Unchanged)"]
        SUB["subprocess.run(['bash', str(HERE / 'oc.sh'), ...])<br/>e.g. oc_optimizer.py:314, oc_desk.py:479, batch.LAUNCHER -> offer_wrapper.py<br/>stays pinned to parent's own snapshot for atomic consistency"]
    end

    SNAP --> W_ALL --> SE --> CANON
    SNAP --> SUB
```

---

## 4. Deletion-test summary (what U06 removed instead of layering)

| Removed / collapsed | Replaced by |
| --- | --- |
| `oc_engage.live_status` 2-backend (`cc-` else `opencode`) split + `Rooms.reading` 2-backend split | Meta `acting_conductor` liveness + 3-backend phase/room dispatch (`cc-` / `agy-` / `ses_`) |
| `oc_view_now` 2-backend `Window` / `session_status` / `program_sessions` / `program_rows`, plus `oc_running.collect_running` OpenCode-early-return / Claude-only join & `oc_running_accounts.build_running_json` `cc-` else `opencode` | 3-backend `Window` (`opencode`, `claude`, `antigravity`) + 3-backend `collect_running` / `build_running_json` surviving OpenCode outage for live Neon/Claude |
| `Switchboard._resolve`'s duplicate resolver & `except Exception: return sid` | Single `engine.seats.address.resolve(..., meta=...)` |
| `engine.meta.rules.current_conductor` 2-backend body & `oc_common.current_conductor` `agy-` shim | Meta `acting_conductor` across all 3 backends |
| `oc_steer._agy_without_meta_feed` (pre-Piece-D shim) | Meta's live `HostAntigravity` feed |
| `oc_ask.resolve`'s raw-id bypass & `socket_rows`-before-`current_conductor` ordering | Unified `address.resolve` (same semantics as `oc_steer`) |
| `oc_managers.identity_of`'s `--sid` worker reply minting, `oc_desk.steer_argv`'s `--sid --force`, `batch.reply_target`'s `socket:` stripping, `batch._as_offered`'s `[ap:PAGE]` workaround | `socket:[ap:S]` replies + `role:allocator` pass-through to Desk |
| 6 sibling 2-backend splits (`oc_managers._inbox_entry`, `oc_optimizer.ring_conductor`, `observer_recovery._route`/`ConductorNotices`, `allocator_actuation._steer_receipt`, `oc_registry.register`, `meta.calling_session`/`oc_switchboard._caller`) | `rules.backend_of` 3-backend dispatch + `AGY_CONTEXT_EXECUTION_ID` |
| Snapshot-pinned `HERE`/`__file__`/`REPO` paths in 15 prompt/command writers + hardcoded checkout literals | `published_source.stable_entry(..., origin=__file__)` + static guard test |
| **Proposed `oc_seat` dispatch `{handle, revision}` check (CUT under deletion test)** | **Not built.** Scraping free-form prose `{handle, revision}` + Workflowy reads on every seat start adds fragile parsing and launch latency over live `node.read`, "that text wins", and Docket's typed revisions. |
| `oc_view_now.newest_messages` `return []` Antigravity stub & `program_detail` busy-worker bare `except: newest = ""` (U06-L5) | `oc_claude_view.agy_messages` (backward-paged `oc_agy.events_tail_until`) + explicit `latestError` / `· messages unavailable` |
| `oc_view_answer.read_conversation` hard `AnswerError("unavailable")` Antigravity stub & `oc_view_run._members_now` 2-backend split (U06-L5) | `oc_claude_view.agy_messages` (wrapping real errors) & 3-backend `oc_agy.select` + `_agy_card_status` |
| 2-backend (`cc-` else OpenCode) message routing in `oc_claude_view.conversation`, `oc_view_story._native_messages` / `_round_lead_in`, `oc_view.history` / `run_selected` (`rc=0` on failed `--sid`), `oc_view_reports.report_messages`, `oc_peek._after_steer`, and `oc_search.messages` (U06-L5) | Shared `oc_agy` + `oc_claude_view` stored `events` v2 adapter (`antigravity:` History keying, lazy `tool_step`, honest non-zero `--sid` errors); `oc_common.resolve_session_id` refusal kept for OpenCode-only callers |
| `oc_agy.info` silent `(SeatError, OSError)` swallow on `--tail > 0` (U06-L5) | `turn_reply` + backward-paged `events_tail_until` wake-up/fallback with explicit `(tail unavailable: <reason>)` |

---

## 5. Where a live Neon session is still missed or not reached (ground truth on `main` after U06 L1-L5)

U06 L1 to L4 made one resolver (`engine.seats.address.resolve`) and one liveness authority
(Meta) serve every sender and the program-level readers, and U06-L5 (`7a2aa4b5`, merged
`ce0d0bd3`) moved the CLI conversation, boom, telemetry context-growth and `seat info`
readers onto stored host `events` v2 (`oc_agy` + `oc_claude_view`). Two classes of gaps
remain on `main`: smaller 2-backend lookup/parentage/cache/caller-identity splits outside
U06 L1–L5's surfaces, and the omitted-Stop turn-state defect. Qualified parked
background waits are supported by the current send path. This section records
today's behavior; it is not a target design.

```mermaid
flowchart LR
    subgraph FOUND["Finds the live holder through Meta / address.resolve (U06 L1-L4)"]
        ENG["oc.sh engage: conductor_card, build_card"]
        NOW["oc.sh view (NOW): window_inventory, program_rows"]
        RUNNING["oc.sh view --running: collect_running"]
        SENDERS["steer, ask, Desk rulings, Switchboard wakes: address resolved at delivery"]
        HOLD["--queue hold: agy_queue follows the holder's card (seat_turn.follow), claude_queue polls the host each lap;<br/>claude_queue re-resolves the logical address each lap and before admission (U06-L2);<br/>agy_queue re-resolves before its first card read and after every hold (the hold observer that ends each seat_turn.changes call),<br/>and admits on that resolution with no hold in between (its separate pre-admission check runs only when no resolution is fresh: 5e7a6cd7);<br/>both switch live on handover"]
    end

    subgraph SHIPPED_READERS["Shipped 3-backend conversation & turn readers on stored host events v2 (U06-L5, 7a2aa4b5)"]
        PEEK["oc.sh peek (incl. --wait-steer): reads agy- via oc_claude_view / oc_agy;<br/>oc_common.resolve_session_id intentionally keeps its OpenCode-only agy- safety refusal"]
        SEARCH["oc.sh search: reads antigravity: History keys via oc_agy / oc_claude_view"]
        BOOM["boom readers: oc_view_now.newest_messages, oc_view_story, oc_view.history, oc_view_reports, oc_view_answer, oc_view_run._members_now"]
        TEL["oc_telemetry context growth & oc_agy.info --tail (turn_reply + events_tail_until)"]
    end

    subgraph REMAINING["Remaining 2-backend lookup, parentage, cache & caller-identity splits on main"]
        PARENT["Parentage & seat lookup: oc_common.children_of (cc- only, misses Neon workers' parent_seat);<br/>oc_seat.cmd_fork & fork_claude --parent-seat, quick_result, own_session_id, --then-start; oc_doorbells:714 target"]
        CACHE["Telemetry cache & formatting: oc_telemetry.cache_sources / cache_source_removed (OpenCode & Claude only, ignores agy_records / forgotten);<br/>short_sid truncates agy- to 7 hex"]
        CALLER["Caller-identity env splits (omit AGY_CONTEXT_EXECUTION_ID):<br/>oc_view_run, oc_view_find, oc_session, oc_tripwire, oc_managers:943"]
        RELAY["Tracked relay/bookkeeping & profiler follow-ups: oc_relay, conductor_bookkeeping (_latest_input, _handoff_native_evidence), claude_headless/observations.py"]
    end

    subgraph ADMISSION["Target selection, lifecycle, occupancy and Send admission are separate"]
        SELECT["address._resolve_socket: newest known non-ended session -> LIVE;<br/>done turn or landed Result alone does not redirect to the Conductor"]
        BG["Qualified Neon parked wait after Stop(fullyIdle=False): own_turn=idle;<br/>NEON_BG_PROMPT_SUPPORTED = True; consumed inputs + bg work can admit via may_send;<br/>wake/retry/readiness/currency gates still apply; multi-RPC preserves running tasks"]
        SEPARATE["Lifecycle can be waiting and socket writer exclusion remains occupied;<br/>neither implies Send refusal"]
        OMIT["Omitted Stop: completed planner/PostInvocation alone leaves own_turn=running;<br/>may_send refuses own_turn; a final reply without Stop can mark unknown, not idle"]
    end

    META["Meta (sole 3-backend holder and liveness authority) + address.resolve"] --> FOUND
    HOSTREADER["host stored reads: agy_reads events v2, turn_reply, tool_step (oc_agy + oc_claude_view)"] --> SHIPPED_READERS
    META --> SELECT
    HOLD -->|"idle-turn admission check"| BG
    BG --> SEPARATE
    HOLD -->|"no Stop idle witness"| OMIT
```

| Surface | On `main` | Owner of what remains |
| --- | --- | --- |
| `engage`, NOW view, `view --running` | Meta's 3-backend reading (U06-L1 `31d91b4d`); Neon-only programs listed | none |
| Sends and held sends across a handover | resolved at delivery; a hold re-resolves after every hold, and admits with no hold since its last resolution (Desk-408, U06-L2 `2db1fca7`; `agy_queue` reuses a still-fresh resolution since `5e7a6cd7`); a cross-backend handover re-enters with the remaining `--max` | none |
| `peek`, `search`, boom message readers, telemetry context growth, `seat info` turns | **shipped 3-backend by U06-L5 (`7a2aa4b5`)** on stored host `events` v2 (`oc_agy` + `oc_claude_view`); `oc_common.resolve_session_id` intentionally keeps its OpenCode-only `agy-` safety refusal | none (shipped) |
| A held send to a Neon holder in a background wait | qualified idle-turn waits admit through `may_send` with `NEON_BG_PROMPT_SUPPORTED = True`, consumed inputs and background work, even while an RPC keeps the episode open; wake/retry/readiness/currency still gate admission | current multi-RPC send path and CF-32 reply bounds; see `opc-session-lifecycle.md`, *Send admission* |
| A completed model turn whose Stop hook was omitted | own turn stays running after planner completion / `PostInvocation`, so `may_send` refuses `own_turn`; a later final reply without Stop may mark unknown, never idle | `Runtime.hook` remains the only hook that sets own-turn idle; no secondary completion transition exists |
| A socket's newest session has a done turn or landed Result but is not ended | resolver still returns that session as `LIVE`; no landed-socket disposition or done-phase redirect is implemented | `engine.seats.address._resolve_socket`; runtime and caller delivery gates are separate |
| Remaining 2-backend lookup, parentage, cache & caller-identity splits (`oc_common.children_of`, `oc_telemetry.cache_sources` / `cache_source_removed` / `short_sid`, `oc_seat.cmd_fork` / `fork_claude` / `quick_result` / `own_session_id` / `--then-start`, `oc_doorbells:714`, `AGY_CONTEXT_EXECUTION_ID` in `oc_view_run` / `oc_view_find` / `oc_session` / `oc_tripwire` / `oc_managers:943`) | two-backend (`cc-` / OpenCode only) | P3 E4 (engine `[ap:KAGHVA]`) |
| Out-of-E4 relay/bookkeeping & profiler sites (`oc_relay`, `conductor_bookkeeping`, `claude_headless/observations.py`) | two-backend | explicitly tracked follow-ups (allowlisted in E4) |
| A new prefix split elsewhere | nothing forbids it yet: no static parity guard or behavioral parity arrival line | P3 E4 (NP8/NP9 static guard) & Design §11 arrival line 9 |

Sources: `scripts/oc_engage.py:conductor_card,build_card`; `scripts/oc_view_now.py:window_inventory,program_rows,newest_messages`;
`scripts/oc_running.py:collect_running`; `scripts/oc_steer.py:run,agy_queue,claude_queue`; `scripts/seat_turn.py:follow`;
`scripts/oc_agy.py:events_tail_until,turn_reply,info`; `scripts/oc_claude_view.py:conversation,agy_messages`;
`scripts/oc_common.py:resolve_session_id,children_of`; `scripts/oc_peek.py:select_sessions,_after_steer`;
`scripts/oc_search.py:messages`; `scripts/oc_telemetry.py:cache_sources,cache_source_removed,short_sid`;
`scripts/oc_seat.py:cmd_fork,fork_claude,quick_result,own_session_id`; `scripts/oc_doorbells.py`;
`scripts/oc_view_run.py`; `scripts/oc_view_find.py`; `scripts/oc_session.py`; `scripts/oc_tripwire.py`;
`scripts/session_card.py:may_send`; `scripts/engine/seats/address.py:_resolve_socket`;
`scripts/claude_headless/antigravity.py:Runtime.hook,Native.send,Native.prompt_response`;
`scripts/oc_agy.py:socket_occupied`.
