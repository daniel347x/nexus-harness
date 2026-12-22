#!/usr/bin/env bash
# oc_payload_proxy.sh — thin installer and systemd controller for oc-payload-proxy.service.
#
# Commands:
#   install [--unit-dir DIR] [--no-systemctl] [--systemctl BIN]
#                                               Write oc-payload-proxy.service (sudo -n tee + chmod 0644 by default; ordinary write with --unit-dir) and enable it via sudo -n systemctl.
#   start | stop | restart (cold)               Delegate to sudo -n systemctl oc-payload-proxy.service.
#   status                                      systemctl status (unprivileged read) + supervisor.json + I-9.
#   reload                                      Warm handoff via sudo -n systemctl reload; report systemd + supervisor.json + I-9.
#   The acting verbs (install, start, stop, restart, reload) run `sudo -n` because writing /etc/systemd/system
#   and acting on system systemd require privilege from the service user ([ap:KHJSJP]); the reads (show, status)
#   stay unprivileged, and --unit-dir stays an ordinary write by the calling user. --systemctl BIN swaps
#   the systemctl binary only.
#   log [N]                                     Tail the request summary log.
#   tail [N]                                    Show recent journalctl lines for oc-payload-proxy.service.
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UNIT="oc-payload-proxy.service"

OPC_PRELUDE_SCRIPT=proxy/oc_payload_proxy.sh
OPC_PRELUDE_REFRESH=0
OPC_PRELUDE_SKIP=0
case "${1:-status}" in
  restart|reload) OPC_PRELUDE_REFRESH=1 ;;
esac
for _arg in "$@"; do
  case "$_arg" in
    --unit-dir|--no-systemctl|--systemctl|--state-dir|-h|--help)
      OPC_PRELUDE_SKIP=1
      OPC_PRELUDE_REFRESH=0
      break
      ;;
  esac
done
if [ -f "$HERE/../scripts/_published_source_prelude.sh" ]; then
  source "$HERE/../scripts/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$HERE/../scripts/source_entry.sh" --read-mode 2>/dev/null)"; then
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$HERE/../scripts/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi

STATE="$HOME/.local/state/opencode-payload-proxy"
PROXY_PY="$HERE/oc_payload_proxy.py"

_read_invocation_id() {
  local ctl="$1"
  local out
  if out="$("$ctl" show -p InvocationID --value "$UNIT" 2>/dev/null)"; then
    printf '%s' "$out" | tr -d '\r\n'
  fi
}

_resolve_unit_fields() {
  python3 - "$HERE/.." <<'PY'
import os, pwd, sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(repo / "scripts"))
import native_surface
import published_source

pw = pwd.getpwuid(os.getuid())
user = pw.pw_name
home = pw.pw_dir.strip()
if not user or not home or not home.startswith("/"):
    raise SystemExit("invalid OS passwd entry for systemd unit")
base_posix = native_surface.path_config()["base_posix_path"]
ordered = []
for part in (f"{home}/.local/bin", f"{home}/.opencode/bin", *base_posix):
    if part not in ordered:
        ordered.append(part)
path_val = os.pathsep.join(ordered)
mem_host = str(published_source.stable_entry("scripts/memory_cap_host.py", origin=repo / "proxy" / "oc_payload_proxy.sh"))
proxy_entry = str(published_source.stable_entry("proxy/oc_payload_proxy.py", origin=repo / "proxy" / "oc_payload_proxy.sh"))
for value in (user, home, path_val, mem_host, proxy_entry):
    print(value)
PY
}

cmd_install() {
  local unit_dir="/etc/systemd/system"
  local custom_unit_dir=0
  local run_systemctl=1
  local ctl="systemctl"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --unit-dir)
        [ "$#" -ge 2 ] || { echo "install: --unit-dir requires a directory" >&2; exit 2; }
        unit_dir="$2"; custom_unit_dir=1; shift 2 ;;
      --no-systemctl)
        run_systemctl=0; shift ;;
      --systemctl)
        [ "$#" -ge 2 ] || { echo "install: --systemctl requires a path" >&2; exit 2; }
        ctl="$2"; shift 2 ;;
      *)
        echo "install: unknown option: $1" >&2; exit 2 ;;
    esac
  done

  local -a fields=()
  mapfile -t fields < <(_resolve_unit_fields)
  [ "${#fields[@]}" -eq 5 ] || { echo "install: failed to resolve systemd unit identity" >&2; exit 1; }
  local unit_user="${fields[0]}"
  local unit_home="${fields[1]}"
  local unit_path="${fields[2]}"
  local mem_host="${fields[3]}"
  local proxy_entry="${fields[4]}"

  local unit_text
  unit_text="$(cat <<EOF
[Unit]
Description=OpenCode local payload proxy
After=network.target

[Service]
Type=notify-reload
ReloadSignal=SIGHUP
NotifyAccess=main
KillMode=control-group
Restart=on-failure
TimeoutStartSec=infinity
TimeoutStopSec=infinity
User=${unit_user}
Environment=HOME=${unit_home}
Environment=PATH=${unit_path}
ExecStart=/usr/bin/python3 ${mem_host} /usr/bin/python3 ${proxy_entry} supervise

[Install]
WantedBy=multi-user.target
EOF
)"

  if [ "$custom_unit_dir" -eq 1 ]; then
    mkdir -p "$unit_dir"
    printf '%s\n' "$unit_text" > "$unit_dir/$UNIT"
  else
    printf '%s\n' "$unit_text" | sudo -n tee "$unit_dir/$UNIT" >/dev/null
    sudo -n chmod 0644 "$unit_dir/$UNIT"
  fi

  if [ "$run_systemctl" -eq 1 ]; then
    sudo -n "$ctl" daemon-reload
    sudo -n "$ctl" enable "$UNIT"
  fi
  echo "installed $unit_dir/$UNIT"
}

cmd_reload() {
  local state_dir="$STATE"
  local ctl="systemctl"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --state-dir)
        [ "$#" -ge 2 ] || { echo "reload: --state-dir requires a path" >&2; exit 2; }
        state_dir="$2"; shift 2 ;;
      --systemctl)
        [ "$#" -ge 2 ] || { echo "reload: --systemctl requires a path" >&2; exit 2; }
        ctl="$2"; shift 2 ;;
      *)
        echo "reload: unknown option: $1" >&2; exit 2 ;;
    esac
  done

  local s0 rec0_json reload_rc reload_detail s1
  s0="$(_read_invocation_id "$ctl")"
  rec0_json=""
  if [ -n "$s0" ] && [ -f "$state_dir/supervisor.json" ]; then
    rec0_json="$(python3 - "$state_dir" "$s0" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1]) / "supervisor.json"
inv = sys.argv[2]
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except (OSError, ValueError):
    data = None
if isinstance(data, dict) and data.get("invocation_id") == inv:
    print(json.dumps(data, separators=(",", ":")))
PY
)"
  fi

  reload_rc=0
  reload_detail=""
  reload_detail="$(sudo -n "$ctl" reload "$UNIT" 2>&1)" || reload_rc=$?
  s1="$(_read_invocation_id "$ctl")"

  python3 "$PROXY_PY" report-reload \
    --state-dir "$state_dir" \
    --invocation-before "$s0" \
    --record-before-json "$rec0_json" \
    --reload-rc "$reload_rc" \
    --reload-detail "$reload_detail" \
    --invocation-after "$s1"
}

cmd_status() {
  local state_dir="$STATE"
  local ctl="systemctl"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --state-dir)
        [ "$#" -ge 2 ] || { echo "status: --state-dir requires a path" >&2; exit 2; }
        state_dir="$2"; shift 2 ;;
      --systemctl)
        [ "$#" -ge 2 ] || { echo "status: --systemctl requires a path" >&2; exit 2; }
        ctl="$2"; shift 2 ;;
      *)
        echo "status: unknown option: $1" >&2; exit 2 ;;
    esac
  done
  "$ctl" status "$UNIT" --no-pager || true
  local inv
  inv="$(_read_invocation_id "$ctl")"
  python3 "$PROXY_PY" report-status --state-dir "$state_dir" --invocation-id "$inv" || true
}

cmd_simple_ctl() {
  local verb="$1"
  shift
  local ctl="systemctl"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --systemctl)
        [ "$#" -ge 2 ] || { echo "$verb: --systemctl requires a path" >&2; exit 2; }
        ctl="$2"; shift 2 ;;
      *)
        echo "$verb: unknown option: $1" >&2; exit 2 ;;
    esac
  done
  sudo -n "$ctl" "$verb" "$UNIT"
}

case "${1:-status}" in
  install)
    shift
    cmd_install "$@"
    ;;
  start|stop|restart)
    verb="$1"
    shift
    cmd_simple_ctl "$verb" "$@"
    ;;
  reload)
    shift
    cmd_reload "$@"
    ;;
  status)
    shift
    cmd_status "$@"
    ;;
  log)
    tail -n "${2:-20}" "$STATE/requests.jsonl"
    ;;
  tail)
    journalctl -u "$UNIT" -n "${2:-30}" --no-pager
    ;;
  -h|--help)
    echo "usage: $0 install|start|stop|restart|reload|status|log [N]|tail [N]"
    ;;
  *)
    echo "usage: $0 install|start|stop|restart|reload|status|log [N]|tail [N]" >&2
    exit 2
    ;;
esac
