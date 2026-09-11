#!/usr/bin/env python3
"""cache_visibility.py — prompt-cache visibility battery (Priority 1, Sept 2026).

Modes:
    python3 cache_visibility.py sessions                     # all top-level sessions + children, token/cache breakdown
    python3 cache_visibility.py schema                       # SQLite schema of opencode.db (token accounting tables)
    python3 cache_visibility.py messages SID                 # per-message tokens via API (GET /session/{sid}/message)
    python3 cache_visibility.py test PROVIDER MODEL [TURNS] [--sse]
        # empirical cache test: create session (8-hex titled), send TURNS tiny prompts with explicit model,
        # print per-turn cache read/write table; --sse captures usage-bearing SSE events alongside

Env: OPENCODE_BASE (default http://127.0.0.1:4096)
DB:  ~/.local/share/opencode/opencode.db
"""
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("OPENCODE_BASE", "http://127.0.0.1:4096").rstrip("/")
DB = os.path.expanduser("~/.local/share/opencode/opencode.db")


def call(method, path, body=None, timeout=240):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            ctype = r.headers.get("content-type", "")
            return r.status, (json.loads(raw) if raw and "json" in ctype else raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:600]
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}"


def tok_fmt(t):
    t = t or {}
    c = t.get("cache") or {}
    return (f"in={t.get('input', 0):>7} out={t.get('output', 0):>6} reas={t.get('reasoning', 0):>6} "
            f"cRead={c.get('read', 0):>8} cWrite={c.get('write', 0):>8}")


def mode_sessions():
    st, sessions = call("GET", "/session")
    if st != 200:
        print("GET /session ->", st, str(sessions)[:300])
        return
    sessions = sorted(sessions, key=lambda x: -(x.get("time") or {}).get("created", 0))
    print(f"TOP-LEVEL SESSIONS: {len(sessions)}")
    for s in sessions:
        m = s.get("model") or {}
        t = s.get("tokens") or {}
        title = (s.get("title") or "")[:44]
        print(f"{s['id']} | {title:44} | {m.get('providerID', '?')}/{m.get('modelID', '?')[:32]:32} | {tok_fmt(t)} | ${s.get('cost', 0):.4f}")
        st2, kids = call("GET", f"/session/{s['id']}/children", timeout=30)
        if st2 == 200 and kids:
            for k in kids:
                km = k.get("model") or {}
                print(f"    └─child {k['id']} | {(k.get('title') or '')[:36]:36} | {km.get('providerID', '?')}/{km.get('modelID', '?')[:28]:28} | {tok_fmt(k.get('tokens'))} | ${k.get('cost', 0):.4f}")


def mode_schema():
    db = sqlite3.connect(DB)
    cur = db.cursor()
    rows = cur.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    for name, sql in rows:
        n = cur.execute(f"SELECT COUNT(*) FROM [{name}]").fetchone()[0]
        print(f"== TABLE {name} ({n} rows)")
        print(sql)
        sample = cur.execute(f"SELECT * FROM [{name}] LIMIT 1").fetchone()
        if sample:
            cols = [d[0] for d in cur.description]
            for c, v in zip(cols, sample):
                vs = str(v)
                print(f"   {c} = {vs[:400]}")
        print()


def mode_messages(sid):
    st, s = call("GET", f"/session/{sid}")
    if st == 200 and isinstance(s, dict):
        m = s.get("model") or {}
        print(f"SESSION {sid} | {s.get('title')} | {m.get('providerID')}/{m.get('modelID')} | TOTALS {tok_fmt(s.get('tokens'))} | ${s.get('cost', 0):.4f}")
    st, msgs = call("GET", f"/session/{sid}/message")
    if st != 200:
        print("GET messages ->", st, str(msgs)[:300])
        return
    print(f"MESSAGES: {len(msgs)}")
    for i, m in enumerate(msgs):
        info = m.get("info", {}) if isinstance(m, dict) else {}
        role = info.get("role", "?")
        if role == "assistant":
            t = info.get("tokens") or {}
            print(f"[{i:02}] assistant model={info.get('providerID')}/{info.get('modelID')} {tok_fmt(t)} cost=${info.get('cost', 0) or 0:.4f} err={info.get('error')}")
        else:
            print(f"[{i:02}] {role}")


def mode_test(provider, model, turns=3, sse=False):
    hexid = uuid.uuid4().hex[:8]
    title = f"{hexid} - [cache-test {provider}/{model}]"
    st, s = call("POST", "/session", {}, timeout=30)
    if st not in (200, 201) or not isinstance(s, dict) or "id" not in s:
        print("CREATE FAILED:", st, str(s)[:400])
        return
    sid = s["id"]
    call("PATCH", f"/session/{sid}", {"title": title}, timeout=15)
    print(f"SESSION {sid}  title={title}")
    print(f"ROUTE {provider}/{model}  turns={turns}  sse={sse}")

    captured = []
    stop_at = time.time() + turns * 90 + 60
    if sse:
        def reader():
            try:
                req = urllib.request.Request(BASE + "/event")
                with urllib.request.urlopen(req, timeout=turns * 90 + 70) as r:
                    while time.time() < stop_at:
                        line = r.readline().decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        try:
                            ev = json.loads(line[5:])
                        except Exception:
                            continue
                        props = ev.get("properties", {}) or {}
                        etype = ev.get("type", "")
                        if props.get("sessionID") != sid:
                            continue
                        info = props.get("info") if isinstance(props.get("info"), dict) else {}
                        rec = {"type": etype}
                        if info.get("tokens"):
                            rec["tokens"] = info["tokens"]
                            rec["cost"] = info.get("cost")
                            rec["modelID"] = info.get("modelID")
                        if etype in ("session.idle", "session.status") or info.get("tokens"):
                            captured.append(rec)
            except Exception as e:
                captured.append({"type": "SSE-ERROR", "err": f"{type(e).__name__}: {e}"})
        threading.Thread(target=reader, daemon=True).start()
        time.sleep(1)

    rows = []
    for i in range(1, turns + 1):
        body = {
            "parts": [{"type": "text",
                       "text": f"CACHE-TEST turn {i}: Reply with exactly OK-{i} and nothing else. Do not use any tools."}],
            "model": {"providerID": provider, "modelID": model},
        }
        t0 = time.time()
        st, resp = call("POST", f"/session/{sid}/message", body)
        dt = time.time() - t0
        info = resp.get("info", {}) if isinstance(resp, dict) else {}
        toks = info.get("tokens") or {}
        cost = info.get("cost")
        rows.append({"turn": i, "http": st, "secs": round(dt, 1), "tokens": toks, "cost": cost,
                     "model": f"{info.get('providerID')}/{info.get('modelID')}", "error": info.get("error")})
        print(f"TURN {i}: HTTP {st} {dt:5.1f}s model={info.get('providerID')}/{info.get('modelID')} {tok_fmt(toks)} cost={cost} err={str(info.get('error'))[:120] if info.get('error') else ''}")
        if st != 200:
            print("  RAW:", str(resp)[:500])
        time.sleep(2)

    st, s2 = call("GET", f"/session/{sid}", timeout=30)
    if st == 200:
        print(f"SESSION TOTALS (GET /session/{{id}}): {tok_fmt((s2 or {}).get('tokens'))} cost=${(s2 or {}).get('cost', 0):.4f}")

    if sse:
        time.sleep(2)
        print(f"SSE USAGE-BEARING EVENTS CAPTURED: {len(captured)}")
        for c in captured[:16]:
            print("   ", json.dumps(c, default=str)[:220])

    # summary table
    print("\n== PER-TURN CACHE TABLE ==")
    print(f"{'turn':>4} {'http':>4} {'secs':>6} {'input':>7} {'cache.read':>10} {'cache.write':>11} {'output':>6} {'reason':>6} {'cost':>9}")
    for r in rows:
        t = r["tokens"] or {}
        c = t.get("cache") or {}
        print(f"{r['turn']:>4} {r['http']:>4} {r['secs']:>6} {t.get('input', 0):>7} {c.get('read', 0):>10} {c.get('write', 0):>11} {t.get('output', 0):>6} {t.get('reasoning', 0):>6} {str(r['cost']):>9}")
    print(f"\nsession_id={sid}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    mode = sys.argv[1]
    if mode == "sessions":
        mode_sessions()
    elif mode == "schema":
        mode_schema()
    elif mode == "messages":
        mode_messages(sys.argv[2])
    elif mode == "test":
        provider, model = sys.argv[2], sys.argv[3]
        turns = 3
        sse = "--sse" in sys.argv
        rest = [a for a in sys.argv[4:] if not a.startswith("--")]
        if rest:
            turns = int(rest[0])
        mode_test(provider, model, turns=turns, sse=sse)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
