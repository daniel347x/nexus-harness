#!/usr/bin/env python3
"""provider_ids.py — look up models.dev provider IDs (what `opencode auth login -p` expects).

Usage: python3 provider_ids.py [substring ...]   (default: moon kimi openai)
Tries a browser User-Agent, then falls back to any local OpenCode catalog cache.
"""
import glob
import json
import os
import sys
import urllib.request

subs = [s.lower() for s in sys.argv[1:]] or ["moon", "kimi", "openai"]


def load():
    req = urllib.request.Request(
        "https://models.dev/api.json",
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
    )
    try:
        return json.load(urllib.request.urlopen(req, timeout=20)), "models.dev (remote)"
    except Exception as e:
        print(f"remote fetch failed ({e}); trying local caches...", file=sys.stderr)
    home = os.path.expanduser("~")
    for pat in [f"{home}/.cache/opencode/**/api.json", f"{home}/.cache/opencode/**/*.json",
                f"{home}/.local/share/opencode/**/*.json"]:
        for path in glob.glob(pat, recursive=True):
            try:
                if os.path.getsize(path) > 500_000:  # catalog-sized files only
                    d = json.load(open(path))
                    if isinstance(d, dict) and any(isinstance(v, dict) and "models" in v for v in list(d.values())[:5]):
                        return d, path
            except Exception:
                pass
    raise SystemExit("no catalog found")


data, source = load()
print(f"# source: {source}")
for key in sorted(data):
    prov = data[key]
    if not isinstance(prov, dict):
        continue
    name = str(prov.get("name", ""))
    hay = (key + " " + name).lower()
    if any(s in hay for s in subs):
        models = prov.get("models", {})
        sample = list(models.keys())[:4]
        print(f"id={key!r:22} name={name!r:24} models={len(models)} sample={sample}")
