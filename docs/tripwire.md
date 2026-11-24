# The sentinel tripwire

The third layer against a runaway delete, beside the 15-minute backups ([backup](backup.md)) and the delete guard.
A sentinel file, `OC-SENTINEL-DO-NOT-DELETE`, sits in each key folder of the WSL home. The moment one is deleted
or moved away, the kernel tells the watcher (inotify, no polling), and in `halt` mode every agent is stopped within
milliseconds. Undoing it takes one command. Code: `scripts/oc_tripwire.py`. Drill: `scripts/oc_tripwire_drill.py`.
Design and evidence: the job [ap:NOCO7C].

## Commands

```
oc.sh tripwire status                  each sentinel present and watched, the mode, any halt in force
oc.sh tripwire mode off|observe|halt   the off switch is `mode off` (the watcher reloads at once)
oc.sh tripwire resume --kill-culprits  after a halt: kill the named culprit's tool tree, continue the rest
oc.sh tripwire place                   put back any missing sentinel (its folder must exist)
oc.sh tripwire trip --reason "…"       a hand trip: the panic button
oc.sh tripwire drill [--popup]         the drill on test sentinels and a dummy tree; nothing real is touched
```

Root verbs re-run themselves under `sudo -n`. The installed copy lives in `/usr/local/lib/oc-tripwire/`, its config
in `/etc/oc-tripwire/sentinels.toml` (the folder list, the mode, the exemptions), and its state, log and incident
records in `/var/lib/oc-tripwire/`. The service is `oc-tripwire.service`. Nothing on the halt path depends on
`$HOME`.

## What a halt does

1. **Freeze.** It sends SIGSTOP to every process beneath each agent session (`claude`, `opencode serve`), the
   shell before its children. A stopped child alone lets its non-interactive shell run its next command; a live
   check showed that. It also freezes History's sweep under the Manager App, and anything outside the agent trees
   that is deleting in, or walking, the tripped folder. Exempt: the Claude host, each `claude` process, the
   OpenCode server, the payload proxy, the Manager App, the context MCP, systemd and the watcher. Every signal goes
   to an exact PID, read from `/proc` and checked by its start time. No signal is ever sent by name pattern.
2. **Record.** It writes the incident (`/var/lib/oc-tripwire/incidents/ID.json` and `.md`) and the halted state. It
   names the suspected culprit from `/proc`: a recursive delete in its argv, open directory handles or a cwd in the
   folder, and its session id from its environment. This happens before the interrupts, because those remove the
   evidence.
3. **Pause.** It stops the timers that could rotate a good copy out or start new work: the `wsl-backup-*` set,
   `oc-history-capture`, `oc-archive-daily`, `usage-db-backup` and `oc-strands`. A run already under way is
   frozen (`systemctl freeze`). History's sweep skips while the halt stands, and a reboot keeps the timers paused.
4. **Interrupt.** It interrupts every running turn through each host's own control: the Claude host's interrupt,
   run as the user, and OpenCode's `POST /api/session/ID/interrupt`. Claude Code then ends the turn's frozen
   command itself (SIGTERM, then gone within about 7 s). So **a halt ends each running turn's current command**:
   `resume` brings back the sessions, the timers and every other frozen process, but an interrupted long command
   has to be rerun. The OpenCode side has not been seen live, because OpenCode seats are held.
5. **Tell.** It shows a topmost Windows pop-up, and messages the Manager on duty with `Sentinel tripwire writes:`.
   The message carries Dan's standing ruling [ap:9P73OJ]: fork or forklift an Opus 5.5 max worker that may recon,
   restore from the backups, and resume or keep the halt.

`observe` does steps 2 and 5 only. `off` logs one line.

## The sentinels, and what they do not cover

The live list is in the config: the home, `.ssh`, `.config` (and its `opencode`, `opencode-companion` and
`systemd`), `.local` (and its `bin`, `share`, `share/opencode`, `state` and `state/opencode-companion`),
`.claude`, `.claude/projects`, `.claude-third`, `.claude-work` and `.opencode`. No ordinary historic delete would
have removed one of them; the only historic delete that would have is the 11-23 command itself.

**E: is covered by the Windows watcher** (`scripts/windows/oc_tripwire_watch.ps1`, the logon task `oc-tripwire-e`, deployed by `install` to `C:\ProgramData\oc-tripwire\`; the folders are `windows_folders` in the config, each with `+OC-SENTINEL-DO-NOT-DELETE`, in a repository's `.git`). It trips the WSL halt through `oc_tripwire.py trip`, from a delete or move made in WSL **or in Windows**: Explorer, and a send to the Recycle Bin, trip it too.

To retire a sentinel, set `mode off` first, then move it.
