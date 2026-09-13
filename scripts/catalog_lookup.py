#!/usr/bin/env python3
"""catalog_lookup.py — resolve exact model IDs + context/output limits from the
live OpenCode server's provider catalog (models.dev data the server holds).
Usage: python3 scripts/catalog_lookup.py [PORT] [keyword ...]
Default keywords cover the day-one cast.
"""
import json, sys, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "4096"
KEYS = sys.argv[2:] or ["kimi-k3", "opus-5", "fable-5", "gemini-3.8-flash", "astra", "gpt-6", "qwen3.8-max"]

d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/config/providers", timeout=90))
provs = d.get("providers") or (d.get("data") or {}).get("providers") or []
if not provs:
    print("UNEXPECTED SHAPE — top-level keys:", list(d.keys())[:10])
    sys.exit(1)

hits = 0
for p in provs:
    pid = p.get("id", "?")
    models = p.get("models") or {}
    items = models.items() if isinstance(models, dict) else [(m.get("id"), m) for m in models]
    for mid, m in items:
        mid = str(mid)
        if any(k.lower() in mid.lower() for k in KEYS):
            lim = (m.get("limit") or {})
            print(f"{pid}/{mid}  ctx={lim.get('context')}  out={lim.get('output')}")
            hits += 1
print(f"--- {hits} hits for keywords: {KEYS}")
