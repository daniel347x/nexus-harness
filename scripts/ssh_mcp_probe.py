#!/usr/bin/env python3
"""ssh_mcp_probe.py — verify the ssh-gpu1 MCP server end-to-end on a throwaway or prod port.

Usage: python3 scripts/ssh_mcp_probe.py [PORT]
Creates a session with an EXPLICIT free model, instructs it to call list-connections and
a harmless run-command (hostname/uptime/GPU count) against the A100, then GETs the full
message history (POST hides intermediate messages) and prints the tool parts verbatim.
"""
import json, sys, time, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
BASE = f"http://127.0.0.1:{PORT}"

def req(method, path, body=None, timeout=240):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

for _ in range(45):
    try:
        urllib.request.urlopen(BASE + "/session", timeout=5)
        break
    except Exception:
        time.sleep(2)

s = req("POST", "/session", {"title": "sshmcp-probe"})
sid = s.get("id") or s.get("sessionID")
print("SESSION:", sid)

req("POST", f"/session/{sid}/message", {
    "model": {"providerID": "opencode", "modelID": "big-pickle"},
    "parts": [{"type": "text", "text":
        "Do exactly two tool calls, then stop. "
        "FIRST: call the list-connections tool (no arguments). "
        "SECOND: call the run-command tool with command 'hostname && uptime && nvidia-smi -L | head -8 && df -h / | tail -1'. "
        "Report both tool outputs verbatim."}],
})

hist = req("GET", f"/session/{sid}/message")
found = 0
for m in hist:
    for p in (m.get("parts") or []):
        if p.get("type") == "tool":
            state = p.get("state") or {}
            print("=" * 62)
            print("TOOL:", p.get("tool"), "| STATE:", state.get("status"))
            inp = state.get("input")
            if inp:
                print("INPUT:", json.dumps(inp)[:300])
            out = state.get("output") or ""
            print(str(out)[:2000])
            found += 1
print("=" * 62)
print(f"tool parts found: {found} — session {sid} (titled sshmcp-probe, deletable)")
sys.exit(0 if found else 1)
