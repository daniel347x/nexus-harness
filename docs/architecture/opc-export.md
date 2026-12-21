# `nexus-data` Git export: `Room.programs`, `RootBoundaries`, fail-closed chapters, `J2` X-12 unit gate, and act-2 notices

**Beacon tags:** `opc-export`, `opc-memory`, `opc-html-report`.
**Related diagrams:** [Workflowy archiving](opc-archive.md) (`opc-archive`), [Workflowy size](opc-workflowy-size.md) (`opc-workflowy-size`), [memory stores](opc-memory.md) (`opc-memory`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_export.py`, `scripts/oc_export_layout.py`, `scripts/systemd/oc-export.{service,timer}`, `config/field_ownership.toml`; `U9-P4`, `J2` X-12 `check_timer_registry_for_enable` installer gate, and Dan `[ap:ERM79I]` applied). Before grounding (§3) added against `0c4fdb139` for `[ap:Z1UFJ7]` / `[ap:T97NBK]` (current artifact lookup, duplicate `oc_html._report_folder` beside `Exporter.folder_for`, `promote` manifest remap, and `/r/<ID>/` reader).

`oc.sh export` renders selected programs and Docks from Workflowy into Git (`nexus-data`) using `Room.programs` and explicit `export_opt_out` — with zero Workflowy tag discovery (`#prog-root`/`#git--nexus`/`#git--none`), zero Workflowy write-log `Journal` reading, and zero retired record-type metadata (`[ap:ERM79I]`). Its scheduled timer unit (`oc-export.{service,timer}`) installs strictly through O9's X-12 `oc_tripwire.check_timer_registry_for_enable` gate (`J2`).

## 1. Selection, `RootBoundaries`, recursive chapter composition, `J2` X-12 unit gate, and fail-closed commit

```mermaid
flowchart TB
    subgraph SCHED["Scheduled Unit · scripts/systemd/oc-export.{service,timer} (J2 · Dan [ap:ERSQ0A])"]
        TMR["oc-export.{service,timer} (pause-class)<br/>installed via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>literal systemd deadline + ExecStopPost= · job:oc-export (I-13 acts 1 & 2)"]
    end

    subgraph SEL["Unit Selection vs. Nested-Root Exclusion · oc_export.py + oc_export_layout.py"]
        ROOM["Room.programs() (I-4, engine.sqlite3)<br/>ALL recorded programs + export_opt_out flag"]
        DOCKS["Settings.docks (explicit opted-in Docks)"]
        UNITS["exportable_units<br/>(non-opted-out Room.programs() U Settings.docks)<br/>ZERO #prog-root / #git--nexus / #git--none tag scraping"]
        BOUNDS["RootBoundaries(program_cores, dock_uuids)<br/>built over ALL Room.programs() (incl. opted-out) by AP core<br/>+ Settings.docks by UUID<br/>(prevents nested opted-out program or opted-in Dock from leaking)"]
    end

    subgraph RENDER["Recursive Chapter Composition & Manifests"]
        CHAP["oc_export_layout.render_chapter<br/>is_boundary_root · has_excluded_descendant<br/>Source.render(alone=True) on split ancestors +<br/>Source.render on maximal clean subtrees<br/>fence-aware clamped ATX heading shifts (zero 15-root cap)"]
        FAIL{"Any subtree read<br/>or render error?"}
        ABORT["Fail closed: exit non-zero · keep manifested Git files untouched<br/>write loud failure to status.json & emit job:oc-export act-2 notice (A9)"]
        GIT["Write nexus-export-unit/1 & nexus-export-index/1 manifests<br/>commit to nexus-data under gitwriter lock (zero wait_s deadline)<br/>record loud outcome in status.json"]
    end

    subgraph CUT["Archive Cuts Coupling (Unit 7)"]
        CUTS["oc_archive_cut -> cuts.jsonl (loud failures; zero swallows)<br/>oc_export.checkpoint verified before archival delete"]
    end

    TMR --> UNITS
    ROOM --> UNITS
    DOCKS --> UNITS
    ROOM --> BOUNDS
    DOCKS --> BOUNDS
    UNITS --> CHAP
    BOUNDS --> CHAP
    CHAP --> FAIL
    FAIL -- "yes" --> ABORT
    FAIL -- "no" --> GIT
    CUTS -. "checkpoint before delete" .-> GIT
```

## 2. Deleted export discovery and journal machinery (`2a578068a`, `[ap:ERM79I]`)

- **Deleted tag & record-type discovery:** `oc_export_layout` `is_program_root`, `is_unit_root`, `OPT_OUT_TAG`, `DOCK_TAG`, manifest type-label inference, `backfill_from_git`, `_backfill_unit`, and `oc_session._program_ledger`.
- **Deleted Workflowy write-log & git-message scrapers (`[ap:ERM79I]`):** `oc_export.Journal` / `journal_folder` / `journaled_removals` (zero Workflowy write-log reading), `oc_export_git.latest_export_message`, `oc_export.earlier_index` / `earlier_unit`, and `oc_export_relocate.wait_for_no_unverified_holders` / `_rename_dir_retry_eacces`.
- **Fail-closed error handling:** zero `suppress(Exception)` swallows (failed status writes or subtree reads exit non-zero and send a keyed `job:oc-export` act-2 notice to `role:inbox` / `role:primary`).

## 3. Current report-folder lookup, duplicate HTML placement, and `/r/<ID>/` reader (Before · `0c4fdb139`)

`oc_export.artifact_dir` (`scripts/oc_export.py:237-255`) is the read-only identifier lookup shared by `phone_links_server.Handler.report_head` (`/r/<ID>/`), `Exporter.folder_for` (`oc.sh export dir`), and `oc_html` (`_report_folder` / `land_report`). For **new** report folders, however, `oc_html.open_report` currently calls its own private `oc_html._report_folder` (`scripts/oc_html.py:191-202`) instead of consulting `oc_export`'s manifest lookup (`Exporter.find_folder`), `_require_export_opt_out`, or `Settings.docks`, while `Exporter.folder_for` (`scripts/oc_export.py:1641-1690`) serves only `oc.sh export dir` (`:2412`). On quick→full promotion, `Exporter.promote` (`:1246-1285`, using `git mv -k` in `scripts/oc_export_git.py:613`) remaps unit and root `manifest.json` paths out of `quick/` without updating `engine.sqlite3:prog_reports.artifact_path`.

```mermaid
flowchart LR
    DIR["oc.sh export dir HANDLE"] --> FF["oc_export.Exporter.folder_for (:1641-1690)<br/>artifact_dir -> ancestors walk -> Exporter.find_folder (manifest.json)<br/>+ _require_export_opt_out + Settings.docks"]
    OH["oc_html.open_report (:234-304)"] --> RF["oc_html._report_folder (:191-202)<br/>private second locator: artifact_dir first,<br/>else raw L.program_folder(started_at, title, quick) or reports/YYYY/MM<br/>(bypasses manifest.json, export_opt_out, Settings.docks)"]
    LAND["oc_html.land_report (:558-632)"] -->|"MemoryWriter -> commit_artifact (:1700+)<br/>(skipped on export_opt_out / --no-commit)"| ND[("nexus-data + manifest.json<br/>programs/YYYY/MM/[quick/]DD--AP--slug/artifacts/&lt;ID&gt;/<br/>docks/&lt;AP&gt;--slug/artifacts/&lt;ID&gt;/ · reports/YYYY/MM/&lt;ID&gt;/")]
    PROM["oc_export.Exporter.promote (:1246-1285)<br/>git mv -k (oc_export_git.py:613) + manifest remap<br/>(does not update prog_reports.artifact_path)"] --> ND
    FF & RF -->|"artifact_dir / mkdir"| ND
    PLS["phone_links_server.Handler.report_head<br/>GET /r/&lt;ID&gt;/ (:81-137)"] --> AD["oc_export.artifact_dir (:237-255)<br/>manifest.json artifacts -&gt; unit folders -&gt; L.artifact_globs"] --> ND
```
