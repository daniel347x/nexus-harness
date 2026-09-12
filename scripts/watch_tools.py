#!/usr/bin/env python3
"""watch_tools.py — LIVE view of what the agent sees: every tool call + output, streamed.

Subscribes to the OpenCode SSE firehose (GET /event) and prints tool activity in real
time — the second-pane substitute for watching the TypingMind payload monitor.

Usage:
    python3 watch_tools.py                       # watch ALL sessions
    python3 watch_tools.py ses_abc123            # only this session (prefix match ok)
    python3 watch_tools.py ses_abc123 1200       # + max chars per field (default 400)

Ctrl+C to stop. Read-only; zero effect on the server.
"""
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:4096"

args = sys.argv[1:]
sid_filter = None
maxchars = 400
for a in args:
    if a.isdigit():
        maxchars = int(a)
    else:
        sid_filter = a

seen = {}  # callID -> last status printed

req = urllib.request.Request(BASE + "/event")
scope = f"session {sid_filter}" if sid_filter else "ALL sessions"
print(f"watch_tools: live tool feed from {BASE}/event ({scope}) · fields capped at {maxchars} chars · Ctrl+C to stop")
sys.stdout.flush()

with urllib.request.urlopen(req) as r:
    while True:
        line = r.readline().decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        try:
            ev = json.loads(line[5:])
        except Exception:
            continue
        props = ev.get("properties", {}) or {}
        psid = props.get("sessionID", "") or ""
        if sid_filter and not psid.startswith(sid_filter):
            continue
        part = props.get("part")
        if not isinstance(part, dict) or part.get("type") != "tool":
            continue
        state = part.get("state", {}) or {}
        status = state.get("status", "?")
        key = part.get("callID") or part.get("id") or ""
        if seen.get(key) == status:
            continue
        seen[key] = status
        tool = part.get("tool", "?")
        sess_short = psid[-8:] if psid else "?"
        ts = time.strftime("%H:%M:%S")
        inp = json.dumps(state.get("input", {}), default=str)
        out = str(state.get("output", "") or "")
        meta = state.get("metadata") or {}
        if status in ("pending", "running"):
            print(f"[{ts}] ({sess_short}) ▶ {tool} {status} · input: {inp[:maxchars]}")
        elif status == "completed":
            print(f"[{ts}] ({sess_short}) ✓ {tool} completed · input: {inp[:maxchars]}")
            if out:
                clipped = out[:maxchars] + ("…" if len(out) > maxchars else "")
                # Tag every continuation line so parallel sessions stay readable.
                tagged = clipped.replace("\n", f"\n          │({sess_short}) ")
                print(f"          │({sess_short}) output ({len(out)} chars): {tagged}")
            if meta.get("stubbed") or meta.get("outputPath"):
                print(f"          │({sess_short}) [oversized → saved at {meta.get('outputPath', '?')}]")
        elif status == "error":
            print(f"[{ts}] ({sess_short}) ✗ {tool} ERROR: {str(state.get('error'))[:maxchars]}")
        else:
            print(f"[{ts}] ({sess_short}) · {tool} {status}")
        sys.stdout.flush()
