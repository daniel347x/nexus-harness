#!/usr/bin/env python3
"""oc.sh standing: the standing seats (spec [ap:D0GOY0]): who holds each role, handovers, and recovery.

    oc.sh standing holder ROLE [--json]          who holds the role now (number, session, page, since)
    oc.sh standing hand-over ROLE [--to SESSION] [--page P] [--agent quick-…] [--carry FILE] [--dry-run]
                                                 end the tenure and open the next: the ladder's seat, a page from the
                                                 role's launch template, the start, the predecessor's stand-down line
    oc.sh standing stop ROLE                     stand the role down (no successor; programs reach the primary)
    oc.sh standing health [ROLE] [--json]        one reading per role: covering · starting · overdue · stopped
    oc.sh standing migrate [--apply] [--inbox-state F] [--allocator-state F] [--titles F] [--coverage F]
                                                 today's registries into the store, numbered as their pages are titled
    oc.sh standing ensure [--dry-run]            recover the inbox and allocator after a reboot, a missed wake, a wall
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
NAMES = {"inbox_agent": "Inbox", "allocator_agent": "Allocator"}
ROLE_OF = {"inbox_agent": "inbox", "allocator_agent": "allocator"}   # ensure's names → the declared roles
AP = r"\[ap:[A-Za-z0-9]+\]"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


@dataclass(frozen=True)
class SessionReading:
    alive: bool | None
    reason: str
    agent: str | None = None
    model: str | None = None
    can_resume: bool = False


def one_line(value, limit=240) -> str:
    return " ".join(str(value).split())[:limit] or type(value).__name__


def read_session(session: str, *, resumable: bool = False) -> SessionReading:
    """One backend read for liveness and the seat actually in use, including pre-ladder registrations."""
    if session.startswith("cc-"):
        from oc_backend import connect

        try:
            host = connect(require_seats=False, wait=False)
            record = host.call("state", execution_id=session, wait=False)
        except Exception as exc:  # noqa: BLE001 — a failed observation is not a missing session
            if "unknown exact execution ID" in str(exc):
                return SessionReading(False, "its Claude session is gone")
            return SessionReading(None, f"host unreadable ({one_line(exc)})")
        if not isinstance(record, dict):
            return SessionReading(None, "host returned an unreadable session record")
        owner, state = record.get("owner"), record.get("state")
        model = record.get("actual_model") or record.get("requested_model")
        model = model if isinstance(model, str) else None
        if model and "/" not in model:
            model = f"anthropic/{model}"
        agent = record.get("agent")
        if owner == "host" and state in ("ready", "launching", "initializing"):
            return SessionReading(True, f"alive ({state})", agent, model)
        if record.get("archived"):
            return SessionReading(False, "its Claude session is archived", agent, model)
        if owner == "gone" and record.get("last_input_uuid") and state not in ("launch_failed", "launch_blocked"):
            return SessionReading(resumable, "its process ended; a message resumes it", agent, model, can_resume=True)
        if owner in (None, "unknown", "draining") or state == "ownership_unknown":
            return SessionReading(None, f"host session liveness unknown ({owner or 'no owner'} · {state or 'no state'})",
                                  agent, model)
        return SessionReading(False, f"the host has no live session ({owner} · {state})", agent, model)

    from oc_client import oc_request

    try:
        code, record = oc_request("GET", f"/api/session/{session}", timeout=5)
    except Exception as exc:  # noqa: BLE001 — a failed observation is not a missing session
        return SessionReading(None, f"OpenCode unreadable ({one_line(exc)})")
    if code == 404:
        return SessionReading(False, "its OpenCode session is gone")
    if code != 200 or not isinstance(record, dict) or not record.get("id"):
        return SessionReading(None, f"OpenCode session unreadable (HTTP {code})")
    meta = record["metadata"] if isinstance(record.get("metadata"), dict) else {}
    identities = record.get("model")
    model = identities if isinstance(identities, str) and "/" in identities else None
    if isinstance(identities, dict):
        provider, identifier = identities.get("providerID"), identities.get("id") or identities.get("modelID")
        if provider and identifier:
            model = f"{provider}/{identifier}"
    if not model and isinstance(meta.get("model"), str):
        model = meta["model"]
    agent = meta.get("agent") or record.get("agent")
    if isinstance(record.get("time"), dict) and record["time"].get("archived"):
        return SessionReading(False, "its OpenCode session is archived", agent, model)
    return SessionReading(True, "alive (OpenCode)", agent, model)


def boot_time() -> int | None:
    """Linux boot time: a surviving OpenCode conversation does not mean its pre-reboot timers survived."""
    try:
        with open("/proc/stat", encoding="ascii") as stat:
            return next(int(row.split()[1]) for row in stat if row.startswith("btime "))
    except (OSError, ValueError, StopIteration):
        return None


def plan(role: str, status: dict, *, family: str | None, band: str | None, boot_at: int | None,
         can_resume: bool = False) -> dict:
    """Decide from status evidence and the current family band. A deliberate stop wins over every recovery."""
    sid, state = status.get("session"), status["status"]
    last = status.get("last_wake_at") or status.get("started_at")
    if status.get("stopped_at") is not None:
        action, reason = "leave", f"deliberately stood down ({status['reason']})"
    elif not sid:
        action, reason = "leave", status["reason"]
    elif band == "wall" or (status.get("alive") is False and not can_resume):
        action = "successor"
        reason = f"{family} is at its wall" if band == "wall" else status.get("host") or "session is gone"
    elif boot_at is not None and last is not None and last < boot_at:
        action, reason = "wake", "the conversation survived, but its last wake or start predates this boot"
    elif can_resume or state in ("overdue", "stopped"):
        action, reason = "wake", status["reason"]
    else:
        action, reason = "leave", status["reason"]
    if sid and status.get("alive") is None and status.get("stopped_at") is None:
        reason += f"; {status.get('host') or 'session liveness unknown'}"
    return {"role": role, "title": status.get("title") or NAMES[role], "session": sid, "page": status.get("page"),
            "family": family, "band": band, "status": state, "action": action, "reason": reason}


def command(argv: list[str], *, text: str | None = None, selected: bool = False) -> None:
    """Use the existing CLI paths; keep their multi-line receipts off the two-line ensure output."""
    env = {**os.environ, "OC_SEAT_POSTURE": "off"} if selected else None
    result = subprocess.run(["bash", str(HERE / "oc.sh"), *argv], input=text,
                            stdin=None if text is not None else subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", env=env)
    if result.returncode:
        lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
        raise RuntimeError(f"{' '.join(argv[:2])} exit {result.returncode}: {one_line(' '.join(lines[-2:]))}")


def wake(item: dict) -> None:
    from oc_common import newest_manager_session
    from oc_managers import caller_identity

    if item["session"].startswith("ses_"):
        # The OpenCode service may have come up before the daemon. Use the same quick-folder MCP
        # connect and settle step a fresh standing seat gets; a failed check warns, not blocks delivery.
        from oc_seat import wait_quick_mcp

        try:
            wait_quick_mcp(max_s=30)
        except (Exception, SystemExit) as exc:
            item["warning"] = f"OpenCode's Workflowy connection is unconfirmed ({one_line(exc)})"

    if item["role"] == "inbox_agent":
        route = ["--manager", "inbox"]
        text = ("Standing agent recovery: settle this message and the open queue. If no collector runs for an "
                "outstanding batch, reattach; if a batch waits with no tick, re-arm it. Re-arm your bell if down "
                "and resume the hourly check-in if it is not already armed and the inbox owns it.")
    else:
        if not item["page"]:
            raise ValueError("no allocator session page is registered")
        route = [item["page"], "--sid", item["session"], "--socket", item["page"], "--force", "--no-reminder"]
        text = "Standing agent recovery: run one allocator wake now and re-arm your timer if it is not already armed."
    caller = caller_identity()
    if caller.get("manager") and caller.get("stamp"):
        route += ["--session", caller["stamp"]]
    elif not caller.get("conversation"):
        # The boot script acts for the current Manager without requiring a prior interactive --remember.
        nnn = asyncio.run(newest_manager_session())
        if nnn is not None:
            route += ["--session", f"{nnn:03d}"]
    command(["steer", *route, "--asks", "--file", "-"], text=text)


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


def ensure(dry_run: bool) -> list[dict]:
    import oc_allocator_agent
    import oc_inbox_agent
    import oc_seat_posture as posture

    reading = (None, None, "posture check off") if posture.disabled() else posture.read_bands()
    bands = reading[0] or {}
    families, boot_at = posture.call_families(), boot_time()
    ladder_read = None
    items = []
    for role, module in (("inbox_agent", oc_inbox_agent), ("allocator_agent", oc_allocator_agent)):
        state = module.load()
        seen = SessionReading(None, "session not read")

        def alive(sid):
            nonlocal seen
            seen = read_session(sid, resumable=(role == "inbox_agent"))
            return seen.alive, seen.reason

        report = module.status(state=state, alive=alive)
        try:
            model = seen.model or posture.model_of_agent(seen.agent or report["agent"])
        except (OSError, UnicodeError):
            model = None
        family = posture.family_of(model, families)
        item = plan(role, report, family=family, band=bands.get(family), boot_at=boot_at, can_resume=seen.can_resume)
        if not bands and reading[2]:
            item["posture"] = reading[2]
            if item["action"] != "successor":
                item["reason"] += f"; posture: {reading[2]}"
        item["outcome"] = "unchanged" if item["action"] == "leave" else "planned"
        items.append(item)
        try:
            if item["action"] == "wake" and not dry_run:
                wake(item)
                item["outcome"] = "woken"
            elif item["action"] == "successor":   # Seats' prepared handover: page from the template, start, tell
                if ladder_read is None and bands:
                    ladder_read = posture.read_ladders()
                pick = posture.standing_seat(role, module.AGENT, reading=reading, ladder_read=ladder_read)
                item.update(next_agent=pick.agent, pick=pick.detail)
                from engine.seats import Seats
                from engine.seats.handover import next_number
                seat_role, s = ROLE_OF[role], Seats.open()
                holder = s.holder(seat_role)
                item["next_title"] = f"{NAMES[role]}-{next_number(s.store, seat_role):03d}"
                if not dry_run:
                    done = s.hand_over(seat_role, agent=pick.agent, expect=holder.number if holder else 0,
                                       ending="recovered")
                    item.update(next_title=done.title, next_page=done.page, outcome="started")
        except Exception as exc:  # noqa: BLE001 — a problem with one role must not strand the other
            item["error"] = one_line(exc)
            if item["outcome"] != "started":
                item["outcome"] = "error"
    return items


def line(item: dict) -> str:
    action, outcome = item["action"], item["outcome"]
    if action == "successor":
        verb = "started" if outcome == "started" else "would start" if outcome == "planned" else "could not start"
        effect = f"{verb} {item.get('next_title') or 'successor'}"
        if item.get("next_page"):
            effect += f" {item['next_page']}"
        effect += f" on {item['next_agent']} ({item['pick']})" if item.get("next_agent") else ""
    elif action == "wake":
        effect = {"woken": "woke", "planned": "would wake", "error": "could not wake"}[outcome]
    else:
        effect = "left alone" if outcome == "unchanged" else "waiting"
    family, band = item.get("family"), item.get("band")
    meter = f"{family} {band or 'band unknown'}" if family else "family unknown"
    warning = f" · {item['warning']}" if "warning" in item else ""
    error = f" · {item['error']}" if "error" in item else ""
    return " ".join(f"{item['title']}: {effect} · {meter} · {item['reason']}{warning}{error}".split())


def _hhmm(ts) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "?"


def tenure_line(tenure) -> str:
    bits = [tenure.title, tenure.session]
    if tenure.page:
        bits.append(f"page {tenure.page}")
    bits.append(f"since {_hhmm(tenure.started_at)}")
    return " · ".join(bits)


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
    if args.json:
        print(json.dumps({"tenures": plan.tenures, "duties": plan.duties, "problems": plan.problems,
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
        for line_ in plan.notes:
            print(line_)
        for problem in plan.problems:
            print(f"⚠️  {problem}")
    if not args.apply:
        print("Plan only: nothing written (--apply writes it, once).")
        return 2 if plan.problems else 0
    with Store.open() as store:
        for said in moving.apply(store, plan):
            print(f"✅ {said}")
    if allocator_path.exists():   # fully moved: the registry is history (the inbox's file keeps its watches until S-C)
        allocator_path.rename(allocator_path.with_name(allocator_path.name + ".migrated"))
        print(f"renamed {allocator_path} → {allocator_path.name}.migrated")
    return 0


# @beacon[
#   id=oc-standing@main,
#   slice_labels=opc-allocator-agent,opc-engine,
#   kind=ast,
#   comment=oc.sh standing: holder (who holds a role now), hand-over (Seats.hand_over: the ladder's seat, a page from the role's launch template, the start, the predecessor's stand-down line; --to adopts a given session), stop (stand down), health (one reading per role), migrate (the registries into the store, numbered as their pages are titled; --apply once) and ensure (wakes overdue survivors or hands a gone holder over through Seats; reboot readiness waits for OpenCode, the Claude host and a Workflowy tab).,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh standing", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    repair = verbs.add_parser("ensure", help="wake surviving standing sessions or start successors")
    repair.add_argument("--dry-run", action="store_true", help="show the same plan without writing or sending")
    repair.add_argument("--json", action="store_true", help="emit the plan and outcomes as JSON")
    repair.add_argument("--wait-ready", action="store_true", help="at boot, give the services and Workflowy tab time")
    held = verbs.add_parser("holder", help="who holds the role now")
    held.add_argument("role")
    held.add_argument("--json", action="store_true")
    hand = verbs.add_parser("hand-over", help="end the role's tenure and open the next")
    hand.add_argument("role")
    hand.add_argument("--to", help="adopt this exact session (cc-… or ses_…) instead of starting one")
    hand.add_argument("--page", help="the new holder's page (default: a new page from the role's template)")
    hand.add_argument("--agent", help="the seat to start (default: the role's ladder)")
    hand.add_argument("--carry", help="a short note for the successor, under 'From your predecessor' (a file)")
    hand.add_argument("--title", help="an adopted role's tenure title (e.g. Manager-Session-342)")
    hand.add_argument("--dry-run", action="store_true", help="say what would happen; change nothing")
    stops = verbs.add_parser("stop", help="stand the role down (no successor)")
    stops.add_argument("role")
    healths = verbs.add_parser("health", help="one reading per role")
    healths.add_argument("role", nargs="?")
    healths.add_argument("--json", action="store_true")
    healths.add_argument("--no-host", action="store_true", help="skip the holders' liveness reads")
    moves = verbs.add_parser("migrate", help="today's registries into the engine's store (plan; --apply writes)")
    moves.add_argument("--apply", action="store_true")
    moves.add_argument("--inbox-state", help="the inbox's state.json (default: the live one)")
    moves.add_argument("--allocator-state", help="the allocator's state.json (default: the live one)")
    moves.add_argument("--titles", help="a JSON {page: title} instead of reading the role Docks")
    moves.add_argument("--coverage", help="a JSON of the host's coverage state (next_wake_at, last_check_at)")
    moves.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.verb == "migrate":
        return migrate(args)
    if args.verb != "ensure":
        from engine.seats import HandoverConflict, Seats, Unheld
        from engine.seats.roles import UnknownRole
        try:
            s = Seats.open()
            if args.verb == "holder":
                tenure = s.holder(args.role)
                if args.json:
                    print(json.dumps(tenure.__dict__ if tenure else None, ensure_ascii=False, indent=1))
                else:
                    print(f"{args.role}: " + (tenure_line(tenure) if tenure else "nobody holds it"))
                return 0 if tenure else 5
            if args.verb == "health":
                names = [args.role] if args.role else list(s.roles.roles)
                readings = {n: s.health(n, check_host=not args.no_host) for n in names}
                if args.json:
                    print(json.dumps({n: {"state": r.state, "reason": r.reason, "facts": r.facts,
                                          "holder": r.holder.__dict__ if r.holder else None}
                                      for n, r in readings.items()}, ensure_ascii=False, indent=1, default=str))
                else:
                    for n, r in readings.items():
                        print(f"{n}: {r.state} · {r.reason}")
                return 0
            if args.verb == "stop":
                ended = s.stand_down(args.role)
                print(f"{args.role}: {ended.title} stood down; nobody holds it now")
                return 0
            current = s.holder(args.role)
            if args.dry_run:
                from engine.seats.handover import next_number
                nxt = f"{s.roles.role(args.role).title}-{next_number(s.store, args.role):03d}" \
                    if s.roles.role(args.role).how == "held" else args.title
                print(f"{args.role}: would hand over from {current.title if current else 'nobody'} to "
                      f"{args.to or nxt} ({'adopted' if args.to else 'started from the ladder and the template'})")
                return 0
            carry = Path(args.carry).read_text(encoding="utf-8") if args.carry else None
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
        items = [{"role": role, "title": title, "action": "wait", "outcome": "pending",
                  "reason": f"{pending}; run oc.sh standing ensure when ready"} for role, title in NAMES.items()]
    else:
        items = ensure(args.dry_run)
    if args.json:
        print(json.dumps({"dry_run": args.dry_run, "agents": items}, ensure_ascii=False, indent=2))
    else:
        for item in items:
            print(line(item))
    return 2 if any("error" in item for item in items) else 0


if __name__ == "__main__":
    sys.exit(main())
