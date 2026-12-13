"""G3's /2 correctness fixtures and reproducible in-process timing inputs."""
import copy
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
import time

import pytest

import oc_allocator_compile as compiler
import oc_allocator_loop as loop
import oc_allocator_plan as plan
import oc_allocator_price as price
from allocator_stability.frozen import load as load_json


HAS_HIGHS = importlib.util.find_spec("highspy") is not None
solver = pytest.mark.skipif(not HAS_HIGHS, reason="HiGHS is not installed in this Python")
NOW = 1794787200.0
SOL = "gpt-6.1-sol-fast@xhigh"
GLM = "glm-5.3@max"
FIXTURES = Path(__file__).parent / "fixtures/allocator/plan"
R2_REAL_LOOK_RELATIVE_TOLERANCE = 1e-3
R2_REAL_LOOK_COMPARISON_LABEL = (
    "Measured R2 gap on the real look: the LP relaxation of the global ChatGPT selector "
    "(the unpruned LP splits one preferred implementer count between two models), 0.0164%")


def window(account, *, reset=168, limit=100, used=0, kind="weekly", scope="account",
           model=None, seconds=604800, unit="points", suffix=None):
    return {"id": f"{account}/{suffix or kind}", "account": account, "pool": account.split(":")[0],
            "kind": kind, "scope": scope, "model": model, "unit": unit,
            "limit": limit, "used": used, "resets_at": NOW + reset * 3600 if reset is not None else None,
            "seconds": seconds, "reserve_per_day": 0, "in_flight_p90": 0, "committed_p90": 0,
            "basis": "measured", "lands": [50, 50], "opens_at_first_use": False,
            "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50, "h24": 50}}}


def seat(key, pool, *, tier="preferred", agent=None):
    row = compiler.LANGUAGE["tiers"][tier]
    return {"seat": key, "agent": agent or key, "tier": tier, "q": row["q"], "rating": row["rating"],
            "routes": [{"agent": agent or key, "pool": pool}]}


def program(key="[ap:EXAMPLE]", *, work=12, program_class="ordinary", choices=None):
    language = compiler.LANGUAGE
    values = language["classes"][program_class]
    choices = choices or [seat(SOL, "chatgpt"), seat(GLM, "zai", tier="acceptable")]
    return {"key": key, "program": key, "words": "example program", "class": program_class,
            "care": "flexible", "importance": language["care"]["flexible"]["importance"],
            "share": values["share"], "patience_hours": values["patience_hours"],
            "queue_place": 1, "max_lines": 3, "backlog_line_hours": work, "state": "queued",
            "start": ["quick", key, "--agent", "quick-sol61-fast-xhigh"], "hold": False,
            "hard": True, "hold_lines": None, "final_audit": False, "audit_strict": False,
            "audit_level_fixed": "thorough", "audit_levels": [{"level": "thorough", "q": 1, "tier": "preferred"}],
            "options": [{"audit_level": "thorough", "q": 1, "accepted_per_line_hour": 1, "eta": {}}],
            "ladders": {"implementers": {"roles": ["implementer"], "seats": choices, "strict": False,
                                        "exposure": 1, "care": "flexible"}},
            "role_overrides": {}, "sensitive_ladders": {}, "rules": {"deciding_ladders": ["deciding"]},
            "rule": {"lines": 3, "pause": None, "hard": [], "watch": [], "start_pools": []},
            "current": {"lines": 0, "seats": {}, "role_seats": {}, "logins": {},
                        "audit_level": "thorough", "final_audit": False},
            "credit_hours": {}, "measured_spend": {}, "cap_debits": {}, "prices": {}, "speed": {},
            "overhead_seat_hours_per_hour": {}}


def problem(programs=None, windows=None, *, horizon=168):
    programs = copy.deepcopy(programs or [program()])
    windows = copy.deepcopy(windows or [window("chatgpt:personal"), window("zai:main", unit="credits")])
    language = copy.deepcopy(compiler.LANGUAGE)
    cuts = {NOW, NOW + horizon * 3600}
    cuts.update(NOW + h * 3600 for h in language["defaults"]["period_grid_hours"] if h < horizon)
    for w in windows:
        reset, width = w.get("resets_at"), w.get("seconds")
        if reset and reset > NOW:
            while reset < NOW + horizon * 3600:
                cuts.add(reset)
                if not width or not loop.dated(w):
                    break
                reset += width
    cuts = sorted(cuts)
    periods = [{"start": start, "end": end} for start, end in zip(cuts, cuts[1:])]
    for w in windows:
        w["paced_room"] = [loop.paced_room(w, p["end"], NOW, language["defaults"]["aim"]) for p in periods]
    for p in programs:
        p["rule"]["start_pools"] = sorted({w["account"] for w in windows})
        for name, block in p["ladders"].items():
            for s in block["seats"]:
                p["prices"].setdefault((s["seat"], name), {
                    w["id"]: {"mean": .01, "p90": .01, "label": "measured"}
                    for w in windows if any(r["pool"] == w["pool"] for r in s["routes"]) and
                    (not w.get("model") or w["model"] == s["seat"].partition("@")[0])})
    return {"schema": "seat-allocation-problem/2", "now": NOW, "horizon_hours": horizon,
            "periods": periods, "windows": windows, "programs": programs, "language": language,
            "rules": {"deciding_ladders": ["deciding"]}, "seat_caps": {"kimi": 4},
            "kappa_line_hours": language["defaults"]["kappa_line_hours"], "seed": 1}


def dans_example(program_class="ordinary", work=12, reset=18):
    p = program(work=work, program_class=program_class)
    p["share"] = 1.0
    result = problem([p], [
        window("chatgpt:personal", reset=reset, limit=170 / .95, used=170),
        window("zai:main", limit=3 * 4500 * 168 / .95, unit="credits")])
    p = result["programs"][0]
    p["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=.4, p90=.4)
    p["prices"][(GLM, "implementers")]["zai:main/weekly"].update(mean=4500, p90=4500)
    return result


def solved(p, *, seconds=10, **options):
    answer = plan.solve(p, time_limit=seconds, **options)
    assert answer.get("schema") == "seat-allocation/2", answer
    assert answer["decider"] == "solver"
    assert answer["solver"]["required_criteria_accepted"]
    assert all(phase["proved"] for phase in answer["solver"]["criteria"]
               if phase["required"] and phase["stage"] != "one look")
    assert answer["inputs_sha256"] == loop.digest(p)
    kernel_check(p, answer)
    return answer


def kernel_check(p, answer):
    """Check the shared kernel and actual Extras spend, never erase old debt."""
    profiles = answer["solver"]["profiles"]
    by_key = {row["key"]: row for row in answer["programs"]}
    eligible_extras = plan._extras_pairs(p)
    evidence = {"programs": {}, "windows": {}}
    for index, program_row in enumerate(p["programs"]):
        if program_row.get("preview_only"):
            continue  # A greedy illustration is not one of the solver's proposed plans.
        row = by_key[program_row["key"]]
        context_program = copy.deepcopy(program_row)
        context_program["extras"] = {}
        grants = evidence["programs"][program_row["key"]] = {}
        for window_row in p["windows"]:
            own = profiles[program_row["key"]].get(window_row["id"], [])
            room, pace, _, _ = plan._room(p, window_row, p["now"], p["periods"][0]["end"], 0)
            if room is not None and plan._bucket(window_row):
                spend = sum(item["mean"] for item in own)
                share_room = context_program["share"] * room
                depth = p["language"]["defaults"]["credit_hours"]
                credit = min(depth, max(-depth, context_program.get("credit_hours", {}).get(window_row["id"], 0)))
                allowance = share_room + credit * context_program["share"] * pace
                eligible = (index, window_row["id"]) in eligible_extras and spend > 0
                debt = max(0, -allowance) if eligible else 0
                extra = max(0, spend - max(0, allowance)) if eligible else 0
                grant = context_program["extras"][window_row["id"]] = debt + extra
                grants[window_row["id"]] = {
                    "account": window_row["account"], "ordinary_allowance": allowance,
                    "original_credit_hours": program_row.get("credit_hours", {}).get(window_row["id"], 0),
                    "debt_neutralization": debt, "actual_extras_spend": extra, "context_grant": grant}
                pool = evidence["windows"].setdefault(window_row["id"], {
                    "account": window_row["account"], "room": room,
                    "in_share_spend": 0, "actual_extras_spend": 0})
                pool["in_share_spend"] += min(spend, max(0, allowance))
                pool["actual_extras_spend"] += extra
        windows = copy.deepcopy(p["windows"])
        for w in windows:
            # G1's committed_p90 already describes the allocation being
            # replaced, not another future copy of that same allocation.
            w["committed_p90"] = plan._external_commitments(p, w)
            others = []
            for other in p["programs"]:
                if other["key"] == program_row["key"]:
                    continue
                parts = (profiles.get(other["key"], {}) or
                         answer["solver"].get("standing_profiles", {}).get(other["key"], {})).get(w["id"], [])
                if parts:
                    others.append({"mean": sum(part["mean"] for part in parts),
                                   "p90": price.aggregate_p90(parts)})
            w["other_commitments"] = others
        context = {"now": p["now"], "windows": windows, "program": context_program}
        selected = {key: row[key] for key in ("lines", "audit_level", "final_audit", "seats", "role_seats", "logins")}
        check = price.fits_now({**selected, "program": program_row["key"]}, context, profiles[program_row["key"]])
        assert check["fits"], (program_row["key"], check, row, profiles)
    for wid, pool in evidence["windows"].items():
        pool["standing_spend"] = sum(
            part["mean"] for windows in answer["solver"].get("standing_profiles", {}).values()
            for part in windows.get(wid, []))
        pool["room_after_in_share"] = max(0, pool["room"] - pool["in_share_spend"] - pool["standing_spend"])
        assert pool["actual_extras_spend"] <= pool["room_after_in_share"] + 1e-9, (wid, pool)
    return evidence


@pytest.mark.parametrize("program_class", ["ordinary", "critical"])
@pytest.mark.parametrize("work", [12, 40])
@pytest.mark.parametrize("reset", [18, 96])
@solver
def test_dans_example_full(program_class, work, reset):
    p = dans_example(program_class, work, reset)
    if program_class == "ordinary" and work == 12 and reset == 18:
        # Interim acceptance [ap:MDGRN0]: never turn tolerance-only work into a
        # launch. A certified canonical wait or an explicit fallback status is
        # honest; the original solver-only §8 G3.2 item remains open.
        answer = plan.solve(p)
        if answer.get("schema") != "seat-allocation/2":
            assert answer["status"] == "infeasible"
            assert any(phase.get("canonicalization", {}).get("floors_rechecked") for phase in answer["criteria"])
            assert loop.decide(p, None)["programs"][0]["lines"] == 0
            return
    answer = solved(p)
    first = answer["solver"]["forecasts"][p["programs"][0]["key"]][0]
    if program_class == "ordinary" and work == 12 and reset == 18:
        assert answer["programs"][0]["lines"] == 0
        assert first["accepted_work"] == 0
    else:
        assert first["accepted_work"] > 0
        assert set(first["work_by_seat"]) == {GLM}
    if program_class == "ordinary" and work == 40 and reset == 18:
        # Relative V protection can move sub-second work across this break-even.
        assert first["accepted_work"] == pytest.approx(18, abs=1e-3)
        future = answer["solver"]["forecasts"][p["programs"][0]["key"]][1:]
        assert any(SOL in row["work_by_seat"] for row in future)


@pytest.mark.parametrize("program_class,reset,waits", [
    ("ordinary", 18, True), ("ordinary", 96, False),
    ("critical", 18, False), ("critical", 96, False)])
@solver
def test_unknown_work_keeps_patience(program_class, reset, waits):
    p = dans_example(program_class, None, reset)
    answer = solved(p)
    assert (answer["programs"][0]["lines"] == 0) is waits
    assert "work is unknown" in answer["programs"][0]["why"]


@solver
def test_unknown_partial_preferred_room_does_not_buy_substitution_before_near_reset():
    pr = dans_example(work=None)
    w = pr["windows"][0]
    w.update(limit=20, used=0)
    w["paced_room"] = [loop.paced_room(w, p["end"], pr["now"], .95) for p in pr["periods"]]
    answer = solved(pr)
    first = answer["solver"]["forecasts"][pr["programs"][0]["key"]][0]
    assert first["accepted_work"] > 0
    assert set(first["work_by_seat"]) == {SOL}


def test_no_solver(monkeypatch):
    monkeypatch.setitem(sys.modules, "highspy", None)
    answer = plan.solve(problem())
    assert answer["status"] == "no_solver"
    assert "schema" not in answer


@solver
def test_zero_budget_is_status_and_bad_input_never_raises():
    assert plan.solve(problem(), time_limit=0)["status"] == "timeout"
    assert plan.solve({})["status"] == "infeasible"


@solver
def test_same_problem_same_bytes_and_input_unchanged():
    p = dans_example("critical")
    before = copy.deepcopy(p)
    first, second = solved(p), solved(p)
    assert plan._json(first) == plan._json(second)
    assert p == before
    assert first.timings != second.timings
    assert "timings" not in first


@solver
def test_shared_pool_both_queue_orders():
    import test_oc_allocator_loop as loop_tests
    fixture = loop_tests.typed_prices(json.loads(loop_tests.FIXTURE.read_text()))
    for deepseek_first in (False, True):
        p = loop_tests.shared_pool_fixture(copy.deepcopy(fixture), deepseek_first)
        # G1's hand-written pool fixture predates G2's mandatory rating field.
        # Enrich that metadata only; its rooms, queue, prices and assertions stay.
        for item in p["programs"]:
            for block in item["ladders"].values():
                for chosen in block["seats"]:
                    chosen.setdefault("rating", compiler.LANGUAGE["tiers"][chosen["tier"]]["rating"])
        answer = solved(p)
        rows = {row["key"]: row for row in answer["programs"]}
        glm, ds = rows["[ap:EXAMPLE]"], rows["[ap:SECOND]"]
        assert glm["lines"] == 3 and glm["state"] == "starting"
        assert ds["lines"] == 3 and ds["state"] == "starting"
        assert ds["logins"].get("deepseek_only") == "main"
        assert "shared" not in ds["logins"]
        assert glm["logins"] == {"shared": "main"}


def benchmark_problem(count=12, seed=0):
    """Seeded /2 fleets, with real compiled language and no prototype constants."""
    rng = random.Random(seed)
    windows = [window("chatgpt:personal", reset=24 + seed % 7),
               window("zai:main", reset=96, limit=140000, unit="credits"),
               window("claude:personal", reset=48, limit=100)]
    programs = []
    for i in range(count):
        p = program(f"program-{i:02}", work=rng.uniform(12, 40),
                    program_class=list(compiler.LANGUAGE["classes"])[i % 4])
        p.update(queue_place=i + 1, hard=False, state="running", words=f"timing program {i + 1}")
        p["audit_level_fixed"] = None
        p["audit_levels"] = [{"level": "thorough", "q": 1, "tier": "preferred"},
                             {"level": "standard", "q": .8, "tier": "acceptable"}]
        p["options"] = [
            {"audit_level": "thorough", "q": 1, "accepted_per_line_hour": .75,
             "eta": {"deciding": .15, "prompt_authors": .14}},
            {"audit_level": "standard", "q": .8, "accepted_per_line_hour": .85,
             "eta": {"deciding": .1, "prompt_authors": .14}}]
        p["ladders"]["deciding"] = {"roles": ["adjudicator"], "exposure": 1.0,
                                   "seats": [seat("claude-opus-5-5@max", "claude"),
                                             seat("claude-opus-5-5@xhigh", "claude", tier="acceptable")]}
        p["ladders"]["prompt_authors"] = {
            "roles": ["prompt author"], "exposure": 1.0,
            "seats": [seat("claude-opus-5-5@max", "claude"),
                      seat("gpt-6.1-sol@xhigh", "chatgpt", tier="acceptable"),
                      seat("claude-haiku-5-5@high", "claude", tier="acceptable")]}
        p["ladders"]["conductor"] = {
            "roles": ["Conductor"], "exposure": 1.0,
            "seats": [seat("claude-opus-5-5@xhigh", "claude"),
                      seat("gpt-6.1-sol@xhigh", "chatgpt", tier="acceptable"),
                      seat("claude-opus-5-5@max", "claude")]}
        p["overhead_seat_hours_per_hour"] = {"conductor": .05}
        p["current"].update(
            lines=3, logins={"chatgpt": "personal", "claude": "personal"},
            seats={"implementers": [{"seat": SOL, "agent": SOL, "lines": 3}],
                   "deciding": {"seat": "claude-opus-5-5@max", "agent": "claude-opus-5-5@max"},
                   "prompt_authors": {"seat": "claude-opus-5-5@max", "agent": "claude-opus-5-5@max"},
                   "conductor": {"seat": "claude-opus-5-5@xhigh", "agent": "claude-opus-5-5@xhigh"}})
        programs.append(p)
    result = problem(programs, windows)
    for p in result["programs"]:
        p["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=.4, p90=.42)
        p["prices"][(GLM, "implementers")]["zai:main/weekly"].update(mean=4500, p90=4600)
        p["prices"][("claude-opus-5-5@max", "deciding")]["claude:personal/weekly"].update(mean=.15, p90=.16)
    return result


def expiry_problem(*, speed=1, lower=False, same_pool=False):
    early = seat(SOL, "chatgpt", tier="acceptable" if lower else "preferred", agent="early")
    late = seat("gpt-6.1-sol@xhigh", "chatgpt" if same_pool else "grok", agent="late")
    p = program(work=12, choices=[early, late])
    p["share"] = 1
    p["speed"][late["seat"]] = speed
    windows = [window("chatgpt:personal", reset=24, limit=1000)]
    if not same_pool:
        windows.append(window("grok:main", reset=144, limit=1000))
    return problem([p], windows)


@pytest.mark.parametrize("speed", [1, 2, 3])
@solver
def test_expiry_precedes_speed_inside_tier(speed):
    p = expiry_problem(speed=speed)
    answer = solved(p)
    assert answer["programs"][0]["seats"]["implementers"][0]["agent"] == "early"


@solver
def test_expiry_never_buys_back_a_tier_and_equal_expiry_uses_speed():
    answer = solved(expiry_problem(speed=3, lower=True))
    assert answer["programs"][0]["seats"]["implementers"][0]["agent"] == "late"
    answer = solved(expiry_problem(speed=3, same_pool=True))
    assert answer["programs"][0]["seats"]["implementers"][0]["agent"] == "late"


@solver
def test_current_same_tier_seat_does_not_move_for_expiry_below_kappa():
    p = expiry_problem()
    row = p["programs"][0]
    row.update(state="running")
    row["rule"]["lines"] = 2
    row["current"].update(lines=2, seats={"implementers": [{"agent": "late", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]},
                          logins={"grok": "main"})
    answer = solved(p)
    assert answer["programs"][0]["seats"]["implementers"][0]["agent"] == "late"


@solver
def test_95_percent_aim_and_100_percent_p90_wall():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    pr = problem([p], [window("chatgpt:personal", reset=6, limit=18 / .95)], horizon=6)
    pr["programs"][0]["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=1, p90=1)
    answer = solved(pr)
    profile = answer["solver"]["fleet_profiles"]["chatgpt:personal/weekly"][0]
    assert profile["mean"] == pytest.approx(.95 * pr["windows"][0]["limit"], rel=3e-6)
    pr["programs"][0]["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"]["p90"] = 2
    answer = plan.solve(pr)
    assert answer.get("schema") == "seat-allocation/2", answer
    profile = answer["solver"]["fleet_profiles"]["chatgpt:personal/weekly"][0]
    assert profile["p90"] <= pr["windows"][0]["limit"] + 1e-6
    assert profile["p90"] == pytest.approx(pr["windows"][0]["limit"], rel=3e-6)
    assert profile["mean"] < .95 * pr["windows"][0]["limit"]
    kernel_check(pr, answer)


@pytest.mark.parametrize("reset,used,expected", [(84, 50, True), (6, 99, False)])
@solver
def test_eighteen_hour_burst_midweek_and_before_reset(reset, used, expected):
    p = program(work=18, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    pr = problem([p], [window("chatgpt:personal", reset=reset, limit=100, used=used)], horizon=6)
    pr["programs"][0]["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=.1, p90=.1)
    answer = solved(pr)
    work = answer["solver"]["forecasts"][p["key"]][0]["accepted_work"]
    assert (work >= 18 * (1 - 3e-6)) is expected
    # The constrained burst, not a new pause rule: continuous work can be
    # deferred, but all 18 hours are not falsely admitted near the wall.
    model = plan._build_model(pr, relaxed=False)
    model.row(18, math.inf, model.work[0], "the entire burst is required now")
    run = plan._ordered_solve(model, math.inf)
    assert run.complete is expected


@pytest.mark.parametrize("first_use", [False, True])
@solver
def test_half_full_five_hour_window_and_exact_breakpoints(first_use):
    p = program(work=18, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    short = window("chatgpt:personal", reset=None, limit=100, used=50, kind="rolling_5h",
                   seconds=18000, suffix="5h")
    short["opens_at_first_use"] = first_use
    pr = problem([p], [window("chatgpt:personal", limit=10000), short], horizon=6)
    pr["programs"][0]["prices"][(SOL, "implementers")][short["id"]].update(mean=20, p90=20)
    answer = solved(pr)
    profile = answer["solver"]["fleet_profiles"][short["id"]][0]
    assert profile["mean"] <= (50 if first_use else 120) + 1e-5
    assert answer["solver"]["forecasts"][p["key"]][0]["accepted_work"] < 18


@solver
def test_fable_allowance_uses_model_id_not_display_name():
    key = "claude-fable-5-2@max"
    p = program(work=12, choices=[seat(key, "claude", tier="acceptable")])
    p["share"] = 1
    allowance = window("claude:personal", reset=168, limit=100, used=94, scope="model",
                       model="claude-fable-5-2", suffix="weekly:fable")
    pr = problem([p], [window("claude:personal", limit=10000), allowance], horizon=6)
    pr["programs"][0]["prices"][(key, "implementers")][allowance["id"]].update(mean=1, p90=1)
    # A dated model window at 94 percent is paced, not watched and not a
    # second funding share. Only work inside its remaining line may start.
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == 1
    alias = copy.deepcopy(pr)
    alias["windows"][1]["model"] = "Fable"
    answer = solved(alias)
    assert answer["programs"][0]["lines"] == 1


@solver
def test_company_facing_never_receives_a_listed_chinese_seat():
    p = program(work=12, choices=[seat(GLM, "zai"), seat(SOL, "chatgpt", tier="acceptable")])
    p.update(company_facing=True, share=1)
    answer = solved(problem([p]))
    assert {s["seat"] for s in answer["programs"][0]["seats"]["implementers"]} == {SOL}


@solver
def test_family_rule_single_support_seat_and_role_override():
    p = program(work=18, choices=[seat(SOL, "chatgpt"), seat(GLM, "zai", tier="acceptable")])
    p["share"] = 1
    p["ladders"]["deciding"] = {"roles": ["adjudicator", "single auditor"], "exposure": 1,
                               "seats": [seat("gpt-6.1-sol@max", "chatgpt"),
                                         seat("claude-opus-5-5@max", "claude", tier="acceptable")]}
    p["options"][0]["eta"] = {"deciding": .2}
    p["role_overrides"]["single auditor"] = {
        "ladder": "deciding", "roles": ["single auditor"], "exposure": 1, "strict": True,
        "seats": [seat("claude-opus-5-5@xhigh", "claude")]}
    pr = problem([p], [window("chatgpt:personal", limit=10000), window("zai:main", limit=10000),
                       window("claude:personal", limit=10000)])
    pr["programs"][0]["prices"][("claude-opus-5-5@xhigh", "deciding")] = {
        "claude:personal/weekly": {"mean": .01, "p90": .01, "label": "measured"}}
    answer = solved(pr)
    row = answer["programs"][0]
    makers = {plan._family(s["seat"]) for s in row["seats"]["implementers"]}
    assert plan._family(row["seats"]["deciding"]["seat"]) not in makers
    assert row["role_seats"]["single auditor"][0]["seat"] == "claude-opus-5-5@xhigh"
    assert len(row["role_seats"]["single auditor"]) == 1


@solver
def test_buckets_precede_queue_order_extras():
    programs = []
    for i in range(2):
        p = program(f"program-{i}", work=100, choices=[seat(SOL, "chatgpt")])
        p.update(queue_place=i + 1, share=1 / 3, state="running", hard=False)
        p["current"].update(lines=3, seats={"implementers": [{"agent": SOL, "seat": SOL, "lines": 3}]})
        programs.append(p)
    pr = problem(programs, [window("chatgpt:personal", reset=6, limit=18 / .95)], horizon=6)
    for p in pr["programs"]:
        p["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=1, p90=1)
    answer = solved(pr, extras_order="queue")
    work = [answer["solver"]["forecasts"][p["key"]][0]["accepted_work"] for p in pr["programs"]]
    assert work == pytest.approx([12, 6], rel=3e-6)


@solver
def test_model_window_never_creates_a_second_bucket_and_credit_resets():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p.update(share=.5)
    p["credit_hours"]["chatgpt:personal/weekly"] = 24
    pr = problem([p], [window("chatgpt:personal", reset=6, limit=100),
                       window("chatgpt:personal", reset=6, limit=100, scope="model",
                              model="gpt-6.1-sol-fast", suffix="model")], horizon=12)
    model = plan._build_model(pr, relaxed=True)
    buckets = [r for r in model.rows if r.bucket is not None]
    assert len(buckets) == 2
    assert all("/model" not in r.name for r in buckets)
    assert buckets[1].upper == pytest.approx(.5 * 95 * 6 / 168)


@solver
def test_limit_monotonicity_and_near_tie_is_not_one_percent():
    pr = expiry_problem(lower=True)
    first = solved(pr)
    for w in pr["windows"]:
        w["limit"] *= 1.1
        w["paced_room"] = [loop.paced_room(w, p["end"], pr["now"], .95) for p in pr["periods"]]
    second = solved(pr)
    assert second["solver"]["V"] >= first["solver"]["V"] - 1e-6
    pr = expiry_problem()
    pr["programs"][0]["ladders"]["implementers"]["seats"][0]["q"] = .999
    assert solved(pr)["programs"][0]["seats"]["implementers"][0]["agent"] == "late"


@solver
@pytest.mark.parametrize("method", ["joined", "two-stage"])
def test_methods_are_selectable_and_proof_scope_is_explicit(method):
    p = dans_example("critical")
    answer = plan.solve(p, method=method)
    assert answer.get("schema") == "seat-allocation/2", answer
    assert answer["solver"]["method"] == method
    assert answer["programs"][0]["lines"] > 0
    assert ("not the joined optimum" in answer["solver"]["proof_scope"]) is (method == "two-stage")
    assert plan.solve(p, time_limit=300, method=method).get("schema") == "seat-allocation/2"


@solver
@pytest.mark.parametrize("method", ["joined", "two-stage"])
@pytest.mark.parametrize("reset", [18, 96])
def test_relative_floor_canonical_wait_and_real_substitution(method, reset, monkeypatch):
    p = dans_example(reset=reset)
    answer = plan.solve(p, method=method)
    if reset == 96:
        assert answer.get("schema") == "seat-allocation/2", answer
        assert answer["programs"][0]["lines"] > 0
        return
    if answer.get("schema") == "seat-allocation/2":
        assert answer["programs"][0]["lines"] == 0
    else:
        assert answer["status"] == "infeasible"
        assert any(phase.get("canonicalization", {}).get("zeroed") is False for phase in answer["criteria"])
        monkeypatch.setattr(plan, "solve", lambda *args, **kwargs: answer)
        assert loop.decide(p, None)["programs"][0]["lines"] == 0


@solver
def test_holds_halt_and_start_permissions_are_fixed_inputs():
    for field, value in (("hold", True), ("state", "halted")):
        p = program()
        p[field] = value
        answer = solved(problem([p]))
        assert answer["programs"][0]["lines"] == 0
    p = problem()
    p["programs"][0]["rule"]["start_pools"] = []
    assert solved(p)["programs"][0]["lines"] == 0
    p["programs"][0]["rule"].update(pause="halt", why="Dan halted it", until=None)
    answer = solved(p)
    assert answer["programs"][0]["state"] == "halted"
    assert answer["programs"][0]["wait"]["until"] is None


@solver
def test_unmeasured_native_price_is_not_zero_and_never_a_refusal():
    p = problem()
    cell = p["programs"][0]["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"]
    cell.update(mean=None, p90=None, label="unmeasured")
    answer = solved(p)
    assert answer["programs"][0]["lines"] > 0
    assert any("unmeasured native price is not zero" in note for note in answer["notes"])
    assert "chatgpt:personal/weekly" not in answer["solver"]["fleet_profiles"]


@solver
def test_remaining_seat_cap_and_global_chatgpt_selector():
    p = program(work=18, choices=[seat("kimi-k3.1-pro@max", "kimi")])
    p["share"] = 1
    pr = problem([p], [window("kimi:main", limit=10000)], horizon=6)
    pr["seat_caps"]["kimi"] = 1
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == 1
    p = program(work=18, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    pr = problem([p], [window("chatgpt:personal", reset=24, limit=10000),
                       window("chatgpt:work", reset=48, limit=10000)])
    answer = solved(pr)
    assert answer["programs"][0]["logins"]["chatgpt"] == "personal"
    assert not answer["solver"]["fleet_profiles"].get("chatgpt:work/weekly")


def test_setup_uses_explicit_target_and_pinned_requirements(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(plan.subprocess, "run", lambda args, **kw: calls.append(args))
    target = tmp_path / "scratch-venv"
    assert plan.setup(["--path", str(target)]) == 0
    assert calls[0] == ["python3", "-m", "venv", "--system-site-packages", str(target)]
    assert calls[1][:4] == [str(target / "bin/python"), "-m", "pip", "install"]
    assert Path(calls[1][-1]).read_text().splitlines() == ["highspy==1.16.0", "numpy==2.5.5"]


def test_launcher_allocator_venv_only_and_explicit_override(tmp_path):
    home, bin_path = tmp_path / "home", tmp_path / "bin"
    bin_path.mkdir()
    home.mkdir()
    system = bin_path / "python3"
    override = bin_path / "override-python"
    for path, message in ((system, "system Python"), (override, "explicit Python")):
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{message}'\n")
        path.chmod(0o755)
    launcher = Path(plan.__file__).with_name("oc.sh")
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_path}:{os.environ['PATH']}"}
    env.pop("OC_PY", None)
    def invoke(name, override_path=None):
        current = {**env, **({"OC_PY": str(override_path)} if override_path else {})}
        return subprocess.run(["bash", str(launcher), name, "--help"], env=current, text=True,
                              capture_output=True, check=True).stdout.strip()
    assert invoke("allocator") == "system Python"
    venv = home / ".local/share/opencode-companion/allocator-venv/bin/python"
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\nprintf '%s\\n' 'allocator Python'\n")
    venv.chmod(0o755)
    assert invoke("allocator") == "allocator Python"
    assert invoke("allocator", override) == "explicit Python"
    for name in ("qrun", "telemetry", "search", "usage_db"):
        assert invoke(name) == "system Python"


@solver
def test_efficient_set_needs_recompile_to_loosen_and_can_use_variant():
    pr = dans_example()
    pr["programs"][0]["care"] = "careful"
    pr["programs"][0]["importance"] = compiler.LANGUAGE["care"]["careful"]["importance"]
    pr["programs"][0]["ladders"]["implementers"]["seats"] = pr["programs"][0]["ladders"]["implementers"]["seats"][:1]
    rows = plan.efficient_set(pr, "[ap:EXAMPLE]")
    unavailable = next(row for row in rows if row["setting"] == "care=flexible")
    assert unavailable["status"] == "unavailable"
    assert unavailable["reason"] == "needs a recompile through G2"
    variant = dans_example("ordinary", 12, 96)
    rows = plan.efficient_set(pr, "[ap:EXAMPLE]", variants={"care=flexible": variant})
    assert not any(row["setting"] == "care=flexible" and row["status"] == "unavailable" for row in rows)


@solver
def test_loop_seam_accepts_solver_or_status_untouched(monkeypatch):
    p = dans_example("critical")
    answer = solved(p)
    fresh = {}
    assert loop.decide(p, None, fresh_logins=fresh)["decider"] == "solver"
    assert fresh == {answer["programs"][0]["key"]: {
        pool: label for pool, label in answer["programs"][0]["logins"].items() if pool in ("claude", "chatgpt")}}
    monkeypatch.setattr(plan, "solve", lambda *args, **kwargs: {"status": "timeout", "detail": "fixture"})
    assert loop.decide(p, None)["schema"] == "seat-allocation/2"


def test_role_fraction_quality_recovers_unsplit_and_changes_only_override_share():
    p = program(choices=[seat(SOL, "chatgpt")])
    author = seat("claude-opus-5-5@max", "claude", tier="acceptable")
    p["ladders"]["authors"] = {"roles": ["prompt author", "prose writer"], "exposure": .6,
                              "seats": [author]}
    p["options"][0]["eta"] = {"authors": .2}
    pr = problem([p], [window("chatgpt:personal"), window("claude:personal")])
    item = pr["programs"][0]
    blocks = plan._blocks(item)
    choices = {name: plan._routes(pr, item, block) for name, block in blocks.items()}
    baseline = plan._casts(pr, item, blocks, choices, item["options"][0], NOW, NOW + 21600, 0)[0][1]
    assert baseline == pytest.approx(1 - .6 * (1 - .8))
    item["role_overrides"]["prose writer"] = {
        **item["ladders"]["authors"], "roles": ["prose writer"], "ladder": "authors"}
    blocks = plan._blocks(item)
    choices = {name: plan._routes(pr, item, block) for name, block in blocks.items()}
    equal = plan._casts(pr, item, blocks, choices, item["options"][0], NOW, NOW + 21600, 0)[0][1]
    assert equal == pytest.approx(baseline)
    item["role_overrides"]["prose writer"]["seats"] = [
        seat("claude-haiku-5-5@high", "claude", tier="last_resort")]
    blocks = plan._blocks(item)
    choices = {name: plan._routes(pr, item, block) for name, block in blocks.items()}
    lower = plan._casts(pr, item, blocks, choices, item["options"][0], NOW, NOW + 21600, 0)[0][1]
    assert lower == pytest.approx((1 - .6 * (1 - .8)) ** .5 * (1 - .6 * (1 - .5)) ** .5)


@solver
def test_zero_eta_support_still_counts_in_quality():
    p = program(work=12, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    p["ladders"]["support"] = {"roles": ["navigator"], "exposure": .25,
                              "seats": [seat("claude-haiku-5-5@high", "claude", tier="acceptable")]}
    pr = problem([p], [window("chatgpt:personal", limit=10000), window("claude:personal", limit=10000)])
    answer = solved(pr)
    expected = 12 * 2 ** (-3 / p["patience_hours"]) * (1 - .25 * (1 - .8))
    assert answer["solver"]["V"] == pytest.approx(expected, rel=3e-6)


@solver
def test_another_line_on_same_primary_seat_only_pays_line_change():
    p = program(work=12, choices=[seat(SOL, "chatgpt")])
    p.update(state="running", share=1)
    p["current"].update(lines=1, seats={"implementers": [{"agent": SOL, "seat": SOL, "lines": 1}]})
    p["rule"]["lines"] = 2
    pr = problem([p], [window("chatgpt:personal", limit=10000)], horizon=6)
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == 2
    expected = 12 * 2 ** (-3 / p["patience_hours"]) - .25
    assert answer["solver"]["V"] == pytest.approx(expected, rel=3e-6)


@solver
def test_sensitive_constraints_travel_without_restricting_unrelated_work():
    p = program(work=12, choices=[seat(GLM, "zai", tier="acceptable")])
    p.update(share=1, sensitive=["U07"], sensitive_audit_level="thorough")
    p["sensitive_ladders"] = {"implementers": {"roles": ["implementer"], "seats": [seat(SOL, "chatgpt")]}}
    pr = problem([p])
    answer = solved(pr)
    row = answer["programs"][0]
    assert row["seats"]["implementers"][0]["seat"] == GLM
    assert row["sensitive"] == {"pieces": ["U07"], "ladders": p["sensitive_ladders"], "audit_level": "thorough"}


@solver
def test_best_found_ties_are_labelled_and_required_failure_is_only_a_status(monkeypatch):
    original = plan._Highs.run
    def tied(self, objective, deadline):
        values, optimal, termination, bound = original(self, objective, deadline)
        if any(col in objective for col in self.model.order):
            optimal, termination = False, "Time limit (test fixture)"
        return values, optimal, termination, bound
    monkeypatch.setattr(plan._Highs, "run", tied)
    answer = solved(expiry_problem())
    assert not answer["solver"]["proved"]
    ties = [phase for phase in answer["solver"]["criteria"] if phase["name"].startswith("ties · ")]
    assert ties and any(phase["status"] == "best_found" for phase in ties)
    monkeypatch.setattr(plan._Highs, "run", lambda self, objective, deadline: (
        None, False, "Time limit (test fixture)", None))
    answer = plan.solve(expiry_problem())
    assert answer["status"] == "timeout"
    assert "schema" not in answer


@solver
def test_only_subscription_resets_earn_expiry_not_cash_or_rolling():
    ds = seat("deepseek-v4.1-flash@max", "go")
    ds["routes"].append({"agent": "ds41-flash", "pool": "openrouter"})
    p = program(work=12, choices=[ds])
    p["share"] = 1
    pr = problem([p], [window("go:main", reset=144, limit=10000),
                       window("openrouter:main", reset=6, limit=20, kind="cash_day", seconds=86400, unit="usd")])
    answer = solved(pr)
    assert answer["programs"][0]["logins"] == {"go": "main"}
    route = {"account": "openrouter:main", "prices": {"openrouter:main/cash_day": (.01, .01)}}
    assert plan._expiry(pr, route, NOW) == math.inf


@solver
def test_a_zero_work_forecast_never_pauses_a_running_program():
    pr = dans_example(work=None)
    p = pr["programs"][0]
    p["state"] = "running"
    p["rule"]["lines"] = 1
    p["current"].update(lines=1, seats={"implementers": [{"seat": SOL, "agent": SOL, "lines": 1}]},
                        logins={"chatgpt": "personal"})
    answer = solved(pr)
    row = answer["programs"][0]
    assert row["state"] == "running" and row["lines"] == 1
    assert answer["solver"]["forecasts"][p["key"]][0]["primary_hours"] == 0
    assert row["seats"] == p["current"]["seats"]
    assert row["logins"] == {}
    assert "running line cap stands" in row["why"]


def test_pruning_keeps_incumbents_unknown_sets_and_cheaper_later_choices():
    p = program(choices=[seat(SOL, "chatgpt"), seat("gpt-6.1-sol@xhigh", "chatgpt")])
    pr = problem([p])
    p = pr["programs"][0]
    blocks = plan._blocks(p)
    choices = plan._routes(pr, p, blocks["implementers"])
    first, later = choices
    assert plan._prune_seats(p, blocks, "implementers", choices, free=False, primary=True, deciding=[]) == [first]
    for route in later["routes"]:
        route["prices"] = {key: (mean / 2, high / 2) for key, (mean, high) in route["prices"].items()}
    assert len(plan._prune_seats(p, blocks, "implementers", choices, free=False, primary=True, deciding=[])) == 2
    later["routes"][0]["unknown"].append("chatgpt:personal/unmeasured")
    assert len(plan._prune_seats(p, blocks, "implementers", choices, free=False, primary=True, deciding=[])) == 2
    p["current"]["seats"] = {"implementers": [{"seat": later["seat"], "agent": later["agent"], "lines": 1}]}
    choices = plan._routes(pr, p, blocks["implementers"])
    assert len(plan._prune_seats(p, blocks, "implementers", choices, free=False, primary=True, deciding=[])) == 2


@solver
def test_r1_keeps_later_rolling_mean_rows_without_later_p90_cuts():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    pr = problem([p], [window("chatgpt:personal", limit=10000),
                       window("chatgpt:personal", reset=None, kind="rolling_5h", seconds=18000, suffix="5h")],
                 horizon=24)
    model = plan._build_model(pr, relaxed=True)
    assert all(risk.name.endswith("|0") for risk in model.risks if risk.name.startswith("hard p90"))
    assert all(float(risk.name.split("|")[-1]) <= NOW + 12 * 3600
               for risk in model.risks if risk.name.startswith("rolling p90"))
    assert any(row.name.startswith("rolling mean") for row in model.rows)
    assert len(model.periods) == len(pr["periods"])


@solver
def test_value_extras_protect_every_in_share_result():
    programs = []
    for i, (model, tier, program_class) in enumerate((
            (GLM, "last_resort", "background"), ("deepseek-v4.1-flash@max", "preferred", "critical"))):
        p = program(f"value-program-{i}", work=100, choices=[seat(model, "shared", tier=tier)],
                    program_class=program_class)
        p.update(queue_place=i + 1, share=1 / 3, state="running", hard=False,
                 care="open", importance=compiler.LANGUAGE["care"]["open"]["importance"])
        p["current"].update(lines=3, seats={"implementers": [{"agent": model, "seat": model, "lines": 3}]})
        programs.append(p)
    pr = problem(programs, [window("shared:main", reset=6, limit=18 / .95)], horizon=6)
    for p in pr["programs"]:
        for cells in p["prices"].values():
            cells["shared:main/weekly"].update(mean=1, p90=1)
    queue, value = (plan.solve(pr, extras_order=order) for order in ("queue", "value"))
    for answer in (queue, value):
        assert answer.get("schema") == "seat-allocation/2", answer
        kernel_check(pr, answer)
        assert all(answer["solver"]["forecasts"][p["key"]][0]["accepted_work"] >= 6 * (1 - 3e-6) for p in pr["programs"])
    assert queue["solver"]["forecasts"][programs[0]["key"]][0]["accepted_work"] > 11.99
    assert value["solver"]["forecasts"][programs[1]["key"]][0]["accepted_work"] > 11.99
    assert not any(phase["name"].startswith("extras · ") for phase in value["solver"]["criteria"])
    default = solved(pr)
    assert default["solver"]["extras_order"] == "value"
    assert default["solver"]["forecasts"][programs[1]["key"]][0]["accepted_work"] > 11.99


@solver
@pytest.mark.parametrize("factory", [lambda: dans_example("critical", 40), expiry_problem])
def test_pruned_and_unpruned_fixture_optima_match(factory):
    pr = factory()
    answers = [plan.solve(pr, prune_seats=enabled) for enabled in (False, True)]
    for answer in answers:
        assert answer.get("schema") == "seat-allocation/2", answer
    criteria = [{(r["stage"], r["name"]): r["optimum"] for r in answer["solver"]["criteria"] if r["required"]}
                for answer in answers]
    assert criteria[0].keys() == criteria[1].keys()
    for key in criteria[0]:
        assert criteria[0][key] == pytest.approx(criteria[1][key], rel=1e-6, abs=1e-6)


@solver
def test_free_kimi_choice_does_not_occupy_a_slot_but_active_option_does():
    p = program(work=12, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    p["ladders"]["support"] = {"roles": ["navigator"], "exposure": .25,
                              "seats": [seat("kimi-k3.1-pro@max", "kimi")]}
    pr = problem([p], [window("chatgpt:personal", limit=10000), window("kimi:main", limit=10000)])
    pr["seat_caps"]["kimi"] = 0
    answer = solved(pr)
    assert answer["programs"][0]["lines"] > 0
    assert answer["programs"][0]["seats"]["support"]["seat"] == "kimi-k3.1-pro@max"
    # The shared G2 kernel and the rebased G1 fallback both accept the free
    # choice. The same support choice with real hours still consumes a slot.
    assert loop.greedy_fill(pr)["programs"][0]["lines"] > 0
    pr["programs"][0]["options"][0]["eta"] = {"support": .1}
    assert solved(pr)["programs"][0]["lines"] == 0


@solver
def test_option_specific_support_slot_gate():
    p = program(work=12, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    p["audit_level_fixed"] = None
    p["audit_levels"].append({"level": "standard", "q": .8, "tier": "acceptable"})
    p["options"] = [
        {"audit_level": "thorough", "q": 1, "accepted_per_line_hour": 1, "eta": {"support": .1}},
        {"audit_level": "standard", "q": .8, "accepted_per_line_hour": 1, "eta": {}}]
    p["ladders"]["support"] = {"roles": ["navigator"], "exposure": .25,
                              "seats": [seat("kimi-k3.1-pro@max", "kimi")]}
    pr = problem([p], [window("chatgpt:personal", limit=10000), window("kimi:main", limit=10000)])
    pr["seat_caps"]["kimi"] = 0
    answer = solved(pr)
    assert answer["programs"][0]["audit_level"] == "standard"


@solver
def test_construction_deadline_is_a_status_not_a_size_refusal():
    answer = plan.solve(benchmark_problem(12), time_limit=.000001)
    assert answer["status"] == "timeout"
    assert answer["stage"] == "construction"
    assert "schema" not in answer


@solver
def test_hold_lines_also_bounds_future_forecasts():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p.update(share=1, hold_lines=2)
    pr = problem([p], [window("chatgpt:personal", limit=10000)], horizon=18)
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == 2
    for period in answer["solver"]["forecasts"][p["key"]]:
        assert period["primary_hours"] <= 2 * (period["end"] - period["start"]) / 3600 + 1e-9


@solver
def test_overlapping_dollar_limits_are_not_two_purchases():
    p = program(work=12, choices=[seat("deepseek-v4.1-flash@max", "openrouter")])
    p["share"] = 1
    pr = problem([p], [window("openrouter:main", reset=6, kind="cash_day", unit="usd", limit=20),
                       window("openrouter:main", reset=None, kind="wallet", unit="usd", limit=50, seconds=None)],
                 horizon=6)
    model = plan._build_model(pr, relaxed=True)
    assert set(model.price.values()) == {-.01}


@solver
def test_real_shape_pruned_and_unpruned_required_optima_match(record_property):
    """Use the labelled real-look comparison, not a universal R2 exactness claim."""
    pr = load_json(FIXTURES / "real-look-2026-11-16.problem.json")
    answers = [plan.solve(pr, time_limit=300, prune_seats=enabled) for enabled in (False, True)]
    for enabled, answer in zip((False, True), answers):
        assert answer.get("schema") == "seat-allocation/2", answer
        assert answer["solver"]["required_criteria_accepted"]
        assert answer["solver"]["stage_proofs"]["plan"]["required_proved"]
        assert all(row["native_termination"] == "Optimal" for row in answer["solver"]["criteria"]
                   if row["required"] and row["stage"] == "plan")
        extras_evidence = kernel_check(pr, answer)
        record_property("pruned" if enabled else "unpruned", plan._json({
            "baseline": ("R2 enabled; the measured LP-selector relaxation difference is reported below" if enabled else
                         "R2 disabled; pre-R2 exact-equivalent free choices retained"),
            "answer_sha256": loop.digest(answer), "shape": answer["solver"]["shape"],
            "criteria": answer["solver"]["criteria"], "stage_proofs": answer["solver"]["stage_proofs"],
            "timings": answer.timings, "extras_evidence": extras_evidence}))
    # The Conductor's later ruling accepts this measured R2 selector difference
    # on the real fixture. This changes no 1e-6 stage floor or native check.
    # RACIUD permits whole-line incumbents, so compare the proved LP optima.
    values = [{row["name"]: row["optimum"] for row in answer["solver"]["criteria"]
               if row["required"] and row["stage"] == "plan"}
              for answer in answers]
    assert values[0].keys() == values[1].keys()
    gaps = {}
    for key in values[0]:
        absolute = abs(values[0][key] - values[1][key])
        relative = absolute / max(1.0, abs(values[0][key]))
        gaps[key] = {"unpruned": values[0][key], "pruned": values[1][key],
                     "absolute_gap": absolute, "relative_gap": relative}
        assert relative <= R2_REAL_LOOK_RELATIVE_TOLERANCE, (key, gaps[key])
    record_property("comparison", plan._json({
        "label": R2_REAL_LOOK_COMPARISON_LABEL, "scope": "This real fixture only",
        "relative_tolerance": R2_REAL_LOOK_RELATIVE_TOLERANCE, "gaps": gaps,
        "solver_stage_protection": 1e-6}))
    assert answers[1]["solver"]["shape"]["plan"]["columns"] < answers[0]["solver"]["shape"]["plan"]["columns"]
    assert answers[1]["solver"]["shape"]["plan"]["periods"] < len(pr["periods"])


def test_strict_neighbor_needs_a_complete_variant(monkeypatch):
    monkeypatch.setattr(plan, "solve", lambda *args, **kwargs: {"status": "no_solver", "detail": "test fixture"})
    pr = problem()
    pr["programs"][0]["care"] = "careful"
    rows = plan.efficient_set(pr, "[ap:EXAMPLE]")
    row = next(row for row in rows if row["setting"] == "care=strict")
    assert row["status"] == "unavailable" and row["reason"] == "needs a recompile through G2"


def test_stricter_neighbor_preserves_block_exception_and_custom_share(monkeypatch):
    seen = []
    def capture(problem, **kwargs):
        seen.append(copy.deepcopy(problem))
        return {"status": "no_solver", "detail": "test fixture"}
    monkeypatch.setattr(plan, "solve", capture)
    p = program()
    p["share"] = .6
    p["ladders"]["support"] = {"roles": ["navigator"], "care": "open", "importance": 2, "exposure": .25,
                              "seats": [seat(GLM, "zai", tier="last_resort")]}
    pr = problem([p])
    plan.efficient_set(pr, p["key"])
    careful = next(q["programs"][0] for q in seen if q["programs"][0]["care"] == "careful")
    assert careful["ladders"]["support"] == pr["programs"][0]["ladders"]["support"]
    changed_class = [q["programs"][0] for q in seen if q["programs"][0]["class"] != p["class"]]
    assert changed_class and all(q["share"] == .6 for q in changed_class)


@solver
def test_pinned_allocation_wins_until_a_forced_pool_rule():
    pr = expiry_problem()
    p = pr["programs"][0]
    p["state"] = "running"
    p["current"].update(lines=1, seats={"implementers": [{"agent": "early", "seat": SOL, "lines": 1}]})
    p["pinned_until"] = NOW + 21600
    p["pinned_allocation"] = {"lines": 2, "audit_level": "thorough", "role_seats": {},
                              "seats": {"implementers": [{"agent": "late", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]},
                              "logins": {"grok": "main"}, "final_audit": False}
    answer = solved(pr)
    assert answer["programs"][0]["seats"] == p["pinned_allocation"]["seats"]
    assert answer["programs"][0]["lines"] == 2
    assert "undo pins" in answer["programs"][0]["why"]
    p["rule"]["hard"] = ["grok:main"]
    answer = solved(pr)
    assert all(s["seat"] == SOL for s in answer["programs"][0]["seats"]["implementers"])


@solver
def test_a_pinned_lesser_seat_is_not_removed_by_unknown_work_admission():
    pr = dans_example(work=None)
    p = pr["programs"][0]
    p["state"] = "running"
    p["rule"]["lines"] = 2
    p["current"].update(lines=2, seats={"implementers": [{"agent": GLM, "seat": GLM, "lines": 2}]},
                        logins={"zai": "main"})
    p["pinned_until"] = NOW + 21600
    p["pinned_allocation"] = copy.deepcopy(p["current"])
    p["rule"]["watch"] = ["chatgpt:personal"]   # An admitted but unused pool cannot lift Dan's pin.
    answer = solved(pr)
    assert answer["solver"]["forecasts"][p["key"]][0]["accepted_work"] > 0
    assert answer["programs"][0]["seats"] == p["pinned_allocation"]["seats"]


@solver
def test_compiled_block_care_exception_passes_shared_kernel():
    p = program(work=12, choices=[seat(GLM, "zai", tier="last_resort")])
    p.update(care="careful", importance=8, share=1)
    p["ladders"]["implementers"].update(care="open", importance=2)
    solved(problem([p]))


@solver
def test_period_zero_native_dust_is_normalized_for_the_strict_kernel():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    pr = problem([p], [window("chatgpt:personal", reset=6, limit=20)], horizon=6)
    pr["programs"][0]["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=1, p90=2)
    model, run, _ = plan._stage(pr, time.perf_counter() + 10, relaxed=False)
    assert run.required_proved
    original = list(run.values)
    risk = next(r for r in model.risks if r.name.startswith("hard p90"))
    factor = (risk.upper + 3e-8) / plan._risk_value(risk, original)[0]
    raw = list(original)
    for flow in model.flow_groups[(0, 0)]:
        raw[flow["column"]] *= factor
    for col in model.group_routes[(0, 0)]:
        raw[col] *= factor
    assert plan._risk_value(risk, raw)[0] - risk.upper == pytest.approx(3e-8, abs=1e-12)
    normalized = plan._polish(model, raw)
    assert normalized is not None
    before = plan._dot(model.work[0], raw)
    after = plan._dot(model.work[0], normalized)
    assert 0 <= before - after <= 1e-7 * before
    assert plan._risk_value(risk, normalized)[0] <= risk.upper + 1e-9
    run.values = normalized
    kernel_check(pr, plan._allocation(pr, model, run, model, run, method="joined"))


@solver
def test_only_the_whole_line_step_may_return_a_deadline_incumbent(monkeypatch):
    original = plan._Highs.run
    def interrupt(self, objective, deadline):
        values, optimal, termination, bound = original(self, objective, deadline)
        if self.model.whole_line_step and not getattr(self, "_interrupted", False):
            self._interrupted = True
            return values, False, "Time limit (test fixture)", bound
        return values, optimal, termination, bound
    monkeypatch.setattr(plan._Highs, "run", interrupt)
    answer = solved(expiry_problem())
    assert answer["solver"]["required_criteria_accepted"]
    assert not answer["solver"]["required_criteria_proved"]
    assert answer["solver"]["stage_proofs"]["plan"]["required_proved"]
    phase = next(r for r in answer["solver"]["criteria"] if r["stage"] == "one look" and r["name"] == "buckets")
    assert phase["status"] == "best_found" and phase["bound"] is not None
    assert phase["gap"] is not None and "Time limit" in phase["termination"]
    assert "Time limit" in phase["native_termination"]
    assert "best found" in answer["programs"][0]["why"]


def parity_running_problem(*, cut=True):
    """A real rule cut with two independently causal accounts and ample walls."""
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p.update(state="running", hard=False, max_lines=3, share=1 / 3)
    p["ladders"]["support"] = {
        "roles": ["navigator"], "seats": [seat(GLM, "zai")], "exposure": .25}
    p["options"][0]["eta"] = {"support": .1}
    p["current"].update(
        lines=2 if cut else 1, logins={"chatgpt": "personal", "zai": "main"},
        seats={"implementers": [{"agent": SOL, "seat": SOL, "lines": 2 if cut else 1}],
               "support": {"agent": GLM, "seat": GLM}})
    p["rule"].update(lines=1, throttle_accounts=["chatgpt:personal", "zai:main"] if cut else [])
    pr = problem([p], [window("chatgpt:personal", reset=6, limit=10000),
                       window("zai:main", reset=6, limit=10000)], horizon=6)
    if cut:
        pr["programs"][0]["credit_hours"] = {w["id"]: -4 for w in pr["windows"]}
    return pr


@solver
@pytest.mark.parametrize("blocked", [None, "chatgpt:personal", "zai:main"])
def test_g1_parity_every_causal_account_must_qualify_for_restoration(blocked):
    pr = parity_running_problem()
    if blocked:
        w = next(w for w in pr["windows"] if w["account"] == blocked)
        w["pace"]["projected_percent_at_reset"] = {"h1": 95, "h6": 95, "h24": 95}
        w["lands"] = [95, 95]
    expected = 1 if blocked else 2
    greedy = loop.greedy_fill(pr)["programs"][0]
    assert greedy["lines"] == expected
    answer = solved(pr)
    row = answer["programs"][0]
    assert row["lines"] == expected
    assert bool(row.get("extras_restored")) is (blocked is None)
    assert row["lines"] <= pr["programs"][0]["current"]["lines"]


@solver
@pytest.mark.parametrize("actionable,positive", [(True, False), (False, True), (True, True)])
def test_g1_parity_queue_closes_only_positive_actionable_accounts(actionable, positive):
    pr = parity_running_problem()
    queued = program("[ap:QUEUED]", work=None, choices=[seat(SOL, "chatgpt")])
    queued.update(queue_place=2, can_act=actionable, share=1, max_lines=1)
    queued["ladders"]["support"] = copy.deepcopy(pr["programs"][0]["ladders"]["support"])
    queued["options"][0]["eta"] = {"support": .1 if positive else 0}
    queued["rule"]["start_pools"] = ["chatgpt:personal"]
    queued["prices"] = copy.deepcopy(pr["programs"][0]["prices"])
    pr["programs"].append(queued)
    expected = {"zai:main"} if not actionable or not positive else set()
    # The real primary account is used whenever the queue can act.
    if not actionable:
        expected.add("chatgpt:personal")
    pairs = plan._extras_pairs(pr)
    accounts = {w["account"] for w in pr["windows"] if (0, w["id"]) in pairs}
    assert accounts == expected
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == (2 if not actionable else 1)
    assert answer["programs"][1]["state"] == "starting"


@solver
@pytest.mark.parametrize("projections,open_room", [
    ({"h1": 140, "h6": 60, "h24": 50}, True),
    ({"h1": 50, "h6": 91, "h24": 60}, False),
    ({"h1": 50, "h6": 60, "h24": 140}, True)])
def test_ruling1_six_hour_line_owns_solver_extras_start_and_pool_state(projections, open_room):
    pr = parity_running_problem(cut=False)
    for w in pr["windows"]:
        w["pace"]["projected_percent_at_reset"] = projections
        w["lands"] = [min(projections.values()), max(projections.values())]
    greedy = loop.greedy_fill(pr)
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == greedy["programs"][0]["lines"] == (2 if open_room else 1)
    assert [row["state"] for row in answer["pools"]] == [row["state"] for row in greedy["pools"]]
    assert all(row["lands"] == [min(projections.values()), max(projections.values())] for row in answer["pools"])
    queued = problem([program(work=None, choices=[seat(SOL, "chatgpt")])], pr["windows"][:1], horizon=6)
    queued["programs"][0].update(max_lines=1, share=1)
    state = loop.initial_state()
    loop.apply_rules(queued, state)
    assert not queued["programs"][0]["rule"]["start_pools"]
    assert solved(queued)["programs"][0]["lines"] == 0
    loop.apply_rules(queued, state)
    assert bool(queued["programs"][0]["rule"]["start_pools"]) is open_room
    assert (solved(queued)["programs"][0]["state"] == "starting") is open_room


def solver_ruling2_problem(*, used=91, scope="model:Fable", current_fable=False, replacement=True):
    """Reuse the loop's own canonical/display model and product-scope facts."""
    import test_oc_allocator_loop as loop_tests
    fixture = loop_tests.typed_prices(json.loads(loop_tests.FIXTURE.read_text()))
    compiled, state, seats = loop_tests.ruling2_fixture(fixture, used=used, scope=scope)
    saved = state["programs"][compiled["key"]]
    if current_fable:
        saved["seats"]["implementers"] = [{**seats[1], "lines": 2}]
    if not replacement:
        compiled["ladders"]["implementers"]["seats"] = seats[1:]
    pr, _ = loop_tests.problem(fixture, state)
    # The loop fixture uses zero patience solely to disable its better-tier
    # test. Equal preferred tiers need no such shortcut in the solver formula.
    pr["programs"][0]["patience_hours"] = compiler.LANGUAGE["classes"]["ordinary"]["patience_hours"]
    current = pr["programs"][0]["current"]
    current["seats"]["implementers"] = [
        {key: chosen[key] for key in ("agent", "seat", "lines")}
        for chosen in current["seats"]["implementers"]]
    return pr


@solver
@pytest.mark.parametrize("scope", ["model:Fable", "model:claude-fable-5-2", "product"])
@pytest.mark.parametrize("used", [91, 100])
def test_ruling2_scoped_fable_limits_leave_opus_and_its_pin_open(scope, used):
    pr = solver_ruling2_problem(used=used, scope=scope)
    p = pr["programs"][0]
    p["pinned_until"] = pr["now"] + 21600
    p["pinned_allocation"] = copy.deepcopy(p["current"])
    assert not plan._pin_is_forced(pr, p)
    row = solved(pr)["programs"][0]
    assert row["lines"] == loop.greedy_fill(pr)["programs"][0]["lines"] == 2
    assert row["seats"] == p["pinned_allocation"]["seats"]
    assert "undo pins" in row["why"]
    # Even deliberately positive cross-model price cells cannot turn Fable's
    # allowance into an Opus debit or constrain the Opus native window rows.
    model = plan._build_model(pr, relaxed=True)
    opus_columns = {col for (_i, _t, _block, seat, _account), terms in model.hours.items()
                    if seat.startswith("claude-opus-5-5@") for col in terms}
    assert not opus_columns.intersection(model.spend.get((0, "claude:third/weekly:fable", 0), {}))


@solver
@pytest.mark.parametrize("replacement", [True, False])
def test_ruling2_capped_fable_pin_uses_substitution_or_wait(replacement):
    pr = solver_ruling2_problem(used=100, current_fable=True, replacement=replacement)
    p = pr["programs"][0]
    p["pinned_until"] = pr["now"] + 21600
    p["pinned_allocation"] = copy.deepcopy(p["current"])
    assert plan._pin_is_forced(pr, p)
    row = solved(pr)["programs"][0]
    greedy = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == greedy["state"] == ("running" if replacement else "waiting")
    assert row["lines"] == greedy["lines"] == (2 if replacement else 0)
    assert all(s["seat"] != "claude-fable-5-2@max" for s in row["seats"].get("implementers", []))


@solver
def test_ruling2_pool_wide_watch_still_blocks_new_opus_and_fable():
    pr = solver_ruling2_problem(used=0)
    p = pr["programs"][0]
    p.update(state="queued", current={**p["current"], "lines": 0, "seats": {}, "logins": {}})
    p["rule"].update(lines=1, watch=["claude:third"], watch_windows=[], start_pools=[])
    pr["windows"][0]["used"] = 91
    assert solved(pr)["programs"][0]["lines"] == loop.greedy_fill(pr)["programs"][0]["lines"] == 0


@solver
@pytest.mark.parametrize("kind,basis,reset,used", [
    ("rolling_5h", "measured", -1 / 3600, 95),
    ("weekly", "stale", 24, 100)])
def test_ruling4_stale_and_past_reset_readings_only_warn(kind, basis, reset, used):
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p.update(max_lines=1, share=1)
    old = window("chatgpt:personal", reset=reset, kind=kind, used=used, suffix="old",
                 seconds=18000 if kind == "rolling_5h" else 604800)
    old.update(basis=basis, in_flight_p90=20, committed_p90=20)
    pr = problem([p], [window("chatgpt:personal", reset=6, limit=10000), old], horizon=6)
    item = pr["programs"][0]
    state = loop.initial_state()
    loop.apply_rules(pr, state)
    loop.apply_rules(pr, state)
    assert not item["rule"]["watch"] and not item["rule"]["hard"] and not item["rule"].get("pause")
    assert loop.greedy_fill(pr)["programs"][0]["state"] == "starting"
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == 1
    warnings = [note for note in answer["notes"] if old["id"] in note and "stale or past-reset" in note]
    assert len(warnings) == 1 and "no decision uses it" in warnings[0]
    model = plan._build_model(pr, relaxed=True)
    assert not any(old["id"] in row.name for row in model.rows)
    assert not any(old["id"] in risk.name for risk in model.risks)
    route = plan._routes(pr, item, plan._blocks(item)["implementers"])[0]["routes"][0]
    assert plan._availability(pr, item, route, NOW, NOW + 21600, 0, 6)[0]
    only_old = {**pr, "windows": [pr["windows"][1]]}
    assert plan._expiry(only_old, route, NOW) == math.inf
    assert plan._room(pr, pr["windows"][1], NOW, NOW + 21600, 0)[:2] == (None, 0)
    if kind == "weekly":
        assert next(pool for pool in answer["pools"] if pool["binding"] == old["id"])["state"] == "unmeasured"


@solver
def test_ruling4_stale_forecast_never_closes_current_extras_or_earns_expiry():
    pr = parity_running_problem(cut=False)
    old = copy.deepcopy(pr["windows"][0])
    old.update(id="chatgpt:personal/old", basis="stale", used=100, resets_at=NOW + 3600)
    old["pace"] = {"projected_percent_at_reset": {"h1": 200, "h6": 200, "h24": 200}}
    old["lands"] = [200, 200]
    pr["windows"].append(old)
    p = pr["programs"][0]
    p["prices"][(SOL, "implementers")][old["id"]] = {"mean": .01, "p90": .01, "label": "measured"}
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == loop.greedy_fill(pr)["programs"][0]["lines"] == 2
    route = plan._routes(pr, p, plan._blocks(p)["implementers"])[0]["routes"][0]
    assert plan._expiry(pr, route, NOW) == 6
    assert (0, old["id"]) not in plan._extras_pairs(pr)


def solver_ruling5_problem(*, queued=False, mixed=True):
    """The loop's own mixed-look fixture, already marked as perform_look does."""
    import test_oc_allocator_loop as loop_tests
    fixture = loop_tests.typed_prices(json.loads(loop_tests.FIXTURE.read_text()))
    state = loop_tests.ruling5_fixture(fixture, queued=queued)
    pr, _ = loop_tests.problem(fixture, state)
    for p in pr["programs"]:
        p["can_act"] = mixed and p["key"] in state["acting_on"]
        if mixed and not p["can_act"]:
            p["preview_only"] = True
        p["patience_hours"] = compiler.LANGUAGE["classes"][p["class"]]["patience_hours"]
        for block in p["ladders"].values():
            for chosen in block["seats"]:
                chosen.setdefault("rating", compiler.LANGUAGE["tiers"][chosen["tier"]]["rating"])
    return pr


@solver
@pytest.mark.parametrize("queued", [False, True])
def test_ruling5_queued_preview_takes_no_extras_start_slot_or_capacity(queued):
    pr = solver_ruling5_problem(queued=queued)
    answer = solved(pr)
    preview, actual = answer["programs"]
    greedy_preview, greedy_actual = loop.greedy_fill(pr)["programs"]
    assert preview["state"] == greedy_preview["state"] == "starting"
    assert preview["lines"] == greedy_preview["lines"] == 1
    assert actual["state"] == greedy_actual["state"] == ("starting" if queued else "running")
    assert actual["lines"] == greedy_actual["lines"] == (1 if queued else 2)
    assert preview.get("preview_only") is True and preview.get("preview_decider") == "greedy"
    assert answer["headline"].startswith("1 running")
    assert answer["solver"]["profiles"][preview["key"]] == {}
    assert answer["solver"]["forecasts"][preview["key"]] == []
    assert answer["solver"]["objective_programs"] == [actual["key"]]
    model = plan._build_model(pr, relaxed=True)
    assert not any(row.name.startswith("one queued start") and "|0|" in row.name for row in model.rows)
    assert not any(name.startswith("start|0|") for name in model.names)
    assert not model.primary[0]


@solver
@pytest.mark.parametrize("slots", [1, 2])
def test_ruling5_running_preview_keeps_actual_native_costs_and_slots(slots):
    preview = program("[ap:PREVIEW]", work=None, choices=[seat(SOL, "chatgpt")])
    preview.update(state="running", preview_only=True, can_act=False, max_lines=1, share=1)
    preview["rule"]["lines"] = 1
    preview["current"].update(
        lines=1, seats={"implementers": [{"agent": SOL, "seat": SOL, "lines": 1}]},
        logins={"chatgpt": "personal"})
    actual = program("[ap:ACTUAL]", work=None, choices=[seat(SOL, "chatgpt")])
    actual.update(queue_place=2, can_act=True, max_lines=1, share=1)
    pr = problem([preview, actual], [window("chatgpt:personal", reset=6, limit=1000)], horizon=6)
    pr["seat_caps"]["chatgpt"] = slots
    for p in pr["programs"]:
        p["prices"][(SOL, "implementers")]["chatgpt:personal/weekly"].update(mean=1, p90=1)
    answer = solved(pr)
    rows = {r["key"]: r for r in answer["programs"]}
    assert rows[actual["key"]]["lines"] == (1 if slots == 2 else 0)
    assert rows[preview["key"]]["lines"] == 1 and rows[preview["key"]]["preview_decider"] == "greedy"
    standing = answer["solver"]["standing_profiles"][preview["key"]]["chatgpt:personal/weekly"]
    assert sum(part["mean"] for part in standing) == pytest.approx(6)
    proposed = answer["solver"]["fleet_profiles"].get("chatgpt:personal/weekly", [])
    assert sum(part["mean"] for part in proposed) == pytest.approx(6 if slots == 2 else 0, abs=2e-5)
    capacity = answer["solver"]["capacity_profiles"]["chatgpt:personal/weekly"]
    assert sum(part["mean"] for part in capacity) == pytest.approx(12 if slots == 2 else 6, abs=2e-5)


@solver
def test_ruling5_all_dry_run_keeps_the_shared_solver_simulation():
    pr = solver_ruling5_problem(mixed=False)
    answer = solved(pr)
    assert not any(row.get("preview_only") or row.get("preview_decider") for row in answer["programs"])
    preview, actual = answer["programs"]
    assert preview["state"] == "starting" and preview["lines"] == 1
    assert actual["lines"] == 1
    assert answer["headline"].startswith("2 running")
    assert "standing_profiles" not in answer["solver"]


@solver
def test_integration4_binding_row_and_pool_use_shared_display_fields():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p.update(share=1, state="running")
    p["current"].update(lines=3, seats={"implementers": [{"seat": SOL, "agent": SOL, "lines": 3}]},
                        logins={"chatgpt": "personal"})
    p["rule"].update(lines=2, binding_windows=["chatgpt:personal/weekly"])
    w = window("chatgpt:personal", reset=6, limit=1000)
    w["pace"]["projected_percent_at_reset"].update(h1=120, h6=110, h24=100)
    w["lands"] = [100, 120]
    unused = window("zai:main", reset=1, limit=10000)
    pr = problem([p], [w, unused], horizon=6)
    pr["programs"][0]["prices"][(SOL, "implementers")][w["id"]].update(mean=1, p90=1)
    answer = solved(pr)
    row = answer["programs"][0]
    assert 0 < row["lines"] < p["max_lines"]
    assert row["binding_windows"] == [w["id"]]
    assert row["break_even"] == loop.patience_words(p, pr["language"])
    assert " h patience" not in row["why"]
    pool = next(pool for pool in answer["pools"] if pool["binding"] == w["id"])
    greedy_pool = next(pool for pool in loop.greedy_fill(pr)["pools"] if pool["binding"] == w["id"])
    assert pool["state"] == greedy_pool["state"] == "tight"
    assert pool["lands_basis"] == greedy_pool["lands_basis"]


@solver
@pytest.mark.parametrize("withdrawn", [False, True])
def test_integration4_solver_wait_records_its_reading_and_sentence_target(withdrawn, tmp_path, monkeypatch, capsys):
    pr = dans_example(work=None)
    p = pr["programs"][0]
    if withdrawn:
        p["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
        p.update(state="waiting")
        p["current"].update(lines=1, seats={"implementers": [
            {"seat": GLM, "agent": "old GLM seat", "lines": 1}]}, logins={"zai": "main"})
        p["rule"]["lines"] = 1
    answer = solved(pr)
    row = answer["programs"][0]
    greedy = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == greedy["state"] == "waiting"
    assert row["wait"]["reason"] == greedy["wait"]["reason"]
    assert row["wait"]["window"] == greedy["wait"]["window"] == "chatgpt:personal/weekly"
    assert row["binding_windows"] == greedy["binding_windows"] == ["chatgpt:personal/weekly"]
    assert row["wait"]["for"].startswith("chatgpt:personal's weekly room to reset")
    assert row["break_even"] == greedy["break_even"]
    if withdrawn:
        assert "old GLM seat is not admitted" in row["why"]
        assert row["wait"]["reason"] == "seat_not_admitted"
    import oc_allocator_cockpit as cockpit
    import test_oc_allocator_loop as loop_tests
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    # The cockpit reads the committed look through Room alone.
    loop_tests.save_look(tmp_path, {"allocation": answer, "problem": pr})
    screen = cockpit.render(answer, loop.initial_state(), {"programs": pr["programs"]})
    assert "weekly room to reset" in screen and "has room" not in screen
    assert cockpit.main(["why", p["key"]]) == 0
    text = capsys.readouterr().out
    assert "decided by solver" in text
    assert text.count("Reading at ") == 1
    assert "zai:main/weekly" not in text
    assert cockpit.main(["why", p["key"], "--all"]) == 0
    assert capsys.readouterr().out.count("Reading at ") == 2


@solver
def test_integration4_solver_pause_uses_the_shared_action_target():
    pr = problem()
    p = pr["programs"][0]
    p["rule"].update(pause="halt", why="Dan halted this program", until=None)
    row = solved(pr)["programs"][0]
    assert row["wait"] == loop.greedy_fill(pr)["programs"][0]["wait"]
    assert row["wait"]["for"] == "Dan to resume it"


@solver
def test_integration4_solver_extras_publish_debt_and_actual_spend_for_price():
    import oc_allocator_cockpit as cockpit
    pr = parity_running_problem()
    p = pr["programs"][0]
    p["credit_hours"] = {w["id"]: -8 for w in pr["windows"]}
    before = copy.deepcopy(pr)
    answer = solved(pr)
    row = answer["programs"][0]
    assert row["extras"] and row["extras_restored"]
    for wid, evidence in row["extras_context"].items():
        assert evidence["debt_neutralization"] > 0
        assert evidence["actual_extras_spend"] > 0
        assert row["extras"][wid] == pytest.approx(
            evidence["debt_neutralization"] + evidence["actual_extras_spend"])
        assert evidence["actual_extras_spend"] < evidence["debt_neutralization"]
    greedy = loop.greedy_fill(pr)["programs"][0]
    assert greedy["extras"] == pytest.approx(row["extras"])
    for wid, evidence in row["extras_context"].items():
        assert greedy["extras_context"][wid]["debt_neutralization"] == evidence["debt_neutralization"]
    selected = cockpit._plan(row, p)
    context = {"now": pr["now"], "windows": pr["windows"], "program": p}
    projected = price._program(selected, context)
    assert projected["extras"] == row["extras"]
    assert price.fits_now(selected, context, answer["solver"]["profiles"][p["key"]])["fits"]
    assert pr == before


def test_close_future_cuts_merge_without_moving_the_acted_or_cash_endpoints():
    pr = problem(windows=[
        window("chatgpt:personal", reset=12 + 5 / 60),
        window("claude:personal", reset=12 + 10 / 60),
        window("openrouter:main", reset=24 + 5 / 60, kind="cash_day", seconds=86400, unit="usd")],
        horizon=72)
    before = copy.deepcopy(pr)
    periods = plan._coalesced_periods(pr)
    cuts = {p["end"] for p in periods}
    assert periods[0] == pr["periods"][0]
    assert NOW + 12 * 3600 in cuts
    assert NOW + (12 + 5 / 60) * 3600 not in cuts
    assert NOW + (12 + 10 / 60) * 3600 not in cuts
    for hour in (24 + 5 / 60, 48 + 5 / 60):
        assert NOW + hour * 3600 in cuts
    assert NOW + 24 * 3600 not in cuts  # Keep the nearby cash edge, not the grid edge.
    assert periods[-1]["end"] == pr["periods"][-1]["end"]
    assert pr == before


def test_room_reads_the_actual_endpoint_not_a_coalesced_array_index():
    pr = problem(windows=[window("chatgpt:personal", reset=12 + 5 / 60)], horizon=18)
    w = pr["windows"][0]
    # At this endpoint the native adapter's second entry applies, even though
    # the caller's plan index no longer indexes that original array.
    amount, _, _, _ = plan._room(pr, w, NOW, NOW + 12 * 3600, 0)
    assert amount == pytest.approx(w["paced_room"][1])
    assert amount > w["paced_room"][0]


def test_a_hidden_reset_keeps_native_limits_and_discards_old_credit():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    p["share"] = .5
    w = window("chatgpt:personal", reset=12 + 5 / 60, used=90)
    p["credit_hours"][w["id"]] = 24
    pr = problem([p], [w], horizon=18)
    periods = [{"start": NOW + h * 3600, "end": NOW + (h + 6) * 3600} for h in (0, 6, 12)]
    model = plan._Model(pr, periods, True)
    columns = []
    for t in range(3):
        col = model.var(18, f"test work|{t}")
        columns.append(col)
        model.spend[0, w["id"], t] = {col: 1}
    plan._window_limits(model, None)
    reset = w["resets_at"]
    initial = next(row for row in model.rows if row.name == f"bucket mean|0|{w['id']}|{reset}")
    fresh = next(row for row in model.rows if row.name == f"bucket mean|0|{w['id']}|{periods[-1]['end']}")
    assert initial.terms[columns[2]] == pytest.approx(1 / 72)
    assert fresh.terms == {columns[2]: pytest.approx(71 / 72)}
    expected = .5 * .95 * w["limit"] * (periods[-1]["end"] - reset) / w["seconds"]
    assert fresh.upper == pytest.approx(expected)  # No old credit, used amount or spend.
    assert initial.upper > .5 * (.95 * w["limit"] - w["used"])  # Credit exists only before reset.
    assert any(row.name == f"paced mean|{w['id']}|{reset}" for row in model.rows)
    values = [0.0] * len(model.lower)
    values[columns[2]] = expected / (71 / 72) + .01
    assert plan._dot(fresh.terms, values) > fresh.upper


def test_expiry_in_a_merged_period_uses_each_reset_sides_overlap():
    pr = problem(windows=[window("chatgpt:personal", reset=12 + 5 / 60)], horizon=18)
    w = pr["windows"][0]
    route = {"account": w["account"], "prices": {w["id"]: (1, 1)}}
    start, end = NOW + 12 * 3600, NOW + 18 * 3600
    reset = w["resets_at"]
    before = 1 / (1 + (reset - NOW) / 86400)
    after = 1 / (1 + (reset + w["seconds"] - NOW) / 86400)
    expected = before / 72 + after * 71 / 72
    assert plan._expiry_weight(pr, route, start, end) == pytest.approx(expected)
    assert expected != pytest.approx((before + after) / 2)


def test_independent_check_records_raw_and_polished_residuals():
    model = plan._Model({}, [], True)
    small = [model.var(5e-8, f"short period work|{i}") for i in range(3)]
    route = model.var(1, "route balance amount")
    model.row(0, 0, {**{col: 1 for col in small}, route: -1}, "short period route balance")
    raw = [1.25e-7] * 3 + [3.75e-7]
    # Every raw bound is inside the loaded absolute tolerance. Clamping three
    # tiny-period columns independently can accumulate into a rejecting row.
    assert plan._feasible(model, raw)
    diagnostics = {}
    assert plan._polish(model, raw, diagnostics=diagnostics) is None
    assert diagnostics["raw_violations"] == []
    witness = diagnostics["polished_violations"][0]
    assert witness["name"] == "short period route balance"
    assert witness["activity"] == pytest.approx(-2.25e-7)
    assert witness["residual"] == pytest.approx(2.25e-7)
    assert witness["tolerance"] == plan.FEASIBILITY_TOL
    assert diagnostics["changed_column_count"] == 3


def test_legal_future_bound_dust_keeps_its_balancing_equality():
    model = plan._Model({}, [], True)
    x, y, route = [model.var(1, name) for name in ("future work x", "future work y", "future route")]
    model.flows = [{"column": x, "period": 1}, {"column": y, "period": 1}]
    model.route_group[route] = (0, 1)
    model.row(0, 0, {x: 1, y: 1, route: -1}, "future route balance")
    raw = [-9.280210311177135e-8, 1.6748905181884766e-7, 0.0]
    assert plan._feasible(model, raw)
    polished = plan._polish(model, raw)
    assert polished == raw
    assert plan._feasible(model, polished)
    # A future point outside the solver's precision is still rejected.
    raw[x] = -2 * plan.FEASIBILITY_TOL
    assert plan._polish(model, raw) is None


@solver
def test_extras_kernel_grant_separates_old_debt_from_actual_pool_spend():
    p = program(work=None, choices=[seat(SOL, "chatgpt")])
    w = window("chatgpt:personal", reset=6, limit=18 / .95)
    p.update(state="running", hard=False, share=1 / 3)
    p["credit_hours"][w["id"]] = -12
    p["current"].update(lines=3, seats={"implementers": [{"seat": SOL, "agent": SOL, "lines": 3}]},
                        logins={"chatgpt": "personal"})
    pr = problem([p], [w], horizon=6)
    pr["programs"][0]["prices"][(SOL, "implementers")][w["id"]].update(mean=1, p90=1)
    original_credit = copy.deepcopy(pr["programs"][0]["credit_hours"])
    answer = solved(pr)
    evidence = kernel_check(pr, answer)
    grant = evidence["programs"][p["key"]][w["id"]]
    pool = evidence["windows"][w["id"]]
    assert grant["debt_neutralization"] == pytest.approx(6)
    assert grant["actual_extras_spend"] == pytest.approx(18, rel=3e-6)
    assert grant["context_grant"] == pytest.approx(24, rel=3e-6)
    assert pool["actual_extras_spend"] <= pool["room_after_in_share"] + 1e-9
    assert pr["programs"][0]["credit_hours"] == original_credit


@solver
def test_real_look_certifies_after_short_future_periods_are_merged():
    pr = load_json(FIXTURES / "real-look-2026-11-16.problem.json")
    answer = solved(pr, seconds=60)
    assert answer["solver"]["stage_proofs"]["plan"]["required_proved"]
    assert answer["solver"]["shape"]["plan"]["periods"] == 26
    assert answer["solver"]["forecasts"][pr["programs"][0]["key"]][0]["end"] == pr["periods"][0]["end"]


def network_product_problem(*, lesser="support", exposure=.25):
    """A fixed-role product, including zero-cost and zero-exposure lesser seats."""
    p = program(work=12, choices=[seat(SOL, "chatgpt", tier=(
        "acceptable" if lesser in ("implementers", "both") else "preferred"))])
    p["share"] = 1
    p["ladders"]["support"] = {
        "roles": ["navigator", "test analyst"], "exposure": exposure,
        "seats": [seat("claude-opus-5-5@max", "claude", tier=(
            "acceptable" if lesser in ("support", "both") else "preferred"))]}
    if lesser == "override":
        p["role_overrides"]["test analyst"] = {
            "ladder": "support", "exposure": exposure, "strict": False, "care": "open", "importance": 2,
            "roles": ["test analyst"],
            "seats": [seat("claude-haiku-5-5@high", "claude", tier="last_resort")]}
    return problem([p], [window("chatgpt:personal", limit=10000),
                         window("claude:personal", limit=10000)], horizon=6)


@solver
@pytest.mark.parametrize("lesser,exposure", [
    ("none", .25), ("implementers", .25), ("support", .25), ("both", .25),
    ("override", .6), ("support", 0), ("override", 0)])
def test_network_lesser_work_counts_every_role_once(lesser, exposure):
    pr = network_product_problem(lesser=lesser, exposure=exposure)
    answer = solved(pr)
    forecast = answer["solver"]["forecasts"][pr["programs"][0]["key"]][0]
    assert forecast["accepted_work"] == pytest.approx(12, rel=3e-6)
    assert forecast["lesser_choice_work"] == pytest.approx(
        0 if lesser == "none" else forecast["accepted_work"], abs=1e-8)
    item = pr["programs"][0]
    blocks = plan._blocks(item)
    choices = {name: plan._routes(pr, item, block) for name, block in blocks.items()}
    quality = plan._casts(pr, item, blocks, choices, item["options"][0], NOW, NOW + 21600, 0)[0][1]
    assert forecast["value"] == pytest.approx(12 * quality * 2 ** (-3 / item["patience_hours"]), rel=3e-6)


def test_network_shares_implementer_classes_and_splits_same_tier_seats(monkeypatch):
    p = program(work=12, choices=[seat(SOL, "chatgpt"), seat("gpt-6.1-sol@xhigh", "chatgpt")])
    p["ladders"]["support"] = {
        "roles": ["navigator"], "exposure": .25,
        "seats": [seat("claude-opus-5-5@max", "claude"),
                  seat("claude-haiku-5-5@high", "claude", tier="acceptable")]}
    p["options"][0]["eta"] = {"support": .1}
    pr = problem([p], [window("chatgpt:personal", limit=10000),
                       window("claude:personal", limit=10000)], horizon=6)
    monkeypatch.setattr(plan, "_casts", lambda *args, **kwargs: pytest.fail("The network enumerated whole teams"))
    first = plan._build_model(pr, relaxed=True, prune_seats=False)
    assert sum(name.startswith("work|") for name in first.names) == 2
    assert sum(name.startswith("arc|") for name in first.names) == 2
    pr["programs"][0]["ladders"]["support"]["seats"].append(
        seat("claude-opus-5-5@xhigh", "claude", tier="acceptable"))
    pr["programs"][0]["prices"][("claude-opus-5-5@xhigh", "support")] = copy.deepcopy(
        pr["programs"][0]["prices"][("claude-haiku-5-5@high", "support")])
    second = plan._build_model(pr, relaxed=True, prune_seats=False)
    assert sum(name.startswith("arc|") for name in second.names) == 2
    assert sum(name.startswith("seat flow|") for name in second.names) == 2
    assert first.casts[0, 0, "thorough"] == 4
    assert second.casts[0, 0, "thorough"] == 6
    # A different implementer speed is another class, not an averaged source.
    pr["programs"][0]["speed"]["gpt-6.1-sol@xhigh"] = 2
    third = plan._build_model(pr, relaxed=True, prune_seats=False)
    assert sum(name.startswith("arc|") for name in third.names) == 4


def test_network_polish_preserves_future_arc_and_seat_split_dust():
    model = plan._Model({}, [], True)
    source, arc, split = [model.var(1, name) for name in ("future source", "future arc", "future seat split")]
    model.flows = [{"column": source, "period": 1}]
    model.group_routes[0, 1] = [arc, split]
    model.row(0, 0, {source: 1, arc: -1}, "network state balance")
    model.row(0, 0, {arc: 1, split: -1}, "network seat split")
    raw = [-9e-8, -9e-8, -9e-8]
    assert plan._polish(model, raw) == raw


def network_real_problem(priced=None):
    """Frozen real look with the study's explicitly guessed scaling loads."""
    recipe = json.loads((FIXTURES / "network-acceptance.json").read_text())
    pr = load_json(FIXTURES / recipe["source"])
    for p in pr["programs"]:
        names = (recipe["priced_subset"] if priced == "subset" else
                 [name for name in p["ladders"] if name != "implementers"] if priced == "all" else ())
        for option in p["options"]:
            for name in names:
                if (name in p["ladders"] and not option["eta"].get(name) and
                        not p.get("overhead_seat_hours_per_hour", {}).get(name)):
                    option["eta"][name] = recipe["support_eta_guess"].get(
                        name, recipe["otherwise_unpriced_eta_guess"])
    return plan._loads(plan._json(pr))


def network_reference_stage(pr, monkeypatch, deadline, *, whole_teams=False, **kwargs):
    build = plan._build_model
    with monkeypatch.context() as patch:
        patch.setattr(plan, "_build_model", lambda *args, **options: build(
            *args, **options, _whole_teams=whole_teams))
        return plan._stage(pr, deadline, **kwargs)


def assert_network_phase_parity(first, second):
    """Compare protected optima and require the explicit tie passes in both forms."""
    a = {row["name"]: row for row in first.phases}
    b = {row["name"]: row for row in second.phases}
    assert first.required_proved and second.required_proved, (a, b)
    names = ["buckets", "primary value", "expiry"]
    if first.model.relaxed and second.model.relaxed:
        names.append("ties (folded)")
    for name in names:
        assert name in a and name in b
        if a[name]["required"]:
            assert a[name]["proved"] and b[name]["proved"], (name, a[name], b[name])
        if a[name]["proved"] and b[name]["proved"]:
            assert a[name]["optimum"] == pytest.approx(b[name]["optimum"], rel=1e-6, abs=1e-6), (
                name, a[name], b[name])
    # WO-1 changes only the stage that publishes today's choices. The horizon
    # retains its original folded tie and its original parity check.
    if not first.model.relaxed:
        assert any(name.startswith("ties · ") for name in a)
        assert any(name.startswith("ties · ") for name in b)


@solver
@pytest.mark.parametrize("priced", [None, "subset"])
def test_network_real_phase_and_same_room_whole_line_parity(priced, monkeypatch, record_property):
    pr = network_real_problem(priced)
    pr["programs"].sort(key=lambda p: (p.get("queue_place", 0), p["key"]))
    deadline = time.perf_counter() + 300
    network, nr, nt = network_reference_stage(pr, monkeypatch, deadline, relaxed=True)
    whole, wr, wt = network_reference_stage(pr, monkeypatch, deadline, relaxed=True, whole_teams=True)
    assert_network_phase_parity(nr, wr)
    room = {(i, w["id"]): max(0, plan._dot(network.spend.get((i, w["id"], 0), {}), nr.values))
            for i in range(len(pr["programs"])) for w in pr["windows"]}
    origins = {i for i, value in nr.primary_work.items() if value == 0}
    # Production keeps its existing one-percent policy. Only this internal
    # equivalence comparison asks both integer forms to prove the same optimum.
    monkeypatch.setattr(plan, "WHOLE_LINE_MIP_GAP", 1e-7)
    looks = []
    for reference in (False, True):
        model, run, timing = network_reference_stage(
            pr, monkeypatch, deadline, whole_teams=reference, relaxed=False,
            first_room=room, canonical_origins=origins)
        looks.append((model, run, timing))
    assert_network_phase_parity(looks[0][1], looks[1][1])
    record_property("network_comparison", plan._json({
        "priced": priced, "inputs_sha256": loop.digest(pr),
        "plan": {
            "network": {"shape": plan._shape(network, nr), "criteria": nr.phases, "timing": nt},
            "whole_teams": {"shape": plan._shape(whole, wr), "criteria": wr.phases, "timing": wt}},
        "same_room_whole_line": {
            name: {"shape": plan._shape(model, run), "criteria": run.phases, "timing": timing}
            for name, (model, run, timing) in zip(("network", "whole_teams"), looks)}}))
    assert len(network.lower) < len(whole.lower)


@solver
def test_network_all_ten_support_roles_priced_in_budget_same_bytes(monkeypatch, record_property):
    recipe = json.loads((FIXTURES / "network-acceptance.json").read_text())
    pr = network_real_problem("all")
    for p in pr["programs"]:
        assert len(p["ladders"]) == 11  # Implementers plus all ten support ladders.
        for name in p["ladders"]:
            if name != "implementers":
                assert all(option["eta"].get(name, 0) > 0 or
                           p.get("overhead_seat_hours_per_hour", {}).get(name, 0) > 0 for option in p["options"])
    # Ask for a proof in this acceptance fixture, not merely the production
    # whole-line policy's existing one-percent incumbent. No runtime knob moves.
    monkeypatch.setattr(plan, "WHOLE_LINE_MIP_GAP", 1e-7)
    answers = [solved(pr, seconds=recipe["budget_seconds"]) for _ in range(2)]
    assert plan._json(answers[0]) == plan._json(answers[1])
    for answer in answers:
        assert answer.timings["total_seconds"] < recipe["budget_seconds"]
        assert answer["solver"]["required_criteria_proved"], answer["solver"]["criteria"]
        assert answer["solver"]["shape"]["plan"]["columns"] < 100000
        by_key = {row["key"]: row for row in answer["programs"]}
        for key, expected in recipe["expected_running_implementers"].items():
            row = by_key[key]
            assert row["lines"] == expected["lines"]
            current = next(p["current"] for p in pr["programs"] if p["key"] == key)
            dormant = answer["solver"]["forecasts"][key][0]["primary_hours"] == 0
            # WO-1 removes the old arbitrary audit on the dormant row.
            assert row["audit_level"] == (current.get("audit_level") if dormant else expected["audit_level"])
            assert [{"seat": s["seat"], "lines": s["lines"]} for s in row["seats"]["implementers"]] == expected["seats"]
        reference = recipe["whole_team_reference"]
        working = by_key[reference["working_program"]]
        assert {name: working["seats"][name]["seat"] for name in reference["support_seats"]} == reference["support_seats"]
        forecasts = answer["solver"]["forecasts"]
        assert forecasts[reference["working_program"]][0]["primary_hours"] > 0
        assert forecasts[reference["zero_work_program"]][0]["primary_hours"] == 0
    record_property("all_roles_priced", plan._json({
        "fixture_loads": "Guessed scaling loads from the reframing study, not production telemetry",
        "answer_sha256": loop.digest(answers[0]), "shape": answers[0]["solver"]["shape"],
        "criteria": answers[0]["solver"]["criteria"],
        "timing_repeats": [answer.timings for answer in answers],
        "programs": answers[0]["programs"]}))


def network_three_tier_problem():
    p = program(work=30, program_class="critical", choices=[
        seat(SOL, "chatgpt"), seat(GLM, "zai", tier="acceptable"),
        seat("deepseek-v4.1-flash@max", "go", tier="last_resort")])
    p.update(share=1, care="open", importance=2)
    p["ladders"]["implementers"].update(care="open", importance=2)
    p["ladders"]["support"] = {
        "roles": ["navigator", "test analyst"], "care": "open", "importance": 2, "exposure": .6,
        "seats": [seat("claude-opus-5-5@max", "claude"),
                  seat("gpt-6.1-sol@xhigh", "chatgpt", tier="acceptable"),
                  seat("deepseek-v4.1-flash@max", "go", tier="last_resort")]}
    p["ladders"]["deciding"] = {
        "roles": ["adjudicator"], "care": "open", "importance": 2, "exposure": 1,
        "seats": [seat("claude-opus-5-5@max", "claude"),
                  seat("claude-fable-5-2@max", "claude", tier="acceptable"),
                  seat("claude-haiku-5-5@high", "claude", tier="last_resort")]}
    p["role_overrides"]["test analyst"] = {
        **copy.deepcopy(p["ladders"]["support"]), "ladder": "support", "roles": ["test analyst"]}
    p["options"][0]["eta"] = {"support": .8, "deciding": .4}
    pr = problem([p], [window("chatgpt:personal", reset=12, limit=10),
                       window("claude:personal", reset=12, limit=4),
                       window("zai:main", reset=12, limit=1000),
                       window("go:main", reset=12, limit=1000)], horizon=12)
    for name, cells in pr["programs"][0]["prices"].items():
        for cell in cells.values():
            cell.update(mean=1, p90=1)
    # The override has its own seat-hour fraction but shares the parent prices.
    return plan._loads(plan._json(pr))


@solver
def test_network_three_tier_continuous_product_and_role_override_parity(monkeypatch, record_property):
    pr = network_three_tier_problem()
    deadline = time.perf_counter() + 60
    results = [network_reference_stage(pr, monkeypatch, deadline, relaxed=True, whole_teams=reference)
               for reference in (False, True)]
    assert_network_phase_parity(results[0][1], results[1][1])
    forecasts = [plan._period_output(model, run.values, 0, t)
                 for model, run, _ in results[:1] for t in range(len(model.periods))]
    assert sum(row["lesser_choice_work"] for row in forecasts) > 1
    assert sum(row["lesser_choice_work"] for row in forecasts) <= sum(row["accepted_work"] for row in forecasts) + 1e-6
    record_property("three_tier_continuous", plan._json({
        name: {"shape": plan._shape(model, run), "criteria": run.phases, "timing": timing}
        for name, (model, run, timing) in zip(("network", "whole_teams"), results)}))


EXACT_BYTE_BASELINE = json.loads((FIXTURES / "exact-byte-baseline-5e6226dc.json").read_text())


def historical_exact_json(problem, answer):
    """Verify Leg 21's additive display provenance, then keep every historical byte."""
    legacy = copy.deepcopy(answer)
    programs = {p["key"]: p for p in problem["programs"]}
    for row in legacy.get("programs", []):
        credits = programs[row["key"]].get("credit_hours", {})
        source = min(credits, key=lambda wid: (credits[wid], wid), default=None)
        assert row.pop("pace_window", None) == source
    return plan._json(legacy)


@solver
@pytest.mark.parametrize("factory,args,kwargs,expected", EXACT_BYTE_BASELINE["rows"])
def test_quality_cap_preserves_leg4_exact_bytes(factory, args, kwargs, expected):
    pr = globals()[factory](*args, **kwargs)
    # Compare identical recorded inputs, not a newly compiled 600-second
    # language block against the old 300-second input digest.
    if pr["language"]["defaults"]["solve_seconds"] == 600:
        pr["language"]["defaults"]["solve_seconds"] = 300
    answer = plan.solve(pr, time_limit=300)
    # Keep Leg 21's display projection. WO-1's separately accepted tie updates
    # and every original hash are recorded in the fixture metadata [ap:KF7VUY].
    assert hashlib.sha256(historical_exact_json(pr, answer).encode()).hexdigest() == expected
    assert "capped_cells" not in answer.get("solver", {})


def quality_cap_problem(*, zero_exposure_override=False):
    p = program(work=12, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    for name, role in (("support", "navigator"), ("helpers", "helper"), ("authors", "prose writer")):
        p["ladders"][name] = {
            "roles": [role], "care": "flexible", "importance": 5, "exposure": .25,
            "seats": [seat("claude-opus-5-5@max", "claude"),
                      seat("deepseek-v4.1-flash@max", "go", tier="acceptable")]}
    p["options"][0]["eta"] = {name: .1 for name in ("support", "helpers", "authors")}
    if zero_exposure_override:
        p["role_overrides"]["prose writer"] = {
            **copy.deepcopy(p["ladders"]["authors"]), "ladder": "authors", "exposure": 0}
    pr = problem([p], [window("chatgpt:personal", limit=10000),
                       window("claude:personal", reset=24, limit=100, used=100),
                       window("go:main", limit=10000)], horizon=6)
    if zero_exposure_override:
        for name in ("support", "helpers"):
            pr["programs"][0]["prices"][("claude-opus-5-5@max", name)]["claude:personal/weekly"].update(
                mean=0, p90=0)
    return pr


@solver
@pytest.mark.parametrize("zero_exposure_override", [False, True])
def test_quality_cap_first_order_tail_and_complete_lesser_union(zero_exposure_override):
    pr = quality_cap_problem(zero_exposure_override=zero_exposure_override)
    model = plan._build_model(pr, relaxed=False, quality_state_cap=1)
    run = plan._ordered_solve(model, time.perf_counter() + 30)
    assert run.required_proved, run.phases
    assert model.capped_cells
    assert all(row["quality_states"] <= 1 for row in model.capped_cells.values())
    output = plan._period_output(model, run.values, 0, 0)
    expected_quality = 1 if zero_exposure_override else 1 - 3 * .05
    expected = 12 * 2 ** (-3 / pr["programs"][0]["patience_hours"]) * expected_quality
    assert output["value"] == pytest.approx(expected, rel=3e-6)
    assert output["accepted_work"] == pytest.approx(12, rel=3e-6)
    assert output["lesser_choice_work"] == pytest.approx(output["accepted_work"], abs=1e-8)
    assert plan._dot(model.cap_penalties[0, 0], run.values) >= 0
    # The native window rows, not a new approximation-specific refusal,
    # keep all paid Claude work off the full allowance.
    assert plan._dot(model.spend.get((0, "claude:personal/weekly", 0), {}), run.values) == pytest.approx(0, abs=1e-9)


def quality_open_problem(count=None, claude_used=None):
    """The study's open-care and running-clone transforms, on the saved look."""
    real = network_real_problem()
    pr = copy.deepcopy(real)
    if count is not None:
        base = [p for p in real["programs"] if p["state"] == "running"]
        words = sorted(pr["language"]["classes"], key=lambda key: pr["language"]["classes"][key]["patience_hours"])
        pr["programs"], pr["seed"] = [], 0
        for i in range(count):
            p = copy.deepcopy(base[i % len(base)])
            word, key = words[i % len(words)], f"clone-{count}-0-{i}"
            p.update(key=key, program=key, words=f"synthetic program {i + 1}", queue_place=i + 1,
                     queue_weight=pr["language"]["defaults"]["queue_decay"] ** i,
                     **{"class": word, "patience_hours": pr["language"]["classes"][word]["patience_hours"],
                        "share": pr["language"]["classes"][word]["share"]})
            pr["programs"].append(p)
    donor = next(p for p in real["programs"] if p["care"] == "open")
    recipe = json.loads((FIXTURES / "network-acceptance.json").read_text())
    for p in pr["programs"]:
        for name in ("ladders", "prices", "speed", "audit_levels", "options", "care", "importance"):
            p[name] = copy.deepcopy(donor[name])
        for option in p["options"]:
            for name in p["ladders"]:
                if (name != "implementers" and not option["eta"].get(name) and
                        not p.get("overhead_seat_hours_per_hour", {}).get(name)):
                    option["eta"][name] = recipe["support_eta_guess"].get(name, .02)
    if claude_used is not None:
        for w in pr["windows"]:
            if w["pool"] == "claude" and w.get("scope", "account") == "account" and w["kind"] == "weekly":
                w["used"] = claude_used
                w["paced_room"] = [loop.paced_room(w, p["end"], pr["now"], pr["language"]["defaults"]["aim"])
                                   for p in pr["periods"]]
    return plan._loads(plan._json(pr))


@pytest.mark.parametrize("claude_used", [None, 45])
def test_quality_cap_budget_keeps_five_open_programs_exact_between_five_and_ten_minutes(claude_used):
    forecast = plan._quality_budget(quality_open_problem(claude_used=claude_used), 48, 600)
    assert 300 < forecast["estimated_exact_seconds"] < 600
    assert not forecast["use_cap"]


def test_quality_cap_budget_selects_capped_form_only_past_ten_minutes():
    forecast = plan._quality_budget(quality_open_problem(count=6), 48, 600)
    assert forecast["estimated_exact_seconds"] > 600
    assert forecast["count_is_lower_bound"] and forecast["use_cap"]
    assert not plan._quality_budget(problem(), 48, 600)["use_cap"]


def test_quality_cap_ten_minute_budget_and_existing_nonoverlap_owners(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    assert compiler.LANGUAGE["defaults"]["solve_seconds"] == 600
    directory = tmp_path / "state"
    monkeypatch.setattr(loop, "state_dir", lambda: directory)
    monkeypatch.setattr(loop, "read_live", lambda *args: pytest.fail("A second look passed the flock"))
    with loop.LookLock(directory):
        assert loop.main_run([]) == 3
    assert "another look holds the lock" in capsys.readouterr().out
    monkeypatch.setattr(loop, "UNIT_DIR", tmp_path / "units")
    monkeypatch.setattr(loop.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout="", stderr=""))
    assert loop.timer("install") == 0
    service = (loop.UNIT_DIR / "opencode-allocator.service").read_text()
    timer = (loop.UNIT_DIR / "opencode-allocator.timer").read_text()
    assert "Type=oneshot" in service and "TimeoutStartSec=0" in service
    assert "OnCalendar=*-*-* *:00,15,30,45:00" in timer and "Persistent=true" in timer


def over_budget_quality_forecast(monkeypatch):
    """Exercise cap publication cheaply; the real six-program forecast is tested above."""
    monkeypatch.setattr(plan, "_quality_budget", lambda p, n, seconds, **kwargs: {
        "use_cap": True, "flow_columns": 750001, "estimated_exact_seconds": 600.0008,
        "count_is_lower_bound": True, "seconds_per_flow_column": .0008, "budget_seconds": seconds})


@solver
def test_quality_cap_label_is_sparse_and_exact_json_stays_unchanged():
    pr = problem()
    pr["language"]["defaults"]["solve_seconds"] = 300
    answer = plan.solve(pr, time_limit=300)
    assert answer.formulation == "exact"
    for key in ("formulation", "quality_state_cap", "capped_cells", "capped_programs",
                "quality_loss", "quality_cap_forecast"):
        assert key not in answer["solver"]
    assert not any("Solver quality product capped" in note for note in answer["notes"])
    assert hashlib.sha256(historical_exact_json(pr, answer).encode()).hexdigest() == EXACT_BYTE_BASELINE["rows"][0][3]


@solver
def test_quality_cap_dispatches_exact_between_five_and_ten_minutes(monkeypatch):
    monkeypatch.setattr(plan, "_quality_budget", lambda p, n, seconds, **kwargs: {
        "use_cap": False, "flow_columns": 562500, "estimated_exact_seconds": 450,
        "count_is_lower_bound": False, "seconds_per_flow_column": .0008, "budget_seconds": seconds})
    stage, selected = plan._stage, []
    def record(*args, **kwargs):
        selected.append(kwargs["quality_state_cap"])
        return stage(*args, **kwargs)
    monkeypatch.setattr(plan, "_stage", record)
    pr = quality_cap_problem()
    answer = solved(pr, seconds=30, quality_state_cap=1)
    assert len(selected) == 2 and all(math.isinf(cap) for cap in selected)
    assert answer.formulation == "exact" and "capped_cells" not in answer["solver"]
    value = answer["solver"]["forecasts"][pr["programs"][0]["key"]][0]["value"]
    assert value == pytest.approx(12 * .95 ** 3 * 2 ** (-3 / pr["programs"][0]["patience_hours"]), rel=3e-6)


@solver
def test_quality_cap_label_bound_same_form_in_both_stages_and_same_bytes(monkeypatch):
    import oc_allocator_cockpit as cockpit
    over_budget_quality_forecast(monkeypatch)
    pr = quality_cap_problem()
    answers = [solved(pr, seconds=30, quality_state_cap=1) for _ in range(2)]
    first = answers[0]
    assert plan._json(first) == plan._json(answers[1])
    assert first.formulation == first["solver"]["formulation"] == "capped at 1"
    assert first["solver"]["quality_state_cap"] == 1
    assert first["solver"]["capped_programs"] == [pr["programs"][0]["key"]]
    cells = first["solver"]["capped_cells"]
    assert {row["stage"] for row in cells} == {"plan", "one look"}
    assert all(row["quality_states"] <= 1 and row["ladders"] for row in cells)
    assert first["solver"]["quality_cap_forecast"]["budget_seconds"] == 600
    exact = solved(pr, seconds=30, quality_state_cap=64)
    bound = first["solver"]["quality_loss"]["selected_value_understatement_bound"]
    assert first["solver"]["quality_loss"]["measured_optimality_loss"] is None
    assert 0 <= exact["solver"]["V"] - first["solver"]["V"] <= bound + 1e-6
    notes = [note for note in first["notes"] if note.startswith("Solver quality product capped")]
    assert len(notes) == 1
    text = cockpit.render(first, loop.initial_state(), {"programs": pr["programs"]})
    assert text.count(notes[0]) == 1


@solver
def test_quality_cap_failed_plan_still_carries_its_cap_label(monkeypatch):
    over_budget_quality_forecast(monkeypatch)
    monkeypatch.setattr(plan._Highs, "run", lambda *args: (None, False, "Time limit (fixture)", None))
    answer = plan.solve(quality_cap_problem(), time_limit=30, quality_state_cap=1)
    assert answer["status"] == "timeout"
    assert answer.formulation == answer["solver"]["formulation"] == "capped at 1"
    assert answer["solver"]["quality_loss"]["selected_value_understatement_bound"] is None


@solver
def test_quality_cap_construction_timeout_retains_its_partial_form_label(monkeypatch):
    over_budget_quality_forecast(monkeypatch)
    check = plan._check_time
    def stop(deadline, where, model=None):
        return check(-1 if where == "building a first-order quality layer" else deadline, where, model)
    monkeypatch.setattr(plan, "_check_time", stop)
    answer = plan.solve(quality_cap_problem(), time_limit=30, quality_state_cap=1)
    assert answer["status"] == "timeout" and answer["stage"] == "construction"
    assert answer.formulation == "capped at 1" and answer["solver"]["capped_cells"]
