"""W1-G engine proofs and G5 integration over real Door sockets, host actuators and durability."""
from __future__ import annotations

import copy
from concurrent.futures import Future
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
from contextlib import asynccontextmanager

import pytest

import session_card as sc
from engine.meta import Meta, index
from engine.meta.closes import Close, card_close_mode, for_session, health_summary
from engine.meta.holds import decider
from engine.room import Room
from engine.store import FILE_NAME, Store, patience
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
from test_claude_syncer_group import hosted, launch, send, mode  # noqa: F401
from test_claude_headless_host import until

HEALTH = {"syncer": {"mode": "group", "state": "running", "syncer_lag": False,
                     "durability_degraded": False, "host_durability_unhealthy": False}}
P = "[ap:CLOSE1]"


def stdin_closed_generation(store, sid):
    """The surviving EOF proof: the generation whose stdin the writer closed, never a retired event row."""
    row = store.db.execute('SELECT stdin_closed_generation FROM sessions WHERE sid=?', (sid,)).fetchone()
    return row[0] if row is not None else None


def close_card(sid, *, generation=1, lifetime_class="job", **kwargs):
    card = make_card1(sid, generation=0 if sid.startswith("ses_") else generation,
                      lifetime_class=lifetime_class, **kwargs)
    card["settled_since"] = {"mono": 0, "at": T0 - 20000, "boot_id": "fixture boot"}
    return card


def replace_card(store, card):
    row = index.session(store, card["id"])
    row["facts"] = {**row["facts"], "card1": card}
    row["updated_at"] = T0
    with store.write("meta") as tx:
        index.put_sessions(tx, [row])


class Actuator:
    """A frozen-wire fake, not a host implementation or an OS teardown proof."""
    def __init__(self):
        self.calls, self.seeds, self.responses = [], [], {}
        self.before_close = None

    def close_session(self, sid, **params):
        self.calls.append((sid, params))
        if self.before_close:
            return self.before_close(sid, params)
        if sid in self.responses:
            return {**self.responses[sid], "generation": params["generation"], "close_id": params["close_id"]}
        if sid.startswith("ses_"):
            return {"ok": True, "status": "already_absent", "absence_proved": True,
                    "finished_by": "already_absent", "generation": params["generation"], "close_id": params["close_id"],
                    "release": {"generation": params["generation"], "outstanding": [], "released_at": T0}}
        return {"ok": True, "status": "admitted", "generation": params["generation"], "close_id": params["close_id"]}

    def seed_readback(self, sid, **params):
        self.seeds.append((sid, params))
        return {"ok": True, "status": "queued"}


def closer(cards=(), *, store=None, actuator=None, programs=(), tenures=()):
    store = store or make_meta_store(sessions=cards, programs=programs, tenures=tenures)
    meta = Meta(store, feeds={}, clock=lambda: T0)
    door = actuator or Actuator()
    close = Close(store, meta=meta, door=door, clock=lambda: T0)
    close.boot_id, close.monotonic = "fixture boot", lambda: 20000
    close.read_holds = Room.over(store, meta=meta, clock=lambda: T0).holds
    meta._closes = close
    return store, meta, close, door


def step(close, now=T0):
    return close.step(now=now, host_health=HEALTH)


def admit(close, sid, *, mode="operator", generation=1, dispatch=False, now=T0):
    return close.admit(sid, generation=generation, mode=mode, decider=decider("dan", "fixture"),
                       dispatch=dispatch, now=now)


def test_h19_close_runtime_refuses_malformed_prefixed_ids_and_bare_uuids():
    """WO-2/F3: the close engine's runtime answer is the one session codec, with no prefix sniff."""
    from engine.meta.closes import _runtime

    for bad in ("cc-not-a-uuid", "agy-not-a-uuid", "264034ef-5869-4883-96a3-67129eb9dfbe"):
        with pytest.raises(ValueError):
            _runtime(bad)
    assert _runtime("ses_a") == "opencode"
    assert _runtime("agy-00000000-0000-4000-8000-000000000003") == "neon"


def handover_card(**changes):
    """A current native Conductor card, with no borrowed host fixture or live actuator."""
    result = {
        "format": "card/1", "id": "agy-70707070-7070-4070-8070-707070707070", "runtime": "neon", "generation": 1,
        "class": "conductor", "forgotten": None, "writer": {"stalled": False, "behind": False},
        "process": {"state": "alive", "ready": True, "witness": {"pid": 123}},
        "close": {"state": "none"}, "turn": {"state": "idle"}, "episode": {"state": "closed"},
        "work": {"pending_inputs": 0, "recovery": False, "running": 0, "wake": "none",
                 "native_idle": True, "retry": False, "coverage": "complete", "advisories": []},
        "schedule": {"calls": [], "coverage": "complete"}, "holds": [], "settled_since": None,
    }
    for group, values in changes.items():
        if isinstance(values, dict) and isinstance(result.get(group), dict):
            result[group].update(values)
        else:
            result[group] = values
    return result


@pytest.mark.parametrize(("changes", "code"), [
    ({"writer": {"behind": True}}, "card_behind"),
    ({"writer": {"stalled": True}}, "card_behind"),
    ({"forgotten": {"at": 1}}, "gone"),
    ({"process": {"state": "absent"}}, "gone"),
    ({"process": {"state": "none"}}, "gone"),
    ({"close": {"state": "closing"}}, "closing"),
    ({"process": {"state": "unknown"}}, "owner_uncertain"),
    ({"process": {"state": "starting"}}, "not_ready"),
    ({"process": {"state": "draining"}}, "not_ready"),
    ({"process": {"ready": False}}, "not_ready"),
    ({"turn": {"state": "in_progress"}}, "own_turn"),
    ({"turn": {"state": "unknown"}}, "own_turn"),
    ({"episode": {"state": "open"}}, "own_turn"),
    ({"work": {"pending_inputs": 1, "recovery": True}}, "pending_input"),
    ({"work": {"retry": True}}, "retry"),
    ({"work": {"coverage": "unknown"}}, "work_unknown"),
    ({"schedule": {"calls": [{"id": "timer"}]}}, "schedule"),
    ({"schedule": {"coverage": "unknown"}}, "schedule_unknown"),
    ({"work": {"advisories": ["background_level_unknown"]}}, "advisory"),
    ({"class": "job", "episode": {"state": "none"}}, "never_started"),
    ({"holds": [{"class": "tenure", "ref": "program", "released": None}]}, "held"),
])
def test_w1_g_handover_preserves_each_locked_refusal(changes, code):
    card = handover_card(**changes)
    before = copy.deepcopy(card)
    assert sc.may_close(card, mode="handover") == {"ok": False, "code": code, "eligible_at": None}
    assert card == before


@pytest.mark.parametrize("work", [
    {"recovery": True},
    {"wake": "pending"},
    {"running": 2},
    {"native_idle": False},
    {"recovery": True, "wake": "pending", "running": 2, "native_idle": False},
])
def test_w1_g_handover_bypasses_only_recovery_and_background_waits(work):
    card = handover_card(work=work)
    assert sc.may_close(card, mode="handover")["ok"] is True
    assert sc.may_close(card, mode="operator")["ok"] is False


@pytest.mark.parametrize("since", [
    None,
    {"at": 100, "mono": 100, "boot_id": "old boot"},
    {"at": 100, "mono": 100, "boot_id": "current boot"},
])
def test_w1_g_handover_needs_no_settlement_clock_or_three_hour_grace(since):
    card = handover_card(settled_since=since)
    assert sc.may_close(card, mode="handover")["ok"] is True
    assert sc.may_close(card, mode="automatic", now_mono=101, boot_id="current boot")["ok"] is False


def test_w1_g_handover_does_not_change_historical_forced_mode():
    assert sc.CLOSE_MODES == ("automatic", "handover", "operator", "forced", "final")
    for mode in ("force", "setup_cleanup"):
        with pytest.raises(ValueError):
            sc.may_close(handover_card(), mode=mode)
    active = handover_card(turn={"state": "in_progress"}, work={"pending_inputs": 1})
    assert sc.may_close(active, mode="forced")["ok"] is True
    assert sc.may_close(active, mode="handover")["code"] == "own_turn"
    assert not hasattr(sc, "stalled_bound")


@pytest.mark.parametrize(("mode", "expected"), [
    ("force", "forced"), ("setup_cleanup", "forced"), ("handover", "handover"),
    ("automatic", "automatic"), ("operator", "operator"), ("final", "final"),
])
def test_database_mode_normalization_is_only_at_the_card_boundary(mode, expected):
    assert card_close_mode(mode) == expected


def test_schema_identity_cas_and_automatic_cancelled_readmission():
    from engine.meta.closes import _cas, CLOSES_SCHEMA, SCHEMA_NAME
    store, meta, close, door = closer([close_card("cc-11111111-1111-4111-8111-111111111111")])
    index_version = store.read("SELECT version FROM engine_schema WHERE name='meta.index'")[0][0]
    assert index_version == len(index.SCHEMA)
    original = admit(close, "cc-11111111-1111-4111-8111-111111111111")
    assert original["close_id"] == "close:cc-11111111-1111-4111-8111-111111111111:1" and original["state"] == "admitted"
    assert admit(close, "cc-11111111-1111-4111-8111-111111111111") == original
    assert health_summary(store)["closes_in_flight"] == {"claude": 0, "neon": 0, "opencode": 0}
    cancelled = _cas(store, original, state="cancelled")
    assert _cas(store, original, state="released") is None
    retried = admit(close, "cc-11111111-1111-4111-8111-111111111111", mode="automatic")
    assert retried["state"] == "admitted" and retried["version"] > cancelled["version"]
    assert admit(close, "cc-11111111-1111-4111-8111-111111111111", mode="handover")["version"] == retried["version"]
    assert admit(close, "cc-11111111-1111-4111-8111-111111111111", generation=2)["close_id"] == "close:cc-11111111-1111-4111-8111-111111111111:2"
    assert len(for_session(store, "cc-11111111-1111-4111-8111-111111111111")) == 2
    assert store.read("SELECT version FROM engine_schema WHERE name='meta.index'")[0][0] == index_version
    assert store.read("SELECT version FROM engine_schema WHERE name=?", (SCHEMA_NAME,))[0][0] == len(CLOSES_SCHEMA)


@pytest.mark.parametrize("runtime", ["cc", "agy"])
@pytest.mark.parametrize("mode", ["automatic", "handover", "operator", "force", "final", "setup_cleanup"])
def test_every_mode_obeys_the_same_four_terminating_slot_cap(runtime, mode):
    base = "cc-11111111-1111-4111-8111-" if runtime == "cc" else "agy-22222222-2222-4222-8222-"
    ids = [f"{base}{n:012d}" for n in range(5)]
    store, meta, close, door = closer([close_card(sid) for sid in ids])
    rows = [admit(close, sid, mode=mode, dispatch=True) for sid in ids]
    assert [r["state"] for r in rows] == ["terminating"] * 4 + ["admitted"]
    assert len(door.calls) == 4
    counts = health_summary(store)["closes_in_flight"]
    assert counts["claude" if runtime == "cc" else "neon"] == 4
    assert counts["opencode"] == 0


def test_four_release_stuck_generations_take_zero_slots_and_both_runtimes_continue():
    ids = [f"agy-80808080-8080-4080-8080-{n:012d}" for n in range(5)]
    cards = [close_card(sid, owner_gone=True) for sid in ids]
    for card in cards:
        card["release"] = {"generation": 1, "outstanding": ["watches", "readers"], "released_at": None}
        card["exited_at"] = T0 - 301
    cards += [close_card("cc-33333333-3333-4333-8333-333333333333"), close_card("agy-44444444-4444-4444-8444-444444444444")]
    store, meta, close, door = closer(cards)
    for sid in ids:
        admit(close, sid)
    step(close)
    assert all(for_session(store, sid)[0]["state"] == "release_stuck" for sid in ids)
    assert all(for_session(store, sid)[0]["release_outstanding"] == ["syncer_watch", "readers"] for sid in ids)
    assert {sid for sid, params in door.calls} == {"cc-33333333-3333-4333-8333-333333333333", "agy-44444444-4444-4444-8444-444444444444"}
    summary = health_summary(store, host_health=HEALTH)
    assert summary["closes_in_flight"] == {"claude": 1, "neon": 1, "opencode": 0}
    assert len(summary["release_stuck"]) == 5
    room = Room.over(store, meta=meta, clock=lambda: T0)
    assert room.health()["data"]["status"] == "degraded"
    assert {r["id"] for r in room.sessions(release_stuck=True)["items"]} == set(ids)
    previous = room.session(ids[0], index_only=True)["data"]["assessment"]["collection"]["release"]
    assert previous["state"] == "release_stuck"


def test_sixty_second_wedged_close_frees_its_slot_and_projects_a_watch_item():
    from engine.seats.watch import indexed
    ids = [f"cc-90909090-9090-4090-8090-{n:012d}" for n in range(5)]
    store, meta, close, door = closer([close_card(sid) for sid in ids])
    for sid in ids:
        admit(close, sid, dispatch=True)
    step(close, T0 + 60)
    assert all(for_session(store, sid)[0]["state"] == "close_stuck" for sid in ids[:4])
    assert for_session(store, ids[4])[0]["state"] == "terminating"
    assert health_summary(store)["closes_in_flight"]["claude"] == 1
    assert any(row["item"]["reason"].get("code") == "close_stuck" for row in indexed(store))
    assert Room.over(store, meta=meta, clock=lambda: T0 + 60).health()["data"]["status"] == "degraded"


@pytest.mark.parametrize("race", ["input", "hold"])
def test_frozen_preempted_response_cancels_without_a_teardown_slot(race):
    store, meta, close, door = closer([close_card("agy-22222222-2222-4222-8222-222222222222")])
    signals = []
    def fresh_recheck(sid, params):
        fresh = close_card(sid)
        if race == "input":
            fresh["work"]["pending_inputs"] = 1
        else:
            fresh["holds"] = [{"class": "stays", "ref": "item:1", "released": None}]
        gate = sc.may_close(fresh, mode=card_close_mode(params["mode"]))
        if not gate["ok"]:
            return {"ok": False, "status": "preempted", "code": f"close_preempted:{gate['code']}",
                    "close_id": params["close_id"], "generation": params["generation"]}
        signals.append(sid)
        return {"status": "admitted"}
    door.before_close = fresh_recheck
    admit(close, "agy-22222222-2222-4222-8222-222222222222", mode="handover")
    step(close)
    row = for_session(store, "agy-22222222-2222-4222-8222-222222222222")[0]
    assert row["state"] == "cancelled" and row["finished_by"] == "preempted"
    assert not signals and health_summary(store)["closes_in_flight"]["neon"] == 0


def test_seed_readback_is_one_shot_per_work_revision_with_all_slots_full():
    cards = [close_card(f"cc-a0a0a0a0-a0a0-40a0-80a0-{n:012d}") for n in range(4)]
    seed = close_card("cc-55555555-5555-4555-8555-555555555555")
    seed["episode"]["state"] = "none"
    seed["work"]["advisories"] = ["background_level_unknown"]
    seed["work_revision"] = 1
    cards.append(seed)
    store, meta, close, door = closer(cards)
    for n in range(4):
        admit(close, f"cc-a0a0a0a0-a0a0-40a0-80a0-{n:012d}", dispatch=True)
    step(close)
    step(close, T0 + 5)
    assert len(door.seeds) == 1 and health_summary(store)["closes_in_flight"]["claude"] == 4
    restarted = Close(store, meta=meta, door=door, clock=lambda: T0)
    restarted.boot_id, restarted.monotonic = "fixture boot", lambda: 20000
    step(restarted, T0 + 10)
    assert len(door.seeds) == 1
    seed["work_revision"] = 2
    replace_card(store, seed)
    step(restarted, T0 + 15)
    assert len(door.seeds) == 2
    from engine.seats.watch import indexed
    assert all(row["item"]["reason"].get("code") != "stalled" for row in indexed(store))


def test_generation_isolation_restart_and_previous_release_witness(tmp_path):
    path = tmp_path / FILE_NAME
    card = close_card("cc-66666666-6666-4666-8666-666666666666")
    store, meta, close, door = closer([card])
    first = admit(close, card["id"], dispatch=True)
    card["process"].update(state="absent", absence_proved=True)
    card["release"] = {"generation": 1, "outstanding": ["watches"], "released_at": None}
    card["exited_at"] = T0 - 400
    replace_card(store, card)
    step(close)
    store.backup(path)
    store.close()
    with Store.open(path) as resumed:
        store, meta, close, door = closer(store=resumed)
        current = close_card(card["id"], generation=2)
        current["release"] = {"generation": 2, "outstanding": [], "released_at": None,
                              "previous": [{"generation": 1, "outstanding": [], "released_at": T0 + 1}]}
        replace_card(store, current)
        admit(close, card["id"], generation=2)
        step(close, T0 + 5)
        rows = for_session(store, card["id"])
        assert [r["generation"] for r in rows] == [2, 1]
        assert rows[1]["close_id"] == first["close_id"] and rows[1]["state"] == "released"
        assert rows[0]["state"] == "terminating"
        assert len(door.calls) == 1 and door.calls[0][1]["generation"] == 2


@pytest.mark.parametrize("fault", ["silent", "behind", "missing", "wrong_generation"])
def test_missing_session_witness_does_not_poison_its_runtime(fault):
    cards = [close_card("cc-77777777-7777-4777-8777-777777777777"), close_card("cc-88888888-8888-4888-8888-888888888888"), close_card("agy-99999999-9999-4999-8999-999999999999")]
    store, meta, close, door = closer(cards)
    admit(close, "cc-77777777-7777-4777-8777-777777777777")
    admit(close, "cc-88888888-8888-4888-8888-888888888888")
    if fault == "silent":
        with store.write("meta") as tx:
            index.set_silent(tx, "claude", "fixture host unreachable", now=T0)
    else:
        card = cards[0]
        if fault == "behind":
            card["writer"] = {"behind": True}
        elif fault == "wrong_generation":
            card["generation"] = 9
        else:
            row = index.session(store, card["id"])
            row["facts"] = {}
            with store.write("meta") as tx:
                index.put_sessions(tx, [row])
            card = None
        if card:
            replace_card(store, card)
    step(close)
    row = next(r for r in for_session(store, "cc-77777777-7777-4777-8777-777777777777") if r["generation"] == 1)
    called = {sid for sid, params in door.calls}
    if fault == "silent":
        assert row["state"] == "admitted" and row["last_error"] == "host_unreachable"
        assert called == {"agy-99999999-9999-4999-8999-999999999999"}
        assert health_summary(store)["host_durability"]["status"] == "unknown"
    else:
        # The host still owns the fresh pre-effect gate; a missing session witness
        # does not prevent this admitted row or its healthy sibling reaching it.
        assert row["state"] == "terminating"
        assert called == {card["id"] for card in cards}
        assert health_summary(store, host_health=HEALTH)["host_durability"]["status"] == "ok"


def test_slow_and_unhealthy_syncer_witnesses_project_without_a_private_reaper():
    from engine.seats.watch import indexed
    store, meta, close, door = closer([close_card("cc-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")])
    for status, unhealthy in (("degraded", False), ("unhealthy", True)):
        health = {"syncer": {"mode": "group", "state": status, "syncer_lag": True,
                            "durability_degraded": True, "host_durability_unhealthy": unhealthy}}
        close.step(now=T0, host_health=health)
        answer = Room.over(store, meta=meta, clock=lambda: T0).health()["data"]
        assert answer["status"] == "degraded" and answer["closes"]["host_durability"]["status"] == status
    assert any(r["item"]["reason"].get("code") == "host_durability_unhealthy" for r in indexed(store))
    legacy = health_summary(store, host_health={"syncer": {"mode": "inline", "state": "fallen_back"}})
    assert legacy["host_durability"]["status"] == "unknown"
    assert legacy["host_durability"]["unhealthy"]


@pytest.mark.parametrize("old_id,new_id,prefix", [
    ("cc-11111111-1111-4111-8111-1111111111a0", "cc-11111111-1111-4111-8111-1111111111a1", "cc"),
    ("agy-22222222-2222-4222-8222-2222222222a0", "agy-22222222-2222-4222-8222-2222222222a1", "agy"),
    ("ses_retired", "ses_current", "ses"),
])
def test_handover_uses_the_real_answered_room_holds_envelope(old_id, new_id, prefix):
    old = close_card(old_id, lifetime_class="conductor", program=P, role="conductor",
                     process_state="none" if prefix == "ses" else "alive")
    old["work"].update(running=1, recovery=True, native_idle=False)
    old["settled_since"] = None
    new = close_card(new_id, lifetime_class="conductor", program=P, role="conductor")
    new["settled_since"] = None
    store, meta, close, door = closer([old, new], programs=[{"handle": P, "kind": "full"}],
        tenures=[{"program": P, "number": 1, "session": old_id, "state": "closed"},
                 {"program": P, "number": 2, "session": new_id, "state": "open"}])
    answer = close.read_holds(f"program:{P}", session=old_id, index_only=True)
    assert answer["ok"] is True and answer["data"]["ok"] is False
    assert answer["data"]["ended_reason"] == "handed_over"
    step(close)
    rows = for_session(store, old_id)
    assert rows and rows[0]["mode"] == "handover"
    assert rows[0]["state"] == ("released" if prefix == "ses" else "terminating")
    assert not for_session(store, new_id)


@pytest.mark.parametrize(("held", "reason", "error"), [
    (None, None, None), (False, "not_holder", None), (False, "unheld", None),
    (False, "not_live", None), (False, "handed_over", {"code": "unknown_coverage"}),
])
def test_unanswered_or_nonretirement_hold_envelopes_do_not_admit(held, reason, error):
    card = close_card("agy-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", lifetime_class="conductor", program=P, role="conductor")
    card["work"]["running"] = 1
    store, meta, close, door = closer([card])
    close.read_holds = lambda *a, **kw: {"ok": True, "error": error, "data": {"ok": held, "ended_reason": reason}}
    step(close)
    assert not door.calls and not for_session(store, card["id"])


def test_opencode_none_is_not_retirement_and_active_handoff_is_protected():
    card = close_card("ses_handoff", process_state="none", lifetime_class="conductor", program=P)
    card["turn"]["state"], card["episode"]["state"] = "in_progress", "open"
    card["work"]["native_idle"] = False
    store, meta, close, door = closer([card])
    close.read_holds = lambda *a, **kw: {"ok": True, "data": {"ok": False, "ended_reason": "handed_over"}}
    step(close)
    assert not for_session(store, card["id"]) and not door.calls
    card["work"]["tasks"] = [{"id": "shell", "command": "bash oc_self_resume.sh"}]
    replace_card(store, card)
    step(close, T0 + 29)
    assert not door.calls
    step(close, T0 + 30)
    assert for_session(store, card["id"])[0]["state"] == "released"


@pytest.mark.parametrize("pending_inputs", [0, 1])
def test_opencode_active_card_can_use_a_native_only_self_shell_drain_witness(pending_inputs):
    class Probe(Actuator):
        def __init__(self):
            super().__init__()
            self.probes = []
        def begin_retirement_witness(self, sid):
            future = Future()
            self.probes.append(future)
            return future
    card = close_card("ses_native_drain", process_state="none", lifetime_class="conductor", program=P)
    card["turn"]["state"], card["episode"]["state"] = "in_progress", "open"
    # This is the active OpenCode writer's real coarse shape, not a fabricated alive-process card.
    card["work"].update(coverage="unknown", native_idle=False, tasks=[], pending_inputs=0)
    store, meta, close, door = closer([card], actuator=Probe())
    close.read_holds = lambda *a, **kw: {"ok": True, "data": {"ok": False, "ended_reason": "handed_over"}}
    step(close)
    step(close, T0 + 30)
    assert not door.calls and len(door.probes) == 1
    door.probes[0].set_result({"ok": True, "only_self_shell": True, "pending_inputs": pending_inputs})
    step(close, T0 + 35)
    rows = for_session(store, card["id"])
    assert bool(rows) is (pending_inputs == 0)
    if rows:
        assert rows[0]["state"] == "released"


def test_async_pending_admissions_are_transport_pacing_not_persisted_slots():
    class Deferred(Actuator):
        def __init__(self):
            super().__init__()
            self.futures = []
        def begin_close(self, sid, **params):
            future = Future()
            self.futures.append((sid, params, future))
            return future
    door = Deferred()
    ids = [f"cc-b0b0b0b0-b0b0-40b0-80b0-{n:012d}" for n in range(6)]
    store, meta, close, _ = closer([close_card(sid) for sid in ids], actuator=door)
    for sid in ids:
        admit(close, sid)
    step(close)
    assert len(door.futures) == 4 and health_summary(store)["closes_in_flight"]["claude"] == 0
    assert all(for_session(store, sid)[0]["state"] == "admitted" for sid in ids)
    for sid, params, future in door.futures:
        future.set_result({"status": "admitted", "generation": 1, "close_id": params["close_id"]})
    step(close, T0 + 5)
    assert health_summary(store)["closes_in_flight"]["claude"] == 4 and len(door.futures) == 4


@pytest.mark.parametrize("status", ["admitted", "already_closing"])
@pytest.mark.parametrize("published_closing", [False, True])
@pytest.mark.parametrize("requested_at", [None, T0 - 1])
def test_prior_preemption_never_discards_a_readmitted_async_close_receipt(status, published_closing, requested_at):
    """An unsettled explicit close cannot hide a lost receipt by automatic readmission in Step C."""
    class Deferred(Actuator):
        def __init__(self):
            super().__init__()
            self.futures = []
        def begin_close(self, sid, **params):
            self.calls.append((sid, params))
            future = Future()
            self.futures.append(future)
            return future
    card = close_card("cc-cccccccc-cccc-4ccc-8ccc-cccccccccccc")
    card["settled_since"] = None
    store, meta, close, door = closer([card], actuator=Deferred())
    row = admit(close, card["id"])
    close._response(row, {"status": "preempted", "code": "close_preempted:held"}, T0)
    card["close"] = {"state": "none", "generation": 1, "close_id": row["close_id"],
                     "requested_at": requested_at, "preempted": "close_preempted:held"}
    admit(close, card["id"], now=T0 + 1)
    step(close, T0 + 1)  # Launch the new request before the old card is published.
    assert len(door.calls) == 1 and len(close._pending) == 1
    if published_closing:
        current = copy.deepcopy(card)
        current["close"] = {"state": "closing", "generation": 1, "close_id": row["close_id"],
                            "requested_at": T0 + 1}
        replace_card(store, current)
        step(close, T0 + 2)
        assert for_session(store, card["id"])[0]["state"] == "terminating"
    replace_card(store, card)
    key = (card["id"], 1)
    future = close._pending[key]
    step(close, T0 + 3)
    assert close._pending.get(key) is future and not future.done()
    assert for_session(store, card["id"])[0]["state"] == ("terminating" if published_closing else "admitted")
    future.set_result({"status": status, "generation": 1, "close_id": row["close_id"]})
    step(close, T0 + 4)
    assert for_session(store, card["id"])[0]["state"] == "terminating"
    assert close._pending == {} and len(door.calls) == 1
    step(close, T0 + 5)  # The same stale card must remain harmless after consuming the receipt.
    assert for_session(store, card["id"])[0]["state"] == "terminating"
    assert len(door.calls) == 1


@pytest.mark.parametrize("retry_mode", ["force", "operator", "handover", "automatic"])
@pytest.mark.parametrize("occupied", [0, 4])
@pytest.mark.parametrize(("requested_at", "readmitted_at"), [
    pytest.param(None, T0 + 10.0, id="missing"),
    pytest.param(T0 + .1, T0 + 10.0, id="stale"),
    pytest.param("not numeric", T0 + 10.0, id="nonnumeric"),
    pytest.param(True, 0.0, id="boolean true"),
    pytest.param(False, 0.0, id="boolean false"),
])
def test_stale_closing_card_cannot_promote_or_strand_a_readmitted_close(
        retry_mode, occupied, requested_at, readmitted_at):
    """Step A must not manufacture a slot; Step D may dispatch once capacity actually exists."""
    from engine.meta.closes import _cas
    card = close_card("cc-dddddddd-dddd-4ddd-8ddd-dddddddddddd")
    card["settled_since"] = None
    busy = [close_card(f"cc-c0c0c0c0-c0c0-40c0-80c0-{n:012d}") for n in range(occupied)]
    for other in busy:
        other["settled_since"] = None
    store, meta, close, door = closer([card, *busy])
    first_at = readmitted_at - 10
    first = admit(close, card["id"], now=first_at)
    card["close"] = {"state": "closing", "generation": 1, "close_id": first["close_id"],
                     "requested_at": first_at + .1}
    replace_card(store, card)
    # A fresh first-attempt publication still reconstructs a genuine active close.
    first = close._reconcile(first, meta._coverage(), first_at + 1)
    assert first["state"] == "terminating" and first["terminate_started_at"] == first_at + 1
    assert door.calls == []
    cancelled = close._response(first, {"status": "preempted", "code": "close_preempted:held"}, first_at + 2)
    assert cancelled["state"] == "cancelled"
    for other in busy:
        _cas(store, admit(close, other["id"], now=readmitted_at),
             state="terminating", terminate_started_at=readmitted_at)
    retry = admit(close, card["id"], mode=retry_mode, dispatch=False, now=readmitted_at)
    assert retry["state"] == "admitted" and retry["terminate_started_at"] is None
    card["close"]["requested_at"] = requested_at
    replace_card(store, card)
    retry = close._reconcile(retry, meta._coverage(), readmitted_at + 1)
    assert retry["state"] == "admitted", (retry, door.calls)
    assert retry["terminate_started_at"] is None and door.calls == []
    assert health_summary(store)["closes_in_flight"]["claude"] == occupied
    if occupied:
        for offset in (2, 3):
            report = step(close, readmitted_at + offset)
            [queued] = for_session(store, card["id"])
            assert queued["state"] == "admitted" and queued["mode"] == retry_mode
            assert queued["admitted_at"] == readmitted_at and queued["terminate_started_at"] is None
            assert report["dispatched"] == 0 and door.calls == []
            assert health_summary(store)["closes_in_flight"]["claude"] == 4
        free = busy[0]
        free["process"].update(state="absent", absence_proved=True)
        free["release"] = {"generation": 1, "outstanding": [], "released_at": readmitted_at + 4}
        replace_card(store, free)
    # With zero occupied slots this is the first Step D pass, not a suppressed transport.
    report = step(close, readmitted_at + 4)
    [dispatched] = for_session(store, card["id"])
    assert report["dispatched"] == 1 and len(door.calls) == 1
    assert door.calls[0][0] == card["id"] and door.calls[0][1]["mode"] == retry_mode
    assert dispatched["state"] == "terminating" and dispatched["terminate_started_at"] == readmitted_at + 4
    assert health_summary(store)["closes_in_flight"]["claude"] == (4 if occupied else 1)
    card["close"]["requested_at"] = readmitted_at + 4
    replace_card(store, card)
    step(close, readmitted_at + 5)
    assert for_session(store, card["id"])[0]["state"] == "terminating" and len(door.calls) == 1
    card["process"].update(state="absent", absence_proved=True)
    card["release"] = {"generation": 1, "outstanding": [], "released_at": readmitted_at + 6}
    replace_card(store, card)
    step(close, readmitted_at + 6)
    step(close, readmitted_at + 75)
    [released] = for_session(store, card["id"])
    assert released["state"] == "released" and released["stuck_since"] is None
    assert released["last_error"] is None and len(door.calls) == 1


def test_close_queries_never_ensure_or_write_even_before_the_schema(tmp_path):
    from engine.meta import closes
    path = tmp_path / FILE_NAME
    with Store.open(path):
        pass
    with Store.reader(path) as reader:
        statements = []
        reader.db.set_trace_callback(statements.append)
        room = Room.over(reader, clock=lambda: T0)
        assert room.closes()["items"] == []
        assert closes.for_session(reader, "cc-eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee") == []
        assert closes.health_summary(reader)["closes_in_flight"] == {"claude": 0, "neon": 0, "opencode": 0}
        assert not any(s.lstrip().upper().startswith(("BEGIN", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE"))
                       for s in statements)


def test_absence_never_guesses_empty_release_or_release_timestamp():
    card = close_card("agy-ffffffff-ffff-4fff-8fff-ffffffffffff", owner_gone=True)
    # Deliberately outside the strict pre-W1-G empty-resource proof.
    card["process"]["unreleased_generations"] = 1
    store, meta, close, door = closer([card])
    admit(close, card["id"])
    step(close, T0 + 400)
    row = for_session(store, card["id"])[0]
    assert row["absence_proved"] == 1 and row["state"] == "process_absent"
    assert row["last_error"] == "witness_missing"
    card["release"] = {"generation": 1, "outstanding": [], "released_at": None}
    replace_card(store, card)
    step(close, T0 + 405)
    assert for_session(store, card["id"])[0]["state"] == "process_absent"
    card["release"]["released_at"] = T0 + 410
    replace_card(store, card)
    step(close, T0 + 415)
    assert for_session(store, card["id"])[0]["state"] == "released"


def test_collection_blocked_has_its_bound_and_clears_without_a_work_stall():
    from engine.seats.watch import indexed
    card = close_card("cc-60606060-6060-4060-8060-606060606060")
    card["work"]["advisories"] = ["background_level_unknown"]
    store, meta, close, door = closer([card])
    step(close)
    assert not [r for r in indexed(store) if r["item"]["reason"].get("code") == "collection_blocked"]
    step(close, T0 + sc.GRACE["job"])
    blocked = [r for r in indexed(store) if r["item"]["reason"].get("code") == "collection_blocked"
               and r["item"]["reason"].get("subtype") == "advisory"]
    assert len(blocked) == 1 and blocked[0]["cleared_at"] is None
    assert blocked[0]["item"]["detail"]["advisory_detail"] == ["background_level_unknown"]
    card["work"]["advisories"] = []
    replace_card(store, card)
    step(close, T0 + sc.GRACE["job"] + 5)
    blocked = [r for r in indexed(store) if r["item"]["reason"].get("code") == "collection_blocked"
               and r["item"]["reason"].get("subtype") == "advisory"]
    assert not blocked
    import json
    retained = [json.loads(r["body"]) for r in store.read("SELECT body FROM seats_items WHERE role='watch'")]
    assert any(r["item"]["reason"].get("code") == "collection_blocked"
               and r["item"]["reason"].get("subtype") == "advisory"
               and r["cleared_at"] is not None for r in retained)
    assert all(r["item"]["reason"].get("code") != "stalled" for r in indexed(store))


def test_close_page_cursors_do_not_hide_old_generations_or_starve_reconciliation():
    from engine.meta import closes
    cards = [close_card(f"cc-d0d0d0d0-d0d0-40d0-80d0-{n:012d}", lifetime_class="standing") for n in range(70)]
    store, meta, close, door = closer(cards)
    door.responses = {card["id"]: {"status": "host_unreachable"} for card in cards}
    for card in cards:
        admit(close, card["id"])
    step(close)
    step(close, T0 + 5)
    assert all(for_session(store, card["id"])[0]["last_witness_at"] is not None for card in cards)
    read, cursor = [], None
    while True:
        page, more, cursor = closes.list(store, limit=13, cursor=cursor)
        read.extend(r["close_id"] for r in page)
        if not more:
            break
    assert len(read) == len(set(read)) == 70


# G5 deliberately uses real sockets and the actual R1/R2 owners. Only native fault
# boundaries (a held durability fence, a descriptor failure, a process signal) are
# injected. No substitute may_close, card_close_mode, Close or host RPC result.
def host_card(host, session):
    from claude_headless.catalog.cards import derive
    from engine.meta import _claude_row
    record = host.store.get("sessions", session.sid) if session.sid not in host.sessions else session.record
    resident = session.sid in host.sessions
    # Pin an explicitly current snapshot at the same boundary as the Catalog's flat
    # answered rows; exercise its real derive, card adapter and Meta mapping too.
    columns, body = derive(record, (resident, T0 - 20000, False, None))
    snapshot = {**body, **columns, "version": 1, "record_rowid": 1, "session_rowid": 1}
    return _claude_row(snapshot)["facts"]["card1"]


@asynccontextmanager
async def joined(host, monkeypatch, cards, *, programs=(), tenures=(), existing_store=None):
    from engine.door import Door
    from claude_headless.collector import BOOT_ID
    monkeypatch.setenv("OC_ENGINE_SENDS", "on")
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(host.socket_path))
    store = existing_store or make_meta_store(sessions=cards, programs=programs, tenures=tenures)
    meta = Meta(store, feeds={}, clock=lambda: T0)
    door = Door(store)
    close = Close(store, meta=meta, door=door, clock=lambda: T0)
    close.boot_id, close.monotonic = BOOT_ID, time.monotonic
    meta._closes = close
    room = Room.over(store, meta=meta, door=door, clock=lambda: T0)
    close.read_holds = room.holds
    try:
        yield store, meta, close, door, room
    finally:
        if door._lifecycle_pool is not None:
            await asyncio.to_thread(door._lifecycle_pool.shutdown, wait=True)
        store.close()


async def joined_pass(host, close, *, now=T0):
    health = await host.dispatch({"method": "health"})
    return close.step(now=now, host_health=health)


async def settle_transport(host, close, *, now=T0):
    await until(lambda: all(future.done() for future in close._pending.values()))
    await joined_pass(host, close, now=now)


def mature(session):
    """Supply the stand-in's background-level witness and an old monotonic settlement clock."""
    session.record["background_level_known"] = True
    session.record["settled_since"] = time.monotonic() - 20000
    card = host_card(session.host, session)
    from claude_headless.collector import BOOT_ID
    gate = sc.may_close(card, mode="automatic", now_mono=time.monotonic(), boot_id=BOOT_ID)
    assert gate["ok"] or gate["code"] == "work_unknown", (gate, card)


def release_fault_cards():
    """Injected old-generation resource faults, not actuator responses or substitute close policies."""
    cards = [close_card(f"agy-e0e0e0e0-e0e0-40e0-80e0-{n:012d}", owner_gone=True) for n in range(5)]
    for card in cards:
        card["release"] = {"generation": 1, "outstanding": ["syncer_watch"], "released_at": None}
        card["exited_at"] = T0 - 301
    return cards


@pytest.mark.parametrize("fault", [None, "release_stuck", "close_stuck"])
def test_joined_room_close_real_claude_socket_and_group_watch_release(tmp_path, monkeypatch, mode, fault):
    mode("group")
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "joined close")
            mature(session)
            faults = release_fault_cards() if fault == "release_stuck" else (
                [close_card(f"cc-f0f0f0f0-f0f0-40f0-80f0-{n:012d}") for n in range(4)] if fault == "close_stuck" else [])
            retirements = []
            original = host.syncer.release_session_watches
            def observed(sid, generation, **kwargs):
                answer = original(sid, generation, **kwargs)
                retirements.append((sid, generation, kwargs["timeout_s"], answer))
                return answer
            monkeypatch.setattr(host.syncer, "release_session_watches", observed)
            async with joined(host, monkeypatch, [*faults, host_card(host, session)]) as (store, meta, close, door, room):
                from engine.meta.closes import _cas
                for old in faults:
                    row = admit(close, old["id"])
                    if fault == "close_stuck":
                        _cas(store, row, state="terminating", terminate_started_at=T0)
                if fault is None:
                    answer = await asyncio.to_thread(room.close, session.record["execution_id"],
                                                     mode="operator", why="joined socket proof")
                    assert answer["ok"] and answer["data"]["state"] in ("terminating", "process_absent", "released")
                else:
                    await joined_pass(host, close, now=T0 + 60)
                    await settle_transport(host, close, now=T0 + 60)
                    assert all(for_session(store, old["id"])[0]["state"] == fault for old in faults)
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 65)
                [row] = room.closes(session=session.record["execution_id"])["items"]
                assert row["state"] == "released" and row["absence_proved"] == 1
                assert row["release_outstanding"] == [] and row["released_at"] is not None
                assert any(sid == session.sid and generation == session.generation and budget == .05
                           and result["remaining"] == 0 for sid, generation, budget, result in retirements)
                assert not host.releasing
                assert room.health()["data"]["closes"]["closes_in_flight"] == {
                    "claude": 0, "neon": 0, "opencode": 0}
                if fault:
                    assert_joined_health(host, room, monkeypatch, stuck=4 if fault == "close_stuck" else 0,
                                         releases=5 if fault == "release_stuck" else 0)
    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["admitted", "unpublished_exit", "process_absent"])
def test_joined_real_host_and_engine_restart_reconcile_without_replaying_native_close(
        tmp_path, monkeypatch, mode, phase):
    """Restart both actual owners across an engine/host publication gap or a retained resource fault."""
    mode("group")
    async def scenario():
        from test_claude_syncer_group import seen
        path = tmp_path / FILE_NAME
        restore_readers = None
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "restart boundary")
            mature(session)
            card = host_card(host, session)
            async with joined(host, monkeypatch, [card]) as (store, meta, close, door, room):
                if phase == "admitted":
                    admit(close, card["id"])
                else:
                    if phase == "process_absent":
                        restore_readers = session.process.close_readers
                        def held_readers():
                            raise OSError("injected retained reader descriptor")
                        monkeypatch.setattr(session.process, "close_readers", held_readers)
                    answer = await asyncio.to_thread(room.close, card["id"], mode="operator",
                                                     why="restart boundary")
                    assert answer["ok"] and answer["data"]["state"] == "terminating"
                    await until(lambda: session.sid not in host.sessions and session.record["owner"] == "gone")
                    if phase == "process_absent":
                        await until(lambda: session.record["release"]["outstanding"] == ["readers"])
                        replace_card(store, host_card(host, session))
                        await joined_pass(host, close, now=time.time())
                        row = for_session(store, card["id"])[0]
                        assert row["state"] == "process_absent" and row["absence_proved"] == 1
                        assert session.record["release"]["outstanding"] == ["readers"]
                store.backup(path)
        if restore_readers is not None:
            monkeypatch.setattr(session.process, "close_readers", restore_readers)
            restore_readers()
        before = [frame for frame in seen(session)
                  if (frame.get("request") or {}).get("subtype") == "end_session"]
        async with hosted(tmp_path) as restarted:
            await until(lambda: restarted.store.get("sessions", session.sid).get("release", {}).get("released_at")
                        is not None)
            async with joined(restarted, monkeypatch, [], existing_store=Store.open(path)
                              ) as (store, meta, close, door, room):
                replace_card(store, host_card(restarted, session))
                await joined_pass(restarted, close, now=time.time() + 5)
                [row] = for_session(store, card["id"])
                assert row["state"] == "released" and row["absence_proved"] == 1
                assert row["close_id"] == f"close:{card['id']}:{session.generation}"
                assert row["release_outstanding"] == [] and not close._pending
                after = [frame for frame in seen(session)
                         if (frame.get("request") or {}).get("subtype") == "end_session"]
                assert after == before
    asyncio.run(scenario())


# The peer uses the actual FIFO/files and inherited owner lock. It acknowledges
# end_session/session/close but deliberately stays alive, and records real SIGTERM.
CLOSE_PEER = r'''
import json, os, pathlib, signal, sys
root = pathlib.Path(sys.argv[1])
def emit(frame):
    print(json.dumps(frame), flush=True)
def term(sig, frame):
    with (root / "signals.jsonl").open("a") as out:
        out.write(json.dumps(sig) + "\n")
signal.signal(signal.SIGTERM, term)
(root / "peer_ready").touch()
for line in sys.stdin:
    frame = json.loads(line)
    with (root / "seen.jsonl").open("a") as out:
        out.write(json.dumps(frame) + "\n")
    if frame.get("jsonrpc"):
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
    elif frame["type"] == "control_request":
        subtype = frame["request"]["subtype"]
        body = ({"account": {"subscriptionType": "Claude Max"}, "session_state": "idle"}
                if subtype == "initialize" else
                {"applied": {"model": "claude-haiku-5-5", "effort": "low"},
                 "effective": {"effortLevel": "low"}} if subtype == "get_settings" else {})
        emit({"type": "control_response", "response": {
            "subtype": "success", "request_id": frame["request_id"], "response": body}})
        if subtype == "initialize":
            emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})
    elif frame["type"] == "user":
        mid = frame["uuid"]
        emit({"type": "user", "uuid": mid, "isReplay": True, "message": frame["message"]})
        emit({"type": "result", "uuid": mid + "-result", "subtype": "success",
              "is_error": False, "terminal_reason": "completed", "user_message_uuid": mid,
              "user_message_uuids": [mid], "result_index": 0, "result": "done"})
        emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})
'''


def stubborn_builder(run_dir, **kwargs):
    """Reuse launch preparation, changing only the native peer's close/TERM behavior."""
    from test_claude_syncer_group import builder
    plan = builder(run_dir, **kwargs)
    plan["argv"] = [sys.executable, "-u", "-c", CLOSE_PEER, str(run_dir)]
    return plan


@asynccontextmanager
async def stubborn_host(root):
    """Own and reap the exact inert peer even when a negative-control assertion fails."""
    async with hosted(root) as host:
        host.launch_builder = stubborn_builder
        try:
            yield host
        finally:
            owners = [host, host.antigravity]
            for owner in owners:
                for session in list(owner.sessions.values()):
                    if session.process is not None and session.process.returncode is None:
                        os.kill(session.process.pid, signal.SIGKILL)
                        await asyncio.wait_for(session.process.wait(), 2)
                tasks = list(getattr(owner, "close_tasks", {}).values())
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def detach_live_generation(owner, session):
    """Simulate host loss: cancel local observers and close local fds without any native effect or exit."""
    from claude_headless.host import witness
    tasks = [*session.tasks, *getattr(session, "control_tasks", ()),
             *getattr(session, "prompt_tasks", {}).values(), *getattr(owner, "close_tasks", {}).values()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    effect = getattr(session, "_close_effect", None)
    if effect is not None and not effect.done():
        effect.cancel()
    host = getattr(owner, "host", owner)
    if host.syncer is not None:
        result = host.syncer.release_session_watches(
            session.sid, session.record["generation"],
            reader_ids={id(session.process.stdout), id(session.process.stderr)}, timeout_s=.5)
        assert result["remaining"] == 0
    process = session.process
    process.stdin.close()
    process.close_readers()
    if process.pidfd is not None:
        process.loop.remove_reader(process.pidfd)
        os.close(process.pidfd)
        process.pidfd = None
    if session.lock_fd is not None:
        os.close(session.lock_fd)
        session.lock_fd = None
    owner.sessions.pop(session.sid)
    assert process.returncode is None and witness(process.pid) == session.record["process_witness"]


@pytest.mark.parametrize("eof_written", [False, True], ids=["pre_stdin_closed", "post_stdin_closed"])
def test_joined_live_claude_terminating_restart_preserves_exact_eof(tmp_path, monkeypatch, mode, eof_written):
    """Both owners restart while the actual child is alive, not after an unpublished natural exit."""
    from claude_headless import close_task
    from claude_headless.host import witness
    from test_claude_syncer_group import seen
    from test_host_close_protocol import request
    mode("group")
    monkeypatch.setattr(close_task, "RPC_S", .15)
    monkeypatch.setattr(close_task, "TERM_S", .15)
    monkeypatch.setattr(close_task, "KILL_S", .5)
    async def scenario():
        path = tmp_path / FILE_NAME
        async with stubborn_host(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "live restart boundary")
            mature(session)
            card = host_card(host, session)
            async with joined(host, monkeypatch, [card]) as (store, meta, close, door, room):
                admit(close, card["id"], now=time.time())
                entered, leave = asyncio.Event(), asyncio.Event()
                original_fence, original_wait = host.syncer.durable, close_task._wait_exit
                async def held_fence(*args, **kwargs):
                    if (not eof_written and kwargs.get("session") is session
                            and session.record.get("close", {}).get("close_id")):
                        entered.set()
                        await leave.wait()
                    return await original_fence(*args, **kwargs)
                async def held_wait(owner, value, seconds):
                    if eof_written and value is session:
                        entered.set()
                        await leave.wait()
                    return await original_wait(owner, value, seconds)
                monkeypatch.setattr(host.syncer, "durable", held_fence)
                monkeypatch.setattr(close_task, "_wait_exit", held_wait)
                asked = asyncio.create_task(host.close_session(**request(session.record)))
                await asyncio.wait_for(entered.wait(), 3)
                assert session.input_ended.is_set() is eof_written
                assert (stdin_closed_generation(host.store, session.sid) == session.generation) is eof_written
                assert set(host.close_tasks) == {(session.sid, session.generation)}
                replace_card(store, host_card(host, session))
                await joined_pass(host, close)
                assert for_session(store, card["id"])[0]["state"] == "terminating"
                store.backup(path)
                asked.cancel()
                await asyncio.gather(asked, return_exceptions=True)
                await detach_live_generation(host, session)
                monkeypatch.setattr(host.syncer, "durable", original_fence)
                monkeypatch.setattr(close_task, "_wait_exit", original_wait)
        assert witness(session.process.pid) == session.record["process_witness"]
        before = [frame for frame in seen(session) if (frame.get("request") or {}).get("subtype") == "end_session"]
        assert len(before) == int(eof_written)
        async with stubborn_host(tmp_path) as restarted:
            active = restarted.sessions[session.sid]
            assert active.process.pid == session.process.pid and active.generation == session.generation
            assert active.process.returncode is None
            assert set(restarted.close_tasks) == {(active.sid, active.generation)}
            retained = restarted.close_tasks[(active.sid, active.generation)]
            assert close_task.start(restarted, active) is retained
            assert active.input_ended.is_set() if eof_written else not active.input_ended.is_set() or (
                active.record["close"].get("effect_started") is True)
            await asyncio.wait_for(asyncio.shield(retained), 5)
            assert active.process.returncode == -signal.SIGKILL
            async with joined(restarted, monkeypatch, [], existing_store=Store.open(path)
                              ) as (store, meta, close, door, room):
                replace_card(store, host_card(restarted, active))
                await joined_pass(restarted, close, now=T0 + 5)
                [row] = for_session(store, card["id"])
                assert row["state"] == "released" and row["release_outstanding"] == []
                assert not close._pending
            ends = [frame for frame in seen(active) if (frame.get("request") or {}).get("subtype") == "end_session"]
            assert len(ends) == 1
            assert stdin_closed_generation(restarted.store, active.sid) == active.generation
            assert not restarted.close_tasks and not restarted.releasing
        session.process.popen.returncode = -signal.SIGKILL
    asyncio.run(scenario())


@pytest.mark.parametrize("blocker", ["hold", "activity"])
def test_joined_live_post_eof_blocker_cannot_cancel_escalation(tmp_path, monkeypatch, mode, blocker):
    from claude_headless import close_task
    mode("group")
    monkeypatch.setattr(close_task, "RPC_S", .15)
    monkeypatch.setattr(close_task, "TERM_S", .15)
    monkeypatch.setattr(close_task, "KILL_S", .5)
    async def scenario():
        async with stubborn_host(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "post-effect boundary")
            mature(session)
            original = close_task._wait_exit
            entered, leave = asyncio.Event(), asyncio.Event()
            async def held_wait(owner, value, seconds):
                if value is session and seconds == close_task.RPC_S and not entered.is_set():
                    entered.set()
                    await leave.wait()
                return await original(owner, value, seconds)
            monkeypatch.setattr(close_task, "_wait_exit", held_wait)
            async with joined(host, monkeypatch, [host_card(host, session)]) as (store, meta, close, door, room):
                await joined_pass(host, close)
                await asyncio.wait_for(entered.wait(), 3)
                await settle_transport(host, close)
                assert session.input_ended.is_set() and session.record["close"]["effect_started"]
                if blocker == "hold":
                    await host.hold({"execution_id": session.record["execution_id"], "class": "stays",
                                     "ref": "post-effect hold", "decider": decider("dan", "fixture")})
                else:
                    session.record["last_activity_at"] = time.time()
                    session.record["settled_since"] = None
                    session.update()
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 1)
                assert for_session(store, session.record["execution_id"])[0]["state"] == "terminating"
                leave.set()
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                assert session.process.returncode == -signal.SIGKILL
                assert not session.record["close"].get("preempted")
                assert json.loads((Path(session.record["run_dir"]) / "signals.jsonl").read_text()) == signal.SIGTERM
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 5)
                assert for_session(store, session.record["execution_id"])[0]["state"] == "released"
    asyncio.run(scenario())


def test_joined_live_neon_restart_after_close_rpc_finishes_escalation(tmp_path, monkeypatch, mode):
    """A real ACP channel process survives the host gap; reconstruction clears settlement, not close intent."""
    from claude_headless import channels, close_task
    from claude_headless.antigravity import Native, owner_evidence
    from claude_headless.card_writer import neon_card
    from claude_headless.collector import BOOT_ID
    from claude_headless.host import owner_lock, witness
    from test_agy_feed import execution
    from test_claude_syncer_group import lines
    mode("group")
    monkeypatch.setattr(close_task, "TERM_S", .15)
    monkeypatch.setattr(close_task, "KILL_S", .5)
    async def scenario():
        path = tmp_path / FILE_NAME
        async with stubborn_host(tmp_path) as host:
            runtime = host.antigravity
            run = host.root / "native" / "neon peer"
            run.mkdir(parents=True)
            fd = owner_lock(run / "owner.lock")
            process = channels.spawn([sys.executable, "-u", "-c", CLOSE_PEER, str(run)],
                                     run_dir=run, cwd=tmp_path, env=dict(os.environ), lock_fd=fd)
            record = execution(
                run_dir=str(run), pid=process.pid, process_witness=process.proof, channels=1,
                channel_identity=process.channel_identity, acp_offsets={"stdout": 0, "stderr": 0},
                labels={"kind": "seat"}, schedule_scan={"requests": {}, "prefix_through": -1},
                schedule_denied=[], turned_generation=1,
                settled_since={"mono": time.monotonic() - 20000, "boot_id": BOOT_ID})
            record["owner_evidence"] = owner_evidence(record)
            host.store.agy_put("execution", record["host_uuid"], record)
            session = Native(runtime, record, None, fd)
            session.process, session.on_channels = process, True
            runtime.sessions[session.sid] = session
            await session.start_io()
            await until(lambda: (run / "peer_ready").exists())
            gate = close_task.close_gate(session, "automatic")
            assert gate["ok"], (gate, neon_card(record, source=session.transcript.source()))
            entered, leave = asyncio.Event(), asyncio.Event()
            original = close_task._close_rpc
            async def held_rpc(value):
                result = await original(value)
                if value is session:
                    entered.set()
                    await leave.wait()
                return result
            monkeypatch.setattr(close_task, "_close_rpc", held_rpc)
            async with joined(host, monkeypatch, [neon_card(record, source=session.transcript.source())]
                              ) as (store, meta, close, door, room):
                report = await joined_pass(host, close)
                assert report["admitted"] == 1 and report["dispatched"] == 1, (
                    report, room.session(record["execution_id"], index_only=True), session.record)
                await asyncio.wait_for(entered.wait(), 3)
                await settle_transport(host, close)
                assert record["close"]["effect_started"] and process.returncode is None
                assert for_session(store, record["execution_id"])[0]["state"] == "terminating"
                store.backup(path)
                await detach_live_generation(runtime, session)
                monkeypatch.setattr(close_task, "_close_rpc", original)
        assert witness(process.pid) == record["process_witness"]
        with (run / "stdout.bin").open("ab") as output:
            output.write(b"\n")  # Native bytes across the gap invalidate any saved settlement frontier.
        async with stubborn_host(tmp_path) as restarted:
            active = restarted.antigravity.sessions[session.sid]
            assert active.process.pid == process.pid and active.record["settled_since"] is None
            assert active.record["close"]["effect_started"] and not active.record["close"].get("preempted")
            task = restarted.antigravity.close_tasks[(active.sid, active.record["generation"])]
            await asyncio.wait_for(asyncio.shield(task), 5)
            assert active.process.returncode == -signal.SIGKILL
            assert not active.record["close"].get("preempted")
            assert [frame["method"] for frame in lines(run / "seen.jsonl")] == ["session/close"]
            assert lines(run / "signals.jsonl") == [signal.SIGTERM]
            assert not restarted.store.db.execute(
                "SELECT 1 FROM agy_events WHERE host_uuid=? AND kind='close_task_failed'", (active.sid,)).fetchone()
            async with joined(restarted, monkeypatch, [], existing_store=Store.open(path)
                              ) as (store, meta, close, door, room):
                replace_card(store, neon_card(active.record, source=active.transcript.source()))
                await joined_pass(restarted, close, now=T0 + 5)
                assert for_session(store, record["execution_id"])[0]["state"] == "released"
        process.popen.returncode = -signal.SIGKILL
    asyncio.run(scenario())


@pytest.mark.parametrize("effect,host_state,cancelled", [
    (False, "none", True), (False, "closing", False), (True, "none", False), (True, "closing", False),
])
def test_reconcile_accepts_only_pre_effect_nonclosing_preemption(effect, host_state, cancelled):
    from engine.meta.closes import _cas
    card = close_card("cc-20202020-2020-4020-8020-202020202020")
    store, meta, close, door = closer([card])
    row = _cas(store, admit(close, card["id"]), state="terminating", terminate_started_at=T0)
    card["close"] = {"state": host_state, "generation": 1, "close_id": row["close_id"],
                     "requested_at": T0, "preempted": "close_preempted:held", "effect_started": effect}
    replace_card(store, card)
    result = close._reconcile(row, meta._coverage(), T0 + 1)
    assert result["state"] == ("cancelled" if cancelled else "terminating")


@pytest.mark.parametrize("state", ["admitted", "terminating"])
@pytest.mark.parametrize("requested_at", [None, T0 - 1, T0, T0 + 1])
def test_reconcile_preemption_witness_must_belong_to_the_current_admission(state, requested_at):
    from engine.meta.closes import _cas
    card = close_card("cc-30303030-3030-4030-8030-303030303030")
    store, meta, close, door = closer([card])
    row = admit(close, card["id"])
    if state == "terminating":
        row = _cas(store, row, state=state, terminate_started_at=T0)
    card["close"] = {"state": "none", "generation": 1, "close_id": row["close_id"],
                     "requested_at": requested_at, "preempted": "close_preempted:held"}
    replace_card(store, card)
    result = close._reconcile(row, meta._coverage(), T0 + 2)
    fresh = requested_at is not None and requested_at >= T0
    assert result["state"] == ("cancelled" if fresh else state)
    if fresh:
        assert result["finished_by"] == "preempted" and result["last_error"] == "close_preempted:held"


@pytest.mark.parametrize("already_witnessed", [False, True])
def test_reconcile_absence_takes_precedence_over_even_a_fresh_preemption(already_witnessed):
    from engine.meta.closes import _cas
    card = close_card("cc-40404040-4040-4040-8040-404040404040")
    store, meta, close, door = closer([card])
    row = admit(close, card["id"])
    if already_witnessed:
        row = _cas(store, row, state="process_absent", absence_proved=1, process_absent_at=T0)
    card["close"] = {"state": "none", "generation": 1, "close_id": row["close_id"],
                     "requested_at": T0 + 1, "preempted": "close_preempted:held"}
    card["process"].update(state="absent", absence_proved=True)
    card["release"] = {"generation": 1, "outstanding": [], "released_at": T0 + 1}
    replace_card(store, card)
    result = close._reconcile(row, meta._coverage(), T0 + 2)
    assert result["state"] == "released" and result["absence_proved"] == 1
    assert result["last_error"] is None and result["finished_by"] != "preempted"


@pytest.mark.parametrize("unknown_work", [False, True])
def test_joined_cancelled_generation_reenters_automatic_close_after_new_turn(
        tmp_path, monkeypatch, mode, unknown_work):
    mode("group")
    async def scenario():
        from engine.seats.watch import indexed
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "first settled turn")
            mature(session)
            original = host.syncer.durable
            entered, leave = asyncio.Event(), asyncio.Event()
            async def fence(*args, **kwargs):
                if kwargs.get("session") is session and session.record.get("close", {}).get("close_id"):
                    entered.set()
                    await leave.wait()
                return await original(*args, **kwargs)
            monkeypatch.setattr(host.syncer, "durable", fence)
            async with joined(host, monkeypatch, [host_card(host, session)]) as (store, meta, close, door, room):
                generation = session.generation
                await joined_pass(host, close)
                await asyncio.wait_for(entered.wait(), 3)
                session.record["holds"] = [sc.hold("stays", "pre-effect hold", admitted_at=T0,
                                                   admitted_by=decider("dan", "fixture"))]
                leave.set()
                await until(lambda: session.record.get("close", {}).get("preempted") is not None)
                replace_card(store, host_card(host, session))
                await settle_transport(host, close)
                [cancelled] = for_session(store, session.record["execution_id"])
                assert cancelled["state"] == "cancelled" and cancelled["finished_by"] == "preempted"
                assert session.record["close"]["preempted"] == "close_preempted:held"
                monkeypatch.setattr(host.syncer, "durable", original)
                session.record["holds"] = []
                session.update()
                await send(session, "new live turn on the same generation")
                assert session.generation == generation and session.process.returncode is None
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 1)
                assert for_session(store, session.record["execution_id"])[0]["state"] == "cancelled"
                if unknown_work:
                    session.record["background_unsettled"] = True
                mature(session)
                current = host_card(host, session)
                grace = sc.GRACE[current["class"]]
                replace_card(store, current)
                await joined_pass(host, close, now=T0 + 2)
                if unknown_work:
                    await joined_pass(host, close, now=T0 + 2 + grace)
                    assert any(row["item"]["reason"].get("code") == "collection_blocked"
                               and row["item"]["reason"].get("subtype") == "work_unknown"
                               for row in indexed(store))
                    assert for_session(store, session.record["execution_id"])[0]["state"] == "cancelled"
                    session.record["background_unsettled"] = False
                    replace_card(store, host_card(host, session))
                    await joined_pass(host, close, now=T0 + 3 + grace)
                await settle_transport(host, close, now=T0 + 4 + grace)
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 5 + grace)
                [released] = for_session(store, session.record["execution_id"])
                assert released["generation"] == generation and released["mode"] == "automatic"
                assert released["state"] == "released" and released["version"] > cancelled["version"]
                assert not indexed(store)
    asyncio.run(scenario())


def test_cancelled_generation_keeps_its_zero_slot_seed_readback():
    from engine.meta.closes import _cas
    card = close_card("cc-50505050-5050-4050-8050-505050505050")
    card["episode"]["state"] = "none"
    card["work"]["advisories"] = ["background_level_unknown"]
    card["work_revision"] = 7
    store, meta, close, door = closer([card])
    _cas(store, admit(close, card["id"]), state="cancelled", finished_by="preempted")
    assert step(close)["seed_readbacks"] == 1
    assert door.seeds == [(card["id"], {"generation": 1})]
    assert for_session(store, card["id"])[0]["state"] == "cancelled"
    assert health_summary(store)["closes_in_flight"]["claude"] == 0


def test_close_admission_rpc_holds_no_store_transaction_or_global_write_lock(tmp_path):
    """A blocked native RPC must not lock an independent engine writer out for its patience budget."""
    path = tmp_path / FILE_NAME
    memory, meta, close, door = closer([close_card("cc-10101010-1010-4010-8010-101010101010")])
    memory.backup(path)
    memory.close()
    entered, release = threading.Event(), threading.Event()
    outcomes, failures = [], []
    with Store.open(path) as store:
        store, meta, close, door = closer(store=store)
        def blocked(sid, params):
            assert not store.db.in_transaction
            entered.set()
            assert release.wait(5), "The independent writer did not release the RPC"
            return {"status": "admitted", "close_id": params["close_id"], "generation": params["generation"]}
        door.before_close = blocked
        def command():
            try:
                outcomes.append(admit(close, "cc-10101010-1010-4010-8010-101010101010", dispatch=True))
            except Exception as error:
                failures.append(error)
                entered.set()
        worker = threading.Thread(target=command)
        worker.start()
        try:
            assert entered.wait(3)
            with Store.open(path) as independent, patience(1.0):
                with independent.write("meta") as tx:
                    index.set_cursor(tx, "independent writer", "completed during RPC", now=T0)
            assert worker.is_alive() and not outcomes and not failures
        finally:
            release.set()
            worker.join(timeout=5)
        assert not worker.is_alive() and not failures
        assert outcomes[0]["state"] == "terminating"
        assert health_summary(store)["closes_in_flight"]["claude"] == 1


def test_joined_real_resume_preserves_old_release_without_closing_the_successor(tmp_path, monkeypatch, mode):
    mode("group")
    async def scenario():
        from claude_headless import close_task
        async with hosted(tmp_path) as host:
            old = await launch(host, tmp_path)
            await send(old, "generation one")
            restore = old.process.close_readers
            def held_readers():
                raise OSError("injected generation one descriptor fault")
            monkeypatch.setattr(old.process, "close_readers", held_readers)
            try:
                async with joined(host, monkeypatch, [host_card(host, old)]) as (store, meta, close, door, room):
                    first = await asyncio.to_thread(room.close, old.record["execution_id"], mode="operator",
                                                    why="generation one")
                    assert first["ok"]
                    await until(lambda: old.record.get("release", {}).get("outstanding") == ["readers"])
                    replace_card(store, host_card(host, old))
                    await joined_pass(host, close)
                    await joined_pass(host, close, now=T0 + 301)
                    [before] = for_session(store, old.record["execution_id"])
                    assert before["state"] == "release_stuck" and before["generation"] == 1
                    await host.launch(native_uuid=old.sid, cwd=str(tmp_path), model="haiku", effort="low",
                                      system_prompt="fixture", resume=True)
                    current = host.sessions[old.sid]
                    await until(lambda: current.record.get("state") == "ready"
                                and not current.record.get("pending_control_requests") and not current.writer_busy)
                    assert current.generation == 2 and current.process.returncode is None
                    replace_card(store, host_card(host, current))
                    await joined_pass(host, close, now=T0 + 306)
                    assert for_session(store, old.record["execution_id"])[0]["state"] == "release_stuck"
                    monkeypatch.setattr(old.process, "close_readers", restore)
                    close_task.release_tick(host)
                    replace_card(store, host_card(host, current))
                    await joined_pass(host, close, now=T0 + 311)
                    [previous] = for_session(store, old.record["execution_id"])
                    assert previous["generation"] == 1 and previous["state"] == "released"
                    assert current.process.returncode is None and current.record["close"]["state"] == "none"
                    second = await asyncio.to_thread(room.close, current.record["execution_id"], generation=2,
                                                     mode="operator", why="generation two")
                    assert second["ok"]
                    await until(lambda: current.record.get("release", {}).get("released_at") is not None
                                and current.record["release"]["generation"] == 2)
                    replace_card(store, host_card(host, current))
                    await joined_pass(host, close, now=T0 + 316)
                    rows = for_session(store, current.record["execution_id"])
                    assert [r["generation"] for r in rows] == [2, 1]
                    assert all(row["state"] == "released" for row in rows)
                    assert rows[1]["close_id"] == before["close_id"]
            finally:
                monkeypatch.setattr(old.process, "close_readers", restore)
                close_task.release_tick(host)
    asyncio.run(scenario())


@pytest.mark.parametrize("route", ["room", "step"])
def test_joined_batch_11_finished_daily_absent_writer_never_reopens(tmp_path, monkeypatch, mode, route):
    """cc-f5925e43: a legacy writer refusal must not poison the Engine close or its watch intake."""
    mode("group")
    async def scenario():
        from engine.seats import queue, watch
        from engine.meta import items as meta_items
        indexed = watch.indexed
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path, sid="f5925e43-0000-4000-8000-000000000011")
            await send(session, "finished daily worker")
            mature(session)
            alive = host_card(host, session)
            async with joined(host, monkeypatch, [alive]) as (store, meta, close, door, room):
                # The host finishes before the engine's next current-state publication.
                session.process.terminate()
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                assert session.sid not in host.sessions and session.record["owner"] == "gone"
                legacy = sc.item(alive["id"], session.generation, "stalled", subtype="advisory",
                                 raised_at=time.time() - 3600, detail={"code": "background_level_unknown"})
                # Persist the real parked-reply shape: a pre-activation native cause
                # and its stayed watch row, not merely a new empty watch inventory.
                session.record["items"] = [legacy]
                host.store.put("sessions", session.sid, session.record)
                watch.reconcile(store, alive["id"], [legacy], source="card", at=T0 - 10)
                [old_watch] = indexed(store, source="card", subject=alive["id"])
                watch.dispose(store, old_watch["n"], by=decider("dan", "legacy stay"), how="stay", at=T0 - 10)
                with queue.edit(store, watch.ROLE) as doc:
                    doc["items"][str(old_watch["n"])]["until"] = T0 + 900
                with pytest.raises(ValueError, match="no owned writer at requested generation"):
                    await host.dispatch({"method": "close_input", "params": {
                        "execution_id": session.record["execution_id"], "generation": session.generation}})
                if route == "room":
                    answer = await asyncio.to_thread(room.close, alive["id"], mode="operator", why="finished worker")
                    assert answer["ok"] and answer["data"]["state"] == "released"
                    assert answer["data"]["finished_by"] == "already_absent"
                else:
                    report = await joined_pass(host, close)
                    assert report["admitted"] == 1 and report["dispatched"] == 1
                    await settle_transport(host, close)
                gone = host_card(host, session)
                assert gone["process"]["state"] == "absent" and gone["process"]["absence_proved"]
                replace_card(store, gone)
                for offset in (5, 905, 1810):
                    await joined_pass(host, close, now=T0 + offset)
                    intake = {"errors": []}
                    meta_items.sync(meta, T0 + offset, intake)
                    assert intake["errors"] == []
                [row] = for_session(store, alive["id"])
                assert row["state"] == "released" and row["last_error"] is None
                assert not close._pending
                assert not [r for r in indexed(store) if r["item"]["key"][0] == alive["id"]]
                assert not [i for i in gone.get("items", ()) if i.get("disposed") is None
                            and i["reason"].get("code") == "stalled"]
    asyncio.run(scenario())


@pytest.mark.parametrize("native_uuid", ["43191ea7-0000-4000-8000-000000000011",
                                       "87f09d9d-0000-4000-8000-000000000011"])
def test_joined_batch_11_unknown_fork_work_is_collection_blocked_not_settled(
        tmp_path, monkeypatch, mode, native_uuid):
    mode("group")
    async def scenario():
        from engine.seats.watch import indexed
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path, sid=native_uuid)
            await send(session, "finished fork with unknown work coverage")
            session.record["background_unsettled"] = True
            mature(session)
            card = host_card(host, session)
            assert card["work"]["coverage"] == "unknown"
            async with joined(host, monkeypatch, [card]) as (store, meta, close, door, room):
                await joined_pass(host, close)
                await joined_pass(host, close, now=T0 + sc.GRACE[card["class"]])
                assessment = room.session(card["id"], index_only=True)["data"]["assessment"]
                assert assessment["work"]["settled"] is False
                assert assessment["collection"]["close_eligibility"]["code"] == "work_unknown"
                [blocked] = [r for r in indexed(store) if r["item"]["key"][0] == card["id"]]
                assert blocked["item"]["reason"].get("code") == "collection_blocked"
                assert blocked["item"]["reason"].get("subtype") == "work_unknown"
                assert not for_session(store, card["id"]) and not close._pending
                assert all(r["item"]["reason"].get("code") != "stalled" for r in indexed(store))
                session.record["background_unsettled"] = False
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + sc.GRACE["job"] + 5)
                await settle_transport(host, close, now=T0 + sc.GRACE["job"] + 5)
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + sc.GRACE["job"] + 10)
                assert for_session(store, card["id"])[0]["state"] == "released"
                assert not [r for r in indexed(store) if r["item"]["key"][0] == card["id"]]
    asyncio.run(scenario())


@pytest.mark.parametrize("race", ["input", "hold"])
def test_joined_engine_to_host_pre_kill_race_cancels_without_signal(tmp_path, monkeypatch, mode, race):
    mode("group")
    async def scenario():
        from claude_headless import close_task
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "race boundary")
            mature(session)
            card = host_card(host, session)
            signals = []
            monkeypatch.setattr(close_task, "_signal", lambda *args: signals.append(args))
            async with joined(host, monkeypatch, [card]) as (store, meta, close, door, room):
                await session.command_lock.acquire()
                report = await joined_pass(host, close)
                assert report["admitted"] == 1 and close._pending
                if race == "input":
                    session.record["pending_message_uuids"] = ["fresh accepted input"]
                else:
                    session.record["holds"] = [sc.hold("stays", "fresh hold", admitted_at=T0,
                                                       admitted_by=decider("dan", "joined race"))]
                session.command_lock.release()
                replace_card(store, host_card(host, session))
                await settle_transport(host, close)
                [row] = for_session(store, card["id"])
                assert row["state"] == "cancelled" and row["finished_by"] == "preempted"
                assert row["last_error"] in ("close_preempted:pending_input", "close_preempted:held")
                assert signals == [] and session.process.returncode is None
                assert room.health()["data"]["closes"]["closes_in_flight"]["claude"] == 0
                session.record["pending_message_uuids"], session.record["holds"] = [], []
    asyncio.run(scenario())


def test_joined_preempted_receipt_survives_an_intermediate_closing_publication(tmp_path, monkeypatch, mode):
    """A published admission is not the final effect receipt while the host's fence is still pending."""
    mode("group")
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "late race")
            mature(session)
            card = host_card(host, session)
            original = host.syncer.durable
            entered, leave = asyncio.Event(), asyncio.Event()
            async def fence(*args, **kwargs):
                if kwargs.get("session") is session and session.record.get("close", {}).get("close_id"):
                    entered.set()
                    await leave.wait()
                return await original(*args, **kwargs)
            monkeypatch.setattr(host.syncer, "durable", fence)
            async with joined(host, monkeypatch, [card]) as (store, meta, close, door, room):
                await joined_pass(host, close)
                await asyncio.wait_for(entered.wait(), 5)
                assert session.record["close"]["state"] == "closing"
                closing_card = host_card(host, session)
                assert closing_card["close"]["close_id"] == f"close:{card['id']}:{session.generation}"
                replace_card(store, closing_card)
                await joined_pass(host, close, now=T0 + 1)
                session.record["holds"] = [sc.hold("stays", "late hold", admitted_at=T0,
                                                   admitted_by=decider("dan", "late race"))]
                leave.set()
                await until(lambda: (session.record.get("close") or {}).get("preempted") is not None)
                replace_card(store, host_card(host, session))
                await settle_transport(host, close, now=T0 + 2)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 3)
                [row] = for_session(store, card["id"])
                assert row["state"] == "cancelled" and row["last_error"] == "close_preempted:held"
                assert session.process.returncode is None
                session.record["holds"] = []
                retried = await asyncio.to_thread(room.close, card["id"], mode="operator",
                                                  why="explicit retry after the hold ended")
                assert retried["ok"] and retried["data"]["state"] == "terminating"
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 5)
                assert for_session(store, card["id"])[0]["state"] == "released"
    asyncio.run(scenario())


@pytest.mark.parametrize("retry_mode", ["force", "operator", "handover", "automatic"])
def test_joined_prior_preemption_cannot_cancel_readmission_queued_behind_four_slots(
        tmp_path, monkeypatch, mode, retry_mode):
    """Keep the actual old host card while the retried generation waits for a runtime slot."""
    from engine.meta.closes import _cas
    mode("group")
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "queued retry after preemption")
            mature(session)
            full = [close_card(f"cc-12121212-1212-4212-8212-{n:012d}") for n in range(4)]
            for busy in full:
                busy["settled_since"] = None
            card = host_card(host, session)
            original = host.syncer.durable
            entered, leave = asyncio.Event(), asyncio.Event()
            async def fence(*args, **kwargs):
                if kwargs.get("session") is session and session.record.get("close", {}).get("close_id"):
                    entered.set()
                    await leave.wait()
                return await original(*args, **kwargs)
            monkeypatch.setattr(host.syncer, "durable", fence)
            async with joined(host, monkeypatch, [*full, card]) as (store, meta, close, door, room):
                admit(close, card["id"], mode="automatic")
                await joined_pass(host, close)
                await asyncio.wait_for(entered.wait(), 3)
                session.record["holds"] = [sc.hold("stays", "first attempt hold", admitted_at=time.time(),
                                                   admitted_by=decider("dan", "fixture"))]
                leave.set()
                await until(lambda: session.record.get("close", {}).get("preempted") is not None)
                replace_card(store, host_card(host, session))
                await settle_transport(host, close)
                assert for_session(store, card["id"])[0]["state"] == "cancelled"
                await until(lambda: not host.close_tasks and not session.writer_busy)
                monkeypatch.setattr(host.syncer, "durable", original)
                for busy in full:
                    _cas(store, admit(close, busy["id"]), state="terminating", terminate_started_at=T0)
                session.record["holds"] = []
                mature(session)
                session.settled_since = session.record["settled_since"]
                session.update()
                stale = host_card(host, session)
                assert stale["close"]["state"] == "none" and stale["close"]["preempted"]
                replace_card(store, stale)
                # Production uses the same wall clock in both owners. Put this readmission
                # strictly after the actual first host attempt, not the fixture's fixed T0.
                retried = admit(close, card["id"], mode=retry_mode, dispatch=True, now=time.time())
                assert retried["state"] == "admitted" and not close._pending
                for offset in (1, 2, 3):
                    await joined_pass(host, close, now=T0 + offset)
                    [queued] = for_session(store, card["id"])
                    assert queued["state"] == "admitted"
                    assert queued["mode"] == retry_mode and queued["admitted_at"] == retried["admitted_at"]
                    assert not close._pending and health_summary(store)["closes_in_flight"]["claude"] == 4
                free = full[0]
                free["process"].update(state="absent", absence_proved=True)
                free["release"] = {"generation": 1, "outstanding": [], "released_at": T0 + 4}
                replace_card(store, free)
                dispatched = await joined_pass(host, close, now=T0 + 4)
                assert dispatched["dispatched"] == 1 and (card["id"], 1) in close._pending
                await settle_transport(host, close, now=T0 + 5)
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=T0 + 6)
                [released] = for_session(store, card["id"])
                assert released["state"] == "released" and released["generation"] == 1
                assert released["mode"] == retry_mode and not close._pending
                assert released["released_at"] is not None and released["release_outstanding"] == []
    asyncio.run(scenario())


def test_joined_unpersisted_end_fence_rollback_cannot_promote_a_queued_retry(
        tmp_path, monkeypatch, mode):
    """A real failed rollback leaves an old persisted closing card, not authority for the retry."""
    from claude_headless import close_task
    from claude_headless.card_writer import claude_card
    from engine.meta.closes import _cas
    from test_claude_syncer_group import seen
    mode("group")
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "unpersisted rollback before a queued retry")
            mature(session)
            card = host_card(host, session)
            card["settled_since"] = None  # The indexed card cannot mask cancellation with automatic readmission.
            busy = [close_card(f"cc-23232323-2323-4232-8232-{n:012d}") for n in range(4)]
            for other in busy:
                other["settled_since"] = None
            original_fence, original_save = host.syncer.durable, close_task._save
            end_requests, save_failures = [], []
            async def failed_end_fence(*args, **kwargs):
                if (kwargs.get("session") is session and kwargs.get("intent") is not None
                        and session.record.get("close", {}).get("close_id")):
                    end_requests.append(session.process.end_request["request_id"])
                    raise OSError("host_durability_unhealthy: injected end fence failure")
                return await original_fence(*args, **kwargs)
            def failed_rollback_save(value):
                closing = value.record.get("close") or {}
                if value is session and closing.get("state") == "none" and closing.get("preempted"):
                    save_failures.append(closing["preempted"])
                    raise OSError("injected rollback persistence failure")
                return original_save(value)
            monkeypatch.setattr(host.syncer, "durable", failed_end_fence)
            monkeypatch.setattr(close_task, "_save", failed_rollback_save)
            async with joined(host, monkeypatch, [card, *busy]) as (store, meta, close, door, room):
                try:
                    first_at = time.time()
                    admit(close, card["id"], mode="operator", now=first_at)
                    assert (await joined_pass(host, close, now=first_at))["dispatched"] == 1
                    await settle_transport(host, close, now=first_at + .1)
                    await until(lambda: not host.close_tasks and not session.writer_busy)
                    assert for_session(store, card["id"])[0]["state"] == "cancelled"
                    assert len(end_requests) == len(save_failures) == 1
                    assert session.record["incident_unpersisted"] is True
                    assert session.record["close"]["state"] == "none"
                    persisted = host.store.get("sessions", session.sid)
                    assert persisted["close"]["state"] == "closing"
                    assert persisted["close"]["close_id"] == f"close:{card['id']}:1"
                    stale = claude_card(persisted, live=(True, None, False, None))
                    assert stale["close"]["state"] == "closing"
                    assert not session.input_ended.is_set() and session.process.returncode is None
                finally:
                    monkeypatch.setattr(host.syncer, "durable", original_fence)
                    monkeypatch.setattr(close_task, "_save", original_save)
                session.clear_infrastructure_error("isolated end fence and rollback storage repaired")
                await until(lambda: not session.collection_in_progress and not session.control_tasks
                            and not session.record.get("pending_control_requests") and not session.writer_busy)
                retry_at = time.time()
                assert stale["close"]["requested_at"] < retry_at
                for other in busy:
                    _cas(store, admit(close, other["id"], now=retry_at),
                         state="terminating", terminate_started_at=retry_at)
                # Keep the actual pre-release persisted card in Meta across its normal publication lag.
                replace_card(store, stale)
                force_calls = []
                original_close = door.close_session
                def observed_close(sid, **params):
                    if sid == card["id"] and params["mode"] == "force":
                        force_calls.append((sid, params))
                    return original_close(sid, **params)
                monkeypatch.setattr(door, "close_session", observed_close)
                retry = admit(close, card["id"], mode="force", dispatch=True, now=retry_at)
                assert retry["state"] == "admitted" and force_calls == []
                for offset in (.1, 5):
                    report = await joined_pass(host, close, now=retry_at + offset)
                    [queued] = for_session(store, card["id"])
                    assert queued["state"] == "admitted", (queued, force_calls)
                    assert queued["terminate_started_at"] is None and queued["admitted_at"] == retry_at
                    assert report["dispatched"] == 0 and not close._pending and force_calls == []
                    assert health_summary(store)["closes_in_flight"]["claude"] == 4
                    assert session.process.returncode is None
                free = busy[0]
                free["process"].update(state="absent", absence_proved=True)
                free["release"] = {"generation": 1, "outstanding": [], "released_at": retry_at + 6}
                replace_card(store, free)
                assert (await joined_pass(host, close, now=retry_at + 6))["dispatched"] == 1
                await settle_transport(host, close, now=retry_at + 7)
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                replace_card(store, host_card(host, session))
                await joined_pass(host, close, now=retry_at + 8)
                [released] = for_session(store, card["id"])
                assert released["state"] == "released" and released["mode"] == "force"
                assert released["release_outstanding"] == [] and released["stuck_since"] is None
                assert session.process.returncode is not None and len(force_calls) == 1
                ends = [frame for frame in seen(session) if (frame.get("request") or {}).get("subtype") == "end_session"]
                assert len(ends) == 1 and ends[0]["request_id"] != end_requests[0]
    asyncio.run(scenario())


def assert_joined_health(host, room, monkeypatch, *, stuck=0, releases=0, unhealthy=False):
    """The actual Room → managers → server projection, without opening a production store."""
    import importlib
    from pathlib import Path
    from types import SimpleNamespace
    import oc_managers
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "transcription-pane"))
    server = importlib.import_module("server")
    answer = room.health()
    assert answer["data"]["status"] != "ok"
    reaping = oc_managers.reaping_health({"reaping": {"items_open": 0, "oldest_item_s": None}},
                                       health={}, room_health=answer)
    projected = server._reaping_status(SimpleNamespace(
        reaping_reader=lambda: {"items_open": 0, "oldest_item_s": None},
        reaping_health_reader=room.health), None)
    for result in (reaping, projected):
        assert result["close_stuck"] == stuck and result["release_stuck"] == releases
        assert result["host_durability_unhealthy"] is unhealthy
        assert result["ok"] is False and result["degraded"] is True and "⚠" in result["line"]
    return projected


def test_joined_slow_cycle_and_worker_exhaustion_reach_every_health_projection(tmp_path, monkeypatch, mode):
    mode("group")
    async def scenario():
        from claude_headless import syncer
        async with hosted(tmp_path) as host:
            sync = host.syncer
            async with joined(host, monkeypatch, []) as (store, meta, close, door, room):
                sync.hold.set()
                sync.last_cycle = time.monotonic() - 6
                sync._tick()
                assert sync.state == "running" and sync.mode == "group"
                await joined_pass(host, close)
                assert_joined_health(host, room, monkeypatch, unhealthy=True)
                sync.hold.clear()
                await until(lambda: not sync.syncer_lag)
                real, remaining = sync._cycle, 3
                def broken(woke=None):
                    nonlocal remaining
                    if remaining:
                        remaining -= 1
                        raise OSError("joined worker death")
                    return real(woke)
                monkeypatch.setattr(sync, "_cycle", broken)
                sync._kick()
                await until(lambda: sync.worker_restarts == syncer.MAX_WORKER_RESTARTS and sync.cycles > 0)
                await sync.durable()
                def dies(woke=None):
                    raise OSError("joined worker exhaustion")
                monkeypatch.setattr(sync, "_cycle", dies)
                sync._kick()
                await until(lambda: sync.state == "unhealthy")
                with pytest.raises(OSError, match="host_durability_unhealthy"):
                    await sync.durable()
                await joined_pass(host, close)
                assert_joined_health(host, room, monkeypatch, unhealthy=True)
                assert sync.worker_restarts == 3 and sync.mode == "group"
    asyncio.run(scenario())


def test_joined_seed_readback_crosses_real_socket_with_four_terminating_rows(tmp_path, monkeypatch, mode):
    mode("group")
    async def scenario():
        from claude_headless import collection
        from engine.meta.closes import _cas
        from engine.seats.watch import indexed
        monkeypatch.setattr(collection, "READBACK_FRESH_SECONDS", .05)
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            session.record["background_level_known"] = False
            session.update()
            card = host_card(host, session)
            full = [close_card(f"cc-34343434-3434-4343-8343-{n:012d}") for n in range(4)]
            async with joined(host, monkeypatch, [*full, card]) as (store, meta, close, door, room):
                for busy in full:
                    row = admit(close, busy["id"])
                    _cas(store, row, state="terminating", terminate_started_at=T0)
                report = await joined_pass(host, close)
                assert report["seed_readbacks"] == 1
                await until(lambda: all(f.done() for f in close._seed_pending.values()))
                answers = [f.result() for f in close._seed_pending.values()]
                assert len(answers) == 1 and answers[0]["status"] == "queued"
                await joined_pass(host, close, now=T0 + 5)
                assert room.health()["data"]["closes"]["closes_in_flight"]["claude"] == 4
                assert not for_session(store, card["id"])
                assert not [r for r in indexed(store) if r["item"]["reason"].get("code") == "stalled"]
    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["unreachable", "behind"])
def test_joined_missing_host_witness_never_guesses_release(tmp_path, monkeypatch, mode, fault):
    """A per-session unread card leaves release unknown, not a host-wide close refusal."""
    mode("group")
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "missing witness")
            mature(session)
            card = host_card(host, session)
            async with joined(host, monkeypatch, [card]) as (store, meta, close, door, room):
                admit(close, card["id"], mode="automatic" if fault == "behind" else "operator")
                if fault == "unreachable":
                    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "absent host.sock"))
                    actual = await asyncio.to_thread(door.lifecycle_health)
                    assert actual["status"] == "host_unreachable"
                    with store.write("meta") as tx:
                        index.set_silent(tx, "claude", "injected absent socket", now=T0)
                    close.step(now=T0, host_health=actual)
                else:
                    card.setdefault("writer", {})["behind"] = True
                    replace_card(store, card)
                    # The stale indexed card cannot speak for the fresh host gate.
                    # An already admitted request may reach that gate, but a hold
                    # added after the index read must preempt before any native effect.
                    session.record["holds"] = [sc.hold("stays", "fresh host hold", admitted_at=T0,
                                                     admitted_by=decider("dan", "fixture"))]
                    session.update()
                    await joined_pass(host, close)
                [row] = for_session(store, card["id"])
                assert row["state"] == "admitted" and row["absence_proved"] == 0
                assert row["last_error"] == ("host_unreachable" if fault == "unreachable" else "witness_missing")
                assert row["released_at"] is None and session.process.returncode is None
                if fault == "unreachable":
                    assert not close._pending
                    assert_joined_health(host, room, monkeypatch, unhealthy=True)
                else:
                    assert (card["id"], card["generation"]) in close._pending
                    assert_joined_health(host, room, monkeypatch, unhealthy=False)
                    await settle_transport(host, close)
                    [preempted] = for_session(store, card["id"])
                    assert preempted["state"] == "cancelled" and preempted["finished_by"] == "preempted"
                    assert preempted["last_error"] == "close_preempted:held" and preempted["absence_proved"] == 0
                    assert preempted["released_at"] is None and not close._pending
                    assert session.process.returncode is None
    asyncio.run(scenario())


@pytest.mark.parametrize("with_stuck_releases", [False, True])
def test_joined_native_handover_uses_real_runtime_writer_and_cancels_waits(
        tmp_path, monkeypatch, mode, with_stuck_releases):
    """The native peer is inert; every Engine, Host, Runtime and close-policy owner is real."""
    mode("group")
    async def scenario():
        import json
        from claude_headless import close_task
        from claude_headless.card_writer import neon_card
        from test_neon_close_task import native
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session, _ = native(host.antigravity, monkeypatch, tmp_path)
            host.syncer = sync
            (tmp_path / "owner.lock").touch()
            from claude_headless.collector import BOOT_ID
            session.record.update(program=P, role="conductor")
            session.record["labels"].update(lifetime_class="job" if with_stuck_releases else "conductor")
            session.record.update(wake_pending=not with_stuck_releases, fully_idle=with_stuck_releases,
                                  settled_since={"mono": time.monotonic() - 20000, "boot_id": BOOT_ID})
            for name in ("recovery_task", "background_wait_task"):
                setattr(session, name, asyncio.create_task(asyncio.sleep(3600)))
            signals = []
            def signal_exit(proof, sig):
                signals.append(sig)
                session.process.exit()
                return True
            monkeypatch.setattr(close_task, "_signal", signal_exit)
            def peer(raw):
                frame = json.loads(raw)
                if frame.get("method") == "session/close":
                    session.pending[frame["id"]].set_result({})
            async def drain():
                pass
            session.process.stdin.write = peer
            session.process.stdin.drain = drain
            writer = asyncio.create_task(session.writer())
            card = neon_card(session.record, source=session.transcript.source())
            current = close_card("ses_joined_successor", lifetime_class="conductor", program=P)
            current["settled_since"] = None
            faults = release_fault_cards() if with_stuck_releases else []
            async with joined(host, monkeypatch, [*faults, card, current], programs=[{"handle": P, "kind": "full"}],
                    tenures=[{"program": P, "number": 1, "session": card["id"], "state": "closed"},
                             {"program": P, "number": 2, "session": current["id"], "state": "open"}]
                    ) as (store, meta, close, door, room):
                try:
                    for old in faults:
                        admit(close, old["id"])
                    report = await joined_pass(host, close)
                    assert report["handover_admitted" if not with_stuck_releases else "admitted"] == 1
                    assert report["dispatched"] == 1
                    await settle_transport(host, close)
                    await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                    replace_card(store, neon_card(session.record, source=session.transcript.source()))
                    await joined_pass(host, close, now=T0 + 5)
                    [row] = for_session(store, card["id"])
                    assert row["mode"] == ("automatic" if with_stuck_releases else "handover")
                    assert row["state"] == "released"
                    if not with_stuck_releases:
                        assert session.recovery_task.cancelled() and session.background_wait_task.cancelled()
                    else:
                        assert_joined_health(host, room, monkeypatch, releases=5)
                    assert len(signals) == 1 and not for_session(store, current["id"])
                finally:
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)
                    for name in ("recovery_task", "background_wait_task"):
                        getattr(session, name).cancel()
                    await asyncio.gather(session.recovery_task, session.background_wait_task, return_exceptions=True)
    asyncio.run(scenario())


def test_joined_opencode_retirement_uses_real_http_delete_and_preserves_calling_shell(monkeypatch):
    """Only the native HTTP peer is a fixture; Close, Room, Door and oc_client are the actual owners."""
    import json
    import os
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlsplit
    import oc_client
    from engine.door import Door
    sid, successor = "ses_joined_retired", "ses_joined_current"
    shells = {
        "wait-one": {"id": "wait-one", "pid": 900001, "status": "running",
                     "metadata": {"sessionID": sid}, "command": "oc_seat.sh wait"},
        "wait-two": {"id": "wait-two", "pid": 900002, "status": "running",
                     "metadata": {"sessionID": sid}, "command": "oc_seat.sh wait"},
        "self-resume": {"id": "self-resume", "pid": os.getpid(), "status": "running",
                        "metadata": {"sessionID": sid}, "command": "bash oc_self_resume.sh"},
    }
    deleted, interrupted = [], []
    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def reply(self, value):
            body = json.dumps({"data": value}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            route = urlsplit(self.path)
            if route.path == "/api/debug/location":
                self.reply([{"directory": "/joined fixture"}])
            elif route.path == "/api/shell":
                assert parse_qs(route.query)["location[directory]"] == ["/joined fixture"]
                self.reply(list(shells.values()))
            elif route.path == f"/api/session/{sid}/inbox":
                self.reply([])
            elif route.path == "/api/session/active":
                self.reply({sid: {"type": "busy"}})
            else:
                self.send_error(404)
        def do_DELETE(self):
            route = urlsplit(self.path)
            assert parse_qs(route.query)["location[directory]"] == ["/joined fixture"]
            shell = route.path.removeprefix("/api/shell/")
            deleted.append(shell)
            shells.pop(shell)
            self.reply({})
        def do_POST(self):
            assert self.path == f"/api/session/{sid}/interrupt"
            interrupted.append(sid)
            self.reply({})
    peer = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
    thread = threading.Thread(target=peer.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(oc_client, "OPENCODE_BASE", f"http://127.0.0.1:{peer.server_port}")
    monkeypatch.setattr(oc_client, "_auth", "Basic fixture")
    monkeypatch.setenv("OC_ENGINE_SENDS", "on")
    old = close_card(sid, lifetime_class="conductor", process_state="none", program=P)
    new = close_card(successor, lifetime_class="conductor", process_state="none", program=P)
    old["settled_since"] = new["settled_since"] = None
    store = make_meta_store(sessions=[old, new], programs=[{"handle": P, "kind": "full"}],
        tenures=[{"program": P, "number": 1, "session": sid, "state": "closed"},
                 {"program": P, "number": 2, "session": successor, "state": "open"}])
    meta, door = Meta(store, feeds={}, clock=lambda: T0), Door(store)
    close = Close(store, meta=meta, door=door, clock=lambda: T0)
    meta._closes = close
    close.read_holds = Room.over(store, meta=meta, door=door, clock=lambda: T0).holds
    async def scenario():
        step(close)
        await until(lambda: all(f.done() for f in close._pending.values()))
        step(close, T0 + 5)
        assert sorted(deleted) == ["wait-one", "wait-two"]
        assert list(shells) == ["self-resume"] and interrupted == []
        assert for_session(store, sid)[0]["state"] == "admitted"
        await until(lambda: all(f.done() for f in close._pending.values()))
        shells.pop("self-resume")  # the calling shell exits normally, never through DELETE
        step(close, T0 + 30)
        await until(lambda: all(f.done() for f in close._pending.values()))
        step(close, T0 + 35)
        [row] = for_session(store, sid)
        assert row["mode"] == "handover" and row["state"] == "released"
        assert interrupted and set(interrupted) == {sid} and "self-resume" not in deleted
        assert not for_session(store, successor)
    try:
        asyncio.run(scenario())
    finally:
        if door._lifecycle_pool is not None:
            door._lifecycle_pool.shutdown(wait=True)
        peer.shutdown()
        peer.server_close()
        thread.join()
        store.close()


def test_joined_upgrade_restages_a_finished_claude_cached_release_without_another_close_rpc(
        tmp_path, monkeypatch, mode):
    """A producer upgrade must reach unchanged historical cards, not only freshly written records."""
    mode("group")
    async def scenario():
        import json
        from claude_headless.catalog import cards, rules, schema
        from engine.meta import _claude_row
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "cached finished worker")
            session.process.terminate()
            await until(lambda: session.record.get("release", {}).get("released_at") is not None)
            await until(lambda: not host.catalog.has_work() and all(t.done() for t in host.close_tasks.values()))
            stored = host.store.db.execute("SELECT card FROM cards WHERE sid=?", (session.sid,)).fetchone()
            body = json.loads(stored[0])
            assert body["card1"]["release"]["released_at"] is not None
            body["card1"].pop("release")
            with host.store.deferred(), host.store.batch():
                host.store.db.execute("UPDATE cards SET card=? WHERE sid=?", (json.dumps(body), session.sid))
                schema.meta_set(host.store.db, "rules_version", f"{rules.RULES_VERSION}.3")
        async with hosted(tmp_path) as restarted:
            await until(lambda: not restarted.catalog.has_work())
            cursor = restarted.store.db.execute(
                "SELECT c.*,s.rowid AS session_rowid FROM cards c JOIN sessions s ON s.sid=c.sid WHERE c.sid=?",
                (session.sid,))
            snapshot = dict(zip([column[0] for column in cursor.description], cursor.fetchone()))
            assert json.loads(snapshot["card"])["card1"]["release"]["released_at"] is not None
            assert schema.meta_get(restarted.store.db, "rules_version") == cards.DERIVATION
            row = _claude_row({**json.loads(snapshot["card"]), **snapshot})
            async with joined(restarted, monkeypatch, [row]) as (store, meta, close, door, room):
                admit(close, session.record["execution_id"])
                report = await joined_pass(restarted, close)
                assert report["dispatched"] == 0 and not close._pending
                assert for_session(store, session.record["execution_id"])[0]["state"] == "released"
    asyncio.run(scenario())


def test_joined_upgrade_republishes_a_finished_neon_cached_release_in_the_existing_warm_slice(
        tmp_path, monkeypatch, mode):
    mode("group")
    async def scenario():
        from claude_headless import agy_reads, close_task
        from engine.meta import _antigravity_row
        from test_neon_close_task import native
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session, _ = native(host.antigravity, monkeypatch, tmp_path)
            host.syncer = sync
            (tmp_path / "owner.lock").touch()
            session.process.exit()
            await close_task.terminal(host.antigravity, session)
            await until(lambda: not host.antigravity.card_tasks and not host.antigravity.cards_woken)
            record = host.store.agy_get("execution", session.sid)
            body = agy_reads.card_body(agy_reads.StoredRecords(host.store.db), record)
            assert body["card1"]["release"]["released_at"] is not None
            body["card1"].pop("release")
            version, _ = agy_reads.version_of(host.store.db, session.sid)
            assert host.antigravity.store_card(session.sid, version, body)
        async with hosted(tmp_path) as restarted:
            runtime = restarted.antigravity
            await until(lambda: runtime._warm_done and not runtime.card_tasks and not runtime.cards_woken)
            version, body = agy_reads.stored_card(restarted.store.db, session.sid)
            assert body["card1"]["release"]["released_at"] is not None
            assert restarted.store.agy_get("execution", session.sid)["owner"] == "gone"
            row = _antigravity_row({**body, "id": session.record["execution_id"],
                                    "version": version, "card_version": version, "card_pending": False})
            async with joined(restarted, monkeypatch, [row]) as (store, meta, close, door, room):
                admit(close, session.record["execution_id"])
                report = await joined_pass(restarted, close)
                assert report["dispatched"] == 0 and not close._pending
                assert for_session(store, session.record["execution_id"])[0]["state"] == "released"
    asyncio.run(scenario())


def test_joined_claude_force_latch_reaches_canonical_ended_state(tmp_path, monkeypatch, mode):
    mode("group")
    async def scenario():
        from claude_headless.catalog.cards import derive
        from engine.meta import _claude_row
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, "force latch publication")
            async with joined(host, monkeypatch, [host_card(host, session)]) as (store, meta, close, door, room):
                answer = await asyncio.to_thread(room.close, session.record["execution_id"], mode="force",
                                                 why="contracted explicit force")
                assert answer["ok"] and answer["data"]["state"] == "terminating"
                await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                record = host.store.get("sessions", session.sid)
                assert record["operator_force_closed"]["mode"] == "forced"
                columns, body = derive(record, (False, None, False, None))
                row = _claude_row({**body, **columns, "version": 1, "record_rowid": 1, "session_rowid": 1})
                with store.write("meta") as tx:
                    index.put_sessions(tx, [row])
                await joined_pass(host, close)
                assert index.session(store, record["execution_id"])["state"] == "ended"
                view = room.session(record["execution_id"], index_only=True)["data"]
                assert view["assessment"]["lifecycle"]["state"] == "ended"
                assert view["assessment"]["lifecycle"]["end_reason"] == "force_closed"
                assert for_session(store, record["execution_id"])[0]["state"] == "released"
    asyncio.run(scenario())
