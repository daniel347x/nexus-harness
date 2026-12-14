"""Handover (spec [ap:D0GOY0] §14.1): prepare, commit, tell. The commit is ``tenures.hand_over``, the only writer of
a role's holder; this module adds the steps around it.

1. **Prepare** (outside the transaction; nothing has changed yet): unless the successor's session is given (``to``),
   pick its seat from the role's ladder (``oc_seat_posture.standing_seat``, else the declared fallback ``agent``),
   write its page in the role's Dock from the role's launch template with the next number filled in, and start it
   (``oc.sh seat quick --row … --target … --no-wait``, as the agents' ``launch`` did).
2. **Commit**: one store transaction, a compare-and-swap on the tenure read in step 1 (``expect``), so a handover that
   raced this one leaves this start reported, never a second holder.
3. **Tell**: one stand-down line to the predecessor through the injected Mail (the one message a retired holder is
   ever sent); the successor's first wake is its launch prompt itself (read your job page, then ``oc.sh standing
   holder ‹role›``).

The template's blanks are ``{number}`` (the new tenure's title, ``Inbox-037``), ``{page}`` (the new page's own
handle) and ``{predecessor}`` (``Inbox-036 (page [ap:R4DHI2])``, or a first holder's line). A holder's short note for
its successor (``--carry``) goes under *From your predecessor*; routing facts never go there (§12.3).

The world is reached through one internal seam, ``Starter`` (the real one here; the tests' fake beside them).
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Protocol

from . import tenures
from .roles import Role
from .tenures import HandoverConflict, Tenure

STANDING_SENDER = "Standing seats"   # the engine's own label (oc_steer.SENDER_PATTERN)
PAGE_SLOT = "{{new session page}}"   # the page's own handle, filled by exact edit once the page exists
FIRST = "none: you are the first holder of this role"


class Starter(Protocol):
    """The world behind prepare: the ladder, the template page, page creation and the seat start."""

    def pick(self, role: Role) -> tuple[str, str]:
        """(agent, why) from the role's ladder, or its declared fallback when the ladder cannot be read."""

    def template(self, role: Role) -> str:
        """The role's launch template text (its template page's note)."""

    def page(self, role: Role, title: str, text: str) -> str:
        """Create the session page in the role's Dock (``text`` carries PAGE_SLOT once) → its handle."""

    def start(self, role: Role, page: str, title: str, agent: str, *, explicit: bool) -> str:
        """Start the seat on ``page`` → its exact session id; raises when the start fails (nothing registered)."""


@dataclass(frozen=True)
class Handover:
    tenure: Tenure
    predecessor: Tenure | None
    agent: str | None = None
    pick: str | None = None
    told: object = None            # the stand-down line's Mail state (None: no predecessor, or not told)

    def __getattr__(self, name):   # the new tenure's fields read through (role, number, title, session, page …)
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.tenure, name)

    def __eq__(self, other):       # a handover is its new tenure to anyone comparing (holder(role) == hand_over(…))
        return self.tenure == (other.tenure if isinstance(other, Handover) else other)

    __hash__ = None


def fill(template: str, *, title: str, predecessor: Tenure | None, carry: str | None = None) -> str:
    """The launch prompt from the role's template (its blanks filled; the page's own handle left for the page step)."""
    if not template or not template.strip():
        raise ValueError("the role's launch template is empty")
    before = f"{predecessor.title} (page {predecessor.page})" if predecessor and predecessor.page else \
        predecessor.title if predecessor else FIRST
    text = template.replace("{number}", title).replace("{predecessor}", before).replace("{page}", PAGE_SLOT)
    if carry and carry.strip():
        text = f"{text.rstrip()}\n\n## From your predecessor\n\n{carry.strip()}"
    return text


def next_number(store, role: str) -> int:
    tenures.ensure(store)
    return int(store.read("SELECT COALESCE(MAX(number), 0) + 1 AS n FROM seats_tenures WHERE scope='' AND role=?",
                          (role,))[0]["n"])


# @beacon[
#   id=engine-seats@handover_hand_over,
#   slice_labels=opc-engine,opc-manager,
#   kind=ast,
#   comment=Orchestrates standing-role root handover: checks background_seat_policy.check_launch (using str(to).startswith("agy-") for non-adopted roles), prepares a successor outside SQLite via RealStarter when to is None, commits via tenures.hand_over CAS (leaving any newly started orphan session running on HandoverConflict), and sends post-commit retirement Mail via _tell (swallowing send errors).,
# ]
def hand_over(seats, role: str, *, to: str | None = None, page: str | None = None, agent: str | None = None,
              carry: str | None = None, title: str | None = None, expect: int | None = None,
              ending: str = "handover", starter: Starter | None = None, tell: bool = True,
              now: float | None = None, number: int | None = None, dock_ap: str | None = None,
              record_dock_uuid: str | None = None, source: str = "handover") -> Handover:
    """Prepare, commit and tell a root standing successor; forward adopted Dock metadata, never sub-sessions."""
    decl = seats.roles.role(role)
    from background_seat_policy import check_launch
    if decl.how != "adopted":   # the adopted primary Manager is not a held/background standing worker
        check_launch(agent=agent, model="antigravity/neon" if str(to or "").startswith("agy-") else None,
                     standing_role=role)
    current = seats.holder(role)
    found = current.number if current else 0
    if expect is not None and expect != found:
        raise HandoverConflict(f"{role}: expected tenure {expect or 'none'} open, found "
                               f"{current.title if current else 'no holder'}; nothing changed")
    pick, prepared = None, to is None
    if to is None:
        if decl.how != "held":
            raise ValueError(f"{role} is {decl.how}: its holder is read, never started (pass --to SESSION)")
        starter = starter or RealStarter()
        name = f"{decl.title}-{next_number(seats.store, role):03d}"
        text = None if page is not None else fill(starter.template(decl), title=name, predecessor=current,
                                                  carry=carry)
        if agent:
            pick = "named"
        else:
            agent, pick = starter.pick(decl)
        check_launch(agent=agent, standing_role=role)
        if page is None:
            page = starter.page(decl, name, text)
        to = starter.start(decl, page, name, agent, explicit=pick == "named")
    try:
        tenure = tenures.hand_over(seats.store, seats.roles, role, to=to, page=page, title=title, agent=agent,
                                   expect=found if prepared or expect is not None else None, ending=ending, now=now,
                                   number=number, dock_ap=dock_ap, record_dock_uuid=record_dock_uuid, source=source)
    except HandoverConflict as conflict:
        raise HandoverConflict(f"{conflict} (the session started for it, {to}, holds nothing: end it)") from None
    told = None
    if tenure.successor_of is not None and (current is None or current.number != tenure.successor_of):
        row = seats.store.read("SELECT * FROM seats_tenures WHERE scope='' AND role=? AND number=? "
                               "AND sub_ordinal=''", (role, tenure.successor_of))
        current = tenures._tenure(row[0]) if row else None   # the tenure this commit actually ended
    elif tenure.successor_of is None:
        current = None
    if tell and current is not None:
        told = _tell(seats, current, f"You are retired: {tenure.title} holds the {role}. End your turn.",
                     key=f"{role}:retired:{current.number}")
    return Handover(tenure, current, agent, pick, told)


# @beacon[
#   id=engine-seats@stand_down,
#   slice_labels=opc-engine,opc-manager,
#   kind=ast,
#   comment=Ends a standing role's open tenure with no successor through tenures.stand_down (no expect CAS and never closes the native session) and sends a post-commit stood-down Mail notice via _tell (swallowing Mail errors).,
# ]
def stand_down(seats, role: str, *, now: float | None = None, tell: bool = True) -> Tenure:
    """End the role's open tenure with no successor (the Manager's ``oc.sh standing stop``) → the ended tenure."""
    ended = tenures.stand_down(seats.store, seats.roles, role, now=now)
    if tell:
        _tell(seats, ended, f"You are stood down: nobody holds the {role} now. End your turn.",
              key=f"{role}:stood-down:{ended.number}")
    return ended


def _tell(seats, tenure: Tenure, text: str, *, key: str):
    """The one line a retiring holder is sent through the injected Mail; a failure is reported, never undoes the
    handover. → the Mail message's state, the word the CLI prints."""
    try:
        mail = _mail(seats)
        mail.require_live()   # W2-B WO-5: pre-cutover writes no Mail row; the tenure commit stands either way
        return mail.send(key=key, kind="notice", when="now", sender="engine",
                         recipient=f"session:{tenure.session}", body=text, authority="system",
                         sender_actor="engine", sender_class="system", author_kind="system_notice",
                         wake_landed=False)["state"]
    except Exception as error:  # noqa: BLE001 — the commit stands; its verbs are refused either way
        return f"not told: {' '.join(str(error).split())[:200]}"


def _mail(seats):
    """The injected Mail every migrated Seats sender uses; never an import of the mailbox in this package."""
    mail = getattr(seats, "mail", None)
    if mail is None:
        raise RuntimeError("Seats.mail is not wired")
    return mail


# ---------------------------------------------------------------------------------------------- the real world

# @beacon[
#   id=engine-seats@RealStarter,
#   slice_labels=opc-engine,opc-manager,
#   kind=ast,
#   comment=Standing-seat launcher used during prepared handovers: selects agent via oc_seat_posture.standing_seat (fallback role.agent), reads template and creates successor page via WorkflowyHTTP, and spawns `bash <snapshot>/scripts/oc.sh seat quick --no-wait --json` (snapshot-relative rather than stable_entry, OC_SEAT_POSTURE=off unless explicit, stdout parsed via oc_receipt.read_receipt).,
# ]
class RealStarter:
    """The ladder (oc_seat_posture), Workflowy (the template page, the new page: create_successor's exact-edit
    recipe) and the seat start (``oc.sh seat quick``)."""

    def pick(self, role: Role) -> tuple[str, str]:
        from oc_seat_posture import standing_seat
        seat = standing_seat(role.ladder, role.agent or "")
        if not seat.agent:
            raise RuntimeError(f"no seat for the {role.name}: {seat.detail} (and no fallback `agent` declared)")
        return seat.agent, seat.detail

    def template(self, role: Role) -> str:
        if not role.template:
            raise ValueError(f"the {role.name} has no launch template page declared (config/standing_roles.toml)")
        return _run(_read_note(role.template))

    def page(self, role: Role, title: str, text: str) -> str:
        return _run(_create_page(role.dock, title, text))

    def start(self, role: Role, page: str, title: str, agent: str, *, explicit: bool) -> str:
        from background_seat_policy import check_launch
        check_launch(agent=agent, standing_role=role.name)
        import os
        from pathlib import Path
        import subprocess
        from oc_receipt import read_receipt
        oc_sh = Path(__file__).resolve().parents[2] / "oc.sh"
        command = ["bash", str(oc_sh), "seat", "quick", "--agent", agent, "--socket", page, "--row", role.row,
                   "--title", title, "--target", str(role.target), "--standing-role", role.name, "--no-wait", "--json"]
        env = None if explicit else {**os.environ, "OC_SEAT_POSTURE": "off"}   # the ladder already read the posture
        done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False, env=env)
        receipt = read_receipt(done.stdout)
        session = receipt.get("session") if isinstance(receipt, dict) else None
        if done.returncode != 0 or not isinstance(session, str) or not session:
            tail = " ".join((done.stderr or done.stdout or "").split())[-300:]
            raise RuntimeError(f"the seat start failed (exit {done.returncode}): {tail}; nothing was registered")
        return session


def _run(coro):
    import asyncio
    return asyncio.run(coro)


async def _read_note(handle: str) -> str:
    from oc_common import WorkflowyHTTP
    async with WorkflowyHTTP() as wf:
        _, note = await wf.read_note(handle)
    return note or ""


async def _create_page(dock: str, title: str, text: str) -> str:
    """Create a socket-kind role page once, then fill its own handle by exact edit."""
    from oc_common import WorkflowyHTTP, find_yaml_key, note_json
    ap, uuid_re = r"\[ap:[A-Za-z0-9]+\]", r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    async with WorkflowyHTTP() as wf:
        raw = await wf.call("anchor", "point.capture", {"parent_handle": dock, "name": title, "content": text,
                                                       "ap_id": "auto", "record_kind": "socket"})
        result = note_json(raw) or {}
        if not result.get("success"):
            raise RuntimeError(f"page creation not acknowledged ({' '.join(str(raw).split())[:240]})")
        ap_id = find_yaml_key(result, "ap_id")
        page = f"[ap:{ap_id}]" if isinstance(ap_id, str) and re.fullmatch(r"[A-Za-z0-9]{4,8}", ap_id) else ap_id
        if not isinstance(page, str) or not re.fullmatch(ap, page):
            page = find_yaml_key(result, "uuid") or find_yaml_key(result, "node_id")
        if not isinstance(page, str) or not re.fullmatch(rf"{ap}|{uuid_re}", page):
            raise RuntimeError(f"could not confirm the new page's handle ({' '.join(str(raw).split())[:240]})")
        if PAGE_SLOT in text:
            raw = await wf.call("node", "edit", {"node_handle": page, "note_search": PAGE_SLOT, "note_replace": page,
                                                "diff": "none"})
            edit = note_json(raw) or {}
            if not edit.get("success") or edit.get("edits_applied") != 1:
                raise RuntimeError(f"the self reference on {page} was not written ({' '.join(str(raw).split())[:240]})")
    return page
