# Workflowy archiving: loud writer freeze, open-program refusal, cut, daily step, and carry-forward

**Beacon tags:** `opc-archive`, `opc-trim`, `opc-workflowy-size`, `opc-history`.
**Related diagrams:** [Workflowy size](opc-workflowy-size.md) (`opc-workflowy-size`), [trim and History](opc-trim.md) (`opc-history`, `opc-trim`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`), [nexus-data export](opc-export.md) (`opc-export`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_freeze.py`, `scripts/oc_archive_cut.py`, `scripts/oc_archive_daily.py`, `scripts/oc_archive_sealed.py`, `scripts/oc_carry_forward.py`, `scripts/oc_archive.py`, `scripts/engine/operations/{schema,store}.py`; `G1` `archive_program` / `program_archives`, `G2` `oc_archive.py` census without `CACHE_DIR`, `[ap:95BZJ7]`, NEXUS `node.delete.verified_export` v1, and Dan `[ap:ERM79I]` applied).

Finished Workflowy records leave the live document through explicit acts and one kept daily system timer (`oc-archive-daily.{service,timer}`, `pause`-class in the tripwire unit registry with a literal deadline under Dan `[ap:ERSQ0A]`). Writers freeze their own completed pages loudly at the act (`O19`); no heuristic freeze sweep runs. Archiving enforces a simple open-program refusal (`lifecycle != 'sealed'` or any recorded running member in `Room.running_sessions`) and requires a live NEXUS `node.delete.verified_export` v1 capability check before any hard delete, then records `operations.program_archives` directly (`G1`) — with zero cross-store reservation fence tables or archived-cohort seeding.

## 1. Archiving workflow, fail-closed export, NEXUS `verified_export` gate, and `program_archives` (`G1`)

```mermaid
flowchart TD
    Caller["Callers (I-3 check_caller + holds | I-13 job:oc-archive-daily)<br/>oc.sh freeze | unfreeze | pin | unpin | release · loud writer freeze_node / pin_node (O19)<br/>oc.sh archive_cut [ap:P] --pages PAGE... (--target DOCK | --create-target --parent PARENT)<br/>oc.sh archive_cut target [ap:P] DOCK | oc.sh archive_cut export DOCK<br/>oc.sh archive_cut --move-root-to DEST [ap:P]<br/>oc.sh archive_cut [ap:P] --attest-snapshot FILE --attest-dock DOCK<br/>oc.sh archive_sealed (sealed programs only; --record-receipt FILE [--apply])<br/>oc.sh archive_daily (pause-class timer, literal deadline [ap:ERSQ0A]; archive_act='archive_program')<br/>oc.sh carry_forward (open + keep maximal roots + optional explicit handles;<br/>--handles or --handles-none on --container retry)<br/>oc.sh archive measure (G2: 23 watch paths, stat-only opencode_native_paths, zero CACHE_DIR)"]
    Room["Room (I-4, engine.sqlite3)<br/>Room.program · Room.programs · Room.running_sessions · Room.session · Room.seat<br/>Room.marks(keep | star) · Room.reports<br/>Room.archive_target · Room.program_archive"]
    Ops[("engine.sqlite3 · operations module<br/>archive_targets (program, dock, set_by, set_at)<br/>program_archives (program, archive_path, archive_sha256,<br/>observed_by, observed_at, basis: confirmed_delete | operator_observed)")]
    NexusLock["NEXUS daemon lock register (Design §1 (c))<br/>non-dedup cache.refresh -> node.ancestors · node.freeze.status · node.freeze.verify<br/>all pre-checks BEFORE dock.create & move"]
    Scry["oc_archive_cut.scry_source + ScryArtifacts<br/>own temp dir + reply keystone_backup_path ONLY<br/>(cuts.jsonl loud failures; zero powershell / listdir diffing)"]
    Move["node.move<br/>archive_cut: require_frozen_root=True, refuse_pinned_descendants=True<br/>carry_forward: refuse_pinned_descendants=False (preserves #pinned carries)"]
    Confirm["Retry confirmation (non-dedup cache.refresh -> read_root)<br/>archived is True ONLY -> already_archived (+ cuts.jsonl receipt)<br/>unreadable / not_found -> REFUSE source_not_found"]
    Export["Fail-closed export chain<br/>cache.refresh -> node.export (-retry-N, never unlinking kept export)<br/>-> witness cache.refresh -> comparable() -> check_frozen -> oc_export.checkpoint"]
    OpenChk{"Whole-program archive:<br/>program sealed, no keep mark,<br/>AND Room.running_sessions(program=P, live=False) empty?"}
    DelGate{"HARD DELETE PREREQUISITE:<br/>NEXUS system.ping capabilities['node.delete.verified_export']<br/>version >= 1, unconditional == true (read live at the act)"}
    Refuse["REFUSE ArchiveRefused / SealedArchiveRefused / StateRefused<br/>program_still_open | nexus_unconditional_verified_export_required |<br/>frozen_target | pinned_target | freeze_register_mismatch | export_mismatch<br/>(zero deletion; live root & verified export kept)"]
    Delete["oc_freeze.archive_delete(export=required)<br/>NEXUS node.delete(verified_export=file)<br/>(uncertain reply keeps export file on disk, exit 1)"]

    Daily["oc_archive_daily.run_daily<br/>current release + register_readable<br/>first_held at the holding act; recorded Keep/not-due skips"]
    DailyFile[("archive/daily/daily-*.json · archive-daily-receipt/2<br/>atomic completed report + count retention<br/>timestamp or explicit null on each held program")]
    Receipt["oc_archive_daily.read_latest_daily_receipt<br/>one newest completed applied /2 reader<br/>explicit previews excluded; read/schema errors are not older fallback"]
    Census["oc_census receipt projections -> measure -> judge<br/>recorded release and hold start; skipped is not held<br/>unknown retains prior alarm causes"]

    Caller --> Room
    Caller -->|"set_archive_target (cut target & daily rotation)"| Ops
    Caller --> NexusLock
    Caller --> Scry
    NexusLock --> Move
    Caller --> Confirm
    Room --> Export
    NexusLock --> Export
    Export --> OpenChk
    OpenChk -- "open program / keep mark / running members" --> Refuse
    OpenChk -- "sealed & zero running members (or cut/carry)" --> DelGate
    DelGate -- "unmet / refused" --> Refuse
    DelGate -- "verified" --> Delete
    Delete -->|"G1: record_program_archive (basis='confirmed_delete')"| Ops
    Caller -->|"G1: --record-receipt FILE --apply (basis='operator_observed')"| Ops
    Caller --> Daily
    Room --> Daily
    NexusLock -->|"current freeze.status observation"| Daily
    Daily -->|"existing protected cut and sealed paths"| Export
    Daily --> DailyFile
    DailyFile --> Receipt
    Receipt -->|"prior recorded timestamp, null or owner no-hold decision"| Daily
    Receipt --> Census
```

`run_daily` records the current freeze-register `release` separately from `register_readable`; a failed read is unknown, never a previous-release fallback. It records `first_held` at the first actual holding decision, including partial cuts, and carries that recorded value through its own applied snapshots. A recorded null stays null while held. Only a recorded owner no-hold result permits a later fresh episode; the existing sealed Keep and valid not-due branches publish `outcome: skipped` with `reason: keep` or `reason: not_due`. These are decision rows, not successful archives.

The shared archive reader selects completed applied `/2` reports in filename order, never reconstructing ages from history or file times. A readable original owner record can receive its first prospective clock recording; an already recorded null cannot re-enter that act. Missing or unreadable continuity leaves the start unknown and is reported without blocking ordinary archive work. Census adapts the same loader to `SourceError` and reads the stored facts without creating them. No state store or initialization flag is added; all export and delete protections above remain unchanged. Contract: [ap:0CIYSS] rev 5.

## 2. Operations archive facts (`scripts/engine/operations/{schema,store}.py` & `G1`)

- **`archive_targets` (`set_archive_target`):** records a program's earlier-record Dock handle (`program:[ap:P]`, `role:primary`, or attested `job:oc-archive-daily` with `act="archive_target"`). Used by `oc_archive_cut.py` (`oc.sh archive_cut target`) and `oc_archive_daily.py` (inspecting recorded target Dock state and rotating cleanly when archived).
- **`program_archives` (`record_program_archive`, wired in `G1`):**
  - `oc_archive_sealed.py` records `basis='confirmed_delete'` immediately after a confirmed `archive_delete` for `role:primary` or an attested unit holding `act="archive_program"` (passed by `oc_archive_daily.py` as `archive_act="archive_program"`).
  - `oc.sh archive_sealed [ap:P] --record-receipt FILE [--apply]` lets `role:primary` record `basis='operator_observed'` for an already-deleted program from its verified export file.
  - Inside `Store.write("operations")`, `record_program_archive` refuses `program_still_open` whenever `Room.program(P).lifecycle != 'sealed'` or `Room.running_sessions(program=P, live=False, tx=tx)` is non-empty, is idempotent on exact repeat, and refuses `already_archived` on conflicting digest/path.

## 3. Retained modules, `G2` census cleanup, and retired mechanisms

- **Kept/rebuilt modules:** `oc_freeze.py` (loud `freeze_node`/`pin_node`, `archive_delete`), `oc_archive_cut.py` (`apply_cut`, `set_cut_target`, `export_cut_dock`, `run_attestation`, `ScryArtifacts`, `cuts.jsonl` loud failures), `oc_archive_sealed.py` (enforces `Room.running_sessions(program=P, live=False)`, `comparable()`, `record_program_archive`, `record_sealed_receipt`), `oc_archive_daily.py` (`oc-archive-daily.{service,timer}`, `pause`-class, target Dock inspection/rotation, daily/carry count retention `§3.9.7`), `oc_carry_forward.py`, `oc_archive_inventory.py`, `oc_archive.py` (`G2`: `measure_cache` via `Room.programs(include_sealed=True, live=False)`, `measure_watch` over `23` fixed locations without deleted `CACHE_DIR`, stat-only `opencode_native_paths()`), `oc_seal_status.py`, `oc_pins.py`, `oc_sessions.py`, `oc_dev_artifacts.py`.
- **Removed/retired:** `CACHE_DIR` watch entry (`G2`), legacy freeze-sweep and archive schedule/alert/registry/binding scripts, legacy archive reservation fences and archived-cohort seeding (`[ap:95BZJ7]`), and Workflowy write-log or legacy type-label readers (`[ap:ERM79I]`).

- **Desk D-744 (`[ap:S17HOI]`) unreadable per-PID `/proc/<pid>` rule:** during dev-root (`oc.sh worktree remove`, `oc.sh dev_artifacts clean`) and Claude purge `/proc` passes, any positive readable `cwd`, `cmdline`, `fd`, or `~/.claude/sessions/<pid>.json` match still holds, and an unreadable `/proc` root still holds fail-closed; unreadable per-PID `/proc/<pid>` entries (`EACCES` / non-dumpable boot daemons) are counted honestly as `proc_unreadable: N` and do not hold (*Tolerated:* a non-dumpable process sitting inside a dev root or holding an unreadable entry is not seen).
- **Sealed retention config (`config/archive.toml`):** `[archive_sealed_after_days]` holds explicit horizons with no code default (Desk D-922 `[ap:16CLXW]`: `full = 1`, `quick = 2`).
