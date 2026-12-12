"""W5-B.1: exercise the single reader boundary, not the retired follower mechanisms."""
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
import threading
import sys
from types import MappingProxyType, SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_room_hub as module
from app_room_hub import AppRoomHub, HubSnapshot, HubReentrancyError, HubRefreshTimeout, HubUnavailableError


def answer(items=(), data=None, *, more=False, cursor=None, ok=True):
    return {"ok": ok, "items": list(items), "data": data or {}, "has_more": more,
            "next_cursor": cursor, "coverage": {"store": "ok"}, "error": None if ok else {"code": "operation_failed"}}


class MemoryReader:
    def __init__(self):
        self.closed = False

    @contextmanager
    def table_census(self):
        yield self

    @contextmanager
    def read_snapshot(self):
        yield self

    def close(self):
        self.closed = True


@pytest.fixture
def fake(tmp_path, monkeypatch):
    path = tmp_path / "engine.sqlite3"
    path.touch()
    opened, events, changed = [], [], {}
    state = SimpleNamespace(head=1, fail=None, repeated=False, calls=[], holder="ses_primary", migrated=False)

    def reader(path):
        store = MemoryReader()
        opened.append(store)
        return store

    class Room:
        def __init__(self, store):
            self.store = store
            self.seats = SimpleNamespace(roles=SimpleNamespace(roles={"primary": {}}))

        def keeper(self):
            return answer(data={"store_identity": "keeper identity"})

        def changes(self, *, since=0, **kwargs):
            return answer([e for e in events if e["id"] > since], {"head": state.head},
                          cursor=str(state.head))

        def sessions(self, *, cursor=None, **kwargs):
            state.calls.append(("sessions", kwargs))
            if cursor:
                if state.fail == "raise":
                    raise OSError("the second page failed")
                if state.fail == "envelope":
                    return answer(ok=False)
                return answer([{"id": "ses_second", "program": "[ap:ABC123]"}],
                              more=state.repeated, cursor="again" if state.repeated else None)
            return answer([{"id": "ses_first", "program": "[ap:ABC123]"}], more=True, cursor="again")

        def programs(self, *, handles=None, **kwargs):
            state.calls.append(("programs", handles))
            return answer([{"program": "[ap:ABC123]", "name": "A program", "pause": None}])

        def sessions_by_id(self, ids):
            state.calls.append(("sessions_by_id", ids))
            return {sid: changed[sid] for sid in ids if sid in changed}

        def session_evidence(self, ids):
            return answer(data={"rows": {}, "writer": {"tick_age_ms": 0, "stalled": False}})

        def holder(self, *args, **kwargs):
            state.calls.append(("holder", args))
            return answer(data={"session": state.holder, "number": 2})

        def health(self):
            state.calls.append(("health", None))
            return answer(data={"roles": {}})

        def session(self, sid, **kwargs):
            return answer(data={"id": sid, "fork_at": 1})

        def turns(self, sid, *, limit, cursor=None, **kwargs):
            state.calls.append(("turns", limit))
            at = int(cursor or 0)
            return answer([{"message_id": str(i), "role": "assistant", "ts": float(i)} for i in range(at, at + limit)],
                          more=True, cursor=str(at + limit))

    class Marks:
        def __init__(self, store, **kwargs):
            self.store = store

        def is_migrated(self):
            return state.migrated

    class Prog:
        @staticmethod
        def is_migrated(store):
            return False

    monkeypatch.setattr(module.Store, "reader", reader)
    monkeypatch.setattr(module, "Room", Room)
    monkeypatch.setattr(module, "MarkStore", Marks)
    monkeypatch.setattr(module, "ProgRecords", Prog)
    monkeypatch.setattr(AppRoomHub, "_project", staticmethod(lambda raw: {}))
    hub = AppRoomHub(path)
    yield SimpleNamespace(hub=hub, opened=opened, events=events, changed=changed, state=state)
    hub.stop()


def test_cold_pages_share_one_reader_and_close_before_publication(fake):
    observed = []
    fake.hub.on_snapshot(lambda shot: observed.append(all(s.closed for s in fake.opened)))
    shot = fake.hub._lap()
    assert shot.status == "ready", shot.reasons
    assert set(shot.sessions_by_id) == {"ses_first", "ses_second"}
    assert len(fake.opened) == 1 and fake.opened[0].closed
    assert observed == [True]
    assert shot.witness[2] == "keeper identity"
    assert isinstance(shot.sessions_by_id, MappingProxyType)
    with pytest.raises(TypeError):
        shot.sessions_by_id["ses_first"]["program"] = "changed"
    with pytest.raises(FrozenInstanceError):
        shot.cursor = 8


@pytest.mark.parametrize("failure", ["raise", "envelope", "cursor"])
def test_failed_later_page_discards_every_partial_row(fake, failure):
    fake.state.fail = failure
    fake.state.repeated = failure == "cursor"
    shot = fake.hub._lap()
    assert shot.status == "unavailable"
    assert not shot.sessions_by_id and not shot.programs_by_handle
    assert shot.reasons and all(s.closed for s in fake.opened)


def test_same_thread_reentry_raises_instead_of_deadlocking(fake):
    with fake.hub._io():
        with pytest.raises(HubReentrancyError):
            with fake.hub._io():
                pytest.fail("the nested read acquired the non-reentrant lock")
        with pytest.raises(HubReentrancyError):
            fake.hub.refresh_domain_sync(1)
    assert len(fake.opened) == 1 and fake.opened[0].closed


def test_one_named_daemon_and_no_idle_reader(fake):
    published = threading.Event()
    fake.hub.on_snapshot(lambda shot: published.set())
    fake.hub.start().start()
    assert published.wait(2)
    fake.hub.stop()
    assert fake.hub._thread.name == "app-room-hub" and fake.hub._thread.daemon
    assert all(s.closed for s in fake.opened)


def test_incremental_exact_ids_pruned_rows_forgotten_and_leg_events(fake):
    old = fake.hub._lap()
    fake.events.extend([
        {"id": 2, "kind": "session.changed", "session": "ses_first", "program": None},
        {"id": 3, "kind": "session.forgotten", "session": "ses_second", "program": None},
        {"id": 4, "kind": "leg.changed", "session": None, "program": "[ap:ABC123]"},
        {"id": 5, "kind": "seat.started", "session": "ses_new", "program": None},
    ])
    fake.changed.update(ses_second={"id": "ses_second"}, ses_new={"id": "ses_new", "phase": "running"})
    fake.state.head, fake.state.holder = 5, "ses_new"
    fake.state.calls.clear()
    # Supply only the narrow Prog seams exercised by the dirty program branch.
    module.ProgRecords.seals_latest = staticmethod(lambda store, handles=None: {})
    shot = fake.hub._lap()
    assert shot.status == "ready", shot.reasons
    assert set(shot.sessions_by_id) == {"ses_new"}
    assert shot.primary_holder["session"] == "ses_new"
    assert ("sessions_by_id", ["ses_first", "ses_new", "ses_second"]) in fake.state.calls
    assert ("programs", ["[ap:ABC123]"]) in fake.state.calls
    assert not any(call[0] == "sessions" for call in fake.state.calls)
    assert set(old.sessions_by_id) == {"ses_first", "ses_second"}


@pytest.mark.parametrize("program", [None, "[ap:ABC123]"])
def test_seal_queue_global_and_program_events_refresh_ram_and_notify(fake, program):
    fake.hub._lap()
    module.ProgRecords.seals_latest = staticmethod(lambda store, handles=None: {})
    module.ProgRecords.seal_queue_status = staticmethod(lambda store: {"paused": True, "entries": []})
    fake.events.append({"id": 2, "kind": "prog.seal_request_changed", "session": None, "program": program})
    fake.state.head = 2
    called = []
    fake.hub.on_snapshot(lambda shot: called.append(shot.seal_queue))
    shot = fake.hub._lap()
    assert shot.status == "ready", shot.reasons
    assert shot.seal_queue["paused"] is True and called


def test_refresh_receipt_timeout_unavailable_and_noop(fake, monkeypatch):
    fake.hub._lap()
    monkeypatch.setattr(fake.hub, "start", lambda: fake.hub)
    assert fake.hub.refresh_domain_sync(None).cursor == 1
    assert fake.hub.refresh_domain_sync(1).cursor == 1
    with pytest.raises(HubRefreshTimeout) as failed:
        fake.hub.refresh_domain_sync(2, timeout=0.001)
    assert failed.value.committed_event_id == 2
    fake.hub._publish(HubSnapshot(as_of=1, reasons=("the engine is unreadable",)))
    with pytest.raises(HubUnavailableError) as failed:
        fake.hub.refresh_domain_sync(2)
    assert failed.value.committed_event_id == 2


def test_missing_engine_is_unavailable_and_creates_no_store(tmp_path):
    path = tmp_path / "absent" / "engine.sqlite3"
    hub = AppRoomHub(path)
    shot = hub._lap()
    assert shot.status == "unavailable" and not path.exists()
    with pytest.raises(HubUnavailableError):
        hub.primary_holder()


def test_tag_patch_reads_only_the_changed_subject_cohort():
    from engine.mark.store import MarkRow
    calls = []
    first = MarkRow(1, "program:[ap:ABC123]", "tag", "one", {}, 1, None, 1)
    second = MarkRow(2, "program:[ap:ABC123]", "tag", "two", {}, 1, None, 1)
    other = MarkRow(3, "program:[ap:DEF456]", "tag", "three", {}, 1, None, 1)
    from dataclasses import asdict
    raw = ({(r.subject, r.kind, r.value): asdict(r) for r in [first, other]}, {}, {}, {}, {}, {})
    marks = SimpleNamespace(list_marks=lambda kind, **kw: calls.append((kind, kw)) or [first, second])
    AppRoomHub._patch_mark(marks, raw, {
        "id": 4, "kind": "mark.changed", "subject": "tag:program:[ap:ABC123]"})
    assert calls == [("tag", {"subject": "program:[ap:ABC123]"})]
    assert len(raw[0]) == 3 and raw[0][(other.subject, other.kind, other.value)] == asdict(other)


def test_snapshot_freezes_every_nested_dictionary_and_detaches_inputs():
    value = {"outer": [{"deep": {"value": 1}}]}
    shot = HubSnapshot(status="ready", cards_by_program=value)
    value["outer"][0]["deep"]["value"] = 9
    assert shot.cards_by_program["outer"][0]["deep"]["value"] == 1
    with pytest.raises(TypeError):
        shot.cards_by_program["outer"][0]["deep"]["value"] = 3


def test_all_closed_named_methods_exist_and_no_open_read_callback():
    for name in (
        "mark_item_body", "marks_document", "session_lookup", "session_glance", "view_root_context",
        "boom_migrated", "boom_program", "boom_questions", "boom_run", "boom_answer_meta",
        "program_cards_all", "program_card", "watched_evidence", "program_shape", "claude_turn_facts",
        "primary_holder", "view_note_versions", "retained_program_stars", "health_snapshot",
    ):
        assert callable(getattr(AppRoomHub, name))
    assert not hasattr(AppRoomHub, "on_demand_read")


def test_health_is_demand_driven_and_reuses_one_coherent_read(fake, monkeypatch):
    from engine.seats import watch
    monkeypatch.setattr(watch, "reaping", lambda store, **kw: {"items_open": 0, "oldest_item_s": None})
    fake.hub._lap()
    assert not any(call[0] == "health" for call in fake.state.calls)
    count = len(fake.opened)
    one = fake.hub.health_snapshot()
    two = fake.hub.health_snapshot()
    assert one is two and one["reaping_queue"]["items_open"] == 0
    assert len(fake.opened) == count + 1 and fake.opened[-1].closed
    assert [call for call in fake.state.calls if call[0] == "health"] == [("health", None)]


def test_claude_turn_facts_enforces_2000_bound_and_projects_off_lock(fake, monkeypatch):
    import claude_reader
    fake.hub._lap()
    called = []

    def project(items, **kwargs):
        assert not getattr(fake.hub._in_hub_io, "active", False)
        assert fake.opened[-1].closed
        called.append((len(items), kwargs))
        return {"records": len(items)}

    monkeypatch.setattr(claude_reader, "turn_facts_from_room_turns", project)
    assert fake.hub.claude_turn_facts("a-session", max_turns=9000) == {"records": 2000}
    assert called == [(2000, {"complete": False, "fork_at": 1})]
    assert sum(call[1] for call in fake.state.calls if call[0] == "turns") == 2000


@pytest.fixture
def real_hub(tmp_path, monkeypatch):
    from test_engine_program_summaries import W4EWorld
    from program_cards import ProgramCards
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=2)
    world.step()
    path = world.path
    world.close()
    hub = AppRoomHub(path, cards=ProgramCards(tmp_path / "cards", tmp_path / "locks"))
    yield hub
    hub.stop()


def test_real_store_one_reader_per_lap_and_zero_idle_fds(real_hub, monkeypatch):
    import inspect
    original = module.Store.reader
    calls = []

    def reader(path=None):
        assert any(frame.function == "_io" and frame.filename.endswith("app_room_hub.py") for frame in inspect.stack())
        calls.append(path)
        return original(path)

    monkeypatch.setattr(module.Store, "reader", reader)
    first = real_hub._lap()
    assert first.status == "ready", first.reasons
    assert len(calls) == 1
    assert not _engine_fds(real_hub.path)


def _engine_fds(path):
    result = []
    for fd in Path("/proc/self/fd").iterdir():
        try:
            if str(path) in str(fd.resolve()):
                result.append(fd.name)
        except OSError:
            pass
    return result


def test_real_mark_events_patch_ram_without_whole_kind_rescans(real_hub, monkeypatch):
    from engine.mark import MarkStore
    first = real_hub._lap()
    assert first.status == "ready", first.reasons
    owner = MarkStore.open(real_hub.path)
    try:
        owner.set_mark("program:[ap:P00000]", "star")
        receipt = owner.last_event_id
    finally:
        owner.close()
    calls = []
    original = MarkStore.get_mark

    def get_mark(self, *args, **kwargs):
        calls.append((args, kwargs))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MarkStore, "get_mark", get_mark)
    monkeypatch.setattr(MarkStore, "list_marks", lambda *a, **kw: pytest.fail("a non-tag event scanned a mark kind"))
    second = real_hub._lap()
    assert second.status == "ready", second.reasons
    assert second.cursor >= receipt
    assert "program:P00000" in second.marks["stars"].entries
    assert second.marks["stars"].revision != first.marks["stars"].revision
    assert calls == [(("program:[ap:P00000]", "star"), {"include_cleared": True})]
    assert not _engine_fds(real_hub.path)
