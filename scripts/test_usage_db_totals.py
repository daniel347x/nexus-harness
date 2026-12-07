"""S4's one totals seam and exact quota accounting across a retired prefix."""
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
import sys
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
