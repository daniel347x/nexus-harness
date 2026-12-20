#!/usr/bin/env bash
# Bring every Engine Room service back after a reboot through its real owner, synchronously.
# Starts systemd units (oc-engine.service, oc-manager-app.service, oc-payload-proxy.service),
# OpenCode's native daemon (service start + one GET /api/info), the Claude host (claude_host.sh start,
# synchronous on its ready pipe), one Windows Workflowy daemon start request under pwsh.exe, and
# oc-standing-recover.service. Reports each answer and starts no Manager.
# At Windows sign-in: scripts/windows/start_after_reboot_task.ps1 (-Install, -Enable).
set -u
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OPC_PRELUDE_SCRIPT=scripts/start_after_reboot.sh
OPC_PRELUDE_REFRESH=0
OPC_PRELUDE_SKIP=0
if [ -f "$HERE/_published_source_prelude.sh" ]; then
  source "$HERE/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$HERE/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$HERE/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi

# Install the canonical phone remote-access policy when missing, before oc-manager-app.service reads it.
PANE_REMOTE="$HOME/.config/opencode-companion/pane-remote.json"
if [ ! -e "$PANE_REMOTE" ] && [ -f "$HERE/../config/pane-remote.json" ]; then
  mkdir -p "$HOME/.config/opencode-companion" && install -m 600 "$HERE/../config/pane-remote.json" "$PANE_REMOTE" &&
    echo "Phone access: installed pane-remote.json from the repository"
fi

# 1. Systemd-owned services (synchronous Type=notify start jobs).
if sudo -n systemctl start oc-engine.service oc-manager-app.service oc-payload-proxy.service; then
  echo "Systemd services: started (oc-engine.service oc-manager-app.service oc-payload-proxy.service)"
else
  echo "Systemd services: systemctl start failed (exit $?)" >&2
fi

# 2. OpenCode native daemon: service start under service_env, then one GET /api/info.
OPENCODE_BIN="$HOME/.opencode/bin/opencode"
[ -x "$OPENCODE_BIN" ] || OPENCODE_BIN="$(command -v opencode || true)"
if [ -n "$OPENCODE_BIN" ]; then
  if python3 "$HERE/memory_cap_host.py" python3 "$HERE/service_env.py" --service opencode \
      "$OPENCODE_BIN" service start; then
    if OPENCODE_INFO="$(python3 -c 'import json, sys; sys.path.insert(0, sys.argv[1]); from oc_client import oc_info; print(json.dumps(oc_info(), ensure_ascii=False))' "$HERE")"; then
      echo "OpenCode service: started (/api/info: $OPENCODE_INFO)"
    else
      echo "OpenCode service: started, but GET /api/info failed (exit $?)" >&2
    fi
  else
    echo "OpenCode service: '$OPENCODE_BIN service start' failed (exit $?)" >&2
  fi
else
  echo "OpenCode service: no opencode binary at ~/.opencode/bin or on PATH" >&2
fi

# 3. Claude host: synchronous kind='start' operation answering from its ready pipe.
if HOST_OUT="$(bash "$HERE/claude_host.sh" start)"; then
  echo "Claude host: started ($HOST_OUT)"
else
  echo "Claude host: start failed (exit $?)" >&2
fi

# 4. Windows Workflowy daemon: one synchronous start request reporting its exit status (never polled).
NEXUS_START="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/scripts/Start-WorkflowyNexusDaemon.ps1"
if command -v pwsh.exe >/dev/null && command -v wslpath >/dev/null && [ -f "$NEXUS_START" ] &&
   WINDOWS_START="$(wslpath -w "$NEXUS_START")"; then
  if pwsh.exe -NoProfile -File "$WINDOWS_START" </dev/null; then
    echo "Workflowy daemon: start request exited 0"
  else
    echo "Workflowy daemon: start request exited $?" >&2
  fi
else
  echo "Workflowy daemon: start request unavailable (pwsh.exe, wslpath, or $NEXUS_START)" >&2
fi

# 5. Standing roles recovery through its attested systemd unit (starts no Manager).
if sudo -n systemctl start oc-standing-recover.service; then
  echo "Standing recovery: oc-standing-recover.service started"
else
  echo "Standing recovery: systemctl start oc-standing-recover.service failed (exit $?)" >&2
fi
