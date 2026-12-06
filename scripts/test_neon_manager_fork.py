"""Independent native fork consumers; invocation-bound Manager self-fork launch remains a Host integration seam."""
from __future__ import annotations

from types import SimpleNamespace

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
