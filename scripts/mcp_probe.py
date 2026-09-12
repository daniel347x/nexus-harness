import json
import os
import re
import sys
import urllib.request
import urllib.error
import uuid

PORT = sys.argv[1] if len(sys.argv) > 1 else "4199"
BASE = f"http://127.0.0.1:{PORT}"
MODEL = {"providerID": "opencode", "modelID": "big-pickle"}


def call(m, p, b=None, t=240):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(BASE + p, data=d, method=m, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=t) as x:
            raw = x.read()
            return x.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400]


hexid = uuid.uuid4().hex[:8]
st, s = call("POST", "/session", {}, 30)
sid = s["id"]
call("PATCH", f"/session/{sid}", {"title": f"{hexid} - [MCP stub test]"}, 15)
print("SESSION", sid)

st, resp = call("POST", f"/session/{sid}/message", {
    "parts": [{"type": "text", "text": 'Invoke the workflowy_glimpse tool exactly once with verb "run" and params {"root_handle": "3c2bb6f3", "allow_anchor_dock": true}. Then reply with just the first 100 characters of its result.'}],
    "model": MODEL,
})
print("MSG HTTP", st)

st, msgs = call("GET", f"/session/{sid}/message", None, 60)
found = False
for m in msgs:
    for p in m.get("parts", []):
        if p.get("type") == "tool" and "glimpse" in str(p.get("tool", "")):
            found = True
            out = str(p.get("state", {}).get("output", "") or "")
            print(f"\n== {p.get('tool')} result: len={len(out)} ==")
            print(out[:700])
            print("\n== CHECKS ==")
            print("MCP-STUB fired:", "[OVERSIZED MCP TOOL OUTPUT" in out)
            mm = re.search(r"Saved to: (\S+)", out)
            if mm and os.path.exists(mm.group(1)):
                print("SAVED FILE:", mm.group(1), "=", os.path.getsize(mm.group(1)), "bytes")
if not found:
    print("NO glimpse TOOL PART — dumping all tool parts:")
    for m in msgs:
        for p in m.get("parts", []):
            if p.get("type") == "tool":
                print(" ", p.get("tool"), p.get("state", {}).get("status"), str(p.get("state", {}).get("output", ""))[:200])
