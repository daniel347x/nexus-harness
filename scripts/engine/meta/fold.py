"""A program's shape (spec [ap:VXED27] §8): ``shape = fold(events)``, one pure ``step(shape, fact)`` over the
program's observations and decisions: its lines and their legs, its Conductors' tenures, its support sessions and its
markers, each with its interval. Order-insensitive: the facts are folded in event-time order whatever order they
arrive in. ``SHAPE_VERSION`` versions the JSON schema; ``render.svg`` and ``render.mermaid`` draw it.

Its facts are the shape's own words (the host redesign's sample, ``scripts/fixtures/meta/``, is written in them):
``program.opened · program.promoted · decision.recorded · conductor.seated · leg.dispatched · leg.started ·
leg.landed · support.started · support.ended``. A journal event (spec §7) is translated into them by ``facts_of``:
``leg.changed`` into a leg's dispatch, start or landing; ``seat.started`` into a leg's session when its socket is a
leg (its stamped ``line``, when the start stamped one, moves the leg to that line's lane: §4, the stamp before the
socket's title), else a support session; ``seat.ended`` (gone or done) into a support session's end;
``conductor.seated`` as it is. Every other kind shapes nothing: ``pause.changed`` (U03, [ap:2UPBBM] §5.2) is named in
``UNSHAPED``, a kind the shape does not draw yet (MA's shape view takes paused intervals up later), so ``facts_of``
gives it no fact and ``step`` handed one leaves the shape as it was.

``shape_of`` (U04, [ap:06TT8A] §6.11) folds a program's journal for its times, then takes each leg's status from the
same leg rows the program view reads, so the shape never shows a leg open that the view knows landed; a row the
journal lacks is listed in ``unplaced``, never drawn, and ``journal`` names how far back the store's journal reaches.
"""
from __future__ import annotations

import json

SHAPE_VERSION = 1
FACTS = ("program.opened", "program.promoted", "decision.recorded", "conductor.seated", "leg.dispatched",
         "leg.started", "leg.landed", "support.started", "support.ended")
LANDED = ("done", "continues", "partial", "failed", "superseded")
UNSHAPED = ("pause.changed",)    # journal kinds the shape tolerates and does not draw (U03 §4: paused intervals: MA)


def empty() -> dict:
    return {"program": None, "name": None, "kind": None, "promoted": None, "tenures": [], "lanes": [], "support": [],
            "markers": [], "as_of": None}


def facts_of(event: dict) -> list[dict]:
    """One diary line or journal event as the shape's facts (``t``, ``k`` and its fields); [] when it shapes nothing."""
    if "k" in event:                                   # a diary line or a fact (its kind is ``k``, its time ``t``)
        k, t = event["k"], event.get("t")
        if k in FACTS and (k != "conductor.seated" or "n" in event):
            return [dict(event)]
    else:                                              # a journal event as the store reads it back
        k, t = event.get("kind"), event.get("at")
    if k in UNSHAPED:                                  # tolerated, not drawn (a pause: U03)
        return []
    if k == "conductor.seated":
        return [{"t": t, "k": k, "n": event.get("number"), "sid": event.get("session"), "model": event.get("model")}]
    if k == "leg.changed":
        status, socket = event.get("status"), _short(event.get("subject") or event.get("socket"))
        if status == "dispatched":
            return [{"t": t, "k": "leg.dispatched", "socket": socket, "line": event.get("line") or "(no line)",
                     "leg": event.get("leg"), "agent": event.get("agent")}]
        if status == "running" and event.get("session"):
            return [{"t": t, "k": "leg.started", "socket": socket, "sid": event["session"], "role": event.get("role"),
                     "model": event.get("model"), "resumed": False, "by": event.get("by")}]
        if status in LANDED:
            return [{"t": t, "k": "leg.landed", "socket": socket, "status": status}]
        return []
    if k == "seat.started":
        started = {"t": t, "k": "leg.started", "socket": _short(event.get("subject")), "sid": event.get("session"),
                   "role": event.get("role"), "model": event.get("model"), "resumed": False,
                   "by": event.get("by"), "parent": event.get("parent")}
        if event.get("line"):              # the line its start stamped (§4: the stamp first, else the socket's title)
            started["line"] = event["line"]
        return [started]
    if k == "seat.ended" and event.get("phase") in ("gone", "done"):
        return [{"t": t, "k": "support.ended", "sid": event.get("session")}]
    return []


# @beacon[
#   id=engine-meta@fold,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A program's shape (spec VXED27 §8): every event translated into the shape's facts (facts_of: leg.changed, seat.started, seat.ended, conductor.seated, or the sample's own words), sorted by event time so arrival order never matters, folded by the one pure step into lanes of legs (a leg's lane is the line its session's start stamped, carried on seat.started, else its socket's title: §4), tenures, support and markers, with shape_version 1; as_of is the read's time, unplaced what a record-derived source could not place.,
# ]
def fold(events, *, as_of: float | None = None, unplaced=None) -> dict:
    """The shape of a program from its events (diary lines, journal events or the sample's facts), in any order."""
    facts = [f for e in events for f in facts_of(e)]
    facts.sort(key=lambda f: (f.get("t") or 0, f["k"], json.dumps(f, sort_keys=True, default=str)))
    shape = empty()
    for f in facts:
        step(shape, f)
    if as_of is not None:
        shape["as_of"] = as_of
    shape["unplaced"] = list(unplaced or [])
    shape["shape_version"] = SHAPE_VERSION
    return public(shape)


def step(shape: dict, f: dict) -> dict:
    """One fact folded into the shape (the reducer: deterministic, no I/O; it updates and returns ``shape``). A kind
    in ``UNSHAPED`` (``pause.changed``) is accepted and leaves the shape exactly as it was, its time included."""
    k, t = f["k"], f.get("t")
    if k in UNSHAPED:
        return shape
    lanes = shape.setdefault("_lanes", {})
    legs = shape.setdefault("_legs", {})
    if k == "program.opened":
        shape.update(program=f.get("program"), name=f.get("name"), kind=f.get("kind"), t0=t)
    elif k == "program.promoted":
        shape["kind"] = "full"
        shape["promoted"] = {"at": t, "by": f.get("by"), "ref": f.get("ref")}
        shape["markers"].append({"kind": "promotion", "at": t, "title": f.get("title"), "ref": f.get("ref")})
    elif k == "conductor.seated":
        if shape["tenures"]:
            shape["tenures"][-1]["to"] = t
        shape["tenures"].append({"n": f.get("n"), "sid": f.get("sid"), "model": f.get("model"), "from": t, "to": None})
    elif k == "leg.dispatched":
        lane = lanes.get(f.get("line"))
        if lane is None:
            lane = lanes[f.get("line")] = {"name": f.get("line"), "legs": []}
            shape["lanes"].append(lane)
        leg = {"n": f.get("leg"), "socket": f.get("socket"), "agent": f.get("agent"), "dispatched": t,
               "started": None, "landed": None, "status": "dispatched", "sessions": []}
        if f.get("merge") is not None:
            leg["merge"], leg["what"] = f["merge"], f.get("what")
        lane["legs"].append(leg)
        legs[f.get("socket")] = leg
    elif k == "leg.started":
        leg = legs.get(f.get("socket"))
        if leg is None:            # a session on a socket that is no leg: a support session
            if not any(x["sid"] == f.get("sid") for x in shape["support"]):
                shape["support"].append({"sid": f.get("sid"), "role": f.get("role"), "socket": f.get("socket"),
                                         "serves": f.get("serves"), "model": f.get("model"), "from": t, "to": None})
            return shape
        if leg["started"] is None:
            leg["started"] = t
        leg["status"] = "running"
        leg["sessions"].append({"sid": f.get("sid"), "role": f.get("role"), "model": f.get("model"),
                                "resumed": f.get("resumed"), "by": f.get("by"), "from": t})
        if f.get("line"):
            _move(shape, leg, f["line"])
    elif k == "leg.landed":
        leg = legs.get(f.get("socket"))
        if leg is not None:
            leg["landed"], leg["status"] = t, f.get("status")
    elif k == "support.started":
        shape["support"].append({"sid": f.get("sid"), "role": f.get("role"), "socket": f.get("socket"),
                                 "serves": f.get("serves"), "model": f.get("model"), "from": t, "to": None})
    elif k == "support.ended":
        for x in shape["support"]:
            if x["sid"] == f.get("sid"):
                x["to"] = t
    elif k == "decision.recorded":
        shape["markers"].append({"kind": "decision", "at": t, "title": f.get("title"), "ref": f.get("ref")})
    shape["as_of"] = t
    return shape


def _move(shape: dict, leg: dict, line: str) -> None:
    """A leg onto the lane its session's stamped line names (§4: the stamp first), in dispatch order there; the lane it
    leaves goes when it is left empty. The newest stamp folded last wins, as the facts are folded in time order."""
    lanes = shape["_lanes"]
    old = next((lane for lane in shape["lanes"] if any(g is leg for g in lane["legs"])), None)
    if old is None or old["name"] == line:
        return
    old["legs"] = [g for g in old["legs"] if g is not leg]
    if not old["legs"]:
        shape["lanes"].remove(old)
        lanes.pop(old["name"], None)
    lane = lanes.get(line)
    if lane is None:
        lane = lanes[line] = {"name": line, "legs": []}
        shape["lanes"].append(lane)
    lane["legs"].append(leg)
    lane["legs"].sort(key=lambda g: g.get("dispatched") or 0)


def public(shape: dict) -> dict:
    """The shape without the fold's own lookups (what a route returns and a file holds)."""
    return {k: v for k, v in shape.items() if not k.startswith("_")}


# @beacon[
#   id=engine-meta@shape_of,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=program(p, shape=True).shape and the Library's shape.json (U04 06TT8A §6.11): the program's journal events folded for their times, then every leg's status taken from the same leg rows the program view reads (legs, default the index's rows; Meta._program_view passes its own), so a landing the journal never announced (a first sight, a rehydrated socket) reads landed; its landed time stays the journal's, else the row's landed_at, else null, and an open row leaves it null. A row with no leg in the journal is listed in unplaced (why not in the journal), never drawn, no time invented; journal names the program's first event and the store's oldest (since, store_since, legs_from rows, unplaced); coverage stays a sentence saying the same; shape_version stays 1.,
# ]
def shape_of(meta, handle: str, *, row: dict | None = None, legs: list | None = None) -> dict:
    """``program(p, shape=True).shape``: the program's journal events folded, opened by what the index holds of its
    root (its name, kind and promotion), each leg's status then taken from the leg rows (U04 [ap:06TT8A] §6.11):
    ``legs`` the rows the program view read (None: the index's, as ``export.py`` reads them; an empty list: none).
    The journal gives the times; a row the journal lacks is listed in ``unplaced``, never drawn; ``journal`` names the
    program's first event and the store's oldest, and ``coverage`` says so in words. Programs before unit 2 have no
    journal of their own: their shape is coarse, and ``coverage`` says that too."""
    from . import OPEN_LEGS, _socket_legs, index, rules
    events = meta.store.events(program=handle)
    row = row or {}
    rows = _socket_legs(meta.store, index.legs(meta.store, handle)) if legs is None else list(legs)
    first = min((e["at"] for e in events), default=None)
    opened = [{"t": first or meta.clock(), "k": "program.opened", "program": handle, "name": row.get("name"),
               "kind": "quick" if row.get("promoted") or row.get("kind") == "quick" else row.get("kind")}]
    promoted = row.get("promoted") or {}
    if promoted.get("at"):
        opened.append({"t": promoted["at"], "k": "program.promoted", "by": promoted.get("by"),
                       "ref": promoted.get("decision") or promoted.get("ref"), "title": "promote to the full procedure"})
    shape = fold(opened + events, as_of=meta.clock())
    # a leg's status from the rows the program view reads; its times stay the journal's (a landing it never announced
    # takes the row's landed_at), and a row still open has not landed
    by_core = {core: r for r in rows if isinstance(r, dict) and (core := _short(r.get("socket")))}
    drawn = set()
    for lane in shape["lanes"]:
        for leg in lane["legs"]:
            found = by_core.get(leg.get("socket"))
            if found is None:
                continue
            drawn.add(leg["socket"])
            if found.get("status") is not None:
                leg["status"] = found["status"]
            if leg["status"] in OPEN_LEGS:
                leg["landed"] = None
            elif leg.get("landed") is None:
                leg["landed"] = found.get("landed_at")
    only = [{"socket": core, "line": r.get("line"), "leg": r.get("leg"), "status": r.get("status"),
             "dispatched": r.get("dispatched_at"), "why": "not in the journal"}
            for core, r in by_core.items() if core not in drawn]
    shape["unplaced"] = list(shape.get("unplaced") or []) + only
    oldest = meta.store.read("SELECT MIN(at) AS at FROM engine_events")
    shape["journal"] = {"since": first, "store_since": oldest[0]["at"] if oldest else None, "legs_from": "rows",
                        "unplaced": len(only)}
    rows_said = (f"leg statuses from Program Core's leg rows; {len(only)} leg(s) known only from the rows are listed, "
                 "not drawn")
    shape["coverage"] = (f"the store's journal since {rules._utc_text(first)} (it keeps 30 days); {rows_said}" if events
                         else "no journal events for this program (before unit 2, or nothing seen since): its root "
                              f"only; {rows_said}")
    return shape


def _short(value) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(value or ""))
    return m.group(1).upper() if m else (str(value) if value else None)
