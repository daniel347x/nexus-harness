# Workflowy size: nightly text measurement and 50 MB budget line

**Beacon tag:** `opc-workflowy-size`.
**Related diagrams:** [Workflowy archiving](opc-archive.md) (`opc-archive`, the only code that moves material out of live Workflowy), [nexus-data export](opc-export.md) (`opc-export`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 7 LOCK `[ap:Z2IMWS]` (`packet-u7k` After diagram 3), Unit 9 LOCK `[ap:NDZTU4]` (`packet-u9n`), and F5+F8 LOCK `[ap:TH5013]` (`[ap:ERSQ0A]`). Pending `10d` final source-edge check against merged `d2/part2` tip.

Nightly Workflowy size measurement observes and reports only — it never writes or deletes in Workflowy. Under Destination 2, Unit 9's dedicated system timer `oc-wfsize.{service,timer}` replaces the retired `oc_archive_schedule.start_size_check` hook.

## 1. Nightly measurement, budget store, and consumers

```mermaid
flowchart TD
    Timer["Unit 9 system timer: oc-wfsize.{service,timer}<br/>pause-class in tripwire ONE unit registry<br/>literal TimeoutStartSec / TimeoutStopSec (Dan [ap:ERSQ0A])<br/>ExecStopPost= stop report · job:oc-wfsize (I-13 acts 1 & 2)"]
    WfSize["Unit 9: scripts/oc_wfsize.py --scheduled<br/>(bare oc.sh wfsize remains dry-run on demand;<br/>oc_archive_schedule & oc_seal_status.parse_root removed)"]
    U7Cache["Unit 7 kept producer: oc_archive.measure_cache<br/>daemon runtime via nexus_adapter.runtime_path -> workflowy_endpoint.state_dir ([nexus] state_dir)<br/>strict manifest v1 + snapshot v1 epoch check (no daemon RPC)<br/>programs from Room.programs(include_sealed=True, live=False) + leading_ap<br/>(zero #prog-root tag scraping)"]
    U7Title["Display-only block size labels<br/>Unit 7: oc_archive_inventory.title<br/>Unit 8: manager_session_ids.extract_from_dock_name<br/>(NEVER used for archival or cleanup membership)"]
    RoomP["Unit 2 Room (I-4) & Unit 8 read-only<br/>Room.programs · Room.program_kind<br/>oc_relay.retained_artifacts (read-only)"]
    Store[("~/.local/state/opencode-companion/workflowy-size/<br/>status.json (50 MB budget & diff)<br/>reports/ · nights/ (30-night retention)")]
    Mail["Mail.send (Design §5.1 act 2, I-5)<br/>sender: job:oc-wfsize · key: wfsize:&lt;kind&gt;:&lt;day&gt;<br/>recipient: role:inbox (zero notices/.notices.lock sidecars)"]
    Consumers["Read-only consumers<br/>Unit 8: oc.sh managers (oc_wfsize.status(), overdue &gt; 36 h)<br/>Unit 9: oc_census.py via config/census.json (workflowy / finished / manager-sessions / held reading status.json + referenced report)"]

    Timer --> WfSize
    WfSize --> U7Cache
    WfSize --> U7Title
    WfSize --> RoomP
    WfSize --> Store
    WfSize -- "budget alert or run failure" --> Mail
    Store --> Consumers
```

## 2. Ownership and invariants

| Seam | Owner | Contract |
|---|---|---|
| Scheduled unit | Unit 9 (`oc-wfsize.{service,timer}`) | `pause`-class system unit under Dan `[ap:ERSQ0A]` literal deadline; attested `job:oc-wfsize` (I-13 acts 1 & 2). |
| Cache reader | Unit 7 (`oc_archive.measure_cache`) | Resolves the daemon runtime folder through `nexus_adapter.runtime_path()` → `workflowy_endpoint.state_dir()` (`config/workflowy_pointers.toml` `[nexus] state_dir`), reads local cache snapshot strictly by manifest/snapshot v1 epoch, and resolves programs solely from `Room.programs(include_sealed=True, live=False)` + `leading_ap`. |
| Block-label helpers | Unit 7 (`oc_archive_inventory.title`) + Unit 8 (`manager_session_ids.extract_from_dock_name`) | Strictly display-only formatting of Manager-Session block sizes; never determines archival or carry-forward scope. |
| Notice delivery | Unit 4 `Mail.send` (act 2) | Sends keyed `wfsize:<kind>:<day>` notice to `role:inbox` on budget breach or failure; retired sidecar notice files deleted with `oc_archive_alerts.py`. |
| Status consumers | Unit 8 (`oc_managers.py`), Unit 9 (`oc_census.py` via `config/census.json`) | `oc_managers.py` reads `status.json` via `oc_wfsize.status()`; `oc_census.py` reads `workflowy-size/status.json` (and its referenced nightly report) via `config/census.json` lines `workflowy`, `workflowy:finished`, `workflowy:manager-sessions`, and `workflowy:held`. |
