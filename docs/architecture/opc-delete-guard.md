# The delete guard: fail-closed evaluation, `N-3` mode, `O21` call-ID denial notices, `role:desk` decisions, and relay-leg separation

**Beacon tag:** `opc-delete-guard` (hooks in host files keep `opc-claude-seats` and `opc-manager`; shared decision admission in `scripts/backup/decisions.py` keeps `opc-backup`).
**Related diagrams:** [backup and custody](opc-backup.md) (`opc-backup`), [relay series](opc-relay-series.md) (`opc-relay-series`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [Desk intake and rulings](opc-desk.md) (`opc-desk-delivery`).
**Status:** Replaced whole against merged `2a578068a` source (`plugins/delete-guard.ts`, `plugins/relay-leg-guard.ts`, `scripts/claude_headless/delete_guard.py`, `scripts/claude_headless/host.py`, `scripts/oc_delete_guard.py`, `scripts/backup/decisions.py`, `config/delete-guard.json`, `scripts/engine/operations/schema.py`; `O8`, `O9`/`O10`, `H6` Claude denial sender, and Dan Cut 6 `[ap:CDRNX9]` applied). Active running-line seam held for final changed-dependency check: `H7` (`[ap:OG7C7M]`, Antigravity/Neon native denial sender & `call_id` wiring).

The delete guard evaluates destructive shell commands across engines through one fail-closed policy library (`scripts/claude_headless/delete_guard.py`) and one shared backup decision seam (`scripts/backup/decisions.py`). Automated Opus reviewer subprocesses (`delete_guard_review.py`), `mode.json`, and ambient state-directory overrides are deleted whole: approved deletions come strictly from explicit `oc.sh backup decide` records issued by `role:desk`, denials emit call-ID-keyed `delete-guard:<session>:<call_id>` notices to `role:desk` under `I-3` attestation (`O9`/`O10` + `H6`), and relay-leg process protection is enforced separately via `I-15`.

## 1. Engine hooks, fail-closed evaluation, `N-3` mode, `O21` call-ID notices (`O9`/`O10`/`H6`), and `backup.decisions`

```mermaid
flowchart TB
    subgraph HOOKS["Agent Hooks (Delete Checks Separate from Relay-Leg Protection)"]
        H_CL["Claude Code (scripts/claude_headless/host.py · H6 landed)<br/>PreToolUse shell hook -> delete_guard.check(call_id=tool_use_id, notice_sender=...)<br/>full Claude I-3 env (EXECUTION_ID + GENERATION + BINDING) -> oc_delete_guard.send_denial_notice"]
        H_OC["OpenCode (Effect-native plugins/delete-guard.ts · O9/O10)<br/>PREFILTER -> gatherSessionChain(ctx.session.get, cycle-checked) + call_id (event.id ?? event.callID)<br/>-> plugins/index.ts runScopedJSON('scripts/oc_delete_guard.py bridge') -> direct Tool.Error"]
        H_AG["Antigravity (Neon)<br/>shell hook -> delete_guard.check<br/>(H7 [ap:OG7C7M] running: native denial sender & call_id wiring)"]
        H_RL["Separate Relay-Leg Guard (plugins/relay-leg-guard.ts)<br/>execute.before Tool.Error on literal bash kill PID/PGID<br/>O(1) /proc/<id> same-UID + OPENCODE_SESSION_ID + pgrp==pgid<br/>resolved positively via I-15 Room.session_chain(ids)"]
    end

    subgraph EVAL["One Fail-Closed Evaluator · claude_headless/delete_guard.py + delete_guard_shell.py"]
        CFG["Tracked config/delete-guard.json ONLY<br/>protected_abs · protected_home_rel · dangerous_abs · drive_root_pattern · managed_home_rel<br/>(zero DELETE_GUARD_STATE_DIR / OC_BACKUP_DECISIONS_DIR)"]
        N3["Mode fact N-3 in engine.sqlite3 operations.delete_guard_mode<br/>off | shadow | enforce (absent/unreadable -> enforce fail-closed)<br/>read via delete_guard.read_mode -> Room.delete_guard_mode(); set by oc.sh delete_guard mode"]
        CHECK["delete_guard.check + evaluate()<br/>parses shell targets -> checks protected zones & rules"]
        DEC["scripts/backup/decisions.py (O8 · fail closed)<br/>load_active() refuses corrupt_files by name<br/>verify_and_admit_for_guard() verifies live target witness<br/>(witness read error refuses; never credits zero files/bytes)"]
    end

    subgraph OUT["Outcomes, Call-ID Keyed Denial Notice, and Desk Decision Door"]
        ALLOW["Admit command<br/>(allowed by rule, shadow mode, or verified decision)"]
        DENY["Fail-closed refusal -> oc_delete_guard.send_denial_notice<br/>Mail.send(to='role:desk', key='delete-guard:<session>:<call_id>')<br/>strict I-3 session attestation (refuses blank session/call_id; zero command hash; never overturns denial)"]
        DESK["role:desk -> oc.sh backup decide (create_decision / cancel_decision)<br/>sole product-code door writing approved delete decisions"]
        CLI["Operator CLI: scripts/oc_delete_guard.py<br/>oc.sh delete_guard mode | status | check [--with-decisions] | bridge<br/>(status reads live N-3 mode + active decisions fail-closed)"]
    end

    H_CL --> CHECK
    H_OC --> CHECK
    H_AG --> CHECK
    CFG --> CHECK
    N3 --> CHECK
    CHECK --> DEC
    DEC -- "admitted" --> ALLOW
    DEC -- "refused / corrupt / witness error" --> DENY
    DESK -- "writes verified decision" --> DEC
    CLI --> N3
    CLI --> CHECK
    CLI --> DEC
```

## 2. Kept verbs vs. deleted review machinery (`O9`/`O10`, `H6`)

| Surface | Kept post-C7 | Deleted whole |
|---|---|---|
| **CLI (`oc.sh delete_guard`)** | `mode [off\|shadow\|enforce]`, `status`, `check [--cwd DIR] [--with-decisions]`, internal `bridge` | `wait <RID>`, `review <RID>`, automated Opus reviewer subprocesses |
| **Modules** | `claude_headless/delete_guard.py`, `claude_headless/delete_guard_shell.py`, `claude_headless/host.py` (Claude denial sender), `scripts/oc_delete_guard.py`, `plugins/delete-guard.ts`, `plugins/relay-leg-guard.ts`, `scripts/backup/decisions.py` | `claude_headless/delete_guard_review.py` |
| **State & config** | `engine.sqlite3` `operations.delete_guard_mode` (N-3 via `Room`), tracked `config/delete-guard.json`, shared backup decisions store | `mode.json`, `DELETE_GUARD_STATE_DIR`, `OC_BACKUP_DECISIONS_DIR`, reviewer approval files, `refused` Maps in OpenCode plugins |
| **Approval & notice path** | Explicit `role:desk` `oc.sh backup decide` verified lazily by `verify_and_admit_for_guard`; `delete-guard:<session>:<call_id>` I-3 attested notices (`H7` `[ap:OG7C7M]` running for Neon native sender/call_id) | Unbounded reviewer spawn / polling loops, command-hash fallback keys, and fail-open `except Exception` decision counts |
