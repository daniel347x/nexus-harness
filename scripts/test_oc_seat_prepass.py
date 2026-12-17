"""OpenCode read-once journey and frozen accounting, entirely inert public-client fixtures.

No live feature sessions, Claude execution, restarts or process signals. The fixture copies native payloads,
not a production substitute for native fork; all unexpected transports fail locally.
"""
import copy
import io
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_client
import oc_common
import oc_pack
import oc_seat as S

BASE = "ses_12345678abcdefghijklmno"


def call(mid, at, *, input=10, read=0, write=0, completed=True, text="done", cost=.01):
    return {"id": mid, "type": "assistant", "time": {"created": at, **({"completed": at + 1} if completed else {})},
            "cost": cost, "tokens": {"input": input, "output": 5, "reasoning": 1, "cache": {"read": read, "write": write}},
            "content": [{"type": "text", "text": text}]}


def run(fn, *args, **kw):
    out = io.StringIO()
    with redirect_stdout(out):
        result = fn(*args, **kw)
    return result, out.getvalue()


def fork_args(**kw):
    return SimpleNamespace(**{"base": BASE, "socket": "[ap:JOB]", "parent_seat": None, "title": "author",
                              "no_wait": True, "timeout": 1, "force": False, "variant": None, "target": None,
                              "model": None, **kw})


def resume_args(sid=BASE, **kw):
    return SimpleNamespace(**{"sid": sid, "socket": "[ap:EXT]", "extend": False, "model": None, "force": False,
                              "window": 872000, "land_by": .65, "check_only": False, "variant": None,
                              "no_wait": True, "timeout": 1, **kw})


@pytest.fixture(autouse=True)
def no_seal_reads(monkeypatch):
    monkeypatch.setattr(S, "seal_warning", lambda program: None)   # never live Workflowy


@pytest.fixture
def native(monkeypatch):
    first = call("msg_cold", 10, input=100, write=0, text="reading tools", cost=.1)
    first["content"] = [{"type": "tool", "id": "tool_retained", "name": "workflowy_node", "input": {"handle": "[ap:M]"},
                         "state": {"status": "completed", "output": {"note": "real payload", "rows": [1, 2]},
                                   "time": {"created": 11, "completed": 12}}}]
    last = call("msg_read", 20, input=166, read=22400, text="reading complete", cost=.2)
    source = {"id": BASE, "agent": "sol61-xhigh", "model": {"providerID": "openai", "id": "gpt-6.1-sol-fast",
                                                            "variant": "xhigh"},
              "location": {"directory": "/home/daniel347x", "project": "global"}, "parentID": None,
              "time": {"created": 1}, "metadata": {"kind": "seat", "pre_pass": True, "fresh": True, "quick": True,
                  "seat_role": "lead", "role": "helper", "program": "[ap:PROG]", "socket": "[ap:BASE]",
                  "agent": "stale-cast", "model": "stale/model", "variant": "low", "context_target": .1,
                  "parent_seat": "ses_obsolete", "conductor_sid": "ses_old", "conductor_n": 1,
                  "conductor_id": "cc-old", "conductor": "old", "owning_conductor": "old", "manager_session": "001",
                  "background": "keep harmless metadata"}}
    sessions, messages, events = {BASE: source}, {BASE: [first, last, {"type": "idle", "outcome": "succeeded"}]}, []
    state = SimpleNamespace(sessions=sessions, messages=messages, events=events, active={}, inbox={}, phase_error=None,
                            switch_error=False, send_error=False)

    def request(method, path, *a, **kw):
        assert method == "GET" and path.startswith("/api/session/")
        sid = path.removeprefix("/api/session/")
        return (200, copy.deepcopy(sessions[sid])) if sid in sessions else (404, {})

    def get(path, **kw):
        if state.phase_error:
            raise state.phase_error
        if path == "/api/session/active":
            return state.active
        if path.startswith("/api/session/"):
            sid = path.removeprefix("/api/session/")
            if sid in sessions:
                return copy.deepcopy(sessions[sid])
            raise oc_client.OpenCodeError(404, "SessionNotFoundError", "not found")
        if path == "/api/debug/location":
            return []
        if path.startswith("/api/shell"):
            return []
        raise AssertionError(path)

    def fork(sid, before=None):
        assert before is None
        new = f"ses_fork{len(sessions)}"
        events.append(("native_fork", sid, before, new))
        sessions[new] = copy.deepcopy(sessions[sid])
        created = max(100 * len(sessions), max((m.get("time") or {}).get("created", 0) for m in messages[sid]) + 10)
        sessions[new].update(id=new, fork={"sessionID": sid}, time={"created": created}, cost=0)
        messages[new] = copy.deepcopy(messages[sid])
        for index, message in enumerate(messages[new]):
            message["id"] = f"msg_copy_{new}_{index}"
        return 200, copy.deepcopy(sessions[new])

    def update(sid, **kw):
        events.append(("patch", sid, copy.deepcopy(kw)))
        sessions[sid].update(kw)
        return 204, None

    def switch(sid, ref):
        events.append(("switch", sid, copy.deepcopy(ref)))
        if state.switch_error:
            raise SystemExit(f"switching {sid} failed")
        sessions[sid]["model"] = copy.deepcopy(ref)

    def send(sid, text, stamp=None, **k):
        events.append(("send", sid, text))
        if state.send_error:
            raise SystemExit(f"prompt to {sid} failed")
        messages[sid].append({"type": "user", "text": text})

    monkeypatch.setattr(oc_common, "oc_sessions", lambda: list(sessions.values()))
    monkeypatch.setattr(S, "oc_request", request)
    monkeypatch.setattr(S, "oc_get", get)
    monkeypatch.setattr(S, "oc_inbox", lambda sid: state.inbox.get(sid, []))
    monkeypatch.setattr(S, "oc_messages", lambda sid: copy.deepcopy(messages[sid]))
    monkeypatch.setattr(S, "oc_status", lambda: (True, state.active))
    monkeypatch.setattr(S, "busy_seats_on_socket", lambda socket: (True, []))
    monkeypatch.setattr(S, "SocketRunNumber", lambda socket: None)
    monkeypatch.setattr(S, "socket_title", lambda socket, *a, **kw: socket)
    def unreadable_socket():
        raise OSError("Fixture socket unavailable")
    monkeypatch.setattr(S, "Workflowy", unreadable_socket)
    monkeypatch.setattr(S, "conductor_of", lambda program: ("ses_current", 5))
    monkeypatch.setattr(S, "manager_session", lambda: "200")
    monkeypatch.setattr(S, "read_map", lambda: pytest.fail("ses must not read sb map"))
    monkeypatch.setattr(S, "write_map", lambda *a: pytest.fail("ses must not write sb map"))
    monkeypatch.setattr(S, "set_model", switch)
    monkeypatch.setattr(S, "send", send)
    monkeypatch.setattr(S, "proxy_retry_state", lambda sid: None)
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_pack, "oc_fork", fork)
    monkeypatch.setattr(oc_pack, "oc_update_session", update)
    return state


def test_failed_native_copy_names_exact_source_without_snapshot_recreation_advice(monkeypatch):
    monkeypatch.setattr(oc_pack, "oc_fork", lambda *a: (404, {"error": "missing"}))
    monkeypatch.setattr(oc_pack, "oc_update_session", lambda *a, **kw: pytest.fail("no fork id to patch"))
    with pytest.raises(SystemExit, match=BASE) as error:
        oc_pack.fork_session(BASE, "job")
    assert "no new id returned" in str(error.value) and "create a new seat base" not in str(error.value)


def accounting_fixture():
    s = {"id": "ses_job", "fork": {"sessionID": BASE}, "time": {"created": 100},
         "metadata": {"kind": "seat", "fresh": True, "warm_sid": BASE}}
    msgs = [call("msg_cold", 10, input=50), call("msg_last_copied", 20, input=166, read=22400),
            call("msg_first_new", 110, input=529, read=22400), call("msg_final", 120, read=90000), {"type": "idle"}]
    msgs[2]["content"] = [{"type": "tool", "name": "read", "state": {"status": "completed", "output": "own tool"}}]
    return s, msgs
