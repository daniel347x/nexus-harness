#!/usr/bin/env bash
# Stall-watch wake (stall telemetry): the 15-minute check a stall-watch sub-session runs. Read-only.
# Prints: the running-session summary; the observer's state from the payload proxy; the latest load line
# from load_recorder.sh; then one line per running OpenCode GPT session (Claude cc-… sessions and
# DeepSeek/OpenRouter helpers are skipped: the stall is OpenCode's) with its last message age and the
# tools its last turn reports, flagged "<<< STALL SIGNATURE" when every observed tool is complete and
# nothing new has come for 10+ minutes. A running tool is never a stall.
#
# Every read is structured JSON: room sessions --running --json, view --running --json and peek --json.
# No CLI text is scraped, no receipt file is written, and the private scratch directory is removed on exit.
#
# usage: bash scripts/stallwatch/wake.sh
# The sub-session's instructions (what to do about a stall, the evidence page): the stall-watch page
# linked from the 🩺 STALL TELEMETRY page in Workflowy.
set -u
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SCRIPTS_DIR=$(cd -- "$HERE/.." && pwd)
OC=$SCRIPTS_DIR/oc.sh
DIR=${STALLWATCH_DIR:-$HOME/stallwatch}
SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/stallwatch-wake.XXXXXX") || exit 1
trap 'rm -rf "$SCRATCH"' EXIT

bash "$OC" room sessions --running --json > "$SCRATCH/room.json" 2>/dev/null || true
bash "$OC" view --running --json > "$SCRATCH/view.json" 2>/dev/null || true

mapfile -t RUN < <(
  python3 -I - "$SCRATCH/view.json" "$SCRATCH/room.json" <<'PY'
import json, re, sys


def load(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return json.load(handle)
    except Exception:
        return {}


view = load(sys.argv[1])
room = load(sys.argv[2])
skip = re.compile(r"anthropic/|deepseek|openrouter", re.IGNORECASE)
sids = []
rejected = set()


def keep(sid, *evidence):
    if not isinstance(sid, str) or not sid.startswith("ses_") or sid in sids:
        return False
    return not skip.search(" ".join(str(item) for item in evidence if item))


for row in view.get("sessions") or []:
    if not isinstance(row, dict):
        continue
    sid = row.get("sid")
    if row.get("backend") != "opencode":
        if isinstance(sid, str):
            rejected.add(sid)
        continue
    # `status` is OpenCode's live session status type (oc_running_accounts.build_running_json) and meets
    # oc_view_now's tokens: busy/retry/recovering/starting are active turns. Legacy/fixture payloads say
    # running/active/open. Everything else (bg-wait, idle, done, gone, attention, unknown) is waiting or
    # dead, never a stall candidate -- and a rejected sid stays out of the room.json fallback below.
    status = str(row.get("status") or "")
    if status and status not in ("busy", "retry", "recovering", "starting",
                                 "running", "active", "open"):
        if isinstance(sid, str):
            rejected.add(sid)
        continue
    if keep(sid, row.get("model"), row.get("agent")):
        sids.append(sid)
    elif isinstance(sid, str):
        rejected.add(sid)
if not sids:
    for row in room.get("items") or []:
        if not isinstance(row, dict) or row.get("backend") != "opencode":
            continue
        state = str(row.get("state") or "")
        if state and state not in ("open", "starting", "running", "active"):
            continue
        sid = row.get("id") or row.get("sid")
        if sid in rejected:
            continue
        if keep(sid, row.get("model"), row.get("agent"), row.get("role")):
            sids.append(sid)
if sids:
    print("\n".join(sids))
PY
)

for s in ${RUN[@]+"${RUN[@]}"}; do
  [ -n "$s" ] || continue
  bash "$OC" peek --sid "$s" --turns 1 --crop 80 --json > "$SCRATCH/$s.peek" 2>/dev/null &
done
wait

curl -s --max-time 10 http://127.0.0.1:4097/_proxy/status > "$SCRATCH/observer.json" 2>/dev/null || true
tail -1 "$DIR/load_minute.log" 2>/dev/null > "$SCRATCH/load.txt" || true

python3 -I - "$SCRATCH" "$SCRIPTS_DIR" ${RUN[@]+"${RUN[@]}"} <<'PY'
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[2])
import oc_receipt

scratch = Path(sys.argv[1])
run_sids = [sid for sid in sys.argv[3:] if sid]


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}


view = load(scratch / "view.json")
room = load(scratch / "room.json")
observer = load(scratch / "observer.json")
try:
    load_line = (scratch / "load.txt").read_text(encoding="utf-8", errors="replace").strip() or "no load log"
except OSError:
    load_line = "no load log"

rows = {}
for row in view.get("sessions") or []:
    if isinstance(row, dict) and row.get("sid"):
        rows[row["sid"]] = dict(row)
for row in room.get("items") or []:
    if isinstance(row, dict):
        sid = row.get("id") or row.get("sid")
        if not sid:
            continue
        if sid not in rows:
            rows[sid] = dict(row)
        else:
            merged = rows[sid]
            for field in ("recency", "created", "state", "title"):
                if not merged.get(field) and row.get(field) is not None:
                    merged[field] = row[field]

summary = f"RUNNING {len(rows)} sessions"
if isinstance(view.get("managers_active"), int):
    summary += f" · managers active {view['managers_active']}"
as_of = view.get("asOf") or room.get("as_of")
if as_of:
    summary += f" · as of {as_of}"
print(summary)

observation = observer.get("observation") if isinstance(observer, dict) else None
if isinstance(observation, dict):
    print(f"proxy observer: {observation.get('worker_state')} {observation.get('coverage')} "
          f"pid {observation.get('proxy_pid')}")
else:
    print("proxy observer: no answer")
print(f"load: {load_line}")

now = time.time()
for sid in sorted(run_sids):
    row = rows.get(sid) or {}
    raw = ""
    try:
        raw = (scratch / f"{sid}.peek").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    receipt = oc_receipt.read_receipt(raw)
    tools = receipt.get("tools") if isinstance(receipt, dict) else None
    if isinstance(tools, list):
        names = " ".join(f"{tool.get('name', '?')} [{tool.get('state', '?')}]"
                         for tool in tools if isinstance(tool, dict)) or "none"
        active = any(isinstance(tool, dict) and tool.get("state") in ("running", "pending")
                     for tool in tools)
        observed = True
    else:
        names, active, observed = "none", False, False
    stamp = row.get("last_call_at") or row.get("recency") or row.get("created")
    age = None
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and stamp > 0:
        seconds = stamp / 1000.0 if stamp > 1e11 else float(stamp)
        age = max(0, int(now - seconds))
    flag = "  <<< STALL SIGNATURE" if age is not None and age >= 600 and observed and not active else ""
    status = row.get("status") or row.get("state") or ""
    title = row.get("title") or ""
    print(f"{sid} {status} last msg {age if age is not None else '?'}s tools: {names} · {title}{flag}")
PY
date
