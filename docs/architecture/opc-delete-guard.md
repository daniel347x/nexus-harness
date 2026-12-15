# The delete guard: fail-closed evaluation, `N-3` mode, `role:desk` decisions, and relay-leg separation

**Beacon tag:** `opc-delete-guard` (hooks in host files keep `opc-claude-seats` and `opc-manager`; shared decision admission in `scripts/backup/decisions.py` keeps `opc-backup`).
**Related diagrams:** [backup and custody](opc-backup.md) (`opc-backup`), [relay series](opc-relay-series.md) (`opc-relay-series`), [proxy and plugins](opc-proxy-plugins.md) (`opc-proxy-plugins`), [Desk intake and rulings](opc-desk.md) (`opc-desk-delivery`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 8 LOCK `[ap:22G3A3]` (`U8-P10`), Unit 3 LOCK `[ap:FWA0FU]` (`claude_headless/delete_guard.py`, `plugins/delete-guard.ts`, `plugins/relay-leg-guard.ts`), and F5+F8 LOCK `[ap:TH5013]` (`N-3`). Pending `10d` final source-edge check against merged `d2/part2` tip.

The delete guard evaluates destructive shell commands across all three engines through one fail-closed policy library and one shared backup decision seam. Automated Opus reviewer subprocesses (`delete_guard_review.py`), `mode.json`, and ambient state-directory overrides are deleted whole: approved deletions come strictly from explicit `oc.sh backup decide` records issued by `role:desk`, and relay-leg process protection is enforced separately via `I-15`.

## 1. Three-engine hooks, fail-closed evaluation, `N-3` mode, and `backup.decisions` admission

```mermaid
flowchart TB
    subgraph HOOKS["Three Agent Hooks (Delete Checks Separate from Relay-Leg Protection)"]
        H_CL["Claude Code<br/>PreToolUse shell hook -> delete_guard.check"]
        H_OC["OpenCode (Effect-native plugins/delete-guard.ts)<br/>execute.before -> runScopedJSON('oc.sh delete_guard bridge')<br/>direct Tool.Error rejection (zero refused Map)"]
        H_AG["Antigravity (Neon)<br/>shell hook -> delete_guard.check"]
        H_RL["Separate Relay-Leg Guard (plugins/relay-leg-guard.ts)<br/>execute.before Tool.Error on literal bash kill PID/PGID<br/>O(1) /proc/<id> same-UID + OPENCODE_SESSION_ID + pgrp==pgid<br/>resolved positively via I-15 Room.session_chain(ids)"]
    end

    subgraph EVAL["One Fail-Closed Evaluator · claude_headless/delete_guard.py + delete_guard_shell.py"]
        CFG["Tracked config/delete-guard.json ONLY<br/>(zero DELETE_GUARD_STATE_DIR / OC_BACKUP_DECISIONS_DIR)"]
        N3["Mode fact N-3 in engine.sqlite3 via Room<br/>off | shadow | enforce<br/>set by oc.sh delete_guard mode (zero mode.json)"]
        CHECK["delete_guard.check + evaluate()<br/>parses shell targets -> checks protected zones & rules"]
        DEC["scripts/backup/decisions.py (Unit 8 · fail closed)<br/>load_active() refuses corrupt_files by name<br/>verify_and_admit_for_guard() verifies live target witness<br/>(witness read error refuses; never credits zero files/bytes)"]
    end

    subgraph OUT["Outcomes, Keyed Denial Notice, and Desk Decision Door"]
        ALLOW["Admit command<br/>(allowed by rule, shadow mode, or verified decision)"]
        DENY["Fail-closed refusal<br/>emits keyed denial notice via Mail.send<br/>(I-3 / hook attested sender)"]
        DESK["role:desk -> oc.sh backup decide --action delete --apply<br/>sole product-code door writing approved delete decisions"]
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

## 2. Kept verbs vs. deleted review machinery

| Surface | Kept post-C7 | Deleted whole |
|---|---|---|
| **CLI (`oc.sh delete_guard`)** | `mode [off\|shadow\|enforce]`, `status`, `check [--cwd DIR] [--with-decisions]`, internal `bridge` | `wait <RID>`, `review <RID>`, automated Opus reviewer subprocesses |
| **Modules** | `claude_headless/delete_guard.py`, `claude_headless/delete_guard_shell.py`, `scripts/oc_delete_guard.py`, `plugins/delete-guard.ts`, `plugins/relay-leg-guard.ts`, `scripts/backup/decisions.py` | `claude_headless/delete_guard_review.py` |
| **State & config** | `engine.sqlite3` mode fact `N-3` (via `Room`), tracked `config/delete-guard.json`, shared backup decisions store | `mode.json`, `DELETE_GUARD_STATE_DIR`, `OC_BACKUP_DECISIONS_DIR`, reviewer approval files, `refused` Maps in OpenCode plugins |
| **Approval path** | Explicit `role:desk` `oc.sh backup decide --action delete --apply` verified lazily by `verify_and_admit_for_guard` | Unbounded reviewer spawn / polling loops and fail-open `except Exception` decision counts |
