"""U3 P3's observation rows ([ap:1AJIEE] §6.11, §9.1): one original episode through two attempts and a base fallback,
every attempt's native id and paid-call join kept (a missing join is a named gap, never zero), relay and ordinary
kinds kept apart; a projection that cannot be published never gates valid work. The warmth row is P4's. The fixture
is test_switchboard_conductor_forks'.
"""
from __future__ import annotations

import json

from engine.switchboard import digest, return_actions, return_lanes
from test_switchboard_conductor_forks import (P, episode_of, env, fork_rows, land, qualify, run_child)  # noqa: F401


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
