"""U1 P2 fault injection uses real journal files and controlled Workflowy replies."""
import asyncio
import copy
import importlib
import json
import uuid
from collections import Counter
from pathlib import Path

import pytest
import yaml

from test_conductor_bookkeeping_forms import ReadRuntime, fenced, handoff_request, page, run_block


@pytest.fixture(autouse=True)
def _legacy_handoff_boundary(monkeypatch):
    """Import the explicit legacy-double boundary only at fixture time, avoiding the fixture modules' cycle."""
    from test_oc_handoff import _legacy_room_seam
    yield from _legacy_room_seam.__wrapped__(monkeypatch)


def engine():
    return importlib.import_module("conductor_bookkeeping")


@pytest.fixture(autouse=True)
def _empty_engine_store(_private_engine_store):
    """W4-A Chain 1 Track B: `_context` now fails closed on a missing engine store (StoreError), so these
    offline tests seed their own schema-complete, tenure-empty store: no tenures is a complete empty history."""
    from fixtures.w1_fixtures import prepare_file_store
    prepare_file_store().close()


class Interrupted(BaseException):
    pass


async def legacy_inventory(runtime, program):
    """Read the complete archive-inclusive tree; request it uncapped (size_limit 0) and
    surface daemon refusals before projection. The program's earlier-record Docks are
    discovered through the existing oc_view_story owner (cut ledger, root-note lines,
    siblings), read archive-inclusively, and returned oldest first with their rows.
    The cut ledger's recorded placements (oc_archive_cut.recorded_placements) come back
    beside them as `placements` and each Dock's moved-root order as `dock_root_order`,
    for the history reader's virtual placement; an unreadable ledger keeps today's
    standard-error note and yields no placements. The retained-anchor order comes back
    beside them too as `retained_anchor_order`: for each archived subtree root the recorded
    placements name as an anchor, witnesses read by _retained_anchor_order from the root's
    own archive export and the snapshot the referring placement event cites — NEXUS's
    archive serving order is a display projection, and such an anchor stands at its
    witnessed gap among the live siblings, never at the display tail; evidence that fails a
    check is a named unavailable reason, never a refusal. A named Dock that cannot be read
    is a named preflight failure; a discovery source that cannot be read prints its note to
    standard error, never a refusal."""
    import sys
    from collections import defaultdict
    B = engine()
    from oc_archive_inventory import inventory_from_scry
    from oc_view_story import _earlier_records
    value = B._reply(await runtime.wf.call("node", "scry", {"root_handle": program, "allow_anchor_dock": True,
                                                    "include_archives": True, "size_limit": 0}))
    if value.get("success") is False or value.get("error"):
        error = value.get("error") or {}
        code = error.get("code", "inventory_unreadable") if isinstance(error, dict) else "inventory_unreadable"
        message = (error.get("message") or str(error)) if isinstance(error, dict) else str(error)
        raise B.BookkeepingError(f"Workflowy node.scry failed for {program} ({code}): {message}", code=code)
    terrain = inventory_from_scry(value)
    root_row = terrain["root"]
    rows, records, notes, missing = await _earlier_records(runtime.wf, root_row, {row["id"] for row in terrain["rows"]})
    for note in notes:
        print(note, file=sys.stderr)
    if missing:
        first = missing[0]
        raise B.BookkeepingError(
            f"The earlier-record Dock {first.get('handle') or first.get('dock')} could not be read: {first.get('reason')}",
            code="inventory_unreadable")
    ordered = B._earlier_record_order(records, root_row.get("note") or "")
    by_dock = defaultdict(list)
    for row in rows:
        by_dock[row["earlier_record"]["dock"]].append(row)
    nodes = [*terrain["rows"], *(row for record in ordered for row in by_dock.get(record["dock"], []))]
    try:
        from oc_archive_cut import ledger_read, recorded_placements
        events = ledger_read()
        placements, dock_order = recorded_placements(events, root_row["id"], root_row.get("ap_id"))
    except (OSError, UnicodeError, ValueError):
        events, placements, dock_order = [], {}, {}
    retained = B._retained_anchor_order(nodes, events, root_row["id"], root_row.get("ap_id"), placements)
    return {"root": root_row["id"],
            "nodes": nodes,
            "earlier_records": [record["handle"] for record in ordered],
            "placements": placements, "dock_root_order": dock_order,
            "retained_anchor_order": retained}

_BOOKKEEPING = engine()


class LegacyInventoryRuntime(_BOOKKEEPING.BookkeepingRuntime):
    """Test-only runtime exposing the legacy full inventory without changing production."""

    async def inventory(self, program):
        return await legacy_inventory(self, program)


class EffectRuntime(ReadRuntime):
    def __init__(self, *, quick=False):
        super().__init__(quick=quick)
        self._invocation_capable = True
        self.receipts, self.applied, self.calls = {}, Counter(), []
        self.frozen, self.parents = set(), {}
        self.lost, self.bad_ack = set(), None
        self.stop_at, self.stopped = None, False

    def checkpoint(self, boundary, effect, journal):
        if self.stop_at == (boundary, effect) and not self.stopped:
            self.stopped = True
            raise Interrupted(f"Stopped at {boundary} for {effect}.")

    async def children(self, parent):
        return [{"id": handle, "ap_id": handle, "name": self.notes[handle][0], "note": self.notes[handle][1]}
                for handle, owner in self.parents.items() if owner == parent]

    async def call(self, family, verb, params, *, invocation_id=None):
        if invocation_id is not None:
            from workflowy_invocation import validate_invocation_id
            validate_invocation_id(invocation_id)
        if verb == "resolve":
            return await super().call(family, verb, params)
        self.calls.append((family, verb, copy.deepcopy(params), invocation_id))
        if invocation_id in self.receipts:
            return copy.deepcopy(self.receipts[invocation_id])
        target = params.get("node_handle")
        if verb == "freeze.status":
            handle = params["handle"]
            return {"success": True, "detail": {"frozen_roots": [{"ap_id": handle, "contested": False}]
                                                if handle in self.frozen else []}}
        if target in self.frozen:
            return {"success": False, "error": {"code": "frozen_target", "outcome": "not_sent"}}
        if (family, verb) == ("anchor", "point.capture"):
            target = f"[ap:NEW{len(self.parents) + 1}]"
            self.parents[target] = params["parent_handle"]
            self.notes[target] = (f"{target} {params['name']}", params["content"])
            reply = {"success": True, "ap_id": target, "uuid": target}
        elif (family, verb) == ("node", "edit"):
            name, old = self.notes[target]
            if "name" in params:
                self.notes[target] = target + " " + params["name"], old
                reply = {"success": True}
                self.applied[(family, verb)] += 1
                self.receipts[invocation_id] = copy.deepcopy(reply)
                return reply
            if params.get("note_edits") is not None:
                # The daemon's batch form: every entry validates against the note as the
                # earlier entries leave it, one write applies only when all matched.
                assert "note" not in params and params.get("note_search") is None
                note, results, applied = old, [], 0
                for item in params["note_edits"]:
                    search = item["search"]
                    count = note.count(search)
                    results.append({"matched": count == 1, "index": note.find(search)})
                    if count == 1:
                        note = note.replace(search, item.get("replace") or "", 1)
                        applied += 1
                if params["note_edits"] and applied == len(params["note_edits"]):
                    self.notes[target] = name, note
                reply = {"success": True, "edits_applied": applied if applied == len(params["note_edits"]) else 0,
                         "edit_results": results}
                if self.bad_ack:
                    reply.update(self.bad_ack)
            else:
                search, replacement = params.get("note_search"), params.get("note_replace")
                assert search is not None and "note" not in params and not params.get("replace_all")
                count = old.count(search)
                if count == 1:
                    self.notes[target] = name, old.replace(search, replacement, 1)
                reply = {"success": True, "edits_applied": int(count == 1),
                         "edit_results": [{"matched": count == 1, "index": old.find(search)}]}
                if self.bad_ack:
                    reply.update(self.bad_ack)
        elif (family, verb) == ("node", "freeze"):
            for target in params["handles"]:
                self.frozen.add(target)
                name, note = self.notes[target]
                if " #frozen" not in name:
                    self.notes[target] = name + " #frozen", note
            reply = {"success": True, "detail": {"frozen": [{"ap_id": h, "fingerprint": "proved"} for h in params["handles"]],
                                                  "refused": []}}
        elif (family, verb) == ("node", "unfreeze"):
            for target in params["handles"]:
                self.frozen.discard(target)
                name, note = self.notes[target]
                self.notes[target] = name.replace(" #frozen", ""), note
            reply = {"success": True, "detail": {"thawed": [{"root": h} for h in params["handles"]], "refused": []}}
        else:
            raise AssertionError(f"Unexpected effect: {family}.{verb}")
        self.applied[(family, verb)] += 1
        self.receipts[invocation_id] = copy.deepcopy(reply)
        if verb in self.lost:
            self.lost.remove(verb)
            raise ConnectionError("The applied reply was lost.")
        return reply


def prepare(runtime):
    B = engine()
    return asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))


def seed_handoff_tenure():
    """W4-A: the hand-over plan reads its bound row from the tenure authority (seats_tenures), not the root's YAML.
    A bound row names a real session id (``cc-<uuid>``): a hand-written ``cc-conductor`` reads as an invalid binding."""
    from fixtures.w1_fixtures import prepare_file_store, put_tenures
    store = prepare_file_store()
    try:
        with store.write("seats") as tx:
            put_tenures(tx, "[ap:PROG]", [{"number": 3, "session": "cc-00000000-0000-4000-8000-000000000003",
                                           "state": "running"}])
    finally:
        store.close()


def split_root_fences(runtime):
    """Record the shared fixture's root as the two fences a real program root carries.

    The fixture puts ``program_interface`` and ``policy`` in one fenced block. The hand-off mirrors its tenure rows
    into the root's ``program_interface`` block (engine.seats.mirror), and that rewrite keeps the block it matches —
    a top-level sibling sharing the fence is dropped with it. Two fences are the production shape, and the mirror's
    rewrite then leaves the policy untouched."""
    import yaml as _yaml
    from oc_common import extract_yaml_block
    name, note = runtime.notes["[ap:PROG]"]
    interface = (extract_yaml_block(note, "program_interface") or {})["program_interface"]
    policy = (extract_yaml_block(note, "policy") or {})["policy"]
    runtime.notes["[ap:PROG]"] = name, (
        "```yaml\n" + _yaml.safe_dump({"program_interface": interface}, sort_keys=False) + "```\n\n"
        "```yaml\n" + _yaml.safe_dump({"policy": policy}, sort_keys=False) + "```\n")


def journal_for(plan, directory):
    journal = engine().OperationJournal(plan, directory=directory)
    journal.initialize()
    return journal


def test_keyed_effect_recovery_and_single_edit_ack(tmp_path):
    B, runtime = engine(), EffectRuntime()
    journal = journal_for(prepare(runtime), tmp_path)
    runtime.lost.add("point.capture")
    with pytest.raises(B.BookkeepingError) as error:
        asyncio.run(B.capture_artifact(journal, "artifact", runtime=runtime, parent="[ap:PROG]",
                                      title="One artifact", content="The exact submitted material."))
    assert error.value.outcome == "unknown"
    assert journal.data["outcome"] == "unknown" and "artifact" in journal.data["pending"]
    key = journal.data["effects"]["artifact"]["invocation_id"]
    journal = journal_for(prepare(runtime), tmp_path)
    target = asyncio.run(B.capture_artifact(journal, "artifact", runtime=runtime, parent="[ap:PROG]",
                                           title="One artifact", content="The exact submitted material."))
    assert runtime.applied[("anchor", "point.capture")] == 1
    assert journal.data["effects"]["artifact"]["invocation_id"] == key and target in runtime.notes
    assert json.loads(journal.journal_path.read_text())["effects"]["artifact"]["status"] == "completed"
    before = runtime.notes["[ap:STATE]"][1]
    result = asyncio.run(B.exact_edit(journal, "one edit", runtime=runtime, target="[ap:STATE]",
                                     search="Collect the worker.", replacement="Collect the same worker."))
    assert result["readback"]["note_sha256"] == B._digest(runtime.notes["[ap:STATE]"][1])
    assert runtime.notes["[ap:STATE]"][1] == before.replace("Collect the worker.", "Collect the same worker.")
    for number, bad in enumerate([
        {"edits_applied": 0}, {"edits_applied": 2},
        {"edit_results": [{"matched": False}]},
        {"edit_results": [{"matched": True}, {"matched": True}]},
        {"edit_results": [{"matched": True, "replacement_count": 2}]},
    ]):
        other = EffectRuntime()
        other.bad_ack = bad
        other_plan = prepare(other)
        other_plan["input"]["run"]["id"] += str(number)
        bad_journal = journal_for(other_plan, tmp_path)
        with pytest.raises(B.BookkeepingError, match="acknowledgement"):
            asyncio.run(B.exact_edit(bad_journal, "bad edit", runtime=other, target="[ap:STATE]",
                                    search="Collect the worker.", replacement="Do not call this acknowledged."))
        # A bad acknowledgement is never upgraded to success merely because text changed.
        with pytest.raises(B.BookkeepingError):
            asyncio.run(B.exact_edit(bad_journal, "bad edit", runtime=other, target="[ap:STATE]",
                                    search="Collect the worker.", replacement="Do not call this acknowledged."))
        assert bad_journal.data["effects"]["bad edit"]["status"] != "completed"


def test_keyed_effect_persists_uuid4_before_send_and_reuses_it_after_reply_loss(tmp_path):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    original_call = runtime.call
    sent = []

    async def daemon_boundary(family, verb, params, *, invocation_id=None):
        identifier = uuid.UUID(invocation_id.removeprefix("nxi1-"))
        assert invocation_id == "nxi1-" + str(identifier)
        assert identifier.version == 4 and identifier.variant == uuid.RFC_4122
        stored = json.loads(journal.journal_path.read_text())["effects"]["uuid fixture"]
        assert stored["invocation_id"] == invocation_id
        sent.append(invocation_id)
        return await original_call(family, verb, params, invocation_id=invocation_id)

    runtime.call = daemon_boundary
    runtime.lost.add("point.capture")
    params = {"parent_handle": "[ap:PROG]", "name": "One keyed artifact",
              "content": "The authored artifact is applied once.", "ap_id": "auto"}
    with pytest.raises(B.BookkeepingError) as error:
        asyncio.run(B.keyed_effect(journal, "uuid fixture", runtime=runtime,
                                  family="anchor", verb="point.capture", params=params))
    assert error.value.outcome == "unknown"
    resumed = journal_for(plan, tmp_path)
    result = asyncio.run(B.keyed_effect(resumed, "uuid fixture", runtime=runtime,
                                       family="anchor", verb="point.capture", params=params))
    assert result["status"] == "completed"
    assert len(sent) == 2 and sent[0] == sent[1]
    assert runtime.applied[("anchor", "point.capture")] == 1
    asyncio.run(B.keyed_effect(journal_for(plan, tmp_path), "uuid fixture", runtime=runtime,
                              family="anchor", verb="point.capture", params=params))
    assert len(sent) == 2


@pytest.mark.parametrize("command", ["step", "handoff"])
def test_both_commands_emit_uuid4_effect_ids(tmp_path, command):
    from test_oc_handoff import HandoffRuntime, request_for
    from test_oc_step import StepRuntime
    B = engine()
    runtime = HandoffRuntime(tmp_path) if command == "handoff" else StepRuntime(tmp_path)
    original_call = runtime.call

    async def daemon_boundary(family, verb, params, *, invocation_id=None):
        if invocation_id is not None:
            assert invocation_id.startswith("nxi1-")
            identifier = uuid.UUID(invocation_id[5:])
            assert identifier.version == 4 and identifier.variant == uuid.RFC_4122
        return await original_call(family, verb, params, invocation_id=invocation_id)

    runtime.call = daemon_boundary
    if command == "handoff":
        seed_handoff_tenure()
        split_root_fences(runtime)
        result = asyncio.run(B.execute_handoff("[ap:PROG]", request_for(runtime), runtime=runtime))
    else:
        result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert result["outcome"] == "completed" and runtime.calls
    # Every journalled effect carries its keyed uuid4; a tenure mirror repair (seats_tenures → the root's human
    # mirror, idempotent and rewritten from SQLite) is an ordinary repair write, never a keyed effect.
    keys = [key for _, _, _, key in runtime.calls if key is not None]
    assert keys and all(uuid.UUID(key[5:]).version == 4 for key in keys)
    captures = runtime.applied[("anchor", "point.capture")]
    if command == "handoff":
        repeated = asyncio.run(B.execute_handoff("[ap:PROG]", request_for(runtime), runtime=runtime))
        assert len(runtime.launched) == 1
    else:
        repeated = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert repeated["produce"] == result["produce"]
    assert runtime.applied[("anchor", "point.capture")] == captures
    assert all(uuid.UUID(key[5:]).version == 4 for _, _, _, key in runtime.calls if key is not None)


@pytest.mark.parametrize("boundary", ["before intent", "after intent", "before call", "after call",
                                     "after acknowledgement", "after verification", "after completion"])
@pytest.mark.parametrize("effect", ["receipt capture", "log capture", "log freeze", "state field: next_step",
                                   "state field: in_flight", "state field: memory", "state field: version",
                                   "state field: updated", "state field: log_head", "state title", "receipt publication"])
def test_resume_at_every_effect_boundary(tmp_path, boundary, effect):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    runtime.stop_at = boundary, effect
    try:
        asyncio.run(B.record_and_retire(journal, plan, runtime=runtime))
    except Interrupted:
        pass
    assert runtime.stopped, f"The fixture did not exercise {boundary} for {effect}."
    resumed = journal_for(plan, tmp_path)
    asyncio.run(B.record_and_retire(resumed, plan, runtime=runtime))
    assert runtime.applied[("anchor", "point.capture")] == 2  # One receipt and one log.
    log = resumed.data["produce"]["log"]
    receipt = resumed.data["produce"]["receipt"]
    assert log in runtime.frozen and receipt not in runtime.frozen
    assert resumed.data["steps"]["record and retire"]["status"] == "completed"
    # A worker may have filled its socket after its capture was acknowledged.
    runtime.notes[receipt] = runtime.notes[receipt][0], runtime.notes[receipt][1] + "\nA later reader's note.\n"
    old_count = runtime.applied.copy()
    asyncio.run(B.record_and_retire(journal_for(plan, tmp_path), plan, runtime=runtime))
    assert runtime.applied[("anchor", "point.capture")] == old_count[("anchor", "point.capture")]
    assert runtime.notes[receipt][1].endswith("A later reader's note.\n")


def test_log_copy_freeze_then_remove(tmp_path):
    B, runtime = engine(), EffectRuntime()
    name, note = runtime.notes["[ap:STATE]"]
    memory = {"schema_version": 1, "threads": {}, "rules": {
        "keep": {"scope": "[ap:PROG]", "fact": "Keep this human rule.", "next": "Carry it.",
                 "source": "[ap:OLD]", "leaves": "When withdrawn."},
        "retire": {"scope": "[ap:PROG]", "fact": "The only home of the retired rule.", "next": "It no longer applies.",
                   "source": "[ap:OLD]", "leaves": "When explicitly retired."}}, "owed": {}}
    runtime.notes["[ap:STATE]"] = name, note.replace("  next_step:", "  memory:\n" + "".join(
        "    " + line + "\n" for line in yaml.safe_dump(memory, sort_keys=False).splitlines()) + "  next_step:")
    run = run_block()
    run["state"]["retires"] = [{"class": "rules", "id": "retire", "reason": "The Conductor withdrew it.", "source": "[ap:PAGE]"}]
    runtime.notes["[ap:PAGE]"] = runtime.notes["[ap:PAGE]"][0], page(run)
    plan, original = prepare(runtime), runtime.notes["[ap:STATE]"][1]
    journal = journal_for(plan, tmp_path)
    runtime.stop_at = "after completion", "log freeze"
    with pytest.raises(Interrupted):
        asyncio.run(B.record_and_retire(journal, plan, runtime=runtime))
    assert runtime.notes["[ap:STATE]"][1] == original  # Frozen copy first, then removals.
    log = next(h for h in runtime.frozen)
    assert "The only home of the retired rule." in runtime.notes[log][1]
    asyncio.run(B.record_and_retire(journal_for(plan, tmp_path), plan, runtime=runtime))
    final = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert set(final["memory"]["rules"]) == {"keep"}
    assert final["log_head"] == log and final["cost_so_far"] == "Keep exact old cost."
    assert final["active_scopes_017"] == ["[ap:PROG]"] and "legacy_story" in final
    assert not any(verb == "edit" and params["node_handle"] == log for _, verb, params, _ in runtime.calls)
    assert "Record source: [ap:PAGE]" in runtime.notes[log][1]


def test_legacy_and_new_arrivals_are_preserved(tmp_path):
    B, runtime = engine(), EffectRuntime(quick=True)
    root_name, root_note = runtime.notes["[ap:PROG]"]
    runtime.notes["[ap:PROG]"] = root_name, root_note.replace(
        "quick_state:\n", "quick_state:\n  legacy_words: A fact with no other home.\n")
    plan = prepare(runtime)
    reviewed = plan["state_plan"]["inventory"]["inventory"]
    run = run_block(tidy={"inventory": reviewed, "keep": [], "retire": [
        {"id": "legacy:legacy_words", "reason": "The Conductor filed the old record.", "source": "[ap:PAGE]"}]})
    runtime.notes["[ap:PAGE]"] = runtime.notes["[ap:PAGE]"][0], page(run)
    plan = prepare(runtime)
    before = runtime.notes["[ap:PROG]"][1]
    # A newly arrived rule was absent from the earlier reviewed inventory.
    memory = {"schema_version": 1, "threads": {}, "rules": {
        "new": {"scope": "[ap:PROG]", "fact": "A new human rule.", "next": "Keep it.",
                "source": "[ap:OLD]", "leaves": "When withdrawn."}}, "owed": {}}
    runtime.notes["[ap:PROG]"] = root_name, before.replace("quick_state:\n", "quick_state:\n  memory:\n" + "".join(
        "    " + line + "\n" for line in yaml.safe_dump(memory, sort_keys=False).splitlines()))
    live_plan = prepare(runtime)
    assert "rules:new" in live_plan["state_plan"]["unreviewed_arrivals"]
    journal = journal_for(live_plan, tmp_path)
    asyncio.run(B.record_and_retire(journal, live_plan, runtime=runtime))
    final_note = runtime.notes["[ap:PROG]"][1]
    final = B._record(final_note, "quick_state")
    assert final["memory"]["rules"]["new"]["fact"] == "A new human rule."
    assert "legacy_words" not in final and final["record"] == "Keep the old record."
    assert final_note.split("quick_state:")[0] == before.split("quick_state:")[0]
    assert "worker_sessions" in final and "in_flight" not in final


def test_unknown_legacy_capture_is_not_repeated_and_conflicting_edit_is_not_success(tmp_path):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    runtime._invocation_capable = False
    runtime.lost.add("point.capture")
    with pytest.raises(B.BookkeepingError):
        asyncio.run(B.capture_artifact(journal, "unknown capture", runtime=runtime, parent="[ap:PROG]",
                                      title="One artifact", content="Exact material."))
    # No unique readback witness: do not manufacture a replacement AP.
    runtime.parents.clear()
    with pytest.raises(B.BookkeepingError) as error:
        asyncio.run(B.capture_artifact(journal, "unknown capture", runtime=runtime, parent="[ap:PROG]",
                                      title="One artifact", content="Exact material."))
    assert error.value.outcome == "unknown" and runtime.applied[("anchor", "point.capture")] == 1
    with pytest.raises(B.BookkeepingError, match="source"):
        asyncio.run(B.exact_edit(journal, "conflict", runtime=runtime, target="[ap:STATE]",
                                search="A source that is absent.", replacement="Never written."))
    assert runtime.applied[("node", "edit")] == 0


def test_frozen_refusal_and_receipt_publication_failure_keep_local_evidence(tmp_path):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    runtime.frozen.add("[ap:STATE]")
    with pytest.raises(B.BookkeepingError):
        asyncio.run(B.record_and_retire(journal, plan, runtime=runtime))
    assert journal.data["produce"].get("log")
    assert "Collect the worker." in runtime.notes["[ap:STATE]"][1]
    assert journal.journal_path.exists() and journal.input_path.exists()
    assert json.loads(journal.input_path.read_text())["submitted"] == plan["input"]["note"]


def test_operation_identity_ignores_wait_bound_and_duplicate_invocations_join(tmp_path):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    other = copy.deepcopy(plan)
    other["max_s"] = 8123
    first, second = B.OperationJournal(plan, directory=tmp_path), B.OperationJournal(other, directory=tmp_path)
    assert first.directory == second.directory

    async def together():
        async def one(journal):
            async with journal.executing():
                journal.initialize()
                await B.record_and_retire(journal, journal.plan, runtime=runtime)
        await asyncio.gather(one(first), one(second))
    asyncio.run(together())
    assert runtime.applied[("anchor", "point.capture")] == 2
    assert json.loads(first.journal_path.read_text())["produce"] == json.loads(second.journal_path.read_text())["produce"]


def test_old_frozen_log_and_first_history_pointer_are_never_rewritten(tmp_path):
    B, runtime = engine(), EffectRuntime()
    name, note = runtime.notes["[ap:STATE]"]
    runtime.notes["[ap:STATE]"] = name, note.replace(
        "  next_step:", "  log_head: '[ap:OLDLOG]'\n  prior_history: '[ap:HISTORY]'\n  next_step:")
    runtime.notes["[ap:OLDLOG]"] = "[ap:OLDLOG] Conductor log · previous", "An immutable old log."
    runtime.frozen.add("[ap:OLDLOG]")
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    asyncio.run(B.record_and_retire(journal, plan, runtime=runtime))
    log = journal.data["produce"]["log"]
    assert B._record(runtime.notes[log][1], "conductor_log")["previous"] == "[ap:OLDLOG]"
    assert runtime.notes["[ap:OLDLOG]"][1] == "An immutable old log."
    assert not any(params.get("node_handle") == "[ap:OLDLOG]" for _, _, params, _ in runtime.calls)
    assert "[ap:HISTORY]" in runtime.notes["[ap:STATE]"][1]


@pytest.mark.parametrize("flow", [False, True])
def test_owned_edits_preserve_unicode_comments_and_unrelated_root_bytes(tmp_path, flow):
    B, runtime = engine(), EffectRuntime(quick=True)
    prefix = "# The human's exact prose: café 🧭.\n\n"
    suffix = "\nAfter the state, preserve  two spaces and this line.\n"
    interface = "program_interface:\n  sessions: []\npolicy:\n  profile: quick\n"
    state = ("quick_state: {state: running, record: 'Keep the old record.', worker_sessions: []}\n" if flow else
             "quick_state:\n  state: running\n  record: 'Keep the old record.'\n  worker_sessions: []\n")
    original = prefix + "```yaml\n" + interface + state + "unrelated: 'Do not rewrite me.' # Keep this comment.\n```\n" + suffix
    runtime.notes["[ap:PROG]"] = "[ap:PROG] Program", original
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    asyncio.run(B.record_and_retire(journal, plan, runtime=runtime))
    final = runtime.notes["[ap:PROG]"][1]
    assert final.startswith(prefix + "```yaml\n" + interface)
    assert final.endswith("unrelated: 'Do not rewrite me.' # Keep this comment.\n```\n" + suffix)
    assert B._record(final, "quick_state")["record"] == "Keep the old record."
    assert "in_flight" not in B._record(final, "quick_state")


def test_a_filled_captured_socket_is_not_rewritten_on_replay(tmp_path):
    B, runtime = engine(), EffectRuntime()
    journal = journal_for(prepare(runtime), tmp_path)
    socket = asyncio.run(B.capture_artifact(journal, "socket fixture", runtime=runtime, parent="[ap:PROG]",
                                           title="An instruction", content="The original instruction."))
    runtime.notes[socket] = runtime.notes[socket][0], "The worker's landed Result."
    assert asyncio.run(B.capture_artifact(journal, "socket fixture", runtime=runtime, parent="[ap:PROG]",
                                        title="An instruction", content="The original instruction.")) == socket
    assert runtime.notes[socket][1] == "The worker's landed Result." and runtime.applied[("anchor", "point.capture")] == 1


def test_ambiguous_source_and_unreadable_receipt_never_claim_success(tmp_path):
    B, runtime = engine(), EffectRuntime()
    journal = journal_for(prepare(runtime), tmp_path)
    name, note = runtime.notes["[ap:STATE]"]
    runtime.notes["[ap:STATE]"] = name, note + "\nCollect the worker.\n"
    with pytest.raises(B.BookkeepingError, match="one exact match"):
        asyncio.run(B.exact_edit(journal, "ambiguous", runtime=runtime, target="[ap:STATE]",
                                search="Collect the worker.", replacement="Never replace two matches."))
    assert runtime.applied[("node", "edit")] == 0
    runtime = EffectRuntime()
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path / "publication")
    original_call = runtime.call

    async def refuse_publication(family, verb, params, **kwargs):
        if verb == "edit" and params.get("node_handle") in runtime.parents and "conductor_run:" in params.get("note_search", ""):
            raise ConnectionError("The receipt update did not answer.")
        return await original_call(family, verb, params, **kwargs)
    runtime.call = refuse_publication
    with pytest.raises(B.BookkeepingError):
        asyncio.run(B.record_and_retire(journal, plan, runtime=runtime))
    assert journal.data["produce"]["log"] in runtime.frozen
    assert journal.data["effects"]["receipt publication"]["status"] == "unknown"
    runtime.call = original_call
    asyncio.run(B.record_and_retire(journal_for(plan, tmp_path / "publication"), plan, runtime=runtime))
    assert journal_for(plan, tmp_path / "publication").data["effects"]["receipt publication"]["status"] == "completed"


def test_handoff_snapshot_keeps_the_exact_submitted_file(tmp_path):
    B, runtime = engine(), EffectRuntime()
    seed_handoff_tenure()
    source = "# The Conductor's original file: café.\n" + yaml.safe_dump(
        {"handoff_request": handoff_request()}, sort_keys=False) + "\n# Keep this exact trailing comment.\n"
    request = B.parse_handoff_file(source, "[ap:PROG]")
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=runtime))
    journal = journal_for(plan, tmp_path)
    stored = json.loads(journal.input_path.read_text())
    assert stored["submitted"] == source and stored["input_sha256"] == B._digest(source)


def test_the_same_operation_uses_its_snapshot_after_the_page_is_filled(tmp_path):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    first = journal_for(plan, tmp_path)
    later = copy.deepcopy(plan)
    later["input"]["note"] += "\n## Result\nThe worker has filled its original socket.\n"
    resumed = journal_for(later, tmp_path)
    assert resumed.plan["input"]["note"] == plan["input"]["note"]
    assert resumed.input_sha256 == first.input_sha256
    assert resumed.data["input_observation"]["current_sha256"] != resumed.input_sha256


def test_concurrent_plans_keep_the_current_log_chain(tmp_path):
    B, runtime = engine(), EffectRuntime()
    first = prepare(runtime)
    later_run = run_block(id="return-18", returned=[
        {"socket": "[ap:OLD]", "version": "rev 1", "disposition": "unchanged"}])
    runtime.notes["[ap:PAGE]"] = "[ap:PAGE] Conductor return · return-18", page(later_run)
    second = prepare(runtime)  # Both plans observed the same initial log head.
    first_journal, second_journal = journal_for(first, tmp_path), journal_for(second, tmp_path)
    asyncio.run(B.record_and_retire(first_journal, first, runtime=runtime))
    first_log = first_journal.data["produce"]["log"]
    asyncio.run(B.record_and_retire(second_journal, second, runtime=runtime))
    second_log = second_journal.data["produce"]["log"]
    assert B._record(runtime.notes[second_log][1], "conductor_log")["previous"] == first_log
    assert B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["log_head"] == second_log


@pytest.mark.parametrize("title,record,kind,status,act", [
    ("⚖️ RESULT · Returned work", {}, "result", "landed", None),
    ("⚖️ PARTIAL · RESULT · Returned work", {}, "result", "partial", None),
    ("⚖️ DISPATCHED · RESULT · Returned work", {}, "result", "dispatched", None),
    ("⚖️ DRAFT · CONSOLIDATION · PREFIX", {}, "consolidation", "draft", None),
    ("⚖️ DECISION · A Result mentioned later", {}, "decision", "landed", None),
    ("⚖️ RESULT · Misleading title", {"artifact": "DECISION"}, "decision", "landed", None),
    *[(f"⚖️ {act} · Ruling", {}, "verdict", "landed", act.lower().replace("-", "_"))
      for act in ("GO", "AMEND", "NO-GO", "REVISE", "UPHOLD", "AGREE", "DISAGREE")],
])
def test_typed_row_projection_reuses_record_tuple(tmp_path, title, record, kind, status, act):
    B, runtime = engine(), EffectRuntime()
    runtime.notes["[ap:OLD]"] = "[ap:OLD] " + title, (
        "session_role: IMPLEMENTER\n" + (fenced({"gate_record": record}) if record else "The authored result."))
    plan = prepare(runtime)
    rows, ledger = B._returned_rows(plan)
    assert ledger == [] and len(rows) == 1
    assert rows[0] == {
        "ap": "[ap:OLD]", "row_kind": kind, "status": status, "act_kind": act,
        "session_role": "IMPLEMENTER", "scope_kind": None, "human_ap": None,
        "payload": {"version": "rev 1", "disposition": "resolved", "scope": "[ap:PROG]",
                    "operation": "return-17", "title": title},
    }


def test_typed_row_projection_skips_uuid_and_unclassified_titles():
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    uuid = "c1c1c1c1-0000-4000-8000-000000000000"
    plan["context"]["tree"]["nodes"].append(
        {"id": uuid, "ap_id": None, "parent": "[ap:PROG]", "name": "⚖️ RESULT · No AP", "note": ""})
    plan["input"]["run"]["returned"] = [
        {"socket": uuid, "version": "rev 1", "disposition": "resolved"},
        {"socket": "[ap:SPEC]", "version": "rev 3", "disposition": "resolved"},
    ]
    assert B._returned_rows(plan) == ([], [])


def test_typed_ledger_projection_uses_before_after_not_before_start():
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    entry = {"scope": "[ap:PROG]", "fact": "An explicit obligation.", "next": "Discharge it.",
             "source": "[ap:OLD]", "leaves": "When its evidence lands."}
    plan["state_plan"]["before"]["memory"] = {"owed": {"kept": entry, "retired": entry, "updated": entry}}
    plan["state_plan"]["after"]["memory"] = {"owed": {
        "kept": entry, "added": {**entry, "source": "c1c1c1c1"}, "updated": {**entry, "fact": "The amended obligation."}}}
    plan["state_plan"]["before_start"] = {"memory": {"owed": {"never": entry}}}
    plan["state_plan"]["retired"] = [
        {"class": "owed", "id": "retired", "retirement_source": "[ap:PAGE]"}]
    _rows, ledger = B._returned_rows(plan)
    assert [row["item_id"] for row in ledger] == ["added", "retired", "updated"]
    assert ledger[0]["status"] == ledger[2]["status"] == "open" and ledger[0]["ref_ap"] is None
    assert ledger[1] == {"item_id": "retired", "item_kind": "obligation", "status": "discharged",
                         "ref_ap": "[ap:OLD]",
                         "payload": {**entry, "retired": True, "retirement_source": "[ap:PAGE]"}}


def _typed_batch(tmp_path):
    B, runtime = engine(), EffectRuntime()
    plan = prepare(runtime)
    journal = journal_for(plan, tmp_path)
    rows, _ = B._returned_rows(plan)
    ledger = [{"item_id": "owed-1", "item_kind": "obligation", "status": "open",
               "ref_ap": "[ap:OLD]", "payload": {"fact": "An authored obligation."}}]
    return B, runtime, plan, journal, rows, ledger


@pytest.mark.parametrize("boundary", ["before batch", "after batch"])
def test_typed_batch_crash_recovery_is_atomic_and_idempotent(tmp_path, monkeypatch, boundary):
    from engine.prog.rows import RowsStore
    from test_engine_bookkeeping import _snapshot
    B, runtime, plan, journal, rows, ledger = _typed_batch(tmp_path)
    store = B._runtime_store(runtime)
    RowsStore(store)
    before = _snapshot(store)
    commit, save = RowsStore.commit_batch, journal.save
    if boundary == "before batch":
        def interrupted(*args, **kwargs):
            raise Interrupted("The process stopped before the SQLite batch.")
        monkeypatch.setattr(RowsStore, "commit_batch", interrupted)
    else:
        def interrupted():
            if journal.data.get("rows_commit", {}).get("status") == "committed":
                raise Interrupted("The SQLite batch committed before the journal save.")
            save()
        journal.save = interrupted
    with pytest.raises(Interrupted):
        B._commit_rows(journal, runtime, rows=rows, ledger=ledger)
    saved = json.loads(journal.journal_path.read_text())["rows_commit"]
    assert saved["status"] == "pending" and saved["basis"] == {
        "rows": {"[ap:OLD]": 0}, "ledger": {"owed-1": 0}}
    monkeypatch.setattr(RowsStore, "commit_batch", commit)
    resumed = journal_for(plan, tmp_path)
    B._commit_rows(resumed, runtime, rows=rows, ledger=ledger)
    assert resumed.data["rows_commit"]["status"] == "committed"
    assert RowsStore.get_row(store, "[ap:PROG]", "[ap:OLD]")["version"] == 1
    assert RowsStore.get_ledger_item(store, "[ap:PROG]", "owed-1")["version"] == 1
    assert len(store.read("SELECT * FROM engine_events WHERE kind='prog.row_changed'")) == 2
    B._commit_rows(journal_for(plan, tmp_path), runtime, rows=rows, ledger=ledger)
    assert RowsStore.get_row(store, "[ap:PROG]", "[ap:OLD]")["version"] == 1
    assert _snapshot(store) == before
    store.close()


def test_typed_batch_stale_ledger_cas_rolls_back_earlier_row(tmp_path, monkeypatch):
    from engine.prog.rows import RowsStore
    B, runtime, _plan, journal, rows, ledger = _typed_batch(tmp_path)
    store = B._runtime_store(runtime)
    commit = RowsStore.commit_batch
    def raced(writer, program, **kwargs):
        writer.put_ledger_item(program, "owed-1", item_kind="debt", status="open",
                               payload={"fact": "The competing writer owns this version."}, expected_version=0)
        return commit(writer, program, **kwargs)
    monkeypatch.setattr(RowsStore, "commit_batch", raced)
    with pytest.raises(B.BookkeepingError) as error:
        B._commit_rows(journal, runtime, rows=rows, ledger=ledger)
    assert error.value.code == "state_conflict" and error.value.step == "phase2"
    assert RowsStore.get_row(store, "[ap:PROG]", "[ap:OLD]") is None
    assert RowsStore.get_ledger_item(store, "[ap:PROG]", "owed-1")["item_kind"] == "debt"
    assert len(store.read("SELECT * FROM engine_events WHERE kind='prog.row_changed'")) == 1
    store.close()


def test_typed_batch_first_insert_race_is_not_adopted_as_a_replay(tmp_path):
    from engine.prog.rows import RowsStore
    B, runtime, _plan, journal, rows, ledger = _typed_batch(tmp_path)
    store = B._runtime_store(runtime)
    writer, save = RowsStore(store), journal.save
    def raced():
        save()
        if journal.data.get("rows_commit", {}).get("status") == "pending":
            writer.put_row("[ap:PROG]", expected_version=0, **rows[0])
    journal.save = raced
    with pytest.raises(B.BookkeepingError, match="expected_version=0"):
        B._commit_rows(journal, runtime, rows=rows, ledger=ledger)
    assert RowsStore.get_ledger_item(store, "[ap:PROG]", "owed-1") is None
    assert RowsStore.get_row(store, "[ap:PROG]", "[ap:OLD]")["version"] == 1
    store.close()


def test_typed_batch_updates_use_the_stored_positive_basis(tmp_path):
    from engine.prog.rows import RowsStore
    B, runtime, plan, journal, rows, ledger = _typed_batch(tmp_path)
    B._commit_rows(journal, runtime, rows=rows, ledger=ledger)
    store = B._runtime_store(runtime)
    plan["input"]["run"]["id"] = "return-18"
    rows[0]["status"], ledger[0]["status"] = "closed", "discharged"
    later = journal_for(plan, tmp_path)
    B._commit_rows(later, runtime, rows=rows, ledger=ledger)
    assert later.data["rows_commit"]["basis"] == {"rows": {"[ap:OLD]": 1}, "ledger": {"owed-1": 1}}
    assert RowsStore.get_row(store, "[ap:PROG]", "[ap:OLD]")["version"] == 2
    assert RowsStore.get_ledger_item(store, "[ap:PROG]", "owed-1")["status"] == "discharged"
    store.close()


def test_typed_projection_canonicalizes_store_identity_for_crash_replay(tmp_path):
    from engine.prog.rows import RowsStore
    B, runtime, plan, journal, _rows, _ledger = _typed_batch(tmp_path)
    for row in plan["context"]["tree"]["nodes"]:
        if row["ap_id"] == "[ap:OLD]":
            row["note"] = fenced({"dispatch": {"role": " IMPLEMENTER "}})
    plan["state_plan"]["after"]["memory"] = {"owed": {
        " owed-1 ": {"source": "[ap:old]", "fact": "An authored obligation."}}}
    rows, ledger = B._returned_rows(plan)
    assert rows[0]["session_role"] == "IMPLEMENTER"
    assert ledger[0]["item_id"] == "owed-1" and ledger[0]["ref_ap"] == "[ap:OLD]"
    B._commit_rows(journal, runtime, rows=rows, ledger=ledger)
    journal.data["rows_commit"]["status"] = "pending"
    journal.save()
    B._commit_rows(journal_for(plan, tmp_path), runtime, rows=rows, ledger=ledger)
    store = B._runtime_store(runtime)
    assert RowsStore.get_ledger_item(store, "[ap:PROG]", "owed-1")["version"] == 1
    store.close()


@pytest.mark.parametrize("divergence", ["partial", "changed", "changed batch"])
def test_typed_batch_pending_replay_rejects_divergence(tmp_path, monkeypatch, divergence):
    from engine.prog.rows import RowsStore
    B, runtime, plan, journal, rows, ledger = _typed_batch(tmp_path)
    store = B._runtime_store(runtime)
    commit = RowsStore.commit_batch
    def interrupted(*args, **kwargs):
        raise Interrupted("The process stopped after saving its basis.")
    monkeypatch.setattr(RowsStore, "commit_batch", interrupted)
    with pytest.raises(Interrupted):
        B._commit_rows(journal, runtime, rows=rows, ledger=ledger)
    monkeypatch.setattr(RowsStore, "commit_batch", commit)
    writer = RowsStore(store)
    if divergence != "changed batch":
        writer.put_row("[ap:PROG]", expected_version=0, **rows[0])
        if divergence == "changed":
            writer.put_row("[ap:PROG]", expected_version=1, **{**rows[0], "status": "closed"})
    else:
        ledger[0]["status"] = "discharged"
    with pytest.raises(B.BookkeepingError) as error:
        B._commit_rows(journal_for(plan, tmp_path), runtime, rows=rows, ledger=ledger)
    assert error.value.code == "state_conflict"
    assert RowsStore.get_ledger_item(store, "[ap:PROG]", "owed-1") is None
    store.close()


def test_full_step_commits_rows_before_human_mirrors_and_keeps_w4d_ownership(tmp_path, monkeypatch):
    from engine.prog.rows import RowsStore
    from fixtures.w1_fixtures import mark_cutovers
    from test_engine_bookkeeping import _execute, _install_step, _world, PAGE, P, OLD
    env = _world(tmp_path, monkeypatch)
    mark_cutovers(env.store)
    run = _install_step(env)
    run["state"]["memory"]["owed"]["owed-1"] = {
        "scope": P, "fact": "An obligation to retain.", "next": "Discharge it.",
        "source": OLD, "leaves": "After its evidence lands."}
    env.wf.rows[PAGE]["note"] = page(run)
    call, observed = env.wf.call, []
    async def boundary(family, verb, params, **kwargs):
        if verb == "point.capture" and "prog-human" in (params.get("tags") or ()):
            assert RowsStore.get_row(env.store, P, OLD)["version"] == 1
            assert RowsStore.get_ledger_item(env.store, P, "owed-1")["status"] == "open"
            observed.append("SQLite facts preceded the human projection.")
        return await call(family, verb, params, **kwargs)
    env.wf.call = boundary
    try:
        result = _execute(env, "step")
        assert result["outcome"] == "completed", result
        assert observed and result["rows_commit"]["status"] == "committed"
        assert result["rows_commit"]["basis"]["rows"] == {OLD: 0}
        assert env.b.Bookkeeping.get_state(env.store, P)["version"] == result["phase2_state_version"]
        writes = len(env.wf.writes)
        assert _execute(env, "step") == result
        assert len(env.wf.writes) == writes and RowsStore.get_row(env.store, P, OLD)["version"] == 1
    finally:
        env.store.close()


def test_full_step_cards_gate_precedes_journal_and_all_writes(tmp_path, monkeypatch, capsys):
    from engine.prog.cards import CardsStore
    from test_engine_bookkeeping import _install_step, _snapshot, _world, PAGE
    import oc_step
    env = _world(tmp_path, monkeypatch)
    CardsStore(env.store)
    _install_step(env)
    plan = asyncio.run(engine().plan_step(PAGE, runtime=env.runtime))
    def forbidden(*args, **kwargs):
        raise AssertionError("The cards gate must precede OperationJournal.")
    monkeypatch.setattr(engine(), "OperationJournal", forbidden)
    async def invoke(args):
        return await engine()._execute_step_saga(plan, PAGE, runtime=env.runtime, max_s=None)
    monkeypatch.setattr(oc_step, "run", invoke)
    before, writes = _snapshot(env.store, all_tables=True), len(env.wf.writes)
    try:
        assert oc_step.main([PAGE, "--json"]) == 75
        assert "cards_migration_pending" in capsys.readouterr().err
        assert len(env.wf.writes) == writes and _snapshot(env.store, all_tables=True) == before
    finally:
        env.store.close()
