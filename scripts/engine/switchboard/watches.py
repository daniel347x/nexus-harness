"""The Switchboard's first step (spec [ap:D0GOY0] §15; ruling [ap:1188XR]): the Manager on duty's watches, kept by
the keeper. A watch rings only on a change of state.

What a caller learns:

- ``Switchboard(store, seats).step(now, world=)``: the keeper's pass, step 2. Each live watch's target is looked at
  (one host ``state`` read with its newest input's receipt, or OpenCode's ``wait_phase`` and its newest user message:
  the reads ``seat_phase`` and ``wait_phase`` already make). A new input is journalled as ``steer.arrived`` with its
  cause (``cause``, §15.2); a turn end is compared with the facts the watch last held, and rings the Manager on duty
  only when they changed, on a stall after Dan's or a Manager's word, or in doubt (§15.3).
- The rows (``sb_watches``, owner ``manager``): ``register`` (every Conductor start, whether or not the inbox covers),
  ``close``, ``find``, ``live``, ``update``; a fork doorbell's claim on a row (``set_claim``, ``drop_claim``,
  ``lapse_claims``).
- ``cause(stamp)``: a send stamp → relay · ask · dan · manager · resume · notice · peer · unknown.
- ``migrate_plan`` / ``migrate_apply``: the inbox's state-file watches into ``sb_watches`` (§19.1).

What it hides: the look cadence, turn-end detection (the newest input and the turn's phase, a background wait included),
the handover grace (a self-resumed Conductor is followed, never rung), the facts comparison, which event a turn end is
and the journal's events. Each event's class is the delivery table's (Seats' ``policy``, §17): ``log only`` is
journalled and never rung; anything else is rung with its class. The ring's delivery is the inbox's
(``oc_inbox_agent.ring``: at once, an urgent item the keeper sends on its next pass; batch, the role's queue), reached
through the injectable world as the batch reaches the inbox's relay. It writes only ``sb_*`` (and the journal through
the store) and imports the Store and Seats.
"""
from __future__ import annotations

import json
import time

from ..meta.rules import (CAUSES, MANAGER_SENDERS, NOTICE_SENDERS, PEER_SENDERS, RESUME_KINDS,  # noqa: F401
                          cause)   # the wake cause is a reading rule: Meta's (spec VXED27 §6), re-exported
from ..seats.policy import LOG_ONLY as LOG_ONLY_CLASS   # the delivery table's class: journalled, never rung
from ..store import Store

SCHEMA_NAME = "sb.watches"
SCHEMA = (
    ("CREATE TABLE sb_watches(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, program TEXT, target TEXT, "
     "socket TEXT, owner TEXT NOT NULL, grp TEXT, opened_by TEXT, opened_at REAL NOT NULL, state TEXT NOT NULL, "
     "closed_at REAL, facts TEXT, mark TEXT, body TEXT NOT NULL)",
     "CREATE UNIQUE INDEX sb_watches_live ON sb_watches(key) WHERE state <> 'closed'",
     "CREATE INDEX sb_watches_state ON sb_watches(state, opened_at)"),
    # 2 · unit 2 (spec [ap:VXED27] §11): the standing rule a watch serves, and its mode (deliver · mirror: stage 1
    # records what the Switchboard would have done and wakes nobody); unit 1's rows stay owner manager, mode deliver
    ("ALTER TABLE sb_watches ADD COLUMN rule TEXT",
     "ALTER TABLE sb_watches ADD COLUMN mode TEXT NOT NULL DEFAULT 'deliver'",
     "CREATE INDEX sb_watches_owner ON sb_watches(owner, state)"),
)
MANAGER = "manager"                  # the owner of unit 1's watches: the Manager on duty, resolved when one rings
LIVE = ("open", "rang")              # waiting for its target's next turn end · its last turn end rang (a stop is out)
_COLUMNS = ("program", "target", "socket", "owner", "grp", "opened_by", "opened_at", "state", "closed_at")
LOOK_OPEN, LOOK_RESTING, LOOK_LATER = 15.0, 60.0, 600.0   # seconds between looks (open · rang · rang over an hour ago)
RESOLVE_EVERY = 300.0                # a program watch with no Conductor yet looks for one this often
HANDOVER_GRACE = 30.0                # a Conductor's turn end is classified this long after it is first seen (a resume)
KEEP_DAYS = 7                        # a watch quiet this long closes; a closed one leaves the store after as long

# §15.2: the wake cause, from the send stamp (oc_stamp.SEND_KEYS · KINDS · SENDER_KINDS), read on real stamps of both
# backends. A cause in LOG_ONLY never rings a turn end whose facts did not change; one in STALL rings it once when no
# background wait runs; ``unknown`` (no stamp, an unreadable one, one no row reads) takes the ringing branch.
LOG_ONLY = ("relay", "ask", "resume", "notice", "peer")
STALL = ("dan", "manager", "unknown")
STEERS = ("dan", "manager")          # a steer: after one, a program that had already finished only rests (§17, S-D)
SAID = {"relay": "the inbox's relay of the primary's answer", "ask": "a question (oc.sh ask)",
        "dan": "Dan's ruling", "manager": "a Manager's steer", "resume": "a launch or resume",
        "notice": "a notice", "peer": "a message from its program", "unknown": "an input of unknown cause"}


# ---------------------------------------------------------------------------------------------- the rows

def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def _load(text):
    return json.loads(text) if text else None


def view(row) -> dict:
    """One row in the shape the inbox's verbs and the fork doorbell read (its body's fields spread in)."""
    body = _load(row["body"]) or {}
    extra = {k: row[k] for k in ("mode", "rule") if k in row.keys()}
    return {**body, "id": row["id"], "key": row["key"], **{k: row[k] for k in _COLUMNS}, "group": row["grp"],
            "by": row["opened_by"], "added_at": row["opened_at"], "facts": _load(row["facts"]),
            "mark": _load(row["mark"]) or {}, "mode": extra.get("mode") or "deliver", "rule": extra.get("rule")}


def live(store: Store) -> list[dict]:
    """The live watches (open or rang), oldest first."""
    ensure(store)
    return [view(r) for r in store.read("SELECT * FROM sb_watches WHERE state IN ('open','rang') ORDER BY opened_at, id")]


def find(store: Store, handle, *, live_only: bool = True) -> dict | None:
    """A watch by its key, its target session or its program (a root handle or core); the live one first."""
    ensure(store)
    h = str(handle or "").strip().strip("`'\"")
    if not h:
        return None
    core = _core(h)
    rows = [view(r) for r in store.read("SELECT * FROM sb_watches ORDER BY (state = 'closed'), opened_at DESC, id DESC")]
    if live_only:
        rows = [w for w in rows if w["state"] in LIVE]
    return (next((w for w in rows if w["key"] == h), None) or next((w for w in rows if w["target"] == h), None)
            or next((w for w in rows if core and _core(w.get("program")) == core), None))


def _write(tx, watch: dict, **fields) -> dict:
    """Set columns and body fields of one row (by id) inside an open sb transaction → the updated view."""
    merged = {**watch, **fields}
    body = {k: v for k, v in merged.items() if k not in _COLUMNS + ("id", "key", "group", "by", "added_at", "facts",
                                                                     "mark", "grp", "opened_by")}
    tx.execute("UPDATE sb_watches SET program=?, target=?, socket=?, owner=?, grp=?, opened_by=?, opened_at=?, state=?, "
               "closed_at=?, facts=?, mark=?, body=? WHERE id=?",
               (merged.get("program"), merged.get("target"), merged.get("socket"), merged.get("owner") or MANAGER,
                merged.get("group"), merged.get("by"), float(merged.get("opened_at") or merged.get("added_at") or 0),
                merged.get("state") or "open", merged.get("closed_at"), _dump(merged.get("facts")),
                _dump(merged.get("mark") or {}), _dump(body), merged["id"]))
    return view(tx.execute("SELECT * FROM sb_watches WHERE id=?", (merged["id"],)).fetchone())


def update(store: Store, watch_id: int, **fields) -> dict | None:
    """Set some of one watch's fields (columns or body) → the updated watch, or None when it is gone."""
    ensure(store)
    with store.write("sb") as tx:
        row = tx.execute("SELECT * FROM sb_watches WHERE id=?", (watch_id,)).fetchone()
        return _write(tx, view(row), **fields) if row else None


# @beacon[
#   id=engine-sb@register,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Registers one watch (§15.1), owner the address manager, resolved when it rings: every Conductor start registers its program's watch whether or not the inbox covers. One live row per key (a Conductor's program, else the session): an open one on the same target is reused, a rang one opens again on the new run (its last facts kept, so the same Result never rings twice), a program's watch follows a new Conductor id. → (watch, already, reopened).,
# ]
def register(store: Store, *, key: str, target: str | None, program: str | None, socket: str | None = None,
             conductor: bool = False, by: str | None = None, owner: str = MANAGER,
             now: float | None = None) -> tuple[dict, bool, bool]:
    ensure(store)
    now = time.time() if now is None else now
    with store.write("sb") as tx:
        rows = [view(r) for r in tx.execute("SELECT * FROM sb_watches WHERE state IN ('open','rang') AND owner=?",
                                            (MANAGER,)).fetchall()]
        same = next((w for w in rows if w["key"] == key or (target and w["target"] == target)
                     or (conductor and w.get("conductor") and program and _core(w["program"]) == _core(program))), None)
        if same is not None:
            if same["state"] == "open" and (not target or same["target"] == target):
                return (_write(tx, same, socket=socket or same.get("socket")) if socket else same), True, False
            moved = bool(target and target != same["target"])
            mark = {} if moved else same.get("mark") or {}
            entry = _write(tx, same, target=target or same["target"], program=program or same["program"],
                           socket=socket or (None if moved else same.get("socket")),
                           conductor=conductor or bool(same.get("conductor")), by=by or same.get("by"), state="open",
                           mark=mark, reopened_at=now)
            return entry, False, True
        cursor = tx.execute("INSERT INTO sb_watches(key, program, target, socket, owner, opened_by, opened_at, state, "
                            "body) VALUES (?,?,?,?,?,?,?,?,?)",
                            (key, program, target, socket, owner, by, now, "open",
                             _dump({"conductor": bool(conductor), "rings": 0})))
        return view(tx.execute("SELECT * FROM sb_watches WHERE id=?", (cursor.lastrowid,)).fetchone()), False, False


# @beacon[
#   id=engine-sb@open_row,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One watch of an owner other than the Manager on duty (spec VXED27 §10, §18): a waiter's row (oc_seat's waits open one, mode mirror, and close it when they return) or the Switchboard's watch verb; one live row per owner and target, reused when it is already open. → the row.,
# ]
def open_row(store: Store, *, target: str, program: str | None, owner: str, mode: str = "mirror",
             group: str | None = None, by: str | None = None, now: float | None = None) -> dict:
    if mode not in ("deliver", "mirror"):
        raise ValueError(f"a watch's mode is deliver or mirror, not {mode!r}")
    ensure(store)
    now = time.time() if now is None else now
    key = f"{owner}>{target}"
    with store.write("sb") as tx:
        found = tx.execute("SELECT * FROM sb_watches WHERE key=? AND state <> 'closed'", (key,)).fetchone()
        if found is not None:
            return view(found)
        rid = tx.execute("INSERT INTO sb_watches(key, program, target, owner, grp, opened_by, opened_at, state, body, "
                         "mode) VALUES (?,?,?,?,?,?,?,?,?,?)", (key, program, target, owner, group, by, now, "open",
                                                                _dump({}), mode)).lastrowid
        return view(tx.execute("SELECT * FROM sb_watches WHERE id=?", (rid,)).fetchone())


def close_row(store: Store, watch_id: int, *, now: float | None = None) -> dict | None:
    """Close one row by id (a waiter returned); nothing looks at it any more."""
    return update(store, watch_id, state="closed", closed_at=time.time() if now is None else now)


def close(store: Store, handle, *, now: float | None = None) -> dict:
    """Closes one live watch (by key, target or program): nothing looks at it any more → the closed watch."""
    w = find(store, handle)
    if w is None:
        raise ValueError(f"no watch {handle} (`oc.sh inbox_agent watches` lists them)")
    return update(store, w["id"], state="closed", closed_at=time.time() if now is None else now)


def set_claim(store: Store, handle, claim: dict, *, program: str | None = None) -> tuple[dict | None, dict | None]:
    """A fork doorbell's claim on a live watch's next stop (a newer claim replaces an older one) → (watch, previous)."""
    ensure(store)
    with store.write("sb") as tx:
        rows = [view(r) for r in tx.execute("SELECT * FROM sb_watches WHERE state IN ('open','rang')").fetchall()]
        h, core = str(handle or "").strip(), _core(program)
        w = (next((w for w in rows if w["key"] == h or w["target"] == h), None)
             or next((w for w in rows if core and _core(w["program"]) == core), None))
        if w is None:
            return None, None
        previous = w.get("claim")
        body = {k: v for k, v in w.items() if k != "claim_lapsed"}
        return _write(tx, body, claim=claim), previous


def drop_claim(store: Store, key: str, pid: int) -> bool:
    """Drops this process's claim from the live watch ``key`` → whether it held one."""
    w = find(store, key)
    if w is None or (w.get("claim") or {}).get("pid") != pid:
        return False
    update(store, w["id"], claim=None)
    return True


def lapse_claims(store: Store, alive) -> list[str]:
    """Claims whose doorbell is gone (``alive(claim) is False``) become ``claim_lapsed`` → the watches' keys."""
    out = []
    for w in live(store):
        if w.get("claim") and alive(w["claim"]) is False:
            update(store, w["id"], claim=None, claim_lapsed=w["claim"])
            out.append(w["key"])
    return out


# ---------------------------------------------------------------------------------------------- the facts

def snapshot(facts: dict) -> dict:
    """The facts a ring is decided on (§15.3): the socket's newest heading, the Result handle, a HALT, a PARTIAL, a
    question, the card's state and Owed (and whether any of them could not be read)."""
    card = facts.get("card") or {}
    return {"kind": facts.get("kind"), "state": facts.get("state"), "result": facts.get("result"),
            "landed": facts.get("landed"), "heading": facts.get("heading"), "question": facts.get("question"),
            "card_state": card.get("state"), "card_at": card.get("at"), "owed": sorted(card.get("owed") or []),
            "unreadable": bool(facts.get("why"))}


def _halted(s: dict) -> bool:
    return s.get("state") == "halted" or s.get("card_state") == "halted"


def _finished(s: dict) -> bool:
    return (s.get("kind") == "quick" and s.get("state") == "done" and s.get("landed") in ("Result", None)) \
        or s.get("card_state") == "done" or (s.get("kind") is None and s.get("landed") == "Result")


def derived(s: dict) -> str | None:
    """What a facts snapshot shows: halt · partial · finished · None."""
    return "halt" if _halted(s) else "partial" if s.get("landed") == "PARTIAL" else "finished" if _finished(s) else None


# @beacon[
#   id=engine-sb@changes,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=What changed between the facts a watch last held and now (§15.3): halt (a HALT, or its question changed), partial, result (a new Result, or a Result whose heading, handle or card changed), question, owed (an Owed entry not there before; an Owed that only shrank, as a relay's answer leaves it, is no news), unreadable (doubt rings). A watch migrated from the bell holds only its old ring's kind: the same state now is no change.,
# ]
def changes(base: dict | None, now: dict) -> list[str]:
    """→ the changes that ring, in order (empty: nothing the facts hold changed)."""
    if now.get("unreadable"):
        return ["unreadable"]
    if base and base.get("migrated"):
        if derived(now) == base.get("kind") or (derived(now) is None and base.get("kind") in ("stuck", "stopped")):
            return []
        base = None
    found = []
    if _halted(now) and (base is None or not _halted(base) or now["question"] != base.get("question")
                         or now["card_at"] != base.get("card_at")):
        found.append("halt")
    if now.get("landed") == "PARTIAL" and (base is None or (now["landed"], now["heading"], now["result"])
                                           != (base.get("landed"), base.get("heading"), base.get("result"))):
        found.append("partial")
    key = ("result", "landed", "heading", "card_state", "card_at")
    if _finished(now) and (base is None or tuple(now.get(k) for k in key) != tuple(base.get(k) for k in key)):
        found.append("result")
    if now.get("question") and "halt" not in found and (base is None or now["question"] != base.get("question")):
        found.append("question")
    if set(now.get("owed") or []) - set((base or {}).get("owed") or []):
        found.append("owed")
    return found


EVENT_OF = {"halt": "seat.halted", "partial": "seat.halted", "question": "seat.halted", "result": "socket.landed",
            "owed": "socket.landed", "gone": "seat.gone", "unreadable": "seat.stalled", "attention": "seat.stalled",
            "stalled": "seat.stalled"}


# ---------------------------------------------------------------------------------------------- the step

# @beacon[
#   id=engine-sb@Switchboard,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The Switchboard's step in the keeper's pass (§15, §21): every live watch is looked at (open every 15 s; a rang one every minute, every ten after an hour); a new input is journalled steer.arrived with its cause; a turn end (done, attention, gone, or idle with a background wait) is decided once, after the handover grace for a Conductor (a self-resumed Conductor is followed, never rung), as one event: changed facts (socket.landed, seat.halted, seat.gone), attention or doubt, a stall after Dan's or a Manager's word with no background wait (seat.stalled), else seat.rested or seat.waiting; a program whose facts already hold its finish only rests after a steer. The delivery table classes each event (Seats' policy): log only is journalled, never rung; anything else rings the Manager on duty with its class through the world's ring (oc_inbox_agent.ring). Unreadable phase decides nothing.,
# ]
class Watches:
    """The Manager on duty's watches on one store. ``world`` (tests) replaces the readers and the ring: ``look(target)
    → {phase, input, stamp, stamp_read, reasons, why}``, ``facts(watch) → program/socket facts``, ``conductor_of(program)
    → session | None``, ``classify(event, watch) → the delivery table's Verdict`` (default: Seats' policy on this
    store), ``ring(watch, ring, now=) → {n, to, summary}``, ``settle(now=) → {settled, returned, lapsed}`` (the fork
    doorbells' claims on these rows, oc_inbox_agent.settle_claims)."""

    def __init__(self, store: Store, seats=None, meta=None):
        self.store = store
        self.seats = seats
        self.meta = meta
        self.next_look: dict[int, float] = {}

    def step(self, now: float | None = None, *, world: dict | None = None) -> dict:
        """One look at the watches → {"did": [...], "errors": [...]}; one watch's failure never stops another's."""
        now = time.time() if now is None else now
        world = {**_WORLD, "classify": self._delivery, **(world or {})}
        report: dict = {"did": [], "errors": []}
        for w in live(self.store):
            if w.get("owner") != MANAGER or now < self.next_look.get(w["id"], 0):
                continue
            try:
                said = self._one(w, now, world)
            except Exception as error:  # noqa: BLE001 — looked at again next pass
                report["errors"].append(f"{w['key']}: {type(error).__name__}: {' '.join(str(error).split())[:240]}")
                self.next_look[w["id"]] = now + LOOK_OPEN
                continue
            if said:
                report["did"].append(said)
        try:   # the fork doorbells' claims on these rows: lapsed, delivered or returned to the batch (oc_inbox_agent)
            moved = world["settle"](now=now) or {}
        except Exception as error:  # noqa: BLE001 — nothing settled or returned on an error; the next pass retries
            report["errors"].append(f"claims: {type(error).__name__}: {' '.join(str(error).split())[:240]}")
            moved = {}
        for what in ("settled", "returned", "lapsed"):
            if moved.get(what):
                report["did"].append(f"claimed stops {what}: " + ", ".join(f"📥{n}" for n in moved[what]))
        return report

    def housekeeping(self, now: float | None = None) -> str:
        """Watches quiet for KEEP_DAYS close; closed ones older than that leave the store."""
        now = time.time() if now is None else now
        old = now - KEEP_DAYS * 86400
        closed = 0
        for w in live(self.store):
            if w.get("owner") != MANAGER and w.get("mode") == "mirror":
                last = float(w.get("opened_at") or 0)   # a waiter's row its waiter never closed (a killed wait)
                if last < now - 86400:
                    update(self.store, w["id"], state="closed", closed_at=now)
                    closed += 1
                continue
            last = max(float(w.get("opened_at") or 0), float(w.get("rang_at") or 0),
                       float((w.get("mark") or {}).get("at") or 0))
            if last < old:
                update(self.store, w["id"], state="closed", closed_at=now)
                closed += 1
        with self.store.write("sb") as tx:
            gone = tx.execute("DELETE FROM sb_watches WHERE state='closed' AND closed_at < ?", (old,)).rowcount
        return f"watches: {closed} quiet closed, {gone} closed pruned" if closed or gone else ""

    # ------------------------------------------------------------------ one watch

    def _one(self, w: dict, now: float, world: dict) -> str | None:
        if not w.get("target"):
            self.next_look[w["id"]] = now + RESOLVE_EVERY
            if w.get("program"):
                found = world["conductor_of"](w["program"])
                if found:
                    update(self.store, w["id"], target=found, mark={})
                    return f"{w['program']}: its Conductor is {found}"
            return None
        look = world["look"](w["target"])
        rang_ago = now - float(w.get("rang_at") or 0)
        self.next_look[w["id"]] = now + (LOOK_OPEN if w["state"] == "open" else LOOK_RESTING if rang_ago < 3600
                                         else LOOK_LATER)
        phase = look.get("phase")
        if phase in (None, "unknown"):
            return None                                   # nothing is decided from an unreadable source
        mark = dict(w.get("mark") or {})
        said = []
        new_input = look.get("input") and look.get("input") != mark.get("input")
        if new_input:
            why = cause(look.get("stamp")) if look.get("stamp_read", True) else "unknown"
            first = "input" not in mark
            mark.update(input=look["input"], cause=why, at=now)
            mark.pop("hang_rang", None)
            if first and w.get("migrated") and w["state"] == "rang":   # carried from the bell: that stop already rang
                mark["classified"] = [look["input"], _turn(phase)]
            elif not first:
                self._event("steer.arrived", w, now, cause=why, input=look["input"], **_who(look.get("stamp")))
                said.append(f"{w['program'] or w['target']}: new input ({why})")
            if w["state"] == "rang":
                w = update(self.store, w["id"], state="open", mark=mark)
        turn = _turn(phase)
        if turn is None or mark.get("classified") == [look.get("input"), turn]:
            if mark != (w.get("mark") or {}):
                update(self.store, w["id"], mark=mark)
            return "; ".join(said) or None
        if w.get("conductor") and w.get("program") and turn in ("ended", "gone"):
            seen = mark.get("ended_seen")
            if seen != [look.get("input"), turn]:
                mark["ended_seen"], mark["ended_at"] = [look.get("input"), turn], now
                update(self.store, w["id"], mark=mark)
                self.next_look[w["id"]] = now + HANDOVER_GRACE
                return "; ".join(said) or None
            if now - float(mark.get("ended_at") or now) < HANDOVER_GRACE:
                return "; ".join(said) or None
            successor = _quiet(world["conductor_of"], w["program"])
            if successor and successor != w["target"]:
                handovers = list(w.get("handovers") or []) + [[w["target"], successor, now]]
                update(self.store, w["id"], target=successor, mark={}, handovers=handovers, state="open")
                return f"{w['program']}: followed its Conductor {w['target']} → {successor}"
        said.append(self._classify(w, look, mark, turn, now, world))
        return "; ".join(s for s in said if s) or None

    def _classify(self, w: dict, look: dict, mark: dict, turn: str, now: float, world: dict) -> str:
        """One turn end, decided once (§15.3), as one event; its class the delivery table's (§17)."""
        facts = world["facts"](w)
        snap = snapshot(facts)
        found = changes(w.get("facts"), snap)
        why = mark.get("cause") or "unknown"
        mark["classified"] = [look.get("input"), turn]
        mark.pop("hang_rang", None)
        ring, said = None, None
        if turn == "gone" and _finished(snap) and "unreadable" not in found:
            event, said = "seat.rested", "its session is gone after its Result"
        elif turn == "gone":
            event, ring = "seat.gone", "gone"
        elif found:
            event, ring = EVENT_OF[found[0]], found[0]
        elif look.get("phase") == "attention":
            event, ring = "seat.stalled", "attention"
        elif turn == "waiting":
            event, said = "seat.waiting", "; ".join(look.get("reasons") or []) or "idle, waiting on its own background work"
        elif why in LOG_ONLY:
            event, said = "seat.rested", f"rested after {SAID[why]}"
        elif why in STEERS and _finished(snap):   # a Conductor resting after it answered a steer: nothing is owed
            event, said = "seat.rested", f"rested after {SAID[why]}; its program had already finished"
        else:
            event, ring = "seat.stalled", "stalled"
        verdict = world["classify"](event, w)
        closing = "closed" if turn == "gone" else None
        if verdict.cls == LOG_ONLY_CLASS:
            return self._log(w, event, snap, mark, now, why, said or f"{ring} after {SAID[why]}", state=closing,
                             delivery=verdict.why)
        ring = ring or "stalled"   # a resting turn end the table still sends reads as a stop with no next step
        got = world["ring"](w, {"kind": ring, "event": event, "class": verdict.cls, "why_class": verdict.why,
                                "changes": found, "cause": why, "facts": facts, "reasons": look.get("reasons") or [],
                                "phase": look.get("phase")}, now=now) or {}
        kept = snap if not snap.get("unreadable") else w.get("facts")   # doubt never replaces what was known
        w = update(self.store, w["id"], state=closing or "rang", rang_at=now,
                   rings=int(w.get("rings") or 0) + 1, kind=ring, last_item=got.get("n"), facts=kept, mark=mark)
        self._event(event, w, now, cause=why, changes=found, to=got.get("to"), item=got.get("n"),
                    summary=got.get("summary"), delivery=verdict.cls)
        return f"{w['program'] or w['target']}: rang ({ring}, {SAID[why]}, {verdict.cls}) → {got.get('to') or '?'}"

    # @beacon[
    #   id=engine-sb@ring_hang,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The hang signal's ring (spec VXED27 §20): a watched target busy with no activity past the measured threshold is journalled seat.stalled with cause hang, once per stall (the mark's hang_rang, cleared by its next input or turn end), classed by the delivery table (batch: a heuristic never goes at once) and rung to the Manager on duty as needing attention, naming the reason; it never acts.,
    # ]
    def ring_hang(self, w: dict, found: dict, now: float, world: dict | None = None) -> str:
        world = {**_WORLD, "classify": self._delivery, **(world or {})}
        verdict = world["classify"]("seat.stalled", w)
        mark = {**(w.get("mark") or {}), "hang_rang": now}
        why = found.get("why") or "busy with no activity"
        if verdict.cls == LOG_ONLY_CLASS:
            update(self.store, w["id"], mark=mark)
            self._event("seat.stalled", w, now, cause="hang", said=why, delivery=LOG_ONLY_CLASS)
            return f"{w['program'] or w['target']}: hang ({why}): logged, not rung"
        got = world["ring"](w, {"kind": "attention", "event": "seat.stalled", "class": verdict.cls,
                                "why_class": verdict.why, "changes": [], "cause": "hang", "facts": w.get("facts") or {},
                                "reasons": [f"perhaps hung: {why}"], "phase": "running"}, now=now) or {}
        update(self.store, w["id"], mark=mark, rang_at=now, rings=int(w.get("rings") or 0) + 1, last_item=got.get("n"))
        self._event("seat.stalled", w, now, cause="hang", said=why, minutes=found.get("minutes"), to=got.get("to"),
                    item=got.get("n"), delivery=verdict.cls)
        return f"{w['program'] or w['target']}: hang rung ({why}, {verdict.cls}) → {got.get('to') or '?'}"

    def _log(self, w, kind, snap, mark, now, why, said, *, state=None, delivery=None) -> str:
        fields = {"facts": snap if not snap.get("unreadable") else w.get("facts"), "mark": mark}
        if state:
            fields.update(state=state, closed_at=now)
        w = update(self.store, w["id"], **fields)
        self._event(kind, w, now, cause=why, said=said, **({"delivery": LOG_ONLY_CLASS} if delivery else {}))
        return f"{w['program'] or w['target']}: {kind} ({said}): logged, not rung"

    def _delivery(self, event: str, w: dict):
        """The delivery table's verdict for one event of this watch's program (Seats' policy, on this store)."""
        from ..seats import policy
        return policy.classify(event, program=w.get("program"), store=self.store)

    def _event(self, kind: str, w: dict, now: float, **fields) -> None:
        self.store.event("sb", kind, at=now, program=w.get("program"), session=w.get("target"), subject=w["key"],
                         watch=w["id"], **fields)


def _turn(phase: str | None) -> str | None:
    """A look's phase as a turn end: ``ended`` (done or attention), ``waiting`` (idle on a background wait), ``gone``;
    None while it runs."""
    return {"done": "ended", "attention": "ended", "waiting": "waiting", "gone": "gone"}.get(phase or "")


def _who(stamp) -> dict:
    import oc_stamp
    read = oc_stamp.read_send_stamp(stamp) if stamp else None
    return {"stamp_kind": read.get("kind"), "sender": read.get("sender"), "sender_kind": read.get("sender_kind")} \
        if read else {}


def _quiet(read, *args):
    try:
        return read(*args)
    except Exception:  # noqa: BLE001 — an unread registry: the turn end is classified as it stands
        return None


# ---------------------------------------------------------------------------------------------- the world

def look_claude(target: str) -> dict:
    """One host ``state`` read and its newest input's receipt (its send stamp), as ``seat_phase`` reads them; a turn
    idle only on background tasks is ``waiting`` (busy_reasons' background work, with no pending input)."""
    import oc_claude
    try:
        host = oc_claude.connect(require_seats=False, wait=False)
        record = host.call("state", execution_id=target, wait=False)
    except Exception as error:  # noqa: BLE001
        if "unknown exact execution ID" in str(error):
            return {"phase": "gone", "why": "its Claude session is gone"}
        return {"phase": "unknown", "why": f"the host is unreadable ({' '.join(str(error).split())[:120]})"}
    if not isinstance(record, dict):
        return {"phase": "unknown", "why": "the host returned no session record"}
    if record.get("archived"):
        return {"phase": "gone", "why": "its Claude session is archived"}
    uuid_, receipt, read = record.get("last_input_uuid"), None, True
    if uuid_:
        try:
            receipt = host.call("receipt", execution_id=target, message_uuid=uuid_, wait=False) or None
        except Exception:  # noqa: BLE001 — its stamp unread: the cause is unknown, which rings in doubt
            read = False
    phase, reasons = oc_claude.seat_phase(record, receipt=receipt)
    phase = "running" if phase in ("starting", "recovering") else phase
    if (phase == "running" and record.get("native_session_state") == "idle" and not record.get("pending_message_uuids")
            and (record.get("background_tasks") or record.get("background_unsettled"))):
        phase = "waiting"
    return {"phase": phase, "input": f"{record.get('generation')}:{uuid_}" if uuid_ else None,
            "stamp": (receipt or {}).get("stamp"), "stamp_read": read and receipt is not None, "reasons": reasons}


def look_opencode(target: str) -> dict:
    """``wait_phase``'s one read (an idle owner of a running shell is ``waiting``, its own-shell rule) and the newest
    user message, whose ``metadata.stamp`` is the send stamp."""
    import oc_seat
    from oc_client import oc_recent_messages
    phase, _, reason = oc_seat.wait_phase(target)
    if phase in ("unknown", "gone"):
        return {"phase": phase, "why": reason}
    if phase == "running" and reason:
        phase = "waiting"
    try:
        newest = (oc_recent_messages(target, 1, type="user") or [None])[0]
    except Exception:  # noqa: BLE001
        return {"phase": phase, "input": None, "stamp": None, "stamp_read": False, "reasons": [reason] if reason else []}
    return {"phase": phase, "input": (newest or {}).get("id"), "stamp": newest, "stamp_read": newest is not None,
            "reasons": [reason] if reason else []}


def _look(target: str) -> dict:
    return look_claude(target) if str(target).startswith("cc-") else look_opencode(target)


def _facts(watch: dict) -> dict:
    import oc_inbox_agent
    return oc_inbox_agent.watch_facts(watch)


def _conductor_of(program: str):
    import oc_inbox_agent
    return oc_inbox_agent.program_conductor(program)


def _ring(watch: dict, ring: dict, *, now: float) -> dict:
    import oc_inbox_agent
    return oc_inbox_agent.ring(watch, ring, now=now)


def _settle(*, now: float) -> dict:
    import oc_inbox_agent
    return oc_inbox_agent.settle_claims(now=now)


_WORLD = {"look": _look, "facts": _facts, "conductor_of": _conductor_of, "ring": _ring, "settle": _settle}


# ---------------------------------------------------------------------------------------------- migration (§19.1)

def migrate_plan(inbox: dict) -> list[dict]:
    """The inbox's state-file watches as rows: open ones stay open; ones that rang rest (``rang``) with their facts
    as the bell kept them (the kind it rang), so the same state never rings again; closed ones are not carried."""
    rows = []
    for key, w in sorted((inbox.get("watches") or {}).items(), key=lambda kv: kv[1].get("added_at") or 0):
        if w.get("state") not in LIVE:
            continue
        body = {k: w[k] for k in ("conductor", "rings", "rang_at", "kind", "last_item", "handovers", "claim")
                if w.get(k) is not None}
        body["migrated"] = True
        rows.append({"key": w.get("key") or key, "program": w.get("program"), "target": w.get("target"),
                     "socket": w.get("socket"), "opened_by": w.get("by"),
                     "opened_at": float(w.get("added_at") or w.get("opened_at") or 0), "state": w["state"],
                     "facts": {"migrated": True, "kind": w.get("kind"), "rang_at": w.get("rang_at")}
                     if w["state"] == "rang" else None, "body": body})
    return rows


def migrate_apply(store: Store, rows: list[dict]) -> str:
    """Writes the planned rows once: a store that already holds watches is left as it is → what was written."""
    ensure(store)
    with store.write("sb") as tx:
        held = tx.execute("SELECT COUNT(*) FROM sb_watches").fetchone()[0]
        if held:
            return f"watches: the store already holds {held}: left as it is"
        tx.executemany("INSERT INTO sb_watches(key, program, target, socket, owner, opened_by, opened_at, state, facts, "
                       "mark, body) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       [(r["key"], r["program"], r["target"], r["socket"], MANAGER, r["opened_by"], r["opened_at"],
                         r["state"], _dump(r["facts"]), _dump({}), _dump(r["body"])) for r in rows])
    opened = sum(1 for r in rows if r["state"] == "open")
    return f"watches: {opened} open, {len(rows) - opened} resting (rang), owner {MANAGER}"


def _dump(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _core(handle) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None
