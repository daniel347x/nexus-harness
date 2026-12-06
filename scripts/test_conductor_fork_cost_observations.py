"""Ledger [ap:SM7WLR] U2U3-L11 · a fork's real cost reaches returns.jsonl ([ap:1AJIEE] §§6.3, 6.5, 6.11; T7 §9.3).

Every case runs the real fork lane (``ForkLane.step_action`` through U2's action child ``return_actions.run``), the real
engine store and Door, U2's real episode custody and U1's real ``observe_return`` appending the program's
``returns.jsonl``; only the native fork, the usage-ledger join and Workflowy are controlled boundaries.

1. A retried fork (attempt 1 fails, attempt 2 lands its page) publishes both attempts' paid-call ids in one record.
2. A base fallback (both attempts fail) publishes every attempt's cost beside the base's own handling; an unavailable
   join stays a named gap, never a zero.
3. An adopted manual fork's record says ``entry: manual`` and keeps the lane-2 first look's base input beside the
   fork's own session and calls: one return, never relabelled an automatic lane-3 fork.
4. A hand-back whose Door send landed before the child stopped is reconciled on the restarted child from the Door's
   receipt, and its record names the base session and its input; nothing is resent.
"""
from __future__ import annotations

import json

import pytest

import oc_seat
from engine.switchboard import actions, return_actions
from test_conductor_bookkeeping_forms import run_block
from test_conductor_fork_manual_retry_and_doors import _deliver_lane2, file_env  # noqa: F401
from test_oc_seat_conductor_fork import CON, PROGRAM, RET, conducting, fork  # noqa: F401
from test_switchboard_conductor_forks import (  # noqa: F401
    BASE, env, fork_page, fork_rows, land, qualify, run_child)


def published(path) -> list[dict]:
    return [json.loads(line) for line in open(path, encoding="utf-8")] if path.exists() else []


def records_of(tmp_path, rid) -> list[dict]:
    return [r for r in published(tmp_path / "returns.jsonl") if r["return_id"] == rid]


def calls_from(monkeypatch, env, calls: dict) -> None:
    """The usage-ledger join as the test plays it: a session's paid-call ids, or None (not there yet: a gap)."""
    monkeypatch.setattr(env.F, "FORK_CALLS", lambda session: calls.get(session))


def test_a_retried_fork_publishes_both_attempts_call_ids_in_one_record(env, monkeypatch, tmp_path):
    calls_from(monkeypatch, env, {"cc-fork-1": ["call-1a", "call-1b"], "cc-fork-2": ["call-2a"]})
    _, rid = qualify(env, "ses_l11a")
    row, = fork_rows(env)
    run_child(env, row["id"])                                   # attempt 1 launched
    env.native.fails("cc-fork-1")
    run_child(env, row["id"])                                   # attempt 1 failed: the one automatic retry
    assert [a["id"] for a in env.native.launched] == ["cc-fork-1", "cc-fork-2"]
    land(env, row["id"], "[ap:L11PGA]", run=run_block(producer={"kind": "fork", "session": "cc-fork-2",
                                                                "conductor_number": 3, "base_session": BASE}))
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:L11PGA]"]

    record = records_of(tmp_path, rid)[-1]
    assert record["handler"] == "fork" and record["fork_session"] == "cc-fork-2" and record["base_session"] == BASE
    assert record["fork_call_ids"] == ["call-1a", "call-1b", "call-2a"]        # every attempt, not only the winner
    assert [(a["attempt"], a["session"], a.get("outcome"), a.get("call_ids")) for a in record["fork_attempts"]] == [
        (1, "cc-fork-1", "failed", ["call-1a", "call-1b"]), (2, "cc-fork-2", "page", ["call-2a"])]
    assert record["entry"] == "automatic" and "fork_call_ids_gap" not in record
    assert {r["return_id"] for r in published(tmp_path / "returns.jsonl")} == {rid}   # a retry is no worker return


@pytest.mark.parametrize("second", [["call-2a", "call-2b"], None], ids=["both-joined", "second-join-missing"])
def test_a_base_fallback_publishes_its_attempts_costs(env, monkeypatch, tmp_path, second):
    calls_from(monkeypatch, env, {"cc-fork-1": ["call-1a"], "cc-fork-2": second})
    _, rid = qualify(env, "ses_l11b")
    row, = fork_rows(env)
    run_child(env, row["id"])
    env.native.fails("cc-fork-1")
    run_child(env, row["id"])
    env.native.fails("cc-fork-2")
    sent = len(env.adapter.sent)
    run_child(env, row["id"])                                   # both failed: the base handles it
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and done["evidence"]["phase"] == "handed_back"
    assert len(env.adapter.sent) == sent + 1 and env.adapter.sent[-1][0] == BASE

    record = records_of(tmp_path, rid)[-1]
    assert record["handler"] == "Conductor" and record["base_session"] == BASE and record["input_id"]
    assert record["entry"] == "automatic"
    assert [(a["attempt"], a["session"], a.get("outcome")) for a in record["fork_attempts"]] == [
        (1, "cc-fork-1", "failed"), (2, "cc-fork-2", "failed")]
    if second:
        assert record["fork_call_ids"] == ["call-1a", "call-2a", "call-2b"]
        assert "fork_call_ids_gap" not in record
    else:                                                        # the missing join is a named gap, never a zero
        assert record["fork_call_ids"] == ["call-1a"]
        assert "call_ids" not in record["fork_attempts"][1] and record["fork_attempts"][1]["call_ids_gap"]
        assert "attempt 2" in record["fork_call_ids_gap"] and "never zero" in record["fork_call_ids_gap"]
    assert {r["return_id"] for r in published(tmp_path / "returns.jsonl")} == {rid}


def test_a_manual_fork_record_says_entry_manual_beside_its_first_look(conducting, file_env, monkeypatch, tmp_path):
    env = file_env
    calls = {}
    calls_from(monkeypatch, env, calls)
    rid, lane2 = _deliver_lane2(env, "ses_l11m", base_session=CON, monkeypatch=monkeypatch)
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    started = fork(conducting, RET)                             # the base's own fork --self, the real manual door
    row, = fork_rows(env, PROGRAM)
    assert row["evidence"]["entry"] == "manual"
    run_child(env, row["id"])                                   # manual attempt 1 is running
    calls[started.eid] = ["call-m1", "call-m2"]
    run = run_block(program=PROGRAM, producer={"kind": "fork", "session": started.eid, "conductor_number": 7,
                                               "base_session": CON})
    env.notes["[ap:L11MPG]"] = fork_page(row["id"], attempt=1, returns=[rid], run=run)
    env.native.lands(started.eid, "[ap:L11MPG]")
    run_child(env, row["id"])
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "done"

    rows = records_of(tmp_path, rid)
    assert rows[0]["handler"] == "Conductor" and rows[0]["input_id"] == lane2["input_id"]   # lane 2's first look
    record = rows[-1]
    assert record["handler"] == "fork" and record["entry"] == "manual"
    assert record["fork_session"] == started.eid and record["fork_call_ids"] == ["call-m1", "call-m2"]
    assert record["input_id"] == lane2["input_id"] and record["first_look_input_id"] == lane2["input_id"]
    assert record["base_session"] == CON
    assert {r["return_id"] for r in published(tmp_path / "returns.jsonl")} == {rid}   # one return, never two


def test_a_hand_back_resumed_after_a_restart_names_the_base_session(env, monkeypatch, tmp_path):
    calls_from(monkeypatch, env, {"cc-fork-1": ["call-1a"], "cc-fork-2": ["call-2a"]})
    _, rid = qualify(env, "ses_l11r")
    row, = fork_rows(env)
    run_child(env, row["id"])
    env.native.fails("cc-fork-1")
    run_child(env, row["id"])
    env.native.fails("cc-fork-2")
    sent = len(env.adapter.sent)

    def stops_after_the_send(store, door, wake_row, session, text, *, label="Switchboard", now=None):
        door.send(session, text, key=wake_row["key"], label=label)
        raise RuntimeError("the child stopped after the Door's send, before the wake row took its receipt")

    with monkeypatch.context() as m:
        m.setattr(actions, "wake", stops_after_the_send)
        run_child(env, row["id"])                               # the hand-back reached the base; its row did not
    key = actions.key_of("wake", None, rule=f"fork:{row['id']}:transfer")
    wake_row = env.store.read("SELECT state FROM sb_actions WHERE key=?", (key,))
    assert wake_row and wake_row[0]["state"] == "intended"
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "intended"
    door_receipt = env.sb.seats.door.receipt(key)
    assert door_receipt.state == "delivered" and door_receipt.session == BASE and door_receipt.message_id
    assert len(env.adapter.sent) == sent + 1

    run_child(env, row["id"])                                   # the restarted child reconciles the Door's receipt
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and done["evidence"]["phase"] == "handed_back"
    assert len(env.adapter.sent) == sent + 1                    # nothing resent
    record = records_of(tmp_path, rid)[-1]
    assert record["handler"] == "Conductor" and record["base_session"] == BASE
    assert record["input_id"] == door_receipt.message_id
    assert record["fork_call_ids"] == ["call-1a", "call-2a"]
