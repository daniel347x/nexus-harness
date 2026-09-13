#!/usr/bin/env python3
"""ask_tools.py — ask a session's model to enumerate its own tool names (no tool calls).
Usage: python3 scripts/ask_tools.py PORT SESSION_ID
"""
import json, sys, urllib.request

PORT, SID = sys.argv[1], sys.argv[2]
BASE = f"http://127.0.0.1:{PORT}"

def req(method, path, body=None):
    data = json.dumps(body).encode() if body else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=240) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

req("POST", f"/session/{SID}/message", {
    "model": {"providerID": "opencode", "modelID": "big-pickle"},
    "parts": [{"type": "text", "text":
        "Do NOT call any tools. Simply list the EXACT names of every tool available to you "
        "whose name contains any of: ssh, connection, sftp, command, privileged, signal. "
        "One name per line. If none match, say NONE."}],
})
hist = req("GET", f"/session/{SID}/message")
for m in hist[-2:]:
    if (m.get("info") or {}).get("role") == "assistant":
        for p in (m.get("parts") or []):
            if p.get("type") == "text":
                print(p.get("text", "")[:2000])
