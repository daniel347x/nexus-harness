"""Native fork consumers and the one invocation-bound public Manager self-fork entry."""
from __future__ import annotations

from types import SimpleNamespace
import copy

import pytest

import oc_agy
import oc_seat
from test_neon_manager_cli import EID, EID2, ManagerHost, manager_record
from test_oc_doorbells import Host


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
    assert oc_seat.fork_wait(EID2, doorbell="auto", max_s=1, caller=None) == 0
    assert waited[0][0] == EID2 and waited[0][1]["max_s"] == 1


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
    assert labels["kind"] == "fork" and labels["fork_source"] == "manager" and labels["result_required"] == "false"
    assert labels["manager_session"] == "260" and labels["result"] == "[ap:FORK99]"
    assert "mcp_context_context_status" in rig.sends[0][2] and rig.sends[0][4] == {"only_if_idle": True}
    with pytest.raises(SystemExit, match="already made or attempted"):
        oc_seat.start_manager_fork(title=rig.title, row="IMPL.repair", environ=rig.env)
    assert len(rig.forks) == 1 and rig.dropped == []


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
