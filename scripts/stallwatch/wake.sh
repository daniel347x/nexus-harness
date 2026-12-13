#!/usr/bin/env bash
# Stall-watch wake (stall telemetry): the 15-minute check a stall-watch sub-session runs. Read-only.
# Prints: the running OpenCode GPT session count from Room; the observer's state from the payload proxy; the latest
# load line from load_recorder.sh; then one line per running OpenCode GPT session (Room phase == running, selected
# positively by its typed provider and model against the models catalog's GPT rule) with its last message age and the
# normalized tool states of its last turn, flagged "<<< STALL SIGNATURE" when every observed tool is terminal and
# nothing new has come for 10+ minutes. A running or pending tool is never a stall; an unread tool state, copy or
# relevant coverage is reported as unknown rather than counted either way.
#
# Every session read is Room alone: `oc.sh room sessions --running --backend opencode --provider openai --json`,
# cursor-drained page by page, then `oc.sh room turns SID --last 1 --json` for its tool states. There is no
# `view --running`, no per-session `peek` child, no provider regex, no lifecycle-state fallback and no host or
# SQLite read; the only non-Room reads are the payload proxy's /_proxy/status and load_minute.log telemetry. A
# failed, empty, truncated or coverage-degraded Room answer is RUNNING unknown, never zero running.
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

curl -s --max-time 10 http://127.0.0.1:4097/_proxy/status > "$SCRATCH/observer.json" 2>/dev/null || true
tail -1 "$DIR/load_minute.log" 2>/dev/null > "$SCRATCH/load.txt" || true

python3 -I - "$OC" "$SCRIPTS_DIR" "$SCRATCH" <<'PY'
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

oc, scripts, scratch = sys.argv[1], sys.argv[2], Path(sys.argv[3])
sys.path.insert(0, scripts)


def room(*args):
    """One Room CLI answer; any answer that is not one complete JSON envelope stays explicit UNKNOWN."""
    done = subprocess.run(["bash", oc, *args], capture_output=True, text=True)
    try:
        answer = json.loads(done.stdout) if done.stdout.strip() else None
    except json.JSONDecodeError:
        answer = None
    detail = (done.stderr or "").strip().splitlines()
    return done.returncode, answer if isinstance(answer, dict) else {}, detail[-1] if detail else ""


def envelope(answer, code, detail, sources):
    """The reason one Room answer is UNKNOWN, or '' when it is complete: never '' for a failed or empty envelope."""
    if not isinstance(answer, dict) or not answer:
        return detail or "empty Room answer"
    error = answer.get("error") or {}
    if code != 0 or error:
        return str(error.get("message") or error.get("code") or detail or f"Room exited {code}")
    if answer.get("ok") is not True:
        return f"Room answered ok={answer.get('ok')!r}"
    if not isinstance(answer.get("items"), list):
        return "Room answer carries no items list"
    coverage = answer.get("coverage") if isinstance(answer.get("coverage"), dict) else {}
    for source in sources:
        entry = coverage.get(source)
        state = entry.get("state") if isinstance(entry, dict) else entry
        if state != "ok":
            return f"Room coverage for {source} is {state or 'missing'}"
    if not isinstance(answer.get("has_more"), bool):
        return "Room answer carries no has_more flag"
    return ""


def drain():
    """Every Room page of running OpenCode sessions whose typed provider is OpenAI, through Room's cursor alone."""
    rows, cursor, as_of, used = [], None, None, set()
    while True:
        argv = ["room", "sessions", "--running", "--backend", "opencode", "--provider", "openai", "--json",
                "--limit", "200"]
        if cursor is not None:
            argv += ["--cursor", cursor]
        code, answer, detail = room(*argv)
        problem = envelope(answer, code, detail, ("store", "opencode"))
        if problem:
            return [], None, problem
        as_of = answer.get("as_of") or as_of
        rows.extend(item for item in answer["items"] if isinstance(item, dict) and item.get("id"))
        if not answer["has_more"]:
            return rows, as_of, ""
        nxt = answer.get("next_cursor")
        if not isinstance(nxt, str) or not nxt:
            return [], None, "Room returned no next cursor"
        if nxt == cursor or nxt in used:
            return [], None, "Room repeated its cursor"
        if cursor is not None:
            used.add(cursor)
        cursor = nxt


def gpt_rule():
    """The one models catalog's GPT identity rule; a failed read is UNKNOWN, never another selector."""
    import model_catalog
    rule = model_catalog.gpt_readable_prose_match()
    provider = str(rule.get("provider_id") or "").strip().lower()
    families = [str(f).lower() for f in rule.get("families") or ()]
    ids = {str(m).lower() for m in rule.get("model_ids") or ()}
    if not provider or not (families or ids):
        raise ValueError("models catalog carries no GPT identity rule")
    return provider, families, ids


try:
    PROVIDER, FAMILIES, MODEL_IDS = gpt_rule()
    catalog_unknown = ""
except Exception as error:  # noqa: BLE001 — an unread registry is explicit UNKNOWN, never provider-only
    PROVIDER, FAMILIES, MODEL_IDS = "", [], set()
    catalog_unknown = f"GPT model registry unknown: {type(error).__name__}: {error}"


def model_parts(row):
    """(provider, model id) from either typed form: {"id", "provider"/"providerID"} or "provider/id#variant"."""
    model = row.get("model")
    provider = str(row.get("provider") or "").strip().lower()
    if isinstance(model, dict):
        return provider or str(model.get("providerID") or model.get("provider") or "").strip().lower(), \
            str(model.get("id") or "").strip().lower()
    body = str(model or "").strip().split("#", 1)[0]
    if "/" in body:
        prefix, _, mid = body.partition("/")
        return provider or prefix.strip().lower(), mid.strip().lower()
    return provider, body.strip().lower()


def gpt(row):
    """Positive GPT identity from the typed provider AND model rule; a missing or unknown model is not GPT."""
    provider, mid = model_parts(row)
    if provider != PROVIDER or not mid:
        return False
    return mid in MODEL_IDS or any(mid == family or mid.startswith(family + "-") for family in FAMILIES)


def selected(rows):
    """Exactly Room's running OpenCode GPT sessions: phase == running, never a lifecycle state, one row per id."""
    return list({row["id"]: row for row in rows
                 if row.get("backend") == "opencode"
                 and str(row.get("phase") or "").strip().lower() == "running"
                 and gpt(row)}.values())


def last_turn(sid):
    """The last turn's normalized tool states and timestamp; any unread answer stays explicit unknown."""
    code, answer, detail = room("room", "turns", sid, "--last", "1", "--json")
    problem = envelope(answer, code, detail, ("store", "opencode"))
    if problem:
        return {"sid": sid, "ts": None, "tools": None, "why": problem}
    items = answer["items"]
    if not items:
        return {"sid": sid, "ts": None, "tools": None, "why": "no turn"}
    last = items[-1] if isinstance(items[-1], dict) else {}
    states = last.get("tool_states")
    if not isinstance(states, list):
        return {"sid": sid, "ts": last.get("ts"), "tools": None, "why": "no normalized tool_states"}
    return {"sid": sid, "ts": last.get("ts"),
            "tools": [(str(tool.get("name") or "?"), str(tool.get("state") or "?"))
                      for tool in states if isinstance(tool, dict)], "why": ""}


def load(name):
    try:
        return json.loads((scratch / name).read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {}


unknown = catalog_unknown
rows, as_of = [], None
if not unknown:
    rows, as_of, unknown = drain()
    if unknown:
        unknown = f"Room coverage unknown: {unknown}"
run = [] if unknown else selected(rows)
now = time.time()
if run:
    with ThreadPoolExecutor(max_workers=min(8, len(run))) as pool:
        turns = list(pool.map(last_turn, [row["id"] for row in run]))
else:
    turns = []

stamp = (datetime.fromtimestamp(as_of, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
         if isinstance(as_of, (int, float)) and not isinstance(as_of, bool) else "unknown")
if unknown:
    print(f"RUNNING unknown · {unknown}")
else:
    print(f"RUNNING {len(run)} OpenCode GPT sessions · as of {stamp}")

observer = load("observer.json")
observation = observer.get("observation") if isinstance(observer, dict) else None
if isinstance(observation, dict):
    print(f"proxy observer: {observation.get('worker_state')} {observation.get('coverage')} "
          f"pid {observation.get('proxy_pid')}")
else:
    print("proxy observer: no answer")
try:
    load_line = (scratch / "load.txt").read_text(encoding="utf-8", errors="replace").strip() or "no load log"
except OSError:
    load_line = "no load log"
print(f"load: {load_line}")

TERMINAL = ("completed", "error")
ACTIVE = ("running", "pending")
KNOWN = TERMINAL + ACTIVE
for row, reading in zip(run, turns):
    tools = reading["tools"]
    if tools is None:
        names, active, observed = "unknown", False, False
    else:
        names = " ".join(f"{name} [{state}]" for name, state in tools) or "none"
        active = any(state in ACTIVE for _, state in tools)
        observed = all(state in KNOWN for _, state in tools)
    ts = reading["ts"]
    age = None
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts > 0:
        age = max(0, int(now - (ts / 1000.0 if ts > 1e11 else float(ts))))
    flag = "  <<< STALL SIGNATURE" if age is not None and age >= 600 and observed and not active else ""
    why = f" ({reading['why']})" if reading["why"] else ""
    title = row.get("title") or ""
    print(f"{row['id']} running last msg {age if age is not None else '?'}s tools: {names}{why} · {title}{flag}")
PY
date
