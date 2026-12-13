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
_roc_skip=0
_roc_refresh=1
for _roc_a in "$@"; do
  case "$_roc_a" in
    --check|-h|--help) _roc_skip=1; break ;;
    --check-managers) _roc_refresh=0 ;;
  esac
done
OPC_PRELUDE_SCRIPT=scripts/restart_oc_server.sh
OPC_PRELUDE_REFRESH=$_roc_refresh
OPC_PRELUDE_SKIP=$_roc_skip
if [ -f "$HERE/_published_source_prelude.sh" ]; then
  source "$HERE/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$HERE/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$HERE/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
# Contract C v2: --receipt-file PATH is a launcher-level transport flag, never a producer argument.
# Extract it here (after the shared prelude, so a source_entry.sh re-exec still sees it), pair
# OC_RECEIPT_FILE with this process as OC_RECEIPT_PID=$$ for ordinary emit_receipt callers, and forward
# the rest of the line unchanged. Without the flag both variables are unset: an inherited launcher
# destination never leaks into a child command, and emit_receipt ignores a destination paired with
# another process's PID.
_roc_receipt_file=""
_roc_kept=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --) _roc_kept+=("$@"); break ;;
    --receipt-file)
      if [ "$#" -lt 2 ] || [ -z "$2" ]; then echo "restart_oc_server.sh: --receipt-file needs a path" >&2; exit 2; fi
      _roc_receipt_file="$2"; shift 2 ;;
    --receipt-file=*)
      _roc_receipt_file="${1#--receipt-file=}"
      if [ -z "$_roc_receipt_file" ]; then echo "restart_oc_server.sh: --receipt-file needs a path" >&2; exit 2; fi
      shift ;;
    *) _roc_kept+=("$1"); shift ;;
  esac
done
set -- ${_roc_kept[@]+"${_roc_kept[@]}"}
if [ -n "$_roc_receipt_file" ]; then
  export OC_RECEIPT_FILE="$_roc_receipt_file" OC_RECEIPT_PID="$$"
else
  unset OC_RECEIPT_FILE OC_RECEIPT_PID
fi
exec python3 "$HERE/opencode_server.py" "$@"
