"""Context revision 5: real Room and client, substituting only the inert oc_raw boundary.

Catalog answers depend on the decoded native Location query, not the caller's expected
answer. No native session is created or moved; the move witness changes fixture state.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import io
import json
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from engine.room import Room, _SnapshotTx
import oc_ask
import oc_claude
import oc_client
import oc_room
import oc_seat
from test_opencode_context_truth import _make_full_store, _seed_session, _valid_asst


SID = "ses_context_location"
DIRECTORY_A = "/native/Location A"
DIRECTORY_B = "/native/Location B & project/ "
COMPLETED = 1_797_612_000.0
LC_KEYS = {
    "state", "source", "message_id", "model", "provider_id", "model_id",
    "tokens", "window", "window_basis", "measured_at", "reason",
}


def assistant(mid="msg_completed", completed=COMPLETED):
    return _valid_asst(
        mid, completed_ms=completed * 1000, provider_id="openai",
        model_id="gpt-6.1-sol", inp=100_000, cread=200_000, cwrite=150_000,
        out=12_345, reas=6_789,
    )


def catalog(limit):
    return [{"providerID": "openai", "id": "gpt-6.1-sol", "limit": limit}]


class NativeTransport:
    """Native envelopes and directory-indexed catalogs; every unexpected route fails."""

    def __init__(self, store):
        self.store = store
        self.calls = []
        self.events = []
        self.messages = [assistant()]
        self.idle = [{
            "id": "msg_idle_failed", "type": "idle",
            "time": {"created": (COMPLETED + 1) * 1000},
            "outcome": "failed",
            "error": {"type": "provider.invalid-request", "message": "context wall", "status": 400},
        }]
        self.session = (200, {"data": {
            "id": SID, "location": {"directory": DIRECTORY_B},
            "model": {"providerID": "other", "id": "session-selected-model"},
        }})
        self.catalogs = {
            None: (200, {"data": catalog({"context": 1_000_000})}),
            DIRECTORY_A: (200, {"data": catalog({"context": 900_000})}),
            DIRECTORY_B: (200, {"data": catalog({"context": 600_000})}),
        }

    def raw(self, method, path, body=None, timeout=None, **kwargs):
        assert method == "GET" and body is None and timeout is None
        self.calls.append((method, path))
        self.events.append(("http", path))
        url = urlsplit(path)
        query = parse_qs(url.query, keep_blank_values=True)
        if url.path == "/api/session/active":
            # The existing bulk active-list observation may run within its own snapshot.
            return 200, {"data": {}}
        assert self.store._tx is None and self.store._read_tx is None
        if url.path == f"/api/session/{SID}/message":
            kind = query["type"][0]
            assert query["order"] == ["desc"]
            assert query["limit"] == (["10"] if kind == "assistant" else ["1"])
            rows = self.messages if kind == "assistant" else self.idle
            # A real cursor is deliberately offered at the bound: no history paging is allowed.
            return 200, {"data": deepcopy(rows[:int(query["limit"][0])]),
                         "cursor": {"next": "unneeded-history", "previous": None}}
        if unquote(url.path) == f"/api/session/{SID}":
            result = self.session
        elif url.path == "/api/model":
            directory = query.get("location[directory]", [None])[0]
            result = self.catalogs[directory]
        else:
            raise AssertionError(f"Unexpected native request: {path}")
        if isinstance(result, Exception):
            raise result
        return deepcopy(result)

    def context_paths(self):
        return [path for _, path in self.calls if path != "/api/session/active"]


@pytest.fixture
def native(monkeypatch):
    store = _make_full_store()
    _seed_session(store, SID, requested_model="other/requested-model")
    transport = NativeTransport(store)
    monkeypatch.setattr(oc_client, "oc_raw", transport.raw)
    try:
        yield store, Room.over(store), transport
    finally:
        store.close()


def assert_partial(data, reason):
    lc = data["live_context"]
    assert set(lc) == LC_KEYS
    assert lc == {
        "state": "not_known", "source": "opencode_live", "message_id": "msg_completed",
        "model": "openai/gpt-6.1-sol", "provider_id": "openai", "model_id": "gpt-6.1-sol",
        "tokens": 450_000, "window": None, "window_basis": None,
        "measured_at": COMPLETED, "reason": reason,
    }
    assert data["tokens"] == assistant()["tokens"]
    assert data["idle_since"] == COMPLETED
    assert data["last_turn_outcome"]["outcome"] == "failed"
    assert data["last_turn_outcome"]["id"] == "msg_idle_failed"


def test_context_uses_exact_native_session_location_for_equal_model_ids(native):
    _, room, transport = native
    data = room.session(SID, live=True)["data"]
    lc = data["live_context"]
    # This is the ordinary old-code red: bare /api/model returns 1,000,000, not B's 600,000.
    assert lc["window"] == 600_000
    assert lc["tokens"] == 450_000
    assert lc["tokens"] / lc["window"] == 0.75
    assert lc["model"] == "openai/gpt-6.1-sol"
    assert set(lc) == LC_KEYS
    paths = transport.context_paths()
    assert len(paths) == 4
    assert paths[2] == f"/api/session/{SID}"
    assert parse_qs(urlsplit(paths[3]).query) == {"location[directory]": [DIRECTORY_B]}
    assert [path for _, path in transport.calls if path == "/api/model"] == []


SESSION_FAILURES = [
    (RuntimeError("native transport failed"), "oc_session() failed: native transport failed"),
    ((404, {"_tag": "SessionNotFoundError", "message": "native session missing"}),
     "oc_session() failed: HTTP 404 SessionNotFoundError: native session missing"),
    ((503, {"_tag": "ServiceUnavailableError", "message": "native read unavailable"}),
     "oc_session() failed: HTTP 503 ServiceUnavailableError: native read unavailable"),
    ((200, {"data": []}),
     "oc_session() failed: HTTP 502 read-failure: OpenCode /api/session returned non-object payload"),
    ((200, {"data": {}}), "oc_session() returned a different or missing session id"),
    ((200, {"data": {"id": "ses_other"}}), "oc_session() returned a different or missing session id"),
    *[((200, {"data": {"id": SID, **location}}),
       "native session location is missing or not an object")
      for location in ({}, {"location": None}, {"location": []}, {"location": "folder"})],
    *[((200, {"data": {"id": SID, "location": location}}),
       "native session location.directory is missing or not a nonblank string")
      for location in ({}, *({"directory": value} for value in (None, True, 123, "", " \t\n")))],
]


@pytest.mark.parametrize("reply,reason", SESSION_FAILURES)
def test_context_native_session_location_failures_keep_partial_facts(native, reply, reason):
    _, room, transport = native
    transport.session = reply
    assert_partial(room.session(SID, live=True)["data"], reason)
    assert len(transport.context_paths()) == 3
    assert not any(urlsplit(path).path == "/api/model" for _, path in transport.calls)


MODEL_FAILURES = [
    (RuntimeError("catalog transport failed"), "oc_models() failed: catalog transport failed"),
    ((503, {"_tag": "ServiceUnavailableError", "message": "catalog unavailable"}),
     "oc_models() failed: HTTP 503 ServiceUnavailableError: catalog unavailable"),
    ((404, {"_tag": "LocationNotFoundError", "message": "native Location rejected"}),
     "oc_models() failed: HTTP 404 LocationNotFoundError: native Location rejected"),
    *[((200, {"data": value}),
       "oc_models() failed: HTTP 502 read-failure: OpenCode /api/model returned unexpected shape")
      for value in (None, {}, "invalid", [False])],
    *[((200, {"data": value}), "live GET /api/model omits exact ('openai', 'gpt-6.1-sol')")
      for value in ([], [{"providerID": "other", "id": "gpt-6.1-sol"}],
                    [{"providerID": "openai", "id": "different"}])],
    ((200, {"data": [{"providerID": "openai", "id": "gpt-6.1-sol"}]}),
     "live GET /api/model entry ('openai', 'gpt-6.1-sol') lacks limit"),
    ((200, {"data": catalog({"context": True, "input": 600000.0})}),
     "live GET /api/model entry ('openai', 'gpt-6.1-sol') has no positive limit.input/limit.context"),
]


@pytest.mark.parametrize("reply,reason", MODEL_FAILURES)
def test_context_model_read_failures_keep_partial_facts(native, reply, reason):
    _, room, transport = native
    transport.catalogs[DIRECTORY_B] = reply
    assert_partial(room.session(SID, live=True)["data"], reason)
    assert len(transport.context_paths()) == 4
    models = [path for _, path in transport.calls if urlsplit(path).path == "/api/model"]
    assert len(models) == 1
    assert parse_qs(urlsplit(models[0]).query) == {"location[directory]": [DIRECTORY_B]}


def test_context_reads_current_location_after_native_move(native):
    _, room, transport = native
    for directory, window in ((DIRECTORY_A, 900_000), (DIRECTORY_B, 600_000)):
        transport.session[1]["data"]["location"]["directory"] = directory
        transport.calls.clear()
        lc = room.opencode_live_context(SID)["data"]
        assert (lc["window"], lc["tokens"], lc["measured_at"]) == (window, 450_000, COMPLETED)
        paths = transport.context_paths()
        assert len(paths) == 3 and paths[1] == f"/api/session/{SID}"
        assert parse_qs(urlsplit(paths[2]).query)["location[directory]"] == [directory]


@pytest.mark.parametrize("limit,window,basis", [
    ({"input": 500_000}, 500_000, "limit.input"),
    ({"context": 600_000}, 600_000, "limit.context"),
    ({"context": 600_000, "input": 500_000}, 500_000, "limit.input"),
    ({"context": 600_000, "input": 600_000}, 600_000, "limit.context"),
    ({"context": 600_000, "input": 700_000}, 600_000, "limit.context"),
    ({"context": False, "input": 500_000}, 500_000, "limit.input"),
    ({"context": 600000.0, "input": 500_000}, 500_000, "limit.input"),
    ({"context": 600_000, "input": True}, 600_000, "limit.context"),
    ({"context": 600_000, "input": 500000.0}, 600_000, "limit.context"),
    ({"context": -1, "input": 0}, None, None),
])
def test_context_preserves_selector_formula_and_window_rules(native, limit, window, basis):
    _, room, transport = native
    transport.catalogs[DIRECTORY_B] = (200, {"data": catalog(limit)})
    # Maximum completion time, not response order; first encountered equal time wins.
    selected = assistant("msg_selected")
    selected["tokens"].update(input=100000.25)
    selected["tokens"]["cache"].update(write=150000.5)
    tied = assistant("msg_tied")
    tied["tokens"]["input"] = 1
    wrapped = {"id": "msg_outer", "info": selected}
    transport.messages = [assistant("msg_older", COMPLETED - 10), wrapped, tied,
                          assistant("msg_calling", COMPLETED + 20)]
    lc = room.opencode_live_context(SID, before="msg_calling")["data"]
    assert (lc["message_id"], lc["tokens"], lc["measured_at"]) == ("msg_selected", 450001, COMPLETED)
    assert (lc["window"], lc["window_basis"]) == (window, basis)
    assert lc["model"] == "openai/gpt-6.1-sol"

    # The same real selector rejects every invalid consumed scalar, including bool and nonfinite values.
    for path in (("time", "completed"), ("tokens", "input"), ("tokens", "output"),
                 ("tokens", "reasoning"), ("tokens", "cache", "read"), ("tokens", "cache", "write")):
        for value in (True, float("nan"), float("inf"), "1", None):
            bad = assistant("msg_bad")
            target = bad
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            transport.messages = [bad]
            transport.calls.clear()
            absent = room.opencode_live_context(SID)["data"]
            assert absent["state"] == "not_known" and absent["tokens"] is None
            assert len(transport.context_paths()) == 1
    for path in (("input",), ("output",), ("reasoning",), ("cache", "read"), ("cache", "write")):
        bad = assistant()
        target = bad["tokens"]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = -1
        transport.messages = [bad]
        assert room.opencode_live_context(SID)["data"]["tokens"] is None

    for change in ({"tokens": None}, {"tokens": {}}, {"model": {}},
                   {"type": "user"}, {"type": None, "role": "user"}):
        transport.messages = [{**assistant(), **change}]
        transport.calls.clear()
        assert room.opencode_live_context(SID)["data"]["state"] == "not_known"
        assert len(transport.context_paths()) == 1
    transport.messages = [None, "invalid", {"info": {**assistant(), "id": None}, "id": "msg_outer"}]
    assert room.opencode_live_context(SID)["data"]["message_id"] == "msg_outer"
    transport.messages = [{**assistant(), "type": None, "role": "assistant"}]
    assert room.opencode_live_context(SID)["data"]["tokens"] == 450_000
    transport.messages = [assistant("msg_calling")]
    assert "before calling step" in room.opencode_live_context(SID, before="msg_calling")["data"]["reason"]
    transport.messages = [{**assistant(f"msg_error_{i}"), "tokens": None} for i in range(10)] + [assistant()]
    transport.calls.clear()
    assert room.opencode_live_context(SID)["data"]["tokens"] is None
    assert len(transport.context_paths()) == 1


def test_context_location_reads_stay_off_snapshot_and_out_of_bulk(native, monkeypatch):
    store, room, transport = native
    original_snapshot, original_write = store.read_snapshot, store.write

    @contextmanager
    def snapshot():
        with original_snapshot() as snap:
            transport.events.append(("snapshot", "enter"))
            yield snap
        transport.events.append(("snapshot", "exit"))

    @contextmanager
    def write(*args, **kwargs):
        transport.events.append(("write", "enter"))
        with original_write(*args, **kwargs) as tx:
            yield tx
        transport.events.append(("write", "exit"))

    monkeypatch.setattr(store, "read_snapshot", snapshot)
    monkeypatch.setattr(store, "write", write)
    data = room.session(SID, live=True)["data"]
    assert data["live_context"]["state"] == "measured"
    first_http = next(i for i, event in enumerate(transport.events) if event[0] == "http")
    assert transport.events.index(("snapshot", "exit")) < first_http
    assert len(transport.calls) == 5  # Four extractor reads plus the existing active observation.
    for key in ("model", "context_tokens", "context_window", "context_at", "cwd"):
        assert data[key] is None
    stored = store.read("SELECT model, context_tokens, context_window, context_at, cwd FROM sessions WHERE id = ?", (SID,))[0]
    assert all(stored[key] is None for key in stored.keys())
    assert set(json.loads(json.dumps(data))["live_context"]) == LC_KEYS

    transport.calls.clear()
    assert room.session(SID, live=False)["data"]["live_context"] is None
    with store.read_snapshot() as snap:
        assert room.session(SID, tx=_SnapshotTx(snap), live=True)["data"]["live_context"] is None
    with store.write("state") as tx:
        assert room.session(SID, tx=tx, live=True)["data"]["live_context"] is None
    assert transport.calls == []
    # [ap:40QKKD] rev 5 §2.2: Room.open_sessions deleted and replaced by Room.running_sessions.
    bulk = room.running_sessions(live=True)
    assert bulk["ok"] and bulk["items"][0]["live_context"] is None
    assert transport.calls in ([], [("GET", "/api/session/active")])
    transport.calls.clear()
    assert room.running_sessions(live=False)["ok"]
    assert transport.calls == []


def test_context_consumers_share_location_window_and_unknown(native, monkeypatch):
    store, room, transport = native
    data = json.loads(json.dumps(room.session(SID, live=True)["data"]))
    fraction, why, tokens, window = oc_seat._read_opencode_self_fork_fill_detail(
        SID, before="msg_calling", room=room,
    )
    assert (fraction, why, tokens, window) == (0.75, None, 450_000, 600_000)
    assert oc_seat.read_opencode_self_fork_fill(SID, before="msg_calling", room=room) == (0.75, None)
    guard = oc_claude.evaluate_context_guard(data)
    assert guard["state"] == "refuse" and guard["effective_window"] == 600_000
    assert guard["refusal_line"] == 0.7
    assert guard["crossed_line"] == 0.7
    assert guard["refuse"] == 0.7
    assert guard["profile_window"] is None
    assert guard["profile_name"] == "GPT-6 / GPT-6.1 (Astra, Sol, Luna)"
    reading = oc_ask.context_reading(session=data)
    assert reading["fraction"] == 0.75 and reading["window"] == 600_000
    assert reading["refusal_line"] == 0.7
    assert reading["crossed_line"] == 0.7
    assert reading["refuse"] == 0.7
    assert reading["profile_window"] is None
    assert reading["profile_name"] == "GPT-6 / GPT-6.1 (Astra, Sol, Luna)"
    with pytest.raises(oc_ask.Refused, match="context_past_land_by") as exc_info:
        oc_ask.context_guard(SID, reading)
    assert "past its refusal line (70%)" in str(exc_info.value)
    assert "land-by" not in str(exc_info.value)
    forced_lines: list[str] = []
    assert oc_ask.context_guard(SID, reading, force=True, out=forced_lines.append) is None
    assert len(forced_lines) == 1 and "70%" in forced_lines[0] and "refusal line" in forced_lines[0]

    transport.session = (200, {"data": {"id": SID}})
    unknown = room.session(SID, live=True)["data"]
    assert_partial(unknown, "native session location is missing or not an object")
    assert oc_claude.evaluate_context_guard(unknown)["state"] == "not_known"
    unknown_reading = oc_ask.context_reading(session=unknown)
    assert unknown_reading["state"] == "not_known"
    assert unknown_reading["refusal_line"] is None
    assert unknown_reading["profile_window"] is None
    assert unknown_reading["profile_name"] is None
    assert oc_ask.context_guard(SID, unknown_reading, force=False) is None
    fill, reason, used, denominator = oc_seat._read_opencode_self_fork_fill_detail(
        SID, before="msg_calling", room=room,
    )
    assert fill is None and used is None and denominator is None
    assert reason == "native session location is missing or not an object"

    # Real notice owner: failed denominator enrichment neither blocks emission nor changes keys/fences.
    original_write = store.write

    @contextmanager
    def tracked_write(*args, **kwargs):
        transport.events.append(("write", "enter"))
        with original_write(*args, **kwargs) as tx:
            yield tx
        transport.events.append(("write", "exit"))

    monkeypatch.setattr(store, "write", tracked_write)
    payload = {"session_id": SID, "event_id": "evt_context_location",
               "created_ms": (COMPLETED + 2) * 1000,
               "error": {"type": "provider.invalid-request", "message": "context wall", "status": 400}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    transport.calls.clear()
    transport.events.clear()
    emitted = oc_room._report_turn_failure(room, {}, env={"OPENCODE_SESSION_ID": SID})
    assert emitted["ok"] and emitted["data"]["emitted"]
    notice = store.read("SELECT key, body FROM messages WHERE key = ?",
                        (f"turn-error:{SID}:evt_context_location:role:primary",))[0]
    assert "last measured context: not known (native session location is missing or not an object)" in notice["body"]
    assert len(transport.calls) == 2  # Assistant, exact session; no idle, active or catalog.
    assert max(i for i, event in enumerate(transport.events) if event[0] == "http") < transport.events.index(("write", "enter"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert not oc_room._report_turn_failure(room, {}, env={"OPENCODE_SESSION_ID": SID})["data"]["emitted"]
    # [ap:40QKKD] rev 5 §2.1/§5.3: close_requested_at retired; OpenCode ended_by_act is live_state='stopped'
    # and _report_turn_failure suppresses act-stopped rows with skipped='session_stopped'.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = ?", (SID,))
    transport.calls.clear()
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**payload, "event_id": "evt_after_close"})))
    assert oc_room._report_turn_failure(room, {}, env={"OPENCODE_SESSION_ID": SID})["data"]["skipped"] == "session_stopped"
    assert transport.calls == []
