"""The docket's decision state machine (W3-A §6.3): one slim fact table, a computed effective instruction and the
applied-and-resume protocol.

What a caller learns:

- ``Docket.ensure(store)`` applies the additive ``dk`` schema; ``Docket(store, mail=…, desk=…, meta=…, seats=…,
  cards=…, clock=…)`` is the one docket over that store.
- ``open`` records one decision fact, idempotent on ``message``/``key``; ``get``/``list``/``by_ruling`` read it with a
  FRESH effective instruction (never a cached column); ``effective`` is that one computation.
- ``answer`` writes one higher-authority instruction in the caller's declared outbox transaction, a fenced lower rank
  withdrawn ``why='fenced'`` in that same transaction, superseded pending revisions withdrawn, an applied decision
  reopened.
- ``applied`` verifies the caller's fresh holder authority and the effective revision, commits the application fact,
  ends the card's typed wait, then pays an owed resume only after the seal lock, a card sync and the four §6.11
  predicates, and only when a read-back proves an accepted resume at or after the application time.
- ``step`` tracks unpaid resume debts with keyed 30-minute and 60-minute items and emits one handover snapshot per new
  tenure; ``backfill_cohort`` binds the W3 activation cohort idempotently.

Zero Workflowy I/O lives here except the one card sync ``applied`` performs for an owed resume; the effective
instruction is always computed, never stored.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import asyncio
import inspect
import json
import re
import time

from ..store import Store, Tx

from . import (
    AUTHORITY_RANK,
    CLOSINGS,
    DECIDERS,
    DecisionConflict,
    DecisionNotFound,
    DocketError,
    StaleHolderOrRevError,
    UnknownAuthorityError,
    format_instruction_header,
    validate_refs,
)
from . import schema

_AP_RE = re.compile(r"^\[ap:[A-Z0-9]{4,}\]$")
_RESUME_WINDOW_S = 1800.0
_DEBT_PASS_LIMIT = 100
_HANDOVER_PASS_LIMIT = 100
_OPEN_MSG_STATES = ("delivering", "delivered", "uncertain", "held")


def _normal(decision_id: str) -> str:
    """One decision id as stored: stripped and upper-cased."""
    return str(decision_id).strip().upper()


def _core_of(program: str) -> str:
    """The engine core of a ``[ap:CORE]`` program handle."""
    return str(program).strip()[4:-1].upper()


def _has_table(conn, name: str) -> bool:
    """Whether one engine table already exists, read through a Tx, a ReadSnapshot or the Store."""
    sql = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
    if isinstance(conn, Tx):
        return bool(conn.execute(sql, (name,)).fetchone())
    return bool(conn.read(sql, (name,)))


def _fetchall(conn, sql: str, args=()) -> list:
    """Rows of one statement through a Tx, a ReadSnapshot or the Store."""
    if isinstance(conn, Tx):
        return conn.execute(sql, args).fetchall()
    return conn.read(sql, args)


def _fetchone(conn, sql: str, args=()):
    rows = _fetchall(conn, sql, args)
    return rows[0] if rows else None


# @beacon[
#   id=dk@compute_effective,
#   slice_labels=opc-decisions,opc-engine,
#   kind=ast,
#   comment=Compute a decision's standing instruction fresh: Desk instructing rulings and Manager/Dan answers ranked dan > manager > desk, a fenced withdrawn carrier never resurrected, None when nothing stands.,
# ]
def compute_effective(conn, decision_id: str) -> dict | None:
    """The one effective instruction for ``decision_id``, computed over ``conn``; None when nothing stands."""
    did = _normal(decision_id)
    candidates: list[dict] = []
    if _has_table(conn, "desk_rulings"):
        has_messages = _has_table(conn, "msg_messages")
        rulings = _fetchall(
            conn,
            "SELECT ruling_id, outcome, state, authority_actor, delivery_key, written_at_ms FROM desk_rulings "
            "WHERE decision_id = ? AND outcome IN ('settled', 'going-ahead', 'decided') "
            "AND state IN ('active', 'confirmed')",
            (did,),
        )
        for ruling in rulings:
            message = None
            if has_messages:
                if ruling["delivery_key"]:
                    found = _fetchall(
                        conn,
                        "SELECT id, about_rev, body, state, why FROM msg_messages WHERE key = ?",
                        (f"desk:{ruling['delivery_key']}",),
                    )
                else:
                    found = _fetchall(
                        conn,
                        "SELECT id, about_rev, body, state, why FROM msg_messages "
                        "WHERE about = ? AND kind = 'ruling' AND authority = 'desk' ORDER BY id DESC LIMIT 1",
                        (did,),
                    )
                message = dict(found[0]) if found else None
            if message is not None and message["state"] == "withdrawn" and message["why"] == "fenced":
                continue
            confirmed = ruling["state"] == "confirmed" and ruling["authority_actor"] in ("manager", "dan")
            authority = ruling["authority_actor"] if confirmed else "desk"
            revision = int(message["about_rev"]) if message is not None and message["about_rev"] is not None else 0
            candidates.append({
                "source": "desk",
                "authority": authority,
                "authority_rank": AUTHORITY_RANK[authority],
                "about_rev": revision,
                "ruling_id": ruling["ruling_id"],
                "message_id": int(message["id"]) if message is not None else None,
                "state": ruling["state"],
                "body_summary": (message["body"] or "")[:160] if message is not None else "",
            })
    if _has_table(conn, "msg_messages"):
        answers = _fetchall(
            conn,
            "SELECT id, authority, about_rev, state, body FROM msg_messages WHERE about = ? AND kind = 'ruling' "
            "AND about_rev IS NOT NULL AND authority IN ('manager', 'dan') AND state != 'withdrawn'",
            (did,),
        )
        for answer in answers:
            candidates.append({
                "source": "mail",
                "authority": answer["authority"],
                "authority_rank": AUTHORITY_RANK[answer["authority"]],
                "about_rev": int(answer["about_rev"]),
                "ruling_id": None,
                "message_id": int(answer["id"]),
                "state": answer["state"],
                "body_summary": (answer["body"] or "")[:160],
            })
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item["authority_rank"], item["about_rev"], item.get("message_id") or 0))


def _next_about_rev(tx: Tx, decision_id: str) -> int:
    """The next instruction revision for a decision."""
    row = tx.execute(
        "SELECT COALESCE(MAX(about_rev), 0) + 1 FROM msg_messages WHERE about = ? AND about_rev IS NOT NULL",
        (_normal(decision_id),),
    ).fetchone()
    return int(row[0])


# @beacon[
#   id=dk@build_handover_snapshot,
#   slice_labels=opc-decisions,opc-engine,
#   kind=ast,
#   comment=Build one incoming Conductor's handover snapshot in one read: open decisions with their effective revision, unpaid resume debts, unanswered asks and unconsumed predecessor admissions, ending with the room program command.,
# ]
def build_handover_snapshot(conn, program: str, conductor_n: int, now: float) -> dict:
    """The Phase B gatherer: what a new tenure must learn, in one read, with no Workflowy source read."""
    open_decisions = []
    for row in _fetchall(
        conn, "SELECT id FROM dk_decisions WHERE program = ? AND state = 'open' ORDER BY seq", (program,)
    ):
        effective = compute_effective(conn, row["id"])
        open_decisions.append({"id": row["id"], "about_rev": effective["about_rev"] if effective else None})
    debts = [row["id"] for row in _fetchall(
        conn,
        "SELECT id FROM dk_decisions WHERE program = ? AND state = 'applied' AND resume_owed = 1 "
        "AND resume_paid_at IS NULL ORDER BY seq",
        (program,),
    )]
    asks: list[int] = []
    admissions: list[int] = []
    if _has_table(conn, "msg_messages"):
        asks = [int(row["id"]) for row in _fetchall(
            conn,
            "SELECT id FROM msg_messages WHERE program = ? AND kind = 'ask' AND answered_at IS NULL "
            "AND state IN ('pending', 'delivering', 'delivered', 'uncertain') ORDER BY id",
            (program,),
        )]
        admissions = [int(row["id"]) for row in _fetchall(
            conn,
            "SELECT id FROM msg_messages WHERE program = ? AND consumed_state IN ('not_consumed', 'unknown') "
            "AND state IN ('delivered', 'uncertain') AND delivered_tenure IS NOT NULL "
            "AND delivered_tenure < ? ORDER BY id",
            (program, conductor_n),
        )]
    lines = [f"Handover snapshot for {program}: Conductor -{conductor_n:03d} takes over."]
    if open_decisions:
        lines.append("Open decisions: " + ", ".join(
            f"{item['id']} (effective rev {item['about_rev'] if item['about_rev'] is not None else 'none'})"
            for item in open_decisions
        ))
    if debts:
        lines.append("Unpaid resume debts: " + ", ".join(debts))
    if asks:
        lines.append("Unanswered asks: " + ", ".join(f"M-{mid}" for mid in asks))
    if admissions:
        lines.append("Unconsumed predecessor admissions: " + ", ".join(f"M-{mid}" for mid in admissions))
    non_empty = bool(open_decisions or debts or asks or admissions)
    if non_empty:
        lines.append(f"Start from current state: oc.sh room program {program}")
    return {
        "program": program,
        "conductor_n": conductor_n,
        "open_decisions": open_decisions,
        "debts": debts,
        "asks": asks,
        "admissions": admissions,
        "non_empty": non_empty,
        "body": "\n".join(lines) if non_empty else "",
        "read_at": now,
    }


class Docket:
    """The docket over one engine Store."""

    def __init__(self, store: Store, *, mail=None, desk=None, meta=None, seats=None, cards=None,
                 clock=time.time, holds_fn=None, sync_and_lock=None):
        self.store = store
        self.mail = mail
        self.desk = desk
        self.meta = meta
        self.seats = seats
        self.cards = cards
        self.clock = clock
        self.holds_fn = holds_fn
        self.sync_and_lock = sync_and_lock
        self._debt_after: tuple[float, int] | None = None
        self._handover_after_handle: str | None = None

    # @beacon[
    #   id=dk@Docket.ensure,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Apply the additive dk schema through the one Store schema seam and return its version.,
    # ]
    @classmethod
    def ensure(cls, store: Store) -> int:
        return schema.ensure(store)

    def _cards(self):
        if self.cards is None:
            from program_cards import ProgramCards
            self.cards = ProgramCards(clock=self.clock)
        return self.cards

    def _holds(self, scope: str, session: str) -> dict:
        if self.holds_fn is not None:
            return self.holds_fn(scope, session=session, fresh=True)
        from ..room import Room
        return Room.over(self.store, meta=self.meta, seats=self.seats, clock=self.clock).holds(
            scope, session=session, fresh=True)["data"]

    def _attach_decision(self, ruling_id: str, decision_id: str, tx=None) -> bool:
        if self.desk is None:
            raise DocketError("a Desk is required to bind a card ruling to a decision")
        parameters = inspect.signature(self.desk.attach_decision).parameters
        if tx is not None and "tx" in parameters:
            return self.desk.attach_decision(ruling_id, decision_id, tx=tx)
        return self.desk.attach_decision(ruling_id, decision_id)

    def _record_fate(self, ruling_id: str, body: str, *, by_turn, authority: str, actor_ref, ts: float, tx) -> dict:
        parameters = inspect.signature(self.desk.record_fate).parameters
        kwargs = dict(note=body[:500], by_turn=by_turn, actor_kind=authority, actor_ref=actor_ref,
                      now_ms=round(ts * 1000))
        extra = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())
        if "tx" in parameters or extra:
            kwargs["tx"] = tx
        if "mail" in parameters or extra:
            kwargs["mail"] = self.mail
        return self.desk.record_fate(ruling_id, "close", **kwargs)

    # ------------------------------------------------------------------ facts

    # @beacon[
    #   id=dk@Docket.open,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Record one decision fact idempotently on message and key inside the caller's dk transaction or one of its own; allocate D-N from dk_counters and commit a decision.opened event only when it is new.,
    # ]
    def open(self, *, asker, decider, program=None, message=None, key=None, refs=(), now=None, tx=None) -> dict:
        from ..msg.vocab import InvalidRecipient, parse_recipient
        try:
            canonical_asker = parse_recipient(asker)
        except InvalidRecipient as exc:
            raise ValueError(str(exc)) from None
        if decider not in DECIDERS:
            raise ValueError(f"decider {decider!r} is not one of {', '.join(DECIDERS)}")
        if program is not None and not _AP_RE.fullmatch(program):
            raise ValueError(f"program is a bracketed [ap:CORE] handle, not {program!r}")
        refs_json = validate_refs(refs)
        ts = float(self.clock()) if now is None else float(now)
        if tx is not None:
            return self._open_inside(tx, canonical_asker, decider, program, message, key, refs_json, ts)
        if self.mail is not None:
            with self.store.write(("dk", "msg")) as cur_tx:
                return self._open_inside(cur_tx, canonical_asker, decider, program, message, key, refs_json, ts)
        with self.store.write("dk") as cur_tx:
            return self._open_inside(cur_tx, canonical_asker, decider, program, message, key, refs_json, ts)

    def _open_inside(self, tx: Tx, asker: str, decider: str, program, message, key, refs_json: str, ts: float) -> dict:
        by_msg = tx.execute("SELECT * FROM dk_decisions WHERE message = ?", (message,)).fetchone() \
            if message is not None else None
        by_key = tx.execute("SELECT * FROM dk_decisions WHERE key = ?", (key,)).fetchone() \
            if key is not None else None
        if by_msg is not None and by_key is not None and by_msg["id"] != by_key["id"]:
            raise DecisionConflict(f"message {message!r} and key {key!r} name different decisions")
        existing = by_msg if by_msg is not None else by_key
        if existing is not None:
            return dict(existing)
        counter = tx.execute("UPDATE dk_counters SET value = value + 1 WHERE key = 'decision_seq' RETURNING value")
        seq = int(counter.fetchone()[0])
        did = f"D-{seq}"
        tx.execute(
            "INSERT INTO dk_decisions(id, seq, message, key, program, asker, decider, state, refs_json, opened_at, "
            "version) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 1)",
            (did, seq, message, key, program, asker, decider, refs_json, ts),
        )
        tx.event("decision.opened", at=ts, program=program, subject=did, module="dk", decider=decider, asker=asker)
        return dict(tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone())

    # @beacon[
    #   id=dk@Docket.get,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Read one decision with its freshly computed effective instruction and every instruction message, inside the caller's snapshot or one read snapshot.,
    # ]
    def get(self, decision_id, *, tx=None) -> dict:
        did = _normal(decision_id)
        if tx is not None:
            return self._get_with(tx, did)
        with self.store.read_snapshot() as snap:
            return self._get_with(snap, did)

    def _get_with(self, conn, did: str) -> dict:
        row = _fetchone(conn, "SELECT * FROM dk_decisions WHERE id = ?", (did,))
        if row is None:
            raise DecisionNotFound(did)
        instructions = []
        if _has_table(conn, "msg_messages"):
            instructions = [dict(item) for item in _fetchall(
                conn, "SELECT * FROM msg_messages WHERE about = ? AND kind = 'ruling' ORDER BY id", (did,))]
        return {**dict(row), "effective": compute_effective(conn, did), "instructions": instructions}

    # @beacon[
    #   id=dk@Docket.by_ruling,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Resolve one Desk ruling id to its bound decision, or None when no ruling or binding exists.,
    # ]
    def by_ruling(self, ruling_id: str) -> dict | None:
        if not _has_table(self.store, "desk_rulings"):
            return None
        rows = self.store.read("SELECT decision_id FROM desk_rulings WHERE ruling_id = ?", (ruling_id,))
        if not rows or rows[0][0] is None:
            return None
        return self.get(rows[0][0])

    # @beacon[
    #   id=dk@Docket.list,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Read decisions in seq order with filters (open, owing resume, program, decider), one page plus has-more, each row carrying its computed effective revision and authority.,
    # ]
    def list(self, *, open_only=False, owing_resume=False, program=None, decider=None, limit=20,
             after_seq=None) -> tuple[list[dict], bool]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError(f"limit is a positive integer, not {limit!r}")
        clauses: list[str] = []
        args: list = []
        if open_only:
            clauses.append("state = 'open'")
        if owing_resume:
            clauses.append("state = 'applied' AND resume_owed = 1 AND resume_paid_at IS NULL")
        if program is not None:
            clauses.append("program = ?")
            args.append(program)
        if decider is not None:
            clauses.append("decider = ?")
            args.append(decider)
        if after_seq is not None:
            clauses.append("seq > ?")
            args.append(int(after_seq))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM dk_decisions{where} ORDER BY seq ASC LIMIT ?"
        args.append(limit + 1)
        with self.store.read_snapshot() as snap:
            rows = snap.read(sql, args)
            items = []
            for row in rows[:limit]:
                item = dict(row)
                effective = compute_effective(snap, item["id"])
                item["effective_rev"] = effective["about_rev"] if effective else None
                item["effective_authority"] = effective["authority"] if effective else None
                items.append(item)
        return items, len(rows) > limit

    # @beacon[
    #   id=dk@Docket.effective,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Compute one decision's effective instruction over the caller's snapshot or the Store, never a stored copy.,
    # ]
    def effective(self, decision_id, *, snap=None) -> dict | None:
        return compute_effective(snap if snap is not None else self.store, _normal(decision_id))

    # @beacon[
    #   id=dk@Docket.instruction_valid,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=The MailWorker validity gate inside its accepting tx: a ruling instruction is valid only for an open, non-moot decision and the effective revision — a withdrawn or closed decision, or one closed as withdrawn, wiped, program_sealed or moot, refuses — while notices and non-ruling rows are never fenced.,
    # ]
    def instruction_valid(self, tx: Tx, msg: Mapping) -> tuple[bool, str | None]:
        about = msg.get("about")
        if not (isinstance(about, str) and about.startswith("D-")):
            return True, None
        if msg.get("kind") != "ruling" or msg.get("about_rev") is None:
            return True, None
        did = _normal(about)
        row = tx.execute("SELECT id, state, closing FROM dk_decisions WHERE id = ?", (did,)).fetchone()
        if (row is None or row["state"] in ("withdrawn", "closed")
                or row["closing"] in ("withdrawn", "wiped", "program_sealed", "moot")):
            return False, f"decision {did} is closed/withdrawn"
        effective = compute_effective(tx, did)
        if effective is None or int(effective["about_rev"]) != int(msg["about_rev"]):
            return False, (f"{did} rev {msg['about_rev']} superseded by effective rev "
                           f"{effective['about_rev'] if effective else 'none'}")
        return True, None

    # ------------------------------------------------------------------ answer

    # @beacon[
    #   id=dk@Docket.answer,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Write one Manager/Dan instruction and its fence in one declared outbox transaction: a keyed answer replays the stored message with zero writes; otherwise the next revision is computed, the card set resolved and validated inside the transaction, the instruction header body sent, a fenced copy withdrawn why=fenced, the card closed, superseded pending revisions withdrawn and an applied decision reopened; a fresh effective instruction is returned.,
    # ]
    def answer(self, decision_id, *, authority, body, actor_ref=None, by_turn=None, card_ruling_id=None,
               when="now", key=None, refs=(), now=None) -> dict:
        did = _normal(decision_id)
        if authority not in ("manager", "dan"):
            raise ValueError(f"authority {authority!r} is not manager or dan")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("an answer's body is non-empty text")
        if when not in ("now", "idle"):
            raise ValueError(f"when {when!r} is now or idle")
        new_refs = json.loads(validate_refs(refs))
        ts = float(self.clock()) if now is None else float(now)
        if self.mail is None:
            raise DocketError("a Mail is required to answer a decision")
        # The card set is resolved and validated inside the answer transaction, never by a pre-transaction read.
        if card_ruling_id is not None or (self.desk is not None and _has_table(self.store, "desk_rulings")):
            with self.store.write(("dk", "desk", "msg")) as tx:
                return self._answer_inside(tx, did, authority, body, actor_ref, by_turn, card_ruling_id, when, key,
                                           new_refs, ts)
        with self.store.write(("dk", "msg")) as tx:
            return self._answer_inside(tx, did, authority, body, actor_ref, by_turn, card_ruling_id, when, key,
                                       new_refs, ts)

    def _answer_card_rids(self, tx: Tx, did: str, card_ruling_id) -> list[str]:
        """The cards this answer closes, resolved and validated against the answer transaction's snapshot."""
        if card_ruling_id is not None:
            if self.desk is None:
                raise DocketError("a Desk is required to answer a Desk card")
            card = tx.execute(
                "SELECT ruling_id, decision_id, outcome, state FROM desk_rulings WHERE ruling_id = ?",
                (card_ruling_id,),
            ).fetchone()
            if card is None:
                raise DecisionNotFound(card_ruling_id)
            if card["decision_id"] != did or card["outcome"] not in ("to-dan", "to-manager"):
                raise DecisionConflict(f"card {card_ruling_id!r} is not an open {did} card")
            return [card_ruling_id]
        if _has_table(tx, "desk_rulings"):
            rows = tx.execute(
                "SELECT ruling_id FROM desk_rulings WHERE decision_id = ? AND outcome IN ('to-dan', 'to-manager') "
                "AND state = 'active' ORDER BY written_at_ms",
                (did,),
            ).fetchall()
            if rows and self.desk is None:
                raise DocketError("a Desk is required to answer a Desk card")
            return [row["ruling_id"] for row in rows]
        return []

    def _answer_inside(self, tx, did, authority, body, actor_ref, by_turn, card_ruling_id, when, key, new_refs,
                       ts) -> dict:
        row = tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone()
        if row is None:
            raise DecisionNotFound(did)
        row = dict(row)
        if row["state"] == "withdrawn" or row["closing"] == "program_sealed":
            raise DecisionConflict(f"decision {did} is {row['closing'] or row['state']}")
        current_eff = compute_effective(tx, did)
        if key is not None:
            existing = tx.execute("SELECT * FROM msg_messages WHERE key = ?", (key,)).fetchone()
            if existing is not None:
                existing = dict(existing)
                if existing["about"] != did:
                    raise DecisionConflict(f"answer key {key!r} belongs to {existing['about']}, not {did}")
                return {"decision": row, "message": existing, "about_rev": existing["about_rev"],
                        "fenced": (existing["state"] == "withdrawn" and existing["why"] == "fenced"),
                        "effective": compute_effective(tx, did), "supersedes_message": None}
        rids = self._answer_card_rids(tx, did, card_ruling_id)
        next_rev = _next_about_rev(tx, did)
        fenced = current_eff is not None and AUTHORITY_RANK[authority] < AUTHORITY_RANK[current_eff["authority"]]
        if authority == "dan":
            sender, sender_actor, sender_class, author_kind = "dan", "dan", "human", "dan"
        else:
            sender, sender_actor, sender_class, author_kind = ("manager", "manager", "standing_role",
                                                               "manager_coordination")
        msg_key = key or f"decision:{did}:r{next_rev}"
        message = self.mail.send(
            key=msg_key, kind="ruling", when=when, sender=sender, recipient=row["asker"], program=row["program"],
            body=format_instruction_header(did, next_rev, authority, body), authority=authority,
            sender_actor=sender_actor, sender_class=sender_class, author_kind=author_kind, about=did,
            about_rev=next_rev, policy_kinds=("ruling",), wake_landed=False, tx=tx,
        )
        if fenced:
            withdrawn = self.mail.withdraw(message["id"], by="engine", why="fenced", auto=True, tx=tx)
            return {"decision": row, "message": withdrawn, "about_rev": next_rev, "fenced": True,
                    "effective": current_eff, "supersedes_message": None}
        for ruling_id in rids:
            self._record_fate(ruling_id, body, by_turn=by_turn, authority=authority, actor_ref=actor_ref, ts=ts, tx=tx)
        older = tx.execute(
            "SELECT id, state FROM msg_messages WHERE about = ? AND kind = 'ruling' AND about_rev IS NOT NULL "
            "AND about_rev < ? AND id != ?",
            (did, next_rev, message["id"]),
        ).fetchall()
        for old in older:
            if old["state"] == "pending":
                self.mail.withdraw(old["id"], by=authority, why=f"superseded by {did} rev {next_rev}", auto=True,
                                   tx=tx)
        notice = None
        if any(old["state"] in _OPEN_MSG_STATES for old in older):
            notice = self.mail.send(
                key=f"supersedes:{did}:r{next_rev}", kind="notice", when="now", sender=sender,
                recipient=row["asker"], program=row["program"],
                body=(f"Decision {did}: revision {next_rev} from {authority} supersedes earlier revision(s). "
                      f"Check `oc.sh room decision {did}` and act only on revision {next_rev}."),
                authority=authority, sender_actor=sender_actor, sender_class=sender_class,
                author_kind="system_notice", about=did, about_rev=next_rev,
                policy_kinds=("ruling", "notice"), wake_landed=False, tx=tx,
            )
        existing_refs = json.loads(row["refs_json"] or "[]")
        merged = validate_refs([*existing_refs, *new_refs])
        if row["state"] in ("applied", "closed"):
            tx.execute(
                "UPDATE dk_decisions SET state = 'open', closing = NULL, closed_at = NULL, resume_owed = 0, "
                "resume_owed_at = NULL, resume_paid_at = NULL, refs_json = ?, version = version + 1 WHERE id = ?",
                (merged, did),
            )
        else:
            tx.execute("UPDATE dk_decisions SET state = 'open', refs_json = ?, version = version + 1 WHERE id = ?",
                       (merged, did))
        tx.event("decision.answered", at=ts, program=row["program"], subject=did, module="dk", authority=authority,
                 about_rev=next_rev, message_id=message["id"])
        return {"decision": dict(tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone()),
                "message": message, "about_rev": next_rev, "fenced": False,
                "effective": compute_effective(tx, did), "supersedes_message": notice}

    # ------------------------------------------------------------------ application

    # @beacon[
    #   id=dk@Docket.applied,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Record one effective revision applied: fresh holder and revision checks outside the write lock, standalone session:/role: askers matched to their canonical address, TX 1 before every lock, the card typed wait ended, then the seal lock, card sync, §6.11 four tests and a read-back-verified resume payment in TX 2; a closed/applied restatement writes nothing and heals an interrupted card wait.,
    # ]
    def applied(self, decision_id, *, rev, caller_session=None, now=None) -> dict:
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            raise ValueError(f"revision is a positive integer, not {rev!r}")
        did = _normal(decision_id)
        with self.store.read_snapshot() as snap:
            row = _fetchone(snap, "SELECT * FROM dk_decisions WHERE id = ?", (did,))
            if row is None:
                raise DecisionNotFound(did)
            row = dict(row)
            effective = compute_effective(snap, did)
        from ..meta import calling_session
        caller = caller_session or calling_session()
        eff_rev = effective["about_rev"] if effective else None
        if not caller:
            raise StaleHolderOrRevError("calling session is required", effective_rev=eff_rev, effective=effective)
        tenure_n = None
        if row["program"]:
            hold = self._holds(f"program:{row['program']}", caller)
            if hold.get("ok") is None:
                raise UnknownAuthorityError(hold.get("refusal") or "holder authority unknown")
            if hold.get("ok") is not True:
                raise StaleHolderOrRevError(hold.get("refusal") or "caller does not hold open tenure",
                                            effective_rev=eff_rev, effective=effective)
            tenure_n = hold.get("holder_number")
        else:
            asker = row["asker"] or ""
            if asker.startswith("session:"):
                if caller not in (asker[len("session:"):], asker):
                    raise StaleHolderOrRevError("caller is not the decision's asker", effective_rev=eff_rev,
                                                effective=effective)
            elif asker == "manager" or asker.startswith("role:"):
                hold = self._holds(asker, caller)
                if hold.get("ok") is None:
                    raise UnknownAuthorityError(hold.get("refusal") or "holder authority unknown")
                if hold.get("ok") is not True:
                    raise StaleHolderOrRevError(hold.get("refusal") or "caller does not hold that standing role",
                                                effective_rev=eff_rev, effective=effective)
            elif caller != asker:
                raise StaleHolderOrRevError("caller is not the decision's asker", effective_rev=eff_rev,
                                            effective=effective)
        t = float(self.clock()) if now is None else float(now)
        owes_resume = False
        restatement = False
        closed_restatement = False
        with self.store.write("dk") as tx:
            current = tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone()
            if current is None:
                raise DecisionNotFound(did)
            row = dict(current)
            effective = compute_effective(tx, did)
            eff_rev = effective["about_rev"] if effective else None
            if row["state"] == "withdrawn" or (row["state"] == "closed" and row["closing"] != "applied"):
                raise StaleHolderOrRevError(f"decision {did} is {row['closing'] or row['state']}",
                                            effective_rev=eff_rev, effective=effective)
            if effective is None or int(rev) != int(effective["about_rev"]):
                raise StaleHolderOrRevError(
                    f"revision {rev} is not effective (effective revision: "
                    f"{effective['about_rev'] if effective else 'none'})",
                    effective_rev=eff_rev, effective=effective)
            if row["state"] == "closed" and row["closing"] == "applied" and row["applied_rev"] == rev:
                closed_restatement = True
            elif row["state"] == "applied" and row["applied_rev"] == rev:
                t = float(row["applied_at"])
                owes_resume = bool(row["resume_owed"] and row["resume_paid_at"] is None)
                restatement = True
            else:
                owes_resume = self._first_application(tx, did, row, rev, t, caller, tenure_n)
                tx.event("decision.applied", at=t, program=row["program"], subject=did, module="dk", rev=rev,
                         session=caller, tenure=tenure_n, resume_owed=int(owes_resume))
        program = row["program"]
        if closed_restatement:
            # A restatement writes nothing; it only heals an application interrupted between TX 1 and the card wait.
            if program:
                self._end_card_wait(program, did, float(row["applied_at"]), caller)
            return {"decision": row, "restatement": True, "resume_owed": bool(row["resume_owed"]),
                    "resume_paid": bool(row["resume_paid_at"])}
        if program:
            self._end_card_wait(program, did, t, caller)
        paid = False
        why = None
        if owes_resume and program:
            paid, why = self._pay_resume(program, did, t, caller)
        return {"decision": dict(self.store.read("SELECT * FROM dk_decisions WHERE id = ?", (did,))[0]),
                "restatement": restatement, "resume_owed": owes_resume, "resume_paid": paid, "why": why}

    @staticmethod
    def _decision_wait_ids(conn, did: str, row: Mapping) -> set[str]:
        """Every wait id one decision owns: its own D-N, every ruling id bound to it and every ruling ref it carries."""
        wait_ids = {_normal(did)}
        try:
            refs = json.loads(row.get("refs_json") or "[]")
        except (TypeError, ValueError):
            refs = []
        if isinstance(refs, list):
            for item in refs:
                if (isinstance(item, Mapping) and item.get("kind") == "ruling"
                        and isinstance(item.get("ref"), str) and item["ref"].strip()):
                    wait_ids.add(item["ref"])
        if _has_table(conn, "desk_rulings"):
            for item in _fetchall(conn, "SELECT ruling_id FROM desk_rulings WHERE decision_id = ?", (did,)):
                wait_ids.add(item["ruling_id"])
        return wait_ids

    def _first_application(self, tx: Tx, did: str, row: Mapping, rev: int, t: float, caller: str, tenure_n) -> bool:
        from ..meta import rules
        wait_ids = self._decision_wait_ids(tx, did, row)
        waiting_on_this = False
        other_open_waits = False
        other_open_decisions = False
        if row["program"]:
            card = self._cards().load(row["program"], strict=True)
            card_open_waits = [wait for wait in ((card or {}).get("waits") or [])
                               if isinstance(wait, Mapping) and wait.get("ended") is None]
            waiting_on_this = any(wait.get("decision") in wait_ids for wait in card_open_waits)
            if not waiting_on_this and self.meta is not None:
                view = self.meta.program(row["program"], index_only=True)
                waiting_on_this = bool(wait_ids.intersection(rules.open_waits(getattr(view, "records", None)) or ()))
            other_open_waits = any(wait.get("decision") not in wait_ids for wait in card_open_waits)
            other_open_decisions = bool(tx.execute(
                "SELECT 1 FROM dk_decisions WHERE program = ? AND state = 'open' AND id != ? LIMIT 1",
                (row["program"], did),
            ).fetchone())
        owes_resume = bool(row["program"] and waiting_on_this and not other_open_waits and not other_open_decisions)
        if owes_resume:
            tx.execute(
                "UPDATE dk_decisions SET state = 'applied', applied_rev = ?, applied_at = ?, applied_by = ?, "
                "applied_tenure = ?, resume_owed = 1, resume_owed_at = ?, resume_paid_at = NULL, "
                "version = version + 1 WHERE id = ?",
                (rev, t, caller, tenure_n, t, did),
            )
        else:
            tx.execute(
                "UPDATE dk_decisions SET state = 'closed', closing = 'applied', closed_at = ?, applied_rev = ?, "
                "applied_at = ?, applied_by = ?, applied_tenure = ?, resume_owed = 0, resume_owed_at = NULL, "
                "resume_paid_at = NULL, version = version + 1 WHERE id = ?",
                (t, rev, t, caller, tenure_n, did),
            )
        return owes_resume

    def _end_card_wait(self, program: str, did: str, t: float, caller: str) -> None:
        cards = self._cards()
        card = cards.load(program, strict=True)
        rows = self.store.read("SELECT * FROM dk_decisions WHERE id = ?", (did,))
        wait_ids = self._decision_wait_ids(self.store, did, dict(rows[0]) if rows else {"refs_json": "[]"})
        for wait in ((card or {}).get("waits") or []):
            if not isinstance(wait, Mapping) or wait.get("ended") is not None:
                continue
            decision = wait.get("decision")
            if decision not in wait_ids and wait.get("id") not in wait_ids:
                continue
            if not isinstance(decision, str) or not decision.strip():
                continue
            if not isinstance(wait.get("ref"), str) or not wait["ref"].strip():
                continue
            cards.typed_wait(program, decision=decision, ref=wait["ref"], since=wait.get("since"), by=caller,
                             ended={"at": t, "why": "applied", "ref": program})

    def _pay_resume(self, program: str, did: str, t: float, caller: str) -> tuple[bool, str | None]:
        cards = self._cards()
        R = max(float(self.clock()), t + 1e-3)
        try:
            if self.sync_and_lock is not None:
                result = self.sync_and_lock(program, cards)
                if inspect.isawaitable(result):
                    asyncio.run(result)
            else:
                async def _seal_and_sync():
                    import oc_seal
                    async with oc_seal.program_lock(_core_of(program)):
                        pass
                    async with oc_seal.client() as wf:
                        await cards.sync(wf, program, source="sync")
                asyncio.run(_seal_and_sync())
        except Exception as exc:  # noqa: BLE001 — an unavailable lock or source stamps nothing
            return False, f"{type(exc).__name__}: {exc}"
        try:
            view = self.meta.program(program, fresh=True)
            card = cards.load(program, strict=True)
        except Exception as exc:  # noqa: BLE001 — an unreadable reading never proves a resume
            return False, f"{type(exc).__name__}: {exc}"
        if not self._resume_predicates(view, card, program, did, t):
            return False, "resume predicates not met"
        cards.resume(program, at=R, halted_only=False)
        after = cards.load(program, strict=True)
        if (after is None or after.get("resumed_how") != "accepted" or after.get("resumed_at") is None
                or float(after["resumed_at"]) < t):
            return False, "read-back did not confirm an accepted resume"
        with self.store.write("dk") as tx2:
            changed = tx2.execute(
                "UPDATE dk_decisions SET resume_paid_at = ?, state = 'closed', closing = 'applied', "
                "closed_at = ?, version = version + 1 WHERE id = ? AND state = 'applied' "
                "AND resume_owed = 1 AND resume_paid_at IS NULL",
                (float(after["resumed_at"]), float(self.clock()), did),
            ).rowcount
            if changed:
                tx2.event("decision.resume_paid", at=float(after["resumed_at"]), program=program,
                          subject=did, module="dk")
                tx2.event("decision.closed", at=float(self.clock()), program=program, subject=did,
                          module="dk", closing="applied")
        return changed == 1, None if changed else "no debt row to pay"

    def _resume_predicates(self, view, card, program: str, did: str, t: float) -> bool:
        from ..meta import rules
        pause = getattr(view, "pause", None)
        record_pause = (getattr(view, "records", None) or {}).get("pause")
        if pause is not None and (not isinstance(pause, dict) or "unknown" in pause or pause.get("in_force")):
            return False
        if isinstance(record_pause, dict) and record_pause.get("problem"):
            return False
        if card is None:
            return False
        waits = [item for item in (card.get("waits") or []) if isinstance(item, dict)]
        if any(item.get("ended") is None for item in waits):
            return False
        with self.store.read_snapshot() as snap:
            if snap.read("SELECT 1 FROM dk_decisions WHERE program = ? AND state = 'open' LIMIT 1", (program,)):
                return False
            current = snap.read("SELECT * FROM dk_decisions WHERE id = ?", (did,))
            wait_ids = self._decision_wait_ids(snap, did, dict(current[0])) if current else {_normal(did)}
        if rules.open_waits(getattr(view, "records", None)) is None:
            return False
        items = ((getattr(view, "records", None) or {}).get("waits") or {}).get("items") or []
        converted = {item.get("from") for item in waits if item.get("from")}
        for item in items:
            if not isinstance(item, dict) or item.get("ended") is not None:
                continue
            if item.get("decision") not in wait_ids and item.get("id") not in converted:
                return False
            since = item.get("since")
            if since is not None and float(since) > t:
                return False
        if getattr(view, "kind", None) != "full":
            return False
        result = (card or {}).get("result")
        if not isinstance(result, dict) or result.get("state") != "halted" or result.get("at") is None:
            return False
        return float(result["at"]) <= t

    # ------------------------------------------------------------------ closing

    # @beacon[
    #   id=dk@Docket.close,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Close or withdraw one decision — D-n or a DR-… ruling (a legacy ruling with no decision settles its desk row alone) — in the caller's transaction or ONE ("dk","desk","msg") write: the decision takes its closed/withdrawn shape; every linked Desk ruling still active or confirmed takes ONE CHECK-legal fate (moot/withdrawn → overrule/overruled, wiped → wipe/wiped, applied/delivered/answered → close/answered) under Dan > Manager > Desk rank (the Desk cannot touch manager, dan or legacy_fate; the Manager cannot touch dan), while a program_sealed closing preserves every ruling state and fate; every pending or held Mail row carrying the ruling (its decision id, its desk:ruling key, or a DR-… about) is withdrawn with mirror_desk=False; delivery states pending/claimed/failed/held become superseded; a retry is idempotent — no second fate row, no authority_rev bump, and when the decision already carries the same closing no dk_decisions.version bump and no second decision.closed event; 'engine' is accepted only for an automated program_sealed or card-free closing and is never written into authority_actor/actor_kind, and any other noncanonical actor (a session id included) is UnauthorizedAction; and one decision.closed event is emitted for a real change.,
    # ]
    def close(self, decision_id, *, closing, by, why="", now=None, tx=None, desk=None, auto=False) -> dict:
        raw_id = _normal(decision_id)
        if closing not in CLOSINGS:
            raise ValueError(f"closing {closing!r} is not one of {', '.join(CLOSINGS)}")
        ts = float(self.clock()) if now is None else float(now)
        at_ms = round(ts * 1000)
        active_desk = desk if desk is not None else self.desk

        def _advance(cur_tx: Tx, ruling_id: str) -> None:
            if active_desk is not None:
                active_desk._advance_ruling(cur_tx, ruling_id, at_ms)
            else:
                from ..desk.store import _advance_ruling_tx
                _advance_ruling_tx(cur_tx, ruling_id, at_ms)

        def _rank_allows(actor_kind: str, current: str | None) -> str | None:
            if actor_kind == "dan":
                return None
            if actor_kind == "manager":
                return "the Manager cannot override a Dan ruling" if current == "dan" else None
            if actor_kind == "desk" and current in ("manager", "dan", "legacy_fate"):
                return "the Desk cannot override a Manager, Dan or legacy fate"
            return None

        def _withdraw_bound_mail(cur_tx: Tx, decision: str | None, rids: Sequence[str]) -> None:
            if self.mail is None or "msg" not in cur_tx.modules:
                return
            clauses: list[str] = []
            args: list[str] = []
            if decision is not None:
                clauses.append("(about = ? AND kind = 'ruling')")
                args.append(decision)
            for rid in dict.fromkeys(rids):
                clauses.append("key = ?")
                args.append(f"desk:ruling:{rid}")
                clauses.append("about = ?")
                args.append(rid)
            if not clauses:
                return
            for item in cur_tx.execute(
                    "SELECT id FROM msg_messages WHERE state IN ('pending','held') AND ("
                    + " OR ".join(clauses) + ") ORDER BY id", tuple(args)).fetchall():
                self.mail.withdraw(int(item["id"]), by=by,
                                   why=why or f"decision {decision or raw_id} closed ({closing})",
                                   auto=True, tx=cur_tx, mirror_desk=False)

        def _supersede(cur_tx: Tx, ruling_id: str) -> bool:
            changed = cur_tx.execute(
                "UPDATE desk_rulings SET delivery_state='superseded' WHERE ruling_id=? AND "
                "delivery_state IN ('pending','claimed','failed','held')", (ruling_id,)).rowcount
            if changed:
                _advance(cur_tx, ruling_id)
            return bool(changed)

        def _close(cur_tx: Tx) -> dict:
            from ..msg.vocab import UnauthorizedAction
            ruling_row = None
            if raw_id.startswith("DR-"):
                if not _has_table(cur_tx, "desk_rulings"):
                    raise DecisionNotFound(raw_id)
                ruling_row = cur_tx.execute("SELECT * FROM desk_rulings WHERE ruling_id = ?",
                                            (raw_id,)).fetchone()
                if ruling_row is None:
                    raise DecisionNotFound(raw_id)
                did = ruling_row["decision_id"]
            else:
                did = raw_id
            decision_row = None
            if did is not None:
                if not _has_table(cur_tx, "dk_decisions"):
                    raise DecisionNotFound(did)
                decision_row = cur_tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone()
                if decision_row is None:
                    raise DecisionNotFound(did)
            linked: list = []
            if _has_table(cur_tx, "desk_rulings"):
                if did is not None:
                    linked = cur_tx.execute(
                        "SELECT * FROM desk_rulings WHERE decision_id = ? ORDER BY ruling_id", (did,)).fetchall()
                    if raw_id.startswith("DR-") and not any(row["ruling_id"] == raw_id for row in linked):
                        linked = [ruling_row]
                elif ruling_row is not None:
                    linked = [ruling_row]
            if by == "engine":
                if not auto:
                    raise UnauthorizedAction("an engine closing requires auto=True")
                if closing != "program_sealed" and any(row["state"] in ("active", "confirmed") for row in linked):
                    raise UnauthorizedAction("an engine closing may not settle an active or confirmed ruling")
            elif by not in ("dan", "manager", "desk"):
                raise UnauthorizedAction(f"a close is by dan, manager, desk or an automated engine, not {by!r}")
            decision_changed = False
            if decision_row is not None:
                state = "withdrawn" if closing == "withdrawn" else "closed"
                if decision_row["state"] != state or decision_row["closing"] != closing:
                    cur_tx.execute(
                        "UPDATE dk_decisions SET state = ?, closing = ?, closed_at = ?, version = version + 1 "
                        "WHERE id = ?", (state, closing, ts, did))
                    decision_changed = True
            ruling_changed = False
            for row in linked:
                rid = row["ruling_id"]
                if closing == "program_sealed":
                    if row["outcome"] in ("settled", "going-ahead", "decided", "returned"):
                        ruling_changed = _supersede(cur_tx, rid) or ruling_changed
                    continue
                if row["state"] in ("active", "confirmed"):
                    refusal = _rank_allows(by, row["authority_actor"])
                    if refusal is not None:
                        raise UnauthorizedAction(f"{refusal} ({rid})")
                    command, new_state = {
                        "moot": ("overrule", "overruled"), "withdrawn": ("overrule", "overruled"),
                        "wiped": ("wipe", "wiped"), "applied": ("close", "answered"),
                        "delivered": ("close", "answered"), "answered": ("close", "answered"),
                    }[closing]
                    fate_seq = cur_tx.execute(
                        "SELECT COALESCE(MAX(fate_seq),0)+1 FROM desk_ruling_fates WHERE ruling_id=?",
                        (rid,)).fetchone()[0]
                    cur_tx.execute(
                        "INSERT INTO desk_ruling_fates(ruling_id, fate_seq, command, new_state, actor_kind, "
                        "actor_ref, by_turn, note, at_ms) VALUES (?,?,?,?,?,?,?,?,?)",
                        (rid, fate_seq, command, new_state, by, None, None, f"{closing}: {why}", at_ms))
                    cur_tx.execute(
                        "UPDATE desk_rulings SET state = ?, authority_rev = authority_rev + 1, authority_actor = ?, "
                        "delivery_state = CASE WHEN delivery_state IN ('pending','claimed','failed','held') "
                        "THEN 'superseded' ELSE delivery_state END WHERE ruling_id = ?",
                        (new_state, by, rid))
                    _advance(cur_tx, rid)
                    ruling_changed = True
                else:
                    ruling_changed = _supersede(cur_tx, rid) or ruling_changed
            _withdraw_bound_mail(cur_tx, did, [row["ruling_id"] for row in linked])
            if decision_changed or ruling_changed:
                cur_tx.event("decision.closed", at=ts,
                             program=(decision_row["program"] if decision_row is not None
                                      else (ruling_row["program_ap"] if ruling_row is not None else None)),
                             subject=did or raw_id, module="dk", closing=closing)
            if decision_row is not None:
                return dict(cur_tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone())
            return {"id": raw_id, "decision": None, "ruling_id": raw_id, "state": "closed",
                    "closing": closing, "closed_at": ts}

        if tx is not None:
            return _close(tx)
        with self.store.write(("dk", "desk", "msg")) as cur_tx:
            return _close(cur_tx)

    # @beacon[
    #   id=dk@Docket.close_for_seal,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Close every open or applied decision of a program as program_sealed inside the caller's transaction or ONE of its own — ("dk","desk","msg") when a Mail and desk_rulings exist, ("dk","msg") with a Mail alone, ("dk","desk") when only desk_rulings exist, else "dk" — withdrawing EVERY pending or held ruling Mail row by decision id, desk:ruling key or DR-… about and superseding, in strict 1:1 pairing with that withdrawal (or when msg_messages is absent), only the linked program-bound settled/going-ahead/decided/returned desk_rulings whose delivery_state is pending/claimed/failed/held, once each; open to-dan/to-manager cards and already-returned rows are preserved, and no desk state is flipped when a Mail is absent while msg_messages exists.,
    # ]
    def close_for_seal(self, program, *, by, now=None, tx=None) -> list[str]:
        ts = float(self.clock()) if now is None else float(now)
        has_rulings = _has_table(self.store, "desk_rulings")
        has_msg = _has_table(self.store, "msg_messages")

        def _seal(cur_tx: Tx) -> list[str]:
            withdrawing = self.mail is not None and "msg" in cur_tx.modules
            superseding = has_rulings and "desk" in cur_tx.modules and (withdrawing or not has_msg)

            def _bound_rows(where: str, args: tuple) -> list:
                if not has_rulings:
                    return []
                return cur_tx.execute(
                    "SELECT ruling_id, outcome, delivery_state FROM desk_rulings WHERE " + where
                    + " AND outcome IN ('settled','going-ahead','decided','returned') ORDER BY ruling_id",
                    args).fetchall()

            def _withdraw(did: str | None, rows: Sequence) -> None:
                if not withdrawing:
                    return
                clauses: list[str] = []
                args: list[str] = []
                if did is not None:
                    clauses.append("(about = ? AND kind = 'ruling')")
                    args.append(did)
                for row in rows:
                    clauses.append("key = ?")
                    args.append(f"desk:ruling:{row['ruling_id']}")
                    clauses.append("about = ?")
                    args.append(row["ruling_id"])
                if not clauses:
                    return
                for item in cur_tx.execute(
                        "SELECT id FROM msg_messages WHERE state IN ('pending','held') AND ("
                        + " OR ".join(clauses) + ") ORDER BY id", tuple(args)).fetchall():
                    self.mail.withdraw(int(item["id"]), by=by,
                                       why=f"decision {did or rows[0]['ruling_id']} closed (program_sealed)",
                                       auto=True, tx=cur_tx, mirror_desk=False)

            def _supersede(rows: Sequence) -> None:
                if not superseding:
                    return
                for row in rows:
                    if row["delivery_state"] not in ("pending", "claimed", "failed", "held"):
                        continue
                    changed = cur_tx.execute(
                        "UPDATE desk_rulings SET delivery_state = 'superseded' WHERE ruling_id = ? AND "
                        "delivery_state IN ('pending','claimed','failed','held')",
                        (row["ruling_id"],)).rowcount
                    if changed:
                        from ..desk.store import _advance_ruling_tx
                        _advance_ruling_tx(cur_tx, row["ruling_id"], round(ts * 1000))

            rows = cur_tx.execute(
                "SELECT id, program FROM dk_decisions WHERE program = ? AND state IN ('open', 'applied') "
                "ORDER BY seq", (program,)).fetchall()
            closed: list[str] = []
            for row in rows:
                did = row["id"]
                cur_tx.execute(
                    "UPDATE dk_decisions SET state = 'closed', closing = 'program_sealed', closed_at = ?, "
                    "version = version + 1 WHERE id = ?", (ts, did))
                bound = _bound_rows("decision_id = ?", (did,))
                _withdraw(did, bound)
                _supersede(bound)
                cur_tx.event("decision.closed", at=ts, program=program, subject=did, module="dk",
                             closing="program_sealed")
                closed.append(did)
            legacy = _bound_rows("decision_id IS NULL AND program_ap = ?", (program,))
            _withdraw(None, legacy)
            _supersede(legacy)
            return closed

        if tx is not None:
            return _seal(tx)
        if self.mail is not None and has_rulings:
            scope = self.store.write(("dk", "desk", "msg"))
        elif self.mail is not None:
            scope = self.store.write(("dk", "msg"))
        elif has_rulings and not has_msg:
            scope = self.store.write(("dk", "desk"))
        else:
            scope = self.store.write("dk")
        with scope as cur_tx:
            return _seal(cur_tx)

    # ------------------------------------------------------------------ desk hooks

    # @beacon[
    #   id=dk@Docket.on_desk_ruling,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Prepare a Desk instructing ruling inside Desk's transaction: next revision, desk-rank fence against the standing instruction, the ids of older pending instructions to withdraw and whether one supersedes notice is owed.,
    # ]
    def on_desk_ruling(self, tx: Tx, decision_id, *, ruling_id, outcome, authority_actor="desk", now=None) -> dict:
        did = _normal(decision_id)
        row = tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone()
        if row is None:
            raise DecisionNotFound(did)
        current_eff = compute_effective(tx, did)
        next_rev = _next_about_rev(tx, did)
        fenced = current_eff is not None and AUTHORITY_RANK["desk"] < AUTHORITY_RANK[current_eff["authority"]]
        withdraw_ids: list[int] = []
        emit_supersedes = False
        if not fenced:
            older = tx.execute(
                "SELECT id, state FROM msg_messages WHERE about = ? AND kind = 'ruling' "
                "AND about_rev IS NOT NULL AND about_rev < ?", (did, next_rev)).fetchall()
            withdraw_ids = [int(item["id"]) for item in older if item["state"] == "pending"]
            emit_supersedes = any(item["state"] in _OPEN_MSG_STATES for item in older)
            if row["state"] in ("applied", "closed"):
                tx.execute(
                    "UPDATE dk_decisions SET state = 'open', closing = NULL, closed_at = NULL, resume_owed = 0, "
                    "resume_owed_at = NULL, resume_paid_at = NULL, version = version + 1 WHERE id = ?", (did,))
        return {"about_rev": next_rev, "fenced": fenced, "effective": current_eff,
                "header": format_instruction_header(did, next_rev, "desk", ""),
                "withdraw_ids": withdraw_ids, "emit_supersedes": emit_supersedes}

    # @beacon[
    #   id=dk@Docket.on_desk_card,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Record a Desk card's audience: to-dan sets decider dan, to-manager primary, any other outcome keeps desk.,
    # ]
    def on_desk_card(self, tx: Tx, decision_id, *, outcome, now=None) -> None:
        did = _normal(decision_id)
        decider = "dan" if outcome == "to-dan" else "primary" if outcome == "to-manager" else "desk"
        tx.execute("UPDATE dk_decisions SET decider = ?, version = version + 1 WHERE id = ?", (decider, did))

    # @beacon[
    #   id=dk@Docket.on_desk_fate,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Apply a Desk fate on a decision inside Desk's transaction: a wipe closes an open decision with no standing instruction and no other active card; an overrule withdraws the ruling's pending message and clears application only when it overrules the applied revision and the decision is not program_sealed.,
    # ]
    def on_desk_fate(self, tx: Tx, decision_id, *, ruling_id, command, new_state, actor_kind, now=None) -> dict | None:
        did = _normal(decision_id)
        row = tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone()
        if row is None:
            return None
        row = dict(row)
        ts = float(self.clock()) if now is None else float(now)
        if command == "wipe":
            other_card = tx.execute(
                "SELECT 1 FROM desk_rulings WHERE decision_id = ? AND outcome IN ('to-dan', 'to-manager') "
                "AND state = 'active' LIMIT 1", (did,)).fetchone()
            if compute_effective(tx, did) is None and other_card is None and row["state"] == "open":
                tx.execute("UPDATE dk_decisions SET state = 'closed', closing = 'wiped', closed_at = ?, "
                           "version = version + 1 WHERE id = ?", (ts, did))
                tx.event("decision.closed", at=ts, program=row["program"], subject=did, module="dk",
                         closing="wiped")
        elif command == "overrule":
            if self.mail is not None:
                for item in tx.execute(
                        "SELECT m.id FROM msg_messages m JOIN desk_rulings r ON m.key = 'desk:' || r.delivery_key "
                        "WHERE r.ruling_id = ? AND m.state = 'pending'", (ruling_id,)).fetchall():
                    self.mail.withdraw(int(item["id"]), by=actor_kind or "desk",
                                       why=f"ruling {ruling_id} overruled", auto=True, tx=tx)
            ruling_rev = None
            found = tx.execute(
                "SELECT m.about_rev FROM desk_rulings r LEFT JOIN msg_messages m ON m.key = 'desk:' || r.delivery_key "
                "WHERE r.ruling_id = ?", (ruling_id,)).fetchone()
            if found is not None and found["about_rev"] is not None:
                ruling_rev = int(found["about_rev"])
            clears = (row["applied_rev"] is not None and ruling_rev is not None
                      and int(row["applied_rev"]) == ruling_rev)
            if clears and row["closing"] != "program_sealed":
                tx.execute(
                    "UPDATE dk_decisions SET state = 'open', closing = NULL, closed_at = NULL, applied_rev = NULL, "
                    "applied_at = NULL, applied_by = NULL, applied_tenure = NULL, resume_owed = 0, "
                    "resume_owed_at = NULL, resume_paid_at = NULL, version = version + 1 WHERE id = ?", (did,))
        return dict(tx.execute("SELECT * FROM dk_decisions WHERE id = ?", (did,)).fetchone())

    # ------------------------------------------------------------------ keeper step

    # @beacon[
    #   id=dk@Docket.step,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=One bounded keeper pass with zero Workflowy source reads and zero resume or sync: settle paid, moot and sealed resume debts, send each keyed 30 m reminder and 60 m Manager review once (suppressed while paused), and emit one handover snapshot per new conductor tenure behind dk_handover_watermarks; both scans filter sealed rows before their cap and advance a per-instance cursor so rows 101+ are never starved.,
    # ]
    def step(self, now=None, *, world=None) -> dict:
        from ..meta import rules
        ts = float(self.clock()) if now is None else float(now)
        summary = {"debts_checked": 0, "closed": 0, "reminded": 0, "escalated": 0,
                   "watermarks_seeded": 0, "handovers_sent": 0}
        if self.meta is None:
            return summary
        after = self._debt_after
        clauses = ["resume_owed = 1", "resume_paid_at IS NULL", "state = 'applied'"]
        args: list = []
        if after is not None:
            clauses.append("(resume_owed_at > ? OR (resume_owed_at = ? AND seq > ?))")
            args.extend([after[0], after[0], after[1]])
        rows = self.store.read(
            "SELECT * FROM dk_decisions WHERE " + " AND ".join(clauses)
            + " ORDER BY resume_owed_at, seq LIMIT 101", args)
        debts = rows[:_DEBT_PASS_LIMIT]
        self._debt_after = ((float(debts[-1]["resume_owed_at"]), int(debts[-1]["seq"]))
                            if len(rows) > _DEBT_PASS_LIMIT else None)
        for debt in debts:
            summary["debts_checked"] += 1
            program = debt["program"]
            if not program:
                continue
            view = self.meta.program(program, index_only=True)
            lifecycle = getattr(view, "lifecycle", None) or {}
            if getattr(view, "status", None) == "sealed" or lifecycle.get("sealed"):
                if self._settle_debt(debt, "program_sealed", ts, program=program):
                    summary["closed"] += 1
                continue
            try:
                card = self._cards().load(program, strict=True)
            except Exception:  # noqa: BLE001 — an unreadable card is unknown, never assumed paid
                continue
            if card is None:
                continue
            applied_at = float(debt["applied_at"] or 0)
            resumed_at = card.get("resumed_at")
            if (card.get("resumed_how") == "accepted" and resumed_at is not None
                    and float(resumed_at) >= applied_at):
                if self._settle_debt(debt, "applied", ts, program=program, paid_at=float(resumed_at)):
                    summary["closed"] += 1
                continue
            result = card.get("result") or {}
            if isinstance(result, dict) and result.get("at") is not None and float(result["at"]) > applied_at:
                if self._settle_debt(debt, "moot", ts, program=program):
                    summary["closed"] += 1
                continue
            if not isinstance(result, dict) or result.get("state") != "halted":
                if self._settle_debt(debt, "moot", ts, program=program):
                    summary["closed"] += 1
                continue
            pause = getattr(view, "pause", None)
            record_pause = (getattr(view, "records", None) or {}).get("pause")
            if pause is not None and (not isinstance(pause, dict) or "unknown" in pause or pause.get("in_force")):
                continue
            if isinstance(record_pause, dict) and record_pause.get("problem"):
                continue
            elapsed = ts - float(debt["resume_owed_at"] or debt["applied_at"] or ts)
            if elapsed >= _RESUME_WINDOW_S:
                if self._send_debt_item(debt, "resume-reminder", "reminder", f"program:{program}",
                                        f"Decision {debt['id']} is recorded applied (rev {debt['applied_rev']}) and "
                                        f"{program} still reads halted/unresumed. Run "
                                        f"`oc.sh room decide applied {debt['id']} --rev {debt['applied_rev']}` again, "
                                        f"or record your state.",
                                        ("reminder", "resume"), ts):
                    summary["reminded"] += 1
            if elapsed >= 2 * _RESUME_WINDOW_S:
                if self._send_debt_item(debt, "resume-review", "notice", "manager",
                                        f"Unpaid resume debt on {program} for decision {debt['id']} (applied rev "
                                        f"{debt['applied_rev']}, owed over 60m). Steer the holder, send an explicit "
                                        f"follow-up, or record state (`oc.sh room decisions --owing-resume`).",
                                        ("notice", "resume", "escalation"), ts):
                    summary["escalated"] += 1
        summary["watermarks_seeded"], summary["handovers_sent"] = self._handover_pass(ts)
        return summary

    def _settle_debt(self, debt: Mapping, closing: str, ts: float, *, program: str, paid_at=None) -> bool:
        with self.store.write("dk") as tx:
            if paid_at is not None:
                changed = tx.execute(
                    "UPDATE dk_decisions SET state = 'closed', closing = ?, closed_at = ?, resume_paid_at = ?, "
                    "version = version + 1 WHERE id = ? AND state = 'applied' AND resume_owed = 1 "
                    "AND resume_paid_at IS NULL", (closing, ts, paid_at, debt["id"])).rowcount
            else:
                changed = tx.execute(
                    "UPDATE dk_decisions SET state = 'closed', closing = ?, closed_at = ?, resume_owed = 0, "
                    "version = version + 1 WHERE id = ? AND state = 'applied' AND resume_owed = 1 "
                    "AND resume_paid_at IS NULL", (closing, ts, debt["id"])).rowcount
            if changed:
                if paid_at is not None:
                    tx.event("decision.resume_paid", at=paid_at, program=program, subject=debt["id"], module="dk")
                tx.event("decision.closed", at=ts, program=program, subject=debt["id"], module="dk", closing=closing)
        return bool(changed)

    def _send_debt_item(self, debt: Mapping, prefix: str, kind: str, recipient: str, body: str,
                        policy_kinds: tuple, ts: float) -> bool:
        if self.mail is None:
            return False
        key = f"{prefix}:{debt['id']}"
        existing = self.store.read("SELECT 1 FROM msg_messages WHERE key = ?", (key,))
        if existing:
            return False
        with self.store.write(("dk", "msg")) as tx:
            self.mail.send(key=key, kind=kind, when="now", sender="engine", recipient=recipient,
                           program=debt["program"], body=body, authority="system", sender_actor="engine",
                           sender_class="system", author_kind="system_notice", about=debt["id"],
                           policy_kinds=policy_kinds, wake_landed=False, tx=tx)
        return True

    def _handover_pass(self, ts: float) -> tuple[int, int]:
        seeded = sent = 0
        live: list[tuple[str, int]] = []
        for view in self.meta.programs():
            lifecycle = getattr(view, "lifecycle", None) or {}
            if getattr(view, "status", None) == "sealed" or lifecycle.get("sealed"):
                continue
            conductor = getattr(view, "conductor", None) or {}
            number = conductor.get("number")
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                continue
            live.append((str(view.handle), number))
        live.sort()
        after = self._handover_after_handle
        remaining = [entry for entry in live if after is None or entry[0] > after]
        if not remaining and after is not None:
            remaining = live
        batch = remaining[:_HANDOVER_PASS_LIMIT]
        self._handover_after_handle = batch[-1][0] if len(remaining) > _HANDOVER_PASS_LIMIT else None
        for program, number in batch:
            watermark = self.store.read(
                "SELECT last_conductor_n FROM dk_handover_watermarks WHERE program = ?", (program,))
            if not watermark:
                with self.store.write("dk") as tx:
                    tx.execute(
                        "INSERT INTO dk_handover_watermarks(program, last_conductor_n, checked_at) "
                        "VALUES (?, ?, ?) ON CONFLICT(program) DO UPDATE SET "
                        "last_conductor_n = excluded.last_conductor_n, checked_at = excluded.checked_at",
                        (program, number, ts))
                seeded += 1
                continue
            if number <= int(watermark[0][0]):
                continue
            snapshot = build_handover_snapshot(self.store, program, number, ts)
            if self.mail is not None and snapshot["non_empty"]:
                with self.store.write(("dk", "msg")) as tx:
                    self.mail.send(
                        key=f"handover:program:{program}:{number}", kind="notice", when="now", sender="engine",
                        recipient=f"program:{program}", program=program, body=snapshot["body"],
                        authority="system", sender_actor="engine", sender_class="system",
                        author_kind="system_notice", policy_kinds=("handover", "notice"), wake_landed=False, tx=tx)
                    tx.execute(
                        "INSERT INTO dk_handover_watermarks(program, last_conductor_n, checked_at) "
                        "VALUES (?, ?, ?) ON CONFLICT(program) DO UPDATE SET "
                        "last_conductor_n = excluded.last_conductor_n, checked_at = excluded.checked_at",
                        (program, number, ts))
                sent += 1
            else:
                with self.store.write("dk") as tx:
                    tx.execute(
                        "INSERT INTO dk_handover_watermarks(program, last_conductor_n, checked_at) "
                        "VALUES (?, ?, ?) ON CONFLICT(program) DO UPDATE SET "
                        "last_conductor_n = excluded.last_conductor_n, checked_at = excluded.checked_at",
                        (program, number, ts))
        return seeded, sent

    # ------------------------------------------------------------------ activation backfill

    # @beacon[
    #   id=dk@Docket.backfill_cohort,
    #   slice_labels=opc-decisions,opc-engine,
    #   kind=ast,
    #   comment=Bind the W3 activation cohort idempotently: open a decision for every unbound active to-dan/to-manager card and every card typed wait naming an unbound DR- ruling, attach the ruling, and leave settled history untouched; a dry run is a pure read.,
    # ]
    def backfill_cohort(self, *, dry_run=False, now=None) -> dict:
        ts = float(self.clock()) if now is None else float(now)
        card_rows = []
        if _has_table(self.store, "desk_rulings"):
            card_rows = [dict(row) for row in self.store.read(
                "SELECT r.ruling_id, r.outcome, r.program_ap, i.reply_address FROM desk_rulings r "
                "LEFT JOIN desk_run_items i ON i.run_id = r.run_id AND i.item_ref = r.item_ref "
                "WHERE r.outcome IN ('to-dan', 'to-manager') AND r.state = 'active' AND r.decision_id IS NULL "
                "ORDER BY r.written_at_ms, r.ruling_id")]
        wait_rows = self._unbound_wait_cohort()
        summary = {"dry_run": bool(dry_run), "cards_found": len(card_rows), "cards_created": 0,
                   "waits_found": len(wait_rows), "waits_created": 0, "skipped_already_bound": 0}
        if dry_run:
            return summary
        if self.desk is None:
            raise DocketError("a Desk is required to bind the activation cohort")
        opened: set[str] = set()
        with self.store.write(("dk", "desk")) as tx:
            for item in card_rows:
                ruling_id = item["ruling_id"]
                program = item["program_ap"]
                asker = item["reply_address"] or (f"program:{program}" if program else None)
                if asker is None:
                    summary["skipped_already_bound"] += 1
                    continue
                key = f"backfill:card:{ruling_id}"
                if tx.execute("SELECT 1 FROM dk_decisions WHERE key = ?", (key,)).fetchone():
                    summary["skipped_already_bound"] += 1
                    decision = None
                else:
                    decision = self.open(asker=asker, decider="dan" if item["outcome"] == "to-dan" else "primary",
                                         program=program, key=key, refs=[{"kind": "ruling", "ref": ruling_id}],
                                         now=ts, tx=tx)
                    summary["cards_created"] += 1
                if decision is not None:
                    opened.add(ruling_id)
                self._attach_decision(ruling_id, (decision or self._backfill_bound(tx, key))["id"], tx)
            for wait in wait_rows:
                ruling_id = wait["ruling_id"]
                if ruling_id in opened:
                    continue
                key = f"backfill:wait:{ruling_id}"
                if tx.execute("SELECT 1 FROM dk_decisions WHERE key = ?", (key,)).fetchone():
                    summary["skipped_already_bound"] += 1
                    decision = self._backfill_bound(tx, key)
                else:
                    decision = self.open(asker=wait["asker"], decider=wait["decider"], program=wait["program"],
                                         key=key, refs=[{"kind": "ruling", "ref": ruling_id}], now=ts, tx=tx)
                    summary["waits_created"] += 1
                self._attach_decision(ruling_id, decision["id"], tx)
        return summary

    @staticmethod
    def _backfill_bound(tx: Tx, key: str) -> dict:
        row = tx.execute("SELECT id FROM dk_decisions WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise DocketError(f"backfill key {key} names no decision")
        return {"id": row["id"]}

    def _unbound_wait_cohort(self) -> list[dict]:
        waits: list[dict] = []
        seen: set[str] = set()
        try:
            cards = self._cards().all()
        except Exception:  # noqa: BLE001 — no readable local cards means no wait cohort
            return waits
        for card in cards.values():
            program = card.get("root")
            for item in (card.get("waits") or []):
                if not isinstance(item, Mapping) or item.get("ended") is not None:
                    continue
                ruling_id = item.get("decision") or item.get("id")
                if not isinstance(ruling_id, str) or not ruling_id.startswith("DR-") or ruling_id in seen:
                    continue
                if not _has_table(self.store, "desk_rulings"):
                    continue
                bound = self.store.read("SELECT decision_id, outcome FROM desk_rulings WHERE ruling_id = ?",
                                        (ruling_id,))
                if not bound or bound[0][0] is not None:
                    continue
                seen.add(ruling_id)
                outcome = bound[0][1]
                waits.append({
                    "ruling_id": ruling_id,
                    "program": program,
                    "asker": f"program:{program}" if program else "desk",
                    "decider": "dan" if outcome == "to-dan" else "primary" if outcome == "to-manager" else "desk",
                })
        return waits
