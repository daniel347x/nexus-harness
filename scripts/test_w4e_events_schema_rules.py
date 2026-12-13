"""Immutable W4-E foundation acceptance tests, locked contract [ap:HO3JKL] rev 2, §9.1.

Future surfaces are looked up inside tests, not at collection. All database connections
come from Store, and the runner supplies private ext4 temporary directories.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3

import pytest

from engine import store as store_module
from engine.meta import index, rules
from engine.seats import roles, tenures
from engine.store import Store, StoreError


NOW = 1_800_000_000.0


def _utc(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def _index_shape(ddl, table):
    """Read column order and direction from allowed schema metadata, without an owner-only PRAGMA."""
    sql = ddl.translate(str.maketrans("", "", '\"`[]')).lower()
    match = re.search(rf"\bon\s+{re.escape(table)}\s*\(([^)]+)\)", sql)
    assert match is not None, ddl
    columns = []
    for part in match.group(1).split(","):
        words = part.split()
        columns.append((words[0], "desc" if words[-1] == "desc" else "asc"))
    return columns, sql[match.end():]


def _summary(handle, *, status="running", kind="full", transition=None, fingerprint="a" * 64):
    data = {
        "program": handle, "name": f"Program {handle}", "kind": kind, "status": status,
        "version": 1, "paused": status == "paused", "holder": {}, "lifecycle": {},
        "pause": {}, "turn_live": True, "quiet_since": None,
        "active_sessions": ["ses_summary"], "open_legs": [{"socket": "[ap:S001]"}],
        "counts": {"sessions": 1, "tenures": 0, "active_sessions": 1, "open_legs": 1},
        "scheduled_wait": None,
    }
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return {
        "handle": handle, "is_running": int(status == "running"), "status": status,
        "kind": kind, "name": data["name"], "paused": int(data["paused"]), "turn_live": 1,
        "quiet_since": None, "active_sessions": data["counts"]["active_sessions"],
        "open_legs": data["counts"]["open_legs"], "holder_session": None,
        "holder_number": None, "holder_status": None, "summary_json": encoded,
        "summary_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
        "coverage_fingerprint": fingerprint, "next_transition_at": transition,
        "source_rev": 1, "updated_at": NOW,
    }


def test_store_event_kinds_record_only_and_kind_id_index(tmp_path, monkeypatch):
    """Each notification has one writer and the kind/id query is indexed."""
    import oc_inbox_agent

    assert "program.changed" in store_module.META_KINDS, "W4-E must register program.changed"
    assert "session.changed" in store_module.META_KINDS
    assert "session.changed" in store_module.EVENT_KINDS
    assert store_module.WRITERS["session.changed"] == ("meta",)
    assert "session.changed" in oc_inbox_agent.RECORD_ONLY
    assert getattr(store_module, "SEATS_KINDS", None) == ("tenure.changed", "fork.reported")
    for kind, owner in (("program.changed", "meta"), ("tenure.changed", "seats")):
        assert kind in store_module.EVENT_KINDS
        assert store_module.WRITERS[kind] == (owner,)
        assert kind in oc_inbox_agent.RECORD_ONLY
    # An earlier producer's additive event must not be lost when it is present.
    if "session.context" in store_module.META_KINDS:
        assert "session.context" in oc_inbox_agent.RECORD_ONLY

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    with Store.open() as store:
        with pytest.raises(StoreError):
            with store.write("seats") as tx:
                tx.event("session.changed", at=NOW, session="ses_session_changed")
        for kind, owner in (("program.changed", "meta"), ("tenure.changed", "seats")):
            with store.write(owner) as tx:
                tx.event(kind, at=NOW, program="[ap:P001]", proof="W4-E acceptance")
            for other in store_module.MODULES:
                if other == owner:
                    continue
                with pytest.raises(StoreError):
                    with store.write(other) as tx:
                        tx.event(kind, at=NOW, program="[ap:P001]")
        plan = store.read(
            "EXPLAIN QUERY PLAN SELECT id FROM engine_events "
            "WHERE kind = ? AND id > ? ORDER BY id", ("program.changed", 0))
        assert any("engine_events_kind_id" in row["detail"] for row in plan), list(map(dict, plan))
        ddl = store.read("SELECT sql FROM sqlite_master WHERE type='index' AND name='engine_events_kind_id'")
        assert len(ddl) == 1
        assert _index_shape(ddl[0]["sql"], "engine_events")[0] == [("kind", "asc"), ("id", "asc")]


def test_tenures_bind_and_end_emit_tenure_changed_for_programs_only(tmp_path, monkeypatch):
    """Rev 2 A4: program conductors notify; the standing inbox never does."""
    assert getattr(store_module, "SEATS_KINDS", None) == ("tenure.changed", "fork.reported")
    assert callable(getattr(tenures, "bind", None)), "The locked W4-A bind interface is required"
    assert callable(getattr(tenures, "end", None)), "The locked W4-A end interface is required"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    declarations = roles.load()
    with Store.open() as store:
        tenures.ensure(store)
        bound = tenures.bind(store, declarations, scope="program:[ap:P001]", role="conductor",
                             to="ses_program_conductor", now=NOW)
        ended = tenures.end(store, declarations, scope="program:[ap:P001]", role="conductor",
                           now=NOW + 1)
        assert bound.number == ended.number
        before_standing = store.read("SELECT * FROM engine_events WHERE kind='tenure.changed' ORDER BY id")
        inbox = tenures.bind(store, declarations, scope="", role="inbox",
                             to="ses_standing_inbox", now=NOW + 2)
        tenures.end(store, declarations, scope="", role="inbox", now=NOW + 3)
        events = store.read("SELECT * FROM engine_events WHERE kind='tenure.changed' ORDER BY id")
        assert [dict(row) for row in events] == [dict(row) for row in before_standing]
        assert len(events) == 2
        assert [row["program"] for row in events] == ["[ap:P001]", "[ap:P001]"]
        assert [row["module"] for row in events] == ["seats", "seats"]
        assert [row["at"] for row in events] == [NOW, NOW + 1]
        assert [json.loads(row["body"]) for row in events] == [
            {"scope": "program:[ap:P001]", "role": "conductor", "number": bound.number},
            {"scope": "program:[ap:P001]", "role": "conductor", "number": ended.number},
        ]
        assert inbox.role == "inbox"


def test_meta_program_summaries_schema_constraints_and_helpers(tmp_path, monkeypatch):
    """Real DDL, promoted scalar columns, keyset pages, and every summary helper."""
    required = (
        "put_program_summaries", "delete_program_summaries", "program_summaries_page",
        "program_summaries_by_handles", "due_program_summary_transitions",
        "summary_coverage_mismatches", "program_summary_cursor",
        "set_program_summary_cursor", "stale_summary_handles",
    )
    assert all(callable(getattr(index, name, None)) for name in required), "W4-E summary helpers are unbuilt"
    assert index.PROGRAM_SUMMARIES_CURSOR == "program_summaries"
    assert index.PROGRAM_SUMMARIES_SCHEMA_VERSION == 2
    assert "meta_program_summaries" in index.TABLES
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    with Store.open() as store:
        index.ensure(store)
        table = store.read("SELECT sql FROM sqlite_master WHERE type='table' AND name='meta_program_summaries'")
        assert len(table) == 1 and "json_valid" in table[0]["sql"].lower()
        indexes = {row["name"]: dict(row) for row in store.read(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='meta_program_summaries'")}
        expected = {
            "meta_program_summaries_order": ["is_running", "handle"],
            "meta_program_summaries_status": ["status", "is_running", "handle"],
            "meta_program_summaries_kind": ["kind", "is_running", "handle"],
            "meta_program_summaries_transition": ["next_transition_at"],
        }
        for name, columns in expected.items():
            assert name in indexes
            ddl = indexes[name]["sql"]
            shape, tail = _index_shape(ddl, "meta_program_summaries")
            assert shape == [(column, "desc" if column == "is_running" else "asc") for column in columns]
            if name == "meta_program_summaries_transition":
                tail = tail.replace("(", "").replace(")", "")
                assert re.search(r"\bwhere\s+next_transition_at\s+is\s+not\s+null\b", tail, re.I), ddl

        rows = [_summary("[ap:P003]", status="paused", kind="quick", transition=NOW),
                _summary("[ap:P002]", transition=NOW + 10),
                _summary("[ap:P001]"),
                _summary("[ap:P004]", status="sealed")]
        with store.write("meta") as tx:
            for row in rows[:-1]:
                index.put_program(tx, {"handle": row["handle"], "version": 1, "updated_at": NOW})
            assert index.put_program_summaries(tx, rows) == 4
            index.set_program_summary_cursor(tx, event_id=17, schema_version=1,
                                             coverage_fingerprint="a" * 64, now=NOW)
        cursor = index.program_summary_cursor(store)
        assert cursor == {"event_id": 17, "schema_version": 1, "coverage_fingerprint": "a" * 64}
        page = index.program_summaries_page(store, limit=1, include_sealed=True)
        assert [row["handle"] for row in page] == ["[ap:P001]", "[ap:P002]"]  # limit + 1
        page2 = index.program_summaries_page(store, limit=20, after=(False, "[ap:P001]"),
                                            include_sealed=True)
        assert [row["handle"] for row in page2] == ["[ap:P002]", "[ap:P003]", "[ap:P004]"]
        assert [row["handle"] for row in index.program_summaries_page(store, running=True)] == [
            "[ap:P001]", "[ap:P002]"]
        assert [row["handle"] for row in index.program_summaries_page(store, kind="quick")] == ["[ap:P003]"]
        assert [row["handle"] for row in index.program_summaries_page(store, status="sealed")] == ["[ap:P004]"]
        assert "[ap:P004]" not in [row["handle"] for row in index.program_summaries_page(store)]
        by_handle = index.program_summaries_by_handles(store, ["[ap:P002]", "[ap:P001]", "[ap:P002]"])
        assert set(by_handle) == {"[ap:P001]", "[ap:P002]"}
        for handle, row in by_handle.items():
            raw = next(given for given in rows if given["handle"] == handle)
            for key in raw:
                if key != "summary_json":
                    assert row[key] == raw[key]
            decoded = row["summary_json"]
            assert (json.loads(decoded) if isinstance(decoded, str) else decoded) == json.loads(raw["summary_json"])
            assert type(row["active_sessions"]) is int and row["active_sessions"] == 1
            assert type(row["open_legs"]) is int and row["open_legs"] == 1
        assert index.due_program_summary_transitions(store, NOW) == ["[ap:P003]"]
        assert index.due_program_summary_transitions(store, NOW + 10) == ["[ap:P002]", "[ap:P003]"]
        assert index.summary_coverage_mismatches(store, "a" * 64) == []
        assert set(index.summary_coverage_mismatches(store, "b" * 64)) == {row["handle"] for row in rows}
        assert index.summary_coverage_mismatches(store, "b" * 64, handles=["[ap:P002]"]) == ["[ap:P002]"]
        assert index.stale_summary_handles(store) == ["[ap:P004]"]
        for change in ({"handle": "P001"}, {"is_running": 2}, {"summary_json": "not JSON"}):
            invalid = {**rows[0], **change}
            columns = tuple(invalid)
            with pytest.raises((sqlite3.IntegrityError, StoreError)):
                with store.write("meta") as tx:
                    tx.execute(
                        f"INSERT OR REPLACE INTO meta_program_summaries({','.join(columns)}) "
                        f"VALUES ({','.join('?' for _ in columns)})", tuple(invalid[column] for column in columns))
        with pytest.raises(StoreError):
            with store.write("seats") as tx:
                index.put_program_summaries(tx, [rows[0]])
        with store.write("meta") as tx:
            assert index.delete_program_summaries(tx, ["[ap:P003]", "[ap:P004]"]) == 2
        assert set(index.program_summaries_by_handles(store, [row["handle"] for row in rows])) == {
            "[ap:P001]", "[ap:P002]"}
        assert index.stale_summary_handles(store) == []
        # Both IN-list helpers must honor the contract's 500-variable chunk size,
        # even on SQLite builds whose ordinary variable limit is much larger.
        many = [_summary(f"[ap:Q{number:04d}]") for number in range(1003)]
        with store.write("meta") as tx:
            assert index.put_program_summaries(tx, many) == len(many)
        previous_limit = store.db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 500)
        try:
            wanted = [row["handle"] for row in many]
            assert set(index.program_summaries_by_handles(store, [*wanted, wanted[0]])) == set(wanted)
            with store.write("meta") as tx:
                assert index.delete_program_summaries(tx, wanted) == len(wanted)
        finally:
            store.db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, previous_limit)


def test_next_transition_at_dual_scheduled_wait_and_opt_in_timed_pause():
    """No clock expiry for Dan's untimed pauses; both scheduled boundaries advance."""
    compute = getattr(rules, "compute_next_transition_at", None)
    assert callable(compute), "W4-E must provide the pure transition predicate"
    assert rules.QUIET_GRACE_S == 600.0
    record = {"paused_at": _utc(NOW - 10), "by": "dan", "via": "fixture", "why": "A deliberate pause",
              "ref": "[ap:R001]", "unpaused_at": None}
    untimed = rules.pause_now(record)
    assert rules.pause_now(record, now=NOW + 10**6) == untimed
    assert untimed["in_force"] is True and "until" not in untimed
    assert compute(untimed, None, NOW + 10**6) is None
    until = NOW + 100
    for value in (until, int(until), _utc(until)):
        timed = rules.pause_now({**record, "until": value}, now=until - 1)
        assert timed["in_force"] is True and timed["until"] == until
        assert compute(timed, None, until - 1) == until
        expired = rules.pause_now({**record, "until": value}, now=until)
        assert expired is None or expired["in_force"] is False
        assert compute(expired, None, until) is None
    due = NOW + 200
    wait = {"wait_id": "scheduled-one", "wait_kind": "scheduled_event", "due_at": due, "ended": None}
    for now, expected in ((due - 1, due), (due, due + 600), (due + 599, due + 600),
                          (due + 600, None), (due + 10**6, None)):
        assert compute(None, wait, now) == expected
    assert compute(None, {**wait, "ended": {"by": "cleared", "at": NOW}}, NOW) is None
    assert compute(None, {**wait, "wait_kind": "decision"}, NOW) is None
    assert compute({"in_force": True, "until": until}, wait, NOW) == until
    assert compute({"in_force": False, "until": until}, wait, NOW) == due
