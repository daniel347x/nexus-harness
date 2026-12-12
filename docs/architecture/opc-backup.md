# The WSL backup: explicit Asset Catalog v2, deep modules, 3-state health, and approved-delete loop

**Beacon tag:** `opc-backup`. Related: `opc-delete-guard` (shared decision seam in
`scripts/backup/decisions.py`), `opc-history` (History's own 15-minute capture, installed
together with these units), and the [store view](opc-stores.md) (which store each group
copies).

**Scope:** `oc.sh backup` (`scripts/backup/{catalog,decisions,vault,health,engine}.py` behind
the 249-line `scripts/oc_backup.py` CLI shim) as shipped on v2 (MasterSpec `[ap:K22O85]` rev 3,
program `[ap:64F35O]`): the six independent system timers (including `wsl-backup-library.timer`
at 05:35 and `wsl-backup-weekly.timer` on Sunday 09:30), explicit Asset Catalog v2 (`config/backup.json`:
allowlist Group `A`, dedicated 15m+daily SQLite Group `N` for `engine.sqlite3`, dedicated `6h+daily` SQLite
Group `P` for `memory/claims.sqlite3`, daily delta Group `S`, and Group `C` with optional `.gemini/antigravity-cli`
stores), per-domain retention
with universal Last-Good Pin and scoped `receipts/alarms.json`, atomic 3-state `receipts/health.json`,
the unrecognized-path surfacing and guard-compatible approved-delete loop, and `scripts/headless_chrome.sh`.
People's guide: `docs/backup.md`.

## End-to-end architecture (v2)

```mermaid
flowchart TD
    subgraph Timers["6 Clean Systemd Timers (Zero OnSuccess Fragility, Zero Sun Collision)"]
        T15["wsl-backup-15m.timer (:00/:15/:30/:45)<br/>A (~60MB) + N (engine) + B + C(delta, +.gemini) + D"]
        T1h["wsl-backup-1h.timer (:05)<br/>G + Library catch-up"]
        T6h["wsl-backup-6h.timer (00/06/12/18:20)<br/>E + F + P"]
        Tday["wsl-backup-daily.timer (05:15, 1h cap)<br/>A,N,P,B,C(full, +.gemini),D,H,I,J,K,L,M,S(delta)"]
        Tlib["wsl-backup-library.timer (05:35, 3h cap)<br/>Waits on run.lock (3600s); never starved by daily"]
        Twk["wsl-backup-weekly.timer (Sun 09:30, 2h cap, 3600s wait)<br/>Verify checksums, quick_check, fsck, Library, delete receipts"]
    end

    subgraph Pkg["scripts/backup/ — 4 Deep Modules + 1 Shared Decision Seam (thin oc_backup.py CLI)"]
        CAT["1. catalog (pure)<br/>Explicit Asset Catalog (allowlist A, SQLite N + P, delta S, C+.gemini)<br/>watched_roots + known_unbacked/ephemeral + dynamic allowlist merge"]
        ENG["2. engine (run_tier / run_library / run_verify / prune_now / scan_unaccounted)<br/>Single-flight run.lock · isolated capture · staged hot-journal recovery<br/>UNCONDITIONAL per-domain retention + Last-Good Pin + shrink-credit offset"]
        HLT["3. health (evaluate_health / publish_health / ack_alarms)<br/>3-state ok | degraded | red · scoped alarms.json<br/>unaccounted[] surfaced without crying red · atomic receipts/health.json"]
        VLT["4. vault (check_root / guarded_delete / execute_approved_delete / restore)<br/>Marked roots · restore --in-place (every catalog in_place_enabled SQLite group: B,D,E,F,N,P; N with L1 marker)<br/>witness + live-holder verified bottom-up delete · receipt LAST"]
        DEC["5. decisions (shared stdlib seam: scripts/backup/decisions.py)<br/>Decision-Record v1 (delete | ignore | allowlist) · per-target one-shot CAS<br/>-shm-immune witness + SingletonLock/fd check · shrink-credits.json"]
    end

    subgraph Stores["Vaults & Authoritative State"]
        Snaps[("E:\\WSL-Backup\\snapshots\\ + receipts\\<br/>health.json · alarms.json · deletes\\*.json (mirrored receipts)")]
        LibDir[("ManagerLibrary\\system-backup\\<br/>Clean allowlisted A -> minimal scrub noise")]
        DecDir[("~/.local/state/opencode-companion/backup/decisions/ (ext4 0700/0600)<br/>decisions.lock · active/ · consumed/ · receipts/ · shrink-credits.json")]
    end

    subgraph DecisionLoop["Unrecognized-Path Decision & Guard-Compatible Delete Loop ([ap:3JKKW6] + [ap:OJIWMN] + [ap:SWX01X])"]
        Decider["Dan / Manager / Desk<br/>oc.sh backup unaccounted -> oc.sh backup decide --action delete|ignore|allowlist [--apply]"]
        DG["opc-delete-guard (enforce mode — NEVER turned off)<br/>check() honors active delete decisions after MANAGED + danger_hit<br/>verifies witness + live holder -> stamps admitted_at -> allowed_by_decision (0 Opus calls; reconciled to consumed/ once gone)"]
    end

    subgraph Consumers["4 Consumers, ONE Seam + Upstream Hygiene"]
        CLI["oc.sh backup status / unaccounted"]
        App["Manager App BackupStatus (5m sustained red -> 💾 box; degraded/unaccounted quiet)"]
        WD["Windows Watchdog (reads health.json directly)"]
        Cen["oc_census -> oc.sh standing item raise (backup:unaccounted, backup:store, backup:unit)"]
        Chr["scripts/headless_chrome.sh (mktemp /tmp + XDG_*=/tmp + trap EXIT)"]
    end

    T15 & T1h & T6h & Tday & Tlib & Twk --> ENG
    DEC -->|"dynamic allowlist"| CAT
    CAT --> ENG & HLT & VLT
    ENG --> VLT
    ENG -->|"scan_unaccounted + shrink credits"| DEC
    ENG --> Snaps & LibDir
    ENG --> HLT --> Snaps
    Decider --> DEC
    DEC -->|"--apply / apply-decisions"| VLT -->|"receipt + mirror"| Snaps
    DEC <-->|"verify + consume + credit"| DG
    Snaps --> CLI --> App
    Snaps --> WD
    Snaps --> Cen
    Cen -.->|"standing item"| Decider
```

## Key v2 invariants

- **Explicit Asset Catalog (`backup.catalog`):** `load_catalog` merges `config/backup.json` v2
  with active `allowlist` decisions and refuses any bare catch-all root (`.config`,
  `.local/state/opencode-companion`, `.claude`, `$HOME`, `/`) in a critical tree group.
  `catalog_fingerprint` stamps each group's receipt so intentional scope changes emit a
  one-shot `baseline_reset` notice instead of a false shrink alarm.
- **SQLite & incidental hot-journal recovery (`backup.vault.sqlite_snapshot`):** Declared
  SQLite groups (`B`, `D`, `E`, `F`, `M`, `N`, `P`) use online backup + `PRAGMA quick_check` with
  zero inline-size cap (`engine.sqlite3` moved from `A` to dedicated Group `N`; `events.sqlite3`
  lives in daily delta Group `S`). Incidental SQLite files inside tree groups (`A`, `C`, `S`)
  attempt read-only online backup first, then strictly read-only private-staged hot-journal
  recovery in `/var/lib/wsl-backup/stage` (zero writes to source); if still unrecoverable,
  they emit a typed non-critical notice (`incidental_sqlite_unrecoverable`, `degraded`, exit `0`)
  rather than failing the run or halting thinning. `rows.sqlite3` is deliberately not copied:
  the host rebuilds it from `host.sqlite3`.
- **Workflowy nodes cache (`backup.engine.pack_nodes_group`, Group `G`):** reads the daemon
  coherence manifest (`schema_version` strictly `1`) read-only with one manifest retry, decodes
  the strict NEXUS v1 envelope via `_parse_nexus_snapshot_v1` (`nodes_export.nodes`, zero
  fallback), gzips into `G.json.gz`, and enforces a `floor_only` shrink floor (`min_nodes: 1000`).
- **Unconditional per-domain retention, Last-Good Pin, and scoped `alarms.json`:** Each asset
  maps to an explicit `retention_domain` (`ladder`, `engine`, `usage`, `host`, `nodes`, `claude`,
  `git`, `memory`, `state`, and Library domains). A declared per-asset `retention` overrides its
  domain's `keep` ladder, so Group `P` keeps `6h:4, daily:14, weekly:4` while the 42 GB Group `M`
  stays `newest: 1`. `plan_thinning` and `plan_library_thinning` run
  unconditionally post-capture: a latched entry in `receipts/alarms.json` pauses ONLY its own
  domain (and dependent Library sets), while every sibling domain continues rotating. Active
  degraded items and single-day missed Git repos hold a **Last-Good Pin** on their newest clean
  snapshot until cleared or ignored. Approved deletes record incremental high-water offsets in
  `shrink-credits.json` so authorized deletions never trip false shrink alarms.
- **One atomic health truth (`receipts/health.json`):** `publish_health` writes `health.json`
  atomically (`tmp` + `os.replace`) only under `run.lock` (while also keeping write-only
  backward-compatible `last-success.json` / `library-last-success.json` on `ok | degraded` and
  `current-run.json`). `evaluate_health` (`oc.sh backup status`) is strictly read-only and never
  writes `health.json`. All four observers compute live ages from immutable UTC ISO-8601
  timestamps (`published_at`, `tiers[t].last_good_at`), so an hourly or daily run can never mask
  a stale `15m` tier. `state === "red"` drives the Manager App 💾 box (after 5 unbroken minutes)
  and Windows watchdog toast; `degraded` and `unaccounted_count > 0` keep both quiet and surface
  through `oc.sh backup status`, `oc.sh backup unaccounted`, and `oc_census` `backup:unaccounted`.
- **Approved-delete loop & lock ordering:** `backup.decisions` (pure stdlib) owns
  `~/.local/state/opencode-companion/backup/decisions/` under `<1 ms` `decisions.lock` (JSON CAS
  + O(1) `lstat` only — never across walks, `/proc/*/fd` scans, or unlinks). Lock order is
  strictly `run.lock → decisions.lock`; `backup.vault.execute_approved_delete` and
  `delete_guard.check` never take `run.lock`, and share pure boolean vault/shell mutual exclusion
  (`state == "executing"` vs `admitted_at != null`, overridable only with explicit
  `--takeover-shell`). Delete receipts are written LAST and mirrored atomically to
  `E:\WSL-Backup\receipts\deletes\`, verified weekly by `run_verify`.
- **Group `N` L1 restore marker:** `restore_in_place` (`scripts/backup/vault.py`) supports every
  catalog SQLite group whose `restore.in_place_enabled` is true — `B`, `D`, `E`, `F`, `N` and `P`
  today, derived from `cat.groups` with zero letter literal, and the vault guard patterns accept the
  widened `[A-JLMNPS]` set: it verifies clean receipts (`is_clean_group_receipt`), runs a pre-link
  `PRAGMA quick_check` on the staged copy, and for Group `N` writes and `fsync`s
  `restore-marker.json` (`0600`, `phase="linking"`, `consumed_at: null`) plus its parent directory
  strictly BEFORE moving the current database and `-wal/-shm/-journal` aside under unique dated
  names and BEFORE hard-linking the verified copy in (`os.link`); it then runs the post-link
  `PRAGMA quick_check` and atomically advances that same marker to `phase="linked"` with the final
  `moved_aside` record, keeping `group|snapshot|restored_at|engine_db` identical so `receipt_id` is
  invariant across both phases. The engine's writable `Store.open()` consumes a valid marker in two
  steps (holds and the `engine_restore_receipts` row committed first, the `consumed_at` ack second)
  and deterministically quarantines a malformed or unreadable one (receipt and holds committed
  before the atomic rename); `Store.reader()` and `Room` never write and report fail-closed
  `coverage['store'] = restore_pending | restore_marker_corrupt`. `config/backup.json` Group `N`
  ships `restore.in_place_enabled: true`, subject to the `W2-A` §6.9 activation gate: no live
  `restore N --in-place` until the running `oc-engine.service` is proved on the `W2-A` commit
  (`git merge-base --is-ancestor`) (`restore N --to <side_dir>` works immediately).
- **Library credential scrub:** `collect_library_secrets` gathers known secrets in memory only
  and `library_scrub_sqlite` empties credential tables and masks values on staged copies (best
  effort; never blocks the copy). `wsl-backup-library.timer` runs independently at `05:35`
  (`TimeoutStartSec=10800`, waiting up to `library_lock_wait_seconds=3600` on `run.lock`,
  fenced off SyncBack's `08:45–09:15` window, with hourly catch-up on `wsl-backup-1h.timer`).

## What grows (bounded)

- `E:\WSL-Backup\` and `ManagerLibrary\system-backup\` grow with the stores they copy; per-domain
  keep-ladders bound copy counts unconditionally (with `max_removals_per_run=4` per domain), and
  a shrink alarm latches only its own domain rather than freezing unrelated rotations.
- `~/.local/state/opencode-companion/backup/decisions/` prunes `consumed/` decisions,
  `receipts/`, and applied `shrink-credits.json` entries older than 90 days on write under
  `decisions.lock` (watched by `oc_census` `store:backup-decisions` at 0.1 GB).
- `scripts/headless_chrome.sh` confines headless Chrome profiles and XDG dirs to `/tmp/oc-chrome-*`
  with a `trap` cleanup so killed browser runs never pollute `~/.config`.
