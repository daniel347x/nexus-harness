#!/usr/bin/env python3
"""oc.sh allocator_agent: who covers as Dan's allocator agent (Allocator-059, …), and its wake: one release's shims onto
the standing seats core (scripts/engine/seats, spec [ap:D0GOY0]), where the allocator is a ROLE held by one session at
a time, numbered by the role and changed only by a handover.

    oc.sh allocator_agent status [--json]           covering · starting · overdue · stopped (exit 0 · 3 · 4 · 5)
    oc.sh allocator_agent beat --session ID --next 50m      the holder's completed wake and its next one
    oc.sh allocator_agent start [--page "[ap:P]"] [--agent quick-…] [--successor-of ID]   oc.sh standing hand-over
    oc.sh allocator_agent stop --session ID         oc.sh standing stop allocator (the holder only)

Never two allocators: `start` refuses while another covers or is starting, unless --successor-of names it. A retired
holder's `beat` is refused (`You are retired: Allocator-059 holds the allocator; end your turn.`); a beat from a
session that never held the role adopts nothing. The registry state file is read once, by `oc.sh standing migrate`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion" / "allocator-agent")   # the registry before the engine: read by migrate only
EXIT = {"covering": 0, "starting": 3, "overdue": 4, "stopped": 5}
AGENT = "quick-opus55-max"
ROW = "MGR_TOOL.allocator"
TARGET = "0.3"
ROLE = "allocator"
WAKE = "wake"   # the allocator role's wake duty (config/standing_roles.toml)


def iso(ts) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def duration(text: str) -> float:
    """'50m', '15m', '1h', '1h30m', '90s' or bare minutes → seconds."""
    raw = str(text).strip().lower()
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        return float(raw) * 60.0
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", raw)
    if not parts or "".join(f"{n}{u}" for n, u in parts) != raw.replace(" ", ""):
        raise ValueError(f"--next {text!r}: give a duration such as 50m, 15m or 1h")
    return sum(float(n) * {"h": 3600.0, "m": 60.0, "s": 1.0}[u] for n, u in parts)


def load(state_dir: Path | None = None) -> dict:
    """The pre-engine registry file (``current``, ``sessions``), read by ``oc.sh standing migrate``; never written."""
    state_dir = STATE_DIR if state_dir is None else state_dir
    try:
        data = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def seats():
    from engine.seats import Seats
    return Seats.open()


# @beacon[
#   id=oc-allocator-agent@status,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim onto Seats' health of the allocator role: covering, starting (a new tenure within its 65-minute grace), overdue (its reported next wake missed by ten minutes, or a holder its backend says is gone) or stopped; exit 0 · 3 · 4 · 5, in the shape oc.sh managers and the App read. No backend call with check_host=False.,
# ]
def status(*, now: float | None = None, state: dict | None = None, check_host: bool = True, alive=None) -> dict:
    """The allocator role's one reading (``state`` is ignored: the registry is the store's)."""
    reading = seats().health(ROLE, now=now, check_host=check_host, alive=alive)
    holder, facts = reading.holder, reading.facts
    return {"status": reading.state if reading.state in EXIT else "stopped",
            "session": holder.session if holder else None, "page": holder.page if holder else None,
            "title": holder.title if holder else None, "agent": holder.agent if holder else None,
            "started_at": holder.started_at if holder else None, "stopped_at": None,
            "last_wake_at": facts.get("last_done_at"), "next_wake_at": facts.get("next_due_at"), "wakes": 0,
            "host": facts.get("host"), "alive": facts.get("alive"), "reason": reading.reason}


def line(report: dict) -> str:
    """One line: the `oc.sh managers` Allocator: line and the text form of `status`."""
    title, sid = report.get("title"), report.get("session")
    who = f"{title} (role:{ROLE})" if title else (f"role:{ROLE}" if sid else "none")
    bits = [report["status"], who]
    if sid:
        bits.append(sid)
    if report.get("page"):
        bits.append(f"page {report['page']}")
    bits.append(report["reason"])
    if report.get("host"):
        bits.append(f"host: {report['host']}")
    return " · ".join(bits)


class Retired(ValueError):
    """A retired holder's verb (§14.3): its refusal line, and nothing changed."""


# @beacon[
#   id=oc-allocator-agent@beat,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim: the holder's completed wake and when the next is due, recorded on the role's wake duty (seats_duties; S-B's oc.sh standing done allocator wake --next replaces it). It adopts no one; a retired holder is refused.,
# ]
def beat(session: str, page: str | None = None, next_s: float = 3000.0, *, now: float | None = None,
         state_dir: Path | None = None) -> tuple[dict, str | None]:
    """Record the holder's wake → (status, warning)."""
    from engine.seats import clock
    now = time.time() if now is None else now
    s = seats()
    hold = s.holds(ROLE, session)
    if hold.tenure is not None and not hold.ok:
        raise Retired(hold.refusal)
    if not hold.ok:
        return status(now=now, check_host=False), (
            f"{session} does not hold the allocator ({hold.current.title if hold.current else 'nobody'} does): nothing "
            f"adopts a session but a handover. To make it the allocator: oc.sh standing hand-over allocator --to "
            f"{session}")
    clock.record_done(s.store, ROLE, WAKE, next_at=now + next_s, now=now)
    return status(now=now, check_host=False), None


# @beacon[
#   id=oc-allocator-agent@stop,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim for oc.sh standing stop allocator: stands the holder down (Seats.stand_down, told through the Door); it never signals or ends a process. A session that does not hold the allocator is refused.,
# ]
def stop(session: str, *, now: float | None = None, state_dir: Path | None = None) -> dict:
    holder = seats().holder(ROLE)
    if holder is None or holder.session != session:
        raise ValueError(f"{session} does not hold the allocator ({holder.title if holder else 'nobody'} does): "
                         "nothing to stop")
    seats().stand_down(ROLE, now=now)
    return status(now=now, check_host=False)


# @beacon[
#   id=oc-allocator-agent@start,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim for oc.sh standing hand-over allocator (Seats.hand_over: the allocator ladder's seat unless an agent is named, a page from the allocator's launch template unless --page names one, the start, the stand-down line to the predecessor). Never two allocators: a covering or starting holder is handed over only with --successor-of naming it.,
# ]
def start(page: str | None = None, *, successor_of: str | None = None, title: str | None = None,
          agent: str | None = None, now: float | None = None, state_dir: Path | None = None, launcher=None,
          check_host: bool = True, alive=None) -> dict:
    now = time.time() if now is None else now
    s = seats()
    current = status(now=now, check_host=check_host, alive=alive)
    holder = s.holder(ROLE)
    if successor_of and (holder is None or successor_of != holder.session):
        raise ValueError(f"--successor-of {successor_of}: the current allocator is {current['session'] or 'none'}")
    if current["status"] in ("covering", "starting") and successor_of != current["session"]:
        raise ValueError(f"{current['session']} is {current['status']}: never two allocators. Hand over with "
                         f"--successor-of {current['session']}, or stop it first.")
    if title:
        raise ValueError(f"--title {title}: the allocator's titles come from its one number")
    starter = None
    if launcher:
        from oc_inbox_agent import _Launcher
        starter = _Launcher(lambda pg, ttl, ag, target: launcher(pg, ttl, ag), page)
    done = s.hand_over(ROLE, page=page, agent=agent, expect=holder.number if holder else 0, now=now, starter=starter)
    if done.pick and done.pick != "named":
        print(f"🎛️ allocator agent: {done.agent} · {done.pick}", flush=True)
    return status(now=now, check_host=False)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh allocator_agent", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    shown = verbs.add_parser("status", help="who covers: covering · starting · overdue · stopped (exit 0·3·4·5)")
    shown.add_argument("--json", action="store_true")
    shown.add_argument("--no-host", action="store_true", help="skip the session's liveness check")
    beats = verbs.add_parser("beat", help="register one completed wake")
    beats.add_argument("--session", required=True)
    beats.add_argument("--page", help="(ignored: the page is the tenure's)")
    beats.add_argument("--next", required=True, help="time to the next wake: 50m, 15m, 1h")
    starts = verbs.add_parser("start", help="launch the next allocator on its session page")
    starts.add_argument("--page", help="an existing session page (default: a new one from the allocator's template)")
    starts.add_argument("--successor-of", help="the covering allocator handing over")
    starts.add_argument("--agent", help="override the allocator ladder with a named quick agent")
    stops = verbs.add_parser("stop", help="record a stand-down (never ends a process)")
    stops.add_argument("--session", required=True)
    args = parser.parse_args(argv)
    try:
        if args.verb == "status":
            report = status(check_host=not args.no_host)
            print(json.dumps({**report, **{k: iso(report[k]) for k in (
                "started_at", "stopped_at", "last_wake_at", "next_wake_at")}}, indent=1)
                  if args.json else "Allocator: " + line(report))
            return EXIT.get(report["status"], 5)
        if args.verb == "beat":
            report, warning = beat(args.session, args.page, duration(args.next))
            if warning:
                print(f"⚠️  {warning}", file=sys.stderr)
            print("Allocator: " + line(report))
            return 0
        if args.verb == "start":
            report = start(args.page, successor_of=args.successor_of, agent=args.agent)
            print("Allocator: " + line(report))
            return 0
        report = stop(args.session)
        print(f"Allocator: {args.session} stood down · now {line(report)}")
        return 0
    except Retired as refused:
        print(str(refused))
        return 6
    except (ValueError, RuntimeError) as exc:
        print(f"oc.sh allocator_agent {args.verb}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
