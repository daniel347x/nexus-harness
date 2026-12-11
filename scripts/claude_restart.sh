#!/usr/bin/env bash
# Claude host restart (WSL/POSIX): --warm keeps native sessions running without a quiet/end-turn
# wait; it uses the same operation ID, --status and --recover. No process-moving options with --warm.
# Default guarded mode: unsettled work refuses the restart, idle sessions are
# closed only on an explicit --close-idle, every owner must be proved gone before one witness-checked
# operator SIGTERM, then a fresh host is started and health-confirmed. Stdlib only; never a Windows shim.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_REFRESH=1
for _cr_arg in "$@"; do
  case "$_cr_arg" in
    -h|--help|--status|--status=*|--operations|--recover|--recover=*) OPC_PRELUDE_REFRESH=0; break ;;
  esac
done
OPC_PRELUDE_SCRIPT=scripts/claude_restart.sh
OPC_PRELUDE_SKIP=0
if [ -f "$HERE/_published_source_prelude.sh" ]; then
  source "$HERE/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$HERE/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$HERE/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
# P5 §3.4: every restarting invocation checks the snapshot it is about to start before the old host is stopped; the
# read-only verbs (help, status, operations) and no-argument use still reach the engine, which explains itself.
case "${1:-}" in
  -h|--help|--status|--status=*|--operations) ;;
  *) python3 "$HERE/service_env.py" --check --service claude-host || exit $? ;;
esac

exec env PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}" python3 -m claude_headless.restart "$@"
