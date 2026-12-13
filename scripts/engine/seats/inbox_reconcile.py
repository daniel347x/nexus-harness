"""Scoped W5-B.9 keyed inbox recovery, lazy-imported only by ``room inbox reconcile``.

This is not a delivery path. Planning reads a WAL snapshot; apply writes only Seats through its single item
writer. It never sends, imports Mail/Docket/Desk control owners, or creates/closes a question.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import time

from ..store import Store, StoreError
from . import queue


_DISPOSITIONS = frozenset({"preserve_already_handled", "arrive",
                           "undelivered", "wait_in_flight", "unresolved"})


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(plan):
    return hashlib.sha256(_json({k: v for k, v in plan.items() if k != "plan_sha256"}).encode("utf-8")).hexdigest()


# @beacon[
#   id=engine-seats@inbox_reconcile,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=Read-only inbox planner over sending rows plus optional inspected handled items. Read Mail only by the item's durable mail_id; an absent binding stays unknown. Preserve handled state and D-n without text/time matching or handling-record scans.,
# ]
def plan_reconcile(store: Store, *, role: str = "inbox", inspect_range: tuple[int, int] | None = None,
                   now: float | None = None) -> dict:
    """Plan from existing item state and durable Mail identity only, without schema admission or any write."""
    store.check_reader_floors()
    if inspect_range is not None and (len(inspect_range) != 2 or inspect_range[0] > inspect_range[1]):
        raise ValueError("inspect range must be MIN:MAX in ascending order")
    with store.read_snapshot() as snap:
        tables = {r["name"] for r in snap.read("SELECT name FROM sqlite_master WHERE type='table'")}
        coverage = {name: "ok" if name in tables else "not_admitted"
                    for name in ("seats_items", "msg_messages")}
        if "seats_items" not in tables:
            raise StoreError("inbox reconciliation requires seats_items")
        columns = {r["name"] for r in snap.read("PRAGMA table_info(seats_items)")}
        step5 = "mail_id" in columns
        selected = "role, n, state" + (", mail_id" if step5 else "")
        where, args = "role=? AND (state='sending'", [role]
        if inspect_range is not None:
            where += " OR n BETWEEN ? AND ?"
            args.extend(inspect_range)
        rows = snap.read(f"SELECT {selected} FROM seats_items WHERE {where}) ORDER BY n", tuple(args))

        planned = []
        for row in rows:
            n = int(row["n"])
            current_id = row["mail_id"] if step5 else None
            candidates = []
            if "msg_messages" in tables and current_id is not None:
                candidates = [dict(r) for r in snap.read("SELECT * FROM msg_messages WHERE id=?", (current_id,))]
            message = candidates[0] if len(candidates) == 1 else None
            reason = None
            if len(candidates) != 1:
                reason = "Mail identity not known" if current_id is None else "no Mail match"
            elif message["recipient"] != "role:inbox":
                reason = "Mail identity belongs to a different recipient"
            if row["state"] != "sending":
                disposition = "preserve_already_handled"
            elif reason is not None:
                disposition = "unresolved"
            elif message["state"] == "delivered":
                disposition = "arrive"
            elif message["state"] in ("withdrawn", "returned"):
                disposition = "undelivered"
            elif message["state"] in ("pending", "delivering", "held", "uncertain"):
                disposition = "wait_in_flight"
            else:
                disposition, reason = "unresolved", "unknown Mail state"
            planned.append({
                "role": role, "n": n, "expected_item_state": row["state"],
                "expected_item_mail_id": current_id,
                "expected_mail_id": int(message["id"]) if message and reason is None else None,
                "expected_mail_state": message["state"] if message and reason is None else None,
                "disposition": disposition, "unresolved_reason": reason,
                "delivery": ({k: message.get(k) for k in ("delivered_at", "delivered_to", "native_message_id", "why")}
                             if message and reason is None else None),
            })
        plan = {"schema": "reconcile-plan/1", "as_of": float(time.time() if now is None else now), "role": role,
                "schema_step_5_present": step5, "coverage": coverage, "items": planned}
        plan["plan_sha256"] = _digest(plan)
        return plan


def _validate(plan):
    """Reject malformed or modified artifacts before opening a write transaction."""
    if (not isinstance(plan, dict) or plan.get("schema") != "reconcile-plan/1"
            or plan.get("plan_sha256") != _digest(plan) or not isinstance(plan.get("items"), list)):
        raise ValueError("invalid reconcile-plan/1 or plan_sha256")
    if not isinstance(plan.get("role"), str) or not plan["role"]:
        raise ValueError("malformed reconcile role")
    seen = set()
    for row in plan["items"]:
        if (not isinstance(row, dict) or type(row.get("n")) is not int or row["n"] < 1
                or row.get("role") != plan.get("role") or row.get("disposition") not in _DISPOSITIONS):
            raise ValueError("malformed inbox reconcile row")
        key = (row["role"], row["n"])
        if key in seen:
            raise ValueError("duplicate inbox reconcile row")
        seen.add(key)
        if not isinstance(row.get("expected_item_state"), str) or not row["expected_item_state"]:
            raise ValueError("missing expected inbox state")
        item_mid = row.get("expected_item_mail_id")
        if item_mid is not None and (type(item_mid) is not int or item_mid < 1):
            raise ValueError("malformed expected item Mail identity")
        mid, state = row.get("expected_mail_id"), row.get("expected_mail_state")
        if (mid is None) != (state is None) or (mid is not None and (type(mid) is not int or mid < 1)):
            raise ValueError("malformed expected Mail identity")
        if row["disposition"] not in ("unresolved", "preserve_already_handled") and mid is None:
            raise ValueError("an actionable reconcile row requires a unique Mail witness")
        expected = {"arrive": ("delivered",),
                    "undelivered": ("withdrawn", "returned"),
                    "wait_in_flight": ("pending", "delivering", "held", "uncertain")}
        if row["disposition"] in expected and state not in expected[row["disposition"]]:
            raise ValueError("reconcile disposition contradicts its Mail witness")
        if row["disposition"] in expected and row["expected_item_state"] != "sending":
            raise ValueError("actionable reconciliation requires a sending item")
        if mid is not None and not isinstance(row.get("delivery"), dict):
            raise ValueError("missing delivery witness")


# @beacon[
#   id=engine-seats@apply_inbox_reconcile,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=Apply a reviewed keyed reconcile-plan/1 in one Seats transaction with item-state, existing Mail-binding and Mail-state CAS checks. Never create a binding or infer handling; reuse the JSON+SQL item writer, preserve D-n and historical delivery time, and emit an audit only when facts change.,
# ]
def apply_reconcile_plan(store: Store, plan: dict, *, actor: str, now: float | None = None) -> dict:
    """Apply attested, digest-checked outcomes only through an unchanged durable Mail binding."""
    _validate(plan)
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("an attested reconciliation actor is required")
    queue.ensure(store)
    ts = float(time.time() if now is None else now)
    counts = Counter(applied=0, already_settled=0)
    outcomes = []
    with store.write("seats") as tx:
        for proposal in plan["items"]:
            role, n, disposition = proposal["role"], proposal["n"], proposal["disposition"]
            current = tx.execute("SELECT state, body, mail_id FROM seats_items WHERE role=? AND n=?",
                                 (role, n)).fetchone()
            result = "cas_skipped"
            if current is None:
                pass
            elif disposition == "unresolved":
                result = "unresolved"
            elif (disposition != "preserve_already_handled" and current["state"] != "sending"):
                result = "already_settled" if current["state"] in ("new", "dismissed", "undelivered") else "cas_skipped"
            elif current["state"] != proposal["expected_item_state"]:
                result = "cas_skipped"
            else:
                mid = proposal["expected_mail_id"]
                message = (tx.execute("SELECT state FROM msg_messages WHERE id=?", (mid,)).fetchone()
                           if mid is not None else None)
                if mid is not None and (message is None or message["state"] != proposal["expected_mail_state"]):
                    result = "cas_skipped_stale_mail_state"
                elif mid is not None and tx.execute(
                        "SELECT 1 FROM seats_items WHERE mail_id=? AND (role!=? OR n!=?)", (mid, role, n)).fetchone():
                    result = "cas_skipped_mail_id_conflict"
                elif current["mail_id"] != mid:
                    result = "cas_skipped_mail_id_conflict"
                else:
                    item = json.loads(current["body"])
                    before = _json(item)
                    if disposition in ("arrive", "undelivered"):
                        item["reconciled_at"] = ts
                        item["reconcile_evidence"] = {"plan_sha256": plan["plan_sha256"], "by": actor,
                                                     "disposition": disposition, "mail_id": mid}
                        if disposition == "arrive":
                            item.update(state="new", at=ts, **{k: proposal["delivery"].get(k) for k in (
                                "delivered_at", "delivered_to", "native_message_id")})
                            item["message_id"] = item.get("native_message_id") or f"M-{mid}"
                        else:
                            item.update(state="undelivered", settled_at=ts,
                                        undelivered_state=proposal["expected_mail_state"],
                                        undelivered_reason=proposal["delivery"].get("why")
                                        or proposal["expected_mail_state"])
                    if _json(item) == before:
                        result = "already_settled"
                    else:
                        queue._upsert_item_row(tx, role, n, item)
                        result = "applied"
            counts[result] += 1
            outcomes.append({"role": role, "n": n, "result": result})
        if counts["applied"]:
            tx.event("seats.reconcile_applied", at=ts, module="seats", by=actor,
                     plan_sha256=plan["plan_sha256"], counts=dict(counts))
    return {"plan_sha256": plan["plan_sha256"], "counts": dict(counts), "items": outcomes, **dict(counts)}
