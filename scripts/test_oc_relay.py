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


TITLE = "⚖️ RESULT · Unit · Leg 1 · continues · @abcdef1 (base abcdef0) · contract [ap:SPEC] · 1/0/0"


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
        spills={}, pending={}, legs_used=1, leg_cap=4, **changes)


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
    ("L2", lambda c: setattr(c, "note", R.known("## Result\nNo addendum")), "not_built: BACK"),
    ("C1", lambda c: setattr(c, "prompt", R.known("Changed")), "check_failed: prompt_changed"),
    ("C3", lambda c: setattr(c, "note", R.known(result_note(confidence="medium", departures=["S1: changed"]))),
     "check_failed: binding"),
    ("C3a", lambda c: setattr(c, "note", R.known(result_note(stale=["S1: out of date"]))), "stale_binding"),
    ("C5", lambda c: c.git.value.update(head=None), "not_built: BACK"),
    ("C6", lambda c: c.git.value.update(files=["outside/seam.py"]), "not_built: BACK"),
    ("C12", lambda c: setattr(c, "note", R.known(result_note(step_up="P2"))), "not_built: STEP-UP"),
    ("C13", lambda c: setattr(c, "note", R.known(result_note(landing="blocked", pieces_done=[],
        piece_open="P1: decision needed", confidence="low"))), "low_confidence"),
    ("C16", lambda c: setattr(c, "note", R.known(result_note(landing="continues", pieces_done=[],
        piece_open="P1: halfway"))), "spill_limit"),
    ("C17", lambda c: setattr(c, "legs_used", 4), "not_built: prescreen and audit pair"),
])
def test_r1_stopping_rows_in_table_order(row, change, reason):
    ctx = landing()
    if row == "C16":
        ctx.spills = {"P1": 1}
    change(ctx)
    result = R.landing_check(ctx)
    assert result["action"] == "stop" and result["reason"] == reason
    # STEP-UP is deferred until C17 has had the last word.
    assert result["checks"][-1]["id"] == ("C17" if row == "C12" else row)


def test_r2_rows_are_explicit_named_slots_never_silent_passes():
    result = R.landing_check(landing())
    assert result["action"] == "continue"
    assert [c["id"] for c in result["checks"]] == [
        "W", "W2", "L1", "L2", "F", "C1", "C2", "C3", "C3a", "C4", "C5", "C6",
        "C7", "C8", "C9", "C10", "C11", "C12", "C13", "C14", "C15", "C16", "C17"]
    assert {c["id"] for c in result["checks"] if c["status"] == "not_built"} == {
        "F", "C2", "C4", "C7", "C8", "C9", "C10", "C11"}


def test_na_and_unknown_never_pass_and_only_unknown_flags():
    ctx = landing()
    ctx.git = R.Evidence("n/a", detail="No git input by construction")
    result = R.landing_check(ctx)
    assert not result["flags"]
    assert all(c["status"] == "n/a" for c in result["checks"] if c["id"] in ("C5", "C6"))
    ctx.git = R.Evidence("unknown", detail="Git read failed")
    result = R.landing_check(ctx)
    assert {c["id"] for c in result["flags"]} == {"C5", "C6"}
    assert result["action"] == "continue"


def test_flags_accumulate_first_stop_ends_and_cap_wins_over_stepup():
    ctx = landing(addendum(confidence="low", departures=["S2: used a different helper"],
                          step_up="P2", pieces_done=["P1"]))
    ctx.legs_used = 4
    result = R.landing_check(ctx)
    assert result["reason"] == "not_built: prescreen and audit pair"
    assert [c["id"] for c in result["flags"]] == ["C14", "C15"]
    assert result["step_up"]["piece"] == "P2"
    ctx.prompt = R.known("Changed standing prompt")
    result = R.landing_check(ctx)
    assert result["reason"] == "check_failed: prompt_changed" and result["checks"][-1]["id"] == "C1"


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
    ctx = landing()
    ctx.title = R.known("⏳ Unit · S1 Leg 1")
    assert R.landing_check(ctx)["reason"] == "not_built: BACK"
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
    ctx.note = R.known(result_note(landing="blocked", pieces_done=[], piece_open="P1: stopped"))
    assert R.landing_check(ctx)["checks"][-1]["id"] == "C13"  # blocked, not git


def test_c6_declared_scope_flags_undeclared_backs_and_future_handup_is_not_a_write_grant():
    value = addendum(confidence="medium", departures=["outside/seam.py: declared deviation"])
    ctx = landing(value)
    ctx.git.value["files"] = ["outside/seam.py"]
    result = R.landing_check(ctx)
    assert [c["id"] for c in result["flags"]] == ["C6", "C15"]
    ctx.note = R.known(result_note(step_up="P2"))
    ctx.plan["pieces"][1]["touches"] = ["outside/seam.py"]
    result = R.landing_check(ctx)
    assert result["reason"] == "not_built: BACK" and result["checks"][-1]["id"] == "C6"
    ctx.plan["series"]["allowed_paths"] = ["outside/*.py"]
    assert R.landing_check(ctx)["reason"] == "not_built: STEP-UP"
    ctx.git.value["files"] = ["src/x.py", "scripts/test_new.py"]
    assert R.row_c6(ctx).status == "pass"


def test_c12_pending_handup_and_c13_blocked_pending_decision():
    pieces = [piece(), piece("P2"), piece("P3", after=["P2"])]
    ctx = landing(addendum(step_up="P3"), pieces=pieces)
    result = R.landing_check(ctx)
    pending = next(c for c in result["checks"] if c["id"] == "C12")
    assert pending["status"] == "pending" and pending["data"]["piece"] == "P3"
    assert result["action"] == "continue"
    ctx.note = R.known(result_note(landing="blocked", pieces_done=[], piece_open="P1: stopped",
                                 step_up="P3", confidence="low"))
    assert R.landing_check(ctx)["reason"] == "low_confidence"


def test_c14_finished_handup_is_only_a_flag_and_c13_flag_is_a_decision():
    ctx = landing(addendum(step_up="P1"))
    result = R.landing_check(ctx)
    assert result["action"] == "continue" and [c["id"] for c in result["flags"]] == ["C14"]
    ctx.note = R.known(result_note(flag="question", flag_detail="Which interface should this use?"))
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
