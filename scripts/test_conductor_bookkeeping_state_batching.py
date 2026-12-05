"""The step's state phases write one governed batch per phase (Desk-161 DR-20261205-026).

Each test names its red-first status: RED at base means it fails on today's per-field
exact_edit loop because the batch form it asserts does not exist there; CONTROL means the
guarantee already holds on the per-field path and must keep holding once phases batch."""
import pytest

from test_conductor_bookkeeping_effects import Interrupted, engine
from test_conductor_bookkeeping_forms import run_block
from test_oc_step import (Chain2R3Runtime, StepRuntime, _chain2_replace_state, execute, full_job,
                          install, start_for)

B = engine()


def _state_writes(runtime):
    return [(params, invocation) for family, verb, params, invocation in runtime.calls
            if (family, verb) == ("node", "edit") and params.get("node_handle") == "[ap:STATE]"]


def _batch_writes(runtime):
    return [(params, invocation) for params, invocation in _state_writes(runtime)
            if "note_edits" in params]


def _phases(result):
    return sorted(key for key in result if isinstance(key, str) and key.startswith("state phase "))


def test_one_governed_write_per_state_phase(tmp_path):
    """(5) RED at base: every phase's field edits travel as exactly one keyed note_edits
    write on the state note, carrying exactly that phase's planned per-field witnesses, and
    the only other state-note writes are the phases' own titles."""
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    phases = _phases(result)
    assert len(phases) == 4, phases  # state before start, start id main known, start id main accepted, record and human
    batches = _batch_writes(runtime)
    assert len(batches) == 4, f"expected one batch write per phase, saw {len(batches)}"
    titles = [params for params, _ in _state_writes(runtime) if "note_edits" not in params]
    assert batches and all(params["note_edits"] for params, _ in batches)
    assert all("name" in params for params in titles), "a state-note write outside the batch and title forms"
    for key in phases:
        batch = next(params for params, _ in batches
                     if params["note_edits"] == [{"search": edit["search"], "replace": edit["replace"]}
                                                 for edit in result[key]["edits"]])
        assert batch["node_handle"] == "[ap:STATE]"


def test_fanout_phases_batch_per_phase(tmp_path):
    """(5, fan-out) RED at base: a two-job fan-out's phases each send one batch — the
    state-before-start batch carries every assignment-row edit, and each job's start-id
    phase batches its own row fields."""
    runtime = StepRuntime(tmp_path)
    run = run_block(next=[full_job(key="one"), full_job(key="two")],
                    start=[start_for("one"), start_for("two")])
    install(runtime, run, briefing="### Job · one\nDo the first job.\n### Job · two\nDo the second job.")
    result = execute(runtime)
    assert result["outcome"] == "completed"
    phases = _phases(result)
    assert len(phases) == 6, phases
    batches = _batch_writes(runtime)
    assert len(batches) == 6, f"expected one batch per phase, saw {len(batches)}"
    assert len(batches[0][0]["note_edits"]) == len(result["state phase state before start"]["edits"])


def test_lost_batch_reply_reconciles_from_the_live_note_and_never_starts_twice(tmp_path):
    """(1a) RED at base: the batch write applies and its reply is lost; the first pass stays
    unknown, the resume proves every field's after-state on the live note without rewriting,
    and the start runs exactly once across repeats."""
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.lost.add("edit")
    first = execute(runtime)
    assert first["outcome"] == "unknown" and not runtime.started
    assert first["pending"]["state before start field batch"]["outcome"] == "unknown"
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    assert len(_batch_writes(runtime)) == len(_phases(result)) == 4, "an unknown batch is reconciled, not rewritten"
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert state["in_flight"][0]["status"] == "running" and state["in_flight"][0]["session_id"] == "cc-created-1"
    third = execute(runtime)
    assert third["outcome"] == "completed" and len(runtime.started) == 1


class UnreachableBatch(StepRuntime):
    """The batch send never reaches the daemon once (constructed outage, nothing applied)."""

    def __init__(self, directory):
        super().__init__(directory)
        self.refuse = 1

    async def call(self, family, verb, params, *, invocation_id=None):
        if self.refuse and verb == "edit" and "note_edits" in params:
            self.refuse -= 1
            raise ConnectionError("The batch write never reached the daemon (constructed outage).")
        return await super().call(family, verb, params, invocation_id=invocation_id)


def test_unreachable_batch_send_resends_under_its_stored_invocation_key(tmp_path):
    """(1b) RED at base (the batch-form assertions; the keyed recovery mechanics are the
    preserved control): a send that never applied is re-sent on the resume under the same
    stored invocation key; the phase completes and the start runs once."""
    runtime = UnreachableBatch(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    first = execute(runtime)
    assert first["outcome"] == "unknown" and not runtime.started
    key = first["effects"]["state before start field batch"]["invocation_id"]
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    assert result["effects"]["state before start field batch"]["invocation_id"] == key
    assert len(_batch_writes(runtime)) == len(_phases(result)) == 4


def test_half_proved_batch_stays_unknown_and_never_starts(tmp_path):
    """(1c) RED at base: after a lost batch reply an external edit moves one field back to
    its before bytes; the note is provably between before and after, so the phase stays
    unknown, nothing is rewritten, and no start ever runs."""
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.lost.add("edit")
    first = execute(runtime)
    assert first["outcome"] == "unknown" and not runtime.started
    saved = first["state phase state before start"]
    edit = saved["edits"][-1]  # version and updated travel last: this is the batch's own version bump
    name, note = runtime.notes["[ap:STATE]"]
    if edit["replace"] in note:  # the batch applied whole; undo exactly one field's bytes
        runtime.notes["[ap:STATE]"] = name, note.replace(edit["replace"], edit["search"], 1)
    second = execute(runtime)
    assert second["outcome"] == "unknown" and not runtime.started
    assert second["pending"]["state before start field batch"]["outcome"] == "unknown"
    assert len(_batch_writes(runtime)) == 1, "a half-proved batch is never rewritten or certified whole"


def test_disjoint_live_edit_between_read_and_write_is_preserved(tmp_path):
    """(2) CONTROL (passes at base and on the batch): a disjoint edit lands between the
    phase's planning read and the write; the phase completes, every field lands, and the
    disjoint bytes survive verbatim."""
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    armed = {"fired": False}
    plain_call = runtime.call

    async def disjoint_call(family, verb, params, *, invocation_id=None):
        if verb == "edit" and params.get("node_handle") == "[ap:STATE]" and not armed["fired"]:
            armed["fired"] = True
            name, note = runtime.notes["[ap:STATE]"]
            runtime.notes["[ap:STATE]"] = name, note + "\nA human line outside the record.\n"
        return await plain_call(family, verb, params, invocation_id=invocation_id)

    runtime.call = disjoint_call
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    name, final = runtime.notes["[ap:STATE]"]
    assert "A human line outside the record.\n" in final
    state = B._record(final, "conductor_state")
    assert state["in_flight"][0]["status"] == "running" and state["in_flight"][0]["session_id"] == "cc-created-1"


def test_owned_field_conflict_against_the_planning_baseline_stays_unknown(tmp_path):
    """(3) CONTROL: an owned field edited after planning refuses the phase at planning time
    with outcome unknown and zero writes; once the human reverts, the repeat completes and
    starts exactly once."""
    runtime = Chain2R3Runtime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    original = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state").get("next_step")
    runtime.edit_once = ("next_step", "A human edited the next step after planning.")
    first = execute(runtime)
    assert first["outcome"] == "unknown" and not runtime.started
    assert first["pending"]["state before start"]["outcome"] == "unknown"
    assert not _state_writes(runtime), "the owned-field conflict refuses at planning, before any write"
    _chain2_replace_state(runtime, "[ap:STATE]", "conductor_state", "next_step", original)
    second = execute(runtime)
    assert second["outcome"] == "completed" and len(runtime.started) == 1
    assert B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["next_step"] == "Collect the next leg."


@pytest.mark.parametrize("boundary", ["after intent", "after acknowledgement"])
def test_resume_part_way_through_a_phase_completes_with_one_write(tmp_path, boundary):
    """(4) RED at base: the phase is interrupted inside its batch — after the intent is
    durable but before the send, and after the acknowledgement but before verification —
    and the resume completes the phase with that one write and exactly one start."""
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.stop_at = boundary, "state before start field batch"
    with pytest.raises(Interrupted):
        execute(runtime)
    assert runtime.stopped
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    key = result["effects"]["state before start field batch"]["invocation_id"]
    sends = [invocation for params, invocation in _batch_writes(runtime) if invocation == key]
    assert len(sends) == 1, "the resumed phase sent its batch exactly once"


# --- W1 ([ap:6ZY3DD], item W1): the readback and reconcile decide on the phase's own
# --- fields only. A change to a top-level record field no phase edits must never wedge
# --- the step. Shapes copied from the focused audit's adversarial cases
# --- (cost-plan-039/step-state-batching-focused), never imported. ---


def _state_note_write(verb, params):
    return verb == "edit" and params.get("node_handle") == "[ap:STATE]" and (
        params.get("note_edits") is not None or params.get("note_search") is not None)


def _live_state(runtime):
    return B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")


class HookRuntime(StepRuntime):
    """The shipped double, plus one one-shot hook that runs just before the first
    state-note write reaches the daemon (after the phase's planning read)."""

    def __init__(self, directory):
        super().__init__(directory)
        self.before_state_write = None

    async def call(self, family, verb, params, *, invocation_id=None):
        if _state_note_write(verb, params) and self.before_state_write:
            hook, self.before_state_write = self.before_state_write, None
            hook()
        return await super().call(family, verb, params, invocation_id=invocation_id)


def test_disjoint_in_record_field_between_planning_and_send_completes(tmp_path):
    """(W1 B1) RED at 809ed51e: a concurrent writer changes a top-level field no phase
    edits (cost_so_far) between the phase's planning read and its batch send; the step
    completes with exactly one start and the changed value survives."""
    runtime = HookRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    other = "A concurrent writer recorded a new cost."
    runtime.before_state_write = lambda: _chain2_replace_state(
        runtime, "[ap:STATE]", "conductor_state", "cost_so_far", other)
    first = execute(runtime)
    second = execute(runtime)
    assert _live_state(runtime)["cost_so_far"] == other
    assert first["outcome"] == "completed" and len(runtime.started) == 1
    assert second["outcome"] == "completed" and len(runtime.started) == 1


class StopAfterPlanning(HookRuntime):
    def checkpoint(self, boundary, effect, journal):
        if boundary == "before intent" and effect.startswith("state before start field") and not self.stopped:
            self.stopped = True
            raise Interrupted(f"Stopped at {boundary} for {effect}.")
        return super().checkpoint(boundary, effect, journal)


def test_disjoint_in_record_field_while_stopped_after_planning_then_resume(tmp_path):
    """(W1 B2) RED at 809ed51e: the step stops at the batch's before intent, the disjoint
    in-record field changes while it is stopped, and the same id resumes; it completes
    with exactly one start and the changed value survives ('preserving disjoint live
    fields on resume')."""
    runtime = StopAfterPlanning(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    with pytest.raises(Interrupted):
        execute(runtime)
    assert runtime.stopped
    other = "A concurrent writer recorded a new cost while the step was stopped."
    _chain2_replace_state(runtime, "[ap:STATE]", "conductor_state", "cost_so_far", other)
    first = execute(runtime)
    second = execute(runtime)
    assert _live_state(runtime)["cost_so_far"] == other
    assert first["outcome"] == "completed" and len(runtime.started) == 1
    assert second["outcome"] == "completed" and len(runtime.started) == 1


class UnreachableOnce(HookRuntime):
    def __init__(self, directory):
        super().__init__(directory)
        self.refuse = 1

    async def call(self, family, verb, params, *, invocation_id=None):
        if self.refuse and _state_note_write(verb, params):
            self.refuse -= 1
            raise ConnectionError("Constructed outage: the first state-note write never reached the daemon.")
        return await super().call(family, verb, params, invocation_id=invocation_id)


def test_unsent_batch_resends_under_its_stored_key_after_a_disjoint_in_record_field(tmp_path):
    """(W1 C) RED at 809ed51e: the batch send never reaches the daemon (the call raises),
    the disjoint in-record field changes, and the same id resumes; the batch is resent
    under its stored invocation key, completes, and starts exactly once."""
    runtime = UnreachableOnce(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    first = execute(runtime)
    assert first["outcome"] == "unknown" and not runtime.started
    key = first["effects"]["state before start field batch"]["invocation_id"]
    other = "A concurrent writer recorded a new cost after the lost send."
    _chain2_replace_state(runtime, "[ap:STATE]", "conductor_state", "cost_so_far", other)
    second = execute(runtime)
    third = execute(runtime)
    assert _live_state(runtime)["cost_so_far"] == other
    assert second["outcome"] == "completed" and len(runtime.started) == 1
    assert third["outcome"] == "completed" and len(runtime.started) == 1
    assert second["effects"]["state before start field batch"]["invocation_id"] == key
    sends = [invocation for params, invocation in _batch_writes(runtime) if invocation == key]
    assert len(sends) == 1, "the batch traveled exactly once under its stored invocation key"
