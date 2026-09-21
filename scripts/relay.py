#!/usr/bin/env python3
"""relay.py — send a Dan-rules / Dan-asks relay to a Conductor session via prompt_async, then GET to confirm.
Usage: python3 relay.py <SID> "<text>" """
import json, sys, time, urllib.request, urllib.error
BASE = "http://127.0.0.1:4096"
def req(method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read(); return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:400]
sid, text = sys.argv[1], sys.argv[2]
st, status = req("GET", "/session/status"); print("pre-status:", (status or {}).get(sid) if isinstance(status, dict) else status)
st, msgs = req("GET", f"/session/{sid}/message"); n0 = len(msgs) if isinstance(msgs, list) else -1
st, p = req("POST", f"/session/{sid}/prompt_async", {"parts": [{"type": "text", "text": text}]})
print("prompt_async ->", st)
time.sleep(4)
st, msgs = req("GET", f"/session/{sid}/message"); n1 = len(msgs) if isinstance(msgs, list) else -1
print(f"messages {n0} -> {n1}")
if isinstance(msgs, list):
    for m in msgs[n0:]:
        info = m.get("info", m)
        if info.get("role") == "user":
            for prt in m.get("parts", []):
                if prt.get("type") == "text": print("DELIVERED user text starts:", prt.get("text", "")[:120])
st, status = req("GET", "/session/status"); print("post-status:", (status or {}).get(sid) if isinstance(status, dict) else status)
