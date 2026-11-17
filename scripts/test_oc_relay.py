"""Offline contract tests for the series relay, not the proxy relay marker."""
import copy
import json

import pytest
import yaml

import oc_relay as R


def piece(pid="P1", *, risk="low", route=None, after=()):
    return {"id": pid, "risk": risk, "route": route, "after": list(after), "touches": ["scripts/*.py", "src/x.py:work"],
            "tests": ["scripts/test_x.py::test_a"], "size": {"calls": 60, "land_by": 250000},
            "done_when": [{"id": pid + ".1", "kind": "test",
                           "run": "bash scripts/run_tests.sh scripts/test_x.py", "expect": {"exit": 0}}]}


def plan(*pieces):
    return {"pieces": list(pieces or [piece()]), "series": {
        "allowed_paths": [], "acceptance_files": [], "tests": {"paths": ["scripts/test_*.py"],
        "run": "bash scripts/run_tests.sh"}, "push": "required"}}


def fenced(value):
    return "```yaml\n" + yaml.safe_dump(value, sort_keys=False, allow_unicode=True) + "```\n"


def header(**changes):
    return {"program": "[ap:PROG]", "unit": "Unit", "series": 1, "leg": 1,
            "role": "step-down implementer", "pieces": ["P1"], "standing_prompt": {
                "ap": "[ap:SPROMP]", "sha256": "a" * 64}, "clause": "[ap:CLAUSE]", "step_up": None,
            "ruling": None, **changes}


def addendum(**changes):
    return {"landing": "next", "pieces_done": ["P1"], "piece_open": "", "next_step": "Start the next piece",
            "new_facts": [], "dead_ends": [], "stale": [], "confidence": "high", "doubts": "",
            "done_when_unsure": [], "departures": [], "step_up": "none", "flag": "none", "flag_detail": "", **changes}


def result_note(**changes):
    return "## Result\n\n" + fenced({"addendum": addendum(**changes)})


def test_piece_block_parses_all_expect_forms_and_keeps_globs_and_symbol_hints():
    value = plan()
    forms = [{"exit": 0}, {"stdout_contains": "hello"}, {"stdout_equals": ""},
             {"exit": 1, "stdout_contains": "text"}, {"exit": 0, "stdout_equals": "exact\n"}]
    value["pieces"][0]["done_when"] = [
        {"id": f"P1.{n}", "kind": "check", "run": "exact command", "expect": expect}
        for n, expect in enumerate(forms)]
    value["pieces"][0]["done_when"].append({"id": "P1.review", "kind": "review", "text": "Review the seam"})
    assert R.parse_piece_block(fenced(value)) == value


@pytest.mark.parametrize("mutate", [
    lambda p: p["pieces"][0].update(risk="guess"),
    lambda p: p["pieces"][0].update(route="frontier"),
    lambda p: p["pieces"][0]["done_when"][0].update(kind="guess"),
    lambda p: p["pieces"][0]["done_when"][0].update(expect={"exit": "zero"}),
    lambda p: p["pieces"][0]["done_when"][0].update(expect={"missing": 0}),
    lambda p: p["pieces"][0].update(after=["P99"]),
    lambda p: p["series"].update(push="maybe"),
])
def test_piece_block_rejects_invalid_forms(mutate):
    value = plan()
    mutate(value)
    with pytest.raises(R.FormError):
        R.parse_piece_block(fenced(value))


def test_after_cycle_is_refused():
    with pytest.raises(R.FormError, match="cycle"):
        R.parse_piece_block(fenced(plan(piece(after=["P2"]), piece("P2", after=["P1"]))))


def test_standing_line_ids_and_binding_marks_ignore_yaml():
    text = "S1: [binding] Do not edit the prompt\n[S2] A normal line\n- S3 · [binding] Keep the API\n"
    text += fenced({"pieces": ["S4: [binding] not prose"]})
    assert R.standing_lines(text) == {
        "S1": {"text": text.splitlines()[0], "binding": True},
        "S2": {"text": text.splitlines()[1], "binding": False},
        "S3": {"text": text.splitlines()[2], "binding": True}}
    assert R.prompt_sha256("a\r\n") != R.prompt_sha256("a\n")


@pytest.mark.parametrize("role", list(R.ROLES))
def test_header_round_trip_and_next_socket_addenda_are_verbatim(role):
    step_up = {"piece": "P1", "reason": "Finish this piece"} if role == "step-up implementer" else None
    value = header(role=role, step_up=step_up)
    previous = [{"leg": 1, "text": "```yaml\naddendum: {exact: 'original bytes'}\n```"},
                {"leg": 2, "text": "```yaml\naddendum: {second: 'still exact'}\n```"}]
    note = R.leg_note(value, previous)
    assert R.parse_leg_header(note)["series_leg"] == value
    assert note.index("### Leg 1 addendum") < note.index("### Leg 2 addendum")
    assert all(p["text"] in note for p in previous)
    assert "dispatch:" not in note
    assert f"session_role: {R.ROLES[role]}" in note
    assert "Read the standing prompt [ap:SPROMP] whole" in note


def test_addendum_uses_only_the_newest_result_not_carried_blocks_or_fenced_markers():
    carried = R.leg_note(header(), [{"leg": 1, "text": fenced({"addendum": addendum(landing="done")})}])
    note = carried + "\n## Result\n" + fenced({"addendum": addendum(next_step="Newest action")})
    note += "\n```markdown\n## PARTIAL\n```\n"
    parsed, raw = R.parse_addendum(note)
    assert parsed["next_step"] == "Newest action" and "Newest action" in raw
    with pytest.raises(R.FormError):
        R.parse_addendum(note + "\n## Continuation\n")


@pytest.mark.parametrize("key", R.ADDENDUM_KEYS)
def test_each_addendum_key_is_required(key):
    value = addendum()
    del value[key]
    with pytest.raises(R.FormError, match="missing keys"):
        R.parse_addendum("## Result\n" + fenced({"addendum": value}))


@pytest.mark.parametrize("change", [
    {"landing": "maybe"}, {"confidence": "med"}, {"flag": "maybe"}, {"pieces_done": "P1"},
    {"landing": "continues"}, {"landing": "blocked"}, {"piece_open": "P1"},
    {"next_step": ""}, {"new_facts": ["one", "two", "three", "four"]},
    {"dead_ends": ["one\ntwo\nthree\nfour"]}, {"doubts": "one\ntwo\nthree"},
    {"stale": ["S1: one two three four five six seven eight nine ten eleven"]},
    {"departures": ["S2"]}, {"flag": "question"}, {"flag_detail": "one\ntwo\nthree"},
    {"new_facts": ["x" * 1500]},
])
def test_invalid_addenda_fail_l2_shape_conditions(change):
    with pytest.raises(R.FormError):
        R.parse_addendum(result_note(**change))


def test_blocked_piece_open_with_a_stop_is_valid_and_retains_yaml_types():
    value, _ = R.parse_addendum(result_note(landing="blocked", pieces_done=[],
                                          piece_open="P1: at the transport boundary", step_up="P1", confidence="low"))
    assert R.open_piece(value["piece_open"], [piece()]) == "P1"
    assert value["step_up"] == "P1"
    with pytest.raises(R.FormError):
        R.parse_addendum("## Result\n```yaml\naddendum: [invalid\n```\n")


@pytest.mark.parametrize("value,allowed,done,match", [
    (addendum(landing="done"), ["P1"], set(), "land next"),
    (addendum(pieces_done=["P2"]), ["P1"], set(), "header"),
    (addendum(pieces_done=["P99"]), ["P1"], set(), "header"),
    (addendum(step_up="P99"), ["P1"], set(), "planned"),
])
def test_l2_claims_done_missing_frontier_claim_and_unknown_ids(value, allowed, done, match):
    pieces = [piece(), piece("P2", risk="high", route="frontier")]
    with pytest.raises(R.FormError, match=match):
        R.validate_claims(value, header(pieces=allowed), pieces, done)


def test_next_seat_run_stops_at_both_seat_boundaries_and_continues_the_open_piece():
    pieces = [piece("P0"), piece(), piece("P2"), piece("P3", risk="high", route="frontier"), piece("P4")]
    assert R.next_seat(pieces, set())["pieces"] == ["P0"]
    assert R.next_seat(pieces, {"P0"})["pieces"] == ["P1", "P2"]
    assert R.next_seat(pieces, {"P0", "P1", "P2"})["role"] == "implementer"
    assert R.next_seat(pieces, {"P0", "P1", "P2"})["pieces"] == ["P3"]
    continued = addendum(landing="continues", pieces_done=["P1"], piece_open="P2: halfway")
    assert R.next_seat(pieces, {"P0", "P1"}, addendum=continued)["pieces"] == ["P2"]
    assert R.next_seat(pieces, {p["id"] for p in pieces}) is None


def test_pending_handup_is_a_boundary_then_becomes_the_next_seat():
    pieces = [piece(), piece("P2"), piece("P3"), piece("P4", after=["P3"]), piece("P5")]
    pending = {"P4": "A stronger seat should finish the seam"}
    assert R.next_seat(pieces, {"P1", "P2"}, pending=pending)["pieces"] == ["P3"]
    selected = R.next_seat(pieces, {"P1", "P2", "P3"}, pending=pending)
    assert selected["role"] == "step-up implementer" and selected["pieces"] == ["P4"]
    # No-seat diversion is pure selection only in R1; actual starts belong to R3.
    selected = R.next_seat(pieces, {"P1", "P2"}, pending=pending, step_up_available=False)
    assert selected["pieces"] == ["P3", "P5"]


def test_stepup_continues_on_the_same_seat_until_that_piece_is_done():
    pieces = [piece(), piece("P2")]
    previous = header(role="step-up implementer", step_up={"piece": "P1", "reason": "Finish it"})
    value = addendum(landing="continues", pieces_done=[], piece_open="P1: continue")
    selected = R.next_seat(pieces, set(), previous=previous, addendum=value, step_up_available=False)
    assert selected["role"] == "step-up implementer" and selected["pieces"] == ["P1"]
