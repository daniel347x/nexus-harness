# The WSL backup

`oc.sh backup` (`scripts/oc_backup.py`, settings in `config/backup.json`) copies what we would hate to lose from the
WSL home into **`E:\WSL-Backup\`** (`/mnt/e/WSL-Backup`): every 15 minutes, outside the home, on another disk, not
uploaded anywhere. Once a day a small credential-free set also goes to the Manager Library (below), the one copy that
leaves the machine (SyncBack → `D:` at 09:00 → Backblaze). Why and what: Dan's backup plan [ap:UT4IK9]. Check it all
with one command:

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
files, and each named home checkout's HEAD, status, uncommitted diff and small untracked files (`git
--no-optional-locks`). **J** the Claude Code binaries, only when their version changes (a hard-linked copy is stored
once). The daemon's Windows folder, `/etc`, the repositories and the home are only read. Still to come: `verify`.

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
`runs.jsonl` (rotated at 512 KB), the Library's `library-last-run.json` (and `-success`, `-failure`) and, while an
alarm is latched, `ALARM.json`. Thinning keeps 8 fifteen-minute runs, 12 hourly, 8 six-hourly, 14 daily, 8 weekly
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
of every file is searched for each value, and the host database only goes in when every value read through SQLite
and every raw byte of it is clean. Any value found fails that item and nothing of it moves in. With `clear` the same
items go in as they are.


## Schedules and alarms

System units, not user units: `wsl-backup-15m.timer` (every 15 minutes), `wsl-backup-1h.timer` (:05, G, and the
Library catch-up), `wsl-backup-6h.timer` and `wsl-backup-daily.timer` (05:15, then the Library), in
`/etc/systemd/system`, running as `daniel347x` at idle I/O priority.
`journalctl -u 'wsl-backup-*'` shows one line per run. A run exits 1 when it failed and 3 when an alarm is latched;
systemd marks both failed. One lock: a 15-minute run that lands while a 6-hour or daily run works is an expected,
recorded skip (it fails only after 120 or 60 minutes), and while such a run is marked in `receipts\current-run.json`
neither `status` nor the watchdog counts the 15-minute copies as stale.

- **Shrink alarm:** a tree with over 30 % fewer files, a database over 30 % smaller, or a required source missing
  latches `ALARM.json` and stops all thinning. Check the sources, then `oc.sh backup ack`.
- **Library:** `status` turns red when the Library has no daily set within 26 hours, a weekly item is over 8 days
  old, or the last Library run failed.
- **Watchdog:** the Windows task `wsl-backup-watchdog` (`scripts/windows/wsl_backup_watchdog.ps1`) checks hourly and
  shows a Windows notification when the newest good run is over 45 minutes old, an alarm is latched, or WSL is down.
  `-Status` shows the task and its last check; `-Test` shows one notification.

## Restore

Always into a new side folder; never in place:

```bash
bash …/oc.sh backup restore B --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-b   # unpacks and quick_checks
bash …/oc.sh backup restore C --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-c   # base + changes, torn lines dropped
```

G comes back as the daemon's snapshot file (`restore G --from …-1h-nodes`), J from its `…-daily-claude` folder.
A Library set unpacks the same way by hand (`tar -xzf`, `gunzip`); its logins must be signed in again (plan §6.3).
Putting a database back: stop its program first, move the live file aside (never delete it), copy the restored file
in without any old `-wal`/`-shm` (plan §4.2, §6).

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
