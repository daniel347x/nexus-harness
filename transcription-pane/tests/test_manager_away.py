"""Focused Hold Manager Mail App proofs, using real HTTP, private Store and shared owners.

No production store, native process, service invocation or credential is used.
"""
from __future__ import annotations

import pytest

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
