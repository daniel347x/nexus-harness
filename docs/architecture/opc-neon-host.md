# Neon host: H2 `neon_gate`, `antigravity.py` ACP runtime (`H4`/`H7`), hooks, `engine_session_id`, and wire spool

**Beacon tags:** `opc-neon-host`, `opc-host-store`.
**Related diagrams:** [host store](opc-host-store.md) (`opc-host-store`), [host core](opc-host-core.md) (`opc-host-core`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-trim`).
**Status:** Replaced whole against `[ap:AOSNVP]` Item 1A + integrated Item 2 (`a60a642a0`) source (`scripts/engine/neon_gate/{schema,store}.py`, `scripts/oc_neon_switch.py`, `scripts/claude_headless/{antigravity,host,agy_hooks,agy_delivery,close_task}.py`, `config/native_surface.toml`, `scripts/engine/alloc/fillers.py` `X1`, `scripts/engine/state/sessions.py`, `scripts/agy_records.py`; `H2`, `H4 C2a/C2b`, `H7` delete-guard denial sender & `call_id`, Dan `[ap:TNKX15]`, `[ap:HAOAN5]`, Cut 6 `[ap:CDRNX9]`, `[ap:AOSNVP]` Item 1A and Item 2 applied).
**Lifecycle:** KCOMXG rev 5 replaces kill-file escalation with off-loop KillUnit and extends the sole population rule to ENODEV, on the accepted close baseline `01c60d583`. Context edges from `8dca464c6` are retained. This source diagram does not claim live activation.

Each Antigravity (Neon) session generation is owned by one OS process (`agy acp --process-per-session`) managed by `claude_headless/antigravity.py` inside a dedicated transient systemd scope directly under `engine-room.slice` (session-level scope only; per-command Neon tool wrapper and fabricated Neon interrupt are cut by Dan Cut 6 `[ap:CDRNX9]`). All managed session facts (`state` v9: `sessions` 50 cols, `messages` 36 cols) and the explicit start gate (`neon_gate`) live strictly in `engine.sqlite3` (`Room` is the sole read path); `host.sqlite3` holds zero `agy_*` or `meta` rows. ACP JSON-RPC wire frames are spooled to `run_dir/g<gen>/stdout.bin` (with `system-prompt.txt` at `run_dir/` root and oversized tool bodies under `run_dir/retained/`), while Antigravity's native conversation transcript lives at `~/.gemini/antigravity-cli/brain/<cid>/.system_generated/logs/transcript_full.jsonl` alongside `conversations/<cid>.db{,-wal,-shm}` and `annotations/<cid>.pbtxt` (purge-only per `[ap:TNKX15]`). `_materialize_workspace_hooks` always writes `<session_dir>/workspace/.agents/hooks.json` with `PreInvocation` (flat handler list) beside `PreToolUse(run_command)` without touching external working directories, and `Runtime.launch` / `Runtime._attach` pass `--add-dir <private_ws>` through `build_launch` whenever resolved `eff_cwd` differs from resolved `private_ws`. `Runtime._handle_hook` validates and records `sessions.transcript_path` via `sessions.record_transcript_path` CAS strictly on matching `conversationId == sess.engine_session_id`, handles a conflicting transcript (the shared writer refused a different or unreadable file; a same-file spelling passes) via synchronous `live.closing = True` + keyed `close_task.stop_generation(..., reason='close')` (leaving `close_requested_at` NULL), and `Host.drain_and_exit` excludes closing streams from `known_streams`. Landed Item 2 fences `sessions.record_output` so late error replies after committed `close_requested_at` do not overwrite settled `passed` messages or emit false `neon-reply-error:` notices.

## 1. H2 `neon_gate`, transient scope execution (`H4`/`H7`), hooks, `I-12` delivery, and stores

```mermaid
flowchart TB
    subgraph GATE["H2 Start Gate · engine/neon_gate/{schema,store}.py + scripts/oc_neon_switch.py"]
        OP["I-3 Operator Act (role:primary | role:allocator)<br/>oc.sh neon_switch (gate / drain / status / check)<br/>writes set_gate(state='open'|'closed', version CAS)"]
        APP["Dan door plus attested app:oc-manager-app<br/>act open_neon_gate"]
        LOGIN["status observed and used<br/>before Store.write opens"]
        WRITE["set_gate write<br/>open_sessions, then CAS<br/>status is not called here"]
        NG[("engine.sqlite3 · neon_gate (v1)<br/>singleton row id=1: state · set_at · set_by · version<br/>(zero legacy account/reason/epoch cols · zero host.sqlite3 meta key)")]
        REQ["engine.neon_gate.require_open(store, tx)<br/>enforced by F3 X1 gate & antigravity.py launch/resume<br/>display readers: Room.neon_gate · Runtime.neon_gate · Runtime.health"]
    end

    subgraph RUNTIME["Neon ACP Host Core · scripts/claude_headless/{antigravity,host,agy_hooks}.py"]
        LAUNCH["Runtime.launch / fork / _attach<br/>_materialize_workspace_hooks: ALWAYS writes private workspace/.agents/hooks.json<br/>(PreInvocation flat handler + PreToolUse run_command; never writes into external cwd)<br/>resolved eff_cwd != resolved private_ws -> build_launch appends --add-dir &lt;private_ws&gt;<br/>spawns transient scope under engine-room.slice via sudo -n /usr/bin/busctl --system StartTransientUnit"]
        HOOKS["agy_hooks.py -> Runtime._handle_hook (operation='_hook')<br/>verifies (execution_id, generation, binding) via hmac.compare_digest; tracks _active_hook_events<br/>PreInvocation / PreToolUse on conversationId == engine_session_id:<br/>validates transcriptPath inside artifactDirectoryPath (no symlinks/escape, transcript_full.jsonl)<br/>per-gen memo (None on adopted) -> sessions.record_transcript_path CAS in 'state' tx<br/>child subagent conversationId skips path recording while keeping PreToolUse delete_guard<br/>confirmed same-gen conflict -> strict protojson terminate/deny + _schedule_conflict_stop:<br/>sets live.closing = True synchronously -> best-effort yield -> keyed _conflict_stop_tasks<br/>stop_generation(reason='close', close_requested_at NULL)"]
        SEND["Native.send · I-12 native steering through overlapping session/prompt<br/>explicit queue waits for all same-generation outstanding replies; no prompt shadow<br/>Native._project_frame -> sessions.record_output under R32-1 2-case generation fence<br/>commits only durable frames (usage, prompt reply, permission answer); uncommitted final end at EOF<br/>exact native_id + generation + passed_to couple read_offset, context_*, replied_at<br/>committed close preserves settled passed rows on error and suppresses false notices"]
        STOP["Runtime.close / explicitly named Runtime.drain / conflict stop<br/>-> close_task.stop_generation(reason='close')<br/>admitted live replacement uses reason='replace'<br/>pidfd SIGTERM -> KillUnit of recorded scope unit (off listener loop) + remaining frontend SIGKILL<br/>any KillUnit failure: census.scope_emptied decides -> emptied existing success, else scope_stop_failed / scope_kill_refused<br/>returns result; writes no close flag or drained_generation"]
        WARM["Host.drain_and_exit: separate warm-host handoff<br/>await started frames and await_hook_threads, without deadline<br/>exclude sess.closing from known_streams; mark stopping operation<br/>leave native generations running; no generation stop"]
    end

    subgraph STORES["One State Store, Host run_dir, and Antigravity Native Store"]
        EDB[("engine.sqlite3 · state v9: sessions (50 cols) & messages (36 cols)<br/>pid · pid_start · boot_id · generation · binding_sha256 · prompt_source<br/>engine_session_id · transcript_path (recorded by PreInvocation/PreToolUse CAS)<br/>run_scope · run_dir · cwd · effort · drained_generation · read_offset · context_*")]
        RDIR["Host run_dir (sessions.run_dir)<br/>system-prompt.txt · g&lt;gen&gt;/stdout.bin (ACP wire spool) · g&lt;gen&gt;/native-acp.log<br/>workspace/.agents/hooks.json (always materialized privately) · retained/&lt;tool_call_id&gt;"]
        NATIVE["Antigravity native store (~/.gemini/antigravity-cli/)<br/>brain/&lt;cid&gt;/.system_generated/logs/transcript_full.jsonl<br/>conversations/&lt;cid&gt;.db{,-wal,-shm} · annotations/&lt;cid&gt;.pbtxt<br/>read via sessions.transcript_path by pure agy_records.py -> archive.sqlite3<br/>F2 purge-only (ZERO .tar.gz · ZERO host-assisted restore [ap:TNKX15])"]
    end

    OP --> WRITE
    APP --> LOGIN --> WRITE -->|"Store.write('neon_gate')"| NG --> REQ
    REQ -->|"must be open"| LAUNCH
    LAUNCH -->|"engine.state.sessions.*"| EDB
    HOOKS -->|"sessions.record_transcript_path CAS & PreToolUse denial notice"| EDB
    SEND -->|"sessions.record_output"| EDB
    EDB -->|"recorded generation, process witness and run_scope"| STOP
    LAUNCH -. "ACP wire I/O & hooks.json" .-> RDIR
    SEND -. "ACP wire spool append" .-> RDIR
    LAUNCH -. "session/new|fork|resume|load" .-> NATIVE
    NATIVE -. "agy_hooks.py stdin callback" .-> HOOKS
```
Idle park, its drain and its retry on Neon (close spec `[ap:8A9S5O]` rev 14). `sessions.record_process` and `sessions.record_output` are the sole `idle_at` writers; the bound idle-turn reader admits only the exact `no prompt open` answer.

```mermaid
flowchart LR
    PARKJOB["oc_park"] -->|"bound idle-turn reader(tx,row,proc_state)"| NT["Room._neon_turn(reader=tx)"]
    NT -->|"exact no prompt open"| PARK["sessions.park(reason='idle')"]
    NT -->|"prompt open / not known / passing or not-known message / non-alive"| REFUSE["refuse park"]
    PARK --> STOP["existing host stop"] --> EXIT["Native.exited"] --> DRAIN["record_drained only"]
    PARKED["Room.parked_sessions(reason='idle')"] -->|"g alive or undrained"| RETRY["existing attested stop retry"] --> STOP
    SEND["explicit resume / idle wake"] --> NEXT["sessions.next_generation<br/>same-tx sessions.unpark + cap gates + advance"]
    PROCESS["sessions.record_process"] --> IDLEAT["idle_at"]
    OUTPUT["sessions.record_output"] --> IDLEAT
```


An ACP `session/prompt` sent during a running turn natively steers that turn at its next model step. Mail's stored `delivery` chooses this supported path or an explicit queue hold; native queue priority is not fabricated. An older waiting queue does not block a later steer. Passing writes remain serialized, uncertain deliveries remain held, and the first-input gate remains in force.

A superseded prompt RPC can resolve before the running turn finishes. `Native._project_frame` records each exact request id through `sessions.record_output`; only the remaining outstanding rows determine whether an explicit queue can pass. Native RPC completion is not a correlated answer: an ask stays owed until its `answer:<root_id>` message is recorded.

## 2. Scope creation, generation stop and the sole population reader

```mermaid
flowchart TB
    L["Runtime.launch / _attach<br/>channels.spawn with scoped spawner"]
    G["spawn_in_transient_scope<br/>Popen gated Python child with setsid<br/>native exec waits for one gate byte"]
    SUB["Subscribe to unprivileged system D-Bus JobRemoved<br/>before sudo -n /usr/bin/busctl --system StartTransientUnit"]
    UNIT["StartTransientUnit(scope, fail)<br/>Slice = engine-room.slice; PIDs = gated child pid<br/>CollectMode = inactive-or-failed"]
    JOB["Match returned job path; await JobRemoved result = done<br/>no polling or busctl timeout"]
    ATTEST["read_attested_run_scope from /proc/pid/cgroup<br/>require exact parent slice and scope suffix<br/>then release exec gate"]
    REC[("sessions.record_process in engine.sqlite3<br/>whole process witness + attested run_scope")]
    STOP["Runtime.close or admitted replacement<br/>close_task.stop_generation: boot check + verified frontend pidfd"]
    READ["census.scope_emptied: initial stop population read<br/>emptied / populated / not_known<br/>ENOENT or ENODEV with parent present -> emptied; other errno -> not_known"]
    TERM["Frontend pidfd SIGTERM; await up to 10 s<br/>then read scope again"]
    KILL["If still needed: one KillUnit of the final run_scope .scope segment<br/>sudo -n /usr/bin/busctl --system call ... KillUnit ssi &lt;unit&gt; all 9 via asyncio.to_thread<br/>SIGKILL remaining verified frontend<br/>await pidfd + cgroup.events epoll, up to 10 s"]
    FAIL["Any KillUnit failure: busctl error text not read<br/>census.scope_emptied on the recorded run_scope decides<br/>emptied -> existing success path; populated / not_known -> scope_stop_failed / scope_kill_refused"]
    FINAL["Re-read via census.scope_emptied after each wait<br/>require frontend gone and scope emptied for success"]
    ANSWER["Return already_absent / orphans_ended / scope_stop_failed / not_known / close_stuck<br/>no lifecycle-state writes"]
    EXIT["Native.exited<br/>verified process exit + successful stdout/stderr readers + pgrp ESRCH"]
    DREAD["census.scope_emptied: separate drain-time call<br/>same sole population rule, not the actuator's result"]
    DRAIN["sessions.record_drained<br/>only when readers succeeded and scope_emptied says emptied"]
    L --> G --> SUB --> UNIT --> JOB --> ATTEST --> REC
    REC --> STOP --> READ
    READ -->|"not_known, or emptied with no live frontend"| ANSWER
    READ -->|"otherwise; SIGTERM only if frontend alive"| TERM --> FINAL
    FINAL -->|"frontend gone and scope emptied, or population not_known"| ANSWER
    FINAL -->|"still populated or frontend alive after TERM"| KILL
    KILL -->|"KillUnit failure"| FAIL --> ANSWER
    KILL -->|"success; wait via add_reader"| FINAL
    FINAL -->|"still populated or frontend alive after KILL"| ANSWER
    REC --> EXIT --> DREAD
    DREAD -->|"emptied"| DRAIN
```

Scope setup failure before gate release kills and reaps the gated child, and marks `before_process_ran=True`. Only after the systemd job is `done` and `/proc/<pid>/cgroup` attests placement can native exec proceed; `sessions.record_process` subsequently stores the witness and `run_scope`. The scope contains descendants too and can retain a host started there before containment activation and that host's later unscoped Claude children. Scope population is not proof that every member belongs to the intended Neon generation.

`census.scope_emptied` is the one population rule: unreadable boot identity, invalid scope path, malformed population data, or any `cgroup.events` read error other than `ENOENT`/`ENODEV` remains `not_known`. `ENOENT` or `ENODEV` proves empty only with its immediate parent present; a missing parent or a failed parent check is `not_known`. No `cgroup.procs` scan or service-health guess supplies an alternate answer. `close_task._await_scope_emptied` subscribes to `cgroup.events` with epoll integrated through `loop.add_reader`; waits yield the shared host loop, and `ENOENT`/`ENODEV` from `os.open`, `pread` or `epoll` defer to `census.scope_emptied` instead of returning `not_known` directly (any other `OSError` stays `not_known`). The escalation is one systemd `KillUnit` on the final `.scope` segment of the recorded `run_scope`, run off the listener loop with `asyncio.to_thread` as `sudo -n /usr/bin/busctl --system call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager KillUnit ssi <unit> all 9` with zero `--timeout`. After any `KillUnit` failure the busctl error text is not read: `census.scope_emptied` on the recorded `run_scope` is the only fact that chooses; `emptied` takes the existing success path, and `populated` or `not_known` returns the known refusal `status=scope_stop_failed`, `code=scope_kill_refused`.

Stop success is not a drain receipt. `Native.exited` waits for process exit and both output readers, requires the process group to be absent and the recorded scope to be emptied, then calls `sessions.record_drained`. Reader failure withholds that write. `Runtime._attach` clears the prior `run_scope` only after proved drain and while `close_requested_at IS NULL`, before recording the new generation's scope.

**Accepted close baseline `01c60d583`:** Ordinary close is an everyday park through `oc_seat.park_session` / the sole `sessions.park` writer, and closing `sessions.stop` uses that writer. Its stored `park_stop_owed` obligation reuses the same stop until `drained_generation` reaches `parked_generation`. Transcript conflicts invoke the same generation actuator without writing the close flag. This does not change `Runtime.close`, scope creation, the `KillUnit` escalation, `census.scope_emptied` or final drain ownership. See [host core](opc-host-core.md) for the separate host warm-handoff sequence.

## 3. Verified ground truth & retired legacy Neon host paths

- **Landed H2, H4, H7 & `[ap:AOSNVP]` Item 1A / Item 2 seams:** `scripts/engine/neon_gate/{schema,store}.py` (`set_gate`, `require_open`), `scripts/oc_neon_switch.py`, `scripts/engine/alloc/fillers.py` (`X1`), `scripts/claude_headless/antigravity.py` (always-materialized private `hooks.json` with `PreInvocation` + `PreToolUse`, resolved-path `--add-dir` via `build_launch` and `_call_builder`, conversation-scoped `sessions.record_transcript_path` CAS + per-generation memo, R2 synchronous `live.closing = True` + keyed `_conflict_stop_tasks` + `await_hook_threads`), `scripts/claude_headless/host.py` (`Host.drain_and_exit` excluding `sess.closing` from `known_streams`), `config/native_surface.toml` (`--add-dir` consumed), and `scripts/engine/state/sessions.py` (`record_output` committed-close error-reply fence from Item 2 at `a60a642a0`).
- **Tolerated operational boundaries (`[ap:T4PUTX]` §6):** best-effort `asyncio.sleep(0)` scheduling courtesy before conflict `SIGTERM` (no peer-receipt barrier); in-flight pre-fix warm-adopted generations keep `transcript_path = NULL` until a new generation or close; unobserved `Runtime._attach(live_replacement=True)` `-32603` error reply (`close_requested_at IS NULL`); benign `watermark_not_advanced` warning on duplicate live-fork `PreInvocation`.
- **Neon background ban (`scripts/background_seat_policy.py`):** enforced on every Neon start before launch (`neon_forbidden_for_background`).
- **Dan Cut 6 (`[ap:CDRNX9]`):** no per-command Neon tool wrapper in `engine-room-tools.slice` and no fabricated Neon interrupt; session-level `run_scope` in `engine-room.slice` stays.
- **Removed/retired:** CQ-3 external-`cwd` hook bailout in `_materialize_workspace_hooks`, `host.sqlite3` `meta['lifecycle.neon_gate']`, all 10 legacy `agy_*` tables in `host.sqlite3`, host-assisted Neon native restore/tombstones (`[ap:HAOAN5]`), and raw Antigravity backup/archive scope (`[ap:TNKX15]`).
