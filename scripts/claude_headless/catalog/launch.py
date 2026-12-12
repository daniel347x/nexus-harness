"""Launch preconditions (contract rev 1 §5; [ap:BQKQDF] items 3, 13, 52): judged by the core inside ``launch``, under
its launch lock, from cards, before any admission or spawn; a refusal writes nothing.

They cover only facts the Claude host owns: ``socket_idle`` (no busy non-Manager Claude session on that socket, the
Claude half of the scripts' socket guard) and ``seats_below`` (fewer busy Claude seats than N, counted exactly as
``oc_backend.quota_guard`` counts: the concurrency-capped roles config/seat_roles.toml declares (worker, helper and
base today), busy by ``rules.is_busy``, Dan's ruling D5, less the Conductor forks, whose card labels carry
``fork_source: conductor``: a Conductor's own work, never counted). The
OpenCode half of the socket guard, the Conductor one-active rule, a title clash and the quota stay in the scripts that
see both backends; the socket run number never waits and never refuses. Without ``preconditions`` a launch is
judged as today. A precondition this core cannot judge (no Catalog, or its cards not yet complete) is refused, never
ignored; the scripts pass preconditions only while ``health`` announces ``launch_preconditions``.
"""
import json
import sys
from pathlib import Path

from . import rules
from ..errors import OPERATION_FAILED, SEAT_CAP, SOCKET_BUSY, error_object

# SEAT_ROLES: config/seat_roles.toml's concurrency-capped roles, the roles the seat cap counts.
try:  # scripts/ is sys.path[0] under claude_host.sh; a bare `python3 -I` host has no script directory
    from seat_roles import SEAT_ROLES, excluded_from_cap_fork_sources
except ImportError:  # only then does the registry need this file's own scripts/ directory on sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from seat_roles import SEAT_ROLES, excluded_from_cap_fork_sources

PRECONDITIONS = ("socket_idle", "seats_below")


def conductor_fork(card) -> bool:
    """Whether a card body names a TOML-declared cap-excluded fork source, like oc_backend.counted_seat.

    An unreadable card is False; invalid role configuration propagates instead of changing the cap silently.
    """
    try:
        labels = (json.loads(card) if isinstance(card, str) else card or {}).get("labels") or {}
    except (ValueError, AttributeError):
        return False
    return isinstance(labels, dict) and labels.get("fork_source") in excluded_from_cap_fork_sources()

_probing = False


class LaunchRefused(RuntimeError):
    """A launch precondition does not hold: ``socket_busy: …`` or ``seat_cap: …`` naming the blocking ids."""

    def __init__(self, message, *, code=OPERATION_FAILED, sessions=None):
        super().__init__(message)
        self.code = code
        self.sessions = list(sessions) if sessions is not None else []
        self.extra = {'sessions': list(self.sessions)} if sessions is not None else {}
        self.error = error_object(code, str(self), self.extra)


def _cards_answer(host) -> bool:
    """Item 24's readiness: the attached Catalog announces ``questions`` (every record has its card). Probes the other
    health parts once; a probe from inside one of them (the Catalog's own part merging :func:`health`) answers False."""
    global _probing
    if getattr(host, "catalog", None) is None or _probing:
        return False
    _probing = True
    try:
        for part in list(getattr(host, "health_parts", ()) or ()):
            try:
                if (part() or {}).get("questions"):
                    return True
            except Exception:  # noqa: BLE001 - a failing health part is no readiness, never a refused health
                continue
        return False
    finally:
        _probing = False


# @beacon[
#   id=opc@catalog.launch.health,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=What the Catalog's health part announces for launch (contract rev 1 §6, [ap:BQKQDF] item 52): launch_preconditions only once check_launch can judge from cards, the same readiness as questions; nothing before.,
# ]
def health(host) -> dict:
    """``{'launch_preconditions': 1}`` once :func:`check_launch` can judge from cards, else ``{}``."""
    return {"launch_preconditions": 1} if _cards_answer(host) else {}


def _terms(preconditions):
    if not isinstance(preconditions, dict) or not preconditions or set(preconditions) - set(PRECONDITIONS):
        raise ValueError("preconditions takes socket_idle (a socket handle) and/or seats_below (a seat count)")
    socket, below = preconditions.get("socket_idle"), preconditions.get("seats_below")
    if "socket_idle" in preconditions and (not isinstance(socket, str) or not socket.strip()):
        raise ValueError("preconditions.socket_idle names a socket")
    if "seats_below" in preconditions and (type(below) is not int or below < 0):
        raise ValueError("preconditions.seats_below is a seat count, 0 or more")
    return socket, below


# @beacon[
#   id=opc@catalog.launch.check_launch,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Host.launch's preconditions under the launch lock, before any admission or spawn, from cards: socket_idle refuses socket_busy naming the busy non-Manager sessions on that socket; seats_below refuses seat_cap naming the busy seats (config/seat_roles.toml's concurrency-capped roles, less Conductor forks by their card's fork_source label: quota_guard's count). Nothing written either way; no preconditions judges nothing; an unjudgeable one is a ValueError, never ignored.,
# ]
def check_launch(host, params) -> None:
    """Judge one launch's ``preconditions`` (``params['preconditions']``; None: nothing to judge). Synchronous and
    read-only on the core's own store connection, inside the launch lock: the cards it reads include every launch
    this lock admitted before (its record, and so its card, is written as it starts)."""
    preconditions = (params or {}).get("preconditions")
    if preconditions is None:
        return None
    socket, below = _terms(preconditions)
    if not _cards_answer(host):
        raise ValueError("launch preconditions need the Catalog's cards, and this host has none complete yet "
                         "(health does not announce launch_preconditions); nothing launched")
    db, own = host.store.db, str((params or {}).get("native_uuid") or "")
    if socket is not None:
        busy = [sid for sid, in db.execute(
            "SELECT sid FROM cards WHERE busy = 1 AND socket = ? AND (role IS NULL OR role != 'Manager') AND sid != ? "
            "ORDER BY sid", (rules.socket_core(socket), own))]
        if busy:
            blocking = ['cc-' + sid for sid in busy]
            raise LaunchRefused(f"socket_busy: {', '.join(blocking)} still running on {socket}",
                                code=SOCKET_BUSY, sessions=blocking)
    if below is not None:
        seats = [sid for sid, card in db.execute(
            f"SELECT sid, card FROM cards WHERE busy = 1 AND role IN ({', '.join('?' for _ in SEAT_ROLES)}) "
            "AND sid != ? ORDER BY sid", (*SEAT_ROLES, own)) if not conductor_fork(card)]
        if len(seats) >= below:
            blocking = ['cc-' + sid for sid in seats]
            raise LaunchRefused(f"seat_cap: {len(seats)} busy Claude seat(s), cap {below}: {', '.join(blocking)}",
                                code=SEAT_CAP, sessions=blocking)
    return None
