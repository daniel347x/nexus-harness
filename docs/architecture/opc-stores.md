# Every store the harness grows: writer, readers, retention and owner today

**Beacon tag:** `opc-stores` (the writers and retention owners named here). Each store's
own architecture stays with its topic: `opc-host-store` and `opc-rows`
([host store](opc-host-store.md), [rows](opc-rows.md)), `opc-history`
([History](opc-host-store.md), *Retention and permanent copies*), `opc-neon-host`
([Neon](opc-neon-host.md)), `opc-backup` ([backups](opc-backup.md)), `opc-archive`
([Workflowy archiving](opc-archive.md)), `opc-workflowy-size`
([Workflowy size](opc-workflowy-size.md)), `opc-pty` ([PTY daemon](opc-pty.md)).

**Scope:** one view of every store that grows with use: what writes it, what reads it,
what (if anything) ever deletes from it, which unit runs that, and its backup group.
"Owner" means the code that decides retention today; "none" means no code path deletes
by age or size. This page holds no sizes: sizes and growth rates are measured
separately.

## Writers, stores and retention

```mermaid
flowchart LR
    subgraph Writers
        OCS["OpenCode service (:4096)"]
        Host["Claude host process<br/>(claude_host.sh; Store, Projector)"]
        AgyCLI["Antigravity CLI (Neon native)"]
        Usage["oc_usage_db.build (15 min)<br/>usage_db_quota.sample (5 min)<br/>user timers"]
        Hist["oc_history.capture<br/>oc-history-capture.timer (15 min)"]
        Eng["oc-engine.service keeper (5 s pass)"]
        Mem["oc.sh mem ingest / embed timers"]
        Cap["oc-memory-cap-watch.service"]
        Daemon["NEXUS daemon node.export<br/>(archive_daily, carry_forward)"]
        Exp["oc_export (oc-export.timer)"]
        Pty["opencode-pty daemon"]
    end
    subgraph Stores
        ODB[("opencode.db")]
        LED[("usage.sqlite")]
        HDB[("host.sqlite3 + WAL<br/>incl. agy_* tables")]
        ROWS[("rows.sqlite3 (derived)")]
        RUN[("~/.claude/projects transcripts<br/>+ host run folders")]
        AGY[("Antigravity native store")]
        HIS[("history/archive.sqlite3<br/>+ full originals")]
        ENG[("engine.sqlite3")]
        IDX[("memory index.sqlite3")]
        CAPDB[("memory-cap events.sqlite3")]
        WFA[("ManagerLibrary\\workflowy\\*.json")]
        ND[("nexus-data Git")]
        OUT[("shell .out files")]
        BAK[("E:\\WSL-Backup + Library set")]
    end
    OCS --> ODB
    Host --> HDB --> ROWS
    Host --> RUN
    AgyCLI --> AGY
    Host -- "agy_put" --> HDB
    Usage --> LED
    Hist --> HIS
    Eng --> ENG
    Mem --> IDX
    Cap --> CAPDB
    Daemon --> WFA
    Exp --> ND
    Pty --> OUT
```

## Retention owners

| Store | Writer | Main readers | What deletes from it (owner) | Run by | Backup |
|---|---|---|---|---|---|
| `~/.local/share/opencode/opencode.db` | the OpenCode service (outside this repository) | read-only: `oc_search`, `opencode_parts`, `usage_db_sources.ingest_opencode`, `oc_view_now`, `oc_strands` | session `DELETE /api/session/{id}` only, through `oc_history.prune` after `trim_plan` (sealed, freestanding or program-idle 7 days; stars, relay legs, PARTIALs and live sockets keep) and a full original; no VACUUM here | the App's `HistorySweep` thread (`oc.sh history sweep`); none while the App is off | B (15 min, daily; Library daily, logins emptied) |
| `~/.local/state/opencode-companion/usage.sqlite` | `oc_usage_db.build` (sources, turns, Claude transcripts, lines), `usage_db_quota.sample` | `usage_db_quota.attach_pace`, `oc_usage_ledger`, allocator status and posture, the App's Tokens view | none by age: only corrections (one session's turns replaced on re-ingest); its own daily copy keeps 14 days plus monthly | `usage_db` user timers (5 min, 15 min, 04:30) | E (6 h) + `oc_usage_db.backup` |
| `claude-headless/host.sqlite3` + WAL | the Claude host's `Store` | the host's Readers and the App through host calls; the ledger's receipts | `Host.maintain_working_store` (closed-stream and legacy row retirement, 1 s slices), `Host.forget` (whole conversations History has verified), `Store.reclaim_pages`; WAL capped at 64 MiB; `VACUUM` only in a guarded restart's `--compact-store` | the host's own loop | F (6 h; Library weekly) |
| `agy_*` tables (in `host.sqlite3`) | `Store.agy_put` / `agy_event` | host reads, History capture, the ledger's Neon import | none: no delete path; History keeps Neon trim-exempt | — | F |
| `claude-headless/rows.sqlite3` | the Projector, from the store | the host's row verbs, the App | per-session forget; rebuilt from the store, never backed up | the host | none (rebuilt) |
| `~/.claude/projects/` + host run folders | Claude Code natively; the host's launch | History capture, memory, `oc_claude_view` | `Host.remove_forget_files`, after `oc_history.prune` verified the original | as History's trim | C (15 min changed, daily) |
| Antigravity native store and Neon run-folder files | the Antigravity CLI; the host's channel files | the host's `Runtime`, `agy_context.Transcript` | none found | — | run folders in C; the CLI store not backed up |
| `history/archive.sqlite3` + full originals | `oc_history.capture` → `write_session`; `write_originals` before a trim | the App's History, `oc_search`, the engine feeds, memory L1 | none: permanent (rows are marked pruned, not removed); originals permanent | `oc-history-capture.timer` | D (15 min, daily); Library monthly images |
| `engine/engine.sqlite3` | the engine keeper's `Store.write` | Meta, Seats, Switchboard, `oc.sh engine` | `Keeper._housekeeping` hourly: settled seats items 7 days, Meta index 30 days, journal 30 days, watches | `oc-engine.service` | A |
| memory `index.sqlite3` | `oc.sh mem ingest` / `embed` | `oc.sh mem search` | none by age (derived, rebuildable; removed source documents only) | `oc-mem-*` timers | M (daily; Library newest 3) |
| `memory-cap/events.sqlite3` | `oc_memory_cap.watch` | `oc_memory_cap.status` | `oc_memory_cap.prune`: command rows older than 7 days whose cgroup is gone | `oc-memory-cap-watch.service` | A |
| `history/host-rows.sqlite3` | `RememberedHostRows` (rewritten each walk) | the trim plan | rewritten whole; derived | History capture | A |
| `ManagerLibrary\workflowy\*.json` | the NEXUS daemon's `node.export` | the daemon (all loaded into memory), memory L2 | none: permanent, names never reused | the daily archive | lives in the Library |
| nexus-data | `oc_export` (+ `memory/gitwriter`) | Git, `oc.sh export status` | none (Git history) | `oc-export.timer` | K + Library capsule (newest 3) |
| `~/.local/share/opencode/shell/*/*.out` | the opencode-pty daemon | OpenCode | none (kept after session DELETE) | — | inside A only if under a copied tree |
| `E:\WSL-Backup\` and the Library set | `oc_backup.run_snapshot`, `run_library` | `oc.sh backup status`, verify, restore | `plan_thinning` and `plan_library_thinning` (ladder counts; stopped by a latched shrink alarm) | `wsl-backup-*` timers | — |
| Workflowy itself | every agent and Dan | everyone | the daily archive and `carry_forward` only | `oc-archive-daily.timer` | G (nodes cache, hourly) |

## The gaps, read off this table

- No age or size limit at all: `usage.sqlite`, the `agy_*` tables, the Antigravity
  native store, History's archive, the memory index, the Workflowy archive files,
  the shell `.out` files and the PTY daemon's memory (see [PTY](opc-pty.md)).
- `opencode.db` shrinks only by whole-session deletes, and only while the Manager App
  runs its History sweep.
- Every backup group's copy count is bounded; the bytes per copy follow the store.
