#!/usr/bin/env bash
# Start / stop / restart Manager App v2 (WSL, 127.0.0.1:9912).
#   bash manager-v2/start.sh [start|stop|status|restart]
set -euo pipefail

for arg in "$@"; do
  case "$arg" in
    -h|--help)
      echo "usage: $0 [start|stop|status|restart]"
      exit 0
      ;;
  esac
done

HERE="$(cd "$(dirname "$0")" && pwd)"
if [ ! -f "$HERE/../.published-source.json" ]; then
  if [ "${1:-start}" = "restart" ]; then
    exec /bin/bash "$HERE/../scripts/source_entry.sh" --refresh manager-v2/start.sh -- "$@"
  fi
  exec /bin/bash "$HERE/../scripts/source_entry.sh" manager-v2/start.sh -- "$@"
fi

COMPANION_COMMIT="$(python3 - "$HERE/../.published-source.json" <<'EOF'
import json, sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("commit", ""))
except Exception:
    print("")
EOF
)"

STATE="$HOME/.local/state/opencode-companion"
PID="$STATE/manager-v2.pid"
LOG="$STATE/manager-v2.log"
mkdir -p "$STATE/manager-v2"

running() { [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2>/dev/null; }

wait_ready() {
  python3 - "$COMPANION_COMMIT" <<'EOF'
import json, sys, time, urllib.request
expect = sys.argv[1]
deadline = time.monotonic() + 15.0
last_err = ""
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen("http://127.0.0.1:9912/api/v2/health", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("ok"):
                got = (data.get("source") or {}).get("commit", "")
                if not expect or got == expect:
                    print(f"ready (commit {got[:8]})")
                    sys.exit(0)
                last_err = f"commit mismatch: got {got!r}, expected {expect!r}"
    except Exception as exc:
        last_err = str(exc)
    time.sleep(0.25)
print(f"not ready: {last_err}", file=sys.stderr)
sys.exit(1)
EOF
}

start_server() {
  python3 "$HERE/../scripts/diagnostic_log.py" --trim "$LOG" || return $?
  local host_launch="$HERE/../scripts/memory_cap_host.py"
  # Spawn directly via Popen(close_fds=True, start_new_session=True) with no external awk/pipe
  # helpers: server.py logs directly through DiagnosticLog (--log-file), inherits zero caller FDs
  # (e.g. Antigravity owner.lock), and strips all caller session env vars via service_env --child.
  python3 - "$host_launch" "$HERE/../scripts/service_env.py" "$HERE/server.py" "$LOG" "$PID" <<'EOF'
import subprocess, sys
host_launch, service_env, server_py, log_path, pid_path = sys.argv[1:6]
with open(log_path, "ab") as log_fh:
    proc = subprocess.Popen(
        [
            sys.executable,
            host_launch,
            sys.executable,
            service_env,
            "--child",
            sys.executable,
            server_py,
            "--log-file",
            log_path,
        ],
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        close_fds=True,
        start_new_session=True,
    )
with open(pid_path, "w", encoding="utf-8") as fh:
    fh.write(f"{proc.pid}\n")
EOF
  if wait_ready; then
    echo "started manager-v2 (pid $(cat "$PID")): http://127.0.0.1:9912 (companion ${COMPANION_COMMIT:0:8})"
  else
    echo "failed to start manager-v2; see $LOG" >&2
    tail -10 "$LOG" >&2 || true
    exit 1
  fi
}

stop_server() {
  if running; then
    local old
    old="$(cat "$PID")"
    kill "$old" 2>/dev/null || true
    for _ in $(seq 1 40); do
      kill -0 "$old" 2>/dev/null || break
      sleep 0.2
    done
    if kill -0 "$old" 2>/dev/null; then
      echo "pid $old did not stop" >&2
      exit 1
    fi
    rm -f "$PID"
    echo "stopped manager-v2 (pid $old)"
  else
    rm -f "$PID"
    echo "manager-v2 not running"
  fi
}

case "${1:-start}" in
  start)
    if running; then
      echo "manager-v2 already running (pid $(cat "$PID")) on http://127.0.0.1:9912"
      exit 0
    fi
    start_server
    ;;
  stop)
    stop_server
    ;;
  status)
    if running; then
      echo "running (pid $(cat "$PID")) on http://127.0.0.1:9912"
    else
      echo "not running"
      exit 1
    fi
    ;;
  restart)
    stop_server
    start_server
    ;;
  *)
    echo "usage: $0 [start|stop|status|restart]" >&2
    exit 2
    ;;
esac
