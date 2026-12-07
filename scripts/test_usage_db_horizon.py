"""S4's writer-side prerequisites: a session mark is the sole retirement boundary.

All stores here are fixtures. No test opens a live ledger, transcript or tap.
The fold and reader tests will join these once their historical-answer contract
is settled; this file does not enable a fold.
"""
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_db as command
import usage_db_claude as claude
import usage_db_sources as sources
import usage_db_store as store
import usage_db_turns as turns

MARK = 1_795_000_000.0


@pytest.fixture
def db(tmp_path):
    con = store.connect(tmp_path / "usage.sqlite")
    # Let behavior tests reach the pre-fix writers, independently of the schema
    # test below, so their red evidence is not merely a missing-column error.
    columns = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    for name, declaration in (
            ("folded_through", "REAL"), ("folded_first_call", "REAL"),
            ("folded_last_call", "REAL"), ("folded_call_count", "INTEGER DEFAULT 0"),
            ("call_count", "INTEGER DEFAULT 0")):
        if name not in columns:
            con.execute(f"ALTER TABLE sessions ADD COLUMN {name} {declaration}")
    store.upsert_session(con, {"id": "s", "folded_through": MARK})
    # The baseline upsert discards unknown columns, so stamp the fixture directly.
    con.execute("UPDATE sessions SET folded_through=? WHERE id='s'", (MARK,))
    yield con
    con.close()


def call(ident, at, sid="s", **extra):
    return {"id": ident, "session_id": sid, "timestamp": at, "provider": "openai",
            "model": "gpt-6.1-sol", "usage_known": 1, "output": 2, **extra}


def test_connect_adds_the_session_mark_and_durable_bounds(tmp_path):
    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as old:
        retired_columns = {"folded_through", "folded_first_call", "folded_last_call",
                           "folded_call_count", "call_count"}
        old.execute("CREATE TABLE sessions (" + ",".join(
            f"{name} {decl}" for name, decl in store.SESSION_COLUMNS.items() if name not in retired_columns) + ")")
        old.execute("INSERT INTO sessions(id,first_call,last_call) VALUES ('old', 10, 20)")
    con = store.connect(path)
    try:
        columns = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
        assert {"folded_through", "folded_first_call", "folded_last_call",
                "folded_call_count", "call_count"} <= columns
        assert tuple(con.execute("SELECT first_call,last_call FROM sessions WHERE id='old'").fetchone()) == (10, 20)
    finally:
        con.close()


def test_call_replay_before_mark_is_skipped_but_boundary_and_other_session_write(db):
    assert store.upsert_call(db, call("old", MARK - 1)) == 0
    assert store.upsert_call(db, call("edge", MARK)) == 1
    assert store.upsert_call(db, call("unfolded", MARK - 10, sid="other")) == 1
    assert [r[0] for r in db.execute("SELECT id FROM calls ORDER BY id")] == ["edge", "unfolded"]
    assert db.folded_skips == Counter(calls=1)


def test_a_changed_timestamp_or_fork_owner_cannot_replace_retired_detail(db):
    # A retained pre-mark row is untouched even if an incoming correction moves
    # it to an unmarked fork or supplies a post-mark timestamp.
    db.execute("INSERT INTO calls(id,session_id,timestamp,output) VALUES ('claude:shared','s',?,9)", (MARK - 5,))
    assert store.upsert_call(db, call("claude:shared", MARK + 1, sid="fork")) == 0
    assert tuple(db.execute("SELECT session_id,timestamp,output FROM calls").fetchone()) == ("s", MARK - 5, 9)
    assert db.folded_skips["calls"] == 1


def test_refusal_replay_respects_the_same_session_mark(db):
    assert store.upsert_refusal(db, {"id": "old", "session_id": "s", "timestamp": MARK - 1}) == 0
    assert store.upsert_refusal(db, {"id": "edge", "session_id": "s", "timestamp": MARK}) == 1
    assert [r[0] for r in db.execute("SELECT id FROM refusals")] == ["edge"]
    assert db.folded_skips["refusals"] == 1


def facts():
    return {
        "turns": [{"input_id": name, "at": at * 1000, "kind": "steer", "kind_source": "stamp"}
                  for name, at in (("old", MARK - 1), ("edge", MARK), ("new", MARK + 1))],
        "tool_calls": [{"call_id": name, "tool": "read", "started_at": at * 1000}
                       for name, at in (("old", MARK - 1), ("edge", MARK), ("new", MARK + 1))],
    }


def test_turn_replacement_keeps_pre_mark_rows_and_counts_skipped_replays(db):
    old_facts = facts()
    db.execute("UPDATE sessions SET folded_through=NULL WHERE id='s'")
    turns.write_rows(db, "s", old_facts, "original")
    db.execute("UPDATE sessions SET folded_through=? WHERE id='s'", (MARK,))
    assert turns.write_rows(db, "s", old_facts, "live") == (2, 2)
    assert tuple(db.execute("SELECT source FROM turns WHERE id='s:old'").fetchone()) == ("original",)
    assert tuple(db.execute("SELECT source FROM tool_calls WHERE id='s:old'").fetchone()) == ("original",)
    assert db.folded_skips["turns"] == db.folded_skips["tool_calls"] == 1
    assert tuple(db.execute("SELECT turns,tool_calls FROM turns_ingest_state").fetchone()) == (2, 2)
    # Repetition never rewrites or duplicates the protected rows.
    turns.write_rows(db, "s", old_facts, "live")
    assert db.execute("SELECT count(*) FROM turns").fetchone()[0] == 3


def test_turn_clock_correction_cannot_replace_a_protected_id(db):
    db.execute("INSERT INTO turns(id,session_id,at,kind,kind_source,absorbed,source) "
               "VALUES ('s:new','s',?,'launch','stamp','first','original')", (MARK - 2,))
    turns.write_rows(db, "s", facts(), "live")
    assert tuple(db.execute("SELECT at,source FROM turns WHERE id='s:new'").fetchone()) == (MARK - 2, "original")
    assert db.folded_skips["turns"] == 2


def test_session_bounds_add_the_folded_prefix_once_and_survive_repeated_updates(db):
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


def test_tap_skips_old_observations_and_does_not_enrich_a_retired_call(db, tmp_path):
    tap = tmp_path / "tap.jsonl"
    tap.write_text(json.dumps({"time": datetime.fromtimestamp(MARK - 1, timezone.utc).isoformat(),
                               "session": "s", "response_id": "old", "model": "openai/gpt-6.1-sol"}) + "\n")
    receipt = sources.ingest_tap(db, tap, MARK - 10, MARK + 10)
    assert db.execute("SELECT count(*) FROM tap_observations").fetchone()[0] == 0
    assert receipt["skipped_folded_rows"] == 1
    assert db.folded_skips["tap_observations"] == 1


def test_claude_copied_history_uses_the_bases_mark(db, tmp_path):
    projects = tmp_path / "projects"
    root = projects / "project"
    root.mkdir(parents=True)
    transcript = root / "fork.jsonl"
    transcript.write_text(json.dumps({
        "type": "assistant", "sessionId": "fork",
        "timestamp": datetime.fromtimestamp(MARK - 10, timezone.utc).isoformat(),
        "message": {"id": "shared", "model": "claude-opus-5-5", "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "cache_read_input_tokens": 2,
                              "cache_creation_input_tokens": 3, "output_tokens": 4}},
    }) + "\n")
    store.upsert_session(db, {"id": "cc-base", "folded_through": MARK})
    db.execute("UPDATE sessions SET folded_through=? WHERE id='cc-base'", (MARK,))
    records = {"fork": {"forked_from": "cc-base", "first_launched_at": MARK + 5}}
    with patch.object(claude, "fork_base", return_value="base"), \
            patch.object(claude, "fork_boundary_epoch", return_value=MARK + 5):
        receipt = claude.ingest_claude(db, projects, records, MARK - 100, MARK + 100)
    assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == 0
    assert receipt["skipped_folded_rows"] == 1
    # Bookkeeping stays while the transcript exists; the copied claim is intact.
    assert tuple(db.execute("SELECT sid,copied_base FROM claude_ingest_claims").fetchone()) == ("fork", "base")


def test_build_receipt_counts_all_writer_skips_without_a_durable_cursor(db, tmp_path, monkeypatch):
    import oc_claude_usage
    import usage_db_lines
    import usage_db_phases
    import usage_db_quota
    import usage_db_horizon
    monkeypatch.setattr(usage_db_horizon, "run_daily", lambda *a, **k: None)
    monkeypatch.setattr(command, "open_source", lambda _: nullcontext(None))
    monkeypatch.setattr(command, "classify_sessions", lambda *a: {})
    monkeypatch.setattr(oc_claude_usage, "read_host", lambda *a, **k: {})
    monkeypatch.setattr(claude, "ingest_claude", lambda *a, **k: {})
    monkeypatch.setattr(turns, "ingest_turns", lambda *a, **k: {})
    monkeypatch.setattr(turns, "reclass", lambda *a, **k: 0)
    monkeypatch.setattr(usage_db_lines, "label_lines", lambda *a: {})
    monkeypatch.setattr(usage_db_phases, "stamp_phases", lambda *a: {})
    monkeypatch.setattr(usage_db_quota, "import_history", lambda *a: {})
    monkeypatch.setattr(usage_db_quota, "sample", lambda *a: {})
    monkeypatch.setattr(command, "seed_prices", lambda *a: None)
    monkeypatch.setattr(command, "price_calls", lambda *a: None)
    for name in ("opencode", "tap", "billing", "refusals"):
        monkeypatch.setattr(command, "ingest_" + name, lambda *a: {})
    def neon(*a):
        store.upsert_call(db, call("retired-neon", MARK - 1))
        return {}, []
    monkeypatch.setattr(command, "ingest_neon", neon)
    # A previous operation on this connection is not part of this build.
    store.upsert_call(db, call("previous", MARK - 1))
    args = SimpleNamespace(program=None, host_db=tmp_path / "host.sqlite", opencode_db=None,
                           projects_root=tmp_path, tap=None, billing=None, proxy_log=None, guard_journal=None)
    receipt = command.build(db, args, MARK - 100, MARK + 100)
    assert receipt["skipped_folded_rows"] == {"calls": 1}
    saved = json.loads(db.execute("SELECT receipt FROM builds").fetchone()[0])
    assert saved["skipped_folded_rows"] == {"calls": 1}


def test_claude_claim_reset_cannot_recreate_a_retired_response_under_a_new_owner(db, tmp_path):
    projects = tmp_path / "projects"
    root = projects / "project"
    root.mkdir(parents=True)
    (root / "fork.jsonl").write_text(json.dumps({
        "type": "assistant", "sessionId": "fork",
        "timestamp": datetime.fromtimestamp(MARK - 10, timezone.utc).isoformat(),
        "message": {"id": "shared", "model": "claude-opus-5-5", "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "cache_read_input_tokens": 2,
                              "cache_creation_input_tokens": 3, "output_tokens": 4}},
    }) + "\n")
    store.upsert_session(db, {"id": "cc-base", "folded_through": MARK})
    claude._ClaudeIngest(db, projects, {}, MARK - 100, MARK + 100)
    db.execute("INSERT INTO claude_ingest_session_calls VALUES ('cc-base','claude:shared',?)", (MARK - 10,))
    # A truncated file can remove its original claim. The retained old-owner
    # bookkeeping, not the deleted calls row, still proves this response retired.
    receipt = claude.ingest_claude(db, projects, {}, MARK - 100, MARK + 100)
    assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == 0
    assert receipt["skipped_folded_rows"] == 1
