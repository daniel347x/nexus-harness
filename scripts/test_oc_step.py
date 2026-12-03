"""P3 uses real forms, journals and exact edits with controlled native owners."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

import conductor_bookkeeping as B
from test_conductor_bookkeeping_effects import EffectRuntime, Interrupted
from test_conductor_bookkeeping_forms import QUICK, dispatch, fenced, page, run_block


def episode(target="cc-worker", generation="call-1", *, kind="seat"):
    value = {"program": "[ap:PROG]", "return_id": f"{kind}:{target}:{generation}",
             "returned_at": "2026-12-01T05:55:00Z", "kind": kind,
             "base_session": "cc-conductor", "handler": "Conductor"}
    value["series" if kind == "relay" else "target_session"] = target
    return value


class StepRuntime(EffectRuntime):
    def __init__(self, directory, *, quick=False):
        super().__init__(quick=quick)
        self.journal_directory = directory
        self.started, self.waited, self.cards, self.checked = [], [], [], []
        self.native, self.fail_start, self.fail_card, self.fail_check = {}, None, False, False
        self.wait_code, self.wait_delay, self.events = 0, {}, []
        self.uncertain_readbacks = set()
        self.notes["[ap:MANUAL]"] = "[ap:MANUAL] Implementer manual", "The role instructions."
        self.notes["[ap:RECIPE]"] = "[ap:RECIPE] Block · RESULT", "An ordinary socket."

    async def inventory(self, program):
        result = await super().inventory(program)
        for row in result["nodes"]:
            row["parent"] = self.parents.get(row["id"], row["parent"])
        return result

    async def preflight(self, context, parsed, jobs):
        self.events.append("preflight")

    async def start(self, compiled, *, journal, job):
        self.events.append("start " + job["key"])
        state = B._record(self.notes[journal.plan["state"]["handle"]][1], journal.plan["state"]["key"])
        if journal.plan["state"]["kind"] == "full":
            assert all(any(r["socket"] == socket and r["status"] == "starting" for r in state["in_flight"])
                       for socket in journal.data["produce"]["sockets"].values())
        self.started.append(copy.deepcopy(compiled))
        target = compiled["parsed"].get("sid") or (
            compiled["parsed"].get("series") if compiled["owner"] == "relay" else f"cc-created-{len(self.started)}")
        result = {"status": "running", "target": target, "kind": compiled["owner"],
                  "raw_exit": 0, "output": "The existing owner accepted its first send."}
        self.native[job["key"]] = result
        if self.fail_start == job["key"]:
            raise ConnectionError("The native create and send reply was lost.")
        return result

    async def reconcile_start(self, compiled, *, journal, job, receipt):
        if self.fail_start == job["key"] and job["key"] not in self.uncertain_readbacks:
            self.uncertain_readbacks.add(job["key"])
            return {"status": "unknown", "target": self.native[job["key"]]["target"],
                    "kind": compiled["owner"], "evidence": "Creation is proved; the first send is still unknown."}
        return copy.deepcopy(self.native.get(job["key"]))

    async def wait(self, target, *, kind, max_s, start):
        self.waited.append((kind, target, max_s))
        self.events.append("wait " + target)
        await asyncio.sleep(self.wait_delay.get(target, 0))
        return {"raw_exit": self.wait_code, "output": "The existing wait owner returned.",
                "observation": episode(target, kind=kind) if self.wait_code == 0 else None}

    async def write_card(self, program, card, *, journal):
        self.events.append("card")
        if self.fail_card:
            self.fail_card = False
            raise RuntimeError("The card owner failed after the start.")
        self.cards.append(copy.deepcopy(card))
        return {"progress": card.get("progress")}

    async def check_records(self, plan, *, journal):
        self.checked.append(plan["page"])
        if self.fail_check:
            self.fail_check = False
            return {"errors": [{"problem": "Constructed parse failure."}]}
        return {"errors": []}

    async def returned_observation(self, returned, *, plan):
        return episode()


def full_job(*, key=None, carry=None, blinded=False):
    ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
    if blinded:
        ticket.update(context="clean-room", blindness="Do not read target history.", reads_forbidden=["[ap:OLD]"],
                      phase="implementation", dial="normal")
    return {"mode": "create", "form": "full", "parent": "[ap:PROG]", "title": "Next Result",
            "node_type": "ordinary", "tags": ["prog-result"], "dispatch": ticket,
            **({"key": key} if key else {}), **({"carry": carry} if carry else {})}


def start_for(job="main", *, command="seat.dispatch"):
    return {"job": job, "command": command, "argv": ["--agent", "sol61-xhigh", "--socket",
            "$socket", "--program", "$program", "--no-wait"]}


def install(runtime, run, *, header=None, briefing=QUICK):
    if header is None:
        header = fenced({"conductor_return": {"schema_version": 1, "program": "[ap:PROG]",
                                              "operation": run["id"]}}) if (
            run["next"] == {"mode": "none"} or any(j.get("dispatch", {}).get("context") == "clean-room"
            for j in (run["next"] if isinstance(run["next"], list) else [run["next"]]))) else ""
    name = f"[ap:PAGE] Conductor return · {run['id']}" if "conductor_return:" in header else "[ap:PAGE] Next instruction"
    runtime.notes["[ap:PAGE]"] = name, page(run, header=header, briefing=briefing)


def memory_entry(fact):
    return {"scope": "[ap:PROG]", "fact": fact, "next": "Carry this exact lesson.",
            "source": "[ap:SPEC]", "leaves": "When this thread closes."}


def execute(runtime, **kwargs):
    return asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime, **kwargs))


def test_full_return_creates_and_starts_once(tmp_path):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    socket = result["produce"]["sockets"]["main"]
    assert socket != "[ap:PAGE]"
    note = runtime.notes[socket][1]
    ticket = B._record(note, "dispatch")
    assert ticket["inputs"][:1] == [{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}]
    assert ticket["inputs"][-1]["ap"] == "[ap:PAGE]"
    assert "Assignment source: [ap:PAGE] §For the next seat." in note and B.REMINDER in note
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert state["in_flight"] == [dict(state["in_flight"][0], socket=socket, session_id="cc-created-1", status="running")]
    assert result["produce"]["log"] in runtime.frozen
    human = result["produce"]["human"]
    assert runtime.parents[human] == "[ap:PAGE]" and "Full record → [ap:PAGE]" in runtime.notes[human][1]
    assert len(runtime.started) == len(runtime.waited) == len(runtime.cards) == 1
    runtime.notes["[ap:PAGE]"] = runtime.notes["[ap:PAGE]"][0], "The worker filled the page without the old Run block."
    again = execute(runtime, max_s=99)
    assert again["produce"]["sockets"] == result["produce"]["sockets"]
    assert len(runtime.started) == len(runtime.waited) == len(runtime.cards) == 1
    assert runtime.notes["[ap:PAGE]"][1] == "The worker filled the page without the old Run block."


def test_authored_fanout_has_per_job_receipts(tmp_path):
    runtime = StepRuntime(tmp_path)
    jobs = [full_job(key="one", carry={"threads": ["second", "first"]}), full_job(key="two", carry={"threads": ["first"]})]
    run = run_block(next=jobs, start=[start_for("one"), start_for("two")])
    run["state"]["memory"]["threads"] = {"first": memory_entry("The first fact."),
                                         "second": memory_entry("The second fact.")}
    install(runtime, run, briefing="### Job · one\nDo the first job.\n### Job · two\nDo the second job.")
    runtime.fail_start = "two"
    first = execute(runtime)
    assert first["outcome"] != "completed" and len(runtime.started) == 2
    assert runtime.waited  # The first known worker is never abandoned.
    runtime.fail_start = None
    result = execute(runtime)
    assert len(runtime.started) == 2 and len(result["starts"]) == 2
    sockets = result["produce"]["sockets"]
    one, two = runtime.notes[sockets["one"]][1], runtime.notes[sockets["two"]][1]
    assert one.index("second ·") < one.index("first ·")
    assert "second ·" not in two and "first ·" in two
    assert result["waits"]["remaining"] and all("--max 3000" in r["rearm"] for r in result["waits"]["remaining"])
    empty = StepRuntime(tmp_path / "empty")
    install(empty, run_block(next=full_job(), start=start_for()))
    assert "Carried memory" not in empty.notes[execute(empty)["produce"]["sockets"]["main"]][1]
    bad = StepRuntime(tmp_path / "bad")
    install(bad, run_block(next=full_job(carry={"threads": ["absent"]}), start=start_for()))
    with pytest.raises(B.BookkeepingError, match="carry"):
        execute(bad)
    assert not bad.calls and not bad.started


def test_quick_two_leg_state_projection(tmp_path):
    runtime = StepRuntime(tmp_path, quick=True)
    original = runtime.notes["[ap:PROG]"][1]
    run = run_block(next={"mode": "self", "form": "quick", "carry": {"threads": ["lesson"]}},
                    start=start_for(command="seat.quick"))
    run["state"]["memory"]["threads"] = {"lesson": memory_entry("A café lesson 🧭.")}
    install(runtime, run)
    first = execute(runtime)
    state = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
    assert state["active_socket"] == "[ap:PAGE]" and state["worker_sessions"] == ["cc-worker", "cc-created-1"]
    assert "in_flight" not in state and state["record"] == "Keep the old record."
    assert runtime.notes["[ap:PROG]"][1].split("quick_state:")[0] == original.split("quick_state:")[0]
    assert runtime.notes["[ap:PAGE]"][1].count("<!-- conductor-carry:start -->") == 1
    assert execute(runtime)["produce"] == first["produce"]
    assert runtime.notes["[ap:PAGE]"][1].count("<!-- conductor-carry:start -->") == 1
    # A support return at HOME creates no assignment, DECISION or replacement primary wait.
    state["support"] = [{"role": "PROMPT_AUTHOR", "socket": "[ap:OLD]", "session": "cc-author", "state": "running"}]
    name, note = runtime.notes["[ap:PROG]"]
    runtime.notes["[ap:PROG]"] = name, B._apply_edit(note, B._field_edit(note, "quick_state", "support", state["support"]))
    install(runtime, run_block(id="support-return", next={"mode": "none"}, start=None))
    before_starts, before_waits = len(runtime.started), len(runtime.waited)
    result = execute(runtime)
    after = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
    assert after["active_socket"] == "[ap:PAGE]" and after["worker_sessions"] == state["worker_sessions"]
    assert after["support"][0]["state"] == "resolved"
    assert not result["produce"]["sockets"] and len(runtime.started) == before_starts and len(runtime.waited) == before_waits
    assert not any("DECISION" in name for name, _ in runtime.notes.values())
    observations = [json.loads(line) for line in Path(result["observations"]["path"]).read_text().splitlines()]
    assert any(value.get("handled_at") for value in observations)


@pytest.mark.parametrize("failure", ["start", "card", "parse"])
def test_start_uncertainty_and_post_start_failure(tmp_path, failure):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.fail_start = "main" if failure == "start" else None
    runtime.fail_card, runtime.fail_check = failure == "card", failure == "parse"
    first = execute(runtime)
    assert first["outcome"] != "completed" and len(runtime.started) == 1
    assert first["starts"]["main"]["target"] == "cc-created-1"
    assert runtime.waited and "cc-created-1" in first["waits"]["observed"][0]["target"]
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1


@pytest.mark.parametrize("kind,code,bound", [("seat", 2, 3000), ("seat", 5, 3000), ("relay", 2, 6900)])
def test_wait_outcomes_and_fork_page_interface(tmp_path, kind, code, bound):
    runtime = StepRuntime(tmp_path)
    runtime.wait_code = code
    start = start_for()
    if kind == "relay":
        start = {"command": "relay.resume", "argv": ["--series", "[ap:SERIES]", "--ruling", "$page"]}
    run = run_block(next=full_job(), start=start, then={"opaque": {"start": "Never execute this."}},
                    on_return={"rule": "Never match this."})
    run["producer"] = {"kind": "fork", "session": "cc-fork", "base_session": "cc-conductor", "conductor_number": 3}
    install(runtime, run)
    result = execute(runtime)
    assert runtime.waited[-1][2] == bound
    assert result["waits"]["observed"][0]["raw_exit"] == code
    assert result["outcome"] == ("observation unknown" if code == 5 else "still running")
    assert f"--max {bound}" in result["waits"]["observed"][0]["rearm"]
    assert result["then"] == run["then"] and result["on_return"] == run["on_return"]
    assert len(runtime.started) == 1
    # A different observation bound re-arms a stopped observer, never another start.
    result = execute(runtime, max_s=8123)
    assert runtime.waited[-1][2] == 8123 and len(runtime.started) == 1


def test_duplicate_while_waiting_joins_and_dry_run_has_no_journal(tmp_path):
    import oc_step
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    dry = asyncio.run(oc_step.run(oc_step.parser().parse_args(["[ap:PAGE]", "--dry-run"]), runtime=runtime))
    assert dry["kind"] == "step" and not list(tmp_path.iterdir()) and not runtime.calls
    runtime.wait_delay["cc-created-1"] = 0.05

    async def together():
        return await asyncio.gather(B.execute_step("[ap:PAGE]", runtime=runtime),
                                    B.execute_step("[ap:PAGE]", runtime=runtime))
    first, second = asyncio.run(together())
    assert first["produce"] == second["produce"] and len(runtime.started) == len(runtime.waited) == 1
    assert oc_step.exit_code(first) == 0


@pytest.mark.parametrize("boundary", ["after intent", "after call", "after acknowledgement"])
@pytest.mark.parametrize("effect", ["socket main", "state before start field: in_flight", "human capture"])
def test_step_resumes_workflowy_effect_boundaries(tmp_path, boundary, effect):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.stop_at = boundary, effect
    with pytest.raises(Interrupted):
        execute(runtime)
    assert runtime.stopped
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    assert len(result["produce"]["sockets"]) == 1


def test_unproved_native_reply_is_not_replaced_and_keeps_its_known_wait(tmp_path):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))

    async def lost(compiled, *, journal, job):
        runtime.started.append(compiled)
        journal.data["starts"][job["key"]]["target"] = "ses_created"
        journal.save()
        raise ConnectionError("The send reply is not established.")

    async def unresolved(*args, **kwargs):
        return None
    runtime.start, runtime.reconcile_start = lost, unresolved
    first = execute(runtime)
    second = execute(runtime)
    assert first["outcome"] == second["outcome"] == "unknown"
    assert len(runtime.started) == 1 and all(row[1] == "ses_created" for row in runtime.waited)
    assert second["starts"]["main"]["target"] == "ses_created"


def test_native_runtime_uses_existing_launcher_and_recovers_stamped_send(tmp_path, monkeypatch):
    import oc_client
    runtime = StepRuntime(tmp_path)
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    journal = B.OperationJournal(plan, directory=tmp_path)
    journal.initialize()
    compiled = B.compile_start(start_for(), {"socket": "[ap:PAGE]", "program": "[ap:PROG]", "page": "[ap:PAGE]"})
    journal.data["produce"]["sockets"] = {"main": "[ap:PAGE]"}
    journal.data["starts"] = {"main": {"status": "in progress"}}
    journal.save()
    called = []

    class Child:
        pid, returncode = 123, 0
        async def wait(self):
            return 0

    async def create(*words, **kwargs):
        called.append(words)
        kwargs["stdout"].write("🚀 WORKER ses_created · existing owner\n".encode())
        return Child()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    owner = B.BookkeepingRuntime(runtime.wf)
    result = asyncio.run(owner.start(compiled, journal=journal, job={"key": "main"}))
    assert result["target"] == "ses_created" and result["status"] == "running"
    assert called[0][:4] == ("bash", owner.launcher, "seat", "dispatch")
    assert "--no-wait" in called[0] and journal.process_log.read_text()
    monkeypatch.setattr(oc_client, "oc_messages", lambda target: [
        {"id": "msg_exact", "type": "user", "metadata": {"stamp": {"socket": "[ap:PAGE]"}}}])
    monkeypatch.setattr(oc_client, "oc_inbox", lambda target: [])
    proof = asyncio.run(owner.reconcile_start(compiled, journal=journal, job={"key": "main"},
                                              receipt={**result, "output_path": journal.data["starts"]["main"]["output_path"]}))
    assert proof["status"] == "running" and proof["evidence"]["input_id"] == "msg_exact"


def test_routine_home_is_outside_the_blinded_readers_container(tmp_path):
    runtime = StepRuntime(tmp_path)
    job = full_job(blinded=True)
    job["parent"] = "[ap:AUDIT]"
    runtime.notes["[ap:AUDIT]"] = "[ap:AUDIT] Audit dock", "The reader's own dock."
    runtime.parents["[ap:OLD]"] = "[ap:AUDIT]"
    install(runtime, run_block(next=job, start=start_for()), briefing="Inspect the permitted interface.")
    # The page is a sibling of the audit dock, not of the returned socket inside it.
    result = execute(runtime)
    assert result["outcome"] == "completed"
    assert runtime.parents[result["produce"]["sockets"]["main"]] == "[ap:AUDIT]"
    assert runtime.parents[result["produce"]["receipt"]] == "[ap:PAGE]"


def test_existing_relay_resume_needs_no_new_worker_socket(tmp_path):
    runtime = StepRuntime(tmp_path)
    run = run_block(next={"mode": "none"}, start={
        "command": "relay.resume", "argv": ["--series", "[ap:SERIES]", "--ruling", "$page"]})
    install(runtime, run)
    result = execute(runtime, max_s=7777)
    assert result["outcome"] == "completed" and result["produce"]["sockets"] == {}
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert state["in_flight"][0]["socket"] == state["in_flight"][0]["series"] == "[ap:SERIES]"
    assert runtime.waited == [("relay", "[ap:SERIES]", 7777)]


# --- WorkOrder WO-1: a blinded socket keeps its authored exclusion list. ---

def test_blinded_socket_keeps_authored_exclusions(tmp_path):
    runtime = StepRuntime(tmp_path)
    job = full_job(blinded=True)
    job["dispatch"]["reads_forbidden"] = [
        "Every target implementation Result and its report-detail children.",
        "[ap:OLD]",
        "Every prior target verdict, WorkOrder and implementation-side DECISION.",
    ]
    install(runtime, run_block(next=job, start=start_for()), briefing="Inspect the permitted public interface.")
    result = execute(runtime)
    delivered = B._record(runtime.notes[result["produce"]["sockets"]["main"]][1], "dispatch")
    assert delivered["reads_forbidden"] == [
        "Every target implementation Result and its report-detail children.",
        "[ap:OLD]",
        "Every prior target verdict, WorkOrder and implementation-side DECISION.",
    ]


class PageAliasRuntime(StepRuntime):
    """The submitted page row is held under its UUID, as docks without an AP-ID are named here."""
    page_uuid = "33333333-3333-4333-8333-333333333333"

    async def read_note(self, handle):
        aliases = {self.page_uuid: "[ap:PAGE]", self.page_uuid[:8]: "[ap:PAGE]"}
        return await super().read_note(aliases.get(handle, handle))

    async def inventory(self, program):
        tree = await super().inventory(program)
        for row in tree["nodes"]:
            if row["id"] == "[ap:PAGE]":
                row["id"] = self.page_uuid
        return tree


@pytest.mark.parametrize("spelling", ["[ap:PAGE]", "33333333-3333-4333-8333-333333333333"])
def test_blinded_socket_leaves_out_only_the_home_page_entry(tmp_path, spelling):
    # The one permitted difference: an entry naming the submitted page itself is
    # left out, by spelling or by resolved identity; every other entry survives.
    runtime = PageAliasRuntime(tmp_path)
    job = full_job(blinded=True)
    job["dispatch"]["reads_forbidden"] = [spelling, "Keep the public interface reading set."]
    install(runtime, run_block(next=job, start=start_for()), briefing="Inspect the permitted public interface.")
    result = execute(runtime)
    delivered = B._record(runtime.notes[result["produce"]["sockets"]["main"]][1], "dispatch")
    assert delivered["reads_forbidden"] == ["Keep the public interface reading set."]


def test_blinded_extra_input_and_carried_history_fail_before_effects(tmp_path):
    for label in ("extra input", "carried history"):
        runtime = StepRuntime(tmp_path / label)
        job = full_job(blinded=True)
        run = run_block(next=job, start=start_for())
        if label == "extra input":
            job["dispatch"]["inputs"].append({"ap": "[ap:OLD]", "how": "note"})
        else:
            job["carry"] = {"threads": ["not neutral"]}
            run["state"]["memory"]["threads"] = {"not neutral": memory_entry("The finding is in [ap:OLD].")}
        install(runtime, run, briefing="Inspect the permitted public interface.")
        with pytest.raises(B.BookkeepingError, match="check 6"):
            execute(runtime)
        assert not runtime.calls and not runtime.started and not list((tmp_path / label).glob("*"))


def test_receipt_publication_failure_after_start_resumes_without_losing_the_wait(tmp_path):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    original = runtime.call

    async def fail_publication(family, verb, params, **kwargs):
        if verb == "edit" and "conductor_run:" in params.get("note_search", ""):
            raise ConnectionError("The final receipt publication was lost.")
        return await original(family, verb, params, **kwargs)

    runtime.call = fail_publication
    first = execute(runtime)
    assert first["outcome"] == "unknown" and len(runtime.started) == 1 and runtime.waited
    runtime.call = original
    result = execute(runtime)
    assert result["outcome"] == "completed" and len(runtime.started) == 1
    assert not result.get("pending")


def test_launcher_routes_the_public_step_command_and_cli_outcomes(monkeypatch, capsys):
    import subprocess
    import oc_step
    result = subprocess.run(["bash", str(Path(__file__).with_name("oc.sh")), "step", "--help"],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0 and "--dry-run" in result.stdout and "--max" in result.stdout
    for outcome, code in (("completed", 0), ("still running", 3), ("unknown", 3),
                          ("failed", 4), ("observation unknown", 5)):
        assert oc_step.exit_code({"outcome": outcome}) == code
    monkeypatch.setattr(oc_step.asyncio, "run", lambda call: call.close() or {
        "outcome": "completed", "operation": "one", "journal": "/a/journal.json", "produce": {},
        "next": "Read the receipt."})
    assert oc_step.main(["[ap:PAGE]", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "completed"


def test_untouched_assignment_row_comments_survive_every_step_phase(tmp_path):
    runtime = StepRuntime(tmp_path)
    name, note = runtime.notes["[ap:STATE]"]
    exact = ("  - socket: '[ap:OTHER]'\n"
             "    session_id: cc-other\n"
             "    status: running # The only home of this unrelated assignment fact.\n")
    runtime.notes["[ap:STATE]"] = name, note.replace("  next_step:", exact + "  next_step:")
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    assert exact in runtime.notes["[ap:STATE]"][1]
    assert B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["in_flight"][0]["socket"] == "[ap:OTHER]"


@pytest.mark.parametrize("rows", [
    "  in_flight:\n  - socket: '[ap:A]'\n    status: running # Keep the first comment.\n"
    "  - socket: '[ap:B]'\n    status: running # Keep the other comment.\n",
    "  in_flight:\n  - {socket: '[ap:A]', status: running} # Keep the first comment.\n"
    "  - {socket: '[ap:B]', status: running} # Keep the other comment.\n",
    "  in_flight: [{socket: '[ap:A]', status: running}, {socket: '[ap:B]', status: running}] # Keep both comments.\n",
])
def test_assignment_scalar_updates_and_additions_preserve_block_and_flow_comments(rows):
    note = "```yaml\nconductor_state:\n  version: 1\n" + rows + "  next_step: Keep this field.\n```\n"
    desired = [{"socket": "[ap:A]", "status": "starting", "session_id": "cc-a"},
               {"socket": "[ap:B]", "status": "running"},
               {"socket": "[ap:C]", "status": "starting", "session_id": None}]
    edits, after = B._flight_edits(note, "conductor_state", desired)
    assert B._record(after, "conductor_state")["in_flight"] == desired
    assert after.count("# Keep") == note.count("# Keep")
    assert "  next_step: Keep this field.\n" in after
    replay = note
    for edit in edits:
        assert replay.count(edit["search"]) == 1
        replay = B._apply_edit(replay, edit)
    assert replay == after


def test_inventory_requests_the_explicit_uncapped_scry_and_completes_over_the_default_cap():
    """The real caller must ask node.scry for the uncapped tree itself.

    The daemon caps node.scry at 1000 nodes when size_limit is omitted and marks
    the terrain truncated_by_max_nodes, so a program over the cap is refused by
    inventory_from_scry. BookkeepingRuntime.inventory therefore supplies
    size_limit: 0 explicitly, keeping allow_anchor_dock and include_archives.
    """
    from types import SimpleNamespace
    total = 1201
    calls = []

    def scry_reply(size_limit_is_zero):
        children = [{"id": f"n{index}", "parent_id": "root", "name": f"n{index} · node",
                     "note": f"Note {index}.", "children": [], "children_status": "complete"}
                    for index in range(1, total)]
        root = {"id": "root", "name": "Program", "note": "The root note."}
        status = "complete"
        if not size_limit_is_zero:
            # The daemon's omitted-size_limit default cap: returned terrain is truncated.
            children = children[:1000]
            for node in children:
                node["children_status"] = "truncated_by_max_nodes"
            root["children_status"] = "truncated_by_max_nodes"
            status = "truncated_by_max_nodes"
        return json.dumps({"root": root, "children": children, "node_count": total,
                           "export_root_children_status": status})

    async def scry(family, verb, params):
        assert (family, verb) == ("node", "scry")
        calls.append((family, verb, copy.deepcopy(params)))
        return scry_reply(params.get("size_limit") == 0)

    runtime = B.BookkeepingRuntime(SimpleNamespace(call=scry))
    inventory = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert calls == [("node", "scry", {"root_handle": "[ap:PROG]", "allow_anchor_dock": True,
                                       "include_archives": True, "size_limit": 0})]
    assert inventory["root"] == "root"
    assert len(inventory["nodes"]) == total
    assert inventory["nodes"][-1]["note"] == f"Note {total - 1}."


def test_inventory_still_refuses_terrain_the_daemon_reports_truncated():
    """The explicit no-cap request never turns truncated terrain into a complete tree."""
    from types import SimpleNamespace
    from oc_archive_inventory import InventoryIncomplete

    async def scry(family, verb, params):
        assert params.get("size_limit") == 0
        return {"root": {"id": "root", "name": "Program", "note": "The root note.",
                         "children_status": "truncated_by_max_nodes"},
                "children": [{"id": "child", "parent_id": "root", "name": "Record",
                              "note": "The whole record.", "children": [],
                              "children_status": "truncated_by_max_nodes"}],
                "node_count": 2, "export_root_children_status": "truncated_by_max_nodes"}

    with pytest.raises(InventoryIncomplete, match="children_status='truncated_by_max_nodes'"):
        asyncio.run(B.BookkeepingRuntime(SimpleNamespace(call=scry)).inventory("[ap:PROG]"))
