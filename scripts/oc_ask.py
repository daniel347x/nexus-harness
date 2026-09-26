#!/usr/bin/env python3
"""oc_ask.py — ONE SEAT on a warm base package ([ap:AOHAS5]): [package][policy + task] → answer.

    python -X utf8 scripts\\oc_ask.py --package <id|name> --delta task.md [--policy policies\\single_answer.txt]
                                     [--agent opus55] [--model anthropic/claude-opus-5-5] [--variant high]
                                     [--title "…"] [--answer-to "[ap:X]" [--answer-title "…"]] [--no-wait] [--timeout 900]

What it does, in order:
  1. resolves the package and its warmth belief for agent|model; if never warmed / stale for this agent it
     WARMS FIRST: a fresh session receives the package as its only message and replies ACK — that session is
     the FORK SOURCE;
  2. FORKS the warm session (its history = [package] + ACK, byte-identical to the cached prefix by construction)
     and sends ONE block: the rendered policy + task;
  3. waits (unless --no-wait), prints every turn's cache read/write/output/cost and the total;
  4. classifies the FIRST turn against the registry (hit ≥ 0.9 × warm prefix) and records hit/miss;
     a miss is printed loudly and marks the base cold so the next seat re-warms;
  5. with --answer-to, captures the final assistant text as a child Anchor Point under that handle
     (in parts if large) — the model itself never touches Workflowy in a zero-tool seat.

POLICY file — `key: value` lines (# comments). Keys:
    tool_budget: 0            total tool calls allowed (0 = answer directly, no tools)
    snippet_budget: 0         beacon.snippet reads allowed (subset of tool_budget)
    output_cap_tokens: 6000   soft cap on the final answer
    stop_at_context_pct: 30   check context_status; land what you have at this fraction
    tests: never              never | prescribe (write the table, do not run) | run
    deliver: reply            reply (the script captures your last message) | workflowy:<handle> (you write there)
    output_shape: …           one line describing the shape of the answer wanted
    must_not: a; b; c         semicolon-separated prohibitions
"""
from __future__ import annotations

import argparse, asyncio, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import CONFIG_SOURCE, Workflowy, ap_core, current_conductor, load_config, oc_request, split_session_turns, today, verify_manager_session  # noqa: E402
from oc_pack import (DEFAULT_MODEL, SEP, archive_session, do_warm, fmt_turn, fork_session, load_registry, record_hit,  # noqa: E402
                     resolve_pkg, send_parts, tok, wait_idle, warm_key, warm_state, host_path)

POLICY_DEFAULTS = {"tool_budget": "0", "snippet_budget": "0", "output_cap_tokens": "6000", "stop_at_context_pct": "30",
                   "tests": "never", "deliver": "reply", "output_shape": "", "must_not": ""}

def load_policy(path: str | None) -> dict:
    pol = dict(POLICY_DEFAULTS)
    if path:
        for raw in host_path(path).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            k, _, v = line.partition(":")
            pol[k.strip()] = v.strip()
    return pol

# @beacon[
#   id=auto-beacon@render_policy-v660,
#   role=render_policy,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def render_policy(pol: dict) -> str:
    tb, sb = int(pol["tool_budget"]), int(pol["snippet_budget"])
    lines = [f"{SEP} SEAT POLICY {SEP}",
             "You are one seat on the shared base package above. The package is your complete reference material — treat it as already read; do not re-read its sources."]
    if tb == 0:
        lines.append("- TOOLS: none. Do not call any tool. Think as long as you need, then answer directly in your reply.")
    else:
        lines.append(f"- TOOLS: at most {tb} tool calls in total for this seat, all counted. Plan them before the first one; prefer parallel calls in one turn where independent."
                     + (f" Of those, at most {sb} may be beacon.snippet reads." if sb else " No beacon.snippet reads."))
    lines.append(f"- OUTPUT: your final answer is at most ~{int(pol['output_cap_tokens']):,} tokens. If a written artifact may exceed ~40 KB, write it in parts (never one tool call).")
    lines.append(f"- CONTEXT: if you call context_status and it reports more than {pol['stop_at_context_pct']}% used, stop and land what you have.")
    t = pol["tests"]
    lines.append({"never": "- TESTS: never run tests, builds or long commands in this seat.",
                  "prescribe": "- TESTS: do not run them. Prescribe them — a table of the exact tests you would run, the command, and what a pass/fail would mean — for a cheaper agent to execute.",
                  "run": "- TESTS: you may run tests within your tool budget; pass an explicit `timeout` on any long command."}.get(t, f"- TESTS: {t}"))
    d = pol["deliver"]
    if d.startswith("workflowy:"):
        lines.append(f"- DELIVER: write your answer into Workflowy under {d.split(':',1)[1].strip()} (in parts if large); reply with the handle you created.")
    else:
        lines.append("- DELIVER: your final message IS the deliverable; a script captures it verbatim. Do not write to Workflowy or to disk.")
    if pol.get("output_shape"):
        lines.append(f"- SHAPE: {pol['output_shape']}")
    if pol.get("must_not"):
        for item in [x.strip() for x in pol["must_not"].split(";") if x.strip()]:
            lines.append(f"- MUST NOT: {item}")
    return "\n".join(lines) + "\n"

# @beacon[
#   id=auto-beacon@capture_answer-ajnd,
#   role=capture_answer,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def capture_answer(parent: str, title: str, text: str) -> str:
    """Capture the answer under `parent` as one AP, appending in parts if large (the daemon accepts large content;
    the parts exist so a Workflowy note edit never exceeds ~60 KB at a time)."""
    CH = 60_000
    async with Workflowy() as wf:
        first, rest = text[:CH], text[CH:]
        sentinel = "\n\n<!-- OC_ASK_CONTINUE -->"
        res = await wf.call("anchor", "point.capture", {"parent_handle": parent, "name": title,
                                                          "content": first + (sentinel if rest else ""), "ap_id": "auto"})
        import json as _j
        j = _j.loads(res) if res.strip().startswith("{") else {}
        uuid = ((j.get("detail") or {}).get("uuid")) or ((j.get("detail") or {}).get("root_node_ids") or [None])[0]
        ap_id = (j.get("detail") or {}).get("ap_id") or ""
        if not uuid:
            raise SystemExit(f"❌ capture failed: {res[:300]}")
        while rest:
            chunk, rest = rest[:CH], rest[CH:]
            await wf.call("node", "edit", {"node_handle": uuid, "note_search": sentinel,
                                           "note_replace": chunk + (sentinel if rest else "")})
        return f"{ap_id} {uuid}".strip()


def stamp_metadata(sid: str, extra: dict) -> None:
    """Merge keys into a session's metadata (PATCH replaces the whole object, so read it first). Best-effort:
    a failure only means the managed-sessions snapshot cannot link this seat's answer."""
    try:
        code, s = oc_request("GET", f"/session/{sid}")
        current = (s.get("metadata") if code == 200 and isinstance(s, dict) else None) or {}
        oc_request("PATCH", f"/session/{sid}", {"metadata": {**current, **extra}})
    except Exception as e:  # noqa: BLE001
        print(f"   (note: could not stamp {list(extra)} on {sid[:12]}: {str(e)[:120]})")

# @beacon[
#   id=auto-beacon@main-qilf,
#   role=main,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--package", required=True); ap.add_argument("--delta", help="file with the task text")
    ap.add_argument("--delta-text", help="task text inline (small tasks)")
    ap.add_argument("--policy", help="policy file (see docstring); default = single answer, zero tools")
    ap.add_argument("--agent"); ap.add_argument("--model", default=DEFAULT_MODEL); ap.add_argument("--variant")
    ap.add_argument("--title"); ap.add_argument("--answer-to", help="capture the final reply as a child AP of this handle")
    ap.add_argument("--answer-title"); ap.add_argument("--no-wait", action="store_true")
    ap.add_argument("--timeout", type=int, default=900); ap.add_argument("--force-cold", action="store_true", help="skip the auto-warm")
    ap.add_argument("--parent", help="conductor session id: an auto-warm becomes its child; seats record it in metadata")
    ap.add_argument("--program", help="program handle for session metadata, e.g. [ap:B6900D]")
    ap.add_argument("--socket", help="the socket this seat fills when it does a worker's job, e.g. [ap:X] or a node UUID: stamped in "
                                      "metadata so the managed-sessions snapshot shows the socket's For-the-human report")
    ap.add_argument("--keep", action="store_true", help="do not archive the seat session when done")
    a = ap.parse_args()
    if not a.delta and not a.delta_text:
        raise SystemExit("❌ give --delta FILE or --delta-text")
    task = host_path(a.delta).read_text(encoding="utf-8") if a.delta else a.delta_text
    pol = load_policy(a.policy)
    delta = render_policy(pol) + f"\n{SEP} TASK {SEP}\n{task.strip()}\n"

    reg = load_registry(); pid, entry = resolve_pkg(reg, a.package)
    key = warm_key(a.agent, a.model)
    state, w = warm_state(entry, key)
    print(f"📦 {entry['name']} ({pid}) ~{entry['est_tokens']:,} tok · seat [{key}] · base belief: {state}")
    if (state != "warm" or not (w or {}).get("sid")) and not a.force_cold:
        print(f"   → warming first ({'never warmed for this agent/model' if state == 'never' else 'stale or no fork source'})")
        w = do_warm(reg, pid, a.agent, a.model, parent=a.parent, program=a.program)
        reg = load_registry()
    if not (w or {}).get("sid"):
        raise SystemExit("❌ no warm session to fork from — run `oc_pack warm` first (or drop --force-cold)")
    expect = (w or {}).get("prefix_tokens")

    mgr = load_config().get("manager_session", "?")
    if mgr != "?":   # a stale config number is synced to the newest session Dock (Manager-Session-057); an unreachable daemon leaves it as is
        _, mgr = asyncio.run(verify_manager_session(str(mgr), CONFIG_SOURCE))
    label = a.title or f"ask · {entry['name']} · {today()} · M{mgr}"
    title = label
    meta = {"kind": "seat", "package": pid, "manager_session": str(mgr), "policy": a.policy or "single_answer(default)"}
    if a.program: meta["program"] = a.program
    if a.parent: meta["conductor"] = a.parent
    if a.socket: meta["socket"] = a.socket
    if a.answer_to: meta["answer_to"] = a.answer_to
    if a.program:   # stamp the conductor that started this seat: metadata + a `[ap:PROG]-NNN ▸ seat · …` title ([ap:HXRRRB])
        try:
            cond = asyncio.run(current_conductor(a.program))
        except Exception as e:  # noqa: BLE001
            cond = None
            print(f"   (note: conductor lookup for {a.program} failed: {str(e)[:120]}; seat stamped with the program only)")
        core = ap_core(a.program)
        if cond and core:
            meta["conductor_sid"], meta["conductor_n"] = cond
            title = f"[ap:{core}]-{cond[1]:03d} ▸ seat · {label}"
        elif core:
            title = f"[ap:{core}] ▸ seat · {label}"
    sid = fork_session(w["sid"], title, metadata=meta)
    send_parts(sid, [delta], a.agent, a.model, a.variant)
    print(f"🚀 forked {w['sid'][:12]} → {sid}  and sent [policy+task] ({len(delta):,} chars)")
    if a.no_wait:
        print("   --no-wait: inspect later with  oc_peek --sid", sid[:12]); return 0

    asst = wait_idle(sid, a.timeout)
    code, session = oc_request("GET", f"/session/{sid}")
    if code != 200 or not isinstance(session, dict):
        raise SystemExit(f"❌ session accounting unavailable (GET → {code}); no seat cost claimed")
    try:
        asst, inherited = split_session_turns(session, asst)
    except ValueError as e:
        raise SystemExit(f"❌ {e}; no seat cost claimed") from e
    if not asst:
        raise SystemExit("❌ no new assistant turn after the fork; inherited history is not an answer")
    total = sum(tok(m["info"])["cost"] for m in asst)
    for k, m in enumerate(asst):
        print(fmt_turn(k, m))
    verdict = record_hit(reg, pid, key, asst[0], expect)
    t0 = tok(asst[0]["info"])
    mark = {"hit": "✅ CACHE HIT", "miss": "🚨 CACHE MISS — base rewritten; marked cold (next seat re-warms). Check: same agent/model? date rolled? package rebuilt?",
            "partial": "⚠️ PARTIAL — first turn read less than expected; inspect",
            "unavailable": "⚠️ Cache registry entry unavailable; some costs, sizes and cache information may be missing"}[verdict]
    print(f"{mark}: first turn read={t0['cache_read']:,} write={t0['cache_write']:,} (expected prefix ≈ {expect or entry['est_tokens']:,})")
    print(f"💵 seat total ${total:.4f} over {len(asst)} turn(s)")

    final_text = "\n".join(p.get("text", "") for p in asst[-1].get("parts", []) if p.get("type") == "text").strip()
    if a.answer_to:
        ttl = a.answer_title or f"🎯 {title}"
        handle = asyncio.run(capture_answer(a.answer_to, ttl, final_text or "(empty reply)"))
        print(f"📝 answer captured under {a.answer_to} → {handle}  ({len(final_text):,} chars)")
        answer_ref = handle.split()[0] if handle.startswith("[ap:") else handle.split()[-1]
        stamp_metadata(sid, {"answer_ap": answer_ref})   # the snapshot shows this answer under the seat
    else:
        print("-" * 100); print(final_text[:4000] + ("\n…[truncated in console; full text in the session]" if len(final_text) > 4000 else ""))
    if not a.keep:
        archive_session(sid)
        print(f"🗄️ seat session archived (still readable: oc_peek --sid {sid[:12]}); --keep to leave it listed")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
