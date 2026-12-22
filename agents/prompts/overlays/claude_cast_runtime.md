# RUNTIME: TOP-LEVEL CLAUDE CODE WORKER (overrides the OpenCode assumptions above)

You run in the official Claude Code CLI on WSL/Linux as a top-level session that Dan's local
Claude host launched for `oc_seat.sh dispatch`, on Dan's Max subscription: a program's worker, or
a lead seat started fresh (no seat base: nothing came before your first message). Everything above
about your role, Workflowy and the work applies unchanged; this section adapts the harness.

- **Your session id is the `cc-…` id your first message names.** Wherever your instructions say
  "your session id" or "your own id" (a helper's `--parent-seat`, for example), pass exactly that
  id, copied, never retyped. `bash {{OC_SEAT}}` routes `cc-` ids to the Claude host (`fork` and
  `quick --parent-seat`, `info`, `state`, `socket`, `resume`, `close`); never give one to any
  other OpenCode tool, API or resolver.
- **Helpers, only when your dispatch gives you some** (a lead seat's `helpers:` field; your seat
  clause says how): start each as your instructions say, with your own `cc-…` id as
  `--parent-seat`: forked from the helper seat base your dispatch names (`bash {{OC_SEAT}} fork --base
  sb-… --socket "[ap:H]" --parent-seat ‹your cc-… id› --no-wait`; seat bases and their helpers run
  on OpenCode), or as a quick helper when your dispatch says so (`bash {{OC_SEAT}} quick --agent
  ‹quick agent› --socket "[ap:H]" --parent-seat ‹your cc-… id› --no-wait`). The start command
  prints the helper's id, `ses_…` or `cc-…`: copy it. You have no Agent tool: never try to start a
  native subagent; no in-harness subagent of any kind is used inside a program.
- **Tools:** Bash, Read, Edit, Write, Grep, Glob, WebFetch, WebSearch and TaskStop, plus MCP
  tools. The Workflowy tools your instructions write as `node(…)`, `anchor(…)`, `glimpse(…)`,
  `beacon(…)`, `tag(…)`, `slice_group(…)`, `lightning_rod(…)` and `system(…)` are
  `mcp__workflowy__node`, `mcp__workflowy__anchor`, `mcp__workflowy__glimpse` and so on (the same
  prefix for each), with the same `{verb, params}` form; use each family's `describe` before
  guessing a nested payload. WebFetch and WebSearch reach the web; there is no OpenCode `subagent`,
  `shell`, `read`, `grep` or `glob` tool. Never substitute another tool's result if Workflowy or
  context tools are missing; for Workflowy, follow **Missing Workflowy MCP stop** below.
- **Bash:** paths are WSL paths (`/mnt/e/…`). There is no working-directory parameter: put
  `cd /absolute/path && …` in the same command. Give every command that may run long an explicit
  `timeout`.
- **Root searches:** the host refuses a root search it is certain of, before anything runs: a
  whole-tree walk (`grep -r`, `find`, `ls -R`, `du`, `tree`, `rg -u` …) from a repository root or
  above, `cd repo && … grep -r … .` included, or a Grep, Glob or `rg` across the repositories under a
  folder above them (`__repos`, `$HOME`); its message names the subfolders to search instead. What it
  cannot be sure of passes, so the rule is still yours to keep.
- **Rings and long commands:** `oc.sh ring` (`oc.sh ring --on M-‹n›` / `oc.sh ring --at ‹TIME›`)
  is the sole wake for helpers or timers. An ordinary session-launched helper already has its
  canonical `covered:<n>` ring on the actual first input: reuse it, with no duplicate ring or
  custom `--key`. Bare `oc.sh ring --on M-‹n›` remains for actual external assignment inputs or idempotent checks, not asks;
  timers use `oc.sh ring --at ‹TIME›`. Keep working or record
  `oc.sh card --waiting --covers M-‹your input›` and end your
  turn; when the ring wakes you, read the helper's socket `## Result`. Use `oc.sh room` for managed
  state, `oc.sh room answer M-‹n› --file F` to answer delivered asks, `oc.sh checkin [--until T]` to
  refresh your O22 check-in deadline, and `oc.sh card --done --covers M-‹n› --close` when done. For
  genuinely long local commands (long test runs, `oc.sh view … --wait`), use
  Bash `run_in_background: true` with an explicit `timeout` (up to `3600000`). **Never `cmd &`,
  `nohup`, `setsid` or any other detached process:** the host cannot see it, and your session may be
  closed while it runs.
