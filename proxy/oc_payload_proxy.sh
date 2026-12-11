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
# Unbound-checkout prelude: production proxy code always runs from the bound published snapshot. The ONE shared
# prelude owns the route: a checkout, a checkout_local manifest or a restart's requested refresh re-enters through
# the source seam; a bound snapshot runs in place.
OPC_PRELUDE_SCRIPT=proxy/oc_payload_proxy.sh
OPC_PRELUDE_REFRESH=0
if [ "${1:-status}" = "restart" ]; then OPC_PRELUDE_REFRESH=1; fi
OPC_PRELUDE_SKIP=0
if [ -f "$HERE/../scripts/_published_source_prelude.sh" ]; then
  source "$HERE/../scripts/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$HERE/../scripts/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$HERE/../scripts/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/opencode-payload-proxy"
PIDF="$STATE/proxy.pid"; DRAINF="$STATE/proxy.draining.pid"; REGF="$STATE/proxy.registration.json"
LOGF="$STATE/proxy.log"; PORT="${OC_PROXY_PORT:-4097}"
_witness_py="${OC_PY:-python3}"
_witness_script="$HERE/../scripts/proc_witness.py"
mkdir -p "$STATE"

# The canonical checkout this snapshot belongs to and this snapshot's own commit: a bound proxy may own the
# canonical checkout's process (the first upgrade) or any materialized runtime-store snapshot's, whatever commit
# that predecessor started on. The identity is read through the one published-source contract (no wrapper-owned
# JSON parser); an unbound checkout has none and falls back to this tree.
_manifest_value() {  # field name -> this snapshot's published identity value, "" when unbound
  "${OC_PY:-python3}" -I - "$HERE/.." "$1" 2>/dev/null <<'PY' || true
import sys
sys.path.insert(0, sys.argv[1] + "/scripts")
try:
    from published_source import identity_from_file
    identity = identity_from_file(sys.argv[1]) or {}
except Exception:
    identity = {}
print(identity.get(sys.argv[2]) or "")
PY
}
CANONICAL_CHECKOUT="$(_manifest_value checkout)"
BOUND_COMMIT="$(_manifest_value commit)"
[[ "$BOUND_COMMIT" =~ ^[0-9a-f]{40}$ ]] || BOUND_COMMIT=""
[ -n "$CANONICAL_CHECKOUT" ] || CANONICAL_CHECKOUT="$(cd -- "$HERE/.." && pwd)"
CANONICAL_PROXY="$CANONICAL_CHECKOUT/proxy/oc_payload_proxy.py"
_RUNTIME_PROXY_RE='^/var/lib/opencode-companion/runtime/opencode-companion/[0-9a-f]{40}/proxy/oc_payload_proxy\.py$'

alive() {  # pid -> true while it exists and is not a zombie or dead process
  local state
  state="$(proc_state "${1:-}")" || return 1
  [ "${state%% *}" != Z ] && [ "${state%% *}" != X ]
}
owned() {
  alive "${1:-}" || return 1
  local -a args=()
  local i
  mapfile -d '' -t args < "/proc/$1/cmdline" 2>/dev/null || return 1
  for ((i=0; i<${#args[@]}-2; i++)); do
    if [[ "${args[i]}" == "$CANONICAL_PROXY" || "${args[i]}" =~ $_RUNTIME_PROXY_RE ]] &&
       [[ "${args[i+1]}" == --port && "${args[i+2]}" == "$PORT" ]]; then
      return 0
    fi
  done
  return 1
}
# Listener ownership is read from the kernel's socket inodes, never from a PID printed inside `ss` text: a process
# is listening when one of its open socket fds is an inode the port's listening socket currently reports.
listener_inodes() { { ss -Hltnpe "sport = :$PORT" | grep -oE 'ino:[0-9]+' | cut -d: -f2 | sort -un | tr '\n' ' '; } || true; }
listener_inodes_of() {  # pid -> this process's open inodes that are listening on $PORT now
  local fd target wanted out=""
  [ -n "${1:-}" ] && [[ "$1" =~ ^[0-9]+$ ]] || return 0
  wanted=" $(listener_inodes) "
  [ -n "${wanted// /}" ] || return 0
  for fd in "/proc/$1"/fd/*; do
    [ -r "$fd" ] || continue
    target="$(readlink "$fd" 2>/dev/null)" || continue
    [[ "$target" =~ ^socket:\[([0-9]+)\]$ ]] || continue
    if [[ "$wanted" == *" ${BASH_REMATCH[1]} "* ]]; then out+="${BASH_REMATCH[1]} "; fi
  done
  printf '%s' "$out"
}
listening() { [ -n "$(listener_inodes_of "${1:-}")" ]; }
listener_pids() {  # every live process whose open fd is a current listener inode of $PORT
  local fd target pid inodes seen=" "
  inodes=" $(listener_inodes) "
  [ -n "${inodes// /}" ] || return 0
  for fd in /proc/[0-9]*/fd/*; do
    [ -r "$fd" ] || continue
    target="$(readlink "$fd" 2>/dev/null)" || continue
    [[ "$target" =~ ^socket:\[([0-9]+)\]$ ]] || continue
    [[ "$inodes" == *" ${BASH_REMATCH[1]} "* ]] || continue
    pid="${fd#/proc/}"; pid="${pid%%/*}"
    if [[ "$seen" != *" $pid "* ]]; then seen+="$pid "; printf '%s\n' "$pid"; fi
  done
}
port_holder() {
  local pids
  [[ -n "$(listener_inodes)" ]] || return 0
  pids="$( { listener_pids | sort -un | tr '\n' ' '; } || true )"
  [[ -n "${pids// /}" ]] || { printf 'an unattributed listener\n'; return 0; }
  printf '%s\n' "${pids% }"
}
tracked() { cat "$PIDF" "$DRAINF" 2>/dev/null | sort -un || true; }
registration_ok() {  # the registration beside the pid file names a live process of this exact recorded identity
  [ -f "$REGF" ] || return 1
  [ -f "$_witness_script" ] || return 1
  "$_witness_py" "$_witness_script" verify --file "$REGF" >/dev/null 2>&1
}
write_registration() {  # pid -> publish this snapshot's service-runtime/1 witness beside the pid file
  [ -f "$_witness_script" ] || return 0
  "$_witness_py" "$_witness_script" write --file "$REGF" --service payload-proxy --pid "$1" \
    --port "$PORT" --commit "${BOUND_COMMIT:-}" --mode published ||
    echo "[proxy] registration not written; status will fall back to its cmdline check" >&2
}
# Honest activation readback: GET /_proxy/status must answer as the exact new pid and, inside a bound snapshot,
# report that snapshot's own commit. Draining predecessors keep their own startup source and are reported apart.
verify_restart_source() {  # pid, expected commit ("" when unbound) -> observed commit on stdout
  python3 - "$PORT" "$1" "${2:-}" <<'PY'
import json, sys, time, urllib.request

port, want_pid, want_commit = sys.argv[1], sys.argv[2], sys.argv[3]
problem = "no answer from GET /_proxy/status"
for _ in range(40):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/_proxy/status", timeout=5) as response:
            data = json.load(response)
        break
    except Exception as exc:  # the endpoint may still be coming up; report the last failure verbatim
        problem = f"GET /_proxy/status failed: {exc}"
        time.sleep(0.1)
else:
    print(f"FAILED source readback on :{port}: {problem}", file=sys.stderr)
    raise SystemExit(1)
pid = data.get("pid")
source = data.get("source") if isinstance(data.get("source"), dict) else {}
commit = source.get("commit")
if str(pid) != want_pid:
    print(f"FAILED source readback on :{port}: answered by pid {pid!r}, expected {want_pid}", file=sys.stderr)
    raise SystemExit(1)
if want_commit and commit != want_commit:
    print(f"FAILED source readback on :{port}: pid {want_pid} reports source.commit {commit!r}, expected {want_commit}",
          file=sys.stderr)
    raise SystemExit(1)
print(commit or "")
PY
}
draining_pids() {  # tracked predecessors still finishing admitted calls, apart from the accepting successor
  local p out=""
  while read -r p; do
    owned "$p" && out+="$p "
  done < <(cat "$DRAINF" 2>/dev/null || true)
  printf '%s' "${out% }"
}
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
  rm -f "$PIDF" "$DRAINF" "$REGF"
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
    python3 "$HERE/../scripts/service_env.py" --service payload-proxy \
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
    if [[ "$mode" == restart ]]; then
      # P5 §3.4: a restart checks the snapshot it is about to start before it stops anything; a start does not.
      python3 "$HERE/../scripts/service_env.py" --check --service payload-proxy || exit $?
    fi
    # A present registration is the identity authority: when it does not verify as the live recorded process
    # (dead, reused, zombie or another boot) the pid file is not trusted; status never deletes it, and neither do we.
    if [ -f "$REGF" ]; then
      registration_ok || old=""
    fi
    if ! owned "$old" || ! listening "$old"; then
      owned "$old" && remember_drainer "$old"
      old=""
    fi
    old_listeners=()
    while read -r p; do
      if owned "$p"; then old_listeners+=("$p"); [[ -n "$old" ]] || old="$p"; fi
    done < <(listener_pids)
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
    write_registration "$NEW"
    echo "$path: running (pid $NEW) on http://127.0.0.1:$PORT  log: $LOGF"
    if [[ "$mode" == restart ]]; then
      observed="$(verify_restart_source "$NEW" "$BOUND_COMMIT")" || {
        echo "FAILED source readback on :$PORT for pid $NEW; see $LOGF" >&2
        exit 1
      }
      draining="$(draining_pids)"
      echo "successor source ${observed:-unbound} (pid $NEW); draining ${draining:-none}; predecessors keep their startup source"
    fi ;;
  stop)
    stop_all
    held="$(port_holder)"
    if [[ -n "$held" ]]; then
      echo "stopped tracked proxies; :$PORT is still held by $held (not stopped)"; exit 1
    fi
    echo "stopped (all tracked calls drained)" ;;
  status)
    current="$(cat "$PIDF" 2>/dev/null || true)"
    if [ -f "$REGF" ]; then
      if registration_ok; then echo "running (pid $current) on :$PORT"; else echo "NOT running"; fi
    elif owned "$current"; then echo "running (pid $current) on :$PORT"; else echo "NOT running"; fi
    while read -r p; do owned "$p" && echo "draining (pid $p)" || true; done < <(cat "$DRAINF" 2>/dev/null || true)
    inodes="$(listener_inodes)"
    [ -z "${inodes// /}" ] || echo "listener inodes on :$PORT: $inodes"
    if [ -f "$STATE/requests.jsonl" ]; then echo "requests logged: $(wc -l < "$STATE/requests.jsonl")  ($STATE/requests.jsonl)"; fi ;;
  log) tail -n "${2:-20}" "$STATE/requests.jsonl" 2>/dev/null || echo "no requests yet" ;;
  tail) tail -n "${2:-30}" "$LOGF" ;;
  *) echo "usage: $0 start|stop|restart|status|log [N]|tail [N]"; exit 2 ;;
esac
