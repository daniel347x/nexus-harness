"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P6 (AT-T3-12).

LOCKED contract: [ap:MBG56M] rev 4 (§4.1–§4.3, §5.1 P9/P10, §5.2 N6/N11/N12, §8 T3-P6, §9 AT-T3-12).
Covers:
- "relay" registered in Store.MODULES (12 modules total), RELAY_KINDS + additive PROG_KINDS +
  SEATS_KINDS ("fork.reported") in Store.WRITERS and oc_inbox_agent.RECORD_ONLY.
- Foreign write refused with WriteRefused in both directions.
- All 10 physical relay_* tables + relay_meta enforce CHECK/FK/CAS constraints:
  * relay_series.{scratch_path (populated & NULL), outcome_code IN (0,1,3), outcome_reason,
    outcome_detail, outcome_landing_stop IN ('back','held','destructive'),
    (outcome_code IS NULL) = (outcome_reason IS NULL), interim_*, report_error, owner_boot_id};
  * relay_pieces: (risk='low' AND route IS NULL) OR (risk='high' AND route IN ('decide','tests-first','frontier'))
    — EXPLICITLY asserting route='cheap' on risk='low' is REJECTED by SQLite CHECK (Tower Item 4)!
  * relay_legs.{role, own_sessions_json}, relay_leg_handups.{landing, confidence, flag},
    relay_leg_refs, relay_piece_checks.{verdict incl. 'repair: cheap'},
    relay_audits.{verdict IN ('GO','AMEND','NO-GO'), confidence IN ('high','medium','low')},
    relay_work_order_items, relay_test_runs.
- engine.relay.migrate: refuses live .lock (relay_owner_alive), imports all legacy fields
  (options.scratch, outcome, ended, interim_return, report_error, legs session/own_sessions/attempts),
  preserves (risk='low', route=None), normalizes 'step-down implementer' and 'med'->'medium',
  sets owner_boot_id=NULL, and stamps relay_meta.migrated_at in ONE transaction.
"""
from __future__ import annotations

import fcntl
import importlib
import json
from pathlib import Path
import sqlite3

import pytest

from engine.store import MODULES, WRITERS, Store, WriteRefused
from fixtures.w1_fixtures import T0

S1 = "[ap:SER701]"
S2 = "[ap:SER702]"
P1 = "[ap:PRG701]"
PRM = "[ap:PRM701]"
SOCK1 = "[ap:SCK701]"
SOCK_AUD = "[ap:SCK702]"

EXPECTED_RELAY_TABLES = frozenset({
    "relay_meta",
    "relay_series",
    "relay_standing_lines",
    "relay_pieces",
    "relay_legs",
    "relay_leg_handups",
    "relay_leg_refs",
    "relay_piece_checks",
    "relay_audits",
    "relay_work_order_items",
    "relay_test_runs",
})


def test_at_t3_12_store_modules_event_kinds_and_foreign_write_refusal():
    import oc_inbox_agent
    relay_schema = importlib.import_module("engine.relay.schema")

    assert "relay" in MODULES
    assert set(MODULES) >= {
        "engine", "seats", "meta", "sb", "desk", "alloc", "mark", "msg", "strand", "dk", "prog", "relay"
    }

    expected_relay_events = {
        "relay.series_changed",
        "relay.leg_changed",
        "relay.piece_check_changed",
        "relay.audit_changed",
    }
    expected_prog_events = {
        "prog.card_changed",
        "prog.owed_changed",
        "prog.report_changed",
        "prog.row_changed",
    }
    for kind in expected_relay_events:
        assert WRITERS.get(kind) == ("relay",), f"WRITERS[{kind!r}] must be ('relay',)"
        assert kind in oc_inbox_agent.RECORD_ONLY
    for kind in expected_prog_events:
        assert WRITERS.get(kind) == ("prog",), f"WRITERS[{kind!r}] must be ('prog',)"
        assert kind in oc_inbox_agent.RECORD_ONLY
    assert WRITERS.get("fork.reported") == ("seats",)
    assert "fork.reported" in oc_inbox_agent.RECORD_ONLY

    # Foreign-module writes refused at runtime in both directions
    store = Store.memory()
    relay_schema.ensure(store)
    store.schema("meta.relay_probe", ("CREATE TABLE IF NOT EXISTS meta_relay_probe(id TEXT PRIMARY KEY)",))
    with pytest.raises(WriteRefused):
        with store.write("relay") as tx:
            tx.execute("INSERT INTO meta_relay_probe(id) VALUES ('forbidden')")
    with pytest.raises(WriteRefused):
        with store.write("meta") as tx:
            tx.execute("DELETE FROM relay_meta")


def test_at_t3_12_all_10_tables_check_constraints_reject_cheap_and_cas():
    relay_schema = importlib.import_module("engine.relay.schema")
    relay_store_mod = importlib.import_module("engine.relay.store")

    assert relay_schema.SCHEMA_NAME == "relay"

    store = Store.memory()
    relay_schema.ensure(store)
    tables = {r[0] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
    assert EXPECTED_RELAY_TABLES <= tables

    with store.write("relay") as tx:
        tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))

    # 1. relay_series supports both populated and NULL scratch_path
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

    # Paired outcome CHECK: (outcome_code IS NULL) = (outcome_reason IS NULL) + outcome_code IN (0,1,3)
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET outcome_code=0, outcome_reason=NULL WHERE series_ap=?", (S1,))
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET outcome_code=2, outcome_reason='bad' WHERE series_ap=?", (S1,))
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "UPDATE relay_series SET outcome_code=3, outcome_reason='stop', outcome_landing_stop='bogus' "
                "WHERE series_ap=?", (S1,),
            )

    # 2. relay_pieces CHECK: Tower Item 4 — route='cheap' on risk='low' MUST BE REJECTED!
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) VALUES (?, 'P1', 1, 'low', NULL)",
            (S1,),
        )
        tx.execute(
            "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) VALUES (?, 'P2', 2, 'high', 'tests-first')",
            (S1,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) VALUES (?, 'P3', 3, 'low', 'cheap')",
                (S1,),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route) VALUES (?, 'P4', 4, 'high', NULL)",
                (S1,),
            )

    # 3. relay_legs + relay_leg_handups + relay_leg_refs + relay_piece_checks + relay_audits + work_order + test_runs
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_standing_lines(series_ap, line_id, ordinal, binding, text) "
            "VALUES (?, 'S1', 1, 1, 'Standing rule one')", (S1,),
        )
        tx.execute(
            "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, "
            "agent, status, base_sha, started_at) VALUES (?, 1, 'build', 'step_down_implementer', ?, 'ses_leg1', ?, "
            "'quick-ds41', 'running', ?, ?)",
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
            "'/scratch/s1/run-1.json', ?, ?)",
            (S1, "d" * 64, T0 + 25),
        )

    # Invalid enum values rejected by CHECK
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, agent, status, base_sha, started_at) "
                "VALUES (?, 2, 'build', 'step-down implementer', ?, 'a', 'running', ?, ?)",
                (S1, SOCK1, "1" * 40, T0),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_leg_handups(series_ap, leg_num, attempt, landing, confidence, flag, head_sha, base_sha, "
                "leg_status, recorded_at) VALUES (?, 1, 2, 'next', 'med', 'none', ?, ?, 'credited', ?)",
                (S1, "3" * 40, "1" * 40, T0 + 11),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_audits(series_ap, audit_id, role, socket_ap, verdict, confidence, started_at) "
                "VALUES (?, 'aud-2', 'adjudicator', ?, 'MAYBE', 'high', ?)", (S1, SOCK_AUD, T0 + 21),
            )

    # RelayStore CAS conflict check + normalization of 'step-down implementer' and 'med'->'medium'
    rs = relay_store_mod.RelayStore(store)
    with pytest.raises(Exception):
        rs.finish_series(
            S1, state="series_done", outcome_code=0, outcome_reason="completed",
            finished_at=T0 + 30, expected_version=99,
        )


def test_at_t3_12_relay_migrate_live_lock_refusal_and_full_legacy_import(tmp_path):
    relay_migrate = importlib.import_module("engine.relay.migrate")
    relay_schema = importlib.import_module("engine.relay.schema")

    legacy_dir = tmp_path / "legacy_relay"
    legacy_dir.mkdir()
    legacy_state = {
        "series": S1,
        "program": P1,
        "standing_prompt": PRM,
        "standing_prompt_sha256": "e" * 64,
        "branch": "feat/legacy",
        "base_sha": "1" * 40,
        "head_sha": "4" * 40,
        "record_format": 3,
        "state": "stopped",
        "stop_reason": "audit_amend",
        "started": "2026-12-01T06:00:00Z",
        "ended": "2026-12-01T07:00:00Z",
        "ownerPid": 12345,
        "ownerStart": "999999",
        "outcome": {"code": 3, "reason": "stopped", "detail": "Held on C14a", "landing_stop": "held"},
        "interim_return": {"outcome": {"code": 0, "reason": "audit_running"}, "report": "[ap:INT701]", "consumed": True},
        "report_error": "transient error recorded",
        "options": {"worktree": "/work/legacy_wt", "scratch": "/scratch/legacy_s1"},
        "pieces": [
            {"id": "P1", "risk": "low", "route": None, "state": "done"},
            {"id": "P2", "risk": "high", "route": "frontier", "state": "open"},
        ],
        "legs": [
            {
                "num": 1,
                "phase": "build",
                "role": "step-down implementer",
                "socket": SOCK1,
                "session": "ses_leg_current",
                "own_sessions": ["ses_leg_current", "ses_leg_old"],
                "attempts": [{"session": "ses_leg_attempt0"}],
                "agent": "quick-ds41",
                "status": "landed",
                "base_sha": "1" * 40,
                "head_sha": "4" * 40,
                "started_at": T0 - 500,
                "handups": [
                    {
                        "attempt": 1,
                        "landing": "next",
                        "confidence": "med",
                        "flag": "none",
                        "head_sha": "4" * 40,
                        "base_sha": "1" * 40,
                        "leg_status": "credited",
                        "recorded_at": T0 - 400,
                    }
                ],
            }
        ],
        "audits": [
            {
                "audit_id": "aud-legacy-1",
                "role": "adjudicator",
                "socket": SOCK_AUD,
                "verdict": "NO_GO",
                "confidence": "med",
                "started_at": T0 - 300,
            }
        ],
    }
    (legacy_dir / "SER701.json").write_text(json.dumps(legacy_state), encoding="utf-8")

    # 1. Active .lock held -> migrate refuses with relay_owner_alive and ZERO writes
    lock_file = legacy_dir / "SER701.lock"
    store_locked = Store.memory()
    relay_schema.ensure(store_locked)
    with lock_file.open("w", encoding="utf-8") as lk:
        fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(Exception) as exc_info:
                relay_migrate.migrate(store_locked, relay_dir=legacy_dir, apply=True)
            assert "owner" in str(exc_info.value).lower() or "lock" in str(exc_info.value).lower() or getattr(exc_info.value, "code", "") == "relay_owner_alive"
            assert store_locked.read("SELECT COUNT(*) FROM relay_series")[0][0] == 0
            assert store_locked.read("SELECT value FROM relay_meta WHERE key='migrated_at'") == []
        finally:
            fcntl.flock(lk.fileno(), fcntl.LOCK_UN)

    # 2. Released lock -> atomic import of all fields + normalizations + owner_boot_id=NULL + migrated_at
    store_ok = Store.memory()
    relay_schema.ensure(store_ok)
    res = relay_migrate.migrate(store_ok, relay_dir=legacy_dir, apply=True)
    assert isinstance(res, dict)
    assert len(store_ok.read("SELECT value FROM relay_meta WHERE key='migrated_at'")) == 1

    ser = dict(store_ok.read("SELECT * FROM relay_series WHERE series_ap=?", (S1,))[0])
    assert ser["worktree_path"] == "/work/legacy_wt"
    assert ser["scratch_path"] == "/scratch/legacy_s1"
    assert ser["outcome_code"] == 3
    assert ser["outcome_reason"] == "stopped"
    assert ser["outcome_landing_stop"] == "held"
    assert ser["interim_outcome_reason"] == "audit_running"
    assert ser["interim_report_ap"] == "[ap:INT701]"
    assert ser["interim_consumed"] == 1
    assert ser["report_error"] == "transient error recorded"
    assert ser["finished_at"] is not None
    assert ser["owner_boot_id"] is None, "Stopped migrated legacy row must NOT fabricate owner_boot_id"

    # Low-risk piece keeps route IS NULL (never 'cheap')
    p1_row = dict(store_ok.read("SELECT risk, route FROM relay_pieces WHERE series_ap=? AND piece_id='P1'", (S1,))[0])
    assert p1_row == {"risk": "low", "route": None}

    # Leg role normalized & own_sessions_json merges session + own_sessions + attempts
    leg = dict(store_ok.read("SELECT role, session_id, own_sessions_json FROM relay_legs WHERE series_ap=? AND leg_num=1", (S1,))[0])
    assert leg["role"] == "step_down_implementer"
    assert leg["session_id"] == "ses_leg_current"
    assert {"ses_leg_current", "ses_leg_old", "ses_leg_attempt0"} <= set(json.loads(leg["own_sessions_json"]))

    # Handup confidence 'med' -> 'medium'; audit 'NO_GO' -> 'NO-GO' and 'med' -> 'medium'
    hu = dict(store_ok.read("SELECT confidence FROM relay_leg_handups WHERE series_ap=? AND leg_num=1", (S1,))[0])
    assert hu["confidence"] == "medium"
    au = dict(store_ok.read("SELECT verdict, confidence FROM relay_audits WHERE series_ap=? AND audit_id='aud-legacy-1'", (S1,))[0])
    assert au == {"verdict": "NO-GO", "confidence": "medium"}
