"""v2 landing tests: a relay landing's delegated checks resolve together, one typed row per
check (U2 [ap:YTGG90] §§6.4, 6.12; WorkOrder [ap:JAY76] W7 and W8). Everything runs through
the explicit ``relay step`` machine on a private v2 engine Store: F10's probe (two held
pieces, an earlier cheap repair, a later escalation) and F12's probe (a check that leaves no
committed row) are rebuilt from their findings. A verdict is only ever the checker's own
committed ``relay_piece_checks.verdict`` row; a note line is never parsed and nothing polls."""
import pytest

import oc_relay as R
import relay_piece_checks as PC
from test_relay_piece_checks import (ACCEPT_RESULT, CHEAP_RESULT, SERIES, StageRuntime,
                                     Submission, addendum, application_block, check_args,
                                     drive, piece, relay_world, standing_text, steps, view)

P2_FRONTIER = Submission("repair: frontier", "a seam needs a design judgment",
                         findings="F2: a seam the cheap seat cannot judge.")
P2_ACCEPT = Submission("accept", "nothing reproduced that later pieces build on")


def two_held():
    """One leg runs P1 and P2; both have an undone dependant, so both are held (C14a):
    P1 a doubted high piece, P2 a planned check."""
    return [piece("P1", risk="high", route="tests-first"), piece("P2", check="after"),
            piece("P3", after=["P1", "P2"])]


def landing_runtime(heads, results, *later_landings):
    runtime = StageRuntime(heads=heads, pieces=two_held(), delegation=("P1", "P2"),
                           check_results=results)
    runtime.landings = [addendum(pieces_done=["P1", "P2"], confidence="low",
                                 next_step="Land both pieces"), *later_landings]
    return runtime


def second_check_hook(runtime, action):
    """Run ``action`` as the landing's second checker starts."""
    starts = []

    def hook():
        starts.append(1)
        if len(starts) == 2:
            action()
    runtime.on_check_landing = hook


def test_cheap_then_frontier_in_one_landing_resolve_together(relay_world, tmp_path):
    """F10's probe, inverted: P1's cheap repair is applied through the same transition
    before P2's escalation stops the series, and the stop names both checks."""
    runtime = landing_runtime(
        relay_world, [CHEAP_RESULT, P2_FRONTIER, ACCEPT_RESULT, P2_ACCEPT],
        addendum(pieces_done=["P1"], next_step="Repair P1"),
        addendum(pieces_done=["P2"], next_step="Repair P2"),
        addendum(landing="done", pieces_done=["P3"], next_step="Finish the series"))
    assert drive(runtime, check_args(tmp_path)) == 3
    run = R.RelayRun(SERIES)
    state = run.read()
    p1, p2 = state["piece_checks"]
    assert (p1["piece"], p1["verdict"]["verdict"], p1["action"], p1["phase"]) == (
        "P1", "repair: cheap", "reopen", "applied")
    assert (p2["piece"], p2["verdict"]["verdict"], p2["phase"]) == ("P2", "repair: frontier", "escalated")
    # The stop goes to the Conductor as a held landing, and its detail lists every
    # check of the landing with its line: P1's cheap verdict is named, not dropped.
    outcome = state["outcome"]
    assert outcome["reason"] == "check_due" and outcome["landing_stop"] == "held"
    assert f"P1 check 1 ({p1['socket']}): PIECE CHECK · P1 · repair: cheap" in outcome["detail"]
    assert "re-opened under [ap:DECISION]" in outcome["detail"]
    assert f"P2 check 1 ({p2['socket']}): PIECE CHECK · P2 · repair: frontier" in outcome["detail"]
    assert outcome["detail"] == state["stops"][-1]["detail"]
    # P1 is in Re-opened under its check, out of done, as its application says; no
    # repair or dependant started before the Conductor rules on P2.
    assert state["reopened"]["P1"] == {"piece": "P1", "ruling": "[ap:DECISION]", "check": p1["socket"]}
    assert "P1" not in state["done"] and "P2" in state["done"]
    block = application_block(runtime, p1["application"])
    assert block["action"] == "reopen" and "re-opened" in block["outcome"]
    assert "Not applied" not in runtime.notes[p1["application"]]
    assert len(runtime.leg_starts) == 1 and len(runtime.check_starts) == 2

    # The Conductor's ruled resume names only P2: P1 stays re-opened, never silently done.
    assert R.resume(R.parser().parse_args(["resume", "--series", SERIES, "--ruling", "[ap:RULING2]",
                                           "--reopen", "P2", "--check", p2["socket"]]),
                    runtime=runtime) == 0
    state = run.read()
    assert state["reopened"]["P1"]["check"] == p1["socket"] and "P1" not in state["done"]
    assert state["reopened"]["P2"] == {"piece": "P2", "ruling": "[ap:RULING2]", "check": p2["socket"]}

    # The same step machine runs P1's repair alone under its Re-opened line, checks it once
    # more, then P2's repair, then the dependant.
    assert steps(runtime) == 0
    repair = runtime.leg_starts[1]
    assert R.parse_leg_header(runtime.notes[repair["socket"]])["series_leg"]["pieces"] == ["P1"]
    assert "Re-opened: P1 by [ap:DECISION] after" in runtime.notes[repair["socket"]]
    state = run.read()
    assert state["outcome"]["reason"] == "series_done"
    assert sorted(state["done"]) == ["P1", "P2", "P3"] and state["reopened"] == {}
    assert [(r["piece"], r["number"], r.get("action")) for r in state["piece_checks"]] == [
        ("P1", 1, "reopen"), ("P2", 1, None), ("P1", 2, "release"), ("P2", 2, "release")]


@pytest.mark.parametrize("second", [P2_FRONTIER, P2_ACCEPT])
def test_a_refused_reopen_is_recorded_not_applied(relay_world, tmp_path, second):
    """When the transition refuses, P1 stays in done, the series state records the
    reopen as not applied, its application node says so and the stop names it."""
    runtime = landing_runtime(relay_world, [CHEAP_RESULT, second])
    dropped, _ = standing_text([piece("P1", risk="high", route="tests-first"), piece("P3", after=["P1"])])
    second_check_hook(runtime, lambda: runtime.notes.update({"[ap:SPROMP]": dropped}))
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    p1 = state["piece_checks"][0]
    assert p1["action"] == "reopen" and p1["phase"] == "escalated"
    assert "the mechanical reopen was refused" in p1["not_applied"]
    assert "P1" in state["done"] and "P1" not in state["reopened"]
    note = runtime.notes[p1["application"]]
    assert "## Not applied" in note and "P1 was not re-opened: the mechanical reopen was refused" in note
    detail = state["outcome"]["detail"]
    assert state["outcome"]["reason"] == "check_due" and state["outcome"]["landing_stop"] == "held"
    assert "PIECE CHECK · P1 · repair: cheap" in detail and "not applied: the mechanical reopen was refused" in detail
    assert "The mechanical reopen was refused: Refreshed plan dropped" in detail
    assert len(runtime.leg_starts) == 1
    # The report's rows carry it as unresolved, not as a repair.
    rows = PC.piece_check_rows(state)
    assert rows["repairs"] == []
    assert any(row["piece"] == "P1" and "not applied" in (row["detail"] or "") for row in rows["unresolved"])


def test_a_cancelled_landing_records_its_cheap_reopen_not_applied(relay_world, tmp_path):
    """A cancel collected after the landing's checks takes no transition past the
    landing: the earlier cheap reopen is recorded not applied, and its application says so."""
    runtime = landing_runtime(relay_world, [CHEAP_RESULT, P2_ACCEPT])
    second_check_hook(runtime, lambda: R.cancel(R.parser().parse_args(["cancel", "--series", SERIES]),
                                                runtime=runtime))
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    p1, p2 = state["piece_checks"]
    assert state["outcome"]["reason"] == "cancelled" and "landing_stop" not in state["outcome"]
    assert "cancelled" in p1["not_applied"] and p2["action"] == "release"
    assert "P1" in state["done"] and state["reopened"] == {}
    assert "## Not applied" in runtime.notes[p1["application"]]
    detail = state["outcome"]["detail"]
    assert "PIECE CHECK · P1 · repair: cheap" in detail and "PIECE CHECK · P2 · accept" in detail
    assert "no repair or dependant was started" in detail
    assert len(runtime.leg_starts) == 1


def test_each_delegated_check_is_one_typed_row(relay_world, tmp_path):
    """F12's probe, inverted: each delegated check is one committed ``relay_piece_checks``
    row with its own committed verdict, never a script-side projection or note scrape."""
    from test_relay_piece_checks import repair_landings
    runtime = StageRuntime(heads=relay_world, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    records = state["piece_checks"]
    assert len(records) == 2 and len({row["id"] for row in records}) == 2
    assert [row["verdict"]["verdict"] for row in records] == ["repair: cheap", "accept"]
    assert all(row["verdict"]["reason"] for row in records)
    assert all(row["application"] for row in records)
    # Two verdicts, two applications, no observation or script-return projection.
    assert "observation" not in records[0] and "observation" not in records[1]
    assert [row["phase"] for row in records] == ["applied", "applied"]


def test_escalated_checks_are_typed_rows_too(relay_world, tmp_path):
    """The landing of two held pieces: the cheap check and the escalated one are each
    one committed row, and the stop itself names both rows."""
    runtime = landing_runtime(relay_world, [CHEAP_RESULT, P2_FRONTIER])
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    records = state["piece_checks"]
    assert [row["verdict"]["verdict"] for row in records] == ["repair: cheap", "repair: frontier"]
    assert {row["id"].split("-")[-2] for row in records} == {"P1", "P2"}
    detail = state["outcome"]["detail"]
    assert all(row["line"] in detail for row in records)
