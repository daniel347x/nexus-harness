# Claude host sessions: launch carriers, stdio channels, adoption, close, and recovery doors

**Beacon tag:** `opc-claude-host-sessions`.
**Related diagrams:** [host core](opc-host-core.md) (`opc-host-core`), [host store](opc-host-store.md) (`opc-host-store`), [agents and prompts](opc-agents-prompts.md) (`opc-agents-prompts`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/claude_headless/{host,launch,manager,seat_prompt,adoption,census,channels,close_task,controls}.py`, `scripts/claude_manager_headless.py`, `scripts/oc_session_recover.py`, `scripts/oc_unbog.py`, `docs/c7-recovery-doors.md`; includes Wave 30 H6 `af075771f`, H7 delete-guard denial notice, Dan's `[ap:U2PV19]` retirement of Manager native subagents, and `[ap:AOSNVP]` Item 1B Claude `UserPromptSubmit` hook registration and event-aware `hook_response`).

Each live Claude Code generation inside the host is a kernel-held child process bound to one `engine.sqlite3` `sessions` row (`id`, `generation`, `pid`, `pid_start`, `boot_id`, `run_dir`, `transcript_path`, `prompt_source`). There is no Manager native-subagent definition and no host-side state cache: adoption, close, and recovery read `engine.sqlite3`, `host.sqlite3`, and Linux `/proc` + cgroup v2 directly. `host.INITIALIZE_HOOKS` registers both `PreToolUse` (`Bash|Grep|Glob`, `ROOT_SEARCH_HOOK`) and `UserPromptSubmit` (`USER_PROMPT_SUBMIT_HOOK`, omitting `matcher` on this non-tool event) so tool-less Claude generations report `transcript_path` before their first model call; `NativeSession._handle_hook_callback` records `sessions.transcript_path` via `sessions.record_transcript_path` and passes `hook_event` to event-aware `hook_response` (`{"decision": "block", "reason": ...}` on `UserPromptSubmit` denials, unchanged `hookSpecificOutput` `PreToolUse` `deny` on `PreToolUse` denials, `{}` when clean).

## 1. Launch, prompt-carrier pinning, FIFO stdio channels, hooks, and correlated controls (`a5ee68ab0`)

```mermaid
flowchart TB
    subgraph CARRIER["Prompt Carriers & Launch Build (launch.py · seat_prompt.py · manager.py)"]
        COMP["prompt_composer.py (4 Claude profiles)<br/>claude_quick_worker · claude_cast_worker · claude_conductor · claude_manager<br/>(zero Manager native-subagent definition)"]
        BLD["launch.py::build_launch()<br/>role_policy reads canonical seat_roles.toml keys (manager, manager_sub, ...) from claude-headless-roles.json<br/>checks seat_roles.manager_conversation_roles() for MANAGER_REQUEST_ENV, fork refusal & carried --forward-subagent-text<br/>writes run_dir/{prompt.md, settings.json, mcp.json}; output_tokens -> CLAUDE_CODE_MAX_OUTPUT_TOKENS<br/>sanitize_environment() strips runtime/harness & OPENCODE_PTY_HANDOFF<br/>resume/fork verifies prompt.md (and inherited agents.json if present) byte-equal"]
        BOOT["scripts/claude_manager_headless.py (case-4 cold bootstrap)<br/>docs/c7-recovery-doors.md (Door 1: start Manager · Door 2: rollback)"]
    end

    subgraph PROC["Kernel-Held Generation (channels.py · host.py · controls.py)"]
        CHAN["channels.py (Protocol channels: 1)<br/>stdin.fifo (zero-buffered) + stdout/stderr files + I-9 OS reads<br/>spawn() · attach() · stdout_drained()"]
        HOOK["host.INITIALIZE_HOOKS: PreToolUse (Bash|Grep|Glob) + UserPromptSubmit (no matcher)<br/>_handle_hook_callback -> sessions.record_transcript_path (E1) +<br/>root-search & delete-guard (event-aware hook_response: block vs PreToolUse deny)"]
        CTRL["controls.py (correlated native controls)<br/>interrupt (interrupt_settlement) · effort (effort_matches)<br/>(in-place model switch removed -> new generation via seat resume)"]
        CLOSE["close_task.py::stop_generation()<br/>single pidfd-verified stop actuator (open_verified_pidfd)<br/>serves close and restart drain; SIGTERM -> bounded kill"]
    end

    subgraph REC["Adoption, Census, and Recovery (adoption.py · census.py · oc_session_recover.py)"]
        ADOPT["adoption.py::adopt_all() / takeover()<br/>reads open/undrained rows from engine.sqlite3 + host.sqlite3 + I-9 /proc<br/>reattaches surviving FIFOs without disturbing running children"]
        CENS["census.py (pure /proc + /sys/fs/cgroup)<br/>by_binding() · reap_defunct() · scope_emptied()"]
        SRECOV["oc_session_recover.py (oc-session-recover.{service,timer})<br/>job:oc-session-recover -> SO_PEERPIDFD recovery=True Host.resume"]
    end

    COMP --> BLD --> CHAN
    BOOT -. "operator cold bootstrap" .-> BLD
    CHAN --> HOOK & CTRL & CLOSE
    CHAN -. "across warm restart" .-> ADOPT
    CENS --> ADOPT & CLOSE
    SRECOV --> CHAN
```

## 2. Session-carrier and lifecycle boundaries (`a5ee68ab0`)

| Boundary | Owning module(s) | Verified behavior |
|---|---|---|
| Fresh launch vs resume/fork | `launch.py::build_launch`, `host.py` | Fresh launch composes from published snapshot, resolves `role_policy` directly by canonical `config/seat_roles.toml` key (`manager`, `manager_sub`, etc.) in `config/claude-headless-roles.json`, checks `seat_roles.manager_conversation_roles()` for `MANAGER_REQUEST_ENV`, fork refusal, and carried `--forward-subagent-text`, and writes `run_dir/prompt.md`; resume and fork validate snapshot bytes (`prompt.md`, and inherited `agents.json` only if present on source) before spawning. |
| Hook registration & `transcript_path` | `host.py::USER_PROMPT_SUBMIT_HOOK`, `INITIALIZE_HOOKS`, `hook_response`, `NativeSession._handle_hook_callback` | `INITIALIZE_HOOKS` registers `UserPromptSubmit` (`transcript-path-guard`, no `matcher`, `timeout: 3600`) beside unchanged `PreToolUse` (`Bash\|Grep\|Glob`). `_handle_hook_callback` records `sessions.transcript_path` before the first model call on tool-less generations and passes `hook_event` to `hook_response` (`{"decision": "block", "reason": ...}` on `UserPromptSubmit` conflict/mismatch, unchanged `PreToolUse` `hookSpecificOutput` `deny` on `PreToolUse`, `{}` when clean). |
| One-shot sealed writer | `launch.py`, `host.py` (H6 `af075771f`) | Uses `output_tokens` and `one_shot_future` with single-source `writer_result` and direct `F1 X4` initialize read. |
| Warm restart adoption | `adoption.py`, `channels.py`, `census.py` | Outgoing host leaves native children running on kernel FIFOs; successor host re-adopts strictly from `engine.sqlite3`, `host.sqlite3`, and `/proc` witnesses. |
| Generation stop | `close_task.py::stop_generation` | Opens pidfd verified against `(pid, pid_start, boot_id)` before signalling; never signals an unverified PID. |
| Cold recovery doors | `claude_manager_headless.py`, `docs/c7-recovery-doors.md` | Verbatim Claude Desktop / plain WSL paste-in blocks printed before C7 step 3 for cold Manager launch (case 4) or rollback. |
