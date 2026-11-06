#!/usr/bin/env bash
# OpenCode load recorder (stall telemetry). Read-only.
#
# One line per sample: OpenCode's MAIN-THREAD CPU (read from /proc, never through OpenCode's API),
# its RSS, the latency of GET /global/health, and how many locations (per-folder copies) are loaded
# (GET /api/debug/location, which lists loaded locations without booting any). Recorded beside a
# stall watch so any stall carries the load at that moment; 100% main thread = OpenCode saturated.
#
# usage: load_recorder.sh [--interval SECONDS] [--hours HOURS] [--log FILE]   (defaults: 60 s, 48 h)
#        load_recorder.sh --once                                              (one sample to stdout)
# Run detached for a long recording:
#   setsid nohup bash scripts/stallwatch/load_recorder.sh >/dev/null 2>&1 &
# Stop early: kill "$(cat "${STALLWATCH_DIR:-$HOME/stallwatch}/load_minute.pid")"  (by pid, never a pattern kill)
set -u
DIR=${STALLWATCH_DIR:-$HOME/stallwatch}
INTERVAL=60
HOURS=48
LOG=$DIR/load_minute.log
ONCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --interval) INTERVAL=$2; shift 2 ;;
    --hours) HOURS=$2; shift 2 ;;
    --log) LOG=$2; shift 2 ;;
    --once) ONCE=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
TCK=$(getconf CLK_TCK)

sample() {
  local ts pid a b cpu rss t0 t1 health_ms locs
  ts=$(date '+%Y-%m-%d %H:%M:%S')
  pid=$(pgrep -f 'opencode serve --service' | head -1)
  if [ -z "$pid" ] || [ ! -r "/proc/$pid/task/$pid/stat" ]; then
    echo "$ts · opencode not running"; return
  fi
  a=$(awk '{print $14+$15}' "/proc/$pid/task/$pid/stat" 2>/dev/null)
  sleep 5
  b=$(awk '{print $14+$15}' "/proc/$pid/task/$pid/stat" 2>/dev/null)
  cpu=$(( (${b:-0} - ${a:-0}) * 100 / (5 * TCK) ))
  rss=$(awk '/VmRSS/{printf "%.1f GB", $2/1048576}' "/proc/$pid/status" 2>/dev/null)
  t0=$(date +%s%N)
  timeout 30 opencode api get /global/health >/dev/null 2>&1
  t1=$(date +%s%N)
  health_ms=$(( (t1 - t0) / 1000000 ))
  locs=$(timeout 30 opencode api get /api/debug/location 2>/dev/null | python3 -I -c "
import json,sys
try:
    d=json.load(sys.stdin); d=d.get('data',d) if isinstance(d,dict) else d
    print(len(d))
except Exception:
    print('?')")
  echo "$ts · pid $pid · main thread ${cpu}% · RSS $rss · health ${health_ms} ms · loaded $locs"
}

if [ "$ONCE" = 1 ]; then sample; exit 0; fi

mkdir -p "$DIR"
echo $$ > "$DIR/load_minute.pid"
END=$(( $(date +%s) + HOURS * 3600 ))
while [ "$(date +%s)" -lt "$END" ]; do
  start=$(date +%s)
  sample >> "$LOG"
  rest=$(( INTERVAL - ($(date +%s) - start) ))
  [ "$rest" -gt 0 ] && sleep "$rest"
done
rm -f "$DIR/load_minute.pid"
