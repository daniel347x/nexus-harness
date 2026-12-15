# Claude host sessions: identity, native state, close ownership and private state seams

**Beacon tag:** `opc-claude-host-sessions`.
**Related diagrams:** [host core, front door and health](opc-host-core.md) (`opc-host-core`),
[host store, tables and meta keys](opc-host-store.md) (`opc-host-store`),
[Claude seats](opc-claude-seats.md) (`opc-claude-seats`),
[seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`),
[data map](opc-data-map.md) (`opc-data-map`, `opc-room-api`: core `engine.state.sessions` close/stop/carry and `Room` readers),
[Program Core](opc-program-core.md) (`opc-program-core`, `opc-room-api`),
[Manager launch](opc-manager.md) (`opc-manager`),
[runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`).

**Committed source identities (never mixed):**
- **Staging Before (`d2/part2` `6faeb5fc4c69891d85d6eaa115f0852c9766d44d`, tree `00f586742e12c329da53db7191d108b72cd18013`):** Unit 3 3a (`edbe735ed`) replaced `close_task.py` and `census.py` with the pidfd + `cgroup.kill` generation stop actuator (`Host.stop_session` → `close_task.stop_generation`, `census.{by_binding,reap_defunct,scope_emptied}`) and injected `CC_CONTEXT_GENERATION` in `Host.launch` (`host.py:4652`). Drawn in **§0** below. Unbuilt After (`CH-CUT`, `job:oc-seat-cutoff`, `Host.dispatch('stop_session')`) is **not** present at `6faeb5fc4`.
- **Production Before (`origin/main` `2e344e4ea961fde37764cc54e2d5cafd426c46a8`, tree `c6eb9bb15657e89505a3ffd689638ef7a72792d5`):** running production Claude host sessions (`close_task.run` / EOF / release checklist; `Host.stop_session` and `stop_generation` do not exist on `origin/main`). Drawn in **§§1–4** below (between `28dab6a91` and `2e344e4ea`, `host.py` added storage-failure preservation until release commits and lock-contention channel resilience without changing close ownership).

These are committed source facts only, not an attestation of code loaded by resident processes. Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

## 0. Built stop actuator on `d2/part2` (`6faeb5fc4`): `Host.stop_session` → `close_task.stop_generation`

At `d2/part2` `6faeb5fc4`, `close_task.py` (`STOP_GRACE_S = 10.0`, `KILL_GRACE_S = 10.0`) and `census.py` hold the built I-8 / U3-P7 generation stop actuator and pure OS `/proc` + cgroup v2 helpers. `Host.stop_session` (`host.py:5394–5416`) delegates strictly to `close_task.stop_generation` (`close_task.py:261–551`) for both admitted callers: `reason='close'` (permanent close; error codes `process_not_known` / `close_stuck`) and `reason='replace'` (live-generation replacement; error codes `frontend_not_known` / `old_generation_stop_stuck`). Neither writes `host.sqlite3`, `close_requested_at`, or `drained_generation`; neither stores `close_stuck`, calls bare `os.kill`, or uses sleep polling.

```mermaid
flowchart TD
    Entry["Host.stop_session (host.py:5394)<br/>Python async method (not yet wired in Host.dispatch IPC at 6faeb5fc4)<br/>delegates strictly to close_task.stop_generation(reason='close'|'replace')"]
    Boot["Step 0 · Boot-id check (close_task.py:303)<br/>effective_boot_id vs /proc/sys/kernel/random/boot_id<br/>unreadable → not_known · mismatch → already_absent"]
    Wit["Step 1 · Frontend witness (close_task.py:317)<br/>open_verified_pidfd(pid, pid_start, boot_id)<br/>os.pidfd_open(pid) + re-verify boot_id &amp; /proc/&lt;pid&gt;/stat (not Z/X) while holding fd"]
    Branch{"run_scope is not None?"}

    Scoped["Step 2a · Scoped population stop (Neon / declared run_scope)<br/>census.scope_emptied(run_scope, recorded_boot_id) reads cgroup.events<br/>frontend gone &amp; emptied → already_absent"]
    ScTerm["If frontend alive: pidfd_send_signal(SIGTERM)<br/>+ off-loop _await_pidfds(10 s via loop.add_reader)<br/>recheck scope_emptied → orphans_ended if gone &amp; emptied"]
    ScKill["Escalate: write '1' to &lt;scope&gt;/cgroup.kill<br/>+ pidfd_send_signal(SIGKILL) if frontend alive<br/>+ off-loop _await_scope_emptied (epoll EPOLLPRI|EPOLLERR, 10 s) &amp; _await_pidfds(10 s)"]

    Unscoped["Step 2b · Claude identity-carrying population stop (run_scope=None)<br/>asyncio.to_thread(census.by_binding, session_id, generation)<br/>own-UID /proc scan for exact CC_CONTEXT_EXECUTION_ID + CC_CONTEXT_GENERATION<br/>(injected by Host.launch host.py:4652); unreadable entries → unknown_proc_entries"]
    UnOpen["open_verified_pidfd for each matched process<br/>none open → not_known (proc_entries_unreadable) if unknown else already_absent"]
    UnSig["pidfd_send_signal(SIGTERM) all open fds + off-loop _await_pidfds(10 s)<br/>remaining → pidfd_send_signal(SIGKILL) + _await_pidfds(10 s)<br/>rescan census.by_binding"]

    Res["Synchronous 7-key result (zero host.sqlite3 / close_requested_at writes)<br/>{status: already_absent | orphans_ended | close_stuck | not_known,<br/>code, reason, pids, scope, detail, unknown_proc_entries}"]
    Reap["Sibling helper · census.reap_defunct (census.py:172)<br/>immediate os.waitpid(pid, WNOHANG) on own zombie children (state Z, ppid=host_pid)<br/>zero age timer, zero /proc.iterdir swallows"]

    Entry --> Boot --> Wit --> Branch
    Branch -->|"yes (scoped)"| Scoped --> ScTerm --> ScKill --> Res
    Branch -->|"no (Claude)"| Unscoped --> UnOpen --> UnSig --> Res
    Res -.->|"unrelated to close_task; pure OS reap"| Reap
```

| Staging surface at `d2/part2` `6faeb5fc4` | Status at `6faeb5fc4` | Notes vs. `origin/main` `2e344e4ea` and unbuilt After |
|---|---|---|
| `Host.stop_session` (`host.py:5394`), `close_task.stop_generation` (`:261`), `open_verified_pidfd` (`:32`), `_await_pidfds` (`:103`), `_await_scope_emptied` (`:137`) | **Built on `d2/part2` `6faeb5fc4`** | Absent on `origin/main` `2e344e4ea`. Zero `host.sqlite3` writes; never stores `close_stuck`. |
| `census.by_binding` (`:67`), `census.reap_defunct` (`:172`), `census.scope_emptied` (`:214`), `Host.launch` `CC_CONTEXT_GENERATION` (`host.py:4652`) | **Built on `d2/part2` `6faeb5fc4`** | Replaced pre-3a `census.py` and added generation env binding for Claude population stop. |
| `Host.dispatch` IPC route for `'stop_session'` (`host.py:5949–6330`) | **Not wired yet at `6faeb5fc4`** | `'implemented'` and `dispatch` still list `'close_session'` / `'close_input'`, not `'stop_session'`. |
| CH-CUT / `job:oc-seat-cutoff` / `seat_cutoff_close` | **Unbuilt After (excluded from Before)** | Zero production callers invoke `Host.stop_session` at `6faeb5fc4`; core close rules live in [opc-data-map.md](opc-data-map.md). |
| Legacy close/release callers in `host.py` (`NativeSession.{close_input,writer,exited}`, `Host.{reconstruct,lifecycle_tick,release_ended,close_session,_start_claude_witness_close,serve}`, `dispatch('close_input')`), `adoption.py:start`, `antigravity.py` (`Native` exits, `Runtime.{close,drain,reconstruct}`) | **Unported / inactive on `d2/part2` `6faeb5fc4`** | Still import removed pre-3a `close_task.{start,admit,terminal,validate_request,receipt,preflight,preempt,effect_started,begin_release,census_once,reconstruct_releases,release_tick,served,_save,_alive,retire_collection_items,_clear_neon_own_turn}`; those helpers remain live on `origin/main` `2e344e4ea` (§§1–4). |

---

## 1. Conversation, process generation and close ownership (Production Before · `origin/main` `2e344e4ea`)

```mermaid
flowchart TD
    Start["scripts/oc_claude.py:start<br/>allocate UUID; seat-start.lock; quota_guard;<br/>admit_account → Host.bind_account (in-memory ticket)"]
    Launch["Host.launch (under launch_lock)<br/>owner.lock (&lt;sid&gt;/owner.lock), generation journal;<br/>retires prior ended stdout only after auth_witness"]
    Snapshot["launch.build_launch<br/>prompt_composer snapshots, MCP/context binding,<br/>service_env.child_environment + chosen login"]
    Spawn["channels.spawn (FIFO+files) or pipe fallback<br/>one native claude -p process"]
    Init["Correlated initialize + controls.ensure_workflowy_ready<br/>persist_generation_auth → sessions.prior_generations_json"]
    Send["NativeSession.send → sole FIFO writer<br/>Store.admit_receipt (meta.receipt_seq) before stdin enqueue;<br/>group durability barrier"]
    Native["Native stdout frames<br/>session_state_changed, init, result, task levels,<br/>rate_limit_event, control_request"]
    Project["NativeSession.project + NativeSession.update<br/>direct control tables (NO events/rows table!);<br/>workflowy_invocations state machine; Catalog cards hook"]
    Settled["Monotonic settled_since clock on NativeSession<br/>cleared by activity, blockers, or standing holds"]
    Closers["Who ACTUALLY closes a Claude process on origin/main (2e344e4ea):<br/>1. Engine Close → Host.close_session (automatic/final/operator/forced)<br/>2. Operator → Host.close_input (incl. force witness-terminate)<br/>3. Supervisor.consider_quota_close → settle_for_restart(allow_stop=False) + close_input<br/>4. Guarded restart.py → settle_for_restart + close_input<br/>5. External oc_unbog.stop_idle → raw os.kill(pid, 15) after /proc scan<br/>(Host Collector has NO tick(); collect_session is UNCALLED dead code;<br/>on d2/part2 6faeb5fc4 see §0 Host.stop_session → close_task.stop_generation)"]
    Actuator["Production Before (2e344e4ea): NativeSession.close_input → writer end_session / EOF<br/>→ close_task.run (30 s wait, SIGTERM, 10 s, SIGKILL, 10 s, close_stuck)<br/>(replaced on d2/part2 6faeb5fc4 by §0 stop_generation)"]
    Exit["NativeSession.exited → close_task.terminal<br/>binding census off-loop, drains, persist_generation_auth,<br/>retire_generation_stdout, Store.retire_generation, release_ended"]
    Retain["Owner gone; resident object released<br/>sessions record, operating tables, raw files &amp; JSONL kept"]
    Resume["Host.resume_snapshot (seats) or Host.reconnect (Manager-only)<br/>same UUID &amp; snapshots; next generation"]
    Forget["History-authorized Host.forget → Host.run_forgets<br/>tombstone, 8 FORGET_TABLES + observations, remove_forget_files<br/>(Host.reinstate can lift Claude tombstone)"]

    Start --> Launch --> Snapshot --> Spawn --> Init
    Init --> Send --> Native --> Project --> Settled
    Settled --> Closers --> Actuator --> Exit --> Retain
    Spawn -->|"Crash or ordinary exit"| Exit
    Retain -->|"Next deliberate Send/resume"| Resume --> Launch
    Retain -->|"Separate History trim"| Forget
```

`cc-<UUID>` identifies the host conversation; `native_uuid` is Claude Code's conversation UUID; `generation` identifies a host process incarnation, not a transcript revision. Forks allocate a new UUID via `--resume BASE --fork-session --session-id NEW` (`Host.fork_base`, `launch.build_launch`). The native child inherits `<sid>/owner.lock`; a PID witness records `(pid, start_ticks, boot_id)` (`host.witness`).

Fresh prompts compose through `prompt_composer.compose` over `config/prompt_slots.toml` and `agents/prompts/**` (`manager.compose_manager_prompt`, `seat_prompt.*`, `quick_agent.manager_quick_definition`). Resumes retain primary snapshots while migrating the Workflowy URL and context-tool script path in `mcp.json` to the running host's tree; Manager resumes regenerate `agents.json`.


**What a fork, a resume and a reconnect carry (`docs/architecture/opc-agents-prompts.md` §4):** `Host.launch(fork_from=BASE)` uses the base's `prompt.md` as the fork's system prompt (omitted, the base's is used; given, it must equal it, else refused) and, for a fork of a Manager and that fork's resumes, the base's `agents.json` byte-identically. `Host.launch(resume=True)` refuses a text whose hash differs from the stored `prompt_sha256`, and `Host.resume_snapshot` reads the old `prompt.md` back. `Host.reconnect` (Manager only) keeps a live process as it is and replaces a proved-gone owner through `resume_snapshot`; warm adoption (`adoption.takeover` / `build`) sends nothing. None of these reads a newly composed text: only a fresh launch does.

## 2. What the host knows, and from which level (Production Before · `origin/main` `2e344e4ea`)

| Held fact or public state | Producer, store and authority (`origin/main` `2e344e4ea`) |
|---|---|
| `launching`, `initializing`, `ready`, `launch_blocked` | Host orchestration states in `sessions.record` (`Host.launch`, `NativeSession.project`, `controls.ensure_workflowy_ready`). Not native turn states. |
| `native_session_state` | Claude Code `session_state_changed` push (`idle`, `running`, `requires_action`) or correlated `initialize` readback (`NativeSession.project`). |
| `primary_turn_open` | Derived from primary `system/init` opening and primary `result` closing; child-scoped frames do not close the primary turn. |
| Queued, acknowledged, delivered input | `Store.admit_receipt` allocates monotonic `meta.receipt_seq` and writes `receipts` (`queued=1`, `accepted_seq`, `body_sha256`, `submitted=NULL` when equal to `original`) before stdin enqueue. `NativeSession.project` updates `command_lifecycle`, replay echo and primary `result` reconciliation (`Host.reconcile_pending_inputs`) without an `events` journal. |
| Background tasks & exact tool inputs | Native `task_started`/`task_updated`/`task_progress`/`task_notification` and `background_tasks_changed` levels; exact Bash/background tool inputs (<= 64 KiB) live in `background_task_inputs` (wiped at generation exit; served read-only by `Host.background_task_input`). |
| Busy / waiting / done / attention / `card/1` | Derived host/caller projections: `catalog/rules.py` (`is_busy`, `is_waiting`, `card_of`) and `card_writer.claude_card` -> `session_card.phase`, stored in `cards` by `Cards.record_hook` and read via `seat_turn` / `oc_claude._read_turn`. |
| `exited_draining` vs `exited` (`owner='gone'`) | `NativeSession.exited` awaits PID exit, runs `census.by_binding` off-loop, settles stdout/stderr drains, persists `auth_witness`, wipes active generation tables (`Store.retire_generation`), closes `owner.lock` and starts the idempotent `Host.release_ended` checklist (`close_task.release_tick`; 5 min outstanding -> `release_stuck`). Reconstruction proves absence only when recorded witness is absent AND `owner.lock` is free (`settlement.owner_proved_gone`). |
| `ownership_unknown` (`owner='unknown'`) | Live/unknown process or held lock with no adoptable channels writer (including legacy pipe generations across restart). Never treated as idle or gone; `Host.recheck_orphans` re-checks every 60 s (`adoption.takeover`). |
| Archived / forgotten tombstone | `Host.forget` admits proved-gone Claude sessions (`archived`, `forget_pending=True`), then `Host.run_forgets` deletes the 8 `FORGET_TABLES` (`receipts`, `controls`, `recoveries`, `results`, `stream_ends`, `workflowy_invocations`, `background_task_inputs`, `escalations`) + `observations` by owner (`observations_by_owner`) and removes run dir, native JSONL and subagent dir (`remove_forget_files`). **No `working_store` table or row Projector exists.** `Host.reinstate` lifts a completed Claude tombstone and re-seeds `stream_ends`. |
| Silence (`observe_silence`) | Time since stdout/stderr activity in `Supervisor.tick`; observation only, never proves idle or triggers automatic continuation. |

## 3. Process release, close ownership and Collection (Production Before · `origin/main` `2e344e4ea`)

- **Settlement clock & holds (`NativeSession.update`, `settlement.settlement_blockers`):** `NativeSession` maintains monotonic `settled_since` only while native idle, known empty tasks, no standing holds (`Host.hold` / `Host.release` for `tenure`, `base`, `stays` stored on `sessions.record`), and no active blockers. `adoption.build` restores a same-boot monotonic span from direct control tables (`stream_ends`, `stdin_closed_generation`, `pending_native_requests_json`, `workflowy_invocations`) with **no event-history replay**.
- **Engine owns automatic close policy; host `Collector` does NOT reap:** on `origin/main` `2e344e4ea`, `collector.Collector` (`collector.py:223–312`) is **read-only telemetry** (`health()`, `memory_snapshot_inputs()`, `check_automatic()`, no-op `note()`). `Host.lifecycle_tick` never calls `Collector.tick()` or `collection.collect_session` (`collection.py` is **uncalled dead code**). External engine `Close` calls `Host.close_session` (routing through `close_task.admit` -> `close_task.preflight`/`preempt` -> `close_task.run`) and `Host.seed_readback` (one-shot `initialize` + `observe_readback` when the sole blocker is `background_level_unknown`). On `d2/part2` `6faeb5fc4`, `close_task.py` holds only `stop_generation` (§0) and these legacy `close_task.*` calls are unported/inactive.
- **Launch envelope & `rules.collection_refusal` (`catalog/rules.py:235`):** version-independent admission returning typed `{code, text}` or `None` (`unknown_profile_keys`/`unknown_env_names` no longer refuse; `unknown_subtype` is re-judged against `config/native_surface.toml`; idle-proof checks still refuse). Called by `card_writer.claude_card` / `may_close` when evaluating close eligibility.
- **Production close actuator (`close_task.run` on `origin/main` `2e344e4ea`; replaced by §0 `stop_generation` on `d2/part2` `6faeb5fc4`):** shared by Claude and Neon on `origin/main`. Writes native `end_session` (channels) or stdin EOF (pipes), then waits 30 s, witness-checked SIGTERM, 10 s, witness-checked SIGKILL, 10 s, else marks `close_stuck`. On host restart after `stdin_closed_generation` is journaled, `Host.serve` re-enters `close_task.start`; if only `input_close_authorized` was written without actual EOF, adoption resets `close` to `none` (`close_not_written`).
- **Quota-halt close (`supervision.py:745–779`):** `Supervisor.tick` checks every live session every 5 s; on a `quota_halt` session held only by `UNKNOWN_LEVEL`, `close_halted` calls `collection.settle_for_restart(allow_stop=False)` and then `session.close_input(reason='quota_halt')`.
- **Warm adoption (`adoption.takeover` / `build` / `catch_up`):** reattaches live channels processes at committed `stream_ends` offsets (`channels.attach` checks fd 0/1/2), holds Send until suffix read + permission replies + readback finish, never replays user input. Pipe processes cannot reattach and remain `ownership_unknown`.

## 4. Honest ledger: private state machines, account files, scans and bypasses (Production Before · `origin/main` `2e344e4ea`)

| Mechanism | File & lines (`origin/main` `2e344e4ea`) | What it actually does |
|---|---|---|
| `workflowy_invocations` adoption & recovery state machine | `workflowy.py:215–312`, `host.py:2173–2245`, `store.py:587–619`, `adoption.py:198` | Not merely a display: matches tool calls by `(agent_id, tool_name, input_raw)` signature across reissues, adopts unresolved lineages, splices `_nexus` invocation/intent fields into tool inputs, persists decisions/outcomes in `workflowy_invocations`, and denies permissions (`upstream_outcome_unknown`) when recovery cannot verify the upstream call. |
| Account selector file & locks | `accounts.py:49–119, 280–387, 458–494, 578–595, 732–766`, `host.py:4244–4396` | Stores active Claude login in private `~/.local/state/opencode-companion/claude-account.json` under private flocks (`account-selector.lock`, `account-transition.lock`); `observe_login` constructs revision hashes from `.credentials.json` / `.claude.json` mtime/inode; `known_login_expiry` opens `host.sqlite3?mode=ro` directly to read `meta` (`login-expiry:*`) and `recoveries` (swallowing SQLite/OS errors to `None`); `login_health` uses a 3-day `SIGN_IN_WINDOW` and `LOGIN_LEAD`. |
| `Host.account_status` unsettled card scan | `host.py:4215–4236` | Queries `cards` where `settled=0 AND phase!='tombstone'` plus `self.sessions`, then checks raw `witness(record.get('pid'))` for every non-resident row to report `running_accounts`. |
| `Supervisor` automatic recovery & notice loops | `supervision.py:432–620, 780–1062` | `Supervisor.tick` runs every 1 s over `host.sessions.values()` and `agenda.due()`: runs `quota_wake.tick`, `conductor_notices.tick`, `login_warnings.tick` (popup/Manager warnings on live state root), `observe_silence`, `consider_quota_close`, and `consider_recovery` (`proved_loss` writes `meta['login-expiry:*']`, `escalations`, and `recoveries`; `Host.expiry_peer` picks a peer from Catalog `quota` cards; Managers are never auto-continued, non-Managers are). |
| External `/proc` kill & polling in `oc_unbog.py` | `scripts/oc_unbog.py:147–360` | `show` (`_claude_open_sessions_route` in `transcription-pane/server.py:4920`) pages host `list`; `stop_idle` (`:262–324`) checks local `IDLE_PROOF` fields, inspects `/proc/<pid>/cmdline` and `descendants(pid)`, sends raw `os.kill(pid, 15)` bypassing the host, and polls 60 s for `owner == 'gone'`; `watch` (`:327–341`) polls `list_all(live=True)` every 3 s for 180 s; honours ambient `OC_CLAUDE_HOST_SOCKET`. |
| Uncalled / leftover collector symbols | `collection.py:110`, `collector.py:22, 237, 253`, `store.py:775–785`, `host.py:5939–5946` | `collection.collect_session` has zero production callers; `Collector.note` is a no-op; `meta['lifecycle.collector_epoch']` has a reader (`collector.py:237`) and zero writers; `Store.claim_envelope_unreviewed` (`meta['lifecycle.envelope_unreviewed_raised']`) has no live collector caller; `health` still advertises `'card-change and deadline collector over Claude and Neon'`. |
| Scaling boundaries | `host.py`, `channels.py`, `catalog/cards.py` | Resident `NativeSession` objects, open channels, locks, pidfds and 1 s `Supervisor.tick` work scale with live sessions. `Host.walk_at_start` skips trusted settled cards using `catalog_meta.start_settled_stamp` unless rules/derivation changed (`Cards.step` restages in background). Missing host replies are unknown, never a negative liveness proof. |
