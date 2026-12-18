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
            elif isinstance(ls, dict) and ls.get("close_requested_at") is not None:
                disp = "holder_closed"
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
        return {"ok": False, "error": {"code": "not_found", "message": f"missing {target}"}}

    def open_sessions(self, *, program=None, live=True):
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
        return {"ok": True, "data": self._answers.get(mid)}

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
