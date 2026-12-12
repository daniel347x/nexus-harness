"""The runtime mail worker (W2-A §6.6 item 3): custody, the accepted write mark and honest look-only recovery.

What a caller learns:

- ``MailWorker(store, runtime, …)`` drains one runtime's due looks and eligible message rows.
- ``take`` commits custody for one pending message: ``pending -> delivering`` plus one ``msg_attempts`` row in
  ``state='sending'`` with a minted native id, the composed body and its sha, the exact message version it took
  (``message_version``) and ``write_started_at=NULL``. Its due rows are keyset-paged in bounded batches, so rows
  that are unheld, busy or bound for another runtime can never hide an independently deliverable row behind them.
- ``deliver`` runs any closed-holder resume strictly before the write mark, then commits ``write_started_at`` in a
  fresh ``BEGIN IMMEDIATE`` that re-resolves the holder INSIDE that transaction and re-verifies witness, message
  state and custodied version, an ask's ``answered_by IS NULL``, tenure, socket pinning, ``not_before`` and the
  validity predicates, and only then calls the Door's prepared send outside every transaction. A scheduled wait's
  wake first reads the program records' cutover gate and its open wait inside that same ``"msg"`` transaction (no card
  flock): an unmigrated store raises ``ProgNotMigrated`` with the mark never stamped, and a cleared wait is withdrawn
  with the mark never stamped. A Desk row settles its mirror in the same literal outbox transaction. A W2-C cutover
  import in progress fences every entry point with zero mutations and zero native calls, and a pre-populated
  ``msg_messages.native_message_id`` is reused by the first take rather than reminted.
- ``look`` reads the native record of the exact message id: a found admission settles the message; an absent one on
  OpenCode may re-take the same id in ONE ``BEGIN IMMEDIATE`` that re-verifies the live holder, tenure, leg and
  validity and stamps the fresh write mark in that same transaction, while Claude and Neon never resend on absent
  evidence. A superseded retry, or a retake refused before its input, stays look-only ``uncertain``.
- ``run_once`` runs one bounded pass: due looks first, then up to ``MAX_TAKES`` takes/deliveries sharing one
  per-``(session, when)`` busy-skip set and one examined-row set, so a busy ``when='idle'`` row never starves a due
  ``when='now'`` row.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
import hashlib
import json
import os
import sqlite3
import time
from typing import Any, Iterator

import proc_witness

from .. import meta as engine_meta
from ..door import RESUME_FAILED, SEND_BUSY, Door, Native
from ..room import Room
from ..seats import Seats
from ..seats import address
from ..seats.address import Resolved, ResolveStatus
from ..store import ProgNotMigrated, Store, Tx
from .store import (Mail, WorkerWitness, ensure_seats_read_schemas, _should_return_unlive,
                    _checker_takes_tx, _call_validity_checker, _validity_checkers)
from .vocab import InvalidRecipient

RUNTIMES = frozenset({"claude", "opencode", "antigravity"})
LOOK_BACKOFF_S = (60.0, 120.0, 240.0, 480.0, 900.0, 1800.0, 3600.0)
UNCERTAIN_SURFACE_S = 86400.0
MAX_TAKES = 100
LOOK_PAGE = 100
TAKE_PAGE = 100                     # rows per keyset query in MailWorker.take
TAKE_PAGES = 20                     # the per-call safety cap: at most 2,000 due rows examined for one eligible take
ACTIVE_RANK = {"now": 0, "idle": 1}


def _runtime_of(session: str | None) -> str | None:
    """The runtime adapter a destination session id belongs to, or None for an unrecognized form."""
    if not session:
        return None
    if session.startswith("cc-"):
        return "claude"
    if session.startswith("ses_"):
        return "opencode"
    if session.startswith("agy-"):
        return "antigravity"
    return None


def _current_witness(unit: str) -> WorkerWitness:
    """This process's kernel witness, read through the one shared owner (never a private proc read)."""
    pw = proc_witness.proc_witness(os.getpid(), include_boot_id=True)
    if not pw:
        return WorkerWitness(boot_id="unknown", pid=os.getpid(), start_ticks=0, unit=unit)
    return WorkerWitness(boot_id=str(pw["boot_id"] or "unknown"), pid=int(pw["pid"]),
                         start_ticks=int(pw["start_ticks"]), unit=unit)


def _program_tenure_number(meta, program: str | None, session: str | None) -> int | None:
    """The program's tenure number for ``session`` when the current Conductor (or a listed tenure) is that session."""
    if meta is None or not program or not session:
        return None
    try:
        pview = meta.program(program, index_only=True)
    except Exception:  # noqa: BLE001 — an unreadable program gives no tenure number
        return None
    current = getattr(pview, "conductor", None)
    if isinstance(current, dict) and current.get("session") == session and current.get("number") is not None:
        return int(current["number"])
    for entry in getattr(pview, "tenures", ()) or ():
        if isinstance(entry, dict) and entry.get("session") == session and entry.get("number") is not None:
            return int(entry["number"])
    return None


def _delivered_scope_and_tenure(resolved: Resolved, meta) -> tuple[str | None, int | None]:
    """The canonical delivered scope and the holder's tenure number for one LIVE resolution."""
    if resolved.kind == "role":
        return (f"role:{resolved.role}",
                resolved.holder.number if resolved.holder is not None else None)
    if resolved.kind == "program":
        return (f"program:{resolved.program}",
                _program_tenure_number(meta, resolved.program, resolved.session))
    return (resolved.canonical, None)


def _next_backoff_s(attempt: Mapping[str, Any], now: float) -> float:
    """The first look backoff strictly greater than the elapsed uncertainty, capped at one hour."""
    elapsed = max(0.0, now - float(attempt["unknown_since"] or attempt["admitted_at"] or attempt["taken_at"]))
    for step in LOOK_BACKOFF_S:
        if step > elapsed:
            return step
    return LOOK_BACKOFF_S[-1]


def _is_wait_wake(msg: Mapping[str, Any]) -> bool:
    """Whether ``msg`` is a scheduled-wait wake whose open-wait authority lives in ``prog_records``."""
    about = msg.get("about")
    return (msg.get("kind") == "wake" and isinstance(about, str)
            and about.startswith("wait:") and bool(msg.get("program")))


def _prog_migrated(conn_or_tx) -> bool:
    """Read ``prog_meta['records_migrated_at']`` via Store or open Tx without importing ``engine.prog``."""
    sql = "SELECT value FROM prog_meta WHERE key = 'records_migrated_at'"
    try:
        if hasattr(conn_or_tx, "execute"):
            row = conn_or_tx.execute(sql).fetchone()
        else:
            rows = conn_or_tx.read(sql)
            row = rows[0] if rows else None
    except sqlite3.OperationalError:
        return False
    if row is None:
        return False
    try:
        float(row["value"])
    except (TypeError, ValueError):
        return False
    return True


def _tx_cutover_in_progress(tx: Tx) -> bool:
    """Whether a W2-C cutover import is in progress, read inside the caller's own transaction."""
    try:
        rows = tx.execute(
            "SELECT key, value, text_value FROM msg_counters WHERE key IN ('cutover_state', 'cutover_phase')"
        ).fetchall()
    except sqlite3.OperationalError:
        return False
    by_key = {str(row["key"]): (int(row["value"]), str(row["text_value"] or "")) for row in rows}
    if by_key.get("cutover_state") == (1, "live"):
        return False
    phase = by_key.get("cutover_phase")
    if phase is None:
        return False
    return phase[0] not in (0, 4) or phase[1] not in ("pre_cutover", "live")


# @beacon[
#   id=msg@MailWorker,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=One runtime's delivery worker: bounded take/deliver/look over the mailbox, custody before any native call, any closed-holder resume strictly before the accepted write mark, a scheduled wait's wake fenced by prog_meta's records_migrated_at gate and prog_records' open wait before the write mark and re-read under it (no card flock; a cleared wait is withdrawn unstamped), the write mark in a fresh BEGIN IMMEDIATE that re-resolves the live holder and re-verifies every precondition including the custodied message version and an ask's unanswered state, typed busy/refusal settlement with per-(session, when) busy-skip, keyset-paged due rows so foreign, unheld or busy rows never hide a deliverable one, every Desk row's withdrawal, delivery, uncertainty and consumption change mirrored in the same literal ("msg","desk") outcome transaction, every entry point fenced with zero mutations and zero native calls while a W2-C cutover import is in progress, a pre-populated msg_messages.native_message_id reused by the first take rather than reminted, and look-only uncertainty recovery that re-takes an OpenCode id in one transaction with its fresh write mark already stamped only where the backend proves once-per-id; its constructor applies the Seats read-path schemas outside every transaction first, so the write mark and the retake resolve the holder inside BEGIN IMMEDIATE without a widening seats write.,
# ]
class MailWorker:
    """Drain one runtime's mailbox: eligible takes, accepted write marks, prepared sends and look-only recovery."""

    def __init__(
        self,
        store: Store,
        runtime: str,
        *,
        door: Door | None = None,
        mail: Mail | None = None,
        unit: str | None = None,
        clock=time.time,
        witness: WorkerWitness | None = None,
    ):
        if runtime not in RUNTIMES:
            raise ValueError(f"runtime is one of {sorted(RUNTIMES)}, not {runtime!r}")
        self.store = store
        self.runtime = runtime
        self.clock = clock
        self.unit = unit or f"oc-mail-{runtime}.service"
        if mail is not None:
            self.mail = mail
            self.door = door if door is not None else (getattr(mail, "door", None) or Door(store))
        else:
            self.door = door if door is not None else Door(store)
            seats = Seats(store, door=self.door)
            meta_reader = engine_meta.Meta(store)
            from ..desk import mirror_mail
            self.mail = Mail(store, seats, meta=meta_reader, door=self.door, clock=clock,
                             desk_mirror=mirror_mail)
        # The accepted write mark (deliver's Step B) and the OpenCode retake re-resolve the holder INSIDE BEGIN
        # IMMEDIATE; address.resolve reads the Seats read-path schemas lazily, so those one-time schema writes must
        # land here, before any mailbox transaction opens (a widening write inside one is refused).
        ensure_seats_read_schemas(store, self.mail.seats)
        self.witness = witness if witness is not None else _current_witness(self.unit)
        self._busy_skip: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------ resolution & validity

    def _resolve_target(self, msg: Mapping[str, Any]) -> tuple[Resolved, bool, str | None]:
        """Resolve one pending row, pin a socket occupant and verify any Conductor redirect's live hold."""
        resolved = address.resolve(
            self.mail.seats, msg["recipient"], meta=self.mail.meta, index_only=True,
            fallback_program=msg["program"], wake_landed=bool(msg["wake_landed"]),
            no_redirect=bool(msg["no_redirect"]),
        )
        if resolved.status == ResolveStatus.LIVE and resolved.kind == "socket":
            changed = ((msg["intended_session"] and resolved.session != msg["intended_session"])
                       or (msg["intended_leg"] and resolved.leg_id != msg["intended_leg"]))
            if changed:
                owner_prog = msg["program"] or resolved.program
                if owner_prog and not msg["no_redirect"]:
                    cond = address.resolve(self.mail.seats, f"program:{owner_prog}", meta=self.mail.meta,
                                           index_only=True)
                    header = (f"{msg['recipient']} occupant changed; "
                              f"routed to {owner_prog}'s current Conductor.")
                    return cond, True, header
                return (Resolved(msg["recipient"], "socket", target=resolved.socket,
                                 status=ResolveStatus.LANDED, session=None, canonical=resolved.canonical,
                                 socket=resolved.socket, program=owner_prog,
                                 reason="intended socket occupant changed"), False, None)
        if (str(msg["recipient"]).startswith("socket:") and resolved.kind == "program"
                and resolved.status == ResolveStatus.LIVE):
            program_ok = not msg["program"] or resolved.program == msg["program"]
            hold = None
            if program_ok:
                hold = Room.over(self.store, meta=self.mail.meta, seats=self.mail.seats,
                                 clock=self.clock).holds(
                    f"program:{resolved.program}", session=resolved.session, index_only=True
                )["data"]["ok"]
            if hold is None:
                return (Resolved(msg["recipient"], "program", target=resolved.program,
                                 status=ResolveStatus.UNKNOWN, session=None, canonical=resolved.canonical,
                                 program=resolved.program, reason="redirect target hold unknown"), False, None)
            if not program_ok or hold is not True:
                return (Resolved(msg["recipient"], "program", target=resolved.program,
                                 status=ResolveStatus.NOT_LIVE, session=None, canonical=resolved.canonical,
                                 program=resolved.program,
                                 reason="redirect target does not hold program"), False, None)
            return (resolved, True,
                    resolved.redirect or f"Redirected from {msg['recipient']} to {resolved.canonical}.")
        return resolved, bool(resolved.redirect), resolved.redirect

    def _check_validity(self, msg: Mapping[str, Any], ts: float, *,
                        resolved: Resolved | None = None, tx=None) -> tuple[str, str | None]:
        """Re-check ``not_before``, the source validity predicates and a handover presentation's review state.

        A ``handover:M-`` presentation carrying ``intended_session`` must name the CURRENT live holder: when a
        ``resolved`` object is supplied, the stored obligation owner is not enough and a presentation addressed to a
        session that no longer holds the address withdraws as ``review_owner_changed`` (its key stays rearmable).

        The source validity predicates run with the accepting transaction when one is open (the docket's
        ``instruction_valid`` fence, called ``(tx, message)``); a predicate that needs a transaction and meets none
        here is left to the in-transaction re-check in :meth:`take`. A W3-A Desk ruling carrier (``about='D-n'`` with
        a ``desk:ruling:<DR-…>`` key) must pass BOTH the docket fence and the Desk ruling's delivery validity."""
        if msg["not_before"] is not None and float(msg["not_before"]) > ts:
            return "not_before", "not_before in future"
        about = msg["about"] or ""
        for checker in _validity_checkers(self.mail, msg):
            if tx is None and _checker_takes_tx(checker):
                continue   # a transaction-scoped fence is re-checked inside the accepting transaction
            try:
                ok, reason = _call_validity_checker(checker, tx, dict(msg))
            except Exception as exc:  # noqa: BLE001 — a failed validity read fails closed, pending for review
                return "validity_error", f"{type(exc).__name__}: {exc}"
            if not ok:
                return "invalid_withdraw", reason or "source validity predicate returned False"
        if about.startswith("handover:M-"):
            try:
                orig_id = int(about[len("handover:M-"):])
            except ValueError:
                return "invalid_withdraw", "review_owner_changed"
            first_sql = "SELECT consumed_state FROM msg_messages WHERE id = ?"
            second_sql = "SELECT state, owner_session FROM msg_handover_obligations WHERE message = ?"
            if tx is not None:
                orig = tx.execute(first_sql, (orig_id,)).fetchall()
                ob = tx.execute(second_sql, (orig_id,)).fetchall()
            else:
                orig = self.store.read(first_sql, (orig_id,))
                ob = self.store.read(second_sql, (orig_id,))
            if (not ob or ob[0]["state"] != "open"
                    or (orig and orig[0]["consumed_state"] == "consumed")
                    or (msg["intended_session"] and ob[0]["owner_session"] != msg["intended_session"])):
                return "invalid_withdraw", "review_owner_changed"
            if msg["intended_session"] and resolved is not None and not (
                    resolved.status == ResolveStatus.LIVE and resolved.session == msg["intended_session"]):
                return "invalid_withdraw", "review_owner_changed"
        return "ok", None

    def _compose_body(self, tx, msg: Mapping[str, Any], resolved: Resolved,
                      redirect_header: str | None, ts: float) -> tuple[str, str, list[int]]:
        """Compose the exact body: any redirect header, an ask's reply line, carried notes, then the original body."""
        base_body = msg["body"] or ""
        note_rows: list[Any] = []
        if resolved.kind == "program" and resolved.program and msg["kind"] != "note":
            note_rows = tx.execute(
                'SELECT id, body FROM msg_messages WHERE state = \'pending\' AND "when" = \'with_next\' '
                'AND recipient = ? AND (not_before IS NULL OR not_before <= ?) AND id != ? '
                'ORDER BY due_at ASC, id ASC LIMIT 20',
                (f"program:{resolved.program}", ts, msg["id"]),
            ).fetchall()
        carried_note_ids = [int(r["id"]) for r in note_rows]
        parts: list[str] = []
        if redirect_header:
            parts.append(f"[{redirect_header}]")
        if msg["kind"] == "ask" and msg["when"] == "now":
            parts.append(f"[Message M-{msg['id']} — reply with: oc.sh room answer M-{msg['id']} --file F]")
        for nr in note_rows:
            parts.append(f"[Note M-{nr['id']}]\n{nr['body'] or ''}")
        composed_body = ("\n\n".join(parts) + "\n\n" + base_body) if parts else base_body
        body_sha = hashlib.sha256(composed_body.encode("utf-8")).hexdigest()
        return composed_body, body_sha, carried_note_ids

    # ------------------------------------------------------------------ custody

    # @beacon[
    #   id=msg@MailWorker.take,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Commit custody for one eligible pending row: skip an unmigrated scheduled wait's wake untouched in pending with zero msg_attempts and zero waiting_for mutation, keyset-page the due rows in bounded batches so unheld, busy or other-runtime rows never hide a deliverable one, resolve and pin each first, skip non-LIVE rows into their typed waiting states (LANDED/SEALED return to sender), then in one BEGIN IMMEDIATE re-read message and version, assert at most one sending attempt for the session, re-check not_before and the source validity predicates inside the accepting transaction (a fenced instruction withdrawn why='fenced'), compose the exact body, reuse a pre-populated msg_messages.native_message_id on the first take (else mint one), and CAS pending->delivering plus one sending attempt with write_started_at NULL and the taken message version recorded; a cutover import in progress returns None before any write, outside and inside BEGIN IMMEDIATE.,
    # ]
    def take(self, now: float | None = None, busy_skip: set[tuple[str, str]] | None = None,
             *, seen: set[int] | None = None) -> dict | None:
        """Take one eligible pending row into custody, or None when nothing is eligible.

        Due rows are read in keyset pages ordered by ("when" rank, due_at, id) until one is taken, the due set is
        exhausted, or ``TAKE_PAGES`` pages were examined; ``seen`` (one ``run_once`` pass's examined set) keeps a row
        that was already skipped in this pass from being resolved again."""
        ts = float(self.clock()) if now is None else float(now)
        if self.mail.cutover_in_progress():
            return None
        skip = busy_skip if busy_skip is not None else self._busy_skip
        examined = seen if seen is not None else set()
        after: tuple[int, float, int] | None = None
        for _ in range(TAKE_PAGES):
            page = self._take_page(ts, after, TAKE_PAGE)
            if not page:
                return None
            for candidate in page:
                row = dict(candidate)
                after = (ACTIVE_RANK.get(str(row["when"]), 1), float(row["due_at"]), int(row["id"]))
                if int(row["id"]) in examined:
                    continue
                examined.add(int(row["id"]))
                if _is_wait_wake(row) and not _prog_migrated(self.store):
                    continue   # W4-B: an unmigrated scheduled wait's wake stays pending, untouched
                resolved, is_redirect, redirect_header = self._resolve_target(row)
                if resolved.status != ResolveStatus.LIVE or not resolved.session:
                    self._dispose_unlive(row, resolved, ts)
                    continue
                target_session = resolved.session
                if _runtime_of(target_session) != self.runtime:
                    continue
                if (target_session, row["when"]) in skip:
                    continue
                v_state, v_why = self._check_validity(row, ts, resolved=resolved)
                if v_state == "invalid_withdraw":
                    self._withdraw_row(row, v_why or "source validity predicate returned False", ts)
                    continue
                if v_state == "not_before":
                    self._set_waiting(row["id"], "not_before")
                    continue
                if v_state == "validity_error":
                    self._set_waiting(row["id"], "invalid")
                    continue
                target_leg = resolved.leg_id
                scope, tenure = _delivered_scope_and_tenure(resolved, self.mail.meta)
                with self.store.write("msg") as tx:
                    if _tx_cutover_in_progress(tx):
                        return None
                    cur = tx.execute("SELECT * FROM msg_messages WHERE id = ?", (row["id"],)).fetchone()
                    if cur is None or cur["state"] != "pending" or cur["version"] != row["version"]:
                        continue
                    if _is_wait_wake(dict(cur)) and not _prog_migrated(tx):
                        continue
                    busy = tx.execute(
                        "SELECT 1 FROM msg_attempts WHERE session = ? AND state = 'sending' LIMIT 1",
                        (target_session,),
                    ).fetchone()
                    if busy:
                        continue
                    if cur["not_before"] is not None and float(cur["not_before"]) > ts:
                        tx.execute("UPDATE msg_messages SET waiting_for = 'not_before' "
                                   "WHERE id = ? AND state = 'pending'", (cur["id"],))
                        continue
                    v_state, v_why = self._check_validity(dict(cur), ts, resolved=resolved, tx=tx)
                    if v_state == "invalid_withdraw":
                        tx.execute(
                            "UPDATE msg_messages SET state = 'withdrawn', why = ?, settled_at = ?, waiting_for = NULL, "
                            "version = version + 1 WHERE id = ? AND state = 'pending'",
                            (v_why or "source validity predicate returned False", ts, cur["id"]))
                        tx.event("mail.withdrawn", at=ts, program=cur["program"], subject=f"M-{cur['id']}",
                                 module="msg", by="engine",
                                 why=v_why or "source validity predicate returned False", auto=True)
                        continue
                    if v_state == "not_before":
                        tx.execute("UPDATE msg_messages SET waiting_for = 'not_before' "
                                   "WHERE id = ? AND state = 'pending'", (cur["id"],))
                        continue
                    if v_state == "validity_error":
                        tx.execute("UPDATE msg_messages SET waiting_for = 'invalid' "
                                   "WHERE id = ? AND state = 'pending'", (cur["id"],))
                        continue
                    composed_body, body_sha, carried_note_ids = self._compose_body(
                        tx, dict(cur), resolved, redirect_header if is_redirect else None, ts)
                    next_n = int(tx.execute(
                        "SELECT COALESCE(MAX(n), 0) + 1 FROM msg_attempts WHERE message = ?",
                        (cur["id"],)).fetchone()[0])
                    pinned_id = cur["native_message_id"]
                    if next_n == 1 and isinstance(pinned_id, str) and pinned_id.strip():
                        native_id = pinned_id
                    else:
                        native_id = self.door.mint_id(target_session)
                    changed = tx.execute(
                        "UPDATE msg_messages SET state = 'delivering', waiting_for = NULL, version = version + 1 "
                        "WHERE id = ? AND state = 'pending' AND version = ?",
                        (cur["id"], cur["version"])).rowcount
                    if changed != 1:
                        continue
                    cursor = tx.execute(
                        "INSERT INTO msg_attempts(message, n, state, requested_by, worker_boot_id, worker_pid, "
                        "worker_start_ticks, worker_unit, taken_at, session, target_leg, tenure, adapter, resumed, "
                        "native_message_id, body_sha, composed_body, carried_note_ids, write_started_at, version, "
                        "message_version) "
                        "VALUES (?, ?, 'sending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, NULL, 1, ?)",
                        (cur["id"], next_n, self.runtime, self.witness.boot_id, self.witness.pid,
                         self.witness.start_ticks, self.witness.unit, ts, target_session, target_leg, tenure,
                         self.runtime, native_id, body_sha, composed_body, json.dumps(carried_note_ids),
                         int(cur["version"]) + 1),
                    )
                    attempt_id = int(cursor.lastrowid)
                    return dict(tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (attempt_id,)).fetchone())
            if len(page) < TAKE_PAGE:
                return None
        return None

    def _take_page(self, ts: float, after: tuple[int, float, int] | None,
                   limit: int) -> list[Any]:
        """One keyset page of due pending rows ordered by ("when" rank, due_at, id) strictly after ``after``."""
        clause = ""
        keyset: list[Any] = []
        if after is not None:
            rank, due_at, last_id = after
            clause = ('AND (CASE "when" WHEN \'now\' THEN 0 ELSE 1 END > ? '
                      'OR (CASE "when" WHEN \'now\' THEN 0 ELSE 1 END = ? AND due_at > ?) '
                      'OR (CASE "when" WHEN \'now\' THEN 0 ELSE 1 END = ? AND due_at = ? AND id > ?)) ')
            keyset = [rank, rank, due_at, rank, due_at, last_id]
        return self.store.read(
            'SELECT * FROM msg_messages WHERE state = \'pending\' AND "when" IN (\'now\', \'idle\') '
            'AND due_at <= ? AND (not_before IS NULL OR not_before <= ?) ' + clause +
            'ORDER BY CASE "when" WHEN \'now\' THEN 0 ELSE 1 END, due_at ASC, id ASC LIMIT ?',
            (ts, ts, *keyset, limit),
        )

    def _dispose_unlive(self, row: Mapping[str, Any], resolved: Resolved, ts: float) -> None:
        """Maintain a non-LIVE row: a clean return to its sender when the address is gone, typed waiting otherwise."""
        if _should_return_unlive(resolved):
            current = self.store.read("SELECT state FROM msg_messages WHERE id = ?", (row["id"],))
            if not current or current[0]["state"] != "pending":
                return
            why = resolved.reason or resolved.status.value
            if str(row["key"]).startswith("desk:") and self.mail.desk_mirror is not None:
                extra, mirror = ("desk",), self.mail.desk_mirror
            elif self.mail.return_mirror is not None:
                extra, mirror = ("seats",), self.mail.return_mirror
            else:
                extra, mirror = (), None
            self.mail.settle(row["id"], attempt_id=None, state="returned",
                             extra_modules=extra, mirror_fn=mirror, why=why)
            return
        status = resolved.status
        if status in (ResolveStatus.UNKNOWN, ResolveStatus.UNHELD, ResolveStatus.NOT_LIVE):
            target = "unknown_coverage" if status == ResolveStatus.UNKNOWN else "no_live_holder"
            if row["waiting_for"] != target:
                with self.store.write("msg") as tx:
                    tx.execute("UPDATE msg_messages SET waiting_for = ? WHERE id = ? AND state = 'pending'",
                               (target, row["id"]))
            return

    def _set_waiting(self, message_id: int, target: str) -> None:
        with self.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET waiting_for = ? WHERE id = ? AND state = 'pending'",
                       (target, message_id))

    def _withdraw_row(self, row: Mapping[str, Any], why: str, ts: float) -> None:
        use_desk = self.mail.desk_mirror is not None and str(row["key"]).startswith("desk:")
        with self._outcome_tx(use_desk) as tx:
            current = tx.execute("SELECT * FROM msg_messages WHERE id = ?", (row["id"],)).fetchone()
            if current is None or current["state"] != "pending":
                return
            tx.execute(
                "UPDATE msg_messages SET state = 'withdrawn', why = ?, settled_at = ?, waiting_for = NULL, "
                "version = version + 1 WHERE id = ? AND state = 'pending'",
                (why, ts, row["id"]),
            )
            if use_desk:
                updated_msg = dict(tx.execute(
                    "SELECT * FROM msg_messages WHERE id = ?", (row["id"],)).fetchone())
                self.mail.desk_mirror(tx, updated_msg, None)
            tx.event("mail.withdrawn", at=ts, program=current["program"], subject=f"M-{row['id']}",
                     module="msg", by="engine", why=why, auto=True)

    # ------------------------------------------------------------------ delivery

    def _resume_claude(self, attempt: Mapping[str, Any]) -> tuple[bool, bool]:
        """Resume one closed Claude holder through the existing gate seam; (resume_ok, resumed)."""
        import oc_backend
        import oc_claude
        import oc_steer
        try:
            host = oc_claude.connect(require_seats=False, wait=False)
            record = host.call("state", execution_id=attempt["session"], wait=False)
            verdict, _reason = oc_steer.claude_gate(
                record, oc_steer.claude_recovery(host, attempt["session"], record, wait=False),
                steers=oc_claude.host_steers(host),
                records_escalations=oc_claude.host_records_escalations(host),
                manager=True,
                stuck=oc_claude.undelivered(host, attempt["session"], record, wait=False),
            )
            if verdict == "resume":
                host.call("resume", execution_id=attempt["session"])
                oc_claude.wait_ready(host, attempt["session"])
                return True, True
            if verdict in ("open", "steer"):
                return True, False
            return False, False
        except (oc_backend.SeatError, oc_claude.NotSent, Exception):  # noqa: BLE001 — no resume, no send
            return False, False

    def _resume_neon(self, attempt: Mapping[str, Any]) -> tuple[bool, bool]:
        """Resume one closed Neon frontend in place, always with ``reopen=False``; (resume_ok, resumed)."""
        import oc_agy
        try:
            out = oc_agy.resume_frontend(attempt["session"], reopen=False)
            if isinstance(out, dict) and out.get("ok") is True:
                return True, True
        except Exception:  # noqa: BLE001 — a failed resume refuses the send, never a resend
            pass
        return False, False

    @contextmanager
    def _outcome_tx(self, use_desk: bool) -> Iterator[Tx]:
        """The one outcome transaction: the literal ``("msg", "desk")`` pair only when a Desk row's mirror runs."""
        if use_desk:
            with self.store.write(("msg", "desk")) as tx:
                yield tx
        else:
            with self.store.write("msg") as tx:
                yield tx

    # @beacon[
    #   id=msg@MailWorker.deliver,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
#   comment=Deliver one custodied attempt: any closed-holder resume runs first with zero transaction held and write_started_at still NULL; a scheduled wait's wake then re-checks prog_meta's cutover gate and its open prog_records wait inside the same transaction (no card flock: an unmigrated store raises ProgNotMigrated before Step A and never stamps the mark) and withdraws a cleared wait with the mark never stamped; a fresh BEGIN IMMEDIATE re-resolves the live holder INSIDE it — so a handover committed just before it abandons with zero sends — and re-verifies witness, message delivering state, the custodied message version, an ask's unanswered state, not_before, the source validity predicates inside that transaction (a superseded instruction withdrawn with its exact reason), holder/tenure/(target_session, target_leg)/intended_* and the redirect hold before CAS-stamping write_started_at, and only then does Door.send_prepared run outside every transaction and every flock; failure abandons the unsent attempt, admission records delivered (a Desk row mirroring in the same literal ("msg","desk") transaction), a typed refusal returns the row to pending with the busy-skip (a same-id retake instead stays look-only uncertain), an invalid Desk identity withdraws and mirrors, and anything else becomes look-only uncertain with its Desk mirror in that same transaction, while a cutover import in progress is fenced with zero sends both before the resume and inside Step B before the write mark is stamped.,
    # ]
    def deliver(self, attempt_row: Mapping[str, Any], now: float | None = None, *,
                busy_skip: set[tuple[str, str]] | None = None) -> dict:
        """Deliver one attempt: pre-mark resume, accepted write mark, prepared send, outcome CAS."""
        ts = float(self.clock()) if now is None else float(now)
        if self.mail.cutover_in_progress():
            return {"outcome": "fenced", "reason": "cutover_in_progress"}
        skip = busy_skip if busy_skip is not None else self._busy_skip
        attempt_rows = self.store.read("SELECT * FROM msg_attempts WHERE id = ?", (attempt_row["id"],))
        msg_rows = self.store.read("SELECT * FROM msg_messages WHERE id = ?", (attempt_row["message"],))
        if not attempt_rows or not msg_rows:
            return {"outcome": "stale"}
        attempt, msg = dict(attempt_rows[0]), dict(msg_rows[0])
        if attempt["state"] != "sending" or not self._witness_matches(attempt):
            return {"outcome": "stale"}
        is_wait_wake = _is_wait_wake(msg)
        wait_id = msg["about"][len("wait:"):] if is_wait_wake else None
        if is_wait_wake and not _prog_migrated(self.store):
            raise ProgNotMigrated("prog_records migration pending")

        # Step A — pre-mark closed-holder resume: no transaction, write_started_at stays NULL.
        pre_res, _, _ = self._resolve_target(msg)
        holder_state = pre_res.holder_state
        if holder_state is None and self.mail.meta is not None:
            try:
                holder_state = getattr(
                    self.mail.meta.session(attempt["session"], index_only=True), "lifecycle_state", None)
            except Exception:  # noqa: BLE001 — an unreadable holder is not a reason to resume
                holder_state = None
        resumed = False
        if (holder_state == "closed" and pre_res.status == ResolveStatus.LIVE
                and pre_res.session == attempt["session"] and msg["state"] == "delivering"):
            if self.runtime == "claude":
                resume_ok, resumed = self._resume_claude(attempt)
            elif self.runtime == "antigravity":
                resume_ok, resumed = self._resume_neon(attempt)
            else:
                resume_ok = True
            if not resume_ok:
                with self.store.write("msg") as tx:
                    changed = tx.execute(
                        "UPDATE msg_attempts SET state = 'refused', refusal = 'resume_failed', "
                        "version = version + 1 WHERE id = ? AND state = 'sending' AND write_started_at IS NULL "
                        "AND worker_boot_id = ? AND worker_pid = ? AND worker_start_ticks = ?",
                        (attempt["id"], self.witness.boot_id, self.witness.pid,
                         self.witness.start_ticks)).rowcount
                    if changed == 1:
                        tx.execute(
                            "UPDATE msg_messages SET state = 'pending', waiting_for = 'resume_failed', "
                            "version = version + 1 WHERE id = ? AND state = 'delivering'",
                            (msg["id"],))
                return {"outcome": "refused", "code": RESUME_FAILED}

        # Step B — the accepted write mark, in one fresh BEGIN IMMEDIATE. A scheduled wait's wake is verified inside
        # this same transaction against prog_records (no card flock), and the transaction is released before Step C's
        # native call.
        resolved, is_redirect, redirect_header = self._resolve_target(msg)
        use_desk = self.mail.desk_mirror is not None and str(msg["key"]).startswith("desk:")

        with self._outcome_tx(use_desk) as tx:
            if _tx_cutover_in_progress(tx):
                return {"outcome": "fenced", "reason": "cutover_in_progress"}
            # W4-B: the cutover gate is read FIRST, before any custody row is touched, so an unmigrated store fails
            # closed (ProgNotMigrated) with the attempt unmarked and the wake still pending.
            if is_wait_wake and not _prog_migrated(tx):
                raise ProgNotMigrated("prog_records migration pending")

            cur_a = tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (attempt["id"],)).fetchone()
            cur_m = tx.execute("SELECT * FROM msg_messages WHERE id = ?", (msg["id"],)).fetchone()
            if (cur_a is None or cur_a["state"] != "sending"
                    or not self._witness_matches(dict(cur_a)) or cur_a["write_started_at"] is not None):
                return {"outcome": "stale"}
            cur_a = dict(cur_a)
            cur_m = dict(cur_m) if cur_m is not None else None
            if cur_m is None or cur_m["state"] != "delivering":
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                return {"outcome": "abandoned", "reason": "message_state_changed"}
            expected_version = cur_a["message_version"] if "message_version" in cur_a else None
            answered = str(cur_m["kind"]) == "ask" and cur_m["answered_by"] is not None
            if answered or (expected_version is not None and int(cur_m["version"]) != int(expected_version)):
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                if answered:
                    tx.execute("UPDATE msg_messages SET state = 'withdrawn', why = 'answered_before_delivery', "
                               "settled_at = ?, waiting_for = NULL, version = version + 1 "
                               "WHERE id = ? AND state = 'delivering'", (ts, cur_m["id"]))
                    tx.event("mail.withdrawn", at=ts, program=cur_m["program"], subject=f"M-{cur_m['id']}",
                             module="msg", by="engine", why="answered_before_delivery", auto=True)
                    return {"outcome": "abandoned", "reason": "answered_before_delivery"}
                tx.execute("UPDATE msg_messages SET state = 'pending', waiting_for = NULL, "
                           "version = version + 1 WHERE id = ? AND state = 'delivering'", (cur_m["id"],))
                return {"outcome": "abandoned", "reason": "message_version_changed"}
            if cur_m["not_before"] is not None and float(cur_m["not_before"]) > ts:
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                tx.execute("UPDATE msg_messages SET state = 'pending', waiting_for = 'not_before', "
                           "version = version + 1 WHERE id = ? AND state = 'delivering'",
                           (cur_m["id"],))
                return {"outcome": "abandoned", "reason": "not_before"}
            if is_wait_wake and not tx.execute(
                    "SELECT 1 FROM prog_records WHERE program = ? AND kind = 'wait' AND id = ? AND ended_at IS NULL",
                    (cur_m["program"], wait_id)).fetchone():
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                tx.execute("UPDATE msg_messages SET state = 'withdrawn', why = 'wait_cleared', settled_at = ?, "
                           "waiting_for = NULL, version = version + 1 WHERE id = ? AND state = 'delivering'",
                           (ts, cur_m["id"]))
                tx.event("mail.withdrawn", at=ts, program=cur_m["program"], subject=f"M-{cur_m['id']}",
                         module="msg", by="engine", why="wait_cleared", auto=True)
                return {"outcome": "abandoned", "reason": "wait_cleared"}
            resolved, is_redirect, redirect_header = self._resolve_target(cur_m)
            scope, cur_tenure = _delivered_scope_and_tenure(resolved, self.mail.meta)
            pin = (resolved.status == ResolveStatus.LIVE and resolved.session == cur_a["session"]
                   and cur_tenure == cur_a["tenure"])
            if pin and resolved.kind == "socket":
                pin = (resolved.leg_id == cur_a["target_leg"]
                       and (not cur_m["intended_session"] or resolved.session == cur_m["intended_session"])
                       and (not cur_m["intended_leg"] or resolved.leg_id == cur_m["intended_leg"]))
            if pin and str(cur_m["recipient"]).startswith("socket:") and resolved.kind == "program":
                pin = (cur_a["target_leg"] is None and not cur_m["no_redirect"]
                       and (not cur_m["program"] or resolved.program == cur_m["program"])
                       and Room.over(self.store, meta=self.mail.meta, seats=self.mail.seats,
                                     clock=self.clock).holds(
                           f"program:{resolved.program}", session=resolved.session, index_only=True
                       )["data"]["ok"] is True)
            if not pin:
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                wf = ("unknown_coverage" if resolved.status == ResolveStatus.UNKNOWN else
                      "no_live_holder" if (resolved.status in (ResolveStatus.UNHELD, ResolveStatus.NOT_LIVE)
                                           and not _should_return_unlive(resolved))
                      else None)
                tx.execute("UPDATE msg_messages SET state = 'pending', waiting_for = ?, version = version + 1 "
                           "WHERE id = ? AND state = 'delivering'", (wf, cur_m["id"]))
                return {"outcome": "abandoned", "reason": "pin_or_holder_changed"}
            v_state, v_why = self._check_validity(cur_m, ts, resolved=resolved, tx=tx)
            if v_state == "invalid_withdraw":
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                tx.execute("UPDATE msg_messages SET state = 'withdrawn', why = ?, settled_at = ?, "
                           "waiting_for = NULL, version = version + 1 WHERE id = ? AND state = 'delivering'",
                           (v_why, ts, cur_m["id"]))
                if use_desk:
                    updated_msg = dict(tx.execute(
                        "SELECT * FROM msg_messages WHERE id = ?", (cur_m["id"],)).fetchone())
                    updated_attempt = dict(tx.execute(
                        "SELECT * FROM msg_attempts WHERE id = ?", (cur_a["id"],)).fetchone())
                    self.mail.desk_mirror(tx, updated_msg, updated_attempt)
                tx.event("mail.withdrawn", at=ts, program=cur_m["program"], subject=f"M-{cur_m['id']}",
                         module="msg", by="engine", why=v_why, auto=True)
                return {"outcome": "abandoned", "reason": v_why}
            if v_state == "validity_error":
                tx.execute("UPDATE msg_attempts SET state = 'abandoned', version = version + 1 "
                           "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL",
                           (cur_a["id"],))
                tx.execute("UPDATE msg_messages SET state = 'pending', waiting_for = 'invalid', "
                           "version = version + 1 WHERE id = ? AND state = 'delivering'",
                           (cur_m["id"],))
                return {"outcome": "abandoned", "reason": v_why}
            stamped = tx.execute(
                "UPDATE msg_attempts SET write_started_at = ?, resumed = ?, version = version + 1 "
                "WHERE id = ? AND state = 'sending' AND write_started_at IS NULL "
                "AND worker_boot_id = ? AND worker_pid = ? AND worker_start_ticks = ?",
                (ts, 1 if resumed else 0, cur_a["id"], self.witness.boot_id, self.witness.pid,
                 self.witness.start_ticks),
            )
            if stamped.rowcount != 1:
                return {"outcome": "stale"}

        return self._send_and_settle(cur_a, cur_m, scope, cur_tenure, resumed=bool(resumed), skip=skip,
                                     retry=False)

    def _send_and_settle(self, cur_a: dict, cur_m: dict, scope: str | None, cur_tenure: int | None, *,
                         resumed: bool, skip: set[tuple[str, str]], retry: bool) -> dict:
        """The prepared send strictly outside every transaction and its outcome CAS on this custodian.

        ``retry`` marks an OpenCode same-id re-take: a pre-input refusal or an unknown outcome there returns the
        attempt and its message to look-only ``uncertain`` under the SAME native id, never to ``pending`` for a new
        one."""
        # The native call, strictly outside every transaction.
        body_to_send = cur_a["composed_body"] if cur_a["composed_body"] is not None else (cur_m["body"] or "")
        stamp = json.loads(cur_m["stamp"]) if cur_m["stamp"] else None
        mail_meta = {"mail_id": int(cur_m["id"]), "mail_kind": str(cur_m["kind"]),
                     "author_kind": str(cur_m["author_kind"]), "sender_addr": str(cur_m["sender"])}
        try:
            native = self.door.send_prepared(
                cur_a["session"], body_to_send, message_id=cur_a["native_message_id"],
                when=cur_m["when"], stamp=stamp, mail_meta=mail_meta, resume=bool(resumed))
        except Exception as exc:  # noqa: BLE001 — unknown outcome: never resent on absent evidence
            native = Native("uncertain", f"{type(exc).__name__}: {exc}")

        # Step D — the outcome CAS on the same custodian; a Desk row's mirror commits in the same literal outbox pair.
        done_ts = float(self.clock())
        use_desk = self.mail.desk_mirror is not None and str(cur_m["key"]).startswith("desk:")
        with self._outcome_tx(use_desk) as tx:
            check = tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (cur_a["id"],)).fetchone()
            if check is None or check["state"] != "sending" or not self._witness_matches(dict(check)):
                return {"outcome": "lost_custody"}
            ev_json = json.dumps(dict(native.evidence), sort_keys=True) if native.evidence is not None else None
            if native.state in ("delivered", "admitted", "pending"):
                c_state = (native.consumed_state if native.consumed_state in ("consumed", "not_consumed", "unknown")
                           else "unknown")
                next_look = None if c_state == "consumed" else done_ts + LOOK_BACKOFF_S[0]
                tx.execute(
                    "UPDATE msg_attempts SET state = 'admitted', admitted_at = ?, "
                    "consumed_at = CASE WHEN ? = 'consumed' THEN COALESCE(consumed_at, ?) ELSE consumed_at END, "
                    "next_look_at = ?, evidence = COALESCE(?, evidence), version = version + 1 "
                    "WHERE id = ? AND state = 'sending'",
                    (done_ts, c_state, done_ts, next_look, ev_json, cur_a["id"]))
                tx.execute(
                    "UPDATE msg_messages SET state = 'delivered', "
                    "delivered_at = COALESCE(delivered_at, ?), settled_at = COALESCE(settled_at, ?), "
                    "delivered_to = ?, delivered_scope = ?, delivered_tenure = ?, native_message_id = ?, "
                    "consumed_state = ?, "
                    "consumed_at = CASE WHEN ? = 'consumed' THEN COALESCE(consumed_at, ?) ELSE consumed_at END, "
                    "waiting_for = NULL, version = version + 1 WHERE id = ? AND state = 'delivering'",
                    (done_ts, done_ts, cur_a["session"], scope, cur_tenure, cur_a["native_message_id"],
                     c_state, c_state, done_ts, cur_m["id"]))
                for note_id in json.loads(cur_a["carried_note_ids"] or "[]"):
                    tx.execute(
                        "UPDATE msg_messages SET state = 'delivered', "
                        "delivered_at = COALESCE(delivered_at, ?), settled_at = COALESCE(settled_at, ?), "
                        "delivered_to = ?, delivered_scope = ?, delivered_tenure = ?, delivered_via = ?, "
                        "waiting_for = NULL, version = version + 1 WHERE id = ? AND state = 'pending'",
                        (done_ts, done_ts, cur_a["session"], scope, cur_tenure, cur_m["id"], int(note_id)))
                updated_msg = dict(tx.execute(
                    "SELECT * FROM msg_messages WHERE id = ?", (cur_m["id"],)).fetchone())
                updated_attempt = dict(tx.execute(
                    "SELECT * FROM msg_attempts WHERE id = ?", (cur_a["id"],)).fetchone())
                if use_desk:
                    self.mail.desk_mirror(tx, updated_msg, updated_attempt)
                tx.event("mail.delivered", at=done_ts, program=cur_m["program"], session=cur_a["session"],
                         subject=f"M-{cur_m['id']}", module="msg", attempt_id=cur_a["id"],
                         consumed_state=c_state)
                return {"outcome": "delivered", "attempt_id": cur_a["id"], "message_id": cur_m["id"]}
            if native.state == "refused":
                code = native.code or "refused"
                if retry:
                    tx.execute("UPDATE msg_attempts SET state = 'uncertain', refusal = ?, "
                               "unknown_since = COALESCE(unknown_since, ?), next_look_at = ?, "
                               "evidence = COALESCE(?, evidence), version = version + 1 "
                               "WHERE id = ? AND state = 'sending'",
                               (code, done_ts, done_ts + LOOK_BACKOFF_S[0], ev_json, cur_a["id"]))
                    tx.execute("UPDATE msg_messages SET state = 'uncertain', waiting_for = NULL, "
                               "version = version + 1 WHERE id = ? AND state = 'delivering'", (cur_m["id"],))
                    return {"outcome": "uncertain", "code": code}
                wf = "busy" if code == SEND_BUSY else ("resume_failed" if code == RESUME_FAILED else None)
                tx.execute("UPDATE msg_attempts SET state = 'refused', refusal = ?, "
                           "evidence = COALESCE(?, evidence), version = version + 1 "
                           "WHERE id = ? AND state = 'sending'", (code, ev_json, cur_a["id"]))
                tx.execute("UPDATE msg_messages SET state = 'pending', waiting_for = ?, "
                           "version = version + 1 WHERE id = ? AND state = 'delivering'",
                           (wf, cur_m["id"]))
                if code == SEND_BUSY:
                    skip.add((cur_a["session"], cur_m["when"]))
                    if cur_m["when"] == "now":
                        skip.add((cur_a["session"], "idle"))
                return {"outcome": "refused", "code": code}
            tx.execute("UPDATE msg_attempts SET state = 'uncertain', "
                       "unknown_since = COALESCE(unknown_since, ?), next_look_at = ?, "
                       "evidence = COALESCE(?, evidence), version = version + 1 "
                       "WHERE id = ? AND state = 'sending'",
                       (done_ts, done_ts + LOOK_BACKOFF_S[0], ev_json, cur_a["id"]))
            tx.execute("UPDATE msg_messages SET state = 'uncertain', waiting_for = NULL, "
                       "version = version + 1 WHERE id = ? AND state = 'delivering'", (cur_m["id"],))
            if use_desk:
                updated_msg = dict(tx.execute(
                    "SELECT * FROM msg_messages WHERE id = ?", (cur_m["id"],)).fetchone())
                updated_attempt = dict(tx.execute(
                    "SELECT * FROM msg_attempts WHERE id = ?", (cur_a["id"],)).fetchone())
                self.mail.desk_mirror(tx, updated_msg, updated_attempt)
            return {"outcome": "uncertain"}

    def _witness_matches(self, attempt: Mapping[str, Any]) -> bool:
        return (str(attempt["worker_boot_id"]) == self.witness.boot_id
                and int(attempt["worker_pid"]) == self.witness.pid
                and int(attempt["worker_start_ticks"]) == self.witness.start_ticks)

    # ------------------------------------------------------------------ look-only recovery

    # @beacon[
    #   id=msg@MailWorker.look,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
#   comment=Read the native record of one exact message id outside every transaction: a found admission settles the message and clears the look on consumed or ended, a Desk row mirroring both its first delivery and any later consumption change in the same literal ("msg","desk") transaction; an absent record re-takes the SAME id only on an OpenCode backend that proves once-per-id, with legacy 0, re-verifying the live holder, tenure and leg INSIDE one BEGIN IMMEDIATE and stamping the fresh write mark in that same transaction, with Claude and Neon stay look-only under the backoff schedule, with one idempotent unresolved-uncertainty notice after a day or on end, and a cutover import in progress fenced with zero native reads or writes.,
    # ]
    def look(self, attempt_row: Mapping[str, Any], now: float | None = None) -> dict:
        """Reconcile one attempt's native record; never resend Claude/Neon on absent evidence."""
        ts = float(self.clock()) if now is None else float(now)
        if self.mail.cutover_in_progress():
            return {"outcome": "fenced", "reason": "cutover_in_progress"}
        attempt_rows = self.store.read("SELECT * FROM msg_attempts WHERE id = ?", (attempt_row["id"],))
        msg_rows = self.store.read("SELECT * FROM msg_messages WHERE id = ?", (attempt_row["message"],))
        if not attempt_rows or not msg_rows:
            return {"outcome": "missing"}
        attempt, msg = dict(attempt_rows[0]), dict(msg_rows[0])
        use_desk = self.mail.desk_mirror is not None and str(msg["key"]).startswith("desk:")
        try:
            native = self.door.look(attempt["session"], attempt["native_message_id"])
        except Exception:  # noqa: BLE001 — an unreadable record advances the backoff, never a resend
            with self.store.write("msg") as tx:
                tx.execute("UPDATE msg_attempts SET next_look_at = ?, version = version + 1 "
                           "WHERE id = ? AND state IN ('uncertain', 'admitted')",
                           (ts + _next_backoff_s(attempt, ts), attempt["id"]))
            return {"outcome": "look_error"}
        ended = False
        if self.mail.meta is not None:
            try:
                ended = getattr(
                    self.mail.meta.session(attempt["session"], index_only=True), "lifecycle_state", None) == "ended"
            except Exception:  # noqa: BLE001 — an unreadable destination is not an ended one
                ended = False
        if native is not None and native.state in ("delivered", "admitted", "pending"):
            c_state = (native.consumed_state if native.consumed_state in ("consumed", "not_consumed", "unknown")
                       else "unknown")
            next_look = None if (c_state == "consumed" or ended) else ts + _next_backoff_s(attempt, ts)
            with self._outcome_tx(use_desk) as tx:
                cur_a = tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (attempt["id"],)).fetchone()
                cur_m = tx.execute("SELECT * FROM msg_messages WHERE id = ?", (msg["id"],)).fetchone()
                if cur_a is None or cur_a["state"] not in ("uncertain", "admitted"):
                    return {"outcome": "stale"}
                cur_a, cur_m = dict(cur_a), dict(cur_m)
                scope = cur_m["delivered_scope"] or cur_m["recipient"]
                tx.execute(
                    "UPDATE msg_attempts SET state = 'admitted', admitted_at = COALESCE(admitted_at, ?), "
                    "consumed_at = CASE WHEN ? = 'consumed' THEN COALESCE(consumed_at, ?) ELSE consumed_at END, "
                    "next_look_at = ?, evidence = COALESCE(?, evidence), version = version + 1 "
                    "WHERE id = ? AND version = ?",
                    (ts, c_state, ts, next_look, None, cur_a["id"], cur_a["version"]))
                tx.execute(
                    "UPDATE msg_messages SET state = 'delivered', "
                    "delivered_at = COALESCE(delivered_at, ?), settled_at = COALESCE(settled_at, ?), "
                    "delivered_to = COALESCE(delivered_to, ?), delivered_scope = COALESCE(delivered_scope, ?), "
                    "delivered_tenure = COALESCE(delivered_tenure, ?), "
                    "native_message_id = COALESCE(native_message_id, ?), consumed_state = ?, "
                    "consumed_at = CASE WHEN ? = 'consumed' THEN COALESCE(consumed_at, ?) ELSE consumed_at END, "
                    "waiting_for = NULL, version = version + 1 "
                    "WHERE id = ? AND state IN ('uncertain', 'delivering', 'delivered')",
                    (ts, ts, cur_a["session"], scope, cur_a["tenure"], cur_a["native_message_id"],
                     c_state, c_state, ts, cur_m["id"]))
                for note_id in json.loads(cur_a["carried_note_ids"] or "[]"):
                    tx.execute(
                        "UPDATE msg_messages SET state = 'delivered', "
                        "delivered_at = COALESCE(delivered_at, ?), settled_at = COALESCE(settled_at, ?), "
                        "delivered_to = COALESCE(delivered_to, ?), delivered_scope = COALESCE(delivered_scope, ?), "
                        "delivered_tenure = COALESCE(delivered_tenure, ?), delivered_via = ?, "
                        "waiting_for = NULL, version = version + 1 WHERE id = ? AND state = 'pending'",
                        (ts, ts, cur_a["session"], scope, cur_a["tenure"], cur_m["id"], int(note_id)))
                transitioned = cur_m["state"] != "delivered"
                consumed_changed = cur_m["consumed_state"] != c_state
                updated_msg = dict(tx.execute(
                    "SELECT * FROM msg_messages WHERE id = ?", (cur_m["id"],)).fetchone())
                updated_attempt = dict(tx.execute(
                    "SELECT * FROM msg_attempts WHERE id = ?", (cur_a["id"],)).fetchone())
                if (transitioned or consumed_changed) and use_desk:
                    self.mail.desk_mirror(tx, updated_msg, updated_attempt)
                if transitioned:
                    tx.event("mail.delivered", at=ts, program=cur_m["program"], session=cur_a["session"],
                             subject=f"M-{cur_m['id']}", module="msg", attempt_id=cur_a["id"],
                             consumed_state=c_state)
            return {"outcome": "admitted", "consumed_state": c_state}
        if (native is None and attempt["state"] == "uncertain"
                and self.door.once_per_id(attempt["session"]) is True
                and int(msg["legacy"]) == 0 and msg["state"] == "uncertain"):
            outcome = self._retake_opencode(attempt, msg, ts, ended)
            if outcome is not None:
                return outcome
        unknown_since = float(attempt["unknown_since"] or attempt["taken_at"])
        next_look = None if ended else ts + _next_backoff_s(attempt, ts)
        with self.store.write("msg") as tx:
            tx.execute("UPDATE msg_attempts SET next_look_at = ?, version = version + 1 "
                       "WHERE id = ? AND state IN ('uncertain', 'admitted')", (next_look, attempt["id"]))
        if attempt["state"] == "uncertain" and (ended or (ts - unknown_since) >= UNCERTAIN_SURFACE_S):
            try:
                self.mail.send(
                    key=f"uncertain-unresolved:M-{msg['id']}", kind="notice", when="now", sender="engine",
                    recipient=msg["sender"],
                    body=(f"Message M-{msg['id']} delivery to {attempt['session']} remains uncertain "
                          f"(native id {attempt['native_message_id']})."),
                    authority="system", sender_actor="engine", sender_class="system",
                    author_kind="system_notice", program=msg["program"],
                )
            except InvalidRecipient:
                pass
        return {"outcome": "still_uncertain"}

    # ------------------------------------------------------------------ one pass

    def _retake_opencode(self, attempt: Mapping[str, Any], msg: Mapping[str, Any], ts: float,
                         ended: bool) -> dict | None:
        """Re-take one uncertain OpenCode attempt under the SAME native id in ONE ``BEGIN IMMEDIATE``.

        The live holder, tenure, leg, message state and validity are re-verified inside the transaction and the fresh
        write mark is stamped in that same transaction, so a superseded retry changes nothing (look-only
        ``uncertain``) and a real ``SIGKILL`` right after the commit leaves ``write_started_at`` set — ``Mail.step``
        then classifies ``uncertain``, never ``abandoned``/``pending``. The prepared send runs outside every
        transaction, and a pre-input refusal returns the pair to ``uncertain`` rather than ``pending``."""
        with self.store.write("msg") as tx:
            cur_a = tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (attempt["id"],)).fetchone()
            cur_m = tx.execute("SELECT * FROM msg_messages WHERE id = ?", (msg["id"],)).fetchone()
            if cur_a is None or cur_m is None:
                return None
            cur_a, cur_m = dict(cur_a), dict(cur_m)
            if (cur_a["state"] != "uncertain" or cur_m["state"] != "uncertain"
                    or int(cur_m["legacy"]) != 0):
                return None
            other = tx.execute(
                "SELECT 1 FROM msg_attempts WHERE session = ? AND state = 'sending' LIMIT 1",
                (cur_a["session"],)).fetchone()
            if other:
                return None
            resolved, _, _ = self._resolve_target(cur_m)
            if not (not ended and resolved.status == ResolveStatus.LIVE
                    and resolved.session == cur_a["session"]
                    and resolved.holder_state != "ended"):
                return None
            scope, cur_tenure = _delivered_scope_and_tenure(resolved, self.mail.meta)
            if cur_a["tenure"] is not None and cur_tenure != cur_a["tenure"]:
                return None
            if resolved.kind == "socket" and resolved.leg_id != cur_a["target_leg"]:
                return None
            if self._check_validity(cur_m, ts, resolved=resolved)[0] != "ok":
                return None
            changed = tx.execute(
                "UPDATE msg_attempts SET state = 'sending', worker_boot_id = ?, worker_pid = ?, "
                "worker_start_ticks = ?, worker_unit = ?, taken_at = ?, write_started_at = ?, "
                "next_look_at = NULL, version = version + 1 "
                "WHERE id = ? AND state = 'uncertain' AND version = ?",
                (self.witness.boot_id, self.witness.pid, self.witness.start_ticks, self.witness.unit,
                 ts, ts, cur_a["id"], cur_a["version"])).rowcount
            if changed != 1:
                return None
            tx.execute("UPDATE msg_messages SET state = 'delivering', version = version + 1 "
                       "WHERE id = ? AND state = 'uncertain'", (cur_m["id"],))
            retaken = dict(tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (cur_a["id"],)).fetchone())
        return self._send_and_settle(retaken, cur_m, scope, cur_tenure, resumed=False, skip=self._busy_skip,
                                     retry=True)

    def run_once(self, now: float | None = None) -> dict:
        """One bounded pass: due looks, then eligible takes/deliveries sharing one busy-skip set."""
        ts = float(self.clock()) if now is None else float(now)
        if self.mail.cutover_in_progress():
            return {"runtime": self.runtime, "looked": 0, "taken": 0, "delivered": 0, "refused": 0,
                    "uncertain": 0, "abandoned": 0, "fenced": "cutover_in_progress"}
        busy_skip: set[tuple[str, str]] = set()
        looked = 0
        for row in self.store.read(
                "SELECT * FROM msg_attempts WHERE adapter = ? AND next_look_at IS NOT NULL "
                "AND next_look_at <= ? ORDER BY next_look_at ASC, id ASC LIMIT ?",
                (self.runtime, ts, LOOK_PAGE)):
            self.look(dict(row), now=ts)
            looked += 1
        taken = delivered = refused = uncertain = abandoned = 0
        examined: set[int] = set()
        for _ in range(MAX_TAKES):
            attempt = self.take(now=ts, busy_skip=busy_skip, seen=examined)
            if attempt is None:
                break
            taken += 1
            outcome = self.deliver(attempt, now=ts, busy_skip=busy_skip)
            name = outcome.get("outcome")
            if name == "delivered":
                delivered += 1
            elif name == "refused":
                refused += 1
            elif name == "uncertain":
                uncertain += 1
            elif name == "abandoned":
                abandoned += 1
        return {"runtime": self.runtime, "looked": looked, "taken": taken, "delivered": delivered,
                "refused": refused, "uncertain": uncertain, "abandoned": abandoned}
