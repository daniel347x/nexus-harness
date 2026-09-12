#!/usr/bin/env python3
"""stub_probe.py — verify the tool-output-stub plugin on a test port.

Usage: python3 stub_probe.py PORT
Turn 1: bash `seq 1 30000` (~177KB > 100KB guard) → expect compact stub.
Turn 2: bash `seq 1 50` (tiny) → expect untouched raw output.
Inspects the FULL message history (POST responses hide intermediate tool parts).
"""
import json
import re
import sys
import urllib.request
import urllib.error
import uuid

PORT = sys.argv[1]
BASE = f"http://127.0.0.1:{PORT}"
MODEL = {"providerID": "opencode", "modelID": "big-pickle"}


def call(m, p, b=None, timeout=180):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(BASE + p, data=d, method=m, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as x:
            raw = x.read()
            return x.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400]


hexid = uuid.uuid4().hex[:8]
st, s = call("POST", "/session", {}, timeout=30)
sid = s["id"]
call("PATCH", f"/session/{sid}", {"title": f"{hexid} - [stub-plugin test]"}, timeout=15)
print("SESSION", sid)

for turn, cmd in ((1, "seq 1 30000"), (2, "seq 1 50")):
    st, resp = call("POST", f"/session/{sid}/message", {
        "parts": [{"type": "text", "text": f"Run exactly this bash command and nothing else: {cmd}"}],
        "model": MODEL,
    })
    print(f"\nTURN {turn} ({cmd}): HTTP {st}")

st, msgs = call("GET", f"/session/{sid}/message", timeout=60)
for m in msgs:
    for p in m.get("parts", []):
        if p.get("type") == "tool" and p.get("tool") == "bash":
            state = p.get("state", {})
            out = str(state.get("output", ""))
            print(f"\n== bash tool result: status={state.get('status')} len={len(out)} ==")
            print(out[:1000])
            if "[OVERSIZED TOOL OUTPUT" in out:
                mm = re.search(r"Full output saved to: (\S+)", out)
                if mm:
                    path = mm.group(1)
                    try:
                        with open(path, "r", errors="replace") as f:
                            n = sum(1 for _ in f)
                        print(f">> SAVED FILE VERIFIED: {path} has {n} lines")
                    except Exception as e:
                        print(f">> SAVED FILE READ FAILED: {e}")
                mm2 = re.search(r"CONTINUE at line (\d+)", out)
                if mm2:
                    print(f">> CONTINUATION LINE: {mm2.group(1)}")
            elif out.startswith("1\n2\n3"):
                print(">> SMALL OUTPUT UNTOUCHED ✓")
