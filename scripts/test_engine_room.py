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
from fixtures.w1_fixtures import T0, make_card1, make_meta_store, put_tenures

P, S = "[ap:PROG01]", "[ap:SOCK01]"
N = "agy-00000000-0000-4000-8000-000000000003"
C = "cc-00000000-0000-4000-8000-000000000001"
SCRIPTS = Path(__file__).resolve().parent


def room_over(store, *, meta=None):
    from engine.room import Room
    return Room.over(store, meta=meta or Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


def test_h19_room_sid_refuses_malformed_prefixed_ids_and_bare_uuids():
    """WO-2/F3: Room's one session-id gate delegates strictly to the session codec (no prefix fallback)."""
    from engine.room import _sid

    for bad in ("cc-not-a-uuid", "agy-not-a-uuid", "264034ef-5869-4883-96a3-67129eb9dfbe"):
        with pytest.raises(ValueError):
            _sid(bad)
    assert _sid("session:" + C) == C
    assert _sid("ses_a") == "ses_a"


def _f2_member(sid="ses_impl", *, row="IMPL.primary", kind="seat", at=T0 - 30,
               socket=S, accepted=True, phase="done", **changes):
    """Local F2 fixture: producer factories remain unchanged."""
    card = make_card1(sid, phase=phase, program=P, socket=socket)
    facts = {"card1": card, "metadata": {"kind": kind, "program": P, "row": row},
             "qualifying_assignments": [{"input": "msg_launch", "at": at, "kind": "launch", "socket": socket}]
             if accepted else []}
    return {"id": sid, "backend": "opencode", "program": P, "socket": socket, "kind": kind,
            "created": at - 1, "recency": at + 1, "role": row, "facts": facts, **changes}


def test_f2_program_work_facts_and_clock_passes_are_real_read_only_room_projections(monkeypatch):
    from engine.alloc import Allocator
    import oc_seat_posture
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    rows = [_f2_member(phase="running"), _f2_member("ses_clock", row="ANALYST.wallclock", at=T0 - 20),
            _f2_member("ses_old_tower", row="ANALYST.wallclock", at=T0 - 10,
                       title="⚡ QUICK · THE TOWER · old flight"),
            _f2_member("ses_tower", row="ANALYST.tower", at=T0 - 5, phase="running")]
    store = make_meta_store(sessions=rows, programs=[{"handle": P, "kind": "quick"}])
    Allocator(store).set_policy(P, source="seed", updated_by="fixture")
    statements = []
    store.db.set_trace_callback(statements.append)
    answer = room_over(store).program(P, index_only=True)
    assert_envelope(answer)
    facts, passes = answer["data"]["work_facts"], answer["data"]["clock_passes"]
    assert facts["coverage"] == "complete" and facts["active_qualifying"] is True
    assert [u["id"] for u in facts["qualifying_units"]] == ["ses_impl:msg_launch"]
    assert facts["latest_at"] == T0 - 30
    assert [r["session"] for r in passes["passes"]] == ["ses_clock"]
    assert passes["latest"]["session"] == "ses_clock" and passes["running"] is None
    assert passes["excluded_towers"] == ["ses_old_tower", "ses_tower"]
    assert answer["data"]["allocator"]["state"] == "active"
    assert not any(s.lstrip().upper().startswith(("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "BEGIN"))
                   for s in statements)


@pytest.mark.parametrize("kind", [
    "helper", "seat_fork", "conductor", "conductor_fork", "manager", "manager_fork", "standing",
    "warm", "boom", "finder", "desk", "proxy", "claim-writer", "engine-daily", "desk_report", "probe",
])
def test_f2_qualifying_optimizer_work_excludes_support_kinds(kind):
    from engine.meta import rules
    assert rules.qualifying_optimizer_work(_f2_member(kind=kind), {S: {"socket": S}}, P) == []


@pytest.mark.parametrize("row", [
    "ANALYST.wallclock", "ANALYST.tower", "PREPASS", "SURVEY", "CONSOLIDATOR", "READER.planner",
    "RECON_FALLBACK", "PROMPT_AUTHOR", "AUDIT_IMPL.findings", "AUDIT_OTHER.adjudicator",
    "MGR_TOOL.desk_report", "FORKLIFT", "CONDUCTOR", "HELPER.quick",
])
def test_f2_qualifying_optimizer_work_excludes_support_rows(row):
    from engine.meta import rules
    assert rules.qualifying_optimizer_work(_f2_member(row=row), {S: {"socket": S}}, P) == []


def test_f2_qualifying_work_requires_matching_stamp_acceptance_and_no_reading_origin():
    import copy
    from engine.meta import rules
    row = _f2_member()
    for key, value in (("program", None), ("program", "[ap:OTHER1]"), ("fork_source", "manager"),
                       ("forklift", True), ("parent_seat", "ses_parent"), ("support", True)):
        changed = copy.deepcopy(row)
        changed["facts"]["metadata"][key] = value
        assert rules.qualifying_optimizer_work(changed, {S: {"socket": S}}, P) == []
    assert rules.qualifying_optimizer_work(_f2_member(accepted=False), {S: {"socket": S}}, P) == []
    assert rules.qualifying_optimizer_work(_f2_member(parent="ses_parent"), {S: {"socket": S}}, P) == []
    assert rules.qualifying_optimizer_work(_f2_member(place="FORKLIFT"), {S: {"socket": S}}, P) == []
    assert rules.qualifying_optimizer_work(row, {S: {"socket": S, "title": "SUPPORT · read only"}}, P) == []
    failed = copy.deepcopy(row)
    failed["facts"]["card1"].update(generation=0, faults=[{"code": "launch_failed", "detail": {}}])
    assert rules.qualifying_optimizer_work(failed, {S: {"socket": S}}, P) == []


@pytest.mark.parametrize("row", ["RESEARCH.implementation", "PROSE.report", "unknown"])
def test_f2_bound_implementer_research_prose_and_unknown_seats_qualify(row):
    from engine.meta import rules
    assert rules.qualifying_optimizer_work(_f2_member(row=row), {S: {"socket": S}}, P)
    assert not rules.qualifying_optimizer_work(_f2_member(row=row), {}, P)
    assert rules.qualifying_optimizer_work(_f2_member(row=row, socket=P), {}, P)


def test_f2_non_manager_implementer_fork_is_not_blanket_excluded():
    from engine.meta import rules
    member = _f2_member(kind="fork")
    member["facts"]["metadata"]["fork_source"] = "worker"
    assert rules.qualifying_optimizer_work(member, {S: {"socket": S}}, P)


def test_f2_clock_projection_excludes_each_tower_identity_without_state():
    from engine.meta import rules
    rows = [_f2_member("ses_real", row="ANALYST.wallclock"),
            _f2_member("ses_new", row="ANALYST.tower"),
            _f2_member("ses_legacy", row="ANALYST.wallclock", title="⚡ QUICK · THE TOWER · old"),
            _f2_member("ses_marked", row="ANALYST.wallclock"),
            _f2_member("ses_history", row="ANALYST.wallclock")]
    rows[3]["facts"]["metadata"]["optimizer_mode"] = "tower"
    projected = rules.clock_passes(rows, tower_history=["ses_history"], coverage="complete")
    assert [p["session"] for p in projected["passes"]] == ["ses_real"]
    assert projected["excluded_towers"] == ["ses_history", "ses_legacy", "ses_marked", "ses_new"]


def test_f2_legacy_tower_is_excluded_under_the_actual_program_seat_title_wrapper():
    from engine.meta import rules
    from oc_seat import program_socket_title
    socket = "[ap:TOWER1]"
    name = f"{socket} ⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · 12:00 UTC · quick-sol61-xhigh"
    tail = program_socket_title(socket, None, agent="quick-sol61-xhigh", quick=True, source=(name, "", ""))
    wrapped = f"{P}-001 ▸ ⚡ quick worker · {tail}"
    projected = rules.clock_passes([_f2_member("ses_wrapped", row="ANALYST.wallclock", title=wrapped)],
                                   coverage="complete")
    assert projected["passes"] == [] and projected["excluded_towers"] == ["ses_wrapped"]


def test_f2_work_coverage_is_partial_or_unknown_not_complete_when_a_feed_is_unreadable():
    store = make_meta_store(sessions=[_f2_member()], programs=[{"handle": P, "kind": "quick"}],
                            silent_feeds=["antigravity"])
    assert room_over(store).program(P, index_only=True)["data"]["work_facts"]["coverage"] == "partial"
    with store.write("meta") as tx:
        for backend in ("claude", "opencode", "antigravity"):
            index.set_silent(tx, backend, "fixture unreadable", now=T0)
    assert room_over(store).program(P, index_only=True)["data"]["work_facts"]["coverage"] == "unknown"


def test_f2_accepted_assignments_survive_refresh_restart_and_short_episode(monkeypatch):
    from test_engine_meta import build, card, W1
    meta, feeds, clock = build(registry=[])
    assert meta.step(T0)["errors"] == []
    feeds["claude"].put(card(W1, socket=S, created=T0 + 1, busy=True,
                              labels={"kind": "seat", "program": P, "row": "IMPL.primary"}))
    feeds["claude"].take_input(W1, "msg_one", {"v": 1, "kind": "launch"}, busy=False, recency=T0 + 2)
    clock["now"] = T0 + 3
    assert meta.step(clock["now"])["errors"] == []
    accepted = index.session(meta.store, W1)
    assert accepted["assignment"] == "msg_one" and accepted["assignment_at"] == T0 + 3
    assert accepted["facts"]["qualifying_assignments"] == [
        {"input": "msg_one", "at": T0 + 3, "kind": "resume", "socket": S}]
    # A completed episode between two sweeps remains a durable input fact, even after native refresh.
    feeds["claude"].put({**feeds["claude"].cards[W1], "recency": T0 + 4, "busy": False})
    clock["now"] = T0 + 5
    assert meta.step(clock["now"])["errors"] == []
    assert index.session(meta.store, W1)["facts"]["qualifying_assignments"] == accepted["facts"]["qualifying_assignments"]
    restarted = Meta(meta.store, feeds=feeds, clock=lambda: T0 + 6)
    facts = restarted.program(P, index_only=True).work_facts
    assert [u["id"] for u in facts["qualifying_units"]] == [f"{W1}:msg_one"]
    assert facts["active_qualifying"] is False


def test_f2_assignment_history_is_deduplicated_and_capped_at_newest_32():
    from test_engine_meta import build, card, W1
    meta, feeds, clock = build(registry=[])
    meta.step(T0)
    feeds["claude"].put(card(W1, socket=S, created=T0 + 1, busy=True,
                              labels={"kind": "seat", "program": P, "row": "IMPL.primary"}))
    for i in range(35):
        feeds["claude"].take_input(W1, f"msg_{i:02d}", {"v": 1, "kind": "follow-up"},
                                  busy=True, recency=T0 + i + 2)
        clock["now"] = T0 + i + 3
        meta.step(clock["now"])
    history = index.session(meta.store, W1)["facts"]["qualifying_assignments"]
    assert len(history) == 32
    assert [e["input"] for e in history] == [f"msg_{i:02d}" for i in range(3, 35)]


def test_f2_program_detail_and_listing_share_lifecycle_and_pause_without_writes():
    """Conductor -041 steer: F2-A consumes these facts without a private Meta acquisition path."""
    store = conductor_store()
    room = room_over(store)
    view = room.meta.program(P, index_only=True)
    statements = []
    store.db.set_trace_callback(statements.append)
    detail = room.program(P, index_only=True)["data"]
    listed = next(row for row in room.programs()["items"] if row["program"] == P)
    for row in (detail, listed):
        assert row["lifecycle"] == (dict(view.lifecycle) if isinstance(view.lifecycle, dict) else {})
        assert row["pause"] == (dict(view.pause) if isinstance(view.pause, dict) else {})
        assert row["paused"] == bool((view.pause or {}).get("in_force"))
    # W5-B.1 includes seals inside the same read snapshot, including writable in-memory fixtures.
    sql = [statement.strip().upper() for statement in statements]
    assert sql.count("BEGIN DEFERRED") == 1 and sql.count("COMMIT") == 1
    assert not any(statement.startswith(("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE",
                                         "BEGIN IMMEDIATE", "BEGIN EXCLUSIVE")) for statement in sql)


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
    with store.write("seats") as tx:
        put_tenures(tx, P, [{"number": 2, "session": C}, {"number": 3, "session": N}])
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
    from engine.seats import tenures, queue, clock

    def forbidden(*args, **kwargs):
        raise AssertionError("Room must not call a standing schema admission")

    monkeypatch.setattr(tenures, "ensure", forbidden)
    monkeypatch.setattr(queue, "ensure", forbidden)
    monkeypatch.setattr(clock, "ensure", forbidden)
    import oc_claude_view
    monkeypatch.setattr(oc_claude_view, "conversation", lambda *args, **kw: {
        "messages": [], "copy": "live", "label": "fixture conversation", "notes": []})

    def new_questions(room):
        monkeypatch.setattr(room.meta, "_port", forbidden)
        room.programs()
        room.holds(f"program:{P}", session=N, index_only=True)
        room.holds("role:primary", session=N, index_only=True)
        room.holds("manager", session=N, index_only=True)  # LG-22: no resolve -> health -> ensure path.
        room.health()
        room.sessions(running=True)
        room.tenures("manager", index_only=True)
        room.resolve("manager", index_only=True)
        room.holder("role:primary", index_only=True)
        room.me(env={"AGY_CONTEXT_EXECUTION_ID": N})
        room.socket(S, index_only=True)
        room.changes()
        room.turns(N)

    with Store.open(path) as writer:
        with writer.write("meta"):
            room = Room.open(path)
            room.clock = room.meta.clock = lambda: T0
            assert room.store.read_only is True
            assert room.session(N, index_only=True)["data"]["state"] == "closed"
            assert room.program(P, index_only=True)["data"]["holder"]["state"] == "closed"
            assert room.resolve(f"program:{P}", index_only=True)["data"]["state"] == "closed"
            new_questions(room)
            with pytest.raises(WriteRefused):
                with room.store.write("meta"):
                    pass
            room.store.close()
    # W4-E §6.3 #1: Room.programs() answers its page under one explicit read snapshot (BEGIN DEFERRED); every
    # single-entity read above stays a plain read-only SELECT sequence. Neither may write, migrate or take a writer
    # lock (matching scripts/test_engine_boom.py's read-only trace rule).
    assert not any(s.lstrip().upper().startswith(
        ("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE"))
        for s in statements)
    # Even a store predating both module schemas remains unmodified; read coverage is unknown.
    old = tmp_path / "old_room.db"
    with Store.open(old):
        pass
    old_before = old.read_bytes()
    old_room = Room.open(old)
    assert old_room.session(N, index_only=True)["data"]["state"] == "unknown"
    assert old_room.resolve(f"program:{P}", index_only=True)["data"]["status"] == "unknown"
    new_questions(old_room)
    old_page = old_room.programs()
    assert old_page["items"] is None
    assert old_page["error"]["code"] == "prog_migration_pending"
    assert old_page["coverage"] == {"store": "ok", "claude": "silent", "opencode": "silent",
                                    "antigravity": "silent", "workflowy": "silent"}
    assert old_room.holds("role:primary", session=N, index_only=True)["data"]["ok"] is None
    assert old_room.holds("manager", session=N, index_only=True)["data"]["ok"] is None
    assert old_room.health()["data"]["status"] == "unknown"
    old_room.store.close()
    assert old.read_bytes() == old_before
    # W4-E §6.3 #1: Room.programs() answers its page under one explicit read snapshot (BEGIN DEFERRED); every
    # single-entity read above stays a plain read-only SELECT sequence. Neither may write, migrate or take a writer
    # lock (matching scripts/test_engine_boom.py's read-only trace rule).
    assert not any(s.lstrip().upper().startswith(
        ("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE"))
        for s in statements)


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
                                  "session", "sessions", "socket", "turns", "changes", "programs", "holds", "health"])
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
    if verb in ("resolve", "program", "holder", "tenures", "session", "socket", "turns", "holds"):
        argv.insert(1, N if verb in ("session", "turns") else P)
    args = oc_room.parser().parse_args(argv)
    answer = oc_room.dispatch(FakeRoom(), args)
    assert calls[0][0] == verb and answer["ok"]
    if verb in ("program", "tenures", "sessions", "socket", "turns", "changes", "programs"):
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
        sid = (f"agy-6f6f6f6f-6f6f-4f6f-8f6f-{n:012d}" if bad else f"ses_known{n:03d}")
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


@pytest.mark.parametrize("verb", ["sessions", "tenures", "changes", "programs", "health"])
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


def test_w1_f1_room_running_includes_starting_and_owned_watches_on_both_paths(monkeypatch):
    cards = [make_card1(f"ses_{ph}", phase=ph, program=P) for ph in (
        "starting", "running", "waiting", "recovering", "done", "attention", "unknown", "gone")]
    watched = make_card1("ses_watched", program=P)
    cards.append({"id": watched["id"], "program": P, "facts": {"card1": watched, "watched": 1}})
    store = make_meta_store(sessions=cards, programs=[{"handle": P, "kind": "full"}])
    room = room_over(store)
    wanted = {"ses_starting", "ses_running", "ses_waiting", "ses_recovering", "ses_watched"}
    assert {r["id"] for r in room.sessions(running=True)["items"]} == wanted
    assert {r["id"] for r in room.program(P, sessions=True, running=True, index_only=True)["items"]} == wanted
    assert [r["id"] for r in room.sessions(running=True, state="starting")["items"]] == ["ses_starting"]
    for state in ("closed", "ended", "unknown"):
        assert room.sessions(running=True, state=state)["items"] == []
    # Exercise the fresh and include_history selection branches over real same-snapshot Meta views.
    program_read, session_read = room.meta.program, room.meta.session
    monkeypatch.setattr(room.meta, "program", lambda handle, **kw: program_read(handle, sessions=True, index_only=True))
    monkeypatch.setattr(room.meta, "session", lambda sid, **kw: session_read(sid, index_only=True))
    for kwargs in ({"fresh": True}, {"include_history": True}):
        assert {r["id"] for r in room.program(P, sessions=True, running=True, **kwargs)["items"]} == wanted
        assert room.program(P, sessions=True, running=True, state="closed", **kwargs)["items"] == []
    with store.write("meta") as tx:
        index.set_silent(tx, "opencode", "fixture outage", now=T0)
    assert room.sessions(running=True)["items"] == []


@pytest.mark.parametrize("owner,where", [("standing:inbox", "metadata"), ("desk", "labels"), ("program:birth", "card")])
def test_w1_f1_room_session_assessment_reads_birth_attribution(owner, where):
    card = make_card1("cc-5e5e5e5e-5e5e-4e5e-8e5e-00000000000a")
    facts = {"card1": card}
    if where == "card":
        card["labels"]["accounting_owner"] = owner
    else:
        facts[where] = {"accounting_owner": f" {owner} "}
    row = {"id": card["id"], "backend": "claude", "facts": facts}
    data = room_over(make_meta_store(sessions=[row])).session(card["id"], index_only=True)["data"]
    assert data["program"] is None and data["accounting_owner"] == owner
    assert data["turn_live"] is False and data["settled"] is True
    assert data["process_kept"] is True and data["socket_occupied"] is False and data["watched_count"] == 0
    assert data["assessment"]["identity"]["accounting_owner"] == owner


def test_w1_f1_room_programs_filters_execution_bundle_and_keyset_pages():
    programs, cards = [], []
    for n in range(25):
        handle = f"[ap:LIST{n:02d}]"
        programs.append({"handle": handle, "kind": "full" if n % 2 else "quick", "status": "done"})
        cards.append(make_card1(f"ses_list{n}", program=handle, phase="running" if n % 3 else "done"))
    room = room_over(make_meta_store(programs=programs, sessions=cards))
    first = room.programs()
    assert len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
    second = room.programs(cursor=first["next_cursor"])
    assert len(second["items"]) == 5 and not second["has_more"]
    rows = first["items"] + second["items"]
    assert len({r["program"] for r in rows}) == 25
    assert rows == sorted(rows, key=lambda r: (r["status"] != "running", r["program"]))
    for row in rows:
        assert set(row) == {"program", "name", "kind", "status", "paused", "holder", "turn_live", "quiet_since",
                            "active_sessions", "open_legs", "counts", "lifecycle", "pause", "version", "problems",
                            "card_summary"}
        assert row["card_summary"] is None
        assert row["counts"]["active_sessions"] == len(row["active_sessions"])
        assert "turn_live" in row["holder"]
    assert all(r["status"] == "running" for r in room.programs(running=True)["items"])
    assert all(r["status"] == "done" for r in room.programs(status="done")["items"])
    assert all(r["kind"] == "quick" for r in room.programs(kind="quick")["items"])
    assert room.programs(index_only=False)["error"]["code"] == "invalid_argument"
    assert room.programs(status="invalid")["error"]["code"] == "invalid_argument"
    assert room.programs(kind="invalid")["error"]["code"] == "invalid_argument"
    assert room.programs(limit=0)["error"]["code"] == "invalid_argument"
    assert room.programs(cursor="bad")["error"]["code"] == "invalid_argument"


def test_w4e_program_problems_survive_the_materialized_summary_round_trip(tmp_path, monkeypatch):
    """WO-1 (audit F1): a non-empty ProgramView.problems list reads identically from Room.program(P) and from the
    materialized meta_program_summaries row Room.programs() serves, in the same 16-key canonical shape including the additive card summary."""
    from test_engine_program_summaries import W4EWorld, require_core
    require_core()
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=1)
    try:
        handle = world.handles[0]
        # Its quick_state says sealed while no seal record exists: one real, non-empty ProgramView.problems entry.
        world.patch_program(handle, status="sealed")
        world.event("program.changed", handle)
        assert world.step()["errors"] == []
        detail = world.room.program(handle, index_only=True)
        assert detail["ok"], detail
        wanted = detail["data"]["problems"]
        assert "its quick_state says sealed, but no seal record does: read as not sealed" in wanted
        listed = next(row for row in world.room.programs(handles=[handle], include_sealed=True)["items"]
                      if row["program"] == handle)
        assert listed["problems"] == wanted
        assert set(listed) == {"program", "name", "kind", "status", "paused", "holder", "turn_live", "quiet_since",
                               "active_sessions", "open_legs", "counts", "lifecycle", "pause", "version", "problems",
                               "card_summary"}
        assert listed["card_summary"] == detail["data"]["card_summary"]
        stored = world.store.read("SELECT summary_json FROM meta_program_summaries WHERE handle=?", (handle,))
        assert stored and json.loads(stored[0]["summary_json"])["problems"] == wanted
    finally:
        world.close()


def test_w1_f1_room_programs_sealed_filter_uses_local_seal_reader(monkeypatch):
    from test_engine_address import wo1_sealed_env, PROG
    store, _, meta, _, _ = wo1_sealed_env(monkeypatch, state="open", outcome="completed")
    room = room_over(store, meta=meta)
    assert room.programs()["items"] == []
    assert room.programs(include_sealed=True)["items"][0]["status"] == "sealed"
    assert room.programs(status="sealed")["items"][0]["program"] == PROG


@pytest.mark.parametrize("status,records,phase,want", [
    ("done", {"pause": {"problem": "unread"}}, "running", "UNKNOWN"),
    ("done", {"pause": {"paused_at": "2026-01-01T00:00:00Z"}}, "running", "paused"),
    ("done", {"card": {"state": "halted"}}, "waiting", "running"),
    ("done", {"card": {"state": "halted"}}, None, "halted"),
    ("seeded", None, None, "running"),
    ("done", None, None, "done"),
    (None, None, None, "UNKNOWN"),
])
def test_w1_f1_room_programs_status_rows(status, records, phase, want):
    store = make_meta_store(programs=[{"handle": P, "kind": "quick", "status": status, "records": records}],
                            sessions=[make_card1(N, phase=phase, program=P)] if phase else [])
    data = room_over(store).programs()["items"][0]
    assert data["status"] == want
    assert data["paused"] is (want == "paused")


def test_w1_f3_holds_derives_lifecycle_for_a_directly_indexed_row():
    """§6.1: a row indexed without a stored classification reads one lifecycle; holds and program agree on it."""
    store = make_meta_store(programs=[{"handle": P, "kind": "full"}])
    card = make_card1(N, lifetime_class="conductor", program=P)
    with store.write("meta") as tx:
        index.put_sessions(tx, [{"id": N, "backend": "antigravity", "program": P, "tracked": 1,
                                 "facts": {"card1": card}}])
    with store.write("seats") as tx:
        put_tenures(tx, P, [{"number": 1, "session": N}])
    room = room_over(store)
    held = room.holds(f"program:{P}", session=N, index_only=True)
    assert (held["data"]["ok"], held["data"]["holder_session"], held["error"]) == (True, N, None)
    holder = room.program(P, index_only=True)["data"]["holder"]
    assert (holder["session"], holder["state"], holder["status"]) == (N, "open", "live")


def test_w1_f3_active_conductor_blocker_treats_an_unreleased_generation_as_occupied():
    """§6.2: (closed, False, True) blocks; a proved absence does not free a socket no generation released."""
    card = make_card1(C, owner_gone=True, occupied=True, lifetime_class="conductor", program=P)
    store = make_meta_store(sessions=[card], programs=[{"handle": P, "kind": "full"}],
                           tenures=[{"program": P, "number": 1, "session": C}])
    room = room_over(store)
    data = room.session(C, index_only=True)["data"]
    assert (data["state"], data["turn_live"], data["socket_occupied"]) == ("closed", False, True)
    answer = room.active_conductor_blocker(P, index_only=True, fresh=False)
    assert (answer["data"]["blocked"], answer["data"]["code"]) == (True, "holder_socket_occupied")


def test_w1_f1_room_holds_program_active_retired_unknown_and_sealed(monkeypatch):
    from oc_room import exit_code
    store = conductor_store()
    with store.write("seats") as tx:
        put_tenures(tx, P, [{"number": 2, "session": C}, {"number": 3, "session": N}])
    room = room_over(store)
    assert room.holds(f"program:{P}", session=N, index_only=True)["data"]["ok"] is True
    retired = room.holds(P, session=C, index_only=True)
    assert retired["data"]["ok"] is False and retired["data"]["ended_reason"] == "handed_over"
    assert retired["data"]["refusal"] == f"You are retired: Conductor -003 holds {P}; end your turn."
    assert retired["ok"] is True and retired["error"] is None and exit_code(retired) == 0
    with store.write("meta") as tx:
        index.set_silent(tx, "antigravity", "fixture outage", now=T0)
    unknown = room.holds(P, session=N, index_only=True)
    assert unknown["data"]["ok"] is None and unknown["error"]["code"] == "unknown_coverage"
    assert exit_code(unknown) == 5
    from test_engine_address import wo1_sealed_env, PROG, COND1
    store, _, meta, _, _ = wo1_sealed_env(monkeypatch, state="open", outcome="completed")
    sealed = room_over(store, meta=meta).holds(PROG, session=COND1, index_only=True)
    assert sealed["data"]["ok"] is False and sealed["data"]["ended_reason"] == "sealed"
    assert exit_code(sealed) == 0


def test_w1_f1_room_holds_standing_elected_manager_and_unreadable_store(monkeypatch):
    store = make_meta_store(sessions=[make_card1(N)], seats_tenures=[
        {"role": "inbox", "number": 1, "session": C, "ended_at": T0 - 10, "ending": "handover"},
        {"role": "inbox", "number": 2, "session": N}])
    room = room_over(store)
    for scope, role in (("", "inbox"), ("role:inbox", "conductor"), ("watch", "conductor"), ("manager", "conductor")):
        assert room.holds(scope, session=N, role=role, index_only=True)["data"]["ok"] is True
    retired = room.holds("inbox", session=C, index_only=True)
    assert retired["data"]["ok"] is False and retired["data"]["ended_reason"] == "handover"
    assert retired["data"]["refusal"] == "You are retired: Fixture holder holds the inbox; end your turn."
    for key in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    assert room.holds(P)["error"]["code"] == "invalid_argument"
    assert room.holds(P, session=N, fresh=True, index_only=True)["error"]["code"] == "invalid_argument"
    store.close()
    unread = room.holds(P, session=N, index_only=True)
    assert unread["data"]["ok"] is None and unread["error"]["code"] == "unknown_coverage"


def _w1_f1_health_room(*, duties=(), phase="done", heartbeat=T0, started=T0 - 10000, how="held"):
    from engine.room import Room
    from engine.seats import Seats, queue
    from engine.seats.roles import Role, Roles
    store = make_meta_store(sessions=[make_card1(N, phase=phase)], heartbeat_at=heartbeat,
                            seats_tenures=[{"role": "watch", "session": N, "started_at": started}])
    queue.ensure(store)
    roles = Roles({"watch": Role("watch", how, duties=tuple(duties), grace=30)})
    return Room.over(store, seats=Seats(store, roles=roles),
                     meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


@pytest.mark.parametrize("beat", [None, T0 - 301])
def test_w1_f1_room_health_missing_or_stale_keeper_is_unknown(beat):
    room = _w1_f1_health_room(heartbeat=beat)
    health = room.health()["data"]
    assert health["status"] == "unknown" and health["keeper"]["stale"]
    assert all(r["state"] == "unknown" for r in health["roles"].values())


@pytest.mark.parametrize("phase,state,kind,status", [
    ("done", "covering", None, "ok"), ("gone", "overdue", "holder_gone", "degraded"),
    ("unknown", "unknown", None, "unknown")])
def test_w1_f1_room_health_holder_liveness_and_close_projection(phase, state, kind, status):
    health = _w1_f1_health_room(phase=phase).health()["data"]
    assert health["status"] == status
    role = health["roles"]["watch"]
    assert role["state"] == state and role["overdue_kind"] == kind and role["holder_exists"]
    assert role["resumable_holder"] is (True if phase == "done" else False if phase == "gone" else None)
    assert health["watch_backlog"] == {"items_open": 0, "oldest_item_s": None}
    assert health["closes"] == {
        "populated_by": "w1-g", "closes_in_flight": {"claude": 0, "neon": 0, "opencode": 0},
        "close_stuck": [], "release_stuck": [],
        "host_durability": {"status": "unknown", "unhealthy": [], "syncer_lag": False}}


@pytest.mark.parametrize("kind", ["wake", "nudge", "batch"])
def test_w1_f1_room_health_late_duty_is_not_holder_gone(kind):
    from engine.seats.roles import Duty
    duty = Duty("check", kind, every=100, after=100)
    room = _w1_f1_health_room(duties=[duty])
    with room.store.write("seats") as tx:
        if kind in ("wake", "batch"):
            tx.execute("INSERT INTO seats_duties(role,duty,due_at) VALUES ('watch',?,?)",
                       ("check" if kind == "wake" else "batch", T0 - 601))
            if kind == "batch":
                body = {"n": 1, "state": "held", "at": T0 - 1000, "held_at": T0 - 900}
                tx.execute("INSERT INTO seats_items(role,n,state,at,body) VALUES ('watch',1,'held',?,?)",
                           (T0 - 1000, json.dumps(body)))
        else:
            body = {"n": 1, "state": "new", "at": T0 - 101, "item": {"raised_at": T0 - 101}}
            tx.execute("INSERT INTO seats_items(role,n,state,at,body) VALUES ('watch',1,'new',?,?)",
                       (T0 - 101, json.dumps(body)))
    result = room.health()["data"]
    assert result["status"] == "degraded" and result["roles"]["watch"]["state"] == "overdue"
    assert result["roles"]["watch"]["overdue_kind"] == "duty_late"
    assert result["roles"]["watch"]["resumable_holder"] is True


def test_w1_f1_room_health_missing_due_unknown_and_non_gating_watch_backlog():
    from types import SimpleNamespace
    from engine.seats.roles import Duty
    room = _w1_f1_health_room(duties=[Duty("check", "wake", every=100)])
    assert room.health()["data"]["roles"]["watch"]["state"] == "unknown"
    nongating = SimpleNamespace(name="items", kind="nudge", after=10, gates_coverage=False)
    room = _w1_f1_health_room(duties=[nongating])
    with room.store.write("seats") as tx:
        body = {"n": 1, "state": "new", "at": T0 - 100, "item": {"raised_at": T0 - 100}}
        tx.execute("INSERT INTO seats_items(role,n,state,at,body) VALUES ('watch',1,'new',?,?)",
                   (T0 - 100, json.dumps(body)))
    result = room.health()["data"]
    assert result["status"] == "ok" and result["roles"]["watch"]["state"] == "covering"
    assert result["watch_backlog"] == {"items_open": 1, "oldest_item_s": 100}
    with room.store.write("engine") as tx:
        tx.execute("UPDATE engine_heartbeat SET errors=?", (json.dumps({"fixture step": "unread"}),))
    assert room.health()["data"]["status"] == "degraded"


def test_w1_f1_cli_program_running_and_health_payload_exits():
    import oc_room
    room = room_over(conductor_store())
    args = oc_room.parser().parse_args(["program", P, "--sessions", "--running", "--index-only"])
    assert oc_room.dispatch(room, args)["items"] == []
    for status, code in (("unknown", 5), ("degraded", 0), ("ok", 0)):
        answer = room._answer(data={"status": status})
        assert oc_room.exit_code(answer) == code


def test_w1_g_close_hold_commands_and_older_release_projection():
    from engine.meta import closes
    from engine.meta.holds import decider
    from engine.room import Room
    class Commands:
        def __init__(self):
            self.calls = []
        def close_session(self, sid, **params):
            self.calls.append(("close", sid, params))
            return {"ok": True, "status": "already_absent", "absence_proved": True,
                    "close_id": params["close_id"], "generation": params["generation"],
                    "release": {"generation": params["generation"], "outstanding": ["watches"], "released_at": None}}
        def hold_session(self, sid, **params):
            self.calls.append(("hold", sid, params))
            return {"hold": {"ref": params["ref"]}}
        def release_session_hold(self, sid, **params):
            self.calls.append(("release", sid, params))
            return {"released": True}
    card = make_card1(C)
    store = make_meta_store(sessions=[card])
    door = Commands()
    meta = Meta(store, feeds={}, clock=lambda: T0)
    room = Room.over(store, meta=meta, door=door, clock=lambda: T0)
    told = decider("dan", "fixture")
    answer = room.close(C, generation=1, mode="operator", decider=told)
    assert_envelope(answer)
    assert answer["data"]["state"] == "process_absent"
    assert answer["data"]["release_outstanding"] == ["syncer_watch"]
    assert room.hold(C, ref="item:1", decider=told)["ok"]
    assert room.release_hold(C, ref="item:1", decider=told)["data"]["released"]
    assert [c[0] for c in door.calls] == ["close", "hold", "release"]
    assert {e["kind"] for e in store.events()} >= {"hold.admitted", "hold.released"}
    old = closes.for_session(store, C)[0]
    closes._cas(store, old, state="release_stuck", stuck_since=T0)
    card["generation"] = 2
    row = index.session(store, C)
    row["facts"]["card1"] = card
    with store.write("meta") as tx:
        index.put_sessions(tx, [row])
    projected = room.session(C, index_only=True)["data"]["assessment"]["collection"]
    assert projected["close_admission"] is None
    assert projected["release"]["previous"][0]["generation"] == 1
    assert room.sessions(release_stuck=True)["items"][0]["id"] == C
    assert room.closes(state="release_stuck")["items"][0]["generation"] == 1


def test_w1_g_read_only_queries_keep_exact_close_health_shapes(tmp_path):
    from engine.meta import closes
    from engine.meta.holds import decider
    from engine.room import Room
    path = tmp_path / FILE_NAME
    with make_meta_store(sessions=[make_card1(C)]) as source:
        close = closes.Close(source)
        close.admit(C, generation=1, mode="operator", decider=decider("dan"), dispatch=False, now=T0)
        closes._remember(source, "health", {"syncer": {"state": "degraded", "syncer_lag": True}}, T0)
        source.backup(path)
    with Store.reader(path) as reader:
        traced = []
        reader.db.set_trace_callback(traced.append)
        room = Room.over(reader, clock=lambda: T0)
        assert room.closes()["items"][0]["state"] == "admitted"
        assert room.sessions(release_stuck=True)["items"] == []
        assert room.session(C, index_only=True)["data"]["assessment"]["collection"]["close_admission"]["generation"] == 1
        health = room.health()["data"]
        assert health["status"] == "degraded"
        block = health["closes"]
        assert set(block) == {"populated_by", "closes_in_flight", "close_stuck", "release_stuck", "host_durability"}
        assert block["populated_by"] == "w1-g"
        assert isinstance(block["close_stuck"], list) and isinstance(block["release_stuck"], list)
        assert set(block["host_durability"]) == {"status", "unhealthy", "syncer_lag"}
        assert not any(s.lstrip().upper().startswith(("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "REPLACE",
                                                      "DROP"))
                       for s in traced)
        # W4-E: a bulk listing holds ONE read snapshot. ``BEGIN DEFERRED`` takes no writer lock and the only
        # statements it adds are the snapshot's own; a writer BEGIN (IMMEDIATE/EXCLUSIVE) stays forbidden.
        assert all(s.lstrip().upper() == "BEGIN DEFERRED"
                   for s in traced if s.lstrip().upper().startswith("BEGIN"))


@pytest.mark.parametrize(("argv", "method", "expected"), [
    (["close", C, "--mode", "handover", "--why", "fixture"], "close",
     {"mode": "handover", "why": "fixture", "generation": None}),
    (["closes", "--state", "release_stuck", "--session", C], "closes",
     {"state": "release_stuck", "session": C, "release_stuck": False, "limit": 20, "cursor": None}),
    (["hold", C, "--ref", "item:1", "--class", "stays"], "hold",
     {"ref": "item:1", "hold_class": "stays", "expiry": None}),
    (["release-hold", C, "--ref", "item:1"], "release_hold", {"ref": "item:1"}),
    (["sessions", "--release-stuck"], "sessions",
     {"running": False, "program": None, "kind": None, "state": None, "lifetime_class": None,
      "backend": None, "release_stuck": True, "limit": 20, "cursor": None}),
])
def test_w1_g_cli_close_cases_are_additive_and_exact(argv, method, expected):
    import oc_room
    calls = []
    class Surface:
        def __getattr__(self, name):
            return lambda *args, **kwargs: calls.append((name, args, kwargs)) or {"ok": True}
    answer = oc_room.dispatch(Surface(), oc_room.parser().parse_args(argv))
    assert answer == {"ok": True}
    assert calls == [(method, () if method in ("closes", "sessions") else (C,), expected)]


def _c1_inbox_room(*, items=(), batches=(), window=None, nudge=False):
    from engine.room import Room
    from engine.seats import Seats, queue
    from engine.seats.roles import Address, Duty, Role, Roles
    store = make_meta_store(sessions=[make_card1(C), make_card1(N)], seats_tenures=[
        {"role": "primary", "session": C, "started_at": T0 - 10000},
        {"role": "inbox", "session": N, "started_at": T0 - 10000}])
    with queue.edit(store, "inbox") as doc:
        doc["items"] = {str(r["n"]): r for r in items}
        doc["batches"] = {r["id"]: r for r in batches}
        doc["window"] = window
    duties = [Duty("batch", "batch")]
    if nudge:
        duties.append(Duty("items", "nudge", after=100))
    roles = Roles({"inbox": Role("inbox", "held", duties=tuple(duties)),
                   "primary": Role("primary", "adopted")},
                  {"manager": Address("manager", "inbox-if-covering-else-primary")})
    return Room.over(store, seats=Seats(store, roles=roles),
                     meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


@pytest.mark.parametrize("window", ["absent", "null", "later"])
def test_c1_f1_urgent_due_matches_seats_and_manager_fails_over(window, monkeypatch):
    from engine.seats import queue
    from engine.seats.health import health as seats_health, LATE_AFTER
    due = T0 - LATE_AFTER - 10
    room = _c1_inbox_room(items=[
        {"n": 2, "state": "urgent", "at": due - 100, "held_at": due + 1},
        {"n": 1, "state": "urgent", "at": due}],
        window={"due_at": T0 + 10000} if window == "later" else None)
    if window == "null":
        with room.store.write("seats") as tx:
            tx.execute("INSERT INTO seats_duties(role,duty,due_at) VALUES ('inbox','batch',NULL)")
    expected = seats_health(room.seats, "inbox", now=T0, alive=lambda sid: (True, "fixture holder"))
    statements = []
    room.store.db.set_trace_callback(statements.append)

    def forbidden(*args, **kwargs):
        raise AssertionError("Room must not admit or write the queue schema")

    monkeypatch.setattr(queue, "ensure", forbidden)
    health = room.health()["data"]
    inbox = health["roles"]["inbox"]
    assert health["status"] == "degraded"
    assert inbox["state"] == expected.state == "overdue" and inbox["overdue_kind"] == "duty_late"
    assert inbox["facts"]["due_at"] == expected.facts["due_at"] == due
    assert {k: inbox["facts"][k] for k in ("open", "unhandled", "out")} == {
        k: expected.facts[k] for k in ("open", "unhandled", "out")}
    holds = room.holds("manager", session=C, index_only=True)["data"]
    assert holds["ok"] is True and holds["role"] == "primary" and holds["holder_session"] == C
    resolved = room.resolve("manager", index_only=True)["data"]
    assert resolved["role"] == "primary" and resolved["session"] == C
    assert not any(s.lstrip().upper().startswith(("BEGIN", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE"))
                   for s in statements)


@pytest.mark.parametrize("items,batches", [
    ([], []),
    ([{"n": 1, "state": "new", "at": T0}], []),
    ([{"n": 1, "state": "settled", "at": T0 - 1000}], []),
    ([{"n": 1, "state": "urgent", "at": T0 - 1000}],
     [{"id": "B0001", "state": "sent", "items": [1]}]),
])
def test_c1_f1_stale_window_without_waiting_items_is_not_overdue(items, batches):
    from engine.seats.health import health as seats_health
    room = _c1_inbox_room(items=items, batches=batches, window={"due_at": T0 - 1000})
    expected = seats_health(room.seats, "inbox", now=T0, alive=lambda sid: (True, "fixture holder"))
    result = room.health()["data"]
    assert result["status"] == "ok"
    inbox = result["roles"]["inbox"]
    assert inbox["state"] == expected.state == "covering"
    assert inbox["facts"]["due_at"] is expected.facts["due_at"] is None


def test_c1_f1_nudge_null_time_and_number_order_match_queue():
    room = _c1_inbox_room(nudge=True, items=[
        {"n": 9, "state": "new", "at": T0 - 1000},
        {"n": 1, "state": "new", "at": None},
        {"n": 2, "state": "new", "at": T0 - 200}])
    assert room.health()["data"]["roles"]["inbox"]["reason"] == "item 2 waits for its disposition"


def test_c1_f3_closed_and_ended_lists_match_live_a1_projection_before_and_after_restart():
    cards = [
        make_card1(C, phase="attention", owner_gone=True, generation=0,
                   faults=[{"code": "launch_failed"}]),
        make_card1("agy-4540416c-0b0b-4b0b-8b0b-000000000002", owner_gone=True, native_id=None),
        make_card1(N, owner_gone=True, native_id="native-ok"),
    ]
    store = make_meta_store(sessions=cards)
    # Simulate a pre-restart index, before the keeper's A1 Fix 1 backfill.
    with store.write("meta") as tx:
        index.put_sessions(tx, [{**index.session(store, card["id"]), "state": "closed",
                                 "end_reason": None} for card in cards])
    room = room_over(store)
    for restarted in (False, True):
        closed = room.sessions(state="closed")["items"]
        ended = room.sessions(state="ended")["items"]
        assert [r["id"] for r in closed] == [N]
        assert {r["id"] for r in ended} == {C, "agy-4540416c-0b0b-4b0b-8b0b-000000000002"}
        for state, items in (("closed", closed), ("ended", ended)):
            assert all(r["state"] == state and r == room.session(r["id"], index_only=True)["data"] for r in items)
        if not restarted:
            room.meta._lifecycle_fix1_reclassify(T0)


def test_c1_f3_cardless_fresh_socket_gone_and_archived_rows_are_ended_not_unknown():
    store = make_meta_store(sessions=[{"id": C}, make_card1(N)])
    with store.write("meta") as tx:
        index.put_sessions(tx, [
            {**index.session(store, C), "state": "ended", "end_reason": "fresh_socket_gone", "facts": {}},
            {**index.session(store, N), "state": "closed", "archived": 1},
        ])
    room = room_over(store)
    ended = room.sessions(state="ended")["items"]
    assert {r["id"] for r in ended} == {C, N}
    assert all(r["state"] == "ended" and r == room.session(r["id"], index_only=True)["data"] for r in ended)
    assert room.sessions(state="unknown")["items"] == []


@pytest.mark.parametrize("state", ["closed", "ended"])
def test_c1_f3_projection_filtered_keyset_pages_are_exact(state, monkeypatch):
    rows = []
    for n in range(75):
        sid = f"agy-70707070-7070-4070-8070-{n:012d}"
        card = make_card1(sid, owner_gone=True, native_id=None if n % 3 else "native-ok")
        rows.append({"id": sid, "recency": T0 + n // 4, "facts": {"card1": card}})
    store = make_meta_store(sessions=rows)
    with store.write("meta") as tx:
        index.put_sessions(tx, [{**index.session(store, r["id"]), "state": "closed"} for r in rows])
    room = room_over(store)
    scan, states = index.sessions, []

    def sessions(store, **kwargs):
        if "ids" not in kwargs:
            states.append(kwargs.get("state"))
        return scan(store, **kwargs)

    monkeypatch.setattr(index, "sessions", sessions)
    expected = [r["id"] for n, r in reversed(list(enumerate(rows))) if
                (n % 3 == 0 if state == "closed" else n % 3 != 0)]
    found, cursor = [], None
    while True:
        page = room.sessions(state=state, limit=7, cursor=cursor)
        assert all(r["state"] == state for r in page["items"])
        found.extend(r["id"] for r in page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert len(page["items"]) == 7 and page["next_cursor"] != cursor
        cursor = page["next_cursor"]
    assert found == expected and len(found) == len(set(found))
    assert states and all(s == (("closed", "ended") if state == "ended" else "closed") for s in states)


# ------------------------------------------------------------------ W4-D P3: read-only bookkeeping projections & CLI surface


def _bookkeeping_world(*, migrated=True, history="[ap:HIST01]"):
    """A meta store admitted for ``prog.bookkeeping``, one program state row and one open Conductor tenure."""
    from engine.prog.bookkeeping import Bookkeeping

    store = make_meta_store(
        sessions=[make_card1(N, phase="done", program=P, role="conductor", lifetime_class="conductor")],
        programs=[{"handle": P, "name": "Bookkeeping", "kind": "full"}],
    )
    Bookkeeping.ensure(store)
    if migrated:
        Bookkeeping(store).mark_migrated(at=T0)
    with store.write("prog") as tx:
        tx.execute(
            "INSERT INTO prog_conductor_state(program, state_handle, history_dock_ap, next_step, version, updated_at,"
            " handoff_active, handoff_successor_n) VALUES (?,?,?,?,?,?,?,?)",
            (P, "[ap:STATE01]", history, "Collect the worker.", 1, T0, 0, None),
        )
    with store.write("seats") as tx:
        tx.execute(
            "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, state, started_at,"
            " source, version, briefs_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"program:{P}", "conductor", 3, "", "Conductor -003", N, "antigravity", "open", T0, "launch", 1, "[]"),
        )
    return store


def _bind_successor(store, number, session):
    """Bind one more Conductor tenure and index its live session, as oc_launch would."""
    with store.write("seats") as tx:
        tx.execute("UPDATE seats_tenures SET state='ended' WHERE scope=? AND role='conductor' AND state='open'",
                   (f"program:{P}",))
        tx.execute(
            "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, state, started_at,"
            " source, version, briefs_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"program:{P}", "conductor", number, "", f"Conductor -{number:03d}", session, "claude", "open", T0,
             "launch", 1, "[]"),
        )
    with store.write("meta") as tx:
        card = make_card1(session, phase="running", program=P, role="conductor", lifetime_class="conductor")
        index.put_sessions(tx, [{"id": session, "backend": "claude", "program": P, "role": "conductor",
                                 "state": "open", "created": T0, "recency": T0, "facts": {"card1": card}}])


def test_room_bookkeeping_history_dock_and_baton_fail_closed_before_migration(tmp_path):
    """Plain program reads stay clean pre-cutover; baton and journals fail closed at 75 without one write."""
    from engine.room import Room
    from oc_room import exit_code

    store = _bookkeeping_world(migrated=False)
    path = store.backup(tmp_path / "room_bookkeeping.db")
    statements = []
    with Store.reader(path) as reader:
        reader.db.set_trace_callback(statements.append)
        room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: T0), clock=lambda: T0)
        plain = room.program(P, index_only=True)
        assert plain["ok"] and plain["data"]["conductor_history_dock"] is None
        refused = room.program(P, baton=True, index_only=True)
        assert not refused["ok"] and refused["error"]["code"] == "prog_migration_pending"
        assert refused["coverage"]["prog"] == "migration_pending" and exit_code(refused) == 75
        journals = room.bookkeeping_journals(P)
        assert not journals["ok"] and journals["error"]["code"] == "prog_migration_pending"
        assert exit_code(journals) == 75
    assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "BEGIN"))
                   for s in statements)


def test_room_bookkeeping_baton_projects_history_dock_and_handoff_stuck():
    """Post-cutover the baton projects the pinned history Dock and a stuck baton until the live successor binds."""
    store = _bookkeeping_world()
    with store.write("prog") as tx:
        tx.execute("UPDATE prog_conductor_state SET handoff_active=1, handoff_successor_n=4 WHERE program=?", (P,))
    room = room_over(store)
    assert room.program(P, index_only=True)["data"]["conductor_history_dock"] == "[ap:HIST01]"
    answer = room.program(P, baton=True, index_only=True)
    baton = answer["data"]["baton"]
    assert answer["ok"] and baton["handoff_successor_n"] == 4
    assert baton["handoff_stuck"] is True    # the open tenure is -003, not the named successor -004
    assert set(baton["items"]) == {"in_flight", "wait", "scope_entry", "unreviewed_arrival"}
    _bind_successor(store, 4, "cc-00000000-0000-4000-8000-000000000004")
    assert room.program(P, baton=True, index_only=True)["data"]["baton"]["handoff_stuck"] is False


def test_room_bookkeeping_journals_keyset_pagination():
    """The journals page is the nine-key envelope, 20 by default, newest first, with an opaque keyset cursor."""
    import hashlib
    from engine.prog.bookkeeping import Bookkeeping

    store = _bookkeeping_world()
    bookkeeping = Bookkeeping(store, clock=lambda: T0)
    for n in range(23):
        digest = hashlib.sha256(f"page {n}".encode()).hexdigest()
        bookkeeping.record_journal(
            journal_key=f"PROG:{digest}", program=P, operation_id=f"page {n}", kind="step",
            instruction_ref=None, input_sha256=digest, input_bytes=10, outcome="failed",
            journal_path=f"/fixture/{digest}/journal.json", summary={"operation": n},
            started_at=T0, finished_at=T0, now=T0,
        )
    room = room_over(store)
    first = room.bookkeeping_journals(P, outcome="failed", limit=20)
    assert set(first) == {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}
    assert first["ok"] and len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
    second = room.bookkeeping_journals(P, outcome="failed", limit=20, cursor=first["next_cursor"])
    keys = [row["journal_key"] for row in first["items"] + second["items"]]
    assert len(keys) == len(set(keys)) == 23 and not second["has_more"] and second["next_cursor"] is None
    assert keys == sorted(keys, reverse=True)
