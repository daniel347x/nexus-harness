# Workflowy size: nightly text measurement, 50 MB budget line, and retained-root report seam

**Beacon tag:** `opc-workflowy-size` (`oc_archive.measure_cache` is cross-tagged `opc-archive`; `nexus_adapter.{parse_snapshot_v1,read_manifest_snapshot}` are cross-tagged `opc-backup` and `opc-archive`).
**Related diagrams:** [Workflowy archiving](opc-archive.md) (`opc-archive`, the only code that moves material out of live Workflowy), [nexus-data export](opc-export.md) (`opc-export`), [relay series](opc-relay-series.md) (`opc-relay-series`).
**Status:** Verified current behavior at `b84ee38b8` (no Workflowy-size drift since `178eb0829`; `scripts/oc_wfsize.py`, `scripts/systemd/oc-wfsize.{service,timer}`, `scripts/oc_archive.py`, `scripts/nexus_adapter.py`, `scripts/oc_managers.py`, `scripts/oc_census.py`, `scripts/oc_relay.py`). Reflects present source including the currently broken `relay_artifact_lines()` -> `oc.sh relay artifacts --json` contract seam.

Nightly Workflowy size measurement observes and reports only — it never writes or deletes in Workflowy or on disk outside its own state directory. Dedicated system timer `oc-wfsize.{service,timer}` (`job:oc-wfsize`, `19:15 UTC`) measures UTF-8 text sizes from the NEXUS base snapshot and currently shells out to `oc.sh relay artifacts --json` through a broken pre-C7 schema expectation.

## 1. Current nightly measurement, budget store, broken retained-root report seam, and consumers

```mermaid
flowchart TD
    Timer["System timer: oc-wfsize.{service,timer}<br/>19:15 UTC · pause-class in config/field_ownership.toml<br/>TimeoutStartSec=3600 · TimeoutStopSec=3600<br/>ExecStart= oc.sh wfsize --scheduled<br/>ExecStopPost= oc.sh engine stopped · job:oc-wfsize"]
    WfSize["scripts/oc_wfsize.py<br/>bare oc.sh wfsize: read-only dry-run (measure)<br/>--scheduled: run_nightly (measure -> compare -> relay_artifact_lines -> write/prune -> send_notice)"]
    U7Cache["scripts/oc_archive.py::measure_cache(include_nodes=True)<br/>daemon runtime via nexus_adapter.runtime_path -> workflowy_endpoint.state_dir ([nexus] state_dir)<br/>nexus_adapter.read_manifest_snapshot: strict manifest v1 + snapshot v1 epoch check (no daemon RPC)<br/>oc_wfsize.measure retries once on vanished/changed snapshot"]
    RoomP["Room.programs(include_sealed=True, live=False)<br/>(+ Room.program_kind fallback) matched by anchor_ids.leading_ap<br/>nearest-program UTF-8 name+note ownership (zero #prog-root scraping or parse_root)"]
    Title["Display-only Manager-Session block labels<br/>oc_wfsize.manager_session_blocks beneath MANAGER_SESSIONS_DOCK<br/>uses oc_archive_inventory.title + manager_session_ids.extract_from_dock_name"]
    RelaySeam["CURRENT BROKEN SEAM: oc_wfsize.relay_artifact_lines()<br/>subprocess.run(['/bin/bash', LAUNCHER, 'relay', 'artifacts', '--json'])<br/>expects removed oc_relay.retained_artifacts {'roots', 'errors'} (problem/root/bytes)<br/>Current scripts/oc_relay.py::artifacts returns ONLY {'roots': [...]} (from RelayStore + Room.dev_roots)<br/>-> catches KeyError: 'errors' every run, writes report['relay_artifacts'] failure line,<br/>and triggers a spurious role:inbox Mail notice even with zero size alerts"]
    Store[("~/.local/state/opencode-companion/workflowy-size/<br/>status.json (50 MB budget line)<br/>state.json.gz (comparison base + noise anchors)<br/>reports/YYYY-MM-DD.json · nights/YYYY-MM-DD.json.gz (KEEP_NIGHTS=30)")]
    Mail["Mail.send (scripts/oc_wfsize.py::send_notice)<br/>sender: job:oc-wfsize (attested_actor=True, act='notice')<br/>key: wfsize:&lt;kind&gt;:&lt;day&gt; -> recipient: role:inbox"]
    Consumers["Read-only consumers<br/>oc.sh managers: scripts/oc_managers.py::read_workflowy_status -> oc_wfsize.status() (overdue &gt; 36 h)<br/>oc.sh census: scripts/oc_census.py::_workflowy_inventory via config/census.json<br/>(reads status.json + referenced nightly report programs/manager_sessions)"]

    Timer --> WfSize
    WfSize --> U7Cache
    WfSize --> RoomP
    WfSize --> Title
    WfSize --> RelaySeam
    WfSize --> Store
    WfSize -- "budget/growth alert, non-empty relay_lines,<br/>or run failure" --> Mail
    RelaySeam -. "failure line forces notice" .-> Mail
    Store --> Consumers
```

## 2. Current ownership, invariants, and broken seam

| Seam | Current owner (`b84ee38b8`) | Verified current behavior |
|---|---|---|
| **Scheduled unit** | `scripts/systemd/oc-wfsize.{service,timer}` | `pause`-class system timer at `19:15 UTC` with literal `TimeoutStartSec=3600` / `TimeoutStopSec=3600`, `ExecStopPost= oc.sh engine stopped`, attested `job:oc-wfsize` (`oc_archive_schedule.start_size_check` deleted). |
| **Cache & program ownership** | `scripts/oc_archive.py::measure_cache` + `scripts/oc_wfsize.py::measure_records` | Resolves daemon runtime via `nexus_adapter.runtime_path()` -> `workflowy_endpoint.state_dir()`, verifies manifest/snapshot v1 epoch without daemon RPC, counts UTF-8 name+note bytes (completed nodes included), and assigns nearest program solely from `Room.programs(include_sealed=True, live=False)` + `anchor_ids.leading_ap`. |
| **Block-label helpers** | `scripts/oc_wfsize.py::manager_session_blocks` | Uses `oc_archive_inventory.title` and `manager_session_ids.extract_from_dock_name` strictly for display-only Manager-Session block sizes beneath `MANAGER_SESSIONS_DOCK`. |
| **Retained-root report seam (BROKEN)** | `scripts/oc_wfsize.py::relay_artifact_lines` -> `scripts/oc_relay.py::artifacts` | `oc_relay.retained_artifacts` was removed; current `oc.sh relay artifacts --json` returns `{"roots": [...]}` without `"errors"` or `problem`/`root`/`bytes`. `relay_artifact_lines()` still unpacks `report["roots"], report["errors"]`, hits `KeyError: 'errors'` on every scheduled run, populates `report["relay_artifacts"]` with `"Relay artifact report failed: KeyError: 'errors'"`, and forces a `role:inbox` Mail notice (`if report["alerts"] or relay_lines:`). |
| **Notice delivery** | `scripts/oc_wfsize.py::send_notice` -> `Mail.send` | Sends keyed `wfsize:<kind>:<day>` notice to `role:inbox` as `job:oc-wfsize` on budget/growth alerts, non-empty `relay_lines`, or measurement failure. |
| **Status consumers** | `scripts/oc_managers.py::read_workflowy_status`, `scripts/oc_census.py::_workflowy_inventory` | `read_workflowy_status()` (replacing deleted `workflowy_size_health`) calls `oc_wfsize.status()` (appending overdue text past 36 h; raising visibly on unreadable/malformed `status.json`); `oc_census.py` reads `status.json` and the referenced report's `programs`/`manager_sessions` via `config/census.json`. |
