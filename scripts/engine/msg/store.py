"""The durable mailbox core (W2-A §6.3, §6.6): ``Mail``, ``WorkerWitness`` and the mailbox's state machine on one store.

What a caller learns:

- ``Mail.ensure(store)``: apply the mailbox schema (module ``"msg"``); ``Mail(store, seats, …)``: the one mailbox.
- ``Mail.cutover_status`` / ``is_live`` / ``require_live``: the mailbox authority's one counter row — every migrated
  W2-B sender calls ``require_live`` and fails closed (``MailNotLive``, exit 75) until it reads exactly (1, 'live');
  ``Mail.send`` itself stays open, so direct acceptance calls admit messages before the cutover.
- ``Mail.send(…)``: validate the recipient and the closed envelope, then commit one ``msg_messages`` row, its
  ``msg_records`` anchors and a ``mail.sent`` event in one ``store.write("msg")`` — or in the caller's enclosing
  outbox transaction when ``tx`` is passed (the Strand's declared ``("strand", "msg")`` pair). A repeated ``key``
  returns the stored row unchanged: a settled or tombstoned message is never resurrected.
- ``Mail.withdraw`` / ``Mail.answer`` / ``Mail.resolve``: the reviewed state changes; ``Mail.answer`` settles its
  ask first-settlement-wins (``answered_by IS NULL`` CAS).
- ``Mail.resolve_handover``: re-resolves the live holder INSIDE ``BEGIN IMMEDIATE`` and accepts ``handled``/``moot``
  only from that holder, or from ``caller_role == "manager"`` only when the same transaction positively proves the
  address unheld; never from a stale ``owner_session``/``owner_tenure`` column.
- ``Mail.settle``: record one delivery outcome (and its attempt) atomically in one literal outbox declaration —
  ``"msg"``, ``("msg", "seats")`` or ``("msg", "desk")``; any other ``extra_modules`` is refused before a transaction
  opens, and an attached mirror (the Seats return mirror or the Desk's) runs inside the same transaction, so its
  failure rolls the whole settlement back.
- ``Mail.step(now)``: the keeper's bounded pass with ZERO native I/O — dead-custody classification, due pending
  selection and ``waiting_for`` maintenance, 15-minute overdue surfacing, the finite ``(cursor, H]`` handover wrap
  scan with definite carry and proved-unadmitted notice-only rearm, then detached worker launches only, each runtime
  launched independently so one runtime's failure never blocks the others.
- ``Mail.prune_step(now, after)``: one bounded retention step — clear settled bodies at 30 days and prune child rows
  at 90 days while keeping every message header/key tombstone and every protected row; ``after`` is the phased cursor
  ``(phase, settled_at, id)`` so a step that hits its act cap resumes exactly after the last row it acted on.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import inspect
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from types import SimpleNamespace
from typing import Any, Iterator
import uuid

import proc_witness

from ..desk.store import _ruling_id_from_mail
from ..meta.views import source_silent
from ..seats import address, clock, queue, tenures
from ..store import (
    RETENTION_DELETE_LIMIT,
    RETENTION_EXAMINE_LIMIT,
    STORE_DIR_ENV,
    RetentionStep,
    Store,
    Tx,
    WriteRefused,
    default_path as default_store_path,
)
from .schema import MESSAGE_VERSION_ALTER_SQL, MSG_SCHEMA
from .vocab import (
    RECORD_ROLES,
    InvalidEnvelope,
    InvalidRecipient,
    InvalidTransition,
    MailNotLive,
    UnauthorizedAction,
    _AP_RE,
    parse_recipient,
    validate_envelope,
)

BODY_RETENTION_S = 30 * 86400.0     # 2_592_000 s: a settled body is cleared
ROW_RETENTION_S = 90 * 86400.0      # 7_776_000 s: settled child rows are pruned, the header/key tombstone stays
OVERDUE_NOW_S = 900.0               # 15 minutes: a manager/Dan `when='now'` row pending past this surfaces once
HANDOVER_PAGE = 50                  # the finite wrap scan's page size
ACTIVE_PAGE = 100                   # the keeper pass's bounded candidate page


@dataclass(frozen=True)
class WorkerWitness:
    """One worker's identity as the kernel states it: comparable only on the boot that recorded it."""
    boot_id: str
    pid: int
    start_ticks: int
    unit: str


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _runtime_of(session: str | None) -> str | None:
    """The runtime adapter a destination session id belongs to, or None for an unrecognized form."""
    if not session:
        return None
    if session.startswith("cc-"):
        return "claude"
    if session.startswith("agy-"):
        return "antigravity"
    if session.startswith("ses_"):
        return "opencode"
    return None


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


def ensure_seats_read_schemas(store: Store, seats) -> None:
    """Apply the Seats read-path schemas (``tenures``, ``queue``, ``clock``) OUTSIDE any open ``"msg"`` transaction.

    ``address.resolve`` reads all three lazily (the tenure behind ``seats.holder``, the queue document and the duty
    rows) and each first ``schema()`` opens a one-time ``"seats"`` write; inside the ``BEGIN IMMEDIATE`` on ``"msg"``
    that a Mail or MailWorker entry point holds, that widening write is refused (``StoreError: cannot widen open msg
    transaction to seats``). Called before every such entry point resolves an address inside the transaction: on a
    brand-new store the three tables are created once, cleanly, before any mailbox transaction opens; on an
    initialized store ``Store``'s hydrated schema versions make each check an O(1) in-memory no-op."""
    if seats is None or getattr(store, "read_only", False):
        return
    tenures.ensure(store)
    queue.ensure(store)   # queue.ensure also applies clock's schema
    clock.ensure(store)


# @beacon[
#   id=msg@adapt_desk_valid,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Adapt the Desk's transaction-first delivery_valid(tx, about) into Mail's one-argument predicate(msg) over a read-only tx shim on the same Store, resolving a W3-A D-n carrier through its desk:ruling:<DR-…> key so the Desk half checks the ruling and not the decision id; Store.read re-enters the store's lock and never writes, so the check is legal outside a transaction and inside the BEGIN IMMEDIATE that stamps or withdraws a row.,
# ]
def adapt_desk_valid(store: Store, raw_fn):
    """Wrap engine.desk.delivery_valid(tx, about) into Mail's 1-arg predicate(msg), returning None when absent (A1)."""
    if raw_fn is None:
        return None

    class _ReadTx:
        def execute(self, sql: str, args=()):
            rows = store.read(sql, args)
            return SimpleNamespace(fetchone=lambda: rows[0] if rows else None, fetchall=lambda: rows)

    def _check(msg: Mapping[str, Any]) -> bool:
        about = msg.get("about") or ""
        ruling_id = _ruling_id_from_mail(about, msg.get("key"))
        target = ruling_id if ruling_id is not None else about
        return bool(raw_fn(_ReadTx(), target)) if target else True

    return _check


def _validity_checkers(mail, message: Mapping[str, Any]) -> list:
    """The source-validity predicates one message must pass, in order.

    A W3-A Desk ruling carrier (``about='D-n'`` with a ``desk:ruling:<DR-…>`` key) is fenced by BOTH the docket's
    instruction revision and the Desk ruling's delivery validity; a legacy DR-/run:/desk: message uses the Desk
    predicate alone, and a plain docket message the instruction predicate alone.
    """
    row = dict(message)
    about = str(row.get("about") or "")
    if about.startswith("D-") and _ruling_id_from_mail(about, row.get("key")) is not None:
        return [checker for checker in (mail.instruction_valid, mail.desk_valid) if checker is not None]
    if about.startswith(("DR-", "desk:", "run:")):
        return [mail.desk_valid] if mail.desk_valid is not None else []
    if about.startswith(("D-", "dk:")):
        return [mail.instruction_valid] if mail.instruction_valid is not None else []
    return []


def _checker_takes_tx(checker) -> bool:
    """Whether a source-validity checker expects ``(tx, message)`` rather than one ``message`` row (the Desk fence)."""
    try:
        parameters = list(inspect.signature(checker).parameters.values())
    except (TypeError, ValueError):
        return False
    positional = [item for item in parameters
                  if item.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    return any(item.kind is inspect.Parameter.VAR_POSITIONAL for item in parameters) or len(positional) >= 2


def _call_validity_checker(checker, tx, msg_dict: dict) -> tuple[bool, str | None]:
    """Call a source-validity checker inside its accepting transaction.

    A checker that takes ``(tx, message)`` runs with the transaction (the docket's ``instruction_valid`` fence); a
    W2-A checker that takes one ``message`` row still runs one-arg, so the older boolean predicates stay green. A
    ``(ok, reason)`` pair keeps its reason; any other truthiness is one boolean.
    """
    if _checker_takes_tx(checker):
        result = checker(tx, msg_dict)
    else:
        result = checker(msg_dict)
    if isinstance(result, tuple) and len(result) == 2:
        return bool(result[0]), None if result[1] is None else str(result[1])
    return bool(result), None


def _should_return_unlive(resolved: address.Resolved) -> bool:
    """Whether a non-LIVE resolution ends the message now: a landed or sealed row, a programme no source has, or a
    standalone session/socket that has ended or vanished. An existing programme with no live holder is never one."""
    if resolved.status in (address.ResolveStatus.LANDED, address.ResolveStatus.SEALED,
                           address.ResolveStatus.NO_ROW):
        return True
    if (resolved.status == address.ResolveStatus.NOT_LIVE
            and resolved.kind in ("session", "socket") and resolved.program is None):
        return True
    return False


# @beacon[
#   id=msg@Mail,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=The durable mailbox core over one Store: canonical keyed admission, schema healing and cutover gates, bounded maintenance and retained tombstones. Outcomes declare msg plus optional Desk and Seats writers upfront and run Desk, outgoing return and ingress mirrors without shadowing; commit never proves arrival. Apply Seats schemas before resolution transactions and launch live workers only through system units, never a fallback.,
# ]
class Mail:
    """The mailbox over one engine store: every message, attempt, record and handover review lives in it."""

    def __init__(self, store: Store, seats=None, *, meta=None, door=None, clock=time.time, desk_valid=None,
                 instruction_valid=None, desk_mirror=None, return_mirror=None, seats_mirror=None, spawn=None):
        self.store = store
        self.seats = seats
        self.meta = meta
        self.door = door
        self.clock = clock
        self.desk_valid = desk_valid
        self.instruction_valid = instruction_valid
        self.desk_mirror = desk_mirror
        self.return_mirror = return_mirror
        self.seats_mirror = seats_mirror
        self.spawn = spawn
        # finite handover scan hint: (cursor, H] on ascending numeric message ids, reset on wrap/restart
        self._handover_cursor: int = 0
        self._handover_high: int = 0
        # finite due-pending scan hint: (cursor, H] on ascending numeric message ids, reset on wrap/restart
        self._active_cursor: int = 0
        self._active_high: int = 0

    # @beacon[
    #   id=engine-msg@Mail.launch_worker,
    #   slice_labels=opc-engine,opc-engine-check,
    #   kind=ast,
    #   comment=Kick one runtime worker through sudo -n systemctl start --no-block for the live default store with or without INVOCATION_ID; refusal never falls back. Explicit isolated stores alone may use detached Popen, and spawn(runtime) is the injected test seam.,
    # ]
    @staticmethod
    def launch_worker(runtime: str, *, spawn=None, store_path=None) -> dict:
        """Start the system mailbox singleton, or an explicit isolated store's detached test worker.

        PID 1 owns production halt protection. This launcher never reads private tripwire state.
        """
        if spawn is not None:
            result = spawn(runtime)
            return result if isinstance(result, dict) else {"launched": True, "runtime": runtime}
        if os.environ.get("OC_ENGINE_SENDS") == "off":
            return {"launched": False, "reason": "sends_off"}
        if store_path is None or Path(store_path).resolve() == default_store_path().resolve():
            argv = ["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", f"oc-mail-{runtime}.service"]
            try:
                done = subprocess.run(argv, capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.SubprocessError) as error:
                return {"launched": False, "error": "systemctl_refused", "exit_code": None,
                        "stderr": str(error)[:200]}
            if done.returncode:
                return {"launched": False, "error": "systemctl_refused", "exit_code": done.returncode,
                        "stderr": (done.stderr or "")[:200]}
            return {"launched": True, "runtime": runtime, "exit_code": 0}
        argv = ["/bin/bash", str(Path(__file__).resolve().parents[2] / "oc.sh"), "mail_worker",
                "--runtime", runtime]
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
                env={**os.environ, STORE_DIR_ENV: str(Path(store_path).resolve().parent)})
        except OSError as error:
            return {"launched": False, "error": "worker_spawn_failed", "stderr": str(error)[:200]}
        return {"launched": True, "runtime": runtime, "pid": process.pid}

    @classmethod
    def ensure(cls, store: Store) -> int:
        """Apply the mailbox schema (module ``"msg"``) and heal ``msg_attempts.message_version`` on either v2 lineage.

        A ``27e744d4`` store recorded the ``msg_counters`` step in step 2's slot, so its version says 3 while the
        ``message_version`` column is missing: the guarded ``PRAGMA table_info`` check adds exactly that column, inside
        one ``"msg"`` transaction, and never runs on a store that already carries it (a ``1e3890ce`` store, a fresh
        store, or a healed one). A read-only ``Store.reader()`` writes nothing."""
        version = store.schema("msg", MSG_SCHEMA)
        if not getattr(store, "read_only", False):
            cols = {str(r["name"]) for r in store.read("PRAGMA table_info(msg_attempts)")}
            if "message_version" not in cols:
                with store.write("msg") as tx:
                    cols_tx = {str(r["name"]) for r in tx.execute("PRAGMA table_info(msg_attempts)").fetchall()}
                    if "message_version" not in cols_tx:
                        tx.execute(MESSAGE_VERSION_ALTER_SQL)
        return version

    # ------------------------------------------------------------------ the cutover gate

    def cutover_status(self) -> tuple[int, str]:
        """The mailbox authority's ``(value, text_value)`` cutover row; a missing table or row reads pre-cutover."""
        try:
            rows = self.store.read("SELECT value, text_value FROM msg_counters WHERE key = 'cutover_state'")
        except sqlite3.OperationalError:   # the mailbox schema is not admitted yet: never live
            return (0, "pre_cutover")
        if not rows:
            return (0, "pre_cutover")
        return (int(rows[0]["value"]), str(rows[0]["text_value"]))

    def is_live(self) -> bool:
        """Whether the mailbox authority is exactly ``(1, 'live')``: every migrated W2-B sender fails closed until then."""
        return self.cutover_status() == (1, "live")

    # @beacon[
    #   id=msg@Mail.require_live,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Refuse a migrated sender before any write unless cutover_state is exactly (1, 'live'); MailNotLive is a MailError, so a CLI caller exits 75 (EX_TEMPFAIL) and nothing is queued.,
    # ]
    def require_live(self) -> None:
        """Raise ``MailNotLive`` unless the mailbox authority is exactly ``(1, 'live')``."""
        if not self.is_live():
            raise MailNotLive("Mail cutover_state is not live (temporary failure, exit 75)")

    # ------------------------------------------------------------------ transactions

    @contextmanager
    def _tx_ctx(self, tx: Tx | None) -> Iterator[Tx]:
        """Run inside the caller's open outbox transaction when given, else open one literal ``"msg"`` write."""
        if tx is not None:
            yield tx
            return
        with self.store.write("msg") as inner:
            yield inner

    # ------------------------------------------------------------------ admission

    def find_by_key_tx(self, tx: Tx, key: str) -> dict | None:
        """Read a retained key inside an injected caller's atomic outbox transaction."""
        row = tx.execute("SELECT * FROM msg_messages WHERE key=?", (key,)).fetchone()
        return dict(row) if row is not None else None

    def _mirror_outcome(self, tx: Tx, message: dict, attempt=None, *, mirror_fn=None, mirror_desk=True) -> None:
        """Run declared mirrors once, in Desk, outgoing return, ingress order; no mirror owns another's facts."""
        if mirror_fn is not None:
            mirror_fn(tx, message, attempt)
        if "desk" in tx.modules and mirror_desk and self.desk_mirror is not None and self.desk_mirror != mirror_fn:
            self.desk_mirror(tx, message, attempt)
        if "seats" in tx.modules:
            if message["state"] == "returned" and self.return_mirror is not None and self.return_mirror != mirror_fn:
                self.return_mirror(tx, message, attempt)
            if (message["state"] in ("delivered", "withdrawn", "returned") and self.seats_mirror is not None
                    and self.seats_mirror != mirror_fn):
                self.seats_mirror(tx, message, attempt)

    @contextmanager
    def _resolve_ctx(self, tx: Tx | None, *, include_return: bool = False) -> Iterator[Tx]:
        """Declare every configured outcome writer before BEGIN; never widen a caller's transaction."""
        if tx is not None:
            yield tx
            return
        need_desk = self.desk_mirror is not None
        need_seats = self.seats_mirror is not None or (include_return and self.return_mirror is not None)
        if need_desk and need_seats:
            scope = self.store.write(("msg", "desk", "seats"))
        elif need_desk:
            scope = self.store.write(("msg", "desk"))
        elif need_seats:
            scope = self.store.write(("msg", "seats"))
        else:
            scope = self.store.write("msg")
        with scope as inner:
            yield inner

    # @beacon[
    #   id=msg@Mail.send,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Validates the canonical recipient, the closed envelope and any record anchors before any write, then commits one pending message, its msg_records and a mail.sent event in one literal msg transaction (or the caller's enclosing outbox tx); a repeated key returns the stored row unchanged, so a settled or tombstoned message is never resurrected.,
    # ]
    def send(self, *, key: str, kind: str, sender: str, recipient: str, body: str, authority: str,
             sender_actor: str, sender_class: str, author_kind: str, when: str | None = None,
             program: str | None = None, sender_session: str | None = None, stamp: dict | None = None,
             not_before: float | None = None, reply_to: int | None = None, repeats: int | None = None,
             about: str | None = None, about_rev: int | None = None, policy_kinds: Sequence[str] = (),
             delegation_ap: str | None = None, resume_grant: str = "none", follow_up_ap: str | None = None,
             disposition: str | None = None, wake_landed: bool = False, no_redirect: bool = False,
             intended_session: str | None = None, intended_leg: str | None = None,
             records: Sequence[Mapping[str, Any]] = (), legacy: bool = False, tx: Tx | None = None) -> dict:
        """Admit one message; raises ``InvalidRecipient``/``InvalidEnvelope`` before any row is written."""
        roles = getattr(getattr(self.seats, "roles", None), "roles", None)
        canonical_recipient = parse_recipient(recipient, roles=roles)
        envelope = validate_envelope(
            key=key, kind=kind, sender=sender, body=body, authority=authority, sender_actor=sender_actor,
            sender_class=sender_class, author_kind=author_kind, when=when, program=program,
            policy_kinds=policy_kinds, delegation_ap=delegation_ap, resume_grant=resume_grant,
            follow_up_ap=follow_up_ap, disposition=disposition, wake_landed=wake_landed,
        )
        prepared_records = []
        for record in records:
            if not isinstance(record, Mapping):
                raise InvalidEnvelope("each record is a mapping")
            role = record.get("role")
            if role not in RECORD_ROLES:
                raise InvalidEnvelope(f"record role {role!r} is not one of {', '.join(sorted(RECORD_ROLES))}")
            parent_uuid, node_uuid = record.get("parent_uuid"), record.get("node_uuid")
            if not (isinstance(parent_uuid, str) and parent_uuid):
                raise InvalidEnvelope("record parent_uuid is a non-empty string")
            if not (isinstance(node_uuid, str) and node_uuid):
                raise InvalidEnvelope("record node_uuid is a non-empty string")
            node_ap = record.get("node_ap")
            if node_ap is not None and not (isinstance(node_ap, str) and _AP_RE.fullmatch(node_ap)):
                raise InvalidEnvelope("record node_ap must be an uppercase Anchor Point handle")
            created_at = record.get("created_at")
            if created_at is not None and not _is_number(created_at):
                raise InvalidEnvelope("record created_at is an epoch-second number")
            updated_at, frozen_at = record.get("updated_at"), record.get("frozen_at")
            for name, value in (("updated_at", updated_at), ("frozen_at", frozen_at)):
                if value is not None and not _is_number(value):
                    raise InvalidEnvelope(f"record {name} is an epoch-second number or None")
            prepared_records.append((role, parent_uuid, node_uuid, node_ap, created_at, updated_at, frozen_at))
        with self._tx_ctx(tx) as cur_tx:
            existing = cur_tx.execute("SELECT * FROM msg_messages WHERE key = ?", (key,)).fetchone()
            if existing is not None:
                return dict(existing)
            now = float(self.clock())
            due_at = max(now, float(not_before)) if not_before is not None else now
            body_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
            stamp_json = json.dumps(stamp, sort_keys=True, separators=(",", ":")) if stamp is not None else None
            cursor = cur_tx.execute(
                "INSERT INTO msg_messages(key, kind, sender, sender_session, stamp, authority, sender_actor, "
                "sender_class, author_kind, policy_kinds, delegation_ap, resume_grant, follow_up_ap, disposition, "
                "recipient, program, \"when\", not_before, body, body_sha, reply_to, repeats, about, about_rev, "
                "wake_landed, no_redirect, intended_session, intended_leg, state, version, created_at, due_at, "
                "legacy) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',1,?,?,?)",
                (key, envelope["kind"], sender, sender_session, stamp_json, authority, sender_actor,
                 sender_class, author_kind, envelope["policy_kinds"], envelope["delegation_ap"],
                 envelope["resume_grant"], envelope["follow_up_ap"], envelope["disposition"],
                 canonical_recipient, envelope["program"], envelope["when"], not_before, body, body_sha,
                 reply_to, repeats, about, about_rev, envelope["wake_landed"], int(bool(no_redirect)),
                 intended_session, intended_leg, now, due_at, int(bool(legacy))),
            )
            msg_id = int(cursor.lastrowid)
            for role, parent_uuid, node_uuid, node_ap, created_at, updated_at, frozen_at in prepared_records:
                cur_tx.execute(
                    "INSERT INTO msg_records(message_id, role, parent_uuid, node_uuid, node_ap, created_at, "
                    "updated_at, frozen_at) VALUES (?,?,?,?,?,?,?,?)",
                    (msg_id, role, parent_uuid, node_uuid, node_ap,
                     now if created_at is None else float(created_at), updated_at, frozen_at),
                )
            cur_tx.event("mail.sent", at=now, program=envelope["program"], session=sender_session,
                         subject=f"M-{msg_id}", module="msg", key=key, message_kind=envelope["kind"],
                         recipient=canonical_recipient, when=envelope["when"])
            return dict(cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (msg_id,)).fetchone())

    # @beacon[
    #   id=msg@Mail.withdraw,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Withdraw non-terminal Mail with authority and C13 Desk checks, declaring Desk and Seats mirrors upfront. Caller transactions without seats cannot withdraw inbox-bound rows; schema-presence checks protect isolated stores. Mirror the post-update row atomically without reopening handled ingress, preserving mirror_desk=False for owner-driven fates.,
    # ]
    def withdraw(self, message_id: int, *, by: str, why: str, auto: bool = False, tx: Tx | None = None,
                 mirror_desk: bool = True) -> dict:
        """Withdraw a non-terminal message, fence its unmarked sending attempt and clear any pending look.

        Terminal rows are refused."""
        with self._withdraw_ctx(tx) as cur_tx:
            row = cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone()
            if row is None:
                raise InvalidTransition(f"M-{message_id} does not exist")
            if tx is not None and "seats" not in cur_tx.modules:
                bound = row["recipient"] == "role:inbox"
                if not bound and cur_tx.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_items'").fetchone():
                    columns = {r["name"] for r in cur_tx.execute("PRAGMA table_info(seats_items)").fetchall()}
                    if "mail_id" in columns:
                        bound = cur_tx.execute("SELECT 1 FROM seats_items WHERE mail_id=?",
                                               (message_id,)).fetchone() is not None
                if bound:
                    raise WriteRefused("withdrawing inbox-bound mail requires a transaction declaring seats")
            if row["state"] in ("delivered", "withdrawn", "returned"):
                raise InvalidTransition(f"M-{message_id} is already {row['state']}")
            if not auto and by not in {row["sender"], "manager", "desk", "dan", "engine"}:
                raise UnauthorizedAction(f"{by!r} may not withdraw M-{message_id}")
            if not auto and row["sender"] == "desk" and row["kind"] == "ruling":
                self._refuse_direct_desk_withdraw(cur_tx, row, message_id)
            now = float(self.clock())
            cur_tx.execute(
                "UPDATE msg_messages SET state='withdrawn', why=?, settled_at=?, waiting_for=NULL, "
                "version=version+1 WHERE id=?", (why, now, message_id),
            )
            cur_tx.execute(
                "UPDATE msg_attempts SET state='abandoned', version=version+1 "
                "WHERE message=? AND state='sending' AND write_started_at IS NULL", (message_id,),
            )
            cur_tx.execute(
                "UPDATE msg_attempts SET next_look_at=NULL, version=version+1 "
                "WHERE message=? AND next_look_at IS NOT NULL", (message_id,),
            )
            cur_tx.event("mail.withdrawn", at=now, program=row["program"], subject=f"M-{message_id}", module="msg",
                         by=by, why=why, auto=bool(auto))
            updated = dict(cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone())
            self._mirror_outcome(cur_tx, updated, None, mirror_desk=mirror_desk)
            return updated

    @contextmanager
    def _withdraw_ctx(self, tx: Tx | None) -> Iterator[Tx]:
        """Declare the configured Desk and ingress writers before a standalone withdrawal."""
        with self._resolve_ctx(tx) as inner:
            yield inner

    def _refuse_direct_desk_withdraw(self, tx: Tx, row: Mapping[str, Any], message_id: int) -> None:
        """C13: a manual withdraw of a Desk ruling still live in its ruling or decision refuses with the settle command."""
        about = str(row["about"] or "")
        ruling_id = _ruling_id_from_mail(about, row["key"])
        decision_id: str | None = None
        active = False
        if ruling_id is not None and self.store.table_exists("desk_rulings"):
            linked = tx.execute("SELECT state, decision_id FROM desk_rulings WHERE ruling_id=?",
                                (ruling_id,)).fetchone()
            if linked is not None:
                active = linked["state"] in ("active", "confirmed")
                decision_id = linked["decision_id"]
        if decision_id is None and about.startswith("D-"):
            decision_id = about
        open_decision = False
        if decision_id is not None and self.store.table_exists("dk_decisions"):
            open_decision = tx.execute("SELECT 1 FROM dk_decisions WHERE id=? AND state='open'",
                                       (decision_id,)).fetchone() is not None
        if active or open_decision:
            target = decision_id or ruling_id or about
            raise WriteRefused(
                f"M-{message_id} is a Desk ruling delivery for {target}; withdrawing only the mail would leave the "
                f"decision/ruling open. Run 'oc.sh room decide close {target} --closing moot --why-file F' "
                "(or 'oc.sh desk overrule DR-...').")

    # @beacon[
    #   id=msg@return_for_seal,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Return a sealing program's pending program/socket Mail and withdraw its wakes, preserving in-flight rows and safe sender notices. Declare configured Desk and Seats writers upfront when no caller transaction exists, then run Desk, outgoing return and ingress mirrors without shadowing; no role:inbox recipient is selected by this seal query.,
    # ]
    def return_for_seal(self, program: str, *, by: str, now: float | None = None, tx: Tx | None = None) -> dict:
        """Return the sealing program's pending mail, withdraw its internal wakes, and tell every real sender.

        Runs inside the caller's seal transaction when ``tx`` is given; ``delivering``/``uncertain`` rows are
        reported, never blocked and never mutated (they settle naturally)."""
        if not isinstance(program, str) or not _AP_RE.fullmatch(program.strip()):
            raise InvalidRecipient(f"a program handle is a bracketed [ap:CORE] core, not {program!r}")
        handle = f"[ap:{program.strip()[4:-1].upper()}]"
        ts = float(self.clock()) if now is None else float(now)
        with self._seal_ctx(tx) as cur_tx:
            pending = cur_tx.execute(
                "SELECT * FROM msg_messages WHERE state = 'pending' AND "
                "(recipient = ? OR (program = ? AND recipient LIKE 'socket:%' AND no_redirect = 0)) "
                "ORDER BY id ASC", (f"program:{handle}", handle)).fetchall()
            in_flight = [int(row["id"]) for row in cur_tx.execute(
                "SELECT id FROM msg_messages WHERE state IN ('delivering', 'uncertain') AND "
                "(recipient = ? OR (program = ? AND recipient LIKE 'socket:%' AND no_redirect = 0)) "
                "ORDER BY id ASC", (f"program:{handle}", handle)).fetchall()]
            returned: list[int] = []
            withdrawn: list[int] = []
            notices: list[int] = []
            by_sender: dict[str, list[int]] = {}
            for row in pending:
                message_id = int(row["id"])
                if row["kind"] == "wake":
                    self.withdraw(message_id, by=by, why="program_sealed", auto=True, tx=cur_tx)
                    withdrawn.append(message_id)
                    continue
                changed = cur_tx.execute(
                    "UPDATE msg_messages SET state = 'returned', why = 'program_sealed', settled_at = ?, "
                    "waiting_for = NULL, version = version + 1 WHERE id = ? AND state = 'pending'",
                    (ts, message_id))
                if changed.rowcount != 1:
                    continue
                cur_tx.execute(
                    "UPDATE msg_attempts SET state = 'abandoned', next_look_at = NULL, version = version + 1 "
                    "WHERE message = ? AND state = 'sending' AND write_started_at IS NULL", (message_id,))
                cur_tx.execute(
                    "UPDATE msg_attempts SET next_look_at = NULL, version = version + 1 "
                    "WHERE message = ? AND next_look_at IS NOT NULL", (message_id,))
                cur_tx.event("mail.returned", at=ts, program=handle, subject=f"M-{message_id}", module="msg",
                             why="program_sealed", by=by)
                updated = dict(cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone())
                self._mirror_outcome(cur_tx, updated, None)
                returned.append(message_id)
                by_sender.setdefault(str(row["sender"]), []).append(message_id)
            for sender, mids in by_sender.items():
                if sender in ("engine", "system", f"program:{handle}"):
                    continue
                recipient, from_sender = "manager", " (from dan)" if sender == "dan" else (
                    " (from desk)" if sender == "desk" else "")
                if not from_sender:
                    try:
                        recipient = parse_recipient(sender)
                    except InvalidRecipient:
                        recipient, from_sender = "manager", f" (from {sender})"
                notice = self.send(
                    key=f"seal-return:{handle}:{int(ts * 1000)}:{sender}", kind="notice", when="now",
                    sender="engine", recipient=recipient, program=None,
                    body=(f"Program {handle} was sealed ({by}); returned pending message(s): "
                          f"{', '.join(f'M-{mid}' for mid in mids)}" + from_sender + "."),
                    authority="system", sender_actor="engine", sender_class="system",
                    author_kind="system_notice", about=f"seal:{handle}", policy_kinds=("notice",),
                    wake_landed=False, tx=cur_tx)
                notices.append(int(notice["id"]))
            return {"returned_ids": returned, "withdrawn_wake_ids": withdrawn, "notice_ids": notices,
                    "in_flight_ids": in_flight}

    @contextmanager
    def _seal_ctx(self, tx: Tx | None) -> Iterator[Tx]:
        """Include outgoing return and ingress mirrors in the standalone seal transaction."""
        with self._resolve_ctx(tx, include_return=True) as inner:
            yield inner

    # @beacon[
    #   id=msg@Mail.answer,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Commit one kind='answer' reply_to=M row and set answered_by/answered_at first-settlement-wins inside one BEGIN IMMEDIATE without overwriting an earlier answer; answering a carried ask settles its whole repeats chain up to the root ask, so no original question stays open after its carry is answered.,
    # ]
    def answer(self, message_id: int, *, body: str, sender: str, authority: str, sender_actor: str,
               sender_class: str, author_kind: str, sender_session: str | None = None,
               disposition: str | None = None, key: str | None = None, tx: Tx | None = None) -> dict:
        """Commit one answer to ``message_id`` and settle its ask first-settlement-wins."""
        with self._tx_ctx(tx) as cur_tx:
            parent = cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone()
            if parent is None:
                raise InvalidTransition(f"M-{message_id} does not exist")
            answer_key = key or f"answer:M-{message_id}:{uuid.uuid4()}"
            try:
                recipient = parse_recipient(parent["sender"])
            except InvalidRecipient:
                recipient = "manager"
            answer_row = self.send(
                key=answer_key, kind="answer", sender=sender, recipient=recipient, body=body,
                authority=authority, sender_actor=sender_actor, sender_class=sender_class,
                author_kind=author_kind, program=parent["program"], reply_to=message_id,
                disposition=disposition, sender_session=sender_session, tx=cur_tx,
            )
            now = float(self.clock())
            settled = [int(message_id)]
            visited = {int(message_id)}
            ancestor = parent["repeats"]
            while ancestor is not None and int(ancestor) not in visited:
                visited.add(int(ancestor))
                settled.append(int(ancestor))
                origin = cur_tx.execute("SELECT repeats FROM msg_messages WHERE id = ?", (int(ancestor),)).fetchone()
                ancestor = origin["repeats"] if origin is not None else None
            for settled_id in settled:
                cur_tx.execute(
                    "UPDATE msg_messages SET answered_by = ?, answered_at = ?, version = version + 1 "
                    "WHERE id = ? AND answered_by IS NULL", (answer_row["id"], now, settled_id),
                )
            cur_tx.event("mail.answered", at=now, program=parent["program"], session=sender_session,
                         subject=f"M-{message_id}", module="msg", answer_id=answer_row["id"],
                         disposition=disposition)
            return answer_row

    # @beacon[
    #   id=msg@Mail.resolve,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Resolve held or uncertain Mail under caller authority and audit evidence, declaring configured Desk and Seats mirrors upfront. Admitted resolution preserves an unknown original delivered_to as None; withdrawal settles bound ingress as undelivered, while resend remains pending and never claims arrival.,
    # ]
    def resolve(self, message_id: int, *, as_state: str, by: str, why: str,
                evidence: Mapping[str, Any] | None = None, tx: Tx | None = None) -> dict:
        """Resolve a held/uncertain message as admitted, not admitted (or resend), or withdrawn."""
        if as_state not in ("admitted", "not_admitted", "withdrawn", "send"):
            raise InvalidEnvelope(f"as_state {as_state!r} is not one of admitted, not_admitted, withdrawn, send")
        with self._resolve_ctx(tx) as cur_tx:
            row = cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone()
            if row is None:
                raise InvalidTransition(f"M-{message_id} does not exist")
            if by not in {row["sender"], "manager", "desk", "dan"}:
                raise UnauthorizedAction(f"{by!r} may not resolve M-{message_id}")
            if row["state"] not in ("held", "uncertain"):
                raise InvalidTransition(f"M-{message_id} is {row['state']}, not held or uncertain")
            now = float(self.clock())
            ev_json = json.dumps(dict(evidence), sort_keys=True) if evidence is not None else None
            if as_state == "admitted":
                cur_tx.execute(
                    "UPDATE msg_messages SET state='delivered', delivered_at=COALESCE(delivered_at, ?), "
                    "settled_at=?, why=?, waiting_for=NULL, version=version+1 WHERE id=?",
                    (now, now, why, message_id),
                )
                resolved_as = "admitted"
            elif as_state in ("not_admitted", "send"):
                cur_tx.execute(
                    "UPDATE msg_messages SET state='pending', why=NULL, waiting_for=NULL, settled_at=NULL, "
                    "version=version+1 WHERE id=?", (message_id,),
                )
                resolved_as = "not_admitted"
            else:
                cur_tx.execute(
                    "UPDATE msg_messages SET state='withdrawn', why=?, waiting_for=NULL, settled_at=?, "
                    "version=version+1 WHERE id=?", (why, now, message_id),
                )
                resolved_as = "withdrawn"
            cur_tx.execute(
                "UPDATE msg_attempts SET state='resolved', resolved_as=?, resolved_by=?, resolved_why=?, "
                "evidence=COALESCE(?, evidence), next_look_at=NULL, version=version+1 "
                "WHERE message=? AND state='uncertain'",
                (resolved_as, by, why, ev_json, message_id),
            )
            cur_tx.event("mail.resolved", at=now, program=row["program"], subject=f"M-{message_id}", module="msg",
                         as_state=as_state, by=by, why=why, duplicate_risk=as_state in ("not_admitted", "send"))
            updated = dict(cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone())
            if str(updated["key"]).startswith("desk:") or updated["state"] in ("delivered", "withdrawn"):
                self._mirror_outcome(cur_tx, updated, None)
            return updated

    # @beacon[
    #   id=msg@Mail.resolve_handover,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Settles one open handover review as handled or moot inside BEGIN IMMEDIATE after applying the Seats read-path schemas outside it: re-resolves the live holder through engine.seats.address (never trusting stored owner columns), accepts the current holder only, and accepts Manager only with positive in-transaction proof of an unheld address; the reviewed message's admission facts are never touched.,
    # ]
    def resolve_handover(self, message_id: int, *, resolution: str, caller_session: str | None,
                         caller_role: str | None, evidence: str, tx: Tx | None = None) -> dict:
        """Resolve ``M-<message_id>``'s open handover review from the live qualified holder (or proved-unheld Manager)."""
        if resolution not in ("handled", "moot"):
            raise InvalidEnvelope(f"resolution {resolution!r} is not one of handled, moot")
        if not (isinstance(evidence, str) and evidence):
            raise InvalidEnvelope("evidence is a non-empty string")
        # The in-transaction re-resolution reads the Seats read-path schemas: them applied outside the "msg" write.
        ensure_seats_read_schemas(self.store, self.seats)
        with self._tx_ctx(tx) as cur_tx:
            obligation = cur_tx.execute(
                "SELECT * FROM msg_handover_obligations WHERE message = ?", (message_id,)).fetchone()
            if obligation is None or obligation["state"] != "open":
                raise InvalidTransition(f"M-{message_id} has no open handover review")
            msg = cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone()
            if msg is None:
                raise InvalidTransition(f"M-{message_id} does not exist")
            resolved = self._resolve_addr(msg["recipient"], fallback_program=msg["program"])
            if resolved is None:
                raise UnauthorizedAction("the address cannot be re-resolved in this transaction")
            if resolved.status == address.ResolveStatus.LIVE and resolved.session:
                if not (caller_session is not None and caller_session == resolved.session):
                    raise UnauthorizedAction(
                        f"{caller_session or caller_role!r} is not the current qualified holder ({resolved.session})")
            elif resolved.status in (address.ResolveStatus.UNHELD, address.ResolveStatus.NOT_LIVE,
                                     address.ResolveStatus.SEALED, address.ResolveStatus.NO_ROW):
                if caller_role != "manager":
                    raise UnauthorizedAction(
                        "only the Manager may resolve a review whose address is positively proved unheld")
            else:
                raise UnauthorizedAction(
                    "the address has no positive proof of a live holder or of being unheld; refusing")
            now = float(self.clock())
            resolved_by = caller_session or caller_role
            cur_tx.execute(
                "UPDATE msg_handover_obligations SET state='resolved', resolution=?, resolved_at=?, "
                "resolved_by=?, evidence=?, version=version+1 WHERE message=? AND state='open'",
                (resolution, now, resolved_by, evidence, message_id),
            )
            cur_tx.event("mail.handover_resolved", at=now, program=msg["program"], session=caller_session,
                         subject=f"M-{message_id}", module="msg", resolution=resolution,
                         resolved_by=resolved_by)
            return dict(cur_tx.execute(
                "SELECT * FROM msg_handover_obligations WHERE message = ?", (message_id,)).fetchone())

    # @beacon[
    #   id=msg@Mail.settle,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Record one outcome and attempt with normalized closed extras in four literal msg/desk/seats transaction sets. Run an explicit mirror once, then configured Desk, outgoing return and ingress mirrors without shadowing; any failure rolls every domain write back together.,
    # ]
    def settle(self, message_id: int, *, attempt_id: int | None, state: str, delivered_to: str | None = None,
               delivered_scope: str | None = None, delivered_tenure: int | None = None,
               native_message_id: str | None = None, consumed_state: str | None = None,
               delivered_via: int | None = None, mirror_fn=None, extra_modules: tuple[str, ...] = (),
               why: str | None = None) -> dict:
        """Record one delivery outcome and its attempt atomically; an attached mirror runs inside this transaction."""
        if state not in ("delivered", "withdrawn", "returned", "held", "uncertain", "pending"):
            raise InvalidEnvelope(f"settle state {state!r} is not a mailbox state")
        extras = tuple(sorted(set(extra_modules)))
        if extras not in ((), ("seats",), ("desk",), ("desk", "seats")):
            raise WriteRefused(f"Mail.settle undeclared extra_modules {extra_modules!r}")

        @contextmanager
        def _open_tx():
            """The one literal outbox declaration this settlement writes in (the code rule verifies each set)."""
            if extras == ():
                with self.store.write("msg") as tx:
                    yield tx
            elif extras == ("seats",):
                with self.store.write(("msg", "seats")) as tx:
                    yield tx
            elif extras == ("desk",):
                with self.store.write(("msg", "desk")) as tx:
                    yield tx
            elif extras == ("desk", "seats"):
                with self.store.write(("msg", "desk", "seats")) as tx:
                    yield tx
            else:   # refused above; kept so the declaration list stays closed
                raise WriteRefused(f"Mail.settle undeclared extra_modules {extra_modules!r}")

        with _open_tx() as cur_tx:
            msg = cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone()
            if msg is None:
                raise InvalidTransition(f"M-{message_id} does not exist")
            ts = float(self.clock())
            assignments = ["state = ?", "waiting_for = NULL", "version = version + 1"]
            args: list[Any] = [state]
            for column, value in (("delivered_to", delivered_to), ("delivered_scope", delivered_scope),
                                  ("delivered_tenure", delivered_tenure), ("native_message_id", native_message_id),
                                  ("consumed_state", consumed_state), ("delivered_via", delivered_via)):
                if value is not None:
                    assignments.append(f"{column} = COALESCE(?, {column})")
                    args.append(value)
            if why is not None:
                assignments.append("why = ?")
                args.append(why)
            if state == "delivered":
                assignments.append("delivered_at = COALESCE(delivered_at, ?)")
                args.append(ts)
                assignments.append("settled_at = COALESCE(settled_at, ?)")
                args.append(ts)
                if consumed_state == "consumed":
                    assignments.append("consumed_at = COALESCE(consumed_at, ?)")
                    args.append(ts)
            elif state in ("withdrawn", "returned"):
                assignments.append("settled_at = COALESCE(settled_at, ?)")
                args.append(ts)
            else:
                assignments.append("settled_at = NULL")
            args.append(message_id)
            cur_tx.execute(f"UPDATE msg_messages SET {', '.join(assignments)} WHERE id = ?", tuple(args))
            updated_msg = dict(cur_tx.execute("SELECT * FROM msg_messages WHERE id = ?", (message_id,)).fetchone())
            attempt_row = None
            if attempt_id is not None:
                attempt_state = "admitted" if state == "delivered" else (
                    "uncertain" if state == "uncertain" else "resolved")
                cur_tx.execute(
                    "UPDATE msg_attempts SET state = ?, "
                    "admitted_at = CASE WHEN ? = 'delivered' THEN COALESCE(admitted_at, ?) ELSE admitted_at END, "
                    "consumed_at = CASE WHEN ? = 'consumed' THEN COALESCE(consumed_at, ?) ELSE consumed_at END, "
                    "next_look_at = CASE WHEN ? IN ('consumed', 'not_consumed') "
                    "OR ? IN ('withdrawn', 'returned', 'held', 'pending') THEN NULL ELSE next_look_at END, "
                    "version = version + 1 WHERE id = ?",
                    (attempt_state, state, ts, consumed_state, ts, consumed_state, state, attempt_id),
                )
                found = cur_tx.execute("SELECT * FROM msg_attempts WHERE id = ?", (attempt_id,)).fetchone()
                attempt_row = dict(found) if found is not None else None
            self._mirror_outcome(cur_tx, {**updated_msg, "updated_at": ts}, attempt_row, mirror_fn=mirror_fn)
            cur_tx.event("mail.delivered" if state == "delivered" else "mail.resolved", at=ts,
                         program=updated_msg["program"], session=delivered_to or updated_msg["delivered_to"],
                         subject=f"M-{message_id}", module="msg", state=state, attempt_id=attempt_id,
                         consumed_state=consumed_state)
            return updated_msg

    # ------------------------------------------------------------------ keeper pass

    def cutover_in_progress(self) -> bool:
        """Whether a W2-C cutover import is active or interrupted before the atomic live flip.

        Fresh stores (no cutover_phase row) and live stores (cutover_state=(1,'live')) return False."""
        try:
            rows = self.store.read(
                "SELECT key, value, text_value FROM msg_counters WHERE key IN ('cutover_state', 'cutover_phase')")
        except sqlite3.OperationalError:
            return False
        by_key = {str(r["key"]): (int(r["value"]), str(r["text_value"] or "")) for r in rows}
        if by_key.get("cutover_state") == (1, "live"):
            return False
        phase = by_key.get("cutover_phase")
        if phase is None:
            return False
        return phase[0] not in (0, 4) or phase[1] not in ("pre_cutover", "live")

    # @beacon[
    #   id=msg@Mail.step,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Bounded keeper Mail maintenance with zero native I/O and interrupted-cutover fencing. Ensure Seats schemas before Phase 2, then settle unlive returns with additive Desk and Seats declarations and non-shadowing mirrors. Preserve dead-custody classification, finite cursor wraps, overdue and handover scans, and independent system worker launches without fallback.,
    # ]
    def step(self, now: float | None = None, *, world: dict | None = None) -> dict:
        """One bounded keeper pass with zero native I/O; Phase 5 requests system workers through launch_worker."""
        ts = float(self.clock()) if now is None else float(now)
        if self.cutover_in_progress():
            return {"dead_classified": 0, "overdue_notices": 0, "handover_scanned": 0,
                    "launched": [], "fenced": "cutover_in_progress"}
        ensure_seats_read_schemas(self.store, self.seats)
        dead_classified = 0
        overdue_notices = 0
        handover_scanned = 0
        deliverable_runtimes: set[str] = set()
        # Phase 1 — classify dead worker custody from the one process witness
        for attempt in self.store.read(
                "SELECT * FROM msg_attempts WHERE state = 'sending' ORDER BY taken_at, id LIMIT ?", (ACTIVE_PAGE,)):
            alive = proc_witness.witness_matches({"pid": attempt["worker_pid"],
                                                  "start_ticks": attempt["worker_start_ticks"],
                                                  "boot_id": attempt["worker_boot_id"]})
            if alive is None or alive is True:
                continue
            with self.store.write("msg") as tx:
                if attempt["write_started_at"] is None:
                    changed = tx.execute(
                        "UPDATE msg_attempts SET state='abandoned', version=version+1 "
                        "WHERE id=? AND state='sending' AND write_started_at IS NULL", (attempt["id"],)).rowcount
                    if changed == 1:
                        dead_classified += 1
                        tx.execute("UPDATE msg_messages SET state='pending', version=version+1 "
                                   "WHERE id=? AND state='delivering'", (attempt["message"],))
                else:
                    changed = tx.execute(
                        "UPDATE msg_attempts SET state='uncertain', next_look_at=?, unknown_since=?, "
                        "version=version+1 WHERE id=? AND state='sending' AND write_started_at IS NOT NULL",
                        (ts, ts, attempt["id"])).rowcount
                    if changed == 1:
                        dead_classified += 1
                        tx.execute("UPDATE msg_messages SET state='uncertain', version=version+1 "
                                   "WHERE id=? AND state='delivering'", (attempt["message"],))
        # Phase 2 — select due pending rows and maintain waiting_for. A numeric (cursor, H] wrap cursor, as in
        # Phase 4, advances one bounded page per pass through EVERY due row: rows beyond the first page are never
        # starved, and every runtime's due rows are eventually discovered.
        if self._active_high == 0 or self._active_cursor >= self._active_high:
            self._active_high = int(self.store.read("SELECT COALESCE(MAX(id), 0) FROM msg_messages")[0][0])
            self._active_cursor = 0
        active_page = self.store.read(
            'SELECT * FROM msg_messages WHERE state = ? AND "when" IN (?, ?) AND due_at <= ? '
            'AND (not_before IS NULL OR not_before <= ?) AND id > ? AND id <= ? '
            'ORDER BY id LIMIT ?',
            ("pending", "now", "idle", ts, ts, self._active_cursor, self._active_high, ACTIVE_PAGE),
        ) if self._active_high > 0 else []
        waiting_updates: dict[int, str | None] = {}
        for row in active_page:
            if self.seats is None:
                continue
            resolved = self._resolve_addr(row["recipient"], fallback_program=row["program"],
                                          wake_landed=bool(row["wake_landed"]),
                                          no_redirect=bool(row["no_redirect"]))
            if resolved is None:
                continue
            status = resolved.status
            if _should_return_unlive(resolved):
                current = self.store.read("SELECT state FROM msg_messages WHERE id = ?", (row["id"],))
                if not current or current[0]["state"] != "pending":
                    continue
                why = resolved.reason or resolved.status.value
                need_desk = str(row["key"]).startswith("desk:") and self.desk_mirror is not None
                need_seats = self.return_mirror is not None or self.seats_mirror is not None
                extra = (("desk", "seats") if need_desk and need_seats else
                         ("desk",) if need_desk else ("seats",) if need_seats else ())
                self.settle(row["id"], attempt_id=None, state="returned",
                            extra_modules=extra, why=why)
                continue
            if status == address.ResolveStatus.LIVE and resolved.session:
                runtime = _runtime_of(resolved.session)
                if runtime is not None:
                    deliverable_runtimes.add(runtime)
                if row["waiting_for"] in ("no_live_holder", "unknown_coverage", "not_before"):
                    waiting_updates[int(row["id"])] = None
                continue
            target = "no_live_holder" if status in (address.ResolveStatus.UNHELD, address.ResolveStatus.NOT_LIVE) \
                else ("unknown_coverage" if status == address.ResolveStatus.UNKNOWN else None)
            if target is None:
                continue
            if row["waiting_for"] != target:
                waiting_updates[int(row["id"])] = target
        if waiting_updates:
            # One commit for the page's waiting_for maintenance: a page of unheld rows must never cost one commit each.
            with self.store.write("msg") as tx:
                for message_id, target in waiting_updates.items():
                    tx.execute("UPDATE msg_messages SET waiting_for = ? WHERE id = ? AND state = 'pending'",
                               (target, message_id))
        if len(active_page) == ACTIVE_PAGE and int(active_page[-1]["id"]) < self._active_high:
            self._active_cursor = int(active_page[-1]["id"])
        else:
            # An empty page, a short page, or a page that reached the high end all end this wrap: reset BOTH hints to
            # 0 (as Phase 4 does) so the next pass re-reads MAX(id) and a cursor is never left frozen below a high
            # that a later message rises past — an empty due page must never hide a newly sent message.
            self._active_cursor = 0
            self._active_high = 0
        # Phase 3 — 15-minute when='now' overdue surfacing (idempotent key, never a manager self-loop). Rows that
        # already carry their notice are excluded in SQL, so the bounded page always advances past them, and the
        # page's notices commit together in ONE transaction instead of one commit per notice.
        overdue_rows = self.store.read(
            'SELECT * FROM msg_messages m WHERE m.state = ? AND m."when" = ? '
            "AND m.sender IN ('manager', 'role:primary', 'role:inbox', 'dan') AND m.recipient != 'manager' "
            "AND (m.not_before IS NULL OR m.not_before <= ?) "
            "AND (? - CASE WHEN m.not_before IS NOT NULL AND m.not_before > m.created_at "
            "THEN m.not_before ELSE m.created_at END) > ? "
            "AND NOT EXISTS (SELECT 1 FROM msg_messages n WHERE n.key = 'pending-now-overdue:M-' || m.id) "
            "ORDER BY m.id LIMIT ?",
            ("pending", "now", ts, ts, OVERDUE_NOW_S, ACTIVE_PAGE))
        if overdue_rows:
            with self.store.write("msg") as tx:
                for row in overdue_rows:
                    try:
                        self.send(key=f"pending-now-overdue:M-{row['id']}", kind="notice", when="now",
                                  sender="engine", recipient="manager",
                                  body=f"Message M-{row['id']} ({row['kind']} to {row['recipient']}) has been "
                                       f"pending past 900s.",
                                  authority="system", sender_actor="engine", sender_class="system",
                                  author_kind="system_notice", program=row["program"], tx=tx)
                    except sqlite3.IntegrityError:
                        continue
                    overdue_notices += 1
        # Phase 4 — finite (cursor, H] wrap scan for handover reviews, carry and notice-only rearm. Each row's scan
        # re-resolves the holder inside its own "msg" transaction, so the Seats read-path schemas are applied here,
        # outside every transaction, before the first one opens.
        if self._handover_high == 0 or self._handover_cursor >= self._handover_high:
            self._handover_high = int(self.store.read("SELECT COALESCE(MAX(id), 0) FROM msg_messages")[0][0])
            self._handover_cursor = 0
        if self._handover_high > 0:
            candidates = [int(row["id"]) for row in self.store.read(
                "SELECT id FROM ("
                "SELECT id FROM msg_messages WHERE state = 'delivered' "
                "AND (consumed_state IS NULL OR consumed_state != 'consumed') "
                "AND (recipient LIKE 'program:%' OR recipient LIKE 'role:%' OR recipient = 'manager') "
                "AND (about IS NULL OR about NOT LIKE 'handover:M-%') "
                "AND COALESCE(legacy, 0) = 0 "
                "AND NOT EXISTS (SELECT 1 FROM msg_handover_obligations h "
                "WHERE h.message = msg_messages.id AND h.state != 'open') "
                "UNION "
                "SELECT message AS id FROM msg_handover_obligations WHERE state = 'open'"
                ") WHERE id > ? AND id <= ? ORDER BY id LIMIT ?",
                (self._handover_cursor, self._handover_high, HANDOVER_PAGE))]
            for mid in candidates:
                handover_scanned += 1
                try:
                    with self.store.write("msg") as tx:
                        self._handover_candidate(tx, mid, ts)
                except Exception:  # noqa: BLE001 — one row's failure rolls back that row only, retried after a wrap
                    continue
            if len(candidates) == HANDOVER_PAGE and candidates[-1] < self._handover_high:
                self._handover_cursor = candidates[-1]
            else:
                self._handover_cursor = 0
                self._handover_high = 0
        # Phase 5 — due looks and detached runtime worker launches only (never inline delivery)
        for row in self.store.read(
                "SELECT DISTINCT a.adapter FROM msg_attempts a "
                "JOIN msg_messages m ON m.id = a.message "
                "WHERE a.next_look_at IS NOT NULL AND a.next_look_at <= ? "
                "AND a.state IN ('admitted', 'uncertain') "
                "AND m.state != 'held' "
                "AND a.adapter IN ('claude', 'opencode', 'antigravity')", (ts,)):
            deliverable_runtimes.add(row["adapter"])
        for runtime in sorted(deliverable_runtimes):
            try:
                # Keep Mail.step's established argv/unit_name injection while the public launcher accepts runtime.
                spawn = (lambda rt: self.spawn(
                    ["/bin/bash", str(Path(__file__).resolve().parents[2] / "oc.sh"), "mail_worker",
                     "--runtime", rt], unit_name=f"oc-mail-{rt}")) if self.spawn is not None else None
                self.launch_worker(runtime, spawn=spawn, store_path=self.store.path)
            except Exception:  # noqa: BLE001 — one runtime's worker already active never blocks the others
                continue
        return {"dead_classified": dead_classified, "overdue_notices": overdue_notices,
                "handover_scanned": handover_scanned, "launched": sorted(deliverable_runtimes)}

    def _resolve_addr(self, addr: str, fallback_program: str | None = None, wake_landed: bool = False,
                      no_redirect: bool = False):
        """The one address resolution seam: forwards P5-only keywords only when ``address.resolve`` declares them."""
        if self.seats is None:
            return None
        kwargs: dict[str, Any] = {"meta": self.meta, "index_only": True, "fallback_program": fallback_program}
        try:
            parameters = inspect.signature(address.resolve).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "wake_landed" in parameters:
            kwargs["wake_landed"] = wake_landed
        if "no_redirect" in parameters:
            kwargs["no_redirect"] = no_redirect
        return address.resolve(self.seats, addr, **kwargs)

    def _holder_tuple(self, message) -> tuple[str | None, int | None, str | None]:
        """The current canonical holder tuple ``(owner_scope, owner_tenure, owner_session)`` for one message."""
        resolved = self._resolve_addr(message["recipient"], fallback_program=message["program"])
        if resolved is None or not (resolved.status == address.ResolveStatus.LIVE and resolved.session):
            return (None, None, None)
        if resolved.kind == "role":
            holder = resolved.holder
            return (f"role:{resolved.role}", holder.number if holder is not None else None, resolved.session)
        if resolved.kind == "program":
            return (f"program:{resolved.program}",
                    _program_tenure_number(self.meta, resolved.program, resolved.session), resolved.session)
        return (None, None, None)

    def _handover_candidate(self, tx: Tx, mid: int, ts: float) -> None:
        """One reviewed message inside its own transaction; never mutates the reviewed message itself."""
        message = tx.execute("SELECT * FROM msg_messages WHERE id = ?", (mid,)).fetchone()
        if message is None:
            return
        obligation = tx.execute("SELECT * FROM msg_handover_obligations WHERE message = ?", (mid,)).fetchone()
        if message["consumed_state"] == "consumed":
            if obligation is not None and obligation["state"] == "open":
                tx.execute(
                    "UPDATE msg_handover_obligations SET state='resolved', resolution='consumed', resolved_at=?, "
                    "resolved_by='engine', version=version+1 WHERE message=? AND state='open'", (ts, mid))
                tx.event("mail.handover_resolved", at=ts, program=message["program"], subject=f"M-{mid}",
                         module="msg", resolution="consumed")
            return
        # A settled review is never presented again: a later owner change re-keys the notice
        # (inherit:M-...:<tenure>:<session>), so without this guard every resolved review re-pages each new holder.
        if obligation is not None and obligation["state"] != "open":
            return
        # Inherited pre-cutover rows (legacy=1) carry no delivered_scope/tenure and an unknowable consumption, so the
        # holder comparison below always fails for them: they get no per-row review, carry or Manager page. Any review
        # already open for them stays listed by `oc.sh room mail inherited` for a bulk disposition.
        if int(message["legacy"] or 0) == 1:
            return
        logical_scope = message["recipient"]
        owner_scope, owner_tenure, owner_session = self._holder_tuple(message)
        delivered = (message["delivered_scope"], message["delivered_tenure"], message["delivered_to"])
        if delivered == (owner_scope, owner_tenure, owner_session):
            return
        if message["consumed_state"] == "not_consumed":
            predecessor, can_carry = message["delivered_to"], False
            if self.meta is not None and predecessor:
                try:
                    view = self.meta.session(predecessor, index_only=True)
                    if (view is not None and not source_silent(view, view.backend, backend=view.backend)
                            and getattr(view, "lifecycle_state", None) in ("closed", "ended")):
                        can_carry = True
                except Exception:  # noqa: BLE001 — an unreadable predecessor is not positive proof of non-open
                    can_carry = False
            if can_carry:
                allowed = True
                for checker in _validity_checkers(self, message):
                    try:
                        allowed, _reason = _call_validity_checker(checker, tx, dict(message))
                    except Exception:  # noqa: BLE001 — a failed validity check fails closed, zero carry
                        allowed = False
                    if not allowed:
                        break
                if not allowed:
                    return
                self.send(
                    key=f"carry:M-{mid}", kind=message["kind"], sender=message["sender"],
                    sender_session=message["sender_session"],
                    stamp=json.loads(message["stamp"]) if message["stamp"] else None,
                    authority=message["authority"], sender_actor=message["sender_actor"],
                    sender_class=message["sender_class"], author_kind=message["author_kind"],
                    policy_kinds=json.loads(message["policy_kinds"] or "[]"),
                    delegation_ap=message["delegation_ap"], resume_grant=message["resume_grant"],
                    follow_up_ap=message["follow_up_ap"], disposition=message["disposition"],
                    recipient=message["recipient"], program=message["program"], when=message["when"],
                    body=message["body"] or "", reply_to=message["reply_to"], repeats=mid,
                    about=message["about"], about_rev=message["about_rev"],
                    wake_landed=bool(message["wake_landed"]), no_redirect=bool(message["no_redirect"]), tx=tx,
                )
                if obligation is None:
                    tx.execute(
                        "INSERT INTO msg_handover_obligations(message, scope, owner_scope, owner_tenure, "
                        "owner_session, state, opened_at, resolved_at, resolved_by, resolution, version) "
                        "VALUES (?, ?, ?, ?, ?, 'resolved', ?, ?, 'engine', 'carried', 1)",
                        (mid, logical_scope, owner_scope, owner_tenure, owner_session, ts, ts))
                else:
                    tx.execute(
                        "UPDATE msg_handover_obligations SET state='resolved', resolution='carried', "
                        "resolved_at=?, resolved_by='engine', version=version+1 WHERE message=?", (ts, mid))
                tx.event("mail.handover_resolved", at=ts, program=message["program"], session=owner_session,
                         subject=f"M-{mid}", module="msg", owner_scope=owner_scope,
                         owner_tenure=owner_tenure, resolution="carried")
                return
        if obligation is None:
            tx.execute(
                "INSERT INTO msg_handover_obligations(message, scope, owner_scope, owner_tenure, owner_session, "
                "state, opened_at, version) VALUES (?, ?, ?, ?, ?, 'open', ?, 1)",
                (mid, logical_scope, owner_scope, owner_tenure, owner_session, ts))
            tx.event("mail.handover_opened", at=ts, program=message["program"], session=owner_session,
                     subject=f"M-{mid}", module="msg", scope=logical_scope, owner_scope=owner_scope,
                     owner_tenure=owner_tenure)
        if owner_session and owner_scope and owner_tenure is not None:
            notice_key = (f"inherit:M-{mid}:{logical_scope}:{owner_scope}:{owner_tenure}:{owner_session}")
            existing = tx.execute("SELECT * FROM msg_messages WHERE key = ?", (notice_key,)).fetchone()
            if existing is None:
                notice = self.send(
                    key=notice_key, kind="notice", when="now", sender="engine", recipient=owner_scope,
                    program=message["program"], about=f"handover:M-{mid}",
                    body=(f"Handover review required for M-{mid} (admitted to {message['delivered_to']} under "
                          f"receipt {message['native_message_id']}; consumption "
                          f"{message['consumed_state'] or 'unknown'}). Inspect M-{mid} and run "
                          f"oc.sh room mail resolve-handover M-{mid} --as handled|moot --evidence-file F."),
                    authority="system", sender_actor="engine", sender_class="system",
                    author_kind="system_notice", intended_session=owner_session, tx=tx)
                active_notice_id = notice["id"]
            else:
                active_notice_id = existing["id"]
                unaccepted = (existing["state"] in ("withdrawn", "returned")
                              and ((existing["state"] == "withdrawn" and existing["why"] == "review_owner_changed")
                                   or (existing["state"] == "returned"
                                       and existing["why"] == "review_route_unavailable")))
                if unaccepted and existing["legacy"] == 0:
                    attempts = tx.execute(
                        "SELECT * FROM msg_attempts WHERE message = ? ORDER BY n", (active_notice_id,)).fetchall()

                    def proved_unadmitted(attempt) -> bool:
                        if attempt["write_started_at"] is None and attempt["state"] in (
                                "sending", "abandoned", "refused"):
                            return True
                        if attempt["state"] == "refused":
                            return True
                        return (attempt["state"] == "resolved"
                                and attempt["resolved_as"] == "not_admitted")

                    if all(proved_unadmitted(attempt) for attempt in attempts):
                        tx.execute(
                            "UPDATE msg_attempts SET state='abandoned', version=version+1 "
                            "WHERE message=? AND state='sending' AND write_started_at IS NULL",
                            (active_notice_id,))
                        tx.execute(
                            "UPDATE msg_messages SET state='pending', why=NULL, settled_at=NULL, waiting_for=NULL, "
                            "version=version+1 WHERE id=?", (active_notice_id,))
                        tx.event("review_presentation_retry", at=ts, program=message["program"],
                                 session=owner_session, subject=f"M-{mid}", module="msg",
                                 notice=active_notice_id, key=notice_key)
            if obligation is None or (
                    obligation["owner_scope"], obligation["owner_tenure"], obligation["owner_session"],
                    obligation["notice"]) != (owner_scope, owner_tenure, owner_session, active_notice_id):
                tx.execute(
                    "UPDATE msg_handover_obligations SET owner_scope=?, owner_tenure=?, owner_session=?, notice=?, "
                    "version=version+1 WHERE message=? AND state='open'",
                    (owner_scope, owner_tenure, owner_session, active_notice_id, mid))
            tx.execute(
                "UPDATE msg_messages SET state='withdrawn', why='review_owner_changed', settled_at=?, "
                "waiting_for=NULL, version=version+1 WHERE about=? AND id != ? AND state='pending'",
                (ts, f"handover:M-{mid}", active_notice_id))

    # ------------------------------------------------------------------ retention

    def prune_step(self, now: float, after: tuple[int, float, int] | tuple[float, int] | None = None) -> RetentionStep:
        """One bounded retention step: clear 30-day settled bodies, prune 90-day child rows, keep every tombstone.

        ``after`` is the phased cursor ``(phase, settled_at, id)`` — phase 0 clears bodies, phase 1 prunes child rows —
        and a legacy 2-tuple ``(settled_at, id)`` reads as phase 0. Each loop stops at the act cap strictly BEFORE it
        examines or advances past another row, so no eligible row is ever skipped by the returned cursor."""
        body_cutoff = float(now) - BODY_RETENTION_S
        row_cutoff = float(now) - ROW_RETENTION_S
        reference_cutoff = float(now) - ROW_RETENTION_S
        protected = (
            "(m.state NOT IN ('delivered','withdrawn','returned') OR m.settled_at IS NULL"
            " OR (m.kind = 'ask' AND m.answered_by IS NULL)"
            " OR EXISTS (SELECT 1 FROM msg_handover_obligations o WHERE o.message = m.id AND o.state = 'open')"
            " OR EXISTS (SELECT 1 FROM msg_handover_obligations o WHERE o.state = 'open'"
            "            AND m.about = 'handover:M-' || o.message)"
            " OR EXISTS (SELECT 1 FROM msg_messages r"
            "            WHERE (r.reply_to = m.id OR r.repeats = m.id OR r.delivered_via = m.id)"
            "              AND (r.state NOT IN ('delivered','withdrawn','returned') OR r.settled_at IS NULL"
            "                   OR r.settled_at > ? OR (r.kind = 'ask' AND r.answered_by IS NULL))))"
        )
        phase = 0
        cursor_age: float | None = None
        cursor_id: int | None = None
        if after is not None:
            if len(after) == 3:
                phase = 1 if int(after[0]) == 1 else 0
                cursor_age, cursor_id = float(after[1]), int(after[2])
            else:
                cursor_age, cursor_id = float(after[0]), int(after[1])
        examined = 0
        acted = 0
        last_cursor = None if cursor_age is None else (phase, cursor_age, cursor_id)
        with self.store.write("msg") as tx:
            # 30-day body clear
            if phase == 0:
                where = ["m.settled_at IS NOT NULL", "m.settled_at <= ?", "m.body IS NOT NULL"]
                args: list[Any] = [reference_cutoff, body_cutoff]
                if cursor_age is not None:
                    where.append("(m.settled_at > ? OR (m.settled_at = ? AND m.id > ?))")
                    args.extend([cursor_age, cursor_age, cursor_id])
                args.append(RETENTION_EXAMINE_LIMIT)
                for row in tx.execute(
                        f"SELECT m.id, m.settled_at, CASE WHEN {protected} THEN 1 ELSE 0 END AS _protected "
                        f"FROM msg_messages m WHERE {' AND '.join(where)} ORDER BY m.settled_at, m.id LIMIT ?",
                        tuple(args)).fetchall():
                    if acted >= RETENTION_DELETE_LIMIT:
                        break
                    examined += 1
                    last_cursor = (0, float(row["settled_at"]), int(row["id"]))
                    if row["_protected"]:
                        continue
                    tx.execute("UPDATE msg_messages SET body = NULL WHERE id = ?", (row["id"],))
                    tx.execute("UPDATE msg_attempts SET composed_body = NULL WHERE message = ?", (row["id"],))
                    acted += 1
            # 90-day child-row prune, keeping every msg_messages header/key tombstone
            if examined < RETENTION_EXAMINE_LIMIT and acted < RETENTION_DELETE_LIMIT:
                remaining = RETENTION_EXAMINE_LIMIT - examined
                where = ["m.settled_at IS NOT NULL", "m.settled_at <= ?",
                         "(m.stamp IS NOT NULL "
                         " OR EXISTS (SELECT 1 FROM msg_attempts a WHERE a.message = m.id) "
                         " OR EXISTS (SELECT 1 FROM msg_records r WHERE r.message_id = m.id))"]
                args = [reference_cutoff, row_cutoff]
                if phase == 1 and cursor_age is not None:
                    where.append("(m.settled_at > ? OR (m.settled_at = ? AND m.id > ?))")
                    args.extend([cursor_age, cursor_age, cursor_id])
                args.append(remaining)
                for row in tx.execute(
                        f"SELECT m.id, m.settled_at, CASE WHEN {protected} THEN 1 ELSE 0 END AS _protected "
                        f"FROM msg_messages m WHERE {' AND '.join(where)} ORDER BY m.settled_at, m.id LIMIT ?",
                        tuple(args)).fetchall():
                    if acted >= RETENTION_DELETE_LIMIT:
                        break
                    examined += 1
                    last_cursor = (1, float(row["settled_at"]), int(row["id"]))
                    if row["_protected"]:
                        continue
                    tx.execute("DELETE FROM msg_attempts WHERE message = ?", (row["id"],))
                    tx.execute("DELETE FROM msg_records WHERE message_id = ?", (row["id"],))
                    tx.execute("UPDATE msg_messages SET body = NULL, stamp = NULL WHERE id = ?", (row["id"],))
                    acted += 1
        exhausted = examined < RETENTION_EXAMINE_LIMIT and acted < RETENTION_DELETE_LIMIT
        return RetentionStep(examined=examined, deleted=acted, cursor=None if exhausted else last_cursor,
                             exhausted=exhausted)
