"""U2U3-L2 / U2B2-L2: empty and clock-only custody, and mixed re-arm receipts."""
from __future__ import annotations

import asyncio

import pytest

import conductor_bookkeeping as B
from engine.switchboard import watches
from test_conductor_bookkeeping_forms import run_block
from test_oc_step import execute, install
from test_oc_step_return_ownership import (SwitchboardRuntime, adopt, home_header, stage_two,  # noqa: F401
                                           switchboard)
from test_switchboard_return_lanes import COND, T0, arm_request, lanes_board  # noqa: F401


def clock_rule():
    return {"schema_version": 1, "waits": [], "rules": [
        {"id": "start at the authored time", "after": {"at": "2030-01-01T00:00:00Z"},
         "when": {"source": "clock", "equals": "due"},
         "action": {"kind": "start", "socket": "[ap:NIGHTJOB]", "start": {
             "command": "seat.quick", "argv": ["--agent", "quick-opus55-max", "--socket", "$socket",
                                               "--program", "$program", "--no-wait"]}}}]}


@pytest.mark.parametrize("scheduled", [False, True])
def test_no_start_page_acknowledges_exact_empty_or_clock_only_custody(tmp_path, switchboard, scheduled):
    runtime = SwitchboardRuntime(tmp_path)
    run = run_block(next={"mode": "none"}, start=None, then=clock_rule() if scheduled else None)
    install(runtime, run, header=home_header(run))
    adopt(runtime)
    stage_two(switchboard)
    result = execute(runtime)
    assert result["outcome"] == "completed"
    assert result["wait_owner"] == "Switchboard" and "arming_failure" not in result
    assert not runtime.started and not runtime.waited
    assert len(result["waits"]["watches"]) == int(scheduled)
    holders = [w for w in watches.live(switchboard.store) if w.get("rule") == "return_route"]
    assert len(holders) == int(scheduled)
    if scheduled:
        assert holders[0]["return_target"]["kind"] == "clock"
        assert holders[0]["scheduled"]


def test_mixed_adopted_and_opened_arm_receipts_keep_their_own_commitment_maps(lanes_board, monkeypatch):
    sb = lanes_board[0]
    targets = [{"job": job, "label": f"job:{job}", "kind": "seat", "session": f"ses_{job}"}
               for job in ("one", "two")]
    rules = [{"id": job, "after": f"job:{job}", "when": {"source": "native_last_line", "equals": "done"},
              "action": {"kind": "start", "socket": f"[ap:NEXT{n}]", "start": {
                  "command": "seat.quick", "argv": ["--agent", "quick-opus55-max", "--socket", "$socket",
                                                    "--program", "$program", "--no-wait"]}}}
             for n, job in enumerate(("one", "two"), 1)]
    request = arm_request(targets=targets, then={"schema_version": 1, "waits": [], "rules": rules})
    original = sb.returns.arm(request, by=COND, now=T0)
    read = sb.returns._arm_record
    monkeypatch.setattr(sb.returns, "_arm_record",
                        lambda program, target, key: None if key.endswith(":job:two") else read(program, target, key))
    repeated = sb.returns.arm(request, by=COND, now=T0 + 1)
    first, second = repeated["receipts"]
    assert first["adopted"] == "op-1:job:one" and second["armed"] == "op-1:job:two"
    assert first["commitments"] == original["receipts"][0]["commitments"]
    assert second["commitments"] == original["receipts"][1]["commitments"]


def test_clock_custody_requires_its_named_receipt_not_just_a_watch(monkeypatch):
    import json
    import oc_switchboard

    request = arm_request(targets=[], then=clock_rule())
    monkeypatch.setattr(oc_switchboard, "run_verb", lambda argv: (
        0, json.dumps({"operation": request["operation"], "watches": [1], "receipts": []})))
    result = asyncio.run(B.BookkeepingRuntime(None).arm_returns(request))
    assert not result["armed"]
