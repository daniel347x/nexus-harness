"""Stage 1 actuation: one steer, observed primary lines, and a launch dry run.

The loop calls send_steer, count_lines and dry_run_start. The legacy decision
adapter delegates wording to oc_allocator_loop.compose_steer, the one locked
format owner. No function interrupts a session.

program is an AP handle, or {"program": "[ap:ROOT]", "name": "program words"}.
A decision is {"action": "throttle", "lines": 2, "why": "One sentence.",
"seats": {"implementers": [{"seat": "gpt-6.1-sol-fast@xhigh", "lines": 2}]},
"audit_level": "standard", "detail": "Optional context."}. Only action and why
are always required; throttle and hold also require lines. Seat lists retain
fill order. An absent seat or audit field means unchanged.
With a handle-only program, decision.program_name supplies its words (otherwise
the formatter says "program", rather than making a Workflowy naming read).

Commands run once through oc.sh, from this module's checkout. A timeout, parse
failure or failed record is evidence to report, never an instruction to resend.
A steer commits its directive revision, policy change and Mail message in ONE
Allocator transaction with the composed line kept as display text; a refused
mailbox or write rolls all of them back and is reported, never resent. The
caller owns cross-look decisions and persistence; this layer has no retry,
damping, confirmation prompt, rate limit, session control or real launch path.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The steer itself watches Claude's next-tool-step receipt for up to 120 seconds.
# This bounds only our launcher subprocess, never the target session or its work.
COMMAND_TIMEOUT = 300
AP = re.compile(r"(?:\[ap:)?([A-Za-z0-9]{4,})\]?")
MESSAGE_ID = re.compile(r"(?:message|receipt|steer)\s+"
                        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b")
PRIMARY = {"implementer", "implementation", "quick worker", "prose worker", "spike",
           "repair implementer", "remediation implementer"}
SUPPORT = {"conductor", "prompt author", "spec author", "planner", "consolidator", "recon",
           "pre pass", "base", "lead", "lead seat", "support", "test analyst", "navigator",
           "helper", "quick helper", "adjudicator", "auditor", "findings auditor",
           "focused auditor", "consolidation auditor", "strictness pass"}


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
    """The locked change dictionary the six legacy actions adapt to; format_steer and the policy writer share it."""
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
    change = {"verb": verbs[action], "program": handle, "words": name, "why": why,
              "look": decision.get("look") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")}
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


# @beacon[
#   id=allocator-actuation@format_steer,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Adapts only the six existing legacy actions to the locked compose_steer formatter (one-way to engine.alloc.render) with unchanged fill order and test marker, through the one change mapping send_steer's directive also reads; it never sends.,
# ]
def format_steer(program, decision) -> str:
    """Translate the six existing legacy actions, then delegate every wire field."""
    from oc_allocator_loop import compose_steer
    return ("TEST: no action needed\n" if decision.get("test") else "") + compose_steer(_change(program, decision))


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


def _invoke(arguments, text="") -> dict:
    command = ["bash", "scripts/oc.sh", *arguments]
    result = {"command": command, "started_at": _utc(), "timed_out": False, "error": None}
    try:
        process = subprocess.run(command, cwd=str(ROOT), input=text, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=COMMAND_TIMEOUT, check=False)
        result.update(exit_code=process.returncode, stdout=process.stdout, stderr=process.stderr)
    except subprocess.TimeoutExpired as error:
        result.update(exit_code=None, stdout=_text(error.stdout), stderr=_text(error.stderr), timed_out=True,
                      error=f"launcher subprocess timed out after {COMMAND_TIMEOUT} seconds; nothing was retried")
    except OSError as error:
        result.update(exit_code=None, stdout="", stderr="", not_started=True,
                      error=f"launcher subprocess could not start: {error}")
    result["finished_at"] = _utc()
    return result


def _steer_receipt(result, record) -> dict:
    """Parse only the tool's header and receipts, never receipt-like input prose."""
    lines = result["stdout"].splitlines()
    separators = [i for i, line in enumerate(lines) if re.fullmatch(r"-{10,}", line)]
    header = lines[:separators[0]] if len(separators) >= 2 else lines
    footer = lines[separators[1] + 1:] if len(separators) >= 2 else lines
    evidence = [line for line in footer + result["stderr"].splitlines() if line.strip()]
    text = "\n".join(evidence)
    sid = next((m[1] for line in header if (m := re.search(r"^\s*sid:\s+(\S+)", line))), None)
    if sid is None:
        sid = next((m[1] for line in header
                    if (m := re.search(r"^STEER → .*(?:\(|,\s*)((?:cc-|agy-|ses_)[^)\s,]+)\)", line))), None)
    gate = next((m[1] for line in header if (m := re.search(r"\bstatus[:=]\s*(.*)", line))), None)
    mid = re.search(r"\bmsg_[A-Za-z0-9_-]+\b", text) or MESSAGE_ID.search(text)
    mid = (mid[0] if mid[0].startswith("msg_") else mid[1]) if mid else None
    # A terminal uncertainty overrides an earlier queued receipt. A record
    # failure's generic "WAS delivered" never upgrades queued to delivered.
    if re.search(r"✅ delivered:|delivered: Claude received message|✅ (?:consumed|completed): Antigravity received message", text):
        state = "delivered"
    elif "✅ acknowledged:" in text:
        state = "acknowledged"
    elif re.search(r"became uncertain|was dropped from Claude's queue|NOT confirmed|outcome is unknown", text):
        state = "unknown"
    elif "✅ pending:" in text:
        state = "pending"
    elif "queued:" in text or "queued, not yet delivered:" in text:
        state = "queued"
    elif "accepted and durable" in text:
        state = "accepted"
    elif result.get("not_started") or re.search(r"NOTHING SENT|Nothing sent|nothing sent|NOT SENT|REFUSED", text):
        state = "not sent"
    else:
        state = "unknown"
    recorded = next((m[1] for line in evidence if line.startswith("📨 recorded ")
                     and (m := re.search(r"→\s*(\[ap:[A-Z0-9]+\]|[0-9a-f-]{36})", line))), None)
    record_state = ("not requested" if not record else "failed" if "--record failed:" in text else
                    "recorded" if any(line.startswith("📨 recorded ") for line in evidence) else "unconfirmed")
    errors = [result["error"]] if result["error"] else []
    if state == "unknown":
        errors.append("delivery is unconfirmed; inspect the retained output, do not resend")
    if record_state == "failed":
        errors.append("the record failed after the send; reconcile the record, do not resend")
    if state != "not sent" and (not sid or not mid):
        errors.append("the printed target or message id could not be parsed; do not resend")
    if record_state == "recorded" and not recorded:
        errors.append("the tool reported a record but printed no parseable record handle")
    from engine.meta.rules import backend_of
    backend = backend_of(sid) if sid and str(sid).startswith(("cc-", "agy-", "ses_")) else None
    return {"target": sid, "backend": backend,
            "gate": gate, "delivery_state": state, "message_id": mid, "receipt_lines": evidence,
            "record_state": record_state, "record_handle": recorded,
            "labelled_message": "\n".join(lines[separators[0] + 1:separators[1]]) if len(separators) >= 2 else None,
            "error": "; ".join(errors) or None}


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


# @beacon[
#   id=allocator-actuation@send_steer,
#   slice_labels=opc-allocator,opc-addressing,
#   kind=ast,
#   comment=Commits one allocator decision's directive and its Mail steer together through Allocator.commit_directive_and_notify (one literal ("alloc", "msg") outbox transaction, Mail.require_live first, idempotency before the CAS witnesses): no subprocess steer, no native message write and no post-send policy receipt; a StoreError or MailNotLive propagates with both tables rolled back, and the receipt reports the message pending.,
# ]
def send_steer(program, decision, *, test=False, record=True) -> dict:
    """Commit one allocator decision's directive and its message through the Allocator's atomic outbox.

    The message and its directive row follow the same change mapping, so a steer can never leave
    without its directive (or the reverse). There is no launcher subprocess and no second
    post-send commit; a refused mailbox or a failed write rolls both tables back and raises.
    ``test`` enqueues the steer only, leaving the policy untouched. ``record`` is accepted for
    callers' compatibility; the one transaction already records the decision.
    """
    from oc_allocator_loop import compose_steer
    from engine.alloc import ActuationRecord, DirectiveRecord
    handle, _ = _program(program)
    change = _change(program, decision)
    message = ("TEST: no action needed\n" if test else "") + compose_steer(change)
    msg_key = (f"alloc:seat:{handle}:"
               f"{hashlib.sha256(message.encode('utf-8')).hexdigest()[:12]}:{int(time.time() * 1000)}")
    seats = _directive_seats(change)
    directive = DirectiveRecord(
        verb=change["verb"], program=handle, why=change["why"],
        has_lines=1 if "lines" in change else 0, lines=change.get("lines"),
        lines_held_by_dan=1 if change.get("held_by_dan") else 0,
        has_audit_level=1 if change.get("audit_level") else 0, audit_level=change.get("audit_level"),
        has_seats=1 if seats else 0,
        has_wait=1 if change.get("until") else 0, wait_reason=str(change.get("until") or ""),
        rendered_text=message)
    actuation = ActuationRecord(kind="steer", subject=handle, mode="live",
                                submission_state="planned", application_state="pending")
    from engine.alloc import Allocator
    with Allocator.open() as alloc:
        if test:
            mail = alloc.mail
            if mail is None:
                from engine.msg import Mail
                from engine.seats import Seats
                Mail.ensure(alloc.store)
                mail = Mail(alloc.store, Seats(alloc.store))
            mail.require_live()
            msg = mail.send(key=msg_key, kind="steer", when="now", sender="role:allocator",
                            recipient=f"program:{handle}", program=handle, body=message,
                            authority="system", sender_actor="allocator", sender_class="standing_role",
                            author_kind="agent_steer", wake_landed=False)
            policy = None
        else:
            policy, _directive, _actuation, msg = alloc.commit_directive_and_notify(
                program=handle, directive=directive, seats=seats, actuation=actuation,
                message_body=message, message_key=msg_key, kind="steer", when="now",
                source="allocator_seat", updated_by="allocator_seat")
    return {"exit_code": 0, "delivery_state": "pending", "program": handle, "message": message,
            "mail_id": f"M-{msg['id']}", "message_id": msg["id"],
            "policy_state": "not requested" if test else "written", "policy": policy,
            "test": test, "sent_at": _utc(), "record": bool(record)}


def _role(row) -> tuple[str, str]:
    role = str(row.get("seat_role") or row.get("role") or "unknown").strip().lower()
    role = " ".join(role.replace("_", " ").replace("-", " ").split())
    if role in SUPPORT or "auditor" in role:
        return role, "support"
    if role in PRIMARY:
        return role, "primary"
    return role, "unclassified"


# @beacon[
#   id=allocator-actuation@count_lines,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads one fresh running envelope for the standalone lines verb and delegates to the role and pool projection; the look shares its own observation instead.,
# ]
def count_lines(program) -> dict:
    """Read the fleet once for the standalone verb, then project this program."""
    _program(program)
    result = _invoke(["view", "--running", "--json", "--no-workflowy"])
    return count_lines_from_running(program, None, invocation=result)


# @beacon[
#   id=allocator-actuation@count_lines_from_running,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Projects one program from a supplied fresh running envelope without another read; preserves role pool unknown-seat and malformed-row evidence including failed launcher results.,
# ]
def count_lines_from_running(program, running, *, invocation=None) -> dict:
    """Project today's line count without observing or mutating the fleet.

    lines is the observed primary-seat proxy: each implementer, quick job or
    fan-out member contributes one; a known support seat contributes none.
    seat_role wins over the generic runtime role. Unknown roles stay visible.
    This envelope has no piece/line id, socket or parent-seat link, so a piece
    between implementation and audit cannot be counted exactly. In particular,
    support-only does not prove that no piece is in flight. No title inference
    or second data source silently fills that gap.
    """
    handle, _ = _program(program)
    result = dict(invocation) if invocation is not None else {
        "exit_code": 0, "error": None, "stderr": "", "stdout": json.dumps(running)}
    result.update(program=handle, lines=None, seat_count=None, exact=False, seats=[], primary_seats=[],
                  support_seats=[], unclassified_seats=[], by_role={}, by_pool={}, as_of=None, notes=[],
                  status="error", basis="observed primary seats in the running envelope, not distinct pieces",
                  missing=["A stable piece or line id and serving-seat linkage are absent; support-only phases and "
                           "multiple seats on one piece cannot be reconstructed. Pass socket and parent_seat through "
                           "the running projection, plus an explicit line id where a socket is not one piece."])
    try:
        wire = json.loads(result["stdout"]) if invocation is not None else running
        if result["exit_code"] != 0 or wire.get("status") == "error" or not isinstance(wire.get("sessions"), list):
            raise ValueError(wire.get("error") or "the running envelope is unavailable or malformed")
        rows = []
        for row in wire["sessions"]:
            if not isinstance(row, dict) or not row.get("program"):
                continue
            if _program(row["program"])[0] == handle:
                rows.append(row)
        rows.sort(key=lambda row: row["sid"])
        by_role, by_pool = {}, {}
        groups = {"primary": [], "support": [], "unclassified": []}
        for row in rows:
            role, kind = _role(row)
            groups[kind].append(row["sid"])
            for table, key in ((by_role, role), (by_pool, row.get("pool") or "unknown")):
                counts = table.setdefault(key, {"seats": 0, "primary_seats": 0})
                counts["seats"] += 1
                counts["primary_seats"] += kind == "primary"
        result.update(lines=len(groups["primary"]), seat_count=len(rows), seats=rows, as_of=wire.get("asOf"),
                      primary_seats=groups["primary"], support_seats=groups["support"],
                      unclassified_seats=groups["unclassified"], by_role=dict(sorted(by_role.items())),
                      by_pool=dict(sorted(by_pool.items())), notes=wire.get("notes") or [],
                      status="partial" if wire.get("status") == "partial" or groups["unclassified"] else "ok")
        # The successful result is program-scoped; do not repeat the entire
        # fleet envelope alongside the selected seats. Failed parses keep it.
        result.pop("stdout")
        if groups["unclassified"]:
            result["missing"].append("Some seats have no primary or support role; their contribution is unknown.")
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        result["error"] = result["error"] or f"could not count lines: {error}"
    return result


# @beacon[
#   id=allocator-actuation@dry_run_start,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Calls only launch ROOT --dry-run --json, deciding state from the Contract C receipt outcome (dry_run, failed or unknown) while preserving the printed human plan as display; never creates or starts a session.,
# ]
def dry_run_start(program) -> dict:
    """Return the launcher's literal dry run, including missing-input refusals.

    No mode, authority or model is invented. Today's launcher requires those
    inputs before it can plan a start; Stage 2's queue bridge must supply them.
    A quick program's ignition is the launcher's responsibility, not ours.
    """
    from oc_receipt import split_receipt
    handle, _ = _program(program)
    result = _invoke(["launch", handle, "--dry-run", "--json"])
    stdout_display, receipt = split_receipt(result.get("stdout") or "")
    outcome = receipt.get("outcome") if isinstance(receipt, dict) else None
    if result["exit_code"] == 0 and outcome == "dry_run":
        state = "dry run"
    elif outcome == "unknown":
        state = "unknown"
    elif outcome == "failed" or (outcome is None and result["exit_code"] not in (0, None)):
        state = "refused"
    else:
        state = "unknown"
    text = stdout_display + "\n" + result["stderr"]
    plan = {}
    for key, pattern in {
        "title": r"^title:\s*(.*?)\s+(?:host launch:|POST /api/session body:)",
        "model": r"^\s*(agent:.*model:.*)$",
        "note_edit": r"^(note edit:.*)$",
        "registry_row": r"registry row to reserve[^\n]*\n(.*?)(?=\n-{10,})",
        "ignition": r"ignition \(fixed sentence[^\n]*\n\s*(.*?)(?=\n-{10,})",
    }.items():
        if match := re.search(pattern, stdout_display, flags=re.M | (re.S if key in ("registry_row", "ignition") else 0)):
            plan[key] = match[1].strip()
    # Short synthetic/older transcripts may not carry separator lines.
    if not plan.get("registry_row") and (match := re.search(r"registry row to reserve[^\n]*\n(- number: [^\n]+)", text)):
        plan["registry_row"] = match[1]
    if not plan.get("ignition") and (match := re.search(r"ignition \(fixed sentence[^\n]*\n[ \t]+([^\n]+)", text)):
        plan["ignition"] = match[1]
    if not plan.get("title") and (match := re.search(r"^title:\s*(.*)$", text, re.M)):
        plan["title"] = match[1]
    result.update(program=handle, dry_run=True, state=state, would_do=plan)
    return result


def _command(args) -> int:
    try:
        if args.actuation == "steer":
            text = sys.stdin.read() if args.decision == "-" else Path(args.decision).read_text(encoding="utf-8")
            result = send_steer(args.program, json.loads(text), test=args.test)
        elif args.actuation == "lines":
            result = count_lines(args.program)
        else:
            result = dry_run_start(args.program)
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if result.get("exit_code") not in (0, None):
        return result["exit_code"]
    return 2 if result.get("error") or result.get("state") == "unknown" else 0


def add_verb(verbs, read_options) -> None:
    """Register the isolated actuate verbs; no usage/rate reads are needed."""
    parser = verbs.add_parser("actuate", help="send one steer, count observed lines or dry-run a start")
    actions = parser.add_subparsers(dest="actuation", required=True)
    steer = actions.add_parser("steer", help="send one allocator decision through the existing steer command")
    steer.add_argument("program", help="program root AP handle; the steer resolves its live Conductor")
    steer.add_argument("--decision", required=True, help="decision JSON file; '-' reads stdin")
    steer.add_argument("--test", action="store_true", help="put TEST: no action needed first in the allocator message")
    lines = actions.add_parser("lines", help="count observed primary seats and serving seats by role and pool")
    lines.add_argument("program", help="program root AP handle")
    start = actions.add_parser("start", help="run only launch ROOT --dry-run; never start anything")
    start.add_argument("program", help="program root AP handle")
    for action in (steer, lines, start):
        action.set_defaults(handler=_command)
