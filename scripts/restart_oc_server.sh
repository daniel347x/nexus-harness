#!/usr/bin/env bash
# Run directly from PowerShell:
# wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"
# The helper detaches ONLY the server and redirects all its standard descriptors.
# The launcher stays in the foreground to report HTTP + MCP readiness, then exits.
# Requires the configured Windows broker to be reachable. No outer &/sleep/pipe.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$HERE/opencode_server.py" "$@"
