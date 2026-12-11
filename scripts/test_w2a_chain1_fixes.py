"""Chain 1 closure regressions: the six blocking W2-A findings (WO-1..WO-6) on the real production objects, plus the
r2 repairs (WO-1's Phase 2 wrap-cursor reset and WO-2's Seats read-schema pre-ensure) driven the same way.

Each test drives the real ``Store``/``Mail``/``MailWorker``/``Room``/``oc_room``; no Mail operation is replaced and
no native endpoint is simulated beyond the exact-ID receipt fixture the immutable acceptance tests already use.
Every store is the test's own ext4 ``tmp_path`` store opened through ``Store.open(tmp_path / ... / FILE_NAME)``:
the engine database filename is never spelled here and no test opens one with a raw SQLite connection (Guard 3).
"""
from __future__ import annotations

from contextlib import contextmanager
import time

import pytest

from engine.msg import Mail, MailWorker
from engine.msg.store import ACTIVE_PAGE
from engine.seats import Seats, load
from engine.store import FILE_NAME, Store
from test_w2a_keeper_room import ADMIN, _room
from test_w2a_msg_core import (
    A,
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
from test_w2a_worker_crash import SESSIONS, RuntimeReceipts, _send, _worker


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


# ------------------------------------------------------------------ r2 · WO-1 · the Phase 2 wrap cursor never freezes


def test_phase_two_empty_due_page_resets_the_wrap_and_sees_the_next_message(tmp_path):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _bind(seats, B)
        settled = core_send(mail, "A settled message before the quiet pass", recipient=f"session:{B}")
        _admission(store, settled["id"], session=B, scope=f"session:{B}")
        assert mail.step()["launched"] == [], "The settled row leaves the due page empty"
        assert (mail._active_cursor, mail._active_high) == (0, 0), (
            "An empty due page must reset BOTH wrap hints; a cursor left below a rising high freezes discovery")
        fresh = core_send(mail, "The message sent after the quiet pass", recipient="role:primary")
        assert mail.step()["launched"] == ["claude"], (
            "The very next pass must re-read MAX(id) and discover the message sent after the quiet pass")
        assert _message(store, fresh["id"])["waiting_for"] is None
        assert (mail._active_cursor, mail._active_high) == (0, 0)


def test_phase_two_wrap_at_the_high_end_finds_a_message_sent_after_it(tmp_path):
    with _mailbox(tmp_path) as (mail, store, seats, clock, launches):
        _bind(seats, SESSIONS["opencode"])
        for number in range(ACTIVE_PAGE):
            core_send(mail, f"A pending row not yet due {number}", recipient="role:allocator",
                      not_before=clock.now + 500)
        settled = core_send(mail, "The settled row at the high end",
                            recipient=f"session:{SESSIONS['opencode']}")
        _admission(store, settled["id"], session=SESSIONS["opencode"],
                   scope=f"session:{SESSIONS['opencode']}")
        assert settled["id"] == ACTIVE_PAGE + 1
        for _ in range(2):
            mail.step()
        assert (mail._active_cursor, mail._active_high) == (0, 0), (
            "Reaching the high end must reset both wrap hints, exactly as the handover scan does")
        later = core_send(mail, "A message beyond the high end", recipient="role:primary")
        assert later["id"] == ACTIVE_PAGE + 2
        assert mail.step()["launched"] == ["opencode"], (
            "A message past a high that a quiet pass reached must be discovered on the next pass, never stalled")


# ------------------------------------------------------------------ r2 · WO-2 · Seats read schemas before any msg transaction


def _beat(store, at=None):
    """A fresh keeper heartbeat, so ``manager`` reads a live inbox instead of unknown coverage."""
    at = time.time() if at is None else at
    with store.write("engine") as tx:
        tx.execute(
            "INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid, steps, errors) "
            "VALUES (1, 1, ?, ?, NULL, '{}', '{}') "
            "ON CONFLICT(id) DO UPDATE SET pass=pass+1, started_at=excluded.started_at, "
            "ended_at=excluded.ended_at", (at, at))


def _open_review(store, message_id):
    """Seed one delivered, unconsumed message with its open handover review (the CLI needs the review row)."""
    with store.write("msg") as tx:
        tx.execute(
            "UPDATE msg_messages SET state='delivered', delivered_to=?, delivered_scope='role:primary', "
            "delivered_tenure=1, delivered_at=?, settled_at=?, consumed_state='not_consumed', "
            "version=version+1 WHERE id=?", (A, 1000.0, 1000.0, message_id))
        tx.execute(
            "INSERT INTO msg_handover_obligations(message, scope, owner_scope, owner_tenure, owner_session, "
            "state, opened_at, version) VALUES (?, 'role:primary', 'role:primary', 1, ?, 'open', 1000.0, 1)",
            (message_id, A))


def test_fresh_worker_retakes_an_opencode_attempt_to_manager_without_a_widening_write(tmp_path):
    """F2/1 · an OpenCode retake resolves ``manager`` inside BEGIN IMMEDIATE on a brand-new Store.open()."""
    with _worker(tmp_path, "opencode") as (worker, mail, store, facts, native):
        _beat(store)
        mail.seats.hand_over("inbox", to=facts.sid, now=1000.0, tell=False)
        _send(mail, facts, "A message to the Manager on duty", recipient="manager")
        attempt = _uncertain(store, worker.take())
        assert attempt["session"] == facts.sid and attempt["state"] == "uncertain"
        other = _send(mail, facts, "Another OpenCode row taken after the retake")

        with Store.open(store.path) as fresh:
            Mail.ensure(fresh)
            fresh_native = RuntimeReceipts(fresh, "opencode", tmp_path / "fresh-native.json")
            fresh_mail = Mail(
                fresh, Seats(fresh, load(), door=fresh_native), meta=facts, door=fresh_native,
                clock=lambda: 1000.0, spawn=lambda *args, **kwargs: None,
            )
            fresh_worker = MailWorker(fresh, "opencode", door=fresh_native, mail=fresh_mail,
                                      clock=lambda: 1000.0)
            result = fresh_worker.run_once()
            retaken = _message(fresh, attempt["message"])
            assert retaken["state"] == "delivered"
            assert retaken["native_message_id"] == attempt["native_message_id"], (
                "The retake on a fresh Store.open() must re-use the SAME native id")
            assert _attempt(fresh, attempt["id"])["state"] == "admitted"
            assert _message(fresh, other["id"])["state"] == "delivered", (
                "The pass must proceed to take any other pending OpenCode row")
            assert result["looked"] == 1 and result["delivered"] == 1


def test_write_mark_race_to_a_new_inbox_abandons_instead_of_widening(tmp_path, monkeypatch):
    """F2/2 · the write mark re-resolves ``manager`` inside BEGIN IMMEDIATE after a fresh inbox bind."""
    with _worker(tmp_path, "claude") as (worker, mail, store, facts, native):
        _beat(store)
        _bind(mail.seats, A)   # the inbox holds nobody: Step A routes the Manager address to the primary
        row = _send(mail, facts, "A message to the Manager on duty", recipient="manager")
        attempt = worker.take()
        assert attempt["session"] == A
        original_write = store.write
        switched = []

        @contextmanager
        def racing_write(module):
            if module == "msg" and not switched:
                switched.append(True)
                with Store.open(store.path) as other:
                    Seats(other, load()).hand_over("inbox", to=C, now=1001.0, tell=False)
            with original_write(module) as tx:
                yield tx

        monkeypatch.setattr(store, "write", racing_write)
        assert worker.deliver(attempt) == {"outcome": "abandoned", "reason": "pin_or_holder_changed"}
        assert switched, "The inbox must take the Manager address right before Step B BEGIN IMMEDIATE"
        assert native.calls == [], "The superseded primary must never receive the native call"
        assert _attempt(store, attempt["id"])["state"] == "abandoned"
        assert _message(store, row["id"])["state"] == "pending"


@pytest.mark.parametrize("address_value", ("role:primary", "manager"))
def test_room_cli_resolves_a_handover_review_through_a_fresh_store(tmp_path, monkeypatch, address_value):
    """F2/3 · ``oc.sh room mail resolve-handover`` on a fresh Store.open() inside ``_mailbox``."""
    import oc_room

    with _room(tmp_path) as (room, mail, store, seats, facts):
        _beat(store)
        seats.hand_over("inbox", to=C, now=1000.0, tell=False)
        caller = ADMIN if address_value == "role:primary" else C
        monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", caller)
        source = core_send(mail, f"A review addressed to {address_value}", recipient=address_value)
        _open_review(store, source["id"])
        evidence = tmp_path / "handover-evidence.txt"
        evidence.write_text("The current holder inspected the native record", encoding="utf-8")
        args = oc_room.parser().parse_args(
            ["mail", "resolve-handover", f"M-{source['id']}", "--as", "handled",
             "--evidence-file", str(evidence)])
        answer = oc_room.dispatch(room, args)
        assert answer["data"]["state"] == "resolved"
        assert answer["data"]["resolution"] == "handled"


@pytest.mark.parametrize("address_value", ("role:primary", "manager"))
@pytest.mark.parametrize("variant", ("initialized", "brand-new"))
def test_fresh_mail_step_phase_four_opens_the_review(tmp_path, address_value, variant):
    """F2/4 · a fresh Store.open()'s Phase 4 creates the obligation and its keyed presentation notice."""
    db = tmp_path / "phase4" / FILE_NAME
    with Store.open(db) as seed:
        seats = Seats(seed, load())
        Mail.ensure(seed)
        mail = Mail(seed, seats, clock=lambda: 1000.0, spawn=lambda *args, **kwargs: None)
        source = core_send(mail, f"A delivered review for {address_value}", recipient=address_value)
        with seed.write("msg") as tx:
            tx.execute(
                "UPDATE msg_messages SET state='delivered', delivered_to=?, delivered_scope='role:primary', "
                "delivered_tenure=1, delivered_at=?, settled_at=?, consumed_state='not_consumed', "
                "version=version+1 WHERE id=?", (A, 1000.0, 1000.0, source["id"]))
        _beat(seed)
        if variant == "initialized":
            _bind(seats, A, now=1000.0)
            _bind(seats, B, now=1001.0)
            if address_value == "manager":
                seats.hand_over("inbox", to=C, now=1002.0, tell=False)

    with Store.open(db) as fresh:
        if variant == "brand-new":
            # The seats tables appear only now, through another handle, after this handle's own open: its hydrated
            # version cache cannot know them, so the lazy write must land outside every "msg" transaction.
            with Store.open(db) as other:
                other_seats = Seats(other, load())
                _bind(other_seats, A, now=1000.0)
                _bind(other_seats, B, now=1001.0)
                if address_value == "manager":
                    other_seats.hand_over("inbox", to=C, now=1002.0, tell=False)
        Mail.ensure(fresh)
        mail = Mail(fresh, Seats(fresh, load()), clock=lambda: 1000.0,
                    spawn=lambda *args, **kwargs: None)
        assert mail.step()["handover_scanned"] == 1
        obligation = fresh.read("SELECT * FROM msg_handover_obligations WHERE message=?", (source["id"],))
        assert len(obligation) == 1 and obligation[0]["state"] == "open"
        notice = fresh.read("SELECT * FROM msg_messages WHERE about=? AND state='pending'",
                            (f"handover:M-{source['id']}",))
        assert len(notice) == 1, (
            "Phase 4 must open the review and its keyed presentation notice, never swallow a widening StoreError")
