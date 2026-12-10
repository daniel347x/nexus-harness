"""Attempt-fenced Desk delivery and query-only recovery, built without activating a live Desk caller."""
from __future__ import annotations

import asyncio
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile

from ..door import Door, Receipt
from ..seats import Seats, Unheld
from ..store import OnceCancelled
from .store import (Desk, DeliveryFenced, VALIDITY_SQL, DAY_MS, MAX_AUTO_RETRIES, BACKOFF,
                    TERMINAL_CHANGES, _now)

ADMITTED = ("delivered", "queued", "pending", "accepted", "consumed", "completed")
PROOF_HORIZON_MS = 6 * DAY_MS


@dataclass(frozen=True)
class DeliveryOutcome:
    delivery_key: str
    state: str
    row: dict | None = None
    detail: str = ""


def is_standing_role_target(target: str) -> bool:
    return str(target).startswith("role:")


def _is_definite_pre_send_refusal(rc: int, output: str) -> bool:
    """Only an explicit unsent refusal permits clearing an already bound native identity."""
    return bool(rc and re.search(
        r"NOT SENT:|nothing of this message reached|nothing was sent|nothing was delivered|nothing sent|REFUSED:",
        output or "", re.I))


def _send_state(rc: int, output: str) -> str:
    """Classify the steer owner's receipt without depending on the retiring legacy Desk caller."""
    if re.search(r"NOT confirmed|unknown Send outcome|receipt .* has state (?:consumption_)?unknown", output, re.I):
        return "uncertain"
    if rc:
        return "failed"
    if re.search(r"log(?:ged)? only", output, re.I):
        return "logged"
    return "queued" if re.search(r"\b(queued|pending)\b", output, re.I) else "delivered"


def process_alive(pid, start_ticks) -> bool:
    """Reuse the writer's PID plus Linux start-tick witness, including stopped processes."""
    from oc_export_git import proc_alive
    return proc_alive(int(pid or 0), str(start_ticks or ""))


def _identity(pid=None, start_ticks=None):
    from oc_export_git import proc_start_time
    pid = os.getpid() if pid is None else int(pid)
    return pid, str(start_ticks if start_ticks is not None else proc_start_time(pid) or "0")


def standing_role_guard(delivery_key: str, expected_attempt_seq: int, extra_guard=None):
    """Read-only predicate evaluated by the real Act.intend inside its BEGIN IMMEDIATE."""
    def allowed(snap):
        valid = bool(snap.read(
            "SELECT 1 FROM desk_deliveries d JOIN desk_rulings r ON r.ruling_id=d.ruling_id"
            " WHERE d.delivery_key=? AND d.kind='ruling_to_program' AND d.route_kind='standing_role'"
            " AND d.state='claimed' AND d.attempt_seq=? AND d.legacy_imported=0"
            " AND r.state IN ('active','confirmed')", (delivery_key, expected_attempt_seq)))
        return valid and (extra_guard is None or bool(extra_guard(snap)))
    return allowed


def standing_call(store, verb, payload, at):
    """Use the standing queue owner locally; raising an item does not perform transport or wake a model."""
    from ..seats import watch
    if verb == "raise":
        for item in payload:
            watch.raise_item(store, item, source="census")
    else:
        for key in payload:
            reason = key.split(":", 2)[1].replace("-", "_")
            watch.clear_item(store, [key, 1, reason], at=at / 1000)
    return True


def delivery_alert(store, key, reason, detail, at, standing_fn=None, *, clear=False):
    """One durable cause per key. Alert bookkeeping never advances a ruling's source witness."""
    marker = "alert:" + key
    with store.read_snapshot() as snap:
        previous = snap.read("SELECT value FROM desk_counters WHERE key=?", (marker,))
    if not clear and previous and previous[0][0]:
        return
    verb = "clear" if clear else "raise"
    payload = [key] if clear else [{"key": [key, 1, reason], "reason": reason, "raised_at": at / 1000,
                                    "detail": detail}]
    sent = (standing_fn(verb, payload) if standing_fn is not None else standing_call(store, verb, payload, at))
    if sent is not False:
        with store.write("desk") as tx:
            tx.execute("INSERT INTO desk_counters VALUES (?,?,NULL,?) ON CONFLICT(key) DO UPDATE"
                       " SET value=excluded.value, updated_at_ms=excluded.updated_at_ms",
                       (marker, 0 if clear else 1, at))


# @beacon[
#   id=engine-desk@DeliverySeam,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Claims native Desk obligations with immutable first-claim age and three-kind validity. Direct sends require a numeric Desk label before invoking oc_steer and bind exact identity and hash through an attempt-fenced callback that can advance only its own busy-refused ID within one call; persisted bindings remain query-only. Program ruling direct sends pass --record (LG-38), while Manager pass-ups and notices never do and always ask the primary without impersonating a Manager. Standing roles enter Seats.deliver with the real Act guard. Recovery is query-only except the contracted young no-intent or proved predecessor handover retry; exhausted retries alert once and imported legacy rows never auto-send.,
# ]
class DeliverySeam:
    """Own Desk effects and attempt-local retries; default transport uses numeric Desk identity, never Manager authority."""

    def __init__(self, desk: Desk, *, seats: Seats | None = None, steer_fn=None, look_fn=None,
                 standing_fn=None, extra_guard=None):
        self.desk, self.store = desk, desk.store
        self.seats = seats
        self.steer_fn, self.look_fn = steer_fn, look_fn
        self.standing_fn, self.extra_guard = standing_fn, extra_guard

    def _row(self, key):
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM desk_deliveries WHERE delivery_key=?", (key,))
            return dict(rows[0]) if rows else None

    def _outcome(self, key, detail=""):
        row = self._row(key)
        return DeliveryOutcome(key, row["state"] if row else "missing", row, detail)

    def _effective(self, tx, key):
        return bool(tx.execute("SELECT 1 FROM desk_deliveries WHERE delivery_key=? AND " + VALIDITY_SQL,
                               (key,)).fetchone())

    def claim_delivery(self, delivery_key: str, *, pid: int | None = None, start_ticks: str | None = None,
                       unit: str | None = None, now_ms: int | None = None) -> dict | None:
        at, (pid, ticks) = _now(now_ms), _identity(pid, start_ticks)
        with self.store.write("desk") as tx:
            row = tx.execute("SELECT * FROM desk_deliveries WHERE delivery_key=?", (delivery_key,)).fetchone()
            if row is None:
                return None
            dead_direct = (row["state"] == "claimed" and row["route_kind"] == "direct_steer"
                           and not process_alive(row["claim_pid"], row["claim_start_ticks"]))
            if row["state"] not in ("pending", "failed") and not dead_direct:
                return None
            changed = tx.execute(
                "UPDATE desk_deliveries SET state='claimed', attempt_seq=attempt_seq+1, claim_pid=?,"
                " claim_start_ticks=?, claim_unit=?, first_claimed_at_ms=COALESCE(first_claimed_at_ms,?),"
                " claimed_at_ms=?, updated_at_ms=? WHERE delivery_key=? AND dispatched_message_id IS NULL"
                " AND legacy_imported=0 AND " + VALIDITY_SQL,
                (pid, ticks, unit, at, at, at, delivery_key)).rowcount
            if not changed:
                return None
            tx.execute("UPDATE desk_rulings SET delivery_state='claimed' WHERE delivery_key=?", (delivery_key,))
            return dict(tx.execute("SELECT * FROM desk_deliveries WHERE delivery_key=?", (delivery_key,)).fetchone())

    def _settle(self, key, state, at, *, attempt=None, detail=None, native=None, clear_binding=False):
        """CAS and mirror in one Desk transaction; only changed terminal source state advances the witness."""
        with self.store.write("desk") as tx:
            row = tx.execute("SELECT * FROM desk_deliveries WHERE delivery_key=?", (key,)).fetchone()
            if row is None or row["legacy_imported"] or (attempt is not None and row["attempt_seq"] != attempt):
                return self._outcome(key)
            if row["state"] in ("superseded", "resolved_legacy", "delivered", "queued", "logged"):
                return self._outcome(key)
            retry, due = row["retry_count"], row["next_retry_at_ms"]
            if state == "failed":
                retry += 1
                due = at + BACKOFF[retry - 1] if retry < MAX_AUTO_RETRIES else None
            tx.execute(
                "UPDATE desk_deliveries SET state=?, delivery_native_state=COALESCE(?,delivery_native_state),"
                " receipt_text=COALESCE(?,receipt_text), last_error=?, retry_count=?, next_retry_at_ms=?,"
                " dispatched_session=CASE WHEN ? THEN NULL ELSE dispatched_session END,"
                " dispatched_backend=CASE WHEN ? THEN NULL ELSE dispatched_backend END,"
                " dispatched_message_id=CASE WHEN ? THEN NULL ELSE dispatched_message_id END,"
                " dispatched_at_ms=CASE WHEN ? THEN NULL ELSE dispatched_at_ms END,"
                " settled_at_ms=CASE WHEN ? IN ('delivered','queued','logged') THEN ? ELSE settled_at_ms END,"
                " updated_at_ms=? WHERE delivery_key=?",
                (state, native, detail, detail if state in ("failed", "uncertain") else None, retry, due,
                 clear_binding, clear_binding, clear_binding, clear_binding, state, at, at, key))
            if row["ruling_id"] is not None:
                tx.execute("UPDATE desk_rulings SET delivery_state=? WHERE ruling_id=?", (state, row["ruling_id"]))
                if state in TERMINAL_CHANGES and row["state"] != state:
                    self.desk._advance_ruling(tx, row["ruling_id"], at)
        self._alerts(key, at)
        return self._outcome(key)

    def _alerts(self, key, at):
        row = self._row(key)
        if row is None:
            return
        reason = ("uncertain" if row["state"] == "uncertain" else "failed"
                  if row["state"] == "failed" and row["retry_count"] >= MAX_AUTO_RETRIES else None)
        if reason:
            delivery_alert(self.store, f"desk:{reason}-delivery:{key}", reason + "_delivery",
                           {"delivery_key": key, "run": row["run_id"], "ruling": row["ruling_id"],
                            "detail": row["last_error"]}, at, self.standing_fn)
        if row["state"] == "delivered":
            for cause in ("uncertain", "failed", "stuck"):
                delivery_alert(self.store, f"desk:{cause}-delivery:{key}", cause + "_delivery", {}, at,
                               self.standing_fn, clear=True)

    def _on_dispatch(self, row, at):
        """Bind once, then replace only this callback's own busy-refused ID under the same attempt and validity."""
        bound_mid = None
        def bind(info):
            nonlocal bound_mid
            with self.store.write("desk") as tx:
                if self.extra_guard is not None:
                    with self.store.read_snapshot() as snap:
                        if not self.extra_guard(snap):
                            raise DeliveryFenced("Desk's injected delivery predicate no longer holds")
                ownership = (" AND state='claimed' AND dispatched_message_id IS NULL" if bound_mid is None
                             else " AND state='dispatched' AND dispatched_message_id=?")
                previous = () if bound_mid is None else (bound_mid,)
                changed = tx.execute(
                    "UPDATE desk_deliveries SET state='dispatched', dispatched_session=?, dispatched_backend=?,"
                    " dispatched_message_id=?, message_sha256=COALESCE(?,message_sha256), dispatched_at_ms=?,"
                    " updated_at_ms=? WHERE delivery_key=? AND attempt_seq=?" + ownership
                    + " AND legacy_imported=0 AND " + VALIDITY_SQL,
                    (info["conversation"], info["backend"], info["message_id"], info.get("message_sha256"),
                     at, at, row["delivery_key"], row["attempt_seq"], *previous)).rowcount
                if not changed:
                    raise DeliveryFenced(f"Desk delivery attempt no longer owns {row['delivery_key']}")
                tx.execute("UPDATE desk_rulings SET delivery_state='dispatched' WHERE delivery_key=?",
                           (row["delivery_key"],))
            bound_mid = info["message_id"]
        return bind

    def _voice(self, row):
        import oc_steer
        with self.store.read_snapshot() as snap:
            run = dict(snap.read("SELECT * FROM desk_runs WHERE run_id=?", (row["run_id"],))[0])
            ruling = snap.read("SELECT outcome FROM desk_rulings WHERE ruling_id=?", (row["ruling_id"],))
        label = row["voice_label"] or run["desk_label"] or "Desk"
        rules = row["kind"] == "ruling_to_program" and bool(
            ruling and ruling[0][0] in ("settled", "going-ahead", "decided"))
        who = {"kind": "desk", "label": label, "reply": None, "conversation": run["desk_session"]}
        number = re.fullmatch(r"Desk-([0-9]+)", label)
        nnn = number.group(1) if number else None
        under = oc_steer.DESK_PERMISSION if rules else None
        voice = oc_steer.voice(who, rules, nnn, under)
        return {"sender": voice["sender"], "under": voice["under"], "reply": voice["reply"],
                "via": voice.get("via"), "rules": rules, "nnn": nnn, "who": who}, voice["kind"]

    def _direct(self, row, at):
        """Send as the numbered Desk, never a detached caller's implicit Manager identity."""
        import oc_steer
        label, _ = self._voice(row)
        if self.steer_fn is None and label["nnn"] is None:
            return self._settle(
                row["delivery_key"], "failed", at, attempt=row["attempt_seq"], native="failed",
                detail=f"NOT SENT: missing or invalid numeric Desk label {label['who']['label']!r};"
                       " expected Desk-NNN before invoking oc_steer.", clear_binding=True)
        # A short-lived input file is only the existing steer's text input, not a second delivery store.
        with tempfile.TemporaryDirectory(prefix="desk-send-") as folder:
            path = Path(folder) / "message.txt"
            path.write_text(row["message_text"], encoding="utf-8")
            argv = (["--manager", "primary"] if row["kind"] in ("ruling_to_manager", "card_notice")
                    and row["target_address"] == "role:primary" else [row["target_address"]])
            if label["nnn"] is not None:
                argv += ["--desk", label["nnn"]]
            argv += ["--queue", "--file", str(path)]
            if row["kind"] == "ruling_to_program":
                argv += ["--record"]
            argv += ["--rules", "--under", oc_steer.DESK_PERMISSION] if label["rules"] else ["--asks"]
            if row["fallback_program"]:
                argv += ["--fallback-program", row["fallback_program"]]
            try:
                on_dispatch = self._on_dispatch(row, at)
                if self.steer_fn is not None:
                    rc, output = self.steer_fn(argv, on_dispatch=on_dispatch)
                else:
                    buf = io.StringIO()
                    with redirect_stdout(buf), redirect_stderr(buf):
                        try:
                            ns = oc_steer.build_parser().parse_args(argv)
                            ns.on_dispatch = on_dispatch
                            rc = asyncio.run(oc_steer.run(ns))
                        except SystemExit as exc:
                            rc = exc.code if isinstance(exc.code, int) else 1
                    output = buf.getvalue()
            except DeliveryFenced:
                raise
            except Exception as exc:
                current = self._row(row["delivery_key"])
                if current["dispatched_message_id"] is not None:
                    return self.reconcile(row["delivery_key"], now_ms=at)
                return self._settle(row["delivery_key"], "failed", at, attempt=row["attempt_seq"], detail=str(exc))
        state = _send_state(rc, output)
        current = self._row(row["delivery_key"])
        if state == "failed" and current["dispatched_message_id"] is not None:
            if not _is_definite_pre_send_refusal(rc, output):
                state = "uncertain"
        return self._settle(row["delivery_key"], state, at, attempt=row["attempt_seq"], detail=output,
                            native=state, clear_binding=state == "failed")

    def _seats(self):
        if self.seats is None:
            self.seats = Seats(self.store)
        return self.seats

    def _door_records(self, row):
        # Read-only cross-module evidence. Never recreate an intent or use Door.send to recover one.
        with self.store.read_snapshot() as snap:
            return [dict(r) for r in snap.read(
                "SELECT * FROM engine_once WHERE key=? OR key LIKE ? ORDER BY intent_at, key",
                (row["door_key"], row["door_key"] + "@%"))]

    def _standing_receipt(self, row, send_key, receipt, at):
        self.desk.record_standing_receipt(row["delivery_key"], send_key, receipt, now_ms=at)
        self._alerts(row["delivery_key"], at)
        return self._outcome(row["delivery_key"])

    def _standing_query(self, row, records, at):
        if not records:
            return self._settle(row["delivery_key"], "uncertain", at,
                                detail="standing_role_claim_age_exceeded_6d_without_door_record")
        latest = records[-1]
        receipt = self._seats().door.receipt(latest["key"])
        if receipt is not None:
            return self._standing_receipt(row, latest["key"], receipt, at)
        return self._outcome(row["delivery_key"], "Door evidence is not yet readable")

    def _standing(self, row, at):
        label, kind = self._voice(row)
        try:
            got = self._seats().deliver(
                row["target_address"], row["message_text"], label=label, key=row["door_key"],
                sender=label["sender"], kind=kind,
                guard=standing_role_guard(row["delivery_key"], row["attempt_seq"], self.extra_guard))
        except OnceCancelled:
            records = self._door_records(row)
            return (self._standing_query(row, records, at) if records else self._outcome(row["delivery_key"]))
        except Unheld as exc:
            return self._standing_receipt(row, row["door_key"],
                Receipt(row["door_key"], "refused", "", None, str(exc)), at)
        except Exception as exc:
            records = self._door_records(row)
            if records:
                return self._standing_query(row, records, at)
            # An arbitrary exception does not prove pre-Door refusal.
            return self._settle(row["delivery_key"], "uncertain", at, attempt=row["attempt_seq"], detail=str(exc))
        return self._standing_receipt(row, got.receipt.key, got.receipt, at)

    def deliver(self, delivery_key: str, *, now_ms: int | None = None) -> DeliveryOutcome:
        at, row = _now(now_ms), self._row(delivery_key)
        if row is None or row["legacy_imported"]:
            return self._outcome(delivery_key)
        if row["state"] in ("dispatched", "uncertain") or row["dispatched_message_id"] is not None:
            return self.reconcile(delivery_key, now_ms=at)
        if row["state"] == "claimed" and row["route_kind"] == "standing_role":
            return self.recover_standing_claim(delivery_key, now_ms=at)
        claimed = self.claim_delivery(delivery_key, now_ms=at)
        if claimed is None:
            return self._outcome(delivery_key)
        return self._standing(claimed, at) if claimed["route_kind"] == "standing_role" else self._direct(claimed, at)

    def recover_standing_claim(self, delivery_key: str, *, pid: int | None = None,
                               start_ticks: str | None = None, unit: str | None = None,
                               now_ms: int | None = None) -> DeliveryOutcome:
        at, row = _now(now_ms), self._row(delivery_key)
        if (row is None or row["legacy_imported"] or row["route_kind"] != "standing_role"
                or row["state"] != "claimed" or process_alive(row["claim_pid"], row["claim_start_ticks"])):
            return self._outcome(delivery_key)
        seats = self._seats()
        # Includes every base and tenure-qualified intent, even if seats_deliveries was pruned.
        records = self._door_records(row)
        holder = seats.holder(row["target_address"].removeprefix("role:"))
        current = [r for r in records if json.loads(r["intent"]).get("session") == getattr(holder, "session", None)]
        with self.store.write("desk") as tx:
            effective = self._effective(tx, delivery_key)
        if current or not effective:
            if records:
                return self._standing_query(row, current or records, at)
            if row["first_claimed_at_ms"] is not None and at - row["first_claimed_at_ms"] < PROOF_HORIZON_MS:
                return self._settle(delivery_key, "superseded", at, attempt=row["attempt_seq"])
        young = (row["first_claimed_at_ms"] is not None
                 and at - row["first_claimed_at_ms"] < PROOF_HORIZON_MS)
        if not records and not young:
            return self._standing_query(row, [], at)
        predecessor = seats.door.receipt(row["door_key"]) if records else None
        gap = (predecessor is not None and predecessor.state == "delivered" and holder is not None
               and predecessor.session != holder.session and not current)
        if records and not gap:
            return self._standing_query(row, records, at)
        if not effective:
            return self._outcome(delivery_key)
        pid, ticks = _identity(pid, start_ticks)
        with self.store.write("desk") as tx:
            # Another recoverer or fate may have won while Door was queried.
            changed = tx.execute(
                "UPDATE desk_deliveries SET attempt_seq=attempt_seq+1, claim_pid=?, claim_start_ticks=?,"
                " claim_unit=?, claimed_at_ms=?, updated_at_ms=? WHERE delivery_key=? AND state='claimed'"
                " AND attempt_seq=? AND legacy_imported=0 AND " + VALIDITY_SQL,
                (pid, ticks, unit, at, at, delivery_key, row["attempt_seq"])).rowcount
            if not changed:
                return self._outcome(delivery_key)
            claimed = dict(tx.execute("SELECT * FROM desk_deliveries WHERE delivery_key=?", (delivery_key,)).fetchone())
        return self._standing(claimed, at)

    def reconcile(self, delivery_key: str, *, now_ms: int | None = None) -> DeliveryOutcome:
        at, row = _now(now_ms), self._row(delivery_key)
        if row is None or row["legacy_imported"] or row["state"] not in ("claimed", "dispatched", "uncertain"):
            return self._outcome(delivery_key)
        if row["route_kind"] == "standing_role":
            return self._standing_query(row, self._door_records(row), at)
        if row["dispatched_message_id"] is None:
            return self._outcome(delivery_key)
        try:
            if self.look_fn is None:
                # Backend is part of the bound identity, not a freshly resolved logical destination.
                from ..door import ClaudeAdapter, AgyAdapter, OpenCodeAdapter
                adapter = {"claude": ClaudeAdapter, "antigravity": AgyAdapter,
                           "opencode": OpenCodeAdapter}[row["dispatched_backend"]]()
                native = adapter.look(
                    row["dispatched_session"], row["dispatched_message_id"])
            else:
                native = self.look_fn(row["dispatched_session"], row["dispatched_message_id"])
        except Exception:
            return self._outcome(delivery_key, "Native receipt is unreachable; no absence was counted")
        state = native.get("state") if isinstance(native, dict) else getattr(native, "state", None)
        text = native.get("text") if isinstance(native, dict) else getattr(native, "text", None)
        if native is None or state == "absent":
            with self.store.write("desk") as tx:
                tx.execute("UPDATE desk_deliveries SET reconcile_checks=reconcile_checks+1"
                           " WHERE delivery_key=? AND attempt_seq=? AND dispatched_message_id=?"
                           " AND state='dispatched'", (delivery_key, row["attempt_seq"], row["dispatched_message_id"]))
                current = tx.execute("SELECT reconcile_checks FROM desk_deliveries WHERE delivery_key=?",
                                     (delivery_key,)).fetchone()[0]
            if current >= 2:
                return self._settle(delivery_key, "uncertain", at, attempt=row["attempt_seq"],
                                    detail="Bound native message absent after two positive checks", native=state)
            return self._outcome(delivery_key)
        if state in ADMITTED and text is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() == row["message_sha256"]:
            return self._settle(delivery_key, "delivered", at, attempt=row["attempt_seq"],
                                detail="Exact native identity and UTF-8 body verified", native=state)
        return self._settle(delivery_key, "uncertain", at, attempt=row["attempt_seq"], native=state,
                            detail="Bound native receipt has unreadable or mismatched text, or an unadmitted state")
