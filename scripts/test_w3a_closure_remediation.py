"""W3-A closure remediation (Chain 1 r1, WorkOrder [ap:NQQ2YU]): WO-1..WO-10, positive and negative.

Every test runs against the real engine boundaries: ``Store.open`` on an ext4 file, the real ``Desk``, ``Mail``,
``ProgramCards``, ``Meta``, ``Room`` and ``oc_engage``; the only substitutes are the external source observations
the acceptance suite itself uses (``test_engine_docket._world``). The two immutable W3-A acceptance files
(``test_engine_docket.py``, ``test_w3a_desk_room_cli.py``) stay byte-identical to ``e92cd2d2``.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from engine.dk import DecisionConflict, Docket, StaleHolderOrRevError, UnknownAuthorityError
from engine.meta import Meta
from engine.room import Room
from engine.seats import Seats
from engine.store import Store, StoreError
import oc_engage as engage

from test_engine_docket import (
    PROGRAM, ROOT_UUID, T0, _decision, _messages, _row, _rule, _session_id, _snapshot, _world,
)
from test_oc_engage import Rooms, look as fixture_look, session, window


def _reader_room(world):
    """A strict read-only Room over the world's store, with only the external Meta source feeds supplied."""
    store = Store.reader(world.path)
    seats = Seats(store, door=world.native)
    meta = Meta(store, seats, feeds=world.feeds, clock=world.clock, snapshot=lambda: (None, []))
    return Room.over(store, seats=seats, meta=meta, door=world.native, clock=world.clock)


def _counting_events(world, kind: str) -> list:
    return [dict(row) for row in world.store.read("SELECT * FROM engine_events WHERE kind = ?", (kind,))]


# --------------------------------------------------------------------------- WO-1


def test_wo1_overrule_clears_only_the_applied_desk_revision(tmp_path, monkeypatch):
    # (a) Overruling an older Desk revision after a newer Manager answer was applied leaves everything as it was.
    with _world(tmp_path / "older", monkeypatch) as w:
        decision = w.open("A formal question", decider="dan")["id"]
        desk_card = _rule(w, "settled", decision=decision)
        w.docket.answer(decision, authority="manager", body="The newer Manager answer.", now=w.clock())
        w.docket.applied(decision, rev=2, caller_session=w.sid)
        before = _decision(w, decision)
        w.desk.record_fate(desk_card["id"], "overrule", actor_kind="dan", docket=w.docket, mail=w.mail)
        row = _decision(w, decision)
        assert (row["state"], row["closing"], row["applied_rev"]) == ("closed", "applied", 2)
        assert {key: row[key] for key in ("applied_at", "applied_by", "applied_tenure", "closed_at")} == {
            key: before[key] for key in ("applied_at", "applied_by", "applied_tenure", "closed_at")}
        assert w.docket.effective(decision)["about_rev"] == 2

    # (b) Overruling the applied Desk revision itself clears the application and reopens the decision.
    with _world(tmp_path / "applied", monkeypatch) as w:
        decision = w.open("A Desk question", decider="dan")["id"]
        desk_card = _rule(w, "settled", decision=decision)
        w.docket.applied(decision, rev=1, caller_session=w.sid)
        assert (_decision(w, decision)["state"], _decision(w, decision)["closing"]) == ("closed", "applied")
        w.desk.record_fate(desk_card["id"], "overrule", actor_kind="dan", docket=w.docket, mail=w.mail)
        row = _decision(w, decision)
        assert (row["state"], row["closing"], row["applied_rev"], row["applied_at"]) == ("open", None, None, None)
        assert w.docket.effective(decision) is None

    # (c) A program_sealed decision never reopens, even when the overruled revision was the applied one.
    with _world(tmp_path / "sealed", monkeypatch, halted=True) as w:
        decision = w.open("A sealed question", decider="dan")["id"]
        desk_card = _rule(w, "settled", decision=decision)
        w.wait(decision)
        w.pause()
        applied = w.docket.applied(decision, rev=1, caller_session=w.sid)
        assert applied["resume_owed"] is True and _decision(w, decision)["state"] == "applied"
        w.docket.close_for_seal(PROGRAM, by="dan")
        assert _decision(w, decision)["closing"] == "program_sealed"
        w.desk.record_fate(desk_card["id"], "overrule", actor_kind="dan", docket=w.docket, mail=w.mail)
        row = _decision(w, decision)
        assert (row["state"], row["closing"], row["applied_rev"]) == ("closed", "program_sealed", 1)


# --------------------------------------------------------------------------- WO-2


def test_wo2_backfilled_ruling_wait_ends_on_application_and_resume_is_paid(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch, halted=True) as w:
        parked = _rule(w, "parked", wired=False)
        w.wait(parked["id"])
        summary = w.docket.backfill_cohort(dry_run=False)
        assert summary["waits_found"] == 1 and summary["waits_created"] == 1
        decision = _row(w.store, "dk_decisions", "key=?", (f"backfill:wait:{parked['id']}",))["id"]
        assert w.cards.load(PROGRAM, strict=True)["waits"][0]["ended"] is None
        w.docket.answer(decision, authority="dan", body="Use the recorded current state.", now=w.clock())
        result = w.docket.applied(decision, rev=1, caller_session=w.sid)
        assert result["resume_paid"] is True, result.get("why")
        card = w.cards.load(PROGRAM, strict=True)
        wait = next(item for item in card["waits"] if item.get("decision") == parked["id"])
        assert wait["ended"]["why"] == "applied" and wait["ended"]["ref"] == PROGRAM
        row = _decision(w, decision)
        assert (row["state"], row["closing"]) == ("closed", "applied")
        assert row["resume_paid_at"] is not None and row["resume_paid_at"] >= row["applied_at"]
        assert card["resumed_how"] == "accepted" and result["resume_paid"] is True


# --------------------------------------------------------------------------- WO-3


def test_wo3_keyed_answer_replays_with_zero_writes_and_returns_fresh_effective(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch) as w:
        first = w.open("First decision")["id"]
        opening = w.docket.answer(first, authority="manager", body="The first answer.", key="k1", now=w.clock())
        assert opening["about_rev"] == 1 and opening["effective"]["about_rev"] == 1
        w.docket.applied(first, rev=1, caller_session=w.sid)
        tables = ("dk_decisions", "desk_ruling_fates", "msg_messages", "engine_events", "dk_counters")
        before, changes = _snapshot(w.store, tables), w.store.db.total_changes
        replay = w.docket.answer(first, authority="dan", body="A retry with a different body.", key="k1",
                                 now=w.clock())
        assert _snapshot(w.store, tables) == before
        assert w.store.db.total_changes == changes
        assert (replay["about_rev"], replay["message"]["key"], replay["effective"]["about_rev"]) == (1, "k1", 1)
        row = _decision(w, first)
        assert (row["state"], row["closing"], row["applied_rev"]) == ("closed", "applied", 1)
        assert len([m for m in _messages(w, first) if m["kind"] == "ruling"]) == 1
        assert len(_counting_events(w, "decision.answered")) == 1
        second = w.open("Second decision")["id"]
        with pytest.raises(DecisionConflict):
            w.docket.answer(second, authority="manager", body="A key that belongs elsewhere.", key="k1")
        assert not [m for m in _messages(w) if m["about"] == second]
        fresh = w.docket.answer(second, authority="manager", body="A fresh answer.", key="k2")
        assert fresh["about_rev"] == 1 and fresh["effective"]["about_rev"] == 1


# --------------------------------------------------------------------------- WO-4


def test_wo4_card_is_selected_and_validated_inside_the_answer_transaction(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch) as w:
        first_card, second_card = _rule(w, "to-dan"), _rule(w, "to-dan")
        first = _row(w.store, "desk_rulings", "ruling_id=?", (first_card["id"],))["decision_id"]
        second = _row(w.store, "desk_rulings", "ruling_id=?", (second_card["id"],))["decision_id"]
        assert first != second
        assert not hasattr(Docket, "_open_card_rids"), "Pre-TX card discovery must be gone"
        tables = ("desk_rulings", "desk_ruling_fates", "msg_messages", "dk_decisions")
        before = _snapshot(w.store, tables)
        with pytest.raises(DecisionConflict):
            w.docket.answer(first, authority="dan", body="The wrong card.", card_ruling_id=second_card["id"],
                            actor_ref="A fixture terminal")
        assert _snapshot(w.store, tables) == before
        assert _row(w.store, "desk_rulings", "ruling_id=?", (second_card["id"],))["state"] == "active"

        answered = w.docket.answer(first, authority="dan", body="The right card.", card_ruling_id=first_card["id"],
                                   actor_ref="A fixture terminal")
        assert _row(w.store, "desk_rulings", "ruling_id=?", (first_card["id"],))["state"] == "answered"
        assert answered["message"]["about"] == first
        # A card committed immediately before the answer is discovered by the implicitly selected card set.
        implicit = w.docket.answer(second, authority="dan", body="The implicit card.", actor_ref="A fixture terminal")
        assert _row(w.store, "desk_rulings", "ruling_id=?", (second_card["id"],))["state"] == "answered"
        assert implicit["message"]["about"] == second


# --------------------------------------------------------------------------- WO-5


def test_wo5_sealed_programs_are_filtered_before_the_handover_cap(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch, halted=True) as w:
        opened = w.open("A question opened during tenure four")["id"]
        sealed = [SimpleNamespace(handle=f"[ap:AAA{i:04d}]", status="sealed", lifecycle={"sealed": True},
                                  conductor={"number": 1}) for i in range(100)]
        monkeypatch.setattr(w.meta, "programs", lambda: [*sealed, w.meta.program(PROGRAM, index_only=True)])
        w.docket.step(w.clock())
        watermarks = [row["program"] for row in w.store.read("SELECT program FROM dk_handover_watermarks")]
        assert watermarks == [PROGRAM], "sealed programs must be filtered before the cap, and never watermarked"
        w.bind(5)
        w.clock.now += 60
        w.docket.step(w.clock())
        notices = [m for m in _messages(w) if m["key"].startswith("handover:program:")]
        assert [m["key"] for m in notices] == [f"handover:program:{PROGRAM}:5"]
        assert opened in notices[0]["body"]


def test_wo5_debt_cursor_carries_the_reminder_to_row_101(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch, halted=True) as w:
        applied_at = T0 + 10
        with w.store.write("dk") as tx:
            for n in range(1, 102):
                tx.execute(
                    "INSERT INTO dk_decisions(id, seq, program, asker, decider, state, applied_rev, applied_at, "
                    "applied_by, applied_tenure, resume_owed, resume_owed_at, opened_at, version) "
                    "VALUES (?, ?, ?, ?, 'desk', 'applied', 1, ?, ?, 4, 1, ?, ?, 1)",
                    (f"D-{n}", n, PROGRAM, f"program:{PROGRAM}", applied_at, w.sid, applied_at, T0 - 100))
        monkeypatch.setattr(w.meta, "programs", lambda: [w.meta.program(PROGRAM, index_only=True)])
        w.clock.now = applied_at + 3700
        w.docket.step(w.clock())
        keys = {m["key"] for m in _messages(w)}
        assert "resume-reminder:D-1" in keys
        assert "resume-reminder:D-101" not in keys and "resume-review:D-101" not in keys
        w.docket.step(w.clock())
        keys = {m["key"] for m in _messages(w)}
        assert "resume-reminder:D-101" in keys and "resume-review:D-101" in keys
        assert all(f"resume-reminder:D-{n}" in keys for n in range(1, 102))


# --------------------------------------------------------------------------- WO-6


def test_wo6_standalone_session_asker_matches_native_id(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch) as w:
        standalone = w.docket.open(asker=f"session:{w.sid}", decider="dan", key="A standalone question",
                                   now=w.clock())
        w.docket.answer(standalone["id"], authority="manager", body="The answer.", now=w.clock())
        with pytest.raises(StaleHolderOrRevError):
            w.docket.applied(standalone["id"], rev=1, caller_session=_session_id("claude", 99))
        assert _decision(w, standalone["id"])["state"] == "open"
        applied = w.docket.applied(standalone["id"], rev=1, caller_session=w.sid)
        assert (applied["decision"]["state"], applied["decision"]["closing"]) == ("closed", "applied")

        role_docket = Docket(w.store, mail=w.mail, desk=w.desk,
                             holds_fn=lambda scope, session=None, fresh=True: {"ok": None, "refusal": "unread"})
        role = role_docket.open(asker="role:primary", decider="primary", key="A role question", now=w.clock())
        role_docket.answer(role["id"], authority="dan", body="An answer for the role.", now=w.clock())
        with pytest.raises(UnknownAuthorityError):
            role_docket.applied(role["id"], rev=1, caller_session=w.sid)
        role_docket.holds_fn = lambda scope, session=None, fresh=True: {"ok": False, "refusal": "not holder"}
        with pytest.raises(StaleHolderOrRevError):
            role_docket.applied(role["id"], rev=1, caller_session=w.sid)


# --------------------------------------------------------------------------- WO-7


def test_wo7_closed_restatement_finishes_the_interrupted_card_wait(tmp_path, monkeypatch):
    with _world(tmp_path, monkeypatch, halted=True) as w:
        first, second = w.open("First wait")["id"], w.open("Second wait")["id"]
        w.wait(first)
        w.wait(second, another=True)
        w.docket.answer(first, authority="dan", body="The first answer.", now=w.clock())
        w.docket.answer(second, authority="dan", body="The second answer.", now=w.clock())
        real_end = w.docket._end_card_wait

        def interrupted(program, did, t, caller):
            if did == first:
                raise StoreError("The injected card-wait interruption")
            return real_end(program, did, t, caller)

        monkeypatch.setattr(w.docket, "_end_card_wait", interrupted)
        with pytest.raises(StoreError, match="injected card-wait"):
            w.docket.applied(first, rev=1, caller_session=w.sid)
        row = _decision(w, first)
        assert (row["state"], row["closing"]) == ("closed", "applied")
        waits = {item["decision"]: item for item in w.cards.load(PROGRAM, strict=True)["waits"]}
        assert waits[first]["ended"] is None
        events = _counting_events(w, "decision.applied")
        monkeypatch.setattr(w.docket, "_end_card_wait", real_end)
        restated = w.docket.applied(first, rev=1, caller_session=w.sid)
        assert restated["restatement"] is True
        assert _counting_events(w, "decision.applied") == events
        waits = {item["decision"]: item for item in w.cards.load(PROGRAM, strict=True)["waits"]}
        assert waits[first]["ended"]["why"] == "applied"
        paid = w.docket.applied(second, rev=1, caller_session=w.sid)
        assert paid["resume_paid"] is True, paid.get("why")
        assert _decision(w, second)["resume_paid_at"] is not None
        assert w.cards.load(PROGRAM, strict=True)["resumed_how"] == "accepted"


# --------------------------------------------------------------------------- WO-8


def _stale_look():
    return fixture_look(card={"parts": {"purpose": None, "result": None,
                                       "owed": {"at": T0, "by": "A fixture author",
                                                "items": ["Dan: A deliberately stale prose question."]}},
                              "source": "workflowy", "error": None})


def test_wo8_unreadable_store_fails_closed_unknown_coverage(tmp_path, monkeypatch):
    import engine.room as room_module

    def corrupt(cls, *args, **kwargs):
        raise StoreError("the engine store is corrupt")

    monkeypatch.setattr(room_module.Room, "open", classmethod(corrupt))
    win = window()
    win.room = {"ok": True, "tokens": {}}
    card = engage.build_card(_stale_look(), win, rooms=Rooms(), questions=lambda uuid: [], view=None)
    assert card["state"]["word"] == "unknown"
    assert "unknown_coverage" in card["state"]["text"] and "corrupt" in card["state"]["text"]
    assert "deliberately stale" not in card["state"]["text"]


def test_wo8_missing_store_fails_closed_and_fake_reader_stays_silent(tmp_path, monkeypatch):
    # Conftest points OC_ENGINE_DIR at a folder with no store: a literal missing store must fail closed now.
    win = window()
    win.room = {"ok": True, "tokens": {}}
    missing = engage.build_card(_stale_look(), win, rooms=Rooms(), questions=lambda uuid: [], view=None)
    assert missing["state"]["word"] == "unknown"
    assert "unknown_coverage" in missing["state"]["text"] and "no engine store" in missing["state"]["text"]
    assert "deliberately stale" not in missing["state"]["text"]
    # The offline fake reader (no .decisions) is still the one silent stub the fixture relies on.
    stub = window()
    silent = engage.build_card(_stale_look(), stub, rooms=Rooms(), questions=lambda uuid: [], view=None)
    assert silent["state"]["word"] == "running"


# --------------------------------------------------------------------------- WO-9


def test_wo9_formal_decision_leads_quick_halt_prose(tmp_path, monkeypatch):
    import oc_view_research

    monkeypatch.setattr(oc_view_research, "company_facing", lambda *args: False)
    with _world(tmp_path, monkeypatch, kind="quick", halted=True) as w:
        decision = w.open("A formal quick question", decider="dan")["id"]
        room = _reader_room(w)
        try:
            look = fixture_look(handle=PROGRAM, ap=PROGRAM, uuid=ROOT_UUID, kind="quick", job="[ap:JOB001]",
                                rows=deepcopy(w.records.roots[PROGRAM]["registry"]),
                                quick_state={"state": "halted", "question": "Old prose"})
            win = window(session(w.sid, f"{PROGRAM}-004 · Acceptance program", program=PROGRAM),
                         status={w.sid: "idle"})
            win.room["room"] = room
            card = engage.build_card(deepcopy(look), win, rooms=Rooms(), questions=lambda uuid: [],
                                     view=room.program(PROGRAM, sessions=True))
            assert card["state"]["word"] == "waiting"
            assert decision in card["state"]["question"] and "Old prose" not in card["state"]["question"]
            w.docket.close(decision, closing="moot", by="manager")
            fallback = engage.build_card(deepcopy(look), win, rooms=Rooms(), questions=lambda uuid: [],
                                         view=room.program(PROGRAM, sessions=True))
            assert fallback["state"]["question"] == "Old prose"
        finally:
            room.store.close()


# --------------------------------------------------------------------------- WO-10


def test_wo10_linked_card_question_surfaces_in_engage_state(tmp_path, monkeypatch):
    import oc_view_research

    monkeypatch.setattr(oc_view_research, "company_facing", lambda *args: False)
    with _world(tmp_path, monkeypatch, halted=True) as w:
        desk_card = _rule(w, "to-dan")
        decision = _row(w.store, "desk_rulings", "ruling_id=?", (desk_card["id"],))["decision_id"]
        room = _reader_room(w)
        try:
            parts = {key: w.cards.load(PROGRAM, strict=True).get(key) for key in ("purpose", "result", "owed")}
            look = fixture_look(handle=PROGRAM, ap=PROGRAM, uuid=ROOT_UUID,
                                rows=deepcopy(w.records.roots[PROGRAM]["registry"]),
                                card={"parts": parts, "source": "workflowy", "error": None})
            win = window(session(w.sid, f"{PROGRAM}-004 · Acceptance program", program=PROGRAM),
                         status={w.sid: "idle"})
            win.room["room"] = room
            card = engage.build_card(deepcopy(look), win, rooms=Rooms(), questions=lambda uuid: [],
                                     view=room.program(PROGRAM, sessions=True))
            question = card["state"]["question"]
            assert question and decision in question and "decider dan" in question
            assert "Which state is authoritative?" in question
            assert set(card) == {
                "handle", "uuid", "title", "kind", "root", "sealed", "conductor", "workers", "workers_more",
                "workers_unknown", "card", "job", "company_facing", "state", "asked", "asked_error", "moves",
            }
        finally:
            room.store.close()
