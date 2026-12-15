"""The existing watch role's item duty (P3 [ap:Y1I5DT] §4.5 to §4.8, E2; rev 2.5).

Every producer uses one key index in the role queue. Dispositions are this queue's facts, never written back to a
host. An indexed key stays admitted while disposed; only its producer clearing the cause removes the key.

Rev 2.5 (DECISION [ap:GMDYNE]): a row's default is judged again from Meta's facts (``judge``, L4). ``owner`` hands an
item to its session's nearest live owner (``owner_of``) through the classed ingress, never ``Seats.deliver``: one
injected-Mail notice to a Conductor (W2-B P7), ``oc_inbox_agent.alert`` to the Manager on duty or the Desk. The keeper's
24-hour step (``escalate``) goes to that owner, releases an orphaned hold itself, and an OpenCode item ends by OpenCode's
own abort, the keeper's at its deadline (``final_abort``): every item ends.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import re
import time

from session_card import DIAG_CODES, decider

from . import queue
from .clock import Refused

ROLE = "watch"
DAY = 86400
TERM = 7 * DAY
FINAL_S = 2 * DAY   # part 2 §4.1's final bound (its §3.3 FINAL_S): 48 h with no native boundary
SOURCES = ("card", "program_core", "census")
DISPOSITIONS = ("close", "stay", "dan", "owner", "release", "steer", "todo")
TERMED = ("dan", "owner", "steer", "todo")   # §4.5: seven days while the cause stays open (owner's term is dan's)
# §4.6: once, with no term: no live session to come back to, or a cause only the kernel or a restart ends
NO_TERM = ("class_unknown", "work_cut_by_close", "envelope_unreviewed", "close_stuck", "release_stuck")
# §4.6's first two rows: close for a job of a done or sealed program or of none, else the session's owner. Forced where
# the operator gate refuses (part 2 §4.8.1): an advisory and a collection refusal bind the collector only.
FORCED = {"self_started_turn": True, "schedule": True,
          "schedule_unknown": True, "never_started": False, "collection_refused": False}
STUCK = (*FORCED, "collection_blocked", "work_unknown", "owner_uncertain")
OPENCODE_ITEMS = ("never_started",)   # Program Core's own OpenCode items (§4.7); work_unknown is never auto-aborted
# The rest of §4.6's table: reasons whose default no session fact moves (None: no default, it ends by part 2's rule)
DEFAULTS = {
    "class_unknown": {"how": "todo"},
    "close_stuck": {"how": "dan"},
    "release_stuck": {"how": "dan"},
    "defunct_child": {"how": None},
    "orphan_descendant": {"how": None},
    "work_cut_by_close": {"how": "steer"},
    "hold_orphaned": {"how": "release"},
    "envelope_unreviewed": {"how": "todo"},
}
# Meta's facts a judgment compares (``judge``); the deadline's inputs are refreshed at a reopen, the 24-hour step and
# a passed deadline, so a busy session's boundary never rewrites its row each pass
JUDGED = ("class", "program", "program_status", "version", "conductor", "conductor_live", "held", "frontend",
          "lock_holders")
TO_WORDS = {"conductor": "its program's Conductor", "manager": "the Manager on duty",
            "desk": "the Desk, acting for Dan (else Dan)"}
INTAKE_CURSOR = "meta:cards"   # the watch owner commits this cursor with the items each Meta page projected
# Census lines carry their own opaque reason codes (not session diagnostics): a card/program_core item validates its
# structured code against session_card.DIAG_CODES, and these are the non-session codes a watch cause may use.
WATCH_ITEM_KINDS = frozenset({"unaccounted", "abandoned_run"})
_SESSION = re.compile(r"(?:cc-|agy-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_\w+")


class ActFailed(RuntimeError):
    """The owner refused the act: no disposition was recorded."""

    def __init__(self, answer):
        self.answer = answer
        self.code = answer.get("code") or "unanswered"
        self.exit_code = int(answer.get("exit") or (8 if self.code in ("not_advertised", "unanswered") else 1))
        super().__init__(answer.get("reason") or answer.get("error") or self.code)


def key_text(key: list) -> str:
    """The index's JSON array. Census generations are opaque JSON scalars, not session generation numbers. The
    third slot is a reason object, so ``sort_keys`` canonicalizes its key order without adding a slot (H19 P5)."""
    if not isinstance(key, list) or len(key) != 3:
        raise ValueError("an item key is [subject, generation, reason]")
    if isinstance(key[1], (dict, list)):
        raise ValueError("an item key's generation is a scalar or null")
    return json.dumps(key, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True)


def _reason_parts(item_or_slot) -> tuple[str | None, str | None]:
    """One reason's closed ``(code, subtype)``: an item's structured ``reason_obj`` first (H19's wire reason), then a
    structured ``reason``, a key's slot-2 reason object, or a plain code string (a census line, whose whole value is
    its code). A colon string is never split here."""
    if isinstance(item_or_slot, str):
        return (item_or_slot or None), None
    if not isinstance(item_or_slot, dict):
        return None, None
    reason_obj = item_or_slot.get("reason_obj")
    if isinstance(reason_obj, dict):
        return reason_obj.get("code"), reason_obj.get("subtype")
    if "reason" in item_or_slot:
        reason = item_or_slot.get("reason")
        if isinstance(reason, dict):
            return reason.get("code"), reason.get("subtype")
        return (reason or None, None) if isinstance(reason, str) else (None, None)
    return item_or_slot.get("code"), item_or_slot.get("subtype")


def _reason_label(slot_or_reason) -> str:
    """One reason's short display label: ``code (subtype)`` for a structured reason, else its plain text."""
    if isinstance(slot_or_reason, dict):
        subtype = slot_or_reason.get("subtype")
        code = slot_or_reason.get("code")
        return f"{code} ({subtype})" if subtype else str(code or "")
    return "" if slot_or_reason is None else str(slot_or_reason)


def _is_work_unknown(item_or_reason) -> bool:
    """One observation-fault predicate for both direct and collection-blocked structured reasons."""
    base, code = _reason_parts(item_or_reason)
    return base == "work_unknown" or (base == "collection_blocked" and code == "work_unknown")


def _opencode(subject) -> bool:
    return str(subject).startswith("ses_")


def _session(subject) -> bool:
    return bool(_SESSION.fullmatch(str(subject or "")))


def _facts(entry_or_item: dict, judged: dict | None = None) -> dict:
    """An item's detail with Meta's latest facts over it (a fact Meta could not read leaves the detail's)."""
    item = entry_or_item.get("item", entry_or_item)
    judged = entry_or_item.get("judged") if judged is None and "item" in entry_or_item else judged
    return {**(item.get("detail") or {}), **{k: v for k, v in (judged or {}).items() if v is not None}}


# @beacon[
#   id=engine-watch@default_for,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Judge typed watch reasons from current class and program facts. Direct and collection_blocked work_unknown are non-destructive observations routed to the owner except the named Dan cases; collection_blocked advisory closes only a finished job without force and otherwise goes to its owner (Manager to Dan). Other collection_blocked codes go to the owner; stalled is historical display only. Census and non-session DEFAULTS retain their existing rules.,
# ]
def default_for(item: dict, *, source: str, facts: dict | None = None) -> dict:
    """P3 §4.6's default: a function of the item, its session's class and its program's Program Core state (§4.5,
    L4), never a value fixed at intake. ``facts`` is Meta's latest judgment (``judge``), over the item's own detail.
    H19 P5: the item's structured reason decides through its code and subtype, never a colon string."""
    detail = _facts(item, facts)
    subject = item["key"][0]
    if source == "census":
        # The census producer sets this explicit seam after the destination declares arrival. There is no arrival
        # registry or state reader here (Conductor ruling [ap:LRNY1P]); non-boolean values do not refuse the item.
        subject_kind = item.get("subject_kind") or detail.get("subject_kind")
        if subject_kind == "workflowy" or detail.get("after_arrival") is True:
            return {"how": "dan"}
        return {"how": "steer", "target": detail["owner"]} if detail.get("owner") else {"how": "dan"}
    base, code = _reason_parts(item)
    cls = detail.get("class")
    finished = not detail.get("program") or detail.get("program_status") in ("done", "sealed")
    if _is_work_unknown(item):
        if cls == "manager" or not _session(subject) or (not detail.get("program") and cls in (None, "unknown")):
            return {"how": "dan"}
        return {"how": "owner"}
    if base == "collection_blocked":
        if code == "advisory" and cls == "job" and finished:
            return {"how": "close", "force": False}
        return {"how": "dan"} if code == "advisory" and cls == "manager" else {"how": "owner"}
    if base in FORCED:
        if _opencode(subject):   # OpenCode has no process to close (no_process): its owner's abort ends it (§4.6)
            return {"how": "owner"}
        if cls == "job" and finished:
            return {"how": "close", "force": FORCED[base]}
        return {"how": "owner"}
    if base == "owner_uncertain":
        if detail.get("frontend") == "absent":   # ends by rule (part 2 §4.1, §4.9), unless a foreign process holds its lock
            foreign = any(h.get("binding") is not True for h in detail.get("lock_holders") or ())
            return {"how": "owner", "recovery": "lock"} if foreign else {"how": None}
        if cls == "job" and finished and detail.get("frontend") == "alive":
            return {"how": "close", "force": True}   # terminate by witness (part 2 §4.3)
        return {"how": "owner"}
    if base == "socket_unresolved":
        return {"how": "close", "force": False} if cls == "job" else {"how": "dan"}
    return copy.deepcopy(DEFAULTS.get(base, {"how": "dan"}))


def prepare_intake(store) -> None:
    """Prepare the watch owner's queue schema before a producer reads its intake state."""
    queue.ensure(store)


def finding(store, key: str) -> dict:
    """One prepared watch intake record, or an empty record, without exposing the queue's table to its producer."""
    rows = store.read("SELECT body FROM seats_findings WHERE role=? AND key=?", (ROLE, key))
    return json.loads(rows[0]["body"]) if rows else {}


def _finding_kind_for_prefix(prefix: str) -> tuple[str, bool]:
    """The typed ``finding_kind`` one producer prefix selects, and whether the stored keys still need a prefix filter
    (a bare namespace such as ``core:`` is exact; a longer prefix names one subject inside it)."""
    if prefix in (INTAKE_CURSOR, "meta_cursor"):
        return ("meta_cursor", False)
    if prefix in ("core:", "core"):
        return ("core", False)
    if prefix.startswith("core:"):
        return ("core", True)
    if prefix in ("socket:", "socket"):
        return ("socket", False)
    if prefix.startswith("socket:"):
        return ("socket", True)
    if ":" in prefix:
        head, _, tail = prefix.partition(":")
        return (f"other:{head}", bool(tail))
    return ("legacy", bool(prefix))


def finding_keys(store, prefix: str) -> list[str]:
    """The producer's pending record keys, without decoding bodies the caller may not need."""
    finding_kind, need_filter = _finding_kind_for_prefix(prefix)
    return [row["key"] for row in
            store.read("SELECT key FROM seats_findings WHERE role=? AND finding_kind=?", (ROLE, finding_kind))
            if not need_filter or row["key"].startswith(prefix)]


def findings(store, prefix: str) -> dict[str, dict]:
    """The watch's existing intake records under one producer prefix, in the store's order."""
    finding_kind, need_filter = _finding_kind_for_prefix(prefix)
    return {row["key"]: json.loads(row["body"]) for row in
            store.read("SELECT key, body FROM seats_findings WHERE role=? AND finding_kind=?", (ROLE, finding_kind))
            if not need_filter or row["key"].startswith(prefix)}


# @beacon[
#   id=engine-watch@record_finding,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Record or remove one finding or a batch dict in one seats transaction, filling the typed mirror through the shared injective key split. Meta supplies observations but never writes the role table; timestamps and housekeeping semantics stay unchanged.,
# ]
def record_finding(store, key: str | dict[str, dict | None], body: dict | None = None, *, at: float) -> None:
    """Keep one or a batch of intake records under the watch owner with the original timestamp semantics."""
    updates = list(key.items()) if isinstance(key, dict) else [(key, body)]
    if not updates:
        return
    queue.ensure(store)
    with store.write("seats") as tx:
        for item_key, item_body in updates:
            if item_body:
                payload = {**item_body, "at": at}
                finding_kind, subject_kind, subject_ref, detail_key = queue._split_finding_key(item_key)
                tx.execute("INSERT INTO seats_findings(role, key, finding_kind, subject_kind, subject_ref, detail_key, "
                           "body, updated_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(role, key) DO UPDATE SET "
                           "finding_kind=excluded.finding_kind, subject_kind=excluded.subject_kind, "
                           "subject_ref=excluded.subject_ref, detail_key=excluded.detail_key, body=excluded.body, "
                           "updated_at=excluded.updated_at",
                           (ROLE, item_key, finding_kind, subject_kind, subject_ref, detail_key,
                            json.dumps(payload, sort_keys=True), float(at)))
            else:
                tx.execute("DELETE FROM seats_findings WHERE role=? AND key=?", (ROLE, item_key))


def intake_cursor(store) -> dict:
    """The watch owner's committed Meta-page cursor."""
    return finding(store, INTAKE_CURSOR)


# @beacon[
#   id=engine-watch@intake_page,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=The watch owner applies one committed Meta page and its intake cursor in one seats transaction; the queue schema is installed before that transaction, so an injected projection failure rolls back both items and cursor. The producer projects each row through the existing watch operations; a projection failure rolls back both items and cursor, so the next pass replays without losing or duplicating a cause.,
# ]
def intake_page(store, page: dict, project, *, at: float) -> dict:
    """Own the page's transaction and cursor; the injected producer keeps the source projection, not the writes."""
    queue.ensure(store)   # outside the page's transaction: a projection failure rolls back items and cursor only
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
#   comment=Admit a watch item and its JSON key in one Seats transaction through the shared item writer, retaining typed subject/reason keys while ignoring the separate ingress Mail field in the typed tuple. A key already indexed answers its row's n first, in the same transaction, unchanged and with no write, whatever code it was recorded under (D-457: a legacy-coded cause is reused, never refused). Only a new key meets the closed card/program-core reason validation; census reasons stay opaque.,
# ]
def raise_item(store, item: dict, *, source: str) -> int:
    """Admit once per open key, through ``queue.admit``; the key and its typed row commit or roll back together. A key
    already indexed answers its row's number unchanged, before any reason check; only a new key is validated."""
    if source not in SOURCES:
        raise ValueError(f"an item's source is one of {', '.join(SOURCES)}")
    key = key_text(item["key"])
    queue.ensure(store)
    with store.write("seats") as tx:
        known = tx.execute("SELECT n FROM seats_item_keys WHERE role=? AND key=?", (ROLE, key)).fetchone()
        if known is not None:
            return int(known["n"])
        subject_kind, subject_ref, reason_kind, reason_detail, _program_ap, _unanswered, _mail_id = \
            queue._extract_item_typed(item)
        if source in ("card", "program_core") and reason_kind is not None \
                and reason_kind not in DIAG_CODES and reason_kind not in WATCH_ITEM_KINDS:
            raise ValueError(f"a {source} item's reason code is a closed DIAG_CODES code, not {reason_kind!r}")
        entry = copy.deepcopy(item)
        entry.setdefault("disposed", None)
        entry.setdefault("detail", None)
        n = queue.admit(store, ROLE, {"state": "new", "item": entry, "default": default_for(entry, source=source),
                                     "source": source, "cleared_at": None}, now=float(entry["raised_at"]))
        tx.execute(
            "INSERT INTO seats_item_keys(role, key, n, subject_kind, subject_ref, reason_kind, reason_detail) "
            "VALUES (?,?,?,?,?,?,?)",
            (ROLE, key, n, subject_kind, subject_ref, reason_kind, reason_detail))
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
    """One producer's current open causes for a subject, clearing only its own keys (and optional reason subset).
    ``reasons`` holds closed reason codes (or reason objects); a row is matched by its code, never by a raw dict."""
    opened = [i for i in items if i.get("disposed") is None]
    wanted = {key_text(i["key"]) for i in opened}
    codes = None if reasons is None else {r.get("code") if isinstance(r, dict) else r for r in reasons}
    with store.write("seats"):
        for old in indexed(store, source=source, subject=subject):
            if codes is not None and _reason_parts(old["item"])[0] not in codes:
                continue
            if key_text(old["item"]["key"]) not in wanted:
                clear_item(store, old["item"]["key"], at=at)
        for entry in opened:
            raise_item(store, entry, source=source)


# @beacon[
#   id=engine-watch@reopen,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Reopen an indexed cause when its disposition's term ends: stay at expiry or the card's early hold release, dan/owner/steer/todo after seven days (P3 rev 2.5 E2.2: the check includes owner), except a reason §4.6 gives no term (class_unknown, work_cut_by_close, envelope_unreviewed, close_stuck, release_stuck). Reset the queue's nudge and 24-hour age to reopened_at while keeping the old disposition as history; a cleared cause never reopens.,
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
            ended = (how in TERMED and _reason_parts(entry["item"])[0] not in NO_TERM
                     and at >= float(disposed["at"]) + TERM)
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


def stuck(store) -> set:
    """The sessions whose own stuck cause stands in the queue (§4.6: a Conductor itself stuck owns no one's item)."""
    return {e["item"]["key"][0] for e in indexed(store) if _reason_parts(e["item"])[0] in STUCK}


# @beacon[
#   id=engine-watch@owner_of,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=P3 rev 2.5 §4.6: the nearest live owner above an item's session that is not the session itself. A job goes to its program's Conductor unless that Conductor is the session, closed or itself stuck; then, and for a Conductor or a standing, base or unknown session, the Manager on duty; a Manager to the Desk (else Dan's card, by the batch's own Desk offer). A census line's owner is its default's program; None when no owner can be named.,
# ]
def owner_of(entry: dict, *, stuck: set | frozenset = frozenset()) -> dict | None:
    """P3 §4.6's responsible owner → ``{to: conductor | manager | desk, program, session}``, or None when no owner can
    be named (no session subject, or no class). ``stuck``: the sessions whose own stuck cause stands (``stuck``)."""
    item = entry["item"]
    facts = _facts(entry)
    subject, program = item["key"][0], facts.get("program")
    if entry.get("source") == "census":
        target = (entry.get("default") or {}).get("target")
        return {"to": "conductor", "program": target, "session": None} if target else None
    cls = facts.get("class")
    if not cls or not _session(subject):
        return None
    if cls == "manager":
        return {"to": "desk", "program": program, "session": None}
    conductor = facts.get("conductor")
    if (cls == "job" and program and conductor and conductor != subject and facts.get("conductor_live")
            and conductor not in stuck):
        return {"to": "conductor", "program": program, "session": conductor}
    return {"to": "manager", "program": program, "session": None}


# @beacon[
#   id=engine-watch@deadline,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Read the final-close deadline from the last judgment or raising time; the shared direct/collection_blocked work_unknown predicate always returns None even when an older stored judgment contains a deadline.,
# ]
def deadline(entry: dict) -> float | None:
    """Part 2 §4.1's deadline; direct and collection-blocked work_unknown have no automatic deadline.

    Otherwise FINAL_S after the latest of the raising, a stays release naming the item and the session's last native
    boundary; the raising alone before any judgment. Its inputs only move later, so a stored deadline is never later
    than the collector's."""
    if _is_work_unknown(entry["item"]):
        return None
    judged = entry.get("judged") or {}
    return float(judged["deadline"]) if judged.get("deadline") is not None else \
        float(entry["item"]["raised_at"]) + FINAL_S


# @beacon[
#   id=engine-watch@judge,
#   slice_labels=opc-engine,opc-watch-items,opc-program-core,
#   kind=ast,
#   comment=Rejudge defaults and final-close deadlines in one seats transaction when facts or due boundaries change; the shared direct/collection_blocked work_unknown predicate records judged.deadline None, so observation faults never schedule destruction.,
# ]
def judge(store, facts: dict, *, at: float) -> list[int]:
    """``facts``: {n: Meta's facts for that row} → the rows judged again (their ``judged`` and ``default`` written)."""
    if not facts:
        return []
    written = []
    with queue.edit(store, ROLE) as doc:
        for n, found in facts.items():
            entry = doc["items"].get(str(n))
            if entry is None:
                continue
            old = entry.get("judged") or {}
            last = float(old.get("at") or 0)
            since = float(entry.get("reopened_at", entry["item"]["raised_at"]))
            due = (not old or any(old.get(k) != found.get(k) for k in JUDGED)
                   or float(entry.get("reopened_at") or 0) > last                    # reopened since its last judgment
                   or at >= since + DAY > last                                        # its 24-hour step
                   or (old.get("deadline") is not None and at >= float(old["deadline"]) > last))   # a passed deadline
            if not due:
                continue
            is_work_unknown = _is_work_unknown(entry["item"])
            latest = max(float(entry["item"]["raised_at"]), float(found.get("stays_released_at") or 0),
                         float(found.get("boundary_at") or 0))
            judged = {**{k: found.get(k) for k in JUDGED}, "boundary_at": found.get("boundary_at"),
                      "stays_released_at": found.get("stays_released_at"),
                      "deadline": None if is_work_unknown else latest + FINAL_S, "at": at}
            entry.update(judged=judged, default=default_for(entry["item"], source=entry["source"], facts=judged))
            written.append(int(n))
    return written


def _when(ts) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _item_words(entry: dict) -> str:
    item = entry["item"]
    subject, generation, reason = item["key"]
    detail = json.dumps(item.get("detail") or {}, ensure_ascii=False, sort_keys=True)
    return (f"Watch item {entry['n']} (watch-item:{key_text(item['key'])}): {subject}, generation {generation}, "
            f"{_reason_label(reason)}. "
            f"Raised at {item['raised_at']}. Detail: {detail}. "
            "The watch seat asks Dan to decide this item.")


# @beacon[
#   id=engine-watch@_owner_words,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=Build the existing owner card using the shared direct/collection_blocked work_unknown predicate: observation faults name diagnostic reads rather than a terminal act or deadline; historical reason labels remain readable.,
# ]
def _owner_words(entry: dict, route: dict, *, by: str) -> str:
    """The owner's card (§4.6): the item, the terminal act and the final-close deadline as part 2 §4.1 computes it;
    a ``work_unknown`` card names no terminal act and no deadline (an observation fault, not a destruction)."""
    item = entry["item"]
    subject, generation, reason = item["key"]
    facts = _facts(entry)
    cls = facts.get("class") or "unknown"
    detail = json.dumps(item.get("detail") or {}, ensure_ascii=False, sort_keys=True)
    if entry.get("source") == "census":   # a census line names no session: its first move is its owning program's
        to = ("so its first move is yours" if route["to"] == "conductor" else
              f"and no Conductor of it took this, so it comes to {TO_WORDS[route['to']]}")
        return (f"Watch item {entry['n']} (watch-item:{key_text(item['key'])}): census line {subject}, "
                f"{_reason_label(reason)}, "
                f"generation {generation}. Raised at {_when(item['raised_at'])}. Detail: {detail}. It names "
                f"{route['program']} as its owner, {to} (by {by}).")
    if _is_work_unknown(item):
        program = f", program {facts['program']}" if facts.get("program") else ""
        return (f"Watch item {entry['n']} (watch-item:{key_text(item['key'])}): {subject}, generation {generation}, "
                f"{_reason_label(reason)}, class {cls}{program}. Raised at {_when(item['raised_at'])}. Detail: {detail}. "
                f"For {TO_WORDS[route['to']]}, its responsible owner, by {by}. "
                f"This is an observation fault (not an automatic close or abort): inspect with "
                f"`oc.sh room session {subject}` and `oc.sh native status`.")
    if _opencode(subject):
        act = (f"`oc.sh seat cancel {subject} --note \"watch item {entry['n']}\"`, OpenCode's own abort of its turn "
               "(it closes nothing)")
        end = (f"If nobody acts, the keeper sends that abort itself, not before {_when(deadline(entry))} (48 h with no "
               "native boundary; never on a Manager or a held session).")
    else:
        act = f"`oc.sh seat close {subject} --force`"
        end = ("A Manager and a held session are never final-closed: it ends only by its owner's act."
               if cls == "manager" or facts.get("held") else
               f"If nobody acts, part 2's collector closes it at its final bound, not before {_when(deadline(entry))} "
               "(48 h with no native boundary, from the latest of the raising, a stays release and its last boundary).")
    if (entry.get("default") or {}).get("recovery") == "lock":   # part 2 §4.8.1: a foreign owner-lock holder
        act = ("check the owner-lock holder named in the detail and stop it by hand if it is not the harness's; the "
               f"next re-read then proves absence (else {act})")
    program = f", program {facts['program']}" if facts.get("program") else ""
    return (f"Watch item {entry['n']} (watch-item:{key_text(item['key'])}): {subject}, generation {generation}, "
            f"{_reason_label(reason)}, class {cls}{program}. Raised at {_when(item['raised_at'])}. Detail: {detail}. For "
            f"{TO_WORDS[route['to']]}, its responsible owner, by {by}. Its terminal act: {act}. {end}")


def _alert(entry: dict, text: str):
    # Conductor ruling [ap:38FV1L]: the one classifying ingress, never an unclassed Seats.deliver("manager").
    import oc_inbox_agent
    from .handover import STANDING_SENDER
    detail = entry["item"].get("detail") or {}
    return oc_inbox_agent.alert(text, kind="watch-item", program=detail.get("program"), sender=STANDING_SENDER)


def _dan(seats, entry: dict):
    return _alert(entry, _item_words(entry))


def _mail(seats):
    """The injected Mail every migrated Seats sender uses; never a mailbox import inside this package."""
    mail = getattr(seats, "mail", None)
    if mail is None:
        raise RuntimeError("Seats.mail is not wired")
    return mail


def _relay(seats, program: str, text: str, *, key: str | None = None) -> bool:
    """One card to a program's Conductor as its own mailbox notice → whether it was handed over. False only when the
    mailbox refuses it (pre-cutover) or the doorbell is unwired: ``_owner`` then takes the classed alert ingress, so a
    card is never dropped. The stable ``key`` makes a repeated card one message, never two."""
    prog = (program or "").strip()
    if prog.lower().startswith("program:"):
        prog = prog.split(":", 1)[1].strip()
    prog_ap = f"[ap:{prog[4:-1].upper()}]" if prog.lower().startswith("[ap:") and prog.endswith("]") else prog
    msg_key = key or f"watch:owner:{prog_ap}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"
    try:
        mail = _mail(seats)
        mail.require_live()
        mail.send(key=msg_key, kind="notice", when="now",
                  sender="role:watch", recipient=f"program:{prog_ap}", program=prog_ap, body=text,
                  authority="system", sender_actor="watch", sender_class="standing_role",
                  author_kind="system_notice", policy_kinds=("escalation",), wake_landed=False)
        return True
    except Exception:  # noqa: BLE001 — an unwired or pre-cutover mailbox hands the card to the alert ingress
        return False


# @beacon[
#   id=engine-watch@_owner,
#   slice_labels=opc-engine,opc-watch-items,opc-mail,
#   kind=ast,
#   comment=P3 rev 2.5 §4.6's delivery, W2-B P7: a Conductor's card is one injected-Mail notice to program:[ap:PROG] under a stable watch:item key; one the mailbox refuses (pre-cutover, unwired) passes to the next owner up, the Manager on duty; the Manager's and the Desk's through oc_inbox_agent.alert (kind watch-item, batch), never Seats.deliver. The card names the terminal act and part 2 §4.1's deadline. Returns the route taken.,
# ]
def _owner(seats, entry: dict, route: dict, *, by: str) -> dict:
    """Hand the item to its owner → the route taken."""
    if route["to"] == "conductor":
        if _relay(seats, route["program"], _owner_words(entry, route, by=by),
                  key=f"watch:item:{entry['n']}:{route['program']}"):
            return route
        route = {**route, "to": "manager", "session": None}   # no Conductor took it: the next owner up
    _alert(entry, _owner_words(entry, route, by=by))
    return route


def _release(entry: dict, by: dict) -> None:
    """Release each hold an orphaned-hold item names, through the owner's router; a refusal records nothing."""
    import seat_turn
    subject, detail = entry["item"]["key"][0], entry["item"].get("detail") or {}
    refs = [h["ref"] for h in detail.get("holds") or () if h.get("ref") is not None]
    if not refs and detail.get("ref") is not None:
        refs = [detail["ref"]]
    for ref in dict.fromkeys(refs):
        asked = seat_turn.release(subject, ref, by)
        if not asked.get("ok"):
            raise ActFailed(asked)


# @beacon[
#   id=engine-watch@act,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=The watch holder's disposition verb: Seats.holds supplies the existing refusal; close, stays hold and release route through seat_turn with watch_seat item:N attribution, dan is the classed batch card, owner the card to the session's nearest live owner (§4.6, rev 2.5; Dan's card when no owner can be named, recording the path taken), steer/todo record the seat's own cited act. A failed owner act records no disposition; force and departures require why as P3 specifies.,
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
        raise ValueError(f"an item's disposition is one of {', '.join(DISPOSITIONS)}"
                         + ("; this item has no default: part 2's rule ends it" if default.get("how") is None else ""))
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
    route = None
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
        _release(entry, by)
    elif how in ("dan", "owner"):
        if entry["state"] == "settled" and (entry["item"].get("disposed") or {}).get("how") == how:
            return entry   # already handed on: a second one sends nothing
        route = owner_of(entry, stuck=stuck(seats.store)) if how == "owner" else None
        if route is None:   # Dan's card, or no owner can be named (E2.5's rule for the same case): the path taken
            _dan(seats, entry)
            how = "dan"
        else:
            route = _owner(seats, entry, route, by="the watch seat's disposition")
    with seats.store.write("seats"):
        with queue.edit(seats.store, ROLE) as doc:
            current = doc["items"][str(n)]
            if how == "stay":
                current["until"] = until
            if why:
                current["why"] = why
            if how == "owner":
                current["owner"] = route
        return dispose(seats.store, n, by=by, how=how, at=at)


# @beacon[
#   id=engine-watch@escalate,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=P3 rev 2.5 E2.5, each keeper pass: a watch item still new 24 hours after it was raised or reopened goes by its current default: close or owner (and a census line's steer) to its responsible owner by the owner path, else Dan's card when no owner can be named; a dan default (close_stuck, release_stuck, the dan rows) by Dan's card; an orphaned hold released by the keeper itself (keeper, orphaned:24h). None, steer and to-do defaults are not escalated. Disposed keeper undisposed:24h with the path taken; a failure leaves its item new and the others go on.,
# ]
def escalate(seats, *, at: float, failed: list | None = None) -> list[int]:
    """The 24-hour rule, run by ``Seats.step`` independently of its declared duty kinds → the items handed on. A
    failed item is named in ``failed`` and stays new for the next pass."""
    sent, standing = [], stuck(seats.store)
    for entry in queue.open_items(queue.read(seats.store, ROLE)):
        since = entry.get("reopened_at", entry["item"]["raised_at"])
        if entry["state"] != "new" or at < float(since) + DAY:
            continue
        how = (entry.get("default") or {}).get("how")
        census_steer = entry.get("source") == "census" and how == "steer"
        if how not in ("close", "owner", "dan", "release") and not census_steer:
            continue
        try:
            route = None
            if how == "release":   # the keeper releases an orphaned hold itself (rev 2.5)
                by = decider("keeper", "orphaned:24h")
                _release(entry, by)
                path = "release"
            else:
                by = decider("keeper", "undisposed:24h")
                route = owner_of(entry, stuck=standing) if how != "dan" else None
                if route is None:
                    _dan(seats, entry)
                    path = "dan"
                else:
                    route = _owner(seats, entry, route, by="the keeper's 24-hour rule")
                    path = "owner"
            with seats.store.write("seats"):
                if route is not None:
                    with queue.edit(seats.store, ROLE) as doc:
                        doc["items"][str(entry["n"])]["owner"] = route
                dispose(seats.store, entry["n"], by=by, how=path, at=at)
        except Exception as error:  # noqa: BLE001 — one item's failure never stops another's
            if failed is not None:
                failed.append(f"item {entry['n']}: {type(error).__name__}: {' '.join(str(error).split())[:160]}")
            continue
        sent.append(entry["n"])
    return sent


# @beacon[
#   id=engine-watch@final_abort,
#   slice_labels=opc-engine,opc-watch-items,
#   kind=ast,
#   comment=P3 rev 2.5 §4.6 Every item ends, E2.5, W1-F3 P4: an OpenCode item (never_started; work_unknown is never auto-aborted) whose cause still stands at its final deadline gets OpenCode's own abort from the keeper (oc_client.oc_interrupt; decider keeper, ref final:<reason code>), once per deadline, under part 2 §4.1's exclusions exactly: never a manager-class session, never a held session, never one with a native boundary in the last 48 h (Meta's judged facts; none judged, none sent). It aborts a turn and never closes a session (NP6).,
# ]
def final_abort(seats, *, at: float, failed: list | None = None) -> list[int]:
    """The keeper's OpenCode abort at an item's deadline → the items it was sent for."""
    done = []
    for entry in indexed(seats.store):
        subject, reason_code = entry["item"]["key"][0], _reason_parts(entry["item"])[0]
        judged = entry.get("judged") or {}
        if not _opencode(subject) or reason_code not in OPENCODE_ITEMS or not judged:
            continue
        final = deadline(entry)
        if final is None:   # W1-F3 P4: no automatic deadline, so no automatic abort
            continue
        if _facts(entry).get("class") == "manager" or judged.get("held") or at < final \
                or entry.get("final_at") == final:
            continue
        try:
            import oc_client
            status, answer = oc_client.oc_interrupt(subject)
            if not 200 <= int(status or 0) < 300:
                raise ActFailed({"code": f"http_{status}", "reason": f"OpenCode answered {status}: {answer}"})
            by = decider("keeper", f"final:{reason_code}")
            with seats.store.write("seats"):
                with queue.edit(seats.store, ROLE) as doc:
                    doc["items"][str(entry["n"])]["final_at"] = final
                dispose(seats.store, entry["n"], by=by, how="cancel", at=at)
        except Exception as error:  # noqa: BLE001 — one item's failure never stops another's
            if failed is not None:
                failed.append(f"item {entry['n']}: {type(error).__name__}: {' '.join(str(error).split())[:160]}")
            continue
        done.append(entry["n"])
    return done
