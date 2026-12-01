"""When a Conductor dies or hangs (spec [ap:VXED27] §20, §25 S0): the ranked signals as the Manager on duty's watch
reads them through Meta (H6 [ap:0CTGF1]); a Claude host restart, an account switch and an OpenCode service restart
named as the stop's cause and resting; a hang rung once, in the batch; UNKNOWN deciding nothing. Every scenario is
played through Meta's in-memory feeds (test_engine_watches' World): the watch sees only Meta's journal and views."""
from __future__ import annotations

import pytest

from engine.store import Store
from engine.switchboard import Switchboard, death
from engine.switchboard import watches as W
from test_engine_watches import CLAUDE, COND, OPENCODE, PROG, T0, World, kinds, run, watched

OC = "ses_dd30f9d92ffek3uCv4qcgVhdMy"


def board(target=COND, **world_kw):
    store, world = Store.memory(), World(target)
    sb = W.Watches(store)
    watched(store, target=target)
    for name, value in world_kw.items():
        setattr(world, name, value)
    return store, world, sb


def stopped_after_a_steer(world, sb, at, *, phase="done", world_=None):
    """The Conductor took a Manager's steer and stopped (nothing its facts hold changed): a stall, unless explained."""
    run(sb, world.turn("waiting"), at - 600)
    world.turn("running", "2:steer", OPENCODE["Manager's steer"])
    world.turn(phase)
    inner = world_ or world.world()
    world.step(sb, at, inner)
    return world.step(sb, at + W.HANDOVER_GRACE + 1, inner)


# ------------------------------------------------------------------ signals 1-2: proof, and a session that is gone

@pytest.mark.parametrize("target", [COND, OC], ids=["claude", "opencode"])
def test_signals_1_and_2_a_proved_loss_or_a_vanished_session_rings_gone_once_and_closes_the_watch(target):
    """A Claude process loss the host proved, an archived or unknown record, an OpenCode 404: Meta reads the phase
    gone; with no Result the watch rings seat.gone (no successor bound), and closes."""
    store, world, sb = board(target)
    run(sb, world.turn("running"), T0)
    run(sb, world.turn("gone"), T0 + 600)
    assert [(r["kind"], r["event"]) for r in world.rings] == [("gone", "seat.gone")]
    assert W.find(store, PROG) is None and kinds(store)[-1] == ("seat.gone", "resume")
    run(sb, world, T0 + 900)
    assert len(world.rings) == 1                                         # told once


@pytest.mark.parametrize("rang_first", [True, False], ids=["its finish rang first: a rest",
                                                            "its finish first seen at its end: the finish"])
def test_a_session_gone_after_its_result_rests_once_its_finish_has_rung(rang_first):
    """Signal 2 after a finish: a session that goes once its finish rang is a rest, never a death; a finish first seen
    at the gone turn end rings as that finish (RT's finding 1, [ap:5IBD5M]; RB [ap:AFTRME]), never a rest or a death."""
    store, world, sb = board()
    finish = {"state": "done", "result": "[ap:RESLT1]", "landed": "Result", "heading": "4:## Result"}
    if rang_first:
        run(sb, world.turn("done", **finish), T0)
        run(sb, world.turn("gone"), T0 + 600)
        assert [r["kind"] for r in world.rings] == ["result"] and kinds(store)[-1] == ("seat.rested", "resume")
    else:
        run(sb, world.turn("gone", **finish), T0)
        assert [(r["kind"], r["event"]) for r in world.rings] == [("result", "socket.landed")]
        assert kinds(store)[-1] == ("socket.landed", "resume")
    assert W.find(store, PROG) is None                                   # its session is gone: the watch closes


# ------------------------------------------------------------------ signal 3: signs of life rule death out

def test_signal_3_a_background_wait_or_a_recovering_host_rules_death_out():
    store, world, sb = board()
    run(sb, world.turn("waiting"), T0)                                   # idle on its own background work
    assert world.rings == [] and kinds(store)[-1] == ("seat.waiting", "resume")
    run(sb, world.turn("running", "2:steer", OPENCODE["Manager's steer"]), T0 + 60)
    run(sb, world.turn("recovering"), T0 + 120)                          # the host sends one `continue`
    assert world.rings == [] and world.meta.session(COND).state.value == "UNKNOWN"


# ------------------------------------------------------------------ signal 4: a stop the world explains, named, rests

@pytest.mark.parametrize("target, restart", [
    (COND, {"cause": "a Claude host restart", "at": T0 - 30, "sessions": None}),
    (COND, {"cause": "an account switch", "at": T0 - 30, "sessions": [COND]}),
    (OC, {"cause": "an OpenCode service restart", "at": T0 - 30, "sessions": None}),
], ids=["host restart", "account switch", "opencode restart"])
def test_signal_4_a_named_restart_rests_the_stop_instead_of_ringing_it(target, restart):
    store, world, sb = board(target)
    stopped_after_a_steer(world, sb, T0, world_={**world.world(), "restarts": lambda: [restart]})
    assert world.rings == []
    rested = [e for e in store.events() if e["kind"] == "seat.rested"][-1]
    assert rested["said"] == f"its stop was {restart['cause']}" and rested["cause"] == "manager"


@pytest.mark.parametrize("restart", [
    {"cause": "a Claude host restart", "at": T0 - 3600, "sessions": None},          # long before the stop
    {"cause": "an OpenCode service restart", "at": T0 - 30, "sessions": None},      # the other backend
    {"cause": "an account switch", "at": T0 - 30, "sessions": ["cc-someone-else"]},  # it closed another session
], ids=["too early", "other backend", "another session"])
def test_a_restart_that_does_not_explain_the_stop_still_rings_it(restart):
    store, world, sb = board()
    stopped_after_a_steer(world, sb, T0, world_={**world.world(), "restarts": lambda: [restart]})
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "manager")]
    assert death.stop_cause(COND, T0, [restart]) is None


# ------------------------------------------------------------------ signal 5: quiet and not busy, read fresh

def test_signal_5_a_quiet_stop_is_decided_only_on_metas_read_phase():
    """A stop is a reading of the target's phase on its turn end (Meta's one detail read), never a clock: running and
    quiet decides nothing; its read phase decides once."""
    store, world, sb = board()
    run(sb, world.turn("running"), T0)
    run(sb, world, T0 + 3600)                                            # an hour quiet, still busy: nothing
    assert world.rings == [] and kinds(store) == [("steer.arrived", "resume")]
    stopped_after_a_steer(world, sb, T0 + 7200)
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "manager")]


# ------------------------------------------------------------------ signal 6: a hang, once, in the batch

def test_signal_6_a_hang_rings_once_in_the_batch_and_again_only_after_new_input():
    store, world, sb = board()
    run(sb, world.turn("running"), T0)
    hung = {"stalled": True, "minutes": 20, "why": "no activity for 20 min while busy"}
    switch = Switchboard(store, None, world.meta, world={**world.world(), "stall": lambda target, now: hung})
    switch._hang_check(T0 + 1200, switch.world)
    switch._hang_check(T0 + 1200 + death.HANG_EVERY + 1, switch.world)  # read again: the same stall never rings twice
    assert [(r["kind"], r["event"], r["cause"], r["class"]) for r in world.rings] == [
        ("attention", "seat.stalled", "hang", "batch")]
    run(sb, world.turn("running", "2:steer", OPENCODE["Manager's steer"]), T0 + 1500)   # new input: a new stall
    switch._hang_check(T0 + 1500 + 2 * death.HANG_EVERY, switch.world)
    assert [r["cause"] for r in world.rings] == ["hang", "hang"]


# ------------------------------------------------------------------ UNKNOWN decides nothing

def test_unknown_decides_nothing_a_silent_backend_an_unread_phase_an_unreadable_stall():
    store, world, sb = board()
    run(sb, world.turn("running"), T0)
    switch = Switchboard(store, None, world.meta, world={**world.world(), "stall": lambda target, now: None})
    switch._hang_check(T0 + 2400, switch.world)
    assert world.rings == []                                             # busy, its stall reading unreadable: nothing
    run(sb, world.turn("unknown"), T0 + 2600)                            # its phase cannot be read
    assert world.rings == [] and world.meta.session(COND).state.value == "UNKNOWN"

    def down(*a, **k):
        raise ConnectionError("the host is down")
    world.feeds["claude"].changes = down                                 # the whole feed silent
    run(sb, world.turn("done"), T0 + 3000)
    assert world.rings == [] and world.meta.session(COND).state.value == "UNKNOWN"
    assert death.stop_cause(COND, T0, []) is None and death.restarts({"restarts": lambda: []}) == []
