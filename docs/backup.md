# The WSL backup

`oc.sh backup` (`scripts/oc_backup.py`, settings in `config/backup.json`) copies what we would hate to lose from the
WSL home into **`E:\WSL-Backup\`** (`/mnt/e/WSL-Backup`): every 15 minutes, outside the home, on another disk, not
uploaded anywhere. Why and what: Dan's backup plan [ap:UT4IK9]. Check it with one command:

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
(`docs/session-history.md` § *Background operation*). Still to come (plan §7.11): the Windows items and the daily
copy into the Manager Library, and `verify`.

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
`receipts\` holds `last-run.json`, `last-success.json`, `last-failure.json`, `runs.jsonl` (rotated at 512 KB) and,
while an alarm is latched, `ALARM.json`. Thinning keeps 8 fifteen-minute runs, 12 hourly, 8 six-hourly, 14 daily,
8 weekly and 12 monthly, plus any snapshot a kept one depends on; E keeps its newest 4 and the first of each of 7
days, F the same plus the first of each of 4 weeks (`oc.sh backup prune --dry-run` shows why).

## Schedules and alarms

System units, not user units: `wsl-backup-15m.timer` (every 15 minutes), `wsl-backup-6h.timer` and
`wsl-backup-daily.timer` (05:15), in `/etc/systemd/system`, running as `daniel347x` at idle I/O priority.
`journalctl -u 'wsl-backup-*'` shows one line per run. A run exits 1 when it failed and 3 when an alarm is latched;
systemd marks both failed. One lock: a 15-minute run that lands while a 6-hour or daily run works is an expected,
recorded skip (it fails only after 120 or 60 minutes), and while such a run is marked in `receipts\current-run.json`
neither `status` nor the watchdog counts the 15-minute copies as stale.

- **Shrink alarm:** a tree with over 30 % fewer files, a database over 30 % smaller, or a required source missing
  latches `ALARM.json` and stops all thinning. Check the sources, then `oc.sh backup ack`.
- **Watchdog:** the Windows task `wsl-backup-watchdog` (`scripts/windows/wsl_backup_watchdog.ps1`) checks hourly and
  shows a Windows notification when the newest good run is over 45 minutes old, an alarm is latched, or WSL is down.
  `-Status` shows the task and its last check; `-Test` shows one notification.

## Restore

Always into a new side folder; never in place:

```bash
bash …/oc.sh backup restore B --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-b   # unpacks and quick_checks
bash …/oc.sh backup restore C --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-c   # base + changes, torn lines dropped
```

Putting a database back: stop its program first, move the live file aside (never delete it), copy the restored file
in without any old `-wal`/`-shm` (plan §4.2, §6).

## Install (once per machine)

```bash
bash …/oc.sh backup init               # E:\WSL-Backup and its marker; /var/lib/wsl-backup (sudo)
bash …/oc.sh backup units --install    # the system units (sudo); bare `units` shows them
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\__daniel347x\__Dan_Root\__repos\opencode-companion\scripts\windows\wsl_backup_watchdog.ps1' -Install
```

## The guards

The tool deletes only through `guarded_delete`: inside a root holding its marker (`.oc-backup-root.json`), the
resolved path directly in `snapshots\`, `.tmp\` or the staging folder, a name of its own pattern, and a folder of
its own flat files only; never a symlink, a root, `/`, the home or a drive. Nothing it reads is ever written.
