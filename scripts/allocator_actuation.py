"""Allocator steer actuation: format_steer, send_steer, and ``oc.sh allocator actuate steer``.

``format_steer`` delegates one-way display wording to ``engine.alloc.render.compose_steer``.
``send_steer`` commits one directive revision, policy row, and Mail steer in one
``Allocator.commit_directive_and_notify`` transaction. ``count_lines``, ``count_lines_from_running``,
and ``dry_run_start`` (the look's ``actuate lines`` and ``actuate start`` actions) are deleted; full
I-3 fences and exact retry semantics for ``send_steer`` land in checkpoint 6f.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

AP = re.compile(r"(?:\[ap:)?([A-Za-z0-9]{4,})\]?")


def _program(program) -> tuple[str, str]:
    value = program.get("program") if isinstance(program, dict) else program
    value = str(value or "").strip()
    match = AP.fullmatch(value)
    if not match:
        raise ValueError("program must be an AP handle, such as [ap:MDQ6N8]")
    handle = f"[ap:{match[1].upper()}]"
    name = str(program.get("name") or "").strip() if isinstance(program, dict) else ""
    return handle, name


def _lines(value) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("lines must be a nonnegative whole number")
    return value


def _change(program, decision) -> dict:
    """The normalized change dictionary shared by format_steer and send_steer."""
    handle, name = _program(program)
    name = name or str(decision.get("program_name") or "program").strip()
    action = decision["action"]
    why = str(decision["why"]).strip()
    if not why:
        raise ValueError("why must be a sentence in Dan's terms")
    verbs = {"start": "run", "resume": "run", "throttle": "run", "hold": "run",
             "pause": "pause", "stop": "stop"}
    if action not in verbs:
        raise ValueError(f"unknown steer action: {action!r}")
    change = {"verb": verbs[action], "program": handle, "words": name, "why": why}
    if action in ("throttle", "hold") or "lines" in decision:
        change["lines"] = _lines(decision["lines"])
    if action == "hold":
        change["held_by_dan"] = True
    if decision.get("detail"):
        change["why"] += "; " + str(decision["detail"]).strip()
    for role, choices in (decision.get("seats") or {}).items():
        choices = choices if isinstance(choices, list) else [choices]
        change.setdefault("seats", {})[role] = [
            {"agent": choice.get("agent") or choice["seat"],
             **({"lines": _lines(choice["lines"])} if "lines" in choice else {})} for choice in choices]
    audit = decision.get("audit_level")
    if audit:
        if audit not in ("thorough", "standard", "light"):
            raise ValueError("audit_level must be thorough, standard or light")
        change["audit_level"] = audit
    for field in ("conductor", "until", "sensitive"):
        if field in decision:
            change[field] = decision[field]
    return change


def _directive_seats(change) -> tuple:
    """The normalized seat rungs one change dictionary implies, in the caller's fill order."""
    from engine.alloc import DirectiveSeat
    seats, rank = [], 0
    for roles, chosen in (change.get("seats") or {}).items():
        rows = chosen if isinstance(chosen, list) else [chosen]
        for row in rows:
            if not isinstance(row, dict) or not row.get("agent"):
                continue
            seats.append(DirectiveSeat(role_or_ladder=str(roles), rank_order=rank,
                                       agent=str(row["agent"]), slot_count=int(row.get("lines") or 1)))
            rank += 1
    if change.get("conductor"):
        seats.append(DirectiveSeat(role_or_ladder="conductor", rank_order=rank,
                                   agent=str(change["conductor"]), slot_count=1))
    return tuple(seats)


def _directive_from_change(handle: str, change: dict, seats: tuple, message: str | None = None):
    from engine.alloc import DirectiveRecord
    return DirectiveRecord(
        verb=change["verb"],
        program=handle,
        why=change["why"],
        has_lines=1 if "lines" in change else 0,
        lines=change.get("lines"),
        lines_held_by_dan=1 if change.get("held_by_dan") else 0,
        has_audit_level=1 if change.get("audit_level") else 0,
        audit_level=change.get("audit_level"),
        has_seats=1 if seats else 0,
        has_wait=1 if change.get("until") else 0,
        wait_reason=str(change.get("until") or ""),
        has_message_body=1 if message is not None else 0,
        message_body=message,
    )


# @beacon[
#   id=allocator-actuation@format_steer,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Adapts a steer decision to one-way display wording through engine.alloc.render.compose_steer with unchanged fill order and optional TEST prefix; never sends.,
# ]
def format_steer(program, decision) -> str:
    """Render one steer decision through ``engine.alloc.render.compose_steer``."""
    from engine.alloc.render import compose_steer
    handle, _ = _program(program)
    change = _change(program, decision)
    seats = _directive_seats(change)
    directive = _directive_from_change(handle, change, seats)
    return ("TEST: no action needed\n" if decision.get("test") else "") + compose_steer(directive, seats=seats)


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# @beacon[
#   id=allocator-actuation@send_steer,
#   slice_labels=opc-allocator,opc-addressing,
#   kind=ast,
#   comment=Commits one allocator steer directive, policy row, and Mail steer in one Allocator.commit_directive_and_notify ('alloc', 'state') transaction without deleted look or actuation tables; full I-3 fences and exact retry semantics land in 6f.,
# ]
def send_steer(program, decision, *, test=False, record=True) -> dict:
    """Commit one allocator decision's directive and Mail steer through ``Allocator.commit_directive_and_notify``."""
    from engine.alloc import Allocator

    handle, _ = _program(program)
    change = _change(program, decision)
    message = format_steer(program, {**decision, "test": bool(test)})
    seats = _directive_seats(change)
    directive = _directive_from_change(handle, change, seats, message=message)
    with Allocator.open() as alloc:
        if test:
            from engine.msg.store import Mail

            mail = alloc.mail if alloc.mail is not None else Mail(alloc.store)
            msg_key = f"alloc:test:{handle}:{int(datetime.now(timezone.utc).timestamp() * 1000)}"
            msg, _created = mail.send(kind="steer", to=f"program:{handle}", key=msg_key, body=message)
            policy = None
        else:
            policy, _directive, msg = alloc.commit_directive_and_notify(
                program=handle,
                directive=directive,
                seats=seats,
                message_body=message,
                updated_by="allocator_seat",
            )
    return {
        "exit_code": 0,
        "delivery_state": "waiting",
        "program": handle,
        "message": message,
        "mail_id": f"M-{msg['id']}",
        "message_id": msg["id"],
        "policy_state": "not requested" if test else "written",
        "policy": policy,
        "test": test,
        "sent_at": _utc(),
        "record": bool(record),
    }


def _command(args) -> int:
    try:
        text = sys.stdin.read() if args.decision == "-" else Path(args.decision).read_text(encoding="utf-8")
        result = send_steer(args.program, json.loads(text), test=args.test)
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if result.get("exit_code") not in (0, None):
        return result["exit_code"]
    return 2 if result.get("error") or result.get("state") == "unknown" else 0


def add_verb(verbs, _read_options) -> None:
    """Register ``actuate steer`` only (``lines`` and ``start`` are deleted with the look)."""
    parser = verbs.add_parser("actuate", help="send one allocator steer")
    actions = parser.add_subparsers(dest="actuation", required=True)
    steer = actions.add_parser("steer", help="commit and send one allocator steer directive")
    steer.add_argument("program", help="program root AP handle")
    steer.add_argument("--decision", required=True, help="decision JSON file; '-' reads stdin")
    steer.add_argument("--test", action="store_true", help="put TEST: no action needed first in the allocator message")
    steer.set_defaults(handler=_command)
