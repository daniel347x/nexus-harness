#!/usr/bin/env python3
"""ds41_probe.py — one cheap direct turn on openrouter/deepseek/deepseek-v4.1-flash
to prove the model dispatches after the Session-020 restart. Upstream provider
(the opencode.json pin) is verified on the OpenRouter Activity page, not here."""
import json, sys, time, urllib.request
PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
BASE = f"http://127.0.0.1:{PORT}"
def req(method, path, body=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read(); return json.loads(raw) if raw else None
s = req("POST", "/session", {"title": "ds41-flash-probe"})
sid = s.get("id") or s.get("sessionID"); print("PROBE SESSION:", sid)
t0 = time.time()
req("POST", f"/session/{sid}/message", {
    "model": {"providerID": "openrouter", "modelID": "deepseek/deepseek-v4.1-flash"},
    "variant": "high",
    "parts": [{"type": "text", "text": "Reply with exactly one word: PONG"}]})
print(f"turn took {time.time()-t0:.1f}s")
msgs = req("GET", f"/session/{sid}/message")
for m in msgs:
    info = m.get("info", m)
    if info.get("role") == "assistant":
        print(json.dumps({k: info.get(k) for k in ("providerID","modelID","variant","cost","tokens","error")}, indent=1))
        for p in m.get("parts", []):
            if p.get("type") == "text": print("TEXT:", p.get("text"))
