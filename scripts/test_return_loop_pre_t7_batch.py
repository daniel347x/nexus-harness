"""U2U3-L14: settled pages release serialization while their existing wakes reconcile."""
from __future__ import annotations

import json

import pytest

from engine.door import Native
from engine.switchboard import actions, digest, return_actions
from test_switchboard_conductor_forks import (BASE, P, env, episode_of, fork_rows, land,  # noqa: F401
                                              qualify, run_child)


def test_held_batch_wake_does_not_hold_the_next_handling_slot(env):
    env.policy["fork_batch"] = 1
    _, rid = qualify(env, "ses_held_batch")
    first, = fork_rows(env)
    run_child(env, first["id"])
    land(env, first["id"], "[ap:HELDPAGE]")
    env.meta.conductor = None
    run_child(env, first["id"])
    held = return_actions._row(env.store, first["id"], by_id=True)
    assert held["evidence"]["phase"] == "wake" and episode_of(env, rid)["state"] == "handled"
    assert env.F.head(env.store, P) is None

    env.meta.conductor = BASE
    qualify(env, "ses_after_held_batch")
    second = fork_rows(env)[-1]
    assert env.F.waiting_behind(env.store, second) is None
    assert [s for s in env.spawns if s["id"] == second["id"]]
    assert env.F.head(env.store, P)["id"] == second["id"]
    assert return_actions._row(env.store, first["id"], by_id=True)["state"] == "intended"


def test_unknown_batch_wake_reconciles_its_original_receipt_after_another_wake_takes_the_digest(env, monkeypatch):
    env.policy["fork_batch"] = 1
    qualify(env, "ses_lost_batch")
    row, = fork_rows(env)
    run_child(env, row["id"])
    land(env, row["id"], "[ap:LOSTPAGE]")
    attempted = []

    def lose_reply(session, message, *, message_id, stamp, when):
        attempted.append(message_id)
        env.adapter.seen[message_id] = Native("delivered", "fake", message)
        raise KeyboardInterrupt("the batch wake was admitted before its child died")

    with monkeypatch.context() as m:
        m.setattr(env.adapter, "send", lose_reply)
        with pytest.raises(KeyboardInterrupt):
            run_child(env, row["id"])
    wake_key = actions.key_of("wake", None, rule=f"fork:{row['id']}:wake")
    once, = env.store.read("SELECT intent, outcome FROM engine_once WHERE key=?", (wake_key,))
    assert once["outcome"] is None and json.loads(once["intent"])["message_id"] == attempted[0]
    env.sb.digest.take([q["id"] for q in digest.queued(env.store, P)], "delivered", "another-real-wake")
    assert not digest.queued(env.store, P)

    run_child(env, row["id"])
    once, = env.store.read("SELECT outcome FROM engine_once WHERE key=?", (wake_key,))
    assert once["outcome"] == "delivered"
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "done"
    assert len(attempted) == 1 and not env.adapter.sent


def test_an_unsent_held_batch_is_not_sent_after_another_real_wake_takes_its_deltas(env):
    env.policy["fork_batch"] = 1
    qualify(env, "ses_unsent_batch")
    row, = fork_rows(env)
    run_child(env, row["id"])
    land(env, row["id"], "[ap:UNSENTPAGE]")
    env.meta.conductor = None
    run_child(env, row["id"])
    assert return_actions._row(env.store, row["id"], by_id=True)["evidence"]["phase"] == "wake"
    env.sb.digest.take([q["id"] for q in digest.queued(env.store, P)], "delivered", "another-real-wake")
    env.meta.conductor = BASE
    run_child(env, row["id"])
    assert not env.adapter.sent
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "done"
