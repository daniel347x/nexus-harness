#!/usr/bin/env bash
# _oc_wsl_env.sh — shared WSL environment for the companion CLI scripts that may reach Workflowy
# (sourced by oc.sh · oc_seat.sh · oc_measure.sh).
#   • selects PY by executability ($OC_PY, else the nexus repo's .venv-wsl, else python3) without
#     importing fastmcp on startup; Python resolves WORKFLOWY_MCP_HTTP_DIAL_HOST and broker_token
#     lazily in oc_view._dial_host() / oc_view._token() only when a command actually calls Workflowy.
#   • exports PY and cds to the canonical repo root (skipped when _OC_KEEP_PWD=1, e.g. oc.sh).
# Exit codes: 3 no Python interpreter found.
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

PY=""
for cand in "${OC_PY:-}" \
            /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python \
            python3; do
  [ -n "$cand" ] || continue
  case "$cand" in
    */*)
      if [ -f "$cand" ] && [ -x "$cand" ]; then PY="$cand"; break; fi
      ;;
    *)
      if command -v "$cand" >/dev/null 2>&1; then PY="$cand"; break; fi
      ;;
  esac
done
[ -n "$PY" ] || { echo "no Python interpreter found (set OC_PY)" >&2; exit 3; }
export PY

if [ "${_OC_KEEP_PWD:-0}" != "1" ]; then
  if [ -f "$_HERE/../.published-source.json" ]; then
    if [ -x /usr/bin/python3 ]; then
      _OC_CHECKOUT="$(/usr/bin/python3 -I - "$_HERE/../.published-source.json" <<'EOF'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["checkout"])
EOF
)"
    else
      _OC_CHECKOUT="$("$PY" - "$_HERE/../.published-source.json" <<'EOF'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["checkout"])
EOF
)"
    fi
    cd "$_OC_CHECKOUT"
  else
    cd "$_HERE/.."
  fi
fi
