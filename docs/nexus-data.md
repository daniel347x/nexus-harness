# nexus-data: Workflowy and artifacts in Git

`oc.sh export` keeps **nexus-data**, a local Git repository with a readable copy of every program in Workflowy (and of
any Anchor Dock tagged `#git--nexus`), with the diagrams and reports programs make. It is for looking and for going
back in time; it is not a restore (the JSON archives in the Manager Library restore). The design and its locked
contract: program [ap:EU5RD2], Leg 5 [ap:UGRFST] (`plan.html` §4); the Engine Room page is *NEXUS DATA · Workflowy
and artifacts in Git* in 🧩 shared tooling.

## Where

- **Repository:** `nexus-data` under the repositories folder the daily Git backup reads (`config/backup.json`
  `groups.K.roots`), so `/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data`. No remote. The daily backup (group K)
  picks it up with no setting. Never mapped by Cartographer (its `.nexusignore` holds `*`).
- **Settings:** `~/.config/opencode-companion/export.json` (`repository`, `cap_bytes` 262144, `quiet_seconds` 120,
  `max_wait_seconds` 900), written when the first `oc.sh export run` creates the repository. Without it the export
  is **not set up**.
- **Code:** `scripts/oc_export.py` (verbs, engine, the daemon seam), `scripts/oc_export_layout.py` (names, the file
  rule, the header, `CARD.md`, the index), `scripts/oc_export_git.py` (the committer); units
  `scripts/systemd/oc-export.{service,timer}`; tests `scripts/test_oc_export.py`. Slice Catalog tag `opc-export`.
- **Local bookkeeping:** `.git/nexus-export/` in the repository (the cursor between commits, the known programs and
  Docks, the last sweep, the render scratch). Never committed.

## Layout

```
nexus-data/
  README.md   STARRED.md   .nexusignore   .gitattributes
  programs/‹yyyy›/‹mm›/[quick/]‹dd›--‹AP›--‹first title›/
    CARD.md                                  the 📇 card as of the commit: program, title, kind, created, node + its four parts
    PROGRAM.md                               a book: the whole program while it renders under 256 KiB
    README.md                                chapters: the root note, then an index of the records
    ‹created yyyymmdd-hhmm›--‹AP or uuid8›--‹first title›.md   one file per record (a direct child of the root or of a Dock inside)
    ‹Dock name›--‹AP›/README.md …            a Dock inside is a folder, by the same rule
    artifacts/‹AP›/‹file›                    diagrams and reports, under the page they belong to
  docks/‹AP›--‹name›/                        a Dock tagged #git--nexus
  reports/‹yyyy›/‹mm›/                       a report on a page in no program and no tagged Dock
```

- **The date** is the root's creation day in Eastern time (the Programs list's first date), read once. Afterwards a
  folder and a file are found by the AP-ID (or the UUID's first 8 hex) in their names: **names are fixed at birth**,
  a retitle changes only the heading inside. A title is cut at 32 characters, a Dock's name at 20, and a file's title
  further whenever the whole Windows path would pass 250.
- **The one move:** a quick program promoted to the full procedure (its root note's `policy.profile` is no longer
  `quick`) moves out of `quick/` in a commit that only renames, then the changes follow in a second commit.
- **Book or chapters, one way:** a program that grows past the cap becomes chapters in one commit and never goes back.
  Completed nodes are not rendered (the composer skips them); a program root inside a program or Dock stays its own.
- **Each file's header:** `node`, `ap`, `program`, `created` (UTC), `state` (`live` or `frozen`) between `---` lines.
  Nothing that changes when the content does not.
- **Removed only on evidence:** a record's file is removed only when the journal shows an agent deleted the page and the
  file's last header did not say `frozen`. A page moved out (a cut), archived, or deleted by hand keeps its file; the
  folder's README lists it under *No longer in Workflowy here*.

## Commands

All through the launcher, `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh export …`.

```
oc.sh export run [--sweep]               the timer's tick; creates the repository the first time (and only sets the cursor)
oc.sh export now "[ap:X]" --reason "…"   export everything at, above or beneath X now, one commit per program
oc.sh export dir "[ap:X]"                the artifacts folder for X (created), else reports/‹yyyy›/‹mm›/
oc.sh export status [--json]             set up?, the last commit, how far the journal is covered, the timer
oc.sh export timer --install | --on | --off | --status
```

- **`run`** reads the daemon's write journal (`ManagerLibrary/workflowy/state/activity-YYYY-MM.jsonl`) from the cursor,
  marks each known program a line touches (a write whose target carries `#prog-root` adds a new program at once), and
  exports each one quiet for two minutes, or waiting fifteen. Only the records the journal names are rendered again; the
  README index, `CARD.md` and the artifacts every time. Once a night (the first tick at or after 03:00 Eastern) and on
  `--sweep`: **the sweep** renders every live program found from the Library (`oc_seal_status.known_cores`: History's
  units, stars, cards), skipping roots tagged `#git--none`, plus every exported Dock; rebuilds `STARRED.md` from the
  App's ★ and 📌 files; runs `git gc --auto`. Git decides: an unchanged file makes no commit.
- **`now`** is the checkpoint: it exports the program (or tagged Dock) that holds X, or every one beneath X, in full,
  and fails (exit 1) if any of them fails. With the export not set up it refuses with exit 2 and changes nothing.
- **`dir`** answers by AP-ID, so a promotion breaks nothing: write a report about a page into
  `‹folder›/artifacts/‹AP›/`, name it in the page by a line relative to the program's folder, and the program's next
  commit carries it. Files over 5 MB are not committed (keep them in the Library and write a pointer).
- **`status`** also names any folder written to after it moved out of `quick/` (a stored path that went stale).

## Commits

One program per commit, a subject a person would write (`RT86BM · Claude host architecture · 3 changed`), the paths,
and two trailers: `Reason:` (`journal: N writes, quiet two minutes`, `nightly sweep`, `now: …`) and `Journal-Through:`
(the journal position before every change not yet committed). A run that changed nothing makes no commit; it records
its position in `.git/nexus-export/state.json`, so the next tick does not render the same lines again. A killed run
repeats cleanly: files are written beside and renamed, a failed program's staging is dropped, and the cursor never
passes a change that is not committed.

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

## Limits

- **As fresh as the daemon's cache.** An agent's write is seen at once; a hand edit in Workflowy only after a
  `system.cache.refresh`, then at the next journal line for that program or the nightly sweep.
- **Lossy and readable,** by design: completed nodes left out, Workflowy markup stripped, deep headings flattened.
- **Needs no Workflowy tab** (checked live, Leg 6): the export reads `node.export` and the composer's render to a file.
