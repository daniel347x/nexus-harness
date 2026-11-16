"""G1 contract checks. External commands are recorded, never really invoked."""
import copy
import importlib
import json
from pathlib import Path
import subprocess
import sys
import types

import pytest

import oc_allocator
import oc_allocator_loop as loop


FIXTURE = Path(__file__).parent / "fixtures" / "allocator" / "loop" / "look.json"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    def forbidden(*args, **kwargs):
        raise AssertionError(f"unexpected real external call: {args}")
    monkeypatch.setattr(loop, "_launch", forbidden)
    monkeypatch.setattr(loop.subprocess, "run", forbidden)


@pytest.fixture
def fixture():
    return json.loads(FIXTURE.read_text())


def seeded(f, *, running=False):
    state = loop.initial_state()
    state["programs"]["[ap:EXAMPLE]"] = {
        "state": "running" if running else "queued", "lines": 1 if running else 0,
        "seats": {}, "audit_level": "standard", "since": f["now"] - 86400}
    state["pools"] = {w["account"]: {"unfilled_looks": 1} for w in f["windows"]}
    return state


def problem(f, state=None):
    state = state if state is not None else seeded(f)
    p = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    loop.apply_rules(p, state)
    return p, state


def run_fixture(f, tmp_path, *, state=None, **kwargs):
    return loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                             state if state is not None else seeded(f), tmp_path, f["now"], **kwargs)


def free_preferred(f):
    f["windows"][0]["used"] = 0
    f["windows"][0]["pace"]["projected_at_reset"] = 50
    return f


def duplicate_program(f, key="[ap:SECOND]", place=2):
    p = copy.deepcopy(f["programs"]["programs"][0])
    p.update(key=key, program=key, words="second queue entry", queue_place=place)
    p["start"][1] = key
    f["programs"]["programs"].append(p)
    f["prices"]["programs"][key] = copy.deepcopy(f["prices"]["programs"]["[ap:EXAMPLE]"])
    return p


@pytest.mark.parametrize("class_name,reset,expected", [
    ("ordinary", 18, "waiting"), ("ordinary", 96, "starting"),
    ("critical", 18, "starting"), ("critical", 96, "starting"),
])
def test_dans_twelve_line_hour_example(fixture, class_name, reset, expected):
    fixture["windows"][0]["resets_at"] = fixture["now"] + reset * 3600
    p = fixture["programs"]["programs"][0]
    p.update({"class": class_name, **fixture["programs"]["language"]["classes"][class_name]})
    pr, _ = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == expected
    if expected == "waiting":
        assert row["wait"]["reason"] == "patience"
        assert row["wait"]["until"] == fixture["windows"][0]["resets_at"]
    else:
        assert row["seats"]["implementers"][0]["agent"] == "glm53sub-max"


def test_expiring_room_beats_ladder_order_and_speed(fixture):
    free_preferred(fixture)
    seats = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"]
    seats[1].update(q=1, tier="preferred")
    fixture["windows"][0]["resets_at"] = fixture["now"] + 6 * 86400
    fixture["windows"][1]["resets_at"] = fixture["now"] + 24 * 3600
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["speed"][seats[0]["seat"]] = 3
    p, _ = problem(fixture)
    assert loop.greedy_fill(p)["programs"][0]["seats"]["implementers"][0]["agent"] == "glm53sub-max"
    seats[1].update(q=0.8, tier="acceptable")
    p, _ = problem(fixture)
    assert loop.greedy_fill(p)["programs"][0]["seats"]["implementers"][0]["agent"] == "sol61-xhigh"


def test_credits_debt_depth_and_no_pause_reset(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    wid = fixture["windows"][0]["id"]
    rate = loop.line_rate(p["windows"][0], fixture["now"], .95) / 3
    loop.update_credits(p, state, {"[ap:EXAMPLE]": {wid: 20}}, since=fixture["now"] - 3600)
    assert state["programs"]["[ap:EXAMPLE]"]["credit_units"][wid] == pytest.approx(rate - 20)
    debt = state["programs"]["[ap:EXAMPLE]"]["credit_units"][wid]
    state["programs"]["[ap:EXAMPLE]"]["state"] = "paused"
    loop.update_credits(p, state, {}, since=fixture["now"] - 3600)
    assert state["programs"]["[ap:EXAMPLE]"]["credit_units"][wid] == pytest.approx(debt + rate)
    loop.update_credits(p, state, {}, since=fixture["now"] - 100 * 3600)
    assert state["programs"]["[ap:EXAMPLE]"]["credit_hours"][wid] == pytest.approx(24)
    assert all("5h" not in key for key in state["programs"]["[ap:EXAMPLE]"]["credit_hours"])


@pytest.mark.parametrize("delta,lines", [(-3.999, 2), (-4, 1), (3.999, 2), (4, 3)])
def test_throttle_threshold_and_one_step(fixture, delta, lines):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPLE]"]
    wid = fixture["windows"][0]["id"]
    saved.update(lines=2, credit_hours={wid: delta}, credit_at_last_change={wid: 0}, credit_rates={wid: 1})
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == lines


def test_throttle_hysteresis_and_dans_hold(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPLE]"]
    wid = fixture["windows"][0]["id"]
    saved.update(lines=2, credit_hours={wid: -8}, credit_at_last_change={wid: -4}, credit_rates={wid: 1})
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == 1
    saved.update(lines=1, credit_at_last_change={wid: -8})
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == 1
    fixture["programs"]["programs"][0]["hold_lines"] = 2
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == 2


@pytest.mark.parametrize("hours,old,pauses", [(3, 2, False), (3.001, 2, True), (4, 4, False), (4, 5, False)])
def test_turn_measured_threshold_and_rising(fixture, hours, old, pauses):
    free_preferred(fixture)
    duplicate_program(fixture)
    w = fixture["windows"][0]
    width_hours = w["seconds"] / 3600
    elapsed_hours = width_hours - (w["resets_at"] - fixture["now"]) / 3600
    w["used"] = .95 * w["limit"] * (elapsed_hours + hours) / width_hours
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPLE]"])
    state["pools"][w["account"]]["ahead_hours_last"] = old
    p, _ = problem(fixture, state)
    assert bool(p["programs"][1]["rule"].get("pause")) == pauses
    assert not p["programs"][0]["rule"].get("pause")


@pytest.mark.parametrize("basis", ["stale", "estimate"])
def test_stale_and_forecast_never_pause(fixture, basis):
    free_preferred(fixture)
    fixture["windows"][0].update(used=150, basis=basis, committed_p90=100)
    fixture["windows"][0]["pace"]["projected_at_reset"] = 99999
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    assert not p["programs"][0]["rule"].get("pause")
    row = loop.greedy_fill(p)["programs"][0]
    assert row["state"] == "running"
    assert row["lines"] >= 1


@pytest.mark.parametrize("used,watch", [(89.999, False), (90, True)])
def test_window_watch_no_pause_no_increase(fixture, used, watch):
    free_preferred(fixture)
    w = copy.deepcopy(fixture["windows"][0])
    w.update(id="chatgpt:personal/5h", kind="rolling_5h", resets_at=None, seconds=18000, used=used)
    fixture["windows"].append(w)
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    assert bool(p["programs"][0]["rule"]["watch"]) == watch
    assert not p["programs"][0]["rule"].get("pause")
    fixture["windows"][0]["used"] = 95
    p, _ = problem(fixture, state)
    assert not p["programs"][0]["rule"]["watch"] if not watch else True


@pytest.mark.parametrize("commit,pauses", [(0, False), (.001, True)])
def test_hard_cap_at_one_hundred_not_ninety_five(fixture, commit, pauses):
    state = seeded(fixture, running=True)
    fixture["prices"]["committed_p90"][fixture["windows"][0]["id"]] = commit
    p, _ = problem(fixture, state)
    assert (p["programs"][0]["rule"].get("pause") == "hard_cap") == pauses


def test_program_cap_and_halt(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    fixture["programs"]["programs"][0]["cap"] = {"chatgpt": 5}
    state["programs"]["[ap:EXAMPLE]"]["cap_spend"] = {fixture["windows"][0]["id"]: 5}
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["pause"] == "cap"
    fixture["programs"]["programs"][0]["cap"] = None
    state["programs"]["[ap:EXAMPLE]"]["state"] = "halted"
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["pause"] == "halt"


def test_two_unfilled_looks_and_one_start_per_pool(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    state = seeded(fixture)
    for pool in state["pools"].values():
        pool["unfilled_looks"] = 0
    p, _ = problem(fixture, state)
    assert not any(r["state"] == "starting" for r in loop.greedy_fill(p)["programs"])
    p, _ = problem(fixture, state)
    rows = loop.greedy_fill(p)["programs"]
    assert sum(r["state"] == "starting" for r in rows) == 1


@pytest.mark.parametrize("projected,expected", [(899.99, 2), (900, 0)])
def test_unfilled_threshold(fixture, projected, expected):
    fixture["windows"][1]["pace"]["projected_at_reset"] = projected
    p, state = problem(fixture)
    assert state["pools"]["zai:main"]["unfilled_looks"] == expected


def test_extras_only_when_no_queue_and_not_hard(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    row = loop.greedy_fill(p)["programs"][0]
    assert row["lines"] == 2
    assert row["why"].startswith("Extras")
    fixture["programs"]["programs"][0]["hard"] = True
    p, _ = problem(fixture, state)
    assert loop.greedy_fill(p)["programs"][0]["lines"] == 1


@pytest.mark.parametrize("change", [
    {"verb": "run", "lines": 3},
    {"verb": "run", "lines": 2, "held_by_dan": True},
    {"verb": "run", "seats": {"implementer, quick worker": [{"agent": "sol61-xhigh", "lines": 2},
                                                            {"agent": "glm53sub-max", "lines": 1}],
                              "adjudicator, focused auditor": [{"agent": "opus55-max"}]},
     "audit_level": "standard", "conductor": "opus55-max"},
    {"verb": "pause", "until": "the Claude pool is back on its line"},
    {"verb": "halt"}, {"verb": "stop"},
])
def test_steer_exact_inverse(change):
    change = {**change, "program": "[ap:EXAMPLE]", "words": "conversation view",
              "why": "ordinary sets its bucket; flexible admits acceptable seats",
              "look": "2026-11-16 15:45"}
    line = loop.compose_steer(change)
    assert loop.parse_steer(line) == change
    assert "🎛️ ALLOCATOR · " in line


def test_dwell_and_payback(fixture):
    free_preferred(fixture)
    p, _ = problem(fixture, seeded(fixture, running=True))
    p = p["programs"][0]
    old = {"implementers": [{"agent": "glm53sub-max", "seat": "glm-5.3@max", "lines": 1}]}
    p["current"].update(seats=old, audit_level="standard", since=fixture["now"] - 6 * 3600 + 1)
    row = loop.row_template(p)
    row["seats"] = {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}
    assert loop.keep_stable(copy.deepcopy(row), p, fixture["programs"]["language"]["defaults"],
                            fixture["now"])["seats"] == old
    p["current"]["since"] -= 1
    assert loop.keep_stable(copy.deepcopy(row), p, fixture["programs"]["language"]["defaults"],
                            fixture["now"])["seats"] != old
    cfg = {**fixture["programs"]["language"]["defaults"], "kappa_line_hours": 1.2}
    assert loop.keep_stable(copy.deepcopy(row), p, cfg, fixture["now"])["seats"] == old


@pytest.mark.parametrize("mode,frozen,acting_on,expected", [
    ("dry_run", False, [], 0), ("acting", True, ["*"], 0),
    ("acting", False, ["[ap:EXAMPLE]"], 1), ("acting", False, ["*"], 2),
])
def test_modes_no_external_actions_outside_grant(fixture, tmp_path, monkeypatch,
                                                mode, frozen, acting_on, expected):
    free_preferred(fixture)
    duplicate_program(fixture)
    fixture["running"]["sessions"] = [
        {"sid": "s1", "program": "[ap:EXAMPLE]", "seat_role": "implementer"},
        {"sid": "s2", "program": "[ap:SECOND]", "seat_role": "implementer"}]
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPLE]"])
    state.update(mode=mode, frozen=frozen, acting_on=acting_on)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append((args, text)) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == expected
    assert all(c[0][0] == "steer" and "--writes" in c[0] and "--record" in c[0] for c in calls)
    assert len({a["key"] for a in record["actions"]}) == len(record["actions"])
    assert read_json(tmp_path / "state.json")["mode"] == mode
    if mode == "dry_run" or frozen:
        assert "nothing was sent or launched" in cockpit
    assert "why:" in cockpit


def read_json(path):
    return json.loads(path.read_text())


def test_dwell_prevents_second_line_then_allows(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPLE]"]
    saved["last_steer_at"] = fixture["now"] - 45 * 60 + 1
    state.update(mode="acting", acting_on=["*"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda *args: calls.append(args) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    run_fixture(fixture, tmp_path, state=state)
    assert calls == []
    saved["last_steer_at"] -= 1
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1


def test_crash_never_resends_and_state_is_last(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    loop.atomic_json(tmp_path / "state.json", state)
    original = (tmp_path / "state.json").read_bytes()
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda *args: calls.append(args) or
                        {"exit_code": 5, "stdout": "NOT confirmed", "stderr": "", "error": None})
    def crash(at):
        if at == "after_action":
            raise RuntimeError("simulated power loss")
    with pytest.raises(RuntimeError):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    assert (tmp_path / "state.json").read_bytes() == original
    assert len(calls) == 1
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    assert list((tmp_path / "looks").glob("*.json"))


def test_start_dry_run_first_refusal_and_never_resend(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    calls = []
    def invoke(args, text=None):
        calls.append(args)
        return {"exit_code": 0, "stdout": "LAUNCHED [ap:NEWROOT]", "stderr": ""}
    monkeypatch.setattr(loop, "_launch", invoke)
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 2
    assert calls[0][-1] == "--dry-run"
    assert "--dry-run" not in calls[1]
    assert calls[1] == fixture["programs"]["programs"][0]["start"]
    assert saved["programs"]["[ap:EXAMPLE]"]["started_root"] == "[ap:NEWROOT]"
    run_fixture(fixture, tmp_path, state=saved)
    assert len([args for args in calls if args[0] == "launch"]) == 2
    assert calls[-1][0] == "steer"  # Its first run line belongs to the next look.


def test_dry_run_and_frozen_start_only_preview(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "preview", "stderr": ""})
    record, _, _ = run_fixture(fixture, tmp_path)
    assert len(calls) == 1 and calls[0][-1] == "--dry-run"
    assert all(not a["attempted"] for a in record["actions"])
    calls.clear()
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"], frozen=True)
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1 and calls[0][-1] == "--dry-run"


def test_start_refused_stays_queued(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 2, "stdout": "", "stderr": "missing authority"})
    record, saved, _ = run_fixture(fixture, tmp_path)
    assert len(calls) == 1 and calls[0][-1] == "--dry-run"
    assert "missing authority" in " ".join(record["allocation"]["needs_you"])
    assert saved["programs"]["[ap:EXAMPLE]"]["state"] == "queued"


def test_flock_second_look_writes_nothing(tmp_path):
    with loop.LookLock(tmp_path):
        with pytest.raises(BlockingIOError):
            with loop.LookLock(tmp_path):
                pass
    assert list(tmp_path.iterdir()) == [tmp_path / "lock"]


def test_undo_pins_six_hours_and_modes_print_one_line(fixture, tmp_path, capsys, monkeypatch):
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPLE]"]["previous_allocation"] = {"lines": 1, "seats": {},
                                                               "audit_level": "standard"}
    p, _ = problem(fixture, state)
    state["last_allocation"] = "looks/example.json"
    loop.atomic_json(tmp_path / "looks/example.json", {"allocation": {"programs": []}, "problem": p})
    loop.atomic_json(tmp_path / "state.json", state)
    monkeypatch.setattr(loop.time, "time", lambda: fixture["now"])
    for args in (["act", "[ap:EXAMPLE]"], ["freeze"], ["go"], ["undo", "[ap:EXAMPLE]"]):
        assert loop.main(args) == 0
        assert len(capsys.readouterr().out.strip().splitlines()) == 1
    saved = read_json(tmp_path / "state.json")
    assert saved["programs"]["[ap:EXAMPLE]"]["pinned_until"] == fixture["now"] + 6 * 3600


def test_timer_temporary_units_and_stubbed_systemctl(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "UNIT_DIR", tmp_path / "units")
    calls = []
    monkeypatch.setattr(loop.subprocess, "run", lambda args, **kw:
                        calls.append(args) or types.SimpleNamespace(returncode=0, stdout="timer status", stderr=""))
    assert loop.timer("install") == 0
    service = (loop.UNIT_DIR / "opencode-allocator.service").read_text()
    schedule = (loop.UNIT_DIR / "opencode-allocator.timer").read_text()
    assert "allocator run" in service
    assert "*:00,15,30,45:00" in schedule
    assert loop.timer("status") == 0
    assert loop.timer("remove") == 0
    assert not list(loop.UNIT_DIR.iterdir())
    assert calls and all(args[:2] == ["systemctl", "--user"] for args in calls)


def test_build_problem_one_adapter_and_flat_ninety_five(fixture):
    raw = copy.deepcopy(fixture["windows"])
    for w in raw:
        for new, old in (("limit", "size"), ("resets_at", "reset"), ("seconds", "width")):
            w[old] = w.pop(new)
    state = seeded(fixture)
    p = loop.build_problem(raw, fixture["programs"], fixture["prices"], state, fixture["now"])
    assert all("limit" in w and "size" not in w for w in p["windows"])
    w = p["windows"][1]
    assert loop.paced_room(w, w["resets_at"], fixture["now"], .95) == 950
    assert loop.paced_room(w, w["resets_at"] + w["seconds"], fixture["now"], .95) == 1900


def test_rolling_breakpoints_and_first_use():
    w = {"seconds": 18000, "used": 50, "observed_at": 0, "calls": [{"at": -100, "amount": 50}]}
    assert loop.rolling_peak(w, 60, 0, 21600) <= 100
    w["opens_at_first_use"] = True
    assert loop.rolling_peak(w, 60, 0, 21600) == 110


def test_same_inputs_same_bytes(fixture, tmp_path):
    p, _ = problem(fixture)
    assert loop.canonical(loop.greedy_fill(p)) == loop.canonical(loop.greedy_fill(copy.deepcopy(p)))
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    one = run_fixture(fixture, a)[0]["allocation"]
    two = run_fixture(copy.deepcopy(fixture), b)[0]["allocation"]
    assert loop.canonical(one) == loop.canonical(two)


def test_role_seats_keep_role_exceptions_out_of_ladder_namespace(fixture):
    free_preferred(fixture)
    program = fixture["programs"]["programs"][0]
    block = copy.deepcopy(program["ladders"]["implementers"])
    block.update(roles=["quick worker"], ladder="implementers")
    block["seats"] = [block["seats"][1]]
    block["seats"][0].update(q=1, tier="preferred")
    program["role_overrides"] = {"quick worker": block}
    pr, _ = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert set(row["seats"]) == {"implementers"}
    assert row["role_seats"]["quick worker"][0]["agent"] == "glm53sub-max"
    row["state"] = "running"
    change = loop.change_for(row, pr["programs"][0], fixture["now"])
    assert "quick worker" in change["seats"]
    assert "implementer" in change["seats"]
    assert "implementer, quick worker" not in change["seats"]


def test_family_rule_and_seat_caps(fixture):
    free_preferred(fixture)
    program = fixture["programs"]["programs"][0]
    impl = program["ladders"]["implementers"]["seats"][0]
    program["ladders"]["deciding"] = {
        "roles": ["adjudicator"], "strict": False, "exposure": 1,
        "seats": [copy.deepcopy(impl)]}
    program["rules"] = {"deciding_ladders": ["deciding"]}
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][
        impl["seat"] + "|deciding"] = copy.deepcopy(
            fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][impl["seat"] + "|implementers"])
    fixture["programs"]["programs"][0]["class"] = "critical"
    fixture["programs"]["programs"][0]["patience_hours"] = 12
    pr, _ = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["seats"]["implementers"][0]["seat"] != row["seats"]["deciding"]["seat"]
    fixture["programs"]["seat_caps"]["zai"] = 0
    pr, _ = problem(fixture)
    assert loop.greedy_fill(pr)["programs"][0]["state"] == "waiting"


def test_window_watch_really_blocks_an_increase(fixture):
    free_preferred(fixture)
    w = copy.deepcopy(fixture["windows"][0])
    w.update(id="chatgpt:personal/five", kind="rolling_5h", resets_at=None, seconds=18000, used=90)
    fixture["windows"].append(w)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPLE]"].update(credit_hours={wid: 4}, credit_rates={wid: 1})
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["lines"] == 1
    assert not pr["programs"][0]["rule"].get("pause")
    assert loop.greedy_fill(pr)["programs"][0]["lines"] == 1


def test_hard_cap_pauses_lowest_first_not_every_program(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPLE]"])
    w = fixture["windows"][0]
    w["used"] = 99
    w["committed_p90"] = 2
    fixture["prices"]["programs"]["[ap:SECOND]"]["committed_p90"] = {w["id"]: 2}
    pr, _ = problem(fixture, state)
    assert pr["programs"][1]["rule"].get("pause") == "hard_cap"
    assert not pr["programs"][0]["rule"].get("pause")


def test_strict_never_sends_seat_or_audit_fields(fixture):
    free_preferred(fixture)
    program = fixture["programs"]["programs"][0]
    program["care"] = "strict"
    program["ladders"]["implementers"]["strict"] = True
    pr, _ = problem(fixture, seeded(fixture, running=True))
    row = loop.greedy_fill(pr)["programs"][0]
    row["audit_level"] = "thorough"
    change = loop.change_for(row, pr["programs"][0], fixture["now"])
    assert "seats" not in change and "audit_level" not in change


def test_no_price_or_solver_never_pauses_running_work(fixture):
    state = seeded(fixture, running=True)
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"] = {}
    pr, _ = problem(fixture, state)
    allocation = loop.decide(pr, {"programs": [{"key": "[ap:EXAMPLE]", "seats": {},
                                              "audit_level": "standard"}]})
    assert allocation["decider"] == "last"
    assert allocation["programs"][0]["state"] == "running"
    assert allocation["programs"][0]["lines"] > 0


def test_stale_statements_reader_uses_last_good(tmp_path, monkeypatch):
    data = {"schema": "allocator-statements/1", "read_at": 10}
    loop.atomic_json(tmp_path / "statements.json", data)
    monkeypatch.setattr(loop, "_launch", lambda *args: (_ for _ in ()).throw(ValueError("unreachable")))
    assert loop.read_statements(tmp_path) == data


def test_stale_statements_show_age_and_need_you_not_pause(fixture, tmp_path):
    free_preferred(fixture)
    fixture["programs"]["statements_read_at"] = fixture["now"] - 3601
    state = seeded(fixture, running=True)
    fixture["programs"]["programs"][0]["hard"] = True
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert "statements are" in " ".join(record["allocation"]["needs_you"])
    assert record["allocation"]["programs"][0]["state"] == "running"


def test_line_count_mapping_counts_fanout_not_support(fixture):
    state = loop.initial_state()
    fixture["running"]["sessions"] = [
        {"program": "[ap:EXAMPLE]", "sid": "one", "seat_role": "implementer"},
        {"program": "[ap:EXAMPLE]", "sid": "two", "seat_role": "implementer"},
        {"program": "[ap:EXAMPLE]", "sid": "three", "seat_role": "adjudicator"}]
    loop.observe(fixture["programs"], fixture["running"], state)
    assert state["programs"]["[ap:EXAMPLE]"]["observed_lines"] == 2
    loop.observe(fixture["programs"], fixture["running"], state, {"[ap:EXAMPLE]": {"lines": 7}})
    assert state["programs"]["[ap:EXAMPLE]"]["observed_lines"] == 7


def test_nonqueue_running_program_is_never_steered(fixture, tmp_path, monkeypatch):
    fixture["running"]["sessions"] = [{"program": "[ap:OUTSIDE]", "sid": "outside", "seat_role": "implementer"}]
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None:
                        calls.append(args) or {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert any(p["state"] == "not_on_queue" for p in record["allocation"]["programs"])
    assert not any("[ap:OUTSIDE]" in args for args in calls)


def test_mode_commands_do_not_change_dans_statements(fixture, tmp_path):
    path = tmp_path / "statements.json"
    loop.atomic_json(path, {"written": "by Dan"})
    original = path.read_bytes()
    assert loop.main(["act", "--all"]) == 0
    assert loop.main(["freeze"]) == 0
    assert loop.main(["go"]) == 0
    assert path.read_bytes() == original


def test_run_exit_codes_with_fixture_and_busy_lock(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "read_live", lambda *args: (
        fixture["windows"], fixture["programs"], fixture["prices"], fixture["running"], {}, fixture["now"]))
    assert loop.main_run([]) == 0
    with loop.LookLock(tmp_path):
        before = (tmp_path / "state.json").read_bytes()
        assert loop.main_run([]) == 3
        assert (tmp_path / "state.json").read_bytes() == before
    monkeypatch.setattr(loop, "read_live", lambda *args: (
        [], fixture["programs"], fixture["prices"], fixture["running"], {}, fixture["now"]))
    assert loop.main_run([]) == 2


def test_verb_table_help_and_missing_handlers(capsys, monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as exit_info:
        oc_allocator.main(["--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    for verb in ("pools", "check", "solve", "run", "programs", "price", "setup", "act", "freeze",
                 "go", "undo", "timer", "status", "why", "what-if", "pin", "never", "hold", "set", "replay"):
        assert verb in help_text
    assert oc_allocator.main(["setup"]) == 2
    assert "setup: not built yet (G3)" in capsys.readouterr().out
    assert oc_allocator.main(["setup", "--help"]) == 0
    for verb in ("run", "act", "freeze", "go", "undo", "timer"):
        with pytest.raises(SystemExit) as exit_info:
            oc_allocator.main([verb, "--help"])
        assert exit_info.value.code == 0
    file = tmp_path / "problem.json"
    loop.atomic_json(file, {"schema": "seat-allocation-problem/2"})
    assert oc_allocator.main(["solve", "--file", str(file)]) == 2
    assert oc_allocator.main(["solve", "--file=" + str(file)]) == 2
    assert "solve: not built yet (G3)" in capsys.readouterr().out


def test_lazy_dispatch_handler_calling_convention(monkeypatch):
    actual = importlib.import_module
    seen = []
    modules = {
        "oc_allocator_compile": types.SimpleNamespace(main=lambda args: seen.append(args) or 7),
        "oc_allocator_cockpit": types.SimpleNamespace(main=lambda args: seen.append(args) or 8),
    }
    monkeypatch.setattr(importlib, "import_module", lambda name: modules[name] if name in modules else actual(name))
    assert oc_allocator.main(["programs", "--json"]) == 7
    assert seen.pop() == ["--json"]
    assert oc_allocator.main(["set", "[ap:EXAMPLE]", "care", "open"]) == 8
    assert seen.pop() == ["set", "[ap:EXAMPLE]", "care", "open"]
