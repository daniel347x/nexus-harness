#!/usr/bin/env python3
"""dump_tool_state.py — dump full JSON state of every tool part in a session.
Usage: python3 scripts/dump_tool_state.py PORT SESSION_ID
"""
import json, sys, urllib.request

PORT, SID = sys.argv[1], sys.argv[2]
d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/session/{SID}/message", timeout=60))
msgs = d if isinstance(d, list) else d.get("messages", [])
for m in msgs:
    for p in (m.get("parts") or []):
        if p.get("type") == "tool":
            state = p.get("state") or {}
            keep = {k: state.get(k) for k in ("status", "error", "output", "metadata") if state.get(k) is not None}
            out = keep.get("output")
            if isinstance(out, str) and len(out) > 700:
                keep["output"] = out[:700] + "…"
            print("TOOL:", p.get("tool"))
            print(json.dumps(keep, indent=1, default=str)[:1600])
            print("=" * 60)
