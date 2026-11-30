"""One health reading per role (spec [ap:D0GOY0] §16), from the store: the open tenure, the role's queue and duty rows,
and the holder's liveness. The same reading answers ``oc.sh standing health``, the agents' status shims and the
``manager`` address (the inbox while it reads covering or starting).

States: ``covering`` · ``starting`` (a new tenure within the role's grace) · ``overdue`` (with the one reason) ·
``stopped`` (stood down, or nobody holds the role) · ``unknown`` (an adopted or elected role never read).

S-A reads what S-A owns: an item left new past the role's ``nudge`` duty's ``after`` (today's 20 minutes), a batch
due and not out, a ``wake`` duty's reported next time missed, and a holder the backend says is gone. S-B adds the
keeper's heartbeat, duties woken and not done within grace, and the coverage notices.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import time

from . import clock, queue
from .tenures import Tenure

STATES = ("covering", "starting", "overdue", "stopped", "unknown")
LATE_AFTER = 10 * 60   # a due batch not out, or a reported next wake missed, by this long reads overdue


@dataclass(frozen=True)
class Health:
    role: str
    state: str
    reason: str
    holder: Tenure | None = None
    facts: dict = field(default_factory=dict)   # open · unhandled · due_at · out · last_done_at · host · alive


def _hhmm(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M")


def _alive(session: str) -> tuple[bool | None, str]:
    from oc_standing import read_session
    seen = read_session(session, resumable=True)   # a message (the keeper's wake) resumes an ended Claude session
    return seen.alive, seen.reason


def health(seats, role: str, *, now: float | None = None, check_host: bool = True, alive=None) -> Health:
    """The role's one reading. ``alive(session) → (bool | None, why)`` replaces the backend read (tests)."""
    decl = seats.roles.role(role)
    now = time.time() if now is None else now
    holder = seats.holder(role)
    if decl.how != "held":
        if holder is None:
            return Health(role, "unknown", f"no {role} has been {decl.how} yet")
        return Health(role, "covering", f"{holder.title} since {_hhmm(holder.started_at)} UTC", holder)
    if holder is None:
        last = seats.store.read("SELECT * FROM seats_tenures WHERE role=? ORDER BY number DESC LIMIT 1", (role,))
        if last and last[0]["ending"] == "stood_down":
            return Health(role, "stopped", f"{last[0]['title']} stood down {_hhmm(last[0]['ended_at'])} UTC")
        return Health(role, "stopped", f"nobody holds the {role}")
    facts: dict = {}
    late = None
    kinds = {d.kind: d for d in decl.duties}
    if "nudge" in kinds or "batch" in kinds:
        doc = queue.read(seats.store, role)
        items = queue.open_items(doc)
        out = [b["id"] for b in (doc.get("batches") or {}).values() if b.get("state") in queue.OUT]
        due = queue.due(doc)
        facts.update(open=len([i for i in items if i["state"] != "new"]),
                     unhandled=len([i for i in items if i["state"] == "new"]), due_at=due, out=out[0] if out else None)
        nudge = kinds.get("nudge")
        if nudge is not None and nudge.after:
            stale = [i for i in items if i["state"] == "new" and now - float(i.get("at") or now) > nudge.after]
            if stale:
                first = stale[0]
                late = (f"item {first['n']} from {first.get('sender') or '?'} waits for its disposition since "
                        f"{_hhmm(first['at'])} UTC")
        if late is None and "batch" in kinds and due is not None and now > due + LATE_AFTER and not out:
            late = f"a batch due {_hhmm(due)} UTC has not gone out"
    for duty in decl.duties:
        if duty.kind != "wake":
            continue
        row = clock.duty(seats.store, role, duty.name) or {}
        facts.update(last_done_at=row.get("last_done_at"), next_due_at=row.get("due_at"))
        due = row.get("due_at")
        if late is None and due is not None and now > due + LATE_AFTER and (row.get("last_done_at") or 0) < due:
            late = f"its {duty.name} due {_hhmm(due)} UTC was missed by {(now - due) / 60:.0f} minutes"
    if late is not None:
        state, reason = "overdue", late
    elif now - holder.started_at <= (decl.grace or 0):
        state, reason = "starting", f"{holder.title} started {_hhmm(holder.started_at)} UTC"
    else:
        bits = [f"{holder.title} since {_hhmm(holder.started_at)} UTC"]
        if facts.get("due_at") is not None:
            bits.append(f"{facts['open']} waiting, batch due {_hhmm(facts['due_at'])} UTC")
        if facts.get("out"):
            bits.append(f"batch {facts['out']} out with the primary")
        if facts.get("next_due_at") is not None:
            bits.append(f"next wake {_hhmm(facts['next_due_at'])} UTC")
        state, reason = "covering", "; ".join(bits)
    if check_host:
        live, why = (alive or _alive)(holder.session)
        facts.update(host=why, alive=live)
        if live is False and state != "overdue":
            state, reason = "overdue", f"{why}: the keeper recovers a holder proved gone"
    return Health(role, state, reason, holder, facts)
