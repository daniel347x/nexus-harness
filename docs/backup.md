# The WSL backup

`oc.sh backup` (`scripts/oc_backup.py`, settings in `config/backup.json`) backs up WSL home data every 15 minutes,
plus selected Windows files at the cadences below, into **`E:\WSL-Backup\`** (`/mnt/e/WSL-Backup`), on another disk
outside the home, never uploaded. The separate daily set goes to the Manager Library (SyncBack → `D:` at 09:00 →
Backblaze); Backblaze's direct coverage of C: is separate from this job. Why and what: the backup plan [ap:UT4IK9].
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
hard-linked copy is stored once). The daemon's Windows folder, `/etc`, the repositories and the home are only read.

A database is copied only by SQLite's one-step online backup into `/var/lib/wsl-backup/stage` (Linux disk), checked
with `quick_check`, then compressed (a big one by parallel workers, into one gzip file `gunzip` reads as usual): never
a raw copy of a live `.db`, `-wal` or `-shm`. A copy the Linux disk cannot hold (the database, its WAL and 8 GB to
spare) is refused, and that is a failure at once. Symlinks are stored as
symlinks, never followed. `~/.claude.json` and the other files rewritten whole must parse, else one retry, else the
last good copy is packed (twice in a row is a failure).

## Where it goes

`E:\WSL-Backup\snapshots\YYYYMMDDTHHMMZ-15m|daily\`: one folder per run, each a restore point with its base: `A.tar.gz`,
`B.sqlite3.gz`, `C.tar.gz` (or `C-0…7.tar.gz` in a base) with `C-manifest.json.gz`, `D.sqlite3.gz` when it changed,
and `receipt.json` (bytes, files, seconds and the checksum of every file, anything skipped and why). A 6-hour run
writes `YYYYMMDDTHHMMZ-6h-usage\E.sqlite3.gz` and `…-6h-host\F.sqlite3.gz`, each with its receipt.
G writes `…-1h-nodes\G.json.gz`, J `…-daily-claude\J.tar.gz` (a daily base whose J is unchanged names that folder);
H and I sit in the daily base. `receipts\` holds `last-run.json`, `last-success.json`, `last-failure.json`,
`runs.jsonl` (rotated at 512 KB), the Library's `library-last-run.json` (and `-success`, `-failure`), the verify's
`verify-last-run.json` (and `-success`, `-failure`; `verify-one-…` for one snapshot) and, while an alarm is latched,
`ALARM.json`. Thinning keeps 8 fifteen-minute runs, 12 hourly, 8 six-hourly, 14 daily, 8 weekly
and 12 monthly, plus any snapshot a kept one depends on; E keeps its newest 4 and the first of each of 7 days, F the
same plus the first of each of 4 weeks, G its newest 24 and the first of each of 14 days and 8 weeks, J its newest 2
(`oc.sh backup prune --dry-run` shows why).

## The Library copy (daily, credential-free)

`oc.sh backup library` runs after the daily base under the same lock (`run --tier daily --library`), and builds from
the newest good local snapshots into **`E:\__daniel347x\__Files\ManagerLibrary\system-backup\`** (marker
`oc-backup:library`): `daily\YYYYMMDDTHHMMZ-library\` (A whole, B, C the files changed since the Library's newest C
copy, G, H's settings, I), `exports\…-exports\` (each new pre-delete export once, never rotated: the only copies of
deleted subtrees), and on the first run of each week (from Sunday) `weekly\…-weekly-transcripts\` (every transcript
and run folder) and `weekly\…-weekly-host\` (the host database). Rotation: the first set of each of the newest 14
days and of every month, 4 of each weekly item; deletes only through the guard, and a delete SyncBack refuses is
retried next run. Each folder is built in `E:\WSL-Backup\.staging-library\`, checked, then moved in by one rename under
a new name: never an overwrite, never between 08:45 and 09:15 (checked at the start and before each move). A refusal
there is recorded, not a failure; the hourly unit catches up after 09:15 when today's set is missing.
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
proves each group's newest copy reads back: the tars streamed, never unpacked to disk (every file read through, every
`.json` and transcript line parsed, counts and sizes against the receipt and C's manifest); each database unpacked
into `/var/lib/wsl-backup/stage` (room checked; a refusal is a failure), `quick_check`ed, then removed through the
guard; G parsed. The Library's newest daily set, weekly transcripts and host copy and every export get the same (a
secret in a copy is never a finding). `verify SNAPSHOT` checks every group of one snapshot. It holds the lock, so
thinning never removes what it reads. A bad check fails at once; a file another program holds open is skipped once
and fails the second time. Receipt: `receipts\verify-last-run.json`; `status` shows the last verify and turns red when
it failed or none has passed for 8 days.

## Schedules and alarms

System units, not user units: `wsl-backup-15m.timer` (every 15 minutes), `wsl-backup-1h.timer` (:05, G, and the
Library catch-up), `wsl-backup-6h.timer`, `wsl-backup-daily.timer` (05:15, then the Library) and
`wsl-backup-weekly.timer` (Sunday 05:45, `verify`), in `/etc/systemd/system`, running as `daniel347x` at idle I/O
priority.
`journalctl -u 'wsl-backup-*'` shows one line per run. A run exits 1 when it failed and 3 when an alarm is latched;
systemd marks both failed. One lock: a 15-minute run that lands while an hourly, 6-hour, daily, Library or verify run
works is an expected, recorded skip (it fails only past that holder's limit, `busy_fail_minutes`), and while such a
run is marked in `receipts\current-run.json` neither `status` nor the watchdog counts the 15-minute copies as stale.

- **Shrink alarm:** a tree with over 30 % fewer files, a database over 30 % smaller, or a required source missing
  latches `ALARM.json` and stops all thinning. Check the sources, then `oc.sh backup ack`.
- **Library:** `status` turns red when the Library has no daily set within 26 hours, a weekly item is over 8 days
  old, or the last Library run failed.
- **Watchdog:** the Windows task `wsl-backup-watchdog` (`scripts/windows/wsl_backup_watchdog.ps1`) checks hourly and
  shows a Windows notification when the newest good run is over 45 minutes old, an alarm is latched, or WSL is down.
  `-Status` shows the task and its last check; `-Test` shows one notification.
- **The Manager App** shows an amber *WSL backup needs attention* box (desktop and `/m`) once `status` has been red,
  or History's capture failed or stale, for five minutes without a break; never from one failed read
  (`transcription-pane/README.md` § *The backup box*).

## Restore

Into a new side folder (every group, A-J):

```bash
bash …/oc.sh backup restore B --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-b   # unpacks and quick_checks
bash …/oc.sh backup restore C --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-c   # base + changes, torn lines dropped
```

G comes back as the daemon's snapshot file (`restore G --from …-1h-nodes`), J from its `…-daily-claude` folder.
A Library set unpacks the same way by hand (`tar -xzf`, `gunzip`); its logins must be signed in again (plan §6.3).
Group I's `windows-startup/` holds the five AutoHotkey `.lnk` files in both copies. After reinstalling AutoHotkey v1
and restoring the scripts to `E:\__daniel347x\__Workspaces\AHK\`, copy those links to `shell:startup` on Windows.

**A database back in place** (B, D, E, F): `restore B --from SNAPSHOT --in-place`. It refuses while the owner runs
(any process holding the file or its `-wal`/`-shm` open, or B's OpenCode on 4096, D's App on 9911, History's lock or
capture timer, E's three usage timers) and names what to stop; it never stops anything. The copy is checked in
staging, the current database and its `-wal`/`-shm` are moved aside as `….before-restore-STAMP` (never deleted,
never onto an existing name), and the checked copy goes in with no old `-wal`/`-shm` beside it. Then start the
owner again. Trees (A, C, the rest) go to a side folder: copy back what you need by plan §6.1 (transcripts: only
missing or shorter files; logins: keep mode 600, which the tar records, not `/mnt/e`).

## Install (once per machine)

```bash
bash …/oc.sh backup init               # E:\WSL-Backup, the Library root, their markers; /var/lib/wsl-backup (sudo)
bash …/oc.sh backup units --install    # the system units (sudo); bare `units` shows them
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\__daniel347x\__Dan_Root\__repos\opencode-companion\scripts\windows\wsl_backup_watchdog.ps1' -Install
```

The one narrow sudo rule (group I reads the tunnel credential and `90-daniel347x-nopasswd`, both root-only, with
`sudo -n /usr/bin/cat`) is `scripts/sudoers/91-wsl-backup`: `visudo -cf` a copy, `sudo install -m 0440 -o root -g root`
it as `/etc/sudoers.d/91-wsl-backup` (no dot in the name, or sudo ignores it), `sudo visudo -c`, `sudo -n -l`.

## The guards

The tool deletes only through `guarded_delete`: inside a root holding its marker (`.oc-backup-root.json`), the
resolved path directly in `snapshots\`, `.tmp\`, `.staging-library\`, the staging folder or the Library's `daily\` and
`weekly\`, a name of its own pattern, and a folder of its own flat files only; never a symlink, a root, `/`, the home
or a drive, never the Library's other folders, never `exports\`. Nothing it reads is ever written.
