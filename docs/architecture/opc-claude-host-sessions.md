# Claude host sessions: identity, native state, close ownership and private state seams

**Beacon tag:** `opc-claude-host-sessions`.
**Related diagrams:** [host core, front door and health](opc-host-core.md) (`opc-host-core`),
[host store, tables and meta keys](opc-host-store.md) (`opc-host-store`),
[Claude seats](opc-claude-seats.md) (`opc-claude-seats`),
[seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`),
[Manager launch](opc-manager.md) (`opc-manager`),
[runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`).

**Drawn from:** committed `opencode-companion` baseline `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (source facts only, not an attestation of code loaded by resident processes). This page describes current code honestly — including dead collector code, the `workflowy_invocations` state machine, account selector files, flock probes, and external `/proc` kills — and proposes no new mechanism. Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

## 1. Conversation, process generation and close ownership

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
    Closers["Who ACTUALLY closes a Claude process at 28dab6a91:<br/>1. Engine Close → Host.close_session (automatic/final/operator/forced)<br/>2. Operator → Host.close_input (incl. force witness-terminate)<br/>3. Supervisor.consider_quota_close → settle_for_restart(allow_stop=False) + close_input<br/>4. Guarded restart.py → settle_for_restart + close_input<br/>5. External oc_unbog.stop_idle → raw os.kill(pid, 15) after /proc scan<br/>(Host Collector has NO tick(); collect_session is UNCALLED dead code)"]
    Actuator["NativeSession.close_input → writer end_session / EOF<br/>→ close_task.run (30 s wait, SIGTERM, 10 s, SIGKILL, 10 s, close_stuck)"]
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

## 2. What the host knows, and from which level

| Held fact or public state | Producer, store and authority at `28dab6a91` |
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

## 3. Process release, close ownership and Collection (actual vs retired)

- **Settlement clock & holds (`NativeSession.update`, `settlement.settlement_blockers`):** `NativeSession` maintains monotonic `settled_since` only while native idle, known empty tasks, no standing holds (`Host.hold` / `Host.release` for `tenure`, `base`, `stays` stored on `sessions.record`), and no active blockers. `adoption.build` restores a same-boot monotonic span from direct control tables (`stream_ends`, `stdin_closed_generation`, `pending_native_requests_json`, `workflowy_invocations`) with **no event-history replay**.
- **Engine owns automatic close policy; host `Collector` does NOT reap:** at `28dab6a91`, `collector.Collector` (`collector.py:223–312`) is **read-only telemetry** (`health()`, `memory_snapshot_inputs()`, `check_automatic()`, no-op `note()`). `Host.lifecycle_tick` (`host.py:5110–5149`) never calls `Collector.tick()` or `collection.collect_session` (`collection.py:110` is **uncalled dead code**). External engine `Close` calls `Host.close_session` (`host.py:5359`, routing through `close_task.admit` -> `close_task.preflight`/`preempt` -> `close_task.run`) and `Host.seed_readback` (`host.py:5417`, one-shot `initialize` + `observe_readback` when the sole blocker is `background_level_unknown`).
- **Launch envelope & `rules.collection_refusal` (`catalog/rules.py:235`):** version-independent admission returning typed `{code, text}` or `None` (`unknown_profile_keys`/`unknown_env_names` no longer refuse; `unknown_subtype` is re-judged against `config/native_surface.toml`; idle-proof checks still refuse). Called by `card_writer.claude_card` / `may_close` when evaluating close eligibility.
- **Close actuator (`close_task.run`):** shared by Claude and Neon. Writes native `end_session` (channels) or stdin EOF (pipes), then waits 30 s, witness-checked SIGTERM, 10 s, witness-checked SIGKILL, 10 s, else marks `close_stuck`. On host restart after `stdin_closed_generation` is journaled, `Host.serve` (`host.py:6431–6439`) re-enters `close_task.start`; if only `input_close_authorized` was written without actual EOF, adoption resets `close` to `none` (`close_not_written`).
- **Quota-halt close (`supervision.py:745–779`):** `Supervisor.tick` checks every live session every 5 s; on a `quota_halt` session held only by `UNKNOWN_LEVEL`, `close_halted` calls `collection.settle_for_restart(allow_stop=False)` and then `session.close_input(reason='quota_halt')`.
- **Warm adoption (`adoption.takeover` / `build` / `catch_up`):** reattaches live channels processes at committed `stream_ends` offsets (`channels.attach` checks fd 0/1/2), holds Send until suffix read + permission replies + readback finish, never replays user input. Pipe processes cannot reattach and remain `ownership_unknown`.

## 4. Honest ledger: private state machines, account files, scans and bypasses

| Mechanism | File & lines (`28dab6a91`) | What it actually does today |
|---|---|---|
| `workflowy_invocations` adoption & recovery state machine | `workflowy.py:215–312`, `host.py:2173–2245`, `store.py:587–619`, `adoption.py:198` | Not merely a display: matches tool calls by `(agent_id, tool_name, input_raw)` signature across reissues, adopts unresolved lineages, splices `_nexus` invocation/intent fields into tool inputs, persists decisions/outcomes in `workflowy_invocations`, and denies permissions (`upstream_outcome_unknown`) when recovery cannot verify the upstream call. |
| Account selector file & locks | `accounts.py:49–119, 280–387, 458–494, 578–595, 732–766`, `host.py:4244–4396` | Stores active Claude login in private `~/.local/state/opencode-companion/claude-account.json` under private flocks (`account-selector.lock`, `account-transition.lock`); `observe_login` constructs revision hashes from `.credentials.json` / `.claude.json` mtime/inode; `known_login_expiry` opens `host.sqlite3?mode=ro` directly to read `meta` (`login-expiry:*`) and `recoveries` (swallowing SQLite/OS errors to `None`); `login_health` uses a 3-day `SIGN_IN_WINDOW` and `LOGIN_LEAD`. |
| `Host.account_status` unsettled card scan | `host.py:4215–4236` | Queries `cards` where `settled=0 AND phase!='tombstone'` plus `self.sessions`, then checks raw `witness(record.get('pid'))` for every non-resident row to report `running_accounts`. |
| `Supervisor` automatic recovery & notice loops | `supervision.py:432–620, 780–1062` | `Supervisor.tick` runs every 1 s over `host.sessions.values()` and `agenda.due()`: runs `quota_wake.tick`, `conductor_notices.tick`, `login_warnings.tick` (popup/Manager warnings on live state root), `observe_silence`, `consider_quota_close`, and `consider_recovery` (`proved_loss` writes `meta['login-expiry:*']`, `escalations`, and `recoveries`; `Host.expiry_peer` picks a peer from Catalog `quota` cards; Managers are never auto-continued, non-Managers are). |
| External `/proc` kill & polling in `oc_unbog.py` | `scripts/oc_unbog.py:147–360` | `show` (`_claude_open_sessions_route` in `transcription-pane/server.py:4920`) pages host `list`; `stop_idle` (`:262–324`) checks local `IDLE_PROOF` fields, inspects `/proc/<pid>/cmdline` and `descendants(pid)`, sends raw `os.kill(pid, 15)` bypassing the host, and polls 60 s for `owner == 'gone'`; `watch` (`:327–341`) polls `list_all(live=True)` every 3 s for 180 s; honours ambient `OC_CLAUDE_HOST_SOCKET`. |
| Uncalled / leftover collector symbols | `collection.py:110`, `collector.py:22, 237, 253`, `store.py:775–785`, `host.py:5939–5946` | `collection.collect_session` has zero production callers; `Collector.note` is a no-op; `meta['lifecycle.collector_epoch']` has a reader (`collector.py:237`) and zero writers; `Store.claim_envelope_unreviewed` (`meta['lifecycle.envelope_unreviewed_raised']`) has no live collector caller; `health` still advertises `'card-change and deadline collector over Claude and Neon'`. |
| Scaling boundaries | `host.py`, `channels.py`, `catalog/cards.py` | Resident `NativeSession` objects, open channels, locks, pidfds and 1 s `Supervisor.tick` work scale with live sessions. `Host.walk_at_start` skips trusted settled cards using `catalog_meta.start_settled_stamp` unless rules/derivation changed (`Cards.step` restages in background). Missing host replies are unknown, never a negative liveness proof. |
