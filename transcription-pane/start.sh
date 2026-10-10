#!/usr/bin/env bash
# Start / stop the transcription pane server (WSL, 127.0.0.1:9911). Open http://127.0.0.1:9911 in Chrome.
#   bash transcription-pane/start.sh          start in the background (log: ~/.local/state/opencode-companion/transcription-pane.log)
#   bash transcription-pane/start.sh stop     stop it
#   bash transcription-pane/start.sh status   is it running?
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$HOME/.local/state/opencode-companion"
PID="$STATE/transcription-pane.pid"
LOG="$STATE/transcription-pane.log"
mkdir -p "$STATE"

running() { [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2>/dev/null; }

case "${1:-start}" in
  stop)
    if running; then kill "$(cat "$PID")" && rm -f "$PID" && echo "stopped"; else echo "not running"; rm -f "$PID"; fi ;;
  status)
    if running; then echo "running (pid $(cat "$PID")) on http://127.0.0.1:9911"; else echo "not running"; fi ;;
  start)
    if running; then echo "already running (pid $(cat "$PID")) on http://127.0.0.1:9911"; exit 0; fi
    setsid nohup python3 "$HERE/server.py" >>"$LOG" 2>&1 < /dev/null &
    echo $! > "$PID"
    sleep 1
    if running; then echo "started (pid $(cat "$PID")): http://127.0.0.1:9911"; else echo "failed to start; see $LOG"; tail -5 "$LOG"; exit 1; fi ;;
  *)
    echo "usage: $0 [start|stop|status]"; exit 2 ;;
esac
