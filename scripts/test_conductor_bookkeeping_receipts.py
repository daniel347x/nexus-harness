"""Completed bookkeeping receipts freeze only after their final exact publication; all daemons are fakes."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

import conductor_bookkeeping as B
from test_conductor_bookkeeping_forms import run_block
from test_oc_handoff import HandoffRuntime, request_for
from test_oc_step import StepRuntime, full_job, install, start_for


@pytest.fixture(params=["step", "handoff"])
def operation(tmp_path, request):
    command = request.param
    runtime = HandoffRuntime(tmp_path) if command == "handoff" else StepRuntime(tmp_path)
    if command == "handoff":
        authored = request_for(runtime)

        def invoke():
            return asyncio.run(B.execute_handoff("[ap:PROG]", authored, runtime=runtime))
    else:
        install(runtime, run_block(next=full_job(), start=start_for()))

        def invoke():
            return asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    return command, runtime, invoke


def test_completed_receipt_freezes_after_the_last_publication_and_card_or_wait(operation, monkeypatch):
    command, runtime, invoke = operation
    publish, exact_edit, call = B.publish_receipt, B.exact_edit, runtime.call
    trace, current = [], {}

    async def publication(journal, **kwargs):
        current["journal"] = journal
        trace.append(("publication", kwargs.get("final", False)))
        return await publish(journal, **kwargs)

    async def publication_edit(journal, name, **kwargs):
        before = None
        if name.startswith("receipt publication"):
            block = B._record(kwargs["replacement"], "conductor_run")
            before = next(row for row in block["steps"] if row["name"] == "receipt")
            current["serialized receipt row"] = copy.deepcopy(before)
        result = await exact_edit(journal, name, **kwargs)
        if before is not None:
            _name, live = await runtime.wf.read_note(kwargs["target"])
            after = B._record(live, "conductor_run")
            assert next(row for row in after["steps"] if row["name"] == "receipt") == before
        return result

    async def boundary(family, verb, params, **kwargs):
        if verb == "freeze" and "Conductor run ·" in runtime.notes[params["handles"][0]][0]:
            journal = current["journal"]
            receipt = journal.data["produce"]["receipt"]
            assert params["handles"] == [receipt] and params["basis"] == "write_once"
            assert journal.data["outcome"] == "completed"
            published = B._record(runtime.notes[receipt][1], "conductor_run")
            assert published == journal.summary()
            current["receipt row"] = next(row for row in published["steps"] if row["name"] == "receipt")
            assert current["receipt row"] == current["serialized receipt row"]
            if command == "handoff":
                assert runtime.cards and any(event[0] == "card" for event in runtime.events)
            else:
                assert runtime.waited and runtime.events[-1].startswith("wait ")
            trace.append(("receipt freeze", True))
        return await call(family, verb, params, **kwargs)

    monkeypatch.setattr(B, "publish_receipt", publication)
    monkeypatch.setattr(B, "exact_edit", publication_edit)
    runtime.call = boundary
    result = invoke()
    receipt = result["produce"]["receipt"]
    assert result["outcome"] == "completed" and receipt in runtime.frozen
    assert trace[-2:] == [("publication", True), ("receipt freeze", True)]
    journal = B.OperationJournal(json.loads(Path(result["journal"]).with_name("input.json").read_text())["plan"],
                                 directory=runtime.journal_directory)
    journal.initialize()
    assert B._record(runtime.notes[receipt][1], "conductor_run") == journal.summary()
    assert current["receipt row"] == next(row for row in journal.summary()["steps"] if row["name"] == "receipt")
    assert not any(effect["name"].startswith("receipt publication") for effect in journal.summary()["effects"])


@pytest.mark.parametrize("outcome", ["still running", "failed", "unknown"])
def test_non_completed_pass_leaves_its_receipt_writable(tmp_path, outcome):
    if outcome == "unknown":
        runtime = HandoffRuntime(tmp_path)
        runtime.launch_result = {"status": "unknown", "error": "The successor is not yet established."}
        authored = request_for(runtime)
        result = asyncio.run(B.execute_handoff("[ap:PROG]", authored, runtime=runtime))
    else:
        runtime = StepRuntime(tmp_path)
        install(runtime, run_block(next=full_job(), start=start_for()))
        runtime.wait_code = 2 if outcome == "still running" else 1
        result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert result["outcome"] == outcome
    receipt = result["produce"]["receipt"]
    assert receipt not in runtime.frozen and "#frozen" not in runtime.notes[receipt][0]


@pytest.mark.parametrize("command", ["step", "handoff"])
def test_other_failed_and_unknown_passes_leave_receipts_writable(tmp_path, command):
    if command == "step":
        runtime = StepRuntime(tmp_path)
        runtime.fail_start = "main"
        install(runtime, run_block(next=full_job(), start=start_for()))
        result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
        expected = "unknown"
    else:
        runtime = HandoffRuntime(tmp_path)
        authored = request_for(runtime)

        async def failed_check(*args, **kwargs):
            return {"errors": [{"message": "A known record check failure."}]}

        runtime.check_records = failed_check
        result = asyncio.run(B.execute_handoff("[ap:PROG]", authored, runtime=runtime))
        expected = "failed"
    assert result["outcome"] == expected and result["produce"]["receipt"] not in runtime.frozen


def test_stale_receipt_of_a_completed_pass_stays_writable_and_logs_why(operation, monkeypatch):
    _command, runtime, invoke = operation
    exact_edit = B.exact_edit

    async def stale_publication(journal, name, **kwargs):
        if name.startswith("receipt publication"):
            # An older publication intent kept its next-action text (U1-X1-H1), not a missing receipt row.
            stale = B._record(kwargs["replacement"], "conductor_run")
            stale["next"] = "An earlier pass's next action."
            kwargs["replacement"] = B._fenced({"conductor_run": stale}).rstrip("\n")
        return await exact_edit(journal, name, **kwargs)

    monkeypatch.setattr(B, "exact_edit", stale_publication)
    result = invoke()
    receipt = result["produce"]["receipt"]
    assert result["outcome"] == "completed"
    published = B._record(runtime.notes[receipt][1], "conductor_run")
    assert published["outcome"] == "completed" and published["next"] != result["next"]
    journal = B.OperationJournal(json.loads(Path(result["journal"]).with_name("input.json").read_text())["plan"],
                                 directory=runtime.journal_directory)
    journal.initialize()
    assert {**published, "next": result["next"]} == journal.summary()  # The row matches; only stale next-action text differs.
    assert receipt not in runtime.frozen
    assert "conductor_run block differs from journal.summary()" in Path(result["journal"]).with_name("process.log").read_text()


@pytest.mark.parametrize("mode", ["none", "self"])
def test_return_page_and_human_child_stay_writable_for_the_worker_and_html(tmp_path, mode):
    runtime = StepRuntime(tmp_path, quick=True)
    next_job = {"mode": "none"} if mode == "none" else {"mode": "self", "form": "quick"}
    install(runtime, run_block(next=next_job, start=None if mode == "none" else start_for(command="seat.quick")))
    result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert result["outcome"] == "completed"
    human, receipt = result["produce"]["human"], result["produce"]["receipt"]
    assert receipt in runtime.frozen and "[ap:PAGE]" not in runtime.frozen and human not in runtime.frozen
    assert runtime.parents[human] == runtime.parents[receipt] == "[ap:PAGE]"
    old = runtime.notes[human][1]
    reply = asyncio.run(runtime.call("node", "edit", {
        "node_handle": human, "note_search": old, "note_replace": old + "\nHTML report → the later landing.\n"}))
    assert reply["edits_applied"] == 1
    if mode == "self":
        old = runtime.notes["[ap:PAGE]"][1]
        runtime.receipts.pop(None, None)
        reply = asyncio.run(runtime.call("node", "edit", {
            "node_handle": "[ap:PAGE]", "note_search": old, "note_replace": old + "\n## Result\nThe worker's result.\n"}))
        assert reply["edits_applied"] == 1


def test_completed_repeat_is_read_only_unless_its_receipt_changes_then_thaws_edits_and_refreezes(operation):
    _command, runtime, invoke = operation
    first = invoke()
    receipt = first["produce"]["receipt"]
    writes = copy.deepcopy(runtime.applied)
    again = invoke()
    assert again["outcome"] == "completed" and runtime.applied == writes
    assert receipt in runtime.frozen
    path = Path(first["journal"])
    data = json.loads(path.read_text())
    data["next"] = "A later completed pass has new receipt facts."
    path.write_text(json.dumps(data))
    sent, call = [], runtime.call

    async def boundary(family, verb, params, **kwargs):
        sent.append((verb, copy.deepcopy(params)))
        return await call(family, verb, params, **kwargs)

    runtime.call = boundary
    updated = invoke()
    changed = [(verb, params) for verb, params in sent
               if params.get("node_handle") == receipt or receipt in params.get("handles", [])]
    assert [verb for verb, _params in changed] == ["unfreeze", "edit", "freeze"]
    assert changed[0][1]["handles"] == changed[-1][1]["handles"] == [receipt]
    assert updated["outcome"] == "completed" and receipt in runtime.frozen
    assert B._record(runtime.notes[receipt][1], "conductor_run")["next"] == data["next"]
