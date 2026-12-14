# Neon host: ACP execution, start gate, drain, evidence, read cost and process lifetime

**Beacon tag:** `opc-neon-host`.
**Related diagrams:** [host core, front door and health](opc-host-core.md) (`opc-host-core`),
[host store, tables and meta keys](opc-host-store.md) (`opc-host-store`),
[seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`),
[Neon usage](opc-neon-usage.md) (`opc-neon-usage`),
[Manager launch](opc-manager.md) (`opc-manager`).

**Drawn from:** committed `opencode-companion` baseline `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (source facts only, not an attestation of code loaded by resident processes). This page describes the current code honestly — including the host-private `lifecycle.neon_gate`, `Runtime.drain`'s in-memory session scan, off-process `/proc` scans, private registry/usage sidecars, text fallbacks, unpaged delivery decodes, and exception catches — and proposes no new mechanism. Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

## 1. One host, a separate native owner

`agy-<host UUID>` identifies a host execution; `native_session_id` identifies the Antigravity conversation; `generation` identifies its frontend attachment.

```mermaid
flowchart TD
    subgraph CALLERS["Callers (each packet carries caller &amp; operation labels)"]
        CLI["oc_* scripts: oc_agy, oc_seat, oc_steer, oc_neon_switch, oc_seat_posture"]
        APP["Manager App (incl. GET /api/neon/sessions → oc_neon_switch quiet)"]
        KEEP["Engine keeper &amp; Door (AgyAdapter.send_prepared)"]
        HIST["History capture/prune &amp; memory ingest (agy_transcript.py)"]
        HOOK["Neon hooks: per-generation copied hook.py (agy_hooks.py)"]
        CTX["Neon context MCP: per-generation copied context_mcp.py (agy_context_mcp.py)"]
    end
    DOOR["Front door: reader.reader_bound(packet)"]
    READER["Reader query workers (changes from 0 → bulk worker)"]
    AR["agy_reads.answer: state, card, filtered list, changes, select,<br/>inputs, turn_reply, receipt, resolve, delivery, unbound context<br/>(no writes/cards; turn_reply reads transcript_full.jsonl directly)"]
    subgraph CORE["Host core loop (antigravity.Runtime)"]
        RT["Runtime.dispatch: launch, send, close, hold, release, fork, resume,<br/>load, fork_call, bound context, _hook, _hook_emitted,<br/>neon_gate, drain, quota_read (top-level drain also routes here)"]
        GATE["Start Gate &amp; Admission (spawn_lock)<br/>meta['lifecycle.neon_gate'] + login_account() + subscriptions.json<br/>admit_generation (launch/fork/resume/load); verify_send_account (send)<br/>neon_gate(status/close/open); quota_read (agy usage --json)"]
        DRAIN["Runtime.drain<br/>closes gate → oc_usage_neon.save_for_drain → iterates in-memory<br/>self.sessions.values() &amp; closes settled sessions (4 in flight)"]
        RO["Runtime.reconcile_owned(view)<br/>live at native boundary; shadow view in observer worker"]
        OB["Runtime.observer_tick (1 req/tick) + _observer_message + apply_frame<br/>CAS on agy_versions.records_version &amp; birth_proof_record"]
        SC["Runtime.store_card: CAS on agy_versions.version"]
        BF["Host.lifecycle_tick → Runtime.backfill_tick<br/>_warm_backfill_slice (15 ms), 1 marked card, 1 order step"]
    end
    PUB["Runtime.card_publisher: card_body in worker thread (mode=ro, max 2)"]
    SH["agy_observer_worker (1 child process)<br/>stat + shadow reconcile_owned → frames (≤200 puts, 1 MiB);<br/>killed &amp; restarted if silent 120 s"]
    subgraph DB["host.sqlite3 (sole writer: core)"]
        T0["meta['lifecycle.neon_gate']"]
        T1["agy_sessions, agy_sends, agy_sources, agy_delivery, agy_live<br/>write-on-change; marks agy_backfill.card=0; direct records_version"]
        T2["agy_cards: 1 stored card per execution"]
        T3["agy_backfill (card/ordered/epoch/forgotten) + agy_versions + agy_meta"]
        T4["agy_event_order (body-free byte ranges) + agy_events (hook offsets)"]
    end
    Owner["Native: sole FIFO stdin writer, stdout/stderr, exit observer"]
    Front["agy acp --process-per-session, worker, context MCP &amp; hooks"]
    SYNC["Syncer group round (all Neon commits defer_sync=True)<br/>effects await Syncer.durable(); Reader uses reader_fence/fence_covered"]

    CLI & APP & KEEP & HIST & HOOK & CTX --> DOOR
    DOOR -->|"stored Neon reads (Reader on)"| READER --> AR
    DOOR -->|"mutations &amp; boundaries (or Reader off)"| RT
    RT -->|"stored reads when Reader off"| AR
    AR -->|"read only"| DB
    RT --> GATE --> T0
    RT --> DRAIN --> T0
    RT --> RO --> T1
    RT --> Owner
    Owner <-->|"ACP over FIFO+files (or legacy pipe)"| Front
    Owner --> T1
    T3 -->|"marked card=0"| PUB --> SC --> T2
    BF --> PUB
    BF -->|"order_plan off-loop; agy_order_rebuild/sweep"| T4
    OB -->|"next candidate"| SH -->|"checked frames"| OB -->|"agy_put_encoded"| T1
    DB --> SYNC
```

With the Reader on, stored Neon reads (`reader.NEON_READER_OPERATIONS` + unbound `context`) route to Reader workers (`changes` from 0 to `claude-rbulk`), answered by `agy_reads.answer` (`agy_reads.py:1192–1227`) with zero writes and zero card computation (`health.antigravity.card_computes_on_read == 0`). Observation runs only at native boundaries (`_hook`, `prompt_response`, bound `context`, `Native.exited`, fork source) via `Runtime.reconcile_owned`, or off-loop via `agy_observer_worker` (`Runtime.observer_tick` -> `apply_frame`). Every Neon write commits **deferred** (`defer_sync=True`); effects (`launch`, `send` prompt frame, ACP `session/close`, `_hook` reply) await `Syncer.durable()`.

### Birth, attachment and retained ownership

- `Runtime.launch` (`antigravity.py:5254`) first calls `admit_generation('launch')` (writes nothing on refusal), then creates a private workspace, `generation-1/`, takes `<run_dir>/owner.lock`, snapshots `system-prompt.txt` (via `prompt_composer`), copies `agy_hooks.py` -> `hook.py` and `scripts/agy_context_mcp.py` -> `generation-N/context_mcp.py` (deployed copies kept across warm adoption), and registers the execution before `Native.setup`.
- `build_launch` (`antigravity.py:995`) cleans the child environment with `service_env.child_environment(os.environ)` minus 7 Google key names (`removed_env_names` recorded), passes Workflowy HTTP MCP and local context MCP, and requests `100%` compaction (no effective threshold readback). `Native.setup` (`:1265`) records PID/start/boot witness and channel identities (FIFO+files, pipe fallback only on pre-spawn channel failure), runs ACP `initialize` + `session/new`, verifies model/effort readback, and writes canonical `setup_failed` or `closing_failed_start` on failure before host-owned close.
- Warm `Runtime.reconstruct` (`:4770`, called by `reconstruct_startup` over `agy_sessions WHERE forgotten=0`) adopts live/closing/setup-failed/unreleased records by exact witness, `owner.lock`, and channel device/inode/mode/flags (`channels.attach`) without replaying input; `_warm_backfill_slice` (`:4710`, 15 ms slices on `backfill_tick`) restages non-forgotten cards missing `release` or `card1.context`.
- `Runtime.fork` (`:5967`) uses ACP `session/fork` (creating a new host UUID, workspace, frontend, and provenance snapshot via `agy_lifecycle.snapshot_fork_provenance`). `Runtime.resume` / `load` use `Runtime._attach` (`:6129`): refuses `forgotten` and refuses `operator_force_closed` unless `reopen=True` with a `dan`/`manager` decider, runs `admit_generation` against the session's account stamp, rebuilds any owed kept order and verifies the full prior prefix off-loop, and incrementally reconciles via `agy_lifecycle.reconcile_history_on_attach`.
- **The prompt text each Neon operation sends (`docs/architecture/opc-agents-prompts.md` §4):** `Runtime.launch` stores the composed text on the execution record and writes `generation-1/system-prompt.txt` (`prompt_sha256`). `Native.setup` (`:1265`) sends `_meta.antigravity.systemPrompt.append = system_prompt_for(record)` (the record's text, else that file) with `session/new`, `session/fork`, `session/resume` and `session/load`, and refuses a native ACP that does not advertise the append route. `Runtime.resume` / `load` (`_attach`) write the new generation folder from that same text and take no prompt argument; `Runtime.fork` uses the base's text unless the caller passes one; warm `reconstruct` runs no `Native.setup`. A changed source page therefore reaches a Neon session only through a fresh `launch`.

## 2. Neon start gate (`lifecycle.neon_gate`), `admit_generation`, `drain`, `neon_quiet` and `quota_read`

```mermaid
flowchart TD
    Meta["host.sqlite3 meta['lifecycle.neon_gate']<br/>{state: open|closed, epoch, account, at, decider, reason}<br/>init: closed (collector/activation) at antigravity.py:3848-3863"]
    Login["antigravity.login_account() (:199-237)<br/>reads agy login JSON id_token_email (100 ms retry)<br/>maps via private subscriptions.json (_load_neon_enrollments :140-156)<br/>unknown fails closed as neon:unknown"]
    Admit["Runtime.admit_generation (:3959-4047, under spawn_lock)<br/>gates launch, fork, resume, load:<br/>1. gate.state == 'open' (else NEON_GATE_CLOSED)<br/>2. login_account() known (else ACCOUNT_UNKNOWN)<br/>3. gate.account == login; mismatch AUTO-CLOSES gate with<br/>   forged decider('collector','gate:login_changed') → LOGIN_CHANGED<br/>4. fork/resume/load: record.account == login (else ACCOUNT_MISMATCH)"]
    SendChk["Runtime.verify_send_account (:4049-4077)<br/>gates Native.send before any receipt write:<br/>checks record.account == login_account()"]
    GateOp["Runtime.neon_gate (:4386-4568)<br/>• status: read-only (allowed while stopping)<br/>• close: durable closed under spawn_lock<br/>• open(account): unchanged non-latched checks login only;<br/>  switch/activation: neon_quiet(include_login=False) → login check →<br/>  mint _pending_open token → quota_read(_open_token) →<br/>  _record_open_quota (writes oc_usage_neon sidecar!) →<br/>  recheck quiet2 &amp; login under spawn_lock → open"]
    Quiet["Runtime.neon_quiet (:4113-4205)<br/>off-process /proc scan (census._agy_processes_scan)<br/>enriched with self.sessions + agy_sessions (owner IN owned/unknown)<br/>returns verdict yes/no/unknown, processes, token_holders, stale"]
    QRead["Runtime.quota_read (:4213-4329)<br/>verifies gate open or one-use _pending_open token under spawn_lock;<br/>spawns agy --log-file &lt;tmp&gt; usage --json off-loop (cleaned env);<br/>VALIDATION_REQUIRED caches self._validation_required in memory"]
    Drain["Runtime.drain (:4569-4640; also top-level Host.dispatch 'drain')<br/>1. closes lifecycle.neon_gate (reason='drain') under spawn_lock<br/>2. calls _save_outgoing_quota → oc_usage_neon.save_for_drain<br/>3. iterates in-memory list(self.sessions.values()) (:4638)<br/>   checks settled(neon_card) &amp; may_close(card, mode='operator')<br/>   closes settled sessions via close_task (Semaphore(4))<br/>   returns {gate, closed, not_settled, quota_saved}"]
    Ext["External callers &amp; readers<br/>• oc_seat_posture.neon_gate_closed() (:491-506): host health IPC (2 s,<br/>  ambient OC_CLAUDE_HOST_SOCKET, swallows Exception → None)<br/>• oc_neon_switch.py: quiet / check / drain / gate<br/>• App GET /api/neon/sessions → oc_neon_switch quiet --json"]

    Meta <--> Admit
    Login --> Admit
    Login --> SendChk
    Meta <--> GateOp
    GateOp --> Quiet
    GateOp --> QRead
    Meta <--> Drain
    Meta -.->|"health.lifecycle.neon.gate"| Ext
```

## 3. Lifecycle facts, delivery pipeline and process release

| Fact | Producer and authority | Qualification / current caveats |
|---|---|---|
| Registered, starting, initializing, ready | `Runtime.launch`, `Native.setup` | Setup readiness, not turn completion or MCP tool proof. |
| Own turn running vs idle | `Native.send` / `prompt` / `Runtime.hook(PreInvocation)` set `own_turn='running'`; **`Runtime.hook(Stop)` is the only hook that sets `own_turn='idle'`** (setup initializes unused gen idle; `Runtime.close` / `close_task.terminal` clear stale own turn on exit/close via `_clear_neon_own_turn`) | Omitted `Stop` leaves `own_turn='running'` (W5-B.7 5 s `stop_omission` timer via observer + `apply_frame` CAS). `fullyIdle=False` preserves bg work and qualifies CF-32 reply bounds (`own_turn_stopped`, `own_turn_stop_step`). |
| Background tasks & wake pending | `Transcript.background_settlement`, `Native.reconcile_background_tasks` (`task_scan`) | Uses typed fields first plus explicit native text fallbacks (`SYSTEM_MESSAGE`); earlier-gen unresolved tasks end as `died_with_generation` only when prior gen process absence is proved. |
| Input consumed & final response | `Native.reconcile_receipts` (`agy_sends`), `Native.prompt_response` (`stopReason == end_turn`) | Typed IDs/cursors first; native 1.5.25 `USER_REQUEST` wrapper fallback; `unconsumed_inputs_checkpoint_excluded` requires 5-part receipt-bound CHECKPOINT proof. |
| Required tool data delivered | `Delivery.retain` (`original.bin` + manifest, `DEFAULT_BUDGET=24000`, `frame_version=2`, `tool_args_sha256` only), `Delivery.prepare` (`injectSteps`), `verify_native_delivery` | Hook emission (`_hook_emitted`) is not acceptance; post-consumption checkpoint keeps `delivered` (`residency: summary only`); pre-consumption compaction stays `compacted` (incomplete). `_banner_uri_fallback` (`agy_delivery.py:149–185`) uses regex matching for agy 1.5.25 truncation banners and changed-argument notices. |
| Lifecycle phase, occupancy & Send | `antigravity.work_status` -> `card_writer.neon_card` -> `session_card.phase`; `oc_agy.socket_occupied`; `antigravity.idle_blocker` -> `session_card.may_send` (rechecked synchronously in `Native.writer` with zero awaits before `stdin.write`) | `NEON_BG_PROMPT_SUPPORTED=True` admits qualified parked background waits via multi-RPC; prepared `when='now'` passes `only_if_idle=False` waiving only `own_turn`; `oc_agy.collection` collects socket Results without closing the frontend. |
| Stored card & context | `Runtime.card_publisher` -> `agy_reads.card_body` (off-loop RO) -> `Runtime.store_card` CAS -> `agy_cards`; `card_writer._neon_context` projects <= 512 B `card1.context`, while fat `context` stays host-internal (`agy_context.context_report` reads O(1) `agy_sources.last_model_invocation_json` + unpaged `Delivery.report(compact=True)`) | `agy_context_mcp.project_model_context_report` strips delivered error-free pending rows and internal paths/digests for the model without mutating stored cards. |
| Process close & release | **Engine `Close` owns automatic/final close policy** and invokes `Runtime.close(mode=...)`; operator invokes `Runtime.close` or `Runtime.drain`; setup failures invoke close from `terminate`. Shared `close_task.run`: ACP `session/close` (30 s) -> SIGTERM (10 s) -> SIGKILL (10 s) -> `close_stuck`, then `close_task.terminal` (`census.by_binding` + `end_orphans` off-loop, drains, idempotent release checklist via `release_tick`, 5 min -> `release_stuck`). | **Host `Collector` does NOT auto-close Neon sessions** (only `Runtime.close(mode='automatic')` calls `collector.check_automatic` at `:5844` when invoked by Engine `Close`). Forced `dan`/`manager` close latches `operator_force_closed` across generations until explicit `reopen=True`. `Runtime.stop` detaches observer/worker without closing frontends. |

```mermaid
flowchart LR
    Post["PostToolUse: exact Workflowy result"]
    Retain["Delivery.retain: original.bin + manifest + compact pointer (agy_delivery)"]
    Prepare["PreInvocation: Delivery.prepare → active agy_live batch"]
    Emit["_hook reply (durable) → _hook_emitted"]
    Boundary["Native boundary (or agy_observer_worker shadow job)"]
    Owned["Runtime.reconcile_owned(view):<br/>64 KiB tail + suffix observe, schedule_scan,<br/>Delivery.reconcile, missing_hooks, receipts, task_scan"]
    Store["Store.agy_put / agy_put_encoded (on change only)<br/>deferred batch (defer_sync=True); marks agy_backfill.card=0"]
    Sync["Syncer._log_round (group) or inline fsync<br/>effects await Syncer.durable()"]
    Pub["Runtime.card_publisher → card_body (worker thread, mode=ro)"]
    Card["Runtime.store_card CAS → agy_cards at new agy_meta.version"]
    Read["agy_reads.answer (Reader worker or core; zero writes/computes)"]

    Post --> Retain --> Prepare --> Emit
    Boundary --> Owned --> Store --> Sync
    Store -->|"card=0 wake"| Pub --> Card --> Read
```

## 4. Every Antigravity operation (`28dab6a91`)

Stored reads run on Reader workers (`agy_reads.answer`) when Reader is on, else on core by the same function; all other operations run in `Runtime.dispatch` on the core loop. Bounds: `limit` / id lists <= 200 (`delivery` <= 100), multi-row pages < 1 MiB with at least one whole row.

| Operation | Route | Reads | Writes & Sync | Cost class & notes (`28dab6a91`) |
|---|---|---|---|---|
| `state` | Reader / Core | `agy_reads.stored_state`: `agy_sessions`, `agy_cards`, 1 `agy_sends` receipt | None | O(1) rows, uncapped; absent/stale card answers `phase: unknown` (`card_pending`/`card_stale`). |
| `card` | Reader / Core | `agy_cards` + `agy_versions` | None | O(1); `card: null, card_pending: true` before first publication. |
| `list` | Reader / Core | `execution_ids` or `socket` (`agy_versions_by_socket`), then `stored_state` | None | Paged <= 200 / < 1 MiB; unfiltered call refused `unfiltered_list`. |
| `changes` | Reader (`from 0` bulk) / Core | Indexed changed executions + stored `agy_cards`; optional `hold_ms <= 30 s` in Reader front | None | Indexed page <= 200 / < 1 MiB; fenced in Reader front if pending input. |
| `select` | Reader / Core | Indexed `role`/`program`/`socket`/`parent`/`execution_ids` + stored `agy_cards` | None | Paged <= 200 / < 1 MiB. |
| `inputs` | Reader / Core | `agy_reads.inputs_page` over `agy_receipts_by_acceptance` | None | O(page) <= 200; does not need `agy_event_order`. |
| `turn_reply` | Reader / Core | `agy_reads.turn_reply_page`: receipt + next receipt + `agy_context.native_entries_range` reading `transcript_full.jsonl` directly | None | O(turn rows); **no longer depends on `agy_event_order` or `order_pending`** (`agy_reads.py:588–660`). |
| `receipt` | Reader / Core | Point read in `agy_sends` (`_decode` restores `submitted=original`) | None | O(1); fenced under group sync if unwritten. |
| `resolve` | Reader / Core | `agy_versions` PK prefix range `LIMIT 2` | None | O(1); `prefix_ambiguous` / `prefix_not_found`. |
| `delivery` | Reader / Core | `agy_reads.delivery_page` over `agy_delivery` by `result_id` | None | O(page) <= 100 / < 1 MiB; implemented & advertised (`Host.dispatch` stopping allowlist at `host.py:5864` omits it). |
| `context` (unbound) | Reader / Core | Stored `agy_cards.body['context']` | None | O(1); `card_pending` before first publication. |
| `context` (bound) | Core only | `Runtime.bound` -> `reconcile_owned` -> `context_report` (O(1) `agy_sources` scalar + **unpaged `Delivery.report(compact=True)` over all execution `agy_delivery` rows**) | Deferred on change | O(increment) + O(R) result decode on core loop; `agy_context_mcp` slims response for model. |
| `launch` | Core only | `admit_generation('launch')`, prompt/source files | Workspace, `owner.lock`, snapshots, `agy_sessions`, ACP spawn; awaits durable + card | File creation/hashing + async ACP setup; returns stored `state`. |
| `send` | Core only | `verify_send_account`, exact receipt, `may_send` (rechecked in `Native.writer`) | `agy_sends`, `agy_sessions`, FIFO prompt write; awaits `durable()` | Exact duplicate returns stored receipt even without live owner (`:6443–6450`). |
| `close` | Core only | Record, `agy_sources`, `may_close` (`collector.check_automatic` for `automatic`), witness | `closing` + `agy_events` + `close_task.start`; awaits `durable()` + shielded `timeout` | Default 30 s bounds caller wait only; `operator_force_closed` latched on forced `dan`/`manager` close. |
| `hold` / `release` | Core only | Record under `command_lock` / `_hold_locks` (`antigravity.py:6330, 6369`) | Updates `record['holds']`, deferred commit; refreshes settled clock | Refuses `forgotten`; returns updated `card/1`. |
| `fork` | Core only | `admit_generation('fork', source)`, `snapshot_fork_provenance`, ACP `session/fork` | New child execution, workspace, `owner.lock`, frontend; awaits durable + card | Parent pending batches/flags never copied; `LifecycleTranscript` records nonzero `fork_boundary`. |
| `resume` / `load` | Core only | `admit_generation`, `owner_evidence`, off-loop `order_plan`/prefix check (`_attach`) | New generation, snapshots, `reconcile_history_on_attach`; awaits durable + card | Refuses `forgotten` and `operator_force_closed` (unless `reopen=True` by `dan`/`manager`). |
| `fork_call` | Core only | `Runtime.bound` with `tool_call_id` + `tool_call_binding` | None | Returns bound shell call witness for Manager self-fork proof. |
| `_hook` / `_hook_emitted` | Core only | `hook_sha` dedupe lookup + `reconcile_owned` (64 KiB tail + suffix) | `hooks.bin`, `agy_live`, `agy_delivery`, `agy_sources`, `agy_events`; awaits `durable()` | `_hook_emitted` handles closed-gen `EVENT_NOT_RETAINED` cleanly (`:6470–6478`). |
| `neon_gate` | Core only | `meta['lifecycle.neon_gate']`, `login_account`, `neon_quiet`, `quota_read` (`open`) | Updates `meta['lifecycle.neon_gate']`; `open` writes `oc_usage_neon` sidecar | `status` allowed while stopping; `open` runs two `/proc` quiet checks + `agy usage --json`. |
| `drain` | Core only (also top-level `drain`) | `meta['lifecycle.neon_gate']`, in-memory `self.sessions.values()`, `neon_card` | Closes gate, calls `oc_usage_neon.save_for_drain`, starts `close_task` on settled sessions | Never queries Store for non-resident sessions; paced at 4 closes in flight. |
| `quota_read` | Core only | Gate `open` or `_pending_open` token under `spawn_lock` | Spawns `agy --log-file <tmp> usage --json` off-loop; updates `self._validation_required` | Returns projected quota dict or typed `NEON_GATE_CLOSED` / `VALIDATION_REQUIRED` / `QUOTA_UNREAD`. |
| *(Retired)* `events`, `tool_step`, `export_original`, `reinstate_neon` | Removed | — | — | Conversation/tool bodies read directly from disk by `scripts/adapters/agy_transcript.py`; Neon restore is file-only. |

## 5. Honest ledger: private state, scans, fallbacks and swallows in Neon host

| Mechanism | File & lines (`28dab6a91`) | What it actually does today |
|---|---|---|
| Host-private start gate in `meta` | `antigravity.py:86, 3848–3887, 3970–4047, 4386–4568`; `oc_seat_posture.py:491–506` | `host.sqlite3` `meta['lifecycle.neon_gate']` is a mutable start-admission store outside `engine.sqlite3`: initializes `closed` with `collector` decider, auto-closes with forged `collector` decider on login mismatch, gates `launch`/`fork`/`resume`/`load`/`quota_read`, and is read externally over `health` IPC by `oc_seat_posture.neon_gate_closed()` (swallowing exceptions to `None`). |
| In-memory session scan in `drain` + quota sidecars | `antigravity.py:4331–4384, 4569–4640` | `Runtime.drain` iterates only host in-memory `self.sessions.values()` (`:4638`), decides closes via `settled(neon_card)` + `may_close(operator)`, and calls `oc_usage_neon.save_for_drain` (`_save_outgoing_quota`); `neon_gate(open)` calls `oc_usage_neon.first_read_for_open` (`_record_open_quota`). |
| Private `subscriptions.json` & `/proc` quiet scans | `antigravity.py:140–237, 4113–4205`, `oc_neon_switch.py:144–169` | `login_account()` maps `id_token_email` through private `subscriptions.json`; `neon_quiet()` runs an off-process `/proc` scan enriched with `self.sessions` + `agy_sessions` (`owner IN ('owned','unknown')`). |
| Native text/regex compatibility fallbacks | `agy_delivery.py:149–185`, `agy_context.py:983–1010`, `agy_delivery_evidence.py:282` | `_banner_uri_fallback` matches agy 1.5.25 truncation banners and changed-argument notices by regex; `background_settlement` and `verify_native_delivery` retain `SYSTEM_MESSAGE` / `USER_REQUEST` text fallbacks when typed fields are absent. |
| Unpaged `Delivery.report` decode | `agy_delivery.py:1147` | Reads and JSON-decodes every `agy_delivery` row for an execution before projecting compact or full reports (runs on core loop for bound `context` and off-loop in `card_body`). |
| Exception catches & caller-side state reads | `host.py:5141`, `antigravity.py:4520, 4895, 5094, 5196, 5603, 5875, 6095`, `oc_agy.py:317–320, 353–355, 408–410, 438–440` | `Host.lifecycle_tick` swallows `observer_tick` exceptions into `observer.tick_error`; `antigravity.py` catches broad `Exception` in `backfill_tick`, `pre_tool` guard (`:5603`), `reconstruct`, and `card_publisher`; `oc_agy.py` still calls `background_seat_policy.check_record` reading host `state` and `labels`. |
