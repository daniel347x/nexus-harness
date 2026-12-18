# The delete guard: fail-closed evaluation, `N-3` mode, `O21` call-ID denial notices, `role:desk` decisions, and relay-leg separation

**Beacon tag:** `opc-delete-guard` (hooks in host files keep `opc-claude-seats`, `opc-neon-host`, and `opc-host-core`; shared decision admission in `scripts/backup/decisions.py` is cross-tagged `opc-backup`; OS holder probes in `scripts/adapters/os_probes.py` are cross-tagged `opc-backup` and `opc-stores`).
**Related diagrams:** [backup and custody](opc-backup.md) (`opc-backup`), [relay series](opc-relay-series.md) (`opc-relay-series`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [Desk intake and rulings](opc-desk.md) (`opc-desk-delivery`).
**Status:** Verified current behavior at `b84ee38b8` (no delete-guard drift since `178eb0829`; `plugins/delete-guard.ts`, `plugins/relay-leg-guard.ts`, `scripts/claude_headless/delete_guard.py`, `scripts/claude_headless/delete_guard_shell.py`, `scripts/claude_headless/host.py`, `scripts/claude_headless/antigravity.py`, `scripts/oc_delete_guard.py`, `scripts/backup/decisions.py`, `config/delete-guard.json`, `scripts/engine/operations/schema.py`). Reflects present source including its current `managed_home_rel` omission, History-owned path contradiction, and split OpenCode denial-notice path.

The delete guard evaluates destructive shell commands across Claude Code, OpenCode, and Antigravity/Neon through one fail-closed policy library (`scripts/claude_headless/delete_guard.py`) and one shared backup decision seam (`scripts/backup/decisions.py`). Automated Opus reviewer subprocesses (`delete_guard_review.py`), `mode.json`, and ambient state-directory overrides are deleted whole: approved deletions come strictly from explicit `oc.sh backup decide` records issued by `role:desk`, denials emit call-ID-keyed `delete-guard:<session>:<call_id>` notices to `role:desk` under `I-3` session attestation across all three engines, and relay-leg process protection is enforced separately via `I-15`.

## 1. Current engine hooks, evaluation precedence, denial routes, notice seams, and History-owned path boundary

```mermaid
flowchart TB
    subgraph HOOKS["Three Agent Hooks + Separate Relay-Leg Guard"]
        H_CL["Claude Code (scripts/claude_headless/host.py)<br/>PreToolUse (_handle_hook_callback) &amp; fallback can_use_tool (_handle_control_request)<br/>-> delete_guard.check(call_id=tool_use_id, notice_sender=_send_delete_denial_notice)<br/>full Claude I-3 env (CC_CONTEXT_EXECUTION_ID + GENERATION + optional BINDING)"]
        H_AG["Antigravity / Neon (scripts/claude_headless/antigravity.py · H7 landed)<br/>Runtime._handle_hook verifies (execution_id, generation, binding) via hmac.compare_digest<br/>PreToolUse run_command: strict payload cwd (cwd_not_in_hook_payload deny when absent/blank)<br/>-> delete_guard.check(backend='antigravity', call_id=toolCall.id, notice_sender=_notice_sender)<br/>full Neon I-3 env (AGY_CONTEXT_EXECUTION_ID + GENERATION + BINDING)"]
        H_OC["OpenCode (Effect-native plugins/delete-guard.ts::effectDeleteGuard)<br/>PREFILTER -> gatherSessionChain(ctx.session.get) + call_id (event.id ?? event.callID)<br/>clean OPENCODE_SESSION_ID env -> runScopedJSON('scripts/oc_delete_guard.py bridge')<br/>-> direct Tool.Error on deny or bridge failure<br/>SPLIT NOTICE SEAM: cmd_bridge calls check() WITHOUT notice_sender and emits notice externally"]
        H_RL["Separate Relay-Leg Guard (plugins/relay-leg-guard.ts)<br/>execute.before Tool.Error on literal bash kill PID/PGID<br/>O(1) /proc/&lt;id&gt; same-UID + OPENCODE_SESSION_ID + pgrp==pgid<br/>resolved positively via I-15 Room.session_chain(ids)"]
    end

    subgraph EVAL["One Fail-Closed Evaluator · claude_headless/delete_guard.py + delete_guard_shell.py"]
        CFG["Tracked config/delete-guard.json ONLY (stat-cached fail-closed)<br/>protected_abs · protected_home_rel · dangerous_abs · drive_root_pattern<br/>managed_home_rel: ['.gemini/antigravity-cli', '.local/state/opencode-companion/claude-headless']"]
        N3["Mode fact N-3 in engine.sqlite3 operations.delete_guard_mode<br/>off | shadow | enforce (absent/unreadable -> enforce fail-closed)<br/>read via delete_guard.read_mode -> Room.delete_guard_mode(); set by oc.sh delete_guard mode"]
        CHECK["delete_guard.check + judge() / _evaluate()<br/>PREFILTER -> read_mode -> optional I-15 Room.session_chain -> delete_guard_shell.analyze/detect<br/>Current _evaluate() order: unresolved -> danger (danger_hit) -> allowed -> step 4 approved -> default<br/>CURRENT GAP: REFUSAL_CODES reserves code='managed' and managed_home_rel is loaded,<br/>but _evaluate() never checks managed_home_rel (History-owned paths fall through to code='default')"]
        DEC["scripts/backup/decisions.py (consulted ONLY on code='default')<br/>load_active() fails closed on corrupt_files; verify_and_admit_for_guard() checks witness &amp; os_probes holders<br/>stamps admitted_at in enforce (dry_run in shadow)<br/>HISTORY BOUNDARY: validate_target_safety() refuses danger_hit, vault/state, AND bidirectional managed_home_rel<br/>(currently citing retired 'oc.sh history prune --key K [--now]')"]
    end

    subgraph OUT["Current Outcomes, Call-ID Denial Notices, and Desk Decision Door"]
        ALLOW["Admit command<br/>(PREFILTER miss, mode='off', allowed by rule, shadow mode, or verified decision)"]
        DENY["Fail-closed refusal (Decision deny=True in enforce mode)<br/>code='default' (incl. unchecked managed_home_rel paths) advertises<br/>oc.sh backup decide + oc.sh ask 'role:desk'"]
        NOTICE["oc_delete_guard.send_denial_notice()<br/>Mail.send(kind='notice', to='role:desk', key='delete-guard:&lt;session&gt;:&lt;call_id&gt;')<br/>strict I-3 attestation (refuses blank session/call_id or missing I-3; never overturns denial)<br/>CURRENT GAP: fires on ALL denials with unconditional 'Review with oc.sh backup decide' footer"]
        DESK["role:desk -> oc.sh backup decide (create_decision / cancel_decision)<br/>sole product-code door writing approved delete decisions<br/>(cannot admit danger_hit or History-managed managed_home_rel paths)"]
        CLI["Operator CLI: scripts/oc_delete_guard.py<br/>oc.sh delete_guard mode | status | check [--with-decisions] | bridge<br/>(status reads live N-3 mode, path policy counts, and active decisions fail-closed)"]
    end

    H_CL --> CHECK
    H_AG --> CHECK
    H_OC --> CHECK
    CFG --> CHECK
    N3 --> CHECK
    CHECK -- "PREFILTER miss / off / allowed / shadow" --> ALLOW
    CHECK -- "refused_unknown_coverage / guard_config_error /<br/>unresolved / danger / guard_error" --> DENY
    CHECK -- "code='default' only<br/>(incl. unchecked managed_home_rel)" --> DEC
    DEC -- "allowed_by_decision /<br/>would_allow_by_decision" --> ALLOW
    DEC -- "not approved / mismatch /<br/>corrupt / store error" --> DENY
    DENY -- "Claude &amp; Neon:<br/>inside check(notice_sender)" --> NOTICE
    H_OC -. "OpenCode split:<br/>cmd_bridge calls externally on decision.deny" .-> NOTICE
    DESK -- "writes verified non-managed decision" --> DEC
    CLI --> N3
    CLI --> CHECK
    CLI --> DEC
```

## 2. Current surfaces, active gaps, and deleted review machinery

| Surface | Current post-C7 implementation (`b84ee38b8`) | Current known gaps / contradictions | Deleted whole |
|---|---|---|---|
| **Hooks & notices** | Claude (`host.py`), OpenCode (`plugins/delete-guard.ts` -> `oc_delete_guard.cmd_bridge`), and Neon (`antigravity.py::Runtime._handle_hook`, H7 landed) all enforce `delete_guard.check` and send `delete-guard:<session>:<call_id>` notices to `role:desk` under `I-3` attestation | `cmd_bridge` omits `notice_sender` and triggers `_emit_bridge_denial_notice` externally after `check()`; `send_denial_notice` fires on every denial and always appends `Review with oc.sh backup decide` even for `danger` or History-managed paths | `claude_headless/delete_guard_review.py`, automated Opus reviewer subprocesses, `wait <RID>`, `review <RID>`, command-hash notice keys |
| **Policy & History boundary** | `config/delete-guard.json` declares `protected_abs`, `protected_home_rel`, `dangerous_abs`, `drive_root_pattern`, and `managed_home_rel` (`.gemini/antigravity-cli`, `.local/state/opencode-companion/claude-headless`); `backup.decisions.validate_target_safety()` enforces `danger_hit`, bidirectional `managed_home_rel`, and vault/state refusal | `delete_guard._evaluate()` omits `managed_home_rel` (only reserves `code='managed'` in `REFUSAL_CODES`), so History-owned paths fall through to `code='default'`, advertise `oc.sh backup decide` / Desk review, and hit `validate_target_safety`'s unconditional refusal (whose error text also cites retired `oc.sh history prune --key K [--now]`) | `mode.json`, `DELETE_GUARD_STATE_DIR`, `OC_BACKUP_DECISIONS_DIR`, reviewer approval files, `refused` Maps in OpenCode plugins |
| **CLI & state** | `oc.sh delete_guard mode [off\|shadow\|enforce]`, `status`, `check [--cwd DIR] [--with-decisions]`, internal `bridge`; `engine.sqlite3` `operations.delete_guard_mode` (`N-3` via `Room`) | None in mode/status fail-closed reads | Unbounded reviewer polling loops and fail-open `except Exception` decision counts |
