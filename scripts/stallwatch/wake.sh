#!/usr/bin/env bash
# Stall-watch wake (stall telemetry): the 15-minute check a stall-watch sub-session runs. Read-only.
# Prints: the running-session summary; the count of "step open" relay markers (the proxy stall detector's
# signal) and the observer's state; the latest load line from load_recorder.sh; then one line per running
# OpenCode GPT session (Claude cc-… sessions and DeepSeek/OpenRouter helpers are skipped: the stall is
# OpenCode's) with its last message age and tools, flagged "<<< STALL SIGNATURE" when every tool in its
# last step is complete and nothing new has come for 10+ minutes. A running tool is never a stall.
#
# usage: bash scripts/stallwatch/wake.sh
# The sub-session's instructions (what to do about a stall, the evidence page): the stall-watch page
# linked from the 🩺 STALL TELEMETRY page in Workflowy.
HERE=$(cd "$(dirname "$0")" && pwd)
cd /tmp || exit 1
OC=$HERE/../oc.sh
DIR=${STALLWATCH_DIR:-$HOME/stallwatch}
V=$(bash "$OC" view --running 2>&1); echo "$V" | grep -qa "unknown ownership" && ! echo "$V" | grep -qa " 0 unknown ownership" && { sleep 5; V=$(bash "$OC" view --running 2>&1); }
echo "$V" | grep -a -E "^RUNNING"
echo "step-open lines: $(echo "$V" | grep -a -c -E 'provider phase open|step open') · observer: $(curl -s --max-time 10 http://127.0.0.1:4097/_proxy/status | python3 -I -c 'import json,sys; o=json.load(sys.stdin).get("observation",{}); print(o.get("worker_state"), o.get("coverage"), "pid", o.get("proxy_pid"))')"
echo "load: $(tail -1 "$DIR/load_minute.log" 2>/dev/null || echo 'no load log')"
RUN=$(echo "$V" | grep -a -E "^\s+ses_[0-9a-z]+ · running · " | grep -a -vE "anthropic/|deepseek|openrouter" | grep -a -oE "^\s+ses_[0-9a-z]+" | tr -d " ")
mkdir -p /tmp/sw; rm -f /tmp/sw/*.txt /tmp/sw/*.err
for s in $RUN; do ( bash "$OC" peek --sid "$s" --turns 1 --crop 80 --json > "/tmp/sw/$s.txt" 2>"/tmp/sw/$s.err" ) & done; wait
NOW=$(date +%s)
for s in $RUN; do
  F=/tmp/sw/$s.txt
  TITLE=$(grep -a -m1 "^▶" "$F" | cut -c1-70)
  STATUS=$(grep -a -m1 -oE "status=[a-z]+" "$F")
  M=$(grep -a -E "^#[0-9]+ " "$F" | tail -1)
  T=$(echo "$M" | awk '{print $2}')
  IFS=$'\t' read -r TOOLS_OBS TOOLS_ACTIVE TOOLS < <(python3 "$HERE/../oc_receipt.py" peek-tools --file "$F" --tsv)
  AGE=""; if [ -n "$T" ]; then TS=$(date -d "today $T" +%s); [ "$TS" -gt "$NOW" ] && TS=$((TS-86400)); AGE=$((NOW-TS)); fi
  FLAG=""
  if [ -n "$AGE" ] && [ "$AGE" -ge 600 ] && [ "$TOOLS_OBS" = "1" ] && [ "$TOOLS_ACTIVE" = "0" ]; then FLAG="  <<< STALL SIGNATURE"; fi
  echo "$s ${STATUS} last msg ${T} (${AGE}s) tools: ${TOOLS:-none} · ${TITLE#▶ }${FLAG}"
done
date
