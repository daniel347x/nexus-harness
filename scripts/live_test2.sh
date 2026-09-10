#!/usr/bin/env bash
# live_test2.sh — full remote-control sequence against an attached TUI.
# Creates a session via API, navigates the TUI to it, injects a noReply
# message, and types into the TUI input box. Event capture throughout.
set -u
OC="/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.py"

python3 "$OC" events 25 > /tmp/ev-capture2.log 2>&1 &
EVPID=$!
sleep 2

echo "--- STEP 1: create session via API"
SID=$(curl -s -m 5 -X POST http://127.0.0.1:4096/session -H 'Content-Type: application/json' -d '{}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "new session: $SID"
sleep 1

echo "--- STEP 2: /tui/select-session (TUI should navigate to it)"
python3 "$OC" tui-select "$SID"
sleep 3

echo "--- STEP 3: noReply message injection (should render live in transcript)"
python3 "$OC" send "$SID" "[COMPANION-TEST A] Injected via POST /session/{id}/message (noReply=true) while the TUI is attached to THIS server. No generation expected." --noreply
sleep 3

echo "--- STEP 4: /tui/append-prompt (text should appear in the TUI input box, unsubmitted)"
python3 "$OC" tui-append "[COMPANION-TEST B] Typed into your input box via POST /tui/append-prompt. Press Enter to send me to the agent, or clear me."

wait $EVPID
echo "=== EVENTS (25 s window) ==="
head -60 /tmp/ev-capture2.log
echo "SID=$SID"
