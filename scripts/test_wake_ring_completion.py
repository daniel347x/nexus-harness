"""Locked [ap:XDW0MR] rev 3: real Mail/stop/claim paths in a private Store."""
from __future__ import annotations

from pathlib import Path

import pytest

import oc_optimizer
import oc_ring
from engine.msg.store import Mail
from engine.msg.worker import pass_one
from engine.room import Room, _SnapshotTx
from engine.state import messages, park_write_modules, sessions
from test_oc_optimizer_passes import NOW, P, SOCK_AP, store  # noqa: F401


LEAD = "ses_lead1111111111"
REVIEWER = "ses_tower111111111"
AUTHOR = "ses_worker11111111"
MANAGER = "ses_mgr11111111111"
LEAD_ENV = {"OPENCODE_SESSION_ID": LEAD}


def _row(store, table, row_id):
    return dict(store.read(f"SELECT * FROM {table} WHERE id = ?", (row_id,))[0])


def _cover(store, sid, mid, kind="waiting", *, note=None, now=NOW + 10):
    return sessions.stop(
        store, caller=sid, covers=mid, kind=kind, stance_note=note,
        env={"OPENCODE_SESSION_ID": sid}, now=now,
    )


def _lead_input(store, *, covered=True, sid=LEAD):
    """Fixture setup for the parent's existing seat-input gate, not the tested child."""
    with store.write("state") as tx:
        initial, _ = messages.insert_message(
            tx, key=f"wake-proof:parent-input:{sid}", kind="steer", sender=AUTHOR,
            to=sid, body="Parent assignment", delivery="steer", now=NOW,
        )
        mid = int(initial["id"])
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_seq=1, passed_at=? WHERE id=?",
            (sid, NOW, mid),
        )
        tx.execute("UPDATE sessions SET seat_input=? WHERE id=?", (mid, sid))
    if covered:
        _cover(store, sid, mid, now=NOW + 1)
    return mid


def _deliver(store, mid, tmp_path, delivered, *, now=NOW + 20, clock=None):
    def native(sid, text, **kwargs):
        delivered.append((sid, text))
        return 200, {"id": f"native-{mid}"}

    return pass_one(
        store, mid, halt_lock_path=tmp_path / "no-halt.lock",
        opencode_prompt=native,
        capture_self_witness=lambda _pid: {"pid": 4242, "pid_start": 99001, "boot_id": "private-boot"},
        catalog={"providers": {}}, clock=clock or (lambda: now),
    )


def _pending_everywhere(store, ring_id, now):
    ring = _row(store, "messages", ring_id)
    assert ring["state"] == "waiting" and ring["rang_on"] is None
    with store.read_snapshot() as snapshot:
        tx = _SnapshotTx(snapshot)
        assert messages.evaluate_wake(tx, ring, now=now) == (False, None, None)
        assert messages._wake_is_due(tx, ring["wake"], now) is False
        assert ring_id not in {
            row["id"] for row in messages.due_waiting_messages(tx, [ring["to"]], now=now)
        }
    recovery = Room(store, clock=lambda: now).recovery_work(LEAD)
    assert recovery["ok"] and recovery["data"]["status"] == "none"


def _resume(store, socket=SOCK_AP):
    result = oc_optimizer.resume_seat(
        REVIEWER, socket, program=P, mode="tower", store=store, env=LEAD_ENV,
    )
    assert result["ok"]
    return int(result["message_id"]), int(result["ring_id"])


def _answer_round(store, mid, number, tmp_path, delivered):
    ask, _ = Mail(store).send(
        kind="ask", to=AUTHOR, key=f"wake-proof:ask:{number}", body="Check the current source.",
        env={"OPENCODE_SESSION_ID": REVIEWER}, now=NOW + 30 + number,
    )
    assert _deliver(store, ask["id"], tmp_path, delivered)["outcome"] == "passed"
    answer, _ = Mail(store).send(
        kind="answer", reply_to=ask["id"], key=f"wake-proof:answer:{number}",
        body="The checked source matches.", env={"OPENCODE_SESSION_ID": AUTHOR},
        now=NOW + 40 + number,
    )
    assert answer["reply_to"] == ask["id"]
    assert _deliver(store, answer["id"], tmp_path, delivered)["outcome"] == "passed"
    return int(answer["id"])


@pytest.mark.parametrize("outcome", ["done", "partial", "failed", "halted", "handoff"])
def test_launch_ring_survives_two_waiting_answers_and_one_outcome(store, tmp_path, outcome):
    """P1/P2: [ap:LF43GY], [ap:IILZEM] and the monotonic [ap:KKS98C] control."""
    _lead_input(store)
    delivered = []
    mid, rid = _resume(store)
    assert _deliver(store, mid, tmp_path, delivered)["outcome"] == "passed"
    for number in (1, 2):
        _cover(store, REVIEWER, mid)
        _pending_everywhere(store, rid, NOW + 25)
        before = len(delivered)
        attempt = _deliver(store, rid, tmp_path, delivered)
        assert attempt["claimed"] is False and attempt["reason"] == "wake_not_due"
        assert len(delivered) == before
        mid = _answer_round(store, mid, number, tmp_path, delivered)
    note = f"[ap:SOCK01] flight: {outcome}"
    _cover(store, REVIEWER, mid, outcome, note=note, now=NOW + 60)
    assert _deliver(store, rid, tmp_path, delivered, now=NOW + 61)["outcome"] == "passed"
    text = delivered[-1][1]
    assert f"(rang_on: covered:{outcome})" in text and f"stop_note: {note}" in text
    count = len(delivered)
    assert _deliver(store, rid, tmp_path, delivered)["claimed"] is False
    assert len(delivered) == count
    assert _row(store, "messages", rid)["rang_on"] == f"covered:{outcome}"


def _close(store, sid):
    with store.write(park_write_modules()) as tx:
        sessions.mark_stopped(
            tx, session=sid, cause="act", by=LEAD, env=LEAD_ENV,
            explicit_close=True, now=NOW + 50,
        )


def test_resume_enqueue_and_passing_cannot_spend_the_previous_administrative_close(store, tmp_path):
    """Rev 3: real producer and claims before admission; the accepted old input still closes."""
    _lead_input(store)
    delivered = []
    old_mid, old_ring = _resume(store, "[ap:OLD001]")
    assert _deliver(store, old_mid, tmp_path, delivered)["outcome"] == "passed"
    _cover(store, REVIEWER, old_mid)
    before = _row(store, "sessions", REVIEWER)
    _close(store, REVIEWER)
    stopped = _row(store, "sessions", REVIEWER)
    assert stopped["explicit_closed"] == 1 and sessions.ended_by_act(stopped)
    for field in ("covered_seq", "stop_kind", "stopped_at", "stop_note"):
        assert stopped[field] == before[field]
    assert _deliver(store, old_ring, tmp_path, delivered)["outcome"] == "passed"
    assert "(rang_on: closed)" in delivered[-1][1] and "stop_note:" not in delivered[-1][1]
    _cover(store, LEAD, old_ring)

    # This is the real producer, not a fixture that resumes before arming the watch.
    mid, rid = _resume(store, "[ap:NEW001]")
    assert _row(store, "messages", mid)["state"] == "waiting"
    assert sessions.ended_by_act(_row(store, "sessions", REVIEWER))
    _pending_everywhere(store, rid, NOW + 52)
    assert _deliver(store, rid, tmp_path, delivered)["claimed"] is False
    claim_interleavings = []

    def between_claim_and_mark():
        child = _row(store, "messages", mid)
        if child["state"] == "passing" and sessions.ended_by_act(_row(store, "sessions", REVIEWER)):
            assert child["passed_to"] == REVIEWER and child["passed_seq"] is None
            assert sessions.ended_by_act(_row(store, "sessions", REVIEWER))
            _pending_everywhere(store, rid, NOW + 53)
            attempt = _deliver(store, rid, tmp_path, delivered, now=NOW + 53)
            assert attempt["claimed"] is False and attempt["reason"] == "wake_not_due"
            claim_interleavings.append(child["id"])
        return NOW + 54

    assert _deliver(
        store, mid, tmp_path, delivered, clock=between_claim_and_mark,
    )["outcome"] == "passed"
    assert claim_interleavings == [mid]
    running = _row(store, "sessions", REVIEWER)
    assert running["explicit_closed"] == 1 and not sessions.ended_by_act(running)
    assert _row(store, "messages", mid)["passed_seq"] is not None
    _cover(store, REVIEWER, mid)
    _pending_everywhere(store, rid, NOW + 55)
    answer = _answer_round(store, mid, 3, tmp_path, delivered)
    _cover(store, REVIEWER, answer, "done", note="[ap:NEW001] flight: cleared", now=NOW + 60)
    assert _deliver(store, rid, tmp_path, delivered, now=NOW + 61)["outcome"] == "passed"
    assert "(rang_on: covered:done)" in delivered[-1][1]
    assert "stop_note: [ap:NEW001] flight: cleared" in delivered[-1][1]
    _cover(store, LEAD, rid)

    # A new, genuinely closed accepted input still exits without a covering stop.
    accepted, close_ring = _resume(store, "[ap:END001]")
    assert _deliver(store, accepted, tmp_path, delivered)["outcome"] == "passed"
    _close(store, REVIEWER)
    assert _deliver(store, close_ring, tmp_path, delivered)["outcome"] == "passed"
    assert _row(store, "messages", close_ring)["rang_on"] == "closed"


@pytest.mark.parametrize("arm_after_waiting", [False, True])
def test_manager_ring_on_a_continuing_conductor_waits_for_outcome(store, tmp_path, arm_after_waiting):
    """P4: [ap:5DJH9A], where Manager M-32862 used to spend on the first pause."""
    _lead_input(store, sid=MANAGER)
    mid = _lead_input(store, covered=arm_after_waiting)
    delivered = []
    ring = oc_ring.ring_on(store, mid, env={"OPENCODE_SESSION_ID": MANAGER})
    if not arm_after_waiting:
        _cover(store, LEAD, mid)
    rid = int(ring["id"])
    with store.read_snapshot() as snapshot:
        tx = _SnapshotTx(snapshot)
        assert messages.evaluate_wake(tx, _row(store, "messages", rid), now=NOW + 2) == (False, None, None)
    assert _deliver(store, rid, tmp_path, delivered)["claimed"] is False
    later, _ = Mail(store).send(
        kind="steer", to=LEAD, body="The worker has returned.", key="wake-proof:worker-return",
        env={"OPENCODE_SESSION_ID": AUTHOR}, now=NOW + 3,
    )
    assert _deliver(store, later["id"], tmp_path, delivered)["outcome"] == "passed"
    _cover(store, LEAD, later["id"], "partial", note="Conductor outcome", now=NOW + 4)
    assert _deliver(store, rid, tmp_path, delivered, now=NOW + 5)["outcome"] == "passed"
    assert "(rang_on: covered:partial)" in delivered[-1][1]
    assert "stop_note: Conductor outcome" in delivered[-1][1]


def test_single_round_reviewer_has_one_note_bearing_launch_ring(store, tmp_path):
    """P3: [ap:681B2I] no longer needs a terminal steer alongside its launch ring."""
    _lead_input(store)
    delivered = []
    mid, rid = _resume(store)
    assert _deliver(store, mid, tmp_path, delivered)["outcome"] == "passed"
    _cover(store, REVIEWER, mid, "done", note="[ap:SOCK01]: pass")
    assert _deliver(store, rid, tmp_path, delivered)["outcome"] == "passed"
    assert [sid for sid, _text in delivered].count(LEAD) == 1
    assert "stop_note: [ap:SOCK01]: pass" in delivered[-1][1]
    assert len(store.read("SELECT id FROM messages WHERE kind='ring' AND wake=?", (f"covered:{mid}",))) == 1
