"""Targeted Destination 2 tests for scripts/oc_engage.py (U9-P1).

Verifies Room-only program/conductor/worker/card/owed/ask reads, zero quick_state, zero decider='Dan',
zero --no-chinese, zero Docket, and visible failure on Room errors.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import oc_engage as engage


class FakeRoom:
    def __init__(self, *, programs=None, sessions=None, cards=None, owed=None, reports=None, messages=None, answers=None, error=None):
        self._programs = programs or {}
        self._sessions = sessions or []
        self._cards = cards or {}
        self._owed = owed or []
        self._reports = reports or []
        self._messages = messages or []
        self._answers = answers or {}
        self._error = error

    def program(self, handle, *, live=True):
        if self._error:
            return {"ok": False, "error": self._error}
        if handle not in self._programs:
            return {"ok": False, "error": {"code": "not_found", "message": f"missing {handle}"}}
        return {"ok": True, "data": dict(self._programs[handle])}

    def program_kind(self, handle):
        if self._error:
            return {"ok": False, "error": self._error}
        p = self._programs.get(handle)
        if not p:
            return {"ok": False, "error": {"code": "no_program", "message": "missing"}}
        if p.get("kind") is None:
            return {"ok": False, "error": {"code": "not_recorded", "message": "not recorded"}}
        return {"ok": True, "data": {"program": handle, "kind": p["kind"]}}

    def seat(self, seat):
        if self._error:
            return {"ok": False, "error": self._error}
        for p in self._programs.values():
            if f"program:{p['id']}" == seat and p.get("lead"):
                ls = p.get("lead_state") or {}
                return {
                    "ok": True,
                    "data": {
                        "seat": seat,
                        "status": "held",
                        "holder": p["lead"],
                        "seat_number": ls.get("seat_number"),
                        "engine": ls.get("engine"),
                    },
                }
        return {"ok": True, "data": {"seat": seat, "status": "no_holder", "holder": None}}

    def recipient_disposition(self, target, *, delivery="steer", live=True):
        if self._error:
            return {"ok": False, "error": self._error}
        if target.startswith("program:"):
            ap = target[len("program:") :]
            p = self._programs.get(ap)
            if p is None:
                return {"ok": False, "error": {"code": "not_found", "message": f"missing {ap}"}}
            ls = p.get("lead_state") or None
            lead = p.get("lead")
            if p.get("lifecycle") == "sealed":
                disp = "program_sealed"
            elif not lead:
                disp = "no_holder"
            elif isinstance(ls, dict) and ls.get("purge_state") == "purged":
                disp = "target_deleted"
            elif isinstance(ls, dict) and ls.get("live_state") == "stopped":
                disp = "stopped"
            else:
                disp = "deliverable"
            return {
                "ok": True,
                "data": {
                    "target": target,
                    "target_kind": "program",
                    "delivery": delivery,
                    "disposition": disp,
                    "blocking_state": None,
                    "deliverable_now": disp == "deliverable",
                    "action_needed": "none" if disp == "deliverable" else "resume_required",
                    "program": ap,
                    "program_lifecycle": p.get("lifecycle"),
                    "holder": lead,
                    "holder_state": dict(ls) if isinstance(ls, dict) else None,
                    "scheduled_period_s": None,
                    "advisories": [],
                },
            }
        for s in self._sessions:
            if s.get("id") == target:
                if s.get("purge_state") == "purged":
                    disp = "target_deleted"
                elif s.get("live_state") == "stopped":
                    disp = "stopped"
                else:
                    disp = "deliverable"
                return {
                    "ok": True,
                    "data": {
                        "target": target,
                        "target_kind": "session",
                        "delivery": delivery,
                        "disposition": disp,
                        "blocking_state": None,
                        "deliverable_now": disp == "deliverable",
                        "action_needed": "none" if disp == "deliverable" else "wake",
                        "program": s.get("program"),
                        "program_lifecycle": None,
                        "holder": target,
                        "holder_state": dict(s),
                        "scheduled_period_s": None,
                        "advisories": [],
                    },
                }
        return {"ok": False, "error": {"code": "not_found", "message": f"missing {target}"}}

    def running_sessions(self, *, program=None, live=True):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": [s for s in self._sessions if program is None or s.get("program") == program]}

    def card(self, program):
        if self._error:
            return {"ok": False, "error": self._error}
        if program not in self._cards:
            return {"ok": False, "error": {"code": "not_found", "message": "no card"}}
        return {"ok": True, "data": dict(self._cards[program])}

    def owed(self, *, program=None, state=None, limit=200):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": list(self._owed)}

    def reports(self, *, program=None, include_briefs=False, limit=200):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": list(self._reports)}

    def messages(self, *, to=None, kind=None, newest=False, limit=5):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": [m for m in self._messages if (to is None or m.get("to") == to) and (kind is None or m.get("kind") == kind)]}

    def active_answer_for(self, mid):
        if self._error:
            return {"ok": False, "error": self._error}
        if mid not in self._answers:
            msg = f"no answer for ask M-{mid}"
            return {
                "ok": False,
                "code": "not_found",
                "message": msg,
                "error": {"code": "not_found", "message": msg},
            }
        return {"ok": True, "data": self._answers[mid]}

    def resolve_boom_program(self, handle):
        return {"ok": False, "error": {"code": "not_found", "message": "not registered"}}


def test_oc_engage_has_no_legacy_readers_or_no_chinese():
    src = Path(engage.__file__).read_text(encoding="utf-8")
    for bad in ("acting_conductor", "_open_decisions", "context_reading", "oc_meta", "oc_seal_status", "CardsNotMigrated", "quick_state", "--no-chinese"):
        assert bad not in src


def test_engage_reads_room_state_asks_and_never_fabricates_dan_decider(capsys):
    prog = {
        "id": "[ap:T9Z3NQ]",
        "title": "Destination 2",
        "kind": "full",
        "lifecycle": "open",
        "shows": "waiting (requires action)",
        "stance": "halted",
        "excluded_families": ["deepseek"],
        "lead": "cc-lead-1",
        "lead_state": {
            "id": "cc-lead-1",
            "engine": "claude",
            "seat_number": 45,
            "shows": "waiting (requires action)",
            "model": "anthropic/claude-opus-5-5",
            "context_tokens": 100_000,
            "context_window": 200_000,
            "context_target": 0.75,
        },
    }
    worker = {
        "id": "agy-w1",
        "engine": "antigravity",
        "program": "[ap:T9Z3NQ]",
        "socket": "[ap:NEJ0R3]",
        "role": "quick_worker",
        "shows": "no prompt open",
        "started_at": 1000.0,
        "context_tokens": 50_000,
        "context_window": 500_000,
        "context_target": 0.9,
    }
    # Owed item with NO actor recorded -> MUST read "not recorded", NEVER "Dan"!
    owed = [{"state": "open", "actor": None, "text": "Approve architecture delta"}]
    msgs = [{"id": 77, "to": "program:[ap:T9Z3NQ]", "kind": "ask", "state": "waiting", "sender": "cc-mgr", "created_at": 500.0, "body": "Status?"}]
    answers = {77: {"id": 78, "state": "passed"}}
    room = FakeRoom(
        programs={"[ap:T9Z3NQ]": prog},
        sessions=[prog["lead_state"], worker],
        cards={"[ap:T9Z3NQ]": {"purpose_text": "First-class state only"}},
        owed=owed,
        messages=msgs,
        answers=answers,
    )

    rc = engage.main(["[ap:T9Z3NQ]", "--json"], room=room)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    card = payload[0]
    assert card["state"]["word"] == "waiting"
    assert card["state"]["owner"] == "not recorded"
    assert "Dan" not in card["state"]["text"]
    assert len(card["asks"]) == 1
    assert card["asks"][0]["active_answer"]["id"] == 78
    assert card["excluded_families"] == ["deepseek"]
    boom_move = next(m for m in card["moves"] if m["move"] == "boom")
    assert "--no-chinese" not in boom_move["command"]
    assert len(card["workers"]) == 1 and card["workers"][0]["session"] == "agy-w1" and card["workers"][0]["askable"] is True


def test_engage_fails_visibly_on_room_error():
    room = FakeRoom(error={"code": "store_unreadable", "message": "corrupt store"})
    with pytest.raises(RuntimeError, match="Room.program failed"):
        engage.read_program(room, "[ap:T9Z3NQ]")


@pytest.mark.parametrize("shows", ["prompt open", "running"])
def test_busy_workers_are_askable_at_the_next_native_pause(shows):
    workers, remaining = engage.workers_of({
        "program": {"lead": "lead"},
        "open_sessions": [{
            "id": "busy-worker", "engine": "antigravity", "shows": shows,
            "started_at": 1000.0, "context_tokens": 100, "context_window": 1000,
            "context_target": 0.9,
        }],
    })
    assert remaining == 0
    assert workers[0]["askable"] is True
    assert "turn closes" not in workers[0]["why"]


def test_engagement_guidance_does_not_teach_queued_asks():
    source = Path(engage.__file__).read_text(encoding="utf-8")
    assert "queues for delivery after its turn closes" not in source


@pytest.mark.parametrize(
    "lifecycle,move,expected,retired",
    [
        ("open", "resume", "--variant ‹level›", "--authority-file"),
        ("open", "follow-up", "--variant ‹level›", "--authority-file"),
        ("open", "boom", 'room program-meta set "[ap:T9Z3NQ]" --exclusions', "room exclusions set"),
        ("sealed", "reopen", 'room reopen "[ap:T9Z3NQ]"', "--reopen"),
        ("open", "new", "--exclusions ‹families›", "--purpose-file"),
    ],
)
def test_engagement_hints_use_current_cli(lifecycle, move, expected, retired):
    card = {
        "handle": "[ap:T9Z3NQ]",
        "lifecycle": lifecycle,
        "kind": "quick",
        "conductor": {"status": "gone", "live": False, "why": "closed", "room": {}},
        "state": {"word": "resting"},
        "workers": [],
        "excluded_families": None,
    }
    hint = next(item for item in engage.moves_of(card) if item["move"] == move)
    assert hint["open"] is True
    text = hint["command"] + " " + hint.get("note", "")
    assert expected in text
    assert retired not in hint["command"]
    if move == "new":
        assert "[--row ‹CODE›]" in hint["command"]
    if move == "follow-up":
        assert "words in file A" not in text


def _open_real_engage_store(tmp_path: Path, name: str = "engine.sqlite3"):
    from engine.prog.boom import Boom
    from engine.prog.cards import CardsStore
    from engine.prog import reports as prog_reports
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.open(tmp_path / name, create=True)
    state_schema.ensure(store)
    from engine.purge import schema as purge_schema
    from engine.operations import schema as operations_schema
    purge_schema.ensure(store)
    operations_schema.ensure(store)
    CardsStore(store)
    prog_reports.ensure(store)
    Boom.ensure(store)
    return store, Room.over(store)


def _seed_program_with_lead(store, program_ap: str, lead_id: str) -> None:
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO programs (id, kind, title, started_at, lifecycle)
            VALUES (?, 'full', ?, 1000.0, 'open')
            """,
            (program_ap, f"Real Room test {program_ap}"),
        )
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, role, seat, seat_number, holds_seat,
                covered_seq, close_on_done, started_at, live_state,
                context_tokens, context_window, context_target
            )
            VALUES (?, 'claude', ?, 'conductor', ?, 1, 1, 0, 0, 1000.0, 'running', 20000, 200000, 0.75)
            """,
            (lead_id, program_ap, f"program:{program_ap}"),
        )


def test_engage_imports_from_checkout_under_test():
    from engine.prog import boom as prog_boom
    from engine.prog import cards as prog_cards
    from engine.prog import reports as prog_reports
    from engine import room as engine_room
    from engine.state import schema as state_schema
    from engine import store as engine_store

    scripts_dir = Path(__file__).resolve().parent
    for mod in (engage, engine_room, engine_store, state_schema, prog_cards, prog_reports, prog_boom):
        mod_path = Path(mod.__file__).resolve()
        assert mod_path.is_relative_to(scripts_dir), f"{mod.__name__} loaded from {mod_path}, expected under {scripts_dir}"


def test_engage_unanswered_ask_succeeds_against_real_room(tmp_path, capsys):
    store, room = _open_real_engage_store(tmp_path, "unanswered.sqlite3")
    try:
        _seed_program_with_lead(store, "[ap:ENG001]", "cc-cond-eng1")
        # Real Room.messages(to=target, state=None, newest=True) returns the newest ask per target,
        # so seeding M-1 (answered) on the Conductor and M-2 (unanswered) on program:[ap:ENG001]
        # exercises both _ask_lines_from_room targets in a single real-Room engage call.
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                )
                VALUES (1, 'ask:eng1:1', 'ask', 'cc-mgr', 'cc-cond-eng1', 'First answered ask', 'now', 'steer', 1010.0, 'waiting', 0)
                """
            )
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, reply_to, wake, delivery, created_at, state, claims
                )
                VALUES (10, 'answer:1', 'answer', 'cc-cond-eng1', 'cc-mgr', 'Answered cleanly', 1, 'now', 'steer', 1015.0, 'passed', 1)
                """
            )
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                )
                VALUES (2, 'ask:eng1:2', 'ask', 'cc-mgr', 'program:[ap:ENG001]', 'Second unanswered ask', 'now', 'steer', 1020.0, 'waiting', 0)
                """
            )

        # Prove Room.active_answer_for itself remains unchanged and emits real not_found.
        raw_missing = room.active_answer_for(2)
        assert raw_missing["ok"] is False
        assert raw_missing["code"] == "not_found"
        assert raw_missing["error"]["code"] == "not_found"

        rc_json = engage.main(["[ap:ENG001]", "--json"], room=room)
        assert rc_json == 0
        payload = json.loads(capsys.readouterr().out)
        assert len(payload) == 1
        card = payload[0]
        assert card["resolved"] is True
        assert [row["id"] for row in card["asks"]] == [2, 1]
        unanswered, answered = card["asks"]
        assert unanswered["active_answer"] is None
        assert unanswered["row"] == "M-2 · waiting · Second unanswered ask"
        assert "answer #" not in unanswered["row"]
        assert isinstance(answered["active_answer"], dict)
        assert answered["active_answer"]["id"] == 10
        assert answered["active_answer"]["state"] == "passed"
        assert answered["row"] == "M-1 · waiting · answer #10 (passed) · First answered ask"

        rc_text = engage.main(["[ap:ENG001]"], room=room)
        assert rc_text == 0
        text_out = capsys.readouterr().out
        assert "  - M-2 · waiting · Second unanswered ask" in text_out
        assert "  - M-1 · waiting · answer #10 (passed) · First answered ask" in text_out
    finally:
        store.close()


def test_engage_fake_room_unanswered_ask_uses_not_found_envelope(capsys):
    prog = {
        "id": "[ap:T9Z3NQ]",
        "title": "FakeRoom contract",
        "kind": "full",
        "lifecycle": "open",
        "shows": "no prompt open",
        "lead": None,
        "lead_state": None,
    }
    msgs = [
        {"id": 99, "to": "program:[ap:T9Z3NQ]", "kind": "ask", "state": "waiting", "sender": "cc-mgr", "created_at": 600.0, "body": "Pending question"},
    ]
    room = FakeRoom(programs={"[ap:T9Z3NQ]": prog}, messages=msgs, answers={})

    missing_ans = room.active_answer_for(99)
    assert missing_ans["ok"] is False
    assert missing_ans["code"] == "not_found"
    assert missing_ans["error"]["code"] == "not_found"

    rc = engage.main(["[ap:T9Z3NQ]", "--json"], room=room)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["asks"][0]["active_answer"] is None
    assert payload[0]["asks"][0]["row"] == "M-99 · waiting · Pending question"


def test_engage_non_not_found_active_answer_errors_still_raise(tmp_path):
    # 1. Real Room corrupt_answer_chain (wrong kind='steer' on key='answer:1').
    store1, room1 = _open_real_engage_store(tmp_path, "corrupt_kind.sqlite3")
    try:
        _seed_program_with_lead(store1, "[ap:ENG002]", "cc-cond-eng2")
        with store1.write("state") as tx:
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                )
                VALUES (1, 'ask:eng2:1', 'ask', 'cc-mgr', 'program:[ap:ENG002]', 'Corrupt kind ask', 'now', 'steer', 1010.0, 'waiting', 0)
                """
            )
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, reply_to, wake, delivery, created_at, state, claims
                )
                VALUES (11, 'answer:1', 'steer', 'cc-cond-eng2', 'cc-mgr', 'Not an answer', 1, 'now', 'steer', 1015.0, 'passed', 1)
                """
            )
        assert room1.active_answer_for(1)["code"] == "corrupt_answer_chain"
        with pytest.raises(RuntimeError, match=r"Room\.active_answer_for failed \(corrupt_answer_chain\)"):
            engage.read_program(room1, "[ap:ENG002]")
    finally:
        store1.close()

    # 2. Real Room corrupt_answer_chain (wrong reply_to on key='answer:2').
    store2, room2 = _open_real_engage_store(tmp_path, "corrupt_reply.sqlite3")
    try:
        _seed_program_with_lead(store2, "[ap:ENG003]", "cc-cond-eng3")
        with store2.write("state") as tx:
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                )
                VALUES (2, 'ask:eng3:2', 'ask', 'cc-mgr', 'program:[ap:ENG003]', 'Corrupt reply_to ask', 'now', 'steer', 1010.0, 'waiting', 0)
                """
            )
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, reply_to, wake, delivery, created_at, state, claims
                )
                VALUES (12, 'answer:2', 'answer', 'cc-cond-eng3', 'cc-mgr', 'Wrong reply_to', 999, 'now', 'steer', 1015.0, 'passed', 1)
                """
            )
        assert room2.active_answer_for(2)["code"] == "corrupt_answer_chain"
        with pytest.raises(RuntimeError, match=r"Room\.active_answer_for failed \(corrupt_answer_chain\)"):
            engage.read_program(room2, "[ap:ENG003]")
    finally:
        store2.close()

    # 3. Real Room unknown_coverage when store closes before active_answer_for runs.
    store3, room3 = _open_real_engage_store(tmp_path, "unknown_cov.sqlite3")
    try:
        _seed_program_with_lead(store3, "[ap:ENG004]", "cc-cond-eng4")
        with store3.write("state") as tx:
            tx.execute(
                """
                INSERT INTO messages (
                    id, key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                )
                VALUES (3, 'ask:eng4:3', 'ask', 'cc-mgr', 'program:[ap:ENG004]', 'Coverage failure ask', 'now', 'steer', 1010.0, 'waiting', 0)
                """
            )

        class _CloseBeforeAnswerRoom:
            def messages(self, **kwargs):
                return room3.messages(**kwargs)

            def active_answer_for(self, mid):
                store3.close()
                ans = room3.active_answer_for(mid)
                assert ans["ok"] is False and ans["code"] == "unknown_coverage"
                return ans

        with pytest.raises(RuntimeError, match=r"Room\.active_answer_for failed \(unknown_coverage\)"):
            engage._ask_lines_from_room(_CloseBeforeAnswerRoom(), "[ap:ENG004]", "cc-cond-eng4")
    finally:
        store3.close()

    # 4. Explicit non-not_found error codes and non-mapping envelopes always raise.
    for code in ("unknown_coverage", "stale_build", "invalid_argument", "store_unreadable"):
        class _ErrorAnswerRoom:
            def messages(self, **kwargs):
                return {"ok": True, "items": [{"id": 5, "to": kwargs.get("to"), "kind": "ask", "state": "waiting", "body": "Q"}]}

            def active_answer_for(self, mid):
                return {
                    "ok": False,
                    "code": code,
                    "message": f"boom {code} {mid}",
                    "error": {"code": code, "message": f"boom {code} {mid}"},
                }

        with pytest.raises(RuntimeError, match=rf"Room\.active_answer_for failed \({code}\)"):
            engage._ask_lines_from_room(_ErrorAnswerRoom(), "[ap:ENG005]", None)

    for bad_envelope in (None, "not-a-dict", ["not", "a", "dict"]):
        class _BadEnvelopeRoom:
            def messages(self, **kwargs):
                return {"ok": True, "items": [{"id": 6, "to": kwargs.get("to"), "kind": "ask", "state": "waiting", "body": "Q"}]}

            def active_answer_for(self, mid):
                return bad_envelope

        with pytest.raises(RuntimeError, match=r"Room\.active_answer_for failed"):
            engage._ask_lines_from_room(_BadEnvelopeRoom(), "[ap:ENG006]", None)


@pytest.mark.parametrize(
    "malformed_payload",
    [
        {"ok": True, "data": None},
        {"ok": True, "data": "not-a-mapping"},
        {"ok": True, "data": []},
        {"ok": True},
        {"ok": True, "code": "not_found", "data": None},
        {"ok": True, "error": {"code": "not_found"}, "data": None},
    ],
)
def test_engage_malformed_ok_active_answer_raises(malformed_payload):
    class _MalformedOkRoom:
        def messages(self, **kwargs):
            return {"ok": True, "items": [{"id": 7, "to": kwargs.get("to"), "kind": "ask", "state": "waiting", "body": "Q"}]}

        def active_answer_for(self, mid):
            return malformed_payload

    with pytest.raises(RuntimeError, match=r"Room\.active_answer_for (returned malformed data|failed)"):
        engage._ask_lines_from_room(_MalformedOkRoom(), "[ap:ENG007]", None)
