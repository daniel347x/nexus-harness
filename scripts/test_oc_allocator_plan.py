"""G3's /2 correctness fixtures and reproducible in-process timing inputs."""
import copy
import importlib.util
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys

import pytest

import oc_allocator_compile as compiler
import oc_allocator_loop as loop
import oc_allocator_plan as plan
import oc_allocator_price as price


HAS_HIGHS = importlib.util.find_spec("highspy") is not None
solver = pytest.mark.skipif(not HAS_HIGHS, reason="HiGHS is not installed in this Python")
NOW = 1794787200.0
SOL = "gpt-6.1-sol-fast@xhigh"
GLM = "glm-5.3@max"
FIXTURES = Path(__file__).parent / "fixtures/allocator/plan"


def window(account, *, reset=168, limit=100, used=0, kind="weekly", scope="account",
           model=None, seconds=604800, unit="points", suffix=None):
    return {"id": f"{account}/{suffix or kind}", "account": account, "pool": account.split(":")[0],
            "kind": kind, "scope": scope, "model": model, "unit": unit,
            "limit": limit, "used": used, "resets_at": NOW + reset * 3600 if reset is not None else None,
            "seconds": seconds, "reserve_per_day": 0, "in_flight_p90": 0, "committed_p90": 0,
            "basis": "measured", "lands": [50, 50], "opens_at_first_use": False}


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
                p["prices"].setdefault(f"{s['seat']}|{name}", {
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
    p["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"].update(mean=.4, p90=.4)
    p["prices"][f"{GLM}|implementers"]["zai:main/weekly"].update(mean=4500, p90=4500)
    return result


def solved(p, *, seconds=10):
    answer = plan.solve(p, time_limit=seconds)
    assert answer.get("schema") == "seat-allocation/2", answer
    assert answer["decider"] == "solver"
    assert answer["solver"]["proved"]
    assert all(phase["proved"] for phase in answer["solver"]["criteria"])
    assert answer["inputs_sha256"] == loop.digest(p)
    kernel_check(p, answer)
    return answer


def kernel_check(p, answer):
    """The shared independent kernel, with every other program's fleet spend."""
    profiles = answer["solver"]["profiles"]
    by_key = {row["key"]: row for row in answer["programs"]}
    for program_row in p["programs"]:
        row = by_key[program_row["key"]]
        context_program = copy.deepcopy(program_row)
        context_program["extras"] = {}
        for window_row in p["windows"]:
            own = profiles[program_row["key"]].get(window_row["id"], [])
            room = window_row["paced_room"][0]
            if room is not None:
                spend = sum(item["mean"] for item in own)
                share_room = context_program["share"] * room
                context_program["extras"][window_row["id"]] = max(0, spend - share_room)
        windows = copy.deepcopy(p["windows"])
        for w in windows:
            # G1's committed_p90 already describes the allocation being
            # replaced, not another future copy of that same allocation.
            w["committed_p90"] = plan._external_commitments(p, w)
            others = []
            for other in p["programs"]:
                if other["key"] == program_row["key"]:
                    continue
                parts = profiles[other["key"]].get(w["id"], [])
                if parts:
                    others.append({"mean": sum(part["mean"] for part in parts),
                                   "p90": price.aggregate_p90(parts)})
            w["other_commitments"] = others
        context = {"now": p["now"], "windows": windows, "program": context_program}
        selected = {key: row[key] for key in ("lines", "audit_level", "final_audit", "seats", "role_seats", "logins")}
        check = price.fits_now({**selected, "program": program_row["key"]}, context, profiles[program_row["key"]])
        assert check["fits"], (program_row["key"], check, row, profiles)


@pytest.mark.parametrize("program_class", ["ordinary", "critical"])
@pytest.mark.parametrize("work", [12, 40])
@pytest.mark.parametrize("reset", [18, 96])
@solver
def test_dans_example_full(program_class, work, reset):
    p = dans_example(program_class, work, reset)
    answer = solved(p)
    first = answer["solver"]["forecasts"][p["programs"][0]["key"]][0]
    if program_class == "ordinary" and work == 12 and reset == 18:
        assert answer["programs"][0]["lines"] == 0
        assert first["accepted_work"] == 0
    else:
        assert first["accepted_work"] > 0
        assert set(first["work_by_seat"]) == {GLM}
    if program_class == "ordinary" and work == 40 and reset == 18:
        assert first["accepted_work"] == pytest.approx(18, abs=1e-5)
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
    fixture = json.loads(loop_tests.FIXTURE.read_text())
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
        p.update(queue_place=i + 1, hard=False)
        p["ladders"]["deciding"] = {"roles": ["adjudicator"], "exposure": 1.0,
                                   "seats": [seat("claude-opus-5-5@max", "claude")]}
        p["options"][0]["eta"] = {"deciding": .1}
        programs.append(p)
    result = problem(programs, windows)
    for p in result["programs"]:
        p["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"].update(mean=.4, p90=.42)
        p["prices"][f"{GLM}|implementers"]["zai:main/weekly"].update(mean=4500, p90=4600)
        p["prices"]["claude-opus-5-5@max|deciding"]["claude:personal/weekly"].update(mean=.15, p90=.16)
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
    pr["programs"][0]["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"].update(mean=1, p90=1)
    answer = solved(pr)
    profile = answer["solver"]["fleet_profiles"]["chatgpt:personal/weekly"][0]
    assert profile["mean"] == pytest.approx(.95 * pr["windows"][0]["limit"], abs=1e-5)
    pr["programs"][0]["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"]["p90"] = 2
    answer = plan.solve(pr)
    assert answer.get("schema") == "seat-allocation/2", answer
    profile = answer["solver"]["fleet_profiles"]["chatgpt:personal/weekly"][0]
    assert profile["p90"] <= pr["windows"][0]["limit"] + 1e-6
    assert profile["mean"] < .95 * pr["windows"][0]["limit"]


@pytest.mark.parametrize("reset,used,expected", [(84, 50, True), (6, 99, False)])
@solver
def test_eighteen_hour_burst_midweek_and_before_reset(reset, used, expected):
    p = program(work=18, choices=[seat(SOL, "chatgpt")])
    p["share"] = 1
    pr = problem([p], [window("chatgpt:personal", reset=reset, limit=100, used=used)], horizon=6)
    pr["programs"][0]["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"].update(mean=.1, p90=.1)
    answer = solved(pr)
    work = answer["solver"]["forecasts"][p["key"]][0]["accepted_work"]
    assert (work >= 18 - 1e-5) is expected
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
    pr["programs"][0]["prices"][f"{SOL}|implementers"][short["id"]].update(mean=20, p90=20)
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
    pr["programs"][0]["prices"][f"{key}|implementers"][allowance["id"]].update(mean=1, p90=1)
    # A model window at 94 percent is on the existing window watch, not a
    # second funding share. It cannot start another Fable leg.
    answer = solved(pr)
    assert answer["programs"][0]["lines"] == 0
    alias = copy.deepcopy(pr)
    alias["windows"][1]["model"] = "Fable"
    answer = solved(alias)
    assert answer["programs"][0]["lines"] > 0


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
    pr["programs"][0]["prices"]["claude-opus-5-5@xhigh|deciding"] = {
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
        p["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"].update(mean=1, p90=1)
    answer = solved(pr)
    work = [answer["solver"]["forecasts"][p["key"]][0]["accepted_work"] for p in pr["programs"]]
    assert work == pytest.approx([12, 6], abs=1e-5)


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
    p = dans_example()
    answer = plan.solve(p, method=method)
    assert answer.get("schema") == "seat-allocation/2", answer
    assert answer["solver"]["method"] == method
    assert answer["programs"][0]["lines"] == 0
    assert ("not the joined optimum" in answer["solver"]["proof_scope"]) is (method == "two-stage")
    assert plan.solve(p, time_limit=300, method=method).get("schema") == "seat-allocation/2"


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
    cell = p["programs"][0]["prices"][f"{SOL}|implementers"]["chatgpt:personal/weekly"]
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
