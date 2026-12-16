"""The relay's v2 physical contract: sixteen ``relay_*`` tables, their CHECK/FK constraints, and legacy refusal.

Destination 2's breaking step (floors 2/2) drops ``relay_meta``, every legacy ``owner_*`` column, the
stall/unknown limits, the ``first_input_*``/wait columns, and all event emission; it adds the
``attempt_num``/``m1_message_id``/``back_message_id`` stage-CAS columns. Format-1/2 rows stay readable
as terminal history and are refused for creation, step and resume (``RelayLegacyFormat``).
"""
from __future__ import annotations

import importlib
import json
import sqlite3

import pytest

from engine.store import MODULES, SCHEMA_CODE_VERSIONS, Store, WriteRefused
from engine.relay.schema import RELAY_SCHEMA
from engine.relay.store import RelayConflict, RelayInvalidRecord, RelayLegacyFormat, RelayStore

S1 = "[ap:SER701]"
S2 = "[ap:SER702]"
P1 = "[ap:PRG701]"
PRM = "[ap:PRM701]"
SOCK1 = "[ap:SCK701]"
SOCK_AUD = "[ap:SCK702]"
T0 = 1_800_000_000.0

EXPECTED_RELAY_TABLES = frozenset({
    "relay_series",
    "relay_standing_lines",
    "relay_pieces",
    "relay_legs",
    "relay_leg_attempts",
    "relay_unstarted_legs",
    "relay_leg_handups",
    "relay_leg_refs",
    "relay_evaluations",
    "relay_piece_check_phases",
    "relay_piece_checks",
    "relay_audits",
    "relay_work_order_items",
    "relay_test_runs",
    "relay_acceptance_recordings",
    "relay_series_orders",
})

DROPPED_SERIES_COLUMNS = ("owner_pid", "owner_start", "owner_boot_id", "stall_minutes", "unknown_minutes")
DROPPED_LEG_COLUMNS = ("unknown_since", "last_wait_code", "last_wait_text", "stall_status", "stall_detail",
                       "stall_value_json", "first_input_session", "first_input_answer", "first_input_witness_json",
                       "first_input_retained", "first_input_at")
DROPPED_CHECK_COLUMNS = ("unknown_since", "last_wait_code", "last_wait_text")
DROPPED_AUDIT_COLUMNS = DROPPED_CHECK_COLUMNS + ("first_input_session", "first_input_answer",
                                                "first_input_witness_json", "first_input_retained", "first_input_at")


def columns(store, table):
    return {row["name"]: dict(row) for row in store.read(f"PRAGMA table_info({table})")}


def relay_schema():
    return importlib.import_module("engine.relay.schema")


def test_relay_is_one_kept_v2_module_with_exactly_sixteen_tables():
    assert "relay" in MODULES
    assert SCHEMA_CODE_VERSIONS["relay"] == (2, "kept")
    assert len(RELAY_SCHEMA) == 2
    assert all("state_json" not in sql and "json_extract(" not in sql.lower() for step in RELAY_SCHEMA for sql in step)

    store = Store.memory()
    assert relay_schema().ensure(store) == 2
    tables = {row[0] for row in store.read("SELECT name FROM sqlite_master WHERE name LIKE 'relay_%' AND type='table'")}
    assert tables == EXPECTED_RELAY_TABLES
    assert "relay_meta" not in tables
    floors = dict(store.read("SELECT name, version, min_writer_version, min_reader_version "
                             "FROM engine_schema WHERE name='relay'")[0])
    assert floors == {"name": "relay", "version": 2, "min_writer_version": 2, "min_reader_version": 2}
    assert relay_schema().ensure(store) == 2


def test_foreign_module_writes_are_refused_in_both_directions():
    store = Store.memory()
    relay_schema().ensure(store)
    with store.write("engine") as tx:
        tx.execute("CREATE TABLE IF NOT EXISTS engine_relay_probe(id TEXT PRIMARY KEY)")
    with pytest.raises(WriteRefused):
        with store.write("relay") as tx:
            tx.execute("INSERT INTO engine_relay_probe(id) VALUES ('forbidden')")
    with pytest.raises(WriteRefused):
        with store.write("engine") as tx:
            tx.execute("DELETE FROM relay_standing_lines")
    assert "engine_relay_probe" not in {row[0] for row in store.read(
        "SELECT name FROM sqlite_master WHERE name LIKE 'relay_%'")}


def test_v2_drops_the_legacy_columns_and_adds_the_stage_cas_columns():
    store = Store.memory()
    relay_schema().ensure(store)
    for table, dropped in (("relay_series", DROPPED_SERIES_COLUMNS), ("relay_legs", DROPPED_LEG_COLUMNS),
                           ("relay_piece_checks", DROPPED_CHECK_COLUMNS), ("relay_audits", DROPPED_AUDIT_COLUMNS)):
        present = columns(store, table)
        assert not set(dropped) & set(present), (table, sorted(set(dropped) & set(present)))
    for table in ("relay_legs", "relay_piece_checks", "relay_audits"):
        present = columns(store, table)
        assert present["attempt_num"]["notnull"] == 1
        assert present["attempt_num"]["dflt_value"] == "1"
        assert present["m1_message_id"]["notnull"] == 0 and present["m1_message_id"]["dflt_value"] is None
        assert present["back_message_id"]["notnull"] == 0 and present["back_message_id"]["dflt_value"] is None
    # The terminal format-1/2 history stays readable, so the CHECK keeps all three formats.
    series_columns = columns(store, "relay_series")
    assert "record_format" in series_columns
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
                "worktree_path, record_format, state, started_at, updated_at) "
                "VALUES (?,?,?,?,?,4,'running',?,?)",
                (S1, P1, PRM, "a" * 64, "/work/wt1", T0, T0),
            )


def test_relay_series_pair_checks_and_typed_columns_reject_bad_values():
    store = Store.memory()
    relay_schema().ensure(store)
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
            "worktree_path, scratch_path, branch, base_sha, head_sha, state, started_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (S1, P1, PRM, "a" * 64, "/work/wt1", "/scratch/s1", "feat/s1", "1" * 40, "1" * 40, "running", T0, T0),
        )
        tx.execute(
            "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
            "worktree_path, scratch_path, branch, base_sha, head_sha, state, started_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (S2, P1, PRM, "b" * 64, "/work/wt2", None, "feat/s2", "2" * 40, "2" * 40, "running", T0, T0),
        )
    assert dict(store.read("SELECT scratch_path FROM relay_series WHERE series_ap=?", (S2,))[0]) == {"scratch_path": None}

    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET outcome_code=0, outcome_reason=NULL WHERE series_ap=?", (S1,))
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET outcome_code=2, outcome_reason='bad' WHERE series_ap=?", (S1,))
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET outcome_code=3, outcome_reason='stop', "
                       "outcome_landing_stop='bogus' WHERE series_ap=?", (S1,))
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET state='finished' WHERE series_ap=?", (S1,))


def test_relay_pieces_check_the_risk_route_pair_and_reject_a_cheap_route():
    store = Store.memory()
    relay_schema().ensure(store)
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
            "worktree_path, state, started_at, updated_at) VALUES (?,?,?,?,?,'running',?,?)",
            (S1, P1, PRM, "a" * 64, "/work/wt1", T0, T0),
        )
        tx.execute(
            "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) VALUES (?, 'P1', 1, 'low', NULL)",
            (S1,),
        )
        tx.execute(
            "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) "
            "VALUES (?, 'P2', 2, 'high', 'tests-first')", (S1,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) "
                "VALUES (?, 'P3', 3, 'low', 'cheap')", (S1,),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) "
                "VALUES (?, 'P4', 4, 'high', NULL)", (S1,),
            )


def test_leg_handup_ref_check_audit_and_work_order_rows_accept_typed_values():
    store = Store.memory()
    relay_schema().ensure(store)
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
            "worktree_path, state, started_at, updated_at) VALUES (?,?,?,?,?,'running',?,?)",
            (S1, P1, PRM, "a" * 64, "/work/wt1", T0, T0),
        )
        tx.execute("INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) "
                   "VALUES (?, 'P1', 1, 'low', NULL)", (S1,))
        tx.execute("INSERT INTO relay_standing_lines(series_ap, line_id, ordinal, binding, text) "
                   "VALUES (?, 'S1', 1, 1, 'Standing rule one')", (S1,))
        tx.execute(
            "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, "
            "agent, status, base_sha, started_at, attempt_num) "
            "VALUES (?, 1, 'build', 'step_down_implementer', ?, 'ses_leg1', ?, 'quick-ds41', 'running', ?, ?, 1)",
            (S1, SOCK1, json.dumps(["ses_leg1", "ses_prev1"]), "1" * 40, T0),
        )
        tx.execute(
            "INSERT INTO relay_leg_handups(series_ap, leg_num, attempt, landing, confidence, flag, head_sha, base_sha, "
            "leg_status, recorded_at) VALUES (?, 1, 1, 'next', 'medium', 'none', ?, ?, 'credited', ?)",
            (S1, "3" * 40, "1" * 40, T0 + 10),
        )
        tx.execute(
            "INSERT INTO relay_leg_refs(series_ap, leg_num, attempt, seq, ref_kind, line_id, detail) "
            "VALUES (?, 1, 1, 1, 'stale_line', 'S1', 'Clarified in leg 1')", (S1,),
        )
        tx.execute(
            "INSERT INTO relay_piece_checks(series_ap, check_id, piece_id, leg_num, phase, verdict, opened_at) "
            "VALUES (?, 'chk-1', 'P1', 1, 'applied', 'repair: cheap', ?)", (S1, T0 + 15),
        )
        tx.execute(
            "INSERT INTO relay_audits(series_ap, audit_id, role, socket_ap, verdict, confidence, started_at) "
            "VALUES (?, 'aud-1', 'adjudicator', ?, 'NO-GO', 'medium', ?)", (S1, SOCK_AUD, T0 + 20),
        )
        tx.execute(
            "INSERT INTO relay_work_order_items(series_ap, audit_id, item_id, piece_id, severity, status, summary) "
            "VALUES (?, 'aud-1', 'WO-1', 'P1', 'blocker', 'open', 'Fix constraint')", (S1,),
        )
        tx.execute(
            "INSERT INTO relay_test_runs(run_id, series_ap, leg_num, scope_kind, test_selector, exit_code, "
            "passed, failed, errors, duration_s, artifact_path, artifact_sha256, recorded_at) "
            "VALUES ('run-1', ?, 1, 'landing', 'scripts/test_t3_p6_relay_store.py', 0, 5, 0, 0, 1.25, "
            "'/scratch/s1/run-1.json', ?, ?)", (S1, "d" * 64, T0 + 25),
        )
    check = dict(store.read("SELECT verdict FROM relay_piece_checks WHERE series_ap=?", (S1,))[0])
    assert check == {"verdict": "repair: cheap"}

    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, agent, status, base_sha, "
                "started_at) VALUES (?, 2, 'build', 'step-down implementer', ?, 'a', 'running', ?, ?)",
                (S1, SOCK1, "1" * 40, T0),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_leg_handups(series_ap, leg_num, attempt, landing, confidence, flag, head_sha, "
                "base_sha, leg_status, recorded_at) VALUES (?, 1, 2, 'next', 'med', 'none', ?, ?, 'credited', ?)",
                (S1, "3" * 40, "1" * 40, T0 + 11),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_audits(series_ap, audit_id, role, socket_ap, verdict, confidence, started_at) "
                "VALUES (?, 'aud-2', 'adjudicator', ?, 'MAYBE', 'high', ?)", (S1, SOCK_AUD, T0 + 21),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_work_order_items(series_ap, audit_id, item_id, severity, summary) "
                "VALUES (?, 'aud-1', 'WO-2', 'urgent', 'Not a severity')", (S1,),
            )


def test_relay_store_cas_conflict_rolls_back_every_write():
    store = Store.memory()
    relay_schema().ensure(store)
    rs = RelayStore(store, clock=lambda: T0)
    rs.create_series(S1, program_ap=P1, standing_prompt_ap=PRM, standing_prompt_sha256="a" * 64,
                     worktree_path="/work/wt1", pieces=[{"id": "P1", "risk": "low", "route": None}])
    before = {table: [dict(row) for row in store.read(f"SELECT * FROM {table}")]
              for table in ("relay_series", "relay_pieces", "relay_standing_lines", "relay_series_orders")}
    with pytest.raises(RelayConflict):
        rs.finish_series(S1, state="series_done", outcome_code=0, outcome_reason="completed",
                         finished_at=T0 + 30, expected_version=99)
    after = {table: [dict(row) for row in store.read(f"SELECT * FROM {table}")] for table in before}
    assert after == before


def test_create_series_refuses_legacy_and_unknown_formats_before_any_write():
    store = Store.memory()
    relay_schema().ensure(store)
    rs = RelayStore(store, clock=lambda: T0)
    for record_format in (1, 2):
        with pytest.raises(RelayLegacyFormat) as raised:
            rs.create_series(S1, program_ap=P1, standing_prompt_ap=PRM, standing_prompt_sha256="a" * 64,
                             worktree_path="/work/wt1", record_format=record_format)
        assert raised.value.code == "legacy_format"
        assert "legacy_format" in str(raised.value)
    for record_format in (0, 4, True, "3"):
        with pytest.raises(RelayInvalidRecord):
            rs.create_series(S1, program_ap=P1, standing_prompt_ap=PRM, standing_prompt_sha256="a" * 64,
                             worktree_path="/work/wt1", record_format=record_format)
    assert store.read("SELECT * FROM relay_series") == []


def test_terminal_format_2_history_stays_readable_and_refuses_resume():
    store = Store.memory()
    relay_schema().ensure(store)
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
            "worktree_path, record_format, state, outcome_code, outcome_reason, outcome_detail, started_at, "
            "updated_at, finished_at) VALUES (?,?,?,?,?,2,'series_done',0,'completed','Done',?,?,?)",
            (S1, P1, PRM, "a" * 64, "/work/legacy", T0, T0, T0 + 60),
        )
    rs = RelayStore(store, clock=lambda: T0 + 120)
    root = rs.get_series(store, S1)
    assert (root["record_format"], root["state"], root["outcome_code"]) == (2, "series_done", 0)
    assert [row["series_ap"] for row in rs.list_series(store)] == [S1]
    assert RelayStore.load_series_snapshot(store, S1)["series"]["record_format"] == 2
    for action in (lambda: rs.resume_series(S1),
                   lambda: rs.apply_resume(S1, expected_version=root["version"], pieces=[])):
        with pytest.raises(RelayLegacyFormat) as raised:
            action()
        assert raised.value.code == "legacy_format"
    assert rs.get_series(store, S1)["version"] == root["version"]
