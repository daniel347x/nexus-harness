"""The existing watch role's item duty (P3 [ap:Y1I5DT] §4.5 to §4.8, E2).

Every producer uses one key index in the role queue. Dispositions are this queue's facts, never written back to a
host. An indexed key stays admitted while disposed; only its producer clearing the cause removes the key.
"""
from __future__ import annotations

import copy
import json
import time

from session_card import decider

from . import queue
from .clock import Refused

ROLE = "watch"
DAY = 86400
TERM = 7 * DAY
SOURCES = ("card", "program_core", "census")
DISPOSITIONS = ("close", "stay", "dan", "release", "steer", "todo")
# The operator gate refuses unknown work, runtime turns and schedules even on a completed job. Those defaults
# explicitly force; never_started and class_unknown are accepted by the operator gate without force.
DEFAULTS = {
    "work_unknown": {"how": "close", "force": True},
    "self_started_turn": {"how": "close", "force": True},
    "schedule": {"how": "close", "force": True},
    "schedule_unknown": {"how": "close", "force": True},
    "never_started": {"how": "close", "force": False},
    "class_unknown": {"how": "close", "force": False},
    "owner_uncertain": {"how": "dan"},
    "close_stuck": {"how": "dan"},
    "release_stuck": {"how": "dan"},
    "defunct_child": {"how": "dan"},
    "orphan_descendant": {"how": "dan"},
    "work_cut_by_close": {"how": "steer"},
    "hold_orphaned": {"how": "release"},
    "socket_unresolved": {"how": "close", "force": False},
    "envelope_unreviewed": {"how": "todo"},
}
INTAKE_CURSOR = "meta:cards"   # the watch owner commits this cursor with the items each Meta page projected


class ActFailed(RuntimeError):
    """The owner refused the act: no disposition was recorded."""

    def __init__(self, answer):
        self.answer = answer
        self.code = answer.get("code") or "unanswered"
        self.exit_code = int(answer.get("exit") or (8 if self.code in ("not_advertised", "unanswered") else 1))
        super().__init__(answer.get("reason") or answer.get("error") or self.code)


def key_text(key: list) -> str:
    """The index's JSON array. Census generations are opaque JSON scalars, not session generation numbers."""
    if not isinstance(key, list) or len(key) != 3:
        raise ValueError("an item key is [subject, generation, reason]")
    if isinstance(key[1], (dict, list)):
        raise ValueError("an item key's generation is a scalar or null")
    return json.dumps(key, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def default_for(item: dict, *, source: str) -> dict:
    """P3 §4.6's default, from typed identity and the program's status, or the census line's first move."""
    reason = item["reason"]
    detail = item.get("detail") or {}
    subject = item["key"][0]
    if source == "census":
        # The census producer sets this explicit seam after the destination declares arrival. There is no arrival
        # registry or state reader here (Conductor ruling [ap:LRNY1P]); non-boolean values do not refuse the item.
        if str(subject).startswith("workflowy") or detail.get("after_arrival") is True:
            return {"how": "dan"}
        return {"how": "steer", "target": detail["owner"]} if detail.get("owner") else {"how": "dan"}
    base = reason.split(":", 1)[0]
    default = copy.deepcopy(DEFAULTS.get(base, {"how": "dan"}))
    if base in ("work_unknown", "self_started_turn", "schedule", "schedule_unknown", "never_started", "class_unknown"):
        if detail.get("class") != "job" or (detail.get("program") and
                                            detail.get("program_status") not in ("done", "sealed")):
            return {"how": "dan"}
    if base == "socket_unresolved" and detail.get("class") != "job":
        return {"how": "dan"}
    return default


def prepare_intake(store) -> None:
    """Prepare the watch owner's queue schema before a producer reads its intake state."""
    queue.ensure(store)


def finding(store, key: str) -> dict:
    """One prepared watch intake record, or an empty record, without exposing the queue's table to its producer."""
    rows = store.read("SELECT body FROM seats_findings WHERE role=? AND key=?", (ROLE, key))
    return json.loads(rows[0]["body"]) if rows else {}


def finding_keys(store, prefix: str) -> list[str]:
    """The producer's pending record keys, without decoding bodies the caller may not need."""
    return [row["key"] for row in
            store.read("SELECT key FROM seats_findings WHERE role=? AND key LIKE ?", (ROLE, prefix + "%"))]


def findings(store, prefix: str) -> dict[str, dict]:
    """The watch's existing intake records under one producer prefix, in the store's order."""
    return {row["key"]: json.loads(row["body"]) for row in
            store.read("SELECT key, body FROM seats_findings WHERE role=? AND key LIKE ?", (ROLE, prefix + "%"))}


# @beacon[
#   id=engine-watch@record_finding,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=The watch owner records or removes its intake memory in a seats transaction. Meta supplies observations but never writes the role's table; the existing timestamps, keys and housekeeping behavior stay unchanged.,
# ]
def record_finding(store, key: str, body: dict | None, *, at: float) -> None:
    """Keep the producer's existing intake record under the watch owner, with its original timestamp semantics."""
    with store.write("seats") as tx:
        if body:
            body = {**body, "at": at}
            tx.execute("INSERT INTO seats_findings(role, key, body) VALUES (?,?,?) ON CONFLICT(role, key) "
                       "DO UPDATE SET body=excluded.body", (ROLE, key, json.dumps(body, sort_keys=True)))
        else:
            tx.execute("DELETE FROM seats_findings WHERE role=? AND key=?", (ROLE, key))


def intake_cursor(store) -> dict:
    """The watch owner's committed Meta-page cursor."""
    return finding(store, INTAKE_CURSOR)


# @beacon[
#   id=engine-watch@intake_page,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=The watch owner applies one committed Meta page and its intake cursor in one seats transaction. The producer projects each row through the existing watch operations; a projection failure rolls back both items and cursor, so the next pass replays without losing or duplicating a cause.,
# ]
def intake_page(store, page: dict, project, *, at: float) -> dict:
    """Own the page's transaction and cursor; the injected producer keeps the source projection, not the writes."""
    with store.write("seats"):
        for row in page["rows"]:
            project(row)
        cursor = {"identity": page["identity"], "version": page["version"]}
        record_finding(store, INTAKE_CURSOR, cursor, at=at)
    return cursor


# @beacon[
#   id=engine-watch@reaping,
#   slice_labels=opc-engine,opc-watch-items,opc-program-core,
#   kind=ast,
#   comment=The watch owner's read-only reaping counts for Meta: open items and oldest current age, including before queue schema installation. Keep the existing queue age and reopened_at semantics; no host call and no producer-side table read.,
# ]
def reaping(store, *, at: float) -> dict:
    """The watch queue's open count and oldest current age, read-only even before its schema is installed."""
    rows = store.read("SELECT body FROM seats_items WHERE role=? AND state='new'", (ROLE,)) \
        if store.read("SELECT name FROM sqlite_master WHERE type='table' AND name='seats_items'") else []
    opened = [json.loads(row["body"]) for row in rows]
    ages = [max(0.0, at - float(entry.get("reopened_at", entry["item"]["raised_at"]))) for entry in opened]
    return {"items_open": len(opened), "oldest_item_s": max(ages) if ages else None}


# @beacon[
#   id=engine-watch@raise_item,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Admit a watch item and its JSON key in one seats transaction; an already indexed key returns its existing number with no write, including after disposition. Census generations are opaque scalars and census reasons are not session codes.,
# ]
def raise_item(store, item: dict, *, source: str) -> int:
    """Admit once per open key, through ``queue.admit``; the key and the row commit or roll back together."""
    if source not in SOURCES:
        raise ValueError(f"an item's source is one of {', '.join(SOURCES)}")
    key = key_text(item["key"])
    queue.ensure(store)
    with store.write("seats") as tx:
        known = tx.execute("SELECT n FROM seats_item_keys WHERE role=? AND key=?", (ROLE, key)).fetchone()
        if known is not None:
            return int(known["n"])
        entry = copy.deepcopy(item)
        entry.setdefault("disposed", None)
        entry.setdefault("detail", None)
        n = queue.admit(store, ROLE, {"state": "new", "item": entry, "default": default_for(entry, source=source),
                                     "source": source, "cleared_at": None}, now=float(entry["raised_at"]))
        tx.execute("INSERT INTO seats_item_keys(role, key, n) VALUES (?,?,?)", (ROLE, key, n))
        return n


# @beacon[
#   id=engine-watch@clear_item,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=End a watch cause: record cleared_at, settle a still-new item and remove its key in one seats transaction, preserving the seat's disposition. A returning cause gets a new queue number.,
# ]
def clear_item(store, key: list, *, at: float) -> int | None:
    """Clear only an indexed cause. A cleared key can be admitted again, as a new row."""
    key = key_text(key)
    queue.ensure(store)
    with store.write("seats") as tx:
        known = tx.execute("SELECT n FROM seats_item_keys WHERE role=? AND key=?", (ROLE, key)).fetchone()
        if known is None:
            return None
        n = int(known["n"])
        with queue.edit(store, ROLE) as doc:
            entry = doc["items"][str(n)]
            entry["cleared_at"] = at
            if entry["state"] == "new":
                entry.update(state="settled", settled_at=at)
        tx.execute("DELETE FROM seats_item_keys WHERE role=? AND key=?", (ROLE, key))
        return n


# @beacon[
#   id=engine-watch@dispose,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Record the watch queue's disposition with its typed decider and settle the row, never the host's item. The cause's key stays indexed, so a repeated card cannot raise it again; replacing an earlier disposition retains its history.,
# ]
def dispose(store, n: int, *, by: dict, how: str, at: float) -> dict:
    """The queue's disposition only. The acting verb calls this after its owner's act succeeds."""
    with queue.edit(store, ROLE) as doc:
        entry = doc["items"].get(str(n))
        if entry is None:
            raise ValueError(f"the watch queue has no item {n}")
        old = entry["item"].get("disposed")
        if old:
            entry.setdefault("disposed_history", []).append(copy.deepcopy(old))
        entry["item"]["disposed"] = {"by": dict(by), "how": how, "at": at}
        entry.update(state="settled", settled_at=at)
        return copy.deepcopy(entry)


def indexed(store, *, source: str | None = None, subject=None) -> list[dict]:
    """The indexed rows, including disposed ones, from one queue snapshot."""
    queue.ensure(store)
    rows = store.read("SELECT i.body FROM seats_item_keys k JOIN seats_items i ON i.role=k.role AND i.n=k.n "
                      "WHERE k.role=? ORDER BY k.n", (ROLE,))
    found = [json.loads(r["body"]) for r in rows]
    return [r for r in found if (source is None or r["source"] == source)
            and (subject is None or r["item"]["key"][0] == subject)]


def reconcile(store, subject, items, *, source: str, at: float, reasons=None) -> None:
    """One producer's current open causes for a subject, clearing only its own keys (and optional reason subset)."""
    opened = [i for i in items if i.get("disposed") is None]
    wanted = {key_text(i["key"]) for i in opened}
    with store.write("seats"):
        for old in indexed(store, source=source, subject=subject):
            if reasons is not None and old["item"]["reason"] not in reasons:
                continue
            if key_text(old["item"]["key"]) not in wanted:
                clear_item(store, old["item"]["key"], at=at)
        for entry in opened:
            raise_item(store, entry, source=source)


# @beacon[
#   id=engine-watch@reopen,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Reopen an indexed cause when its disposition's term ends: stay at expiry or the card's early hold release, dan/steer/todo after seven days. Reset the queue's nudge and 24-hour age to reopened_at while keeping the old disposition as history; a cleared cause never reopens.,
# ]
def reopen(store, cards: dict, *, at: float) -> list[int]:
    """Reopen only settled, still-indexed causes whose term has ended. Missing card evidence decides no early release."""
    reopened = []
    with store.write("seats"):
        for entry in indexed(store):
            disposed = entry["item"].get("disposed")
            if entry["state"] != "settled" or not disposed:
                continue
            how = disposed.get("how")
            ended = how in ("dan", "steer", "todo") and at >= float(disposed["at"]) + TERM
            if how == "stay":
                expiry = entry.get("until")
                ended = expiry is not None and at >= float(expiry)
                card = cards.get(entry["item"]["key"][0])
                if card is not None:
                    ended = ended or not any(h.get("ref") == f"item:{entry['n']}" and h.get("released") is None
                                             for h in card.get("holds") or ())
            if ended:
                with queue.edit(store, ROLE) as doc:
                    doc["items"][str(entry["n"])].update(state="new", reopened_at=at, at=at)
                reopened.append(entry["n"])
    return reopened


def _item_words(entry: dict) -> str:
    item = entry["item"]
    subject, generation, reason = item["key"]
    detail = json.dumps(item.get("detail") or {}, ensure_ascii=False, sort_keys=True)
    return (f"Watch item {entry['n']} (watch-item:{key_text(item['key'])}): {subject}, generation {generation}, {reason}. "
            f"Raised at {item['raised_at']}. Detail: {detail}. "
            "The watch seat asks Dan to decide this item.")


def _dan(seats, entry: dict):
    # Conductor ruling [ap:38FV1L]: use the one classifying ingress, not an unclassed Seats.deliver("manager").
    import oc_inbox_agent
    from .handover import STANDING_SENDER
    detail = entry["item"].get("detail") or {}
    return oc_inbox_agent.alert(_item_words(entry), kind="watch-item", program=detail.get("program"),
                                sender=STANDING_SENDER)


# @beacon[
#   id=engine-watch@act,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=The watch holder's disposition verb: Seats.holds supplies the existing refusal; close, stays hold and release route through seat_turn with watch_seat item:N attribution, dan is the classed batch card, steer/todo record the seat's own cited act. A failed owner act records no disposition; force and departures require why as P3 specifies.,
# ]
def act(seats, n: int, *, session: str, how: str, at: float | None = None,
        until: float | None = None, force: bool = False, why: str | None = None) -> dict:
    """Perform one specified disposition, then record it. No host binding is passed by a watch verb."""
    held = seats.holds(ROLE, session)
    if not held.ok:
        raise Refused(held.refusal)
    entry = queue.read(seats.store, ROLE)["items"].get(str(n))
    if entry is None:
        raise ValueError(f"the watch queue has no item {n}")
    default = entry["default"]
    how = default["how"] if how == "default" else how
    if how not in DISPOSITIONS:
        raise ValueError(f"an item's disposition is one of {', '.join(DISPOSITIONS)}")
    if force and not why:
        raise ValueError("--force needs --why")
    if how != default["how"] and not why:
        raise ValueError("departing from the default disposition needs --why")
    if how in ("steer", "todo") and not why:
        raise ValueError(f"--as {how} needs --why naming the steer or to-do")
    if how == "stay" and until is None:
        raise ValueError("--as stay needs --until")
    at = time.time() if at is None else at
    subject = entry["item"]["key"][0]
    by = decider("watch_seat", f"item:{n}")
    import seat_turn
    if how == "close":
        asked = seat_turn.close(subject, by, force=bool(force or (default.get("force") if default["how"] == how else False)))
        if not asked.get("ok"):
            raise ActFailed(asked)
    elif how == "stay":
        asked = seat_turn.hold(subject, "stays", f"item:{n}", expiry=until)
        if not asked.get("ok"):
            raise ActFailed(asked)
    elif how == "release":
        detail = entry["item"].get("detail") or {}
        refs = [h["ref"] for h in detail.get("holds") or () if h.get("ref") is not None]
        if not refs and detail.get("ref") is not None:
            refs = [detail["ref"]]
        for ref in dict.fromkeys(refs):
            asked = seat_turn.release(subject, ref, by)
            if not asked.get("ok"):
                raise ActFailed(asked)
    elif how == "dan":
        if entry["state"] == "settled" and (entry["item"].get("disposed") or {}).get("how") == "dan":
            return entry
        _dan(seats, entry)
    with seats.store.write("seats"):
        with queue.edit(seats.store, ROLE) as doc:
            current = doc["items"][str(n)]
            if how == "stay":
                current["until"] = until
            if why:
                current["why"] = why
        return dispose(seats.store, n, by=by, how=how, at=at)


# @beacon[
#   id=engine-watch@escalate,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Each keeper pass, send still-new watch items aged 24 hours by the same classed Dan card path, then dispose them with keeper, undisposed:24h and attested false. Reopened items count from their new term; failed delivery leaves the item new for the next pass.,
# ]
def escalate(seats, *, at: float) -> list[int]:
    """The 24-hour rule, run by ``Seats.step`` independently of its declared duty kinds."""
    sent = []
    for entry in queue.open_items(queue.read(seats.store, ROLE)):
        since = entry.get("reopened_at", entry["item"]["raised_at"])
        if entry["state"] != "new" or at < float(since) + DAY:
            continue
        _dan(seats, entry)
        dispose(seats.store, entry["n"], by=decider("keeper", "undisposed:24h"), how="dan", at=at)
        sent.append(entry["n"])
    return sent
