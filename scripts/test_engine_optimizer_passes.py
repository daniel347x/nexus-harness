"""F4 §3.14.5: one optimizer declaration writer and its two Room readers."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import tomllib

import pytest

from engine import optimizer
from engine.identity import DEFAULT_OWNERSHIP_CONFIG
from engine.room import Room, _cursor
from engine.state import StateRefused
from engine.state.schema import ensure as ensure_state
from engine.store import ALLOWED_MODULE_COMPOSITIONS, Store, WriteRefused

P = "[ap:OPT001]"
OTHER = "[ap:OPT002]"
COLS = {
    "id", "program", "kind", "session", "hot_list", "next_at", "skip_until", "why", "at", "by",
}
EVENTS = {
    "done": {"next_at": 200.0},
    "skip": {"skip_until": 300.0, "why": "Waiting for input"},
    "skip_clear": {},
    "release": {"session": "clock", "why": "Free the slot"},
}


def _seed_session(tx, sid, **cols):
    values = {
        "id": sid, "engine": "opencode", "role": "worker", "program": P,
        "holds_seat": 0, "covered_seq": 0, "close_on_done": 0, **cols,
    }
    tx.execute(
        f"INSERT INTO sessions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


@pytest.fixture
def store(tmp_path: Path):
    with Store.open(tmp_path / "optimizer.sqlite3", create=True) as store:
        ensure_state(store)
        optimizer.ensure(store)
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs (id, kind) VALUES (?, 'full'), (?, 'full')", (P, OTHER))
            _seed_session(tx, "lead", role="conductor", seat=f"program:{P}", holds_seat=1)
            _seed_session(tx, "manager", program=None, seat="role:primary", holds_seat=1)
            _seed_session(tx, "clock", row="ANALYST.wallclock")
            _seed_session(tx, "worker")
            _seed_session(tx, "tower", row="ANALYST.tower")
            _seed_session(tx, "veto", row="ANALYST.veto")
            _seed_session(tx, "retired", role="conductor", seat=f"program:{P}", row="ANALYST.wallclock")
            _seed_session(tx, "foreign-clock", program=OTHER, row="ANALYST.wallclock")
        yield store


def _event(store, template_kind="done", **changes):
    args = {
        "program": P, "kind": template_kind, "caller": "lead", "env": {}, "now": 100.0,
        **EVENTS[template_kind], **changes,
    }
    return optimizer.record_pass_event(store, **args)


def _assert_empty(store):
    assert Room.over(store).optimizer_passes(P)["items"] == []


def test_locked_schema_columns_indexes_and_no_extra_schema_objects(store):
    assert optimizer.SCHEMA_NAME == "optimizer"
    assert len(optimizer.OPTIMIZER_SCHEMA) == 1
    assert len(optimizer.OPTIMIZER_SCHEMA[0]) == 3
    assert optimizer.ensure(store) == 1
    cols = store.read("PRAGMA table_info(optimizer_passes)")
    assert {r["name"] for r in cols} == COLS
    assert all(r["dflt_value"] is None for r in cols)
    assert {r["name"] for r in cols if r["pk"]} == {"id"}
    assert store.read("PRAGMA foreign_key_list(optimizer_passes)") == []
    indexes = store.read("PRAGMA index_list(optimizer_passes)")
    assert {r["name"] for r in indexes} == {
        "optimizer_passes_program_id", "optimizer_passes_program_kind_id",
    }
    assert all(not r["unique"] for r in indexes)
    for name, keys in (
        ("optimizer_passes_program_id", ["program", "id"]),
        ("optimizer_passes_program_kind_id", ["program", "kind", "id"]),
    ):
        index_cols = [r for r in store.read(f"PRAGMA index_xinfo({name})") if r["key"]]
        assert [r["name"] for r in index_cols] == keys
        assert [r["desc"] for r in index_cols] == [0] * (len(keys) - 1) + [1]
    assert store.read(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'optimizer_passes'"
    ) == []


@pytest.mark.parametrize("kind, changes", [
    ("done", {"skip_until": 300.0}),
    ("done", {"next_at": None, "why": "   "}),
    ("skip", {"hot_list": "Not allowed"}),
    ("skip", {"why": ""}),
    ("skip_clear", {"session": "clock"}),
    ("release", {"session": None}),
    ("release", {"why": " "}),
])
def test_ddl_rejects_wrong_kind_shape(store, kind, changes):
    values = {"program": P, "kind": kind, "at": 100.0, "by": "lead", **EVENTS[kind], **changes}
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("optimizer") as tx:
            tx.execute(
                f"INSERT INTO optimizer_passes ({', '.join(values)}) "
                f"VALUES ({', '.join('?' for _ in values)})",
                tuple(values.values()),
            )
    _assert_empty(store)


@pytest.mark.parametrize("caller", ["lead", "manager"])
@pytest.mark.parametrize("kind", ["done", "skip", "skip_clear", "release"])
def test_current_holders_can_declare_each_kind(store, caller, kind):
    row = _event(store, kind, caller=caller)
    assert set(row) == COLS
    assert row["program"] == P and row["kind"] == kind
    assert row["by"] == caller and row["at"] == 100.0
    assert row["session"] == ("clock" if kind == "release" else None)
    assert Room.over(store).optimizer_passes(P)["items"] == [row]


def test_unseated_clock_pass_declares_own_done_from_env_identity(store):
    row = _event(
        store, caller=None, env={"OPENCODE_SESSION_ID": "clock"},
        hot_list="  Keep this exact text  ", next_at=234.5,
    )
    assert row["by"] == row["session"] == "clock"
    assert row["hot_list"] == "  Keep this exact text  "
    assert row["next_at"] == 234.5


@pytest.mark.parametrize("caller", ["worker", "tower", "veto", "retired", "foreign-clock"])
def test_other_callers_cannot_declare_done(store, caller):
    with pytest.raises(StateRefused) as exc:
        _event(store, caller=caller)
    assert exc.value.code == "no_authority"
    _assert_empty(store)


@pytest.mark.parametrize("kind", ["skip", "skip_clear", "release"])
def test_clock_pass_cannot_declare_holder_actions(store, kind):
    with pytest.raises(StateRefused) as exc:
        _event(store, kind, caller="clock")
    assert exc.value.code == "no_authority"
    _assert_empty(store)


@pytest.mark.parametrize("env, code", [
    ({}, "no_identity"),
    ({"OPENCODE_SESSION_ID": "clock", "CC_CONTEXT_EXECUTION_ID": "lead"}, "several_identities"),
    ({"OPENCODE_SESSION_ID": "missing"}, "no_session_row"),
])
def test_caller_attestation_refusals_pass_through(store, env, code):
    with pytest.raises(StateRefused) as exc:
        _event(store, caller=None, env=env)
    assert exc.value.code == code
    _assert_empty(store)


@pytest.mark.parametrize("kind", ["done", "release"])
@pytest.mark.parametrize("sid, code", [
    ("missing", "no_session_row"),
    (" clock ", "no_session_row"),
    ("foreign-clock", "wrong_program"),
    ("worker", "wrong_row"),
    ("tower", "wrong_row"),
    ("veto", "wrong_row"),
])
def test_named_session_must_be_this_programs_clock_pass(store, kind, sid, code):
    with pytest.raises(StateRefused) as exc:
        _event(store, kind, session=sid)
    assert exc.value.code == code
    _assert_empty(store)


def test_program_must_exist(store):
    with pytest.raises(StateRefused) as exc:
        _event(store, program="[ap:MISSING]")
    assert exc.value.code == "not_found"
    _assert_empty(store)


@pytest.mark.parametrize("kind, changes, field", [
    ("done", {"program": "OPT001"}, "handle"),
    ("done", {"program": " [ap:OPT001] "}, "program"),
    ("done", {"kind": "start"}, "kind"),
    ("done", {"skip_until": 300.0}, "skip_until"),
    ("done", {"next_at": None, "why": " "}, "why"),
    ("done", {"hot_list": 3}, "hot_list"),
    ("skip", {"session": "clock"}, "session"),
    ("skip", {"hot_list": ""}, "hot_list"),
    ("skip", {"next_at": 200.0}, "next_at"),
    ("skip", {"why": ""}, "why"),
    ("skip_clear", {"next_at": 200.0}, "next_at"),
    ("skip_clear", {"skip_until": 300.0}, "skip_until"),
    ("skip_clear", {"hot_list": ""}, "hot_list"),
    ("skip_clear", {"session": "clock"}, "session"),
    ("release", {"session": None}, "session"),
    ("release", {"why": ""}, "why"),
    ("release", {"next_at": 200.0}, "next_at"),
    ("release", {"skip_until": 300.0}, "skip_until"),
    ("release", {"hot_list": ""}, "hot_list"),
])
def test_writer_validates_kind_shape_before_insert(store, kind, changes, field):
    with pytest.raises(StateRefused) as exc:
        _event(store, kind, **changes)
    assert exc.value.code == "invalid_argument"
    assert field in exc.value.message
    _assert_empty(store)


@pytest.mark.parametrize("kind, field", [("done", "next_at"), ("skip", "skip_until")])
@pytest.mark.parametrize("value", [99.0, 100.0, "200"])
def test_declared_epoch_must_be_numeric_and_after_at(store, kind, field, value):
    with pytest.raises(StateRefused) as exc:
        _event(store, kind, **{field: value})
    assert exc.value.code == "invalid_argument"
    assert field in exc.value.message
    _assert_empty(store)


def test_declarations_are_returned_exactly_without_expiry_or_scheduling(store):
    row = _event(store, "skip", skip_until=123.25, why="  Declared reason  ")
    done = _event(store, next_at=None, why="No next pass")
    room = Room.over(store, clock=lambda: 9999999.0)
    summary = room.optimizer_program_summary(P)["data"]
    assert summary["last_skip"] == row
    assert summary["last_done"] == done
    assert row["skip_until"] == 123.25 and row["why"] == "  Declared reason  "
    assert _event(store, "skip", skip_until=None)["skip_until"] is None


def test_late_done_after_release_and_repeated_declarations_append(store):
    released = _event(store, "release")
    late = _event(store, caller="clock", now=150.0)
    again = _event(store, caller="clock", now=160.0)
    assert late["session"] == again["session"] == "clock"
    assert Room.over(store).optimizer_passes(P)["items"] == [again, late, released]
    assert Room.over(store).session("clock", live=False)["data"]["close_requested_at"] is None


def test_optimizer_write_cannot_write_sessions_or_compose_modules(store):
    assert all("optimizer" not in modules for modules in ALLOWED_MODULE_COMPOSITIONS)
    with pytest.raises(WriteRefused):
        with store.write("optimizer") as tx:
            tx.execute("UPDATE sessions SET row = 'changed' WHERE id = 'clock'")
    assert Room.over(store).session("clock", live=False)["data"]["row"] == "ANALYST.wallclock"


def test_passes_page_by_id_and_filter_kind(store):
    first = _event(store)
    skip = _event(store, "skip")
    newest = _event(store, now=90.0)
    _event(store, program=OTHER, caller="manager")
    room = Room.over(store)
    page = room.optimizer_passes(P, limit=2)
    assert page["items"] == [newest, skip] and page["has_more"]
    assert page["next_cursor"] == _cursor("optimizer_passes", skip["id"])
    # A new row between pages cannot displace or repeat the older page.
    later = _event(store)
    tail = room.optimizer_passes(P, limit=2, cursor=page["next_cursor"])
    assert tail["items"] == [first] and not tail["has_more"] and tail["next_cursor"] is None
    filtered = room.optimizer_passes(P, kind="done", limit=1)
    assert filtered["items"] == [later] and filtered["has_more"]
    assert room.optimizer_passes(
        P, kind="done", cursor=filtered["next_cursor"]
    )["items"] == [newest, first]


@pytest.mark.parametrize("changes", [
    {"program": "bad"}, {"kind": "start"}, {"limit": 0}, {"limit": 501},
    {"limit": True}, {"cursor": "bad"}, {"cursor": _cursor("other", 1)},
])
def test_passes_rejects_invalid_arguments(store, changes):
    answer = Room.over(store).optimizer_passes(**{"program": P, **changes})
    assert not answer["ok"] and answer["error"]["code"] == "invalid_argument"


def test_summary_shows_latest_skip_clear_and_no_inferred_state(store):
    room = Room.over(store)
    assert room.optimizer_program_summary(P)["data"] == {
        "program": P, "last_done": None, "last_skip": None,
        "recent_releases": [], "released_open_sessions": None,
    }
    done = _event(store)
    _event(store, "skip")
    clear = _event(store, "skip_clear", now=90.0)
    answer = room.optimizer_program_summary(P, open_pass_sessions=[])
    assert answer["data"] == {
        "program": P, "last_done": done, "last_skip": clear,
        "recent_releases": [], "released_open_sessions": [],
    }


def test_summary_release_membership_is_not_truncated_by_recent_display_limit(store):
    with store.write("state") as tx:
        for index in range(60):
            _seed_session(tx, f"clock-{index}", row="ANALYST.wallclock")
    rows = [_event(store, "release", session=f"clock-{i}") for i in range(60)]
    _event(store, "release", program=OTHER, session="foreign-clock", caller="manager")
    room = Room.over(store)
    summary = room.optimizer_program_summary(
        P, open_pass_sessions=(sid for sid in ("clock-0", "clock-59", "clock", "foreign-clock"))
    )["data"]
    assert summary["recent_releases"] == list(reversed(rows[-50:]))
    assert summary["released_open_sessions"] == ["clock-0", "clock-59"]


@pytest.mark.parametrize("ids", ["clock", b"clock", 1, [""], [" "], [None], [1]])
def test_summary_requires_an_iterable_of_non_empty_strings(store, ids):
    answer = Room.over(store).optimizer_program_summary(P, open_pass_sessions=ids)
    assert not answer["ok"] and answer["error"]["code"] == "invalid_argument"


def test_room_readers_use_supplied_transaction(store):
    with store.write("optimizer") as tx:
        row = tx.execute(
            "INSERT INTO optimizer_passes (program, kind, next_at, at, by) "
            "VALUES (?, 'done', 200.0, 100.0, 'lead') RETURNING *", (P,),
        ).fetchone()
        room = Room.over(store)
        assert room.optimizer_passes(P, tx=tx)["items"] == [dict(row)]
        assert room.optimizer_program_summary(P, tx=tx)["data"]["last_done"] == dict(row)


def test_absent_optimizer_schema_answers_unknown_coverage(tmp_path):
    with Store.open(tmp_path / "without-optimizer.sqlite3", create=True) as store:
        room = Room.over(store)
        for answer in (room.optimizer_passes(P), room.optimizer_program_summary(P)):
            assert not answer["ok"] and answer["error"]["code"] == "unknown_coverage"


def test_i13_declares_exact_optimizer_fact_owner_actor_and_unit(store):
    with DEFAULT_OWNERSHIP_CONFIG.open("rb") as handle:
        config = tomllib.load(handle)
    fields = [r for r in config["fields"] if r["block"] == "engine.optimizer.optimizer_passes"]
    assert len(fields) == 9
    assert {r["column"] for r in fields} == COLS - {"id"}
    for row in fields:
        assert set(row) == {"block", "field", "plane", "table", "column", "owner_script", "moment"}
        assert row["field"] == row["column"]
        assert row["plane"] == "managed" and row["table"] == "optimizer_passes"
        assert row["owner_script"] == "engine.optimizer.store.record_pass_event"
        assert 'Store.write("optimizer")' in row["moment"]
    assert [r for r in config["non_session_actors"] if r["id"] == "job:oc-optimizer"] == [{
        "id": "job:oc-optimizer", "kind": "job", "unit": "oc-optimizer.service",
        "acts": ["own_failure", "notice", "scheduled_start", "close"],
    }]
    assert [r for r in config["units"] if r["unit"] == "oc-optimizer.service"] == [{
        "unit": "oc-optimizer.service", "owner_unit": "unit9", "manager": "system",
        "class": "timer_job", "timer": "oc-optimizer.timer", "halt_class": "pause",
    }]
    assert not any("optimizer" in str(r) for r in config["extension_fillers"])
    assert not any("optimizer" in str(r) for r in config["message_key_families"])
