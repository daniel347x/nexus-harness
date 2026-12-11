#!/usr/bin/env python3
"""oc.sh standing: the standing seats (spec [ap:D0GOY0]): who holds each role, handovers, and recovery.

    oc.sh standing holder ROLE [--json]          who holds the role now (number, session, page, since)
    oc.sh standing hand-over ROLE [--to SESSION] [--page P] [--agent quick-…] [--carry FILE|-]
                                  [--title TEXT | --title-file PATH] [--dry-run]
                                                 end the tenure and open the next: the ladder's seat, a page from the
                                                 role's launch template, the start, the predecessor's stand-down line
    oc.sh standing stop ROLE                     stand the role down (no successor; programs reach the primary)
    oc.sh standing health [ROLE] [--json]        one reading per role: covering · starting · overdue · stopped
    oc.sh standing migrate [--apply] [--inbox-state F] [--allocator-state F] [--titles F] [--coverage F]
                                                 today's registries into the store, numbered as their pages are titled
    oc.sh standing done ROLE DUTY [--next 15m]   the holder's report that a duty's work is complete (check-in, wake)
    oc.sh standing ack REV                       the primary acknowledges the watch's coverage notice of revision REV
    oc.sh standing ensure [--dry-run]            one recovery pass by hand: a holder proved gone or at its wall is
                                                 handed over (the keeper runs the same step every minute)
    oc.sh standing wait-on ["[ap:PROG]" [--clear]] [--json]
                                                 Dan is waiting on a program (the Manager's mark): its finish, HALT,
                                                 death or error stop reaches the primary at once, its question goes
                                                 to the Desk first; the finish's delivery clears it by itself. No
                                                 program: the programs waited on now
    oc.sh standing delivery [--json]             the delivery table (config/delivery.toml), in words: what reaches
                                                  Dan at once, in the batch (its window) or only in the log
    oc.sh standing items watch [--json]          open watch items, with their default dispositions
    oc.sh standing item watch N --as HOW [--until ISO] [--force] [--why REF]
                                                  the watch holder's disposition (close, stay, dan, owner: a card to
                                                  the session's nearest live owner, release, steer, todo, default)
    oc.sh standing item raise|clear --json FILE|-   the census's array of items or keys

Prose: --carry is a file or - for stdin; --title takes a short phrase, and --title-file PATH (or -) takes long text
or any $, backtick or quote, so Bash never rewrites Dan's words.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
AP = r"\[ap:[A-Za-z0-9]+\]"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


@dataclass(frozen=True)
class SessionReading:
    alive: bool | None
    reason: str
    agent: str | None = None
    model: str | None = None
    can_resume: bool = False
    holder_exists: bool = False
    resumable_holder: bool | None = None


def one_line(value, limit=240) -> str:
    return " ".join(str(value).split())[:limit] or type(value).__name__


def _seat_identity(session: str, evidence: dict | None) -> tuple[str | None, str | None]:
    """Extract display/wall metadata ``(agent, model)`` from ``TurnEnd.evidence`` across all three backends."""
    ev = evidence or {}
    record = ev.get("record")
    if isinstance(record, dict):
        agent = record.get("agent")
        if session.startswith("agy-"):
            model = record.get("model")
            model = model if isinstance(model, str) and model else None
            if model and "/" not in model:
                model = f"antigravity/{model}"
        else:
            model = record.get("actual_model") or record.get("requested_model")
            model = model if isinstance(model, str) and model else None
            if model and "/" not in model:
                model = f"anthropic/{model}"
        return agent, model
    sess = ev.get("session")
    if isinstance(sess, dict):
        meta = sess["metadata"] if isinstance(sess.get("metadata"), dict) else {}
        identities = sess.get("model")
        model = identities if isinstance(identities, str) and "/" in identities else None
        if isinstance(identities, dict):
            provider, identifier = identities.get("providerID"), identities.get("id") or identities.get("modelID")
            if provider and identifier:
                model = f"{provider}/{identifier}"
        if not model and isinstance(meta.get("model"), str):
            model = meta["model"]
        agent = meta.get("agent") or sess.get("agent")
        return agent, model
    return None, None


# @beacon[
#   id=oc-standing@read_session,
#   slice_labels=opc-seat-lifecycle,opc-engine,opc-host-callers,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Read canonical Room session lifecycle and separate holder existence from resumable holder health; alive is a fixed compatibility alias for resumable_holder rather than a caller-dependent process verdict. Missing or unread evidence stays unknown.,
# ]
def read_session(session: str, *, resumable: bool = False) -> SessionReading:
    """Read Room once. ``resumable`` is retained for old callers but never changes the answer."""
    from engine.room import Room
    answer = Room.open().session(session, fresh=True)
    data = answer.get("data") or {}
    state = data.get("state", "unknown")
    known = state in ("starting", "open", "closed", "ended")
    alive = state != "ended" if known else None
    identity = (data.get("assessment") or {}).get("identity") or {}
    reason = (data.get("end_reason") or f"holder {state}") if known else (
        (answer.get("error") or {}).get("message") or "holder lifecycle is unknown")
    return SessionReading(alive, reason, identity.get("agent"), None, state == "closed",
                          bool(data) and not ((answer.get("error") or {}).get("code") == "not_found"), alive)


def boot_time() -> int | None:
    """Linux boot time: a surviving OpenCode conversation does not mean its pre-reboot timers survived."""
    try:
        with open("/proc/stat", encoding="ascii") as stat:
            return next(int(row.split()[1]) for row in stat if row.startswith("btime "))
    except (OSError, ValueError, StopIteration):
        return None


def readiness() -> str | None:
    from oc_backend import connect
    from oc_client import oc_request
    from oc_common import WorkflowyHTTP, note_json, run_bounded

    try:
        code, info = oc_request("GET", "/api/info", timeout=3)
        if code != 200 or not isinstance(info, dict) or not info.get("version"):
            return "OpenCode is not answering"
    except Exception:  # noqa: BLE001 — try again during startup
        return "OpenCode is not answering"
    try:
        connect(require_seats=False, wait=False)
    except Exception:  # noqa: BLE001 — try again during startup
        return "the Claude host is not answering"

    async def broker():
        async with WorkflowyHTTP() as wf:
            return note_json(await wf.call("system", "broker.status", {}))

    try:
        status = run_bounded(broker, 4) or {}
    except Exception:  # noqa: BLE001 — try again during startup
        status = {}
    if not status.get("success"):
        return "the Workflowy daemon is not answering"
    if not status.get("endpoints"):
        return "no Workflowy tab is connected"
    return None


def wait_ready(probe=readiness, *, seconds=90, clock=time.monotonic, sleep=time.sleep) -> str | None:
    deadline = clock() + seconds
    while (why := probe()) is not None:
        remaining = deadline - clock()
        if remaining <= 0:
            return why
        sleep(min(5, remaining))
    return None


def _seats_with_mail():
    """The live Seats carrying the mailbox a recovery's notices are committed on (W2-B P8): the keeper's own lazy
    construction, with the Desk and Seats mirrors read at run time (A1). It never flips the cutover row, so every
    migrated sender still fails closed (exit 75) until W2-C; without it a recovery that must tell the primary
    raises ``RuntimeError("Seats.mail is not wired")`` on that failure path."""
    from engine import desk as engine_desk
    from engine.msg import Mail
    from engine.seats import Seats, batch as seats_batch
    s = Seats.open()
    Mail.ensure(s.store)
    s.mail = Mail(s.store, s, door=s.door,
                  desk_mirror=getattr(engine_desk, "mirror_mail", None),
                  return_mirror=getattr(seats_batch, "on_mail_returned", None))
    return s


# @beacon[
#   id=oc-standing@ensure,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh standing ensure: one pass of the keeper's recovery step (engine.seats.recover.step_result), by hand or as the keeper's own detached recovery look ([ap:RKOXZ0]): a held role's holder proved gone or at its family's wall is handed over, at most once per role per 30 minutes; unknown liveness decides nothing; --dry-run says what it would do. It runs under the keeper's PassDeadline (its Workflowy and Claude host bounds), so a recovery that cannot reach Workflowy before writing anything waits for the next look exactly as in the keeper's pass, never read as a failed start. At boot (--wait-ready, start_after_reboot.sh) it first waits for OpenCode, the Claude host and a Workflowy tab. Its Seats carry the live mailbox (the keeper's lazy construction, mirrors by runtime getattr), so a recovery's notice is committed rather than raising; ensure_result returns the typed StepResult; ensure returns its lines.,
# ]
def ensure_result(dry_run: bool):
    """One recovery pass (§14.2) as a typed ``recover.StepResult``, under the keeper's own deadline (a
    ``PassDeadline`` with the keeper's bounds): a Workflowy call with no answer before anything was written reads
    "waits" (no attempt recorded, nobody told), as the keeper's pass reads it, since the keeper now runs this look in
    its own child."""
    from engine.keeper import WORKFLOWY_DEADLINE, WORKFLOWY_TOTAL
    from engine.seats import recover
    from workflowy_invocation import PassDeadline, pass_deadline
    with pass_deadline(PassDeadline(WORKFLOWY_DEADLINE, total=WORKFLOWY_TOTAL)):
        result = recover.step_result(_seats_with_mail(), dry_run=dry_run)
    lines = result.lines or ["every held role's holder is alive: nothing to recover"]
    return recover.StepResult(lines=lines, failed=result.failed, outcomes=result.outcomes)


def ensure(dry_run: bool) -> list[str]:
    """One recovery pass (§14.2), the keeper's step by hand → what it did or would do."""
    return ensure_result(dry_run).lines


def reading_json(r) -> dict:
    """One role's health as JSON: Seats' reading, in the status shape the App's Standing agents list and the agents'
    old `status --json` share (status · session · page · title · reason · last_wake_at · next_wake_at · due_at · open ·
    unhandled · out · host), beside the reading itself (state · facts · holder)."""
    h, f = r.holder, r.facts or {}
    return {"status": r.state, "state": r.state, "reason": r.reason, "session": h.session if h else None,
            "page": h.page if h else None, "title": h.title if h else None, "agent": h.agent if h else None,
            "started_at": h.started_at if h else None, "last_wake_at": f.get("last_done_at"),
            "next_wake_at": f.get("next_due_at", f.get("due_at")), "due_at": f.get("due_at"), "open": f.get("open", 0),
            "unhandled": f.get("unhandled", 0), "out": f.get("out"), "host": f.get("host"), "alive": f.get("alive"),
            "facts": f, "holder": h.__dict__ if h else None}


def caller_session() -> str | None:
    """The nearest runtime's own exact identity, including AGY_CONTEXT_EXECUTION_ID; never an inherited other runtime."""
    from oc_doorbell import nearest_runtime
    runtime = nearest_runtime(os.environ)
    key = {"claude": "CC_CONTEXT_EXECUTION_ID", "opencode": "OPENCODE_SESSION_ID",
           "antigravity": "AGY_CONTEXT_EXECUTION_ID"}.get(runtime)
    return os.environ.get(key) or None if key else None


def _hhmm(ts) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "?"


def tenure_line(tenure) -> str:
    bits = [tenure.title, tenure.session]
    if tenure.page:
        bits.append(f"page {tenure.page}")
    bits.append(f"since {_hhmm(tenure.started_at)}")
    return " · ".join(bits)


def waits_line(marks: list[dict]) -> str:
    """The programs Dan is waiting on, in one line (`oc.sh managers` prints it; `standing wait-on` too)."""
    if not marks:
        return "Dan waits on: no program (oc.sh standing wait-on \"[ap:PROG]\" marks one)"
    return "Dan waits on: " + " · ".join(f"{m['program']} (since {_hhmm(m['set_at'])})" for m in marks) + \
        " — each one's finish, HALT, death or error stop reaches the primary at once, and its question goes to " \
        "the Desk first"


# @beacon[
#   id=oc-standing@wait_on,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh standing wait-on "[ap:PROG]" [--clear]: the Manager's mark that Dan is waiting on a program (engine.seats.policy.wait_on / clear, table seats_waits), so the delivery table sends its finish, HALT, question, death or error stop at once (its question to the Desk first: engine.seats.batch._desk_first); the ring that sends its finish clears it by itself. With no program it lists the programs waited on now (one line, as oc.sh managers shows it); the log records each change.,
# ]
def wait_on(program: str | None, *, clear: bool = False, as_json: bool = False) -> int:
    """Set, clear or list the waited-on mark → exit code (0; 2 for a handle that is not a program root)."""
    import oc_inbox_agent
    from engine.seats import Seats, policy
    if clear and not program:
        raise ValueError("--clear names the program: oc.sh standing wait-on \"[ap:PROG]\" --clear")
    store = Seats.open().store
    by = caller_session() or "by hand"
    if program and clear:
        gone = policy.clear(store, program, by=by)
        if gone:
            oc_inbox_agent.log_event("wait-off", program=gone["program"], by=by)
        print(f"{policy.program_key(program)}: " + ("no longer waited on" if gone else "was not waited on"))
    elif program:
        mark = policy.wait_on(store, program, by=by)
        oc_inbox_agent.log_event("wait-on", program=mark["program"], by=by)
        print(f"{mark['program']}: Dan is waiting on it: its finish, HALT, death or error stop reaches the primary at "
              "once, and its question goes to the Desk first; the delivery of its finish clears this by itself (--clear "
              "clears it now)")
    marks = policy.waits(store)
    print(json.dumps(marks, ensure_ascii=False, indent=1) if as_json else waits_line(marks))
    return 0


async def read_titles(docks: list[str]) -> dict[str, str]:
    """Each page in the role Docks → its title (one Dock peek per role, completed rows included): the numbers the
    migration gives the registered sessions."""
    from oc_common import WorkflowyHTTP, note_json
    titles: dict[str, str] = {}
    async with WorkflowyHTTP() as wf:
        for dock in docks:
            raw = await wf.call("anchor", "dock.peek", {"dock_handle": dock, "detail": "full",
                                                      "include_completed": True})
            peek = note_json(raw) or {}
            if not peek.get("success") or not isinstance(peek.get("rows"), list):
                raise RuntimeError(f"could not read the Dock {dock} ({one_line(raw)})")
            for row in peek["rows"]:
                name = row.get("name") or ""
                m = re.match(r"^\s*(\[ap:[A-Za-z0-9]+\])\s+(.*)$", name)
                if m:
                    titles[f"[ap:{m.group(1)[4:-1].upper()}]"] = m.group(2)
    return titles


def migrate(args) -> int:
    import oc_allocator_agent
    import oc_inbox_agent
    from engine.seats import load as load_roles, migrate as moving
    from engine.store import Store
    from engine.switchboard import watches as watching
    inbox_path = Path(args.inbox_state or oc_inbox_agent.STATE_DIR / "state.json")
    allocator_path = Path(args.allocator_state or oc_allocator_agent.STATE_DIR / "state.json")
    states = [json.loads(path.read_text(encoding="utf-8")) if path.exists() else {} for path in (inbox_path,
                                                                                                allocator_path)]
    if args.titles:
        titles = json.loads(Path(args.titles).read_text(encoding="utf-8"))
    else:
        roles = load_roles()
        titles = asyncio.run(read_titles([roles.role(r).dock for r in ("inbox", "allocator")]))
    coverage = json.loads(Path(args.coverage).read_text(encoding="utf-8")) if args.coverage else None
    plan = moving.plan(states[0], states[1], titles, coverage=coverage)
    watch_rows = watching.migrate_plan(states[0])   # the inbox's watches: the Switchboard's table (§19.1)
    if args.json:
        print(json.dumps({"tenures": plan.tenures, "duties": plan.duties, "problems": plan.problems,
                          "watches": [{k: r[k] for k in ("key", "program", "target", "state")} for r in watch_rows],
                          "notes": plan.notes, "next": plan.next_numbers(),
                          "queue": {k: (len(v) if isinstance(v, dict) else v) for k, v in (plan.queue or {}).items()}},
                         ensure_ascii=False, indent=1, default=str))
    else:
        for row in plan.tenures:
            print(f"{row['role']:9} {row['title']}  (registry {row['legacy_title'] or '-'})  {row['session']}  "
                  f"{row['page'] or '-'}  {'open' if row['ended_at'] is None else row['ending']}")
        queue = plan.queue or {}
        print(f"inbox queue: {len(queue.get('items') or {})} items, {len(queue.get('batches') or {})} batches, "
              f"next 📥{queue.get('next_item')}, next B{int(queue.get('next_batch') or 1):04d}, window "
              f"{'due ' + _hhmm((queue.get('window') or {}).get('due_at')) if queue.get('window') else 'none'}")
        for row in plan.duties:
            print(f"duty {row['role']}:{row['duty']} due {_hhmm(row['due_at'])}")
        opened = sum(1 for r in watch_rows if r["state"] == "open")
        print(f"watches: {opened} open, {len(watch_rows) - opened} resting (rang, with their facts), owner manager")
        for line_ in plan.notes:
            print(line_)
        for problem in plan.problems:
            print(f"⚠️  {problem}")
    if not args.apply:
        print("Plan only: nothing written (--apply writes it, once).")
        return 2 if plan.problems else 0
    with Store.open() as store:
        for said in moving.apply(store, plan) + [watching.migrate_apply(store, watch_rows)]:
            print(f"✅ {said}")
    for path in (allocator_path, inbox_path):   # fully moved: each state file is history, kept beside its log
        if path.exists():
            path.rename(path.with_name(path.name + ".migrated"))
            print(f"renamed {path} → {path.name}.migrated")
    return 0


# @beacon[
#   id=oc-standing@main,
#   slice_labels=opc-allocator-agent,opc-engine,
#   kind=ast,
#   comment=Expose existing standing holder handover health duty delivery and watch-item verbs; explicit Neon standing starts or adoptions refuse even in dry-run before host reads or effects. Preserve caller and retired-holder admission the one watch queue and unchanged human primary Manager adoption.,
# ]
def main(argv=None) -> int:
    from oc_common import prose_flag
    parser = argparse.ArgumentParser(prog="oc.sh standing", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    repair = verbs.add_parser("ensure", help="one recovery pass: hand over a holder proved gone or at its wall")
    repair.add_argument("--dry-run", action="store_true", help="say what it would do; write and send nothing")
    repair.add_argument("--json", action="store_true", help="emit the plan and outcomes as JSON")
    repair.add_argument("--wait-ready", action="store_true", help="at boot, give the services and Workflowy tab time")
    held = verbs.add_parser("holder", help="who holds the role now")
    held.add_argument("role")
    held.add_argument("--json", action="store_true")
    hand = verbs.add_parser("hand-over", help="end the role's tenure and open the next")
    hand.add_argument("role")
    hand.add_argument("--to", help="adopt this exact session (cc-…, agy-… or ses_…) instead of starting one")
    hand.add_argument("--page", help="the new holder's page (default: a new page from the role's template)")
    hand.add_argument("--agent", help="the seat to start (default: the role's ladder)")
    hand.add_argument("--carry", help="a short note for the successor, under 'From your predecessor' (a file, or - "
                                       "for stdin)")
    prose_flag(hand, "--title", help="an adopted role's tenure title (e.g. Manager-Session-342)")
    hand.add_argument("--dry-run", action="store_true", help="say what would happen; change nothing")
    stops = verbs.add_parser("stop", help="stand the role down (no successor)")
    stops.add_argument("role")
    healths = verbs.add_parser("health", help="one reading per role")
    healths.add_argument("role", nargs="?")
    healths.add_argument("--json", action="store_true")
    healths.add_argument("--no-host", action="store_true", help="skip the holders' liveness reads")
    dones = verbs.add_parser("done", help="the holder's report that a duty's work is complete")
    dones.add_argument("role")
    dones.add_argument("duty")
    dones.add_argument("--next", help="when it is next due (90s, 15m, 1h; at most 2h; default the duty's every)")
    acks = verbs.add_parser("ack", help="the primary acknowledges the watch's coverage notice")
    acks.add_argument("revision", type=int)
    moves = verbs.add_parser("migrate", help="today's registries into the engine's store (plan; --apply writes)")
    moves.add_argument("--apply", action="store_true")
    moves.add_argument("--inbox-state", help="the inbox's state.json (default: the live one)")
    moves.add_argument("--allocator-state", help="the allocator's state.json (default: the live one)")
    moves.add_argument("--titles", help="a JSON {page: title} instead of reading the role Docks")
    moves.add_argument("--coverage", help="a JSON of the host's coverage state (next_wake_at, last_check_at)")
    moves.add_argument("--json", action="store_true")
    waiting = verbs.add_parser("wait-on", help="Dan is waiting on a program: its finish, HALT, death or error stop "
                                               "goes at once, its question to the Desk first (the Manager's mark; no "
                                               "program: list them)")
    waiting.add_argument("program", nargs="?", help="the program's root, [ap:PROG]")
    waiting.add_argument("--clear", action="store_true", help="clear the mark now (its finish's delivery clears it)")
    waiting.add_argument("--json", action="store_true")
    table = verbs.add_parser("delivery", help="the delivery table in words: at once, in the batch, log only")
    table.add_argument("--json", action="store_true")
    items = verbs.add_parser("items", help="open items in the watch queue, with their defaults")
    items.add_argument("role", choices=["watch"])
    items.add_argument("--json", action="store_true")
    item = verbs.add_parser("item", help="dispose a watch item, or ingest the census's JSON array")
    item.add_argument("role", choices=["watch", "raise", "clear"])
    item.add_argument("number", nargs="?", type=int)
    item.add_argument("--as", dest="how", choices=["close", "stay", "dan", "owner", "release", "steer", "todo",
                                                   "default"])
    item.add_argument("--until", help="the stays hold's absolute ISO time (required for stay)")
    item.add_argument("--force", action="store_true")
    item.add_argument("--why", help="the cited reason for a departure, or the steer or to-do handle")
    item.add_argument("--json", dest="json_file", help="one JSON array from this UTF-8 file, or - for stdin")
    args = parser.parse_args(argv)
    if args.verb in ("items", "item"):
        return watch_verb(args)
    if args.verb == "migrate":
        return migrate(args)
    if args.verb == "wait-on":
        try:
            return wait_on(args.program, clear=args.clear, as_json=args.json)
        except ValueError as exc:
            print(f"oc.sh standing wait-on: {exc}", file=sys.stderr)
            return 2
    if args.verb == "delivery":
        from engine.seats import policy
        loaded = policy.load()   # a table that does not load says why, loudly
        if args.json:
            print(json.dumps({"path": str(loaded.path), "window": loaded.window,
                              "rows": [{"kinds": list(r.kinds), "senders": list(r.senders), "programs": list(r.programs),
                                        "class": r.cls, "why": r.why} for r in loaded.rows]},
                             ensure_ascii=False, indent=1))
        else:
            print(policy.render(loaded))
        return 0
    if args.verb != "ensure":
        from engine.seats import HandoverConflict, Refused, Seats, Unheld
        from engine.seats.roles import UnknownRole
        try:
            s = Seats.open()
            if args.verb in ("done", "ack"):
                session = caller_session()
                if not session:
                    print(f"oc.sh standing {args.verb}: this shell names no conversation (CC_CONTEXT_EXECUTION_ID, "
                          "AGY_CONTEXT_EXECUTION_ID or OPENCODE_SESSION_ID): run it from the holder's own session",
                          file=sys.stderr)
                    return 2
                try:
                    if args.verb == "ack":
                        from engine.seats import health as seat_health
                        answer = seat_health.acknowledge(s, args.revision, session=session)
                        print(f"Coverage revision {args.revision}: " + ("acknowledged" if answer["acknowledged"]
                                                                        else answer["reason"]))
                        return 0 if answer["acknowledged"] else 2
                    from oc_timer import parse_duration
                    row = s.done(args.role, args.duty, session=session,
                                 next=parse_duration(args.next) if args.next else None)
                    print(f"{args.role}: {args.duty} done; next due {_hhmm(row['due_at'])}")
                    return 0
                except Refused as refused:
                    print(str(refused))
                    return 6
            if args.verb == "holder":
                tenure = s.holder(args.role)
                if args.json:
                    print(json.dumps(tenure.__dict__ if tenure else None, ensure_ascii=False, indent=1))
                else:
                    print(f"{args.role}: " + (tenure_line(tenure) if tenure else "nobody holds it"))
                return 0 if tenure else 5
            if args.verb == "health":
                from engine.meta import Meta
                holder_live = Meta(s.store).holder_live
                names = [args.role] if args.role else list(s.roles.roles)
                readings = {n: s.health(n, check_host=not args.no_host, holder_live=holder_live) for n in names}
                if args.json:
                    print(json.dumps({n: reading_json(r) for n, r in readings.items()}, ensure_ascii=False, indent=1,
                                     default=str))
                else:
                    for n, r in readings.items():
                        print(f"{n}: {r.state} · {r.reason}")
                return 0
            if args.verb == "stop":
                ended = s.stand_down(args.role)
                print(f"{args.role}: {ended.title} stood down; nobody holds it now")
                return 0
            current = s.holder(args.role)
            from background_seat_policy import check_launch
            check_launch(agent=args.agent, model="antigravity/neon" if str(args.to or "").startswith("agy-") else None,
                         standing_role=args.role)
            if args.dry_run:
                from engine.seats.handover import next_number
                nxt = f"{s.roles.role(args.role).title}-{next_number(s.store, args.role):03d}" \
                    if s.roles.role(args.role).how == "held" else args.title
                print(f"{args.role}: would hand over from {current.title if current else 'nobody'} to "
                      f"{args.to or nxt} ({'adopted' if args.to else 'started from the ladder and the template'})")
                return 0
            carry = None
            if args.carry:
                from oc_common import read_text_source
                try:
                    carry = read_text_source(args.carry, strip=False, allow_empty=True)
                except (OSError, UnicodeError, SystemExit) as error:
                    print(f"oc.sh standing hand-over --carry: {error}", file=sys.stderr)
                    return 2
            if args.to and str(args.to).startswith("agy-"):
                import oc_agy
                exact = oc_agy.exact_id(args.to)
                if not exact:
                    raise ValueError(f"{args.to!r} is not an exact Antigravity execution id (agy-<uuid>); "
                                     "nothing changed")
                seen = read_session(exact, resumable=False)
                if seen.alive is not True:
                    raise ValueError(f"cannot adopt {exact}: {seen.reason} "
                                     "(an Antigravity session must be live and owned to be adopted); nothing changed")
                args.to = exact
            done = s.hand_over(args.role, to=args.to, page=args.page, agent=args.agent, carry=carry, title=args.title,
                               expect=current.number if current else 0,
                               ending="adopted" if s.roles.role(args.role).how != "held" else "handover")
            print(f"{args.role}: {tenure_line(done.tenure)}"
                  + (f" · seat {done.agent} ({done.pick})" if done.pick else ""))
            if done.predecessor:
                told = getattr(done.told, "state", done.told)
                print(f"   {done.predecessor.title} retired; told: {told}")
            return 0
        except (UnknownRole, Unheld, HandoverConflict, ValueError, RuntimeError) as exc:
            print(f"oc.sh standing {args.verb}: {exc}", file=sys.stderr)
            return 2
    pending = wait_ready() if args.wait_ready else None
    if pending:
        said, failed = [f"recovery waits: {pending}; run oc.sh standing ensure when ready"], True
    else:
        try:
            result = ensure_result(args.dry_run)
            said, failed = result.lines, result.failed
        except Exception as exc:  # noqa: BLE001
            said, failed = [f"recovery could not run: {one_line(exc)}"], True
    if args.json:
        print(json.dumps({"dry_run": args.dry_run, "recovery": said}, ensure_ascii=False, indent=2))
    else:
        for line_ in said:
            print(line_)
    return 2 if failed else 0


# @beacon[
#   id=oc-standing@watch_verb,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=List and dispose the existing watch role's items (P3 rev 2.5 §4.6, owner included), or ingest a census JSON array of raises/clears. The holder is proved by Seats.holds through watch.act; owner refusals return their code and record no disposal. Opaque census generations and arbitrary census reasons pass unchanged; an unopenable store exits non-zero and writes nothing.,
# ]
def watch_verb(args) -> int:
    """P3 §4.6 and E2.7's CLI boundary; the item implementation is the queue's, not another producer."""
    from engine.seats import Refused, Seats, queue, watch
    from oc_common import read_text_source
    try:
        # Parse the entire census payload before opening the store, then apply the array in one seats transaction.
        payload = None
        if args.verb == "item" and args.role in ("raise", "clear"):
            if not args.json_file:
                raise ValueError("census intake needs --json FILE|-")
            payload = json.loads(read_text_source(args.json_file))
            if not isinstance(payload, list):
                raise ValueError("census intake takes one JSON array")
            for value in payload:
                watch.key_text(value["key"] if isinstance(value, dict) else value)
        seats = Seats.open()
        if args.verb == "items":
            opened = queue.open_items(queue.read(seats.store, "watch"))
            if args.json:
                print(json.dumps(opened, ensure_ascii=False, indent=1))
            else:
                for entry in opened:
                    cause, default = entry["item"], entry["default"]
                    print(f"{entry['n']}: {cause['key'][0]} · {cause['reason']} · raised {_hhmm(cause['raised_at'])}"
                          f" · default {json.dumps(default, ensure_ascii=False)}")
                if not opened:
                    print("watch: no open items")
            return 0
        if payload is not None:
            queue.ensure(seats.store)
            now, numbers = time.time(), []
            with seats.store.write("seats"):
                for value in payload:
                    numbers.append(watch.raise_item(seats.store, value, source="census") if args.role == "raise" else
                                   watch.clear_item(seats.store, value["key"] if isinstance(value, dict) else value,
                                                    at=now))
            print(json.dumps({"operation": args.role, "items": numbers}, ensure_ascii=False))
            return 0
        if args.number is None or args.how is None:
            raise ValueError("dispose with item watch N --as close|stay|dan|owner|release|steer|todo|default")
        until = datetime.fromisoformat(args.until.replace("Z", "+00:00")).timestamp() if args.until else None
        result = watch.act(seats, args.number, session=caller_session() or "", how=args.how, until=until,
                           force=args.force, why=args.why)
        print(f"watch item {args.number}: {result['item']['disposed']['how']} · settled")
        return 0
    except Refused as error:
        print(str(error))
        return 6
    except watch.ActFailed as error:
        print(f"oc.sh standing item: {error.code}: {error}", file=sys.stderr)
        return error.exit_code
    except (Exception, SystemExit) as error:
        print(f"oc.sh standing {args.verb}: {one_line(error)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
