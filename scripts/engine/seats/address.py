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

``resolve`` only names what an address means now. W2-C P3 retired the legacy ``deliver``/``elsewhere`` send seam and
its ``seats_deliveries`` record: every live message send goes through Mail.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any

import anchor_ids
import session_ids
from anchor_ids import parse_handle, try_parse_handle
from session_ids import SessionRef, parse_session_id

from .tenures import Tenure

ROLE_PREFIX, PROGRAM_PREFIX, SOCKET_PREFIX = "role:", "program:", "socket:"
CONDUCTOR_PREFIX, SESSION_PREFIX = "conductor:", "session:"
MANAGER = "manager"
COVERS = ("covering", "starting")   # the inbox health states in which `manager` is the inbox
VIEW_ID_RE = re.compile(r"^vw_[0-9a-f]{8,37}$")
_ROLE_NAME_RE = re.compile(r"[a-z][a-z0-9_-]*")
_PART_RE = re.compile(r"[A-Za-z0-9_-]{1,256}", re.ASCII)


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
    reason_code: str | None = None             # one closed RESOLVE_REASON_CODES code on every non-LIVE branch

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


class AddressKind(str, Enum):
    """The eight canonical logical addresses the engine parses: no other kind exists."""
    PROGRAM = "program"
    SOCKET = "socket"
    ROLE = "role"
    MANAGER = "manager"
    DAN = "dan"
    SESSION = "session"
    TURN = "turn"
    VIEW = "view"


@dataclass(frozen=True)
class Address:
    """One parsed canonical address: its kind, its one canonical spelling and its parts."""
    kind: AddressKind
    canonical: str
    value: str
    session_ref: SessionRef | None = None
    message_id: str | None = None
    call_id: str | None = None


RESOLVE_REASON_CODES: tuple[str, ...] = (
    "unheld", "meta_not_supplied", "program_not_found", "program_read_failed", "program_sealed",
    "no_registry_row", "holder_not_live", "holder_unknown", "socket_not_found", "socket_read_failed",
    "conflicting_programs", "partial_backend_coverage", "session_state_unknown", "open_leg_unknown",
    "socket_landed", "newest_session_ended", "no_sessions_on_socket", "session_not_found",
    "session_read_failed", "backend_unreadable", "registry_unreadable", "session_ended",
)


def _kind(value: AddressKind | str) -> AddressKind:
    return value if isinstance(value, AddressKind) else AddressKind(value)


def _clean(raw: Any) -> str:
    """One address spelling without the wrappers a caller may paste around it."""
    if not isinstance(raw, str):
        raise ValueError(f"an address is a string: {raw!r}")
    text = raw.strip().strip("`'\"")
    if not text:
        raise ValueError("an address is a non-empty string")
    return text


def _ap_value(text: str) -> str:
    """A bracketed ``[ap:CORE]`` handle in its one storage spelling; a bare UUID is never one."""
    if not (text.lower().startswith("[ap:") and text.endswith("]")):
        raise ValueError(f"not a bracketed Anchor Point handle: {text!r}")
    handle = parse_handle(text)
    if handle.kind != "ap":
        raise ValueError(f"not an Anchor Point handle: {text!r}")
    return handle.canonical


def _session_ref(text: str) -> SessionRef | None:
    """The runtime session one address names, or None when it is not a session id (a bare UUID never is)."""
    try:
        return parse_session_id(text)
    except (TypeError, ValueError):
        return None


# @beacon[
#   id=engine-seats@parse_address,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Sole parser for the eight canonical logical addresses (program, socket, role, manager, dan, session, turn, view) on the P1 stdlib codecs: bracketed AP handles, role membership, runtime session ids and the view grammar; a bare UUID, an unbracketed handle or an undeclared role is refused so no engine path admits one.,
# ]
def parse_address(raw: Any, *, allowed_kinds: Iterable[AddressKind] | None = None,
                  roles: Iterable[str] | None = None, min_opencode_len: int = 4) -> Address:
    """Parse one canonical logical address; anything outside the closed grammar raises ``ValueError``."""
    text = _clean(raw)
    low = text.lower()
    if low == MANAGER:
        parsed = Address(AddressKind.MANAGER, MANAGER, MANAGER)
    elif low == "dan":
        parsed = Address(AddressKind.DAN, "dan", "dan")
    elif ":" in text:
        prefix, _, rest = text.partition(":")
        kind = prefix.lower()
        value = rest.strip()
        if kind in ("program", "socket"):
            ap = _ap_value(value)
            parsed = Address(AddressKind(kind), f"{kind}:{ap}", ap)
        elif kind == "role":
            name = value.lower()
            if _ROLE_NAME_RE.fullmatch(name) is None:
                raise ValueError(f"not a role name: {value!r}")
            if roles is not None and name not in roles:
                raise ValueError(f"{value!r} names no declared standing role")
            parsed = Address(AddressKind.ROLE, f"role:{name}", name)
        elif kind == "session":
            ref = parse_session_id(value, min_opencode_len=min_opencode_len)
            parsed = Address(AddressKind.SESSION, f"session:{ref.canonical_id}", ref.canonical_id, ref)
        elif kind == "turn":
            sid, at, tail = value.partition("@")
            if not at or not sid or not tail:
                raise ValueError(f"not a turn address: {value!r}")
            message, slash, call = tail.partition("/")
            if _PART_RE.fullmatch(message) is None or (slash and _PART_RE.fullmatch(call) is None):
                raise ValueError(f"not a turn message: {tail!r}")
            ref = parse_session_id(sid, min_opencode_len=min_opencode_len)
            body = f"{ref.canonical_id}@{message}" + (f"/{call}" if slash else "")
            parsed = Address(AddressKind.TURN, f"turn:{body}", body, ref, message, call or None)
        elif kind == "view":
            if VIEW_ID_RE.fullmatch(value) is None:
                raise ValueError(f"not a saved view id: {value!r}")
            parsed = Address(AddressKind.VIEW, f"view:{value}", value)
        else:
            raise ValueError(f"not a canonical address kind: {prefix!r}")
    else:
        raise ValueError(f"not a canonical address (no kind prefix): {text!r}")
    if allowed_kinds is not None and parsed.kind not in {_kind(item) for item in allowed_kinds}:
        raise ValueError(f"a {parsed.kind.value} address is not allowed here: {text!r}")
    return parsed


def format_address(kind: AddressKind | str, value: str = "", *,
                   message_id: str | None = None, call_id: str | None = None) -> str:
    """Format one canonical address string and round-trip validate it; invalid parts raise ``ValueError``."""
    kind = _kind(kind)
    text = "" if value is None else str(value).strip()
    if kind is AddressKind.TURN:
        if message_id is None:
            raise ValueError("a turn address needs its message id")
        raw = f"turn:{text}@{message_id}" + (f"/{call_id}" if call_id else "")
    else:
        if message_id is not None or call_id is not None:
            raise ValueError("message_id and call_id belong to turn addresses only")
        if kind is AddressKind.MANAGER:
            if text not in ("", MANAGER):
                raise ValueError(f"not a manager address: {text!r}")
            raw = MANAGER
        elif kind is AddressKind.DAN:
            if text not in ("", "dan"):
                raise ValueError(f"not a dan address: {text!r}")
            raw = "dan"
        elif kind in (AddressKind.PROGRAM, AddressKind.SOCKET):
            raw = f"{kind.value}:{_ap_value(text)}"
        else:
            raw = f"{kind.value}:{text}"
    parsed = parse_address(raw)
    if parsed.kind is not kind:
        raise ValueError(f"not a {kind.value} address: {raw!r}")
    return parsed.canonical


# @beacon[
#   id=engine-seats@grammar_descriptor,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=The fifth codec's JSON descriptor for the App's metadata route: the closed eight address kinds, the role part and view patterns, the closed resolver reason codes, and the referenced handle and session grammars read from their own codecs.,
# ]
def grammar_descriptor() -> dict[str, Any]:
    """The machine-readable logical-address grammar, JSON-serializable for the App's metadata route (H20).

    The fifth codec's descriptor: the closed eight kinds, the role/part/view patterns this module admits, the closed
    resolver reason codes, and the referenced handle and session grammars taken from their own codecs (never copied).
    """
    return {
        "schema_version": 1,
        "address_kinds": [kind.value for kind in AddressKind],
        "role_name_pattern": _ROLE_NAME_RE.pattern,
        "part_pattern": _PART_RE.pattern,
        "view_id_pattern": VIEW_ID_RE.pattern,
        "resolve_reason_codes": list(RESOLVE_REASON_CODES),
        "handle_grammar": anchor_ids.grammar_descriptor(),
        "session_grammar": session_ids.grammar_descriptor(),
    }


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
    if _session_ref(text) is not None:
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
#   comment=Sole unified resolver across the engine's address forms, with additive holder lifecycle phase and provenance, canonical Resolved.leg_id ("line:leg" / "leg" / None), a closed ResolveStatus and, on every non-LIVE branch, one closed RESOLVE_REASON_CODES code (reason stays the human line); 3-way socket deliverability: program Conductors and standing roles come from open seats_tenures rows, an ended Conductor's page or session redirects to the current open holder with its exact line and is never revived, an open leg stays LIVE and resumable, a landed leg (open_leg False) redirects an owned socket to its program's open Conductor or is LANDED for a standalone/no-redirect socket and is never woken, and an ended newest holder never revives a predecessor; a socket naming conflicting programs is CONFLICT from the structured code conflicting_programs (never English prose). Silent coverage is UNKNOWN, and socket or retired Conductor redirects retain canonical addresses. Default UNRESOLVED; LIVE iff session is not None; LANDED always carries session=None.,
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
            reason_code=None if holder is not None else "unheld",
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
            reason_code=None if holder is not None else "unheld",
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
                    reason_code="unheld",
                )
            return base
    # Without Meta, non-standing addresses are ALWAYS UNRESOLVED (session=None, NEVER LIVE).
    if meta is None:
        if low.startswith((PROGRAM_PREFIX, CONDUCTOR_PREFIX)):
            return Resolved(text, "program", target=text.split(":", 1)[1].strip(),
                            status=ResolveStatus.UNRESOLVED, reason="meta not supplied",
                            reason_code="meta_not_supplied")
        if low.startswith(SOCKET_PREFIX):
            return Resolved(text, "socket", target=text[len(SOCKET_PREFIX):].strip(),
                            status=ResolveStatus.UNRESOLVED, reason="meta not supplied",
                            reason_code="meta_not_supplied")
        if explicit_session:
            return Resolved(text, "session", target=stripped,
                            status=ResolveStatus.UNRESOLVED, reason="meta not supplied",
                            reason_code="meta_not_supplied")
        return Resolved(text, "session" if _session_ref(text) is not None else "program", target=text,
                        status=ResolveStatus.UNRESOLVED, reason="meta not supplied",
                        reason_code="meta_not_supplied")

    fb_prog = _norm_handle(fallback_program)
    # Step 4: program:[ap:P] or conductor:[ap:P]
    if low.startswith((PROGRAM_PREFIX, CONDUCTOR_PREFIX)):
        return _resolve_program(text, text.split(":", 1)[1].strip(), meta, fresh=fresh, index_only=index_only)
    # Step 5: socket:[ap:S]
    if low.startswith(SOCKET_PREFIX):
        return _resolve_socket(text, text[len(SOCKET_PREFIX):].strip(), meta, fresh=fresh, index_only=index_only,
                               fallback_program=fb_prog, wake_landed=wake_landed, no_redirect=no_redirect)
    # Step 6: session:<id> or bare cc-/ses_/agy- (not in seats_tenures)
    if explicit_session or _session_ref(text) is not None or text.startswith(("cc-", "ses_", "agy-")):
        return _resolve_session(text, stripped, meta, fresh=fresh, index_only=index_only, fallback_program=fb_prog,
                                wake_landed=wake_landed, no_redirect=no_redirect)
    # Step 7: bare [ap:X] (not in seats_tenures)
    return _resolve_bare_ap(text, text, meta, fresh=fresh, index_only=index_only, fallback_program=fb_prog,
                            wake_landed=wake_landed, no_redirect=no_redirect)


def _page_key(handle) -> str | None:
    """The one canonical spelling of a page or session handle through the P1 handle codec, or None."""
    parsed = try_parse_handle(str(handle or "").strip())
    return parsed.canonical if parsed is not None else None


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


# A program resolution's non-LIVE status names its closed reason: NO_ROW is a registry with no such program,
# NOT_LIVE and UNKNOWN are the holder's own state, and SEALED is the program's.
_PROGRAM_REASON_CODES = {
    ResolveStatus.SEALED: "program_sealed",
    ResolveStatus.UNHELD: "no_registry_row",
    ResolveStatus.NOT_LIVE: "holder_not_live",
    ResolveStatus.UNKNOWN: "holder_unknown",
}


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
                            canonical=f"{PROGRAM_PREFIX}{P}", program=P, reason=why, redirect_note=note,
                            reason_code="program_not_found")
        except Exception as err:  # noqa: BLE001 — unreadable program read stays UNKNOWN
            why = f"program {P} read failed ({type(err).__name__}: {err})"
            return Resolved(text, "program", target=P, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{PROGRAM_PREFIX}{P}", program=P, reason=why,
                            reason_code="program_read_failed")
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
                    reason_code=_PROGRAM_REASON_CODES.get(status, "holder_unknown"),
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
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, reason=why,
                        reason_code="socket_not_found")
    except Exception as err:  # noqa: BLE001 — unreadable socket stays UNKNOWN
        return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=fallback_program,
                        reason=f"socket {S} read failed ({type(err).__name__}: {err})",
                        reason_code="socket_read_failed")
    # Conflicting programs on one socket -> CONFLICT (never guesses). A dict problem is matched by its closed
    # code only: its English detail is display text and never a decision.
    problems = tuple(sv.problems or ())
    conflicting = next((p for p in problems
                        if isinstance(p, Mapping) and p.get("code") == "conflicting_programs"), None)
    if conflicting is not None:
        detail = conflicting.get("detail")
        conflict = (str(detail.get("message") or detail) if isinstance(detail, Mapping)
                    else str(detail if detail is not None else conflicting.get("code")))
    else:
        conflict = None
    if conflict is not None:
        return Resolved(text, "socket", target=S, status=ResolveStatus.CONFLICT, session=None,
                        canonical=f"{SOCKET_PREFIX}{S}", socket=S, reason=conflict,
                        reason_code="conflicting_programs")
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
                        reason=f"socket:{S} has partial backend coverage ({detail})",
                        reason_code="partial_backend_coverage")
    # Check newest = sv.sessions[0] ONLY (NEVER fall back to older sv.sessions[1:])
    if sv.sessions:
        newest = sv.sessions[0]
        newest_state = (getattr(newest, "lifecycle_state") if hasattr(newest, "lifecycle_state") else
                        str(getattr(newest.state, "value", newest.state) or ""))
        if not newest_state or newest_state == UNKNOWN:
            return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                            reason=f"newest session {newest.id} on socket:{S} has UNKNOWN state",
                            reason_code="session_state_unknown")
        open_leg = _socket_open_leg(sv, newest)
        if open_leg is None:
            return Resolved(text, "socket", target=S, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SOCKET_PREFIX}{S}", socket=S, program=owner_prog,
                            reason=f"socket:{S} open_leg is UNKNOWN",
                            reason_code="open_leg_unknown",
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
                            reason=land_why, reason_code="socket_landed",
                            leg_id=sock_leg if sock_leg is not None else _leg_id(newest),
                            **_holder_fields(newest))
        why = f"newest session {newest.id} is ended"
        why_code = "newest_session_ended"
    else:
        why = "no sessions on socket"
        why_code = "no_sessions_on_socket"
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
                    reason_code=why_code,
                    **_holder_fields(sv.sessions[0] if sv.sessions else {}))


def _resolve_session(text: str, sid: str, meta, *, fresh: bool, index_only: bool,
                     fallback_program: str | None = None,
                     wake_landed: bool = False, no_redirect: bool = False) -> Resolved:
    from ..meta import NoSuchProgram, NoSuchSession
    from ..meta.rules import ConductorStatus, acting_conductor, backend_of
    from ..meta.views import UNKNOWN, format_coverage, is_silent, source_silent
    # W4-A P3/F4: an ended program Conductor is an address for its successor, never an actor to restart.
    named = None
    tenure_store = getattr(meta, "store", None)
    if tenure_store is not None:
        try:
            named = _tenure_of_session(tenure_store, sid)
        except Exception as err:  # noqa: BLE001 — an unreadable tenure authority never falls back to YAML
            return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SESSION_PREFIX}{sid}", program=fallback_program,
                            reason=f"session {sid}: the tenure record is unreadable ({type(err).__name__})",
                            reason_code="registry_unreadable")
    if (named is not None and str(named.scope or "").startswith(PROGRAM_PREFIX)
            and named.role == "conductor" and not named.open):
        program = named.scope[len(PROGRAM_PREFIX):]
        try:
            pview = meta.program(program, fresh=fresh, index_only=index_only)
        except NoSuchProgram as err:
            return Resolved(text, "program", target=program, status=ResolveStatus.NO_ROW, session=None,
                            canonical=f"{PROGRAM_PREFIX}{program}", program=program,
                            reason=str(err) or f"no source has the program {program}",
                            reason_code="program_not_found")
        except Exception as err:  # noqa: BLE001 — an unreadable program stays UNKNOWN
            return Resolved(text, "program", target=program, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{PROGRAM_PREFIX}{program}", program=program,
                            reason=f"program {program} read failed ({type(err).__name__}: {err})",
                            reason_code="program_read_failed")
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
                        reason_code=_PROGRAM_REASON_CODES.get(status, "holder_unknown"),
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
                        canonical=f"{SESSION_PREFIX}{sid}", reason=why,
                        reason_code="session_not_found")
    except Exception as err:  # noqa: BLE001 — unreadable session never passes through as LIVE
        return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", program=fallback_program,
                        reason=f"session {sid} read failed ({type(err).__name__}: {err})",
                        reason_code="session_read_failed")
    backend = view.backend if view.backend and view.backend != "?" else backend_of(sid)
    if source_silent(view, backend, backend=backend):
        cov = (view.coverage or {}).get(backend)
        return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", program=view.program or fallback_program,
                        reason=f"{sid}: {backend} backend unreadable ({format_coverage(cov)})",
                        reason_code="backend_unreadable")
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
                                reason=str(err) or f"no source has the program {owner_prog}",
                                reason_code="program_not_found")
            pview = None
        except Exception as err:  # noqa: BLE001 — unreadable registry stays UNKNOWN
            return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                            canonical=f"{SESSION_PREFIX}{sid}", program=owner_prog,
                            reason=f"program {owner_prog} read failed ({type(err).__name__}: {err})",
                            reason_code="registry_unreadable")
        if pview is not None:
            reading = acting_conductor(pview)
            if is_silent((pview.coverage or {}).get("workflowy")) or reading.status == ConductorStatus.UNKNOWN:
                return Resolved(text, "session", target=sid, status=ResolveStatus.UNKNOWN, session=None,
                                canonical=f"{SESSION_PREFIX}{sid}", program=owner_prog,
                                reason=reading.why or f"{owner_prog}: registry unreadable",
                                reason_code="registry_unreadable")
            if reading.status == ConductorStatus.SEALED:
                return Resolved(text, "program", target=owner_prog, status=ResolveStatus.SEALED, session=None,
                                canonical=f"{PROGRAM_PREFIX}{owner_prog}", program=owner_prog, reason=reading.why,
                                reason_code="program_sealed")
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
                            reason=f"{sid}: session state is UNKNOWN",
                            reason_code="session_state_unknown")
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
                        canonical=f"{SESSION_PREFIX}{sid}", reason=f"{sid}: session state is UNKNOWN",
                        reason_code="session_state_unknown")
    if st_val == "ended":
        return Resolved(text, "session", target=sid, status=ResolveStatus.NOT_LIVE, session=None,
                        canonical=f"{SESSION_PREFIX}{sid}", reason=f"{sid} has ended", reason_code="session_ended",
                        **_holder_fields(view))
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
                        reason=f"program {X} read failed ({type(err).__name__}: {err})",
                        reason_code="program_read_failed")
    cov = pview.coverage or {}
    if index_only and coverage_state(cov.get("index")) == "not_indexed" and not (pview.lifecycle or {}).get("sealed"):
        # On an index-only program miss, check the indexed socket before reporting UNKNOWN.
        return _resolve_socket(text, X, meta, fresh=False, index_only=True, fallback_program=fallback_program,
                               wake_landed=wake_landed, no_redirect=no_redirect)
    if _is_program_view(pview) or is_silent(cov.get("workflowy")):
        return _resolve_program(text, X, meta, fresh=fresh, index_only=index_only, pview=pview)
    return _resolve_socket(text, X, meta, fresh=fresh, index_only=index_only, fallback_program=fallback_program,
                           wake_landed=wake_landed, no_redirect=no_redirect)
