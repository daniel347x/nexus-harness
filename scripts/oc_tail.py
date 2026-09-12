#!/usr/bin/env python3
"""oc_tail.py — show the last N messages' text/tool parts of an OpenCode session (truncated).

Usage: python3 oc_tail.py SID [N] [CHARS]
"""
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:4096"

sid = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 4
chars = int(sys.argv[3]) if len(sys.argv) > 3 else 900

with urllib.request.urlopen(f"{BASE}/session/{sid}/message", timeout=60) as r:
    msgs = json.load(r)

print(f"SESSION {sid}: {len(msgs)} messages total; showing last {n}")
for m in msgs[-n:]:
    info = m.get("info", {})
    role = info.get("role", "?")
    model = f"{info.get('providerID')}/{info.get('modelID')}" if role == "assistant" else ""
    t = info.get("tokens") or {}
    c = t.get("cache") or {}
    print(f"\n{'='*90}\n[{role}] {model} agent={info.get('agent')} err={str(info.get('error'))[:150] if info.get('error') else ''}")
    if role == "assistant":
        print(f"  tokens: in={t.get('input')} out={t.get('output')} reas={t.get('reasoning')} cRead={c.get('read')} cWrite={c.get('write')} cost={info.get('cost')}")
    for p in m.get("parts", []):
        ptype = p.get("type")
        if ptype == "text":
            txt = p.get("text", "")
            print(f"  --TEXT ({len(txt)} chars)--")
            print("  " + txt[:chars].replace("\n", "\n  "))
            if len(txt) > chars:
                print(f"  ...[+{len(txt)-chars} more chars]")
        elif ptype == "reasoning":
            txt = p.get("text", "")
            print(f"  --REASONING ({len(txt)} chars)-- {txt[:300]}...")
        elif ptype == "tool":
            state = p.get("state", {})
            tool = p.get("tool", "?")
            status = state.get("status")
            inp = json.dumps(state.get("input", {}), default=str)[:350]
            out = str(state.get("output", ""))[:350]
            print(f"  --TOOL {tool} [{status}]--")
            print(f"    input: {inp}")
            if status in ("completed", "error"):
                print(f"    output: {out}")
        elif ptype == "step-start":
            pass
        else:
            print(f"  --{ptype}-- {str(p)[:200]}")
