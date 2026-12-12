#!/usr/bin/env bash
# Bring everything back after a computer restart: the payload proxy (127.0.0.1:4097, in front of every
# OpenCode model provider), the OpenCode service (127.0.0.1:4096), the Manager App (127.0.0.1:9911) and the
# Claude host behind its Claude Manager view, then the standing agents. Nothing in WSL starts these at boot; only
# the systemd user timers and cloudflared start themselves.
# The Windows Workflowy daemon uses the selected installation's maintained Start under pwsh when dark. Runs from any folder.
# From PowerShell:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/start_after_reboot.sh"
# At Windows sign-in, by itself: the logon task scripts/windows/start_after_reboot_task.ps1 (-Install, -Enable).
# Judges each server by its port, not its pid file: after a reboot a stale pid can belong to another process.
# Claude health gets at most 90 s of observation, with progress: an alive startup is not a failed start.
# This observation never stops/restarts a host or prevents the remaining recovery steps.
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
# The proxy, the OpenCode service and the standing call build their own environments at their own start lines: no
# name of the caller's session (an agent's shell may run this) reaches them, and none is copied here.

up() { curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$1/"; }

# The Workflowy daemon (Windows side, port 8766 as WSL sees it). Start owns selected-installation/process identity;
# an already-answering port is only a no-op, not proof of selection. No private connector command is read or run.
# This retires this block's implicit connector launch, not the TypingMind bridge or its separately owned settings.
WIN_HOST="$(ip route show default 2>/dev/null | awk '{print $3; exit}')"
daemon_up() { [ -n "$WIN_HOST" ] && curl -s -o /dev/null --max-time 3 "http://$WIN_HOST:8766/"; }
NEXUS_START="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/scripts/Start-WorkflowyNexusDaemon.ps1"
if daemon_up; then echo "Workflowy daemon: reachable ($WIN_HOST:8766)"
elif command -v pwsh.exe >/dev/null && command -v wslpath >/dev/null && [ -f "$NEXUS_START" ] &&
     WINDOWS_START="$(wslpath -w "$NEXUS_START")"; then
  echo "Workflowy daemon: dark; requesting selected Start under pwsh"
  # Direct argv (not a PowerShell command string) preserves path quoting across WSL interop. Start continues
  # independently after this script's existing observation; nothing here cancels or deadlines daemon work.
  (pwsh.exe -NoProfile -File "$WINDOWS_START" </dev/null >/dev/null || echo "Workflowy daemon: selected Start failed" >&2) &
  for _ in $(seq 1 45); do daemon_up && break; sleep 2; done
  if daemon_up; then echo "Workflowy daemon: reachable ($WIN_HOST:8766)"
  else echo "Workflowy daemon: still NOT reachable after 90 s of observation; selected Start may still be running"; fi
else echo "Workflowy daemon: NOT reachable at ${WIN_HOST:-?}:8766; selected Start unavailable (pwsh.exe, wslpath or $NEXUS_START)"; fi

# The payload proxy: every OpenCode provider's baseURL but xai's points at it, so without it those model calls fail.
# Nothing starts it at boot (the OpenCode restart script restarts it; a reboot does not run that script).
if up 4097; then echo "Payload proxy: already up (4097)"
else rm -f "$HOME/.local/state/opencode-payload-proxy/proxy.pid"; bash "$HERE/../proxy/oc_payload_proxy.sh" start; fi

# No unit starts the OpenCode service at boot (`opencode service start` runs it detached), so start it when 4096 is
# dark. Its binary is not on a login shell's PATH, so call it by its install path.
OPENCODE_BIN="$HOME/.opencode/bin/opencode"; [ -x "$OPENCODE_BIN" ] || OPENCODE_BIN="$(command -v opencode || true)"
if up 4096; then echo "OpenCode service: up (4096)"
elif [ -n "$OPENCODE_BIN" ]; then
  # OpenCode is a vendor binary, so its start line is here: the env builder, then the binary, inside the memory cap.
  python3 "$HERE/memory_cap_host.py" python3 "$HERE/service_env.py" --service opencode \
    "$OPENCODE_BIN" service start >/dev/null 2>&1
  for _ in $(seq 1 20); do up 4096 && break; sleep 2; done
  if up 4096; then echo "OpenCode service: started (4096)"
  else echo "OpenCode service: still DOWN (4096) after '$OPENCODE_BIN service start'"; fi
else echo "OpenCode service: DOWN (4096) and no opencode binary at ~/.opencode/bin or on PATH"; fi

# The Manager App's remote-access policy (the phone's Tailscale and Cloudflare doors). Its canonical copy is this
# repository's config/pane-remote.json; a lost WSL home deletes the live one. Install it only when missing, never
# over an existing (possibly edited) file. The App reads it at start, so this runs before the App starts.
PANE_REMOTE="$HOME/.config/opencode-companion/pane-remote.json"
if [ ! -e "$PANE_REMOTE" ] && [ -f "$HERE/../config/pane-remote.json" ]; then
  mkdir -p "$HOME/.config/opencode-companion" && install -m 600 "$HERE/../config/pane-remote.json" "$PANE_REMOTE" &&
    echo "Phone access: installed pane-remote.json from the repository"
fi

if up 9911; then echo "Transcription pane: already up (9911)"
else rm -f "$HOME/.local/state/opencode-companion/transcription-pane.pid"; bash "$HERE/../transcription-pane/start.sh"; fi

# The Claude host behind the pane's Claude Manager view (docs/claude-headless-host.md). Never started at boot;
# a reboot leaves it absent. Its Manager launches default to the manager-sessions folder on their own.
host_ok() { printf '{}' | timeout "${1:-3}" bash "$HERE/claude_host.sh" call health 2>/dev/null | grep -q '"host_pid"'; }
host_now() { printf '%s\n' "$SECONDS"; }  # monotonic Bash clock; the isolated fixture substitutes its clock
host_start_state() {
  # Reuse the host's PID/start/boot witness, never a pid file or an old receipt's failure.
  python3 - "$HERE" "$HOST_START" <<'PY'
import json
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from claude_headless.host import STATE_ROOT, witness
try:
    requested = json.loads(sys.argv[2]) if sys.argv[2] else {}
    try:
        receipt = json.loads((STATE_ROOT / 'host-start-receipt.json').read_text())
    except (OSError, ValueError):
        receipt = {}
    proof = requested.get('process_witness') or receipt.get('process_witness')
    if not proof:
        state = 'unknown'
    elif witness(proof['pid']) != proof:
        state = 'failed' if requested.get('process_witness') else 'unknown'
    elif receipt.get('process_witness') == proof and receipt.get('phase') == 'initialization_failed':
        state = 'failed'
    else:
        state = 'starting'
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    state = 'unknown'
print(state)
PY
}
wait_for_claude_host() {
  local started deadline now remaining state next_notice
  started="$(host_now)"; deadline=$((started + 90)); next_notice=$started
  while :; do
    now="$(host_now)"; remaining=$((deadline - now))
    (( remaining > 0 )) || break
    (( remaining > 3 )) && remaining=3
    if host_ok "$remaining"; then echo "  Claude host healthy"; return; fi
    state="$(host_start_state)"
    if [ "$state" = failed ]; then
      echo "  Claude host failed to start (this start's process exited or initialization failed)"
      break
    fi
    if [ "$state" != starting ] && [ "$HOST_REQUEST_FAILED" = 1 ]; then
      echo "  Claude host: start request failed; health not confirmed (request error above)"
      break
    fi
    now="$(host_now)"
    if (( now >= next_notice )); then
      if [ "$state" = starting ]; then echo "  Claude host: still starting ($((now - started)) s observed)"
      else echo "  Claude host: health not confirmed; startup status unknown ($((now - started)) s observed)"; fi
      next_notice=$((now + 15))
    fi
    remaining=$((deadline - now))
    (( remaining > 0 )) || break
    (( remaining > 2 )) && remaining=2
    sleep "$remaining"
  done
  if (( $(host_now) >= deadline )); then
    state="$(host_start_state)"
    if [ "$state" = failed ]; then echo "  Claude host failed to start (this start's process exited or initialization failed)"
    elif [ "$state" = starting ]; then echo "  Claude host: still starting after 90 s of observation; continuing without stopping it"
    else echo "  Claude host: health not confirmed after 90 s of observation; continuing without stopping anything"; fi
  fi
  echo "  Startup output/errors: $HOME/.local/state/opencode-companion/claude-headless/service.log"
  echo "  Startup phase/identity: $HOME/.local/state/opencode-companion/claude-headless/host-start-receipt.json"
}
HOST_START=""; HOST_REQUEST_FAILED=0
if host_ok; then echo "Claude host: already up"
elif HOST_START="$(bash "$HERE/claude_host.sh" start)"; then echo "Claude host: start requested; observing health for up to 90 s"
else HOST_REQUEST_FAILED=1; echo "Claude host: start request did not succeed; checking for an existing startup"; fi

sleep 3
for p in 4097 4096 9911; do up "$p" && echo "  $p responding" || echo "  $p NOT responding"; done
wait_for_claude_host

# Recover only the standing roles, once their runtimes and a real Workflowy tab answer.
WORKFLOWY_MCP_HTTP_DIAL_HOST="${WORKFLOWY_MCP_HTTP_DIAL_HOST:-$WIN_HOST}" \
  python3 "$HERE/service_env.py" --child bash "$HERE/oc.sh" standing ensure --wait-ready ||
  echo "Standing agents: recovery incomplete; see the output above and retry oc.sh standing ensure." >&2
