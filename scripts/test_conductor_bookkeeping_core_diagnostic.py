"""The ordered-core refusal names its first mismatch (Desk-176 DR-20261205-056,
contract [ap:RTL1XQ]): every DISPATCH SCHEMA check 4 site says which input index
differs, the expected and supplied entries' keys there, and any required core
entries missing from the end. The refusals, their codes and the comparison
itself stay exactly as they were; only the message gains the detail."""
import asyncio
import copy

import pytest

import conductor_bookkeeping as B
from test_conductor_bookkeeping_forms import dispatch, fenced, run_block
from test_oc_step import StepRuntime, full_job, install, start_for


def plan(runtime):
    return asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))


def test_create_supplied_inputs_name_the_first_difference(tmp_path):
    runtime = StepRuntime(tmp_path)
    job = full_job()
    job["dispatch"]["inputs"] = [{"ap": "[ap:SPEC]", "how": "subtree"}]
    install(runtime, run_block(next=job, start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the supplied inputs do not preserve the derived ordered core" in message
    assert "first difference at index 0" in message
    assert "expected {ap: [ap:SPEC], how: note, version: rev 3}" in message
    assert "supplied {ap: [ap:SPEC], how: subtree}" in message
    assert error.value.code == "malformed_input"
    assert not runtime.calls and not runtime.started


def test_create_supplied_inputs_name_the_missing_trailing_entries(tmp_path):
    runtime = StepRuntime(tmp_path)
    job = full_job()
    job["dispatch"]["inputs"] = []
    install(runtime, run_block(next=job, start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the supplied inputs do not preserve the derived ordered core" in message
    assert "1 required core entry is missing from the end: " \
           "index 0 {ap: [ap:SPEC], how: note, version: rev 3}" in message
    assert error.value.code == "malformed_input"


def test_create_supplied_inputs_name_a_note_versus_subtree_account_child(tmp_path):
    # The [ap:6ABSBU] shape: a result with an account child enters the derived
    # core as how: subtree; the dispatch supplied it as how: note and the
    # refusal must name that entry, not one opaque sentence.
    runtime = StepRuntime(tmp_path)
    runtime.notes["[ap:SUB]"] = "[ap:SUB] 📁 Unit 9", "The prompted leg's own scope."
    runtime.parents["[ap:SUB]"] = "[ap:PROG]"
    runtime.notes["[ap:RES]"] = "[ap:RES] ⚖️ RESULT · leg work · done · @25c090b2", "The leg's result."
    runtime.parents["[ap:RES]"] = "[ap:PROG]"
    runtime.notes["[ap:RESA]"] = "[ap:RESA] 🗣️ For the human · leg work", "The account."
    runtime.parents["[ap:RESA]"] = "[ap:RES]"
    job = full_job()
    job["dispatch"]["inputs"] = [
        {"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"},
        {"ap": "[ap:OLD]", "how": "note"},
        {"ap": "[ap:RES]", "how": "note"},
    ]
    install(runtime, run_block(scope="[ap:SUB]", next=job, start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the supplied inputs do not preserve the derived ordered core" in message
    assert "first difference at index 2" in message
    assert "expected {ap: [ap:RES], how: subtree}" in message
    assert "supplied {ap: [ap:RES], how: note}" in message
    assert error.value.code == "malformed_input"


def test_existing_socket_inputs_name_the_first_difference(tmp_path):
    runtime = StepRuntime(tmp_path)
    ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "subtree"}])
    runtime.notes["[ap:SOCKET]"] = "[ap:SOCKET] Pre-made socket", fenced({"dispatch": ticket})
    install(runtime, run_block(next={"mode": "existing", "form": "full", "handle": "[ap:SOCKET]"},
                               start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the existing socket's inputs do not preserve the derived ordered core" in message
    assert "first difference at index 0" in message
    assert "expected {ap: [ap:SPEC], how: note, version: rev 3}" in message
    assert "supplied {ap: [ap:SPEC], how: subtree}" in message
    assert error.value.code == "malformed_input"
    assert not runtime.calls and not runtime.started


def test_existing_socket_inputs_name_the_missing_trailing_entries(tmp_path):
    runtime = StepRuntime(tmp_path)
    ticket = dispatch(inputs=[])
    runtime.notes["[ap:SOCKET]"] = "[ap:SOCKET] Pre-made socket", fenced({"dispatch": ticket})
    install(runtime, run_block(next={"mode": "existing", "form": "full", "handle": "[ap:SOCKET]"},
                               start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the existing socket's inputs do not preserve the derived ordered core" in message
    assert "1 required core entry is missing from the end: " \
           "index 0 {ap: [ap:SPEC], how: note, version: rev 3}" in message
    assert error.value.code == "malformed_input"


def test_prompt_for_owed_core_names_the_first_difference(tmp_path):
    runtime = StepRuntime(tmp_path)
    job = full_job()
    job["dispatch"]["role"] = "PROMPT_AUTHOR"
    inner = copy.deepcopy(full_job()["dispatch"])
    inner["inputs"] = [{"ap": "[ap:SPEC]", "how": "subtree"}]
    job["dispatch"]["prompt_for"] = inner
    install(runtime, run_block(next=job, start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the prompt_for's inputs do not preserve the derived ordered core" in message
    assert "first difference at index 0" in message
    assert "expected {ap: [ap:SPEC], how: note, version: rev 3}" in message
    assert "supplied {ap: [ap:SPEC], how: subtree}" in message
    assert error.value.code == "dispatch_invalid"
    assert not runtime.calls and not runtime.started


def test_prompt_for_owed_core_names_the_missing_trailing_entries(tmp_path):
    runtime = StepRuntime(tmp_path)
    job = full_job()
    job["dispatch"]["role"] = "PROMPT_AUTHOR"
    inner = copy.deepcopy(full_job()["dispatch"])
    inner["inputs"] = []
    job["dispatch"]["prompt_for"] = inner
    install(runtime, run_block(next=job, start=start_for()))
    with pytest.raises(B.BookkeepingError) as error:
        plan(runtime)
    message = str(error.value)
    assert "DISPATCH SCHEMA check 4: the prompt_for's inputs do not preserve the derived ordered core" in message
    assert "1 required core entry is missing from the end: " \
           "index 0 {ap: [ap:SPEC], how: note, version: rev 3}" in message
    assert error.value.code == "dispatch_invalid"


def test_exact_core_supplied_still_passes(tmp_path):
    # Control: the comparison itself is unchanged; an exact core still plans.
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    planned = plan(runtime)
    assert planned["jobs"][0]["derived"]["inputs"] == [{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}]


def test_extra_supplied_entries_beyond_the_core_still_pass(tmp_path):
    # Control: supplied[:len(expected)] == expected stays the whole condition;
    # trailing entries beyond the derived core were never a refusal.
    runtime = StepRuntime(tmp_path)
    job = full_job()
    job["dispatch"]["inputs"] = [{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"},
                                 {"ap": "[ap:OLD]", "how": "note"}]
    install(runtime, run_block(next=job, start=start_for()))
    planned = plan(runtime)
    assert planned["jobs"][0]["derived"]["inputs"] == [{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}]
