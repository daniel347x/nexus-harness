"""Authored landing, production importer and atomic resume regressions for T3-P7b."""
import copy
import json

import pytest

import oc_relay as relay
from engine.relay.migrate import migrate
from engine.relay.store import RelayConflict, RelayStore
from engine.room import Room
from engine.store import Store
from test_relay_sqlite_fixtures import open_store, relay_engine, stamp_migrated

S = "[ap:SER901]"
P = "[ap:PRG901]"
PROMPT = "[ap:PRM901]"
SOCKET = "[ap:SOC901]"
T = 1796108400.0


def create(db):
    writer = RelayStore(db, clock=lambda: T)
    writer.create_series(
        S, program_ap=P, standing_prompt_ap=PROMPT, standing_prompt_sha256="a" * 64,
        worktree_path="/work/relay", head_sha="head-before", credited_head_sha="credited-before",
        pieces=[{"id": pid, "risk": "low", "route": None} for pid in ("P1", "P2")],
        initial_leg={"leg_num": 1, "socket_ap": SOCKET, "status": "stopped"})
    return writer


@pytest.fixture
def db(tmp_path):
    with Store.memory() as store:
        migrate(store, relay_dir=tmp_path / "empty", apply=True, now=T)
        yield store


def test_authored_handup_defaults_history_and_room_projections(db):
    writer = create(db)
    first = writer.record_handup(
        S, 1, landing="blocked", confidence="medium", leg_status="held", step_up="P2",
        doubts="The ordering needs review.\nKeep both cases.", flag="question",
        flag_detail="The producer changed; the consumer did not.", pieces_done=["P1"])
    assert first["step_up"] == "P2"
    handups = Room.over(db).relay_handups(S)["data"]["items"]
    snapshot = Room.over(db).relay_snapshot(S)["data"]
    assert handups == snapshot["handups"]
    assert relay.handup_addendum(handups[0])["doubts"] == first["doubts"]
    assert relay.handup_addendum(handups[0])["flag_detail"] == first["flag_detail"]
    writer.record_handup(S, 1, landing="next", confidence="high", leg_status="held")
    history = writer.list_handups(db, S)
    assert len(history) == 2 and history[0]["step_up"] == "P2"
    assert history[1]["step_up"] is None
    assert history[1]["doubts"] == history[1]["flag_detail"] == ""
    # An old evaluation is never a source for a newer authored submission.
    writer.upsert_evaluation(S, 1, 1, status="completed", addendum={
        "step_up": "P1", "doubts": "Old doubts", "flag_detail": "Old detail"})
    projected = relay.project_series(Room.over(db).relay_snapshot(S)["data"], S)
    latest = projected["legs"][0]["handup"]
    assert latest["step_up"] == "none" and latest["doubts"] == latest["flag_detail"] == ""


def test_land_cli_commits_authored_fields_from_structured_flags(relay_engine, tmp_path, capsys):
    with open_store(relay_engine) as store:
        stamp_migrated(store)
        create(store)
    doubts = tmp_path / "doubts.txt"
    detail = tmp_path / "flag-detail.txt"
    doubts.write_text("The second piece needs a stronger seat.\n", encoding="utf-8")
    detail.write_text("The dependency changed.", encoding="utf-8")
    args = relay.parser().parse_args([
        "land", "--series", S, "--leg", "1", "--landing", "blocked", "--confidence", "high",
        "--head", "submitted-head", "--pieces-done", "P1", "--step-up", "P2",
        "--doubts-file", str(doubts), "--flag", "question", "--flag-detail-file", str(detail), "--json"])
    assert relay.record_submission(args) == 0
    answer = json.loads(capsys.readouterr().out)["data"]
    with open_store(relay_engine) as store:
        row = Room.over(store).relay_handups(S)["data"]["items"][0]
        root = RelayStore.get_series(store, S)
    assert row["step_up"] == answer["step_up"] == "P2"
    assert row["doubts"] == doubts.read_text(encoding="utf-8")
    assert row["flag_detail"] == detail.read_text(encoding="utf-8")
    assert root["head_sha"] == "submitted-head" and root["credited_head_sha"] == "credited-before"


@pytest.mark.parametrize("handup_form", ["addendum", "handups"])
@pytest.mark.parametrize("answer_form", ["nested", "flat"])
def test_production_import_preserves_authored_handup_and_native_answer(
        tmp_path, handup_form, answer_form):
    answer = {"session": "ses_imported", "state": "delivered", "sent": False,
              "receipt": {"message_id": "msg_first", "accepted": True}}
    authored = {"landing": "blocked", "confidence": "med", "pieces_done": ["P1"],
                "step_up": "P2", "doubts": "Review both paths.\nDo not guess.",
                "flag": "question", "flag_detail": "The native receipt carries a mapping."}
    first = ({"first_input": {"session": "ses_imported", "answer": answer}}
             if answer_form == "nested" else
             {"first_input_session": "ses_imported", "first_input_answer": answer})
    leg = {"leg": 1, "phase": "processed", "socket": SOCKET,
           "header": {"role": "STEP_DOWN_IMPLEMENTER", "pieces": ["P1", "P2"]},
           "agent": "worker", "session": "ses_imported", **first,
           **({"addendum": authored} if handup_form == "addendum" else {"handups": [authored]})}
    record = {
        "schema": "relay-series/1", "series": S, "program": P, "unit": "Relay parity",
        "standing_prompt": {"ap": PROMPT, "sha256": "a" * 64}, "created": T,
        "ended": T + 10, "options": {"worktree": "/work/relay", "round": True},
        "plan": {"series": {"push": "none"}, "pieces": [
            {"id": pid, "risk": "low", "route": None} for pid in ("P1", "P2")]},
        "outcome": {"code": 3, "reason": "stopped"}, "legs": [leg],
        "audits": [{"audit_id": "finder", "role": "finder", "socket": SOCKET, **first}]}
    directory = tmp_path / "legacy"
    directory.mkdir()
    (directory / "record.json").write_text(json.dumps(record), encoding="utf-8")
    with Store.memory() as store:
        migrate(store, relay_dir=directory, apply=True, verify=True, now=T + 20)
        graph = Room.over(store).relay_snapshot(S)["data"]
        for row in (graph["legs"][0], graph["audits"][0]):
            assert row["first_input_answer"] == relay.encode_first_input_answer(answer)
            assert relay.decode_first_input_answer(row["first_input_answer"]) == answer
        handup = graph["handups"][0]
        for key in ("step_up", "doubts", "flag_detail"):
            assert handup[key] == authored[key]
        before = copy.deepcopy(graph)
        migrate(store, relay_dir=directory, apply=True, verify=True, now=T + 20)
        assert Room.over(store).relay_snapshot(S)["data"] == before


def prepare_resume(db):
    writer = create(db)
    writer.apply_resume(S, expected_version=writer.get_series(db, S)["version"],
                        reopen_orders=[{"piece": "P1", "ruling": "[ap:RUL901]", "check": "[ap:CHK901]"}])
    writer.update_piece(S, "P1", state="done")
    writer.upsert_evaluation(S, 1, 1, status="pending", running_command="Interrupted check")
    writer.replace_leg_flags(S, 1, [{"id": "C14a", "status": "stop", "reason": "check_due",
                                   "detail": "P1 needs a check"}])
    writer.set_piece_check_phase(S, active=True, leg_num=1, evaluation_num=1,
                                 queue=["P1"], stop_reason="check_due")
    writer.finish_series(S, state="stopped", outcome_code=3, outcome_reason="check_due",
                         outcome_landing_stop="held", finished_at=T + 1)
    return writer


def resume_values(writer, db):
    return {
        "expected_version": writer.get_series(db, S)["version"], "standing_prompt_sha256": "b" * 64,
        "cleared_reopens": ["P1"], "clear_piece_check_phase": True,
        "leg_reentries": [{"leg_num": 1, "status": "landed", "agent_index": 0,
                           "resumed_after": "check_failed: destructive",
                           "destructive_ruling": {"ruling": "[ap:RUL902]", "findings": ["One ruled edit"]},
                           "abandoned_evaluation_num": 1}]}


def test_apply_resume_reentry_and_marker_clear_commit_in_one_transaction(db):
    writer = prepare_resume(db)
    before = Room.over(db).relay_snapshot(S)["data"]
    kwargs = resume_values(writer, db)
    writer.apply_resume(S, **kwargs, now=T + 2)
    after = Room.over(db).relay_snapshot(S)["data"]
    root, leg, evaluation, piece = (after[key][0] for key in ("series_rows", "legs", "evaluations", "pieces"))
    assert root["outcome_reason"] is None and root["standing_prompt_sha256"] == "b" * 64
    assert root["finished_at"] == T + 1
    assert root["head_sha"] == "head-before" and root["credited_head_sha"] == "credited-before"
    assert leg["status"] == "landed" and leg["resumed_after"] == "check_failed: destructive"
    assert leg["destructive_ruling_ap"] == "[ap:RUL902]"
    assert leg["destructive_ruling_findings"] == ["One ruled edit"]
    assert evaluation["status"] == "abandoned" and evaluation["abandoned"] == 1
    assert piece["state"] == "done" and piece["reopened_check_ap"] is piece["reopened_ruling_ap"] is None
    assert after["series_orders"] == before["series_orders"]
    assert after["piece_check_phase"]["active"] == 0
    with pytest.raises(RelayConflict):
        writer.apply_resume(S, **kwargs, now=T + 3)
    assert Room.over(db).relay_snapshot(S)["data"] == after


def test_apply_resume_rolls_back_leg_and_marker_changes_if_final_commit_fails(db, monkeypatch):
    writer = prepare_resume(db)
    before = Room.over(db).relay_snapshot(S)["data"]
    events = [tuple(row) for row in db.read("SELECT * FROM engine_events")]
    native = writer._change

    def interrupted(tx, table, *args, **kwargs):
        if table == "relay_series":
            raise RuntimeError("Interrupted before the resume CAS commit")
        return native(tx, table, *args, **kwargs)

    monkeypatch.setattr(writer, "_change", interrupted)
    with pytest.raises(RuntimeError, match="Interrupted"):
        writer.apply_resume(S, **resume_values(writer, db), now=T + 2)
    assert Room.over(db).relay_snapshot(S)["data"] == before
    assert [tuple(row) for row in db.read("SELECT * FROM engine_events")] == events
