"""W4-E acceptance T, P3.1-P3.3: the App's cards builder, pauses, turn facts and managers read Room alone.

Contract: MasterSpec [ap:T938KJ] §6 `W4-E`; UnitSpec · W4-E rev 2 LOCKED [ap:HO3JKL] §9.1 (P3.1-P3.3).
Each test drives the real App owner against a real read-only `Room` over an isolated engine store; the
engine-level behavior these surfaces consume is proven by the W4-E engine acceptance tests. Every
contract-owned surface is asserted before the shared fixture is built, so a failure on the old base names
the missing W4-E behavior rather than an incidental fixture error.
"""
from __future__ import annotations

import ast
from contextlib import suppress
from email.message import Message
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _folder in (ROOT / "scripts", ROOT / "transcription-pane"):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))


# --------------------------------------------------------------------------------- shared fixture owners


def _world(tmp_path, monkeypatch, **options):
    """The lead's shared engine world (real Store, Meta, Room, deterministic feeds and clock)."""
    from test_engine_program_summaries import W4EWorld

    return W4EWorld(tmp_path, monkeypatch, **options)


def _open_rooms(world, monkeypatch):
    """Route every App Room opener to the fixture's deterministic read-only Room, never the live feeds."""
    import pane_room

    opened = []

    def open_room(*args, **kwargs):
        room = world.read_room()
        opened.append(room)
        return room

    monkeypatch.setattr(pane_room, "open_room", open_room)
    return opened


def _close_rooms(rooms):
    for room in rooms:
        with suppress(Exception):
            room.store.close()


class _Cards:
    """The local card folder as the builder sees it: zero cards and a stable change mark."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.reads = 0

    def all(self, cores=None, *, room=None):
        self.reads += 1
        return {}


class _Pins:
    """A file-backed pin store stand-in: each mark commit moves the builder's cheap witness."""

    def __init__(self, path: Path):
        self.path = path
        self.values = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")

    def all(self):
        return dict(self.values)

    def set(self, key):
        self.values.setdefault(key, {"pinned_at": 1})
        self._save()

    def mark(self, key, mark):
        self.values.setdefault(key, {"pinned_at": 1})["mark"] = mark
        self._save()

    def _save(self):
        self.path.write_text(json.dumps(self.values), encoding="utf-8")


class _Evidence:
    """An idle session universe: stable tuple marks, no rows and no seal ledger rows."""

    def __init__(self):
        self.lock = threading.Lock()
        self._rows = {"claude": (), "opencode": ()}
        self._idle = {"claude": (), "opencode": ()}

    def snapshot(self):
        return ((), ())

    def ledger(self):
        return {}


class _RoomSpy:
    """Wrap the real Room methods and keep their real answers; only record the App's calls."""

    def __init__(self, monkeypatch):
        from engine.room import Room

        self.programs = []
        self.changes = []
        self.full_times = []
        self.program_threads = []
        real_programs, real_changes = Room.programs, Room.changes

        def programs(room, *args, **kwargs):
            self.programs.append((args, dict(kwargs)))
            self.program_threads.append((room, threading.current_thread()))
            started = time.perf_counter()
            answer = real_programs(room, *args, **kwargs)
            if not kwargs.get("handles"):
                self.full_times.append(time.perf_counter() - started)
            return answer

        def changes(room, *args, **kwargs):
            self.changes.append((args, dict(kwargs)))
            return real_changes(room, *args, **kwargs)

        monkeypatch.setattr(Room, "programs", programs)
        monkeypatch.setattr(Room, "changes", changes)

    def full(self):
        """Room.programs calls that page the whole listing (the refills the builder must avoid)."""
        return [(args, kwargs) for args, kwargs in self.programs if not kwargs.get("handles")]

    def touched(self):
        """The handles of every incremental Room.programs(handles=...) call, sorted."""
        return [tuple(sorted(kwargs["handles"])) for _, kwargs in self.programs if kwargs.get("handles")]


def _module_tree(module):
    return ast.parse(Path(module.__file__).read_text(encoding="utf-8"))


def _assert_canonical_import(module, name):
    """The App module binds the canonical tuple from engine.room alone, never from pane_room."""
    import engine.room

    sources = set()
    bindings = []
    for node in ast.walk(_module_tree(module)):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == name:
                    sources.add(node.module or "")
                    bindings.append(alias.asname or alias.name)
    assert sources == {"engine.room"}, (
        f"{Path(module.__file__).name} must import {name} from engine.room, not {sorted(sources) or 'nowhere'}")
    assert bindings and all(getattr(module, binding, None) is getattr(engine.room, name) for binding in bindings)


def _assert_not_a_tuple_definition(module, name):
    """Neither App module defines its own canonical kind tuple (a one-line alias of engine.room's is fine)."""
    for node in ast.walk(_module_tree(module)):
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            assert not isinstance(node.value, (ast.Tuple, ast.List)), (
                f"{Path(module.__file__).name} defines its own {name}")


def _assert_no_meta_index(module):
    """Zero `from engine.meta import index` / `engine.meta.index` reach in the App module."""
    for node in ast.walk(_module_tree(module)):
        if isinstance(node, ast.ImportFrom) and node.module == "engine.meta":
            for alias in node.names:
                assert alias.name != "index", (
                    f"{Path(module.__file__).name}:{node.lineno} imports engine.meta.index")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "engine.meta.index", (
                    f"{Path(module.__file__).name}:{node.lineno} imports engine.meta.index")
        elif isinstance(node, ast.Attribute) and node.attr == "index":
            base = node.value
            if (isinstance(base, ast.Attribute) and base.attr == "meta"
                    and isinstance(base.value, ast.Name) and base.value.id == "engine"):
                raise AssertionError(f"{Path(module.__file__).name}:{node.lineno} reaches engine.meta.index")


def _merge_records(world, handle, **records):
    """Write a program's canonical indexed record bundle through the fixture, merged over what the step read."""
    from engine.meta import index as meta_index

    row = meta_index.program(world.store, handle)
    assert row is not None, f"the world has no indexed program {handle}"
    world.patch_program(handle, records={**(row.get("records") or {}), **records})


def _titles(builder, cores):
    return {core: builder.read(core=core)["program"]["title"] for core in cores}


# --------------------------------------------------------------------------------- P3.1


@pytest.mark.exclusive
def test_snapshot_builder_incremental_changes_zero_heartbeat_churn_and_reset(tmp_path, monkeypatch):
    """P3.1: Room.changes drives an incremental builder; idle commits refill nothing; a reset refills once."""
    from test_engine_program_summaries import (
        changed_events, event_head, require_core, set_scheduled_wait, summary_rows, utc,
    )

    require_core()
    import engine.room
    import pane_program_cards
    import pane_room
    from engine.meta import index as meta_index

    # rev 2 A2 ownership: the canonical tuples live on engine.room; the App imports them and defines none.
    assert tuple(engine.room.PROGRAM_CARD_EVENT_KINDS) == (
        "program.changed", "prog.record_changed", "prog.wait_changed", "prog.sealed", "prog.reopened",
        "prog.seal_request_changed", "tenure.changed")
    assert isinstance(engine.room.SESSION_EVENT_KINDS, tuple)
    _assert_canonical_import(pane_program_cards, "PROGRAM_CARD_EVENT_KINDS")
    _assert_not_a_tuple_definition(pane_program_cards, "PROGRAM_CARD_EVENT_KINDS")
    _assert_not_a_tuple_definition(pane_room, "PROGRAM_CARD_EVENT_KINDS")
    if hasattr(pane_room, "PROGRAM_CARD_EVENT_KINDS"):
        assert pane_room.PROGRAM_CARD_EVENT_KINDS is engine.room.PROGRAM_CARD_EVENT_KINDS

    world = _world(tmp_path, monkeypatch, programs=2, members=1, phase="done")
    opened = _open_rooms(world, monkeypatch)
    builder = None
    try:
        handles = world.handles
        cores = [handle[4:-1] for handle in handles]
        # One real Meta.step materializes meta_program_summaries before the builder starts (the fast path).
        assert world.step()["errors"] == []

        cards = _Cards(tmp_path / "cards")
        pins = _Pins(tmp_path / "pins.json")
        evidence = _Evidence()
        seal_state = {"sealed": {}, "reopened": [], "queue": None, "scan_as_of": None}

        def seals():
            return {"sealed": dict(seal_state["sealed"]), "reopened": list(seal_state["reopened"]),
                    "queue": None if seal_state["queue"] is None else dict(seal_state["queue"]),
                    "scan_as_of": seal_state["scan_as_of"]}

        builder = pane_program_cards.SnapshotBuilder(cards, pins, evidence, seals=seals, interval=3600)
        spy = _RoomSpy(monkeypatch)
        builder.start()
        builder.refresh(wait=True)

        identity = pane_room.store_identity()
        assert identity is not None and Path(identity[0]) == Path(world.path).resolve(), (
            "the builder's production Room opener must resolve the world's isolated store")

        # The cold start reads the whole listing once; it has nothing else to learn before any change.
        cold = spy.full()
        assert len(cold) == 1, f"the cold start must drain the listing once, saw {len(cold)}"
        assert cold[0][1].get("include_sealed") is True, "SnapshotBuilder must include sealed programs"
        assert spy.touched() == [], f"the cold start refreshed handles: {spy.touched()}"
        baseline = _titles(builder, cores)
        baseline_groups = {core: builder.read(core=core)["program"]["group"] for core in cores}
        assert all(baseline.values()), baseline
        spy.programs.clear()

        # (a) 20 healthy beats plus the world's real desk/mark owner commits: zero refills and zero events.
        churn_before = len(changed_events(world))
        for beat in range(20):
            world.beat()
            pins.mark("program:" + cores[0], f"keep-{beat}")
            builder.refresh(wait=True)
        assert spy.programs == [], f"idle heartbeats and desk/mark commits refilled programs: {spy.programs}"
        assert len(changed_events(world)) == churn_before, (
            "healthy heartbeats and unrelated desk/mark commits emitted program.changed")
        assert spy.changes, "the builder never polled Room.changes"
        expected_kinds = tuple(dict.fromkeys((*engine.room.PROGRAM_CARD_EVENT_KINDS,
                                              "prog.card_changed", "prog.owed_changed", "prog.report_changed")))
        for _, kwargs in spy.changes:
            assert tuple(kwargs.get("kinds") or ()) == expected_kinds, (
                "SnapshotBuilder must follow the canonical program kinds plus the typed card/owed/report facts")
        assert _titles(builder, cores) == baseline

        # (b) One program mutates (Dan's pause record): one program.changed, then ONLY that handle is re-read.
        spy.programs.clear()
        before = len(changed_events(world))
        _merge_records(world, handles[0], pause={
            "paused_at": utc(world.clock()), "by": "dan", "via": "acceptance",
            "why": "Fixture pause", "ref": None, "unpaused_at": None})
        world.event("prog.record_changed", handles[0])
        assert world.step()["errors"] == []
        assert len(changed_events(world)) == before + 1, "one program mutation must emit exactly one program.changed"
        assert spy.programs == [], "the step must not read the App's program listing"
        builder.refresh(wait=True)
        assert spy.full() == [], f"a one-handle change refilled the listing: {spy.programs}"
        assert spy.touched() == [(handles[0],)], f"a one-handle change refreshed {spy.touched()}"
        assert builder.read(core=cores[0])["program"]["group"] == "paused"
        assert cores[0] in builder.pauses()
        assert builder.read(core=cores[1])["program"]["group"] == baseline_groups[cores[1]]

        # (c) A global seal-request change (program=None) refreshes seals without any program drain.
        spy.programs.clear()
        seal_state["queue"] = {"paused": None, "deadlines": 2, "docks": 9, "entries": []}
        world.event("prog.seal_request_changed")
        builder.refresh(wait=True)
        assert spy.programs == [], "a global seal-request change drained programs"
        assert builder.read()["seals"]["queue"]["docks"] == 9, "the seal queue did not reach the publication"

        # (d) A retention reset (since < floor - 1) refills exactly once and re-anchors the cursor.
        builder.refresh(wait=True)
        head = event_head(world)
        for _ in range(3):
            world.event("alloc.policy_changed")
        with world.store.write("engine") as tx:
            tx.execute("DELETE FROM engine_events WHERE id <= ?", (head + 2,))
        spy.programs.clear()
        mark = len(spy.changes)
        builder.refresh(wait=True)
        lap_calls = spy.changes[mark:]
        assert any(kwargs.get("since") == head for _, kwargs in lap_calls), (
            f"the builder's cursor did not stand at the head: {[kwargs.get('since') for _, kwargs in lap_calls]}")
        refills = spy.full()
        assert len(refills) == 1, f"a retention reset refills exactly once, saw {len(refills)}"
        assert sum(spy.full_times[-len(refills):]) < 0.010, spy.full_times[-len(refills):]
        assert spy.touched() == [], f"a retention reset must refill, not refresh handles: {spy.touched()}"
        assert builder.read(core=cores[0])["program"]["group"] == "paused"
        assert builder.read(core=cores[1])["program"]["group"] == baseline_groups[cores[1]]
        spy.programs.clear()
        builder.refresh(wait=True)
        assert spy.programs == [], "the re-anchored cursor refilled again"

        # (e1) A coverage-ONLY change (no entity row, no prog/tenure event) reaches the publication: a real
        # Meta.step turns the feed silent, and the refreshed bundle publishes live=None rather than a stale
        # positive; recovery publishes the truthful idle value again. No heartbeat-driven drain occurs.
        world.clock.now += 5
        world.beat()
        head = event_head(world)
        with world.store.write("meta") as tx:
            meta_index.set_silent(tx, "opencode", "Fixture backend silence", now=world.clock())
        with monkeypatch.context() as patch:
            def silent():
                raise ConnectionError("Fixture backend silence")

            patch.setattr(world.feeds["opencode"], "active", silent)
            world.step()
        assert any(event["program"] in set(handles) for event in changed_events(world, head)), (
            "a coverage-only invalidation must emit program.changed")
        spy.programs.clear()
        builder.refresh(wait=True)
        assert spy.full() == [], f"a coverage-only change refilled the listing: {spy.programs}"
        assert spy.touched() == [tuple(handles)], f"a coverage-only change refreshed {spy.touched()}"
        assert builder.read(core=cores[0])["program"]["live"] is None
        assert builder.read(core=cores[1])["program"]["live"] is None

        world.clock.now += 5
        world.beat()
        head = event_head(world)
        assert world.step()["errors"] == []
        assert any(event["program"] in set(handles) for event in changed_events(world, head)), (
            "coverage recovery must emit program.changed")
        spy.programs.clear()
        builder.refresh(wait=True)
        assert spy.full() == [], f"coverage recovery refilled the listing: {spy.programs}"
        assert spy.touched() == [tuple(handles)]
        assert builder.read(core=cores[0])["program"]["live"] is False
        assert builder.read(core=cores[1])["program"]["live"] is False

        # (e2) The two scheduled-wait boundaries on an idle program need no traffic of their own: the real
        # W4-B wait row plus the fake clock at due and due+600 move the canonical bundle (status/wake_due/
        # overdue/next_transition_at), and Meta.step emits program.changed for it. The cards projection
        # publishes live/quiet/pause/lifecycle/name/kind only (no wait field), so the bundle change is
        # asserted on Room's own answer and the publication proof is that the real event refreshed exactly
        # this handle and kept the program truthfully on screen.
        idle = handles[1]
        idle_core = cores[1]
        due = world.clock() + 20.0
        set_scheduled_wait(world, idle, due)
        world.clock.now = due - 1
        world.beat()
        assert world.step()["errors"] == []
        assert summary_rows(world)[idle]["next_transition_at"] == due
        builder.refresh(wait=True)
        spy.programs.clear()

        world.clock.now = due
        world.beat()
        head = event_head(world)
        assert world.step()["errors"] == []
        assert any(event["program"] == idle for event in changed_events(world, head)), (
            "the due_at boundary must emit program.changed")
        canonical = world.room.programs(handles=[idle])["items"][0]
        assert canonical["status"] == "waiting" and canonical["scheduled_wait"]["wake_due"] is True
        spy.programs.clear()
        builder.refresh(wait=True)
        assert spy.full() == [], f"the due_at boundary refilled the listing: {spy.programs}"
        assert spy.touched() == [(idle,)]
        assert builder.read(core=idle_core)["program"]["live"] is False

        world.clock.now = due + 600
        world.beat()
        head = event_head(world)
        assert world.step()["errors"] == []
        assert any(event["program"] == idle for event in changed_events(world, head)), (
            "the due_at + QUIET_GRACE boundary must emit program.changed")
        canonical = world.room.programs(handles=[idle])["items"][0]
        assert canonical["scheduled_wait"]["overdue"] is True and canonical["status"] != "waiting"
        spy.programs.clear()
        builder.refresh(wait=True)
        assert spy.full() == [], f"the overdue boundary refilled the listing: {spy.programs}"
        assert spy.touched() == [(idle,)]
        assert builder.read(core=idle_core)["program"]["live"] is False
        builder_threads = {thread for room, thread in spy.program_threads if room in opened}
        assert len(builder_threads) == 1, "The builder must keep one singleflight background reader"
        assert threading.current_thread() not in builder_threads, "A request thread read the program inventory"
    finally:
        if builder is not None:
            builder.close()
        _close_rooms(opened)
        world.close()


# --------------------------------------------------------------------------------- P3.2


def test_pauses_routed_through_snapshot_builder_and_engine_pause_cache_gone(tmp_path, monkeypatch):
    """P3.2: pauses come from the published snapshot; the engine pause cache and its witnesses are gone."""
    from test_engine_program_summaries import require_core, utc

    require_core()
    import pane_program_cards
    import server

    # The retired backdoors are deleted, not wrapped.
    assert not hasattr(pane_program_cards, "_EnginePauseCache")
    assert not hasattr(pane_program_cards, "_engine_pause_cache")
    assert not hasattr(pane_program_cards, "_seals_ledger_stamp")

    from engine.room import Room

    world = _world(tmp_path, monkeypatch, programs=3, members=1, phase="done")
    opened = _open_rooms(world, monkeypatch)
    builder = None
    try:
        handles = world.handles
        cores = [handle[4:-1] for handle in handles]
        _merge_records(world, handles[0], pause={
            "paused_at": utc(world.clock() + 60), "by": "dan", "via": "acceptance",
            "why": "Fixture pause", "ref": None, "unpaused_at": None})
        _merge_records(world, handles[2], pause={"problem": "Fixture pause record is unreadable"})
        # handles[1] stays unpaused: no pause record at all.

        cards = _Cards(tmp_path / "cards")
        pins = _Pins(tmp_path / "pins.json")
        evidence = _Evidence()
        builder = pane_program_cards.SnapshotBuilder(
            cards, pins, evidence,
            seals=lambda: {"sealed": {}, "reopened": [], "queue": None, "scan_as_of": None},
            interval=3600).start()
        builder.refresh(wait=True)

        expected = builder.pauses()
        assert set(expected) == {cores[0], cores[2]}, f"pauses must hold the paused and unknown programs: {expected}"
        assert expected[cores[0]]["in_force"] is True
        assert "unknown" in expected[cores[2]]

        handler = object.__new__(server.Handler)
        handler.server = SimpleNamespace(program_card_snapshot=builder, program_cards_builder=builder,
                                         pause_reader=None, seal_scan=None)
        assert pane_program_cards.pauses(handler.server, cards, pins, evidence) == expected
        assert handler._pauses(cards, pins, evidence) == expected
        assert handler._pauses(cards, pins, evidence, cores[0]) == {cores[0]: expected[cores[0]]}

        # The builder-wired route reads its published snapshot: it never asks Room for programs again.
        def refuse(*args, **kwargs):
            raise AssertionError("pauses read Room.programs instead of the published snapshot")

        with monkeypatch.context() as locked:
            locked.setattr(Room, "programs", refuse)
            assert handler._pauses(cards, pins, evidence) == expected
        # The unit-test-only unwired branch still goes through the read-only Room facade.
        unwired = SimpleNamespace(program_cards_builder=None, pause_reader=None, seal_scan=None)
        for core in (cores[0], cores[2]):
            assert pane_program_cards.pauses(unwired, cards, pins, evidence, core=core) == {core: expected[core]}
    finally:
        if builder is not None:
            builder.close()
        _close_rooms(opened)
        world.close()


# --------------------------------------------------------------------------------- P3.3


def test_server_turn_facts_uses_room_fork_at_and_view_writer_managers_narrowed(tmp_path, monkeypatch):
    """P3.3: turn facts resolve fork_at from Room.session; managers reads Room.sessions(kind='manager')."""
    from test_engine_program_summaries import require_core

    require_core()
    import pane_room
    import server
    from engine.room import Room
    from view_writer import WriterSources

    # The contract calls this work "turn-facts"; production exposes it inside the existing
    # GET /api/claude/turns route (there is no separate /api/claude/turn-facts route), which this drives.
    _assert_no_meta_index(server)

    world = _world(tmp_path, monkeypatch, programs=1, members=1, phase="done")
    opened = _open_rooms(world, monkeypatch)
    try:
        from engine.meta import index as meta_index

        uid = "11111111-2222-4333-8444-555555555555"
        manager_id = "ses_manager254000001"
        created = world.clock() - 3600.0

        with world.store.write("meta") as tx:
            meta_index.put_sessions(tx, [
                {"id": "cc-" + uid, "backend": "claude", "kind": "job", "role": "worker",
                 "created": created, "recency": created,
                 # A typed fork birth boundary: Room must project fork_at from this row alone.
                 "facts": {"kind": "fork", "first_launched_at": 150.0}},
                {"id": manager_id, "backend": "opencode", "kind": "manager", "role": "Manager",
                 "title": "Manager-Session-254 · primary", "created": created, "recency": created},
            ])

        # --- GET /api/claude/turns (the contract's turn-facts work): fork_at from Room.session(index_only=True).
        session_calls = []
        real_session = Room.session

        def session(room, sid, *args, **kwargs):
            session_calls.append((sid, dict(kwargs)))
            return real_session(room, sid, *args, **kwargs)

        monkeypatch.setattr(Room, "session", session)
        items = [{"role": "user", "ts": 100.0, "preview": "copied"},
                 {"role": "assistant", "ts": 200.0, "preview": "after the fork"}]
        monkeypatch.setattr(pane_room, "drain_turns",
                            lambda room, sid, **kwargs: (items, {"ok": True, "items": items}))

        replies = []
        handler = object.__new__(server.Handler)
        handler.server = SimpleNamespace(server_address=("127.0.0.1", 9911),
                                         claude_reader=SimpleNamespace(host_turn_ledger=lambda *a, **k: None))
        handler.command = "GET"
        handler.path = "/api/claude/turns?uuid=" + uid
        handler.headers = Message()
        handler.headers["Host"] = "127.0.0.1:9911"
        handler._history_connected = lambda: True
        handler._json = lambda code, obj: replies.append((code, obj))
        handler._route()

        assert replies and replies[0][0] == 200, replies
        facts = replies[0][1]["turnFacts"]
        assert (facts["firstAt"], facts["lastAt"]) == (200.0, 200.0), (
            "the route must drop the copied turn before Room's typed fork_at")
        assert session_calls == [("cc-" + uid, {"index_only": True})], (
            f"turn facts must resolve fork_at via Room.session(index_only=True): {session_calls}")

        # --- view_writer.managers: one narrow Room.sessions(kind='manager', limit=200), zero drains/fallbacks.
        manager_calls = []
        real_sessions = Room.sessions

        def sessions(room, *args, **kwargs):
            answer = real_sessions(room, *args, **kwargs)
            manager_calls.append((args, dict(kwargs), answer))
            return answer

        def refuse_drain(*args, **kwargs):
            raise AssertionError("view_writer.managers drained the whole session inventory")

        sources = WriterSources(claude=None)
        # Stale rows the deleted :311-321 fallback would have returned, OpenCode and Claude alike.
        sources._sessions = [{"id": "ses_stale_fallback", "title": "Manager-Session-254", "agent": "manager"}]
        sources.host_managers = lambda: (_ for _ in ()).throw(
            AssertionError("view_writer.managers used the removed Claude fallback"))

        with monkeypatch.context() as narrowed:
            narrowed.setattr(Room, "sessions", sessions)
            narrowed.setattr(pane_room, "drain_sessions", refuse_drain)
            found = sources.managers("Manager-Session-254 ⚓")

        assert [row["id"] for row in found] == [manager_id], found
        assert {key: value for key, value in found[0].items() if key != "archived"} == {
            "backend": "opencode", "id": manager_id,
            "title": "Manager-Session-254 · primary", "created": created}
        assert manager_calls, "view_writer.managers never asked Room.sessions"
        first = manager_calls[0][1]
        assert first.get("kind") == "manager" and first.get("limit") == 200, (
            f"managers must read Room.sessions(kind='manager', limit=200): {first}")
        assert not first.get("cursor"), "the first managers page must start at the beginning"
        assert manager_calls[0][2]["ok"] is True and manager_calls[0][2]["items"]

        # A real empty Room.sessions answer (ok, no managers) answers [] with the stale fallbacks still present.
        with world.store.write("meta") as tx:
            tx.execute("DELETE FROM meta_sessions WHERE id=?", (manager_id,))
        with monkeypatch.context() as empty:
            empty.setattr(Room, "sessions", sessions)
            empty.setattr(pane_room, "drain_sessions", refuse_drain)
            manager_calls.clear()
            assert sources.managers("Manager-Session-254 ⚓") == []
            assert manager_calls and manager_calls[0][2]["ok"] is True and manager_calls[0][2]["items"] == []

        # A real Room.sessions error envelope (an unreadable store) answers [] cleanly, never the fallback.
        broken = world.read_room()
        broken.store.close()
        with monkeypatch.context() as unavailable:
            unavailable.setattr(Room, "sessions", sessions)
            unavailable.setattr(pane_room, "open_room", lambda *args, **kwargs: broken)
            unavailable.setattr(pane_room, "drain_sessions", refuse_drain)
            manager_calls.clear()
            assert sources.managers("Manager-Session-254 ⚓") == []
            assert manager_calls and manager_calls[0][2]["error"] and not manager_calls[0][2]["items"]
    finally:
        _close_rooms(opened)
        world.close()
