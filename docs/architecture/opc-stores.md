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
        Proxy["payload proxy :4097<br/>(stream_observation tap)"]
        Cond["conductor_bookkeeping<br/>OperationJournal"]
        Views["oc_view_cache · oc_telemetry"]
        Pub["published_source.py"]
        WT["workers · Conductors<br/>(git worktree add)"]
    end
    subgraph Stores
        ODB[("opencode.db")]
        LED[("usage.sqlite<br/>30 days of detail + daily totals")]
        HDB[("host.sqlite3 + WAL<br/>incl. agy_* tables")]
        ROWS[("rows.sqlite3 (derived)")]
        RUN[("~/.claude/projects transcripts<br/>+ host run folders")]
        AGY[("Antigravity native store")]
        HIS[("history/archive.sqlite3<br/>+ full originals")]
        ENG[("engine.sqlite3")]
        IDX[("memory index.sqlite3<br/>+ vectors/ + state")]
        CAPDB[("memory-cap events.sqlite3")]
        WFA[("ManagerLibrary\\workflowy\\*.json")]
        ND[("nexus-data Git")]
        OUT[("shell .out files<br/>(OpenCode: 7 days)")]
        TOOL[("OpenCode tool-output/<br/>(OpenCode: 7 days) + snapshot/")]
        TAP[("openai-usage-YYYY-MM-DD.jsonl")]
        CB[("conductor-bookkeeping/")]
        VS[("view-summaries/ + telemetry/<br/>(7-day idle sweeps;<br/>questions/*.json permanent)")]
        RTS[("/var/lib/opencode-companion/runtime<br/>(store:runtime-source)")]
        WTD[("~/oc-worktrees + E: oc-worktrees<br/>(scratch:worktrees)")]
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
    OCS --> TOOL
    Proxy --> TAP
    Cond --> CB
    Views --> VS
    Pub --> RTS
    WT --> WTD
```

## Retention owners

| Store | Writer | Main readers | What deletes from it (owner) | Run by | Backup |
|---|---|---|---|---|---|
| `~/.local/share/opencode/opencode.db` | the OpenCode service (outside this repository) | read-only: `oc_search`, `opencode_parts`, `usage_db_sources.ingest_opencode`, `oc_view_now`, `oc_strands` | session `DELETE /api/session/{id}` only, through `oc_history.prune` after `trim_plan` (sealed age starts at the later of the seal and Keep activation; Keep or a program ★ holds it, and new programs are not starred at birth; freestanding and program-idle rules stay) and a verified full original | `oc-history-sweep.timer`, daily and independent of the App; its installer also carries capture and census | B (15 min, daily; Library daily, logins emptied) |
| `~/.local/state/opencode-companion/usage.sqlite` | `oc_usage_db.build`, `usage_db_quota.sample` | `usage_totals`; exact quota witnesses; the fixed allocator demand snapshot; Tokens, lines and relay views | `usage_db_horizon.fold`: detail past 30 days becomes daily totals by provider, model, program, role and account, one session transaction and mark at a time; readings past 45 days keep six-hour cell edges by source and validity; one conversion to incremental vacuum, then page reclaim. The first apply waits for the App to contain reader commit `dc0212d9`, then latches. S4 code `02a41212`; evidence [ap:N953FQ] | daily at the end of the existing build; atomic `usage-horizon/status.json` feeds `usage:horizon`; Library copy keeps 14 days plus monthly | E (6 h) + `oc_usage_db.backup` |
| `claude-headless/host.sqlite3` + WAL | the Claude host's `Store` | the host's Readers and the App through host calls; the ledger's receipts | `Host.maintain_working_store` (closed-stream and legacy row retirement, 1 s slices), `Host.forget` (whole conversations History has verified), `Store.reclaim_pages`; WAL capped at 64 MiB; `VACUUM` only in a guarded restart's `--compact-store` | the host's own loop | F (6 h; Library weekly) |
| `agy_*` tables (in `host.sqlite3`) | `Store.agy_put` / `agy_event` | host reads, History capture, the ledger's Neon import | History's S2 Neon adapter (`oc_history._NeonTrimAdapter`, `trim_plan`, `write_originals`, `prune`) routes verified Neon executions to `Host.forget` after a 3-part original from P1 `export_original`; stays held under R3 until N1 makes `forget_neon` live on the host | `oc-history-sweep.timer` (effective with N1) | F |
| `claude-headless/rows.sqlite3` | the Projector, from the store | the host's row verbs, the App | per-session forget; rebuilt from the store, never backed up | the host | none (rebuilt) |
| `~/.claude/projects/` + host run folders | Claude Code natively; the host's launch | History capture, memory, `oc_claude_view` | `Host.remove_forget_files`, after `oc_history.prune` verified the original | as History's trim | C (15 min changed, daily) |
| Antigravity native store and Neon run-folder files (incl. `generation-‹N›/hooks.bin`) | the Antigravity CLI; the host's channel files (`antigravity.py` appends `hooks.bin`) | the host's `Runtime`, `agy_context.Transcript`, `oc_telemetry.agy_steps` (`hooks.bin`) | History's S2 Neon original archives run folders and native `conversations/<id>.db` (+ `-wal`/`-shm`) + `brain/<id>/` before routing to `Host.forget`; the host's forget (N1.2, advertised as `forget_neon`) deletes the run folder only; nothing under `~/.gemini` is deleted until N1.4 is cleared | as History's trim (effective with N1) | run folders in C; native folders join C at N1.4 |
| `history/archive.sqlite3` + full originals | `oc_history.capture` → `write_session`; `write_originals` before a trim | the App's History, `oc_search`, the engine feeds, memory L1 | none: permanent (rows are marked pruned, not removed); originals permanent; the sweep removes day-old hidden publication temps only | `oc-history-capture.timer` (15 min); `oc-history-sweep.timer` (daily export and trim; atomic `trim-status.json` for `history:trim`) | D (15 min, daily); Library monthly images |
| `engine/engine.sqlite3` | the engine keeper's `Store.write` | Meta, Seats, Switchboard, `oc.sh engine` | `Keeper._housekeeping` (P3 E3.2): at most one step or hourly piece per pass — 500-of-2,000 indexed `(age, rowid)` steps for deliveries/recoveries/once (7 days) and `meta_sessions`/journal (30 days); per-role `queue.edit`, `policy.prune`, `Switchboard.housekeeping`, History facts and stepped Meta kinds/carriers each in their own pass | `oc-engine.service` | A |
| memory `index.sqlite3` + `vectors/` (`~/.cache/opencode-companion/memory/`) | `oc.sh mem ingest` / `embed` | `oc.sh mem search`, Desk quotation check | `memory/retention.prune` (`e6f397d3`): per-level windows `L1 none · L2 2y · L3 180d · L4 none · L5 2y · L6 none` delete aged-out docs whole and refresh `vectors/`; census lines `store:memory-index` (42 GB) and `store:memory-vectors` (10 GB) | `oc-mem-*` timers (`cmd_ingest`) | M (daily; Library newest 3) |
| `~/.local/state/opencode-companion/memory/` (`desk/runs/`, `ingest.log`, `claims/`) | `oc_mem`, `oc_desk`, `oc-mem-claims` | Desk runs, diagnostics | mapped as `store:memory-state` (1 GB) and `memory:trim`; M1 rev 2.8 state-folder trim (`memory.housekeeping.trim`) not built yet | — | A |
| `memory-cap/events.sqlite3` | `oc_memory_cap.watch` | `oc_memory_cap.status` | `oc_memory_cap.prune`: command rows older than 7 days whose cgroup is gone | `oc-memory-cap-watch.service` | A |
| `history/host-rows.sqlite3` | `RememberedHostRows` (rewritten each walk) | the trim plan | rewritten whole; derived | History capture | A |
| `ManagerLibrary\workflowy\*.json` | the NEXUS daemon's `node.export` | the daemon (all loaded into memory), memory L2 | none: permanent, names never reused | the daily archive | lives in the Library |
| nexus-data | `oc_export` (+ `memory/gitwriter`) | Git, `oc.sh export status` | none (Git history) | `oc-export.timer` | K + Library capsule (newest 3) |
| `~/.local/share/opencode/shell/*/*.out` | the opencode-pty daemon | OpenCode | OpenCode 2.4.5's `shell-output-cleanup` (`core/src/shell.ts:55, 196–245`): files of shells not running, mtime past 7 days; outlive session DELETE until then | the OpenCode service, hourly | not backed up |
| `~/.local/share/opencode/tool-output/` | the OpenCode service (`ToolOutput`: results too large to send inline) | the model, by path | OpenCode 2.4.5's `ToolOutput.cleanup` (`core/src/tool-output.ts:15, 48–56`): mtime past 7 days | the OpenCode service, at start and hourly while files remain | not backed up |
| `~/.local/share/opencode/snapshot/` | the OpenCode service (worktree snapshots) | OpenCode | none found in 2.4.5's `core/src/snapshot.ts` | — | not backed up |
| `~/.local/state/opencode-companion/openai-usage-YYYY-MM-DD.jsonl` | the proxy's sole tap writer, by UTC write date; live at its restart | `oc_usage_db.build`; diagnostics share `usage_db_sources.tap_files()` | a day at least 7 days old leaves only after committed ingest reaches EOF and it is unchanged for 24 hours; `oc.sh usage_db retire_tap` retires the old single file at activation after old proxy writers drain. Writer code `3e2961f4`; evidence [ap:N953FQ] | each build, after ingest commits | not checked here |
| `~/.local/state/opencode-companion/conductor-bookkeeping/‹program›/` | `conductor_bookkeeping.OperationJournal` (one folder per operation) | the bookkeeping runtime; finished repeats read `journal.json` first | final receipt cuts input to identity; `pack_finished` repairs old cuts, abandons sealed unfinished operations and packs folders after 14 days or History's completed program trim into verified monthly Library files; unsealed unfinished inputs and whole return projections stay | `execute_step`, `execute_handoff` at the finish; `oc-census.service` daily pack before census; `oc_history.prune` at the completed trim; `pack-status.json` feeds `bookkeeping:cut` | A; monthly packs live in the Library |
| `~/.local/state/opencode-companion/view-summaries/v2/` | `oc_view_cache` | `oc.sh view`, the boom's history | `oc_view_cache` drops entries idle 7 days (`IDLE_SECONDS`); `questions/*.json` permanent by contract (the boom's history, never swept) | on use | not checked here |
| `~/.local/state/opencode-companion/telemetry/` | `oc_telemetry` (parsed-message cache per session) | `oc.sh telemetry`, the App's program views | `oc_telemetry.cache_sweep`: entries idle 7 days, superseded or with removed sources, every six hours | on use | not checked here |
| `/var/lib/opencode-companion/runtime` (`store:runtime-source`) | `published_source.py` (`select_published` / `materialize`: per-commit trees hardlinked to `blobs/`) | `scripts/oc.sh`, `source_entry.sh`, every unit and service | none yet (`published_source.py` removes staging only; old commit trees and their `__pycache__/*.pyc` files stay); mapped in census as `store:runtime-source` (2 GB alarm + 200,000-entry walk ceiling) | — | not backed up (re-materialized from Git) |
| `~/oc-worktrees` and `E:\__daniel347x\__Dan_Root\__repos\oc-worktrees` (`scratch:worktrees`) | workers and Conductors (`git worktree add`) | active worker sessions | each worker/integrator removes its own worktree after landing (`git worktree remove`); no automatic pruner; mapped in census as `scratch:worktrees` (`~/oc-worktrees` daily on ext4; E: `oc-worktrees` weekly on 9P) | manual / worker cleanup | not backed up (scratch) |
| `E:\WSL-Backup\` and the Library set | `oc_backup.run_snapshot`, `run_library` | `oc.sh backup status`, verify, restore | `plan_thinning` and `plan_library_thinning` (ladder counts; stopped by a latched shrink alarm) | `wsl-backup-*` timers | — |
| Workflowy itself | every agent and Dan | everyone | the daily archive and `carry_forward` only | `oc-archive-daily.timer` | G (nodes cache, hourly) |

## The gaps, read off this table

- No age or size limit at all: the `agy_*` tables, the Antigravity
  native store and Neon run folders (`hooks.bin` included), History's archive,
  `~/.local/state/opencode-companion/memory/` (`store:memory-state`, awaiting M1 rev 2.8 trim),
  `/var/lib/opencode-companion/runtime` (`store:runtime-source`, no old-tree pruner yet),
  `~/oc-worktrees` and E: `oc-worktrees` (`scratch:worktrees`, manual cleanup),
  the Workflowy archive files, OpenCode's `snapshot/`, and `view-summaries/v2/questions/`
  (permanent by contract).
- Bounded by per-level windows: `memory index.sqlite3` and `vectors/` (`e6f397d3`:
  `L1 none · L2 2y · L3 180d · L4 none · L5 2y · L6 none`; census lines 42 GB and 10 GB).
- Bounded by age, outside this repository: OpenCode 2.4.5 deletes shell `.out` and
  `tool-output/` files past 7 days and releases those shells' pipes in the PTY daemon;
  whether the daemon's memory levels off past day 7 is still being observed (see
  [PTY](opc-pty.md)).
- Bounded by idleness here: the `view-summaries/` and `telemetry/` caches (7 days).
- `opencode.db` shrinks only by whole-session deletes, and only while the Manager App
  runs its History sweep.
- Every backup group's copy count is bounded; the bytes per copy follow the store.
