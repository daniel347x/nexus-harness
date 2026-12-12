"""S4's one totals seam and exact quota accounting across a retired prefix."""
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
import sys
from unittest import mock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_ledger as ledger
import usage_db_store as store

DAY = 86400
BASE = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()


def fixture(tmp_path):
    db = store.connect(tmp_path / "usage.sqlite")
    store.upsert_session(db, {"id": "s", "program_root": "[ap:ABC123]", "seat_role": "implementer"})
    return db


def retire_fixture(db, records, *, mark):
    """A test's atomic prefix, not the production fold."""
    day = records[0][0] // DAY * DAY
    db.execute("""INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,
               calls,input_uncached,output,api_proxy_usd,first_call,last_call,narrow_calls)
               VALUES (?,'test','m','[ap:ABC123]','implementer','a',?,10,20,?,?,?,?)""",
               (day, len(records), sum(r[1] or 0 for r in records),
                min(r[0] for r in records), max(r[0] for r in records), json.dumps(records)))
    db.execute("DELETE FROM calls WHERE timestamp<?", (mark,))
    db.execute("UPDATE sessions SET folded_through=? WHERE id='s'", (mark,))


def test_daily_key_keeps_accounts_separate_and_seam_adds_only_live_suffix(tmp_path):
    db = fixture(tmp_path)
    try:
        retire_fixture(db, [(BASE + 1, 2, 1), (BASE + 2, 3, 1)], mark=BASE + DAY)
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,output) "
                   "VALUES (?,'test','m','[ap:ABC123]','implementer','b',1,7)", (BASE,))
        store.upsert_call(db, {"id": "new", "session_id": "s", "timestamp": BASE + DAY,
                              "provider": "test", "model": "m", "output": 4, "usage_known": 1})
        source = store.totals_source(db)
        assert tuple(db.execute(f"SELECT sum(call_count),sum(output) FROM {source}").fetchone()) == (4, 31)
        assert db.execute("SELECT count(*) FROM daily").fetchone()[0] == 2
        # An old row accidentally left in detail is not a second authority.
        db.execute("INSERT INTO calls(id,session_id,timestamp,output) VALUES ('old','s',?,1000)", (BASE + 1,))
        assert db.execute(f"SELECT sum(output) FROM {source}").fetchone()[0] == 31
    finally:
        db.close()


def test_first_use_keeps_a_phase_difference_carried_across_the_horizon(tmp_path):
    answers = []
    for interior in (6, 7):
        where = tmp_path / str(interior)
        where.mkdir()
        db = fixture(where)
        try:
            stamps = [BASE, BASE + interior * 3600, BASE + 9 * 3600]
            stamps += [BASE + hour * 3600 for hour in range(10, 34 * 24 + 3)]
            for n, at in enumerate(stamps):
                store.upsert_call(db, {"id": str(n), "session_id": "s", "timestamp": at,
                                      "provider": "test", "model": "m", "usage_known": 1, "api_proxy_usd": 1})
            now = BASE + (34 * 24 + 2.5) * 3600
            window = {"seconds": 18000, "reset": "first_use"}
            before = ledger.window_bounds(db, ["test"], window, now)
            mark = BASE + 4 * DAY
            # Fold each complete old day. Both fixtures have identical old
            # daily counts, costs and first/last times, but different interiors.
            for day in range(4):
                records = [(t, 1, 1) for t in stamps if BASE + day * DAY <= t < BASE + (day + 1) * DAY]
                retire_fixture(db, records, mark=mark)
            assert ledger.window_bounds(db, ["test"], window, now) == before
            answers.append(before)
        finally:
            db.close()
    assert answers[0] != answers[1]


def test_quota_spend_is_exact_even_when_a_window_cuts_a_retired_day(tmp_path):
    db = fixture(tmp_path)
    try:
        records = [(BASE + 1, 2, 1), (BASE + 200, None, 1), (BASE + 300, 9, 1)]
        for n, (at, cost, known) in enumerate(records):
            store.upsert_call(db, {"id": str(n), "session_id": "s", "timestamp": at,
                                  "provider": "test", "model": "m", "usage_known": known, "api_proxy_usd": cost})
        settings = {"providers": ["test"], "limits": {"m": 100},
                    "windows": [{"id": "long", "seconds": 40 * DAY, "share": 1}]}
        now = BASE + 40 * DAY + 100
        before = ledger.parse_ledger(db, settings, now)
        retire_fixture(db, records, mark=BASE + DAY)
        assert ledger.parse_ledger(db, settings, now) == before
        assert before["provider_data"]["spend_usd"] == {"long": {"m": 9.0}}
    finally:
        db.close()


def test_demand_derivation_returns_the_preserved_fixed_population(tmp_path):
    import allocator_telemetry
    db = fixture(tmp_path)
    try:
        fixed = {"schema": "allocator-demand-derivation/1", "quick_conductor": {"prior": 0.37},
                 "words": {"working": {"d": 0.25}}, "code_commit": "original"}
        store.state_put(db, "allocator:demand_derivation", fixed)
        # There need be no per-call history after the one fixed derivation.
        assert allocator_telemetry.derive_demand_language(db) == fixed
    finally:
        db.close()


def test_totals_view_replacement_is_atomic_when_schema_publication_fails(tmp_path):
    db = fixture(tmp_path)
    try:
        store.upsert_call(db, {"id": "one", "session_id": "s", "timestamp": BASE})
        db.commit()
        db.set_authorizer(lambda action, name, *args: sqlite3.SQLITE_DENY if (
            action == sqlite3.SQLITE_CREATE_VIEW and name == "usage_totals") else sqlite3.SQLITE_OK)
        with pytest.raises(sqlite3.DatabaseError):
            store._totals_views(db)
        db.set_authorizer(None)
        assert db.execute("SELECT sum(call_count) FROM usage_totals").fetchone()[0] == 1
    finally:
        db.close()


def test_pre_v6_writable_open_keeps_totals_readable_until_atomic_migration(tmp_path):
    path = tmp_path / "pre-v6.sqlite"
    # Deliberately use a different table order: the daily projection must follow this table, not a Python dict.
    columns = [(key, decl) for key, decl in store.CALL_COLUMNS.items() if key not in store.V6_CALL_COLUMNS]
    with sqlite3.connect(path) as seed:
        seed.execute("CREATE TABLE calls (" + ",".join(f"{key} {decl}" for key, decl in reversed(columns)) + ")")
        seed.execute("INSERT INTO calls(id,session_id,timestamp,provider,output) VALUES ('old','s',?,'test',3)", (BASE,))
    db = store.connect(path)
    try:
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,output) "
                   "VALUES (?,'test','m','','','',1,2)", (BASE - DAY,))
        db.commit()
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as reader:
            assert not set(store.V6_CALL_COLUMNS) & store._table_columns(reader, "calls")
            assert tuple(reader.execute("SELECT count(*),sum(output) FROM usage_totals").fetchone()) == (2, 5)
            before = [row[1] for row in reader.execute("PRAGMA table_info(usage_totals)")]
            assert before[:len(columns)] == [key for key, _decl in reversed(columns)]

            # A failure after ALTER TABLE must publish neither half of the schema upgrade.
            db.set_authorizer(lambda action, name, *args: sqlite3.SQLITE_DENY if (
                action == sqlite3.SQLITE_CREATE_VIEW and name == "usage_totals") else sqlite3.SQLITE_OK)
            with pytest.raises(sqlite3.DatabaseError):
                store.migrate_v6(db)
            db.set_authorizer(None)
            assert not set(store.V6_CALL_COLUMNS) & store._table_columns(reader, "calls")
            assert [row[1] for row in reader.execute("PRAGMA table_info(usage_totals)")] == before
            assert reader.execute("SELECT count(*) FROM usage_totals").fetchone()[0] == 2

            # A separate rolling reader still sees the complete old schema while the new views are built.
            def observe_publication(action, name, *args):
                if action == sqlite3.SQLITE_CREATE_VIEW and name == "usage_totals":
                    assert not set(store.V6_CALL_COLUMNS) & store._table_columns(reader, "calls")
                    assert reader.execute("SELECT count(*) FROM usage_totals").fetchone()[0] == 2
                return sqlite3.SQLITE_OK

            db.set_authorizer(observe_publication)
            assert store.migrate_v6(db)["migrated"]
            db.set_authorizer(None)
            assert set(store.V6_CALL_COLUMNS) <= store._table_columns(reader, "calls")
            assert set(store.V6_CALL_COLUMNS) <= store._table_columns(reader, "usage_totals")
            assert tuple(reader.execute("SELECT count(*),sum(output) FROM usage_totals").fetchone()) == (2, 5)
    finally:
        db.close()


def test_v6_tap_cursor_put_writes_only_tap_state_and_retirement_cleans_both(tmp_path):
    import usage_db_sources as sources

    db = store.connect(tmp_path / "usage.sqlite")
    try:
        old_path, new_path = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
        old = {"offset": 10, "inode": 20, "since": 30, "schema": 3}
        store.state_put(db, "tap:" + str(old_path), old)
        store.migrate_v6(db)
        sources._tap_cursor_put(db, new_path, offset=100, inode=200, since=300)
        assert store.state_get(db, "tap:" + str(new_path)) is None
        assert tuple(db.execute("SELECT offset,inode,since,schema_v FROM tap_state WHERE path=?",
                                (str(new_path),)).fetchone()) == (100, 200, 300, 3)
        sources._tap_cursor_put(db, old_path, offset=40, inode=50, since=60)
        assert store.state_get(db, "tap:" + str(old_path)) == old
        sources._tap_cursor_delete(db, old_path)
        assert store.state_get(db, "tap:" + str(old_path)) is None
        assert db.execute("SELECT count(*) FROM tap_state WHERE path=?", (str(old_path),)).fetchone()[0] == 0
    finally:
        db.close()


def test_v6_tap_cursor_get_never_reads_or_falls_back_to_legacy_state(tmp_path):
    import usage_db_sources as sources

    db = store.connect(tmp_path / "usage.sqlite")
    try:
        path = tmp_path / "tap.jsonl"
        # Before migration, fixtures still use the legacy state branch.
        sources._tap_cursor_put(db, path, offset=10, inode=20, since=30)
        assert sources._tap_cursor_get(db, path) == {"offset": 10, "inode": 20, "since": 30, "schema": 3}
        store.migrate_v6(db)
        with mock.patch.object(sources, "state_get", side_effect=AssertionError("A v6 cursor read legacy state")):
            assert sources._tap_cursor_get(db, path) == {"offset": 10, "inode": 20, "since": 30, "schema": 3}
            db.execute("DELETE FROM tap_state WHERE path=?", (str(path),))
            assert sources._tap_cursor_get(db, path) == {}  # the retained legacy row is not a fallback
        assert store.state_get(db, "tap:" + str(path)) is not None
    finally:
        db.close()
