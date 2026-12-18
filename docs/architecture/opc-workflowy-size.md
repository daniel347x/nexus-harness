# Workflowy size: nightly text measurement, 50 MB budget line, and retained dev-root visibility

**Beacon tag:** `opc-workflowy-size` (`oc_wfsize.retained_dev_root_lines` is cross-tagged `opc-room-api`; `oc_archive.measure_cache` is cross-tagged `opc-archive`; `nexus_adapter.{parse_snapshot_v1,read_manifest_snapshot}` are cross-tagged `opc-backup` and `opc-archive`; `workflowy_endpoint.state_dir` is cross-tagged `opc-addressing` and `opc-archive`).
**Related diagrams:** [Workflowy archiving](opc-archive.md) (`opc-archive`, the only code that moves material out of live Workflowy), [nexus-data export](opc-export.md) (`opc-export`), [data map](opc-data-map.md) (`opc-data-map`, F2 `dev_roots`).
**Status:** Replaced whole on `d2/followup-desk-size-build` (`[ap:S4URTW]` rev 2; `scripts/oc_wfsize.py`, `scripts/systemd/oc-wfsize.{service,timer}`, `scripts/oc_archive.py`, `scripts/nexus_adapter.py`, `scripts/oc_managers.py`, `scripts/oc_census.py`).

Nightly Workflowy size measurement observes and reports only — it never writes or deletes in Workflowy or on disk outside its own state directory. Under Destination 2, dedicated system timer `oc-wfsize.{service,timer}` (`job:oc-wfsize`, `19:15 UTC`) measures UTF-8 text sizes from the NEXUS base snapshot, saves the complete unclipped report to `reports/YYYY-MM-DD.json`, checks `Room.dev_roots` directly for active development roots on sealed unkept programs (one shared read-only `Room` reader, zero subprocesses, zero coupling to `oc_relay.py`), and delivers a structurally bounded Mail notice to `role:inbox`.

## 1. Nightly measurement, budget store, retained dev-root check, and consumers

```mermaid
flowchart TD
    Timer["Unit 9 system timer: oc-wfsize.{service,timer}<br/>19:15 UTC · pause-class in config/field_ownership.toml<br/>literal TimeoutStartSec / TimeoutStopSec = 3600 (Dan [ap:ERSQ0A])<br/>ExecStart= oc.sh wfsize --scheduled<br/>ExecStopPost= oc.sh engine stopped · job:oc-wfsize (I-13 acts 1 &amp; 2)"]
    WfSize["Unit 9: scripts/oc_wfsize.py --scheduled<br/>(bare oc.sh wfsize remains dry-run on demand;<br/>one shared Room reader across measure &amp; retained_dev_root_lines;<br/>zero oc_relay subprocess)"]
    U7Cache["Unit 7 kept producer: oc_archive.measure_cache(include_nodes=True)<br/>daemon runtime via nexus_adapter.runtime_path -&gt; workflowy_endpoint.state_dir ([nexus] state_dir)<br/>strict manifest v1 + snapshot v1 epoch check (no daemon RPC)<br/>oc_wfsize.measure retries once on vanished/changed snapshot"]
    U7Title["Display-only Manager-Session block labels<br/>oc_wfsize.manager_session_blocks beneath MANAGER_SESSIONS_DOCK<br/>Unit 7: oc_archive_inventory.title · Unit 8: manager_session_ids.extract_from_dock_name<br/>(NEVER used for archival or cleanup membership)"]
    RoomP["Unit 2 Room (I-4, read-only Store.reader())<br/>Room.programs(include_sealed=True, live=False) · Room.program_kind<br/>Room.programs(lifecycle='sealed', include_sealed=True, live=False)<br/>Room.marks(kind='keep', subject_prefix='program:')<br/>Room.dev_roots(program=P, state='active') (indexed F2 dev_roots)"]
    Store[("~/.local/state/opencode-companion/workflowy-size/<br/>status.json (50 MB budget &amp; diff)<br/>state.json.gz (comparison base + noise anchors)<br/>reports/YYYY-MM-DD.json (COMPLETE unclipped report) · nights/YYYY-MM-DD.json.gz (KEEP_NIGHTS=30)")]
    Notice["Structured bounded notice formatter (oc_wfsize.report_text)<br/>alerts &lt;=20/kind · program_growth &lt;=15 · growth_sources &lt;=15 · dev_roots &lt;=25 (failures verbatim)<br/>single-line UTF-8 title cap (120 B) · always ends with Full local report: reports/YYYY-MM-DD.json<br/>(deleted MESSAGE_BUDGET=190_000 &amp; blind tail-chopping notice_message)"]
    Mail["Mail.send (scripts/oc_wfsize.py::send_notice · Design §5.1 act 2, I-5)<br/>sender: job:oc-wfsize · key: wfsize:&lt;kind&gt;:&lt;day&gt;<br/>recipient: role:inbox (concise summary ~4-7 KiB, max &lt;=24 KiB)"]
    Consumers["Read-only consumers<br/>Unit 8: oc.sh managers (oc_managers.read_workflowy_status -&gt; oc_wfsize.status(), overdue &gt; 36 h)<br/>Unit 9: oc_census.py via config/census.json<br/>(reads status.json + complete reports/YYYY-MM-DD.json programs/manager_sessions)"]

    Timer --> WfSize
    WfSize --> U7Cache
    WfSize --> U7Title
    WfSize --> RoomP
    WfSize --> Store
    WfSize -- "alerts, non-empty retained_dev_roots, or measurement failure" --> Notice --> Mail
    Store --> Consumers
```

## 2. Ownership and invariants

| Seam | Owner | Verified behavior |
|---|---|---|
| **Scheduled unit** | `scripts/systemd/oc-wfsize.{service,timer}` | `pause`-class system timer at `19:15 UTC` with literal `TimeoutStartSec=3600` / `TimeoutStopSec=3600`, `ExecStart= oc.sh wfsize --scheduled`, `ExecStopPost= oc.sh engine stopped`, attested `job:oc-wfsize` (`oc_archive_schedule.start_size_check` retired). |
| **Cache & program ownership** | `scripts/oc_archive.py::measure_cache` + `scripts/oc_wfsize.py::measure_records` | Resolves daemon runtime via `nexus_adapter.runtime_path()` -> `workflowy_endpoint.state_dir()`, verifies manifest/snapshot v1 epoch without daemon RPC, counts UTF-8 name+note bytes (completed nodes included), and assigns nearest program solely from `Room.programs(include_sealed=True, live=False)` + `anchor_ids.leading_ap`. |
| **Block-label helpers** | `scripts/oc_wfsize.py::manager_session_blocks` | Uses `oc_archive_inventory.title` and `manager_session_ids.extract_from_dock_name` strictly for display-only Manager-Session block sizes beneath `MANAGER_SESSIONS_DOCK`. |
| **Retained dev-root visibility** | `scripts/oc_wfsize.py::retained_dev_root_lines` -> `Room.{programs,marks,dev_roots}` | Shares one read-only `Room` (`Store.reader()`) with `measure()` inside `run_nightly()`, closing only locally opened readers. Keyset-paginates `Room.programs(lifecycle="sealed", include_sealed=True, live=False)`, `Room.marks(kind="keep", subject_prefix="program:")`, and indexed `Room.dev_roots(program=P, state="active")` to exhaustion with fail-closed envelope and advancing-cursor checks. Emits deterministic `(program, root_path)` lines under `report["retained_dev_roots"]` for active roots on sealed unkept programs; stays quiet on open, `keep`-marked, and `removed` roots. Surfaces any refused, malformed, or incomplete `Room` read as `"Retained dev-roots report failed: ..."` (never collapsing to `[]`) without masking `status.json`. Zero `oc_relay` subprocesses and zero recursive filesystem walks; `oc.sh relay artifacts` remains preserved independently. |
| **Notice delivery** | `scripts/oc_wfsize.py::report_text` + `send_notice` -> `Mail.send` | Keeps `reports/YYYY-MM-DD.json` 100% complete on disk while structurally bounding each Mail notice per section (`<=20` alerts/kind, `<=15` `program_growth`, `<=15` `growth_sources`, `<=25` `retained_dev_roots` with `"Retained dev-roots report failed:"` lines always verbatim first, 120-byte single-line UTF-8 title cap, explicit omitted counts, always keeping `repeat_bytes`, `Full local report: <path>`, and the no-acknowledgement footer; `MESSAGE_BUDGET` and `notice_message` deleted). Sends keyed `wfsize:<kind>:<day>` act-2 notice to `role:inbox` as `job:oc-wfsize` on alerts, non-empty `retained_dev_roots`, or measurement failure (failure nights with >25 retained dev roots point to `oc.sh dev_artifacts list --state active`). |
| **Status consumers** | `scripts/oc_managers.py::read_workflowy_status`, `scripts/oc_census.py::_workflowy_inventory` | `read_workflowy_status()` calls `oc_wfsize.status()` (appending overdue text past 36 h; raising visibly on unreadable/malformed `status.json`); `oc_census.py` reads `status.json` and the referenced report's complete `programs`/`manager_sessions` via `config/census.json`. |
