"""The Desk's information attention signal never changes a routing or decision field.

The live entry points now write engine.desk; the launch/draft helpers this file once shared with
test_mem_desk are replaced by the database fixture there (P2 cutover).
"""
from copy import deepcopy
import inspect
from pathlib import Path

import pytest

import oc_desk
from memory import desk_records as records
from test_mem_desk import DESK_ENV, NOW, cfg, db, draft, desk, seed_run, args  # noqa: F401

RUN = "DK-20261202-110000"
REF = "B0231.1"
PROGRAM = "[ap:31RYU5]"


@pytest.fixture(autouse=True)
def no_real_conversation(monkeypatch):
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, programs: "FEED")


def write_draft(tmp_path, draft, *, outcome, show_dan=None, **extra):
    shaped = {**deepcopy(draft), "item": REF, "outcome": outcome, **extra}
    if show_dan is not None:
        shaped["show_dan"] = show_dan
    if outcome in records.CARDS and not shaped.get("recommend"):
        shaped["recommend"] = "Use the database state."
    path = tmp_path / f"draft-{outcome}.yaml"
    path.write_text(oc_desk.formats._dump(shaped), encoding="utf-8")
    return path


def rule(args_extra, tmp_path, cfg, db, desk, draft, *, outcome, **extra):
    items = seed_run(desk, refs=(REF,), program=PROGRAM)
    root_id = items[0]["root_message_id"]
    deliver = ("to-manager" if outcome == "to-manager"
               else "to-program" if outcome in records.TO_PROGRAM
               else "recorded")
    file = write_draft(tmp_path, draft, outcome=outcome, program=PROGRAM, **extra)
    return oc_desk.cmd_rule(
        args("rule", "--run", RUN, "--root", f"M-{root_id}", "--deliver", deliver, "--file", str(file), *args_extra),
        cfg,
        desk=desk,
        db=db,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
        ingest=lambda c: {"ok": True},
    )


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
        tmp_path, cfg, db, desk, draft, outcome, show_dan, value, expected):
    shaped = {"show_dan": show_dan, "recommend": "Continue." if outcome in records.CARDS else None}
    if value is not None:
        shaped["attention"] = value
    assert rule([], tmp_path, cfg, db, desk, draft, outcome=outcome, **shaped) == 0
    ruling = desk.run_rulings(RUN)[0]
    assert ruling.get("attention") == expected
    assert ("attention" in ruling) is (expected is not None)
    assert ruling["outcome"] == outcome and ruling["show_dan"] == show_dan and ruling["state"] == "active"
    if expected is not None and outcome == "to-manager":
        msg = desk.store.read("SELECT body FROM messages WHERE \"to\" = 'role:primary' ORDER BY id DESC LIMIT 1")[0]
        assert "Attention: 1 (ordinary)" in msg["body"]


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
    assert judge(source, {"program": PROGRAM}, records.Evaluation()) == expected
    assert source == before


@pytest.mark.parametrize("value", [3, None])
def test_rule_stamps_the_injected_judge_without_a_second_qualification_check(
        tmp_path, cfg, db, desk, draft, value):
    if "attention" not in inspect.signature(oc_desk.cmd_rule).parameters:
        pytest.skip("Absent injection seam at base; the existing rule entry tests prove stamping behavior.")
    calls = []

    def counted(source, item, evaluation):
        calls.append((source, item, evaluation))
        return value

    file = write_draft(tmp_path, draft, outcome="to-dan", attention=2, show_dan=True, program=PROGRAM)
    items = seed_run(desk, refs=(REF,), program=PROGRAM)
    root_id = items[0]["root_message_id"]
    assert oc_desk.cmd_rule(
        args("rule", "--run", RUN, "--root", f"M-{root_id}", "--deliver", "recorded", "--file", str(file)),
        cfg,
        desk=desk,
        db=db,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
        attention=counted,
        ingest=lambda c: {"ok": True},
    ) == 0
    ruling = desk.run_rulings(RUN)[0]
    assert len(calls) == 1 and calls[0][0]["attention"] == 2 and calls[0][1]["program"] == PROGRAM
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
def test_attention_header_reaches_the_existing_pass_up_and_finish_notice(
        tmp_path, cfg, db, desk, draft, outcome):
    assert rule([], tmp_path, cfg, db, desk, draft, outcome=outcome,
                attention=3, show_dan=True, recommend="Continue.") == 0
    assert oc_desk.cmd_finish(
        args("finish", "--run", RUN),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
        explain_fn=lambda *a, **kw: 0,
    ) == 0
    rows = desk.store.read("SELECT body FROM messages WHERE \"to\" = 'role:primary' ORDER BY id")
    manager_messages = [row["body"] for row in rows if "Attention: 3 (high)" in (row["body"] or "")]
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
