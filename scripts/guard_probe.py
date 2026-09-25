#!/usr/bin/env python3
"""guard_probe.py — live check of the tool-output guard (plugins/tool-output-stub.ts) on the real server.

Usage (WSL):  python3 scripts/guard_probe.py [PORT]      (default 4096; free model opencode/big-pickle)

One throwaway session, three turns, each asking the model for exactly one tool call:
  1. workflowy_node read  of the Manager Sessions description (~120 KB)  → expect WHOLE (the point of the guard)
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

TURNS = [
    ("workflowy_node read (large Anchor Point)", "WHOLE",
     'Call the tool workflowy_node exactly once with verb="read" and params={"node_handle": "adee3c89-5cf4-4c77-8887-a7c08b28f5cf"}. '
     "Do not call any other tool. Afterwards reply with one word: done."),
    ("workflowy_node scry (guarded verb)", "STUB",
     'Call the tool workflowy_node exactly once with verb="scry" and params={"root_handle": "93c1472f"}. '
     "Do not call any other tool. Afterwards reply with one word: done."),
    ("bash seq 1 30000 (built-in)", "STUB",
     "Run exactly this bash command and nothing else: seq 1 30000. Afterwards reply with one word: done."),
]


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
    before = len(call("GET", f"/session/{sid}/message")[1] or [])
    call("POST", f"/session/{sid}/message", {"parts": [{"type": "text", "text": text}], "model": MODEL})
    msgs = call("GET", f"/session/{sid}/message")[1] or []
    tool_parts = [p for m in msgs[before:] for p in m.get("parts", []) if p.get("type") == "tool"]
    if not tool_parts:
        results.append((label, expect, "NO TOOL CALL", 0, False))
        continue
    p = tool_parts[0]
    out = (p.get("state") or {}).get("output") or ""
    got = "STUB" if out.startswith("[OVERSIZED") else ("WHOLE" if out else "EMPTY")
    results.append((label, expect, f"{got} ({p.get('tool')})", len(out.encode()), got == expect))
    if got != expect:
        print(f"  [{label}] input={json.dumps((p.get('state') or {}).get('input'))[:300]}\n  output head: {out[:400]!r}")

print()
for label, expect, got, n, ok in results:
    print(f"{'✅' if ok else '❌'} {label:44} expect {expect:5} · got {got} · {n:,} bytes delivered")
if not KEEP:
    call("DELETE", f"/session/{sid}", timeout=30)
    print("\nprobe session deleted" )
sys.exit(0 if all(r[4] for r in results) else 1)
