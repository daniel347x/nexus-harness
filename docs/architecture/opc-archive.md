# Workflowy archiving: loud writer freeze, open-program refusal, cut, daily step, and carry-forward

**Beacon tags:** `opc-archive`, `opc-workflowy-size`, `opc-history`.
**Related diagrams:** [Workflowy size](opc-workflowy-size.md) (`opc-workflowy-size`), [trim and History](opc-trim.md) (`opc-history`, `opc-trim`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [nexus-data export](opc-export.md) (`opc-export`).
**Status:** Reconciled against joined `346e1db56` source (Unit 7 Chain 1 `oc_freeze.py`, `oc_archive_cut.py`, `oc_archive_daily.py`, `oc_archive_sealed.py`, `oc_carry_forward.py`; F8 `scripts/engine/operations/{schema,store}.py`; `[ap:95BZJ7]` removals; NEXUS `node.delete.verified_export` v1; Dan `[ap:ERM79I]`). Consumer-pending for `10d`: `G1` caller wiring from sealed-program archival into `operations.program_archives`.

Finished Workflowy records leave the live document through explicit acts and one kept daily system timer (`oc-archive-daily.{service,timer}`, `pause`-class in the tripwire unit registry with a literal deadline under Dan `[ap:ERSQ0A]`). Writers freeze their own completed pages loudly at the act (`O19`); no heuristic freeze sweep runs. Archiving enforces a simple open-program refusal (`lifecycle != 'sealed'` or any open session in `Room.open_sessions`) and requires a live NEXUS `node.delete.verified_export` v1 capability check before any hard delete — with zero cross-store reservation fence tables or archived-cohort seeding.

## 1. Archiving workflow, fail-closed export, and NEXUS `verified_export` delete gate

```mermaid
flowchart TD
    Caller["Callers (I-3 check_caller + holds | I-13 job:oc-archive-daily)<br/>oc.sh freeze | unfreeze | pin | unpin | release · loud writer freeze_node / pin_node (O19)<br/>oc.sh archive_cut (+ target | --move-root-to | export | ledger-repair)<br/>oc.sh archive_sealed (sealed programs only; never seals)<br/>oc.sh archive_daily (pause-class timer, literal deadline [ap:ERSQ0A]; freezes nothing)<br/>oc.sh carry_forward (open + keep maximal roots + --handles; retry requires --handles)<br/>oc.sh archive measure · oc.sh sessions (recorded-handle snapshots)"]
    Room["Room (I-4, engine.sqlite3)<br/>Room.program · Room.programs · Room.open_sessions · Room.session · Room.seat<br/>Room.marks(keep | star) · Room.reports<br/>Room.archive_target · Room.program_archive"]
    Ops[("engine.sqlite3 · operations module<br/>archive_targets (program, dock, set_by, set_at)<br/>program_archives (program, archive_path, archive_sha256,<br/>observed_by, observed_at, basis: confirmed_delete | operator_observed)")]
    NexusLock["NEXUS daemon lock register (Design §1 (c))<br/>non-dedup cache.refresh -> node.ancestors · node.freeze.status · node.freeze.verify<br/>all pre-checks BEFORE dock.create & move"]
    Scry["oc_archive_cut.scry_source + ScryArtifacts<br/>own temp dir + reply keystone_backup_path ONLY<br/>(cuts.jsonl loud failures; zero powershell / listdir diffing)"]
    Move["node.move<br/>archive_cut: require_frozen_root=True, refuse_pinned_descendants=True<br/>carry_forward: refuse_pinned_descendants=False (preserves #pinned carries)"]
    Confirm["Retry confirmation (non-dedup cache.refresh -> read_root)<br/>archived is True ONLY -> already_archived (+ cuts.jsonl receipt)<br/>unreadable / not_found -> REFUSE source_not_found"]
    Export["Fail-closed export chain<br/>cache.refresh -> node.export (-retry-N, never unlinking kept export)<br/>-> witness cache.refresh -> comparable() -> check_frozen -> oc_export.checkpoint"]
    OpenChk{"Whole-program archive:<br/>program sealed AND<br/>Room.open_sessions(P) empty?"}
    DelGate{"HARD DELETE PREREQUISITE:<br/>NEXUS system.ping capabilities['node.delete.verified_export']<br/>version >= 1, unconditional == true (read live at the act)"}
    Refuse["REFUSE ArchiveRefused / StateRefused<br/>program_still_open | nexus_unconditional_verified_export_required |<br/>frozen_target | pinned_target | freeze_register_mismatch | export_mismatch<br/>(zero deletion; live root & verified export kept)"]
    Delete["oc_freeze.archive_delete(export=required)<br/>NEXUS node.delete(verified_export=file)<br/>(uncertain reply keeps export file on disk, exit 1)"]

    Caller --> Room
    Caller -->|"set_archive_target (cut target & daily rotation)"| Ops
    Caller --> NexusLock
    Caller --> Scry
    NexusLock --> Move
    Caller --> Confirm
    Room --> Export
    NexusLock --> Export
    Export --> OpenChk
    OpenChk -- "open program / open sessions" --> Refuse
    OpenChk -- "sealed & zero open sessions (or cut/carry)" --> DelGate
    DelGate -- "unmet / refused" --> Refuse
    DelGate -- "verified" --> Delete
    Delete -. "G1 pending 10d: record_program_archive" .-> Ops
```

## 2. Operations archive facts (`scripts/engine/operations/{schema,store}.py`)

- **`archive_targets` (`set_archive_target`, joined & wired):** records a program's earlier-record Dock handle (`program:[ap:P]`, `role:primary`, or attested `job:oc-archive-daily` with `act="archive_target"`). Already invoked by `oc_archive_cut.py` (`oc.sh archive_cut target`) and `oc_archive_daily.py` (inspecting recorded target Dock state and rotating cleanly when archived).
- **`program_archives` (`record_program_archive`, joined; `G1` caller wiring pending `10d`):** records verified whole-program archives (`basis IN ('confirmed_delete', 'operator_observed')`) for `role:primary` or an attested unit (`confirmed_delete` only). Enforces the simple open-program refusal inside `Store.write("operations")`: refuses `program_still_open` whenever `Room.program(P).lifecycle != 'sealed'` or `Room.open_sessions(program=P)` is non-empty, is idempotent on exact repeat, and refuses `already_archived` on conflicting digest/path.

## 3. Retained modules and retired mechanisms

- **Kept/rebuilt modules:** `oc_freeze.py` (loud `freeze_node`/`pin_node`, `archive_delete`), `oc_archive_cut.py` (`apply_cut`, `target`, `export`, `ledger_repair`, `ScryArtifacts`, `cuts.jsonl` loud failures), `oc_archive_sealed.py` (enforces `Room.open_sessions` before whole-program archiving, `comparable()`), `oc_archive_daily.py` (`oc-archive-daily.{service,timer}`, `pause`-class, target Dock inspection/rotation, daily/carry count retention `§3.9.7`), `oc_carry_forward.py`, `oc_archive_inventory.py`, `oc_archive.py` (`measure_cache`, `measure_trimming`), `oc_seal_status.py`, `oc_pins.py`, `oc_sessions.py`, `oc_dev_artifacts.py`.
- **Removed/retired:** legacy freeze-sweep and archive schedule/alert/registry/binding scripts, legacy archive reservation fences and archived-cohort seeding (`[ap:95BZJ7]`), and Workflowy write-log or legacy type-label readers (`[ap:ERM79I]`).
