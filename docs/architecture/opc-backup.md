# The WSL backup: Asset Catalog v2, Group C scope, recorded-fact health, Group N restore, and `backup-due` rings

**Beacon tag:** `opc-backup` (shared decision seam in `scripts/backup/decisions.py` cross-tagged `opc-delete-guard`; History capture cross-tagged `opc-history`).
**Related diagrams:** [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [tripwire](opc-tripwire.md) (`opc-tripwire`), [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [stores and retention](opc-stores.md) (`opc-stores`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_backup.py`, `scripts/backup/{engine,catalog,decisions,health,vault}.py`, `config/backup.json`, `config/field_ownership.toml` 6 `wsl-backup-*` units, `scripts/systemd/wsl-backup-*.service`, `scripts/windows/wsl_backup_watchdog.ps1`, `transcription-pane/static/backup-warning.js`; `O7`/`O8`, `J2` X-12 installer split, `9h` UI, Dan `[ap:53D8V2]`, `[ap:TNKX15]`, `[ap:HAOAN5]`, and Pass 29 `[ap:88XJD5]` applied).

The WSL backup subsystem copies configured store groups to the local vault and Manager Library without reading or inferring program state. `scripts/oc_backup.py` is a thin 14-subcommand CLI (`init`, `run`, `library`, `status`, `due`, `verify`, `prune`, `ack`, `units`, `list`, `restore`, `unaccounted`, `decide`, `apply-decisions`) over `scripts/backup/{engine,catalog,decisions,health,vault}.py`. Health is strictly recorded-fact only (zero wall-clock staleness verdicts, zero delay-only health singleton, zero `current-run.json`), and overdue backup alarms run as first-class `backup-due:<key>:<n>` rings written after each successful receipt.

## 1. Units (`O7`/`O8`/`J2`), single-policy Group C scope, recorded-fact health, and `backup-due` rings

```mermaid
flowchart TB
    subgraph UNITS["Six pause-class systemd timer pairs + Windows watchdog (Dan [ap:ERSQ0A] & [ap:53D8V2])"]
        U_WSL["wsl-backup-{15m,1h,6h,daily,library,weekly}.{service,timer}<br/>dynamically discovered by backup/engine.discover_units()<br/>pause-class in config/field_ownership.toml [[units]]<br/>install_or_show_units gates every timer via O9 oc_tripwire.check_timer_registry_for_enable (J2)<br/>literal TimeoutStartSec / TimeoutStopSec + ExecStopPost= stop report<br/>job:wsl-backup-<tier> (I-13 acts 1 & 2)"]
        U_WIN["wsl-backup-watchdog (scripts/windows/wsl_backup_watchdog.ps1)<br/>hourly · -MultipleInstances IgnoreNew · -ExecutionTimeLimit 3600 s (PT1H)<br/>Dan [ap:53D8V2] F-7 (4th approved timeout)<br/>reads E:\\WSL-Backup root/health.json, wsl --list --running (errors -> not known),<br/>wsl-backup-*.service Result, and oc.sh backup status --json due rings -> Windows toast"]
    end

    subgraph ENGINE["Backup Engine & Single-Policy Catalog · scripts/backup/{catalog,engine,health}.py"]
        CAT["config/backup.json · Asset Catalog v2 (sole policy owner)<br/>shared ladder: daily 14 · weekly 0 · monthly 0<br/>Group C ([ap:TNKX15]): Claude transcripts & host run folders<br/>  DROPS .gemini/antigravity-cli/{conversations,brain,annotations} & hooks.bin<br/>  KEEPS Group A .config/antigravity, Group D archive.sqlite3,<br/>  Group F host.sqlite3, Group J antigravity-known-good, Group N engine.sqlite3"]
        PRED["catalog.asset_admits_member(asset, rel) + catalog_fingerprint(asset)<br/>applied identically to local Group C, _find_delta_base (clean full base match;<br/>one-shot baseline_reset), and Library _library_c_changed / _library_c_full<br/>(verbatim _copy_file disabled on fingerprint mismatch; zero copied policy in library.omit)"]
        HLTH["health.evaluate_health / publish_health / read_health_observer<br/>recorded facts ONLY · zero clock staleness · unit maps from discover_units()<br/>publishes units[u].{Result, ActiveState, started_at, exited_at (ExecMainExitTimestamp)}<br/>+ runs.jsonl newest outcome + last_good_at (display only)<br/>red ONLY on recorded failure/alarm, non-success unit Result, corrupt decision, or read error"]
        RING["backup.engine.due_ring -> Mail.send (writer_unit='job:wsl-backup-<tier>')<br/>written AFTER vault receipt fsync, in order:<br/>backup-due:<key>:<n> (wake=at:<finish> + backup_due_s[key] -> role:primary)<br/>initial rings seeded by role:primary oc.sh backup due --first (health.due_first)"]
    end

    subgraph APP["Stateless UI & CLI Readers (Pass 29 [ap:88XJD5] · 9h landed)"]
        STAT["oc.sh backup status --json (health.evaluate_status_with_due) + oc.sh history status<br/>transcription-pane/static/backup-warning.js uses native onset timestamps (incl. units[u].exited_at)<br/>for stateless 5-min GRACE_MS; timestamp-less structured red cases (a)-(d)<br/>and failed reads show immediately; zero browser-RAM watch or singleton"]
    end

    U_WSL --> CAT --> PRED --> HLTH
    PRED --> RING
    HLTH --> STAT
    RING -. "read through Room" .-> STAT
    HLTH --> U_WIN
    STAT --> U_WIN
```

## 2. Group N restore (`scripts/backup/vault.py`) and approved delete decisions (`scripts/backup/decisions.py`)

```mermaid
flowchart LR
    subgraph RESTORE["Group N Publication & Recovery · scripts/backup/vault.py"]
        STG["1. Stage snapshot -> pre-restore quick_check<br/>open Store(staged, create=False)<br/>commit engine.state.messages.mark_restored(tx) in Store.write('state')<br/>wal_checkpoint(TRUNCATE) + quick_check + fsync"]
        EXLOCK["2. Take EXCLUSIVE non-blocking flock<br/><target>.maintenance.lock<br/>(every Store.open / Store.reader holds shared flock;<br/>absent store refuses store_missing, never recreated empty)"]
        WALR["3. Fail-closed owner-stopped check -> write <target>.restore.json<br/>records restore_id, phase=moving, staged (st_dev, st_ino),<br/>pre-restore identity, move list: main first, then -wal, -shm"]
        PUB["4. Move main, -wal, -shm aside -> os.replace(staged, target)<br/>_fsync_dir -> quick_check -> phase=done -> unlink restore.json<br/>(engine_restore_receipts dropped whole; Group P keeps configured restore_marker)"]
        FIN["oc.sh backup restore --finish (exclusive lock)<br/>decides from restore.json + os.stat(main):<br/>done | staged inode (published) | pre-restore inode (not_published) |<br/>absent main (finish forward or roll back sidecars-first) | store_changed"]
    end

    subgraph DEC["Approved Delete Decisions · scripts/backup/decisions.py"]
        BDEC["role:desk -> oc.sh backup decide (create_decision / cancel_decision)<br/>canonicalize_path · validate_target_safety · capture_witness · check_live_holders<br/>load_active() fails closed on corrupt_files; oc.sh backup apply-decisions applies approved removals"]
    end

    STG --> EXLOCK --> WALR --> PUB
    WALR -. "crash recovery" .-> FIN
```

## 3. Removed mechanisms (`[ap:HAOAN5]`, `[ap:88XJD5]`, `O7`/`O8`, `J2`)

- **Deleted health & timer heuristics:** `stale_minutes`, `busy_fail_minutes`, `_busy_limit`, `in_progress_explains_15m`, `recovered_at`, `write_current_run` / `current-run.json`, `LONG_TIERS`, delay-only backup-watch singleton, browser-RAM `createWatch`/`STALE_MS`, duplicate local `[[units]]` parser in `backup/engine.py` (replaced by `oc_tripwire.check_timer_registry_for_enable` in `J2`), and `contextlib.suppress` error swallows across `backup/**`.
- **Deleted store/config artifacts:** `engine_restore_receipts`, `restore-marker.json` for Group N, retired per-call login-note allowlist entry, warm-base registry directory, `mode.json`, `OC_BACKUP_CONFIG`, and `OC_BACKUP_DECISIONS_DIR`.
