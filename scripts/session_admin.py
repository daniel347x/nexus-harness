#!/usr/bin/env python3
"""session_admin.py — session inspection & titling utility.

Modes:
    python3 session_admin.py spec <path>          # show ops for exact path in saved OpenAPI json
    python3 session_admin.py show <SID>           # one session's full record (incl. parentID/title)
    python3 session_admin.py rename <SID> <TITLE> # try PATCH then PUT /session/{sid} with {title}
    python3 session_admin.py all                  # every session incl. children, with parentID flags
"""
import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:4096"


def call(method, path, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]


def main():
    mode = sys.argv[1]

    if mode == "spec":
        spec = json.load(open(sys.argv[2]))
        target = sys.argv[3]
        node = spec["paths"].get(target, {})
        for method, op in node.items():
            if method not in ("get", "post", "put", "patch", "delete"):
                continue
            print(method.upper(), target, "-", op.get("summary", ""))
            rb = op.get("requestBody")
            if rb:
                print("   body:", json.dumps(rb["content"]["application/json"]["schema"])[:500])

    elif mode == "show":
        sid = sys.argv[2]
        status, s = call("GET", f"/session/{sid}")
        print(status, json.dumps(s, indent=1, default=str)[:900])
        status2, kids = call("GET", f"/session/{sid}/children")
        print("children:", json.dumps(kids, default=str)[:400])

    elif mode == "rename":
        sid, title = sys.argv[2], sys.argv[3]
        for method in ("PATCH", "PUT", "POST"):
            status, resp = call(method, f"/session/{sid}", {"title": title})
            print(f"{method} -> {status}: {json.dumps(resp, default=str)[:200] if resp else ''}")
            if status in (200, 204):
                st2, s2 = call("GET", f"/session/{sid}")
                print("title now:", (s2 or {}).get("title"))
                return

    elif mode == "all":
        status, sessions = call("GET", "/session")
        for s in sorted(sessions, key=lambda x: -x["time"]["created"]):
            parent = s.get("parentID") or ""
            flag = "CHILD " if parent else "      "
            print(f'{flag}{s["id"][:26]:26} | {s.get("title","")[:44]:44} | parent={parent[:20]}')


if __name__ == "__main__":
    main()
