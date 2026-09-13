#!/usr/bin/env python3
"""ssh_sleep_probe.py — EMPIRICAL proof that MCP tool calls longer than the ~60s SDK
default survive: instructs a free-model session to run `sleep 75` ON THE A100 via
ssh-gpu1_run-command and reports the tool output.
Usage: python3 scripts/ssh_sleep_probe.py [PORT] [SLEEP_SECONDS]
"""
import json, sys, time, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
SLEEP = sys.argv[2] if len(sys.argv) > 2 else "75"
BASE = f"http://127.0.0.1:{PORT}"

def req(method, path, body=None, timeout=400):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

s = req("POST", "/session", {"title": "sshsleep-probe"})
sid = s.get("id") or s.get("sessionID")
print("SESSION:", sid, "| remote sleep:", SLEEP, "s")
t0 = time.time()

req("POST", f"/session/{sid}/message", {
    "model": {"providerID": "opencode", "modelID": "big-pickle"},
    "parts": [{"type": "text", "text":
        f"Make exactly ONE tool call: the ssh-gpu1_run-command tool with command "
        f"'sleep {SLEEP} && echo SURVIVED-{SLEEP}s && hostname && date -u'. "
        f"Then report the tool output verbatim. Do not use bash or any other tool."}],
})

hist = req("GET", f"/session/{sid}/message")
ok = False
for m in hist:
    for p in (m.get("parts") or []):
        if p.get("type") == "tool" and "run-command" in str(p.get("tool", "")):
            state = p.get("state") or {}
            out = str(state.get("output") or "")
            print(f"TOOL: {p.get('tool')} | STATE: {state.get('status')} | elapsed: {time.time()-t0:.0f}s")
            print(out[:600])
            ok = f"SURVIVED-{SLEEP}s" in out
print("VERDICT:", "PASS — long MCP call survived" if ok else "FAIL — check timeout config")
sys.exit(0 if ok else 1)
