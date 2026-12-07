"""U2U3-L8: an adopted manual fork keeps its return context and engine custody."""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

import oc_seat
import oc_switchboard
from engine.switchboard import Switchboard, return_actions
from test_switchboard_conductor_forks import (BASE, P, env, episode_of, fork_rows, qualify,  # noqa: F401
                                              fork_page, run_child, switchboard_verb)


def test_manual_transfer_keeps_output_previous_job_policy_and_episode(env, monkeypatch):
    env.policy["fork_batch"] = 1
    monkeypatch.setattr(env.F, "BASE_CONTEXT", lambda session: 0.50)
    _, rid = qualify(env, "ses_manual_context")
    delivery = episode_of(env, rid)["observation"]["value"]
    got = env.F.ForkLane(env.sb).manual_entry(
        P, BASE, delivery["input_id"], tenure={"session": BASE, "number": 3},
        proof={"call": "manual-call", "variant": "max"}, policy_reader=lambda p: {
            "return_loop": "adopted", **env.policy})
    row, = fork_rows(env)
    context = row["evidence"]["context"]
    assert context["target"]["session"] == "ses_manual_context"
    assert context["target"]["socket"]
    assert context["page"] == "[ap:JOBPAGE]"
    assert context["policy"]["fork_batch"] == row["evidence"]["fork_batch"] == 1
    assert row["evidence"]["contexts"] == [context]
    run_child(env, got["action"])
    row = return_actions._row(env.store, got["action"], by_id=True)
    assert "The leg of ses_manual_context landed." in row["evidence"]["packet"]
    assert "Build the parser, then stop." in row["evidence"]["packet"]
    assert episode_of(env, rid)["owner"] == {"action": got["action"]}


def test_manual_door_uses_the_switchboard_verb_not_an_open_store(tmp_path, monkeypatch):
    from engine import store

    calls = []
    monkeypatch.setattr(store, "default_path", lambda: tmp_path)
    monkeypatch.setattr(Switchboard, "open", lambda: pytest.fail("the seat script opened the engine store"))

    def verb(argv):
        request = json.loads(open(argv[argv.index("--file") + 1], encoding="utf-8").read())
        calls.append((argv[0], request))
        return 0, json.dumps({"action": 71, "returns": ["ret-one"], "queued_behind": None})

    monkeypatch.setattr(oc_switchboard, "run_verb", verb)
    got = oc_seat._manual_transfer(P, BASE, {"last_input_uuid": "the-wake"}, call="the-call",
                                   choice={"effort": "max", "model_ref": "anthropic/claude-opus-5-5#max"}, n=3)
    assert got["action"] == 71 and "board" not in got
    assert calls[0][0] == "return-fork-manual"
    assert calls[0][1]["operation"] == "transfer"
    assert calls[0][1]["input_id"] == "the-wake"


def test_manual_engine_verb_runs_the_same_packet_page_and_configured_batch(env, monkeypatch, tmp_path):
    from engine import store
    from test_conductor_bookkeeping_forms import run_block

    env.policy["fork_batch"] = 1
    monkeypatch.setattr(env.F, "BASE_CONTEXT", lambda session: 0.50)
    _, rid = qualify(env, "ses_manual_batch")
    delivery = episode_of(env, rid)["observation"]["value"]
    monkeypatch.setattr(store, "default_path", lambda: tmp_path)
    monkeypatch.setattr(Switchboard, "open", lambda: env.sb)
    monkeypatch.setattr(oc_switchboard, "VERB", switchboard_verb)
    adopted = oc_seat._manual_transfer(
        P, BASE, {"last_input_uuid": delivery["input_id"]}, call="manual-batch-call",
        choice={"effort": "max", "model_ref": "anthropic/claude-opus-5-5#max"}, n=3)
    run_child(env, adopted["action"])
    status = oc_seat._manual_fork_call("status", action=adopted["action"])
    assert status["phase"] == "launch" and "Build the parser, then stop." in status["record"]["packet"]
    oc_seat._manual_fork_call("launched", action=adopted["action"], attempt=1,
                             native_id="cc-manual-batch", state="launched")
    run_child(env, adopted["action"])
    run = run_block(producer={"kind": "fork", "session": "cc-manual-batch", "conductor_number": 3,
                              "base_session": BASE})
    env.notes["[ap:MANUALPAGE]"] = fork_page(adopted["action"], returns=[rid], run=run)
    env.native.lands("cc-manual-batch", "[ap:MANUALPAGE]")
    sent = len(env.adapter.sent)
    run_child(env, adopted["action"])
    assert len(env.adapter.sent) == sent + 1 and "fork_batch 1" in env.adapter.sent[-1][1]
    assert env.ops == ["[ap:MANUALPAGE]"] and episode_of(env, rid)["state"] == "handled"
    assert return_actions._row(env.store, adopted["action"], by_id=True)["state"] == "done"


def test_manual_transfer_retains_each_delivered_context_in_order(env, monkeypatch):
    from engine.switchboard import return_lanes, watches

    monkeypatch.setattr(env.F, "BASE_CONTEXT", lambda session: 0.50)
    _, first = qualify(env, "ses_manual_first")
    _, second = qualify(env, "ses_manual_second")
    common_input = episode_of(env, first)["observation"]["value"]["input_id"]
    for row in env.store.read("SELECT * FROM sb_watches WHERE rule='return_route'"):
        for ep in return_lanes._episode_records(watches.view(row)).values():
            if ep["return_id"] == second:
                observation = ep["observation"]
                return_lanes._save_episode(env.store, row["id"], {
                    "route_action": ep["route_action"],
                    "observation": {**observation, "value": {**observation["value"], "input_id": common_input}}})
    got = env.F.ForkLane(env.sb).manual_entry(
        P, BASE, common_input, tenure={"session": BASE, "number": 3},
        proof={"call": "manual-batch", "door": return_actions._witness(os.getpid())},
        policy_reader=lambda p: {"return_loop": "adopted", **env.policy})
    row = return_actions._row(env.store, got["action"], by_id=True)
    assert [c["return_id"] for c in row["evidence"]["contexts"]] == [first, second]
    assert [c["target"]["session"] for c in row["evidence"]["contexts"]] == [
        "ses_manual_first", "ses_manual_second"]


@pytest.mark.parametrize("action", [71, None])
def test_self_command_does_not_wait_after_acknowledged_engine_transfer(monkeypatch, action):
    fork = SimpleNamespace(eid="cc-manual-fork", action=action)
    monkeypatch.setattr(oc_seat, "start_conductor_fork", lambda **kw: fork)
    waits = []
    monkeypatch.setattr(oc_seat, "conductor_fork_wait", lambda eid, **kw: waits.append(eid) or 4)
    args = SimpleNamespace(returns=["[ap:RETURN]"], note=None, max=3000, variant=None,
                           allow_high_context=False, _receipt={})
    code = oc_seat.cmd_fork_self(args)
    assert waits == ([] if action else ["cc-manual-fork"])
    assert code == (0 if action else 4)
