# Persistent Claude host — transport, supervision and native controls

This is the single local OS-process supervisor for the **official Linux Claude Code CLI**
(`/home/daniel347x/.local/bin/claude`) and the **official Linux Antigravity (Neon) CLI**
(`/home/daniel347x/.local/bin/agy`) on Destination 2. It is not an inference proxy, terminal
driver, pane server, shadow state store, or replacement OpenCode client. Each engine handles
subscription login, inference, native tools, retries, and transcripts.

The host owns **process supervision and framed local IPC only**:
- All durable session, message, login-selection, warm-base, and Neon-gate state lives strictly in
  `engine.sqlite3`, written through `engine.state.sessions.*`, `claude_headless.accounts`,
  `engine.neon_gate.store`, and `Mail.send`, and read by every caller strictly through
  `oc.sh room` (`Room`).
- `host.sqlite3` is a minimal inline WAL store (`PRAGMA synchronous=FULL`) holding **strictly
  two restart-lifecycle tables**: `restart_operations` and `restart_drained_streams`. All legacy
  shadow session, receipt, card, control, escalation, recovery, observation, agenda, Catalog,
  reader-process, group-sync, and row-projection machinery is deleted.
- The host adds **no execution, control, or initialize deadlines** and runs **no generic
  automatic continuation** or in-host recovery loop (explicit session recovery belongs to
  `SO_PEERPIDFD`-attested `job:oc-session-recover` via `resume(recovery=True)`).
- Every Claude and Neon generation uses **kernel-held FIFO/file channels (`channels: 1`,
  FIFO-only, zero pipe fallback)** with zero-buffered stdin.

---

## Choose the operation

| What changed or what you need | What to do |
|---|---|
| Host Python code | `bash scripts/oc.sh claude_restart` (synchronous warm restart; adopts live channel generations, answers from the ready pipe, no quiet window or Manager end-turn wait). |
| Everyday-close active Claude/Neon sessions whose `sessions.owes_work` is false | `bash scripts/oc.sh claude_restart --close-covered` (reads `Room.active_sessions`, so idle-parked seats are never touched; closes through the everyday-close door `oc_seat.park_session`; never restarts the host). |
| Reclaim `host.sqlite3` space offline | `bash scripts/oc.sh claude_restart --compact-store [--warm] [--host-already-stopped]`. |
| Inspect restart history | `bash scripts/oc.sh claude_restart --status <ID>` or `--operations [--all] [--json]`. |
| Select another Claude Max login for new work | `bash scripts/oc.sh claude_accounts use <LABEL> [--expected-version N] [--json]` (routes strictly through live host `use_account`; immediate, no host restart). |
| Switch Claude account with a host restart | `bash scripts/oc.sh claude_restart --account <LABEL> [--expected-active <LABEL>]` (**pending final changed-dependency check**: `account-switch [ap:UC8EUD]`, `@4d9d23713`). |
| [Agent command memory cap](command-memory-cap.md) | Install once and warm-restart the host. Only new Claude processes pick up the `engine-room-tools.slice` shell adapter; warm adoption keeps existing environments. Neon uses session-level transient scopes under `engine-room.slice` (no per-command Neon tool wrapper, per `[ap:CDRNX9]`). |
| Claude Code or Antigravity binary update | No host restart. Future processes use the installed binary (`/home/daniel347x/.local/bin/claude` or `/home/daniel347x/.local/bin/agy`). Existing processes keep theirs. |
| Prompt, settings, role, or MCP launch snapshot | Start a fresh conversation/generation. Warm adoption and same-UUID resume preserve stored birth snapshots (`prompt.md`, `settings.json`, `mcp.json`, `launch.json`). |
| Replace a live deaf or hung generation | `bash scripts/oc.sh seat resume <SESSION> --replace-live` uses the existing authorized stop, drain and next-generation door; omitting the flag still refuses a live frontend. |

Every host start attempts adoption automatically from `engine.sqlite3`, `host.sqlite3`'s
`restart_drained_streams`, and I-9 OS `/proc` reads. OpenCode is separate: see
[OpenCode server lifecycle](server-lifecycle.md) for stop-gated OpenCode restarts
(`restart_oc_server.sh --after-stop --key KEY`) and warm payload-proxy reloads; none of those
replaces the Claude host.

---

## Start, transport and adoption

### Start explicitly, independently of the pane

From WSL (stdlib Python only via `scripts/claude_host.sh` → `scripts/claude_host.py`):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
printf '{}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call health
```

- **`start`**: runs a plain synchronous `kind='start'` operation through
  `claude_headless.restart.start_host` under `<state_root>/restart.lock`, records the operation
  in `host.sqlite3` (`planned` → `starting_new` → `completed` | `failed_uncertain`), starts
  `oc-claude-host@<operation_id>.service` through synchronous `sudo -n systemctl start`, and
  exits `0` only once `phase == "completed"`. The template passes `--operation-id %i serve`,
  without a ready pipe or `--env-built`; readiness is the instance's READY=1 notification.
- **`serve`**: foreground service entry. Re-execs once through
  `service_env.service_environment("claude-host")`, ignores `SIGPIPE`, acquires exclusive
  non-blocking `flock` on `<state_root>/host.lock` (`owner_lock`), opens inline `host.sqlite3`
  and `engine.sqlite3`, runs one-time `transfer_at_c7` if legacy tables remain, attaches the
  Antigravity `Runtime` and `metrics`, runs `adoption.adopt_all`, starts adopted session I/O,
  binds `/tmp/opencode/cc-<uid>/host.sock` (`0600` in a `0700` parent), sends READY=1 through
  `NOTIFY_SOCKET` retained by the environment exec (the optional ready pipe is test-only), and runs
  `channels.tail_tick` until SIGTERM drain completes.
- **`call METHOD [--file PATH]`**: forwards one JSON object (from `--file` or stdin) strictly
  for methods in `claude_host.py`'s `ALLOWED_CALL_METHODS` allowlist (`health`, `interrupt`,
  `interrupt_all`, `apply_effort`, `apply_flag_settings`, `get_settings`, `get_context_usage`,
  `use_account`, `account_status`, `neon_gate`, `drain`, `quota_read`; plus `antigravity`
  strictly for `ALLOWED_NEON_CALL_OPERATIONS`: `neon_gate`, `drain`, `quota_read`). Every direct
  session verb (`launch`, `resume`, `send`, `close_session`, retired `state`, and Neon
  `launch`/`fork`/`resume`/`load`/`send`/`close`) is refused by name with `direct_route_refused`.
- **Published source prelude & environment hygiene**: `claude_host.sh` and `claude_restart.sh`
  source `_published_source_prelude.sh` (or `source_entry.sh`), and `claude_restart.sh` runs
  `service_env.py --check --service claude-host` before any restarting invocation.
  `host_start.clean_host_env` strips caller runtime session/binding variables via
  `service_env.child_environment`.

Defaults and storage layout:

* **IPC socket:** `/tmp/opencode/cc-<unix-uid>/host.sock` (`0700` parent, `0600` socket;
  same-UID peer check via `SO_PEERCRED`).
* **Host state root:** `~/.local/state/opencode-companion/claude-headless/` (`0700`), holding
  `host.lock`, `restart.lock`, and `host.sqlite3` (`0600`, inline WAL, `PRAGMA synchronous=FULL`,
  holding strictly `restart_operations` and `restart_drained_streams`).
* **Per-session birth snapshot (`sessions.run_dir`):** private immutable-per-session `prompt.md`,
  `settings.json`, `mcp.json`, and secret-safe `launch.json` directly under the session root
  (for Neon, `system-prompt.txt` plus workspace/hook files), with per-generation subdirectories
  `g000001/`, `g000002/`, … holding `stdin.fifo`, `stdout.bin`, and `stderr.bin`.
* **One state store:** `engine.sqlite3` holds all session lifecycle rows, process witnesses
  (`pid`, `pid_start`, `boot_id`), `read_offset`, `context_tokens`/`context_window`/`context_at`,
  confirmed model, `transcript_path`, `run_scope`, `drained_generation`, `messages`, `login_*`,
  `warm_bases`, and `neon_gate`.
* **Test overrides:** `--socket-path /short/private/host.sock --state-root /private/state` go
  **before** `start`, `serve`, or `call`. Never pass `cc-<uuid>` or `agy-<uuid>` to OpenCode's
  `ses_` resolver.

### Kernel-channel transport (FIFO-only)

`scripts/claude_headless/channels.py` implements protocol 1 (`channels: 1`) as **FIFO-only**
with **no pipe fallback**: if channel preparation fails before spawn, `SetupError` refuses by
name instead of falling back to pipes. (`scripts/claude_headless/stdio_probe.py` remains a
standalone credential-free binary transport probe, not a pipe-fallback gate in `Host`.)

* **Fds:** fd 0 is `stdin.fifo` (`0600`, opened `O_RDWR` by the child so host exit never delivers
  EOF; capacity raised toward 1 MiB `FIFO_BYTES`). Fds 1 and 2 are `stdout.bin` and `stderr.bin`
  opened `O_APPEND`. The run directory is fsynced before spawn.
* **Zero-buffered stdin:** `Input.connect` sets `set_write_buffer_limits(high=0, low=0)` so
  `drain()` returns only once every frame byte has left Python's buffer into the kernel pipe. A
  broken pipe mid-frame returns `stdin_ended_mid_frame`; the host never guesses a newline or
  replays bytes.
* **Output tailing:** one shared 50 ms `channels.tail_tick` (`TAIL_SECONDS = 0.05`) wakes
  resident readers with new bytes, read errors, or proved exit. `ShortFile` refuses if a channel
  file is shorter than its committed `read_offset` in `engine.sqlite3`.
* **OS liveness (I-9):** process state comes strictly from
  `engine.state.process.{read_process, capture_witness}` and `close_task.open_verified_pidfd`.
  An OS answer of `"not known"` (`ProcessNotKnownError`) is never collapsed into `"gone"`.
* **Clean SIGTERM drain (`Host.begin_shutdown` → `Host.drain_and_exit`):** while `stopping` is
  true, the listener keeps serving `health` and I-8 closes (`close_session` and
  `antigravity close`) and refuses every other verb with `host_exiting`. `drain_and_exit` drains
  in-flight FIFO writers, awaits all running Neon hook worker threads without time bound, closes
  the server socket, and — only if no writer remains unfinished — calls `restart_record.mark_drained`
  recording `old_host_drained = 1` and `restart_drained_streams` strictly for live streams whose
  input framing **this host knew** (`input_stream_known == True`). It then exits via
  `os._exit(0)`, sending no signal, interrupt, or close to any native child.

### Adoption at every host start and open-phase stdout retirement

`scripts/claude_headless/adoption.py` (`adopt_all` / `takeover` / `start`) runs at every
`Host.__init__` / `Host.serve`, strictly from `engine.sqlite3`, `host.sqlite3`, and I-9 `/proc`
reads (zero sleep or backoff loops):

1. `adopt_all` queries `engine.sqlite3` for generation-bearing undrained `claude` and
   `antigravity` rows (`generation IS NOT NULL` and
   `(drained_generation IS NULL OR drained_generation < generation)`, including stopped undrained
   rows).
2. Calls `restart_record.adopted_drained_streams(host.store, start_operation, host_witness)` to
   determine the allowed writable `(session_id, generation)` set.
3. Judges each row via `engine.state.process.read_process(pid, pid_start, boot_id)`:
    - **`alive`:** attaches to the live process (`channels.attach`). **`input_stream_known` is `True` ONLY when** this host's
     `--operation-id` row in `host.sqlite3` records `old_host_drained = 1` for this first
     successor on a warm, account, or warm-compact operation **and** names
     `(session_id, generation)` in `restart_drained_streams`. Every other adopted live generation
      sets `input_stream_known = False`, refuses every `send`, control, or `interrupt_all` with
      `input_stream_not_known`, continues tailing `stdout.bin` from `read_offset`, and is never
      listed in `restart_drained_streams` on any later clean exit.
      Writable generations enter startup `health.warm.adopted`; deaf ones enter
      `health.warm.input_not_known`. Live `health.input_not_known` lists resident live deaf
      generations and clears immediately on exit or replacement. The existing 60-second
      `oc-session-recover` pass replaces host-proved deaf generations only when owed work or
      due mail requires it, preserving standing seats without consuming X20 crash recovery.
   - **`gone`:** attaches with exit already known (`health.warm.ended`), drains `stdout.bin` and
     `stderr.bin` to EOF, committing durable frames under R32-1 and any uncommitted final end
     once at successful EOF, before committing `sessions.record_drained` monotonically.
   - **`not known`** (or missing witness with non-null spool): records `session_id` in
     `health.warm.uncertain` and touches nothing (no signal, no drain, no close).
4. `adoption.start(host)` (awaited by `Host.serve` before socket bind/readiness) starts queued
   adopted I/O, then reads `Room.running_sessions(engine='claude', live=False)` and
   `Room.running_sessions(engine='antigravity', live=False)` and delegates each recorded ID
   off-loop via `host.run_db` to `Host.truncate_superseded_stdout` so fully drained running rows
   omitted by `adopt_all` also reconcile any missed open-phase stdout retirement after a
   crash/restart.

**Host output lifetime split (running-phase rollover vs final F2 root removal, `[ap:88JSZE]` rev 3):**
- **Running-phase superseded stdout retirement (`Host.truncate_superseded_stdout`):** one shared
  internal host method for both Claude and Neon, called off-loop via `host.run_db` after lock-retry
  `record_drained` commits with `completed is True` in `NativeSession.exited` / `Native.exited`,
  after nonresident replacement drain commits in `Host.resume` / `Runtime._attach`, after successful
  successor `record_process` (`published and not stop_requested`) plus started I/O before optional
  init/ACP waits, and during `adoption.start`. It reads recorded `live_state == 'running'`,
  `generation` (`G`), `drained_generation` (`D`), `run_dir`, and `spool` strictly through `Room`,
  enumerates issued ordinals `1..min(G-1, D)` on canonical `run_dir/gNNNNNN/stdout.bin`, excludes
  any null or matching recorded replay `sessions.spool` (preserving the preceding spool across
  `next_generation` until successor `record_process` detaches it), opens only existing non-symlink
  regular files outside SQLite, rechecks Room in a short immediate `state` tx with zero DB writes,
  and performs `ftruncate(0)` + size check. Retirement errors log locally without altering
  launch/drain/adoption outcomes. Current/replay stdout, birth snapshots, `stderr.bin`, `stdin.fifo`,
  Neon generation `g<gen>/queue.json` & `g<gen>/retained/`, and native transcripts stay intact.
  *Tolerated:* older superseded stdout of a stopped session stays until it resumes or is purged;
  C7-carried direct-root `run_dir/stdout.bin` residue (D2-023) remains until final F2 removal.
- **Final root removal:** once `live_state == 'stopped'`, the host does not touch the root; F2
  (`scripts/history_trim.py`, [session-history.md](session-history.md)) remains the sole final
  owner of recorded run-root archiving/capture and exact-member removal.

### Generation stop actuator (`close_task`)

`scripts/claude_headless/close_task.py::stop_generation` is the single host-internal
pidfd-verified generation stop actuator, serving both `reason="close"` (I-8 permanent close) and
internal `reason="replace"` (admitted live-generation replacement):
- Verifies process identity through `open_verified_pidfd(pid, pid_start, boot_id)` before
  signalling.
- Carries the Core stop receipt ID when present and binds the receipt's exact target tuple and
  original saved generation witness (locked stop path [ap:4OSGL7] rev 3). Internal fallback
  lookups are generation-qualified on both native engines; generation g never acquires g + 1's
  witness. Direct host acts (startup/setup cleanup, failed start, replacement, conflict,
  one-shot finish, named drain) carry a declared `native_act` origin, never an invented agent
  request.
- For an admitted exact self-close (`after_turn`), the close RPC records the actual
  generation/spool identity and physical stdout byte boundary in the receipt through
  `sessions.record_stop_actuation` before returning deferred; it does not set resident
  `closing`. Positive completion requires a complete main-chain native `type == "result"`
  (neither sidechain marker) whose frame start offset is at or after that boundary;
  `record_output` commits it with the durable output cursor and returns the ready stop ID and
  original target descriptor to an independent actuator task (never awaited by the stdout
  reader; no action subscription or ready scan).
- The native owner records its actual responsible process/source, UTC attempt times and
  observed syscall/bus outcomes through `sessions.record_stop_actuation`; the returned seven-key
  result meanings are unchanged.
- Stops the generation cleanly, reaps defunct children (`census.reap_defunct`), and — for Neon
  generations carrying a `run_scope` — confirms the transient cgroup v2 scope is empty via
  `census.scope_emptied`. The separate pre-spawn `sessions.clear_run_scope_after_drain`
  CAS requires the exact session and generation, absent pid and `drained_generation = generation - 1`;
  a stopped mark does not invalidate that recorded drain proof.

---

## Exact local client contract (protocol version 1)

Python clients (`scripts/claude_headless/client.py`):

```python
from claude_headless.client import Client
client = Client()                         # default /tmp/opencode/cc-<uid>/host.sock
health = client.call("health")
# In asyncio code: health = await client.acall("health")
```

Each call opens one private Unix socket connection, writes an 8-byte unsigned big-endian byte
length plus UTF-8 JSON `{"method": ..., "params": {...}, "caller": "..."}` (`IPC_LIMIT` =
64 MiB), and reads one length-prefixed reply: `{"ok": true, "result": ...}` or structured error
`{"ok": false, "error": ..., "message": ..., "code": ..., "extra"?: ...}` (`errors.py`,
`wire.py`).

- **No silent replay:** `Client.request` makes one connect attempt and one request. It distinguishes
  `HostNotSent` (connect failed before any request byte was written) from `HostReplyLost` (a write
  may have happened). The legacy `connect_wait` and `on_reconnect` keywords are unused. Reconcile
  actual managed facts through `Room`; a lost reply is not proof that nothing happened.
- **Caller metrics:** `caller` defaults to `OC_HOST_CALLER` or the entry script's stem and feeds
  `metrics.py` (`verbs`, `verbs_by_operation`, `verbs_by_caller`, `slow_steps` in `health`).
- **Kernel peer attestation (`Host.connection`):** every connection checks `SO_PEERCRED` UID
  equals the host UID. Privileged acts require **`SO_PEERPIDFD` (`socket` option 77)** via
  `engine.identity.attested_peer_unit` — zero authority strings and zero `SO_PEERCRED` PID
  fallback:
  - `resume(recovery=True)` / `antigravity(operation="resume", recovery=True)` → strictly
    `job:oc-session-recover` (`required_act="session_recover"`).
  - `launch(attested_job_start=True)` / `antigravity(operation="launch", attested_job_start=True)`
    → a listed `job:*` unit permitted for `scheduled_start` or `standing_recover`.
  - `use_account` → `role:primary`, `role:allocator`, or `SO_PEERPIDFD`-attested
    `job:oc-login-watch` (`required_act="use_account"`).
  - `interrupt_all` → strictly `SO_PEERPIDFD`-attested `job:oc-tripwire`
    (`required_act="interrupt_all"`).
- **Internal origin context (`Host.dispatch`):** constructs its internal origin context from the
  chosen method and actual kernel peer, never from `params.actor`, `params.origin` or an
  attested packet field; diagnostic `caller` text is not actor attestation. A verified
  initiating actor retained by guard or dispatch/refusal cleanup stays in `requester_json`.

### Surviving host IPC verbs (`Host.IMPLEMENTED_VERBS`)

All 16 verbs implemented by `Host.dispatch` (every retired verb answers `unknown_method`):

| Method | `call` allowlist | Exact contract on `d2/part2` |
|---|---|---|
| `health` | Yes | Returns `protocol_version: 1`, host identity and source, implemented verbs, `stopping`, `drain_holders`, startup `warm` (`{adopted, input_not_known, ended, uncertain}`), live `input_not_known` and `reader_errors`, Antigravity capabilities and `metrics`. Live entries carry `execution_id`, `generation` and `engine`; reader failures also carry `error`. Served while stopping. |
| `launch` | Refused (`direct_route_refused`) | Generation-1 Claude start on `engine.sqlite3` (`sessions.start` under `start_write_modules()`). Requires canonical `anthropic/<native>` model (translated once via `oc_backend.native_model_arg`), canonical effort, and absolute `cwd`. Forbids IPC `auto_initialize`, `attested_peer`, and `resume=True`. Writes immutable birth snapshot under `sessions.run_dir`, spawns `g000001` FIFO, and runs `_initialize_session`. Also supports merged **Unit 3 H6 `sealed_writer=True`** one-shot writers (`output_tokens`, `one_shot_user`, `start_key`; detailed below). *F1 start-act preflight wiring (`[ap:5KNVA4]`): pending final changed-dependency check.* |
| `fork` | Refused | Native Claude fork (`--resume BASE --fork-session --session-id NEW`) from a base session's `run_dir` birth snapshot (`prompt.md`, `settings.json`, migrated `mcp.json`, `launch.json`), recording `sessions.start` in `engine.sqlite3` and spawning `g000001`. Forbids IPC `auto_initialize` and `attested_peer`. |
| `resume` | Refused | Expected-generation Claude resume preserves birth snapshots, `sessions.next_generation`, drain proof and native initialization. IPC forbids `auto_initialize`, `attested_peer`, `cwd` and `system_prompt`. `recovery=True` requires `SO_PEERPIDFD`-attested `job:oc-session-recover` and forbids model/effort overrides. Ordinary recovery cannot replace a live generation. Optional `replace_deaf=True` requires recovery and the host's own matching resident, live, unknown-input proof; only that branch admits non-crash live replacement without X20 or standing-seat exclusion. Neon resume has the same rule. |
| `send` | Refused | I-12 zero-buffered FIFO delivery (`execution_id`, `generation`, `message_id`, `native_id`, `text`, `witness`, `delivery: "steer" \| "queue"`). `delivery="queue"` adds native `"priority": "later"`; `delivery="steer"` omits `priority` (native `"next"`). Verifies the `engine.sqlite3` passing message row, runs §5.2 protected-program readback (`_run_protected_readback` + `validate_protected_readback`) **before** the synchronous pre-write guard inside `NativeSession.writer`, and returns `written` only once every frame byte enters the kernel FIFO (or `stdin_ended_mid_frame` on mid-frame exit). |
| `close_session` | Refused | Stops one Claude generation via `close_task.stop_generation(..., reason="close")`, carrying its stop receipt ID when present. For an admitted exact self-close (`after_turn`), records the generation/spool identity and physical stdout byte boundary in the stop receipt and returns a structured deferred receipt with `stop_id`; other results retain the existing immediate meanings. Served even while `stopping` is true. |
| `interrupt`, `apply_effort`, `apply_flag_settings`, `get_settings`, `get_context_usage` | Yes (`CONTROL_VERBS`) | Synchronous in-the-act native `control_request` / `control_response` (`NativeSession.run_control`) requiring exact `execution_id` and current integer `generation` (no `controls` table; refuses `input_stream_not_known` or `process_gone`). In-place model switching is deleted (`unknown_method`): start a new generation via `oc.sh seat resume --model …`. |
| `interrupt_all` | Yes | Emergency tripwire interrupt (`SO_PEERPIDFD`-attested `job:oc-tripwire` only). Sends native `interrupt(cancel_queued=True)` to every live open Claude session with `input_stream_known=True` and returns `{ok, interrupted, errors}`. |
| `use_account` | Yes | Commits Claude `login_selection` inside shared `account-transition.lock` via `accounts.commit_selection` (`Store.write("login")`). Admits strictly `role:primary`, `role:allocator`, or `SO_PEERPIDFD`-attested `job:oc-login-watch`. |
| `account_status` | Yes | Reads `Room.login_selection`, `Room.login_signins`, `Room.login_watch_health`, and enrolled registry entries (`selection`, `default_for_new_work`, `signins`, `watch`, `enrolled`, `registry_error`). |
| `antigravity` | Allowlisted ops only (`neon_gate`, `drain`, `quota_read`) | Dispatches to `AntigravityRuntime.dispatch` (`launch`, `fork`, `resume`, `load`, `send`, `close`, `drain`, `quota_read`, `neon_gate`). `close` remains served while `stopping` is true; for an admitted exact Neon self-close (`after_turn`) it only acknowledges the arm already committed in the Core stop transaction and returns deferred with `stop_id`, taking no later snapshot; forbids IPC `auto_setup` and `attested_peer`. |
| `drain` | Yes | Top-level alias forwarding to `AntigravityRuntime.drain(sessions=...)` (closes strictly caller-named Neon sessions via I-8 close). |

**Retired host verbs (all answer `unknown_method`):** all legacy store-read, feed, catalog,
control-receipt, MCP-status, observer, watch, and direct-forget/reinstate verbs (`state`, `list`,
`feed`, `program_activity`, `begin_control`, `control_receipt`, `mcp_status`, `forget`,
`reinstate`, `raw`, `raw_frames`, `background_task_input`, `close_input`, `hold`, `release`,
`release_input`, `clear_infrastructure_error`, `settle_for_restart`, `observer_*`,
`quota_checks`, `quota_check_control`, `stop_task`, `receipt`, `inputs`, `sync_switch`,
`reader_switch`, `watch_*`, and legacy Manager session-recovery verbs) are deleted. Every session
and message read goes through `oc.sh room` (`Room`), never the host socket.

### Sealed one-shot Claude writers (Unit 3 H6 — merged)

`Host.launch` and `launch.build_launch` support `sealed_writer=True` for rowed, tool-free
one-shot Claude writers:

- **Contract:** requires `role="worker"`, `close_on_done=1`, `program=None`,
  `program_kind in (None, "freestanding")`, `seat=None`, `parent=None`, `auto_initialize=True`,
  and a non-empty `one_shot_user` string; forbidden with `resume`, `fork_from`, or
  `snapshot_source`. Optional `start_key` binds idempotent start admission, and optional
  positive signed-64-bit `output_tokens` materializes `CLAUDE_CODE_MAX_OUTPUT_TOKENS` into
  **both** per-run `settings.json["env"]` and `child_env` (because `settings.json["env"]`
  outranks `child_env`).
- **Sealed envelope:** `launch.build_launch` enforces
  `policy = {"system_prompt_mode": "replace", "tools": "", "disable_skills": True}`, writes an
  empty `mcp.json` (`{"mcpServers": {}}`), and skips Workflowy endpoint and bearer resolution.
- **Execution outside `launch_lock`:** once the process is spawned and registered, `Host.launch`
  releases `self.launch_lock` and awaits `Host._await_one_shot_writer` so the model turn never
  holds `launch_lock`. It initializes the session, sends one `{"type": "user", ...}` frame,
  awaits `session.one_shot_future` resolved event-driven by the native `result` frame (or fails
  with `writer_exited_before_result` if the child exits first), stops and drains generation 1
  cleanly in `finally` via `stop_session(..., reason="close")`, and returns `writer_result`
  (`text`, `model`, `account`, `duration_ms`, `usage`, `is_error: False`, `subtype`) alongside
  confirmed `model` and `route_supported` (raising `claude_writer_error` on `is_error=True` or
  `claude_empty_text` on blank output).

---

## Claude host restart, compaction and store

### Minimal inline `host.sqlite3` and C7 transfer

- `scripts/claude_headless/store.py` opens `host.sqlite3` inline with `PRAGMA synchronous=FULL`
  and WAL mode. `scripts/claude_headless/restart_record.py` is the sole SQL writer and reader of
  its two tables: `restart_operations` (`kind` in `start`, `warm`, `account`, `compact`; `phase`
  in `planned`, `stopping_old`, `old_stopped`, `compacting`, `starting_new`, `completed`,
  `aborted`, `failed_uncertain`) and `restart_drained_streams`.
- `scripts/claude_headless/transfer.py` (`Host.transfer_at_c7`) is the temporary one-time C7
  migration helper that copies live Claude rows and all live/closed Neon rows from legacy
  `host.sqlite3` into `engine.sqlite3` before adoption and drops all 27 legacy tables (scheduled
  for deletion in the commit after verified C7).

### Synchronous restart, compaction and `--close-covered`

`scripts/oc_claude_restart.py` (`oc.sh claude_restart`) and `scripts/claude_restart.sh`
(`claude_headless.restart`) run synchronously under `<state_root>/restart.lock` with zero
detached restart workers and zero settlement loops; on terminal restart outcomes
(`DONE · FAILED · TIMED OUT · NOT RUN`, never on `--status`/`--operations`/`--close-covered`)
the restart owner fires one non-blocking topmost Windows pop-up (`powershell.exe`
`WScript.Shell.Popup`, skipped automatically under `OC_TEST_ISOLATION=1` / pytest):

```sh
# Synchronous warm host restart (adopts live channel generations; waits for instance notify):
bash scripts/oc.sh claude_restart

# Close open Claude/Antigravity sessions whose core sessions.owes_work is false (Unit 2 I-8):
bash scripts/oc.sh claude_restart --close-covered

# Offline host.sqlite3 compaction (optionally followed by --warm restart):
bash scripts/oc.sh claude_restart --compact-store [--warm] [--host-already-stopped]

# Read-only restart history from host.sqlite3 restart_operations:
bash scripts/oc.sh claude_restart --status <OPERATION_ID>
bash scripts/oc.sh claude_restart --operations [--all] [--json]
```

- **Warm restart:** reads the live host's `health` witness once, commits `planned` →
  `stopping_old`, sends verified pidfd SIGTERM to the old host, waits on the kernel exit event
  and I-9 `gone`, advances to `old_stopped` → `starting_new`, starts the held operation's
  systemd instance with `--operation-id %i`, waits for notify with no deadline, then records
  the instance MainPID's successor witness before finishing
  `completed` (or `failed_uncertain`).
- **Compaction (`--compact-store`):** stops the old host (or accepts `--host-already-stopped` on
  `ENOENT`/`ECONNREFUSED`), acquires non-blocking `host.lock`, runs `wal_checkpoint(TRUNCATE)`,
  `VACUUM`, `PRAGMA integrity_check == ok`, and `wal_checkpoint(TRUNCATE)`, and restarts warm if
  `--warm` was supplied.
- **Account-switch restart (`--account <LABEL> [--expected-active <LABEL>] [--operation-id <ID>]`)
  — pending final changed-dependency check (`account-switch [ap:UC8EUD]`, `@4d9d23713`):**
  acquires exclusive `account-transition.lock` inside `restart.lock`, verifies current
  `Room.login_selection` CAS (and optional `--expected-active`) plus destination verification via
  `accounts.resolve_account`, stops the old host, executes one `accounts.commit_selection`
  recorded as `selection_answer` in `restart_operations`, and unconditionally starts the
  successor host so a `selection_moved` refusal never leaves the shared host down.

---

## Claude accounts and F1 login selection

`scripts/claude_headless/accounts.py`, `scripts/claude_headless/login_flow.py`, and
`scripts/oc_claude_accounts.py` implement F1 single-store monthly Claude Max login management in
`engine.sqlite3`:

```sh
bash scripts/oc.sh claude_accounts enroll <LABEL> --email <EMAIL>
bash scripts/oc.sh claude_accounts status [--json]
bash scripts/oc.sh claude_accounts login <LABEL>
bash scripts/oc.sh claude_accounts use <LABEL> [--expected-version N] [--json]
```

- **`use`:** selects the default Claude login for new work strictly through the live host's
  `use_account` verb (holding shared `account-transition.lock`, writing `login_selection` via
  `accounts.commit_selection` with CAS `expected_version`); zero direct selector-file fallback.
  Existing live processes keep the login they started on.
- **`login`:** renews an enrolled monthly login through the manual-paste browser flow
  (`login_flow.renew_login`), verifying engine auth status and bound profile and recording
  `accounts.record_signin`.
- **Annual setup-token machinery is deleted:** `launch.build_launch` refuses annual OAuth
  credentials by name (`annual_login_refused`), and `launch.is_route_variable` strips
  `CLAUDE_CODE_OAUTH_TOKEN` and former annual env overrides.
- **Initialize X4 check:** `Host._initialize_session` passes `expected_identity`
  (`sessions.login`), `expected_scope` (`sessions.login_scope`), and
  `reply["response"]["response"]` to X4 extension hooks, then verifies `get_settings` before
  marking `session.ready = True`.
- **F1 preflight wiring — pending final changed-dependency check
  (`F1 preflight wiring [ap:5KNVA4]`):** computing the F1 preflight once at the start act from
   the bound login and quota reading (`accounts.py` + `host.py` + `fillers.py`).
- The host pre-reads `Room.login_selection` on `host-db` and passes `selected_login`
  into `accounts.prepare_claude_preflight`; its default-executor auth/profile work touches
  `engine_store` zero times. Direct non-host callers retain the ordinary Room read.
- Account-switch cancellation was cut by Dan (`[ap:CDRNX9]`) and is not exposed.

---

## Launch policy, hooks and permission handling

### `launch.py::build_launch`

`scripts/claude_headless/launch.py::build_launch` builds the fixed `argv`, sanitized private
`env`, secret-free `safe` record, and applied `profile` for every Claude child:

- **Pinned binary & fixed flags:** `/home/daniel347x/.local/bin/claude` with `-p`,
  `--input-format stream-json`, `--output-format stream-json`, `--verbose`,
  `--replay-user-messages`, `--include-partial-messages`, `--thinking-display summarized`,
  `--permission-prompt-tool stdio`, `--permission-prompts host`, `--permission-mode manual`,
  `--setting-sources ""`, `--strict-mcp-config`, explicit `--model` and `--effort`,
  `--system-prompt-file` or `--append-system-prompt-file`, `--tools`, `--disable-slash-commands`,
  and `--session-id` / `--resume` / `--resume BASE --fork-session --session-id NEW`.
- **Role tool policy (`config/claude-headless-roles.json`):** every declared fresh-launch role
  (`manager`, `manager_sub`, `conductor`, `worker`, `helper`, `base`, `seat`, `standing`,
  `desk-run`, `desk-explain`, `desk-grill`, `relay-leg`, `relay-auditor`, `catch-up`) carries the
  exact same nine built-in tools
  `[Bash, Read, Edit, Write, Grep, Glob, WebFetch, WebSearch, TaskStop]` and
  `disable_skills: true` (excluding native `Agent` and native messaging tools). `manager`,
  `manager_sub`, and `conductor` replace the coding prompt (`system_prompt_mode: "replace"`);
  `worker`, `helper`, `base`, `seat`, `standing`, `desk-run`, `desk-explain`, `desk-grill`,
  `relay-leg`, `relay-auditor`, and `catch-up` append (`"append"`). Undeclared fresh-launch roles
  fail closed with `ValueError` in `launch.role_policy` (and pre-effect in `Host.launch`) with
  zero `"default"` fallback; resumes and forks read `source/launch.json["role_policy"]` verbatim.
  Native Manager quick-worker delegation is retired at C7
  (`[ap:U2PV19]`): fresh Manager launches never generate a native agent-definition file
  (carried pre-C7 snapshots keep their stored files byte-identical on resume/fork solely for
  prompt-cache compatibility). Manager conversation roles (`seat_roles.manager_conversation_roles()`,
  `manager` and `manager_sub`) also set `MANAGER_REQUEST_ENV`
  (`CLAUDE_CODE_FORK_SUBAGENT="0"`) and record `request_env` so Claude Code's native fork tool
  stays off and Manager forks use `oc.sh seat quick --fork-self --title 'Short title'`.
  The title is the required inline short value. On OpenCode, use the `oc_self_fork` plugin's actual
  `--before MESSAGE_ID` boundary as well; never reconstruct a native message id from a session id.
- **Settings profile (`config/claude-headless-settings.json`):** disables compaction, memory,
  idle compaction, fast mode, git instructions, and attribution; sets one-hour API/MCP/Bash/stream
  timers and omits positive `CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS`. Every fresh launch merges
  `FORCED_PROFILE_SETTINGS`, `FORCED_LAUNCH_ENV`, `UNRECOGNIZED_MODEL_ENV`
  (`CLAUDE_CODE_MAX_CONTEXT_TOKENS=1000000`, `DISABLE_COMPACT=1`), and `FORCED_PROFILE_ENV`.
- **Sanitization & memory cap:** `sanitize_environment` + `is_route_variable` strip inherited
  API/auth/config-dir/budget/turn/retry-cap variables and any caller Claude or OpenCode session
  identity. `command_memory_environment` installs the `engine-room-tools.slice` shell adapter
  ([command-memory-cap.md](command-memory-cap.md)).
- **Strict MCP configuration (`mcp.json`):** for non-sealed launches, contains `workflowy`
  (HTTP endpoint from explicit override or the single declared OpenCode config entry via
  `workflowy_endpoint`, fail-closed with no gateway or env fallback; bearer read from that config
  entry and passed only in child env as `WORKFLOWY_MCP_BEARER`; URL-only lexical span migration
  on resume/fork) and `context` (stdio `scripts/claude_context_mcp.py`, bound strictly via
  `CC_CONTEXT_EXECUTION_ID`, `CC_CONTEXT_GENERATION`, `CC_CONTEXT_BINDING`,
  `CC_CONTEXT_HOST_SOCKET`; `mcp__context__context_status` takes zero arguments). Context
  targets come from strict exact-`ids` lookup in `config/context_profiles.json` (no handoff-line
  timer; cut by Dan `[ap:CDRNX9]`).

### Hooks, `can_use_tool`, and stdout/exit projection

- **PreToolUse hook (`INITIALIZE_HOOKS`):** every launch's `initialize` registers one callback,
  `{"PreToolUse": [{"matcher": "Bash|Grep|Glob", "hookCallbackIds": ["root-search-guard"], "timeout": 3600}]}`.
  `NativeSession._handle_hook_callback` evaluates `root_search.judge` (using the hook's `cwd`;
  see [root-search-guard.md](root-search-guard.md)) and, on `Bash`, `delete_guard.check` (backed
  by `role:desk` `backup decide` in `engine.sqlite3`; see [delete-guard.md](delete-guard.md)).
- **Delete-guard denial notice (Unit 3 H6 — merged):** when `delete_guard.check` denies a Claude
  `Bash` call (in either `_handle_hook_callback` or the `can_use_tool` fallback),
  `NativeSession._send_delete_denial_notice` sends one I-3 attested denial notice
  (`CC_CONTEXT_EXECUTION_ID`, `CC_CONTEXT_GENERATION`, `CC_CONTEXT_BINDING`) with the native
  `tool_use_id` to `oc_delete_guard.send_denial_notice` (`role:desk`), without ever overturning
  the denial.
- **`can_use_tool` (ALLOW BY DEFAULT):** `_handle_control_request` runs `root_search` and
  `delete_guard` if the `tool_use_id` was not already judged by the PreToolUse hook, denies on
  refusal, and otherwise responds `{"behavior": "allow", "updatedInput": <raw slice>}` using
  lossless `wire.member_raw(text, "request", "input")` (no float/escape round-trip).
- **Stdout projection & exit (`NativeSession.stdout`, `NativeSession.exited`):** parses every complete
  JSON frame from the sole durable `read_offset`. Only context tokens and window (`sessions.context_*`),
  model witness mismatches, wire refusals (rate-limit rejections), main-chain turn ends, live control
  handling and the first `get_settings` reply's model confirmation commit their own frame ends through
  `sessions.record_output` under R32-1's generation fence, after acts. The first settings reply keeps
  its separate `sessions.confirm_model` write. Memory-only frames do not write; successful EOF commits
  any uncommitted final end once, after checking for an incomplete frame. Ended-spool replay follows
   the same rule without control acts. Phase A hook and control acts run once per frame.
   Phase B couples spool `fsync` and `record_output` on the dedicated single-worker
   `host-db` executor. Memory-only live chunks do zero `fsync` and zero SQLite writes.
   Typed `sqlite_errors.is_sqlite_locked` (`SQLITE_BUSY`/`SQLITE_LOCKED`) retries yield
   asyncio and the worker with 0.5, 1 and 2-second capped backoff until cleared or
   `host.stopping`; the durable cursor never skips the failed frame. Hook transcript paths
   are memoized only after successful commit, and changed paths still reach the CAS.
   Hook path, delete-guard and initial settings DB work use the same worker.
   Non-transient reader errors log immediately, appear in `health.reader_errors`, fail pending
   controls and one-shot results, and refuse new sends or controls with `reader_failed`.
   They withhold drain; there is no automatic corrupt-spool recovery. A Claude
   `--replace-live` attempt stops such a generation but still refuses
   `generation_end_not_known` when the failed reader withheld drain. An honest operator
   end with output explicitly not drained remains an open contract item; no drain bypass
   is implemented. Warm handoff adds
  no final flush. Sidechain frames
  (`parent_tool_use_id` non-null or `isSidechain: true`) never update primary context or model
  witness. On verified pidfd exit, `exited` closes stdin, drains stdout/stderr to EOF, fails any
  pending controls or `one_shot_future`, and commits `sessions.record_drained` monotonically
   under `drain_write_modules()` on `host-db` with the same uncapped typed lock retry.
   The resident entry and drain event remain pending until that act settles.
   `job:oc-lifecycle` Phase 1 remains the sole observed-exit stopped-state writer.
   For a deferred stop receipt on this generation, a complete main-chain `result` frame with
   neither sidechain marker whose start offset is at or after the armed physical stdout byte
   boundary supplies positive completion; `record_output` commits it with the durable output
   cursor in the same generation-fenced transaction and returns the ready stop ID and original
   target descriptor to the independent actuator task. Prior/straddling results, sidechain
   frames, assistant chunks, tool frames and `message_stop` cannot satisfy it; an unavailable
   boundary is `arming not known`. No action subscription, startup ready scan, adoption
   restoration or unfinished-attempt replay is added.

---

## Antigravity (Neon) ACP runtime and start gate

`scripts/claude_headless/antigravity.py` (`Runtime`, `Native`), `agy_delivery.py`,
`agy_hooks.py`, `agy_result_codec.py`, and `scripts/engine/neon_gate/{schema,store}.py` run
Antigravity (Neon) generations on the same host socket and `engine.sqlite3` store. `agy-<uuid>`
is the host execution ID (distinct from `native_session_id` and `cc-<uuid>`).

- **Operations (`ANTIGRAVITY_OPERATIONS`):** `launch`, `fork`, `resume`, `load`, `send`, `close`,
  `drain`, `quota_read`, `neon_gate`.
- **Session-level transient scope (`engine-room.slice`):** `spawn_in_transient_scope` launches
  every Neon generation inside a dedicated transient system scope directly under
  `engine-room.slice` via `sudo -n /usr/bin/busctl --system StartTransientUnit`
  (`CollectMode=inactive-or-failed`, waiting on `JobRemoved` or `/proc/<pid>/cgroup`, zero
  unscoped fallback). Per Dan's Cut 6 (`[ap:CDRNX9]`), Neon has **no per-command tool wrapper**
  and **no fabricated interrupt** (interrupt reports honest `not_available`; memory isolation is
  session-level scope only).
- **Neon start gate (`engine.neon_gate` in `engine.sqlite3`):** singleton 5-column `neon_gate`
  table (`id = 1`, `state` in `'open'|'closed'`, `set_at`, `set_by`, CAS `version >= 1`).
  `neon_gate_store.require_open` runs fail-closed inside `BEGIN IMMEDIATE` before every Neon
  `launch`, `fork`, `resume`, and `load` (`unknown_coverage`, `no_neon_gate_recorded`, or
  `neon_gate_closed`). `Runtime.neon_gate` serves read-only `status` via `Room.neon_gate` and
  `open`/`close` via `neon_gate_store.set_gate` with strict CAS `expected_version` and §3.1
  `role:primary` or `role:allocator` attestation.
- **One-prompt-at-a-time I-12 delivery (`Native.send`):** accepts `delivery="steer"|"queue"`,
  verifies the `engine.sqlite3` passing row and absence of any unreplied prompt, writes one
  JSON-RPC `session/prompt` over zero-buffered FIFO, and commits `messages.replied_at`,
  `reply_error`, and any `neon-reply-error:` notice inside `sessions.record_output` under R32-1.
- **Tool-result retention and injection (`agy_delivery.py`, `agy_hooks.py`, `agy_result_codec.py`):**
  per-generation `DeliveryQueue` (`run_dir/queue.json`), launch-snapshotted `agy_hooks.py`
  (reading the generation binding strictly from inherited env), and pure reversible UTF-8
   `BEGIN TOOL RESULT DATA` framing. Transcript-path CAS and PreToolUse delete-guard DB work
   run on `host-db`; `neon-hook` workers perform strictly local DeliveryQueue work under
   per-session locks. Active hook events cover both executors and are awaited without time
   bound during `Host.drain_and_exit`.
- **Held retained-sender and native seams — pending final changed-dependency check
  (`[ap:OG7C7M]` / `[ap:MU0SIT]`):** Neon PreToolUse delete-guard hook handling (`cwd` strictly
  from hook payload and direct `Decision` read in `antigravity.py`) and retained sender seams.
- **Drain and quota read:** `Runtime.drain(sessions=...)` closes strictly caller-named Neon
   sessions via I-8 `close` (`close_task.stop_generation` + `census.scope_emptied`).
   `Native.exited` and the existing non-resident live-replacement path share
   `_prove_neon_drain` (absent process group plus emptied recorded scope). Non-resident
   replay projects unread prompt replies and context facts with `process=None`, no
   fabricated activity, and explicit missing-file/`ShortFile` failures. Exit drain retries
   typed SQLite locks on `host-db`; fatal readers withhold drain and refuse `send`/`rpc`
   with `reader_failed`. Each caller-named target's stop receipt ID flows through
   `Runtime.close` and uses its original generation witness; the drain's host-native origin and
   actual peer are recorded as `native_act`.
  `Runtime.quota_read()` runs `agy --log-file <tmp> usage --json` off-loop in cleaned
  `service_env.child_environment` (30 s bound) as a stateless display read, raising coded
  `VALIDATION_REQUIRED` (carrying `validation_url` locally) or `QUOTA_UNREAD` on failure.
- **Neon switch CLI (`scripts/oc_neon_switch.py`, `oc.sh neon_switch`):**
  - `quiet [--session S] [--program-seats] [--json]` and `check [--agy-version V] [--session S] [--program-seats] [--json]`
    inspect **only** operator-named sessions or explicit `--program-seats` via `Room` plus
    `antigravity.login_account` / `check_login_structure` (zero `/proc` scan; never runs `agy`
    directly).
  - `drain --session S [--json]` and `gate status | close | open [--expected-version N] [--json]`
    run strictly under I-3 `engine.identity.session_identity`.
- **Library adapter (`scripts/oc_agy.py`):** library-only (`info`, `context_of`,
  `sessions_on_socket` strictly via `Room`; `close` via I-8; internal `_host_resume_frontend` for
  Unit 2 U2-P5 only). Conversation bodies are read from `transcript_full.jsonl` via
  `scripts/agy_records.py`.

---

## Seats, prompts and companion CLIs

### Declarative prompt composition (`seat_prompt.py`, `prompt_composer.py`)

`scripts/claude_headless/seat_prompt.py` is a thin read-only caller of `prompt_composer` backed
by `agents/prompts/**` and `config/prompt_slots.toml` (zero hardcoded English adaptation anchors):
- `compose_quick_worker_prompt` → `claude_quick_worker`
- `compose_cast_worker_prompt` → `claude_cast_worker`
- `compose_conductor_prompt` → `claude_conductor` (`replace` mode)
- `compose_agy_conductor_prompt` → `agy_conductor` (Antigravity `append` mode)
- `antigravity.compose_quick_worker_prompt` → Neon quick worker profile

`strict=True` raises `PromptSlotError` or `PromptCompositionError` on slot drift or residual
OpenCode-only text; live launches (`strict=False`) emit a loud `PROMPT SLOT DRIFT` warning. A
seat's own execution ID arrives in its first message, not its system prompt, so seats of one kind
and agent share one prompt cache.

### Routing (`oc_backend.py`) and helper pool selection

- `scripts/oc_backend.py::backend_for(agent_or_model)` is the single routing source for fresh
  starts (`anthropic/*` → `claude`, `antigravity/*` → `antigravity`, else `opencode`), reading
  only `claude_backend` from `scripts/.oc_config.json` (zero env socket/routing overrides and
  zero ID-prefix engine guessing). `claude_launch_choice` and `agy_launch_choice` validate model
  and effort strictly against `model_catalog` and `agent_catalog` with zero silent defaults.
- **Helper pool selection:** quick helpers use the four DeepSeek subscription pools
  **by room left**, chosen at start (`quick-ds41go-flash` on OpenCode Go, `quick-ds41ollama-flash`
  on Ollama Cloud Max, `quick-ds41cmdcode-flash` on Command Code GOAT,
  `quick-ds41opendesign-flash` on Open Design Go Max), skipping closed or wall pools while another
  has room. `quick-ds41-flash` on OpenRouter and CAST's remaining fallback steps (`[ap:DDXU5A]`)
  stay outage and refusal fallbacks; `quick-haiku55-high` is reserved for company-facing programs
  (for example, any program carrying `--no-chinese` / `rule:no_chinese`) unless the operator names another helper.

### Seat CLI (`scripts/oc_seat.py`, `oc.sh seat`)

Every fresh start routes once through `oc_backend.backend_for` and runs Core X11 admission and
two-transaction dispatch (`dispatch_two_tx`) on `engine.sqlite3`:

- **Starts & forks:** `create` (seat base), `dispatch` (program worker or `--lead`), `quick`
  (`--agent`, top-level Manager `--fork-self`, OpenCode `--fork-from`, `--standing-role`,
  `--no-chinese`, `--map`/`--no-map`/`--map-levels`), `fork` (`--base S` or Conductor `--self`).
  The two inline-only prose exceptions (`--title` on Manager `--fork-self` and `--note` on
  Conductor `fork --self`; Desk-031 `[ap:X0ML97]`) stay single-line single-quoted without file
  forms.
- **Lifecycle & readbacks:** `resume` (starts next generation without sending input; `--model`,
   `--variant`, `--follow-up`, `--replace-live`), `state`, `info [--tail N]`, `cancel --note`, `close` (I-8),
  `list`, `socket`, `forks`, `resolve` (`Room.session_by_prefix`), and `report`
  (`ForkReports.record`).
- **Retired mechanisms (not present):** `oc.sh seat` has no polling `wait`, no `oc_doorbell.py`,
  no `oc_socket_wait.py`, no Switchboard return-fork lane, no Manager native quick-worker
  delegation, and no Conductor continuation script. Waiting and wakeups use first-class
  `oc.sh ring` (I-10) and `oc.sh ask` / `oc.sh steer` (Mail) over `engine.sqlite3`; managed-state
  inspection uses `oc.sh room` (`Room`).

### Companion Claude CLIs

- **`scripts/oc_claude.py` (`oc.sh claude`):** `start` (delegates to Unit 2 U2-P5), `status` /
  `info [--tail N]` / `socket` (strictly via `Room`), `follow-up` (G7 context-target guard over
  `Room.session` and strict exact-`ids` `config/context_profiles.json` lookup, resuming gone
  sessions through U2-P5 and sending via `Mail.send`), `wait` (records an I-10 ring via
  `Mail.send`), `cancel` (I-8 non-Manager close), `health`, and `route`.
- **`scripts/oc_base_warm.py` (`oc.sh base_warm`):** owns `warm_bases` in `engine.sqlite3`
  (`Store.write("warm")`) and manages `oc-base-warm.{service,timer}` via the ONE unit registry
  (`install`, `disable`, `arm`, `release SESSION`, `status [--all] [--json]`, `tick`; `off SESSION` aliases `release`). `tick` reads strictly
  through `Room`, skips sessions whose `sessions.context_at` is within 50 minutes (null never
  skips), and queues one keyed `Mail.send` prompt as `job:oc-base-warm` (`delivery="queue"`,
  `wake="now"`, zero host calls).
- **`scripts/claude_version.sh`:** `status`, `mark-good [VERSION]`, and `rollback [VERSION]`
  select the installed Claude Code binary without requiring a host restart.

---

## Verification and pending seams

**Targeted offline tests (WSL, through the project launcher — never bare `python`):**

```sh
bash scripts/run_tests.sh scripts/test_claude_host_verbs.py scripts/test_claude_headless_launch.py
```

**Seams pending final changed-dependency check (active running lines not yet merged onto
`d2/part2` `2a578068a`):**
1. **Account-switch restart (`account-switch [ap:UC8EUD]`, `@4d9d23713`):**
   `oc.sh claude_restart --account <LABEL> [--expected-active <LABEL>]` (`restart.py`,
   `restart_record.py`, `oc_claude_restart.py`).
2. **F1 preflight wiring (`F1 preflight wiring [ap:5KNVA4]`):** Claude host computing the F1
   preflight once at the start act from the bound login and quota reading (`accounts.py`,
   `host.py`, `fillers.py`).
3. **Held retained-sender and native seams (`[ap:OG7C7M]` / `[ap:MU0SIT]`):** Neon PreToolUse
   delete-guard hook handling (`antigravity.py`) and retained sender seams.

C7 cutover and emergency recovery procedures live in [c7-recovery-doors.md](c7-recovery-doors.md)
and [claude-headless-manager.md](claude-headless-manager.md); nothing in this guide activates
before C7.
