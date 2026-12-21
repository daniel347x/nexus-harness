"""Focused Hold Manager Mail App proofs, using real HTTP, private Store and shared owners.

No production store, native process, service invocation or credential is used.
"""
from __future__ import annotations

import pytest
from contextlib import contextmanager
import sys
from types import SimpleNamespace

from test_app_send_and_operations import dan_door, verifier
from test_send_http_mail_adapter import (
    PRIMARY_M444,
    _insert_session,
    _open_full_store,
    app,
)
from engine.msg.away import ManagerAway
from engine.room import Room
from engine.state.messages import emergency_key
import app_room_hub
import server


OPERATION = "00000000-0000-4000-8000-000000000008"


def seed_hold(store):
    """Seed the shared owner's control, independently of the missing App control-door seam."""
    with store.write("state") as tx:
        return ManagerAway._control(tx, None, OPERATION, "holding", 1700000000.0, "engine", 1700000000.0)


@pytest.mark.parametrize("verified", [False, True], ids=["loopback", "verified_dan"])
@pytest.mark.parametrize("exact", [False, True], ids=["seat", "current_concrete"])
def test_emergency_send_uses_shared_key_dedupes_and_does_not_release(app, tmp_path, monkeypatch, verified, exact):
    store, proc = _open_full_store(tmp_path, monkeypatch)
    try:
        _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444,
                        holds_seat=1, pid=4801)
        seed_hold(store)
        srv = app(store=store, access_verifier=verifier())
        body = {"target": f"session:{PRIMARY_M444}" if exact else "role:primary",
                "messageUuid": "app-emergency-proof", "submitted": "Explicit emergency 🌱",
                "original": "Explicit emergency 🌱", "emergency": True}
        headers = dan_door() if verified else None
        status, first = srv.call("POST", "/api/send", body, headers=headers)
        assert status == 200, first
        status, again = srv.call("POST", "/api/send", body, headers=headers)
        assert status == 200, again
        assert first["created"] is True and again["created"] is False
        assert first["message"]["id"] == again["message"]["id"]
        row = Room.over(store).message(first["message"]["id"])["data"]
        assert row["key"] == emergency_key("app:oc-manager-app", body["messageUuid"])
        assert row["kind"] == "steer" and row["wake"] == "now"
        assert row["body"] == body["submitted"]
        assert row["author_kind"] == ("dan_app" if verified else "author_not_recorded")
        assert row["door"] == first["door"]
        with store.write("state") as tx:
            assert ManagerAway.delivery_hold(tx, row) == "none"
        current = Room.over(store).manager_away()["data"]
        assert current["mode"] == "holding" and current["revision"] == 1
        assert current["through"] is None and current["member_count"] == 0
    finally:
        store.close()


@pytest.mark.parametrize("value", ["true", 1, None])
def test_emergency_flag_requires_a_boolean_before_mail(app, tmp_path, monkeypatch, value):
    store, _proc = _open_full_store(tmp_path, monkeypatch)
    try:
        srv = app(store=store)
        status, answer = srv.call("POST", "/api/send",
                                 {"target": "role:primary", "messageUuid": "bad-emergency",
                                  "submitted": "Do not classify this text", "emergency": value})
        assert status == 400 and answer["status"] == "schema", answer
        assert Room.over(store).message_by_key("bad-emergency")["ok"] is False
    finally:
        store.close()


@pytest.mark.parametrize("base_ok", [False, True], ids=["failed_base", "diagnostic_failure"])
def test_away_status_route_preserves_the_single_adapter_envelope(app, tmp_path, monkeypatch, base_ok):
    """Only the unpublished product adapter is substituted; the Room open/read/close is real."""
    store, _proc = _open_full_store(tmp_path, monkeypatch)
    try:
        calls = []
        real_open = app_room_hub.open_room
        @contextmanager
        def scoped_room():
            with real_open(store.path) as room:
                calls.append(room)
                yield room
            calls.append("closed")
        monkeypatch.setattr(app_room_hub, "open_room", scoped_room)
        failure = {"ok": False, "error": {"code": "writer_read_failed", "message": "Fixture read unavailable"}}
        def status(room):
            assert isinstance(room, Room)
            if not base_ok:
                return failure
            answer = room.manager_away()
            answer["data"].update(unit={"ok":False,"error":"Fixture unit unavailable"},
                                  writers=failure,report_message=None)
            return answer
        monkeypatch.setitem(sys.modules, "oc_away", SimpleNamespace(status=status))
        srv = app(store=store)
        code, answer = srv.call("GET", "/api/away/status")
        assert code == (200 if base_ok else 503), answer
        if base_ok:
            assert answer["data"]["mode"] == "not_holding"
            assert answer["data"]["revision"] is None
            assert answer["data"]["writers"] == failure
            assert answer["data"]["unit"] == {"ok":False,"error":"Fixture unit unavailable"}
        else:
            assert answer == failure
        assert len(calls) == 2 and calls[-1] == "closed"
        assert server.write_class("/api/away/status") is None
        assert "/api/away/status" not in server.MUTATION_PATHS
    finally:
        store.close()


def test_away_status_route_names_an_unavailable_room_without_a_mode(app, monkeypatch):
    @contextmanager
    def failed_room():
        raise app_room_hub.RoomUnavailableError("Fixture Room cannot be opened")
        yield
    monkeypatch.setattr(app_room_hub, "open_room", failed_room)
    monkeypatch.setitem(sys.modules, "oc_away", SimpleNamespace(status=lambda _room: pytest.fail("no fallback")))
    code, answer = app().call("GET", "/api/away/status")
    assert code == 503 and answer["status"] == "away_status_unavailable", answer
    assert "Fixture Room cannot be opened" in answer["error"]
    assert "data" not in answer
