#!/usr/bin/env bash
# Stdlib-only native host/client, not the OpenCode launcher and never a Windows shim.
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$_HERE/../.published-source.json" ]; then
  exec /bin/bash "$_HERE/source_entry.sh" scripts/claude_host.sh -- "$@"
fi
exec python3 "$_HERE/claude_host.py" "$@"
