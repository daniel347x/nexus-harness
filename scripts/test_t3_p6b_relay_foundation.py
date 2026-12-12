"""Focused rev 7 relay foundation, CAS recovery, real snapshot import and fixed-query Room proofs."""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3

import pytest

from engine.meta import Meta
from engine.relay.migrate import migrate
from engine.relay.schema import RELAY_SCHEMA, ensure
from engine.relay.store import RelayConflict, RelayInvalidRecord, RelayNotMigrated, RelayOwnerAlive, RelayStore
from engine.room import Room
from engine.store import Store

S = "[ap:SER901]"
P = "[ap:PRG901]"
PROMPT = "[ap:PRM901]"
UUID = "12345678-1234-1234-1234-123456789abc"
T = 1796108400.0


@pytest.fixture
def store(tmp_path):
    with Store.memory() as db:
        migrate(db, relay_dir=tmp_path / "empty", apply=True, now=T)
        yield db


def piece(name="P1", **values):
    return {"id": name, "risk": "low", "route": None, **values}


def create(db, series=S, **values):
    return RelayStore(db, clock=lambda: T).create_series(
        series, program_ap=P, standing_prompt_ap=PROMPT, standing_prompt_sha256="a" * 64,
        worktree_path="/work/relay", **values)


def room(db):
    return Room.over(db, meta=Meta(db, feeds={}, clock=lambda: T), clock=lambda: T)


def rows(db, table):
    return [dict(row) for row in db.read(f"SELECT * FROM {table}")]


def domain(db):
    return {table: rows(db, table) for table in (
        "relay_meta", "relay_series", "relay_standing_lines", "relay_pieces", "relay_legs", "relay_leg_attempts",
        "relay_unstarted_legs", "relay_leg_handups", "relay_leg_refs", "relay_evaluations", "relay_piece_check_phases",
        "relay_piece_checks", "relay_audits", "relay_work_order_items", "relay_test_runs",
        "relay_acceptance_recordings", "relay_series_orders")}


def test_exact_table_families_nullable_roots_and_typed_creation(store):
    tables = {row[0] for row in store.read("SELECT name FROM sqlite_master WHERE name LIKE 'relay_%' AND type='table'")}
    assert len(tables) == 17
    assert all("state_json" not in sql and "json_extract(" not in sql.lower() for step in RELAY_SCHEMA for sql in step)
    rs = RelayStore(store, clock=lambda: T)
    rs.create_series(
        S, program_ap=P, standing_prompt_ap=PROMPT, standing_prompt_sha256="a" * 64, worktree_path="/work/relay",
        unit_ap=" T6 scratch unit ", series_num=2, clause_ap="[ap:CLA901]", first_header={"kind": "build"},
        options={"round": True, "legs": 30, "scratch": "/scratch/relay", "audit": "[ap:AUD901]"},
        plan_series={"push": "required", "allowed_paths": ["scripts/**"], "acceptance_files": ["a.py"],
                     "tests": {"run": "test a.py", "paths": ["test_a.py"]}},
        cast={"step_down": ["quick-worker"], "finder": "finder-agent"},
        audit_sockets={"finder": UUID}, piece_check={"armed": True, "ruling": "[ap:RUL901]"},
        initial_git={"status": "unknown", "detail": "No repository"},
        acceptance_baseline={"status": "available", "value": {"a.py": None}},
        acceptance_recordings=[{"kind": "arming", "paths": [{"path": "a.py", "new_sha256": "b" * 64}]}],
        pieces=[piece(done_when=[{"id": "D1", "kind": "test", "run": "test a.py", "expect": {"exit": 0}},
                                {"id": "D2", "kind": "review", "text": "Inspect the output"}],
                      after=["P0"], touches=["a.py"], tests=["test_a.py"], size={"calls": 2, "land_by": 3})],
        initial_leg={"leg_num": 1, "role": "STEP_DOWN_IMPLEMENTER", "socket_ap": UUID, "status": "prepared"})
    root = rs.get_series(store, S)
    assert root["unit_ap"] == "T6 scratch unit"
    assert root["branch"] is root["base_sha"] is root["head_sha"] is None
    assert root["scratch_path"] == "/scratch/relay"
    assert root["round_mode"] == 1 and root["leg_cap"] == 30
    assert root["record_format"] == 3
    assert rs.list_pieces(store, S)[0]["done_when"][0]["expect"] == {"exit": 0}
    assert rs.list_pieces(store, S)[0]["depends_on"] == ["P0"]
    assert rs.list_legs(store, S)[0]["socket_ap"] == UUID
    assert rs.list_acceptance_recordings(store, S)[0]["path_changes"][0]["new_sha256"] == "b" * 64


@pytest.mark.parametrize("table,column", [
    ("relay_series", "prescreen_ap"), ("relay_series", "report_ap"), ("relay_series", "report_detail_ap"),
    ("relay_series", "interim_report_ap"), ("relay_series", "audit_deferred_report_ap"),
    ("relay_series", "audit_superseded_by_ap"), ("relay_series", "audit_covered_by_report_ap"),
    ("relay_pieces", "reopened_check_ap"), ("relay_piece_checks", "application_ap"),
    ("relay_series_orders", "check_ap"),
])
def test_all_ten_capture_adoption_columns_accept_uuid_and_reject_bad_handles(store, table, column):
    create(store, pieces=[piece()])
    rs = RelayStore(store)
    rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1)
    rs.append_series_order(S, order_kind="reopen", piece_id="P1")
    with store.write("relay") as tx:
        tx.execute(f"UPDATE {table} SET {column} = ?", (UUID,))
    assert rows(store, table)[0][column] == UUID
    for bad in ("12345678", UUID.upper(), "not a handle"):
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("relay") as tx:
                tx.execute(f"UPDATE {table} SET {column} = ?", (bad,))


@pytest.mark.parametrize("column", [
    "program_ap", "standing_prompt_ap", "clause_ap", "ruling_ap", "audit_dock_ap", "piece_check_ruling_ap",
    "audit_covered_by_series_ap",
])
def test_true_ap_only_columns_remain_strict(store, column):
    create(store)
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute(f"UPDATE relay_series SET {column} = ?", (UUID,))


@pytest.mark.parametrize("bad", [
    [{"kind": "test", "run": "test a.py"}],
    [{"id": "D1", "kind": "test", "run": "test a.py"}],
    [{"id": "D1", "kind": "test", "run": "test a.py", "expect": {}}],
    [{"id": "D1", "kind": "test", "run": 3}],
    [{"id": "D1", "kind": "test", "run": "test a.py", "expect": {"exit": True}}],
    [{"id": "D1", "kind": "test", "run": "test a.py", "expect": {"unknown": 0}}],
    [{"id": "D1", "kind": "review", "text": "Review", "extra": True}],
    [5],
])
def test_typed_done_when_fails_closed(store, bad):
    before = domain(store)
    with pytest.raises(RelayInvalidRecord):
        create(store, pieces=[piece(done_when=bad)])
    assert domain(store) == before


def test_resume_retires_and_reactivates_without_deleting_checked_history(store):
    create(store, pieces=[piece("P1"), piece("P2"), piece("P3")])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_piece_check(S, check_id="C2", piece_id="P2", leg_num=1, socket_ap=UUID)
    rs.update_piece(S, "P2", state="handed_up", step_up_pending=True, step_up_reason="Needs help", spills=2)
    root = rs.get_series(store, S)
    rs.apply_resume(S, expected_version=root["version"], pieces=[piece("P1"), piece("P3")])
    current = {row["piece_id"]: row for row in rs.list_pieces(store, S)}
    assert current["P2"]["state"] == "retired"
    assert (current["P2"]["step_up_pending"], current["P2"]["step_up_reason"], current["P2"]["spills"]) == (0, None, 0)
    assert rs.list_piece_checks(store, S)[0]["check_id"] == "C2"
    assert any(row["state"] == "retired" for row in room(store).relay_pieces(S)["items"])
    assert any(row["state"] == "retired" for row in room(store).relay_snapshot(S)["data"]["pieces"])
    rs.apply_resume(S, expected_version=rs.get_series(store, S)["version"], pieces=[piece("P1"), piece("P2")])
    assert {row["piece_id"]: row["state"] for row in rs.list_pieces(store, S)} == {
        "P1": "open", "P2": "open", "P3": "retired"}
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("relay") as tx:
            tx.execute("DELETE FROM relay_pieces WHERE series_ap = ? AND piece_id = 'P2'", (S,))


@pytest.mark.parametrize("state", ["done", "reopened"])
def test_resume_omitted_closed_piece_and_stale_cas_are_zero_writes(store, state):
    create(store, pieces=[piece()])
    rs = RelayStore(store)
    rs.update_piece(S, "P1", state=state)
    before = domain(store)
    with pytest.raises(RelayInvalidRecord):
        rs.apply_resume(S, expected_version=rs.get_series(store, S)["version"], pieces=[])
    assert domain(store) == before
    with pytest.raises(RelayConflict):
        rs.apply_resume(S, expected_version=999, pieces=[piece()])
    assert domain(store) == before


def test_series_owner_cancel_cast_prescreen_audit_and_finish_resume(store):
    create(store)
    rs = RelayStore(store, clock=lambda: T)
    pid, start, boot = rs.current_owner_witness()
    rs.claim_owner(S, owner_pid=pid, owner_start=start, owner_boot_id=boot, expected_version=1)
    with pytest.raises(RelayOwnerAlive):
        rs.claim_owner(S, owner_pid=pid + 1, owner_start=start, owner_boot_id=boot)
    rs.request_cancel(S)
    rs.update_cast(S, step_down=["worker"], step_up=["frontier"], piece_check=["checker"], finder="finder")
    assert json.loads(rs.get_series(store, S)["cast_step_up_json"]) == ["frontier"]
    rs.begin_close(S, code=0, reason="completed")
    rs.set_prescreen_pending(S, run_id="prescreen-1")
    rs.record_prescreen(S, prescreen_ap=UUID, open_handle=UUID, summary={"passed": 3}, clean=True)
    rs.update_series_audit(S, audit_status="running", audit_finder_slot_after="Rendered finder",
                           audit_adjudicator_slot_after="Rendered adjudicator", audit_verdict_socket_ap=UUID)
    rs.update_series_audit(S, audit_finder_slot_done=True, audit_adjudicator_slot_done=True, audit_slots_filled=True)
    rs.update_series(S, report_detail_ap=UUID, evidence_home_ap=UUID, series_git_files=["a.py"])
    rs.set_interim_return(S, report_ap=UUID)
    rs.consume_interim_return(S)
    rs.finish_series(S, outcome_code=0, outcome_reason="completed", report_ap=UUID)
    assert not rs.owner_is_alive(rs.get_series(store, S))
    finished = rs.get_series(store, S)["finished_at"]
    rs.resume_series(S, ruling_ap="[ap:RUL901]")
    row = rs.get_series(store, S)
    assert row["cancel_requested"] == 0 and row["outcome_reason"] is None and row["report_ap"] is None
    assert row["finished_at"] == finished and row["ruling_ap"] == "[ap:RUL901]"
    rs.release_owner(S)


def test_live_attempts_leg_recovery_evaluations_and_atomic_credit(store):
    create(store, pieces=[piece()])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_leg(S, leg_num=1, role="STEP_DOWN_IMPLEMENTER", socket_ap=UUID, status="prepared",
                header={"pieces": ["P1"]}, agent_list=["worker"])
    for fields in (
        {"agent": "worker", "status": "imported", "started_at": T},
        {"agent": "", "status": "starting", "started_at": T},
        {"agent": "worker", "status": "starting", "started_at": None},
    ):
        with pytest.raises(RelayInvalidRecord):
            rs.record_leg_attempt(S, 1, **fields)
    rs.record_leg_attempt(S, 1, agent="worker", status="running", session_id="ses_attempt", started_at=T)
    rs.update_leg(S, 1, agent="worker", status="running", session_id="ses_current",
                  first_input_session="ses_current", first_input_witness={"message": "msg_1"}, first_input_retained=True,
                  back_phase="prepared", back_scope=["P1"], back_counts={"C1": 1},
                  destructive_ruling={"ruling": "[ap:RUL901]", "findings": ["Only this finding"]},
                  git_acceptance={"a.py": None}, facts_calls=3, facts_tokens={"input": 123})
    leg = rs.list_legs(store, S)[0]
    assert set(json.loads(leg["own_sessions_json"])) == {"ses_attempt", "ses_current"}
    assert json.loads(leg["git_acceptance_json"]) == {"a.py": None}
    rs.upsert_evaluation(S, 1, 1, git_integrity=[{"path": "test_a.py", "changed": True}],
                         facts_done_when_items=[{"id": "D1"}], evidence_json_path=["evaluation"], evidence_bytes=8)
    rs.upsert_evaluation(S, 1, 1, receipts_status="available", summary_written=True)
    assert rs.list_evaluations(store, S)[0]["git_integrity"][0]["path"] == "test_a.py"
    before = domain(store)
    with pytest.raises(RelayConflict):
        rs.credit_landing(S, 1, 1, expected_version=999, pieces_done=["P1"])
    assert domain(store) == before
    rs.credit_landing(S, 1, 1, head_sha="b" * 40, pieces_done=["P1"],
                      leg_flags=[{"id": "C11", "step_up": {"piece": "P1", "reason": "Measured result"},
                                  "data": {"checks": ["D1"]}}],
                      acceptance_recording={"kind": "P0", "paths": ["a.py"], "after": {"a.py": {"sha256": "c" * 64}}})
    assert rs.get_series(store, S)["credited_head_sha"] == "b" * 40
    rs.update_leg(S, 1, head_sha="e" * 40, ended_at=T)
    rs.update_leg(S, 1, status=None, session_id=None, own_sessions=None, head_sha=None, ended_at=None)
    leg = rs.list_legs(store, S)[0]
    assert leg["status"] == "processed" and leg["session_id"] == "ses_current"
    assert leg["head_sha"] == "e" * 40 and leg["ended_at"] == T
    assert rs.list_evaluations(store, S)[0]["credited"] == 1
    assert rs.list_pieces(store, S)[0]["state"] == "done"
    assert rs.list_series_orders(store, S)[0]["step_up"] == {"piece": "P1", "reason": "Measured result"}
    rs.record_handup(S, 1, landing="continues", confidence="med", head_sha="d" * 40, leg_status="back")
    assert rs.get_series(store, S)["head_sha"] == "d" * 40
    assert rs.get_series(store, S)["credited_head_sha"] == "b" * 40
    rs.record_handup(S, 1, landing="done", confidence="high", head_sha=None, base_sha=None)
    assert rs.get_series(store, S)["credited_head_sha"] == "b" * 40


def test_piece_check_phase_observation_audit_slot_and_archive_resume(store):
    create(store, pieces=[piece()])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, status="prepared")
    rs.record_leg_attempt(S, 1, agent="worker", status="start_refused", started_at=T)
    rs.set_piece_check_phase(S, leg_num=1, evaluation_num=1, queue=["P1"], reasons={"P1": "Boundary"})
    rs.update_piece_check_phase(S, current_check_id="C1", resolved=["P0"])
    rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1, check_num=2, evaluation_num=1,
                        kind="repair", reason="Boundary", pins={"from": "a", "to": "b", "prompt": "c"})
    rs.update_piece_check(S, "C1", phase="followup", socket_ap=UUID, observation_value={"event": "landed"},
                          observation_published=True, observation_error=None, application_ap=UUID)
    rs.submit_piece_check(S, "C1", verdict={"piece": "P1", "verdict": "accept", "reason": "Verified"},
                          findings_text="No findings", socket_ap=UUID)
    rs.open_audit(S, audit_id="finder", role="finder", socket_ap=UUID)
    rs.update_audit_slot(S, "finder", slot_phase="running", slot_filled=True, first_input_witness={"session": "ses_1"})
    rs.complete_finder(S, "finder")
    rs.open_audit(S, audit_id="adjudicator", role="adjudicator", socket_ap=UUID)
    rs.record_audit_verdict(S, "adjudicator", verdict="NO_GO", confidence="med",
                            work_order_items=[{"id": "W1", "severity": "high", "summary": "Address boundary"}])
    rs.apply_resume(S, expected_version=rs.get_series(store, S)["version"], finish_piece_check_phase=True,
                    archive_unstarted_leg_num=1, reopen_orders=[{"piece": "P1", "ruling": "[ap:RUL901]", "check": UUID}],
                    standing_lines=[{"line_id": "S1", "text": "Keep the boundary", "binding": True}],
                    plan_series={"push": "none"}, cast_updates={"step_down": ["worker"]},
                    audit_deferred=True, deferred_report_ap=UUID)
    assert rs.get_piece_check_phase(store, S)["transitioned"] == 1
    assert rs.list_unstarted_legs(store, S)[0]["attempts"][0]["status"] == "start_refused"
    assert rs.list_legs(store, S) == []
    assert rs.list_pieces(store, S)[0]["reopened_check_ap"] == UUID
    rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, status="prepared")
    rs.defer_or_archive_leg(S, 1, step_up_unavailable={"agents": ["worker"], "detail": "Provider unavailable"})
    assert len(rs.list_unstarted_legs(store, S)) == 2
    assert rs.list_work_order_items(store, S)[0]["item_id"] == "W1"


@pytest.mark.parametrize("action", [
    lambda rs: rs.update_series(S, clean=False, expected_version=999),
    lambda rs: rs.update_piece(S, "P1", state="done", expected_version=999),
    lambda rs: rs.update_leg(S, 1, status="landed", expected_version=999),
    lambda rs: rs.update_piece_check(S, "C1", phase="running", expected_version=999),
    lambda rs: rs.update_piece_check_phase(S, active=False, expected_version=999),
    lambda rs: rs.update_audit_slot(S, "A1", slot_phase="done", expected_version=999),
])
def test_every_versioned_table_rejects_stale_cas_without_rows_or_events(store, action):
    create(store, pieces=[piece()])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, agent="worker")
    rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1)
    rs.set_piece_check_phase(S)
    rs.open_audit(S, audit_id="A1", role="finder", socket_ap=UUID)
    before = domain(store)
    events = rows(store, "engine_events")
    with pytest.raises(RelayConflict):
        action(rs)
    assert domain(store) == before
    assert rows(store, "engine_events") == events


def production(series=S, **values):
    """A production-shaped relay-series/1 record, intentionally not the canonical AT-T3-12 shape."""
    return {
        "schema": "relay-series/1", "series": series, "program": P, "unit": "T6 scratch unit", "n": 2,
        "standing_prompt": {"ap": PROMPT, "sha256": "a" * 64}, "created": "2026-12-01T06:00:00Z",
        "ended": "2026-12-01T07:00:00Z", "options": {"worktree": "/work/relay", "scratch": None, "round": True},
        "branch": None, "base": None, "head": None, "initial_git": {"status": "unknown", "detail": "No git"},
        "plan": {"series": {"push": "none"}, "pieces": [piece(done_when=[
            {"id": "D1", "kind": "check", "run": "check a.py", "expect": {"stdout_contains": "ok"}}])]},
        "outcome": {"code": 3, "reason": "stopped", "detail": "Ready to resume"}, **values}


def write_record(directory, value, name="record.json"):
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(json.dumps(value), encoding="utf-8")


def test_real_snapshot_all_typed_recovery_fields_and_idempotent_import(tmp_path):
    legacy = tmp_path / "legacy"
    record = production(
        prescreen=UUID, report=UUID, report_detail=UUID,
        prescreen_run={"open_handle": UUID, "base": "a" * 40, "head": "b" * 40, "summary": {"passed": 2}},
        interim_return={"outcome": {"code": 0, "reason": "audit_running"}, "report": UUID},
        audit={"verdict": "deferred", "covered_by": {"series": "[ap:OLD901]", "report": UUID}},
        audit_sockets={"finder": UUID, "adjudicator": UUID},
        audit_progress={"slots": {"finder": {"after": "Finder rendered", "done": True},
                                  "adjudicator": {"after": "Adjudicator rendered", "done": False}}},
        deferred_audit={"report": UUID, "superseded_by": UUID},
        flags=[{"id": "C11", "data": {"nested": ["one", "two"]}, "step_up": {"piece": "P1", "reason": "Measured"}}],
        acceptance_recordings=[{"kind": "rerecorded", "paths": [
            {"path": "a.py", "old_sha256": None, "new_sha256": "c" * 64}], "after_landing": [1, 1]}],
        reopen_orders=[{"piece": "P1", "ruling": "[ap:RUL901]", "check": UUID}],
        legs=[{"leg": 1, "phase": "processed", "socket": UUID, "header": {"role": "STEP_DOWN_IMPLEMENTER",
                "pieces": ["P1"]}, "start": "2026-12-01T06:00:00Z", "end": "2026-12-01T06:30:00Z",
               "session": "ses_current", "agent": "worker", "git": {"base": "a" * 40, "head": "b" * 40,
                "acceptance": {"a.py": "c" * 64}}, "facts": {"totals": {"calls": 3}, "sessions": ["ses_current"]},
               "attempts": [{"session": "ses_imported"}],
               "evaluations": [{"n": 1, "git": {"status": "available", "value": {
                   "integrity": [{"path": "test_a.py", "changed": True}]}}}],
               "addendum": {"landing": "next", "confidence": "med", "flag": "none", "pieces_done": ["P1"]}}],
        piece_checks=[{"id": "C1", "piece": "P1", "leg": 1, "phase": "resolved", "socket": UUID,
                       "application": UUID, "action": "release", "verdict": {"piece": "P1", "verdict": "accept",
                       "reason": "Measured"}, "observation": {"value": {"kind": "landed"}, "published": True}}])
    write_record(legacy, record)
    with Store.memory() as db:
        result = migrate(db, relay_dir=legacy, apply=True, now=T)
        assert result["series_count"] == 1
        rs = RelayStore(db)
        root = rs.get_series(db, S)
        assert root["record_format"] == 1 and root["round_mode"] == 1
        assert root["unit_ap"] == "T6 scratch unit" and root["branch"] is root["base_sha"] is None
        assert root["prescreen_open_handle"] == UUID
        for column in ("prescreen_ap", "report_ap", "report_detail_ap", "interim_report_ap",
                       "audit_deferred_report_ap", "audit_superseded_by_ap", "audit_covered_by_report_ap"):
            assert root[column] == UUID
        assert root["audit_finder_slot_after"] == "Finder rendered"
        assert root["audit_adjudicator_slot_done"] == 0
        assert rs.list_pieces(db, S)[0]["reopened_check_ap"] == UUID
        assert rs.list_leg_attempts(db, S)[0]["status"] == "imported"
        assert rs.list_leg_attempts(db, S)[0]["agent"] is None
        assert rs.list_leg_attempts(db, S)[0]["started_at"] is None
        assert "ses_imported" in json.loads(rs.list_legs(db, S)[0]["own_sessions_json"])
        assert json.loads(rs.list_legs(db, S)[0]["git_acceptance_json"]) == {"a.py": "c" * 64}
        assert rs.list_evaluations(db, S)[0]["git_integrity"] == [{"path": "test_a.py", "changed": True}]
        order = next(row for row in rs.list_series_orders(db, S) if row["order_kind"] == "flag")
        assert order["step_up"] == {"piece": "P1", "reason": "Measured"}
        assert order["data"] == {"nested": ["one", "two"]}
        before = domain(db)
        migrate(db, relay_dir=legacy, apply=True, now=T)
        assert domain(db) == before


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(schema="wrong"),
    lambda r: r.update(record_format=9),
    lambda r: r.update(lump_with="[ap:MISSING]"),
    lambda r: r["plan"]["pieces"][0].update(route="frontier"),
    lambda r: r["plan"]["pieces"][0].update(done_when=[{"id": "D1", "kind": "review", "text": 3}]),
    lambda r: r.update(outcome={"code": 0}),
    lambda r: r.update(acceptance_recordings=[{"kind": "wrong", "paths": []}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "role": "unknown"}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "attempts": ["bad"]}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "attempts": [{}]}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "attempts": [{"session": " "}]}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "attempts": [
        {"session": "ses_bad", "agent": "worker"}]}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "attempts": [
        {"session": "ses_bad", "agent": None}]}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID, "attempts": [
        {"session": "ses_bad", "ended_at": "not a time"}]}]),
    lambda r: r.update(legs=[{"num": 1, "phase": "build", "socket": UUID,
                             "destructive_ruling": {"ruling": "[ap:RUL901]"}}]),
])
def test_malformed_snapshot_is_rejected_before_write_in_dry_run_and_apply(tmp_path, mutation):
    legacy = tmp_path / "legacy"
    record = production()
    mutation(record)
    write_record(legacy, record)
    with Store.memory() as db:
        ensure(db)
        before = domain(db)
        for apply in (False, True):
            with pytest.raises(RelayInvalidRecord):
                migrate(db, relay_dir=legacy, apply=apply, now=T)
            assert domain(db) == before


def test_lumped_topology_standalone_wins_and_cycle_refusal(tmp_path):
    legacy = tmp_path / "legacy"
    prior = production("[ap:ZZZ901]", report=UUID)
    child = production("[ap:AAA901]", options={"worktree": "/work/child", "lump_with": "[ap:ZZZ901]"},
                       lumped_records=[production("[ap:ZZZ901]", report="[ap:STALE1]")])
    write_record(legacy, child, "aaa.json")
    write_record(legacy, prior, "zzz.json")
    with Store.memory() as db:
        migrate(db, relay_dir=legacy, apply=True, now=T)
        graph = RelayStore.load_series_snapshot(db, "[ap:AAA901]", include_lumped=True)
        assert graph["series_aps"] == ["[ap:ZZZ901]", "[ap:AAA901]"]
        assert graph["series_rows"][0]["report_ap"] == UUID
    prior["options"]["lump_with"] = "[ap:AAA901]"
    write_record(legacy, prior, "zzz.json")
    with Store.memory() as db:
        ensure(db)
        with pytest.raises(RelayInvalidRecord):
            migrate(db, relay_dir=legacy, apply=True, now=T)
        assert rows(db, "relay_series") == []


def test_import_existing_lump_ancestors_leg_number_and_canonical_handup_refs(tmp_path, store):
    legacy = tmp_path / "legacy"
    rs = RelayStore(store)
    create(store, "[ap:ZZZ901]")
    create(store, "[ap:MID901]", lump_with_ap="[ap:ZZZ901]")
    record = production(
        options={"worktree": "/work/relay", "lump_with": "[ap:MID901]", "audit_deferred": True},
        legs=[{"leg": 7, "phase": "build", "socket": UUID, "role": "implementer",
               "handups": [{"landing": "next", "confidence": "high", "refs": [
                   {"ref_kind": "stale_line", "line_id": "S1", "detail": "Clarify"}]}]}])
    write_record(legacy, record)
    migrate(store, relay_dir=legacy, apply=True, now=T)
    assert rs.list_legs(store, S)[0]["leg_num"] == 7
    assert rs.list_handups(store, S)[0]["refs"][0]["leg_num"] == 7
    root = rs.get_series(store, S)
    assert root["audit_deferred_flag"] == 1
    assert "audit_deferred" not in json.loads(root["config_json"])
    # A new edge can form a cycle through an existing parent, not only between imported candidates.
    write_record(legacy, production("[ap:ZZZ901]", options={"worktree": "/work/relay", "lump_with": S}))
    before = domain(store)
    with pytest.raises(RelayInvalidRecord):
        migrate(store, relay_dir=legacy, apply=True, now=T)
    assert domain(store) == before


def test_shadowed_embedded_copy_still_contributes_older_lumped_history(tmp_path):
    legacy = tmp_path / "legacy"
    ancestor = production("[ap:OLD901]")
    standalone = production("[ap:MID901]", options={"worktree": "/work/mid", "lump_with": "[ap:OLD901]"})
    shadowed = production("[ap:MID901]", schema="stale schema", lumped_records=[ancestor])
    newest = production(options={"worktree": "/work/new", "lump_with": "[ap:MID901]"}, lumped_records=[shadowed])
    write_record(legacy, newest, "new.json")
    write_record(legacy, standalone, "mid.json")
    with Store.memory() as db:
        migrate(db, relay_dir=legacy, apply=True, now=T)
        assert RelayStore.load_series_snapshot(db, S, include_lumped=True)["series_aps"] == [
            "[ap:OLD901]", "[ap:MID901]", S]


def test_live_owner_lock_and_bad_json_leave_zero_writes(tmp_path):
    import proc_witness
    legacy = tmp_path / "legacy"
    write_record(legacy, production())
    with Store.memory() as db:
        ensure(db)
        before = domain(db)
        with (legacy / "record.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(RelayOwnerAlive):
                migrate(db, relay_dir=legacy, apply=True)
            assert domain(db) == before
        witness = proc_witness.proc_witness(os.getpid())
        write_record(legacy, production(ownerPid=witness["pid"], ownerStart=witness["start_ticks"],
                                       ownerBootId=witness["boot_id"]))
        with pytest.raises(RelayOwnerAlive):
            migrate(db, relay_dir=legacy, apply=True)
        assert domain(db) == before
        (legacy / "record.json").write_text("{bad json", encoding="utf-8")
        with pytest.raises(RelayInvalidRecord):
            migrate(db, relay_dir=legacy, apply=True)
        assert domain(db) == before


@pytest.mark.parametrize("method,args", [
    ("relay_roots", ("ses_any",)), ("relay_pieces", (S,)), ("relay_standing_lines", (S,)),
    ("relay_handups", (S,)), ("relay_evaluations", (S,)), ("relay_piece_checks", (S,)),
    ("relay_test_runs", (S,)), ("relay_snapshot", (S,)),
])
def test_every_new_room_read_requires_migration(method, args):
    with Store.memory() as db:
        ensure(db)
        with pytest.raises(RelayNotMigrated):
            getattr(room(db), method)(*args)


def test_o1_room_reads_and_lumped_snapshot_on_read_only_store_n5_vs_n50(tmp_path):
    def measure(n):
        path = tmp_path / f"engine-{n}.sqlite3"
        with Store.open(path) as db:
            migrate(db, relay_dir=tmp_path / "empty", apply=True, now=T)
            rs = RelayStore(db, clock=lambda: T)
            prior = None
            for index in range(n):
                ap = f"[ap:S{index:05d}]"
                create(db, ap, lump_with_ap=prior, pieces=[piece(f"P{i}") for i in range(n)],
                       standing_lines=[{"line_id": f"S{i}", "text": f"Rule {i}"} for i in range(1, n + 1)])
                prior = ap
            for i in range(1, n + 1):
                rs.open_leg(prior, leg_num=i, role="implementer", socket_ap=UUID, agent="worker", base_sha="a" * 40)
                rs.record_handup(prior, i, landing="next", confidence="high", refs=[
                    {"ref_kind": "stale_line", "line_id": "S1", "detail": "Clarify the rule"}])
                rs.upsert_evaluation(prior, i, 1)
                rs.open_piece_check(prior, check_id=f"C{i}", piece_id="P0", leg_num=i)
                rs.record_test_run(prior, run_id=f"R{i}", scope_kind="landing", test_selector="test a.py",
                                   exit_code=0, duration_s=1)
        with Store.reader(path) as db:
            r = room(db)
            counts = {}
            for method, kwargs in (
                ("relay_pieces", {}), ("relay_standing_lines", {}), ("relay_handups", {}),
                ("relay_evaluations", {}), ("relay_piece_checks", {}), ("relay_test_runs", {}),
                ("relay_snapshot", {}), ("relay_snapshot", {"include_lumped": True}),
            ):
                trace = []
                db.db.set_trace_callback(trace.append)
                try:
                    answer = getattr(r, method)(prior, **kwargs)
                finally:
                    db.db.set_trace_callback(None)
                assert answer["ok"] is True
                assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "REPLACE"))
                               for sql in trace)
                counts[(method, bool(kwargs))] = len(trace)
                if kwargs:
                    assert sum(sql.lstrip().upper().startswith("WITH RECURSIVE") for sql in trace) == 1
                    assert len(answer["data"]["series_aps"]) == min(n, 33)
            return counts
    assert measure(5) == measure(50)


def test_new_room_cli_read_verbs_filters_and_text(tmp_path, monkeypatch, capsys):
    import oc_room
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as db:
        migrate(db, relay_dir=tmp_path / "empty", apply=True, now=T)
        create(db, pieces=[piece()], standing_lines=[{"line_id": "S1", "text": "Rule one"}])
        rs = RelayStore(db)
        rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, agent="worker")
        rs.record_handup(S, 1, landing="next", confidence="high")
        rs.upsert_evaluation(S, 1, 1)
        rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1)
        rs.record_test_run(S, run_id="R1", leg_num=1, scope_kind="landing", test_selector="test a.py", exit_code=0)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    for verb, filters in (
        ("pieces", []), ("standing-lines", []), ("handups", ["--leg", "1"]),
        ("evaluations", ["--leg", "1"]), ("piece-checks", ["--piece", "P1", "--leg", "1"]),
        ("test-runs", ["--leg", "1", "--scope-kind", "landing"]),
    ):
        assert oc_room.main(["relay", verb, S, *filters, "--json"]) == 0
        answer = json.loads(capsys.readouterr().out)
        assert answer["ok"] is True and len(answer["items"]) == 1
        assert oc_room.main(["relay", verb, S, *filters]) == 0
        assert "1 listed" in capsys.readouterr().out
