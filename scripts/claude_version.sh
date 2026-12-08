#!/usr/bin/env bash
# Claude Code version control (WSL native install): status · check [VERSION|PATH] · update [VERSION] ·
# mark-good · unmark · rollback [VERSION] · freeze · unfreeze. From PowerShell:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh rollback"
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$_HERE/../.published-source.json" ]; then
  exec /bin/bash "$_HERE/source_entry.sh" scripts/claude_version.sh -- "$@"
fi
exec python3 "$_HERE/claude_version.py" "$@"
