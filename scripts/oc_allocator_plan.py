"""The /2 allocator's two-stage HiGHS plan, separate from the legacy /1 solver.

The recorded problem is the only source of language, permissions, role mapping,
prices and periods. A continuous plan across resets allocates period-zero room;
a whole-line, single-support-seat look fits inside that room. Both stages must
close every ordered objective before an allocation is returned. A timeout is a
status, not an incumbent disguised as a plan.

The serialized answer is deterministic. Measured wall times live in the
``PlanAnswer.timings`` attribute, outside its JSON, and the CLI prints them on
stderr. Separate stage proofs do not claim a proof of the joined optimum.

The sparse matrix, warm HiGHS adapter and correlated-p90 supporting cuts are
ported from alloc/s1-spike at df4c0b7b. Its provisional /0 schema, language,
maker table, example ladders and CP-SAT alternative are deliberately not carried.
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path


INF = float("inf")
FEASIBILITY_TOL = 1e-8
VALUE_TOL = 1e-9
ZERO_HOURS = 1e-7
DEFAULT_METHOD = "two-stage"


class PlanAnswer(dict):
    """Canonical answer with explicitly noncanonical timing diagnostics."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = {}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _add(target, source, factor=1.0):
    for key, value in source.items():
        target[key] = target.get(key, 0.0) + factor * value


def _dot(terms, values):
    return math.fsum(coef * values[col] for col, coef in terms.items())


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _clean(value):
    result = round(float(value), 10)
    return 0.0 if abs(result) < 5e-11 else result


def _family(seat):
    from oc_allocator import model_family
    return model_family(seat.partition("@")[0])


def _dated(window):
    return (window.get("resets_at") is not None and
            window.get("kind") not in ("rolling_5h", "wallet"))


def _bucket(window):
    return _dated(window) and window.get("scope", "account") == "account"


def _segment(window, at, now):
    """The allowance containing at; no stale reset is invented or refunded."""
    reset = window.get("resets_at")
    if not _number(reset) or reset <= now:
        return now, None, True
    if at < reset - 1e-6:
        return now, reset, True
    width = window.get("seconds")
    if not _number(width) or width <= 0:
        return reset, None, False
    start = reset + math.floor((at - reset + 1e-6) / width) * width
    return start, start + width, False


def _room(problem, window, start, end, period):
    """Read the adapter's cumulative pace, localized at each allowance reset."""
    now = problem["now"]
    begin, reset, initial = _segment(window, start, now)
    if not _dated(window) or reset is None or not _number(window.get("limit")) or not _number(window.get("used")):
        return None, 0.0, begin, initial
    cfg = problem["language"]["defaults"]
    used = window["used"] if initial else 0.0
    reserve = float(window.get("reserve_per_day") or 0) * (reset - begin) / 86400
    available = max(0.0, cfg["aim"] * window["limit"] - used - reserve)
    pace = available / ((reset - begin) / 3600)
    # G1's paced_room is cumulative across resets. Use it when present, without
    # allowing a previous allowance's spend or credit into the fresh one.
    supplied = window.get("paced_room", [])
    if initial and period < len(supplied) and _number(supplied[period]):
        amount = supplied[period]
    else:
        amount = pace * (end - begin) / 3600
    return amount, pace, begin, initial


def _blocks(program):
    """Use G2's narrowed ladders and role overrides, never a second registry."""
    overrides = program.get("role_overrides") or {}
    result = {}
    for name, original in program["ladders"].items():
        roles = [role for role in original.get("roles", []) if role not in overrides]
        if roles:
            result[name] = {**original, "ladder": name, "roles": roles,
                            "fraction": len(roles) / max(1, len(original.get("roles", []))),
                            "override": False}
    for role, original in overrides.items():
        name = original["ladder"]
        result[f"role:{role}"] = {
            **original, "ladder": name, "roles": [role], "override": True,
            "fraction": 1 / max(1, len(program["ladders"].get(name, {}).get("roles", [])))}
    return result


def _routes(problem, program, block):
    """Expand route accounts while keeping prices native to each real window."""
    from oc_allocator import RULES
    result = []
    for order, seat in enumerate(block.get("seats", [])):
        family = _family(seat["seat"])
        if program.get("company_facing") and family in RULES["no_chinese"]:
            continue
        cells = program.get("prices", {}).get(f"{seat['seat']}|{block['ladder']}", {})
        routes = []
        for route in seat.get("routes") or [{"agent": seat.get("agent"), "pool": None}]:
            windows = [w for w in problem["windows"] if
                       (route.get("pool") in (w["pool"], w["account"]) if route.get("pool") else w["id"] in cells)]
            accounts = sorted({w["account"] for w in windows}) or [route.get("pool")]
            for account in accounts:
                pool = next((w["pool"] for w in windows if w["account"] == account), route.get("pool"))
                prices = {}
                unknown = []
                for w in windows:
                    if w["account"] != account or (w.get("model") and w["model"] != seat["seat"].partition("@")[0]):
                        continue
                    cell = cells.get(w["id"])
                    if cell is None or not _number(cell.get("mean")):
                        unknown.append(w["id"])
                    else:
                        mean = cell["mean"]
                        p90 = cell.get("p90")
                        prices[w["id"]] = (mean, p90 if _number(p90) else mean)
                routes.append({"account": account, "pool": pool, "agent": route.get("agent") or seat.get("agent"),
                               "prices": prices, "unknown": unknown})
        if routes:
            result.append({**seat, "family": family, "order": order, "routes": routes})
    return result


def _options(program):
    admitted = {a["level"]: a for a in program.get("audit_levels", [])}
    fixed = program.get("audit_level_fixed")
    if program.get("audit_strict") or program.get("care") == "strict":
        fixed = fixed or program.get("current", {}).get("audit_level")
    result = []
    for option in program.get("options", []):
        name = option["audit_level"]
        if name in admitted and (not fixed or name == fixed):
            result.append({**option, "q": admitted[name]["q"]})
    return sorted(result, key=lambda o: (-o["q"], o["audit_level"]))


def _expiry(problem, route, start):
    deadlines = []
    for window in problem["windows"]:
        if (window["account"] != route["account"] or not _dated(window) or
                window.get("kind") == "cash_day" or window["id"] not in route["prices"]):
            continue
        _, reset, _ = _segment(window, start, problem["now"])
        if reset is not None and _number(window.get("limit")) and (
                start > problem["now"] or not _number(window.get("used")) or window["used"] < window["limit"]):
            deadlines.append((reset - problem["now"]) / 3600)
    return min(deadlines, default=INF)


def _available_at(problem, program, route, start, end, period):
    """Solo room test for the unknown-work patience admission, not a backlog."""
    rule = program.get("rule", {})
    if start <= problem["now"] and route["account"] in rule.get("hard", []):
        return False
    if start <= problem["now"] and route["account"] in rule.get("watch", []):
        return False
    for window in problem["windows"]:
        if window["id"] not in route["prices"]:
            continue
        mean, _ = route["prices"][window["id"]]
        if mean <= 0:
            continue
        room, _, _, _ = _room(problem, window, start, end, period)
        if room is not None and room <= VALUE_TOL:
            return False
        if start <= problem["now"] and _number(window.get("used")) and _number(window.get("limit")):
            if window["used"] >= window["limit"]:
                return False
    return True


def _unknown_admitted(problem, program, choices, start, end, period):
    """Null work keeps §6.9.4's wait-for-a-better-tier admission.

    A lower tier cannot create extra value merely by inventing work that never
    displaces preferred work. If a currently blocked higher tier returns within
    the class's exact break-even, admit the wait instead. No finite backlog is
    substituted for null.
    """
    if program.get("backlog_line_hours") is not None:
        return choices
    tau = program["patience_hours"]
    result = []
    for seat in choices:
        wait = False
        for higher in choices:
            if higher["q"] <= seat["q"]:
                continue
            if any(_available_at(problem, program, route, start, end, period) for route in higher["routes"]):
                continue
            releases = [w["resets_at"] for route in higher["routes"] for w in problem["windows"]
                        if w["account"] == route["account"] and w["id"] in route["prices"] and
                        _number(w.get("resets_at")) and w["resets_at"] > start]
            if releases and (min(releases) - start) / 3600 <= tau * math.log2(higher["q"] / seat["q"]):
                wait = True
                break
        if not wait:
            result.append(seat)
    return result


@dataclass
class _Row:
    lower: float
    upper: float
    terms: dict
    name: str
    bucket: tuple | None = None


@dataclass
class _Risk:
    """A native-unit correlated p90 bound with affine uncertainty atoms."""
    mean: dict
    atoms: dict
    upper: float
    name: str
    bucket: tuple | None = None


@dataclass
class _Model:
    problem: dict
    periods: list
    relaxed: bool
    lower: list = field(default_factory=list)
    upper: list = field(default_factory=list)
    integer: list = field(default_factory=list)
    names: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    risks: list = field(default_factory=list)
    flows: list = field(default_factory=list)
    selections: dict = field(default_factory=dict)
    lines: dict = field(default_factory=dict)
    audits: dict = field(default_factory=dict)
    primary: dict = field(default_factory=dict)
    work: dict = field(default_factory=dict)
    hours: dict = field(default_factory=dict)
    spend: dict = field(default_factory=dict)
    atoms: dict = field(default_factory=dict)
    expiry: dict = field(default_factory=dict)
    speed: dict = field(default_factory=dict)
    price: dict = field(default_factory=dict)
    order: dict = field(default_factory=dict)
    blocks: dict = field(default_factory=dict)
    casts: dict = field(default_factory=dict)
    extras: set = field(default_factory=set)
    notes: set = field(default_factory=set)

    def var(self, upper, name, integral=False):
        col = len(self.lower)
        self.lower.append(0.0)
        self.upper.append(float(upper))
        self.integer.append(bool(integral and not self.relaxed))
        self.names.append(name)
        return col

    def row(self, lower, upper, terms, name, bucket=None):
        terms = {col: value for col, value in terms.items() if abs(value) > 1e-14}
        self.rows.append(_Row(lower, upper, terms, name, bucket))

    def risk(self, mean, atoms, upper, name, bucket=None):
        self.row(-INF, upper, mean, name + " mean relaxation", bucket)
        if atoms:
            self.risks.append(_Risk(mean, atoms, upper, name, bucket))


def _risk_value(risk, values, *, gradient=False):
    """The exact nested rho .5 within and .25 across programs, plus a cut."""
    within, derivatives = {}, {}
    for program, components in risk.atoms.items():
        deviations = [(max(0.0, _dot(terms, values)), terms) for terms in components.values()]
        total = math.fsum(sd for sd, _ in deviations)
        norm = math.sqrt(.5 * math.fsum(sd * sd for sd, _ in deviations) + .5 * total * total)
        within[program] = norm
        derivative = {}
        if gradient and norm:
            for sd, terms in deviations:
                _add(derivative, terms, (.5 * sd + .5 * total) / norm)
        derivatives[program] = derivative
    total = math.fsum(within.values())
    fleet = math.sqrt(.75 * math.fsum(sd * sd for sd in within.values()) + .25 * total * total)
    value = _dot(risk.mean, values) + 1.28 * fleet
    terms = dict(risk.mean)
    if gradient and fleet:
        for program, sd in within.items():
            _add(terms, derivatives[program], 1.28 * (.75 * sd + .25 * total) / fleet)
    return value, terms


class _Highs:
    """One retained sparse matrix and simplex basis for all ordered phases."""

    def __init__(self, model):
        import highspy
        import numpy as np
        self.highspy, self.np, self.model = highspy, np, model
        highspy.Highs.resetGlobalScheduler(True)
        self.h = highspy._core._Highs()
        for key, value in (("output_flag", False), ("threads", 1),
                           ("random_seed", int(model.problem.get("seed", 1))),
                           ("mip_rel_gap", 1e-7), ("mip_abs_gap", VALUE_TOL),
                           ("primal_feasibility_tolerance", 1e-9),
                           ("dual_feasibility_tolerance", 1e-9),
                           ("mip_feasibility_tolerance", 1e-9)):
            self.h.setOptionValue(key, value)
        n = len(model.lower)
        self.h.addVars(n, np.asarray(model.lower), np.asarray(model.upper))
        integer = [col for col, yes in enumerate(model.integer) if yes]
        if integer:
            self.h.changeColsIntegrality(len(integer), np.asarray(integer, dtype=np.int32),
                                         np.full(len(integer), highspy.HighsVarType.kInteger, dtype=np.uint8))
        else:
            self.h.setOptionValue("solver", "simplex")
        self.h.changeObjectiveSense(highspy.ObjSense.kMaximize)
        self.synced = 0
        self.runs = 0
        self.sync()

    def sync(self):
        rows = self.model.rows[self.synced:]
        if not rows:
            return
        starts, indices, coefficients, lower, upper = [0], [], [], [], []
        for row in rows:
            scale = max(1.0, max((abs(value) for value in row.terms.values()), default=0.0))
            indices.extend(row.terms)
            coefficients.extend(value / scale for value in row.terms.values())
            lower.append(row.lower / scale)
            upper.append(row.upper / scale)
            starts.append(len(indices))
        np = self.np
        self.h.addRows(len(rows), np.asarray(lower), np.asarray(upper), len(indices),
                       np.asarray(starts, dtype=np.int32), np.asarray(indices, dtype=np.int32),
                       np.asarray(coefficients))
        self.synced = len(self.model.rows)

    def release_buckets(self):
        np = self.np
        changed = []
        for index, row in enumerate(self.model.rows):
            if row.bucket in self.model.extras:
                row.upper = INF
                changed.append(index)
        for risk in self.model.risks:
            if risk.bucket in self.model.extras:
                risk.upper = INF
        if changed:
            self.h.changeRowsBounds(len(changed), np.asarray(changed, dtype=np.int32),
                                    np.full(len(changed), -INF), np.full(len(changed), INF))

    def run(self, objective, deadline):
        self.sync()
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return None, False, "Time limit", None
        np = self.np
        n = len(self.model.lower)
        costs = np.zeros(n)
        for col, value in objective.items():
            costs[col] = value
        self.h.changeColsCost(n, np.arange(n, dtype=np.int32), costs)
        # LP's time limit is cumulative; MIP's limit is per run in HiGHS 1.16.
        self.h.setOptionValue("time_limit", remaining if any(self.model.integer) else self.h.getRunTime() + remaining)
        if self.runs and not any(self.model.integer):
            self.h.setOptionValue("presolve", "off")
        self.h.run()
        self.runs += 1
        status = self.h.getModelStatus()
        solution = self.h.getSolution()
        values = list(solution.col_value) if solution.value_valid else None
        optimal = status == self.highspy.HighsModelStatus.kOptimal
        bound = self.h.getInfo().mip_dual_bound if any(self.model.integer) else (
            _dot(objective, values) if optimal and values is not None else None)
        return values, optimal, self.h.modelStatusToString(status), bound


def _period_limit(problem, program, start, end, index):
    rule = program.get("rule", {})
    reason = rule.get("pause")
    if reason and (reason in ("halt", "cap") or rule.get("until") is None or start < rule["until"]):
        return 0
    if program.get("state") == "halted" or (program.get("hold") and program.get("state") != "running"):
        return 0
    if program.get("state") == "queued" and not program.get("start"):
        return 0
    if index == 0:
        if program.get("state") == "queued" and not rule.get("start_pools"):
            return 0
        return min(program["max_lines"], rule.get("lines", program["max_lines"]))
    return program["max_lines"]


def _route_allowed(problem, program, route, seat, start, index, *, primary=False):
    if index:
        return True
    rule = program.get("rule", {})
    if route["account"] in rule.get("hard", []):
        return False
    for window in problem["windows"]:
        if (window["id"] in route["prices"] or window["id"] in route["unknown"]) and not _bucket(window):
            if (_number(window.get("used")) and _number(window.get("limit")) and
                    window["used"] >= problem["language"]["defaults"]["window_watch"] * window["limit"]):
                return False
    if route["account"] in rule.get("watch", []):
        current = (program.get("current") or {}) if program.get("state") == "running" else {}
        login = (current.get("logins") or {}).get(route["pool"])
        if not login or route["account"] != f"{route['pool']}:{login}":
            return False
        assignments = list((current.get("seats") or {}).values()) + list((current.get("role_seats") or {}).values())
        if not any(row.get("seat") == seat for chosen in assignments
                   for row in (chosen if isinstance(chosen, list) else [chosen])):
            return False
    if primary and program.get("state") == "queued" and route["account"] not in rule.get("start_pools", []):
        return False
    return True


def _casts(problem, program, blocks, choices, option, start, end, index):
    """Exact complete-model casts; account routing is factored, not multiplied."""
    primary = [name for name, block in blocks.items() if block["ladder"] == "implementers"]
    if len(primary) != 1:
        return []
    primary = primary[0]
    active = [name for name, block in blocks.items() if name == primary or
              option.get("eta", {}).get(block["ladder"], 0) > 0 or
              program.get("overhead_seat_hours_per_hour", {}).get(block["ladder"], 0) > 0]
    allowed = {}
    for name in active:
        permitted = _unknown_admitted(problem, program, choices[name], start, end, index)
        permitted = [{**seat, "routes": [r for r in seat["routes"] if
                      _route_allowed(problem, program, r, seat["seat"], start, index,
                                     primary=name == primary)]} for seat in permitted]
        allowed[name] = [seat for seat in permitted if seat["routes"]]
    deciding = program.get("rules", problem.get("rules", {})).get("deciding_ladders", [])
    casts = []
    for members in itertools.product(*(allowed[name] for name in active)):
        assignment = dict(zip(active, members))
        maker = assignment[primary]["family"]
        if any(blocks[name]["ladder"] in deciding and seat["family"] == maker
               for name, seat in assignment.items() if name != primary):
            continue
        quality = option["q"] * assignment[primary]["q"]
        for name, seat in assignment.items():
            if name != primary:
                exposure = blocks[name].get("exposure", 1.0)
                # A role override receives its part of the parent ladder's
                # exposure. Equal role seats recover the unsplit ladder factor.
                quality *= (1 - exposure * (1 - seat["q"])) ** blocks[name]["fraction"]
        speed = program.get("speed", {}).get(assignment[primary]["seat"], 1.0)
        speed = speed.get("value", 1.0) if isinstance(speed, dict) else speed
        speed = speed if _number(speed) and speed > 0 else 1.0
        casts.append((assignment, quality, speed, primary))
    return casts


def _charge(model, i, t, block, seat, route, hours):
    """One call can debit many windows, but their native units never mix."""
    identity = (i, t, block, seat["seat"], route["account"])
    _add(model.hours.setdefault(identity, {}), hours)
    for window in model.problem["windows"]:
        if window["id"] not in route["prices"]:
            continue
        mean, p90 = route["prices"][window["id"]]
        pair = (i, window["id"], t)
        _add(model.spend.setdefault(pair, {}), hours, mean)
        atom = (block, seat["seat"], route["account"])
        if p90 > mean:
            _add(model.atoms.setdefault(pair, {}).setdefault(atom, {}), hours, (p90 - mean) / 1.28)
        if window.get("unit") == "usd":
            # Only actual dollars are comparable; points and credits are not.
            _add(model.price, hours, -mean)
    for wid in route["unknown"]:
        model.notes.add(f"{wid}: an unmeasured native price is not zero; its measured window watch still applies")


def _extras_pairs(problem):
    pairs = set()
    cfg = problem["language"]["defaults"]
    for window in problem["windows"]:
        if not _bucket(window):
            continue
        lands = window.get("lands")
        unfilled = lands and len(lands) > 1 and _number(lands[1]) and lands[1] < cfg["unfilled"] * 100
        if not unfilled:
            continue
        queued = any(p.get("state") == "queued" and not p.get("hold") and p.get("start") and
                     any(window["pool"] == route.get("pool") or window["account"] == route.get("pool")
                         for block in _blocks(p).values() for seat in block.get("seats", [])
                         for route in seat.get("routes", [])) for p in problem["programs"])
        if queued:
            continue
        for i, program in enumerate(problem["programs"]):
            if program.get("state") == "running" and not program.get("hard") and not program.get("rule", {}).get("pause"):
                pairs.add((i, window["id"]))
    return pairs


def _build_model(problem, *, relaxed, periods=None, first_room=None):
    """Build the plan LP or the exact one-look MILP from the same /2 inputs."""
    periods = periods or problem["periods"]
    model = _Model(problem, periods, relaxed)
    model.extras = _extras_pairs(problem)
    cfg = problem["language"]["defaults"]
    now = problem["now"]
    chatgpt = {}
    starts = {}
    for i, program in enumerate(problem["programs"]):
        blocks = model.blocks[i] = _blocks(program)
        choices = {name: _routes(problem, program, block) for name, block in blocks.items()}
        options = _options(program)
        model.primary[i], model.work[i] = {}, {}
        backlog = program.get("backlog_line_hours")
        current = (program.get("current") or {}) if program.get("state") == "running" else {}
        duration0 = (periods[0]["end"] - periods[0]["start"]) / 3600
        limit0 = _period_limit(problem, program, periods[0]["start"], periods[0]["end"], 0)
        pinned = (program.get("pinned_until") or 0) > now and program.get("pinned_allocation")
        if pinned and not program.get("rule", {}).get("hard") and not program.get("rule", {}).get("watch"):
            current = program["pinned_allocation"]
            limit0 = current.get("lines", 0)
        active = model.var(1 if limit0 else 0, f"active|{i}", True)
        lines = model.lines[i] = model.var(limit0, f"lines|{i}", True)
        model.row(-INF, 0, {lines: 1, active: -limit0}, f"lines require activity|{i}")
        model.row(-INF, 0, {active: 1, lines: -1}, f"activity requires a line|{i}")
        held_lines = program.get("hold_lines")
        if held_lines is not None or pinned:
            fixed = current.get("lines", 0) if pinned else min(limit0, held_lines)
            model.row(0, 0, {lines: 1, active: -fixed}, f"Dan fixes active lines|{i}")
        # A rule's throttle is an input, not an invitation to undo its decision.
        if program.get("state") == "running" and limit0:
            model.row(limit0, limit0, {lines: 1}, f"rule lines|{i}")
        audit_terms = {}
        for option in options:
            level = option["audit_level"]
            col = model.var(1, f"audit|{i}|{level}", True)
            model.audits[i, level] = col
            audit_terms[col] = 1
        if relaxed or len(periods) > 1:
            model.row(1 if options else 0, 1 if options else 0, audit_terms, f"one forecast audit|{i}")
        else:
            audit_terms[active] = -1
            model.row(0, 0, audit_terms, f"one active audit|{i}")
        primary_selections = {}
        for name, block in blocks.items():
            selected = {}
            for seat in choices[name]:
                for route in seat["routes"]:
                    if not _route_allowed(problem, program, route, seat["seat"], now, 0,
                                          primary=block["ladder"] == "implementers"):
                        continue
                    upper = limit0 if block["ladder"] == "implementers" else 1
                    col = model.var(upper, f"seat|{i}|{name}|{seat['seat']}|{route['account']}", True)
                    model.selections[i, name, seat["seat"], route["account"]] = (col, seat, route)
                    selected[col] = 1
                    model.order[col] = -(seat["order"] + 1)
                    if block["ladder"] == "implementers":
                        primary_selections[col] = 1
                    if route["pool"] == "chatgpt":
                        account = route["account"]
                        if account not in chatgpt:
                            chatgpt[account] = model.var(1, f"ChatGPT selector|{account}", True)
                        model.row(-INF, 0, {col: 1, chatgpt[account]: -max(1, upper)},
                                  f"global ChatGPT selector|{i}|{name}|{account}")
                    if program.get("state") == "queued":
                        slot = starts.setdefault(route["account"], {})
                        # The same program can use several ladders on one pool.
                        slot.setdefault(i, model.var(1, f"start|{i}|{route['account']}", True))
                        model.row(-INF, 0, {col: 1, slot[i]: -max(1, upper)},
                                  f"one start on account|{i}|{name}|{route['account']}")
                    if pinned:
                        chosen = ((current.get("role_seats") or {}).get(name.removeprefix("role:")) if block["override"] else
                                  (current.get("seats") or {}).get(block["ladder"]))
                        rows = chosen if isinstance(chosen, list) else [chosen] if chosen else []
                        count = sum(row.get("lines", 1) for row in rows if row["seat"] == seat["seat"])
                        if not count:
                            model.upper[col] = 0
            target = lines if block["ladder"] == "implementers" else active
            selected[target] = -1
            model.row(0, 0, selected, f"one seat per active block|{i}|{name}")
        for (pi, name, seat_key, account), (col, seat, route) in model.selections.items():
            if pi != i or blocks[name]["ladder"] not in program.get("rules", problem.get("rules", {})).get("deciding_ladders", []):
                continue
            makers = {maker_col: 1 for (mi, b, sk, ac), (maker_col, maker, _) in model.selections.items()
                      if mi == i and blocks[b]["ladder"] == "implementers" and maker["family"] == seat["family"]}
            if makers:
                makers[col] = limit0
                model.row(-INF, limit0, makers, f"deciding off all maker families|{i}|{name}|{seat_key}|{account}")
        # Kappa counts seat and line changes, not a same-seat login switch.
        change = {}
        old_lines = current.get("lines") or 0
        d = model.var(max(limit0, old_lines), f"line changes|{i}")
        model.row(-INF, old_lines, {lines: 1, d: -1}, f"line increase|{i}")
        model.row(-INF, -old_lines, {lines: -1, d: -1}, f"line decrease|{i}")
        change[d] = 1
        for name, block in blocks.items():
            old = ((current.get("role_seats") or {}).get(name.removeprefix("role:")) if block["override"] else
                   (current.get("seats") or {}).get(block["ladder"]))
            old = old if isinstance(old, list) else [old] if old else []
            old_counts = {}
            for row in old:
                old_counts[row["seat"]] = old_counts.get(row["seat"], 0) + row.get("lines", 1)
            by_seat = {}
            for (pi, b, key, account), (col, _, _) in model.selections.items():
                if pi == i and b == name:
                    by_seat.setdefault(key, {})[col] = 1
            for key in sorted(set(by_seat) | set(old_counts)):
                prior = old_counts.get(key, 0)
                maximum = max(1, limit0, prior)
                d = model.var(maximum, f"seat changes|{i}|{name}|{key}")
                terms = dict(by_seat.get(key, {}))
                terms[d] = -1
                model.row(-INF, prior, terms, f"seat increase|{i}|{name}|{key}")
                opposite = {col: -coef for col, coef in by_seat.get(key, {}).items()}
                opposite[d] = -1
                model.row(-INF, -prior, opposite, f"seat decrease|{i}|{name}|{key}")
                change[d] = 1
        if program.get("state") == "running" or pinned:
            _add(model.primary[i], change, -problem.get("kappa_line_hours", cfg["kappa_line_hours"]))
        for t, period in enumerate(periods):
            start, end = period["start"], period["end"]
            duration = (end - start) / 3600
            limit = limit0 if t == 0 else _period_limit(problem, program, start, end, t)
            capacity = limit * duration
            if not capacity:
                continue
            all_work, by_audit, by_primary = {}, {}, {}
            groups = {}
            discount = 2 ** (-((start + end) / 2 - now) / 3600 / program["patience_hours"])
            weight = program.get("queue_weight")
            if not _number(weight):
                weight = cfg["queue_decay"] ** (program.get("queue_place", i + 1) - 1)
            for option in options:
                level = option["audit_level"]
                casts = _casts(problem, program, blocks, choices, option, start, end, t)
                model.casts[i, t, level] = len(casts)
                for ci, (assignment, quality, speed, primary_block) in enumerate(casts):
                    accepted = speed * option.get("accepted_per_line_hour", 1.0)
                    if accepted <= 0:
                        continue
                    upper = min(capacity, backlog / accepted) if _number(backlog) else capacity
                    x = model.var(upper, f"work|{i}|{t}|{level}|{ci}")
                    all_work[x] = 1
                    by_audit.setdefault(level, {})[x] = 1
                    by_primary.setdefault(assignment[primary_block]["seat"], {})[x] = 1
                    model.work[i][x] = accepted
                    model.primary[i][x] = weight * quality * discount * accepted
                    model.speed[x] = weight * speed * accepted
                    model.flows.append({"program": i, "period": t, "audit": level, "column": x,
                                        "accepted": accepted, "quality": quality, "assignment": assignment})
                    for name, seat in assignment.items():
                        block = blocks[name]
                        primary = name == primary_block
                        ratio = 1 if primary else option.get("eta", {}).get(block["ladder"], 0) * block["fraction"]
                        if t:
                            ratio += (0 if primary else
                                      program.get("overhead_seat_hours_per_hour", {}).get(block["ladder"], 0) *
                                      block["fraction"] / max(1, limit))
                        key = (level, name, seat["seat"], accepted)
                        group = groups.setdefault(key, {"seat": seat, "block": name, "ratio": ratio,
                                                        "demand": {}, "accepted": accepted})
                        group["demand"][x] = 1
                        if not t and not primary:
                            permitted = {col: -capacity for (pi, b, sk, ac), (col, _, _) in model.selections.items()
                                         if pi == i and b == name and sk == seat["seat"]}
                            permitted[x] = 1
                            model.row(-INF, 0, permitted, f"cast support gate|{i}|{level}|{ci}|{name}")
            model.row(-INF, capacity, all_work, f"work capacity|{i}|{t}")
            if not t:
                gate = dict(all_work)
                gate[lines] = -duration
                model.row(-INF, 0, gate, f"whole lines bound work|{i}")
                for key, terms in by_primary.items():
                    terms = dict(terms)
                    for (pi, b, sk, ac), (col, _, _) in model.selections.items():
                        if pi == i and blocks[b]["ladder"] == "implementers" and sk == key:
                            terms[col] = -duration
                    model.row(-INF, 0, terms, f"whole implementer seat counts|{i}|{key}")
            for level, terms in by_audit.items():
                terms = dict(terms)
                terms[model.audits[i, level]] = -capacity
                model.row(-INF, 0, terms, f"one audit choice|{i}|{t}|{level}")
            for gi, group in enumerate(groups.values()):
                name, seat = group["block"], group["seat"]
                routes = seat["routes"]
                balance = dict(group["demand"])
                for j, route in enumerate(routes):
                    f = model.var(capacity, f"route|{i}|{t}|{gi}|{route['account']}")
                    balance[f] = -1
                    if not t:
                        selection = model.selections.get((i, name, seat["seat"], route["account"]))
                        if selection is None:
                            model.upper[f] = 0
                        else:
                            col = selection[0]
                            multiplier = duration if blocks[name]["ladder"] == "implementers" else capacity
                            model.row(-INF, 0, {f: 1, col: -multiplier},
                                      f"route selection gate|{i}|{gi}|{route['account']}")
                    _charge(model, i, t, name, seat, route, {f: group["ratio"]})
                    expiry = _expiry(problem, route, start)
                    if expiry < INF:
                        model.expiry[f] = group["accepted"] / (1 + expiry / 24)
                model.row(0, 0, balance, f"route balance|{i}|{t}|{gi}")
            if not t:
                for (pi, name, key, account), (col, seat, route) in model.selections.items():
                    if pi != i or blocks[name]["ladder"] == "implementers":
                        continue
                    ratio = program.get("overhead_seat_hours_per_hour", {}).get(blocks[name]["ladder"], 0)
                    if ratio:
                        _charge(model, i, t, name, seat, route, {col: duration * ratio * blocks[name]["fraction"]})
        if _number(backlog):
            model.row(-INF, backlog, model.work[i], f"finite backlog|{i}")
    if chatgpt:
        model.row(-INF, 1, {col: 1 for col in chatgpt.values()}, "one global ChatGPT account in period zero")
    for account, programs in starts.items():
        model.row(-INF, 1, {col: 1 for col in programs.values()}, f"one queued start per account|{account}")
    for pool, cap in problem.get("seat_caps", {}).items():
        terms = {col: 1 for (_, _, _, _), (col, _, route) in model.selections.items() if route["pool"] == pool}
        model.row(-INF, cap, terms, f"remaining seat cap|{pool}|0")
        for t, period in enumerate(periods[1:], 1):
            duration = (period["end"] - period["start"]) / 3600
            terms = {}
            for (i, pt, name, key, account), hours in model.hours.items():
                if pt == t and any(w["account"] == account and w["pool"] == pool for w in problem["windows"]):
                    _add(terms, hours, 1 / duration)
            model.row(-INF, cap, terms, f"remaining seat cap|{pool}|{t}")
    _window_limits(model, first_room)
    return model


def _sum_spend(model, window, fractions, program=None):
    means, atoms = {}, {}
    for (i, wid, t), terms in model.spend.items():
        if wid != window["id"] or t not in fractions or (program is not None and program != i):
            continue
        fraction = fractions[t]
        _add(means, terms, fraction)
        for key, uncertainty in model.atoms.get((i, wid, t), {}).items():
            _add(atoms.setdefault(i, {}).setdefault(key, {}), uncertainty, fraction)
    return means, atoms


def _external_commitments(problem, window):
    from oc_allocator_loop import combined_p90, cost_profile
    hours = (problem["periods"][0]["end"] - problem["now"]) / 3600
    pairs = []
    for program in problem["programs"]:
        if program.get("state") != "running":
            continue
        parts = cost_profile(program, program.get("current") or {}, [window], hours, trusted=True).get(window["id"], [])
        if parts:
            pairs.append((sum(mean for mean, _ in parts), combined_p90(parts, .5)))
    return max(0.0, float(window.get("committed_p90") or 0) - combined_p90(pairs, .25))


def _window_limits(model, first_room):
    """§6.11: local allowances, mean buckets, and exact-breakpoint p90 walls."""
    from oc_allocator_price import _rolling_existing
    problem, periods = model.problem, model.periods
    now, cfg = problem["now"], problem["language"]["defaults"]
    for window in problem["windows"]:
        if not _number(window.get("limit")) or not _number(window.get("used")):
            model.notes.add(f"{window['id']}: the unreadable meter supplies no invented refusal")
            continue
        limit = window["limit"]
        width = window.get("seconds")
        rolling = not _dated(window) and _number(width) and width > 0
        if rolling and not window.get("opens_at_first_use"):
            cuts = {now, periods[-1]["end"]}
            for period in periods:
                cuts.update((period["start"], period["end"], period["start"] + width, period["end"] + width))
            for call in window.get("calls", []):
                cuts.update((call["at"], call["at"] + width))
            for at in sorted(at for at in cuts if now <= at <= periods[-1]["end"] + width):
                fractions = {t: max(0, min(at, p["end"]) - max(at - width, p["start"])) /
                             (p["end"] - p["start"]) for t, p in enumerate(periods)}
                mean, atoms = _sum_spend(model, window, fractions)
                if mean:
                    remaining = limit - _rolling_existing(window, now, at) - float(window.get("in_flight_p90") or 0)
                    model.risk(mean, atoms, max(0.0, remaining), f"rolling p90|{window['id']}|{at}")
            if not window.get("calls") and window["used"]:
                model.notes.add(f"{window['id']}: aggregate rolling occupancy ages evenly over its width (estimate)")
        elif rolling:
            # A first-use allowance is fixed until its actual or projected
            # opening expires. It is never aged as an ordinary rolling meter.
            reset = window.get("resets_at")
            if reset is None and window["used"] == 0:
                reset = now + width
                model.notes.add(f"{window['id']}: first planned use opens its first-use allowance")
            for t, period in enumerate(periods):
                if reset is None or period["start"] < reset:
                    fractions = {pt: 1 for pt in range(t + 1)}
                    mean, atoms = _sum_spend(model, window, fractions)
                    if mean:
                        model.risk(mean, atoms, max(0.0, limit - window["used"] -
                                   float(window.get("in_flight_p90") or 0)), f"first-use p90|{window['id']}|{t}")
        else:
            previous = None
            fractions = {}
            for t, period in enumerate(periods):
                start, end = period["start"], period["end"]
                room, pace, segment, initial = _room(problem, window, start, end, t)
                if segment != previous:
                    fractions = {}
                    previous = segment
                fractions[t] = 1
                mean, atoms = _sum_spend(model, window, fractions)
                if not mean:
                    continue
                if room is not None:
                    model.row(-INF, room, mean, f"paced mean|{window['id']}|{t}")
                    if _bucket(window):
                        for i, program in enumerate(problem["programs"]):
                            own, _ = _sum_spend(model, window, fractions, i)
                            if not own:
                                continue
                            credit_hours = min(cfg["credit_hours"], max(-cfg["credit_hours"],
                                               program.get("credit_hours", {}).get(window["id"], 0))) if initial else 0
                            credit = credit_hours * program["share"] * pace
                            allowed = max(0.0, program["share"] * room + credit)
                            model.row(-INF, allowed, own, f"bucket mean|{i}|{window['id']}|{t}",
                                      bucket=(i, window["id"]))
                _, reset, _ = _segment(window, start, now)
                reserve = float(window.get("reserve_per_day") or 0) * max(0, (reset or end) - segment) / 86400
                base = window["used"] if initial else 0
                flying = float(window.get("in_flight_p90") or 0) if initial else 0
                external = _external_commitments(problem, window) if initial else 0
                # Later work is a forecast, but it still cannot overdraw a
                # physical allowance. Only the first profile is acted upon.
                model.risk(mean, atoms, max(0.0, cfg["hard_cap"] * limit - base - reserve - flying - external),
                           f"hard p90|{window['id']}|{t}")
        for i, program in enumerate(problem["programs"]):
            if first_room is not None:
                mean = model.spend.get((i, window["id"], 0), {})
                if mean:
                    allowance = first_room.get((i, window["id"]), 0.0)
                    slack = VALUE_TOL * max(1.0, window["limit"]) if allowance > 0 else 0.0
                    model.row(-INF, allowance + slack,
                              mean, f"plan gives one-look room|{i}|{window['id']}")
            cap = (program.get("cap") or {}).get(window["pool"])
            if cap is not None:
                value = float(str(cap).rstrip("%")) * (limit / 100 if str(cap).endswith("%") else 1)
                value -= program.get("cap_debits", {}).get(window["id"], 0)
                own, _ = _sum_spend(model, window, {t: 1 for t in range(len(periods))}, i)
                if own:
                    model.row(-INF, max(0.0, value), own, f"Dan's program cap|{i}|{window['id']}")


def _feasible(model, values):
    if values is None:
        return False
    for row in model.rows:
        value = _dot(row.terms, values)
        tolerance = FEASIBILITY_TOL * max(1.0, abs(value))
        if value < row.lower - tolerance or value > row.upper + tolerance:
            return False
    for col, value in enumerate(values):
        if value < model.lower[col] - FEASIBILITY_TOL or value > model.upper[col] + FEASIBILITY_TOL:
            return False
        if model.integer[col] and abs(value - round(value)) > FEASIBILITY_TOL:
            return False
    return all(_risk_value(risk, values)[0] <= risk.upper + FEASIBILITY_TOL * max(1.0, abs(risk.upper))
               for risk in model.risks if math.isfinite(risk.upper))


class _Run:
    """All criteria must be proved on one retained matrix, including p90 cuts."""

    def __init__(self, model, deadline):
        self.model, self.deadline = model, deadline
        self.backend = _Highs(model)
        self.values = None
        self.complete = True
        self.phases = []
        self.seconds = {}
        self.cuts = 0
        self.termination = None

    def phase(self, name, objective, *, protect=True):
        if not self.complete:
            return False
        started = time.perf_counter()
        bound = None
        while True:
            values, optimal, termination, bound = self.backend.run(objective, self.deadline)
            if values is None:
                self.complete = False
                break
            violated = []
            for risk in self.model.risks:
                if not math.isfinite(risk.upper):
                    continue
                value, gradient = _risk_value(risk, values, gradient=True)
                if value > risk.upper + FEASIBILITY_TOL * max(1.0, abs(risk.upper)):
                    violated.append((risk, value, gradient))
            if not violated:
                self.values = values
                self.complete = optimal and _feasible(self.model, values)
                if optimal and not self.complete:
                    termination = "Independent feasibility check failed"
                break
            for risk, value, gradient in violated:
                self.model.row(-INF, risk.upper - value + _dot(gradient, values), gradient,
                               f"p90 supporting cut|{risk.name}|{self.cuts}", risk.bucket)
                self.cuts += 1
            if not optimal or time.perf_counter() >= self.deadline:
                self.complete = False
                break
        self.termination = termination
        value = _dot(objective, self.values) if self.values is not None else None
        primary = name == "buckets" or name == "primary value" or name.startswith("extras · ")
        margin = VALUE_TOL if primary or value is None else max(VALUE_TOL, abs(value) * 1e-6)
        self.phases.append({"name": name, "optimum": _clean(value) if value is not None else None,
                            "bound": _clean(bound) if _number(bound) else None,
                            "proved": self.complete, "termination": termination,
                            "protection_tolerance": margin})
        self.seconds[name] = time.perf_counter() - started
        if self.complete and protect and objective:
            self.model.row(value - margin, INF, dict(objective), f"criterion floor|{name}")
        return self.complete


def _ordered_solve(model, deadline):
    run = _Run(model, deadline)
    primary = {}
    for terms in model.primary.values():
        _add(primary, terms)
    if not run.phase("buckets", primary, protect=False):
        return run
    for i, terms in model.primary.items():
        model.row(_dot(terms, run.values) - VALUE_TOL, INF, terms, f"bucket result floor|{i}")
    if model.extras:
        run.backend.release_buckets()
        eligible = sorted({i for i, wid in model.extras},
                          key=lambda i: (model.problem["programs"][i].get("queue_place", i + 1),
                                         model.problem["programs"][i]["key"]))
        for i in eligible:
            if not run.phase(f"extras · {model.problem['programs'][i]['key']}", model.primary[i]):
                return run
        if not run.phase("primary value", primary):
            return run
    else:
        model.row(_dot(primary, run.values) - VALUE_TOL, INF, primary, "protected primary value")
    for name, objective in (("expiry", model.expiry), ("speed", model.speed),
                            ("price", model.price), ("ladder order", model.order)):
        if objective and not run.phase(name, objective):
            return run
    names = sorted(range(len(model.names)), key=lambda col: model.names[col])
    objective = {col: -(rank + 1) / max(1, len(names)) for rank, col in enumerate(names)}
    run.phase("name order", objective, protect=False)
    return run


def _profiles(model, values, i=None, *, first_only=False):
    result = {}
    for window in model.problem["windows"]:
        for t, period in enumerate(model.periods):
            if first_only and t:
                break
            mean, atoms = _sum_spend(model, window, {t: 1}, i)
            if not mean:
                continue
            mu = max(0.0, _dot(mean, values))
            risk = _Risk(mean, atoms, INF, "profile")
            high = max(mu, _risk_value(risk, values)[0])
            if high > ZERO_HOURS:
                result.setdefault(window["id"], []).append({
                    "start": period["start"], "end": period["end"], "mean": mu, "p90": high})
    return result


def _period_output(model, values, i, t):
    period = model.periods[t]
    hours = 0.0
    accepted = 0.0
    work_by_seat = {}
    for flow in model.flows:
        if flow["program"] != i or flow["period"] != t:
            continue
        amount = max(0.0, values[flow["column"]])
        hours += amount
        accepted += amount * flow["accepted"]
        for name, seat in flow["assignment"].items():
            if model.blocks[i][name]["ladder"] == "implementers":
                work_by_seat[seat["seat"]] = work_by_seat.get(seat["seat"], 0.0) + amount * flow["accepted"]
    seats = {}
    for (pi, pt, block, seat, account), terms in model.hours.items():
        if pi == i and pt == t:
            amount = max(0.0, _dot(terms, values))
            if amount > ZERO_HOURS:
                seats.setdefault(block, {})[f"{seat}|{account}"] = _clean(amount)
    return {**period, "primary_hours": _clean(hours), "accepted_work": _clean(accepted),
            "work_by_seat": {key: _clean(value) for key, value in sorted(work_by_seat.items()) if value > ZERO_HOURS},
            "seat_hours": seats}


def _stage(problem, deadline, *, relaxed, first_room=None, joined=False):
    started = time.perf_counter()
    periods = None if relaxed or joined else problem["periods"][:1]
    model = _build_model(problem, relaxed=relaxed, periods=periods, first_room=first_room)
    built = time.perf_counter()
    run = _ordered_solve(model, deadline)
    timings = {"build_seconds": built - started, "phases": run.seconds,
               "total_seconds": time.perf_counter() - started}
    return model, run, timings


def _status(status, detail, timings=None, **evidence):
    answer = PlanAnswer({"status": status, "detail": detail, **evidence})
    answer.timings = timings or {}
    return answer


def _shape(model, run):
    return {"columns": len(model.lower), "rows": len(model.rows), "periods": len(model.periods),
            "binary_columns": sum(model.integer), "p90_cuts": run.cuts,
            "cast_counts": {f"{i}|{t}|{level}": count for (i, t, level), count in model.casts.items()}}


def _allocation(problem, plan, plan_run, look, look_run, *, method="two-stage"):
    from oc_allocator_loop import digest, landing, row_template, summary_headline
    now = problem["now"]
    rows, forecasts, needs = [], {}, []
    for i, program in enumerate(problem["programs"]):
        row = row_template(program)
        row["lines"] = int(round(look_run.values[look.lines[i]]))
        period0 = _period_output(look, look_run.values, i, 0)
        future = [_period_output(plan, plan_run.values, i, t) for t in range(1, len(plan.periods))]
        # The one-look stage can use less of its room than the LP forecast.
        # Leave that unspent room unused; never invent additional future work.
        forecast = [period0, *future]
        backlog = program.get("backlog_line_hours")
        if _number(backlog):
            left = max(0, backlog - period0["accepted_work"])
            for period in future:
                amount = period["accepted_work"]
                factor = min(1.0, left / amount) if amount else 1.0
                if factor < 1:
                    for key in ("accepted_work", "primary_hours"):
                        period[key] = _clean(period[key] * factor)
                    for key in period["work_by_seat"]:
                        period["work_by_seat"][key] = _clean(period["work_by_seat"][key] * factor)
                    for block in period["seat_hours"].values():
                        for key in block:
                            block[key] = _clean(block[key] * factor)
                left -= period["accepted_work"]
        forecasts[program["key"]] = forecast
        rule = program.get("rule", {})
        if rule.get("pause"):
            reason = rule["pause"]
            row.update(lines=0, state="halted" if reason == "halt" else "paused",
                       why=rule.get("why") or f"Dan's {reason} rule holds this program",
                       wait={"reason": reason, "until": rule.get("until"), "for": rule.get("why") or reason})
        elif program.get("hold") and program.get("state") != "running":
            row.update(lines=0, state="held", why="Dan holds its queue place; it is not started or resumed")
        elif row["lines"] and period0["primary_hours"] > ZERO_HOURS:
            row.update(state="starting" if program.get("state") == "queued" else "running",
                       audit_level=max(((look_run.values[col], level) for (pi, level), col in look.audits.items()
                                        if pi == i), default=(0, row["audit_level"]))[1])
            logins = {}
            for (pi, name, key, account), (col, seat, route) in look.selections.items():
                if pi != i or look_run.values[col] <= ZERO_HOURS:
                    continue
                block = look.blocks[i][name]
                chosen = {"agent": route["agent"], "seat": key}
                if block["ladder"] == "implementers":
                    chosen["lines"] = int(round(look_run.values[col]))
                    row["seats"].setdefault(block["ladder"], []).append(chosen)
                elif block["override"]:
                    row["role_seats"][name.removeprefix("role:")] = [chosen]
                else:
                    row["seats"][block["ladder"]] = chosen
                if account and ":" in account:
                    pool, label = route["pool"], account.split(":", 1)[1]
                    actual = sum(value for value in period0["seat_hours"].get(name, {}).values())
                    if actual > ZERO_HOURS:
                        ordering = (_expiry(problem, route, now), label)
                        if pool not in logins or ordering < logins[pool][0]:
                            logins[pool] = (ordering, label)
            row["logins"] = {pool: pair[1] for pool, pair in sorted(logins.items())}
            for name, chosen in row["seats"].items():
                if not isinstance(chosen, list):
                    continue
                definitions = program["ladders"][name]["seats"]
                rank = {s["seat"]: (-s["q"], order, s["seat"]) for order, s in enumerate(definitions)}
                chosen.sort(key=lambda s: rank[s["seat"]])
            row["why"] = (rule.get("why") + "; " if rule.get("why") else "") + (
                f"{program['class']} sets its bucket and {program['patience_hours']:g} h patience; "
                f"{program['care']} keeps the admitted tiers; proved value precedes expiring room and speed")
            if program.get("care") == "strict":
                row["why"] = "strict keeps the cast as written; " + row["why"]
        else:
            if program.get("state") == "running" and row["lines"]:
                raise ValueError(f"{program['key']}: no positive first-period work for the standing running allocation")
            future_work = next((p for p in future if p["primary_hours"] > ZERO_HOURS), None)
            until = future_work["start"] if future_work else None
            reason = "patience"
            why = (f"{program['class']} patience waits for admitted work"
                   if until is not None else "no admitted work fits its bucket inside this horizon")
            if program.get("state") == "queued" and not program.get("start"):
                why = "its queue entry has no start arguments"
                needs.append(f"{program['words']}: missing start arguments (launch mode, authority and model)")
            elif program.get("state") == "queued" and not rule.get("start_pools"):
                why = "its queue turn waits for two unfilled looks on a pool it may use"
            row.update(lines=0, state="waiting", why=why,
                       wait={"reason": reason, "until": until, "for": "the preferred tier or its paced room"})
        used_q = [seat["q"] for block in look.blocks[i].values() for seat in block.get("seats", []) if seat["q"] > 0]
        factors = sorted(set(used_q))
        if len(factors) > 1:
            lower, higher = factors[-2:]
            row["break_even"] = (
                f"{program['class']} patience {program['patience_hours']:g} h × log₂({higher:g}/{lower:g}) "
                f"= {program['patience_hours'] * math.log2(higher / lower):.2f} h for the better tier")
        else:
            row["break_even"] = "only one admitted tier; more room can change lines, not its permitted tiers"
        if program.get("backlog_line_hours") is None:
            row["why"] += "; work is unknown, so the better-tier wait test remains an admission rule"
        if _number(backlog):
            completed = 0.0
            for period in forecast:
                completed += period["accepted_work"]
                if completed >= backlog - ZERO_HOURS:
                    row["finish"]["median"] = period["end"]
                    break
        rows.append(row)
    waiting = [{"key": row["key"], **row["wait"]} for row in rows if row.get("wait")]
    events = [(row["wait"]["until"], row["words"], row["wait"]["for"]) for row in rows
              if row.get("wait") and _number(row["wait"].get("until"))]
    for program in problem["programs"]:
        forecast = forecasts[program["key"]]
        for before, after in zip(forecast, forecast[1:]):
            if before["work_by_seat"] != after["work_by_seat"]:
                events.append((after["start"], f"{program['words']} changes its forecast",
                               "the plan follows available room across resets"))
                break
    pools = []
    for window in problem["windows"]:
        if not _bucket(window):
            continue
        projected = landing(window, now)
        pools.append({"account": window["account"], "used": window.get("used"),
                      "lands": projected or [None, None], "next_reset": window["resets_at"],
                      "state": "on line", "binding": window["id"], "basis": window.get("basis"), "expiring": None})
    event = min(events, default=None)
    stages = (("joined", plan_run),) if method == "joined" else (("plan", plan_run), ("one look", look_run))
    phases = [{**phase, "stage": stage} for stage, run in stages
              for phase in run.phases]
    answer = PlanAnswer({
        "schema": "seat-allocation/2", "look": now, "mode": "dry_run", "decider": "solver",
        "inputs_sha256": digest(problem), "headline": summary_headline(rows, needs),
        "next_change": {"at": event[0], "what": event[1], "why": event[2]} if event else None,
        "pools": pools, "programs": rows, "waiting": waiting, "due_next": [], "needs_you": needs,
        "options": [], "actions": [], "notes": sorted(plan.notes | look.notes),
        "solver": {"method": method, "proved": True,
                   "proof_scope": ("continuous joined model" if method == "joined" else
                                   "separate continuous plan and whole-line one-look stages, not the joined optimum"),
                   "criteria": phases, "shape": {"plan": _shape(plan, plan_run), "one_look": _shape(look, look_run)},
                   "V": _clean(sum(_dot(terms, plan_run.values) for terms in plan.primary.values())),
                   "forecasts": forecasts,
                   "profiles": {p["key"]: _profiles(look, look_run.values, i, first_only=True)
                                for i, p in enumerate(problem["programs"])},
                   "fleet_profiles": _profiles(look, look_run.values, first_only=True),
                   "plan_profiles": _profiles(plan, plan_run.values)}})
    return answer


# @beacon[
#   id=oc-allocator-plan@solve,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Proves a continuous reset plan and a whole-line single-support-seat look from the recorded /2 problem; failures return a status for the unchanged loop fallback.,
# ]
def solve(problem: dict, *, time_limit: float = 10.0, method=None) -> dict:
    """Never raise at G1's seam, and never publish an unfinished incumbent."""
    started = time.perf_counter()
    timings = {}
    try:
        import highspy  # noqa: F401 -- deliberately lazy, including the no-solver path
    except ImportError as error:
        return _status("no_solver", f"HiGHS is not importable: {error}")
    try:
        if not _number(time_limit) or time_limit <= 0:
            return _status("timeout", "The look has no remaining solve time")
        if problem.get("schema") != "seat-allocation-problem/2":
            return _status("infeasible", "The solver requires a seat-allocation-problem/2")
        method = method or DEFAULT_METHOD
        if method not in ("joined", "two-stage"):
            return _status("infeasible", f"Unknown solver method: {method}")
        from oc_allocator_loop import digest
        input_hash = digest(problem)
        deadline = started + time_limit
        problem = copy.deepcopy(problem)
        problem["programs"].sort(key=lambda p: (p.get("queue_place", 0), p["key"]))
        if not problem.get("periods"):
            return _status("infeasible", "The recorded problem has no periods")
        plan, plan_run, timings["plan"] = _stage(problem, deadline, relaxed=method != "joined", joined=method == "joined")
        if not plan_run.complete:
            status = "infeasible" if plan_run.termination == "Infeasible" else "timeout"
            return _status(status, f"The continuous plan did not prove every criterion: {plan_run.termination}",
                           timings, stage="plan", criteria=plan_run.phases, shape=_shape(plan, plan_run))
        if method == "joined":
            look, look_run = plan, plan_run
        else:
            room = {(i, window["id"]): max(0.0, _dot(plan.spend.get((i, window["id"], 0), {}), plan_run.values))
                    for i in range(len(problem["programs"])) for window in problem["windows"]}
            look, look_run, timings["one_look"] = _stage(problem, deadline, relaxed=False, first_room=room)
            if not look_run.complete:
                status = "infeasible" if look_run.termination == "Infeasible" else "timeout"
                return _status(status, f"The one-look model did not prove every criterion: {look_run.termination}",
                               timings, stage="one look", criteria=look_run.phases, shape=_shape(look, look_run))
        answer = _allocation(problem, plan, plan_run, look, look_run, method=method)
        answer["inputs_sha256"] = input_hash
        timings["total_seconds"] = time.perf_counter() - started
        answer.timings = timings
        return answer
    except Exception as error:
        # Invalid input or a native solver error is a status, not a crashed look.
        timings["total_seconds"] = time.perf_counter() - started
        return _status("infeasible", f"{type(error).__name__}: {error}", timings)


# @beacon[
#   id=oc-allocator-plan@efficient_set,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Solves adjacent class and care choices without inventing removed permissions; looser care needs a caller-supplied recompiled /2 variant.,
# ]
def efficient_set(problem: dict, program: str, *, variants=None) -> list:
    """Up to four one-word neighbors; recompile permission expansions in G2."""
    variants = variants or {}
    original = next((p for p in problem["programs"] if program in (p["key"], p.get("program"), p.get("words"))), None)
    if original is None:
        return []
    language = problem["language"]
    classes = sorted(language["classes"], key=lambda name: language["classes"][name]["patience_hours"])
    care = sorted(language["care"], key=lambda name: -language["care"][name]["importance"])
    settings = []
    for field, order in (("class", classes), ("care", care)):
        index = order.index(original[field])
        settings.extend((field, order[j], j > index) for j in (index - 1, index + 1) if 0 <= j < len(order))
    baseline = solve(problem)
    signatures = set()
    if baseline.get("schema"):
        signatures.add(_json([(r["lines"], r["seats"], r["role_seats"], r["wait"]) for r in baseline["programs"]]))
    results = []
    for field, value, looser in settings:
        key = f"{field}={value}"
        if field == "care" and looser and key not in variants:
            results.append({"setting": key, "status": "unavailable", "reason": "needs a recompile through G2",
                            "command": f"allocator set {original['key']} {field} {value}"})
            continue
        candidate = copy.deepcopy(variants.get(key, problem))
        p = next(p for p in candidate["programs"] if p["key"] == original["key"])
        p[field] = value
        if key not in variants:
            if field == "class":
                p["share"] = language["classes"][value]["share"]
                p["patience_hours"] = language["classes"][value]["patience_hours"]
            else:
                importance = language["care"][value]["importance"]
                p["importance"] = importance
                for block in list(p["ladders"].values()) + list(p.get("role_overrides", {}).values()):
                    if block.get("strict"):
                        continue
                    if importance == 10:
                        current = p.get("current") or {}
                        assigned = (current.get("seats") or {}).get(next(
                            (name for name, b in p["ladders"].items() if b is block), ""))
                        assigned = assigned if isinstance(assigned, list) else [assigned] if assigned else []
                        block["seats"] = [s for s in block["seats"] if any(s["seat"] == old["seat"] for old in assigned)]
                        block["strict"] = True
                    else:
                        block["seats"] = [s for s in block["seats"] if s.get("rating", 1) + importance <= 11]
                p["audit_levels"] = [a for a in p.get("audit_levels", []) if
                                     language["tiers"][a["tier"]]["rating"] + importance <= 11]
        answer = solve(candidate)
        if answer.get("schema") != "seat-allocation/2":
            results.append({"setting": key, "status": answer["status"], "reason": answer["detail"],
                            "command": f"allocator set {original['key']} {field} {value}"})
            continue
        signature = _json([(r["lines"], r["seats"], r["role_seats"], r["wait"]) for r in answer["programs"]])
        if signature in signatures:
            continue
        signatures.add(signature)
        row = next(r for r in answer["programs"] if r["key"] == original["key"])
        work = sum(period["accepted_work"] for period in answer["solver"]["forecasts"][original["key"]])
        results.append({"setting": key, "status": "solved",
                        "consequence": f"{value}: {row['lines']} lines now; {work:.2f} accepted line-hours in this horizon; "
                                       f"wait until {row['wait']['until'] if row.get('wait') else 'no wait'}",
                        "command": f"allocator set {original['key']} {field} {value}", "allocation": answer})
    return results


# @beacon[
#   id=oc-allocator-plan@setup,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Creates or updates the companion-owned pinned HiGHS venv, accepting an explicit scratch target without changing system Python.,
# ]
def setup(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh allocator setup")
    parser.add_argument("target", nargs="?", default=None)
    parser.add_argument("--path", dest="path", help="explicit venv target, including a scratch directory")
    args = parser.parse_args(argv)
    target = Path(args.path or args.target or Path.home() / ".local/share/opencode-companion/allocator-venv").expanduser()
    requirements = Path(__file__).with_name("requirements-allocator.txt")
    try:
        subprocess.run(["python3", "-m", "venv", "--system-site-packages", str(target)], check=True)
        subprocess.run([str(target / "bin/python"), "-m", "pip", "install", "-r", str(requirements)], check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"allocator setup: {error}", file=sys.stderr)
        return 2
    print(f"Allocator environment ready at {target}")
    return 0


# @beacon[
#   id=oc-allocator-plan@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Solves a recorded /2 problem through the existing launcher dispatch, writing canonical JSON and separate measured timing diagnostics.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh allocator solve")
    parser.add_argument("--file", required=True)
    parser.add_argument("--time-limit", type=float, default=10.0)
    parser.add_argument("--method", choices=("joined", "two-stage"), default=DEFAULT_METHOD)
    parser.add_argument("--json", action="store_true", help="JSON is also the default output")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    try:
        problem = json.loads(Path(args.file).read_text(encoding="utf-8"))
        answer = solve(problem, time_limit=args.time_limit, method=args.method)
    except (OSError, ValueError) as error:
        answer = _status("infeasible", str(error))
    text = _json(answer)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    print(_json({"timings": answer.timings}), file=sys.stderr)
    return 0 if answer.get("schema") == "seat-allocation/2" else 2
