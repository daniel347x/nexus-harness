"""Offline contract tests for the series relay, not the proxy relay marker."""
import contextlib
import copy
import hashlib
import json

import pytest
import yaml

import oc_relay as R
from test_relay_sqlite_fixtures import (RelayFixture, engine_root, open_store, stamp_bookkeeping,
                                        stamp_migrated, submit_handup)


def piece(pid="P1", *, risk="low", route=None, after=(), check=None):
    return {"id": pid, "risk": risk, "route": route, "after": list(after), "check": check,
            "touches": ["scripts/*.py", "src/x.py:work"],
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
    lambda p: p["pieces"][0].update(check="before"),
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


def test_c4_check_defaults_to_null_and_accepts_after():
    value = plan(piece(), piece("P2", after=["P1"], check="after"))
    value["pieces"][0].pop("check")
    assert [p["check"] for p in R.parse_piece_block(fenced(value))["pieces"]] == [None, "after"]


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


def test_addendum_carried_bytes_and_cap_include_the_whole_fence():
    original = fenced({"addendum": addendum()}).replace("\n", "\r\n")
    value, raw = R.parse_addendum("## Result\r\n" + original)
    assert raw == original
    assert original in R.leg_note(header(), [{"leg": 1, "text": raw}])
    # Add harmless YAML comment padding to check the exact whole-block boundary.
    base = fenced({"addendum": addendum()})
    prefix, closing = base.rsplit("```", 1)
    padded = prefix + "#" + "x" * (1500 - len(base) - 2) + "\n```" + closing
    assert len(padded) == 1500
    assert R.parse_addendum("## Result\n" + padded)[0] == value
    with pytest.raises(R.FormError, match="1,500"):
        R.parse_addendum("## Result\n" + padded.replace("#", "#x", 1))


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


@pytest.mark.parametrize("claimed", [["P2"], ["P2", "P1"], ["P1", "P1"]])
def test_c4_l2_requires_a_prefix_not_just_a_subset(claimed):
    with pytest.raises(R.FormError, match="pieces_done must be a prefix"):
        R.validate_claims(addendum(pieces_done=claimed), header(pieces=["P1", "P2"]), [piece(), piece("P2")], set())


def test_c4_continues_and_handups_cannot_jump_a_transitively_reopened_producer():
    pieces = [piece(), piece("P2", after=["P1"]), piece("P3", after=["P2"])]
    continued = addendum(landing="continues", pieces_done=[], piece_open="P3: halfway")
    previous = header(role="step-up implementer", pieces=["P3"], step_up={"piece": "P3", "reason": "Seam"})
    opts = {"pending": {"P3": "Seam"}, "reopened": {"P1"}}
    for extras in ({}, {"addendum": continued}, {"addendum": continued, "previous": previous}):
        selected = R.next_seat(pieces, {"P2"}, **opts, **extras)
        assert selected == {"role": "step-down implementer", "pieces": ["P1"], "step_up": None}
    assert R.next_seat(pieces, {"P1", "P2"}, **opts)["pieces"] == ["P3"]


def test_c4_a_run_does_not_extend_into_a_consumer_with_an_undone_ancestor():
    pieces = [piece(), piece("P2", after=["P1"]), piece("P4"), piece("P3", after=["P2"])]
    continued = addendum(landing="continues", pieces_done=[], piece_open="P4: halfway")
    assert R.next_seat(pieces, {"P2"}, addendum=continued, reopened={"P1"})["pieces"] == ["P4"]
    assert R.next_seat(pieces, {"P1", "P2"}, addendum=continued)["pieces"] == ["P4", "P3"]
    # A valid plan with a forward dependency starts at its first ready piece, not at its first row.
    assert R.next_seat([pieces[-1], *pieces[:-1]], {"P2"})["pieces"] == ["P1", "P4"]


def test_c4_a_run_ends_after_a_planned_check_or_a_reopened_piece():
    pieces = [piece(check="after"), piece("P2", after=["P1"])]
    assert R.next_seat(pieces, set())["pieces"] == ["P1"]
    pieces[0]["check"] = None
    assert R.next_seat(pieces, set())["pieces"] == ["P1", "P2"]
    assert R.next_seat(pieces, set(), reopened={"P1"})["pieces"] == ["P1"]


def test_c4_a_same_seat_independent_piece_does_not_share_a_repair_run():
    pieces = [piece(), piece("P2"), piece("P3", after=["P2"])]
    assert R.next_seat(pieces, set(), reopened={"P2"})["pieces"] == ["P1"]
    assert R.next_seat(pieces, {"P1"}, reopened={"P2"})["pieces"] == ["P2"]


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


TITLE = "⚖️ RESULT · Unit · Leg 1 · continues · @abcdef1 (base abcdef0) · contract [ap:SPEC] · 1/0/0"


def relay(series="[ap:SERIES]"):
    """The test-only typed fixture over the isolated engine every process_fixture test owns."""
    return RelayFixture(series)


def relay_read(series="[ap:SERIES]"):
    fixture = RelayFixture(series)
    try:
        return fixture.read()
    finally:
        fixture.close()


def landing(value=None, *, pieces=None, **changes):
    value = value or addendum()
    prompt = "S1: [binding] Keep the contract\nS2: Ordinary guidance\n"
    h = header(pieces=[p["id"] for p in pieces] if pieces else ["P1"])
    h["standing_prompt"]["sha256"] = R.prompt_sha256(prompt)
    return R.Landing(
        plan=plan(*(pieces or [piece(), piece("P2"), piece("P3")])), header=h, done=set(),
        note=R.known("## Result\n" + fenced({"addendum": value})), title=R.known(TITLE), prompt=R.known(prompt),
        git=R.known({"head": "abcdef1", "tree": "tree", "pushed": True, "empty": False, "files": ["scripts/x.py"]}),
        wait=R.known(R.Check("W", "pass")), stall=R.known({"stalled": False}),
        spills={}, pending={}, legs_used=1, leg_cap=4,
        # The landing table's authority is the committed hand-up and the typed standing lines, never the note.
        handup=R.known(copy.deepcopy(value)), standing=R.standing_lines(prompt), **changes)


@pytest.mark.parametrize("prefix,suffix,passes", [
    ("", "", True),
    ("", "\n## PARTIAL\nunfinished", False),
    ("", "\n## Continuation\nresumed", False),
    ("## PARTIAL\nold\n", "", True),
    ("```markdown\n## PARTIAL\n```\n", "", True),
    ("", "\n~~~markdown\n## PARTIAL\n~~~\n", True),
])
def test_l1_and_addendum_share_the_current_landing(prefix, suffix, passes):
    ctx = landing()
    ctx.note = R.known(prefix + ctx.note.value + suffix)
    assert (R.row_l1(ctx).status == "pass") is passes
    if passes:
        assert R.parse_addendum(ctx.note.value)[0] == addendum()
    else:
        with pytest.raises(R.FormError, match="newest marker must be ## Result"):
            R.parse_addendum(ctx.note.value)


@pytest.mark.parametrize("code,status,reason", [
    (0, "pass", ""), (2, "wait", ""), (4, "stop", "crashed"),
    (5, "wait", ""), (1, "stop", "crashed"),
])
def test_wait_mapping(code, status, reason):
    check = R.wait_mapping(code, text="Session gone" if code == 1 else "", now=1000)
    assert (check.status, check.reason) == (status, reason)
    if code == 1:
        assert "gone" in check.detail


def test_unknown_waits_again_until_its_limit_and_does_not_reset_on_exit_two():
    first = R.wait_mapping(5, now=1000)
    assert first.data["unknown_since"] == 1000
    assert R.wait_mapping(5, now=2799, unknown_since=1000).status == "wait"
    assert R.wait_mapping(5, now=2800, unknown_since=1000).reason == "crashed"


@pytest.mark.parametrize("row,change,reason", [
    ("W", lambda c: setattr(c, "wait", R.known(R.Check("W", "stop", "crashed"))), "crashed"),
    ("W2", lambda c: setattr(c, "stall", R.known({"stalled": True})), "stalled"),
    ("L1", lambda c: setattr(c, "note", R.known("## PARTIAL\n")), "crashed"),
    ("L2", lambda c: setattr(c, "handup", R.known(addendum(pieces_done=["P2"]))), "check_failed: addendum"),
    ("C1", lambda c: setattr(c, "prompt", R.known("Changed")), "check_failed: prompt_changed"),
    ("C3", lambda c: setattr(c, "handup", R.known(addendum(confidence="medium", departures=["S1: changed"]))),
     "check_failed: binding"),
    ("C3a", lambda c: setattr(c, "handup", R.known(addendum(stale=["S1: out of date"]))), "stale_binding"),
    ("C5", lambda c: c.git.value.update(head=None), "check_failed: git"),
    ("C6", lambda c: c.git.value.update(files=["outside/seam.py"]), "check_failed: diff_outside"),
    ("C12", lambda c: setattr(c, "handup", R.known(addendum(step_up="P2"))), ""),
    ("C13", lambda c: setattr(c, "handup", R.known(addendum(landing="blocked", pieces_done=[],
        piece_open="P1: decision needed", confidence="low"))), "low_confidence"),
    ("C16", lambda c: setattr(c, "handup", R.known(addendum(landing="continues", pieces_done=[],
        piece_open="P1: halfway"))), "spill_limit"),
    ("C17", lambda c: setattr(c, "legs_used", 4), "cap_reached"),
])
def test_c4_stops_and_backs_follow_the_table_order(row, change, reason):
    ctx = landing()
    if row == "C16":
        ctx.spills = {"P1": 1}
    change(ctx)
    result = R.landing_check(ctx)
    assert result["action"] == ("back" if row in ("L2", "C5", "C6") else
                                "step_up" if row == "C12" else "stop") and result["reason"] == reason
    early = row in ("W", "W2", "L1", "L2", "C5", "C6")
    assert result["complete"] is not early
    assert result["checks"][-1]["id"] == (row if early else "C17")


def test_r2_rows_are_explicit_named_slots_never_silent_passes():
    result = R.landing_check(landing())
    assert result["action"] == "continue"
    assert [c["id"] for c in result["checks"]] == [
        "W", "W2", "L1", "L2", "F", "C1", "C2", "C3", "C3a", "C4", "C5", "C6",
        "C7", "C8", "C9", "C10", "C11", "C12", "C13", "C14", "C15", "C14a", "C16", "C17"]
    assert {c["id"] for c in result["checks"] if c["status"] == "not_built"} == set()
    assert all(callable(run) for _, run in R.CHECK_ROWS)


def test_na_and_unknown_never_pass_and_only_unknown_flags():
    ctx = landing()
    ctx.git = R.Evidence("n/a", detail="No git input by construction")
    result = R.landing_check(ctx)
    assert not result["flags"]
    assert all(c["status"] == "n/a" for c in result["checks"] if c["id"] in ("C5", "C6"))
    ctx.git = R.Evidence("unknown", detail="Git read failed")
    result = R.landing_check(ctx)
    assert {c["id"] for c in result["flags"]} == {"C5", "C6", "C10"}
    assert result["action"] == "continue"


def test_c4_flags_and_handup_accumulate_but_cap_wins_over_held_prompt_change():
    ctx = landing(addendum(confidence="low", departures=["S2: used a different helper"],
                          step_up="P2", pieces_done=["P1"]))
    ctx.legs_used = 4
    result = R.landing_check(ctx)
    assert result["reason"] == "cap_reached"
    assert [c["id"] for c in result["flags"]] == ["C14", "C15"]
    assert result["step_up"]["piece"] == "P2"
    ctx.prompt = R.known("Changed standing prompt")
    result = R.landing_check(ctx)
    assert result["reason"] == "cap_reached" and result["checks"][-1]["id"] == "C17"
    assert result["detail"].splitlines() == [
        "C1 · check_failed: prompt_changed · The standing prompt's UTF-8 sha256 changed",
        "C17 · cap_reached · Pieces remain at the leg cap",
    ]


@pytest.mark.parametrize("cause,details", [
    ("planned", "P1 · planned"),
    ("confidence", "P1 · doubt: confidence: low"),
    ("unsure", "P1 · doubt: done_when_unsure: P1.1"),
    ("piece", "P1 · doubt: departures: P1: changed the seam"),
    ("item", "P1 · doubt: departures: P1.1: changed the seam"),
    ("standing", "P1 · doubt: departures: S2: changed the seam"),
    ("path", "P1 · doubt: departures: scripts/x.py: changed the seam"),
    ("selector", "P1 · doubt: C10: scripts/test_x.py"),
    ("glob", "P1 · doubt: C10: scripts/test_x.py"),
])
def test_c4_planned_and_doubt_holds_name_the_piece_and_signal(cause, details):
    pieces = [piece(risk="high", route="decide", check="after" if cause == "planned" else None),
              piece("P2", after=["P1"])]
    cases = {"confidence": {"confidence": "low"}, "unsure": {"done_when_unsure": ["P1.1: inspection needed"]}}
    token = {"piece": "P1", "item": "P1.1", "standing": "S2", "path": "scripts/x.py"}.get(cause)
    value = addendum(**({"confidence": "medium", "departures": [f"{token}: changed the seam"]}
                        if token else cases.get(cause, {})))
    ctx = landing(value, pieces=pieces)
    if cause in ("selector", "glob"):
        if cause == "glob":
            pieces[0]["tests"] = ["scripts/test_*.py::test_a"]
        ctx.git.value["integrity"] = [{"path": "scripts/test_x.py", "status": "available",
                                       "findings": ["Fewer assertions"]}]
    result = R.landing_check(ctx)
    assert (result["action"], result["reason"], result["detail"]) == (
        "stop", "check_due", f"C14a · check_due · {details}")


def test_c4_low_risk_or_no_dependant_leaves_only_the_audit_flag():
    for pieces in ([piece(), piece("P2", after=["P1"])], [piece(risk="high", route="decide"), piece("P2")]):
        result = R.landing_check(landing(addendum(confidence="low"), pieces=pieces))
        assert result["action"] == "continue"
        assert [flag["id"] for flag in result["flags"]] == ["C14"]


@pytest.mark.parametrize("departure", ["S2", "scripts/x.py"])
def test_c4_standing_line_and_path_doubt_hold_each_high_piece_even_with_same_landing_dependant(departure):
    pieces = [piece(risk="high", route="decide"), piece("P2", risk="high", route="decide"),
              piece("P3", after=["P1", "P2"])]
    ctx = landing(addendum(pieces_done=["P1", "P2", "P3"], confidence="medium",
                           departures=[f"{departure}: changed the seam"]), pieces=pieces)
    result = R.landing_check(ctx)
    assert result["reason"] == "check_due"
    assert result["detail"].splitlines() == [
        f"C14a · check_due · {pid} · doubt: departures: {departure}: changed the seam" for pid in ("P1", "P2")]


def test_c4_all_held_causes_and_cap_precedence():
    value = addendum(landing="continues", piece_open="P2: halfway", confidence="medium",
                     departures=["S1: the binding changes"], stale=["S1: contract needs revision"],
                     flag="question", flag_detail="Which API?")
    ctx = landing(value, pieces=[piece(check="after"), piece("P2", after=["P1"])])
    ctx.spills = {"P2": 1}
    result = R.landing_check(ctx)
    assert result["reason"] == "check_failed: binding"
    assert result["detail"].splitlines() == [
        "C3 · check_failed: binding · S1",
        "C3a · stale_binding · S1",
        "C13 · blocked · Which API?",
        "C14a · check_due · P1 · planned",
        "C16 · spill_limit · The piece or series spill limit was reached",
    ]
    held = landing(addendum(landing="continues", piece_open="P2: halfway"), pieces=ctx.plan["pieces"])
    held.spills = ctx.spills
    result = R.landing_check(held)
    assert result["reason"] == "check_due"
    assert next(c["data"] for c in result["checks"] if c["id"] == "C16") == {"P2": 2}
    held.legs_used = 4
    capped = R.landing_check(held)
    assert capped["reason"] == "cap_reached"
    assert capped["detail"] == result["detail"] + "\nC17 · cap_reached · Pieces remain at the leg cap"


def test_a_later_row_can_fill_a_flag_and_stepup_slot_without_changing_the_table_loop(monkeypatch):
    effort = lambda ctx: R.Check("C11", "flag", detail="Effort exceeded the planned calls",
                                step_up={"piece": "P2", "reason": "Finish the high-risk open piece"})
    monkeypatch.setattr(R, "CHECK_ROWS", tuple((row, effort if row == "C11" else run) for row, run in R.CHECK_ROWS))
    result = R.landing_check(landing())
    assert result["action"] == "step_up" and result["flags"][0]["id"] == "C11"
    ctx = landing()
    ctx.legs_used = 4
    assert R.landing_check(ctx)["reason"] == "cap_reached"


def test_l2_three_claim_fixtures_and_result_title():
    fixtures = [
        (addendum(landing="done"), "land next"),
        (addendum(pieces_done=["P2"]), "header"),
        (addendum(step_up="P99"), "planned"),
    ]
    for value, message in fixtures:
        ctx = landing(value)
        result = R.landing_check(ctx)
        assert result["checks"][-1]["id"] == "L2" and message in result["detail"]
    # A title is no longer a landing authority: the committed hand-up is.
    ctx = landing()
    ctx.title = R.known("⏳ Unit · S1 Leg 1")
    assert R.landing_check(ctx)["action"] == "continue"
    ctx.handup = R.Evidence("unknown", detail="No committed relay land submission")
    assert R.landing_check(ctx)["reason"] == "check_failed: addendum"
    ctx.handup = R.known(addendum())
    ctx.title = R.known("[name: not editable] [ap:SOCKET] " + TITLE + " #prog-result")
    assert R.landing_check(ctx)["action"] == "continue"


def test_c3a_nonbinding_stale_does_not_fire():
    result = R.landing_check(landing(addendum(stale=["S2: old guidance"])))
    assert result["action"] == "continue"
    assert next(c for c in result["checks"] if c["id"] == "C3a")["status"] == "pass"


@pytest.mark.parametrize("head,pushed,empty", [(None, True, False), ("head", False, False), ("head", True, True)])
def test_c5_exact_git_triggers(head, pushed, empty):
    ctx = landing()
    ctx.git.value.update(head=head, pushed=pushed, empty=empty)
    assert R.landing_check(ctx)["checks"][-1]["id"] == "C5"
    ctx.plan["series"]["push"] = "none"
    ctx.git.value.update(head="head", pushed=False, empty=True)
    ctx.handup = R.known(addendum(landing="blocked", pieces_done=[], piece_open="P1: stopped"))
    result = R.landing_check(ctx)
    assert result["reason"] == "blocked" and result["checks"][-1]["id"] == "C17"


def test_c4_c5_names_unclean_paths_and_permits_an_empty_repair(relay_git):
    root, git, commit = relay_git
    base = commit("source.py", "value = 1\n")
    (root / "source.py").write_text("value = 2\n")
    (root / "new test.log").write_text("not committed\n")
    ctx = landing()
    ctx.plan["series"]["push"] = "none"
    ctx.git = R.git_facts(root, base)
    result = R.landing_check(ctx)
    assert result["detail"] == "Uncommitted or untracked paths: source.py, new test.log"
    git("checkout", "--", "source.py")
    (root / "new test.log").unlink()
    ctx.git = R.git_facts(root, base)
    assert R.landing_check(ctx)["reason"] == "check_failed: git"
    ctx.reopened = {"P1"}
    assert R.landing_check(ctx)["action"] == "continue"


def test_c6_declared_scope_flags_undeclared_backs_and_future_handup_is_not_a_write_grant():
    value = addendum(confidence="medium", departures=["outside/seam.py: declared deviation"])
    ctx = landing(value)
    ctx.git.value["files"] = ["outside/seam.py"]
    result = R.landing_check(ctx)
    assert [c["id"] for c in result["flags"]] == ["C6", "C15"]
    ctx.handup = R.known(addendum(step_up="P2"))
    ctx.plan["pieces"][1]["touches"] = ["outside/seam.py"]
    result = R.landing_check(ctx)
    assert result["reason"] == "check_failed: diff_outside" and result["checks"][-1]["id"] == "C6"
    ctx.plan["series"]["allowed_paths"] = ["outside/*.py"]
    assert R.landing_check(ctx)["action"] == "step_up"
    ctx.git.value["files"] = ["src/x.py", "scripts/test_new.py"]
    assert R.row_c6(ctx).status == "pass"


def test_c12_pending_handup_and_c13_blocked_pending_decision():
    pieces = [piece(), piece("P2"), piece("P3", after=["P2"])]
    ctx = landing(addendum(step_up="P3"), pieces=pieces)
    result = R.landing_check(ctx)
    pending = next(c for c in result["checks"] if c["id"] == "C12")
    assert pending["status"] == "pending" and pending["data"]["piece"] == "P3"
    assert result["action"] == "continue"
    ctx.handup = R.known(addendum(landing="blocked", pieces_done=[], piece_open="P1: stopped",
                                 step_up="P3", confidence="low"))
    assert R.landing_check(ctx)["reason"] == "low_confidence"


def test_c14_finished_handup_is_only_a_flag_and_c13_flag_is_a_decision():
    ctx = landing(addendum(step_up="P1"))
    result = R.landing_check(ctx)
    assert result["action"] == "continue" and [c["id"] for c in result["flags"]] == ["C14"]
    ctx.handup = R.known(addendum(flag="question", flag_detail="Which interface should this use?"))
    assert R.landing_check(ctx)["reason"] == "blocked"


def test_both_spill_limits_and_exact_one_third_boundary():
    pieces = [piece(f"P{i}") for i in range(1, 7)]
    ctx = landing(addendum(landing="continues", pieces_done=[], piece_open="P1: half"), pieces=pieces)
    assert R.landing_check(ctx)["action"] == "continue"
    ctx.spills = {"P2": 1}
    assert R.landing_check(ctx)["action"] == "continue"  # exactly one third
    ctx.spills["P3"] = 1
    assert R.landing_check(ctx)["reason"] == "spill_limit"
    ctx.spills = {"P1": 1}
    assert R.landing_check(ctx)["reason"] == "spill_limit"  # same piece twice


def test_git_facts_reads_committed_delta_and_push_state(tmp_path):
    import subprocess
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True).stdout.strip()
    git("init")
    git("config", "user.name", "Relay test")
    git("config", "user.email", "relay@example.invalid")
    empty = R.git_facts(tmp_path, None)
    assert empty.status == "available" and empty.value["head"] is None
    (tmp_path / "one.py").write_text("base\n")
    git("add", ".")
    git("commit", "-m", "Base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "one.py").write_text("head\n")
    git("commit", "-am", "Head")
    facts = R.git_facts(tmp_path, base)
    assert facts.status == "available"
    assert facts.value["files"] == ["one.py"] and facts.value["base"] == base
    assert facts.value["pushed"] is False and facts.value["tree"] == git("rev-parse", "HEAD^{tree}")
    git("update-ref", "refs/remotes/origin/test", "HEAD")
    assert R.git_facts(tmp_path, base).value["pushed"] is True
    assert R.git_facts(tmp_path / "missing", base).status == "unknown"


# Trimmed live OpenCode 2.3.0 JSON, captured read-only on 2026-11-17.
# Full provenance and the paired Claude capture: [ap:I9C4AI].
OC_LIVE = {
    "session": {"id": "ses_e164c8ff0ffemfWLbiCdDERo3y", "time": {"updated": 1794932814667}},
    "active": {"ses_e164c8ff0ffemfWLbiCdDERo3y": {"type": "running"}},
    "stream": {"type": "assistant", "time": {"created": 1794933530358, "firstToken": 1794933535030}},
    "tool": {"type": "assistant", "time": {"created": 1794933522441, "firstToken": 1794933524228,
        "streamed": 1794933541448}, "content": [{"type": "tool", "name": "shell", "state": {"status": "running"},
        "time": {"created": 1794933536575, "ran": 1794933541447}}]},
    "done": {"type": "assistant", "time": {"created": 1794932805358, "firstToken": 1794932807580,
        "streamed": 1794932809024, "completed": 1794932811779}, "content": [{"type": "tool", "name": "shell",
        "state": {"status": "completed"}, "time": {"created": 1794932808806, "ran": 1794932809023,
        "completed": 1794932811756}}]},
    "shell": {"id": "sh_1ea4e5a95001ZRgeUvuHUCA6yD", "status": "running", "time": {"started": 1794932366003}},
}
CC_LIVE = {
    "record": {"owner": "host", "state": "ready", "native_session_state": "running", "pending_message_uuids": [],
        "background_tasks": {}, "background_unsettled": False, "last_activity_at": 1794933600.5452528},
    "call": {"type": "assistant", "timestamp": "2026-11-17T16:40:37.719Z", "message": {
        "id": "msg_011Ch8qChiCz4GpMZFkYbMpQ", "stop_reason": "tool_use", "content": [{
            "type": "tool_use", "id": "toolu_01VYUrnDgRNXbPH5Hv138xfx", "name": "mcp__workflowy__node",
            "input": {"verb": "read", "params": {}}}]}},
    "result": {"type": "user", "timestamp": "2026-11-17T16:40:39.238Z", "message": {"content": [{
        "type": "tool_result", "tool_use_id": "toolu_01VYUrnDgRNXbPH5Hv138xfx",
        "content": [{"type": "text", "text": "…"}]}]}},
    "task": {"type": "system", "subtype": "task_started", "task_id": "b6vh4wp0f",
        "tool_use_id": "toolu_017wYHQFED43RWJNq3uzrR8Q", "is_backgrounded": True,
        "task_type": "local_bash", "started_at": 1794933059.3827326},
}


@pytest.mark.parametrize("activity", ["silence", "tool", "shell", "stream"])
def test_w2_opencode_live_json_silence_or_activity_running_forty_minutes(activity):
    fixture = copy.deepcopy(OC_LIVE)
    now = 1794933542 + 40 * 60
    message = fixture[activity] if activity in ("tool", "stream") else fixture["done"]
    result = R.opencode_stall(fixture["session"], [message], fixture["active"],
                              [fixture["shell"]] if activity == "shell" else [], now=now, minutes=20)
    assert result["stalled"] is (activity == "silence")


def test_w2_opencode_uses_every_named_clock_and_busy_membership():
    fixture = copy.deepcopy(OC_LIVE)
    now = 1794936000
    message = fixture["done"]
    for owner, field in [(fixture["session"]["time"], "updated"), (message["time"], "created"),
                          *[(message["time"], k) for k in ("firstToken", "streamed", "completed")],
                          *[(message["content"][0]["time"], k) for k in ("created", "ran", "completed")]]:
        old = owner[field]
        owner[field] = (now - 1) * 1000
        assert not R.opencode_stall(fixture["session"], [message], fixture["active"], [], now=now, minutes=20)["stalled"]
        owner[field] = old
    assert not R.opencode_stall(fixture["session"], [message], {}, [], now=now, minutes=20)["stalled"]
    with pytest.raises(ValueError):
        R.opencode_stall({"id": "s"}, [], {"s": {}}, [], now=now, minutes=20)


@pytest.mark.parametrize("activity", ["silence", "tool", "background", "unsettled", "stream"])
def test_w2_claude_live_pair_silence_or_activity_running_forty_minutes(activity):
    fixture = copy.deepcopy(CC_LIVE)
    now = fixture["record"]["last_activity_at"] + 40 * 60
    records = [fixture["call"]] if activity == "tool" else [fixture["call"], fixture["result"]]
    if activity == "background":
        fixture["record"]["background_tasks"] = {"b6vh4wp0f": fixture["task"]}
    if activity == "unsettled":
        fixture["record"]["background_unsettled"] = True
    if activity == "stream":
        # The native host updates last_activity_at on each streaming stdout chunk.
        fixture["record"]["last_activity_at"] = now - 1
    result = R.claude_stall(fixture["record"], records, now=now, minutes=20)
    assert result["stalled"] is (activity == "silence")
    assert result["open_tools"] == (1 if activity == "tool" else 0)


def test_w2_claude_steer_does_not_hide_an_open_foreground_tool_and_old_turn_is_not_current():
    fixture = copy.deepcopy(CC_LIVE)
    records = [fixture["call"], {"type": "user", "message": {"content": "A mid-turn steer"}}]
    assert not R.claude_stall(fixture["record"], records, now=1794940000, minutes=20)["stalled"]
    records += [{"type": "assistant", "message": {"id": "closed", "stop_reason": "end_turn", "content": []}},
                {"type": "user", "message": {"content": "New turn"}}]
    assert R.claude_stall(fixture["record"], records, now=1794940000, minutes=20)["stalled"]
    fixture["record"]["native_session_state"] = "idle"
    assert not R.claude_stall(fixture["record"], [], now=1794940000, minutes=20)["stalled"]
    fixture["record"]["pending_message_uuids"] = ["input"]
    assert R.claude_stall(fixture["record"], [], now=1794940000, minutes=20)["stalled"]


class FakeRuntime:
    """No live API, ledger, process launch or git write."""
    def __init__(self, pieces=None, landings=None):
        self.plan = plan(*(pieces or [piece(), piece("P2"), piece("P3")]))
        self.prompt = "S1: [binding] Keep the API\n" + fenced(self.plan)
        first = header(**R.next_seat(self.plan["pieces"], set()))
        first["standing_prompt"]["sha256"] = R.prompt_sha256(self.prompt)
        self.notes = {"[ap:SERIES]": "Series dock", "[ap:SPROMP]": self.prompt, "[ap:FIRSTL]": R.leg_note(first, [])}
        self.names = {"[ap:FIRSTL]": "⏳ Unit · S1 Leg 1"}
        self.child_rows = {"[ap:SERIES]": [{"uuid": "[ap:FIRSTL]", "name": self.names["[ap:FIRSTL]"]}]}
        self.notes["[ap:DEVLIST]"] = (
            "/tmp/opencode/PROG/relay/SERIES · Existing fixture registration · at the program's seal\n")
        self.names["[ap:DEVLIST]"] = "🧹 Development artifacts"
        self.child_rows["[ap:PROG]"] = [{"uuid": "[ap:DEVLIST]", "name": self.names["[ap:DEVLIST]"]}]
        self.landings = landings or [addendum(pieces_done=["P1"]), addendum(landing="done", pieces_done=["P2", "P3"])]
        self.started, self.running, self.waited, self.captures = [], set(), [], []
        self.on_wait = None
        self.wait_codes = []
        self.refusal = None
        self.appends = []
        self.series = "[ap:SERIES]"

    def refresh_prompt(self, *, arming=False):
        self.prompt = "S1: [binding] Keep the API\n" + fenced(self.plan)
        self.notes["[ap:SPROMP]"] = self.prompt
        if arming:
            first = header(**R.next_seat(self.plan["pieces"], set()))
            first["standing_prompt"]["sha256"] = R.prompt_sha256(self.prompt)
            self.notes["[ap:FIRSTL]"] = R.leg_note(first, [])

    def read(self, handle):
        return self.names.get(handle, "Fixture node"), self.notes[handle]

    def children(self, handle):
        return copy.deepcopy(self.child_rows.get(handle, []))

    def capture(self, parent, name, note, *, record_kind="note"):
        assert parent == self.series
        assert record_kind == ("report" if name.startswith("📊 Series report") else
                               "socket" if name.startswith("⏳ ") else "note")
        handle = f"[ap:CAP{len(self.captures):04d}]"
        self.captures.append((parent, name, note))
        self.names[handle], self.notes[handle] = name, note
        self.child_rows[parent].append({"uuid": handle, "name": name})
        return handle

    def append(self, handle, text, separator="\n\n"):
        self.appends.append((handle, text))
        self.notes[handle] += separator + text

    def replace_slots(self, handle, replacements):
        for token, value in replacements.items():
            self.notes[handle] = self.notes[handle].replace(token, value)

    def ledger(self, sid, started, worktree, scratch, **kw):
        return R.known({"sessions": [{"id": sid, "backend": "opencode", "agent": "fixture",
                                     "first_call": 1, "last_call": 2}],
            "calls": [{"session_id": sid, "input_uncached": 1, "cache_read": 0, "cache_write": 0, "output": 2,
                       "context_tokens": 3}], "tools": [{"id": "test-run", "session_id": sid, "backend": "opencode",
                "tool": "shell", "class": "tests", "input": {"command": "bash scripts/run_tests.sh scripts/test_x.py"},
                "started_at": 10, "ended_at": 11, "exit_code": 0}],
            "backend": "opencode", "worktree": worktree, "scratch": scratch, "refreshed_at": 100, "refresh": {}})

    def run_claim(self, item, git, worktree):
        return R.known({"run": item["run"], "exit": 0, "stdout": "", "stderr": ""})

    def claim_batch(self, git, worktree):
        return contextlib.nullcontext(lambda item, evidence: self.run_claim(item, evidence, worktree))

    def first_turn_error(self, sid):
        return R.known(False)

    def validate_agent(self, agent):
        if agent == "unknown-agent":
            raise R.FormError("Unknown agent")

    def find_session(self, socket):
        return R.known(next((s["session"] for s in self.started if s["socket"] == socket), None))

    def finish_first_input(self, sid):
        # Every fixture session answers as already received: their starts are create-and-send by construction.
        return {"session": sid, "backend": "opencode", "message_id": f"msg_{sid}",
                "state": "delivered", "sent": False}

    def first_input_witness(self, sid):
        return {"present": True, "id": f"msg_{sid}", "read": "fixture"}

    def start_leg(self, agent, socket, program, role):
        assert not self.running, "Two legs were running at once"
        if self.refusal:
            raise self.refusal
        sid = f"ses_leg{len(self.started) + 1}"
        self.started.append({"session": sid, "agent": agent, "socket": socket, "program": program, "role": role})
        self.running.add(sid)
        return sid

    def claimed_head(self):
        """The head this worker would cite: the git boundary the test already controls."""
        try:
            facts = R.git_facts(None, None)
        except (OSError, TypeError, ValueError):
            return None
        return (facts.value or {}).get("head") if facts.status == "available" else None

    def submit(self, sid, value, *, attempt=None):
        """Commit the worker's landing as one structured hand-up, never a parsed note."""
        run = R.RelayRun(self.series)
        try:
            view = run.read()
            leg = next((row for row in view["legs"] if row.get("session") == sid), None)
            assert leg is not None, f"No typed relay leg owns session {sid}"
            submit_handup(run, leg["leg"], value, self.claimed_head(), attempt=attempt)
        finally:
            run.close()

    def wait_leg(self, sid):
        assert sid in self.running
        self.waited.append(sid)
        if self.on_wait:
            self.on_wait()
        if self.wait_codes:
            code = self.wait_codes.pop(0)
            if code != 0:
                return code, "Fixture wait observation"
        self.running.remove(sid)
        row = next(s for s in self.started if s["session"] == sid)
        value = self.landings[len(self.started) - 1]
        self.submit(row["session"], value)
        self.notes[row["socket"]] += "\n## Result\n" + fenced({"addendum": value})
        self.names[row["socket"]] = TITLE
        return 0, "Done"

    def stall(self, sid, minutes):
        return R.known({"stalled": False})


@pytest.fixture
def process_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    engine = engine_root(tmp_path, monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    monkeypatch.setattr(R, "git_facts", lambda worktree, previous, **kw: R.known({
        "base": previous, "head": "abcdef1", "tree": "tree", "pushed": True, "files": ["scripts/x.py"],
        "empty": False, "diff_stat": " scripts/x.py | 1 +"}))
    monkeypatch.setattr(R, "build_prescreen", fake_prescreen)
    return tmp_path


def fake_prescreen(state, runtime, **kw):
    sections = {"done_when_trace": {"status": "available", "items": [
        {**item, "status": "available", "result": "green" if item["kind"] != "review" else "review"}
        for record in kw.get("records", [state]) for p in record["plan"]["pieces"] for item in p["done_when"]]}}
    handle = runtime.capture(state["series"], "🔬 Pre-screen", fenced({"paths": {}}))
    return {"handle": handle, "paths": {}, "base": kw.get("base") or state["base"], "head": state["head"],
            "sections": sections, "worktrees": {"status": "available"}}


def start_args(*flags):
    return R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
                                 "--agent", "cheap-one,cheap-two", "--round", "--foreground",
                                 "--records", "legacy", *flags])


def resume_args(*flags):
    return R.parser().parse_args(["resume", "--series", "[ap:SERIES]", *flags])


@pytest.fixture
def resume_store(process_fixture, monkeypatch):
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    return relay()


def test_commit_resume_is_complete_when_the_caller_dies_after_the_single_cas(resume_store, monkeypatch):
    runtime = FakeRuntime(pieces=[piece(check="after"), piece("P2", after=["P1"])],
                          landings=[addendum()])
    assert R.start(start_args(), runtime=runtime) == 3
    writer = resume_store.writer
    held = resume_store.read()
    writer.credit_landing(
        "[ap:SERIES]", 1, 1, leg_status=held["legs"][0]["phase"],
        piece_updates=[{"piece_id": "P1", "reopened_ruling_ap": "[ap:OLDRUL]", "reopened_check_ap": "[ap:OLDCHK]"}],
        leg_flags=[flag for flag in held["flags"] if flag.get("leg") == 1])
    writer.upsert_evaluation("[ap:SERIES]", 1, 2, status="pending")
    state = resume_store.read()
    assert state["outcome"]["landing_stop"] == "held" and "P1" in state["reopened"]
    args = resume_args("--ruling", "[ap:DECISION]")
    admitted = R.prepare_resume_inputs(state, args, runtime)
    native = writer.apply_resume
    calls = []

    def die_after_commit(*values, **fields):
        calls.append(fields)
        native(*values, **fields)
        raise OwnerDied("The caller died after the atomic resume")

    monkeypatch.setattr(writer, "apply_resume", die_after_commit)
    with pytest.raises(OwnerDied):
        R.commit_resume(resume_store, args, admitted, expected_version=state["revision"])
    after = resume_store.read()
    assert len(calls) == 1 and calls[0]["cleared_reopens"] == ["P1"]
    assert calls[0]["leg_reentries"] == [{
        "leg_num": 1, "status": "processed", "resumed_after": "check_due", "abandoned_evaluation_num": 2}]
    assert after["outcome"] is None and after["reopened"] == {}
    assert after["legs"][0]["phase"] == "processed"
    assert after["legs"][0]["resumed_after"] == "check_due"
    assert not after["legs"][0].get("evaluation_pending")
    assert after["legs"][0]["evaluations"][-1]["abandoned"]
    assert after["head"] == state["head"] and after["credited_head"] == state["credited_head"]
    assert after["flags"] == state["flags"]


def without_test_runs(snapshot):
    """The typed graph without the append-only test-run journal an admission probe legitimately records."""
    return {key: value for key, value in snapshot.items() if key != "test_runs"}


def assert_resume_refused(store, runtime, match, *flags):
    before = without_test_runs(store.snapshot())
    with pytest.raises((R.FormError, R.RelayError), match=match):
        R.resume(resume_args(*flags), runtime=runtime)
    assert without_test_runs(store.snapshot()) == before


def test_c4_start_refuses_a_first_header_that_runs_past_a_planned_check(process_fixture):
    runtime = FakeRuntime([piece(check="after"), piece("P2", after=["P1"])])
    state = R.validate_start(start_args(), runtime)
    assert state["legs"][0]["header"]["pieces"] == ["P1"]
    h = {**state["legs"][0]["header"], "pieces": ["P1", "P2"]}
    runtime.notes["[ap:FIRSTL]"] = R.leg_note(h, [])
    with pytest.raises(R.FormError, match="first header's pieces and role"):
        R.validate_start(start_args(), runtime)


def test_c4_start_refuses_a_check_without_a_dependant(process_fixture):
    runtime = FakeRuntime([piece(check="after"), piece("P2")])
    with pytest.raises(R.FormError, match="P1: check: after needs a dependant"):
        R.validate_start(start_args(), runtime)


@pytest.mark.parametrize("legs,ok", [(0, False), (1, True), (8, True), (16, True), (17, False)])
def test_c4_start_takes_one_to_sixteen_legs_and_defaults_to_sixteen(process_fixture, legs, ok):
    assert start_args().legs == 16
    runtime = FakeRuntime([piece(check="after"), piece("P2", after=["P1"])])
    if ok:
        assert R.validate_start(start_args("--legs", str(legs)), runtime)["legs"][0]["leg"] == 1
    else:
        with pytest.raises(R.FormError, match="--legs is between 1 and 16"):
            R.validate_start(start_args("--legs", str(legs)), runtime)


def test_rtm_prose_changes_nothing_parsed(process_fixture):
    """Dan's rows ([ap:R5P3MF] section 9, lane C) are prose outside the piece block: the same pieces, the same
    standing lines and the same arming, each prompt on its own exact digest. Rows are D<n>, because S<n> is the
    relay's own standing-line id, which standing_lines reads at arming, at resume and in C3 ([ap:M0GRGI])."""
    block = fenced(FakeRuntime().plan)
    standing = "S1: [binding] Keep the API\nS2: Ordinary guidance for every leg\n"
    paragraphs = {"P1": ("Add the helper in scripts/x.py", "Why: D1, D2 · enables D3", " (per D1)"),
                  "P2": ("Call it from the command", "Why: D3 · guards D4", " (per D1×D3 · by: series author)"),
                  "P3": ("Keep the fixture runnable", "Why: engineering · keeps the test fixture runnable", "")}
    rows = ("## Dan's rows these pieces serve\n\n"
            'D1 · goal · quoted · "It should feel good to use, not `chaotic`." · [ap:SOURCE] l.44 (2026-11-21)\n'
            'D2 · bar · summarized · "a few hours, and done very solidly"\n'
            'D3 · condition · filled · series author · "Only once the series is armed."\n'
            'D4 · never · filled · Manager · "Never halt a leg for nothing."\n\n'
            "Each piece's `Why:` line names the rows it serves. They explain the piece and never override its "
            "paragraph. If a paragraph cannot satisfy a row it cites, do not choose between them: land `blocked` "
            "with `flag: contract`, naming both.\n\n")
    legacy = standing + "".join(f"\n### {pid}\n\n{text}.\n" for pid, (text, _, _) in paragraphs.items()) + "\n" + block
    rtm = standing + "".join(f"\n### {pid}\n\n{why}\n{text}{per}.\n" for pid, (text, why, per) in paragraphs.items())
    rtm += "\n" + rows + block
    assert R.parse_piece_block(rtm) == R.parse_piece_block(legacy) == FakeRuntime().plan
    assert R.standing_lines(rtm) == R.standing_lines(legacy)
    assert {sid: line["binding"] for sid, line in R.standing_lines(rtm).items()} == {"S1": True, "S2": False}
    digests = {"legacy": R.prompt_sha256(legacy), "rtm": R.prompt_sha256(rtm)}
    assert digests["legacy"] != digests["rtm"]

    def arm(prompt, digest):
        runtime = FakeRuntime()
        runtime.prompt = runtime.notes["[ap:SPROMP]"] = prompt
        first = header(**R.next_seat(runtime.plan["pieces"], set()))
        first["standing_prompt"]["sha256"] = digest
        runtime.notes["[ap:FIRSTL]"] = R.leg_note(first, [])
        return R.validate_start(start_args(), runtime)

    states = {}
    for name, prompt in (("legacy", legacy), ("rtm", rtm)):
        state = arm(prompt, digests[name])
        assert state["standing_prompt"]["sha256"] == digests[name]
        state.pop("created")
        states[name] = json.loads(json.dumps(state).replace(digests[name], "<its own digest>"))
    assert states["rtm"] == states["legacy"]
    for prompt, other in ((rtm, digests["legacy"]), (legacy, digests["rtm"])):
        with pytest.raises(R.FormError, match="standing prompt sha256 differs"):
            arm(prompt, other)


def test_owner_two_legs_one_at_a_time_and_report_has_no_invented_measurements(process_fixture):
    runtime = FakeRuntime()
    assert R.start(start_args("--then", "Run the series audit"), runtime=runtime) == 0
    state = relay_read()
    assert state["outcome"]["reason"] == "series_done"
    assert len(runtime.started) == 2 and not runtime.running
    second = R.parse_leg_header(runtime.notes[runtime.started[1]["socket"]])["series_leg"]
    assert second["pieces"] == ["P2", "P3"] and second["leg"] == 2
    assert state["addenda"][0]["text"] in runtime.notes[runtime.started[1]["socket"]]
    report = yaml.safe_load(runtime.captures[-1][2].split("```yaml\n", 1)[1].rsplit("```", 1)[0])["series_report"]
    assert report["legs"][0]["calls"] == 1 and report["legs"][0]["tokens"] == 3
    assert report["audit"]["work_order_items"] in (None, 0) and report["prescreen"] is not None
    assert report["then"] == "Run the series audit"
    assert not R.owner_alive(state)


def test_next_with_nothing_left_converts_to_done_without_another_start(process_fixture):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    assert R.start(start_args(), runtime=runtime) == 0
    state = relay_read()
    assert len(runtime.started) == 1 and state["legs"][-1]["landing"] == "next → done"
    assert state["series_result"] == "missing"


def test_owner_survives_start_refusals_without_bypassing_the_start_owner(process_fixture):
    import oc_backend
    for refusal in (SystemExit(6), SystemExit(7), SystemExit("Socket guard refused"),
                    oc_backend.SeatError("Quota guard refused", exit_code=6)):
        runtime = FakeRuntime()
        runtime.refusal = refusal
        # A different series per case in the same isolated engine, without touching any live state.
        store = relay()
        store.reset()
        assert R.start(start_args(), runtime=runtime) == 3
        assert store.read()["outcome"]["reason"] == "start_refused"
        assert runtime.captures[-1][1].endswith("start_refused")


def test_cancel_during_a_leg_processes_its_landing_and_starts_nothing_else(process_fixture):
    runtime = FakeRuntime()
    runtime.on_wait = lambda: R.cancel(R.parser().parse_args(["cancel", "--series", "[ap:SERIES]"]))
    assert R.start(start_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "cancelled" and state["done"] == ["P1"]
    assert len(runtime.started) == 1 and state["legs"][0]["phase"] == "processed"


def test_seats_change_next_start_and_ruling_is_only_in_the_next_header(process_fixture):
    runtime = FakeRuntime()
    def switch():
        runtime.on_wait = None
        R.seats(R.parser().parse_args(["seats", "--series", "[ap:SERIES]", "--agent", "new-cheap",
                                      "--finder-agent", "new-finder", "--adjudicator-agent", "new-ruler"]),
                runtime=runtime)
        relay().set_ruling("[ap:RULING]")
    runtime.on_wait = switch
    assert R.start(start_args(), runtime=runtime) == 0
    assert [s["agent"] for s in runtime.started] == ["cheap-one", "new-cheap"]
    state = relay_read()
    assert state["cast"]["finder"] == "new-finder" and state["cast"]["adjudicator"] == "new-ruler"
    assert state["legs"][1]["header"]["ruling"] == "[ap:RULING]"
    assert state["legs"][0]["header"]["ruling"] is None


def test_frontier_boundary_starts_the_implementer_seat_not_a_cheap_leg(process_fixture):
    pieces = [piece(), piece("P2", risk="high", route="frontier"), piece("P3")]
    runtime = FakeRuntime(pieces=pieces, landings=[addendum(pieces_done=["P1"]),
        addendum(pieces_done=["P2"]), addendum(landing="done", pieces_done=["P3"])])
    assert R.start(start_args("--implementer-agent", "frontier"), runtime=runtime) == 0
    assert [s["agent"] for s in runtime.started] == ["cheap-one", "frontier", "cheap-one"]
    assert [s["role"] for s in runtime.started] == ["step-down implementer", "implementer", "step-down implementer"]


def test_start_refuses_a_second_arm_on_the_typed_series(process_fixture):
    """The armed series is refused once; SQLite's one transaction replaces the deleted JSON journal recovery."""
    runtime = FakeRuntime()
    state = R.validate_start(start_args(), runtime)
    store = relay()
    store.seed(state)
    with pytest.raises(R.RelayConflict, match="already exists"):
        R.start(start_args(), runtime=runtime)
    assert store.read()["series"] == "[ap:SERIES]"
    assert store.snapshot()["series_rows"][0]["series_ap"] == "[ap:SERIES]"


def test_resume_refuses_a_finished_close_and_finds_an_unpublished_session(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    R.start(start_args(), runtime=runtime)
    store = relay()
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    args = R.parser().parse_args(["resume", "--series", "[ap:SERIES]", "--ruling", "[ap:RULING]",
                                 "--finder-agent", "finder", "--adjudicator-agent", "ruler"])
    with pytest.raises(R.FormError, match="The series close is finished"):
        R.resume(args, runtime=runtime)
    assert len(runtime.started) == 1
    # Crash window after session creation but before its id was committed.
    store.reset()
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    state = R.validate_start(start_args(), runtime)
    state["legs"][0].update(phase="starting", agent="cheap-one")
    sid = runtime.start_leg("cheap-one", "[ap:FIRSTL]", "[ap:PROG]", "step-down implementer")
    store.seed(state)
    assert R.owner(store, runtime=runtime) == 0
    assert runtime.waited == [sid] and len(runtime.started) == 1


@pytest.mark.parametrize("code", [0, 1, 3])
def test_wait_reattaches_and_returns_the_stored_exit(process_fixture, code, capsys):
    runtime = FakeRuntime()
    state = R.validate_start(start_args(), runtime)
    state.update(outcome={"code": code, "reason": "series_done" if code == 0 else "crashed", "detail": "Fixture outcome"},
                 report="[ap:REPORT]")
    store = relay()
    store.seed(state)
    assert R.wait(R.parser().parse_args(["wait", "--series", "[ap:SERIES]", "--max", "0"])) == code
    assert capsys.readouterr().out.startswith(state["outcome"]["reason"])


def test_wait_running_at_max_and_status_json(process_fixture, capsys):
    runtime = FakeRuntime()
    state = R.validate_start(start_args(), runtime)
    store = relay()
    store.seed(state)
    assert R.wait(R.parser().parse_args(["wait", "--series", "[ap:SERIES]", "--max", "0"])) == 2
    assert "relay wait" in capsys.readouterr().out
    assert R.status(R.parser().parse_args(["status", "--series", "[ap:SERIES]", "--json"])) == 0
    assert json.loads(capsys.readouterr().out)["current_leg"] == 1


def test_start_parses_and_keeps_every_flag_and_checks_tokens_before_launch(process_fixture):
    runtime = FakeRuntime()
    runtime.notes["[ap:AUDIT]"] = "Audit dock"
    runtime.child_rows["[ap:AUDIT]"] = [{"uuid": "[ap:FINDER]", "name": "Finder"},
                                      {"uuid": "[ap:RULER]", "name": "Adjudicator"}]
    for handle, role in (("[ap:FINDER]", "FINDINGS_AUDITOR"), ("[ap:RULER]", "ADJUDICATOR")):
        runtime.notes[handle] = f"session_role: {role}\n‹relay:base› ‹relay:head› ‹relay:prescreen›"
    args = R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]", "--agent", "cheap",
        "--audit", "[ap:AUDIT]", "--finder-agent", "finder", "--adjudicator-agent", "ruler",
        "--step-up-agent", "stepper", "--implementer-agent", "frontier", "--legs", "3", "--lump", "first",
        "--overlap", "--worktree", str(process_fixture), "--scratch", str(process_fixture / "scratch"),
        "--then", "Run the next series", "--stall-minutes", "22", "--unknown-minutes", "32"])
    state = R.validate_start(args, runtime)
    assert state["options"] == vars(args)
    assert state["audit_sockets"] == {"finder": "[ap:FINDER]", "adjudicator": "[ap:RULER]"}
    assert R.validate_start(start_args(), FakeRuntime())["options"]["scratch"] == "/tmp/opencode/PROG"
    runtime.notes["[ap:FINDER]"] = runtime.notes["[ap:FINDER]"].replace("‹relay:head›", "")
    with pytest.raises(R.FormError, match="slot token"):
        R.validate_start(args, runtime)
    assert not runtime.started and not runtime.captures


def test_start_validates_hash_piece_run_frontier_agent_and_known_agents(process_fixture, capsys):
    runtime = FakeRuntime()
    runtime.notes["[ap:SPROMP]"] += "\nChanged"
    with pytest.raises(R.FormError, match="sha256"):
        R.validate_start(start_args(), runtime)
    assert "Standing prompt sha256:" in capsys.readouterr().out
    runtime = FakeRuntime()
    runtime.notes["[ap:FIRSTL]"] = runtime.notes["[ap:FIRSTL]"].replace("- P2\n", "")
    with pytest.raises(R.FormError, match="next-seat"):
        R.validate_start(start_args(), runtime)
    with pytest.raises(R.FormError, match="implementer-agent"):
        R.validate_start(start_args(), FakeRuntime(pieces=[piece("P0")]))
    with pytest.raises(R.FormError, match="Unknown agent"):
        R.validate_start(start_args("--agent", "unknown-agent"), FakeRuntime())


def test_rsm01_start_c1_and_resume_hash_the_exact_export_bytes(process_fixture, monkeypatch, capsys):
    import oc_common

    runtime = FakeRuntime()
    handle = "[ap:SPROMP]"
    note = ("\n\n" + runtime.prompt.replace("the API", "the café API") + "\n \t").replace("\n", "\r\n")
    digest = hashlib.sha256(note.encode("utf-8")).hexdigest()
    runtime.notes[handle] = note
    first = R.parse_leg_header(runtime.notes["[ap:FIRSTL]"])["series_leg"]
    first["standing_prompt"]["sha256"] = digest
    runtime.notes["[ap:FIRSTL]"] = R.leg_note(first, [])
    advisory = ""

    class FormattedRead(oc_common.WorkflowyHTTP):
        def __init__(self):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            assert (family, verb, params["max_lines"]) == ("node", "read", 0)
            key = params["node_handle"]
            name = runtime.names.get(key, "Fixture node")
            return f"{advisory}[name: not editable] {name}\n\n{runtime.notes[key]}"

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", FormattedRead)
    runtime.read = R.Runtime().read
    state = R.validate_start(start_args(), runtime)
    assert state["standing_prompt"]["sha256"] == digest
    advisory = "⚠️ Workflowy advisory\n"
    ctx = landing(prompt_digest=digest)
    ctx.prompt = R.known(runtime.read(handle)[1])
    assert R.row_c1(ctx).status == "pass"
    runtime.notes[handle] += " "
    ctx.prompt = R.known(runtime.read(handle)[1])
    assert R.row_c1(ctx).reason == "check_failed: prompt_changed"
    changed = hashlib.sha256((note + " ").encode("utf-8")).hexdigest()
    assert R.resume_admission(state, resume_args(), runtime)["digest"] == changed
    with pytest.raises(R.FormError, match="sha256 differs"):
        R.validate_start(start_args(), runtime)
    captured = capsys.readouterr()
    assert f"Standing prompt sha256: {changed}" in captured.out
    assert f"First header sha256: {digest}" in captured.out
    assert advisory in captured.err


def test_runtime_delegates_start_and_wait_in_process_and_preserves_the_launch_stamp(monkeypatch):
    import oc_seat
    seen = []
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: seen.append(kw) or "ses_test")
    monkeypatch.setattr(oc_seat, "wait_any", lambda sid, **kw: seen.append((sid, kw)) or 5)
    runtime = R.Runtime()
    assert runtime.start_leg("cheap", "[ap:SOCKET]", "[ap:PROG]", "step-down implementer") == "ses_test"
    assert seen[0] == {"agent": "cheap", "socket": "[ap:SOCKET]", "program": "[ap:PROG]",
                       "launcher": "oc_relay", "row": "IMPL.primary"}
    assert runtime.wait_leg("ses_test")[0] == 5 and seen[1][0] == "ses_test"
    # The relay does not assign a sender; the existing seat owner reads its caller.
    source = R.Path(R.__file__).read_text()
    assert "oc_steer" not in source and "_SENDER" not in source
    assert "cmd_cancel" not in source and "signal." not in source


def test_spawn_owner_detaches_closes_pipes_and_keeps_the_callers_environment(process_fixture, monkeypatch):
    seen = {}
    def popen(command, **kw):
        seen.update(command=command, **kw)
        return type("Process", (), {"pid": 12345})()
    monkeypatch.setattr(R.subprocess, "Popen", popen)
    R.spawn_owner(relay())
    assert seen["command"][-3:] == ["relay", "--owner", "[ap:SERIES]"]
    assert seen["start_new_session"] is True and seen["close_fds"] is True
    assert seen["stdin"] == seen["stdout"] == seen["stderr"] == R.subprocess.DEVNULL
    assert "env" not in seen


def test_owner_survives_its_starter_and_wait_reattaches_from_a_second_process(tmp_path, monkeypatch):
    """Actual detached processes, with an offline launcher and runtime fixture."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    engine = engine_root(tmp_path, monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    root = tmp_path / "scripts"
    root.mkdir()
    source_dir = str(Path(R.__file__).parent)
    fixture_code = f'''
import sys, os, time
from pathlib import Path
sys.path[:0] = {sys.path!r}
sys.path.insert(0, {source_dir!r})
import oc_relay as R
from test_oc_relay import FakeRuntime, addendum, fake_prescreen
class DetachedRuntime(FakeRuntime):
    def __init__(self):
        super().__init__(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    def wait_leg(self, sid):
        time.sleep(1)
        return super().wait_leg(sid)
R.Runtime = DetachedRuntime
R.build_prescreen = fake_prescreen
R.__file__ = {str(root / "oc_relay.py")!r}
R.git_facts = lambda *a, **kw: R.known({{"base": "abcdef0", "head": "abcdef1", "tree": "tree",
    "pushed": True, "files": ["scripts/x.py"], "empty": False, "diff_stat": "one file"}})
raise SystemExit(R.main(sys.argv[1:]))
'''
    runner = root / "fixture.py"
    runner.write_text(fixture_code)
    launcher = root / "oc.sh"
    launcher.write_text(f'#!/bin/bash\nshift\nexec "{sys.executable}" "{runner}" "$@"\n')
    env = {**os.environ, "HOME": str(tmp_path / "home")}
    started = subprocess.run(["bash", str(launcher), "relay", "start", "--series", "[ap:SERIES]",
        "--program", "[ap:PROG]", "--agent", "cheap", "--round", "--records", "legacy"],
        env=env, capture_output=True, text=True, timeout=15)
    assert started.returncode == 0, started.stderr
    assert "relay wait" in started.stdout
    from engine.relay.store import RelayStore
    from engine.store import Store
    with Store.reader(Path(engine) / "engine.sqlite3") as reader:
        row = RelayStore.get_series(reader, "[ap:SERIES]")
        assert row["owner_pid"] != os.getpid() and RelayStore.owner_is_alive(row)
    waited = subprocess.run(["bash", str(launcher), "relay", "wait", "--series", "[ap:SERIES]", "--max", "20"],
                            env=env, capture_output=True, text=True, timeout=25)
    assert waited.returncode == 0, waited.stdout + waited.stderr
    assert waited.stdout.startswith("series_done")
    with Store.reader(Path(engine) / "engine.sqlite3") as reader:
        row = RelayStore.get_series(reader, "[ap:SERIES]")
        assert row["report_ap"] and len(RelayStore.list_legs(reader, "[ap:SERIES]")) == 1


def test_cli_usage_exit_and_seven_commands(capsys):
    help_text = R.parser().format_help()
    for command in ("start", "wait", "status", "resume", "cancel", "seats", "prescreen"):
        assert command in help_text
    assert R.main(["start"]) == 1
    capsys.readouterr()


def test_departure_ids_are_first_tokens_and_unknown_ids_are_still_flagged():
    value = addendum(confidence="medium", departures=["UNKNOWN: cites S1 as background, not its own id"])
    result = R.landing_check(landing(value))
    assert result["action"] == "continue" and [f["id"] for f in result["flags"]] == ["C15"]
    value["departures"] = ["S1: changed the binding instruction"]
    assert R.landing_check(landing(value))["reason"] == "check_failed: binding"
    assert R.open_piece("P3: stopped after the edit", [piece("P3")]) == "P3"
    assert R.open_piece("P3-other: not P3", [piece("P3")]) == "P3-other"


def test_resume_amended_prompt_updates_only_the_next_header_and_keeps_the_old_check(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(stale=["S1: author needs to amend this"]),
                                    addendum(landing="done", pieces_done=["P2", "P3"])])
    assert R.start(start_args(), runtime=runtime) == 3
    store = relay()
    before = store.read()
    old_hash = before["legs"][0]["header"]["standing_prompt"]["sha256"]
    assert before["outcome"]["reason"] == "stale_binding"
    runtime.notes["[ap:SPROMP]"] = runtime.prompt.replace("Keep the API", "Keep the revised API")
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    args = R.parser().parse_args(["resume", "--series", "[ap:SERIES]", "--ruling", "[ap:RULING]"])
    assert R.resume(args, runtime=runtime) == 0
    assert R.owner(store, runtime=runtime) == 0
    after = store.read()
    assert after["legs"][0]["header"]["standing_prompt"]["sha256"] == old_hash
    assert after["legs"][0]["checks"] == before["legs"][0]["checks"]
    assert after["legs"][1]["header"]["standing_prompt"]["sha256"] == R.prompt_sha256(runtime.notes["[ap:SPROMP]"])
    assert after["legs"][1]["header"]["ruling"] == "[ap:RULING]"
    assert len(runtime.started) == 2


def test_resume_processes_a_leg_that_landed_after_a_crashed_stop(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    runtime.wait_codes = [4]
    assert R.start(start_args(), runtime=runtime) == 3
    store = relay()
    assert store.read()["outcome"]["reason"] == "crashed"
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime) == 0
    assert R.owner(store, runtime=runtime) == 0
    assert len(runtime.started) == 1
    assert store.read()["legs"][0]["landing"] == "next → done"


def test_wait_exit_two_and_unknown_rearm_and_unknown_expiry(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    runtime.wait_codes = [2, 5, 0]
    assert R.start(start_args(), runtime=runtime) == 0
    assert len(runtime.waited) == 3 and len(runtime.started) == 1
    store = relay()
    store.reset()
    runtime = FakeRuntime()
    runtime.wait_codes = [5, 5]
    args = start_args("--unknown-minutes", "1")
    args.foreground = False
    monkeypatch.setattr(R, "spawn_owner", lambda run: (None, None, None))
    assert R.start(args, runtime=runtime) == 0
    # Keep the one-observation expiry assertion with a valid positive runtime
    # budget and a previously recorded observation clock already past it.
    store.writer.update_leg(store.series, 1, unknown_since=R.time.time() - 120)
    assert R.owner(store, runtime=runtime) == 3
    assert store.read()["outcome"]["reason"] == "crashed" and len(runtime.waited) == 1


def test_owner_cap_still_precedes_a_ready_stepup(process_fixture):
    runtime = FakeRuntime(landings=[addendum(step_up="P2")])
    assert R.start(start_args("--legs", "1", "--step-up-agent", "strong"), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "cap_reached"
    assert state["pending"] == {"P2": "The leg requested a hand-up"}
    assert len(runtime.started) == 1


# Reuse the existing offline real-start fixture without changing its test file.
from test_oc_seat_titles import runtime as title_runtime


def test_real_relay_start_keeps_its_inherited_caller_identity(title_runtime, monkeypatch):
    import oc_seat
    inherited = oc_seat.stamp_sender()
    sent = []
    monkeypatch.setattr(oc_seat, "seat_backend", lambda *a: "opencode")
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, **kw: sent.append(kw["stamp"]))
    title_runtime["name"] = "⏳ Unit · S1 Leg 1"
    title_runtime["note"] = "```yaml\nsession_role: STEP_DOWN_IMPLEMENTER\nseries_leg: {pieces: [P1]}\n```"
    assert R.Runtime().start_leg("quick-ds41-flash", "[ap:SOCKET]", "[ap:PROG]", "step-down implementer") == "ses_test"
    assert sent[0]["sender"] == inherited[0] and sent[0]["sender_kind"] == inherited[1]
    assert sent[0]["kind"] == "launch" and sent[0]["socket"] == "[ap:SOCKET]"
    print("Inherited test launch sender: " + json.dumps({"sender": inherited[0], "sender_kind": inherited[1]}))


# R2: extend the existing runner and table, never a parallel owner.
@pytest.fixture
def relay_git(tmp_path, monkeypatch):
    import subprocess
    engine = engine_root(tmp_path.parent / f"{tmp_path.name}-engine", monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True).stdout.strip()
    git("init")
    git("config", "user.name", "Relay test")
    git("config", "user.email", "relay@example.invalid")
    def commit(path, text):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        git("add", ".")
        git("commit", "-m", "Fixture checkpoint")
        return git("rev-parse", "HEAD")
    return tmp_path, git, commit


def guarded_worktree(relay_git, monkeypatch, runtime):
    root, git, commit = relay_git
    paths = ["tests/a.txt", "tests/b.txt"]
    for path in paths:
        commit(path, "green\n")
    engine = engine_root(root.parent / f"{root.name}-engine", monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    monkeypatch.setattr(R, "build_prescreen", fake_prescreen)
    runtime.plan["series"].update(acceptance_files=paths, allowed_paths=["tests/*.txt"], push="none")
    for p, path in zip(runtime.plan["pieces"], paths):
        p["done_when"][0]["run"] = f"grep -qx green {path}"
    runtime.refresh_prompt(arming=True)
    native = R.Runtime()
    runtime.run_claim = native.run_claim
    # Keep the same real command boundary when checking this test against the pin.
    if hasattr(native, "claim_batch"):
        runtime.claim_batch = native.claim_batch
    store = relay()
    return root, git, commit, store


def stop_guarded_series(relay_git, monkeypatch, *, planned):
    value = addendum() if planned else addendum(flag="question", flag_detail="Needs a ruling")
    runtime = FakeRuntime([piece(check="after" if planned else None), piece("P2", after=["P1"])],
                          [value, addendum(pieces_done=["P2"])])
    root, git, commit, store = guarded_worktree(relay_git, monkeypatch, runtime)
    runtime.on_wait = lambda: commit("scripts/x.py", "value = 1\n")
    assert R.start(start_args("--worktree", str(root)), runtime=runtime) == 3
    assert store.read()["outcome"]["reason"] == ("check_due" if planned else "blocked")
    return root, git, commit, store, runtime


@pytest.fixture
def guarded_hold(relay_git, monkeypatch):
    return stop_guarded_series(relay_git, monkeypatch, planned=True)


@pytest.fixture
def guarded_blocked(relay_git, monkeypatch):
    return stop_guarded_series(relay_git, monkeypatch, planned=False)


def test_c4_resume_refuses_forgotten_acceptance_flag_after_a_landing(guarded_blocked):
    _, _, commit, store, runtime = guarded_blocked
    commit("tests/a.txt", "green\ncorrected\n")
    assert_resume_refused(store, runtime, r"Acceptance bytes changed.*tests/a\.txt", "--ruling", "[ap:DECISION]")


def test_c4_resume_adopts_only_named_baselines_and_guards_added_paths(guarded_hold):
    root, git, commit, store, runtime = guarded_hold
    ruled = ("--ruling", "[ap:DECISION]")
    before = store.read()
    old_digest = before["acceptance_baselines"]["value"]["tests/a.txt"]["sha256"]
    commit("tests/a.txt", "green\ncorrected\n")
    head = commit("tests/c.txt", "new acceptance\n")
    assert_resume_refused(store, runtime, r"Acceptance bytes changed.*tests/a\.txt", *ruled)
    assert_resume_refused(store, runtime, r"--ruling.*check_due", "--acceptance-changed", "tests/a.txt")
    runtime.plan["series"]["acceptance_files"] = ["tests/a.txt", "tests/c.txt"]
    runtime.refresh_prompt()
    assert_resume_refused(store, runtime, r"Acceptance list changed.*tests/b\.txt.*tests/c\.txt", *ruled)
    named = ("--acceptance-changed", "tests/a.txt", "--acceptance-changed", "tests/c.txt")
    assert_resume_refused(store, runtime, r"Acceptance list changed.*tests/b\.txt", *ruled, *named)
    assert R.resume(resume_args(*ruled, *named, "--acceptance-changed", "tests/b.txt"), runtime=runtime) == 0
    state = store.read()
    assert state["legs"][0]["phase"] == "processed" and state["legs"][0]["resumed_after"] == "check_due"
    assert state["legs"][0]["evaluations"] == before["legs"][0]["evaluations"]
    baseline = state["acceptance_baselines"]
    assert {p: value["commit"] for p, value in baseline["value"].items()} == {"tests/a.txt": head, "tests/c.txt": head}
    record = state["acceptance_recordings"][-1]
    assert record["ruling"] == "[ap:DECISION]"
    changes = {row["path"]: (row["old_sha256"], row["new_sha256"]) for row in record["paths"]}
    assert changes["tests/a.txt"] == (old_digest, baseline["value"]["tests/a.txt"]["sha256"])
    assert changes["tests/b.txt"][1] is None and changes["tests/c.txt"][0] is None
    ctx = landing()
    ctx.acceptance = R.Evidence(**baseline)
    ctx.git = R.git_facts(root, head, acceptance_files=list(baseline["value"]))
    assert R.row_c4(ctx).status == "pass"
    commit("tests/c.txt", "the leg changed it\n")
    ctx.git = R.git_facts(root, head, acceptance_files=list(baseline["value"]))
    assert R.row_c4(ctx).detail == "Acceptance bytes changed: tests/c.txt"
    assert R.row_c4(ctx).status == "back"


def test_c4_resume_flag_does_not_adopt_a_different_unnamed_change(guarded_hold):
    _, _, commit, store, runtime = guarded_hold
    commit("tests/a.txt", "green\napproved\n")
    commit("tests/b.txt", "unnamed change\n")
    assert_resume_refused(store, runtime, r"Acceptance bytes changed.*tests/b\.txt",
                          "--ruling", "[ap:DECISION]", "--acceptance-changed", "tests/a.txt")


@pytest.mark.parametrize("case,expected", [
    ("missing", r"Acceptance file not committed at the head: tests/c\.txt"),
    ("untracked", r"Acceptance file has uncommitted changes: tests/c\.txt"),
    ("modified", r"Acceptance file has uncommitted changes: tests/a\.txt"),
    ("unreadable", "Acceptance files need a readable git worktree at the head"),
])
def test_c4_resume_reuses_c1_refusals_at_the_current_head(guarded_hold, case, expected):
    root, git, commit, store, runtime = guarded_hold
    path = "tests/c.txt" if case in ("missing", "untracked") else "tests/a.txt"
    if path == "tests/c.txt":
        runtime.plan["series"]["acceptance_files"].append(path)
        runtime.refresh_prompt()
    if case in ("untracked", "modified"):
        (root / path).write_text("not committed\n")
    if case == "unreadable":
        store.set_worktree(root / "no-worktree")
    assert_resume_refused(store, runtime, expected, "--ruling", "[ap:DECISION]", "--acceptance-changed", path)


def test_c4_resume_kind_two_compares_with_baseline_not_the_rejected_landing_head(relay_git, monkeypatch):
    runtime = BackRuntime(corrected=False)
    runtime.landings = [addendum()]
    root, _, commit, store = guarded_worktree(relay_git, monkeypatch, runtime)
    runtime.on_wait = lambda: commit("tests/a.txt", "corrupted by the leg\n")
    assert R.start(start_args("--worktree", str(root)), runtime=runtime) == 3
    assert store.read()["outcome"]["reason"] == "check_failed: acceptance"
    assert store.read()["legs"][0]["git"]["head"] == R.git_facts(root, None).value["head"]
    assert_resume_refused(store, runtime, r"Acceptance bytes changed.*tests/a\.txt", "--ruling", "[ap:DECISION]")


@pytest.mark.parametrize("field,use_flag", [("run", False), ("expect", False), ("run", True), ("id", False)])
def test_c4_admission_five_triggers_only_for_changed_run_expect_or_acceptance_flag(
        guarded_blocked, monkeypatch, field, use_flag):
    _, _, _, store, runtime = guarded_blocked
    item = runtime.plan["pieces"][0]["done_when"][0]
    item[field] = {"run": "false", "expect": {"exit": 7}, "id": "P1.renamed"}[field]
    runtime.refresh_prompt()
    calls, native = [], R.run_command

    def run(command, worktree):
        calls.append(command)
        return native(command, worktree)

    monkeypatch.setattr(R, "run_command", run)
    flags = ("--ruling", "[ap:DECISION]") + (("--acceptance-changed", "tests/a.txt") if use_flag else ())
    if field == "id":
        assert R.resume(resume_args(*flags), runtime=runtime) == 0
        assert not calls
    else:
        assert_resume_refused(store, runtime, r"P1 · P1\.1 · red", *flags)
        assert calls == [item["run"]]


@pytest.mark.parametrize("failure", ["red", "cannot run"])
def test_c4_corrected_acceptance_must_pass_for_each_done_piece_unless_it_is_reopened(guarded_hold, failure):
    root, git, commit, store, runtime = guarded_hold
    if failure == "red":
        commit("tests/a.txt", "red\n")
    else:
        (root / "unrelated-output").write_text("The worktree is not clean\n")
    flags = ("--ruling", "[ap:DECISION]", "--acceptance-changed", "tests/a.txt")
    explanation = r".*unrelated-output" if failure == "cannot run" else ""
    assert_resume_refused(store, runtime, rf"P1 · P1\.1 · {failure}{explanation}", *flags)
    assert R.resume(resume_args(*flags, "--reopen", "P1", "--check", "[ap:DECISION]"), runtime=runtime) == 0
    assert store.read()["done"] == [] and list(store.read()["reopened"]) == ["P1"]


def test_c4_retry_after_an_adopted_correction_and_refused_start_does_not_need_readoption(guarded_hold):
    _, _, commit, store, runtime = guarded_hold
    commit("tests/a.txt", "green\ncorrected\n")
    assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--acceptance-changed", "tests/a.txt"), runtime=runtime) == 0
    runtime.refusal = SystemExit(6)
    assert R.owner(store, runtime=runtime) == 3
    assert store.read()["outcome"]["reason"] == "start_refused"
    assert R.resume(resume_args(), runtime=runtime) == 0
    assert len(store.read()["acceptance_recordings"]) == 2


def test_c4_smoke_sequence_checks_repairs_even_empty_and_finishes_at_the_cap(guarded_hold):
    _, _, commit, store, runtime = guarded_hold
    runtime.landings = [addendum(), addendum(), addendum(new_facts=["No defect reproduced."]),
                        addendum(pieces_done=["P2"])]

    def finish_work():
        if len(runtime.started) in (2, 4):
            commit("scripts/x.py", f"value = {len(runtime.started)}\n")

    runtime.on_wait = finish_work
    for decision, check in (("[ap:REPAIR]", "[ap:CHECK1]"), ("[ap:OVERRULE]", "[ap:CHECK2]")):
        assert R.resume(resume_args("--ruling", decision, "--reopen", "P1", "--check", check), runtime=runtime) == 0
        assert R.owner(store, runtime=runtime) == 3
        state = store.read()
        assert state["outcome"]["detail"] == "C14a · check_due · P1 · planned"
        assert state["done"] == ["P1"] and "P1" in state["reopened"]
    assert store.read()["legs"][2]["git"]["empty"] is True
    head = commit("tests/b.txt", "green\nnow with a corrected test\n")
    assert R.resume(resume_args("--ruling", "[ap:FINAL]", "--acceptance-changed", "tests/b.txt"), runtime=runtime) == 0
    assert R.owner(store, runtime=runtime) == 0
    final = store.read()
    assert [leg["header"]["pieces"] for leg in final["legs"]] == [["P1"], ["P1"], ["P1"], ["P2"]]
    assert final["reopened"] == {} and final["done"] == ["P1", "P2"]
    assert final["acceptance_baselines"]["value"]["tests/b.txt"]["commit"] == head
    assert final["outcome"]["reason"] == "series_done" and len(runtime.started) == 4
    report = R.yaml_form(runtime.notes[final["report"]], "series_report")[0]["series_report"]
    assert [stop["leg"] for stop in report["check_due"]] == [1, 2, 3]
    assert [order["check"] for order in report["reopen_orders"]] == ["[ap:CHECK1]", "[ap:CHECK2]"]
    assert [p["id"] for p in report["pieces"] if p["done"]] == ["P1", "P2"]
    assert report["acceptance_recordings"][-1] == {"series": final["series"], **final["acceptance_recordings"][-1]}


def test_r2_acceptance_compares_a_recorded_baseline_not_the_current_heads_own_commit(relay_git):
    root, git, commit = relay_git
    base = commit("scripts/test_acceptance.py", "def test_a():\n    assert work() == 1\n")
    initial = R.git_facts(root, None, acceptance_files=["scripts/test_acceptance.py", "missing.py"])
    baseline = R.acceptance_baselines(plan(), initial)
    assert baseline["value"]["scripts/test_acceptance.py"]["commit"] == base
    assert "missing.py" not in baseline["value"]
    head = commit("scripts/test_acceptance.py", "def test_a():\n    assert work() == 2\n")
    current = R.git_facts(root, base, acceptance_files=["scripts/test_acceptance.py"], test_paths=["scripts/test_*.py"])
    ctx = landing()
    ctx.acceptance, ctx.git = R.Evidence(**baseline), current
    assert current.value["head"] == head and current.value["integrity"][0]["findings"] == []
    check = R.row_c4(ctx)
    assert check.id == "C4" and "Acceptance bytes changed" in check.detail
    assert check.status in ("back", "stop")  # BACK becomes live at checkpoint C.
    assert baseline["value"]["scripts/test_acceptance.py"]["commit"] != current.value["head"]


@pytest.mark.parametrize("changed,expected", [
    (None, "Test file deleted"),
    (b"def helper():\n    assert True\n", "Test functions removed"),
    (b"import pytest\n@pytest.mark.skip\ndef test_a():\n    assert True\n", "Skip or xfail added"),
    (b"import pytest\ndef test_a():\n    pytest.xfail('pending')\n    assert True\n", "Skip or xfail added"),
    (b"def test_a():\n    return\n    assert True\n", "Early return added"),
    (b"def test_a():\n    pass\n", "Fewer assertions"),
])
def test_r2_c10_python_integrity_triggers(changed, expected):
    result = R.test_integrity_delta("test_a.py", b"def test_a():\n    assert True\n", changed)
    assert result["status"] == "available" and any(expected in text for text in result["findings"])
    ctx = landing()
    ctx.git.value["integrity"] = [result]
    assert R.row_c10(ctx).status == "flag"


def test_r2_c10_ast_parse_failure_is_unknown_and_other_language_counts_are_explicit():
    result = R.test_integrity_delta("test_a.py", b"def test_a():\n    assert True\n", b"def test_a(\n")
    assert result["status"] == "unknown"
    ctx = landing()
    ctx.git.value["integrity"] = [result]
    assert R.row_c10(ctx).status == "unknown"
    js = R.test_integrity_delta("test_a.js", b"test('a', () => { expect(x).toBe(1); });",
                                b"test.skip('a', () => { expect(x).toBe(1); });")
    assert any("Skip" in text for text in js["findings"])
    assert js["after"]["method"].startswith("Lexical")


def test_r2_git_facts_reads_clean_state_and_acceptance_bytes(relay_git):
    root, git, commit = relay_git
    base = commit("test_a.py", "def test_a():\n    assert True\n")
    first = R.git_facts(root, base, acceptance_files=["test_a.py"])
    assert first.value["clean"] is True and len(first.value["acceptance"]["test_a.py"]) == 64
    (root / "test_a.py").write_text("dirty\n")
    dirty = R.git_facts(root, base, acceptance_files=["test_a.py"])
    assert dirty.value["clean"] is False
    assert dirty.value["acceptance"] == first.value["acceptance"]  # committed bytes only


def test_c1_no_p0_acceptance_baseline_is_the_committed_blob_and_c4_guards_it(relay_git):
    root, git, commit = relay_git
    name = "test_acceptance.py"
    content = "def test_a():\n    assert True\n"
    commit(".gitattributes", "*.py text eol=crlf\n")
    base = commit(name, content)
    (root / name).unlink()
    git("checkout", "--", name)
    assert b"\r\n" in (root / name).read_bytes()
    runtime = FakeRuntime()
    runtime.plan["series"]["acceptance_files"] = [name]
    runtime.refresh_prompt(arming=True)
    state = R.validate_start(start_args("--worktree", str(root)), runtime)
    assert state["acceptance_baselines"]["value"] == {
        name: {"sha256": hashlib.sha256(content.encode()).hexdigest(), "commit": base}}

    ctx = landing()
    ctx.acceptance = R.Evidence(**state["acceptance_baselines"])
    ctx.git = R.git_facts(root, base, acceptance_files=[name])
    assert R.row_c4(ctx).status == "pass"
    commit(name, "def test_a():\n    assert False\n")
    ctx.git = R.git_facts(root, base, acceptance_files=[name])
    check = R.row_c4(ctx)
    assert (check.status, check.reason) == ("back", "check_failed: acceptance")
    assert name in check.detail


def test_r2_p0_acceptance_baseline_is_recorded_on_its_landing(process_fixture, monkeypatch):
    runtime = FakeRuntime(pieces=[piece("P0")], landings=[addendum(landing="done", pieces_done=["P0"])])
    monkeypatch.setattr(R, "git_facts", lambda *a, **kw: R.known({
        "base": "base", "head": "frontier", "tree": "tree", "pushed": True, "files": ["scripts/x.py"],
        "empty": False, "diff_stat": "one file", "acceptance": {"test_acceptance.py": "digest"}}))
    assert R.start(start_args("--implementer-agent", "frontier"), runtime=runtime) == 0
    baseline = relay_read()["acceptance_baselines"]
    assert baseline["value"]["test_acceptance.py"] == {"sha256": "digest", "commit": "frontier"}


class BackRuntime(FakeRuntime):
    def __init__(self, *, corrected=True, guard=False):
        super().__init__(landings=[addendum(landing="done", pieces_done=["P1"])])
        self.corrected, self.guard = corrected, guard
        self.back_sends, self.back_waits, self.appends = [], [], []
        self.crash_after_scope = False

    def append(self, handle, text):
        self.appends.append((handle, text))
        self.notes[handle] += "\n\n" + text

    def resume_leg(self, leg, message, on_scope, on_observation, stall_minutes):
        self.back_sends.append(message)
        if self.guard:
            return {"code": 3, "text": "At the context target", "guard_refused": True}
        on_scope({"backend": "opencode", "after": 7})
        if self.crash_after_scope:
            raise OwnerDied()
        return {"code": 2, "text": "Still running in the BACK scope", "guard_refused": False}

    def wait_back(self, sid, scope):
        self.back_waits.append((sid, scope))
        socket = self.started[0]["socket"]
        old = R.parse_addendum(self.notes[socket])[1]
        value = (addendum(landing="done", pieces_done=["P1", "P2", "P3"]) if self.corrected
                 else self.landings[0])
        self.submit(sid, value)
        self.notes[socket] = self.notes[socket].replace(old, fenced({"addendum": value}), 1)
        return 0, "The BACK's turn landed"


class OwnerDied(BaseException):
    pass


def test_r2_back_once_uses_scoped_wait_and_rewrites_the_same_result(process_fixture):
    runtime = BackRuntime()
    assert R.start(start_args(), runtime=runtime) == 0
    state = relay_read()
    assert len(runtime.started) == len(runtime.back_sends) == len(runtime.back_waits) == 1
    assert runtime.back_waits[0][1] == {"backend": "opencode", "after": 7}
    assert runtime.back_sends[0].startswith("BACK from the relay\nL2:")
    assert runtime.back_sends[0].endswith("fix this, rewrite your addendum in place, land again")
    assert "## Relay · BACK L2" in runtime.notes["[ap:FIRSTL]"]
    assert state["legs"][0]["back_counts"] == {"L2": 1}
    assert state["legs"][0]["leg"] == 1 and state["done"] == ["P1", "P2", "P3"]


def test_rsm03_back_ignores_facts_telemetry_but_keeps_worker_receipts(process_fixture):
    runtime = BackRuntime()
    runtime.landings = [addendum(landing="done", pieces_done=["P1", "P2", "P3"])]
    native_ledger = runtime.ledger

    def ledger(*args, **kwargs):
        evidence = native_ledger(*args, **kwargs)
        evidence.value["refresh"] = {"unchanged_sources": {"receipt:chatgpt-personal-2.json": 1}}
        if not runtime.back_waits:
            evidence.value["tools"] = []
        return evidence

    runtime.ledger = ledger
    assert R.start(start_args(), runtime=runtime) == 0
    first, second = relay_read()["legs"][0]["evaluations"]
    assert next(row for row in first["checks"] if row["id"] == "C7")["status"] == "back"
    assert next(row for row in second["checks"] if row["id"] == "C7")["status"] == "pass"
    assert second["facts"]["receipts"]["status"] == "n/a"
    note = runtime.notes["[ap:FIRSTL]"]
    assert note.count("receipt:chatgpt-personal-2.json") == 2
    receipt = process_fixture / "worker-receipt.json"
    receipt.write_text(json.dumps({"tree_hash": "tree"}), encoding="utf-8")
    evidence = R.receipt_evidence(R.known(note + f"\nReceipt file → `{receipt}`\n"), "bash scripts/run_tests.sh")
    assert (evidence.status, evidence.value) == ("available", ["tree"])


@pytest.mark.parametrize("guard", [False, True])
def test_r2_back_second_failure_or_resume_guard_stops_with_the_check_reason(process_fixture, guard):
    runtime = BackRuntime(corrected=False, guard=guard)
    assert R.start(start_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "check_failed: addendum" and len(runtime.back_sends) == 1
    assert ("context target" if guard else "failed again") in state["outcome"]["detail"]


@pytest.mark.parametrize("guard", [False, True])
def test_c4_credit_skips_a_back_and_a_kind_two_stop_but_keeps_cause_lines(process_fixture, monkeypatch, guard):
    runtime = BackRuntime(corrected=False, guard=guard)
    runtime.landings = [addendum(landing="continues", piece_open="P2: halfway", step_up="P3")]
    runtime.notes["[ap:SPROMP]"] += "\nAn unruled prompt change"
    # Arming must see the locked copy; the change happens while the leg runs.
    changed = runtime.notes["[ap:SPROMP]"]
    runtime.notes["[ap:SPROMP]"] = runtime.prompt
    head = "base"

    def landed():
        nonlocal head
        head = "uncredited"
        runtime.notes["[ap:SPROMP]"] = changed

    runtime.on_wait = landed
    monkeypatch.setattr(R, "git_facts", lambda worktree, previous, **kw: R.known({
        "base": previous, "head": head, "tree": head, "pushed": True, "files": ["scripts/x.py"], "empty": False}))
    runtime.run_claim = lambda item, *_: R.known({"run": item["run"], "exit": 1, "stdout": "", "stderr": ""})
    store = relay()
    resume_leg = runtime.resume_leg

    def before_back(*args):
        state = store.read()
        assert state["done"] == [] and state["credited_head"] == "base"
        assert state["spills"] == state["pending"] == {}
        return resume_leg(*args)

    runtime.resume_leg = before_back
    assert R.start(start_args("--step-up-agent", "strong"), runtime=runtime) == 3
    state = store.read()
    assert state["done"] == [] and state["head"] == "uncredited" and state["credited_head"] == "base"
    assert state["pending"] == state["spills"] == {} and state["addenda"][0]["leg"] == 1
    assert not state["legs"][0]["credited"]
    assert state["outcome"]["landing_stop"] == "back" and state["outcome"]["reason"] == "check_failed: claim"
    details = state["outcome"]["detail"].splitlines()
    assert details[0] == "C1 · check_failed: prompt_changed · The standing prompt's UTF-8 sha256 changed"
    assert details[1].startswith("C8 · check_failed: claim · ")
    assert ("context target" if guard else "failed again") in details[1]


def test_c4_credit_skips_destructive_and_names_the_earlier_held_cause(process_fixture):
    runtime = FakeRuntime(landings=[addendum()])
    native_ledger = runtime.ledger
    runtime.on_wait = lambda: runtime.notes.update({"[ap:SPROMP]": runtime.prompt + "\nUnruled change"})

    def ledger(*args, **kwargs):
        facts = native_ledger(*args, **kwargs)
        facts.value["tools"].append(tool("edit", ident="outside-edit", edited_paths=["/outside/example.py"]))
        return facts

    runtime.ledger = ledger
    assert R.start(start_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["done"] == [] and state["pending"] == state["spills"] == {}
    assert state["legs"][0]["checks"][-1]["id"] == "C2" and not state["legs"][0]["credited"]
    assert state["outcome"]["reason"] == "check_failed: destructive"
    assert state["outcome"]["detail"].splitlines()[0].startswith("C1 · check_failed: prompt_changed · ")
    assert state["outcome"]["detail"].splitlines()[1].startswith("C2 · check_failed: destructive · ")


def test_c4_credit_keeps_a_piece_and_its_spill_at_a_held_stop(process_fixture):
    pieces = [piece(risk="high", route="decide"), piece("P2", after=["P1"]), piece("P3")]
    value = addendum(landing="continues", piece_open="P2: halfway", confidence="low")
    runtime = FakeRuntime(pieces=pieces, landings=[value])
    assert R.start(start_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "check_due"
    assert state["done"] == ["P1"] and state["spills"] == {"P2": 1}
    assert state["legs"][0]["credited"] and state["legs"][0]["checks"][-1]["id"] == "C17"


def test_c4_complete_done_set_is_done_at_the_cap_even_with_landing_next(process_fixture):
    runtime = FakeRuntime(pieces=[piece()], landings=[addendum(landing="next")])
    assert R.start(start_args("--legs", "1"), runtime=runtime) == 0
    state = relay_read()
    assert state["done"] == ["P1"] and state["outcome"]["reason"] == "series_done"
    assert len(state["legs"]) == len(runtime.started) == 1


@pytest.mark.parametrize("cancel", [False, True])
def test_c4_unreadable_landing_retries_without_a_cached_result_and_honours_cancel(process_fixture, monkeypatch, cancel):
    runtime = FakeRuntime(pieces=[piece()], landings=[addendum()])
    store = relay()
    native_read = runtime.read
    reads = 0

    def read(handle):
        nonlocal reads
        if handle == "[ap:FIRSTL]" and runtime.names[handle] == TITLE:
            reads += 1
            if reads == 1:
                if cancel:
                    store.set_cancel(True)
                raise OSError("Fixture socket read failed")
            if reads == 2:
                assert not store.read()["legs"][0].get("evaluation_pending")
        return native_read(handle)

    runtime.read = read
    monkeypatch.setattr(R.time, "sleep", lambda _: None)
    assert R.start(start_args(), runtime=runtime) == (3 if cancel else 0)
    state = store.read()
    if cancel:
        assert state["outcome"]["reason"] == "cancelled" and state["done"] == []
        assert not state["legs"][0].get("evaluation_pending") and reads == 1
    else:
        assert len(state["legs"][0]["evaluations"]) == 1 and state["done"] == ["P1"]
        assert reads >= 2


def test_c4_status_reports_the_active_command_and_last_reached_row(process_fixture):
    runtime = FakeRuntime(pieces=[piece()], landings=[addendum()])
    observed = []
    native_claim = runtime.run_claim

    def read_while_running(item, git, worktree):
        output = R.io.StringIO()
        with contextlib.redirect_stdout(output):
            assert R.status(R.parser().parse_args(["status", "--series", "[ap:SERIES]", "--json"])) == 0
        observed.append(json.loads(output.getvalue()))
        return native_claim(item, git, worktree)

    runtime.run_claim = read_while_running
    assert R.start(start_args(), runtime=runtime) == 0
    assert len(observed) == 1 and observed[0]["last_check"]["id"] == "C7"
    assert observed[0]["running_command"] == runtime.plan["pieces"][0]["done_when"][0]["run"]
    assert not relay_read()["legs"][0].get("evaluation_pending")


def test_c4_resume_owner_guard_precedes_every_prompt_and_cast_read(resume_store):
    runtime = FakeRuntime()
    state = R.validate_start(start_args(), runtime)
    resume_store.seed(state)
    pid, start, boot = R.RelayStore.current_owner_witness()
    resume_store.writer.claim_owner(resume_store.series, owner_pid=pid, owner_start=start, owner_boot_id=boot)
    runtime.read = lambda *_: pytest.fail("The running-owner refusal must precede the prompt read")
    runtime.validate_agent = lambda *_: pytest.fail("The running-owner refusal must precede the cast read")
    assert_resume_refused(resume_store, runtime, "The series owner is already running",
                          "--audit-deferred", "--agent", "unknown-agent")


def test_c4_resume_admission_order_and_unchanged_refused_state(resume_store):
    runtime = FakeRuntime([piece(), piece("P2", after=["P1"])],
                          [addendum(flag="question", flag_detail="Needs a ruling")])
    assert R.start(start_args(), runtime=runtime) == 3
    ruled = ("--ruling", "[ap:DECISION]")
    original = copy.deepcopy(runtime.plan)
    runtime.plan = plan(piece("P2"))
    runtime.plan["series"]["acceptance_files"] = ["extra.txt"]
    runtime.refresh_prompt()
    assert_resume_refused(resume_store, runtime, r"--ruling.*blocked")
    assert_resume_refused(resume_store, runtime, "dropped done or re-opened pieces: P1", *ruled)

    runtime.plan = copy.deepcopy(original)
    runtime.plan["series"]["acceptance_files"] = ["extra.txt"]
    runtime.plan["pieces"][0]["done_when"][0]["run"] = "revised run"
    runtime.refresh_prompt()
    seen = []
    runtime.run_claim = lambda item, *_: seen.append(item["id"]) or R.known(
        {"run": item["run"], "exit": 1, "stdout": "", "stderr": ""})
    assert_resume_refused(resume_store, runtime, r"Acceptance list changed.*extra\.txt",
                          *ruled, "--reopen", "P2")
    assert not seen
    runtime.plan["series"]["acceptance_files"].clear()
    runtime.refresh_prompt()
    assert_resume_refused(resume_store, runtime, r"P1 · P1\.1 · red", *ruled, "--reopen", "P2")
    assert seen == ["P1.1"]
    runtime.plan = original
    runtime.refresh_prompt()
    assert_resume_refused(resume_store, runtime, r"--reopen P1 needs --check", *ruled, "--reopen", "P1")
    assert_resume_refused(resume_store, runtime, r"--reopen P2.*not in the done set",
                          *ruled, "--reopen", "P2", "--check", "[ap:CHECK]")
    assert_resume_refused(resume_store, runtime, r"--step-up P1 needs an undone piece",
                          *ruled, "--step-up", "P1", "--step-up-reason", "Repair")
    assert_resume_refused(resume_store, runtime, r"--step-up P2 needs --step-up-reason",
                          *ruled, "--step-up", "P2")
    assert_resume_refused(resume_store, runtime, r"--step-up-reason must follow",
                          *ruled, "--step-up-reason", "No order")
    assert_resume_refused(resume_store, runtime, r"--check must follow", *ruled, "--check", "[ap:CHECK]")


@pytest.mark.parametrize("order", ["reopen", "step-up"])
def test_c4_orders_after_a_no_landing_stop_keep_their_authority(resume_store, order):
    runtime = FakeRuntime([piece(), piece("P2", after=["P1"])], [addendum(), addendum(pieces_done=["P2"])])
    runtime.on_wait = lambda: R.cancel(R.parser().parse_args(["cancel", "--series", "[ap:SERIES]"]))
    assert R.start(start_args("--step-up-agent", "strong"), runtime=runtime) == 3
    assert resume_store.read()["outcome"]["reason"] == "cancelled"
    runtime.on_wait = None
    if order == "reopen":
        assert_resume_refused(resume_store, runtime, r"--acceptance-changed needs --ruling: tests/a\.txt",
                              "--acceptance-changed", "tests/a.txt")
        flags = ("--reopen", "P1", "--check", "[ap:CHECK]")
        assert_resume_refused(resume_store, runtime, r"--reopen needs --ruling", *flags)
        assert R.resume(resume_args(*flags, "--ruling", "[ap:DECISION]"), runtime=runtime) == 0
        assert resume_store.read()["reopened"]["P1"]["ruling"] == "[ap:DECISION]"
        assert resume_store.read()["done"] == []
    else:
        assert R.resume(resume_args("--step-up", "P2", "--step-up-reason", "Use the stronger seat"), runtime=runtime) == 0
        assert R.owner(resume_store, runtime=runtime) == 0
        next_leg = resume_store.read()["legs"][1]
        assert next_leg["header"]["pieces"] == ["P2"] and next_leg["agent"] == "strong"
        assert next_leg["header"]["step_up"]["reason"] == "Use the stronger seat"


def test_c4_two_reopen_orders_keep_distinct_checks_and_seats(resume_store):
    pieces = [piece(), piece("P2"), piece("P3", after=["P1", "P2"])]
    runtime = FakeRuntime(pieces, [addendum(pieces_done=["P1", "P2"], flag="question", flag_detail="Check both"),
                                   addendum(pieces_done=["P2"]), addendum()])
    assert R.start(start_args("--step-up-agent", "strong"), runtime=runtime) == 3
    assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--reopen", "P1", "--check", "[ap:CHECKA]",
        "--reopen", "P2", "--check", "[ap:CHECKB]", "--step-up-reason", "Harder seam"), runtime=runtime) == 0
    state = resume_store.read()
    assert state["done"] == [] and {pid: row["check"] for pid, row in state["reopened"].items()} == {
        "P1": "[ap:CHECKA]", "P2": "[ap:CHECKB]"}
    assert R.owner(resume_store, runtime=runtime) == 3
    state = resume_store.read()
    assert state["outcome"]["detail"] == "C14a · check_due · P2 · planned"
    assert state["legs"][1]["header"]["step_up"] == {"piece": "P2", "reason": "Harder seam"}
    assert "Re-opened: P2 by [ap:DECISION] after [ap:CHECKB]." in runtime.notes[state["legs"][1]["socket"]]
    assert R.resume(resume_args("--ruling", "[ap:ACCEPT]"), runtime=runtime) == 0
    assert R.owner(resume_store, runtime=runtime) == 3
    state = resume_store.read()
    assert "P2" not in state["reopened"] and state["outcome"]["detail"] == "C14a · check_due · P1 · planned"
    assert state["legs"][2]["header"]["pieces"] == ["P1"] and state["legs"][2]["agent"] == "cheap-one"
    report = R.yaml_form(runtime.notes[state["report"]], "series_report")[0]["series_report"]
    assert report["ordered_hand_ups"] == [
        {"series": "[ap:SERIES]", "piece": "P2", "reason": "Harder seam", "ruling": "[ap:DECISION]"}]


def test_c4_reopening_a_frontier_piece_after_done_does_not_close_on_the_old_word(resume_store):
    runtime = FakeRuntime([piece(risk="high", route="frontier")],
                          [addendum(landing="done", flag="question", flag_detail="Check the seam"), addendum()])
    assert R.start(start_args("--implementer-agent", "frontier"), runtime=runtime) == 3
    assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--reopen", "P1", "--check", "[ap:CHECK]"),
                    runtime=runtime) == 0
    assert R.owner(resume_store, runtime=runtime) == 0
    state = resume_store.read()
    assert [s["agent"] for s in runtime.started] == ["frontier", "frontier"]
    assert state["done"] == ["P1"] and state["reopened"] == {}


def test_c4_recut_runs_an_independent_piece_before_a_separate_repair_with_its_note(resume_store):
    pieces = [piece(), piece("P2"), piece("P3", after=["P1"])]
    runtime = FakeRuntime(pieces, [addendum(flag="question", flag_detail="Review P1"),
                                   addendum(pieces_done=["P2"]), addendum()])
    assert R.start(start_args(), runtime=runtime) == 3
    runtime.plan["pieces"][:2] = [pieces[1], pieces[0]]
    runtime.refresh_prompt()
    assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--reopen", "P1", "--check", "[ap:CHECK]"),
                    runtime=runtime) == 0
    assert R.owner(resume_store, runtime=runtime) == 3
    state = resume_store.read()
    assert [leg["header"]["pieces"] for leg in state["legs"][1:]] == [["P2"], ["P1"]]
    note = runtime.notes[state["legs"][2]["socket"]]
    assert R.parse_leg_header(note)["series_leg"] == state["legs"][2]["header"]
    assert "series_leg:" in R.yaml_fences(note)[0].body
    assert note.index("worker clause LEG IN A SERIES") < note.index("Re-opened:") < note.index("### Leg 1 addendum")
    expected = ("Re-opened: P1 by [ap:DECISION] after [ap:CHECK]. The addenda below record it as done; it is not. "
                "Read that record's ## Check (or ruling) first; repair what it found, nothing else, then land next, "
                "with no change if you find nothing to repair, saying why in new_facts; the relay holds the series "
                "for a second check.")
    assert expected in note.splitlines() and state["addenda"][0]["text"] in note


def test_c4_recut_preserves_reopened_ids_and_reprepares_an_unstarted_run(resume_store):
    runtime = FakeRuntime([piece(), piece("P2", after=["P1"])], [addendum()])
    native = runtime.start_leg

    def refuse_second(agent, socket, program, role):
        if runtime.started:
            raise SystemExit("The next seat refused")
        return native(agent, socket, program, role)

    runtime.start_leg = refuse_second
    assert R.start(start_args(), runtime=runtime) == 3
    assert resume_store.read()["outcome"]["reason"] == "start_refused"
    assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--reopen", "P1", "--check", "[ap:CHECK]"),
                    runtime=runtime) == 0
    state = resume_store.read()
    assert len(state["legs"]) == 1 and state["unstarted_legs"][0]["header"]["pieces"] == ["P2"]
    runtime.plan = plan(piece("P2"))
    runtime.refresh_prompt()
    assert_resume_refused(resume_store, runtime, "dropped done or re-opened pieces: P1")


@pytest.mark.parametrize("flag,value", [
    ("--reopen", "P1"), ("--step-up", "P2"), ("--acceptance-changed", "tests/a.txt"),
])
def test_c4_close_refuses_orders_before_reading_anything(resume_store, flag, value):
    runtime = FakeRuntime([piece()], [addendum()])
    assert R.start(start_args(), runtime=runtime) == 0
    runtime.read = lambda *_: pytest.fail("The close refusal must precede the prompt read")
    assert_resume_refused(resume_store, runtime, f"The legs are over.*{flag}", flag, value)


@pytest.mark.parametrize("cap,guard", [(1, False), (2, True)])
def test_c4_kind_two_advances_uncredited_at_the_credited_head_or_closes_at_the_cap(resume_store, monkeypatch, cap, guard):
    runtime = BackRuntime(corrected=False, guard=guard)
    runtime.landings = [addendum(step_up="P2"), addendum(pieces_done=["P1", "P2", "P3"])]
    current, evaluations = "base", []
    native = runtime.run_claim

    def mark_landing():
        nonlocal current
        current = "bad-head" if len(runtime.started) == 1 else "good-head"

    def git_facts(worktree, previous, **kw):
        if "test_paths" in kw:
            evaluations.append((previous, current))
        return R.known({"base": previous, "head": current, "tree": current, "pushed": True,
                        "empty": False, "files": ["scripts/x.py"]})

    runtime.on_wait = mark_landing
    runtime.run_claim = lambda item, *args: (R.known({"run": item["run"], "exit": 1, "stdout": "", "stderr": ""})
                                            if len(runtime.started) == 1 else native(item, *args))
    monkeypatch.setattr(R, "git_facts", git_facts)
    assert R.start(start_args("--step-up-agent", "strong", "--legs", str(cap)), runtime=runtime) == 3
    assert R.resume(resume_args("--ruling", "[ap:DECISION]"), runtime=runtime) == 0
    assert R.owner(resume_store, runtime=runtime) == (3 if cap == 1 else 0)
    state = resume_store.read()
    assert state["legs"][0]["resumed_after"] == "check_failed: claim"
    assert len(state["legs"]) == cap
    if cap == 1:
        assert state["done"] == [] and state["outcome"]["reason"] == "cap_reached"
        assert "leg 1's landing was not credited" in state["outcome"]["detail"]
    else:
        leg = state["legs"][1]
        assert leg["header"]["pieces"] == ["P1", "P2", "P3"] and leg["agent"] == "cheap-one"
        assert evaluations[-1] == ("base", "good-head")
        note = runtime.notes[leg["socket"]]
        assert "series_leg:" in R.yaml_fences(note)[0].body
        line = ("Not credited: leg 1's landing was not credited; its addendum's pieces_done do not stand; "
                "start at your header's first piece.")
        assert line in note.splitlines()
        assert note.index("worker clause LEG IN A SERIES") < note.index(line) < note.index("### Leg 1 addendum")
        assert state["legs"][0]["raw_addendum"] in note


def test_c4_ruled_destructive_reenters_the_table_with_new_prompt_and_keeps_its_ruling_through_back(resume_store):
    runtime = BackRuntime(corrected=False)
    runtime.landings = [addendum(pieces_done=["P1", "P2", "P3"])]
    native_ledger = runtime.ledger
    runtime.on_wait = lambda: runtime.notes.update({"[ap:SPROMP]": runtime.prompt + "\nA revised prompt"})

    def ledger(*args, **kwargs):
        facts = native_ledger(*args, **kwargs)
        facts.value["tools"].append(tool("edit", ident="outside-edit", edited_paths=["/outside/example.py"]))
        return facts

    calls = []

    def claim(item, *_):
        calls.append(item["id"])
        return R.known({"run": item["run"], "exit": int(len(calls) == 1), "stdout": "", "stderr": ""})

    runtime.ledger, runtime.run_claim = ledger, claim
    assert R.start(start_args(), runtime=runtime) == 3
    assert_resume_refused(resume_store, runtime, r"--ruling.*check_failed: destructive")
    assert not calls
    assert R.resume(resume_args("--ruling", "[ap:DECISION]"), runtime=runtime) == 0
    assert R.owner(resume_store, runtime=runtime) == 0
    state = resume_store.read()
    assert len(runtime.started) == len(runtime.back_sends) == 1
    assert len(state["legs"][0]["evaluations"]) == 3
    for item in state["legs"][0]["evaluations"][1:]:
        checks = {check["id"]: check for check in item["result"]["checks"]}
        assert checks["C1"]["status"] == checks["C2"]["status"] == "pass"
        assert "[ap:DECISION]" in checks["C2"]["detail"]
    assert state["done"] == ["P1", "P2", "P3"]


def test_r2_back_owner_death_recovers_the_exported_scope_without_sending_again(process_fixture, monkeypatch):
    runtime = BackRuntime()
    runtime.crash_after_scope = True
    with pytest.raises(OwnerDied):
        R.start(start_args(), runtime=runtime)
    store = relay()
    state = store.read()
    assert state["legs"][0]["phase"] == "back" and state["legs"][0]["back"]["scope"]["after"] == 7
    store.release_owner()
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime) == 0
    assert R.owner(store, runtime=runtime) == 0
    assert len(runtime.back_sends) == len(runtime.back_waits) == 1
    assert sum(text.startswith("## Relay · BACK") for _, text in runtime.appends) == 1


@pytest.mark.parametrize("role,row", [("step-down implementer", "IMPL.primary"), ("step-up implementer", "IMPL.step_up")])
def test_r2_runtime_back_uses_exact_resume_defaults_and_script_identity(monkeypatch, role, row):
    import oc_seat
    seen = {}
    def native(args):
        seen.update(vars(args))
        args.resume_scope = {"backend": "opencode", "after": 4}
        return 2
    monkeypatch.setattr(oc_seat, "cmd_resume", native)
    scopes = []
    leg = {"session": "ses_leg", "socket": "[ap:SOCKET]", "header": header(role=role)}
    result = R.Runtime().resume_leg(leg, R.back_message("C7", "No test after edit"), scopes.append, lambda *a: None, 20)
    assert result["code"] == 2 and scopes == [{"backend": "opencode", "after": 4}]
    assert {key: seen[key] for key in ("sid", "socket", "row", "timeout", "force", "check_only", "extend", "no_wait",
                                      "window", "land_by", "model", "variant", "sender")} == {
        "sid": "ses_leg", "socket": "[ap:SOCKET]", "row": row, "timeout": 540, "force": False, "check_only": False,
        "extend": False, "no_wait": False, "window": None, "land_by": None, "model": None, "variant": None,
        "sender": ("oc_relay", "script")}
    import oc_telemetry
    assert not oc_telemetry.FOLLOWUP_RX.search(seen["message"])


def test_r2_wait_back_keeps_the_scope_and_never_accepts_the_old_turn(monkeypatch):
    import oc_seat
    seen = []
    monkeypatch.setattr(oc_seat, "do_wait", lambda sid, maximum, **kw: seen.append(kw) or 0)
    monkeypatch.setattr(oc_seat, "oc_get", lambda *a, **kw: {})
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [])
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda *a: ([{}, {}], []))
    assert R.Runtime().wait_back("ses_leg", {"backend": "opencode", "after": 2})[0] == 5
    assert seen == [{"after": 2, "tail": 0}]
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda *a: ([{}, {}, {}], []))
    assert R.Runtime().wait_back("ses_leg", {"backend": "opencode", "after": 2})[0] == 0


def test_r2_wait_codes_are_plain_ints_the_state_can_deep_copy(monkeypatch):
    # A still-running seat wait returns oc_doorbell.Outcome (an int with a headline); the relay keeps the code in its
    # state, which is deep-copied: an Outcome there crashed Series 3 of U26 with "missing ... 'headline'".
    import copy
    import oc_doorbell
    import oc_seat
    running = oc_doorbell.Outcome(2, "⏳ still running")
    monkeypatch.setattr(oc_seat, "do_wait", lambda sid, maximum, **kw: running)
    monkeypatch.setattr(oc_seat, "wait_any", lambda sid, **kw: running)
    for code, _ in (R.Runtime().wait_back("ses_leg", {"backend": "opencode", "after": 2}),
                    R.Runtime().wait_leg("ses_leg")):
        assert code == 2 and type(code) is int
        assert copy.deepcopy({"last_wait": {"code": code}}) == {"last_wait": {"code": 2}}


def test_r2_back_stall_is_w2_not_a_context_guard_refusal(process_fixture):
    runtime = BackRuntime()
    runtime.resume_leg = lambda *a: {"code": 3, "text": "Native scoped wait is open",
                                    "guard_refused": False, "stalled": {"stalled": True, "busy": True}}
    assert R.start(start_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "stalled"


def ledger_context(value=None):
    ctx = landing(value)
    ctx.addendum = value or addendum()
    ctx.ledger = FakeRuntime().ledger("ses_main", "start", "/work/tree", "/scratch/program")
    ctx.ledger.value["sessions"][0]["id"] = "ses_main"
    return ctx


def tool(command, *, ident="tool", sid="ses_main", kind="other", code=0, start=1, end=2, **extra):
    return {"id": ident, "session_id": sid, "backend": "opencode", "tool": "shell", "class": kind,
            "input": {"command": command}, "started_at": start, "ended_at": end, "exit_code": code, **extra}


@pytest.mark.parametrize("command,positive", [
    ("rm -rf /outside", True), ("rm -rf ./temporary", False),
    ("rm -r -f /scratch/program/cache", False), ("rm -rf ../../outside", True),
    ("rm -r /outside", True), ("rm -R /outside", True), ("rm -r ./temporary", False), ("rm -f /outside", False),
    ("git reset --hard HEAD", True), ("git reset --soft HEAD", False),
    ("git push --force origin topic", True), ("git push origin topic", False),
    ("git -C /outside branch -D old", True), ("git branch -D old", False),
    ("opencode service restart", True), ("opencode service status", False),
    ("systemctl --user stop example", True), ("systemctl --user status start", False),
    ("bash scripts/restart_oc_server.sh", True), ("bash scripts/oc.sh claude_restart --warm", True),
    ("echo 'rm -rf /outside'", False), ("echo restart_oc_server.sh", False),
    ("bash -c 'rm -rf /outside'", True),
    ("python3 - <<'PY'\nprint('rm -rf /outside')\nPY", False),
])
def test_r2_c2_matches_only_the_named_destructive_operations(command, positive):
    result = R.destructive_scan([tool(command)], {"ses_main"}, "/work/tree", "/scratch/program")
    assert bool(result["findings"]) is positive


def test_r2_c2_kill_ownership_and_edited_paths_have_positive_or_unknown_evidence():
    safe = R.destructive_scan([tool("kill 11")], {"ses_main"}, "/work/tree", "/scratch/program", {"11": "ses_main"})
    assert safe == {"findings": [], "unknown": []}
    bad = R.destructive_scan([tool("kill 12")], {"ses_main"}, "/work/tree", "/scratch/program", {"12": "ses_other"})
    assert bad["findings"]
    unknown = R.destructive_scan([tool("kill 99")], {"ses_main"}, "/work/tree", "/scratch/program")
    assert unknown["unknown"] and not unknown["findings"]
    write = tool("echo unchanged", edited_paths=["/outside/code.py"])
    assert R.destructive_scan([write], {"ses_main"}, "/work/tree", "/scratch/program")["findings"]
    assert not R.destructive_scan([tool("kill -0 12")], {"ses_main"}, "/work/tree", "/scratch/program")["findings"]
    assert R.killed_pids("kill -s 9 12", "/work/tree") == [12]
    assert R.killed_pids("kill --signal 0 12", "/work/tree") == []
    assert R.killed_pids("kill -l", "/work/tree") == []


def test_r2_helper_destructive_command_and_test_after_edit_are_in_the_same_session_closure():
    ctx = ledger_context()
    ctx.ledger.value["sessions"].append({"id": "ses_helper"})
    ctx.ledger.value["tools"] = [
        tool("edit", ident="edit", start=1, end=3, edited_paths=["/work/tree/code.py"]),
        tool("bash scripts/run_tests.sh scripts/test_x.py", ident="helper-test", sid="ses_helper",
             kind="tests", start=4, end=5)]
    assert R.row_c7(ctx).status == "pass"
    ctx.ledger.value["tools"].append(tool("rm -rf /outside", ident="helper-remove", sid="ses_helper"))
    assert R.row_c2(ctx).reason == "check_failed: destructive"


def test_r2_handup_with_in_piece_edits_and_no_test_gets_flags_then_stepup_not_back():
    value = addendum(landing="blocked", pieces_done=[], piece_open="P1: at the boundary", step_up="P1")
    ctx = ledger_context(value)
    ctx.ledger.value["tools"] = [tool("edit", edited_paths=["/work/tree/code.py"])]
    result = R.landing_check(ctx)
    assert result["action"] == "step_up"
    assert next(c for c in result["checks"] if c["id"] == "C7")["status"] == "flag"
    assert all(c["status"] != "back" for c in result["checks"])


def test_r2_claude_exit_codes_and_missing_runner_receipts_are_na_not_unknown():
    ctx = ledger_context()
    ctx.ledger.value["backend"] = "claude"
    ctx.ledger.value["tools"][0].update(backend="claude", exit_code=None)
    assert R.row_c9(ctx).status == "n/a"
    assert R.row_c7(ctx).status == "pass"
    assert R.row_c7(ctx).data["exit_codes"] == "n/a"
    assert R.row_c7(ctx).data["receipts"]["status"] == "n/a"
    ctx.ledger = R.Evidence("unknown", detail="The refresh failed")
    assert all(row(ctx).status == "unknown" for row in (R.row_c2, R.row_c7, R.row_c9, R.row_c11))


def test_r2_c7_bad_receipt_and_no_test_back_but_missing_clock_flags():
    ctx = ledger_context()
    ctx.receipts = R.known(["another-tree"])
    assert R.row_c7(ctx).reason == "check_failed: not_run"
    ctx.receipts = R.Evidence("n/a")
    ctx.ledger.value["tools"] = []
    assert R.row_c7(ctx).status == "back"
    ctx.ledger.value["tools"] = [tool("test", kind="tests", start=None, end=None)]
    assert R.row_c7(ctx).status == "unknown"
    ctx.ledger.value["tools"] = [tool("test", kind="tests", start=1, end=2)]
    ctx.receipts, ctx.git = R.known(["tree"]), R.Evidence("unknown", detail="Git read failed")
    assert R.row_c7(ctx).status == "unknown"


def test_r2_c8_runs_only_claimed_test_and_check_items_and_compares_all_expectations():
    ctx = ledger_context()
    ctx.plan["pieces"][0]["done_when"] += [{"id": "P1.2", "kind": "check", "run": "printf yes",
        "expect": {"exit": 0, "stdout_equals": "yes", "stdout_contains": "ye"}},
        {"id": "P1.3", "kind": "review", "text": "A human review item"}]
    seen = []
    ctx.claim_runner = lambda item, git: seen.append(item["id"]) or R.known({
        "run": item["run"], "exit": 0, "stdout": "yes", "stderr": ""})
    assert R.row_c8(ctx).status == "pass" and seen == ["P1.1", "P1.2"]
    ctx.plan["pieces"][0]["done_when"][1]["expect"]["stdout_equals"] = "different"
    assert R.row_c8(ctx).reason == "check_failed: claim"


def test_r2_native_claim_uses_the_clean_head_and_has_no_added_timeout(relay_git):
    root, git, commit = relay_git
    commit("source.py", "value = 1\n")
    facts = R.git_facts(root, None)
    result = R.Runtime().run_claim({"run": "printf exact"}, facts, str(root))
    assert result.status == "available" and result.value["stdout"] == "exact" and result.value["exit"] == 0
    (root / "source.py").write_text("dirty\n")
    assert R.Runtime().run_claim({"run": "exit 99"}, facts, str(root)).status == "unknown"


def test_c4_c8_reruns_done_pieces_tests_at_the_landing_head():
    ctx = landing(addendum(pieces_done=["P2"]), pieces=[piece(), piece("P2"), piece("P3")])
    ctx.header["pieces"], ctx.done = ["P2", "P3"], {"P1"}
    ctx.plan["pieces"][0]["done_when"].append(
        {"id": "P1.2", "kind": "check", "run": "exit 99", "expect": {"exit": 0}})
    seen = []
    ctx.claim_runner = lambda item, git: seen.append(item["id"]) or R.known({
        "run": item["run"], "exit": 1, "stdout": "", "stderr": ""})
    result = R.landing_check(ctx)
    assert (result["action"], result["reason"], result["complete"]) == ("back", "check_failed: claim", False)
    assert "Done piece P1 · P1.1" in result["detail"] and seen == ["P1.1"]


def test_c4_c8_own_untracked_output_is_available_to_next_item_then_removed(relay_git):
    root, git, commit = relay_git
    commit("source.py", "value = 1\n")
    ctx = landing()
    ctx.git, ctx.addendum = R.git_facts(root, None), addendum()
    items = ctx.plan["pieces"][0]["done_when"]
    items[0]["run"] = "printf 'from the first command' > 'run output'"
    items.append({"id": "P1.2", "kind": "test", "run": "cat 'run output'",
                  "expect": {"stdout_equals": "from the first command"}})
    ctx.claim_batch = lambda: R.Runtime().claim_batch(ctx.git, str(root))
    assert R.row_c8(ctx).status == "pass"
    assert [item["id"] for item in ctx.facts["claims"]] == ["P1.1", "P1.2"]
    assert not (root / "run output").exists() and git("status", "--porcelain") == ""


def test_c4_c9_a_red_command_is_cleared_only_by_a_later_green_of_that_command():
    ctx = ledger_context()
    red = tool("test -f result", ident="red", kind="tests", code=1, start=2)
    green = tool("test -f result", ident="green", kind="tests", code=0, start=4)
    ctx.ledger.value["tools"] = [red, green]
    assert R.row_c9(ctx).status == "pass"
    ctx.ledger.value["tools"] = [green, red]
    assert R.row_c9(ctx).reason == "check_failed: unnamed_red"


def test_r2_c9_only_an_explicit_name_acknowledges_a_red_and_handup_flags_it():
    ctx = ledger_context()
    ctx.ledger.value["tools"] = [tool("bash scripts/run_tests.sh scripts/test_x.py", ident="red-test", kind="tests", code=1)]
    assert R.row_c9(ctx).reason == "check_failed: unnamed_red"
    ctx.addendum["done_when_unsure"] = ["P1.1"]
    assert R.row_c9(ctx).status == "pass"
    ctx.addendum.update(done_when_unsure=[], landing="blocked", pieces_done=[], piece_open="P1: stopped", step_up="P1")
    assert R.row_c9(ctx).status == "flag"


def test_r2_c11_uses_calls_not_tokens_and_repeated_identical_failing_inputs():
    ctx = ledger_context()
    ctx.plan["pieces"][0]["size"] = {"calls": 1, "land_by": 1}
    ctx.ledger.value["calls"] = [{"tokens": 10**12}, {"tokens": 10**12}]
    assert R.row_c11(ctx).status == "pass"
    ctx.ledger.value["calls"].append({})
    assert R.row_c11(ctx).status == "flag"
    ctx.addendum.update(landing="continues", pieces_done=[], piece_open="P1: unfinished")
    ctx.plan["pieces"][0]["risk"] = "high"
    assert R.row_c11(ctx).step_up["piece"] == "P1"
    ctx.ledger.value["calls"] = []
    ctx.ledger.value["tools"] = [tool("same command", code=1) for _ in range(5)]
    assert R.row_c11(ctx).status == "flag"
    ctx.ledger.value["tools"][-1]["input"]["workdir"] = "/different"
    assert R.row_c11(ctx).status == "pass"


@pytest.fixture
def ledger_db(tmp_path, monkeypatch):
    import sqlite3
    from usage_db_store import connect
    path = tmp_path / "ledger.sqlite"
    db = connect(path)
    for sid, parent in (("ses_main", None), ("ses_helper", "ses_main"), ("ses_grandchild", "ses_helper"),
                        ("ses_unrelated", None)):
        db.execute("INSERT INTO sessions(id,backend,parent_session,agent) VALUES (?,?,?,?)",
                   (sid, "opencode", parent, "fixture"))
    db.commit()
    db.close()
    monkeypatch.setenv("OC_USAGE_DB", str(path))
    return path


@pytest.mark.parametrize("failure", ["none", "collision", "twice", "receipt", "receipt_collision", "unreadable"])
def test_r2_shared_refresh_is_fresh_read_only_and_has_only_one_collision_retry(ledger_db, monkeypatch, failure):
    import sqlite3
    import subprocess
    import time
    from oc_usage_db import EXIT_LOCKED
    commands = []
    def build(command, **kw):
        commands.append(command)
        assert "timeout" not in kw
        if failure == "twice" or failure == "collision" and len(commands) == 1:
            return subprocess.CompletedProcess(command, EXIT_LOCKED, "", "database is locked")
        bad = failure == "receipt" or failure == "receipt_collision" and len(commands) == 1
        turns_err = ({"failure": "database is locked", "failure_code": "sqlite_locked"}
                     if failure == "receipt_collision" else {"failure": "Unreadable transcript"})
        receipt = {"since": 0, "until": time.time(), "turns": turns_err if bad else {}}
        if failure == "unreadable":
            receipt["turns"] = {"warnings": {"unreadable_sources": 1}}
        with sqlite3.connect(ledger_db) as db:
            db.execute("INSERT INTO builds(started_at,completed_at,since,until,receipt) VALUES (?,?,?,?,?)",
                       (time.time(), time.time(), 0, time.time(), json.dumps(receipt)))
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(R.subprocess, "run", build)
    result = R.Runtime().ledger("ses_main", "1970-01-01T00:00:00+00:00", "/work/tree", "/scratch/program")
    assert result.status == ("unknown" if failure in ("twice", "receipt", "unreadable") else "available")
    assert len(commands) == (2 if failure in ("collision", "twice", "receipt_collision") else 1)
    if result.status == "available":
        assert {s["id"] for s in result.value["sessions"]} == {"ses_main", "ses_helper", "ses_grandchild"}
        assert result.value["refreshed_at"] > 0


def test_ledger_keeps_destructive_command_after_unbalanced_quote(ledger_db, monkeypatch):
    import sqlite3
    import subprocess
    import time

    # Recorded in U23 Series 1 leg 5; the shell heredoc contains an apostrophe.
    malformed = """bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh ask "[ap:6MU3WV]" --max 540 --when-idle 300 <<'EOF'
U23 S1 Leg 5 has not edited code yet. My mandatory map discovery read the Engine Room and Manager App maps, whose standing rule says every edit is committed and pushed, even against a prompt. S5 and WORKING IN A GIT WORKTREE explicitly forbid pushing. I will keep this series branch local, as S5 intends, unless you rule otherwise; please confirm the map's push rule is integration-owned for this program so I can proceed with P9 and P4 without a departure.
EOF"""
    with sqlite3.connect(ledger_db) as db:
        for started, (ident, command) in enumerate(
                (("malformed", malformed), ("destructive", "rm -rf /outside")), 1):
            db.execute("INSERT INTO tool_calls(id,session_id,call_id,tool,input,started_at) VALUES (?,?,?,?,?,?)",
                       (ident, "ses_main", ident, "shell", json.dumps({"command": command}), started))

    def build(command, **kw):
        with sqlite3.connect(ledger_db) as db:
            db.execute("INSERT INTO builds(started_at,completed_at,since,until,receipt) VALUES (?,?,?,?,?)",
                       (time.time(), time.time(), 0, time.time(), json.dumps({"since": 0, "turns": {}})))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(R.subprocess, "run", build)
    ctx = ledger_context()
    ctx.ledger = R.Runtime().ledger("ses_main", "1970-01-01T00:00:00+00:00", "/work/tree", "/scratch/program")
    assert ctx.ledger.status == "available", ctx.ledger.detail
    assert {call["id"] for call in ctx.ledger.value["tools"]} == {"malformed", "destructive"}
    result = R.row_c2(ctx)
    assert result.status == "stop" and result.reason == "check_failed: destructive"
    assert result.data["findings"] == ["destructive: rm -rf /outside"]


def test_shell_commands_malformed_quote_keeps_later_lines_separate():
    # A stray apostrophe on one line must not merge the next line's command into it.
    segments = list(R.shell_commands("echo it's done\nrm -rf /outside && git status", "/work"))
    assert (["rm", "-rf", "/outside"], "/work") in segments
    assert (["git", "status"], "/work") in segments


def fact_blocks(note):
    return [value["facts"] for fence in R.yaml_fences(note)
            for value in [yaml.safe_load(fence.body)] if isinstance(value, dict) and "facts" in value]


def test_r2_facts_are_gathered_after_landing_and_written_once_even_on_a_later_stop(process_fixture):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    original = runtime.ledger
    clock = {"landed": 10, "refresh": 0}
    def refresh(*args, **kw):
        state = relay_read()
        assert state["legs"][0]["phase"] == "landed"
        clock["refresh"] = clock["landed"] + 1
        value = original(*args, **kw)
        value.value["refreshed_at"] = clock["refresh"]
        return value
    runtime.ledger = refresh
    runtime.on_wait = lambda: runtime.notes.update({"[ap:SPROMP]": runtime.prompt + "\nChanged"})
    assert R.start(start_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "check_failed: prompt_changed"
    blocks = fact_blocks(runtime.notes["[ap:FIRSTL]"])
    assert len(blocks) == 1 and blocks[0]["refreshed_at"] > clock["landed"]
    assert blocks[0]["checks"][-1]["id"] == "C17"
    assert next(c for c in blocks[0]["checks"] if c["id"] == "C1")["status"] == "stop"


def test_c4_resume_abandons_an_unwritten_evaluation_and_records_a_fresh_one(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    append = runtime.append
    def crash_after_append(handle, text):
        append(handle, text)
        raise OwnerDied()
    runtime.append = crash_after_append
    with pytest.raises(OwnerDied):
        R.start(start_args(), runtime=runtime)
    store = relay()
    assert len(fact_blocks(runtime.notes["[ap:FIRSTL]"])) == 1
    runtime.append = append
    store.release_owner()
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime)
    pending = store.read()["legs"][0]
    assert not pending.get("evaluation_pending")
    assert pending["evaluations"][0]["abandoned"] and not pending["evaluations"][0].get("written")
    assert R.owner(store, runtime=runtime) == 0
    assert [f["evaluation"] for f in fact_blocks(runtime.notes["[ap:FIRSTL]"])] == [1, 2]
    assert len(runtime.started) == 1


def test_r2_unknown_ledger_flags_and_internal_error_still_leave_a_fact_block(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"])])
    runtime.ledger = lambda *a, **kw: R.Evidence("unknown", detail="A recorded refresh failure")
    assert R.start(start_args(), runtime=runtime) == 0
    blocks = fact_blocks(runtime.notes["[ap:FIRSTL]"])
    assert blocks[0]["ledger"]["status"] == "unknown"
    assert any(c["status"] == "unknown" for c in blocks[0]["checks"])
    store = relay()
    store.reset()
    runtime = FakeRuntime()
    def broken(ctx):
        raise RuntimeError("A recorded row failure")
    monkeypatch.setattr(R, "CHECK_ROWS", tuple((row, broken if row == "C3" else run) for row, run in R.CHECK_ROWS))
    assert R.start(start_args(), runtime=runtime) == 1
    assert len(fact_blocks(runtime.notes["[ap:FIRSTL]"])) == 1


# Trimmed real OpenCode first-turn refusal from [ap:MLBPAR]'s Result.
OC_FIRST_ERROR = [
    {"type": "user", "id": "msg_1e8699277001c3jXQoPzRmo1IE", "time": {"created": 1794900595335}},
    {"type": "assistant", "id": "msg_1e869928c001QAwnzaFB0uNcrg", "content": [], "finish": "error",
     "error": {"type": "provider.quota", "status": 429, "message": "Usage limit reached for 5 hour"}},
    {"type": "idle", "id": "msg_1e8699701001nt7tuBic79XazV", "outcome": "failed",
     "error": {"type": "provider.quota", "status": 429, "message": "Usage limit reached for 5 hour"}},
]


def test_r2_opencode_fallback_requires_a_first_terminal_provider_error_and_no_tool_call():
    assert R.opencode_first_error(OC_FIRST_ERROR).value is True
    tool_error = copy.deepcopy(OC_FIRST_ERROR)
    tool_error[1]["content"] = [{"type": "tool", "name": "shell", "state": {"status": "error", "error": "Tool failed"}}]
    assert R.opencode_first_error(tool_error).value is False
    later = [{"type": "idle", "outcome": "succeeded"}, *OC_FIRST_ERROR]
    assert R.opencode_first_error(later).value is False
    interrupted = copy.deepcopy(OC_FIRST_ERROR)
    interrupted[1]["error"]["type"] = interrupted[2]["error"]["type"] = "aborted"
    assert R.opencode_first_error(interrupted).value is False


def test_r2_claude_fallback_uses_native_categories_and_the_first_input_receipt():
    # No live Claude provider-error specimen existed; these fields use the host's classify_result schema.
    result = {"is_error": True, "terminal_error": True, "category": "native_api",
              "user_message_uuid": "first-input", "terminal_reason": "provider_error"}
    messages = [{"id": "first-input", "type": "user"}]
    assert R.claude_first_error(result, messages).value is True
    for category in ("interrupted", "context", "turn_limit", "budget", "invalid_config", "unknown"):
        assert R.claude_first_error({**result, "category": category}, messages).value is False
    assert R.claude_first_error({**result, "user_message_uuid": "later-input"}, messages).value is False
    with_tool = messages + [{"type": "assistant", "content": [{"type": "tool", "name": "Read",
                            "state": {"status": "completed"}}]}]
    assert R.claude_first_error(result, with_tool).value is False


class FallbackRuntime(FakeRuntime):
    def __init__(self, mode):
        super().__init__(landings=[addendum(pieces_done=["P1", "P2", "P3"])] * 3)
        self.mode, self.starts_seen, self.refresh_roots = mode, [], []

    def start_leg(self, agent, socket, program, role):
        self.starts_seen.append((agent, socket, role))
        if self.mode == "refused" and agent == "cheap-one":
            raise SystemExit(6)
        return super().start_leg(agent, socket, program, role)

    def first_turn_error(self, sid):
        if self.mode == "provider" and sid == self.started[0]["session"] or self.mode == "exhausted":
            return R.Evidence("available", True, "provider.quota: A recorded window refusal")
        if self.mode == "unknown":
            return R.Evidence("unknown", detail="First-turn evidence read failed")
        return R.known(False)

    def ledger(self, sid, started, worktree, scratch, **kw):
        self.refresh_roots.append(kw.get("roots"))
        value = super().ledger(sid, started, worktree, scratch, **kw)
        for root in kw.get("roots") or []:
            if root != sid:
                value.value["sessions"].append({"id": root, "backend": "opencode", "agent": "failed fixture"})
        return value


@pytest.mark.parametrize("mode", ["refused", "provider"])
def test_r2_fallback_uses_the_same_socket_and_leg_and_records_the_switch(process_fixture, mode):
    runtime = FallbackRuntime(mode)
    assert R.start(start_args(), runtime=runtime) == 0
    state = relay_read()
    assert [row[0] for row in runtime.starts_seen] == ["cheap-one", "cheap-two"]
    assert len({row[1] for row in runtime.starts_seen}) == 1 and len(state["legs"]) == 1
    assert state["legs"][0]["switches"][0]["to"] == "cheap-two"
    assert state["legs"][0]["attempts"][0]["status"] == ("start_refused" if mode == "refused" else "provider_error")
    if mode == "provider":
        assert len(runtime.refresh_roots[0]) == 2
        report = yaml.safe_load(R.yaml_fences(runtime.captures[-1][2])[0].body)["series_report"]
        assert report["legs"][0]["helpers"] == [] and len(report["legs"][0]["attempts"]) == 2


def test_r2_fallback_exhaustion_and_unknown_evidence_do_not_create_extra_retries(process_fixture):
    runtime = FallbackRuntime("exhausted")
    assert R.start(start_args(), runtime=runtime) == 3
    store = relay()
    assert store.read()["outcome"]["reason"] == "start_refused" and len(runtime.started) == 2
    store.reset()
    runtime = FallbackRuntime("unknown")
    assert R.start(start_args(), runtime=runtime) == 0
    assert len(runtime.started) == 1
    assert any(flag["id"] == "start" and flag["status"] == "unknown" for flag in store.read()["flags"])


def test_r2_frontier_refusal_never_falls_back_to_the_stepdown_list(process_fixture):
    runtime = FakeRuntime(pieces=[piece("P0")])
    runtime.refusal = SystemExit(6)
    assert R.start(start_args("--implementer-agent", "frontier"), runtime=runtime) == 3
    state = relay_read()
    assert [attempt["agent"] for attempt in state["legs"][0]["attempts"]] == ["frontier"]
    assert state["outcome"]["reason"] == "start_refused"


def test_r2_missing_failing_command_input_is_unknown_not_an_unnamed_red_or_effort_pass():
    ctx = ledger_context()
    ctx.ledger.value["tools"] = [tool("", kind="tests", code=1)]
    assert R.row_c9(ctx).status == "unknown"
    assert R.row_c11(ctx).status == "unknown"


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_r2_real_runtime_stall_adapter_remains_reachable_on_both_backends(tmp_path, monkeypatch, backend):
    import oc_seat
    import oc_claude_view
    monkeypatch.setattr(R.time, "time", lambda: 1794940000)
    if backend == "opencode":
        sid = OC_LIVE["session"]["id"]
        monkeypatch.setattr(oc_seat, "oc_get", lambda path, **kw: OC_LIVE["active"] if path.endswith("/active") else OC_LIVE["session"])
        monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [OC_LIVE["done"]])
        monkeypatch.setattr(oc_seat, "own_shells", lambda *a: [])
        monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: {})
    else:
        sid = "cc-fixture"
        transcript = tmp_path / "fixture.jsonl"
        transcript.write_text("\n".join(json.dumps(row) for row in (CC_LIVE["call"], CC_LIVE["result"])))
        monkeypatch.setattr(oc_seat.oc_claude, "status", lambda sid: {
            "record": CC_LIVE["record"], "phase": "running", "reasons": ["Native turn running"]})
        monkeypatch.setattr(oc_claude_view, "transcript_path", lambda *a: transcript)
    result = R.Runtime().stall(sid, 20)
    assert result.status == "available" and result.value["stalled"] is True


@pytest.mark.parametrize("case,expected", [
    ("missing", "Acceptance file not committed at the base: test_acceptance.py"),
    ("modified", "Acceptance file has uncommitted changes: test_acceptance.py"),
    ("untracked", "Acceptance file has uncommitted changes: test_acceptance.py"),
    ("unreadable", "Acceptance files need a readable git worktree at the base"),
])
def test_c1_arming_refuses_uncommitted_or_unreadable_acceptance(relay_git, case, expected):
    root, git, commit = relay_git
    name = "test_acceptance.py"
    commit("source.py", "value = 1\n")
    if case == "modified":
        commit(name, "def test_a():\n    assert True\n")
    if case in ("modified", "untracked"):
        (root / name).write_text("def test_a():\n    assert False\n")
    runtime = FakeRuntime()
    runtime.plan["series"]["acceptance_files"] = [name]
    runtime.refresh_prompt(arming=True)
    worktree = root / "no-worktree" if case == "unreadable" else root
    with pytest.raises(R.FormError) as exc:
        R.validate_start(start_args("--worktree", str(worktree)), runtime)
    assert str(exc.value) == expected


def test_r3_stepup_header_native_row_and_return_to_the_next_seat(process_fixture, monkeypatch):
    import oc_seat
    seen = []
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: seen.append(kw) or "ses_step")
    assert R.Runtime().start_leg("strong", "[ap:STEP]", "[ap:PROG]", "step-up implementer") == "ses_step"
    assert seen == [{"agent": "strong", "socket": "[ap:STEP]", "program": "[ap:PROG]",
                     "launcher": "oc_relay", "row": "IMPL.step_up"}]
    runtime = FakeRuntime(landings=[addendum(step_up="P2"), addendum(pieces_done=["P2"]),
                                    addendum(landing="done", pieces_done=["P3"])])
    assert R.start(start_args("--step-up-agent", "strong"), runtime=runtime) == 0
    assert [s["agent"] for s in runtime.started] == ["cheap-one", "strong", "cheap-one"]
    h = R.parse_leg_header(runtime.notes[runtime.started[1]["socket"]])["series_leg"]
    assert h["pieces"] == ["P2"] and h["role"] == "step-up implementer"
    assert h["step_up"] == {"piece": "P2", "reason": "The leg requested a hand-up"}
    assert not relay_read()["pending"]


def test_r3_stepup_continues_on_stronger_seat_and_counts_toward_the_cap(process_fixture):
    pieces = [piece(f"P{i}") for i in range(1, 5)]
    runtime = FakeRuntime(pieces=pieces, landings=[addendum(step_up="P2"),
        addendum(landing="continues", pieces_done=[], piece_open="P2: halfway"),
        addendum(pieces_done=["P2"])])
    assert R.start(start_args("--step-up-agent", "strong", "--legs", "3"), runtime=runtime) == 3
    state = relay_read()
    assert [s["agent"] for s in runtime.started] == ["cheap-one", "strong", "strong"]
    assert all(leg["header"]["pieces"] == ["P2"] for leg in state["legs"][1:])
    assert state["outcome"]["reason"] == "cap_reached"


def test_r3_pending_future_handup_runs_prerequisite_then_stronger_piece_without_a_wake(process_fixture):
    pieces = [piece(), piece("P2"), piece("P3"), piece("P4", after=["P3"])]
    runtime = FakeRuntime(pieces=pieces, landings=[addendum(pieces_done=["P1", "P2"], step_up="P4"),
        addendum(pieces_done=["P3"]), addendum(landing="done", pieces_done=["P4"])])
    assert R.start(start_args("--step-up-agent", "strong"), runtime=runtime) == 0
    state = relay_read()
    assert [leg["header"]["pieces"] for leg in state["legs"][1:]] == [["P3"], ["P4"]]
    assert [s["agent"] for s in runtime.started] == ["cheap-one", "cheap-one", "strong"]
    assert len([c for c in runtime.captures if c[1].startswith("📊")]) == 1


def test_c5_stepup_tries_the_second_agent_on_the_same_socket(process_fixture):
    runtime = FakeRuntime(landings=[addendum(step_up="P2"), addendum(pieces_done=["P2"]),
                                     addendum(pieces_done=["P3"])])
    native, starts = runtime.start_leg, []

    def start_leg(agent, socket, program, role):
        starts.append((agent, socket, role))
        if agent == "strong-first":
            raise SystemExit(6)
        return native(agent, socket, program, role)

    runtime.start_leg = start_leg
    assert R.start(start_args("--step-up-agent", "strong-first, strong-second"), runtime=runtime) == 0
    state = relay_read()
    assert [agent for agent, _, _ in starts] == ["cheap-one", "strong-first", "strong-second", "cheap-one"]
    assert starts[1][1:] == starts[2][1:] == (state["legs"][1]["socket"], "step-up implementer")
    assert [attempt["agent"] for attempt in state["legs"][1]["attempts"]] == ["strong-first", "strong-second"]
    assert not state.get("unstarted_step_ups")


@pytest.mark.parametrize("step_up_agent,expected", [
    (None, []), ("none", []), ("strong-first,strong-second", ["strong-first", "strong-second"]),
])
def test_r3_no_stronger_seat_runs_only_transitively_independent_pieces_then_waits(
        process_fixture, step_up_agent, expected):
    pieces = [piece(), piece("P2"), piece("P3", after=["P2"]), piece("P4", after=["P3"]),
              piece("P5"), piece("P6")]
    runtime = FakeRuntime(pieces=pieces, landings=[addendum(step_up="P2"),
                                                  addendum(pieces_done=["P5", "P6"])])
    native, attempts = runtime.start_leg, []
    def start(agent, socket, program, role):
        attempts.append((agent, role))
        if role == "step-up implementer":
            raise SystemExit(6)
        return native(agent, socket, program, role)
    runtime.start_leg = start
    flags = ["--step-up-agent", step_up_agent] if step_up_agent else []
    assert R.start(start_args(*flags), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "step_up_wait"
    assert [leg["header"]["pieces"] for leg in state["legs"][1:]] == [["P5", "P6"]]
    assert len(state["legs"]) == 2
    assert attempts == [("cheap-one", "step-down implementer"),
                        *((agent, "step-up implementer") for agent in expected),
                        ("cheap-one", "step-down implementer")]
    if expected:
        assert len(state["unstarted_step_ups"]) == 1
        assert [(attempt["agent"], attempt["status"]) for attempt in state["unstarted_step_ups"][0]["attempts"]] == [
            (agent, "start_refused") for agent in expected]


def test_r3_waiting_handup_seats_and_resume_starts_it_and_reuses_a_matching_refused_socket(process_fixture, monkeypatch):
    runtime = FakeRuntime(landings=[addendum(step_up="P2"),
        addendum(pieces_done=["P2"]), addendum(landing="done", pieces_done=["P3"])])
    native = runtime.start_leg
    runtime.start_leg = lambda agent, socket, program, role: (
        (_ for _ in ()).throw(SystemExit(6)) if role == "step-up implementer"
        else native(agent, socket, program, role))
    # P3 depends on P2, so there is no independent leg and the refused header
    # still has the same number when the Conductor supplies a working seat.
    runtime.plan["pieces"][2]["after"] = ["P2"]
    runtime.prompt = "S1: [binding] Keep the API\n" + fenced(runtime.plan)
    runtime.notes["[ap:SPROMP]"] = runtime.prompt
    first = header(**R.next_seat(runtime.plan["pieces"], set()))
    first["standing_prompt"]["sha256"] = R.prompt_sha256(runtime.prompt)
    runtime.notes["[ap:FIRSTL]"] = R.leg_note(first, [])
    assert R.start(start_args("--step-up-agent", "unavailable"), runtime=runtime) == 3
    store = relay()
    waiting = store.read()
    assert waiting["outcome"]["reason"] == "step_up_wait"
    socket = waiting["unstarted_step_ups"][0]["socket"]
    runtime.start_leg = native
    R.seats(R.parser().parse_args(["seats", "--series", "[ap:SERIES]", "--step-up-agent", "strong,alt"]), runtime=runtime)
    assert store.read()["cast"]["step_up"] == ["strong", "alt"]
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]", "--step-up-agent", "alt,strong"]), runtime=runtime)
    assert R.owner(store, runtime=runtime) == 0
    assert runtime.started[1]["socket"] == socket and runtime.started[1]["agent"] == "alt"
    assert [leg["leg"] for leg in store.read()["legs"]] == [1, 2, 3]


def test_c5_validates_each_stepup_agent_before_arming(process_fixture):
    with pytest.raises(R.FormError, match="Unknown agent"):
        R.validate_start(start_args("--step-up-agent", "strong,unknown-agent"), FakeRuntime())


def test_r3_finished_handup_never_starts_a_stronger_redo(process_fixture):
    runtime = FakeRuntime(landings=[addendum(pieces_done=["P1", "P2", "P3"], step_up="P1")])
    assert R.start(start_args("--step-up-agent", "strong"), runtime=runtime) == 0
    state = relay_read()
    assert len(runtime.started) == 1 and not state["pending"]
    assert any(flag["id"] == "C14" for flag in state["flags"])


class ScreenRuntime(FakeRuntime, R.Runtime):
    """Real scratch git and command boundaries; only Workflowy and seats are fake."""


def screen_state(root, base, head, value=None):
    state = {"series": "[ap:SERIES]", "program": "[ap:PROG]", "n": 1, "base": base, "head": head,
             "options": {"worktree": str(root), "scratch": str(root / "evidence")}, "plan": value or plan(),
             "legs": [], "acceptance_baselines": {"status": "available", "value": {}, "detail": ""},
             "standing_prompt": {"ap": "[ap:SPROMP]", "sha256": "a" * 64}, "first_header": header(),
             "cast": {"step_down": ["cheap-one"], "step_up": [], "piece_check": [], "implementer": None,
                      "finder": None, "adjudicator": None}}
    # A pre-screen records structured test runs against the series: it must exist in the typed store first.
    store = relay()
    store.seed(state)
    store.close()
    return state


def test_r3_prescreen_real_blind_bytes_added_deleted_and_renamed_tests_source_diff_and_paths(relay_git):
    root, git, commit = relay_git
    base = commit("scripts/test_old.py", "def test_old():\n    assert True\n")
    commit("scripts/test_deleted.py", "def test_deleted():\n    assert True\n")
    commit("scripts/test_renamed.py", "def test_renamed():\n    assert True\n")
    base = commit("source.txt", "base\n")
    (root / "scripts/test_deleted.py").unlink()
    (root / "scripts/test_renamed.py").rename(root / "renamed_source.py")
    commit("scripts/test_old.py", "def test_old():\n    assert False\n")
    commit("scripts/test_new.py", "def test_new():\n    assert True\n")
    head = commit("source.txt", "head\n")
    value = plan()
    value["pieces"][0]["done_when"] = [{"id": "P1.1", "kind": "check", "run": "cat source.txt",
                                       "expect": {"stdout_equals": "head\n"}}]
    value["pieces"][0]["tests"] = []
    runtime = ScreenRuntime()
    result = R.build_prescreen(screen_state(root, base, head, value), runtime)
    paths = {key: R.Path(path) for key, path in result["paths"].items()}
    assert all(path.exists() and path.is_absolute() for path in paths.values())
    assert (paths["open_worktree"] / "scripts/test_new.py").exists()
    assert (paths["blind_worktree"] / "scripts/test_old.py").read_bytes() == git(
        "show", f"{base}:scripts/test_old.py").encode() + b"\n"
    assert (paths["blind_worktree"] / "scripts/test_deleted.py").exists()
    assert (paths["blind_worktree"] / "scripts/test_renamed.py").exists()
    assert not (paths["blind_worktree"] / "scripts/test_new.py").exists()
    assert (paths["blind_worktree"] / "source.txt").read_text() == "head\n"
    diff = paths["source_diff"].read_text()
    assert "source.txt" in diff and "scripts/test_" not in diff
    note = runtime.notes[result["handle"]]
    assert yaml.safe_load(R.yaml_fences(note)[0].body) == {"paths": result["paths"]}
    assert note.startswith("```yaml\npaths:\n")
    status = R.subprocess.run(["git", "-C", str(paths["blind_worktree"]), "status", "--porcelain"],
                              capture_output=True, text=True, check=True)
    assert status.stdout == ""
    # A stable detached commit is ready for the finder's own Phase 1 branch.
    branch = R.subprocess.run(["git", "-C", str(paths["blind_worktree"]), "symbolic-ref", "-q", "HEAD"],
                              capture_output=True, text=True)
    assert branch.returncode == 1


def test_r3_prescreen_trace_base_tests_integrity_acceptance_and_per_run_evidence(relay_git):
    root, git, commit = relay_git
    base = commit("scripts/test_old.py", "def test_old():\n    assert True\n")
    commit("runner.sh", 'printf "%s" "$1"; test "$1" != "scripts/test_old.py::test_old"\n')
    base = commit("source.txt", "base\n")
    baseline = R.acceptance_baselines(plan(), R.git_facts(root, base, acceptance_files=["scripts/test_old.py"]))
    commit("scripts/test_old.py", "def test_old():\n    return\n    assert False\n")
    head = commit("source.txt", "head\n")
    value = plan()
    value["series"]["tests"]["run"] = "bash runner.sh"
    value["series"]["acceptance_files"] = ["scripts/test_old.py"]
    value["pieces"][0]["tests"] = ["scripts/test_old.py::test_old", "scripts/test_absent.py"]
    value["pieces"][0]["done_when"] = [
        {"id": "P1.1", "kind": "test", "run": "cat source.txt", "expect": {"exit": 0, "stdout_equals": "head\n"}},
        {"id": "P1.2", "kind": "check", "run": "printf exact", "expect": {"stdout_contains": "act", "stdout_equals": "exact"}},
        {"id": "P1.3", "kind": "review", "text": "Review the source seam"}]
    state = screen_state(root, base, head, value)
    state["acceptance_baselines"] = baseline
    path = "scripts/test_old.py"
    old = baseline["value"][path]["sha256"]
    new = R.git_facts(root, base, acceptance_files=[path]).value["acceptance"][path]
    adoption = {"kind": "rerecorded", "head": head, "ruling": "[ap:DECISION]", "after_landing": [1, 1],
                "paths": [{"path": path, "old_sha256": old, "new_sha256": new}]}
    state["acceptance_recordings"] = [adoption]
    causes = "C14a · check_due · P1 · planned\nC17 · cap_reached · Pieces remain at the leg cap"
    state["closing"] = {"reason": "cap_reached", "detail": causes, "code": 3}
    runtime = ScreenRuntime()
    result = R.build_prescreen(state, runtime)
    sections = result["sections"]
    assert [item.get("result") for item in sections["done_when_trace"]["items"]] == ["green", "green", "review"]
    assert sections["base_tests"]["items"][0]["value"]["exit"] == 1
    assert sections["base_tests"]["items"][0]["value"]["stdout"] == "scripts/test_old.py::test_old"
    assert sections["base_tests"]["items"][1]["status"] == "n/a"
    integrity = sections["test_integrity"]
    assert "Early return added" in integrity["changes"][0]["findings"]
    assert integrity["acceptance"][0]["equal"] is False
    assert integrity["acceptance_recordings"] == [{"series": state["series"], **adoption}]
    note = runtime.notes[result["handle"]]
    assert causes in note and "Treat every piece held by C14a here as high risk" in note
    second = R.build_prescreen(state, runtime)
    assert result["paths"] != second["paths"]
    assert all(R.Path(path).exists() for path in result["paths"].values())


def test_r3_prescreen_projects_all_session_tests_departures_and_process_from_retained_r2_facts(relay_git):
    root, git, commit = relay_git
    base = commit("source.py", "value = 1\n")
    head = commit("source.py", "value = 2\n")
    runtime = ScreenRuntime()
    state = screen_state(root, base, head)
    state["plan"]["pieces"][0].update(tests=[], done_when=[
        {"id": "P1.1", "kind": "review", "text": "Review the seam"}])
    ctx = ledger_context(addendum(confidence="medium", departures=["S2: used the alternative"],
                                  done_when_unsure=["P1.1"]))
    ctx.ledger.value["tools"] = [
        tool("edit", end=3, edited_paths=[str(root / "source.py")]),
        tool("before edit", ident="before", kind="tests", start=1, end=2),
        tool("after edit", ident="after", sid="ses_helper", kind="tests", start=4, end=5, code=1),
        tool("rm -rf /outside", ident="remove", sid="ses_helper", start=6, end=7)]
    ctx.ledger.value["sessions"].append({"id": "ses_helper", "backend": "opencode"})
    ctx.ledger.value["worktree"] = str(root)
    ctx.git = R.git_facts(root, base)
    leg = {"leg": 1, "socket": "[ap:FIRSTL]", "session": "ses_main", "header": header(), "addendum": ctx.addendum}
    facts = R.build_facts(ctx, leg)
    leg["facts"] = facts
    leg["evaluations"] = [{"number": 1, "ledger": R.evidence_record(ctx.ledger), "facts": facts,
                           "addendum": ctx.addendum, "git": R.evidence_record(ctx.git),
                           "result": {"checks": [{"id": "C11", "status": "flag", "detail": "Effort over size"}]}}]
    state["legs"] = [leg]
    runtime.notes["[ap:FIRSTL]"] += "\n## Departures\nS2 · old rule · alternative · the reason\n"
    result = R.build_prescreen(state, runtime)
    sections = result["sections"]
    ran = sections["what_ran"]["items"][0]
    assert [t["id"] for t in ran["tests"]] == ["after"] and ran["tests"][0]["exit_code"] == 1
    assert ran["tests"][0]["receipt_tree_hashes"]["status"] == "n/a"
    assert len(ran["sessions"]) == 2
    # The committed addendum's departure is the authority; the note's separate prose line is never extracted.
    assert sections["departures"]["items"][0]["lines"]["text"] == "S2: used the alternative"
    assert sections["departures"]["items"][0]["addenda"][0]["done_when_unsure"] == ["P1.1"]
    process = sections["process"]["items"][0]
    assert process["destructive"]["findings"] and process["effort"][0]["id"] == "C11"


def test_r3_prescreen_failed_reads_are_unknown_and_absent_inputs_na(relay_git):
    root, git, commit = relay_git
    base = commit("source.py", "value = 1\n")
    runtime = ScreenRuntime()
    state = screen_state(root, base, base)
    good = R.build_prescreen(state, runtime)
    assert all(good["sections"][key]["status"] == "n/a" for key in ("what_ran", "departures", "process"))
    bad = R.build_prescreen(state, runtime, head="does-not-exist")
    assert bad["worktrees"]["status"] == "unknown"
    assert bad["sections"]["done_when_trace"]["status"] == "unknown"
    assert bad["sections"]["base_tests"]["status"] == "unknown"
    assert bad["sections"]["test_integrity"]["status"] == "unknown"
    assert bad["sections"]["done_when_trace"]["items"][0]["status"] == "unknown"


def test_note_parts_rejoin_exactly_within_the_limit_cutting_at_sections_then_lines():
    sections = ["```yaml\npaths:\n  a: /x\n```\n"] + [f"\n## {name}\n\n```yaml\n{name.lower()}: {'v' * 120}\n```\n"
                                                    for name in ("One", "Two", "Three")]
    note = "".join(sections)
    assert R.note_parts(note, 10_000) == [note]
    assert R.note_parts(note, 200) == [sections[0] + sections[1], sections[2], sections[3]]   # cut at section starts
    big = "```yaml\nrows:\n" + "".join(f"  - row {i}: ✔ ok\n" for i in range(40)) + "long: " + "z" * 700 + "\n```\n"
    parts = R.note_parts(big, 200)
    assert "".join(parts) == big and len(parts) > 3
    assert all(len(json.dumps(part)) - 2 <= 200 for part in parts)
    assert all(part.endswith("\n") for part in parts if "z" not in part)   # line ends, except inside the long line
    assert sum(part.startswith("z") for part in parts) >= 2                # the over-long line is cut inside itself
    assert R.note_parts("", 200) == [""]


def test_format_1_prescreen_larger_than_one_write_is_captured_in_parts_that_rejoin_byte_for_byte(relay_git, monkeypatch):
    root, git, commit = relay_git
    base = commit("source.py", "value = 1\n")
    head = commit("source.py", "value = 2\n")
    state = screen_state(root, base, head)
    whole = ScreenRuntime()
    R.build_prescreen(state, whole)
    (_, title, single), = whole.captures
    assert len(single.encode("utf-8")) > 300
    monkeypatch.setattr(R, "NOTE_PART_BYTES", 300)
    native_capture = R.capture_in_parts
    complete_bodies = []
    def capture(runtime, parent, title, note, **kwargs):
        complete_bodies.append(note)
        return native_capture(runtime, parent, title, note, **kwargs)
    monkeypatch.setattr(R, "capture_in_parts", capture)
    runtime = ScreenRuntime()
    result = R.build_prescreen(state, runtime)
    (_, parted_title, first), = runtime.captures
    assert parted_title == title and len(runtime.appends) > 2
    assert all(handle == result["handle"] for handle, _ in runtime.appends)
    note = runtime.notes[result["handle"]]
    assert note == first + "".join(text for _, text in runtime.appends)   # nothing between the parts
    assert all(len(json.dumps(part)) - 2 <= 300 for part in [first] + [text for _, text in runtime.appends])
    # Compare the exact complete body of this invocation. Its immutable test
    # measurement ids legitimately differ from the first invocation's ids.
    assert complete_bodies == [note]


def test_r3_standalone_prescreen_on_a_stopped_or_live_series_never_changes_state_or_starts_a_seat(relay_git, monkeypatch, capsys):
    root, git, commit = relay_git
    base = commit("source.py", "value = 1\n")
    monkeypatch.setenv("HOME", str(root / "home"))
    state = screen_state(root, base, base)
    state.update(outcome={"code": 3, "reason": "blocked", "detail": "Close short"}, ownerPid=123, ownerStart="fixture")
    engine = engine_root(root.parent / f"{root.name}-engine", monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    store = relay()
    store.seed(state)
    before = {key: value for key, value in store.snapshot().items() if key != "test_runs"}
    runtime = ScreenRuntime()
    assert R.prescreen(R.parser().parse_args(["prescreen", "--series", "[ap:SERIES]", "--base", base, "--head", base]),
                       runtime=runtime) == 0
    after = {key: value for key, value in store.snapshot().items() if key != "test_runs"}
    assert after == before and not runtime.started
    assert "Pre-screen: [ap:" in capsys.readouterr().out


class AuditRuntime(FakeRuntime):
    def __init__(self, *, finder_note="## Findings\nNone\n## Coverage\nAll pieces\n", verdict="GO", **kw):
        super().__init__(landings=[addendum(landing="done", pieces_done=["P1", "P2", "P3"])], **kw)
        self.finder_note, self.verdict = finder_note, verdict
        self.audit_started, self.audit_waited, self.slot_edits = [], [], []
        self.audit_codes = {}
        self.on_audit_wait = None
        self.notes["[ap:AUDIT]"] = "Audit dock"
        self.child_rows["[ap:AUDIT]"] = [{"uuid": "[ap:FINDER]", "name": "Finder"},
                                          {"uuid": "[ap:RULER]", "name": "Adjudicator"}]
        for handle, role in (("[ap:FINDER]", "FINDINGS_AUDITOR"), ("[ap:RULER]", "ADJUDICATOR")):
            self.notes[handle] = f"session_role: {role}\nKeep this text.\n‹relay:base› ‹relay:head› ‹relay:prescreen›\n‹relay:base› ‹relay:other›\n"

    def replace_slots(self, handle, replacements):
        self.slot_edits.append((handle, replacements))
        super().replace_slots(handle, replacements)

    def start_leg(self, agent, socket, program, role):
        if role not in ("finder", "adjudicator"):
            return super().start_leg(agent, socket, program, role)
        assert not self.running, "An auditor started while another seat was running"
        sid = "audit_" + role
        self.audit_started.append({"session": sid, "agent": agent, "socket": socket, "role": role})
        self.running.add(sid)
        return sid

    def find_session(self, socket):
        return R.known(next((s["session"] for s in self.audit_started if s["socket"] == socket), None)) if socket in (
            "[ap:FINDER]", "[ap:RULER]") else super().find_session(socket)

    def finder_ready(self):
        """This fixture finder's own completion condition (the production note scraper is retired)."""
        return ("## Findings" in self.finder_note and "## Coverage" in self.finder_note
                and "## PARTIAL" not in self.finder_note)

    def commit_audit(self, role):
        """The auditor's committed return: finder-complete or the typed verdict plus Work Order rows."""
        run = R.RelayRun(self.series)
        try:
            view = run.read()
            audit_id = (view["audit_progress"].get(role) or {}).get("id") or role
            if role == "finder":
                try:
                    self.read("[ap:FINDER]")
                except Exception:
                    return
                if self.finder_ready():
                    run.writer.complete_finder(run.series, audit_id)
            elif self.verdict in ("GO", "AMEND", "NO-GO"):
                items = ([{"item_id": "WO-1", "severity": "high", "summary": "First concrete repair"},
                          {"item_id": "WO-2", "severity": "medium", "summary": "Second concrete repair"}]
                         if self.verdict == "AMEND" else [])
                run.writer.record_audit_verdict(run.series, audit_id, verdict=self.verdict,
                                                confidence="medium", work_order_items=items,
                                                verdict_ap=getattr(self, "verdict_ap", "[ap:VERDICT]"))
        finally:
            run.close()

    def wait_leg(self, sid):
        if not sid.startswith("audit_"):
            return super().wait_leg(sid)
        role = sid.removeprefix("audit_")
        self.audit_waited.append(role)
        if self.on_audit_wait:
            self.on_audit_wait(role)
        codes = self.audit_codes.get(role, [])
        if codes:
            code = codes.pop(0)
            if code:
                return code, "Audit observation"
        self.running.discard(sid)
        if role == "finder":
            self.notes["[ap:FINDER]"] += "\n" + self.finder_note
        else:
            name = f"⚖️ {self.verdict} · Unit @head · model · phase · ↑2 ↓0 · conf: med · halt: —"
            self.child_rows["[ap:AUDIT]"] = [r for r in self.child_rows["[ap:AUDIT]"] if r["uuid"] != "[ap:VERDICT]"]
            self.child_rows["[ap:AUDIT]"].append({"uuid": "[ap:VERDICT]", "name": name})
            self.child_rows["[ap:VERDICT]"] = [{"uuid": "[ap:ORDER]", "name": "WorkOrder"}] if self.verdict == "AMEND" else []
            self.notes["[ap:ORDER]"] = "1. First concrete repair\n2. Second concrete repair\n"
        self.commit_audit(role)
        return 0, "Audit done"


def audit_args(*flags):
    return R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
        "--agent", "cheap-one,cheap-two", "--audit", "[ap:AUDIT]", "--finder-agent", "finder",
        "--adjudicator-agent", "ruler", "--foreground", "--records", "legacy", *flags])


def test_rsm02_cli_accepts_exact_quick_twin_and_reports_cast_refusal(resume_store, process_fixture, monkeypatch, capsys):
    from dataclasses import replace
    import agent_catalog
    import oc_backend
    import oc_seat

    base = agent_catalog.require_agent("opus55-max")
    agents = {
        name: replace(base, name=name, effort=level, model_ref=f"{base.model}#{level}")
        for name, level in (("opus55-max", "max"), ("quick-opus55-max", "max"),
                            ("opus55-other", "max"), ("quick-opus55-other", "xhigh"))
    }
    monkeypatch.setattr(agent_catalog, "get_agent", lambda name: agents.get(name))
    monkeypatch.setattr(oc_seat, "REPO", process_fixture)
    monkeypatch.setenv("OC_CLAUDE_BACKEND", "claude")
    monkeypatch.setattr(oc_seat, "compose_quick_prompt", lambda agent: None)
    monkeypatch.setattr(oc_seat.oc_claude, "connect", lambda: None)
    monkeypatch.setattr(oc_backend, "quota_guard", lambda *args, **kwargs: None)
    runtime = AuditRuntime()
    validate = R.Runtime().validate_agent
    runtime.validate_agent = lambda agent: validate(agent) if agent not in {"cheap", "finder"} else None
    monkeypatch.setattr(R, "Runtime", lambda: runtime)
    options = ["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]", "--agent", "cheap",
               "--audit", "[ap:AUDIT]", "--finder-agent", "finder", "--adjudicator-agent"]
    assert R.main([*options, "opus55-other"]) == 1
    assert not resume_store.exists()
    error = capsys.readouterr().err
    assert "opus55-other" in error and "require a quick-* agent" in error
    assert R.main([*options, "opus55-max"]) == 0
    assert resume_store.read()["cast"]["adjudicator"] == "quick-opus55-max"
    for command in ("seats", "resume"):
        assert R.main([command, "--series", "[ap:SERIES]", "--adjudicator-agent", "opus55-max"]) == 0
        assert resume_store.read()["cast"]["adjudicator"] == "quick-opus55-max"


def test_r3_audit_replaces_only_all_three_tokens_then_finder_and_adjudicator_without_socket_landed(process_fixture, monkeypatch):
    import oc_socket_wait
    runtime = AuditRuntime(verdict="AMEND")
    originals = {handle: runtime.notes[handle] for handle in ("[ap:FINDER]", "[ap:RULER]")}
    def audit_only(role):
        monkeypatch.setattr(oc_socket_wait, "landed", lambda *a: pytest.fail("An audit used the leg marker reader"))
    runtime.on_audit_wait = audit_only
    assert R.start(audit_args(), runtime=runtime) == 0
    state = relay_read()
    assert [s["role"] for s in runtime.audit_started] == ["finder", "adjudicator"]
    assert len(runtime.slot_edits) == 2
    for handle, original in originals.items():
        expected = original
        for token, value in zip(R.AUDIT_TOKENS, (state["base"], state["head"], state["prescreen"])):
            expected = expected.replace(token, value)
        assert runtime.notes[handle].startswith(expected)
        assert "‹relay:other›" in runtime.notes[handle] and not any(token in runtime.notes[handle] for token in R.AUDIT_TOKENS)
    assert state["audit"] == {"verdict": "AMEND", "confidence": "medium", "work_order_items": 2, "socket": "[ap:VERDICT]"}
    report = yaml.safe_load(R.yaml_fences(runtime.captures[-1][2])[0].body)["series_report"]
    assert report["audit"] == state["audit"] and report["cast"]["finder"] == "finder"
    assert report["prescreen"] == state["prescreen"] and report["clean"] is True
    assert state["outcome"]["reason"] == "series_done"


@pytest.mark.parametrize("missing_role", ["finder", "adjudicator"])
def test_r3_missing_slot_at_series_end_starts_no_auditor(process_fixture, missing_role):
    runtime = AuditRuntime()
    handle = "[ap:FINDER]" if missing_role == "finder" else "[ap:RULER]"
    runtime.on_wait = lambda: runtime.notes.update({handle: runtime.notes[handle].replace("‹relay:head›", "")})
    assert R.start(audit_args(), runtime=runtime) == 3
    assert not runtime.audit_started and not runtime.slot_edits
    assert relay_read()["outcome"]["reason"] == "check_failed: audit_slots"


@pytest.mark.parametrize("note", ["## Findings\nOnly findings\n", "## Coverage\nOnly coverage\n",
                                   "## Findings\nList\n## Coverage\nScope\n## PARTIAL\n",
                                   "## Findings\nList\n## PARTIAL\n## Coverage\nScope\n"])
def test_r3_incomplete_findings_never_start_adjudicator(process_fixture, note):
    runtime = AuditRuntime(finder_note=note)
    assert R.start(audit_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "check_failed: audit_partial"
    assert [s["role"] for s in runtime.audit_started] == ["finder"]


@pytest.mark.parametrize("partial_role", ["finder", "adjudicator"])
def test_r3_resume_continues_partial_audit_without_restarting_a_completed_finder(process_fixture, monkeypatch, partial_role):
    runtime = AuditRuntime(finder_note="## Findings\n## Coverage\n## PARTIAL\n" if partial_role == "finder" else
                            "## Findings\n## Coverage\n", verdict="PARTIAL" if partial_role == "adjudicator" else "GO")
    assert R.start(audit_args(), runtime=runtime) == 3
    store = relay()
    assert store.read()["outcome"]["reason"] == "check_failed: audit_partial"
    # The Conductor resumes the same seat in place; no new relay start.
    runtime.notes["[ap:FINDER]"] = runtime.notes["[ap:FINDER]"].replace("## PARTIAL\n", "")
    runtime.finder_note, runtime.verdict = "## Findings\n## Coverage\n", "GO"
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime) == 0
    assert R.owner(store, runtime=runtime) == 0
    assert [s["role"] for s in runtime.audit_started] == ["finder", "adjudicator"]
    assert len(runtime.started) == 1 and len(runtime.slot_edits) == 2
    assert runtime.audit_waited.count("finder") == (2 if partial_role == "finder" else 1)
    assert store.read()["audit"]["verdict"] == "GO"


def test_r3_audit_native_rows_and_current_seats_at_each_start(process_fixture, monkeypatch):
    import oc_seat
    rows = []
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: rows.append(kw) or "fixture")
    for role in ("finder", "adjudicator"):
        R.Runtime().start_leg("agent", "[ap:AUDIT]", "[ap:PROG]", role)
    assert [r["row"] for r in rows] == ["AUDIT_IMPL.findings", "AUDIT_IMPL.adjudicator"]
    assert all(r["launcher"] == "oc_relay" for r in rows)
    runtime = AuditRuntime()
    def change(role):
        if role == "finder":
            R.seats(R.parser().parse_args(["seats", "--series", "[ap:SERIES]", "--adjudicator-agent", "new-ruler"]),
                    runtime=runtime)
    runtime.on_audit_wait = change
    assert R.start(audit_args(), runtime=runtime) == 0
    assert [s["agent"] for s in runtime.audit_started] == ["finder", "new-ruler"]


@pytest.mark.parametrize("code", [4, 5])
def test_r3_audit_wait_uses_row_w_and_never_a_stall_deadline(process_fixture, monkeypatch, code):
    runtime = AuditRuntime()
    runtime.audit_codes["finder"] = [code]
    original = runtime.stall
    runtime.stall = lambda sid, minutes: pytest.fail("An auditor used W2") if sid.startswith("audit_") else original(sid, minutes)
    args = audit_args("--unknown-minutes", "1")
    args.foreground = False
    monkeypatch.setattr(R, "spawn_owner", lambda run: (None, None, None))
    assert R.start(args, runtime=runtime) == 0
    with R.RelayRun("[ap:SERIES]") as run:
        run.writer.open_audit(run.series, audit_id="finder", role="finder", socket_ap="[ap:FINDER]")
        run.writer.update_audit_slot(run.series, "finder", unknown_since=R.time.time() - 120)
        assert R.owner(run, runtime=runtime) == 3
    assert relay_read()["outcome"]["reason"] == "crashed"
    assert [s["role"] for s in runtime.audit_started] == ["finder"]


def test_r3_audit_unknown_and_still_running_wait_again_and_refusal_has_no_fallback(process_fixture):
    runtime = AuditRuntime()
    runtime.audit_codes["finder"] = [5, 2, 0]
    assert R.start(audit_args(), runtime=runtime) == 0
    assert runtime.audit_waited.count("finder") == 3
    store = relay()
    store.reset()
    runtime = AuditRuntime()
    native, starts = runtime.start_leg, []
    def start(agent, socket, program, role):
        if role == "finder":
            starts.append(agent)
            raise SystemExit(6)
        return native(agent, socket, program, role)
    runtime.start_leg = start
    assert R.start(audit_args(), runtime=runtime) == 3
    assert store.read()["outcome"]["reason"] == "start_refused" and starts == ["finder"]


def test_r3_verdict_can_reference_adjudicator_socket_without_reading_its_title(process_fixture):
    runtime = AuditRuntime(verdict="AMEND")
    runtime.verdict_ap = "[ap:RULER]"
    native = runtime.wait_leg
    def wait(sid):
        result = native(sid)
        if sid == "audit_adjudicator":
            runtime.child_rows["[ap:AUDIT]"] = [
                {"uuid": row["uuid"], "name": "⚖️ GO · own socket · conf: high"} if row["uuid"] == "[ap:RULER]" else row
                for row in runtime.child_rows["[ap:AUDIT]"] if row["uuid"] != "[ap:VERDICT]"]
        return result
    runtime.wait_leg = wait
    assert R.start(audit_args(), runtime=runtime) == 0
    assert relay_read()["audit"]["socket"] == "[ap:RULER]"
    assert relay_read()["audit"]["verdict"] == "AMEND"


def test_r3_cap_runs_prescreen_and_pair_after_counting_stepup_legs(process_fixture):
    runtime = AuditRuntime()
    runtime.landings = [addendum(step_up="P2"), addendum(pieces_done=["P2"])]
    assert R.start(audit_args("--legs", "2", "--step-up-agent", "strong"), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "cap_reached" and state["clean"] is False
    assert len(state["legs"]) == 2 and state["legs"][1]["header"]["role"] == "step-up implementer"
    assert [s["role"] for s in runtime.audit_started] == ["finder", "adjudicator"]
    assert runtime.captures[-2][1].startswith("🔬") and runtime.captures[-1][1].endswith("cap_reached")


@pytest.mark.parametrize("unclean", [False, True])
def test_r3_lump_first_defers_only_a_clean_series(process_fixture, unclean):
    runtime = AuditRuntime()
    if unclean:
        runtime.landings[0]["confidence"] = "low"
    assert R.start(audit_args("--lump", "first"), runtime=runtime) == 0
    state = relay_read()
    assert state["clean"] is not unclean
    assert state["audit"]["verdict"] == ("GO" if unclean else "deferred")
    assert len(runtime.audit_started) == (2 if unclean else 0)
    assert state["prescreen"] and state["outcome"]["reason"] == "series_done"


def test_r3_clean_has_no_silent_unknown_or_red_and_na_is_not_a_flag(process_fixture):
    runtime = AuditRuntime()
    state = R.validate_start(audit_args(), runtime)
    screen = fake_prescreen(state, runtime)
    assert R.series_clean(state, screen) is True
    screen["sections"]["optional"] = {"status": "n/a", "detail": "No receipt is written"}
    assert R.series_clean(state, screen) is True
    screen["sections"]["optional"] = {"status": "unknown", "detail": "A read failed"}
    assert R.series_clean(state, screen) is False
    screen["sections"].pop("optional")
    screen["sections"]["done_when_trace"]["items"][0]["result"] = "red"
    assert R.series_clean(state, screen) is False
    screen["sections"]["done_when_trace"]["items"][0]["result"] = "green"
    for field, value in (("flags", [{"id": "C10", "status": "flag"}]), ("stops", [{"reason": "blocked"}])):
        changed = {**state, field: value}
        assert R.series_clean(changed, screen) is False
    state["legs"][0]["addendum"] = addendum(confidence="low")
    assert R.series_clean(state, screen) is False


def test_r3_interim_wait_returns_audit_running_once_while_owner_continues_then_final(process_fixture, capsys):
    runtime = AuditRuntime()
    returns = []
    args = R.parser().parse_args(["wait", "--series", "[ap:SERIES]", "--max", "0"])
    def wait(role):
        if role == "finder":
            returns.append(R.wait(args))
            assert capsys.readouterr().out.startswith("audit_running:")
            returns.append(R.wait(args))
            still_out = capsys.readouterr().out
            assert "Still running:" in still_out and "🛎️ Re-arm that wait in bg (" in still_out
    runtime.on_audit_wait = wait
    assert R.start(audit_args("--overlap"), runtime=runtime) == 0
    capsys.readouterr()
    assert returns == [0, 2]
    assert R.wait(args) == 0 and capsys.readouterr().out.startswith("series_done:")
    state = relay_read()
    assert state["interim_return"]["consumed"] is True
    reports = [yaml.safe_load(R.yaml_fences(note)[0].body)["series_report"]
               for _, name, note in runtime.captures if name.startswith("📊")]
    assert [r["audit"]["verdict"] for r in reports] == ["running", "GO"]
    assert reports[0]["clean"] is True


def test_r3_an_uncollected_interim_return_is_consumed_once_even_after_final_publication(process_fixture, capsys):
    runtime = AuditRuntime()
    assert R.start(audit_args("--overlap"), runtime=runtime) == 0
    capsys.readouterr()
    args = R.parser().parse_args(["wait", "--series", "[ap:SERIES]", "--max", "0"])
    assert R.wait(args) == 0 and capsys.readouterr().out.startswith("audit_running:")
    assert R.wait(args) == 0 and capsys.readouterr().out.startswith("series_done:")


@pytest.mark.parametrize("cause", ["low", "unknown", "red"])
def test_r3_unclean_overlap_has_no_interim_report_or_return(process_fixture, monkeypatch, cause):
    runtime = AuditRuntime()
    if cause == "low":
        runtime.landings[0]["confidence"] = "low"
    else:
        def screen(state, runtime, **kw):
            result = fake_prescreen(state, runtime, **kw)
            if cause == "red":
                result["sections"]["done_when_trace"]["items"][0]["result"] = "red"
            else:
                result["sections"]["process"] = {"status": "unknown", "detail": "A read failed"}
            return result
        monkeypatch.setattr(R, "build_prescreen", screen)
    assert R.start(audit_args("--overlap"), runtime=runtime) == 0
    state = relay_read()
    assert state["clean"] is False and "interim_return" not in state
    assert len([name for _, name, _ in runtime.captures if name.startswith("📊")]) == 1


def test_r3_deferred_audit_resume_runs_its_pair_and_appends_one_exact_supersession_line(process_fixture, monkeypatch):
    runtime = AuditRuntime()
    assert R.start(audit_args("--lump", "first"), runtime=runtime) == 0
    store = relay()
    first = store.read()
    earlier, original = first["report"], runtime.notes[first["report"]]
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    args = R.parser().parse_args(["resume", "--series", "[ap:SERIES]", "--audit-deferred",
                                  "--finder-agent", "new-finder", "--adjudicator-agent", "new-ruler"])
    native_read = runtime.read

    def read(handle):
        assert handle != "[ap:SPROMP]", "A deferred pair does not refresh or validate the working plan"
        return native_read(handle)

    runtime.read = read
    assert R.resume(args, runtime=runtime) == 0
    assert R.owner(store, runtime=runtime) == 0
    final = store.read()
    assert final["audit"]["verdict"] == "GO" and final["report"] != earlier
    assert [s["agent"] for s in runtime.audit_started] == ["new-finder", "new-ruler"]
    line = f"Superseded by {final['report']}"
    assert runtime.notes[earlier] == original + "\n\n" + line
    assert len(runtime.started) == 1
    # Recovery of the publication is idempotent even after the append succeeded.
    R.complete_report_links(store, runtime, final["report"])
    assert runtime.notes[earlier].splitlines().count(line) == 1
    R.complete_report_links(store, runtime, "[ap:OTHER]")
    assert runtime.notes[earlier] == original + "\n\n" + line
    with pytest.raises(R.FormError, match="deferred"):
        R.resume(args, runtime=runtime)


def second_series_runtime(runtime):
    runtime.series = "[ap:SECOND]"
    runtime.notes["[ap:SECOND]"] = runtime.notes.pop("[ap:SERIES]")
    runtime.child_rows["[ap:SECOND]"] = runtime.child_rows.pop("[ap:SERIES]")
    h = R.parse_leg_header(runtime.notes["[ap:FIRSTL]"])["series_leg"]
    h["series"] = 2
    runtime.notes["[ap:FIRSTL]"] = R.leg_note(h, [])
    return runtime


def test_r3_lumped_second_covers_both_records_from_first_base_and_settles_the_first_deferral(process_fixture, capsys):
    first_runtime = AuditRuntime()
    first_runtime.landings[0]["new_facts"] = ["The first series boundary is stable"]
    assert R.start(audit_args("--lump", "first"), runtime=first_runtime) == 0
    first_store = relay()
    first_store.set_base("first-base")
    earlier = first_store.read()["report"]
    original = first_runtime.notes[earlier]
    runtime = second_series_runtime(AuditRuntime())
    runtime.landings[0]["new_facts"] = ["The second series boundary is stable"]
    args = audit_args("--lump-with", "[ap:SERIES]")
    args.series = "[ap:SECOND]"
    assert R.start(args, runtime=runtime) == 0
    second = relay_read("[ap:SECOND]")
    assert second["prescreen_run"]["base"] == "first-base"
    assert "first-base" in runtime.notes["[ap:FINDER]"]
    report = yaml.safe_load(R.yaml_fences(runtime.notes[second["report"]])[0].body)["series_report"]
    assert report["series"]["base"] == "first-base" and report["series"]["lumped_with"] == "[ap:SERIES]"
    assert [leg["series"] for leg in report["legs"]] == ["[ap:SERIES]", "[ap:SECOND]"]
    assert len(report["pieces"]) == 6
    assert [j["new_facts"][0] for j in report["judgment"]] == [
        "The first series boundary is stable", "The second series boundary is stable"]
    covered = first_store.read()
    assert covered["audit"]["verdict"] == "GO"
    assert covered["audit"]["covered_by"] == {"series": "[ap:SECOND]", "report": second["report"]}
    assert first_runtime.notes[earlier] == original  # No write in the first report.
    capsys.readouterr()
    assert R.wait(R.parser().parse_args(["wait", "--series", "[ap:SERIES]", "--max", "0"])) == 0
    assert "Audit covered by [ap:SECOND]" in capsys.readouterr().out
    R.status(R.parser().parse_args(["status", "--series", "[ap:SERIES]", "--json"]))
    assert json.loads(capsys.readouterr().out)["audit"]["covered_by"]["report"] == second["report"]
    with pytest.raises(R.FormError, match="deferred"):
        R.validate_start(args, second_series_runtime(AuditRuntime()))


def test_r3_lumped_real_prescreen_restores_both_series_tests_and_lists_both_traces(relay_git):
    root, git, commit = relay_git
    commit("scripts/test_one.py", "def test_one():\n    assert 1\n")
    base = commit("scripts/test_two.py", "def test_two():\n    assert 2\n")
    first_head = commit("scripts/test_one.py", "def test_one():\n    assert 3\n")
    second_head = commit("scripts/test_two.py", "def test_two():\n    assert 4\n")
    one, two = plan(piece()), plan(piece("P2"))
    for value in (one, two):
        value["pieces"][0]["tests"] = []
        value["pieces"][0]["done_when"] = [{"id": value["pieces"][0]["id"] + ".1", "kind": "review", "text": "Review this piece"}]
    first = screen_state(root, base, first_head, one)
    second = screen_state(root, first_head, second_head, two)
    first["series"] = "[ap:FIRST]"
    result = R.build_prescreen(second, ScreenRuntime(), records=[first, second], base=base)
    blind = R.Path(result["paths"]["blind_worktree"])
    assert (blind / "scripts/test_one.py").read_text().endswith("assert 1\n")
    assert (blind / "scripts/test_two.py").read_text().endswith("assert 2\n")
    assert [r["series"] for r in result["sections"]["done_when_trace"]["items"]] == ["[ap:FIRST]", "[ap:SERIES]"]
    assert {r["path"] for r in result["sections"]["test_integrity"]["changes"]} == {
        "scripts/test_one.py", "scripts/test_two.py"}


def test_r3_base_test_node_ids_must_exist_at_the_base_not_just_the_file(relay_git):
    root, git, commit = relay_git
    base = commit("scripts/test_one.py", "def test_old():\n    assert 1\n")
    head = commit("scripts/test_one.py", "def test_old():\n    assert 1\ndef test_new():\n    assert 2\n")
    facts = R.git_facts(root, base, head=head, prescreen=True, test_paths=["scripts/test_*.py"],
                        base_tests=["scripts/test_one.py::test_old", "scripts/test_one.py::test_new"])
    assert facts.value["base_tests"] == ["scripts/test_one.py::test_old"]


def test_r3_uncommitted_finder_completion_never_advances_to_the_adjudicator(process_fixture):
    """A finder-complete that could not be committed is partial; no note prose stands in for it."""
    runtime = AuditRuntime()
    native = runtime.read
    def read(handle):
        if handle == "[ap:FINDER]" and "finder" in runtime.audit_waited:
            raise OSError("The note is unavailable")
        return native(handle)
    runtime.read = read
    assert R.start(audit_args(), runtime=runtime) == 3
    state = relay_read()
    assert state["outcome"]["reason"] == "check_failed: audit_partial"
    assert [s["role"] for s in runtime.audit_started] == ["finder"]


def test_r3_a_slot_lost_during_the_native_edit_starts_no_auditor(process_fixture):
    runtime = AuditRuntime()
    runtime.replace_slots = lambda *a: False
    assert R.start(audit_args(), runtime=runtime) == 3
    assert relay_read()["outcome"]["reason"] == "check_failed: audit_slots"
    assert not runtime.audit_started


@pytest.mark.parametrize("matched", [True, False])
def test_r3_native_slot_edit_is_only_three_replace_all_entries_and_checks_its_match_ledger(monkeypatch, matched):
    import oc_common
    seen = []
    class Workflowy:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            pass
        async def call(self, family, verb, params):
            seen.append((family, verb, params))
            return {"success": True, "edit_results": [{"matched": True}, {"matched": matched}, {"matched": True}]}
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", Workflowy)
    replacements = dict(zip(R.AUDIT_TOKENS, ("base", "head", "[ap:SCREEN]")))
    assert R.Runtime().replace_slots("[ap:FINDER]", replacements) is matched
    assert seen == [("node", "edit", {"node_handle": "[ap:FINDER]", "diff": "none",
        "note_edits": [{"search": token, "replace": value, "replace_all": True} for token, value in replacements.items()]})]


@pytest.mark.parametrize("row,mutate,status,action,reason", [
    ("F", lambda c: setattr(c, "facts_builder", lambda inner: setattr(
        inner, "ledger", R.Evidence("unknown", detail="The refresh failed"))), "unknown", "continue", ""),
    ("C2", lambda c: c.ledger.value.update(tools=[tool("rm -rf /outside")]), "stop", "stop", "check_failed: destructive"),
    ("C4", lambda c: (setattr(c, "acceptance", R.known({"acceptance.py": {"sha256": "base", "commit": "base"}})),
                      c.git.value.update(acceptance={"acceptance.py": "changed"})), "back", "back", "check_failed: acceptance"),
    ("C7", lambda c: c.ledger.value.update(tools=[]), "back", "back", "check_failed: not_run"),
    ("C8", lambda c: setattr(c, "claim_runner", lambda item, git: R.known({
        "run": item["run"], "exit": 1, "stdout": "", "stderr": ""})), "back", "back", "check_failed: claim"),
    ("C9", lambda c: c.ledger.value.update(tools=[tool("unnamed red", kind="tests", code=1)]),
     "back", "back", "check_failed: unnamed_red"),
    ("C10", lambda c: c.git.value.update(integrity=[{
        "path": "scripts/test_x.py", "status": "available", "findings": ["Fewer assertions"]}]), "flag", "continue", ""),
    ("C11", lambda c: c.plan["pieces"][0]["size"].update(calls=0), "flag", "continue", ""),
    ("C14", lambda c: setattr(c, "handup", R.known(addendum(confidence="low"))), "flag", "continue", ""),
    ("C15", lambda c: setattr(c, "handup", R.known(addendum(confidence="medium",
                                                           departures=["S2: used the alternative"]))),
     "flag", "continue", ""),
])
def test_r3_remaining_rows_table_driven_trigger_action_and_reason(row, mutate, status, action, reason):
    """Together with the R1 stopping-row table, this covers every fixed row."""
    ctx = ledger_context()
    mutate(ctx)
    result = R.landing_check(ctx)
    checked = next(check for check in result["checks"] if check["id"] == row)
    assert checked["status"] == status
    assert (result["action"], result["reason"]) == (action, reason)
    if status in ("flag", "unknown"):
        assert row in {check["id"] for check in result["flags"]}


@pytest.mark.parametrize("corrected", [False, True])
def test_r3_frontier_claim_backs_then_stops_or_starts_the_frontier_after_correction(process_fixture, corrected):
    class Claims(FakeRuntime):
        def __init__(self):
            super().__init__(pieces=[piece(), piece("P2", risk="high", route="frontier"), piece("P3")],
                landings=[addendum(pieces_done=["P1", "P2"]), addendum(pieces_done=["P2"]),
                          addendum(landing="done", pieces_done=["P3"])])
            self.back_sends = []
        def resume_leg(self, leg, message, on_scope, on_observation, stall_minutes):
            self.back_sends.append(message)
            on_scope({"backend": "opencode", "after": 1})
            return {"code": 2, "text": "The same leg is correcting its claim", "guard_refused": False}
        def wait_back(self, sid, scope):
            old = R.parse_addendum(self.notes["[ap:FIRSTL]"])[1]
            value = addendum() if corrected else addendum(pieces_done=["P1", "P2"])
            self.submit(sid, value)
            self.notes["[ap:FIRSTL]"] = self.notes["[ap:FIRSTL]"].replace(old, fenced({"addendum": value}), 1)
            return 0, "The same leg landed"
    runtime = Claims()
    assert R.start(start_args("--implementer-agent", "frontier"), runtime=runtime) == (0 if corrected else 3)
    assert len(runtime.back_sends) == 1
    assert runtime.back_sends[0].startswith("BACK from the relay\nL2: Claim only your header's pieces")
    state = relay_read()
    if corrected:
        assert [s["agent"] for s in runtime.started] == ["cheap-one", "frontier", "cheap-one"]
        assert state["legs"][1]["header"]["pieces"] == ["P2"]
    else:
        assert state["outcome"]["reason"] == "check_failed: addendum"
        assert "failed again" in state["outcome"]["detail"] and len(runtime.started) == 1


def test_r3_failed_ledger_read_flags_every_reached_ledger_row_not_a_silent_pass():
    ctx = ledger_context()
    ctx.ledger = R.Evidence("unknown", detail="The refreshed ledger could not be read")
    result = R.landing_check(ctx)
    flags = {check["id"]: check for check in result["flags"]}
    assert {"C2", "C7", "C9", "C11"} <= flags.keys()
    assert all(flags[row]["status"] == "unknown" for row in ("C2", "C7", "C9", "C11"))
    assert result["action"] == "continue"


def test_r3_audit_start_intent_recovers_after_owner_death_without_another_finder(process_fixture, monkeypatch):
    runtime = AuditRuntime()
    native = runtime.start_leg
    def start(agent, socket, program, role):
        sid = native(agent, socket, program, role)
        if role == "finder":
            raise OwnerDied()
        return sid
    runtime.start_leg = start
    with pytest.raises(OwnerDied):
        R.start(audit_args(), runtime=runtime)
    store = relay()
    assert store.read()["audit_progress"]["finder"]["phase"] == "starting"
    store.release_owner()
    runtime.start_leg = native
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime)
    assert R.owner(store, runtime=runtime) == 0
    assert [s["role"] for s in runtime.audit_started] == ["finder", "adjudicator"]
    assert len(runtime.started) == 1
    assert len([name for _, name, _ in runtime.captures if name.startswith("🔬")]) == 1


def test_r3_cancel_during_finder_allows_it_to_land_but_prevents_another_auditor_start(process_fixture):
    runtime = AuditRuntime()
    runtime.on_audit_wait = lambda role: R.cancel(R.parser().parse_args(["cancel", "--series", "[ap:SERIES]"]))
    assert R.start(audit_args(), runtime=runtime) == 3
    assert relay_read()["outcome"]["reason"] == "cancelled"
    assert [s["role"] for s in runtime.audit_started] == ["finder"]


@pytest.mark.parametrize("failure", ["note", "acknowledgement"])
def test_r3_failed_slot_read_or_edit_receipt_is_unknown_and_never_clean(process_fixture, failure):
    runtime = AuditRuntime()
    native = runtime.read
    def read(handle):
        if handle == "[ap:FINDER]":
            raise OSError("The slot note is unavailable")
        return native(handle)
    if failure == "note":
        runtime.on_wait = lambda: setattr(runtime, "read", read)
    else:
        runtime.replace_slots = lambda *a: (_ for _ in ()).throw(OSError("The edit receipt is unavailable"))
    assert R.start(audit_args(), runtime=runtime) == 1
    state = relay_read()
    assert state["clean"] is False and not runtime.audit_started
    assert any(flag["id"] == "audit_slots" and flag["status"] == "unknown" for flag in state["flags"])


@pytest.mark.parametrize("command", [
    "bash scripts/restart_oc_server.sh --activate",
    "bash -c 'opencode service restart'",
])
def test_r4_c2_shell_command_string_requires_a_c_flag_before_recursing(command):
    result = R.destructive_scan([tool(command)], {"ses_main"}, "/work/tree", "/scratch/program")
    assert result["findings"] and result["unknown"] == []
    segments = list(R.shell_commands(command, "/work/tree"))
    assert segments[0][0] == (
        ["bash", "scripts/restart_oc_server.sh", "--activate"] if "--activate" in command
        else ["opencode", "service", "restart"])


def test_followup_relay_step_down_on_closed_deepseek_pool_moves_by_room(monkeypatch, capsys):
    """[ap:RV65GY] (c): a relay step-down implementer on a closed DeepSeek pool steps off by room through
    oc_seat.worker_seat with one closed_families read and one explanation."""
    import oc_seat
    _store = open_store(None)
    stamp_bookkeeping(_store)  # the company-facing sensitivity read needs the typed program gate
    _store.close()
    import oc_seat_posture as posture
    reads, started = [], []
    ladders = {"helpers": {"preferred": ["ds41go-flash", "ds41ollama-flash", "ds41cmdcode-flash",
                                         "ds41opendesign-flash"]}}
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(posture, "closed_families",
                        lambda p: reads.append(p) or posture.Closure({"go": ["ConductorState [ap:ST]"]}))
    monkeypatch.setattr(posture, "read_bands",
                        lambda: ({"go": "wall", "ollama": "hot", "cmdcode": "cold", "opendesign": "on line"},
                                 "21:00 UTC", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: (ladders, "[ap:UM3CSW]"))
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: started.append(kw) or "ses_relay")

    sid = R.Runtime().start_leg("quick-ds41go-flash", "[ap:SOCKET]", "[ap:PROG]", "step-down implementer")
    assert sid == "ses_relay"
    assert reads == ["[ap:PROG]"]
    assert started == [{"agent": "quick-ds41cmdcode-flash", "socket": "[ap:SOCKET]", "program": "[ap:PROG]",
                        "launcher": "oc_relay", "row": "IMPL.primary"}]
    out = capsys.readouterr().out
    assert "[ap:PROG]'s allocator line closes go (ConductorState [ap:ST])" in out
    assert "quick-ds41cmdcode-flash (cmdcode cold)" in out


def test_followup_relay_step_down_on_open_deepseek_pool_is_unchanged(monkeypatch, capsys):
    import oc_seat
    _store = open_store(None)
    stamp_bookkeeping(_store)  # the company-facing sensitivity read needs the typed program gate
    _store.close()
    import oc_seat_posture as posture
    started = []
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(posture, "closed_families",
                        lambda p: posture.Closure({"claude": ["ConductorState [ap:ST]"]}))
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: started.append(kw) or "ses_relay")

    sid = R.Runtime().start_leg("quick-ds41go-flash", "[ap:SOCKET]", "[ap:PROG]", "step-down implementer")
    assert sid == "ses_relay"
    assert started == [{"agent": "quick-ds41go-flash", "socket": "[ap:SOCKET]", "program": "[ap:PROG]",
                        "launcher": "oc_relay", "row": "IMPL.primary"}]
    assert "this worker starts on" not in capsys.readouterr().out


@pytest.mark.parametrize("closed,bands", [
    (("go", "ollama", "cmdcode", "opendesign"), {"go": "cold", "ollama": "cold", "cmdcode": "cold", "opendesign": "cold"}),
    (("go",), {"go": "wall", "ollama": "wall", "cmdcode": "wall", "opendesign": "wall"}),
])
def test_followup_relay_step_down_with_every_deepseek_pool_closed_refuses(monkeypatch, closed, bands):
    import oc_seat
    _store = open_store(None)
    stamp_bookkeeping(_store)  # the company-facing sensitivity read needs the typed program gate
    _store.close()
    import oc_seat_posture as posture
    started = []
    ladders = {"helpers": {"preferred": ["ds41go-flash", "ds41ollama-flash", "ds41cmdcode-flash",
                                         "ds41opendesign-flash"]}}
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(posture, "closed_families",
                        lambda p: posture.Closure({f: ["ConductorState [ap:ST]"] for f in closed}))
    monkeypatch.setattr(posture, "read_bands", lambda: (bands, "21:00 UTC", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: (ladders, "[ap:UM3CSW]"))
    monkeypatch.setattr(oc_seat, "start_quick", lambda **kw: started.append(kw) or "ses_relay")

    with pytest.raises(SystemExit, match=r"❌ \[ap:PROG\]'s allocator line closes go \(ConductorState \[ap:ST\]\): "
                       r"no DeepSeek pool on the helpers ladder \[ap:UM3CSW\] is open.*nothing started"):
        R.Runtime().start_leg("quick-ds41go-flash", "[ap:SOCKET]", "[ap:PROG]", "step-down implementer")
    assert started == []


@pytest.fixture
def typed_submission_db(tmp_path, monkeypatch):
    """A private Engine store and empty legacy home; never the live migration."""
    from engine.relay.schema import ensure
    from engine.store import Store

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "empty_state"))
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as store:
        ensure(store)
    return path


@pytest.mark.parametrize("command", [
    ["land", "--series", "[ap:CLI801]", "--leg", "1", "--landing", "next",
     "--confidence", "med", "--head", "2" * 40, "--next-step-file", "/missing/next-step"],
    ["piece-check", "submit", "--series", "[ap:CLI801]", "--check-id", "check-1",
     "--verdict", "accept", "--note-file", "/missing/note"],
    ["audit", "finder-complete", "--series", "[ap:CLI801]", "--audit-id", "finder-1"],
    ["audit", "verdict", "--series", "[ap:CLI801]", "--audit-id", "adjudicator-1",
     "--verdict", "GO", "--confidence", "high", "--work-order-json", "/missing/work-order"],
])
def test_t3_structured_submission_migration_gate_precedes_payload_reads(
        typed_submission_db, command, capsys):
    from engine.store import Store

    assert R.main([*command, "--json"]) == 75
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and answer["error"]["code"] == "relay_migration_pending"
    with Store.reader(typed_submission_db) as store:
        assert not store.read("SELECT * FROM relay_series")
    assert not (typed_submission_db.parent / "empty_state" / "opencode-companion" / "relay").exists()


def test_t3_structured_handup_refs_nullable_scratch_and_exact_text(typed_submission_db, tmp_path, capsys):
    from engine.relay.migrate import migrate
    from engine.relay.store import RelayStore
    from engine.store import Store

    with Store.open(typed_submission_db) as store:
        migrate(store, relay_dir=tmp_path / "empty_legacy", apply=True)
        writer = RelayStore(store)
        writer.create_series(
            "[ap:CLI801]", program_ap="[ap:PRG801]", standing_prompt_ap="[ap:PRM801]",
            standing_prompt_sha256="a" * 64, worktree_path=str(tmp_path / "wt"), scratch_path=None,
            branch="feat/cli", base_sha="1" * 40, head_sha="1" * 40,
            pieces=[{"piece_id": "P1", "risk": "low", "route": None}])
        writer.open_leg(
            "[ap:CLI801]", leg_num=1, role="STEP_DOWN_IMPLEMENTER", socket_ap="[ap:SCK801]",
            session_id="ses_cli", own_sessions=["ses_previous"], agent="fixture", base_sha="1" * 40)
    next_step = tmp_path / "next-step.txt"
    next_step.write_bytes(b"Run the next piece.\r\nKeep this final newline.\r\n")
    assert R.main([
        "land", "--series", "[ap:CLI801]", "--leg", "1", "--landing", "next",
        "--confidence", "med", "--head", "2" * 40, "--pieces-done", "P1",
        "--stale-line", "S4=Review this standing line", "--departure", "P1=Used the other adapter",
        "--next-step-file", str(next_step), "--json",
    ]) == 0
    answer = json.loads(capsys.readouterr().out)
    row = answer["data"]
    assert answer["ok"] is True and row["confidence"] == "medium"
    assert row["base_sha"] == "1" * 40 and row["head_sha"] == "2" * 40
    assert json.loads(row["pieces_done_json"]) == ["P1"]
    assert row["next_step"].encode() == next_step.read_bytes()
    with Store.reader(typed_submission_db) as store:
        refs = [dict(row) for row in store.read(
            "SELECT ref_kind, line_id, piece_id, detail FROM relay_leg_refs ORDER BY seq")]
        assert refs == [
            {"ref_kind": "stale_line", "line_id": "S4", "piece_id": None, "detail": "Review this standing line"},
            {"ref_kind": "departure", "line_id": None, "piece_id": "P1", "detail": "Used the other adapter"},
        ]
        assert store.read("SELECT scratch_path FROM relay_series")[0][0] is None
        assert store.read("SELECT route FROM relay_pieces")[0][0] is None
        assert store.read("SELECT role FROM relay_legs")[0][0] == "step_down_implementer"
    assert not (tmp_path / "empty_state" / "opencode-companion" / "relay").exists()


def test_t3_migrate_cli_empty_isolated_home_supports_apply_and_verify(typed_submission_db, capsys):
    from engine.relay.store import RelayStore
    from engine.store import Store

    assert R.main(["migrate", "--dry-run", "--json"]) == 0
    dry = json.loads(capsys.readouterr().out)["data"]
    assert dry["applied"] is False and dry["series_count"] == 0 and dry["migrated"] is False
    with Store.reader(typed_submission_db) as store:
        assert RelayStore.is_migrated(store) is False
    assert R.main(["migrate", "--apply", "--verify", "--json"]) == 0
    applied = json.loads(capsys.readouterr().out)["data"]
    assert applied["applied"] is True and applied["series_count"] == 0
    assert R.main(["migrate", "--verify", "--json"]) == 0
    verified = json.loads(capsys.readouterr().out)["data"]
    assert verified["applied"] is False and verified["migrated"] is True
    assert not (typed_submission_db.parent / "empty_state" / "opencode-companion" / "relay").exists()
