#!/usr/bin/env bash
# Bring the browser surfaces back after a computer restart: CodeNomad (127.0.0.1:9899) and the
# transcription pane (127.0.0.1:9911). The OpenCode service (127.0.0.1:4096) starts on its own.
# From PowerShell:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/start_after_reboot.sh"
# Judges each server by its port, not its pid file: after a reboot a stale pid can belong to another process.
set -u
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

up() { curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$1/"; }

if up 4096; then echo "OpenCode service: up (4096)"; else echo "OpenCode service: DOWN (4096); try: opencode service start"; fi

if up 9899; then echo "CodeNomad: already up (9899)"
else rm -f "$HOME/.local/codenomad/codenomad.pid"; bash "$HOME/.local/codenomad/start.sh"; fi

if up 9911; then echo "Transcription pane: already up (9911)"
else rm -f "$HOME/.local/state/opencode-companion/transcription-pane.pid"; bash "$HERE/../transcription-pane/start.sh"; fi

sleep 3
for p in 9899 9911; do up "$p" && echo "  $p responding" || echo "  $p NOT responding"; done
