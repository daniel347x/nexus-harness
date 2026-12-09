"""The role clock (spec [ap:D0GOY0] §13.1, §17): a duty's due time is a field of the role, never of a session, and the
keeper wakes whoever holds the role when it is due. No agent arms a timer for a role duty.

Table ``seats_duties`` (schema ``seats.duties``): role · duty · due_at · last_done_at · last_woken_at · woken_session ·
state · detail, one row per (role, duty). ``detail`` is a small JSON note beside the row (the batch window's reason, the
last wake's key), so a reading never reconstructs a due time from anything else (the stale "batch due 05:31" of
[ap:X6YKXD] came from such a reconstruction).

The keeper's two clock steps (the duty-kind registry, ``duties.step``):

- ``wake``: a ``wake`` duty due now is sent to the role's holder AT THAT MOMENT, through the Door, with the duty's text
  and the once-only key ``‹role›:‹duty›:‹due_at›``. A due time is woken once; if the role changes hands after the wake
  and before ``done``, the new holder is woken (``…@‹session›``); the same holder is reminded once ten minutes after its
  wake and then once a period, and woken again when its wake predates a reboot. A duty never set is first due one
  period after its holder started (never in the past).
- ``nudge``: while the role's queue holds an item still ``new`` past ``after``, the holder now is told which, once per
  ``after`` that the oldest has waited (the inbox's ``undisposed``: an item a retiring holder never saw reaches its
  successor this way).

``done(seats, role, duty, session=…, next_s=…)`` is how a holder says the work is complete (``oc.sh standing done watch
check-in``): the next due is the duty's ``every`` from now, or ``next_s`` (at most two hours). A session that does not
hold the role is refused (``Refused``, its line is the role's refusal, §14.3).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import time

from ..store import Store

SCHEMA_NAME = "seats.duties"
SCHEMA = (
    ("CREATE TABLE seats_duties(role TEXT NOT NULL, duty TEXT NOT NULL, due_at REAL, last_done_at REAL, "
     "last_woken_at REAL, woken_session TEXT, state TEXT, detail TEXT, PRIMARY KEY(role, duty))",
     "CREATE INDEX seats_duties_due ON seats_duties(due_at) WHERE due_at IS NOT NULL"),
)
FIELDS = ("due_at", "last_done_at", "last_woken_at", "woken_session", "state", "detail")
LATE_AFTER = 10 * 60      # a woken duty not done by then is reminded once (and health reads it overdue)
RETRY_AFTER = 30.0        # a wake or nudge the backend refused (a turn in progress) is tried again after this
MAX_NEXT = 2 * 3600       # done(next=) reaches at most two hours ahead


class Refused(PermissionError):
    """A duty verb from a session that does not hold the role: its refusal line; nothing changed."""


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def duty(store: Store, role: str, name: str) -> dict | None:
    """The (role, duty) row as a dict (``detail`` decoded), or None when it was never set."""
    ensure(store)
    rows = store.read("SELECT * FROM seats_duties WHERE role=? AND duty=?", (role, name))
    return _row(rows[0]) if rows else None


def write(tx, role: str, name: str, **fields) -> None:
    """Set some of a duty's fields inside an open ``seats`` write (``detail`` is a dict or None)."""
    unknown = sorted(set(fields) - set(FIELDS))
    if unknown:
        raise ValueError(f"seats_duties has no {', '.join(unknown)}")
    if "detail" in fields and fields["detail"] is not None:
        fields["detail"] = json.dumps(fields["detail"], ensure_ascii=False, sort_keys=True)
    tx.execute("INSERT INTO seats_duties(role, duty) VALUES (?,?) ON CONFLICT(role, duty) DO NOTHING", (role, name))
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        tx.execute(f"UPDATE seats_duties SET {sets} WHERE role=? AND duty=?", (*fields.values(), role, name))


def record_done(store: Store, role: str, name: str, *, next_at: float | None, now: float | None = None) -> dict:
    """A holder's report that the duty's work is complete, and when it is next due (its wake record cleared). → row."""
    ensure(store)
    at = time.time() if now is None else now
    with store.write("seats") as tx:
        write(tx, role, name, last_done_at=at, due_at=next_at, state="done", woken_session=None, detail=None)
    return duty(store, role, name)


# @beacon[
#   id=engine-seats@done,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh standing done ROLE DUTY [--next 15m] (§13.1): the holder's report that a wake duty's work is complete (the watch's check-in, the allocator's wake); the next due is the duty's every from now, or --next (at most two hours). A session that does not hold the role now is refused with the role's refusal line (You are retired: …) and nothing changes.,
# ]
def done(seats, role: str, name: str, *, session: str, next_s: float | None = None, now: float | None = None) -> dict:
    """Record ``role``'s duty ``name`` done by ``session``, its holder now → the duty's row."""
    decl = seats.roles.role(role)
    found = next((d for d in decl.duties if d.name == name), None)
    if found is None:
        names = ", ".join(d.name for d in decl.duties) or "none"
        raise ValueError(f"the {role} has no duty {name!r} (its duties: {names})")
    if found.kind != "wake":
        raise ValueError(f"the {role}'s {name} is a {found.kind} duty: the keeper runs it, nobody reports it done")
    hold = seats.holds(role, session)
    if not hold.ok:
        raise Refused(hold.refusal)
    step = found.every if next_s is None else float(next_s)
    if not 0 < step <= MAX_NEXT:
        raise ValueError("the next due is above 0 and at most two hours away")
    at = time.time() if now is None else now
    return record_done(seats.store, role, name, next_at=at + step, now=at)


# ---------------------------------------------------------------------------------------------- the keeper's steps

# @beacon[
#   id=engine-seats@wake,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The keeper's step for a wake duty (§13.1, symptom 4): when due, the duty's text goes to the role's holder AT THAT MOMENT through the Door (idle; once-only key role:duty:due_at), never to a session remembered at the last wake. Woken and not done: a new holder is woken again (…@session), the same one is reminded ten minutes after its wake and then once a period, and woken again when its wake predates the boot. A due wake whose key already reached a predecessor (the keeper stopped after the Door's outcome, before the duty row, and the role changed hands: address.elsewhere) wakes the holder now under …@session, never recording it woken from the predecessor's receipt. A duty never set is first due one period after its holder started.,
# ]
def wake(seats, role: str, duty_, *, now: float, boot_at: float | None = None, **_) -> str | None:
    """One pass of a ``wake`` duty → what it sent, or None."""
    holder = seats.holder(role)
    if holder is None:
        return None
    store = seats.store
    row = duty(store, role, duty_.name)
    if row is None or row.get("due_at") is None:
        first = max(float(holder.started_at) + duty_.every, now)
        with store.write("seats") as tx:
            write(tx, role, duty_.name, due_at=first, state="due")
        if first > now:
            return None
        row = duty(store, role, duty_.name)
    due = float(row["due_at"])
    detail = row.get("detail") or {}
    if now < due or now < float(detail.get("retry_at") or 0):
        return None
    base = f"{role}:{duty_.name}:{int(due)}"
    woken = row.get("woken_session") if row.get("state") == "woken" else None
    last = float(row.get("last_woken_at") or 0)
    again = 0
    if woken is None:
        key, text = base, duty_.text
        from .address import elsewhere
        if elsewhere(seats.door, base, holder.session) is not None:   # a wake that reached a predecessor before the
            key = f"{base}@{holder.session}"                          # duty row could say so: the holder now's own
    elif woken != holder.session:
        key, text = f"{base}@{holder.session}", duty_.text
    elif boot_at is not None and last < boot_at:
        key, text = f"{base}:boot{int(boot_at)}", duty_.text
    else:
        again = int(detail.get("again") or 0)
        if now < last + (LATE_AFTER if again == 0 else duty_.every):
            return None
        again += 1
        key = f"{base}:again{again}@{holder.session}"
        text = f"{duty_.text} (Reminder: it was due {_hhmm(due)} UTC and is not done yet.)"
    return _send(seats, role, duty_.name, holder, key, text, now=now, woken=True, again=again)


# @beacon[
#   id=engine-seats@retry_arrivals,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Retry inbox arrivals whose initial idle-only send hit a busy holder (arrival_retry on state=='new' items): sends through the Door to the role's holder NOW at RETRY_AFTER (30 s) intervals under role:arrive:N@holder.session, clears arrival_retry once delivered/pending/uncertain, and skips items already disposed of.,
# ]
def retry_arrivals(seats, role: str, *, now: float) -> str | None:
    """Retry any ``new`` queue item queued behind a busy-holder refusal, targeting the role's current holder."""
    holder = seats.holder(role)
    if holder is None:
        return None
    from . import queue
    doc = queue.read(seats.store, role)
    due_items = [
        item for item in sorted((doc.get("items") or {}).values(), key=lambda i: int(i.get("n") or 0))
        if item.get("state") == "new" and isinstance(item.get("arrival_retry"), dict)
        and now >= float(item["arrival_retry"].get("retry_at") or 0)
    ]
    if not due_items:
        return None
    notes: list[str] = []
    for item in due_items:
        n = int(item["n"])
        retry = item["arrival_retry"]
        body = retry.get("body")
        label = retry.get("label")
        if not isinstance(body, str) or not body.strip() or not label:
            with queue.edit(seats.store, role) as d:
                cur = (d.get("items") or {}).get(str(n))
                if cur:
                    cur.pop("arrival_retry", None)
            continue
        key = f"{role}:arrive:{n}@{holder.session}"
        receipt = seats.door.send(holder.session, body, key=key, label=label, when="idle")
        with queue.edit(seats.store, role) as d:
            cur = (d.get("items") or {}).get(str(n))
            if not cur or cur.get("state") != "new" or not isinstance(cur.get("arrival_retry"), dict):
                continue
            if receipt.state == "refused":
                cur["arrival_retry"]["retry_at"] = now + RETRY_AFTER
                cur["arrival_retry"]["reason"] = receipt.detail
                notes.append(f"{role}:arrive 📥{n} for {holder.title} waits: {receipt.detail[:120]}")
            else:
                cur.pop("arrival_retry", None)
                cur["session"] = holder.session
                if receipt.message_id:
                    cur["message_id"] = receipt.message_id
                notes.append(f"{role}:arrive 📥{n} → {holder.title} ({receipt.state})")
    return "; ".join(notes) or None


# @beacon[
#   id=engine-seats@nudge,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The keeper's step for a nudge duty (§12.1, §13.3, Amendment B): first retries any new queue item waiting on a busy-holder arrival retry (retry_arrivals, every RETRY_AFTER 30 s), then while the role's queue holds items still new past after (the inbox's undisposed, 20 minutes), its holder NOW is told which (📥N and since when), once per after that the oldest has waited, so an item a retiring holder never saw reaches its successor; past twice that the batch carries it as not seen by the inbox. A watch item a rule already ended (its default's how is None) is skipped: it stays in the queue and never nudges futilely; an inbox item carries no default key, so no inbox item is ever skipped.,
# ]
def nudge(seats, role: str, duty_, *, now: float, **_) -> str | None:
    """One pass of a ``nudge`` duty → what it sent, or None."""
    holder = seats.holder(role)
    if holder is None:
        return None
    retried = retry_arrivals(seats, role, now=now)
    from . import queue
    stale = queue.unseen(queue.read(seats.store, role), older_than=duty_.after, now=now)
    stale = [e for e in stale if not ("default" in e and (e["default"] or {}).get("how") is None)]
    if not stale:
        return retried
    first = stale[0]
    waited = int((now - float(first["at"])) // duty_.after)
    key = f"{role}:{duty_.name}:{first['n']}:{waited}@{holder.session}"
    detail = (duty(seats.store, role, duty_.name) or {}).get("detail") or {}
    if detail.get("sent") == key or now < float(detail.get("retry_at") or 0):
        return retried
    shown = ", ".join(f"📥{i['n']}" for i in stale[:8]) + (f" and {len(stale) - 8} more" if len(stale) > 8 else "")
    text = (f"{len(stale)} item{'' if len(stale) == 1 else 's'} in the {role}'s queue wait{'s' if len(stale) == 1 else ''}"
            f" for your disposition, the oldest since {_hhmm(first['at'])} UTC: {shown}. Give each one its "
            "disposition now.")
    nudged = _send(seats, role, duty_.name, holder, key, text, now=now, woken=False)
    return "; ".join(filter(None, (retried, nudged))) or None


def _send(seats, role, name, holder, key, text, *, now, woken: bool, again: int = 0) -> str:
    from .handover import STANDING_SENDER
    receipt = seats.door.send(holder.session, text, key=key, label=STANDING_SENDER, when="idle")
    with seats.store.write("seats") as tx:
        if receipt.state == "refused":
            row = tx.execute("SELECT detail FROM seats_duties WHERE role=? AND duty=?", (role, name)).fetchone()
            detail = json.loads(row["detail"]) if row and row["detail"] else {}
            write(tx, role, name, detail={**detail, "retry_at": now + RETRY_AFTER})
            return f"{role}:{name} for {holder.title} waits: {receipt.detail[:120]}"
        fields = {"detail": {"sent": key, "again": again, "receipt": receipt.state}}
        if woken:
            fields.update(state="woken", woken_session=holder.session, last_woken_at=now)
        write(tx, role, name, **fields)
    return f"{role}:{name} → {holder.title} ({receipt.state})"


def _hhmm(ts) -> str:
    return datetime.fromtimestamp(float(ts or 0), timezone.utc).strftime("%H:%M")


def _row(row) -> dict:
    out = {k: row[k] for k in row.keys()}
    out["detail"] = json.loads(out["detail"]) if out.get("detail") else None
    return out
