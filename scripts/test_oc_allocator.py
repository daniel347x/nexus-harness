"""Tests for oc_allocator, the seat allocator's deterministic fit (design page 2 [ap:F2VZM6] §7).

Hand-checkable fixtures, the problem files written from page 1's pool table, the properties (no returned scenario
breaks a cap, more budget never lowers the best score, the same input gives byte-identical output), one no-solution
case, one too-complex case, and the loud validation errors. Caps are re-checked here with independent arithmetic, and
the branch-and-bound is checked against brute force on small seeded random problems.
"""
from __future__ import annotations

import copy
import itertools
import json
import math
import os
import random
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_allocator as al

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "allocator"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _peak_hours(clock, start: datetime, hours: float) -> float:
    """Peak hours in [start, start + hours), counted minute by minute (none of these clocks crosses midnight)."""
    windows = []
    for text in [clock] if isinstance(clock, str) else clock:
        days, rest = text.split(" ", 1)
        days = set({"weekdays": range(5), "weekends": range(5, 7), "daily": range(7)}[days])
        for part in rest.replace(" UTC", "").split(","):
            a, b = part.strip().split("-")
            windows.append((days, int(a[:2]) * 60 + int(a[3:]), int(b[:2]) * 60 + int(b[3:])))
    count = 0
    for k in range(int(round(hours * 60))):
        t = start + timedelta(minutes=k)
        minute = t.hour * 60 + t.minute
        if any(t.weekday() in days and a <= minute < b for days, a, b in windows):
            count += 1
    return count / 60.0


def check_caps(problem: dict, solution: dict, scenario: dict, tol: float = 1e-3) -> None:
    """Re-check one scenario against every cap and coupling with this file's own arithmetic (§5 'fits')."""
    now, H = _utc(problem["now"]), problem.get("horizon_hours", 24)
    aim = {"low": 0.80, "target": 0.85, "high": 0.90, "hard": 0.95, **problem.get("aim", {})}
    rates = {(r["agent"], r["seat"]): r for r in problem["rates"]}
    groups: dict = {}
    for pool in problem["pools"]:
        groups.setdefault(pool["group"], []).append(pool)
    pool_of = {name: info["pool"] for name, info in solution["agents"].items()}
    family = {name: info["family"] for name, info in solution["agents"].items()}
    spend = {g: 0.0 for g in groups}
    peak_load = {g: 0.0 for g in groups}
    off_load = {g: 0.0 for g in groups}
    seats = {g: 0 for g in groups}
    agent_seats: dict = {}
    running = 0
    by_id = {p["id"]: p for p in scenario["programs"]}
    for prog in scenario["programs"]:
        if prog["level"] != "postponed":
            running += 1
        for kind, agents in prog.get("rows", {}).items():
            quiet = kind in prog.get("off_peak", [])
            for agent, count in agents.items():
                g = pool_of[agent]
                peak = groups[g][0].get("peak")
                pk = _peak_hours(peak["clock"], now, H) if peak else 0.0
                mult = peak["multiplier"] if peak else 1.0
                high = rates[(agent, kind)]["per_hour"]["high"]
                spend[g] += count * high * ((H - pk) + (0.0 if quiet else mult * pk))
                seats[g] += math.ceil(count - 1e-9)
                agent_seats[agent] = agent_seats.get(agent, 0) + math.ceil(count - 1e-9)
                off_load[g] += count * high
                if not quiet:
                    peak_load[g] += count * high * (mult if pk > 0 else 1.0)
    for g, pools in groups.items():
        cap = 0.0
        for p in pools:
            if "budget" in p:
                cap += p["budget"] - p.get("tail_per_hour", 0) * H
            else:
                T = (_utc(p["resets_at"]) - now).total_seconds() / 3600
                cap += max(0.0, aim["hard"] * p["limit"] - p["used"] - p.get("tail_per_hour", 0) * T) * H / T
        assert spend[g] <= cap + tol, (g, spend[g], cap)
        fives = [p["five_hour"]["limit"] - 5 * p.get("tail_per_hour", 0) for p in pools if "five_hour" in p]
        if fives:
            assert 5 * max(peak_load[g], off_load[g]) <= min(fives) + tol, g
        caps = [p["max_seats"] for p in pools if "max_seats" in p]
        if caps:
            assert seats[g] <= min(caps), g
    for pool in scenario["pools"]:
        if "projected_at_reset" in pool:
            assert pool["projected_at_reset"]["high"] <= 100 * aim["hard"] + 0.05 or pool["spend_in_horizon"]["high"] == 0
    for c in problem.get("couplings", []):
        if c["kind"] == "max_seats" and "group" in c:
            assert seats[c["group"]] <= c["max"]
        elif c["kind"] == "max_seats":
            assert agent_seats.get(c["agent"], 0) <= c["max"]
        elif c["kind"] == "max_programs_running":
            assert running <= c["max"]
        elif c["kind"] == "requires":
            if by_id[c["program"]]["level"] != "postponed":
                assert by_id[c["requires"]]["level"] != "postponed"
        else:
            rows = by_id[c["program"]].get("rows", {})
            a, b = (rows.get(k) for k in c["seats"])
            if a and b:
                if c["kind"] == "different_family":
                    assert not {family[x] for x in a} & {family[x] for x in b}
                else:
                    assert set(a) == set(b)


def best_total(solution: dict, name: str = "balanced") -> float:
    return next(s for s in solution["scenarios"] if s["name"] == name)["score"]["total"]


# ----------------------------------------------------------------------------------------------- hand-checkable

def test_one_pool_two_programs_by_hand():
    """claude:personal (19% used, reset 84.75 h away): 76 points to the hard cap, 21.52 of them in 24 h.

    Fits: Alpha serial on Opus (20.40 high), Alpha serial on Haiku (11.28), Alpha full on Haiku (17.04), Beta postponed
    in each (Beta beside any Alpha level breaks 21.52). Best possible progress: Alpha full on Opus (100 × 2 × 4/4 = 200)
    plus Beta serial (40), 240."""
    problem = load("one-pool-two-programs")
    out = al.solve(problem)
    assert out["status"] == "solved" and out["deterministic"] is True and out["search"]["complete"]
    hours =(_utc("2026-11-15T21:00:00Z") - _utc(problem["now"])).total_seconds() / 3600
    assert hours == 84.75

    def pacing(mid_points):
        x = (19 + mid_points * hours / 24) / 100
        return 1 - (0.8 - x) / 0.8 if x < 0.8 else 1.0

    balanced, fastest, thrifty = out["scenarios"]
    assert [p["level"] for p in balanced["programs"]] == ["serial", "postponed"]
    assert balanced["programs"][0]["rows"] == {"conductor": {"opus55-xhigh": 1}, "implementer": {"quick-opus55-xhigh": 1}}
    mid = (0.27 + 0.40) * 24
    assert balanced["score"]["progress"] == round(100 / 240, 4)
    assert balanced["score"]["pacing"] == round(pacing(mid), 4)
    assert balanced["score"]["preference"] == 1.0
    assert balanced["score"]["total"] == round(0.5 * 100 / 240 + 0.3 * pacing(mid) + 0.15 + 0.05, 4)
    pool = balanced["pools"][0]
    assert pool["spend_in_horizon"] == {"low": 12.0, "mid": round(mid, 3), "high": 20.4}
    assert pool["projected_at_reset"]["mid"] == round(19 + mid * hours / 24, 1)

    assert [p["level"] for p in fastest["programs"]] == ["full", "postponed"]
    assert fastest["programs"][0]["rows"]["implementer"] == {"quick-haiku55-high": 3}
    assert fastest["score"]["progress"] == round(50 * (1 + 3 * 0.6) / 240, 4)
    assert fastest["score"]["preference"] == round((1 + 3 * 0.5) / 4, 4)
    assert "same_as" not in fastest
    assert thrifty["same_as"] == "balanced"
    for scenario in out["scenarios"]:
        check_caps(problem, out, scenario)


# ----------------------------------------------------------------------------------------------- the real problem files

def test_thursday_1112_claude_is_what_binds():
    problem = load("thursday-1112")
    out = al.solve(problem)
    assert out["status"] == "solved"
    best = out["scenarios"][0]
    levels = {p["name"]: p["level"] for p in best["programs"]}
    assert levels == {"Sample Swarm": "serial", "Daemon fixes": "postponed", "Unified archiving": "postponed",
                      "Conversation view": "postponed"}
    rows = best["programs"][0]["rows"]
    assert rows["implementer"] == {"quick-opus55-xhigh": 1}        # GPT is short, Grok can't hold a seat for a day
    binding = {p["id"] for p in best["pools"] if p["binding"]}
    assert {"claude:personal", "claude:work"} <= binding
    assert "Daemon fixes to serial: refused by the room on chatgpt, claude (+0.17 progress)" in best["needs_dan"]
    assert best["accounts"]["claude_new_work"] == "claude:personal"
    assert best["accounts"]["then"][0]["to"] == "claude:work"
    for scenario in out["scenarios"]:
        check_caps(problem, out, scenario)


def test_thursday_banked_reset_uses_the_glm_off_peak_option_and_go():
    problem = load("thursday-1112-banked-reset")
    out = al.solve(problem, scenarios=4)
    assert out["status"] == "solved"
    assert [s["name"] for s in out["scenarios"]] == ["balanced", "fastest", "thrifty", "balanced-2"]
    best = out["scenarios"][0]
    daemon = next(p for p in best["programs"] if p["name"] == "Daemon fixes")
    assert daemon["level"] == "serial"
    assert daemon["rows"]["implementer"] == {"quick-glm53sub-flash-max": 1}
    assert daemon["off_peak"] == ["implementer"]                   # through the peak it breaks zai's cap
    assert out["agents"]["quick-ds41go-flash"] == {"model": "opencode-go/deepseek-v4.1-flash", "pool": "ledger",
                                                   "family": "deepseek"}
    keys = set()
    for scenario in out["scenarios"]:
        check_caps(problem, out, scenario)
        if "same_as" not in scenario:
            key = json.dumps([(p["level"], sorted((k, sorted(v)) for k, v in p.get("rows", {}).items()))
                              for p in scenario["programs"]])
            assert key not in keys                                 # distinct by run levels or row agents
            keys.add(key)


# ----------------------------------------------------------------------------------------------- properties

def _random_problem(seed: int) -> dict:
    """A small problem the brute force can enumerate: 2–3 programs, 1–2 levels, 1–3 rows of 1–3 options."""
    rng = random.Random(seed)
    roster = {"claude": ["opus55-xhigh", "quick-opus55-xhigh", "quick-haiku55-high"],
              "chatgpt": ["sol61-xhigh", "quick-sol61-xhigh"],
              "zai": ["quick-glm53sub-flash-max"],
              "openrouter": ["quick-ds41-flash", "opus55-xhigh-or"]}
    pools = [
        {"id": "claude:a", "group": "claude", "unit": "points", "limit": 100, "used": rng.randint(0, 80),
         "resets_at": "2026-11-14T20:00:00Z", "tail_per_hour": rng.choice([0, 0.2])},
        {"id": "claude:b", "group": "claude", "unit": "points", "limit": 100, "used": rng.randint(0, 80),
         "resets_at": "2026-11-16T09:00:00Z"},
        {"id": "chatgpt:a", "group": "chatgpt", "unit": "points", "limit": 100, "used": rng.randint(30, 90),
         "resets_at": "2026-11-15T03:00:00Z"},
        {"id": "zai:main", "group": "zai", "unit": "credits", "limit": 140000, "used": rng.randint(0, 100000),
         "resets_at": "2026-11-15T23:25:00Z", "five_hour": {"limit": rng.choice([9000, 28000])},
         "peak": {"clock": "weekdays 06:00-10:00 UTC", "multiplier": 2}, "max_seats": rng.choice([1, 3])},
        {"id": "openrouter:main", "group": "openrouter", "unit": "usd", "budget": rng.choice([5, 20])},
    ]
    kinds = ["conductor", "implementer", "helper"]
    agents = [a for names in roster.values() for a in names]
    scale = {"claude": 0.3, "chatgpt": 0.4, "zai": 900, "openrouter": 0.5}
    group_of = {a: g for g, names in roster.items() for a in names}
    rates = []
    for agent in agents:
        for kind in kinds:
            mid = scale[group_of[agent]] * rng.uniform(0.3, 1.6)
            rate = {"agent": agent, "seat": kind,
                    "per_hour": {"low": round(mid * 0.7, 3), "mid": round(mid, 3), "high": round(mid * 1.3, 3)}}
            if rng.random() < 0.3:
                rate["speed"] = rng.choice([0.6, 0.8, 1.2])
            rates.append(rate)
    programs = []
    for k in range(rng.randint(2, 3)):
        row_kinds = rng.sample(kinds, rng.randint(1, 3))
        seats = {}
        for kind in row_kinds:
            chosen = rng.sample(agents, rng.randint(1, 3))
            seats[kind] = {"options": [{"agent": a, "prefer": rng.choice([1.0, 0.8, 0.5])} for a in chosen]}
            if rng.random() < 0.3:
                seats[kind]["mix"] = "split_at_capacity"
        levels = [{"name": "serial", "value": 1.0, "seats": {kind: 1 for kind in row_kinds}}]
        if rng.random() < 0.6:
            levels.append({"name": "medium", "value": 1.6,
                           "seats": {kind: rng.choice([1, 2, 0.5]) for kind in row_kinds}})
        program = {"id": f"P{k}", "name": f"Program {k}", "priority": rng.choice([100, 80, 60, 40]),
                   "levels": levels, "seats": seats}
        if rng.random() < 0.7:
            program["may_postpone"] = True
        if rng.random() < 0.2:
            program["rules"] = ["no_chinese"]
        programs.append(program)
    couplings = []
    if rng.random() < 0.4:
        couplings.append({"kind": "max_programs_running", "max": rng.randint(1, 2)})
    if rng.random() < 0.3:
        couplings.append({"kind": "max_seats", "group": "claude", "max": rng.randint(1, 3)})
    if rng.random() < 0.3 and len(programs[0]["seats"]) >= 2:
        couplings.append({"kind": rng.choice(["different_family", "same_agent"]), "program": "P0",
                          "seats": list(programs[0]["seats"])[:2]})
    if rng.random() < 0.3:
        couplings.append({"kind": "requires", "program": "P1", "requires": "P0"})
    problem = {"schema": al.SCHEMA_IN, "now": "2026-11-12T08:15:00Z", "horizon_hours": rng.choice([12, 24]),
               "pools": pools, "rates": rates, "programs": programs, "couplings": couplings}
    if rng.random() < 0.3:
        problem["current"] = {"programs": [{"id": "P0", "level": "serial",
                                            "rows": {kind: {spec["options"][0]["agent"]: 1}
                                                     for kind, spec in programs[0]["seats"].items()}}]}
    return problem


def _brute(model: al.Model) -> dict:
    """Every fit of a small model, by enumeration: the best total under each named weighting."""
    scorer = al.Scorer(model)
    per_program = []
    for prog in model.programs:
        choices = [(li, combo) for li, level in enumerate(prog.levels) if level.feasible
                   for combo in itertools.product(*[range(len(r.options)) for r in level.rows])]
        per_program.append(choices)
    weightings = {"balanced": model.weights, "fastest": al.FASTEST, "thrifty": al.THRIFTY}
    best = {name: None for name in weightings}
    for snap in itertools.product(*per_program):
        loads = al._loads(model, snap)
        ok = all(loads["hi"][g.index] <= g.hard_cap
                 and (g.five_room is None or 5 * max(loads["ipk"][g.index], loads["ioff"][g.index]) <= g.five_room)
                 and (g.seat_cap is None or loads["seats"][g.index] <= g.seat_cap) for g in model.groups)
        ok = ok and all((loads["seats"][i] if kind == "group" else loads["agent"][i]) <= cap
                        for kind, i, cap in model.seat_couplings)
        runs = [not prog.levels[li].postponed for prog, (li, _c) in zip(model.programs, snap)]
        ok = ok and (model.max_running is None or sum(runs) <= model.max_running)
        for at in model.requires_at:
            for b, a in at:
                ok = ok and not (runs[b] and not runs[a])
        for prog, (li, choice) in zip(model.programs, snap):
            level = prog.levels[li]
            for j, pairs in enumerate(level.pairs):
                for other, kind in pairs:
                    x, y = level.rows[j].options[choice[j]], level.rows[other].options[choice[other]]
                    ok = ok and (not (x.families & y.families) if kind == "different_family" else x.agents == y.agents)
        if not ok:
            continue
        terms = scorer.terms(snap)
        for name, weights in weightings.items():
            total = round(al._total(weights, terms), 9)
            if best[name] is None or total > best[name]:
                best[name] = total
    return best


def _small(problem: dict, limit: int = 20000) -> dict:
    """Drop trailing programs until the brute force has at most ``limit`` combinations to enumerate."""
    while True:
        model = al.build_model(problem)
        size = 1
        for prog in model.programs:
            size *= sum(math.prod(len(r.options) for r in lv.rows) for lv in prog.levels if lv.feasible) or 1
        if size <= limit or len(problem["programs"]) == 1:
            return problem
        dropped = problem["programs"].pop()["id"]
        problem["couplings"] = [c for c in problem["couplings"] if dropped not in (c.get("program"), c.get("requires"))]


@pytest.mark.parametrize("seed", range(40))
def test_branch_and_bound_matches_brute_force(seed):
    problem = _small(_random_problem(seed))
    out = al.solve(problem)
    brute = _brute(al.build_model(problem))
    if brute["balanced"] is None:
        assert out["status"] == "no_solution"
        return
    assert out["status"] == "solved"
    for name in ("balanced", "fastest", "thrifty"):
        assert best_total(out, name) == round(brute[name], 4), name
    for scenario in out["scenarios"]:
        check_caps(problem, out, scenario)


@pytest.mark.parametrize("seed", range(40))
def test_more_budget_never_lowers_the_best_score(seed):
    problem = _random_problem(seed)
    roomier = copy.deepcopy(problem)
    for pool in roomier["pools"]:
        if "budget" in pool:
            pool["budget"] *= 3
        if "five_hour" in pool:
            pool["five_hour"]["limit"] *= 2
        if "max_seats" in pool:
            pool["max_seats"] += 2
    before, after = al.solve(problem), al.solve(roomier)
    if before["status"] == "solved":
        assert after["status"] == "solved"
        for name in ("balanced", "fastest", "thrifty"):
            assert best_total(after, name) >= best_total(before, name)


def test_more_budget_on_the_real_file():
    problem = load("thursday-1112-banked-reset")
    roomier = copy.deepcopy(problem)
    for pool in roomier["pools"]:
        if pool["id"] == "openrouter:main":
            pool["budget"] = 200
        if pool["id"] == "zai:main":
            pool["five_hour"]["limit"] = 56000
        if pool["id"] == "kimi:main":
            pool["max_seats"] = 8
    assert best_total(al.solve(roomier)) >= best_total(al.solve(problem))


def test_same_input_gives_byte_identical_output(tmp_path):
    """Two processes with different hash seeds write the same bytes."""
    outputs = []
    for seed in ("1", "2"):
        out = tmp_path / f"solution-{seed}.json"
        env = {**os.environ, "PYTHONHASHSEED": seed}
        subprocess.run([sys.executable, str(HERE / "oc_allocator.py"), "solve", "--file",
                        str(FIXTURES / "thursday-1112-banked-reset.json"), "--scenarios", "4", "--out", str(out)],
                       check=True, env=env, capture_output=True, timeout=120)
        outputs.append(out.read_bytes())
    assert outputs[0] == outputs[1]
    solution = json.loads(outputs[0])
    assert solution["deterministic"] is True
    assert solution["input_sha256"] == al.problem_sha256(load("thursday-1112-banked-reset"))


# ----------------------------------------------------------------------------------------------- the three answers

def test_no_solution_says_what_is_short_and_what_closes_it():
    out = al.solve(load("gpt-short"))
    assert out["status"] == "no_solution"
    assert [(s["pool"], s["what"], s["unit"]) for s in out["short"]] == [("chatgpt", "hard cap", "points")]
    assert out["short"][0]["by"] > 0 and out["short"][0]["in_horizon"] > 0
    changes = {r["change"]: r for r in out["relaxations"]}
    assert changes["postpone Sample Swarm (it is must_run)"]["enough"] is True
    opus = changes["allow quick-opus55-xhigh for Sample Swarm implementer seats"]
    assert 0 < opus["closes"] < out["short"][0]["by_percent"] and opus["enough"] is False
    assert out["relaxations"][0]["change"] == "postpone Sample Swarm (it is must_run)"
    assert out["relaxed_fit"]["programs"][0]["level"] == "serial"


def test_no_solution_from_the_rules_alone():
    """A must-run program whose only implementer is Chinese, under no_chinese: no combination exists at all."""
    problem = load("gpt-short")
    program = problem["programs"][0]
    program["seats"]["implementer"]["options"] = [{"agent": "quick-glm53sub-flash-max"}]
    problem["rates"].append({"agent": "quick-glm53sub-flash-max", "seat": "implementer",
                             "per_hour": {"low": 700, "mid": 950, "high": 1300}})
    out = al.solve(problem)
    assert out["status"] == "no_solution"
    assert out["short"] == [{"program": "Sample Swarm", "what": "no allowed agent", "seats": ["implementer"]}]
    assert out["warnings"] == ["Sample Swarm implementer: quick-glm53sub-flash-max refused by rules no_chinese"]


def test_too_complex_returns_the_best_so_far_and_what_to_fix():
    problem = load("thursday-1112-banked-reset")
    out = al.solve(problem, node_limit=80)
    assert out["status"] == "too_complex"
    assert out["deterministic"] is True                            # the node budget fired, not the clock
    assert out["search"] == {**out["search"], "nodes": 80, "complete": False, "stopped_by": "node_limit"}
    assert len(out["scenarios"]) == 3, "the first fits come within 80 nodes"
    assert out["best_possible"] >= best_total(out) and out["gap"] == round(out["best_possible"] - best_total(out), 4)
    assert out["advice"].startswith("4 programs × 3 levels, ")
    assert "fix the run level of the 3 lowest-priority programs (Conversation view, Unified archiving, Daemon fixes)" \
        in out["advice"]
    for scenario in out["scenarios"]:
        check_caps(problem, out, scenario)
    assert al.solve(problem, node_limit=80) == out
    early = al.solve(problem, node_limit=60)                       # no fit yet: still an answer, with the advice
    assert early["status"] == "too_complex" and early["scenarios"] == [] and early["gap"] is None
    assert early["best_possible"] > 0 and early["advice"] == out["advice"]


def test_the_clock_is_only_a_backstop():
    """When the wall clock fires instead of the node budget, the answer says it is not deterministic."""
    big = load("thursday-1112-banked-reset")
    for pool in big["pools"]:                                      # every pool fresh: a search past 1,024 nodes
        if pool.get("unit") == "points":
            pool["used"] = 10
    ticks = iter([0.0] + [1e9] * 1000)
    out = al.solve(big, time_limit=20, clock=lambda: next(ticks))
    assert out["status"] == "too_complex" and out["deterministic"] is False
    assert out["search"]["stopped_by"] == "time_limit" and out["search"]["nodes"] == 1024


# ----------------------------------------------------------------------------------------------- rules, couplings, current

def test_no_chinese_refuses_deepseek_glm_kimi_and_qwen():
    problem = load("thursday-1112-banked-reset")
    swarm = problem["programs"][0]
    swarm["seats"]["implementer"]["options"] += [{"agent": "quick-glm53sub-flash-max", "prefer": 1.0},
                                                 {"agent": "quick-kimi31-max", "prefer": 1.0}]
    swarm["seats"]["helper"]["options"].append({"agent": "quick-ds41go-flash", "prefer": 1.0})
    out = al.solve(problem)
    assert sorted(out["warnings"]) == [
        "Sample Swarm helper: quick-ds41go-flash refused by rules no_chinese",
        "Sample Swarm implementer: quick-glm53sub-flash-max refused by rules no_chinese",
        "Sample Swarm implementer: quick-kimi31-max refused by rules no_chinese"]
    for scenario in out["scenarios"]:
        rows = scenario["programs"][0]["rows"]
        families = {out["agents"][a]["family"] for agents in rows.values() for a in agents}
        assert not families & {"deepseek", "glm", "kimi", "qwen"}
    assert al.model_family("openrouter/qwen/qwen3.8-max-0902") == "qwen"
    assert al.model_family("kimi-code-plan-global/k3.1-pro") == "kimi"
    assert al.model_family("openrouter/anthropic/claude-opus-5.5") == "claude"


def test_couplings_hold():
    problem = load("thursday-1112-banked-reset")
    problem["couplings"] = [
        {"kind": "max_programs_running", "max": 1},
        {"kind": "different_family", "program": "[ap:SWSMP1]", "seats": ["conductor", "implementer"]},
        {"kind": "requires", "program": "[ap:6MU3WV]", "requires": "daemon-fixes"},
    ]
    out = al.solve(problem, scenarios=5)
    assert out["status"] == "solved"
    for scenario in out["scenarios"]:
        check_caps(problem, out, scenario)
        assert sum(p["level"] != "postponed" for p in scenario["programs"]) == 1


def test_stability_and_changes_from_current():
    problem = load("thursday-1112-banked-reset")
    first = al.solve(problem)["scenarios"][0]
    problem["current"] = {"programs": [{k: v for k, v in p.items() if k in ("id", "level", "rows")}
                                       for p in first["programs"]]}
    again = al.solve(problem)["scenarios"][0]
    assert again["score"]["stability"] == 1.0 and again["changes_from_current"] == []
    problem["current"]["programs"][0]["rows"]["conductor"] = {"sol61-xhigh": 1}
    problem["current"]["programs"][1]["level"] = "postponed"
    for scenario in al.solve(problem, scenarios=4)["scenarios"]:
        lines = scenario["changes_from_current"]
        swarm, daemon = scenario["programs"][0], scenario["programs"][1]
        expected = []
        conductor = swarm["rows"]["conductor"]
        if conductor != {"sol61-xhigh": 1}:
            expected.append(f"Sample Swarm conductor: +1 {next(iter(conductor))}, -1 sol61-xhigh")
        if daemon["level"] != "postponed":
            expected.append(f"Daemon fixes: postponed → {daemon['level']}")
        assert [line for line in lines if line.startswith(("Daemon fixes:", "Sample Swarm conductor:"))] == expected
        assert scenario["score"]["stability"] < 1.0 or not lines


def test_peak_minutes_match_a_minute_count():
    start = _utc("2026-11-12T08:15:00Z")
    windows = al._parse_clock("weekdays 01:00-04:00, 06:00-10:00 UTC", "x")
    for hours in (1, 5, 24, 72, 168):
        end = start + timedelta(hours=hours)
        assert al._peak_minutes(windows, start, end) / 60 == pytest.approx(
            _peak_hours("weekdays 01:00-04:00, 06:00-10:00 UTC", start, hours))
    night = al._parse_clock("daily 22:00-02:00 UTC", "x")
    assert al._peak_minutes(night, start, start + timedelta(hours=24)) == 240


# ----------------------------------------------------------------------------------------------- validation

@pytest.mark.parametrize("mutate, field", [
    (lambda p: p["programs"][0]["seats"]["implementer"]["options"].append({"agent": "no-such-agent"}),
     "programs[0].seats.implementer.options[2].agent: unknown agent 'no-such-agent'"),
    (lambda p: p["rates"].pop(1), "programs[0].seats.implementer.options[0].agent: no rate for quick-opus55-xhigh as implementer"),
    (lambda p: p["pools"][0].update(limit="100"), "pools[0].limit: must be a number"),
    (lambda p: p["pools"][0].pop("resets_at"), "pools[0].resets_at: missing"),
    (lambda p: p["pools"][0].update(tail_per_hr=0.4), "pools[0].tail_per_hr: unknown field"),
    (lambda p: p["pools"][0].update(group="go"), "pools[0].group: 'go' is not a provider this script knows"),
    (lambda p: p["pools"][0].update(resets_at="2026-11-01T00:00:00Z"), "pools[0].resets_at: 2026-11-01T00:00:00Z is not after now"),
    (lambda p: p["pools"][0].update(peak={"clock": "weekdays 6-10", "multiplier": 2}), "pools[0].peak.clock: cannot read"),
    (lambda p: p["rates"][0]["per_hour"].update(low=1.0), "rates[0].per_hour: needs low ≤ mid ≤ high"),
    (lambda p: p["programs"][1].update(must_run=True), "programs[1].may_postpone: a must_run program cannot be postponed"),
    (lambda p: p["programs"][0]["levels"][0]["seats"].update(helper=1), "programs[0].levels[0].seats.helper: no seats.helper options"),
    (lambda p: p.update(schema="seat-allocation-problem/2"), "schema: must be 'seat-allocation-problem/1'"),
    (lambda p: p.update(couplings=[{"kind": "max_seats", "group": "kimi", "max": 1}]), "couplings[0].group: no pool has group"),
    (lambda p: p["programs"][0].update(rules=["no_gpt"]), "programs[0].rules[0]: unknown rule 'no_gpt'"),
])
def test_malformed_problems_name_the_field(mutate, field):
    problem = load("one-pool-two-programs")
    mutate(problem)
    with pytest.raises(al.ProblemError) as caught:
        al.solve(problem)
    assert str(caught.value).startswith(field), str(caught.value)


def test_an_agent_with_no_pool_is_refused():
    problem = load("one-pool-two-programs")
    problem["rates"].append({"agent": "quick-sol61-xhigh", "seat": "implementer",
                             "per_hour": {"low": 0.3, "mid": 0.4, "high": 0.9}})
    problem["programs"][0]["seats"]["implementer"]["options"].append({"agent": "quick-sol61-xhigh"})
    with pytest.raises(al.ProblemError, match=r"options\[2\]\.agent: agent 'quick-sol61-xhigh' \(openai/gpt-6\.1-sol\) "
                                              r"draws on no pool"):
        al.solve(problem)


def test_ledger_pools_take_their_families_from_the_pool():
    problem = load("thursday-1112")
    go = next(p for p in problem["pools"] if p["id"] == "ledger:go")
    go.pop("model_families")
    with pytest.raises(al.ProblemError, match=r"pools\[8\]\.group: 'ledger' is not a provider this script knows"):
        al.solve(problem)


# ----------------------------------------------------------------------------------------------- command line

def test_command_line_exit_codes_and_out(tmp_path, capsys):
    out = tmp_path / "solution.json"
    assert al.main(["solve", "--file", str(FIXTURES / "one-pool-two-programs.json"), "--out", str(out)]) == 0
    assert capsys.readouterr().out.startswith("solved: balanced, fastest, thrifty → ")
    assert json.loads(out.read_text(encoding="utf-8")) == al.solve(load("one-pool-two-programs"))
    assert al.main(["solve", "--file", str(FIXTURES / "gpt-short.json")]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "no_solution"
    assert al.main(["solve", "--file", str(FIXTURES / "thursday-1112-banked-reset.json"), "--node-limit", "80"]) == 4
    capsys.readouterr()
    bad = tmp_path / "bad.json"
    problem = load("one-pool-two-programs")
    problem["pools"][0]["limit"] = -1
    bad.write_text(json.dumps(problem), encoding="utf-8")
    assert al.main(["solve", "--file", str(bad)]) == 2
    assert "pools[0].limit: must be greater than 0" in capsys.readouterr().err


def test_the_launcher_runs_it():
    run = subprocess.run(["bash", str(HERE / "oc.sh"), "allocator", "solve", "--file",
                          str(FIXTURES / "one-pool-two-programs.json")], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["status"] == "solved"
