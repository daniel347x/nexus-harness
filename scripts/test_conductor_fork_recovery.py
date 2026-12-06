"""U3 P3's failures and recovery ([ap:1AJIEE] §§6.5, 7, §9.1's recovery rows): one automatic retry of a definite
failed fork, never a third; an already-landed page adopted instead of a second judgment; a refusal, an unknown
launch and a page whose U1 execution is uncertain are not fork retries; a death at every effect boundary converges
on one launch, one U1 operation, one delta and one settlement. The fixture is test_switchboard_conductor_forks'.
"""
from __future__ import annotations

import pytest

from engine.switchboard import digest, return_actions
from test_switchboard_conductor_forks import (BASE, P, episode_of, env, fork_rows, land, qualify, receipt,  # noqa: F401
                                              run_child)


def deltas(env, action):
    return [q for q in digest.queued(env.store, P) if q.get("source_key") == f"fork:{action}:delta"]


def evidence(env, action):
    return return_actions._row(env.store, action, by_id=True)["evidence"]


def test_first_definite_failure_retries_without_base_approval(env, monkeypatch):
    _, rid = qualify(env, "ses_r1")
    row, = fork_rows(env)
    run_child(env, row["id"])
    first = env.native.launched[-1]
    env.native.fails(first["id"])
    run_child(env, row["id"])                                   # attempt 1 definitely failed, no page anywhere
    assert [l["attempt"] for l in env.native.launched] == [1, 2]
    second = env.native.launched[-1]
    assert second["candidate"] != first["candidate"] and env.adapter.sent == []   # no base approval asked
    assert first["id"] in second["packet"] and "attempt 1" in second["packet"]     # the retry names what failed
    attempts = evidence(env, row["id"])["attempts"]
    assert [a["attempt"] for a in attempts] == [1, 2] and attempts[0]["outcome"] == "failed"

    # attempt 2 also fails: the base is woken once with both attempts, the episode is its; no third attempt
    env.native.fails(second["id"])
    run_child(env, row["id"])
    (session, text), = env.adapter.sent
    assert session == BASE and first["id"] in text and second["id"] in text and rid in text
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and episode_of(env, rid)["state"] == "handled"
    run_child(env, row["id"])
    assert len(env.native.launched) == 2 and len(env.adapter.sent) == 1

    # an attempt that failed after its page landed is adopted, never judged again
    _, rid2 = qualify(env, "ses_r2", at=env_time(env))
    row2 = fork_rows(env)[-1]
    run_child(env, row2["id"])
    landed = env.native.launched[-1]
    env.notes["[ap:LANDED]"] = __import__("test_switchboard_conductor_forks").fork_page(
        row2["id"], returns=[rid2])
    env.native.fails(landed["id"])
    monkeypatch.setattr(env.F, "FIND_PAGE", lambda program, action, attempt: "[ap:LANDED]"
                        if (str(action), attempt) == (str(row2["id"]), 1) else None)
    run_child(env, row2["id"])
    assert env.native.launched[-1] is landed and env.ops[-1] == "[ap:LANDED]"
    assert return_actions._row(env.store, row2["id"], by_id=True)["state"] == "done" and len(deltas(env, row2["id"])) == 1


def env_time(env):
    return 1_900_000_000.0 + 500 + 10 * len(env.spawns)


def test_refusal_unknown_and_page_failure_are_not_fork_retries(env, monkeypatch):
    # a definite refusal before any start: the base handles it with the exact failure; nothing retried
    env.native.refuse = "the Conductor's context is past the room rule"
    _, rid = qualify(env, "ses_u1")
    row, = fork_rows(env)
    run_child(env, row["id"])
    (session, text), = env.adapter.sent
    assert "room rule" in text and rid in text and env.native.launched == []
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "failed"
    assert evidence(env, row["id"])["attempts"][0]["outcome"] == "refused"

    # an unknown launch keeps its candidate and owner; the next run asks the door again, never a new candidate
    env.native.refuse, env.native.unknown = None, True
    _, rid = qualify(env, "ses_u2", at=env_time(env))
    row = fork_rows(env)[-1]
    run_child(env, row["id"])
    ev = evidence(env, row["id"])
    assert ev["phase"] == "launch_unknown" and ev["attempt"] == 1
    candidate = ev["attempts"][0]["candidate"]
    assert "unresolved" in env.adapter.sent[-1][1] and len(env.adapter.sent) == 2   # told once
    env.native.unknown = False
    run_child(env, row["id"])
    assert env.native.launched[-1]["candidate"] == candidate and env.native.launched[-1]["attempt"] == 1
    assert evidence(env, row["id"])["phase"] == "running" and len(env.adapter.sent) == 2

    # a valid page whose U1 start is uncertain: that operation is resumed, then escalated — never a new fork
    outcomes = iter(["unknown", "unknown"])
    monkeypatch.setattr(env.F, "RUN_OPERATION",
                        lambda page: env.ops.append(page) or receipt(page, outcome=next(outcomes)))
    land(env, row["id"], "[ap:UNSURE]")
    run_child(env, row["id"])
    assert env.ops == ["[ap:UNSURE]"] and evidence(env, row["id"])["phase"] == "execute"
    run_child(env, row["id"])
    assert env.ops == ["[ap:UNSURE]", "[ap:UNSURE]"] and len(env.native.launched) == 1
    session, text = env.adapter.sent[-1]
    assert "[ap:UNSURE]" in text and "op-[ap:UNSURE]" in text and deltas(env, row["id"]) == []
    assert return_actions._row(env.store, row["id"], by_id=True)["state"] == "failed"


@pytest.mark.parametrize("boundary", ["proof", "launch", "page", "u1", "delta", "settle"])
def test_restart_at_every_effect_boundary(env, monkeypatch, boundary):
    F = env.F
    journal, effects = {}, []

    def u1(page):                                               # U1's journal: a completed operation never reruns
        if page not in journal:
            effects.append(page)
            journal[page] = receipt(page, starts={"main": {"status": "running", "target": "cc-next-1"}})
        if boundary == "u1" and not died:
            died.append(boundary)
            raise KeyboardInterrupt("death after U1's start, before the receipt is saved")
        return journal[page]
    monkeypatch.setattr(F, "RUN_OPERATION", u1)
    died: list = []

    def dying(name, original):
        def wrapped(*args, **kwargs):
            got = original(*args, **kwargs)
            if boundary == name and not died:
                died.append(name)
                raise KeyboardInterrupt(f"death after {name}")
            return got
        return wrapped

    launched = env.native.launch

    def launch(action_id):
        same = [l for l in env.native.launched if l["action"] == str(action_id)]
        if same:                                                # the door's replay adopts the retained launch
            return {"execution_id": same[-1]["id"], "adopted": True}
        return launched(action_id)
    monkeypatch.setattr(F, "LAUNCH", dying("launch", launch))
    monkeypatch.setattr(F.ForkLane, "proof", dying("proof", F.ForkLane.proof))
    monkeypatch.setattr(F.ForkLane, "_validate_page", dying("page", F.ForkLane._validate_page))
    monkeypatch.setattr(F.ForkLane, "_publish_delta", dying("delta", F.ForkLane._publish_delta))
    monkeypatch.setattr(F.ForkLane, "_settle_returns", dying("settle", F.ForkLane._settle_returns))
    env.policy = {"conductor_fork": "heavy", "fork_batch": 1}

    _, rid = qualify(env, "ses_k1")
    row, = fork_rows(env)
    for _ in range(4):                                          # each run resumes at the unfinished effect
        try:
            run_child(env, row["id"])
        except KeyboardInterrupt:
            pass
        if env.native.launched and env.native.launched[-1]["id"] not in env.native.turns:
            land(env, row["id"], "[ap:KPAGE]")
        if return_actions._row(env.store, row["id"], by_id=True)["state"] != "intended":
            break
    env.meta.conductor = "cc-successor"                          # a successor binds before the batch wake lands
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert died == [boundary]
    assert done["state"] == "done", done["evidence"]
    assert len({l["id"] for l in env.native.launched}) == 1 and effects == ["[ap:KPAGE]"]
    assert len([q for q in env.store.read("SELECT * FROM sb_digest WHERE source_key=?",
                                          (f"fork:{row['id']}:delta",))]) == 1
    assert episode_of(env, rid)["state"] == "handled" and done["evidence"]["base"]["id"] == BASE
    assert "cc-next-1" in done["evidence"]["started"]
    assert [s for s, _ in env.adapter.sent] in ([BASE], ["cc-successor"])   # one batch wake, to the current address
