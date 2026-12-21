# Agent command memory cap

On the Engine Room WSL host, one cgroup budget (`engine-room-tools.slice`) covers
the local command trees of each OpenCode or host-managed Claude Code conversation,
in the foreground and background. It applies to every role. It does not cover
work run on Windows, on a remote host, or in a separately launched service.

**Antigravity (Neon) is session-scoped, not per-command wrapped:** there is no
per-command Neon tool wrapper (cut by Dan `[ap:CDRNX9]`). Instead,
`scripts/claude_headless/antigravity.py` launches each Neon generation inside a
dedicated transient system scope (`oc-neon-<sid>-g<gen>.scope`,
`CollectMode=inactive-or-failed`) directly under static **`engine-room.slice`**
via `sudo -n /usr/bin/busctl --system StartTransientUnit`, with zero unscoped
fallback.

| Budget | Start reclaim and slow allocation | Hard memory limit | Separate swap limit |
|---|---:|---:|---:|
| Each conversation's commands | 64 GiB | 80 GiB | 8 GiB |
| All agent commands together | 160 GiB | 192 GiB | 24 GiB |

Crossing the soft threshold is not a failure and sends no message. At a hard
limit Linux tries to reclaim memory; if it cannot, it can kill an allocating
process in the affected group. It can pick a child or another command in that
group, not necessarily the shell that started it. At the shared limit, a
different agent's command may be the victim. This is not a session stop,
automatic retry, or new tool timeout. The conversation can still receive a
message. The hosts stay outside `engine-room-tools.slice`: the Claude host and
OpenCode server start in their own systemd units under `engine-room.slice`.
Only the proxy and Manager App retain `scripts/memory_cap_host.py`'s escape into
`/init.scope` (failing closed with `escape_failed` on any migration error).

## One-time installation

Use WSL 2 with systemd, the unified cgroup v2 memory controller, and the setup
user's existing `sudo -n` access (checklist [ap:MESGYS]). On a fresh WSL install
also set the system OOM policy from [ap:5BMTLI]. The cap itself does not need a
WSL restart, changes no `.wslconfig`, and does not edit that OOM policy.

```sh
C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
bash "$C/scripts/oc.sh" memory_cap --install
bash "$C/scripts/oc.sh" memory_cap --status
bash -lc "bash '$C/scripts/restart_oc_server.sh' --activate"
```

The installer validates the shim AST closure and `python3 -I` import, installs the
commit-addressed closure into `/usr/local/lib/oc-memory-cap/commits/<commit>/`
(`memory_cap_exec.py`, `engine/__init__.py`, `engine/identity.py`,
`config/command_memory_cap.json`, `manifest.json`) from a published snapshot,
atomically symlinks the configured `native_names` (`bash`, `zsh`, `sh`, `pwsh`,
`powershell`, `cmd`, `shell`) plus `memory_cap_exec.py`, installs and starts
`engine-room-tools.slice`, `engine-room-tools-.slice.d/50-session-memory.conf`,
`oc-memory-cap-watch.service`, and `journald-oc-oom.conf`, and verifies the live
installation via `--status`. No new sudo rule is required.
OpenCode's next shell call uses the plugin after activation; a running shell
does not move. For an already running Claude host, the Manager runs
`bash "$C/scripts/oc.sh" claude_restart --warm`. It must say it kept the old
native processes, not that it relaunched them. A pre-existing Claude process
keeps its old environment even on another turn; the adapter is picked up at the
next fresh native launch or same-conversation resume. A freshly started host on
a new machine already uses the new launch code.

## Check and respond

- `oc.sh memory_cap --status` checks that `oc-memory-cap-watch.service` is
  `active`, that the running watcher, installed shim, and published snapshot share
  the same 40-hex commit, that every installed closure file and
  `journald-oc-oom.conf` match by SHA-256 and import cleanly under `python3 -I`,
  and that the live shared and active session cgroup budgets match config
  (printing `not known` with the exact reason and exiting non-zero on any failure).
  In a new shell tool call try `cat /proc/$$/cgroup`: it should
  show an `oc-mem-….scope` under that conversation's tools slice. When two tool
  calls of the same conversation overlap, their last components differ, but
  their session slice is identical. An ordinary terminal is not a check of the
  agent path. Inspect `memory.events`, `memory.events.local` and
  `memory.oom.group` at the path under `/sys/fs/cgroup`.
- `journalctl -u oc-memory-cap-watch.service` shows the `Type=notify` watcher.
  On startup it sends `READY=1`, replays every journald-retained boot over kernel
  and PID 1 OOM match sets, then tails live events. A confirmed kill commits one
  idempotent act-2 `Mail.send` notice (`kind='notice'`, `delivery='steer'`,
  `wake='now'`, `key='memory-cap:<scope>'`) directly to **`role:primary`** as
  attested `job:oc-memory-cap-watch`, with the time, command preview, session ID,
  and (when `Room.session(..., live=False)` returns them) program and socket.
  Any `Mail.send` or journal read failure propagates loudly (non-zero exit).
  The watcher does not depend on the killed process. The affected tool output
  shows the kill when its output is still open. The Manager may wait, tell Dan,
  talk to the Conductor, or resume and clean up if safe. Nothing is restarted
  automatically.
- A scope-attachment failure is logged and the original command runs once.
- To see the actual route when the Manager is expecting a test, run
  `oc.sh memory_cap --test-notice /absolute/scratch/directory` (the directory
  must exist). This deliberately kills a bounded allocator under a **separate
  1 GiB limit** in a disposable namespace, runs `watch(once=True)` to commit its
  keyed `Mail.send` notice to `role:primary`, and verifies the committed row
  through `Room.message_by_key` and `Room.messages`. Do not use an oversized
  workload to test the actual 80 GiB cap.

Design and deployment receipts: [ap:X67R0V]. The original failure and the
reason not to repeat its Git command: [ap:X0OI5D].
