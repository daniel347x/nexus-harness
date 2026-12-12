"""W5-B.1 event and single-reader foundations, using real Store and MarkStore transactions."""
from __future__ import annotations

from contextlib import contextmanager
import json
import threading

import pytest

from engine.mark import MarkStore
from engine.mark.store import MARK_KINDS
from engine.store import Store, StoreError, WriteRefused

MARK_EVENTS = (
    "mark.changed", "mark.note_changed", "mark.view_changed", "mark.tag_def_changed", "mark.meta_changed",
)
PROGRAM = "program:[ap:W5BP01]"


@pytest.fixture
def marks(tmp_path):
    owner = MarkStore.open(tmp_path / "engine.sqlite3", clock=lambda: 1800000000.0)
    owner.admit_fresh()
    try:
        yield owner
    finally:
        owner.close()


def events(ms):
    return [dict(row) for row in ms._store.read("SELECT * FROM engine_events ORDER BY id")]


def test_event_vocabulary_has_one_mark_writer_and_is_record_only():
    from engine.store import EVENT_KINDS, MARK_EVENT_KINDS, WRITERS
    import oc_inbox_agent
    assert MARK_EVENT_KINDS == MARK_EVENTS
    assert MARK_KINDS == {"star", "keep", "showcase", "bookmark", "tag", "read", "name", "model"}
    for kind in MARK_EVENTS:
        assert EVENT_KINDS.count(kind) == 1
        assert WRITERS[kind] == ("mark",)
        assert kind in oc_inbox_agent.RECORD_ONLY
        assert oc_inbox_agent.render_journal({"event": kind, "at": 1800000000.0}) is None


def test_all_event_domains_preserve_subjects_and_non_colliding_fields(marks):
    marks.set_mark(PROGRAM, "star")
    marks.put_note("program", "[ap:W5BP01]", text="Dan's note")
    view = marks.open_view("node", "[ap:W5BP01]", render_spec={"node": "[ap:W5BP01]"})
    marks.put_tag_def("tag1", name="Useful", color="blue")
    marks.set_meta("view_roots_limit", "30")
    rows = events(marks)
    assert [row["kind"] for row in rows] == list(MARK_EVENTS)
    assert [row["subject"] for row in rows] == [
        f"star:{PROGRAM}", "program:[ap:W5BP01]", f"view:{view.view_id}", "tag_def:tag1", "meta:view_roots_limit",
    ]
    assert json.loads(rows[0]["body"]) == {
        "mark_kind": "star", "entity_id": PROGRAM, "action": "set",
    }
    assert json.loads(rows[1]["body"])["subject_kind"] == "program"
    assert json.loads(rows[2]["body"])["saved"] is False
    assert marks.last_event_id == rows[-1]["id"] == marks._store.last_tx_event_id
    with pytest.raises(WriteRefused):
        with marks._store.write("meta") as tx:
            tx.event("mark.changed", subject=f"star:{PROGRAM}")
    assert marks.last_event_id is None


def test_secondary_keep_clear_and_restore_emit_in_the_same_transaction(marks):
    marks.set_mark(PROGRAM, "star")
    marks.set_mark(PROGRAM, "keep")
    before = len(events(marks))
    marks.clear_mark(PROGRAM, "star")
    cleared = events(marks)[before:]
    assert [(r["subject"], json.loads(r["body"])["action"]) for r in cleared] == [
        (f"keep:{PROGRAM}", "clear"), (f"star:{PROGRAM}", "clear"),
    ]
    assert marks.last_event_id == cleared[-1]["id"]
    marks.set_mark(PROGRAM, "star")
    restored = events(marks)[before + 2:]
    assert [(r["subject"], json.loads(r["body"])["action"]) for r in restored] == [
        (f"keep:{PROGRAM}", "set"), (f"star:{PROGRAM}", "set"),
    ]
    assert marks.get_mark(PROGRAM, "keep") is not None


@pytest.mark.parametrize("operation", ["mark", "meta", "tag", "note", "delete_note", "clear", "forget", "batch"])
def test_zero_effect_no_ops_emit_no_events_and_reset_commit_id(marks, operation):
    if operation == "mark":
        marks.set_mark(PROGRAM, "star")
        act = lambda: marks.set_mark(PROGRAM, "star")
    elif operation == "meta":
        marks.set_meta("view_roots_limit", "30")
        act = lambda: marks.set_meta("view_roots_limit", "30")
    elif operation == "tag":
        marks.put_tag_def("tag1", name="Useful", color="blue")
        act = lambda: marks.put_tag_def("tag1", name="Useful", color="blue")
    elif operation == "note":
        marks.put_note("program", "[ap:W5BP01]", text="A note")
        act = lambda: marks.put_note("program", "[ap:W5BP01]", text="A note")
    elif operation == "delete_note":
        marks.put_note("program", "[ap:W5BP01]", text="A note")
        marks.delete_note("program", "[ap:W5BP01]")
        act = lambda: marks.delete_note("program", "[ap:W5BP01]")
    elif operation == "clear":
        marks.set_mark(PROGRAM, "star")
        marks.clear_mark(PROGRAM, "star")
        act = lambda: marks.clear_mark(PROGRAM, "star")
    elif operation == "forget":
        view = marks.open_view("node", "[ap:W5BP01]", render_spec={"node": "[ap:W5BP01]"})
        act = lambda: marks.forget_view(view.view_id)
    else:
        marks.set_mark(PROGRAM, "star")
        act = lambda: marks.batch(lambda ms: None)
    before = events(marks)
    act()
    assert events(marks) == before
    assert marks.last_event_id is None


def test_note_delete_and_view_save_forget_invalidate_exact_entities(marks):
    marks.put_note("program", "[ap:W5BP01]", text="A note")
    marks.delete_note("program", "[ap:W5BP01]")
    view = marks.open_view("node", "[ap:W5BP01]", render_spec={"node": "[ap:W5BP01]"})
    marks.save_view(view_id=view.view_id)
    marks.put_note("view_recent", view.view_id, text="A recent note")
    marks.forget_view(view.view_id, remove_recent=True)
    rows = events(marks)
    assert [(r["kind"], json.loads(r["body"])["action"]) for r in rows] == [
        ("mark.note_changed", "put"), ("mark.note_changed", "delete"), ("mark.view_changed", "open"),
        ("mark.view_changed", "save"), ("mark.note_changed", "put"), ("mark.note_changed", "delete"),
        ("mark.view_changed", "forget"),
    ]
    assert rows[-2]["subject"] == f"view_recent:{view.view_id}"
    assert json.loads(rows[-1]["body"])["saved"] is False


def test_tag_cascade_emits_assignment_events_and_a_repeated_delete_is_a_no_op(marks):
    marks.put_tag_def("tag1", name="Useful", color="blue")
    marks.set_mark(PROGRAM, "tag", value="tag1")
    marks.set_mark("program:[ap:W5BP02]", "tag", value="tag1")
    before = len(events(marks))
    assert marks.delete_tag_def("tag1") == 2
    rows = events(marks)[before:]
    assert rows[0]["kind"] == "mark.tag_def_changed"
    assert {r["subject"] for r in rows[1:]} == {
        f"tag:{PROGRAM}", "tag:program:[ap:W5BP02]",
    }
    assert marks.get_tag_def("tag1") is None
    assert marks.get_tag_def("tag1", include_cleared=True).cleared_at is not None
    before = events(marks)
    assert marks.delete_tag_def("tag1") == 0
    assert marks.last_event_id is None
    assert events(marks) == before


def test_tag_events_name_a_subject_cohort_not_an_individual_assignment_pk(marks):
    """Expose the contract seam: tag subjects omit value, while one subject can have several tag rows."""
    from engine.room import Room
    marks.set_mark(PROGRAM, "tag", value="tag1")
    marks.set_mark(PROGRAM, "tag", value="tag2")
    answer = Room(marks._store).changes(since=0, kinds=("mark.changed",))
    assert answer["ok"]
    assert [row["subject"] for row in answer["items"]] == [f"tag:{PROGRAM}", f"tag:{PROGRAM}"]
    assert all(set(row) == {"id", "at", "kind", "module", "program", "session", "subject"}
               for row in answer["items"])
    assert marks.get_mark(PROGRAM, "tag") is None
    assert {row.value for row in marks.list_marks("tag", subject=PROGRAM)} == {"tag1", "tag2"}


def test_batch_events_rollback_atomically_and_keep_return_shapes(marks):
    result = marks.batch(lambda ms: (ms.set_mark(PROGRAM, "star"), ms.set_meta("a", "b")))
    assert result[0].subject == PROGRAM and result[1] is None
    assert len(events(marks)) == 2
    assert marks.last_event_id == events(marks)[-1]["id"]
    before = events(marks)
    with pytest.raises(ValueError, match="Abort"):
        def fail(ms):
            ms.clear_mark(PROGRAM, "star")
            ms.set_meta("a", "c")
            raise ValueError("Abort this transaction")
        marks.batch(fail)
    assert events(marks) == before
    assert marks.last_event_id is None
    assert marks.get_mark(PROGRAM, "star") is not None
    assert marks.get_meta("a") == "b"


def test_store_last_event_is_exposed_only_after_outer_commit(marks):
    store = marks._store
    assert store.last_tx_event_id is None
    with store.write(("meta", "mark")) as root:
        first = root.event("session.changed", session="ses_w5b")
        assert store.last_tx_event_id is None
        with store.write("mark") as child:
            second = child.event("mark.changed", subject=f"star:{PROGRAM}")
            with store.write("mark") as grandchild:
                last = grandchild.event("mark.meta_changed", subject="meta:a")
        assert root._last_event_id == last
        assert first < second < last
        assert store.last_tx_event_id is None
    assert store.last_tx_event_id == last
    with pytest.raises(ValueError):
        with store.write("mark") as tx:
            tx.event("mark.changed", subject=f"star:{PROGRAM}")
            raise ValueError("Roll back")
    assert store.last_tx_event_id is None
    with store.write("mark"):
        pass
    assert store.last_tx_event_id is None


def test_failed_commit_never_exposes_uncommitted_event(marks, monkeypatch):
    store = marks._store
    marks.set_meta("a", "b")
    original = store._run
    def fail_commit(sql, *args, **kwargs):
        if sql == "COMMIT":
            raise StoreError("Commit failed")
        return original(sql, *args, **kwargs)
    monkeypatch.setattr(store, "_run", fail_commit)
    with pytest.raises(StoreError, match="Commit failed"):
        marks.set_meta("a", "c")
    assert marks.last_event_id is None
    assert marks.get_meta("a") == "b"


def test_mark_reader_shares_one_connection_and_omits_captured_blobs(marks):
    marks.put_note("program", "[ap:W5BP01]", text="A note", captured="Large captured body")
    with Store.reader(marks._store.path) as store:
        shared = MarkStore(store)
        assert shared._store is store and shared.last_event_id is None
        statements = []
        store.db.set_trace_callback(statements.append)
        with store.table_census():
            assert shared.is_migrated()
            assert shared.list_notes(include_captured=False)[0].captured is None
            assert shared.get_note("program", "[ap:W5BP01]", include_captured=False).captured is None
            assert shared.get_note("program", "[ap:W5BP01]").captured == "Large captured body"
        assert not any(sql.upper().startswith(("CREATE", "INSERT", "UPDATE", "PRAGMA")) for sql in statements)
    reader = MarkStore.reader(marks._store.path)
    try:
        assert reader.require_migrated()
    finally:
        reader.close()


def test_session_pins_event_id_is_thread_local_and_captured_before_close(marks, monkeypatch):
    from oc_pins import SessionPins
    path = marks._store.path
    original_open = Store.open
    monkeypatch.setattr(Store, "open", classmethod(lambda cls, unused=None: original_open(path)))
    pins = SessionPins()
    first_done, second_done = threading.Event(), threading.Event()
    result, errors = {}, []
    def first():
        try:
            assert pins.set("program:W5BP01") is True
            result["first"] = pins.last_event_id
            first_done.set()
            assert second_done.wait(5)
            result["first_after"] = pins.last_event_id
        except BaseException as error:
            errors.append(error)
            first_done.set()
    def second():
        try:
            assert first_done.wait(5)
            pins.set("program:W5BP02")
            result["second"] = pins.last_event_id
            pins.set("program:W5BP02")
            result["second_no_op"] = pins.last_event_id
        except BaseException as error:
            errors.append(error)
        finally:
            second_done.set()
    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors, errors
    assert all(not thread.is_alive() for thread in threads)
    assert result["second"] > result["first"] > 0
    assert result["first_after"] == result["first"]
    assert result["second_no_op"] is None
    assert pins.last_event_id is None


@pytest.mark.parametrize("operation", ["set", "mark", "apply_batch", "remove_many", "restore"])
def test_pin_mutators_preserve_results_and_capture_their_own_commit(marks, operation):
    from oc_pins import SessionPins
    pins = SessionPins(store=marks._store, clock=marks._clock)
    key = "program:W5BP01"
    pins.set(key)
    if operation == "set":
        result = pins.set("program:W5BP02")
        assert result is True
    elif operation == "mark":
        assert pins.mark(key, "keep") is True
    elif operation == "apply_batch":
        result = pins.apply_batch([(key, pins._mark_change(key, "keep"))])
        assert result["published"] is True and result["outcomes"][0][0] == key
    elif operation == "remove_many":
        assert pins.remove_many([key]) == {key: {"pinned_at": 1800000000.0}}
    else:
        pins.remove_many([key])
        assert pins.restore({key: {"pinned_at": 123.0}}) == {key: {"pinned_at": 123.0}}
    assert pins.last_event_id == marks._store.last_tx_event_id == events(marks)[-1]["id"]


def test_programs_seals_share_the_readers_single_wal_snapshot(tmp_path, monkeypatch):
    from engine.meta.feeds import WorkflowyRecords
    from test_engine_program_summaries import W4EWorld
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=1)
    try:
        world.room.meta.feeds["records"] = WorkflowyRecords()
        store = world.room.store
        calls, statements = [], []
        original = world.room.meta._seals
        def witnessed(handles=None, *, store=None):
            calls.append((handles, store, store.db.in_transaction))
            return original(handles=handles, store=store)
        monkeypatch.setattr(world.room.meta, "_seals", witnessed)
        def forbidden(*args, **kwargs):
            raise AssertionError("A second reader was opened")
        monkeypatch.setattr(Store, "reader", forbidden)
        store.db.set_trace_callback(statements.append)
        answer = world.room.programs(handles=world.handles[:1], include_sealed=True)
        assert answer["ok"], answer
        assert calls == [(world.handles[:1], store, True)]
        seal_reads = [(i, sql) for i, sql in enumerate(statements)
                      if "SELECT program, body FROM prog_records" in sql]
        assert len(seal_reads) == 1
        at, sql = seal_reads[0]
        assert "program IN (" in sql and world.handles[0] in sql and world.handles[1] not in sql
        assert any(s.startswith("BEGIN") for s in statements[:at])
        assert "COMMIT" in statements[at + 1:]
    finally:
        world.close()


def test_latest_seals_handle_filter_threads_through_every_layer(marks):
    from engine.prog import ProgRecords
    from engine.meta import Meta
    from engine.meta.feeds import WorkflowyRecords
    import oc_seal_ledger
    ProgRecords.ensure(marks._store)
    records = ProgRecords(marks._store)
    records.mark_migrated(at=1800000000.0)
    for core in ("W5BP01", "W5BP02"):
        oc_seal_ledger.append(core, 1800000000000, None, "backfill", store=marks._store)
    meta = Meta(marks._store, feeds={"records": WorkflowyRecords()})
    assert set(meta._seals(handles=["[ap:W5BP01]"], store=marks._store)) == {"W5BP01"}
    assert meta._seals(handles=[], store=marks._store) == {}
    assert set(oc_seal_ledger.latest(store=marks._store)) == {"W5BP01", "W5BP02"}


def test_coverage_reads_only_the_registered_feed_cursors(marks, monkeypatch):
    from engine.meta import FEEDS, Meta, index
    index.ensure(marks._store)
    with marks._store.write("meta") as tx:
        for feed in (*FEEDS, "closes.fixture", index.IDENTITY):
            index.set_cursor(tx, feed, "1", now=1800000000.0)
    assert set(index.cursors(marks._store, feeds=FEEDS)) == set(FEEDS)
    assert index.cursors(marks._store, feeds=[]) == {}
    observed = []
    original = index.cursors
    def scoped(store, feeds=None):
        observed.append(feeds)
        return original(store, feeds=feeds)
    monkeypatch.setattr(index, "cursors", scoped)
    assert set(Meta(marks._store)._coverage()) == set(FEEDS)
    assert observed == [FEEDS]


def test_session_cohort_scopes_conductor_tenures(tmp_path, monkeypatch):
    from engine.meta import index
    from test_engine_program_summaries import W4EWorld
    world = W4EWorld(tmp_path, monkeypatch, programs=3, members=1)
    try:
        observed = []
        original = index.tenures_by_program
        def scoped(store, programs=None):
            observed.append(set(programs) if programs is not None else None)
            return original(store, programs=programs)
        monkeypatch.setattr(index, "tenures_by_program", scoped)
        sid = world.ids[0]
        row = index.session(world.room.store, sid)
        assert sid in world.room.meta.sessions([sid])
        assert observed == [{row["program"]}]
        assert index.tenures_by_program(world.room.store, programs=[]) == {}
        statements = []
        world.room.store.db.set_trace_callback(statements.append)
        scoped(world.room.store, [row["program"]])
        queries = [s for s in statements if "SELECT * FROM seats_tenures" in s]
        assert len(queries) == 1 and "scope IN (" in queries[0]
        assert "scope LIKE" not in queries[0]
    finally:
        world.close()


def test_room_session_uses_one_read_only_table_census(tmp_path, monkeypatch):
    from test_engine_program_summaries import W4EWorld
    world = W4EWorld(tmp_path, monkeypatch, programs=1, members=1)
    try:
        statements = []
        world.room.store.db.set_trace_callback(statements.append)
        world.room.session(world.ids[0], index_only=True)
        catalog = [sql for sql in statements if "sqlite_master" in sql]
        assert len(catalog) == 1, catalog
        assert not any(sql.startswith(("BEGIN", "INSERT", "UPDATE", "CREATE")) for sql in statements)
    finally:
        world.close()


@pytest.mark.parametrize("write", [False, True])
def test_open_meta_fails_closed_without_a_memory_substitution(monkeypatch, write):
    # The suite's autouse fixture replaces oc_meta.open_meta. Load this owner independently;
    # every actual Store opener is replaced below, so this test cannot touch live state.
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("w5b1_oc_meta", Path(__file__).with_name("oc_meta.py"))
    oc_meta = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oc_meta)
    def unavailable(*args, **kwargs):
        raise StoreError("The engine is unavailable")
    def forbidden(*args, **kwargs):
        pytest.fail("An unavailable live store was replaced with memory")
    monkeypatch.setattr(Store, "reader", unavailable)
    monkeypatch.setattr(Store, "open", unavailable)
    monkeypatch.setattr(Store, "memory", forbidden)
    with pytest.raises(StoreError, match="unavailable"):
        oc_meta.open_meta(write=write)


def test_join_scoped_cursors_keep_typed_singletons_without_reading_other_feeds():
    """The W5-B scope predicate must retain Train 2's requested singleton projections."""
    from engine.meta import index
    with Store.memory() as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.set_cursor(tx, "opencode", "first", now=1800000000.0)
            index.set_cursor(tx, "claude", "second", now=1800000000.0)
            index.set_cursor(tx, "holds", '{"held": true}', now=1800000000.0)
            index.set_cursor(tx, "seatbases", '{"base": "one"}', now=1800000000.0)
        trace = []
        store.db.set_trace_callback(trace.append)
        scoped = index.cursors(store, feeds=("opencode", "holds"))
        store.db.set_trace_callback(None)
        assert set(scoped) == {"opencode", "holds"}
        assert scoped["opencode"]["cursor"] == "first"
        assert scoped["holds"]["cursor"] == '{"held": true}'
        assert all("WHERE feed IN" in sql for sql in trace if "SELECT * FROM meta_cursors" in sql)
        assert set(index.cursors(store)) >= {"opencode", "claude", "holds", "seatbases"}
        assert index.cursors(store, feeds=()) == {}


def test_join_pause_snapshot_keeps_all_programs_and_explicit_cohort_calls(monkeypatch):
    from types import SimpleNamespace
    import oc_meta
    import program_cards
    def forbidden():
        pytest.fail("A snapshot pause projection opened Meta.")
    monkeypatch.setattr(oc_meta, "open_meta", forbidden)
    first = {"in_force": True, "why": "A typed pause."}
    second = {"in_force": True, "why": "Another typed pause."}
    shot = SimpleNamespace(pauses_by_program={"[ap:AAA111]": first, "[ap:BBB222]": second})
    assert program_cards.pauses(snapshot=shot, now=1800000000.0) == {"AAA111": first, "BBB222": second}
    assert program_cards.pauses(["AAA111"], snapshot=shot) == {"AAA111": first}
    assert program_cards.pauses([], snapshot=shot) == {}


def test_join_session_evidence_reads_identity_from_the_typed_singleton():
    from engine.meta import index
    from engine.room import Room
    with Store.memory() as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.set_cursor(tx, index.IDENTITY, "joined index identity", now=1800000000.0)
        expected = index.index_meta(store)["index_identity"]
        assert expected == "joined index identity"
        answer = Room(store).session_evidence([])
        assert answer["ok"] and answer["data"]["identity"] == expected
        assert answer["data"]["rows"] == {}
        assert Room(store).keeper()["data"]["store_identity"] == expected
