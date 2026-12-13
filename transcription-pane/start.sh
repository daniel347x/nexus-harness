#!/usr/bin/env bash
# Start / stop the transcription pane server (WSL, 127.0.0.1:9911). Open http://127.0.0.1:9911 in Chrome.
#   bash transcription-pane/start.sh          start in the background (log: ~/.local/state/opencode-companion/transcription-pane.log)
#   bash transcription-pane/start.sh stop     stop it
#   bash transcription-pane/start.sh status   is it running?
#   -h | --help anywhere in the arguments    show usage without starting or stopping
#   bash transcription-pane/start.sh restart [--max SECONDS]
#       waits for a quiet moment (no Send, Refine or control in flight in the pane, and every live
#       Manager's reply finished), then stops, starts and checks that the page answers. Open pane tabs
#       resync by themselves. From a Manager's own turn, run it in the background: it restarts once
#       that turn has ended. --max gives up (exit 3, nothing restarted) instead of waiting on.
set -u
for arg in "$@"; do
  case "$arg" in
    -h|--h|--he|--hel|--help)
      echo "usage: $0 [start|stop|status|restart [--max SECONDS]]"; exit 0 ;;
  esac
done
HERE="$(cd "$(dirname "$0")" && pwd)"
# The ONE shared prelude owns the publication route: a bound snapshot runs in place, while a checkout, a
# checkout_local manifest or a restart's requested refresh re-enters through the source seam (refreshing
# workflowy-nexus-mcp-tools beside this repository for a restart).
OPC_PRELUDE_SCRIPT=transcription-pane/start.sh
OPC_PRELUDE_REFRESH=0
if [ "${1:-start}" = "restart" ]; then OPC_PRELUDE_REFRESH=1; fi
OPC_PRELUDE_SKIP=0
OPC_PRELUDE_EXTRA_REFRESH_REPO=workflowy-nexus-mcp-tools
if [ -f "$HERE/../scripts/_published_source_prelude.sh" ]; then
  source "$HERE/../scripts/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$HERE/../scripts/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  if [ "$_opc_mode" != "published" ]; then
    if [ "${1:-start}" = "restart" ]; then
      exec /bin/bash "$HERE/../scripts/source_entry.sh" --refresh --refresh-repo workflowy-nexus-mcp-tools transcription-pane/start.sh -- "$@"
    fi
    exec /bin/bash "$HERE/../scripts/source_entry.sh" transcription-pane/start.sh -- "$@"
  fi
fi
COMPANION_COMMIT="$("${OC_PY:-python3}" -I - "$HERE/.." 2>/dev/null <<'EOF'
import sys
sys.path.insert(0, sys.argv[1] + "/scripts")
try:
    from published_source import identity_from_file
    print((identity_from_file(sys.argv[1]) or {}).get("commit") or "")
except Exception:
    print("")
EOF
)"
NEXUS_COMMIT="${OPC_TARGET_NEXUS_COMMIT:-}"
STATE="$HOME/.local/state/opencode-companion"
PID="$STATE/transcription-pane.pid"
REG="$STATE/pane.registration.json"
LOG="$STATE/transcription-pane.log"
WITNESS="$HERE/../scripts/proc_witness.py"
PY="${OC_PY:-python3}"
mkdir -p "$STATE"

pid_alive() {  # pid -> true while it exists and is not a zombie or dead process
  local stat
  [ -n "${1:-}" ] && [[ "$1" =~ ^[0-9]+$ ]] && [ -r "/proc/$1/stat" ] || return 1
  IFS= read -r stat < "/proc/$1/stat" || return 1
  stat="${stat##*) }"
  set -- $stat
  [ "${1:-Z}" != Z ] && [ "${1:-Z}" != X ]
}
pane_pid() {  # the recorded pid: the pid file, else a present registration's own pid field
  local pid
  pid="$(cat "$PID" 2>/dev/null || true)"
  if [ -z "$pid" ] && [ -f "$REG" ]; then
    pid="$(sed -nE 's/.*"pid"[[:space:]]*:[[:space:]]*([0-9]+).*/\1/p' "$REG" 2>/dev/null | head -n 1)"
  fi
  printf '%s' "$pid"
}
running() {  # the pane is serving: a present registration's exact identity, else (legacy) a live pid file
  if [ -f "$REG" ]; then
    [ -f "$WITNESS" ] || return 1
    "$PY" "$WITNESS" verify --file "$REG" >/dev/null 2>&1
    return $?
  fi
  [ -f "$PID" ] || return 1
  pid_alive "$(cat "$PID" 2>/dev/null || true)"
}
start_server() {
  python3 "$HERE/../scripts/diagnostic_log.py" --trim "$LOG" || return $?
  # Spawn directly via Popen(close_fds=True, start_new_session=True) with zero external awk/pipe
  # helpers: server.py logs directly through timestamped DiagnosticLog (--log-file), inherits zero
  # caller FDs (e.g. Antigravity owner.lock), and strips caller session env vars via service_env.
  local host_launch="$HERE/../scripts/memory_cap_host.py"
  local -a server_cmd=(python3 "$HERE/server.py" --log-file "$LOG")
  if [ -n "$NEXUS_COMMIT" ]; then
    server_cmd+=(--nexus-commit "$NEXUS_COMMIT")
  fi
  local -a launch_cmd=(python3 "$host_launch" python3 "$HERE/../scripts/service_env.py" --service manager-app "${server_cmd[@]}")
  python3 - "$LOG" "$PID" "${launch_cmd[@]}" <<'EOF'
import subprocess, sys
log_path, pid_path, *cmd = sys.argv[1:]
with open(log_path, "ab") as log_fh:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        close_fds=True,
        start_new_session=True,
    )
with open(pid_path, "w", encoding="utf-8") as fh:
    fh.write(f"{proc.pid}\n")
EOF
  local new_pid
  new_pid=$(cat "$PID" 2>/dev/null || true)
  if [ -n "$new_pid" ] && [ -f "$WITNESS" ]; then
    "$PY" "$WITNESS" write --file "$REG" --service manager-app --pid "$new_pid" --port 9911 \
      --commit "${COMPANION_COMMIT:-}" --mode published ||
      echo "[pane] registration not written; status will fall back to the pid file" >&2
  fi
  sleep 1
  if running; then echo "started (pid $(pane_pid)): http://127.0.0.1:9911"; else echo "failed to start; see $LOG"; tail -5 "$LOG"; exit 1; fi
}

case "${1:-start}" in
  stop)
    if running; then kill "$(pane_pid)" && rm -f "$PID" "$REG" && echo "stopped"; else echo "not running"; rm -f "$PID" "$REG"; fi ;;
  status)
    if running; then echo "running (pid $(pane_pid)) on http://127.0.0.1:9911"; else echo "not running"; fi ;;
  start)
    if running; then echo "already running (pid $(pane_pid)) on http://127.0.0.1:9911"; exit 0; fi
    start_server ;;
  restart)
    shift
    python3 "$HERE/tools/pane_quiet.py" "$@" || exit $?
    # P5 §3.4: a restart checks the snapshot it is about to start before it stops the server; a start does not.
    python3 "$HERE/../scripts/service_env.py" --check --service manager-app || exit $?
    if running; then
      old="$(pane_pid)"; kill "$old"
      for _ in $(seq 1 50); do pid_alive "$old" || break; sleep 0.2; done
      if pid_alive "$old"; then echo "pid $old did not stop; nothing started"; exit 1; fi
      rm -f "$PID" "$REG"; echo "stopped (pid $old)"
    fi
    start_server
    ready_args=(--ready)
    [ -n "$COMPANION_COMMIT" ] && ready_args+=(--expect-companion "$COMPANION_COMMIT")
    [ -n "$NEXUS_COMMIT" ] && ready_args+=(--expect-nexus "$NEXUS_COMMIT")
    if python3 "$HERE/tools/pane_quiet.py" "${ready_args[@]}"; then
      echo "restarted at $(date '+%H:%M:%S') (companion ${COMPANION_COMMIT:0:8}, nexus ${NEXUS_COMMIT:0:8}): open pane tabs resync by themselves; reload the page only for browser-side changes"
    else
      echo "started, but http://127.0.0.1:9911 did not confirm expected source; see $LOG"; exit 1
    fi ;;
  *)
    echo "usage: $0 [start|stop|status|restart [--max SECONDS]]"; exit 2 ;;
esac
