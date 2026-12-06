"""U2 P2 ([ap:YTGG90] §9.1): existing-mode adoption and the return-ownership boundaries."""
import asyncio
import copy
from types import SimpleNamespace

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


# ---------------------------------------------------------------- P5: U1's arming reaches the Switchboard (§6.3)

import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402

import oc_switchboard  # noqa: E402
from engine.switchboard import Switchboard, commitments, digest, return_actions, return_lanes, watches  # noqa: E402
from seat_turn import TurnEnd  # noqa: E402
import test_engine_switchboard as engine_base  # noqa: E402

PROG = "[ap:PROG]"


class SwitchboardRuntime(StepRuntime):
    """The production adopted-path boundaries (``BookkeepingRuntime.return_loop_enabled`` and ``arm_returns``) over
    the real ``oc.sh switchboard`` verbs, run in this process on the test's own board; everything else is the
    controlled step runtime."""
    return_loop_enabled = B.BookkeepingRuntime.return_loop_enabled
    arm_returns = B.BookkeepingRuntime.arm_returns


def adopt(runtime, value="adopted"):
    """The program's own DECISION, written as its policy field (contract §3.1; ruled [ap:53GJN0])."""
    name, note = runtime.notes[PROG]
    assert "  profile: minimal\n" in note
    runtime.notes[PROG] = name, note.replace("  profile: minimal\n", f"  profile: minimal\n  return_loop: {value}\n")


@pytest.fixture()
def switchboard(monkeypatch):
    """A board on its own in-memory store whose route children are spied (never a real child), opened by every
    ``oc.sh switchboard`` verb this test runs; ``verbs`` records each verb's argv, ``fail`` names verbs that answer
    as a failed child."""
    spawns, verbs, fail = [], [], {}

    def spy(store, row, *, now=None):
        spawns.append(dict(row))
        return return_actions.annotate(store, row["id"], spawn={"pid": 700000, "start": 1, "at": now}) or row

    sb, store, meta, seats = engine_base.board(spawn_action=spy, sessions_on=lambda s: [],
                                              admission=lambda c: (True, "1 of 3"),
                                              runner=lambda argv, env: pytest.fail(f"a start ran: {argv}"))
    monkeypatch.setattr(Switchboard, "open", classmethod(lambda cls, *a, **k: sb))
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: "")
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: None)
    monkeypatch.setattr("conductor_bookkeeping.seat_return_evidence", lambda target, *, program: None)

    def verb(argv):
        verbs.append(list(argv))
        if argv[0] in fail:
            return fail[argv[0]]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                code = oc_switchboard.main(list(argv))
            except SystemExit as stop:
                code = stop.code
        return int(code or 0), out.getvalue().strip()
    monkeypatch.setattr(oc_switchboard, "VERB", verb)
    return SimpleNamespace(sb=sb, store=store, meta=meta, spawns=spawns, verbs=verbs, fail=fail)


def stage_two(board, program=PROG):
    """``oc.sh switchboard on --program P``: the existing stage-2 switch (it alone never adopts)."""
    code, out = oc_switchboard.VERB(["on", "--why", "a fixture program", "--program", program])
    assert code == 0, out


def return_rows(store, program=PROG):
    return [w for w in watches.live(store) if w.get("rule") == return_lanes.RETURN_WATCH_RULE
            and return_lanes._core(w.get("program")) == return_lanes._core(program)]


def fanout(runtime, *, then=None):
    run = run_block(next=[full_job(key="one"), full_job(key="two")], start=[start_for("one"), start_for("two")],
                    then=then)
    install(runtime, run, briefing="### Job · one\nDo the first job.\n### Job · two\nDo the second job.")
    return run


def test_adopted_fanout_keeps_all_remaining_watches(tmp_path, switchboard):
    """§9.1 row, at the actual U1-to-Switchboard CLI/store boundary (``BookkeepingRuntime.return_loop_enabled`` and
    ``arm_returns`` over ``oc.sh switchboard return-status`` and ``return-arm``): only the program's own policy field
    AND the stage-2 switch adopt; then every fan-out target has acknowledged custody before the old caller-owned
    wait is omitted, and the first completion leaves the other watch open. A failed or partial transfer keeps every
    bounded observer with its exact re-arm command; no worker is cancelled or started again."""
    b = switchboard

    # neither half alone adopts (no refusal, no warning): the stage-2 switch without the field, the field without
    # the switch, an unknown answer from the switch
    stage_two(b, "[ap:OTHER1]")
    for name, prepare in (("field-only", lambda r: adopt(r)), ("switch-only", lambda r: stage_two(b)),
                          ("unknown-value", lambda r: adopt(r, "maybe"))):
        runtime = SwitchboardRuntime(tmp_path / name)
        fanout(runtime)
        prepare(runtime)
        result = execute(runtime)
        assert result["wait_owner"] == "caller" and len(runtime.waited) == 2, name
        assert "arming_failure" not in result and return_rows(b.store) == [], name
        assert not [v for v in b.verbs if v[0] == "return-arm"], name
    b.fail["return-status"] = (0, json.dumps({"watches": []}))      # a switch the verb does not report: unknown
    runtime = SwitchboardRuntime(tmp_path / "unreported")
    fanout(runtime)
    adopt(runtime)
    assert execute(runtime)["wait_owner"] == "caller" and return_rows(b.store) == []
    del b.fail["return-status"]

    # adopted: the program's own field and the stage-2 switch
    runtime = SwitchboardRuntime(tmp_path / "adopted")
    fanout(runtime)
    adopt(runtime)
    result = execute(runtime)
    assert result["outcome"] == "completed", result.get("pending")
    assert result["wait_owner"] == "Switchboard" and runtime.waited == []   # the old wait omitted only after custody
    sessions = {key: start["target"] for key, start in result["starts"].items()}
    assert sessions == {"one": "cc-created-1", "two": "cc-created-2"}
    rows = {w["target"]: w for w in return_rows(b.store)}
    assert set(rows) == {"cc-created-1", "cc-created-2"}            # every target has its own acknowledged watch
    assert sorted(result["waits"]["watches"]) == sorted(w["id"] for w in rows.values())
    for key, session in sessions.items():
        arms = rows[session]["return_arms"]
        assert list(arms) == [f"{result['operation']}:job:{key}"] and rows[session]["mode"] == "deliver"
        assert arms[f"{result['operation']}:job:{key}"]["target"]["socket"] == result["produce"]["sockets"][key]
    assert "no completion has yet been observed" in result["waits"]["note"]
    assert len(runtime.started) == 2

    # the first completion claims its own episode; the other watch stays open, nobody re-arms it
    engine_base.ended(b.store, "cc-created-1", program=PROG, at=engine_base.T0 + 60)
    b.sb.step(engine_base.T0 + 61)
    assert len(b.spawns) == 1 and b.spawns[0]["kind"] == "route_return"
    rows = {w["target"]: w for w in return_rows(b.store)}
    assert rows["cc-created-1"]["episode"]["state"] == "claimed"
    assert rows["cc-created-2"]["state"] != "closed" and not rows["cc-created-2"].get("episode")
    assert list(rows["cc-created-2"]["return_arms"]) == [f"{result['operation']}:job:two"]

    # a failed transfer: every known running target keeps its bounded observer and its exact re-arm command
    for name, answer in (("refused", (2, json.dumps({"refused": "input_conflict"}))),
                         ("partial", None)):
        runtime = SwitchboardRuntime(tmp_path / name)
        fanout(runtime)
        adopt(runtime)
        if answer is not None:
            b.fail["return-arm"] = answer
        else:   # an acknowledgement naming only one of the two targets is not custody of both
            def partial(argv, _real=oc_switchboard.VERB):
                code, out = _real(argv)
                if argv[0] == "return-arm" and code == 0:
                    got = json.loads(out)
                    got["receipts"], got["watches"] = got["receipts"][:1], got["watches"][:1]
                    out = json.dumps(got)
                return code, out
            oc_switchboard.VERB, real = partial, oc_switchboard.VERB
        try:
            result = execute(runtime)
        finally:
            b.fail.pop("return-arm", None)
            if answer is None:
                oc_switchboard.VERB = real
        assert result["wait_owner"] == "caller" and result["arming_failure"]["armed"] is False, name
        assert sorted(t for _, t, _ in runtime.waited) == ["cc-created-1", "cc-created-2"], name
        waits = result["waits"]["observed"] + result["waits"]["remaining"]
        assert sorted(w["target"] for w in waits) == ["cc-created-1", "cc-created-2"], name
        assert all(w["rearm"].endswith(f"seat wait {w['target']} --max 3000") for w in waits), name
        assert len(runtime.started) == 2, name                     # nothing started again, nothing cancelled


def test_support_noop_does_not_disturb_primary_watch(tmp_path, switchboard, monkeypatch):
    """§9.1 row, primary plus support without a relay, at the same real boundary: the support's explicit ``none``
    rule queues its one factual line, creates no DECISION, start or commitment, and leaves the primary's watch and
    its arm intact (no claim, no close, no re-arm)."""
    b = switchboard
    stage_two(b)
    then = {"schema_version": 1, "waits": [], "rules": [
        {"id": "support noted", "after": "job:two",
         "when": {"source": "native_last_line", "equals": "done [ap:SUPPORT]"}, "action": {"kind": "none"}}]}
    runtime = SwitchboardRuntime(tmp_path / "support")
    fanout(runtime, then=then)
    adopt(runtime)
    result = execute(runtime)
    assert result["wait_owner"] == "Switchboard" and runtime.waited == []
    rows = {w["target"]: w for w in return_rows(b.store)}
    primary, support = rows["cc-created-1"], rows["cc-created-2"]
    notes_before = set(runtime.notes)

    # the support returns: its own route child matches the explicit none
    engine_base.ended(b.store, "cc-created-2", program=PROG, at=engine_base.T0 + 60)
    b.sb.step(engine_base.T0 + 61)
    spawned, = b.spawns
    turn = TurnEnd("done", None, (), {"record": {"last_input_uuid": "in-1"},     # the Claude host's result shape
                                      "result": {"origin": "user", "result": "done [ap:SUPPORT]", "cursor": "c-1"}})
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: turn)
    row = return_actions._row(b.store, spawned["id"], by_id=True)
    with b.store.once(row["key"]) as act:
        said = return_lanes.route_action(b.store, row, act, now=engine_base.T0 + 120)
    assert "support noted" in said
    line, = digest.queued(b.store, PROG)                       # queued for the Conductor's next real message
    assert "support noted" in line["text"] and line["source_key"]
    after = {w["id"]: w for w in watches.live(b.store)}
    assert support["id"] not in after or after[support["id"]]["episode"]["state"] == "handled"
    # no DECISION, start or commitment; nobody woken
    assert set(runtime.notes) == notes_before and not any("DECISION" in n for n, _ in runtime.notes.values())
    assert commitments.live(b.store, PROG) == []
    assert [a for a in b.store.read("SELECT kind FROM sb_actions") if a["kind"] != "route_return"] == []
    assert len(runtime.started) == 2
    # the primary's watch, arm and (absent) claim are exactly as armed
    kept = after[primary["id"]]
    assert kept["state"] == primary["state"] and not kept.get("episode")
    assert kept["return_arms"] == primary["return_arms"]
