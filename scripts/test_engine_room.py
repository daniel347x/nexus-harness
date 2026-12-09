"""W1-A G2: read-only Room, canonical lifecycle, paging, three-runtime turn delegation and CLI evidence."""
from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from engine.meta import Meta, index
from engine.store import FILE_NAME, Store, WriteRefused
from fixtures.w1_fixtures import T0, make_card1, make_meta_store

P, S = "[ap:PROG01]", "[ap:SOCK01]"
N = "agy-00000000-0000-4000-8000-000000000003"
C = "cc-00000000-0000-4000-8000-000000000001"
SCRIPTS = Path(__file__).resolve().parent


def room_over(store, *, meta=None):
    from engine.room import Room
    return Room.over(store, meta=meta or Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


def conductor_store(*, phase="done", gone=True, forgotten=False, silent=()):
    card = make_card1(N, phase=phase, owner_gone=gone, forgotten=forgotten,
                      lifetime_class="conductor", program=P, role="conductor")
    return make_meta_store(sessions=[card], programs=[{"handle": P, "name": "Demo", "kind": "full"}],
                           tenures=[{"program": P, "number": 3, "session": N, "state": "closed", "since": T0}],
                           silent_feeds=silent)


def assert_envelope(answer):
    assert set(answer) == {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}
    assert answer["as_of"] == T0
    assert answer["coverage"]["store"] == "ok"


def test_room_exact_defaults_and_uniform_envelopes():
    from engine.room import Room
    room = room_over(conductor_store())
    for name in ("program", "tenures", "sessions", "socket", "turns"):
        sig = inspect.signature(getattr(Room, name))
        assert sig.parameters["limit"].default == 20
        assert sig.parameters["cursor"].default is None
    assert inspect.signature(Room.changes).parameters["limit"].default == 100
    for answer in (room.session(N, index_only=True), room.program(P, index_only=True),
                   room.holder(f"program:{P}", index_only=True), room.tenures(P, index_only=True),
                   room.sessions(), room.changes(), room.me(env={"AGY_CONTEXT_EXECUTION_ID": N}),
                   room.resolve(f"program:{P}", index_only=True), room.socket(S, index_only=True)):
        assert_envelope(answer)


@pytest.mark.parametrize("fault", ["silent", "missing_card", "unknown_card", "not_offered", "not_indexed"])
def test_room_unknown_is_never_idle_or_live(fault):
    card = make_card1(N, phase="unknown" if fault == "unknown_card" else "running", program=P)
    sessions = [] if fault == "not_indexed" else (
        [{"id": N, "program": P}] if fault == "missing_card" else [card])
    store = make_meta_store(sessions=sessions, silent_feeds=["antigravity"] if fault == "silent" else [])
    if fault == "not_offered":
        with store.write("meta") as tx:
            index.set_silent(tx, "antigravity", "antigravity feed not offered", now=T0)
    room = room_over(store)
    answer = room.session(N, index_only=True)
    assert answer["ok"] and answer["data"]["state"] == "unknown"
    assert answer["data"]["phase"] == "unknown"
    assert answer["error"]["code"] == "unknown_coverage" and answer["stale"]
    assert room.sessions(running=True)["items"] == []
    assert store.read("SELECT COUNT(*) FROM engine_events")[0][0] == 0


@pytest.mark.parametrize("phase", ["done", "attention"])
def test_room_owner_gone_unoccupied_unlatched_neon_is_resumable(phase):
    room = room_over(conductor_store(phase=phase))
    answer = room.program(P, sessions=True, index_only=True)
    h = answer["data"]["holder"]
    assert h["status"] == "live" and h["state"] == "closed" and h["session"] == N
    assert h["phase"] == phase and h["state_at"] == T0 and h["state_source"]["card_version"] == 1
    assert room.sessions(running=True)["items"] == []
    from oc_room import present
    text = present(answer, "program")
    assert f"holder session:{N} · Conductor -003 · closed (resumable) · as of " in text
    assert " · running · " not in text


def test_room_ended_holder_uses_newest_tenure_and_never_revives_older():
    store = conductor_store(forgotten=True)
    with store.write("meta") as tx:
        index.put_sessions(tx, [{"id": C, "backend": "claude", "program": P, "state": "open",
                                 "facts": {"card1": make_card1(C, phase="running")}}])
        index.put_tenures(tx, P, [{"number": 2, "session": C}, {"number": 3, "session": N}])
    room = room_over(store)
    answer = room.program(P, index_only=True)
    h = answer["data"]["holder"]
    assert h["status"] == "not_live" and h["state"] == "ended" and h["session"] is None
    assert h["number"] == 3 and h["end_reason"] == "forgotten"
    assert room.resolve(f"program:{P}", index_only=True)["data"]["session"] is None
    assert room.tenures(P, index_only=True)["items"][0]["state"] == "ended"


def test_room_reader_never_writes_migrates_or_takes_a_writer_lock(tmp_path, monkeypatch):
    from engine.room import Room
    store = conductor_store()
    path = store.backup(tmp_path / "room_test.db")
    statements = []
    original_reader = Store.reader.__func__

    def reader(cls, path=None):
        result = original_reader(cls, path)
        result.db.set_trace_callback(statements.append)
        return result

    monkeypatch.setattr(Store, "reader", classmethod(reader))
    with Store.open(path) as writer:
        with writer.write("meta"):
            room = Room.open(path)
            room.clock = room.meta.clock = lambda: T0
            assert room.store.read_only is True
            assert room.session(N, index_only=True)["data"]["state"] == "closed"
            assert room.program(P, index_only=True)["data"]["holder"]["state"] == "closed"
            assert room.resolve(f"program:{P}", index_only=True)["data"]["state"] == "closed"
            with pytest.raises(WriteRefused):
                with room.store.write("meta"):
                    pass
            room.store.close()
    assert not any(s.lstrip().upper().startswith(("BEGIN", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE"))
                   for s in statements)
    # Even a store predating both module schemas remains unmodified; read coverage is unknown.
    old = tmp_path / "old_room.db"
    with Store.open(old):
        pass
    old_room = Room.open(old)
    assert old_room.session(N, index_only=True)["data"]["state"] == "unknown"
    assert old_room.resolve(f"program:{P}", index_only=True)["data"]["status"] == "unknown"
    old_room.store.close()


def test_room_entity_lists_default_twenty_explicit_larger_and_cursor_paging():
    cards = [make_card1(f"ses_page{n:03d}", program=P, socket=S) for n in range(25)]
    store = make_meta_store(sessions=[{"id": c["id"], "backend": "opencode", "program": P, "socket": S,
                                      "created": T0 + n, "recency": T0 + n, "facts": {"card1": c}}
                                     for n, c in enumerate(cards)],
                           programs=[{"handle": P, "kind": "full", "name": "Demo"}],
                           tenures=[{"program": P, "number": n + 1, "session": c["id"]} for n, c in enumerate(cards)],
                           seats_tenures=[{"role": "primary", "number": n + 1, "session": c["id"],
                                           "ended_at": T0 if n < 24 else None} for n, c in enumerate(cards)])
    room = room_over(store)
    for method in (room.sessions, lambda **kw: room.program(P, sessions=True, index_only=True, **kw),
                   lambda **kw: room.socket(S, index_only=True, **kw),
                   lambda **kw: room.tenures(P, index_only=True, **kw),
                   lambda **kw: room.tenures("primary", **kw)):
        first = method()
        assert len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
        second = method(cursor=first["next_cursor"])
        assert len(second["items"]) == 5 and not second["has_more"]
        assert len(method(limit=123)["items"]) == 25
        ids = lambda page: [r.get("id") or r.get("session") for r in page["items"]]
        assert set(ids(first)).isdisjoint(ids(second))


def test_room_running_scans_past_attention_pages_and_uses_canonical_phase():
    rows = []
    for n in range(65):
        phase = "attention" if n >= 25 else ("recovering" if n % 2 else "waiting")
        card = make_card1(f"ses_scan{n:03d}", phase=phase)
        rows.append({"id": card["id"], "backend": "opencode", "recency": T0 + n, "phase": None,
                     "facts": {"card1": card}})
    room = room_over(make_meta_store(sessions=rows))
    first = room.sessions(running=True)
    assert len(first["items"]) == 20 and first["has_more"]
    assert {r["phase"] for r in first["items"]} == {"waiting", "recovering"}
    second = room.sessions(running=True, cursor=first["next_cursor"])
    assert len(second["items"]) == 5 and not second["has_more"]
    assert all(r["state"] == "open" for r in first["items"] + second["items"])
    assert len(room.sessions(running=True, limit=1000)["items"]) == 25


def test_room_me_environment_precedence_without_global_environment_changes(monkeypatch):
    store = make_meta_store(sessions=[make_card1(s) for s in (C, N, "ses_caller")],
                           seats_tenures=[{"role": "primary", "session": C}])
    room = room_over(store)
    env = {"CC_CONTEXT_EXECUTION_ID": C, "AGY_CONTEXT_EXECUTION_ID": N, "OPENCODE_SESSION_ID": "ses_caller"}
    before = dict(os.environ)
    assert room.me(env=env)["data"]["address"] == "role:primary"
    env.pop("CC_CONTEXT_EXECUTION_ID")
    assert room.me(env=env)["data"]["session"] == N
    env.pop("AGY_CONTEXT_EXECUTION_ID")
    assert room.me(env=env)["data"]["session"] == "ses_caller"
    assert room.me(env={})["error"]["code"] == "not_found"
    assert dict(os.environ) == before


def test_room_canonical_session_metadata_and_fresh_phase_are_meta_owned():
    from test_engine_address import make_env, claude_card, COND1
    store, seats, meta, feeds, _ = make_env()
    feeds["claude"].put(claude_card(COND1, busy=True))
    from engine.room import Room
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    result = room.session(COND1, fresh=True)
    assert result["data"]["phase"] == "running" and result["data"]["state"] == "open"
    assert index.session(store, COND1) is None
    row = {"id": N, "backend": "antigravity", "kind": "helper", "parent": C, "program": P, "socket": S,
           "title": "A helper", "recency": T0 + 2, "facts": {"card1": make_card1(N, phase="recovering")}}
    answer = room_over(make_meta_store(sessions=[row])).session(N, index_only=True)["data"]
    assert {k: answer[k] for k in ("parent", "kind", "title", "recency", "phase")} == {
        "parent": C, "kind": "helper", "title": "A helper", "recency": T0 + 2, "phase": "recovering"}


def test_room_fresh_socket_gone_reason_and_no_older_worker_revival():
    from test_engine_address import make_env, claude_card, WORK_A, WORK_B, SOCK
    store, seats, meta, feeds, host = make_env()
    feeds["claude"].put(claude_card(WORK_A, socket=SOCK, created=100))
    host.put(WORK_B, socket=SOCK, created=200, phase="done", owner="owned", occupied=True)
    meta.step(T0)
    del host.cards[WORK_B]
    from engine.room import Room
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    answer = room.socket(SOCK, fresh=True)
    assert answer["items"][0]["id"] == WORK_B
    assert answer["items"][0]["state"] == "ended"
    assert answer["items"][0]["end_reason"] == "fresh_socket_gone"
    assert room.resolve(f"socket:{SOCK}", fresh=True)["data"]["session"] != WORK_A
    assert index.session(store, WORK_B)["state"] != "ended"


@pytest.mark.parametrize("sid", [C, N, "ses_turns"])
def test_room_turns_delegates_only_to_conversation_with_body_opt_in(sid, monkeypatch):
    import oc_claude_view
    calls = []
    messages = [{"id": f"m{n}", "type": "assistant", "time": {"created": (T0 + n) * 1000},
                 "content": [{"type": "text", "text": f"Message {n}"},
                             {"type": "tool", "name": "read", "state": {"input": "private body"}}],
                 "usage": {"output": n}} for n in range(25)]

    def conversation(given, **kw):
        calls.append((given, kw))
        return {"sid": given, "messages": messages, "copy": "history", "label": "verified copy",
                "notes": ["live unavailable"], "row": {}}

    monkeypatch.setattr(oc_claude_view, "conversation", conversation)
    room = room_over(make_meta_store())
    first = room.turns(sid)
    assert len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
    assert "text" not in first["items"][0] and "tools" not in first["items"][0]
    assert first["items"][0]["address"] == f"turn:{sid}@m5"
    assert first["items"][0]["tool_count"] == 1 and first["items"][0]["usage"] == {"output": 5}
    assert first["data"]["copy"] == "history" and first["data"]["notes"] == ["live unavailable"]
    second = room.turns(sid, cursor=first["next_cursor"], body=True, include_tool_bodies=True,
                        tool_name_filter="read", original=True)
    assert len(second["items"]) == 5 and second["items"][0]["text"] == "Message 0"
    assert second["items"][0]["tools"][0]["state"]["input"] == "private body"
    assert calls[-1] == (sid, {"original": True, "include_tool_bodies": True, "tool_name_filter": "read"})
    assert len(room.turns(sid, limit=123)["items"]) == 25
    assert room.turns(sid, grep="Message 12", body=True)["items"][0]["message_id"] == "m12"
    assert any(i["message_id"] == "m12" for i in room.turns(sid, around="m12", last=5)["items"])


@pytest.mark.parametrize("silent,want", [(False, 1), (True, 5)])
def test_room_turns_unreadable_copy_is_not_an_empty_conversation(silent, want, monkeypatch):
    import oc_claude_view
    from oc_room import exit_code

    def missing(*args, **kwargs):
        raise oc_claude_view.CopyUnavailable("live unavailable; History has no copy")

    monkeypatch.setattr(oc_claude_view, "conversation", missing)
    room = room_over(make_meta_store(silent_feeds=["antigravity"] if silent else []))
    answer = room.turns(N)
    assert not answer["ok"] and answer["error"]["code"] == "copy_unavailable"
    assert answer["items"] is None and answer["stale"]
    assert exit_code(answer) == want


def test_room_turns_neon_uses_existing_stored_event_projector(monkeypatch):
    import oc_claude_view
    rows = [{"uuid": "u1", "time": T0, "native_type": "USER_INPUT", "native_source": "USER_EXPLICIT",
             "text": "Hello"}, {"uuid": "m1", "time": T0 + 1, "native_type": "PLANNER_RESPONSE",
                               "native_source": "MODEL", "text": "Answer"}]
    monkeypatch.setattr(oc_claude_view, "agy_messages", lambda sid, **kw: oc_claude_view.agy_events_to_messages(rows))
    answer = room_over(make_meta_store()).turns(N, body=True)
    assert [(i["message_id"], i["role"], i["text"]) for i in answer["items"]] == [
        ("u1", "user", "Hello"), ("m1", "assistant", "Answer")]
    assert answer["data"]["copy"] == "live"


def test_room_changes_sequence_paging_retention_reset_and_no_body():
    store = make_meta_store()
    with store.write("engine") as tx:
        tx.executemany("INSERT INTO engine_events(id,at,kind,module,body) VALUES (?,?,?,?,?)",
                       [(n, T0 + n, "seat.started" if n % 2 else "session.closed", "meta",
                         json.dumps({"text": "not a default message body"})) for n in range(50, 175)])
    room = room_over(store)
    first = room.changes(since=1)
    assert first["data"] == {"since": 1, "head": 174, "reset": True}
    assert len(first["items"]) == 100 and first["has_more"] and first["next_cursor"] == "149"
    assert first["items"][0]["id"] == 50 and "body" not in first["items"][0]
    second = room.changes(since=int(first["next_cursor"]))
    assert len(second["items"]) == 25 and not second["has_more"] and not second["data"]["reset"]
    filtered = room.changes(since=49, kinds=("seat.started",), limit=1000)
    assert len(filtered["items"]) == 62 and all(i["kind"] == "seat.started" for i in filtered["items"])
    assert len(room.changes(limit=1000)["items"]) == 125
    assert room.changes(kinds=())["items"] == []


@pytest.mark.parametrize("verb", ["me", "resolve", "program", "holder", "tenures",
                                  "session", "sessions", "socket", "turns", "changes"])
def test_room_cli_all_ten_verbs_dispatch_and_preserve_paging_defaults(verb, capsys):
    import oc_room
    calls = []

    class FakeRoom:
        def __getattr__(self, name):
            def call(*args, **kw):
                calls.append((name, args, kw))
                return {"ok": True, "as_of": T0, "coverage": {"store": "ok"}, "stale": [], "data": None,
                        "items": [], "has_more": False, "next_cursor": None, "error": None}
            return call

    argv = [verb, "--json"]
    if verb in ("resolve", "program", "holder", "tenures", "session", "socket", "turns"):
        argv.insert(1, N if verb in ("session", "turns") else P)
    args = oc_room.parser().parse_args(argv)
    answer = oc_room.dispatch(FakeRoom(), args)
    assert calls[0][0] == verb and answer["ok"]
    if verb in ("program", "tenures", "sessions", "socket", "turns", "changes"):
        assert calls[0][2]["limit"] == (100 if verb == "changes" else 20)


def test_room_cli_real_subprocess_exit_codes_and_unknown_stale_warning(tmp_path):
    from engine.room import Room
    # Import above is deliberate: every new CLI test has an individual absent-surface failure at the G1 pin.
    assert Room is not None
    store = conductor_store()
    store.backup(tmp_path / FILE_NAME)
    env = {**os.environ, "OC_ENGINE_DIR": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}

    def cli(*argv):
        return subprocess.run([sys.executable, str(SCRIPTS / "oc_room.py"), *argv],
                              env=env, capture_output=True, text=True, timeout=30)

    good = cli("session", N, "--index-only", "--json")
    assert good.returncode == 0, good.stderr
    assert json.loads(good.stdout)["data"]["state"] == "closed"
    unknown = cli("session", "ses_missing", "--index-only", "--json")
    assert unknown.returncode == 5 and json.loads(unknown.stdout)["stale"]
    text = cli("session", "ses_missing", "--index-only")
    assert "stale:" in text.stdout
    bad = cli("sessions", "--limit", "0", "--json")
    assert bad.returncode == 2 and json.loads(bad.stdout)["error"]["code"] == "invalid_argument"
    conflict = cli("program", P, "--fresh", "--index-only", "--json")
    assert conflict.returncode == 2
    no_caller = {k: v for k, v in env.items()
                 if k not in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID")}
    absent = subprocess.run([sys.executable, str(SCRIPTS / "oc_room.py"), "me", "--json"],
                            env=no_caller, capture_output=True, text=True, timeout=30)
    assert absent.returncode == 1 and json.loads(absent.stdout)["error"]["code"] == "not_found"


def test_room_invalid_arguments_are_uniform_and_do_not_add_row_ceilings():
    room = room_over(make_meta_store())
    for answer in (room.sessions(limit=0), room.sessions(cursor="bad"), room.socket("invalid"),
                   room.resolve("not an address", index_only=True),
                   room.session(N, fresh=True, index_only=True), room.program(P, fresh=True, index_only=True),
                   room.changes(since=-1), room.turns(N, cursor="bad")):
        assert answer["ok"] is False and answer["error"]["code"] == "invalid_argument"
        assert_envelope(answer)
    assert room.sessions(limit=100_000)["ok"]
    assert room.changes(limit=100_000)["ok"]


def test_room_fresh_program_sessions_keep_three_runtime_membership_and_metadata():
    from engine.room import Room
    from test_engine_address import make_env, claude_card, reg_row
    store, seats, meta, feeds, host = make_env()
    feeds["records"].roots[P] = {"name": "Demo", "note": "", "registry": [reg_row(3, N, backend="antigravity")]}
    feeds["claude"].put(claude_card(C, program=P, kind="helper"))
    host.put(N, program=P, role="conductor", phase="running", owner="owned", occupied=True,
             labels={"program": P, "kind": "conductor"})
    feeds["opencode"].write({"id": "ses_fresh", "title": "A worker", "metadata": {"kind": "seat", "program": P},
                             "time": {"created": T0 * 1000, "updated": T0 * 1000}})
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    result = room.program(P, sessions=True, fresh=True)
    assert result["ok"], result
    assert {r["id"] for r in result["items"]} == {C, N, "ses_fresh"}
    assert all(r["program"] == P and r["state"] != "unknown" for r in result["items"])
    assert index.sessions(store) == []


def test_room_fresh_indexed_metadata_uses_current_source_row_not_old_index():
    from engine.room import Room
    from test_engine_address import make_env, claude_card
    store, seats, meta, feeds, _ = make_env()
    before = claude_card(C, kind="helper", created=T0)
    feeds["claude"].put({**before, "labels": {"kind": "helper", "title": "Old title"}})
    meta.step(T0)
    feeds["claude"].put({**before, "recency": T0 + 10, "busy": True,
                         "labels": {"kind": "helper", "title": "Current title", "parent_seat": N}})
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    data = room.session(C, fresh=True)["data"]
    assert data["title"] == "Current title" and data["recency"] == T0 + 10 and data["parent"] == N
    assert data["phase"] == "running"
    assert index.session(store, C)["title"] == "Old title"
    batch = meta.sessions([C], fresh=True)[C]
    assert batch.title == data["title"] and batch.recency == data["recency"] and batch.parent == N


@pytest.mark.parametrize("kind", ["dan", "manager"])
@pytest.mark.parametrize("owner_gone", [False, True])
def test_k1_room_force_closed_and_explicit_reopen_share_meta_lifecycle(monkeypatch, kind, owner_gone):
    from engine.room import Room
    from test_engine_address import k1_neon_env, WORK_B, PROG, SOCK
    store, seats, meta, feeds, host, latch = k1_neon_env(monkeypatch, kind=kind, owner_gone=owner_gone)
    assert meta.step(T0)["errors"] == []
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    for mode in ({"index_only": True}, {"fresh": True}):
        session = room.session(WORK_B, **mode)["data"]
        assert (session["state"], session["end_reason"], session["decider"]) == (
            "ended", "force_closed", latch["decider"])
        program = room.program(PROG, sessions=True, **mode)
        holder = program["data"]["holder"]
        assert (holder["state"], holder["end_reason"], holder["status"], holder["session"]) == (
            "ended", "force_closed", "not_live", None)
        selected = next(s for s in program["items"] if s["id"] == WORK_B)
        assert selected["decider"] == latch["decider"] and selected["end_reason"] == "force_closed"
        for target in (f"program:{PROG}", PROG):
            answer = room.holder(target, **mode)["data"]
            assert (answer["state"], answer["status"], answer["session"]) == ("ended", "not_live", None)
        resolved = room.resolve(f"socket:{SOCK}", **mode)["data"]
        assert resolved["state"] == "ended" and resolved["session"] is None
    raw = host.cards[WORK_B]
    history = [{"operator_force_closed": raw.pop("operator_force_closed")}]
    host.put(WORK_B, close=None, generation_history=history)
    assert meta.step(T0 + 1)["errors"] == []
    for mode in ({"index_only": True}, {"fresh": True}):
        session = room.session(WORK_B, **mode)["data"]
        assert session["state"] == ("closed" if owner_gone else "open")
        assert session["ended_at"] is session["end_reason"] is None
        assert session["decider"] == ({"kind": "unknown", "ref": None, "attested": False} if owner_gone else None)
        holder = room.holder(f"program:{PROG}", **mode)["data"]
        assert holder["state"] == session["state"] and holder["status"] == "live" and holder["session"] == WORK_B
    assert history[-1]["operator_force_closed"] == latch


@pytest.mark.parametrize("state", ["open", "closed"])
@pytest.mark.parametrize("outcome", ["completed", "stopped"])
def test_wo1_room_index_only_sealed_program_resolve_holder_and_local_reopen(monkeypatch, state, outcome):
    from test_engine_address import wo1_sealed_env, PROG, COND1
    store, _, meta, seals, external = wo1_sealed_env(monkeypatch, state=state, outcome=outcome)
    room = room_over(store, meta=meta)
    program = room.program(PROG, index_only=True)
    assert program["data"]["status"] == "sealed"
    assert program["data"]["holder"]["status"] == "sealed" and program["data"]["holder"]["session"] is None
    for method in (room.resolve, room.holder):
        data = method(f"program:{PROG}", index_only=True)["data"]
        assert data["status"] == "sealed" and data["session"] is None
    seals["PROG01"]["state"] = "reopened"
    reopened = room.program(PROG, index_only=True)["data"]
    assert reopened["status"] != "sealed" and reopened["holder"]["status"] == "live"
    assert reopened["holder"]["session"] == COND1 and reopened["holder"]["state"] == state
    assert room.resolve(f"program:{PROG}", index_only=True)["data"]["session"] == COND1
    assert room.holder(f"program:{PROG}", index_only=True)["data"]["session"] == COND1
    assert external == []


@pytest.mark.parametrize("state", ["starting", "open", "closed", "ended"])
@pytest.mark.parametrize("fault", ["silent", "not_offered", "missing_card", "invalid_card", "unknown_card"])
def test_wo2_concrete_state_pages_exclude_unknown_and_fill_exactly(state, fault):
    phase = {"starting": "starting", "open": "running", "closed": "done", "ended": "gone"}[state]
    rows, good, unread = [], [], []
    for n in range(65):
        bad = n >= 25
        sid = (f"agy-unknown-{n:03d}" if bad else f"ses_known{n:03d}")
        card = make_card1(sid, program=P, phase="unknown" if bad and fault == "unknown_card" else phase,
                          owner_gone=state == "closed", close_state="closed" if state == "closed" else None)
        if bad and fault == "invalid_card":
            card = {"format": "card/0"}
        if bad and fault == "missing_card":
            card = None
        rows.append({"id": sid, "program": P, "state": state, "created": T0 + n // 3,
                     "recency": T0 + n // 3, "facts": {"card1": card}})
        (unread if bad else good).append(sid)
    store = make_meta_store(sessions=rows, programs=[{"handle": P, "name": "Demo", "kind": "full"}],
                            silent_feeds=["antigravity"] if fault == "silent" else [])
    # Retain the prior lifecycle as Meta does when a later card becomes unreadable; the fixture's
    # initial unknown-card derivation deliberately has no prior row and would otherwise store NULL.
    with store.write("meta") as tx:
        index.put_sessions(tx, [{**index.session(store, sid), "state": state} for sid in unread])
    assert all(index.session(store, sid)["state"] == state for sid in unread)
    if fault == "not_offered":
        with store.write("meta") as tx:
            index.set_silent(tx, "antigravity", "antigravity feed not offered", now=T0)
    room = room_over(store)
    for query in (room.sessions, lambda **kw: room.program(P, sessions=True, index_only=True, **kw)):
        first = query(state=state)
        assert len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
        assert all(r["state"] == state for r in first["items"])
        second = query(state=state, cursor=first["next_cursor"])
        assert len(second["items"]) == 5 and not second["has_more"] and second["next_cursor"] is None
        items = first["items"] + second["items"]
        assert [r["id"] for r in items] == list(reversed(good))
        assert all(r["state"] == state for r in items)
        unknown = query(state="unknown", limit=1000)
        assert {r["id"] for r in unknown["items"]} == set(unread)
        assert all(r["state"] == "unknown" for r in unknown["items"])
        assert len(query(limit=1000)["items"]) == 65


def test_wo3_cli_me_fresh_observes_unindexed_phase_change(monkeypatch, capsys):
    import oc_room
    from engine.room import Room
    from test_engine_address import make_env, claude_card, COND1
    store, seats, meta, feeds, _ = make_env()
    feeds["claude"].put(claude_card(COND1))
    meta.step(T0)
    assert meta.session(COND1, index_only=True).phase == "done"
    feeds["claude"].put(claude_card(COND1, busy=True))
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    monkeypatch.setattr(oc_room.Room, "open", classmethod(lambda cls: room))
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", COND1)
    assert oc_room.main(["me", "--fresh", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["data"]["phase"] == "running" and answer["data"]["state"] == "open"


@pytest.mark.parametrize("verb", ["sessions", "tenures", "changes"])
def test_wo3_cli_indexed_verbs_reject_fresh_with_invalid_argument(verb, monkeypatch, capsys):
    import oc_room
    from engine.room import Room
    from engine.meta.feeds import MemoryRecords
    store = conductor_store()
    room = room_over(store, meta=Meta(store, feeds={"records": MemoryRecords()}, clock=lambda: T0))
    monkeypatch.setattr(oc_room.Room, "open", classmethod(lambda cls: room))
    argv = [verb, *([P] if verb == "tenures" else []), "--fresh", "--json"]
    assert oc_room.main(argv) == 2
    answer = json.loads(capsys.readouterr().out)
    assert not answer["ok"] and answer["error"]["code"] == "invalid_argument"
    assert "--fresh" in answer["error"]["message"]
    assert "index_only" not in inspect.signature(Room.sessions).parameters


@pytest.mark.parametrize("fresh", [False, True])
@pytest.mark.parametrize("silent", [False, True])
def test_wo4_program_preserves_history_pruned_worker_without_live_lookup(fresh, silent, monkeypatch):
    from engine.room import Room
    from test_engine_address import make_env, reg_row
    store, seats, meta, feeds, host = make_env()
    feeds["records"].roots[P] = {"name": "Demo", "note": "", "registry": [reg_row(3, N, backend="antigravity")]}
    host.put(N, program=P, role="conductor", phase="running", owner="owned", occupied=True,
             labels={"program": P, "kind": "conductor"})
    meta.step(T0)
    feeds["history"].rows[P] = [{"id": C, "backend": "claude", "kind": "helper", "title": "Pruned helper",
                                 "created": T0 - 500, "pruned_at": T0 - 100}]
    if silent:
        with store.write("meta") as tx:
            index.set_silent(tx, "claude", "the live backend is unavailable", now=T0)
        feeds["claude"].silent = True
    lookup = meta.session
    calls = []

    def session(sid, **kw):
        calls.append(sid)
        assert sid != C, "a known History prune must not be looked up in a live backend"
        return lookup(sid, **kw)

    monkeypatch.setattr(meta, "session", session)
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    answer = room.program(P, sessions=True, include_history=True, fresh=fresh)
    worker = next(r for r in answer["items"] if r["id"] == C)
    assert (worker["state"], worker["end_reason"], worker["phase"]) == ("ended", "trimmed", "gone")
    assert worker["kind"] == "helper" and worker["title"] == "Pruned helper" and worker["created"] == T0 - 500
    assert worker["decider"]["kind"] == "history" and worker["ended_at"] is not None
    assert not any(C in reason for reason in answer["stale"])
    assert C not in calls and index.session(store, C) is None
    ended = room.program(P, sessions=True, include_history=True, state="ended", fresh=fresh)
    assert [r["id"] for r in ended["items"]] == [C]


def test_wo4_cold_program_members_match_counts_and_preserve_filters_and_paging():
    from engine.room import Room
    from test_engine_address import make_env, claude_card, reg_row
    store, seats, meta, feeds, host = make_env()
    feeds["records"].roots[P] = {"name": "Demo", "note": "", "registry": [reg_row(3, N, backend="antigravity")]}
    feeds["claude"].put(claude_card(C, program=P, kind="helper"))
    host.put(N, program=P, role="conductor", phase="running", owner="owned", occupied=True,
             labels={"program": P, "kind": "conductor"})
    feeds["opencode"].write({"id": "ses_cold", "title": "Cold worker", "metadata": {"kind": "seat", "program": P},
                             "time": {"created": T0 * 1000, "updated": T0 * 1000}})
    assert index.program(store, P) is None and index.sessions(store) == []
    room = Room.over(store, meta=meta, seats=seats, clock=lambda: T0)
    first = room.program(P, sessions=True, limit=2)
    assert first["data"]["counts"]["sessions"] == 3
    assert len(first["items"]) == 2 and first["has_more"] and first["next_cursor"]
    second = room.program(P, sessions=True, limit=2, cursor=first["next_cursor"])
    assert len(second["items"]) == 1 and not second["has_more"]
    items = first["items"] + second["items"]
    assert len({r["id"] for r in items}) == 3 and {r["id"] for r in items} == {C, N, "ses_cold"}
    assert all(r["program"] == P and r["state"] == "open" for r in items)
    assert len(room.program(P, sessions=True, state="open")["items"]) == 3
    assert room.program(P, sessions=True, state="unknown")["items"] == []
    assert index.program(store, P) is None and index.sessions(store) == []
