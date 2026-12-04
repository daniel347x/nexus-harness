"""U2 P2 ([ap:YTGG90] §9.1): existing-mode adoption and the return-ownership boundaries."""
import asyncio
import copy

import pytest

import conductor_bookkeeping as B
import oc_step
from test_conductor_bookkeeping_forms import dispatch, fenced, run_block
from test_oc_step import StepRuntime, execute, full_job, install, memory_entry, start_for


def adjudicator_dispatch(inputs=None):
    """The pre-made adjudicator's own dispatch, authored before the finder ran."""
    return dispatch(role="AUDITOR", agent="opus55-xhigh", context="clean-room",
                    blindness="Do not read the finder's history or the return page.",
                    phase="final", dial="normal",
                    inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}] if inputs is None else inputs)


def audit_dock(runtime, *, dispatch_value=None, note=None):
    """Install the pre-made audit dock: the adjudicator socket the finder returns inside."""
    note = fenced({"dispatch": adjudicator_dispatch() if dispatch_value is None else dispatch_value}) if (
        note is None) else note
    runtime.notes["[ap:DOCK]"] = "[ap:DOCK] 📁 Fidelity audit · split", note
    runtime.parents["[ap:DOCK]"] = "[ap:PROG]"
    runtime.parents["[ap:OLD]"] = "[ap:DOCK]"  # The finder returns inside the pre-made dock.
    return note


def home_header(run):
    return fenced({"conductor_return": {"schema_version": 1, "program": run["program"],
                                         "operation": run["id"]}})


def existing_job(key="main"):
    return {"key": key, "mode": "existing", "handle": "[ap:DOCK]", "form": "full"}


def adjudicator_start(job="main"):
    start = start_for(job)
    start["argv"][1] = "opus55-xhigh"
    return start


def test_existing_adjudicator_dock_is_adopted_not_created(tmp_path):
    runtime = StepRuntime(tmp_path)
    dock_note = audit_dock(runtime)
    run = run_block(id="audit-return", next=existing_job(), start=adjudicator_start())
    install(runtime, run, header=home_header(run))
    before = set(runtime.parents)
    result = execute(runtime)
    assert result["outcome"] == "completed"
    # Exactly that dock starts; no second socket is created for the job.
    assert result["produce"]["sockets"] == {"main": "[ap:DOCK]"}
    assert runtime.started[0]["parsed"]["socket"] == "[ap:DOCK]"
    assert runtime.started[0]["owner"] == "seat"
    new = set(runtime.parents) - before
    assert new <= {result["produce"]["log"], result["produce"]["human"], result["produce"]["receipt"]}
    assert all(runtime.parents[key] != "[ap:DOCK]" for key in new)
    # The dock's note is never rewritten, briefed or given a source pointer.
    assert runtime.notes["[ap:DOCK]"][1] == dock_note
    assert "Assignment source" not in dock_note and "Carried memory" not in dock_note
    # HOME stays outside the blinded reader's dock, and nothing beneath the dock
    # cites the mixed return page.
    assert runtime.parents.get("[ap:PAGE]", "[ap:PROG]") == "[ap:PROG]"
    assert "[ap:PAGE]" not in dock_note
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    row = next(r for r in state["in_flight"] if r["socket"] == "[ap:DOCK]")
    assert row["session_id"] == "cc-created-1" and row["status"] == "running"
    assert all(r["socket"] != "[ap:OLD]" for r in state["in_flight"])  # The finder resolved.
    human = result["produce"]["human"]
    assert runtime.parents[human] == "[ap:PAGE]" and runtime.parents[result["produce"]["log"]] == "[ap:PROG]"
    # An input leak is refused: a pre-made socket naming the return page never starts.
    leaking = StepRuntime(tmp_path / "leak")
    audit_dock(leaking, dispatch_value=adjudicator_dispatch(
        inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"},
                {"ap": "[ap:PAGE]", "how": "note"}]))
    install(leaking, run, header=home_header(run))
    with pytest.raises(B.BookkeepingError, match="blinded existing socket"):
        execute(leaking)
    assert not leaking.started
    # HOME is enforced for the blinded existing reader: a page inside the dock fails.
    inside = StepRuntime(tmp_path / "inside")
    audit_dock(inside)
    install(inside, run, header=home_header(run))
    inside.parents["[ap:PAGE]"] = "[ap:DOCK]"
    with pytest.raises(B.BookkeepingError, match="HOME"):
        execute(inside)
    assert not inside.started
    # The adopted socket must already hold its assignment.
    empty = StepRuntime(tmp_path / "empty")
    audit_dock(empty, note="The dock holds no dispatch yet.")
    install(empty, run, header=home_header(run))
    with pytest.raises(B.BookkeepingError, match="complete dispatch"):
        execute(empty)
    assert not empty.started


def test_existing_mode_in_fanout_and_old_modes_unchanged(tmp_path):
    runtime = StepRuntime(tmp_path)
    dock_note = audit_dock(runtime)
    jobs = [existing_job("audit"), full_job(key="next", carry={"threads": ["lesson"]}),
            {"key": "bookkeeping", "mode": "none"}]
    run = run_block(next=jobs, start=[adjudicator_start("audit"), start_for("next")])
    run["state"]["memory"]["threads"] = {"lesson": memory_entry("A lesson to carry.")}
    install(runtime, run, header=home_header(run),
            briefing="### Job · next\nThe follow-up brief, in the page's own words.")
    result = execute(runtime)
    assert result["outcome"] == "completed"
    sockets = result["produce"]["sockets"]
    assert sockets == {"audit": "[ap:DOCK]", "next": sockets["next"]}
    assert sockets["next"] not in ("[ap:DOCK]", "[ap:PAGE]") and sockets["next"].startswith("[ap:NEW")
    # Register before each start, in the authored order, with per-job receipts.
    assert [compiled["parsed"]["socket"] for compiled in runtime.started] == ["[ap:DOCK]", sockets["next"]]
    assert len(result["starts"]) == 2 and set(result["starts"]) == {"audit", "next"}
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert {r["socket"] for r in state["in_flight"]} == {"[ap:DOCK]", sockets["next"]}
    # Existing mode adds no source briefing and chooses no memory; carry and the
    # blinded create path keep their old behavior.
    assert runtime.notes["[ap:DOCK]"][1] == dock_note and "Carried memory" not in dock_note
    created = runtime.notes[sockets["next"]][1]
    assert "lesson ·" in created and "Assignment source: [ap:PAGE] §For the next seat." in created
    assert not any("bookkeeping" in key for key in result["produce"]["sockets"])
    # Old modes unchanged: a blinded create job still uses HOME and its blind copy.
    blinded = StepRuntime(tmp_path / "blinded")
    audit_dock(blinded)
    blind_run = run_block(id="blind-return", next=[existing_job("audit"), full_job(key="fresh", blinded=True)],
                          start=[adjudicator_start("audit"), start_for("fresh")])
    install(blinded, blind_run, briefing="### Job · fresh\nThe clean-room brief.")
    blind = execute(blinded)
    fresh = blind["produce"]["sockets"]["fresh"]
    fresh_note = blinded.notes[fresh][1]
    assert "[ap:PAGE]" not in fresh_note and "Assignment source" not in fresh_note
    assert blinded.notes["[ap:DOCK]"][1] == dock_note
    # Self mode keeps its one-owned-carry block, and none stays administrative.
    legacy = StepRuntime(tmp_path / "legacy")
    legacy_run = run_block(next={"mode": "self", "form": "quick", "carry": {"threads": ["lesson"]}},
                           start=start_for(command="seat.quick"))
    legacy_run["state"]["memory"]["threads"] = {"lesson": memory_entry("A lesson to carry.")}
    install(legacy, legacy_run)
    carried = execute(legacy)
    assert carried["produce"]["sockets"] == {"main": "[ap:PAGE]"}
    assert legacy.notes["[ap:PAGE]"][1].count("<!-- conductor-carry:start -->") == 1


class AdoptedRuntime(StepRuntime):
    """An adopted program's runtime boundary: the return loop answers for it."""

    def __init__(self, directory, **kwargs):
        super().__init__(directory, **kwargs)
        self.arming = {"armed": False, "owner": "unavailable", "reason": "The owner is not installed."}
        self.armed_requests = []

    async def return_loop_enabled(self, program):
        return True

    async def arm_returns(self, request):
        self.armed_requests.append(copy.deepcopy(request))
        return copy.deepcopy(self.arming)


VALID_THEN = {
    "schema_version": 1,
    "waits": [],
    "rules": [
        {"id": "start the prepared job", "after": "job:main",
         "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
         "action": {"kind": "start", "socket": "[ap:WRITTENJOB]",
                    "start": {"command": "seat.quick",
                              "argv": ["--agent", "quick-sol61-xhigh", "--socket", "$socket",
                                       "--program", "$program", "--no-wait"]}}},
    ],
}

MALFORMED_THEN = {
    "schema_version": 1,
    "rules": [
        {"id": "start the prepared job", "after": "job:absent",
         "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
         "action": {"kind": "start", "socket": "[ap:WRITTENJOB]",
                    "start": {"command": "seat.quick",
                              "argv": ["--agent", "quick-sol61-xhigh", "--socket", "$socket",
                                       "--program", "$program", "--no-wait"]}}},
    ],
}


def test_unadopted_opaque_slots_and_wait_bounds_unchanged(tmp_path, monkeypatch, capsys):
    then = {"opaque": {"start": "Never execute this."}, "extension": ["opaque", 3]}
    on_return = {"rule": "Never match this."}
    # Unadopted mappings still round-trip without executing, and the legacy wait
    # keeps the documented seat and relay background bounds.
    for start, next_mode, bound in [
        (start_for(), full_job(), 3000),
        ({"command": "relay.resume", "argv": ["--series", "[ap:SERIES]", "--ruling", "$page"]},
         {"mode": "none"}, 6900),
    ]:
        runtime = StepRuntime(tmp_path / f"unadopted-{bound}")
        install(runtime, run_block(next=next_mode, start=start, then=then, on_return=on_return))
        args = oc_step.parser().parse_args(["[ap:PAGE]"])
        result = asyncio.run(oc_step.run(args, runtime=runtime))
        assert result["then"] == then and result["on_return"] == on_return
        assert result["wait_owner"] == "caller" and "Wait owner: caller" in oc_step.render(result)
        assert runtime.waited[-1][2] == bound
        assert f"--max {bound}" in result["waits"]["observed"][0]["rearm"]
        assert oc_step.exit_code(result) == 0
    # A supplied bound passes unchanged to every legacy wait owner.
    supplied = StepRuntime(tmp_path / "supplied")
    install(supplied, run_block(next=full_job(), start=start_for(), then=then))
    args = oc_step.parser().parse_args(["[ap:PAGE]", "--max", "1234"])
    result = asyncio.run(oc_step.run(args, runtime=supplied))
    assert supplied.waited[-1][2] == 1234 and "--max 1234" in result["waits"]["observed"][0]["rearm"]
    # An adopted malformed grammar fails preflight without any start or effect.
    adopted = AdoptedRuntime(tmp_path / "malformed")
    install(adopted, run_block(next=full_job(), start=start_for(), then=MALFORMED_THEN))
    with pytest.raises(B.BookkeepingError) as error:
        execute(adopted)
    assert error.value.step == "check" and not adopted.started and not adopted.calls
    # Through the CLI adapter the same refusal is a malformed-input exit.
    async def carry(args, runtime=None):
        return await B.execute_step(args.page, runtime=adopted, max_s=args.max_s)

    monkeypatch.setattr(oc_step, "run", carry)
    assert oc_step.main(["[ap:PAGE]"]) == 2
    assert "then grammar" in capsys.readouterr().err
    # An adopted valid grammar arms through the boundary; an unavailable owner
    # retains the legacy bounded wait and reports the arming failure honestly.
    valid = AdoptedRuntime(tmp_path / "valid")
    install(valid, run_block(next=full_job(), start=start_for(), then=VALID_THEN, on_return=on_return))
    result = execute(valid)
    assert result["then"] == VALID_THEN and result["on_return"] == on_return
    assert result["wait_owner"] == "caller" and valid.waited
    assert result["arming_failure"]["armed"] is False
    request = valid.armed_requests[0]
    assert request["then"] == VALID_THEN and request["operation"] == result["operation"]
    assert request["targets"] == [{"job": "main", "label": "job:main", "kind": "seat",
                                   "session": "cc-created-1", "socket": result["produce"]["sockets"]["main"],
                                   "max_s": 3000}]
    # An acknowledged arming omits the caller-owned wait and records its owner,
    # staying honest that no completion has yet been observed.
    acknowledged = AdoptedRuntime(tmp_path / "acknowledged")
    acknowledged.arming = {"armed": True, "owner": "Switchboard", "watches": ["sb-1"]}
    install(acknowledged, run_block(next=full_job(), start=start_for(), then=VALID_THEN))
    result = execute(acknowledged)
    assert result["wait_owner"] == "Switchboard" and not acknowledged.waited
    assert result["waits"]["watches"] == ["sb-1"] and result["waits"]["observed"] == []
    assert "no completion has yet been observed" in result["waits"]["note"]
    assert result["outcome"] == "completed" and "Wait owner: Switchboard" in oc_step.render(result)
    assert acknowledged.armed_requests[0]["targets"][0]["max_s"] == 3000
