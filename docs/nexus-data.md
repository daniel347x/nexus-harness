# nexus-data: Workflowy and artifacts in Git

`oc.sh export` keeps **nexus-data**, a local Git repository with a readable copy of every program in Workflowy (and of
any Anchor Dock tagged `#git--nexus`), with the diagrams and reports programs make. It is for looking and for going
back in time; it is not a restore (the JSON archives in the Manager Library restore). The design and its locked
contract: program [ap:EU5RD2], Leg 5 [ap:UGRFST] (`plan.html` §4); the Engine Room page is *NEXUS DATA · Workflowy
and artifacts in Git* in 🧩 shared tooling.

Dan's memory is the second writer: `oc.sh mem` and `oc.sh desk` keep claims in `memory/claims/`, rulings and
their grill notes in `memory/rulings/`, plus `memory/horizon.md` and `memory/desk-modes.yaml`.
`scripts/memory/gitwriter.py` commits exact paths through `MemoryWriter` under the export's same
`.git/nexus-export-locks/writer.lock`; the export leaves `memory/` alone. See [memory.md](memory.md).

## Where

- **Repository:** `~/nexus-data` on WSL ext4 is the one writable copy (`export.json`'s `repository` names it;
  `memory.config`'s `nexus_data`, `oc.sh export dir`, `oc.sh html`, and the phone-links server read it). No remote.
  Never mapped by Cartographer (its `.nexusignore` holds `*`).
- **Read-only E: view & backup source:** `/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data` (`export.json`'s
  `view_repository`) is a read-only clone of `~/nexus-data` (`commit.gpgsign=true`, `gpg.program=/bin/false`),
  fast-forwarded (`git fetch --no-tags` of the exact commit + `git merge --ff-only`) at the end of every export run
  without locking `~/nexus-data` (about a minute behind, or the sweep's length at 03:00 Eastern). Dan reads it in
  Obsidian/VS Code, and the daily backup (group K) and Library nexus-data capsule read it as before. `publish_view`
  never overwrites, unlinks, or restores dirty E: files: on any dirty/untracked E: artifact or merge collision it stops
  unchanged, records `view_blocked` in `export/status.json`, and raises `nexus:view` once until publication resumes.
- **Settings:** `~/.config/opencode-companion/export.json` (`repository`, `view_repository`, `view_paused`,
  `cap_bytes` 262144, `quiet_seconds` 120, `max_wait_seconds` 900), written when the first `oc.sh export run` creates
  the repository and updated atomically by `oc.sh export relocate --apply`. Without it the export is **not set up**.
- **Code:** `scripts/oc_export.py` (verbs, engine, the daemon seam), `scripts/oc_export_manifest.py` (the
  `nexus-export-unit/1` and `nexus-export-index/1` manifests, O(1) lookups, `backfill_from_git`),
  `scripts/oc_export_relocate.py` (crash-safe relocation and read-only E: publication), `scripts/oc_export_layout.py`
  (names, the file rule, the header, `CARD.md`, the index), `scripts/oc_export_git.py` (the committer),
  `scripts/phone_links_server.py` (a report's address); units `scripts/systemd/oc-export.{service,timer}`; tests
  `scripts/test_oc_export.py`, `scripts/test_w6_archive_export.py`, `scripts/test_s10_export_locks.py`,
  `scripts/test_s10_relocate.py`, `scripts/test_phone_links_server.py`. Slice Catalog tags `opc-export`,
  `opc-html-report`.
- **Local bookkeeping & locks:** `.git/nexus-export/` in `~/nexus-data` (the cursor between commits, the known programs
  and Docks, the last sweep, per-unit staged render files under `render/`, `waiting/` marks, `view-state.json`).
  Workflowy daemon `output_file` scratch (`Source.records` / `Source.render`, via `render_scratch_dir`) uses a
  Windows-visible directory — `/mnt/c/tmp/oc-export-render/` on WSL when the repository sits on Linux ext4 (or
  `OC_EXPORT_RENDER_DIR` when set; `.git/nexus-export/render/` when already under `/mnt/<drive>/` or outside WSL) — with
  per-PID temp files (`records-<pid>.json`, `render-<pid>.md`) unlinked in `finally:`. The timer, archive checkpoint and
  HTML report door share that selector; artifact folders and local staging stay in the configured repository. `run.lock` and `writer.lock`
  live in the sibling `.git/nexus-export-locks/` directory (outside `.git/nexus-export/` so WSL drvfs directory
  retirement never holds an open fd inside the renamed directory). After relocation, `E:/.git/nexus-export` is a
  `RETIRED` regular file pointing to `~/nexus-data`. Status record and relocation lock live in
  `~/.local/state/opencode-companion/export/{status.json,relocate.lock}`. Never committed.

## Layout

```
nexus-data/
  README.md   STARRED.md   .nexusignore   .gitattributes
  manifest.json                              nexus-export-index/1: every unit and artifact, validated
  programs/‹yyyy›/‹mm›/[quick/]‹dd›--‹AP›--‹first title›/
    manifest.json                            nexus-export-unit/1: the unit's identity, records, docks, artifacts
    CARD.md                                  the 📇 card as of the commit: program, title, kind, created, node + its four parts
    PROGRAM.md                               a book: the whole program while it renders under 256 KiB
    README.md                                chapters: the root note, then an index of the records
    ‹created yyyymmdd-hhmm›--‹AP or uuid8›--‹first title›.md   one file per record (a direct child of the root or of a Dock inside)
    ‹Dock name›--‹AP›/README.md …            a Dock inside is a folder, by the same rule
    artifacts/‹AP›/‹file›                    diagrams and reports, under the page they belong to
  docks/‹AP›--‹name›/                        a Dock tagged #git--nexus
  docks/‹AP›--‹name›/manifest.json           nexus-export-unit/1 for that Dock unit
  reports/‹yyyy›/‹mm›/‹AP›/                  a report on a page in no program and no tagged Dock
```

- **The manifests are the machine's copy:** live export, `oc_desk.proxy_context` and `memory.l3_nexus` read the root
  and unit `manifest.json` in O(1) (a pre-manifest history is filled once by `oc.sh export manifest-backfill`), while
  every human-browsable path above stays unchanged. A `manifest.json` is excluded from `churn_7d`, from `only_card`
  commit subjects and from L3 text indexing.
- **The date** is the root's creation day in Eastern time (the Programs list's first date), read once. Afterwards a
  folder and a file are found by the AP-ID (or the UUID's first 8 hex) in their names: **names are fixed at birth**,
  a retitle changes only the heading inside. A title is cut at 32 characters, a Dock's name at 20, and a file's title
  further whenever the whole Windows path would pass 250.
- **The one move:** a quick program promoted to the full procedure (its root note's `policy.profile` is no longer
  `quick`) moves out of `quick/` in a commit that only renames, then the changes follow in a second commit. The rename
  commit atomically updates the root `manifest.json` and the unit's `manifest.json` at its new folder
  (`program_profile: "full"` and the remapped paths).
- **An HTML report's folder** is named by the report's own Anchor Point (`artifacts/‹AP›/index.html`) and found again
  by that name wherever its program's folder has moved (`oc_export.artifact_dir`). The phone-links server
  (`scripts/phone_links_server.py`, user unit `oc-phone-links`) answers it at `https://…:8505/r/‹AP›/`, finding the
  folder at each request; `phone_links_server.address` is the one place that address is composed, so no stored link
  holds a path.
- **Book or chapters, one way:** a program that grows past the cap becomes chapters in one commit and never goes back.
  Completed nodes are not rendered (the composer skips them); a program root inside a program or Dock stays its own.
- **Each file's header:** `node`, `ap`, `program`, `created` (UTC), `state` (`live` or `frozen`) between `---` lines.
  Nothing that changes when the content does not.
- **Removed only on evidence:** a record's file is removed only when the journal shows an agent deleted the page and the
  record's `export_state` in the unit's `manifest.json` is not `frozen` (zero `git grep`). A page moved out (a cut),
  archived, or deleted by hand keeps its file; the folder's README lists it under *No longer in Workflowy here*.

## Commands

All through the launcher, `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh export …`.

```
oc.sh export run [--sweep]               the timer's tick; creates the repository the first time (and only sets the cursor), publishes the E: clone
oc.sh export now "[ap:X]" --reason-file F  export everything at, above or beneath X now, one commit per program
oc.sh export dir "[ap:X]"                the artifacts folder for X (found by its name, else created), else reports/‹yyyy›/‹mm›/‹AP›/
oc.sh export status [--json]             set up?, the last commit, how far the journal is covered, the timer, E: view status
oc.sh export relocate [--to ~/nexus-data] [--apply] [--allow-dirty-view] [--pause-view | --unpause-view]
                                         crash-safe move of the writable copy to Linux ext4 (dry run by default); pauses/resumes E: view publication
oc.sh export timer --install | --on | --off | --status
oc.sh export manifest-backfill [--dry-run]  one-time idempotent backfill of the root and per-unit manifest.json from committed HEAD; touches no human-readable file
```

- **`manifest-backfill`** builds the root `manifest.json` and every unit's once for a history exported before the
  manifests existed, from committed HEAD only, idempotently (a second run writes nothing and makes no commit). It is
  the sole permitted live `oc_export_layout.parse_header` caller.
- **`run`** reads the daemon's write journal (`ManagerLibrary/workflowy/state/activity-YYYY-MM.jsonl`) from the cursor,
  marks each known program a line touches (a write whose target carries `#prog-root` adds a new program at once), and
  exports each one quiet for two minutes, or waiting fifteen. Only the records the journal names are rendered again; the
  README index, `CARD.md` and the artifacts every time. Once a night (the first tick at or after 03:00 Eastern) and on
  `--sweep`: **the sweep** renders every live program Room's indexed inventory lists
  (`oc_seal_status.program_cores`, sealed programs included), skipping roots tagged `#git--none`, plus every exported
  Dock; rebuilds `STARRED.md` from the
  App's ★ and 📌 files; and spawns idle-priority `git gc --auto --quiet` after releasing `run.lock` (outside both
  `run.lock` and `writer.lock`), plus idle-priority plain `git gc --quiet` for the configured E: view clone,
  whose stored `gc.auto=0` stays unchanged. At the end of each run, when `view_repository` is configured and not paused,
  `publish_view` fast-forwards the read-only E: clone and writes `view_head`, `view_behind_s`, and `view_blocked` into
  `~/.local/state/opencode-companion/export/status.json`. Git decides: an unchanged file makes no commit.
- **`now`** is the checkpoint: it exports the program (or tagged Dock) that holds X, or every one beneath X, in full,
  and fails (exit 1) if any of them fails. With the export not set up it refuses with exit 2 and changes nothing.
- **`dir`** answers by AP-ID inside the configured writable repository (`~/nexus-data` after relocation), so a
  promotion breaks nothing: write a report about a page into `‹folder›/artifacts/‹AP›/`, name it in the page by a line
  relative to the program's folder, and the program's next commit carries it. A folder of that name that already exists
  is the answer, wherever the page now sits (outside its program, archived): so `dir` on a report's own page prints the
  folder its report was written into. Files over 5 MB are not committed (keep them in the Library and write a pointer).
- **`relocate`** moves the writable repository from E: to Linux ext4 (`~/nexus-data`) at a quiet moment (dry run by
  default; `--apply` executes). Under exclusive `export/relocate.lock`, it refuses while `git-intent.json` stands or
  while any dirty/untracked E: artifact file or unlanded pre-move report stands (`--allow-dirty-view` proceeds with E:
  publication paused via `--pause-view`, leaving E: untouched and reported via `nexus:view`), clones to a staging folder
  carrying `state.json`, fences E: (`gpg.program=/bin/false`, then `commit.gpgsign=true`), retires `E:/.git/nexus-export`
  to a `RETIRED` regular file pointing to Linux, verifies zero unverified `/proc/<pid>/fd` holders to `I_old` while
  holding both `I_old` and `I_linux` (aborting cleanly via 4a–4c with zero Linux commits if any holder remains), updates
  `export.json`, configures E:'s `origin`, restarts `oc-phone-links`, and restarts `oc-export.timer`. Any failure
  before `RETIRED` is durably written and verified unwinds E:'s commit fence, restores `E:/.git/nexus-export/`,
  removes the zero-commit staging clone, and restarts `oc-export.timer` when previously active. Interrupted runs
  re-classify deterministically into Classes 1–4 with a universal `is_ancestor` commit-preservation guard.
- **`status`** also names any folder written to after it moved out of `quick/` (a stored path that went stale), and
  reports the E: view clone's `view_head`, lag, pause state, and any blocking files.

## Before anything leaves Workflowy: the checkpoint

- **The hook:** the first statement of `oc_freeze.archive_delete`, the one `node.delete` of archived material, runs
  `oc_export.checkpoint` with the archive's own Workflowy connection. Its three callers are the cut's archive step
  (`oc_archive_daily.export_pending`), sealed programs (`oc_archive_sealed.commit_staged`) and old Manager Sessions
  (`oc_carry_forward.archive_block`). **Fail closed:** if the export is set up and the commit fails (the repository
  missing, its lock held past ten minutes, a render failing), it raises `ArchiveRefused`: nothing is deleted, the
  verified archive file is kept, the next run tries again. **With the export not set up** (no settings file) it lets
  the delete through as before.
- **What it commits:** a program root about to leave is exported in full; an **earlier-record Dock**
  (`‹program› · earlier record, cut at -NNN`, tied to its program by the cut ledger's `dock` and `root`, else by its
  name and the `Moved out of [ap:…]` line of its note) has every page in it rendered into its program's folder: a page
  that had a file is rendered into that same file (found by AP-ID), a page that sat inside another page gets a file of
  its own; a block of old sessions does both for everything inside. One commit each, made even when nothing changed,
  with a `leaving` line per page and `Archive: ‹file›`. The folder's README lists those pages under *No longer in
  Workflowy here* as `archived to ‹file›`, and keeps that mark from then on.
- **Why a cut needs nothing else:** a move is not an edit. When the cut moves pages out of the program, their files
  stay where they are; the checkpoint just before the delete is the only moment that matters.
- **The hand path:** `oc.sh archive_cut … --apply` prints the calls for the archive step; before the `node.delete` it
  prints `oc.sh export now "‹Dock›" --reason-file F` (exit 1: stop, nothing is deleted; exit 2: not set up, go on). The
  batch command `oc.sh archive_daily --export-only --apply` runs the checkpoint itself.
- **Not covered:** a delete typed by hand that skips that line, and a page deleted by hand in Workflowy (the journal
  does not see it; its file stays).

## Anchor Docks, by a tag

Tag a Dock `#git--nexus` and run `oc.sh export now "[ap:DOCK]" --reason-file F` once: it is kept from then on at
`docks/‹AP›--‹name›/` (the UUID's first 8 hex when it has no AP-ID), by the same file rule (`PROGRAM.md` while small,
else `README.md` and a file per record), with no card. The journal watches it like a program, and the nightly sweep
renders it again. A program inside a tagged Dock, or a tagged Dock inside a program, stays its own folder and is never
copied into the other (a unit holding one is always chapters). A Dock edited by hand reaches Git after the next cache
refresh. The tag is inert to the slice grammar: `nexus` and `none` are no postfix words and `git` is no Dock family.
A unit whose root is gone from Workflowy, including the daemon's `archived_node_read_only` answer, is dropped
from the watch list; its files and archive marks stay. The archive checkpoint already committed it, so this
final answer does not fail the tick or sweep or hold the journal cursor; other failures still hold it.

## Commits

One program per commit, a subject a person would write (`RT86BM · Claude host architecture · 3 changed`), the paths,
and two trailers: `Reason:` (`journal: N writes, quiet two minutes`, `nightly sweep`, `now: …`) and `Journal-Through:`
(the journal position before every change not yet committed). A run that changed nothing makes no commit; it records
its position in `.git/nexus-export/state.json`, so the next tick does not render the same lines again. A killed run
repeats cleanly: files are written beside and renamed, a failed program's staging is dropped, and the cursor never
passes a change that is not committed.

An HTML report's landing is two commits of different kinds, in this order. First the **durable
artifact request**: `oc.sh html land` submits one `MemoryWriter` `artifact` request (the folder, the
title, and `lead.json`'s bytes or its removal) and drains it only under `writer.lock` through
`Repo.foreground()`. That request writes `lead.json` and commits the folder (`Exporter.commit_artifact`)
— one commit, `‹AP› · HTML report · ‹name›`, with the current `Journal-Through:` carried forward
unchanged, idempotent by its `Request` trailer — or it stays queued: a `Queued` wait expires as exit
**4**, the request stands for the next drain, and nothing landed in the engine. For a live program
it only brings the commit forward; for a report on a page in no program, or on a program gone from
Workflowy, it is the only commit.

Second the **typed landing**: one CAS transaction in `prog_reports` (with `prog_report_links`)
records the artifact path, its SHA-256, the landing provenance, any new title and the report's
links — the authoritative report record, which the page, the card and the `For the human` lines
are then projected from one way. A queued artifact is not a landed report; a committed metadata
row is not a Git commit. A later run repairs whichever of the two is missing without repeating the
one that already happened.

The committer adds exact paths and never asks Git for a status: the working tree on E: is never walked.

## The timer

A system unit pair, `oc-export.timer` (every minute) and `oc-export.service` (a oneshot `oc.sh export run`, so a long
sweep is never overlapped). **Installed off:** `oc.sh export timer --install` writes the units (sudo -n) and reloads
systemd without enabling anything. **Dan's word turns it on:** `oc.sh export timer --on`; `--off` turns it off;
`--status` (and `oc.sh export status`) shows installed, enabled, active.

## Reading it

- A program's status at a moment: `git show ‹commit›:programs/…/CARD.md`; its history: `git log -p -- programs/…/CARD.md`.
- What a program held at a moment: `git log -- programs/…/` and `git show ‹commit›:programs/…/‹file›`.
- Any Markdown reader (Obsidian, VS Code) opens the folder as it is: the README index links every record.

## Report server: one-time setup

`oc-phone-links.service` is a separate **user** unit, not part of `oc.sh export timer --install`
or `start_after_reboot.sh`. It serves HTML reports at `/r/‹AP›/` from nexus-data and the older
phone links from `oc-scratch/opencode-companion/phone-links/`, on loopback port 8505.

The unit template is tracked at `scripts/systemd/oc-phone-links.service`. Install it for the
current user (it creates the directory and writes `~/.config/systemd/user/oc-phone-links.service`):

```bash
python3 -I scripts/phone_links_server.py --install-unit
```

Its `ExecStart` is
`/bin/bash "<canonical checkout>/scripts/source_entry.sh" --python-isolated scripts/phone_links_server.py`:
every service start re-enters `source_entry.sh`, binds published `origin/main` from the canonical
checkout, and runs the bound snapshot's server, so a merge in the checkout reaches the phone's pages
at the next service restart and never mid-run. The template's `@REPO@` placeholder is filled through
`published_source.stable_entry`; a rendered snapshot never names its own folder.

In WSL, as the App user:

```bash
systemctl --user daemon-reload
systemctl --user enable --now oc-phone-links.service
```

User lingering is the shared setup step ([ap:MESGYS] row 14). On Windows, after Tailscale
is connected, add the report mapping with
`tailscale serve --bg --https=8505 http://127.0.0.1:8505`.
Keep the actual HTTPS origin in `~/.config/opencode-companion/pane-remote.json`;
the report address adds `:8505` to that origin. This is separate from the App's port 9911 mapping.
Check `systemctl --user is-active oc-phone-links`, the local 8505 listener, and
`tailscale serve status`; open a landed report's `/r/‹AP›/` address on the phone.
The engine check watches this unit's state, not the HTTPS mapping or a report's contents.

## Limits

- **As fresh as the daemon's cache.** An agent's write is seen at once; a hand edit in Workflowy only after a
  `system.cache.refresh`, then at the next journal line for that program or the nightly sweep.
- **Lossy and readable,** by design: completed nodes left out, Workflowy markup stripped, deep headings flattened.
- **Needs no Workflowy tab** (checked live, Leg 6): the export reads `node.export` and the composer's render to a file.
