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


def test_stage_two_parent_help_describes_every_verb_without_optional_imports(monkeypatch, capsys):
    import importlib
    def forbidden(name):
        pytest.fail(f"parent help imported an optional handler: {name}")
    monkeypatch.setattr(importlib, "import_module", forbidden)
    with pytest.raises(SystemExit) as result:
        al.main(["--help"])
    assert result.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    for description in (
        "read saved statements and show compiled programs", "price a program plan or compare alternatives",
        "take one look in the current allocator mode", "set up the optional plan solver",
        "reproduce allocator benchmarks from recorded history", "act on these queue roots or words, or all",
        "keep looking; only login recommendations may go to the Manager", "return to the mode before freeze",
        "restore the previous allocation and pin it six hours", "install, remove or inspect the fifteen-minute user timer",
        "the latest decision, every pool and what changes next",
        "the setting, rule, reading and break-even of a recorded choice",
        "re-solve the recorded problem; change nothing anywhere", "keep one program ladder or role on its cast",
        "remove a seat from a ladder, group or role on the ladders page",
        "fix one program's lines, or lift the hold with off", "change just one program's class or care",
    ):
        assert description in text
    assert "loaded only when called" not in text


@pytest.mark.parametrize("verb,description", [
    ("programs", "read saved statements and show compiled programs"),
    ("price", "price a program plan or compare alternatives"),
    ("run", "take one look in the current allocator mode"),
    ("setup", "set up the optional plan solver"),
    ("replay", "reproduce allocator benchmarks from recorded history"),
    ("act", "act on these queue roots or words, or all"),
    ("freeze", "keep looking; only login recommendations may go to the Manager"),
    ("go", "return to the mode before freeze"),
    ("undo", "restore the previous allocation and pin it six hours"),
    ("timer", "install, remove or inspect the fifteen-minute user timer")])
def test_lazy_handler_help_gets_its_description_only_when_called(monkeypatch, capsys, verb, description):
    import importlib
    import types
    calls = []
    def help_only(arguments):
        assert "--help" in arguments
        print("usage: fixture handler --help")
        return 0
    def optional(name):
        calls.append(name)
        return types.SimpleNamespace(main=help_only, main_run=help_only, setup=help_only)
    monkeypatch.setattr(importlib, "import_module", optional)
    assert al.main([verb, "--help"]) == 0
    assert len(calls) == 1
    assert description in capsys.readouterr().out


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
    aim = {"low": 0.80, "target": 0.95, "high": 0.95, "hard": 1.0, **problem.get("aim", {})}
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


# ----------------------------------------------------------------------------------------------- pools and check (T8)

FAMILIES = {"claude": ("anthropic/",), "chatgpt": ("openai/",), "kimi": ("kimi-code-plan-global/",),
            "zai": ("zai-coding-plan/",), "grok": ("xai/",), "openrouter": ("openrouter/",)}
LEDGER = {"ledger:go": {"limits": {"deepseek-v4.1-flash": 200, "glm-5.3": 120},
                        "windows": [{"id": "5h", "share": 0.2}, {"id": "weekly", "share": 0.5},
                                    {"id": "monthly", "share": 1}]}}
NOW = _utc("2026-11-12T12:00:00Z").timestamp()     # a Thursday, outside both peak clocks
H = 3600.0


def _window(wid, kind, unit, used, limit, resets, pace=None, scope="account"):
    return {"id": wid, "kind": kind, "unit": unit, "used": used, "limit": limit, "resets_at": resets,
            "scope": scope, "pace": pace}


def _pace(h1, line, estimated=False, **extra):
    return {"burn_per_hour": {"h1": {"rate": h1, "measured_over_hours": 1.0}}, "line_per_hour": line,
            "estimated": estimated, **extra}


def _account(aid, provider, windows=(), *, balances=(), families=(), quota="windows", ok=True, peak=None,
             banked=(), provider_data=None, error=None):
    return {"id": aid, "provider": provider, "account": {"label": aid.split(":", 1)[1]}, "ok": ok,
            "status": "ok" if ok else "stale", "error": error, "windows": list(windows), "balances": list(balances),
            "capabilities": {"quota_kind": quota, "model_families": list(families)}, "peak": peak,
            "banked_resets": list(banked), "provider_data": provider_data or {}}


def meters(**changes) -> dict:
    """One synthetic oc.sh usage --json at NOW: two Claude logins, z.ai, Kimi, Go (ledger), Grok (stale), OpenRouter."""
    accounts = [
        _account("claude:personal", "claude", [
            _window("weekly", "weekly", "percent", 20, 100, NOW + 80 * H, _pace(0.5, 0.8)),
            _window("weekly:fable", "weekly", "percent", 5, 100, NOW + 80 * H, scope="model")],
            families=["anthropic/"], banked=changes.pop("banked", ())),
        _account("claude:work", "claude", [_window("weekly", "weekly", "percent", 0, 100, NOW + 100 * H, _pace(0, 0.95))],
                 families=["anthropic/"]),
        _account("zai:main", "zai", [
            _window("5h", "rolling_5h", "credits", 2000, 28000, NOW + 3 * H),
            _window("weekly", "weekly", "credits", 40000, 140000, NOW + 80 * H, _pace(10, 900))],
            families=["zai-coding-plan/"], peak=changes.pop("zai_peak", {"now": False, "next_start": NOW + 18 * H,
                                                                          "next_end": NOW + 22 * H, "multiplier": 2})),
        _account("kimi:main", "kimi", [
            _window("5h", "rolling_5h", "percent", 5, 100, NOW + 2 * H),
            _window("monthly", "monthly", "percent", 12, 100, NOW + 640 * H, _pace(0.05, 0.11))],
            families=["kimi-code-plan-global/"]),
        _account("ledger:go", "ledger", [
            _window("5h", "rolling_5h", "percent", 2.5, 100, None),
            _window("weekly", "weekly", "percent", 1.0, 100, None),
            _window("monthly", "monthly", "percent", 1.0, 100, NOW + 660 * H)],
            families=["opencode-go/"], provider_data={"opencode_providers": ["opencode-go"],
                                                      "spend_usd": {"monthly": {"deepseek-v4.1-flash": 2.0}}}),
        _account("grok:main", "grok", [_window("weekly", "weekly", "percent", 13, 100, NOW + 75 * H,
                                               _pace(0, 0.9, True, estimated_percent_used=15.5))],
                 families=["xai/"], ok=False, error="token expired"),
        _account("openrouter:main", "openrouter", balances=[{"id": "credits", "currency": "USD", "remaining": 404.86}],
                 families=["openrouter/"], quota="balance"),
    ]
    for account in accounts:
        account.update(changes.pop(account["id"], {}))
    return {"subscriptions": {"generated_at": NOW, "accounts": accounts}}


def _rate_row(agent, seat, band, low, mid, high, hours, sessions=4, unit="points", speed=1.0):
    return {"agent": agent, "seat": seat, "band": band, "unit": unit, "seat_hours": hours, "sessions": sessions,
            "speed": speed, "cost_per_seat_hour": {"low": low, "mid": mid, "high": high, "n": sessions}}


def rate_report() -> dict:
    """One synthetic usage_db rates --json --detail: banded rows with seat hours and the post-preload Conductor cut."""
    rows = [
        _rate_row("opus55-xhigh", "Conductor", "under 150K", 0.05, 0.08, 0.10, 100),
        _rate_row("opus55-xhigh", "Conductor", "over 300K", 0.30, 0.50, 0.80, 300),
        _rate_row("quick-opus55-xhigh", "implementer", "150–300K", 0.8, 1.0, 1.2, 1.0),
        _rate_row("quick-opus55-xhigh", "implementer", "over 300K", 0.4, 0.6, 0.8, 3.0),
        _rate_row("quick-opus55-xhigh", "quick worker", "150–300K", 0.8, 1.0, 1.2, 20),
        _rate_row("quick-opus55-max", "adjudicator", "over 300K", 1.0, 1.1, 1.2, 4),
        _rate_row("quick-opus55-max", "prompt author", "over 300K", 1.2, 1.5, 1.8, 4),
        _rate_row("quick-opus55-medium", "helper", "under 150K", 4.0, 5.0, 6.0, 0.01),       # seconds long: thin
        _rate_row("quick-haiku55-high", "helper", "under 150K", 2.0, 3.0, 4.0, 9, unit="api_proxy_usd"),
        _rate_row("manager", "Manager", "over 300K", 0.1, 0.16, 0.25, 300),
        _rate_row("manager-quick-xhigh", "quick worker", "under 150K", 0.7, 0.8, 0.9, 1),  # no agent file
        _rate_row("quick-ds41go-flash", "helper", "under 150K", 0.3, 0.4, 0.5, 2, unit="USD", speed=2.5),
        _rate_row("quick-glm53sub-flash-max", "implementer", "under 150K", 900, 1000, 1100, 2, unit="credits"),
        _rate_row("quick-kimi31-max", "implementer", "over 300K", 0.35, 0.39, 0.49, 20),
    ]
    post = [_rate_row("opus55-xhigh", "Conductor", "under 150K", 0.04, 0.06, 0.09, 36, sessions=38),
            _rate_row("opus55-xhigh", "Conductor", "over 300K", 0.14, 0.21, 0.23, 39, sessions=9)]
    return {"schema": "usage-db-rates/1", "since": "2026-10-29T12:00:00+00:00", "until": "2026-11-12T12:00:00+00:00",
            "rows": rows, "rates": [], "conductor_since_preload": {"rows": post}}


def _session(sid, agent, pool, *, role=None, manager=False, program=None, context=None, started=None, model=None):
    s = {"sid": sid, "agent": agent, "pool": pool, "manager": manager, "seat_role": role,
         "owner_kind": "program" if program else ("manager" if manager else "manager-label"),
         "model": model or {"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "xhigh"}}
    if program:
        s["program"] = program
    if context is not None:
        s["context_tokens"] = context
    if started is not None:
        s["started_at"] = int(started * 1000)
    return s


def running(*extra) -> dict:
    return {"status": "ok", "sessions": [
        _session("cc-manager", "manager", "claude:personal", role="Manager", manager=True, context=400_000),
        _session("cc-quick", "quick-opus55-xhigh", "claude:personal", role="quick worker", context=200_000),
        _session("cc-conductor", "conductor", "claude:personal", role="Conductor", program="[ap:PROG01]",
                 context=120_000, started=NOW - 5 * H),
        *extra]}


def inputs(**changes) -> dict:
    return {"usage": changes.pop("usage", None) or meters(), "rates": changes.pop("rates", None) or rate_report(),
            "running": changes.pop("running", None) or running(), "notes": []}


def make(**kw):
    return al.make_pools(kw.pop("data", None) or inputs(), families=FAMILIES, ledger=LEDGER, **kw)


def test_pools_reads_each_meter_into_the_solver_form():
    problem, ctx = make()
    pools = {p["id"]: p for p in problem["pools"]}
    assert problem["now"] == "2026-11-12T12:00:00Z" and problem["horizon_hours"] == 24
    assert pools["claude:personal"]["used"] == 20 and pools["claude:personal"]["unit"] == "points"
    assert "five_hour" not in pools["kimi:main"]                          # its five-hour window is in its own percent
    assert pools["kimi:main"]["max_seats"] == 4                           # the standing Kimi cap
    assert pools["zai:main"]["five_hour"] == {"limit": 28000, "used": 2000}
    assert pools["zai:main"]["peak"] == {"clock": "weekdays 06:00-10:00 UTC", "multiplier": 2}
    go = pools["ledger:go"]
    assert (go["group"], go["unit"], go["limit"], go["used"]) == ("go", "usd", 200.0, 2.0)
    assert go["five_hour"] == {"limit": 40.0, "used": 1.0} and go["model_families"] == ["opencode-go/"]
    assert go["peak"]["clock"] == "weekdays 01:00-04:00, 06:00-10:00 UTC"
    assert pools["grok:main"]["used"] == 15.5 and "carried forward" in pools["grok:main"]["note"]
    assert pools["openrouter:main"] == {"id": "openrouter:main", "group": "openrouter", "unit": "usd", "budget": 404.86}
    # the half validates as the solver reads it
    al._pool_side(problem, FAMILIES)
    al._validate_rates(problem, al.Agents())


def test_rates_blend_bands_by_seat_hours_and_price_conductors_since_the_rewrite():
    problem, ctx = make()
    rates = {(r["agent"], r.get("seat")): r for r in problem["rates"]}
    impl = rates[("quick-opus55-xhigh", "implementer")]["per_hour"]
    assert impl == {"low": 0.5, "mid": 0.7, "high": 0.9}                 # (1 × 1.0 + 3 × 0.6) ÷ 4 = 0.7
    conductor = rates[("opus55-xhigh", "conductor")]
    assert conductor["per_hour"]["mid"] == round((36 * 0.06 + 39 * 0.21) / 75, 4)
    assert "since the preload rewrite" in conductor["note"]
    deciding = rates[("quick-opus55-max", "deciding")]["per_hour"]       # adjudicator and prompt author both map here
    assert deciding["mid"] == 1.3
    assert ("quick-opus55-xhigh", None) in rates                           # every agent has a seatless row
    assert rates[("quick-ds41go-flash", "helper")]["speed"] == 2.5
    assert not any(a in ("quick-opus55-medium", "quick-haiku55-high", "manager", "manager-quick-xhigh")
                   for a, _s in rates)                                    # thin, unpriced, Manager-only, no agent file
    assert any("quick-opus55-medium" in n for n in ctx["rate_notes"])
    assert any("manager-quick-xhigh" in n for n in ctx["rate_notes"])
    no_speed, _ = make(speed=False)
    assert all("speed" not in r for r in no_speed["rates"])


def test_tail_runs_managers_to_the_reset_and_quick_jobs_for_their_remaining_hours():
    problem, ctx = make()
    personal = next(p for p in problem["pools"] if p["id"] == "claude:personal")
    hours = 80.0
    # Manager over 300K at 0.16/h until the reset; the quick worker (150–300K at 1.0/h) for 2 more hours; the
    # program's Conductor is a planned seat of whatever problem it joins, so it is left out.
    assert personal["tail_per_hour"] == round(0.16 + 1.0 * 2 / hours, 4)
    assert ctx["tails"]["claude:personal"]["now"] == pytest.approx(1.16)
    longer, _ = make(remaining_hours=4)
    assert next(p for p in longer["pools"] if p["id"] == "claude:personal")["tail_per_hour"] == round(0.16 + 4 / hours, 4)
    # a program the merged problem does not name keeps running: its Conductor counts until the reset
    merged, _ = make(merge={"programs": [{"id": "[ap:OTHER1]"}]})
    conductor = 0.06                                     # at 120K of context: the post-rewrite under-150K row
    assert next(p for p in merged["pools"] if p["id"] == "claude:personal")["tail_per_hour"] == round(
        0.16 + conductor + 2 / hours, 4)


def _standing() -> dict:
    """The agent's half: two programs, a coupling, the OpenRouter line, and hand rates for what is not measured."""
    return {
        "horizon_hours": 24, "weights": {"progress": 0.5, "pacing": 0.3, "preference": 0.15, "stability": 0.05},
        "pools": [{"id": "openrouter:main", "budget": 20}, {"id": "kimi:main", "max_seats": 1}],
        "rates": [{"agent": "quick-sol61-xhigh", "seat": "implementer", "per_hour": {"low": 0.3, "mid": 0.4, "high": 0.9}},
                  {"agent": "quick-haiku55-high", "per_hour": {"low": 0.03, "mid": 0.05, "high": 0.08}},
                  {"agent": "quick-opus55-xhigh", "seat": "implementer", "per_hour": {"low": 9, "mid": 9, "high": 9}}],
        "programs": [
            {"id": "[ap:PROG01]", "name": "Alpha", "priority": 100, "must_run": True,
             "levels": [{"name": "serial", "value": 1.0, "seats": {"conductor": 1, "implementer": 1, "helper": 1}}],
             "seats": {"conductor": {"options": [{"agent": "opus55-xhigh"}]},
                       "implementer": {"options": [{"agent": "quick-glm53sub-flash-max"},
                                                   {"agent": "quick-opus55-xhigh", "prefer": 0.5}]},
                       "helper": {"options": [{"agent": "quick-haiku55-high"}]}}},
            {"id": "[ap:PROG02]", "name": "Beta", "priority": 50, "may_postpone": True,
             "levels": [{"name": "serial", "value": 1.0, "seats": {"conductor": 1, "doing_a": 1}}],
             "seats": {"conductor": {"options": [{"agent": "opus55-xhigh"}]},
                       "doing_a": {"options": [{"agent": "quick-kimi31-max"}]}}}],
        "couplings": [{"kind": "max_programs_running", "max": 2}]}


def test_merge_keeps_the_agents_half_its_pool_policy_and_hand_rates_where_nothing_was_measured():
    problem, ctx = make(merge=_standing())
    assert [p["id"] for p in problem["programs"]] == ["[ap:PROG01]", "[ap:PROG02]"]
    assert problem["couplings"] and problem["weights"]["progress"] == 0.5
    pools = {p["id"]: p for p in problem["pools"]}
    assert pools["openrouter:main"]["budget"] == 20 and pools["kimi:main"]["max_seats"] == 1
    rates = {(r["agent"], r.get("seat")): r for r in problem["rates"]}
    assert rates[("quick-sol61-xhigh", "implementer")]["per_hour"]["mid"] == 0.4      # nothing measured: kept
    assert rates[("quick-opus55-xhigh", "implementer")]["per_hour"]["mid"] == 0.7     # measured wins over the hand row
    assert ctx["kept"] == 2
    solution = al.solve(problem, families=FAMILIES)
    assert solution["status"] == "solved"
    # Beta's "doing_a" has no row of its own: Kimi's seatless rate prices it
    beta = next(p for p in solution["scenarios"][0]["programs"] if p["id"] == "[ap:PROG02]")
    assert beta["level"] in ("serial", "postponed")


def test_a_seatless_rate_serves_any_seat_kind_and_its_absence_is_named():
    problem = load("one-pool-two-programs")
    seats = problem["programs"][0]["seats"]
    kind = next(iter(seats))
    rate = next(r for r in problem["rates"] if r["seat"] == kind)
    problem["rates"].append({"agent": rate["agent"], "per_hour": dict(rate["per_hour"])})
    problem["rates"].remove(rate)
    al.build_model(problem)
    problem["rates"] = [r for r in problem["rates"] if r["agent"] != rate["agent"] or "seat" in r]
    with pytest.raises(al.ProblemError, match="a row with this seat, or one with no seat"):
        al.build_model(problem)
    problem["rates"] += [{"agent": rate["agent"], "per_hour": rate["per_hour"]}] * 2
    with pytest.raises(al.ProblemError, match="a second seatless rate"):
        al.build_model(problem)


def _allocation(data=None, **current_changes) -> dict:
    """The standing file with its balanced scenario in force, applying from an hour before NOW."""
    problem, _ = make(merge=_standing(), data=data)
    solution = al.solve(problem, families=FAMILIES)
    current = dict(solution["scenarios"][0])
    current["applies_from"] = al._iso(NOW - H)
    current.update(current_changes)
    problem["current"] = current
    return problem


def run_check(allocation, data=None, **kw):
    return al.check_allocation(allocation, data or inputs(), families=FAMILIES, ledger=LEDGER, **kw)


def test_check_is_quiet_when_nothing_moved():
    allocation = _allocation()
    report = run_check(allocation)
    assert report["status"] == "quiet" and report["exit"] == 0 and report["reasons"] == []
    alpha = next(p for p in report["programs"] if p["id"] == "[ap:PROG01]")
    assert alpha["status"] == "allocated; nothing launched since" and alpha["from_before"] == 1
    states = {p["id"]: p["state"] for p in report["pools"]}
    assert states == {p["id"]: p["state"] for p in allocation["current"]["pools"]}
    text = al.render_check(report)
    assert text.endswith("quiet: nothing to do\n") and "claude:personal" in text


def test_check_looks_on_a_dry_pool_an_off_allocation_launch_and_clock_events():
    allocation = _allocation()
    late = _session("ses_late", "quick-opus55-max", "claude:work", role="implementer", program="[ap:PROG01]",
                    started=NOW - 600)
    stray = _session("ses_stray", "quick-ds41go-flash", "go", role="helper", program="[ap:PROG09]", started=NOW - 60,
                     model={"providerID": "opencode-go", "id": "deepseek-v4.1-flash", "variant": "max"})
    usage = meters(**{"claude:work": {"windows": [_window("weekly", "weekly", "percent", 100, 100, NOW + 100 * H,
                                                          _pace(0, -0.05))]},
                      "zai_peak": {"now": False, "next_start": NOW + 1800, "next_end": NOW + 5 * H, "multiplier": 2},
                      "banked": [{"expires_at": NOW + 1200, "title": "One full reset", "usable_now": True}]})
    report = run_check(allocation, inputs(usage=usage, running=running(late, stray)))
    keys = {r["key"] for r in report["reasons"]}
    assert report["exit"] == 10 and report["status"] == "look"
    assert "pool:claude:work:dry" in keys
    assert "program:[ap:PROG01]:off-allocation:ses_late" in keys
    assert "program:[ap:PROG09]:off-allocation:ses_stray" in keys
    assert "event:banked_expiry:claude:personal:" + al._iso(NOW + 1200) in keys
    zai_seats = any("quick-glm53sub-flash-max" in json.dumps(p.get("rows")) for p in allocation["current"]["programs"])
    assert (("event:peak_start:zai:main:" + al._iso(NOW + 1800)) in keys) == zai_seats
    text = al.render_check(report)
    assert "look: " in text and "ses_late" in text


def test_check_looks_when_the_last_hour_burned_past_its_line_and_its_plan():
    allocation = _allocation()
    usage = meters(**{"kimi:main": {"windows": [_window("monthly", "monthly", "percent", 12, 100, NOW + 640 * H,
                                                        _pace(3.0, 0.11))]}})
    report = run_check(allocation, inputs(usage=usage))
    kimi = next(p for p in report["pools"] if p["id"] == "kimi:main")
    assert kimi["state"] == "hot" and "burned 3.0/h" in kimi["why"]
    assert "pool:kimi:main:hot" in {r["key"] for r in report["reasons"]}


def test_check_and_pools_from_the_command_line(tmp_path, capsys, monkeypatch):
    # A saved ledger meter includes percentages, not the registry allowance.
    monkeypatch.setattr(al, "_ledger_settings", lambda: LEDGER)
    files = {}
    for name, doc in (("usage", meters()), ("rates", rate_report()), ("running", running())):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps(doc), encoding="utf-8")
    reads = [f"--{n}={p}" for n, p in files.items()]
    standing = tmp_path / "standing.json"
    standing.write_text(json.dumps(_standing()), encoding="utf-8")
    out = tmp_path / "problem.json"
    assert al.main(["pools", "--merge", str(standing), "--out", str(out), *reads]) == 0
    assert capsys.readouterr().out.startswith("7 pools, ")
    problem = json.loads(out.read_text(encoding="utf-8"))
    assert problem["programs"] and problem["schema"] == al.SCHEMA_IN
    go = next(pool for pool in problem["pools"] if pool["id"] == "ledger:go")
    assert (go["group"], go["unit"], go["limit"], go["used"]) == ("go", "usd", 200.0, 2.0)
    allocation = tmp_path / "allocation.json"
    allocation.write_text(json.dumps(_allocation()), encoding="utf-8")
    assert al.main(["check", "--allocation", str(allocation), "--json", *reads]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "quiet"
    assert al.main(["check", "--allocation", str(standing), *reads]) == 2      # no current
    assert "has no current" in capsys.readouterr().err
    assert al.main(["check", "--allocation", str(tmp_path / "missing.json"), *reads]) == 2
    capsys.readouterr()
    assert al.main(["pools", "--usage", str(tmp_path / "missing.json"), f"--rates={files['rates']}"]) == 2
    assert "no such file" in capsys.readouterr().err


def test_peak_text_comes_from_the_one_clock_table():
    moment = datetime.fromtimestamp(NOW, al.timezone.utc)
    assert al._peak_text("zai", moment) == "weekdays 06:00-10:00 UTC"
    assert al._peak_text("opencode-go", moment) == "weekdays 01:00-04:00, 06:00-10:00 UTC"


def test_a_conductor_fork_is_counted_as_conductor_demand():
    # The ledger files a Conductor's fork of itself as "Conductor fork" (usage_db_sources.role): the same seat kind.
    assert al.oc_stamp.allocator_seat_kind("Conductor fork") == al.oc_stamp.allocator_seat_kind("Conductor") == "conductor"
    assert al.oc_stamp.allocator_seat_kind("wall-clock optimizer") == al.oc_stamp.allocator_seat_kind("test analyst") == "test_analyst"
