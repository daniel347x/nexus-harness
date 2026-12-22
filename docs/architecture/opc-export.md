# `nexus-data` Git export: `Room.programs`, `RootBoundaries`, fail-closed chapters, `J2` X-12 unit gate, and act-2 notices

**Beacon tags:** `opc-export`, `opc-memory`, `opc-html-report`.
**Related diagrams:** [Workflowy archiving](opc-archive.md) (`opc-archive`), [Workflowy size](opc-workflowy-size.md) (`opc-workflowy-size`), [memory stores](opc-memory.md) (`opc-memory`), [program cards and reports](opc-cards-reports.md) (`opc-cards-reports`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_export.py`, `scripts/oc_export_layout.py`, `scripts/systemd/oc-export.{service,timer}`, `config/field_ownership.toml`; `U9-P4`, `J2` X-12 `check_timer_registry_for_enable` installer gate, and Dan `[ap:ERM79I]` applied). Report placement, reader resolution, promotion move, and `/r/<ID>/` serving (§3) replaced in place with Step 2 Option C-lite After (`[ap:T97NBK]` rev 2): deleted `resolve_report_parent` and `match_opted_in_dock`; `oc_export.report_folder` places tracked reports strictly under `reports/programs/<folder_name>/<YYYYMM>/<ID>` or `reports/standalone/<YYYYMM>/<ID>`; `oc.sh export dir` and `/r/<ID>/` share `Room.report` + `report_taxonomy.resolve_repo`; `Repo.move` drops `-k`.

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

## 3. Option C-lite report taxonomy, shared `report_taxonomy` reader contract, and fail-closed promotion move (Step 2 · `[ap:T97NBK]` rev 2)

`programs/` and `docks/` stay exclusively `oc_export`'s Markdown tree alone (`resolve_report_parent` and `match_opted_in_dock` are deleted; `_index_manifest` and `unit_folder` stay for unit export). New tracked HTML reports place under `reports/programs/<programs.folder_name>/<YYYYMM>/<ID>/index.html` or `reports/standalone/<YYYYMM>/<ID>/index.html` via `scripts/oc_export.py::report_folder`, and `L.artifact_globs` admits both alongside legacy paths so `Exporter.commit_artifact` upserts root `manifest.json` (`unit_core=None`) without touching `<unit>/manifest.json`. Every tracked-report reader (`oc.sh export dir` via `cmd_dir`/`Exporter.folder_for`, `oc.sh html open --reuse`/`land`, and `phone_links_server.Handler.report_head`) reads `(repository, artifact_path)` from `Room.report` and resolves the repository and folder through ONE pure module `scripts/report_taxonomy.py` (`config/report_taxonomy.toml`); `phone_links_server.py` drops `oc_export.artifact_dir` completely. Zero-row repository reports (`--kind beacon_slice`, etc.) file through `oc.sh html file` → `MemoryWriter` (`"repo_report"`, JSON `html_text`, zero `manifest.json`) or `Repo.foreground()` on declared `[repos]`. `scripts/oc_export_git.py::Repo.move` drops `-k` (`git mv -- src dst`) so promotion moves fail closed on collisions.

```mermaid
flowchart LR
    DIR["oc.sh export dir [ap:&lt;ID&gt;]<br/>cmd_dir (Store.reader) / Exporter.folder_for"] -->|"Room.report -&gt; (repository, artifact_path)"| ROOM["Room.report / Room.program"]
    PLS["scripts/phone_links_server.py<br/>/r/&lt;ID&gt;/ (per-request Store.reader · ZERO artifact_dir)"] -->|"Room.report -&gt; (repository, artifact_path)"| ROOM
    OH["scripts/oc_html.py<br/>open_report / land_report"] -->|"report_folder (reports/programs/... | reports/standalone/...)"| LOC["scripts/oc_export.py<br/>report_folder · commit_artifact"]
    OHF["scripts/oc_html.py::file_report<br/>(ZERO DB · ZERO Workflowy)"] -->|"nexus-data: MemoryWriter('repo_report')<br/>other repo: Repo.foreground()"| GW["scripts/memory/gitwriter.py<br/>VALID_KINDS += 'repo_report' -> _apply_repo_report"]
    TAX["config/report_taxonomy.toml + scripts/report_taxonomy.py<br/>resolve_repo · resolve_artifact_folder · resolve_repo_report_path"]
    DIR & PLS & OH & OHF & GW --> TAX
    OH -->|"nexus-data: MemoryWriter('artifact') -> commit_artifact<br/>other repo: Repo.foreground()"| REPOS[("nexus-data OR declared [repos] Git repo<br/>reports/programs/&lt;folder_name&gt;/&lt;YYYYMM&gt;/&lt;ID&gt;/<br/>reports/standalone/&lt;YYYYMM&gt;/&lt;ID&gt;/<br/>&lt;repo_kind_root&gt;/&lt;relpath&gt;")]
    GW --> REPOS
    PROM["oc_export.Exporter.promote<br/>Repo.move: git mv -- (NO -k)"] --> REPOS
    L3["memory/l3_nexus.py<br/>_record_path excludes /artifacts/*.md"] -. "reads programs/, reports/, docks/" .-> REPOS
```
