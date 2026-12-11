#!/usr/bin/env bash
# Claude Code version control (WSL native install): status · check [VERSION|PATH] · update [VERSION] ·
# mark-good · unmark · rollback [VERSION] · freeze · unfreeze. From PowerShell:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh rollback"
set -euo pipefail
_HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_SCRIPT=scripts/claude_version.sh
OPC_PRELUDE_REFRESH=0
OPC_PRELUDE_SKIP=0
if [ -f "$_HERE/_published_source_prelude.sh" ]; then
  source "$_HERE/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$_HERE/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$_HERE/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
exec python3 "$_HERE/claude_version.py" "$@"
