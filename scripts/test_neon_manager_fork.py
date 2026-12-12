"""Native fork consumers and the one invocation-bound public Manager self-fork entry."""
from __future__ import annotations

from types import SimpleNamespace
import copy
import uuid

import pytest

import oc_agy
import oc_backend
import oc_seat
from engine.seats import forks as fork_reports
from engine.store import Store
from test_neon_manager_cli import EID, EID2, ManagerHost, manager_record
from test_oc_doorbells import Host


def commit_report(fork=EID2, *, receipt="[ap:RESULT99]", route="done"):
    """One committed seats_fork_reports row in the test's own engine store."""
    with Store.open() as store:
        return fork_reports.ForkReports(store).record(
            fork, manager_session_num=260, manager_session_id=EID, fork_kind="quick_fork",
            route_kind=route, receipt_ap=receipt,
            programs=[{"disposition": "none", "program_ap": None, "note": "The job needed no program."}])


def test_native_fork_prompt_and_launch_doctrine_reuse_the_shared_worker_contract_without_a_context_cutoff():
    params = dict(sid=EID2, manager=EID, session="260", model="gemini-4-neon", effort="xhigh",
                  cwd="/native/workspace", title="Check the route", tool_use_id="native-call",
                  forklift=False, bell="auto", receipt="[ap:NATIVE99]", runtime="antigravity")
    prompt = oc_seat.manager_fork_prompt(**params)
    assert prompt.startswith(f"You are a FORK (session {EID2}) of {EID}, the Antigravity Manager conversation")
    assert "mcp_context_context_status" in prompt and "native advisory landing guidance" in prompt
    assert "native subagent and swarm tools unused" in prompt and "tracked background" in prompt
    assert "role worker, Antigravity" in prompt and "[ap:NATIVE99]" in prompt
    assert "Never run it, or any `--fork-self`, again" in prompt
    assert "A reading plan is commentary, not a final answer" in prompt
    assert "make its tool calls in the same turn" in prompt
    assert "the Claude Manager conversation" not in prompt and "In one Bash call" not in prompt
    doctrine = oc_seat.launch_doctrine(sid=EID2, session="260", title="Check the route",
                                      forklift=False, bell="auto", runtime="antigravity")
    assert "one `run_command` call" in doctrine and "RING: AT END" in doctrine


def test_native_manager_fork_inventory_and_existing_precheck_use_stored_parent_and_occupancy():
    host = ManagerHost()
    host.records[EID2] = manager_record(
        id=EID2, execution_id=EID2, role="worker", parent=EID, occupied=True,
        labels={"kind": "fork", "forked_from": EID, "fork_source": "manager",
                "fork_call": "generation-3:native-call"})
    assert oc_seat.live_manager_forks(host, EID) == [host.records[EID2]]
    with pytest.raises(SystemExit, match="this call already made a fork"):
        oc_seat.fork_precheck(EID, "generation-3:native-call", cap=12)(host)
    host.records[EID2]["occupied"] = False
    assert oc_seat.live_manager_forks(host, EID) == []
    assert all(op == "select" and params["by"] == "parent" for op, params in host.calls)


def test_native_fork_launch_lookup_uses_typed_launched_by_and_standing_role(monkeypatch):
    host = ManagerHost(manager_record(
        role="worker", program="[ap:PROG99]", last_input_uuid="ignition",
        labels={"standing_role": "conductor", "launched_by": EID2, "quick_program": True}))
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    monkeypatch.setattr(oc_seat, "oc_sessions", lambda: [])
    found, unknown = oc_seat.launched_conductors(EID2, host=Host())
    assert unknown is None
    assert found == [{"id": EID, "backend": "antigravity", "root": "[ap:PROG99]",
                      "quick": True, "ignited": True}]
    host.records[EID]["labels"] = {"title": "A Conductor", "launched_by": EID2}
    assert oc_seat.launched_conductors(EID2, host=Host())[0] == []


@pytest.fixture
def native_bell(monkeypatch):
    import engine.switchboard
    monkeypatch.setattr(engine.switchboard, "waiting", lambda _: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(oc_seat, "wait_any", lambda *a, **k: pytest.fail("one-shot socket collection cannot read a native fork"))
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda _: ([], None))
    return "[ap:RESULT99]\nROUTE: PROCEED\nWorker: native worker\nPrograms:\n- none · The job needed no program."


def test_native_manager_fork_bell_uses_existing_socketless_turn_reply_wait(monkeypatch, native_bell):
    waited = []

    def wait(eid, **kwargs):
        waited.append((eid, kwargs))
        kwargs["result_text"].append(native_bell)
        return 0

    monkeypatch.setattr(oc_agy, "wait_turn", wait)
    commit_report()
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=1, caller=None) == 0
    assert waited[0][0] == EID2 and waited[0][1]["max_s"] == pytest.approx(1, abs=0.1)


@pytest.mark.parametrize("reply", [
    "**Reading plan (Round 1):**\nRead the map, then the code.",
    "[ap:RESULT99]\nROUTE: PROCEED\nWorker: native worker",
    "ROUTE: PROCEED\nWorker: native worker\nPrograms:\n- none · No program was needed.",
    "[ap:RESULT99]\n**Reading plan:**\nI will read the map and report later.",
    "[ap:RESULT99]\nROUTE: PROCEED\nWorker: native worker\nPrograms:\n",
])
def test_native_bell_rejects_prose_or_incomplete_report_headers(monkeypatch, native_bell, capsys, reply):
    def wait(eid, **kwargs):
        kwargs["result_text"].append(reply)
        return 0
    monkeypatch.setattr(oc_agy, "wait_turn", wait)
    host = ManagerHost(manager_record(id=EID2, execution_id=EID2,
                                     hook_coverage={"state": "observed", "counts": {"PreToolUse": 1}}))
    monkeypatch.setattr(oc_agy, "connect", lambda: host)
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=1, caller=None) == 4
    assert not host.sent and "fork done" not in capsys.readouterr().out


@pytest.mark.parametrize("body", [
    "\nThe quick program is running.\n\nROUTE: PROCEED+NOTE\nComparison.\nWorker: native worker\n",
    "\nThe independent audit is running. Its answer will arrive when the program stops.\n",
    "ROUTE: PROCEED\n",
])
def test_native_bell_accepts_narrative_reports_with_optional_metadata(monkeypatch, native_bell, body):
    report = "[ap:RESULT99]\n" + body + "\nPrograms:\n- none · The fork completed the job itself."

    def wait(eid, **kwargs):
        kwargs["result_text"].append(report)
        return 0
    monkeypatch.setattr(oc_agy, "wait_turn", wait)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: pytest.fail("a reported fork needs no continuation"))
    commit_report()
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=1, caller=None) == 0


@pytest.mark.parametrize("followup", ["report", "another plan", "still running"])
def test_zero_tool_native_fork_gets_one_receipt_keyed_continue_then_an_honest_bell(
        monkeypatch, native_bell, capsys, followup):
    host = ManagerHost(manager_record(
        id=EID2, execution_id=EID2, labels={"kind": "fork", "fork_source": "manager"},
        hook_coverage={"state": "observed", "counts": {"PreToolUse": 0}},
        delivery={"required_incomplete": False, "complete": True, "results": []},
        last_input_uuid=str(uuid.uuid4())))
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    waits = []

    def wait(eid, **kwargs):
        waits.append(kwargs)
        if len(waits) == 1:
            kwargs["result_text"].append("**Reading plan (Round 1):**")
        elif followup == "still running":
            return 2
        else:
            kwargs["result_text"].append(native_bell if followup == "report" else "Another reading plan.")
            if followup == "report":
                commit_report()
        return 0
    monkeypatch.setattr(oc_agy, "wait_turn", wait)
    expected = {"report": 0, "another plan": 4, "still running": 2}[followup]
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=60, caller=None) == expected
    assert len(host.sent) == 1 and len(waits) == 2
    assert host.sent[0]["only_if_idle"] is True
    assert ("run oc.sh seat report, with --report-json to commit its structured fields, then finish with the "
            "receipt AP-ID first") in host.sent[0]["submitted"]
    assert "exactly the output of oc.sh seat report" not in host.sent[0]["submitted"]
    assert waits[1]["message_uuid"] == host.sent[0]["message_uuid"]
    output = capsys.readouterr().out
    assert output.count("continuing once") == 1 and "✅" not in output
    assert ("fork done:" in output) == (followup == "report")
    if followup != "report":
        # Re-arming follows the existing continuation instead of treating its receipt as attention.
        waits.clear()
        assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=60, caller=None) == expected
        assert len(host.sent) == 1 and len(waits) == 2
        assert waits[1]["message_uuid"] == host.sent[0]["message_uuid"]


@pytest.mark.parametrize("outcome", ["reported", "pending", "another plan"])
def test_native_rearm_follows_admitted_continuation_after_collecting_an_older_plan(
        monkeypatch, native_bell, outcome):
    continuation = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{EID2}:manager fork plan continuation"))
    host = ManagerHost(manager_record(
        id=EID2, execution_id=EID2, labels={"kind": "fork", "fork_source": "manager"},
        hook_coverage={"state": "observed", "counts": {"PreToolUse": 0}},
        last_input_uuid=continuation))
    host.receipts[(EID2, continuation)] = {"status": "accepted", "completed": False}
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    waited = []

    def wait(eid, **kwargs):
        waited.append(kwargs["message_uuid"])
        if kwargs["message_uuid"] is None:
            kwargs["result_text"].append("**Reading plan (Round 1):**")
            return 0
        assert kwargs["message_uuid"] == continuation
        if outcome == "pending":
            return 2
        kwargs["result_text"].append(native_bell if outcome == "reported" else "Another reading plan.")
        if outcome == "reported":
            commit_report()
        return 0
    monkeypatch.setattr(oc_agy, "wait_turn", wait)
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=60, caller=None) == {
        "reported": 0, "pending": 2, "another plan": 4,
    }[outcome]
    assert waited == [None, continuation] and host.sent == []


class ForkManagerHost(ManagerHost):
    """ManagerHost plus exact execution_id select used by seat_turn._stored_evidence."""

    def call(self, method, **params):
        if params.get("operation") == "select" and params.get("by") == "execution_id":
            self.calls.append(("select", copy.deepcopy(params)))
            row = self.records.get(params["value"])
            return {"store": "fixture store", "rows": [row] if row is not None else [], "has_more": False}
        return super().call(method, **params)


def test_targeted_native_turn_wait_does_not_collect_an_older_settled_card(monkeypatch, capsys):
    host = ForkManagerHost(manager_record(
        id=EID2, execution_id=EID2, last_input_uuid=str(uuid.uuid4()),
        delivery={"required_incomplete": False, "complete": True, "results": []}))
    mid = str(uuid.uuid4())
    clock = [0]
    reply = {"completed": False, "text": None}
    monkeypatch.setattr(oc_agy, "turn_reply", lambda h, eid, target: reply.copy())
    original = host.call
    holds = []

    def call(method, **params):
        if params.get("operation") == "changes":
            holds.append(params.get("hold_ms"))
            clock[0] += 5
            reply.update(completed=True, text="The requested turn's reply.")
            host.version += 1
        return original(method, **params)
    host.call = call
    final = []
    assert oc_agy.wait_turn(EID2, host=host, max_s=10, message_uuid=mid, result_text=final,
                            clock=lambda: clock[0]) == 0
    assert final == ["The requested turn's reply."] and clock[0] == 5 and len(holds) == 1
    assert "✅" not in capsys.readouterr().out


@pytest.mark.parametrize("reported", [False, True])
def test_native_bell_uses_real_turn_wait_without_an_early_success_announcement(
        monkeypatch, native_bell, capsys, reported):
    mid = str(uuid.uuid4())
    host = ForkManagerHost(manager_record(
        id=EID2, execution_id=EID2, last_input_uuid=mid,
        labels={"fork_source": "manager"}, hook_coverage={"state": "observed", "counts": {"PreToolUse": 1}},
        delivery={"complete": True, "required_incomplete": False, "results": []}))
    host.replies[(EID2, mid)] = {"completed": True,
                                "text": native_bell if reported else "**Reading plan (Round 1):**"}
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    if reported:
        commit_report()
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=0, caller=None) == (0 if reported else 4)
    output = capsys.readouterr().out
    assert "✅" not in output and f"{EID2} done" not in output
    assert ("fork done:" in output) == reported


def test_real_native_turn_wait_continues_plan_only_fork_to_its_report(monkeypatch, native_bell, capsys):
    mid = str(uuid.uuid4())
    host = ForkManagerHost(manager_record(
        id=EID2, execution_id=EID2, last_input_uuid=mid,
        labels={"kind": "fork", "fork_source": "manager"},
        hook_coverage={"state": "observed", "counts": {"PreToolUse": 0}},
        delivery={"complete": True, "required_incomplete": False, "results": []}))
    host.replies[(EID2, mid)] = {"completed": True, "text": "**Reading plan (Round 1):**"}
    original = host.call

    def call(method, **params):
        answer = original(method, **params)
        if params.get("operation") == "send":
            host.replies[(EID2, params["message_uuid"])] = {"completed": True, "text": native_bell}
            host.records[EID2]["hook_coverage"]["counts"]["PreToolUse"] = 3
            commit_report()
            host.version += 1
        return answer
    host.call = call
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=60, caller=None) == 0
    assert len(host.sent) == 1
    output = capsys.readouterr().out
    assert output.count("continuing once") == 1 and output.count("fork done:") == 1
    assert f"✅ {EID2} done" not in output and native_bell in output


def test_claude_final_text_collection_leaves_report_success_to_the_fork_bell(monkeypatch, tmp_path):
    import oc_claude
    from test_oc_claude import FakeHost, done_receipt, live
    eid = "cc-12345678-1234-4234-8234-123456789abc"
    host = FakeHost(tmp_path, live(1, execution_id=eid, native_uuid=eid[3:],
                                   labels={"fork_source": "manager"}))
    done_receipt(host, eid, text="A reading plan.")
    monkeypatch.setattr(oc_claude, "describe", lambda _: "test worker")
    monkeypatch.setattr(oc_claude, "_quota", lambda *a: "Quota fixture.")
    monkeypatch.setattr(oc_claude, "fork_cache", lambda _: None)
    monkeypatch.setattr(oc_claude, "fork_notice_line", lambda _: None)
    monkeypatch.setattr(oc_claude, "_escalation_lines", lambda *a: [])
    monkeypatch.setattr(oc_claude, "_result_lines", lambda *a: [])
    output, final = [], []
    assert oc_claude.wait(eid, host=host, max_s=0, out=output.append, result_text=final) == 0
    assert final == ["A reading plan."]
    assert "turn ended" in output[0] and "✅" not in output[0] and "done" not in output[0]


def test_native_fork_wait_preserves_the_existing_running_rearm_and_handover_codes(monkeypatch, native_bell, capsys):
    monkeypatch.setattr(oc_agy, "wait_turn", lambda *a, **k: 2)
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=1, caller=None) == 2
    assert f"--fork {EID2}" in capsys.readouterr().out
    monkeypatch.setattr(oc_agy, "wait_turn", lambda *a, **k: 9)
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=1, caller=None) == 9


@pytest.fixture
def native_manager_start(monkeypatch, tmp_path):
    """Existing Host-shaped caller, fork transport and packet seams, with no native process or Workflowy write."""
    host = ManagerHost(manager_record(cwd="/native/workspace", model="gemini-4-neon", effort="xhigh"))
    host.health["antigravity_manager_fork_call"] = 1
    title = "Check $58"
    witness = {'execution_id': EID, 'generation': 3, 'native_session_id': 'native-manager',
               'tool_call_id': 'creating native call', 'original_args': {
                   'CommandLine': "bash /absolute/scripts/oc.sh seat quick --fork-self --row IMPL.repair --title 'Check $58'",
                   'IsDaemon': False, 'WaitMsBeforeAsync': 1}}
    original_call = host.call

    def call(method, **params):
        if params.get("operation") == "fork_call":
            assert params["tool_call_id"] == witness["tool_call_id"]
            assert params["tool_call_binding"] == "call binding"
            return copy.deepcopy(witness)
        return original_call(method, **params)
    host.call = call
    env = {'AGY_CONTEXT_EXECUTION_ID': EID, 'AGY_CONTEXT_GENERATION': '3', 'AGY_CONTEXT_BINDING': 'generation',
           'AGY_CONTEXT_TOOL_CALL_ID': witness['tool_call_id'], 'AGY_CONTEXT_TOOL_CALL_BINDING': 'call binding'}
    monkeypatch.setenv("OC_MANAGER_FORK_DIR", str(tmp_path / "claims"))
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_seat.oc_doorbell, "nearest_runtime", lambda env: "antigravity")
    monkeypatch.setattr(oc_seat.oc_fork_packet, "begin", lambda: object())
    monkeypatch.setattr(oc_seat.oc_fork_packet, "gather", lambda group: SimpleNamespace(label="fixture packet"))
    monkeypatch.setattr(oc_seat.oc_fork_packet, "save_when_ready", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "fork_first_message", lambda prompt, *a: prompt)
    monkeypatch.setattr(oc_seat, "fork_receipt", lambda **k: "[ap:FORK99]")
    dropped = []
    monkeypatch.setattr(oc_seat, "drop_fork_receipt", dropped.append)
    forks, sends = [], []

    def fork(h, source_eid, **params):
        forks.append((source_eid, params))
        return {"execution_id": "agy-" + params["host_uuid"]}
    monkeypatch.setattr(oc_agy, "fork", fork)
    monkeypatch.setattr(oc_agy, "wait_ready", lambda h, eid: {"generation": 1})

    def deliver(h, eid, generation, prompt, mid, stamp, **params):
        sends.append((eid, generation, prompt, mid, params))
        return {"status": "consumed", "consumed": True}
    monkeypatch.setattr(oc_agy, "deliver", deliver)
    return SimpleNamespace(host=host, env=env, title=title, witness=witness, forks=forks, sends=sends, dropped=dropped)


def test_public_native_manager_fork_reuses_transport_packet_result_and_one_call_claim(native_manager_start):
    rig = native_manager_start
    made = oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", environ=rig.env)
    assert made.background and len(rig.forks) == len(rig.sends) == 1
    parent, params = rig.forks[0]
    assert parent == EID and params["fork_self_binding"] == "generation"
    assert params["parent"] == EID and params["model"] == "gemini-4-neon" and params["effort"] == "xhigh"
    labels = params["labels"]
    assert labels["fork_call"] == "generation-3:creating native call"
    assert labels["kind"] == "manager_fork" and labels["fork_source"] == "manager" and labels["result_required"] == "false"
    assert labels["manager_session"] == "260" and labels["result"] == "[ap:FORK99]"
    assert "mcp_context_context_status" in rig.sends[0][2] and rig.sends[0][4] == {"only_if_idle": True}
    with pytest.raises(SystemExit, match="already made or attempted"):
        oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", environ=rig.env)
    assert len(rig.forks) == 1 and rig.dropped == []


def test_native_manager_fork_normalizes_unsupported_inherited_effort(native_manager_start, capsys):
    """The registry registers gemini-4-neon at xhigh and high only: an inherited level it does not register falls back to
    the model's registered default (`xhigh`, as in test_oc_backend's registry checks) with one explanation line."""
    rig = native_manager_start
    rig.host.records[EID]["effort"] = "low"
    oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", environ=rig.env)
    assert rig.forks[0][1]["effort"] == "xhigh"
    assert "inherited thinking level 'low'" in capsys.readouterr().out


def test_native_manager_fork_preserves_explicit_unsupported_variant_refusal(native_manager_start):
    rig = native_manager_start
    with pytest.raises(oc_backend.SeatError, match="thinking level 'low'.*not supported"):
        oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", variant="low", environ=rig.env)
    assert rig.forks == [] and rig.sends == []


def test_native_original_title_mismatch_never_launches(native_manager_start):
    rig = native_manager_start
    with pytest.raises(SystemExit, match="original shell words"):
        oc_seat.start_manager_fork(title="Check 8", row="IMPL.repair", environ=rig.env)
    assert rig.forks == [] and rig.sends == []


def test_native_lost_fork_reply_keeps_the_claim_and_result_without_replay(native_manager_start, monkeypatch):
    import oc_backend
    rig = native_manager_start
    attempts = []

    def lost(*a, **k):
        attempts.append(k["host_uuid"])
        raise oc_backend.SeatError("Unknown native fork outcome", oc_backend.EXIT_UNKNOWN, lost=True)
    monkeypatch.setattr(oc_agy, "fork", lost)
    with pytest.raises(oc_backend.SeatError, match="Unknown native fork"):
        oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", environ=rig.env)
    with pytest.raises(SystemExit, match="already made or attempted"):
        oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", environ=rig.env)
    assert len(attempts) == 1 and rig.dropped == [] and rig.sends == []
