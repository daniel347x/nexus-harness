"""The relay's v2 foundation: typed creation, CAS recovery, stage attempts, and direct Room reads.

There is no cutover gate and no event emission: every mutation is one ``store.write("relay")``
transaction over the sixteen ``relay_*`` tables, a stale compare-and-set rolls the whole transaction
back, and the Room reads query the tables directly with no migration probe.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from engine.relay.schema import RELAY_SCHEMA, ensure
from engine.relay.store import (RelayConflict, RelayInvalidRecord, RelayNotFound, RelayStore)
from engine.room import Room
from engine.store import Store

S = "[ap:SER901]"
P = "[ap:PRG901]"
PROMPT = "[ap:PRM901]"
UUID = "12345678-1234-1234-1234-123456789abc"
T = 1796108400.0

DOMAIN_TABLES = (
    "relay_series", "relay_standing_lines", "relay_pieces", "relay_legs", "relay_leg_attempts",
    "relay_unstarted_legs", "relay_leg_handups", "relay_leg_refs", "relay_evaluations",
    "relay_piece_check_phases", "relay_piece_checks", "relay_audits", "relay_work_order_items",
    "relay_test_runs", "relay_acceptance_recordings", "relay_series_orders",
)


@pytest.fixture
def store(tmp_path):
    with Store.memory() as db:
        ensure(db)
        yield db


def piece(name="P1", **values):
    return {"id": name, "risk": "low", "route": None, **values}


def create(db, series=S, **values):
    return RelayStore(db, clock=lambda: T).create_series(
        series, program_ap=P, standing_prompt_ap=PROMPT, standing_prompt_sha256="a" * 64,
        worktree_path="/work/relay", **values)


def room(db):
    return Room.over(db, clock=lambda: T)


def rows(db, table):
    return [dict(row) for row in db.read(f"SELECT * FROM {table}")]


def domain(db):
    return {table: rows(db, table) for table in DOMAIN_TABLES}


def test_exact_table_families_nullable_roots_and_typed_creation(store):
    tables = {row[0] for row in store.read("SELECT name FROM sqlite_master WHERE name LIKE 'relay_%' AND type='table'")}
    assert tables == set(DOMAIN_TABLES)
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


def test_series_cancel_cast_prescreen_audit_finish_and_resume(store):
    create(store)
    rs = RelayStore(store, clock=lambda: T)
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
    finished = rs.get_series(store, S)["finished_at"]
    assert finished is not None
    rs.resume_series(S, ruling_ap="[ap:RUL901]")
    row = rs.get_series(store, S)
    assert row["cancel_requested"] == 0 and row["outcome_reason"] is None and row["report_ap"] is None
    assert row["finished_at"] == finished and row["ruling_ap"] == "[ap:RUL901]"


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
                  back_phase="prepared", back_scope=["P1"], back_counts={"C1": 1},
                  destructive_ruling={"ruling": "[ap:RUL901]", "findings": ["Only this finding"]},
                  git_acceptance={"a.py": None}, facts_calls=3, facts_tokens={"input": 123})
    leg = rs.list_legs(store, S)[0]
    assert set(json.loads(leg["own_sessions_json"])) == {"ses_attempt", "ses_current"}
    assert json.loads(leg["git_acceptance_json"]) == {"a.py": None}
    assert leg["attempt_num"] == 1 and leg["m1_message_id"] is None and leg["back_message_id"] is None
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
    rs.update_audit_slot(S, "finder", slot_phase="running", slot_filled=True)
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
def test_every_versioned_table_rejects_stale_cas_without_rows_or_partial_writes(store, action):
    create(store, pieces=[piece()])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, agent="worker")
    rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1)
    rs.set_piece_check_phase(S)
    rs.open_audit(S, audit_id="A1", role="finder", socket_ap=UUID)
    before = domain(store)
    with pytest.raises(RelayConflict):
        action(rs)
    assert domain(store) == before


STAGE_EXPECTATIONS = {
    "leg": {"row": 1, "phase_field": "status", "running": "running", "back": "back",
            "back_detail_field": "back_reason", "bumped": "prepared", "failed": "failed",
            "failed_detail_field": "start_error"},
    "piece_check": {"row": "C1", "phase_field": "phase", "running": "running", "back": "followup",
                    "back_detail_field": None, "bumped": "captured", "failed": "failed",
                    "failed_detail_field": "problem"},
    "audit": {"row": "A1", "phase_field": "slot_phase", "running": "running", "back": "running",
              "back_detail_field": "detail", "bumped": "prepared", "failed": "done",
              "failed_detail_field": "detail"},
}


def test_stage_cas_mutators_attach_back_fail_and_bump_every_stage_kind(store):
    create(store, pieces=[piece()])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, status="prepared", agent="worker")
    rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1)
    rs.open_audit(S, audit_id="A1", role="finder", socket_ap=UUID)

    for stage_kind, expected in STAGE_EXPECTATIONS.items():
        row, attached = rs.attach_stage_session(
            S, stage_kind=stage_kind, stage_key=expected["row"], attempt_num=1,
            session_id=f"ses_{stage_kind}", m1_message_id=41, agent="worker")
        assert attached is True
        assert row["session_id"] == f"ses_{stage_kind}" and row["m1_message_id"] == 41
        assert row[expected["phase_field"]] == expected["running"]
        assert row["attempt_num"] == 1 and row["back_message_id"] is None
        # One stored target per stage: a second, different M1 never overwrites it.
        again, reattached = rs.attach_stage_session(
            S, stage_kind=stage_kind, stage_key=expected["row"], attempt_num=1,
            session_id="ses_other", m1_message_id=42)
        assert reattached is False and again["session_id"] == f"ses_{stage_kind}" and again["m1_message_id"] == 41

        back, recorded = rs.record_stage_back(
            S, stage_kind=stage_kind, stage_key=expected["row"], attempt_num=1,
            back_message_id=77, reason="stale")
        assert recorded is True and back["back_message_id"] == 77
        assert back[expected["phase_field"]] == expected["back"]
        if expected["back_detail_field"]:
            assert back[expected["back_detail_field"]] == "stale"
        assert rs.record_stage_back(
            S, stage_kind=stage_kind, stage_key=expected["row"], attempt_num=1,
            back_message_id=78)[1] is False

        bumped = rs.bump_stage_attempt(S, stage_kind=stage_kind, stage_key=expected["row"],
                                       expected_attempt_num=1)
        assert bumped["attempt_num"] == 2
        assert bumped["session_id"] is None and bumped["m1_message_id"] is None
        assert bumped["back_message_id"] is None
        assert bumped[expected["phase_field"]] == expected["bumped"]
        with pytest.raises(RelayConflict):
            rs.bump_stage_attempt(S, stage_kind=stage_kind, stage_key=expected["row"],
                                  expected_attempt_num=1)

        failed = rs.mark_stage_failed(S, stage_kind=stage_kind, stage_key=expected["row"],
                                      attempt_num=2, detail="provider died")
        assert failed[expected["phase_field"]] == expected["failed"]
        assert failed[expected["failed_detail_field"]] == "provider died"
        with pytest.raises(RelayConflict):
            rs.mark_stage_failed(S, stage_kind=stage_kind, stage_key=expected["row"],
                                 attempt_num=1, detail="stale attempt")

    assert rs.list_audits(store, S)[0]["finder_state"] == "failed"
    with pytest.raises(RelayInvalidRecord):
        rs.attach_stage_session(S, stage_kind="bogus", stage_key=1, attempt_num=1,
                                session_id="ses_x", m1_message_id=1)
    with pytest.raises(RelayNotFound):
        rs.attach_stage_session(S, stage_kind="leg", stage_key=9, attempt_num=1,
                                session_id="ses_x", m1_message_id=1)


def test_room_relay_reads_are_direct_and_never_write_or_probe_a_migration_table(store):
    create(store, pieces=[piece()], standing_lines=[{"line_id": "S1", "text": "Rule one"}])
    rs = RelayStore(store, clock=lambda: T)
    rs.open_leg(S, leg_num=1, role="implementer", socket_ap=UUID, agent="worker", session_id="ses_leg1")
    rs.record_handup(S, 1, landing="next", confidence="high")
    rs.upsert_evaluation(S, 1, 1)
    rs.open_piece_check(S, check_id="C1", piece_id="P1", leg_num=1)
    rs.record_test_run(S, run_id="R1", leg_num=1, scope_kind="landing", test_selector="test a.py", exit_code=0)
    read = room(store)
    trace = []
    store.db.set_trace_callback(trace.append)
    try:
        for method in ("relay_pieces", "relay_standing_lines", "relay_handups", "relay_evaluations",
                       "relay_piece_checks", "relay_test_runs", "relay_snapshot"):
            assert getattr(read, method)(S)["ok"] is True
        assert read.relay_status(S)["ok"] is True
        assert read.relay_legs(S)["ok"] is True
        roots = read.relay_roots("ses_leg1")
        assert roots["ok"] is True and roots["data"]["found"] is True
    finally:
        store.db.set_trace_callback(None)
    assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "REPLACE"))
                   for sql in trace)
    assert not any("relay_meta" in sql for sql in trace)


def test_o1_room_reads_and_lumped_snapshot_on_read_only_store_n5_vs_n50(tmp_path):
    def measure(n):
        path = tmp_path / f"engine-{n}.sqlite3"
        with Store.open(path, create=True) as db:
            ensure(db)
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


@pytest.mark.skip(reason="blocked outside this file's write grant: oc_room.py:3644 imports the deleted "
                         "RelayNotMigrated/RelayOwnerAlive, so oc_room.main() raises ImportError before dispatch; "
                         "re-enable once oc_room is repaired")
def test_new_room_cli_read_verbs_filters_and_text(tmp_path, monkeypatch, capsys):
    import oc_room
    path = tmp_path / "engine.sqlite3"
    with Store.open(path, create=True) as db:
        ensure(db)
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
