"""U3's observation rows ([ap:1AJIEE] §§6.10–6.11, §9.1): one original episode through two attempts and a base
fallback, every attempt's native id and paid-call join kept (a missing join is a named gap, never zero), relay and
ordinary kinds kept apart; a projection that cannot be published never gates valid work (P3). P4's warmth row: the
fork chain's live watches keep the base warm through U2's own claims and the one existing sender, on the base's own
clock. The fixture is test_switchboard_conductor_forks'.
"""
from __future__ import annotations

import json

from engine.switchboard import digest, return_actions, return_lanes
from test_switchboard_conductor_forks import (  # noqa: F401
    P, base, episode_of, env, fork_rows, land, qualify, route_child, run_child, turn)
from test_conductor_bookkeeping_forms import run_block


def published(path):
    return [json.loads(line) for line in open(path, encoding="utf-8")] if path.exists() else []


def test_episode_attempts_and_all_costs_remain_distinct(env, monkeypatch, tmp_path):
    calls = {"cc-fork-1": ["call-a1"], "cc-fork-2": None}       # attempt 2's join is unavailable, not empty
    monkeypatch.setattr(env.F, "FORK_CALLS", lambda session: calls.get(session))
    _, rid = qualify(env, "ses_o1")
    row, = fork_rows(env)
    run_child(env, row["id"])
    env.native.fails("cc-fork-1")
    run_child(env, row["id"])
    env.native.fails("cc-fork-2")
    run_child(env, row["id"])                                   # both failed: the base's fallback, one episode
    ev = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    attempts = ev["attempts"]
    assert [(a["attempt"], a["native_id"]) for a in attempts] == [(1, "cc-fork-1"), (2, "cc-fork-2")]
    assert attempts[0]["call_ids"] == ["call-a1"]
    assert attempts[1]["call_ids"] is None and "unavailable" in attempts[1]["call_ids_gap"]
    episode = episode_of(env, rid)
    value = episode["observation"]["value"]
    assert value["return_id"] == rid and value["kind"] == "seat" and value["handler"] == "Conductor"
    rows = [r for r in published(tmp_path / "returns.jsonl") if r["return_id"] == rid]
    assert rows and all(r["handler"] == "Conductor" for r in rows)   # one episode, never a second worker return
    assert len({r["return_id"] for r in published(tmp_path / "returns.jsonl")}) == 1

    # a successful fork handling keeps its fork session and its paid-call join beside the same episode id
    _, rid2 = qualify(env, "ses_o2", at=1_900_000_000.0 + 900)
    row2 = fork_rows(env)[-1]
    calls["cc-fork-3"] = ["call-c1", "call-c2"]
    run_child(env, row2["id"])
    land(env, row2["id"], "[ap:OPAGE]")
    run_child(env, row2["id"])
    value = episode_of(env, rid2)["observation"]["value"]
    assert value["handler"] == "fork" and value["fork_session"] == "cc-fork-3"
    assert value["fork_call_ids"] == ["call-c1", "call-c2"] and value["base_session"] == "cc-conductor"
    assert "input_id" not in value                              # no base input was bought for it


def test_projection_gap_never_gates_valid_work(env, monkeypatch, tmp_path):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(blocked))   # a directory: unwritable
    _, rid = qualify(env, "ses_p1")
    row, = fork_rows(env)
    run_child(env, row["id"])
    land(env, row["id"], "[ap:PPAGE]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:PPAGE]"]   # the valid work went on
    assert [q for q in digest.queued(env.store, P) if q.get("source_key") == f"fork:{row['id']}:delta"]
    obs = episode_of(env, rid)["observation"]
    assert obs["published"] is False and obs["error"]          # the gap survives, named
    sent, launched = len(env.adapter.sent), len(env.native.launched)

    # repaired later through the one repair entry: no new return, wake or launch
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))
    return_lanes.publish_observations(env.store, P)
    assert episode_of(env, rid)["observation"]["published"] is True
    assert [r["return_id"] for r in published(tmp_path / "returns.jsonl")] == [rid]
    assert (len(env.adapter.sent), len(env.native.launched)) == (sent, launched)


# ---------------------------------------------------------------- P4: warmth through U2's claims and the one sender

W_BASE = "cc-a0000000-0000-4000-8000-0000000000aa"     # a native Claude Conductor (the warmer keys full ids)


def _claims(eid):
    import oc_base_warm
    path = oc_base_warm.state_root() / (eid.removeprefix("cc-") + ".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _qualify_on(env, session, *, by, at):
    """``qualify`` with the arming Conductor named: one worker's return through the real U2 path."""
    socket = f"[ap:OUT{len(env.spawns) + 1:03d}]"
    env.notes[socket] = f"## Result\nThe leg of {session} landed.\n"
    made = env.sb.returns.arm({"schema_version": 1, "program": P, "page": "[ap:JOBPAGE]", "operation": f"op-{session}",
                               "input_sha256": "a" * 64,
                               "targets": [{"job": "main", "label": "job:main", "kind": "seat", "socket": socket,
                                            "session": session, "input_id": "u-owned", "max_s": 3000}],
                               "then": {"schema_version": 1, "waits": [], "rules": []}, "on_return": None},
                              by=by, now=at - 30)
    base.ended(env.store, session, program=P, subject=socket[4:-1], at=at)
    env.sb.step(at + 1)
    route = [s for s in env.spawns if s["kind"] == "route_return"][-1]
    route_child(env.store, return_actions._row(env.store, route["id"], by_id=True), now=at + 2, turn=turn())
    return made["watches"][0]


class _Host:
    """The native boundary the one sender reads: records by execution id and receipts by message UUID."""

    def __init__(self, records):
        self.records, self.receipts, self.calls = records, {}, []

    def call(self, verb, **kw):
        self.calls.append((verb, kw.get("execution_id"), kw.get("message_uuid")))
        if verb == "state":
            return self.records[kw["execution_id"]]
        if verb == "receipt":
            return self.receipts.get(kw["message_uuid"])
        raise AssertionError(verb)


def test_warmth_uses_one_sender_and_own_clock(env, monkeypatch):
    import oc_base_warm
    import oc_claude
    import claude_headless.accounts as accounts
    sent = []
    monkeypatch.setattr(oc_claude, "deliver", lambda host, eid, generation, prompt, **kw: sent.append(
        {"base": eid, "uuid": kw["message_uuid"], "only_if_idle": kw["only_if_idle"]}) or {"durable": True})
    env.meta.conductor = W_BASE
    at = 1_900_000_000.0
    first = _qualify_on(env, "ses_w1", by=W_BASE, at=at)
    assert set(_claims(W_BASE)["waits"]) == {f"watch:{first}"} and _claims(W_BASE)["active"] is True
    row, = fork_rows(env)

    def next_job(page):                       # U1's executor arming the page's next job through U2's own arm
        env.ops.append(page)
        made = env.sb.returns.arm({"schema_version": 1, "program": P, "page": page, "operation": f"op-{page}",
                                   "input_sha256": "b" * 64,
                                   "targets": [{"job": "main", "label": "job:main", "kind": "seat", "socket": "[ap:NEXT1]",
                                                "session": "ses_w2", "input_id": "u-next", "max_s": 3000}],
                                   "then": {"schema_version": 1, "waits": [], "rules": []}, "on_return": None},
                                  by=W_BASE, now=at + 100)
        env.next_watch = made["watches"][0]
        return {"operation": f"op-{page}", "identity": [P, page], "journal": f"/journal/{page}",
                "outcome": "completed", "starts": {}, "produce": {"receipt": "[ap:RCPT]"}}
    monkeypatch.setattr(env.F, "RUN_OPERATION", next_job)
    run_child(env, row["id"])                                     # packet, arm, launch: the fork is running
    assert f"watch:{first}" in _claims(W_BASE)["waits"]          # kept while the script chains the fork's page
    land(env, row["id"], "[ap:WPAGE]", run=run_block(producer={"kind": "fork", "session": "cc-fork-1",
                                                               "conductor_number": 3, "base_session": W_BASE}))
    run_child(env, row["id"])                                     # page, U1 once, delta, settlement
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "done"
    claims = _claims(W_BASE)
    assert set(claims["waits"]) == {f"watch:{env.next_watch}"}   # the settled watch released, the page's next kept
    assert claims["active"] is True and "expires_at" not in claims   # no fork-use horizon invented by the chain
    assert sent == []                                            # the chain itself sends nothing: no new sender

    # the one sender, on the base's own clock: the fork's recent calls (a sibling read) never defer the base's ping
    records = {W_BASE: {"owner": "host", "state": "ready", "primary_turn_open": False, "generation": 7,
                        "role": "conductor", "last_completed_model_call": {"measured_at": at - 3600}},
               "cc-fork-1": {"owner": "host", "state": "ready", "last_completed_model_call": {"measured_at": at + 290}}}
    host = _Host(records)
    monkeypatch.setattr(oc_claude, "host_sends_only_if_idle", lambda h: True)
    monkeypatch.setattr(oc_claude, "quota_guard", lambda *a, **k: None)
    monkeypatch.setattr(accounts, "capture_fork_account", lambda record, model, **kw: (None, {"source": "parent"}))
    ping = oc_base_warm.tick_one(W_BASE, now=at + 300, host=host, stopped=lambda program: None, out=lambda *a: None)
    assert ping["reason"] == "cache maintenance input accepted"
    assert [s["base"] for s in sent] == [W_BASE] and sent[0]["only_if_idle"] is True
    assert {c[1] for c in host.calls} == {W_BASE}                # the sibling fork's record is never consulted
    pending = _claims(W_BASE)["pending"]["message_uuid"]
    assert pending == sent[0]["uuid"]

    # an uncertain ping is queried by its own UUID and never resent under a new one
    again = oc_base_warm.tick_one(W_BASE, now=at + 360, host=host, stopped=lambda program: None, out=lambda *a: None)
    assert again["reason"] == "ping outcome is unknown; nothing repeated"
    assert ("receipt", W_BASE, pending) in host.calls and len(sent) == 1

    # an OpenCode Conductor is not enrolled: not applicable, its native claims released, no file of its own
    env.meta.conductor = "ses_opencode_conductor"
    got = return_lanes.reconcile_warmth(env.sb, P)
    assert got["maintenance"] == oc_base_warm.NOT_APPLICABLE and got["retained"] == []
    assert _claims(W_BASE)["waits"] == {}
    assert not list(oc_base_warm.state_root().glob("ses_*"))
