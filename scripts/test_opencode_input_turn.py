"""Proof B for KAP9LR: real Room and OpenCode client, replacing only the HTTP transport."""
from __future__ import annotations

from copy import deepcopy
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

import oc_client
from engine.room import Room
from engine.state import cutover, messages
from engine.store import Store


SID = "ses_input_turn"
NATIVE_ID = "msg_k"
IDLE_AT = 1_797_817_000.0
TURN_KEYS = {
    "message_id", "session_id", "native_id", "message_state", "state", "source",
    "outcome", "idle_id", "idle_at", "error", "reason",
}


def _message(store, *, sid=SID, native_id=NATIVE_ID, state="passed"):
    with store.write("state") as tx:
        row, _ = messages.insert_message(
            tx, key=f"input:{sid}:{native_id}:{state}", kind="steer", sender="engine",
            to=sid, body="One input", delivery="steer", wake="now", now=100,
        )
        tx.execute(
            "UPDATE messages SET state=?, passed_to=?, native_id=?, passed_at=100 WHERE id=?",
            (state, sid, native_id, row["id"]),
        )
    return row["id"]


def _idle(mid, outcome="succeeded", **kwargs):
    return {"id": mid, "type": "idle", "time": {"created": IDLE_AT * 1000}, "outcome": outcome, **kwargs}


def _page(rows, next_cursor=None):
    return 200, {"data": rows, "cursor": {"next": next_cursor, "previous": None}}


def _full_page(*rows):
    return [*rows, *({"id": f"msg_filler_{i}", "type": "assistant"} for i in range(oc_client.PAGE - len(rows)))]


class NativeTransport:
    """Native inbox and seq-ordered pages; every unexpected request is a test failure."""

    def __init__(self, store):
        self.store = store
        self.calls = []
        self.inbox = (200, {"data": []})
        self.pages = {None: _page([{"id": NATIVE_ID, "type": "user"}])}
        self.prior_idle = _idle("msg_z_prior_idle")

    def raw(self, method, path, body=None, timeout=None, **kwargs):
        assert method == "GET" and body is None and timeout is None
        assert kwargs in ({}, {"password": None})
        self.calls.append(path)
        url = urlsplit(path)
        query = parse_qs(url.query, keep_blank_values=True)
        if url.path == "/api/session/active":
            # Only the unchanged Room.session observation uses this existing
            # session-wide read inside its snapshot; per-input reads never do.
            assert not query
            return 200, {"data": {}}
        assert self.store._tx is None and self.store._read_tx is None
        if unquote(url.path) == f"/api/session/{SID}/inbox":
            assert not query
            result = self.inbox
        elif unquote(url.path) == f"/api/session/{SID}/message":
            if "type" in query:
                # Existing session-wide reads reproduce the prior-turn idle trap.
                assert query["order"] == ["desc"]
                if query["type"] == ["assistant"]:
                    assert query["limit"] == ["10"]
                    return _page([])
                assert query == {"type": ["idle"], "order": ["desc"], "limit": ["1"]}
                return _page([self.prior_idle])
            assert query.get("limit") == [str(oc_client.PAGE)]
            if "cursor" in query:
                assert set(query) == {"cursor", "limit"}
                cursor = query["cursor"][0]
            else:
                assert query == {"order": ["desc"], "limit": [str(oc_client.PAGE)]}
                cursor = None
            result = self.pages[cursor]
        else:
            raise AssertionError(f"Unexpected native request: {path}")
        if isinstance(result, Exception):
            raise result
        return deepcopy(result)

    def message_calls(self):
        return [path for path in self.calls if urlsplit(path).path.endswith("/message")]


@pytest.fixture
def native(monkeypatch):
    with Store.memory() as store:
        for _, ensure in cutover.KEPT_SCHEMA_ENSURERS:
            ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES (?, 'opencode', 'worker', 0, 0, 0)", (SID,),
            )
        mid = _message(store)
        transport = NativeTransport(store)
        monkeypatch.setattr(oc_client, "oc_raw", transport.raw)
        yield store, Room.over(store), mid, transport


def _data(room, mid, *, state, source):
    answer = room.opencode_input_turn(mid)
    assert answer["ok"], answer
    data = answer["data"]
    assert set(data) == TURN_KEYS
    assert (data["state"], data["source"]) == (state, source)
    assert bool(data["reason"]) == (state == "not_known")
    if state != "turn_ended":
        assert all(data[key] is None for key in ("outcome", "idle_id", "idle_at", "error"))
    return data


@pytest.mark.parametrize("inbox_type", [None, "user"])
def test_inbox_first_ignores_session_idle_and_prior_turn_outcome(native, inbox_type):
    store, room, mid, transport = native
    # The earlier turn's marker has a lexically newer ID and a much later timestamp
    # than this input's passed_at. Neither can establish this input's completion.
    transport.inbox = (200, {"data": [{"id": NATIVE_ID, "type": inbox_type}]})
    session = room.session(SID, live=True)["data"]
    assert session["turn"] == "idle"
    assert session["last_turn_outcome"]["outcome"] == "succeeded"
    transport.calls.clear()
    before = [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
    data = _data(room, f"M-{mid}", state="in_inbox", source="opencode_inbox")
    assert (data["message_id"], data["session_id"], data["native_id"], data["message_state"]) == (
        mid, SID, NATIVE_ID, "passed",
    )
    assert transport.calls == [f"/api/session/{SID}/inbox"]
    assert [dict(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == before


def test_promoted_running_or_restart_recovering_is_open_without_a_later_idle(native):
    _, room, mid, transport = native
    transport.pages[None] = _page([
        {"id": "msg_in_progress", "type": "assistant"},
        {"info": {"id": NATIVE_ID, "type": "user"}},
        _idle("msg_earlier_idle", "failed"),
    ], "unused-after-match")
    _data(room, mid, state="turn_open", source="opencode_message")
    assert len(transport.message_calls()) == 1
    assert transport.calls[0].endswith("/inbox")


def test_multiple_pages_and_turns_select_first_idle_after_exact_input_and_stop(native):
    store, room, mid, transport = native
    second_mid = _message(store, native_id="msg_k2")
    first_idle = _idle("msg_I1", "failed", error={
        "type": "provider.invalid-request", "message": "Earlier input failed", "status": 400, "retryAfterMs": 123,
    })
    transport.pages = {
        None: _page(_full_page(_idle("msg_I2"), {"id": "msg_k2", "type": "user"}), "opaque page 2 & value"),
        "opaque page 2 & value": _page([
            {"info": first_idle},
            {"id": NATIVE_ID, "type": "user"},
            _idle("msg_before_input", "interrupted"),
        ], "must-not-fetch-page-3"),
    }
    data = _data(room, mid, state="turn_ended", source="opencode_message")
    assert (data["outcome"], data["idle_id"], data["idle_at"], data["reason"]) == (
        "failed", "msg_I1", IDLE_AT, None,
    )
    assert data["error"] == {
        "type": "provider.invalid-request", "message": "Earlier input failed", "status": 400, "retry_after_ms": 123,
    }
    assert len(transport.message_calls()) == 2
    assert parse_qs(urlsplit(transport.message_calls()[1]).query) == {
        "cursor": ["opaque page 2 & value"], "limit": ["200"],
    }
    transport.calls.clear()
    data = _data(room, second_mid, state="turn_ended", source="opencode_message")
    assert (data["outcome"], data["idle_id"]) == ("succeeded", "msg_I2")
    assert len(transport.message_calls()) == 1


@pytest.mark.parametrize("outcome", ["succeeded", "failed", "interrupted"])
def test_known_outcomes_and_optional_idle_fields(native, outcome):
    _, room, mid, transport = native
    transport.pages[None] = _page([
        {"type": "idle", "outcome": outcome},
        {"info": {"type": "user"}, "id": NATIVE_ID},
    ])
    data = _data(room, mid, state="turn_ended", source="opencode_message")
    assert data["outcome"] == outcome
    assert all(data[key] is None for key in ("idle_id", "idle_at", "error", "reason"))


@pytest.mark.parametrize("reply,reason", [
    ((404, {"message": "Missing session"}), "oc_inbox failed:"),
    ((500, {"message": "Unavailable"}), "oc_inbox failed:"),
    (TimeoutError("Native inbox timed out"), "oc_inbox failed: Native inbox timed out"),
    (ValueError("Invalid JSON"), "oc_inbox failed: Invalid JSON"),
    *(( (200, {"data": value}), "oc_inbox failed:") for value in (None, {}, [False])),
    ((200, {"data": [{"id": NATIVE_ID, "type": "assistant"}]}), "unexpected type 'assistant'"),
])
def test_inbox_failures_are_unknown_without_history(native, reply, reason):
    _, room, mid, transport = native
    transport.inbox = reply
    data = _data(room, mid, state="not_known", source="opencode_live")
    assert reason in data["reason"]
    assert transport.message_calls() == []


@pytest.mark.parametrize("reply,reason", [
    ((404, {"message": "Missing session"}), "404"),
    ((500, {"message": "Unavailable"}), "500"),
    (RuntimeError("Native history unavailable"), "Native history unavailable"),
    *(( (200, value), "payload") for value in (None, [], "not an object")),
    *(( (200, {"data": value}), "data") for value in (None, {}, "not a list", [False])),
    (_page([{"id": NATIVE_ID, "type": "assistant"}]), "unexpected message type 'assistant'"),
    (_page([_idle("msg_future", "future-outcome"), {"id": NATIVE_ID, "type": "user"}]), "unexpected OpenCode idle outcome"),
    (_page([]), "not found in OpenCode session inbox or message history"),
])
def test_history_failures_and_absence_are_unknown(native, reply, reason):
    _, room, mid, transport = native
    transport.pages[None] = reply
    data = _data(room, mid, state="not_known", source="opencode_live")
    assert reason in data["reason"]
    assert transport.calls[0].endswith("/inbox")


@pytest.mark.parametrize("next_cursor", [123, False, [], {}])
def test_non_string_cursor_is_unknown(native, next_cursor):
    _, room, mid, transport = native
    transport.pages[None] = _page(_full_page(), next_cursor)
    data = _data(room, mid, state="not_known", source="opencode_live")
    assert "cursor" in data["reason"]
    assert len(transport.message_calls()) == 1


def test_repeated_cursor_is_unknown_and_short_page_ends_scan(native):
    _, room, mid, transport = native
    transport.pages = {
        None: _page(_full_page(), "same-cursor"),
        "same-cursor": _page(_full_page(), "same-cursor"),
    }
    data = _data(room, mid, state="not_known", source="opencode_live")
    assert "cursor" in data["reason"]
    assert len(transport.message_calls()) == 2
    transport.calls.clear()
    transport.pages = {None: _page([], "unused-cursor")}
    _data(room, mid, state="not_known", source="opencode_live")
    assert len(transport.message_calls()) == 1


@pytest.mark.parametrize("field,value,reason", [
    ("state", "waiting", "message state is 'waiting', not 'passed'"),
    ("state", "passing", "message state is 'passing', not 'passed'"),
    ("state", "not known", "message state is 'not known', not 'passed'"),
    ("state", "returned", "message state is 'returned', not 'passed'"),
    ("passed_to", None, "message has no passed_to session"),
    ("passed_to", "ses_absent", "passed_to session 'ses_absent' has no session row"),
    ("native_id", None, "message has no native_id"),
])
def test_pre_http_unknown_facts(native, field, value, reason):
    store, room, mid, transport = native
    with store.write("state") as tx:
        tx.execute(f"UPDATE messages SET {field}=? WHERE id=?", (value, mid))
    data = _data(room, mid, state="not_known", source="message_state")
    assert data["reason"] == reason
    assert transport.calls == []


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_non_opencode_engine_refuses_before_message_state_classification(native, engine):
    store, room, mid, transport = native
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET engine=? WHERE id=?", (engine, SID))
        tx.execute("UPDATE messages SET state='waiting' WHERE id=?", (mid,))
    answer = room.opencode_input_turn(mid)
    assert not answer["ok"]
    assert answer["error"] == {
        "code": "invalid_argument", "message": f"message M-{mid} targets engine {engine!r}, not 'opencode'",
    }
    assert transport.calls == []


@pytest.mark.parametrize("message_id,code", [(999999, "not_found"), (True, "invalid_argument"), ("bad", "invalid_argument")])
def test_missing_or_invalid_message_id_refuses_without_http(native, message_id, code):
    _, room, _, transport = native
    answer = room.opencode_input_turn(message_id)
    assert not answer["ok"] and answer["error"]["code"] == code
    assert transport.calls == []
