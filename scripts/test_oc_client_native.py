"""Unit 3 · Checkpoint 3a · U3-P8 native OpenCode client (scripts/oc_client.py) tests."""
from __future__ import annotations

import ast
import base64
import inspect
import json
from pathlib import Path
import sys
import urllib.error

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_client


class _FakeRoomStore:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeRoom:
    """Strict locked 2b I-4 Room double ({ok: True, data} / {ok: False, code, message})."""

    def __init__(self, answers: dict[str, object] | None = None, *, raise_exc: Exception | None = None) -> None:
        self.answers = dict(answers or {})
        self.raise_exc = raise_exc
        self.calls: list[str] = []
        self.store = _FakeRoomStore()

    def session(self, sid: str) -> object:
        self.calls.append(sid)
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.answers.get(sid, {"ok": False, "code": "not_found", "message": "missing"})

    def close(self, *_a, **_kw) -> None:
        raise AssertionError("Room.close() is deleted in 2b and must NEVER be called; use room.store.close()")


def test_prompt_never_resume_false_or_metadata_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_prompt keeps delivery ('steer'|'queue') & id, never sends resume:false or metadata; create/update write no metadata."""
    captured: list[tuple[str, str, object]] = []

    def _fake_request(method: str, path: str, body=None, timeout: int = 60, *, password=None):
        captured.append((method, path, body))
        return 200, {"id": "msg_test"}

    monkeypatch.setattr(oc_client, "oc_request", _fake_request)

    sig = inspect.signature(oc_client.oc_prompt)
    assert "resume" not in sig.parameters
    assert "metadata" not in sig.parameters
    assert "delivery" in sig.parameters
    assert "id" in sig.parameters

    with pytest.raises(TypeError):
        oc_client.oc_prompt("ses_1", "hi", resume=False)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        oc_client.oc_prompt("ses_1", "hi", metadata={"stamp": {}})  # type: ignore[call-arg]

    oc_client.oc_prompt("ses_1", "steer msg", delivery="steer", id="msg_001")
    oc_client.oc_prompt("ses_1", "queue msg", delivery="queue", id="msg_002")
    assert captured == [
        ("POST", "/api/session/ses_1/prompt", {"text": "steer msg", "delivery": "steer", "id": "msg_001"}),
        ("POST", "/api/session/ses_1/prompt", {"text": "queue msg", "delivery": "queue", "id": "msg_002"}),
    ]
    for _, _, body in captured:
        assert isinstance(body, dict)
        assert "resume" not in body
        assert "metadata" not in body

    # oc_create_session, oc_update_session, and oc_fork accept and write no metadata stamp.
    assert "metadata" not in inspect.signature(oc_client.oc_create_session).parameters
    assert "metadata" not in inspect.signature(oc_client.oc_update_session).parameters
    assert "metadata" not in inspect.signature(oc_client.oc_fork).parameters

    captured.clear()
    oc_client.oc_create_session(title="probe", model={"providerID": "openai", "id": "gpt-6"})
    oc_client.oc_update_session("ses_1", title="renamed")
    oc_client.oc_fork("ses_1")
    for _, _, body in captured:
        assert isinstance(body, dict)
        assert "metadata" not in body


def test_interrupt_records_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_interrupt sends a single POST /api/session/{sid}/interrupt with no resume field."""
    calls: list[tuple[str, str, object, float]] = []

    def _fake_request(method: str, path: str, body=None, timeout: float = 60, *, password=None):
        calls.append((method, path, body, timeout))
        return 200, {"interrupted": True}

    monkeypatch.setattr(oc_client, "oc_request", _fake_request)
    status, data = oc_client.oc_interrupt("ses_abc", timeout=15.0)
    assert status == 200
    assert data == {"interrupted": True}
    assert calls == [("POST", "/api/session/ses_abc/interrupt", None, 15.0)]


def test_inbox_exact_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_inbox returns exact list of pending dicts and raises OpenCodeError(502) on unexpected shapes."""
    paths: list[str] = []

    def _fake_get(path: str, timeout: int = 60, *, password=None):
        paths.append(path)
        return [{"id": "msg_123", "delivery": "queue"}, {"id": "msg_456", "delivery": "steer"}]

    monkeypatch.setattr(oc_client, "oc_get", _fake_get)
    items = oc_client.oc_inbox("ses_abc")
    assert paths == ["/api/session/ses_abc/inbox"]
    assert [i["id"] for i in items] == ["msg_123", "msg_456"]

    # Non-list, None, or non-dict elements fail closed with OpenCodeError(502, "read-failure").
    for bad in (None, {"items": []}, "raw", ["not-a-dict"], [{"id": "ok"}, 42]):
        monkeypatch.setattr(oc_client, "oc_get", lambda _p, _b=bad, **_kw: _b)
        with pytest.raises(oc_client.OpenCodeError) as exc_info:
            oc_client.oc_inbox("ses_abc")
        assert exc_info.value.status == 502
        assert exc_info.value.tag == "read-failure"


def test_status_and_delete_shell_raise_no_swallow(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_status and oc_delete_shell never swallow transport or HTTP errors; 404 stays already_absent."""
    # oc_status happy path
    monkeypatch.setattr(oc_client, "oc_get", lambda _p, **_kw: {"ses_1": {"running": True}})
    assert oc_client.oc_status() == (True, {"ses_1": "busy"})

    # oc_status propagates HTTP and transport errors visibly
    def _raise_http(_p, **_kw):
        raise oc_client.OpenCodeError(503, "unavailable", "down")

    monkeypatch.setattr(oc_client, "oc_get", _raise_http)
    with pytest.raises(oc_client.OpenCodeError) as exc_info:
        oc_client.oc_status()
    assert exc_info.value.status == 503

    def _raise_net(_p, **_kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(oc_client, "oc_get", _raise_net)
    with pytest.raises(urllib.error.URLError):
        oc_client.oc_status()

    # oc_status refuses non-dict payloads (no silent coercion to {})
    for bad in (None, [], "oops"):
        monkeypatch.setattr(oc_client, "oc_get", lambda _p, _b=bad, **_kw: _b)
        with pytest.raises(oc_client.OpenCodeError) as exc_info:
            oc_client.oc_status()
        assert exc_info.value.status == 502

    # oc_delete_shell: 200/204 deleted, 404 already_absent, >= 400 raises OpenCodeError, transport raises
    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_kw: (204, None))
    assert oc_client.oc_delete_shell("sh_1", "/work") == {"ok": True, "deleted": True, "shell_id": "sh_1"}

    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_kw: (404, {"message": "gone"}))
    assert oc_client.oc_delete_shell("sh_1") == {
        "ok": True,
        "deleted": False,
        "already_absent": True,
        "shell_id": "sh_1",
    }

    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_kw: (500, {"_tag": "boom", "message": "db err"}))
    with pytest.raises(oc_client.OpenCodeError) as exc_info:
        oc_client.oc_delete_shell("sh_1")
    assert exc_info.value.status == 500
    assert exc_info.value.tag == "boom"

    def _raise_req(*_a, **_kw):
        raise ConnectionResetError("reset")

    monkeypatch.setattr(oc_client, "oc_request", _raise_req)
    with pytest.raises(ConnectionResetError):
        oc_client.oc_delete_shell("sh_1")


def test_running_shells_no_deadline_display_only() -> None:
    """Q4: oc_running_shells drops the 5 s deadline, calls get(path) with 1 arg, and groups running shells for display."""
    sig = inspect.signature(oc_client.oc_running_shells)
    assert "timeout" not in sig.parameters

    seen_paths: list[str] = []

    def _one_arg_get(path: str):
        seen_paths.append(path)
        if path == "/api/debug/location":
            return {"data": [{"directory": "/repo/a"}, {"directory": "/repo/b"}]}
        if "/api/shell?" in path and "%2Frepo%2Fa" in path:
            return {
                "data": [
                    {"id": "sh1", "status": "running", "metadata": {"sessionID": "ses_1"}},
                    {"id": "sh2", "status": "exited", "metadata": {"sessionID": "ses_1"}},
                    {"id": "sh3", "status": "running", "metadata": {}},
                ]
            }
        return {"data": [{"id": "sh4", "status": "running", "metadata": {"sessionID": "ses_2"}}]}

    owners = oc_client.oc_running_shells(get=_one_arg_get)
    assert seen_paths[0] == "/api/debug/location"
    assert set(owners) == {"ses_1", "ses_2"}
    assert [s["id"] for s in owners["ses_1"]] == ["sh1"]
    assert [s["id"] for s in owners["ses_2"]] == ["sh4"]

    # Docstring explicitly states both D529-1 and Shell.Info.metadata §6.5 limits.
    doc = oc_client.oc_running_shells.__doc__ or ""
    assert "D529-1" in doc
    assert "6.5" in doc


def test_loaded_locations_and_evict_location() -> None:
    """oc_loaded_locations validates GET /api/debug/location and oc_evict_location sends URL-encoded DELETE."""
    dirs = oc_client.oc_loaded_locations(
        get=lambda path: {"data": [{"directory": "/repo/a"}, {"directory": "/repo/with space#1"}]}
        if path == "/api/debug/location"
        else None
    )
    assert dirs == ["/repo/a", "/repo/with space#1"]

    for bad in (None, {}, [{"directory": ""}], [{"directory": 123}], ["not-a-dict"]):
        with pytest.raises(ValueError, match="unexpected loaded-location list"):
            oc_client.oc_loaded_locations(get=lambda _path, payload=bad: payload)

    seen: list[tuple[str, str]] = []
    oc_client.oc_evict_location("/tmp/wt with space#1", call=lambda m, p: seen.append((m, p)))
    assert seen == [("DELETE", "/api/debug/location?location%5Bdirectory%5D=%2Ftmp%2Fwt+with+space%231")]

    for invalid in ("", None):
        with pytest.raises(ValueError, match="non-empty string"):
            oc_client.oc_evict_location(invalid, call=lambda m, p: seen.append((m, p)))  # type: ignore[arg-type]


def test_oc_wait_and_oc_delete_refuse_rowed_or_unreadable_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_wait/probe_wait and probe_delete fail closed on rowed, unknown_coverage, legacy, or unreadable Room."""
    assert oc_client.probe_wait is oc_client.oc_wait

    http_calls: list[tuple[str, str]] = []

    def _forbid_http(method: str, path: str, body=None, timeout: int = 60, *, password=None):
        http_calls.append((method, path))
        return 204, None

    monkeypatch.setattr(oc_client, "oc_request", _forbid_http)

    # Rowed session (locked 2b I-4 envelope) -> rowed_session_refused, ZERO HTTP calls
    rowed_room = _FakeRoom({"ses_rowed": {"ok": True, "data": {"id": "ses_rowed"}}})
    for fn in (
        lambda: oc_client.oc_wait("ses_rowed", room=rowed_room),
        lambda: oc_client.probe_delete("ses_rowed", room=rowed_room),
    ):
        with pytest.raises(oc_client.ProbeGuardError) as exc_info:
            fn()
        assert exc_info.value.code == "rowed_session_refused"
    assert http_calls == []

    # unknown_coverage, legacy malformed {ok: True, error: ...}, missing data, or raised exception -> room_unreadable
    bad_rooms = [
        _FakeRoom({"ses_u": {"ok": False, "code": "unknown_coverage", "message": "unreadable"}}),
        _FakeRoom({"ses_u": {"ok": True, "data": None, "error": {"code": "unknown_coverage", "message": "legacy"}}}),
        _FakeRoom({"ses_u": {"ok": True, "data": {"id": "ses_u"}, "error": {"code": "err"}}}),
        _FakeRoom(raise_exc=RuntimeError("sqlite locked")),
    ]
    for bad_room in bad_rooms:
        with pytest.raises(oc_client.ProbeGuardError) as exc_info:
            oc_client.oc_wait("ses_u", room=bad_room)
        assert exc_info.value.code == "room_unreadable"
        with pytest.raises(oc_client.ProbeGuardError) as exc_info:
            oc_client.probe_delete("ses_u", room=bad_room)
        assert exc_info.value.code == "room_unreadable"
    assert http_calls == []

    # Unrowed {ok: False, code: "not_found"} allows single oc_wait RPC; HTTP >= 400 and TimeoutError raise OpenCodeError.
    unrowed_room = _FakeRoom({"ses_probe": {"ok": False, "code": "not_found", "message": "no row"}})
    assert oc_client.oc_wait("ses_probe", room=unrowed_room, password="pw") == (204, None)
    assert http_calls == [("POST", "/api/experimental/session/ses_probe/wait")]

    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_kw: (500, {"_tag": "err", "message": "server boom"}))
    with pytest.raises(oc_client.OpenCodeError) as exc_info:
        oc_client.oc_wait("ses_probe", room=unrowed_room)
    assert exc_info.value.status == 500

    def _raise_timeout(*_a, **_kw):
        raise TimeoutError("timed out")

    monkeypatch.setattr(oc_client, "oc_request", _raise_timeout)
    with pytest.raises(oc_client.OpenCodeError) as exc_info:
        oc_client.oc_wait("ses_probe", room=unrowed_room)
    assert exc_info.value.status == 408
    assert "did not finish" in exc_info.value.message

    def _raise_url_timeout(*_a, **_kw):
        raise urllib.error.URLError(TimeoutError("socket timeout"))

    monkeypatch.setattr(oc_client, "oc_request", _raise_url_timeout)
    with pytest.raises(oc_client.OpenCodeError) as exc_info:
        oc_client.oc_wait("ses_probe", room=unrowed_room)
    assert exc_info.value.status == 408

    # Lazily opened Room closes via room.store.close(), NEVER room.close().
    lazy_room = _FakeRoom({"ses_lazy": {"ok": False, "code": "not_found", "message": "no row"}})
    fake_engine_room = type("FakeRoomCls", (), {"open": staticmethod(lambda: lazy_room)})
    monkeypatch.setitem(sys.modules, "engine.room", type("M", (), {"Room": fake_engine_room})())
    monkeypatch.setattr(oc_client, "oc_request", lambda *_a, **_kw: (204, None))
    assert oc_client.oc_wait("ses_lazy") == (204, None)
    assert lazy_room.store.closed is True


def test_oc_delete_refuses_unowned_or_rowed_children(monkeypatch: pytest.MonkeyPatch) -> None:
    """probe_delete checks every child against owned_children and Room.session before sending DELETE."""
    deletes: list[str] = []
    monkeypatch.setattr(oc_client, "oc_delete", lambda sid, *, password=None: (deletes.append(sid) or (200, {"ok": True})))

    # 1. Unowned child -> rowed_or_unowned_children, ZERO deletes
    room = _FakeRoom()
    monkeypatch.setattr(oc_client, "oc_children", lambda _sid, *, password=None: [{"id": "ses_stranger"}])
    with pytest.raises(oc_client.ProbeGuardError) as exc_info:
        oc_client.probe_delete("ses_parent", owned_children=(), room=room)
    assert exc_info.value.code == "rowed_or_unowned_children"
    assert deletes == []

    # 2. Owned child that has a Room row -> rowed_or_unowned_children, ZERO deletes
    room_rowed_kid = _FakeRoom({"ses_kid": {"ok": True, "data": {"id": "ses_kid"}}})
    monkeypatch.setattr(oc_client, "oc_children", lambda _sid, *, password=None: [{"id": "ses_kid"}])
    with pytest.raises(oc_client.ProbeGuardError) as exc_info:
        oc_client.probe_delete("ses_parent", owned_children=("ses_kid",), room=room_rowed_kid)
    assert exc_info.value.code == "rowed_or_unowned_children"
    assert deletes == []

    # 3. Owned child whose Room check is unknown_coverage -> rowed_or_unowned_children, ZERO deletes
    room_unk_kid = _FakeRoom({"ses_kid": {"ok": False, "code": "unknown_coverage", "message": "err"}})
    with pytest.raises(oc_client.ProbeGuardError) as exc_info:
        oc_client.probe_delete("ses_parent", owned_children=("ses_kid",), room=room_unk_kid)
    assert exc_info.value.code == "rowed_or_unowned_children"
    assert deletes == []

    # 4. oc_children error -> rowed_or_unowned_children, ZERO deletes
    def _boom_children(_sid, *, password=None):
        raise oc_client.OpenCodeError(500, "err", "down")

    monkeypatch.setattr(oc_client, "oc_children", _boom_children)
    with pytest.raises(oc_client.ProbeGuardError) as exc_info:
        oc_client.probe_delete("ses_parent", owned_children=("ses_kid",), room=room)
    assert exc_info.value.code == "rowed_or_unowned_children"
    assert deletes == []

    # 5. All children owned AND unrowed -> reuses single Room, performs DELETE
    lazy_room = _FakeRoom()
    open_count = 0

    def _open_once():
        nonlocal open_count
        open_count += 1
        return lazy_room

    fake_engine_room = type("FakeRoomCls", (), {"open": staticmethod(_open_once)})
    monkeypatch.setitem(sys.modules, "engine.room", type("M", (), {"Room": fake_engine_room})())
    monkeypatch.setattr(oc_client, "oc_children", lambda _sid, *, password=None: [{"id": "ses_kid"}])
    assert oc_client.probe_delete("ses_parent", owned_children=("ses_kid",)) == (200, {"ok": True})
    assert open_count == 1
    assert lazy_room.calls == ["ses_parent", "ses_kid"]
    assert lazy_room.store.closed is True
    assert deletes == ["ses_parent"]


def test_oc_delete_primitive_is_one_delete_guards_in_probe_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_delete is strictly a pure 1-HTTP-call primitive (Unit 7 purge); guards live in probe_delete."""
    calls: list[tuple[str, str, str | None]] = []

    def _fake_request(method: str, path: str, body=None, timeout: int = 60, *, password=None):
        calls.append((method, path, password))
        return 200, {"deleted": True}

    monkeypatch.setattr(oc_client, "oc_request", _fake_request)
    monkeypatch.setattr(oc_client, "oc_children", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not call oc_children")))
    monkeypatch.setattr(oc_client, "_require_unrowed_in_room", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not check Room")))

    status, body = oc_client.oc_delete("ses_rowed_for_purge", password="explicit-pw")
    assert (status, body) == (200, {"deleted": True})
    assert calls == [("DELETE", "/api/session/ses_rowed_for_purge", "explicit-pw")]


def test_no_history_paging_or_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """prompt_evidence and confirm_prompt are deleted; oc_inbox never pages /message history."""
    assert not hasattr(oc_client, "prompt_evidence")
    assert not hasattr(oc_client, "confirm_prompt")

    seen: list[str] = []

    def _fake_raw(method: str, path: str, body=None, timeout: int = 60, *, password=None):
        seen.append(f"{method} {path}")
        return 200, {"data": [{"id": "msg_only_inbox"}]}

    monkeypatch.setattr(oc_client, "oc_raw", _fake_raw)
    assert oc_client.oc_inbox("ses_abc") == [{"id": "msg_only_inbox"}]
    assert seen == ["GET /api/session/ses_abc/inbox"]


def test_opencode_confirmed_model_column_never_stored() -> None:
    """3a half: oc_client.py has zero SQLite/sessions.model writes and never treats GET /api/session/<id> as process state."""
    source = Path(oc_client.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
    assert "sqlite3" not in imported_modules
    assert "sessions.model" not in source
    assert "UPDATE sessions" not in source
    assert "INSERT INTO sessions" not in source
    # oc_session is a single pure GET display helper; no function in oc_client interprets 404 as 'gone'.
    assert "already_absent" not in inspect.getsource(oc_client.oc_session)


def test_password_from_service_config_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """L376: _password ignores ambient OPENCODE_PASSWORD/OPENCODE_SERVER_PASSWORD, reads service.json at the act, supports explicit password=."""
    assert not hasattr(oc_client, "_auth")

    svc_file = tmp_path / "service.json"
    svc_file.write_text(json.dumps({"password": "file-pw-1"}), encoding="utf-8")
    monkeypatch.setattr(oc_client, "SERVICE_CONFIG", str(svc_file))
    monkeypatch.setenv("OPENCODE_PASSWORD", "ambient-override-1")
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "ambient-override-2")

    assert oc_client._password() == "file-pw-1"
    expected_hdr_1 = "Basic " + base64.b64encode(b"opencode:file-pw-1").decode()
    assert oc_client.auth_header() == expected_hdr_1

    # No module-level caching: updated service.json is read at the act.
    svc_file.write_text(json.dumps({"password": "file-pw-2"}), encoding="utf-8")
    assert oc_client._password() == "file-pw-2"
    expected_hdr_2 = "Basic " + base64.b64encode(b"opencode:file-pw-2").decode()
    assert oc_client.auth_header() == expected_hdr_2

    # Explicit password= works for throwaway probes and rejects empty/non-string values.
    assert oc_client._password(password="throwaway-probe-pw") == "throwaway-probe-pw"
    expected_probe_hdr = "Basic " + base64.b64encode(b"opencode:throwaway-probe-pw").decode()
    assert oc_client.auth_header(password="throwaway-probe-pw") == expected_probe_hdr
    for bad_pw in ("", 123):
        with pytest.raises(ValueError, match="explicit OpenCode password"):
            oc_client._password(password=bad_pw)  # type: ignore[arg-type]

    # Malformed JSON, missing/empty password, or missing file raise visibly (never fall back to env).
    svc_file.write_text("{not-json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        oc_client._password()

    for bad_payload in ({}, {"password": ""}, {"password": 123}, ["not-dict"]):
        svc_file.write_text(json.dumps(bad_payload), encoding="utf-8")
        with pytest.raises(ValueError, match="password"):
            oc_client._password()

    svc_file.unlink()
    with pytest.raises(FileNotFoundError):
        oc_client._password()
