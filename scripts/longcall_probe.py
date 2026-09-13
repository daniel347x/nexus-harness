#!/usr/bin/env python3
"""longcall_probe.py — EMPIRICAL proof of the long-call doctrine on the installed binary.

Three moves in one probe session (free big-pickle model):
  1. ssh-gpu1_open-session  -> BACKGROUND session on the A100 running `sleep 90 && echo SURVIVED-REMOTE-90s`
  2. bash (local WSL)       -> `sleep 130 && echo SURVIVED-LOCAL-130s` WITH timeout=200000 param
                               (proves: no 60s cap on bash; param beats the 2-min default)
  3. ssh-gpu1_read-session-output -> poll the background session (proves: remote long job
                               survives via short polled calls; expect SURVIVED-REMOTE-90s)

Usage: python3 scripts/longcall_probe.py [PORT]
"""
import json, sys, time, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
BASE = f"http://127.0.0.1:{PORT}"

def req(method, path, body=None, timeout=400):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

def send(sid, text, timeout=400):
    t0 = time.time()
    req("POST", f"/session/{sid}/message", {
        "model": {"providerID": "opencode", "modelID": "big-pickle"},
        "parts": [{"type": "text", "text": text}]}, timeout=timeout)
    print(f"  (turn took {time.time()-t0:.0f}s)")

s = req("POST", "/session", {"title": "longcall-probe"})
sid = s.get("id") or s.get("sessionID")
print("SESSION:", sid)

print("MOVE 1: start remote background job (sleep 90 on A100)")
send(sid, "Make exactly ONE tool call: ssh-gpu1_open-session with arguments "
          "name='longtest', type='background', command='sleep 90 && echo SURVIVED-REMOTE-90s && hostname'. "
          "Report the result verbatim. No other tools.")

print("MOVE 2: local bash sleep 130 with timeout param (takes ~135s)")
send(sid, "Make exactly ONE tool call: the bash tool with command "
          "'sleep 130 && echo SURVIVED-LOCAL-130s' and timeout 200000. "
          "Report the output verbatim. No other tools.")

print("MOVE 3: poll the remote background session")
send(sid, "Make exactly ONE tool call: ssh-gpu1_read-session-output with name='longtest' "
          "and lines=50. Report the output verbatim. No other tools.")

hist = req("GET", f"/session/{sid}/message")
local_ok = remote_ok = False
for m in hist:
    for p in (m.get("parts") or []):
        if p.get("type") == "tool":
            st = p.get("state") or {}
            out = str(st.get("output") or "") + str(st.get("error") or "")
            name = p.get("tool", "?")
            status = st.get("status")
            print(f"TOOL {name} | {status} | {'SURVIVED-LOCAL' in out and 'LOCAL✓' or ''}{'SURVIVED-REMOTE' in out and ' REMOTE✓' or ''}")
            if "SURVIVED-LOCAL-130s" in out:
                local_ok = True
            if "SURVIVED-REMOTE-90s" in out:
                remote_ok = True
print("=" * 60)
print(f"VERDICT: local bash 130s = {'PASS' if local_ok else 'FAIL'} | remote background 90s = {'PASS' if remote_ok else 'FAIL'}")
sys.exit(0 if (local_ok and remote_ok) else 1)
