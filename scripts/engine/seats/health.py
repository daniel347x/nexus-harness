"""One health reading per role (spec [ap:D0GOY0] §13.2, §16), from the store: the keeper's heartbeat, the open tenure
(an elected role's derived holder included), the role's queue and duty rows, and the holder's liveness. The same reading
answers ``oc.sh standing health``, ``oc.sh managers``, the App's Standing agents list, the agents' status shims and the
``manager`` address (the inbox while it reads covering or starting).

States: ``covering`` · ``starting`` (a new held tenure within the role's grace) · ``overdue`` (with the one reason: an
item left new past the role's ``nudge`` time, a batch due and not out, a ``wake`` duty not done ten minutes after it was
due, a holder its backend calls gone or its index calls ended) · ``stopped`` (stood down, or nobody holds the role) ·
``unknown`` (the keeper never ran on this store or its last pass is over five minutes old, a ``wake`` duty's due time is
missing past its initial period, or the holder's liveness is unread). Coverage is the check-in, not the queue: a
``nudge`` duty declared ``gates_coverage = false`` (the watch's items) keeps its backlog out of the reading. Holder
liveness arrives through the injected ``holder_live`` (the index's read-only reading, never a host call): an ended
holder reads ``overdue`` and an unread one ``unknown`` on the first reading, with no debounce.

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
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read one role's tenure, queue and duty health, fail-closed: never-run or stale keeper heartbeat, a missing wake due time past its initial period, or an injected holder-liveness reading of ended (overdue) or unread (unknown) all stop coverage on the first reading. Explicit check_host reads that holder's shared lifecycle even while idle, and an unread host reading is unknown; the keeper coverage step disables host checks. A nudge duty declared gates_coverage false keeps its backlog out of the reading. Return covering, starting, overdue, stopped or unknown for standing displays and routing.,
# ]
def health(seats, role: str, *, now: float | None = None, check_host: bool = True, alive=None,
           holder_live=None) -> Health:
    """The role's one reading. ``alive(session) → (bool | None, why)`` replaces the backend read (tests);
    ``holder_live(session) → bool | None`` is the injected read-only index reading (never a host call)."""
    decl = seats.roles.role(role)
    now = time.time() if now is None else now
    holder = seats.holder(role)
    beat = keeper(seats.store)
    if beat is None:
        return Health(role, "unknown", "the engine's keeper has not recorded a heartbeat yet", holder, {})
    if now - beat["at"] > STALE_AFTER:
        return Health(role, "unknown", f"the engine's keeper has not run since {_hhmm(beat['at'])} UTC: nothing "
                                       f"wakes the {role}'s duties", holder, {"keeper_at": beat["at"]})
    if holder is None:
        if decl.how == "adopted":
            return Health(role, "unknown", f"no {role} has been adopted yet")
        if decl.how == "elected":
            from .roles import ELECT_FALLBACK
            return Health(role, "stopped", f"nobody holds the {role}: no page holds it and nobody holds the "
                                           f"{ELECT_FALLBACK.get(decl.elect, 'fallback role')}")
        last = seats.store.read("SELECT * FROM seats_tenures WHERE scope='' AND role=? "
                                "ORDER BY number DESC, sub_ordinal DESC LIMIT 1", (role,))
        if last and last[0]["ending"] == "stood_down":
            return Health(role, "stopped", f"{last[0]['title']} stood down {_hhmm(last[0]['ended_at'])} UTC")
        return Health(role, "stopped", f"nobody holds the {role}")
    facts: dict = {}
    if holder.role != role:
        facts["through"] = holder.role   # an elected role held through its fallback (the watch through the inbox)
    if holder_live is not None:
        try:
            live = holder_live(holder.session)
        except Exception:  # noqa: BLE001 — unreadable callback fails closed
            live = None
        facts["alive"] = live
        if live is False:
            return Health(role, "overdue", "holder session has ended", holder, facts)
        if live is None:
            return Health(role, "unknown", "holder liveness unread or unindexed", holder, facts)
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
        if nudge is not None and nudge.after and nudge.gates_coverage:
            stale = [i for i in items if i["state"] == "new" and now - float(i.get("at") or now) > nudge.after]
            if stale:
                first = stale[0]
                late = (f"item {first['n']} from {first.get('sender') or '?'} waits for its disposition since "
                        f"{_hhmm(first['at'])} UTC")
        if late is None and "batch" in kinds and due is not None and now > due + LATE_AFTER and not out:
            late = f"a batch due {_hhmm(due)} UTC has not gone out"
    missing_wake = None
    for duty in decl.duties:
        if duty.kind != "wake":
            continue
        row = clock.duty(seats.store, role, duty.name) or {}
        facts.update(last_done_at=row.get("last_done_at"), next_due_at=row.get("due_at"), duty=duty.name)
        due = row.get("due_at")
        if due is None:
            if missing_wake is None and duty.every and now > float(holder.started_at) + duty.every + LATE_AFTER:
                missing_wake = f"duty {duty.name} due_at missing past initial period"
        elif late is None and now > due + LATE_AFTER and (row.get("last_done_at") or 0) < due:
            late = f"its {duty.name} due {_hhmm(due)} UTC was missed by {(now - due) / 60:.0f} minutes"
    if late is not None:
        state, reason = "overdue", late
    elif missing_wake is not None:
        state, reason = "unknown", missing_wake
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
        elif live is None and state not in ("overdue", "unknown"):
            state, reason = "unknown", f"{why}: holder liveness unreadable"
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
#   comment=The keeper's coverage step (§16, Amendment B): the watch covers while its check-in is not late, the keeper runs, and the holder's injected index liveness reads live; an ended holder reads overdue and an unread one unknown on the first pass. When coverage changes it opens a new revision and sends ONE notice to holder(primary) at once (WATCH COVERAGE NOTICE, the host's old text), owed until the primary acknowledges it (oc.sh standing ack REV), a new primary included. A handover that keeps the watch covering sends nothing. The check-in, never the item queue, is the coverage signal; zero host RPC on this path.,
# ]
def coverage_step(seats, *, now: float, role: str = COVERAGE_ROLE, holder_live=None) -> str | None:
    """One look at the role's coverage → what it recorded or sent, or None."""
    if role not in seats.roles.roles:
        return None
    store = seats.store
    reading = health(seats, role, now=now, check_host=False, holder_live=holder_live)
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
    mail = _live_mail(seats)   # W2-B WO-5: pre-cutover the revision stays owed (told '{}') and no Mail row is written
    if mail is None:
        return did
    text = notice(row, reading)
    message = mail.send(key=f"{role}:coverage:{row['revision']}:{primary.session}", kind="notice",
                        when="now", sender="engine", recipient="role:primary", body=text,
                        authority="system", sender_actor="engine", sender_class="system",
                        author_kind="system_notice", wake_landed=False)
    told = {**row["told"], primary.session: message["state"]}
    with store.write("seats") as tx:
        tx.execute("UPDATE seats_coverage SET told=? WHERE role=?", (json.dumps(told, sort_keys=True), role))
    return f"{did + '; ' if did else ''}coverage notice {row['revision']} → {primary.title} ({message['state']})"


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


def _mail(seats):
    """The injected Mail every migrated Seats sender uses; never an import of the mailbox in this package."""
    mail = getattr(seats, "mail", None)
    if mail is None:
        raise RuntimeError("Seats.mail is not wired")
    return mail


def _live_mail(seats):
    """That Mail once ``require_live()`` has passed, else ``None`` pre-cutover (``MailNotLive``, recognised by type
    name so this package never imports ``engine.msg``): the coverage step then sends nothing and leaves it owed."""
    mail = _mail(seats)
    try:
        mail.require_live()
    except Exception as error:  # noqa: BLE001 — the one fail-closed case is MailNotLive; anything else re-raises
        if type(error).__name__ == "MailNotLive":
            return None
        raise
    return mail
