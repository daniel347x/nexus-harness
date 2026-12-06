# The sentinel tripwire

The third layer against a runaway delete, beside the 15-minute backups ([backup](backup.md)) and the delete guard
([delete guard](delete-guard.md)), which cannot see a delete inside a script. A sentinel file sits in each folder whose
loss would hurt most. The moment one is deleted or moved away, every agent's tool processes are frozen, within
milliseconds on ext4 and about a quarter of a second on E:. Undoing it takes one command. It is **live in `halt`
mode** on both sides: WSL (18 sentinels) and E: (12).

Code: `scripts/oc_tripwire.py` (WSL), `scripts/windows/oc_tripwire_watch.ps1` (Windows), `scripts/oc_tripwire_drill.py`
(the drill), `scripts/test_oc_tripwire.py`. What a Manager does after a trip: [below](#after-a-trip).

## What runs where

| Side | What runs | File on the machine | Deployed from |
|---|---|---|---|
| WSL | `oc-tripwire.service` (system unit, root, `Restart=always`) runs `oc_tripwire.py watch` | `/etc/systemd/system/oc-tripwire.service` | `UNIT_TEMPLATE` in `oc_tripwire.py` |
| WSL | the watcher, and every root verb | `/usr/local/lib/oc-tripwire/commits/‹commit›/oc_tripwire.py`, one self-contained copy per installed commit; the unit's `ExecStart` and the config's `trip_script` name the current one, and `status` prints it (*Linux watcher source*) | `scripts/oc_tripwire.py` of the published `origin/main` snapshot `oc.sh` runs, copied by `install`; it deletes the older unversioned `/usr/local/lib/oc-tripwire/oc_tripwire.py` and leaves earlier commits' copies in place |
| WSL | the one config: mode, both folder lists, the E: settings | `/etc/oc-tripwire/sentinels.toml` | `CONFIG_TEMPLATE` + `WINDOWS_BLOCK`, with `PROPOSED_FOLDERS` and `PROPOSED_WINDOWS_FOLDERS` filled by `proposed`; written once, then only `mode` and `install` change it (`install` also sets `trip_script` to its commit's copy) |
| WSL | state, made at run time | `/var/lib/oc-tripwire/`: `armed.json`, `state.json` (from the first halt on), `tripwire.log` (one line per event, rotated at 256 KiB), `incidents/`, `trips/` (the inbox), `watch.lock` | |
| Windows | the logon task `oc-tripwire-e` (per user, at sign-in, `conhost --headless`, restarts on failure) runs the script's `-Run` | Task Scheduler `\oc-tripwire-e` | the script's own `-Install`, run by `install` |
| Windows | the watcher | `C:\ProgramData\oc-tripwire\oc_tripwire_watch.ps1` | `scripts/windows/oc_tripwire_watch.ps1`, copied by `install` |
| Windows | its config: mode, the E: folders, the exact `wsl.exe` trip command | `C:\ProgramData\oc-tripwire\config.json` | `windows_config()` from the TOML, rewritten by `install` and by `mode` |
| Windows | its state and log | `state.json` (what `status` reads), `watch.log` (rotated at 256 KiB) | |

The sentinel's text is `SENTINEL_TEXT`; `place` writes it read-only (0444). Nothing on the halt path depends on `$HOME`:
the OpenCode password is read once when the watcher arms. `oc.sh tripwire` runs on the launcher's standard-library path,
so it works with the venvs or `~/.config` gone.

## The sentinels

- **ext4, `OC-SENTINEL-DO-NOT-DELETE`** (`folders`): the home, `.ssh`, `.config` (and its `opencode`,
  `opencode-companion`, `systemd`), `.local` (and its `bin`, `share`, `share/opencode`, `state`,
  `state/opencode-companion`, `state/opencode-companion/engine`), `.claude`, `.claude/projects`, `.claude-third`,
  `.claude-work` and `.opencode`.
- **E:, `+OC-SENTINEL-DO-NOT-DELETE`** (`windows_folders`): `E:\__daniel347x`, `\__Dan_Root`, `\__Dan_Root\__repos`,
  `\__Files`, `\__Files\ManagerLibrary`, `\__Files\ManagerLibrary\engine`, `E:\WSL-Backup`, and the `.git\` of
  `opencode-companion`, `workflowy-nexus-mcp-tools`, `manager-sessions`, `samplemealplan` and `quick-worker`. The `+`
  sorts first on NTFS, so an `rm -rf` reaches it first. In `.git\` it shows in no `git status` and no `git clean`
  removes it.
- **A parent's sentinel never covers a subfolder's deletion** (both watchers watch one folder, names only), so each
  folder the engine adds has its own: its store's (`~/.local/state/opencode-companion/engine`) and its Library
  folder (`‹Library›\engine`, each program's diary and shape).
- Checked against every recursive delete in the agents' recorded shell calls: no ordinary past cleanup would have
  removed one; the only one that would is the 11-23 command itself.
- **Changing the list:** edit the TOML as root (the WSL watcher reloads at once), run `oc.sh tripwire mode ‹current
  mode›` to rewrite the Windows `config.json`, then `oc.sh tripwire place`. Make the same change to `PROPOSED_FOLDERS`
  or `PROPOSED_WINDOWS_FOLDERS` so a fresh install reproduces it, by placeholder where one fits: `{home}` the user's
  home, `{library}` the Manager Library as `library_dir` in `config/session-history.json` names it (the live TOML
  stays absolute). **Retiring a sentinel:** `mode off` first.

## Commands

```
oc.sh tripwire status                   both sides: each sentinel present and watched, the mode, any halt; exit 0 only if all is well
oc.sh tripwire mode off|observe|halt    the off switch is `mode off`, for both sides (each watcher reloads at once)
oc.sh tripwire resume                   after a halt: continue what it froze (refused, exit 3, while a named deleter lives)
oc.sh tripwire resume --kill-culprits   SIGKILL each named deleter's tool tree first, then continue the rest
oc.sh tripwire resume --force           continue everything, culprit included (you judged it harmless)
oc.sh tripwire place                    put back every missing sentinel whose folder exists, on both sides
oc.sh tripwire trip --reason-file F       a hand trip: the panic button (also the Windows watcher's door: --path, --source)
oc.sh tripwire drill [--popup]          the drill on test sentinels and a dummy process tree; nothing real is touched
oc.sh tripwire install [--mode M]       install or refresh both sides (default mode halt); --dest DIR writes the WSL files under DIR only
```

`mode`, `resume`, `trip` and `install` re-run themselves under `sudo -n`; `status`, `place` and `drill` need no root.
A missing config prints *not installed* and exits 2. `resume` with no halt standing just runs `place`.

## What fires on an event, and every check it runs

### WSL: `oc_tripwire.py watch` (`Watcher.run`, `Watcher.handle`, `Watcher.trip`)

- **One watcher:** it takes `watch.lock`; a second one exits.
- **Arming:** inotify (the kernel, no polling) on each ext4 folder (its entries deleted, moved out, created, moved in,
  and the folder itself deleted or moved) and on each sentinel; for a missing folder, on its nearest existing
  ancestor, so it re-arms when the folder returns; on the config's folder; on the trip inbox. It writes `armed.json`.
- **A halt that stands across a restart or reboot:** on start, it pauses the timers again.
- **Event classification**, one event at a time:
  - the sentinel's name deleted from its folder → trip, *deleted*; moved out → trip, *moved away*;
  - the watched folder itself deleted or moved → trip, *its folder deleted / moved away*;
  - a queue overflow → every ext4 sentinel is checked, and each missing one trips (*missing after an event overflow*);
  - a note in the trip inbox → trip with the note's path, zone and reason: *… (seen by the windows watcher)* when it
    names a source, else *tripped by hand: …* (a hand trip without `--path` has no zone: only the agent trees freeze);
  - the config file rewritten → reload (a mode switch, a new list); a config that fails to load is refused and the
    old mode kept; a drill watcher never loads a non-drill config;
  - a sentinel or folder coming back, a pending ancestor changing, a watch removed → re-arm only. The sentinel's own
    delete event never trips: its folder's event does;
  - anything else is ignored. A change to a sentinel's content or attributes is not watched.
- **The mode check:** every trip writes a `TRIP` line to the log. `off` stops there. `observe` records and alerts:
  no freeze, timers or interrupts. `halt` does everything below.
- **De-duplication:** while a halt stands, a further trip joins the same incident: it freezes whatever is new and
  adds itself to the record, with no second pop-up or message. In `observe`, trips within 120 s join the first.
- **The zone:** the tripped folder plus every configured folder above it (ext4 or E:). Culprit naming and the walker
  rule read it.
- **The freeze plan** (`plan_freeze`), from a fresh read of `/proc`:
  - **frozen:** every process beneath each top-level agent session, `claude` and `opencode serve`: the agents' tool
    executions, each shell before its children;
  - **frozen:** History's sweep (`oc_history.py sweep`, `oc.sh history`) beneath the Manager App, so no trim runs;
  - **frozen, outside every agent tree (the walker rule):** a process whose command line is a recursive delete (`rm -r`,
    `rmdir -p`, `find -delete` or `-exec rm`, `shred`, `rsync --delete`, `git clean`, or an interpreter running
    `rmtree`, `rimraf`, `rmSync`, `Remove-Item` or `rm -r`) that touches the zone (its cwd, a path argument in or
    above it, or an open file in it), root's included; and any non-root process holding an open directory in the zone;
    each with its children. Never PID 1, systemd, dbus, cron, sshd, cloudflared or the other system processes, and
    never a root process that is not deleting;
  - **exempt, so every agent can still be told and interrupted:** each session process itself; the Claude host, the
    payload proxy and the Manager App, with everything else beneath them; the Claude context MCP beneath a session;
  - **exempt, with its children frozen:** the `opencode-pty daemon` that hosts OpenCode's shells, so OpenCode can
    still end them;
  - **never:** the watcher and its own children.
- **The start-time check:** each signal goes to one exact PID, and only if `/proc` still shows the start time it was
  planned with. No signal is ever sent by name pattern.
- **The fixpoint:** SIGSTOP in plan order, then scan and plan again, up to six passes, until a pass finds nothing new
  (a shell can fork between scan and stop). With only its child stopped, a non-interactive shell runs its next command:
  that is why shells freeze first.
- **The record:** `incidents/ID.json` and `ID.md` (ID: the first event's UTC time) hold each sentinel that went (how
  and when), the zone, and every frozen process with its argv, cwd, uid and session id (`CC_CONTEXT_EXECUTION_ID`,
  `OPENCODE_SESSION_ID` from its environment), plus the event-to-frozen time. Then `state.json` says *halted*:
  `status`, `resume` and History read it.
- **The timers paused** (`pause_timers`): each active one of `wsl-backup-15m`, `-1h`, `-6h`, `-daily`, `-weekly`,
  `oc-history-capture`, `oc-archive-daily`, `oc-export`, `oc-mem-claims` (system) and `usage-db-backup`, `oc-strands`,
  `oc-base-warm` (user) is stopped; `oc-mem-claims` and `oc-base-warm` start agent work (a claim-writer seat, a turn in a
  Claude fork base), so a halt must not let them run. A service of
  the same name caught mid-run is frozen (`systemctl freeze`); so is the engine's keeper, `oc-engine` (a service with no timer: no
  pass runs, so no standing agent is woken or recovered, until `resume`). The engine check (`oc-engine-check.timer`) is
  not paused: it reads the keeper frozen by the halt and stays quiet, and tells the primary if the keeper is still frozen
  once the halt is lifted. That way no thinning rotates a good copy out and no timer starts new work. Exactly what was changed is recorded, so `resume` undoes only that. History's sweep also
  skips by itself while the halt stands.
- **Then, in the background (`aftermath`):**
  - **the culprit rules** (`name_culprits`), read from `/proc` while the frozen processes still exist. Ranked: a
    recursive delete touching the zone, then a recursive delete, then open directory handles in the zone, then a cwd
    in it. Each with its reasons, its session and the tool command above it; up to five;
  - **the interrupts** (`interrupt_turns`): every running Claude turn through the host socket's interrupt, run as the
    user (queued messages cancelled), and every busy OpenCode session through `POST /api/session/ID/interrupt`;
  - **the pop-up:** a topmost Windows message box, *SENTINEL TRIPWIRE · HALT* (a drill shows one only with `--popup`);
  - **the Manager message:** `oc.sh steer --manager --tripwire --asks --file incidents/ID.manager.md` as the user,
    labelled `Sentinel tripwire writes: … (from Sentinel tripwire, not Dan)`, straight to the current primary, up to
    8,000 characters. It names what went, what was frozen, interrupted and paused, the suspected culprit and its tool
    command, the record, `status`, `resume` and the off switch, and carries Dan's standing ruling [ap:9P73OJ] verbatim
    with the fork and forklift commands. A drill composes it, says it authorizes nothing, and sends none;
  - a failure in any of these is written into the record's `errors`; the freeze holds regardless.

### Windows: `oc_tripwire_watch.ps1 -Run` (the task `oc-tripwire-e`: `Watch-Loop`, `Arm-Watchers`, `Invoke-Trip`)

- **One watcher per config:** a named mutex; a second one exits.
- **Arming:** a FileSystemWatcher (names only, not subfolders) on each E: folder (its sentinel), on the folder's parent
  (the folder itself), on the nearest existing ancestor of a missing folder, and on its own config's folder. It writes
  `state.json` and logs `armed . N/M E: sentinels present and watched`.
- **Event classification:**
  - the sentinel *Deleted* → trip, *deleted or moved to another folder* (a move elsewhere, the Recycle Bin included,
    arrives as a delete); *Renamed* away → trip, *renamed to …*;
  - the folder *Deleted* or *Renamed* away, seen on its parent → trip, and re-arm;
  - a watcher *Error* (a buffer overflow) → every sentinel that was present is checked, each missing one trips
    (*missing after a watcher error*), and it re-arms;
  - `config.json` rewritten → reload and re-arm (a read that fails keeps the old config);
  - the sentinel or folder coming back, or a pending ancestor gaining an entry → re-arm;
  - anything else is ignored.
- **De-duplication:** one forward per sentinel or folder per 60 s, cleared when the sentinel is back.
- **The mode check:** `off` logs *TRIP ignored (mode off)*. `observe` and `halt` are forwarded, and the WSL side
  applies its mode.
- **Forwarding:** `wsl.exe -d Ubuntu -u root -e /usr/bin/python3 -I /usr/local/lib/oc-tripwire/commits/‹commit›/oc_tripwire.py
  --config /etc/oc-tripwire/sentinels.toml trip --path /mnt/e/… --reason … --source windows` (the config's
  `trip_command`, which `install` points at its commit's copy), waiting up to 30 s.
  Only arguments with spaces are quoted: `wsl.exe` does not read a quoted `-d` as an option.
- **WSL not reached** (no start, no answer in 30 s, a non-zero exit): a log line and its own pop-up, *SENTINEL TRIPWIRE
  . E: . WSL NOT REACHED*, saying nothing was frozen.
- **The heartbeat:** every five minutes, whatever events arrive, it rewrites `state.json` and re-arms any folder that
  came back.
  It never detects anything.

## Freeze first, then record, then interrupt

1. **Freeze** (inline, in the event's own pass): SIGSTOP to the fixpoint.
2. **Record** (inline): the incident and the halted state, then the timers.
3. **Name** (background): the culprit, from `/proc`.
4. **Interrupt** (background): every running turn. Claude Code then ends the interrupted turn's frozen command itself
   (SIGTERM; gone within about 7 s; the turn ends *aborted*, never hangs). That removes the evidence, which is why
   steps 2 and 3 come first.
5. **Tell:** the pop-up, then the Manager message.

Measured by the drill: move → frozen 12 to 15 ms on ext4; 200 to 265 ms from E:, from WSL or Windows alike.

## The E: path, end to end

A delete or move of an E: sentinel or its folder, made in WSL (`/mnt/e`) or in Windows (Explorer, the Recycle Bin, a
script) → the Windows watcher's FileSystemWatcher event → `Watch-Loop` classifies it → `Invoke-Trip` checks the mode
and runs the `wsl.exe` trip command as root → `oc_tripwire.py trip --source windows` (`trip_by_hand`) writes a note
into `/var/lib/oc-tripwire/trips/` → the WSL watcher's inotify on that inbox → the same `Watcher.trip` as above. Its
zone is the E: folder plus its configured E: ancestors, so a WSL process deleting or walking there is frozen and
named. A Windows process cannot be frozen: the agents freeze anyway, and no culprit, or only a cwd, is named.

## After a trip

**What Dan sees:** the topmost pop-up (what went, how many were frozen, the suspected culprit, the record) and, in the
Manager's conversation, the `Sentinel tripwire writes:` message. Agents stop mid-command; nothing is lost while frozen.

**What the Manager on duty does,** under Dan's standing ruling [ap:9P73OJ] (read it: the message quotes it):
1. Review very carefully. Fork a worker, or forklift a quick program if your own context is low, on Opus 5.5 at max
   thinking: the message gives both commands.
2. That worker is empowered to reconnoitre, restore deleted material from the backups, cross-check everything, and
   resume the frozen programs when it judges that reasonably safe, or to keep the halt until Dan returns. A drill
   authorizes none of this.
3. It reads `incidents/ID.json` (and `.md`, `.manager.md`), `oc.sh tripwire status` and this page. Its levers:
   - `oc.sh tripwire resume --kill-culprits`: kills each named deleter's tool tree, continues the rest, restarts
     exactly the timers it paused, puts the sentinels back on both sides, marks the state armed, and lists the
     interrupted Claude sessions;
   - `oc.sh tripwire resume` alone when no deleter is named (a false trip, Dan's own move): only a culprit that runs a
     recursive delete blocks it or is killed, never one named only by a handle or cwd. A moved folder must be back
     first: `resume` re-places a sentinel only where its folder exists;
   - `oc.sh backup status` and `oc.sh backup restore` ([backup](backup.md) § *Restore*);
   - `oc.sh tripwire mode off`.
4. **Each interrupted session needs a message to carry on** (`oc.sh steer … --sid ID`): `resume` lists the Claude
   ones, and the record's `interrupts` holds the OpenCode ones. An interrupted long command has to be rerun.

An `observe` trip froze nothing: the deleter may still be running, so check at once.

## First-time setup on a fresh machine

Needs WSL with systemd as PID 1, passwordless `sudo`, Windows PowerShell 5.1, and this repository at the path the
config's `repo` names (the trip message runs its `oc.sh steer`).

1. `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh tripwire install --mode halt`.
   Under `sudo -n` it writes the three WSL files, then runs `daemon-reload`, `enable --now` and `restart`. It copies
   the Windows script, writes `config.json`, and registers and starts `oc-tripwire-e` as the signed-in user, not as
   an administrator.
2. `oc.sh tripwire place`.
3. `oc.sh tripwire status`: it must end *All sentinels present and watched.*
4. `oc.sh tripwire drill` proves the whole path on test sentinels.

After a code change is pushed to `origin/main`, run `install` again: it refreshes `origin/main`, installs that commit's
copy, keeps the config (it sets the mode it is given, `halt` by default, points `trip_script` at the new copy, and
adds the E: block to a config that lacks it), restarts the service and re-registers the task
(`docs/architecture/opc-runtime-code.md`).

## Known limits

- **A Windows-side delete trips it,** Explorer and the Recycle Bin included. Moving or deleting a watched folder on
  purpose, a repository's `.git` included (moving or re-cloning one of the five), needs `mode off` first.
- **A halt ends each running turn's current command** (the interrupt, above); `resume` cannot bring it back.
- **The OpenCode side has not been seen live:** its freeze and interrupt are drilled against a fake server only.
- **The E: walker rule:** an E: trip's zone takes in its configured ancestors (`E:\__daniel347x` for most), so any
  WSL user process outside the agent trees holding a directory open anywhere under it is frozen too, until `resume`.
- **No E: cover from WSL alone:** drvfs (`/mnt/e`) raises no inotify events, so E: depends on the Windows task. That
  task runs only while Dan is signed in to Windows.
- **A trip forwarded while WSL is still starting may be missed:** the watcher acts on inbox notes that arrive after it
  arms. With WSL down no agent runs, so nothing needed freezing.
- **Freeze and interrupt both stay on** (Dan's ruling [ap:L40EUK]). `interrupt_turns = false` in the config would make
  a halt freeze-only, fully reversible, but a turn mid-generation could then start a new command.

## The drill and the tests

`oc.sh tripwire drill` runs the real watcher from this checkout against its own config. It uses test sentinels on
ext4 (`/tmp/opencode/sentinel-tripwire-drill/RUN`) and on E: (`__repos/oc-scratch/opencode-companion/sentinel-tripwire/
drill/RUN`), fake Claude host and OpenCode server, a dummy process tree, a timer dry run and no steer, and a real
Windows watcher on drill files under `C:\tmp\sentinel-tripwire\RUN`. It trips by moving a test sentinel aside: on
ext4, then on E: from WSL and from Windows. It checks the move → freeze time, who was frozen, exempted and named, the interrupts, both
messages, History's halt check, and every resume form. It writes `report.md` beside the run and deletes nothing.
`bash scripts/run_tests.sh scripts/test_oc_tripwire.py` runs the unit tests.
