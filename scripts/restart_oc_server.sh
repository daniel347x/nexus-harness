#!/usr/bin/env bash
# restart_oc_server.sh — safely restart the headless OpenCode server (:4096).
#
# Usage (from any WSL shell):
#   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh
#
# What it does: kill-by-PID (NEVER pkill -f 'opencode serve' — the self-kill trap,
# [ap:6OR1G0]) -> relaunch via LOGIN shell (the uvx/MCP PATH lesson, [ap:IA0TO3])
# -> health-check loop -> reminds you to re-attach the TUI (the one human step).
# WARNING: drops all attached TUIs and any in-flight turns. Sessions themselves
# persist in SQLite and can be resumed after the restart.
set -u
PORT=4096
OC="$HOME/.opencode/bin/opencode"

echo "WARNING: restarting drops attached TUIs and in-flight turns (sessions persist)."

PID=$(ss -tlnp 2>/dev/null | grep "127.0.0.1:$PORT" | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
if [ -n "${PID:-}" ]; then
  echo "Killing server pid=$PID ..."
  kill "$PID"
  sleep 2
else
  echo "No server listening on :$PORT — fresh start."
fi

bash -lc "cd ~ && nohup $OC serve --port $PORT > /tmp/opencode-serve.log 2>&1 &"

# Sync the global system prompt from the repo master ([ap:0WODT2]: edit master -> commit -> cp).
REPO_AGENTS="/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/agents/AGENTS.md"
if [ -f "$REPO_AGENTS" ]; then
  cp "$REPO_AGENTS" "$HOME/.config/opencode/AGENTS.md"
  echo "Synced global AGENTS.md from repo master."
fi

for i in $(seq 1 12); do
  sleep 3
  CODE=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/session" || true)
  if [ "$CODE" = "200" ]; then
    NEWPID=$(ss -tlnp 2>/dev/null | grep "127.0.0.1:$PORT" | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
    echo "Server UP (pid=$NEWPID) after ~$((i * 3))s — HTTP 200."
    echo ""
    echo "Now re-attach your TUI (human step):"
    echo "    opencode attach http://127.0.0.1:$PORT"
    exit 0
  fi
done

echo "Server did not answer within ~36s — check: tail -50 /tmp/opencode-serve.log"
echo "(The first request triggers lazy bootstrap incl. MCP spawn; it may still come up — retry the curl.)"
exit 1
