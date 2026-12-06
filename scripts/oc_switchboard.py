#!/usr/bin/env python3
"""oc.sh switchboard: the Switchboard's verbs (spec [ap:VXED27] §10), a thin argparse over ``engine.switchboard``.

    oc.sh switchboard watch --session S [--program P] [--owner ADDR] [--with S2 … --all]
    oc.sh switchboard commit --program P --after S --start "[ap:SOCKET]" --agent A [--command quick|dispatch]
    oc.sh switchboard confirm N · cancel N --why TEXT · resume N --ruling "[ap:DECISION]"
    oc.sh switchboard status [--program P] [--since 2h] [--mirror] [--json]
    oc.sh switchboard off --why TEXT [--program P] · on --why TEXT [--program P]
    oc.sh switchboard return-action --id ACTION_ID   # U2's detached action child (internal)
    oc.sh switchboard return-fork-proof --id ACTION_ID --attempt N --candidate KEY [--json]   # U3's return proof (internal)

Every --why also takes --why-file FILE ('-' is stdin): use it, or a quoted heredoc, for long prose and
for any text holding $, a backtick or a quote.

``on --program P`` opts one program into stage 2 (spec [ap:VXED27] §18): its watches are delivered (the owner is woken
when the watched session ends) and its commitments fire (``--then-start`` on ``oc_seat.sh quick · dispatch · fork``,
or ``commit``). No program is opted in until this names it. ``off`` (every program, or one) stops every start and every
Conductor wake the rules make at once (the Manager on duty's rings and conductor_gone's alert go on); looking and
recording go on, a landing is queued for the Conductor's next message, and it names the Conductors left waiting on a
watch. ``on`` without ``--program`` lifts a global ``off``. Exit 0 done · 1 refused (nothing changed).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time


def _since(text: str | None) -> float | None:
    if not text:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd])", text.strip())
    if not m:
        raise SystemExit(f"--since takes a span like 90m, 2h or 1d, not {text!r}")
    return time.time() - float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def _caller() -> str | None:
    return os.environ.get("CC_CONTEXT_EXECUTION_ID") or os.environ.get("OPENCODE_SESSION_ID")


def _print_status(out: dict) -> None:
    sw = out["switch"]
    print(f"📟 Switchboard · {'OFF' if sw['off'] else 'on'}" + (f" ({sw['why']}, by {sw['by']})" if sw["off"] else ""))
    print(f"Commitments live ({len(out['commitments'])}):")
    for c in out["commitments"]:
        print(f"  {c['label']} · {c['state']} · {c['program']} · start [ap:{c['socket']}] on {c.get('agent')} after "
              f"{c.get('after')}" + (f" · {c['reason']}" if c.get("reason") else ""))
    print(f"Watches ({len(out['watches'])}):")
    for w in out["watches"]:
        print(f"  {w['id']} · {w.get('mode')} · {w.get('target')} for {w.get('owner')} · {w.get('program') or '-'} · "
              f"{w['state']}")
    if out.get("digest"):
        print(f"Digest queued ({len(out['digest'])}): " + "; ".join(r["text"][:80] for r in out["digest"][:5]))
    if "mirror" in out:
        m = out["mirror"]
        print(f"Stage 1 (mirror): {m['waits']} wait(s) mirrored · would have woken {m['would_have_woken']} · "
              f"{m['matched']} within a minute of the wait's own return")
    print(f"Journal ({len(out['events'])} event(s)):")
    for e in out["events"][-40:]:
        print(f"  {time.strftime('%H:%M:%S', time.gmtime(e['at']))} {e['kind']} · {e.get('program') or '-'} · "
              f"{e.get('session') or e.get('subject') or '-'}"
              + (f" · {e.get('state') or e.get('cause') or e.get('phase') or ''}"))


# @beacon[
#   id=oc_switchboard@return_fork_proof,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh switchboard return-fork-proof (contract 1AJIEE §5.2): a thin adapter over ForkLane.proof — binds one return-fork action's current attempt to its reserved candidate once (an identical repeat adopts) and prints the bound proof; --json carries the one-use nonce for the calling door, the text line never does. A different candidate, another attempt or a settled action is refused (exit 4, nothing changed); malformed use exits 2. Outside scripts never open the engine store for it.,
# ]
def _return_fork_proof(sb, a) -> int:
    """The proof verb: ``ForkLane.proof`` and nothing else. → 0 bound or adopted · 4 refused, nothing changed."""
    from conductor_fork_policy import ForkPolicyError
    from engine.switchboard.conductor_forks import ForkLane
    try:
        got = ForkLane(sb).proof(a.id, a.attempt, a.candidate)
    except ForkPolicyError as refused:
        print(json.dumps({"refused": refused.code, "field": refused.field, "why": str(refused)}) if a.json else
              f"REFUSED ({refused.code}): {refused}. Nothing changed.")
        return 4
    if a.json:
        print(json.dumps(got, ensure_ascii=False, default=str))
    else:
        print(f"🍴 return-fork action {got['action']} attempt {got['attempt']} bound to {got['candidate']} "
              f"({len(got['returns'])} return(s), base {(got.get('base') or {}).get('id')})")
    return 0


def main(argv: list[str] | None = None) -> int:
    from oc_common import prose_flag
    ap = argparse.ArgumentParser(prog="oc.sh switchboard", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    w = sub.add_parser("watch")
    w.add_argument("--session", required=True)
    w.add_argument("--program")
    w.add_argument("--owner")
    w.add_argument("--with", dest="others", nargs="*", default=[])
    w.add_argument("--all", action="store_true")
    c = sub.add_parser("commit")
    c.add_argument("--program", required=True)
    c.add_argument("--after", required=True)
    c.add_argument("--start", required=True)
    c.add_argument("--agent", required=True)
    c.add_argument("--command", default="quick", choices=("quick", "dispatch"))
    for name in ("confirm", "cancel", "resume"):
        p = sub.add_parser(name)
        p.add_argument("id")
        if name == "cancel":
            prose_flag(p, "--why", required=True, help="why it is cancelled")
        if name == "resume":
            p.add_argument("--ruling", required=True)
    s = sub.add_parser("status")
    s.add_argument("--program")
    s.add_argument("--since")
    s.add_argument("--mirror", action="store_true")
    s.add_argument("--json", action="store_true")
    for name in ("off", "on"):
        p = sub.add_parser(name)
        prose_flag(p, "--why", required=True, help="Dan's word for the switch, and where it was said")
        p.add_argument("--program")
    r = sub.add_parser("return-action")
    r.add_argument("--id", required=True, help="the already-intended action row's id")
    ra = sub.add_parser("return-arm")
    ra.add_argument("--file", required=True, help="the absolute path of the arming request's JSON (U1's adapter)")
    ra.add_argument("--json", action="store_true")
    rs = sub.add_parser("return-status")
    rs.add_argument("--program")
    rs.add_argument("--json", action="store_true")
    rp = sub.add_parser("return-fork-proof")
    rp.add_argument("--id", required=True, type=int, help="the engine's return-fork action id")
    rp.add_argument("--attempt", required=True, type=int, help="the action's current attempt (1 or 2)")
    rp.add_argument("--candidate", required=True, help="that attempt's reserved candidate creation key")
    rp.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.verb == "return-action":
        # U2's detached action child (contract YTGG90 §6.11): its own already-intended action, nothing else from argv.
        from engine.switchboard import return_actions
        print(json.dumps(return_actions.run(int(a.id)), ensure_ascii=False, default=str))
        return 0

    from conductor_return_rules import ReturnRuleError   # as return_lanes does: engine.switchboard never exported it
    from engine.switchboard import Switchboard, SwitchboardError
    sb = Switchboard.open()
    by = _caller() or "terminal"
    try:
        if a.verb == "return-fork-proof":
            return _return_fork_proof(sb, a)
        if a.verb == "return-arm":
            request = json.loads(open(a.file, encoding="utf-8").read())
            got = sb.returns.arm(request, by=by)
            print(json.dumps(got, ensure_ascii=False, default=str) if a.json else
                  f"↩ armed {got['operation']}: {len(got['watches'])} watch(es), {len(got['commitments'])} "
                  f"commitment(s); " + "; ".join(str(sorted(r)) for r in got["receipts"]))
            return 0
        if a.verb == "return-status":
            got = sb.returns.status(a.program)
            print(json.dumps(got, ensure_ascii=False, default=str, indent=1) if a.json else
                  f"↩ return watches ({len(got['watches'])}):")
            if not a.json:
                for w in got["watches"]:
                    episode = w.get("episode") or {}
                    print(f"  {w['id']} · {w.get('target')} for {w.get('owner')} · {w['state']} · "
                          f"episode {episode.get('state') or '-'}"
                          + (f" · held {episode['hold']['kind']}" if episode.get("hold") else ""))
                for key, value in (("due", got.get("due")), ("pending", got.get("pending"))):
                    if value:
                        print(f"{key}: " + "; ".join(str(v.get('key') or v) for v in value[:5]))
                if got.get("digest"):
                    print(f"Digest queued ({len(got['digest'])}): " +
                          "; ".join(r["text"][:80] for r in got["digest"][:5]))
            return 0
        if a.verb == "watch":
            group = f"group:{a.session}" if a.others and a.all else None
            for target in [a.session, *a.others]:
                row = sb.watch(target, owner=a.owner, program=a.program, group=group, by=by)
                print(f"👁 watch {row['id']} · {row['target']} for {row['owner']} · {row['mode']}"
                      + (" (stage 1: recorded, nobody is woken)" if row["mode"] == "mirror" else ""))
        elif a.verb == "commit":
            got = sb.commit(a.program, after=a.after, start=a.start, agent=a.agent, command=a.command, by=by)
            print(f"🔗 {got['label']} armed: start [ap:{got['socket']}] on {got['agent']} when {a.after} lands clear")
        elif a.verb in ("confirm", "cancel", "resume"):
            fn = getattr(sb, a.verb)
            kw = {"why": a.why} if a.verb == "cancel" else {"ruling": a.ruling} if a.verb == "resume" else {}
            got = fn(a.id, by=by, **kw)
            print(f"🔗 {got['label']} is {got['state']}")
        elif a.verb == "status":
            out = sb.status(a.program, since=_since(a.since), mirror=a.mirror)
            if a.json:
                print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
            else:
                _print_status(out)
        else:
            got = getattr(sb, a.verb)(by=by, why=a.why, program=a.program)
            print(f"📟 Switchboard {'OFF' if got['off'] else 'on'}" + (f" for {a.program}" if a.program else "")
                  + (" · opted into stage 2" if a.program and got.get("opted_in") and not got["off"] else ""))
            for w in got.get("waiting") or []:
                print(f"   ⚠️  {w['owner']} waits on {w['target']} ({w['program']}): nobody wakes it while this is off")
    except SwitchboardError as refused:
        print(f"REFUSED: {refused}. Nothing changed.")
        return 1
    except ReturnRuleError as refused:
        print(f"REFUSED: {refused}. Nothing changed.")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
