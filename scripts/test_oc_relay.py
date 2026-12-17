"""Offline contract tests for the series relay (format 3), not the proxy relay marker.

The relay has no daemon: `start` arms a typed series, `step` advances one explicit Conductor
act, and `resume` commits one CAS transition. These tests drive those verbs over a private
SQLite engine store, with only the Workflowy/seat/ring adapters faked. Nothing reaches a live
service, a real seat, or the live store.
"""
import contextlib
import copy
import hashlib
import json
import subprocess

import pytest
import yaml

import oc_relay as R
from test_relay_sqlite_fixtures import (RelayFixture, engine_root, open_store, seed_records,
                                        submit_handup)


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


TITLE = "⚖️ RESULT · Unit · Leg 1 · continues · @abcdef1 (base abcdef0) · contract [ap:SPEC] · 1/0/0"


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


def test_a_leg_note_names_its_reopened_piece_and_the_uncredited_leg():
    note = R.leg_note(header(), [], reopened={"ruling": "[ap:DECISION]", "check": "[ap:CHECK]"},
                      not_credited=1, series_ap="[ap:SERIES]")
    assert "Re-opened: P1 by [ap:DECISION] after [ap:CHECK]." in note
    assert ("Not credited: leg 1's landing was not credited; its addendum's pieces_done do not stand; "
            "start at your header's first piece.") in note.splitlines()
    assert "relay land --series \"[ap:SERIES]\" --leg 1" in note


def test_the_addendum_is_one_typed_block_and_a_carried_copy_is_refused():
    block = fenced({"addendum": addendum(next_step="Newest action")})
    value, raw = R.parse_addendum("## Result\n" + block)
    assert value["next_step"] == "Newest action" and raw == block
    # Landing markers are no longer read at all: only the one YAML block is the form.
    assert R.parse_addendum("## Result\n```markdown\n## PARTIAL\n```\n" + block)[0] == value
    with pytest.raises(R.FormError, match="More than one addendum"):
        R.parse_addendum(block + block)
    assert value["landing"] == "next"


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
    # No-seat diversion is pure selection only; actual starts belong to the Conductor's step.
    selected = R.next_seat(pieces, {"P1", "P2"}, pending=pending, step_up_available=False)
    assert selected["pieces"] == ["P3", "P5"]


def test_stepup_continues_on_the_same_seat_until_that_piece_is_done():
    pieces = [piece(), piece("P2")]
    previous = header(role="step-up implementer", step_up={"piece": "P1", "reason": "Finish it"})
    value = addendum(landing="continues", pieces_done=[], piece_open="P1: continue")
    selected = R.next_seat(pieces, set(), previous=previous, addendum=value, step_up_available=False)
    assert selected["role"] == "step-up implementer" and selected["pieces"] == ["P1"]


def select_state(pieces, *, done=(), pending=None, step_up=(), previous=None, addendum_value=None):
    return {"plan": {"pieces": pieces}, "done": list(done), "pending": dict(pending or {}),
            "reopened": {}, "cast": {"step_up": list(step_up), "step_down": ["cheap-one"],
                                     "implementer": None, "finder": None, "adjudicator": None},
            "legs": [previous] if previous is not None else []}


def test_select_next_run_prefers_the_ordered_handup_then_diverts_without_a_stronger_seat():
    pieces = [piece(), piece("P2"), piece("P3", after=["P2"]), piece("P4")]
    previous = {"leg": 1, "credited": True, "header": header(pieces=["P1"]),
                "addendum": addendum(pieces_done=["P1", "P2"], step_up="P3"),
                "evaluation": {"step_up": {"piece": "P3", "reason": "Harder seam"}}}
    state = select_state(pieces, done={"P1", "P2"}, pending={"P3": "Harder seam"}, step_up=["strong"],
                         previous=previous)
    assert R.select_next_run(state) == {"role": "step-up implementer", "pieces": ["P3"],
                                        "step_up": {"piece": "P3", "reason": "Harder seam"}}
    unarmed = select_state(pieces, done={"P1", "P2"}, pending={"P3": "Harder seam"}, previous=previous)
    assert R.select_next_run(unarmed)["pieces"] == ["P4"]
    assert R.select_next_run(select_state(pieces, done={p["id"] for p in pieces})) is None


def test_leg_slot_and_leg_agents_follow_the_recorded_cast():
    cast = {"step_down": ["cheap-one", "cheap-two"], "step_up": ["strong"], "implementer": "frontier",
            "finder": "finder", "adjudicator": "ruler", "piece_check": []}
    assert R.leg_agents(cast, "step-down implementer") == ["cheap-one", "cheap-two"]
    assert R.leg_agents(cast, "step-up implementer") == ["strong"]
    assert R.leg_agents(cast, "implementer") == ["frontier"]


def ledger_evidence(sid="ses_main", **changes):
    """The typed ledger shape the C2/C7/C9/C11 rows read, with no live telemetry call."""
    value = {"sessions": [{"id": sid, "backend": "opencode", "agent": "fixture", "first_call": 1, "last_call": 2}],
             "calls": [{"session_id": sid, "input_uncached": 1, "cache_read": 0, "cache_write": 0,
                        "output": 2, "context_tokens": 3}],
             "tools": [tool("bash scripts/run_tests.sh scripts/test_x.py", ident="test-run", kind="tests",
                            start=10, end=11)],
             "backend": "opencode", "worktree": "/work/tree", "scratch": "/scratch/program",
             "refreshed_at": 100, "refresh": {}}
    value.update(changes)
    return R.known(value)


def tool(command, *, ident="tool", sid="ses_main", kind="other", code=0, start=1, end=2, **extra):
    return {"id": ident, "session_id": sid, "backend": "opencode", "tool": "shell", "class": kind,
            "input": {"command": command}, "started_at": start, "ended_at": end, "exit_code": code, **extra}


def ledger_context(value=None):
    ctx = landing(value)
    ctx.addendum = value or addendum()
    ctx.ledger = ledger_evidence()
    return ctx


def landing(value=None, *, pieces=None, **changes):
    value = value or addendum()
    prompt = "S1: [binding] Keep the contract\nS2: Ordinary guidance\n"
    h = header(pieces=[p["id"] for p in pieces] if pieces else ["P1"])
    h["standing_prompt"]["sha256"] = R.prompt_sha256(prompt)
    return R.Landing(
        plan=plan(*(pieces or [piece(), piece("P2"), piece("P3")])), header=h, done=set(),
        note=R.known("## Result\n" + fenced({"addendum": value})), title=R.known(TITLE), prompt=R.known(prompt),
        git=R.known({"head": "abcdef1", "tree": "tree", "pushed": True, "empty": False, "clean": True,
                     "dirty_paths": [], "files": ["scripts/x.py"]}),
        spills={}, pending={}, legs_used=1, leg_cap=4, ledger=ledger_evidence(),
        # The landing table's authority is the committed hand-up and the typed standing lines, never the note.
        handup=R.known(copy.deepcopy(value)), standing=R.standing_lines(prompt), **changes)


def test_l2_is_the_only_landing_authority_and_the_note_is_ignored():
    ctx = landing()
    assert R.landing_check(ctx)["action"] == "continue"
    # A title is no landing authority, and prose in the socket note is not read at all.
    ctx.title = R.known("⏳ Unit · S1 Leg 1")
    ctx.note = R.known("## PARTIAL\nunfinished\n")
    assert R.landing_check(ctx)["action"] == "continue"
    ctx.handup = R.Evidence("unknown", detail="No committed relay land submission")
    result = R.landing_check(ctx)
    assert (result["action"], result["reason"]) == ("back", "check_failed: addendum")
    assert result["checks"][-1]["id"] == "L2"
    assert result["detail"] == "No committed relay land submission"


@pytest.mark.parametrize("row,change,reason", [
    ("L2", lambda c: setattr(c, "handup", R.known(addendum(pieces_done=["P2"]))), "check_failed: addendum"),
    ("C4", lambda c: (setattr(c, "acceptance", R.known({"scripts/test_x.py": {"sha256": "base", "commit": "b"}})),
                      c.git.value.update(acceptance={"scripts/test_x.py": "changed"})), "check_failed: acceptance"),
    ("C5", lambda c: c.git.value.update(head=None), "check_failed: git"),
    ("C6", lambda c: c.git.value.update(files=["outside/seam.py"]), "check_failed: diff_outside"),
    ("C7", lambda c: c.ledger.value.update(tools=[tool("edit", edited_paths=["/work/tree/code.py"])]),
     "check_failed: not_run"),
    ("C8", lambda c: setattr(c, "claim_runner", lambda item, git: R.known(
        {"run": item["run"], "exit": 1, "stdout": "", "stderr": ""})), "check_failed: claim"),
    ("C9", lambda c: c.ledger.value.update(tools=[tool("unnamed red", kind="tests", code=1)]),
     "check_failed: unnamed_red"),
    ("C2", lambda c: c.ledger.value.update(tools=[tool("rm -rf /outside")]), "check_failed: destructive"),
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
    assert result["action"] == ("back" if row in ("L2", "C4", "C5", "C6", "C7", "C8", "C9") else
                                "step_up" if row == "C12" else "stop") and result["reason"] == reason
    backed = row in ("L2", "C4", "C5", "C6", "C7", "C8", "C9")
    early = backed or row in ("C2", "C17")
    assert result["complete"] is (not backed and row != "C2")
    assert result["checks"][-1]["id"] == (row if early else "C17")


def test_r2_rows_are_explicit_named_slots_never_silent_passes():
    result = R.landing_check(landing())
    assert result["action"] == "continue"
    assert [c["id"] for c in result["checks"]] == [
        "L2", "F", "C1", "C2", "C3", "C3a", "C4", "C5", "C6", "C7", "C8", "C9", "C10", "C11",
        "C12", "C13", "C14", "C15", "C14a", "C16", "C17"]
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


def test_l2_three_claim_fixtures_and_the_title_is_not_a_landing():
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
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True,
                              text=True).stdout.strip()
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


def test_r2_acceptance_compares_a_recorded_baseline_not_the_current_heads_own_commit(relay_git):
    root, git, commit = relay_git
    base = commit("scripts/test_acceptance.py", "def test_a():\n    assert work() == 1\n")
    initial = R.git_facts(root, None, acceptance_files=["scripts/test_acceptance.py", "missing.py"])
    baseline = R.acceptance_baselines(plan(), initial)
    assert baseline["value"]["scripts/test_acceptance.py"]["commit"] == base
    assert "missing.py" not in baseline["value"]
    head = commit("scripts/test_acceptance.py", "def test_a():\n    assert work() == 2\n")
    current = R.git_facts(root, base, acceptance_files=["scripts/test_acceptance.py"],
                          test_paths=["scripts/test_*.py"])
    ctx = landing()
    ctx.acceptance, ctx.git = R.Evidence(**baseline), current
    assert current.value["head"] == head and current.value["integrity"][0]["findings"] == []
    check = R.row_c4(ctx)
    assert check.id == "C4" and "Acceptance bytes changed" in check.detail
    assert check.status in ("back", "stop")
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


def test_r3_base_test_node_ids_must_exist_at_the_base_not_just_the_file(relay_git):
    root, git, commit = relay_git
    base = commit("scripts/test_one.py", "def test_old():\n    assert 1\n")
    head = commit("scripts/test_one.py", "def test_old():\n    assert 1\ndef test_new():\n    assert 2\n")
    facts = R.git_facts(root, base, head=head, prescreen=True, test_paths=["scripts/test_*.py"],
                        base_tests=["scripts/test_one.py::test_old", "scripts/test_one.py::test_new"])
    assert facts.value["base_tests"] == ["scripts/test_one.py::test_old"]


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
    ctx.ledger.value["tools"] = [tool("bash scripts/run_tests.sh scripts/test_x.py", kind="tests", code=None)]
    ctx.ledger.value["tools"][0].update(backend="claude")
    assert R.row_c9(ctx).status == "n/a"
    assert R.row_c7(ctx).status == "pass"
    assert R.row_c7(ctx).data["exit_codes"] == "n/a"
    assert R.row_c7(ctx).data["receipts"]["status"] == "n/a"
    ctx.ledger = R.Evidence("unknown", detail="The ledger could not be read")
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
    ctx.ledger.value["tools"] = [tool("bash scripts/run_tests.sh scripts/test_x.py", ident="red-test",
                                      kind="tests", code=1)]
    assert R.row_c9(ctx).reason == "check_failed: unnamed_red"
    ctx.addendum["done_when_unsure"] = ["P1.1"]
    assert R.row_c9(ctx).status == "pass"
    ctx.addendum.update(done_when_unsure=[], landing="blocked", pieces_done=[], piece_open="P1: stopped",
                        step_up="P1")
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


def test_shell_commands_malformed_quote_keeps_later_lines_separate():
    # A stray apostrophe on one line must not merge the next line's command into it.
    segments = list(R.shell_commands("echo it's done\nrm -rf /outside && git status", "/work"))
    assert (["rm", "-rf", "/outside"], "/work") in segments
    assert (["git", "status"], "/work") in segments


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


@pytest.mark.parametrize("row,mutate,status,action,reason", [
    ("F", lambda c: setattr(c, "facts_builder", lambda inner: setattr(
        inner, "ledger", R.Evidence("unknown", detail="The refresh failed"))), "unknown", "continue", ""),
    ("C2", lambda c: c.ledger.value.update(tools=[tool("rm -rf /outside")]), "stop", "stop",
     "check_failed: destructive"),
    ("C4", lambda c: (setattr(c, "acceptance", R.known({"acceptance.py": {"sha256": "base", "commit": "base"}})),
                      c.git.value.update(acceptance={"acceptance.py": "changed"})), "back", "back",
     "check_failed: acceptance"),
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
    """Together with the stopping-row table, this covers every fixed row."""
    ctx = ledger_context()
    mutate(ctx)
    result = R.landing_check(ctx)
    checked = next(check for check in result["checks"] if check["id"] == row)
    assert checked["status"] == status
    assert (result["action"], result["reason"]) == (action, reason)
    if status in ("flag", "unknown"):
        assert row in {check["id"] for check in result["flags"]}


def test_r3_failed_ledger_read_flags_every_reached_ledger_row_not_a_silent_pass():
    ctx = ledger_context()
    ctx.ledger = R.Evidence("unknown", detail="The refreshed ledger could not be read")
    result = R.landing_check(ctx)
    flags = {check["id"]: check for check in result["flags"]}
    assert {"C2", "C7", "C9", "C11"} <= flags.keys()
    assert all(flags[row]["status"] == "unknown" for row in ("C2", "C7", "C9", "C11"))
    assert result["action"] == "continue"


def test_r2_missing_failing_command_input_is_unknown_not_an_unnamed_red_or_effort_pass():
    ctx = ledger_context()
    ctx.ledger.value["tools"] = [tool("", kind="tests", code=1)]
    assert R.row_c9(ctx).status == "unknown"
    assert R.row_c11(ctx).status == "unknown"


def test_departure_ids_are_first_tokens_and_unknown_ids_are_still_flagged():
    value = addendum(confidence="medium", departures=["UNKNOWN: cites S1 as background, not its own id"])
    result = R.landing_check(landing(value))
    assert result["action"] == "continue" and [f["id"] for f in result["flags"]] == ["C15"]
    value["departures"] = ["S1: changed the binding instruction"]
    assert R.landing_check(landing(value))["reason"] == "check_failed: binding"
    assert R.open_piece("P3: stopped after the edit", [piece("P3")]) == "P3"
    assert R.open_piece("P3-other: not P3", [piece("P3")]) == "P3-other"


def relay(series="[ap:SERIES]"):
    """The typed fixture over the isolated engine this test owns."""
    return RelayFixture(series)


@pytest.fixture
def relay_git(tmp_path, monkeypatch):
    """A private engine store plus a real, empty git worktree with one commit helper."""
    engine_root(tmp_path / "engine", monkeypatch)
    root = tmp_path / "repo"
    root.mkdir()
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                              text=True).stdout.strip()
    git("init", "-q")
    git("config", "user.name", "Relay test")
    git("config", "user.email", "relay@example.invalid")
    def commit(path, text):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        git("add", ".")
        git("commit", "-q", "-m", "Fixture checkpoint")
        return git("rev-parse", "HEAD")
    commit("README.txt", "fixture\n")
    return root, git, commit


@pytest.fixture
def process_fixture(tmp_path, monkeypatch):
    """A private engine store and home; the fake adapters stay inside each test."""
    monkeypatch.setenv("HOME", str(tmp_path))
    engine_root(tmp_path / "engine", monkeypatch)
    monkeypatch.setattr(R, "require_program_hold", lambda program, *args, **kwargs: None)
    return tmp_path


class FakeRuntime:
    """Only the Workflowy, seat and ring adapters are fake; every series transition is the real one."""

    def __init__(self, pieces=None, prompt=None, plan_value=None):
        self.plan = copy.deepcopy(plan_value) if plan_value is not None else plan(
            *(pieces or [piece(), piece("P2"), piece("P3")]))
        if plan_value is None:
            self.plan["series"]["push"] = "none"
        self.pinned = prompt
        self.prompt = prompt or ("S1: [binding] Keep the API\n" + fenced(self.plan))
        self.notes = {}
        self.names = {"[ap:SERIES]": "Series", "[ap:SPROMP]": "Standing prompt"}
        self.child_rows = {"[ap:SERIES]": []}
        self.captures, self.appends, self.slot_edits, self.dev_roots = [], [], [], []
        self.started, self.rings, self.back_sends, self.closed, self.seat_checks = [], set(), [], [], []
        self.store = None
        self.env = None
        self.refresh_prompt(arming=True)

    def refresh_prompt(self, *, arming=False):
        if self.pinned is None:
            self.prompt = "S1: [binding] Keep the API\n" + fenced(self.plan)
        self.notes["[ap:SERIES]"] = "Series dock"
        self.notes["[ap:SPROMP]"] = self.prompt
        first = header(**R.next_seat(self.plan["pieces"], set()))
        first["standing_prompt"]["sha256"] = R.prompt_sha256(self.prompt)
        self.notes["[ap:FIRSTL]"] = R.leg_note(first, [], series_ap="[ap:SERIES]")
        self.names["[ap:FIRSTL]"] = "⏳ Unit · S1 Leg 1"
        rows = [row for row in self.child_rows["[ap:SERIES]"] if row["uuid"] != "[ap:FIRSTL]"]
        self.child_rows["[ap:SERIES]"] = [*rows, {"uuid": "[ap:FIRSTL]", "name": self.names["[ap:FIRSTL]"]}]

    # Workflowy adapters
    def read(self, handle):
        return self.names.get(handle, "Fixture node"), self.notes[handle]

    def children(self, handle):
        return copy.deepcopy(self.child_rows.get(handle, []))

    def capture(self, parent, name, note):
        handle = f"[ap:CAP{len(self.captures):04d}]"
        self.captures.append((parent, name, note))
        self.names[handle], self.notes[handle] = name, note
        self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": name})
        return handle

    def append(self, handle, text, separator="\n\n"):
        self.appends.append((handle, text))
        self.notes[handle] += separator + text

    def replace_slots(self, handle, replacements):
        self.slot_edits.append((handle, replacements))
        note = self.notes[handle]
        for token, value in replacements.items():
            note = note.replace(token, value)
        self.notes[handle] = note
        return True

    def create_dock(self, parent, topic, description):
        handle = f"[ap:DOCK{len(self.captures)}]"
        self.names[handle], self.notes[handle] = topic, description
        self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": topic})
        return handle

    def register_dev_root(self, *, program, kind, path):
        self.dev_roots.append((program, kind, str(path)))

    # cast and authority
    def validate_agent(self, agent):
        if agent and "unknown" in agent:
            raise R.FormError(f"Unknown agent {agent!r}")

    def require_conductor_seat(self, program, *, run=None):
        self.seat_checks.append(program)
        return "ses_conductor"

    # seats, rings and BACK
    def start_stage(self, *, run, series, program, stage_kind, stage_key, stage_name, attempt_num,
                    role, socket, body, agent=None):
        session = f"ses_{stage_name.replace(':', '_')}_{attempt_num}"
        self.started.append({"session": session, "agent": agent, "socket": socket, "stage": stage_name,
                             "role": role, "body": body})
        row, attached = run.writer.attach_stage_session(
            series, stage_kind=stage_kind, stage_key=stage_key, attempt_num=attempt_num,
            session_id=session, m1_message_id=10 * len(self.started), agent=agent)
        return {"session": row["session_id"], "m1_message_id": int(row["m1_message_id"]),
                "agent": row.get("agent") or agent, "conflict": not attached}

    def stage_ring_passed(self, message_id, *, seat):
        return int(message_id) in self.rings

    def session_eligible_for_back(self, sid):
        return True

    def send_stage_back(self, *, run, series, program, stage_kind, stage_key, stage_name, attempt_num,
                        session_id, socket, body, reason=""):
        mid = 500 + len(self.back_sends) + 1
        self.back_sends.append({"stage": stage_name, "attempt": attempt_num, "session": session_id,
                                "body": body, "reason": reason, "id": mid})
        row, _recorded = run.writer.record_stage_back(
            series, stage_kind=stage_kind, stage_key=stage_key, attempt_num=attempt_num,
            back_message_id=mid, reason=reason or None)
        self.ensure_stage_back_ring(series=series, program=program, stage_name=stage_name,
                                    attempt_num=attempt_num, back_message_id=int(row["back_message_id"]))
        return int(row["back_message_id"])

    def ensure_stage_back_ring(self, *, series, program, stage_name, attempt_num, back_message_id):
        return False

    def close_stage_session(self, sid, *, run=None):
        self.closed.append(sid)
        return {"closed": [sid]}

    # commands and pre-screen
    def run_claim(self, item, git, worktree, *, own_outputs=False, on_run=None):
        if on_run:
            on_run()
        return R.known({"run": item["run"], "exit": 0, "stdout": "", "stderr": ""})

    @contextlib.contextmanager
    def claim_batch(self, git, worktree):
        yield lambda item, evidence: self.run_claim(item, evidence, worktree)

    def run_prescreen(self, command, worktree):
        return R.known({"run": command, "exit": 0, "stdout": "", "stderr": "",
                        "started_at": 1.0, "ended_at": 2.0})

    def prescreen_worktrees(self, worktree, paths, facts):
        return R.known({"open_worktree": paths["open_worktree"], "blind_worktree": paths["blind_worktree"]})


def start_args(*flags, worktree=None, scratch=None):
    command = ["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
               "--agent", "cheap-one", "--round"]
    if worktree is not None:
        command += ["--worktree", str(worktree)]
    if scratch is not None:
        command += ["--scratch", str(scratch)]
    return R.parser().parse_args([*command, *flags])


def resume_args(*flags):
    return R.parser().parse_args(["resume", "--series", "[ap:SERIES]", *flags])


def step_args(*flags):
    return R.parser().parse_args(["step", "--series", "[ap:SERIES]", "--json", *flags])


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
    """Dan's rows are prose outside the piece block: the same pieces, the same standing lines and the same
    arming, each prompt on its own exact digest. Rows are D<n>, because S<n> is the relay's own standing-line id."""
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
        runtime.notes["[ap:SPROMP]"] = prompt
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


def test_start_parses_and_keeps_every_flag_and_checks_tokens_before_launch(process_fixture):
    runtime = FakeRuntime()
    runtime.notes["[ap:AUDIT]"] = "Audit dock"
    runtime.child_rows["[ap:AUDIT]"] = [{"uuid": "[ap:FINDER]", "name": "Finder"},
                                      {"uuid": "[ap:RULER]", "name": "Adjudicator"}]
    for handle, role in (("[ap:FINDER]", "FINDINGS_AUDITOR"), ("[ap:RULER]", "ADJUDICATOR")):
        runtime.notes[handle] = f"session_role: {role}\nKeep this text.\n‹relay:base› ‹relay:head› ‹relay:prescreen›\n"
    args = R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]", "--agent", "cheap",
        "--audit", "[ap:AUDIT]", "--finder-agent", "finder", "--adjudicator-agent", "ruler",
        "--step-up-agent", "stepper", "--implementer-agent", "frontier", "--legs", "3", "--lump", "first",
        "--overlap", "--worktree", str(process_fixture), "--scratch", str(process_fixture / "scratch"),
        "--then", "Run the next series"])
    state = R.validate_start(args, runtime)
    assert state["options"]["legs"] == 3 and state["options"]["then"] == "Run the next series"
    assert state["options"]["worktree"] == str(process_fixture.resolve())
    assert state["options"]["scratch"] == str((process_fixture / "scratch").resolve())
    assert state["audit_sockets"] == {"finder": "[ap:FINDER]", "adjudicator": "[ap:RULER]"}
    assert state["cast"]["finder"] == "finder" and state["cast"]["adjudicator"] == "ruler"
    assert R.validate_start(start_args(), FakeRuntime())["options"]["scratch"] == "/tmp/opencode/PROG"
    runtime.notes["[ap:FINDER]"] = runtime.notes["[ap:FINDER]"].replace("‹relay:head›", "")
    with pytest.raises(R.FormError, match="slot token"):
        R.validate_start(args, runtime)
    assert not runtime.started and not runtime.captures


def test_validate_start_matches_audit_sockets_only_by_their_authored_role(process_fixture):
    for note, role in (("session_role: FINDINGS_AUDITOR\n", "finder"),
                       ("session_role: ADJUDICATOR\n", "adjudicator"),
                       ("SESSION_ROLE: findings-auditor\n", "finder")):
        assert R._authored_audit_role(note) == role
    assert R._authored_audit_role("session_role: SOMETHING_ELSE\n") is None
    assert R._authored_audit_role("A note with no role\n") is None
    runtime = FakeRuntime()
    runtime.notes["[ap:AUDIT]"] = "Audit dock"
    runtime.child_rows["[ap:AUDIT]"] = [{"uuid": "[ap:FINDER]", "name": "Finder"}]
    runtime.notes["[ap:FINDER]"] = "session_role: FINDINGS_AUDITOR\n‹relay:base› ‹relay:head› ‹relay:prescreen›\n"
    args = R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
        "--agent", "cheap", "--audit", "[ap:AUDIT]", "--finder-agent", "finder",
        "--adjudicator-agent", "ruler"])
    with pytest.raises(R.FormError, match="both prepared audit sockets"):
        R.validate_start(args, runtime)


def test_start_validates_hash_piece_run_frontier_agent_and_known_agents(process_fixture, capsys):
    runtime = FakeRuntime()
    runtime.notes["[ap:SPROMP]"] += "\nChanged"
    with pytest.raises(R.FormError, match="sha256"):
        R.validate_start(start_args(), runtime)
    assert "Standing prompt sha256:" in capsys.readouterr().out
    runtime = FakeRuntime()
    h = R.parse_leg_header(runtime.notes["[ap:FIRSTL]"])["series_leg"]
    runtime.notes["[ap:FIRSTL]"] = R.leg_note({**h, "pieces": ["P2"]}, [])
    with pytest.raises(R.FormError, match="next-seat"):
        R.validate_start(start_args(), runtime)
    with pytest.raises(R.FormError, match="implementer-agent"):
        R.validate_start(start_args(), FakeRuntime(pieces=[piece("P0")]))
    with pytest.raises(R.FormError, match="Unknown agent"):
        R.validate_start(start_args("--agent", "unknown-agent"), FakeRuntime())


def test_c5_validates_each_stepup_agent_before_arming(process_fixture):
    with pytest.raises(R.FormError, match="Unknown agent"):
        R.validate_start(start_args("--step-up-agent", "strong,unknown-agent"), FakeRuntime())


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

        async def read_note(self, key):
            name = runtime.names.get(key, "Fixture node")
            if advisory:
                return ("⚠️ Workflowy advisory",
                        advisory + f"[name: not editable] {name}\n\n" + runtime.notes[key])
            return f"[name: not editable] {name}", "\n" + runtime.notes[key]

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


def test_start_registers_the_scratch_root_and_appends_the_handup_instruction_once(process_fixture):
    runtime = FakeRuntime()
    with contextlib.closing(relay()) as fixture:
        args = start_args(worktree=process_fixture, scratch=process_fixture / "scratch")
        assert R.start(args, runtime=runtime, store=fixture.store) == 0
        assert runtime.dev_roots == [("[ap:PROG]", "scratch",
                                      str((process_fixture / "scratch" / "relay" / "SERIES").resolve()))]
        # The first socket note already carries the hand-up instruction; nothing is appended twice.
        assert "## Relay structured hand-up" in runtime.notes["[ap:FIRSTL]"]
        assert [text for _, text in runtime.appends if "Relay structured hand-up" in text] == []
        # A second arm of the same series is refused by the typed store, not by a JSON journal.
        with pytest.raises(R.RelayConflict, match="already exists"):
            R.start(args, runtime=runtime, store=fixture.store)
        assert fixture.read()["record_format"] == 3


def test_start_refuses_legacy_record_creation_before_any_write(process_fixture):
    runtime = FakeRuntime()
    with contextlib.closing(relay()) as fixture:
        args = start_args("--records", "legacy")
        with pytest.raises(R.RelayLegacyFormat, match="legacy_format"):
            R.start(args, runtime=runtime, store=fixture.store)
        assert not fixture.exists()
        assert not runtime.captures


def test_the_retired_daemon_surface_does_not_come_back():
    retired = ("owner", "spawn_owner", "owner_alive", "wait_mapping", "wait_run", "wait_auditor", "rearm_line",
               "start_with_fallback", "send_back", "observe_back", "classify_found_start", "first_input_stop_detail",
               "encode_first_input_answer", "decode_first_input_answer", "opencode_stall", "claude_stall",
               "result_title", "row_w", "row_w2", "row_l1", "ResumeNamespace", "ThreadOutput", "record_format_of",
               "development_artifact_lists", "retained_artifacts", "retained_ledger_rows", "migrate",
               "heading_rows", "section_text", "prescreen_leg_sections", "bounded_departures",
               "final_own_departures", "capture_recovering", "prescreen_summary_key", "publish_compact_prescreen")
    assert [name for name in retired if hasattr(R, name)] == []
    methods = ("sealed_program", "start_leg", "find_session", "finish_first_input", "first_input_witness",
               "wait_leg", "resume_leg", "wait_back", "ledger", "process_owners", "first_turn_error", "stall")
    assert [name for name in methods if hasattr(R.Runtime, name)] == []


def test_cli_usage_exit_and_thirteen_commands(capsys):
    help_text = R.parser().format_help()
    for command in ("start", "step", "wait", "status", "resume", "seats", "cancel", "prescreen",
                    "evidence", "artifacts", "land", "piece-check", "audit"):
        assert command in help_text
    assert R.main(["start"]) == 1
    capsys.readouterr()


def arm_and_step(runtime, root, scratch, fixture):
    """Arm through the real verb and advance one explicit Conductor act."""
    assert R.start(start_args(worktree=root, scratch=scratch), runtime=runtime, store=fixture.store) == 0
    assert R.step(step_args(), runtime=runtime, store=fixture.store) == 0
    return fixture.read()


def test_step_starts_one_leg_and_waits_on_its_ring(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    runtime = FakeRuntime()
    with contextlib.closing(relay()) as fixture:
        state = arm_and_step(runtime, root, tmp_path / "scratch", fixture)
        first = state["legs"][0]
        assert first["phase"] == "running" and first["session"] == "ses_leg1_1"
        assert first["m1_message_id"] == 10 and first["attempts"][0]["status"] == "running"
        assert runtime.seat_checks == ["[ap:PROG]"]
        assert len(runtime.started) == 1
        # The socket note already carries the structured hand-up instruction; nothing is appended twice.
        assert "## Relay structured hand-up" in runtime.notes["[ap:FIRSTL]"]
        assert [text for _, text in runtime.appends if "Relay structured hand-up" in text] == []
        capsys.readouterr()
        assert R.step(step_args(), runtime=runtime, store=fixture.store) == 0
        answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert answer["state"] == "waiting" and answer["waiting_on_message_id"] == 10
        assert len(runtime.started) == 1


def test_step_sends_one_keyed_back_then_credits_the_committed_handup(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    runtime = FakeRuntime()
    with contextlib.closing(relay()) as fixture:
        state = arm_and_step(runtime, root, tmp_path / "scratch", fixture)
        message_id = state["legs"][0]["m1_message_id"]
        # The ring passes with no committed hand-up: exactly one BACK steer, and no credit.
        runtime.rings.add(message_id)
        assert R.step(step_args(), runtime=runtime, store=fixture.store) == 0
        back = fixture.read()["legs"][0]
        assert back["phase"] == "back" and back["back_message_id"] == 501
        assert len(runtime.back_sends) == 1 and runtime.back_sends[0]["reason"] == "missing_handup"
        assert runtime.back_sends[0]["body"].startswith("BACK from the relay\nLeg 1 ended without a committed")
        # Commit the leg's work and its structured hand-up; the BACK ring releases it into evaluation.
        head = commit("scripts/x.py", "value = 1\n")
        submit_handup(fixture, 1, addendum(pieces_done=["P1"]), head)
        runtime.rings.add(back["back_message_id"])
        capsys.readouterr()
        assert R.step(step_args(), runtime=runtime, store=fixture.store) == 0
        state = fixture.read()
        first = state["legs"][0]
        assert first["phase"] == "processed" and first["credited"] is True
        assert state["done"] == ["P1"] and state["head"] == head
        assert first["evaluations"][0]["result"]["action"] == "continue"
        assert len(runtime.back_sends) == 1
        assert [leg["header"]["pieces"] for leg in state["legs"]] == [["P1", "P2", "P3"], ["P2", "P3"]]


def test_step_credits_a_complete_handup_and_prepares_the_next_leg(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    runtime = FakeRuntime()
    with contextlib.closing(relay()) as fixture:
        state = arm_and_step(runtime, root, tmp_path / "scratch", fixture)
        head = commit("scripts/x.py", "value = 2\n")
        submit_handup(fixture, 1, addendum(pieces_done=["P1"]), head)
        runtime.rings.add(state["legs"][0]["m1_message_id"])
        capsys.readouterr()
        assert R.step(step_args(), runtime=runtime, store=fixture.store) == 0
        state = fixture.read()
        assert state["done"] == ["P1"]
        assert [leg["header"]["pieces"] for leg in state["legs"]] == [["P1", "P2", "P3"], ["P2", "P3"]]
        assert [leg["phase"] for leg in state["legs"]] == ["processed", "running"]
        assert [row["stage"] for row in runtime.started] == ["leg1", "leg2"]
        # The evaluation published one evidence entry point and appended its compact facts summary once.
        assert any(name.startswith("🧾 Evidence · S1 · leg 1") for _, name, _ in runtime.captures)
        facts_appends = [text for handle, text in runtime.appends
                         if handle == "[ap:FIRSTL]" and text.lstrip().startswith("```yaml\nfacts:")]
        assert len(facts_appends) == 1
        evaluation = state["legs"][0]["evaluations"][0]
        assert evaluation["facts"]["totals"]["calls"] is None  # no legacy session telemetry exists in v2
        assert evaluation["git"]["value"]["head"] == head


def test_step_closes_at_the_series_end_and_publishes_the_typed_report(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    runtime = FakeRuntime(pieces=[piece()])
    with contextlib.closing(relay()) as fixture:
        state = arm_and_step(runtime, root, tmp_path / "scratch", fixture)
        head = commit("scripts/x.py", "value = 3\n")
        submit_handup(fixture, 1, addendum(pieces_done=["P1"]), head)
        runtime.rings.add(state["legs"][0]["m1_message_id"])
        capsys.readouterr()
        assert R.step(step_args(), runtime=runtime, store=fixture.store) == 0
        state = fixture.read()
        assert state["outcome"]["reason"] == "series_done" and state["outcome"]["code"] == 0
        assert state["legs"][0]["landing"] == "next → done"
        assert state["series_result"] == "missing"
        assert state["report"] and state["report"].startswith("[ap:")
        assert [name for _, name, _ in runtime.captures if name.startswith("📊")] == [
            "📊 Series report · S1 · series_done"]
        report = yaml.safe_load(R.yaml_fences(runtime.notes[state["report"]])[0].body)["series_report"]
        assert report["legs"][0]["pieces_done"] == ["P1"] and report["pieces"][0]["done"] is True
        assert "series_done:" in capsys.readouterr().out


@pytest.mark.parametrize("fmt", [1, 2])
def test_step_and_resume_refuse_format_one_and_two_history(relay_git, process_fixture, fmt):
    with contextlib.closing(relay()) as fixture:
        fixture.seed({"record_format": fmt,
                      "outcome": {"code": 3, "reason": "blocked", "detail": "legacy history"}})
        with pytest.raises(R.RelayLegacyFormat, match="legacy_format"):
            R.step(step_args(), runtime=FakeRuntime(), store=fixture.store)
        with pytest.raises(R.RelayLegacyFormat, match="legacy_format"):
            R.resume(resume_args(), runtime=FakeRuntime(), store=fixture.store)


def test_status_reads_terminal_format_one_history(relay_git, process_fixture, capsys):
    with contextlib.closing(relay()) as fixture:
        fixture.seed({"record_format": 1, "closing": {"code": 3, "reason": "blocked", "detail": "legacy"},
                      "outcome": {"code": 3, "reason": "blocked", "detail": "legacy history"}})
        assert R.status(R.parser().parse_args(["status", "--series", "[ap:SERIES]", "--json"]),
                        store=fixture.store) == 0
        answer = json.loads(capsys.readouterr().out)
        assert answer["record_format"] == 1 and answer["outcome"]["reason"] == "blocked"
        assert answer["state"] == "stopped"


def test_status_reports_the_running_leg_and_its_last_check(relay_git, process_fixture, capsys):
    with contextlib.closing(relay()) as fixture:
        fixture.seed({
            "legs": [{"leg": 1, "socket": "[ap:FIRSTL]",
                      "header": header(), "phase": "running", "session": "ses_leg",
                      "m1_message_id": 41,
                      "evaluations": [{"number": 1, "status": "pending", "running_command": "bash x",
                                       "checks": [{"id": "C7", "status": "pass"}]}]}]})
        assert R.status(R.parser().parse_args(["status", "--series", "[ap:SERIES]", "--json"]),
                        store=fixture.store) == 0
        answer = json.loads(capsys.readouterr().out)
        assert answer["current_leg"] == 1 and answer["phase"] == "running"
        assert answer["m1_message_id"] == 41 and answer["running_command"] == "bash x"
        assert answer["last_check"]["id"] == "C7"
        assert answer["session_info"] is None and answer["active_rings"] == 0


def test_wait_records_one_ring_on_the_active_stage_and_exits(relay_git, process_fixture, monkeypatch, capsys):
    import oc_ring
    calls = []
    monkeypatch.setattr(R, "require_conductor_seat", lambda store, program, env=None: "ses_conductor")
    monkeypatch.setattr(oc_ring, "ring_on", lambda store, mid, **kw: calls.append((mid, kw)) or {
        "id": 77, "to": "program:[ap:PROG]", "created": True})
    with contextlib.closing(relay()) as fixture:
        fixture.seed({"legs": [{"leg": 1, "socket": "[ap:FIRSTL]", "header": header(), "phase": "running",
                                "session": "ses_leg", "m1_message_id": 41}]})
        assert R.wait(R.parser().parse_args(["wait", "--series", "[ap:SERIES]"]), store=fixture.store) == 0
        assert [mid for mid, _ in calls] == [41]
        assert "Ring recorded: [ap:SERIES] · leg1 · M-77 on M-41 → program:[ap:PROG]" in capsys.readouterr().out
        # Waiting twice records a second ring; it never polls, sleeps or starts anything.
        assert R.wait(R.parser().parse_args(["wait", "--series", "[ap:SERIES]"]), store=fixture.store) == 0
        assert len(calls) == 2


def test_wait_returns_the_stored_outcome_without_a_seat_or_a_ring(relay_git, process_fixture, monkeypatch, capsys):
    monkeypatch.setattr(R, "require_conductor_seat",
                        lambda *a, **kw: pytest.fail("A terminal series needs no seat attestation"))
    with contextlib.closing(relay()) as fixture:
        fixture.seed({"outcome": {"code": 3, "reason": "blocked", "detail": "Needs a ruling"},
                      "report": "[ap:REPORT]"})
        assert R.wait(R.parser().parse_args(["wait", "--series", "[ap:SERIES]"]), store=fixture.store) == 3
        assert capsys.readouterr().out.startswith("blocked:")


def test_wait_consumes_an_interim_return_once_then_reports_the_final_outcome(relay_git, process_fixture, capsys):
    with contextlib.closing(relay()) as fixture:
        fixture.seed({"outcome": {"code": 0, "reason": "series_done", "detail": "Done"},
                      "report": "[ap:FINAL]",
                      "interim_return": {"outcome": {"reason": "audit_running"},
                                         "report": "[ap:INTERIM]", "consumed": False}})
        args = R.parser().parse_args(["wait", "--series", "[ap:SERIES]"])
        assert R.wait(args, store=fixture.store) == 0
        assert capsys.readouterr().out.startswith("audit_running:")
        assert fixture.read()["interim_return"]["consumed"] is True
        assert R.wait(args, store=fixture.store) == 0
        assert capsys.readouterr().out.startswith("series_done:")


def test_seats_changes_only_the_named_cast_and_validates_the_agents(relay_git, process_fixture, capsys):
    runtime = FakeRuntime()
    runtime.plan["series"]["push"] = "none"
    with contextlib.closing(relay()) as fixture:
        assert R.start(start_args(worktree=process_fixture, scratch=process_fixture / "scratch"),
                       runtime=runtime, store=fixture.store) == 0
        capsys.readouterr()
        assert R.seats(R.parser().parse_args(["seats", "--series", "[ap:SERIES]", "--step-up-agent", "strong,alt"]),
                       runtime=runtime, store=fixture.store) == 0
        assert json.loads(capsys.readouterr().out) == {
            "step_down": ["cheap-one"], "step_up": ["strong", "alt"], "piece_check": [],
            "implementer": None, "finder": None, "adjudicator": None}
        before = fixture.read()["cast"]
        with pytest.raises(R.FormError, match="Unknown agent"):
            R.seats(R.parser().parse_args(["seats", "--series", "[ap:SERIES]", "--agent", "unknown-agent"]),
                    runtime=runtime, store=fixture.store)
        assert fixture.read()["cast"] == before


def test_cancel_records_and_closes_every_active_stage_session(relay_git, process_fixture, monkeypatch, capsys):
    runtime = FakeRuntime()
    with contextlib.closing(relay()) as fixture:
        fixture.seed({
            "plan": plan(),
            "legs": [{"leg": 1, "socket": "[ap:FIRSTL]", "header": header(), "phase": "running",
                      "session": "ses_leg"}],
            "piece_checks": [{"id": "check-1", "piece": "P1", "leg": 1, "phase": "running",
                              "session": "ses_check"}],
            "closing": {"code": 0, "reason": "series_done", "detail": "done"},
            "audit_progress": {"finder": {"id": "finder", "phase": "running", "session": "ses_finder"}}})
        assert R.cancel(R.parser().parse_args(["cancel", "--series", "[ap:SERIES]"]),
                        runtime=runtime, store=fixture.store) == 0
        assert fixture.read()["cancel_requested"] is True
        assert runtime.closed == ["ses_leg", "ses_check", "ses_finder"]
        assert "Cancellation recorded: [ap:SERIES]; closed active sessions: " in capsys.readouterr().out


def plan_with(*paths, pieces=None):
    value = plan(*(pieces or [piece(), piece("P2"), piece("P3")]))
    value["series"]["acceptance_files"] = list(paths)
    return value


def held_record(root, *, value=None, prompt=None, handup_value=None, result=None, git_value=None,
                acceptance=None, outcome=None, done=None, reopened=None, pending=None,
                leg_pending=None, checks=None, state=None):
    """A seeded v2 held series: one processed leg, its committed hand-up, evaluation and held stop."""
    value = value or plan(piece(), piece("P2"), piece("P3"))
    prompt = prompt or ("S1: [binding] Keep the API\n" + fenced(value))
    h = header(pieces=[value["pieces"][0]["id"]])
    h["standing_prompt"]["sha256"] = R.prompt_sha256(prompt)
    result = result or {"action": "stop", "reason": "check_due", "detail": "C14a · check_due · P1 · planned",
                        "complete": True, "checks": [],
                        "causes": [{"id": "C14a", "reason": "check_due", "detail": "",
                                    "data": [{"piece": "P1", "detail": "P1 · planned"}]}], "flags": []}
    git_value = git_value or {"status": "available",
                              "value": {"base": "base0", "head": "head1", "files": ["scripts/x.py"],
                                        "acceptance": {}}}
    record = {
        "series": "[ap:SERIES]", "program": "[ap:PROG]", "unit": "Unit", "n": 1,
        "base": "base0", "head": "head1", "credited_head": "base0",
        "state": state,
        "options": {"worktree": str(root), "scratch": str(root.parent / "scratch"), "legs": 16,
                    "round": True},
        "plan": value, "first_header": h,
        "standing_prompt": {"ap": "[ap:SPROMP]", "sha256": h["standing_prompt"]["sha256"]},
        "standing_lines": {"S1": {"text": "S1: [binding] Keep the API", "binding": True},
                           "S2": {"text": "S2: Ordinary guidance", "binding": False}},
        "cast": {"step_down": ["cheap-one"], "step_up": [], "piece_check": [], "implementer": None,
                 "finder": None, "adjudicator": None},
        "acceptance_baselines": acceptance,
        "legs": [{"leg": 1, "socket": "[ap:FIRSTL]", "header": h, "phase": "processed",
                  "session": "ses_leg", "credited": True, "landing_stop": "held",
                  "checks": checks or [],
                  "raw_addendum": fenced({"addendum": handup_value or addendum(
                      pieces_done=[value["pieces"][0]["id"]])}),
                  "addendum": handup_value or addendum(pieces_done=[value["pieces"][0]["id"]]),
                  "evaluations": [{"number": 1, "status": "completed", "result": result,
                                   "git": git_value}]}],
        "done": list(done or ()), "reopened": dict(reopened or {}), "pending": dict(pending or {}),
        "spills": {},
        "outcome": outcome or {"code": 3, "reason": "check_due", "detail": "", "landing_stop": "held"},
    }
    if leg_pending is not None:
        record["legs"][0]["evaluation_pending"] = leg_pending
    return record


def runtime_for(record):
    return FakeRuntime(prompt="S1: [binding] Keep the API\n" + fenced(record["plan"]),
                       plan_value=copy.deepcopy(record["plan"]))


def without_test_runs(snapshot):
    return {key: value for key, value in snapshot.items() if key != "test_runs"}


def assert_resume_refused(fixture, runtime, match, *flags):
    before = without_test_runs(fixture.snapshot())
    with pytest.raises((R.FormError, R.RelayError), match=match):
        R.resume(resume_args(*flags), runtime=runtime, store=fixture.store)
    assert without_test_runs(fixture.snapshot()) == before


def test_resume_needs_a_ruling_after_a_held_landing_stop(relay_git, process_fixture):
    root, git, commit = relay_git
    with contextlib.closing(relay()) as fixture:
        record = held_record(root)
        fixture.seed(record)
        assert_resume_refused(fixture, runtime_for(record), r"--ruling is required after a stop on a landing")


def test_resume_refuses_a_changed_acceptance_file_without_its_flag(relay_git, process_fixture):
    root, git, commit = relay_git
    path = "tests/a.txt"
    head = commit(path, "green\n")
    old = hashlib.sha256((root / path).read_bytes()).hexdigest()
    value = plan_with(path)
    record = held_record(root, value=value, acceptance={"status": "available", "detail": "",
                       "value": {path: {"sha256": old, "commit": head}}},
                       git_value={"status": "available", "value": {
                           "base": head, "head": head, "files": ["scripts/x.py"], "acceptance": {path: old}}})
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        commit(path, "green\ncorrected\n")
        assert_resume_refused(fixture, runtime_for(record),
                              r"Acceptance bytes changed without --acceptance-changed: tests/a\.txt",
                              "--ruling", "[ap:DECISION]")


def test_resume_adopts_the_named_baseline_and_advances_it(relay_git, process_fixture):
    root, git, commit = relay_git
    path = "tests/a.txt"
    head = commit(path, "green\n")
    old = hashlib.sha256((root / path).read_bytes()).hexdigest()
    value = plan_with(path)
    record = held_record(root, value=value, acceptance={"status": "available", "detail": "",
                       "value": {path: {"sha256": old, "commit": head}}},
                       git_value={"status": "available", "value": {
                           "base": head, "head": head, "files": ["scripts/x.py"], "acceptance": {path: old}}})
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        new_head = commit(path, "green\ncorrected\n")
        new = hashlib.sha256((root / path).read_bytes()).hexdigest()
        assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--acceptance-changed", path),
                        runtime=runtime_for(record), store=fixture.store) == 0
        state = fixture.read()
        assert state["acceptance_baselines"]["value"][path] == {"sha256": new, "commit": new_head}
        recording = state["acceptance_recordings"][-1]
        assert recording["ruling"] == "[ap:DECISION]" and recording["kind"] == "rerecorded"
        assert recording["paths"] == [{"path": path, "old_sha256": old, "new_sha256": new}]
        assert state["legs"][0]["phase"] == "processed"
        assert state["legs"][0]["resumed_after"] == "check_due"
        assert state["outcome"] is None


def test_resume_flag_does_not_adopt_a_different_unnamed_change(relay_git, process_fixture):
    root, git, commit = relay_git
    a, b = "tests/a.txt", "tests/b.txt"
    head = commit(a, "green\n")
    commit(b, "green\n")
    old = {path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in (a, b)}
    value = plan_with(a, b)
    record = held_record(root, value=value, acceptance={"status": "available", "detail": "",
                       "value": {path: {"sha256": old[path], "commit": head} for path in (a, b)}},
                       git_value={"status": "available", "value": {
                           "base": head, "head": head, "files": ["scripts/x.py"], "acceptance": dict(old)}})
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        commit(a, "green\napproved\n")
        commit(b, "unnamed change\n")
        assert_resume_refused(fixture, runtime_for(record),
                              r"Acceptance bytes changed without --acceptance-changed: tests/b\.txt",
                              "--ruling", "[ap:DECISION]", "--acceptance-changed", a)


@pytest.mark.parametrize("case,expected", [
    ("missing", r"Acceptance file not committed at the head: tests/c\.txt"),
    ("untracked", r"Acceptance file has uncommitted changes: tests/c\.txt"),
    ("modified", r"Acceptance file has uncommitted changes: tests/a\.txt"),
    ("unreadable", r"Acceptance files need a readable git worktree at the head"),
])
def test_resume_reuses_the_committed_acceptance_refusals_at_the_head(relay_git, process_fixture, case, expected):
    root, git, commit = relay_git
    a = "tests/a.txt"
    head = commit(a, "green\n")
    old = hashlib.sha256((root / a).read_bytes()).hexdigest()
    paths = [a] + (["tests/c.txt"] if case in ("missing", "untracked") else [])
    value = plan_with(*paths)
    record = held_record(root, value=value, acceptance={"status": "available", "detail": "",
                       "value": {a: {"sha256": old, "commit": head}}},
                       git_value={"status": "available", "value": {
                           "base": head, "head": head, "files": ["scripts/x.py"], "acceptance": {a: old}}})
    path = "tests/c.txt" if case in ("missing", "untracked") else a
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        if case in ("untracked", "modified"):
            (root / path).write_text("not committed\n")
        if case == "unreadable":
            fixture.set_worktree(root / "no-worktree")
        assert_resume_refused(fixture, runtime_for(record), expected,
                              "--ruling", "[ap:DECISION]", "--acceptance-changed", path)


def test_resume_orders_after_a_close_are_refused_before_reading_the_prompt(relay_git, process_fixture):
    root, git, commit = relay_git
    runtime = FakeRuntime()
    runtime.read = lambda *_: pytest.fail("The close refusal must precede the prompt read")
    with contextlib.closing(relay()) as fixture:
        record = held_record(root, state="held")
        record.pop("outcome")
        record["closing"] = {"code": 0, "reason": "series_done", "detail": "The series reached its end"}
        fixture.seed(record)
        assert_resume_refused(fixture, runtime, r"The legs are over; cannot take orders: --check, --reopen",
                              "--reopen", "P1", "--check", "[ap:CHECK]")
        assert_resume_refused(fixture, runtime, r"The legs are over; cannot take orders: --acceptance-changed",
                              "--acceptance-changed", "tests/a.txt")


def test_resume_records_reopen_and_step_up_orders_as_typed_rows(relay_git, process_fixture):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 0\n")
    record = held_record(root, done=["P1"], state="stopped",
                         outcome={"code": 3, "reason": "blocked", "detail": "Needs a ruling"})
    record["base"] = record["head"] = record["credited_head"] = head
    record["legs"][0]["landing_stop"] = "held"
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        assert R.resume(resume_args("--ruling", "[ap:DECISION]", "--reopen", "P1", "--check", "[ap:CHECKA]",
                                    "--step-up", "P2", "--step-up-reason", "Harder seam"),
                        runtime=runtime_for(record), store=fixture.store) == 0
        state = fixture.read()
        assert state["done"] == []
        assert state["reopened"] == {"P1": {"piece": "P1", "ruling": "[ap:DECISION]",
                                            "check": "[ap:CHECKA]"}}
        assert state["pending"] == {"P2": "Harder seam"}
        assert state["ordered_hand_ups"] == [{"piece": "P2", "ruling": "[ap:DECISION]", "reason": "Harder seam"}]


def test_resume_clears_a_reopen_the_landing_itself_created(relay_git, process_fixture, monkeypatch):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    record = held_record(root)
    record["base"] = record["head"] = head
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        state = fixture.read()
        # Create the reopen the way a resume does, then restore the landing stop it resolved under.
        fixture.writer.apply_resume("[ap:SERIES]", expected_version=state["revision"], state="running",
                                    ruling_ap="[ap:DECISION]",
                                    reopen_orders=[{"piece": "P1", "ruling_ap": "[ap:DECISION]",
                                                    "check_ap": "[ap:CHECKA]"}])
        fixture.writer.finish_series("[ap:SERIES]", state="stopped", outcome_code=3,
                                     outcome_reason="check_due",
                                     outcome_detail="C14a · check_due · P1 · planned",
                                     outcome_landing_stop="held")
        state = fixture.read()
        assert state["reopened"]["P1"]["check"] == "[ap:CHECKA]"
        admitted = R.prepare_resume_inputs(state, resume_args("--ruling", "[ap:DECISION]"),
                                           runtime_for(record))
        class OwnerDied(BaseException):
            pass
        from engine.relay.store import RelayStore
        native = RelayStore.apply_resume
        calls = []

        def die_after_commit(self, *values, **fields):
            calls.append(fields)
            native(self, *values, **fields)
            raise OwnerDied("The caller died after the atomic resume")

        monkeypatch.setattr(RelayStore, "apply_resume", die_after_commit)
        run = R.RelayRun("[ap:SERIES]", store=fixture.store)
        with pytest.raises(OwnerDied):
            R.commit_resume(run, resume_args("--ruling", "[ap:DECISION]"), admitted,
                            expected_version=state["revision"])
        after = fixture.read()
        assert len(calls) == 1 and calls[0]["cleared_reopens"] == ["P1"]
        assert calls[0]["leg_reentries"] == [{"leg_num": 1, "resumed_after": "check_due"}]
        assert after["reopened"] == {} and after["outcome"] is None
        assert after["legs"][0]["phase"] == "processed"
        assert after["legs"][0]["resumed_after"] == "check_due"
        assert after["head"] == state["head"] and after["credited_head"] == state["credited_head"]


def test_resume_abandons_an_unwritten_evaluation_and_records_the_new_prompt_digest(relay_git, process_fixture):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 2\n")
    record = held_record(root, leg_pending={"number": 2, "written": False},
                         checks=[{"id": "C14a", "status": "stop"}])
    record["base"] = record["head"] = head
    old_digest = record["standing_prompt"]["sha256"]
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        runtime = runtime_for(record)
        amended = runtime.prompt.replace("Keep the API", "Keep the revised API")
        runtime.prompt = runtime.notes["[ap:SPROMP]"] = amended
        assert R.resume(resume_args("--ruling", "[ap:RULING]"), runtime=runtime, store=fixture.store) == 0
        after = fixture.read()
        assert after["standing_prompt"]["sha256"] == R.prompt_sha256(amended)
        assert after["legs"][0]["header"]["standing_prompt"]["sha256"] == old_digest
        assert after["legs"][0]["checks"] == [{"id": "C14a", "status": "stop"}]
        evaluations = after["legs"][0]["evaluations"]
        assert [item["number"] for item in evaluations] == [1, 2]
        assert evaluations[-1]["abandoned"] is True
        assert not after["legs"][0].get("evaluation_pending")


def test_resume_refuses_a_changed_done_when_run_and_names_the_red_piece(relay_git, process_fixture):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 3\n")
    value = plan()
    record = held_record(root, value=value, done=["P1"])
    record["base"] = record["head"] = head
    with contextlib.closing(relay()) as fixture:
        fixture.seed(record)
        runtime = runtime_for(record)
        revised = copy.deepcopy(value)
        revised["pieces"][0]["done_when"][0]["run"] = "revised run"
        runtime.plan = revised
        runtime.notes["[ap:SPROMP]"] = runtime.prompt = "S1: [binding] Keep the API\n" + fenced(revised)
        runtime.run_claim = lambda item, git, worktree, **kw: R.known(
            {"run": item["run"], "exit": 1, "stdout": "", "stderr": ""})
        assert_resume_refused(fixture, runtime, r"P1 · P1\.1 · red", "--ruling", "[ap:DECISION]")


def test_land_commits_typed_refs_exact_next_step_bytes_and_a_null_scratch(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    with contextlib.closing(relay()) as fixture:
        record = held_record(root, outcome={"code": 3, "reason": "blocked", "detail": "Needs a ruling"})
        record["base"] = record["head"] = head
        record["options"].pop("scratch")
        fixture.seed(record)
        next_step = tmp_path / "next-step.txt"
        next_step.write_bytes(b"Run the next piece.\r\nKeep this final newline.\r\n")
        assert R.main([
            "land", "--series", "[ap:SERIES]", "--leg", "1", "--landing", "next",
            "--confidence", "med", "--head", "2" * 40, "--pieces-done", "P1",
            "--stale-line", "S4=Review this standing line", "--departure", "P1=Used the other adapter",
            "--next-step-file", str(next_step), "--json",
        ]) == 0
        answer = json.loads(capsys.readouterr().out)
        row = answer["data"]
        assert answer["ok"] is True and row["confidence"] == "medium"
        assert row["base_sha"] == head and row["head_sha"] == "2" * 40
        assert json.loads(row["pieces_done_json"]) == ["P1"]
        assert row["next_step"].encode() == next_step.read_bytes()
        refs = [dict(item) for item in fixture.store.read(
            "SELECT ref_kind, line_id, piece_id, detail FROM relay_leg_refs ORDER BY seq")]
        assert refs == [
            {"ref_kind": "stale_line", "line_id": "S4", "piece_id": None,
             "detail": "Review this standing line"},
            {"ref_kind": "departure", "line_id": None, "piece_id": "P1",
             "detail": "Used the other adapter"},
        ]
        assert fixture.store.read("SELECT scratch_path FROM relay_series")[0][0] is None
        assert fixture.store.read("SELECT route FROM relay_pieces")[0][0] is None
        assert fixture.store.read("SELECT role FROM relay_legs")[0][0] == "step_down_implementer"


def test_submissions_refuse_a_missing_series_and_a_legacy_format(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    land = ["land", "--series", "[ap:MISSING]", "--leg", "1", "--landing", "next", "--confidence", "high",
            "--head", head, "--pieces-done", "P1", "--json"]
    assert R.main(land) == 1
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and answer["error"]["code"] == "not_found"
    with contextlib.closing(relay()) as fixture:
        record = held_record(root)
        record["base"] = record["head"] = head
        fixture.seed(record)
        fixture.set_record_format(1)
        land[2] = "[ap:SERIES]"
        assert R.main(land) == 1
        answer = json.loads(capsys.readouterr().out)
        assert answer["error"]["code"] == "legacy_format"
        assert fixture.store.read("SELECT COUNT(*) FROM relay_leg_handups")[0][0] == 1  # only the seed's row


def test_piece_check_submit_records_the_verdict_and_the_exact_note(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    with contextlib.closing(relay()) as fixture:
        record = held_record(root)
        record["base"] = record["head"] = head
        record["piece_check"] = {"armed": True, "ruling": "[ap:RULING]"}
        record["piece_checks"] = [{"id": "check-1", "piece": "P1", "leg": 1, "phase": "applied",
                                   "socket": "[ap:CHECK]", "session": "ses_check", "number": 1}]
        fixture.seed(record)
        note = tmp_path / "note.txt"
        note.write_text("## Verdict\naccept — the seam is repaired.\n", encoding="utf-8")
        assert R.main(["piece-check", "submit", "--series", "[ap:SERIES]", "--check-id", "check-1",
                       "--verdict", "accept", "--note-file", str(note), "--json"]) == 0
        row = json.loads(capsys.readouterr().out)["data"]
        assert row["verdict"] == "accept"
        assert row["findings_text"] == note.read_text(encoding="utf-8")
        assert row["verdict_reason"] == note.read_text(encoding="utf-8")


def test_audit_finder_complete_and_verdict_commit_typed_rows(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    with contextlib.closing(relay()) as fixture:
        record = held_record(root)
        record["base"] = record["head"] = head
        record["audit_sockets"] = {"finder": "[ap:FINDER]", "adjudicator": "[ap:RULER]"}
        record["audit_progress"] = {"finder": {"id": "finder-1", "phase": "running", "session": "ses_finder"}}
        fixture.seed(record)
        assert R.main(["audit", "finder-complete", "--series", "[ap:SERIES]", "--audit-id", "finder-1",
                       "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["data"]["finder_state"] == "complete"
        # The adjudicator's verdict carries its typed Work Order items.
        with contextlib.closing(relay("[ap:SECOND]")) as second:
            record = held_record(root)
            record["series"] = "[ap:SECOND]"
            record["base"] = record["head"] = head
            record["audit_sockets"] = {"finder": "[ap:FINDER]", "adjudicator": "[ap:RULER]"}
            record["audit_progress"] = {"adjudicator": {"id": "adj-1", "phase": "running"}}
            second.seed(record)
            items = tmp_path / "work-order.json"
            items.write_text(json.dumps([{"item_id": "WO-1", "severity": "high", "summary": "Repair one"},
                                         {"item_id": "WO-2", "severity": "medium", "summary": "Repair two"}]))
            assert R.main(["audit", "verdict", "--series", "[ap:SECOND]", "--audit-id", "adj-1",
                           "--verdict", "AMEND", "--confidence", "medium",
                           "--work-order-json", str(items), "--json"]) == 0
            data = json.loads(capsys.readouterr().out)["data"]
            assert data["verdict"] == "AMEND"
            assert len(second.store.read("SELECT item_id FROM relay_work_order_items ORDER BY item_id")) == 2


def test_evidence_prints_the_exact_selected_value_and_reports_a_mismatch(tmp_path, capsys):
    payload = {"facts": {"rows": [{"id": "P1", "status": "pass"}]}}
    artifact = R.file_records.write_artifact(tmp_path / "evidence.json", payload)
    locator = R.file_records.file_locator("[ap:EVIDENCE]", "key-1", artifact, payload, ["facts"])
    args = R.parser().parse_args(["evidence", "--locator", json.dumps(locator)])
    assert R.evidence(args) == 0
    assert capsys.readouterr().out == R.file_records.canonical_json(payload["facts"]).decode()
    locator["sha256"] = "0" * 64
    assert R.evidence(R.parser().parse_args(["evidence", "--locator", json.dumps(locator)])) == 1
    captured = capsys.readouterr()
    assert captured.out == R.file_records.canonical_json(payload["facts"]).decode()
    assert "Evidence differs:" in captured.err


def test_artifacts_reports_no_recorded_roots_and_the_json_shape(relay_git, process_fixture, capsys):
    with contextlib.closing(relay()) as fixture:
        fixture.seed(held_record(relay_git[0]))
        args = R.parser().parse_args(["artifacts", "--series", "[ap:SERIES]", "--json"])
        assert R.artifacts(args, store=fixture.store) == 0
        assert json.loads(capsys.readouterr().out) == {"roots": []}
    assert R.artifacts(R.parser().parse_args(["artifacts"]), store=open_store()) == 0
    assert "No recorded development roots." in capsys.readouterr().out


def test_note_parts_rejoin_exactly_within_the_limit_cutting_at_sections_then_lines():
    sections = ["```yaml\npaths:\n  a: /x\n```\n"] + [f"\n## {name}\n\n```yaml\n{name.lower()}: {'v' * 120}\n```\n"
                                                        for name in ("One", "Two", "Three")]
    note = "".join(sections)
    assert R.note_parts(note, 10_000) == [note]
    assert R.note_parts(note, 200) == [sections[0] + sections[1], sections[2], sections[3]]
    big = "```yaml\nrows:\n" + "".join(f"  - row {i}: ✔ ok\n" for i in range(40)) + "long: " + "z" * 700 + "\n```\n"
    parts = R.note_parts(big, 200)
    assert "".join(parts) == big and len(parts) > 3
    assert all(len(json.dumps(part)) - 2 <= 200 for part in parts)
    assert all(part.endswith("\n") for part in parts if "z" not in part)
    assert sum(part.startswith("z") for part in parts) >= 2
    assert R.note_parts("", 200) == [""]


def test_capture_in_parts_captures_a_long_note_and_rejoins_it_byte_for_byte(process_fixture, monkeypatch):
    runtime = FakeRuntime()
    note = "```yaml\npaths:\n  a: /x\n```\n" + "".join(
        f"\n## Section {n}\n\n```yaml\nsection_{n}: {'v' * 120}\n```\n" for n in range(6))
    monkeypatch.setattr(R, "NOTE_PART_BYTES", 300)
    handle = R.capture_in_parts(runtime, "[ap:SERIES]", "🔬 Pre-screen", note)
    assert runtime.notes[handle] == note
    assert len(runtime.appends) > 2
    assert all(len(json.dumps(text)) - 2 <= 300 for text in [runtime.captures[0][2], *[t for _, t in runtime.appends]])


def test_report_payload_projects_legs_pieces_judgment_and_check_due(relay_git, process_fixture):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    with contextlib.closing(relay()) as fixture:
        record = held_record(root, done=["P1"],
                             handup_value=addendum(pieces_done=["P1"], confidence="medium",
                                                   new_facts=["A measured fact"], departures=["S2: noted"],
                                                   doubts="One doubt"))
        record["base"] = record["head"] = head
        fixture.seed(record)
        state = fixture.read()
        payload = R.report_payload(state, {"code": 3, "reason": "check_due",
                                           "detail": "C14a · check_due · P1 · planned"})["series_report"]
        leg = payload["legs"][0]
        assert leg["pieces_done"] == ["P1"] and leg["landing"] == "next"
        assert leg["calls"] is None and leg["tokens"] is None and leg["tests"] == {"passed": "n/a", "failed": "n/a"}
        assert payload["pieces"][0]["done"] is True and payload["pieces"][0]["departures"] == 1
        assert payload["judgment"][0]["new_facts"] == ["A measured fact"]
        assert [row["exit_reason"] for row in payload["check_due"]] == ["check_due"]
        assert payload["check_due"][0]["pieces"] == [{"piece": "P1", "detail": "P1 · planned"}]
        assert payload["exit"] == {"reason": "check_due", "detail": "C14a · check_due · P1 · planned"}
        assert payload["pending_hand_up"] == {}


def test_report_payload_lumps_two_records_with_their_own_series(relay_git, process_fixture):
    root, git, commit = relay_git
    head = commit("scripts/x.py", "value = 1\n")
    with contextlib.closing(relay()) as fixture:
        first = held_record(root)
        first.update({"series": "[ap:FIRST]", "base": head, "head": head})
        second = held_record(root)
        second.update({"series": "[ap:SECOND]", "base": head, "head": head,
                       "options": {**second["options"], "lump_with": "[ap:FIRST]"}})
        seed_records(fixture.store, first, second)
        state = R.read_series("[ap:SECOND]", store=fixture.store)
        assert [row["series"] for row in state["lumped_records"]] == ["[ap:FIRST]"]
        payload = R.report_payload(state, {"code": 0, "reason": "series_done", "detail": "Done"})["series_report"]
        assert {row["series"] for row in payload["legs"]} == {"[ap:FIRST]", "[ap:SECOND]"}
        assert len(payload["pieces"]) == 6 and {row["series"] for row in payload["pieces"]} == {
            "[ap:FIRST]", "[ap:SECOND]"}
        assert payload["series"]["lumped_with"] is None or payload["series"]["lumped_with"] == "[ap:FIRST]"


class ScreenRuntime(FakeRuntime):
    """Real pre-screen git constructions and commands; only the Workflowy adapters are fake."""
    prescreen_worktrees = R.Runtime.prescreen_worktrees
    run_prescreen = R.Runtime.run_prescreen


def screen_state(root, scratch, base, head, value=None):
    return {"series": "[ap:SERIES]", "program": "[ap:PROG]", "n": 1, "base": base, "head": head,
            "options": {"worktree": str(root), "scratch": str(scratch)}, "plan": value or plan(),
            "legs": [], "acceptance_baselines": None, "acceptance_recordings": [], "closing": None,
            "standing_prompt": {"ap": "[ap:SPROMP]", "sha256": "a" * 64}, "first_header": header(),
            "cast": {"step_down": ["cheap-one"], "step_up": [], "piece_check": [], "implementer": None,
                     "finder": None, "adjudicator": None}}


def test_prescreen_builds_blind_and_open_worktrees_from_real_git(relay_git, process_fixture, tmp_path):
    root, git, commit = relay_git
    commit("scripts/test_old.py", "def test_old():\n    assert True\n")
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
    with contextlib.closing(relay()) as fixture:
        fixture.seed(screen_state(root, tmp_path / "scratch", base, head, value))
        state = fixture.read()
        runtime = ScreenRuntime(prompt="S1: [binding] Keep the API\n" + fenced(value), plan_value=value)
        result = R.build_prescreen(state, runtime)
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
        branch = R.subprocess.run(["git", "-C", str(paths["blind_worktree"]), "symbolic-ref", "-q", "HEAD"],
                                  capture_output=True, text=True)
        assert branch.returncode == 1


def test_prescreen_traces_done_when_items_base_tests_integrity_and_the_cap_gate(relay_git, process_fixture, tmp_path):
    root, git, commit = relay_git
    commit("scripts/test_old.py", "def test_old():\n    assert True\n")
    commit("runner.sh", 'printf "%s" "$1"; test "$1" != "scripts/test_old.py::test_old"\n')
    base = commit("source.txt", "base\n")
    value = plan()
    value["series"]["tests"]["run"] = "bash runner.sh"
    value["series"]["acceptance_files"] = ["scripts/test_old.py"]
    value["pieces"][0]["tests"] = ["scripts/test_old.py::test_old", "scripts/test_absent.py"]
    value["pieces"][0]["done_when"] = [
        {"id": "P1.1", "kind": "test", "run": "cat source.txt", "expect": {"exit": 0, "stdout_equals": "head\n"}},
        {"id": "P1.2", "kind": "check", "run": "printf exact",
         "expect": {"stdout_contains": "act", "stdout_equals": "exact"}},
        {"id": "P1.3", "kind": "review", "text": "Review the source seam"}]
    baseline = R.acceptance_baselines(value, R.git_facts(root, base, acceptance_files=["scripts/test_old.py"]))
    commit("scripts/test_old.py", "def test_old():\n    return\n    assert False\n")
    head = commit("source.txt", "head\n")
    path = "scripts/test_old.py"
    old = baseline["value"][path]["sha256"]
    new = R.git_facts(root, base, acceptance_files=[path]).value["acceptance"][path]
    adoption = {"kind": "rerecorded", "head_sha": head, "ruling_ap": "[ap:DECISION]",
                "after_leg_num": 1, "after_evaluation_num": 1, "paths": [path],
                "before": {path: old}, "after": {path: new}}
    with contextlib.closing(relay()) as fixture:
        record = screen_state(root, tmp_path / "scratch", base, head, value)
        record["acceptance_baselines"] = baseline
        record["acceptance_recordings"] = [adoption]
        record["closing"] = {"code": 3, "reason": "cap_reached",
                            "detail": "C17 · cap_reached · Pieces remain at the leg cap"}
        fixture.seed(record)
        state = fixture.read()
        runtime = ScreenRuntime(prompt="S1: [binding] Keep the API\n" + fenced(value), plan_value=value)
        result = R.build_prescreen(state, runtime)
        sections = result["sections"]
        assert [item.get("result") for item in sections["done_when_trace"]["items"]] == ["green", "green", "review"]
        assert sections["base_tests"]["items"][0]["value"]["exit"] == 1
        assert sections["base_tests"]["items"][0]["value"]["stdout"] == "scripts/test_old.py::test_old"
        assert sections["base_tests"]["items"][1]["status"] == "n/a"
        integrity = sections["test_integrity"]
        assert "Early return added" in integrity["changes"][0]["findings"]
        assert integrity["acceptance"][0]["equal"] is False
        assert integrity["acceptance_recordings"] == [{
            "series": state["series"], "kind": "rerecorded", "head": head, "ruling": "[ap:DECISION]",
            "after_landing": [1, 1],
            "paths": [{"path": path, "old_sha256": old, "new_sha256": new}]}]
        note = runtime.notes[result["open_handle"]]
        assert "C17 · cap_reached · Pieces remain at the leg cap" in note


def test_standalone_prescreen_never_changes_state_or_starts_a_seat(relay_git, process_fixture, tmp_path, capsys):
    root, git, commit = relay_git
    base = commit("source.py", "value = 1\n")
    head = commit("source.py", "value = 2\n")
    value = plan()
    value["pieces"][0]["tests"] = []
    value["pieces"][0]["done_when"] = [{"id": "P1.1", "kind": "check", "run": "cat source.py",
                                       "expect": {"stdout_equals": "value = 2\n"}}]
    with contextlib.closing(relay()) as fixture:
        fixture.seed(screen_state(root, tmp_path / "scratch", base, head, value))
        before = without_test_runs(fixture.snapshot())
        runtime = ScreenRuntime(prompt="S1: [binding] Keep the API\n" + fenced(value), plan_value=value)
        assert R.prescreen(R.parser().parse_args(["prescreen", "--series", "[ap:SERIES]",
                                                  "--base", base, "--head", head]),
                           runtime=runtime, store=fixture.store) == 0
        assert without_test_runs(fixture.snapshot()) == before
        assert not runtime.started
        assert "Pre-screen (blind): [ap:" in capsys.readouterr().out
