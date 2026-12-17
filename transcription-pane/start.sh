#!/usr/bin/env bash
# The App is one attested system unit. No detached child, PID file or browser lease.
set -euo pipefail
for arg in "$@"; do
  case "$arg" in
    -h|--help)
      echo "usage: $0 [start|stop|restart|status]"; exit 0 ;;
  esac
done
action="${1:-start}"
case "$action" in
  start|stop|restart|status|serve) ;;
  *) echo "usage: $0 [start|stop|restart|status]" >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
  echo "unexpected arguments: use start, stop, restart or status without a wall-clock limit" >&2
  exit 2
fi
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_SCRIPT=transcription-pane/start.sh
OPC_PRELUDE_REFRESH=0
if [ "$action" = restart ]; then OPC_PRELUDE_REFRESH=1; fi
OPC_PRELUDE_SKIP=0
OPC_PRELUDE_EXTRA_REFRESH_REPO=workflowy-nexus-mcp-tools
source "$HERE/../scripts/_published_source_prelude.sh"
PY="${OC_PY:-python3}"
if [ "$action" = serve ]; then
  exec "$PY" "$HERE/../scripts/memory_cap_host.py" "$PY" "$HERE/../scripts/service_env.py" \
    --service manager-app "$PY" "$HERE/server.py"
fi
if [ "$action" = restart ] || [ "$action" = stop ]; then
  "$PY" "$HERE/tools/pane_quiet.py"
fi
if [ "$action" = start ] || [ "$action" = restart ]; then
  "$PY" "$HERE/../scripts/service_env.py" --check --service manager-app
fi
# A system unit: start/stop/restart need root; the Manager runs them through Dan's passwordless sudo.
if [ "$action" != status ] && [ "$(id -u)" -ne 0 ]; then
  sudo -n systemctl "$action" oc-manager-app.service
else
  systemctl "$action" oc-manager-app.service
fi
if [ "$action" = start ] || [ "$action" = restart ]; then
  companion="$("$PY" -I - "$HERE/.." <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts"))
from published_source import identity_from_file
identity = identity_from_file(sys.argv[1])
if not identity or not identity.get("commit"):
    raise SystemExit("companion source commit not recorded")
print(identity["commit"])
PY
)"
  ready=(--ready --expect-companion "$companion")
  if [ -n "${OPC_TARGET_NEXUS_COMMIT:-}" ]; then
    ready+=(--expect-nexus "$OPC_TARGET_NEXUS_COMMIT")
  fi
  "$PY" "$HERE/tools/pane_quiet.py" "${ready[@]}"
fi
