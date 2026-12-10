"""Immutable T3: locked W2-A P3 schemas, envelopes, atomic outbox and Mail state.

No MailWorker, prepared Door, Room mail extension or later piece is imported.
Native delivery is seeded as factual SQLite fixture rows, never simulated by
replacing a Mail operation. Standing tenure and address policy remain real.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from engine.seats import Seats, load
from engine.store import FILE_NAME, Store, StoreError


A = "cc-aaaaaaaa-0000-4000-8000-000000000001"
B = "cc-bbbbbbbb-0000-4000-8000-000000000002"
C = "cc-cccccccc-0000-4000-8000-000000000003"
DAY = 86400.0


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@contextmanager
def _mailbox(tmp_path, *, clock=None, meta=None, desk_valid=None, instruction_valid=None):
    # Required future symbols are imported inside a test call, not at
    # collection time. Missing implementation is a test failure, not a skip.
    from engine.msg import Mail
    clock = clock or Clock()
    with Store.open(tmp_path / "mailbox" / FILE_NAME) as store:
        seats = Seats(store, load())
        launches = []
        Mail.ensure(store)
        mail = Mail(
            store, seats, clock=clock, meta=meta, desk_valid=desk_valid, instruction_valid=instruction_valid,
            spawn=lambda *args, **kwargs: launches.append((args, kwargs)),
        )
        yield mail, store, seats, clock, launches


def _send(mail, key, **changes):
    envelope = dict(
        key=key, kind="steer", sender="manager", recipient="role:allocator",
        body="Retain this exact message", authority="manager", sender_actor="manager",
        sender_class="standing_role", author_kind="agent_steer",
    )
    envelope.update(changes)
    return mail.send(**envelope)


def _messages(store):
    return [dict(row) for row in store.read("SELECT * FROM msg_messages ORDER BY id")]


def _message(store, message_id):
    return dict(store.read("SELECT * FROM msg_messages WHERE id=?", (message_id,))[0])


def _admission(store, message_id, *, session=A, scope="role:primary", tenure=1, consumed="unknown", at=1001.0):
    """Seed exact admitted native truth without requiring P5 to exist."""
    with store.write("msg") as tx:
        tx.execute(
            "UPDATE msg_messages SET state='delivered', delivered_to=?, delivered_scope=?, delivered_tenure=?, "
            "delivered_at=?, settled_at=?, native_message_id=?, consumed_state=?, version=version+1 WHERE id=?",
            (session, scope, tenure, at, at, f"fixture-native-{message_id}", consumed, message_id),
        )


def _steps(mail, count=4):
    # Four pages cover the small fixtures and a wrap; this is derived from the
    # contract's 50-candidate page, not a production deadline or retry limit.
    for _ in range(count):
        mail.step()


def _policy(seats, monkeypatch):
    seats.hand_over("primary", to=A, title="Manager-Session-101", ending="adopted", now=900.0, tell=False)
    seats.hand_over("inbox", to=C, now=910.0, tell=False)
    state = {"inbox": "overdue"}
    real_health = seats.health
    monkeypatch.setattr(
        seats, "health",
        lambda role, **kwargs: SimpleNamespace(state=state["inbox"]) if role == "inbox" else real_health(role, **kwargs),
    )
    return state


def test_mail_send_defaults_validation_and_strand_outbox(tmp_path):
    """All section 9.1 send and Strand boundaries, without a later-piece implementation."""
    from engine.msg import InvalidEnvelope, InvalidRecipient
    from engine.strand import Strand
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        for kind in ("steer", "ruling", "notice", "offer", "ask", "note"):
            row = _send(mail, f"default:{kind}", kind=kind)
            assert row["when"] == ("with_next" if kind == "note" else "now")
            assert row["state"] == "pending" and row["version"] == 1
            assert row["body_sha"] == hashlib.sha256(row["body"].encode()).hexdigest()
        idle = _send(mail, "explicit idle", when="idle", not_before=clock.now + 20)
        assert idle["when"] == "idle" and idle["due_at"] == clock.now + 20
        record = {
            "role": "steer_record", "parent_uuid": "10000000-0000-4000-8000-000000000001",
            "node_uuid": "20000000-0000-4000-8000-000000000002", "node_ap": "[ap:RECORD]",
            "created_at": clock.now,
        }
        recorded = _send(mail, "recorded message", records=[record], intended_session=A, intended_leg="line:7")
        stored_record = dict(store.read("SELECT * FROM msg_records WHERE message_id=?", (recorded["id"],))[0])
        assert all(stored_record[key] == value for key, value in record.items())
        assert recorded["intended_session"] == A and recorded["intended_leg"] == "line:7"
        for recipient in ("aaaaaaaa-0000-4000-8000-000000000001", "session:cc-aaaa", "ses_ab", "session:agy-123"):
            before = _messages(store)
            with pytest.raises(InvalidRecipient):
                _send(mail, f"invalid recipient {recipient}", recipient=recipient)
            assert _messages(store) == before
        for field, value in (
            ("authority", "invented"), ("sender_actor", "invented"), ("sender_class", "invented"),
            ("author_kind", "invented"), ("policy_kinds", ["invented"]), ("kind", "invented"),
            ("when", "invented"), ("resume_grant", "invented"),
        ):
            with pytest.raises(InvalidEnvelope):
                _send(mail, f"invalid {field}", **{field: value})
        for kind in ("ruling", "answer", "notice"):
            with pytest.raises(InvalidEnvelope):
                _send(mail, f"invalid wake {kind}", kind=kind, wake_landed=True)
        with pytest.raises(InvalidEnvelope):
            _send(mail, "invalid follow-up", resume_grant="dan_follow_up", follow_up_ap="[ap:FOLLOW]")
        follow_up = _send(
            mail, "Dan follow-up", authority="dan", author_kind="relayed_dan",
            resume_grant="dan_follow_up", follow_up_ap="[ap:FOLLOW]",
        )
        assert follow_up["resume_grant"] == "dan_follow_up"
        assert launches == [], "Admission to the mailbox is not native delivery"

        Strand.ensure(store)
        strand = Strand(store, mail=mail, clock=clock)
        losses = [
            dict(job="job-one", cause="restart", lost_at=900.0, noted_at=1000.0, status="found"),
            dict(job="job-two", cause="reload", lost_at=901.0, noted_at=1000.0, status="found"),
        ]
        # A failing notice insertion must roll back the corresponding loss row.
        store.schema("msg.p3_fault", [
            "CREATE TRIGGER msg_p3_fail_notice BEFORE INSERT ON msg_messages "
            "WHEN NEW.key='strand:fail' BEGIN SELECT RAISE(ABORT, 'A fixture outbox failure'); END",
        ])
        with pytest.raises((StoreError, sqlite3.DatabaseError)):
            strand.record_losses_and_notify(
                losses, session=A, notice_body="A restart lost two jobs", notice_key="strand:fail"
            )
        assert store.read("SELECT * FROM strand_losses") == []
        assert not store.read("SELECT * FROM msg_messages WHERE key='strand:fail'")
        strand.record_losses_and_notify(losses, session=A, notice_body="A restart lost two jobs", notice_key="strand:ok")
        notice = dict(store.read("SELECT * FROM msg_messages WHERE key='strand:ok'")[0])
        assert (notice["kind"], notice["when"], notice["recipient"], notice["sender_actor"]) == (
            "notice", "now", f"session:{A}", "strand",
        )
        linked = [dict(row) for row in store.read("SELECT * FROM strand_losses ORDER BY job")]
        assert len(linked) == 2 and all(row["message"] == notice["id"] and row["status"] == "pending" for row in linked)
        strand.record_losses_and_notify(losses, session=A, notice_body="A restart lost two jobs", notice_key="strand:ok")
        assert store.read("SELECT COUNT(*) FROM msg_messages WHERE key='strand:ok'")[0][0] == 1


def test_mail_answer_first_settlement_wins_and_15m_overdue_notice(tmp_path):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        question = _send(mail, "question", kind="ask", recipient="role:allocator")
        _admission(store, question["id"], session=A, scope="role:allocator")
        clock.now = 1002.0
        answer_args = dict(
            sender="role:allocator", authority="worker", sender_actor="worker",
            sender_class="worker", author_kind="agent_steer", sender_session=A,
        )
        first = mail.answer(question["id"], body="The first answer", key="answer:first", **answer_args)
        settled = _message(store, question["id"])
        assert settled["answered_by"] == first["id"] and settled["answered_at"] == clock.now
        assert first["kind"] == "answer" and first["reply_to"] == question["id"]
        clock.now += 1
        mail.answer(question["id"], body="A later own-turn answer", key="answer:second", **answer_args)
        again = _message(store, question["id"])
        assert (again["answered_by"], again["answered_at"]) == (settled["answered_by"], settled["answered_at"])

        pending = _send(mail, "overdue manager steer")
        self_loop = _send(mail, "manager recipient", recipient="manager")
        delayed = _send(mail, "not due yet", not_before=clock.now + 2000)
        boundary = clock.now + 900.0
        clock.now = boundary
        mail.step()
        key = f"pending-now-overdue:M-{pending['id']}"
        assert not store.read("SELECT id FROM msg_messages WHERE key=?", (key,))
        clock.now += 0.001
        _steps(mail)
        notices = store.read("SELECT * FROM msg_messages WHERE key=?", (key,))
        assert len(notices) == 1
        assert (notices[0]["kind"], notices[0]["when"], notices[0]["recipient"]) == ("notice", "now", "manager")
        assert not store.read(
            "SELECT id FROM msg_messages WHERE key IN (?,?)",
            (f"pending-now-overdue:M-{self_loop['id']}", f"pending-now-overdue:M-{delayed['id']}"),
        )
        _steps(mail)
        assert store.read("SELECT COUNT(*) FROM msg_messages WHERE key=?", (key,))[0][0] == 1


def test_handover_wrap_scan_resolve_and_notice_rearm_bounce(tmp_path, monkeypatch):
    """Policy B → C → B keeps B's same tenure; an actual new tenure would have a different notice key."""
    from engine.msg import UnauthorizedAction
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        policy = _policy(seats, monkeypatch)
        original = _send(mail, "admitted to predecessor", recipient="manager")
        _admission(store, original["id"])
        admitted = _message(store, original["id"])
        holder_b = seats.hand_over(
            "primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False
        )
        clock.now = 1003.0
        _steps(mail)
        review = dict(store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (original["id"],))[0])
        notice_b = _message(store, review["notice"])
        assert review["state"] == "open" and review["owner_session"] == B
        assert notice_b["about"] == f"handover:M-{original['id']}"
        assert notice_b["key"] == f"inherit:M-{original['id']}:manager:role:primary:{holder_b.number}:{B}"
        assert original["body"] not in notice_b["body"], "A presentation cites the receipt instead of replaying its body"
        with pytest.raises(UnauthorizedAction):
            mail.resolve_handover(
                original["id"], resolution="handled", caller_session=A, caller_role=None,
                evidence="A stale predecessor cannot settle its successor's review",
            )
        policy["inbox"] = "covering"
        _steps(mail)
        bounced = _message(store, notice_b["id"])
        assert bounced["state"] == "withdrawn" and bounced["why"] == "review_owner_changed"
        policy["inbox"] = "overdue"
        _steps(mail)
        rearmed = _message(store, notice_b["id"])
        assert rearmed["state"] == "pending" and rearmed["key"] == notice_b["key"]
        assert rearmed["settled_at"] is None and rearmed["why"] is None
        assert rearmed["version"] > bounced["version"]
        assert store.read("SELECT COUNT(*) FROM engine_events WHERE kind='review_presentation_retry'")[0][0] >= 1
        assert _message(store, original["id"]) == admitted

        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='held', why='restore' WHERE id=?", (notice_b["id"],))
        held = _message(store, notice_b["id"])
        policy["inbox"] = "covering"
        _steps(mail)
        policy["inbox"] = "overdue"
        _steps(mail)
        assert _message(store, notice_b["id"]) == held
        assert _message(store, original["id"]) == admitted

        # A current holder may settle the review without replaying the original.
        mail.resolve_handover(
            original["id"], resolution="handled", caller_session=B, caller_role=None,
            evidence="The current holder handled the retained obligation",
        )
        resolved = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (original["id"],))[0]
        assert resolved["state"] == "resolved" and resolved["resolution"] == "handled"
        assert _message(store, original["id"]) == admitted


def test_mail_schema_indexes_records_and_tombstone_idempotency(tmp_path):
    from engine.strand import Strand
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        Strand.ensure(store)
        tables = {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"msg_messages", "msg_records", "msg_attempts", "msg_handover_obligations", "strand_losses"} <= tables
        indexes = {row["name"]: row["sql"] for row in store.read("SELECT name, sql FROM sqlite_master WHERE type='index'")}
        expected = {
            "msg_messages_due", "msg_messages_program", "msg_messages_recipient",
            "msg_messages_movable_unconsumed", "msg_messages_open_asks", "msg_messages_settled_at",
            "msg_records_node_ap", "msg_attempts_one_sending_per_session",
            "msg_attempts_next_look", "msg_attempts_sending", "msg_handover_open_scope",
            "msg_handover_open_owner", "strand_losses_open",
        }
        assert expected <= set(indexes)
        assert all("json_extract" not in (sql or "").lower() for sql in indexes.values())
        assert "unique" in indexes["msg_attempts_one_sending_per_session"].lower()
        first = _send(mail, "stable key")
        mail.withdraw(first["id"], by="manager", why="The sender withdrew this request")
        settled = _message(store, first["id"])
        assert settled["state"] == "withdrawn"
        repeated = _send(mail, "stable key", body="Do not resurrect this message")
        assert repeated == settled
        clock.now += 91 * DAY
        for _ in range(4):
            mail.prune_step(clock.now)
        tombstone = _send(mail, "stable key", body="Do not reuse a retired key")
        assert tombstone["id"] == first["id"] and tombstone["state"] == "withdrawn"
        assert tombstone.get("body") != "Do not reuse a retired key"


def test_mail_retention_keeps_open_asks_references_and_inactive_holder_presentations(tmp_path, monkeypatch):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        policy = _policy(seats, monkeypatch)
        original = _send(mail, "old unresolved review", recipient="manager")
        _admission(store, original["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        review = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (original["id"],))[0]
        notice = _message(store, review["notice"])
        question = _send(mail, "unanswered ask", kind="ask")
        _admission(store, question["id"], scope="role:allocator")
        parent = _send(mail, "referenced parent")
        _admission(store, parent["id"], consumed="consumed")
        child = _send(mail, "retained child", reply_to=parent["id"])
        ordinary = _send(mail, "old settled body")
        _admission(store, ordinary["id"], consumed="consumed")
        with store.write("msg") as tx:
            tx.execute(
                "UPDATE msg_messages SET state='withdrawn', why='review_owner_changed', settled_at=1001.0 WHERE id=?",
                (notice["id"],),
            )
        policy["inbox"] = "covering"
        _steps(mail)
        clock.now = 1001.0 + 31 * DAY
        for _ in range(4):
            step = mail.prune_step(clock.now)
            assert step.deleted <= 500 and step.examined <= 2000
        assert _message(store, ordinary["id"])["body"] is None
        for message_id in (original["id"], notice["id"], question["id"], parent["id"], child["id"]):
            assert _message(store, message_id)["body"] is not None


def test_handover_scan_reaches_candidates_after_the_first_fifty_and_wraps(tmp_path, monkeypatch):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        rows = [_send(mail, f"scan candidate {number}", recipient="manager") for number in range(57)]
        for row in rows:
            _admission(store, row["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail, count=4)
        assert store.read("SELECT COUNT(*) FROM msg_handover_obligations WHERE state='open'")[0][0] == 57
        _steps(mail, count=4)
        assert store.read("SELECT COUNT(*) FROM msg_handover_obligations")[0][0] == 57
        assert store.read("SELECT COUNT(*) FROM msg_messages WHERE about LIKE 'handover:M-%'")[0][0] == 57


@pytest.mark.parametrize("state,marked,resolved_as,rearm", [
    ("sending", False, None, True),
    ("refused", True, None, True),
    ("resolved", True, "not_admitted", True),
    ("uncertain", True, None, False),
    ("admitted", True, None, False),
], ids=["unmarked sending", "definite refusal", "resolved absent", "uncertain write", "admitted write"])
def test_notice_rearm_requires_positive_unadmitted_attempt_evidence(tmp_path, monkeypatch, state, marked, resolved_as, rearm):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        original = _send(mail, "notice evidence source", recipient="manager")
        _admission(store, original["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        obligation = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (original["id"],))[0]
        notice_id = obligation["notice"]
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        with store.write("msg") as tx:
            tx.execute(
                "UPDATE msg_messages SET state='withdrawn', why='review_owner_changed', settled_at=? WHERE id=?",
                (clock.now, notice_id),
            )
            tx.execute(
                "INSERT INTO msg_attempts(message,n,state,requested_by,worker_boot_id,worker_pid,worker_start_ticks,"
                "worker_unit,taken_at,session,adapter,native_message_id,body_sha,write_started_at,resolved_as) "
                "VALUES (?,1,?,'fixture',?,?,?,'fixture-mail-worker',?,?, 'claude','fixture-notice',?,?,?)",
                (notice_id, state, boot, os.getpid(), ticks, clock.now, B, "a" * 64,
                 clock.now if marked else None, resolved_as),
            )
        before = _message(store, notice_id)
        _steps(mail)
        after = _message(store, notice_id)
        if rearm:
            assert after["state"] == "pending" and after["key"] == before["key"]
            if state == "sending":
                assert store.read("SELECT state FROM msg_attempts WHERE message=?", (notice_id,))[0][0] == "abandoned"
        else:
            assert after == before


def test_mail_resolution_authority_and_settlement_mirror_are_atomic(tmp_path):
    from engine.msg import UnauthorizedAction
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        row = _send(mail, "held resolution")
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='held', why='restore' WHERE id=?", (row["id"],))
        before = _message(store, row["id"])
        with pytest.raises(UnauthorizedAction):
            mail.resolve(row["id"], as_state="send", by="role:allocator", why="An unrelated actor")
        assert _message(store, row["id"]) == before
        mail.resolve(row["id"], as_state="send", by="manager", why="The authorized sender released the hold")
        assert _message(store, row["id"])["state"] == "pending"
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='delivering' WHERE id=?", (row["id"],))
        before = _message(store, row["id"])

        def fail_mirror(tx, message, attempt):
            raise StoreError("A fixture mirror failure")

        with pytest.raises(StoreError, match="A fixture mirror failure"):
            mail.settle(
                row["id"], attempt_id=None, state="delivered", delivered_to=A,
                delivered_scope="role:allocator", delivered_tenure=1, native_message_id="fixture-native",
                consumed_state="unknown", mirror_fn=fail_mirror,
            )
        assert _message(store, row["id"]) == before


class SessionFacts:
    """The existing read-only Meta session seam supplies typed lifecycle facts, never native I/O."""
    def __init__(self, predecessor="closed"):
        self.predecessor = predecessor

    def session(self, session_id, **kwargs):
        from engine.meta.views import Reading, SessionView
        state = self.predecessor if session_id == A else "open"
        return SessionView(
            id=session_id, backend="claude", place="standing", role="primary", program=None,
            conductor=None, started_by=None, socket=None, line=None, leg=None,
            state=Reading("done"), started=900.0, launcher=None, holds=None,
            lifecycle_state=state, phase="done", state_at=1000.0,
            state_source={"source": "A private typed fixture"},
            coverage={"claude": {"state": "ok"}},
        )


@pytest.mark.parametrize("consumed,predecessor,carry", [
    ("not_consumed", "closed", True),
    ("not_consumed", "ended", True),
    ("not_consumed", "open", False),
    ("not_consumed", "unknown", False),
    ("unknown", "closed", False),
    ("consumed", "closed", False),
], ids=["closed and unconsumed", "ended and unconsumed", "still open", "unknown predecessor",
        "uncertain consumption", "positive consumption"])
def test_handover_carry_requires_definite_nonconsumption_and_a_non_open_predecessor(
    tmp_path, monkeypatch, consumed, predecessor, carry
):
    facts = SessionFacts(predecessor)
    with _mailbox(tmp_path, meta=facts) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        source = _send(mail, "carry source", recipient="manager", kind="ask")
        _admission(store, source["id"], consumed=consumed)
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        admitted = _message(store, source["id"])
        _steps(mail)
        copies = store.read("SELECT * FROM msg_messages WHERE key=?", (f"carry:M-{source['id']}",))
        if carry:
            assert len(copies) == 1
            assert copies[0]["repeats"] == source["id"] and copies[0]["kind"] == "ask"
            assert copies[0]["authority"] == source["authority"] and copies[0]["sender"] == source["sender"]
            review = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0]
            assert review["state"] == "resolved" and review["resolution"] == "carried"
        else:
            assert copies == []
        assert _message(store, source["id"]) == admitted


def test_actor_file_authority_order_and_typed_mailbox_schema(tmp_path):
    import tomllib
    config = Path(__file__).resolve().parent.parent / "config" / "actors.toml"
    assert config.is_file(), "P3 must create the one actor vocabulary file"
    vocabulary = tomllib.loads(config.read_text())
    assert vocabulary["authorities"]["order"] == ["dan", "manager", "desk", "conductor", "worker", "system"]
    assert {"actors", "sender_classes", "author_kinds", "policy_kinds"} <= set(vocabulary)
    from engine.strand import Strand
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        Strand.ensure(store)
        columns = {
            "msg_messages": (
                "id key kind sender sender_session stamp authority sender_actor sender_class author_kind policy_kinds "
                "delegation_ap resume_grant follow_up_ap disposition recipient program when not_before body body_sha "
                "reply_to repeats about about_rev wake_landed no_redirect intended_session intended_leg state version "
                "created_at due_at delivered_at settled_at delivered_to delivered_scope delivered_tenure native_message_id "
                "consumed_state consumed_at answered_by answered_at waiting_for why legacy delivered_via"
            ),
            "msg_records": "message_id role parent_uuid node_uuid node_ap created_at updated_at frozen_at",
            "msg_attempts": (
                "id message n state requested_by worker_boot_id worker_pid worker_start_ticks worker_unit taken_at session "
                "target_leg tenure adapter resumed native_message_id body_sha composed_body carried_note_ids "
                "write_started_at next_look_at admitted_at consumed_at unknown_since refusal evidence resolved_as "
                "resolved_by resolved_why version"
            ),
            "msg_handover_obligations": (
                "message scope owner_scope owner_tenure owner_session notice state opened_at resolved_at "
                "resolved_by resolution evidence version"
            ),
            "strand_losses": "job session cause lost_at noted_at status message",
        }
        for table, expected in columns.items():
            actual = {row["name"] for row in store.read(f"PRAGMA table_info({table})")}
            assert set(expected.split()) <= actual
        row = _send(mail, "schema checks")
        for column, invalid in (
            ("state", "invented"), ("when", "invented"), ("kind", "invented"),
            ("authority", "invented"), ("consumed_state", "invented"), ("waiting_for", "invented"),
            ("resume_grant", "invented"), ("disposition", "invented"), ("policy_kinds", "not JSON"),
            ("program", "not an Anchor Point"), ("delegation_ap", "not an Anchor Point"),
            ("follow_up_ap", "not an Anchor Point"), ("wake_landed", 2), ("no_redirect", 2), ("legacy", 2),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("msg") as tx:
                    tx.execute(f'UPDATE msg_messages SET "{column}"=? WHERE id=?', (invalid, row["id"]))
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("msg") as tx:
                tx.execute("UPDATE msg_messages SET resume_grant='dan_follow_up' WHERE id=?", (row["id"],))


def test_positive_consumption_resolves_an_existing_review_without_carry_or_replay(tmp_path, monkeypatch):
    with _mailbox(tmp_path, meta=SessionFacts("closed")) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        source = _send(mail, "later consumption", recipient="manager")
        _admission(store, source["id"], consumed="unknown")
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        before = store.read("SELECT COUNT(*) FROM msg_messages")[0][0]
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET consumed_state='consumed', consumed_at=? WHERE id=?",
                       (clock.now, source["id"]))
        _steps(mail)
        review = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0]
        assert review["state"] == "resolved" and review["resolution"] == "consumed"
        assert not store.read("SELECT id FROM msg_messages WHERE key=?", (f"carry:M-{source['id']}",))
        assert store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == before


@pytest.mark.parametrize("domain,about", [
    ("desk_valid", "DR-20261209-137"),
    ("instruction_valid", "D-17"),
], ids=["Desk validity", "instruction validity"])
def test_source_validity_hook_error_is_not_permission_to_carry(tmp_path, monkeypatch, domain, about):
    """The exception path does not assume an undocumented callback return representation."""
    calls = []

    def unavailable(*args, **kwargs):
        calls.append((args, kwargs))
        raise StoreError("The fixture source validity cannot be established")

    with _mailbox(tmp_path, meta=SessionFacts("closed"), **{domain: unavailable}) as (
        mail, store, seats, clock, launches
    ):
        _policy(seats, monkeypatch)
        source = _send(mail, "fenced carry", recipient="manager", about=about, about_rev=1)
        _admission(store, source["id"], consumed="not_consumed")
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        admitted = _message(store, source["id"])
        _steps(mail)
        assert calls, "Carry must check its attached domain validity before creating another delivery"
        assert not store.read("SELECT id FROM msg_messages WHERE key=?", (f"carry:M-{source['id']}",))
        assert _message(store, source["id"]) == admitted


@pytest.mark.parametrize("marked", [False, True], ids=["dead before write mark", "dead after write mark"])
def test_mail_step_classifies_dead_custody_without_importing_a_worker(tmp_path, marked):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        source = _send(mail, "dead custody")
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='delivering', version=version+1 WHERE id=?", (source["id"],))
            tx.execute(
                "INSERT INTO msg_attempts(message,n,state,requested_by,worker_boot_id,worker_pid,worker_start_ticks,"
                "worker_unit,taken_at,session,adapter,native_message_id,body_sha,write_started_at) "
                "VALUES (?,1,'sending','fixture','a different boot',99999999,1,'oc-mail-claude',"
                "999.0,?,'claude','retained-native-id',?,?)",
                (source["id"], A, source["body_sha"], 999.5 if marked else None),
            )
        mail.step()
        attempt = dict(store.read("SELECT * FROM msg_attempts WHERE message=?", (source["id"],))[0])
        message = _message(store, source["id"])
        assert (attempt["state"], message["state"]) == (
            ("uncertain", "uncertain") if marked else ("abandoned", "pending")
        )
        assert attempt["native_message_id"] == "retained-native-id"
        if marked:
            assert attempt["next_look_at"] == clock.now and attempt["unknown_since"] == clock.now


@pytest.mark.parametrize("domain,about", [
    ("desk_valid", "DR-20261209-137"), ("instruction_valid", "D-17"),
], ids=["Desk predicate", "instruction predicate"])
@pytest.mark.parametrize("valid", [True, False], ids=["valid source", "superseded source"])
def test_carry_uses_the_pinned_boolean_message_row_predicate(tmp_path, monkeypatch, domain, about, valid):
    """The program's interface answer [ap:FVGQDE] pins predicate(message_row) -> bool."""
    observed = []

    def predicate(message_row):
        assert {
            "id", "key", "about", "about_rev", "kind", "recipient", "program", "state", "version",
        } <= set(message_row)
        observed.append(dict(message_row))
        return valid

    with _mailbox(tmp_path, meta=SessionFacts("closed"), **{domain: predicate}) as (
        mail, store, seats, clock, launches
    ):
        _policy(seats, monkeypatch)
        source = _send(mail, "checked carry", recipient="manager", about=about, about_rev=3)
        _admission(store, source["id"], consumed="not_consumed")
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        admitted = _message(store, source["id"])
        _steps(mail)
        assert any(row["id"] == source["id"] and row["about_rev"] == 3 for row in observed)
        copies = store.read("SELECT * FROM msg_messages WHERE key=?", (f"carry:M-{source['id']}",))
        assert len(copies) == int(valid)
        assert _message(store, source["id"]) == admitted


def test_manager_handover_resolution_requires_in_transaction_proof_of_unheld(tmp_path, monkeypatch):
    from engine.msg import UnauthorizedAction
    from engine.seats import address, tenures
    import sys
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        source = _send(mail, "Manager resolution", recipient="manager")
        _admission(store, source["id"])
        seats.hand_over("primary", to=B, title="Manager-Session-102", ending="adopted", now=1002.0, tell=False)
        clock.now = 1003.0
        _steps(mail)
        before = dict(store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0])
        with pytest.raises(UnauthorizedAction):
            mail.resolve_handover(
                source["id"], resolution="moot", caller_session=None, caller_role="manager",
                evidence="A Manager cannot replace an existing qualified holder",
            )

        real_resolve = address.resolve
        force_unknown = [True]
        reads = []

        def observed_resolve(*args, **kwargs):
            assert store.db.in_transaction, "The holder must be re-resolved inside BEGIN IMMEDIATE"
            reads.append((args, kwargs))
            if force_unknown[0]:
                return address.Resolved(
                    "manager", "role", canonical="manager", status=address.ResolveStatus.UNKNOWN,
                    reason="The private fixture has unknown holder coverage",
                )
            return real_resolve(*args, **kwargs)

        with monkeypatch.context() as patcher:
            patcher.setattr(address, "resolve", observed_resolve)
            # Observe the same public function even when Mail imported it by
            # alias. No Mail operation or holder policy is replaced.
            for name, module in tuple(sys.modules.items()):
                if name == "engine.msg" or name.startswith("engine.msg."):
                    for alias, value in tuple(vars(module).items()):
                        if value is real_resolve:
                            patcher.setattr(module, alias, observed_resolve)
            with pytest.raises(UnauthorizedAction):
                mail.resolve_handover(
                    source["id"], resolution="moot", caller_session=None, caller_role="manager",
                    evidence="Unknown coverage is not positive proof of an unheld address",
                )
            assert reads
            assert dict(store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0]) == before
            force_unknown[0] = False
            tenures.stand_down(store, seats.roles, "primary", now=1004.0)
            for role in (None, "primary", "worker"):
                with pytest.raises(UnauthorizedAction):
                    mail.resolve_handover(
                        source["id"], resolution="moot", caller_session=A, caller_role=role,
                        evidence="An unheld address does not grant authority to another caller role",
                    )
            mail.resolve_handover(
                source["id"], resolution="moot", caller_session=None, caller_role="manager",
                evidence="The transaction positively proved that the address has no current holder",
            )
        review = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0]
        assert review["state"] == "resolved" and review["resolution"] == "moot"
