# Session lifecycle: Send admission, delivery, and the Neon account switch

Beacon topic: `opc-session-lifecycle` (with Neon host nodes in `opc-neon-host`, caller gates in
`opc-seat-lifecycle` and `opc-claude-seats`, OpenCode delivery in `opc-opencode-sessions`).
Related checked host diagrams: [host store, tables and meta keys](opc-host-store.md) (`opc-host-store`),
[Neon host](opc-neon-host.md) (`opc-neon-host`), [host core](opc-host-core.md) (`opc-host-core`),
and [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`).
Contract authority: P2 `[ap:DSXMTG]` rev 2.7 LOCKED (§3, §4.8.2, §4.13 N1, §5.2, §5.3, §7 M9, §9.1);
source/store references verified against committed base `075bed7ddebd05bf6a65d8e3f07fefa5e48645fa` (P1 merged).
This describes implemented behavior, not an attestation of resident activation.

## Birth attribution (W1-B Phase A1)

`config/session_kinds.toml` is the sole session-kind registry: birth class, default
accounting owner, optional row reference and traits. `session_card.LIFETIME_CLASSES`
still owns the five classes; `oc_stamp.ROWS` owns row codes, and
`config/standing_roles.toml` owns standing roles' rows. The stdlib `session_kinds`
loader validates those references and reloads on `(st_mtime_ns, st_size)` changes of the
resolved file, and `session_kinds.catalog()` returns one immutable `MappingProxyType`
over its single cache, so adding one row needs no classifier edit or resident restart.

```mermaid
flowchart LR
  TOML["session_kinds.toml: kind, class, owner, row, traits"] --> SK["session_kinds: validated stat-keyed lookup"]
  CLI["seat quick --kind; existing Manager, seat, report and probe owners"] --> VOC["vocab.Start and backend spellings"]
  SK --> VOC
  VOC --> OC["OpenCode: birth metadata"]
  VOC --> CC["Claude: immutable birth labels"]
  VOC --> AGY["Neon: immutable birth labels"]
  OC --> CARD["card/1 reads the stamped lifetime class"]
  CC --> CARD
  AGY --> CARD
```

Every managed launcher resolves its kind before stamping `lifetime_class` and
`accounting_owner`. A program wins attribution, followed by `standing:<role>`,
then a helper or seat fork's parent's stamped owner, then the kind default.
`manager_fork` is a job; `conductor_fork` has Conductor lifetime but is not the
current Conductor. OpenCode forks clear stale parent class and owner.
`seat quick --kind` is optional; existing seat/helper defaults and native
model, fork and delivery behavior remain with their current owners.

Rule C in `session_card.lifetime_class` and `engine/meta/items.detail_of`'s
OpenCode Manager fallback are frozen historical/unmanaged readers, not extension
points. Phase A1 adds no launch-boundary refusals. Phase A2's strict presence
checks remain deferred until resident activation, the closed-cohort check and
the fresh-launch audit; the live one-row, three-runtime witness follows G2.

## The orthogonal assessment (W1-F1)

`session_card.assess(card, *, context=None, observed_at=None, now=None)` is the one pure
projection of a `card/1` plus explicit Program Core context. It returns six groups —
`identity`, `observation`, `lifecycle`, `work`, `collection`, `diagnostics` — and keeps
the 13 orthogonal facts separate instead of collapsing them into a coarse boolean. It
performs no I/O and reads no clock: every time is a parameter, and unknown evidence
stays `unknown`/`None`. Its single-rule companions are:

- `session_card.LIVE_PHASES = frozenset({"starting", "running", "waiting", "recovering"})`
  is the sole canonical live-phase set. W1-F1 readers import it; W1-F2 migrates the
  remaining consumers.
- `session_card.effective_phase(card, watched_count=…)` is the sole owner of the
  `done` + owned-watches → `waiting` promotion.
- `session_card.lifecycle_state(card, archived=…, fresh_socket_gone=…)` is the sole
  card/1 lifecycle truth table, and `rules.session_state` delegates to it. H19's K1 latch
  ordering keeps unknown ownership (`process == 'unknown'` while `forgotten` is falsy) and
  stale observation (`_not_current`) fail-closed `(None, None)` strictly before the
  `operator_force_closed` and `archived` endings, while an alive or draining process whose
  work phase is unknown still reads `('open', None)`. It includes
  A1 Fix 1: an unspawned Claude `launch_failed` (`generation == 0`, `has_run_dir` not
  `True`) reads `ended/launch_failed`, and an absent unoccupied Neon `done`/`attention`
  card with `native_id is None` reads `ended/no_native_id`.
- `session_card.collection_bound(card, code)` is the sole canonical close bound.
  W1-G removes the transitional alias alongside the host collector retirement at its join.
- `session_card.may_close(card, mode="handover")` preserves current observation,
  process readiness, active turns, pending inputs, retries, work and schedule coverage,
  schedules, advisories, never-started jobs and holds. It bypasses only scheduled
  recovery, background waits and the settlement/grace clock. Database/RPC `force`
  remains distinct from the historical card mode `forced`.

**Closed structured reasons (H19).** Every live reason is one closed object
`{'code', 'subtype', 'detail'}` built only by `session_card.reason_obj`: `code` is a member
of `SEND_CODES`, `CLOSE_CODES`, `CLOSE_ELIGIBILITY_CODES`, `BLOCK_CODES` or `DIAG_CODES`
by call site and never carries a colon; `subtype` is the optional closed parameter
(`own_turn`, `background_level_unknown`); `detail` is a small JSON value. A `card/1` item's
key is the 3-slot `[subject, generation, {'code', 'subtype'}]`; `phase_reason_codes`
produces the structured `DIAG_CODES` reasons that `phase_reasons` renders into display
prose; the `_REASON` regex is deleted; and `normalize_legacy_reason` /
`normalize_legacy_item` are isolated to reading pre-cutover historical snapshots, forbidden
on every live path by the C23 static guards in `scripts/test_engine_guards.py`. A close
projects `collection_blocked` as `{'code': 'collection_blocked', 'subtype': <code>,
'detail': None}`, and `engine/meta/closes.py:_seed` starts its one-shot seed readback on one
structured `ReasonObj` with `code == 'advisory'` and `subtype == 'background_level_unknown'`,
never on a colon-string equality.

Unknown is never idle: a missing or malformed card, a non-current writer
(`writer.stalled`/`writer.behind`), or `silent`/`not_offered`/`not_indexed` backend
coverage makes observation `unknown`, `turn_live` and `settled` `None`, and
`socket_occupied` fails closed `True`. `!turn_live` never implies `settled=True`.
`Room.session` exposes the assessment beside birth-stamped `accounting_owner`, and
`Room.sessions(running=True)` selects `state IN ('starting','open')` with
`session_card.LIVE_PHASES`, so a `starting` session or a `done` session with owned
watches stays live while unknown cards and silent feeds stay excluded.

```mermaid
flowchart LR
    TOML["config/session_kinds.toml"] --> SK["session_kinds.catalog() · _DEFAULT_RAW fast path · MappingProxyType"]
    SK -->|"1 stat / worked_at"| RULES["engine/meta/rules.py · program_work / worked_at / program_status / session_state"]
    CW["claude_headless/card_writer.py · claude_card (+has_run_dir)"] --> SC["session_card.py · LIVE_PHASES · effective_phase · lifecycle_state (unknown ownership fails closed before force-close and archived) · collection_bound · assess (13 facts) · reason_obj · phase_reason_codes · closed SEND/CLOSE/BLOCK/DIAG code sets"]
    SC --> RULES
    RULES --> META["engine/meta · Meta.programs / _program_view / _session_view / _lifecycle_fix1_reclassify"]
    META --> ROOM["engine/room.py (Store.reader only) · programs / program(running=) / sessions(running=) / session(+accounting_owner,+assess) / holds / health"]
    SEATSQL["seats_tenures / seats_items / seats_duties / engine_heartbeat (read-only SQL)"] --> ROOM
    ROOM --> CLI["oc.sh room · read questions and explicit allocator, close and hold commands"]
    PROC["scripts/engine/state/process.py (I-9 read_process/capture_witness)<br/>scripts/proc_witness.py CLI (deleted proc_witness/witness_matches;<br/>host.py:31,250 host.witness still imports deleted proc_witness)"] --> HW["host.witness"]
    ROOM --> HOLD["Room.holds(program, session, index_only=True)<br/>answered envelope plus data.ok is True"]
    HOLD --> FENCE["conductor_fence: CLI mutations exit 5<br/>wait arm and each lap: handed over or honest unknown"]
    HOLD --> PRE["OpenCode retired-conductor-guard plugin<br/>Claude dedicated PreToolUse callback<br/>Neon direct and lazy Workflowy pre_tool"]
    PRE --> WF["Contracted mutating node / anchor / tag verbs only<br/>read-only inspection remains available"]
```

These fences apply only to birth-stamped Conductor lifetimes with a bound program,
including Conductor forks; Managers, workers and operators retain their existing
paths. A definitive hold refusal is still a successful Room read (`envelope.ok` is
true, `data.ok` is false, and `room holds` exits 0); mutation owners require both
levels to authorize the effect. Unknown authority exits 5, never a fabricated
handover. The OpenCode plugin calls the canonical `oc.sh room holds` launcher
with a 5 s bound, not duplicate SQL. Claude and Neon call the same Python Room
authority in process. CLI identity is read through Room.me or an explicit session;
when the store cannot open and no Conductor identity is known, an unclassified caller
passes through rather than locking out Managers, workers or operators. A known
Conductor's false or unreadable hold always exits 5. Its own bound program supplies
the hold scope, including new-root creation and self-resume before successor binding.

## Single-carrier card facts (W1-F3)

`session_card.card(...)` is the one author of `card/1`'s optional `display` and `context`
fields, and `session_card.prompt_drift_of(card)` is the one reader of the launch's
`prompt_drift`. `_context()` validates `CONTEXT_STATES`/`CONTEXT_SOURCES` and caps its
deterministic JSON at `CONTEXT_MAX_BYTES = 512`; `card_writer._claude_context` sums input +
cache read + cache creation (output excluded), while `_neon_context` projects Neon's report,
forces `cache_creation = 0`, and flips compaction to `state = 'unknown'`. `lifecycle_state`
is the 13-step orthogonal table: unknown ownership (`process == 'unknown'` while `forgotten`
is falsy) and `_not_current` read `(None, None)` before the `operator_force_closed` and
`archived` endings, while an alive or draining process with unknown work reads
`('open', None)`. `may_close(mode='handover')`
admits a retired Conductor's lingering waits, stale retired own turn and historically
compacted pre-invocation receipts while an active non-retired turn stays protected.
`catalog/cards.py:CARD_FORMAT = 5` makes the warm restart restage `card1.context`; the
public `account` drops `config_dir` while an optional integer `epoch` survives, and a fault
code `turn_interrupted_by_exit` joins the card vocabulary.

```mermaid
flowchart LR
    subgraph HOSTS["Runtime Host Core (Warm Restart Restages)"]
        CL_STORE["host.sqlite3:sessions<br/>last_completed_model_call + context_windows<br/>CARD_FORMAT 4→5 background restage"]
        NE_STORE["host.sqlite3:agy_sessions + agy_sources + agy_delivery + agy_cards<br/>(retired agy_records dropped; agy_context.context_report reads<br/>agy_sources.last_model_invocation_json + unpaged agy_delivery)<br/>Runtime._warm_backfill_slice card1.context restage"]
        DIAG["Host RPC ONLY: agy_reads.answer<br/>mcp_context_context_status · oc_agy --diagnostics · oc_ask"]
        NE_STORE -->|"fat sibling (host-internal)"| DIAG
    end
    subgraph CARD["Pure Single Carrier (session_card.py)"]
        ADP_C["card_writer._claude_context"]
        ADP_N["card_writer._neon_context"]
        SC["session_card.card(..., context=None)<br/>_context() &lt;=512 B · prompt_drift_of()"]
        CL_STORE --> ADP_C --> SC
        NE_STORE --> ADP_N --> SC
    end
    subgraph ENGINE["Engine Room (store.py + meta + room)"]
        META["Meta._plan (1 SQLite BEGIN IMMEDIATE tx)<br/>facts['card1'] (AGY_FACTS['context'] DELETED)<br/>full _card_context_fingerprint → queues 'session.context' in plan.events<br/>(suppressed if seat.ended already fired for sid)"]
        EV["engine_events DROPPED at P1 (ENGINE_SCHEMA step 10; Tx.event/META_KINDS removed)<br/>'session.context' still listed in oc_inbox_agent.RECORD_ONLY"]
        RM["Room._session_data<br/>generation · account · display · prompt_drift · context"]
        SC --> META --> EV
        META --> RM
    end
    subgraph READERS["Zero-Fallback Consumers"]
        APP["ClaudeHostObserver.follow (alias ClaudeList, claude_live.py:2127)<br/>reloads any cc-/agy- event → _merge_room_host<br/>lastContext & contextReadout (unknown if None;<br/>context_readout_for_uuid DELETED)"]
        SB["switchboard/checks.py:context_of<br/>reads card/1.context (Claude RPC DELETED)"]
        CLI["oc_claude · oc_agy · oc_managers · oc_engage<br/>Room._session_data (neutral prompt_drift copy)"]
        EV --> APP
        RM --> APP & SB & CLI
    end
```

## Close, handover and release (W1-G)

`engine/meta/closes.py` owns `meta.closes`, independent of the rebuildable index's
schema counter. One `(session_id, generation)` row retains its `close_id`, typed
decider, admission, process absence and release checklist. A resumed generation
does not replace an older stuck release. `Room.closes` and the session assessment
read those rows without admitting a schema; only commands and the keeper write.

```mermaid
flowchart LR
  K["Keeper.run_pass · 5 s"] --> C["Close.step · bounded 64-row pages"]
  R["Room.close / hold / release_hold · explicit command store"] --> A["Close.admit · zero-slot admitted row"]
  L["oc_launch · successor already bound"] -->|"retire predecessor; exclude calling ancestry"| D
  L -->|"admit handover"| A
  A --> DB[("meta_session_closes · PK session_id,generation")]
  A -->|"Door injected: within per-runtime cap"| D["Door.close_session / retire_session"]
   C -->|"host_unreachable alone blocks its runtime<br/>per-session witness_missing never poisons siblings"| DB
  C --> P["session_card.assess / may_close · pure policy"]
  C --> I["Meta close intake → seats/watch.reconcile"]
  C -->|"queued admitted; injected futures"| D
  D -->|"generation + close_id + mode + decider"| H["Host.close_session: Claude → close_task.admit<br/>Neon → Runtime.close → close_task.admit"]
  H --> T["close_task.start / terminal / release_tick<br/>fresh gate at each signal"]
  T --> W["Syncer.release_session_watches · direct 50 ms retirement"]
  T --> N["natural exit: census, drain, lock cleanup, release"]
   T -.->|"card/1 release and release.previous<br/>missing exact-generation witness becomes release_stuck at 300 s"| C
  D -->|"handover only"| O["OpenCode shell DELETE + busy wake interrupt"]
  DB -.-> Q["Room.closes / session / health · read-only"]
  Q -.-> RA["oc_managers.reaping_health → server._reaping_status (paintReaping retired from sessions.js)<br/>numeric/boolean projection; non-green on any fault"]
```

Only `terminating` rows with `absence_proved == 0` occupy teardown slots:
at most four Claude and four Neon, with no mode exemption. Queued `admitted`
rows, process-absent and release-stuck rows, seeds, and OpenCode retirement
occupy zero slots. `Room.close` and `oc_launch` insert the zero-slot row;
dispatch belongs to the keeper through its injected Door, or to `Close.admit`
only when a Door is injected, and only while that native runtime is under its
cap (OpenCode retirement is uncounted). `Close.step` polls the keeper's injected
futures, bounded 64-row pages at a time, and never waits for a native exit.
Automatic admission requires a current witness, complete work
(`assessment.work.settled`), the class grace, no holds, watches or active close.
An ineligible resident session whose code has a `collection_bound` is projected
as the structured reason `{'code': 'collection_blocked', 'subtype': <code>, 'detail': None}`
with that bound, never a `stalled` item; a code
with its own item and an unknown witness are left to their owners. A current
card with unknown work can have no cached lifecycle value on a cold
index. The bounded candidate page includes those unread lifecycle rows for
honest collection diagnostics, without inferring settlement or bypassing the
pure admission gates. A never-tasked
Claude session whose only blocker is the one structured `ReasonObj`
`{'code': 'advisory', 'subtype': 'background_level_unknown', 'detail': None}` gets one
`Door.seed_readback` per work revision when `Close._seed`'s other guards hold (at most four
per pass), taking no termination slot, and never through a colon-string equality. At 60
seconds a wedged teardown becomes `close_stuck` and
frees its slot; outstanding release after 300 seconds becomes `release_stuck`.
Release completes after witnessed absence, an empty checklist and a witnessed
`released_at`. The pre-W1-G exception requires a current exact-generation card,
`process.state == 'absent'`, explicit `absence_proved is True`, integer zero
`unreleased_generations`, no close state beyond `none`, no termination start and
`finished_by` absent or `already_absent`; only that legacy cohort settles without
a release object. Missing current or older-generation witnesses become
`release_stuck:witness_missing` at 300 seconds; unchanged stuck readings do not
bump their version. Only `host_unreachable` blocks sibling dispatch or degrades
host-wide durability. Witness `watches` is normalized to stored `syncer_watch`.
The Claude and Neon card writers publish the optional generation release
checklist, including `previous` generations, through the existing Catalog and
Meta card adapters. Close identity and preemption evidence survive card
construction too. Historical cards without that evidence remain readable;
absence alone, without the complete legacy proof above, never fabricates release.
The Catalog's internal derivation stamp is `CARD_FORMAT = 5` (`catalog/cards.py:42`; bumped
through 4 for generation release checklists and 5 for context/account/display; the public format is still
`card/1`), so pre-activation Claude cards restage through the existing bounded
background runner. Neon's existing 64-row warm-list slices mark only gone
executions whose stored release is missing from an otherwise published card,
then reuse the existing publisher; no second historical walk or startup
blocking pass is added.

`Door.close_session` sends the frozen request; `Host.close_session` routes Neon to
`Runtime.close` and Claude to `close_task.admit`, and both read any durable
receipt for idempotence first. With the session `command_lock` held, admission
evaluates the pure `session_card.may_close` gate and stamps `close.state='closing'`;
the request answers at the first native effect or preemption, without awaiting
process exit. Native effects await the existing durability fence (`syncer.durable`
or the runtime's `durable` seam). `close_task.start` and the native writers run the synchronous
`close_task.preflight` on the fresh card after the durability fence immediately
before each EOF, `SIGTERM` or `SIGKILL`, still under `command_lock`; a refusal is
`close_preempted:<code>`, sends no signal and leaves `Close.step` to record
`cancelled` with `finished_by='preempted'`.
The engine's explicit `operator`, `handover` and `force` readmissions can retry
a cancelled generation through the fresh live gate; an old preemption receipt
is not a permanent refusal. Closing, exited and released receipts remain
idempotent.
`force`/`final`/`setup_cleanup` bypass gate refusals, and `force` stamps
`operator_force_closed`; `handover` cancels scheduled recoveries and waits only
after admission. An OpenCode session settles logically in every non-handover
mode, with no shell deletion; only `handover` retires its shells, and
`oc_launch` post-bind calls that retirement directly.
An already-absent exact generation also durably ends its obsolete host
collector items whose structured reason has `code == 'stalled'` through the existing item owner. Meta's normal
card intake then clears inherited stayed watch rows instead of reopening an
unclosable cause. This sends no OS signal, changes no other generation's
causes, and does not migrate the retained legacy wrappers.

`close_task.terminal` keeps the natural-exit path (binding census, pipe drain,
owner-lock cleanup and `release_tick`). `release_tick` calls
`Syncer.release_session_watches` directly with a 50 ms budget and removes
`syncer_watch` only when `remaining == 0`; it no longer polls `syncer.entries` or
waits on `Syncer._tick`. An attached Syncer keeps its group durability mode: a slow
cycle (over 5 s) marks `syncer_lag`/`durability_degraded` while the worker stays
`running`; a dead worker gets at most three restarts in a rolling minute, and
exhaustion publishes `state='unhealthy'`, `host_durability_unhealthy=True`, fails
durability barriers with an explicit `OSError`, and still retires watches.
Group cycles synchronize raw and channel files before the WAL; Reader and
acceptance barriers still wait for that durability fence.
The pre-existing `_start_mode` / `sync_switch` selector can explicitly choose
inline mode for the next host start; `attach()` then returns no Syncer.
`Syncer.durable` also synchronizes directly outside a run (during `starting` or
`stopped`). Neither is a runtime escape from group durability: slow or failed
group cycles never change to inline mode, and no retired fallback state remains.

Retired-Conductor admission reads the successful `Room.holds` envelope's
`data.ok is False` and only `handed_over` or `sealed`. Native handover uses the
pure rule table above. OpenCode has no per-session OS process, so its separate
retirement branch checks current turn, work, schedule, input and hold facts and
the qualified 30-second self-resume-shell drain. Immediate post-bind retirement
excludes the calling shell ancestry; failure preserves the already-bound successor
receipt. The keeper is the level-triggered backstop, not a private host reaper.

`Room.health()` reads `Meta.close_health()` (backed only by
`Close.health_summary`) without ensure or native calls. `data.closes` carries
`populated_by='w1-g'`, `closes_in_flight` (only `terminating` with
`absence_proved == 0`, counted separately for Claude and Neon; OpenCode is always
zero), list-shaped `close_stuck` and `release_stuck` receipts, and
`host_durability` from the cached `health.syncer` witness (`status`, `unhealthy`,
`syncer_lag`). Top-level `status` reads `degraded` while either list or a
degraded/unhealthy durability witness exists, and `unknown` when the keeper is
stale or missing or a non-terminal native close has no readable witness; with no
active native close it can read `ok` while `host_durability.status` is still
`unknown`, and the reaping projection below treats that as unavailable, never
green. `oc_managers.reaping_health` joins those facts with the lifecycle
resident/past-grace counts and the watch queue, projecting numeric `close_stuck`
and `release_stuck`, boolean `host_durability_unhealthy` (true for degraded or
unhealthy durability, or a non-empty unhealthy witness list), dict
`closes_in_flight`, and `available`/`degraded` with a warning line;
`transcription-pane/server.py:_reaping_status` calls it (`paintReaping` was retired from
`transcription-pane/static/sessions.js`, leaving server-side `_reaping_status` and `#sessions-reaping` CSS).

Existing by-hand closes stay compatible but outside this ledger: `oc.sh seat close`
through `seat_turn.close` asks Claude's `close_input` or Neon's legacy `close`
RPC, `oc_agy.close` uses that legacy branch, and `oc_claude.follow_up` uses
`close_input` only to clear a blocked or usage-halted process before a resume.
Those paths keep their host-side native effects and write no `meta_session_closes`
row; `Close.step` refuses automatic or handover admission for a card already
`closing`, so they are a compatibility boundary rather than a second authority.

Sources: `scripts/session_card.py:may_close,collection_bound,reason_obj,phase_reason_codes,SEND_CODES,CLOSE_CODES,CLOSE_ELIGIBILITY_CODES,BLOCK_CODES,DIAG_CODES,lifecycle_state`;
`scripts/engine/meta/closes.py:Close,Close.step,health_summary,_seed`; `scripts/engine/keeper.py:_close_pass`;
`scripts/engine/door.py:Door.close_session,Door.retire_session,Door.begin_close`;
`scripts/claude_headless/host.py:Host.close_session,Host.seed_readback`;
`scripts/claude_headless/antigravity.py:Runtime.close`;
`scripts/claude_headless/antigravity.py:Runtime._warm_backfill_slice`;
`scripts/claude_headless/card_writer.py:claude_card,neon_card`;
`scripts/claude_headless/close_task.py:admit,preflight,release_tick,terminal,retire_collection_items`;
`scripts/claude_headless/syncer.py:release_session_watches,durability_health`;
`scripts/engine/meta/items.py:project_closes`; `scripts/oc_managers.py:reaping_health`;
`transcription-pane/server.py:_reaping_status`.

## Send admission and delivery across the three runtimes

A message reaches a session through one of three runtime paths. Both Claude (`only_if_idle=True`)
and Neon (`only_if_idle=True`) delegate exclusively to one admission authority —
`session_card.may_send` (P2 §4.13 N1) — while Claude steers (`only_if_idle=False, steer=True`)
and OpenCode prompts use their native inboxes. Neon has no host-side message inbox/queue.

```mermaid
flowchart TD
  subgraph CALLERS["Senders"]
    STEER["oc_steer.run + --queue hold (Desk-408 re-resolution)"]
    ASK["oc_ask.ask (--when-idle revalidation)"]
    DOOR["engine Door.send (stateless per-attempt gate; surfaces typed SendBusy)"]
  end

  subgraph ONE["ONE only_if_idle Admission Gate (scripts/session_card.py::may_send, N1)"]
    MS["may_send(card, only_if_idle=True): NEON_BG_PROMPT_SUPPORTED = True<br/>turn in_progress -> own_turn · turn unknown -> unknown ·<br/>idle + open episode + unconsumed input -> pending_input ·<br/>idle + open episode + consumed inputs + bg work: admits past episode gate ·<br/>idle + open episode + no bg work -> episode_open ·<br/>wake pending -> wake_due · retry -> retry · wake unknown -> unknown (strictly pre-input)"]
  end

  subgraph CLAUDE["Claude Code (cc-)"]
    CS["NativeSession.send: only_if_idle delegates to may_send(claude_card);<br/>steer (only_if_idle=False) joins open turn via Claude native queue"]
  end

  subgraph NEON["Neon / Antigravity (agy-) — NO host-side inbox queue"]
    NS["Native.send (in command_lock): idle_blocker -> may_send; single pre-write batch<br/>(receipt + stdin.bin + control); awaits Native.writer() handoff BEFORE returning"]
    NW["Native.writer (sole stdin writer): control.possible_write=True -> final await durable()<br/>-> SYNCHRONOUS pre_write_gate() (0 awaits before stdin.write):<br/>refuse -> rollback not admitted + SendBusy | pass -> active_responses[rpc_id] + stdin.write(raw)"]
    STOP["Stop: the only hook that sets own_turn=idle; fully_idle=payload.fullyIdle<br/>fullyIdle=False preserves background tasks; qualified CF-32 receipts get own_turn_stopped + own_turn_stop_step"]
    RESP["Native.prompt_response: pops correlated rpc_id from active_responses;<br/>reconcile_receipts skips not-admitted/never-written & updates pending/unconsumed_inputs"]
    EXIT["Native.exited: fails pending RPC futures; clears active_responses;<br/>pre-write exit caught by pre_write_gate -> SendBusy(gone) -> rule 3 resume"]
    OMIT["Omitted Stop: planner/PostInvocation alone leaves own_turn=running;<br/>no secondary idle transition; a final reply without Stop can mark unknown"]
    CARD["card_writer.neon_card: own_turn -> turn.state;<br/>active RPCs or pending inputs -> open episode"]
    LIFE["Lifecycle: work_status -> session_card.phase<br/>parked wait can read waiting"]
    OCC["Writer exclusion: oc_agy.socket_occupied<br/>parked work still occupies the socket"]
  end

  subgraph OPENCODE["OpenCode (ses_)"]
    OP["oc_client.oc_prompt: native server inbox (steer / queue)"]
  end

  STEER --> ONE
  ASK --> ONE
  DOOR --> ONE
  STEER --> OP
  DOOR --> OP
  ONE -->|"cc- ok"| CS
  ONE -->|"agy- ok, including qualified parked bg waits"| NS --> NW
  NW -->|"native Stop boundary"| STOP
  NW -->|"correlated ACP reply, independent of Stop timing"| RESP
  NW -.->|"model ends without Stop"| OMIT
  STOP --> CARD
  RESP --> CARD
  OMIT --> CARD
  CARD --> LIFE
  CARD --> OCC
  NW -.->|"frontend exit"| EXIT
  NW -.->|"pre-write wake/exit: 0 bytes written -> SendBusy"| CALLERS
  ONE -->|"typed SendBusy; bg_rpc_open only with explicit false setting"| CALLERS
```

| Fact | Claude (`cc-`) | Neon (`agy-`) | OpenCode (`ses_`) |
| --- | --- | --- | --- |
| Who decides `only_if_idle` admission | `session_card.may_send` over `claude_card` in `NativeSession.send` (N1); caller `claude_gate` | `session_card.may_send` over `neon_card` via `idle_blocker`, linearized in `Native.writer()`'s synchronous `pre_write_gate()` (zero `await`s before `stdin.write`); caller `agy_gate` | OpenCode's server admits; `run_opencode`'s own refusals are policy (an idle worker), never turn state |
| A mid-turn message | admitted as a steer (`steer=True, only_if_idle=False`, native queue, next tool step); `only_if_idle=True` refuses `own_turn` | refused `own_turn` (`turn.state == 'in_progress'`) | admitted (`delivery: steer`, next step boundary) |
| A background wait after the model's turn | admitted (`primary_turn_open` is false -> `turn.state == 'idle'`, episode closed) | `NEON_BG_PROMPT_SUPPORTED = True`: an idle own turn with consumed inputs and background work can admit another prompt while an earlier RPC remains open; wake/retry/readiness/currency gates still apply. An explicit `bg_prompt_supported=False` retains `bg_rpc_open`, but is not the default | admitted |
| A wedged open episode with no background work | refused `episode_open` | refused `episode_open` (never `own_turn`; the close side projects the structured reason `{'code': 'collection_blocked', 'subtype': 'own_turn'}` with `collection_bound`, 900 s quiet or 10 800 s busy, and writes no `stalled` item) | n/a |
| An unconsumed input | refused `pending_input` (`unconsumed_inputs > 0`, fail-closed on legacy cards lacking `unconsumed_inputs`) | refused `pending_input` (`unconsumed_inputs > 0` or `episode.consumed is False`, fail-closed on pre-H4 cards/records) | queued |
| Pre-write wake or exit race | refused pre-input inside `command_lock` | caught by `Native.writer()`'s synchronous `pre_write_gate()` after the final `durable()` with zero `await`s before `stdin.write(raw)`: rolls back `receipt` & `control` (`not admitted, write_intent=False, possible_write=False`), writes zero stdin bytes, raises typed `SendBusy` (`own_turn`/`gone`/`closing`), and re-admits exact-match retries cleanly | n/a |

**Current parked-wait admission.** `session_card.py` sets `NEON_BG_PROMPT_SUPPORTED = True`.
The multi-RPC transport tracks `active_responses`, `unconsumed_inputs` and `final_response_seq`;
the synchronous pre-write gate admits qualified idle-turn background waits without discarding
running tasks. CF-32 stamps positively consumed active receipts at a clean, reconciled
`Stop(fullyIdle=False)` with `own_turn_stopped` and `own_turn_stop_step`. `agy_reads.turn_reply_page`
can then bound that input's reply before a later wake, without fabricating wire `responded` or
`completed`. The old M9 measurement still records `verdict: "M9-B"` and deferred ACP replies;
it is historical transport evidence, not the current default admission setting.

Send admission and handover answer different questions: `may_send` can admit a qualified Neon
parked background wait whose turn is idle but whose episode is open, while
`may_close(mode='handover')` still enforces rule 6 and refuses `own_turn` whenever that episode
is open. Only recovery, `wake_due`/background-wait and grace clauses are bypassed, so a parked
wait with an active RPC stays send-admissible and is not handover-closeable until its episode
closes.

**Four different questions.** `session_card.phase` decides lifecycle; `oc_agy.socket_occupied`
decides writer exclusion; `session_card.may_send` decides Send admission. A qualified parked
background wait can be `waiting`, occupied and send-admissible at the same time.
`Stop` is the only native hook that changes an already-running own turn to `idle`
(setup initializes an unused generation idle). A completed planner response or `PostInvocation`
without `Stop` leaves `own_turn='running'`, hence `turn.state='in_progress'` and `own_turn`
refusal. A later final ACP response with no current Stop witness can mark it `unknown`,
but never repairs it to idle. That omitted-Stop defect is distinct from supported parked waits;
there is no secondary end-of-turn transition in this code.

Sources: `scripts/session_card.py:NEON_BG_PROMPT_SUPPORTED,may_send`; `scripts/claude_headless/card_writer.py:neon_card,claude_card`;
`scripts/claude_headless/antigravity.py:idle_blocker,Native.send,Native.writer,Native.prompt,Native.prompt_response,Native.reconcile_receipts,Native.exited,Runtime.hook`;
`scripts/claude_headless/host.py:NativeSession.send`;
`scripts/oc_steer.py:claude_gate,_claude_gate,agy_gate,agy_queue,claude_queue,run_opencode`;
`scripts/oc_client.py:oc_prompt`; `scripts/oc_agy.py:socket_occupied`; `scripts/claude_headless/agy_reads.py:turn_reply_page`;
`scripts/engine/door.py:ClaudeAdapter,AgyAdapter,OpenCodeAdapter`;
`docs/measurements/host-reaper/m9-neon-bg-prompt.json`.

## The per-generation `source` row (`agy_sources`): its writers and its readers

Each Neon generation has one `agy_sources` row in `host.sqlite3`, keyed by `(host_uuid, generation)`
(one of the five typed Neon control tables replacing the retired `agy_records` table dropped by
`Store.__init__`; see [host store](opc-host-store.md)): the native transcript reference
(`path`, `artifact_root`, `native_session_id`) and what the host has observed of it
(`offset`, `prefix_sha256`, `tail_sha256`, `last_step`, `file_identity`, `pending`,
`prefix_ok`, `reconciled`, `continuity_lost`, `reason`, `attached_prior_offset`,
`attached_prior_last_step`, `last_model_invocation_json`, `body_json`). Rows are never deleted
while the execution's records stand, so every superseded generation keeps its row until
`Host.forget_neon` / `run_neon_forget` deletes `NEON_FORGET_TABLES`.

```mermaid
flowchart LR
  subgraph WRITERS["Writers (Store.agy_put/agy_put_encoded; rows retained until Host.forget_neon)"]
    OBS["Transcript.observe -> observed (path, native_session_id, offset, prefix, last_model_invocation_json)"]
    UNAV["Transcript.unavailable -> unavailable (prefix_ok=False / continuity_lost, pathful or pathless)"]
    ATTACH["reconcile_history_on_attach -> observed (seeded) | awaiting_hook (pathless, offset=0) | unavailable"]
  end
  SRC["host.sqlite3:agy_sources (host_uuid, generation)<br/>(retired agy_records dropped; Store.agy_get/agy_records('source') route here)"]
  CLS["Writer-owned total classifier: agy_context.classify_source (§5.3a, N11)<br/>-> corrupt | unavailable | observed | awaiting_hook"]
  subgraph HOST_READERS["Host-internal readers"]
    CARD["neon_card / agy_reads.card_body / agy_observer_worker / agy_delivery: current generation only<br/>(collector.py passes source={} without querying agy_sources)"]
    MULTI["host multi-gen scans (agy_context / agy_lifecycle / antigravity): skip offset==0 / <=capture_base_offset"]
  end
  subgraph EXT_READERS["External / cross-generation direct RO SQLite readers"]
    USAGE["oc_usage_neon.read_calls (H4.2): queries agy_sources/agy_sessions/agy_sends, calls classify_source;<br/>enforces generation-independent possible_generations witness (fails closed on corrupt, continuity_lost, or uncovered gen)"]
    CONV["History &amp; conversation readers (adapters/agy_transcript.py, oc_history.reduce_antigravity):<br/>read transcript_full.jsonl on disk (no stored native-body or events table);<br/>agy_transcript.read_synthetic_steps reads agy_sends + agy_sources directly RO"]
  end
  OBS --> SRC
  UNAV --> SRC
  ATTACH --> SRC
  SRC --> CARD
  SRC --> MULTI
  SRC --> CLS --> USAGE
  SRC --> CONV
```

- **A pathless row is a normal state, not damage.** A generation attached with no prior
  hook reference, or whose attach found the prior transcript lost or replaced, starts
  pathless (`Transcript.unavailable` copies the new generation's default row, which has no
  `path`); one with no prior reference gains a path at its first hook; a generation closed or superseded
  before that hook keeps its pathless row for good.
- **One total writer-owned classifier (`agy_context.classify_source`, P2 §5.3a, N11).**
  Host-internal single-generation and capture-chain readers keep their scoped reads through
  `Store.agy_get('source', …)` and `Store.agy_records('source', …)`, which query the typed `agy_sources`
  table (`agy_records` as a SQL table is dropped). External cross-generation usage readers
  (`oc_usage_neon.read_calls`) query `agy_sources` directly and classify every row exclusively through
  `agy_context.classify_source` (`corrupt` → `unavailable` before `observed` →
  `observed` → `awaiting_hook` → `corrupt` catch-all), enforcing the generation-independent
  `possible_generations` completeness witness: failing closed on any `corrupt` row, any
  submitted generation with `continuity_lost=True` (current or superseded), or any submitted
  generation lacking intact `observed` coverage at `g' >= gen`, while treating zero-work
  pathless attaches as benign.
- **Conversation & History readers (`host.sqlite3` is control-only).** `host.sqlite3` retains no stored
  native conversation-body rows or v1 `events` payload table (`Store.__init__` drops them; see
  [host store](opc-host-store.md)). History (`oc_history.reduce_antigravity`) and conversation readers
  read native bodies directly from disk (`transcript_full.jsonl`) via `scripts/adapters/agy_transcript.py:read_session`,
  while `agy_transcript.read_synthetic_steps` opens `host.sqlite3` directly read-only and queries
  `agy_sends` and `agy_sources` (`generation -> native_session_id`) for synthetic-step attribution.

Sources: `scripts/claude_headless/store.py:agy_control_schema,agy_get,agy_records` (methods reading typed `agy_sources`);
`scripts/claude_headless/agy_context.py:SourceStatus,classify_source,Transcript.source,Transcript.unavailable,Transcript.observe`;
`scripts/claude_headless/agy_lifecycle.py:reconcile_history_on_attach`;
`scripts/claude_headless/card_writer.py:neon_card`; `scripts/claude_headless/agy_reads.py:card_body`;
`scripts/claude_headless/agy_delivery.py`, `agy_observer_worker.py`, `antigravity.py` (calling `Store.agy_get('source', …)` / `Store.agy_records('source', …)` over `agy_sources`; `collector.py` passes `source={}` without querying `agy_sources`);
`scripts/oc_usage_neon.py:read_calls,_native_rows`; `scripts/adapters/agy_transcript.py:read_session,read_synthetic_steps`; `scripts/oc_history.py:reduce_antigravity`.

## Neon account switch, start gate, and machine quiet reading

Every Neon generation and every `agy usage` quota read passes through one host-owned spawn section (`Runtime.spawn_lock`). No caller compares accounts, and no script invokes `agy` directly (N10).

```mermaid
flowchart TD
  subgraph CARD["scripts/session_card.py — card/1"]
    SC["card/1: account, may_send rule 3 (account_unknown for unstamped absent Neon), may_close, settled, phase"]
  end

  subgraph HOST["Claude host core loop (antigravity.py, host.py, store.py)"]
    STARTS["launch, fork, resume, load: every new Neon generation"]
    ADMIT["Runtime.admit_generation: start gate + login_account() (id_token_email -> subscriptions.json -> SHA-256 identity) + stamp check"]
    NOWRITE["Refusal writes nothing: neon_gate_closed, account_unknown, account_mismatch; login_changed also latches gate closed"]
    SPAWN["Native.setup spawn section under Runtime.spawn_lock: re-admit, durably write record.account before exec, then channels.spawn / spawn_pipes"]
    INIT["initialize: run check_login_structure + binary program-name check on unseen agy version"]
    READY["Ready re-read before first input: re-read login_account(); mismatch ends setup with no input written"]
    SETUPF["Failed or refused setup: close_task.run from terminate, decider collector ref setup_refused:code (no_process before exec)"]
    SENDS["Native.send on a live generation: duplicate lookup first, then verify_send_account() before writing any receipt"]
    GATE["antigravity neon_gate (status | close | open) & drain: writes lifecycle.neon_gate under spawn_lock, bumps epoch"]
    QREAD["antigravity quota_read: spawns agy usage --json --log-file under spawn_lock; waits off loop; decodes google.rpc.ErrorInfo VALIDATION_REQUIRED with validation_url"]
    HEALTH["health.lifecycle.neon: gate, host_closed, login_account, login_check, local validation_required, live sessions"]
  end

  subgraph MACHINE["Machine process table (census.py, worker thread)"]
    QUIETR["census.agy_processes: one pass over /proc/*/comm (all users, exact agy) and host-user /proc/*/fd (login file + deleted + inode); login file stat start/end"]
    QANS["health(neon_quiet=True) or oc.sh neon_switch quiet (10 s fallback without host): yes, no, or unknown"]
  end

  subgraph STORE["host.sqlite3"]
    META["meta table: lifecycle.neon_gate {state, epoch, account, at, decider, reason}"]
    RECS["agy_sessions (record.account, generation_history[].account)<br/>agy_sends (inherited input outcome=unknown) · agy_cards (card1.account)<br/>(retired agy_records table dropped)"]
  end

  subgraph CLI["Operator & meter callers"]
    SW["scripts/oc_neon_switch.py (oc.sh neon_switch): quiet, check (JSON keys + agy binary name), drain, gate status|close|open"]
    METER["oc_usage_neon (H2.6): calls antigravity quota_read; drain outgoing save and open first-read hooks"]
  end

  STARTS --> ADMIT
  ADMIT -->|"admitted"| SPAWN
  ADMIT -->|"refused"| NOWRITE
  SPAWN -->|"refused under spawn_lock"| SETUPF
  SPAWN -->|"spawned"| INIT --> READY
  READY -->|"mismatch or unknown"| SETUPF
  SENDS -->|"stamp identity vs login_account()"| ADMIT
  GATE -->|"one-use epoch-bound token"| QREAD
  GATE --> META
  ADMIT --> META
  SPAWN --> RECS
  RECS --> SC
  QUIETR --> QANS
  GATE -->|"switch / login_changed / activation open"| QUIETR
  SW --> GATE
  SW --> QANS
  METER --> QREAD
  GATE --> HEALTH
  QREAD -->|"local validation_required state"| HEALTH
```

## Key invariants

- **One account reader (`antigravity.login_account`):** reads `id_token_email` by JSON key from the Neon login file (retrying once after 100 ms for a mid-write file), lowercases it, hashes it to a 16-hex SHA-256 `identity`, and maps it through `subscriptions.json` to `neon:<label>`. Never reads, logs, hashes, or returns the `token` object or raw email address. All comparisons use `identity`, never `label` (R2-1).
- **One durable start gate (`meta['lifecycle.neon_gate']`):** created closed on H2's first start (`reason='activation'`, `decider='collector'`, `epoch=1`; R2-3). Survives warm restarts and `SIGKILL`. Unannounced login changes while open refuse `login_changed` and latch the gate closed; per-call unreadable logins refuse `account_unknown` without latching an open gate (N4).
- **One spawn lock (`Runtime.spawn_lock`):** serializes `Native.setup` exec, `neon_gate` mutations, `drain`'s close, and `quota_read`'s `Popen`. Once `neon_gate close` or `drain` returns, no previously admitted generation or queued quota read can spawn a new `agy` process.
- **One machine-wide quiet reading (`census.agy_processes`):** answers `yes` only when the `/proc` scan is complete (no `hidepid`, no `comm` error, no host-user `fd` error), zero processes of any user have `comm == 'agy'`, zero host-user processes hold the login file (including `(deleted)` and inode matches), and the login file did not change during the scan. `oc.sh neon_switch quiet` falls back to `census.agy_processes()` locally if the host does not answer within 10 seconds, exiting `0` only on `yes`.
- **Switch-open verification (d4, A1–A2):** an open onto a new account (or from `activation` or `login_changed`) checks quiet (`not_quiet`), enrolled login identity (`account_not_expected`), and a fresh `quota_read` through an in-memory one-use epoch-bound token requiring exit 0 and the `Gemini Models` group with both `5h` and `weekly` `remaining_fraction` and `reset_time` (`quota_unread`), or typed `google.rpc.ErrorInfo` `VALIDATION_REQUIRED` carrying `validation_url` in local state only (`validation_required`).
