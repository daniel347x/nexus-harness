#!/usr/bin/env bash
# oc_payload_proxy.sh — start | stop | restart | status | log | tail the payload proxy.
# Detached state/logs live under $XDG_STATE_HOME/opencode-payload-proxy (default ~/.local/state).
# Restart shares the same SO_REUSEPORT-enabled listener/accept queue, then retires old acceptors;
# all accepted streams and pre-byte backoffs drain without a deadline. Only the first install over
# a legacy non-reuse-port listener is explicitly stop/start and may interrupt existing calls.
# Native retention runs only immediately before a restart's replacement, never on start/stop/ticks.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/opencode-payload-proxy"
PIDF="$STATE/proxy.pid"; DRAINF="$STATE/proxy.draining.pid"; LOGF="$STATE/proxy.log"; PORT="${OC_PROXY_PORT:-4097}"
mkdir -p "$STATE"

alive() {
  [[ "${1:-}" =~ ^[0-9]+$ ]] && kill -0 "$1" 2>/dev/null &&
    [ "$(awk '{print $3}' "/proc/$1/stat" 2>/dev/null)" != Z ]
}
owned() {
  alive "${1:-}" || return 1
  local -a args=()
  local i
  mapfile -d '' -t args < "/proc/$1/cmdline" 2>/dev/null || return 1
  for ((i=0; i<${#args[@]}-2; i++)); do
    if [[ "${args[i]}" == "$HERE/oc_payload_proxy.py" && "${args[i+1]}" == --port && "${args[i+2]}" == "$PORT" ]]; then
      return 0
    fi
  done
  return 1
}
listeners() { ss -ltnp "sport = :$PORT"; }
listening() { listeners | grep -q "pid=$1,"; }
tracked() { cat "$PIDF" "$DRAINF" 2>/dev/null | sort -un || true; }
wait_exit() { while owned "$1"; do sleep .05; done; }
remember_drainer() {
  local p
  { cat "$DRAINF" 2>/dev/null || true; printf '%s\n' "$1"; } | sort -un > "$DRAINF.tmp"
  mv "$DRAINF.tmp" "$DRAINF"
  : > "$DRAINF.tmp"
  while read -r p; do if owned "$p"; then printf '%s\n' "$p" >> "$DRAINF.tmp"; fi; done < "$DRAINF"
  mv "$DRAINF.tmp" "$DRAINF"
}
stop_all() {
  local p
  local -a pids=()
  mapfile -t pids < <(tracked)
  for p in "${pids[@]}"; do owned "$p" && kill -TERM "$p" 2>/dev/null || true; done
  for p in "${pids[@]}"; do wait_exit "$p"; done
  rm -f "$PIDF" "$DRAINF"
}
collect_before_restart() {
  python3 "$HERE/stream_observation.py" --collect-before-restart || echo '[proxy] native retention unavailable · observation only' >&2
}
launch() {
  local ready rc
  local -a handoff=()
  [[ -n "${old:-}" ]] && handoff=(--handoff-pid "$old")
  ready=$(mktemp "$STATE/proxy-ready.XXXXXX")
  OC_PROXY_READY_FILE="$ready" setsid nohup python3 "$HERE/oc_payload_proxy.py" --port "$PORT" "${handoff[@]}" \
    9>&- </dev/null >>"$LOGF" 2>&1 &
  NEW=$!
  while alive "$NEW"; do
    if [[ "$(cat "$ready")" == "$NEW" ]] && listening "$NEW"; then rm -f "$ready"; return 0; fi
    sleep .05
  done
  rc=0; wait "$NEW" || rc=$?
  rm -f "$ready"
  (( rc != 0 )) || rc=1
  return "$rc"
}

# Serialize lifecycle metadata, never sessions; detached children close FD 9.
# Read-only status stays available while stop waits for a long accepted call.
case "${1:-status}" in start|restart|stop) exec 9>"$STATE/proxy.control.lock"; flock 9 ;; esac
case "${1:-status}" in
  start|restart)
    mode="$1"; old="$(cat "$PIDF" 2>/dev/null || true)"
    if ! owned "$old" || ! listening "$old"; then
      owned "$old" && remember_drainer "$old"
      old=""
    fi
    old_listeners=()
    while read -r p; do
      if owned "$p"; then old_listeners+=("$p"); [[ -n "$old" ]] || old="$p"; fi
    done < <(listeners | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -un)
    if [[ "$mode" == start && -n "$old" ]]; then
      printf '%s\n' "$old" > "$PIDF"; echo "already running (pid $old) on :$PORT"; exit 0
    fi
    if [[ -z "$old" ]] && [[ "$(ss -Hltn "sport = :$PORT")" != "" ]]; then
      echo "listener on :$PORT is not a tracked proxy; nothing started or stopped"; exit 1
    fi
    if [[ -n "$old" ]]; then printf '%s\n' "$old" > "$PIDF"; fi
    [[ "$mode" != restart ]] || collect_before_restart
    rc=0; launch || rc=$?
    path="started"
    if (( rc == 98 )) && [[ -n "$old" ]] && listening "$old"; then
      # The one installing transition cannot share a legacy listener. Its failed
      # newcomer bound no listener and constructed no observer.
      for p in "${old_listeners[@]}"; do remember_drainer "$p"; done
      stop_all
      old=""
      [[ "$mode" != restart ]] || collect_before_restart
      rc=0; launch || rc=$?
      path="legacy stop/start"
    elif (( rc == 0 )) && [[ -n "$old" ]]; then
      printf '%s\n' "$NEW" > "$PIDF"
      for p in "${old_listeners[@]}"; do remember_drainer "$p"; owned "$p" && kill -TERM "$p" 2>/dev/null || true; done
      for p in "${old_listeners[@]}"; do while owned "$p" && listening "$p"; do sleep .05; done; done
      path="handoff; draining ${old_listeners[*]}"
    fi
    if (( rc != 0 )); then echo "FAILED to start a new instance; see $LOGF (existing processes were not replaced)"; exit "$rc"; fi
    printf '%s\n' "$NEW" > "$PIDF"
    echo "$path: running (pid $NEW) on http://127.0.0.1:$PORT  log: $LOGF" ;;
  stop) stop_all; echo "stopped (all tracked calls drained)" ;;
  status)
    current="$(cat "$PIDF" 2>/dev/null || true)"
    if owned "$current"; then echo "running (pid $current) on :$PORT"; else echo "NOT running"; fi
    while read -r p; do owned "$p" && echo "draining (pid $p)" || true; done < <(cat "$DRAINF" 2>/dev/null || true)
    listeners
    if [ -f "$STATE/requests.jsonl" ]; then echo "requests logged: $(wc -l < "$STATE/requests.jsonl")  ($STATE/requests.jsonl)"; fi ;;
  log) tail -n "${2:-20}" "$STATE/requests.jsonl" 2>/dev/null || echo "no requests yet" ;;
  tail) tail -n "${2:-30}" "$LOGF" ;;
  *) echo "usage: $0 start|stop|restart|status|log [N]|tail [N]"; exit 2 ;;
esac
