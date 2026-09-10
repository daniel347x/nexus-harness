#!/usr/bin/env python3
"""web_probe.py — inspect what the OpenCode server serves as its web UI.

Prints the root HTML head, asset references, and probes likely app-config
endpoints. Helps answer: which app is served, and how does it pick its
directory/scope (why sessions may appear 'empty').
"""
import re
import sys
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:4096").rstrip("/")

html = urllib.request.urlopen(BASE + "/", timeout=8).read().decode("utf-8", "replace")
print("=== ROOT HTML (first 900 chars) ===")
print(html[:900])
print("\n=== ASSET REFS ===")
for m in re.findall(r'(?:src|href)="([^"]+)"', html)[:20]:
    print(" ", m)
print("\n=== INLINE CONFIG SNIPPETS ===")
for m in re.findall(r'<script[^>]*>(.{0,400}?)</script>', html, re.S)[:4]:
    if m.strip():
        print(" ", m.strip()[:380])

for probe in ["/api/instance", "/instance", "/api/directory", "/api/workspace",
              "/api/config", "/config", "/api/session?limit=5", "/app.json", "/manifest.json"]:
    try:
        r = urllib.request.urlopen(BASE + probe, timeout=4)
        body = r.read(300).decode("utf-8", "replace")
        ct = r.headers.get("content-type", "")
        if "json" in ct:
            print(f"\nPROBE {probe} -> {r.status} {ct}: {body[:280]}")
    except Exception:
        pass
