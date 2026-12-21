# Claude host sessions: launch carriers, stdio channels, adoption, close, and recovery doors

**Beacon tag:** `opc-claude-host-sessions`.
**Related diagrams:** [host core](opc-host-core.md) (`opc-host-core`), [host store](opc-host-store.md) (`opc-host-store`), [agents and prompts](opc-agents-prompts.md) (`opc-agents-prompts`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/claude_headless/{host,launch,manager,seat_prompt,adoption,census,channels,close_task,controls}.py`, `scripts/claude_manager_headless.py`, `scripts/oc_session_recover.py`, `scripts/oc_unbog.py`, `docs/c7-recovery-doors.md`; includes Wave 30 H6 `af075771f`, H7 delete-guard denial notice, Dan's `[ap:U2PV19]` retirement of Manager native subagents, and `[ap:AOSNVP]` Item 1B Claude `UserPromptSubmit` hook registration and event-aware `hook_response`).
**Lifecycle:** KCOMXG rev 5 replaces inherited host placement with the operation's systemd instance on the accepted close baseline `01c60d583`. This source diagram does not claim live activation.
**Output commit contract:** `[ap:D6Q8XM]` rev 3 keeps one durable cursor: facts and named acts commit their frame ends; successful EOF commits any uncommitted final end before drain. This source view does not claim live activation.

**Lifecycle After:** [ap:40QKKD] rev 3 adds `activity_at` to that same argument-
based commit decision. State version 16 records running or stopped, monotonic
activity and the generation our own stop ended; no transcript-tail reader is
added to the closing loop.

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
        CLOSE["close_task.py::stop_generation(reason='close' or 'replace')<br/>verified frontend pidfd + same captured witness into both off-loop by_binding scans<br/>boot differs: already_absent before census<br/>10 s SIGTERM grace -> SIGKILL + 10 s grace<br/>remaining unreadable candidates: not_known / proc_entries_unreadable<br/>scoped stop retains KillUnit; writes no close flag or drained_generation"]
        WARM["Host.begin_shutdown / drain_and_exit<br/>host-main SIGTERM drains started frames without stopping native children<br/>records known non-closing live streams in restart_drained_streams<br/>host process exits; no session drained_generation write"]
        OUT["NativeSession.stdout tails the committed spool cursor<br/>complete live assistant and user frames use engine timestamp; result uses written_at<br/>record_output(activity_at) writes monotonic last_activity_at through the existing CAS<br/>commit iff a non-offset fact argument or existing named outside act is present<br/>control answers and first get_settings confirm_model keep their commits<br/>token deltas and thinking ticks do not write; absent timestamps have no fallback<br/>successful EOF commits the final end; ended-spool replay writes no new activity"]
    end

    ESTATE[("engine.sqlite3 · sessions · state version 16<br/>read_offset · context facts · model<br/>live_state · last_activity_at · stop_act_generation")]

    subgraph REC["Adoption, Census, and Recovery (adoption.py · census.py · oc_session_recover.py)"]
        ADOPT["adoption.py::adopt_all() / takeover()<br/>reads open/undrained rows from engine.sqlite3 + I-9 /proc<br/>restart_record.adopted_drained_streams supplies input permission<br/>reattaches FIFOs at read_offset; not known stays uncertain"]
        CENS["census.py (pure /proc + /sys/fs/cgroup)<br/>by_binding owns candidacy: exact CC_CONTEXT execution + generation pair<br/>not a candidate only if parsed start_ticks &lt; passed same-boot integer pid_start<br/>no environ read for excluded processes; no cgroup test<br/>oc-mem children keep the pair and stay candidates<br/>remaining unreadable stat or environ: unknown_proc_entries"]
        SRECOV["60-second recovery timer reads Room.wake_candidates<br/>act-ended plus due mail: ordinary resume, no X20<br/>crash plus owed work or due mail: existing X20 one-shot recovery<br/>SO_PEERPIDFD and drain proof preserved"]
    end

    COMP --> BLD --> CHAN
    BOOT -. "operator cold bootstrap" .-> BLD
    CHAN --> HOOK & CTRL & CLOSE
    CHAN --> OUT
    OUT -->|"sessions.record_output, one transaction per durable frame, plus the uncommitted final end"| ESTATE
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
| Output projection and commit | `NativeSession.stdout`, `_project_frame`, `_record_output_commit`, `_apply_initial_settings_reply`, `_drain_spool_file_to_eof`, `sessions.record_output` | The decision uses the actual non-offset fact arguments, including `activity_at`, or the unchanged outside-act list. Live assistant and user frames use engine timestamps; result uses `written_at`. Missing times have no fallback. Token deltas and thinking ticks do not commit. Named control and settings acts still commit their frame; successful EOF commits the final cursor. Replay carries no activity. Reader or commit failure withholds drain. |
| Warm restart adoption | `host.py`, `adoption.py`, `restart_record.py`, `channels.py` | The driver signals the verified host main only, including the first Popen-to-template cutover. Outgoing host drains frames and Neon hook work and records known non-closing live streams on the stopping operation. The successor reads that passed operation id and stream evidence, checking new_host witness only when populated, then starts I/O, binds and notifies READY=1. Parent captures the instance MainPID witness after notify, before completion. Session `drained_generation` is not host drain. |
| Generation stop | `close_task.py::stop_generation`, `census.by_binding` | Adapters pass the witness they already hold: ordinary stop reads its row once, resume saves `g_witness` before `next_generation` clears the row, and spawn cleanup uses `process.proof`. `stop_generation` passes that same `pid_start` and witness `boot_id` into both unscoped scans, without substituting `recorded_boot_id`. `by_binding` alone excludes parsed `start_ticks < pid_start` when the integer floor is from the current kernel boot, before reading environ. Equal ticks, a missing or unusable floor, and remaining unreadable stat or environ stay candidates or `unknown_proc_entries`; a non-empty unknown list returns `not_known` / `proc_entries_unreadable`. No cgroup test: `oc-mem-*` descendants keep exact environment membership. Hold verified pidfds through SIGTERM and SIGKILL waits. An empty unknown list with the population gone yields `already_absent` or `orphans_ended`; these remain the only seat-close successes. Scoped teardown retains KCOMXG's KillUnit. Do not write the close flag or drain receipt. This is not warm-host shutdown. |
| Stop cause and final drain | `sessions.mark_stopped`, `NativeSession.exited`, `_drain_spool_file_to_eof` | The act stop commits before waiting for passing writes and invoking the actuator. Spawn touches activity and returns `stop_requested = ended_by_act`. Drain still requires verified exit and successful readers; ended-spool replay does not manufacture activity. |
| Cold recovery doors | `claude_manager_headless.py`, `docs/c7-recovery-doors.md` | Verbatim Claude Desktop / plain WSL paste-in blocks printed before C7 step 3 for cold Manager launch (case 4) or rollback. |

**Closing look:** `job:oc-lifecycle` reads I-9, the native turn and only the stored activity fact. Mid-turn sessions are kept; overdue unknown turns go to the Desk. The existing stop actuator, witness census and drain writer are unchanged. A stopped session resumes on mail unless it is purged. The shared start and host handoff sequence is in [host core](opc-host-core.md).
