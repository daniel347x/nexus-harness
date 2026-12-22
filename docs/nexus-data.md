# nexus-data: Workflowy and artifacts in Git

> Destination 2 guide reconciled against joined Unit 9 U9-P4, Unit 7, and `J2` (`d10e19196` X-12 timer registry gate) at `d2/part2 @ c0d11e6e1`.

`oc.sh export` keeps a readable Git copy of current programs, explicitly opted-in Docks and their artifacts. Git is for reading and going back in time; the Manager Library's verified JSON archives are the Workflowy restore copy. Managed state is read through Room, not reconstructed from exported Markdown.

Architecture: [opc-export](architecture/opc-export.md). Contracts: Unit 9 [ap:NDZTU4], Unit 7 [ap:Z2IMWS] and Database Design [ap:CQBBJZ].

## Where

- `~/nexus-data` is the configured writable repository on WSL ext4.
- `/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data` is the configured read-only view and backup source. Publication fast-forwards that view; dirty files are left in place and reported.
- `~/.config/opencode-companion/export.json` declares repository paths, layout settings and `Settings.docks`, the explicit Dock list.
- `~/.local/state/opencode-companion/export/status.json` records the exporter's own run outcome. Locks and working files are not committed as program content.

The export and memory share the repository's one writer lock. Memory owns `memory/`; the exporter owns program, Dock and report paths. Those files are projections and authored evidence, never a second Desk or program-state authority.

## Select a root

The routine selection is non-opted-out `Room.programs()` plus `Settings.docks`. A program's `export_opt_out` is its stored fact. Opting a non-program Dock in or out is an explicit act:

```text
oc.sh export dock add "[ap:D]"
oc.sh export dock remove "[ap:D]"
oc.sh export dock list
```

`dock add` verifies the live Dock, records its AP core and Workflowy UUID in settings, and exports it. Removing opt-in keeps its committed history. C7 carries existing manifest-declared Dock units into that list. No Workflowy tag is an export-discovery switch.

Independent nested roots stay separate even when an enclosing program is exported. The boundary set contains **all** Room programs, opted out or not, and all declared Docks. Program identity is compared by AP core, Dock identity by UUID. Split ancestors render alone; clean subtrees render whole; excluded roots are not rendered through their parent. There is no excluded-root count cap.

An unrecorded program kind is named with the declaring act, `oc.sh room program-meta set "[ap:P]" --kind quick|full`; the kind-dependent step is skipped rather than guessed.

## Layout

```text
nexus-data/
  README.md
  STARRED.md
  manifest.json
  programs/YYYY/MM/[quick/]DD--AP--first-title/
    manifest.json
    CARD.md
    PROGRAM.md
    README.md
    created--AP-or-uuid8--first-title.md
  docks/AP--first-title/
    manifest.json
  reports/
    programs/<CORE>--<birth-slug>/<YYYYMM>/<ID>/index.html
    standalone/<YYYYMM>/<ID>/index.html
  beacon-slices/<relpath>.html
```

Small roots are books (`PROGRAM.md`); larger or independently nested roots use chapters and an index (`README.md`). Names are fixed at birth and found again by identity, so retitling changes headings. A recorded quick-to-full promotion moves the program's Markdown folder out of `quick/` via fail-closed `git mv --` (without `-k`); new `--kind program` HTML reports sit under `reports/programs/<programs.folder_name>/<YYYYMM>/<ID>/` and never move on promotion (`programs/` and `docks/` stay exclusively `oc_export`'s Markdown tree alone; historical pre-C-lite `artifacts/` folders remain untouched in place).

`CARD.md` comes from `Room.card(P)`. Manifests describe exported identities, paths, frozen state and archival destinations. A readable exported page is not automatically classified as a decision or ruling by its title.

## Commands and commits

Use `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`.

```text
oc.sh export run [--sweep]
oc.sh export now "[ap:X]" --reason-file F
oc.sh export dir "[ap:X]"
oc.sh export status --json
oc.sh export relocate [--to PATH] [--apply]
oc.sh export timer --install|--on|--off|--status
```

`run` visits the selected roots. `now` checkpoints the innermost enclosing Room program or declared Dock; an opted-out innermost program selects nothing. With no enclosing unit, it selects non-opted-out programs, declared Docks and cut-ledger earlier-record Docks beneath the handle. `dir` resolves tracked reports first through `Room.report` + `report_taxonomy.resolve_repo` (returning the folder in `nexus-data` or the report's declared `--repo` checkout with zero daemon calls on AP handles); non-report handles fall through to unit lookup without leaking an opted-out inner program into an enclosing program's folder.

The exporter commits exact changed paths. A unit's promotion and content update can be separate commits; an archive checkpoint may commit even when content is unchanged. Earlier commits may remain after a later failure. `job:oc-export` reports its own work or failure with an act-2 notice. An admitted run records `last_run_at`, `last_ok_at`, `outcome` and `error` in `status.json` when it reaches status finalization; setup or memory-configuration failure before that path can leave no new run record. A busy scheduled admission returns exit 0 without writing a new run-status record. A failed status write is a loud failure, not a successful run with stale status. An unreadable status file is reported as `status_unreadable`.

Scheduled runs use non-blocking run admission and skip when another owns it. `oc.sh export timer --install` validates `oc-export.timer` against `config/field_ownership.toml` via `oc_tripwire.check_timer_registry_for_enable`, then writes/reloads units without enabling or disabling the timer. `--on` enables and starts it, `--off` disables and stops it, and `--status` reads its installed, enabled and active state. Explicit checkpoints and foreground writers take the OS lock directly; there is no lock-wait deadline or sleep retry. Watched units use only their declared systemd run deadline and stop report.

## Before archived material leaves Workflowy

All archival delete routes call `oc_export.checkpoint`, then the unconditional NEXUS `node.delete.verified_export` v1 gate. A failed configured checkpoint keeps the live root and verified archive file; it is not silently ignored.

Earlier-record material is associated through the cut ledger, `cuts.jsonl`, read loudly. A Dock name or a note's wording is not an alternate association. A move alone does not delete Git history; the checkpoint records the leaving pages and their archive destination.

A complete, error-free subtree read is required before removing a manifested, unfrozen, unarchived file for a page absent from that subtree. Completed pages remain in the membership read; frozen, archived, gone-root and failed-read records are never removed by that predicate. A failed read or render aborts preparation before writes or removals.

## HTML reports and memory

`oc.sh html open --kind program|standalone [--repo NAME]` gives a tracked report its AP identity, Option C-lite folder (`reports/programs/<programs.folder_name>/<YYYYMM>/<ID>/` or `reports/standalone/<YYYYMM>/<ID>/`), immutable `prog_reports` row (`report_kind`, `repository`, `socket_ap`, `session_id`, `artifact_path`), and `/r/<ID>/` address. `oc.sh html land` commits the folder (via `MemoryWriter` `"artifact"` for `nexus-data` or `Repo.foreground()` for another declared `[repos]` checkout in `config/report_taxonomy.toml`) and records the typed landing through `ReportsStore`; a queued artifact request is not a landed report. Card and human-page links are projections of those recorded results. Zero-DB repository-scope reports (`--kind beacon_slice`, extensible via `config/report_taxonomy.toml`) file directly through `oc.sh html file --kind <kind> --file <relpath>` with zero database rows and zero Workflowy pages.

`phone_links_server.address` composes `/r/‹AP›/` links from the configured HTTPS origin; `oc-phone-links.service` resolves every `/r/‹AP›/` request strictly through per-request `Store.reader` → `Room.report(ident).artifact_path` + `report_taxonomy.resolve_repo` (zero `artifact_dir` fallback; pre-`prog_reports` unrowed legacy files stay in Git and return 404). `oc-phone-links.service` uses the published source through the canonical launcher. Read `oc.sh source status --json` for publication; a pushed branch alone does not activate a resident service.

`MemoryWriter` does not export current Desk rulings or modes; those facts live in Core `engine.sqlite3` and are read through Room. It submits retained `claim`, `horizon`, `seed`, `artifact`, and `repo_report` requests under the shared writer lock (leaving `_paths()`'s `memory/`-only invariant untouched for memory appliers). `claims.sqlite3` is authoritative; claim topic files and `horizon.md` are one-way renders of its rows. Existing `memory/rulings/` and `desk-modes.yaml` remain historical records, not a second current writer. See [memory](memory.md).

## Read and recover

Use `git show COMMIT:PATH` or `git log -p -- PATH` to inspect the account as of a commit. This does not rewind the live state or grant a current instruction.

`export relocate` remains the explicit dry-run/apply door for moving the writable repository; it checks OS holders once and reports a refused move or rename by name. It does not loop until an unknown holder disappears. The read-only E: view and its backup capsule remain available; [backup](backup.md) covers restoration into a new directory.
