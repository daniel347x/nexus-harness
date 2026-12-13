# Neon host: execution, evidence, read cost and process lifetime

Beacon topic: `opc-neon-host`. Related topics reviewed: `opc-seat-lifecycle`
([lifecycle diagram](opc-seat-lifecycle.md)) and `opc-neon-usage`
([usage diagram](opc-neon-usage.md)). This describes the W6 join's as-built
candidate behavior, not a target design; publication and activation remain
Manager-owned. H1 contract: [ap:NQ6Z23]. R2 supplies stored cards and the observer, R3 the kept
order, R4 Reader routing and indexed resolution, and R5 deferred durability.
Published source is not proof that the running host has loaded it.

## One host, a separate native owner

`agy-<host UUID>` identifies a host execution. `native_session_id` identifies the
Antigravity conversation; `generation` identifies its frontend attachment. These are
not Claude `cc-` identities or OpenCode `ses_` identities.

```mermaid
flowchart TD
    subgraph CALLERS["Callers: every request carries caller and operation labels"]
        CLI["oc_* scripts: waits, steer, seat, desk"]
        APP["Manager App"]
        KEEP["Engine keeper: Meta feed"]
        HIST["History capture, memory ingest"]
        HOOK["Neon hooks: per-callback hook.py"]
        CTX["Neon context MCP: per-generation context_mcp.py; pure model-only projection for text and structured output"]
    end
    DOOR["Front door: reader_bound(packet)"]
    READER["Reader query workers; changes from zero uses the bulk worker"]
    AR["agy_reads.answer: state, card, filtered list, changes, select, inputs, turn_reply, receipt, resolve, delivery, unbound context; stored rows and ranges only"]
    subgraph CORE["Host core loop"]
        RT["Runtime.dispatch: launch, send, close, fork, resume, load, bound context, _hook, _hook_emitted"]
        RO["Runtime.reconcile_owned(view): the one observe-and-reconcile sequence: the live session at a native boundary; a shadow view for the observer"]
        OB["Runtime.observer_tick: one request a tick; Runtime.apply_frame applies a shadow job's frames, each checked against records_version"]
        SC["Runtime.store_card: compare-and-set on agy_versions.version"]
        BF["Host.lifecycle_tick: Runtime.backfill_tick, one marked card a tick, warm ended/pipe backfill in 20 ms slices, and one kept-order step: a sweep batch, a build batch of at most 500 rows (Store.agy_order_rebuild) or its flip"]
    end
    PUB["Runtime.card_publisher: card_body and its context report in a worker thread, own read-only connection"]
    SH["agy_observer_worker process: the stat, then reconcile_owned on a shadow view (read-only snapshot, buffered puts); frames of at most 200 puts and 1 MiB; one job at a time; killed and restarted when a job stalls"]
    subgraph DB["host.sqlite3: one writer, the core"]
        T1["agy_sessions, agy_sends, agy_sources, agy_delivery, agy_live: written only on change; a changed write marks agy_backfill.card = 0; direct records_version accounting"]
        T2["agy_cards: one stored card per execution, at its version"]
        T3["agy_backfill: persistent card and order marks (ordered, order_epoch, building_epoch, schedule); agy_meta.derived_version"]
        T4["agy_event_order: each execution's conversation in the pin's order, under order epochs; agy_receipts_by_acceptance index"]
    end
    Owner["Native: one ACP writer, stdout and stderr drains, exit observer"]
    Front["agy acp --process-per-session, its worker, context MCP and hooks"]
    CLI --> DOOR
    APP --> DOOR
    KEEP --> DOOR
    HIST --> DOOR
    HOOK --> DOOR
    CTX --> DOOR
    DOOR -->|"stored Neon operations; Reader on and attached"| READER --> AR
    DOOR -->|"boundaries and mutations"| RT
    DOOR -->|"stored operations while Reader off or unattached"| RT
    RT -->|"same stored answer, on the core"| AR
    AR -->|"read only"| DB
    RT --> RO
    RT --> Owner
    Owner <-->|"ACP frames over FIFO and files, or legacy pipes"| Front
    RO -->|"writes mark the card; a native row's order row in the same transaction"| T1
    T1 --- T4
    AR -->|"events, turn_reply by order range; inputs by receipt index range"| T4
    Owner --> T1
    T3 -->|"marked, newest write first"| PUB
    BF --> PUB
    BF -->|"plan or large catch-up computed in a worker thread; batches, flip and sweep written on the loop"| T4
    PUB --> SC --> T2
    SC -->|"new version; clears the mark"| T3
    OB -->|"next candidate"| SH
    SH -->|"frames, records_version read"| OB
    OB -->|"agy_put_encoded: marks the card as any write does"| T1
    SYNC["Syncer group round: deferred Neon commits and raw appends; effects await durable()"]
    DB --> SYNC
```

With the Reader switch on, the stored reads (`reader.NEON_READER_OPERATIONS`, and `context`
without a binding) go to the Reader's query workers (`changes` from 0 to the bulk worker), which
answer them by `agy_reads.answer` on a read-only connection; mutations and native boundaries
reach the core loop (`reader.reader_bound`, part 1 R4, [ap:NQ6Z23] §6). Part 1's R2 makes every Neon read
a stored lookup (`agy_reads.answer`): it observes nothing, writes nothing and computes no
card or report (N1). Observation happens only at native boundaries, in
`Runtime.reconcile_owned`: the hook, `Native.prompt_response`, the bound `context`,
`Native.exited` and a fork's source session. A changed `Store.agy_put` marks the
execution's card in its own transaction; the card publisher computes it off the loop and
stores it by compare-and-set. Until it does, reads answer `phase: unknown` with
`card_pending` or `card_stale`. Evidence that lands after a session's last boundary is
completed by the owner-side observer (below): its worker process runs the same
`reconcile_owned` on a shadow view, and the loop only applies the result in checked frames.

Synchronous parsing, JSON decoding and boundary file I/O still occupy the core
loop. Under group sync, Neon outer batches, observer frames and retained raw
writes defer sync to the existing round; spawn, prompt frames, ACP close and
hook responses await durability. Async lifecycle operations yield while waiting.

### Birth, attachment and retained ownership

`Runtime.launch` persists immutable launch facts and a registered execution before
creating `Native.setup`. It creates a private workspace and `generation-1`, takes
`owner.lock`, snapshots the prompt and hook, and copies **`scripts/agy_context_mcp.py`
to `generation-N/context_mcp.py`**. The latter is a deployed copy, not another source module.
An existing frontend's copied adapter and running MCP process keep their old code across
warm host adoption; a new launch, fork or attachment snapshots the activated adapter.

The prompt it snapshots is composed by `prompt_composer` (`agy_quick_worker`,
`agy_conductor` or `agy_manager`) through `config/prompt_slots.toml` and
`agents/prompts/**`. `config/agents.toml` owns the two Antigravity entries in the
146-agent catalog; `config/models.json` owns their model capabilities and the
context report's missing-reference defaults via `model_catalog.neon_context_reference()`.
See [opc-agents-prompts.md](opc-agents-prompts.md).

`build_launch` passes the private execution, generation and binding in the environment,
built from `service_env.child_environment` (every runtime's inventory names dropped, then the
seven Google key names), the Workflowy HTTP MCP server and the local context MCP command. It
requests native compaction at `100%`; effective threshold readback is unavailable.
`Native.setup` starts the frontend, records its PID/start/boot witness and channel
identities, starts four asyncio tasks, runs ACP `initialize` and `session/new`, then
verifies model and thought-level readback. The native worker and context MCP belong to
that native conversation's process tree, not four Python asyncio tasks.

Fresh channel transport uses `stdin.fifo`, `stdout.bin` and `stderr.bin`.
The frontend inherits the owner lock. Legacy pipe fallback is allowed only after a
proved pre-spawn channel preparation failure.
Warm `Runtime.reconstruct` at host start runs only for records whose owner is `owned` or
`unknown`, or whose state is `closing` or `setup failed`; already-`gone` records stay
untouched as stored while `Runtime.backfill_tick` fills `warm['ended']` and `warm['pipe']`
in 20 ms slices (P2 H3.3). For each live candidate it checks the exact process witness,
inherited lock, channel identities and committed offsets, then reattaches the same frontend
and generation without prompt, setup replay or native resume; adopted live sessions past
the 64 KiB tail window verify their full prefix off the loop in `verify_adopted_prefixes`.

Native `fork` creates another host UUID, workspace, frontend, binding and native
conversation through ACP `session/fork`. `resume` and `load` instead use `_attach`:
same host and native identities, new generation and frontend after checked absence,
worker-thread rebuild of any owed kept order (`Store.agy_order_rebuild`) and full-prefix
verification before admitting input, and incremental `reconcile_history_on_attach` that
seeds the new generation at the prior offset and step with `capture_base_offset` (writing
no `replayed_history` copies) while `Transcript.rows()` reads earlier generations through
`agy_event_order`. These paths are distinct from warm observer attachment; load replay is
excluded from live spend and delivery.

## Which facts mean running, idle, done or gone?

The complete phase decision tree and the separate occupancy and Send invariants live
in [the existing lifecycle diagram](opc-seat-lifecycle.md), not a second oracle here.

| Fact | Producer and authority | Qualification |
| --- | --- | --- |
| Registered, starting, initializing, ready | `Runtime.launch`, `Native.setup`; host bookkeeping and ACP setup/config replies | Ready is setup readiness, not completion or a certified MCP tool catalog. |
| Own turn running | `Native.send`'s committed writer handoff or `Native.prompt` sets it on admitted input; `Runtime.hook` sets it on native `PreInvocation`, with `turned_generation` and `turn_started_by` (`input` for an admitted unresolved receipt or active response, otherwise `runtime`) | Host intent and a native hook are separate witnesses. |
| Own turn idle, fully idle | Native `Stop` is the only hook that sets `own_turn='idle'`; setup initializes an unused generation idle | `fullyIdle=False` keeps background tasks. Idle alone does not prove empty work, delivered data or a positive prompt response. |
| Background tasks and wake pending | `Transcript.background_settlement`, native task artifacts and `SYSTEM_MESSAGE` completion, `manage_task` observations, `Native.reconcile_background_tasks` | A matched completion can make a wake due; it does not prove the wake turn finished. |
| Final response | Correlated ACP `session/prompt` response with `stopReason == end_turn` | Receipt completion also needs an exact native input consumption witness. |
| Input consumed | `Native.reconcile_receipts` inside each receipt's step boundaries | Typed IDs/cursors first; typed payload comparison next; native 1.5.25 has a flagged exact-text / `USER_REQUEST` wrapper fallback. |
| Required tool data delivered | Retained result bytes, normalized transcript ranges and a subsequent completed model invocation | Hook stdout is emission only; a later checkpoint changes residency, not historical delivery. |
| Gone owner | `Native.exited` or `Runtime.reconstruct`, plus `owner_evidence` | Positive frontend process absence and an unheld matching owner lock are distinct from the label `gone`. |
| Lifecycle phase | `antigravity.work_status` → `card_writer.neon_card` → `session_card.phase`; `_phase_with_flags` is deleted | A settled turn can be done with an owned, still-live frontend. An unsettled gone owner is attention, never running history. |
| Socket writer exclusion | `oc_agy.socket_occupied`, separate from lifecycle | Parked background work remains occupied; a done phase or collected Result alone proves no writer release. |
| Send admission | `antigravity.idle_blocker` → `session_card.may_send`, rechecked in `Native.writer` before input | `NEON_BG_PROMPT_SUPPORTED = True`: qualified idle-turn waits with consumed inputs and background work admit even with an open RPC; wake/retry/readiness/currency still gate admission. Under Branch A, a prepared `when='now'` send passes `only_if_idle=False`, which waives only `own_turn` in `may_send` (an active mid-turn `session/prompt` is admitted) while every other guard, and the `only_if_idle=True` legacy behaviour, stay intact. |
| Socket Result collected | `oc_agy.collection` after phase done, required delivery and an execution/input-attributed Result or PARTIAL | This is report collection, **not process collection**. It sends no close. |

```mermaid
flowchart LR
    Stop["Runtime.hook Stop: own_turn=idle;<br/>fullyIdle=False preserves bg work and qualifies CF-32 reply bounds"]
    Missing["Planner/PostInvocation without Stop: own_turn stays running;<br/>a final ACP reply without Stop may mark unknown, never idle"]
    Facts["neon_card maps own_turn to turn.state;<br/>active RPCs or pending inputs keep episode open"]
    Phase["Lifecycle: work_status -> session_card.phase"]
    Occupied["Writer exclusion: oc_agy.socket_occupied"]
    Send["Send admission: idle_blocker -> may_send;<br/>True default admits qualified parked waits via multi-RPC;<br/>only_if_idle=False (when=now) also admits an active mid-turn input"]
    Stop --> Facts
    Missing --> Facts
    Facts --> Phase
    Facts --> Occupied
    Facts --> Send
```

A parked wait can be lifecycle `waiting`, writer-occupied and send-admissible at once.
The omitted-Stop defect is different: no transcript or `PostInvocation` path changes a
running own turn to idle. While no final response corrects its hook coverage to unknown,
it stays `running` and `may_send` refuses `own_turn` for an idle-class send. No secondary
end-of-turn transition is implemented. `Native.prompt_response` correlates and retires RPCs;
CF-32 bounds replies at a qualified consumed-input Stop without forging wire completion.
**Branch A — active mid-turn admission (`W2-A`):** a prepared `when='now'` send runs with
`only_if_idle=False`, so `may_send` waives only `own_turn` and every other guard (and the
`only_if_idle=True` legacy path) is unchanged; `Native.send`/`prompt_response` admit the
concurrent mid-turn `session/prompt` while a superseded early `end_turn` on an older RPC never
clears `own_turn='running'`. `agy_delivery` verifies continuity by committed step range and
scopes `is_current_turn` to the continuous turn, so a > 6 KB `injectSteps` chunk survives an
interleaved mid-turn `userMessage` step. A closed frontend resumes only through
`oc.sh agy resume-frontend` with hard `reopen=False`, returning typed `resume_failed`.

### Native schedule accounting (P2 H2.2)

`Runtime.pre_tool` denies native `schedule` for every harness seat and records each
denied call once, by call id and generation. `PostToolUse` proves an effective call;
a denied pre-hook is effective only if acceptance M1 finds that the runtime ignores
the deny (`SCHEDULE_DENY_HONOURED`). Those hook facts keep their timing and source.

`Transcript.observe` retains typed `tool_names`. The one `Runtime.reconcile_owned`
sequence, on live and observer shadow views alike, unions schedule requests by native
step and origin generation in `schedule_scan.requests`; it never latches transcript
requests as effective hooks. The card writer computes the nonnegative request surplus
over denials per generation each time it builds the card.

At activation and a later resume, `Runtime.scan_schedule_prefix` reads all generations'
retained committed captures in a worker thread, including the current pre-upgrade prefix,
then unions its result on the loop. Attach frontiers preserve the original generation
across overlapping captures. An empty source committed nothing; a missing or short
capture after committed rows is a lost generation (`schedule_scan.lost`), never complete
coverage. `prefix_through` meets `live_from - 1` only after the prefix and live suffix
join. New executions start at their first step with no prefix debt.

Each task carries its origin generation and an end reason. The task reconciler ends
an earlier generation's unresolved transcript task as `died_with_generation` only
when that generation's close or owner evidence proves its process absent. It stays
visible as an ended task, but is neither running work nor a pending wake. Without
that proof the task stays running and work coverage is unknown. A new generation
that has run no turn is idle by construction; replayed rows do not start new work.
Both host records store the lifecycle containers (`holds`, `items`, `close`, `release`).
Claude's record writer clears its settled span for an unreleased standing hold.

### The writer's settled clock

`Native.save` and the observer's buffered writes share one clock update over
`settled(neon_card(record, source=...))`. The observation unit carries that update
with its source and execution, and the final reconciliation saves again after
`source.reconciled` becomes true. No reader or timer creates a span.

Hooks, frames, admitted inputs and hold changes stamp `boundary_at` and restart
the span. M7 found an idle frontend silent for 20 minutes, so output bytes alone
also restart it; byte-only stamps are coalesced to at most once a minute.

A warm adoption preserves a span only on the same boot, for the same witnessed
frontend and unchanged channel and hook frontier. Its proved candidate survives
R2's synthetic unfinished-source interval, but does not read settled while that
interval stands. Actual activity or another unsettled fact ends the candidate.
Changed boots, witnesses or unread bytes start a new span at the next settling write.
The restore proof stays at that span's original frontier, including its settling
frame's final atomic offset; later coalesced bytes never rewrite the proof.

Protocol enums, hooks, process witnesses and strict transcript prefixes provide
runtime-level evidence. The phase is their host projection, not a native single status
API. Current compatibility parsers still match native text wrappers and task markers;
the design must not describe all present evidence as typed or inference-free.

## Delivery, the boundary sequence and the stored card

```mermaid
flowchart LR
    Post["PostToolUse: exact Workflowy result or retained file"]
    Retain["Delivery.retain: immutable original, version-pinned manifest and compact pointer"]
    Prepare["PreInvocation: Delivery.prepare commits ordered injectSteps"]
    Emit["_hook response, then _hook_emitted"]
    Boundary["Native boundary: hook, prompt response, bound context, exit, fork source"]
    Owned["Runtime.reconcile_owned(view)"]
    Observe["Transcript.observe: strict completed prefix and checkpoints"]
    Proof["verify_native_delivery: exact ranges and consuming invocation"]
    Reconcile["Delivery.reconcile: result and batch state"]
    Store["Store.agy_put: on change only: JSON body, version, card mark, commit"]
    Sync["Syncer._sync_hook to _inline: raw files and log fsync"]
    Pub["Runtime.card_publisher: card_body in a worker thread"]
    Card["Runtime.store_card: agy_cards at a new version"]
    Read["agy_reads.answer: stored card, record and one receipt"]
    Post --> Retain --> Prepare --> Emit
    Boundary --> Owned --> Observe --> Proof --> Reconcile
    Owned --> Store
    Reconcile --> Store --> Sync
    Store -->|"mark"| Pub --> Card
    Card --> Read
```

`Delivery.retain` commits exact `original.bin` bytes and an immutable chunk manifest
before returning the compact retained pointer. New injected results carry
`frame_version: 2` on both record and manifest, plus the compile-time budget
(`DEFAULT_BUDGET`, 24,000 source bytes). `Delivery.chunks` slices only the committed
manifest's ranges and checks full source and chunk SHA-256 values; it never
re-partitions an injected record using today's default. Legacy records with neither
version field select v1, preserving their committed ranges and already prepared
responses across process exits and warm restarts. Missing or malformed metadata
leaves that result explicitly incomplete, without preventing valid neighbors from
being prepared or proved.
The 24,000 B default uses the retained live proof [ap:0XWN0S], approved for Unit 7
[ap:XCR6KX]: ASCII and multibyte Unicode/emoji/CRLF results up to 48,317 B were byte-exact.
Dan waived U+0001 stripping (identical at 6,000 B) and ordinary single-account OAuth
refresh; no new live probe was run. This is not a universal insertion ceiling or a
claim that control bytes survive native normalization: changed bytes still report
incomplete delivery. Existing 6,000 B v1 and v2 manifests keep their exact ranges.

V2 frames have a two-line compact JSON header with a 16-hex chunk digest prefix.
The pointer carries the returned-data/existing-source-delegation qualification once
per result for every native role; legacy v1 keeps the original eleven-line header
and its per-frame authority sentence. `result_frame` classifies canonical whole,
session-bound frames for display only: v1 checks its full chunk digest, v2 only its
64-bit prefix. Neither replaces original/manifest-backed full SHA-256 reconstruction
and a later consuming invocation in `verify_native_delivery`. Unrecognized frames
stay visible.

The host and observer read both versions. Warm copied hooks transport the persisted
response without interpreting its version. Prefer updating the App's dual reader
before the host; an older App leaves v2 visible rather than losing delivery.
Operational rollback must retain the dual-version host/observer reader after v2
records exist (a lower new-result budget is compatible); a pre-C3 owner cannot
reconcile those records safely. No old original, manifest or prepared response is
rewritten or replayed.

`Runtime.reconcile_owned` is the one observe-and-reconcile sequence (N2; incremental under
P2 H3.2): `Transcript.observe` reads `last_step` from the stored source and only the 64 KiB
committed tail window (`tail_sha256`) plus new suffix bytes; `schedule_scan` folds only new
rows; `Delivery.reconcile` updates only changed observation flags, non-terminal batches and
inline results, and checkpoint-affected deliveries; `missing_hooks` checks keyed open calls;
`reconcile_receipts` checks only current-generation unsettled receipts; `reconcile_background_tasks`
folds new rows into `record['task_scan']`; last, the record saves and the stored source marks
`reconciled: true` with `reconciled_through_step`. A hook runs it where its old
observe-and-reconcile pair sat, before the handling that consumes it (PreInvocation's
`prepare` checks its continuity, Stop reads its last step), so a result or batch that hook's
own handling writes is rechecked at the next boundary. `Store.agy_put` writes only on
change (part 1 R1, [ap:HD87GC]); a changed write advances the execution's version and
sets `agy_backfill.card = 0` in the same transaction, then wakes the publisher.
Ordinary batch commits invoke the shared sync hook; `_inline` may wait on its raw lock
and fsync on the calling thread.

A checkpoint after the exact consuming invocation keeps `state: delivered` and
the consuming receipt, with `residency: summary only`. `state: compacted` means
compaction preceded proved consumption and remains required incomplete delivery.
The same distinction applies to inline results and injected ranges, so existing
phase, card and wait readers need no separate compaction exception.

**The stored card** (§5.5, §5.7). `agy_reads.card_body` is the one card function and the
only writer of `agy_cards.body`: record identity and writer occupancy, the `work_status`
projection of the full delivery report (an unreconciled source reads
`observation_pending`), that report bounded to scalars and id lists of at most 200 ids
(`delivery_report`), `context`, the context report, and `card1`, the additive `card/1`
built by `card_writer.neon_card(record, source=source, delivery=report)` (initial
implementation `b8e5f15c`, P2 H2.1-neon [ap:IDO1IF]). That pure writer reads the current generation's stored source and the
same full delivery report: unfinished idle observation reads unknown work; absence
requires the whole matching witness, generation and run-folder proof. It observes
nothing and changes no current phase, admission or close. Schedule coverage stays
unknown until H2.2 stores its scan and denial facts. The publisher runs it, newest write
first and at most two at once, in a worker thread over its own read-only connection; the
loop then writes it only if `agy_versions.version` is unchanged, giving the execution a
new version so a `changes` reader sees publication as a change. Failures keep the mark and
back off to 60 s; `Runtime.backfill_tick` publishes marks kept across restarts.
`launch`, `fork`, `resume` and `load` await their own card off the loop before
answering the stored `state`.
P2 H2.3's close instead answers `card/1`, `closed`, `timed_out` and `close`, with no full `state`.

### W1-F3 single-carrier card facts

`agy_context.KNOWN_TERMINAL_STATUSES` (from `config/native_surface.toml`) admits `DONE`,
`ERROR`, `INVALID` and `CANCELED` rows across every step type without fabricating `DONE`;
occupancy, `context_epoch` and delivery consumption still require `DONE`. An unrecognized
`step_status` travels BOTH live (`Transcript.observe` → `native_register.observe(...,
effect='observation_blocked')`) and observer-first (`ObservedTranscript.native_register is
None` → `Runtime.apply_frame`), preserving the committed prefix with
`unrecognized_step` persisted and `continuity_lost=False`. The pre-upgrade turn window is
reconstructed from the hook cursor and `agy_events.time`; the receipt-bound CHECKPOINT
exclusion fails closed on a missing/untyped `mid`, `r`, `native_before_step`, `accepted_at`
or `turn_started_at` and never fabricates `receipt['consumed'] = True`. `Runtime.close` and
`close_task.terminal` clear `own_turn = 'idle'` (stamping `turn_interrupted_by_exit` only on
a non-admitted exit), `Runtime.hook`/`Native.send` stamp `turn_started_at`,
`turn_context_epoch` and `receipt['context_epoch']`, and `Runtime._warm_backfill_slice`
marks every non-forgotten `b.card=1` row missing `card1.context` for restaging regardless
of `owner`. `card_body` keeps the fat `agy_cards.body['context']` strictly host-internal for
`mcp_context_context_status`, `oc_agy --diagnostics` and the explicit host-fresh
`oc_ask.agy_context_report`, while `card1.context` (≤ 512 B), `display` and the public
`account` come from `card_writer.neon_card` and `session_card.card`.

```mermaid
flowchart LR
    subgraph HOSTS["Runtime Host Core (Warm Restart Restages)"]
        CL_STORE["host.sqlite3:sessions<br/>last_completed_model_call + context_windows<br/>CARD_FORMAT 4→5 background restage"]
        NE_STORE["host.sqlite3:agy_sessions + agy_sources + agy_delivery + agy_cards<br/>agy_context.context_report (fat host-internal)<br/>Runtime._warm_backfill_slice card1.context restage"]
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
        META["Meta._plan (1 SQLite BEGIN IMMEDIATE tx)<br/>facts['card1'] (AGY_FACTS['context'] DELETED)<br/>full _card_context_fingerprint → META_KINDS 'session.context'<br/>(suppressed if seat.ended already fired for sid)"]
        EV["engine_events<br/>'session.context' in oc_inbox_agent.RECORD_ONLY"]
        RM["Room._session_data<br/>generation · account · display · prompt_drift · context"]
        SC --> META --> EV
        META --> RM
    end
    subgraph READERS["Zero-Fallback Consumers"]
        APP["ClaudeList.follow(:1815–1925)<br/>reloads any cc-/agy- event → _merge_room_host<br/>lastContext & contextReadout (unknown if None;<br/>context_readout_for_uuid DELETED)"]
        SB["switchboard/checks.py:context_of<br/>reads card/1.context (Claude RPC DELETED)"]
        CLI["oc_claude · oc_agy · oc_managers · oc_engage<br/>Room._session_data (neutral prompt_drift copy)"]
        EV --> APP
        RM --> APP & SB & CLI
    end
```

The context report is computed in `card_body` at publication, not stored with the
execution record: the Conductor's ruling (DECISION [ap:MBACWL] item 1), a named deviation
from §5.5/§5.6. It reads the newest completed current-generation model invocation through
`agy_event_order` (`ORDER BY ord DESC LIMIT 1`, falling back to full decode with
`health.antigravity.order_fallbacks` counted while `ordered == 0`), off the loop, and
carries the publication's clock and age. The bound `context` (the generation's own
helper) still runs `reconcile_owned` and computes its report fresh on the core loop.
That includes `Delivery.report(compact=True)`: required incomplete results, including
delivered rows qualified by turn-wide `observation_pending`, as slim scalar rows without
proof objects, plus whole-history counts and `latest_batch_count`. Full proofs stay in
`compact=False`, Store and `delivery_page`.
It still reads and JSON-decodes all execution result records before projection;
compact output does not bound this history-sized computation or proof inventory work. The unbound
`context` answers the card's report, or `card_pending` until this generation's card is published.

Only the model-facing MCP adapter, `agy_context_mcp.project_model_context_report`,
slims that host report before returning both text and `structuredContent`. It drops
delivered pending rows without an original error, retaining every non-delivered or
errored row and any unpaired incomplete id, and recomputes the incomplete ids and
`required_incomplete`. Observation pending/reason, `complete`, hook coverage and
whole-history counts are unchanged: pending observation never becomes complete.
The model's `source` omits `path`, `artifact_root`, `capture_path`, `file_identity`,
`prefix_sha256` and `tail_sha256`, plus `native_session_id`, `generation` and
`context_epoch` only when they duplicate top-level values. All other source
qualifications and top-level fields stay intact. This pure projection does not mutate
`context_report`, either `Delivery.report` view, Store, published cards or operator
output, and imposes no result-data cap.

Context occupancy is one completed invocation's input plus cache read, not cumulative
traffic, ACP prompt aggregate usage, an account quota or a guaranteed native capacity.
The planning reference is 498,303 tokens, with advisory preparation at 0.90 and strong
landing concern at 0.95 unless the launch supplies its own preparation target.
The separate usage topic owns account observations and the pooled token diagnostic.

## The owner-side observer: evidence after the last boundary

Part 1 §5.6 ([ap:NQ6Z23] rev 13; built by H1 R2-observer, [ap:4T4TPY], and its gone-owner rule, [ap:HF3B2L]). `Runtime.reconcile_owned(view)` is the
one observe-and-reconcile sequence. A native boundary runs it on the live session, on the loop. Evidence that
lands after a session's last boundary (a last line completed, a page left `more to observe`, a task finished in
its artifact) is completed by the observer, which never runs a step of the sequence on the loop.

```mermaid
flowchart LR
    Tick["Host.lifecycle_tick → Runtime.observer_tick: one request a tick, next candidate round-robin; no stat, no stored record decoded"]
    Worker["agy_observer_worker (one process): stat and due check; read-only snapshot; reconcile_owned on agy_shadow.shadow_view"]
    Shadow["ShadowStore: snapshot overlaid with the job's puts; agy_put, agy_raw_append, agy_file_put only buffer"]
    Frames["frames: observation unit, effect units, closing unit; ≤ 200 puts and 1 MiB, or one indivisible unit"]
    Apply["Runtime.apply_frame, one loop step: attempt, generation, records_version and record-key digests checked; files (exclusive create), capture append, agy_put_encoded"]
    Store["agy_sessions, agy_sends, agy_sources, agy_delivery, agy_live; direct records_version accounting"]
    Tick -->|"(sid, generation, attempt), reference, baseline, dues; an ended generation's owner facts"| Worker
    Worker --> Shadow --> Frames
    Frames -->|"non-blocking pipe reads"| Apply --> Store
    Apply -.->|"a write between frames: the rest is void, the session stays due"| Tick
```

- **Candidates** (in memory, from the last run's facts): `pending`, `prefix_ok` false, `reconciled` false, a running
  own turn or task, `observation_pending`, or attached at reconstruction and not yet observed. Due on a stat change
  once the last boundary is 10 s old, a retry (1, 2, 4 … 60 s while a run ends incomplete), `more to observe`,
  `reconciled: false`, a running task every 30 s, or adoption. A job that brings nothing new applies nothing.
- **The obligation ends** when the facts are finished, or once the generation's owner is proved gone (rev 13,
  P1-3). For an ended generation the worker takes `owner_evidence` first (process absent, lock free); a proved-gone
  owner's job is due, and when it reads the transcript to its end (no `more to observe`) with facts still
  unfinished (`prefix_ok` false, a pending reason, a running turn or task), or there is no reference or no
  transcript, the execution record carries `observation_unavailable` for that generation, written by a closing
  frame though nothing else changed. The watch is then gone and its backoff over; `reconstruct` seeds it gone only
  when the stored fact names the record's generation, and `_attach` drops it for the next generation.
- **Unfinished reads unfinished:** `Transcript.observe` writes `source.reconciled: false` with new rows or a changed
  continuity, the first of several frames carries it, and only the closing frame (or a boundary's run) sets `true`.
- **Pages:** the observer's observation takes at most 199 rows and 512 KiB, cut after a row or a whole parallel
  batch; a boundary observes everything, as before. A capture tail beyond the committed offset is cut.
- **Lifetime:** `Runtime.start` starts the worker, `Runtime.stop` voids the attempt and ends it; a job silent for
  120 s is retired by a pidfd kill and the worker restarted. `health.antigravity.observer` reports `worker`
  (`running`, `slow`, `stalled` after five retirements in a row; `starting` between a death and its restart), the
  counts and the frame maxima, and `loop_ms_max` over the last hour.
- **Hook duplicates** (P2 H3.1, [ap:1R0LQ5]): one keyed `hook_sha` read by `generation:raw_sha256`, then the selected
  hook response. An execution's first hook builds every historical key once and stores `hook_index = 1`; a new hook
  and its index commit together. Response ownership and native acceptance are unchanged. The new kind leaves with
  `hook` at N1's closure point and Neon forget (P2 §11 seam note 5).
- **Missing hooks** (P2 H3.1): `open_calls` keeps Workflowy candidates at PreToolUse, PostToolUse and ACP updates,
  including ACP-only calls whose pre-hook never arrived. Legacy executions build the set once. Closed calls are not
  decoded, including by `reconcile_owned`'s predicate. Only a completed candidate reads native rows, from its known
  step onward through `agy_reads.native_rows_range` and `agy_event_order`; an unknown step starts at the trajectory's
  beginning. The shadow view merges its buffered native increment. A pending kept order uses the old full-row
  fallback until backfill completes. Verification and response ownership are unchanged.
- **Incremental boundary, attach and start-up (P2 H3.2, H3.3):** `Transcript.observe` reads at most the 64 KiB
  committed tail window plus new suffix bytes; `Delivery.reconcile`, `reconcile_receipts` and
  `reconcile_background_tasks` reconcile incremental evidence on both live and observer shadow views.
  This does not bound `Delivery.report`'s full result-history read and decode in a fresh `context_report`.
  Attach verifies the full prefix once in a worker thread, rebuilds
  any `order_pending` kept order before admitting input, and seeds no `replayed_history` copies; out-of-order
  executions (`ordered == 0`) fall back to full decode and increment `health.antigravity.order_fallbacks` until
  backfill reorders them. Start-up reconstruction skips already-`gone` records untouched while `backfill_tick`
  fills `warm['ended']` and `warm['pipe']` in 20 ms slices.

## Every Antigravity operation and its cost

The stored reads (`state`, `card`, `list`, `changes`, `select`, `inputs`, `turn_reply`, `receipt`,
`resolve`, `delivery`, unbound `context`) run on a Reader worker while the Reader is on, else on the core
by the same `agy_reads.answer`; every other row enters `Runtime.dispatch` on the core loop. `limit` and the id
lists are at most 200 (`limit_too_large`); multi-row pages stay under 1 MiB with at least one row; a single
record is answered whole. Cost classes describe
static work, **not newly measured latency**. Let E be execution count, N one execution's
retained native history, R its result history, B its batches and U its input receipts.
`Store sync` names durability work, not a separate RPC; Neon writes defer it in group mode.

| Operation | Reads | Writes | Store sync | Cost class and known callers |
| --- | --- | --- | --- | --- |
| `state` | `agy_reads.stored_state`: the execution record, its stored card and one receipt | None | No | O(1) rows, never byte-capped; a stale or absent card answers `phase: unknown` (`card_stale` / `card_pending`), `delivery.complete: null`. `delivery` is the bounded stored report (no per-result proofs: they stay in the `result` records). `oc_agy.wait`, readiness, info, seat lifecycle; App conversation, authority, Refine and reconnect. |
| `list` | Only its matches: `execution_ids` by key, or `socket` through the `agy_versions_by_socket` index (Catalog-normalized), then `stored_state` for each | None | No | Paged `{rows, has_more, next_after, version}` by host_uuid, at most 200 rows and under 1 MiB a page; neither filter is refused `unfiltered_list` before any read, and more than 200 ids `limit_too_large` (part 1 R1 and R4). `oc_agy.records` with a socket or id filter only: socket lookup. |
| `changes` | Indexed changed execution page and each execution's stored card | None | No | Indexed page of stored cards, at most 200 and under 1 MiB, optionally restricted to `ids`; with `hold_ms` (at most 30 s) the Reader holds it until a newer version or the deadline (§5.8). App, Program Core and History; prefix resolution no longer uses this feed. |
| `select` | Indexed stored role/program/socket/parent/execution selection and stored cards | None | No | Paged `{store, rows, has_more, next_after, version}` by host_uuid, at most 200 rows and under 1 MiB a page (part 1 R4). App inventory, Program Core feed, and `oc_agy.select` for launches, Conductor forks and `seat forks`. |
| `inputs` | `agy_reads.inputs_page`: the `agy_receipts_by_acceptance` index range after `seen` through `newest` | None | No | O(page), at most `limit` (default 200) receipts; `{complete, inputs, has_more, next_after, version}`, the caller continues with `after`. Answers before the kept order is built (Conductor's ruling [ap:YBGCZ7]). Program Core input observation, History. |
| `events` | — | — | — | **Retired:** the host serves no conversation-row verb. Native conversation reads go through the shared `scripts/adapters/agy_transcript.py` parser over `transcript_full.jsonl`, not a stored page (below). |
| `turn_reply` | `agy_reads.turn_reply_page`: the receipt, next same-generation receipt and kept-order range, bounded also by CF-32 `own_turn_stop_step + 1` when present | None | No | O(the turn's rows); serves wire-completed or positively consumed `own_turn_stopped` turns without claiming a wire response. `order_pending` until the first build. `oc_agy.turn_reply` and socketless `wait_turn` / forks. |
| `receipt` | Exact execution/message receipt from `agy_sends` | None | No | Point read plus body size. Send reconciliation and App retained Send. |
| `card` | One `agy_cards` row and its `agy_versions` row | None | No | O(1): the stored body as published, with `version`, `card_version` (equal means current) and `updated_at`; `card: null, card_pending: true` before its first publication; `None` for an unknown id. Seam 2's `card(session)` (P3), read by `session_card.from_neon_body`. |
| `resolve` | `agy_versions` primary-key range of the prefix re-dashed to UUID form, `LIMIT 2` | None | No | One host request for an explicit 8–32 hex prefix, else `prefix_ambiguous` or `prefix_not_found`; exact `agy-` IDs need no lookup. `seat_turn.read_state` keeps ambiguous-handle and gone outcomes for those two codes. |
| `delivery` | `agy_reads.delivery_page`: one execution's `agy_delivery` rows in result ID order | None | No | Implemented in `agy_reads.answer` and advertised in `agy_reads.OPERATIONS` / `Runtime.health`. O(page): `{results, has_more, next_after, version}` with stored `{result_id, required, state, proof}` rows, at most 100 rows and 1 MiB with at least one whole row; `None` for an unknown execution. Never observes or computes `Delivery.report`. C1 reads it when advertised. |
| `context` | Bound: incremental `reconcile_owned`, then a fresh `context_report` (newest completed current-generation invocation via kept order, plus `Delivery.report(compact=True)` over all execution results). Unbound: the stored card's report | Bound: the boundary sequence's writes. Unbound: none | Bound: yes, conditional. Unbound: no | Host compact delivery includes required incomplete and delivered pending slim rows (no proof objects), whole-history counts and `latest_batch_count`; the MCP adapter alone removes delivered pending rows without errors and internal source paths/digests from both model payloads. Full host/operator reports, Store and cards are unchanged. Bound combines O(increment) reconciliation with history-sized result read/decode on the core loop; compact output does not make report computation O(increment). Unbound is O(1) (`oc_agy.context_of` / info). |
| `fork_call` | Private generation binding, exact call/control evidence | None | No | Binding validation and stored call evidence. Native Manager self-fork proof. |
| `launch` | Immutable launch facts, source and executable files | Workspace, generation snapshots, registered execution; scheduled ACP setup | Yes | File creation/hashing plus asynchronously awaited native startup; answers the stored `state` once its card is published (off the loop, awaited). Seat quick and native Manager/Conductor adapters. |
| `send` | Exact receipt, current owner/generation, optional idle gate | Durable input receipt and execution, then scheduled prompt/control/raw writes | Yes | Durable admission followed by ACP round trip; duplicate input reads its receipt without replay. `oc_agy.deliver`, steer/ask and App Send. |
| `_hook` | Keyed `hook_sha` duplicate lookup and the selected response; incremental `reconcile_owned` (64 KiB tail window + new suffix, non-terminal delivery/receipts, open calls, `task_scan`) | Raw hook, source/native evidence, work state, open call membership, hook response and its index together, result/batch evidence; each changed write marks the card | Yes | O(1) duplicate lookup and O(increment) boundary reconciliation (bounded transcript bytes and non-terminal records). Durable response, not a timer poll. Copied `agy_hooks.main`. |
| `_hook_emitted` | Bound hook response and exact response hash | Hook state and emitted batch/result state | Yes | Stored batch/result updates; stdout emission is not native acceptance. Copied `agy_hooks.main`. |
| `close` | Current record, keyed source, `may_close` and witnessed process evidence | Durable closing admission, shared close task, census and release evidence | Yes | The default 30 s bounds only the caller's shielded wait. The host continues RPC (30 s), SIGTERM (10 s), SIGKILL (10 s), exit, census and release without a retry. |
| `fork` | Source state, fork admissibility, transcript and delivery provenance | Child execution, unresolved child delivery, workspace and frontend setup | Yes | Source history/proof scan plus new native session; `oc_agy.fork` and seat fork/self-fork. |
| `resume` | Ended owner evidence, worker-thread `order_pending` rebuild and full-prefix check, unsettled prior receipts/results | New generation, snapshots and incremental attachment at prior offset (no `replayed_history` copies); same execution/conversation | Yes | O(1) native writes on attach plus worker-thread prefix check and native startup via `_attach`; successful `Native.setup` arms `_watch(self).unobserved = True` so the owner observer reconciles the resumed generation with its retained transcript reference. Explicit reconnect/resume. |
| `load` | Same worker-thread attachment checks and unsettled prior state | Same incremental attachment machinery; suppresses loaded history as new spend | Yes | O(1) native writes on attach plus worker-thread prefix check and native startup via `_attach`; explicit load adapter. |

The card is stored (`agy_cards`); card-bearing answers carry `version` and
`card_version` (equal means current), not every stored operation.
`close`, `fork`, `resume` and `load` answer the stored `state` the same way as `launch`.
`health.antigravity.backfill` = `{cards_pending, order_pending, failures, last_error, order_failures, order_last_error}`.
`health.antigravity.card_computes_on_read` counts card computations made under a read, on the core and
its Reader workers (§7 T3); no read computes one, so it reads 0.
`health.antigravity.order_fallbacks` counts kept-order range-read fallbacks to full decode while an
execution has `ordered == 0`.

**Native conversation reads are not host operations.** `scripts/adapters/agy_transcript.py` is the
sole shared external parser of `transcript_full.jsonl`: it resolves native identity through
`native-acp.log` plus the Room `native_session_id` scalar, falling back to line 0, uses uuid5 turn
IDs and a complete-prefix SHA witness. `include_tool_bodies` supports `hooks.bin`, SHA-verified
`original.bin` results and ordered BTRD chunks under an 8 MiB cap with an explicit `outputFailure`;
synthetic input attribution reads `agy_sends` by native ID, consumption step and hash (read-only,
no host body IPC). Its consumers are `manager-v2/parsers.py`, `oc_history.reduce_antigravity`,
memory's `AntigravityLive`/`l1_history` (Room sessions plus the parser), `oc_claude_view.agy_messages`,
`oc_telemetry.agy_steps` and `oc_usage_neon.read_calls`. Internal host native checks verify
`agy_sources`; the host never reads `engine.sqlite3` or the V2 database. `export_original`,
`reinstate_neon` and `claude_phase_steps` are removed (Claude phases are explicitly unavailable),
and `history_trim` archives native files in `agy-meta` format 2 while still reading format 1.

**The kept order** (§6 R3). `Store.agy_index_entries` writes body-free `agy_event_order` facts beside
the observation's typed control puts in the same transaction
(`INSERT OR IGNORE` one past the epoch's last `ord`; the first source generation keeps an identity). A new execution
starts with an empty, complete epoch 1. A row that does not provably sort after the last row marks
`agy_backfill.ordered = 0`; it is appended all the same and reads keep that epoch. The backfill orders marked
executions newest first, one at a time: `agy_reads.order_plan` computes the pin's order at a snapshot in a worker
thread; `Store.agy_order_rebuild` writes it under a new epoch (`building_epoch`) in batches of at most 500 rows, then
flips in one small transaction that catches up the native rows written since the snapshot's high-water mark (appended
only if every one sorts after the new epoch's end, else refused and rebuilt from a new snapshot) and writes the
`schedule` note. `Store.agy_order_sweep` deletes old and stray epochs in batches; its first call, in the first
backfill tick, treats a `building_epoch` no build owns as interrupted. Stored native rows carry no typed tool name, so
the schedule note reads `{"complete": false, "reason": "no typed tool name"}` for every execution with rows.

### Pollers and boundary triggers

`oc_agy.wait` and `wait_turn` follow stored card versions through `seat_turn.follow`
and held `changes`, not a periodic state observation; startup readiness
polls every 0.25 s. The App list follower can run every 1 s while recently requested;
the engine keeper runs a 5 s pass and pages the stored feed. Conversation and Refine
requests add stored state and history reads; Refine can walk the whole conversation.
These are static call structures, not attribution of the observed aggregate rate.

`agy_hooks.py` is copied to each generation's `hook.py`. Native configured hook events
start it, and it calls `_hook` once, emits the retained response, then acknowledges
`_hook_emitted` unless another callback process owns that response.
`agy_context_mcp.handle` makes one bound `context` host call per `context_status`
tool call, on a fresh client connection. Neither script has a periodic polling loop.

## What actually releases processes?

P2 H2.3 ([ap:DSXMTG] rev 2.4; source checkpoints `86189821` and `b87e7042`,
implementation record [ap:0LDEJ5]) replaces the
cancellable `Native.close` with `close_task.run(owner, session, first_step='rpc')`.
The branch is not live until H2's activation. Diagram A, from [ap:ITBZJE]:

```mermaid
stateDiagram-v2
    [*] --> alive
    alive --> settled: a boundary leaves the card settled, settled_since is set
    settled --> alive: any native activity clears the clock
    settled --> closing: collector. class grace elapsed, no hold, schedule coverage complete, gate re-read under the command lock
    alive --> closing: operator close, decider recorded, same gate unless forced
    alive --> terminating: rev 3.1. a setup failed before its first input (any branch, or found at reconstruct), decider collector
    alive --> terminating: rev 3.1. terminate by witness. a forced close of an owner the host cannot see, its frontend confirmed alive
    alive --> closing: rev 3.1. the final close, mode final. an item open with no native boundary for 48 h, no ordinary close possible, no hold, not a Manager, decider collector
    closing --> terminating: session/close answered, or 30 s. stdin closed, SIGTERM to the witnessed frontend
    terminating --> closed: exit, drains, census by binding empty
    terminating --> killing: 10 s without exit. SIGKILL
    killing --> closed: exit, drains, census empty
    killing --> close_stuck: 10 s more. one item, Send still refused
    closed --> released: release checklist done. tasks of this generation end as died_with_generation
    released --> [*]: the next input resumes a NEW generation
```

`Runtime.close` holds `command_lock` from `may_close(neon_card(...))` through the
closing write and its durability fence, then creates the task inside that lock.
The caller waits outside it with `wait_for(shield(task), timeout)`. A timeout changes
only the caller's answer and `close.timed_out`; a second close returns the existing
close, and Send refuses `closing`. Nothing reopens the generation.
An interrupted natural-exit release also keeps the record `closing`, so reconstruction
finishes it. The diagram's `closed` means frontend exit; `close.state` becomes `closed`
when the release checklist is empty.

A reconstructed close re-enters at `terminate`, never a second ACP close.
Reconstruction marks pending acts only; failed setups are never readied, and the
collector starts their task after serve. Both setup-failure branches close from
`terminate` with collector / `setup_failed`; no frontend means `no_process`, or
`abandoned` for an unwitnessed setup past its bound. Forced unknown ownership uses
the exact frontend witness and the processes carrying its generation's binding,
including bound lock holders, never a process with changed start ticks.

Every terminal path runs `census.by_binding` on a worker thread. It detects bound
processes, lock holders and the host's defunct children. `census.end_orphans` signals
only the binding orphans of a frontend witnessed absent, confirming pid, start ticks
and binding again at each signal. An old defunct child not named by a live transport
is reaped with `waitpid`, not signalled.

The release checklist names registry, generation tasks, readers, Syncer watch and
owner-lock descriptor until each is released; `Host.lifecycle_tick` drives remaining
entries each second. An entry outstanding five minutes after exit raises
`release_stuck`. Natural exit needs no later operator close to release its resident
object. A late hook is retained and raises `work_cut_by_close`.

`Runtime.stop` still detaches the host observer, not native work. Close retains the
database rows, generation files, immutable results and native conversation history;
forget and retention remain separate work.

## Scaling and neighboring work

Part 1 R2 moved delivery/context report computation out of stored reads, and P2 H3.1–H3.3
made native boundary reconciliation incremental, with full-prefix checks and kept-order
rebuilds off the loop. Fresh `Delivery.report` still reads and decodes every execution
result before projection, including for compact bound `context` on the shared loop.
Its history-sized computation remains alongside state/list reply size, native file and
artifact retention, and one process tree plus host
descriptors/tasks per frontend until collection/forget runs. Large output limits do not
bound these internal costs.

The morning diagnosis [ap:G4DHFE] reported about 6 Antigravity calls/s, 8,100 s of
15,600 s in those calls, a 42.9 s maximum and about 5 GB of replies; 152 live Neon
sessions comprised 525 processes and about 73 GB RSS. Those are cited historical
measurements, not a measurement performed for this diagram.

- **Standing seats core / Neon Piece 1, [ap:KAGHVA]:** its stored `changes`, `select`
  and `inputs` feed and its `oc_agy.collection`-based watch occupy the indexed
  observation and Result-collection boxes above, not the live state reconciler or
  process reaper. Its newer landing decision [ap:5KH3SI] records Piece 1 live on
  `91b01d95`; the worktree names in earlier briefs are historical, not proof it is
  still unmerged.
- **Tool-call projection and injected-frame folding (from [ap:JAH8L8], now external):** `GENERIC`/`MODEL` rows and `BEGIN TOOL RESULT DATA` folding moved out of `agy_reads` with the retired `events`/`tool_step` verbs; the shared `scripts/adapters/agy_transcript.py` parser reconstructs calls and ordered BTRD chunks, and the App folds them through `result_frame` + `toolResults: 1` + `conversation-row.js`.
- **Halted read-path fix, [ap:JT3L2U]:** its incomplete static caller census
  [ap:6X1ZM9] and final reconnaissance Result [ap:LI1A3Q] identify App, CLI,
  hooks, context MCP and engine paths above. The final Result corrects the
  census's ordinary App Neon estimate to one changes request per lap, or
  60 requests/min at a one-second cadence before extra pages and selections;
  it is not 120 Neon requests/min merely because Claude is also polled.
  It made no production fix, live rate measurement or accepted replacement read
  architecture. Its proposed work is not present behavior.

The account quota subprocess and App usage cache are separate from all of these
per-session context reads. Reuse [the maintained usage architecture](opc-neon-usage.md)
for the provider-wide hourly quota attempt, original observation clocks, named
accounts and pooled estimate; none of those makes an idle session collectible.
