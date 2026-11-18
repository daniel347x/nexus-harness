#!/usr/bin/env python3
"""oc.sh allocator_agent: who covers as Dan's allocator agent (Allocator-001, -002, …), and its heartbeat.

    oc.sh allocator_agent status [--json]           covering · starting · overdue · stopped (exit 0 · 3 · 4 · 5)
    oc.sh allocator_agent beat --session ID --page "[ap:P]" --next 50m     after every completed wake
    oc.sh allocator_agent start --page "[ap:P]" [--successor-of ID] [--title Allocator-NNN]
    oc.sh allocator_agent stop --session ID         a stand-down, recorded; it never stops a process

Never two allocators: `start` refuses while another covers or is starting, unless --successor-of names it.
`status` also asks the Claude host whether the session is still alive; a dead session (a host restart takes
its timer) reads overdue, and the Manager restarts the allocator. State lives only in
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
    """(alive, why) from the Claude host's own session record; (None, why) when the host cannot be read."""
    if not str(session).startswith("cc-"):
        return None, "not a Claude Code session: liveness not checked"
    try:
        import oc_claude
        record = oc_claude.status(session)["record"]
    except Exception as exc:  # noqa: BLE001 - an unreadable host is unknown, never dead
        return None, f"host unreadable ({' '.join(str(exc).split())[:120]})"
    owner, state = record.get("owner"), record.get("state")
    if owner == "host" and state in ("ready", "launching", "initializing"):
        return True, f"alive ({state})"
    return False, f"the host has no live session ({owner or 'no owner'} · {state or 'no state'})"


# @beacon[
#   id=oc-allocator-agent@status,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Who covers now: covering (a completed wake recently and the next wake not missed by more than ten minutes), starting (launched, no wake yet, within 65 minutes), overdue (a wake missed, or the host has no live session) or stopped (stood down, or never started); exit 0 · 3 · 4 · 5. The host check is skipped when check_host is False.,
# ]
def status(*, now: float | None = None, state: dict | None = None, check_host: bool = True,
           alive=None) -> dict:
    """The current allocator's status, from the heartbeat and (optionally) the host's session record."""
    now = time.time() if now is None else now
    state = load() if state is None else state
    current = state.get("current")
    record = (state.get("sessions") or {}).get(current) if current else None
    out = {"status": "stopped", "session": current, "page": None, "title": None, "last_wake_at": None,
           "next_wake_at": None, "wakes": 0, "host": None, "reason": "no allocator has registered"}
    if not record:
        return out
    out.update({"page": record.get("page"), "title": record.get("title"), "wakes": record.get("wakes", 0),
                "last_wake_at": record.get("last_wake_at"), "next_wake_at": record.get("next_wake_at")})
    if record.get("stopped_at"):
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
    if check_host and out["status"] in ("covering", "starting"):
        live, why = (alive or host_alive)(current)
        out["host"] = why
        if live is False:
            out.update(status="overdue", reason=f"{why}: its timer is gone; the Manager restarts the allocator")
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


def launch(page: str, title: str, agent: str) -> str:
    """The seat launch step 0 used, on the allocator's own row; returns the new cc-… id."""
    command = ["bash", str(OC_SH), "seat", "quick", "--agent", agent, "--socket", page, "--row", ROW,
               "--title", title, "--target", TARGET, "--no-wait"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    found = re.search(r"QUICK WORKER (cc-[0-9a-f-]{36})", done.stdout)
    if done.returncode != 0 or not found:
        raise RuntimeError(f"the seat launch failed (exit {done.returncode}); nothing was registered")
    return found.group(1)


# @beacon[
#   id=oc-allocator-agent@start,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Launches the next allocator on its session page (quick-opus55-max, row MGR_TOOL.allocator, target 0.3) and registers it as starting. Never two: refuses while another session covers or is starting unless --successor-of names it; an overdue or stopped allocator may be replaced.,
# ]
def start(page: str, *, successor_of: str | None = None, title: str | None = None, agent: str = AGENT,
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
    session = (launcher or launch)(page, title, agent)
    state.setdefault("sessions", {})[session] = {"page": page, "title": title, "started_at": now,
                                                 "successor_of": successor_of, "wakes": 0}
    state["current"] = session
    save(state, state_dir)
    return status(now=now, state=state, check_host=False)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh allocator_agent", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    shown = verbs.add_parser("status", help="who covers: covering · starting · overdue · stopped (exit 0·3·4·5)")
    shown.add_argument("--json", action="store_true")
    shown.add_argument("--no-host", action="store_true", help="skip the Claude host's liveness check")
    beats = verbs.add_parser("beat", help="register one completed wake")
    beats.add_argument("--session", required=True)
    beats.add_argument("--page", required=True)
    beats.add_argument("--next", required=True, help="time to the next wake: 50m, 15m, 1h")
    starts = verbs.add_parser("start", help="launch the next allocator on its session page")
    starts.add_argument("--page", required=True, help="the new session page (its note holds the launch prompt)")
    starts.add_argument("--successor-of", help="the covering allocator handing over")
    starts.add_argument("--title", help="default Allocator-NNN, the next number")
    starts.add_argument("--agent", default=AGENT)
    stops = verbs.add_parser("stop", help="record a stand-down (never ends a process)")
    stops.add_argument("--session", required=True)
    args = parser.parse_args(argv)
    try:
        if args.verb == "status":
            report = status(check_host=not args.no_host)
            print(json.dumps({**report, "last_wake_at": iso(report["last_wake_at"]),
                              "next_wake_at": iso(report["next_wake_at"])}, indent=1)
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
