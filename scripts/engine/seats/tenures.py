"""Tenures and the one numbering (spec [ap:D0GOY0] §11.4, §14.1 step 2, §14.3).

A tenure is one holder's stretch of a role, from its start to its end, with one number and one page. Table
``seats_tenures``: role · number · title · session · backend · page · started_at · ended_at · ending (handover ·
recovered · stood_down · adopted) · successor_of (the predecessor's number) · agent · legacy_title. A partial unique
index allows at most one open tenure per role, whatever writes.

- ``holder(role)``: the role's open tenure, or None.
- ``hand_over(role, to=…)``: the commit step of a handover, one transaction: close the open tenure, open the next with
  number + 1. The number is assigned here and nowhere else (one past the highest the role has had); a held role's title
  is written from it (Inbox-037). An adopted or elected role keeps the number Dan sees in its title, which the caller
  reads (Manager-Session-341, a watch page's 341-a); its tenures still count one by one. ``expect`` makes it a
  compare-and-swap: the handover happens only if tenure ``expect`` (0: none) is still the open one.
- ``holds(role, session)``: whether a session holds a role now, and the refusal line a retired holder's verbs print.

``stand_down(role)`` ends a tenure with no successor. The prepare and tell steps are ``handover.py``'s, address
resolution ``address.py``'s, the migration of today's registries ``migrate.py``'s; S-B adds the duties and recovery.
"""
from __future__ import annotations

from dataclasses import dataclass
import time

from ..store import Store
from .roles import Roles
from session_ids import backend_of as session_backend_of

SCHEMA_NAME = "seats.tenures"
SCHEMA = (
    # 1 · tenures, at most one open per role, found by session and by page
    ("CREATE TABLE seats_tenures(role TEXT NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL, "
     "session TEXT NOT NULL, backend TEXT NOT NULL, page TEXT, started_at REAL NOT NULL, ended_at REAL, ending TEXT, "
     "successor_of INTEGER, agent TEXT, legacy_title TEXT, PRIMARY KEY(role, number))",
     "CREATE UNIQUE INDEX seats_tenures_open ON seats_tenures(role) WHERE ended_at IS NULL",
     "CREATE INDEX seats_tenures_session ON seats_tenures(session)",
     "CREATE INDEX seats_tenures_page ON seats_tenures(page)"),
)
ENDINGS = ("handover", "recovered", "stood_down", "adopted")
HANDOVER_ENDINGS = ("handover", "recovered", "adopted")   # how a hand_over ends the open tenure (stood_down is S-A's stop)


class HandoverConflict(RuntimeError):
    """``hand_over(expect=N)`` found another tenure open: someone else handed the role over first; nothing changed."""


@dataclass(frozen=True)
class Tenure:
    role: str
    number: int
    title: str
    session: str
    backend: str
    page: str | None
    started_at: float
    ended_at: float | None = None
    ending: str | None = None
    successor_of: int | None = None
    agent: str | None = None
    legacy_title: str | None = None

    @property
    def open(self) -> bool:
        return self.ended_at is None


@dataclass(frozen=True)
class Hold:
    """Whether ``session`` holds ``role`` now: ``ok``; else ``refusal``, the one line its verbs print (§14.3)."""
    role: str
    session: str
    tenure: Tenure | None    # this session's latest tenure of the role, open or ended
    current: Tenure | None   # the role's open tenure

    @property
    def ok(self) -> bool:
        return self.current is not None and self.current.session == self.session

    @property
    def refusal(self) -> str | None:
        if self.ok:
            return None
        now = f"{self.current.title} holds the {self.role}" if self.current else f"nobody holds the {self.role}"
        if self.tenure is not None:
            return f"You are retired: {now}; end your turn."
        return f"You do not hold the {self.role} ({now}); nothing changed."


def backend_of(session: str) -> str:
    """The runtime of an explicit holder id; classification alone grants no tenure or Manager authority."""
    try:
        return session_backend_of(session)
    except (TypeError, ValueError):
        pass
    # Compatibility for the non-canonical ids the seats' own hand-over fixtures pass (`cc-…-0`, `ses_racer2`):
    # a canonical id never reaches this fallback, and it classifies exactly as the pre-codec branch did.
    if isinstance(session, str) and session.startswith("cc-") and len(session) > 3:
        return "claude"
    if isinstance(session, str) and session.startswith("ses_") and len(session) > 4:
        return "opencode"
    if isinstance(session, str) and session.startswith("agy-") and len(session) > 4:
        return "antigravity"
    raise ValueError(f"{session!r} is not an exact session id (cc-…, ses_… or agy-…)")


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


# @beacon[
#   id=engine-seats@holder,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The role's open tenure (session · page · number · title · since) from seats_tenures, or None; an undeclared role is refused. The one answer to who holds the inbox, the allocator, the primary or the watch now.,
# ]
def holder(store: Store, roles: Roles, role: str) -> Tenure | None:
    """The open tenure of a declared ``role``, or None (never handed over, or stood down)."""
    roles.role(role)
    ensure(store)
    rows = store.read("SELECT * FROM seats_tenures WHERE role=? AND ended_at IS NULL", (role,))
    return _tenure(rows[0]) if rows else None


# @beacon[
#   id=engine-seats@hand_over,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The one transactional holder writer: refuse a new Neon standing tenure before store writes then compare and swap the open tenure and assign its next number. Held titles are numbered here; adopted or elected titles come from their reader. Human primary Manager adoption remains unchanged.,
# ]
def hand_over(store: Store, roles: Roles, role: str, *, to: str, page: str | None = None, title: str | None = None,
              agent: str | None = None, expect: int | None = None, ending: str = "handover",
              now: float | None = None) -> Tenure:
    """Close ``role``'s open tenure (``ending`` says how) and open the next, held by session ``to``. → the new tenure.
    ``title`` only for an adopted or elected role (its reading's name); ``expect`` (0: no holder) or HandoverConflict."""
    decl = roles.role(role)
    backend = backend_of(to)
    from background_seat_policy import check_launch
    check_launch(agent=agent, model="antigravity/neon" if backend == "antigravity" else None, standing_role=role)
    if ending not in HANDOVER_ENDINGS:
        raise ValueError(f"a handover ends the open tenure as one of {', '.join(HANDOVER_ENDINGS)}, not {ending!r}")
    if decl.how == "held" and title is not None:
        raise ValueError(f"{role}'s title is written from its number ({decl.title}-NNN); it is never supplied")
    if decl.how != "held" and not (isinstance(title, str) and title.strip()):
        raise ValueError(f"{role} is {decl.how}: its tenure's title comes from the caller's reading "
                         "(e.g. Manager-Session-341)")
    if expect is not None and (isinstance(expect, bool) or not isinstance(expect, int) or expect < 0):
        raise ValueError("expect is the open tenure's number, or 0 for none")
    ensure(store)
    at = time.time() if now is None else now
    with store.write("seats") as tx:
        current = tx.execute("SELECT * FROM seats_tenures WHERE role=? AND ended_at IS NULL", (role,)).fetchone()
        found = current["number"] if current else 0
        if expect is not None and found != expect:
            held = f"{current['title']} ({current['session']})" if current else "no holder"
            raise HandoverConflict(f"{role}: expected tenure {expect or 'none'} open, found {held}; nothing changed")
        if current is not None and current["session"] == to:
            raise ValueError(f"{to} already holds the {role} ({current['title']}); nothing changed")
        number = tx.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM seats_tenures WHERE role=?",
                            (role,)).fetchone()[0]
        name = f"{decl.title}-{number:03d}" if decl.how == "held" else title.strip()
        if current is not None:
            tx.execute("UPDATE seats_tenures SET ended_at=?, ending=? WHERE role=? AND number=?",
                       (at, ending, role, current["number"]))
        tx.execute("INSERT INTO seats_tenures(role, number, title, session, backend, page, started_at, successor_of, "
                   "agent) VALUES (?,?,?,?,?,?,?,?,?)",
                   (role, number, name, to, backend, page, at, current["number"] if current else None, agent))
    return Tenure(role, number, name, to, backend, page, at, successor_of=current["number"] if current else None,
                  agent=agent)


def stand_down(store: Store, roles: Roles, role: str, *, now: float | None = None) -> Tenure:
    """End the role's open tenure with no successor (``stood_down``) → the ended tenure. Only the Manager's
    ``oc.sh standing stop`` stands a role down; a stood-down role is left alone until a ``hand_over`` restarts it."""
    roles.role(role)
    ensure(store)
    at = time.time() if now is None else now
    with store.write("seats") as tx:
        current = tx.execute("SELECT * FROM seats_tenures WHERE role=? AND ended_at IS NULL", (role,)).fetchone()
        if current is None:
            raise ValueError(f"nobody holds the {role}: nothing to stand down")
        tx.execute("UPDATE seats_tenures SET ended_at=?, ending='stood_down' WHERE role=? AND number=?",
                   (at, role, current["number"]))
        row = tx.execute("SELECT * FROM seats_tenures WHERE role=? AND number=?", (role, current["number"])).fetchone()
    return _tenure(row)


# @beacon[
#   id=engine-seats@holds,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Whether a session holds a role now (§14.3), by the id the runtime sets: Hold.ok, else Hold.refusal, the one line a retired holder's verbs print (You are retired: Inbox-037 holds the inbox; end your turn.) before changing nothing.,
# ]
def holds(store: Store, roles: Roles, role: str, session: str) -> Hold:
    """The session's standing in ``role``: its latest tenure of it and the role's open one."""
    roles.role(role)
    ensure(store)
    rows = store.read(   # one statement, so both answers come from one snapshot
        "SELECT 'mine' AS which, * FROM (SELECT * FROM seats_tenures WHERE role=? AND session=? "
        "ORDER BY number DESC LIMIT 1) UNION ALL "
        "SELECT 'now' AS which, * FROM seats_tenures WHERE role=? AND ended_at IS NULL", (role, session, role))
    found = {row["which"]: _tenure(row) for row in rows}
    return Hold(role, session, found.get("mine"), found.get("now"))


def _tenure(row) -> Tenure:
    return Tenure(row["role"], row["number"], row["title"], row["session"], row["backend"], row["page"],
                  row["started_at"], row["ended_at"], row["ending"], row["successor_of"], row["agent"],
                  row["legacy_title"])
