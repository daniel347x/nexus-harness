#!/usr/bin/env python3
"""sess_tree.py — live session tree: recent sessions, parent/child links, models.
Usage: python3 scripts/sess_tree.py [PORT] [N]
Shows the N most recently updated sessions with parentID links (workers are children
of the conductor session that dispatched them).
"""
import json, sys, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 14

d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/session", timeout=60))
ss = d if isinstance(d, list) else d.get("sessions", [])
by_id = {s.get("id"): s for s in ss}
ss.sort(key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)
print(f"total sessions: {len(ss)}")
for s in ss[:N]:
    sid = s.get("id")
    parent = s.get("parentID")
    ptag = ""
    if parent:
        pt = (by_id.get(parent) or {}).get("title") or "?"
        ptag = f"  ↳child of: {pt[:40]}"
    t = s.get("time") or {}
    model = s.get("model") or {}
    mid = model.get("modelID") or s.get("modelID") or "?"
    pid = model.get("providerID") or s.get("providerID") or "?"
    print(f"{sid} | {pid}/{mid} | {(s.get('title') or '')[:52]}{ptag}")
