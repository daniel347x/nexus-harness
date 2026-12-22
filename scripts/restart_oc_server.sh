#!/usr/bin/env bash
# Run directly from PowerShell:
# wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"
# Installs the repo's OpenCode config, prompt, plugins and agents, then restarts OpenCode's background service and
# reports HTTP + MCP readiness. Refuses when OpenCode would reject the candidate config.
# Where OpenCode offers its PTY handoff (2.3+), the shells sessions still run pass to the new server and keep
# running; otherwise the old server ends its shells. One "Restart path:" line says which ran. An unreachable
# Workflowy MCP daemon only warns: the restart ends "READY WITHOUT WORKFLOWY MCP". Every restart starts the
# service on an environment built by scripts/service_env.py without the caller's session identity.
#   --check          check the candidate config only; install and restart nothing. A foreign plugin that fails to
#                    load is moved aside, as on the restart, so the check is not blocked by one.
#   --activate       probe, install, reload only changed opencode.json; no service or proxy restart.
#   --warm           probe/install, verified pidfd SIGTERM/wait/start; proxy untouched.
#   --start          start through oc-opencode.service if absent; otherwise check containment only.
#   --unit-start     unit ExecStart only: native readiness followed by MAINPID/READY notification.
#   --compact-store  with a planned restart, the one offline VACUUM after the first Keep trim.
#   --receipt-file   write the Contract C v2 JSON receipt to the given path (passed explicitly to opencode_server.py).
#   --after-stop --key KEY             queue a stop-gated restart request (primary-only).
#   --cancel-request ID --reason TEXT  cancel a waiting/ready restart request (requester or primary).
#   --recover-run RUN_ID               mark an ended started restart run 'not known' (primary-only).
#   --request-status [ID]              read one or all restart requests through Room (read-only).
#   --drain-ready                      serial unit entry: drain ready cohort and execute warm restart outside SQLite.
#   --install-restart-unit             render and install oc-opencode-restart.{service,timer}.
#   --help           the full usage. At most one mode; --compact-store, --json and --receipt-file are options beside it.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
_roc_skip=0
_roc_refresh=1
for _roc_a in "$@"; do
  case "$_roc_a" in
    --check|-h|--help) _roc_skip=1; break ;;
    --after-stop|--cancel-request|--recover-run|--request-status|--request-status=*|--install-restart-unit) _roc_refresh=0 ;;
    --unit-start|--start) _roc_refresh=0 ;;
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
exec python3 "$HERE/opencode_server.py" "$@"
