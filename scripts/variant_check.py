#!/usr/bin/env python3
"""variant_check.py — wire-truth check of the thinking variant + reasoning volume
of a session's assistant turns. Usage: python3 scripts/variant_check.py PORT SESSION_ID [N]
"""
import json, sys, urllib.request

PORT, SID = sys.argv[1], sys.argv[2]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 5
d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/session/{SID}/message", timeout=60))
msgs = d if isinstance(d, list) else d.get("messages", [])
infos = [m.get("info", m) for m in msgs]
a = [x for x in infos if x.get("role") == "assistant" and ((x.get("tokens") or {}).get("output") or 0) > 0]
print(f"assistant turns with output: {len(a)}")
for x in a[-N:]:
    t = x.get("tokens") or {}
    print(f"variant: {x.get('variant')} | model: {x.get('providerID')}/{x.get('modelID')} | "
          f"reasoning: {t.get('reasoning')} | output: {t.get('output')} | cacheRead: {(t.get('cache') or {}).get('read')}")
