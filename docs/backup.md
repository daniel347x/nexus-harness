# The WSL backup

`oc.sh backup` (`scripts/oc_backup.py`, settings in `config/backup.json`) backs up WSL home data, selected Windows
files and local Git work into **`E:\WSL-Backup\`** (`/mnt/e/WSL-Backup`), outside the home and not uploaded.
The separate daily set goes to the Manager Library, also on E:, where this system ends. Copying the Library
off this machine is the user's own, with their own tools, outside this system (recommended; Dan's SyncBack →
`D:` at 09:00 → Backblaze is one example). Why and what: the backup plan [ap:UT4IK9].
Check it all with one command:

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup status        # --json for the App
```

## What is copied, and how often

| Group | What | Every 15 minutes | Daily base (05:15) |
|---|---|---|---|
| A | registries, logins, account homes, `~/.config`, dotfiles, small state, proxy state | whole | whole |
| B | OpenCode's database (`opencode.db`) | whole | whole |
| C | Claude transcripts (`~/.claude/projects`) and the host's run folders | files changed since the base | whole |
| D | History's database (`archive.sqlite3`) | only when it changed | whole |

The engine's store (`~/.local/state/opencode-companion/engine/engine.sqlite3`: the standing roles' tenures, queue, duties
and the keeper's heartbeat, spec [ap:D0GOY0] §3, §22.4) is small state in **A**: copied every 15 minutes and in the
daily base by SQLite's online backup, like every database here, with nothing added to the scripts. The engine's index
lives inside that store, alongside Program Core's durable record kinds and retype history, so A carries all of them.
The engine's Library folder (`‹library_dir›/engine/programs/‹program›/`:
each program's diary of the engine's journal and its shape, written by the engine's keeper) is group **L**, a tree
copied in the daily base. Its root is the Library's one setting, `library_dir` in `config/session-history.json`,
named by the group's `root_key`, so no path is written for it. L never enters the Library's own daily set: it comes
from the Library.

Manager memory's search index (`~/.cache/opencode-companion/memory/index.sqlite3`, about 4.7 GB including paid
embeddings) is group **M**, copied **daily only**, at 05:15, by SQLite's online backup and `quick_check`. One local
copy stays in `E:\WSL-Backup\snapshots\…-daily-memory\M.sqlite3.gz`; the Library job carries it into
`‹library_dir›\system-backup\memory\…-daily-memory\M.sqlite3.gz`, keeping the newest **three good copies**, not
the daily set's 14-day/monthly rotation. A shrink over 30 % latches the usual alarm and suspends thinning until
`oc.sh backup ack` after checking. Restore the local copy with `restore M --from …-daily-memory --to NEW_FOLDER`,
or decompress the Library's `M.sqlite3.gz` to a side file and run `PRAGMA quick_check`. Stop the memory ingest timer
and any running `mem` writer before replacing `index.sqlite3`; move the old database and its `-wal`/`-shm` aside
together, then install the checked copy without old sidecars and restart the timer. Other derived caches rebuild.
Without a copy, `oc.sh mem ingest` then `oc.sh mem embed` recreates the index, paying to embed its documents again.

Every 6 hours (00:20, 06:20, 12:20, 18:20), each in its own folder: **E** the usage database (`usage.sqlite`; its own
daily copy into the Library at 04:30 is unchanged) and **F** the Claude host database (`host.sqlite3`, about 32 GB,
only that file). D is current because History's own capture (`oc-history-capture.timer`, at :10/:25/:40/:55)
copies every changed conversation, open ones included, five minutes before each 15-minute run
(`docs/session-history.md` § *Background operation*). Hourly (:05) **G** the Workflowy nodes cache: the snapshot
the daemon's `cartographer_jobs/.coherence/*/manifest.json` names (only that glob is read; `cartographer_jobs` itself is
never listed). In the daily base, **H** the daemon's `archive_folder.json`, `broker_token` and pre-delete exports
(`nexus_backups\`) and **I** the rebuild facts: version manifests (OpenCode by `--version` only), the dpkg and unit
lists, `/etc` pieces (the two root-only files through the one narrow sudo rule, below), the repositories' ignored local
files, five AutoHotkey Startup shortcuts, and each named home checkout's HEAD, status, uncommitted diff and small
untracked files (`git --no-optional-locks`). **J** the Claude Code binaries, only when their version changes (a
hard-linked copy is stored once). **K** saves local Git stores and checkout changes daily at 05:15. The daemon's
Windows folder, `/etc`, the repositories and the home are only read.

A database is copied only by SQLite's one-step online backup into `/var/lib/wsl-backup/stage` (Linux disk), checked
with `quick_check`, then compressed (a big one by parallel workers, into one gzip file `gunzip` reads as usual): never
a raw copy of a live `.db`, `-wal` or `-shm`. A copy the Linux disk cannot hold (the database, its WAL and 8 GB to
spare) is refused, and that is a failure at once. Symlinks are stored as
symlinks, never followed. `~/.claude.json` and the other files rewritten whole must parse, else one retry, else the
last good copy is packed (twice in a row is a failure).

**Git data (K).** `groups.K.roots` lists the parent directories whose immediate children are ordinary clones
(a real `.git` directory). One archive per clone contains its common Git store with refs, reflogs, objects,
stashes, staging indexes and linked worktree metadata. Registered checkouts, including ones outside those parents,
add only Git-reported changes: working bytes for unstaged changes and non-ignored untracked files, plus a list
of removals. Staged bytes are already in Git. Excludes cover dependencies, builds, caches, `tmp` and `oc-scratch`;
`exclude` matches a name anywhere or a slash-containing pattern relative to the checkout, and
`exclude_worktree_roots` skips registered checkouts below named paths. `allow_ignored` defaults to `{}`; to add an
ignored file, map its absolute checkout path to a list of exact relative file names. It does not override excludes.
The three named companion settings remain in I. Git is read without optional locks, clean filters or fetching.
K stages objects first on the Linux disk, checks refs and worktree registrations as a set, and checks object
connectivity before publishing. An index refresh does not invalidate a stable copy. Each checkout's overlay uses
its saved index. K retries a missed repository after the others rather than holding up their copies. It does not
heal missing objects from a remote. A clone that disappears still trips the missing-source alarm.

**The whole nexus-data repository** also gets its own daily Library recovery copy, including `memory/` (rulings,
claims, `horizon.md`, `desk-modes.yaml`) and all program records/artifacts. `library_repository.source` selects only
that repository (`/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data`, which after S10.5 is the read-only E: clone
fast-forwarded from `~/nexus-data` at the end of every export run — about a minute behind, or the sweep's length at
03:00 Eastern, watched by `nexus:view` so a blocked fast-forward never silently stalls backups; both group K and the
Library capsule keep reading that E: clone as before, and its `commit.gpgsign=true` / `gpg.program=/bin/false` fence
does not affect group K capture or offline `git fsck --full`); no other K repository enters the Library. The shared Git
capture saves every ref, object, reflog, index and working change, including ignored/untracked files for this item. It
repacks only the private staged Git store, then compresses it; it never repacks or changes the source. The receipt and
recovery manifest record the capture window and whether source metadata/working-file stamps changed during it. A
changing source is reported, not described as an atomic current checkout; later edits need the next copy.

## Where it goes

`E:\WSL-Backup\snapshots\YYYYMMDDTHHMMZ-15m|daily\`: one folder per run, each a restore point with its base: `A.tar.gz`,
`B.sqlite3.gz`, `C.tar.gz` (or `C-0…7.tar.gz` in a base) with `C-manifest.json.gz`, `D.sqlite3.gz` when it changed,
and `receipt.json` (bytes, files, seconds and the checksum of every file, anything skipped and why). A 6-hour run
writes `YYYYMMDDTHHMMZ-6h-usage\E.sqlite3.gz` and `…-6h-host\F.sqlite3.gz`, each with its receipt.
G writes `…-1h-nodes\G.json.gz`, J `…-daily-claude\J.tar.gz` (a daily base whose J is unchanged names that folder),
and K `…-daily-git\K-‹number›.tar.gz` (the receipt lists each original repo and its archive). H, I and L sit in the
daily base. `receipts\` holds `last-run.json`, `last-success.json`, `last-failure.json`,
`runs.jsonl` (rotated at 512 KB), the Library's `library-last-run.json` (and `-success`, `-failure`), the verify's
`verify-last-run.json` (and `-success`, `-failure`; `verify-one-…` for one snapshot) and, while an alarm is latched,
`ALARM.json`. Thinning keeps 8 fifteen-minute runs, 12 hourly, 8 six-hourly, 14 daily, 8 weekly
and 12 monthly, plus any snapshot a kept one depends on; E keeps its newest 4 and the first of each of 7 days, F the
same plus the first of each of 4 weeks, G its newest 24 and the first of each of 14 days and 8 weeks, J its
newest 2, M its newest 1, and K the first copy of each of 14 days and 4 weeks, plus the newest if different. A partial K copy
keeps every successful archive and holds each missed repository's last good snapshot outside that schedule if
needed (`oc.sh backup prune --dry-run` shows why).

**Second disk for K (off by default).** This is the one place this script would copy outside E:, and by
Dan's line a copy outside E: is outside this system. A separation is proposed in [ap:JZ9UYE] (Question 4);
the option stays off until Dan decides. To protect against loss of E:, set `groups.K.second_root` in
`config/backup.json` from `null` to `"/mnt/d/WSL-Git-Backup"` and run `oc.sh backup init` once. The next daily
run copies K's archives there with the same checksums and independent dated retention. It is outside
SyncBack's `D:\Backup` mirror. **Backblaze watches D:** and may upload the copies, including private code.
Ordinary K snapshots do not enter the Manager Library. Only the separate nexus-data item below reaches it.
With the setting left at `null`, the other K repositories stay on E: and cannot survive loss of E:.

## The Library copy (daily, best-effort credential scrub)

`oc.sh backup library` runs in its own unit (`wsl-backup-library.service`, started by `wsl-backup-daily.service`'s
`OnSuccess=wsl-backup-library.service`, `TimeoutStartSec=10800`) under the same single-flight lock, and builds from
the newest good local snapshots into **`E:\__daniel347x\__Files\ManagerLibrary\system-backup\`** (marker
`oc-backup:library`): `daily\YYYYMMDDTHHMMZ-library\` (A whole, B, C the files changed since the Library's newest C
copy, G, H's settings, I), `exports\…-exports\` (each new pre-delete export once, never rotated: the only copies of
deleted subtrees), and on the first run of each week (from Sunday) `weekly\…-weekly-transcripts\` (every transcript
and run folder) and `weekly\…-weekly-host\` (the host database). Rotation: the first set of each of the newest 14
days and of every month, 4 of each weekly item; deletes only through the guard, and a delete SyncBack refuses is
retried next run. Each folder is built in `E:\WSL-Backup\.staging-library\`, checked, then moved in by one rename under
a new name: never an overwrite, never between 08:45 and 09:15 (checked at the start and before each move). A refusal
there is recorded, not a failure; the hourly unit catches up after 09:15 when today's set is missing.
The separate `memory\…-daily-memory\` folder carries M from the newest good daily local copy and keeps three good
copies, with no monthly copies. It uses the same lock, staging, credential check, guarded delete and SyncBack window.
`nexus-data\…-daily-nexus\K-0.tar.gz` is the separate whole-repository recovery capsule, with its receipt: daily only
after the 05:15 base, newest **three good copies** (`library_repository.newest`), no monthly copies. It is captured
live under the same Library lock and checked with offline `git fsck`; Git bytes are preserved intact, not
credential-masked. Hourly catch-up notices either missing separate item even if the ordinary daily set landed.
`--dry-run` builds and checks everything and moves nothing; `--weekly` / `--no-weekly` override the day.

**Credentials (`library_credentials` in `config/backup.json`, the one switch; `none` now).** With `none`: each group's
credential files are left out (`library.omit`: the Claude, Codex, gh, OpenCode service, dictation, phone and annual
logins, `~/.ssh`, `~/.databucket`, `~/.amr`, `broker_token`, the tunnel credential); OpenCode's `credential`,
`account`, `control_account` and `account_state` tables are emptied (schema kept) on a staged copy with
`secure_delete`, then `VACUUM INTO` a fresh file; every known secret value (gathered into memory only, never written)
is masked wherever else it appears (a run folder's `mcp.json` header, a transcript that printed one); then every byte
of every file is searched for each value (the host database's too, through SQLite and byte by byte). **The scrub is best
effort:** a value it still finds, or a scrub that cannot run, is noted in the set's receipt and the copy goes in anyway;
it never fails a run, turns `status` red or shows the App's box. With `clear` the same items go in as they are.


## Verify (weekly): the copies read back

`oc.sh backup verify` (Sunday 05:45, `wsl-backup-weekly.timer`; by hand any time, about 7 minutes) checks every
packed file's checksum in every local snapshot and Library set, and that every C delta finds its base. Then it
proves each group's newest copy reads back: ordinary tars streamed (every file read through, every
`.json` and transcript line parsed, counts and sizes against the receipt and C's manifest); each database unpacked
into `/var/lib/wsl-backup/stage` (room checked; a refusal is a failure), `quick_check`ed, then removed through the
guard; G parsed; and the newest archive of each K repository, including any held copy, unpacked one at a time for
offline `git fsck --full`. K's working files are checked as bytes, not parsed. A named snapshot checks only the
archives present on that date. If the second disk is enabled, its retained checksums are checked too.
The Library's newest daily set, daily memory index, nexus-data Git capsule, weekly transcripts and host copy and every export get the same (a
secret in a copy is never a finding). `verify SNAPSHOT` checks every group of one snapshot. It holds the lock, so
thinning never removes what it reads. A bad check fails at once; a file another program holds open is skipped once
and fails the second time. Receipt: `receipts\verify-last-run.json`; `status` shows the last verify and turns red when
it failed or none has passed for 8 days.

## Schedules and alarms

System units, not user units: `wsl-backup-15m.timer` (every 15 minutes), `wsl-backup-1h.timer` (:05, G, and the
Library catch-up), `wsl-backup-6h.timer`, `wsl-backup-daily.timer` (05:15, the daily base and K; its service triggers
`wsl-backup-library.service` via `OnSuccess=wsl-backup-library.service`), `wsl-backup-library.service` (no timer of its
own; runs `oc.sh backup library` with `TimeoutStartSec=10800`), and `wsl-backup-weekly.timer` (Sunday 05:45, `verify`),
in `/etc/systemd/system`, running as `daniel347x` at idle I/O priority. No Library item moves to the weekly unit.
`journalctl -u 'wsl-backup-*'` shows one line per run. A run exits 1 when it failed and 3 when an alarm is latched;
systemd marks both failed. One lock: a 15-minute run that lands while an hourly, 6-hour, daily, Library or verify run
works is an expected, recorded skip (it fails only past that holder's limit, `busy_fail_minutes`), and while such a
run is marked in `receipts\current-run.json` neither `status` nor the watchdog counts the 15-minute copies as stale.
The hourly, 6-hour, daily, Library and verify runs first wait up to 15 minutes for the lock
(`daily_lock_wait_seconds`), then skip the same way. A skipped verify exits 0 and is not tried again until the next
Sunday: `status` shows it as *last attempt … skipped* and turns red only once no verify has passed for 8 days.
Each unit's `TimeoutStartSec` bounds its whole run (10 minutes for the 15-minute run, 1 hour for the hourly and daily
runs, 90 minutes for the 6-hour run and verify, and 3 hours — `TimeoutStartSec=10800`, matching
`busy_fail_minutes.library` of 180 minutes — for `wsl-backup-library.service`). systemd stops a run past it
(*timeout*), and a Library set it was writing is left without its `receipt.json`.
`status` reads each `wsl-backup-*` service's last `Result`, start, duration and `MemoryPeak` beside the receipts,
including `wsl-backup-library.service`. A failed or timed-out unit turns it red that day, until receipts show a newer
good run of that tier (a newer good Library receipt for `wsl-backup-library.service`); a manual run can clear the older
failure without `systemctl reset-failed`. An earlier daily base does not clear a failed `wsl-backup-library.service`
(or a combined daily failure). Missing `MemoryPeak` is unknown, not a failure.
The census owns the 45-minute daily-run, 500 GB snapshot-set and 1 TiB free-disk lines.

- **Shrink alarm:** a tree with over 30 % fewer files, a database over 30 % smaller, or a required source missing
  latches `ALARM.json` and stops all thinning. Check the sources, then `oc.sh backup ack`.
- **Git backup:** a repository missed once is a warning in `oc.sh backup status`, not an alert. The same repository
  missing on two consecutive K runs turns status red until it gets a good copy. The warning or error names its
  last good snapshot, if there is one. Other repositories still get their new copies.
- **Library:** `status` turns red when its daily set, memory index or nexus-data copy is missing or over 26 hours old, a weekly item is over 8 days
  old, or the last Library run failed.
- **Watchdog:** the Windows task `wsl-backup-watchdog` (`scripts/windows/wsl_backup_watchdog.ps1`) checks hourly and
  shows a Windows notification when the newest good run is over 45 minutes old, an alarm is latched, or WSL is down.
  `-Status` shows the task and its last check; `-Test` shows one notification.
- **The Manager App** shows an amber *WSL backup needs attention* box (desktop and `/m`) once `status` has been red,
  or History's capture failed or stale, for five minutes without a break; never from one failed read
  (`transcription-pane/README.md` § *The backup box*).

## Restore

Into a new side folder (every group, A–M):

```bash
bash …/oc.sh backup restore B --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-b   # unpacks and quick_checks
bash …/oc.sh backup restore C --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-c   # base + changes, torn lines dropped
```

G comes back as the daemon's snapshot file (`restore G --from …-1h-nodes`), J from its `…-daily-claude` folder.
A Library set unpacks the same way by hand (`tar -xzf`, `gunzip`); its logins must be signed in again (plan §6.3).
Group I's `windows-startup/` holds the five AutoHotkey `.lnk` files in both copies. After reinstalling AutoHotkey v1
and restoring the scripts to `E:\__daniel347x\__Workspaces\AHK\`, copy those links to `shell:startup` on Windows.

**Git recovery (K).** Give the `…-daily-git` name from `status --json` or `snapshots/`:

```bash
bash …/oc.sh backup restore K --from 20261124T1015Z-daily-git --repo my-repo --to /mnt/c/tmp/recover-repo
```

For the Library's nexus-data copy, check `K-0.tar.gz` against its `receipt.json` checksum and unpack it into a new
empty side folder (`tar -xzf K-0.tar.gz -C NEW_FOLDER`). Run `git --git-dir=NEW_FOLDER/git fsck --full`. It has the
same `git/`, `index.json` and `changes/` format described below: reconstruct from the saved index, then apply the
working overlays and listed removals. No remote or original checkout is needed.

Use the original absolute path if the name is ambiguous; omit `--repo` for every archive present on that date.
If a repository was missed, select its last good snapshot from `oc.sh backup status` instead.
Each numbered side folder contains `git/` (the saved store), `index.json` (original checkout paths, relative Git admin
directories, overlays and removals), and `changes/` for working overlays. From the side folder, inspect
`git --git-dir="$PWD/git" branch` or `git --git-dir="$PWD/git" stash list`. To reconstruct working files, make an
empty side checkout and run `git --git-dir="$PWD/git" --work-tree=/absolute/side/checkout checkout-index --all`.
For a linked checkout, use `git/<admin>` from the manifest instead of `git`. Remove only the listed `removed`
paths from that side checkout and copy its listed overlay over the recovered index files. Keep the saved Git store
for reflogs and staging state; its worktree pointers are the original paths, not registered side checkouts.
Do not run worktree repair against those pointers. For loss of E: with the second disk enabled, use a companion
checkout on a surviving disk, set the same `second_root`, get the date from that disk's `snapshots/`, and add
`--second-disk` to the restore command. No E: snapshot is needed.

**A database back in place** (B, D, E, F): `restore B --from SNAPSHOT --in-place`. It refuses while the owner runs
(any process holding the file or its `-wal`/`-shm` open, or B's OpenCode on 4096, D's App on 9911, History's lock or
capture timer, E's three usage timers) and names what to stop; it never stops anything. The copy is checked in
staging, the current database and its `-wal`/`-shm` are moved aside as `….before-restore-STAMP` (never deleted,
never onto an existing name), and the checked copy goes in with no old `-wal`/`-shm` beside it. Whenever
`host.sqlite3` (F) is restored, delete any `rows.sqlite3` and its `-wal`/`-shm` beside it before the host starts:
the host makes the rows file again from the store, and one left from before the restore can show rows the store no
longer holds. After closed-stream delta and obsolete-legacy collection, retained event skeletons and local revisions
in restored `host.sqlite3` plus covering group C raw files rebuild the same rows; missing or short raw files report
explicit incomplete or unavailable status rather than empty completion. Then start the owner again. Trees (A, C, the rest) go to a side folder: copy back what you need by
plan §6.1 (transcripts: only missing or shorter files; logins: keep mode 600, which the tar records, not `/mnt/e`).

## Install (once per machine)

```bash
bash …/oc.sh backup init               # marked destinations and /var/lib/wsl-backup (sudo)
bash …/oc.sh backup units --install    # enable the backup and History capture system units (sudo -n)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\__daniel347x\__Dan_Root\__repos\opencode-companion\scripts\windows\wsl_backup_watchdog.ps1' -Install
```

Run the WSL commands as the setup user, from the checkout the timers should use. `oc.sh backup units` lists the
timers without installing them. For the History timer alone, see [Session history](session-history.md#background-operation-and-activation).

The one narrow sudo rule (group I reads the tunnel credential and `90-daniel347x-nopasswd`, both root-only, with
`sudo -n /usr/bin/cat`) is `scripts/sudoers/91-wsl-backup`: `visudo -cf` a copy, `sudo install -m 0440 -o root -g root`
it as `/etc/sudoers.d/91-wsl-backup` (no dot in the name, or sudo ignores it), `sudo visudo -c`, `sudo -n -l`.

## The guards

The tool deletes only through `guarded_delete`: inside a root holding its marker (`.oc-backup-root.json`), the
resolved path directly in `snapshots\`, `.tmp\`, `.staging-library\`, the staging folder or the Library's `daily\`,
`weekly\` and `memory\`, and a name of its own pattern. Snapshot folders hold only the tool's own flat files; only disposable
Git workspaces under the marked Linux stage are removed as trees. The Library's `nexus-data\` capsule folders use
the same guarded delete and their own date pattern. It never deletes symlinks, a root, `/`, the
home, a drive or Library exports. Nothing it reads from a source is written.
