#!/usr/bin/env python3
"""oc.sh switchboard: the Switchboard's verbs (spec [ap:VXED27] §10), a thin argparse over ``engine.switchboard``.

    oc.sh switchboard watch --session S [--program P] [--owner ADDR] [--with S2 … --all]
    oc.sh switchboard commit --program P --after S --start "[ap:SOCKET]" --agent A [--command quick|dispatch]
    oc.sh switchboard confirm N · cancel N --why TEXT · resume N --ruling "[ap:DECISION]"
    oc.sh switchboard status [--program P] [--since 2h] [--mirror] [--all] [--json]
    oc.sh switchboard off --why TEXT [--program P] · on --why TEXT [--program P]
    oc.sh switchboard return-action --id ACTION_ID   # U2's detached action child (internal)
    oc.sh switchboard return-arm --file ABSOLUTE_JSON_PATH [--json] · return-status [--program P] [--json]
    oc.sh switchboard note --program P --id ID --file ABSOLUTE_JSON_PATH [--json]   # a record-only note (no answer)
    oc.sh switchboard return-message --file ABSOLUTE_JSON_PATH          # the question boundary's digest snapshot
    oc.sh switchboard return-message-receipt --file ABSOLUTE_JSON_PATH  # its native outcome: take that snapshot
    oc.sh switchboard return-fork-proof --id ACTION_ID --attempt N --candidate KEY [--json]   # U3's return proof (internal)
    oc.sh switchboard fork-register-page --action-id ACTION_ID --page "[ap:PAGE]" [--attempt N] [--session SID] [--json]
        # a return-triggered fork registers the page it wrote; the same page again is a no-op, another page is refused

U2's verbs (contract [ap:YTGG90] §5.3) exit 0 acknowledged (or an existing identical receipt) · 2 malformed or
conflicting input (nothing written) · 3 an incomplete or unknown effect, its receipt naming what exists and that the
same request reconciles it · 4 a definite refusal. ``note`` records the note in the program's 📁 Working notes (else
its root), queues one line for its Conductor's next message and freezes the record: it never sends, steers, prompts,
resumes or asks; a request whose sender label or text head is Dan's words or a ruling is not a note (2: those go at once
with oc.sh steer). The two message verbs print JSON and send nothing natively. Outside scripts reach these verbs
through ``run_verb`` (a child process), never the store itself.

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
    return (os.environ.get("CC_CONTEXT_EXECUTION_ID")
            or os.environ.get("AGY_CONTEXT_EXECUTION_ID")
            or os.environ.get("OPENCODE_SESSION_ID")
            or None)


VERB = None   # test seam: (argv) → (exit code, stdout); production None runs the verb as its own child process


def _mail_for(store, seats):
    """The mailbox every board this CLI builds commits its wakes on (W2-B P8): the keeper's own lazy construction,
    with the Desk and Seats mirrors read at run time (A1). It never flips ``msg_counters.cutover_state`` — every
    migrated sender still fails closed (exit 75) until W2-C — and it lives HERE, not in ``engine.switchboard``: that
    package may never import ``engine.msg`` (Guard 2), so it takes the mailbox this function injects."""
    from engine import desk as engine_desk
    from engine.msg import Mail
    from engine.seats import batch as seats_batch
    Mail.ensure(store)
    mail = Mail(store, seats, door=seats.door,
                desk_mirror=getattr(engine_desk, "mirror_mail", None),
                return_mirror=getattr(seats_batch, "on_mail_returned", None))
    seats.mail = mail
    return mail


# @beacon[
#   id=oc_switchboard@run_verb,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The outside scripts' one doorway to the engine store (contract YTGG90 §§5.1, 6.7): `bash oc.sh switchboard ARGV` as a child process, so an outside script (oc.sh steer --note, the ask sender, U1's adopted wait) never opens the store itself; returns (exit code, stdout, or stderr when stdout is empty). VERB (tests) replaces the child.,
# ]
def run_verb(argv) -> tuple[int, str]:
    """``oc.sh switchboard ARGV`` from an outside script → (exit code, its stdout; its stderr when stdout is empty)."""
    if VERB is not None:
        return VERB(list(argv))
    import subprocess
    from pathlib import Path
    done = subprocess.run(["bash", str(Path(__file__).with_name("oc.sh")), "switchboard", *map(str, argv)],
                          capture_output=True, text=True)
    return done.returncode, (done.stdout or "").strip() or (done.stderr or "").strip()


DEFAULT_STATUS_WATCHES = 15
DEFAULT_STATUS_EVENTS = 20


def _is_return_clock(e: dict) -> bool:
    return (e.get("kind") == "timer.fired"
            and (e.get("subject") == "return_clock" or e.get("rule") == "return_clock"))


def _print_status(out: dict, *, show_all: bool = False) -> None:
    from oc_common import cap_line, cap_list
    sw = out["switch"]
    print(f"📟 Switchboard · {'OFF' if sw['off'] else 'on'}" + (f" ({sw['why']}, by {sw['by']})" if sw["off"] else ""))
    print(f"Commitments live ({len(out['commitments'])}):")
    for c in out["commitments"]:
        print(f"  {c['label']} · {c['state']} · {c['program']} · start [ap:{c['socket']}] on {c.get('agent')} after "
              f"{c.get('after')}" + (f" · {c['reason']}" if c.get("reason") else ""))
    all_w = list(out["watches"])
    open_w = [w for w in all_w if w.get("state") == "open"]
    rang_w = [w for w in all_w if w.get("state") != "open"]
    print(f"Watches ({len(all_w)}: {len(open_w)} open, {len(rang_w)} rang):")
    if show_all:
        for w in all_w:
            print(f"  {w['id']} · {w.get('mode')} · {w.get('target')} for {w.get('owner')} · {w.get('program') or '-'} · "
                  f"{w['state']}")
    else:
        prioritized = sorted(open_w, key=lambda w: (w.get("owner") == "manager", w.get("mode") != "deliver",
                                                    -(w.get("id") or 0)))
        shown_w, _ = cap_list(prioritized, DEFAULT_STATUS_WATCHES, flag="--all", noun="open watches")
        for w in shown_w:
            print(f"  {w['id']} · {w.get('mode')} · {w.get('target')} for {w.get('owner')} · {w.get('program') or '-'} · "
                  f"{w['state']}")
        omitted_open = len(open_w) - len(shown_w)
        omitted_total = omitted_open + len(rang_w)
        if omitted_total > 0:
            if omitted_open and rang_w:
                noun = f"watches ({omitted_open} open, {len(rang_w)} rang)"
            elif omitted_open:
                noun = "open watches"
            else:
                noun = "rang watches"
            print("  " + cap_line(omitted_total, flag="--all", noun=noun))
    if out.get("digest"):
        print(f"Digest queued ({len(out['digest'])}): " + "; ".join(r["text"][:80] for r in out["digest"][:5]))
    if "mirror" in out:
        m = out["mirror"]
        print(f"Stage 1 (mirror): {m['waits']} wait(s) mirrored · would have woken {m['would_have_woken']} · "
              f"{m['matched']} within a minute of the wait's own return")
    real_events = [e for e in out["events"] if not _is_return_clock(e)]
    shown_e, ev_cap = cap_list(real_events, None if show_all else DEFAULT_STATUS_EVENTS,
                               flag="--all", noun="earlier journal events", tail=True)
    print(f"Journal ({len(real_events)} event(s)):")
    if ev_cap:
        print("  " + ev_cap)
    for e in shown_e:
        detail = e.get("state") or e.get("cause") or e.get("phase") or ""
        print(f"  {time.strftime('%H:%M:%S', time.gmtime(e['at']))} {e['kind']} · {e.get('program') or '-'} · "
              f"{e.get('session') or e.get('subject') or '-'}" + (f" · {detail}" if detail else ""))


def _message_verb(a) -> int:
    """U2's request-file verbs: validate JSON before opening the store, then call the existing ReturnLanes owner.
    Unreadable or malformed files exit 2; message receipts are JSON, note and arming receipts honor --json. The note
    verb refuses pre-cutover with exit 75 before any Workflowy capture, from the mailbox opened here (Guard 2)."""
    from conductor_return_rules import ReturnRuleError
    from engine.msg import MailNotLive
    from engine.switchboard import Switchboard, return_lanes
    as_json = a.verb in ("return-message", "return-message-receipt") or a.json

    def say(value: dict, line: str) -> None:
        print(json.dumps(value, ensure_ascii=False, default=str) if as_json else line)
    try:
        try:
            request = json.loads(open(a.file, encoding="utf-8").read())
        except (OSError, ValueError) as error:
            raise ReturnRuleError(f"The request file {a.file} could not be read as JSON ({type(error).__name__}).",
                                  code="malformed_rule", field="file") from None
        sb = Switchboard.open()
        if sb.mail is None:
            sb.mail = _mail_for(sb.store, sb.seats)
        by = _caller() or "terminal"
        if a.verb == "return-arm":
            got = sb.returns.arm(request, by=by)
            say(got, f"↩ armed {got['operation']}: {len(got['watches'])} watch(es), {len(got['commitments'])} "
                     f"commitment(s); " + "; ".join(str(sorted(r)) for r in got["receipts"]))
        elif a.verb == "note":
            if not isinstance(request, dict) or return_lanes._core(request.get("program")) != \
                    return_lanes._core(a.program) or request.get("id") != a.note_id:
                raise ReturnRuleError("--program and --id must name the request file's own program and note id.",
                                      code="malformed_rule", field="id")
            got = sb.returns.note(request, by=by)
            say(got, f"🗒️ note {got['note']} {got['state']} · queued as Mail M-{got['digest_id']} (with_next) · frozen")
        elif a.verb == "return-message":
            got = sb.returns.prepare_message(request, by=by)
            say(got, "")
        else:
            got = sb.returns.take_message(request, by=by)
            say(got, "")
        return 0
    except MailNotLive:
        message = "NOT LIVE: Mail cutover_state is not live; nothing recorded or queued (exit 75)."
        if as_json:
            print(json.dumps({"refused": message, "code": "mail_not_live"}))
        else:
            print(message, file=sys.stderr)
        return 75
    except ReturnRuleError as refused:
        say({"refused": str(refused), "code": getattr(refused, "code", None), "field": getattr(refused, "field", None)},
            f"REFUSED: {refused}. Nothing changed.")
        return 2
    except return_lanes.ReturnEffectError as effect:
        say(effect.receipt, f"{'FAILED' if effect.exit == 4 else 'INCOMPLETE'}: {effect}")
        return effect.exit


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


# @beacon[
#   id=oc-switchboard@return_fork_manual,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The adopted manual native door's internal engine boundary: query delivered episodes, transfer the exact wake through ForkLane.manual_entry, read its serial action status and submit its native launch receipt. The seat process holds no store connection across launch or waiting; malformed request files exit 2. No new public fork flag or second handler.,
# ]
def _return_fork_manual(a) -> int:
    """The manual native door's engine boundary: delivery lookup, transfer, status and launch receipt."""
    from engine.store import default_path
    from engine.switchboard import Switchboard, conductor_forks, return_lanes

    try:
        with open(a.file, encoding="utf-8") as source:
            request = json.load(source)
        if not isinstance(request, dict):
            raise ValueError("the manual fork request must be a mapping")
        operation = request.get("operation")
        if operation not in ("has-deliveries", "transfer", "status", "launched"):
            raise ValueError("the manual fork operation is not recognized")
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    if not default_path().exists():
        print(json.dumps({"delivered": False} if operation == "has-deliveries" else None))
        return 0
    sb = Switchboard.open()
    lane = conductor_forks.ForkLane(sb)
    if operation == "has-deliveries":
        got = {"delivered": conductor_forks.has_deliveries(sb.store, request.get("program"), request.get("base"))}
    elif operation == "transfer":
        got = lane.manual_entry(request["program"], request["base"], request["input_id"],
                                tenure=request.get("tenure"), proof=request["proof"],
                                policy_reader=lambda p: return_lanes._policy_map(p)[0])
    elif operation == "status":
        row = conductor_forks._row(sb.store, request["action"]) or {}
        evidence = row.get("evidence") or {}
        got = {"state": row.get("state"), "phase": evidence.get("phase"), "attempt": evidence.get("attempt"),
               "manual_launch": evidence.get("manual_launch"), "record": lane.manual_record(request["action"])}
    else:
        got = lane.manual_launched(request["action"], request["attempt"], request["native_id"],
                                   state=request.get("state", "launched"), why=request.get("why"))
    print(json.dumps(got, ensure_ascii=False, default=str))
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
    s.add_argument("--all", action="store_true", help="show every watch and every non-heartbeat journal event")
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
    rn = sub.add_parser("note", help="a record-only note: recorded, queued for the Conductor's next message, never sent")
    rn.add_argument("--program", required=True)
    rn.add_argument("--id", dest="note_id", required=True, help="the sender's stable note id (a retry reuses it)")
    rn.add_argument("--file", required=True, help="the absolute path of the note request's JSON (contract §6.7)")
    rn.add_argument("--json", action="store_true")
    for name in ("return-message", "return-message-receipt"):
        rm = sub.add_parser(name)
        rm.add_argument("--file", required=True, help="the absolute path of the request's JSON (contract §6.7)")
    rp = sub.add_parser("return-fork-proof")
    rp.add_argument("--id", required=True, type=int, help="the engine's return-fork action id")
    rp.add_argument("--attempt", required=True, type=int, help="the action's current attempt (1 or 2)")
    rp.add_argument("--candidate", required=True, help="that attempt's reserved candidate creation key")
    rp.add_argument("--json", action="store_true")
    manual = sub.add_parser("return-fork-manual", help="the adopted manual fork's internal engine boundary")
    manual.add_argument("--file", required=True, help="the manual door's request file")
    frp = sub.add_parser("fork-register-page", help="register a return-triggered Conductor fork's written return page")
    frp.add_argument("--action-id", required=True, type=int, help="the engine's action row id")
    frp.add_argument("--page", required=True, help='the return page handle, "[ap:PAGE]"')
    frp.add_argument("--attempt", type=int, help="optional attempt number (>= 1)")
    frp.add_argument("--session", help="optional fork session id")
    frp.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    # W2-B P8: every board this CLI builds commits its wakes on the injected mailbox (Guard 2: the mailbox is
    # built out here, never imported by engine.switchboard). The return lanes' child boards take it through MAIL_FOR.
    from engine.switchboard import return_lanes
    return_lanes.MAIL_FOR = _mail_for

    if a.verb == "return-fork-manual":
        return _return_fork_manual(a)
    if a.verb == "return-action":
        # U2's detached action child (contract YTGG90 §6.11): its own already-intended action, nothing else from argv.
        from engine.switchboard import return_actions
        print(json.dumps(return_actions.run(int(a.id)), ensure_ascii=False, default=str))
        return 0
    if a.verb in ("return-arm", "note", "return-message", "return-message-receipt"):
        return _message_verb(a)

    from conductor_return_rules import ReturnRuleError   # as return_lanes does: engine.switchboard never exported it
    from engine.switchboard import Switchboard, SwitchboardError
    sb = Switchboard.open()
    by = _caller() or "terminal"
    try:
        if a.verb == "return-fork-proof":
            return _return_fork_proof(sb, a)
        if a.verb == "fork-register-page":
            got = sb.register_fork_page(a.action_id, a.page, attempt=a.attempt, session=a.session)
            if a.json:
                print(json.dumps({"action_id": got["id"], "return_page_ap": got["return_page_ap"],
                                  "return_page_attempt": got["return_page_attempt"],
                                  "return_page_session": got["return_page_session"],
                                  "return_page_at": got["return_page_at"]}, ensure_ascii=False, default=str))
            else:
                print(f"📄 action {got['id']} registered return page {got['return_page_ap']}")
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
                _print_status(out, show_all=a.all)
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
