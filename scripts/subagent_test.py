#!/usr/bin/env python3
"""subagent_test.py — end-to-end native subagent loop test ([ap:Q14ZK5] follow-up).

Proves: primary agent spawns a background/foreground subagent via the `task`
tool; the worker's FINAL text returns to the primary as the tool result.

Modes:
    python3 subagent_test.py run            # create session, navigate TUI, prompt, poll
    python3 subagent_test.py check <SID>    # re-dump parent history + children later
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:4096"
POLL_SECONDS = 100

PRIMARY_PROMPT = (
    "Use the task tool exactly once. Call it with subagent_type set to 'general' "
    "and prompt set to: 'This is a trivial test. Reply with exactly this string and "
    "nothing else: WORKER-DONE-42'. "
    "After the subagent result returns to you, make your final reply exactly: "
    "RECEIVED: <the subagent's result text>. Do not use any other tools."
)


def call(method, path, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if not raw:
                return r.status, None
            ct = r.headers.get("content-type", "")
            return r.status, (json.loads(raw) if "json" in ct else raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:400]


def dump_history(sid, label):
    status, msgs = call("GET", f"/session/{sid}/message?limit=50")
    print(f"\n=== {label} ({sid}) — {len(msgs) if isinstance(msgs, list) else '?'} messages ===")
    if not isinstance(msgs, list):
        print(" ", status, str(msgs)[:200])
        return msgs
    for m in msgs:
        info = m.get("info", {})
        role = info.get("role", "?")
        for p in m.get("parts", []):
            ptype = p.get("type")
            if ptype == "text":
                print(f"  [{role}/text] {p.get('text','')[:220]}")
            elif ptype == "tool":
                tool = p.get("tool", "?")
                state = p.get("state", {})
                status_s = state.get("status", "?")
                out = str(state.get("output", ""))[:220]
                inp = str(state.get("input", ""))[:160]
                print(f"  [{role}/tool:{tool} {status_s}] input={inp}")
                if out:
                    print(f"      output={out}")
            elif ptype == "reasoning":
                print(f"  [{role}/reasoning] ({len(p.get('text',''))} chars)")
    return msgs


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"

    if mode == "check":
        sid = sys.argv[2]
        dump_history(sid, "PARENT")
        status, kids = call("GET", f"/session/{sid}/children")
        print("\nCHILDREN:", json.dumps(kids, default=str)[:300])
        if isinstance(kids, list):
            for k in kids:
                kid = k.get("id") if isinstance(k, dict) else k
                dump_history(kid, "CHILD")
        return

    # --- run mode ---
    print("STEP 1: create session")
    status, sess = call("POST", "/session", {})
    sid = sess["id"]
    print(f"  session: {sid} (HTTP {status})")

    print("STEP 2: navigate the attached TUI to it (watch your terminal!)")
    print(" ", call("POST", "/tui/select-session", {"sessionID": sid}))
    time.sleep(2)

    print("STEP 3: prompt the primary agent (async) to spawn subagent 'general'")
    status, _ = call("POST", f"/session/{sid}/prompt_async",
                     {"parts": [{"type": "text", "text": PRIMARY_PROMPT}]})
    print(f"  prompt_async -> HTTP {status}")

    print(f"STEP 4: polling for completion (up to {POLL_SECONDS}s)...")
    deadline = time.time() + POLL_SECONDS
    done = False
    while time.time() < deadline:
        status, active = call("GET", "/api/session/active")
        busy = bool(active.get("data")) if isinstance(active, dict) else False
        status2, msgs = call("GET", f"/session/{sid}/message?limit=50")
        if isinstance(msgs, list) and msgs:
            last = msgs[-1]
            info = last.get("info", {})
            has_final_text = any(p.get("type") == "text" for p in last.get("parts", []))
            if info.get("role") == "assistant" and has_final_text and not busy:
                done = True
                break
        time.sleep(3)
        print("  ...still working" if busy else "  ...waiting")

    print("\nRESULT:", "COMPLETED" if done else "TIMEOUT (use: subagent_test.py check " + sid + ")")
    dump_history(sid, "PARENT")
    status, kids = call("GET", f"/session/{sid}/children")
    print("\nCHILDREN:", json.dumps(kids, default=str)[:400])
    if isinstance(kids, list):
        for k in kids:
            kid = k.get("id") if isinstance(k, dict) else k
            dump_history(kid, "CHILD")


if __name__ == "__main__":
    main()
