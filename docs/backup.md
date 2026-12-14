# The WSL backup

`oc.sh backup` (`scripts/backup/{catalog,decisions,vault,health,engine}.py` behind the 249-line
`scripts/oc_backup.py` CLI shim; settings in `config/backup.json` v2) backs up WSL home data,
selected Windows files and local Git work into **`E:\WSL-Backup\`** (`/mnt/e/WSL-Backup`),
outside the home and not uploaded. The separate daily set goes to the Manager Library, also on
E:, where this system ends. Copying the Library off this machine is the user's own, with their
own tools, outside this system (recommended; Dan's SyncBack → `D:` at 09:00 → Backblaze is one
example). Architecture: `docs/architecture/opc-backup.md`. Plan: `[ap:UT4IK9]`. MasterSpec v2:
`[ap:K22O85]` (`[ap:64F35O]`).

Check it all with one read-only command:

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup status        # --json for the App
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup unaccounted   # unrecognized watched-root items
```

## What is copied, and how often (Asset Catalog v2)

`config/backup.json` (`schema_version: 2`) declares every asset explicitly with a criticality
(`critical` | `standard`), an independent `retention_domain`, and a `shrink_policy` (`strict` |
`floor_only` | `off`). `backup.catalog.load_catalog` merges active `allowlist` decisions and
refuses bare catch-all roots (`.config`, `.local/state/opencode-companion`, `.claude`, `$HOME`,
`/`) in any critical tree group.

| Group | Kind | Tiers | Domain · Shrink | What |
|---|---|---|---|---|
| **A** | `tree` | `15m`, `daily` | `ladder` · `strict` | **Explicit allowlist (~60 MB):** `.config/{opencode,opencode-companion,workflowy-mcp,systemd,gh,uv,antigravity,OC-SENTINEL-DO-NOT-DELETE}`, optional `.config/lazygit` and `.config/zed`, `.claude.json`, `.claude/{settings*,remote-settings*,policy-limits*,plugins,skills,OC-SENTINEL*}`, `.claude-third`, `.claude-work` (excl. ephemeral subdirs), `.codex`, `.codex-2`, `.ssh`, `.databucket`, `.amr`, dotfiles, explicit small companion state (`billing-identity`, `claude-annual-enrollments`, `transcription-pane/{chatgpt-switch,opencode-managers}.sqlite3`, `delete-guard/mode.json`, `opencode-payload-proxy`). Never bare `.config`, `.local/state/opencode-companion`, or `.claude`. |
| **N** | `sqlite` | `15m`, `daily` | `engine` · `strict` | **Engine Room database** (`~/.local/state/opencode-companion/engine/engine.sqlite3`), promoted out of `A` into its own online SQLite group (`folder: "engine"`, zero 256 MB cap cliff). Also included in the daily Library set. |
| **B** | `sqlite` | `15m`, `daily` | `ladder` · `strict` | OpenCode's database (`~/.local/share/opencode/opencode.db`). |
| **C** | `tree` (delta) | `15m`, `daily` | `ladder` · `strict` | Claude transcripts (`~/.claude/projects`), host run folders (`claude-headless`, excl. `host.sqlite3*`, `rows.sqlite3*`, and `antigravity-{removing,parked,restoring}/`), plus optional `.gemini/antigravity-cli/{conversations,brain,annotations}` (`optional_absent` if missing, never `red`). 15m saves files changed since the daily base. |
| **D** | `sqlite` | `15m`, `daily` | `ladder` · `strict` | History's database (`archive.sqlite3`, `only_when_changed: true`; kept current by `oc-history-capture.timer` at :10/:25/:40/:55). |
| **E** | `sqlite` | `6h` | `usage` · `strict` | Usage database (`usage.sqlite`, 00:20/06:20/12:20/18:20; its own 04:30 Library backup is unchanged). |
| **F** | `sqlite` | `6h` | `host` · `strict` | Claude host database (`host.sqlite3`, only that file; the host retired `rows.sqlite3` on 2026-12-12, `4b8caf96`, and deletes any it finds each time it opens `host.sqlite3`). |
| **G** | `nodes` | `1h` | `nodes` · `floor_only` (`min_nodes: 1000`) | Workflowy nodes cache: the snapshot named by `cartographer_jobs/.coherence/*/manifest.json` (:05). `floor_only` prevents daily Workflowy archiving from false-alarming. |
| **H** | `tree` | `daily` | `ladder` · `off` | Workflowy daemon's `archive_folder.json`, `broker_token`, and pre-delete exports (`nexus_backups\`). |
| **I** | `rebuild` | `daily` | `ladder` · `off` | Version manifests, dpkg/unit lists, `/etc` pieces (root-only files via narrow sudo rule), repo-local files, five AutoHotkey Startup shortcuts, and checkout patches (`git --no-optional-locks`). |
| **J** | `tree` | `daily` | `claude` · `off` | Claude Code versions (`.local/share/claude/versions`) and known-good runtime binaries (`.local/state/opencode-companion/{claude-code-known-good,antigravity-known-good}`); `only_when_changed: true`, newest 2 copies retained. |
| **K** | `git` | `daily` | `git` · `strict` | Local Git stores and working changes for ordinary clones under `__repos`. |
| **L** | `tree` | `daily` | `ladder` · `floor_only` (`min_files: 1`) | Engine's Library folder (`‹library_dir›/engine`, via `root_key: "library_dir"`; never re-enters the Library's own daily set). |
| **M** | `sqlite` | `daily` | `memory` · `strict` | Manager memory search index (`~/.cache/opencode-companion/memory/index.sqlite3`, including paid embeddings): 1 local copy, 3 in `system-backup\memory\`. |
| **S** | `tree` (delta) | `daily` | `state` · `floor_only` (`min_files: 0`) | Durable non-15m companion operational state moved out of `A`: `conductor-bookkeeping`, `view-summaries/v2/questions`, `memory/{desk,claims}`, `archive`, `dictation`, `read-aloud`, `asks`, `inbox-agent`, `delete-guard/reviews`, `relay`, `stream-native`, `memory-cap/events.sqlite3`, and `openai-usage-*.jsonl`. |

**SQLite capture & incidental hot-journal recovery.** Declared SQLite groups (`B`, `D`, `E`, `F`,
`M`, `N`) are copied only by SQLite's one-step online backup into `/var/lib/wsl-backup/stage`
(Linux disk), checked with `PRAGMA quick_check`, then compressed (large DBs with parallel gzip
workers) — never a raw copy of a live `.db`, `-wal`, or `-shm`, and with zero 256 MB inline-size
cap cliff. A copy the Linux disk cannot hold (database + WAL + 8 GB reserve) is refused
(`NoRoomError`, failing immediately). Inside tree groups (`A`, `C`, `S`), incidental SQLite files
(such as `events.sqlite3` in `S`) also use online `sqlite_snapshot(mode=ro)`. If a read-only open
hits `readonly` beside a `-journal` sidecar, `sqlite_snapshot` copies the database and journal
strictly read-only into Linux staging, rolls back the private staged copy, verifies `quick_check`,
and packs it with informational notice `staged_hot_journal_recovered` (**zero writes to source**).
If recovery still fails, it records a typed non-critical notice (`incidental_sqlite_unrecoverable`,
state `degraded`, exit `0`, Last-Good Pin active) instead of failing the run or halting thinning.
Symlinks are stored as symlinks, never followed. `parse_check` files (`~/.claude.json`, etc.)
retry once and fall back to the last good copy (`parse_check_fallback`, `degraded`).

**Git data (K) and `nexus-data` Library capsule.** `groups.K.roots` lists parent directories
whose immediate children are ordinary clones (a real `.git` directory). One archive per clone holds
its common Git store (refs, reflogs, objects, stashes, staging indexes, linked worktree metadata)
plus Git-reported working overlays and removal lists. Ref names and object IDs are read through
Git and frozen with the durable indexes and reflog prefixes on Linux disk. Git's `pack-objects`
then materializes the objects those captured refs, reflogs and indexes need, reading the source
object store through a temporary private alternate. The alternate is removed before connectivity
checking, so the archive is self-contained; live object files are never copied one by one.
Transient `FETCH_HEAD`, `COMMIT_EDITMSG`, `MERGE_MSG` and `ORIG_HEAD` files (including linked
worktree copies) are omitted. Git is read without optional locks, clean filters, or fetching;
each repository gets one capture attempt, not a retry loop. A single
day's missed repo emits `git_repo_missed_once` (`degraded`, Last-Good Pin holds its last good
snapshot); two consecutive daily misses of the same repo turn `state` `red`. `groups.K.second_root`
defaults to `null` (copies stay on E: unless Dan opts into D:). Git commands default to a
600-second allowance (`command_timeout` overrides it), accommodating the live native object pack
without changing the daily or Library timers. Separately, `library_repository`
captures `/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data` (including `memory/` and all
program records) as a daily Library recovery capsule in `system-backup\nexus-data\` (newest 3
good copies, checked with offline `git fsck`, Git bytes intact and not credential-masked).

## Where it goes, retention domains, and `health.json`

- **Snapshots (`E:\WSL-Backup\snapshots\`):** `YYYYMMDDTHHMMZ-15m|daily\` (`A`, `B`, `C`, `D`,
  plus `H`, `I`, `L` in daily bases), `…-15m|daily-engine\N.sqlite3.gz`, `…-6h-usage\E.sqlite3.gz`,
  `…-6h-host\F.sqlite3.gz`, `…-1h-nodes\G.json.gz`, `…-daily-claude\J.tar.gz`,
  `…-daily-git\K-‹n›.tar.gz`, `…-daily-memory\M.sqlite3.gz`, and `…-daily-state\S.tar.gz` +
  `S-manifest.json.gz`. Each folder carries `receipt.json` (with per-group `catalog_fingerprint`,
  checksums, and notices) and is published whole by one rename.
- **Unconditional per-domain retention:** `plan_thinning` and `plan_library_thinning` run after
  every capture, bounded by `max_removals_per_run: 4` per domain:
  - `ladder`: 8×15m, 12×hourly, 8×6h, 14×daily; no weekly or monthly tier
    (`weekly: 0`, `monthly: 0`; + `depends_on` closure). This shared-folder cut applies to
    `A`, `B`, `C`, `D`, `H`, `I`, `L`, and `V`, not just the large `B` and `C` groups.
  - `engine` (`N`): 8×15m, 12×hourly, 14×daily, 4×weekly
  - `usage` (`E`): 4×6h, 7×daily · `host` (`F`): 4×6h, 7×daily, 4×weekly
  - `nodes` (`G`): 24×1h, 14×daily, 8×weekly · `claude` (`J`): newest 2 · `memory` (`M`): newest 1
  - `git` (`K`): newest 1, 14×daily, 4×weekly · `state` (`S`): 14×daily, 4×weekly
  - Library: `library-daily` (14×daily + monthly firsts), `library-weekly` (4×weekly),
    `library-memory` (newest 3), `library-repository` (newest 3); `exports` never rotates.
  These are copy-count windows, not a byte cap: growing sources grow the retained copies,
  dependencies and Last-Good Pins retain needed snapshots, and a latched domain alarm pauses
  that domain's thinning. Preview with `oc.sh backup prune --dry-run --json`, then apply with
  `oc.sh backup prune --apply --json`; each call retains the configured per-domain removal cap.
- **Authoritative receipts (`E:\WSL-Backup\receipts\`):**
  - **`health.json`** (`schema_version: 2`) — single atomic 3-state health truth (`ok | degraded | red`)
    published only by `backup.health.publish_health` under `run.lock`. Also writes backward-compatible
    `last-success.json` / `library-last-success.json` on `ok | degraded` (never on `red`) beside
    `current-run.json`, `last-run.json`, `last-failure.json`, `runs.jsonl`, `library-last-run.json`,
    and `verify-last-run.json`.
  - **`alarms.json`** (`schema_version: 2`) — per-domain latched shrink/missing alarms (replaces
    legacy global `ALARM.json`, which is migrated once automatically). A latched alarm in domain
    `D` pauses thinning ONLY for domain `D` (and dependent Library sets), never sibling domains.
    Changing a group's declared scope changes `catalog_fingerprint` and emits a one-shot
    `baseline_reset` instead of a false shrink alarm; approved deletes offset baselines via
    `shrink-credits.json`. Acknowledge with `oc.sh backup ack [DOMAIN | --all]`.
  - **`deletes\dr-*.json`** — read-only atomic mirror of approved-delete receipts from
    `~/.local/state/opencode-companion/backup/decisions/receipts/`.

## Three-state health & observers

- **`ok` (exit `0`):** All 6 tiers (`15m`, `1h`, `6h`, `daily`, `library`, `verify`) fresh and
  clean, zero unacknowledged alarms on strict critical domains, zero non-informational notices.
  Informational notices (`baseline_reset`, `staged_hot_journal_recovered`, `optional_absent`,
  `ignored_degraded`) and pure `watched_root_unaccounted` items keep `state == "ok"`.
- **`degraded` (exit `0`):** Non-critical item notice (`incidental_sqlite_unrecoverable`,
  `parse_check_fallback`, `git_repo_missed_once`, or `degraded_capture`). Revealed immediately
  from run #1 in `oc.sh backup status` with a Last-Good Pin on the newest clean snapshot; any
  persistent cataloged notice reaching `consecutive >= 2` enters `health.json.unaccounted[]`
  (`source_kind: "degraded_capture"`) so `oc_census` raises a standing item, while keeping the
  Manager App 💾 box and Windows watchdog quiet. A `git_repo_missed_once` escalates to `red` on
  day 2.
- **`red` (exit `1`):** Vault root missing/unmarked, staging disk full, critical asset failed or
  missing a required source (>5% unreadable), any tier stale without an active long run within
  `busy_fail_minutes`, a failed/timed-out `wsl-backup-*.service` without a newer `ok|degraded` run
  of that same tier, Group `K` repo missed 2 consecutive days, latest `verify` failed, unacknowledged
  alarm on a strict critical domain, or missing/corrupt `health.json`.

All four observers read the one `receipts/health.json` contract and compute ages live from
immutable UTC timestamps (`published_at`, `tiers[t].last_good_at`), so an hourly/daily publish
never masks a stale `15m` tier:
- **CLI:** `oc.sh backup status [--json]` (`evaluate_health` is strictly read-only).
- **Manager App:** `transcription-pane/backup_status.py` (`BackupStatus`, 45 s cache) accepts
  `ok | degraded | red` and forwards `notices` and `unaccountedCount`; `static/backup-warning.js`
  (`createBackupWatch`) shows the amber 💾 box ONLY after 5 unbroken minutes of `red` (or History
  `captureState` `failed`/`stale`), keeping `degraded` and `unaccountedCount > 0` quiet.
- **Windows watchdog:** `scripts/windows/wsl_backup_watchdog.ps1` (`wsl-backup-watchdog` task)
  reads `E:\WSL-Backup\receipts\health.json` directly and notifies on missing root marker,
  missing/stale `health.json` (>60 min), `state == "red"`, `15m` >45 min stale without an active
  long run, or WSL down; never notifies on `degraded` or `unaccounted_count > 0`.
- **Store census (`oc_census`):** `backup:unaccounted` reads `receipts/health.json` and raises
  one standing item via `oc.sh standing item raise` when `unaccounted_count > 0`; `store:backup-decisions`
  watches `~/.local/state/opencode-companion/backup` (0.1 GB windowed, 90-day consumed prune);
  `backup:{unit}` covers all six `wsl-backup-*.service` units including `wsl-backup-library.service`.

## Unrecognized-path surfacing & approved-delete loop

Because Group `A` is now an explicit allowlist, `backup.engine.scan_unaccounted` shallow-scans
`watched_roots` (`.config`, `.local/state/opencode-companion`, `.claude`), excluding declared
assets, `known_unbacked`, `known_ephemeral`, and active `ignore`/`allowlist` decisions (persisting
transient-process suppression counts in `/var/lib/wsl-backup/unaccounted-seen.json`), and also
surfaces persistent cataloged degraded captures (`consecutive >= 2`).
The regenerable App process registration is declared ephemeral by the exact
`pane.registration.json` entry under `.local/state/opencode-companion`, not a wildcard or
a Group `A`/`S` source. The separate `.local/state/opencode-companion/engine.sqlite3` has no
catalog rule and remains unaccounted; Group `N` covers only `engine/engine.sqlite3`.

All decisions live in one ext4 ledger at `~/.local/state/opencode-companion/backup/decisions/`
(`0700`/`0600`, `<1 ms` `decisions.lock`, strict lock order `run.lock → decisions.lock`,
`expires_at: null`, shared by `backup.vault` and `opc-delete-guard` — **never toggle
`opc-delete-guard` to `shadow` or `off`**):

```bash
# 1. Inspect unrecognized paths with disk witness and live holder evidence
bash …/oc.sh backup unaccounted [--json] [--all]

# 2. Record a decision: delete (optionally executing immediately via backup.vault), ignore, or allowlist
bash …/oc.sh backup decide \
  --action delete --by-role manager --by-ref "[ap:REF]" --reason-file - --apply \
  /home/daniel347x/.config/some-leftover-dir <<'EOF'
Reason for removal.
EOF

# Other actions / verbs (all have zero delete_guard PREFILTER tokens):
bash …/oc.sh backup decide --action ignore    --by-role manager --by-ref "[ap:REF]" --reason "..." /path
bash …/oc.sh backup decide --action allowlist --group A --by-role manager --by-ref "[ap:REF]" --reason "..." /path
bash …/oc.sh backup decide --cancel bd-YYYYMMDDTHHMMSSZ-xxxxxxxx
bash …/oc.sh backup apply-decisions [DECISION_ID] [--takeover-shell]
```

- **Product-code door (`--apply` / `apply-decisions`):** `backup.vault.execute_approved_delete`
  never takes `run.lock`, verifies non-root / non-`MANAGED` / non-vault bidirectional containment,
  parent realpath, `(st_dev, st_ino, entry_type)`, `-shm`-immune file `max_data_mtime_ns`,
  `SingletonLock` PID liveness, and `/proc/*/fd` zero open fds; deletes bottom-up via `O_NOFOLLOW`
  + `dir_fd` + `fstat` inode pinning (zero shell `rm`); records shrink credits (`shrink-credits.json`)
  for strict backed sources; writes the delete receipt LAST and mirrors it atomically to
  `E:\WSL-Backup\receipts\deletes\dr-*.json`; then moves the decision `active/ → consumed/`.
- **Shell door (`opc-delete-guard` step 4):** An active `delete` decision also lets an agent's
  static shell delete pass `opc-delete-guard` in `enforce` mode with **zero Opus reviewer calls**
  (`allowed_by_decision`, stamping `admitted_at` and later reconciling to `consumed/` +
  `shrink-credits.json` on `run_tier`; see `docs/delete-guard.md`). Vault execution skips any
  shell-admitted target (`admitted_to_shell_pending`) unless explicitly given `--takeover-shell`.
- **Headless Chrome hygiene (`scripts/headless_chrome.sh`):** All headless Chrome / Playwright
  screenshot and DOM-dump commands must run through `bash scripts/headless_chrome.sh …`, which
  allocates `/tmp/oc-chrome-XXXXXX`, sets `XDG_CONFIG_HOME` / `XDG_CACHE_HOME` inside it, passes
  `--user-data-dir`, enforces a kill-after timeout, and cleans up on `EXIT`/`INT`/`TERM` even if
  the browser is `SIGKILL`ed — preventing orphaned profiles under `~/.config`.

## The Library copy (daily, best-effort credential scrub)

`oc.sh backup library` runs in its own independent scheduled unit (`wsl-backup-library.timer` at
**05:35**, `wsl-backup-library.service` with `TimeoutStartSec=10800` / 3 h; **no `OnSuccess=` on
daily**), sharing `run.lock` (`library_lock_wait_seconds: 3600`) so a daily base failure or
timeout never starves the Library. It builds from the newest good local snapshots into
**`E:\__daniel347x\__Files\ManagerLibrary\system-backup\`** (marker `oc-backup:library`):
`daily\YYYYMMDDTHHMMZ-library\` (`A`, `N`, `B`, `C` changed files, `G`, `H` settings, `I`),
`exports\…-exports\` (never rotated), `memory\…-daily-memory\` (`M`, newest 3),
`nexus-data\…-daily-nexus\K-0.tar.gz` (newest 3), and weekly (from Sunday)
`weekly\…-weekly-transcripts\` and `weekly\…-weekly-host\`. Each folder is built in
`E:\WSL-Backup\.staging-library\`, checked, and moved in atomically outside SyncBack's
`08:45–09:15` window (a SyncBack-window deferral is recorded, not a failure; `wsl-backup-1h.timer`
catches up after 09:15).

**Credentials (`library_credentials: "none"`):** Credential files in `library.omit` are left out;
OpenCode's `credential`, `account`, `control_account`, and `account_state` tables are emptied with
`secure_delete` + `VACUUM INTO`; known secret values (gathered into memory only) are masked across
files and verified on staged copies. Best effort: never fails a run or turns `status` red.

## Verify (weekly) and Schedules

Six system timer+service pairs live in `/etc/systemd/system` (installed dynamically from
`scripts/systemd/wsl-backup-*.{service,timer}` via `oc.sh backup units --install`, running as
`daniel347x` at idle I/O priority):

1. `wsl-backup-15m.timer` (`:00/:15/:30/:45`, `TimeoutStartSec=600`) — `run --tier 15m` (`A`, `N`, `B`, `C` delta, `D`)
2. `wsl-backup-1h.timer` (`:05`, `TimeoutStartSec=3600`) — `run --tier 1h --library-catch-up` (`G` + Library catch-up)
3. `wsl-backup-6h.timer` (`00/06/12/18:20`, `TimeoutStartSec=5400`) — `run --tier 6h` (`E`, `F`; waits up to `six_hour_lock_wait_seconds=3600` on `run.lock`)
4. `wsl-backup-daily.timer` (`05:15`, `TimeoutStartSec=3600`) — `run --tier daily` (`A`, `N`, `B`, `C` full, `D`, `H`, `I`, `J`, `K`, `L`, `M`, `S` delta; **no `OnSuccess=`**)
5. `wsl-backup-library.timer` (`05:35`, `TimeoutStartSec=10800`) — `library` (waits up to 3600 s on `run.lock`)
6. `wsl-backup-weekly.timer` (**Sunday `09:30`**, `TimeoutStartSec=7200`) — `verify` (waits up to `verify_lock_wait_seconds=3600`, strictly past worst-case daily + Library + SyncBack)

`oc.sh backup verify` checks every packed file's SHA-256 across local snapshots and Library sets,
C/S delta bases, tar/JSON/SQLite integrity (including Group `N` and inline SQLite without cap),
offline `git fsck --full` on K and `nexus-data`, and mirrored delete receipts in
`E:\WSL-Backup\receipts\deletes\` (schema integrity + disk absence unless a new inode replaced
it). A `15m` run that lands while a long run holds `run.lock` is an expected skip (failing only
past `busy_fail_minutes`: `default` 40 m, `6h` 120 m, `daily` 60 m, `library` 180 m, `verify` 90 m).
Runs exit `0` on `ok` or `degraded`, `1` on failure, and `3` when an alarm latches.

## Restore

Into a new side folder (any v1 or v2 group, `A`–`S`, `N`):

```bash
bash …/oc.sh backup restore N --from 20261209T1015Z-15m-engine --to /mnt/c/tmp/restore-n
bash …/oc.sh backup restore B --from 20261209T1015Z-15m --to /mnt/c/tmp/restore-b
bash …/oc.sh backup restore C --from 20261209T1015Z-15m --to /mnt/c/tmp/restore-c   # base + delta
bash …/oc.sh backup restore K --from 20261209T0515Z-daily-git --repo my-repo --to /mnt/c/tmp/recover-repo
```

For the Library's `nexus-data` capsule, verify `K-0.tar.gz` against its receipt, unpack into a new
empty folder, run `git --git-dir=NEW_FOLDER/git fsck --full`, and reconstruct via
`checkout-index --all` + overlays/removals. Group `I`'s `windows-startup/` holds the five
AutoHotkey `.lnk` shortcuts.

**A database back in place (`B`, `D`, `E`, `F`, `N`):** `restore GROUP --from SNAPSHOT --in-place`
refuses while the owner runs (`owner_running`: open fds, ports, locks, or systemd units) and names
what to stop; it never stops anything. It verifies `PRAGMA quick_check` in staging, moves the
current database and `-wal`/`-shm`/`-journal` aside as `….before-restore-STAMP` (never deleting),
and hard-links the checked copy in without old sidecars.
- **Group `F` (`host.sqlite3`):** nothing else to delete. Since `4b8caf96` (2026-12-12) the host
  keeps no `rows.sqlite3`; when it opens `host.sqlite3` it removes any `rows.sqlite3` and its
  `-wal`/`-shm` left beside it (`claude_headless/store.py`). Old set-aside `rows.sqlite3.bad-*`
  files are not touched.
- **Group `N` (`engine.sqlite3`) L1 restore marker & W2-A gate:** `restore_in_place` atomically
  writes `~/.local/state/opencode-companion/engine/restore-marker.json` (`0600`) so `Store.open()`
  freezes non-terminal messages and rearmable reviews to `held (why='restore')`. Group `N`'s
  `restore.in_place_enabled` is `true` since Engine Room Destination `[ap:TE5SN4]` `W2-A` landed
  `Store.open()`'s marker reader (`95e4ab71`, 2026-12-10). A live `restore N --in-place` still
  waits until the running `oc-engine.service` is proved on a commit that contains it
  (`git merge-base --is-ancestor`; `docs/architecture/opc-backup.md`). `restore N --to <side_dir>`
  works at any time.

## Install (once per machine)

```bash
bash …/oc.sh backup init               # marked destinations and /var/lib/wsl-backup (sudo)
bash …/oc.sh backup units --install    # install/enable all 6 backup timer pairs + History capture (sudo -n)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\__daniel347x\__Dan_Root\__repos\opencode-companion\scripts\windows\wsl_backup_watchdog.ps1' -Install
```

`oc.sh backup units` without `--install` lists the timers and service states without changing
units. The narrow sudo rule for root-only Group `I` reads is `scripts/sudoers/91-wsl-backup`
installed at `/etc/sudoers.d/91-wsl-backup` (`0440`, `root:root`).

## The guards

- **Vault artifacts (`backup.vault.guarded_delete`):** deletes only inside a root carrying its
  marker (`.oc-backup-root.json`), directly inside `snapshots\`, `.tmp\`, `.staging-library\`,
  the Linux staging folder, or the Library's `daily\`, `weekly\`, `memory\`, and `nexus-data\`
  folders matching its own name patterns (`receipt.json` unlinked LAST; never deletes symlinks,
  roots, `/`, `$HOME`, drives, or Library exports).
- **Approved user-space deletes (`backup.vault.execute_approved_delete`):** operates strictly on
  recorded `DecisionRecord v1` targets, re-verifying non-root / non-`MANAGED` / non-vault
  bidirectional containment, disk witness, live holders, and `O_NOFOLLOW` + `dir_fd`/`fstat` root
  inode identity, writing and mirroring the delete receipt LAST. Nothing backup capture reads from
  any source is ever written.
