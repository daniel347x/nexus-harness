#!/usr/bin/env python3
"""variant_probe.py — verify agent-file `variant:` frontmatter flows to dispatched subagents.

Dispatches one-word tasks to kimi-k3 (expect variant=max) and qwen3-max (expect
variant=xhigh) via the task tool from a probe session, finds the child sessions by
parentID, and reads each child's assistant-message wire record (variant + model +
reasoning tokens). Usage: python3 scripts/variant_probe.py [PORT]
"""
import json, sys, time, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
BASE = f"http://127.0.0.1:{PORT}"
EXPECT = {"kimi-k3": "max", "qwen3-max": "xhigh"}

def req(method, path, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

s = req("POST", "/session", {"title": "variant-probe"})
sid = s.get("id") or s.get("sessionID")
print("PROBE SESSION:", sid)

t0 = time.time()
req("POST", f"/session/{sid}/message", {
    "model": {"providerID": "openrouter", "modelID": "qwen/qwen3.8-max-0902"},
    "parts": [{"type": "text", "text":
        "Use the task tool exactly twice, sequentially. FIRST: subagent_type='kimi-k3', "
        "description='variant ping', prompt='Reply with exactly one word: PONG'. "
        "Wait for it to finish. SECOND: subagent_type='qwen3-max', description='variant ping', "
        "prompt='Reply with exactly one word: PONG'. Then report both results in one line each."}],
})
print(f"dispatch turn took {time.time()-t0:.0f}s")

# find children
time.sleep(2)
allss = req("GET", "/session")
kids = [x for x in allss if x.get("parentID") == sid]
print(f"child sessions: {len(kids)}")
ok = 0
for k in kids:
    kid = k.get("id")
    msgs = req("GET", f"/session/{kid}/message")
    infos = [m.get("info", m) for m in (msgs if isinstance(msgs, list) else msgs.get("messages", []))]
    a = [x for x in infos if x.get("role") == "assistant" and ((x.get("tokens") or {}).get("output") or 0) > 0]
    if not a:
        print(f"{kid} ({k.get('title','')[:40]}): no assistant output yet")
        continue
    last = a[-1]
    t = last.get("tokens") or {}
    print(f"child {kid} | title: {(k.get('title') or '')[:45]} | model: {last.get('providerID')}/{last.get('modelID')} "
          f"| variant: {last.get('variant')} | reasoning: {t.get('reasoning')}")
    ok += 1
print(f"children inspected: {ok} — expected variants: {EXPECT}")
