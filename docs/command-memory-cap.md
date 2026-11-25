# Agent command memory cap

On the Engine Room WSL host, one cgroup budget covers the local command trees of
each OpenCode or host-managed Claude Code conversation, in the foreground and
background. It applies to every role. It does not cover work run on Windows, on
a remote host, or in a separately launched service.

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
message. The hosts stay outside the tools slice; their placement and warm
handoff do not change.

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

The installer starts and enables `engine-room-tools.slice` and
`oc-memory-cap-watch.service`, supplies the per-session slice defaults and
installs the user-run shell adapters. No new sudo rule is required.
OpenCode's next shell call uses the plugin after activation; a running shell
does not move. For an already running Claude host, the Manager runs
`bash "$C/scripts/oc.sh" claude_restart --warm`. It must say it kept the old
native processes, not that it relaunched them. A pre-existing Claude process
keeps its old environment even on another turn; the adapter is picked up at the
next fresh native launch or same-conversation resume. A freshly started host on
a new machine already uses the new launch code.

## Check and respond

- `oc.sh memory_cap --status` shows the watcher and actual shared and active
  session limits. In a new shell tool call try `cat /proc/$$/cgroup`: it should
  show an `oc-mem-….scope` under that conversation's tools slice. When two tool
  calls of the same conversation overlap, their last components differ, but
  their session slice is identical. An ordinary terminal is not a check of the
  agent path. Inspect `memory.events`, `memory.events.local` and
  `memory.oom.group` at the path under `/sys/fs/cgroup`.
- `journalctl -u oc-memory-cap-watch.service` shows the watcher. A confirmed
  kill produces one incident per affected command, with a time, command
  preview and session ID. When available it includes the program and socket.
  The watcher does not depend on the killed process. The affected tool output
  shows the kill when its output is still open. The notification goes to the
  inbox while it covers and otherwise directly to the current primary.
  The Manager may wait, tell Dan, talk to the Conductor, or resume and clean
  up if safe. Nothing is restarted automatically.
- A notice with no available recipient waits locally. A lost send reply is
  reconciled by its exact native message ID, not sent again blindly.
  `--status` distinguishes pending, admitted and unconfirmed dispatches.
  A scope-attachment failure is logged and the original command runs once.
- To see the actual route when the Manager is expecting a test, run
  `oc.sh memory_cap --test-notice /absolute/scratch/directory` (the directory
  must exist). This deliberately kills a bounded allocator under a **separate
  1 GiB limit**, never the real limit, and sends a clearly labelled test
  notice. Do not use an oversized workload to test the actual 80 GiB cap.

Design and deployment receipts: [ap:X67R0V]. The original failure and the
reason not to repeat its Git command: [ap:X0OI5D].
