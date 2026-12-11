"""Immutable W2-B P5/P7 acceptance: all seven MasterSpec W2-B (e) inbox witnesses.

1. B0843/B0844 busy delivery is not an unanswered Manager reply.
2. The open legacy cohort migrates answers, not its old failure count.
3. Landed program workers redirect or wait for the current program holder.
4. A standalone return mirrors atomically and retains the original answer.
5. Only unanswered replies count; stalled bodies survive the real prune.
6. Remaining Seats message producers go through injected Mail.
7. A2/A3/A4 and the exact joined outbox guard remain enforced.
"""
from __future__ import annotations

import ast
import hashlib
import inspect
import json
from pathlib import Path
import re

import pytest

from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.seats import Seats, batch, queue
from engine.store import Store, StoreError
from test_w2b_mail_gate_lock_order import (
    CONDUCTOR, MANAGER, PROGRAM, SCRIPTS, SOCKET, T0, WORKER,
    calls_in, function_tree, invoke, live, mailbox, require_feature, row, tables,
)


ANSWER = "Use the durable answer already supplied by the Manager."
# W2-B's seven pairs plus the locked W3-A and W4-B additions at the Stage 1 join.
OUTBOX = frozenset({
    ("strand", "msg"), ("desk", "msg"), ("msg", "desk"), ("seats", "msg"),
    ("msg", "seats"), ("sb", "msg"), ("alloc", "msg"),
    ("dk", "msg"), ("dk", "desk"), ("desk", "dk"),
    ("prog", "msg"), ("prog", "seats"), ("prog", "dk"),
})


def prepare(w):
    queue.ensure(w.store)
    assert "seats_batch_replies" in tables(w.store), (
        "P5 must create seats_batch_replies and separate Manager answers from native delivery"
    )
    live(w)
    w.mail.return_mirror = require_feature(
        batch, "on_mail_returned", "P5 must export batch.on_mail_returned for both production composition roots")
    w.seats.mail = w.mail
    w.seats.hand_over("primary", to=MANAGER, title="Manager-Session-111", now=T0 - 10, tell=False)


def item(w, *, reply=None, program=PROGRAM, asked=0, at=T0):
    return queue.admit(w.store, "inbox", {
        "state": "held", "sender": "A local worker", "sender_kind": "worker",
        "reply": reply or f"socket:{SOCKET}", "program": program, "text": "Which owner writes this data?",
        "summary": "Which owner writes this data?", "asked": asked, "unanswered_asked": 0,
        "held_at": at,
    }, now=at)


def replied(w, n, *, bid="B0843", text=None, at=T0):
    text = text if text is not None else f"{bid}.1 → socket:{SOCKET}: {ANSWER}"
    lines, odd = batch.parse_reply(text, bid, 1)
    with queue.edit(w.store, "inbox") as doc:
        doc["batches"][bid] = {
            "id": bid, "role": "inbox", "state": "replied", "items": [n], "created_at": at - 10,
            "sent_at": at - 5, "replied_at": at, "conversation": MANAGER, "number": "111",
            "sender": "Inbox-001", "reply": text, "lines": lines, "odd": odd,
        }
        doc["next_batch"] = max(int(doc.get("next_batch") or 1), int(bid[1:]) + 1)
    return bid


def advance(w, at=None, *, reader=None):
    w.clock.now = w.clock() if at is None else at
    kwargs = dict(now=w.clock(), primary=lambda seats: seats.holder("primary"),
                  reader=reader or (lambda *args: ("not yet", "")), log=lambda *args, **kwargs: None,
                  publisher=lambda: None,
                  relay=lambda **kwargs: pytest.fail("P5 must not use the legacy reply relay"))
    parameters = inspect.signature(batch.advance).parameters
    # Removed legacy world parameters are not a new required public interface.
    kwargs = {k: v for k, v in kwargs.items() if k in parameters}
    return batch.advance(w.seats, "inbox", **kwargs)


def reply_row(w, bid, n):
    rows = w.store.read("SELECT * FROM seats_batch_replies WHERE batch_id=? AND item_id=?", (bid, n))
    assert len(rows) == 1
    return dict(rows[0])


def settle_via_room(w, monkeypatch):
    import engine.meta as engine_meta
    import oc_room
    assert "batch" in oc_room.parser().format_help(), "P7 must expose the real room batch settle command"
    monkeypatch.setattr(engine_meta, "Meta", lambda *args, **kwargs: w.facts)
    monkeypatch.setattr(Room, "open", classmethod(
        lambda cls, path=None: Room.over(Store.reader(path or w.path), meta=w.facts, seats=w.seats, clock=w.clock)))
    original = Mail.__init__

    def initialize(instance, *args, **kwargs):
        kwargs.update(meta=w.facts, door=w.native, clock=w.clock, spawn=lambda *args, **kwargs: None)
        return original(instance, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(Mail, "__init__", initialize)
        assert invoke(lambda: oc_room.main(["batch", "settle", "--json"])) == 0


@pytest.mark.parametrize("settler", ["batch advance", "room batch settle"])
def test_witness1_b0843_b0844_busy_neon_delivery_never_reasks_manager(tmp_path, monkeypatch, settler):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        n = item(w, reply=f"program:{PROGRAM}")
        bid = replied(w, n, bid="B0843" if settler == "batch advance" else "B0844",
                      text=f"{'B0843' if settler == 'batch advance' else 'B0844'}.1 → program:{PROGRAM}: {ANSWER}")
        sends, original = [], Mail.send

        def enqueue(instance, **kwargs):
            if kwargs.get("key", "").startswith(f"batch:{bid}:item:"):
                assert kwargs.get("tx") is not None
                assert kwargs["tx"].modules == frozenset(("seats", "msg"))
                sends.append(kwargs.copy())
            return original(instance, **kwargs)

        monkeypatch.setattr(Mail, "send", enqueue)
        if settler == "batch advance":
            advance(w)
        else:
            settle_via_room(w, monkeypatch)
        reply = reply_row(w, bid, n)
        assert reply["reply_state"] == "answered_enqueued" and reply["answer_kind"] == "writes"
        assert reply["message_id"] is not None and len(sends) == 1
        m = row(w.store, reply["message_id"])
        assert re.fullmatch(rf"batch:{bid}:item:{n}:[0-9a-f]{{12}}", m["key"])
        assert (m["when"], m["recipient"], m["program"], m["wake_landed"], m["no_redirect"]) == (
            "now", f"program:{PROGRAM}", PROGRAM, 0, 0)
        assert ANSWER in m["body"]
        doc = queue.read(w.store, "inbox")
        assert doc["items"][str(n)]["state"] == "answered"
        assert n not in [i["n"] for i in queue.open_items(doc)]
        w.native.refusals.add(CONDUCTOR)
        worker = MailWorker(w.store, "antigravity", mail=w.mail, door=w.native, clock=w.clock)
        worker.run_once()
        assert row(w.store, m["id"])["waiting_for"] == "busy"
        for at in (T0 + 901, T0 + 1802):
            advance(w, at)
        doc = queue.read(w.store, "inbox")
        assert set(doc["batches"]) == {bid}, "A busy delivery must not compose B0844 or a later Manager re-ask"
        assert doc["items"][str(n)].get("unanswered_asked", 0) == 0
        assert reply_row(w, bid, n)["message_id"] == m["id"]
        w.native.refusals.clear()
        worker.run_once(now=w.clock())
        assert row(w.store, m["id"])["state"] == "delivered"
        admitted = [c for c in w.native.calls if c["mail_meta"]["mail_id"] == m["id"]]
        assert admitted[-1]["session"] == CONDUCTOR


def test_witness1_failure_between_send_and_reply_insert_rolls_back_all_three_rows(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        n = item(w)
        bid = replied(w, n)
        original = Mail.send

        def fail(instance, **kwargs):
            result = original(instance, **kwargs)
            if kwargs["key"].startswith(f"batch:{bid}:item:"):
                assert kwargs["tx"].modules == frozenset(("seats", "msg"))
                raise StoreError("A crash after Mail.send and before the batch reply insert")
            return result

        with monkeypatch.context() as patcher:
            patcher.setattr(Mail, "send", fail)
            try:
                advance(w)
            except StoreError:
                pass
        assert not w.store.read("SELECT * FROM msg_messages")
        assert not w.store.read("SELECT * FROM seats_batch_replies")
        assert queue.read(w.store, "inbox")["items"][str(n)]["state"] in queue.OPEN
        advance(w)
        assert reply_row(w, bid, n)["reply_state"] == "answered_enqueued"
        assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 1


@pytest.mark.parametrize("saved_answer", [True, False], ids=["prior failed relay has an answer", "no prior answer"])
def test_witness2_legacy_asked_three_migrates_answer_or_starts_unanswered_at_zero(tmp_path, monkeypatch, saved_answer):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        n = item(w, asked=3)
        bid = replied(w, n)
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)].pop("unanswered_asked", None)
            legacy = doc["batches"][bid]
            legacy.update(state="answered", answered_at=T0,
                          relays={"1:legacy": {"item": n, "text": ANSWER, "target": f"socket:{SOCKET}",
                                               "kind": "writes", "rc": 1, "sent": "not sent",
                                               "output": "The legacy recipient was busy"}})
            if not saved_answer:
                legacy.update(lines=[], reply="No answer was supplied.", relays={})
        advance(w, T0 + 901)
        migrated = w.store.read("SELECT * FROM msg_messages WHERE key LIKE 'batch-migrate:%'")
        if saved_answer:
            assert len(migrated) == 1 and ANSWER in migrated[0]["body"]
            assert f"batch-migrate:{bid}:item:{n}:" in migrated[0]["key"]
            assert queue.read(w.store, "inbox")["items"][str(n)]["state"] == "answered"
            advance(w, T0 + 1802)
            assert w.store.read("SELECT COUNT(*) FROM msg_messages WHERE key LIKE 'batch-migrate:%'")[0][0] == 1
        else:
            assert not migrated
            current = queue.read(w.store, "inbox")["items"][str(n)]
            assert current["unanswered_asked"] == 0 and current["state"] in queue.OPEN
            assert not w.store.read("SELECT id FROM msg_messages WHERE key=?", (f"inbox-stalled-unanswered:{n}",))


@pytest.mark.parametrize("held", [True, False], ids=["open successor", "unheld until successor binding"])
def test_witness3_landed_program_worker_redirects_or_parks_until_holder_observation(tmp_path, monkeypatch, held):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        n = item(w)
        bid = replied(w, n)
        advance(w)
        m = row(w.store, reply_row(w, bid, n)["message_id"])
        w.facts.landed, w.facts.worker_phase = True, "done"
        if not held:
            w.facts.conductor = None
        worker = MailWorker(w.store, "antigravity", mail=w.mail, door=w.native, clock=w.clock)
        worker.run_once()
        if not held:
            current = row(w.store, m["id"])
            assert (current["state"], current["waiting_for"]) == ("pending", "no_live_holder")
            assert not w.native.calls
            # W2-B still consumes the real Program Core registry observation.
            # The normalized program-tenure writer itself belongs to W4-A.
            w.facts.conductor = CONDUCTOR
            w.clock.now += 5
            summary = w.mail.step(w.clock())
            assert "antigravity" in summary["launched"]
            worker.run_once()
        current = row(w.store, m["id"])
        assert current["state"] == "delivered" and current["delivered_to"] == CONDUCTOR
        assert current["recipient"] == f"socket:{SOCKET}" and current["key"] == m["key"]
        assert queue.read(w.store, "inbox")["items"][str(n)]["state"] == "answered"
        assert set(queue.read(w.store, "inbox")["batches"]) == {bid}


def test_witness4_standalone_return_is_atomic_retained_and_not_recomposed(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        n = item(w, program=None)
        bid = replied(w, n)
        advance(w)
        reply = reply_row(w, bid, n)
        m = row(w.store, reply["message_id"])
        w.facts.program_owned, w.facts.landed = False, True
        w.clock.now += 1
        w.mail.settle(m["id"], attempt_id=None, state="returned", extra_modules=("seats",),
                      mirror_fn=batch.on_mail_returned)
        assert row(w.store, m["id"])["state"] == "returned"
        assert reply_row(w, bid, n)["reply_state"] == "delivery_returned"
        notice, = w.store.read("SELECT * FROM msg_messages WHERE key=?", (f"batch-delivery-returned:{m['id']}",))
        assert notice["recipient"] == "role:primary"
        for text in (f"M-{m['id']}", bid, str(n), f"socket:{SOCKET}", "NOT_LIVE",
                     ANSWER, f"oc.sh room mail M-{m['id']} --body"):
            assert text in notice["body"]
        w.mail.settle(m["id"], attempt_id=None, state="returned", extra_modules=("seats",),
                      mirror_fn=batch.on_mail_returned)
        assert w.store.read("SELECT COUNT(*) FROM msg_messages WHERE key=?",
                            (f"batch-delivery-returned:{m['id']}",))[0][0] == 1
        settled_at = row(w.store, m["id"])["settled_at"]
        for _ in range(3):
            w.mail.prune_step(settled_at + 29 * 86400)
        assert row(w.store, m["id"])["body"] == m["body"]
        for _ in range(3):
            w.mail.prune_step(settled_at + 89 * 86400)
        assert row(w.store, m["id"])["id"] == m["id"]
        advance(w, settled_at + 900)
        assert queue.read(w.store, "inbox")["items"][str(n)]["state"] == "answered"
        assert set(queue.read(w.store, "inbox")["batches"]) == {bid}


def test_witness4_return_mirror_failure_leaves_message_reply_and_notice_unchanged(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        n = item(w, program=None)
        bid = replied(w, n)
        advance(w)
        before = reply_row(w, bid, n)
        m = row(w.store, before["message_id"])
        original = batch.on_mail_returned

        def failure(tx, message, attempt):
            original(tx, message, attempt)
            raise StoreError("A return mirror failed after recording its notice")

        with pytest.raises(StoreError, match="A return mirror failed"):
            w.mail.settle(m["id"], attempt_id=None, state="returned", extra_modules=("seats",), mirror_fn=failure)
        assert row(w.store, m["id"]) == m and reply_row(w, bid, n) == before
        assert not w.store.read("SELECT id FROM msg_messages WHERE key=?", (f"batch-delivery-returned:{m['id']}",))


def unanswered(w, n, bid, at):
    with queue.edit(w.store, "inbox") as doc:
        doc["batches"][bid] = {"id": bid, "role": "inbox", "state": "sent", "items": [n],
                               "created_at": at - 10, "sent_at": at, "conversation": MANAGER,
                               "number": "111", "sender": "Inbox-001", "message_id": f"old-native-{bid}"}
        doc["next_batch"] = int(bid[1:]) + 1
    advance(w, at + 901, reader=lambda *args: ("not yet", ""))
    found = reply_row(w, bid, n)
    assert found["reply_state"] == "unanswered" and found["message_id"] is None


def prune(w, old):
    with queue.edit(w.store, "inbox") as doc:
        return queue.prune(doc, old=old, store=w.store)


def test_witness5_unanswered_cap_hold_dismiss_requeue_second_stall_and_real_prune(tmp_path, monkeypatch):
    import oc_inbox_agent as inbox
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        assert getattr(batch, "MAX_UNANSWERED_REASKS", None) == 3
        assert getattr(queue, "RETAIN_UNTIL_CLEARED", None) == ("stalled_unanswered",)
        assert "stalled_unanswered" not in queue.OPEN
        n = item(w, at=T0 - 365 * 86400)
        bid = replied(w, n, bid="B1000", text="B1000 (hold)")
        advance(w)
        held = reply_row(w, bid, n)
        assert held["reply_state"] == "held" and held["message_id"] is None
        assert queue.read(w.store, "inbox")["items"][str(n)]["unanswered_asked"] == 0
        for index in range(1, 4):
            unanswered(w, n, f"B{1000 + index}", T0 + index * 1000)
            assert queue.read(w.store, "inbox")["items"][str(n)]["unanswered_asked"] == index
        stalled = queue.read(w.store, "inbox")["items"][str(n)]
        assert stalled["state"] == "stalled_unanswered"
        notice, = w.store.read("SELECT * FROM msg_messages WHERE key=?", (f"inbox-stalled-unanswered:{n}",))
        assert notice["recipient"] in ("manager", "dan")
        assert f"oc.sh inbox_agent show {n}" in notice["body"] and "Which owner writes this data?" in notice["body"]
        # Make every settled timestamp old as well: this is the real retention
        # predicate, not a newly stalled row that would pass the age rule anyway.
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)].update(at=T0 - 365 * 86400, settled_at=T0 - 365 * 86400,
                                        stalled_at=T0 - 365 * 86400)
        original_body = w.store.read("SELECT body FROM seats_items WHERE role='inbox' AND n=?", (n,))[0][0]
        prune(w, T0 - 7 * 86400)
        assert w.store.read("SELECT body FROM seats_items WHERE role='inbox' AND n=?", (n,))[0][0] == original_body
        doc = queue.read(w.store, "inbox")
        assert n not in [i["n"] for i in queue.open_items(doc)]
        assert n not in [i["n"] for i in queue.waiting(doc)]
        monkeypatch.setattr(inbox, "seats", lambda: w.seats)
        monkeypatch.setattr(inbox.time, "time", w.clock)
        w.clock.now = T0 + 5000
        assert invoke(lambda: inbox.main(["dismiss", str(n), "--reason", "The old request is settled"])) == 0
        dismissed = queue.read(w.store, "inbox")["items"][str(n)]
        assert (dismissed["state"], dismissed["cleared_at"], dismissed["settled_at"]) == (
            "dismissed", w.clock(), w.clock())
        assert invoke(lambda: inbox.main(["requeue", str(n)])) == 0
        again = queue.read(w.store, "inbox")["items"][str(n)]
        assert again["state"] == "held" and again["unanswered_asked"] == 0
        assert again["cleared_at"] is None and again["settled_at"] is None
        assert not again.get("dismissed_reason") and not again.get("stalled_at")
        for index in range(1, 4):
            unanswered(w, n, f"B{2000 + index}", T0 + 6000 + index * 1000)
        assert queue.read(w.store, "inbox")["items"][str(n)]["state"] == "stalled_unanswered"
        second_body = w.store.read("SELECT body FROM seats_items WHERE role='inbox' AND n=?", (n,))[0][0]
        prune(w, w.clock() + 86400)
        assert w.store.read("SELECT body FROM seats_items WHERE role='inbox' AND n=?", (n,))[0][0] == second_body
        assert invoke(lambda: inbox.main(["dismiss", str(n), "--reason", "The second request is settled"])) == 0
        prune(w, w.clock() + 8 * 86400)
        assert not w.store.read("SELECT body FROM seats_items WHERE role='inbox' AND n=?", (n,))


def test_batch_reply_schema_index_and_closed_states_are_real_sqlite_constraints(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        prepare(w)
        columns = {r["name"] for r in w.store.read("PRAGMA table_info(seats_batch_replies)")}
        assert columns == {"batch_id", "item_id", "reply_state", "message_id", "answer_kind", "settled_at"}
        sql = w.store.read("SELECT sql FROM sqlite_master WHERE name='seats_batch_replies_message'")[0][0]
        assert "message_id" in sql and re.search(r"WHERE\s+message_id\s+IS\s+NOT\s+NULL", sql, re.I)
        import sqlite3
        for state, kind in (("invented", None), ("unanswered", "invented")):
            with pytest.raises(sqlite3.IntegrityError):
                with w.store.write("seats") as tx:
                    tx.execute("INSERT INTO seats_batch_replies VALUES ('B1',1,?,NULL,?,?)", (state, kind, T0))


def native_sites(root):
    """Only Door.send and Seats.deliver message-call syntax; not MailWorker.deliver or adapter APIs."""
    found = []

    def walk(node, owner="module"):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            receiver = ast.unparse(node.func.value)
            # The host Reader also calls a socket-pair peer "door". Passing
            # file descriptors is IPC, not engine.door.Door message delivery.
            descriptor_ipc = (len(node.args) >= 2 and isinstance(node.args[1], ast.List)
                              and any(isinstance(n, ast.Attribute) and n.attr == "fileno"
                                      for n in ast.walk(node.args[1])))
            if (node.func.attr == "send" and (receiver == "door" or receiver.endswith(".door"))
                    and not descriptor_ipc):
                found.append((current, owner, "Door.send", node.lineno))
            if node.func.attr == "deliver" and (
                receiver in ("seats", "s") or receiver.endswith(".seats")
                or receiver.startswith("Seats.open(")
            ):
                found.append((current, owner, "Seats.deliver", node.lineno))
        for child in ast.iter_child_nodes(node):
            walk(child, owner)

    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if path.name.startswith("test_") or any(p in ("tests", "fixtures", "__pycache__") for p in path.parts):
            continue
        current = rel
        walk(ast.parse(path.read_text(encoding="utf-8")))
    return found


def test_witness6_all_named_remaining_seats_message_callers_are_mail_backed():
    targets = {
        "engine/seats/batch.py", "engine/seats/clock.py", "engine/seats/health.py",
        "engine/seats/handover.py", "engine/seats/recover.py", "engine/seats/watch.py", "oc_inbox_agent.py",
    }
    found = [site for site in native_sites(SCRIPTS) if site[0] in targets]
    assert not found, f"W2-B witness 6 still has unmoved message callers: {found}"
    for rel in targets:
        tree = ast.parse((SCRIPTS / rel).read_text(encoding="utf-8"))
        assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr == "send" and "mail" in ast.unparse(n.func.value).lower()
                   for n in ast.walk(tree)), f"{rel} must use the injected Mail sender"


def test_witness7_closed_joined_pair_allowlist_and_literal_dispatch_keep_import_isolation(tmp_path):
    import test_engine_guards as guards
    assert guards.OUTBOX_WRITES == OUTBOX, "The joined guard must contain exactly the locked cross-unit outbox pairs"
    sample = tmp_path / "engine"
    owners = {"sb": "switchboard"}
    for own, extra in sorted(OUTBOX):
        folder = sample / owners.get(own, own)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"to_{extra}.py").write_text(
            f"def outbox(store):\n    with store.write(('{own}', '{extra}')) as tx:\n        pass\n", encoding="utf-8")
    assert guards.foreign_writes(sample) == []
    for code in (
        "def bad(store, modules):\n    with store.write(modules): pass\n",
        "def bad(store):\n    with store.write(('seats','meta')): pass\n",
        "def bad(store):\n    with store.write(('seats','msg','desk')): pass\n",
    ):
        (sample / "seats" / "bad.py").write_text(code, encoding="utf-8")
        assert guards.foreign_writes(sample), "The static outbox guard must reject dynamic or undeclared pairs"
    assert guards.foreign_writes(SCRIPTS / "engine") == []
    assert guards.seats_imports_meta_or_switchboard(SCRIPTS / "engine") == []
    assert "engine.msg" not in guards.ALLOWED["switchboard"]
    assert guards.engine_imports_beyond(SCRIPTS / "engine", "switchboard") == []


def test_witness7_a2_a3_keep_both_manager_no_bypass_and_w1f3_guard_tests():
    import oc_steer
    import oc_inbox_agent
    import test_engine_guards as guards
    assert guards.OUTBOX_WRITES == OUTBOX, "A3 keeps the locked outbox union at the shared guard-file join"
    guard_tests = [n for n in ast.parse(Path(guards.__file__).read_text(encoding="utf-8")).body
                   if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    assert any("prompt_drift" in ast.unparse(n) for n in guard_tests), (
        "A3 requires W1-F3's prompt-drift allowlist negative tests to survive the keep-both join"
    )
    assert any("policy" in ast.unparse(n).lower() and
               any(word in ast.unparse(n).lower() for word in ("reader", "banned", "outside", "private"))
               for n in guard_tests), "A3 requires W1-F3's policy-reader bans to survive the join"
    manager = function_tree(oc_steer.__file__, "run_manager")
    assert not [name for name in calls_in(manager)
                if name in ("oc_claude.deliver", "oc_agy.deliver", "claude_queue", "agy_queue", "door.send")
                or name.endswith(".door.send")], "A2 forbids a native run_manager send after the join"
    assert not hasattr(oc_inbox_agent, "relay_send")
    assert "session.context" in oc_inbox_agent.RECORD_ONLY, "A3 must preserve W1-F3's record-only context event"
    assert callable(getattr(Room, "policy", None)) and callable(getattr(Room, "active_conductor_blocker", None))
    assert callable(getattr(oc_inbox_agent, "log_event", None)), "W2-C, not W2-B, retires arrival log writes"


def test_witness7_a4_exact_door_and_seats_remainder_and_retained_non_message_action():
    from engine.seats import address
    assert callable(Seats.deliver) and callable(address.deliver), "A4 leaves both definitions for W2-C"
    sites = native_sites(SCRIPTS)
    doors = [(path, owner) for path, owner, kind, line in sites if kind == "Door.send"]
    assert sorted(doors) == [
        ("engine/seats/address.py", "deliver"), ("engine/seats/address.py", "deliver"),
        ("engine/switchboard/actions.py", "wake"),
    ], f"A4 allows only address.deliver's two sites and the retained actions.wake act: {sites}"
    assert not [site for site in sites if site[2] == "Seats.deliver"], "A4 leaves Seats.deliver defined with zero callers"
    action_bytes = (SCRIPTS / "engine" / "switchboard" / "actions.py").read_bytes()
    assert hashlib.sha256(action_bytes).hexdigest() == "ca82a43f805fde97a1c972e51044cf83e872befa4890af4780f5e65e398d98f5"


def test_witness7_retired_queue_owners_and_native_queue_arguments_are_gone():
    import oc_ask
    import oc_inbox_agent
    import oc_steer
    for owner, names in ((batch, ("_held_until", "_relay_one")),
                         (oc_inbox_agent, ("relay_send",)), (oc_ask, ("ask_dir", "ledger_save")),
                         (oc_steer, ("claude_queue", "agy_queue", "dispatch_hook", "resolve_conductor"))):
        assert not [name for name in names if hasattr(owner, name)], "W2-B must remove retired owners, not leave a fallback"
    assert "relay_retry_at" not in Path(batch.__file__).read_text(encoding="utf-8")
    for rel in ("oc_ask.py", "oc_steer.py", "engine/door.py"):
        tree = ast.parse((SCRIPTS / rel).read_text(encoding="utf-8"))
        assert not [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
                    and any(k.arg == "delivery" and isinstance(k.value, ast.Constant) and k.value.value == "queue"
                            for k in n.keywords)], f"{rel} must not hand custody to a native queue"


def test_authorized_six_files_pass_guard_three_without_an_exception(tmp_path):
    """A green authoring-hygiene control, not a new product-behavior witness."""
    import test_engine_guards as guards
    scoped = tmp_path / "authorized-tests"
    scripts = scoped / "scripts"
    scripts.mkdir(parents=True)
    names = (
        "test_w2b_mail_gate_lock_order.py", "test_w2b_desk_outbox.py", "test_w2b_steer_ask_dr015.py",
        "test_w2b_switchboard_episodes.py", "test_w2b_batch_separation.py", "test_w2b_strands_alloc_misc.py",
    )
    for name in names:
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        (scripts / name).write_text(text, encoding="utf-8")
        assert guards.STORE_FILE not in text
        for node in ast.walk(ast.parse(text)):
            assert not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "sqlite3"
                        and node.func.attr == "connect"), f"{name} must open the engine only through Store"
    assert guards.store_file_openers(scoped, scripts / "engine") == []
