#!/usr/bin/env bash
# Claude host restart (WSL/POSIX): --warm keeps native sessions running without a quiet/end-turn
# wait; it uses the same operation ID, --status and --recover. No process-moving options with --warm.
# Default guarded mode: unsettled work refuses the restart, idle sessions are
# closed only on an explicit --close-idle, every owner must be proved gone before one witness-checked
# operator SIGTERM, then a fresh host is started and health-confirmed. Stdlib only; never a Windows shim.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$HERE/../.published-source.json" ]; then
  _cr_refresh=1
  for _cr_arg in "$@"; do
    case "$_cr_arg" in
      -h|--help|--status|--status=*|--operations|--recover|--recover=*) _cr_refresh=0; break ;;
    esac
  done
  if [ "$_cr_refresh" -eq 1 ]; then
    exec /bin/bash "$HERE/source_entry.sh" --refresh scripts/claude_restart.sh -- "$@"
  fi
  exec /bin/bash "$HERE/source_entry.sh" scripts/claude_restart.sh -- "$@"
fi
exec env PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}" python3 -m claude_headless.restart "$@"
