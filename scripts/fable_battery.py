#!/usr/bin/env python3
"""fable_battery.py — Fable's gating/isolation/async test battery.

Modes:
    python3 fable_battery.py long            # B1+B2: background=true worker, bash sleep 600
    python3 fable_battery.py sentinel        # G2: BANANA-7734 visibility test
    python3 fable_battery.py g1              # G1: can a worker reach the Workflowy MCP tools?
    python3 fable_battery.py sibling         # A1: sibling-isolation (two secrets, cross-check)
    python3 fable_battery.py compact <SID>   # B3: compact the parent mid-run
    python3 fable_battery.py check <SID>     # dump parent history + children (any session)
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:4096"


def call(method, path, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:400]


def new_session(title_hint):
    status, sess = call("POST", "/session", {})
    sid = sess["id"]
    call("PATCH", f"/session/{sid}", {"title": title_hint})
    call("POST", "/tui/select-session", {"sessionID": sid})
    print(f"session {sid} ({title_hint}) created; TUI navigated")
    return sid


def prompt_async(sid, text):
    status, _ = call("POST", f"/session/{sid}/prompt_async",
                     {"parts": [{"type": "text", "text": text}]})
    print(f"prompt_async -> {status}")
    return status


def dump(sid, label="PARENT"):
    status, msgs = call("GET", f"/session/{sid}/message?limit=50")
    print(f"\n=== {label} ({sid}) ===")
    if not isinstance(msgs, list):
        print(status, str(msgs)[:200]); return
    for m in msgs:
        info = m.get("info", {}); role = info.get("role", "?")
        for p in m.get("parts", []):
            t = p.get("type")
            if t == "text":
                print(f"  [{role}/text] {p.get('text','')[:260]}")
            elif t == "tool":
                st = p.get("state", {})
                print(f"  [{role}/tool:{p.get('tool','?')} {st.get('status','?')}] in={str(st.get('input',''))[:200]}")
                if st.get("output"):
                    print(f"      out={str(st.get('output'))[:260]}")
            elif t == "reasoning":
                print(f"  [{role}/reasoning] ({len(p.get('text',''))} ch)")
    status2, kids = call("GET", f"/session/{sid}/children")
    if isinstance(kids, list) and kids:
        print(f"--- {len(kids)} children:")
        for k in kids:
            print(f"    {k.get('id')} | {k.get('title','')[:50]} | tokens={k.get('tokens')}")


def main():
    mode = sys.argv[1]

    if mode == "long":
        sid = new_session("f7b21c04 - [B2 long-run background worker]")
        prompt_async(sid, (
            "Use the task tool exactly once with background=true, subagent_type 'general', "
            "description 'B2 long-run', and prompt: 'Use the bash tool to run exactly this command: "
            "sleep 600 && echo LONG-RUN-DONE-9951 . Then reply with exactly: LONG-RUN-DONE-9951'. "
            "After spawning it in the background, reply with exactly: SPAWNED-BACKGROUND"))
        print("LONG-RUN launched. Check in ~12 min:  fable_battery.py check " + sid)

    elif mode == "sentinel":
        sid = new_session("a91ce577 - [G2 sentinel isolation]")
        call("POST", f"/session/{sid}/message",
             {"parts": [{"type": "text", "text": "SENTINEL LINE: BANANA-7734 (injected, noReply)."}],
              "noReply": True})
        time.sleep(1)
        prompt_async(sid, (
            "Use the task tool exactly once, subagent_type 'general', prompt: "
            "'Do you see the string BANANA-7734 anywhere in your context? Answer YES or NO, then stop.' "
            "Then reply with exactly: SENTINEL-RESULT: <the worker's exact answer>"))

    elif mode == "g1":
        sid = new_session("c4d82e19 - [G1 MCP inheritance]")
        prompt_async(sid, (
            "Use the task tool exactly once, subagent_type 'general', prompt: "
            "'List the names of ALL tools available to you. Then: if any tool relates to Workflowy "
            "(names may contain workflowy, glimpse, anchor, node, or system), call the system/ping-style "
            "Workflowy tool (verb ping) and report its raw result. If no Workflowy tools exist, reply "
            "exactly NO-MCP-TOOLS followed by your full tool list.' "
            "Then reply with exactly: G1-RESULT: <the worker's final text>"))

    elif mode == "sibling":
        sid = new_session("e5f60a23 - [A1 sibling isolation]")
        prompt_async(sid, (
            "Use the task tool TWICE (two separate calls). First call: subagent_type 'general', prompt: "
            "'Your secret word is ALPHA-RED-11. Question: do you see ANY other secret word (such as one "
            "starting with BETA) anywhere in your context? Reply exactly: SIB1: <YES or NO> <words seen>'. "
            "Second call: subagent_type 'general', prompt: 'Your secret word is BETA-BLUE-22. Question: "
            "do you see ANY other secret word (such as one starting with ALPHA) anywhere in your context? "
            "Reply exactly: SIB2: <YES or NO> <words seen>'. "
            "Then reply with exactly: A1-RESULTS: <first worker reply> | <second worker reply>'"))

    elif mode == "agentsmd":
        sid = new_session("b8e41f02 - [AGENTS.md inheritance test]")
        prompt_async(sid, (
            "Answer from your instructions only, without using any tools, in one sentence: "
            "what do your instructions say to do when given the command 'Load GLIMPSE'? "
            "Then use the task tool exactly once with subagent_type 'general' and prompt: "
            "'Answer from your instructions only, without using any tools, in one sentence: "
            "do your instructions contain a Load GLIMPSE section, and what does it say to do?' "
            "Then reply with exactly this format: PRIMARY: <your answer> || SUB: <the worker's answer>"))
        print("check in ~60s: fable_battery.py check " + sid)

    elif mode == "compact":
        sid = sys.argv[2]
        print("compact ->", call("POST", f"/session/{sid}/compact"))

    elif mode == "check":
        dump(sys.argv[2])

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
