"""W5-B.1: exercise the single reader boundary, not the retired follower mechanisms."""
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
import http.client
from http.server import ThreadingHTTPServer
import json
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

    def reader(path, *, raise_on_stale=False):
        assert raise_on_stale, "Hub reads must enforce breaking reader floors"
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


def test_cold_start_drains_every_page_beyond_two_thousand_rows(fake, monkeypatch):
    pages = []
    def sessions(room, *, limit, cursor=None, **kwargs):
        pages.append((limit, cursor))
        start = int(cursor or 0)
        end = min(start + limit, 4501)
        return answer([{"id": f"ses_{i}", "backend": "opencode"} for i in range(start, end)],
                      more=end < 4501, cursor=str(end) if end < 4501 else None)
    monkeypatch.setattr(module.Room, "sessions", sessions)
    shot = fake.hub._lap()
    assert shot.status == "ready" and len(shot.sessions_by_id) == 4501
    assert pages == [(2000, None), (2000, "2000"), (2000, "4000")]
    assert len(fake.opened) == 1 and fake.opened[0].closed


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


def test_primary_holder_catches_event_free_standing_bindings_in_the_same_lap(fake):
    assert fake.hub._lap().primary_holder["session"] == "ses_primary"
    fake.state.holder = "ses_successor"
    shot = fake.hub._lap()
    assert shot.status == "ready" and shot.primary_holder["session"] == "ses_successor"
    assert len(fake.opened) == 2 and all(store.closed for store in fake.opened)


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
    monkeypatch.setattr(fake.hub, "start", lambda: fake.hub._publish(
        HubSnapshot(as_of=2, reasons=("the engine is still unreadable",))))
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
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore
    from program_cards import ProgramCards
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=2)
    world.step()
    CardsStore(world.store)
    ReportsStore(world.store)
    with world.store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', '1.0')")
    path = world.path
    world.close()
    hub = AppRoomHub(path, cards=ProgramCards(tmp_path / "cards", tmp_path / "locks"))
    yield hub
    hub.stop()


def test_real_store_one_reader_per_lap_and_zero_idle_fds(real_hub, monkeypatch):
    import inspect
    original = module.Store.reader
    calls = []

    def reader(path=None, *, raise_on_stale=False):
        assert raise_on_stale, "Hub reads must enforce breaking reader floors"
        assert any(frame.function == "_io" and frame.filename.endswith("app_room_hub.py") for frame in inspect.stack())
        calls.append(path)
        return original(path, raise_on_stale=raise_on_stale)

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


def test_backend_coverage_transition_reprojects_only_affected_cached_ids(real_hub):
    from engine.store import Store
    from engine.meta import index
    first = real_hub._lap()
    assert first.status == "ready"
    ids = [sid for sid, row in first.sessions_by_id.items() if row["backend"] == "opencode"]
    with Store.open(real_hub.path) as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.set_silent(tx, "opencode", "a backend outage without a session event", now=real_hub.clock())
    second = real_hub._lap()
    assert second.status == "ready", second.reasons
    assert second.cursor == first.cursor
    assert second.coverage["opencode"] == "silent"
    assert all(second.sessions_by_id[sid]["state"] == "unknown" for sid in ids)


@contextmanager
def http_hub(hub):
    """The real HTTP entry point and mark/pin routes with inert unrelated services."""
    import server
    import marks
    from oc_pins import SessionPins
    from seal_queue import SealQueue
    module.set_hub(hub)
    class Handler(server.Handler):
        def log_message(self, *args):
            pass
        def _claude_origin(self, **kwargs):
            pass
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.session_pins = SessionPins()
    httpd.marks = marks.Registry({"stars": marks.StarsKind(httpd.session_pins)})
    httpd.seal_queue = SealQueue()
    httpd.program_card_snapshot = SimpleNamespace(refresh=lambda **kw: None,
                                                  forgettable=lambda: ["P00000"])
    worker = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
    worker.start()

    def request(path, method="GET", data=None):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
        try:
            conn.request(method, path, body=json.dumps(data).encode() if data is not None else None,
                         headers={"Content-Type": "application/json"} if data is not None else {})
            res = conn.getresponse()
            return res.status, json.loads(res.read()), dict(res.getheaders())
        finally:
            conn.close()
    try:
        yield httpd, request
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(3)


@pytest.mark.parametrize("error_type", [HubRefreshTimeout, HubUnavailableError])
@pytest.mark.parametrize("route,payload", [
    ("/api/pins", {"schemaVersion": 1, "key": "program:P00000", "pinned": True}),
    ("/api/marks/bookmarks", {"schemaVersion": 1, "set": {"program:P00000": {}}}),
    ("/api/program-seal", {"schemaVersion": 1, "action": "seal", "via": "app:desktop", "items": [{"core": "P00000"}]}),
])
def test_real_http_postcommit_failure_is_503_with_commit_receipt(real_hub, monkeypatch, error_type, route, payload):
    from engine.mark import MarkStore
    from engine.store import Store
    assert real_hub._lap().status == "ready"
    seen = []

    def fail(event_id, timeout=2.0):
        assert event_id is not None
        seen.append(event_id)
        raise error_type("the committed event is not yet visible", committed_event_id=event_id)

    monkeypatch.setattr(real_hub, "refresh_domain_sync", fail)
    with http_hub(real_hub) as (httpd, request):
        code, result, headers = request(route, "POST", payload)
        assert code == 503, result
        assert result["ok"] is False and result["committed"] is True and result["snapshot_fresh"] is False
        assert result["error"] == error_type.code and result["committed_event_id"] == seen[-1]
        assert headers["Cache-Control"] == "no-store"
    with Store.reader(real_hub.path) as store:
        if route == "/api/program-seal":
            from engine.prog import ProgRecords
            assert ProgRecords.seal_queue_status(store)["entries"]
        else:
            kind = "star" if route == "/api/pins" else "bookmark"
            assert MarkStore(store).get_mark("program:[ap:P00000]", kind) is not None


def test_http_mark_and_pin_lists_have_zero_reader_opens_outside_hub(real_hub, monkeypatch):
    import inspect
    assert real_hub._lap().status == "ready"
    original = module.Store.reader
    calls = []

    def reader(path=None, *, raise_on_stale=False):
        assert raise_on_stale, "Hub reads must enforce breaking reader floors"
        callers = inspect.stack()
        assert any(frame.filename.endswith("app_room_hub.py") and frame.function == "_io" for frame in callers)
        calls.append(path)
        return original(path, raise_on_stale=raise_on_stale)

    monkeypatch.setattr(module.Store, "reader", reader)
    with http_hub(real_hub) as (httpd, request):
        for kind in ("stars", "showcase", "bookmarks", "session-notes", "model-choices", "item-tags", "view-saved"):
            code, reply, headers = request("/api/marks/" + kind)
            assert code == 200, (kind, reply)
        code, reply, headers = request("/api/pins")
        assert code == 200 and "pins" in reply
    assert calls == []
    assert not _engine_fds(real_hub.path)


def test_normal_http_reader_families_share_the_hub_boundary(real_hub, tmp_path, monkeypatch):
    import inspect
    import pane_program_cards
    from test_w4e_opencode_claude_followers import _claude_follower, _scratch_settings, _universe
    from test_w1e2_unknown_outage import NativeSources, native_row
    from opencode_programs import OpenCodeNativeObserver
    assert real_hub._lap().status == "ready"
    module.set_hub(real_hub)
    settings = _scratch_settings(tmp_path, monkeypatch)
    facade, host_observer = _claude_follower(settings)
    from claude_launch import SessionNames
    facade.names = SessionNames()
    host_observer.request_view("all")
    host_observer.follow()
    sid = next(sid for sid in real_hub.snapshot().sessions_by_id if sid.startswith("ses_"))
    native = OpenCodeNativeObserver(request=NativeSources([native_row(sid, core="P00000")]),
                                    hub=real_hub, universe_state=_universe(settings))
    native._follow_once()
    original_program = module.Meta.program
    def program(meta, handle, **kwargs):
        if kwargs.get("shape"):
            return SimpleNamespace(shape={"schemaVersion": 1, "program": handle})
        return original_program(meta, handle, **kwargs)
    monkeypatch.setattr(module.Meta, "program", program)
    monkeypatch.setattr(module.Room, "turns", lambda *a, **kw: answer(
        [{"message_id": "one", "role": "assistant", "ts": 1}], data={"session": "fixture"}))
    original = module.Store.reader
    calls = []
    def reader(*args, **kwargs):
        assert any(frame.function == "_io" and frame.filename.endswith("app_room_hub.py")
                   for frame in inspect.stack()), "an HTTP route opened a reader outside AppRoomHub"
        calls.append(args)
        return original(*args, **kwargs)
    monkeypatch.setattr(module.Store, "reader", reader)
    builder = pane_program_cards.SnapshotBuilder(real_hub.cards, _universe(settings).pins, _universe(settings)).start()
    builder.refresh(wait=True)
    try:
        with http_hub(real_hub) as (httpd, request):
            httpd.claude_reader = facade
            httpd.opencode_programs = native
            httpd.program_card_snapshot = builder
            routes = [
                "/api/cards?ids=" + sid, "/api/claude/sessions?view=all",
                "/api/claude/turns?uuid=11111111-2222-4333-8444-555555555555",
                "/api/claude/launch-defaults", "/api/opencode/programs?view=all",
                "/api/opencode/activity", "/api/program-shape?program=P00000",
                "/api/program-cards", "/api/program-cards/progress?cores=P00000", "/api/program-seal",
            ]
            for route in routes:
                code, reply, headers = request(route)
                assert code == 200, (route, code, reply)
        assert len(calls) >= 2
    finally:
        builder.close()
        host_observer.close()
        native.close()
        real_hub.stop()
    assert not _engine_fds(real_hub.path)


def test_boom_protocol_reads_metadata_under_lock_and_blobs_after_close(fake, tmp_path, monkeypatch):
    import engine.room
    @contextmanager
    def snapshot(store):
        store.in_snapshot = True
        try:
            yield store
        finally:
            store.in_snapshot = False
    monkeypatch.setattr(MemoryReader, "read_snapshot", snapshot)
    body = tmp_path / "standing.md"
    body.write_text("A verified standing account.\n")
    import hashlib
    digest = hashlib.sha256(body.read_bytes()).hexdigest()
    def boom(room, handle, **kwargs):
        assert fake.hub._in_hub_io.active
        return answer(data={"program_uuid": "a-program", "account": {
            "body_path": str(body), "body_sha256": digest, "published_run_id": "standing"}, "runs": []})
    monkeypatch.setattr(module.Room, "boom", boom, raising=False)
    monkeypatch.setattr(module.Room, "program", lambda *a, **k: answer(data={"program": "ABC123"}), raising=False)
    monkeypatch.setattr(module.Room, "boom_run", lambda *a, **k: answer(data={"run_id": "one"}), raising=False)
    def meta(store, handle, key):
        assert fake.hub._in_hub_io.active and store.in_snapshot
        return {"is_standing": True, "body_path": str(body), "body_sha256": digest}
    monkeypatch.setattr(module.Boom, "read_account_meta", meta)
    monkeypatch.setattr(module.Boom, "is_migrated", lambda store: True)
    original = Path.read_bytes
    def read_bytes(path):
        assert not fake.hub._in_hub_io.active and fake.opened[-1].closed
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    def questions(program):
        assert not fake.hub._in_hub_io.active and fake.opened[-1].closed
        return [{"key": "a-question"}]
    monkeypatch.setattr(engine.room, "_read_permanent_questions", questions)
    assert fake.hub.boom_migrated() is True
    res, page = fake.hub.boom_program("ABC123")
    assert res["data"]["body"] == "A verified standing account.\n" and page["data"]["program"] == "ABC123"
    assert fake.hub.boom_questions("ABC123")["data"]["questions"] == [{"key": "a-question"}]
    assert fake.hub.boom_run("one")["data"]["run_id"] == "one"
    assert fake.hub.boom_answer_meta("ABC123", "standing")["body_path"] == str(body)
    assert all(store.closed for store in fake.opened)


@pytest.mark.parametrize("code", ["boom_answer_not_found", "ambiguous_boom_answer_key"])
def test_boom_metadata_preserves_typed_errors_and_closes_the_reader(fake, monkeypatch, code):
    from engine.prog.boom import BoomAnswerError
    def refused(store, handle, key):
        raise BoomAnswerError(code, "The indexed answer lookup refused.")
    monkeypatch.setattr(module.Boom, "read_account_meta", refused)
    with pytest.raises(BoomAnswerError) as caught:
        fake.hub.boom_answer_meta("ABC123", "missing")
    assert caught.value.code == code
    assert fake.opened[-1].closed and not fake.hub._in_hub_io.active


def test_view_context_caps_sessions_and_tenures_at_the_named_boundary(fake, monkeypatch):
    rows = {f"ses_{n}": {"id": f"ses_{n}", "program": "[ap:ABC123]"} for n in range(700)}
    fake.hub._publish(HubSnapshot(status="ready", reasons=(), sessions_by_id=rows,
                                  programs_by_handle={"[ap:ABC123]": {"name": "A program"}}))
    monkeypatch.setattr(module.Room, "tenures", lambda room, *, scope, limit, **kw: answer(
        [{"session": f"ses_{n}", "number": n} for n in range(limit)], more=True, cursor="more"), raising=False)
    result = fake.hub.view_root_context("[ap:ABC123]", max_sessions=900, max_tenures=900)
    assert len(result["sessions"]) == len(result["tenures"]) == 500
    assert len(fake.opened) == 1 and fake.opened[0].closed


def test_shape_http_statuses_keep_200_404_413_and_unavailable_503(fake, monkeypatch):
    from engine.meta import NoSuchProgram
    class Meta:
        def __init__(self, store):
            pass
        def program(self, handle, **kwargs):
            assert fake.hub._in_hub_io.active
            if handle == "[ap:MISSED]":
                raise NoSuchProgram(handle)
            return SimpleNamespace(shape={"text": "x" * (1024 * 1024 + 1) if handle == "[ap:TOOBIG]" else "A shape"})
    monkeypatch.setattr(module, "Meta", Meta)
    with http_hub(fake.hub) as (httpd, request):
        assert request("/api/program-shape?program=ABC123")[0] == 200
        assert request("/api/program-shape?program=MISSED")[0] == 404
        assert request("/api/program-shape?program=TOOBIG")[0] == 413
        def unreadable(*args, **kwargs):
            raise OSError("the engine cannot be read")
        monkeypatch.setattr(module.Store, "reader", unreadable)
        assert request("/api/program-shape?program=ABC123")[0] == 503
    assert all(store.closed for store in fake.opened)


def test_retained_stars_named_read_preserves_the_undo_entry(real_hub):
    from engine.mark import MarkStore
    owner = MarkStore.open(real_hub.path)
    try:
        row = owner.set_mark("program:[ap:P00000]", "star")
        owner.set_mark("program:[ap:P00000]", "keep")
        owner.clear_mark("program:[ap:P00000]", "star", retain=True)
    finally:
        owner.close()
    assert real_hub.retained_program_stars(["P00000"]) == {
        "program:P00000": {"pinned_at": row.set_at, "mark": "keep"}}
    assert not _engine_fds(real_hub.path)


def test_real_shape_and_single_program_seals_never_open_a_nested_reader(real_hub, monkeypatch):
    import inspect
    assert real_hub._lap().status == "ready"
    original = module.Store.reader
    calls, outside = [], []
    def reader(*args, **kwargs):
        # An external helper's Store.reader call can occur underneath _io on
        # the stack too. Its immediate caller, not merely an ancestor, must be
        # the Hub's sole opener.
        caller = inspect.stack()[1]
        calls.append(args)
        if caller.function != "_io" or not caller.filename.endswith("app_room_hub.py"):
            outside.append((caller.filename, caller.function))
        return original(*args, **kwargs)
    monkeypatch.setattr(module.Store, "reader", reader)
    shape = real_hub.program_shape("P00000")
    assert isinstance(shape, dict)
    assert outside == [] and len(calls) == 1 and not _engine_fds(real_hub.path)


def test_nested_reader_trace_detects_the_pre_fix_unbound_records_port(real_hub, monkeypatch):
    import inspect
    import engine.meta.feeds
    original_production = engine.meta.feeds.production
    monkeypatch.setattr(engine.meta.feeds, "production", lambda **kwargs: original_production())
    original = module.Store.reader
    outside = []
    def reader(*args, **kwargs):
        caller = inspect.stack()[1]
        if caller.function != "_io" or not caller.filename.endswith("app_room_hub.py"):
            outside.append((caller.filename, caller.function))
        return original(*args, **kwargs)
    monkeypatch.setattr(module.Store, "reader", reader)
    assert isinstance(real_hub.program_shape("P00000"), dict)
    assert outside and any("oc_seal_ledger.py" in path for path, fn in outside)
