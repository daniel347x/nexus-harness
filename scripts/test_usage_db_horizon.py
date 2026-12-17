"""The v7 fold's selection boundary: finality, order closure, OpenCode's contiguous prefix and source marks."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_horizon as horizon
import usage_db_store as store

MARK = 1_795_000_000.0
DAY = 86400
NOW = 1_800_000_000.0


@pytest.fixture
def db(tmp_path):
    con = store.connect(tmp_path / "usage.sqlite")
    yield con
    con.close()


def call(ident, at, sid="s", **extra):
    return {"id": ident, "session_id": sid, "timestamp": at, "provider": "openai",
            "model": "gpt-6.1-sol", "usage_known": 1, "output": 2, **extra}


def test_session_bounds_add_the_folded_prefix_once_and_survive_repeated_updates(db):
    db.execute("INSERT INTO sessions(id) VALUES ('s')")
    db.execute("UPDATE sessions SET folded_first_call=?,folded_last_call=?,folded_call_count=3 WHERE id='s'",
               (MARK - 100, MARK - 1))
    store.upsert_call(db, call("new", MARK + 10))
    store.update_session_bounds(db)
    expected = (MARK - 100, MARK + 10, 4)
    assert tuple(db.execute("SELECT first_call,last_call,call_count FROM sessions WHERE id='s'").fetchone()) == expected
    store.update_session_bounds(db)
    assert tuple(db.execute("SELECT first_call,last_call,call_count FROM sessions WHERE id='s'").fetchone()) == expected
    db.execute("DELETE FROM calls")
    store.update_session_bounds(db)
    assert tuple(db.execute("SELECT first_call,last_call,call_count FROM sessions WHERE id='s'").fetchone()) == (
        MARK - 100, MARK - 1, 3)


def test_an_open_row_never_folds_and_does_not_block_a_later_closed_row(db):
    store.upsert_session(db, {"id": "s", "backend": "claude"})
    store.upsert_call(db, call("early-open", NOW - 40 * DAY, is_final=0, order_closed=1))
    store.upsert_call(db, call("later-closed", NOW - 39 * DAY))
    db.commit()
    plan = horizon.fold(db, now=NOW)
    assert plan["would_fold"]["calls"] == 1
    result = horizon.fold(db, now=NOW, apply=True)
    assert result["rows_folded"] == 1
    assert [r[0] for r in db.execute("SELECT id FROM calls")] == ["early-open"]
    assert db.execute("SELECT sum(calls) FROM daily").fetchone()[0] == 1
    db.execute("UPDATE calls SET is_final=1, order_closed=1 WHERE id='early-open'")
    db.commit()
    assert horizon.fold(db, now=NOW + 60, apply=True)["rows_folded"] == 1
    assert db.execute("SELECT sum(calls) FROM daily").fetchone()[0] == 2


def test_opencode_folds_only_the_contiguous_prefix_before_an_open_message_and_advances_its_anchor(db):
    store.upsert_session(db, {"id": "s", "backend": "opencode"})
    db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES ('s','opencode',?)", (NOW,))
    for ident, mid, at, open_row in (
        ("opencode:m1", "m1", NOW - 40 * DAY, False),
        ("opencode:m2", "m2", NOW - 39 * DAY, True),
        ("opencode:m3", "m3", NOW - 38 * DAY, False),
    ):
        store.upsert_call(db, call(ident, at, message_id=mid,
                                  is_final=0 if open_row else 1, order_closed=0 if open_row else 1))
    db.commit()
    plan = horizon.fold(db, now=NOW)
    assert plan["would_fold"]["calls"] == 1
    assert horizon.fold(db, now=NOW, apply=True)["rows_folded"] == 1
    assert [r[0] for r in db.execute("SELECT id FROM calls ORDER BY id")] == ["opencode:m2", "opencode:m3"]
    assert db.execute("SELECT fold_anchor_id FROM ingest_sessions WHERE session_id='s'").fetchone()[0] == "m1"
    db.execute("UPDATE calls SET is_final=1, order_closed=1 WHERE id='opencode:m2'")
    db.commit()
    assert horizon.fold(db, now=NOW + 60, apply=True)["rows_folded"] == 2
    assert db.execute("SELECT fold_anchor_id FROM ingest_sessions WHERE session_id='s'").fetchone()[0] == "m3"


def test_the_opencode_mark_message_is_never_folded(db):
    store.upsert_session(db, {"id": "s", "backend": "opencode"})
    db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at, mark_message_id) "
               "VALUES ('s','opencode',?, 'm1')", (NOW,))
    store.upsert_call(db, call("opencode:m1", NOW - 40 * DAY, message_id="m1"))
    db.commit()
    assert horizon.fold(db, now=NOW)["would_fold"]["calls"] == 0
    assert horizon.fold(db, now=NOW, apply=True)["rows_folded"] == 0
    assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == 1


def test_a_window_source_until_mark_bounds_what_refusals_may_fold(db):
    store.upsert_session(db, {"id": "s", "backend": "claude"})
    store.upsert_call(db, call("old", NOW - 40 * DAY))
    store.upsert_refusal(db, {"id": "r", "session_id": "s", "timestamp": NOW - 40 * DAY,
                             "provider": "zai-coding-plan", "account": "main", "reason": "quota"})
    db.commit()
    store.state_put(db, "refusals:until", NOW - 40 * DAY - 1)
    assert horizon.fold(db, now=NOW)["would_fold"]["refusals"] == 0
    db.commit()
    store.state_put(db, "refusals:until", NOW)
    plan = horizon.fold(db, now=NOW)
    assert plan["would_fold"]["refusals"] == 1
    horizon.fold(db, now=NOW, apply=True)
    assert json.loads(db.execute("SELECT refusal_counts FROM daily WHERE provider='zai-coding-plan'").fetchone()[0]) == {"quota": 1}


def test_orphan_tap_observations_fold_into_the_unattributed_bucket(db):
    db.execute("INSERT INTO tap_observations(id,session_id,timestamp) VALUES ('tap',NULL,?)", (NOW - 40 * DAY,))
    db.commit()
    plan = horizon.fold(db, now=NOW)
    assert plan["would_fold"]["tap_observations"] == 1
    horizon.fold(db, now=NOW, apply=True)
    assert db.execute("SELECT count(*) FROM sessions WHERE id=?", (horizon.ORPHAN,)).fetchone()[0] == 1
    assert db.execute("SELECT tap_observations FROM daily WHERE provider='openai'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 0
