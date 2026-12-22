# Neon host: H2 `neon_gate`, `antigravity.py` ACP runtime (`H4`/`H7`), hooks, `engine_session_id`, and wire spool

**Beacon tags:** `opc-neon-host`, `opc-host-store`.
**Related diagrams:** [host store](opc-host-store.md) (`opc-host-store`), [host core](opc-host-core.md) (`opc-host-core`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-trim`).
**Status:** Replaced whole against `[ap:AOSNVP]` Item 1A + integrated Item 2 (`a60a642a0`) source (`scripts/engine/neon_gate/{schema,store}.py`, `scripts/oc_neon_switch.py`, `scripts/claude_headless/{antigravity,host,agy_hooks,agy_delivery,close_task}.py`, `config/native_surface.toml`, `scripts/engine/alloc/fillers.py` `X1`, `scripts/engine/state/sessions.py`, `scripts/agy_records.py`; `H2`, `H4 C2a/C2b`, `H7` delete-guard denial sender & `call_id`, Dan `[ap:TNKX15]`, `[ap:HAOAN5]`, Cut 6 `[ap:CDRNX9]`, `[ap:AOSNVP]` Item 1A and Item 2 applied), and updated under `[ap:88JSZE]` rev 3 (re-veto pass `[ap:JFUDVI]`, Tower `[ap:3XDB0F]`) + R-01 (`[ap:0LGGXV]`): shared open-phase `Host.truncate_superseded_stdout` (`live_state == 'running'`) delegated off-loop via `host.run_db` across Neon `Runtime._attach`, `Native.exited` (`completed=True`) and `adoption.start` (`Room.running_sessions`), preserving replay spools and generation `queue.json` / `retained/`.
**Lifecycle:** KCOMXG rev 5 replaces kill-file escalation with off-loop KillUnit and extends the sole population rule to ENODEV, on the accepted close baseline `01c60d583`. Context edges from `8dca464c6` are retained. This source diagram does not claim live activation.

**Stop path After:** locked [ap:4OSGL7] rev 3 (lock [ap:RHRGEO]) adds Core state step 18 `session_stop_receipts` (state version 18, writer floor 18 / reader floor 17). No Neon protocol field, native writer bookkeeping or arm queue is added: an exact Neon self-close (`after_turn`) arms the current-generation message-row set in the admitted Core stop transaction; `record_output` counts exact raw replies before the existing suppression fence and returns the ready stop ID and original target descriptor to the independent actuator. Source, not live activation.

The current lifecycle contract is [ap:40QKKD] rev 8 with Part C [ap:9GJKVO] rev 2 and locked stop path [ap:4OSGL7] rev 3: state version 18 (writer floor 18 / reader floor 17), one activity fact, one act-stop cause, stop receipts and resume on mail. Scope creation, stop actuation, successful reader EOF and drain ownership are unchanged.

Each Neon generation is one `agy acp --process-per-session` process in its recorded transient scope under `engine-room.slice`. Room is the sole managed-state reader; the host has no parallel session cache. ACP wire frames remain in `run_dir/g<gen>/stdout.bin`, with retained tool bodies and the existing prompt snapshot. The native `transcript_full.jsonl`, conversation database and annotations keep their purge-only ownership. Private workspace hooks, the exact conversation-id transcript-path CAS, same-file spelling acceptance and conflict-stop actuator are unchanged. Late error effects read `ended_by_act` or `purged`, not retired park or close columns.

## 1. H2 `neon_gate`, transient scope execution (`H4`/`H7`), hooks, `I-12` delivery, and stores

```mermaid
flowchart TB
    subgraph GATE["H2 Start Gate · engine/neon_gate/{schema,store}.py + scripts/oc_neon_switch.py"]
        OP["I-3 Operator Act (role:primary | role:allocator)<br/>oc.sh neon_switch (gate / drain / status / check)<br/>writes set_gate(state='open'|'closed', version CAS)"]
        APP["Dan door plus attested app:oc-manager-app<br/>act open_neon_gate"]
        LOGIN["status observed and used<br/>before Store.write opens"]
        WRITE["set_gate write<br/>running_sessions, then CAS<br/>status is not called here"]
        NG[("engine.sqlite3 · neon_gate (v1)<br/>singleton row id=1: state · set_at · set_by · version<br/>(zero legacy account/reason/epoch cols · zero host.sqlite3 meta key)")]
        REQ["engine.neon_gate.require_open(store, tx)<br/>enforced by F3 X1 gate & antigravity.py launch/resume<br/>display readers: Room.neon_gate · Runtime.neon_gate · Runtime.health"]
    end

    subgraph RUNTIME["Neon ACP Host Core · scripts/claude_headless/{antigravity,host,agy_hooks}.py"]
        LAUNCH["Runtime.launch / fork / _attach<br/>_materialize_workspace_hooks: ALWAYS writes private workspace/.agents/hooks.json<br/>(PreInvocation flat handler + PreToolUse run_command; never writes into external cwd)<br/>resolved eff_cwd != resolved private_ws -> build_launch appends --add-dir &lt;private_ws&gt;<br/>spawns transient scope under engine-room.slice via sudo -n /usr/bin/busctl --system StartTransientUnit"]
        HOOKS["Runtime._handle_hook<br/>verify execution, generation and binding; track active hook events across both executors<br/>same conversation: validate transcript path; host.run_db Core CAS with typed SQLite lock retry<br/>PreToolUse delete-guard runs on host-db; local DeliveryQueue stays on neon-hook (zero engine_store calls)<br/>child conversation keeps delete-guard without rewriting the parent path<br/>confirmed conflict: synchronous closing mark and existing keyed generation actuator"]
        SEND["Native.send: overlapping ACP steering; explicit queues wait for outstanding replies; refuses reader_failed<br/>Native.stdout -> two-phase frame projection; fsync + record_output on host-db max_workers=1<br/>live tool_call, tool_call_update, request_permission and prompt replies carry activity_at<br/>ACP has no engine time: live projection wall time; replay carries no activity; chunks do zero fsync or SQLite<br/>typed SQLITE_BUSY/LOCKED retries in asyncio off-worker until clear or host.stopping<br/>fatal reader_error surfaces in health().reader_errors, fails pending RPCs and refuses send/rpc<br/>ended_by_act or purged suppresses late error effects; exact native request fences remain<br/>deferred stop receipt: raw neon_replies for armed exact IDs counted before semantic suppression; completion commits with output cursor"]
        STOP["Runtime.close / explicitly named Runtime.drain / conflict stop<br/>-> close_task.stop_generation(reason='close')<br/>admitted live replacement uses reason='replace'<br/>stop receipt ID + original generation witness; no old-generation request acquiring successor witness<br/>pidfd SIGTERM -> KillUnit of recorded scope unit (off listener loop) + remaining frontend SIGKILL<br/>any KillUnit failure: census.scope_emptied decides -> emptied existing success, else scope_stop_failed / scope_kill_refused<br/>attempts/observed outcomes via record_stop_actuation; returns result; writes no close flag or drained_generation"]
        ARM["Exact self-close after_turn: Core stop transaction reads current-generation messages rows<br/>passed_to, generation, state passing/passed/not known, native_id present, replied_at NULL<br/>arms immutable S in receipt boundary_json via record_stop_actuation; close RPC only acknowledges; no abort"]
        READY["record_output positive transition<br/>ready stop ID + original target descriptor"]
        TASK["independent actuator task<br/>no subscription or reread"]
        WARM["Host.drain_and_exit: separate warm-host handoff<br/>await started frames and await_hook_threads, without deadline<br/>exclude sess.closing from known_streams; mark stopping operation<br/>leave native generations running; no generation stop"]
    end

    subgraph STORES["One State Store, Host run_dir, and Antigravity Native Store"]
        EDB[("engine.sqlite3 · state version 18 (writer 18 / reader 17)<br/>live_state · last_activity_at · stop_act_generation<br/>process witness · generation · native id · transcript path · run scope<br/>read_offset and context facts; retired six columns stay NULL<br/>session_stop_receipts (Core step 18): admission, arm S, completion, attempts, result")]
        RDIR["Host run_dir (sessions.run_dir)<br/>system-prompt.txt · g&lt;gen&gt;/stdout.bin (ACP wire spool: open-phase zeroed by Host, final root by F2) · g&lt;gen&gt;/native-acp.log<br/>workspace/.agents/hooks.json (always materialized privately) · g&lt;gen&gt;/queue.json · g&lt;gen&gt;/retained/&lt;tool_call_id&gt; (kept until F2)"]
        NATIVE["Antigravity native store (~/.gemini/antigravity-cli/)<br/>brain/&lt;cid&gt;/.system_generated/logs/transcript_full.jsonl<br/>conversations/&lt;cid&gt;.db{,-wal,-shm} · annotations/&lt;cid&gt;.pbtxt<br/>read via sessions.transcript_path by pure agy_records.py -> archive.sqlite3<br/>F2 purge-only (ZERO .tar.gz · ZERO host-assisted restore [ap:TNKX15])"]
    end

    OP --> WRITE
    APP --> LOGIN --> WRITE -->|"Store.write('neon_gate')"| NG --> REQ
    REQ -->|"must be open"| LAUNCH
    LAUNCH -->|"engine.state.sessions.*"| EDB
    HOOKS -->|"sessions.record_transcript_path CAS & PreToolUse denial notice"| EDB
    SEND -->|"sessions.record_output"| EDB
    ARM -->|"record_stop_actuation: boundary_json exact S"| EDB
    SEND -->|"positive collecting-to-ended transition"| READY --> TASK --> STOP
    EDB -->|"recorded generation, process witness and run_scope"| STOP
    LAUNCH -. "ACP wire I/O & hooks.json" .-> RDIR
    SEND -. "ACP wire spool append" .-> RDIR
    LAUNCH -. "session/new|fork|resume|load" .-> NATIVE
    NATIVE -. "agy_hooks.py stdin callback" .-> HOOKS
```
One closing loop reads the native turn and the stored activity. Token chunks,
thinking chunks, usage-only updates and replayed load frames are not activity.

```mermaid
flowchart LR
    LOOP["job:oc-lifecycle"] --> TURN["Room._neon_turn (session-level) and stored last_activity_at"]
    TURN -->|"prompt open"| KEEP["keep running"]
    TURN -->|"unknown past role limit"| DESK["one keyed Desk ask"]
    TURN -->|"idle past role limit"| STOP["stop_session: act mark, then generation stop"]
    STOP --> EXIT["Native.exited"] --> DRAIN["sessions.record_drained on host-db; typed SQLite lock retry until clear or host.stopping<br/>monotonic drained_generation after readers + _prove_neon_drain (pgrp + scope); wakes Room watch;<br/>when completed is True -> off-loop host.run_db(Host.truncate_superseded_stdout)"]
    RETRY["act-stopped undrained row observed alive"] --> RUN["reconcile running; preserve act cause"] --> LOOP
    MAIL["due mail to stopped generation"] --> NEXT["next_generation: drain proof, X1 admission, running, clear cause (preserves drained_generation, prior spool/offset)"]
    PROCESS["record_process: spawn touches activity, publishes successor spool<br/>stop_requested = ended_by_act; if published and not stop_requested after start_io<br/>-> off-loop host.run_db(Host.truncate_superseded_stdout) (live_state=='running', excludes replay spool, keeps queue/retained)"] --> STOP
    REP["sessions.record_output on host-db; real process=None replay for non-resident live_replacement<br/>messages.replied_at / reply_error; fences post-act-stop error frames on passed rows"] --> INPUT["Room.neon_input_turn(message_id) (per-input, beside opencode_input_turn)<br/>1. replied_at -> turn_ended(succeeded|failed)<br/>2. drained_generation >= msg.generation -> turn_ended(ended_without_reply)<br/>3. undrained same gen -> off-snapshot read_process: turn_open | not_known"]
    DRAIN --> INPUT
```


An ACP `session/prompt` sent during a running turn natively steers that turn at its next model step. Mail's stored `delivery` chooses this supported path or an explicit queue hold; native queue priority is not fabricated. An older waiting queue does not block a later steer. Passing writes remain serialized, uncertain deliveries remain held, and the first-input gate remains in force.

A superseded prompt RPC can resolve before the running turn finishes. `Native._project_frame` records each exact request id through `sessions.record_output`; only the remaining outstanding rows determine whether an explicit queue can pass. Native RPC completion is not a correlated answer: an ask stays owed until its `answer:<root_id>` message is recorded.

For a deferred stop receipt, the armed exact S is the conservative claim/correlation set from the current-generation `messages` rows (`passed_to`, `generation`, `state IN ('passing','passed','not known')`, `native_id IS NOT NULL`, `replied_at IS NULL`), committed with the receipt and act-stop mark in one Core transaction. `record_output` passes raw `(native_id, replied_at, reply_error)` to `sessions.record_stop_actuation` before the message-update suppression branch; `completion_json` becomes `ended` only when S is nonempty and every member has a raw reply, and an actual error is an observed native end, not successful confirmation. No Neon protocol field, native writer bookkeeping, arm queue or byte-position test is added.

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
    STOP["Runtime.close, admitted replacement, conflict or named drain<br/>close_task.stop_generation: boot check + verified frontend pidfd<br/>stop receipt ID + original generation witness; generation-qualified fallback"]
    READ["census.scope_emptied: initial stop population read<br/>emptied / populated / not_known<br/>ENOENT or ENODEV with parent present -> emptied; other errno -> not_known"]
    TERM["Frontend pidfd SIGTERM; await up to 10 s<br/>then read scope again"]
    KILL["If still needed: one KillUnit of the final run_scope .scope segment<br/>sudo -n /usr/bin/busctl --system call ... KillUnit ssi &lt;unit&gt; all 9 via asyncio.to_thread<br/>SIGKILL remaining verified frontend<br/>await pidfd + cgroup.events epoll, up to 10 s"]
    FAIL["Any KillUnit failure: busctl error text not read<br/>census.scope_emptied on the recorded run_scope decides<br/>emptied -> existing success path; populated / not_known -> scope_stop_failed / scope_kill_refused"]
    FINAL["Re-read via census.scope_emptied after each wait<br/>require frontend gone and scope emptied for success"]
    ANSWER["Return already_absent / orphans_ended / scope_stop_failed / not_known / close_stuck<br/>actual attempts/outcomes in stop receipt via record_stop_actuation<br/>no lifecycle-state writes"]
    EXIT["Native.exited<br/>verified process exit + successful stdout/stderr readers"]
    DREAD["_prove_neon_drain: sole helper shared with Runtime._attach non-resident live_replacement<br/>pgrp ESRCH + census.scope_emptied == emptied; not the actuator's result"]
    DRAIN["sessions.record_drained on host-db; typed SQLite lock retry until clear or host.stopping<br/>only when readers succeeded and _prove_neon_drain proved empty"]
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
    DREAD -->|"proved"| DRAIN
```

Scope setup failure before gate release kills and reaps the gated child, and marks `before_process_ran=True`. Only after the systemd job is `done` and `/proc/<pid>/cgroup` attests placement can native exec proceed; `sessions.record_process` subsequently stores the witness and `run_scope`. The scope contains descendants too and can retain a host started there before containment activation and that host's later unscoped Claude children. Scope population is not proof that every member belongs to the intended Neon generation.

`census.scope_emptied` is the one population rule: unreadable boot identity, invalid scope path, malformed population data, or any `cgroup.events` read error other than `ENOENT`/`ENODEV` remains `not_known`. `ENOENT` or `ENODEV` proves empty only with its immediate parent present; a missing parent or a failed parent check is `not_known`. No `cgroup.procs` scan or service-health guess supplies an alternate answer. `close_task._await_scope_emptied` subscribes to `cgroup.events` with epoll integrated through `loop.add_reader`; waits yield the shared host loop, and `ENOENT`/`ENODEV` from `os.open`, `pread` or `epoll` defer to `census.scope_emptied` instead of returning `not_known` directly (any other `OSError` stays `not_known`). The escalation is one systemd `KillUnit` on the final `.scope` segment of the recorded `run_scope`, run off the listener loop with `asyncio.to_thread` as `sudo -n /usr/bin/busctl --system call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager KillUnit ssi <unit> all 9` with zero `--timeout`. After any `KillUnit` failure the busctl error text is not read: `census.scope_emptied` on the recorded `run_scope` is the only fact that chooses; `emptied` takes the existing success path, and `populated` or `not_known` returns the known refusal `status=scope_stop_failed`, `code=scope_kill_refused`.

Stop success is not a drain receipt. `Native.exited` waits for process exit and both output readers, then verifies `_prove_neon_drain` (absent process group and emptied recorded scope). The same helper serves `Runtime._attach`'s existing non-resident `live_replacement` branch alongside real `process=None` frame replay in `_drain_spool_file_to_eof`; after `record_drained` commits there, `Runtime._attach` delegates off-loop via `host.run_db` to `Host.truncate_superseded_stdout`. Exit commits `sessions.record_drained` on the sole `host-db` worker, retrying typed `sqlite_errors.is_sqlite_locked` in asyncio until cleared or `host.stopping`; when `completed is True`, it delegates outside that transaction via `host.run_db` to `Host.truncate_superseded_stdout`. Non-transient reader failure withholds that write. The next generation clears the prior scope only with its existing drain proof (`clear_run_scope_after_drain`). A process spawned after our stop act is stopped again when `record_process.stop_requested` reports the stored cause; otherwise after `published and not stop_requested` + `session.start_io()` (before optional `setup_acp` waits), `Runtime._attach` delegates off-loop via `host.run_db` to `Host.truncate_superseded_stdout`, as does `adoption.start` via `Room.running_sessions(engine='antigravity', live=False)`. `Host.truncate_superseded_stdout` requires `live_state == 'running'`, protects current/replay `sessions.spool` and generation `g<gen>/queue.json` & `g<gen>/retained/`, and leaves stopped sessions' older stdout until resume or F2 purge (*Tolerated*).

**One stop door:** ordinary closes and closing cards record `mark_stopped(cause='act')` and its `session_stop_receipts` admission; an exact self-close (`after_turn`) returns deferred from the arm already committed in Core instead of synchronously signalling. The reconciler's observed disappearance (`job:oc-lifecycle` Phase 1, sole writer) writes no cause. Transcript conflicts keep their existing generation actuator. No new population reader, timer, confirmation machinery, second `mark_stopped` writer or second drain trigger is added. See [host core](opc-host-core.md) for the separate warm-host handoff.

**Stop receipts and deferred self-close:** locked stop path rev 3 adds Core `session_stop_receipts` at state step 18 (writer floor 18, reader floor 17) with `sessions._record_stop` as admission SQL owner and `sessions.record_stop_actuation` as the sole arming/completion/effect writer. An exact Neon self-close records the accepted Core stop and the arm S in that same transaction; the close RPC only acknowledges it and performs no abort. `record_output` commits positive completion with the durable output cursor and returns the ready stop ID and original target descriptor to the existing independent actuator task (never awaited by the stdout reader; no action subscription, startup ready scan, adoption restoration or unfinished-attempt replay). That task settles passing writes outside the reader, sets ordinary resident `closing` at actual actuation and calls the same `stop_generation` with the original target descriptor and generation witness; it never fetches a successor row's witness. A host exit may lose the ready notification; existing reconcile and Rule C idle eviction remain. Residual: an error already consumed under an earlier act-stop can leave `replied_at` NULL, and a selected member refused after the snapshot may never reply; that receipt can remain `collecting` until existing reconcile and idle eviction (the tolerated unreplying-member line). No earlier-spool/receipt scan, semantic-fence change or recovery loop is added. External close still interrupts under existing authority with its own receipt.

## 3. Verified ground truth & retired legacy Neon host paths

- **Landed H2, H4, H7 & `[ap:AOSNVP]` Item 1A / Item 2 seams:** `scripts/engine/neon_gate/{schema,store}.py` (`set_gate`, `require_open`), `scripts/oc_neon_switch.py`, `scripts/engine/alloc/fillers.py` (`X1`), `scripts/claude_headless/antigravity.py` (always-materialized private `hooks.json` with `PreInvocation` + `PreToolUse`, resolved-path `--add-dir` via `build_launch` and `_call_builder`, conversation-scoped `sessions.record_transcript_path` CAS + per-generation memo, R2 synchronous `live.closing = True` + keyed `_conflict_stop_tasks` + `await_hook_threads`), `scripts/claude_headless/host.py` (`Host.drain_and_exit` excluding `sess.closing` from `known_streams`), `config/native_surface.toml` (`--add-dir` consumed), and `scripts/engine/state/sessions.py` (`record_output` committed-close error-reply fence from Item 2 at `a60a642a0`).
- **Tolerated operational boundaries:** the existing conflict-stop scheduling courtesy is not a receipt barrier; older adopted generations may lack a transcript path until their next generation. An unobserved live-replacement error and duplicate hook watermark warnings keep their existing handling. Lifecycle adds no alternate witness reader or confirmation machinery.
- **Neon background ban (`scripts/background_seat_policy.py`):** enforced on every Neon start before launch (`neon_forbidden_for_background`).
- **Dan Cut 6 (`[ap:CDRNX9]`):** no per-command Neon tool wrapper in `engine-room-tools.slice` and no fabricated Neon interrupt; session-level `run_scope` in `engine-room.slice` stays.
- **Removed/retired:** CQ-3 external-`cwd` hook bailout in `_materialize_workspace_hooks`, `host.sqlite3` `meta['lifecycle.neon_gate']`, all 10 legacy `agy_*` tables in `host.sqlite3`, host-assisted Neon native restore/tombstones (`[ap:HAOAN5]`), and raw Antigravity backup/archive scope (`[ap:TNKX15]`).
