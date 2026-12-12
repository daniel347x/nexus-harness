#!/usr/bin/env bash
# OpenCode load recorder (stall telemetry). Read-only.
#
# One line per sample: OpenCode's MAIN-THREAD CPU (sampled by scripts/proc_witness.py from /proc, never
# through OpenCode's API), its RSS, the latency of GET /global/health, and how many locations
# (per-folder copies) are loaded (GET /api/debug/location, which lists loaded locations without booting
# any). Recorded beside a stall watch so any stall carries the load at that moment; 100% main thread =
# OpenCode saturated.
#
# The pid is the service's own MainPID from systemd, or OpenCode's structured service.json "pid" registration when
# systemd has none; the CPU/RSS reading is proc_witness.py's pid-cpu verb: no pattern search, no raw task-stat awk,
# and never a credential printed.
#
# usage: load_recorder.sh [--interval SECONDS] [--hours HOURS] [--log FILE]   (defaults: 60 s, 48 h)
#        load_recorder.sh --once                                              (one sample to stdout)
# Run detached for a long recording:
#   setsid nohup bash scripts/stallwatch/load_recorder.sh >/dev/null 2>&1 &
# Stop early: kill "$(cat "${STALLWATCH_DIR:-$HOME/stallwatch}/load_minute.pid")"  (by pid, never a pattern kill)
set -u
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
WITNESS="$HERE/../proc_witness.py"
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
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [ "$ONCE" = 1 ]; then SAMPLE_MS=1000; else SAMPLE_MS=5000; fi

main_pid() {  # OpenCode's own PID: systemd MainPID first, else structured service.json "pid"
  local pid reg
  pid="$(systemctl --user show -p MainPID --value opencode.service 2>/dev/null || true)"
  pid="${pid#MainPID=}"
  pid="${pid%%$'\n'*}"
  pid="$(printf '%s' "$pid" | tr -d '[:space:]')"
  if [ -n "$pid" ] && [ "$pid" != "0" ] && [[ "$pid" =~ ^[0-9]+$ ]]; then
    printf '%s' "$pid"
    return 0
  fi
  reg="${XDG_STATE_HOME:-$HOME/.local/state}/opencode/service.json"
  if [ -f "$reg" ]; then
    pid="$(python3 -I - "$reg" 2>/dev/null <<'PY' || true
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        data = json.load(handle)
except Exception:
    raise SystemExit(0)
raw = data.get("pid") if isinstance(data, dict) else None
if type(raw) is int and raw > 0:
    print(raw)
PY
)"
    pid="$(printf '%s' "$pid" | tr -d '[:space:]')"
    if [ -n "$pid" ] && [ "$pid" != "0" ] && [[ "$pid" =~ ^[0-9]+$ ]]; then
      printf '%s' "$pid"
      return 0
    fi
  fi
  return 0
}

sample() {
  local ts pid sample_json alive cpu rss health_ms locs t0 t1
  ts=$(date '+%Y-%m-%d %H:%M:%S')
  pid="$(main_pid)"
  if [ -z "$pid" ] || [ "$pid" = "0" ] || [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    echo "$ts · opencode not running"; return
  fi
  sample_json="$(python3 "$WITNESS" pid-cpu --pid "$pid" --sample-ms "$SAMPLE_MS" --json 2>/dev/null || true)"
  read -r alive cpu rss < <(printf '%s' "$sample_json" | python3 -I -c '
import json, sys
try:
    sample = json.load(sys.stdin)
except Exception:
    sample = {}
rss = int(sample.get("rss_bytes") or 0)
print("1" if sample.get("alive") else "0", "%.1f" % float(sample.get("cpu_pct") or 0.0), "%.1f" % (rss / 1073741824))
')
  if [ "${alive:-0}" != "1" ]; then
    echo "$ts · opencode not running"; return
  fi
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
  echo "$ts · pid $pid · main thread ${cpu}% · RSS $rss GB · health ${health_ms} ms · loaded $locs"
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
