"""One health reading per role (spec [ap:D0GOY0] §13.2, §16), from the store: the keeper's heartbeat, the open tenure
(an elected role's derived holder included), the role's queue and duty rows, and the holder's liveness. The same reading
answers ``oc.sh standing health``, ``oc.sh managers``, the App's Standing agents list, the agents' status shims and the
``manager`` address (the inbox while it reads covering or starting).

States: ``covering`` · ``starting`` (a new held tenure within the role's grace) · ``overdue`` (with the one reason: an
item left new past the role's ``nudge`` time, a batch due and not out, a ``wake`` duty not done ten minutes after it was
due, a holder its backend calls gone) · ``stopped`` (stood down, or nobody holds the role) · ``unknown`` (the keeper's
last pass is over five minutes old, or an adopted role never read). A store the keeper never ran on has no heartbeat:
its readings stand, and ``keeper()`` says so for the listings.

**The watch's coverage notices** (§16): the watch covers while its check-in is not late and the keeper runs. When that
changes, ``coverage_step`` (the keeper's) sends ONE notice to the primary at once, under a new revision (the text of the
host's old coverage notice); the primary acknowledges it with ``oc.sh standing ack REV`` (``acknowledge``). A handover
of the watch's holder that keeps it covering sends nothing: the role covers, not a session. An unacknowledged notice is
sent to a new primary too.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import time

from . import clock, queue
from .tenures import Tenure

STATES = ("covering", "starting", "overdue", "stopped", "unknown")
LATE_AFTER = clock.LATE_AFTER   # a due batch not out, or a wake duty not done, by this long reads overdue
STALE_AFTER = 5 * 60            # a keeper pass older than this makes every role read unknown (§13.2)
TABLE = "delivery table"        # the heartbeat's errors name the keeper's unreadable delivery table under this key, on
#                                 every pass until it restarts with one it reads (engine status prints it; check tells)
WORKFLOWY = "workflowy"         # ... and its passes not reaching Workflowy (the pass deadline) under this one, on both
#                                 beats from a pass that missed until one ends without a miss (check tells at 15 min)
COVERAGE_ROLE = "watch"         # the role whose coverage the primary is told about (it keeps its own check-in otherwise)
COVERAGE_SCHEMA_NAME = "seats.coverage"
COVERAGE_SCHEMA = (
    ("CREATE TABLE seats_coverage(role TEXT PRIMARY KEY, revision INTEGER NOT NULL, covering INTEGER NOT NULL, "
     "state TEXT, reason TEXT, changed_at REAL, owed INTEGER NOT NULL DEFAULT 0, acknowledged_by TEXT, "
     "acknowledged_at REAL, told TEXT)",),
)


@dataclass(frozen=True)
class Health:
    role: str
    state: str
    reason: str
    holder: Tenure | None = None
    facts: dict = field(default_factory=dict)   # open · unhandled · due_at · out · last_done_at · next_due_at · host · alive


def _hhmm(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M")


def _alive(session: str) -> tuple[bool | None, str]:
    from oc_standing import read_session
    seen = read_session(session, resumable=True)   # a message (the keeper's wake) resumes an ended Claude session
    return seen.alive, seen.reason


# @beacon[
#   id=engine-seats@keeper_beat,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The keeper's heartbeat as Seats reads it (engine_heartbeat, written by every pass): None when the keeper never ran on this store; its last pass's time, number and step errors otherwise (a delivery table the keeper could not read is one, under TABLE, on every pass until it restarts). A beat older than five minutes makes every role read unknown and oc.sh managers say so first.,
# ]
def keeper(store) -> dict | None:
    """The keeper's last heartbeat (``engine_heartbeat``), or None when it never ran on this store. Its ``errors``
    name each failing step; ``errors[TABLE]`` is the keeper's unreadable delivery table."""
    rows = store.read("SELECT * FROM engine_heartbeat WHERE id=1")
    if not rows:
        return None
    beat = dict(rows[0])
    beat["at"] = max(float(beat.get("started_at") or 0), float(beat.get("ended_at") or 0))
    beat["errors"] = json.loads(beat["errors"]) if beat.get("errors") else {}
    return beat


# @beacon[
#   id=engine-seats@health,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One reading per role (§16): unknown when the keeper's last pass is over five minutes old; else from the open tenure (an elected role's derived holder, the watch's being the inbox's while no page holds it), the queue (an item new past the nudge time, a batch due and not out), the wake duties (not done ten minutes after due) and, with check_host, the holder's liveness: covering · starting (within grace) · overdue (the one reason) · stopped · unknown. Feeds oc.sh managers, standing health, the App, the agents' status shims and the manager address.,
# ]
def health(seats, role: str, *, now: float | None = None, check_host: bool = True, alive=None) -> Health:
    """The role's one reading. ``alive(session) → (bool | None, why)`` replaces the backend read (tests)."""
    decl = seats.roles.role(role)
    now = time.time() if now is None else now
    holder = seats.holder(role)
    beat = keeper(seats.store)
    if beat is not None and now - beat["at"] > STALE_AFTER:
        return Health(role, "unknown", f"the engine's keeper has not run since {_hhmm(beat['at'])} UTC: nothing "
                                       f"wakes the {role}'s duties", holder, {"keeper_at": beat["at"]})
    if holder is None:
        if decl.how == "adopted":
            return Health(role, "unknown", f"no {role} has been adopted yet")
        if decl.how == "elected":
            from .roles import ELECT_FALLBACK
            return Health(role, "stopped", f"nobody holds the {role}: no page holds it and nobody holds the "
                                           f"{ELECT_FALLBACK.get(decl.elect, 'fallback role')}")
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
        facts.update(last_done_at=row.get("last_done_at"), next_due_at=row.get("due_at"), duty=duty.name)
        due = row.get("due_at")
        if late is None and due is not None and now > due + LATE_AFTER and (row.get("last_done_at") or 0) < due:
            late = f"its {duty.name} due {_hhmm(due)} UTC was missed by {(now - due) / 60:.0f} minutes"
    if holder.role != role:
        facts["through"] = holder.role   # an elected role held through its fallback (the watch through the inbox)
    if late is not None:
        state, reason = "overdue", late
    elif decl.how == "held" and now - holder.started_at <= (decl.grace or 0):
        state, reason = "starting", f"{holder.title} started {_hhmm(holder.started_at)} UTC"
    else:
        bits = [f"{holder.title} since {_hhmm(holder.started_at)} UTC"]
        if facts.get("due_at") is not None:
            bits.append(f"{facts['open']} waiting, batch due {_hhmm(facts['due_at'])} UTC")
        if facts.get("out"):
            bits.append(f"batch {facts['out']} out with the primary")
        if facts.get("next_due_at") is not None:
            bits.append(f"next {facts['duty']} {_hhmm(facts['next_due_at'])} UTC")
        state, reason = "covering", "; ".join(bits)
    if check_host:
        live, why = (alive or _alive)(holder.session)
        facts.update(host=why, alive=live)
        if live is False and state != "overdue":
            state, reason = "overdue", f"{why}: the keeper recovers a holder proved gone"
    return Health(role, state, reason, holder, facts)


# ---------------------------------------------------------------------------------------------- coverage notices

def _ensure_coverage(store) -> None:
    store.schema(COVERAGE_SCHEMA_NAME, COVERAGE_SCHEMA)


def coverage(store, role: str = COVERAGE_ROLE) -> dict | None:
    """The role's coverage record (revision, covering, owed, acknowledged_by, told {session: receipt}), or None."""
    _ensure_coverage(store)
    rows = store.read("SELECT * FROM seats_coverage WHERE role=?", (role,))
    if not rows:
        return None
    row = dict(rows[0])
    row["told"] = json.loads(row["told"]) if row.get("told") else {}
    return row


# @beacon[
#   id=engine-seats@coverage_step,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The keeper's coverage step (§16): the watch covers while its check-in is not late and the keeper runs; when that changes it opens a new revision and sends ONE notice to holder(primary) at once (WATCH COVERAGE NOTICE, the host's old text), owed until the primary acknowledges it (oc.sh standing ack REV), a new primary included. A handover that keeps the watch covering sends nothing.,
# ]
def coverage_step(seats, *, now: float, role: str = COVERAGE_ROLE) -> str | None:
    """One look at the role's coverage → what it recorded or sent, or None."""
    if role not in seats.roles.roles:
        return None
    store = seats.store
    reading = health(seats, role, now=now, check_host=False)
    covering = reading.state == "covering"
    row = coverage(store, role)
    did = None
    with store.write("seats") as tx:
        if row is None or bool(row["covering"]) != covering:
            revision = (row["revision"] + 1) if row else 1
            owed = row is not None or not covering   # a first look that finds it covering owes nobody anything
            tx.execute("INSERT INTO seats_coverage(role, revision, covering, state, reason, changed_at, owed, told) "
                       "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(role) DO UPDATE SET revision=excluded.revision, "
                       "covering=excluded.covering, state=excluded.state, reason=excluded.reason, "
                       "changed_at=excluded.changed_at, owed=excluded.owed, acknowledged_by=NULL, "
                       "acknowledged_at=NULL, told=excluded.told",
                       (role, revision, int(covering), reading.state, reading.reason, now, int(owed), "{}"))
            did = f"{role} coverage revision {revision}: {reading.state}"
        else:
            tx.execute("UPDATE seats_coverage SET state=?, reason=? WHERE role=?", (reading.state, reading.reason, role))
    row = coverage(store, role)
    primary = seats.holder("primary")
    if not row["owed"] or row["acknowledged_by"] or primary is None or primary.session in row["told"]:
        return did
    from .handover import STANDING_SENDER
    text = notice(row, reading)
    receipt = seats.door.send(primary.session, text, key=f"{role}:coverage:{row['revision']}:{primary.session}",
                              label=STANDING_SENDER, when="now")
    if receipt.state == "refused":
        return f"{did + '; ' if did else ''}its notice to {primary.title} waits: {receipt.detail[:100]}"
    told = {**row["told"], primary.session: receipt.state}
    with store.write("seats") as tx:
        tx.execute("UPDATE seats_coverage SET told=? WHERE role=?", (json.dumps(told, sort_keys=True), role))
    return f"{did + '; ' if did else ''}coverage notice {row['revision']} → {primary.title} ({receipt.state})"


def notice(row: dict, reading: Health) -> str:
    """The coverage notice's text (the host's WatchCoordination.message, now Seats')."""
    facts = reading.facts or {}
    holder = reading.holder
    who = (f"{holder.title}" + (" (the inbox, as no #mgr-watch page holds the watch)" if facts.get("through") else "")
           if holder else "nobody")
    last, nxt = facts.get("last_done_at"), facts.get("next_due_at")
    if row["covering"]:
        instruction = (f"The watch covers the check-in: the engine's keeper wakes {who} for it. Re-read current "
                       "coverage, then stop ONLY your own check-in and self-started quota timers (Claude TaskStop, "
                       "OpenCode your own background shell). Let a sweep already in progress finish; do not arm a "
                       "duplicate recurring loop.")
    else:
        instruction = ("No watch covers the check-in now. Re-read current coverage, check programs and the quota of "
                       "every subscription (oc.sh usage) NOW, and restore your own check-in and quota cadence while "
                       "needed. Never revive quota50.py.")
    return (f"WATCH COVERAGE NOTICE — factual coordination, not Dan and not a continuation of an old turn.\n"
            f"Revision {row['revision']}; the watch: {who}; health {reading.state}. Reason: {reading.reason}.\n"
            f"Last completed check-in: {_hhmm(last) + ' UTC' if last else 'none recorded'}; next due: "
            f"{_hhmm(nxt) + ' UTC' if nxt else 'not set'}.\n{instruction}\n"
            "Read bash scripts/oc.sh managers before acting; a stale notice is not an instruction to change timers "
            "blindly. After acting, acknowledge its CURRENT revision with bash scripts/oc.sh standing ack "
            f"{row['revision']}. Delivery is not proof of action. Never stop another session's timer. Account switching "
            "and program decisions stay with the primary. [ap:DRIVZS] [ap:XLM018]")


def acknowledge(seats, revision: int, *, session: str, now: float | None = None,
                role: str = COVERAGE_ROLE) -> dict:
    """``oc.sh standing ack REV``: the primary's acknowledgement of the current coverage revision → {acknowledged,
    reason, revision}. Only the primary's own session may acknowledge, and only the revision now current."""
    primary = seats.holder("primary")
    if primary is None or primary.session != session:
        raise clock.Refused(f"only the primary acknowledges coverage ({primary.title if primary else 'nobody'} holds "
                            "it); nothing changed")
    row = coverage(seats.store, role)
    if row is None or row["revision"] != revision:
        return {"acknowledged": False, "revision": row["revision"] if row else None,
                "reason": "the revision changed (or none was opened): read oc.sh managers again"}
    at = time.time() if now is None else now
    with seats.store.write("seats") as tx:
        tx.execute("UPDATE seats_coverage SET acknowledged_by=?, acknowledged_at=?, owed=0 WHERE role=?",
                   (session, at, role))
    return {"acknowledged": True, "revision": revision, "reason": "recorded"}
