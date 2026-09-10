#!/usr/bin/env python3
"""oc.py — tiny CLI over the OpenCode server API (companion prototype tool).

Usage:
    python3 oc.py list                        # sessions (id | title | dir | created)
    python3 oc.py events [SECONDS]            # sample the SSE /event stream
    python3 oc.py send SID TEXT [--noreply]   # POST /session/{sid}/message
    python3 oc.py history SID [LIMIT]         # GET  /session/{sid}/message
    python3 oc.py tui-append TEXT             # type TEXT into the attached TUI's input box
    python3 oc.py tui-select SID              # navigate the attached TUI to session SID
    python3 oc.py tui-submit                  # press Enter in the attached TUI
    python3 oc.py abort SID                   # interrupt a running generation

Env: OPENCODE_BASE (default http://127.0.0.1:4096)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("OPENCODE_BASE", "http://127.0.0.1:4096").rstrip("/")


def call(method, path, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and "json" in r.headers.get("content-type", "") else raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:400]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]

    if cmd == "list":
        status, sessions = call("GET", "/session")
        for s in sorted(sessions, key=lambda x: -x["time"]["created"]):
            print(f'{s["id"]}  | {s.get("title","")[:48]:48} | {s.get("directory","")[:40]:40} | {s["time"]["created"]}')

    elif cmd == "events":
        secs = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        req = urllib.request.Request(BASE + "/event")
        end = time.time() + secs
        with urllib.request.urlopen(req, timeout=secs + 5) as r:
            while time.time() < end:
                line = r.readline().decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    ev = json.loads(line[5:])
                    props = ev.get("properties", {})
                    sid = props.get("sessionID", "")
                    print(f'{ev["type"]:38} {sid[:26]:26} {json.dumps({k:v for k,v in props.items() if k not in ("info","part","delta","tokens")})[:110]}')

    elif cmd == "send":
        sid, text = sys.argv[2], sys.argv[3]
        noreply = "--noreply" in sys.argv
        status, resp = call("POST", f"/session/{sid}/message",
                            {"parts": [{"type": "text", "text": text}], "noReply": noreply})
        print(status, json.dumps(resp, default=str)[:300])

    elif cmd == "history":
        sid = sys.argv[2]
        limit = sys.argv[3] if len(sys.argv) > 3 else "10"
        status, msgs = call("GET", f"/session/{sid}/message?limit={limit}")
        if isinstance(msgs, list):
            for m in msgs:
                info = m.get("info", {})
                texts = [p.get("text", "")[:90] for p in m.get("parts", []) if p.get("type") == "text"]
                print(f'{info.get("role","?"):9} {info.get("id","")[:24]:24} {" / ".join(texts)[:120]}')
        else:
            print(status, str(msgs)[:300])

    elif cmd == "tui-append":
        print(*call("POST", "/tui/append-prompt", {"text": sys.argv[2]}))

    elif cmd == "tui-select":
        print(*call("POST", "/tui/select-session", {"sessionID": sys.argv[2]}))

    elif cmd == "tui-submit":
        print(*call("POST", "/tui/submit-prompt"))

    elif cmd == "abort":
        print(*call("POST", f"/session/{sys.argv[2]}/abort"))

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
