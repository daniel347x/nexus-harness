"""The Desk's information attention signal never changes a routing or decision field."""
from copy import deepcopy
import inspect
from pathlib import Path

import pytest

import oc_desk
from memory import desk_records as records
from test_mem_desk import (cfg, db, draft, caller, args, launch, write_draft,
                           no_real_conversation)  # noqa: F401


@pytest.mark.parametrize("value", [1, 2, 3, True, "2", 2.0, None, 0, 4])
def test_attention_validation_uses_exact_integer_type_and_scale(draft, value):
    reasons = records.validate_draft({**draft, "attention": value})
    expected = [] if type(value) is int and value in (1, 2, 3) else ["attention must be an integer 1, 2 or 3"]
    assert reasons == expected


def test_absent_attention_is_still_a_valid_draft_preserved_green_at_base(draft):
    assert records.validate_draft(draft) == []


@pytest.mark.parametrize("outcome,show_dan,value,expected", [
    ("to-manager", False, None, 1),
    ("decided", True, None, 1),
    ("to-dan", True, 2, None),
    ("decided", False, 2, None),
])
def test_existing_rule_entry_stamps_only_information_attention(
        tmp_path, cfg, db, draft, outcome, show_dan, value, expected):
    directory, run, _ = launch(tmp_path, cfg)
    shaped = {**draft, "show_dan": show_dan, "recommend": "Continue."}
    if value is not None:
        shaped["attention"] = value
    file = write_draft(directory, run, shaped, outcome=outcome)
    sent = []
    def steer(argv):
        sent.append(Path(argv[argv.index("--file") + 1]).read_text())
        return 0, "delivered"
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg,
        db=db, caller_details=caller(), steer_fn=steer, ingest=lambda c: {"exit": 0}) == 0
    ruling = oc_desk.read_rulings(cfg)[0][1]
    assert ruling.get("attention") == expected
    assert ("attention" in ruling) is (expected is not None)
    assert ruling["outcome"] == outcome and ruling["show_dan"] == show_dan and ruling["state"] == "active"
    if expected is not None and outcome == "to-manager":
        assert "Attention: 1 (ordinary)" in sent[0]


@pytest.fixture
def judge():
    if not hasattr(records, "desk_attention"):
        pytest.skip("Absent at base; the existing rule entry tests prove default stamping behavior.")
    return records.desk_attention


@pytest.mark.parametrize("outcome,show_dan,attention,expected", [
    ("to-manager", False, 3, 3),
    ("decided", True, 2, 2),
    ("to-dan", True, 3, None),
    ("settled", False, 2, None),
])
def test_default_injected_judge_qualifies_only_information(judge, draft, outcome, show_dan, attention, expected):
    source = {**draft, "outcome": outcome, "show_dan": show_dan, "attention": attention}
    before = deepcopy(source)
    assert judge(source, {"program": "[ap:31RYU5]"}, records.Evaluation()) == expected
    assert source == before


@pytest.mark.parametrize("value", [3, None])
def test_rule_stamps_the_injected_judge_without_a_second_qualification_check(tmp_path, cfg, db, draft, value):
    if "attention" not in inspect.signature(oc_desk.cmd_rule).parameters:
        pytest.skip("Absent injection seam at base; the existing rule entry tests prove stamping behavior.")
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, {**draft, "attention": 2}, outcome="to-dan")
    calls = []
    def judge(source, item, evaluation):
        calls.append((source, item, evaluation))
        return value
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg,
        db=db, caller_details=caller(), attention=judge, ingest=lambda c: {"exit": 0}) == 0
    ruling = oc_desk.read_rulings(cfg)[0][1]
    assert len(calls) == 1 and calls[0][0]["attention"] == 2 and calls[0][1]["program"] == "[ap:31RYU5]"
    assert ("attention" in ruling) is (value is not None) and ruling.get("attention") == value
    assert ruling["outcome"] == "to-dan"


@pytest.mark.parametrize("value,line", [
    (1, "Attention: 1 (ordinary)"),
    (2, "Attention: 2 (worth a look)"),
    (3, "Attention: 3 (high)"),
    (4, "Attention: 4"),
    (True, "Attention: True"),
    ("urgent", "Attention: urgent"),
])
def test_exact_attention_header_follows_the_state_header(value, line):
    record = {"id": "DR-20261204-100", "title": "A question", "outcome": "decided",
              "state": "active", "ruling": "Done.", "attention": value}
    text = records.render_ruling_record(record)
    assert f"State: active\n{line}\nID: DR-20261204-100" in text


def test_no_attention_header_for_older_records_preserved_green_at_base():
    assert "Attention:" not in records.render_ruling_record({"id": "DR-20261204-100", "outcome": "decided"})


@pytest.mark.parametrize("outcome", ["to-manager", "decided"])
def test_attention_header_reaches_the_existing_pass_up_and_finish_notice(tmp_path, cfg, db, draft, outcome):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, {**draft, "attention": 3, "show_dan": True,
                                      "recommend": "Continue."}, outcome=outcome)
    messages = []
    def steer(argv):
        if argv[0] == "--manager":
            messages.append(Path(argv[argv.index("--file") + 1]).read_text())
        return 0, "delivered"
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg,
        db=db, caller_details=caller(), steer_fn=steer, ingest=lambda c: {"exit": 0}) == 0
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg,
                              caller_details=caller(), steer_fn=steer) == 0
    manager_messages = [text for text in messages if "Attention: 3 (high)" in text]
    assert len(manager_messages) == 1
    if outcome == "to-manager":
        assert "Passed up to the Manager" in manager_messages[0]
    else:
        assert "Done by the Desk; Dan should see (1)" in manager_messages[0]


def test_desk_instruction_change_is_exactly_the_two_authorized_additions():
    text = (oc_desk.REPO / "agents/memory/desk.md").read_text()
    schema = ("attention: 1  # only with show_dan: true or to-manager: how much Dan would want to look; "
              "1 ordinary (err here), 2 worth a look, 3 likely wants to see it soon. Never a request for a decision.")
    sentence = ("With `show_dan: true` or `to-manager`, also set `attention`: 1 ordinary (err here), 2 worth a look, "
                "3 he would likely want to see it soon; it ranks what he may read and never asks him to decide.")
    assert "\n" + schema + "\n" in text
    assert "the Manager tells him. " + sentence in text
