"""The typed decider and the claims reading ([ap:E7O4O0] §2.6 and §3.3, U05 [ap:DJYJQ4]): Program Core's part.

**The decider** is one typed field recorded beside the proof of every close and every forget: an actor kind, a
reference and whether the host proved the caller, never prose (§2.6; P3 [ap:Y1I5DT] §4.4). ``decider(kind, ref,
attested)`` builds it and refuses anything else; ``DECIDER_KINDS`` is the design's list with the Ledger's CF-08
addition (``session``: a Conductor or a worker that asks for a close itself) and ``keeper`` (the engine's own rule: it
releases a hold whose claim ended with a record and sends the 24-hour card; it never closes a session).

**Claims** are what the state machine contributes downward (§3.3): typed claims that a session must stay. A claim is
not a hold until the session's owner has admitted it, so every claim read here says ``admitted: False``. ``claims_of``
reads, from facts Meta already holds, the classes Program Core can see: a standing tenure (Seats' holder of a role), a
registered base (a session its start stamped ``base`` that is still a value in the seat-base map, P3 E1.4) and an armed
watch (an open Switchboard watch it owns). An open wait a session owns as native work (a background shell or task) is
the runtime's work fact, not a claim; a wait held only in a program's card JSON is not read here (§3.3: only an
admitted hold holds).

**The hold step** (P3 [ap:Y1I5DT] E1.5) is ``plan``: from the live claims, the holds each card shows and the orphan
candidates of the pass before, what to admit (tenure, then base; an armed watch never), what to release (a hold whose
claim ended with a record: decider ``keeper``) and which holds are orphaned (their claim gone with no record, on this
pass and the one before). ``Meta.admit_holds`` acts on it through the owner's verbs.

Pure: no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, field

DECIDER_KINDS = ("collector", "keeper", "watch_seat", "manager", "dan", "history", "session", "unknown")
CLAIM_CLASSES = ("tenure", "base", "watch")
ADMITTED = ("tenure", "base")    # the classes the hold step admits, in this order (FA Q6): a watch claim never is
BASE_REF = "retained base"       # a base claim's reference (one per session; the release names its map handle)


# @beacon[
#   id=engine-meta-holds@decider,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=The typed decider recorded beside a close's, a forget's or a hold release's proof (E7O4O0 §2.6, P3 §4.4; CF-08's session kind, the engine's keeper): {kind, ref, attested} with kind from DECIDER_KINDS, ref one short scalar reference (the rule and its grace, the seat's card, the session that asked, the trim plan) or None, and attested a bool, true only where the host proved the caller; anything else is refused (ValueError), so a decider is never prose.,
# ]
def decider(kind: str, ref=None, attested: bool = False) -> dict:
    """``{"kind", "ref", "attested"}``: who decided a close, a forget or a hold's release (``DECIDER_KINDS``), what
    it rests on (one reference: a rule and its grace, a seat's card, the asking session, History's trim plan; None
    when unknown), and whether the host proved the caller (``attested``, a bool the host sets: true for a session's
    own verified binding, false where it records what it was told; no caller claims it). A kind outside the list, a
    reference that is not one short scalar, or an ``attested`` that is not a bool, is refused."""
    if kind not in DECIDER_KINDS:
        raise ValueError(f"a decider's kind is one of {', '.join(DECIDER_KINDS)}, not {kind!r}")
    if ref is not None and (not isinstance(ref, (str, int, float)) or isinstance(ref, bool)
                            or (isinstance(ref, str) and (not ref.strip() or len(ref) > 200 or "\n" in ref))):
        raise ValueError("a decider's ref is one short reference (a handle, a rule, an id), never prose")
    if not isinstance(attested, bool):
        raise ValueError("a decider's attested is a bool (the host's proof of the caller), never a claimed value")
    return {"kind": kind, "ref": ref, "attested": attested}


def is_decider(value) -> bool:
    """Whether ``value`` is exactly a typed decider (``decider``'s three keys, each valid)."""
    if not isinstance(value, dict) or set(value) != {"kind", "ref", "attested"}:
        return False
    try:
        return decider(value["kind"], value["ref"], value["attested"]) == value
    except ValueError:
        return False


# @beacon[
#   id=engine-meta-holds@claims_of,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=E7O4O0 §3.3's claims as Program Core reads them for one session, from facts Meta holds: a standing tenure (the role Seats says it holds), a registered base (stamped lifetime class base and still a value in the seat-base map, P3 E1.4: leaving the map ends it) and an armed watch (open Switchboard watches it owns). Each claim is {class, session, ref, expiry None, admitted False}; the hold step (plan, Meta.admit_holds) admits tenure and base claims only.,
# ]
def claims_of(session: str, *, role: str | None = None, lifetime_class: str | None = None,
              watches: int = 0, base_registered: bool = False) -> list[dict]:
    """The claims one session carries that Program Core can read (``CLAIM_CLASSES``), never admitted here: ``role``
    the standing role it holds (``Seats.holder``), ``lifetime_class`` its stamped class (``vocab.class_of``),
    ``watches`` the open Switchboard watches it owns, ``base_registered`` whether it is a value in the seat-base map
    (``packages/seatbases.json``, the one registry of bases: a base claim stands only while it is). A tenure and a
    base claim have no expiry (they end only at their source, with a record: a handover, a stand-down, leaving the
    map)."""
    out = []
    if role:
        out.append({"class": "tenure", "session": session, "ref": f"role:{role}", "expiry": None, "admitted": False})
    if lifetime_class == "base" and base_registered:
        out.append({"class": "base", "session": session, "ref": BASE_REF, "expiry": None, "admitted": False})
    if watches and watches > 0:
        out.append({"class": "watch", "session": session, "ref": f"watches:{int(watches)}", "expiry": None,
                    "admitted": False})
    return out


@dataclass(frozen=True)
class HoldPlan:
    """One pass's hold step (``plan``): claims to admit (tenure first, then base), holds to release (``{session, class,
    ref, record}``: the claim ended with ``record``), holds orphaned this pass (``{session, class, ref, since}``: named
    once, after two passes with no claim and no record), and the orphan candidates to hand the next pass."""
    admit: list = field(default_factory=list)
    release: list = field(default_factory=list)
    orphaned: list = field(default_factory=list)
    seen: dict = field(default_factory=dict)


def _skipped(card: dict) -> bool:
    """A card whose process is closed, or whose close is closing or closed: nothing is admitted or released for it, and
    nothing retried, until its card changes (a resumed generation's live claim is admitted then)."""
    return bool(card.get("closed")) or (card.get("close") or {}).get("state") in ("closing", "closed")


def _seen_key(session: str, cls: str, ref) -> str:
    return f"{session}|{cls}|{ref}"


# @beacon[
#   id=engine-meta-holds@plan,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=P3 E1.5's hold step, pure (FA Q6): from live claims ({session: [claim]}; an ended claim carries its record), the holds each card shows ({session: {holds, close, closed}}) and last pass's orphan candidates, → HoldPlan(admit tenure then base, never watch; release a tenure or base hold whose claim ended with a record; orphaned a tenure or base hold whose claim is gone with no record on this pass and the one before, named once; seen). stays holds are never released or orphaned; closed or closing cards are skipped with their candidates kept.,
# ]
def plan(claims: dict, held: dict, seen: dict, now: float) -> HoldPlan:
    """The hold step for one pass (P3 [ap:Y1I5DT] E1.5). ``claims``: ``{session: [claim]}`` as ``claims_of`` reads them,
    a claim whose source recorded its end carrying ``ended`` (the record's reference: a handover, a stand-down, a map
    handle left). ``held``: ``{session: {"holds": [hold], "close": {...}, "closed": bool}}`` from each card. ``seen``:
    the previous pass's ``HoldPlan.seen``. Admits only ``ADMITTED`` classes, in that order; a ``stays`` hold ends on
    the host at its expiry and is never touched here."""
    admit: dict[str, list] = {cls: [] for cls in ADMITTED}
    release, orphaned, out_seen = [], [], {}
    seen = seen or {}
    for sid in dict.fromkeys([*claims, *held]):
        card, mine = held.get(sid) or {}, claims.get(sid) or []
        if _skipped(card):
            out_seen.update({k: v for k, v in seen.items() if k.split("|", 1)[0] == sid})
            continue
        standing = [h for h in card.get("holds") or () if isinstance(h, dict) and h.get("released") is None]
        has = {(h.get("class"), h.get("ref")) for h in standing}
        ours = [c for c in mine if c.get("class") in ADMITTED]
        live = {(c["class"], c["ref"]) for c in ours if not c.get("ended")}
        ended = {(c["class"], c["ref"]): c["ended"] for c in ours if c.get("ended")}
        for c in ours:
            if not c.get("ended") and (c["class"], c["ref"]) not in has and c not in admit[c["class"]]:
                admit[c["class"]].append(c)
        for h in standing:
            cls, ref = h.get("class"), h.get("ref")
            if cls not in ADMITTED or (cls, ref) in live:
                continue
            if (cls, ref) in ended:
                release.append({"session": sid, "class": cls, "ref": ref, "record": ended[(cls, ref)]})
                continue
            key, before = _seen_key(sid, cls, ref), seen.get(_seen_key(sid, cls, ref))
            if before is None:
                out_seen[key] = {"at": now, "orphaned": False}
                continue
            if not before.get("orphaned"):
                orphaned.append({"session": sid, "class": cls, "ref": ref, "since": before.get("at")})
            out_seen[key] = {"at": before.get("at"), "orphaned": True}
    return HoldPlan([c for cls in ADMITTED for c in admit[cls]], release, orphaned, out_seen)
