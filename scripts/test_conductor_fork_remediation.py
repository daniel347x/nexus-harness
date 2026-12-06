"""U3 remediation ([ap:6JAY76] W10; U3 [ap:1AJIEE] §6.7's startup-inventory recorder): an OpenCode fork re-binds
its boundary instead of wedging its program's fork lane, and an adopted fresh base's startup inventory, recorded by
``oc.sh conductor_loads summary --record``, is the inventory the fork lane's packets subtract against.

The fork lane, the store, U2's dispatcher and action child, P2's arm resolver and U1's parser are the real ones
(test_switchboard_conductor_forks' fixture); the OpenCode door's boundary check is played at the LAUNCH seam over
the real resolved arm, and the real door's typed signal is checked on the P2 OpenCode fixture.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

import conductor_fork_return as door
import conductor_loads
from engine.switchboard import return_actions
from test_conductor_loads import POINTERS, _PointRead, doc, program_sources
from test_oc_manager_fork import conducting, native  # noqa: F401  (P2's OpenCode door fixture)
from test_switchboard_conductor_forks import (  # noqa: F401
    P, env, fork_rows, land, qualify, run_child)


class OpenCodeBase:
    """An OpenCode Conductor's history as the door's boundary check reads it: busy while a turn is open, else its
    newest completed message must equal the arm's boundary (oc_manager_fork.start_conductor_return)."""

    def __init__(self, env):
        self.env, self.history, self.busy, self.launched, self.turn_at_launch = env, ["msg_10"], False, [], False

    def facts(self, session):
        return {"message": self.history[-1], "model": None}

    def launch(self, action_id):
        arm = door.resolve_return_action(str(action_id))              # P2's own read of the engine's arm
        boundary = arm["base"]["message"]
        if self.turn_at_launch:                      # the base takes a turn between the arm and this launch
            self.turn_at_launch, self.busy = False, True
            self.history.append("msg_11")
        if self.busy:
            raise door.Pending(f"{arm['base']['id']} is still working or holds a pending input")
        if boundary != self.history[-1]:
            raise door.BoundaryMoved(f"history moved past the armed boundary {boundary}", boundary=boundary,
                                     newest=self.history[-1])
        sid = f"ses_fork_{len(self.launched) + 1}"
        self.launched.append({"action": str(action_id), "attempt": arm["attempt"], "candidate": arm["candidate"],
                              "boundary": boundary, "id": sid, "packet": arm["packet"]})
        self.env.native.launched.append({"id": sid, "packet": arm["packet"]})
        return {"execution_id": sid, "adopted": False}


def evidence(env, action_id):
    return return_actions._row(env.store, action_id, by_id=True)


def test_opencode_boundary_drift_rebinds_the_same_attempt(env, monkeypatch):
    base = OpenCodeBase(env)
    monkeypatch.setattr(env.F, "BASE_FACTS", base.facts)
    monkeypatch.setattr(env.F, "LAUNCH", base.launch)
    qualify(env, "ses_b1")
    first, = fork_rows(env)
    base.turn_at_launch = True                       # armed at msg_10; the base's turn (msg_11) opens before launch
    run_child(env, first["id"])
    row = evidence(env, first["id"])
    attempt, = row["evidence"]["attempts"]
    assert row["state"] == "intended" and row["evidence"]["phase"] == "launch"   # pending while the turn is open
    assert attempt["base_facts"]["message"] == "msg_10" and attempt["outcome"] is None and base.launched == []
    candidate = attempt["candidate"]

    base.busy = False                                # the turn settles with msg_11 as the newest completed message
    run_child(env, first["id"])
    row = evidence(env, first["id"])
    attempt, = row["evidence"]["attempts"]           # no attempt spent
    assert base.launched == [{"action": str(first["id"]), "attempt": 1, "candidate": candidate,
                              "boundary": "msg_11", "id": "ses_fork_1", "packet": base.launched[0]["packet"]}]
    assert attempt["candidate"] == candidate and attempt["native_id"] == "ses_fork_1"
    assert [(r["from"], r["to"]) for r in attempt["rebinds"]] == [("msg_10", "msg_11")]
    assert row["evidence"]["phase"] == "running"

    # a second queued return waits behind the head, then proceeds on the current boundary once the first settles
    qualify(env, "ses_b2", at=1_900_000_000.0 + 300)
    second = fork_rows(env)[-1]
    run_child(env, second["id"])
    assert evidence(env, second["id"])["evidence"]["phase"] == "queued" and len(base.launched) == 1
    land(env, first["id"], "[ap:BPAGE1]")
    base.history.append("msg_12")                    # the base woke and settled again meanwhile
    run_child(env, first["id"])
    assert evidence(env, first["id"])["state"] == "done"
    run_child(env, second["id"])
    assert [l["boundary"] for l in base.launched] == ["msg_11", "msg_12"]
    assert evidence(env, second["id"])["evidence"]["phase"] == "running"


def test_the_real_opencode_door_names_a_moved_boundary(conducting, monkeypatch, tmp_path):
    """The released OpenCode door raises its typed BoundaryMoved (still a Pending: nothing started, no attempt spent)
    when a settled base's history moved past the arm; the P2 OpenCode fixture plays the native boundary."""
    import oc_manager_fork as forks
    import oc_seat
    import test_oc_manager_fork as M
    from test_conductor_fork_return_door import arm
    st = conducting
    arm(tmp_path, monkeypatch, action="rf_w10", candidate="cand-w10", variant=None,
        base={"id": M.ME, "number": 7, "generation": None, "message": "msg_settled"})
    monkeypatch.setattr(forks, "oc_recent_messages", lambda sid, n=20: [{"id": "msg_newer"}])
    with pytest.raises(door.BoundaryMoved) as moved:
        oc_seat.start_return_conductor_fork("rf_w10")
    assert (moved.value.boundary, moved.value.newest) == ("msg_settled", "msg_newer")
    assert isinstance(moved.value, door.Pending) and st["forks"] == []


def test_startup_inventory_recorder_reaches_the_packet(env, monkeypatch, tmp_path, capsys):
    import oc_conductor_loads as cli
    manifest = conductor_loads.load_manifest()
    docs = program_sources(manifest, **{"[ap:STATE]": doc(env.notes["[ap:STATE]"], "[ap:STATE]", 100)})
    monkeypatch.setattr(cli, "CLIENT", lambda: _PointRead(docs))
    monkeypatch.setattr(cli, "STORE", lambda: env.store)

    async def pointers(program, client, *, base=None):
        return deepcopy(POINTERS)
    monkeypatch.setattr(conductor_loads, "program_pointers", pointers)
    monkeypatch.setattr(conductor_loads, "resident_set", lambda *a, **k: pytest.fail("never the resident set"))
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-conductor")      # run in the fresh base's own turn
    assert cli.main(["summary", P, "--record", "--json"]) == 0
    printed = __import__("json").loads(capsys.readouterr().out)
    record = printed["recorded"]
    assert record["base"] == "cc-conductor"
    row = evidence(env, record["record"])
    assert row["kind"] == "fork_return" and row["state"] == "done" and row["target"] == "cc-conductor"
    assert row["evidence"]["base_inventory"]["entries"] == printed["inventory"]["entries"]
    assert cli.main(["summary", P, "--record", "--json"]) == 0           # an identical repeat is the same record
    assert __import__("json").loads(capsys.readouterr().out)["recorded"]["record"] == record["record"]
    assert env.F.head(env.store, P) is None and env.spawns == []         # never a handling action: nothing runs

    # the fork lane reads it for that base: unchanged standing bodies and the baton stay inherited
    monkeypatch.setattr(env.F, "MATERIAL", lambda program, act: {**deepcopy(POINTERS), **act, "sources": docs})
    qualify(env, "ses_r1")
    fork, = [r for r in fork_rows(env) if not (r["evidence"] or {}).get("record")]
    run_child(env, fork["id"])
    packet = env.native.launched[-1]["packet"]
    assert "Unchanged since your inherited whole copy" in packet and "Inherited unchanged:" in packet
    assert "core-marker" not in packet and "fixture-marker" not in packet
    assert evidence(env, fork["id"])["evidence"]["base_inventory"]["base"] == "cc-conductor"

    # no session to record for is malformed use, never a guess
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID")
    with pytest.raises(SystemExit) as bad:
        cli.main(["summary", P, "--record"])
    assert bad.value.code == 2
