"""W5-B.5a acceptance: canonical Room/Meta/V2 data, using private real SQLite stores and inert source ports."""
from __future__ import annotations

from copy import deepcopy
import inspect
import json
import time

import pytest

import program_cards
import session_card
from engine.mark import MarkStore
from engine.mark.schema import SCHEMA, ensure as ensure_marks
from engine.mark.store import CAPTURE_META_KEYS, CAPTURE_META_MAX_BYTES, backfill_capture_meta, read_note_versions
from engine.meta import Meta, _row_of, index, program_data, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.meta.opencode import Observation, card_of, observe
from engine.room import Room, _cursor
from engine.store import Store, WriteRefused
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
from test_engine_program_summaries import W4EWorld, set_scheduled_wait

P = "[ap:B5AP01]"
SID = "ses_b5afixture"
NOTE_ID = SID + "@msg_fixture"
DISPLAY_KEYS = {"cwd", "actual_model", "actual_effort", "workflowy_ready", "quota_halt"}
CARD_KEYS = {"state", "at", "text", "owed", "resumed_at", "seal_request", "purpose", "progress"}


def authored(state=None, *, progress="Working on the shared boundary.", purpose="One schema and one API."):
    card = {"purpose": {"text": purpose, "at": T0 - 100},
            "progress": {"text": progress, "at": T0 - 20}, "owed": {"items": []}}
    if state:
        card["result"] = {"state": state, "at": T0 - 10, "text": "The authored result."}
    return card


@pytest.mark.parametrize("lifecycle,pause,live,legs,state,wait,quick,expected", [
    ({"sealed": "completed"}, {"unknown": "unread"}, True, True, "halted", {}, "running", "sealed"),
    ({}, {"unknown": "unread", "in_force": True}, True, True, "done", {}, "running", "UNKNOWN"),
    ({}, {"in_force": True}, True, True, "done", {}, "running", "paused"),
    ({"seal_requested": {"fulfilled": False}}, None, True, True, "done", {}, "halted", "running"),
    ({}, None, False, True, "done", {}, "running", "done"),
    ({}, None, None, True, "halted", {}, "running", "halted"),
    ({"seal_requested": {"fulfilled": False}}, None, False, True, None, None, "running", "waiting"),
    ({"seal_requested": {"fulfilled": False}}, None, None, True, "running", None, "running", "waiting"),
    ({}, None, False, True, "running", {"overdue": False}, "done", "waiting"),
    ({}, None, False, True, None, {"overdue": True}, None, "running"),
    ({}, None, False, True, None, None, None, "running"),
    ({}, None, None, False, "running", None, "halted", "running"),
    ({}, None, False, False, None, None, "seeded", "running"),
    ({}, None, False, False, None, None, "running", "running"),
    ({}, None, False, False, None, None, "halted", "halted"),
    ({}, None, False, False, None, None, "done", "done"),
    ({}, None, None, False, None, None, None, "UNKNOWN"),
    ({"seal_requested": {"fulfilled": True}}, None, False, False, None, None, None, "UNKNOWN"),
])
def test_eleven_row_status_precedence(lifecycle, pause, live, legs, state, wait, quick, expected):
    card = rules.card_records(authored(state)) if state else None
    assert rules.program_status(lifecycle, turn_live=live, open_legs=legs, card=card,
                                scheduled_wait=wait, quick_state=quick, pause=pause) == expected
    assert "open_work" not in inspect.signature(rules.program_status).parameters


@pytest.mark.parametrize("live", [False, None, True])
def test_idle_terminal_and_seal_request_with_stale_leg_on_sqlite(live):
    card = make_card1(SID, phase="running" if live is True else "unknown" if live is None else "done", program=P)
    store = make_meta_store(sessions=[card], programs=[{
        "handle": P, "kind": "full", "records": {"card": rules.card_records(authored("done"))}}])
    try:
        with store.write("meta") as tx:
            index.put_leg(tx, {"socket": "[ap:B5AS01]", "program": P, "status": "running",
                               "started_at": T0 - 100, "worker": SID, "read_at": T0})
        meta = Meta(store, feeds={"records": MemoryRecords()}, clock=lambda: T0)
        view = meta.program(P, index_only=True)
        assert len(view.running) == 1
        assert view.status == ("running" if live is True else "done")
        row = index.program(store, P)
        raw = authored()
        raw["seal_request"] = {"at": T0 - 5, "why": "Please seal.", "by": "Conductor"}
        with store.write("meta") as tx:
            index.put_program(tx, {**row, "records": {"card": rules.card_records(raw)}})
        view = meta.program(P, index_only=True)
        assert view.lifecycle["seal_requested"]["fulfilled"] is False
        assert view.status == ("running" if live is True else "waiting")
        assert program_data(view)["card_summary"]["source"] == "progress"
    finally:
        store.close()


def test_scheduled_wait_and_pause_underlying_share_predicate(tmp_path, monkeypatch):
    world = W4EWorld(tmp_path, monkeypatch, programs=1, members=1, phase="done")
    try:
        handle = world.handles[0]
        raw = authored("running")
        world.patch_program(handle, records={"card": rules.card_records(raw)})
        set_scheduled_wait(world, handle, T0 + 100)
        # A stale leg must not hide an active typed wait.
        with world.store.write("meta") as tx:
            index.put_leg(tx, {"socket": "[ap:STALE5]", "program": handle, "status": "running",
                               "started_at": T0 - 100, "read_at": T0})
        view = world.meta.program(handle, index_only=True)
        assert view.status == "waiting" and len(view.running) == 1
        pause = {"paused_at": "2027-01-15T07:59:59Z", "by": "dan", "why": "Hold.",
                 "via": "fixture", "ref": None, "unpaused_at": None}
        from datetime import datetime, timezone
        pause["paused_at"] = datetime.fromtimestamp(T0 - 1, timezone.utc).isoformat()
        world.patch_program(handle, records={"card": rules.card_records(raw), "pause": pause})
        view = world.meta.program(handle, index_only=True)
        assert view.status == "paused" and view.pause["underlying"] == "waiting"
    finally:
        world.close()


@pytest.mark.parametrize("status,lifecycle,expected", [
    ("waiting", None, "running"),
    ("waiting", {"seal_requested": {"fulfilled": False}}, "needs_you"),
    ("waiting", {"seal_requested": {"fulfilled": True}}, "running"),
])
def test_surface_waiting_is_one_string(status, lifecycle, expected):
    for given in (status, {"status": status, "lifecycle": lifecycle, "scheduled_wait": {"overdue": False}}):
        actual = program_cards.surface_group(given, lifecycle=lifecycle)
        assert actual == expected and isinstance(actual, str)
    assert program_cards.surface_group("waiting", owed=["Dan: Try it."]) == "needs_you"


@pytest.mark.parametrize("live,mark,owed,expected,reason", [
    (False, None, [], "needs_you", "seal requested · awaiting seal"),
    (None, None, [], "needs_you", "seal requested · awaiting seal"),
    (True, None, [], "running", "no result yet"),
    (False, "keep", [], "needs_you", "kept"),
    (False, None, ["Dan: Try it."], "needs_you", "owed"),
])
def test_group_idle_seal_request_respects_liveness_and_obligations(live, mark, owed, expected, reason):
    card = authored()
    card["owed"]["items"] = owed
    lifecycle = {"sealed": None, "seal_requested": {"fulfilled": False}}
    assert program_cards.group(card, live=live, quiet_since=T0 - 10000, sealed=lifecycle,
                               mark=mark, pause=None) == (expected, reason)
    done = authored("done")
    assert program_cards.group(done, live=False, quiet_since=None, sealed=lifecycle, mark=None,
                               pause=None) == ("forgettable", "done; seal requested")


@pytest.mark.parametrize("part,value", [
    ("purpose", {"text": "  Useful \n purpose. ", "at": 1}),
    ("progress", {"text": "Old line\n\n Latest \t progress. \n", "at": 2}),
    ("owed", {"items": ["Dan: Try it."]}),
    ("seal_request", {"at": 3}),
    ("resumed_at", 4),
])
def test_card_records_without_result_keeps_eight_keys(part, value):
    reading = rules.card_records({part: value})
    assert set(reading) == CARD_KEYS
    assert reading["state"] is None and reading["at"] is None and reading["text"] == ""
    if part == "purpose":
        assert reading["purpose"] == {"text": "Useful purpose.", "at": 1}
    if part == "progress":
        assert reading["progress"] == {"text": "Latest progress.", "at": 2}
    assert rules.card_records({"owed": {"items": []}}) is None
    assert rules.card_records({"purpose": {"text": " \n "}}) is None
    assert rules.card_records(None) is None


@pytest.mark.parametrize("status,source", [
    ("done", "result"), ("halted", "result"), ("sealed", "result"),
    ("running", "progress"), ("waiting", "progress"), ("paused", "progress"), ("UNKNOWN", "progress"),
])
def test_card_summary_order_bound_and_superseded_result(status, source):
    reading = rules.card_records(authored("done"))
    original = deepcopy(reading)
    summary = rules.card_summary(reading, status=status)
    assert summary == {"text": reading["text"] if source == "result" else reading[source]["text"],
                       "source": source, "at": T0 - 10 if source == "result" else T0 - 20}
    assert reading == original
    reading["resumed_at"] = T0
    assert rules.card_summary(reading, status=status)["source"] == "progress"
    reading["progress"] = {"text": " \n\t ", "at": 0}
    assert rules.card_summary(reading, status=status)["source"] == "purpose"
    reading["purpose"] = {"text": "  " + "界" * 250 + "\nwords", "at": 5}
    summary = rules.card_summary(reading, status=status)
    assert len(summary["text"]) <= 200 and summary["text"].endswith("…") and "\n" not in summary["text"]
    reading["purpose"] = None
    assert rules.card_summary(reading, status=status) is None
    assert rules.card_summary(None, status=status) is None


@pytest.mark.exclusive
def test_first_step_v2_refreshes_running_and_finished_cards_once_under_100_ms(tmp_path, monkeypatch):
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=0, phase="done")
    try:
        for handle, state in zip(world.handles, ("running", "done")):
            raw = authored(state)
            world.records.cards[handle] = raw
            legacy = {key: value for key, value in rules.card_records(raw).items()
                      if key not in ("purpose", "progress")}
            world.patch_program(handle, records={"card": legacy, "quick": None, "read_at": T0})
        calls = world.records.card_reads
        started = time.perf_counter()
        report = world.step()
        elapsed = time.perf_counter() - started
        assert report["errors"] == []
        assert elapsed < 0.100, f"The first v2 pass took {elapsed * 1000:.2f} ms"
        assert world.records.card_reads - calls == 2
        assert index.program_summary_cursor(world.store)["schema_version"] == 2
        answer = world.room.programs(include_sealed=True)
        assert answer["ok"]
        summaries = {row["program"]: row["card_summary"] for row in answer["items"]}
        assert summaries[world.handles[0]]["source"] == "progress"
        assert summaries[world.handles[1]]["source"] == "result"
        calls = world.records.card_reads
        assert world.step()["errors"] == []
        assert world.records.card_reads == calls
    finally:
        world.close()


@pytest.mark.parametrize("kind", ["prog.card_changed", "prog.owed_changed"])
def test_card_events_refresh_before_summary_commit_and_hash_change(tmp_path, monkeypatch, kind):
    world = W4EWorld(tmp_path, monkeypatch, programs=1, members=0)
    try:
        handle = world.handles[0]
        raw = authored("running")
        world.records.cards[handle] = raw
        world.patch_program(handle, records={"card": rules.card_records(raw), "read_at": T0})
        assert world.step()["errors"] == []
        before = dict(world.store.read("SELECT * FROM meta_program_summaries")[0])
        head = int(world.store.read("SELECT MAX(id) FROM engine_events")[0][0])
        raw["progress"] = {"text": "New words from the event.", "at": T0 + 1}
        # W6 owns these future producer kinds; plant its event input without adding a second producer or registry.
        with world.store.write("engine") as tx:
            tx.execute("INSERT INTO engine_events(kind,module,at,program,body) VALUES (?,'prog',?,?,'{}')",
                       (kind, T0, handle))
        calls = world.records.card_reads
        assert world.step()["errors"] == []
        assert world.records.card_reads - calls == 1
        after = dict(world.store.read("SELECT * FROM meta_program_summaries")[0])
        assert before["summary_sha256"] != after["summary_sha256"]
        assert json.loads(after["summary_json"])["card_summary"]["text"] == "New words from the event."
        assert world.store.read("SELECT 1 FROM engine_events WHERE id>? AND kind='program.changed'", (head,))
        assert index.program(world.store, handle)["records"]["card"]["progress"]["text"] == "New words from the event."
    finally:
        world.close()


def test_missing_records_do_not_fabricate_summary_and_failed_refresh_keeps_honest_why(tmp_path, monkeypatch):
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=0)
    try:
        first, second = world.handles
        world.patch_program(first, records=None)
        world.patch_program(second, records={"card": {"state": "running"}, "read_at": T0,
                                             "resumed_at": T0 - 20})
        world.records.cards[second] = OSError("Fixture card is unreadable.")
        assert world.meta.program(first, index_only=True).card_summary is None
        assert world.step()["errors"] == []
        assert world.room.programs(handles=[first])["items"][0]["card_summary"] is None
        records = index.program(world.store, second)["records"]
        assert records["card"] is None and records["resumed_at"] == T0 - 20
        assert "could not be read" in " ".join(records["why"])
        assert world.room.programs(handles=[second])["items"][0]["card_summary"] is None
    finally:
        world.close()


@pytest.fixture
def marks(tmp_path):
    owner = MarkStore.open(tmp_path / "marks.sqlite3", clock=lambda: T0)
    owner.mark_migrated_for_test(T0)
    try:
        yield owner
    finally:
        owner.close()


def test_mark_revisions_read_only_shard_and_missing_values(marks):
    marks.set_meta("round_reads_since", "123.5")
    marks.set_meta("rev:stars", "7")
    marks.set_meta(f"rev:round-reads:opencode:{SID}", "9")
    with Store.reader(marks._store.path) as reader:
        room = Room.over(reader, clock=lambda: T0)
        before = reader.db.total_changes
        answer = room.mark_revisions(shard=f"opencode:{SID}")
        assert answer["ok"] and answer["data"]["round_reads_since"] == 123.5
        assert answer["data"]["revisions"]["stars"] == 7
        assert answer["data"]["revisions"]["turn"] == 0
        assert answer["data"]["revisions"][f"round-reads:opencode:{SID}"] == 9
        assert room.mark_revisions(kinds=[])["data"]["revisions"] == {}
        assert reader.db.total_changes == before
    marks.set_meta("round_reads_since", "")
    assert Room.over(marks._store).mark_revisions()["data"]["round_reads_since"] is None


@pytest.mark.parametrize("kwargs", [{"kinds": "stars"}, {"kinds": [None]}, {"kinds": [""]},
                                     {"kinds": 7}, {"shard": ""}, {"shard": 7}])
def test_mark_revisions_validates_explicit_arguments(marks, kwargs):
    answer = Room.over(marks._store).mark_revisions(**kwargs)
    assert not answer["ok"] and answer["error"]["code"] == "invalid_argument"


def test_new_mark_reads_fail_closed_before_migration(tmp_path):
    owner = MarkStore.open(tmp_path / "pending.sqlite3")
    try:
        room = Room.over(owner._store)
        for answer in (room.mark_revisions(), room.note_versions("turn", NOTE_ID),
                       room.notes(subject_prefix="turn:")):
            assert not answer["ok"] and answer["error"]["code"] == "mark_migration_pending"
    finally:
        owner.close()


def test_note_capture_metadata_is_bounded_allowlisted_and_blob_free(marks):
    captured = json.dumps({"role": "assistant", "time": 7, "text": "界" * 10000,
                           "source": {"backend": "opencode", "seq": 4}, "secret": "not indexed",
                           "label": {"title": "title " * 1000}})
    row, _ = marks.put_note("turn", NOTE_ID, text="The saved note.", captured=captured)
    assert set(row.capture_meta) <= CAPTURE_META_KEYS
    assert row.capture_meta["role"] == "assistant" and row.capture_meta["seq"] == 4
    raw = marks._store.read("SELECT capture_meta_json FROM mark_notes")[0][0]
    assert len(raw.encode("utf-8")) <= CAPTURE_META_MAX_BYTES
    assert "secret" not in raw
    marks.put_note("turn", NOTE_ID, text="A later note.")
    assert marks.get_note("turn", NOTE_ID).capture_meta == row.capture_meta
    marks.put_note("turn", "ses_other@msg_other", text="Other note.", captured="Plain captured text.")
    with Store.reader(marks._store.path) as reader:
        room = Room.over(reader)
        statements = []
        reader.db.set_trace_callback(statements.append)
        answer = room.notes(subject_prefix=f"turn:{SID}@", include_parts=True)
        reader.db.set_trace_callback(None)
        assert answer["ok"] and len(answer["items"]) == 1
        note = answer["items"][0]
        assert note["capture_meta"] == row.capture_meta and "captured" not in note
        queries = [sql.lower() for sql in statements if " from mark_notes" in sql.lower()]
        assert queries and not any("select *" in sql for sql in queries)
        assert not any("json_extract" in sql.lower() for sql in statements)
        assert room.note("turn", NOTE_ID, include_captured=True)["data"]["captured"] == captured
    listed = marks.list_notes(subject_prefix=f"turn:{SID}@", include_captured=False)
    assert len(listed) == 1 and listed[0].captured is None and listed[0].capture_meta == row.capture_meta
    assert not Room.over(marks._store).notes(subject_prefix="")["ok"]


@pytest.mark.parametrize("meta", [{"secret": "forbidden"}, [], "not a dict", {"excerpt": "界" * 1024}])
def test_explicit_capture_meta_rejection_has_no_note_mutation(marks, meta):
    before = marks._store.db.total_changes
    with pytest.raises(ValueError, match="capture_meta"):
        marks.put_note("turn", NOTE_ID, text="Not committed.", capture_meta=meta)
    assert marks._store.db.total_changes == before


def test_explicit_metadata_update_and_plain_capture(marks):
    row, _ = marks.put_note("turn", NOTE_ID, text="Note.", captured="Plain captured words.")
    assert row.capture_meta == {"excerpt": "Plain captured words."}
    row, result = marks.put_note("turn", NOTE_ID, text="Note.", capture_meta={"role": "user", "seq": 3})
    assert result.outcome != "unchanged" and row.capture_meta == {"role": "user", "seq": 3}
    assert row.captured == "Plain captured words."


def test_capture_meta_step_two_backfill_once_preserves_old_bodies(tmp_path):
    path = tmp_path / "old.sqlite3"
    store = Store.open(path)
    store.schema("mark", SCHEMA[:1])
    captured = '{"role":"assistant","text":"Existing captured words.","secret":"not indexed"}'
    with store.write("mark") as tx:
        tx.execute("INSERT INTO mark_meta VALUES ('migrated_at',?,?)", (str(T0), T0))
        tx.execute("INSERT INTO mark_notes(subject,subject_kind,subject_id,text,captured,created_at,updated_at) "
                   "VALUES (?,'turn',?,'Old note.',?,?,?)", ("turn:" + NOTE_ID, NOTE_ID, captured, T0, T0))
    store.close()
    owner = MarkStore.open(path)
    try:
        row = owner.get_note("turn", NOTE_ID)
        assert row.captured == captured and row.capture_meta["excerpt"] == "Existing captured words."
        assert set(row.capture_meta) <= CAPTURE_META_KEYS
        assert owner.get_meta("capture_meta_backfilled_v1")
        before = owner._store.db.total_changes
        assert backfill_capture_meta(owner._store) == 0
        assert owner._store.db.total_changes == before
        with owner._store.write("mark") as tx:
            tx.execute("INSERT INTO mark_notes(subject,subject_kind,subject_id,text,captured,created_at,updated_at) "
                       "VALUES ('turn:ses_legacy@msg_late','turn','ses_legacy@msg_late','Late.',?,?,?)",
                       ("Late inserted capture.", T0, T0))
    finally:
        owner.close()
    owner = MarkStore.open(path)
    try:
        # The completion witness makes reopening genuinely once-only, not a hidden repeated scan.
        assert owner.get_note("turn", "ses_legacy@msg_late").capture_meta is None
    finally:
        owner.close()


def test_schema_check_column_allows_only_owned_schema_quick_check():
    with Store.memory() as store:
        store.schema("mark.check_fixture", ((
            "CREATE TABLE mark_check_fixture(id INTEGER PRIMARY KEY, text TEXT)",
        ),))
        # A real ALTER TABLE with a CHECK invokes SQLite's own quick_check(mark_check_fixture).
        store.schema("mark.check_fixture", ((
            "CREATE TABLE mark_check_fixture(id INTEGER PRIMARY KEY, text TEXT)",
        ), (
            "ALTER TABLE mark_check_fixture ADD COLUMN meta TEXT CHECK(meta IS NULL OR json_valid(meta))",
        )))
        assert any(row["name"] == "meta" for row in store.read("PRAGMA table_info(mark_check_fixture)"))
        with pytest.raises(WriteRefused, match="PRAGMA quick_check"):
            store.read("PRAGMA quick_check(mark_check_fixture)")
        with store.write("mark") as tx:
            with pytest.raises(WriteRefused, match="PRAGMA quick_check"):
                tx.execute("PRAGMA quick_check(mark_check_fixture)")
            with pytest.raises(WriteRefused, match="PRAGMA user_version"):
                tx.execute("PRAGMA user_version=2")
        with pytest.raises(WriteRefused, match="PRAGMA quick_check"):
            store.schema("meta.bad_quick_check", (("PRAGMA quick_check(mark_check_fixture)",),))
        with pytest.raises(WriteRefused, match="PRAGMA integrity_check"):
            store.schema("mark.bad_integrity_check", (("PRAGMA integrity_check(mark_check_fixture)",),))


def test_note_versions_one_shared_projection_and_exact_c8_shape(marks):
    marks.put_note("turn", NOTE_ID, text="First exact text.")
    marks.put_note("turn", NOTE_ID, text="Second exact text.", base="First exact text.", operation_id="save-2")
    with Store.reader(marks._store.path) as reader:
        room = Room.over(reader)
        answer = room.note_versions("turn", NOTE_ID)
        assert answer["ok"] and answer["data"] == marks.note_versions("turn", NOTE_ID)
        assert answer["data"] == read_note_versions(reader, "turn", NOTE_ID)
        assert set(answer["data"]) == {
            "schemaVersion", "kind", "entityKey", "current", "snapshotRevision", "versionCount", "versions", "evidence"}
        assert answer["data"]["versionCount"] == 2 and len(answer["data"]["evidence"]) == 2
        assert {v["text"] for v in answer["data"]["versions"]} == {"First exact text.", "Second exact text."}
    assert "read_note_versions" in inspect.getsource(MarkStore.note_versions)
    assert "read_note_versions" in inspect.getsource(Room.note_versions)


@pytest.mark.parametrize("raw,expected", [
    ({"generation": 3, "status": "quota", "secret": "drop"}, {"generation": 3, "status": "quota"}),
    ({"generation": True, "status": "quota"}, None),
    ({"generation": 3, "status": ""}, None),
    ({"generation": "3", "status": "quota"}, None),
    (None, None),
])
def test_display_quota_halt_allowlist(raw, expected):
    shown = session_card._display({"cwd": "/fixture", "quota_halt": raw})
    assert set(shown) == DISPLAY_KEYS and shown["quota_halt"] == expected


def test_claude_display_quota_generation_filter():
    from claude_headless.card_writer import _display_fields, claude_card
    record = {"id": "cc-fixture", "generation": 3,
              "quota_halt": {"generation": 3, "status": "halted", "secret": "drop"}}
    shown = _display_fields(record)
    assert set(shown) == DISPLAY_KEYS and shown["quota_halt"] == {"generation": 3, "status": "halted"}
    record["quota_halt"]["generation"] = 2
    assert _display_fields(record) is None
    assert "quota_halt" in inspect.getsource(claude_card)


def test_pre_cutover_quota_fault_projects_public_display():
    card = make_card1("cc-00000000-0000-4000-8000-00000000b5a1", faults=[{
        "code": "quota_halt", "detail": {"generation": 2, "status": "quota", "secret": "drop"}}])
    card["display"] = {"cwd": "/fixture"}
    with make_meta_store(sessions=[card]) as store:
        view = Meta(store, feeds={}, clock=lambda: T0).session(card["id"], index_only=True)
        assert set(view.display) == DISPLAY_KEYS
        assert view.display["quota_halt"] == {"generation": 2, "status": "quota"}
        answer = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0)).session(card["id"], index_only=True)
        assert answer["data"]["display"] == view.display


@pytest.mark.parametrize("message", [
    {"type": "assistant", "providerID": "openai", "modelID": "sol", "variant": "high"},
    {"role": "assistant", "providerID": "openai", "modelID": "sol", "effort": "high"},
])
def test_opencode_display_uses_latest_assistant_not_user_model(message):
    session = {"id": SID, "directory": "/fixture", "model": "old/model", "variant": "low"}
    seen = Observation("done", messages=[
        {"type": "assistant", "providerID": "old", "modelID": "older", "variant": "low"},
        message, {"type": "user", "modelID": "not-the-assistant"}, {"type": "idle"}])
    card = card_of(seen, session, sid=SID, now=T0)
    assert set(card["display"]) == DISPLAY_KEYS
    assert card["display"] == {"cwd": "/fixture", "actual_model": "openai/sol", "actual_effort": "high",
                                "workflowy_ready": None, "quota_halt": None}
    active = observe(session, active=True, inbox=lambda: pytest.fail("Active reads no inbox."),
                     messages=lambda: pytest.fail("Active reads no history."), shells=lambda: [], now=T0)
    assert active.card["display"]["actual_model"] == "old/model"
    assert active.card["display"]["actual_effort"] == "low"


def test_opencode_initial_label_fallback_and_active_plan_keeps_last_model_effort():
    first = card_of(Observation("starting", messages=[]),
                    {"id": SID, "metadata": {"model": "openai/sol", "variant": "high"}}, sid=SID, now=T0)
    assert first["display"]["actual_model"] == "openai/sol" and first["display"]["actual_effort"] == "high"
    old_card = make_card1(SID, program=P)
    old_card["display"] = first["display"]
    store = make_meta_store(sessions=[old_card], programs=[{"handle": P, "kind": "full", "records": {}}])
    try:
        port = MemoryOpenCode()
        native = {"id": SID, "metadata": {"program": P}, "time": {"created": T0 * 1000, "updated": T0 * 1000}}
        port.write(native)
        port.busy.add(SID)
        meta = Meta(store, feeds={"opencode": port, "claude": MemoryClaude(),
                                  "journal": MemoryJournal(), "records": MemoryRecords()}, clock=lambda: T0)
        row = _row_of("opencode", native, active={SID})
        plan = meta._plan({SID: row}, T0, {"did": [], "errors": []}, {}, {})
        shown = plan.sessions[SID]["facts"]["card1"]["display"]
        assert shown["actual_model"] == "openai/sol" and shown["actual_effort"] == "high"
    finally:
        store.close()


def test_rulings_paging_filters_same_snapshot_and_receipt_slimming(tmp_path, monkeypatch):
    from test_engine_docket import PROGRAM, _rule, _world
    with _world(tmp_path, monkeypatch) as world:
        cards = [_rule(world, outcome) for outcome in ("settled", "parked", "to-dan")]
        with world.store.write("desk") as tx:
            for n, card in enumerate(cards):
                tx.execute("UPDATE desk_rulings SET written_at_ms=? WHERE ruling_id=?",
                           (int(T0 * 1000) + (n > 0), card["id"]))
                row = tx.execute("SELECT extra_json FROM desk_ruling_bodies WHERE ruling_id=?", (card["id"],)).fetchone()
                extra = json.loads(row[0] or "{}")
                extra["sent"] = {"receipt": "A receipt." * 100}
                tx.execute("UPDATE desk_ruling_bodies SET extra_json=? WHERE ruling_id=?",
                           (json.dumps(extra), card["id"]))
        with Store.reader(world.path) as reader:
            room = Room.over(reader, clock=world.clock)
            reads = []
            reader.db.set_trace_callback(reads.append)
            first = room.rulings(limit=2)
            reader.db.set_trace_callback(None)
            assert first["ok"] and first["has_more"] and len(first["items"]) == 2
            second = room.rulings(limit=2, cursor=first["next_cursor"])
            ids = [card["id"] for card in first["items"] + second["items"]]
            expected = [row[0] for row in world.store.read(
                "SELECT ruling_id FROM desk_rulings ORDER BY written_at_ms DESC, ruling_id DESC")]
            assert ids == expected and len(set(ids)) == 3 and second["next_cursor"] is None
            for item in first["items"] + second["items"]:
                assert "receipt" not in item["sent"] and item["sent"]["receiptChars"] == len("A receipt." * 100)
            assert any(sql.startswith("BEGIN") for sql in reads) and any(sql.startswith("COMMIT") for sql in reads)
            assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER"))
                           for sql in reads)
            assert room.rulings(program=PROGRAM, outcome="parked")["items"][0]["id"] == cards[1]["id"]
            assert room.rulings(state="answered")["items"] == []
            assert len(room.rulings(since=T0 + 0.001)["items"]) == 2
            assert len(room.rulings(since=int(T0 * 1000) + 1)["items"]) == 2
            assert not room.rulings(cursor=_cursor("cards", [1, "x"]))["ok"]
            assert not room.rulings(cursor=_cursor("rulings", ["bad", "x"]))["ok"]
            assert not room.rulings(limit=0)["ok"]
            # The standard Room ceiling, not an invented smaller rulings cap.
            assert room.rulings(limit=500)["ok"]


def test_rulings_missing_table_is_unknown_coverage_and_zero_writes(tmp_path):
    path = tmp_path / "no-desk.sqlite3"
    with Store.open(path):
        pass
    room = Room.open(path)
    try:
        before = room.store.db.total_changes
        answer = room.rulings()
        assert answer["error"]["code"] == "unknown_coverage" and answer["coverage"]["store"] == "silent"
        assert answer["data"]["state"] == "unknown" and room.store.db.total_changes == before
    finally:
        room.store.close()


def test_cli_rulings_and_notes_prefix_forwarding_and_presentation():
    import oc_room
    parser = oc_room.parser()
    notes = vars(parser.parse_args(["notes", "--subject-prefix", f"turn:{SID}@"]))
    assert notes["subject_prefix"] == f"turn:{SID}@"
    args = parser.parse_args(["rulings", "--since", "3", "--program", P, "--state", "active",
                              "--outcome", "parked", "--limit", "4"])
    class ReadRoom:
        def rulings(self, **kwargs):
            return kwargs
    forwarded = oc_room.dispatch(ReadRoom(), args)
    assert forwarded == {"since": 3.0, "program": P, "state": "active", "outcome": "parked",
                         "limit": 4, "cursor": None}
    answer = {"ok": True, "as_of": T0, "data": {}, "items": [
        {"id": "DR-fixture", "outcome": "parked", "state": "active", "item": {"program": P}}],
        "coverage": {}, "stale": [], "has_more": False, "next_cursor": None}
    text = oc_room.present(answer, "rulings")
    assert f"DR-fixture · parked · active · {P}" in text
