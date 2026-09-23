#!/usr/bin/env bash
# tee_proxy_up.sh — put the OpenRouter tee proxy in front of OpenCode (WSL).
#
#   bash scripts/tee_proxy_up.sh <label>        e.g.  bash scripts/tee_proxy_up.sh manager-session-029
#
# What it does (idempotent):
#   1. backs up config/opencode.json (the repo copy the restart installs) to ~/diagnostics/<label>/opencode.json.BACKUP-<utc>
#   2. starts scripts/openrouter_tee_proxy.py detached on 127.0.0.1:4097, captures in
#      ~/diagnostics/<label>/proxy-captures/, log ~/diagnostics/<label>/proxy.log
#   3. sets provider.openrouter.options.baseURL = http://127.0.0.1:4097/api/v1  (the ONE config change)
# Then YOU restart OpenCode:  bash scripts/restart_oc_server.sh   (config is read at server start).
# While the proxy is up, ALL OpenRouter traffic depends on it.  Revert: scripts/tee_proxy_down.sh <label>
# Read captures: python3 scripts/openrouter_capture_report.py ~/diagnostics/<label>/proxy-captures
set -euo pipefail
LABEL="${1:?usage: tee_proxy_up.sh <label>}"
PORT="${TEE_PORT:-4097}"
D="$HOME/diagnostics/$LABEL"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# The repo's config/opencode.json is what the restart installs (Manager-Session-037), so the proxy wiring
# is written THERE (an uncommitted working-tree change while the proxy is up; never commit it).
CFG="$HERE/../config/opencode.json"
mkdir -p "$D/proxy-captures"

BK="$D/opencode.json.BACKUP-$(date -u +%Y%m%dT%H%M%S)"
cp "$CFG" "$BK"
echo "config backup: $BK"

if pgrep -f openrouter_tee_proxy.py >/dev/null; then
  echo "tee proxy already running:"; pgrep -af openrouter_tee_proxy.py
else
  setsid nohup python3 "$HERE/openrouter_tee_proxy.py" --port "$PORT" \
      --log-dir "$D/proxy-captures" --verbose > "$D/proxy.log" 2>&1 < /dev/null &
  disown
  sleep 2
  pgrep -af openrouter_tee_proxy.py || { echo "TEE PROXY FAILED TO START:"; cat "$D/proxy.log"; exit 1; }
fi
ss -ltnp "sport = :$PORT" || true

python3 - "$CFG" "$PORT" <<'PY'
import json, sys
p, port = sys.argv[1], sys.argv[2]
c = json.load(open(p))
o = c["provider"]["openrouter"]
o.setdefault("options", {})["baseURL"] = f"http://127.0.0.1:{port}/api/v1"
json.dump(c, open(p, "w"), indent=2, ensure_ascii=False)
print("opencode.json baseURL now:", o["options"]["baseURL"])
PY
echo
echo "NEXT: bash $HERE/restart_oc_server.sh   (OpenCode reads the config at start)"
echo "captures → $D/proxy-captures ; report: python3 $HERE/openrouter_capture_report.py $D/proxy-captures"
