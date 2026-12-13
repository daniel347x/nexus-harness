# Host callers and session-state readers

- **Beacon tags:** `opc-host-callers`; related views: `opc-seat-lifecycle`,
  `opc-engine`, `opc-manager`, `opc-history` and `opc-rows`.
- **Scope:** Existing clients of the Claude host and the three session runtimes,
  their polling owners, and stored reads separated from native boundary
  observation. H1 ([ap:NQ6Z23]) changes the host path, not these polling cadences.
- **Lifecycle decisions:** [Seat lifecycle](opc-seat-lifecycle.md).
- **Resident versus published code:** [Runtime code](opc-runtime-code.md).

## One host endpoint, several independent observers

```mermaid
flowchart TD
    subgraph APP["Manager App process and connected browser pages"]
        BROWSER["Desktop and phone pages: one held /api/cards each;<br/>events pages only while card.turn is in progress or once on move"]
        CARDS_ROUTE["Handler._cards_route: held /api/cards (<instance>.<rev>);<br/>foreign token at once, 503 on PaneHTTPServer shutdown"]
        LIST["ClaudeHostObserver: Hub RAM + host IPC<br/>watched card map and ten-minute since-delta log"]
        LANE["Exact-row lane: hub.session_lookup + optional host card enrichment"]
        APP_ROOM["OpenCodeNativeObserver · SnapshotBuilder · marks and pins<br/>ClaudeGlance · turns · launch defaults · View · cards · health"]
        HUB["AppRoomHub: sole App engine reader<br/>one daemon and non-reentrant I/O lock · zero idle FDs<br/>frozen RAM snapshots and closed named reads"]
        FACADE["ClaudeFacade: session state from ClaudeList card map (zero state polls);<br/>stored events/replay, exact receipts and commands on IPC"]
        TELEMETRY_MEMO["PaneTelemetry: immediate memo answer and pure live marking; no source read"]
        BROWSER -->|"one parked /api/cards per page"| CARDS_ROUTE --> LIST
        BROWSER --> LIST
        BROWSER --> LANE
        BROWSER --> APP_ROOM
        BROWSER -->|"events only while turn in progress or once on card move"| FACADE
        FACADE -->|"card_for (zero host state polls)"| LIST
        BROWSER --> TELEMETRY_MEMO
    end

    subgraph COMMANDS["Separate CLI processes"]
        WAIT["oc_seat.cmd_wait"]
        CW["oc_claude.wait: stored evidence and unchanged presentation"]
        AW["oc_agy.wait / wait_turn: collection or stored reply"]
        OW["oc_seat.do_wait: terminal accounting"]
        ASK["oc_ask.wait_agy and oc_steer.agy_queue"]
        FOLLOW["seat_turn.follow: one held version loop"]
        CARD["seat_turn.card and changes: stored cards and independent cursors"]
        ENGINE_READ["engine Store.reader: Meta cards and data_version"]
        ROOM["Room program/session/holder/health envelopes<br/>one current lifecycle and execution authority"]
        SOCKET["oc_socket_wait.watch: note and holder reads every 90 s"]
        BOOM["oc_socket_wait.boom_wait: Room.boom_run + prog_boom_waiters every 5 s"]
        HISTORY["oc_history capture / sweep / archive"]
        SWEEP["oc-history-sweep.timer: the daily sweep, without the App"]
        CHECK["oc_engine check: system timer every minute"]
        TELEMETRY["oc.sh telemetry --pane-batch --json: one niced batch child"]
        WAIT --> CW
        WAIT --> AW
        WAIT --> OW
        WAIT --> SOCKET
        WAIT --> BOOM
        SWEEP --> HISTORY
    end

    subgraph ENGINE["One keeper process"]
        PASS["keeper.run_pass: 5 s target period"]
        META["Meta.step: incremental backend feeds"]
        WATCH["Switchboard watches and return lanes"]
        SEATS["Standing Seats: holder and recovery reads"]
        PASS --> META
        PASS --> WATCH
        PASS --> SEATS
    end

    subgraph NATIVE["Native session subprocesses"]
        HOOK["agy_hooks: native callback, not a timer"]
        MCP["agy_context_mcp: explicit context_status call"]
    end

    IPC["Unix socket: one request per connection<br/>method, params and the caller label"]
    FRONT["Host front door: reader_bound(packet)"]
    READER["Reader processes: Claude catalog, state and replay; stored Neon reads"]
    CORE["Host core asyncio loop"]
    AGY["Runtime.dispatch: native mutations and bound context"]
    STORED["agy_reads.answer: state, card, filtered list, changes, select,<br/>inputs, events, turn_reply, receipt, resolve, export_original, unbound context"]
    OWNED["Runtime.reconcile_owned: one sequence at native boundaries"]
    OBSERVER["Owner-side observer worker: same sequence on a shadow snapshot;<br/>core applies version-checked frames"]
    RECORDS["agy_records: one core writer; changed records mark the card"]
    PUBLISH["Runtime.card_publisher: card_body off the loop;<br/>core compare-and-set publication"]
    CARDS["Published agy_cards and kept event/receipt order"]
    PREFIX["oc_agy.resolve_id: exact ID locally; prefix is one resolve request"]
    OC["OpenCode service API"]
    WF["Workflowy node reads"]
    TELEMETRY_SOURCES["Program Core and local telemetry sources; disposable parse cache"]

    LIST -->|"immutable snapshot"| HUB
    LANE -->|"named read"| HUB
    APP_ROOM -->|"RAM or named read"| HUB
    HUB -->|"one short shared Store.reader per lap/read"| ENGINE_READ
    LIST -->|"host health and card enrichment; never an engine-down fallback"| IPC
    LANE -->|"optional card/1 enrichment"| IPC
    FACADE --> IPC
    TELEMETRY_MEMO -.->|"at most one run a minute; recent 120 s demand"| TELEMETRY
    TELEMETRY --> TELEMETRY_SOURCES
    CW --> FOLLOW
    AW --> FOLLOW
    OW --> FOLLOW
    ASK --> FOLLOW
    FOLLOW --> CARD
    CARD -->|"Claude and Neon Reader held feeds"| IPC
    CARD -->|"OpenCode"| ENGINE_READ
    ROOM --> LIST
    ROOM --> SEATS
    CARD -.->|"stale or unindexed OpenCode only: one shared writer observation"| OC
    HISTORY --> IPC
    META --> IPC
    WATCH --> IPC
    SEATS --> IPC
    CHECK --> IPC
    HOOK --> IPC
    MCP --> IPC
    SOCKET --> WF
    SOCKET -->|"Claude Manager holder inventory"| IPC
    BOOM -->|"read-only Room.boom_run (Store.reader)"| ENGINE_READ
    META --> OC
    IPC --> FRONT
    PREFIX --> IPC
    FRONT -->|"reader_bound and Reader on"| READER
    FRONT -->|"mutations, bound context; stored fallback only with Reader off"| CORE
    CORE --> AGY
    READER --> STORED
    CORE -->|"same stored answer when Reader off"| STORED
    STORED -->|"read only, pages bounded by rows and bytes"| CARDS
    AGY --> OWNED
    OWNED --> RECORDS
    CORE -->|"one candidate a tick"| OBSERVER
    OBSERVER -->|"checked frames applied by core"| RECORDS
    RECORDS --> PUBLISH --> CARDS
```

An `antigravity` request count is **not** a `state` count. It combines stored
feeds, stored state, bound context, hooks, receipts and native controls. Stored
Neon operations use the Reader while its switch is on and attached; with it off,
the core calls the same `agy_reads.answer`, never an observing fallback. `list`
requires a socket or execution ID filter and pages stored states. A prefix is
one keyed `resolve`, never a feed walk; exact reply IDs make no resolution call.
`seat_turn.read_state` maps the host's `prefix_ambiguous` to its existing
ambiguous-handle error and `prefix_not_found` to gone. The resolver itself
preserves the host's coded `SeatError`.

The `delivery` page contract is routed but not implemented or advertised by
the combined host yet. C1 asks for it only when advertised; until then its
display reads the stored report and its counts. This does not add a scan,
change a wait decision or restore the retired prefix pager.

## The observation owners

Intervals below are source constants, not measured rates. Unless a loop
explicitly compensates for work time, its interval is a sleep **after** the
request: host latency makes the actual period longer. Each independent waiter,
browser page, archive child or keeper has its own budget and cursor.

| Owner | Read surface | Cadence and fan-out | What happens while idle |
|---|---|---|---|
| App engine reader, `AppRoomHub` | One shared read-only Store per lap for Room and MarkStore; full cold pagination, targeted event patches and named serialized reads | One `app-room-hub` daemon; event-woken read-your-own-writes; keeper index identity detects replacement | Zero idle engine FDs; health/reaping/standing use demand-driven 5 s reuse, not an idle SQL poll |
| App host observer, `ClaudeHostObserver` | Hub RAM plus host health and `seat_turn.card/changes(room_evidence=...)`; owns launch-row enrichment and the ten-minute list delta log | Existing host cadence, including 10 s health; Hub notifications are RAM-only wakeups | No direct engine reads and no host-only authority when the Hub is unavailable |
| App lookup lane | `hub.session_lookup(id)` plus optional host card enrichment | Exact-row request only; indexed rows come directly from RAM; historical lookup is one named serialized read | No independent engine connection or inventory walk |
| App native observer and display adapters | `OpenCodeNativeObserver`, cards builder, marks/pins, View, shape, launch numbering, stored glance/turns and SealQueue consume Hub publications or closed named reads | Native HTTP enrichment retains its own cadence; cards builder projects RAM; SealQueue wakes on queue publication or its RAM retry deadline | Engine unavailable is explicit, never a native-HTTP or memory substitute; separate usage, History and manager stores keep their own `SerializedConnection` |
| App telemetry, `PaneTelemetry` (P3 W2.5a and W2.8) | Requests read only the memo and apply pure live marking; one niced `oc.sh telemetry --pane-batch --json` child owns inventory, signatures, probes, computation and sweep | At most one child and one run a minute, for program and session-group demand within 120 s; unchanged signatures skip computation; each completed JSON line publishes independently | A cold ask starts the first eligible batch immediately; no recent demand means no child. At 120 s send SIGTERM, then SIGKILL 10 s later; preserve finished lines and prior memos, mark unfinished keys with the failure and put them first next time |
| Desktop conversation & held cards, `sessions.js:poll` / `cardsLoop` (P3 W2.3) | One parked `GET /api/cards?ids=…&since=V&hold=25` per page (covering the open conversation and composer Manager) in `<instance>.<rev>` space; events HTTP route gated by `card.turn.state === 'in_progress'` or a single read when the card's version moves; zero `state` calls | Held `/api/cards` refreshes every 25 s when quiet (or wakes immediately on card move); events read on the 600 ms clock only while a turn is in progress, otherwise once on card move and then stop | Idle selected Neon/Claude Manager makes **0 events reads** and **0 `/api/claude/state` reads** (~2.4 held `/api/cards` per minute); pauses when hidden |
| Phone conversation & held cards, `m.js:poll` / `cardsLoop` (P3 W2.3) | One parked `GET /api/cards?ids=…&since=V&hold=25` per phone page (selected Manager + viewed chat); events HTTP route gated by `card.turn.state === 'in_progress'` or a single read on card move; zero `state` calls | Held `/api/cards` refreshes every 25 s when quiet (wakes immediately on card move); events read on the 1 s clock only while a turn is in progress, otherwise once on card move and then stop | Idle Chat makes **0 events reads** and **0 `/api/claude/state` reads** (~2.4 held `/api/cards` per minute); pauses when hidden |
| Desktop composer, `app.js:syncComposerCardWatch` / `pollClaudeManager` (P3 W2.3) | Subscribes to `sessions.js`'s one held `/api/cards` stream (`opcDesktopView.watchComposer`) instead of a 2 s `/api/claude/state` clock; `pollClaudeManager` schedules a 2 s receipt timer only while unresolved Sends, controls, launches or broken-target recovery exist | Zero recurring state polls; unresolved Send/control entries make only their exact Reader receipt read (`receipt` / `antigravity receipt` / `control_receipt`) every 2 s until settled | Idle selected Manager with no unresolved receipts makes **0 HTTP requests** and **0 host calls** |
| Phone composer, `m.js:cardsLoop` / `poll` (P3 W2.3) | Selected host Manager state rides the phone page's one held `/api/cards` stream (no 1 s or 3 s `observeState` / `observeAway` polls for Claude or Neon); OpenCode Managers keep their 10 s witness read | Shared with the phone page's single held `/api/cards` request; unresolved Send/control receipts keep their exact Reader reads | Idle selected host Manager with no unresolved receipts makes **0 `/api/claude/state` requests** and **0 host calls** |
| Context meters, `m.js:phoneReadContexts` | One empty events page per eligible Claude Manager; separate OpenCode manager API | Every 10 s after completion per execution; parallel fan-out; zero Claude `state` calls (card map) | Native Neon Managers are excluded from this meter lane |
| Refine/context, `ClaudeFacade._agy_context` (P3 W2.2) | Two exact-generation checks against `ClaudeList`'s card map (**zero `antigravity state` calls**) around a full stored `events` walk of pages of 200 | Each context action reads only stored `events` pages before selecting budgeted prose; no length-based page cap | User/action driven, not an independent recurring poll |
| Tool inspector, `tool-inspector.js:readInspection` (P3 W2.2) | One held tool-record snapshot (`ClaudeFacade.snapshot` reads `ClaudeList`'s card map for live state instead of host `state`, plus stored raw frame reads) | Success waits 2 s on a 700 ms tick; exponential failure waits 3, 6, 12 and 15 s | Stops for terminal, History, disconnected or hidden views; phone tool disclosures instead refresh on open and conversation patches |
| Claude seat wait, `oc_claude.wait` | Stored card through `follow`; Catalog record, recovery and exact receipt for presentation | Initial card, then held Catalog changes with numeric `wait`, at most 25 s per hold; no timer in the wait | A done card with an unreadable final receipt keeps its phase and reaches an unknown collection outcome at the existing deadline; doorbell checks also run after empty holds |
| Neon seat wait, `oc_agy.wait` / `wait_turn` | Stored card and held changes; terminal collection or exact `turn_reply`; existing delivery pages | Initial card, then Reader `hold_ms`, at most 25 s per hold; prefix-resolution host gaps hold through `changes` to unknown at deadline; no state read or timer in either wait; launch-local `wait_ready` stays separate | Socket collection and required delivery remain conditions for success; done never closes the process |
| Native ask wait, `oc_ask.wait_agy` | Stored card through `follow`, exact receipt and stored turn reply | Initial card, then held changes; immediate-deadline keeper calls inspect once | The exact question's answer is retained, never replaced by a later turn |
| Native steer queue, `oc_steer.agy_queue` | Stored card verdict and existing local Manager/send-admission policy | Initial card, then held changes; no nested wait and no state loop | Only an explicitly queued command; no Send in this observer |
| OpenCode seat wait, `oc_seat.do_wait` | Meta card through `follow`, proxy diagnostics, one terminal native message read and accounting | Local engine component holds on autocommit `PRAGMA data_version` checks every 0.5 s; no repeated live state reads or timer in the wait | Stale or unindexed cards use the writer's one shared fresh observation, never persisted; terminal history does not decide phase |
| Socket fallback, `oc_socket_wait.watch` | One Workflowy note and possible Claude Manager holder inventory | Every 90 s; local handover check between reads every 5 s | Stable Result/PARTIAL on two reads is collection evidence, not native process exit |
| Typed boom wait, `oc_socket_wait.boom_wait` | Read-only `Room.boom_run(run_id)` over `Store.reader()` plus the live `prog_boom_waiters` witness; the socket marker names the run and stays the fallback if its note disappears | One `Room.boom_run` read every 5 s; registers and unregisters through `Boom.register_waiter` | Observes publication, not session idleness; zero `run.json` I/O |
| Keeper Meta feed, `Meta.step` | Claude changes and inventory, OpenCode sessions and messages, Neon changes/select/inputs, NEXUS journal | Keeper targets a 5 s pass; backend pages and changed-session input reads multiply requests | Continues when no model turn is active; unavailable feeds remain unknown |
| Fresh Meta views, `Meta.session` / `_busy_now` / `_fresh_program` | Stored cards or backend lifecycle reads, depending on question and backend | Single fresh Neon session selects its card twice; fresh batch selects once per id; fresh program selects all backends plus missing linked records | Caller driven; fresh does not uniformly mean live transcript observation |
| Standing recovery and health | `oc_standing.read_session` through `Room.session`, with separate `holder_exists` and `resumable_holder`; App roles from `standing_roles`, `Room.holder` and `Room.health` | Held-role recovery once per minute after boot readiness; explicit health reads remain caller-driven; App standing view keeps its visible clock and server reuse | Unknown health is not stopped, and a closed resumable holder is not a working turn; retained standing-role launch policy is unchanged |
| Outstanding inbox batch, `seats.batch` | Exact receipt plus Neon state until complete, then receipt plus turn reply; busy standing-role relays retry through the Door | Each eligible keeper pass per outstanding batch (up to 0.4 Neon requests/s per batch under fast passes); `_settle` retries busy standing-role relays every 30 s (`relay_retry_at`) | Continues while waiting for an answer or a busy standing-role relay even with no other active work |
| Unresolved Door intent, `Keeper._settle` / `Door.settle` | Exact receipt; absent trace additionally asks lifecycle | Each pass after the 60 s settlement threshold, per unresolved message | Up to 0.4 Neon requests/s per unresolved intent, not per seat |
| Door delivery, `AgyAdapter.send` | Receipt, live state admission, send or same-execution resume | Due wake, nudge, batch, alert or direct Antigravity inbox arrival (`oc_steer.run_inbox`); unsent busy duty, batch, standing-role relay (`seats.batch._settle`) and inbox-arrival (`seats.clock.retry_arrivals` via `clock.nudge`) retries wait 30 s | No request without something due; retained retry work (including queued `arrival_retry` items) can persist while holders rest |
| Switchboard watches and return lanes | Mainly Meta index/events; detached return children use fresh lifecycle snapshots; detached fork-lane children (`conductor_forks.ForkLane.step_action`) read Claude base `state` and fork `turn_end` | Ordinary watches do not unconditionally read each native session; hang/context checks run on their own five-minute eligibility; `reconcile_warmth` runs after `arm` and at route-child end, never in the keeper pass | No native Neon stall reader; the context watchdog currently lacks an `agy-` route and falls through to OpenCode |
| History, `Sources` / `archive` / `reduce_antigravity` | Claude catalog questions, OpenCode API, Neon changes then stored events/inputs/receipts | Capture timer at minutes 10, 25, 40 and 55; daily sweep timer `oc-history-sweep` (00:00 local); explicit/seal archive children; session and page fan-out | Scheduled capture and the daily sweep run without the App (its sweep thread is gone); capture includes open conversations |
| Engine external check, `oc_engine` | Host health, OpenCode info and other component health | System timer every minute; not the keeper's 5 s pass | Continues without active sessions; health is separate from native session state |
| Neon native hooks, `agy_hooks.main` | `antigravity _hook` and, unless duplicate response owner, `_hook_emitted` | Native hook events; ordinarily two host calls per invocation, no polling interval | No model activity means no event traffic, except late native callbacks |
| Neon context MCP, `agy_context_mcp.handle` | `antigravity context` | One host call per explicit bound `context_status` tool request | An idle MCP process is not a polling process |

W1-F3 retires the remaining ordinary host-context callers. `engine.switchboard.checks.context_of` reads
`card/1.context` through `oc_ask.context_reading` with zero live Claude host RPC and no `facts['context']` side
copy; `oc_claude.info` and `oc_agy.info` read `Room._session_data` for ordinary context and neutral
`prompt_drift`; `oc_preflight` asks `Room.active_conductor_blocker` instead of private `oc_agy.state` /
`oc_agy.socket_occupied` / `oc_claude.status` probes; `oc_launch` deletes `agy_busy_rows` /
`claude_busy_rows` / `stopped_background_warning`; and `claude_live.py` reads the one card/Room `context`
carrier (`_learn_windows`, `_host_context_windows` and `context_readout_for_uuid` deleted), so both
`lastContext` and `contextReadout` refresh from a coalesced `session.context` with zero `_fill()` refill.
Host-internal `agy_cards.body['context']` (MCP `context_status`), `oc_agy --diagnostics` and
`oc_claude.context_of` remain explicit host-fresh reads.

### After P3 W2.1 to W2.3 the App makes zero host `state` polls and zero idle events reads

With one visible desktop page (`sessions.js` + `app.js`) and one visible phone page
(`m.js`) on a selected idle Neon Manager, warm inventory and no pending receipts or tool
inspector, the source-derived and NP5-verified demand after W2.1–W2.3 is:

- one shared follower Neon `changes` per second (reused by `_sync_cards`, zero extra
  Neon calls for watched cards);
- **zero** `/api/claude/events` reads and **zero** stored Neon `events` calls while idle
  (down from ~100/min on desktop + ~60/min on phone); when the card's version moves, each
  page reads **exactly one** events page and stops; while `card.turn.state === 'in_progress'`,
  each page reads on its existing clock (600 ms desktop, 1 s phone);
- **zero** `/api/claude/state` polls and **zero** host `state` calls from the desktop
  composer (down from 30/min) or phone selected-state poller (down from 60/min in Chat,
  20/min away); each page keeps one parked `GET /api/cards?ids=…&since=V&hold=25` request
  (~2.4 requests/min when completely quiet, waking immediately on card move, answering
  immediately on a foreign instance token after App restart, and answering `503` at once on
  `PaneHTTPServer.shutdown()`).

That drops idle two-page (desktop + phone) Neon host demand from roughly **8.5 Neon
requests/s** (including **4.83 stored `state` reads/s** before W2.1, none observing or
reconciling a transcript) and **3.67 stored Neon requests/s** (after W2.2) down to **1.0
shared follower `changes`/s**, **0 `state`/s**, and **0 `events`/s** regardless of how many
browser tabs watch the idle Manager. This is a static and NP5-verified example, not an
attribution of any measured host total.

Warm Programs list GETs every 3 s are snapshot requests, not host list IPC.
The desktop Manager family refresh is every 10 s; phone Manager chips refresh
every 3 s. These renew follower demand but are not per-row native state polls.
The follower's 60 s sleep rule is separate from its 600 s held-view and watched-card
expiry. An ordinary quiet follower lap is one Claude `changes` plus one Neon `changes`,
with watched cards updated from those drained envelopes (plus one `changes(fields=card, ids=…)`
only when a watched Claude id changed). Watched OpenCode cards use the Hub's stored
card evidence, not a second local SQLite check.

The shared non-lean HTTP `target_info` recheck now reads `ClaudeList`'s card map with
no host call, matching lean Rounds pages on zero `state` traffic. Unread counts recount
on invalidation or incomplete outline, not by scanning every unchanged Manager on every
tick. Glance (`ClaudeGlance`) and `/api/claude/turns` keep their local transcript/ledger
fast paths and ask the Hub's named stored-turn reads on local miss
(zero host IPC); `card/1` (`/api/cards`) and `[ap:1SQC8N]`'s leg-2 Send gate remain
unchanged.

## Engine scheduling and observation multiplicity

```mermaid
flowchart TD
    K["Keeper: serial pass every max of 5 s and pass duration"]
    F["Meta.step: Claude and Neon changes; OpenCode list and active; local NEXUS journal"]
    D["Changed tracked sessions: input boundary and conditional phase"]
    V["External fresh or cold Meta question"]
    V1["Fresh Neon session: phase select plus record select"]
    VN["Fresh Neon sessions: one select per requested id"]
    R["Held-role recovery: each holder once per minute"]
    I["Unresolved intent older than 60 s: receipt and conditional state"]
    B["Sent outstanding batch: receipt and state or turn reply; 30 s relay retry"]
    A["Clock nudge: 30 s retry_arrivals for busy inbox holders"]
    W["Switchboard ordinary watches: index and durable events"]
    CHILD["Claimed return / fork-lane event: detached child with fresh lifecycle reads"]
    CHECK["External minute check: host health and live Claude inventory"]
    K --> F --> D
    K --> R
    K --> I
    K --> B
    K --> A
    K --> W --> CHILD
    V --> V1
    V --> VN
```

Claude and Neon feeds read at most five pages of 200 cards per ordinary pass;
a changed store identity can add a reset request. The OpenCode feed reads at most
three foreground pages plus the active set, and up to two older backfill pages
while draining. Adapters retain lazy connections per Meta lifetime, not one
connection per pass, but each IPC request still opens its own socket.

Empty Neon feed traffic is normally 0.2 requests/s per keeper. Changed inputs,
unknown turn-end retries, outstanding batches, unresolved intents and external
fresh views add independent fan-out. Feed failures retry next pass without
exponential backoff. Workflowy has a per-call and total pass waiting budget,
and Claude-host calls have their own on the same `PassDeadline` (10 s a call,
`oc_backend._pass_window`; a miss reads "unknown, retry next pass"). Held-role
recovery and Switchboard seat starts run in detached children, never inside
the pass (`Keeper`, `actions.start_seat`).

## History is a burst source, not a constant-frequency state poll

```mermaid
flowchart LR
    TRIGGER["15 min capture / daily sweep / seal / explicit archive"]
    CENSUS["Sources.antigravity_list<br/>changes from version 0, pages of 200"]
    EACH["Each selected Neon execution"]
    EVENTS["reduce_antigravity<br/>events pages of 200 to the first committed total"]
    INPUTS["inputs: complete receipt interval, following continuation if present"]
    RECEIPTS["receipt for each automation-stamped input"]
    REDUCE["Classify stored rows and compute witness"]
    SAVE["Compare previous witness and publish changed archive"]
    TRIGGER --> CENSUS --> EACH --> EVENTS --> INPUTS --> RECEIPTS --> REDUCE --> SAVE
```

For a selected execution with `R` stored rows, `P` input pages and `A` automation-stamped inputs,
the reducer makes the event-page count plus `P + A` host requests. Event pages hold
at most 200 rows and 1 MiB (at least one row), so bytes can add pages beyond
`max(1, ceil(R / 200))`. An unchanged
archive witness is recognized **after** those stored reads and reduction.
The Neon loop does not apply the sweep's idle cutoff before reduction: the
shared `save` function applies it afterward. Thus a quiet or excluded session
can still cost a complete stored conversation walk on every capture or sweep.
Native memory also reuses this reducer; its caller's trigger determines its
cadence.

History's Claude summary inventory uses `session`, `inventory`, and remembered
`changes`, not one live `state` per Claude session. Neon archival reads are
stored-only and do not launch, wake, close or reap native execution.

## State and collection are different evidence

The W1 caller changes are recorded at `[ap:BP7FXY]`, on the stored-read foundation
`3cd4f633`. They activate together only after `card1` is live in all three stores.

`seat_turn.turn_end` reads the shared `session_card.assess` projection and returns a typed `TurnEnd`.
It does not poll by itself. CLI waits, fresh Meta reads, return lanes and
standing holders decide when to call it. Cached Meta state, batch fresh cards
and a single fresh lifecycle read are different observation paths.

Return lanes use `ended_class` / `return_phase`; gone is an ended turn, not unknown.
Collection blockers, writer stalls and work hangs retain their typed diagnostics.
The six CLI process-witness readers delegate to `proc_witness` / `witness_matches`,
including zombie/dead-state rejection and boot identity rather than PID presence alone.

The host owns native records and processes; a caller's `done` does not close
them. Neon socket collection additionally requires complete required delivery
and a Result/PARTIAL attributed to the exact execution and input. The ID-less
socket fallback can only observe note stability and weak possible writers.
`read_landing` is a literal heading parser, not a runtime-state oracle.
History retains conversations without a retention cap. Neon live copies are
trim-exempt because full native originals and a verified restore round trip
are not implemented; neither capture nor a completed waiter reaps them.

### The view's exact-ID joins are Room reads, not host polls (W5-B.6)

`oc.sh view` builds one read-only `Room` per run and answers its five cohorts from indexed reads — never a
per-session Meta probe or a new host observation: `sessions(running=True)`, one `since=cut` window,
`sessions_by_id([*native_ids, *shells])`, the lead sessions behind `launched_by`, `programs(handles=[…])`, a batched
`sessions(programs=[…], include_history=True)` and `program_reach([…])`. The host still supplies native metadata over
its own IPC, but its answer is joined by exact id to stored rows; nothing here asks a host for engine state, and the
deleted `_room_watch_wait` asked Meta nothing six thousand times a view.

```mermaid
flowchart LR
    V["oc.sh view (one Room per run)"] --> A["sessions(running=True ∪ since=cut ∪ sessions_by_id(shells))"]
    V --> B["sessions(launched_by=lead_ids)"]
    V --> C["programs(handles=[…])"]
    V --> D["sessions(programs=[…], include_history=True)"]
    V --> E["program_reach([…])"]
    A & B & C --> DB[("engine.sqlite3<br/>meta_sessions_age · meta_sessions_program<br/>partial meta_sessions_launched_by")]
    D & E --> H[("history/archive.sqlite3<br/>one read-only open · live ∪ pruned")]
```

## What the existing measurements can attribute

Every packet writer sends `method`, `params` and a `caller` label (P1
[ap:NQ6Z23] §5.1): the shared client `OC_HOST_CALLER` or its entry script's stem
(`oc_seat`, `hook`, `context_mcp`, `oc_engine` for the keeper), the App `app`,
`oc_vitals`, `oc_tripwire`, the rig `callers`; a label refuses nothing.
`metrics.VerbCounters.begin` counts each core request by its top-level `method`,
by operation (`health.verbs_by_operation`: `antigravity.<operation>` for an
advertised Neon operation) and by caller (`health.verbs_by_caller`; a missing
label is `(unlabelled)`, a malformed one `(invalid)`), each map at most 64 keys.
The peer PID (`SO_PEERCRED`) is kept only on `health.slow_steps` entries, beside
their `operation` and `caller`. Reader answers have their own
`health.reader.verbs_by_operation` and `verbs_by_caller` maps with the same keys and fields.
Native model `call_timing.py` measures model calls and is
not a host-IPC caller log. This counting is host code: a host started before it
has none, and a process started before the labels counts as `(unlabelled)`.

Two host-health samples on an H1 host therefore establish core and Reader deltas per
operation and per caller, while `ps` identifies resident processes and their
loaded commit paths. They cannot attribute anything before that host loaded the
counters. A process count is not a request-rate measurement. Any census must label those gaps,
keep source-derived ceilings separate from live measurements, and compare
resident files with published source before claiming the live code is current.
