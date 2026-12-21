"""Targeted Destination 2 tests for scripts/oc_session.py sub-session & watch helpers (U9-P1)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import oc_session as sess


class FakeRoom:
    def __init__(self, watch_holder=None, primary_num=408):
        self._watch = watch_holder
        self._primary = primary_num

    def seat(self, seat):
        if seat == "role:watch":
            if self._watch:
                return {"ok": True, "data": {"seat": seat, "status": "held", "holder": self._watch, "seat_number": 9}}
            return {"ok": True, "data": {"seat": seat, "status": "no_holder", "holder": None}}
        if seat == "role:primary":
            if self._primary is not None:
                return {"ok": True, "data": {"seat": seat, "status": "held", "holder": "cc-mgr", "seat_number": self._primary}}
            return {"ok": True, "data": {"seat": seat, "status": "no_holder", "holder": None}}
        return {"ok": True, "data": {"seat": seat, "status": "no_holder", "holder": None}}


def test_oc_session_has_no_seats_doorbell_actor_or_ledger_tag_discovery():
    src = Path(sess.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "engine.seats",
        "oc_doorbell",
        "primary_manager_session",
        "_LEDGER_TAG",
        "_program_ledger",
        "_all_ledgers",
        '"record_kind"',
        "--actor",
    ):
        assert forbidden not in src


def test_watch_holder_reads_room_seat_and_i3_identity():
    room_held = FakeRoom(watch_holder="cc-watch-1")
    holder = asyncio.run(sess.current_watch_holder(room=room_held))
    assert holder is not None and holder["holder"] == "cc-watch-1"
    warn = sess.also_open(holder, "408-a")
    assert "cc-watch-1" in warn and "Room" in warn
    assert "oc.sh standing hand-over watch" not in warn
    assert "managed watch lifecycle remains unresolved" in warn

    msg = asyncio.run(
        sess.watch_tenure("open", "408-a", "uuid-page", room=FakeRoom(watch_holder=None), environ={"CC_CONTEXT_EXECUTION_ID": "cc-sub-1"})
    )
    assert "cc-sub-1" in msg and "managed watch lifecycle remains unresolved" in msg

    no_id = asyncio.run(sess.watch_tenure("open", "408-a", "uuid-page", room=FakeRoom(watch_holder=None), environ={}))
    assert "no_identity" in no_id


@pytest.mark.parametrize(
    "action,holder,environ",
    [
        ("open", None, {}),
        ("open", None, {"CC_CONTEXT_EXECUTION_ID": "cc-sub-1"}),
        ("close", "cc-watch-1", {}),
    ],
)
def test_watch_hints_preserve_missing_lifecycle_without_rejected_commands(action, holder, environ):
    msg = asyncio.run(
        sess.watch_tenure(action, "408-a", "uuid-page", room=FakeRoom(watch_holder=holder), environ=environ)
    )
    for obsolete in ("oc.sh standing hand-over watch", "oc.sh standing stop watch",
                     "--title", "--page", "standing recover"):
        assert obsolete not in msg
    assert "managed watch lifecycle remains unresolved" in msg


def test_kind_topic_and_primary_stamp():
    assert sess.kind_topic(sess.SUB_KINDS["watch"], None) == "watch"
    assert sess.kind_topic(sess.SUB_KINDS["watch"], "quota") == "watch · quota"
    assert sess.kind_topic(sess.SUB_KINDS["watch"], "the watch") == "the watch"
    assert sess._primary_manager_stamp(room=FakeRoom(primary_num=408)) == "408"
    assert sess._primary_manager_stamp(room=FakeRoom(primary_num=None)) is None


@pytest.mark.parametrize("field", ["line", "print"])
def test_watch_badge_guidance_does_not_claim_managed_coverage(field):
    text = sess.TAG_ROLES[sess.WATCH_TAG][field]
    assert "badge" in text
    assert "not" in text and "coverage" in text
    assert "Room tracks the watch holder" not in text
    assert "watch role is tracked in Room" not in text


@pytest.mark.parametrize("remove_succeeds", [True, False])
def test_close_watch_page_reports_badge_and_missing_engine_separately(monkeypatch, capsys, remove_succeeds):
    from types import SimpleNamespace

    calls = []

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            if family == "tag" and not remove_succeeds:
                return '{"success": false, "error": "test removal failure"}'
            return '{"success": true}'

    async def page(wf, sid):
        return {
            "id": sid, "state": sess.LIVE, "uuid": "page-id", "sub_dock": "sub-dock",
            "name": "🟢 Sub-session 408-a #mgr-watch",
        }

    async def tail(*args):
        return "(empty)"

    async def watch(*args):
        return "Room watch status unchanged"

    monkeypatch.setattr(sess, "_open_wf", Workflowy)
    monkeypatch.setattr(sess, "_tail_text", tail)
    monkeypatch.setattr(sess, "watch_tenure", watch)
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        session_by_label=lambda label: {"ok": False, "code": "not_found", "message": "No managed label row."},
        store=SimpleNamespace(close=lambda: None),
    )))
    assert asyncio.run(sess.cmd_close(SimpleNamespace(page=page), SimpleNamespace(id="408-a", force=False))) == 1
    text = capsys.readouterr().out
    assert "badge" in text
    assert "does not stop the native session or transfer watch coverage" in text
    assert "the watch no longer runs here" not in text
    assert "a closed page is never the watch" not in text
    assert ("NOT removed" in text) is not remove_succeeds
    assert [(family, verb) for family, verb, _ in calls] == [
        ("node", "update_emoji"), ("tag", "remove"),
    ]
