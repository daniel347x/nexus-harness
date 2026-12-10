"""Chain 1 closure regressions: the six blocking W2-A findings (WO-1..WO-6) on the real production objects.

Each test drives the real ``Store``/``Mail``/``MailWorker``/``Room``/``oc_room``; no Mail operation is replaced and
no native endpoint is simulated beyond the exact-ID receipt fixture the immutable acceptance tests already use.
Every store is the test's own ext4 ``tmp_path`` store opened through ``Store.open(tmp_path / ... / FILE_NAME)``:
the engine database filename is never spelled here and no test opens one with a raw SQLite connection (Guard 3).
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from engine.msg import MailWorker
from engine.seats import Seats, load
from engine.store import Store
from test_w2a_keeper_room import _room
from test_w2a_msg_core import (
    B,
    C,
    SessionFacts,
    _admission,
    _mailbox,
    _message,
    _policy,
    _send as core_send,
    _steps,
)
from test_w2a_worker_crash import RuntimeReceipts, _send, _worker


def _attempt(store, attempt_id):
    return dict(store.read("SELECT * FROM msg_attempts WHERE id=?", (attempt_id,))[0])


def _uncertain(store, attempt):
    """Seed the exact look-only uncertainty a recorded write mark leaves behind."""
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='uncertain', version=version+1 WHERE id=?",
                   (attempt["message"],))
        tx.execute(
            "UPDATE msg_attempts SET state='uncertain', write_started_at=999.0, "
            "next_look_at=1000.0, unknown_since=1000.0 WHERE id=?", (attempt["id"],),
        )
    return _attempt(store, attempt["id"])


def _bind(seats, session, now=900.0):
    return seats.hand_over(
        "primary", to=session, title="Manager-Session-101", ending="adopted", now=now, tell=False,
    )


# ------------------------------------------------------------------ WO-1 · atomic OpenCode same-id retake


def test_opencode_retake_keeps_uncertainty_when_tenure_changes_before_its_transaction(tmp_path, monkeypatch):
    with _worker(tmp_path, "opencode") as (worker, mail, store, facts, native):
        _bind(mail.seats, facts.sid)
        row = _send(mail, facts, "A retry races a role handover", recipient="role:primary")
        attempt = _uncertain(store, worker.take())
        original_write = store.write
        switched = []

        @contextmanager
        def racing_write(module):
            if module == "msg" and not switched:
                switched.append(True)
                with Store.open(store.path) as other:
                    _bind(Seats(other, load()), "ses_newholder0000000001", now=1001.0)
            with original_write(module) as tx:
                yield tx

        monkeypatch.setattr(store, "write", racing_write)
        worker.look(attempt)
        assert switched and native.calls == []
        assert _message(store, row["id"])["state"] == "uncertain", (
            "A superseded same-id retry must remain look-only, not become a fresh pending send")
        assert _attempt(store, attempt["id"])["state"] == "uncertain"


def test_opencode_retake_never_resends_to_a_successor_under_a_new_native_id(tmp_path, monkeypatch):
    with _worker(tmp_path, "opencode") as (worker, mail, store, facts, native):
        _bind(mail.seats, facts.sid)
        _send(mail, facts, "A retry must not become a new send", recipient="role:primary")
        attempt = _uncertain(store, worker.take())
        original_write = store.write
        switched = []

        @contextmanager
        def racing_write(module):
            if module == "msg" and not switched:
                switched.append(True)
                with Store.open(store.path) as other:
                    _bind(Seats(other, load()), "ses_newholder0000000001", now=1001.0)
            with original_write(module) as tx:
                yield tx

        monkeypatch.setattr(store, "write", racing_write)
        worker.look(attempt)
        worker.run_once()
        replacement = [call for call in native.calls if call["message_id"] != attempt["native_message_id"]]
        assert replacement == []


def test_opencode_retake_stamps_the_write_mark_in_the_same_transaction(tmp_path):
    with _worker(tmp_path, "opencode") as (worker, mail, store, facts, native):
        _bind(mail.seats, facts.sid)
        _send(mail, facts, "A retry keeps its exact native id", recipient="role:primary")
        attempt = _uncertain(store, worker.take())
        outcome = worker.look(attempt)
        assert outcome["outcome"] == "delivered"
        assert [call["message_id"] for call in native.calls] == [attempt["native_message_id"]], (
            "The retake must reuse the SAME native id and never mint a replacement one")
        admitted = _attempt(store, attempt["id"])
        assert admitted["state"] == "admitted"
        assert admitted["write_started_at"] == 1000.0, (
            "The fresh write mark must be committed by the retake transaction, before the native call")


# ------------------------------------------------------------------ WO-2 · write mark re-resolves and verifies version


def test_write_mark_re_resolves_the_holder_inside_begin_immediate(tmp_path, monkeypatch):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        _bind(mail.seats, facts.sid)
        row = _send(mail, facts, "A role changes before the writer lock", recipient="role:primary")
        attempt = worker.take()
        original_write = store.write
        switched = []

        @contextmanager
        def racing_write(module):
            if module == "msg" and not switched:
                switched.append(True)
                with Store.open(store.path) as other:
                    _bind(Seats(other, load()), B, now=1001.0)
            with original_write(module) as tx:
                yield tx

        monkeypatch.setattr(store, "write", racing_write)
        assert worker.deliver(attempt)["outcome"] == "abandoned"
        assert switched
        assert native.calls == [], "The old role holder was no longer current before BEGIN IMMEDIATE"
        assert _message(store, row["id"])["state"] == "pending"
        assert _attempt(store, attempt["id"])["state"] == "abandoned"


def test_take_records_the_custodied_message_version(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        row = _send(mail, facts, "A versioned custody")
        attempt = worker.take()
        assert attempt["message_version"] == _message(store, row["id"])["version"] == 2


def test_write_mark_refuses_a_message_version_changed_under_custody(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        row = _send(mail, facts, "A changed message version")
        attempt = worker.take()
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET version=version+1 WHERE id=?", (row["id"],))
        assert worker.deliver(attempt)["outcome"] == "abandoned"
        assert native.calls == [], "A changed message version must abandon the unsent attempt"
        assert _attempt(store, attempt["id"])["state"] == "abandoned"
        assert _message(store, row["id"])["state"] == "pending"


def test_an_answer_between_take_and_mark_settles_the_ask_without_sending(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        question = _send(mail, facts, "An ask answered before its native delivery", kind="ask", sender="manager")
        attempt = worker.take()
        answer = mail.answer(
            question["id"], body="The explicit answer arrived first", sender=f"session:{facts.sid}",
            authority="worker", sender_actor="worker", sender_class="worker", author_kind="agent_steer",
        )
        assert worker.deliver(attempt)["outcome"] == "abandoned"
        assert native.calls == [], "The changed ask version was settled before the accepted write mark"
        settled = _message(store, question["id"])
        assert settled["answered_by"] == answer["id"]
        assert (settled["state"], settled["why"]) == ("withdrawn", "answered_before_delivery")
        assert _attempt(store, attempt["id"])["state"] == "abandoned"


# ------------------------------------------------------------------ WO-3 · handover presentation names the live holder


def test_handover_presentation_is_fenced_when_the_holder_moved(tmp_path, monkeypatch):
    with _mailbox(tmp_path, meta=SessionFacts()) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        source = core_send(mail, "An unknown predecessor input", recipient="manager")
        _admission(store, source["id"])
        _bind(seats, B, now=1002.0)
        clock.now = 1003.0
        _steps(mail)
        review = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0]
        notice = _message(store, review["notice"])
        assert notice["intended_session"] == B and notice["state"] == "pending"
        _bind(seats, C, now=1004.0)
        native = RuntimeReceipts(store, "claude", tmp_path / "review-native.json")
        worker = MailWorker(store, "claude", mail=mail, door=native, clock=clock)
        worker.run_once()
        assert native.calls == [], "The presentation for B must be fenced before it can reach C"
        fenced = _message(store, review["notice"])
        assert (fenced["state"], fenced["why"]) == ("withdrawn", "review_owner_changed")
        still = store.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))[0]
        assert still["state"] == "open" and still["owner_session"] == B


# ------------------------------------------------------------------ WO-4 · no fixed LIMIT head-of-line starvation


@pytest.mark.parametrize("runtime", ("claude", "opencode", "antigravity"))
def test_unresolvable_first_page_does_not_hide_another_destination(tmp_path, runtime):
    with _worker(tmp_path, runtime) as (worker, mail, store, facts, native):
        for number in range(100):
            _send(mail, facts, f"Unheld first page {number}", recipient="role:allocator")
        eligible = _send(mail, facts, "An independently deliverable row")
        for _ in range(3):
            worker.run_once()
        assert _message(store, eligible["id"])["state"] == "delivered"


def test_runtime_filter_does_not_hide_another_runtime_behind_the_first_page(tmp_path):
    with _worker(tmp_path, "opencode") as (worker, mail, store, facts, native):
        for number in range(100):
            _send(mail, facts, f"Another runtime row {number}",
                  recipient="session:cc-88888888-2222-4333-8444-555555555555")
        eligible = _send(mail, facts, "The OpenCode row behind Claude rows")
        worker.run_once()
        assert _message(store, eligible["id"])["state"] == "delivered"


def test_take_pages_past_more_than_one_hundred_foreign_rows(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        for number in range(150):
            _send(mail, facts, f"An unheld row {number}", recipient="role:allocator")
        eligible = _send(mail, facts, "The row behind two pages")
        assert worker.run_once()["delivered"] == 1
        assert _message(store, eligible["id"])["state"] == "delivered"


def test_overdue_scan_advances_past_rows_already_noticed(tmp_path):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        rows = [core_send(mail, f"Overdue row {number}") for number in range(101)]
        clock.now = 2001.0
        for _ in range(4):
            mail.step()
        assert store.read(
            "SELECT id FROM msg_messages WHERE key=?",
            (f"pending-now-overdue:M-{rows[-1]['id']}",),
        )


def test_keeper_phase_two_wrap_reaches_rows_past_the_first_page(tmp_path):
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        for number in range(250):
            _send(mail, facts, f"Unheld keeper row {number}", recipient="role:allocator")
        for _ in range(3):
            mail.step()
        waiting = store.read(
            "SELECT COUNT(*) FROM msg_messages WHERE state='pending' AND waiting_for='no_live_holder'")[0][0]
        assert waiting == 250, "A bounded per-pass page must advance through every due row, not reread the first"


# ------------------------------------------------------------------ WO-5 · room resolve <addr> --fresh restored


def test_legacy_address_resolution_still_accepts_fresh_reads(tmp_path):
    import oc_room

    with _room(tmp_path) as (room, mail, store, seats, facts):
        args = oc_room.parser().parse_args(["resolve", "role:primary", "--fresh"])
        answer = oc_room.dispatch(room, args)
        assert answer["data"]["session"]


def test_fresh_stays_refused_for_a_mailbox_message_resolution(tmp_path):
    import oc_room

    with _room(tmp_path) as (room, mail, store, seats, facts):
        args = oc_room.parser().parse_args(["resolve", "M-1", "--as", "admitted", "--why-file", "-", "--fresh"])
        with pytest.raises(ValueError, match="--fresh is not supported for the resolve mailbox verb"):
            oc_room.dispatch(room, args)


# ------------------------------------------------------------------ WO-6 · carried asks settle their root ask


def test_answering_a_carried_ask_settles_the_original_question(tmp_path, monkeypatch):
    with _mailbox(tmp_path, meta=SessionFacts()) as (mail, store, seats, clock, launches):
        _policy(seats, monkeypatch)
        original = core_send(mail, "The original carried question", recipient="manager", kind="ask")
        _admission(store, original["id"], consumed="not_consumed")
        _bind(seats, B, now=1002.0)
        _steps(mail)
        carried = dict(store.read("SELECT * FROM msg_messages WHERE repeats=?", (original["id"],))[0])
        answer = mail.answer(
            carried["id"], body="The successor answered the carried question", sender="role:primary",
            authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
        )
        assert _message(store, original["id"])["answered_by"] == answer["id"]
        assert _message(store, carried["id"])["answered_by"] == answer["id"]


def test_answering_a_multi_hop_carry_walks_the_whole_chain_first_settlement_wins(tmp_path):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        original = core_send(mail, "The original question", kind="ask", recipient="manager")
        _admission(store, original["id"])
        carried = core_send(mail, "A first-hop carry", kind="ask", recipient="manager", repeats=original["id"])
        carried_again = core_send(mail, "A second-hop carry", kind="ask", recipient="manager",
                                  repeats=carried["id"])
        answer = mail.answer(
            carried_again["id"], body="The twice-carried question is answered here", sender="role:primary",
            authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
        )
        assert _message(store, carried_again["id"])["answered_by"] == answer["id"]
        assert _message(store, carried["id"])["answered_by"] == answer["id"]
        assert _message(store, original["id"])["answered_by"] == answer["id"]
        mail.answer(
            original["id"], body="A later answer must never overwrite the first", sender="role:primary",
            authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
        )
        for message_id in (original["id"], carried["id"]):
            assert _message(store, message_id)["answered_by"] == answer["id"]
