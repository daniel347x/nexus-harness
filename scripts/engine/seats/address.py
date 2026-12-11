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
from enum import Enum
import json
import re
import time
import uuid

from ..store import OnceCancelled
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
CONDUCTOR_PREFIX, SESSION_PREFIX = "conductor:", "session:"
MANAGER = "manager"
COVERS = ("covering", "starting")   # the inbox health states in which `manager` is the inbox
_AP = re.compile(r"\[?ap:([A-Za-z0-9]{4,})\]?", re.I)
_SESSION = re.compile(r"^(?:(?:cc-|agy-)[0-9a-f-]{8,}|ses_[0-9A-Za-z]{6,})$")


class Unheld(LookupError):
    """The address names a role that nobody holds now: nothing was sent."""


class ResolveStatus(str, Enum):
    """Typed outcome of unified engine address resolution (``resolve``).

    Invariant: ``status == ResolveStatus.LIVE`` iff ``Resolved.session is not None``.
    """
    LIVE = "live"
    UNRESOLVED = "unresolved"
    UNHELD = "unheld"
    SEALED = "sealed"
    NOT_LIVE = "not_live"
    NO_ROW = "no_row"
    UNKNOWN = "unknown"
    CONFLICT = "conflict"
    LANDED = "landed"


@dataclass(frozen=True)
class Resolved:
    """What an address names now: a role, program, socket, or session with its typed status and live session."""
    address: str
    kind: str                                    # "role" · "program" · "socket" · "session"
    role: str | None = None
    holder: Tenure | None = None                 # the role's open tenure at resolution (None: nobody holds it)
    named: Tenure | None = None                  # the tenure a page or session named, when it is not the holder's
    target: str | None = None                    # the handle for a program, socket or plain session address
    status: ResolveStatus = ResolveStatus.UNRESOLVED
    session: str | None = None
    canonical: str | None = None
    program: str | None = None
    socket: str | None = None
    reason: str = ""
    redirect_note: str | None = None
    holder_state: str | None = None
    holder_phase: str | None = None
    holder_state_at: float | None = None
    holder_state_source: dict | None = None
    end_reason: str | None = None
    leg_id: str | None = None

    @property
    def redirect(self) -> str | None:
        """One visible line whenever a named standing tenure, Conductor, or worker redirected or fell back."""
        if self.redirect_note:
            return self.redirect_note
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
    if not getattr(store, "read_only", False):
        tenures.ensure(store)
    elif not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_tenures'"):
        return None
    text = str(handle or "").strip().strip("`'\"")
    if not text:
        return None
    if text.lower().startswith(SESSION_PREFIX):
        text = text[len(SESSION_PREFIX):].strip()
    if _SESSION.match(text) or text.startswith(("cc-", "ses_", "agy-")):
        rows = store.read("SELECT * FROM seats_tenures WHERE session=? "
                          "ORDER BY (state = 'open') DESC, number DESC, sub_ordinal DESC LIMIT 1", (text,))
    else:
        key = _page_key(text)
        if key is None:
            return None
        rows = [r for r in store.read("SELECT * FROM seats_tenures WHERE page IS NOT NULL "
                                      "ORDER BY (state = 'open') DESC, number DESC, sub_ordinal DESC")
                if _page_key(r["page"]) == key][:1]
    return tenures._tenure(rows[0]) if rows else None


def _tenure_of_session(store, sid: str) -> Tenure | None:
    """The newest tenure naming one session, read without admitting a schema (resolution never writes)."""
    from . import tenures
    if not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_tenures'"):
        return None
    rows = store.read("SELECT * FROM seats_tenures WHERE session=? "
                      "ORDER BY (state = 'open') DESC, number DESC, sub_ordinal DESC LIMIT 1", (sid,))
    return tenures._tenure(rows[0]) if rows else None


# @beacon[
#   id=engine-seats@address_resolve,
#   slice_labels=opc-engine,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Sole unified resolver across all 7 address forms, with additive holder lifecycle phase and provenance, canonical Resolved.leg_id ("line:leg" / "leg" / None) and 3-way socket deliverability: program Conductors and standing roles come from open seats_tenures rows, an ended Conductor's page or session redirects to the current open holder with its exact line and is never revived, an open leg stays LIVE and resumable, a landed leg (open_leg False) redirects an owned socket to its program's open Conductor or is LANDED for a standalone/no-redirect socket and is never woken, and an ended newest holder never revives a predecessor. Silent coverage is UNKNOWN, and socket or retired Conductor redirects retain canonical addresses. Default UNRESOLVED; LIVE iff session is not None; LANDED always carries session=None.,
# ]
def resolve(seats, address: str, *, meta=None, fresh: bool = False, index_only: bool = False,
            inbox_health: str | None = None, fallback_program: str | None = None,
            wake_landed: bool = False, no_redirect: bool = False) -> Resolved:
    """Resolve an address to its current holder, lifecycle provenance and typed status; LIVE includes resumable closed.

    ``fresh`` and ``index_only`` are mutually exclusive and forwarded to Meta (when supplied). Without ``meta``,
    non-standing addresses return ``ResolveStatus.UNRESOLVED`` with ``session=None`` (never ``LIVE``).
    """
    if fresh and index_only:
        raise ValueError("fresh and index_only are mutually exclusive")
    text = str(address or "").strip().strip("`'\"")
    low = text.lower()
    # Step 1: manager
    if low == MANAGER:
        state = inbox_health if inbox_health is not None else seats.health("inbox").state
        role = manager_role(state)
        holder = seats.holder(role)
        return Resolved(
            text, "role", role, holder,
            status=ResolveStatus.LIVE if holder is not None else ResolveStatus.UNHELD,
            session=holder.session if holder is not None else None,
            canonical=MANAGER,
            reason="" if holder is not None else f"nobody holds the {role} now",
        )
    # Step 2: role:<r> or bare declared role name
    if low.startswith(ROLE_PREFIX) or low in seats.roles.roles:
        role = text[len(ROLE_PREFIX):].strip().lower() if low.startswith(ROLE_PREFIX) else low
        seats.roles.role(role)
        holder = seats.holder(role)
        return Resolved(
            text, "role", role, holder,
            status=ResolveStatus.LIVE if holder is not None else ResolveStatus.UNHELD,
            session=holder.session if holder is not None else None,
            canonical=f"{ROLE_PREFIX}{role}",
            reason="" if holder is not None else f"nobody holds the {role} now",
        )
    # Pre-step normalization before Step 3: strip optional session: prefix for standing-tenure lookup
    explicit_session = low.startswith(SESSION_PREFIX)
    stripped = text[len(SESSION_PREFIX):].strip() if explicit_session else text
    # Step 3: standing tenure page or session (bare or session:<id>)
    if not low.startswith((PROGRAM_PREFIX, CONDUCTOR_PREFIX, SOCKET_PREFIX)):
        named = tenure_of(seats.store, stripped)
        if named is not None and named.role in seats.roles.roles:
            holder = seats.holder(named.role)
            ended_named = None if (holder is not None and holder.number == named.number) else named
            base = Resolved(
                text, "role", named.role, holder, ended_named,
                status=ResolveStatus.LIVE if holder is not None else ResolveStatus.UNHELD,
                session=holder.session if holder is not None else None,
                canonical=f"{ROLE_PREFIX}{named.role}",
            )
            if holder is None:
                return Resolved(
                    base.address, base.kind, base.role, base.holder, base.named,
                    status=base.status, session=None, canonical=base.canonical,
                    reason=base.redirect or f"nobody holds the {named.role} now",
                )
            return base
    # Without Meta, non-standing addresses are ALWAYS UNRESOLVED (session=None, NEVER LIVE).
    if meta is None:
        if low.startswith((PROGRAM_PREFIX, CONDUCTOR_PREFIX)):
            return Resolved(text, "program", target=text.split(":", 1)[1].strip(),
                            status=ResolveStatus.UNRESOLVED, reason="meta not supplied")
        if low.startswith(SOCKET_PREFIX):
            return Resolved(text, "socket", target=text[len(SOCKET_PREFIX):].strip(),
                            status=ResolveStatus.UNRESOLVED, reason="meta not supplied")
        if explicit_session:
            return Resolved(text, "session", target=stripped,
                            status=ResolveStatus.UNRESOLVED, reason="meta not supplied")
        return Resolved(text, "session" if _SESSION.match(text) else "program", target=text,
                        status=ResolveStatus.UNRESOLVED, reason="meta not supplied")

    fb_prog = _norm_handle(fallback_program)
    # Step 4: program:[ap:P] or conductor:[ap:P]
    if low.startswith((PROGRAM_PREFIX, CONDUCTOR_PREFIX)):
        return _resolve_program(text, text.split(":", 1)[1].strip(), meta, fresh=fresh, index_only=index_only)
    # Step 5: socket:[ap:S]
    if low.startswith(SOCKET_PREFIX):
        return _resolve_socket(text, text[len(SOCKET_PREFIX):].strip(), meta, fresh=fresh, index_only=index_only,
                               fallback_program=fb_prog, wake_landed=wake_landed, no_redirect=no_redirect)
    # Step 6: session:<id> or bare cc-/ses_/agy- (not in seats_tenures)
    if explicit_session or _SESSION.match(text) or text.startswith(("cc-", "ses_", "agy-")):
        return _resolve_session(text, stripped, meta, fresh=fresh, index_only=index_only, fallback_program=fb_prog,
                                wake_landed=wake_landed, no_redirect=no_redirect)
    # Step 7: bare [ap:X] (not in seats_tenures)
    return _resolve_bare_ap(text, text, meta, fresh=fresh, index_only=index_only, fallback_program=fb_prog,
                            wake_landed=wake_landed, no_redirect=no_redirect)


# @beacon[
#   id=engine-seats@address_deliver,
#   slice_labels=opc-engine,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Resolves a standing-role address via address.resolve and sends once through the engine Door, forwarding the caller's read-only guard (None: unchanged) to every send. Refuses non-role addresses (including literal manager) and unheld roles. A guard that cancels the intent (OnceCancelled) records the delivery row cancelled against the session and tenure actually addressed — the successor's after a mid-flight handover — and re-raises, leaving the first tenure's own intent for Desk's query-only reconciliation.,
# ]
def deliver(seats, address: str, text: str, *, label, key: str | None = None, when: str = "now",
            sender: str | None = None, kind: str | None = None, now: float | None = None, guard=None) -> Delivery:
    """Send ``text`` to the holder of the role ``address`` names, once per ``key`` (default: a fresh one). Raises
    ``Unheld`` when nobody holds the role, ``ValueError`` for an address that is not a role's, and ``OnceCancelled``
    when the caller's read-only ``guard`` refused a send (the delivery row then says ``cancelled``)."""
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
    try:
        receipt = seats.door.send(session, text, key=send_key, label=label, when=when, guard=guard)
    except OnceCancelled as exc:
        _outcome(seats.store, row, "cancelled", session, resolved.holder, f"{detail} {exc}".strip())
        raise
    after = seats.holder(resolved.role)
    if (receipt.state in ("delivered", "pending") and after is not None and after.number != resolved.holder.number):
        # the role changed hands while the message was in flight: the retired holder's copy is inert (its verbs
        # are refused), so the role's holder now is sent the same message, once
        try:
            receipt = seats.door.send(after.session, text, key=f"{key}@{after.number}", label=label, when=when,
                                      guard=guard)
        except OnceCancelled as exc:   # the successor's send is cancelled on its own tenure; tenure #1 stays recorded
            _outcome(seats.store, row, "cancelled", after.session, after, f"{detail} {exc}".strip())
            raise
        session = after.session
        detail = (detail + " " if detail else "") + (f"the {resolved.role} changed hands during the send: sent again "
                                                     f"to {after.title}")
        resolved = Resolved(
            resolved.address, "role", resolved.role, after, resolved.named,
            status=ResolveStatus.LIVE, session=after.session, canonical=resolved.canonical,
        )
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


def _norm_handle(value: str | None) -> str | None:
    if not value:
        return None
    raw = str(value).strip().strip("`'\"")
    for prefix in (PROGRAM_PREFIX, CONDUCTOR_PREFIX, SOCKET_PREFIX):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix):].strip()
    return _page_key(raw) or (raw or None)


def _cond_status(status) -> ResolveStatus:
    # A programme the registry knows but no Conductor holds yet is UNHELD, never a missing row: only NoSuchProgram
    # (the registry has no such programme) is NO_ROW, and the mailbox returns it to its sender.
    from ..meta.rules import ConductorStatus
    return {
        ConductorStatus.LIVE: ResolveStatus.LIVE,
        ConductorStatus.SEALED: ResolveStatus.SEALED,
        ConductorStatus.NOT_LIVE: ResolveStatus.NOT_LIVE,
        ConductorStatus.NO_ROW: ResolveStatus.UNHELD,
        ConductorStatus.UNKNOWN: ResolveStatus.UNKNOWN,
    }.get(status, ResolveStatus.UNKNOWN)


def _is_program_view(pview) -> bool:
    records = getattr(pview, "records", None) or {}
    lifecycle = getattr(pview, "lifecycle", None) or {}
    cov = getattr(pview, "coverage", None) or {}
    if cov.get("index") is None and getattr(pview, "name", None):
        return True
    return bool(
        getattr(pview, "tenures", None)
        or lifecycle.get("sealed")
        or records.get("quick")
        or records.get("card")
        or records.get("seal")
        or getattr(pview, "members", None)
        or getattr(pview, "lines", None)
    )


def _resolve_program(text: str, prog: str, meta, *, fresh: bool, index_only: bool,
                     redirect_fmt=None, fallback_why: str | None = None, pview=None) -> Resolved:
    from ..meta import NoSuchProgram
    from ..meta.rules import ConductorStatus, acting_conductor, program_handle
    P = program_handle(prog) or prog
    if pview is None:
        try:
            pview = meta.program(P, fresh=fresh, index_only=index_only)
        except NoSuchProgram as err:
            why = str(err) or f"no source has the program {P}"
            note = f"{fallback_why}; {why}." if fallback_why else None
            return Resolved(text, "program", target=P, status=ResolveStatus.NO_ROW, session=None,
                            canonical=f"{PROGRAM_PREFIX}{P}", program=P, reason=why, redirect_note=note)
        except Exception as err:  # noqa: BLE001 — unreadable program read stays UNKNOWN
            why = f"program {P} read failed ({type(err).__name__}: {err})"
            return Resolved(text, "program", target=P, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{PROGRAM_PREFIX}{P}", program=P, reason=why)
    reading = acting_conductor(pview)
    if reading.status == ConductorStatus.LIVE and reading.tenure and reading.tenure.get("session"):
        sid = str(reading.tenure["session"])
        num = int(reading.tenure.get("number") or 0)
        note = redirect_fmt(num) if callable(redirect_fmt) else redirect_fmt
        return Resolved(text, "program", target=P, status=ResolveStatus.LIVE, session=sid,
                        canonical=f"{PROGRAM_PREFIX}{P}", program=P, reason="", redirect_note=note,
                        **_holder_fields(reading.tenure))
    status = _cond_status(reading.status)
    note = f"{fallback_why}; {P}: {reading.why}." if fallback_why else None
    ended = next((t for t in (pview.tenures or ())
                  if isinstance(t, dict) and t.get("session") and t.get("lifecycle_state") == "ended"), None)
    if ended is None and status == ResolveStatus.NOT_LIVE:
        ended = max((t for t in (pview.tenures or ()) if isinstance(t, dict) and t.get("session")),
                    key=lambda t: (int(t.get("number") or 0), str(t.get("sub_ordinal") or "")), default={})
    return Resolved(text, "program", target=P, status=status, session=None,
                    canonical=f"{PROGRAM_PREFIX}{P}", program=P, reason=reading.why, redirect_note=note,
                    **_holder_fields(ended if status == ResolveStatus.NOT_LIVE else {}))


def _holder_fields(holder) -> dict:
    """Copy evidence from the selected holder only; never manufacture lifecycle from legacy phase."""
    get = holder.get if isinstance(holder, dict) else lambda k, default=None: getattr(holder, k, default)
    return {"holder_state": get("lifecycle_state"), "holder_phase": get("phase"),
            "holder_state_at": get("state_at"), "holder_state_source": get("state_source"),
            "end_reason": get("end_reason")}


def _leg_id(view) -> str | None:
    """A view's canonical leg identity: ``‹line›:‹leg›``, a bare ``‹leg›`` when it names no line, else None."""
    if view is None:
        return None
    leg = getattr(view, "leg", None)
    if leg is None:
        return None
    line = getattr(view, "line", None)
    return f"{line}:{leg}" if line else str(leg)


def _socket_open_leg(sv, newest=None) -> bool | None:
    """Whether the socket still carries an open leg: explicit fixtures first, then the real status vocabulary.

    A landed leg (``done``/``partial``/``landed``/``failed``/``superseded``) is never woken; ``running``/``dispatched``
    is open. Unknown statuses fall back to the landing marks and default open, preserving unindexed-leg LIVE reads."""
    if hasattr(sv, "open_leg"):
        return sv.open_leg
    if newest is not None and hasattr(newest, "open_leg"):
        return newest.open_leg
    status = str(getattr(sv, "status", "") or "").lower()
    if status in ("done", "partial", "landed", "failed", "superseded"):
        return False
    if status in ("running", "dispatched"):
        return True
    if getattr(sv, "landed", None) is not None or getattr(sv, "result", None):
        return False
    return True


def _resolve_socket(text: str, sock: str, meta, *, fresh: bool, index_only: bool,
                    fallback_program: str | None = None, source_sid: str | None = None,
                    wake_landed: bool = False, no_redirect: bool = False) -> Resolved:
    from ..meta import NoSuchSocket
    from ..meta.rules import backend_of, program_handle
    from ..meta.views import BACKENDS, UNKNOWN, format_coverage, is_not_offered, is_silent
    S = program_handle(sock) or sock
    try:
        sv = meta.socket(S, fresh=fresh, index_only=index_only)
    except NoSuchSocket as err:
        why = str(err) or f"no source has the socket {S}"
        if fallback_program:
            return _resolve_program(
                text, fallback_program, meta, fresh=fresh, index_only=index_only,
                redirect_fmt=lambda n: (f"socket:{S} has no live current worker ({why}); "
                                        f"routed to {fallback_program}'s current Conductor (-{n:03d})."),
                fallback_why=f"socket:{S} has no live current worker ({why})",
            )
        return Resolved(text, "socket", target=S, status=ResolveStatus.NOT_LIVE, session=None,
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, reason=why)
    except Exception as err:  # noqa: BLE001 — unreadable socket stays UNKNOWN
        return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=fallback_program,
                        reason=f"socket {S} read failed ({type(err).__name__}: {err})")
    # Conflicting programs on one socket -> CONFLICT (never guesses)
    conflict = next((str(p) for p in (sv.problems or ()) if "different programs" in str(p)), None)
    if conflict:
        return Resolved(text, "socket", target=S, status=ResolveStatus.CONFLICT, session=None,
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, reason=conflict)
    # Partial backend coverage guard (C6): ANY silent backend -> UNKNOWN even if another backend returned live A
    cov = sv.coverage or {}
    silent_backends = [b for b in BACKENDS if is_silent(cov.get(b))]
    agy_present = any((getattr(s, "backend", None) or backend_of(s.id)) == "antigravity" for s in (sv.sessions or ()))
    if agy_present and is_not_offered(cov.get("antigravity")) and "antigravity" not in silent_backends:
        silent_backends.append("antigravity")
    owner_prog = sv.program or fallback_program
    sock_leg = _leg_id(sv)
    if silent_backends:
        detail = ", ".join(f"{b}: {format_coverage(cov.get(b))}" for b in silent_backends)
        return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                        reason=f"socket:{S} has partial backend coverage ({detail})")
    # Check newest = sv.sessions[0] ONLY (NEVER fall back to older sv.sessions[1:])
    if sv.sessions:
        newest = sv.sessions[0]
        newest_state = (getattr(newest, "lifecycle_state") if hasattr(newest, "lifecycle_state") else
                        str(getattr(newest.state, "value", newest.state) or ""))
        if not newest_state or newest_state == UNKNOWN:
            return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                            reason=f"newest session {newest.id} on socket:{S} has UNKNOWN state")
        open_leg = _socket_open_leg(sv, newest)
        if open_leg is None:
            return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                            reason=f"socket:{S} open_leg is UNKNOWN",
                            leg_id=sock_leg if sock_leg is not None else _leg_id(newest))
        if open_leg and newest_state != "ended":
            note = (f"{text} on socket:{S} was superseded by newer session {newest.id}; routed to {newest.id}."
                    if source_sid and newest.id != source_sid else None)
            return Resolved(text, "socket", target=S, status=ResolveStatus.LIVE, session=newest.id,
                            canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                            reason="", redirect_note=note,
                            leg_id=sock_leg if sock_leg is not None else _leg_id(newest),
                            **_holder_fields(newest))
        if not open_leg:
            land_why = f"socket:{S} has landed ({newest.id})"
            if owner_prog and not no_redirect:
                return _resolve_program(
                    text, owner_prog, meta, fresh=fresh, index_only=index_only,
                    redirect_fmt=lambda n: (f"socket:{S} has landed ({newest.id}); "
                                            f"routed to {owner_prog}'s current Conductor (-{n:03d})."),
                    fallback_why=land_why,
                )
            return Resolved(text, "socket", target=S, status=ResolveStatus.LANDED, session=None,
                            canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                            reason=land_why, leg_id=sock_leg if sock_leg is not None else _leg_id(newest),
                            **_holder_fields(newest))
        why = f"newest session {newest.id} is ended"
    else:
        why = "no sessions on socket"
    if owner_prog:
        return _resolve_program(
            text, owner_prog, meta, fresh=fresh, index_only=index_only,
            redirect_fmt=lambda n: (f"socket:{S} has no live current worker ({why}); "
                                    f"routed to {owner_prog}'s current Conductor (-{n:03d})."),
            fallback_why=f"socket:{S} has no live current worker ({why})",
        )
    return Resolved(text, "socket", target=S, status=ResolveStatus.NOT_LIVE, session=None,
                    canonical=f"{SOCKET_PREFIX}{S}", socket=S,
                    reason=f"socket:{S} has no live current worker ({why})",
                    **_holder_fields(sv.sessions[0] if sv.sessions else {}))


def _resolve_session(text: str, sid: str, meta, *, fresh: bool, index_only: bool,
                     fallback_program: str | None = None,
                     wake_landed: bool = False, no_redirect: bool = False) -> Resolved:
    from ..meta import NoSuchProgram, NoSuchSession
    from ..meta.rules import ConductorStatus, acting_conductor, backend_of
    from ..meta.views import UNKNOWN, format_coverage, is_silent, source_silent
    # W4-A P3/F4: an ended program Conductor is an address for its successor, never an actor to restart.
    try:
        named = _tenure_of_session(meta.store, sid)
    except Exception as err:  # noqa: BLE001 — an unreadable tenure authority never falls back to YAML
        return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", program=fallback_program,
                        reason=f"session {sid}: the tenure record is unreadable ({type(err).__name__})")
    if (named is not None and str(named.scope or "").startswith(PROGRAM_PREFIX)
            and named.role == "conductor" and not named.open):
        program = named.scope[len(PROGRAM_PREFIX):]
        try:
            pview = meta.program(program, fresh=fresh, index_only=index_only)
        except NoSuchProgram as err:
            return Resolved(text, "program", target=program, status=ResolveStatus.NO_ROW, session=None,
                            canonical=f"{PROGRAM_PREFIX}{program}", program=program,
                            reason=str(err) or f"no source has the program {program}")
        except Exception as err:  # noqa: BLE001 — an unreadable program stays UNKNOWN
            return Resolved(text, "program", target=program, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{PROGRAM_PREFIX}{program}", program=program,
                            reason=f"program {program} read failed ({type(err).__name__}: {err})")
        reading = acting_conductor(pview)
        if reading.status == ConductorStatus.LIVE and reading.tenure and reading.tenure.get("session"):
            cur_sid = str(reading.tenure["session"])
            cur_n = int(reading.tenure.get("number") or 0)
            return Resolved(text, "program", target=program, status=ResolveStatus.LIVE, session=cur_sid,
                            canonical=f"{PROGRAM_PREFIX}{program}", program=program,
                            redirect_note=(f"{sid} is retired Conductor -{named.number:03d} of {program}; "
                                           f"routed to current Conductor -{cur_n:03d} ({cur_sid})."),
                            **_holder_fields(reading.tenure))
        status = _cond_status(reading.status)
        ended = next((t for t in (pview.tenures or ())
                      if isinstance(t, dict) and t.get("session") and t.get("lifecycle_state") == "ended"), None)
        if ended is None and status == ResolveStatus.NOT_LIVE:
            ended = max((t for t in (pview.tenures or ()) if isinstance(t, dict) and t.get("session")),
                        key=lambda t: (int(t.get("number") or 0), str(t.get("sub_ordinal") or "")), default={})
        return Resolved(text, "program", target=program, status=status, session=None,
                        canonical=f"{PROGRAM_PREFIX}{program}", program=program, reason=reading.why,
                        **_holder_fields(ended if status == ResolveStatus.NOT_LIVE else {}))
    try:
        view = meta.session(sid, fresh=fresh, index_only=index_only)
    except NoSuchSession as err:
        why = str(err) or f"no source has the session {sid}"
        if fallback_program:
            return _resolve_program(
                text, fallback_program, meta, fresh=fresh, index_only=index_only,
                redirect_fmt=lambda n: (f"{text} is no longer live ({why}); "
                                        f"routed to {fallback_program}'s current Conductor (-{n:03d})."),
                fallback_why=f"{text} is no longer live ({why})",
            )
        return Resolved(text, "session", target=sid, status=ResolveStatus.NOT_LIVE, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", reason=why)
    except Exception as err:  # noqa: BLE001 — unreadable session never passes through as LIVE
        return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", program=fallback_program,
                        reason=f"session {sid} read failed ({type(err).__name__}: {err})")
    backend = view.backend if view.backend and view.backend != "?" else backend_of(sid)
    if source_silent(view, backend, backend=backend):
        cov = (view.coverage or {}).get(backend)
        return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", program=view.program or fallback_program,
                        reason=f"{sid}: {backend} backend unreadable ({format_coverage(cov)})")
    # Socket-bound worker -> delegate immediately to Step 5
    if view.socket:
        return _resolve_socket(text, view.socket, meta, fresh=fresh, index_only=index_only,
                               fallback_program=view.program or fallback_program, source_sid=sid,
                               wake_landed=wake_landed, no_redirect=no_redirect)
    owner_prog = view.program or fallback_program
    st_val = (getattr(view, "lifecycle_state") if hasattr(view, "lifecycle_state") else
              str(getattr(view.state, "value", view.state) or ""))
    # Socketless program member -> read program registry BEFORE deciding LIVE (forbids fall-through on unread registry)
    if owner_prog:
        try:
            pview = meta.program(owner_prog, fresh=fresh, index_only=index_only)
        except NoSuchProgram as err:
            if view.role == "conductor" or view.place == "CONDUCTOR":
                return Resolved(text, "program", target=owner_prog, status=ResolveStatus.NO_ROW, session=None,
                                canonical=f"{PROGRAM_PREFIX}{owner_prog}", program=owner_prog,
                                reason=str(err) or f"no source has the program {owner_prog}")
            pview = None
        except Exception as err:  # noqa: BLE001 — unreadable registry stays UNKNOWN
            return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SESSION_PREFIX}{sid}", program=owner_prog,
                            reason=f"program {owner_prog} read failed ({type(err).__name__}: {err})")
        if pview is not None:
            reading = acting_conductor(pview)
            if is_silent((pview.coverage or {}).get("workflowy")) or reading.status == ConductorStatus.UNKNOWN:
                return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                                canonical=f"{SESSION_PREFIX}{sid}", program=owner_prog,
                                reason=reading.why or f"{owner_prog}: registry unreadable")
            if reading.status == ConductorStatus.SEALED:
                return Resolved(text, "program", target=owner_prog, status=ResolveStatus.SEALED, session=None,
                                canonical=f"{PROGRAM_PREFIX}{owner_prog}", program=owner_prog, reason=reading.why)
            in_tenures = any(isinstance(t, dict) and t.get("session") == sid for t in (pview.tenures or ()))
            if in_tenures or view.role == "conductor" or view.place == "CONDUCTOR":
                if reading.status == ConductorStatus.LIVE and reading.tenure and reading.tenure.get("session"):
                    cur_sid = str(reading.tenure["session"])
                    cur_n = int(reading.tenure.get("number") or 0)
                    if cur_sid == sid:
                        return Resolved(text, "program", target=owner_prog, status=ResolveStatus.LIVE, session=sid,
                                        canonical=f"{PROGRAM_PREFIX}{owner_prog}", program=owner_prog,
                                        **_holder_fields(reading.tenure))
                    old_t = next((t for t in (pview.tenures or ()) if isinstance(t, dict) and t.get("session") == sid),
                                 None)
                    old_label = f"-{int(old_t['number']):03d}" if old_t and old_t.get("number") else sid
                    note = (f"{text} is retired Conductor {old_label} of {owner_prog}; "
                            f"routed to current Conductor -{cur_n:03d} ({cur_sid}).")
                    return Resolved(text, "program", target=owner_prog, status=ResolveStatus.LIVE, session=cur_sid,
                                    canonical=f"{PROGRAM_PREFIX}{owner_prog}", program=owner_prog, redirect_note=note,
                                    **_holder_fields(reading.tenure))
                return _resolve_program(text, owner_prog, meta, fresh=fresh, index_only=index_only, pview=pview)
        # Socketless non-Conductor program session (registry readable and definitely not a Conductor)
        if not st_val or st_val == UNKNOWN:
            return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SESSION_PREFIX}{sid}", program=owner_prog,
                            reason=f"{sid}: session state is UNKNOWN")
        if st_val == "ended":
            return _resolve_program(
                text, owner_prog, meta, fresh=fresh, index_only=index_only, pview=pview,
                redirect_fmt=lambda n: f"{text} has ended; routed to {owner_prog}'s current Conductor (-{n:03d}).",
                fallback_why=f"{text} has ended",
            )
        return Resolved(text, "session", target=sid, status=ResolveStatus.LIVE, session=sid,
                        canonical=f"{SESSION_PREFIX}{sid}", program=owner_prog, leg_id=_leg_id(view),
                        **_holder_fields(view))
    # Standalone socketless session (no socket and no owning program)
    if not st_val or st_val == UNKNOWN:
        return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", reason=f"{sid}: session state is UNKNOWN")
    if st_val == "ended":
        return Resolved(text, "session", target=sid, status=ResolveStatus.NOT_LIVE, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", reason=f"{sid} has ended", **_holder_fields(view))
    return Resolved(text, "session", target=sid, status=ResolveStatus.LIVE, session=sid,
                    canonical=f"{SESSION_PREFIX}{sid}", leg_id=_leg_id(view), **_holder_fields(view))


def _resolve_bare_ap(text: str, handle: str, meta, *, fresh: bool, index_only: bool,
                     fallback_program: str | None = None,
                     wake_landed: bool = False, no_redirect: bool = False) -> Resolved:
    from ..meta import NoSuchProgram
    from ..meta.rules import program_handle
    from ..meta.views import coverage_state, is_silent
    X = program_handle(handle) or handle
    try:
        pview = meta.program(X, fresh=fresh, index_only=index_only)
    except NoSuchProgram:
        return _resolve_socket(text, X, meta, fresh=fresh, index_only=index_only, fallback_program=fallback_program,
                               wake_landed=wake_landed, no_redirect=no_redirect)
    except Exception as err:  # noqa: BLE001
        return Resolved(text, "program", target=X, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{PROGRAM_PREFIX}{X}", program=X,
                        reason=f"program {X} read failed ({type(err).__name__}: {err})")
    cov = pview.coverage or {}
    if index_only and coverage_state(cov.get("index")) == "not_indexed" and not (pview.lifecycle or {}).get("sealed"):
        # On an index-only program miss, check the indexed socket before reporting UNKNOWN.
        return _resolve_socket(text, X, meta, fresh=False, index_only=True, fallback_program=fallback_program,
                               wake_landed=wake_landed, no_redirect=no_redirect)
    if _is_program_view(pview) or is_silent(cov.get("workflowy")):
        return _resolve_program(text, X, meta, fresh=fresh, index_only=index_only, pview=pview)
    return _resolve_socket(text, X, meta, fresh=fresh, index_only=index_only, fallback_program=fallback_program,
                           wake_landed=wake_landed, no_redirect=no_redirect)
