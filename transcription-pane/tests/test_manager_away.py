"""Focused Hold Manager Mail App proofs, using real HTTP, private Store and shared owners.

No production store, native process, service invocation or credential is used.
"""
from __future__ import annotations

import pytest
from contextlib import contextmanager
import sys
from types import SimpleNamespace
import hashlib

from test_app_send_and_operations import dan_door, verifier
from test_send_http_mail_adapter import (
    PRIMARY_M444,
    FORMER_M443,
    _insert_session,
    _open_full_store,
    app,
)
from engine.msg.away import ManagerAway
from engine.room import Room
from engine.state.messages import emergency_key
from engine import identity
from engine.msg.store import Mail
import app_room_hub
import server


OPERATION = "00000000-0000-4000-8000-000000000008"
PRIMARY_SOCKET = "[ap:M444SC]"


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


def control_fixture(tmp_path, monkeypatch):
    """Real shared owners; substitute only the not-yet-joined public product adapter.

    The actual Line A provenance filler/config must still be proved on the joined tree.
    """
    store, proc = _open_full_store(tmp_path, monkeypatch)
    config = identity.DEFAULT_OWNERSHIP_CONFIG
    config.write_text(config.read_text().replace('"own_failure", "mail"', '"away_control", "own_failure", "mail"'))
    _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444, holds_seat=1, pid=4802)
    real_open = app_room_hub.open_room
    @contextmanager
    def scoped_room():
        with real_open(store.path) as room:
            yield room
    monkeypatch.setattr(app_room_hub, "open_room", scoped_room)
    def status(room):
        answer = room.manager_away()
        answer["data"].update(unit={"ok":True,"active_state":"inactive"},
                              writers={"ok":True,"data":[]},report_message=None)
        return answer
    retries = []
    def retry(owner_store, **kwargs):
        retries.append(kwargs)
        control = ManagerAway(owner_store).retry_catch_up(
            kwargs["operation"], kwargs["expected_revision"], env=kwargs.get("env"),
            attested_actor=kwargs["attested_actor"], door=kwargs["door"])
        return {"ok":True,"control":control,"status":status(Room.over(owner_store))}
    monkeypatch.setitem(sys.modules, "oc_away", SimpleNamespace(status=status, retry=retry))
    return store, retries


def door_headers(store, door):
    if door == "cloudflare":
        return dan_door()
    if door == "paired":
        secret = "fixture-secret-only"
        with store.write("app") as tx:
            tx.execute("INSERT INTO app_pairings "
                       "(id,device_label,state,code_sha256,credential_id,credential_sha256,"
                       "requested_at,requested_door,approved_at,approved_by,issued_at) "
                       "VALUES ('pair-away','Fixture phone','issued','fixture-code','cred-away',?,"
                       "1.0,'loopback',2.0,'cloudflare_access:dan@example.test',3.0)",
                       (hashlib.sha256(secret.encode()).hexdigest(),))
        return {"Cookie":f"{server.PAIRING_COOKIE}=cred-away.{secret}"}
    return {}


@pytest.mark.parametrize("door", ["loopback", "cloudflare", "paired"])
def test_control_routes_use_actual_door_and_genuine_revision_cas(app, tmp_path, monkeypatch, door):
    store, retries = control_fixture(tmp_path, monkeypatch)
    try:
        headers = door_headers(store, door)
        srv = app(store=store, access_verifier=verifier())
        code, held = srv.call("POST", "/api/away/set", {"hold":True,"requestId":OPERATION}, headers=headers)
        assert code == 200, held
        assert held["control"]["mode"] == "holding"
        assert held["control"]["door"] == ("loopback" if door == "loopback" else
                                           "paired:cred-away" if door == "paired" else "cloudflare_access:dan@example.test")
        Mail(store).send(kind="notice", to="role:primary", key="held-control-proof",
                         body="Routine producer input", attested_actor=True, act="mail",
                         door=held["control"]["door"])
        code, released = srv.call("POST", "/api/away/set", {"hold":False,"requestId":OPERATION}, headers=headers)
        assert code == 200 and released["control"]["mode"] == "catching_up", released
        revision = released["control"]["revision"]
        payload = {"operation":OPERATION,"expectedRevision":revision}
        code, retried = srv.call("POST", "/api/away/retry", payload, headers=headers)
        assert code == 200 and retried["control"]["revision"] == revision + 1, retried
        assert retries[-1]["door"] == held["control"]["door"]
        code, refused = srv.call("POST", "/api/away/retry", payload, headers=headers)
        assert code == 409 and refused["status"] == "away_moved", refused
        assert Room.over(store).manager_away()["data"]["revision"] == revision + 1
        # Rev 13: Retry in not_holding with a pending release, and Hold while a release is pending.
        dan_row, _ = ManagerAway(store).insert_dan_report(
            OPERATION, "Fixture Dan report", attested_actor=True, door=held["control"]["door"],
        )
        with store.write("state") as tx:
            from engine.msg import worker
            tx.execute("UPDATE messages SET state='passing', passed_to=? WHERE id=?", (PRIMARY_M444, dan_row["id"]))
            worker._record_passed(tx, row=dan_row, passed_to=PRIMARY_M444, cas=("state='passing'", ()), now=1700000100.0)
        nh = Room.over(store).manager_away()["data"]
        assert nh["mode"] == "not_holding" and nh["record"]["operation"] == OPERATION
        code, retried_nh = srv.call(
            "POST", "/api/away/retry", {"operation": OPERATION, "expectedRevision": nh["revision"]}, headers=headers,
        )
        assert code == 200 and retried_nh["control"]["mode"] == "not_holding", retried_nh
        op2 = "00000000-0000-4000-8000-000000000009"
        code, held2 = srv.call("POST", "/api/away/set", {"hold": True, "requestId": op2}, headers=headers)
        assert code == 200 and held2["control"]["mode"] == "holding" and held2["control"]["operation"] == op2, held2
        ManagerAway(store).insert_report(OPERATION, "[ap:AAAAAA]", "Fixture report",
                                        attested_actor=True, door=held["control"]["door"])
        code, refused = srv.call("POST", "/api/away/retry",
                                 {"operation":OPERATION,"expectedRevision":held2["control"]["revision"]}, headers=headers)
        assert code == 409 and refused["status"] == "report_already_exists", refused
        assert server.write_class("/api/away/set") == server.write_class("/api/away/retry") == "A"
        assert {"/api/away/set","/api/away/retry"} <= server.MUTATION_PATHS
    finally:
        store.close()


@pytest.mark.parametrize("door", ["loopback", "cloudflare", "paired"])
@pytest.mark.parametrize("exact", [False, True])
def test_ordinary_send_releases_and_reports_post_fence_arrivals(app, tmp_path, monkeypatch, door, exact):
    """Rev 13 case 1: with a held message, the Send is not a member and answers after_release."""
    store, _retries = control_fixture(tmp_path, monkeypatch)
    try:
        headers = door_headers(store, door)
        srv = app(store=store, access_verifier=verifier())
        assert srv.call("POST", "/api/away/set", {"hold":True,"requestId":OPERATION}, headers=headers)[0] == 200
        held_door = ("loopback" if door == "loopback" else
                     "paired:cred-away" if door == "paired" else "cloudflare_access:dan@example.test")
        held_msg, _ = Mail(store).send(
            kind="notice", to="role:primary", key="held-before-dan-send",
            body="Routine message held before Dan's Send", attested_actor=True, act="mail", door=held_door,
        )
        body = {"target":f"session:{PRIMARY_M444}" if exact else "role:primary",
                "messageUuid":"ordinary-return","submitted":"I am back"}
        code, first = srv.call("POST", "/api/send", body, headers=headers)
        assert code == 200 and first["release"]["ok"] is True, first
        assert first["release"]["disposition"] == "after_release", first
        current = Room.over(store).manager_away()["data"]
        assert current["mode"] == "catching_up" and current["through"] == first["message"]["id"] - 1
        assert current["member_count"] == 1
        batch = Room.over(store).manager_away_batch(OPERATION)["data"]
        assert batch["descriptor"]["members"] == [held_msg["id"]]
        assert first["message"]["id"] not in batch["descriptor"]["members"]
        assert current["arrived_since_release"] == 1
        code, later = srv.call("POST", "/api/send", {**body,"messageUuid":"post-fence"}, headers=headers)
        assert code == 200 and later["release"]["disposition"] == "after_release", later
        assert Room.over(store).manager_away()["data"]["arrived_since_release"] == 2
        code, again = srv.call("POST", "/api/send", body, headers=headers)
        assert code == 200 and again["message"]["id"] == first["message"]["id"]
        assert again["created"] is False
        assert Room.over(store).manager_away()["data"]["revision"] == current["revision"]
    finally:
        store.close()


@pytest.mark.parametrize("door", ["loopback", "cloudflare", "paired"])
@pytest.mark.parametrize("exact", [False, True])
def test_ordinary_send_on_empty_hold_releases_empty_and_is_claimable_at_once(app, tmp_path, monkeypatch, door, exact):
    """Rev 13 case 2: with nothing else held, Send releases empty and is claimable at once."""
    from engine.msg import worker

    store, _retries = control_fixture(tmp_path, monkeypatch)
    try:
        headers = door_headers(store, door)
        srv = app(store=store, access_verifier=verifier())
        assert srv.call("POST", "/api/away/set", {"hold": True, "requestId": OPERATION}, headers=headers)[0] == 200
        body = {"target": f"session:{PRIMARY_M444}" if exact else "role:primary",
                "messageUuid": "empty-hold-return", "submitted": "I am back with nothing held"}
        code, first = srv.call("POST", "/api/send", body, headers=headers)
        assert code == 200 and first["release"]["ok"] is True, first
        assert first["release"]["disposition"] == "release_accepted", first
        current = Room.over(store).manager_away()["data"]
        assert current["mode"] == "not_holding" and current["member_count"] == 0 and current["record"] is None
        assert store.read("SELECT id FROM messages WHERE key GLOB 'away-batch:*'") == []
        from engine.state import cutover, messages as state_messages
        for _name, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        with store.write("state") as tx:
            m1_row, _ = state_messages.insert_message(
                tx, key=f"first:{PRIMARY_M444}", kind="steer", sender="engine", to=PRIMARY_M444,
                body="First input", delivery="steer", wake="now", now=1699999000.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, passed_seq=1, passed_at=1699999000.0, "
                "generation=1, native_id='nat-first-m444' WHERE id=?",
                (PRIMARY_M444, m1_row["id"]),
            )
            tx.execute("UPDATE sessions SET seat_input=?, covered_seq=1 WHERE id=?", (m1_row["id"], PRIMARY_M444))
        boot_file = tmp_path / "boot_id"
        boot_file.write_text("boot-adapter\n", encoding="utf-8")
        with store.write("state") as tx:
            row = dict(tx.execute("SELECT * FROM messages WHERE id=?", (first["message"]["id"],)).fetchone())
            assert ManagerAway.delivery_hold(tx, row) == "none"
            admitted, reason, *_ = worker.check_claim_predicates(
                tx, row, now=1800000000.0, read_proc=lambda *a, **kw: "alive",
                boot_id_path=boot_file, catalog={},
            )
            assert admitted is True and reason is None, (admitted, reason)
    finally:
        store.close()


def test_committed_send_preserves_id_and_release_error_then_reuses_the_key(app, tmp_path, monkeypatch):
    from engine.state import StateRefused
    store, _retries = control_fixture(tmp_path, monkeypatch)
    try:
        srv = app(store=store)
        assert srv.call("POST", "/api/away/set", {"hold":True,"requestId":OPERATION})[0] == 200
        real_begin = ManagerAway.begin_catch_up
        def refused(*_args, **_kwargs):
            raise StateRefused("away_moved", "Fixture release raced")
        monkeypatch.setattr(ManagerAway, "begin_catch_up", refused)
        body = {"target":"role:primary","messageUuid":"committed-before-release","submitted":"Full words"}
        code, first = srv.call("POST", "/api/send", body)
        assert code == 200 and first["message"]["id"], first
        assert first["release"]["ok"] is False and first["release"]["error"]["code"] == "away_moved"
        assert Room.over(store).message(first["message"]["id"])["ok"] is True
        monkeypatch.setattr(ManagerAway, "begin_catch_up", real_begin)
        code, again = srv.call("POST", "/api/send", body)
        assert code == 200 and again["message"]["id"] == first["message"]["id"] and again["created"] is False
        assert again["release"]["ok"] is True
    finally:
        store.close()


def test_control_receipt_survives_a_failed_later_status(app, tmp_path, monkeypatch):
    store, _retries = control_fixture(tmp_path, monkeypatch)
    try:
        failure = {"ok":False,"error":{"code":"fixture_status_failed","message":"Fixture later read failed"}}
        adapter = sys.modules["oc_away"]
        adapter.status = lambda _room: failure
        srv = app(store=store)
        code, answer = srv.call("POST", "/api/away/set", {"hold":True,"requestId":OPERATION})
        assert code == 200 and answer["control"]["revision"] == 1 and answer["status"] == failure
        Mail(store).send(kind="notice", to="role:primary", key="held-retry-status",
                         body="Routine input", attested_actor=True, act="mail", door="loopback")
        code, answer = srv.call("POST", "/api/away/set", {"hold":False,"requestId":OPERATION})
        assert code == 200 and answer["control"]["mode"] == "catching_up" and answer["status"] == failure
        real_retry = adapter.retry
        adapter.retry = lambda owner_store, **kwargs: {**real_retry(owner_store, **kwargs), "status":failure}
        revision = answer["control"]["revision"]
        code, answer = srv.call("POST", "/api/away/retry",
                                {"operation":OPERATION,"expectedRevision":revision})
        assert code == 200 and answer["control"]["revision"] == revision + 1 and answer["status"] == failure
        assert Room.over(store).manager_away()["data"]["revision"] == revision + 1
    finally:
        store.close()


def test_non_primary_sends_do_not_release_and_other_class_a_routes_still_need_a_dan_door(app, tmp_path, monkeypatch):
    store, _retries = control_fixture(tmp_path, monkeypatch)
    try:
        _insert_session(store, tmp_path / "proc", FORMER_M443, seat="role:primary",
                        seat_number=443, holds_seat=0, pid=4803)
        srv = app(store=store)
        assert srv.call("POST", "/api/away/set", {"hold":True,"requestId":OPERATION})[0] == 200
        for index, target in enumerate(("role:inbox",f"session:{FORMER_M443}")):
            code, answer = srv.call("POST", "/api/send",
                                    {"target":target,"messageUuid":f"non-primary-{index}","submitted":"Exact target"})
            assert code == 200 and answer["release"] is None, answer
        assert Room.over(store).manager_away()["data"]["mode"] == "holding"
        code, answer = srv.call("POST", "/api/session/close", {"targetRef":FORMER_M443})
        assert code == 403 and answer["status"] == "dan_door_required"
    finally:
        store.close()


@pytest.mark.parametrize("path,body", [
    ("/api/away/set",{"hold":1,"requestId":OPERATION}),
    ("/api/away/set",{"hold":True,"requestId":OPERATION,"door":"loopback"}),
    ("/api/away/retry",{"operation":OPERATION,"expectedRevision":True}),
    ("/api/away/retry",{"operation":OPERATION,"expectedRevision":1,"extra":0}),
])
def test_control_routes_reject_non_contract_body_shapes_without_a_control(app, tmp_path, monkeypatch, path, body):
    store, _retries = control_fixture(tmp_path, monkeypatch)
    try:
        code, answer = app(store=store).call("POST", path, body)
        assert code == 400 and answer["status"] == "schema", answer
        assert Room.over(store).manager_away()["data"]["revision"] is None
    finally:
        store.close()


def _joined_real_away_fixture(tmp_path, monkeypatch):
    """Real App HTTP, real field_ownership.toml, real oc_away and real Room over an isolated store."""
    from pathlib import Path
    import oc_away

    store, proc = _open_full_store(tmp_path, monkeypatch)
    repo_root = Path(__file__).resolve().parents[2]
    identity.DEFAULT_OWNERSHIP_CONFIG.write_text(
        (repo_root / "config" / "field_ownership.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    _insert_session(store, proc, PRIMARY_M444, seat="role:primary", seat_number=444, holds_seat=1, pid=4804)
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET socket=? WHERE id=?", (PRIMARY_SOCKET, PRIMARY_M444))
    real_open = app_room_hub.open_room

    @contextmanager
    def scoped_room():
        with real_open(store.path) as room:
            yield room

    monkeypatch.setattr(app_room_hub, "open_room", scoped_room)
    monkeypatch.setattr(oc_away, "_unit_read", lambda: {
        "ok": True, "unit": oc_away.UNIT, "load_state": "loaded",
        "active_state": "inactive", "sub_state": "dead",
    })
    return store, proc, oc_away


@pytest.mark.parametrize(
    "raw_operation,expected_operation,door",
    [
        pytest.param(OPERATION, OPERATION, "loopback", id="hyphenated-loopback"),
        pytest.param(OPERATION.replace("-", ""), OPERATION, "loopback", id="compact_32_hex-loopback"),
        pytest.param("{" + OPERATION + "}", OPERATION, "loopback", id="braced-loopback"),
        pytest.param(f"urn:uuid:{OPERATION}", OPERATION, "loopback", id="urn_uuid-loopback"),
        pytest.param("ABCDEF1234564789ABCDEF0123456789", "abcdef12-3456-4789-abcd-ef0123456789", "loopback", id="uppercase_hex-loopback"),
        pytest.param(OPERATION.replace("-", ""), OPERATION, "cloudflare", id="compact_32_hex-cloudflare"),
        pytest.param("{" + OPERATION + "}", OPERATION, "paired", id="braced-paired"),
    ],
)
def test_app_away_set_canonicalizes_uuid_forms_through_real_adapter_and_catch_up(
    app, tmp_path, monkeypatch, raw_operation, expected_operation, door,
):
    import json

    store, proc, oc_away = _joined_real_away_fixture(tmp_path, monkeypatch)
    try:
        headers = door_headers(store, door)
        expected_door = (
            "loopback" if door == "loopback" else
            "paired:cred-away" if door == "paired" else
            "cloudflare_access:dan@example.test"
        )
        srv = app(store=store, access_verifier=verifier())
        hold_code, held = srv.call("POST", "/api/away/set", {"hold": True, "requestId": raw_operation}, headers=headers)
        assert hold_code == 200, held

        original, _ = Mail(store).send(
            kind="notice", to="role:primary", key="app-uuid-form-held",
            body="Held routine message for App UUID canonicalization proof.",
            attested_actor=True, act="mail", door=expected_door,
        )

        release_code, released = srv.call(
            "POST", "/api/away/set", {"hold": False, "requestId": raw_operation}, headers=headers,
        )
        assert release_code == 200, released

        stored_op = released["control"]["operation"]
        release_rev = released["control"]["revision"]
        starts: list[str] = []
        captures: list[tuple[str, str]] = []
        status_during_http: dict[str, object] = {}

        real_attested = identity.attested_unit

        def attested(*, environ=None, **kwargs):
            if environ and environ.get("TEST_CATCH_UP"):
                return ("job", "oc-catch-up")
            return real_attested(environ=environ, **kwargs)

        monkeypatch.setattr(identity, "attested_unit", attested)

        def start(store_arg, _room_arg, *, key, body, env, **kw):
            starts.append(key)
            if key.endswith(":dan:m1"):
                _insert_session(store_arg, proc, "cc-app-uuid-dan-writer", engine="claude",
                                role="catch-up", pid=4900, alive=True)
                row, _ = Mail(store_arg).send(
                    kind="steer", to="cc-app-uuid-dan-writer", key=key, body=body,
                    attested_actor=True, act="scheduled_start", env=env,
                )
                with store_arg.write("state") as tx:
                    tx.execute(
                        "UPDATE messages SET state='passed', passed_to='cc-app-uuid-dan-writer', "
                        "passed_seq=2, native_id='uuid-app-dan-native', generation=1 WHERE id=?",
                        (row["id"],),
                    )
                    tx.execute(
                        "UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='cc-app-uuid-dan-writer'"
                    )
                dan_path = tmp_path / "transport" / stored_op / str(release_rev) / "dan" / "report.md"
                dan_path.parent.mkdir(parents=True, exist_ok=True)
                dan_tmp = dan_path.with_suffix(".md.tmp-publish")
                dan_tmp.write_text("**Nothing needs you right now.**\n", encoding="utf-8")
                dan_tmp.replace(dan_path)
                return
            _insert_session(store_arg, proc, "agy-app-uuid-writer", engine="antigravity",
                            role="catch-up", pid=4899, alive=True)
            row, _ = Mail(store_arg).send(
                kind="steer", to="agy-app-uuid-writer", key=key, body=body,
                attested_actor=True, act="scheduled_start", env=env,
            )
            with store_arg.write("state") as tx:
                tx.execute(
                    "UPDATE messages SET state='passed', passed_to='agy-app-uuid-writer', "
                    "passed_seq=2, native_id='uuid-app-native', generation=1 WHERE id=?",
                    (row["id"],),
                )
                tx.execute(
                    "UPDATE sessions SET stop_kind='done', covered_seq=2 WHERE id='agy-app-uuid-writer'"
                )
            digest_path = tmp_path / "transport" / stored_op / str(release_rev) / "0" / "digest.md"
            tmp_digest = digest_path.with_suffix(".md.tmp-publish")
            tmp_digest.write_text(f"Complete digest for M-{original['id']}.\n", encoding="utf-8")
            tmp_digest.replace(digest_path)
            status_code, status_payload = srv.call("GET", "/api/away/status", headers=headers)
            status_during_http["code"] = status_code
            status_during_http["payload"] = status_payload

        def capture(text, operation, parent_handle):
            captures.append((operation, parent_handle))
            assert parent_handle == PRIMARY_SOCKET
            assert original["body"] in text
            return "[ap:REPORT]"

        result = oc_away.run(
            store, env={"TEST_CATCH_UP": "1"}, scratch_root=tmp_path / "transport",
            start_writer=start, live_input=lambda *a: {}, capture_report=capture,
        )
        status_after_code, status_after = srv.call("GET", "/api/away/status", headers=headers)
        room = Room.over(store)
        held_msg = room.message(held["control"]["id"])["data"]
        released_msg = room.message(released["control"]["id"])["data"]
        descriptor_row = room.message_by_key(f"away-batch:{expected_operation}")
        report_row = room.message_by_key(f"catch-up:{expected_operation}")
        original_after = room.message(original["id"])["data"]
        parsed = [oc_away.parse_writer_key(key) for key in starts]

        print(json.dumps({
            "door": expected_door,
            "raw_operation": raw_operation,
            "expected_operation": expected_operation,
            "held_operation": held["control"]["operation"],
            "released_operation": released["control"]["operation"],
            "writer_keys": starts,
            "parsed": parsed,
            "http_status_writers": len(
                status_during_http.get("payload", {}).get("data", {}).get("writers", {}).get("data", [])
            ),
            "result": result,
            "captures": captures,
        }, ensure_ascii=False, default=str))

        assert held["control"]["operation"] == expected_operation
        assert held["control"]["mode"] == "holding"
        assert held["control"]["sender"] == "app:oc-manager-app"
        assert held["control"]["door"] == expected_door
        assert held["status"]["data"]["operation"] == expected_operation
        assert held_msg["author_kind"] == "app_notice"
        assert held_msg["original_text"] is None and held_msg["reply_segments_json"] is None
        assert released["control"]["mode"] == "catching_up"
        assert released["control"]["operation"] == expected_operation
        assert released["control"]["door"] == expected_door
        assert released_msg["author_kind"] == "app_notice"
        assert descriptor_row["ok"] is True
        assert starts == [
            f"hold-manager-writer:{expected_operation}:{release_rev}:dan:m1",
            f"hold-manager-writer:{expected_operation}:{release_rev}:0:m1",
        ]
        assert parsed == [
            {
                "operation": expected_operation, "revision": release_rev, "chunk": "dan",
                "phase": "m1", "covered_seq": None,
            },
            {
                "operation": expected_operation, "revision": release_rev, "chunk": 0,
                "phase": "m1", "covered_seq": None,
            },
        ]
        assert status_during_http["code"] == 200
        writers_during = status_during_http["payload"]["data"]["writers"]["data"]
        assert len(writers_during) == 2
        assert [w["chunk"] for w in writers_during] == [0, "dan"]
        assert writers_during[0]["operation"] == expected_operation
        assert writers_during[0]["revision"] == release_rev
        assert writers_during[0]["m1"]["key"] == starts[1]
        assert writers_during[1]["m1"]["key"] == starts[0]
        assert result["ok"] is True and result["code"] == 0 and result["created"] is True
        assert captures == [(expected_operation, PRIMARY_SOCKET)]
        assert report_row["ok"] is True and report_row["data"]["ref"] == "[ap:REPORT]"
        assert report_row["data"]["state"] == "waiting"
        assert status_after_code == 200 and len(status_after["data"]["writers"]["data"]) == 2
        assert [w["chunk"] for w in status_after["data"]["writers"]["data"]] == [0, "dan"]
        assert status_after["data"]["report_message"]["data"]["key"] == f"catch-up:{expected_operation}"
        assert original_after["state"] == "waiting"
    finally:
        store.close()


@pytest.mark.parametrize(
    "bad_request_id",
    ["not-a-uuid", "00000000-0000-4000-8000-00000000000z", f" {OPERATION} "],
    ids=["plain_text", "bad_hex", "whitespace"],
)
@pytest.mark.parametrize("door", ["loopback", "cloudflare"])
def test_app_away_set_rejects_invalid_request_id_without_writing(
    app, tmp_path, monkeypatch, bad_request_id, door,
):
    store, _proc, _oc_away = _joined_real_away_fixture(tmp_path, monkeypatch)
    try:
        headers = door_headers(store, door)
        srv = app(store=store, access_verifier=verifier())
        code, answer = srv.call("POST", "/api/away/set", {"hold": True, "requestId": bad_request_id}, headers=headers)
        assert code == 400, answer
        assert answer["ok"] is False and answer["status"] == "invalid_argument", answer
        assert "operation must be UUID text" in answer["error"]
        assert Room.over(store).manager_away()["data"]["revision"] is None
        assert store.read("SELECT id FROM messages WHERE kind='away'") == []
        # Ordinary release when already not_holding remains untouched.
        rel_code, rel = srv.call("POST", "/api/away/set", {"hold": False, "requestId": bad_request_id}, headers=headers)
        assert rel_code == 200 and rel["ok"] is True and rel["control"] is None, rel
        assert rel["status"]["data"]["mode"] == "not_holding"
    finally:
        store.close()
