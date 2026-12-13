"""Non-T regression for W4-A Chain 1 Track B: the title-first primary Manager ordinal (WO-2) and the
fail-closed Room.tenures drains (WO-3). Real Store, real modules; no W4-A acceptance file is touched."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from engine.room import Room
from engine.seats import tenures
from engine.store import StoreError
from test_w4a_seats_tenures_schema import ADMIN, NOW, P, run, world
from test_w4a_view_archive_callers import pane_module


class _Store:
    def close(self):
        pass


class Pages:
    """A Room stand-in whose tenures() answers a fixed sequence of pages, then its last one."""

    def __init__(self, *pages):
        self.pages = list(pages)
        self.calls = []
        self.store = _Store()

    def tenures(self, scope, **kwargs):
        self.calls.append((scope, kwargs))
        return self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]


def opened(monkeypatch, room):
    """Make every caller's own ``Room.open()`` the supplied stand-in."""
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: room))
    return room


def hub_for(world, monkeypatch, cards_root):
    """Bind the process AppRoomHub owner to one ready lap over the world's real store."""
    from engine import prog
    from engine.store import Store
    from program_cards import ProgramCards

    module = pane_module("app_room_hub", monkeypatch)
    store = Store.open(world.path)
    try:
        prog.ensure(store)
        prog.ProgRecords(store, clock=lambda: NOW).mark_migrated()
    finally:
        store.close()
    hub = module.AppRoomHub(world.path, clock=lambda: NOW,
                            cards=ProgramCards(cards_root / "cards", cards_root / "locks"))
    monkeypatch.setattr(module, "_default_hub", hub)
    shot = hub._lap()
    assert shot.status == "ready", shot.reasons
    return hub


def test_wo2_adopted_primary_title_wins_over_counter_across_all_readers(tmp_path, monkeypatch):
    """WO-2 / F1: an adopted primary (number=1, title 'Manager-Session-381-a') answers 381-a everywhere."""
    import oc_archive_schedule
    import oc_ask
    import oc_census
    import oc_common
    import oc_seal
    import oc_seat
    import oc_session
    import oc_steer

    with world(tmp_path, monkeypatch) as w:
        w.session(ADMIN, program=None, kind="manager", title="Manager-Session-381-a")
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN,
                     title="Manager-Session-381-a", expect=0)
        stored = w.store.read("SELECT number, sub_ordinal, title FROM seats_tenures "
                              "WHERE scope='' AND role='primary'")[0]
        assert (stored["number"], stored["sub_ordinal"]) == (1, ""), "the counter must stay the sequential tenure number"
        assert stored["title"] == "Manager-Session-381-a"
        w.install_room(monkeypatch)
        hub = hub_for(w, monkeypatch, tmp_path)

        assert oc_common.primary_manager_session(room=w.room) == "381-a"
        assert oc_common.primary_manager_session() == "381-a"
        assert w.room.session(ADMIN, index_only=True)["data"]["manager_session"] == "381-a"
        assert "Manager-Session-381-a" in oc_ask.compose("A regression question.", who=None)
        assert oc_seat.manager_session() == "381-a"
        assert oc_seal._primary_manager_session() == "381-a"
        assert oc_steer._primary_manager_stamp() == "381-a"
        assert oc_session._primary_manager_stamp() == "381-a"
        assert oc_archive_schedule._primary_manager_stamp() == "381-a"
        assert oc_census._primary_manager_stamp() == "381-a"
        launch = pane_module("claude_launch", monkeypatch)
        assert launch.next_session_number() == 382

        # A zero-padded title answers its integer ordinal; the counter is still 2.
        tenures.end(w.store, w.roles, scope="", role="primary", expect=1)
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN,
                     title="Manager-Session-009", expect=0)
        assert oc_common.primary_manager_session(room=w.room) == "9"
        assert oc_common.normalize_session_id("9") == "009"
        shot = hub._lap()
        assert shot.status == "ready", shot.reasons
        assert launch.next_session_number() == 10

        # A title without a Manager-Session stamp falls back to (number, sub_ordinal), incl. the letter.
        tenures.end(w.store, w.roles, scope="", role="primary", expect=2)
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN, number=42,
                     title="Primary Manager", expect=0)
        assert oc_common.primary_manager_session(room=w.room) == "42"

    class Holder:
        def __init__(self, data):
            self.data = data

        def holder(self, role, **kwargs):
            assert role == "primary"
            return {"ok": True, "data": self.data}

    assert oc_common.primary_manager_session(
        room=Holder({"session": "ses_x", "number": 42, "sub_ordinal": "B", "title": "Primary Manager"})) == "42-b"
    assert oc_common.primary_manager_session(room=Holder(None)) is None


def test_wo3_unknown_coverage_and_mid_page_failure_fail_closed_across_surviving_callers(monkeypatch):
    """WO-3 / F5: an unknown-coverage answer, a failing second page, or a repeated cursor raises in every caller."""
    import conductor_bookkeeping
    import oc_allocator_statements
    import oc_archive_cut
    import oc_common
    import oc_engage
    import oc_freeze_sweep
    import oc_seal
    import oc_sessions

    row = {"number": 1, "session": "ses_probe"}
    unknown = {"ok": True, "items": None, "error": {"code": "unknown_coverage", "message": "store unreadable"},
               "has_more": False, "next_cursor": None}
    page_one = {"ok": True, "items": [row], "error": None, "has_more": True, "next_cursor": "c1"}
    repeated = {"ok": True, "items": [row], "error": None, "has_more": True, "next_cursor": "c1"}
    callers = (
        oc_seal._room_tenures,
        oc_engage._room_tenures,
        conductor_bookkeeping._room_tenures,
        oc_sessions._room_tenures,
        oc_allocator_statements._room_tenures,
        oc_freeze_sweep._all_room_tenures,
        oc_archive_cut._all_room_tenures,
    )
    for caller in callers:
        with pytest.raises(RuntimeError):
            opened(monkeypatch, Pages(unknown))
            caller("program:W4AP01")
        with pytest.raises(RuntimeError):
            opened(monkeypatch, Pages(page_one, unknown))
            caller("program:W4AP01")
        with pytest.raises(RuntimeError):
            opened(monkeypatch, Pages(page_one, repeated))
            caller("program:W4AP01")

    fake = opened(monkeypatch, Pages(unknown))
    with pytest.raises(RuntimeError):
        oc_common.all_tenures(fake, "", index_only=True)
    with pytest.raises(RuntimeError):
        oc_common.all_tenures(opened(monkeypatch, Pages(page_one, unknown)), "program:W4AP01")
    with pytest.raises(RuntimeError):
        oc_common.all_tenures(opened(monkeypatch, Pages(page_one, repeated)), "program:W4AP01")
    with pytest.raises(RuntimeError):
        oc_common.all_tenures(opened(monkeypatch, Pages("not a dict")), "")


def test_wo3_store_error_fails_closed_in_bookkeeping_freeze_cut_and_engage_no_yaml_fallback(monkeypatch):
    """WO-3 / F5: an unreadable store never becomes empty history, a quiet [], or the root's mirror YAML."""
    import conductor_bookkeeping as bookkeeping
    import oc_archive_cut
    import oc_common
    import oc_engage
    import oc_freeze_sweep
    import oc_seal_status
    import oc_steer

    def failing(cls, path=None):
        raise StoreError("no engine store at the fixture path")

    class UnreadableRoom:
        """A Room double whose own tenure read fails exactly as an unreadable store does."""

        def tenures(self, *args, **kwargs):
            raise StoreError("no engine store at the fixture path")

    monkeypatch.setattr(Room, "open", classmethod(failing))
    for caller in (oc_freeze_sweep._all_room_tenures, oc_archive_cut._all_room_tenures):
        with pytest.raises(StoreError):
            caller("program:W4AP01")

    # The one shared owner of the drain (oc_common.all_tenures) propagates a failing Room read unchanged;
    # a test-only wrapper that opens its own Room would raise before the shared owner ever ran.
    with pytest.raises(StoreError):
        oc_common.all_tenures(UnreadableRoom(), "program:W4AP01", index_only=True)

    # The surviving steer entry reads the same Room authority and fails closed with None, never a mirror row.
    assert oc_steer._primary_manager_stamp() is None

    # Exercise the module's own tenure reader as well as its context-level contract below.
    with pytest.raises(StoreError):
        bookkeeping._room_tenures("program:W4AP01")

    note = "```yaml\nprogram_interface:\n  schema_version: 1\n  seed: {kind: job}\n```\n"
    tree = {"root": "root-id",
            "nodes": [{"id": "root-id", "parent_id": None, "name": "Program", "note": note}]}

    class Wf:
        async def read_note(self, handle):
            return "Program", note

    runtime = SimpleNamespace(wf=Wf(), inventory=lambda program: tree)
    for error in (StoreError("The fixture tenure store is unreadable"),
                  RuntimeError("tenures read failed for program:W4AP01: unknown_coverage")):
        monkeypatch.setattr(bookkeeping, "_room_tenures",
                            lambda program, error=error: (_ for _ in ()).throw(error))
        with pytest.raises(bookkeeping.BookkeepingError) as caught:
            run(bookkeeping._context(P, runtime))
        assert caught.value.code == "registry_unreadable"

    mirror_note = ("```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n  sessions:\n"
                   "    - number: 7\n      execution: {backend: claude, id: \"cc-1\"}\n      state: running\n```\n")

    async def read_root(client, handle):
        return {"id": "root-uuid", "name": f"{P} ⚡ QUICK PROGRAM · Engage it",
                "note": mirror_note, "archived": False}

    async def sealed_now(*args, **kwargs):
        return "open", "Room reads the program unsealed"

    async def read_card(*args, **kwargs):
        return {"source": "workflowy", "parts": {}}

    monkeypatch.setattr(oc_seal_status, "read_root", read_root)
    monkeypatch.setattr(oc_seal_status, "sealed_now", sealed_now)
    monkeypatch.setattr(oc_engage, "read_card", read_card)
    monkeypatch.setattr(oc_engage, "_room_tenures",
                        lambda program: (_ for _ in ()).throw(StoreError("The fixture tenure store is unreadable")))
    got = run(oc_engage.read_program(object(), P))
    assert got["error"] is None
    assert got["rows"] == [], "the root's mirror YAML rows must never stand in for Room tenures"
    assert "tenure authority unreadable" in got["rows_error"]
