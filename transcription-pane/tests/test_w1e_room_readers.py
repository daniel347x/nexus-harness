"""W1-E acceptance T, P2/P3: Room owns membership; native adapters enrich display.

Contract: Q9GZBU Dispositions 2, 4, 5, 7, and 8; MasterSpec T938KJ section 6 W1-E.
Local transcript controls stay in their existing tests rather than being copied here.
"""
import scratch_settings  # noqa: F401

import ast
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from test_w1e_guard7_and_cards import (
    BASE, PROGRAM, ROOT, SOCKET, T0, execution, room_app,
)
from engine.meta import Meta, index, rules
from engine.room import Room
from fixtures.w1_fixtures import make_meta_store
import pane_room
import session_card
from claude_reader import ClaudeReader
from claude_glance import ClaudeGlance
from opencode_programs import GLANCE_MESSAGES, OpenCodePrograms, glance_messages
from test_claude_list import full
from test_universe_inventory import FakeOpenCode, session as native_session
from test_view_writer import (
    Client, NODES, SID as WRITER_SID, chain, message, seat, tool,
)
from view_writer import WriterSources, resolve_writer, writing_call


def claude_record(sid, *, program=PROGRAM, parent=None, role="worker", age=60, title=None):
    """Reuse the existing native card fixture with a caller-chosen canonical execution ID."""
    from test_card_map import claude_record as original

    row = original(1, manager=role == "Manager", label=title or sid)
    row.update(
        execution_id=sid, native_uuid=sid[3:], role=role, program=program, parent=parent,
        first_launched_at=T0 - age, last_activity_at=T0 - age,
    )
    row["labels"].update(program=program, parent_seat=parent, kind="manager" if role == "Manager" else role)
    return row


def neon_record(sid, *, program=PROGRAM, parent=None, role="worker", age=60, title=None):
    from test_card_map import neon_record as original

    row = original(1, label=title or sid)
    row.update(
        execution_id=sid, host_uuid=sid[4:], role=role, program=program, parent=parent,
        first_launched_at=T0 - age, last_activity_at=T0 - age,
        agent="manager-neon-xhigh" if role == "Manager" else "quick-worker",
    )
    row["labels"].update(program=program, parent_seat=parent, kind="manager" if role == "Manager" else role)
    return row


def used(rig, name, explanation):
    assert rig.calls[name], explanation
    return rig.calls[name]


def evidence_rows(rig):
    return {row["key"]: row for side in rig.evidence.snapshot() for row in side if "key" in row}


def copy_messages(count=3):
    """Native conversation-copy messages, consumed by the original Room.turns implementation."""
    return [
        {
            "id": f"msg_copy_{n}", "type": "assistant",
            "time": {"created": (T0 + n) * 1000},
            "content": [{"type": "text", "text": f"Fixture answer {n}"}],
        }
        for n in range(count)
    ]


def install_copy(monkeypatch, messages=None, *, unavailable=False):
    """Only the outer copy reader is inert; the real Room selection and envelope still run."""
    import oc_claude_view

    messages = deepcopy(copy_messages() if messages is None else messages)
    calls = []

    def conversation(sid, **kwargs):
        calls.append((sid, dict(kwargs)))
        if unavailable:
            raise oc_claude_view.CopyUnavailable("Fixture conversation copy is unavailable")
        return {
            "sid": sid, "copy": "History", "label": "Fixture recorded copy", "notes": [],
            "messages": deepcopy(messages), "row": {},
        }

    monkeypatch.setattr(oc_claude_view, "conversation", conversation)
    return calls


def test_L01_room_inventory_discovers_non_manager_neon_roles_across_every_page(room_app, monkeypatch):
    # The drain's page size is one large page (pane_room.DRAIN_PAGE); pin it small here so this test still exercises
    # discovery ACROSS pages, with the same assertions.
    monkeypatch.setattr(pane_room, "DRAIN_PAGE", 20)
    rig = room_app
    rig.program()
    cc = execution("claude", 10)
    rig.session(cc)
    native_neon, wanted = [], set()
    for n in range(26):
        sid = execution("antigravity", 100 + n)
        role = ("conductor", "worker", "helper", "standing.watch")[n % 4]
        rig.session(sid, kind="standing" if role == "standing.watch" else role, role=role)
        native_neon.append(neon_record(sid, role=role))
        wanted.add(sid)
    manager = execution("antigravity", 200)
    rig.session(manager, program=None, kind="manager", role="Manager")
    native_neon.append(neon_record(manager, program=None, role="Manager"))
    facade, _ = rig.facade([claude_record(cc)], native_neon)
    rig.clear_calls()
    facade.claude_list.follow()
    rows, answer = full(facade)
    calls = used(rig, "sessions", "L01: ClaudeList still bypasses Room.sessions and selects only Neon Managers")
    neon_pages = [result for _, kw, result in calls if kw.get("backend") == "antigravity"]
    assert neon_pages and any(page["has_more"] for page in neon_pages)
    assert wanted <= {row["executionId"] for row in rows}
    assert cc in {row["executionId"] for row in rows}
    assert answer["schemaVersion"] == 1
    assert all(row.get("backend") == "antigravity" for row in rows if row["executionId"] in wanted)
    managers, _ = full(facade, role="Manager")
    assert {row["executionId"] for row in managers} == {manager}


def test_L02_room_membership_overrides_native_placement_and_closes_old_parent_units(room_app):
    rig = room_app
    rig.program()
    parent, child = execution("claude", 20), execution("antigravity", 21)
    rig.session(parent, kind="conductor", role="conductor", created=T0 - 200 * 86400)
    rig.session(child, parent=parent, kind="helper", role="helper", created=T0 - 86400)
    facade, _ = rig.facade(
        [claude_record(parent, program="[ap:WRONG1]", role="conductor", age=200 * 86400)],
        [neon_record(child, program="[ap:WRONG1]", parent=None, role="helper", age=86400)],
    )
    rig.clear_calls()
    facade.claude_list.follow()
    rows, _ = full(facade)
    used(rig, "sessions", "L02: membership still comes from native inventory rather than Room")
    assert {parent, child} <= {row["executionId"] for row in rows}
    evidence = evidence_rows(rig)
    assert evidence["claude:" + parent]["program"] == "PROG01"
    assert evidence["antigravity:" + child]["program"] == "PROG01"
    assert evidence["antigravity:" + child]["parent_key"] == "claude:" + parent


def test_L03_real_room_changes_pages_publish_current_additions_moves_and_removals(room_app):
    rig = room_app
    rig.program()
    rig.program("OTHER1")
    keep, remove, added = execution("claude", 30), execution("claude", 31), execution("antigravity", 32)
    rig.session(keep)
    rig.session(remove)
    rig.event(keep)
    facade, _ = rig.facade([claude_record(keep), claude_record(remove)])
    facade.claude_list.follow()
    _, first = full(facade)
    rig.session(keep, program="[ap:OTHER1]", phase="waiting")
    rig.remove_session(remove)
    rig.session(added, parent=keep, program="[ap:OTHER1]")
    for n in range(105):
        rig.event(keep if n % 2 else added, kind="leg.changed", program="[ap:OTHER1]")
    rig.event(remove, kind="seat.ended")
    rig.clear_calls()
    facade.claude_list.follow()
    delta = facade.sessions(storeRef=facade.store_ref, since=first["version"])
    calls = used(rig, "changes", "L03: follow still drains host feeds rather than real Room.changes")
    assert any(answer["has_more"] for _, _, answer in calls)
    assert delta["schemaVersion"] == 1 and delta["delta"] is True
    assert added in {row["executionId"] for row in delta["sessions"]}
    assert remove in delta["removed"]
    assert evidence_rows(rig)["claude:" + keep]["program"] == "OTHER1"
    assert evidence_rows(rig)["antigravity:" + added]["parent_key"] == "claude:" + keep


@pytest.mark.parametrize("reset", ["retention", "backward_head", "replacement"])
def test_L04_room_reset_or_store_replacement_performs_a_clean_inventory_refill(room_app, reset):
    rig = room_app
    rig.program()
    old, new = execution("claude", 40), execution("claude", 41)
    rig.session(old)
    for _ in range(4):
        head = rig.event(old)
    facade, _ = rig.facade([claude_record(old)])
    facade.claude_list.follow()
    before, first = full(facade)
    assert old in {row["executionId"] for row in before}
    if reset == "replacement":
        previous_inode = rig.path.stat().st_ino
        rig.replace_store(new)
        assert rig.path.stat().st_ino != previous_inode
    else:
        rig.remove_session(old)
        rig.session(new)
        if reset == "retention":
            for _ in range(12):
                rig.event(new)
            with rig.writer.write("engine") as tx:
                tx.execute("DELETE FROM engine_events WHERE id<=?", (head + 2,))
            assert rig.room().changes(since=head)["data"]["reset"] is True
        else:
            with rig.writer.write("engine") as tx:
                tx.execute("DELETE FROM engine_events")
                tx.execute(
                    "INSERT INTO engine_events(id,at,kind,module,session,program,body) VALUES (1,?,?,?,?,?,?)",
                    (T0, "seat.started", "meta", new, PROGRAM, "{}"),
                )
            probe = rig.room().changes(since=head)
            assert probe["data"]["head"] < head and probe["data"]["reset"] is False
    rig.clear_calls()
    facade.claude_list.follow()
    after = facade.sessions(storeRef=facade.store_ref, since=first["version"])
    assert rig.calls["sessions"], "L04: the Room reset did not trigger a real inventory refill"
    assert after["delta"] is False
    assert new in {row["executionId"] for row in after["sessions"]}
    assert old not in {row["executionId"] for row in after["sessions"]}


def test_L05_exact_lookup_uses_room_session_for_a_host_absent_neon_worker(room_app):
    rig = room_app
    rig.program()
    sid = execution("antigravity", 50)
    rig.session(sid, kind="worker", role="worker", socket=SOCKET)
    rig.leg(dispatched=T0 - 100)
    facade, _ = rig.facade()
    rig.clear_calls()
    row = facade.claude_list.lookup(sid)
    calls = used(rig, "session", "L05: exact lookup still uses only seat_turn.card and never Room.session")
    assert any(args == (sid,) for args, _, _ in calls)
    assert row is not None and row["executionId"] == sid and row["backend"] == "antigravity"
    assert row["role"] == "worker"


@pytest.mark.parametrize("fault", ["missing_card", "unknown_card", "silent_backend"])
def test_L06_unknown_room_lifecycle_stays_visible_but_never_becomes_live_or_idle(room_app, fault):
    rig = room_app
    rig.program()
    sid = execution("claude", 60)
    rig.session(sid, card=fault != "missing_card", phase="unknown" if fault == "unknown_card" else "running")
    if fault == "silent_backend":
        with rig.writer.write("meta") as tx:
            index.set_silent(tx, "claude", "Fixture source is silent", now=T0)
    assert rig.room().session(sid, index_only=True)["data"]["state"] == "unknown"
    facade, _ = rig.facade([claude_record(sid)])
    facade.claude_list.watch_card(sid)
    rig.clear_calls()
    facade.claude_list.follow()
    rows, _ = full(facade)
    assert sid in {row["executionId"] for row in rows}, "L06: unknown liveness must not hide a readable inventory row"
    evidence = evidence_rows(rig)["claude:" + sid]
    assert (
        evidence["live"] is None
        and evidence["phase"] == "unknown"
        and evidence["turn_live"] is None
        and evidence["process_kept"] is None
    ), "L06: native enrichment overrode Room's unknown lifecycle"
    card, _ = facade.claude_list.card_for(sid)
    assert isinstance(card, dict) and session_card.phase(card) == "unknown"


@pytest.fixture
def memory_room_app(room_app, monkeypatch):
    """Keep the actual Store, Meta, Room and follower, with every Room read in memory."""
    rig = room_app
    rig.writer.close()
    rig.writer = make_meta_store(now=T0)
    records = SimpleNamespace(socket=lambda handle: None, program=lambda handle: None, seal=lambda handle: None)
    room = Room.over(rig.writer, meta=Meta(rig.writer, feeds={"records": records}, clock=lambda: rig.now),
                     clock=lambda: rig.now)
    monkeypatch.setattr(pane_room, "open_room", lambda *a, **kw: room)
    monkeypatch.setattr(pane_room, "close_room", lambda opened: None)
    monkeypatch.setattr(pane_room, "store_identity", lambda *a, **kw: ("w1e-memory", 0, 1))
    monkeypatch.setattr(rig, "room", lambda: room)
    return rig


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_L07_follow_invalidates_every_held_backend_row_without_session_events_and_recovers(memory_room_app, backend):
    import server

    rig = memory_room_app
    rig.program()
    other_backend = "antigravity" if backend == "claude" else "claude"
    ids = [execution(backend, 300), execution(backend, 301)]
    other = execution(other_backend, 302)
    phases = dict(zip(ids, ("done", "running")))
    for sid, phase in {**phases, other: "running"}.items():
        rig.session(sid, phase=phase, kind="manager" if phase == "done" else "worker",
                    role="Manager" if phase == "done" else "worker")
    natives = {sid: (claude_record(sid, role="Manager" if sid == ids[0] else "worker")
                    if sid.startswith("cc-") else neon_record(sid, role="Manager" if sid == ids[0] else "worker"))
               for sid in (*ids, other)}
    for sid, native in natives.items():
        if sid != ids[0]:
            native.update(primary_turn_open=True, native_session_state="running",
                          own_turn="running", active_response=True, fully_idle=False, busy=True, phase="running")
    facade, host = rig.facade([row for sid, row in natives.items() if sid.startswith("cc-")],
                              [row for sid, row in natives.items() if sid.startswith("agy-")])
    follower = facade.claude_list
    for sid in ids:
        follower.watch_card(sid)
    follower.follow()
    _, initial = full(facade)
    assert all(follower.snapshot.records.get(sid)["_room_state"] == "open" for sid in ids)
    assert {sid: follower.snapshot.records.get(sid)["phase"] for sid in ids} == phases
    initial_cards = {sid: follower.card_for(sid)[0] for sid in ids}
    initial_revs = {sid: follower.snapshot.card_revs.get(sid) for sid in ids}
    initial_states = {sid: server._project_card_state(
        facade, sid, initial_cards[sid], base=follower.snapshot.records.get(sid)) for sid in ids}
    assert {sid: state["phase"] for sid, state in initial_states.items()} == phases
    assert initial_states[ids[0]]["maySend"] is True and initial_states[ids[0]]["sendCode"] is None
    host_versions = (host.version, host.agy_version)
    cursor = follower.room_cursor
    with rig.writer.write("meta") as tx:
        index.set_silent(tx, backend, "Fixture source is silent without a session event", now=rig.now)
    assert rig.room().changes(since=cursor)["items"] == []
    assert all(rig.room().session(sid, index_only=True)["data"]["state"] == "unknown" for sid in ids)
    for _ in range(2):
        rig.clear_calls()
        follower.follow()
        assert follower.last_error is None and follower.room_cursor == cursor
        assert rig.calls["changes"] and all(not answer["items"] for _, _, answer in rig.calls["changes"])
        assert all(kw["limit"] == 1 for _, kw, _ in rig.calls["sessions"]), "L07: a warm lap did a full refill"
        for sid in ids:
            held = follower.snapshot.records.get(sid)
            assert held["_room_state"] == "unknown" and held["phase"] == "unknown"
            assert held["own_turn"] == "unknown" and held["busy"] is False
            card, base = follower.card_for(sid)
            assert session_card.phase(card) == "unknown" and "room_unknown" in card["unknown"]
            state = server._project_card_state(facade, sid, card, base=base)
            assert state["phase"] == "unknown" and state["maySend"] is False and state["sendCode"] == "not_ready"
            assert follower.snapshot.card_revs.get(sid) > initial_revs[sid]
        assert follower.snapshot.records.get(other)["phase"] == "running"
    delta = facade.sessions(storeRef=facade.store_ref, since=initial["version"])
    assert set(ids) <= {row["executionId"] for row in delta["sessions"]}
    silent_revs = {sid: follower.snapshot.card_revs.get(sid) for sid in ids}
    silent_rev = follower.snapshot.card_rev
    with rig.writer.write("meta") as tx:
        index.set_cursor(tx, backend, "0", now=rig.now)
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None
    assert all(not answer["items"] for _, _, answer in rig.calls["changes"])
    assert all(kw["limit"] == 1 for _, kw, _ in rig.calls["sessions"])
    assert {sid: follower.snapshot.records.get(sid)["phase"] for sid in ids} == phases
    assert all(follower.snapshot.records.get(sid)["_room_state"] == "open" for sid in ids)
    assert (host.version, host.agy_version) == host_versions
    for sid in ids:
        card, base = follower.card_for(sid)
        assert "room_unknown" not in (card.get("unknown") or ())
        assert card["version"] == initial_cards[sid]["version"]
        assert session_card.phase(card) == phases[sid]
        state = server._project_card_state(facade, sid, card, base=base)
        assert state["phase"] == phases[sid]
        assert state["maySend"] == initial_states[sid]["maySend"]
        assert state["sendCode"] == initial_states[sid]["sendCode"]
        assert state["capabilities"] == initial_states[sid]["capabilities"]
        assert server._card_flags_for_row(follower.snapshot, sid)["cardPhase"] == phases[sid]
        assert follower.snapshot.card_revs.get(sid) > silent_revs[sid]
    assert follower.snapshot.card_rev > silent_rev


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_L08_follow_overwrites_held_lifecycle_on_open_and_starting_without_refill(memory_room_app, monkeypatch, backend):
    rig = memory_room_app
    rig.program()
    sid = execution(backend, 310)
    rig.session(sid, phase="done")
    native = claude_record(sid) if backend == "claude" else neon_record(sid)
    facade, _ = rig.facade([native] if backend == "claude" else [],
                           [native] if backend == "antigravity" else [])
    follower = facade.claude_list
    follower.follow()
    assert follower.snapshot.records.get(sid)["phase"] == "done"
    monkeypatch.setattr(follower, "_fill", lambda *a, **kw: pytest.fail("L08: a warm phase refresh did a full refill"))
    for phase in ("running", "done", "starting", "running", "done"):
        rig.now += 1
        rig.session(sid, phase=phase)
        rig.event(sid)
        rig.clear_calls()
        follower.follow()
        assert follower.last_error is None
        assert rig.calls["session"] and any(kw["limit"] == 1 for _, kw, _ in rig.calls["sessions"])
        assert any(args == (sid,) and kw.get("index_only") is True for args, kw, _ in rig.calls["session"])
        held = follower.snapshot.records.get(sid)
        assert held["phase"] == phase and held["_room_state"] == ("starting" if phase == "starting" else "open")
        assert held["busy"] is (phase in ("starting", "running"))
        assert held["active_response"] is (phase == "running")
        assert held["own_turn"] == ("unknown" if phase == "starting" else "running" if phase == "running" else "idle")
        assert held["ready"] is (phase != "starting") and held["initialized"] is (phase != "starting")
        assert held["state"] == ("starting" if phase == "starting" else "ready")
        if backend == "claude" and phase != "starting":
            assert held["primary_turn_open"] is (phase == "running")
            assert held["native_session_state"] == ("busy" if phase == "running" else "idle")
        assert follower.snapshot.rows.get(sid)["liveState"]["phase"] == phase


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
@pytest.mark.parametrize("stamp", ["RECON_FALLBACK", "IMPL.code", "MGR_TOOL.desk_report", "CONDUCTOR"])
def test_L09_stamp_codebook_never_clobbers_a_freestanding_native_worker_role(room_app, backend, stamp):
    rig = room_app
    sid = execution(backend, 320)
    # Real Neon Conductors may also carry host role worker. This regression repair preserves
    # the host fact; Conductor-slot domain ownership remains outside W1-E.
    rig.session(sid, program=None, kind=None, role=stamp)
    native = claude_record(sid, program=None) if backend == "claude" else neon_record(sid, program=None)
    native["labels"]["quick"] = True
    facade, _ = rig.facade([native] if backend == "claude" else [],
                           [native] if backend == "antigravity" else [])
    facade.claude_list.follow()
    rows, _ = full(facade)
    held = facade.claude_list.snapshot.records.get(sid)
    assert held["role"] == "worker"
    assert facade._display_role(held) == "quick-worker"
    assert facade._lineage(held) == {"kind": "worker", "quick": True, "title": sid}
    visible = next(row for row in rows if row["executionId"] == sid)
    assert visible["role"] == "worker" and visible["displayRole"] == "quick-worker"
    assert visible["lineage"]["quick"] is True
    rig.event(sid)
    facade.claude_list.follow()
    assert facade.claude_list.snapshot.records.get(sid)["role"] == "worker"


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
@pytest.mark.parametrize("stamp,kind,expected", [
    ("RECON_FALLBACK", "seat", "worker"),
    ("IMPL.code", "seat", "worker"),
    ("MGR_TOOL.desk_report", "desk_report", "worker"),
    ("CONDUCTOR", "conductor", "conductor"),
])
def test_L10_room_only_codebook_rows_map_to_host_display_vocabulary(room_app, backend, stamp, kind, expected):
    rig = room_app
    rig.program()
    sid = execution(backend, 330)
    rig.session(sid, role=stamp, kind=kind)
    facade, _ = rig.facade()
    facade.claude_list.follow()
    held = facade.claude_list.snapshot.records.get(sid)
    assert held["role"] == expected and facade._display_role(held) == expected
    rows, _ = full(facade)
    visible = next(row for row in rows if row["executionId"] == sid)
    assert visible["role"] == expected and visible["displayRole"] != "unknown"


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
@pytest.mark.parametrize("fault", ["missing_backend", "unavailable_answer", "exception"])
def test_L11_unknown_backend_coverage_publishes_unknown_without_failing_a_clean_drain(memory_room_app, monkeypatch, backend, fault):
    import server

    rig = memory_room_app
    rig.program()
    sid = execution(backend, 340)
    rig.session(sid, phase="done", kind="manager", role="Manager")
    native = claude_record(sid, role="Manager") if backend == "claude" else neon_record(sid, role="Manager")
    facade, host = rig.facade([native] if backend == "claude" else [],
                              [native] if backend == "antigravity" else [])
    follower = facade.claude_list
    follower.watch_card(sid)
    follower.follow()
    assert follower.snapshot.records.get(sid)["_room_state"] == "open"
    initial_card, base = follower.card_for(sid)
    initial_state = server._project_card_state(facade, sid, initial_card, base=base)
    initial_rev = follower.snapshot.card_revs.get(sid)
    assert initial_state["phase"] == "done" and initial_state["maySend"] is True
    assert initial_state["sendCode"] is None
    host_versions = (host.version, host.agy_version)
    real_sessions = Room.sessions

    def unknown_coverage(room, **kwargs):
        if kwargs.get("limit") == 1:
            if fault == "exception":
                raise OSError("Fixture backend coverage is unreadable")
            if fault == "unavailable_answer":
                return {"ok": False, "items": None, "coverage": {"store": "silent"}}
            answer = real_sessions(room, **kwargs)
            return {**answer, "coverage": {k: v for k, v in answer["coverage"].items() if k != backend}}
        return real_sessions(room, **kwargs)

    monkeypatch.setattr(Room, "sessions", unknown_coverage)
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None
    assert rig.calls["changes"] and all(not answer["items"] for _, _, answer in rig.calls["changes"])
    held = follower.snapshot.records.get(sid)
    assert held["_room_state"] == "unknown" and held["phase"] == "unknown"
    assert follower.snapshot.rows.get(sid)["liveState"]["phase"] == "unknown"
    card, base = follower.card_for(sid)
    assert "room_unknown" in card["unknown"]
    state = server._project_card_state(facade, sid, card, base=base)
    assert state["phase"] == "unknown" and state["maySend"] is False and state["sendCode"] == "not_ready"
    silent_rev = follower.snapshot.card_revs.get(sid)
    assert silent_rev > initial_rev
    monkeypatch.setattr(Room, "sessions", real_sessions)
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None
    assert follower.snapshot.records.get(sid)["_room_state"] == "open"
    assert follower.snapshot.records.get(sid)["phase"] == "done"
    assert rig.calls["changes"] and all(not answer["items"] for _, _, answer in rig.calls["changes"])
    assert (host.version, host.agy_version) == host_versions
    card, base = follower.card_for(sid)
    assert "room_unknown" not in (card.get("unknown") or ())
    assert card["version"] == initial_card["version"]
    state = server._project_card_state(facade, sid, card, base=base)
    assert state["phase"] == "done" and state["maySend"] is True and state["sendCode"] is None
    assert state["capabilities"] == initial_state["capabilities"]
    assert server._card_flags_for_row(follower.snapshot, sid)["cardPhase"] == "done"
    assert follower.snapshot.card_revs.get(sid) > silent_rev


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
@pytest.mark.parametrize("room_state", ["starting", "open", "closed", "ended"])
@pytest.mark.parametrize("obsolete_lookup", [False, True])
def test_L12_recovered_lookup_precedence_cannot_keep_or_restore_room_unknown(
        memory_room_app, backend, room_state, obsolete_lookup):
    from claude_live import _LookupRow, _row_newer

    rig = memory_room_app
    rig.program()
    sid = execution(backend, 350)
    rig.session(sid, phase="done")
    native = claude_record(sid) if backend == "claude" else neon_record(sid)
    facade, _ = rig.facade([native] if backend == "claude" else [],
                           [native] if backend == "antigravity" else [])
    follower = facade.claude_list
    follower.watch_card(sid)
    follower.follow()
    live_card = deepcopy(follower.cards[sid])
    item = {**follower._room_items[sid], "state": room_state, "phase": "done"}
    recovered = follower._merge_room_host(item, follower.rows[sid])
    unknown = follower._merge_room_host({**item, "state": "unknown"}, recovered)
    synthetic = follower._room_card(sid, live_card, record=unknown)
    follower._apply_room_place(sid, item)
    follower._hold([recovered], set())
    follower.cards[sid] = live_card if obsolete_lookup else synthetic
    follower._cards_dirty.add(sid)
    follower._build({sid}, follower.snapshot.members, complete=False)
    candidate = deepcopy(synthetic if obsolete_lookup else live_card)
    # Even a queued synthetic lookup at a higher native version must not revive Room unknown.
    if obsolete_lookup:
        candidate["version"] += 1
    entry = _LookupRow(candidate, unknown if obsolete_lookup else recovered,
                       follower.snapshot.rows.get(sid), rig.now, candidate["version"])
    with follower.lookup_lock:
        follower.lookup_rows[sid] = entry
    assert _row_newer(entry, follower.cards[sid], recovered) is (not obsolete_lookup)
    card, _ = follower.card_for(sid)
    assert "room_unknown" not in (card.get("unknown") or ())
    assert session_card.phase(card) == session_card.phase(live_card)
    follower._drain_lookups(set())
    assert "room_unknown" not in (follower.cards[sid].get("unknown") or ())
    assert session_card.phase(follower.snapshot.cards.get(sid)) == session_card.phase(live_card)
    # The storage overlay itself also refuses to reintroduce an obsolete synthetic reading.
    follower._store_card(sid, synthetic, force=True)
    assert "room_unknown" not in (follower.cards[sid].get("unknown") or ())


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_L13_known_lookup_still_obeys_current_room_unknown(memory_room_app, backend):
    from claude_live import _LookupRow
    import server

    rig = memory_room_app
    rig.program()
    sid = execution(backend, 360)
    rig.session(sid, phase="done", kind="manager", role="Manager")
    native = claude_record(sid, role="Manager") if backend == "claude" else neon_record(sid, role="Manager")
    facade, _ = rig.facade([native] if backend == "claude" else [],
                           [native] if backend == "antigravity" else [])
    follower = facade.claude_list
    follower.watch_card(sid)
    follower.follow()
    live_card, recovered = deepcopy(follower.cards[sid]), deepcopy(follower.rows[sid])
    with rig.writer.write("meta") as tx:
        index.set_silent(tx, backend, "Fixture source is silent during lookup intake", now=rig.now)
    follower.follow()
    live_card["version"] += 1
    with follower.lookup_lock:
        follower.lookup_rows[sid] = _LookupRow(
            live_card, recovered, follower.snapshot.rows.get(sid), rig.now, live_card["version"])
    card, base = follower.card_for(sid)
    assert "room_unknown" in card["unknown"]
    assert server._project_card_state(facade, sid, card, base=base)["maySend"] is False
    follower._drain_lookups(set())
    assert "room_unknown" in follower.snapshot.cards.get(sid)["unknown"]
    assert follower.snapshot.records.get(sid)["_room_state"] == "unknown"


@pytest.mark.parametrize("backend,mode", [
    (backend, mode) for backend in ("claude", "antigravity")
    for mode in ("event", "refill", "native_missing", "lookup_in_flight")
] + [("antigravity", "native_disabled")])
def test_L14_recovery_clears_watched_overlay_on_all_existing_intake_paths(
        memory_room_app, monkeypatch, backend, mode):
    from claude_live import _LookupRead
    import server

    rig = memory_room_app
    rig.program()
    sid = execution(backend, 370)
    rig.session(sid, phase="done", kind="manager", role="Manager")
    native = claude_record(sid, role="Manager") if backend == "claude" else neon_record(sid, role="Manager")
    facade, host = rig.facade([native] if backend == "claude" else [],
                              [native] if backend == "antigravity" else [])
    follower = facade.claude_list
    follower.watch_card(sid)
    follower.follow()
    initial_card = deepcopy(follower.cards[sid])
    host_versions = (host.version, host.agy_version)
    with rig.writer.write("meta") as tx:
        index.set_silent(tx, backend, "Fixture source is silent before alternate recovery", now=rig.now)
    follower.follow()
    assert "room_unknown" in follower.snapshot.cards.get(sid)["unknown"]
    silent_rev = follower.snapshot.card_revs.get(sid)
    with rig.writer.write("meta") as tx:
        index.set_cursor(tx, backend, "0", now=rig.now)
    if mode == "event":
        rig.event(sid)
    elif mode == "refill":
        follower.loaded.clear()
    elif mode == "native_missing":
        (host.rows if backend == "claude" else host.agy).clear()
    elif mode == "native_disabled":
        monkeypatch.setattr(follower, "_agy_enabled", lambda: False)
    elif mode == "lookup_in_flight":
        follower.lookup_reads[sid] = _LookupRead()
    host.clear_calls()
    follower.follow()
    follower.lookup_reads.pop(sid, None)
    assert follower.last_error is None
    assert follower.snapshot.records.get(sid)["_room_state"] == "open"
    assert (host.version, host.agy_version) == host_versions
    assert follower.snapshot.card_revs.get(sid) > silent_rev
    card, base = follower.card_for(sid)
    assert "room_unknown" not in (card.get("unknown") or ())
    assert "room_unknown" not in (follower.snapshot.cards.get(sid).get("unknown") or ())
    state = server._project_card_state(facade, sid, card, base=base)
    if mode in ("native_missing", "native_disabled"):
        assert "room_only" in card["unknown"] and card["version"] == 0
    else:
        assert card["version"] == initial_card["version"]
        assert state["phase"] == "done" and state["maySend"] is True and state["sendCode"] is None
        exact_reads = (host.reads("session", id=sid, fields="card") if backend == "claude"
                       else host.reads("antigravity", operation="card"))
        assert exact_reads


def test_O01_opencode_programs_use_room_membership_and_keep_native_browser_ids(room_app):
    rig = room_app
    rig.program()
    parent = execution("antigravity", 70)
    rig.session(parent, kind="conductor", role="conductor")
    rows, wanted = [], set()
    for n in range(26):
        sid = execution("opencode", 70 + n)
        rig.session(sid, parent=parent)
        native = native_session(n, days=1, core="WRONG1")
        native["id"] = sid
        rows.append(native)
        wanted.add(sid)
    work = []
    reader = OpenCodePrograms(
        request=FakeOpenCode(rows), clock=lambda: rig.now, spawn=work.append, universe_state=rig.evidence,
    )
    rig.clear_calls()
    answer = reader.programs(view="all")
    while work:
        work.pop(0)()
    answer = reader.programs(view="all")
    used(rig, "sessions", "O01: OpenCodePrograms still uses native enumeration as its inventory authority")
    assert any(kw.get("sessions") is True for _, kw, _ in rig.calls["program"]), (
        "O01: program membership did not pass through real Room.program(..., sessions=True)"
    )
    assert answer["schemaVersion"] == 1 and answer["backend"] == "opencode" and answer["status"] == "complete"
    assert {row["id"] for row in answer["sessions"]} == wanted
    assert all(row["program"] == "PROG01" and row.get("parent") == parent for row in answer["sessions"])
    assert all(row["id"].startswith("ses_") for row in answer["sessions"])
    evidence = rig.evidence.snapshot()[1]
    session_evidence = [row for row in evidence if not row.get('key', '').startswith('activity:')]
    assert all(row['key'].startswith('opencode:ses_') for row in session_evidence)
    assert len(session_evidence) == len(wanted)
    assert any(row.get('key', '').startswith('activity:opencode:') for row in evidence)
    reader.close()


def test_O02_room_inventory_preserves_week_month_all_and_whole_old_program_units(room_app):
    rig = room_app
    rig.program()
    entries = [
        (execution("opencode", 100), 1, None),
        (execution("opencode", 101), 20, None),
        (execution("opencode", 102), 200, None),
        (execution("opencode", 103), 200, "PROG01"),
        (execution("opencode", 104), 1, "PROG01"),
    ]
    native = []
    for n, (sid, days, core) in enumerate(entries):
        rig.session(sid, program=f"[ap:{core}]" if core else None, created=T0 - days * 86400)
        row = native_session(n, days=days, core=core)
        row["id"] = sid
        native.append(row)
    reader = OpenCodePrograms(
        request=FakeOpenCode(native), clock=lambda: rig.now, spawn=lambda work: work(), universe_state=rig.evidence,
    )
    ids = [entry[0] for entry in entries]
    expected = {
        "week": {ids[0], ids[3], ids[4]},
        "month": {ids[0], ids[1], ids[3], ids[4]},
        "all": set(ids),
    }
    for view, wanted in expected.items():
        answer = reader.programs(view=view)
        assert {row["id"] for row in answer["sessions"]} == wanted
        assert answer["windowDays"] == (
            rig.settings.view_window_days if view == "week" else
            rig.settings.view_wide_window_days if view == "month" else None
        )
    reader.close()


def writer_index(messages, *, created=10):
    """Reuse the actual existing native conversation projection for optional writer enrichment."""
    from opencode_conversation import Message, build_rows

    wrapped = [Message(row, json.dumps(row)) for row in messages]
    return SimpleNamespace(
        session={"time": {"created": created * 1000}},
        messages=wrapped, rows=build_rows(WRITER_SID, wrapped), epoch="w1e-fixture",
    )


@pytest.mark.parametrize("ownership", ["socket", "program", "manager"])
@pytest.mark.parametrize("lifecycle", ["known", "unknown"])
def test_W01_real_room_owns_writer_candidates_without_changing_structural_precedence(room_app, monkeypatch, ownership, lifecycle):
    rig = room_app
    import oc_client
    import oc_seat

    monkeypatch.setattr(oc_client, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_seat, "socket_rows", lambda *a, **kw: [])
    sid = WRITER_SID
    phase = "unknown" if lifecycle == "unknown" else "done"
    rig.program()
    if ownership == "socket":
        rig.session(sid, socket="[ap:G47T06]", created=10, phase=phase)
        rig.leg("[ap:G47T06]", dispatched=5)
        client, handle = Client(), "[ap:3OXL1Q]"
        method = "socket"
    elif ownership == "program":
        rig.session(sid, kind="conductor", role="conductor", created=10, phase=phase)
        from engine.seats import tenures as seated
        from fixtures.w1_fixtures import put_tenures
        seated.ensure(rig.writer)
        with rig.writer.write("seats") as tx:
            put_tenures(tx, PROGRAM, [{"number": 1, "session": sid, "state": "running", "started_at": 10}], now=10)
        client = Client(chain("Root", "[ap:PROG01] Program #prog-root", "[ap:LEAF01] Report"), created=15)
        handle, method = "[ap:LEAF01]", "tenures"
    else:
        sid = execution("claude", 120)
        rig.session(sid, program=None, kind="manager", role="Manager", title="Manager-Session-254", created=10, phase=phase)
        facade, _ = rig.facade([claude_record(sid, program=None, role="Manager", title="Manager-Session-254")])
        client = Client(chain("Root", "Manager-Session-254 #wfy-ns--local ⚓", "[ap:LEAF01] Note"))
        handle, method = "[ap:LEAF01]", "sessions"
    sources = WriterSources(facade if ownership == "manager" else None)
    # Ownership and resolution stay real; the already-tested native viewer descriptor is an outer boundary here.
    monkeypatch.setattr(sources, "writing", lambda candidate, node: [])
    monkeypatch.setattr(
        sources, "turn",
        lambda candidate, write: (
            {"session": {"descriptor": {"identity": candidate["id"]}}, "seq": 0, "readOnly": True},
            "empty-or-indexing",
        ),
    )
    rig.clear_calls()
    answer = resolve_writer(handle, client, sources)
    if ownership == "program":
        assert rig.calls["tenures"] or any(
            kw.get("sessions") is True for _, kw, _ in rig.calls["program"]
        ), "W01: writer ownership still bypasses Room tenures or program membership"
    else:
        used(rig, method, "W01: writer ownership still bypasses the indexed Room owner")
    assert answer["found"] and answer["via"] == ownership and answer["chosen"]["id"] == sid
    assert answer["ambiguous"] is False and answer["turn"]["readOnly"] is True
    if ownership != "manager":
        sources.candidate("opencode", sid)
        assert any(args == (sid,) for args, _, _ in rig.calls["session"])


@pytest.mark.parametrize("native_available", [True, False])
def test_W02_room_turns_supply_all_proved_writes_even_without_native_http(room_app, monkeypatch, native_available):
    rig = room_app
    rig.program()
    rig.session(WRITER_SID, socket="[ap:G47T06]", created=10)
    messages = [
        message(tool(), at=30, mid="msg_early_write"),
        message(tool("read"), at=31, mid="msg_read"),
        message(tool(status="error"), at=32, mid="msg_failed"),
        message(tool(handle="[ap:OTHER1]"), at=33, mid="msg_other"),
    ]
    messages += [message({"type": "text", "text": "No write here"}, at=40 + n, mid=f"msg_plain_{n}") for n in range(201)]
    messages.append(message(tool(), at=300, mid="msg_latest_write"))
    install_copy(monkeypatch, messages)
    sources = WriterSources()
    native = writer_index(messages)
    if native_available:
        sources._indexes[WRITER_SID] = native
    else:
        def unavailable(candidate):
            raise OSError("Fixture OpenCode HTTP is unavailable")
        monkeypatch.setattr(sources, "index", unavailable)
    rig.clear_calls()
    try:
        writes = sources.writing(seat(), NODES[1])
    except OSError as error:
        pytest.fail(f"W02: the native-only writer cannot use the readable Room copy: {error}", pytrace=False)
    calls = used(rig, "turns", "W02: writer inspection still bypasses Room.turns")
    assert any(kw.get("body") is True and kw.get("include_tool_bodies") is True for _, kw, _ in calls)
    assert any(answer["has_more"] for _, _, answer in calls)
    assert [write["key"] for write in writes] == [
        f"item:opencode:{WRITER_SID}@msg_latest_write/call_1",
        f"item:opencode:{WRITER_SID}@msg_early_write/call_1",
    ]
    if native_available:
        expected = writing_call(messages, NODES[1], created=10)
        assert [write["writtenAt"] for write in writes] == [write["writtenAt"] for write in expected]
        turn, position = sources.turn(seat(), writes[0])
        assert turn["readOnly"] is True and turn["key"] == writes[0]["key"] and position == "writing-call"


def test_W03_copy_unavailable_is_disclosed_in_resolved_writer_warnings(room_app, monkeypatch):
    rig = room_app
    import oc_client
    import oc_seat

    rig.program()
    rig.session(WRITER_SID, socket="[ap:G47T06]", created=10)
    rig.leg("[ap:G47T06]", dispatched=5)
    install_copy(monkeypatch, unavailable=True)
    monkeypatch.setattr(oc_client, "oc_sessions", lambda: [{"id": WRITER_SID}])
    monkeypatch.setattr(oc_seat, "socket_rows", lambda *a, **kw: [(10000, WRITER_SID, "?", "seat", WRITER_SID)])
    sources = WriterSources()
    sources._indexes[WRITER_SID] = writer_index([])
    rig.clear_calls()
    answer = resolve_writer("[ap:3OXL1Q]", Client(), sources)
    used(rig, "turns", "W03: writer resolution never asks Room for its unavailable copy")
    assert any("copy_unavailable" in str(warning) for warning in answer["warnings"])
    assert "unavailable" in answer["candidates"][0]["callsNote"].lower()


@pytest.mark.parametrize("copy_state", ["readable", "unknown_liveness", "unavailable", "partial"])
def test_G02_no_local_transcript_glance_projects_real_room_turns(room_app, monkeypatch, copy_state):
    rig = room_app
    sid = execution("claude", 140)
    rig.session(sid, phase="unknown" if copy_state == "unknown_liveness" else "done")
    messages = copy_messages(25 if copy_state == "partial" else 3)
    if copy_state == "partial":
        for row in messages[:-3]:
            row["content"] = [{"type": "text", "text": ""}]
    install_copy(monkeypatch, messages, unavailable=copy_state == "unavailable")
    glance = ClaudeGlance(ClaudeReader([]), clock=lambda: 100.0)
    rig.clear_calls()
    answer = glance.glance(sid[3:])
    calls = used(rig, "turns", "G02: a missing local transcript never falls through to real Room.turns")
    assert any(args == (sid,) and kw.get("body") is True for args, kw, _ in calls)
    if copy_state == "unavailable":
        assert answer == {
            "schemaVersion": 1, "backend": "claude", "status": "unavailable", "uuid": sid[3:],
            "error": "Fixture conversation copy is unavailable",
        }
    else:
        last = len(messages) - 1
        expected_messages = glance_messages(
            ("assistant", T0 + n, f"Fixture answer {n}") for n in reversed(range(last - 2, last + 1))
        )
        count = min(GLANCE_MESSAGES * 4, len(messages))
        assert answer == {
            "schemaVersion": 1, "backend": "claude", "status": "complete", "uuid": sid[3:],
            "messages": expected_messages, "call": None, "lastAt": T0 + last, "model": None,
            "partial": copy_state == "partial",
            "read": {"mode": "room", "bytes": 0, "window": count, "size": count, "ms": 0.0},
        }


@pytest.mark.parametrize("copy_state", ["readable", "unknown_liveness", "unavailable", "paged", "fork"])
def test_F01_no_local_ledger_turns_route_projects_room_facts_without_inventing_native_calls(room_app, monkeypatch, copy_state):
    rig = room_app
    sid = execution("claude", 150)
    rig.session(sid, phase="unknown" if copy_state == "unknown_liveness" else "done")
    count = 150 if copy_state == "paged" else 3
    messages = copy_messages(count)
    install_copy(monkeypatch, messages, unavailable=copy_state == "unavailable")
    boundary = None
    reader = ClaudeReader([])
    if copy_state == "fork":
        record = claude_record(sid, age=1)
        record["labels"]["kind"] = "fork"
        record["first_launched_at"] = T0 + 1
        reader, _ = rig.facade([record])
        reader.claude_list.follow()
        boundary = rules.fork_boundary_epoch(reader.claude_list.snapshot.records.get(sid))
        assert boundary == T0 + 1
    httpd = rig.http(reader)
    rig.clear_calls()
    status, answer = rig.get(httpd, "/api/claude/turns?uuid=" + sid[3:])
    calls = used(rig, "turns", "F01: the explicit turns route still returns only its native ledger")
    assert status == 200 and set(answer) == {"schemaVersion", "backend", "uuid", "turnFacts"}
    assert answer["schemaVersion"] == 1 and answer["backend"] == "claude" and answer["uuid"] == sid[3:]
    assert all(args == (sid,) for args, _, _ in calls)
    if copy_state == "unavailable":
        assert answer["turnFacts"] is None
    else:
        low = boundary if boundary is not None else T0
        assert answer["turnFacts"] == {
            "status": "complete", "records": 0, "models": [], "levels": [],
            "modelsComplete": False, "levelsComplete": False,
            "firstAt": low, "lastAt": T0 + count - 1,
        }
        if copy_state == "paged":
            assert any(result["has_more"] for _, _, result in calls)
            assert any(kw.get("cursor") is not None for _, kw, _ in calls)


def function_ast(text, name, owner=None):
    tree = ast.parse(text)
    body = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner).body if owner else tree.body
    return ast.dump(next(node for node in body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name),
                    include_attributes=False)


_F2_LIVE_STATE_KEYS = ("turn_live", "settled", "process_kept", "projected")


def _protected_function_ast(text, name, owner=None, transform=None):
    """One function's AST, optionally transformed, for the BASE-equality checks below."""
    tree = ast.parse(text)
    body = (next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner).body
            if owner else tree.body)
    node = next(node for node in body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)
    if transform is not None:
        transform(node)
    return ast.dump(node, include_attributes=False)


def _strip_f2_live_state_keys(function):
    """Remove only W1-F2's four canonical orthogonal keys from _live_state's `keys` tuple."""
    tuples = [node for node in ast.walk(function)
              if isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "keys"
              and isinstance(node.value, ast.Tuple)]
    assert len(tuples) == 1, "E01: _live_state no longer carries one keys tuple"
    present = [element.value for element in tuples[0].value.elts if isinstance(element, ast.Constant)]
    for key in _F2_LIVE_STATE_KEYS:
        assert key in present, f"E01: W1-F2's canonical _live_state key is missing: {key}"
    tuples[0].value.elts = [element for element in tuples[0].value.elts
                            if not (isinstance(element, ast.Constant) and element.value in _F2_LIVE_STATE_KEYS)]


def _restore_legacy_facade_lifecycle_calls(function):
    """Undo only the two contract-mandated facade call renames inside _project_card_state."""
    facade_calls = [node for node in ast.walk(function)
                    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id == "facade"]
    names = [node.attr for node in facade_calls]
    assert "_lifecycle" not in names and "_ended" not in names, (
        "E01: _project_card_state still calls a retired ClaudeFacade lifecycle oracle"
    )
    assert names.count("_lifecycle_word") == 1 and names.count("_terminal") == 1, (
        "E01: _project_card_state must make exactly its two canonical facade call renames"
    )
    for node in facade_calls:
        if node.attr == "_lifecycle_word":
            node.attr = "_lifecycle"
        elif node.attr == "_terminal":
            node.attr = "_ended"


def test_E01_protected_python_send_projections_and_browser_sources_are_untouched():
    for path, owner, name, transform in [
        ("transcription-pane/claude_live.py", "ClaudeFacade", "_live_state", _strip_f2_live_state_keys),
        ("transcription-pane/claude_live.py", "ClaudeFacade", "_activity", None),
        ("transcription-pane/server.py", None, "_project_card_state", _restore_legacy_facade_lifecycle_calls),
    ]:
        original = subprocess.check_output(["git", "show", f"{BASE}:{path}"], cwd=ROOT, text=True)
        current = (ROOT / path).read_text(encoding="utf-8")
        assert _protected_function_ast(current, name, owner, transform) == function_ast(original, name, owner), (
            f"E01: the protected Send projection changed: {name}"
        )
    result = subprocess.run(
        ["git", "diff", "--exit-code", BASE, "--", "transcription-pane/static/app.js", "transcription-pane/static/m.js"],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, "E01: W1-E must leave both browser Send implementations untouched"


@pytest.mark.parametrize("phase", ["unknown", "running", "waiting", "closed", "gone"])
def test_E01_card_state_keeps_native_send_and_activity_facts_without_a_new_busy_gate(room_app, phase):
    rig = room_app
    from fixtures.w1_fixtures import make_card1
    from claude_live import _card_to_record
    import server

    sid = execution("antigravity", 160)
    facade, _ = rig.facade()
    card = make_card1(
        sid, phase="done" if phase == "closed" else phase, lifetime_class="manager",
        role="Manager", owner_gone=phase == "closed", close_state="closed" if phase == "closed" else None,
    )
    card["generation"] = 1
    base = neon_record(sid, program=None, role="Manager")
    card["account"] = deepcopy(base["account"])
    projected = server._project_card_state(facade, sid, card, base=base)
    gate = session_card.may_send(card)
    assert projected["phase"] == session_card.phase(card)
    assert projected["maySend"] is bool(gate.get("ok"))
    assert projected["mayResume"] is bool(gate.get("resume"))
    assert projected["sendCode"] == gate.get("code")
    assert projected["gone"] is (session_card.phase(card) == "gone")
    record = _card_to_record(card, base=base)
    assert projected["liveState"]["activity"] == facade._activity(record)
    if phase == "closed":
        assert projected["closedResumable"] is True and projected["gone"] is False
    if phase == "unknown":
        assert projected["phase"] == "unknown" and projected["maySend"] is False
        assert projected["liveState"]["activity"]["state"] == "unknown"


# W1-F3 P7: the App's single-carrier Room projection and context gauges, on the locked P3b
# Room._session_data contract. Room items are built as plain contract dicts (exactly the fields
# Room.session returns); no Room, Store or producer is stubbed or replaced.


def f3_context(backend, tokens=12345):
    """One card/1.context payload exactly as Room._session_data carries it."""
    return {'state': 'measured', 'generation': 1, 'occupancy_tokens': tokens,
            'window_tokens': 200000, 'measured_at': T0, 'model': 'fixture model',
            'message_id': 'message-1',
            'source': 'neon_host' if backend == 'antigravity' else 'claude_host',
            'reason': None, 'planning_reference': {'tokens': 150000},
            'advisory': {'target_fraction': .8, 'fraction_used': tokens / 150000}}


def f3_room_item(sid, backend, **fields):
    """One Room._session_data item carrying every promoted field the App now consumes."""
    item = {'id': sid, 'backend': 'antigravity' if backend == 'antigravity' else 'claude',
            'state': 'open', 'phase': 'running', 'created': T0 - 10, 'recency': T0,
            'title': sid, 'role': 'Manager', 'kind': 'manager', 'lifetime_class': 'manager',
            'generation': 1,
            'account': {'label': 'work', 'identity': 'u@x', 'epoch': 3, 'config_dir': '/secret'},
            'manager_session': '[ap:MGR001]',
            'display': {'cwd': '/fixture/project', 'actual_model': 'fixture model',
                        'actual_effort': 'high', 'workflowy_ready': True},
            'prompt_drift': ['override skipped', 'worker-only marker'],
            'context': f3_context(backend)}
    item.update(fields)
    return item


def test_F01_room_to_record_projects_the_promoted_session_facts():
    from claude_live import ClaudeList

    for backend, number in (('claude', 600), ('antigravity', 601)):
        sid = execution(backend, number)
        record = ClaudeList._room_to_record(f3_room_item(sid, backend))
        assert record['execution_id'] == sid and record['generation'] == 1
        assert record['account'] == {'label': 'work', 'identity': 'u@x', 'epoch': 3}
        assert 'config_dir' not in record['account']
        assert record['labels']['manager_session'] == '[ap:MGR001]'
        assert {key: record[key] for key in ('cwd', 'actual_model', 'actual_effort', 'workflowy_ready')} == {
            'cwd': '/fixture/project', 'actual_model': 'fixture model',
            'actual_effort': 'high', 'workflowy_ready': True}
        assert record['prompt_drift'] == ['override skipped', 'worker-only marker']
        assert record['context'] == f3_context(backend)
        # A Room that predates the promoted keys carries none of them, and a truthful 0 stays 0.
        bare = ClaudeList._room_to_record({'id': sid, 'state': 'closed', 'phase': 'done'})
        assert bare['generation'] == 0 and bare['account'] == {}
        assert bare['prompt_drift'] is None and bare['context'] is None
        assert 'manager_session' not in bare['labels']


def test_F02_merge_room_host_keeps_room_facts_authoritative_over_a_stale_record(room_app):
    facade, _ = room_app.facade()
    listing = facade.claude_list
    for backend, number in (('claude', 610), ('antigravity', 611)):
        sid = execution(backend, number)
        item = f3_room_item(sid, backend)
        stale = {'execution_id': sid, 'backend': 'claude' if backend == 'claude' else 'antigravity',
                 'generation': 0, 'account': {'label': 'old', 'config_dir': '/old'},
                 'cwd': '/old', 'actual_model': 'old model', 'prompt_drift': None,
                 'context': {'state': 'measured', 'occupancy_tokens': 999, 'window_tokens': 1000},
                 'labels': {}}
        merged = listing._merge_room_host(item, stale)
        assert merged['generation'] == 1                      # never regressed to the stale 0
        assert merged['account'] == {'label': 'work', 'identity': 'u@x', 'epoch': 3}
        assert 'config_dir' not in merged['account']
        assert merged['labels']['manager_session'] == '[ap:MGR001]'
        assert merged['cwd'] == '/fixture/project' and merged['actual_model'] == 'fixture model'
        assert merged['actual_effort'] == 'high' and merged['workflowy_ready'] is True
        assert merged['prompt_drift'] == ['override skipped', 'worker-only marker']
        assert merged['context'] == f3_context(backend)
        # A Room row whose context key is present-but-absent clears the stale host figure.
        assert listing._merge_room_host({**item, 'context': None}, stale)['context'] is None
        # A Room that predates the promoted keys leaves the host record exactly as it stands.
        legacy = listing._merge_room_host(
            {'id': sid, 'state': 'open', 'phase': 'running', 'labels': {}},
            {**stale, 'generation': 3,
             'context': {'state': 'measured', 'occupancy_tokens': 7, 'window_tokens': 100}})
        assert legacy['generation'] == 3 and legacy['context']['occupancy_tokens'] == 7
    # Room's truthful generation 0 (a launch_failed row) is never replaced by a host record's number.
    failed = listing._merge_room_host(
        {'id': execution('claude', 612), 'state': 'closed', 'phase': 'done',
         'generation': 0, 'labels': {}},
        {'execution_id': execution('claude', 612), 'generation': 2, 'labels': {}})
    assert failed['generation'] == 0


def test_F03_card_projection_displaces_a_stale_base_context_and_retired_fields():
    from claude_live import _card_to_record
    from fixtures.w1_fixtures import make_card1

    sid = execution('claude', 620)
    card = make_card1(sid, phase='running', lifetime_class='manager', role='Manager', generation=1)
    card['account'] = {'label': 'work', 'identity': 'u@x', 'epoch': 3, 'config_dir': '/secret'}
    card['display'] = {'cwd': '/fixture/project', 'actual_model': 'fixture model',
                       'actual_effort': 'high', 'workflowy_ready': True}
    card['context'] = f3_context('claude')
    base = {'generation': 1, 'context': {'ok': True, 'occupancy': 999},
            'last_completed_model_call': {'generation': 1, 'usage': {'input_tokens': 999}},
            'context_windows': {'fixture model': 999}, 'cwd': '/stale'}
    projected = _card_to_record(card, base)
    assert projected['context'] == card['context']
    assert 'last_completed_model_call' not in projected and 'context_windows' not in projected
    assert projected['account'] == {'label': 'work', 'identity': 'u@x', 'epoch': 3}
    assert projected['cwd'] == '/fixture/project' and projected['actual_model'] == 'fixture model'
    assert projected['actual_effort'] == 'high' and projected['workflowy_ready'] is True
    # A card with no context clears the stale base copy rather than inheriting its figure.
    assert _card_to_record({**card, 'context': None}, base)['context'] is None


def test_F04_row_and_host_context_read_the_one_carrier_across_claude_and_neon(room_app):
    facade, _ = room_app.facade()
    for backend, number in (('claude', 630), ('antigravity', 631)):
        sid = execution(backend, number)
        record = {'execution_id': sid, 'generation': 1, 'context': f3_context(backend)}
        assert facade._row_context(record) == {'tokens': 12345, 'window': 200000, 'at': T0}
        readout = facade._host_context_readout(record, 1)
        assert (readout['state'], readout['occupancy_tokens'], readout['window_tokens']) == (
            'measured', 12345, 200000)
        assert readout['measured_at'] == T0 and readout['model'] == 'fixture model'
        assert readout['message_id'] == 'message-1'
        assert readout['source'] == ('neon_host' if backend == 'antigravity' else 'claude_host')
        assert readout['planning_reference'] == {'tokens': 150000}
        assert readout['advisory'] == {'target_fraction': .8, 'fraction_used': 12345 / 150000}
        # A bool or a non-integer occupancy is never a figure.
        bogus = {**record, 'context': {**f3_context(backend), 'occupancy_tokens': True}}
        assert facade._row_context(bogus) is None
        assert facade._host_context_readout(bogus, 1)['state'] == 'unknown'
        # Neon compaction: both gauges drop to an honest unknown carrying its own reason.
        compacted = {**record, 'context': {**f3_context(backend), 'state': 'unknown',
                                           'occupancy_tokens': None, 'measured_at': None,
                                           'reason': 'context epoch advanced'}}
        assert facade._row_context(compacted) is None
        unknown = facade._host_context_readout(compacted, 1)
        assert (unknown['state'], unknown['occupancy_tokens']) == ('unknown', None)
        assert unknown['reason'] == 'context epoch advanced'
        # A pruned or never-called row is the same honest unknown with the default reason.
        pruned = {**record, 'context': None}
        assert facade._row_context(pruned) is None
        default = facade._host_context_readout(pruned, 1)
        assert (default['state'], default['occupancy_tokens']) == ('unknown', None)
        assert default['reason'] == 'no measured model call in current generation'
        assert default['source'] == ('neon_host' if backend == 'antigravity' else 'claude_host')
        # A context recorded for another generation is never borrowed.
        assert facade._host_context_readout(record, 2)['state'] == 'unknown'


def test_F05_host_row_fields_projects_numeric_and_ap_id_manager_sessions():
    from claude_live import host_row_fields

    sid = execution('claude', 640)
    assert host_row_fields({'execution_id': sid, 'labels': {'manager_session': '376'}})['managerSession'] == '376'
    assert host_row_fields({'execution_id': sid, 'labels': {'manager_session': '[ap:MGR001]'}})[
        'managerSession'] == '[ap:MGR001]'
    for bad in ('MGR001', '[ap:MGR 001]', '3762-x9', ''):
        assert 'managerSession' not in host_row_fields({'execution_id': sid,
                                                        'labels': {'manager_session': bad}})
