"""P1: isolated trial bookings with unchanged fill order and answer bytes."""
import copy
import json

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_fleet import fleet_problem


def trial_room():
    """Exercise every booking member on two physical ChatGPT accounts."""
    pr = fleet_problem(used=0)
    pr["chatgpt_fleet"] = {"account": "chatgpt:personal"}
    pr["seat_caps"]["chatgpt"] = 8
    for p in pr["programs"]:
        p["demand"] = {"working": {"basis": "recorded", "values": [1, 2]}}
    for w in pr["windows"][:2]:
        w["committed_p90"] = 5
    room = loop.FillRoom(pr)
    room.logins["chatgpt"] = "chatgpt:personal"
    room.account_choices = {(p["key"], "chatgpt"): "chatgpt:personal" for p in pr["programs"]}
    room.standing_unknowns[pr["programs"][1]["key"]] = ["support"]
    return pr, room


def room_value(room):
    """Include dictionary order and every fleet field, not selected bookings."""
    def ordered(value):
        if isinstance(value, dict):
            return tuple((key, ordered(item)) for key, item in value.items())
        if isinstance(value, (list, tuple)):
            return tuple(ordered(item) for item in value)
        if hasattr(value, "__dict__"):
            return ordered(vars(value))
        return value
    return ordered(vars(room))


def test_trial_clone_declares_every_instance_member():
    pr, room = trial_room()
    assert set(room._TRIAL_SHARED).isdisjoint(room._TRIAL_COPIED)
    assert set(vars(room)) == set(room._TRIAL_SHARED) | set(room._TRIAL_COPIED)
    assert room._TRIAL_SHARED == ("problem",)
    trial = room.clone_for_trial()
    assert set(vars(trial)) == set(vars(room))
    assert trial.problem is pr
    assert trial.fleet is not room.fleet
    assert trial.fleet.problem is pr
    assert trial.fleet.cfg is room.fleet.cfg
    for name in ("windows", "funding", "accounts", "_standing"):
        assert getattr(trial.fleet, name) is not getattr(room.fleet, name)
    assert all(a is b for a, b in zip(trial.fleet.windows, room.fleet.windows))
    assert all(a is b for a, b in zip(trial.fleet.funding, room.fleet.funding))


def test_trial_clone_take_release_and_select_fleet_are_isolated():
    pr, parent = trial_room()
    trial, sibling = parent.clone_for_trial(), parent.clone_for_trial()
    original = room_value(parent)
    problem_before = copy.deepcopy(pr)
    p, other = pr["programs"]
    route = next(s for s in loop.routes_for(p, "implementers", pr["windows"])
                 if s["account"] == "chatgpt:personal")
    operations = (
        lambda: trial.take(p, "implementers", route, .25),
        lambda: trial.release(other),
        lambda: trial.select_fleet("chatgpt:work"))
    for index, operation in enumerate(operations):
        result = operation()
        if index == 0:
            assert result == (True, None)
        assert room_value(trial) != original
        assert room_value(parent) == original
        assert room_value(sibling) == original
        assert pr == problem_before


@pytest.mark.parametrize("member", [
    "used", "own", "counts", "logins", "slots", "account_choices", "cap_taken",
    "standing_unknowns", "standing_rows", "external_committed", "original_external"])
def test_trial_clone_nested_booking_members_are_private(member):
    pr, parent = trial_room()
    trial, sibling = parent.clone_for_trial(), parent.clone_for_trial()
    original = room_value(parent)
    problem_before = copy.deepcopy(pr)
    value = getattr(trial, member)
    key = next(iter(value))
    if member in {"own", "standing_unknowns"}:
        value[key].append((.01, .02) if member == "own" else "deciding")
    elif member == "standing_rows":
        value[key]["seats"]["implementers"][0]["lines"] += 1
    elif member in {"logins", "account_choices"}:
        value[key] = "chatgpt:work"
    else:
        value[key] += 1
    assert room_value(trial) != original
    assert room_value(parent) == room_value(sibling) == original
    assert pr == problem_before


def test_trial_clone_preserves_deepcopy_aliases_and_dictionary_order():
    pr, room = trial_room()
    parts = room.own[next(iter(room.own))]
    row = room.standing_rows[pr["programs"][0]["key"]]
    row["shared_parts"] = parts
    row["ordered"] = {"second": 2, "first": 1}
    expected = copy.deepcopy(room)
    trial = room.clone_for_trial()
    assert room_value(trial) == room_value(expected)
    copied_parts = trial.own[next(iter(trial.own))]
    copied_row = trial.standing_rows[pr["programs"][0]["key"]]
    assert copied_parts is copied_row["shared_parts"]
    assert copied_parts is not parts
    assert list(copied_row["ordered"]) == ["second", "first"]
    copied_parts.append((.1, .2))
    assert copied_row["shared_parts"][-1] == (.1, .2)
    assert parts == expected.own[next(iter(expected.own))]


def test_trial_clone_fleet_memo_is_private_and_problem_only():
    pr, parent = trial_room()
    problem_before = copy.deepcopy(pr)
    trial, sibling = parent.clone_for_trial(), parent.clone_for_trial()
    p = pr["programs"][0]
    end = pr["periods"][0]["end"]
    trial.release(p)
    trial.select_fleet("chatgpt:work")
    for window in parent.fleet.windows:
        expected = loop.ChatGPTFleet(pr).standing_for(window, p, end)
        actual = trial.fleet.standing_for(window, p, end)
        assert actual == expected
        assert not parent.fleet._standing and not sibling.fleet._standing
        assert parent.fleet.standing_for(window, p, end) == expected
        # A previously warmed cache must also be copied, including nested groups.
        warmed = parent.clone_for_trial()
        key = (window["id"], p["key"], end)
        assert warmed.fleet._standing == parent.fleet._standing
        assert warmed.fleet._standing is not parent.fleet._standing
        warmed.fleet._standing[key][1].append({"mean": 100, "p90": 100})
        assert parent.fleet._standing[key] == expected
        parent.fleet._standing.clear()
    assert pr == problem_before


def test_trial_clone_adopt_keeps_the_existing_transfer_contract():
    _pr, room = trial_room()
    trial = room.clone_for_trial()
    original_external, fleet = room.original_external, room.fleet
    trial.original_external["trial only"] = 1
    trial.external_committed["accepted"] = 2
    room.adopt(trial)
    adopted = ("used", "own", "counts", "logins", "slots", "account_choices",
               "standing_unknowns", "cap_taken", "standing_rows", "fleet_account",
               "external_committed")
    assert all(getattr(room, name) is getattr(trial, name) for name in adopted)
    assert room.original_external is original_external
    assert "trial only" not in room.original_external
    assert room.fleet is fleet and room.fleet is not trial.fleet


def test_trial_clone_does_not_walk_problem_data_or_rebook(monkeypatch):
    class CopyTrap(dict):
        def __deepcopy__(self, memo):
            raise AssertionError("a trial copied read-only problem data")
    pr, room = trial_room()
    pr["programs"][0]["demand"] = CopyTrap(pr["programs"][0]["demand"])
    def forbidden(*args, **kwargs):
        raise AssertionError("a trial rebooked standing work")
    monkeypatch.setattr(loop.FillRoom, "__init__", forbidden)
    trial = room.clone_for_trial()
    assert trial.problem is pr
    assert trial.fleet.problem is pr


def fill_trace(pr, entrypoint, monkeypatch, *, legacy=False, smaller=False):
    """Compare the entire answer and every ordered take call to the old copy."""
    clone = loop.FillRoom.clone_for_trial
    take = loop.FillRoom.take
    trace, clones = [], []
    def clone_room(self):
        clones.append(1)
        return copy.deepcopy(self) if legacy else clone(self)
    def take_seat(self, p, ladder, seat, hours, **kwargs):
        result = take(self, p, ladder, seat, hours, **kwargs)
        trace.append(copy.deepcopy((p["key"], ladder, seat, hours, kwargs, result)))
        return result
    with monkeypatch.context() as patch:
        patch.setattr(loop.FillRoom, "clone_for_trial", clone_room)
        patch.setattr(loop.FillRoom, "take", take_seat)
        room = loop.FillRoom(pr)
        if smaller:
            room.select_fleet("chatgpt:work")
            room.logins["chatgpt"] = "chatgpt:work"
            room.account_choices[pr["programs"][1]["key"], "chatgpt"] = "chatgpt:work"
        if entrypoint == "fill_program":
            answer = loop.fill_program(pr, pr["programs"][0], room)
        elif entrypoint == "extras_pools":
            answer = loop.extras_pools(pr, room, [])
        elif entrypoint == "greedy_fill":
            answer = loop.greedy_fill(pr)
        else:
            answer = plan._extras_pairs(pr)
    if isinstance(answer, set):
        answer = sorted(answer)
    return json.dumps(answer, sort_keys=True, separators=(",", ":")), trace, len(clones), room_value(room)


@pytest.mark.parametrize("entrypoint", ["fill_program", "extras_pools", "greedy_fill", "_extras_pairs"])
def test_trial_clone_call_sites_keep_every_trial_and_answer(entrypoint, monkeypatch):
    pr = fleet_problem(used=0)
    p = pr["programs"][0]
    p["audit_level_fixed"] = None
    p["audit_levels"] = [{"level": level, "q": q} for level, q in
                         (("thorough", 1), ("standard", .9), ("light", .8))]
    p["options"] = [{"audit_level": level["level"], "eta": {"support": factor}}
                    for level, factor in zip(p["audit_levels"], (100, 50, .1))]
    p["ladders"]["support"] = {
        "roles": ["navigator"], "seats": copy.deepcopy(p["ladders"]["implementers"]["seats"])}
    key = next(iter(p["prices"]))
    p["prices"][key.replace("|implementers", "|support")] = copy.deepcopy(p["prices"][key])
    queued = copy.deepcopy(pr["programs"][1])
    queued.update(key="queued", state="queued", queue_place=3, hard=False)
    queued["current"].update(lines=0, seats={}, logins={})
    pr["programs"].append(queued)
    pr["programs"][1]["preview_only"] = True
    before = copy.deepcopy(pr)
    expected = fill_trace(pr, entrypoint, monkeypatch, legacy=True)
    actual = fill_trace(pr, entrypoint, monkeypatch)
    assert actual == expected
    assert actual[1] and actual[2] > 0
    if entrypoint in {"fill_program", "greedy_fill"}:
        answer = json.loads(actual[0])
        row = answer if entrypoint == "fill_program" else answer["programs"][0]
        assert row["audit_level"] == "light"
    assert pr == before


def test_trial_clone_smaller_line_retries_keep_every_trial_and_answer(monkeypatch):
    pr = fleet_problem(used=0)
    p = pr["programs"][0]
    p.update(max_lines=3, hard=False)
    p["rule"]["lines"] = 3
    pr["windows"][1]["used"] = 91
    before = copy.deepcopy(pr)
    expected = fill_trace(pr, "fill_program", monkeypatch, legacy=True, smaller=True)
    actual = fill_trace(pr, "fill_program", monkeypatch, smaller=True)
    assert actual == expected
    assert json.loads(actual[0])["lines"] == 1
    assert actual[2] > 3
    assert pr == before
