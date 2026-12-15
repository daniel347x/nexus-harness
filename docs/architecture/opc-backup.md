# The WSL backup: explicit Asset Catalog v2, deep modules, 3-state health, and approved-delete loop

**Beacon tag:** `opc-backup`. Related: `opc-delete-guard` (shared decision seam in
`scripts/backup/decisions.py`), `opc-history` (History's own 15-minute capture, installed
together with these units), and the [store view](opc-stores.md) (which store each group
copies).

**Scope:** `oc.sh backup` (`scripts/backup/{catalog,decisions,vault,health,engine}.py` behind
the 249-line `scripts/oc_backup.py` CLI shim) as shipped on v2 (MasterSpec `[ap:K22O85]` rev 3,
program `[ap:64F35O]`) and cut over by `W7-Backup-Archive` (`[ap:9JU2FQ]` rev 4): the six
independent system timers (including `wsl-backup-library.timer` at 05:35 and
`wsl-backup-weekly.timer` on Sunday 09:30), explicit Asset Catalog v2 (`config/backup.json`:
allowlist Group `A`, dedicated 15m+daily SQLite Group `N` for `engine.sqlite3`, dedicated
`6h+daily` SQLite Group `P` for `memory/claims.sqlite3`, daily delta Group `S`, and Group `C`
with optional `.gemini/antigravity-cli` stores), per-domain retention with universal Last-Good
Pin and scoped `receipts/alarms.json`, atomic 3-state `receipts/health.json`, the
unrecognized-path surfacing and guard-compatible approved-delete loop, and
`scripts/headless_chrome.sh`. People's guide: `docs/backup.md`. The merged `main` also carries
`KHCNY3`'s Group `V`, the Manager App v2 online SQLite backup of `manager-v2/v2.sqlite3`; W7
neither reads nor modifies it.

## End-to-end architecture (v2, after `W7-Backup-Archive`)

```mermaid
flowchart TD
    subgraph OfflineWall["HARD OFFLINE BOUNDARY (Zero engine.* / Room imports — runs with oc-engine.service STOPPED)"]
        direction TB
        NAdap["scripts/nexus_adapter.py (stdlib)<br/>Strict manifest v1 + snapshot v1 + archive export<br/>Zero silent fallback"]
        OSPrb["scripts/adapters/os_probes.py (stdlib)<br/>Delegates PID liveness to proc_witness.py<br/>/proc/fd · SingletonLock · /proc/locks · RSS"]
        DGConf["config/delete-guard.json<br/>Single protected / dangerous / managed root list"]
        BakCore["scripts/backup/{catalog,engine,vault,health}.py<br/>Group C pure OS shrink guard + shrink-credits.json<br/>Offline restore --in-place (B,D,E,F,N + L1 restore-marker/1)<br/>backup-snapshot/1 · backup-health/2 · backup-alarms/2<br/>(last-success.json & .oc_config.json RETIRED)"]
        ExpCfg["~/.config/opencode-companion/export.json<br/>library_repository.source"]
        NAdap --> BakCore
        OSPrb --> BakCore
        DGConf --> BakCore
        ExpCfg --> BakCore
    end

    subgraph DecisionsBoundary["CLI Decision Seam (Offline-Safe Lazy Room.me)"]
        BakDec["scripts/backup/decisions.py + delete_guard.py<br/>backup-decision/1 · backup-delete-receipt/1 · backup-shrink-credits/1<br/>AuthorizedBy: config/actors.toml + H19 codecs"]
        OSPrb --> BakDec
        DGConf --> BakDec
        BakDec <--> BakCore
    end

    subgraph EngineAPI["Single Control-Plane API (engine.sqlite3)"]
        RoomAPI["Room (read-only)<br/>programs · program · policy · sessions · session<br/>tenures · holder('primary') · marks · me · closes<br/>health()['host'] (15m off-loop lifecycle_memory)"]
        MailAPI["Mail.send (Seam 1 · idempotent key)<br/>sender='archive' · author_kind='system_notice'"]
    end

    subgraph Track7b["Track 7b · Daily Store Census (oc-census.timer)"]
        Census["scripts/oc_census.py + config/census.json<br/>backup-health/2 (strict) · dynamic tables() (W6-Memory-Claims)<br/>Zero claude_headless.client · Zero .oc_config.json"]
        OSPrb --> Census
        BakCore -->|"receipts/health.json (backup-health/2)"| Census
        RoomAPI -->|"programs · holder('primary') · health['host'] · closes"| Census
    end

    subgraph Track7c["Track 7c · Archiving, Freeze, Carry-Forward & Size (oc-archive-daily.timer)"]
        Freeze["scripts/oc_freeze.py + oc_freeze_sweep.py<br/>live_sessions 100% on Room + assessment (CF-20 preserved)<br/>Zero private 3-runtime calls"]
        ArchCore["oc_archive.py · oc_archive_inventory.py · oc_archive_cut.py<br/>conductor_bookkeeping.py · engine/meta/records.py<br/>record_kinds.program_root_tag · nexus_vocab"]
        ArchRun["oc_archive_daily.py · oc_archive_alerts.py · oc_archive_schedule.py<br/>oc_archive_sealed.py · oc_carry_forward.py<br/>archive-daily-receipt/1 (closed HoldCode) · archive-notice/1<br/>Zero quick_policy · owner_probe & local_duty on Room"]
        WfSize["scripts/oc_wfsize.py<br/>Direct Mail.send · Zero .dispatched/.admitted/.seen sidecars"]
        NAdap --> ArchCore
        NAdap --> ArchRun
        NAdap --> WfSize
        RoomAPI -->|"Seam 2: program · policy · sessions · tenures · holder · marks"| Freeze
        RoomAPI -->|"Seam 2"| ArchRun
        ArchRun -->|"Seam 1: archive-notice/1"| MailAPI
        WfSize -->|"Seam 1: archive-notice/1"| MailAPI
        ArchRun -->|"archive-daily-receipt/1"| Census
    end

    BakDec -. "lazy Room.me() at CLI boundary only" .-> RoomAPI
```

## Key v2 invariants

- **Hard offline boundary:** `backup/{catalog,engine,vault,health}.py`, `nexus_adapter.py` and
  `adapters/os_probes.py` import no `engine.*`/`oc_meta`, `Room` or `Mail`; Group `C` shrink
  checking is pure OS file counts/bytes offset only by `shrink-credits.json`, never a
  `Room.sessions` query. `oc.sh backup run`, `oc.sh backup status --json`,
  `oc.sh backup verify` and `oc.sh backup restore {B,D,E,F,N} --in-place` all succeed with
  `oc-engine.service` stopped and `engine` unimportable.
- **One strict NEXUS snapshot/export adapter (`nexus_adapter`):** Group `G` and every other
  reader decode exclusively through `read_manifest_snapshot` (strict manifest
  `schema_version == 1`, snapshot `snapshot_schema_version == 1`, unconditional
  manifest-vs-snapshot `epoch_number` match, typed `NexusAdapterError` such as
  `manifest_advanced`/`epoch_mismatch`, one manifest retry), `parse_snapshot_v1`,
  `parse_archive_export`/`read_archive_export`, and `snapshot_identity` for the
  path/device/inode/size/mtime witness. The retired `_parse_nexus_snapshot_v1` and
  `_nodes_snapshot` are gone; pre-W7 `--inventory-out` and `demo*.snapshot.json` files remain
  readable only through the isolated `parse_inventory_snapshot`, while every daemon-cache
  reader stays strict.
- **One OS/holder probe adapter (`adapters.os_probes`):** `backup/decisions.py`,
  `backup/vault.py` and `oc_census.py` take `/proc/<pid>/fd` scans (exact + descendants, with
  hidden-count), Chromium `SingletonLock` liveness (PID liveness strictly delegated to
  `proc_witness.proc_witness`, zero zombie false positives), `/proc/locks` and process RSS
  sampling from it. The retired `_scan_proc_fds`, `_parse_singleton_lock`,
  `_find_singleton_locks`, `_holders`, `_lock_held` and `_processes` no longer exist; no raw
  `/proc/<pid>/stat` or `os.kill(pid, 0)` liveness check remains. Single-caller
  `_unit_active`/`_port_open` stay local in `vault.py`.
- **Single configs, one authority each:** `config/delete-guard.json` is the ONE protected,
  dangerous and managed-root declaration for both `delete_guard.py` and
  `backup.decisions._danger_hit` (both fail closed when it is missing, unreadable or missing a
  required list). `backup.decisions._detect_session` reads the CLI session through a lazy
  `Room.me()` imported by name at call time (offline-safe `None`), and a new `AuthorizedBy` is
  validated against `config/actors.toml` plus H19 codecs. `library_repository.source` comes
  strictly from `~/.config/opencode-companion/export.json`; `default_source` is used ONLY when
  that file does not exist, and any existing unreadable, malformed, non-object, empty or
  relative `repository` fails closed.
- **Explicit schema tokens:** `backup-snapshot/1` (snapshots), `backup-health/2`
  (`receipts/health.json`), `backup-alarms/2`, `backup-shrink-credits/1`,
  `backup-decision/1`, `backup-delete-receipt/1`, and `engine-restore-marker/1`. Historical
  pre-W7 v2 `receipt.json` files (no `"schema"`) still verify and restore; unknown `"schema"`
  values fail closed everywhere.
- **Retired success shims:** `last-success.json` and `library-last-success.json` are neither
  written nor read (a stale pre-W7 file is ignored); `verify-last-success.json` and
  `current-run.json` stay, and `evaluate_health` derives the last success from
  `receipts/health.json`, `prev_health` and `runs.jsonl`.
- **SQLite & incidental hot-journal recovery (`backup.vault.sqlite_snapshot`):** Declared
  SQLite groups (`B`, `D`, `E`, `F`, `M`, `N`, `P`) use online backup + `PRAGMA quick_check`
  with zero inline-size cap (`engine.sqlite3` moved from `A` to dedicated Group `N`;
  `events.sqlite3` lives in daily delta Group `S`). Incidental SQLite files inside tree groups
  (`A`, `C`, `S`) attempt read-only online backup first, then strictly read-only
  private-staged hot-journal recovery in `/var/lib/wsl-backup/stage` (zero writes to source);
  if still unrecoverable, they emit a typed non-critical notice
  (`incidental_sqlite_unrecoverable`, `degraded`, exit `0`) rather than failing the run or
  halting thinning. `rows.sqlite3` is not copied: the host retired it (`4b8caf96`,
  2026-12-12) and deletes any it finds when it opens `host.sqlite3`.
- **Workflowy nodes cache (`backup.engine.pack_nodes_group`, Group `G`):** reads the daemon
  coherence manifest read-only with one manifest retry, decodes the strict NEXUS v1 envelope
  through `nexus_adapter.read_manifest_snapshot` (`nodes_export.nodes`, zero fallback),
  gzips into `G.json.gz`, and enforces a `floor_only` shrink floor (`min_nodes: 1000`).
- **Git recovery (`backup.engine._pack_git_repository`, Group `K` and Library nexus-data):**
  freezes Git-enumerated refs and durable recovery metadata, then runs Git `pack-objects`
  against those captured refs, reflogs and indexes using a temporary source-object alternate
  in the private Linux staging store. It removes that alternate before connectivity checking
  and archiving, so source commits or fetches cannot leave a copied ref ahead of its objects.
  It never walks or copies the live object directory. Transient `FETCH_HEAD`, `COMMIT_EDITMSG`,
  `MERGE_MSG` and `ORIG_HEAD` files, including worktree copies, are omitted. Captures are
  single-attempt; the existing two-consecutive-miss alarm and Last-Good Pin remain. The archive
  layout and `restore_git_group` checksum, repository and member verification are unchanged.
- **Unconditional per-domain retention, Last-Good Pin, and scoped `alarms.json`:** Each asset
  maps to an explicit `retention_domain` (`ladder`, `engine`, `usage`, `host`, `nodes`,
  `claude`, `git`, `memory`, `state`, and Library domains). A declared per-asset `retention`
  overrides its domain's `keep` ladder, so Group `P` keeps `6h:4, daily:14, weekly:4` while
  the 42 GB Group `M` stays `newest: 1`. The shared `ladder` keeps
  `8×15m, 12×hourly, 8×6h, 14×daily`, with weekly and monthly
  counts explicitly zero (disabled, not an unbounded slice). This applies to all co-resident
  groups `A/B/C/D/H/I/L/V`; other domains and the Library retain their own schedules.
  `plan_thinning` and `plan_library_thinning` run unconditionally post-capture: a latched entry
  in `receipts/alarms.json` pauses ONLY its own
  domain (and dependent Library sets), while every sibling domain continues rotating. Active
  degraded items and single-day missed Git repos hold a **Last-Good Pin** on their newest
  clean snapshot until cleared or ignored. Approved deletes record incremental high-water
  offsets in `shrink-credits.json` so authorized deletions never trip false shrink alarms.
- **One atomic health truth (`receipts/health.json`):** `publish_health` writes
  `health.json` (`"schema": "backup-health/2"`) atomically (`tmp` + `os.replace`) only under
  `run.lock`. `evaluate_health` (`oc.sh backup status`) is strictly read-only and never
  writes `health.json`. All four observers compute live ages from immutable UTC ISO-8601
  timestamps (`published_at`, `tiers[t].last_good_at`), so an hourly or daily run can never
  mask a stale `15m` tier. `state === "red"` drives the Manager App 💾 box (after 5 unbroken
  minutes) and Windows watchdog toast; `degraded` and `unaccounted_count > 0` keep both quiet
  and surface through `oc.sh backup status`, `oc.sh backup unaccounted`, and `oc_census`
  `backup:unaccounted`. A missing or unreadable/misschema `health.json` reads `red`, never a
  fallback success.
- **Approved-delete loop & lock ordering:** `backup.decisions` (pure stdlib) owns
  `~/.local/state/opencode-companion/backup/decisions/` under `<1 ms` `decisions.lock` (JSON
  CAS + O(1) `lstat` only — never across walks, `/proc/*/fd` scans, or unlinks). Lock order is
  strictly `run.lock → decisions.lock`; `backup.vault.execute_approved_delete` and
  `delete_guard.check` never take `run.lock`, and share pure boolean vault/shell mutual
  exclusion (`state == "executing"` vs `admitted_at != null`, overridable only with explicit
  `--takeover-shell`). `verify_target` checks safety guards, parent realpath stability, lstat
  inode/type identity, `os_probes` fd-holder and SingletonLock liveness, and the
  `-shm-immune` witness equality (or monotonic-shrink bounds under `allow_partial_retry`).
  Delete receipts are written LAST and mirrored atomically to
  `E:\WSL-Backup\receipts\deletes\`, verified weekly by `run_verify`.
- **Group `N` L1 restore marker:** `restore_in_place` (`scripts/backup/vault.py`) supports
  every catalog SQLite group whose `restore.in_place_enabled` is true — `B`, `D`, `E`, `F`,
  `N` and `P` today, derived from `cat.groups` with zero letter literal, and the vault guard
  patterns accept the widened `[A-JLMNPS]` set: it refuses while `owner_running` (via
  `os_probes` fd holders and lock files plus the local unit/port probes), verifies clean
  receipts (`is_clean_group_receipt`), runs a pre-link `PRAGMA quick_check` on the staged
  copy, and for Group `N` writes and `fsync`s `restore-marker.json` (`0600`,
  `"schema": "engine-restore-marker/1"`, `schema_version: 1`, `phase="linking"`,
  `consumed_at: null`) plus its parent directory strictly BEFORE moving the current database
  and `-wal/-shm/-journal` aside under unique dated names and BEFORE hard-linking the verified
  copy in (`os.link`); it then runs the post-link `PRAGMA quick_check` and atomically advances
  that same marker to `phase="linked"` with the final `moved_aside` record, keeping
  `group|snapshot|restored_at|engine_db` identical so `receipt_id` is invariant across both
  phases. The engine's writable `Store.open()` consumes a valid marker in two steps (holds and
  the `engine_restore_receipts` row committed first, the `consumed_at` ack second) and
  deterministically quarantines a malformed or unreadable one; `Store.reader()` and `Room`
  never write and report fail-closed `coverage['store'] = restore_pending |
  restore_marker_corrupt`. `config/backup.json` Group `N` ships
  `restore.in_place_enabled: true`, subject to the `W2-A` §6.9 activation gate: no live
  `restore N --in-place` until the running `oc-engine.service` is proved on the `W2-A` commit
  (`git merge-base --is-ancestor`) (`restore N --to <side_dir>` works immediately).
- **Library credential scrub:** `collect_library_secrets` gathers known secrets in memory only
  and `library_scrub_sqlite` empties credential tables and masks values on staged copies (best
  effort; never blocks the copy). `wsl-backup-library.timer` runs independently at `05:35`
  (`TimeoutStartSec=10800`, waiting up to `library_lock_wait_seconds=3600` on `run.lock`,
  fenced off SyncBack's `08:45–09:15` window, with hourly catch-up on `wsl-backup-1h.timer`).

## What grows (bounded)

- `E:\WSL-Backup\` and `ManagerLibrary\system-backup\` grow with the stores they copy; per-domain
  keep-ladders limit ordinary retained copy counts (with `max_removals_per_run=4` per domain),
  not bytes. Dependency closure and Last-Good Pins keep needed copies, and a shrink alarm
  pauses its own domain's rotation while captures continue; there is no unconditional size
  ceiling or deletion of Library exports.
- `~/.local/state/opencode-companion/backup/decisions/` prunes `consumed/` decisions,
  `receipts/`, and applied `shrink-credits.json` entries older than 90 days on write under
  `decisions.lock` (watched by `oc_census` `store:backup-decisions` at 0.1 GB).
- `scripts/headless_chrome.sh` confines headless Chrome profiles and XDG dirs to `/tmp/oc-chrome-*`
  with a `trap` cleanup so killed browser runs never pollute `~/.config`.
