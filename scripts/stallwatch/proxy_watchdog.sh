#!/usr/bin/env bash
# Proxy watchdog (stall telemetry): restart the payload proxy only when its stall observer has FAILED
# (Ledger OS-15: the proxy's memory then grows ~2 GB/h) or the proxy's memory passes 3 GB.
# Checks every 10 minutes for --hours, then ends. Logs only restarts. If the status can't be read, does nothing.
# A restart cuts in-flight replies for ~60 ms; OpenCode continues them (see the proxy's documentation).
#
# Probably unnecessary once the OpenCode stall program's Unit 2 is installed: Unit 2 makes the
# observer survive proxy restarts and retain its observations. Check that before running this.
#
# usage: proxy_watchdog.sh [--hours HOURS] [--log FILE]   (defaults: 12 h, $STALLWATCH_DIR/proxy_watchdog.log)
#        proxy_watchdog.sh --check                        (print the state and what it would do; never restarts)
# Run detached:  setsid nohup bash scripts/stallwatch/proxy_watchdog.sh --hours 16 >/dev/null 2>&1 &
# Stop early: kill its pid (pgrep -af proxy_watchdog.sh to find it; kill by pid, never a pattern kill).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
P=$(cd "$HERE/../.." && pwd)/proxy/oc_payload_proxy.sh
DIR=${STALLWATCH_DIR:-$HOME/stallwatch}
HOURS=12
LOG=$DIR/proxy_watchdog.log
RSS_LIMIT_KB=${RSS_LIMIT_KB:-3000000}
CHECK=0
while [ $# -gt 0 ]; do
  case "$1" in
    --hours) HOURS=$2; shift 2 ;;
    --log) LOG=$2; shift 2 ;;
    --check) CHECK=1; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

state() {
  curl -s -m 10 http://127.0.0.1:4097/_proxy/status | python3 -I -c "import sys,json; d=json.load(sys.stdin); o=d.get('observation',{}); print(o.get('worker_state','?'), o.get('proxy_pid','?'))" 2>/dev/null
}

if [ "$CHECK" = 1 ]; then
  ST=$(state); [ -z "$ST" ] && { echo "proxy status unreadable: would do nothing"; exit 0; }
  STATE=${ST%% *}; PID=${ST##* }; RSS=$(ps -o rss= -p "$PID" 2>/dev/null | tr -d ' ')
  if [ "$STATE" = "failed" ] || [ "${RSS:-0}" -gt "$RSS_LIMIT_KB" ]; then ACT="WOULD RESTART"; else ACT="would do nothing"; fi
  echo "observer=$STATE proxy_pid=$PID rss_kb=${RSS:-?} limit_kb=$RSS_LIMIT_KB: $ACT"
  exit 0
fi

mkdir -p "$(dirname "$LOG")"
END=$(( $(date +%s) + HOURS * 3600 ))
while [ "$(date +%s)" -lt "$END" ]; do
  sleep 600
  ST=$(state)
  [ -z "$ST" ] && continue
  STATE=${ST%% *}; PID=${ST##* }
  RSS=$(ps -o rss= -p "$PID" 2>/dev/null | tr -d ' ')
  if [ "$STATE" = "failed" ] || [ "${RSS:-0}" -gt "$RSS_LIMIT_KB" ]; then
    echo "$(date '+%F %T') restart: observer=$STATE pid=$PID rss_kb=$RSS" >> "$LOG"
    bash "$P" restart >> "$LOG" 2>&1
  fi
done
echo "$(date '+%F %T') watchdog ended ($HOURS h)" >> "$LOG"
