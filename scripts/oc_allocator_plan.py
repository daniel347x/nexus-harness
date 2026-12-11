"""The /2 allocator's two-stage HiGHS plan, separate from the legacy /1 solver.

The recorded problem is the only source of language, permissions, role mapping,
prices and periods. A continuous plan across resets allocates period-zero room;
a whole-line, single-support-seat look fits inside that room. Both stages must
prove limits, buckets before extras, V0 and expiry in the continuous plan.
The whole line step may use a one percent MIP gap or a feasible deadline
incumbent, explicitly labelled best_found with its bound and actual gap.
An unfinished required continuous-plan criterion always returns a status.

Fully proved answers use one thread and canonical column order. Best-found
ties are labelled; byte repetition for them requires a receipt. Wall times live in the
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
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from engine.alloc.models import (
    Cap, ConstraintRef, ConstraintRefKind, Lookback, VariableRef, VariableRefKind,
    cap_limit_amount, parse_cap,
)


INF = float("inf")
FEASIBILITY_TOL = 1e-7
VALUE_TOL = 1e-9
DEFAULT_METHOD = "two-stage"
DEFAULT_EXTRAS_ORDER = "value"
TIE_SECONDS = 10.0
WHOLE_LINE_MIP_GAP = .01
# Calibrated from the frozen open-care references at 5e6226dc: 424 / 465 s
# for about 600K plan-plus-look columns. The ten-minute line is about 750K
# flow columns, not a restriction on programs, seats, roles or windows.
EXACT_SECONDS_PER_FLOW_COLUMN = .0008
# The window rows that can explain this look's line or wait, as closed kinds — never a debug label.
_DATED_WINDOW_BINDING_KINDS = frozenset((
    ConstraintRefKind.BUCKET_MEAN, ConstraintRefKind.PACED_MEAN, ConstraintRefKind.DATED_MEAN_LIMIT,
    ConstraintRefKind.ROLLING_MEAN, ConstraintRefKind.FIRST_USE_MEAN, ConstraintRefKind.ROLLING_P90,
    ConstraintRefKind.FIRST_USE_P90,
))


class PlanAnswer(dict):
    """Canonical answer with noncanonical timings and an explicit form descriptor."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = {}
        self.formulation = "exact"


class _SolveTimeout(Exception):
    """The caller's deadline also bounds Python construction, not only HiGHS."""

    def __init__(self, detail, shape=None, *, model=None):
        super().__init__(detail)
        self.shape = shape or {}
        self.model = model


def _check_time(deadline, where, model=None):
    if time.perf_counter() >= deadline:
        shape = ({"columns": len(model.lower), "rows": len(model.rows), "periods": len(model.periods)}
                 if model is not None else {})
        raise _SolveTimeout(f"Time limit while {where}", shape, model=model)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _add(target, source, factor=1.0):
    for key, value in source.items():
        target[key] = target.get(key, 0.0) + factor * value


def _dot(terms, values):
    return math.fsum(coef * values[col] for col, coef in terms.items())


def _row_scale(terms):
    return max(1.0, max((abs(value) for value in terms.values()), default=0.0))


def _json(value):
    """Canonical JSON text for signatures, output and the problem's deterministic key order.

    A typed ``Cap``/``Lookback`` renders as its plain mapping form (``parse_cap`` accepts that
    form back), and a typed tuple dictionary key is tagged so the round-trip restores it.
    """
    return json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


_TUPLE_KEY = "\u0000tuple\u0000"


def _json_key(key):
    if isinstance(key, str):
        return key
    if isinstance(key, tuple):
        return _TUPLE_KEY + json.dumps(list(key), ensure_ascii=False, separators=(",", ":"))
    return str(key)


def _jsonable(value):
    if isinstance(value, dict):
        return {_json_key(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Cap):
        return {"kind": value.kind, "value": value.value, "unit": value.unit}
    if isinstance(value, Lookback):
        return {"duration_seconds": value.duration_seconds}
    return value


def _restore_keys(value):
    if isinstance(value, dict):
        restored = {}
        for key, item in value.items():
            if isinstance(key, str) and key.startswith(_TUPLE_KEY):
                key = tuple(json.loads(key[len(_TUPLE_KEY):]))
            restored[key] = _restore_keys(item)
        return restored
    return [_restore_keys(item) for item in value] if isinstance(value, list) else value


def _loads(text):
    """Parse canonical text, restoring a tagged tuple key to its typed ``(seat, ladder)`` form."""
    return _restore_keys(json.loads(text))


def _clean(value):
    result = round(float(value), 10)
    return 0.0 if abs(result) < 5e-11 else result


def _family(seat):
    from oc_allocator import model_family
    return model_family(seat.partition("@")[0])


def _dated(window):
    from allocator_windows import has_paced_line
    return has_paced_line(window)


def _bucket(window):
    return _dated(window) and window.get("scope", "account") == "account"


def _pin_is_forced(problem, program):
    """Only limits on the actual current or pinned work can lift Dan's pin."""
    from oc_allocator_loop import forced_accounts
    from oc_allocator_price import window_stale
    windows = [w for w in problem["windows"] if not window_stale(w, problem["now"])]
    return bool(forced_accounts(program, windows) or
                program.get("pinned_allocation") and forced_accounts(
                    {**program, "current": program["pinned_allocation"]}, windows))


def _segment(window, at, now):
    """The allowance containing at; a stale reading supplies no dated allowance."""
    from oc_allocator_price import window_stale
    if window_stale(window, now):
        return now, None, True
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


def _reset_cuts(problem, window, start, end):
    """Actual dated resets inside a profile, even when no plan cut remains."""
    if not _dated(window):
        return []
    _, reset, _ = _segment(window, start, problem["now"])
    width = window.get("seconds")
    cuts = []
    while reset is not None and start < reset < end:
        cuts.append(reset)
        if not _number(width) or width <= 0:
            break
        reset += width
    return cuts


# @beacon[
#   id=oc-allocator-plan@coalesced_periods,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Merges nearby future plan cuts while preserving the first acted endpoint and every cash day; actual resets remain independent native allowance checkpoints.,
# ]
def _coalesced_periods(problem):
    """Remove sub-quarter-hour future cuts, never move an acted or cash edge."""
    periods = problem["periods"]
    start, end = periods[0]["start"], periods[-1]["end"]
    protected = {start, periods[0]["end"], end}
    for window in problem["windows"]:
        if window.get("kind") == "cash_day":
            protected.update(_reset_cuts(problem, window, start, end))
    cuts = sorted({start, end, *(p["end"] for p in periods), *protected})
    kept = [start]
    for cut in cuts[1:]:
        if cut - kept[-1] >= 900 or kept[-1] in protected and cut in protected:
            kept.append(cut)
        elif cut in protected:
            kept[-1] = cut
    return [{"start": a, "end": b} for a, b in zip(kept, kept[1:])]


def _paced_at(problem, window, at):
    """Project the adapter's original cumulative array onto an actual endpoint."""
    previous_at, previous_room = problem["now"], 0.0
    for period, amount in zip(problem["periods"], window.get("paced_room", [])):
        end = period["end"]
        if at <= end:
            if not _number(amount) or not _number(previous_room):
                return None
            fraction = (at - previous_at) / (end - previous_at)
            return previous_room + fraction * (amount - previous_room)
        previous_at, previous_room = end, amount
    return None


def _room(problem, window, start, end, period):
    """Read pace at the actual endpoint, localized at each allowance reset."""
    from oc_allocator_price import window_stale
    now = problem["now"]
    begin, reset, initial = _segment(window, start, now)
    if (window_stale(window, now) or not _dated(window) or reset is None or
            not _number(window.get("limit")) or not _number(window.get("used"))):
        return None, 0.0, begin, initial
    cfg = problem["language"]["defaults"]
    used = window["used"] if initial else 0.0
    reserve = float(window.get("reserve_per_day") or 0) * (reset - begin) / 86400
    available = max(0.0, cfg["aim"] * window["limit"] - used - reserve)
    pace = available / ((reset - begin) / 3600)
    # G1's paced_room is cumulative across resets. Use it when present, without
    # allowing a previous allowance's spend or credit into the fresh one.
    end = min(end, reset)
    supplied = _paced_at(problem, window, end) if initial else None
    if supplied is not None:
        amount = supplied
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


def _seat_account(key):
    """One published seat-hours key: a typed ``(seat, account)`` pair, or the legacy ``seat|account`` text."""
    if isinstance(key, tuple):
        return str(key[0]), str(key[1]) if len(key) > 1 else ""
    seat, _, account = str(key).rpartition("|")
    return seat, account


def _typed_prices(prices, seat, ladder):
    """One seat's priced windows: the typed ``(seat, ladder)`` key first, then the pre-P5 text key."""
    return prices.get((seat, ladder)) or prices.get(f"{seat}|{ladder}") or {}


def _routes(problem, program, block):
    """Expand route accounts while keeping prices native to each real window."""
    from oc_allocator import RULES
    from oc_allocator_price import window_scope_matches
    result = []
    for order, seat in enumerate(block.get("seats", [])):
        family = _family(seat["seat"])
        if program.get("company_facing") and family in RULES["no_chinese"]:
            continue
        cells = _typed_prices(program.get("prices", {}), seat["seat"], block["ladder"])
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
                    if w["account"] != account or not window_scope_matches(w, seat["seat"]):
                        continue
                    cell = cells.get(w["id"])
                    if cell is None or not _number(cell.get("mean")):
                        unknown.append(w["id"])
                    else:
                        mean = cell["mean"]
                        p90 = cell.get("p90")
                        prices[w["id"]] = (mean, p90 if _number(p90) else mean)
                routes.append({"account": account, "pool": pool, "seat": seat["seat"],
                               "agent": route.get("agent") or seat.get("agent"),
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
    """Prefer only current dated subscription room, never an old meter."""
    from oc_allocator_price import window_stale
    deadlines = []
    for window in problem["windows"]:
        if (window["account"] != route["account"] or not _dated(window) or
                window.get("kind") == "cash_day" or window["id"] not in route["prices"] or
                window_stale(window, problem["now"])):
            continue
        _, reset, _ = _segment(window, start, problem["now"])
        if reset is not None and _number(window.get("limit")) and (
                start > problem["now"] or not _number(window.get("used")) or window["used"] < window["limit"]):
            deadlines.append((reset - problem["now"]) / 3600)
    return min(deadlines, default=INF)


def _expiry_weight(problem, route, start, end):
    """Integrate the existing expiry weight on each side of every real reset."""
    cuts = {start, end}
    for window in problem["windows"]:
        if window["id"] in route["prices"] and window.get("kind") != "cash_day":
            cuts.update(_reset_cuts(problem, window, start, end))
    result = 0.0
    cuts = sorted(cuts)
    for a, b in zip(cuts, cuts[1:]):
        expiry = _expiry(problem, route, a)
        if expiry < INF:
            result += (b - a) / (end - start) / (1 + expiry / 24)
    return result


def _availability(problem, program, route, start, end, period, needed_hours):
    """Solo room from current route-local readings; stale limits only warn."""
    from oc_allocator_loop import rolling_peak, ChatGPTFleet
    from oc_allocator_price import window_stale
    rule = program.get("rule", {})
    cfg = problem["language"]["defaults"]
    releases = []
    fleet = ChatGPTFleet(problem)
    forced_hard = start <= problem["now"] and route["account"] in rule.get("hard", [])
    forced_watch = start <= problem["now"] and route["account"] in rule.get("watch", [])
    def blocked(window):
        _, reset, _ = _segment(window, start, problem["now"])
        if reset is None:
            reset = window.get("resets_at")
        if not _number(reset) or reset <= start:
            width = window.get("seconds")
            reset = start + width if _number(width) and width > 0 and not window.get("opens_at_first_use") else None
        releases.append(reset)
    for window in problem["windows"]:
        if window["account"] != route["account"] or window_stale(window, problem["now"]):
            continue
        cell = route["prices"].get(window["id"])
        relevant = cell is not None or window["id"] in route["unknown"]
        if not relevant:
            continue
        if start <= problem["now"] and window["id"] in rule.get("hard_windows", []) + rule.get("watch_windows", []):
            blocked(window)
            continue
        readable = _number(window.get("used")) and _number(window.get("limit"))
        if readable and start <= problem["now"]:
            if (forced_watch or relevant) and not _dated(window) and window["used"] >= cfg["window_watch"] * window["limit"]:
                blocked(window)
                continue
            if forced_hard and (window["used"] + float(window.get("in_flight_p90") or 0) +
                                float(window.get("committed_p90") or 0) > cfg["hard_cap"] * window["limit"]):
                blocked(window)
                continue
        if cell is None or cell[0] <= 0:
            continue                 # Unknown native cost never invents a refusal.
        mean, p90 = cell
        required = mean * needed_hours
        room, pace, _, initial = _room(problem, window, start, end, period)
        if fleet.applies(window):
            profiles = {window["id"]: [{"start": start, "end": end, "mean": required}]}
            if not fleet.check(profiles, program)["fits"]:
                blocked(window)
                continue
            _, reset, initial = _segment(window, start, problem["now"])
            physical = cfg["aim"] * window["limit"] - (window["used"] if initial else 0)
            physical -= window.get("reserve_per_day", 0) * ((reset or end) - start) / 86400
            if (p90 if period == 0 else mean) * needed_hours > max(0, physical) + VALUE_TOL:
                blocked(window)
                continue
        elif room is not None:
            allowance = room
            if _bucket(window):
                credit = program.get("credit_hours", {}).get(window["id"], 0) if initial else 0
                credit = min(cfg["credit_hours"], max(-cfg["credit_hours"], credit))
                allowance = program["share"] * (room + credit * pace)
            if required > max(0.0, allowance) + VALUE_TOL:
                blocked(window)
                continue
        if start <= problem["now"] and _number(window.get("used")) and _number(window.get("limit")):
            if not _dated(window) and window.get("seconds") and not window.get("opens_at_first_use"):
                if rolling_peak(window, required, start, end) > window["limit"]:
                    blocked(window)
            elif (window["used"] + float(window.get("in_flight_p90") or 0) + p90 * needed_hours >
                  cfg["hard_cap"] * window["limit"]):
                blocked(window)
    if not releases:
        return (False, None) if forced_hard or forced_watch else (True, start)
    return False, max(releases) if all(at is not None for at in releases) else None


def _unknown_admitted(problem, program, choices, start, end, period, *, needed_hours=None):
    """Null work keeps §6.9.4's wait-for-a-better-tier admission.

    A lower tier cannot create extra value merely by inventing work that never
    displaces preferred work. If a currently blocked higher tier returns within
    the class's exact break-even, admit the wait instead. No finite backlog is
    substituted for null.
    """
    if program.get("backlog_line_hours") is not None:
        return choices
    if ((program.get("pinned_until") or 0) > start and program.get("pinned_allocation") and
            not _pin_is_forced(problem, program)):
        return choices
    tau = program["patience_hours"]
    if needed_hours is None:
        needed_hours = (end - start) / 3600 * program.get("rule", {}).get("lines", program["max_lines"])
    result = []
    for seat in choices:
        wait = False
        for higher in choices:
            if higher["q"] <= seat["q"]:
                continue
            availability = [_availability(problem, program, route, start, end, period, needed_hours)
                            for route in higher["routes"]]
            if any(available for available, _ in availability):
                continue
            releases = [release for _, release in availability if release is not None]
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
    resource: bool = False


@dataclass
class _Risk:
    """A native-unit correlated p90 bound with affine uncertainty atoms."""
    mean: dict
    atoms: dict
    upper: float
    name: str
    bucket: tuple | None = None


@dataclass(frozen=True)
class _PlanVarRef(VariableRef):
    """One closed variable reference plus the program index the plan binds it under."""

    program_index: int | None = None


@dataclass(frozen=True)
class _PlanConstraintRef(ConstraintRef):
    """One closed constraint reference plus its program and binding-period coordinates.

    ``period_end`` is the instant the row judges (the window checkpoint for dated rows, the
    look's opening for an acted hard wall), so the binding-window scan never reads a label.
    """

    program_index: int | None = None
    period_end: float | None = None


def _wref(kind, window, at, *, program_index=None):
    """One window-scoped constraint reference bound to the checkpoint it judges."""
    return _PlanConstraintRef(kind, window=window["id"], program_index=program_index, period_end=at)


@dataclass
class _Model:
    problem: dict
    periods: list
    relaxed: bool
    whole_line_step: bool = False
    lower: list = field(default_factory=list)
    upper: list = field(default_factory=list)
    integer: list = field(default_factory=list)
    names: list = field(default_factory=list)
    var_refs: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    row_refs: list = field(default_factory=list)
    risks: list = field(default_factory=list)
    risk_refs: list = field(default_factory=list)
    flows: list = field(default_factory=list)
    flow_groups: dict = field(default_factory=dict)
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
    route_group: dict = field(default_factory=dict)
    group_routes: dict = field(default_factory=dict)
    deviations: dict = field(default_factory=dict)
    canonical_origins: set | None = None
    standing_slots: dict = field(default_factory=dict)
    standing_logins: set = field(default_factory=set)
    cell_value: dict = field(default_factory=dict)
    cell_lesser: dict = field(default_factory=dict)
    quality_state_cap: int = 48
    capped_cells: dict = field(default_factory=dict)
    cap_penalties: dict = field(default_factory=dict)

    def var(self, upper, name, integral=False, *, ref=None):
        col = len(self.lower)
        self.lower.append(0.0)
        self.upper.append(float(upper))
        self.integer.append(bool(integral and not self.relaxed))
        self.names.append(name)
        self.var_refs.append(ref if isinstance(ref, VariableRef) else
                             _PlanVarRef(VariableRefKind.WORK, name=str(name)))
        return col

    def row(self, lower, upper, terms, name, bucket=None, *, resource=False, ref=None):
        terms = {col: value for col, value in terms.items() if abs(value) > 1e-14}
        self.rows.append(_Row(lower, upper, terms, name, bucket, resource))
        self.row_refs.append(ref if isinstance(ref, ConstraintRef) else
                             _PlanConstraintRef(ConstraintRefKind.WORK_CAPACITY, name=str(name)))

    def risk(self, mean, atoms, upper, name, bucket=None, *, ref=None):
        constraint = ref if isinstance(ref, ConstraintRef) else _PlanConstraintRef(
            ConstraintRefKind.HARD_P90, name=str(name))
        self.row(-INF, upper, mean, name + " mean relaxation", bucket, resource=True, ref=constraint)
        if atoms:
            self.risks.append(_Risk(mean, atoms, upper, name, bucket))
            self.risk_refs.append(constraint)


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

    def __init__(self, model, deadline=INF):
        import highspy
        import numpy as np
        self.highspy, self.np, self.model = highspy, np, model
        self.deadline = deadline
        _check_time(deadline, "initializing HiGHS", model)
        highspy.Highs.resetGlobalScheduler(True)
        self.h = highspy._core._Highs()
        for key, value in (("output_flag", False), ("threads", 1),
                           ("random_seed", int(model.problem.get("seed", 1))),
                           ("mip_rel_gap", WHOLE_LINE_MIP_GAP if model.whole_line_step else 1e-7),
                           ("mip_abs_gap", VALUE_TOL),
                           ("primal_feasibility_tolerance", 1e-7),
                           ("dual_feasibility_tolerance", 1e-7),
                           ("mip_feasibility_tolerance", 1e-7)):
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
            _check_time(self.deadline, "building the native matrix", self.model)
            scale = _row_scale(row.terms)
            indices.extend(row.terms)
            coefficients.extend(value / scale for value in row.terms.values())
            lower.append(row.lower / scale)
            upper.append(row.upper / scale)
            starts.append(len(indices))
        np = self.np
        _check_time(self.deadline, "loading the native matrix", self.model)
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
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return None, False, "Time limit", None
        overall = self.deadline
        self.deadline = deadline
        try:
            self.sync()
        except _SolveTimeout:
            return None, False, "Time limit while updating the native matrix", None
        finally:
            self.deadline = overall
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return None, False, "Time limit while updating the native matrix", None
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
    if program.get("preview_only"):
        return 0  # Its own illustration is greedy; no proposed work enters this model.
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
    if program.get("hold_lines") is not None:
        return min(program["max_lines"], program["hold_lines"])
    return program["max_lines"]


def _route_allowed(problem, program, route, seat, start, index, *, primary=False):
    """Filter current native limits and explicit model availability; stale facts stay open."""
    from allocator_windows import model_available
    from oc_allocator_price import window_stale
    if program.get("preview_only"):
        return False
    if index:
        return True
    rule = program.get("rule", {})
    if route["account"] in rule.get("hard", []):
        return False
    for window in problem["windows"]:
        if window_stale(window, problem["now"]):
            continue
        if window["account"] == route["account"] and not model_available(window, seat, now=problem["now"]):
            return False
        if window["id"] not in route["prices"] and window["id"] not in route["unknown"]:
            continue
        if window["id"] in rule.get("hard_windows", []) + rule.get("watch_windows", []):
            return False
        if not _dated(window):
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


def _incumbent_seats(program, block, name):
    """Current and undo-pinned choices must survive any exact reduction."""
    old = set()
    for current in (program.get("current") or {}, program.get("pinned_allocation") or {}):
        prior = ((current.get("role_seats") or {}).get(name.removeprefix("role:")) if block["override"] else
                 (current.get("seats") or {}).get(block["ladder"]))
        prior = prior if isinstance(prior, list) else [prior] if prior else []
        old.update(row["seat"] for row in prior)
    return old


def _prune_seats(program, blocks, name, seats, *, free, primary, deciding):
    """Exact R2 dominance: no cheaper later rung erases Dan's earlier choice."""
    old = _incumbent_seats(program, blocks[name], name)
    def family(seat):
        return seat["family"] if primary or blocks[name]["ladder"] in deciding else "*"
    def speed(seat):
        value = program.get("speed", {}).get(seat["seat"], 1.0) if primary else 1.0
        value = value.get("value", 1.0) if isinstance(value, dict) else value
        return value if _number(value) and value > 0 else 1.0
    if free:
        best = {}
        for seat in seats:
            key = family(seat)
            if key not in best or seat["q"] > best[key]["q"]:
                best[key] = seat
        return [seat for seat in seats if seat in best.values() or seat["seat"] in old]
    def profile(seat):
        return ({(route["account"], wid): value for route in seat["routes"] for wid, value in route["prices"].items()},
                {route["account"] for route in seat["routes"]},
                {wid for route in seat["routes"] for wid in route["unknown"]})
    profiles = {id(seat): profile(seat) for seat in seats}
    result = []
    for b in seats:
        if b["seat"] in old:
            result.append(b)
            continue
        costs_b, accounts_b, unknown_b = profiles[id(b)]
        dominated = False
        for a in seats:
            if a is b or family(a) != family(b):
                continue
            costs_a, accounts_a, unknown_a = profiles[id(a)]
            if accounts_a != accounts_b or unknown_a != unknown_b or costs_a.keys() != costs_b.keys():
                continue
            if a["q"] < b["q"] or speed(a) < speed(b):
                continue
            if any(costs_a[key][0] > costs_b[key][0] or costs_a[key][1] > costs_b[key][1] for key in costs_b):
                continue
            if a["q"] > b["q"] or speed(a) > speed(b) or a["order"] < b["order"]:
                dominated = True
                break
        if not dominated:
            result.append(b)
    return result


def _admitted(problem, program, blocks, choices, option, start, end, index, *, prune=True, first_limit=None):
    """Keep the existing per-role admission and R2 reductions before either form."""
    primary = [name for name, block in blocks.items() if block["ladder"] == "implementers"]
    if len(primary) != 1:
        return None
    primary = primary[0]
    active = list(blocks)
    deciding = program.get("rules", problem.get("rules", {})).get("deciding_ladders", [])
    allowed = {}
    for name in active:
        block = blocks[name]
        lines = first_limit if index == 0 and first_limit is not None else _period_limit(
            problem, program, start, end, index)
        need = (end - start) / 3600 * (
            lines if name == primary else block["fraction"] * (
                option.get("eta", {}).get(block["ladder"], 0) * lines +
                program.get("overhead_seat_hours_per_hour", {}).get(block["ladder"], 0)))
        permitted = _unknown_admitted(problem, program, choices[name], start, end, index, needed_hours=need)
        permitted = [{**seat, "routes": [r for r in seat["routes"] if
                      _route_allowed(problem, program, r, seat["seat"], start, index,
                                     primary=name == primary)]} for seat in permitted]
        allowed[name] = [seat for seat in permitted if seat["routes"]]
        free = (name != primary and option.get("eta", {}).get(blocks[name]["ladder"], 0) == 0 and
                program.get("overhead_seat_hours_per_hour", {}).get(blocks[name]["ladder"], 0) == 0)
        if prune:
            allowed[name] = _prune_seats(program, blocks, name, allowed[name], free=free,
                                        primary=name == primary, deciding=deciding)
        elif free:
            # The pre-R2 model already coalesced exact-equivalent free choices.
            # Disabling R2 retains that representation, not an artificial
            # multiplication of identical Q/resource columns. Incumbents stay.
            old = _incumbent_seats(program, blocks[name], name)
            equivalent = {}
            for seat in allowed[name]:
                key = (seat["q"], seat["family"], seat["seat"] if seat["seat"] in old else False)
                equivalent.setdefault(key, seat)
            allowed[name] = list(equivalent.values())
    return allowed, primary, deciding


def _quality_factor(blocks, name, seat):
    # Equal role overrides recover the unsplit ladder's exposure factor.
    return (1 - blocks[name].get("exposure", 1.0) * (1 - seat["q"])) ** blocks[name]["fraction"]


def _casts(problem, program, blocks, choices, option, start, end, index, *, prune=True, deadline=INF, model=None,
           first_limit=None):
    """Whole-team reference form, kept internally for exactness comparisons."""
    info = _admitted(problem, program, blocks, choices, option, start, end, index,
                     prune=prune, first_limit=first_limit)
    if info is None:
        return []
    allowed, primary, deciding = info
    active = list(blocks)
    casts = []
    for members in itertools.product(*(allowed[name] for name in active)):
        _check_time(deadline, "enumerating complete casts", model)
        assignment = dict(zip(active, members))
        maker = assignment[primary]["family"]
        if any(blocks[name]["ladder"] in deciding and seat["family"] == maker
               for name, seat in assignment.items() if name != primary):
            continue
        quality = option["q"] * assignment[primary]["q"]
        for name, seat in assignment.items():
            if name != primary:
                quality *= _quality_factor(blocks, name, seat)
        speed = program.get("speed", {}).get(assignment[primary]["seat"], 1.0)
        speed = speed.get("value", 1.0) if isinstance(speed, dict) else speed
        speed = speed if _number(speed) and speed > 0 else 1.0
        casts.append((assignment, quality, speed, primary))
    return casts


def _network_classes(program, blocks, allowed, primary_block, deciding, option, *, deadline=INF, model=None):
    """The shared implementer classes used by construction and its size forecast."""
    classes = {}
    for maker in allowed[primary_block]:
        _check_time(deadline, "building quality-product networks", model)
        speed = program.get("speed", {}).get(maker["seat"], 1.0)
        speed = speed.get("value", 1.0) if isinstance(speed, dict) else speed
        speed = speed if _number(speed) and speed > 0 else 1.0
        if speed * option.get("accepted_per_line_hour", 1.0) <= 0:
            continue
        compatible = {name: [seat for seat in allowed[name] if blocks[name]["ladder"] not in deciding or
                             seat["family"] != maker["family"]] for name in blocks if name != primary_block}
        if any(not seats for seats in compatible.values()):
            continue
        key = (maker["family"], speed, maker.get("tier"), maker["q"])
        classes.setdefault(key, []).append((maker, compatible))
    return classes


# @beacon[
#   id=oc-allocator-plan@quality_budget,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Forecasts exact network flow columns against the configured look budget; the quality-state cap is selected only past the measured budget line and never changes permissions or limits.,
# ]
def _quality_budget(problem, state_cap, seconds, *, prune_seats=True, deadline=INF):
    """Choose exact unless its calibrated flow-column forecast exceeds the look budget.

    Count the same class sources, quality arcs and tier seat splits as _arcflow,
    without allocating a model or enumerating teams. Ordinary within-cap menus
    take a cheap exact fast path. A partial count already beyond the line is
    sufficient: it is a lower bound on size, not a claimed runtime certificate.
    This is a measured size heuristic, not a wall-clock guarantee.
    """
    periods = _coalesced_periods(problem)
    possible = False
    for program in problem["programs"]:
        if not any(_period_limit(problem, program, p["start"], p["end"], t)
                   for t, p in enumerate(periods)):
            continue
        products = {()}
        for name, block in _blocks(program).items():
            if block["ladder"] == "implementers":
                continue
            factors = {_quality_factor({name: block}, name, seat) for seat in block.get("seats", [])}
            products = {tuple(sorted((*product, factor))) if factor != 1 else product
                        for product in products for factor in factors}
            if len(products) > state_cap:
                possible = True
                break
        if possible:
            break
    result = {"use_cap": False, "flow_columns": 0, "estimated_exact_seconds": 0.0,
              "count_is_lower_bound": False, "seconds_per_flow_column": EXACT_SECONDS_PER_FLOW_COLUMN,
              "budget_seconds": seconds}
    if not possible:
        return result
    preferred = problem["language"]["tiers"]["preferred"]["q"]
    counted = 0
    for stage_periods in (periods, problem["periods"][:1]):
        for program in problem["programs"]:
            _check_time(deadline, "forecasting exact network size")
            blocks = _blocks(program)
            choices = {name: _routes(problem, program, block) for name, block in blocks.items()}
            options = _options(program)
            for t, period in enumerate(stage_periods):
                start, end = period["start"], period["end"]
                limit = _period_limit(problem, program, start, end, t)
                if not limit:
                    continue
                for option in options:
                    info = _admitted(problem, program, blocks, choices, option, start, end, t,
                                     prune=prune_seats, first_limit=limit)
                    if info is None:
                        continue
                    allowed, primary, deciding = info
                    classes = _network_classes(program, blocks, allowed, primary, deciding, option,
                                               deadline=deadline)
                    for members in classes.values():
                        maker, compatible = members[0]
                        states = {((), maker["q"] < preferred)}
                        counted += len(members)
                        layers = []
                        for name, seats in compatible.items():
                            tiers = {}
                            for seat in seats:
                                tier = (_quality_factor(blocks, name, seat), seat["q"] < preferred)
                                tiers.setdefault(tier, 0)
                                tiers[tier] += 1
                            layers.append((name, tiers))
                        layers.sort(key=lambda layer: (len(layer[1]) > 1,
                                                       min(key[0] for key in layer[1]), layer[0]))
                        for _, tiers in layers:
                            if len(tiers) > 1:
                                counted += len(states) * len(tiers)
                            counted += sum(count for count in tiers.values() if count > 1)
                            states = {(tuple(sorted((*product, factor))) if factor != 1 else product,
                                       was_lesser or is_lesser)
                                      for product, was_lesser in states for factor, is_lesser in tiers}
                            if counted * EXACT_SECONDS_PER_FLOW_COLUMN > seconds:
                                result.update(use_cap=True, flow_columns=counted,
                                              estimated_exact_seconds=counted * EXACT_SECONDS_PER_FLOW_COLUMN,
                                              count_is_lower_bound=True)
                                return result
    result.update(flow_columns=counted, estimated_exact_seconds=counted * EXACT_SECONDS_PER_FLOW_COLUMN,
                  use_cap=counted * EXACT_SECONDS_PER_FLOW_COLUMN > seconds)
    return result


# @beacon[
#   id=oc-allocator-plan@arcflow,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Builds product networks shared by implementer class with a deterministic first-order tail beyond the quality-state cap; tier splits and the complete lesser-role union remain intact, and every column and row carries its closed variable or constraint reference.,
# ]
def _arcflow(model, program, blocks, choices, option, start, end, t, i, limit, capacity, backlog,
             weight, discount, all_work, by_audit, by_primary, by_support, groups, *, prune, deadline):
    """Keep exact product states up to the cap, then a conservative first-order tail.

    Each implementer class has one source, one layer per support role and a
    state for the quality product so far. Seats in one tier split that tier's
    flow. Every existing row sees only role-seat marginals, and value sees only
    the terminal product. Below the cap, flows and mixtures of whole teams
    project to the same rows and objectives. A state also remembers whether any
    role is lesser, including zero-exposure roles, for the efficient set's union.

    A sorted multiset of factors keys each product: multiplication order never
    creates duplicate states without rounding. Keep the existing layer order:
    single-tier roles, then the largest exposed losses, then name order. Once
    another layer would exceed the quality-state cap, its remaining roles are
    first-order losses at the best remaining team. This keeps consequential
    interactions exact first; it is not an optimal subset search. A separate
    two-state tail preserves the lesser-role union without multiplying quality
    states. Networks share implementers with equal family, speed, tier and q.
    """
    problem, level = model.problem, option["audit_level"]
    info = _admitted(problem, program, blocks, choices, option, start, end, t,
                     prune=prune, first_limit=limit)
    model.casts[i, t, level] = 0
    if info is None:
        return
    allowed, primary_block, deciding = info
    overheads = program.get("overhead_seat_hours_per_hour", {})
    cell = model.cell_value.setdefault((i, t), {})
    lesser = model.cell_lesser.setdefault((i, t), {})
    extra = model.group_routes.setdefault((i, t), [])
    preferred = problem["language"]["tiers"]["preferred"]["q"]
    classes = _network_classes(program, blocks, allowed, primary_block, deciding, option,
                               deadline=deadline, model=model)
    for (_, speed, _, _), members in classes.items():
        maker, compatible = members[0]
        accepted = speed * option.get("accepted_per_line_hour", 1.0)
        upper = min(capacity, backlog / accepted) if _number(backlog) else capacity
        tag = f"{i}|{t}|{level}|{maker['seat']}"

        def demand(name, seat, terms, *, primary=False):
            block = blocks[name]
            ratio = 1 if primary else option.get("eta", {}).get(block["ladder"], 0) * block["fraction"]
            overhead = overheads.get(block["ladder"], 0)
            if t and not primary:
                ratio += overhead * block["fraction"] / max(1, limit)
            if not t and not primary:
                _add(by_support.setdefault((name, seat["seat"]), {}), terms)
            if ratio or overhead:
                key = (level, name, seat["seat"], accepted)
                group = groups.setdefault(key, {"seat": seat, "block": name, "ratio": ratio,
                                                "demand": {}, "accepted": accepted})
                _add(group["demand"], terms)

        def split(name, seats, inflow):
            if len(seats) == 1:
                demand(name, seats[0], inflow)
                return
            balance = {col: -coef for col, coef in inflow.items()}
            for seat in seats:
                col = model.var(upper, f"seat flow|{tag}|{name}|{seat['seat']}|{len(extra)}",
                                ref=_PlanVarRef(VariableRefKind.ROUTE_FLOW, role=name, program_index=i))
                extra.append(col)
                balance[col] = 1.0
                demand(name, seat, {col: 1.0})
            model.row(0, 0, balance, f"seat split|{tag}|{name}|{len(extra)}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ROUTE_BALANCE, name=name, program_index=i))

        source = {}
        for member, _ in members:
            col = model.var(upper, f"work|{i}|{t}|{level}|{member['seat']}",
                            ref=_PlanVarRef(VariableRefKind.WORK, role=primary_block, program_index=i))
            all_work[col] = 1
            by_audit.setdefault(level, {})[col] = 1
            by_primary.setdefault(member["seat"], {})[col] = 1
            model.work[i][col] = accepted
            model.speed[col] = weight * speed * accepted
            flow = {"program": i, "period": t, "audit": level, "column": col,
                    "accepted": accepted, "assignment": {primary_block: member}}
            model.flows.append(flow)
            model.flow_groups.setdefault((i, t), []).append(flow)
            demand(primary_block, member, {col: 1.0}, primary=True)
            source[col] = 1.0
        layers, implied = [], 1
        for name, seats in compatible.items():
            tiers = {}
            for seat in seats:
                factor = _quality_factor(blocks, name, seat)
                tiers.setdefault((factor, seat["q"] < preferred), []).append(seat)
            layers.append((name, tiers))
            implied *= len(seats)
        model.casts[i, t, level] += implied * len(members)
        scale = weight * discount * accepted * option["q"] * maker["q"]
        states = {((), maker["q"] < preferred): dict(source)}
        # Single-tier roles add no branching. Earlier large losses merge common
        # products sooner, exactly as in the study's network.
        layers.sort(key=lambda layer: (len(layer[1]) > 1, min(key[0] for key in layer[1]), layer[0]))
        capped = []
        for position, (name, tiers) in enumerate(layers):
            _check_time(deadline, "building a quality-product layer", model)
            if len(tiers) > 1:
                projected = {tuple(sorted((*factors, factor))) if factor != 1 else factors
                             for factors, _ in states for factor, _ in tiers}
                if len(projected) > model.quality_state_cap:
                    capped = layers[position:]
                    break
            following = {}
            if len(tiers) == 1:
                (factor, is_lesser), seats = next(iter(tiers.items()))
                split(name, seats, dict(source))
                for (factors, had_lesser), terms in states.items():
                    product = tuple(sorted((*factors, factor))) if factor != 1 else factors
                    _add(following.setdefault((product, had_lesser or is_lesser), {}), terms)
            else:
                inflow = {tier: {} for tier in tiers}
                for si, ((factors, had_lesser), terms) in enumerate(states.items()):
                    _check_time(deadline, "building quality-product arcs", model)
                    balance = {col: -coef for col, coef in terms.items()}
                    for ti, (factor, is_lesser) in enumerate(tiers):
                        col = model.var(upper, f"arc|{tag}|{name}|{si}|{ti}",
                                        ref=_PlanVarRef(VariableRefKind.WORK, role=name, program_index=i))
                        extra.append(col)
                        balance[col] = 1.0
                        inflow[factor, is_lesser][col] = 1.0
                        product = tuple(sorted((*factors, factor))) if factor != 1 else factors
                        following.setdefault((product, had_lesser or is_lesser), {})[col] = 1.0
                    model.row(0, 0, balance, f"state balance|{tag}|{name}|{si}",
                              ref=_PlanConstraintRef(ConstraintRefKind.ROUTE_BALANCE, name=name, program_index=i))
                for tier, seats in tiers.items():
                    split(name, seats, inflow[tier])
            states = following
        if capped:
            # Only the objective is approximated. The role-seat marginals
            # still feed the same selection, routing, window and p90 rows.
            record = model.capped_cells.setdefault((i, t, level), {
                "ladders": set(), "quality_states": 0})
            record["ladders"].update(name for name, _ in capped)
            record["quality_states"] = max(record["quality_states"], len({factors for factors, _ in states}))
            best_product = math.prod(max(factor for factor, _ in tiers) for _, tiers in capped)
            top = max(math.prod(factors) for factors, _ in states) * best_product
            union = {}
            for (factors, had_lesser), terms in states.items():
                _add(model.primary[i], terms, scale * math.prod(factors) * best_product)
                _add(cell, terms, scale * math.prod(factors) * best_product)
                _add(union.setdefault(had_lesser, {}), terms)
            penalties = model.cap_penalties.setdefault((i, t), {})
            for name, tiers in capped:
                _check_time(deadline, "building a first-order quality layer", model)
                best = max(factor for factor, _ in tiers)
                following, inflow = {}, {tier: {} for tier in tiers}
                for had_lesser, terms in union.items():
                    balance = {col: -coef for col, coef in terms.items()}
                    for ti, (factor, is_lesser) in enumerate(tiers):
                        col = model.var(upper, f"first order|{tag}|{name}|{int(had_lesser)}|{ti}",
                                        ref=_PlanVarRef(VariableRefKind.WORK, role=name, program_index=i))
                        extra.append(col)
                        balance[col] = 1.0
                        inflow[factor, is_lesser][col] = 1.0
                        following.setdefault(had_lesser or is_lesser, {})[col] = 1.0
                        if factor < best:
                            loss = scale * top * (1 - factor / best)
                            model.primary[i][col] = -loss
                            cell[col] = -loss
                            penalties[col] = loss
                    model.row(0, 0, balance, f"first-order balance|{tag}|{name}|{int(had_lesser)}",
                              ref=_PlanConstraintRef(ConstraintRefKind.ROUTE_BALANCE, name=name, program_index=i))
                for tier, seats in tiers.items():
                    split(name, seats, inflow[tier])
                union = following
            _add(lesser, union.get(True, {}), accepted)
            continue
        for (factors, had_lesser), terms in states.items():
            _add(model.primary[i], terms, scale * math.prod(factors))
            _add(cell, terms, scale * math.prod(factors))
            if had_lesser:
                _add(lesser, terms, accepted)


def _charge(model, i, t, block, seat, route, hours):
    """One call can debit many windows, but their native units never mix."""
    identity = (i, t, block, seat["seat"], route["account"])
    _add(model.hours.setdefault(identity, {}), hours)
    dollar_prices = []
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
            dollar_prices.append((window.get("scope", "account") != "account", window["id"], mean))
    if dollar_prices:
        # A cash-day limit and its wallet may both debit the same dollars.
        # They are two constraints, not two purchases. Never sum their prices.
        _add(model.price, hours, -min(dollar_prices)[2])
    for wid in route["unknown"]:
        model.notes.add(f"{wid}: an unmeasured native price is not zero; its measured window watch still applies")


# @beacon[
#   id=oc-allocator-plan@_extras_pairs,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Uses private rule-loop booking trials and the single Extras owner after real bucket offers; previews never claim room and only positive actionable queued use closes an account before causal throttle restoration.,
# ]
def _extras_pairs(problem):
    """Ask G1's single Extras owner after its ordinary bucket offers.

    The small bucket pass uses private booking trials to supply the room and
    starting rows that extras_pools needs. It does not allocate surplus or
    replace either solver objective.
    In particular, merely admitting an account or booking a zero-cost support
    choice is not a queued claim on that account.
    """
    from oc_allocator_loop import FillRoom, cost_accounts, extras_pools, fill_program, program_accounts
    problem = {**problem, "programs": [
        {**p, "can_act": False} if p.get("preview_only") else p for p in problem["programs"]]}
    room, rows, started = FillRoom(problem), [], set()
    for program in sorted(problem["programs"], key=lambda p: (p["queue_place"], p["key"])):
        before = room.clone_for_trial()
        row = fill_program(problem, program, room)
        if row["state"] == "starting":
            used = cost_accounts(program, room) if program.get("can_act", True) else set()
            if not program.get("start") or used & started:
                row = {**row, "state": "waiting", "lines": 0}
                room = before
            else:
                started.update(used)
        rows.append(row)
        if program.get("preview_only"):
            room = before
    available = extras_pools(problem, room, rows)
    return {(i, window["id"]) for i, program in enumerate(problem["programs"])
            if (program.get("state") == "running" and not program.get("preview_only") and not program.get("hard") and
                program.get("hold_lines") is None and not program.get("rule", {}).get("pause") and
                not ((program.get("pinned_until") or 0) > problem["now"]))
            for account in available.keys() & program_accounts(program, problem["windows"])
            for window in available[account] if _bucket(window)}


def _extras_limit(problem, program, index, extras, limit):
    """Release a rule cut only when every causal account earns G1's Extras."""
    from oc_allocator_loop import forbidden_assignments, forced_accounts
    if (program.get("state") != "running" or not limit or
            program.get("hard") or program.get("hold_lines") is not None or
            program.get("rule", {}).get("pause") or
            (program.get("pinned_until") or 0) > problem["now"] or
            forced_accounts(program, problem["windows"]) or
            forbidden_assignments(program, program.get("current") or {})):
        return limit
    accounts = {w["account"] for w in problem["windows"] if (index, w["id"]) in extras}
    current = program.get("current", {}).get("lines", 0)
    cut = set(program.get("rule", {}).get("throttle_accounts", []))
    if limit == current - 1:
        return current if cut and cut <= accounts and current <= program["max_lines"] else limit
    return min(program["max_lines"], limit + 1) if limit >= current and accounts else limit


def _reserve_preview(model, i, program, standing):
    """Keep real standing costs; ChatGPT follows the selector, not its old login."""
    if program.get("state") != "running":
        return
    fixed = model.var(1, f"standing preview|{i}",
                      ref=_PlanVarRef(VariableRefKind.WORK, program_index=i))
    model.lower[fixed] = 1
    for window in model.problem["windows"]:
        if getattr(model, "fleet", None) and model.fleet.enabled and window["pool"] == "chatgpt":
            from oc_allocator_loop import FillRoom
            projected = FillRoom(model.problem, chatgpt_account=window["account"])
            parts = projected.own.get((program["key"], window["id"]), [])
            selector = model.chatgpt_selectors[window["account"]]
            if parts:
                pair = i, window["id"], 0
                model.spend[pair] = {selector: sum(mean for mean, _ in parts)}
                model.atoms[pair] = {(component, "standing"): {selector: (high - mean) / 1.28}
                                     for component, (mean, high) in enumerate(parts) if high > mean}
                model.fleet_preview = True
            continue
        parts = standing.own.get((program["key"], window["id"]), [])
        if not parts:
            continue
        pair = i, window["id"], 0
        model.spend[pair] = {fixed: sum(mean for mean, _ in parts)}
        model.atoms[pair] = {(component, "standing"): {fixed: (high - mean) / 1.28}
                             for component, (mean, high) in enumerate(parts) if high > mean}
    for (key, pool), slots in standing.slots.items():
        if key == program["key"] and slots:
            model.standing_slots.setdefault(pool, {})[fixed] = slots
    for (key, pool), account in standing.account_choices.items():
        if key == program["key"] and pool == "chatgpt" and not model.fleet.enabled:
            model.standing_logins.add(account)


# @beacon[
#   id=oc-allocator-plan@build_model,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Builds the existing priced product networks and seat-change costs; audit inertia and dormant publication belong to the tie pass and extraction without changing protected objectives, and every variable row and risk carries a closed reference beside its write-only human label.,
# ]
def _build_model(problem, *, relaxed, periods=None, first_room=None, prune_seats=True, deadline=INF,
                  _whole_teams=False, quality_state_cap=48):
    """Build the unchanged protected model; tie preferences never enter primary value."""
    from oc_allocator_loop import capped_assignments, FillRoom, ChatGPTFleet
    periods = periods if periods is not None else _coalesced_periods(problem)
    model = _Model(problem, periods, relaxed)
    model.quality_state_cap = quality_state_cap
    model.extras = _extras_pairs(problem)
    cfg = problem["language"]["defaults"]
    now = problem["now"]
    chatgpt = {}
    model.fleet = ChatGPTFleet(problem)
    model.chatgpt_selectors, model.fleet_preview = chatgpt, False
    if model.fleet.enabled:
        for account in model.fleet.accounts:
            chatgpt[account] = model.var(1, f"ChatGPT selector|{account}", True,
                                         ref=_PlanVarRef(VariableRefKind.CHATGPT_SELECTOR, name=account))
            target = problem.get("chatgpt_fleet", {}).get("account")
            if target and account != target:
                model.upper[chatgpt[account]] = 0
    starts = {}
    standing = FillRoom(problem) if any(p.get("preview_only") for p in problem["programs"]) else None
    for i, program in enumerate(problem["programs"]):
        _check_time(deadline, "building a program", model)
        blocks = model.blocks[i] = _blocks(program)
        choices = {name: _routes(problem, program, block) for name, block in blocks.items()}
        options = _options(program)
        model.primary[i], model.work[i] = {}, {}
        if program.get("preview_only"):
            model.lines[i] = model.var(0, f"preview has no proposed lines|{i}",
                                       ref=_PlanVarRef(VariableRefKind.LINES, program_index=i))
            _reserve_preview(model, i, program, standing)
            continue
        backlog = program.get("backlog_line_hours")
        current = (program.get("current") or {}) if program.get("state") == "running" else {}
        duration0 = (periods[0]["end"] - periods[0]["start"]) / 3600
        rule_limit = _period_limit(problem, program, periods[0]["start"], periods[0]["end"], 0)
        limit0 = _extras_limit(problem, program, i, model.extras, rule_limit)
        pinned = bool((program.get("pinned_until") or 0) > now and program.get("pinned_allocation") and
                      not _pin_is_forced(problem, program))
        if pinned:
            current = program["pinned_allocation"]
            limit0 = current.get("lines", 0)
        active = model.var(1 if limit0 else 0, f"active|{i}", True,
                           ref=_PlanVarRef(VariableRefKind.ACTIVE, program_index=i))
        lines = model.lines[i] = model.var(limit0, f"lines|{i}", True,
                                           ref=_PlanVarRef(VariableRefKind.LINES, program_index=i))
        model.row(-INF, 0, {lines: 1, active: -limit0}, f"lines require activity|{i}",
                  ref=_PlanConstraintRef(ConstraintRefKind.LINE_INCREASE, program_index=i))
        model.row(-INF, 0, {active: 1, lines: -1}, f"activity requires a line|{i}",
                  ref=_PlanConstraintRef(ConstraintRefKind.LINE_DECREASE, program_index=i))
        held_lines = program.get("hold_lines")
        if held_lines is not None or pinned:
            fixed = current.get("lines", 0) if pinned else min(limit0, held_lines)
            model.row(0, 0, {lines: 1, active: -fixed}, f"Dan fixes active lines|{i}",
                      ref=_PlanConstraintRef(ConstraintRefKind.LINE_INCREASE, program_index=i))
        # The rule remains the floor for standing work. G1's Extras may give
        # back a withheld line, or offer one more, without fixing the old cut.
        if program.get("state") == "running" and limit0:
            # A closure releases the floor only when it exhausts a required
            # block. An open alternative must not become a voluntary pause.
            exhausted = program.get("rule", {}).get("closed_routes") and any(
                not any(_route_allowed(problem, program, route, seat["seat"], now, 0,
                                       primary=block["ladder"] == "implementers")
                        for seat in choices[name] for route in seat["routes"])
                for name, block in blocks.items())
            minimum = 0 if exhausted or capped_assignments(program, current, problem["windows"]) else min(rule_limit, limit0)
            model.row(minimum, limit0, {lines: 1}, f"rule lines with Extras|{i}",
                      ref=_PlanConstraintRef(ConstraintRefKind.RULE_LINES_FLOOR, program_index=i))
        audit_terms = {}
        for option in options:
            level = option["audit_level"]
            col = model.var(1, f"audit|{i}|{level}", True,
                            ref=_PlanVarRef(VariableRefKind.SEAT_CHOICE, role=level, program_index=i))
            model.audits[i, level] = col
            audit_terms[col] = 1
        if relaxed or len(periods) > 1:
            model.row(1 if options else 0, 1 if options else 0, audit_terms, f"one forecast audit|{i}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK, program_index=i))
        else:
            audit_terms[active] = -1
            model.row(0, 0, audit_terms, f"one active audit|{i}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK, program_index=i))
        primary_selections = {}
        for name, block in blocks.items():
            selected = {}
            for seat in choices[name]:
                for route in seat["routes"]:
                    account = route["account"]
                    if not _route_allowed(problem, program, route, seat["seat"], now, 0,
                                          primary=block["ladder"] == "implementers"):
                        continue
                    upper = limit0 if block["ladder"] == "implementers" else 1
                    col = model.var(upper, f"seat|{i}|{name}|{seat['seat']}|{route['account']}", True,
                                    ref=_PlanVarRef(VariableRefKind.SEAT_CHOICE, role=name, program_index=i))
                    model.selections[i, name, seat["seat"], route["account"]] = (col, seat, route)
                    selected[col] = 1
                    model.order[col] = -(seat["order"] + 1)
                    if block["ladder"] == "implementers":
                        primary_selections[col] = 1
                    if route["pool"] == "chatgpt":
                        account = route["account"]
                        if account not in chatgpt:
                            chatgpt[account] = model.var(
                                1, f"ChatGPT selector|{account}", True,
                                ref=_PlanVarRef(VariableRefKind.CHATGPT_SELECTOR, name=account))
                        model.row(-INF, 0, {col: 1, chatgpt[account]: -max(1, upper)},
                                  f"global ChatGPT selector|{i}|{name}|{account}",
                                  ref=_PlanConstraintRef(ConstraintRefKind.CHATGPT_FLEET_ROOM,
                                                         name=name, program_index=i))
                    if program.get("state") == "queued" and not program.get("preview_only"):
                        slot = starts.setdefault(route["account"], {})
                        # The same program can use several ladders on one pool.
                        if i not in slot:
                            slot[i] = model.var(1, f"start|{i}|{route['account']}", True,
                                                ref=_PlanVarRef(VariableRefKind.START_SLOT, program_index=i))
                        model.row(-INF, 0, {col: 1, slot[i]: -max(1, upper)},
                                  f"one start on account|{i}|{name}|{route['account']}",
                                  ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK,
                                                         name=name, program_index=i))
                    if pinned:
                        chosen = ((current.get("role_seats") or {}).get(name.removeprefix("role:")) if block["override"] else
                                  (current.get("seats") or {}).get(block["ladder"]))
                        rows = chosen if isinstance(chosen, list) else [chosen] if chosen else []
                        count = sum(row.get("lines", 1) for row in rows if row["seat"] == seat["seat"])
                        login = (current.get("logins") or {}).get(route["pool"])
                        matching_login = not login or account == login or str(account).split(":", 1)[-1] == login
                        if not count or not matching_login:
                            model.upper[col] = 0
            target = lines if block["ladder"] == "implementers" else active
            selected[target] = -1
            model.row(0, 0, selected, f"one seat per active block|{i}|{name}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK, name=name, program_index=i))
        for (pi, name, seat_key, account), (col, seat, route) in model.selections.items():
            if pi != i or blocks[name]["ladder"] not in program.get("rules", problem.get("rules", {})).get("deciding_ladders", []):
                continue
            makers = {maker_col: 1 for (mi, b, sk, ac), (maker_col, maker, _) in model.selections.items()
                      if mi == i and blocks[b]["ladder"] == "implementers" and maker["family"] == seat["family"]}
            if makers:
                makers[col] = limit0
                model.row(-INF, limit0, makers, f"deciding off all maker families|{i}|{name}|{seat_key}|{account}",
                          ref=_PlanConstraintRef(ConstraintRefKind.DECIDING_OFF_MAKERS, name=name, program_index=i))
        # Kappa counts seat and line changes, not a same-seat login switch.
        change = {}
        old_lines = current.get("lines") or 0
        d = model.var(max(limit0, old_lines), f"line changes|{i}",
                      ref=_PlanVarRef(VariableRefKind.LINE_CHANGE, program_index=i))
        model.deviations[d] = ({lines: 1}, old_lines)
        model.row(-INF, old_lines, {lines: 1, d: -1}, f"line increase|{i}",
                  ref=_PlanConstraintRef(ConstraintRefKind.LINE_INCREASE, program_index=i))
        model.row(-INF, -old_lines, {lines: -1, d: -1}, f"line decrease|{i}",
                  ref=_PlanConstraintRef(ConstraintRefKind.LINE_DECREASE, program_index=i))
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
                prior = 1 if old_counts.get(key, 0) else 0
                actual = by_seat.get(key, {})
                if block["ladder"] == "implementers" and actual:
                    # A new line on the same model is a line change, not also
                    # a seat replacement. Presence is distinct from line count.
                    presence = model.var(1, f"primary seat presence|{i}|{name}|{key}", True,
                                         ref=_PlanVarRef(VariableRefKind.PRIMARY_PRESENCE,
                                                         role=name, program_index=i))
                    gate = dict(actual)
                    gate[presence] = -max(1, limit0)
                    model.row(-INF, 0, gate, f"primary presence upper|{i}|{key}",
                              ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK,
                                                     name=name, program_index=i))
                    gate = {col: -value for col, value in actual.items()}
                    gate[presence] = 1
                    model.row(-INF, 0, gate, f"primary presence lower|{i}|{key}",
                              ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK,
                                                     name=name, program_index=i))
                    actual = {presence: 1}
                maximum = max(1, limit0, prior)
                d = model.var(maximum, f"seat changes|{i}|{name}|{key}",
                              ref=_PlanVarRef(VariableRefKind.SEAT_CHANGE, role=name, program_index=i))
                model.deviations[d] = (dict(actual), prior)
                terms = dict(actual)
                terms[d] = -1
                model.row(-INF, prior, terms, f"seat increase|{i}|{name}|{key}",
                          ref=_PlanConstraintRef(ConstraintRefKind.SEAT_INCREASE, name=name, program_index=i))
                opposite = {col: -coef for col, coef in actual.items()}
                opposite[d] = -1
                model.row(-INF, -prior, opposite, f"seat decrease|{i}|{name}|{key}",
                          ref=_PlanConstraintRef(ConstraintRefKind.SEAT_DECREASE, name=name, program_index=i))
                change[d] = 1
        if program.get("state") == "running" or pinned:
            _add(model.primary[i], change, -problem.get("kappa_line_hours", cfg["kappa_line_hours"]))
        for t, period in enumerate(periods):
            _check_time(deadline, "building a forecast period", model)
            start, end = period["start"], period["end"]
            duration = (end - start) / 3600
            limit = limit0 if t == 0 else _period_limit(problem, program, start, end, t)
            capacity = limit * duration
            if not capacity:
                continue
            all_work, by_audit, by_primary, by_support = {}, {}, {}, {}
            groups = {}
            discount = 2 ** (-((start + end) / 2 - now) / 3600 / program["patience_hours"])
            weight = program.get("queue_weight")
            if not _number(weight):
                weight = cfg["queue_decay"] ** (program.get("queue_place", i + 1) - 1)
            for option in options:
                level = option["audit_level"]
                if not _whole_teams:
                    _arcflow(model, program, blocks, choices, option, start, end, t, i, limit, capacity, backlog,
                             weight, discount, all_work, by_audit, by_primary, by_support, groups,
                             prune=prune_seats, deadline=deadline)
                    continue
                casts = _casts(problem, program, blocks, choices, option, start, end, t,
                               prune=prune_seats, deadline=deadline, model=model, first_limit=limit0)
                model.casts[i, t, level] = len(casts)
                for ci, (assignment, quality, speed, primary_block) in enumerate(casts):
                    _check_time(deadline, "building complete-cast flows", model)
                    accepted = speed * option.get("accepted_per_line_hour", 1.0)
                    if accepted <= 0:
                        continue
                    upper = min(capacity, backlog / accepted) if _number(backlog) else capacity
                    x = model.var(upper, f"work|{i}|{t}|{level}|{ci}",
                                  ref=_PlanVarRef(VariableRefKind.WORK, role=primary_block, program_index=i))
                    all_work[x] = 1
                    by_audit.setdefault(level, {})[x] = 1
                    by_primary.setdefault(assignment[primary_block]["seat"], {})[x] = 1
                    model.work[i][x] = accepted
                    model.primary[i][x] = weight * quality * discount * accepted
                    model.cell_value.setdefault((i, t), {})[x] = weight * quality * discount * accepted
                    if any(seat["q"] < problem["language"]["tiers"]["preferred"]["q"]
                           for seat in assignment.values()):
                        model.cell_lesser.setdefault((i, t), {})[x] = accepted
                    model.speed[x] = weight * speed * accepted
                    flow = {"program": i, "period": t, "audit": level, "column": x,
                            "accepted": accepted, "quality": quality, "assignment": assignment}
                    model.flows.append(flow)
                    model.flow_groups.setdefault((i, t), []).append(flow)
                    for name, seat in assignment.items():
                        block = blocks[name]
                        primary = name == primary_block
                        ratio = 1 if primary else option.get("eta", {}).get(block["ladder"], 0) * block["fraction"]
                        if t:
                            ratio += (0 if primary else
                                      program.get("overhead_seat_hours_per_hour", {}).get(block["ladder"], 0) *
                                      block["fraction"] / max(1, limit))
                        if not t and not primary:
                            by_support.setdefault((name, seat["seat"]), {})[x] = 1
                        overhead = program.get("overhead_seat_hours_per_hour", {}).get(block["ladder"], 0)
                        if ratio or overhead:
                            key = (level, name, seat["seat"], accepted)
                            group = groups.setdefault(key, {"seat": seat, "block": name, "ratio": ratio,
                                                            "demand": {}, "accepted": accepted})
                            group["demand"][x] = 1
            model.row(-INF, capacity, all_work, f"work capacity|{i}|{t}",
                      ref=_PlanConstraintRef(ConstraintRefKind.WORK_CAPACITY, program_index=i, period_end=end))
            if not t:
                gate = dict(all_work)
                gate[lines] = -duration
                model.row(-INF, 0, gate, f"whole lines bound work|{i}",
                          ref=_PlanConstraintRef(ConstraintRefKind.WORK_CAPACITY, program_index=i, period_end=end))
                for key, terms in by_primary.items():
                    terms = dict(terms)
                    for (pi, b, sk, ac), (col, _, _) in model.selections.items():
                        if pi == i and blocks[b]["ladder"] == "implementers" and sk == key:
                            terms[col] = -duration
                    model.row(-INF, 0, terms, f"whole implementer seat counts|{i}|{key}",
                              ref=_PlanConstraintRef(ConstraintRefKind.WORK_CAPACITY,
                                                     name=key, program_index=i, period_end=end))
                for (name, key), terms in by_support.items():
                    terms = dict(terms)
                    for (pi, b, sk, ac), (col, _, _) in model.selections.items():
                        if pi == i and b == name and sk == key:
                            terms[col] = -capacity
                    model.row(-INF, 0, terms, f"single support seat bounds all casts|{i}|{name}|{key}",
                              ref=_PlanConstraintRef(ConstraintRefKind.WORK_CAPACITY,
                                                     name=name, program_index=i, period_end=end))
            for level, terms in by_audit.items():
                terms = dict(terms)
                terms[model.audits[i, level]] = -capacity
                model.row(-INF, 0, terms, f"one audit choice|{i}|{t}|{level}",
                          ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK,
                                                 name=level, program_index=i, period_end=end))
            route_gates = {}
            for gi, group in enumerate(groups.values()):
                name, seat = group["block"], group["seat"]
                routes = seat["routes"]
                balance = dict(group["demand"])
                for j, route in enumerate(routes):
                    f = model.var(capacity, f"route|{i}|{t}|{gi}|{route['account']}",
                                  ref=_PlanVarRef(VariableRefKind.ROUTE_FLOW, role=name, program_index=i))
                    model.route_group[f] = (i, t)
                    model.group_routes.setdefault((i, t), []).append(f)
                    balance[f] = -1
                    if not t:
                        selection = model.selections.get((i, name, seat["seat"], route["account"]))
                        if selection is None:
                            model.upper[f] = 0
                        else:
                            col = selection[0]
                            gate = route_gates.setdefault((col, name), {})
                            gate[f] = 1
                    _charge(model, i, t, name, seat, route, {f: group["ratio"]})
                    expiry_weight = _expiry_weight(problem, route, start, end)
                    if expiry_weight:
                        model.expiry[f] = group["accepted"] * expiry_weight
                model.row(0, 0, balance, f"route balance|{i}|{t}|{gi}",
                          ref=_PlanConstraintRef(ConstraintRefKind.ROUTE_BALANCE,
                                                 name=name, program_index=i, period_end=end))
            for (col, name), terms in route_gates.items():
                terms = dict(terms)
                terms[col] = -(duration if blocks[name]["ladder"] == "implementers" else capacity)
                model.row(-INF, 0, terms, f"selected route bounds all casts|{i}|{name}|{col}",
                          ref=_PlanConstraintRef(ConstraintRefKind.ROUTE_BALANCE,
                                                 name=name, program_index=i, period_end=end))
            if not t:
                for (pi, name, key, account), (col, seat, route) in model.selections.items():
                    if pi != i or blocks[name]["ladder"] == "implementers":
                        continue
                    ratio = program.get("overhead_seat_hours_per_hour", {}).get(blocks[name]["ladder"], 0)
                    if ratio:
                        _charge(model, i, t, name, seat, route, {col: duration * ratio * blocks[name]["fraction"]})
        if _number(backlog):
            model.row(-INF, backlog, model.work[i], f"finite backlog|{i}",
                      ref=_PlanConstraintRef(ConstraintRefKind.FINITE_BACKLOG, program_index=i))
    for account in sorted(model.standing_logins):
        if account not in chatgpt:
            chatgpt[account] = model.var(1, f"ChatGPT selector|{account}", True,
                                         ref=_PlanVarRef(VariableRefKind.CHATGPT_SELECTOR, name=account))
        model.lower[chatgpt[account]] = 1
    if chatgpt:
        model.row(1 if model.fleet_preview else -INF, 1, {col: 1 for col in chatgpt.values()},
                  "one global ChatGPT account in period zero",
                  ref=_PlanConstraintRef(ConstraintRefKind.CHATGPT_FLEET_BALANCE))
    for account, programs in starts.items():
        model.row(-INF, 1, {col: 1 for col in programs.values()}, f"one queued start per account|{account}",
                  ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK))
    for pool, cap in problem.get("seat_caps", {}).items():
        terms = dict(model.standing_slots.get(pool, {}))
        # Standing handoff seats are not transferable in period zero. Each
        # working block pays only for additions above its own standing booking.
        booked = sum(pools.get(pool, 0) for program in problem["programs"]
                     for pools in program.get("seat_cap_standing", {}).values())
        if any("seat_cap_standing" in p for p in problem["programs"]):
            terms = {}
        additions = {}
        for (i, name, key, account), (col, _, route) in model.selections.items():
            if route["pool"] != pool:
                continue
            block = model.blocks[i][name]
            group = additions.setdefault((i, name), {})
            if block["ladder"] == "implementers":
                group[col] = 1
                continue
            program = problem["programs"][i]
            options = _options(program)
            occupied_levels = [model.audits[i, option["audit_level"]] for option in options if
                               option.get("eta", {}).get(block["ladder"], 0) > 0 or
                               program.get("overhead_seat_hours_per_hour", {}).get(block["ladder"], 0) > 0]
            if not occupied_levels:
                continue
            if len(occupied_levels) == len(options):
                group[col] = 1
                continue
            occupied = model.var(1, f"occupied support|{i}|{name}|{key}|{account}", True,
                                 ref=_PlanVarRef(VariableRefKind.OCCUPIED_SUPPORT, role=name, program_index=i))
            model.row(-INF, 0, {occupied: 1, col: -1}, f"occupied support needs its seat|{i}|{name}|{key}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK, name=name, program_index=i))
            model.row(-INF, 0, {occupied: 1, **{audit: -1 for audit in occupied_levels}},
                      f"occupied support needs an active audit|{i}|{name}|{key}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK, name=name, program_index=i))
            gate = {occupied: -1, col: 1, **{audit: 1 for audit in occupied_levels}}
            model.row(-INF, 1, gate, f"active support occupies a slot|{i}|{name}|{key}",
                      ref=_PlanConstraintRef(ConstraintRefKind.ONE_SEAT_PER_BLOCK, name=name, program_index=i))
            group[occupied] = 1
        for (i, name), group in additions.items():
            standing = problem["programs"][i].get("seat_cap_standing", {}).get(name, {}).get(pool, 0)
            if not standing:
                _add(terms, group)
            else:
                extra = model.var(INF, f"new capped seats|{pool}|{i}|{name}",
                                  ref=_PlanVarRef(VariableRefKind.NEW_CAPPED_SEATS, role=name, program_index=i))
                model.row(-INF, standing, {**group, extra: -1},
                          f"standing capped seats stay booked|{pool}|{i}|{name}",
                          ref=_PlanConstraintRef(ConstraintRefKind.REMAINING_SEAT_CAP, name=name, program_index=i))
                terms[extra] = 1
        model.row(-INF, max(0, cap - booked), terms, f"remaining seat cap|{pool}|0",
                  ref=_PlanConstraintRef(ConstraintRefKind.REMAINING_SEAT_CAP, name=pool))
        for t, period in enumerate(periods[1:], 1):
            duration = (period["end"] - period["start"]) / 3600
            terms = {}
            for (i, pt, name, key, account), hours in model.hours.items():
                if pt == t and any(w["account"] == account and w["pool"] == pool for w in problem["windows"]):
                    _add(terms, hours, 1 / duration)
            model.row(-INF, max(0, cap), terms, f"remaining seat cap|{pool}|{t}", resource=True,
                      ref=_PlanConstraintRef(ConstraintRefKind.REMAINING_SEAT_CAP, name=pool, period_end=period["end"]))
    _window_limits(model, first_room)
    _check_time(deadline, "finishing the model", model)
    return model


def _sum_spend(model, window, fractions, program=None):
    means, atoms = {}, {}
    programs = range(len(model.problem["programs"])) if program is None else (program,)
    for i in programs:
        for t, fraction in fractions.items():
            if fraction <= 0:
                continue
            pair = i, window["id"], t
            _add(means, model.spend.get(pair, {}), fraction)
            for key, uncertainty in model.atoms.get(pair, {}).items():
                _add(atoms.setdefault(i, {}).setdefault(key, {}), uncertainty, fraction)
    return means, atoms


def _external_commitments(problem, window):
    from oc_allocator_loop import ChatGPTFleet
    if window["pool"] == "chatgpt" and ChatGPTFleet(problem).enabled:
        return 0.0  # Residual standing p90 is attached to the fleet selector below.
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


def _overlap_fractions(periods, start, end):
    return {t: max(0.0, min(end, period["end"]) - max(start, period["start"])) /
            (period["end"] - period["start"]) for t, period in enumerate(periods)}


# @beacon[
#   id=oc-allocator-plan@window_limits,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Keeps every native window and bucket hard; records the account-local plan targets and their zero-room clamps so only that handoff can round when a whole seat needs it, with each window row bound by its closed kind and checkpoint and Dan's program cap measured through the typed Cap codec.,
# ]
def _window_limits(model, first_room):
    """Keep §6.11 hard and identify only the plan-to-look targets that may round."""
    from oc_allocator_price import _rolling_existing, NEAR_TERM_SECONDS, window_stale
    problem, periods = model.problem, model.periods
    if not hasattr(model, "fleet"):
        from oc_allocator_loop import ChatGPTFleet
        model.fleet = ChatGPTFleet(problem)
    now, cfg = problem["now"], problem["language"]["defaults"]
    model.room_targets, model.room_clamps = {}, {}
    for window in problem["windows"]:
        if window_stale(window, now):
            model.notes.add(
                f"{window['id']}: stale or past-reset reading; unmeasured for this look, no decision uses it")
            continue
        if not _number(window.get("limit")) or not _number(window.get("used")):
            model.notes.add(f"{window['id']}: the unreadable meter supplies no invented refusal")
            continue
        limit = window["limit"]
        width = window.get("seconds")
        rolling = not _dated(window) and _number(width) and width > 0
        if rolling and not window.get("opens_at_first_use"):
            cuts = {now, periods[-1]["end"]}
            cuts.add(now + NEAR_TERM_SECONDS)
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
                    if at <= now + NEAR_TERM_SECONDS:
                        model.risk(mean, atoms, max(0.0, remaining), f"rolling p90|{window['id']}|{at}",
                                   ref=_wref(ConstraintRefKind.ROLLING_P90, window, at))
                    else:
                        model.row(-INF, max(0.0, remaining), mean,
                                  f"rolling mean|{window['id']}|{at}", resource=True,
                                  ref=_wref(ConstraintRefKind.ROLLING_MEAN, window, at))
            if not window.get("calls") and window["used"]:
                model.notes.add(f"{window['id']}: aggregate rolling occupancy ages evenly over its width (estimate)")
        elif rolling:
            # A first-use allowance is fixed until its actual or projected
            # opening expires. It is never aged as an ordinary rolling meter.
            reset = window.get("resets_at")
            if reset is not None and reset <= now:
                reset = None
            if reset is None and window["used"] == 0:
                reset = now + width
                model.notes.add(f"{window['id']}: first planned use opens its first-use allowance")
            end = periods[-1]["end"]
            cuts = {now, end, *(p["end"] for p in periods), *(p["start"] for p in periods)}
            if now < now + NEAR_TERM_SECONDS < end:
                cuts.add(now + NEAR_TERM_SECONDS)
            if reset is not None:
                at = reset
                while at < end:
                    if at > now:
                        cuts.add(at)
                    at += width
            for at in sorted(cut for cut in cuts if now < cut <= end):
                initial = reset is None or at <= reset
                start = now if initial else reset + math.floor((at - reset - 1e-6) / width) * width
                fractions = {t: max(0, min(at, p["end"]) - max(start, p["start"])) /
                             (p["end"] - p["start"]) for t, p in enumerate(periods)}
                mean, atoms = _sum_spend(model, window, fractions)
                if mean:
                    allowance = max(0.0, limit - (window["used"] + float(window.get("in_flight_p90") or 0)
                                                  if initial else 0))
                    if at <= now + NEAR_TERM_SECONDS:
                        model.risk(mean, atoms, allowance, f"first-use p90|{window['id']}|{at}",
                                   ref=_wref(ConstraintRefKind.FIRST_USE_P90, window, at))
                    else:
                        model.row(-INF, allowance, mean, f"first-use mean|{window['id']}|{at}", resource=True,
                                  ref=_wref(ConstraintRefKind.FIRST_USE_MEAN, window, at))
        else:
            edges = [now, *_reset_cuts(problem, window, now, periods[-1]["end"]), periods[-1]["end"]]
            for begin, finish in zip(edges, edges[1:]):
                checkpoints = sorted({finish, *(p["end"] for p in periods if begin < p["end"] < finish)})
                for at in checkpoints:
                    fractions = _overlap_fractions(periods, begin, at)
                    room, pace, segment, initial = _room(problem, window, begin, at, 0)
                    mean, atoms = _sum_spend(model, window, fractions)
                    if not mean:
                        continue
                    if room is not None and not model.fleet.applies(window):
                        model.row(-INF, room, mean, f"paced mean|{window['id']}|{at}", resource=True,
                                  ref=_wref(ConstraintRefKind.PACED_MEAN, window, at))
                        if _bucket(window):
                            for i, program in enumerate(problem["programs"]):
                                if program.get("preview_only"):
                                    continue
                                own, _ = _sum_spend(model, window, fractions, i)
                                if not own:
                                    continue
                                credit_hours = min(cfg["credit_hours"], max(-cfg["credit_hours"],
                                                   program.get("credit_hours", {}).get(window["id"], 0))) if initial else 0
                                credit = credit_hours * program["share"] * pace
                                allowed = max(0.0, program["share"] * room + credit)
                                model.row(-INF, allowed, own, f"bucket mean|{i}|{window['id']}|{at}",
                                          bucket=(i, window["id"]), resource=True,
                                          ref=_wref(ConstraintRefKind.BUCKET_MEAN, window, at, program_index=i))
                    _, reset, _ = _segment(window, begin, now)
                    reserve = float(window.get("reserve_per_day") or 0) * max(0, (reset or at) - segment) / 86400
                    base = window["used"] if initial else 0
                    flying = float(window.get("in_flight_p90") or 0) if initial else 0
                    external = _external_commitments(problem, window) if initial else 0
                    if model.fleet.enabled and window["pool"] == "chatgpt" and initial:
                        from oc_allocator_loop import FillRoom
                        booked = FillRoom(problem, chatgpt_account=window["account"])
                        residue = booked.external_committed.get(window["id"], 0)
                        if residue:
                            mean = dict(mean)
                            selector = model.chatgpt_selectors[window["account"]]
                            mean[selector] = mean.get(selector, 0) + residue
                    if model.fleet.applies(window):
                        physical = max(0.0, cfg["aim"] * limit - base - reserve - flying)
                        if at <= periods[0]["end"]:
                            model.risk(mean, atoms, physical, f"ChatGPT physical p90|{window['id']}|{begin}|0",
                                       ref=_wref(ConstraintRefKind.CHATGPT_PHYSICAL_P90, window, begin))
                        else:
                            model.row(-INF, physical, mean, f"ChatGPT physical mean|{window['id']}|{at}",
                                      resource=True,
                                      ref=_wref(ConstraintRefKind.CHATGPT_PHYSICAL_MEAN, window, at))
                    # The acted endpoint is never coalesced. An actual reset
                    # still separates commitments if it falls inside a profile.
                    if at <= periods[0]["end"]:
                        model.risk(mean, atoms, max(0.0, cfg["hard_cap"] * limit - base - reserve - flying - external),
                                   f"hard p90|{window['id']}|{begin}|0",
                                   ref=_wref(ConstraintRefKind.HARD_P90, window, begin))
                    elif room is None:
                        model.row(-INF, max(0.0, cfg["hard_cap"] * limit - base - reserve), mean,
                                  f"dated mean limit|{window['id']}|{at}", resource=True,
                                  ref=_wref(ConstraintRefKind.DATED_MEAN_LIMIT, window, at))
        for i, program in enumerate(problem["programs"]):
            if program.get("preview_only"):
                continue
            if first_room is not None:
                mean = model.spend.get((i, window["id"], 0), {})
                if mean:
                    allowance = first_room.get((i, window["id"]), 0.0)
                    slack = VALUE_TOL * max(1.0, window["limit"]) if allowance > 0 else 0.0
                    model.row(-INF, allowance + slack,
                              mean, f"plan gives one-look room|{i}|{window['id']}", resource=True,
                              ref=_wref(ConstraintRefKind.ONE_LOOK_ROOM, window, None, program_index=i))
                    model.room_targets[len(model.rows) - 1] = (i, window["id"], allowance, window["limit"])
                    if allowance == 0:
                        for col, coef in mean.items():
                            if coef > 0:
                                model.room_clamps.setdefault(col, model.upper[col])
                                model.upper[col] = 0.0
            cap = (program.get("cap") or {}).get(window["pool"])
            if cap is not None:
                value = cap_limit_amount(parse_cap(cap), limit)
                value -= program.get("cap_debits", {}).get(window["id"], 0)
                own, _ = _sum_spend(model, window, {t: 1 for t in range(len(periods))}, i)
                if own:
                    model.row(-INF, max(0.0, value), own, f"Dan's program cap|{i}|{window['id']}", resource=True,
                              ref=_wref(ConstraintRefKind.PROGRAM_CAP, window, None, program_index=i))
    if model.fleet.enabled:
        _fleet_limits(model)


# @beacon[
#   id=oc-allocator-plan@_fleet_limits,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Balances ChatGPT mean spend against nonnegative reset-local funding; both stages prove combined pace and program buckets without carrying unused funding or credit past its own reset.,
# ]
def _fleet_limits(model):
    """Only ChatGPT funding columns; the quality network and objectives are unchanged."""
    fleet, periods = model.fleet, model.periods
    end = periods[-1]["end"]
    components = fleet.components(end)
    cuts = sorted({model.problem["now"], end, *(p["end"] for p in periods),
                   *(c[k] for c in components for k in ("start", "reset")
                     if model.problem["now"] < c[k] < end)})
    funding = {}
    groups = sorted({(c["kind"], c["unit"]) for c in components})
    for begin, at in zip(cuts, cuts[1:]):
        fractions = _overlap_fractions(periods, begin, at)
        for i, program in enumerate(model.problem["programs"]):
            for kind, unit in groups:
                demand = {}
                for w in fleet.funding:
                    if (w["kind"], w["unit"]) == (kind, unit):
                        own, _ = _sum_spend(model, w, fractions, i)
                        _add(demand, own)
                if not demand:
                    continue
                balance = {col: -coef for col, coef in demand.items()}
                for c in components:
                    if (c["kind"], c["unit"]) == (kind, unit) and c["start"] <= begin and at <= c["reset"]:
                        col = model.var(INF, f"ChatGPT funding|{i}|{c['id']}|{begin}|{at}",
                                        ref=_PlanVarRef(VariableRefKind.CHATGPT_FUNDING, program_index=i))
                        funding[i, c["id"], begin, at] = col
                        balance[col] = 1
                model.row(0, 0, balance, f"ChatGPT fleet balance|{i}|{kind}|{unit}|{begin}|{at}",
                          resource=True,
                          ref=_PlanConstraintRef(ConstraintRefKind.CHATGPT_FLEET_BALANCE,
                                                 program_index=i, period_end=at))
        for c in components:
            if not c["start"] < at <= c["reset"]:
                continue
            terms = {col: 1 for (_i, cid, _begin, finish), col in funding.items()
                     if cid == c["id"] and finish <= at}
            if terms:
                model.row(-INF, fleet.room_at(c, at), terms, f"ChatGPT fleet pace|{c['id']}|{at}",
                          resource=True,
                          ref=_PlanConstraintRef(ConstraintRefKind.CHATGPT_FLEET_ROOM, period_end=at))
        for i, program in enumerate(model.problem["programs"]):
            if program.get("preview_only"):
                continue
            own_components = fleet.components(end, program)
            for kind, unit in groups:
                active = [c for c in own_components if (c["kind"], c["unit"]) == (kind, unit)
                          and c["start"] < at <= c["reset"]]
                total, allowed = {}, 0
                bucket = (i, f"chatgpt:fleet/{kind}/{unit}")
                if any((i, w["id"]) in model.extras for w in fleet.funding):
                    model.extras.add(bucket)
                for c in active:
                    own = {col: 1 for (pi, cid, _begin, finish), col in funding.items()
                           if pi == i and cid == c["id"] and finish <= at}
                    amount = fleet.allowance(c, at)
                    allowed += amount
                    _add(total, own)
                    if own:
                        model.row(-INF, max(0, amount), own,
                                  f"ChatGPT fleet component bucket|{i}|{c['id']}|{at}",
                                  bucket=bucket, resource=True,
                                  ref=_PlanConstraintRef(ConstraintRefKind.CHATGPT_FLEET_BUCKET,
                                                         program_index=i, period_end=at))
                if total:
                    model.row(-INF, max(0, allowed), total, f"ChatGPT fleet bucket|{i}|{kind}|{unit}|{at}",
                              bucket=bucket, resource=True,
                              ref=_PlanConstraintRef(ConstraintRefKind.CHATGPT_FLEET_BUCKET,
                                                     program_index=i, period_end=at))


def _feasible(model, values, *, violations=None):
    """Check the loaded row scale; optionally retain every rejecting witness."""
    if values is None:
        if violations is not None:
            violations.append({"kind": "missing candidate"})
        return False
    valid = True
    def reject(witness):
        nonlocal valid
        valid = False
        if violations is not None:
            violations.append(witness)
    for row in model.rows:
        value = _dot(row.terms, values)
        scale = _row_scale(row.terms)
        tolerance = FEASIBILITY_TOL * scale
        if not math.isfinite(value) or value < row.lower - tolerance or value > row.upper + tolerance:
            reject({"kind": "linear row", "name": row.name,
                    "lower": row.lower if math.isfinite(row.lower) else None,
                    "upper": row.upper if math.isfinite(row.upper) else None,
                    "activity": value, "residual": max(row.lower - value, value - row.upper),
                    "row_scale": scale, "tolerance": tolerance})
            if violations is None:
                return False
    for col, value in enumerate(values):
        if not math.isfinite(value) or value < model.lower[col] - FEASIBILITY_TOL or value > model.upper[col] + FEASIBILITY_TOL:
            reject({"kind": "column bound", "name": model.names[col], "activity": value,
                    "lower": model.lower[col], "upper": model.upper[col] if math.isfinite(model.upper[col]) else None,
                    "tolerance": FEASIBILITY_TOL})
            if violations is None:
                return False
        if model.integer[col] and abs(value - round(value)) > FEASIBILITY_TOL:
            reject({"kind": "integrality", "name": model.names[col], "activity": value,
                    "tolerance": FEASIBILITY_TOL})
            if violations is None:
                return False
    for risk in model.risks:
        if not math.isfinite(risk.upper):
            continue
        value = _risk_value(risk, values)[0]
        tolerance = _risk_tolerance(risk, values)
        if not math.isfinite(value) or value > risk.upper + tolerance:
            reject({"kind": "p90 wall", "name": risk.name, "upper": risk.upper,
                    "activity": value, "residual": value - risk.upper, "tolerance": tolerance})
            if violations is None:
                return False
    return valid


def _risk_tolerance(risk, values, gradient=None):
    if gradient is None:
        _, gradient = _risk_value(risk, values, gradient=True)
    return FEASIBILITY_TOL * _row_scale(gradient)


# @beacon[
#   id=oc-allocator-plan@polish,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Preserves legal future work and network balancing dust while scaling every acted cell arc split and route together; rejected candidates retain raw and polished row witnesses.,
# ]
def _polish(model, values, *, diagnostics=None):
    """Remove native feasibility dust without changing any input limit.

    Future work and routing already inside the loaded native tolerance stay
    untouched: clamping one legal bound residual can break an equality that it
    was balancing. Acted choices are rounded, deviations recomputed, and only
    period-zero work, network arcs, seat splits and routing can shrink together.
    No tolerance or limit is changed.
    A phase is proved only if every original check and objective lock holds.
    """
    future = {flow["column"] for flow in model.flows if flow["period"] > 0}
    future.update(col for col, (_, t) in model.route_group.items() if t > 0)
    future.update(col for (_, t), columns in model.group_routes.items() if t > 0 for col in columns)
    result = [value if col in future else min(upper, max(lower, value))
              for col, (lower, upper, value) in enumerate(zip(model.lower, model.upper, values))]
    def reject(reason):
        if diagnostics is not None:
            raw, polished = [], []
            _feasible(model, values, violations=raw)
            _feasible(model, result, violations=polished)
            changed = sorted((col for col in range(len(result)) if result[col] != values[col]),
                             key=lambda col: -abs(result[col] - values[col]))
            diagnostics.update(reason=reason, raw_violations=raw, polished_violations=polished,
                               changed_column_count=len(changed),
                               largest_changes=[{"name": model.names[col], "raw": values[col],
                                                 "polished": result[col]} for col in changed[:32]])
        return None
    for col, integral in enumerate(model.integer):
        if integral:
            result[col] = float(round(result[col]))
    for col, (terms, old) in model.deviations.items():
        result[col] = abs(_dot(terms, result) - old)
    def shrink(groups, factor):
        for group in groups:
            for flow in model.flow_groups.get(group, []):
                result[flow["column"]] *= factor
            for col in model.group_routes.get(group, []):
                result[col] *= factor
    for i, line in model.lines.items():
        if result[line] == 0:
            shrink({(i, 0)}, 0.0)    # An exact zero line decision implies zero work, not a size threshold.
    for row in model.rows:
        if not row.resource or not math.isfinite(row.upper):
            continue
        groups = {model.route_group[col] for col in row.terms if col in model.route_group}
        committed = all(t == 0 for _, t in groups)
        tolerance = 1e-9 if committed else FEASIBILITY_TOL * _row_scale(row.terms)
        if _dot(row.terms, result) <= row.upper + tolerance:
            continue
        if not committed:
            return reject(f"Future resource row outside solved precision: {row.name}")
        fixed = math.fsum(coef * result[col] for col, coef in row.terms.items() if col not in model.route_group)
        flow = math.fsum(coef * result[col] for col, coef in row.terms.items() if col in model.route_group)
        if fixed + flow > row.upper and flow > 0:
            if fixed > row.upper + 1e-9:
                return reject(f"Fixed period zero cost exceeds the resource row: {row.name}")
            shrink(groups, min(1.0, max(0.0, (row.upper - fixed) / flow)))
    for risk in model.risks:
        if not math.isfinite(risk.upper):
            continue
        columns = set(risk.mean)
        columns.update(col for components in risk.atoms.values() for terms in components.values() for col in terms)
        groups = {model.route_group[col] for col in columns if col in model.route_group}
        committed = all(t == 0 for _, t in groups)
        tolerance = 1e-9 if committed else _risk_tolerance(risk, result)
        if _risk_value(risk, result)[0] <= risk.upper + tolerance:
            continue
        if not committed:
            return reject(f"Future p90 wall outside solved precision: {risk.name}")
        def at(factor):
            def dot(terms):
                return math.fsum(coef * result[col] *
                                 (factor if model.route_group.get(col) in groups else 1.0)
                                 for col, coef in terms.items())
            within = []
            for components in risk.atoms.values():
                deviations = [max(0.0, dot(terms)) for terms in components.values()]
                within.append(math.sqrt(.5 * sum(sd * sd for sd in deviations) + .5 * sum(deviations) ** 2))
            return dot(risk.mean) + 1.28 * math.sqrt(.75 * sum(sd * sd for sd in within) + .25 * sum(within) ** 2)
        if not groups or at(0) > risk.upper + 1e-9:
            return reject(f"Fixed period zero cost exceeds the p90 wall: {risk.name}")
        low, high = 0.0, 1.0
        for _ in range(48):
            middle = (low + high) / 2
            if at(middle) <= risk.upper:
                low = middle
            else:
                high = middle
        shrink(groups, low)
    return result if _feasible(model, result) else reject("The polished candidate failed the independent check")


class _Run:
    """Prove the required criteria, then label every secondary tie honestly."""

    def __init__(self, model, deadline):
        self.model, self.deadline = model, deadline
        self.backend = _Highs(model, deadline)
        self.values = None
        self.complete = True
        self.required_proved = True
        self.required_accepted = True
        self.phases = []
        self.seconds = {}
        self.cuts = 0
        self.termination = None
        self.canonicalizations = []

    def phase(self, name, objective, *, protect=True):
        """Check and protect an ordered criterion, including necessary plan-room rounding."""
        if not self.required_accepted:
            return False
        started = time.perf_counter()
        previous = self.values if _feasible(self.model, self.values) else None
        bound = None
        proved = False
        while True:
            values, optimal, termination, bound = self.backend.run(objective, self.deadline)
            native_termination = termination
            if values is None:
                break
            violated = []
            for index, risk in enumerate(self.model.risks):
                if not math.isfinite(risk.upper):
                    continue
                value, gradient = _risk_value(risk, values, gradient=True)
                if value > risk.upper + _risk_tolerance(risk, values, gradient):
                    violated.append((index, risk, value, gradient))
            if not violated:
                check = {}
                polished = _polish(self.model, values, diagnostics=check)
                if polished is not None:
                    self.values = polished
                margin = 1e-6 * max(1.0, abs(_dot(objective, values)))
                proved = bool(optimal and polished is not None and
                              _dot(objective, polished) >= _dot(objective, values) - margin)
                if optimal and not proved:
                    termination = "Independent feasibility check failed"
                break
            for index, risk, value, gradient in violated:
                self.model.row(-INF, risk.upper - value + _dot(gradient, values), gradient,
                               f"p90 supporting cut|{risk.name}|{self.cuts}", risk.bucket,
                               ref=self.model.risk_refs[index])
                self.cuts += 1
            if not optimal or time.perf_counter() >= self.deadline:
                if time.perf_counter() >= self.deadline:
                    termination = "Time limit during p90 refinement"
                break
        if self.values is None or not _feasible(self.model, self.values):
            self.values = previous
        self.termination = termination
        value = _dot(objective, self.values) if self.values is not None else None
        gap = (max(0.0, bound - value) / max(1.0, abs(value))
               if _number(bound) and value is not None else None)
        proved = bool(proved and gap is not None and gap <= 1e-6)
        required = name in ("plan room rounding", "buckets", "primary value", "expiry") or name.startswith("extras · ")
        margin = 1e-6 * max(1.0, abs(value)) if value is not None else 0.0
        self.complete = self.complete and proved
        if required and not proved:
            self.required_proved = False
            accepted_incumbent = (self.model.whole_line_step and self.values is not None and
                                  ((optimal and gap is not None and gap <= WHOLE_LINE_MIP_GAP) or
                                   "Time limit" in termination))
            if not accepted_incumbent:
                self.required_accepted = False
        self.phases.append({"name": name, "optimum": _clean(value) if proved and value is not None else None,
                            "incumbent": _clean(value) if value is not None else None,
                            "bound": _clean(bound) if _number(bound) else None,
                            "gap": _clean(gap) if gap is not None else None,
                            "proved": proved, "status": "proved" if proved else "best_found",
                            "required": required, "termination": termination, "native_termination": native_termination,
                            "protection_tolerance": margin})
        if termination == "Independent feasibility check failed":
            self.phases[-1]["feasibility_check"] = {
                **check, "raw_objective": _dot(objective, values),
                "polished_objective": _dot(objective, polished) if polished is not None else None}
        self.seconds[name] = time.perf_counter() - started
        if self.values is not None and protect and objective:
            self.model.row(value - margin, INF, dict(objective), f"criterion floor|{name}",
                           ref=_PlanConstraintRef(ConstraintRefKind.ONE_LOOK_ROOM, name=name))
        return self.required_accepted


def _canonicalize(run):
    """Try the canonical wait on activations introduced only after V0.

    The feasibility re-solve against the unchanged proved floors is the only
    test of numerical-only activity. There is no work-size threshold.
    """
    model = run.model
    origins = model.canonical_origins
    if origins is None:
        origins = {i for i, value in run.primary_work.items() if value == 0}
    for i in sorted(model.lines):
        program = model.problem["programs"][i]
        line = model.lines[i]
        if program.get("state") == "running" or run.values[line] <= 0:
            continue
        previous = list(run.values)
        was_complete = run.complete
        assignments = [{"block": name, "seat": seat, "account": account}
                       for (pi, name, seat, account), (col, _, _) in model.selections.items()
                       if pi == i and previous[col] > 0]
        row_index = len(model.rows)
        model.row(0, 0, {line: 1}, f"canonical wait|{program['key']}",
                  ref=_PlanConstraintRef(ConstraintRefKind.CANONICAL_WAIT, program_index=i))
        run.phase(f"canonical wait · {program['key']}", {}, protect=False)
        success = run.phases[-1]["proved"] and run.values is not None and run.values[line] == 0
        record = {"program": program["key"], "period": 0, "seats": assignments,
                  "zeroed": bool(success), "floors_rechecked": True,
                  "termination": run.phases[-1]["termination"]}
        run.canonicalizations.append(record)
        run.phases[-1]["canonicalization"] = record
        if success:
            continue
        # No uncertain or infeasible probe may erase a known feasible point.
        row = model.rows[row_index]
        row.lower, row.upper = -INF, INF
        run.backend.h.changeRowBounds(row_index, -INF, INF)
        run.values = previous
        if i not in origins:
            impossible = record["termination"] == "Infeasible"
            run.complete = was_complete and impossible
            run.phases[-1].update(proved=impossible, status="proved" if impossible else "best_found",
                                  probe_result="the activation is required by the protected floors")
            continue
        run.required_proved = False
        run.required_accepted = False
        run.termination = "The numerical activation cannot be replaced by a wait under the same proved floors"
        return False
    return True


# @beacon[
#   id=oc-allocator-plan@tie_preferences,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Orders resolvable incumbent tier expiry speed ladder and name preferences on the existing feasible face; no protected floor or priced work is relaxed, and the incumbent rule reads the closed SEAT_CHANGE reference instead of a column label.,
# ]
def _tie_preferences(model):
    """Return lexicographic preferences, not tiny folded objective coefficients."""
    incumbent, tier, expiry, order, names = {}, {}, {}, {}, {}
    for col, (_, prior) in model.deviations.items():
        ref = model.var_refs[col]
        if ref.kind is VariableRefKind.SEAT_CHANGE and ref.program_index is not None:
            p = model.problem["programs"][ref.program_index]
            if p.get("state") == "running" or p.get("pinned_allocation"):
                incumbent[col] = -1
    choices = sorted({seat["seat"] for _, seat, _ in model.selections.values()})
    name_rank = {name: rank for rank, name in enumerate(choices)}
    for (i, name, key, account), (col, seat, route) in model.selections.items():
        tier[col] = seat["q"]
        at = _expiry(model.problem, route, model.problem["now"])
        expiry[col] = 1 / (1 + at / 24) if at < INF else 0
        order[col] = -seat["order"]
        names[col] = -name_rank[key]
    for (i, level), col in model.audits.items():
        p = model.problem["programs"][i]
        current = p.get("current") or {}
        if (p.get("state") == "running" and current.get("audit_level") == level):
            incumbent[col] = 1
        admitted = p.get("audit_levels", [])
        entry = next((a for a in admitted if a["level"] == level), {})
        tier[col] = entry.get("q", 1)
        order[col] = -next((j for j, a in enumerate(admitted) if a["level"] == level), 0)
        names[col] = -sorted(a["level"] for a in admitted).index(level)
    return (("incumbent", incumbent), ("tier", tier), ("expiry", expiry),
            ("speed", model.speed), ("ladder order", order), ("name", names))


# @beacon[
#   id=oc-allocator-plan@ordered_solve,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Keeps the continuous plan tie unchanged and resolves today's choices with incumbent-first passes plus primary-value cleanup inside the existing tie budget; protected floors never move.,
# ]
def _ordered_solve(model, deadline, *, extras_order=DEFAULT_EXTRAS_ORDER):
    """Keep horizon room unchanged; resolve published ties without leaving work on a floor."""
    run = _Run(model, deadline)
    rounding = getattr(model, "room_rounding", {})
    if rounding and not run.phase("plan room rounding", rounding):
        return run
    primary = {}
    for terms in model.primary.values():
        _add(primary, terms)
    if not run.phase("buckets", primary, protect=False):
        return run
    bucket_phase = run.phases[-1]
    for i, terms in model.primary.items():
        if model.problem["programs"][i].get("preview_only"):
            continue
        value = _dot(terms, run.values)
        model.row(value - 1e-6 * max(1.0, abs(value)), INF, terms, f"bucket result floor|{i}",
                  ref=_PlanConstraintRef(ConstraintRefKind.ONE_LOOK_ROOM, program_index=i))
    if model.extras:
        run.backend.release_buckets()
        if extras_order == "queue":
            eligible = sorted({i for i, wid in model.extras},
                              key=lambda i: (model.problem["programs"][i].get("queue_place", i + 1),
                                             model.problem["programs"][i]["key"]))
            for i in eligible:
                if not run.phase(f"extras · {model.problem['programs'][i]['key']}", model.primary[i]):
                    return run
        if not run.phase("primary value", primary):
            return run
    else:
        value = _dot(primary, run.values)
        model.row(value - 1e-6 * max(1.0, abs(value)), INF, primary, "protected primary value",
                  ref=_PlanConstraintRef(ConstraintRefKind.ONE_LOOK_ROOM))
        run.phases.append({**bucket_phase, "name": "primary value",
                           "termination": ("Reused proved bucket optimum" if bucket_phase["proved"] else
                                            "Reused feasible bucket incumbent")})
    run.primary_lines = {i: run.values[col] for i, col in model.lines.items()}
    run.primary_work = {i: sum(run.values[flow["column"]] for flow in model.flow_groups.get((i, 0), []))
                        for i in model.lines}
    for name, objective in (("expiry", model.expiry),):
        if objective and not run.phase(name, objective):
            return run
        if not objective:
            run.phases.append({"name": name, "optimum": 0.0, "bound": 0.0, "proved": True,
                               "status": "proved", "required": name == "expiry",
                               "termination": "Constant objective; no native solve", "protection_tolerance": 1e-6})
    if not _canonicalize(run):
        return run
    if model.relaxed:
        # The horizon's tie point supplies the existing plan-to-look room.
        # Today's published choices are decided by the whole-line stage.
        tie = {}
        for objective, weight in ((model.speed, 1.0), (model.price, 1e-3), (model.order, 1e-6)):
            scale = max((abs(value) for value in objective.values()), default=1.0) or 1.0
            _add(tie, objective, weight / scale)
        overall_deadline = run.deadline
        run.deadline = min(overall_deadline, time.perf_counter() + TIE_SECONDS)
        run.phase("ties (folded)", tie, protect=False)
        run.deadline = overall_deadline
        return run
    overall_deadline = run.deadline
    run.deadline = min(overall_deadline, time.perf_counter() + TIE_SECONDS)
    # A tie chooses seats and audits, never an otherwise weightless line count.
    for i, col in model.lines.items():
        model.row(run.values[col], run.values[col], {col: 1}, f"tie keeps lines|{i}",
                  ref=_PlanConstraintRef(ConstraintRefKind.LINE_INCREASE, program_index=i))
    old_gap = WHOLE_LINE_MIP_GAP if model.whole_line_step else 1e-7
    run.backend.h.setOptionValue("mip_rel_gap", 0.0)
    for name, objective in _tie_preferences(model):
        if not any(objective.values()):
            continue
        scale = max(abs(value) for value in objective.values())
        run.phase(f"ties · {name}", {col: value / scale for col, value in objective.items()})
        if not run.phases[-1]["proved"]:
            break
    # Secondary preferences may use the existing numerical floor. Recover
    # primary value on that same discrete face, without changing the floor.
    run.phase("ties · primary value", primary, protect=False)
    run.backend.h.setOptionValue("mip_rel_gap", old_gap)
    run.deadline = overall_deadline
    return run


def _profiles(model, values, i=None, *, first_only=False, projected_only=False):
    """Expose proposed spend separately from real standing preview commitments."""
    result = {}
    for window in model.problem["windows"]:
        for t, period in enumerate(model.periods):
            if first_only and t:
                break
            mean, atoms = _sum_spend(model, window, {t: 1}, i)
            if projected_only and i is None:
                for pi, program in enumerate(model.problem["programs"]):
                    if program.get("preview_only"):
                        own, _ = _sum_spend(model, window, {t: 1}, pi)
                        _add(mean, own, -1)
                        atoms.pop(pi, None)
            if not mean:
                continue
            mu = max(0.0, _dot(mean, values))
            risk = _Risk(mean, atoms, INF, "profile")
            high = max(mu, _risk_value(risk, values)[0])
            if high > 0:
                result.setdefault(window["id"], []).append({
                    "start": period["start"], "end": period["end"], "mean": mu, "p90": high})
    return result


def _period_output(model, values, i, t):
    period = model.periods[t]
    hours = 0.0
    accepted = 0.0
    work_by_seat = {}
    for flow in model.flow_groups.get((i, t), []):
        amount = max(0.0, values[flow["column"]])
        hours += amount
        accepted += amount * flow["accepted"]
        for name, seat in flow["assignment"].items():
            if model.blocks[i][name]["ladder"] == "implementers":
                work_by_seat[seat["seat"]] = work_by_seat.get(seat["seat"], 0.0) + amount * flow["accepted"]
    value = math.fsum(coef * max(0.0, values[col]) for col, coef in model.cell_value.get((i, t), {}).items())
    lesser = math.fsum(coef * max(0.0, values[col]) for col, coef in model.cell_lesser.get((i, t), {}).items())
    seats = {}
    for (pi, pt, block, seat, account), terms in model.hours.items():
        if pi == i and pt == t:
            amount = max(0.0, _dot(terms, values))
            if amount > 0:
                seats.setdefault(block, {})[f"{seat}|{account}"] = _clean(amount)
    return {**period, "primary_hours": _clean(hours), "accepted_work": _clean(accepted),
            "lesser_choice_work": _clean(lesser), "value": _clean(value),
            "work_by_seat": {key: _clean(value) for key, value in sorted(work_by_seat.items()) if value > 0},
            "seat_hours": seats}


def _elastic_room_targets(model):
    """Remove only target clamps and charge dimensionless overage, never native units together."""
    model.room_rounding, model.room_slacks = {}, {}
    for col, upper in model.room_clamps.items():
        model.upper[col] = upper
    for index, (i, wid, allowance, limit) in model.room_targets.items():
        row = model.rows[index]
        slack = model.var(INF, f"plan room rounding|{i}|{wid}",
                          ref=_PlanVarRef(VariableRefKind.ROOM_ROUNDING_SLACK, program_index=i, window=wid))
        row.terms[slack] = -1
        model.room_rounding[slack] = -1 / (limit if limit > 0 else 1)
        model.room_slacks[i, wid] = {
            "column": slack, "target": allowance, "allowed": row.upper,
            "unit": next(w["unit"] for w in model.problem["windows"] if w["id"] == wid)}


def _funding_obstruction(model, i):
    """Name excluding windows after earlier ranks' forced costs, or the joint funding limits."""
    windows = {w["id"]: w for w in model.problem["windows"]}
    groups = {}
    for (pi, block, _key, _account), (col, _seat, _route) in model.selections.items():
        if model.upper[col] >= 1:
            groups.setdefault((pi, block), []).append(col)
    forced = {}
    for pi in model.lines:
        active = next((col for col, ref in enumerate(model.var_refs)
                       if ref.kind is VariableRefKind.ACTIVE and ref.program_index == pi), None)
        if active is None or model.lower[active] < 1:
            continue
        floor = next((row.lower for row, ref in zip(model.rows, model.row_refs)
                      if ref.kind is ConstraintRefKind.RULE_LINES_FLOOR and ref.program_index == pi), 0)
        for block in model.blocks[pi]:
            forced[pi, block] = floor if model.blocks[pi][block]["ladder"] == "implementers" else 1
    direct = []
    for name in model.blocks[i]:
        choices = [(col, account) for (pi, block, _key, account), (col, _seat, _route)
                   in model.selections.items() if pi == i and block == name and model.upper[col] >= 1]
        failures = []
        for col, account in choices:
            best_order, best_index, excluded = None, None, []
            for index, (row, ref) in enumerate(zip(model.rows, model.row_refs)):
                cost = row.terms.get(col, 0)
                if (cost <= 0 or not math.isfinite(row.upper) or
                        not (row.resource or ref.kind is ConstraintRefKind.REMAINING_SEAT_CAP) or
                        any(value < 0 for value in row.terms.values())):
                    continue
                other = math.fsum(
                    count * min((row.terms.get(term, 0) for term in groups.get(key, [])), default=0)
                    for key, count in forced.items() if key != (i, name))
                if cost + other > row.upper + FEASIBILITY_TOL * _row_scale(row.terms):
                    wid = ref.window if ref.window in windows else None
                    kind = "bucket" if row.bucket else "window" if wid else "seat cap"
                    excluded.append({
                        "kind": kind, "window": wid, "account": account, "row": row.name,
                        "cost": cost, "other_forced_cost": other, "allowance": row.upper})
                    order = (kind != "bucket", wid is None, index)
                    if best_order is None or order < best_order:
                        best_order, best_index = order, len(excluded) - 1
            if best_index is not None:
                failures.append(excluded[best_index])
        if choices and len(failures) == len(choices):
            return {"block": name, "limits": failures, "joint": False}
        direct.extend(failures)
    relevant = sorted({wid for (pi, wid, t), terms in model.spend.items() if pi == i and t == 0 and terms})
    return {"block": None, "limits": direct, "windows": relevant, "joint": True}


# @beacon[
#   id=oc-allocator-plan@yield_forced_activity,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Checks forced activity in rank order against the same physical rows and buckets without plan targets; only unfundable forced lines yield and every probe shares the look deadline, with floors and activations read from closed references instead of labels.,
# ]
def _yield_forced_activity(model, deadline):
    """Retain a positive floor whenever admitted activity fits, never choose a voluntary wait.

    This is a feasibility screen, not another value objective or an Extras
    grant. Earlier ranks keep their admitted floors while later ranks are
    checked. Bucket ceilings and every native row remain in the screen; only
    the plan-to-look targets are absent. A one-line probe also fixes activity
    to one, so a fractional activation cannot conceal an unfunded Conductor.
    """
    floors = {ref.program_index: index for index, (row, ref) in enumerate(zip(model.rows, model.row_refs))
              if ref.kind is ConstraintRefKind.RULE_LINES_FLOOR and ref.program_index is not None and row.lower > 0}
    if not floors:
        return {}
    probe = copy.deepcopy(model)
    for index in probe.room_targets:
        probe.rows[index].upper = INF
    for col, upper in probe.room_clamps.items():
        probe.upper[col] = upper
    for item in getattr(probe, "room_slacks", {}).values():
        probe.upper[item["column"]] = 0
    for index in floors.values():
        probe.rows[index].lower = 0
    changes = {}
    for i, index in floors.items():
        _check_time(deadline, "checking fundable forced activity", model)
        original = model.rows[index].lower
        active = next(col for col, ref in enumerate(probe.var_refs)
                      if ref.kind is VariableRefKind.ACTIVE and ref.program_index == i)
        probe.lower[active] = 1
        proofs = []
        for minimum in dict.fromkeys((original, 1.0)):
            probe.rows[index].lower = minimum
            check = _Run(probe, deadline)
            check.phase("fundable forced activity", {}, protect=False)
            funded = check.values is not None and _feasible(probe, check.values)
            proofs.append({"lines": minimum, "funded": funded, "termination": check.termination,
                           "proved": check.phases[-1]["proved"]})
            if funded:
                if minimum != original:
                    changes[i] = {"from": original, "to": minimum, "proofs": proofs}
                break
            if check.termination != "Infeasible":
                return None
        else:
            changes[i] = {"from": original, "to": 0, "proofs": proofs,
                          "obstruction": _funding_obstruction(probe, i)}
            probe.rows[index].lower = 0
            probe.lower[active] = 0
            probe.upper[probe.lines[i]] = 0
    for i, change in changes.items():
        model.rows[floors[i]].lower = change["to"]
    return changes


def _stage(problem, deadline, *, relaxed, first_room=None, joined=False, canonical_origins=None,
           extras_order=DEFAULT_EXTRAS_ORDER, prune_seats=True, quality_state_cap=48):
    """Yield only an impossible first phase, never reopen later criteria or accepted ties."""
    started = time.perf_counter()
    periods = None if relaxed or joined else problem["periods"][:1]
    model = _build_model(problem, relaxed=relaxed, periods=periods, first_room=first_room,
                         prune_seats=prune_seats, deadline=deadline, quality_state_cap=quality_state_cap)
    model.canonical_origins = canonical_origins
    model.whole_line_step = not relaxed and not joined
    built = time.perf_counter()
    run = _ordered_solve(model, deadline, extras_order=extras_order)
    if ((model.whole_line_step or relaxed) and not run.required_accepted and
            run.termination == "Infeasible" and len(run.phases) == 1 and
            run.phases[0]["name"] == "buckets"):
        failed = run
        if model.whole_line_step:
            _elastic_room_targets(model)
        yielded = _yield_forced_activity(model, deadline)
        if yielded is not None and (model.whole_line_step or yielded):
            model.activity_yields = yielded
            model.failed_target_phase = failed.phases
            run = _ordered_solve(model, deadline, extras_order=extras_order)
            run.cuts += failed.cuts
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


def _stage_proof(model, run):
    return {"required_proved": run.required_proved, "fully_proved": run.complete,
            "required_accepted": run.required_accepted,
            "criteria": run.phases, "shape": _shape(model, run)}


# @beacon[
#   id=oc-allocator-plan@label_formulation,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes capped cells candidate product-error bounds and one existing solver note only when a cap is used; exact JSON stays unchanged and the internal descriptor is always explicit.,
# ]
def _label_formulation(answer, stages, forecast=None):
    """Add sparse cap metadata and one existing solver note, never change exact JSON.

    The noncanonical descriptor is explicit in either case. Sum of the omitted
    first-order losses bounds the candidate's product understatement within
    native precision; it is not a certificate of lost optimal value.
    """
    cells, programs, caps = [], set(), set()
    understatement = 0.0
    has_values = bool(answer.get("schema"))
    for stage, (model, run) in stages.items():
        if model is None:
            continue
        for (i, t, level), record in sorted(model.capped_cells.items()):
            key = model.problem["programs"][i]["key"]
            programs.add(key)
            caps.add(model.quality_state_cap)
            cells.append({"stage": stage, "program": key, "period": t,
                          "start": model.periods[t]["start"], "end": model.periods[t]["end"],
                          "audit_level": level, "ladders": sorted(record["ladders"]),
                          "quality_states": record["quality_states"]})
        values = run.values if run is not None else None
        if values is None:
            has_values = False
            continue
        for (_, t), terms in model.cap_penalties.items():
            # The published two-stage V uses the look's first period plus the
            # plan's future. Backlog trimming can only lower this upper bound.
            if stage == "plan" and "one look" in stages and t == 0:
                continue
            understatement += math.fsum(coef * max(0.0, values[col]) for col, coef in terms.items())
    if not cells:
        return answer
    cap = int(min(caps))
    answer.formulation = f"capped at {cap}"
    bound = math.ceil(max(0.0, understatement) * 1e10) / 1e10 if has_values else None
    answer.setdefault("solver", {}).update(
        formulation=answer.formulation, quality_state_cap=cap,
        capped_programs=sorted(programs), capped_cells=cells,
        quality_loss={"selected_value_understatement_bound": bound,
                      "measured_optimality_loss": None,
                      "unit": "discounted queue-weighted accepted line-hours",
                      "basis": "Omitted first-order losses at this candidate, within native precision; not an optimality gap"})
    if forecast is not None:
        answer["solver"]["quality_cap_forecast"] = dict(forecast)
    note = (f"Solver quality product capped at {cap} states in {len(programs)} "
            f"{'program' if len(programs) == 1 else 'programs'}; exact optimality loss is not measured.")
    answer["notes"] = sorted(set(answer.get("notes", [])) | {note})
    return answer


# @beacon[
#   id=oc-allocator-plan@publish_dormant_choices,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes current admitted open dormant choices and ranks free fallbacks; a positive-hour block without a usable incumbent keeps its already funded native choice and no work or login is re-solved.,
# ]
def _publish_dormant_choices(row, program, model, i, period0):
    """Canonicalize only period-zero choices that the priced work does not use.

    Forecast columns remain untouched: an audit shared with future periods is
    not a decision to change today's dormant program. Unknown current audits
    stay unknown. A funded block's fallback stays native, never a free ranking
    that could not carry its funded hour. This projection chooses no new work
    or login.
    """
    if program.get("state") != "running":
        return
    current = program.get("current") or {}
    idle = period0["primary_hours"] == 0
    blocks = model.blocks[i]
    dormant = [name for name in blocks if idle or not any(
        period0["seat_hours"].get(name, {}).values())]
    native = {name: copy.deepcopy(
        row["role_seats"].get(name.removeprefix("role:")) if blocks[name]["override"] else
        row["seats"].get(blocks[name]["ladder"])) for name in dormant}
    deciding = program.get("rules", model.problem.get("rules", {})).get("deciding_ladders", [])

    def assigned(name):
        block = blocks[name]
        value = (row["role_seats"].get(name.removeprefix("role:")) if block["override"] else
                 row["seats"].get(block["ladder"]))
        return value if isinstance(value, list) else [value] if value else []

    def permitted(name, chosen):
        block = blocks[name]
        families = {_family(s["seat"]) for s in chosen}
        for other, other_block in blocks.items():
            if other == name:
                continue
            opposite = ((block["ladder"] == "implementers" and other_block["ladder"] in deciding) or
                        (block["ladder"] in deciding and other_block["ladder"] == "implementers"))
            if opposite and families & {_family(s["seat"]) for s in assigned(other)}:
                return False
        return True

    def speed(key):
        value = program.get("speed", {}).get(key, 1.0)
        value = value.get("value", 1.0) if isinstance(value, dict) else value
        return value if _number(value) and value > 0 else 1.0

    def prior_choice(name):
        block = blocks[name]
        return ((current.get("role_seats") or {}).get(name.removeprefix("role:")) if block["override"] else
                (current.get("seats") or {}).get(block["ladder"]))

    def prior_is_open(name, prior, candidates):
        for chosen in prior:
            routes = [route for seat, route in candidates if seat["seat"] == chosen["seat"]]
            if not routes:
                return False
            # A known route agent cannot survive solely because the same model
            # has another open provider route. Generic observed cast names
            # still retain their seat identity when their route is not named.
            original = [route for seat in blocks[name].get("seats", [])
                        if seat["seat"] == chosen["seat"] for route in seat.get("routes", [])]
            agent = str(chosen.get("agent") or "").removeprefix("quick-")
            known = any(str(route.get("agent") or "").removeprefix("quick-") == agent for route in original)
            if known and not any(str(route.get("agent") or "").removeprefix("quick-") == agent for route in routes):
                return False
        return bool(prior)

    def publish(name, chosen):
        block = blocks[name]
        if block["override"]:
            row["role_seats"][name.removeprefix("role:")] = chosen
        else:
            row["seats"][block["ladder"]] = chosen

    candidates_by_block = {}
    for name in dormant:
        candidates = [(seat, route) for (pi, b, key, account), (col, seat, route) in model.selections.items()
                      if pi == i and b == name and model.upper[col] > 0]
        candidates_by_block[name] = candidates
        prior = prior_choice(name)
        prior_rows = prior if isinstance(prior, list) else [prior] if prior else []
        if prior_is_open(name, prior_rows, candidates):
            # Compare dormant incumbents together, not against another
            # arbitrary dormant vertex's maker or deciding family.
            publish(name, copy.deepcopy(prior))

    # Restore the maker first, then deciding seats against the published maker.
    # Other funded blocks remain the native choices throughout.
    dormant.sort(key=lambda name: (blocks[name]["ladder"] != "implementers", name))
    for name in dormant:
        block = blocks[name]
        candidates = candidates_by_block[name]
        candidates.sort(key=lambda pair: (
            -pair[0]["q"], _expiry(model.problem, pair[1], model.problem["now"]),
            -speed(pair[0]["seat"]), pair[0]["order"], pair[0]["seat"],
            pair[1]["account"] or ""))
        prior = prior_choice(name)
        prior_rows = prior if isinstance(prior, list) else [prior] if prior else []
        if prior_is_open(name, prior_rows, candidates) and permitted(name, prior_rows):
            chosen = copy.deepcopy(prior)
        elif any(period0["seat_hours"].get(name, {}).values()):
            # There is no usable incumbent, and this is not a free choice:
            # the native point already ranks only rungs that carry the hour.
            publish(name, native[name])
            continue
        else:
            best = next(((s, route) for s, route in candidates if permitted(name, [s])), None)
            if best is None:
                continue
            seat, route = best
            chosen = {"agent": route["agent"], "seat": seat["seat"]}
            if block["ladder"] == "implementers":
                chosen = [{**chosen, "lines": row["lines"]}]
            elif block["override"]:
                chosen = [chosen]
        publish(name, chosen)
    if idle:
        admitted = _options(program)
        level = current.get("audit_level")
        if level is None or any(a["audit_level"] == level for a in admitted):
            row["audit_level"] = level
        elif admitted:
            order = {a["level"]: j for j, a in enumerate(program.get("audit_levels", []))}
            row["audit_level"] = min(admitted, key=lambda a: (
                -a["q"], order.get(a["audit_level"], 0), a["audit_level"]))["audit_level"]
    from oc_allocator_loop import fit_line_counts
    row["seats"] = fit_line_counts(row["seats"], row["lines"])


# @beacon[
#   id=oc-allocator-plan@allocation,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes native work and rounding with incumbent dormant choices; unfundable forced floors retain their ranked waits and no solved work limit or login is changed, and a binding window is read from closed constraint references not debug labels.,
# ]
def _allocation(problem, plan, plan_run, look, look_run, *, method="two-stage", extras_order=DEFAULT_EXTRAS_ORDER):
    """Publish priced work and canonical dormant choices without re-solving a limit."""
    from oc_allocator_loop import (
        allocation_wait, capped_assignments, digest, extras_context, forbidden_assignments, landing,
        patience_words, pool_state, row_template, summary_headline, wait_words, withdrawn_seat_reason)
    from oc_allocator_cockpit import _landing_basis, _when
    from oc_allocator_price import window_stale
    now = problem["now"]
    rows, forecasts, needs = [], {}, []
    previews = {p["key"] for p in problem["programs"] if p.get("preview_only")}
    if previews:
        from oc_allocator_loop import greedy_fill
        illustrated = greedy_fill(problem)
        preview_rows = {r["key"]: r for r in illustrated["programs"] if r["key"] in previews}
    for i, program in enumerate(problem["programs"]):
        if program.get("preview_only"):
            rows.append({**preview_rows[program["key"]], "preview_only": True, "preview_decider": "greedy"})
            forecasts[program["key"]] = []
            continue
        row = row_template(program)
        if program.get("sensitive"):
            row["sensitive"] = {
                "pieces": copy.deepcopy(program["sensitive"]),
                "ladders": copy.deepcopy(program.get("sensitive_ladders") or {}),
                "audit_level": program.get("sensitive_audit_level")}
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
                    for key in ("accepted_work", "primary_hours", "lesser_choice_work", "value"):
                        period[key] = _clean(period[key] * factor)
                    for key in period["work_by_seat"]:
                        period["work_by_seat"][key] = _clean(period["work_by_seat"][key] * factor)
                    for block in period["seat_hours"].values():
                        for key in block:
                            block[key] = _clean(block[key] * factor)
                left -= period["accepted_work"]
        forecasts[program["key"]] = forecast
        rule = program.get("rule", {})
        # Read active native constraints from the proved plan; do not re-solve
        # or let a display projection change any line, seat, or wait deadline.
        bindings = set(row["binding_windows"])
        for window in problem["windows"]:
            wid = window["id"]
            if window_stale(window, now):
                continue
            own = plan.spend.get((i, wid, 0), {})
            used_now = _dot(own, plan_run.values) > 0
            used_later = not row["lines"] and any(
                _dot(plan.spend.get((i, wid, t), {}), plan_run.values) > 0
                for t in range(1, len(plan.periods)))
            if not own or not (used_now or used_later):
                continue
            for constraint, ref in zip(plan.rows, plan.row_refs):
                if (not constraint.resource or constraint.upper >= INF or ref.window != wid or
                        constraint.bucket is not None and constraint.bucket != (i, wid) or
                        not set(own).intersection(constraint.terms)):
                    continue
                # Future-only limits do not explain this look's line or wait.
                if ref.kind in _DATED_WINDOW_BINDING_KINDS:
                    if ref.period_end is not None and ref.period_end > plan.periods[0]["end"]:
                        continue
                elif ref.kind is not ConstraintRefKind.HARD_P90:
                    continue
                activity = _dot(constraint.terms, plan_run.values)
                if abs(constraint.upper - activity) <= VALUE_TOL * max(1.0, abs(constraint.upper)):
                    bindings.add(wid)
            for risk, ref in zip(plan.risks, plan.risk_refs):
                if ref.window != wid or not set(own).intersection(risk.mean):
                    continue
                if (ref.kind in (ConstraintRefKind.ROLLING_P90, ConstraintRefKind.FIRST_USE_P90) and
                        ref.period_end is not None and ref.period_end > plan.periods[0]["end"]):
                    continue
                if abs(risk.upper - _risk_value(risk, plan_run.values)[0]) <= (
                        VALUE_TOL * max(1.0, abs(risk.upper))):
                    bindings.add(wid)
        row["binding_windows"] = sorted(bindings)
        capped = capped_assignments(program, program["current"], problem["windows"])
        removed = forbidden_assignments(program, program["current"]) | capped
        if rule.get("pause"):
            reason = rule["pause"]
            row.update(lines=0, state="halted" if reason == "halt" else "paused",
                       why=rule.get("why") or f"Dan's {reason} rule holds this program",
                       wait=allocation_wait(program, problem["windows"], now))
            if reason == "cap":
                needs.append(f"{program['words']}: {row['why']}")
        elif program.get("hold") and program.get("state") != "running":
            row.update(lines=0, state="held", why="Dan holds its queue place; it is not started or resumed")
        elif row["lines"]:
            row.update(state="starting" if program.get("state") == "queued" else "running",
                       audit_level=max(((look_run.values[col], level) for (pi, level), col in look.audits.items()
                                        if pi == i), default=(0, row["audit_level"]))[1])
            logins = {}
            for (pi, name, key, account), (col, seat, route) in look.selections.items():
                if pi != i or look_run.values[col] <= 0:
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
                    actual = _dot(look.hours.get((i, 0, name, key, account), {}), look_run.values)
                    if actual > 0:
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
            _publish_dormant_choices(row, program, look, i, period0)
            row["why"] = (rule.get("why") + "; " if rule.get("why") else "") + (
                f"{program['class']} uses share {program['share']:.6g}; "
                f"{program['care']} keeps the admitted tiers; plan value precedes expiry and tie preferences")
            if row["lines"] > rule.get("lines", row["lines"]):
                accounts = sorted({w["account"] for w in problem["windows"] if (i, w["id"]) in look.extras})
                cut = set(rule.get("throttle_accounts", []))
                row["extras_accounts"] = sorted(cut) if cut else accounts
                row["extras_restored"] = bool(cut and row["lines"] == program["current"]["lines"])
                row["why"] += "; Extras uses unfilled room that no actionable queued work uses"
            if program.get("care") == "strict":
                row["why"] = "strict keeps the cast as written; " + row["why"]
            if removed:
                row["why"] = withdrawn_seat_reason(program, removed, capped) + "; " + row["why"]
            eligible = sorted({w["account"] for w in problem["windows"] if (i, w["id"]) in look.extras})
            spend = {wid: sum(part["mean"] for part in parts)
                     for wid, parts in _profiles(look, look_run.values, i, first_only=True).items()}
            row.update(extras_context(problem, program, {**row, "extras_accounts": eligible}, spend=spend))
            if row.get("extras"):
                row["extras_accounts"] = sorted(set(row.get("extras_accounts", [])) |
                                                {item["account"] for item in row["extras_context"].values()})
            if period0["primary_hours"] == 0 and program.get("state") == "running":
                row["why"] += "; its running line cap stands while the forecast has no new primary work this period"
        else:
            future_work = next((p for p in future if p["primary_hours"] > 0), None)
            until = future_work["start"] if future_work else None
            why = (f"{program['class']} patience waits for admitted work"
                   if until is not None else "no admitted work fits its bucket inside this horizon")
            candidates = [w for w in problem["windows"] if w["id"] in bindings]
            window = next((w for w in candidates if w.get("resets_at") == until),
                          next(iter(candidates), None))
            wait = allocation_wait(program, problem["windows"], now, window)
            wait["until"] = until  # The solved forecast, not a greedy deadline.
            if removed:
                why = withdrawn_seat_reason(program, removed, capped) + "; " + wait_words(wait)
            if program.get("state") == "queued" and not program.get("start"):
                why = "its queue entry has no start arguments"
                needs.append(f"{program['words']}: missing start arguments (launch mode, authority and model)")
            elif program.get("state") == "queued" and not rule.get("start_pools"):
                why = "its queue turn waits for two unfilled looks on a pool it may use"
            funding = (getattr(look, "activity_yields", {}).get(i) or
                       getattr(plan, "activity_yields", {}).get(i))
            if funding and funding["to"] == 0:
                obstruction = funding["obstruction"]
                limits = obstruction["limits"]
                ids = sorted({item["window"] for item in limits if item.get("window")} or
                             set(obstruction.get("windows", [])))
                reference = next((w for w in problem["windows"] if w["id"] in ids), None)
                wait = allocation_wait(program, problem["windows"], now, reference)
                wait["until"] = until
                bucket = any(item["kind"] == "bucket" for item in limits)
                names = ", ".join(ids)
                if obstruction["joint"]:
                    where = f"its buckets and physical windows together ({names})"
                elif bucket:
                    where = f"its bucket on {names}"
                elif names:
                    where = f"the physical windows {names}"
                else:
                    where = "the remaining permitted routes and seat caps"
                block = (obstruction.get("block") or "").removeprefix("role:").replace("_", " ")
                subject = f"{block} seat" if block else "seat"
                wait.update(reason="bucket" if bucket else wait["reason"],
                            window=reference["id"] if reference else wait.get("window"),
                            account=reference["account"] if reference else wait.get("account"),
                            **{"for": where + " to have room"})
                why = f"no permitted {subject} fits {where}; waits by rank; " + wait_words(wait)
                row["binding_windows"] = sorted(set(row["binding_windows"]) | set(ids))
            row.update(lines=0, state="waiting", why=why,
                       wait=wait)
        row["break_even"] = patience_words(program, problem["language"])
        if program.get("backlog_line_hours") is None:
            row["why"] += "; work is unknown, so the better-tier wait test remains an admission rule"
        if ((program.get("pinned_until") or 0) > now and program.get("pinned_allocation") and
                not _pin_is_forced(problem, program)):
            row["why"] = f"Dan's undo pins the previous allocation until {_when(program['pinned_until'])}"
            row["binding_windows"] = []
        if not look_run.required_proved and row["state"] in ("running", "starting"):
            row["why"] += "; whole line choices are best found, with bounds and gaps recorded"
        if _number(backlog):
            completed = 0.0
            for period in forecast:
                completed += period["accepted_work"]
                if completed >= backlog:
                    row["finish"]["median"] = period["end"]
                    break
        rows.append(row)
    waiting = [{"key": row["key"], **row["wait"]} for row in rows if row.get("wait")]
    events = [(row["wait"]["until"], row["words"], row["wait"]["for"]) for row in rows
              if not row.get("preview_only") and row.get("wait") and _number(row["wait"].get("until"))]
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
                       "lands_basis": _landing_basis(window, now),
                       "state": pool_state(window, now, problem["language"]["defaults"]),
                      "binding": window["id"], "basis": window.get("basis"), "expiring": None})
    event = min(events, default=None)
    stages = (("joined", plan_run),) if method == "joined" else (("plan", plan_run), ("one look", look_run))
    phases = [{**phase, "stage": stage} for stage, run in stages
              for phase in run.phases]
    plan_value = sum(_dot(terms, plan_run.values) for terms in plan.primary.values())
    look_value = sum(_dot(terms, look_run.values) for terms in look.primary.values())
    plan_first_work = sum(_period_output(plan, plan_run.values, i, 0)["value"] for i in range(len(problem["programs"])))
    look_first_work = sum(_period_output(look, look_run.values, i, 0)["value"] for i in range(len(problem["programs"])))
    reconstructed = look_value - look_first_work + sum(
        period["value"] for forecast in forecasts.values() for period in forecast)
    answer = PlanAnswer({
        "schema": "seat-allocation/2", "look": now, "mode": "dry_run", "decider": "solver",
        "inputs_sha256": digest(_jsonable(problem)), "headline": summary_headline(rows, needs),
        "next_change": {"at": event[0], "what": event[1], "why": event[2]} if event else None,
        "pools": pools, "programs": rows, "waiting": waiting, "due_next": [], "needs_you": needs,
        "options": [], "actions": [],
        "notes": sorted(plan.notes | look.notes | {
            f"{p['words']}: {note}" for p in problem["programs"] for note in p.get("notes", [])}),
        "solver": {"method": method, "proved": plan_run.complete and look_run.complete,
                   "status": "proved" if plan_run.complete and look_run.complete else "best_found",
                   "extras_order": extras_order,
                   "required_criteria_proved": plan_run.required_proved and look_run.required_proved,
                   "required_criteria_accepted": plan_run.required_proved and look_run.required_accepted,
                   "whole_line_mip_gap": WHOLE_LINE_MIP_GAP,
                   "whole_line_best_found": not look_run.complete,
                   "proof_scope": ("continuous joined model" if method == "joined" else
                                   "separate continuous plan and whole-line one-look stages, not the joined optimum"),
                   "criteria": phases, "shape": {"plan": _shape(plan, plan_run), "one_look": _shape(look, look_run)},
                   "V": _clean(reconstructed), "plan_V": _clean(plan_value), "one_look_V": _clean(look_value),
                   "first_period_work_value_loss": _clean(plan_first_work - look_first_work),
                   "stage_proofs": {stage: {"required_proved": run.required_proved, "fully_proved": run.complete,
                                            "required_accepted": run.required_accepted}
                                    for stage, run in stages},
                   "canonicalizations": {stage: run.canonicalizations for stage, run in stages},
                   "forecasts": forecasts,
                    "profiles": {p["key"]: {} if p.get("preview_only") else
                                 _profiles(look, look_run.values, i, first_only=True)
                                 for i, p in enumerate(problem["programs"])},
                    "fleet_profiles": _profiles(look, look_run.values, first_only=True, projected_only=True),
                    "plan_profiles": _profiles(plan, plan_run.values, projected_only=True)}})
    yields = {}
    for stage, model in (("plan", plan), ("one look", look)):
        for i, change in getattr(model, "activity_yields", {}).items():
            yields.setdefault(problem["programs"][i]["key"], {})[stage] = change
    if yields:
        answer["solver"]["forced_activity_yields"] = yields
    if getattr(look, "room_slacks", None):
        rounding = []
        for (i, wid), item in sorted(look.room_slacks.items()):
            spent = _dot(look.spend.get((i, wid, 0), {}), look_run.values)
            slack = look_run.values[item["column"]]
            if slack > 0 or spent > item["allowed"]:
                rounding.append({
                    "program": problem["programs"][i]["key"], "window": wid, "unit": item["unit"],
                    "target": _clean(item["target"]), "allowance": _clean(item["allowed"]),
                    "spend": _clean(spent), "over_plan_share": _clean(max(0, spent - item["target"])),
                    "slack": _clean(slack), "used": _clean(max(0, spent - item["allowed"]))})
        answer["solver"]["plan_room_rounding"] = {
            "penalty_basis": "Each overage divided by its own window limit; native units are not added.",
            "rows": rounding, "zero_target_attempt": look.failed_target_phase}
    if previews:
        answer["solver"].update(
            preview_deciders={key: "greedy" for key in sorted(previews)},
            objective_programs=[p["key"] for p in problem["programs"] if not p.get("preview_only")],
            standing_profiles={p["key"]: _profiles(look, look_run.values, i, first_only=True)
                               for i, p in enumerate(problem["programs"])
                               if p.get("preview_only") and p.get("state") == "running"},
            capacity_profiles=_profiles(look, look_run.values, first_only=True))
        answer["notes"].append("Mixed-look preview rows use the greedy fill; only real proposals enter the solver proofs")
    return answer


# @beacon[
#   id=oc-allocator-plan@solve,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Preserves feasible native answers; both stages yield only unfundable forced activity while the whole-line look may round plan targets within the same deadline and unchanged windows and buckets, with typed Cap Lookback and closed solver references carried throughout.,
# ]
def solve(problem: dict, *, time_limit: float = 10.0, method=None, extras_order=None, prune_seats=True,
          quality_state_cap: int = 48) -> dict:
    """Never raise at G1's seam or publish unproved required criteria.

    The continuous plan always proves its required stages. Whole line choices
    may instead be best_found at a one percent gap or a feasible deadline.
    ``required_criteria_accepted`` exposes that amended policy separately from
    ``required_criteria_proved`` and the all-stages ``proved`` flag.
    Native terminations and any canonical wait probes remain in the answer.
    An infeasible first phase may yield only unfundable forced activity, by
    rank, inside the same physical limits and bucket ceilings. The whole-line
    phase may also round the plan's account-local targets; necessary normalized
    slack precedes the existing criteria. Windows and buckets never gain slack.
    Already feasible looks take the unchanged path and keep their exact bytes.
    Mixed-look preview rows use G1's greedy illustration outside the solve;
    their actual running costs and slots remain fixed native commitments.
    ``prune_seats=False`` disables R2 dominance but retains the pre-R2
    coalescing of exact-equivalent free choices, with every incumbent kept.
    Per-cell layered networks retain the exact product up to quality_state_cap.
    If the calibrated exact-size forecast exceeds the configured look budget,
    remaining roles beyond quality_state_cap use conservative first-order
    losses without changing any native constraint. Otherwise the network stays
    exact, even above that state count. Both stages use the same chosen form;
    within-cap answers remain byte-identical to the uncapped network. No cap
    metadata means exact; PlanAnswer.formulation is explicit outside JSON.
    """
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
        extras_order = extras_order or DEFAULT_EXTRAS_ORDER
        if method not in ("joined", "two-stage"):
            return _status("infeasible", f"Unknown solver method: {method}")
        if extras_order not in ("queue", "value"):
            return _status("infeasible", f"Unknown extras order: {extras_order}")
        from oc_allocator_loop import digest
        input_hash = digest(_jsonable(problem))
        deadline = started + time_limit
        problem = _loads(_json(problem))  # canonical dictionary/column order, preserving ladder lists
        problem["programs"].sort(key=lambda p: (p.get("queue_place", 0), p["key"]))
        if not problem.get("periods"):
            return _status("infeasible", "The recorded problem has no periods")
        from oc_allocator_compile import LANGUAGE
        quality_forecast = (_quality_budget(problem, quality_state_cap, LANGUAGE["defaults"]["solve_seconds"],
                                            prune_seats=prune_seats, deadline=deadline)
                            if time.perf_counter() < deadline else {"use_cap": False})
        effective_cap = quality_state_cap if quality_forecast["use_cap"] else INF
        plan, plan_run, timings["plan"] = _stage(
            problem, deadline, relaxed=method != "joined", joined=method == "joined",
            extras_order=extras_order, prune_seats=prune_seats, quality_state_cap=effective_cap)
        if not plan_run.required_proved:
            status = "infeasible" if plan_run.termination == "Infeasible" or (
                plan_run.canonicalizations and not plan_run.canonicalizations[-1]["zeroed"]) else "timeout"
            timings["total_seconds"] = time.perf_counter() - started
            return _label_formulation(
                _status(status, f"The continuous plan could not certify the required answer: {plan_run.termination}",
                        timings, stage="plan", criteria=plan_run.phases, shape=_shape(plan, plan_run),
                        stage_proofs={"plan": _stage_proof(plan, plan_run)}),
                {"plan": (plan, plan_run)}, quality_forecast)
        if method == "joined":
            look, look_run = plan, plan_run
        else:
            room = {(i, window["id"]): max(0.0, _dot(plan.spend.get((i, window["id"], 0), {}), plan_run.values))
                    for i in range(len(problem["programs"])) for window in problem["windows"]}
            origins = {i for i, value in plan_run.primary_work.items() if value == 0}
            look, look_run, timings["one_look"] = _stage(
                problem, deadline, relaxed=False, first_room=room, canonical_origins=origins,
                extras_order=extras_order, prune_seats=prune_seats, quality_state_cap=effective_cap)
            if not look_run.required_accepted:
                status = "infeasible" if look_run.termination == "Infeasible" or (
                    look_run.canonicalizations and not look_run.canonicalizations[-1]["zeroed"]) else "timeout"
                timings["total_seconds"] = time.perf_counter() - started
                return _label_formulation(
                    _status(status, f"The one-look model could not certify the required answer: {look_run.termination}",
                            timings, stage="one look", criteria=look_run.phases, shape=_shape(look, look_run),
                            stage_proofs={"plan": _stage_proof(plan, plan_run),
                                          "one look": _stage_proof(look, look_run)}),
                    {"plan": (plan, plan_run), "one look": (look, look_run)}, quality_forecast)
        answer = _allocation(problem, plan, plan_run, look, look_run, method=method, extras_order=extras_order)
        answer["inputs_sha256"] = input_hash
        timings["total_seconds"] = time.perf_counter() - started
        answer.timings = timings
        stages = {"joined": (plan, plan_run)} if method == "joined" else {
            "plan": (plan, plan_run), "one look": (look, look_run)}
        return _label_formulation(answer, stages, quality_forecast)
    except _SolveTimeout as error:
        timings["total_seconds"] = time.perf_counter() - started
        return _label_formulation(
            _status("timeout", str(error), timings, stage="construction", shape=error.shape),
            {"construction": (error.model, None)})
    except Exception as error:
        # Invalid input or a native solver error is a status, not a crashed look.
        timings["total_seconds"] = time.perf_counter() - started
        return _status("infeasible", f"{type(error).__name__}: {error}", timings)


# @beacon[
#   id=oc-allocator-plan@efficient_set,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prices adjacent class and care choices while preserving compiled exceptions and shares; strict or looser care needs a recompiled variant rather than invented permissions.,
# ]
def efficient_set(problem: dict, program: str, *, variants=None) -> list:
    """Up to four one-word neighbors, with one consequence and launch command.

    Strict and looser care need G2 variants. Filtering other stricter care keeps
    compiled block exceptions. A class change preserves a non-default share;
    equal-valued explicit overrides require a caller's complete variant.
    """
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
    budget = problem["language"]["defaults"]["solve_seconds"]
    baseline = solve(problem, time_limit=budget)
    signatures = set()
    if baseline.get("schema"):
        signatures.add(_json([(r["lines"], r["seats"], r["role_seats"], r["wait"]) for r in baseline["programs"]]))
    from published_source import stable_entry
    launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    results = []
    for field, value, looser in settings:
        key = f"{field}={value}"
        command = (f"bash {launcher} allocator set "
                   f"{shlex.quote(original['key'])} {field} {shlex.quote(value)}")
        if field == "care" and (looser or value == "strict") and key not in variants:
            results.append({"setting": key, "status": "unavailable", "reason": "needs a recompile through G2",
                            "command": command})
            continue
        candidate = copy.deepcopy(variants.get(key, problem))
        p = next(p for p in candidate["programs"] if p["key"] == original["key"])
        p[field] = value
        if key not in variants:
            if field == "class":
                if p["share"] == language["classes"][original["class"]]["share"]:
                    p["share"] = language["classes"][value]["share"]
                p["patience_hours"] = language["classes"][value]["patience_hours"]
            else:
                importance = language["care"][value]["importance"]
                p["importance"] = importance
                for block in list(p["ladders"].values()) + list(p.get("role_overrides", {}).values()):
                    if block.get("strict") or block.get("care", original["care"]) != original["care"]:
                        continue
                    block["seats"] = [s for s in block["seats"] if s.get("rating", 1) + importance <= 11]
                if not p.get("audit_strict"):
                    p["audit_levels"] = [a for a in p.get("audit_levels", []) if
                                         language["tiers"][a["tier"]]["rating"] + importance <= 11]
        answer = solve(candidate, time_limit=candidate["language"]["defaults"]["solve_seconds"])
        if answer.get("schema") != "seat-allocation/2":
            results.append({"setting": key, "status": answer["status"], "reason": answer["detail"],
                            "command": command})
            continue
        signature = _json([(r["lines"], r["seats"], r["role_seats"], r["wait"]) for r in answer["programs"]])
        if signature in signatures:
            continue
        signatures.add(signature)
        row = next(r for r in answer["programs"] if r["key"] == original["key"])
        work = sum(period["accepted_work"] for period in answer["solver"]["forecasts"][original["key"]])
        lesser = sum(period["lesser_choice_work"] for period in answer["solver"]["forecasts"][original["key"]])
        waits = [f"{r['words']} waits {(r['wait']['until'] - candidate['now']) / 3600:.2f} h"
                 if _number(r["wait"].get("until")) else f"{r['words']} waits for {r['wait']['for']}"
                 for r in answer["programs"] if r.get("wait")]
        room = _room_left(candidate, answer)
        room_words = ", ".join(f"{r['window']}: {r['amount']:.3g} {r['unit']}" if r["amount"] is not None else
                               f"{r['window']}: unmeasured" for r in room) or "no dated reset inside the horizon"
        finish = (datetime.fromtimestamp(row["finish"]["median"]).astimezone().strftime("%Y-%m-%d %H:%M %Z")
                  if row["finish"]["median"] is not None else
                  "unknown work" if p.get("backlog_line_hours") is None else "not fully scheduled")
        results.append({"setting": key, "status": "solved",
                        "consequence": f"{value}: {row['lines']} lines now; {work:.2f} accepted line-hours in this horizon; "
                                       f"{100 * lesser / work if work else 0:.2f}% with a lower-tier choice; "
                                       f"priced room left to reset {room_words}; "
                                       f"{'; '.join(waits) if waits else 'nobody waits'}; finish forecast {finish}",
                        "command": command, "as_of": problem["now"], "allocation": answer})
    return results


def _room_left(problem, allocation):
    """Native room left in the priced forecast; unknown cost is never zero."""
    from oc_allocator_price import window_scope_matches, window_stale
    result = []
    for window in problem["windows"]:
        if (not _bucket(window) or window["kind"] == "cash_day" or window["resets_at"] <= problem["now"] or
                window["resets_at"] > problem["now"] + problem["horizon_hours"] * 3600):
            continue
        unknown = (window_stale(window, problem["now"]) or
                   not _number(window.get("used")) or not _number(window.get("limit")))
        spent = 0.0
        for program in problem["programs"]:
            blocks = _blocks(program)
            for period in allocation["solver"]["forecasts"][program["key"]]:
                overlap = max(0, min(period["end"], window["resets_at"]) - period["start"])
                if not overlap:
                    continue
                fraction = overlap / (period["end"] - period["start"])
                for name, hours_by_seat in period["seat_hours"].items():
                    ladder = blocks[name]["ladder"]
                    for seat_account, hours in hours_by_seat.items():
                        key, account = _seat_account(seat_account)
                        if account != window["account"] or hours <= 0:
                            continue
                        if not window_scope_matches(window, key):
                            continue
                        cell = _typed_prices(program.get("prices", {}), key, ladder).get(window["id"])
                        if cell is None or not _number(cell.get("mean")):
                            unknown = True
                        else:
                            spent += hours * cell["mean"] * fraction
        reserve = float(window.get("reserve_per_day") or 0) * (window["resets_at"] - problem["now"]) / 86400
        amount = (None if unknown else max(0.0, problem["language"]["defaults"]["aim"] * window["limit"] -
                                           window["used"] - reserve - spent))
        result.append({"window": window["id"], "account": window["account"], "amount": amount,
                       "unit": window["unit"], "label": "unmeasured" if unknown else "forecast"})
    return result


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
    parser.add_argument("--extras-order", choices=("queue", "value"), default=DEFAULT_EXTRAS_ORDER)
    parser.add_argument("--json", action="store_true", help="JSON is also the default output")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    try:
        problem = json.loads(Path(args.file).read_text(encoding="utf-8"))
        answer = solve(problem, time_limit=args.time_limit, method=args.method, extras_order=args.extras_order)
    except (OSError, ValueError) as error:
        answer = _status("infeasible", str(error))
    text = _json(answer)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    print(_json({"timings": answer.timings}), file=sys.stderr)
    return 0 if answer.get("schema") == "seat-allocation/2" else 2
