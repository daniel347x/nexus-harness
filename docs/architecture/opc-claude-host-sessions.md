# Claude host sessions: launch carriers, stdio channels, adoption, close, and recovery doors

**Beacon tag:** `opc-claude-host-sessions`.
**Related diagrams:** [host core](opc-host-core.md) (`opc-host-core`), [host store](opc-host-store.md) (`opc-host-store`), [agents and prompts](opc-agents-prompts.md) (`opc-agents-prompts`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/claude_headless/{host,launch,manager,seat_prompt,adoption,census,channels,close_task,controls}.py`, `scripts/claude_manager_headless.py`, `scripts/oc_session_recover.py`, `scripts/oc_unbog.py`, `docs/c7-recovery-doors.md`; includes Wave 30 H6 `af075771f`, H7 delete-guard denial notice, Dan's `[ap:U2PV19]` retirement of Manager native subagents, and `[ap:AOSNVP]` Item 1B Claude `UserPromptSubmit` hook registration and event-aware `hook_response`).
**Lifecycle:** KCOMXG rev 5 replaces inherited host placement with the operation's systemd instance on the accepted close baseline `01c60d583`. This source diagram does not claim live activation.
**Before touch-up (`107ca54fe`, [ap:D6Q8XM] Tower [ap:2WL073]):** adds the existing stdout output-commit seam (`OUT` → `ESTATE`); current behavior only, no change.

Each live Claude Code generation inside the host is a kernel-held child process bound to one `engine.sqlite3` `sessions` row (`id`, `generation`, `pid`, `pid_start`, `boot_id`, `run_dir`, `transcript_path`, `prompt_source`). There is no Manager native-subagent definition and no host-side state cache: adoption, close, and recovery read `engine.sqlite3`, `host.sqlite3`, and Linux `/proc` + cgroup v2 directly. `host.INITIALIZE_HOOKS` registers both `PreToolUse` (`Bash|Grep|Glob`, `ROOT_SEARCH_HOOK`) and `UserPromptSubmit` (`USER_PROMPT_SUBMIT_HOOK`, omitting `matcher` on this non-tool event) so tool-less Claude generations report `transcript_path` before their first model call; `NativeSession._handle_hook_callback` records `sessions.transcript_path` via `sessions.record_transcript_path` (one value per session; the writer accepts the same path or, on a mismatch, the same file, so a cross-login resume's spelling through the shared `projects` link passes and the stored spelling never changes) and passes `hook_event` to event-aware `hook_response` (`{"decision": "block", "reason": ...}` on `UserPromptSubmit` denials, unchanged `hookSpecificOutput` `PreToolUse` `deny` on `PreToolUse` denials, `{}` when clean).

## 1. Launch, prompt-carrier pinning, FIFO stdio channels, hooks, and correlated controls (`a5ee68ab0`)

```mermaid
flowchart TB
    subgraph CARRIER["Prompt Carriers & Launch Build (launch.py · seat_prompt.py · manager.py)"]
        COMP["prompt_composer.py (4 Claude profiles)<br/>claude_quick_worker · claude_cast_worker · claude_conductor · claude_manager<br/>(zero Manager native-subagent definition)"]
        BLD["launch.py::build_launch()<br/>role_policy reads canonical seat_roles.toml keys (manager, manager_sub, ...) from claude-headless-roles.json<br/>checks seat_roles.manager_conversation_roles() for MANAGER_REQUEST_ENV, fork refusal & carried --forward-subagent-text<br/>writes run_dir/{prompt.md, settings.json, mcp.json}; output_tokens -> CLAUDE_CODE_MAX_OUTPUT_TOKENS<br/>sanitize_environment() strips runtime/harness & OPENCODE_PTY_HANDOFF<br/>resume/fork verifies prompt.md (and inherited agents.json if present) byte-equal"]
        BOOT["scripts/claude_manager_headless.py (case-4 cold bootstrap)<br/>docs/c7-recovery-doors.md (Door 1: start Manager · Door 2: rollback)"]
    end

    subgraph PROC["Kernel-Held Generation (channels.py · host.py · controls.py)"]
        CHAN["channels.py (Protocol channels: 1)<br/>stdin.fifo (zero-buffered) + stdout/stderr files + I-9 OS reads<br/>spawn() uses Popen(start_new_session=True), not cgroup placement<br/>Claude inherits oc-claude-host@id.service under engine-room.slice<br/>KillMode=process preserves warm children; run_scope is None"]
        HOOK["host.INITIALIZE_HOOKS: PreToolUse (Bash|Grep|Glob) + UserPromptSubmit (no matcher)<br/>_handle_hook_callback -> sessions.record_transcript_path (E1: same path or same file) +<br/>root-search & delete-guard (event-aware hook_response: block vs PreToolUse deny)"]
        CTRL["controls.py (correlated native controls)<br/>interrupt (interrupt_settlement) · effort (effort_matches)<br/>(in-place model switch removed -> new generation via seat resume)"]
        CLOSE["close_task.py::stop_generation(reason='close' or 'replace')<br/>verified frontend pidfd + census.by_binding exact generation population<br/>10 s SIGTERM grace -> SIGKILL + 10 s grace<br/>returns stop result; writes no close flag or drained_generation"]
        WARM["Host.begin_shutdown / drain_and_exit<br/>host-main SIGTERM drains started frames without stopping native children<br/>records known non-closing live streams in restart_drained_streams<br/>host process exits; no session drained_generation write"]
        OUT["NativeSession.stdout tails stdout.bin from the committed read_offset<br/>--include-partial-messages: token deltas and thinking ticks arrive as frames too<br/>every complete frame -> NativeSession._project_frame -> _record_output_commit:<br/>one Store.write('state') · sessions.record_output per frame, on the host loop<br/>(read_offset = frame end · context_* · Claude model clear · wire_refusal -> X13 · turn_ended -> idle_at)<br/>live control_request -> _handle_control_request; first get_settings reply -><br/>_apply_initial_settings_reply -> its own Store.write · sessions.confirm_model<br/>_drain_spool_file_to_eof replays an ended spool through the same projector, one commit per frame"]
    end

    ESTATE[("engine.sqlite3 · sessions<br/>read_offset · context_tokens/window/at · model · idle_at")]

    subgraph REC["Adoption, Census, and Recovery (adoption.py · census.py · oc_session_recover.py)"]
        ADOPT["adoption.py::adopt_all() / takeover()<br/>reads open/undrained rows from engine.sqlite3 + I-9 /proc<br/>restart_record.adopted_drained_streams supplies input permission<br/>reattaches FIFOs at read_offset; not known stays uncertain"]
        CENS["census.py (pure /proc + /sys/fs/cgroup)<br/>by_binding() · reap_defunct() · scope_emptied()"]
        SRECOV["oc_session_recover.py (oc-session-recover.{service,timer})<br/>job:oc-session-recover -> SO_PEERPIDFD recovery=True Host.resume"]
    end

    COMP --> BLD --> CHAN
    BOOT -. "operator cold bootstrap" .-> BLD
    CHAN --> HOOK & CTRL & CLOSE
    CHAN --> OUT
    OUT -->|"sessions.record_output, one transaction per frame"| ESTATE
    ESTATE -. "committed read_offset" .-> ADOPT
    CHAN -. "host warm handoff, not generation stop" .-> WARM
    WARM -. "operation id + recorded stream evidence" .-> ADOPT
    CENS --> ADOPT & CLOSE
    SRECOV --> CHAN
```

## 2. Session-carrier and lifecycle boundaries (`a5ee68ab0`)

| Boundary | Owning module(s) | Verified behavior |
|---|---|---|
| Fresh launch vs resume/fork | `launch.py::build_launch`, `host.py` | Fresh launch composes from published snapshot, resolves `role_policy` directly by canonical `config/seat_roles.toml` key (`manager`, `manager_sub`, etc.) in `config/claude-headless-roles.json`, checks `seat_roles.manager_conversation_roles()` for `MANAGER_REQUEST_ENV`, fork refusal, and carried `--forward-subagent-text`, and writes `run_dir/prompt.md`; resume and fork validate snapshot bytes (`prompt.md`, and inherited `agents.json` only if present on source) before spawning. |
| Hook registration & `transcript_path` | `host.py::USER_PROMPT_SUBMIT_HOOK`, `INITIALIZE_HOOKS`, `hook_response`, `NativeSession._handle_hook_callback` | `INITIALIZE_HOOKS` registers `UserPromptSubmit` (`transcript-path-guard`, no `matcher`, `timeout: 3600`) beside unchanged `PreToolUse` (`Bash\|Grep\|Glob`). `_handle_hook_callback` records `sessions.transcript_path` before the first model call on tool-less generations and passes `hook_event` to `hook_response` (`{"decision": "block", "reason": ...}` on a `UserPromptSubmit` session_id mismatch or a different or unreadable transcript file (a same-file spelling is accepted), unchanged `PreToolUse` `hookSpecificOutput` `deny` on `PreToolUse`, `{}` when clean). |
| One-shot sealed writer | `launch.py`, `host.py` (H6 `af075771f`) | Uses `output_tokens` and `one_shot_future` with single-source `writer_result` and direct `F1 X4` initialize read. |
| Host and Claude placement | `restart._default_spawn_host`, `oc-claude-host@.service`, `channels.spawn` | The held operation id names the instance and reaches `serve` through `--operation-id %i`. Systemd places the host under `engine-room.slice`, independent of caller containment. Claude children inherit that instance's cgroup; `start_new_session=True` changes the process session, not containment. No per-Claude scope is added. `KillMode=process` leaves them alive after host-main exit or a unit stop. |
| Output projection and commit | `NativeSession.stdout`, `NativeSession._project_frame`, `_record_output_commit`, `_apply_initial_settings_reply`, `_drain_spool_file_to_eof`, `sessions.record_output` | Every complete stdout frame is projected and then committed by its own `Store.write("state")` through `sessions.record_output`, with `read_offset` at that frame's end and the frame's context, model-clear, wire-refusal and turn-end facts. Because seats launch with `--include-partial-messages`, that includes token deltas and thinking ticks. A live `control_request` is answered first. The first `get_settings` reply confirms the model in its own `Store.write` (`sessions.confirm_model`). The commit runs synchronously on the host loop. An ended spool replays through the same projector with one commit per frame, and `record_drained` follows only after the replay succeeds. |
| Warm restart adoption | `host.py`, `adoption.py`, `restart_record.py`, `channels.py` | The driver signals the verified host main only, including the first Popen-to-template cutover. Outgoing host drains frames and Neon hook work and records known non-closing live streams on the stopping operation. The successor reads that passed operation id and stream evidence, checking new_host witness only when populated, then starts I/O, binds and notifies READY=1. Parent captures the instance MainPID witness after notify, before completion. Session `drained_generation` is not host drain. |
| Generation stop | `close_task.py::stop_generation`, `census.by_binding` | For unscoped Claude generations, open the verified frontend pidfd and discover own-UID processes with the exact execution and generation environment binding off-loop. Hold verified pidfds through SIGTERM and SIGKILL waits. Return `already_absent`, `orphans_ended`, `not_known` or `close_stuck`; do not write the close flag or drain receipt. This is not the warm-host shutdown path. |
| Close intent and final drain | `sessions.request_close`, `NativeSession.exited`, `_drain_spool_file_to_eof` | On current main, close intent is committed before waiting for passing writes and invoking the actuator. `NativeSession.exited` records drain only after verified process exit and successful output readers; ended nonresident generations must replay their spool successfully before drain is recorded. |
| Cold recovery doors | `claude_manager_headless.py`, `docs/c7-recovery-doors.md` | Verbatim Claude Desktop / plain WSL paste-in blocks printed before C7 step 3 for cold Manager launch (case 4) or rollback. |

**Close baseline:** Accepted `01c60d583` owns ordinary close through the sole `sessions.park(reason='everyday')` writer and the existing stop actuator. `park_stop_owed` compares stored parked and drained generations; no stop or drain owner is added here. Terminal close remains separate. The shared start and handoff sequence is in [host core](opc-host-core.md).
