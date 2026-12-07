"""Addresses (spec [ap:D0GOY0] §12): a message to a standing role is sent to an ADDRESS, resolved to the role's
holder at delivery time. Pages and sessions of a role are records, and they redirect.

Forms ``resolve`` reads:
- ``role:allocator`` or the bare role name (``allocator``, ``inbox``, ``primary``, any declared role);
- ``manager``, the Manager on duty: the inbox's holder while its health is covering or starting, else the primary
  (the declared rule ``inbox-if-covering-else-primary``, applied by ``manager_role`` and nowhere else);
- a page or a session of any tenure of a role (``[ap:GZEQFC]``, ``cc-…``, ``ses_…``): that ROLE, delivered to its
  holder now, with one line saying so when the named tenure has ended
  (``[ap:GZEQFC] is Allocator-057's page (handed over 05:18 UTC); delivered to the allocator, Allocator-058.``);
- ``program:[ap:P]``, ``socket:[ap:S]``, or any other handle: not a role (oc_steer's program resolution relays it).

``deliver(address, text, label=…, key=…)`` sends to a role's holder through the Door, once per key, records the
delivery in ``seats_deliveries``, and never delivers to a retired holder: if the role changes hands while the send is
in flight, the new holder is sent the same message (the retired one's verbs are refused, so its copy is inert). A key
whose message already reached another session (``elsewhere``: an earlier attempt sent it to a predecessor, then the
caller stopped before recording that, and the role changed hands) keeps that one message, reconciled by its exact id
and never sent again; the holder now is sent the same message once under its own key, and the delivery names the
session actually reached.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import time
import uuid

from .tenures import Tenure

SCHEMA_NAME = "seats.deliveries"
SCHEMA = (
    ("CREATE TABLE seats_deliveries(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, address TEXT NOT NULL, "
     "role TEXT, tenure INTEGER, session TEXT, sender TEXT, kind TEXT, class TEXT NOT NULL, text TEXT NOT NULL, "
     "created_at REAL NOT NULL, state TEXT NOT NULL, detail TEXT)",
     "CREATE INDEX seats_deliveries_key ON seats_deliveries(key)"),
    # 2 · P3 E3.2: age index for bounded retention steps
    ("CREATE INDEX IF NOT EXISTS seats_deliveries_created_at ON seats_deliveries(created_at)",),
)
ROLE_PREFIX, PROGRAM_PREFIX, SOCKET_PREFIX = "role:", "program:", "socket:"
MANAGER = "manager"
COVERS = ("covering", "starting")   # the inbox health states in which `manager` is the inbox
_AP = re.compile(r"\[?ap:([A-Za-z0-9]{4,})\]?", re.I)
_SESSION = re.compile(r"^(?:(?:cc-|agy-)[0-9a-f-]{8,}|ses_[0-9A-Za-z]{6,})$")


class Unheld(LookupError):
    """The address names a role that nobody holds now: nothing was sent."""


@dataclass(frozen=True)
class Resolved:
    """What an address names now: a role and its holder (``kind`` role), or a handle oc_steer relays."""
    address: str
    kind: str                     # "role" · "program" · "socket" · "session"
    role: str | None = None
    holder: Tenure | None = None  # the role's open tenure at resolution (None: nobody holds it)
    named: Tenure | None = None   # the tenure a page or session named, when it is not the holder's
    target: str | None = None     # the handle for a program, socket or plain session address

    @property
    def redirect(self) -> str | None:
        """The one line a page or session of an ended tenure prints (None for the holder's own page or a role)."""
        if self.named is None:
            return None
        what = "page" if self.named.page and _same_page(self.address, self.named.page) else "session"
        ended = (f"handed over {_hhmm(self.named.ended_at)} UTC" if self.named.ending in ("handover", "recovered")
                 else f"{self.named.ending or 'ended'} {_hhmm(self.named.ended_at)} UTC")
        if self.holder is None:
            return f"{self.address} is {self.named.title}'s {what} ({ended}); nobody holds the {self.role} now."
        return (f"{self.address} is {self.named.title}'s {what} ({ended}); delivered to the {self.role}, "
                f"{self.holder.title}.")


@dataclass(frozen=True)
class Delivery:
    """One delivery's outcome: the resolution, the Door's receipt, and the delivery row's id."""
    resolved: Resolved
    receipt: object               # door.Receipt
    session: str
    row: int
    detail: str = ""

    @property
    def state(self) -> str:
        return self.receipt.state


def ensure(store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def manager_role(inbox_state: str | None) -> str:
    """The declared `manager` rule: the inbox while its health is covering or starting, else the primary."""
    return "inbox" if inbox_state in COVERS else "primary"


def tenure_of(store, handle: str) -> Tenure | None:
    """The tenure a page or session names (the latest, for a session that held a role more than once), or None."""
    from . import tenures
    tenures.ensure(store)
    text = str(handle or "").strip().strip("`'\"")
    if not text:
        return None
    if _SESSION.match(text):
        rows = store.read("SELECT * FROM seats_tenures WHERE session=? ORDER BY started_at DESC LIMIT 1", (text,))
    else:
        key = _page_key(text)
        if key is None:
            return None
        rows = [r for r in store.read("SELECT * FROM seats_tenures WHERE page IS NOT NULL ORDER BY started_at DESC")
                if _page_key(r["page"]) == key][:1]
    return tenures._tenure(rows[0]) if rows else None


# @beacon[
#   id=engine-seats@address_resolve,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Resolves standing-role addresses (manager, role:R, bare role name, or any tenure's page/session in seats_tenures) to the current holder with a one-line .redirect when an ended tenure was named. Leaves program:, socket:, and non-standing cc-/ses_/agy- handles unresolved without reading Meta.,
# ]
def resolve(seats, address: str, *, inbox_health: str | None = None) -> Resolved:
    """The address as it stands now. ``inbox_health``: the inbox's health state when the caller already read it."""
    text = str(address or "").strip()
    low = text.lower()
    if low == MANAGER:
        state = inbox_health if inbox_health is not None else seats.health("inbox").state
        role = manager_role(state)
        return Resolved(text, "role", role, seats.holder(role))
    if low.startswith(ROLE_PREFIX) or low in seats.roles.roles:
        role = text[len(ROLE_PREFIX):] if low.startswith(ROLE_PREFIX) else low
        seats.roles.role(role)
        return Resolved(text, "role", role, seats.holder(role))
    if low.startswith(PROGRAM_PREFIX):
        return Resolved(text, "program", target=text[len(PROGRAM_PREFIX):])
    if low.startswith(SOCKET_PREFIX):
        return Resolved(text, "socket", target=text[len(SOCKET_PREFIX):])
    named = tenure_of(seats.store, text)
    if named is not None and named.role in seats.roles.roles:
        holder = seats.holder(named.role)
        return Resolved(text, "role", named.role, holder,
                        None if holder is not None and holder.number == named.number else named)
    return Resolved(text, "session" if _SESSION.match(text) else "program", target=text)


# @beacon[
#   id=engine-seats@address_deliver,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Resolves a standing-role address via address.resolve and sends once through the engine Door. Refuses non-role addresses (including literal manager) and unheld roles.,
# ]
def deliver(seats, address: str, text: str, *, label, key: str | None = None, when: str = "now",
            sender: str | None = None, kind: str | None = None, now: float | None = None) -> Delivery:
    """Send ``text`` to the holder of the role ``address`` names, once per ``key`` (default: a fresh one). Raises
    ``Unheld`` when nobody holds the role, ``ValueError`` for an address that is not a role's."""
    if str(address or "").strip().lower() == MANAGER:   # classed by the delivery table where it enters, never here
        raise ValueError("a message to the Manager on duty takes its class from the delivery table (engine.seats.policy) "
                         "where it enters: oc_steer.run_manager (a notice), oc_inbox_agent.ring (a watch's ring), "
                         "oc_inbox_agent.alert (the engine's own alert) and hold (the inbox's disposition); "
                         "resolve('manager') names the holder")
    resolved = resolve(seats, address)
    if resolved.kind != "role":
        raise ValueError(f"{address!r} is not a standing role's address (a program or socket is relayed by oc_steer)")
    if resolved.holder is None:
        raise Unheld(resolved.redirect or f"nobody holds the {resolved.role} now: nothing was sent")
    ensure(seats.store)
    key = key or f"deliver:{uuid.uuid4()}"
    at = time.time() if now is None else now
    row = _record(seats.store, key, resolved, sender, kind, text, at)
    session, detail = resolved.holder.session, resolved.redirect or ""
    send_key, earlier = key, elsewhere(seats.door, key, session)
    if earlier is not None:   # an earlier attempt reached a predecessor: that copy stays its one message, and the
        send_key = f"{key}@{resolved.holder.number}"   # holder now is sent the same message under its own key
        detail = (detail + " " if detail else "") + (f"an earlier send of it reached {earlier.session} "
                                                     f"({earlier.state}) before the {resolved.role} changed hands: "
                                                     f"sent to {resolved.holder.title}")
    receipt = seats.door.send(session, text, key=send_key, label=label, when=when)
    after = seats.holder(resolved.role)
    if (receipt.state in ("delivered", "pending") and after is not None and after.number != resolved.holder.number):
        # the role changed hands while the message was in flight: the retired holder's copy is inert (its verbs
        # are refused), so the role's holder now is sent the same message, once
        receipt = seats.door.send(after.session, text, key=f"{key}@{after.number}", label=label, when=when)
        session = after.session
        detail = (detail + " " if detail else "") + (f"the {resolved.role} changed hands during the send: sent again "
                                                     f"to {after.title}")
        resolved = Resolved(resolved.address, "role", resolved.role, after, resolved.named)
    _outcome(seats.store, row, receipt.state, session, resolved.holder, f"{detail} {receipt.detail}".strip())
    return Delivery(resolved, receipt, session, row, detail)


def elsewhere(door, key: str, session: str):
    """The receipt of ``key``'s message when it went to another session than ``session``, else None (never sent, or
    sent to ``session`` itself). The Door keeps one message per key to one session, so a role's message whose earlier
    attempt reached a predecessor (and whose caller stopped before it could record that) is never taken for a send to
    the holder now: that copy is reconciled by its exact id (``door.receipt``), never sent again, and the caller sends
    the holder now its own copy under its own key (``deliver``, ``clock.wake``, the batch's send)."""
    earlier = door.receipt(key)
    return earlier if earlier is not None and earlier.session and earlier.session != session else None


def deliveries(store, key: str) -> list[dict]:
    """The delivery rows recorded under ``key`` (oldest first)."""
    ensure(store)
    return [dict(r) for r in store.read("SELECT * FROM seats_deliveries WHERE key=? ORDER BY id", (key,))]


# ---------------------------------------------------------------------------------------------- hidden

def _record(store, key, resolved: Resolved, sender, kind, text, at) -> int:
    with store.write("seats") as tx:
        cur = tx.execute("INSERT INTO seats_deliveries(key, address, role, tenure, session, sender, kind, class, text, "
                         "created_at, state, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (key, resolved.address, resolved.role, resolved.holder.number, resolved.holder.session,
                          sender, kind, "at once", text, at, "sending",
                          json.dumps({"redirect": resolved.redirect}) if resolved.redirect else None))
        return int(cur.lastrowid)


def _outcome(store, row: int, state: str, session: str, holder: Tenure, detail: str) -> None:
    with store.write("seats") as tx:
        tx.execute("UPDATE seats_deliveries SET state=?, session=?, tenure=?, detail=? WHERE id=?",
                   (state, session, holder.number, json.dumps({"detail": detail}) if detail else None, row))


def _page_key(handle) -> str | None:
    text = str(handle or "").strip()
    m = _AP.fullmatch(text) or (_AP.match(text) if text.startswith("[ap:") else None)
    if m:
        return f"[ap:{m.group(1).upper()}]"
    return text.lower() if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f-]{27})?", text.lower()) else None


def _same_page(a, b) -> bool:
    return _page_key(a) is not None and _page_key(a) == _page_key(b)


def _hhmm(ts) -> str:
    return datetime.fromtimestamp(ts or 0, timezone.utc).strftime("%H:%M")
