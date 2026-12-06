"""The typed decider and the claims reading ([ap:E7O4O0] §2.6 and §3.3, U05 [ap:DJYJQ4]): Program Core's part.

**The decider** is one typed field recorded beside the proof of every close and every forget: an actor kind and a
reference, never prose (§2.6). ``decider(kind, ref)`` builds it and refuses anything else; ``DECIDER_KINDS`` is the
design's list with the Ledger's CF-08 addition (``session``: a Conductor or a worker that asks for a close itself).

**Claims** are what the state machine contributes downward (§3.3): typed claims that a session must stay. A claim is
not a hold until the session's owner has admitted it under the session's Send gate, so every claim read here says
``admitted: False``: admitting a claim class as a hold, and the order in which classes are admitted before a collector
covers their sessions, belong to the host build's specification ([ap:MMKPV7]). ``claims_of`` reads, from facts Meta
already holds, the classes Program Core can see: a standing tenure (Seats' holder of a role), a retained base (a
session its start stamped ``base``) and an armed watch (an open Switchboard watch it owns). An open wait a session owns
as native work (a background shell or task) is the runtime's work fact, not a claim; a wait held only in a program's
card JSON is not read here (§3.3: only an admitted hold holds).

Pure: no I/O.
"""
from __future__ import annotations

DECIDER_KINDS = ("collector", "watch_seat", "manager", "dan", "history", "session", "unknown")
CLAIM_CLASSES = ("tenure", "base", "watch")


# @beacon[
#   id=engine-meta-holds@decider,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=The typed decider recorded beside a close's or a forget's proof (E7O4O0 §2.6; CF-08's session kind): {kind, ref} with kind from DECIDER_KINDS and ref one short scalar reference (the rule and its grace, the seat's card, the session that asked, the trim plan) or None; anything else is refused (ValueError), so a decider is never prose.,
# ]
def decider(kind: str, ref=None) -> dict:
    """``{"kind", "ref"}``: who decided a close or a forget (``DECIDER_KINDS``) and what it rests on (one reference:
    a rule and its grace, a seat's card, the asking session, History's trim plan; None when unknown). A kind outside
    the list, or a reference that is not one short scalar, is refused."""
    if kind not in DECIDER_KINDS:
        raise ValueError(f"a decider's kind is one of {', '.join(DECIDER_KINDS)}, not {kind!r}")
    if ref is not None and (not isinstance(ref, (str, int, float)) or isinstance(ref, bool)
                            or (isinstance(ref, str) and (not ref.strip() or len(ref) > 200 or "\n" in ref))):
        raise ValueError("a decider's ref is one short reference (a handle, a rule, an id), never prose")
    return {"kind": kind, "ref": ref}


# @beacon[
#   id=engine-meta-holds@claims_of,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=E7O4O0 §3.3's claims as Program Core reads them for one session, from facts Meta holds: a standing tenure (the role Seats says it holds), a retained base (its stamped lifetime class base) and an armed watch (open Switchboard watches it owns). Each claim is {class, session, ref, expiry None, admitted False}: admission under the Send gate, and its order, are the host build's (MMKPV7).,
# ]
def claims_of(session: str, *, role: str | None = None, lifetime_class: str | None = None,
              watches: int = 0) -> list[dict]:
    """The claims one session carries that Program Core can read (``CLAIM_CLASSES``), never admitted here: ``role``
    the standing role it holds (``Seats.holder``), ``lifetime_class`` its stamped class (``vocab.class_of``),
    ``watches`` the open Switchboard watches it owns. A tenure and a base claim have no expiry (they end only when
    their holder releases them, §3.3)."""
    out = []
    if role:
        out.append({"class": "tenure", "session": session, "ref": f"role:{role}", "expiry": None, "admitted": False})
    if lifetime_class == "base":
        out.append({"class": "base", "session": session, "ref": "retained base", "expiry": None, "admitted": False})
    if watches and watches > 0:
        out.append({"class": "watch", "session": session, "ref": f"watches:{int(watches)}", "expiry": None,
                    "admitted": False})
    return out
