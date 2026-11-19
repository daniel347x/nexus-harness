#!/usr/bin/env python3
"""oc.sh allocator_agent: who covers as Dan's allocator agent (Allocator-001, -002, …), and its heartbeat.

    oc.sh allocator_agent status [--json]           covering · starting · overdue · stopped (exit 0 · 3 · 4 · 5)
    oc.sh allocator_agent beat --session ID --page "[ap:P]" --next 50m     after every completed wake
    oc.sh allocator_agent start --page "[ap:P]" [--agent quick-…] [--successor-of ID] [--title Allocator-NNN]
    oc.sh allocator_agent stop --session ID         a stand-down, recorded; it never stops a process

Never two allocators: `start` refuses while another covers or is starting, unless --successor-of names it.
`start` picks from the allocator's seat ladder unless an agent is named. `status` also asks the session's backend
whether it is still alive; a missing session reads overdue. `oc.sh standing ensure` recovers coverage. State lives in
~/.local/state/opencode-companion/allocator-agent/state.json. Design: [ap:S85WIA] §2–§3, contract [ap:R6D10A].
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion" / "allocator-agent")
COVER_WITHIN = 65 * 60      # a completed wake within 65 minutes covers
OVERDUE_AFTER = 10 * 60     # the next wake missed by more than ten minutes is overdue
STARTING_GRACE = 65 * 60    # a started session has this long to complete its first wake
EXIT = {"covering": 0, "starting": 3, "overdue": 4, "stopped": 5}
AGENT = "quick-opus55-max"
ROW = "MGR_TOOL.allocator"
TARGET = "0.3"
OC_SH = Path(__file__).resolve().parent / "oc.sh"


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
    state_dir = STATE_DIR if state_dir is None else state_dir
    try:
        data = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(state: dict, state_dir: Path | None = None) -> None:
    state_dir = STATE_DIR if state_dir is None else state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_dir / "state.json")


def host_alive(session: str) -> tuple[bool | None, str]:
    """(alive, why) from the Claude host or OpenCode; (None, why) when the backend cannot be read."""
    from oc_standing import read_session

    seen = read_session(session)
    return seen.alive, seen.reason


# @beacon[
#   id=oc-allocator-agent@status,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Who covers now: covering (recent wake), starting (no wake yet, within 65 minutes), overdue (missed wake or missing live session) or stopped (stood down or never registered); exit 0 · 3 · 4 · 5. Reports the agent, start and stand-down stamps, and whether Claude Code or OpenCode still has the session, also when the wake was already overdue. No backend call with check_host=False.,
# ]
def status(*, now: float | None = None, state: dict | None = None, check_host: bool = True,
           alive=None) -> dict:
    """The current allocator's status, from the heartbeat and (optionally) the host's session record."""
    now = time.time() if now is None else now
    state = load() if state is None else state
    current = state.get("current")
    record = (state.get("sessions") or {}).get(current) if current else None
    out = {"status": "stopped", "session": current, "page": None, "title": None, "agent": None,
           "started_at": None, "stopped_at": None, "last_wake_at": None, "next_wake_at": None, "wakes": 0,
           "host": None, "alive": None, "reason": "no allocator has registered"}
    if not record:
        return out
    out.update({key: record.get(key) for key in ("page", "title", "agent", "started_at", "stopped_at",
                                                "last_wake_at", "next_wake_at")}, wakes=record.get("wakes", 0))
    if record.get("stopped_at") is not None:
        out.update(status="stopped", reason=f"stood down {iso(record['stopped_at'])}")
        return out
    last, nxt = record.get("last_wake_at"), record.get("next_wake_at")
    if last is None:
        started = record.get("started_at") or 0
        if now - started <= STARTING_GRACE:
            out.update(status="starting", reason=f"started {iso(started)}; no completed wake yet")
        else:
            out.update(status="overdue", reason=f"started {iso(started)} and never completed a wake")
    elif nxt is not None and now > nxt + OVERDUE_AFTER:
        out.update(status="overdue", reason=f"its next wake ({iso(nxt)}) was missed by "
                                            f"{(now - nxt) / 60:.0f} minutes")
    elif now - last > max(COVER_WITHIN, (nxt or last) - last + OVERDUE_AFTER):
        out.update(status="overdue", reason=f"no completed wake since {iso(last)}")
    else:
        out.update(status="covering", reason=f"last wake {iso(last)}; next {iso(nxt)}")
    if check_host:
        live, why = (alive or host_alive)(current)
        out.update(host=why, alive=live)
        if live is False and out["status"] != "overdue":
            out.update(status="overdue", reason=f"{why}: its timer is gone; run oc.sh standing ensure")
    return out


def line(report: dict) -> str:
    """One line: the `oc.sh managers` Allocator: line and the text form of `status`."""
    who = " ".join(x for x in (report.get("title"), report.get("session")) if x) or "none"
    bits = [report["status"], who]
    if report.get("page"):
        bits.append(f"page {report['page']}")
    bits.append(report["reason"])
    if report.get("host"):
        bits.append(f"host: {report['host']}")
    return " · ".join(bits)


# @beacon[
#   id=oc-allocator-agent@beat,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Registers one completed wake (session, page, next wake): the first beat with nobody covering adopts the session as the current allocator, so a hand-launched Allocator-001 turns covering; a beat from another session while one covers is recorded but never takes coverage.,
# ]
def beat(session: str, page: str, next_s: float, *, now: float | None = None,
         state_dir: Path | None = None) -> tuple[dict, str | None]:
    """Record the wake; return (status, warning)."""
    now = time.time() if now is None else now
    state = load(state_dir)
    sessions = state.setdefault("sessions", {})
    record = sessions.setdefault(session, {"started_at": now, "title": None, "successor_of": None})
    record.update(page=page, last_wake_at=now, next_wake_at=now + next_s, wakes=int(record.get("wakes", 0)) + 1)
    record.pop("stopped_at", None)
    warning = None
    current = state.get("current")
    if current != session:
        covering = status(now=now, state=state, check_host=False)["status"] in ("covering", "starting")
        if current and covering:
            warning = (f"{current} is the current allocator; this beat is recorded but coverage stays with it. "
                       "Two allocators must never run: if you are not its successor, stop and tell the Manager.")
        else:
            state["current"] = session
    save(state, state_dir)
    return status(now=now, state=state, check_host=False), warning


# @beacon[
#   id=oc-allocator-agent@stop,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Records one session's stand-down (the handoff's last act, or the Manager's); it never signals or ends a process. Stopping the current allocator makes status read stopped; a predecessor's stop leaves its successor covering.,
# ]
def stop(session: str, *, now: float | None = None, state_dir: Path | None = None) -> dict:
    now = time.time() if now is None else now
    state = load(state_dir)
    record = (state.get("sessions") or {}).get(session)
    if record is None:
        raise ValueError(f"{session} is not a registered allocator session")
    record["stopped_at"] = now
    save(state, state_dir)
    return status(now=now, state=state, check_host=False)


def next_title(state: dict, successor_of: str | None) -> str:
    """One past the highest Allocator-NNN title or the count of registered sessions, whichever is larger
    (beat adopts a hand-launched Allocator-001 with no title); a successor is at least Allocator-002."""
    sessions = list((state.get("sessions") or {}).values())
    numbers = [int(m.group(1)) for r in sessions for m in [re.match(r"Allocator-(\d+)", str(r.get("title") or ""))]
               if m]
    return f"Allocator-{max(numbers + [len(sessions), 1 if successor_of else 0]) + 1:03d}"


def launch(page: str, title: str, agent: str, *, posture_check: bool = True) -> str:
    """Launch on the allocator's own row, on either backend. Only an overridden seat needs the quick-seat warning."""
    command = ["bash", str(OC_SH), "seat", "quick", "--agent", agent, "--socket", page, "--row", ROW,
               "--title", title, "--target", TARGET, "--no-wait"]
    env = None if posture_check else {**os.environ, "OC_SEAT_POSTURE": "off"}
    done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False, env=env)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    found = re.search(r"QUICK WORKER (cc-[0-9a-f-]{36}|ses_[0-9A-Za-z]+)", done.stdout)
    if done.returncode != 0 or not found:
        raise RuntimeError(f"the seat launch failed (exit {done.returncode}); nothing was registered")
    return found.group(1)


# @beacon[
#   id=oc-allocator-agent@start,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Launches the next allocator on its session page, using its standing ladder unless an agent is named (fallback quick-opus55-max). Registers the chosen agent and session as starting on row MGR_TOOL.allocator, target 0.3. Covering or starting requires an exact predecessor; a successor uses the same pick.,
# ]
def start(page: str, *, successor_of: str | None = None, title: str | None = None, agent: str | None = None,
          now: float | None = None, state_dir: Path | None = None, launcher=None, check_host: bool = True,
          alive=None) -> dict:
    now = time.time() if now is None else now
    state = load(state_dir)
    current = status(now=now, state=state, check_host=check_host, alive=alive)
    if successor_of and successor_of != current["session"]:
        raise ValueError(f"--successor-of {successor_of}: the current allocator is {current['session'] or 'none'}")
    if current["status"] in ("covering", "starting") and successor_of != current["session"]:
        raise ValueError(f"{current['session']} is {current['status']}: never two allocators. Hand over with "
                         f"--successor-of {current['session']}, or stop it first.")
    title = title or next_title(state, successor_of)
    explicit = agent is not None
    if not explicit:
        from oc_seat_posture import standing_seat

        pick = standing_seat("allocator_agent", AGENT)
        agent = pick.agent
        print(f"🎛️ allocator agent: {agent} · {pick.detail}", flush=True)
    session = launcher(page, title, agent) if launcher else launch(page, title, agent, posture_check=explicit)
    state.setdefault("sessions", {})[session] = {"page": page, "title": title, "started_at": now, "agent": agent,
                                                 "successor_of": successor_of, "wakes": 0}
    state["current"] = session
    save(state, state_dir)
    return status(now=now, state=state, check_host=False)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh allocator_agent", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    shown = verbs.add_parser("status", help="who covers: covering · starting · overdue · stopped (exit 0·3·4·5)")
    shown.add_argument("--json", action="store_true")
    shown.add_argument("--no-host", action="store_true", help="skip the session's liveness check")
    beats = verbs.add_parser("beat", help="register one completed wake")
    beats.add_argument("--session", required=True)
    beats.add_argument("--page", required=True)
    beats.add_argument("--next", required=True, help="time to the next wake: 50m, 15m, 1h")
    starts = verbs.add_parser("start", help="launch the next allocator on its session page")
    starts.add_argument("--page", required=True, help="the new session page (its note holds the launch prompt)")
    starts.add_argument("--successor-of", help="the covering allocator handing over")
    starts.add_argument("--title", help="default Allocator-NNN, the next number")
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
            return EXIT[report["status"]]
        if args.verb == "beat":
            report, warning = beat(args.session, args.page, duration(args.next))
            if warning:
                print(f"⚠️  {warning}", file=sys.stderr)
            print("Allocator: " + line(report))
            return 0
        if args.verb == "start":
            report = start(args.page, successor_of=args.successor_of, title=args.title, agent=args.agent)
            print("Allocator: " + line(report))
            return 0
        report = stop(args.session)
        print(f"Allocator: {args.session} stood down · now {line(report)}")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"oc.sh allocator_agent {args.verb}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
