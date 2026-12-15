# Workflowy archiving: loud writer freeze, cross-store fences, cut, daily step, and carry-forward

**Beacon tags:** `opc-archive`, `opc-workflowy-size`, `opc-history`.
**Related diagrams:** [Workflowy size](opc-workflowy-size.md) (`opc-workflowy-size`), [trim and History](opc-trim.md) (`opc-history`, `opc-trim`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [nexus-data export](opc-export.md) (`opc-export`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 7 LOCK `[ap:Z2IMWS]` (`7a` built, `7b` guarded), F2 LOCK `[ap:ZY46P7]`, `CH-A`/`CH-P` LOCK `[ap:6VNECX]` (`X16`, `X17`), F5+F8 LOCK `[ap:TH5013]`, NEXUS `node.delete.verified_export` v1, and Dan `[ap:ERM79I]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

Finished Workflowy records leave the live document through explicit acts and one kept daily system timer (`oc-archive-daily.{service,timer}`, `pause`-class in the tripwire unit registry with a literal deadline under Dan `[ap:ERSQ0A]`). Writers freeze their own completed pages loudly at the act (`O19`); no heuristic freeze sweep runs. Every archival delete requires both a live `node.delete.verified_export` v1 capability check on NEXUS and the cross-store `CH-A` (`X16`) / `CH-P` (`X17`) fences in `engine.sqlite3`.

## 1. Archiving workflow, fail-closed export, and NEXUS `verified_export` delete gate

```mermaid
flowchart TD
    Caller["Callers (I-3 check_caller + holds | I-13 job:oc-archive-daily)<br/>oc.sh freeze | unfreeze | pin | unpin | release · loud writer freeze_node / pin_node (O19)<br/>oc.sh archive_cut (+ --move-root-to | export | ledger-repair)<br/>oc.sh archive_sealed (sealed only, never seals; C7 step 10.1b --seed-c7)<br/>oc.sh archive_daily (pause-class timer, literal deadline [ap:ERSQ0A]; freezes nothing)<br/>oc.sh carry_forward (open + keep maximal roots + --handles; retry requires --handles)<br/>oc.sh archive measure · oc.sh sessions (recorded-handle snapshots)"]
    Room["Room (I-4, engine.sqlite3)<br/>Room.program · Room.programs · Room.session · Room.seat<br/>Room.marks(keep | star) · Room.reports<br/>Room.active_archive_operations · Room.program_archive"]
    NexusLock["NEXUS daemon lock register (Design §1 (c))<br/>non-dedup cache.refresh -> node.ancestors · node.freeze.status · node.freeze.verify<br/>all pre-checks BEFORE dock.create & move"]
    Scry["oc_archive_cut.scry_source + ScryArtifacts<br/>own temp dir + reply keystone_backup_path ONLY<br/>(cuts.jsonl loud failures; zero powershell / listdir diffing)"]
    Move["node.move<br/>archive_cut: require_frozen_root=True, refuse_pinned_descendants=True<br/>carry_forward: refuse_pinned_descendants=False (preserves #pinned carries)"]
    Confirm["Retry confirmation (non-dedup cache.refresh -> read_root)<br/>archived is True ONLY -> already_archived (+ cuts.jsonl receipt)<br/>unreadable / not_found -> REFUSE source_not_found"]
    Export["Fail-closed export chain<br/>cache.refresh -> node.export (-retry-N, never unlinking kept export)<br/>-> witness cache.refresh -> comparable() -> check_frozen -> oc_export.checkpoint"]
    DelGate{"HARD DELETE PREREQUISITES (ALL 3 ARCHIVAL ROUTES):<br/>1) NEXUS system.ping capabilities['node.delete.verified_export']<br/>   version >= 1, unconditional == true (read live at the act)<br/>2) CH-A reservation recorded in operations.archive_operations"}
    Refuse["REFUSE ArchiveRefused<br/>nexus_unconditional_verified_export_required |<br/>frozen_target | pinned_target | freeze_register_mismatch | export_mismatch<br/>(zero deletion; live root & verified export kept)"]
    Delete["oc_freeze.archive_delete(export=required)<br/>NEXUS node.delete(verified_export=file)<br/>(uncertain reply keeps export file on disk, exit 1)<br/>records operations.program_archives on whole-program archive"]

    Caller --> Room
    Caller --> NexusLock
    Caller --> Scry
    NexusLock --> Move
    Caller --> Confirm
    Room --> Export
    NexusLock --> Export
    Export --> DelGate
    DelGate -- "unmet / refused" --> Refuse
    DelGate -- "verified" --> Delete
```

## 2. Cross-store archive fences (`CH-A` `X16` and `CH-P` `X17`)

```mermaid
flowchart LR
    subgraph FENCE["ENGINE_SCHEMA step 11 (min_writer_version = 11 fences older engine <= 10 builds)"]
        ACT["Conflicting writers:<br/>programs.birth · sessions.start · sessions.seat<br/>sessions.declare_socket · programs.reopen<br/>MarkStore.set_mark (program: keep / restoring star)"]
        FAST{"Room.active_archive_operations<br/>(limit=1, tx=tx) empty?"}
        OK_FAST["Pass with ZERO NEXUS preflight<br/>(offline fast path)"]
        PRE["Preflight canonical lowercase 36-char UUID ancestry<br/>outside transaction -> X16 checks<br/>Room.active_archive_operations_by_handles(handles, tx)"]
        X16{"UUID overlap with<br/>active archive_operations?"}
        REF16["REFUSE archive_in_progress<br/>(or archive_preflight_unavailable)"]
        X17{"programs.reopen / follow-up:<br/>Room.program_archive(P, tx)<br/>exists? (CH-P X17)"}
        REF17["REFUSE program_archived<br/>(start new quick program citing archived handle)"]
        COMMIT["Commit act"]
    end

    ACT --> FAST
    FAST -- "yes (common case)" --> X17
    FAST -- "no (reservation active)" --> PRE --> X16
    X16 -- "yes" --> REF16
    X16 -- "no" --> X17
    X17 -- "yes" --> REF17
    X17 -- "no" --> COMMIT
    OK_FAST -. "no active reservations" .-> FAST
```

## 3. Retained modules and retired scripts

- **Kept/rebuilt modules:** `oc_freeze.py` (loud `freeze_node`/`pin_node`, `archive_delete`), `oc_archive_cut.py` (`apply_cut`, `export_cut_dock`, `ledger_repair`, `cuts.jsonl` loud failures), `oc_archive_sealed.py` (`export_sealed_root`, `--seed-c7`), `oc_archive_daily.py` (`oc-archive-daily.{service,timer}`, `pause`-class, daily/carry count retention `§3.9.7`), `oc_carry_forward.py`, `oc_archive_inventory.py`, `oc_archive.py` (`measure_cache`, `measure_trimming`), `oc_seal_status.py`, `oc_pins.py`, `oc_sessions.py`, `oc_dev_artifacts.py`.
- **Deleted whole:** `oc_freeze_sweep.py`, `oc_archive_schedule.py`, `oc_archive_alerts.py`, `oc_registry.py`, `oc_binding.py`, `oc_freeze.activity` (zero Workflowy write-log reading and zero record-kind metadata per Dan `[ap:ERM79I]`).
