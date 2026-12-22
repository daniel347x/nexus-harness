# System vitals: `oc.sh vitals`

One JSON record a minute of the whole system's vital signs (the machine, the Claude host, OpenCode, the Workflowy
daemon, the processes and sessions), so "is it the machine?" is a lookup, not an investigation. It observes only:
no alarms, no actions, never a session list through the Claude host.

- **Writer:** the system timer `oc-vitals.timer` at :30 past every minute runs `oc.sh vitals --sample`
  (`oc-vitals.service`, a oneshot from published `origin/main`). Install: `oc.sh vitals --install` (as the user; validates
  `oc-vitals.timer` against `config/field_ownership.toml` via `oc_tripwire.check_timer_registry_for_enable`, calls `sudo -n`, safe to rerun); `--status` (exit 1 unless installed, enabled and a record under 3 minutes old);
  `--uninstall` (the log stays).
- **Log:** `~/.local/state/opencode-companion/vitals/YYYY-MM-DD.jsonl`, one file per UTC day; the first sample of a
  day gzips every closed day (`.jsonl.gz`) and deletes days older than 120. About 2.4 KB a record (3.4 MB a day
  raw, about 0.4 MB gzipped). `state.json` beside it holds the previous sample's counters (the delta basis).
  Backed up by WSL backup group A (`.local/state/opencode-companion`: every 15 minutes, daily, and the Library set).
- **Cost (measured):** about 0.17 s of WSL CPU a sample, launcher included (`sampler.cpu_ms`), 0.19 s by systemd's
  count with its own start, plus about 0.08 s of Windows CPU for `tasklist`: about 0.3% of one core in WSL, under
  0.5% with Windows. The first tick after `origin/main` moves pays once for the new published snapshot (its
  materialization and bytecode: up to about 0.5 s). Wall time is about 1.25 s, most of it the Workflowy read. A failed
  source writes null and its reason (`missing`); there are no per-probe timeouts — hung scheduled runs are bounded
  solely by `oc-vitals.service`'s systemd `TimeoutStartSec=`.

## Reading

    oc.sh vitals                  the last hour: min/p50/max summary, slow/failed minutes (with why), and last 5
    oc.sh vitals --all            every minute in the window (no nominal collapse)
    oc.sh vitals --since 6h       any window: 30m, 6h, 2d or an ISO time (naive = New York); --until likewise
    oc.sh vitals --slow           only slow minutes and failed sources, each with why
    oc.sh vitals --hourly         one line an hour: median/worst of the main figures (default window 24h)
    oc.sh vitals --json           the records as JSON lines (with --hourly, the hourly summaries)

A slow minute (`--slow`, a reading aid, never an alarm) has one of: host answer ≥ 1 s, host loop lag ≥ 1 s, host busy
≥ 50%, Workflowy read ≥ 5 s, daemon control ≥ 1 s, OpenCode answer ≥ 1 s, daemon CPU ≥ 90% of a core, machine CPU
≥ 80%, memory available < 5%, the sampler ≥ 5 s late, or a source that failed (not one that cannot exist yet).

## Record schema, version 1

Every field is always present. A null carries its reason in `missing` under its own path, or under its block's path
when the whole block failed (`"claude_host": "timeout (…)"`). Adding a field keeps version 1; renaming or removing a
field, or changing its unit, makes version 2, and the reader keeps reading both. "Interval" is the time between this
sample's /proc reads and the previous sample's (`interval_s`); a figure over the interval is null on the first sample
or after a gap of an hour or more.

| Field | Unit | Source |
|---|---|---|
| `v` | int | the schema version, 1 |
| `at`, `t` | UTC ISO second; epoch s | the sampler's first line of Python |
| `interval_s` | s | between this and the previous sample's /proc reads |
| **`cpu`** | | WSL's virtual machine only: Windows processes (the Workflowy daemon, Chrome) are not in it |
| `cores` | count | `/proc/stat` cpuN lines |
| `busy_pct`, `iowait_pct`, `steal_pct` | % of all cores, over the interval | `/proc/stat` ticks (busy = not idle, not iowait) |
| `busiest_core_pct`, `cores_busy_90` | %; count of cores ≥ 90% | `/proc/stat` per-core ticks over the interval |
| `ctxt_per_s` | context switches/s | `/proc/stat` `ctxt` over the interval |
| `load1`, `load5`, `load15` | run-queue average | `/proc/loadavg` |
| `running`, `blocked` | processes, now | `/proc/stat` `procs_running`, `procs_blocked` |
| **`psi`** `cpu_some_pct`, `io_some_pct`, `io_full_pct`, `mem_some_pct`, `mem_full_pct` | % of the last 60 s | `/proc/pressure/*` `avg60` (some = at least one task waited; full = all did) |
| **`mem`** `total_mb`, `available_mb`, `swap_total_mb`, `swap_used_mb`, `dirty_mb` | MiB, now | `/proc/meminfo` |
| **`disk`** `read_mb_s`, `write_mb_s` | MiB/s over the interval | `/proc/diskstats`, the device mounted at `/` |
| `disk.busy_pct` | % of the interval with I/O in flight | `/proc/diskstats` io ms |
| `disk.device`, `disk.in_flight` | name; I/Os now | `/proc/diskstats` |
| **`files.open`** | file handles, machine-wide | `/proc/sys/fs/file-nr` |
| **`procs`** `total`, `threads` | count, now | `/proc/*/stat` |
| `procs.‹kind›.n`, `.rss_mb`, `.cpu_pct` | count; MiB; % of one core over the interval | `/proc/*/stat`, summed per kind; a process that ended within the interval is not counted |
| kinds | | `claude` native Claude Code · `claude_host` the live host's core and every `claude-*` process (Reader, door, forker, projector, query workers) · `agy` Neon/Antigravity · `opencode` · `python` every other Python (agy hook shims, Claude context MCPs, scripts, tests) · `node` (also `MainThread`, e.g. ssh-mcp) · `other` |
| **`components.‹part›`** `pid`, `cpu_pct`, `rss_mb`, `threads`, `fds` | –; % of one core over the interval; MiB; count; open fds | `/proc/PID`; parts: `claude_host` (the core), `opencode_server`, `payload_proxy`, `manager_app`, `engine_keeper` |
| `components.nexus_daemon` `pid`, `cpu_pct`, `ws_mb` | –; % of one core between two readings (1 s resolution); working set MiB | Windows `tasklist /v` for the daemon's pid |
| **`claude_host`** `answer_ms` | ms | one `health` call on `/tmp/opencode/cc-UID/host.sock` (answered on the core loop) |
| `claude_host.loop_lag_max_ms` | ms | `load.loop_lag_ms_max_60s`: worst lateness of the host's 1 s ticker in the last 60 s |
| `claude_host.busy_pct` | % of the interval | change in `slow_steps.busy_s` over change in `verbs.uptime_s`: the core loop thread's busy share |
| `claude_host.stalls`, `stall_s` | steps ≥ 50 ms; s | change in `slow_steps.stalls`, `stall_s` over the interval |
| `claude_host.worst_step_ms` | ms | the longest of the host's last 20 slow steps inside the interval (0: none; a lower bound when `stalls` > 20) |
| `claude_host.busy_pct_since_start`, `uptime_s` | %; s | `slow_steps.busy_fraction`, `verbs.uptime_s` |
| `claude_host.wal_mb`, `rows_behind_sets`, `reader_queued`, `health_kb` | MiB; sets; requests; KiB | `load.wal_bytes`, `load.rows_behind_sets`, `reader.queued`, the answer's size |
| **`opencode`** `answer_ms`, `pid` | ms | `GET /api/info` on 127.0.0.1:4096 |
| **`workflowy`** `control_ms`, `pid`, `active_work`, `active_operations`, `active_background` | ms; counts | `GET /mcp/_nexus/drain`, the daemon's read-only control snapshot (its HTTP server only, no Workflowy API) |
| `workflowy.handshake_ms`, `read_ms` | ms | one MCP session, a single attempt with no retry (reading its endpoint via `scripts/workflowy_endpoint.py`): the handshake, then one live `node.read` of the fixed 10-byte node `bf17da7f` (daemon plus Workflowy's API) |
| **`sessions`** `claude_processes`, `agy_processes` | count | `procs.claude.n`, `procs.agy.n` |
| `sessions.claude_host_children` | count | native Claude processes whose parent is the host core (processes adopted after a warm restart are not) |
| `sessions.claude_host_held`, `claude_host_running` | count | `load.sessions_held` / `sessions_running` in the host's health: sessions the core holds, and those whose native process runs (null on a host started before this count) |
| `sessions.opencode_active` | count | `Room.running_sessions(engine="opencode", live=False)` (recorded running OpenCode sessions from Room, zero `GET /api/session/active` probe) |
| **`sampler`** `source` | commit | the published snapshot the sample ran from |
| `sampler.start_lag_ms` | ms | from the timer's :30 slot to the sampler's first line of Python, launcher included (normally about 0.3 s) |
| `sampler.wall_ms` | ms | from the sampler's first line of Python to the record |
| `sampler.cpu_ms` | ms | CPU of the whole launched process, launcher included (CPU time carries across its `exec`s: the git lookups, and a snapshot materialization when `origin/main` has just moved), with its waited children; `tasklist`'s Windows CPU and systemd's own start are not in it |
| **`missing`** | `{path: reason}` | every null above |
