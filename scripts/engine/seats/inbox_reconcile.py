"""Scoped W5-B.9 historical inbox recovery, lazy-imported only by ``room inbox reconcile``.

This is not a delivery path. Planning reads a WAL snapshot; apply writes only Seats through its single item
writer. It never sends, imports Mail/Docket/Desk control owners, or creates/closes a question.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
import time

from ..store import Store, StoreError
from . import queue


_HEADER = re.compile(
    r"^(?P<sender>[^\n📥]{1,240}?)\s+(?P<verb>writes|rules)"
    r"(?:,\s+under\s+\[ap:[A-Z0-9]{4,}\])?:\s+📥(?P<n>[0-9]+)\s·\s(?P<rest>.*)$")
_DISPOSITIONS = frozenset({"preserve_already_handled", "arrive", "dismiss_salvaged",
                           "undelivered", "wait_in_flight", "unresolved"})


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(plan):
    return hashlib.sha256(_json({k: v for k, v in plan.items() if k != "plan_sha256"}).encode("utf-8")).hexdigest()


def _normal(value):
    return " ".join(str(value or "").split())


def _salvage(n, item, mail_id, *, findings, batches, replies, decisions, rulings):
    """Return concrete handling and ambiguity evidence, keeping an open dossier strictly separate from salvage."""
    evidence, ambiguous = [], []
    token = re.compile(rf"\(in-{n}\)(?![0-9])")
    for finding in findings:
        if not token.search(finding["key"]):
            continue
        body = json.loads(finding["body"])
        replacement = body.get("n")
        if ((type(replacement) is int and replacement != n)
                or body.get("state") in ("done", "dismissed", "answered", "ruled", "settled", "completed")
                or body.get("settled_at") is not None):
            evidence.append({"source": "finding", "key": finding["key"], "disposition": body})
        else:
            ambiguous.append({"source": "finding", "key": finding["key"], "reason": "no concrete disposition"})
    for batch in batches:
        if n in json.loads(batch["body"]).get("items", []):
            evidence.append({"source": "batch", "batch_id": batch["id"]})
    for reply in replies:
        if reply["item_id"] == n:
            evidence.append({"source": "batch_reply", "batch_id": reply["batch_id"],
                             "reply_state": reply["reply_state"]})
    matched = []
    for decision in decisions:
        refs = json.loads(decision["refs_json"])
        if (decision["id"] == item.get("decision_id") or decision["key"] == f"inbox:{n}"
                or (mail_id is not None and decision["message"] == mail_id)
                or any(r.get("kind") == "inbox" and r.get("ref") == f"📥{n}" for r in refs)):
            matched.append(decision)
    ids = {d["id"] for d in matched}
    if len(ids) > 1:
        ambiguous.append({"source": "decision", "ids": sorted(ids), "reason": "conflicting dossier identities"})
    for decision in matched:
        if decision["state"] in ("applied", "closed", "withdrawn"):
            evidence.append({"source": "decision", "id": decision["id"], "state": decision["state"]})
    for ruling in rulings:
        if (ruling["inbox_n"] == n or ruling["decision_id"] in ids
                or ruling["item_ref"] in (f"📥{n}", f"in-{n}")):
            if ruling["state"] != "wiped":
                evidence.append({"source": "ruling", "ruling_id": ruling["ruling_id"],
                                 "outcome": ruling["outcome"], "state": ruling["state"]})
    return evidence, ambiguous


# @beacon[
#   id=engine-seats@inbox_reconcile,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=Read-only one-time inbox planner over all sending rows plus optional inspected handled items. Join typed mail_id directly or match the exact historical first-line composition and time/program/text witnesses, then classify six disjoint outcomes using zero-LIKE salvage evidence; never resend, reopen handled work or mutate D-n.,
# ]
def plan_reconcile(store: Store, *, role: str = "inbox", inspect_range: tuple[int, int] | None = None,
                   now: float | None = None) -> dict:
    """Produce a deterministic evidence-bound reconcile-plan/1 without schema admission or any write."""
    store.check_reader_floors()
    if inspect_range is not None and (len(inspect_range) != 2 or inspect_range[0] > inspect_range[1]):
        raise ValueError("inspect range must be MIN:MAX in ascending order")
    with store.read_snapshot() as snap:
        tables = {r["name"] for r in snap.read("SELECT name FROM sqlite_master WHERE type='table'")}
        coverage = {name: "ok" if name in tables else "not_admitted" for name in (
            "seats_items", "msg_messages", "seats_findings", "seats_batches", "seats_batch_replies",
            "dk_decisions", "desk_rulings")}
        if "seats_items" not in tables:
            raise StoreError("inbox reconciliation requires seats_items")
        columns = {r["name"] for r in snap.read("PRAGMA table_info(seats_items)")}
        step5 = "mail_id" in columns
        selected = "role, n, state, at, body" + (", mail_id" if step5 else "")
        where, args = "role=? AND (state='sending'", [role]
        if inspect_range is not None:
            where += " OR n BETWEEN ? AND ?"
            args.extend(inspect_range)
        rows = snap.read(f"SELECT {selected} FROM seats_items WHERE {where}) ORDER BY n", tuple(args))

        def read(table, sql):
            return [dict(r) for r in snap.read(sql)] if table in tables else []

        findings = ([dict(r) for r in snap.read(
            "SELECT key, finding_kind, subject_kind, subject_ref, body FROM seats_findings WHERE role=?", (role,))]
                    if "seats_findings" in tables else [])
        batches = ([dict(r) for r in snap.read("SELECT id, body FROM seats_batches WHERE role=?", (role,))]
                   if "seats_batches" in tables else [])
        replies = read("seats_batch_replies", "SELECT batch_id, item_id, reply_state FROM seats_batch_replies")
        decisions = read("dk_decisions", "SELECT id, key, message, state, refs_json FROM dk_decisions")
        rulings = read("desk_rulings", "SELECT ruling_id, inbox_n, decision_id, item_ref, state, outcome FROM desk_rulings")
        planned = []
        for row in rows:
            item, n = json.loads(row["body"]), int(row["n"])
            current_id = row["mail_id"] if step5 else None
            candidates = []
            if "msg_messages" in tables:
                if current_id is not None:
                    candidates = [dict(r) for r in snap.read("SELECT * FROM msg_messages WHERE id=?", (current_id,))]
                else:
                    for candidate in snap.read(
                            "SELECT * FROM msg_messages WHERE recipient='role:inbox' "
                            "AND created_at BETWEEN ? AND ? ORDER BY id",
                            (float(row["at"]) - 5.0, float(row["at"]) + 120.0)):
                        header = _HEADER.fullmatch(str(candidate["body"] or "").split("\n", 1)[0])
                        if header is None or int(header["n"]) != n:
                            continue
                        if item.get("program") and item["program"] != candidate["program"]:
                            continue
                        first_text = str(item.get("text") or "").split("\n", 1)[0]
                        if not _normal(first_text) or not _normal(header["rest"]).startswith(_normal(first_text)):
                            continue
                        candidates.append(dict(candidate))
            message = candidates[0] if len(candidates) == 1 else None
            reason = None
            if len(candidates) != 1:
                reason = "no Mail match" if not candidates else "ambiguous Mail matches"
            elif message["recipient"] != "role:inbox":
                reason = "Mail identity belongs to a different recipient"
            evidence, ambiguous = _salvage(
                n, item, int(message["id"]) if message else None, findings=findings, batches=batches,
                replies=replies, decisions=decisions, rulings=rulings)
            if ambiguous:
                reason = "ambiguous or conflicting handling evidence"
            if row["state"] != "sending":
                disposition = "preserve_already_handled"
            elif reason is not None:
                disposition = "unresolved"
            elif message["state"] == "delivered":
                disposition = "dismiss_salvaged" if evidence else "arrive"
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
                "disposition": disposition, "unresolved_reason": reason, "salvage_evidence": evidence,
                "ambiguous_evidence": ambiguous,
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
        expected = {"arrive": ("delivered",), "dismiss_salvaged": ("delivered",),
                    "undelivered": ("withdrawn", "returned"),
                    "wait_in_flight": ("pending", "delivering", "held", "uncertain")}
        if row["disposition"] in expected and state not in expected[row["disposition"]]:
            raise ValueError("reconcile disposition contradicts its Mail witness")
        if row["disposition"] in expected and row["expected_item_state"] != "sending":
            raise ValueError("actionable reconciliation requires a sending item")
        if mid is not None and not isinstance(row.get("delivery"), dict):
            raise ValueError("missing delivery witness")
        if not isinstance(row.get("salvage_evidence"), list):
            raise ValueError("malformed salvage evidence")
        if row["disposition"] == "dismiss_salvaged" and not row["salvage_evidence"]:
            raise ValueError("salvaged dismissal requires concrete handling evidence")


# @beacon[
#   id=engine-seats@apply_inbox_reconcile,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=Apply a reviewed reconcile-plan/1 in one Seats transaction with item-state, Mail-state and unique-link CAS checks. Reuse the shared JSON+SQL item writer, preserve existing D-n, refresh arrival at without changing historical delivery time, and emit one audit only when facts change; repeated apply writes nothing.,
# ]
def apply_reconcile_plan(store: Store, plan: dict, *, actor: str, now: float | None = None) -> dict:
    """Apply only attested, digest-checked owner operations; the CLI supplies its _settlement_actor."""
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
                elif current["mail_id"] is not None and current["mail_id"] != mid:
                    result = "cas_skipped_mail_id_conflict"
                else:
                    item = json.loads(current["body"])
                    before = _json(item)
                    if mid is not None:
                        item["mail_id"] = mid
                    if disposition in ("arrive", "dismiss_salvaged", "undelivered"):
                        item["reconciled_at"] = ts
                        item["reconcile_evidence"] = {"plan_sha256": plan["plan_sha256"], "by": actor,
                                                     "disposition": disposition, "mail_id": mid}
                        if disposition == "arrive":
                            item.update(state="new", at=ts, **{k: proposal["delivery"].get(k) for k in (
                                "delivered_at", "delivered_to", "native_message_id")})
                            item["message_id"] = item.get("native_message_id") or f"M-{mid}"
                        elif disposition == "dismiss_salvaged":
                            item.update(state="dismissed", settled_at=ts, cleared_at=ts,
                                        dismissed_reason="Historical inbox work already handled",
                                        salvage_evidence=proposal["salvage_evidence"])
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
