#!/usr/bin/env python3
"""launch_seeded.py — Manager-side seeded launch per [ap:O2QNOF] §6.
Usage: python3 launch_seeded.py "<title>" "<ignition text>" [providerID modelID [variant]]
Creates the session with the title, GETs it back to verify, then fires the ignition
via prompt_async (fire-and-forget) with the named model. Prints the session id."""
import json, sys, time, urllib.request, urllib.error
# Windows consoles default to cp1252; a title containing '→' or '·' crashed the CREATED print
# AFTER the session existed but BEFORE ignition (Manager-Session-021, 2026-09-21). Force UTF-8 stdout.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
BASE = "http://127.0.0.1:4096"
def req(method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read(); return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:400]
title, text = sys.argv[1], sys.argv[2]
provider = sys.argv[3] if len(sys.argv) > 3 else "openrouter"
model = sys.argv[4] if len(sys.argv) > 4 else "qwen/qwen3.8-max-0902"
variant = sys.argv[5] if len(sys.argv) > 5 else None
st, s = req("POST", "/session", {"title": title})
if st != 200 or not s: print("CREATE FAILED", st, s); sys.exit(1)
sid = s.get("id"); print("CREATED", sid, "title:", s.get("title"))
st, g = req("GET", f"/session/{sid}")
print("VERIFY", st, "id:", (g or {}).get("id"), "title:", (g or {}).get("title"))
if (g or {}).get("title") != title:
    st, p = req("PATCH", f"/session/{sid}", {"title": title}); print("PATCH", st)
    st, g = req("GET", f"/session/{sid}"); print("RE-VERIFY", st, (g or {}).get("title"))
if (g or {}).get("title") != title: print("TITLE NOT VERIFIED — not igniting"); sys.exit(2)
body = {"model": {"providerID": provider, "modelID": model}, "parts": [{"type": "text", "text": text}]}
if variant: body["variant"] = variant
st, p = req("POST", f"/session/{sid}/prompt_async", body)
print("IGNITION prompt_async ->", st)
time.sleep(3)
st, msgs = req("GET", f"/session/{sid}/message")
print("messages after 3s:", len(msgs) if isinstance(msgs, list) else msgs)
st, status = req("GET", "/session/status")
print("status entry:", (status or {}).get(sid) if isinstance(status, dict) else status)
