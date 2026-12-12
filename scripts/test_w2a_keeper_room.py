"""Immutable T7: real Keeper wiring, read-only mail questions and the Room CLI.

All stores are private ext4 stores. Source facts use existing typed Meta views;
Mail, Room, the Keeper pass and CLI dispatch are not replaced.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path

import pytest

from engine.door import Door
from engine.meta.views import Reading, SessionView
from engine.room import Room
from engine.seats import Seats, load
from engine.store import FILE_NAME, Store
from test_w2a_worker_crash import Facts, PROGRAM, CONDUCTOR


ADMIN = "cc-aaaaaaaa-2222-4333-8444-555555555555"
ENVELOPE = {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}


class RoomFacts(Facts):
    def session(self, session_id, **kwargs):
        return SessionView(
            id=session_id, backend="claude", place="MANAGER" if session_id == ADMIN else "CONDUCTOR",
            role="primary" if session_id == ADMIN else "conductor",
            program=None if session_id == ADMIN else PROGRAM, conductor=None,
            started_by=None, socket=None, line=None, leg=None, state=Reading("done"), started=900.0,
            launcher=None, holds=None, lifetime_class="manager" if session_id == ADMIN else "conductor",
            lifecycle_state="open", phase="done", state_at=1000.0,
            state_source={"source": "A private typed fixture"}, coverage=self._coverage(),
        )


@contextmanager
def _room(tmp_path, *, now=2001.0):
    from engine.msg import Mail
    with Store.open(tmp_path / "room-mail" / FILE_NAME) as store:
        seats = Seats(store, load())
        seats.hand_over(
            "primary", to=ADMIN, title="Manager-Session-101", ending="adopted", now=900.0, tell=False
        )
        facts = RoomFacts(store=store)
        Mail.ensure(store)
        mail = Mail(
            store, seats, meta=facts, clock=lambda: 1000.0, spawn=lambda *args, **kwargs: None,
        )
        room = Room.over(store, meta=facts, seats=seats, clock=lambda: now)
        yield room, mail, store, seats, facts


def _send(mail, key, **changes):
    values = dict(
        key=key, kind="steer", sender="manager", recipient=f"program:{PROGRAM}",
        program=PROGRAM, body=f"The full private body for {key}", authority="manager", sender_actor="manager",
        sender_class="standing_role", author_kind="agent_steer",
    )
    values.update(changes)
    return mail.send(**values)


def _envelope(answer):
    assert ENVELOPE <= set(answer)
    assert isinstance(answer["as_of"], float) and isinstance(answer["coverage"], dict)
    assert isinstance(answer["has_more"], bool)


def test_keeper_mail_step_zero_native_io_and_room_mail_cli(tmp_path, monkeypatch, capsys):
    """Section 9.1's named P7 boundary, including native-free pass execution and an actual CLI read."""
    from engine.msg import Mail
    from engine.keeper import Keeper
    from test_engine_keeper import keeper
    import oc_backend
    import oc_client
    import oc_room

    with _room(tmp_path) as (room, mail, store, seats, facts):
        _send(mail, "keeper pending")
        inside_mail, observed, native_io, launches, supplied_meta = [False], [], [], [], []
        real_init, real_step = Mail.__init__, Mail.step
        real_raw, real_connect = oc_client.oc_raw, oc_backend.connect

        def initialize(instance, *args, **kwargs):
            supplied_meta.append(kwargs.get("meta"))
            kwargs["meta"] = facts
            kwargs["spawn"] = lambda *args, **kwargs: launches.append((args, kwargs))
            return real_init(instance, *args, **kwargs)

        def step(instance, now=None, *, world=None):
            inside_mail[0] = True
            observed.append(now)
            try:
                return real_step(instance, now, world=world)
            finally:
                inside_mail[0] = False

        def raw(*args, **kwargs):
            if inside_mail[0]:
                native_io.append(("OpenCode", args))
                raise AssertionError("Mail.step must not call OpenCode")
            return real_raw(*args, **kwargs)

        def connect(*args, **kwargs):
            if inside_mail[0]:
                native_io.append(("native host", args))
                raise AssertionError("Mail.step must not contact a native host")
            return real_connect(*args, **kwargs)

        monkeypatch.setattr(Mail, "__init__", initialize)
        monkeypatch.setattr(Mail, "step", step)
        monkeypatch.setattr(oc_client, "oc_raw", raw)
        monkeypatch.setattr(oc_backend, "connect", connect)
        k = keeper(seats)
        assert isinstance(k.mail, Mail), "P7 must install the Mail consumer on the real Keeper"
        assert supplied_meta == [k.meta]
        report = k.run_pass(2001.0)
        assert observed == [2001.0] and native_io == []
        assert launches, "A due, resolved row must launch its runtime worker through the detached spawn seam"
        assert "mail" in report["steps"] and not report["errors"].get("mail")
        assert any(slot.name == "mail:retention" for slot in k._build_housekeeping_slots())

        def open_room(cls, path=None):
            reader = Store.reader(store.path)
            return Room.over(reader, meta=facts, clock=lambda: 2001.0)

        monkeypatch.setattr(oc_room.Room, "open", classmethod(open_room))
        assert oc_room.main(["mail", "pending", "--json"]) == 0
        answer = json.loads(capsys.readouterr().out)
        _envelope(answer)
        assert answer["items"]


def test_room_mail_queries_are_narrow_paged_and_read_only(tmp_path):
    assert hasattr(Room, "mail_pending"), "P7 must expose the read-only mailbox queries"
    with _room(tmp_path) as (room, mail, store, seats, facts):
        rows = [_send(mail, f"page item {number}") for number in range(25)]
        record = {
            "role": "qa", "parent_uuid": "10000000-0000-4000-8000-000000000001",
            "node_uuid": "20000000-0000-4000-8000-000000000002", "node_ap": "[ap:P7RECD]",
            "created_at": 1000.0,
        }
        recorded = _send(mail, "record-linked question", kind="ask", records=[record])
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='delivered', delivered_to=? WHERE id=?",
                       (CONDUCTOR, recorded["id"]))
        before = store.read("PRAGMA data_version")[0][0]
        total_changes = store.db.total_changes
        with Store.reader(store.path) as reader:
            view = Room.over(reader, meta=facts, clock=lambda: 2001.0)
            first = view.mail_pending(program=PROGRAM)
            _envelope(first)
            assert len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
            second = view.mail_pending(program=PROGRAM, cursor=first["next_cursor"])
            assert len(second["items"]) == 5 and not second["has_more"]
            all_items = first["items"] + second["items"]
            assert len({json.dumps(item, sort_keys=True) for item in all_items}) == 25
            assert all(item["overdue"] is True and item["age_s"] > 900.0 for item in all_items)
            assert rows[0]["body"] not in json.dumps(view.mail_get(rows[0]["id"]))
            assert rows[0]["body"] in json.dumps(view.mail_get(f"M-{rows[0]['id']}", body=True))
            by_record = view.mail_by_record("[ap:P7RECD]")
            assert len(by_record["items"]) == 1
            assert view.mail_asks(open_only=True, program=PROGRAM)["items"]
            assert view.mail_inherited(open_only=True, program=PROGRAM)["items"] == []
            program = view.program(PROGRAM, index_only=True)
            assert "messages_waiting" in program["data"] and "inherited_reviews" in program["data"]
            assert reader.db.total_changes == 0
        assert store.db.total_changes == total_changes
        assert store.read("PRAGMA data_version")[0][0] == before


@pytest.mark.parametrize("marker_case,expected", [
    ("valid", "restore_pending"), ("json", "restore_marker_corrupt"), ("unreadable", "restore_marker_corrupt"),
])
def test_room_restore_marker_coverage_never_consumes_or_quarantines_a_marker(tmp_path, marker_case, expected):
    from test_w2a_store_restore import _marker
    assert hasattr(Room, "mail_pending")
    with _room(tmp_path) as (room, mail, store, seats, facts):
        _send(mail, "pending during restore")
        with _marker(store.path, marker_case) as marker:
            before = marker.fingerprint()
            version = store.read("PRAGMA data_version")[0][0]
            with Store.reader(store.path) as reader:
                view = Room.over(reader, meta=facts)
                answer = view.mail_pending()
                _envelope(answer)
                assert answer["coverage"]["store"] == expected
                assert answer["stale"] or answer["error"], "Restore-pending coverage cannot be presented as current"
                assert reader.db.total_changes == 0
            assert marker.fingerprint() == before
            assert not list(store.path.parent.glob("restore-marker.json.corrupt-*"))
            assert store.read("PRAGMA data_version")[0][0] == version


@pytest.mark.parametrize("argv", [
    ["mail", "pending"], ["mail", "asks", "--open"], ["mail", "inherited", "--open"],
    ["mail", "--record-ap", "[ap:P7RECD]"],
], ids=["pending", "open asks", "inherited reviews", "record lookup"])
def test_room_cli_mail_read_verbs_use_the_real_facade(tmp_path, monkeypatch, capsys, argv):
    import oc_room
    assert hasattr(Room, "mail_pending")
    with _room(tmp_path) as (room, mail, store, seats, facts):
        _send(mail, "CLI read")
        monkeypatch.setattr(
            oc_room.Room, "open",
            classmethod(lambda cls, path=None: Room.over(Store.reader(store.path), meta=facts, clock=lambda: 2001.0)),
        )
        assert oc_room.main([*argv, "--json"]) == 0
        _envelope(json.loads(capsys.readouterr().out))


def test_room_cli_write_verbs_and_typed_exit_codes(tmp_path, monkeypatch, capsys):
    import oc_room
    assert hasattr(Room, "mail_pending")
    with _room(tmp_path) as (room, mail, store, seats, facts):
        monkeypatch.setenv("OC_ENGINE_DIR", str(store.path.parent))
        monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", ADMIN)
        monkeypatch.setattr(
            oc_room.Room, "open",
            classmethod(lambda cls, path=None: Room.over(Store.reader(store.path), meta=facts, clock=lambda: 2001.0)),
        )
        body = tmp_path / "body.txt"
        body.write_text("The CLI message body", encoding="utf-8")
        why = tmp_path / "why.txt"
        why.write_text("The Manager requested this transition", encoding="utf-8")
        common = [
            "--kind", "steer", "--file", str(body), "--authority", "manager", "--actor", "manager",
            "--sender-class", "standing_role", "--author-kind", "agent_steer",
        ]
        assert oc_room.main(["send", "--to", "11111111-2222-4333-8444-555555555555", *common]) == 2
        capsys.readouterr()
        assert oc_room.main(["send", "--to", f"program:{PROGRAM}", "--key", "cli:sent", *common]) == 0
        capsys.readouterr()
        message = store.read("SELECT * FROM msg_messages WHERE key='cli:sent'")[0]
        assert message["body"] == body.read_text()
        identifier = f"M-{message['id']}"
        assert oc_room.main(["mail", identifier, "--body", "--json"]) == 0
        assert body.read_text() in capsys.readouterr().out
        assert oc_room.main(["withdraw", identifier, "--why-file", str(why)]) == 0
        capsys.readouterr()
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (message["id"],))[0][0] == "withdrawn"
        question = _send(mail, "CLI question", kind="ask")
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='delivered', delivered_to=? WHERE id=?", (ADMIN, question["id"]))
        assert oc_room.main(["answer", f"M-{question['id']}", "--file", str(body)]) == 0
        capsys.readouterr()
        assert store.read("SELECT answered_by FROM msg_messages WHERE id=?", (question["id"],))[0][0] is not None
        held = _send(mail, "CLI held")
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='held', why='restore' WHERE id=?", (held["id"],))
        assert oc_room.main(["resolve", f"M-{held['id']}", "--as", "send", "--why-file", str(why)]) == 0
        capsys.readouterr()
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (held["id"],))[0][0] == "pending"
        with store.write("msg") as tx:
            tx.execute(
                "INSERT INTO msg_handover_obligations(message,scope,owner_scope,owner_tenure,owner_session,state,opened_at) "
                "VALUES (?, ?, ?, 1, ?, 'open', 1000.0)",
                (question["id"], f"program:{PROGRAM}", f"program:{PROGRAM}", CONDUCTOR),
            )
        assert oc_room.main([
            "mail", "resolve-handover", f"M-{question['id']}", "--as", "moot", "--evidence-file", str(why),
        ]) == 5


def test_keeper_preserves_legacy_door_intent_settlement_until_w2c(tmp_path):
    import time
    from test_engine_keeper import keeper
    from test_engine_door import FakeBackend
    with Store.open(tmp_path / "legacy-keeper" / FILE_NAME) as store:
        endpoint = FakeBackend("claude")
        door = Door(store, {"claude": endpoint})
        seats = Seats(store, load(), door=door)
        k = keeper(seats, gone=lambda session: True)
        with store.once("legacy:pending") as act:
            act.intend({
                "session": ADMIN, "backend": "claude", "message_id": "11111111-2222-4333-8444-555555555555",
                "message": "An exact legacy input", "base": "An exact legacy input", "when": "now",
            }, owner_module="msg", intent_kind="send", target_key="legacy:pending")
        said = k._settle(time.time() + 61.0)
        assert any("legacy:pending: released" in line for line in said)
        assert store.intents_pending() == []
        assert door.receipt("legacy:pending") is None
