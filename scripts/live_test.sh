#!/usr/bin/env bash
# live_test.sh — coordinated TUI-attached verification (run from WSL)
# Usage: bash live_test.sh <sessionID>
set -u
OC="/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.py"
SID="${1:?usage: live_test.sh <sessionID>}"

# Background event capture (20 s)
python3 "$OC" events 20 > /tmp/ev-capture.log 2>&1 &
EVPID=$!
sleep 2

echo "--- TEST 1: noReply message injection (should render live in TUI, no generation)"
python3 "$OC" send "$SID" "[COMPANION-TEST 1/2] Injected over HTTP (POST /session/{id}/message, noReply=true) from the Windows side. No generation should be triggered." --noreply

sleep 3
echo "--- TEST 2: TUI input-box typing (text should appear in the TUI prompt input, unsubmitted)"
python3 "$OC" tui-append "[COMPANION-TEST 2/2] Typed into your TUI input box via POST /tui/append-prompt - press Enter to send, or clear it."

wait $EVPID
echo "=== EVENTS captured (20 s window) ==="
head -50 /tmp/ev-capture.log
