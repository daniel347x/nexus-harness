#!/usr/bin/env python3
"""Live probe of the OpenCode server API surface (v1.18.30) — [ap:4W964T] verification.

Findings so far drove this probe: routes under /session/:id/* require workspace
routing (WorkspaceRoutingMiddleware); without a resolvable `directory` the POST
routes fall through to the SPA HTML. This script maps what actually works.

Run: python3 probe_server.py [base_url]   (default http://127.0.0.1:4096)
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:4096").rstrip("/")


def call(method, path, body=None, timeout=8, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            ct = r.headers.get("content-type", "")
            return r.status, ct, raw
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("content-type", ""), e.read()
    except Exception as e:
        return None, "", str(e).encode()


def show(label, method, path, body=None, maxlen=350, **kw):
    status, ct, raw = call(method, path, body, **kw)
    text = raw.decode("utf-8", "replace")
    kind = "HTML-SPA-FALLTHROUGH" if text.lstrip().startswith("<!doctype") else text[:maxlen]
    print(f"{label}: {method} {path} -> {status} [{ct.split(';')[0]}] {kind}")
    return status, text


def main():
    # 1. Session list with directories (workspace routing inputs)
    status, text = show("LIST", "GET", "/session")
    sessions = json.loads(text) if status == 200 else []
    dirs = {}
    for s in sessions:
        print("   ", s["id"][:24], "|", s.get("title", "")[:40], "|", s.get("directory", "NO-DIR")[:80])
        dirs.setdefault(s.get("directory"), []).append(s["id"])

    if not sessions:
        print("no sessions; aborting")
        return
    sid = sessions[0]["id"]
    directory = sessions[0].get("directory") or ""

    # 2. Workspace-routed GET history (bare path + directory query)
    import urllib.parse
    enc = urllib.parse.quote(directory, safe="")
    show("HIST-nodir", "GET", f"/session/{sid}/message")
    show("HIST-dir", "GET", f"/session/{sid}/message?directory={enc}")
    show("HIST-api", "GET", f"/api/session/{sid}/message")

    # 3. POST message: bare, with directory, api-surface prompt, prompt_async
    probe = {"parts": [{"type": "text", "text": "companion probe (noReply)"}], "noReply": True}
    show("POST-nodir", "POST", f"/session/{sid}/message", probe)
    show("POST-dir", "POST", f"/session/{sid}/message?directory={enc}", probe)
    show("POST-async-dir", "POST", f"/session/{sid}/prompt_async?directory={enc}", probe)
    show("POST-api-prompt", "POST", f"/api/session/{sid}/prompt",
         {"prompt": {"text": "companion probe"}})

    # 4. TUI control endpoints (no TUI attached — expect structured error or ok)
    show("TUI-select", "POST", "/tui/select-session", {"sessionID": sid})
    show("TUI-append", "POST", "/tui/append-prompt", {"text": "probe"})

    # 5. SSE event stream sample (5 s) while touching a session
    events = []

    def sample():
        try:
            req = urllib.request.Request(BASE + "/event")
            with urllib.request.urlopen(req, timeout=6) as r:
                end = time.time() + 5
                while time.time() < end:
                    line = r.readline()
                    if not line:
                        break
                    line = line.decode("utf-8", "replace").strip()
                    if line.startswith("data:"):
                        events.append(line[5:].strip()[:200])
        except Exception:
            pass

    t = threading.Thread(target=sample, daemon=True)
    t.start()
    time.sleep(1)
    call("POST", "/session", {})          # create -> should emit session.created
    call("GET", f"/session/{sid}")
    t.join(timeout=8)
    print(f"\nSSE /event sample: {len(events)} events")
    for e in events[:10]:
        print("   ", e)


if __name__ == "__main__":
    main()
