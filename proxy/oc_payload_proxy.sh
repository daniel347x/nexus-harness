#!/usr/bin/env bash
# oc_payload_proxy.sh — start | stop | restart | status | log | tail the payload proxy.
# Detached state/logs live under $XDG_STATE_HOME/opencode-payload-proxy (default ~/.local/state).
# Restart shares the same SO_REUSEPORT-enabled listener/accept queue, then retires old acceptors;
# all accepted streams and pre-byte backoffs drain without a deadline. Only the first install over
# a legacy non-reuse-port listener is explicitly stop/start and may interrupt existing calls.
# Native retention runs only immediately before a restart's replacement, never on start/stop/ticks.
# Release is proved by the whole proxy task group and its exact listener, not by leader cmdline
# visibility; a failed replacement after a real stop is reported as DOWN, never as untouched.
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
listener_inodes() { { ss -Hltnpe "sport = :$PORT" | grep -oE 'ino:[0-9]+' | cut -d: -f2 | sort -un | tr '\n' ' '; } || true; }
listener_inodes_of() { { ss -Hltnpe "sport = :$PORT" | grep -E "pid=$1," | grep -oE 'ino:[0-9]+' | cut -d: -f2 | sort -un | tr '\n' ' '; } || true; }
port_holder() {
  local pids
  [[ -n "$(ss -Hltn -l "sport = :$PORT")" ]] || return 0
  pids="$( { listeners | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -un | tr '\n' ' '; } || true )"
  [[ -n "$pids" ]] || { printf 'an unattributed listener\n'; return 0; }
  printf '%s\n' "${pids% }"
}
tracked() { cat "$PIDF" "$DRAINF" 2>/dev/null | sort -un || true; }
# Incarnation release is read from the exact task group and the listener it
# shared, never from the cmdline: after the leader exits, its stat entry is a
# zombie and its cmdline is empty while its other tasks still hold the fd table.
proc_state() {  # pid -> "state starttime"; the start time identifies a reused pid
  local stat
  { [ -n "${1:-}" ] && [[ "$1" =~ ^[0-9]+$ ]] && [ -r "/proc/$1/stat" ]; } || return 1
  IFS= read -r stat < "/proc/$1/stat" || return 1
  stat="${stat##*) }"
  set -- $stat
  printf '%s %s\n' "${1:-Z}" "${20:-}"
}
live_tasks() {  # any non-zombie task still in this task group
  local task stat
  for task in "/proc/$1"/task/*/stat; do
    [ -r "$task" ] || continue
    IFS= read -r stat < "$task" || continue
    stat="${stat##*) }"
    set -- $stat
    [ "${1:-Z}" != Z ] && return 0
  done
  return 1
}
same_incarnation() {  # pid, start time observed before it was signalled
  local identity state started
  identity="$(proc_state "$1")" || return 1
  state="${identity%% *}"; started="${identity#* }"
  [ -z "${2:-}" ] || [ "$started" = "$2" ] || return 1
  [ "$state" != Z ] && return 0
  live_tasks "$1"
}
inode_present() {  # captured listener inodes still listening on the port?
  local current i
  [ -n "${1:-}" ] || return 1
  current=" $(listener_inodes) "
  for i in $1; do [[ "$current" == *" $i "* ]] && return 0; done
  return 1
}
wait_exit() {  # pid, start time, captured listener inodes of the same incarnation
  local p="$1" started="${2:-}" inodes="${3:-}"
  while same_incarnation "$p" "$started" || inode_present "$inodes"; do sleep .05; done
}

remember_drainer() {
  local p
  { cat "$DRAINF" 2>/dev/null || true; printf '%s\n' "$1"; } | sort -un > "$DRAINF.tmp"
  mv "$DRAINF.tmp" "$DRAINF"
  : > "$DRAINF.tmp"
  while read -r p; do if owned "$p"; then printf '%s\n' "$p" >> "$DRAINF.tmp"; fi; done < "$DRAINF"
  mv "$DRAINF.tmp" "$DRAINF"
}
stop_all() {
  local p pid_state started inodes i
  local -a pids=() stopped=() starts=()
  mapfile -t pids < <(tracked)
  inodes=""
  for p in "${pids[@]}"; do
    owned "$p" || continue
    pid_state=""; started=""
    read -r pid_state started < <(proc_state "$p") || true
    stopped+=("$p"); starts+=("$started")
    inodes+=" $(listener_inodes_of "$p")"
    kill -TERM "$p" 2>/dev/null || true
  done
  [[ -z "$inodes" ]] || inodes="$(printf '%s\n' $inodes | sort -un | tr '\n' ' ')"
  for i in "${!stopped[@]}"; do wait_exit "${stopped[i]}" "${starts[i]}" "$inodes"; done
  rm -f "$PIDF" "$DRAINF"
}
collect_before_restart() {
  python3 "$HERE/stream_observation.py" --collect-before-restart || echo '[proxy] native retention unavailable · observation only' >&2
}
launch() {
  local ready rc before
  local -a handoff=()
  [[ -n "${old:-}" ]] && handoff=(--handoff-pid "$old")
  before="$(listener_inodes)"
  ready=$(mktemp "$STATE/proxy-ready.XXXXXX")
  OC_PROXY_READY_FILE="$ready" setsid nohup python3 "$HERE/../scripts/memory_cap_host.py" \
    python3 "$HERE/oc_payload_proxy.py" --port "$PORT" "${handoff[@]}" \
    9>&- </dev/null >>"$LOGF" 2>&1 &
  NEW=$!
  while alive "$NEW"; do
    # Positive exact readiness: the witness names exactly this pid, that pid owns
    # a listener on this exact port, and a handoff successor joined the
    # incumbent's exact kernel socket rather than a second accept queue.
    if [[ "$(cat "$ready" 2>/dev/null)" == "$NEW" ]] && listening "$NEW" &&
       { [[ -z "${old:-}" ]] || [[ "$(listener_inodes)" == "$before" ]]; }; then
      rm -f "$ready"; return 0
    fi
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
    mode="$1"; old="$(cat "$PIDF" 2>/dev/null || true)"; stopped_old=""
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
    if [[ -z "$old" ]] && [[ "$(ss -Hltn -l "sport = :$PORT")" != "" ]]; then
      echo "listener on :$PORT is not a tracked proxy; nothing started or stopped ($(port_holder))"; exit 1
    fi
    if [[ -n "$old" ]]; then printf '%s\n' "$old" > "$PIDF"; fi
    [[ "$mode" != restart ]] || collect_before_restart
    rc=0; launch || rc=$?
    path="started"
    if (( rc == 98 )) && [[ -n "$old" ]] && listening "$old"; then
      # The one installing transition cannot share a legacy listener. Its failed
      # newcomer bound no listener and constructed no observer. The old owner is
      # only replaced after its whole task group and exact listener released.
      for p in "${old_listeners[@]}"; do remember_drainer "$p"; done
      stopped_old="$old"
      stop_all
      old=""
      held="$(port_holder)"
      if [[ -n "$held" ]]; then
        echo "FAILED to replace pid $stopped_old: :$PORT is still held by $held after stopping it; the proxy is DOWN; see $LOGF"
        exit 1
      fi
      [[ "$mode" != restart ]] || collect_before_restart
      rc=0; launch || rc=$?
      path="legacy stop/start; replaced pid $stopped_old"
    elif (( rc == 0 )) && [[ -n "$old" ]]; then
      printf '%s\n' "$NEW" > "$PIDF"
      for p in "${old_listeners[@]}"; do remember_drainer "$p"; owned "$p" && kill -TERM "$p" 2>/dev/null || true; done
      for p in "${old_listeners[@]}"; do while owned "$p" && listening "$p"; do sleep .05; done; done
      path="handoff; draining ${old_listeners[*]}"
    fi
    if (( rc != 0 )); then
      if [[ -n "$stopped_old" ]]; then
        held="$(port_holder)"
        echo "FAILED to start a replacement after stopping pid $stopped_old; the proxy is DOWN on :$PORT${held:+ (still held by $held)}; see $LOGF"
      else
        echo "FAILED to start a new instance; see $LOGF (existing processes were not replaced)"
      fi
      exit "$rc"
    fi
    printf '%s\n' "$NEW" > "$PIDF"
    echo "$path: running (pid $NEW) on http://127.0.0.1:$PORT  log: $LOGF" ;;
  stop)
    stop_all
    held="$(port_holder)"
    if [[ -n "$held" ]]; then
      echo "stopped tracked proxies; :$PORT is still held by $held (not stopped)"; exit 1
    fi
    echo "stopped (all tracked calls drained)" ;;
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
