# The WSL backup: tiers, groups, guards, the Library set and status

**Beacon tag:** `opc-backup`. Related: `opc-history` (History's own 15-minute capture,
installed together with these units) and the [store view](opc-stores.md) (which store
each group copies).

**Scope:** `oc.sh backup` (`scripts/oc_backup.py`) as it runs today: the five system
timers plus `OnSuccess`-triggered `wsl-backup-library.service`, the groups each tier copies into `E:\WSL-Backup\`, the guards around its one
delete, the separate credential-free Library set in the Manager Library, and the
readers of its status (the CLI, the Manager App's 💾 box, the Windows watchdog).
Configuration: `config/backup.json` (groups, ladder, shrink limits, stale and busy
minutes); units: `scripts/systemd/wsl-backup-*`. People's guide: `docs/backup.md`.
Status and unit-split implementation: P4 §9 (`3a456d98` [ap:XH67GS]; Library split [ap:LCUDLA]).

## Tiers and groups

```mermaid
flowchart TD
    T15["wsl-backup-15m.timer · every 15 min"]
    T1h["wsl-backup-1h.timer · hh:05"]
    T6h["wsl-backup-6h.timer · 00/6:20"]
    Tday["wsl-backup-daily.timer · 05:15<br/>service: backup run --tier daily<br/>TimeoutStartSec=3600 · OnSuccess=wsl-backup-library.service"]
    Slib["wsl-backup-library.service · OnSuccess= (no timer)<br/>service: backup library<br/>TimeoutStartSec=10800 (3 h)"]
    Twk["wsl-backup-weekly.timer · Sun 05:45<br/>verify"]
    Run["run_snapshot (single-flight run lock)<br/>check_root → pack each group of the tier<br/>→ receipt → shrink_alarms → plan_thinning"]
    A["A tree: ~/.config, companion state,<br/>registries and logins (15m, daily)"]
    B["B sqlite: OpenCode opencode.db (15m, daily)"]
    C["C tree: Claude transcripts + host run folders<br/>(15m changed files over a daily base)"]
    D["D sqlite: History archive.sqlite3 (15m, daily)"]
    E["E sqlite: usage.sqlite (6h)"]
    F["F sqlite: host.sqlite3 (6h)"]
    G["G nodes: Workflowy nodes-cache snapshot (1h)"]
    HIJ["H daemon settings · I rebuild facts ·<br/>J Claude binary versions (daily)"]
    K["K git: every clone under __repos (daily)"]
    L["L tree: the engine's Library folder (daily)"]
    M["M sqlite: memory index.sqlite3 (daily)"]
    Lib["run_library (same single-flight lock; excludes ordinary K)<br/>daily set, weekly host DB + transcripts,<br/>memory and nexus-data items → Library"]
    Local["E:\\WSL-Backup\\ (marked root)"]
    LibDir["ManagerLibrary\\system-backup\\"]

    T15 --> Run
    T1h --> Run
    T6h --> Run
    Tday --> Run
    Tday -- "OnSuccess=" --> Slib --> Lib
    Twk --> Verify["verify_backup (checksums, quick_check,<br/>git fsck, Library)"]
    Run --> A & B & C & D & E & F & G & HIJ & K & L & M
    A & B & C & D & E & F & G & HIJ & K & L & M --> Local
    Lib --> LibDir
```

Every database is copied only through `sqlite_snapshot`: SQLite's online backup into a
staging folder on the Linux disk, then `quick_check`. The rows file
(`rows.sqlite3`) is deliberately not copied: the host rebuilds it from `host.sqlite3`.

## The guards around the one delete

```mermaid
flowchart LR
    Check["check_root: absolute, outside home,<br/>not / or a drive, marker file present"]
    Shrink["shrink_alarms: a group 30 % smaller,<br/>emptied or missing → latched alarm"]
    Ack["oc.sh backup ack<br/>(after checking the sources)"]
    Plan["plan_thinning: ladder 15m 8 · hourly 12 · 6h 8 ·<br/>daily 14 · weekly 8 · monthly 12;<br/>max 4 removals per run"]
    LPlan["plan_library_thinning: daily 14 + monthly firsts,<br/>weekly 4, memory and nexus-data newest 3"]
    Del["guarded_delete: the tool's only delete"]

    Check --> Shrink
    Shrink -- "alarm latched" --> Ack
    Shrink -- "no alarm" --> Plan --> Del
    Shrink -- "no alarm" --> LPlan --> Del
```

The Library set is credential-free by best effort: `collect_library_secrets` gathers
known secret values in memory, `library_scrub_sqlite` empties credential tables and
masks values on the staged copy, and a scrub that cannot finish never blocks the copy.

## Reading it back

```mermaid
flowchart LR
    Status["status_report<br/>oc.sh backup status [--json]<br/>receipts plus each service's last result,<br/>start, duration and MemoryPeak"]
    App["Manager App: backup_status.BackupStatus<br/>(GET /api/backup/status, 45 s reuse)<br/>→ backup-warning.js createWatch<br/>→ titlebar-item.js OCTitleBarItem.mount<br/>(amber 💾 after 5 min of red)"]
    Receipts[("E:\\WSL-Backup\\receipts\\<br/>last-success, current-run, ALARM, library-last-run")]
    Units["systemctl show wsl-backup-*.service<br/>failed or timed out → red<br/>a newer good tier run clears it"]
    Watch["Windows watchdog<br/>wsl_backup_watchdog.ps1 (hourly)<br/>reads the receipt files itself"]
    Restore["restore_group (to a side folder)<br/>restore_in_place (B, D, E, F; refuses<br/>while the owner runs; moves the old aside)<br/>restore_git_group (K)"]

    Receipts --> Status --> App
    Units --> Status
    Receipts --> Watch
```

`status_report` reads receipts and the systemd services' last results (including
`wsl-backup-library.service`): the newest good run against `stale_minutes` (45 minutes),
the newest daily base and the Library set against theirs (1,560 minutes each), a run
still marked running past `busy_fail_minutes` (`daily` 60 minutes, `library` 180 minutes),
the last Library run's recorded outcome, and latched alarms. A snapshot and a Library set
are each published whole, by one rename at their end. `wsl-backup-daily.service` runs
the daily groups alone under `TimeoutStartSec=3600` and chains
`wsl-backup-library.service` via `OnSuccess=wsl-backup-library.service`; the Library
unit runs `oc.sh backup library` under `TimeoutStartSec=10800` (3 h) and no Library item
moves to the weekly unit. Any service stopped at its `TimeoutStartSec` is red
immediately, even with fresh receipts from another tier. A newer good run of the same
tier (a newer good Library receipt for `wsl-backup-library.service`) clears that old unit
failure; a different tier, a skipped run, or an earlier base does not. Missing
`MemoryPeak` is unknown, never red. The App consumes this verdict; the Windows watchdog
retains its independent receipt and WSL-availability checks. The census owns the
45-minute daily-run, 500 GB snapshot-set and 1 TiB free-disk lines.

## What grows

- `E:\WSL-Backup\` and the Library grow with the stores they copy; the ladder and the
  Library rotation bound the number of copies, not their size.
- Thinning stops entirely while a shrink alarm is latched.
