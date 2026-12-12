"""F2-A C19 vectors and its ProgramCards fence; no native service or live App is used."""
from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.meta import Meta, index
from engine.room import Room
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
import session_card

P = "[ap:PARITY]"


def projected(case, runtime="opencode"):
    """One shared source vector, with real producer construction and canonical coverage."""
    sid = {"opencode": "ses_parity123", "claude": "cc-00000000-0000-4000-8000-000000000001",
           "neon": "agy-00000000-0000-4000-8000-000000000001"}[runtime]
    phase = {"resident done": "done", "done advisory": "done", "closed resumable": "done",
             "owned watches": "done", "long wait": "waiting", "silent": "done",
             "stale writer": "done", "generation change": "running"}.get(case, case)
    card = make_card1(sid, runtime=runtime, phase=phase, program=P,
                      owner_gone=case == "closed resumable",
                      close_state="closed" if case == "closed resumable" and runtime == "opencode" else None,
                      generation=7 if case == "generation change" and runtime != "opencode" else
                      None if runtime == "opencode" else 1)
    if case == "done advisory":
        card["work"]["advisories"] = ["background_level_unknown"]
    if case == "stale writer":
        card.setdefault("writer", {})["stalled"] = True
    watched = 1 if case == "owned watches" else 0
    store = make_meta_store(sessions=[{"id": sid, "program": P,
        "facts": {"card1": card, "watched": watched}}],
        programs=[{"handle": P, "kind": "full", "records": {"card": {"state": "done"}}}],
        silent_feeds=[{"opencode": "opencode", "claude": "claude", "neon": "antigravity"}[runtime]]
        if case == "silent" else ())
    return card, watched, Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


@pytest.mark.parametrize("runtime", ["opencode", "claude", "neon"])
@pytest.mark.parametrize("case,phase,live", [
    ("done advisory", "done", False), ("resident done", "done", False),
    ("closed resumable", "done", False), ("starting", "starting", True),
    ("recovering", "recovering", True), ("owned watches", "waiting", True),
    ("long wait", "waiting", True), ("silent", "unknown", None),
    ("stale writer", "unknown", None), ("generation change", "running", True),
])
def test_c19_room_cli_posture_and_allocator_share_execution(case, phase, live, runtime, monkeypatch):
    import oc_allocator
    import oc_allocator_loop
    import oc_posture
    import oc_standing
    import seat_turn
    import oc_view_now
    from engine.meta import items
    card, watched, room = projected(case, runtime)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, *a, **kw: room))
    monkeypatch.setattr(oc_view_now, "window_inventory", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("Private runtime inventory must not be read.")))
    row = room.session(card["id"], index_only=True)["data"]
    assert (row["phase"], row["turn_live"]) == (phase, live)
    assert row["assessment"]["work"]["phase"] == phase
    assert bool(room.sessions(running=True)["items"]) is (live is True)
    view = room.programs(include_sealed=True)["items"][0]
    assert view["turn_live"] is live
    posture, _ = oc_posture.read_view()
    assert posture[P]["turn_live"] is live
    assert bool(posture[P]["busy_sessions"]) is (live is True)
    assert bool(oc_allocator.observed_running()["sessions"]) is (live is True)
    # The joined deterministic allocator consumes the same Room vector, not spend or a saved plan.
    running = oc_allocator_loop.room_execution(room=room)
    state = {"programs": {P: {"state": "running", "lines": 0}}}
    oc_allocator_loop.observe({"programs": [{"key": P, "program": P,
        "ladders": {"implementers": {"roles": ["worker"]}}}]}, running, state)
    observed = state["programs"][P]
    assert observed["state"] == ("running" if live is True else "planned_running")
    assert bool(observed.get("core_unknown")) is (view["status"] == "UNKNOWN")
    raw = index.session(room.store, card["id"])
    assert items._live(raw, meta=room.meta) is (None if phase == "unknown" else True)
    if case != "silent":
        turn = seat_turn._card_turn(card, watched=watched)
        assert turn.phase == phase and turn.live is live
        if case == "done advisory":
            assert row["settled"] is False
            assert "collection_blocked:advisory" in row["assessment"]["diagnostics"]["codes"]
            assert "settled" not in seat_turn.format_state_line(card["id"], runtime, turn)
    # Standing existence/resumability is a lifecycle fact, independent of work.
    monkeypatch.setattr(room, "session", lambda *a, **kw: {"data": row})
    held = oc_standing.read_session(card["id"])
    assert held.holder_exists and held.resumable_holder is (None if phase == "unknown" else True)
    assert held == oc_standing.read_session(card["id"], resumable=True)


@pytest.mark.parametrize("status,owed,expected", [
    ("done", None, "forgettable"), ("done", {"items": ["Dan: read"]}, "needs_you"),
    ("running", None, "running"), ("paused", None, "paused"), ("unknown", None, "unjudged"),
    ("waiting", None, "running"),
])
def test_surface_groups_keep_obligations_and_unknown_distinct(status, owed, expected):
    from program_cards import surface_group
    assert surface_group(status, owed=owed) == expected


def test_surface_group_reads_an_unfulfilled_seal_request_as_needs_you_and_a_scheduled_wait_as_running():
    """Row 6a is the Manager's act (needs_you) while 6b and bare waiting stay running work."""
    from program_cards import surface_group
    asked = {"by": "Conductor -001", "at": T0, "why": "finished"}
    assert surface_group("waiting", lifecycle={"seal_requested": asked}) == "needs_you"
    assert surface_group("waiting", lifecycle={"seal_requested": {**asked, "fulfilled": True}}) == "running"
    assert surface_group("waiting", scheduled_wait={"due_at": T0, "overdue": False}) == "running"
    assert surface_group({"status": "waiting", "lifecycle": {"seal_requested": asked},
                          "scheduled_wait": {"due_at": T0, "overdue": False}}) == "needs_you"


@pytest.mark.parametrize("method", ["write", "sync", "resume", "stop", "typed_wait", "milestone"])
@pytest.mark.parametrize("envelope_ok,hold,error", [(True, False, None), (True, None, {"code": "unknown_coverage"}),
                                                  (False, True, None)])
def test_program_cards_retired_or_unanswered_hold_is_exit_five_before_writes(
        method, envelope_ok, hold, error, tmp_path, monkeypatch):
    import program_cards
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_retired1")
    fake = SimpleNamespace(
        me=lambda **kw: {"data": {"session": "ses_retired1", "role": "conductor", "program": P}},
        holds=lambda *a, **kw: {"ok": envelope_ok, "error": error,
                               "data": {"ok": hold, "refusal": "The current Conductor holds this program."}})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    cards = program_cards.ProgramCards(tmp_path / "cards", tmp_path / "locks", warn=lambda text: None)
    kwargs = {"write": {"by": "Conductor"}, "sync": {}, "resume": {},
              "stop": {"at": T0, "identity": ["DR-1"], "since": T0, "by": "Conductor"},
              "typed_wait": {"decision": "DR-1", "ref": "[ap:DECIDE]", "since": T0, "by": "Conductor"},
              "milestone": {"name": "Ready", "on": None, "at": T0, "record": "[ap:RESULT]", "by": "Conductor"}}[method]
    call = getattr(cards, method)
    with pytest.raises(SystemExit) as refusal:
        result = call(None, P, **kwargs) if method in ("write", "sync") else call(P, **kwargs)
        if inspect.isawaitable(result):
            asyncio.run(result)
    assert refusal.value.code == 5
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("role,hold", [("conductor", True), ("conductor_fork", True), ("manager", False),
                                      ("worker", False), ("helper", False)])
def test_program_cards_active_conductor_and_other_callers_continue(role, hold, tmp_path, monkeypatch):
    from program_cards import ProgramCards
    calls = []
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_current1")
    fake = SimpleNamespace(me=lambda **kw: {"data": {"session": "ses_current1", "role": role, "program": P}},
        holds=lambda *a, **kw: (calls.append((a, kw)) or {"ok": True, "data": {"ok": hold}}))
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    cards = ProgramCards(tmp_path / "cards", tmp_path / "locks")
    cards._save({"core": "PARITY"})
    assert cards.resume(P, at=T0)["resumed_at"] == T0
    assert bool(calls) is (role in ("conductor", "conductor_fork"))


def test_program_cards_retired_conductor_fork_cannot_create_a_lock(tmp_path, monkeypatch):
    from program_cards import ProgramCards
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_retiredfork1")
    fake = SimpleNamespace(me=lambda **kw: {"data": {"session": "ses_retiredfork1",
        "lifetime_class": "conductor_fork", "program": P}}, holds=lambda *a, **kw: {"ok": True, "data": {"ok": False}})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    with pytest.raises(SystemExit) as refusal:
        ProgramCards(tmp_path / "cards", tmp_path / "locks").resume(P)
    assert refusal.value.code == 5 and not list(tmp_path.iterdir())


@pytest.mark.parametrize("sid,retired", [("ses_current1", False), ("ses_retired1", True)])
def test_joined_program_cards_uses_real_room_holds_before_a_new_roots_local_write(
        sid, retired, tmp_path, monkeypatch):
    """LG-26 crosses the real Room/Meta authority seam, including an untenured target root."""
    from program_cards import ProgramCards
    sessions = [make_card1(s, program=P, role="conductor", lifetime_class="conductor")
                for s in ("ses_retired1", "ses_current1")]
    store = make_meta_store(sessions=sessions, programs=[{"handle": P, "kind": "full"}],
        tenures=[{"program": P, "number": i + 1, "session": s}
                 for i, s in enumerate(("ses_retired1", "ses_current1"))])
    close = store.close
    store.close = lambda: None
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room))
    cards = ProgramCards(tmp_path / "cards", tmp_path / "locks")
    cards._save({"core": "NEW001"})
    monkeypatch.setenv("OPENCODE_SESSION_ID", sid)
    before = (cards.folder / "NEW001.json").read_bytes()
    try:
        if retired:
            with pytest.raises(SystemExit) as refusal:
                cards.resume("[ap:NEW001]", at=T0)
            assert refusal.value.code == 5
            assert not cards.lock_dir.exists()
            assert (cards.folder / "NEW001.json").read_bytes() == before
        else:
            assert cards.resume("[ap:NEW001]", at=T0)["resumed_at"] == T0
            assert (cards.folder / "NEW001.json").read_bytes() != before
    finally:
        close()


def test_joined_room_pause_and_seal_flow_through_default_app_builder_and_http(tmp_path, monkeypatch):
    """No paused/sealed Room projection is stubbed: Meta, Room, the default builder and HTTP all run."""
    from dataclasses import replace
    from datetime import datetime, timezone
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    import json
    import threading
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "transcription-pane"))
    import server
    from pane_program_cards import SnapshotBuilder
    from program_cards import ProgramCards
    from oc_pins import SessionPins
    from oc_history_settings import load
    from universe import UniverseEvidence
    paused, sealed = "[ap:PAUSE1]", "[ap:SEALED]"
    pause = {"paused_at": datetime.fromtimestamp(T0 - 10, timezone.utc).isoformat(),
             "by": "Dan", "via": "cli"}
    store = make_meta_store(programs=[
        {"handle": paused, "kind": "quick", "status": "done",
         "records": {"card": {"state": "halted", "at": T0 - 20}, "pause": pause}},
        {"handle": sealed, "kind": "full", "records": {"card": {"state": "running", "at": T0 - 20}}}])
    seal_line = {"state": "sealed", "outcome": "completed", "sealed_at": (T0 - 5) * 1000,
                 "seal": "[ap:SEAL01]"}
    records = SimpleNamespace(seal=lambda handle: seal_line if handle == sealed else None)
    room = Room.over(store, meta=Meta(store, feeds={"records": records}, clock=lambda: T0), clock=lambda: T0)
    close = store.close
    store.close = lambda: None
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room))
    settings = replace(load(), library_dir=str(tmp_path / "library"), lock_dir=str(tmp_path / "locks"))
    cards = ProgramCards(settings.mark_path("cards"), settings.mark_lock("cards"))
    pins = SessionPins(settings.mark_path("stars"), settings.mark_lock("stars"), clock=lambda: T0)
    for core, state in (("PAUSE1", "halted"), ("SEALED", "running")):
        cards._save({"core": core, "root": f"[ap:{core}]", "kind": "full", "title": core,
                     "result": {"state": state, "at": T0 - 20, "text": "Current result"},
                     "owed": {"items": []}})
        pins.set("program:" + core)
    # An empty secondary seal display cannot erase Room's real completed lifecycle.
    evidence = UniverseEvidence(settings=settings, pins=pins, ledger=lambda: {})
    builder = SnapshotBuilder(cards, pins, evidence)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.program_cards, httpd.session_pins = cards, pins
    httpd.session_universe, httpd.program_card_snapshot = evidence, builder
    builder._lap()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        listed = {r["program"]: r for r in room.programs(include_sealed=True)["items"]}
        assert listed[paused]["pause"] == room.program(paused, index_only=True)["data"]["pause"]
        assert listed[sealed]["lifecycle"] == room.program(sealed, index_only=True)["data"]["lifecycle"]
        connection = HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
        connection.request("GET", "/api/program-cards")
        response = connection.getresponse()
        answer = json.loads(response.read())
        connection.close()
        assert response.status == 200
        rows = {r["core"]: r for group in answer["groups"] for r in group["programs"]}
        assert rows["PAUSE1"]["group"] == "paused"
        assert rows["SEALED"]["group"] == "forgettable"
        assert rows["SEALED"]["sealed"] is True and rows["SEALED"]["seal_outcome"] == "completed"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        builder.close()
        close()


@pytest.mark.parametrize("sid", ["ses_room123", "cc-00000000-0000-4000-8000-000000000001",
                                "agy-00000000-0000-4000-8000-000000000001"])
def test_inbox_target_identity_uses_room_for_every_runtime(sid, monkeypatch):
    import oc_inbox_agent
    import oc_client
    import oc_claude
    from engine.meta.feeds import HostAntigravity
    def refuse(*args, **kwargs):
        raise AssertionError("No native runtime is read by the Room inventory proof.")
    monkeypatch.setattr(oc_client, "oc_get", refuse)
    monkeypatch.setattr(oc_claude, "connect", refuse)
    monkeypatch.setattr(HostAntigravity, "session", refuse)
    calls = []
    def session(given, **kwargs):
        calls.append((given, kwargs))
        return {"data": {"id": sid, "program": P, "socket": "[ap:SOCKET]",
                         "role": "conductor", "lifetime_class": "conductor"}}
    fake = SimpleNamespace(session=session, program=lambda *a, **kw: {"data": {"holder": {"session": sid}}})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    assert oc_inbox_agent.describe_target(sid) == {
        "target": sid, "program": P, "socket": "[ap:SOCKET]", "conductor": True, "why": None}
    assert calls == [(sid, {"fresh": True})]
    assert oc_inbox_agent._conductor_now(P) == sid


def test_neon_room_app_rows_reach_actual_sessions_js_running_items(tmp_path, monkeypatch):
    """The two cold Neon witnesses traverse the real Python projection and real JavaScript running owner."""
    import json
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "transcription-pane"))
    from claude_live import ClaudeFacade, session_projection
    from claude_reader import ClaudeReader
    ids = ["agy-11111111-1111-4111-8111-111111111111", "agy-22222222-2222-4222-8222-222222222222"]
    programs = ["[ap:NEONAA]", "[ap:NEONBB]"]
    cards = [make_card1(sid, runtime="neon", phase=phase, program=program, role="conductor",
                        labels={"kind": "conductor", "conductor_n": "1", "program": program})
             for sid, phase, program in zip(ids, ("running", "waiting"), programs)]
    store = make_meta_store(sessions=cards,
        programs=[{"handle": p, "kind": "full", "records": {"card": {"state": "done"}}} for p in programs],
        tenures=[{"program": p, "number": 1, "session": sid} for p, sid in zip(programs, ids)])
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    facade = ClaudeFacade(ClaudeReader([{"id": "fixture", "root": str(tmp_path)}]), room=lambda wanted: {
        sid: room.session(sid, index_only=True)["data"] for sid in wanted}, clock=lambda: T0)
    facade.claude_list.autostart = False
    try:
        records = [{"execution_id": card["id"], "native_uuid": card["id"][4:], "backend": "antigravity",
            "role": "conductor", "owner": "owned", "state": "ready", "generation": 1,
            "title": f"{p}-001 · Neon parity", "labels": card["labels"], "program": p,
            "pending_message_uuids": [], "created_at": T0 - 10} for p, card in zip(programs, cards)]
        envelopes = {sid: room.session(sid, index_only=True)["data"] for sid in ids}
        evidence = facade._universe_rows(records, envelopes=envelopes)
        assert [row["turn_live"] for row in evidence] == [True, True]
        rows = [facade._list_row({**record, **session_projection(envelopes[record["execution_id"]])}, None, None)
                for record in records]
        for row in rows:
            assert row["liveState"]["pending_message_uuids"] == []
            row["liveState"].pop("primary_turn_open", None)
        assert {p["program"] for p in room.programs(running=True)["items"]} == set(programs)
        driver = r"""
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),{createRequire}=require('node:module');
const root=process.argv[1],file=path.join(root,'transcription-pane/tests/claude-live-sessions.test.cjs');
const text=fs.readFileSync(file,'utf8'),prefix=text.slice(0,text.indexOf('\ntest('));
const scope={require:createRequire(file),__dirname:path.dirname(file),module:{exports:{}},
 TextEncoder,TextDecoder,AbortController,URL,URLSearchParams,Response,setImmediate,queueMicrotask,console};
vm.runInNewContext(prefix+'\nmodule.exports=fixture;',scope);
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
(async()=>{const f=scope.module.exports(url=>url.startsWith('/api/claude/sessions')?
 {schemaVersion:1,backend:'claude',status:'complete',hasMore:false,sessions:rows}:undefined,{sidebarOnly:false});
 await f.api.list();process.stdout.write(JSON.stringify(f.api.runningItems()));})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result = subprocess.run(["node", "-e", driver, str(root)], input=json.dumps(rows), text=True,
                                capture_output=True, timeout=30, check=True)
        actual = json.loads(result.stdout)
        assert actual["source"] == "live"
        assert {item["key"] for item in actual["items"]} == {"p:NEONAA", "p:NEONBB"}
        assert sum(item["busy"] for item in actual["items"]) == 1
        assert sum(item["waiting"] for item in actual["items"]) == 1
    finally:
        facade.claude_list.close()
        store.close()


def test_opencode_app_retains_known_done_and_live_rows_beyond_the_native_page(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "transcription-pane"))
    from opencode_programs import OpenCodePrograms
    done = make_card1("ses_nativedone1", program=P)
    older = make_card1("ses_oldrunning1", program="[ap:OLDAPP]", phase="running")
    store = make_meta_store(sessions=[
        {"id": done["id"], "program": P, "recency": T0, "facts": {"card1": done}},
        {"id": older["id"], "program": "[ap:OLDAPP]", "created": T0 - 40 * 86400,
         "recency": T0 - 40 * 86400, "facts": {"card1": older}}])
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    # The production reader owns its Room. Preserve this fixture's shared store for assertions below.
    room.store.close = lambda: None
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room))
    def request(path, timeout):
        if path.startswith("/api/session?"):
            return [{"id": done["id"], "title": "A native done row", "metadata": {"kind": "seat", "program": P},
                     "time": {"created": T0 * 1000, "updated": T0 * 1000}}]
        if path == "/api/session/active":
            return {done["id"]: {"type": "busy"}}  # Contradictory native evidence never overrides Room.
        raise AssertionError(path)
    owner = OpenCodePrograms(request=request, clock=lambda: T0, spawn=lambda work: None)
    answer = owner._read(10, full=True)
    rows = {row["id"]: row for row in answer["sessions"]}
    assert rows[done["id"]]["phase"] == "done" and rows[done["id"]]["turn_live"] is False
    assert rows[done["id"]]["nativeBusy"] is True
    assert rows[older["id"]]["phase"] == "running" and rows[older["id"]]["turn_live"] is True
    owner.cached, owner.last_full_scan = (T0, answer), T0
    assert older["id"] in {row["id"] for row in owner.programs("week")["sessions"]}


def test_standing_app_uses_declared_roles_and_room_health_not_a_cli_child(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "transcription-pane"))
    import standing_agents
    import usage_db_sources
    calls = []
    monkeypatch.setattr(usage_db_sources, "standing_roles", lambda: {"inbox", "desk"})
    def holder(role):
        calls.append(role)
        return {"data": {"session": "ses_standing1", "number": 3, "phase": "done", "backend": "opencode"}}
    fake = SimpleNamespace(holder=holder, health=lambda: {"data": {"roles": {
        "inbox": {"state": "covering", "holder_exists": True, "resumable_holder": True},
        "desk": {"state": "unknown", "holder_exists": True, "resumable_holder": None}}}})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    def no_child(*args, **kwargs):
        raise AssertionError("Room is the standing status authority.")
    code, payload = standing_agents.StandingAgents(runner=no_child, clock=lambda: T0).status()
    assert code == 200 and set(payload["agents"]) == {"inbox", "desk"}
    assert payload["agents"]["inbox"]["status"]["status"] == "covering"
    assert payload["agents"]["desk"]["status"]["resumable_holder"] is None
    assert set(calls) == {"role:inbox", "role:desk"}


def test_program_card_pause_cache_reads_room_not_private_tables(tmp_path, monkeypatch):
    import sqlite3
    from engine.store import FILE_NAME
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "transcription-pane"))
    import pane_program_cards
    import pane_room
    import program_cards
    cache = pane_program_cards._EnginePauseCache()
    # An absent store is a fail-closed empty answer that creates nothing on disk.
    token0, empty = cache.all_paused(tmp_path / "must-not-open", None)
    assert token0 == 0 and dict(empty) == {}
    assert not list(tmp_path.iterdir())
    # One real isolated store carrying the canonical pause record the cards builder consumes.
    pause = {"paused_at": "2026-12-06T23:00:00Z", "by": "Dan", "via": "cli", "why": "hold",
             "ref": P, "unpaused_at": None, "unpaused_by": None, "unpaused_via": None}
    store = make_meta_store(programs=[{
        "handle": P, "core": "PARITY", "root_id": "root-PARITY", "name": "Program PARITY",
        "kind": "quick", "promoted": None, "status": "running", "registry": None, "conductor": None,
        "conductor_n": None, "launched_by": None, "read_at": T0, "version": 1, "updated_at": T0,
        "records": {"pause": pause, "card": {"state": "running", "at": T0 - 60}}}], now=T0)
    db_path = tmp_path / "store" / FILE_NAME
    try:
        db_path.parent.mkdir()
        store.backup(db_path)
    finally:
        store.close()
    assert not hasattr(pane_program_cards, "sqlite3")
    connects, opens, program_calls = [], [], []
    real_connect = getattr(sqlite3, "connect")

    def connect(*args, **kwargs):
        connects.append((args, dict(kwargs)))
        return real_connect(*args, **kwargs)

    real_open = pane_room.open_room

    def open_room(*args, **kwargs):
        opens.append((args, dict(kwargs)))
        return real_open(*args, **kwargs)

    real_program = Room.program

    def program(room, *args, **kwargs):
        program_calls.append((args, dict(kwargs)))
        return real_program(room, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(pane_room, "open_room", open_room)
    monkeypatch.setattr(Room, "program", program)
    try:
        first, rows = cache.all_paused(db_path, None)
        assert len(opens) == 1 and len(connects) == 1
        assert "?mode=ro" in str(connects[0][0][0]) and connects[0][1].get("uri") is True, (
            "the pause cache must read through Store.reader's one read-only connect"
        )
        assert any(args == (P,) and kw.get("index_only") is True for args, kw in program_calls), (
            "the pause cache must read Room.program(index_only=True)"
        )
        assert rows["PARITY"]["in_force"] is True and rows["PARITY"]["by"] == "Dan"
        # The unchanged store keeps the cached answer: no second open, connect or program read.
        second, rows2 = cache.all_paused(db_path, None)
        assert second == first and dict(rows2["PARITY"]) == dict(rows["PARITY"])
        assert len(opens) == 1 and len(connects) == 1 and len(program_calls) == 1
        # pauses() hands the caller's explicit meta_db_path through to the canonical cache.
        monkeypatch.setattr(pane_program_cards, "_engine_pause_cache", cache)
        owner = SimpleNamespace(pause_reader=program_cards.pauses, meta_db_path=db_path)
        found = pane_program_cards.pauses(owner, None, None, None, core="PARITY")
        assert found["PARITY"]["in_force"] is True and found["PARITY"]["by"] == "Dan"
    finally:
        cache._close_conn()


def test_f2a_negative_static_contracts():
    root = Path(__file__).resolve().parents[1]
    turn = (root / "scripts/seat_turn.py").read_text()
    history = (root / "scripts/oc_history.py").read_text()
    assert "from session_card import LIVE_PHASES" in turn
    assert "LIVE_PHASES =" not in turn
    assert '("starting", "running", "waiting", "recovering")' not in history
    assert "_superseded_socket_workers" not in (root / "scripts/oc_view_now.py").read_text()
    for retired in ("running-gauges.js", "running-strip.js", "running-strip.css", "program-shape.js", "m-programs.html", "m-programs.css"):
        assert not (root / "transcription-pane/static" / retired).exists(), f"retired V1 asset still present: {retired}"
    assert "LANES =" not in (root / "transcription-pane/pane_tokens.py").read_text()
    for filename, symbol in [("oc_doorbell.py", "proc_witness"), ("oc_view_run.py", "witness_matches"),
                             ("oc_view_cache.py", "witness_matches"), ("oc_export_git.py", "proc_witness"),
                             ("engine/switchboard/return_actions.py", "proc_witness"),
                             ("oc_inbox_agent.py", "witness_matches")]:
        assert symbol in (root / "scripts" / filename).read_text()
