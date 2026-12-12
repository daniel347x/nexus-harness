# Claude session identity, native state and reclamation

**Beacon tag:** `opc-claude-host-sessions`.
Related tags: `opc-host-core`, `opc-claude-seats`, `opc-claude-restart`,
`opc-seat-lifecycle`, `opc-manager`, `opc-runtime-code`.
See [opc-host-core.md](opc-host-core.md) for process boundaries and routing,
[opc-host-store.md](opc-host-store.md) and [opc-rows.md](opc-rows.md) for
persistence, working-store maintenance and retention,
[opc-seat-lifecycle.md](opc-seat-lifecycle.md) for the cross-runtime caller
oracle, and [opc-manager.md](opc-manager.md) for Manager composition and App
ownership. This describes current behavior, not a reaping design.
Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

## A conversation is not a process or a completed job

```mermaid
flowchart TD
    Start["scripts/oc_claude.py:start<br/>allocate UUID; capture account and admission"]
    Launch["Host.launch<br/>launch lock, UUID owner lock and generation journal"]
    Snapshot["launch.build_launch<br/>prompt, profile, role, MCP, context binding and source snapshots"]
    Spawn["channels.spawn or pipe fallback<br/>one native claude -p process"]
    Init["Correlated initialize; settings and Workflowy readback<br/>initializing / ready / launch_blocked"]
    Send["NativeSession.send → sole writer<br/>exact input UUID and durable receipt before write"]
    Native["Native stdout frames<br/>session_state_changed, init, result, task levels and lifecycle"]
    Project["NativeSession.frame / project<br/>generation-bound record, events and receipts"]
    Cards["Catalog cards<br/>derived busy / waiting / recency; indexed callers"]
    Idle["Native idle + known empty tasks + holds clear<br/>monotonic settled span"]
    Check["Collector: card-change & deadline reaper<br/>class graces (15m job/base; 3h conductor/manager/standing/unknown)<br/>fresh initialize + empty task snapshot; typed collector decider"]
    End["Writer ends input (end_session / EOF)<br/>→ close_task.run (30 s wait, SIGTERM, 10 s, SIGKILL, 10 s)"]
    Drain["NativeSession.exited<br/>PID exit → exited_draining → drains settled"]
    Retain["Owner gone; resident object released<br/>records, raw files and native transcript retained"]
    Reconnect["Host.reconnect / resume_snapshot<br/>same UUID and snapshots; next generation"]
    Forget["History-authorized Host.forget<br/>tombstone, background row and file deletion"]

    Start --> Launch --> Snapshot --> Spawn --> Init
    Init --> Send --> Native --> Project --> Cards
    Project --> Idle --> Check
    Check -->|"Qualified fresh proof; recheck before close"| End
    Check -->|"Unknown, changed or unsupported"| Idle
    End --> Drain --> Retain
    Spawn -->|"Crash or ordinary native exit"| Drain
    Retain -->|"Deliberate next input; no replay"| Reconnect --> Launch
    Retain -->|"Separate archive eligibility decision"| Forget
```

`cc-<UUID>` identifies the host conversation; `native_uuid` is Claude Code's
conversation UUID. `generation` identifies a host process incarnation, not
a Claude transcript revision. `Host.launch`, `resume_snapshot`, `reconnect`
and `launch.build_launch` preserve this distinction. Forks allocate a new UUID
using native resume/fork flags, and retain the base's snapshot provenance.
The conversation owner lock is inherited by the native child; a PID witness
includes PID, process start ticks and boot ID (`host.witness`, `owner_lock`).
One matching PID alone is not proof of a usable writer.

Fresh composition is single-sourced: `manager.compose_manager_prompt`,
`seat_prompt.compose_quick_worker_prompt`, `compose_cast_worker_prompt`,
`compose_conductor_prompt` and `quick_agent.manager_quick_definition` are thin
callers of `prompt_composer.compose` over `config/prompt_slots.toml` and
`agents/prompts/**` (the declared `claude_*` profiles), with no caller-side prose
adaptation. See [opc-agents-prompts.md](opc-agents-prompts.md) for the
three-runtime slot assembly.
Stored resumes preserve primary prompt/settings sources and permit URL-only
Workflowy endpoint migration; Manager resumes regenerate their private
`agents.json`. Worker forks retain base agent bytes and request environment.
Published host code and the original native launch snapshot retain separate
source identities; see [opc-runtime-code.md](opc-runtime-code.md).

## What the host knows, and from which level

| Held fact or public state | Evidence and authority |
|---|---|
| `launching`, `initializing`, `ready`, `launch_blocked` | Host orchestration states, not native turn states. `Host.launch` creates the generation; `NativeSession.project` processes correlated initialize/auth, and controls/settings/Workflowy owners establish readiness. |
| `native_session_state` | Claude Code's `session_state_changed` push (`idle`, `running`, `requires_action`), or a correlated initialize readback. `NativeSession.project` retains its cursor; only pushes establish `native_state_push_cursor`. |
| `primary_turn_open` | Derived from primary `system/init` opening and primary `result` closing. It is native event evidence interpreted by the host, distinct from native session `running`, which can include background work. Child-scoped frames do not close the primary turn (`NativeSession.project`). |
| Queued, started, acknowledged, delivered input | Correlated `command_lifecycle`, exact replay echo and matching input UUID/submitted content; not inferred from arbitrary prose (`NativeSession.project`, `send`, `writer`). Accepted and written are host journal facts, not native consumption. |
| Input completed | Named primary results reconcile the input UUID; `Host.reconcile_pending_inputs` records the matching current input's `last_outcome` in the same batch as receipt completion. Background/synthetic origins retain separate identity and supervision. A turn outcome is not proof that the whole job succeeded. |
| Background tasks and wake pending | Native `task_started`, `task_updated`, `task_progress`, `task_notification` and validated `background_tasks_changed` levels, matched by task ID and run ID. Empty child-scoped or malformed levels do not establish primary emptiness (`NativeSession.project`). |
| Busy / waiting / done / attention | Host and caller projections, not a native enum. `catalog/rules.py:is_busy`, `is_waiting`, and `scripts/oc_claude.py:_seat_phase_typed`, `_read_turn` combine native facts, receipts, recovery and attention. `done` can mean a settled turn while the process is still alive. Background work can produce `waiting`; errors can produce `attention`. |
| `exited_draining`, owner `draining` | Actual native PID exit, while stdout/stderr or inherited pipe descendants still owe drains. `NativeSession.exited` retains the lock until drain completion; pipe exit observation checks returncode every 50 ms. |
| `exited`, owner `gone` | Normal exit plus drains, or reconstruction's absent recorded PID/start/boot witness and free owner lock. `owner_proved_gone` also rejects remaining drain holds. An old state string alone is insufficient (`NativeSession.exited`, `Host.reconstruct`, `settlement.owner_proved_gone`). |
| Ownership unknown | Surviving/unknown process or lock without an adoptable writer; unreadable records preserve their bytes. Never equivalent to idle or gone (`adoption.takeover`, `leave_uncertain`, `Host.reconstruct`). |
| Sleeping / collected | Host close reason after qualified collection, not a native conversation deletion. A next deliberate Send reconnects that same conversation (`collection.collect_session`, `Host.reconnect`). |
| Archived / caller `gone` | Host tombstone after separate History eligibility and forget admission; `Host.forget` stamps the tombstone with the final local `working_store` revision and `conversation_forgotten` loss fact so scoped replay reports `gap: true` and `complete.*: false`. The exact record remains addressable as archived, distinct from an idle or collected process (`Host.forget`, `Store.record_forget_tombstone`, `scripts/oc_claude.py:_read_turn`). |
| Long silence | Time since stdout/stderr activity, an observation only. It never establishes idle, completion or safe collection (`Supervisor.activity`, `observe_silence`). |

Native transcript files retain conversation content but have no host generation
or live-process lease. This host's live Claude state path is the owned process
and its protocol events, not text search in a transcript or a final answer
saying “done.” Typed error classification and protocol interpretation remain
host policy; they must not be confused with a native lifecycle enum.

The shared card writer reads the matching stored outcome; older records without it
read `unknown`. Quota, launch, initial settings, escalation, recovery and undelivered
input attention are record-only faults, not new process holds. The record writer
publishes stuck input IDs from pending withheld or uncertain receipts and clears that
fact when the process is visibly working again. Launch faults refuse Send through
`may_send` without adding an operator-close hold.

## Collection: process reclamation, not evidence retention

`NativeSession.reset_settlement` and `update` maintain the monotonic settled
clock only while native idle, known empty registered tasks, no standing holds,
and all automatic holds agree. Activity, admission and holds revoke the span;
releasing a hold restarts it. `adoption.build` can restore a valid saved
monotonic span for the same proved-live, same-boot generation; caught-up work
or blockers still reset it. A new native incarnation does not inherit that age,
and no age is reconstructed from a wall clock.

`Host.lifecycle_tick` drives one shared `collector.Collector` over both Claude
and Neon registries once a second (P2 [ap:DSXMTG] rev 2.5; H2.4): there is no
180 s sweep and no single global threshold. The collector judges a session only
on card change (`Collector.note`) or a scheduled deadline (class grace,
stalled bound, own-item bound, hold expiry, or the 48 h final bound), capped at
16 judgements per tick and 4 closes in flight across both runtimes. Class graces
live in `session_card.GRACE`: 15 min for `job` and `base`, 3 h for `conductor`,
`manager`, `standing` and `unknown` (`unknown` raises `class_unknown` once on
its first settled judgement). At first start on a boot the collector persists
`meta['lifecycle.collector_epoch']` and passes it as `not_before`, so restored
spans never close before one grace after activation while warm restarts on the
same boot keep the epoch.

`rules.collection_refusal` returns typed `{code, text}` refusals and validates
the process's launch envelope and observed capabilities, not a CLI version pin.
Unreviewed-name envelope reasons (`unknown_profile_keys`, `unknown_env_names`)
no longer refuse collection: names still unreviewed against the current lists
and stripped parent-session env names raise host-wide once-only
`envelope_unreviewed:<name>` items (`meta['lifecycle.envelope_unreviewed_raised']`).
An `unknown_subtype` refusal is judged the same way: a subtype marker is re-judged
against the inventory at each judgement, as envelope names are, so a review cures
the generations that carry it at the collector's next pass with no relaunch.
Idle-proof refusals raise `collection_refused:<code>` items. A never-tasked
process whose only hold is `background_level_unknown` queues a seed-only
readback immediately rather than waiting on a sweep.

At the boundary, `collect_session` takes the Send gate, gates on
`host.collector.check_automatic` (`session_card.may_close(mode='automatic')`),
checks the exact process witness, issues a journaled native initialize and
requires its correlated same-generation PID response to report idle, then a
fresh valid empty `background_tasks_changed` snapshot. That second frame has no
native request ID: the host binds it by generation, frame order and observed
work revision (`collection.start_readback`, `observe_readback`,
`NativeSession.project`). The readback certificate is usable for 30 s.
The first empty-level observation can seed an unknown level but cannot close.
Every work hold and `may_close` are rechecked before authorization with no
await before EOF, recording `decider('collector', 'grace:<class>:<seconds>',
attested=True)` on `close.decider`, `input_close_authorized` and
`collection_close_authorized`.

`settlement.settlement_blockers` is shared by collection, operator close and
guarded restart. Operator `close_input` accepts typed `decider`, `force`, and
`binding` (verified against live Claude/Neon sessions to attest `manager` or
`session`; forced closes refuse `unknown`/`collector`/`keeper` and skip
blockers, or terminate an `owner='unknown'` live frontend by witness while
refusing an absent frontend). `hold` and `release` admit/release `tenure`,
`base` and `stays` holds under `command_lock`, survive resume, refuse
`forgotten`, and bind only the collector. Unsettled refusals past their
`stalled_bound` with no native frame (`NativeSession.boundary_mono`, never
control traffic) raise `stalled:<code>`; an unheld non-Manager open item with
no native boundary for 48 h (`FINAL_S`) closes through `may_close(mode='final')`.

The writer uses native `end_session` on channels or stdin EOF on pipes and
hands that actual end of input to the same `close_task.run` used by Neon:
30 s from `stdin_closed`, then witness-checked SIGTERM, 10 s, witness-checked
SIGKILL, 10 s, or one `close_stuck` item. Ordinary EOF exit records
`natural_exit` with no signal. `input_close_queued` proves only admission;
`process_exit` and `process_drains_settled` prove subsequent exit.
There is no native atomic idle-and-close lease. The qualified envelope
excludes cron and invisible detached work; arbitrary external descendants
are not certified by an empty native task registry.

## Host loss, recovery and retained resources

`adoption.takeover` / `build` / `catch_up` can attach an exact live channels
generation at committed offsets, preserving UUID, PID, generation and binding.
Catch-up holds Send, answers retained protocol requests and restores readback;
it never replays a semantic input. Unwritten receipts are reconciled from
their own intent evidence (`adoption.resolve_unwritten`). Pipe generations
cannot be reattached; they stay uncertain until exit and lock absence are proved.
`Host.recheck_orphans` runs every 60 s, not on every client read.
`Host.reconnect` is the registered Manager-only convenience path; seat
follow-ups use the same-UUID `resume_snapshot` owner rather than acquiring
Manager reconnect authority.

Warm restart drains admitted writer work and replaces only the host.
`restart.RestartLifecycle` retains its operation ID and target source;
`restart_state.finalize_service` separates service readiness, continuity
counts and notice delivery. Guarded restart can deliberately settle/close
owners first and supports opt-in `--compact-store`
(`RestartLifecycle.compact_store`, invalid with `--warm`): after proved Claude
native absence and `host.lock` absence, it converts `host.sqlite3` (and offline
`rows.sqlite3`) to `PRAGMA auto_vacuum=INCREMENTAL` and runs offline `VACUUM`
once on the forward path (bypassed on recovery). `Supervisor.proved_loss` and
`execute` own the distinct recovery journal; a Manager never receives a generic
automatic continuation.
`observations.ObservationLedger` inventories exact native observer tasks and
their effects; observer retirement is an explicit maintenance operation,
not the automatic collector.

At native exit `NativeSession.exited` closes local stdin, runs the generation's
binding census on a worker thread, waits for drains, closes the UUID lock descriptor
and calls `Host.release_ended`. It starts the idempotent release checklist: registry,
generation tasks, channel readers/pidfd, Syncer watch and owner descriptor.
The one-second lifecycle tick drives outstanding entries; five minutes outstanding
raises `release_stuck`. The census detects binding orphans and defunct children;
only an absent frontend's confirmed binding orphans are ended by `end_orphans`.
`channels.Process`
waits on a pidfd and reaps only its own child; an adopted owner's exit code
can be explicitly unknown. Child-held pipes can delay reclamation without
keeping the original native PID alive.

Adoption distinguishes the close's journal evidence. `stdin_closed` keeps it closing
and re-enters the shared task's 30 s wait without another EOF. Only
`input_close_authorized`, with no actual end journal, restores the prior readiness,
resets `close` to `none` and records `close_not_written`; nothing is reissued.

Collection keeps the host session record, operating journals (`receipts`,
`controls`, `permissions`, `incidents`, `recoveries`, `results`), retained
stream skeletons, generation snapshots/raw bytes and Claude's native
transcript/subagent files; no collector TTL deletes them. Independently of
process collection (including while a session is live or settled), bounded
working-store maintenance (`Host.maintain_working_store`,
`Store.retire_stream_batch`, `SqliteRows.collect_parts`) retires closed-stream
content-block deltas, coalesces `system/thinking_tokens` runs, collects
obsolete `row_parts`, and deletes superseded file-mode legacy row copies while
preserving starts/stops, finals, active fragments, operating events and raw
generation files; new permission/incident writes use canonical v2 payloads
referencing raw stdout (`adoption.invocation_facts` decodes v1 and v2 via
`view='decision'` without raw reads). Only a separate History decision reaches
`Host.forget`: it commits an archived tombstone carrying the final
`working_store` revision/loss fact and `forget_pending`, then
`Host.run_forgets` confirms file-mode Projector deletion and removes the 16
per-session `FORGET_TABLES` (including `working_store`), and
`remove_forget_files` removes the run directory, expected transcript and native
subagent directory. The tombstone remains (`Host.reinstate` lifts it and clears
tombstone `working_store` metadata); the deleter resumes pending work after a
restart. Fresh databases enable `PRAGMA auto_vacuum=INCREMENTAL` and reclaim
freed pages via bounded `reclaim_pages(64)` under Syncer checkpoint ownership;
pre-incremental databases do not shrink on row deletion alone until converted
by guarded `--compact-store`.

## Scaling boundaries

- Resident session objects, open native channels, locks, pidfds and live
  supervision work scale with retained live owners, including idle but
  collector-ineligible ones (`Host.sessions`, `channels.Process`,
  `Host.lifecycle_tick`).
- Session records, operating journals, retained stream skeletons and raw
  generation files remain durable until explicit archive/forget (closed-stream
  deltas, obsolete row parts and superseded legacy row copies are collected
  earlier by bounded working-store maintenance; see
  [opc-host-store.md](opc-host-store.md) and [opc-rows.md](opc-rows.md)).
  Catalog cards are indexed derived state, not a retention policy
  (`catalog.Cards`, `catalog/questions.py:inventory`, `changes`).
- `Host.walk_at_start` skips trusted settled cards by index; a first build,
  untrusted restage or older writer can require a full record walk.
  `Cards.step` repairs/builds in cooperative slices.
- Core state/event projection, inline commits, bounded working-store
  maintenance (`Host.maintain_working_store`, 20 ms/250-entry slice per 1 s
  tick, deferred under group sync), optional inline row backfill and Neon
  dispatch share the same event loop; Reader isolation does not isolate those
  paths. Nominal collection and orphan cadences can slip when that loop stalls.
- Missing host responses are unknown, never a negative liveness proof.
  `client.Client.request` retries only typed no-read Reader refusals for a
  required caller; possible writes remain query-only. `scripts/oc_claude.py:wait`
  is an observer, not a native process reaper.
