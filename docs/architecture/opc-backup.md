# The WSL backup: Asset Catalog v2, Group C scope, saved alarms, recorded-fact health, Group N restore, and `backup-due` rings

**Beacon tag:** `opc-backup` (shared decision seam in `scripts/backup/decisions.py` is cross-tagged `opc-delete-guard` and `opc-stores`; OS holder probes in `scripts/adapters/os_probes.py` are cross-tagged `opc-delete-guard` and `opc-stores`; NEXUS snapshot reader in `scripts/nexus_adapter.py` is cross-tagged `opc-archive` and `opc-workflowy-size`; History capture units in `scripts/history_capture_units.py` are cross-tagged `opc-history`).
**Related diagrams:** [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [tripwire](opc-tripwire.md) (`opc-tripwire`), [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [stores and retention](opc-stores.md) (`opc-stores`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Verified current behavior at `b84ee38b8` (no backup drift since `178eb0829`; `scripts/oc_backup.py`, `scripts/backup/{catalog,decisions,vault,health,engine}.py`, `config/backup.json`, `config/field_ownership.toml` 6 `wsl-backup-*` units, `scripts/systemd/wsl-backup-*.service`, `scripts/windows/wsl_backup_watchdog.ps1`, `transcription-pane/backup_status.py`, `transcription-pane/static/backup-warning.js`). Reflects present source including the retired-group saved-alarm/carried-notice gap and the published-snapshot `_tool_commit()` git-only lookup.

The WSL backup subsystem copies configured store groups to the local vault (`E:\WSL-Backup\`) and Manager Library without reading or inferring program state. `scripts/oc_backup.py` is a thin 14-subcommand CLI (`init`, `run`, `library`, `status`, `due`, `verify`, `prune`, `ack`, `units`, `list`, `restore`, `unaccounted`, `decide`, `apply-decisions`) over `scripts/backup/{catalog,decisions,vault,health,engine}.py`. Health is recorded-fact only (zero wall-clock staleness verdicts, zero delay-only health singleton, zero `current-run.json`), and overdue backup alarms run as first-class `backup-due:<key>:<n>` rings written after each successful receipt.

## 1. Units, Catalog (including retired `tiers: []` groups), capture/retention, saved alarms, health, and `backup-due` rings

```mermaid
flowchart TB
    subgraph UNITS["Six pause-class systemd timer pairs + Windows watchdog"]
        U_WSL["wsl-backup-{15m,1h,6h,daily,library,weekly}.{service,timer}<br/>dynamically discovered by engine.discover_units()<br/>pause-class in config/field_ownership.toml [[units]]<br/>install_or_show_units gates every timer via oc_tripwire.check_timer_registry_for_enable<br/>bound to published_source.stable_entry('scripts/oc.sh') -> materialized snapshot (NO .git)<br/>literal TimeoutStartSec / TimeoutStopSec + ExecStopPost= oc.sh engine stopped · job:wsl-backup-&lt;tier&gt;"]
        U_WIN["wsl-backup-watchdog (scripts/windows/wsl_backup_watchdog.ps1)<br/>hourly · -MultipleInstances IgnoreNew · -ExecutionTimeLimit 3600 s (PT1H)<br/>reads E:\\WSL-Backup root/health.json, wsl --list --running (errors -> not known),<br/>wsl-backup-*.service Result, and oc.sh backup status --json due rings -> Windows toast"]
    end

    subgraph ENGINE["Backup Engine, Catalog, Saved Alarms &amp; Recorded-Fact Health · scripts/backup/{catalog,engine,health}.py"]
        CAT["config/backup.json · Asset Catalog v2 (catalog.load_catalog merges active allowlist decisions)<br/>shared ladder: daily 14 · weekly 0 · monthly 0; own domains for N, E, F, G, J, K, M+P, S<br/>Group C drops .gemini/antigravity-cli/{conversations,brain,annotations} &amp; hooks.bin<br/>RETIRED GROUPS: explicit 'tiers': [] (e.g. Group V v2.sqlite3: tiers=[], required=false, library.daily=false)<br/>excluded by assets_for_tier while historical snapshots stay restorable"]
        CAP["Capture, Retention &amp; Library (engine.py: run_tier, run_library, run_verify, prune_now)<br/>catalog.asset_admits_member + catalog_fingerprint govern Group C/S deltas &amp; Library filtering<br/>plan_thinning / plan_library_thinning pause ONLY latched_domains; Last-Good Pin on active degraded notices<br/>_pack_unit &amp; _library_locked write receipt.json['commit'] from health._tool_commit()<br/>CURRENT GAP: _merge_notices retains every uncaptured group's degraded notice forever (retired V never clears;<br/>SQLite failure sets path=resolved_root=$HOME, causing scan_unaccounted to walk $HOME every 15m)"]
        ALRM["Saved Alarms (receipts/alarms.json · health.load_alarms / migrate_legacy_alarm / latch_domain_alarms / ack_alarms)<br/>one-time migration from legacy ALARM.json under run.lock; latch_domain_alarms drops item['source']<br/>CURRENT GAP: NO read or locked run path reconciles alarms.json against Catalog tiers/required;<br/>_strict_critical_alarm_exists short-circuits True on any kind=='missing_required' without checking cat.groups[grp]<br/>-> pre-retirement V alarm stays red and pauses ladder + dependent Library thinning until manual ack_alarms"]
        HLTH["Recorded-Fact Health (health.evaluate_health / publish_health / _tool_commit)<br/>clock-free ok | degraded | red from vault receipts, runs.jsonl(.1), systemd units[u].exited_at,<br/>alarms.json, active decisions, and Room.backup_deadline(key); last_good_at display-only<br/>CURRENT GAP: _tool_commit() runs ONLY 'git -C &lt;scripts_dir&gt; rev-parse --short HEAD'<br/>(does NOT read published_source.identity_from_file) -> returns 'not known (...not a git repository)'<br/>inside materialized published snapshots, forcing state='red' on every status &amp; published health.json;<br/>standard-group no-copy warning &amp; _verify_plan_local also do not gate on asset.tiers"]
        RING["backup.engine.due_ring -> engine.operations.store.renew_backup_deadline (Mail.send)<br/>written AFTER durable receipt fsync, in order: backup-due:&lt;key&gt;:&lt;n&gt; -> role:primary<br/>initial rings seeded by role:primary oc.sh backup due --first (health.due_first)"]
    end

    subgraph APP["Stateless UI &amp; CLI Readers"]
        STAT["oc.sh backup status --json (health.evaluate_status_with_due) + oc.sh history status<br/>transcription-pane/backup_status.py (BackupStatus) + static/backup-warning.js (mount)<br/>stateless 5-min GRACE_MS over native onset timestamps (exited_at, finished_at, raised_at, passed_at);<br/>timestamp-less red cases (incl. tool_commit: not known) and read errors show immediately"]
    end

    U_WSL --> CAT --> CAP
    CAP --> ALRM
    ALRM -- "latched_domains pause thinning" --> CAP
    ALRM --> HLTH
    CAP --> HLTH
    CAP --> RING
    HLTH --> STAT
    RING -. "read through Room" .-> STAT
    HLTH --> U_WIN
    STAT --> U_WIN
```

## 2. In-place SQLite restore (`scripts/backup/vault.py`) and approved delete decisions (`scripts/backup/decisions.py`)

```mermaid
flowchart LR
    subgraph RESTORE["In-Place SQLite Publication · scripts/backup/vault.py::restore_in_place"]
        STG["1. Stage clean receipt copy -> pre-restore quick_check<br/>Group N: open Store.open(staged, create=False)<br/>commit engine.state.messages.mark_restored(tx) + wal_checkpoint(TRUNCATE)<br/>+ journal_mode=DELETE + quick_check + chmod + fsync"]
        EXLOCK["2. Take EXCLUSIVE non-blocking flock<br/>&lt;target&gt;.maintenance.lock<br/>(every Store.open / Store.reader holds shared flock;<br/>absent store refuses store_missing, never recreated empty)"]
        WALR["3. Final fail-closed owner_running check<br/>refuse restore_in_progress if &lt;target&gt;.restore.json exists<br/>else write backup-restore-record/1 (restore_id, group, snapshot, target, staged, moves)<br/>(separate 'restore --finish' subcommand removed)"]
        PUB["4. Move main + sidecars aside -> os.replace(staged, target)<br/>_fsync_dir -> post-replace quick_check -> unlink &lt;target&gt;.restore.json<br/>(Group N writes NO restore marker; Group P writes its configured restore_marker)"]
    end

    subgraph DEC["Approved Delete Decisions · scripts/backup/decisions.py"]
        BDEC["role:desk -> oc.sh backup decide (create_decision / cancel_decision)<br/>canonicalize_path · validate_target_safety (refuses danger_hit, vault/state, AND bidirectional managed_home_rel;<br/>currently prints retired 'oc.sh history prune --key K [--now]') · capture_witness · check_live_holders<br/>load_active() fails closed on corrupt_files; verify_and_admit_for_guard + reconcile_admitted + consume_shrink_credits<br/>oc.sh backup apply-decisions -> vault.execute_approved_delete (outside run.lock; receipt written LAST)"]
    end

    STG --> EXLOCK --> WALR --> PUB
```

## 3. Current known gaps vs. already-removed mechanisms

- **Current known gaps in `b84ee38b8` (accurate Before; not yet repaired):**
  - **Published-snapshot commit lookup:** `health._tool_commit()` queries only `git -C <scripts_dir> rev-parse --short HEAD` and never reads `published_source.identity_from_file()`, producing `"not known (...not a git repository)"` inside materialized published snapshots and forcing `evaluate_health()` `red` plus `"not known"` `"commit"` fields in snapshot/Library receipts.
  - **Retired-group saved-alarm & carried-notice lifecycle:** `load_alarms()` / `migrate_legacy_alarm()` / `_strict_critical_alarm_exists()` / `_merge_notices()` / `scan_unaccounted()` / `prune_now` have no exit when a Catalog group is retired (`tiers: []`, e.g., Group `V`) or its `required` obligation ends; `latch_domain_alarms()` drops `item["source"]`; `_pack_unit` records `path=str(asset.resolved_root or gname)` (`$HOME` for home-rooted SQLite failures); `evaluate_health` no-copy warnings and `_verify_plan_local` do not gate on `asset.tiers`.
  - **Stale History CLI hint:** `decisions.validate_target_safety()` cites retired `oc.sh history prune --key K [--now]` on `managed_home_rel` refusals.
- **Already-removed mechanisms:** `stale_minutes`, `busy_fail_minutes`, `_busy_limit`, `in_progress_explains_15m`, `recovered_at`, `write_current_run` / `current-run.json`, `LONG_TIERS`, delay-only backup-watch singleton, browser-RAM `createWatch`/`STALE_MS`, `oc.sh backup restore --finish`, History-unit coupling inside `install_or_show_units`, duplicate local `[[units]]` parser in `backup/engine.py`, `engine_restore_receipts`, `restore-marker.json` for Group N, warm-base registry directory, `mode.json`, `OC_BACKUP_CONFIG`, `OC_BACKUP_DECISIONS_DIR`, and `contextlib.suppress` swallows across `backup/**`.
