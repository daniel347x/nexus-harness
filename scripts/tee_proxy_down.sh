#!/usr/bin/env bash
# tee_proxy_down.sh — take the OpenRouter tee proxy back out (WSL).
#
#   bash scripts/tee_proxy_down.sh <label>       e.g.  bash scripts/tee_proxy_down.sh manager-session-029
#
#   1. removes provider.openrouter.options.baseURL from config/opencode.json (the repo copy the restart installs)
#      (only if it points at the local proxy; other keys untouched — no blind restore of an old backup)
#   2. stops the openrouter_tee_proxy.py process
# Then YOU restart OpenCode:  bash scripts/restart_oc_server.sh
# Captures under ~/diagnostics/<label>/ are left in place (they contain full transcripts — private).
set -euo pipefail
LABEL="${1:?usage: tee_proxy_down.sh <label>}"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# The repo copy is what the restart installs (Manager-Session-037); tee_proxy_up.sh wrote the wiring there.
CFG="$HERE/../config/opencode.json"

python3 - "$CFG" <<'PY'
import json, sys
p = sys.argv[1]
c = json.load(open(p))
opts = c.get("provider", {}).get("openrouter", {}).get("options", {})
url = opts.get("baseURL")
if url and "127.0.0.1" in url:
    del opts["baseURL"]
    json.dump(c, open(p, "w"), indent=2, ensure_ascii=False)
    print("removed baseURL", url, "→ OpenRouter direct")
else:
    print("baseURL not pointing at a local proxy (", url, ") — config untouched")
PY

if pgrep -f openrouter_tee_proxy.py >/dev/null; then
  pkill -f openrouter_tee_proxy.py && echo "tee proxy stopped"
else
  echo "no tee proxy process running"
fi
echo "captures kept: $HOME/diagnostics/$LABEL/"
echo
echo "NEXT: bash $HERE/restart_oc_server.sh"
