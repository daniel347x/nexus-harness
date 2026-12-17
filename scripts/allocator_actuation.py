"""Allocator steer actuation: format_steer, send_steer, and ``oc.sh allocator actuate steer`` (U6-P12).

``format_steer`` delegates one-way display wording to ``engine.alloc.render.compose_steer``.
``send_steer`` commits one directive revision, policy row, and core I-5 Mail steer in one
``Allocator.commit_directive_and_notify`` ``('alloc', 'state')`` transaction with explicit
``expected_version`` compare-and-set and I-3 caller attestation (zero delivery-state copy,
zero ``--test`` branch, zero actor default).
"""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import re
import sys

AP = re.compile(r"(?:\[ap:)?([A-Za-z0-9]{4,})\]?")


def _program(program) -> tuple[str, str]:
    value = program.get("program") if isinstance(program, Mapping) else program
    value = str(value or "").strip().removeprefix("program:")
    match = AP.fullmatch(value)
    if not match:
        raise ValueError("program must be an AP handle, such as [ap:MDQ6N8]")
    handle = f"[ap:{match[1].upper()}]"
    name = str(program.get("name") or "").strip() if isinstance(program, Mapping) else ""
    return handle, name


def _lines(value) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("lines must be a nonnegative whole number")
    return value


def _seat_lines(value) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("seat lines (slot_count) must be an integer >= 1")
    return value


def _change(program, decision) -> dict:
    """The normalized change dictionary shared by format_steer and send_steer."""
    if not isinstance(decision, Mapping):
        raise ValueError("decision must be a JSON object")
    handle, name = _program(program)
    name = name or str(decision.get("program_name") or "program").strip()
    action = decision["action"]
    why = str(decision["why"]).strip()
    if not why:
        raise ValueError("why must be a sentence in Dan's terms")
    verbs = {
        "run": "run",
        "start": "run",
        "resume": "run",
        "throttle": "run",
        "hold": "run",
        "pause": "pause",
        "stop": "stop",
        "halt": "halt",
    }
    if action not in verbs:
        raise ValueError(f"unknown steer action: {action!r}")
    change: dict = {"verb": verbs[action], "program": handle, "words": name, "why": why}
    if action in ("throttle", "hold") or "lines" in decision:
        change["lines"] = _lines(decision["lines"])
    if action == "hold":
        change["held_by_dan"] = True
    if decision.get("detail"):
        change["why"] += "; " + str(decision["detail"]).strip()
    if "seats" in decision and decision["seats"] is not None:
        raw_seats = decision["seats"]
        if not isinstance(raw_seats, Mapping):
            raise ValueError("seats must be a JSON object")
        change["seats"] = {}
        for role, choices in raw_seats.items():
            choices = choices if isinstance(choices, list) else [choices]
            normalized_choices = []
            for choice in choices:
                if not isinstance(choice, Mapping):
                    raise ValueError(f"seat entry for {role!r} must be a JSON object")
                normalized_choices.append(
                    {
                        "agent": choice.get("agent") or choice["seat"],
                        **({"lines": _seat_lines(choice["lines"])} if "lines" in choice else {}),
                    }
                )
            change["seats"][role] = normalized_choices
    audit = decision.get("audit_level")
    if audit:
        if audit not in ("thorough", "standard", "light"):
            raise ValueError("audit_level must be thorough, standard or light")
        change["audit_level"] = audit
    for field in ("conductor", "until"):
        if field in decision:
            change[field] = decision[field]
    if "closed_families" in decision and decision["closed_families"] is not None:
        raw_cf = decision["closed_families"]
        if not isinstance(raw_cf, (list, tuple, set, frozenset)) or any(
            not isinstance(item, str) or not item.strip() for item in raw_cf
        ):
            raise ValueError("closed_families must be a list of non-empty family names")
        change["closed_families"] = tuple(raw_cf)
    if "line_summary" in decision and decision["line_summary"] is not None:
        raw_summary = decision["line_summary"]
        if not isinstance(raw_summary, str):
            raise ValueError("line_summary must be a string")
        change["line_summary"] = raw_summary
    if "message_body" in decision and decision["message_body"] is not None:
        raw_body = decision["message_body"]
        if not isinstance(raw_body, str) or not raw_body.strip():
            from engine.state import StateRefused

            raise StateRefused("invalid_argument", "message_body must be non-empty when supplied")
        change["message_body"] = raw_body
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
            slot_count = _seat_lines(row["lines"]) if "lines" in row else 1
            seats.append(
                DirectiveSeat(
                    role_or_ladder=str(roles),
                    rank_order=rank,
                    agent=str(row["agent"]),
                    slot_count=slot_count,
                )
            )
            rank += 1
    if change.get("conductor"):
        seats.append(
            DirectiveSeat(
                role_or_ladder="conductor",
                rank_order=rank,
                agent=str(change["conductor"]),
                slot_count=1,
            )
        )
    return tuple(seats)


def _directive_from_change(handle: str, change: dict, seats: tuple):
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
        has_seats=1 if ("seats" in change or seats) else 0,
        has_closed_families=1 if "closed_families" in change else 0,
        closed_families=change.get("closed_families"),
        has_wait=1 if change.get("until") else 0,
        wait_reason=str(change.get("until") or ""),
        has_line_summary=1 if "line_summary" in change else 0,
        line_summary=change.get("line_summary"),
        has_message_body=1 if "message_body" in change else 0,
        message_body=change.get("message_body"),
    )


# @beacon[
#   id=allocator-actuation@format_steer,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Formats a steer decision (run/start/resume/throttle/hold/pause/stop/halt) into one-way display prose via engine.alloc.render.compose_steer from declared fields only (rejecting seat lines < 1 without coercion, preserving explicit seats={} presence, no test banner, no retired look fields); never sends.,
# ]
def format_steer(program, decision) -> str:
    """Render one steer decision through ``engine.alloc.render.compose_steer``."""
    from engine.alloc.render import compose_steer

    handle, _ = _program(program)
    change = _change(program, decision)
    seats = _directive_seats(change)
    directive = _directive_from_change(handle, change, seats)
    return compose_steer(directive, seats=seats)


# @beacon[
#   id=allocator-actuation@send_steer,
#   slice_labels=opc-allocator,opc-addressing,
#   kind=ast,
#   comment=Commits one allocator steer directive (run|pause|stop|halt), policy row, and core I-5 Mail steer in one Allocator.commit_directive_and_notify ('alloc', 'state') transaction requiring explicit expected_version CAS and I-3 caller attestation; rejects seat lines < 1 (zero silent coercion to 1), preserves explicit seats={} as has_seats=1 clearing role_seats while omitted seats sets has_seats=0, drops test mode/copied delivery fields/actor defaults, and preserves omitted message_body as has_message_body=0.,
# ]
def send_steer(
    program,
    decision,
    *,
    expected_version: int,
    store=None,
    caller: str | None = None,
    env=None,
    now=None,
) -> dict:
    """Commit one allocator decision's directive and Mail steer through ``Allocator.commit_directive_and_notify``."""
    from engine.alloc import Allocator
    from engine.state import StateRefused

    if type(expected_version) is not int or expected_version < 0:
        raise StateRefused(
            "invalid_argument",
            f"expected_version must be a non-negative integer, got {expected_version!r}",
        )
    handle, _ = _program(program)
    change = _change(program, decision)
    seats = _directive_seats(change)
    directive_rec = _directive_from_change(handle, change, seats)

    if store is None:
        with Allocator.open() as alloc:
            policy, directive, msg = alloc.commit_directive_and_notify(
                program=handle,
                expected_version=expected_version,
                directive=directive_rec,
                seats=seats,
                caller=caller,
                env=env,
                now=now,
            )
    else:
        alloc = Allocator(store)
        policy, directive, msg = alloc.commit_directive_and_notify(
            program=handle,
            expected_version=expected_version,
            directive=directive_rec,
            seats=seats,
            caller=caller,
            env=env,
            now=now,
        )

    return {
        "exit_code": 0,
        "program": handle,
        "directive_id": directive["directive_id"],
        "directive_version": directive["directive_version"],
        "message_id": msg["id"],
        "mail_id": f"M-{msg['id']}",
        "message": msg["body"],
        "policy": policy,
        "directive": directive,
    }


def _command(args) -> int:
    from engine.identity import IdentityRefused
    from engine.state import StateRefused
    from engine.store import StoreError

    try:
        text = sys.stdin.read() if args.decision == "-" else Path(args.decision).read_text(encoding="utf-8")
        decision = json.loads(text)
        result = send_steer(args.program, decision, expected_version=args.expected_version)
    except (ValueError, KeyError, OSError, StoreError, StateRefused, IdentityRefused) as error:
        payload: dict[str, object] = {"status": "error", "error": str(error)}
        code = getattr(error, "code", None)
        if code:
            payload["code"] = code
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def add_verb(verbs, _read_options) -> None:
    """Register ``actuate steer`` only (``lines`` and ``start`` are deleted with the look)."""
    parser = verbs.add_parser("actuate", help="send one allocator steer")
    actions = parser.add_subparsers(dest="actuation", required=True)
    steer = actions.add_parser("steer", help="commit and send one allocator steer directive")
    steer.add_argument("program", help="program root AP handle")
    steer.add_argument("--decision", required=True, help="decision JSON file; '-' reads stdin")
    steer.add_argument(
        "--expected-version",
        type=int,
        required=True,
        help="expected current directive_version (0 when no effective directive exists)",
    )
    steer.set_defaults(handler=_command)
