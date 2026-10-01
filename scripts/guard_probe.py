#!/usr/bin/env python3
"""guard_probe.py — live check of the tool-output guard (plugins/tool-output-stub.ts) on the real server.

Usage (WSL):  python3 scripts/guard_probe.py [PORT]      (default 4096; free model opencode/big-pickle)

One throwaway session, three turns, each asking the model for exactly one tool call:
  1. workflowy_node read  of the Manager Sessions description (~120 KB)  → expect WHOLE (the point of the guard);
     passes the node.read guard opt-out (max_lines: 0), retrying the plain read on a pre-guard daemon
  2. workflowy_node scry  of a large ordinary node (the Workers & seats snapshot) → expect STUB  (scry stays guarded)
  3. bash `seq 1 30000`   (~170 KB)                                       → expect STUB  (built-ins stay guarded)
Reads the FULL message history and judges each tool part's delivered output (state.output).
Deletes the probe session at the end unless --keep. Written Manager-Session-059 (2026-09-25).
"""
import json
import sys
import urllib.error
import urllib.request

args = [a for a in sys.argv[1:] if not a.startswith("--")]
PORT = args[0] if args else "4096"
KEEP = "--keep" in sys.argv
BASE = f"http://127.0.0.1:{PORT}"
MODEL = {"providerID": "opencode", "modelID": "big-pickle"}

READ_NODE = "adee3c89-5cf4-4c77-8887-a7c08b28f5cf"
READ_OPTOUT_TEXT = (
    'Call the tool workflowy_node exactly once with verb="read" and '
    f'params={{"node_handle": "{READ_NODE}", "max_lines": 0}}. '
    "Do not call any other tool. Afterwards reply with one word: done."
)
READ_PLAIN_TEXT = (
    'Call the tool workflowy_node exactly once with verb="read" and '
    f'params={{"node_handle": "{READ_NODE}"}}. '
    "Do not call any other tool. Afterwards reply with one word: done."
)

TURNS = [
    ("workflowy_node read (large Anchor Point, guard opt-out)", "WHOLE", READ_OPTOUT_TEXT),
    ("workflowy_node scry (guarded verb)", "STUB",
     'Call the tool workflowy_node exactly once with verb="scry" and params={"root_handle": "93c1472f"}. '
     "Do not call any other tool. Afterwards reply with one word: done."),
    ("bash seq 1 30000 (built-in)", "STUB",
     "Run exactly this bash command and nothing else: seq 1 30000. Afterwards reply with one word: done."),
]


def _is_forbidden_parameter(out: str) -> bool:
    """True when the delivered tool output is the registry's forbidden_parameter envelope."""
    try:
        j = json.loads(out)
    except (TypeError, ValueError):
        return False
    err = j.get("error") if isinstance(j, dict) else None
    return isinstance(err, dict) and err.get("code") == "forbidden_parameter"


def send_and_collect(sid: str, text: str):
    """Send one turn; return (tool_part|None, count_before)."""
    before = len(call("GET", f"/session/{sid}/message")[1] or [])
    call("POST", f"/session/{sid}/message", {"parts": [{"type": "text", "text": text}], "model": MODEL})
    msgs = call("GET", f"/session/{sid}/message")[1] or []
    tool_parts = [p for m in msgs[before:] for p in m.get("parts", []) if p.get("type") == "tool"]
    return (tool_parts[0] if tool_parts else None)


def call(method, path, body=None, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400]


st, s = call("POST", "/session", {}, timeout=30)
sid = s["id"]
call("PATCH", f"/session/{sid}", {"title": "[guard-probe] tool-output guard live check"}, timeout=15)
print("session", sid)

results = []
for label, expect, text in TURNS:
    part = send_and_collect(sid, text)
    if part is None:
        results.append((label, expect, "NO TOOL CALL", 0, False))
        continue
    out = (part.get("state") or {}).get("output") or ""
    if "max_lines" in text and _is_forbidden_parameter(out):
        # Today's daemon predates the read-guard opt-out: retry the read
        # once without it so the probe stays meaningful on both sides of
        # the rollout (G1-2a).
        print("  [opt-out rejected (pre-guard daemon)] retrying the read without max_lines")
        part = send_and_collect(sid, READ_PLAIN_TEXT)
        out = (part.get("state") or {}).get("output") or "" if part else ""
    got = "STUB" if out.startswith("[OVERSIZED") else ("WHOLE" if out else "EMPTY")
    results.append((label, expect, f"{got} ({part.get('tool') if part else '?'})", len(out.encode()), got == expect))
    if got != expect:
        print(f"  [{label}] input={json.dumps((part.get('state') or {}).get('input') if part else None)[:300]}\n  output head: {out[:400]!r}")

print()
for label, expect, got, n, ok in results:
    print(f"{'✅' if ok else '❌'} {label:44} expect {expect:5} · got {got} · {n:,} bytes delivered")
if not KEEP:
    call("DELETE", f"/session/{sid}", timeout=30)
    print("\nprobe session deleted" )
sys.exit(0 if all(r[4] for r in results) else 1)
