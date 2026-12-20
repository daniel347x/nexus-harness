# The WSL backup: Asset Catalog v2, Group C scope, saved alarms, recorded-fact health, Group N restore, and `backup-due` rings

**Beacon tag:** `opc-backup` (shared decision seam in `scripts/backup/decisions.py` is cross-tagged `opc-delete-guard` and `opc-stores`; OS holder probes in `scripts/adapters/os_probes.py` are cross-tagged `opc-delete-guard` and `opc-stores`; NEXUS snapshot reader in `scripts/nexus_adapter.py` is cross-tagged `opc-archive` and `opc-workflowy-size`; History capture units in `scripts/history_capture_units.py` are cross-tagged `opc-history`).
**Related diagrams:** [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [tripwire](opc-tripwire.md) (`opc-tripwire`), [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [stores and retention](opc-stores.md) (`opc-stores`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Retention delta follows cleared `[ap:NIZ18D]` revision 2, implemented under `[ap:GV9HTZ]` on baseline `2dee68ed5`. Preserves `[ap:F7GXN8]` / F1 alarm reconciliation, published-snapshot `_tool_commit()` provenance, retired-group and asset-kind-aware notice handling, and approved-delete / in-place restore ownership. Implementation and runtime evidence belong in the socket, not this diagram.

The WSL backup subsystem copies configured store groups to the local vault (`E:\WSL-Backup\`) and Manager Library without reading or inferring program state. `scripts/oc_backup.py` is a thin 14-subcommand CLI (`init`, `run`, `library`, `status`, `due`, `verify`, `prune`, `ack`, `units`, `list`, `restore`, `unaccounted`, `decide`, `apply-decisions`) over `scripts/backup/{catalog,decisions,vault,health,engine}.py`. Health is recorded-fact only (zero wall-clock staleness verdicts, zero delay-only health singleton, zero `current-run.json`), and overdue backup alarms run as first-class `backup-due:<key>:<n>` rings written after each successful receipt.

## 1. Units, Catalog (including retired `tiers: []` groups), capture/retention, saved alarms, health, and `backup-due` rings

```mermaid
flowchart TB
    subgraph UNITS["Six pause-class systemd timer pairs + Windows watchdog"]
        U_WSL["wsl-backup-{15m,1h,6h,daily,library,weekly}.{service,timer}<br/>dynamically discovered by engine.discover_units()<br/>pause-class in config/field_ownership.toml [[units]]<br/>install_or_show_units gates every timer via oc_tripwire.check_timer_registry_for_enable<br/>bound to published_source.stable_entry('scripts/oc.sh') -> materialized snapshot (NO .git)<br/>literal TimeoutStartSec / TimeoutStopSec + ExecStopPost= oc.sh engine stopped · job:wsl-backup-&lt;tier&gt;"]
        U_WIN["wsl-backup-watchdog (scripts/windows/wsl_backup_watchdog.ps1)<br/>hourly · -MultipleInstances IgnoreNew · -ExecutionTimeLimit 3600 s (PT1H)<br/>reads E:\\WSL-Backup\\receipts\\health.json, wsl --list --running (errors -> not known),<br/>wsl-backup-*.service Result, and oc.sh backup status --json due rings -> Windows toast"]
    end

    subgraph ENGINE["Backup Engine, Catalog, Saved Alarms &amp; Recorded-Fact Health · scripts/backup/{catalog,engine,health}.py"]
        CAT["config/backup.json · Asset Catalog v2; retention_domains owns every count and cap<br/>catalog.load_catalog merges active allowlist decisions; no group/global/Library count fallback<br/>local newest 1 + daily firsts 3, J newest 2, dependency-inclusive budget 5; M/P separate<br/>Library daily 3, weekly host/transcripts 2 each, memory/repository 3; monthly firsts end; cap 4 per domain<br/>Group C drops .gemini/antigravity-cli/{conversations,brain,annotations} &amp; hooks.bin<br/>RETIRED GROUPS: explicit 'tiers': [] excluded from capture while old snapshots stay restorable<br/>Asset.required owns missing_required ONLY for tree/sqlite; git K records missing roots/vanished repos at capture"]
        CAP["Capture, Retention &amp; Library (engine.py: run_tier, run_library, run_verify, prune_now)<br/>catalog.asset_admits_member + catalog_fingerprint govern Group C/S deltas &amp; Library filtering<br/>plan_thinning / plan_library_thinning pause ONLY active latched_domains; Last-Good Pin on active degraded notices<br/>_pack_unit &amp; _library_locked write receipt.json['commit'] from health._tool_commit();<br/>_pack_unit sets SQLite degraded_capture notice path=resolved_root/source (never $HOME)<br/>_merge_notices, scan_unaccounted &amp; prune_now drop retired (tiers=[]) notices/pins while keeping active cross-tier notices;<br/>_verify_plan_local gates absent critical failures on active asset.tiers while still verifying retained retired snapshots"]
        ALRM["Saved Alarms (receipts/alarms.json · health.reconcile_alarms / load_alarms / latch_domain_alarms / ack_alarms)<br/>reconcile_alarms (under run.lock; replaces migrate_legacy_alarm) archives Catalog-superseded alarms<br/>(retired tiers=[] for any kind, or ended missing_required for tree/sqlite ONLY;<br/>active git K missing_required &amp; unknown groups stay fail-closed latched until ack) to alarm-&lt;STAMP&gt;-&lt;dom&gt;-superseded.json<br/>before atomically updating alarms.json and renaming legacy ALARM.json last; latch_domain_alarms preserves structured source;<br/>read-only load_alarms &amp; _strict_critical_alarm_exists share _alarm_superseded_by_catalog"]
        HLTH["Recorded-Fact Health (health.evaluate_health / publish_health / _tool_commit)<br/>clock-free ok | degraded | red from vault receipts, runs.jsonl(.1), systemd units[u].exited_at,<br/>reconciled alarms, active decisions, and Room.backup_deadline(key); last_good_at display-only<br/>_tool_commit() reads published_source.identity_from_file(HERE) first (fail-closed on SourceError; zero git fallback),<br/>running git rev-parse --short HEAD only outside a published snapshot;<br/>evaluate_health drops retired carried notices/degraded unaccounted and gates standard no-copy warnings on asset.tiers"]
        RING["backup.engine.due_ring -> engine.operations.store.renew_backup_deadline (Mail.send)<br/>written AFTER durable receipt fsync, in order: backup-due:&lt;key&gt;:&lt;n&gt; -> role:primary<br/>initial rings seeded by role:primary oc.sh backup due --first (health.due_first)"]
    end

    subgraph APP["Stateless UI &amp; CLI Readers"]
        STAT["oc.sh backup status --json (health.evaluate_status_with_due) + oc.sh history status<br/>transcription-pane/backup_status.py (BackupStatus) + static/backup-warning.js (mount)<br/>project owner output verbatim (no second catalog reader, no group special case);<br/>stateless 5-min GRACE_MS over native onset timestamps (exited_at, finished_at, raised_at, passed_at);<br/>timestamp-less structured red cases and read errors show immediately"]
    end

    PUB["oc.sh publication prelude → source_entry.sh → materialized local origin/main tree<br/>code and config load together; an already loaded process is not upgraded"]
    LP["plan_thinning: clean points, pins, carried-group counts and recorded depends_on closure"]
    LIB["Library build under run.lock; existing sources, scope and scrub rules"]
    W["Published weekly C full; library_base = null"]
    SEL["_library_c_state selects usable compatible published weekly full"]
    D["Daily cumulative C delta; library_base = exact weekly set name"]
    F["No usable weekly full: existing full writer emits daily C; library_base = null"]
    R["_library_locked serializes receipt.items.C before publication"]
    BR["_library_c_base: one semantic dependency reader"]
    BP["plan_library_thinning: exact bases, normal C union budget, domain caps<br/>normal_keep and protected_keep are computed, not another ledger"]
    V["_verify_locked: every retained/protected new daily C target against its exact full or own full payload"]
    OLD["Old daily C: dependency unrecorded"]
    HOLD["Keep the whole available legacy daily/weekly cohort while clean new coverage fills"]
    HAND["Configured clean new target fills: select only new daily identities and their bases<br/>expired old physical backlog drains under existing caps"]
    DEL["Existing apply paths → vault.guarded_delete only"]
    U_WSL --> PUB --> CAT --> CAP
    CAT --> LIB
    CAP --> LP --> DEL
    LIB --> W --> SEL
    SEL --> D --> R
    SEL --> F --> R
    W --> BR
    R --> BR
    BR --> BP --> DEL
    BR --> V --> HLTH
    OLD --> HOLD --> HAND --> BP
    R --> HAND
    ALRM --> LP
    ALRM --> BP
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
        WALR["3. Final fail-closed owner_running check<br/>owner_running reads each restore.units name's manager from config/field_ownership.toml [[units]] via oc_tripwire.load_unit_registry; undeclared or unreadable is not known; restore.user_units is not read<br/>refuse restore_in_progress if &lt;target&gt;.restore.json exists<br/>else write backup-restore-record/1 (restore_id, group, snapshot, target, staged, moves)<br/>(separate 'restore --finish' subcommand removed)"]
        PUB["4. Move main + sidecars aside -> os.replace(staged, target)<br/>_fsync_dir -> post-replace quick_check -> unlink &lt;target&gt;.restore.json<br/>(Group N writes NO restore marker; Group P writes its configured restore_marker)"]
    end

    subgraph DEC["Approved Delete Decisions · scripts/backup/decisions.py"]
        BDEC["role:desk -> oc.sh backup decide (create_decision / cancel_decision)<br/>canonicalize_path · validate_target_safety (refuses danger_hit, vault/state, AND bidirectional managed_home_rel;<br/>hint: 'oc.sh history purge --key K [--apply]') · capture_witness · check_live_holders<br/>load_active() fails closed on corrupt_files; verify_and_admit_for_guard + reconcile_admitted + consume_shrink_credits<br/>oc.sh backup apply-decisions -> vault.execute_approved_delete (outside run.lock; receipt written LAST)"]
    end

    STG --> EXLOCK --> WALR --> PUB
```

## 3. Already-removed mechanisms

- **Already-removed mechanisms:** `stale_minutes`, `busy_fail_minutes`, `_busy_limit`, `in_progress_explains_15m`, `recovered_at`, `write_current_run` / `current-run.json`, `LONG_TIERS`, delay-only backup-watch singleton, browser-RAM `createWatch`/`STALE_MS`, `oc.sh backup restore --finish`, `migrate_legacy_alarm` (folded into `reconcile_alarms`), retired `oc.sh history prune --key K [--now]` hint on `managed_home_rel` refusals (replaced with `oc.sh history purge --key K [--apply]`), History-unit coupling inside `install_or_show_units`, duplicate local `[[units]]` parser in `backup/engine.py`, `engine_restore_receipts`, `restore-marker.json` for Group N, warm-base registry directory, `mode.json`, `OC_BACKUP_CONFIG`, `OC_BACKUP_DECISIONS_DIR`, and `contextlib.suppress` swallows across `backup/**`.
- **Retention deletions:** group `retention` precedence, top-level `ladder`, `library_retention`, M/repository Library `newest`, Catalog copies and global/default removal cap, in-code count fallbacks, unconditional monthly firsts, zero-count negative slicing, latest-daily C comparison and `ctx.c_state`. The local restore diagram above is unchanged. No source policy, new service, migration ledger, restore CLI, alarm authority or delete route is added.
