#!/usr/bin/env python3
"""ctxfix_probe.py — verify the context_status verdict-wording fix on a throwaway server.

Usage: python3 scripts/ctxfix_probe.py [PORT]   (default 4199)

Creates a session with an EXPLICIT model (free opencode/big-pickle), asks the model to
call context_status once, then GETs the full message history (POST responses hide
intermediate messages — the [ap:GPRVAP] instrumentation lesson) and prints the tool's
verbatim output. Exit 0 when the tool part was found and printed.
"""
import json, sys, time, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4199"
BASE = f"http://127.0.0.1:{PORT}"

def req(method, path, body=None, timeout=180):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

# health wait (first request triggers lazy bootstrap; allow time)
up = False
for _ in range(45):
    try:
        urllib.request.urlopen(BASE + "/session", timeout=5)
        up = True
        break
    except Exception:
        time.sleep(2)
if not up:
    print("FAIL: server never became healthy on", BASE)
    sys.exit(2)

s = req("POST", "/session", {"title": "ctxfix-verify"})
sid = s.get("id") or s.get("sessionID")
print("SESSION:", sid)

req("POST", f"/session/{sid}/message", {
    "model": {"providerID": "opencode", "modelID": "big-pickle"},
    "parts": [{"type": "text", "text":
        "Call the context_status tool once right now with no arguments. "
        "Then reply with the tool's output pasted verbatim. Do nothing else."}],
})

hist = req("GET", f"/session/{sid}/message")
found = False
for m in hist:
    for p in (m.get("parts") or []):
        if p.get("type") == "tool" and p.get("tool") == "context_status":
            state = p.get("state") or {}
            print("TOOL STATE:", state.get("status"))
            print("=" * 60)
            print(state.get("output") or json.dumps(state, indent=1))
            print("=" * 60)
            found = True
if not found:
    print("FAIL: no context_status tool part found in history")
    sys.exit(1)
print("PROBE OK — session", sid, "(8-hex-less title 'ctxfix-verify', deletable)")
