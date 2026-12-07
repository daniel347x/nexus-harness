#!/usr/bin/env bash
# oc_map_refresh.sh — refresh the map from its successful mark to main (P4 [ap:4DPUFC] rev 2.6, C11.1).
#
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_map_refresh.sh "<REPO_FOLDER_UUID>" \
#        --mode folder|file [--no-probe] [--expect-symbol NAME] [--timeout 600] [--poll 15] [--dry-run]
#
# Runs from WSL (where the conductor lives). Same plumbing as oc_self_resume.sh:
#   • a Python that has fastmcp (the nexus repo's .venv-wsl, else $OC_PY, else python3)
#   • the Workflowy client pointed at the Windows-side MCP daemon (dial host parsed from ~/.config/opencode/opencode.json;
#     bearer token from the Windows broker_token file, or WORKFLOWY_BROKER_TOKEN/_FILE if already set)
# then hands everything to oc_map_refresh.py. A repository-root --mode folder call plans from its successful
# refreshed_through mark to main at launch, using the daemon's disk snapshot for joined Path-to-FILE lookup.
# Up to three modified mapped files use sequential FILE jobs and one final 45 s blind grace.
# A first call, a structural change, changed .nexusignore, a missing FILE node or a larger range uses one folder job.
# A cooldown refusal waits retry_after and re-reads the mark; another call's coverage exits 0, while a later
# file's cooldown changes the remaining plan to one folder job. No timer, daemon or pending record is added.
# Actual folder jobs keep their persistent git-excluded probe and sentinel check. Every job keeps its keyed
# launch and summary-only status polling. Explicit FILE and subfolder calls do not advance the root mark.
# One final summary line includes mode, folder_refreshes and refreshed_through for the Conductor's record.
# Exit 0 = the slice and the resolver are current (read the line; a WARNING line is acceptable and is recorded).
# Non-zero = read the message: 2 usage · 3 refused (overlap / barrier, a cooldown without retry_after, or an explicit
# targeted call's cooldown) · 4 failed ·
# 5 timeout (the job is still running detached — poll system.job.status; do NOT launch again).
# Give the bash tool ~12 minutes so the script's own 10-minute cap fires first.
set -euo pipefail
_BOUND_SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$_BOUND_SCRIPTS/../.published-source.json" ]; then
  exec /bin/bash "$_BOUND_SCRIPTS/source_entry.sh" scripts/oc_map_refresh.sh -- "$@"
fi
[ $# -ge 2 ] || { echo "usage: oc_map_refresh.sh \"<FOLDER-or-FILE uuid>\" --mode folder|file [--no-probe] [--expect-symbol NAME] [--timeout S] [--poll S] [--dry-run]" >&2; exit 2; }

# --- interpreter with fastmcp
PY=""
for cand in "${OC_PY:-}" \
            /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python \
            python3; do
  [ -n "$cand" ] || continue
  if "$cand" -c 'import fastmcp' >/dev/null 2>&1; then PY="$cand"; break; fi
done
[ -n "$PY" ] || { echo "no Python with fastmcp found (set OC_PY)" >&2; exit 3; }

# --- Workflowy daemon dial host: from OpenCode's own MCP config (the same URL the conductor's workflowy tools use)
if [ -z "${WORKFLOWY_MCP_HTTP_DIAL_HOST:-}" ]; then
  HOST="$("$PY" - <<'EOF'
import json, os
from urllib.parse import urlparse
try:
    cfg = json.load(open(os.path.expanduser('~/.config/opencode/opencode.json')))
    mcp = cfg.get('mcp', {}); wf = mcp.get('servers', mcp).get('workflowy', {})
    u = urlparse(wf.get('url', '')); print(u.hostname or '127.0.0.1')
except Exception:
    print('127.0.0.1')
EOF
)"
  export WORKFLOWY_MCP_HTTP_DIAL_HOST="$HOST"
fi

# --- bearer token: the Windows broker_token file (visible through /mnt/c) unless already supplied
if [ -z "${WORKFLOWY_BROKER_TOKEN:-}" ] && [ -z "${WORKFLOWY_BROKER_TOKEN_FILE:-}" ]; then
  TOK="$(ls /mnt/c/Users/*/AppData/Local/workflowy-mcp/broker_token 2>/dev/null | head -1 || true)"
  [ -n "$TOK" ] || { echo "no broker_token file found under /mnt/c/Users/*/AppData/Local/workflowy-mcp/ (set WORKFLOWY_BROKER_TOKEN)" >&2; exit 3; }
  export WORKFLOWY_BROKER_TOKEN_FILE="$TOK"
fi

if [ -f "$_BOUND_SCRIPTS/../.published-source.json" ]; then
  _OC_CHECKOUT="$("$PY" - "$_BOUND_SCRIPTS/../.published-source.json" <<'EOF'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["checkout"])
EOF
)"
  cd "$_OC_CHECKOUT"
else
  cd "$_BOUND_SCRIPTS/.."
fi
exec "$PY" -X utf8 "$_BOUND_SCRIPTS/oc_map_refresh.py" "$@"
