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
    actual = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", lambda name: types.SimpleNamespace(
        solve=lambda *a, **kw: {"status": "no_solver"}) if name == "oc_allocator_plan" else actual(name))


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
    f["windows"][0]["pace"]["projected_percent_at_reset"] = {"h1": 50, "h6": 50, "h24": 50}
    return f


def duplicate_program(f, key="[ap:SECOND]", place=2):
    p = copy.deepcopy(f["programs"]["programs"][0])
    p.update(key=key, program=key, words="second queue entry", queue_place=place)
    p["start"][1] = key
    f["programs"]["programs"].append(p)
    f["prices"]["programs"][key] = copy.deepcopy(f["prices"]["programs"]["[ap:EXAMPLE]"])
    return p


@pytest.fixture
def real_pace_fixture(fixture):
    """Build the fixture through the actual attach_pace producer."""
    from usage_db_quota import _pace_from_segment
    free_preferred(fixture)
    for w in fixture["windows"]:
        w["pace"] = _pace_from_segment(
            [(fixture["now"] - 86400, 50, w["resets_at"]),
             (fixture["now"], 50, w["resets_at"])],
            now=fixture["now"], resets_at=w["resets_at"], percent_now=50,
            limit_value=w["limit"], aim=95)
    return fixture


def test_real_pace_starts_on_second_look_and_records_range(real_pace_fixture):
    f = real_pace_fixture
    duplicate_program(f)
    state = seeded(f)
    state["pools"] = {}
    pr, _ = problem(f, state)
    assert not pr["programs"][0]["rule"]["start_pools"]
    assert not any(r["state"] == "starting" for r in loop.greedy_fill(pr)["programs"])
    pr, _ = problem(f, state)
    assert pr["programs"][0]["rule"]["start_pools"] == ["chatgpt:personal", "zai:main"]
    allocation = loop.greedy_fill(pr)
    assert sum(r["state"] == "starting" for r in allocation["programs"]) == 1
    assert all(p["lands"] == [50, 50] for p in allocation["pools"])


def test_real_pace_extras_when_nothing_queued(real_pace_fixture):
    f = real_pace_fixture
    pr, _ = problem(f, seeded(f, running=True))
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["lines"] == 2
    assert row["why"].startswith("Extras:")


@pytest.mark.parametrize("unit,limit", [("credits", 140000), ("usd", 20)])
@pytest.mark.parametrize("high,expected", [(89.999, 2), (90, 0), (105, 0), (None, 0)])
def test_real_pace_unfilled_is_high_percent_not_native_units(real_pace_fixture, unit, limit,
                                                           high, expected):
    f = real_pace_fixture
    w = f["windows"][1]
    w.update(unit=unit, limit=limit)
    w["pace"]["projected_percent_at_reset"] = (
        {"h1": 10, "h6": high, "h24": 50} if high is not None else
        {"h1": None, "h6": None, "h24": None})
    pr, state = problem(f)
    assert state["pools"][w["account"]]["unfilled_looks"] == expected
    pool = next(p for p in loop.greedy_fill(pr)["pools"] if p["account"] == w["account"])
    assert pool["lands"] == ([10, high] if high is not None else [None, None])


def test_cash_day_landing_reuses_daily_burn_reader(fixture):
    w = {"id": "openrouter:main/cash_day", "account": "openrouter:main",
         "pool": "openrouter", "source_id": "cash_day", "kind": "cash", "period": "daily",
         "unit": "usd", "size": 20, "used": 2, "reset": fixture["now"] + 43200,
         "width": 86400, "basis": "measured",
         "pace": {"burn_per_day": {"d1": {"rate": 4}, "d7": {"rate": 8}}}}
    fixture["windows"].append(w)
    pr, _ = problem(fixture)
    pool = next(p for p in loop.greedy_fill(pr)["pools"] if p["account"] == w["account"])
    assert pool["lands"] == [20, 30]
    assert pool["state"] == "free"


def test_selected_entry_without_start_yields_pool_to_next(real_pace_fixture, tmp_path, monkeypatch):
    f = real_pace_fixture
    duplicate_program(f)
    f["programs"]["programs"][0]["start"] = None
    # Isolate A2 from the broken landing gate in the counterfactual runtime.
    pr, _ = problem(f)
    for p in pr["programs"]:
        p["rule"]["start_pools"] = ["chatgpt:personal", "zai:main"]
    preview = loop.greedy_fill(pr)
    assert preview["programs"][0]["state"] == "waiting"
    assert preview["programs"][1]["state"] == "starting"
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda arguments, *args, **kw:
                        calls.append(arguments) or {"exit_code": 0, "stdout": "", "stderr": ""})
    record, _, _ = run_fixture(f, tmp_path)
    rows = record["allocation"]["programs"]
    assert rows[0]["state"] == "waiting"
    assert rows[1]["state"] == "starting"
    needs = [line for line in record["allocation"]["needs_you"] if "missing start" in line]
    assert len(needs) == 1
    assert f["programs"]["programs"][0]["words"] in needs[0]
    assert all(word in needs[0] for word in ("launch mode", "authority", "model"))
    assert len(calls) == 1 and calls[0][1] == "[ap:SECOND]" and "--dry-run" in calls[0]
    assert not any(a["attempted"] and not a.get("dry_run") for a in record["actions"])


def test_queued_credit_does_not_bank_before_start(real_pace_fixture, tmp_path, monkeypatch):
    f = real_pace_fixture
    f["programs"]["programs"][0]["hard"] = True
    state = seeded(f)
    state["pools"] = {}
    # Include credit banked by the old loop, not just a brand-new queue entry.
    state["programs"]["[ap:EXAMPLE]"].update(
        credit_hours={w["id"]: 24 for w in f["windows"]},
        credit_units={w["id"]: 10 for w in f["windows"]})
    state["last_look_at"] = f["now"] - 86400
    pr, _ = problem(f, state)
    loop.update_credits(pr, state, {}, since=state["last_look_at"])
    assert set(state["programs"]["[ap:EXAMPLE]"]["credit_units"].values()) == {0}
    state["pools"] = {}
    monkeypatch.setattr(loop, "_launch", lambda *args, **kw:
                        {"exit_code": 0, "stdout": "", "stderr": ""})
    record, state, _ = run_fixture(f, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["state"] == "waiting"
    f["now"] += 900
    record, state, _ = run_fixture(f, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["state"] == "starting"
    saved = state["programs"]["[ap:EXAMPLE]"]
    assert set(saved["credit_units"].values()) == {0}
    assert set(saved["credit_hours"].values()) == {0}
    # Observe the first running look without attributing any time in the queue.
    saved.update(state="running", lines=1)
    f["now"] += 900
    record, _, _ = run_fixture(f, tmp_path, state=state)
    assert record["problem"]["programs"][0]["rule"]["lines"] == 1
    assert record["allocation"]["programs"][0]["lines"] == 1


@pytest.fixture
def native_ledger(tmp_path, monkeypatch):
    """Use the real ledger schema, never the user's ledger or its loader."""
    from usage_db_store import connect, upsert_call, upsert_session
    path = tmp_path / "usage.sqlite"
    db = connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    upsert_session(db, {"id": "cursor-session", "seat_role": "implementer",
                        "program_root": "[ap:EXAMPLE]", "model": "glm-5.3",
                        "thinking_level": "max", "attribution": "fixture"})
    db.commit()
    monkeypatch.setenv("OC_USAGE_DB", str(path))

    def insert(ident, at, cost=10):
        upsert_call(db, {"id": ident, "session_id": "cursor-session", "timestamp": at,
                        "model": "glm-5.3", "thinking_level": "max",
                        "provider": "zai-coding-plan", "billing_account": "main",
                        "glm_credits": cost, "api_proxy_usd": 0.1, "duration_ms": 3600000,
                        "output": 100, "reasoning": 20, "usage_known": 1})
        db.commit()

    yield db, insert
    db.close()


def native_inputs(f, tmp_path):
    paths = {}
    for name in ("windows", "programs", "running"):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(f[name]))
        paths[name] = str(path)
    return paths


def native_look(f, state, directory, paths):
    args = types.SimpleNamespace(now=f["now"], prices=None, usage=None, statements=None, **paths)
    windows, programs, prices, running, counts, now = loop.read_live(args, state)
    return loop.perform_look(windows, programs, prices, running, state, directory, now, counts=counts)


@pytest.mark.parametrize("commit_timing", ["after_look", "during_snapshot"])
def test_late_ledger_call_debits_credit_and_cap_once(real_pace_fixture, native_ledger,
                                                   tmp_path, monkeypatch, commit_timing):
    f = real_pace_fixture
    month = copy.deepcopy(f["windows"][1])
    month.update(id="zai:main/monthly", kind="monthly", limit=2000, seconds=30 * 86400,
                 resets_at=f["now"] + 30 * 86400)
    f["windows"].append(month)
    f["programs"]["programs"][0].update(cap={"zai": 5}, hard=True)
    f["running"]["sessions"] = [{"sid": "cursor-session", "program": "[ap:EXAMPLE]",
                                  "seat_role": "implementer"}]
    paths = native_inputs(f, tmp_path)
    directory = tmp_path / "looks-state"
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    _, state, _ = native_look(f, state, directory, paths)
    initial_time = f["now"]
    f["now"] += 900
    _, insert = native_ledger
    if commit_timing == "during_snapshot":
        import allocator_telemetry
        original = allocator_telemetry._rows
        committed = []

        def rows_then_commit(db, since, until):
            rows = original(db, since, until)
            if until == f["now"] and not committed:
                committed.append(True)
                insert("delayed-call", initial_time + 840)
            return rows

        monkeypatch.setattr(allocator_telemetry, "_rows", rows_then_commit)
    _, state, _ = native_look(f, state, directory, paths)
    if commit_timing == "after_look":
        insert("delayed-call", initial_time + 840)
    saved = state["programs"]["[ap:EXAMPLE]"]
    wid = "zai:main/weekly"
    before = saved["credit_units"][wid]
    f["now"] += 900
    record, state, _ = native_look(f, state, directory, paths)
    saved = state["programs"]["[ap:EXAMPLE]"]
    pace = saved["credit_rates"][wid]
    assert record["problem"]["programs"][0]["measured_spend"][wid] == 10
    assert saved["credit_units"][wid] == pytest.approx(before + pace / 4 - 10)
    assert saved["cap_spend"][wid] == 10
    assert saved["cap_spend"][month["id"]] == 10
    assert record["problem"]["programs"][0]["measured_spend"][month["id"]] == 10
    assert record["problem"]["programs"][0]["rule"]["pause"] == "cap"
    assert "delayed-call" in state["spend_cursor"]["seen"]
    before = saved["credit_units"][wid]
    f["now"] += 900
    record, state, _ = native_look(f, state, directory, paths)
    saved = state["programs"]["[ap:EXAMPLE]"]
    assert record["problem"]["programs"][0]["measured_spend"] == {}
    assert saved["cap_spend"][wid] == 10
    assert saved["credit_units"][wid] == pytest.approx(before + saved["credit_rates"][wid] / 4)
    f["now"] += 3 * 3600
    _, state, _ = native_look(f, state, directory, paths)
    assert "delayed-call" not in state["spend_cursor"]["seen"]
    assert state["programs"]["[ap:EXAMPLE]"]["cap_spend"][wid] == 10


def test_fresh_native_look_without_prices_bootstraps_and_skips_old_calls(
        real_pace_fixture, native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0]["hold"] = True
    paths = native_inputs(f, tmp_path)
    _, insert = native_ledger
    insert("before-state", f["now"] - 60)
    argv = [arg for name, path in paths.items() for arg in ("--" + name, path)]
    assert loop.main_run([*argv, "--now", str(f["now"])]) == 0
    state = read_json(tmp_path / "state.json")
    assert (tmp_path / state["last_allocation"]).is_file()
    assert state["last_look_at"] == f["now"]
    assert state["programs"]["[ap:EXAMPLE]"].get("cap_spend", {}) == {}
    assert "before-state" in state["spend_cursor"]["seen"]
    # An old call arriving only after bootstrap is still older than the state.
    insert("late-before-state", f["now"] - 30)
    assert loop.main_run([*argv, "--now", str(f["now"] + 900)]) == 0
    state = read_json(tmp_path / "state.json")
    assert state["programs"]["[ap:EXAMPLE]"].get("cap_spend", {}) == {}


def test_overlap_recovers_unpriced_call_when_it_becomes_priced(real_pace_fixture,
                                                              native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0].update(hold=True, hard=True)
    paths = native_inputs(f, tmp_path)
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    _, insert = native_ledger
    at = f["now"] + 60
    insert("price-later", at, cost=None)
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert "price-later" not in state.get("spend_cursor", {}).get("seen", {})
    insert("price-later", at, cost=10)
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPLE]"]["cap_spend"]["zai:main/weekly"] == 10


def test_existing_state_baselines_overlap_only_on_migration(real_pace_fixture,
                                                           native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0].update(hold=True, hard=True)
    paths = native_inputs(f, tmp_path)
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    state["programs"]["[ap:EXAMPLE]"]["cap_spend"] = {"zai:main/weekly": 7}
    _, insert = native_ledger
    insert("already-counted", f["now"] - 1000, cost=7)
    insert("since-last-look", f["now"] - 60, cost=3)
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPLE]"]["cap_spend"]["zai:main/weekly"] == 10
    assert set(state["spend_cursor"]["seen"]) == {"already-counted", "since-last-look"}
    # The migration baseline is not a permanent floor: a previously invisible
    # pre-boundary call can be recovered on the next ordinary overlap.
    insert("late-migration-call", f["now"] - 950, cost=2)
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPLE]"]["cap_spend"]["zai:main/weekly"] == 12


def test_long_gap_keeps_full_interval_and_exact_overlap_boundary(real_pace_fixture,
                                                                native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0].update(hold=True, hard=True)
    paths = native_inputs(f, tmp_path)
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    _, insert = native_ledger
    insert("at-overlap-edge", f["now"] - 2 * 3600, cost=2)
    insert("inside-long-gap", f["now"] + 60, cost=3)
    f["now"] += 5 * 3600
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPLE]"]["cap_spend"]["zai:main/weekly"] == 5
    assert state["spend_cursor"]["seen"] == {}
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPLE]"]["cap_spend"]["zai:main/weekly"] == 5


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
    fixture["windows"][0]["pace"]["projected_percent_at_reset"] = {"h1": 99999, "h6": 99999, "h24": 99999}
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


@pytest.mark.parametrize("projected,expected", [(89.999, 2), (90, 0)])
def test_unfilled_threshold(fixture, projected, expected):
    fixture["windows"][1]["pace"]["projected_percent_at_reset"] = {"h1": projected}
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
    assert all(c[0][0] == "steer" and "--allocator" in c[0] and "--writes" in c[0] and "--record" in c[0]
               for c in calls)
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
    assert saved["programs"]["[ap:EXAMPLE]"]["started_root"] == "[ap:EXAMPLE]"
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


def test_allocator_undo_sends_with_its_own_identity(fixture, tmp_path, monkeypatch):
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"], last_allocation="looks/example.json")
    saved = state["programs"]["[ap:EXAMPLE]"]
    saved["role_seats"] = {}
    saved["previous_allocation"] = {"lines": 2, "seats": {}, "role_seats": {}, "audit_level": "standard"}
    p, _ = problem(fixture, state)
    row = {**loop.row_template(p["programs"][0]), **loop.allocation_fields(saved), "state": "running"}
    loop.atomic_json(tmp_path / "looks/example.json", {"allocation": {"programs": [row]}, "problem": p})
    loop.atomic_json(tmp_path / "state.json", state)
    monkeypatch.setattr(loop.time, "time", lambda: fixture["now"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append((args, text)) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    assert loop.main(["undo", "[ap:EXAMPLE]"]) == 0
    assert len(calls) == 1
    assert calls[0][0] == ["steer", "[ap:EXAMPLE]", "--allocator", "--writes", "--file", "-", "--record"]
    assert loop.parse_steer(calls[0][1])["verb"] == "run"
    assert loop.parse_steer(calls[0][1])["lines"] == 2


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


def test_build_problem_preserves_declared_conversion(fixture):
    parent = fixture["windows"][0]
    child = {**parent, "id": parent["account"] + "/5h", "kind": "rolling_5h",
             "resets_at": None, "seconds": 18000,
             "conversion": {"parent": parent["id"], "ratio": 16.3,
                            "direction": "window_points_per_parent_point",
                            "basis": "estimate", "source": "Line A provider data"}}
    before = copy.deepcopy(child)
    pr = loop.build_problem([parent, child], fixture["programs"], {}, seeded(fixture), fixture["now"])
    adapted = next(w for w in pr["windows"] if w["id"] == child["id"])
    assert adapted["conversion"] == {
        "to": parent["id"], "ratio": 16.3, "direction": "window_points_per_parent_point",
        "basis": "estimate", "source": "Line A provider data"}
    assert child == before


@pytest.mark.parametrize("setting,enabled", [("on", True), ('"on"', True), ("off", False)])
def test_build_problem_wallets_from_shared_yaml_reader(fixture, setting, enabled):
    from oc_view import extract_yaml_block
    block = extract_yaml_block(
        f"```yaml\nseat_ladders: {{}}\npools:\n  wallets: {setting}\n```", "seat_ladders")
    fixture["programs"]["pools"] = block["pools"]
    wallet = {**fixture["windows"][0], "id": "kimi:main/balance:wallet",
              "account": "kimi:main", "pool": "kimi", "kind": "wallet", "unit": "usd",
              "resets_at": None, "seconds": None, "enabled": True}
    pr = loop.build_problem([wallet], fixture["programs"], {}, seeded(fixture), fixture["now"])
    assert bool(pr["windows"]) is enabled


@pytest.mark.parametrize("ratio", [16.3, 2.5])
def test_build_problem_fallback_multiplies_parent_points(fixture, ratio):
    parent = fixture["windows"][0]
    child = {**parent, "id": parent["account"] + "/5h", "kind": "rolling_5h",
             "resets_at": None, "seconds": 18000,
             "conversion": {"to": parent["id"], "ratio": ratio,
                            "direction": "window_points_per_parent_point", "basis": "estimate"}}
    seat = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"][0]["seat"]
    telemetry = {"rates": {"rows": [
        {"seat": seat, "role": "implementer", "pool": parent["account"], "unit": "points",
         "weighted_seat_hours": 2, "pool_units": {"pooled_mean": {"value": 3, "label": "measured"}}}
    ]}}
    pr = loop.build_problem([parent, child], fixture["programs"], telemetry, seeded(fixture), fixture["now"])
    cells = pr["programs"][0]["prices"][seat + "|implementers"]
    assert cells[parent["id"]]["mean"] == 3
    assert cells[child["id"]]["mean"] == pytest.approx(3 * ratio)
    assert cells[child["id"]]["p90"] == pytest.approx(3 * ratio)
    assert cells[child["id"]]["label"] == "prior"


@pytest.mark.parametrize("converted,direct", [(False, False), (False, True), (True, True)])
def test_build_problem_rolling_prices_need_conversion_or_native_rate(fixture, converted, direct):
    parent = fixture["windows"][0]
    child = {**parent, "id": parent["account"] + "/5h", "kind": "rolling_5h",
             "resets_at": None, "seconds": 18000}
    if converted:
        child["conversion"] = {"to": parent["id"], "ratio": 16.3,
                               "direction": "window_points_per_parent_point", "basis": "estimate"}
    seat = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"][0]["seat"]
    row = {"seat": seat, "role": "implementer", "pool": parent["account"], "unit": "points",
           "weighted_seat_hours": 2, "pool_units": {"pooled_mean": {"value": 3, "label": "measured"}}}
    rows = [row]
    if direct:
        rows.append({**row, "window": child["id"],
                     "pool_units": {"pooled_mean": {"value": 7, "label": "measured"}}})
    pr = loop.build_problem([parent, child], fixture["programs"], {"rates": {"rows": rows}},
                            seeded(fixture), fixture["now"])
    cells = pr["programs"][0]["prices"][seat + "|implementers"]
    assert cells[parent["id"]]["mean"] == 3
    cell = cells[child["id"]]
    assert cell["mean"] == (7 if direct else None)
    assert cell["p90"] == (7 if direct else None)
    assert cell["label"] == ("prior" if direct else "unmeasured")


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
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"] = {}
    pr, _ = problem(fixture, state)
    allocation = loop.decide(pr, {"programs": [{
        "key": "[ap:EXAMPLE]", "state": "running", "lines": 1,
        "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]},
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
    actual = importlib.import_module
    def missing_plan(name):
        if name == "oc_allocator_plan":
            raise ModuleNotFoundError("test module absent", name=name)
        return actual(name)
    monkeypatch.setattr(importlib, "import_module", missing_plan)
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


def test_throttle_still_reduces_lines_in_debt(fixture):
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPLE]"].update(
        lines=2, credit_hours={wid: -4}, credit_rates={wid: 1}, credit_at_last_change={wid: 0},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    fixture["windows"][0]["basis"] = "stale"
    fixture["windows"][0]["pace"] = {}  # No Extras can reverse the throttle.
    fixture["windows"][1]["pace"] = {}
    pr, _ = problem(fixture, state)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == "running" and row["lines"] == 1
    assert "bucket fell" in row["why"]


def test_existing_cast_reserves_room_for_later_programs(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    fixture["programs"]["programs"][0]["hard"] = True
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPLE]"].update(
        lines=1, credit_hours={fixture["windows"][0]["id"]: -1},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]})
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"]["gpt-6.1-sol@xhigh|implementers"][
        fixture["windows"][0]["id"]].update(mean=20, p90=20)
    pr, _ = problem(fixture, state)
    room = loop.FillRoom(pr)
    row = loop.fill_program(pr, pr["programs"][0], room)
    assert row["state"] == "running"
    assert room.own[("[ap:EXAMPLE]", fixture["windows"][0]["id"])]


def test_extras_credit_is_granted_for_actual_elapsed_hours(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPLE]"]["extras_rates"] = {wid: 3}
    pr, _ = problem(fixture, state)
    pace = loop.line_rate(pr["windows"][0], fixture["now"], .95) / 3
    loop.update_credits(pr, state, {}, since=fixture["now"] - 900)
    assert state["programs"]["[ap:EXAMPLE]"]["credit_units"][wid] == pytest.approx((pace + 3) / 4)


def test_spend_join_uses_already_priced_native_call_cells(fixture):
    fixture["prices"].pop("spend")
    fixture["prices"]["priced_cells"] = [
        {"program": "[ap:EXAMPLE]", "pool": "chatgpt:personal", "unit": "points", "cost": 2},
        {"program": "[ap:EXAMPLE]", "pool": "chatgpt:personal", "unit": "points", "cost": 3},
        {"program": "[ap:EXAMPLE]", "pool": "zai:main", "unit": "credits", "cost": 100},
        {"program": "[ap:OTHER]", "pool": "chatgpt:personal", "unit": "points", "cost": 50},
    ]
    pr, _ = problem(fixture)
    amounts = pr["programs"][0]["measured_spend"]
    assert amounts == {"chatgpt:personal/weekly": 5, "zai:main/weekly": 100}


def test_long_window_fit_used_for_short_interval_cells(monkeypatch, fixture):
    calls = []
    class DB:
        row_factory = None
        def execute(self, sql):
            assert sql == "BEGIN"
        def close(self):
            pass
    import sqlite3
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kw: DB())
    telemetry = types.SimpleNamespace(
        DEFAULT_DB=Path("/unused"),
        quota_fits=lambda db, start, end: calls.append(("fit", start, end)) or "fit",
        _pool_fits=lambda value: value,
        _rows=lambda db, start, end: calls.append(("cells", start, end)) or [],
        _priced=lambda cells, fits: calls.append(("priced", fits)) or [],
        seat_rates=lambda *args: {"rows": []},
        seat_speed=lambda *args: {"pairs": []},
        program_multipliers=lambda *args: {"rows": []},
        daily_reserve=lambda *args: {"rows": []},
    )
    actual = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", lambda name:
                        telemetry if name == "allocator_telemetry" else actual(name))
    result = loop.read_telemetry(fixture["programs"], fixture["now"] - 900, fixture["now"])
    assert ("fit", fixture["now"] - 14 * 86400, fixture["now"]) in calls
    assert ("cells", fixture["now"] - 900, fixture["now"]) in calls
    assert result["priced_cells"] == []


def test_saved_context_and_problem_sidecar_are_the_exact_inputs(fixture, tmp_path):
    record, state, _ = run_fixture(fixture, tmp_path)
    path = tmp_path / state["last_allocation"]
    assert read_json(path.with_suffix(".problem.json")) == record["problem"]
    assert record["context"]["now"] == fixture["now"]
    assert record["context"]["windows"] == record["problem"]["windows"]


def test_prepaid_balance_display_does_not_trip_cash_window_watch(fixture):
    fixture["windows"].append({
        "id": "openrouter:main/balance:prepaid", "account": "openrouter:main", "pool": "openrouter",
        "source_id": "balance:prepaid", "kind": "cash", "unit": "usd", "limit": 1000, "used": 990,
        "resets_at": None, "seconds": None, "basis": "measured"})
    pr, _ = problem(fixture)
    assert not any(w["id"].endswith("balance:prepaid") for w in pr["windows"])


def test_start_advance_is_visible_without_forecast_debit(fixture):
    free_preferred(fixture)
    pr, state = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == "starting"
    assert row["pace_hours"] < 0
    assert "advance" in row["why"]
    assert state["programs"]["[ap:EXAMPLE]"].get("credit_units", {}) == {}


def test_g4_gets_exact_snapshots_and_one_paragraph(fixture, tmp_path, monkeypatch):
    snapshot = {"schema": "allocator-statements/1", "read_at": fixture["now"],
                "ladders": {}, "queue": {"entries": []}, "programs": {}}
    fixture["prices"]["statements"] = snapshot
    actual = importlib.import_module
    seen = []
    def render(allocation, state, programs):
        seen.append(copy.deepcopy(allocation))
        return "G4 cockpit\n" + allocation["dry_run_paragraph"] + "\n"
    monkeypatch.setattr(importlib, "import_module", lambda name: types.SimpleNamespace(render=render)
                        if name == "oc_allocator_cockpit" else actual(name))
    record, _, cockpit = run_fixture(fixture, tmp_path)
    assert record["statements"] == snapshot
    assert record["programs"] == fixture["programs"]
    assert seen[0]["dry_run_paragraph"] == record["paragraph"]
    assert cockpit.count(record["paragraph"]) == 1


def test_turn_pause_retains_its_binding_pool_until_back_on_line(fixture):
    free_preferred(fixture)
    w = fixture["windows"][0]
    total_hours = w["seconds"] / 3600
    elapsed = total_hours - (w["resets_at"] - fixture["now"]) / 3600
    w["used"] = .95 * w["limit"] * (elapsed + 2) / total_hours
    state = seeded(fixture)
    state["programs"]["[ap:EXAMPLE]"].update(
        state="paused", lines=0,
        wait={"reason": "turn", "until": fixture["now"] + 7200, "account": w["account"]})
    state["pools"][w["account"]]["ahead_hours_last"] = 3
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["pause"] == "turn"
    w["used"] = .95 * w["limit"] * elapsed / total_hours
    pr, _ = problem(fixture, state)
    assert not pr["programs"][0]["rule"].get("pause")


def test_standing_seat_cap_includes_outside_queue(fixture):
    fixture["prices"]["occupied_seats"] = {"kimi": 4}
    pr, _ = problem(fixture)
    assert pr["seat_caps"]["kimi"] == 0


def test_stateful_rootless_entry_is_not_started_twice_after_reorder(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p.update(program=None, key="queue:1", start=["quick", "--title", "fixture quick"])
    fixture["prices"]["programs"]["queue:1"] = fixture["prices"]["programs"].pop("[ap:EXAMPLE]")
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "✅ root AP-ID: [ap:NEWROOT]", "stderr": "", "error": None})
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert len([args for args in calls if args[0] == "quick"]) == 2
    p["key"], p["queue_place"] = "queue:5", 5
    fixture["prices"]["programs"]["queue:5"] = fixture["prices"]["programs"].pop("queue:1")
    run_fixture(fixture, tmp_path, state=state)
    assert len([args for args in calls if args[0] == "quick"]) == 2


def test_throttle_line_cut_does_not_trigger_seat_stand_or_payback(fixture):
    free_preferred(fixture)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    p["current"].update(lines=2, since=fixture["now"], seats={
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    row = loop.row_template(p)
    row.update(lines=1, seats=loop.fit_line_counts(p["current"]["seats"], 1))
    result = loop.keep_stable(row, p, fixture["programs"]["language"]["defaults"], fixture["now"])
    assert result["lines"] == 1
    assert result["seats"]["implementers"][0]["lines"] == 1


def test_equal_expiry_uses_speed_before_ladder_order_without_near_tie(fixture):
    free_preferred(fixture)
    seats = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"]
    seats[1].update(q=1, tier="preferred")
    for w in fixture["windows"]:
        w["resets_at"] = fixture["now"] + 24 * 3600
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["speed"][seats[1]["seat"]] = 1.001
    pr, _ = problem(fixture)
    assert loop.greedy_fill(pr)["programs"][0]["seats"]["implementers"][0]["agent"] == "glm53sub-max"


def test_autonomous_loop_never_emits_dans_halt_or_stop(fixture, tmp_path, monkeypatch):
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    state["programs"]["[ap:EXAMPLE]"]["state"] = "halted"
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda *args: calls.append(args))
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert calls == []
    assert record["actions"] == []
    assert record["allocation"]["programs"][0]["state"] == "halted"


def test_strict_audits_are_pricing_only_even_with_flexible_care(fixture):
    free_preferred(fixture)
    fixture["programs"]["programs"][0]["audit_strict"] = True
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    row = loop.row_template(p)
    row["audit_level"] = "thorough"
    assert loop.change_for(row, p, fixture["now"]) is None
    assert loop.delivered_fields(row, p)["audit_level"] == "standard"


def test_live_intake_accepts_query_list_and_passes_dans_pool_settings(fixture, tmp_path, monkeypatch):
    fixture["programs"]["pools"] = {"claude_reserve_points_a_day": 11, "openrouter_dollars_a_day": 21}
    program_file, usage_file, running_file = (tmp_path / name for name in ("programs.json", "usage.json", "running.json"))
    loop.atomic_json(program_file, fixture["programs"])
    loop.atomic_json(usage_file, {"subscriptions": {"accounts": [{"provider": "openrouter", "id": "openrouter:main"}]}})
    loop.atomic_json(running_file, fixture["running"])
    monkeypatch.setattr(loop, "read_telemetry", lambda *args: {
        "rates": {"rows": []}, "reserve": {"rows": []}, "multipliers": {"rows": []}, "priced_cells": []})
    monkeypatch.setattr(loop, "_launch", lambda args, text=None:
                        [{"billing_account": "main", "spend": 3.25}] if args[:2] == ["usage_db", "query"]
                        else (_ for _ in ()).throw(AssertionError("unexpected launcher command")))
    captured = {}
    def build(usage, **kwargs):
        captured.update(kwargs)
        return fixture["windows"]
    actual = importlib.import_module
    def modules(name):
        if name == "allocator_windows":
            return types.SimpleNamespace(build_windows=build)
        if name == "oc_allocator_price":
            raise ModuleNotFoundError("fixture evaluator absent", name=name)
        return actual(name)
    monkeypatch.setattr(importlib, "import_module", modules)
    args = types.SimpleNamespace(now=fixture["now"], statements=None, programs=str(program_file),
                                 prices=None, windows=None, usage=str(usage_file), running=str(running_file))
    loop.read_live(args, loop.initial_state())
    assert captured["cash_spend"] == {"openrouter:main": 3.25}
    assert captured["provider_data"]["defaults"]["claude_reserve_points_a_day"] == 11
    assert captured["provider_data"]["defaults"]["openrouter_dollars_a_day"] == 21


def test_commitment_join_prices_current_work_and_landing_legs_separately(fixture):
    free_preferred(fixture)
    fixture["prices"].pop("committed_p90")
    fixture["prices"].pop("in_flight_p90")
    fixture["prices"]["remaining_hours"] = 1
    fixture["prices"]["running"] = {"sessions": [{
        "sid": "one", "program": "[ap:EXAMPLE]", "pool": "chatgpt:personal",
        "seat_role": "implementer", "agent": "sol61-xhigh",
        "model": {"id": "gpt-6.1-sol", "variant": "xhigh"}}]}
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPLE]"]["seats"] = {
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}
    pr, _ = problem(fixture, state)
    w = next(w for w in pr["windows"] if w["id"] == "chatgpt:personal/weekly")
    assert w["committed_p90"] == pytest.approx(.6)
    assert w["in_flight_p90"] == pytest.approx(.1)
    assert w["in_flight_p90_label"] == "prior"
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][
        "gpt-6.1-sol@xhigh|implementers"]["chatgpt:personal/weekly"]["label"] = "unmeasured"
    pr, _ = problem(fixture, state)
    w = next(w for w in pr["windows"] if w["id"] == "chatgpt:personal/weekly")
    assert w["committed_p90"] == 0 and w["in_flight_p90"] == 0
    assert not pr["programs"][0]["rule"].get("pause")


def test_never_current_seat_with_no_admitted_room_waits_without_readmission(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["implementers"]["seats"] = [p["ladders"]["implementers"]["seats"][1]]
    fixture["windows"][1]["used"] = fixture["windows"][1]["limit"]
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    current = state["programs"]["[ap:EXAMPLE]"]
    current.update(lines=2, since=fixture["now"] - 60, last_steer_at=fixture["now"] - 60,
                   running_accounts=["chatgpt:personal"],
                   seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append((args, text)) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert row["state"] == "waiting" and row["lines"] == 0
    assert row["seats"] == {} and row["wait"]["reason"] == "hard_cap"
    assert len(calls) == 1 and loop.parse_steer(calls[0][1])["verb"] == "pause"
    assert "forbid" in row["why"]
    assert saved["programs"]["[ap:EXAMPLE]"]["state"] == "paused"


def test_permission_removal_can_reduce_lines_and_does_not_reuse_last_forbidden_choice(fixture):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["hard"] = True
    old = p["ladders"]["implementers"]["seats"].pop(0)
    state = seeded(fixture, running=True)
    current = state["programs"]["[ap:EXAMPLE]"]
    current.update(lines=2, running_accounts=["chatgpt:personal"],
                   seats={"implementers": [{"agent": old["agent"], "seat": old["seat"], "lines": 2}]})
    wid = fixture["windows"][1]["id"]
    # Its bucket can carry one line but not two in period zero.
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"]["glm-5.3@max|implementers"][wid].update(mean=.3, p90=.3)
    fixture["windows"][1]["resets_at"] = fixture["now"] + 168 * 3600
    # At one third of 950 points / 168 h, six hours buys 11.31 credits.
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"]["glm-5.3@max|implementers"][wid].update(mean=1, p90=1)
    pr, _ = problem(fixture, state)
    last = {"programs": [{"key": p["key"], "state": "running", "lines": 2,
                          "seats": current["seats"], "audit_level": "standard"}]}
    row = loop.decide(pr, last)["programs"][0]
    assert row["state"] == "running" and row["lines"] == 1
    assert row["seats"]["implementers"][0]["agent"] == "glm53sub-max"


def test_empty_admitted_role_names_what_needs_dan(fixture):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["implementers"]["seats"] = []
    pr, _ = problem(fixture)
    allocation = loop.greedy_fill(pr)
    assert any("no admitted seat for implementer, quick worker" in line for line in allocation["needs_you"])


def test_real_start_refusal_remains_waiting_and_is_not_resent(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    calls = []
    def invoke(args, text=None):
        calls.append(args)
        return {"exit_code": 0 if "--dry-run" in args else 2,
                "stdout": "", "stderr": "start refused", "error": None}
    monkeypatch.setattr(loop, "_launch", invoke)
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["state"] == "waiting"
    assert state["programs"]["[ap:EXAMPLE]"]["state"] == "queued"
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 2


def test_crash_recovers_quick_root_from_receipt_without_another_birth(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p.update(program=None, key="queue:1", start=["quick", "--title", "fixture"])
    fixture["prices"]["programs"]["queue:1"] = fixture["prices"]["programs"].pop("[ap:EXAMPLE]")
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "✅ root AP-ID: [ap:NEWROOT]", "stderr": "", "error": None})
    def crash(at):
        if at == "after_action":
            raise RuntimeError("simulated power loss")
    with pytest.raises(RuntimeError):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    _, saved, _ = run_fixture(fixture, tmp_path, state=state)
    assert len([args for args in calls if args[0] == "quick"]) == 2
    assert any(p.get("started_root") == "[ap:NEWROOT]" for p in saved["programs"].values())


def test_audit_only_change_has_no_extra_six_hour_seat_guard(fixture):
    free_preferred(fixture)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    p["current"].update(since=fixture["now"], seats={
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]})
    row = loop.row_template(p)
    row.update(seats=copy.deepcopy(p["current"]["seats"]), audit_level="thorough")
    result = loop.keep_stable(row, p, fixture["programs"]["language"]["defaults"], fixture["now"])
    assert result["audit_level"] == "thorough"
