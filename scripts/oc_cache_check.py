#!/usr/bin/env python3
"""oc_cache_check.py — live check that the ChatGPT plan's prompt cache works through OpenCode.

    python -X utf8 scripts\\oc_cache_check.py                    (Windows, repo root as the working directory)
    python -X utf8 scripts\\oc_cache_check.py --model openai/gpt-6-astra#medium --turns 5 --forks 3

One session of N short turns, then F forks of it with one turn each, on the given model (default
openai/gpt-6.1-sol#medium, on Dan's ChatGPT plan). Prints how much of each turn OpenCode recorded as read from the
prompt cache. Every turn after the first, and every fork's first turn, should hit: a session's turns share one cache
route, and a fork shares its source's. On the "Sign in with ChatGPT" route that route is the `session-id` header, which
plugins/chatgpt-cache-affinity.ts sets (OpenAI ignores the body's prompt_cache_key there). A brand-new session's first
turn may hit too, because OpenCode's system prompt and tools are the same in every session; it is reported, not judged.

Exit 0 when every judged turn hit, 1 when any missed, 2 on an error. The test sessions are deleted unless --keep.
Cost: N + F short turns (~25K input tokens each, nearly all of it cached when the check passes).
Per call (the session-id sent, the key OpenAI used): ~/.local/state/opencode-companion/openai-usage.jsonl (WSL).
"""
import argparse
import sys

import oc_client as c


def assistant_tokens(sid):
    return [c.msg_tokens(m) for m in c.oc_messages(sid) if c.msg_type(m) == "assistant"]


def cached(t):
    total = t["input"] + t["cache"]["read"]
    return t["cache"]["read"], total, (100 * t["cache"]["read"] / total if total else 0.0)


# @beacon[
#   id=auto-beacon@oc_cache_check-main,
#   role=main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Live check that the ChatGPT plan's prompt cache works through OpenCode: N turns then F forks; every turn after the first and every fork's first turn must read from the cache (exit 0) · the live proof oc_upgrade.sh cites for chatgpt-cache-affinity.,
# ]
def main() -> int:
    ap = argparse.ArgumentParser(description="Live check: does the ChatGPT plan's prompt cache work through OpenCode?")
    ap.add_argument("--model", default="openai/gpt-6.1-sol#medium", help="provider/model#variant (default: %(default)s)")
    ap.add_argument("--turns", type=int, default=3, help="turns in the session (default: %(default)s)")
    ap.add_argument("--forks", type=int, default=2, help="forks of it, one turn each (default: %(default)s)")
    ap.add_argument("--keep", action="store_true", help="keep the test sessions (default: delete them)")
    args = ap.parse_args()

    created: list[str] = []
    judged = hits = 0
    try:
        _, session = c.oc_create_session(title="oc_cache_check", model=c.parse_model_ref(args.model))
        sid = session["id"]
        created.append(sid)
        print(f"session {sid} · {args.model} · {args.turns} turns, then {args.forks} fork(s)", flush=True)
        for i in range(1, args.turns + 1):
            c.oc_prompt(sid, f"Reply with the single word: turn{i}.")
            c.oc_wait(sid, timeout=180)
        for i, t in enumerate(assistant_tokens(sid), 1):
            read, total, pct = cached(t)
            if i == 1:
                print(f"  turn {i}: cached {read} of {total} ({pct:.0f}%)  first turn, not judged", flush=True)
                continue
            judged += 1
            hits += read > 0
            print(f"  turn {i}: cached {read} of {total} ({pct:.0f}%)  {'HIT' if read else 'MISS'}", flush=True)
        for k in range(1, args.forks + 1):
            _, fork = c.oc_fork(sid)
            fid = fork["id"]
            created.append(fid)
            c.oc_prompt(fid, f"Reply with the single word: fork{k}.")
            c.oc_wait(fid, timeout=180)
            read, total, pct = cached(assistant_tokens(fid)[-1])
            judged += 1
            hits += read > 0
            print(f"  fork {k}, first turn: cached {read} of {total} ({pct:.0f}%)  {'HIT' if read else 'MISS'}",
                  flush=True)
    except Exception as e:  # report and clean up; the exit code says it was not a verdict
        print(f"error: {type(e).__name__}: {e}", flush=True)
        return 2
    finally:
        if args.keep:
            print("kept:", " ".join(created), flush=True)
        else:
            for x in reversed(created):
                try:
                    c.oc_delete(x)
                except Exception:
                    pass
    passed = judged > 0 and hits == judged
    print(f"{'✅' if passed else '❌'} {hits} of {judged} judged turns read from the prompt cache", flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
