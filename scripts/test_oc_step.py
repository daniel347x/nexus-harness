"""P3 uses real forms, journals and exact edits with controlled native owners."""
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import conductor_bookkeeping as B
from test_conductor_bookkeeping_effects import EffectRuntime, Interrupted
from test_conductor_bookkeeping_forms import QUICK, dispatch, fenced, page, run_block
from test_conductor_bookkeeping_history import accept, barrier_tree, consolidation, node, result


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
@pytest.mark.parametrize("effect", ["socket main", "state before start field batch", "human capture"])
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
        import oc_receipt
        called.append(words)
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session="ses_created", socket="[ap:PAGE]", allocation="created", ignited=True))
        kwargs["stdout"].write(f"🚀 WORKER ses_created · existing owner\n{rec}\n".encode())
        return Child()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    owner = B.BookkeepingRuntime(runtime.wf)
    result = asyncio.run(owner.start(compiled, journal=journal, job={"key": "main"}))
    assert result["target"] == "ses_created" and result["status"] == "running"
    assert called[0][:4] == ("bash", owner.launcher, "seat", "dispatch")
    assert "--no-wait" in called[0] and "--json" in called[0] and journal.process_log.read_text()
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


# --- WorkOrder [ap:RG025B] item 1: every start in a full program is classified. ---

RELAY_RESUME = {"command": "relay.resume", "argv": ["--series", "[ap:SERIES]", "--ruling", "$page"]}


def history_runtime(directory, *, quick=False, **shape):
    """A step runtime whose program tree also holds barrier_tree's units and rows,
    so plan_step and a direct derive_inputs read the same tree."""
    runtime = StepRuntime(directory, quick=quick)
    original = runtime.inventory

    async def inventory(program):
        tree = await original(program)
        tree["nodes"].extend(barrier_tree(**shape)["nodes"][1:])
        return tree
    runtime.inventory = inventory
    return runtime


def quick_job(mode, runtime=None, role=None):
    """A quick job of one mode; for existing, a pre-made quick socket whose own
    prompt carries the role line (self and create take theirs from the page)."""
    if mode == "self":
        return {"mode": "self", "form": "quick"}
    if mode == "existing":
        line = f"session_role: {role}\n\n" if role else ""
        runtime.notes["[ap:SOCKET]"] = "[ap:SOCKET] Pre-made quick socket", line + QUICK
        return {"mode": "existing", "form": "quick", "handle": "[ap:SOCKET]"}
    return {"mode": "create", "form": "quick", "parent": "[ap:PROG]", "title": "⚖️ DISPATCHED · RESULT · The next leg",
            "node_type": "ordinary", "tags": ["prog-result"]}


def refused_without_effects(runtime, directory, status):
    with pytest.raises(B.BookkeepingError, match=rf"^DISPATCH SCHEMA check 4: {status}: ") as raised:
        execute(runtime)
    assert raised.value.code == status and raised.value.step == "check"
    assert not runtime.calls and not runtime.started and not runtime.waited and not runtime.cards
    assert not list(Path(directory).iterdir())


@pytest.mark.parametrize("shape", ["full form", "quick create", "quick self", "quick existing", "relay resume"])
def test_every_start_in_a_full_program_is_refused_over_invalid_history(tmp_path, shape):
    # The findings half's three seam shapes ([ap:8QWIO2]/F1, seams.py), plus a quick
    # self job and an adopted pre-made quick socket: over one history_invalid tree
    # each start fails preflight exactly as the full form does, before any socket,
    # state, log, card or start effect.
    runtime = history_runtime(tmp_path, advanced=True)
    if shape == "full form":
        run = run_block(next=full_job(), start=start_for())
    elif shape == "relay resume":
        run = run_block(next={"mode": "none"}, start=RELAY_RESUME)
    else:
        run = run_block(next=quick_job(shape.split()[1], runtime), start=start_for(command="seat.quick"))
    install(runtime, run)
    direct = B.derive_inputs(asyncio.run(runtime.inventory("[ap:PROG]")), {"scope": run["scope"]}, {})
    assert direct["history_status"] == "history_invalid" and not direct["permitted"]
    refused_without_effects(runtime, tmp_path, "history_invalid")


@pytest.mark.parametrize("mode", ["self", "create", "existing"])
@pytest.mark.parametrize("role, admitted", [("IMPLEMENTER", False), ("CONSOLIDATOR", True), (None, False)])
def test_quick_job_at_an_owed_scope_is_admitted_only_for_the_handoffs_lineage(tmp_path, mode, role, admitted):
    # The role is the quick prompt's own column-0 session_role line: the submitted
    # page for self, the projected socket (its briefing) for create, the adopted
    # socket's own note for existing; none, no role.
    runtime = history_runtime(tmp_path)
    line = f"session_role: {role}\n\n" if role else ""
    run = run_block(scope="[ap:PAST]", next=quick_job(mode, runtime, role), start=start_for(command="seat.quick"))
    if mode == "self":
        install(runtime, run, header=line)
    elif mode == "create":
        install(runtime, run, briefing=line + QUICK)
    else:
        install(runtime, run)
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert B.derive_inputs(tree, {"scope": "[ap:PAST]"}, {})["history_status"] == "owed"
    if not admitted:
        refused_without_effects(runtime, tmp_path, "owed")
        return
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    derived = plan["jobs"][0]["derived"]
    assert derived["history_status"] == "owed" and derived["permitted"]
    assert derived == B.derive_inputs(plan["context"]["tree"], {"scope": "[ap:PAST]", "role": role},
                                      plan["context"]["policy"])
    assert not runtime.calls and not runtime.started


def test_relay_resume_in_a_full_program_carries_its_computed_classification(tmp_path):
    runtime = history_runtime(tmp_path, pending=True)
    run = run_block(next={"mode": "none"}, start=RELAY_RESUME)
    install(runtime, run)
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert plan["jobs"][0]["derived"] == B.derive_inputs(plan["context"]["tree"], {"scope": "[ap:PROG]"},
                                                         plan["context"]["policy"])
    assert plan["jobs"][0]["derived"]["permitted"]


def test_quick_program_jobs_say_no_history_classification_applies(tmp_path):
    # A quick program keeps its behaviour over the same history_invalid tree; its
    # plan says plainly that no classification applies rather than claiming one.
    runtime = history_runtime(tmp_path, quick=True, advanced=True)
    install(runtime, run_block(next=quick_job("self"), start=start_for(command="seat.quick")))
    job = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))["jobs"][0]
    assert job["derived"] is None and "no history classification applies" in job["derived_reason"]
    assert execute(runtime)["outcome"] == "completed" and len(runtime.started) == 1
    for run_id, job, start in (("relay-return", {"mode": "none"}, RELAY_RESUME),
                               ("adopt-return", quick_job("existing", runtime), start_for(command="seat.quick"))):
        install(runtime, run_block(id=run_id, next=job, start=start))
        job = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))["jobs"][0]
        assert job["derived"] is None and "no history classification applies" in job["derived_reason"]
    # The no-job support return is unchanged: no start, no derived value.
    install(runtime, run_block(id="support-return", next={"mode": "none"}, start=None))
    job = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))["jobs"][0]
    assert "derived" not in job and "derived_reason" not in job
    result = execute(runtime)
    assert result["outcome"] == "completed" and not result["produce"]["sockets"] and len(runtime.started) == 1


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


# --- WorkOrder WO-4: preflight performs the mechanical checks it claims. ---

@pytest.mark.parametrize("case", ["create", "existing", "own scope", "history"])
def test_prompt_for_core_is_checked(tmp_path, case):
    runtime = StepRuntime(tmp_path)
    runtime.preflight = B.BookkeepingRuntime.preflight.__get__(runtime)
    if case == "create":
        job = full_job()
        job["dispatch"]["role"] = "PROMPT_AUTHOR"
        inner = copy.deepcopy(full_job()["dispatch"])
        inner["inputs"] = []
        job["dispatch"]["prompt_for"] = inner
        install(runtime, run_block(next=job, start=start_for()))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 4"):
            execute(runtime)
    elif case == "existing":
        ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
        ticket["role"] = "PROMPT_AUTHOR"
        inner = copy.deepcopy(ticket)
        inner["inputs"] = []
        ticket["prompt_for"] = inner
        runtime.notes["[ap:SOCKET]"] = "[ap:SOCKET] Pre-made socket", fenced({"dispatch": ticket})
        install(runtime, run_block(next={"mode": "existing", "form": "full", "handle": "[ap:SOCKET]"},
                                   start=start_for()))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 4"):
            execute(runtime)
    elif case == "own scope":
        # Control: the prompt author's own scope is honoured, so the core it
        # supplied for that scope passes, while the page's scope alone would
        # not require [ap:SPEC2].
        job = full_job()
        job["dispatch"]["role"] = "PROMPT_AUTHOR"
        inner = copy.deepcopy(full_job()["dispatch"])
        inner["inputs"] = [{"ap": "[ap:SPEC2]", "how": "note", "version": "rev 2"},
                           {"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"},
                           {"ap": "[ap:OLD]", "how": "note"}]
        inner["scope"] = "[ap:SUB]"
        job["dispatch"]["prompt_for"] = inner
        runtime.notes["[ap:SUB]"] = "[ap:SUB] 📁 Unit 9", "The prompted leg's own scope."
        runtime.notes["[ap:SPEC2]"] = "[ap:SPEC2] UnitSpec U9 · rev 2", "The leg's own specification."
        runtime.parents["[ap:SUB]"] = "[ap:PROG]"
        runtime.parents["[ap:SPEC2]"] = "[ap:SUB]"
        install(runtime, run_block(next=job, start=start_for()))
        assert execute(runtime)["outcome"] == "completed"
        return
    else:  # history: the leg's own scope carries a pending PREFIX barrier.
        job = full_job()
        job["dispatch"]["role"] = "PROMPT_AUTHOR"
        inner = copy.deepcopy(full_job()["dispatch"])
        inner["scope"] = "[ap:SUB]"
        job["dispatch"]["prompt_for"] = inner
        runtime.notes["[ap:SUB]"] = "[ap:SUB] 📁 Unit 9", "The prompted leg's own scope."
        runtime.notes["[ap:SUBR]"] = "[ap:SUBR] ⚖️ RESULT · leg work · done", "The leg's result."
        runtime.notes["[ap:PENDING]"] = "[ap:PENDING] ⚖️ CONSOLIDATION · DRAFT · PREFIX · rev 1", fenced(
            {"gate_record": {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 1,
                             "status": "DRAFT", "running_prefix": False,
                             "covers": {"scope": "[ap:SUB]", "absorbs": [], "rows": ["[ap:SUBR]"]},
                             "sources": ["[ap:SUBR]"], "evidence": ["[ap:SUBR]"]}})
        runtime.parents["[ap:SUB]"] = "[ap:PROG]"
        runtime.parents["[ap:SUBR]"] = "[ap:SUB]"
        runtime.parents["[ap:PENDING]"] = "[ap:SUB]"
        install(runtime, run_block(next=job, start=start_for()))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 4") as error:
            execute(runtime)
        assert "pending PREFIX" in str(error.value)
    assert not runtime.calls and not runtime.started


@pytest.mark.parametrize("case", ["job writes", "prompt_for writes", "literal placement passes"])
def test_unresolved_write_handle_fails_check_10(tmp_path, case):
    runtime = StepRuntime(tmp_path)
    runtime.preflight = B.BookkeepingRuntime.preflight.__get__(runtime)
    job = full_job()
    if case == "job writes":
        job["dispatch"]["writes"] = [{"where": "[ap:MISSING]", "how": "edit"}]
        install(runtime, run_block(next=job, start=start_for()))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 10"):
            execute(runtime)
    elif case == "prompt_for writes":
        job["dispatch"]["role"] = "PROMPT_AUTHOR"
        inner = copy.deepcopy(full_job()["dispatch"])
        inner["writes"] = [{"where": "[ap:MISSING]", "how": "edit"}]
        job["dispatch"]["prompt_for"] = inner
        install(runtime, run_block(next=job, start=start_for()))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 10"):
            execute(runtime)
    else:
        # Control: literal placements and filesystem paths are left as they are.
        job["dispatch"]["writes"] = [{"where": "this socket", "how": "fill"},
                                     {"where": "/mnt/e/assigned/scratch/", "how": "edit"},
                                     {"where": "beneath this dock", "how": "fill"}]
        install(runtime, run_block(next=job, start=start_for()))
        assert execute(runtime)["outcome"] == "completed"
        return
    assert not runtime.calls and not runtime.started


@pytest.mark.parametrize("case", ["create", "existing", "no agent start"])
def test_start_agent_must_match_dispatch_agent(tmp_path, case):
    runtime = StepRuntime(tmp_path)
    runtime.preflight = B.BookkeepingRuntime.preflight.__get__(runtime)
    job = full_job()
    if case == "create":
        start = start_for()
        start["argv"][1] = "opus55-xhigh"
        install(runtime, run_block(next=job, start=start))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 1"):
            execute(runtime)
    elif case == "existing":
        ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
        runtime.notes["[ap:SOCKET]"] = "[ap:SOCKET] Pre-made socket", fenced({"dispatch": ticket})
        start = start_for()
        start["argv"][1] = "opus55-xhigh"
        install(runtime, run_block(next={"mode": "existing", "form": "full", "handle": "[ap:SOCKET]"},
                                   start=start))
        with pytest.raises(B.BookkeepingError, match="DISPATCH SCHEMA check 1"):
            execute(runtime)
    else:
        # Control: a seat start without --agent (a resume) is untouched.
        start = {"job": "main", "command": "seat.resume",
                 "argv": ["cc-worker", "--socket", "$socket", "--no-wait"]}
        install(runtime, run_block(next=job, start=start))
        assert execute(runtime)["outcome"] == "completed"
        return
    assert not runtime.calls and not runtime.started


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


# --- WorkOrder WO-3: the production inventory includes earlier-record Docks. ---

def earlier_reply(rows):
    """One complete nested scry body for a fixture tree whose root is rows[0]; every row's other
    fields (a marker, a priority) travel through untouched."""
    def raw(row):
        parent = row.get("parent_id", row.get("parent"))
        return {"id": row["id"], "name": row.get("name"), "note": row["note"],
                "parent_id": parent, "children_status": "complete",
                **{key: value for key, value in row.items()
                   if key not in ("id", "name", "note", "parent_id", "parent", "children")},
                "children": [raw(other) for other in rows
                             if other.get("parent_id", other.get("parent")) == row["id"]]}
    root = raw(rows[0])
    return {"root": root, "children": root["children"], "node_count": len(rows),
            "export_root_children_status": "complete"}


def earlier_runtime(live, docks, *, dock_reply=None, record=None, json_strings=False):
    """The production BookkeepingRuntime over controlled owner replies."""
    from types import SimpleNamespace

    async def call(family, verb, params, **kwargs):
        if record is not None:
            record.append((family, verb, copy.deepcopy(params)))
        if (family, verb) == ("node", "scry"):
            target = params["root_handle"]
            rows = live if target == "[ap:PROG]" else docks[target]
            reply = earlier_reply(rows)
            return json.dumps(reply) if json_strings else reply
        if (family, verb) == ("anchor", "dock.peek"):
            return dock_reply
        raise AssertionError(f"Unexpected owner call: {family}.{verb}")

    return B.BookkeepingRuntime(SimpleNamespace(call=call))


def closed_earlier_unit(dock, unit, leaf, *, exit_handle=None, final_id="[ap:FINAL]"):
    """A dock holding one closed unit whose accepted SELECT FINAL reads its leaf."""
    exit_handle = exit_handle or f"[ap:EXIT{leaf[5:-1]}]"
    return [node(dock, "Cost plan · earlier record"),
            node(unit, "📁 Unit 0", dock),
            result(leaf, unit),
            node(exit_handle, "⚖️ DECISION · unit CERTIFIED", unit),
            node(final_id, "⚖️ CONSOLIDATION · accepted · FINAL · SELECT", unit,
                 {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 2,
                  "status": "accepted", "covers": {"scope": unit, "absorbs": [], "rows": [leaf, exit_handle]},
                  "sources": [leaf], "evidence": [exit_handle],
                  "reads": [{"ap": leaf, "how": "note"}],
                  "accepted": {"by": "C", "decision": "[ap:AFINAL]", "cites": "none"}})]


def ledger_cut(monkeypatch, tmp_path, *, program="[ap:PROG]", root="[ap:PROG]", dock, moved,
               arrangement, number=4):
    """One new-format cut receipt, appended to the test's isolated ledger: discovery plus placements
    computed from the declared pre-cut arrangement by the production anchor helper (A) — the
    arrangement is the before-cut twin, never tuned to make an assertion pass."""
    from oc_archive_cut import order_anchors
    children = {parent: list(siblings) for parent, siblings in arrangement.items()}
    placements = []
    for handle in moved:
        parent = next(p for p, siblings in children.items() if handle in siblings)
        after, before = order_anchors(children, parent, handle)
        placements.append({"root": handle, "original_parent": parent, "after": after, "before": before})
    ledger = tmp_path / "archive" / "cuts.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as line:
        line.write(json.dumps({"event": "cut", "program": program, "root": root, "dock": dock,
                               "number": number, "frozen_roots": list(moved),
                               "placements": placements}) + "\n")
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(ledger))
    return placements


def ledger_line(monkeypatch, tmp_path, event, path=None):
    """Append one raw ledger line (an old-format receipt, an attestation event) to its own file."""
    ledger = Path(path) if path is not None else tmp_path / "archive" / "cuts.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as line:
        line.write(json.dumps(event) + "\n")
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(ledger))


def adjudicator_live():
    """WO2-2(a)'s live scope: the unit holds R2 under its accepted PREFIX P2, which absorbs P1;
    the unit's Implementation dock, with the assignment's chain, follows the accepted rows."""
    return [node("[ap:PROG]", "PROGRAM"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]"),
            result("[ap:R2]", "[ap:OWN]"),
            consolidation("[ap:P2]", "[ap:OWN]", ["[ap:R2]"], absorbs=["[ap:P1]"]),
            accept("[ap:P2]", "[ap:OWN]"),
            node("[ap:IM]", "📁 Implementation", "[ap:OWN]"),
            node("[ap:CHAIN]", "📁 Chain 1", "[ap:IM]")]


def adjudicator_dock():
    """The cut shape of WO2-2(a): P1 (whose scope is the unit), its row R1 and P1's acceptance
    moved flat into the Dock."""
    return [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            result("[ap:R1]", "[ap:EARLY]"),
            node("[ap:P1]", "⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE", "[ap:EARLY]",
                 {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 2,
                  "status": "accepted", "covers": {"scope": "[ap:OWN]", "absorbs": [], "rows": ["[ap:R1]"]},
                  "sources": ["[ap:R1]"], "evidence": ["[ap:R1]"],
                  "accepted": {"by": "C", "decision": "[ap:AP1]", "cites": "none"}}),
            node("[ap:AP1]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2", "[ap:EARLY]",
                 {"on": "[ap:P1]", "target": {"ap": "[ap:P1]", "version": "rev 2"}})]


ADJUDICATOR_MOVED = ["[ap:R1]", "[ap:P1]", "[ap:AP1]"]
ADJUDICATOR_ARRANGEMENT = {"[ap:OWN]": ["[ap:R1]", "[ap:P1]", "[ap:AP1]", "[ap:R2]", "[ap:P2]",
                                        "[ap:AP2]", "[ap:IM]"]}
ADJUDICATOR_SCOPE = "[ap:CHAIN]"
TWO_UNITS_ARRANGEMENT = {"[ap:PROG]": ["[ap:UN1]", "[ap:UN2]"],
                         "[ap:UN1]": ["[ap:IM1]"],
                         "[ap:IM1]": ["[ap:LGA]"],
                         "[ap:UN2]": ["[ap:IM2]"],
                         "[ap:IM2]": ["[ap:MGA]"]}


def two_units_live():
    """Two open units; U1's Implementation holds a finished leg no consolidation names yet."""
    return [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UN1]", "📁 Unit 1", "[ap:PROG]"),
            node("[ap:IM1]", "📁 Implementation", "[ap:UN1]"),
            node("[ap:UN2]", "📁 Unit 2", "[ap:PROG]"),
            node("[ap:IM2]", "📁 Implementation", "[ap:UN2]"),
            node("[ap:MGA]", "⚖️ RESULT · Leg 2 · continues · @25c090b2", "[ap:IM2]")]


def two_units_dock():
    return [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            node("[ap:LGA]", "⚖️ RESULT · Leg 1 · continues · @25c090b2", "[ap:EARLY]")]


def twin_tree(live, dock_rows, arrangement):
    """The before-cut twin: the same rows under their original parents, in the declared order."""
    nodes = [copy.deepcopy(row) for row in live]
    parents = {child: parent for parent, siblings in arrangement.items() for child in siblings}
    by_id = {row["id"]: row for row in nodes}
    for handle in [h for siblings in arrangement.values() for h in siblings]:
        if handle not in by_id:  # the moved rows join the twin under their original parent
            source = next(row for row in dock_rows if row["id"] == handle)
            twin_row = copy.deepcopy({**source, "parent": parents[handle]})
            by_id[handle] = twin_row
            nodes.append(twin_row)
    for row in nodes:
        if row["id"] in parents:
            row["parent"] = parents[row["id"]]
    order = [h for siblings in arrangement.values() for h in siblings]
    nodes.sort(key=lambda row: order.index(row["id"]) if row["id"] in order else len(order))
    return {"root": "[ap:PROG]", "nodes": nodes}


def derived_core(tree, scope="[ap:OWN]", **assignment):
    got = B.derive_inputs(tree, {"scope": scope, **assignment}, {})
    return got["history_status"], [i["ap"] for i in got["inputs"]], got["diagnostics"]


def test_inventory_includes_root_note_earlier_record(monkeypatch, tmp_path):
    # The owner's reply seam: JSON strings, exactly what the real client answers.
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:PAST]"],
               arrangement={"[ap:PROG]": ["[ap:PAST]", "[ap:OWN]"]})
    live = [node("[ap:PROG]", "PROGRAM", note="Earlier record: [ap:EARLY]\n"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    runtime = earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit("[ap:EARLY]", "[ap:PAST]", "[ap:R1]")},
                              json_strings=True)
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert tree["earlier_records"] == ["[ap:EARLY]"]
    assert [row["id"] for row in tree["nodes"] if row.get("earlier_record")] == [
        "[ap:EARLY]", "[ap:PAST]", "[ap:R1]", "[ap:EXIT1]", "[ap:FINAL]"]
    derived = B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert derived["history_status"] == "valid", derived["diagnostics"]
    assert {"ap": "[ap:R1]", "how": "note"} in derived["inputs"]


def test_inventory_includes_ledger_earlier_record(monkeypatch, tmp_path):
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:PAST]"],
               arrangement={"[ap:PROG]": ["[ap:PAST]", "[ap:OWN]"]})
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    runtime = earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit("[ap:EARLY]", "[ap:PAST]", "[ap:R1]")})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert tree["earlier_records"] == ["[ap:EARLY]"]
    derived = B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert derived["history_status"] == "valid", derived["diagnostics"]
    assert {"ap": "[ap:R1]", "how": "note"} in derived["inputs"]


def test_live_prefix_absorbs_a_moved_prefix(monkeypatch, tmp_path):
    """A live accepted PREFIX absorbs a PREFIX an archive cut moved into the
    program's earlier-record Dock, so the derivation stays valid."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=ADJUDICATOR_MOVED,
               arrangement=ADJUDICATOR_ARRANGEMENT)
    live = adjudicator_live()
    earlier = adjudicator_dock()
    runtime = earlier_runtime(live, {"[ap:EARLY]": earlier})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    derived = B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert derived["history_status"] == "valid", derived["diagnostics"]


def test_earlier_records_order_by_cut(monkeypatch, tmp_path):
    """Discovery across all three sources is reordered into cut chronology:
    ledger -306, root-note -162 and a hand-made Dock whose line says -036, and
    the sibling pair -301 / -301 · 2026-12-01. The older FINAL's leaf leads the
    derived core."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:HAND]", moved=["[ap:PASTH]"],
               arrangement={"[ap:PROG]": ["[ap:PASTH]", "[ap:PASTL]", "[ap:OWN]"]}, number=36)
    ledger_cut(monkeypatch, tmp_path, dock="[ap:LATE]", moved=["[ap:PASTL]"],
               arrangement={"[ap:PROG]": ["[ap:PASTL]", "[ap:OWN]"]}, number=306)
    live = [node("[ap:PROG]", "Cost plan",
                 note="Earlier record, cut at -036: [ap:HAND]\nEarlier record, cut at -162: [ap:MID]\n",
                 parent_id="11111111-1111-4111-8111-111111111111"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    older = closed_earlier_unit("[ap:HAND]", "[ap:PASTH]", "[ap:ROLD]", final_id="[ap:FINALOLD]")
    older[0] = node("[ap:HAND]", "Cost plan · earlier record")
    newer = closed_earlier_unit("[ap:LATE]", "[ap:PASTL]", "[ap:RNEW]", final_id="[ap:FINALNEW]")
    newer[0] = node("[ap:LATE]", "Cost plan · earlier record, cut at -306")
    mid = [node("[ap:MID]", "Cost plan · earlier record, cut at -162")]
    s1 = [node("[ap:S1]", "Cost plan · earlier record, cut at -301", note="Cut from [ap:PROG].")]
    s2 = [node("[ap:S2]", "Cost plan · earlier record, cut at -301 · 2026-12-01", note="Cut from [ap:PROG].")]
    docks = {"[ap:HAND]": older, "[ap:MID]": mid, "[ap:LATE]": newer, "[ap:S1]": s1, "[ap:S2]": s2}
    runtime = earlier_runtime(live, docks,
                              dock_reply={"rows": [
                                  {"uuid": handle,
                                   "title": name,
                                   "note": "Cut from [ap:PROG]."}
                                  for handle, name in (
                                      ("[ap:HAND]", "[ap:HAND] Cost plan · earlier record"),
                                      ("[ap:MID]", "[ap:MID] Cost plan · earlier record, cut at -162"),
                                      ("[ap:LATE]", "[ap:LATE] Cost plan · earlier record, cut at -306"),
                                      ("[ap:S1]", "[ap:S1] Cost plan · earlier record, cut at -301"),
                                      ("[ap:S2]", "[ap:S2] Cost plan · earlier record, cut at -301 · 2026-12-01"))]},
                              )
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert tree["earlier_records"] == ["[ap:HAND]", "[ap:MID]", "[ap:S1]", "[ap:S2]", "[ap:LATE]"]
    derived = B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert derived["history_status"] == "valid", derived["diagnostics"]
    assert [i["ap"] for i in derived["inputs"]][:2] == ["[ap:ROLD]", "[ap:RNEW]"]


def test_unnumbered_earlier_record_fallback(monkeypatch, tmp_path):
    """Compatibility fallback, not an age: a hand-made Dock whose title and line
    both lack a number is kept, placed before every numbered Dock, in the
    owner's discovery order. No ordinal is invented."""
    ledger = tmp_path / "archive" / "cuts.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                  "dock": "[ap:NUM]"}) + "\n", encoding="utf-8")
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(ledger))
    live = [node("[ap:PROG]", "Cost plan",
                 note="Earlier record: [ap:FIRST]\nEarlier record: [ap:SECOND]\n"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    first = [node("[ap:FIRST]", "Cost plan · earlier record"),
             node("[ap:FIRSTROW]", "A kept row", "[ap:FIRST]")]
    second = [node("[ap:SECOND]", "Cost plan · earlier record")]
    numbered = [node("[ap:NUM]", "Cost plan · earlier record, cut at -010")]
    runtime = earlier_runtime(live, {"[ap:FIRST]": first, "[ap:SECOND]": second, "[ap:NUM]": numbered})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert tree["earlier_records"] == ["[ap:FIRST]", "[ap:SECOND]", "[ap:NUM]"]
    assert any(row["id"] == "[ap:FIRSTROW]" and row["earlier_record"]["dock"] == "[ap:FIRST]"
               for row in tree["nodes"])


def test_unreadable_named_earlier_record_fails_preflight(monkeypatch, tmp_path):
    ledger = tmp_path / "archive" / "cuts.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                  "dock": "[ap:GONE]"}) + "\n", encoding="utf-8")
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(ledger))
    live = [node("[ap:PROG]", "PROGRAM"), node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]

    async def call(family, verb, params, **kwargs):
        assert (family, verb) == ("node", "scry") and params["root_handle"] == "[ap:PROG]"
        return earlier_reply(live)

    notes = {"[ap:PAGE]": ("[ap:PAGE] Conductor return · return-17", page()),
             "[ap:PROG]": ("[ap:PROG] Cost plan", "The root note.")}

    async def read_note(handle):
        return notes[handle]

    runtime = B.BookkeepingRuntime(SimpleNamespace(call=call, read_note=read_note))
    # The offline Room seam WO-3 requires: this test's inventory must fail before any policy is asked.
    runtime.room = SimpleNamespace(
        program=lambda handle: {"ok": True, "data": {"kind": "full"}},
        policy=lambda handle: {"ok": True, "data": {"kind": "full", "policy": {"profile": "minimal"}}})
    with pytest.raises(B.BookkeepingError) as error:
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert error.value.code == "inventory_unreadable" and "[ap:GONE]" in str(error.value)


def test_absent_ledger_proceeds_quietly(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "absent" / "cuts.jsonl"))
    live = [node("[ap:PROG]", "PROGRAM", note="Earlier record: [ap:EARLY]\n"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    runtime = earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit("[ap:EARLY]", "[ap:PAST]", "[ap:R1]")})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert tree["earlier_records"] == ["[ap:EARLY]"]
    assert capsys.readouterr().err == ""


def test_unreadable_ledger_note_is_printed(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path))  # a directory cannot be read
    live = [node("[ap:PROG]", "PROGRAM", note="Earlier record: [ap:EARLY]\n"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    runtime = earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit("[ap:EARLY]", "[ap:PAST]", "[ap:R1]")})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    captured = capsys.readouterr()
    assert "cut ledger could not be read" in captured.err
    assert tree["earlier_records"] == ["[ap:EARLY]"]
    assert any(row["id"] == "[ap:R1]" for row in tree["nodes"])


# --- U1 maintenance: the inventory's retained-anchor order evidence. ---

RETAINED_ARCHIVE = {"archive": {"root_ids": ["[ap:R]"], "source_parent_id": "[ap:PROG]",
                                "exported_at": "2026-12-03T02:28:53Z"},
                    "nodes": [{"id": "[ap:R]", "parent_id": "[ap:PROG]", "name": "📦 📁 Unit R",
                               "note": "", "priority": 200}]}
RETAINED_SNAPSHOT_RECORDS = [
    {"id": "[ap:PROG]", "ap_id": "[ap:PROG]", "parent_id": "[ap:OUTSIDE]", "name": "[ap:PROG] PROGRAM",
     "note": "", "priority": None},
    {"id": "[ap:A]", "ap_id": "[ap:A]", "parent_id": "[ap:PROG]", "name": "[ap:A] A", "note": "",
     "priority": 100},
    {"id": "[ap:R]", "ap_id": "[ap:R]", "parent_id": "[ap:PROG]", "name": "[ap:R] R", "note": "",
     "priority": 200},
    {"id": "[ap:C]", "ap_id": "[ap:C]", "parent_id": "[ap:PROG]", "name": "[ap:C] C", "note": "",
     "priority": 300}]


def retained_world(tmp_path, *, archive=RETAINED_ARCHIVE, records=RETAINED_SNAPSHOT_RECORDS,
                   write_archive=True):
    """A fake archive export and a fake complete pre-cut snapshot in tmp_path."""
    archive_path = tmp_path / "workflowy" / "unit-r-export.json"
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if write_archive:
        archive_path.write_text(json.dumps(archive), encoding="utf-8")
    snapshot_path = tmp_path / "snapshots" / "314.json"
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps({"inventory_complete": True,
                                         "snapshot_timestamp": "2026-12-02T01:16:00.397820+00:00",
                                         "nodes_export": {"nodes": records}}), encoding="utf-8")
    return archive_path, snapshot_path


def retained_row(archive_path, archive_id="[ap:R]", name="📦 📁 Unit R"):
    """The served row of an archived subtree root: the marker, never the 📦 title, says so."""
    return node(archive_id, name, "[ap:PROG]", priority=999,
                _nexus_archive={"archive_file": str(archive_path), "archive_root": archive_id,
                                "exported_at": "2026-12-03T02:28:53Z", "archive_name": name,
                                "state": "active"})


def retained_placement_event(snapshot_path, sha256, anchor="[ap:R]"):
    """One placement event whose evidence cites the snapshot file exactly as attestation stores it."""
    return {"event": "placement", "program": "[ap:PROG]", "root": "[ap:PROG]", "dock": "[ap:DOCK]",
            "placements": [{"root": "[ap:M]", "original_parent": "[ap:PROG]",
                            "after": anchor, "before": "[ap:C]"}],
            "evidence": {"snapshot": str(snapshot_path), "sha256": sha256,
                         "snapshot_timestamp": "2026-12-02T01:16:00.397820+00:00"}}


def retained_mapping(events, nodes, program="[ap:PROG]"):
    """The loader called directly on the runtime's row shape, through the production
    recorded_placements."""
    from oc_archive_cut import recorded_placements
    from oc_archive_inventory import inventory_row
    normalized = [inventory_row({**n, "id": n.get("id") or n.get("uuid"),
                                 "parent_id": n.get("parent_id", n.get("parent"))}, i)
                  for i, n in enumerate(nodes)]
    placements, _order = recorded_placements(events, program, program)
    return B._retained_anchor_order(normalized, events, program, program, placements)


def test_inventory_supplies_retained_anchor_order(monkeypatch, tmp_path):
    archive_path, snapshot_path = retained_world(tmp_path)
    digest = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
    ledger_line(monkeypatch, tmp_path, retained_placement_event(snapshot_path, digest))
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:A]", "live row", "[ap:PROG]", priority=100),
            node("[ap:C]", "live row", "[ap:PROG]", priority=300),
            retained_row(archive_path)]
    kept = copy.deepcopy(live)
    runtime = earlier_runtime(live, {"[ap:DOCK]": [node("[ap:DOCK]", "Cost plan · earlier record")]})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    entry = tree["retained_anchor_order"]["[ap:R]"]
    assert entry["unavailable"] == []
    assert entry["witnesses"] == [{
        "original_parent": "[ap:PROG]", "priority": 200,
        "siblings": [{"id": "[ap:A]", "priority": 100}, {"id": "[ap:R]", "priority": 200},
                     {"id": "[ap:C]", "priority": 300}],
        "snapshot": str(snapshot_path), "snapshot_sha256": digest,
        "snapshot_timestamp": "2026-12-02T01:16:00.397820+00:00",
        "dock": "[ap:DOCK]", "position": 0,
        "archive_file": str(archive_path),
        "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "archive_exported_at": "2026-12-03T02:28:53Z"}]
    # the returned physical rows are unchanged
    by_id = {row["id"]: row for row in tree["nodes"]}
    for original in kept:
        row = by_id[original["id"]]
        for key in ("id", "ap_id", "name", "note", "priority", "_nexus_archive"):
            assert row.get(key) == original.get(key), (original["id"], key)
        assert row["parent_id"] == original["parent"]
        if not row.get("_root_metadata_missing"):  # the scry root's completion is None by contract
            assert row.get("completed") == original.get("completed"), original["id"]


def test_retained_anchor_order_names_unreadable_evidence(monkeypatch, tmp_path):
    """A digest mismatch, a parent mismatch and a missing file each give one unavailable string
    naming the check and the file."""
    archive_path, snapshot_path = retained_world(tmp_path)
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300), retained_row(archive_path)]
    mapping = retained_mapping([retained_placement_event(snapshot_path, "0" * 64)], nodes)
    assert mapping["[ap:R]"]["witnesses"] == []
    assert "does not match the placement event's evidence.sha256" in mapping["[ap:R]"]["unavailable"][0]
    assert str(snapshot_path) in mapping["[ap:R]"]["unavailable"][0]
    # an archive export whose root record sits under another parent
    moved = {**RETAINED_ARCHIVE, "nodes": [{**RETAINED_ARCHIVE["nodes"][0], "parent_id": "[ap:ELSEWHERE]"}]}
    archive_path, snapshot_path = retained_world(tmp_path, archive=moved)
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300), retained_row(archive_path)]
    mapping = retained_mapping([retained_placement_event(
        snapshot_path, hashlib.sha256(snapshot_path.read_bytes()).hexdigest())], nodes)
    assert "not the placement's original parent" in mapping["[ap:R]"]["unavailable"][0]
    # a missing archive file
    archive_path, snapshot_path = retained_world(tmp_path, write_archive=False)
    archive_path.unlink(missing_ok=True)  # the earlier sub-case wrote one at the same path
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300), retained_row(archive_path)]
    mapping = retained_mapping([retained_placement_event(
        snapshot_path, hashlib.sha256(snapshot_path.read_bytes()).hexdigest())], nodes)
    assert "could not be read" in mapping["[ap:R]"]["unavailable"][0]
    assert str(archive_path) in mapping["[ap:R]"]["unavailable"][0]


def test_retained_anchor_order_reads_each_distinct_file_once(monkeypatch, tmp_path):
    """Two anchors whose events cite one snapshot share one read of it; each archive export is
    read once too."""
    records = RETAINED_SNAPSHOT_RECORDS + [
        {"id": "[ap:S]", "ap_id": "[ap:S]", "parent_id": "[ap:PROG]", "name": "[ap:S] S", "note": "",
         "priority": 250}]
    archive_path, snapshot_path = retained_world(tmp_path, records=records)
    second = tmp_path / "workflowy" / "unit-s-export.json"
    second.parent.mkdir(parents=True, exist_ok=True)
    second.write_text(json.dumps({"archive": {"root_ids": ["[ap:S]"], "source_parent_id": "[ap:PROG]",
                                              "exported_at": "2026-12-03T02:28:53Z"},
                                  "nodes": [{"id": "[ap:S]", "parent_id": "[ap:PROG]",
                                             "name": "📦 📁 Unit S", "note": "", "priority": 250}]}),
                      encoding="utf-8")
    digest = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
    events = [retained_placement_event(snapshot_path, digest, anchor="[ap:R]"),
              retained_placement_event(snapshot_path, digest, anchor="[ap:S]")]
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300),
             retained_row(archive_path), retained_row(second, archive_id="[ap:S]", name="📦 📁 Unit S")]
    reads = []
    original = Path.read_bytes

    def counting(path):
        reads.append(str(path))
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", counting)
    mapping = retained_mapping(events, nodes)
    assert set(mapping) == {"[ap:R]", "[ap:S]"}
    assert all(entry["unavailable"] == [] and entry["witnesses"] for entry in mapping.values())
    assert reads.count(str(snapshot_path)) == 1
    assert reads.count(str(archive_path)) == 1 and reads.count(str(second)) == 1


def test_retained_anchor_order_ignores_live_served_and_unreferenced_roots(monkeypatch, tmp_path):
    """A live-served anchor (no marker) and an archive root no placement names are never
    selected."""
    archive_path, snapshot_path = retained_world(tmp_path)
    digest = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
    event = {"event": "placement", "program": "[ap:PROG]", "root": "[ap:PROG]", "dock": "[ap:DOCK]",
             "placements": [{"root": "[ap:M]", "original_parent": "[ap:PROG]", "after": "[ap:C]",
                             "before": None}],
             "evidence": {"snapshot": str(snapshot_path), "sha256": digest}}
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300), retained_row(archive_path)]
    assert retained_mapping([event], nodes) == {}


def test_retained_anchor_order_forward_cut_witness(monkeypatch, tmp_path):
    """A cut receipt cites no snapshot: its anchor still gets one witness, built from the archive
    export alone with the receipt's dock and position."""
    archive_path, snapshot_path = retained_world(tmp_path)
    event = {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]", "dock": "[ap:DOCK]",
             "number": 4, "frozen_roots": ["[ap:M]"],
             "placements": [{"root": "[ap:M]", "original_parent": "[ap:PROG]", "after": "[ap:R]",
                             "before": "[ap:C]"}]}
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300), retained_row(archive_path)]
    mapping = retained_mapping([event], nodes)
    assert mapping["[ap:R]"]["unavailable"] == []
    assert mapping["[ap:R]"]["witnesses"] == [{
        "original_parent": "[ap:PROG]", "priority": 200, "siblings": None,
        "snapshot": None, "snapshot_sha256": None, "snapshot_timestamp": None,
        "dock": "[ap:DOCK]", "position": 0, "archive_file": str(archive_path),
        "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "archive_exported_at": "2026-12-03T02:28:53Z"}]


def test_plain_parent_sibling_note_is_printed(monkeypatch, tmp_path, capsys):
    """A program root under a plain (non-Dock) parent is a supported layout:
    the refused sibling listing prints its note and never refuses the plan."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:PAST]"],
               arrangement={"[ap:PROG]": ["[ap:PAST]", "[ap:OWN]"]})
    live = [node("[ap:PROG]", "PROGRAM", note="Earlier record: [ap:EARLY]\n",
                 parent_id="11111111-1111-4111-8111-111111111111"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    refusal = {"success": False, "operation": "anchor.dock.peek",
               "error": {"code": "operation_failed",
                          "message": "RuntimeError: Node 11111111-1111-4111-8111-111111111111 is not an Anchor Dock."}}
    runtime = earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit("[ap:EARLY]", "[ap:PAST]", "[ap:R1]")},
                              dock_reply=refusal)
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    captured = capsys.readouterr()
    assert "siblings could not be listed" in captured.err
    assert tree["earlier_records"] == ["[ap:EARLY]"]
    derived = B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert derived["history_status"] == "valid", derived["diagnostics"]


# --- WO2-2 as amended ([ap:CJ00F8]): moved history is reconstructed from recorded placement. ---

def test_moved_rows_read_at_their_own_scope_adjudicator_unit(monkeypatch, tmp_path):
    """WO2-2(a): a live scope's accepted PREFIX absorbs a PREFIX whose row, the PREFIX and its
    acceptance were moved flat into the Dock; with recorded placement the derivation is valid and
    its ordered core equals the before-cut twin's exactly."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=ADJUDICATOR_MOVED,
               arrangement=ADJUDICATOR_ARRANGEMENT)
    tree = asyncio.run(earlier_runtime(adjudicator_live(),
                                       {"[ap:EARLY]": adjudicator_dock()}).inventory("[ap:PROG]"))
    twin = twin_tree(adjudicator_live(), adjudicator_dock(), ADJUDICATOR_ARRANGEMENT)
    twin_status, twin_core, twin_diags = derived_core(twin, ADJUDICATOR_SCOPE)
    assert (twin_status, twin_core) == ("valid", ["[ap:P2]"]), twin_diags
    status, core, diags = derived_core(tree, ADJUDICATOR_SCOPE)
    assert (status, core) == ("valid", ["[ap:P2]"]), diags
    assert core == twin_core


def test_a_moved_row_stays_in_its_own_scope_prefix(monkeypatch, tmp_path):
    """WO2-2(b): a live unit's accepted PREFIX covers [R1, R2] and only R1 moved; valid, and the
    unit chain's core equals the before-cut control's [P1]."""
    arrangement = {"[ap:OWN]": ["[ap:R1]", "[ap:P1]", "[ap:AP1]", "[ap:R2]", "[ap:IM]"]}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:R1]"], arrangement=arrangement)
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]"),
            result("[ap:R2]", "[ap:OWN]"),
            consolidation("[ap:P1]", "[ap:OWN]", ["[ap:R1]", "[ap:R2]"]),
            accept("[ap:P1]", "[ap:OWN]"),
            node("[ap:IM]", "📁 Implementation", "[ap:OWN]"),
            node("[ap:CHAIN]", "📁 Chain 1", "[ap:IM]")]
    dock = [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            result("[ap:R1]", "[ap:EARLY]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    twin = twin_tree(live, dock, arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:CHAIN]")
    assert (twin_status, twin_core) == ("valid", ["[ap:P1]"]), twin_diags
    status, core, diags = derived_core(tree, "[ap:CHAIN]")
    assert (status, core) == ("valid", ["[ap:P1]"]), diags
    assert core == twin_core


def test_a_moved_row_returns_to_its_chain_inside_a_unit(monkeypatch, tmp_path):
    """A row moved out of a chain's Implementation inside a unit returns to that chain — not to
    another unit, and never to the root — and both units derive exactly as the twin."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:LGA]"],
               arrangement=TWO_UNITS_ARRANGEMENT)
    tree = asyncio.run(earlier_runtime(two_units_live(),
                                       {"[ap:EARLY]": two_units_dock()}).inventory("[ap:PROG]"))
    t = B._Tree(tree)
    assert "[ap:LGA]" in [row["id"] for row in t.rows(t.index.rows["[ap:UN1]"])]
    assert "[ap:LGA]" not in [row["id"] for row in t.rows(t.index.rows["[ap:UN2]"])]
    twin = twin_tree(two_units_live(), two_units_dock(), TWO_UNITS_ARRANGEMENT)
    for scope in ("[ap:UN1]", "[ap:UN2]"):
        twin_status, twin_core, twin_diags = derived_core(twin, scope)
        status, core, diags = derived_core(tree, scope)
        assert (status, core) == (twin_status, twin_core), (scope, twin_diags, diags)


def test_a_moved_absorbed_prefix_two_levels_deep(monkeypatch, tmp_path):
    """A moved absorbed PREFIX stays in its scope through transitive absorption: P3 absorbs P2
    (moved, with its acceptance), which absorbed P1; valid, core equal to the twin's."""
    arrangement = {"[ap:OWN]": ["[ap:R1]", "[ap:P1]", "[ap:AP1]", "[ap:R2]", "[ap:P2]", "[ap:AP2]",
                                "[ap:R3]", "[ap:P3]", "[ap:AP3]", "[ap:IM]"]}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:P2]", "[ap:AP2]"],
               arrangement=arrangement)
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]"),
            result("[ap:R1]", "[ap:OWN]"),
            consolidation("[ap:P1]", "[ap:OWN]", ["[ap:R1]"]),
            accept("[ap:P1]", "[ap:OWN]"),
            result("[ap:R2]", "[ap:OWN]"),
            result("[ap:R3]", "[ap:OWN]"),
            consolidation("[ap:P3]", "[ap:OWN]", ["[ap:R3]"], absorbs=["[ap:P2]"]),
            accept("[ap:P3]", "[ap:OWN]"),
            node("[ap:IM]", "📁 Implementation", "[ap:OWN]"),
            node("[ap:CHAIN]", "📁 Chain 1", "[ap:IM]")]
    dock = [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            node("[ap:P2]", "⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE", "[ap:EARLY]",
                 {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 2,
                  "status": "accepted", "covers": {"scope": "[ap:OWN]", "absorbs": ["[ap:P1]"],
                                                   "rows": ["[ap:R2]"]},
                  "sources": ["[ap:R2]"], "evidence": ["[ap:R2]"],
                  "accepted": {"by": "C", "decision": "[ap:AP2]", "cites": "none"}}),
            node("[ap:AP2]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2", "[ap:EARLY]",
                 {"on": "[ap:P2]", "target": {"ap": "[ap:P2]", "version": "rev 2"}})]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    twin = twin_tree(live, dock, arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:CHAIN]")
    assert (twin_status, twin_core) == ("valid", ["[ap:P3]"]), twin_diags
    status, core, diags = derived_core(tree, "[ap:CHAIN]")
    assert (status, core) == ("valid", ["[ap:P3]"]), diags
    assert core == twin_core


def test_a_moved_acceptance_decision_stays_with_its_consolidation(monkeypatch, tmp_path):
    """A moved acceptance DECISION of a SYNTHESIZE is resolved through the virtual placement, so
    the live consolidation still validates exactly as before the cut."""
    arrangement = {"[ap:OWN]": ["[ap:R1]", "[ap:R2]", "[ap:P1]", "[ap:AP1]", "[ap:IM]"]}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:AP1]"], arrangement=arrangement)
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]"),
            result("[ap:R1]", "[ap:OWN]"),
            result("[ap:R2]", "[ap:OWN]"),
            consolidation("[ap:P1]", "[ap:OWN]", ["[ap:R1]", "[ap:R2]"]),
            node("[ap:IM]", "📁 Implementation", "[ap:OWN]"),
            node("[ap:CHAIN]", "📁 Chain 1", "[ap:IM]")]
    dock = [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            node("[ap:AP1]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2", "[ap:EARLY]",
                 {"on": "[ap:P1]", "target": {"ap": "[ap:P1]", "version": "rev 2"}})]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    twin = twin_tree(live, dock, arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:CHAIN]")
    assert (twin_status, twin_core) == ("valid", ["[ap:P1]"]), twin_diags
    status, core, diags = derived_core(tree, "[ap:CHAIN]")
    assert (status, core) == ("valid", ["[ap:P1]"]), diags
    assert core == twin_core


def closed_chain(order, *, exit_parent="[ap:UN3]"):
    """The recon's probe-4 shape: continues legs, a DECISION, a done leg, the certification, and an
    accepted SYNTHESIZE FINAL naming every activity row."""
    legs = {"[ap:LGA]": ("⚖️ RESULT · Leg 1 · continues · @25c090b2", "[ap:IM3]"),
            "[ap:DCA]": ("⚖️ DECISION · open a chain", "[ap:IM3]"),
            "[ap:LGB]": ("⚖️ RESULT · Leg 2 · continues · @25c090b2", "[ap:IM3]"),
            "[ap:LGC]": ("⚖️ RESULT · Leg 3 · done · @25c090b2", "[ap:IM3]"),
            "[ap:EXIT]": ("⚖️ DECISION · unit CERTIFIED", exit_parent)}
    rows = ["[ap:LGA]", "[ap:DCA]", "[ap:LGB]", "[ap:LGC]", "[ap:EXIT]"]
    return [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UN3]", "📁 Unit 3", "[ap:PROG]"),
            node("[ap:IM3]", "📁 Implementation", "[ap:UN3]"),
            *[node(handle, name, parent) for handle, (name, parent) in legs.items() if handle in order],
            consolidation("[ap:FN3]", "[ap:UN3]", rows, kind="FINAL"),
            accept("[ap:FN3]", "[ap:UN3]"),
            node("[ap:UN4]", "📁 Unit 4", "[ap:PROG]")]


def closed_chain_dock(moved):
    parts = {"[ap:DCA]": node("[ap:DCA]", "⚖️ DECISION · open a chain", "[ap:EARLY]"),
             "[ap:LGC]": node("[ap:LGC]", "⚖️ RESULT · Leg 3 · done · @25c090b2", "[ap:EARLY]"),
             "[ap:EXIT]": node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:EARLY]")}
    return [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            *[parts[handle] for handle in moved]]


CHAIN_ARRANGEMENT = {"[ap:PROG]": ["[ap:UN3]", "[ap:UN4]"],
                     "[ap:UN3]": ["[ap:IM3]", "[ap:EXIT]", "[ap:FN3]", "[ap:AFN3]"],
                     "[ap:IM3]": ["[ap:LGA]", "[ap:DCA]", "[ap:LGB]", "[ap:LGC]"]}
CHAIN_LIVE = [node("[ap:PROG]", "PROGRAM"),
              node("[ap:UN3]", "📁 Unit 3", "[ap:PROG]"),
              node("[ap:IM3]", "📁 Implementation", "[ap:UN3]"),
              node("[ap:LGA]", "⚖️ RESULT · Leg 1 · continues · @25c090b2", "[ap:IM3]"),
              node("[ap:LGB]", "⚖️ RESULT · Leg 2 · continues · @25c090b2", "[ap:IM3]"),
              consolidation("[ap:FN3]", "[ap:UN3]",
                            ["[ap:LGA]", "[ap:DCA]", "[ap:LGB]", "[ap:LGC]", "[ap:EXIT]"], kind="FINAL"),
              accept("[ap:FN3]", "[ap:UN3]"),
              node("[ap:UN4]", "📁 Unit 4", "[ap:PROG]")]


def test_a_moved_exit_witness_keeps_its_final_valid(monkeypatch, tmp_path):
    """A moved exit witness named in a live chain FINAL's evidence is below its scope again only
    through the virtual placement; the FINAL keeps its exit witness and the core of the twin."""
    arrangement = {**CHAIN_ARRANGEMENT}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:DCA]", "[ap:LGC]", "[ap:EXIT]"],
               arrangement=arrangement)
    live = [row for row in CHAIN_LIVE if row["id"] not in ("[ap:DCA]", "[ap:LGC]", "[ap:EXIT]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": closed_chain_dock(
        ["[ap:DCA]", "[ap:LGC]", "[ap:EXIT]"])}).inventory("[ap:PROG]"))
    twin = twin_tree(live, closed_chain_dock(["[ap:DCA]", "[ap:LGC]", "[ap:EXIT]"]), arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:UN4]")
    assert (twin_status, twin_core) == ("valid", ["[ap:FN3]"]), twin_diags
    status, core, diags = derived_core(tree, "[ap:UN4]")
    assert (status, core) == ("valid", ["[ap:FN3]"]), diags
    assert core == twin_core
    assert not any("no exit witness" in d["message"] for d in diags)


def test_interleaved_cuts_keep_chronology(monkeypatch, tmp_path):
    """The DECISION and Leg 3 move in one cut, the certification in a second (its anchor recorded
    after the first cut's rows had left), and the derivation stays valid with the twin's core."""
    first = {**CHAIN_ARRANGEMENT}
    second = {**CHAIN_ARRANGEMENT, "[ap:IM3]": ["[ap:LGA]", "[ap:LGB]"]}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:DCA]", "[ap:LGC]"],
               arrangement=first, number=4)
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:EXIT]"],
               arrangement=second, number=5)
    live = [row for row in CHAIN_LIVE if row["id"] not in ("[ap:DCA]", "[ap:LGC]", "[ap:EXIT]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": closed_chain_dock(
        ["[ap:DCA]", "[ap:LGC]", "[ap:EXIT]"])}).inventory("[ap:PROG]"))
    t = B._Tree(tree)
    assert [row["id"] for row in t.children["[ap:IM3]"]] == ["[ap:LGA]", "[ap:DCA]", "[ap:LGB]", "[ap:LGC]"]
    assert [row["id"] for row in t.rows(t.index.rows["[ap:UN3]"])] == [
        "[ap:LGA]", "[ap:DCA]", "[ap:LGB]", "[ap:LGC]", "[ap:EXIT]", "[ap:FN3]", "[ap:AFN3]"]
    twin = twin_tree(live, closed_chain_dock(["[ap:DCA]", "[ap:LGC]", "[ap:EXIT]"]), CHAIN_ARRANGEMENT)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:UN4]")
    assert (twin_status, twin_core) == ("valid", ["[ap:FN3]"]), twin_diags
    status, core, diags = derived_core(tree, "[ap:UN4]")
    assert (status, core) == ("valid", ["[ap:FN3]"]), diags
    assert core == twin_core


def test_exclusion_blindness_survives_a_cut(monkeypatch, tmp_path):
    """Exclusion through below and path: a clean-room reader blinded to its unit's Implementation
    dock does not receive the unit's moved leg, and a sibling unit's reader receives neither."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:LGA]"],
               arrangement=TWO_UNITS_ARRANGEMENT)
    tree = asyncio.run(earlier_runtime(two_units_live(),
                                       {"[ap:EARLY]": two_units_dock()}).inventory("[ap:PROG]"))
    twin = twin_tree(two_units_live(), two_units_dock(), TWO_UNITS_ARRANGEMENT)
    for scope, assignment in (("[ap:UN1]", {"scope": "[ap:UN1]", "reads_forbidden": ["[ap:IM1]"]}),
                              ("[ap:UN2]", {"scope": "[ap:UN2]"})):
        twin_got = B.derive_inputs(twin, assignment, {})
        cut_got = B.derive_inputs(tree, assignment, {})
        assert cut_got["history_status"] == "valid" == twin_got["history_status"], (scope, cut_got)
        assert [i["ap"] for i in cut_got["inputs"]] == [i["ap"] for i in twin_got["inputs"]]
        assert [i["ap"] for i in cut_got["inputs"]] == [], scope  # the moved leg reaches neither reader


def test_conflicting_placements_fail_named(monkeypatch, tmp_path):
    """Two different recorded placements for one root are a named history_unreadable, never a
    silent choice."""
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:LGA]"],
               arrangement=TWO_UNITS_ARRANGEMENT)
    ledger_line(monkeypatch, tmp_path, {"event": "placement", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]", "placements": [], "unplaced": [], "evidence": {}})
    ledger_line(monkeypatch, tmp_path, {"event": "placement", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]",
                                        "placements": [{"root": "[ap:LGA]", "original_parent": "[ap:PROG]",
                                                        "after": None, "before": None}],
                                        "unplaced": [], "evidence": {}})
    tree = asyncio.run(earlier_runtime(two_units_live(),
                                       {"[ap:EARLY]": two_units_dock()}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:UN2]"}, {})
    assert error.value.code == "history_unreadable"
    assert "conflicting placements" in str(error.value)


def test_a_placement_whose_parent_is_absent_fails_named(monkeypatch, tmp_path):
    """A placement whose original parent is absent from the tree is the named failure."""
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]"})
    ledger_line(monkeypatch, tmp_path, {"event": "placement", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]",
                                        "placements": [{"root": "[ap:LGA]", "original_parent": "[ap:NOPE]",
                                                        "after": None, "before": None}],
                                        "unplaced": [], "evidence": {}})
    tree = asyncio.run(earlier_runtime(two_units_live(),
                                       {"[ap:EARLY]": two_units_dock()}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:UN2]"}, {})
    assert error.value.code == "history_unreadable"
    assert "original parent missing" in str(error.value) and "[ap:LGA]" in str(error.value)


def test_no_evidence_fails_named_for_every_shape(monkeypatch, tmp_path):
    """For each moved-row shape, the same fixture without recorded placement raises the named
    history_unreadable, naming the roots and the attestation route — never root placement."""
    # shape 1: the root-note dock with a closed unit moved whole
    live = [node("[ap:PROG]", "PROGRAM", note="Earlier record: [ap:EARLY]\n"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit(
        "[ap:EARLY]", "[ap:PAST]", "[ap:R1]")}, json_strings=True).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert error.value.code == "history_unreadable"
    assert "[ap:PAST]" in str(error.value) and "attest" in str(error.value)
    # shape 2: the ledger-named dock, old-format receipt (no placement field)
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]"})
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": closed_earlier_unit(
        "[ap:EARLY]", "[ap:PAST]", "[ap:R1]")}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert error.value.code == "history_unreadable" and "[ap:PAST]" in str(error.value)
    # shape 3: the adjudicator shape, old-format receipt
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]"}, path=tmp_path / "s3" / "cuts.jsonl")
    tree = asyncio.run(earlier_runtime(adjudicator_live(),
                                       {"[ap:EARLY]": adjudicator_dock()}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert error.value.code == "history_unreadable"
    assert "3 moved row(s)" in str(error.value) and "[ap:R1]" in str(error.value)
    # shape 4: the order-by-cut shape, old receipts for both numbered docks
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:HAND]"}, path=tmp_path / "s4" / "cuts.jsonl")
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:LATE]"}, path=tmp_path / "s4" / "cuts.jsonl")
    chain_live = [node("[ap:PROG]", "Cost plan",
                       note="Earlier record, cut at -036: [ap:HAND]\nEarlier record, cut at -162: [ap:MID]\n",
                       parent_id="11111111-1111-4111-8111-111111111111"),
                  node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    older = closed_earlier_unit("[ap:HAND]", "[ap:PASTH]", "[ap:ROLD]", final_id="[ap:FINALOLD]")
    older[0] = node("[ap:HAND]", "Cost plan · earlier record")
    newer = closed_earlier_unit("[ap:LATE]", "[ap:PASTL]", "[ap:RNEW]", final_id="[ap:FINALNEW]")
    newer[0] = node("[ap:LATE]", "Cost plan · earlier record, cut at -306")
    mid = [node("[ap:MID]", "Cost plan · earlier record, cut at -162")]
    tree = asyncio.run(earlier_runtime(chain_live, {"[ap:HAND]": older, "[ap:MID]": mid, "[ap:LATE]": newer},
                                      dock_reply={"rows": []}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert error.value.code == "history_unreadable"
    assert "[ap:PASTH]" in str(error.value) and "[ap:PASTL]" in str(error.value)
    # shape 5: the plain-parent sibling dock
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]"}, path=tmp_path / "s5" / "cuts.jsonl")
    plain = [node("[ap:PROG]", "PROGRAM", note="Earlier record: [ap:EARLY]\n",
                  parent_id="11111111-1111-4111-8111-111111111111"),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    refusal = {"success": False, "operation": "anchor.dock.peek",
               "error": {"code": "operation_failed",
                         "message": "RuntimeError: Node 11111111-1111-4111-8111-111111111111 is not an Anchor Dock."}}
    tree = asyncio.run(earlier_runtime(plain, {"[ap:EARLY]": closed_earlier_unit(
        "[ap:EARLY]", "[ap:PAST]", "[ap:R1]")}, dock_reply=refusal).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert error.value.code == "history_unreadable" and "[ap:PAST]" in str(error.value)


def test_an_unplaced_root_is_unreachable(monkeypatch, tmp_path):
    """With one unplaced root: the derivation raises by name, no walk ever lists the root or its
    descendants, the size measurement answers unavailable without raising, and the runtime child
    listing stays physical."""
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]"})
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    dock = closed_earlier_unit("[ap:EARLY]", "[ap:PAST]", "[ap:R1]")
    runtime = earlier_runtime(live, {"[ap:EARLY]": dock})
    tree = asyncio.run(runtime.inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:OWN]"}, {})
    assert error.value.code == "history_unreadable"
    t = B._Tree(tree)
    walked = [row["id"] for row in t.rows(t.root)]
    assert "[ap:PAST]" not in walked and "[ap:R1]" not in walked
    leaves = B._History(t, {}, {}).scope(t.root)
    assert "[ap:PAST]" not in [leaf.get("ap") for leaf in leaves]
    sizes = B._open_prefix_sizes({"state": {"kind": "full"}, "tree": tree, "policy": {}})
    assert sizes and all(row["prefix"] is None and row["bytes"] is None
                         and row["basis"] == "PREFIX note subtree UTF-8"
                         and "moved rows lack recorded placement" in row["reason"] for row in sizes)
    assert [row["id"] for row in asyncio.run(runtime.children("[ap:PROG]"))] == ["[ap:OWN]"]
    assert [row["id"] for row in asyncio.run(runtime.children("[ap:EARLY]"))] == ["[ap:PAST]"]


def test_open_prefix_sizes_enumerates_units_through_the_scope_classifier():
    """Ledger U1-A4-F9: open units are enumerated through the scope classifier
    (the anchored kind word) — KAGHVA's phantom shapes, a helper socket and a
    DECISION titled with Unit, are not open units, and a completed unit is not
    one either; the real open unit is, with its null-byte reason row."""
    tree = {"root": "[ap:PROG]", "nodes": [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit U1 · the real open unit", "[ap:PROG]"),
        node("[ap:UNIT2]", "📁 Unit U2 · finished", "[ap:PROG]", completed=True),
        node("[ap:HELPER]", "⚡ HELPER · Unit 2 spec · read-only", "[ap:PROG]"),
        node("[ap:DEC]", "⚖️ DECISION · open Unit U03 · on [ap:HOST] · conductor", "[ap:PROG]")]}
    sizes = B._open_prefix_sizes({"state": {"kind": "full"}, "tree": tree, "policy": {}})
    assert [row["unit"] for row in sizes] == ["[ap:UNIT]"], sizes
    assert sizes[0]["prefix"] is None and sizes[0]["bytes"] is None
    assert sizes[0]["reason"] == "This open unit has no accepted PREFIX."


def test_the_lane_container_is_never_a_moved_root(monkeypatch, tmp_path):
    """Through the production inventory: a program-lane moved root and a Working-notes root moved
    through the earlier lane are both placed; the lane itself is a container, never unplaced."""
    from oc_archive_cut import EARLIER_WORKING
    arrangement = {"[ap:PROG]": ["[ap:UNIT0]", "[ap:WN]", "[ap:UNIT]"],
                   "[ap:UNIT0]": ["[ap:R1]", "[ap:EXIT0]", "[ap:FIN0]"],
                   "[ap:WN]": ["[ap:WNR]"]}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:UNIT0]", "[ap:WNR]"],
               arrangement=arrangement)
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:WN]", "📁 Working notes", "[ap:PROG]"),
            node("[ap:UNIT]", "📁 Unit 2", "[ap:PROG]"),
            node("[ap:IM]", "📁 Implementation", "[ap:UNIT]"),
            node("[ap:OWN]", "📁 Chain 1", "[ap:IM]")]
    dock = [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            node("[ap:UNIT0]", "📁 Unit 0", "[ap:EARLY]"),
            result("[ap:R1]", "[ap:UNIT0]"),
            node("[ap:EXIT0]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT0]"),
            node("[ap:FIN0]", "⚖️ CONSOLIDATION · accepted · FINAL · SELECT", "[ap:UNIT0]",
                 {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 2,
                  "status": "accepted", "covers": {"scope": "[ap:UNIT0]", "absorbs": [],
                                                   "rows": ["[ap:R1]", "[ap:EXIT0]"]},
                  "sources": ["[ap:R1]"], "evidence": ["[ap:EXIT0]"],
                  "reads": [{"ap": "[ap:R1]", "how": "note"}],
                  "accepted": {"by": "C", "decision": "[ap:AFIN0]", "cites": "none"}}),
            node("[ap:LANE]", EARLIER_WORKING, "[ap:EARLY]"),
            node("[ap:WNR]", "A kept working note", "[ap:LANE]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    t = B._Tree(tree)
    assert t.unplaced == []
    assert t.vparent["[ap:UNIT0]"] == "[ap:PROG]"
    assert t.vparent["[ap:WNR]"] == "[ap:WN]"  # the program's own 📁 Working notes
    assert not any(entry["root"] == "[ap:LANE]" for entry in t.unplaced)
    twin = twin_tree(live, dock, arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:OWN]")
    assert twin_status == "valid" and twin_core, twin_diags
    status, core, diags = derived_core(tree, "[ap:OWN]")
    assert (status, core) == (twin_status, twin_core), diags


def test_the_lane_root_without_placement_fails_naming_it(monkeypatch, tmp_path):
    from oc_archive_cut import EARLIER_WORKING
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:UNIT0]"],
               arrangement={"[ap:PROG]": ["[ap:UNIT0]", "[ap:WN]", "[ap:UNIT]"],
                            "[ap:UNIT0]": ["[ap:R1]", "[ap:EXIT0]", "[ap:FIN0]"]})
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]", "number": 5, "frozen_roots": ["[ap:WNR]"],
                                        "placements": []})
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:WN]", "📁 Working notes", "[ap:PROG]"),
            node("[ap:UNIT]", "📁 Unit 2", "[ap:PROG]")]
    dock = [node("[ap:EARLY]", "Cost plan · earlier record, cut at -004"),
            node("[ap:UNIT0]", "📁 Unit 0", "[ap:EARLY]"),
            result("[ap:R1]", "[ap:UNIT0]"),
            node("[ap:EXIT0]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT0]"),
            node("[ap:FIN0]", "⚖️ CONSOLIDATION · accepted · FINAL · SELECT", "[ap:UNIT0]",
                 {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 2,
                  "status": "accepted", "covers": {"scope": "[ap:UNIT0]", "absorbs": [],
                                                   "rows": ["[ap:R1]", "[ap:EXIT0]"]},
                  "sources": ["[ap:R1]"], "evidence": ["[ap:EXIT0]"],
                  "reads": [{"ap": "[ap:R1]", "how": "note"}],
                  "accepted": {"by": "C", "decision": "[ap:AFIN0]", "cites": "none"}}),
            node("[ap:LANE]", EARLIER_WORKING, "[ap:EARLY]"),
            node("[ap:WNR]", "A kept working note", "[ap:LANE]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:UNIT]"}, {})
    assert error.value.code == "history_unreadable"
    assert "[ap:WNR]" in str(error.value)
    assert EARLIER_WORKING not in str(error.value) and "[ap:LANE]" not in str(error.value)


@pytest.mark.parametrize("mark", ["", "📦 "])
def test_the_lane_is_a_container_whether_its_dock_is_live_or_archive_served(monkeypatch, tmp_path, mark):
    """WO3-1(a): the maintained lane fixture with a new-format receipt recording both roots, served
    live or as the archives serve an exported Dock (every Dock node's name carrying the leading 📦
    mark, the shape oc_view_story._plain_title and test_oc_view_story's exported-Dock fixture
    model). Both roots are placed under their recorded parents, the lane is never unplaced, and the
    derivation equals the identical live-served Dock's and the before-cut twin's exactly."""
    from oc_archive_cut import EARLIER_WORKING
    arrangement = {"[ap:PROG]": ["[ap:UNIT0]", "[ap:WN]", "[ap:UNIT]"],
                   "[ap:UNIT0]": ["[ap:R1]", "[ap:EXIT0]", "[ap:FIN0]"],
                   "[ap:WN]": ["[ap:WNR]"]}
    ledger_cut(monkeypatch, tmp_path, dock="[ap:EARLY]", moved=["[ap:UNIT0]", "[ap:WNR]"],
               arrangement=arrangement)
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:WN]", "📁 Working notes", "[ap:PROG]"),
            node("[ap:UNIT]", "📁 Unit 2", "[ap:PROG]"),
            node("[ap:IM]", "📁 Implementation", "[ap:UNIT]"),
            node("[ap:OWN]", "📁 Chain 1", "[ap:IM]")]

    def dock_rows(prefix):
        fin = {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 2,
               "status": "accepted", "covers": {"scope": "[ap:UNIT0]", "absorbs": [],
                                                "rows": ["[ap:R1]", "[ap:EXIT0]"]},
               "sources": ["[ap:R1]"], "evidence": ["[ap:EXIT0]"],
               "reads": [{"ap": "[ap:R1]", "how": "note"}],
               "accepted": {"by": "C", "decision": "[ap:AFIN0]", "cites": "none"}}
        return [node("[ap:EARLY]", prefix + "Cost plan · earlier record, cut at -004"),
                node("[ap:UNIT0]", prefix + "📁 Unit 0", "[ap:EARLY]"),
                node("[ap:R1]", prefix + "⚖️ RESULT · done · @25c090b2", "[ap:UNIT0]"),
                node("[ap:EXIT0]", prefix + "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT0]"),
                node("[ap:FIN0]", prefix + "⚖️ CONSOLIDATION · accepted · FINAL · SELECT", "[ap:UNIT0]", fin),
                node("[ap:LANE]", prefix + EARLIER_WORKING, "[ap:EARLY]"),
                node("[ap:WNR]", prefix + "A kept working note", "[ap:LANE]")]

    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock_rows(mark)}).inventory("[ap:PROG]"))
    served_live = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock_rows("")}).inventory("[ap:PROG]"))
    twin = twin_tree(live, dock_rows(""), arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:OWN]")
    assert twin_status == "valid" and twin_core, twin_diags
    for got in (derived_core(tree, "[ap:OWN]"), derived_core(served_live, "[ap:OWN]")):
        assert got == (twin_status, twin_core, twin_diags), got
    t = B._Tree(tree)
    assert t.unplaced == []
    assert t.vparent["[ap:UNIT0]"] == "[ap:PROG]"
    assert t.vparent["[ap:WNR]"] == "[ap:WN]"  # the program's own 📁 Working notes
    assert not any(entry["root"] == "[ap:LANE]" for entry in t.unplaced)


def test_a_whole_closed_unit_and_a_working_note_after_export(monkeypatch, tmp_path):
    """WO3-1(b): a closed unit cut whole plus one Working-notes page, the Dock archive-served with
    every node 📦-marked, the receipt recording both placements; valid, with the before-cut twin's
    core (the unit FINAL's leaf) — the shape the round's Q6 probe showed regressed at c50936dc from
    the baseline's valid."""
    arrangement = {"[ap:PROG]": ["[ap:UNIT0]", "[ap:WN]", "[ap:UNIT]"],
                   "[ap:UNIT0]": ["[ap:R1]", "[ap:EXIT0]", "[ap:FIN0]"],
                   "[ap:WN]": ["[ap:WNR]"]}
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]", "number": 4,
                                        "frozen_roots": ["[ap:UNIT0]", "[ap:WNR]"],
                                        "placements": [
                                            {"root": "[ap:UNIT0]", "original_parent": "[ap:PROG]",
                                             "after": None, "before": "[ap:WN]"},
                                            {"root": "[ap:WNR]", "original_parent": "[ap:WN]",
                                             "after": None, "before": None}]})
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:WN]", "📁 Working notes", "[ap:PROG]"),
            node("[ap:UNIT]", "📁 Unit 2", "[ap:PROG]"),
            node("[ap:IM]", "📁 Implementation", "[ap:UNIT]"),
            node("[ap:OWN]", "📁 Chain 1", "[ap:IM]")]
    fin = {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 2,
           "status": "accepted", "covers": {"scope": "[ap:UNIT0]", "absorbs": [],
                                            "rows": ["[ap:R1]", "[ap:EXIT0]"]},
           "sources": ["[ap:R1]"], "evidence": ["[ap:EXIT0]"],
           "reads": [{"ap": "[ap:R1]", "how": "note"}],
           "accepted": {"by": "C", "decision": "[ap:AFIN0]", "cites": "none"}}
    dock = [node("[ap:EARLY]", "📦 Cost plan · earlier record, cut at -004"),
            node("[ap:UNIT0]", "📦 📁 Unit 0", "[ap:EARLY]"),
            node("[ap:R1]", "📦 ⚖️ RESULT · done · @25c090b2", "[ap:UNIT0]"),
            node("[ap:EXIT0]", "📦 ⚖️ DECISION · unit CERTIFIED", "[ap:UNIT0]"),
            node("[ap:FIN0]", "📦 ⚖️ CONSOLIDATION · accepted · FINAL · SELECT", "[ap:UNIT0]", fin),
            node("[ap:LANE]", "📦 📁 Working notes · earlier", "[ap:EARLY]"),
            node("[ap:WNR]", "📦 A kept working note", "[ap:LANE]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    twin = twin_tree(live, dock, arrangement)
    twin_status, twin_core, twin_diags = derived_core(twin, "[ap:OWN]")
    assert (twin_status, twin_core) == ("valid", ["[ap:R1]"]), twin_diags
    got = derived_core(tree, "[ap:OWN]")
    assert got == (twin_status, twin_core, twin_diags), got


def test_the_archived_lane_root_without_placement_fails_naming_it(monkeypatch, tmp_path):
    """WO3-1(c): the archive-served lane fixture without the Working-notes root's placement raises
    history_unreadable naming that root, never the lane (at the pre-fix bytes the lane was named)."""
    from oc_archive_cut import EARLIER_WORKING
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]", "number": 4,
                                        "frozen_roots": ["[ap:UNIT0]"],
                                        "placements": [{"root": "[ap:UNIT0]", "original_parent": "[ap:PROG]",
                                                        "after": None, "before": "[ap:WN]"}]})
    live = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:WN]", "📁 Working notes", "[ap:PROG]"),
            node("[ap:UNIT]", "📁 Unit 2", "[ap:PROG]"),
            node("[ap:IM]", "📁 Implementation", "[ap:UNIT]"),
            node("[ap:OWN]", "📁 Chain 1", "[ap:IM]")]
    fin = {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 2,
           "status": "accepted", "covers": {"scope": "[ap:UNIT0]", "absorbs": [],
                                            "rows": ["[ap:R1]", "[ap:EXIT0]"]},
           "sources": ["[ap:R1]"], "evidence": ["[ap:EXIT0]"],
           "reads": [{"ap": "[ap:R1]", "how": "note"}],
           "accepted": {"by": "C", "decision": "[ap:AFIN0]", "cites": "none"}}
    dock = [node("[ap:EARLY]", "📦 Cost plan · earlier record, cut at -004"),
            node("[ap:UNIT0]", "📦 📁 Unit 0", "[ap:EARLY]"),
            node("[ap:R1]", "📦 ⚖️ RESULT · done · @25c090b2", "[ap:UNIT0]"),
            node("[ap:EXIT0]", "📦 ⚖️ DECISION · unit CERTIFIED", "[ap:UNIT0]"),
            node("[ap:FIN0]", "📦 ⚖️ CONSOLIDATION · accepted · FINAL · SELECT", "[ap:UNIT0]", fin),
            node("[ap:LANE]", "📦 " + EARLIER_WORKING, "[ap:EARLY]"),
            node("[ap:WNR]", "📦 A kept working note", "[ap:LANE]")]
    tree = asyncio.run(earlier_runtime(live, {"[ap:EARLY]": dock}).inventory("[ap:PROG]"))
    with pytest.raises(B.BookkeepingError) as error:
        B.derive_inputs(tree, {"scope": "[ap:UNIT]"}, {})
    assert error.value.code == "history_unreadable"
    assert "[ap:WNR]" in str(error.value)
    assert EARLIER_WORKING not in str(error.value) and "[ap:LANE]" not in str(error.value)


def test_an_appended_attestation_makes_the_reader_shape_valid(monkeypatch, tmp_path):
    """Test 11's last leg: the attestation route's appended event, read back through
    recorded_placements, makes the adjudicator shape valid — discovery itself stays on the
    older cut's plain receipt."""
    import oc_archive_cut as A
    ledger_line(monkeypatch, tmp_path, {"event": "cut", "program": "[ap:PROG]", "root": "[ap:PROG]",
                                        "dock": "[ap:EARLY]", "at": "2026-12-02T19:00:00+00:00"})
    names = {"[ap:PROG]": "[ap:PROG] PROGRAM", "[ap:OWN]": "[ap:OWN] 📁 Unit 2",
             "[ap:IM]": "[ap:IM] 📁 Implementation", "[ap:CHAIN]": "[ap:CHAIN] 📁 Chain 1",
             "[ap:R1]": "[ap:R1] ⚖️ RESULT · done · @25c090b2",
             "[ap:P1]": "[ap:P1] ⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE",
             "[ap:AP1]": "[ap:AP1] ⚖️ DECISION · CONSOLIDATION accepted @rev 2",
             "[ap:R2]": "[ap:R2] ⚖️ RESULT · done · @25c090b2",
             "[ap:P2]": "[ap:P2] ⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE",
             "[ap:AP2]": "[ap:AP2] ⚖️ DECISION · CONSOLIDATION accepted @rev 2"}
    arrangement = ADJUDICATOR_ARRANGEMENT
    records = [{"id": "[ap:PROG]", "parent_id": None, "priority": None, "name": names["[ap:PROG]"],
                "note": "", "created_at": 1, "modified_at": 1},
               {"id": "[ap:OWN]", "parent_id": "[ap:PROG]", "priority": 0, "name": names["[ap:OWN]"],
                "note": "", "created_at": 1, "modified_at": 1}]
    records += [{"id": handle, "parent_id": "[ap:OWN]", "priority": position, "name": names[handle],
                 "note": "", "created_at": 1, "modified_at": 1}
                for position, handle in enumerate(arrangement["[ap:OWN]"])]
    snapshot = {"snapshot_timestamp": "2026-12-01T00:00:00Z", "inventory_complete": True,
                "read_warnings": [], "nodes_export": {"nodes": records}}
    event = A.attest_placements(snapshot, "[ap:PROG]", "[ap:EARLY]", ADJUDICATOR_MOVED,
                                cut_ats=["2026-12-02T19:00:00+00:00"])
    assert len(event["placements"]) == 3 and event["unplaced"] == []
    assert all(item["original_parent"] == "[ap:OWN]" for item in event["placements"])
    A.ledger_append(event)
    tree = asyncio.run(earlier_runtime(adjudicator_live(),
                                       {"[ap:EARLY]": adjudicator_dock()}).inventory("[ap:PROG]"))
    status, core, diags = derived_core(tree, ADJUDICATOR_SCOPE)
    assert (status, core) == ("valid", ["[ap:P2]"]), diags


# --- WorkOrder WO-5: identity by resolved node, not spelling. ---

class AliasRuntime(StepRuntime):
    root_uuid = "11111111-1111-4111-8111-111111111111"
    old_uuid = "22222222-2222-4222-8222-222222222222"

    async def read_note(self, handle):
        aliases = {self.root_uuid: "[ap:PROG]", self.old_uuid: "[ap:OLD]",
                   self.root_uuid[:8]: "[ap:PROG]", self.old_uuid[:8]: "[ap:OLD]"}
        return await super().read_note(aliases.get(handle, handle))

    async def inventory(self, program):
        tree = await super().inventory(program)
        aliases = {"[ap:PROG]": self.root_uuid, "[ap:OLD]": self.old_uuid}
        tree["root"] = self.root_uuid
        for row in tree["nodes"]:
            row["id"] = aliases.get(row["id"], row["id"])
            row["parent"] = aliases.get(row["parent"], row["parent"])
        return tree


@pytest.mark.parametrize("spelling", ["full uuid", "8-hex", "quick support"])
def test_returned_socket_alias_resolves_the_same_row(tmp_path, spelling):
    runtime = AliasRuntime(tmp_path, quick=spelling == "quick support")
    if spelling == "quick support":
        name, text = runtime.notes["[ap:PROG]"]
        support = [{"role": "PROMPT_AUTHOR", "socket": "[ap:OLD]", "session": "cc-author", "state": "running"}]
        runtime.notes["[ap:PROG]"] = name, B._apply_edit(
            text, B._field_edit(text, "quick_state", "support", support))
    socket = runtime.old_uuid if spelling == "full uuid" else runtime.old_uuid[:8]
    install(runtime, run_block(returned=[{"socket": socket, "version": "rev 1", "disposition": "resolved"}]))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    if spelling == "quick support":
        state = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
        assert state["support"][0]["state"] == "resolved"
    else:
        assert B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["in_flight"] == []


def test_step_records_the_ordinary_return(tmp_path, monkeypatch):
    """WO2-1(c): a page whose returned entry names the in-flight ordinary seat
    worker, with no pre-written observation and the production producer bound,
    publishes that return's incoming episode and its handled record under one
    canonical return id, with no unavailable-completion limitation."""
    import oc_claude
    monkeypatch.setattr(oc_claude, "status", lambda target: {
        "phase": "done",
        "record": {"last_input_uuid": "native-input-7",
                   "last_activity_at": "2026-12-01T05:55:00Z"},
        "last_result": {"cursor": 70},
    })
    runtime = StepRuntime(tmp_path)
    runtime.returned_observation = B.BookkeepingRuntime.returned_observation.__get__(runtime)
    install(runtime, run_block())
    result = execute(runtime)
    assert result["outcome"] == "completed"
    path = Path(result["observations"]["path"])
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] \
        if path.exists() else []
    seat = [r for r in records if r.get("target_session") == "cc-worker"]
    assert seat, "no observation of the returned ordinary seat reached returns.jsonl"
    assert len({r["return_id"] for r in seat}) == 1
    handled = [r for r in seat if r.get("handled_at")]
    assert handled and all(r["program"] == "[ap:PROG]" for r in handled)
    assert handled[-1]["handler"] == "Conductor" and handled[-1]["base_session"] == "cc-conductor"
    assert not any("completion episode for [ap:OLD]" in str(line)
                   for line in result["observations"].get("limitations", []))


# --- U1 Chain 2 ([ap:A4LUPW]): a resume is proved only by input newer than its witness;
# --- one identity rule, not spelling, in the next-assignment path. ---

CHAIN2_LAND_BY_REFUSAL = (
    "🧮 ses_worker · session · sol61-xhigh|openai/gpt · context 700,000 / 872,000 tokens = 80% (land_by 70%)\n"
    "⛔ at or past land_by: do NOT resume this seat. Fork a fresh seat with the continuation as its task.\n"
)


def _chain2_replace_state(runtime, handle, key, field, value):
    name, note = runtime.notes[handle]
    runtime.notes[handle] = name, B._apply_edit(note, B._field_edit(note, key, field, value))


def _chain2_native_reads(monkeypatch, *, input_id="msg_prior_input", mid="prior-input-uuid"):
    """Controlled native reads: one old stamped OpenCode input, one old Claude input receipt.
    Like production, the Claude status carries last_input_uuid at both levels."""
    import oc_backend
    import oc_claude
    import oc_client
    old_input = {"id": input_id, "type": "user", "metadata": {"stamp": {"socket": "[ap:PAGE]"}}}
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: [copy.deepcopy(old_input)])
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])
    status = {"last_input_uuid": mid, "record": {"last_input_uuid": mid}, "phase": "done"}
    monkeypatch.setattr(oc_claude, "status", lambda sid: copy.deepcopy(status))
    old_receipt = {"status": "completed", "acknowledged": True, "stamp": {"socket": "[ap:PAGE]"}}
    monkeypatch.setattr(oc_backend, "connect", lambda **kwargs: SimpleNamespace(
        call=lambda *args, **kwargs: copy.deepcopy(old_receipt)))


def _chain2_owner(monkeypatch, calls, *, code, text):
    """The controlled native owner: records its argv, writes text, exits with code."""
    class Child:
        pid, returncode = 4242, code

        async def wait(self):
            return code

    async def create(*words, **kwargs):
        calls.append(words)
        if text:
            kwargs["stdout"].write(text.encode())
        return Child()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)


def _chain2_native_boundary(runtime):
    """The production native boundary, not the test double: start, prior-input witness
    and reconciliation; only the OS process and native reads stay controlled."""
    runtime.launcher = "/never/executed/oc.sh"
    runtime.start = B.BookkeepingRuntime.start.__get__(runtime)
    runtime._latest_input = B.BookkeepingRuntime._latest_input.__get__(runtime)
    runtime.reconcile_start = B.BookkeepingRuntime.reconcile_start.__get__(runtime)
    return runtime


class Chain2PageRuntime(PageAliasRuntime):
    """PageAliasRuntime whose write boundary also resolves the page's handle spellings,
    as the daemon's node.edit does; the plain double matches parents by exact string."""

    async def call(self, family, verb, params, **kwargs):
        aliases = {self.page_uuid: "[ap:PAGE]", self.page_uuid[:8]: "[ap:PAGE]"}
        params = copy.deepcopy(params)
        if isinstance(params.get("node_handle"), str):
            params["node_handle"] = aliases.get(params["node_handle"], params["node_handle"])
        return await super().call(family, verb, params, **kwargs)


def _chain2_resume_runtime(tmp_path, target):
    """A full program whose PARTIAL on [ap:PAGE] is resumed in place on its original socket."""
    runtime = PageAliasRuntime(tmp_path / "journal")
    runtime.check_records = B.BookkeepingRuntime.check_records.__get__(runtime)
    _chain2_replace_state(runtime, "[ap:STATE]", "conductor_state", "in_flight", [{
        "socket": "[ap:PAGE]", "session_id": target, "status": "partial",
        "role": "IMPLEMENTER", "agent": "sol61-xhigh",
    }])
    run = run_block(
        returned=[{"socket": "[ap:PAGE]", "version": "rev 1", "disposition": "partial"}],
        next={"mode": "self", "form": "full"},
        start={"command": "seat.resume", "argv": [target, "--socket", "$socket", "--no-wait"]},
    )
    ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
    install(runtime, run, header=fenced({"dispatch": ticket}) + B.REMINDER + "\n")
    return _chain2_native_boundary(runtime)


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_chain2_interrupted_resume_is_not_proved_by_older_input(tmp_path, monkeypatch, backend):
    """WO-1 (1): the intent is persisted, the process stops before the owner runs, and the
    repeat proves nothing from the input the session already held: not completed, and the
    owner is never invoked."""
    _chain2_native_reads(monkeypatch)
    calls = []
    _chain2_owner(monkeypatch, calls, code=0, text="")
    target = "ses_worker" if backend == "opencode" else "cc-11111111-1111-4111-8111-111111111111"
    runtime = _chain2_resume_runtime(tmp_path, target)
    runtime.stop_at = "after native intent", "main"
    with pytest.raises(Interrupted):
        asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert calls == [], "The interrupted resume never reached the owner."
    result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    receipt = result["starts"]["main"]
    assert calls == [], "The repeated operation must not invoke the owner again."
    assert result["outcome"] != "completed", (
        "An input older than this operation's intent is not proof its follow-up was sent.")
    assert receipt["status"] != "running" and receipt["prior_input_read"] is True
    assert receipt["prior_input"] == ("msg_prior_input" if backend == "opencode" else "prior-input-uuid")
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert all(r["status"] != "running" for r in state["in_flight"])


@pytest.mark.parametrize("history", ["dispatch then steer", "dispatch then earlier follow-up"])
def test_chain2_refused_resume_reports_the_refusal_and_is_not_completed(tmp_path, monkeypatch, history):
    """WO-1 (2): the owner refuses at land_by (exit 3, nothing sent); an older stamped
    same-socket instruction must not prove the follow-up, and the refusal text stays visible
    in the stored receipt, in the pending start message and in the printed step output."""
    import oc_client
    dispatch_msg = {"id": "msg_dispatch", "type": "user",
                    "metadata": {"stamp": {"kind": "launch", "socket": "[ap:PAGE]"}}}
    messages = [dispatch_msg, {"id": "msg_reply", "type": "assistant"}, *{
        "dispatch then steer": [{"id": "msg_steer", "type": "user",
                                 "metadata": {"stamp": {"kind": "steer"}}},
                                {"id": "msg_reply2", "type": "assistant"}],
        "dispatch then earlier follow-up": [
            {"id": "msg_follow_up_1", "type": "user",
             "metadata": {"stamp": {"kind": "follow-up", "socket": "[ap:PAGE]"}}},
            {"id": "msg_reply2", "type": "assistant"}],
    }[history]]
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: copy.deepcopy(messages))
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])
    calls = []
    _chain2_owner(monkeypatch, calls, code=3, text=CHAIN2_LAND_BY_REFUSAL)
    runtime = _chain2_resume_runtime(tmp_path, "ses_worker")
    result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    receipt = result["starts"]["main"]
    assert len(calls) == 1, "The existing owner was invoked exactly once."
    assert result["outcome"] != "completed", (
        "The owner refused before sending (exit 3); an older stamped input is not proof of this follow-up.")
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert all(r["status"] != "running" for r in state["in_flight"]), (
        "A refused resume never marks its assignment row running.")
    assert receipt["status"] != "running" and "⛔ at or past land_by" in receipt["output"]
    assert result["pending"]["start main"]["outcome"] == "unknown"
    assert "⛔ at or past land_by" in result["pending"]["start main"]["message"]
    import oc_step
    printed = oc_step.render(result)
    assert "Unfinished effect start main:" in printed and "⛔ at or past land_by" in printed
    assert "⛔ at or past land_by" not in result["next"]


def test_chain2_claude_unread_witness_keeps_the_start_unknown_and_agreeing(tmp_path, monkeypatch):
    """WO-1 (3): the witness read fails while the Claude host is down (recorded unknown, distinct
    from absent), the owner fails without sending, and the repeat after recovery proves nothing
    from the old input: no second owner call, the start receipt not running, and outcome,
    pending list and start receipt in agreement."""
    import oc_backend
    import oc_claude
    import oc_step
    target = "cc-11111111-1111-4111-8111-111111111111"
    host = {"up": False}

    def status(sid):
        if not host["up"]:
            raise ConnectionRefusedError("The Claude host socket is not accepting connections.")
        value = {"last_input_uuid": "prior-input-uuid",
                 "record": {"last_input_uuid": "prior-input-uuid"}, "phase": "done"}
        return copy.deepcopy(value)

    monkeypatch.setattr(oc_claude, "status", status)
    old_receipt = {"status": "completed", "acknowledged": True, "stamp": {"socket": "[ap:PAGE]"}}
    monkeypatch.setattr(oc_backend, "connect", lambda **kwargs: SimpleNamespace(
        call=lambda *args, **kwargs: copy.deepcopy(old_receipt)))
    calls = []
    _chain2_owner(monkeypatch, calls, code=1, text="❌ the Claude host is not reachable; nothing sent.\n")
    runtime = _chain2_resume_runtime(tmp_path, target)
    first = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert len(calls) == 1 and first["outcome"] != "completed"
    host["up"] = True
    result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    receipt = result["starts"]["main"]
    assert len(calls) == 1, "The repeat must not invoke the owner again."
    assert result["outcome"] == "unknown" and receipt["status"] == "unknown", (
        "An unread prior input is unknown, not absent: the old input cannot prove the follow-up that failed.")
    assert receipt["prior_input"] is None and receipt["prior_input_read"] is False
    assert "not accepting connections" in receipt["prior_input_error"]
    assert set(result["pending"]) == {"start main"}
    assert result["pending"]["start main"]["outcome"] == "unknown"
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert all(r["status"] != "running" for r in state["in_flight"])
    assert "the Claude host is not reachable" in oc_step.render(result)


def test_chain2_dispatch_only_refusal_stays_unknown(tmp_path, monkeypatch):
    """WO-1 control (4): with dispatch as the only history input, the captured witness is that
    input; the refused resume proves nothing and stays unknown, as before the change."""
    import oc_client
    messages = [{"id": "msg_dispatch", "type": "user",
                 "metadata": {"stamp": {"kind": "launch", "socket": "[ap:PAGE]"}}},
                {"id": "msg_reply", "type": "assistant"}]
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: copy.deepcopy(messages))
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])
    calls = []
    _chain2_owner(monkeypatch, calls, code=3, text=CHAIN2_LAND_BY_REFUSAL)
    runtime = _chain2_resume_runtime(tmp_path, "ses_worker")
    result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    receipt = result["starts"]["main"]
    assert len(calls) == 1
    assert result["outcome"] == "unknown" and receipt["status"] == "unknown"
    assert receipt["prior_input"] == "msg_dispatch"
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert all(r["status"] != "running" for r in state["in_flight"])


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_chain2_real_send_with_lost_reply_is_recovered_as_running(tmp_path, monkeypatch, backend):
    """WO-1 control (5): the owner really sent (a new stamped input exists after the witness)
    but its reply was lost; reconciliation recovers the start as running from the newer input."""
    import oc_backend
    import oc_claude
    import oc_client
    state = {"sent": False}
    if backend == "opencode":

        def messages(sid):
            history = [{"id": "msg_dispatch", "type": "user",
                        "metadata": {"stamp": {"kind": "launch", "socket": "[ap:PAGE]"}}},
                       {"id": "msg_reply", "type": "assistant"}]
            if state["sent"]:
                history.append({"id": "msg_follow_up", "type": "user",
                                "metadata": {"stamp": {"kind": "follow-up", "socket": "[ap:PAGE]"}}})
            return copy.deepcopy(history)

        monkeypatch.setattr(oc_client, "oc_messages", messages)
        monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])

        def create(*words, **kwargs):
            state["sent"] = True  # The send happened; its reply is lost.
            return _chain2_lost_child()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    else:

        def status(sid):
            mid = "new-input-uuid" if state["sent"] else "prior-input-uuid"
            return {"last_input_uuid": mid, "record": {"last_input_uuid": mid}, "phase": "done"}

        monkeypatch.setattr(oc_claude, "status", status)

        def connect(**kwargs):
            receipt = ({"status": "accepted", "acknowledged": True, "stamp": {"socket": "[ap:PAGE]"}}
                       if state["sent"] else
                       {"status": "completed", "acknowledged": True, "stamp": {"socket": "[ap:PAGE]"}})
            return SimpleNamespace(call=lambda *args, **kwargs: copy.deepcopy(receipt))

        monkeypatch.setattr(oc_backend, "connect", connect)

        def create(*words, **kwargs):
            state["sent"] = True  # The send happened; its reply is lost.
            return _chain2_lost_child()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    target = "ses_worker" if backend == "opencode" else "cc-11111111-1111-4111-8111-111111111111"
    runtime = _chain2_resume_runtime(tmp_path, target)
    result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    receipt = result["starts"]["main"]
    assert receipt["status"] == "running", (
        "A lost reply after a real send is recovered by its newer stamped input.")
    assert result["outcome"] == "completed"


def _chain2_lost_child():
    class Child:
        pid, returncode = 4242, 1

        async def wait(self):
            return 1

    return Child()


def _chain2_spelling(runtime, form):
    return {"ap": "[ap:PAGE]", "uuid": runtime.page_uuid, "8hex": runtime.page_uuid[:8]}[form]


def _chain2_full_alias_runtime(tmp_path, stored_form, target="cc-worker"):
    runtime = Chain2PageRuntime(tmp_path / "journal")
    runtime.check_records = B.BookkeepingRuntime.check_records.__get__(runtime)
    _chain2_replace_state(runtime, "[ap:STATE]", "conductor_state", "in_flight", [{
        "socket": _chain2_spelling(runtime, stored_form), "session_id": target, "status": "partial",
        "role": "IMPLEMENTER", "agent": "sol61-xhigh",
    }])
    run = run_block(returned=[{"socket": runtime.page_uuid, "version": "rev 1", "disposition": "partial"}],
                    next={"mode": "self", "form": "full"},
                    start={"command": "seat.resume", "argv": [target, "--socket", "$socket", "--no-wait"]})
    ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
    install(runtime, run, header=fenced({"dispatch": ticket}) + B.REMINDER + "\n")
    return _chain2_native_boundary(runtime)


@pytest.mark.parametrize("stored,page", [("uuid", "ap"), ("8hex", "ap"), ("ap", "uuid"), ("ap", "8hex")])
def test_chain2_full_resume_alias_keeps_one_row(tmp_path, monkeypatch, stored, page):
    """WO-2 (6): resuming an existing full assignment under any valid spelling of its socket
    leaves exactly one in_flight row for the node, updated in place in its stored spelling."""
    _chain2_native_reads(monkeypatch)
    calls = []
    _chain2_owner(monkeypatch, calls, code=0, text="")
    runtime = _chain2_full_alias_runtime(tmp_path, stored)
    page_handle = _chain2_spelling(runtime, page)
    result = asyncio.run(B.execute_step(page_handle, runtime=runtime))
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    tree = B._Tree(asyncio.run(runtime.inventory("[ap:PROG]")))
    node_id = tree.resolve(page_handle)["id"]
    rows = [r for r in state["in_flight"] if tree.resolve(r["socket"])["id"] == node_id]
    assert result["outcome"] == "completed"
    assert len(rows) == 1, "A resumed assignment keeps its one existing logical row under any spelling."
    assert rows[0]["socket"] == _chain2_spelling(runtime, stored), "The found row keeps its stored spelling."
    assert rows[0]["session_id"] == "cc-worker" and rows[0]["status"] in ("starting", "running")


def _chain2_quick_alias_runtime(tmp_path, stored_form, target="cc-author"):
    runtime = Chain2PageRuntime(tmp_path / "journal", quick=True)
    runtime.check_records = B.BookkeepingRuntime.check_records.__get__(runtime)
    _chain2_replace_state(runtime, "[ap:PROG]", "quick_state", "support", [{
        "role": "PROMPT_AUTHOR", "socket": _chain2_spelling(runtime, stored_form),
        "session": target, "state": "partial",
    }])
    run = run_block(returned=[{"socket": runtime.page_uuid, "version": "rev 1", "disposition": "partial"}],
                    next={"mode": "self", "form": "quick"},
                    start={"command": "seat.resume", "argv": [target, "--socket", "$socket", "--no-wait"]})
    install(runtime, run)
    return _chain2_native_boundary(runtime)


@pytest.mark.parametrize("stored,page", [("uuid", "ap"), ("8hex", "ap"), ("ap", "uuid"), ("ap", "8hex")])
def test_chain2_quick_support_resume_alias_keeps_the_primary(tmp_path, monkeypatch, stored, page):
    """WO-2 (7): resuming an existing quick support assignment under any valid spelling updates
    that support row only; the primary's active_socket, worker_sessions and state stay
    byte-for-byte unchanged."""
    _chain2_native_reads(monkeypatch)
    calls = []
    _chain2_owner(monkeypatch, calls, code=0, text="")
    runtime = _chain2_quick_alias_runtime(tmp_path, stored)
    primary_before = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
    page_handle = _chain2_spelling(runtime, page)
    result = asyncio.run(B.execute_step(page_handle, runtime=runtime))
    state = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
    assert result["outcome"] == "completed"
    assert state["active_socket"] == primary_before["active_socket"], (
        "Resuming a support assignment must not replace a different running primary.")
    assert state["worker_sessions"] == primary_before["worker_sessions"]
    assert state["state"] == primary_before["state"]
    assert len(state["support"]) == 1
    support = state["support"][0]
    assert support["socket"] == _chain2_spelling(runtime, stored), "The support row keeps its stored spelling."
    assert support["session"] == "cc-author" and support["state"] == "running"


@pytest.mark.parametrize("form", ["full", "quick"])
def test_chain2_same_spelling_resume_controls(tmp_path, monkeypatch, form):
    """WO-2 control (8): the same spelling matched as before the change: the full program keeps
    its one row and the quick program updates only the support row."""
    _chain2_native_reads(monkeypatch)
    calls = []
    _chain2_owner(monkeypatch, calls, code=0, text="")
    if form == "full":
        runtime = _chain2_full_alias_runtime(tmp_path, "ap")
        result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
        state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
        assert result["outcome"] == "completed"
        assert len(state["in_flight"]) == 1
        assert state["in_flight"][0]["socket"] == "[ap:PAGE]" and state["in_flight"][0]["status"] == "running"
    else:
        runtime = _chain2_quick_alias_runtime(tmp_path, "ap")
        primary_before = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
        result = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
        state = B._record(runtime.notes["[ap:PROG]"][1], "quick_state")
        assert result["outcome"] == "completed"
        assert state["active_socket"] == primary_before["active_socket"]
        assert state["worker_sessions"] == primary_before["worker_sessions"]
        assert state["support"][0]["session"] == "cc-author" and state["support"][0]["state"] == "running"


def test_chain2_resolved_disposition_after_alias_resume_has_no_ambiguous_error(tmp_path, monkeypatch):
    """WO-2 (9): after the alias resume kept its one row, a later resolved disposition on that
    socket plans cleanly; the duplicated row's ambiguous preflight failure must not exist."""
    _chain2_native_reads(monkeypatch)
    calls = []
    _chain2_owner(monkeypatch, calls, code=0, text="")
    runtime = _chain2_full_alias_runtime(tmp_path, "uuid")
    first = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert first["outcome"] == "completed"
    second = run_block(id="return-18",
                       returned=[{"socket": runtime.page_uuid, "version": "rev 1", "disposition": "resolved"}],
                       next={"mode": "none"}, start=None)
    header = fenced({"conductor_return": {"schema_version": 1, "program": "[ap:PROG]",
                                          "operation": "return-18"}})
    runtime.notes["[ap:PAGE2]"] = "[ap:PAGE2] Conductor return · return-18", page(second, header=header)
    try:
        second_result = asyncio.run(B.execute_step("[ap:PAGE2]", runtime=runtime))
    except B.BookkeepingError as error:
        raise AssertionError(f"The resolved disposition failed preflight: {error}") from error
    state = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")
    assert second_result["outcome"] == "completed", "The resolved disposition must pass preflight unambiguously."
    assert state["in_flight"] == []


# --- Chain 2 r2 · WO-1R · a non-bookkeeping failure during a start is journaled under that
# --- start's own name, and a successful repeat settles every pending entry for it.

def _chain2_r2_summary(result):
    receipt = result["starts"]["main"]
    return {"outcome": result["outcome"],
            "pending": {key: value["outcome"] for key, value in result.get("pending", {}).items()},
            "start_status": receipt["status"]}


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_chain2_r2_lost_reply_with_failed_first_read_is_journaled_by_its_start_and_settled(tmp_path, monkeypatch, backend):
    """WO-1R (1, 2, 5): the owner's follow-up really lands but its reply is lost and the first
    pass's reconciliation read raises: the entry is `start main`, unknown — never the bare step
    name `start` typed failed; the repeat that proves the start running leaves no pending entry
    under any name; a third repeat changes nothing."""
    import oc_backend
    import oc_claude
    import oc_client
    state = {"sent": False, "fail_next_read": False}
    calls = []
    if backend == "opencode":

        def messages(sid):
            if state["fail_next_read"]:
                state["fail_next_read"] = False
                raise RuntimeError("OpenCode message read timed out (constructed transient failure).")
            history = [{"id": "msg_dispatch", "type": "user",
                        "metadata": {"stamp": {"kind": "launch", "socket": "[ap:PAGE]"}}},
                       {"id": "msg_reply", "type": "assistant"}]
            if state["sent"]:
                history.append({"id": "msg_follow_up", "type": "user",
                                "metadata": {"stamp": {"kind": "follow-up", "socket": "[ap:PAGE]"}}})
            return copy.deepcopy(history)

        monkeypatch.setattr(oc_client, "oc_messages", messages)
        monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])

        def create(*words, **kwargs):
            calls.append(words)
            state["sent"] = True           # the follow-up really reached the session
            state["fail_next_read"] = True  # the stalled backend loses the reply and fails the next read
            return _chain2_lost_child()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    else:

        def status(sid):
            if state["fail_next_read"]:
                state["fail_next_read"] = False
                raise ConnectionRefusedError("The Claude host socket is not accepting connections.")
            mid = "new-input-uuid" if state["sent"] else "prior-input-uuid"
            return {"last_input_uuid": mid, "record": {"last_input_uuid": mid}, "phase": "done"}

        monkeypatch.setattr(oc_claude, "status", status)

        def connect(**kwargs):
            receipt = ({"status": "accepted", "acknowledged": True, "stamp": {"socket": "[ap:PAGE]"}} if state["sent"]
                       else {"status": "completed", "acknowledged": True, "stamp": {"socket": "[ap:PAGE]"}})
            return SimpleNamespace(call=lambda *args, **kwargs: copy.deepcopy(receipt))

        monkeypatch.setattr(oc_backend, "connect", connect)

        def create(*words, **kwargs):
            calls.append(words)
            state["sent"] = True           # the input was accepted; the host restart loses the rest
            state["fail_next_read"] = True
            return _chain2_lost_child()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    target = "ses_worker" if backend == "opencode" else "cc-11111111-1111-4111-8111-111111111111"
    runtime = _chain2_resume_runtime(tmp_path, target)
    first = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    # WO-1R (1): the escaped exception belongs to its start and does not overstate.
    assert set(first["pending"]) == {"start main"}, (
        f"The failed reconciliation read is journaled under the start's own name, not {set(first['pending'])}.")
    assert first["pending"]["start main"]["outcome"] == "unknown"
    assert first["outcome"] == "unknown", "The start is unresolved, not failed: its proof may still arrive."
    assert first["starts"]["main"]["status"] != "running"
    second = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    # WO-1R (2)+(5): the establishing repeat settles every entry for this start.
    assert len(calls) == 1, "The repeat reconciles from the stored evidence; the owner is not invoked again."
    assert second["starts"]["main"]["status"] == "running"
    assert all(r["status"] == "running" for r in B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["in_flight"])
    assert not second.get("pending") and second["outcome"] == "completed", (
        "A running start proved by new evidence leaves no pending entry under any name.")
    third = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert _chain2_r2_summary(third) == _chain2_r2_summary(second) == {
        "outcome": "completed", "pending": {}, "start_status": "running"}
    assert len(calls) == 1


def test_chain2_r2_refusal_with_failed_first_read_keeps_one_start_main_entry(tmp_path, monkeypatch):
    """WO-1R (3): the owner refuses (exit 3, the land_by text) while the first pass's
    reconciliation read also raises; the repeat with the read working keeps exactly one entry
    for the start, `start main`, unknown, carrying the owner's refusal text."""
    import oc_client
    import oc_step
    state = {"fail_next_read": False}

    def messages(sid):
        if state["fail_next_read"]:
            state["fail_next_read"] = False
            raise RuntimeError("OpenCode message read timed out (constructed transient failure).")
        return copy.deepcopy([{"id": "msg_dispatch", "type": "user",
                               "metadata": {"stamp": {"kind": "launch", "socket": "[ap:PAGE]"}}},
                              {"id": "msg_reply", "type": "assistant"}])

    monkeypatch.setattr(oc_client, "oc_messages", messages)
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])
    calls = []

    class Child:
        pid, returncode = 4242, 3

        async def wait(self):
            return 3

    async def create(*words, **kwargs):
        calls.append(words)
        kwargs["stdout"].write(CHAIN2_LAND_BY_REFUSAL.encode())
        state["fail_next_read"] = True
        return Child()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    runtime = _chain2_resume_runtime(tmp_path, "ses_worker")
    first = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert set(first["pending"]) == {"start main"} and first["pending"]["start main"]["outcome"] == "unknown"
    second = asyncio.run(B.execute_step("[ap:PAGE]", runtime=runtime))
    assert len(calls) == 1, "The refused start is never sent again."
    assert second["outcome"] != "completed"
    assert second["starts"]["main"]["status"] == "unknown"
    assert all(r["status"] != "running" for r in B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["in_flight"])
    assert set(second["pending"]) == {"start main"}
    assert second["pending"]["start main"]["outcome"] == "unknown"
    assert "⛔ at or past land_by" in second["pending"]["start main"]["message"]
    printed = oc_step.render(second)
    assert "Unfinished effect start main:" in printed and "⛔ at or past land_by" in printed


# --- U1 Chain 2 round 3 ([ap:SMQ7O3] WO-1R′, [ap:N8WEG9] L1): a completed step settles its own
# --- entry, `id readback` settles with the start ids, and the start's Workflowy effects stay
# --- filed under the `start` step row. Every failure is injected at the Workflowy boundary —
# --- the runtime's own state-note read raises on chosen calls, the way a daemon outage would —
# --- armed through the production checkpoint hook; no production function is replaced.

CHAIN2_R3_PLAN_STEPS = {"check", "receipt", "socket", "state before start", "record and human",
                        "start", "card and parse", "wait"}


class Chain2R3Runtime(StepRuntime):
    """StepRuntime whose state-note read raises on chosen calls. The chooser arms at a
    production checkpoint — the hook the effect machinery already reports through — so the
    raise lands on exactly the read the test aims at. An optional one-shot state edit
    supports the human-conflict shape."""

    def __init__(self, directory):
        super().__init__(directory)
        self.arm_on_checkpoint = None   # (boundary, effect) that arms the failing reads
        self.fail_reads_after_arm = 0   # how many reads fail once armed
        self.fail_handles = {"[ap:STATE]"}  # which note reads fail once armed
        self.state_read_failures = 0    # failing reads still owed
        self.arms = []
        self.edit_once = None           # (field, value) applied once at the socket intent

    def checkpoint(self, boundary, effect, journal):
        if self.arm_on_checkpoint == (boundary, effect):
            self.arms.append(effect)
            self.state_read_failures = self.fail_reads_after_arm
        if self.edit_once and (boundary, effect) == ("before intent", "socket main"):
            field, value = self.edit_once
            self.edit_once = None
            _chain2_replace_state(self, "[ap:STATE]", "conductor_state", field, value)
        return super().checkpoint(boundary, effect, journal)

    async def read_note(self, handle):
        if handle in self.fail_handles and self.state_read_failures > 0:
            self.state_read_failures -= 1
            raise ConnectionError("Workflowy daemon unreachable (constructed outage).")
        return await super().read_note(handle)


def _chain2_r3_published_steps(runtime, result):
    receipt = result["produce"]["receipt"]
    run = B._record(runtime.notes[receipt][1], "conductor_run")
    return [(s["name"], s["status"], [e["name"] for e in s["effects"]]) for s in run["steps"]]


def test_chain2_r3_completed_start_receipt_lists_only_plan_steps(tmp_path):
    """L1 (N1): a completed step receipt lists only the step plan's own names — no
    `start <key>` row — with the start's Workflowy effects under the `start` row."""
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed" and "current_step" not in result
    steps = _chain2_r3_published_steps(runtime, result)
    extra = [(n, s) for n, s, _ in steps if n not in CHAIN2_R3_PLAN_STEPS]
    assert not extra, f"Completed operation's published receipt lists a step outside the plan: {extra}"
    start_effects = [e for n, _, effects in steps if n == "start" for e in effects]
    assert any(e.startswith("start id main known") for e in start_effects), (
        f"The start's Workflowy effects are not filed under the start step row: {start_effects}")
    row = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["in_flight"][0]
    assert row["status"] == "running" and row["session_id"] == "cc-created-1"


def test_chain2_r3_completed_fanout_receipt_lists_only_plan_steps(tmp_path):
    """L1 (N1) in a two-job fan-out: no `start one` / `start two` rows; both jobs' start
    effects sit under the `start` row."""
    runtime = StepRuntime(tmp_path)
    run = run_block(next=[full_job(key="one"), full_job(key="two")],
                    start=[start_for("one"), start_for("two")])
    install(runtime, run, briefing="### Job · one\nDo the first job.\n### Job · two\nDo the second job.")
    result = execute(runtime)
    assert result["outcome"] == "completed"
    steps = _chain2_r3_published_steps(runtime, result)
    extra = [(n, s) for n, s, _ in steps if n not in CHAIN2_R3_PLAN_STEPS]
    assert not extra, f"Completed fan-out's published receipt lists steps outside the plan: {extra}"
    start_effects = [e for n, _, effects in steps if n == "start" for e in effects]
    assert any(e.startswith("start id one known") for e in start_effects) and \
        any(e.startswith("start id two known") for e in start_effects), (
        f"The fan-out's start effects are not filed under the start step row: {start_effects}")


@pytest.mark.parametrize("shape,arm", [
    ("inside_start_job", ("after native acknowledgement", "main")),
    ("post_settle", ("after completion", "state title start id main known")),
])
def test_chain2_r3_recording_outage_settles_with_the_start_ids(tmp_path, shape, arm):
    """WO-1R′ 2: the state read fails on the start's recording and again on the handler's
    `id readback` follow-up; the repeat that records the ids leaves no pending entry under
    any name, the receipt agrees, and a third repeat changes nothing."""
    runtime = Chain2R3Runtime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.arm_on_checkpoint, runtime.fail_reads_after_arm = arm, 2
    first = execute(runtime)
    assert runtime.arms == [arm[1]], f"the boundary chooser armed at {runtime.arms}, not where the test aims"
    assert first["starts"]["main"]["status"] == "running" and first["outcome"] != "completed"
    assert set(first["pending"]) == {"start main", "id readback"}
    second = execute(runtime)
    assert len(runtime.started) == 1, "the owner is not invoked again"
    assert second["starts"]["main"]["status"] == "running"
    assert all(r["status"] == "running"
               for r in B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["in_flight"])
    assert not second.get("pending") and second["outcome"] == "completed", (
        "A start established and recorded by the repeat leaves a pending entry for it under another name.")
    third = execute(runtime)
    assert _chain2_r2_summary(third) == _chain2_r2_summary(second) == {
        "outcome": "completed", "pending": {}, "start_status": "running"}
    assert len(runtime.started) == 1


@pytest.mark.parametrize("step_name,arm,handles", [
    ("socket", ("after acknowledgement", "socket main"), ("[ap:NEW2]",)),
    ("record and human", ("after completion", "step log freeze"), ("[ap:STATE]",)),
])
def test_chain2_r3_earlier_step_outage_settles_on_repeat(tmp_path, step_name, arm, handles):
    """WO-1R′ 1, 3, 5: a read fails once inside an earlier step (for `socket`, the capture's
    own created-page readback; for `record and human`, the state note); the repeat completes
    it, settles its entry, starts exactly once, and the outcome is completed."""
    runtime = Chain2R3Runtime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.arm_on_checkpoint, runtime.fail_reads_after_arm = arm, 1
    runtime.fail_handles = set(handles)
    first = execute(runtime)
    assert runtime.arms == [arm[1]], f"the boundary chooser armed at {runtime.arms}, not where the test aims"
    assert set(first["pending"]) == {step_name} and first["pending"][step_name]["outcome"] == "failed"
    assert first["outcome"] == "failed" and not runtime.started
    second = execute(runtime)
    assert len(runtime.started) == 1 and second["starts"]["main"]["status"] == "running"
    assert not second.get("pending") and second["outcome"] == "completed", (
        f"A repeat that completes the {step_name} step keeps its pending entry forever.")


def test_chain2_r3_state_conflict_resolved_then_repeat_completes(tmp_path):
    """WO-1R′ 1: a human edits an owned state field after planning; the phase conflict is
    journaled under the step's own name as unknown; once the edit is reverted, the repeat
    completes the step, settles its entry, and the outcome is completed."""
    runtime = Chain2R3Runtime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    original = B._record(runtime.notes["[ap:STATE]"][1], "conductor_state").get("next_step")
    runtime.edit_once = ("next_step", "A human edited the next step after planning.")
    first = execute(runtime)
    assert set(first["pending"]) == {"state before start"}
    assert first["pending"]["state before start"]["outcome"] == "unknown"
    assert first["outcome"] == "unknown" and not runtime.started
    _chain2_replace_state(runtime, "[ap:STATE]", "conductor_state", "next_step", original)  # the human reverts
    second = execute(runtime)
    assert len(runtime.started) == 1 and second["starts"]["main"]["status"] == "running"
    assert not second.get("pending") and second["outcome"] == "completed", (
        "A repeat that completes the conflicted state before start step keeps its pending entry.")


def test_chain2_r3_repeat_that_stops_again_keeps_the_step_entry(tmp_path):
    """WO-1R′ 4, control: a repeat that stops inside the same step again keeps that step's
    entry, journaled as today, and starts nothing."""
    runtime = Chain2R3Runtime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.arm_on_checkpoint = ("after completion", "step log freeze")
    runtime.fail_reads_after_arm = 2
    first = execute(runtime)
    second = execute(runtime)
    assert set(first["pending"]) == {"record and human"} == set(second["pending"])
    assert second["pending"]["record and human"]["outcome"] == "failed"
    assert first["outcome"] == second["outcome"] == "failed" and not runtime.started


# --- X1 step outcome (U1 maintenance, Desk-134 DR-20261204-127): one rule — a step is
# --- `completed` only when every step of the plan completed and the pass journaled no
# --- failure; such a pass settles every pending entry an earlier pass left, under any
# --- name. F holds the receipt capture's lost or failed reply; S sweeps every Workflowy
# --- read, write and inventory scry of a step once; the control holds the P3 boundary
# --- (a native start reconciled with conclusive evidence journals no failure, and its
# --- pass reports completed).


class X1SweepRuntime(StepRuntime):
    """StepRuntime that counts every Workflowy note read, write call and inventory scry
    as one position and fails exactly one chosen position once: unreachable (nothing
    applied) or, for writes, applied with its reply lost. Its start double checks only
    the starting job's own row, because on a resumed fan-out an earlier job's row is
    legitimately already running (the maintained StepRuntime asserts every row)."""

    def __init__(self, directory):
        super().__init__(directory)
        self.position = 0
        self.fail_at = None
        self.mode = "unreachable"
        self.log = []

    def _tick(self, kind, what):
        self.position += 1
        self.log.append((self.position, kind, what))
        return self.position == self.fail_at

    async def read_note(self, handle):
        if self._tick("read", handle):
            raise ConnectionError("Workflowy daemon unreachable (x1_outcome sweep).")
        return await super().read_note(handle)

    async def call(self, family, verb, params, *, invocation_id=None):
        if verb == "resolve":
            return await super().call(family, verb, params, invocation_id=invocation_id)
        what = f"{family}.{verb} " + str(params.get("node_handle") or params.get("parent_handle")
                                         or params.get("handles") or params.get("handle"))
        if self._tick("write", what):
            if self.mode == "lost":
                await super().call(family, verb, params, invocation_id=invocation_id)
                raise ConnectionError("The applied reply was lost (x1_outcome sweep).")
            raise ConnectionError("Workflowy daemon unreachable (x1_outcome sweep).")
        return await super().call(family, verb, params, invocation_id=invocation_id)

    async def start(self, compiled, *, journal, job):
        self.events.append("start " + job["key"])
        state = B._record(self.notes[journal.plan["state"]["handle"]][1], journal.plan["state"]["key"])
        socket = journal.data["produce"]["sockets"][job["key"]]
        assert any(r["socket"] == socket and r["status"] == "starting" for r in state["in_flight"])
        self.started.append(copy.deepcopy(compiled))
        target = f"cc-created-{len(self.started)}"
        result = {"status": "running", "target": target, "kind": compiled["owner"],
                  "raw_exit": 0, "output": "The existing owner accepted its first send."}
        self.native[job["key"]] = result
        return result

    async def inventory(self, program):
        if self._tick("scry", program):
            raise ConnectionError("Workflowy daemon unreachable (x1_outcome sweep scry).")
        return await super().inventory(program)


@pytest.mark.parametrize("mode", ["unreachable", "lost"])
def test_x1_outcome_receipt_capture_outage_first_pass_is_not_completed(tmp_path, mode):
    """X1: a lost or failed reply on the step's first write (its receipt capture) must
    not end the first pass `completed` with only {check, receipt} done and no start; the
    repeat, with Workflowy working, completes every step and reports `completed` with
    one start."""
    runtime = X1SweepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    clean = X1SweepRuntime(tmp_path / "clean")
    install(clean, run_block(next=full_job(), start=start_for()))
    execute(clean)
    position = next(p for p, kind, what in clean.log if what.startswith("anchor.point.capture"))
    runtime.fail_at, runtime.mode = position, mode
    first = execute(runtime)
    runtime.fail_at = None
    assert first["outcome"] != "completed", (
        "A step whose first pass ran only its receipt capture is reported completed.")
    assert not runtime.started, "The first pass started a worker although its capture is the only effect."
    assert set(first.get("steps", {})) == {"check", "receipt"}
    second = execute(runtime)
    assert second["outcome"] == "completed" and not second.get("pending"), (
        "A repeat with Workflowy working completes every step.")
    assert len(runtime.started) == 1 and second["starts"]["main"]["status"] == "running"


def _x1_sweep_install(runtime, fanout):
    if fanout:
        run = run_block(next=[full_job(key="one"), full_job(key="two")],
                        start=[start_for("one"), start_for("two")])
        install(runtime, run, briefing="### Job · one\nDo the first job.\n### Job · two\nDo the second job.")
    else:
        install(runtime, run_block(next=full_job(), start=start_for()))


@pytest.fixture
def _no_fsync(monkeypatch):
    """X1 fault sweep only: `os.fsync` is a no-op for one test's duration. The sweep injects its
    faults at Workflowy calls and judges counts and residuals, never durability, so it loses no
    coverage; production `_atomic_json` and every explicit durability test keep the real fsync."""
    monkeypatch.setattr(os, "fsync", lambda fd: None)


@pytest.mark.usefixtures("_no_fsync")
@pytest.mark.parametrize("fanout", [False, True])
@pytest.mark.parametrize("mode", ["unreachable", "lost"])
def test_x1_outcome_single_fault_sweep_every_position_completes(tmp_path_factory, mode, fanout):
    """U1-C2-R3-H1: each Workflowy read, write and inventory scry of a step fails once
    (writes also as an applied write with its reply lost), then the same operation is
    repeated once. Every judged position must end `completed` with an empty pending list
    and exactly one start per job — a stale `execution` or `start id <key> known` entry
    may not outlive the completing repeat. A position whose first pass itself reported
    `completed` with nothing done is X1's own signature, named apart: the F cases above
    cover it in both modes."""
    clean = X1SweepRuntime(tmp_path_factory.mktemp("clean"))
    _x1_sweep_install(clean, fanout)
    assert execute(clean)["outcome"] == "completed"
    jobs = 2 if fanout else 1
    judged = [(p, k, w) for p, k, w in clean.log if mode == "unreachable" or k == "write"]
    stale, false_completed, raised = [], [], 0
    for position, kind, what in judged:
        runtime = X1SweepRuntime(tmp_path_factory.mktemp("p"))
        _x1_sweep_install(runtime, fanout)
        runtime.fail_at, runtime.mode = position, mode
        seen = {}
        try:
            first = execute(runtime)
            seen["outcome"], seen["starts"] = first["outcome"], len(runtime.started)
        except Exception:  # noqa: BLE001 - a first pass may end by raising; the repeat is what is judged
            raised += 1
        runtime.fail_at = None
        second = execute(runtime)
        problems = []
        if second.get("pending"):
            problems.append(f"pending {sorted(second['pending'])}")
        if second["outcome"] != "completed":
            problems.append(f"outcome {second['outcome']}")
        if len(runtime.started) != jobs:
            problems.append(f"{len(runtime.started)} starts, expected {jobs}")
        statuses = {key: value.get("status") for key, value in second.get("starts", {}).items()}
        if any(status != "running" for status in statuses.values()):
            problems.append(f"start statuses {statuses}")
        if not problems:
            continue
        row = {"position": position, "kind": kind, "what": what, "problems": problems,
               "first_outcome": seen.get("outcome"), "first_starts": seen.get("starts")}
        if seen.get("outcome") == "completed" and seen.get("starts") == 0:
            false_completed.append(row)
        else:
            stale.append(row)
    print(f"X1 S mode={mode} fanout={fanout} judged={len(judged)} first-pass-raised={raised} "
          f"stale={len(stale)} false-completed={len(false_completed)}")
    for row in stale + false_completed:
        print("X1 S residual " + json.dumps(row, sort_keys=True))
    assert not stale, (
        f"Single-fault sweep ({mode}, fanout={fanout}) leaves {len(stale)} stale positions that a "
        f"completing repeat does not settle: {stale}")
    assert not false_completed, (
        f"Single-fault sweep ({mode}, fanout={fanout}) leaves X1 positions whose first pass reported "
        f"completed with nothing done: {false_completed}")


def test_x1_outcome_control_reconciled_native_start_completes_its_pass(tmp_path):
    """P3 boundary control: a pass whose native start is reconciled with conclusive
    evidence — which journals no failure — reports `completed` on that same pass. The
    first pass is stopped by the recording outage; the repeat reconciles the already
    running start without invoking the owner again and completes every step."""
    runtime = Chain2R3Runtime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    runtime.arm_on_checkpoint, runtime.fail_reads_after_arm = ("after native acknowledgement", "main"), 2
    first = execute(runtime)
    assert first["outcome"] != "completed" and first["starts"]["main"]["status"] == "running"
    second = execute(runtime)
    assert len(runtime.started) == 1, "The reconciling pass must not invoke the owner again."
    assert second["outcome"] == "completed" and not second.get("pending"), (
        "A pass whose native start was reconciled with conclusive evidence must report completed.")
