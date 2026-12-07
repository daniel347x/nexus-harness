#!/usr/bin/env bash
# Run directly from PowerShell:
# wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"
# Installs the repo's OpenCode config, prompt, plugins and agents, then restarts OpenCode's background service and
# reports HTTP + MCP readiness. Refuses while a session is running, or when OpenCode would reject the candidate config.
# Where OpenCode offers its PTY handoff (2.3+), the shells idle sessions still run (a background test run, an
# `oc_seat wait`) pass to the new server and keep running; otherwise `opencode service restart` ends them and the strand
# sweep wakes their owners. One "Restart path:" line says which ran. An unreachable Workflowy MCP daemon only warns:
# the restart ends "READY WITHOUT WORKFLOWY MCP". Every restart starts the service and the proxy without the caller's
# session identity (scripts/service_env.py): run it from any agent's shell, nothing to strip by hand.
#   --check   check the candidate config only; install and restart nothing. A foreign plugin that fails to load
#             is moved aside, as on the restart, so the check is not blocked by one.
#   --activate   probe, install, reload only changed opencode.json; no session check or service/proxy restart.
#   --warm   probe/install, refuse only a running OpenCode Manager, SIGTERM/wait/start; proxy untouched.
#   --check-managers   read-only: fails while an OpenCode Manager turn is running (the upgrade's preflight).
#   --compact-store   with a planned restart, the one offline VACUUM after the first Keep trim.
#   --help   the full usage. At most one mode; --compact-store and --json are options beside it.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$HERE/../.published-source.json" ]; then
  _roc_skip=0
  _roc_refresh=1
  for _roc_a in "$@"; do
    case "$_roc_a" in
      --check|-h|--help) _roc_skip=1; break ;;
      --check-managers) _roc_refresh=0 ;;
    esac
  done
  if [ "$_roc_skip" -eq 0 ]; then
    if [ "$_roc_refresh" -eq 1 ]; then
      exec /bin/bash "$HERE/source_entry.sh" --refresh scripts/restart_oc_server.sh -- "$@"
    fi
    exec /bin/bash "$HERE/source_entry.sh" scripts/restart_oc_server.sh -- "$@"
  fi
fi
exec python3 "$HERE/opencode_server.py" "$@"
