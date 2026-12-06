#!/usr/bin/env bash
# Thin operator launcher for the headless native Manager seat (U04); stdlib only, never a Windows shim.
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$_HERE/../.published-source.json" ]; then
  exec /bin/bash "$_HERE/source_entry.sh" scripts/claude_manager_headless.sh -- "$@"
fi
exec python3 "$_HERE/claude_manager_headless.py" "$@"
