"""S8 uses fixture stores only: finished inputs, journal-first repeats and Library packs."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

import conductor_bookkeeping as B
import oc_handoff
import oc_step
from test_conductor_bookkeeping_forms import run_block
from test_oc_handoff import HandoffRuntime, request_for
from test_oc_step import StepRuntime, full_job, install, start_for


@pytest.fixture(params=["step", "handoff"])
def operation(tmp_path, request):
    kind = request.param
    runtime = HandoffRuntime(tmp_path) if kind == "handoff" else StepRuntime(tmp_path)
    if kind == "handoff":
        authored = request_for(runtime)

        def invoke():
            return asyncio.run(B.execute_handoff("[ap:PROG]", authored, runtime=runtime))
    else:
        install(runtime, run_block(next=full_job(), start=start_for()))

        def invoke():
            return asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    return kind, runtime, invoke


def test_finish_cuts_only_after_final_publication_and_keeps_identity(operation, monkeypatch):
    kind, runtime, invoke = operation
    publish, accepted = B.publish_receipt, {}

    async def publication(journal, **kwargs):
        saved = json.loads(journal.input_path.read_text())
        assert "tree" in saved["plan"]["context"]
        accepted["input"] = copy.deepcopy(saved)
        return await publish(journal, **kwargs)

    monkeypatch.setattr(B, "publish_receipt", publication)
    result = invoke()
    assert result["outcome"] == "completed"
    saved = json.loads(Path(result["journal"]).with_name("input.json").read_text())
    original = accepted["input"]
    assert saved["identity"] == original["identity"]
    assert saved["input_sha256"] == original["input_sha256"] == result["input_sha256"]
    assert saved["submitted"] == original["submitted"]
    assert saved["plan"] == {
        "kind": kind, "program": original["plan"]["program"],
        "context": {"root": {key: original["plan"]["context"]["root"].get(key)
                             for key in ("id", "ap_id")}},
        "page": original["plan"].get("page"),
        "instruction": original["identity"][1], "operation": original["identity"][2],
    }
    assert result["finished_at"]
    assert json.loads(Path(result["journal"]).read_text()) == result
    assert runtime.journal_directory == Path(result["journal"]).parents[2]


def test_completed_repeat_reads_journal_before_input_and_builds_no_journal(operation, monkeypatch):
    kind, runtime, invoke = operation
    first = invoke()
    before = copy.deepcopy(runtime.applied)
    original_read = Path.read_text

    def read(path, *args, **kwargs):
        assert path.name != "input.json", "A finished repeat must not read its input."
        return original_read(path, *args, **kwargs)

    def forbidden(*args, **kwargs):
        raise AssertionError("A finished repeat must return before constructing or executing a plan.")

    monkeypatch.setattr(Path, "read_text", read)
    for name in ("OperationJournal", "plan_step", "plan_handoff", "_flush_observations",
                 "_carry_handoff_observations", "publish_receipt"):
        monkeypatch.setattr(B, name, forbidden)
    repeated = invoke()
    assert repeated == first and runtime.applied == before
    adapter = oc_step if kind == "step" else oc_handoff
    assert adapter.render(repeated) == adapter.render(first)


@pytest.mark.parametrize("kind", ["step", "handoff"])
def test_constructor_refuses_identity_only_input_loudly(tmp_path, kind):
    identity = {"kind": kind, "program": "[ap:PROG]",
                "context": {"root": {"id": "[ap:PROG]", "ap_id": "[ap:PROG]"}},
                "page": "[ap:PAGE]" if kind == "step" else None,
                "instruction": "[ap:PAGE]" if kind == "step" else 3, "operation": "finished"}
    with pytest.raises(B.BookkeepingError, match="cut|identity"):
        B.OperationJournal(identity, directory=tmp_path)
    assert not list(tmp_path.iterdir())


def test_initialize_refuses_a_cut_input_even_for_an_existing_full_plan(tmp_path):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    journal = B.OperationJournal(plan, directory=tmp_path)
    journal.initialize()
    saved = json.loads(journal.input_path.read_text())
    saved["plan"]["context"].pop("tree")
    journal.input_path.write_text(json.dumps(saved))
    with pytest.raises(B.BookkeepingError, match="cut|identity"):
        journal.initialize()


def test_unfinished_input_stays_whole_until_its_existing_operation_finishes(tmp_path):
    runtime = StepRuntime(tmp_path)
    runtime.wait_code = 2
    install(runtime, run_block(next=full_job(), start=start_for()))
    first = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    path = Path(first["journal"]).with_name("input.json")
    assert first["outcome"] == "still running"
    assert "tree" in json.loads(path.read_text())["plan"]["context"]
    runtime.wait_code = 0
    completed = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert completed["outcome"] == "completed" and len(runtime.started) == 1
    assert "tree" not in json.loads(path.read_text())["plan"]["context"]
