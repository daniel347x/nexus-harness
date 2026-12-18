# The delete guard: fail-closed evaluation, `N-3` mode, `managed_home_rel` precedence, unified `O21` call-ID notices, `role:desk` decisions, and relay-leg separation

**Beacon tag:** `opc-delete-guard` (hooks in host files keep `opc-claude-seats`, `opc-neon-host`, and `opc-host-core`; shared decision admission in `scripts/backup/decisions.py` is cross-tagged `opc-backup`; OS holder probes in `scripts/adapters/os_probes.py` are cross-tagged `opc-backup` and `opc-stores`).
**Related diagrams:** [backup and custody](opc-backup.md) (`opc-backup`), [relay series](opc-relay-series.md) (`opc-relay-series`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [Desk intake and rulings](opc-desk.md) (`opc-desk-delivery`).
**Status:** Current behavior (`plugins/delete-guard.ts`, `plugins/relay-leg-guard.ts`, `scripts/claude_headless/delete_guard.py`, `scripts/claude_headless/delete_guard_shell.py`, `scripts/claude_headless/host.py`, `scripts/claude_headless/antigravity.py`, `scripts/oc_delete_guard.py`, `scripts/backup/decisions.py`, `config/delete-guard.json`, `scripts/engine/operations/schema.py`). Enforces `config/delete-guard.json::managed_home_rel` ahead of `allowed`/`approved` (after `danger_hit`), unifies all three hooks onto `delete_guard.check(..., notice_sender=...)` with `_should_notify_desk` suppressing `role:desk` notices solely on `code='managed'`, and directs managed refusals to `oc.sh history purge --key K [--apply]`.

The delete guard evaluates destructive shell commands across Claude Code, OpenCode, and Antigravity/Neon through one fail-closed policy library (`scripts/claude_headless/delete_guard.py`) and one shared backup decision seam (`scripts/backup/decisions.py`). Automated Opus reviewer subprocesses (`delete_guard_review.py`), `mode.json`, and ambient state-directory overrides are deleted whole: History-managed paths (`managed_home_rel`) refuse directly with `code='managed'` and `oc.sh history purge --key K [--apply]` without waking `role:desk`, approved non-managed deletions come strictly from explicit `oc.sh backup decide` records issued by `role:desk`, all non-`managed` denials emit call-ID-keyed `delete-guard:<session>:<call_id>` notices to `role:desk` under `I-3` session attestation through one gate inside `delete_guard.check()`, and relay-leg process protection is enforced separately via `I-15`.

## 1. Engine hooks, evaluation precedence, unified Desk-notice gate, and History / Desk doors

```mermaid
flowchart TB
    subgraph HOOKS["Agent Hooks (Three Engines -> One delete_guard.check + One notice_sender Seam)"]
        H_CL["Claude Code (scripts/claude_headless/host.py · H6)<br/>PreToolUse + can_use_tool -> delete_guard.check(call_id=tool_use_id, notice_sender=_send_delete_denial_notice)<br/>Claude I-3 env (EXECUTION_ID + GENERATION + BINDING)"]
        H_OC["OpenCode (Effect-native plugins/delete-guard.ts · O9/O10/O21)<br/>PREFILTER -> gatherSessionChain + call_id -> runScopedJSON('scripts/oc_delete_guard.py bridge')<br/>cmd_bridge passes notice_sender=_emit_bridge_denial_notice into delete_guard.check -> direct Tool.Error"]
        H_AG["Antigravity / Neon (scripts/claude_headless/antigravity.py · H7 landed)<br/>PreToolUse run_command -> Runtime._handle_hook (strict hook-payload cwd)<br/>-> delete_guard.check(call_id=toolCall.id, notice_sender=_send_delete_denial_notice)"]
        H_RL["Separate Relay-Leg Guard (plugins/relay-leg-guard.ts)<br/>execute.before Tool.Error on literal bash kill PID/PGID<br/>O(1) /proc/&lt;id&gt; + OPENCODE_SESSION_ID + I-15 Room.session_chain(ids)"]
    end

    subgraph EVAL["One Fail-Closed Evaluator · claude_headless/delete_guard.py + delete_guard_shell.py"]
        CFG["Tracked config/delete-guard.json (SOLE static path policy)<br/>protected_abs · protected_home_rel · dangerous_abs · drive_root_pattern · managed_home_rel"]
        N3["Mode fact N-3 in engine.sqlite3 operations.delete_guard_mode<br/>off | shadow | enforce (absent/unreadable -> enforce fail-closed via Room.delete_guard_mode())"]
        CHECK["delete_guard.check + evaluate() precedence<br/>1 unresolved -> 2 danger_hit (danger) -> 3 managed_hit (managed, bidirectional + globs)<br/>-> 4 allowed / approved_decision -> 5 default"]
        DEC["scripts/backup/decisions.py (O8 · fail closed · reached ONLY on code='default')<br/>load_active() refuses corrupt_files; verify_and_admit_for_guard() verifies witness &amp; holders<br/>validate_target_safety() enforces danger_hit + managed_home_rel (hint: oc.sh history purge --key K [--apply])"]
    end

    subgraph OUT["Outcomes, Unified Desk Notice Gate, and History / Desk Doors"]
        ALLOW["Admit command<br/>(allowed rule, shadow mode, or verified step-4 decision)"]
        MGD["Deny (code='managed', fail-closed)<br/>History-owned refusal -> oc.sh history purge --key K [--apply]<br/>_should_notify_desk=False -> zero backup.decisions I/O on initial managed hit (mixed default-first refuses before admission/stamp/consume), zero role:desk notice"]
        DENY["Deny (danger | unresolved | default | mismatch | error)<br/>_should_notify_desk=True -> notice_sender -> oc_delete_guard.send_denial_notice<br/>Mail.send(to='role:desk', key='delete-guard:&lt;session&gt;:&lt;call_id&gt;', I-3 attested)"]
        HIST["History F2 purge owner (oc_history.py / history_trim.py)<br/>sole deletion door for managed_home_rel stores"]
        DESK["role:desk -> oc.sh backup decide (create_decision / cancel_decision)<br/>non-managed approved deletes only (refuses danger_hit &amp; managed_home_rel)"]
        CLI["Operator CLI: scripts/oc_delete_guard.py<br/>oc.sh delete_guard mode | status | check [--with-decisions] | bridge"]
    end

    H_CL --> CHECK
    H_OC --> CHECK
    H_AG --> CHECK
    CFG --> CHECK
    CFG --> DEC
    N3 --> CHECK
    CHECK -- "allowed / shadow" --> ALLOW
    CHECK -- "code='managed'" --> MGD
    CHECK -- "code='default'" --> DEC
    CHECK -- "danger / unresolved / guard_error / lineage / config" --> DENY
    DEC -- "admitted" --> ALLOW
    DEC -- "mixed default-first + managed" --> MGD
    DEC -- "unapproved / mismatch / corrupt / witness error" --> DENY
    DESK -- "writes verified decision" --> DEC
    MGD -. "points to" .-> HIST
    CLI --> N3
    CLI --> CHECK
    CLI --> DEC
```

## 2. Surfaces, ownership boundaries, and deleted review machinery

| Surface | Current post-C7 implementation | Boundary / ownership rule | Deleted whole |
|---|---|---|---|
| **Hooks & unified notice gate** | Claude (`host.py`), OpenCode (`plugins/delete-guard.ts` -> `oc_delete_guard.cmd_bridge`), and Neon (`antigravity.py::Runtime._handle_hook`, H7 landed) all pass `notice_sender` into `delete_guard.check()` | `_should_notify_desk(decision)` inside `delete_guard.check()` is the sole Desk-notice eligibility gate across all three engines: suppresses notices only on `code='managed'`; `send_denial_notice` emits refusal-code-truthful action lines (`danger`/`managed` never invite `oc.sh backup decide`) | `claude_headless/delete_guard_review.py`, automated Opus reviewer subprocesses, `wait <RID>`, `review <RID>`, command-hash notice keys, duplicate post-`check()` notice trigger in `cmd_bridge` |
| **Policy & History boundary** | `config/delete-guard.json` is the sole static declaration (`protected_abs`, `protected_home_rel`, `dangerous_abs`, `drive_root_pattern`, `managed_home_rel`); `_evaluate()` enforces `unresolved` -> `danger_hit` -> bidirectional/glob `managed_hit` -> `allowed` -> step 4 `approved` -> `default`; `backup.decisions.validate_target_safety()` enforces `danger_hit`, bidirectional `managed_home_rel`, and vault/state refusal | Initial `code='managed'` refusals skip `backup.decisions` I/O and direct operators to `oc.sh history purge --key K [--apply]`; mixed `<default-first> <managed-second>` loads active decisions before pass 2 refuses `code='managed'` prior to witness admission, stamping, or consumption; History F2 purge remains sole deletion door for `managed_home_rel` | `mode.json`, `DELETE_GUARD_STATE_DIR`, `OC_BACKUP_DECISIONS_DIR`, reviewer approval files, `refused` Maps in OpenCode plugins, retired `oc.sh history prune --key K [--now]` hint |
| **CLI & state** | `oc.sh delete_guard mode [off\|shadow\|enforce]`, `status`, `check [--cwd DIR] [--with-decisions]`, internal `bridge`; `engine.sqlite3` `operations.delete_guard_mode` (`N-3` via `Room`) | Live mode and I-15 lineage read fail-closed via `Room`; Neon runtime overlays (`agy_{quick,conductor,manager}_runtime.md`) direct disposable scratch outside `~/.gemini/antigravity-cli/` | Unbounded reviewer polling loops and fail-open `except Exception` decision counts |
