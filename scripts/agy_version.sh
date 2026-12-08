#!/usr/bin/env bash
# Antigravity (agy) version control: status · check · mark-good · rollback. Antigravity updates itself, so this
# script has no update verb and never runs `agy`. From PowerShell:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/agy_version.sh status"
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$_HERE/../.published-source.json" ]; then
  exec /bin/bash "$_HERE/source_entry.sh" scripts/agy_version.sh -- "$@"
fi
exec python3 "$_HERE/agy_version.py" "$@"
