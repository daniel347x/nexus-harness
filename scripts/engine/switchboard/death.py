"""When a Conductor stops or hangs (spec [ap:VXED27] §20): the stop explained by the world, and the hang signal.

What a caller learns:

- ``restarts(world=None) → [{cause, at, sessions}]``: the restarts the world records (a Claude host restart, an
  account switch, an OpenCode service restart), each with when, and for a switch the sessions it closed.
- ``stop_cause(session, at, found) → str | None``: the restart that explains a stop seen at ``at`` (within
  ``RESTART_WINDOW``; a switch only for a session it closed), else None. Such a stop is named and rests: never alerted
  as a death, never rung as a stall.
- ``stalled(target, now, world=None) → {stalled, why} | None``: a target whose backend reads busy and whose newest
  activity is older than ``HANG_MINUTES``, read by the relay's own two stall readers (``oc_relay.claude_stall``,
  ``opencode_stall``: an open tool or a background wait is never a hang); None when it cannot be read (UNKNOWN decides
  nothing). Neon reads the stored card's in-progress turn and native boundary, with no host call, at the same
  threshold floored at two minutes. It only tells; it never acts.

What it hides: where each restart is recorded (the host's ``health`` start time, its guarded restarts' ``closed_idle``
lists, OpenCode's ``service.json`` process), and the cheap first read (the record's own last activity) before the full
stall reading.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import time

from ..meta.rules import backend_of

HANG_MINUTES = 15.0      # §30.1, measured over a week of Conductor turns (2026-11-24 → 12-01, 18,325 gaps, helper
                         # [ap:AWZ9JE]): the longest silence in a healthy busy turn was 857 s (a 490K-context first-token
                         # wait that recovered); every longer tool gap is bridged by tool_progress frames ~30 s apart; so
                         # 15 minutes clears the healthy week and still rings the week's one real stall (19.1 min).
HANG_EVERY = 300.0       # a target is read for a hang at most once per five minutes (§15 step 5)
RESTART_WINDOW = 120.0   # a restart this close before a stop explains it: Meta sees the stop on its first pass after
                         # the backend answers again, and a restarted host takes up to about a minute to answer


def _host_restart() -> dict | None:
    import oc_claude
    health = oc_claude.connect(require_seats=False, wait=False).call("health", wait=False) or {}
    since = (health.get("verbs") or {}).get("since")
    return {"cause": "a Claude host restart", "at": float(since), "sessions": None} if since else None


def _switches() -> list[dict]:
    from claude_headless.restart_state import read_operations
    from claude_headless.host import STATE_ROOT
    out = []
    for body in read_operations(STATE_ROOT) or []:
        transition = body.get("transition") if isinstance(body.get("transition"), dict) else body
        phases = transition.get("phases") or {}
        closed = phases.get("closed_idle") or []
        at = body.get("updated_at") or transition.get("updated_at") or body.get("created_at")
        if closed and at:
            out.append({"cause": "an account switch", "at": float(at),
                        "sessions": [str(label).split()[0] for label in closed]})
    return out


def _opencode_restart() -> dict | None:
    path = Path.home() / ".local" / "state" / "opencode" / "service.json"
    pid = json.loads(path.read_text(encoding="utf-8")).get("pid")
    if not pid:
        return None
    ticks = int(Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[19])
    boot = next(float(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime"))
    return {"cause": "an OpenCode service restart", "at": boot + ticks / os.sysconf("SC_CLK_TCK"), "sessions": None}


def restarts(world: dict | None = None) -> list[dict]:
    """Every restart the world records now; a source that cannot be read adds nothing (it explains no stop)."""
    if world and "restarts" in world:
        return list(world["restarts"]() or [])
    found = []
    for read in (_host_restart, _opencode_restart):
        try:
            got = read()
        except Exception:  # noqa: BLE001 — unread: this source explains nothing
            got = None
        if got:
            found.append(got)
    try:
        found.extend(_switches())
    except Exception:  # noqa: BLE001
        pass
    return found


# @beacon[
#   id=engine-sb@stop_cause,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A stop explained by the world (spec VXED27 §20): a Claude host restart or an OpenCode service restart up to RESTART_WINDOW before the stop, or an account switch that closed this very session, is the stop's cause, named; the watch then rests (seat.rested) instead of ringing a death or a stall. An Antigravity session's stop never rests (Neon Piece 1): a host restart that closed its native pipe left its job unfinished, so native_restart names it for an attention ring instead.,
# ]
def stop_cause(session: str, at: float, found: list[dict]) -> str | None:
    backend = backend_of(session)
    if backend == "antigravity":
        return None
    for r in sorted(found, key=lambda r: -float(r["at"])):
        gap = float(at) - float(r["at"])
        if r["cause"] == "an account switch":   # a switch names the sessions it closed: only those
            if session in (r.get("sessions") or []) and -RESTART_WINDOW <= gap <= 3 * RESTART_WINDOW:
                return r["cause"]
            continue
        if 0 <= gap <= RESTART_WINDOW and (r["cause"] == "a Claude host restart") == (backend == "claude"):
            return r["cause"]
    return None


def native_restart(session: str, at: float, found: list[dict]) -> str | None:
    """The Claude host restart up to RESTART_WINDOW before an Antigravity session's stop (its native frontend runs in
    that host): named for the stop's attention ring, never a rest (Neon Piece 1). None for any other session."""
    if backend_of(session) != "antigravity":
        return None
    for r in sorted(found, key=lambda r: -float(r["at"])):
        if r["cause"] == "a Claude host restart" and 0 <= float(at) - float(r["at"]) <= RESTART_WINDOW:
            return r["cause"]
    return None


def _cheap_activity(target: str) -> tuple[bool, float | None]:
    """(busy, newest activity) from one record read: the host's state, or OpenCode's session and active set."""
    if target.startswith("cc-"):
        import oc_claude
        record = oc_claude.connect(require_seats=False, wait=False).call("state", execution_id=target, wait=False)
        busy = bool(oc_claude.busy_reasons(record or {}))
        return busy, (record or {}).get("last_activity_at")
    from oc_client import oc_get
    session = oc_get(f"/api/session/{target}", timeout=20) or {}
    active = oc_get("/api/session/active", timeout=20) or {}
    updated = ((session.get("time") or {}).get("updated") or 0) / 1000 or None
    return target in active, updated


# @beacon[
#   id=engine-sb@stalled,
#   slice_labels=opc-engine,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=For Neon, read only the stored card's in-progress turn and native boundary_at wall time; diagnose inactivity past the existing threshold, floored at two minutes because byte-only boundaries stamp once a minute. Claude/OpenCode retain the conditional Relay probe excluding tools and waits. No Neon host call; this diagnoses a stall, never death.,
# ]
def stalled(target: str, now: float, world: dict | None = None) -> dict | None:
    if world and "stall" in world:
        return world["stall"](target, now)
    try:
        if backend_of(target) == "antigravity":
            from .checks import stored_card
            card = (world or {}).get("card", stored_card)(target) or {}
            turn = card.get("turn") or {}
            if turn.get("state") != "in_progress":
                return {"stalled": False, "why": "no turn in progress"} if turn.get("state") == "idle" else None
            last = (turn.get("boundary_at") or {}).get("at")
            if last is None:
                return None
            minutes = max(0.0, now - float(last)) / 60
            stale = minutes >= max(2.0, HANG_MINUTES)
            return {"stalled": stale, "minutes": round(minutes),
                    "why": f"no native boundary for {minutes:.0f} min while a turn is in progress" if stale else "active"}
        busy, last = _cheap_activity(target)
        if not busy or last is None or now - float(last) < HANG_MINUTES * 60:
            return {"stalled": False, "why": "not busy" if not busy else "active"}
        from oc_relay import RelayRuntime
        evidence = RelayRuntime.stall(None, target, HANG_MINUTES)
        value = getattr(evidence, "value", None)
        if not isinstance(value, dict):
            return None
        minutes = (now - float(value.get("last_activity") or last)) / 60
        return {"stalled": bool(value.get("stalled")), "minutes": round(minutes),
                "why": f"no activity for {minutes:.0f} min while busy" if value.get("stalled") else
                       "busy on an open tool or a background wait (never a hang)"}
    except Exception:  # noqa: BLE001 — unreadable: nothing is decided
        return None
