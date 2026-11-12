#!/usr/bin/env python3
"""The seat allocator's deterministic fit: ``oc.sh allocator solve --file problem.json``.

Design page 2 [ap:F2VZM6] is the specification. The allocator agent writes one ``seat-allocation-problem/1`` file:
the pools and their rates, each program's run levels and the agents allowed for each seat kind, the couplings and
the weights. This script finds the fits that hold every cap, ranks them and prints a ``seat-allocation-solution/1``
answer: ``solved`` with named scenarios, ``no_solution`` with what is short and the relaxations that would close it,
or ``too_complex`` with the best fit found so far and what to fix.

Pure and standard library only: no clock, meter, program or network is read for the fit (``now`` is the file's),
and the same input gives byte-identical output. The node budget is the limit; the wall clock is only a backstop,
and the answer says ``"deterministic": false`` when it was the one that fired. An agent name resolves to its pool
through its agent file's ``model:`` line and the providers' model families in ``oc_subscriptions.py``.
The ``pools`` and ``check`` verbs are later jobs.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

SCHEMA_IN = "seat-allocation-problem/1"
SCHEMA_OUT = "seat-allocation-solution/1"
SOLVER_VERSION = "1.0"
AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents" / "agent"
DEFAULT_NODE_LIMIT = 2_000_000
DEFAULT_TIME_LIMIT = 20.0
DEFAULT_HORIZON = 24.0
DEFAULT_AIM = {"low": 0.80, "target": 0.85, "high": 0.90, "hard": 0.95}
COLD_BELOW = 0.70                     # page 1 §3: a pool projected under 70% is cold
TERMS = ("progress", "pacing", "preference", "stability")
DEFAULT_WEIGHTS = {"progress": 0.50, "pacing": 0.30, "preference": 0.15, "stability": 0.05}
FASTEST = (0.80, 0.10, 0.05, 0.05)
THRIFTY = (0.20, 0.50, 0.25, 0.05)
SEAT_ORDER = ("conductor", "deciding", "exhaustive", "implementer", "recon", "consolidator", "navigator",
              "test_analyst", "helper")
RULES = {"no_chinese": frozenset({"deepseek", "glm", "kimi", "qwen"})}
FAMILY_KEYS = (("claude", ("claude", "anthropic")), ("gpt", ("gpt", "openai")), ("deepseek", ("deepseek",)),
               ("glm", ("glm", "z-ai", "zai")), ("kimi", ("kimi", "moonshot")), ("qwen", ("qwen",)),
               ("grok", ("grok", "x-ai", "xai")), ("gemini", ("gemini", "google")))
COUPLING_KINDS = ("max_seats", "different_family", "same_agent", "max_programs_running", "requires")
MICRO = 1_000_000                     # every spend is an integer in millionths of its pool's unit
RELAXATION_CANDIDATES = 16
EXIT = {"solved": 0, "no_solution": 3, "too_complex": 4}
_REQUIRED = object()


class ProblemError(ValueError):
    """The problem file is malformed; the message names the field."""


# ----------------------------------------------------------------------------------------------- validation helpers

def _show(value) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + "..."


def _fail(where: str, detail: str) -> ProblemError:
    return ProblemError(f"{where}: {detail}")


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _keys(obj, allowed, where: str) -> dict:
    if not isinstance(obj, dict):
        raise _fail(where, f"must be an object, not {_show(obj)}")
    extra = sorted(set(obj) - set(allowed) - {"note"})
    if extra:
        raise _fail(f"{where}.{extra[0]}", f"unknown field (this version reads {', '.join(sorted(allowed))})")
    return obj


def _number(obj: dict, key: str, where: str, default=_REQUIRED, *, minimum=None, above=None, maximum=None) -> float:
    if key not in obj:
        if default is _REQUIRED:
            raise _fail(f"{where}.{key}", "missing")
        return default
    value = obj[key]
    if not _is_num(value):
        raise _fail(f"{where}.{key}", f"must be a number, not {_show(value)}")
    if minimum is not None and value < minimum:
        raise _fail(f"{where}.{key}", f"must be at least {minimum}, not {value}")
    if above is not None and value <= above:
        raise _fail(f"{where}.{key}", f"must be greater than {above}, not {value}")
    if maximum is not None and value > maximum:
        raise _fail(f"{where}.{key}", f"must be at most {maximum}, not {value}")
    return float(value)


def _text(obj: dict, key: str, where: str, default=_REQUIRED) -> str:
    if key not in obj:
        if default is _REQUIRED:
            raise _fail(f"{where}.{key}", "missing")
        return default
    value = obj[key]
    if not isinstance(value, str) or not value.strip():
        raise _fail(f"{where}.{key}", f"must be a non-empty string, not {_show(value)}")
    return value


def _flag(obj: dict, key: str, where: str) -> bool:
    value = obj.get(key, False)
    if not isinstance(value, bool):
        raise _fail(f"{where}.{key}", f"must be true or false, not {_show(value)}")
    return value


def _when(value, where: str) -> datetime:
    if not isinstance(value, str):
        raise _fail(where, f"must be an ISO date-time string, not {_show(value)}")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise _fail(where, f"cannot read {_show(value)} as an ISO date-time") from None
    if moment.tzinfo is None:
        raise _fail(where, f"{_show(value)} has no time zone (write it in UTC, ending in Z)")
    return moment.astimezone(timezone.utc)


def _count(value: float):
    return int(value) if float(value).is_integer() else round(value, 3)


# ----------------------------------------------------------------------------------------------- agents and clocks

_MODEL_LINE = re.compile(r"^model:\s*(\S+)\s*$", re.M)
_AGENT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


class Agents:
    """Agent name → model, read once per name from ``agents/agent/‹name›.md``'s ``model:`` line."""

    def __init__(self, directory: Path | str = AGENTS_DIR):
        self.directory = Path(directory)
        self._models: dict[str, str] = {}

    def model(self, name, where: str) -> str:
        if isinstance(name, str) and name in self._models:
            return self._models[name]
        if not isinstance(name, str) or not _AGENT_NAME.fullmatch(name):
            raise _fail(where, f"{_show(name)} is not an agent name")
        path = self.directory / f"{name}.md"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise _fail(where, f"unknown agent {name!r}: there is no {path}") from None
        front = text
        if text.startswith("---"):
            end = text.find("\n---", 3)
            front = text[3:end] if end > 0 else text
        found = _MODEL_LINE.search(front)
        if not found:
            raise _fail(where, f"agent {name!r} has no model: line in {path}")
        self._models[name] = found.group(1).split("#", 1)[0]
        return self._models[name]


def model_family(model: str) -> str:
    """The model's maker family (claude, gpt, deepseek, glm, kimi, qwen, grok, gemini), whatever route it takes."""
    name = model.split("#", 1)[0].lower()
    last = name.rsplit("/", 1)[-1]
    for text in (last, name):
        for family, keys in FAMILY_KEYS:
            if any(key in text for key in keys):
                return family
    parts = name.split("/")
    return parts[-2] if len(parts) > 1 else last


def provider_families() -> dict[str, tuple[str, ...]]:
    """Each fixed provider's model-id prefixes, from ``oc_subscriptions`` (the ledger provider's live in settings)."""
    import oc_subscriptions as subs
    return {provider: tuple(subs._static_capabilities(provider, None)["model_families"])
            for provider in subs.PROVIDERS if provider != "ledger"}


_CLOCK = re.compile(r"(weekdays|weekends|daily)\s+(.+?)\s+UTC", re.I)
_RANGE = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")
_DAYS = {"weekdays": (0, 1, 2, 3, 4), "weekends": (5, 6), "daily": (0, 1, 2, 3, 4, 5, 6)}


def _parse_clock(value, where: str) -> tuple:
    texts = [value] if isinstance(value, str) else value
    if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
        raise _fail(where, 'must be a clock such as "weekdays 06:00-10:00 UTC", or a list of them')
    windows = []
    for text in texts:
        found = _CLOCK.fullmatch(text.strip())
        if not found:
            raise _fail(where, f'cannot read {_show(text)}: write "weekdays|weekends|daily HH:MM-HH:MM[, HH:MM-HH:MM] UTC"')
        for part in found.group(2).split(","):
            span = _RANGE.fullmatch(part.strip())
            if not span:
                raise _fail(where, f"cannot read the window {_show(part.strip())} (HH:MM-HH:MM)")
            h1, m1, h2, m2 = map(int, span.groups())
            if h1 > 24 or h2 > 24 or m1 > 59 or m2 > 59 or (h1 == 24 and m1) or (h2 == 24 and m2):
                raise _fail(where, f"{_show(part.strip())} is not a time of day")
            start, end = h1 * 60 + m1, h2 * 60 + m2
            if start == end:
                raise _fail(where, f"{_show(part.strip())} is an empty window")
            windows.append((_DAYS[found.group(1).lower()], start, end))
    return tuple(windows)


def _peak_minutes(windows: tuple, start: datetime, end: datetime) -> float:
    """Minutes of [start, end) inside the clock's windows (a window past midnight belongs to the day it starts)."""
    spans = []
    day = (start - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        for days, a, b in windows:
            if day.weekday() in days:
                lo = max(day + timedelta(minutes=a), start)
                hi = min(day + timedelta(minutes=b if b > a else b + 1440), end)
                if lo < hi:
                    spans.append((lo, hi))
        day += timedelta(days=1)
    spans.sort()
    total, cur = 0.0, None
    for lo, hi in spans:
        if cur is None or lo > cur[1]:
            if cur is not None:
                total += (cur[1] - cur[0]).total_seconds()
            cur = [lo, hi]
        else:
            cur[1] = max(cur[1], hi)
    if cur is not None:
        total += (cur[1] - cur[0]).total_seconds()
    return total / 60.0


# ----------------------------------------------------------------------------------------------- the model

@dataclass
class Pool:
    index: int
    id: str
    group: str
    unit: str
    where: str
    limit: float | None
    used: float
    budget: float | None
    reset: datetime | None
    hours: float                       # to the reset (a budget pool: the horizon)
    tail: float                        # spend per hour outside this allocation (Managers, quick jobs, running seats)
    five: tuple | None                 # (limit, used)
    max_seats: int | None
    peak: tuple | None                 # (windows, multiplier, clock text)
    worth: float
    families: tuple
    line_cap: int = 0                  # horizon spend (millionths) that lands the pool on its line at reset
    hard_cap: int = 0                  # horizon spend that lands it on its hard cap (a budget pool: the budget)
    base: float = 0.0                  # projected fraction at reset with no planned seats
    per_micro: float = 0.0             # projected fraction added per millionth of horizon spend
    weight: float = 0.0                # its share of the pacing term


@dataclass
class Group:
    index: int
    name: str
    unit: str
    pools: list
    families: tuple
    peak_minutes: float
    off_minutes: float
    multiplier: float
    clock: str | None
    hard_cap: int = 0
    five_room: int | None = None       # 5 × (worst hour of planned seats) may use this much of a five-hour window
    five_limit: float | None = None
    seat_cap: int | None = None
    over_scale: float = 1.0            # horizon spend that is 100% of the group's allotment (normalises overage)


@dataclass
class Option:
    parts: tuple                       # ((agent, count), ...)
    sitout: bool                       # sits out the peak hours of its peak pools
    effects: tuple                     # ((group, low, mid, high, worst peak hour, worst off-peak hour, seats), ...)
    agent_seats: tuple                 # ((agent index, seats), ...)
    speed: float                       # Σ count × speed × share of the horizon it runs
    pref: float                        # Σ count × prefer
    agents: tuple
    families: frozenset
    rowkey: tuple                      # ((agent, count in thousandths), ...) for stability
    gain: float = 0.0                  # the most pacing this option can add: its mid spend × each group's steepest slope


@dataclass
class Row:
    kind: str
    count: float
    options: list
    current: tuple | None = None
    max_speed: float = 0.0
    max_pref: float = 0.0
    max_mid: tuple = ()
    max_gain: float = 0.0


@dataclass
class Level:
    name: str
    value: float
    postponed: bool
    rows: list
    coef: float = 0.0                  # priority × value ÷ seats: a row's speed contribution counts this much
    base: float = 0.0                  # priority × value of a level with no seats
    feasible: bool = True
    pairs: list = field(default_factory=list)   # per row: [(earlier row index, coupling kind)]
    suf_speed: list = field(default_factory=list)
    suf_pref: list = field(default_factory=list)
    suf_count: list = field(default_factory=list)
    suf_mid: list = field(default_factory=list)
    suf_gain: list = field(default_factory=list)
    best: float = 0.0


@dataclass
class Program:
    index: int
    id: str
    name: str
    priority: float
    must_run: bool
    may_postpone: bool
    rules: tuple
    levels: list
    order: list                        # level indices, fastest first
    relaxed_order: list                # level indices, slowest first (the relaxed solve hunts for least overage)
    current_level: str | None = None
    best: float = 0.0


@dataclass
class Model:
    problem: dict
    now: datetime
    horizon: float
    aim: dict
    pools: list
    groups: list
    programs: list
    agent_names: list
    agent_info: dict
    weights: tuple
    has_current: bool
    seat_couplings: list               # (kind 'group'|'agent', index, max)
    max_running: int | None
    requires_at: list                  # per program index: [(b, a)] checked when the later of the two is placed
    couplings: list
    warnings: list
    rates: dict
    best_total: float = 0.0
    fut_speed: list = field(default_factory=list)
    fut_mid: list = field(default_factory=list)
    fut_gain: list = field(default_factory=list)
    fut_pref: list = field(default_factory=list)
    paced: bool = False

    def key(self, snap) -> tuple:
        """What makes two fits different: each program's run level and each row's agents (not counts or peak mode)."""
        out = []
        for prog, (li, choice) in zip(self.programs, snap):
            level = prog.levels[li]
            out.append((level.name, tuple((row.kind, row.options[oi].agents) for row, oi in zip(level.rows, choice))))
        return tuple(out)


def _validate_aim(problem: dict) -> dict:
    raw = problem.get("aim", {})
    _keys(raw, DEFAULT_AIM, "aim")
    aim = {name: _number(raw, name, "aim", DEFAULT_AIM[name], above=0, maximum=1) for name in DEFAULT_AIM}
    if not aim["low"] <= aim["target"] <= aim["high"] <= aim["hard"]:
        raise _fail("aim", "needs low ≤ target ≤ high ≤ hard")
    return aim


def _validate_pools(problem: dict, now: datetime, horizon: float, families: dict) -> tuple[list, list]:
    raw = problem.get("pools")
    if not isinstance(raw, list) or not raw:
        raise _fail("pools", "must be a non-empty list")
    allowed = {"id", "group", "unit", "limit", "used", "resets_at", "budget", "tail_per_hour", "five_hour", "peak",
               "max_seats", "model_families", "monthly_price"}
    pools, seen = [], set()
    for index, row in enumerate(raw):
        where = f"pools[{index}]"
        _keys(row, allowed, where)
        pool_id = _text(row, "id", where)
        if pool_id in seen:
            raise _fail(f"{where}.id", f"{pool_id!r} appears twice")
        seen.add(pool_id)
        group = _text(row, "group", where)
        unit = _text(row, "unit", where)
        tail = _number(row, "tail_per_hour", where, 0.0, minimum=0)
        if "budget" in row:
            for key in ("limit", "used", "resets_at"):
                if key in row:
                    raise _fail(f"{where}.{key}", "a pool has either a budget, or a limit, used and resets_at")
            budget = _number(row, "budget", where, minimum=0)
            limit, used, reset, hours = None, 0.0, None, horizon
        else:
            budget = None
            limit = _number(row, "limit", where, above=0)
            used = _number(row, "used", where, minimum=0)
            if "resets_at" not in row:
                raise _fail(f"{where}.resets_at", "missing (a pool with a limit needs its reset)")
            reset = _when(row["resets_at"], f"{where}.resets_at")
            hours = (reset - now).total_seconds() / 3600.0
            if hours <= 0:
                raise _fail(f"{where}.resets_at", f"{row['resets_at']} is not after now ({problem['now']}): read the meter again")
        five = None
        if "five_hour" in row:
            spec = _keys(row["five_hour"], {"limit", "used"}, f"{where}.five_hour")
            five = (_number(spec, "limit", f"{where}.five_hour", above=0),
                    _number(spec, "used", f"{where}.five_hour", 0.0, minimum=0))
        peak = None
        if "peak" in row:
            spec = _keys(row["peak"], {"clock", "multiplier"}, f"{where}.peak")
            if "clock" not in spec:
                raise _fail(f"{where}.peak.clock", "missing")
            windows = _parse_clock(spec["clock"], f"{where}.peak.clock")
            multiplier = _number(spec, "multiplier", f"{where}.peak", minimum=1)
            clock = spec["clock"] if isinstance(spec["clock"], str) else ", ".join(spec["clock"])
            peak = (windows, multiplier, clock)
        max_seats = None
        if "max_seats" in row:
            value = row["max_seats"]
            if type(value) is not int or value < 0:
                raise _fail(f"{where}.max_seats", f"must be a whole number of seats, not {_show(value)}")
            max_seats = value
        if "model_families" in row:
            fams = row["model_families"]
            if not isinstance(fams, list) or not fams or not all(isinstance(f, str) and f.endswith("/") and len(f) > 1
                                                               for f in fams):
                raise _fail(f"{where}.model_families", 'must be a list of model-id prefixes such as ["opencode-go/"]')
            pool_families = tuple(fams)
        elif group in families:
            pool_families = families[group]
        else:
            raise _fail(f"{where}.group", f"{group!r} is not a provider this script knows ({', '.join(sorted(families))}); "
                        "give the pool its model_families (capabilities.model_families in oc.sh usage --json)")
        worth = _number(row, "monthly_price", where, None, minimum=0) if "monthly_price" in row else None
        pools.append(Pool(index, pool_id, group, unit, where, limit, used, budget, reset, hours, tail, five,
                          max_seats, peak, worth, pool_families))
    paced = [p for p in pools if p.limit is not None]
    priced = [p for p in paced if p.worth is not None]
    if priced and len(priced) != len(paced):
        missing = next(p for p in paced if p.worth is None)
        raise _fail(f"{missing.where}.monthly_price", "give monthly_price on every pool with a limit, or on none")
    for p in paced:
        p.worth = p.worth if priced else 1.0
    for p in pools:
        if p.limit is None:
            p.worth = 0.0
    return pools, paced


def _build_groups(pools: list, now: datetime, horizon: float, aim: dict) -> list:
    names = sorted({p.group for p in pools})
    groups, owner = [], {}
    end = now + timedelta(hours=horizon)
    for gi, name in enumerate(names):
        members = sorted((p for p in pools if p.group == name),
                         key=lambda p: (p.reset is None, p.reset or now, p.id))
        units = {p.unit for p in members}
        if len(units) > 1:
            odd = next(p for p in members if p.unit != members[0].unit)
            raise _fail(f"{odd.where}.unit", f"group {name!r} mixes units {', '.join(sorted(units))}")
        peaks = {(p.peak[2], p.peak[1]) if p.peak else None for p in members}
        if len(peaks) > 1:
            odd = next(p for p in members if ((p.peak[2], p.peak[1]) if p.peak else None) != (
                (members[0].peak[2], members[0].peak[1]) if members[0].peak else None))
            raise _fail(f"{odd.where}.peak", f"every pool of group {name!r} needs the same peak clock")
        fams = tuple(sorted({f for p in members for f in p.families}))
        for prefix in fams:
            if prefix in owner and owner[prefix] != name:
                raise _fail(f"{members[0].where}.group", f"model prefix {prefix!r} belongs to groups {owner[prefix]!r} and {name!r}")
            owner[prefix] = name
        total = horizon * 60.0
        peak = members[0].peak
        pk = _peak_minutes(peak[0], now, end) if peak else 0.0
        group = Group(gi, name, members[0].unit, members, fams, pk, total - pk,
                      peak[1] if peak else 1.0, peak[2] if peak else None)
        scale = 0.0
        for p in members:
            if p.limit is not None:
                share = MICRO * horizon / p.hours
                room_line = aim["target"] * p.limit - p.used - p.tail * p.hours
                room_hard = aim["hard"] * p.limit - p.used - p.tail * p.hours
                p.line_cap = int(math.floor(max(0.0, room_line) * share))
                p.hard_cap = max(p.line_cap, int(math.floor(max(0.0, room_hard) * share)))
                p.base = (p.used + p.tail * p.hours) / p.limit
                p.per_micro = p.hours / (horizon * MICRO * p.limit)
                scale += p.limit * share
            else:
                p.hard_cap = p.line_cap = int(math.floor(max(0.0, p.budget - p.tail * horizon) * MICRO))
                scale += max(p.budget, 1e-9) * MICRO
            group.hard_cap += p.hard_cap
        group.over_scale = scale or 1.0
        rooms = [(int(math.floor((p.five[0] - 5 * p.tail) * MICRO)), p.five[0]) for p in members if p.five]
        if rooms:
            group.five_room, group.five_limit = min(rooms)
        caps = [p.max_seats for p in members if p.max_seats is not None]
        group.seat_cap = min(caps) if caps else None
        groups.append(group)
    return groups


def _validate_rates(problem: dict, agents: Agents) -> dict:
    raw = problem.get("rates")
    if not isinstance(raw, list):
        raise _fail("rates", "must be a list")
    rates = {}
    for index, row in enumerate(raw):
        where = f"rates[{index}]"
        _keys(row, {"agent", "seat", "per_hour", "speed"}, where)
        agent = _text(row, "agent", where)
        agents.model(agent, f"{where}.agent")
        seat = _text(row, "seat", where)
        if "per_hour" not in row:
            raise _fail(f"{where}.per_hour", "missing")
        per = _keys(row["per_hour"], {"low", "mid", "high"}, f"{where}.per_hour")
        low, mid, high = (_number(per, k, f"{where}.per_hour", minimum=0) for k in ("low", "mid", "high"))
        if not low <= mid <= high:
            raise _fail(f"{where}.per_hour", "needs low ≤ mid ≤ high")
        speed = _number(row, "speed", where, 1.0, above=0)
        if (agent, seat) in rates:
            raise _fail(where, f"a second rate for {agent} as {seat}")
        rates[(agent, seat)] = (low, mid, high, speed)
    return rates


def _seat_sort(kinds) -> list:
    rank = {kind: i for i, kind in enumerate(SEAT_ORDER)}
    return sorted(kinds, key=lambda k: (rank.get(k, len(SEAT_ORDER)), k))


# @beacon[
#   id=oc-allocator@build_model,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Validate a seat-allocation-problem/1 file loudly (each error names its field) and normalise it: agents to pools through their model line, rates to integer horizon spends with peak and sit-out-peak options, canonical orders and the bound tables.,
# ]
def build_model(problem: dict, agents: Agents | None = None, families: dict | None = None) -> Model:
    """Validate the problem and normalise it into the canonical, integer form the search runs on (§7.1–7.2)."""
    agents = agents or Agents()
    families = provider_families() if families is None else families
    _keys(problem, {"schema", "now", "horizon_hours", "aim", "pools", "rates", "programs", "couplings", "weights",
                    "current"}, "problem")
    if problem.get("schema") != SCHEMA_IN:
        raise _fail("schema", f"must be {SCHEMA_IN!r}, not {_show(problem.get('schema'))}")
    if "now" not in problem:
        raise _fail("now", "missing (the fit reads no clock: give the time of the meter readings)")
    now = _when(problem["now"], "now")
    horizon = _number(problem, "horizon_hours", "problem", DEFAULT_HORIZON, above=0, maximum=24 * 62)
    aim = _validate_aim(problem)
    pools, paced = _validate_pools(problem, now, horizon, families)
    groups = _build_groups(pools, now, horizon, aim)
    worth = sum(p.worth for p in paced)
    for p in paced:
        p.weight = p.worth / worth if worth > 0 else 1.0 / len(paced)
    by_prefix = sorted(((prefix, g) for g in groups for prefix in g.families), key=lambda x: -len(x[0]))
    rates = _validate_rates(problem, agents)

    agent_names: list[str] = []
    agent_info: dict[str, dict] = {}

    def resolve(name: str, where: str) -> tuple[int, Group, str]:
        model = agents.model(name, where)
        group = next((g for prefix, g in by_prefix if model.startswith(prefix)), None)
        if group is None:
            raise _fail(where, f"agent {name!r} ({model}) draws on no pool in this problem: add a pool for its "
                        f"provider, or remove the option")
        if name not in agent_info:
            agent_info[name] = {"model": model, "pool": group.name, "family": model_family(model)}
            agent_names.append(name)
        return agent_names.index(name), group, model_family(model)

    raw_programs = problem.get("programs")
    if not isinstance(raw_programs, list) or not raw_programs:
        raise _fail("programs", "must be a non-empty list")
    warnings: list[str] = []
    staged, seen = [], set()
    for pi, raw in enumerate(raw_programs):
        where = f"programs[{pi}]"
        _keys(raw, {"id", "name", "priority", "must_run", "may_postpone", "rules", "levels", "seats"}, where)
        pid = _text(raw, "id", where)
        if pid in seen:
            raise _fail(f"{where}.id", f"{pid!r} appears twice")
        seen.add(pid)
        name = _text(raw, "name", where, pid)
        priority = _number(raw, "priority", where, minimum=0)
        must_run, may_postpone = _flag(raw, "must_run", where), _flag(raw, "may_postpone", where)
        if must_run and may_postpone:
            raise _fail(f"{where}.may_postpone", "a must_run program cannot be postponed")
        rules = raw.get("rules", [])
        if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
            raise _fail(f"{where}.rules", "must be a list of rule names")
        for ri, rule in enumerate(rules):
            if rule not in RULES:
                raise _fail(f"{where}.rules[{ri}]", f"unknown rule {rule!r} (this version knows {', '.join(RULES)})")
        forbidden = frozenset().union(*(RULES[r] for r in rules)) if rules else frozenset()
        seats = raw.get("seats")
        if not isinstance(seats, dict):
            raise _fail(f"{where}.seats", "must be an object of seat kinds")
        allowed: dict[str, tuple[str, list]] = {}
        for kind in _seat_sort(seats):
            swhere = f"{where}.seats.{kind}"
            spec = _keys(seats[kind], {"options", "mix"}, swhere)
            mix = spec.get("mix", "single")
            if mix not in ("single", "split_at_capacity"):
                raise _fail(f"{swhere}.mix", f"must be single or split_at_capacity, not {_show(mix)}")
            options = spec.get("options")
            if not isinstance(options, list) or not options:
                raise _fail(f"{swhere}.options", "must be a non-empty list")
            kept, names = [], set()
            for oi, option in enumerate(options):
                owhere = f"{swhere}.options[{oi}]"
                _keys(option, {"agent", "prefer"}, owhere)
                agent = _text(option, "agent", owhere)
                if agent in names:
                    raise _fail(f"{owhere}.agent", f"{agent!r} is listed twice")
                names.add(agent)
                prefer = _number(option, "prefer", owhere, 1.0, minimum=0, maximum=1)
                family = model_family(agents.model(agent, f"{owhere}.agent"))
                if family in forbidden:
                    warnings.append(f"{name} {kind}: {agent} refused by rules {', '.join(rules)}")
                    continue
                if (agent, kind) not in rates:
                    raise _fail(f"{owhere}.agent", f"no rate for {agent} as {kind}: add it to rates")
                index, group, family = resolve(agent, f"{owhere}.agent")
                kept.append((agent, prefer, index, group, family))
            kept.sort(key=lambda o: (-o[1], o[0]))
            allowed[kind] = (mix, kept)
        levels_raw = raw.get("levels")
        if not isinstance(levels_raw, list) or not levels_raw:
            raise _fail(f"{where}.levels", "must be a non-empty list")
        levels, level_names = [], set()
        for li, lraw in enumerate(levels_raw):
            lwhere = f"{where}.levels[{li}]"
            _keys(lraw, {"name", "value", "seats"}, lwhere)
            lname = _text(lraw, "name", lwhere)
            if lname in level_names or lname == "postponed":
                raise _fail(f"{lwhere}.name", f"{lname!r} is taken" if lname != "postponed" else
                            "postponed is the level may_postpone adds")
            level_names.add(lname)
            value = _number(lraw, "value", lwhere, minimum=0)
            lseats = lraw.get("seats", {})
            if not isinstance(lseats, dict):
                raise _fail(f"{lwhere}.seats", "must be an object of seat counts")
            counts = []
            for kind in _seat_sort(lseats):
                count = _number(lseats, kind, f"{lwhere}.seats", minimum=0)
                if count == 0:
                    continue
                if kind not in allowed:
                    raise _fail(f"{lwhere}.seats.{kind}", f"no seats.{kind} options for {name}")
                counts.append((kind, count))
            levels.append((lname, value, counts))
        staged.append((pid, name, priority, must_run, may_postpone, tuple(rules), allowed, levels))

    staged.sort(key=lambda s: (-s[2], s[0]))
    current_raw = problem.get("current")
    current: dict[str, dict] = {}
    if current_raw is not None:
        _keys(current_raw, {"programs", "name", "score", "accounts", "pools", "changes_from_current", "needs_dan",
                            "weights", "same_as"}, "current")
        rows = current_raw.get("programs", [])
        if not isinstance(rows, list):
            raise _fail("current.programs", "must be a list")
        for ci, row in enumerate(rows):
            cwhere = f"current.programs[{ci}]"
            _keys(row, {"id", "name", "level", "rows", "off_peak"}, cwhere)
            cid = _text(row, "id", cwhere)
            crows = row.get("rows", {})
            if not isinstance(crows, dict):
                raise _fail(f"{cwhere}.rows", "must be an object of seat kinds")
            parsed = {}
            for kind, agents_map in crows.items():
                if not isinstance(agents_map, dict) or not all(_is_num(v) for v in agents_map.values()):
                    raise _fail(f"{cwhere}.rows.{kind}", "must map agent names to seat counts")
                parsed[kind] = tuple(sorted((a, int(round(v * 1000))) for a, v in agents_map.items() if v))
            current[cid] = {"level": _text(row, "level", cwhere), "rows": parsed}
        for cid in sorted(set(current) - {s[0] for s in staged}):
            warnings.append(f"current names {cid}, which is not a program in this problem")

    G = len(groups)
    steepest = [max((p.weight * p.per_micro / aim["low"] for p in g.pools if p.limit is not None), default=0.0)
                for g in groups]
    programs = []
    for index, (pid, name, priority, must_run, may_postpone, rules, allowed, levels) in enumerate(staged):
        built = []
        cur = current.get(pid)
        for lname, value, counts in levels:
            rows = [_build_row(kind, count, allowed[kind], rates, groups, horizon) for kind, count in counts]
            built.append(Level(lname, value, False, rows))
        if may_postpone:
            built.append(Level("postponed", 0.0, True, []))
        for level in built:
            total = sum(r.count for r in level.rows)
            level.coef = priority * level.value / total if total > 0 else 0.0
            level.base = priority * level.value if total == 0 and not level.postponed else 0.0
            level.feasible = all(r.options for r in level.rows)
            for row in level.rows:
                row.current = cur["rows"].get(row.kind, ()) if cur else None
                for o in row.options:
                    o.gain = sum(effect[2] * steepest[effect[0]] for effect in o.effects)
                if row.options:
                    row.max_gain = max(o.gain for o in row.options)
                    row.max_speed = max(o.speed for o in row.options)
                    row.max_pref = max(o.pref for o in row.options)
                    row.max_mid = tuple(max(_effect(o, g)[1] for o in row.options) for g in range(G))
                else:
                    row.max_mid = (0,) * G
            n = len(level.rows)
            level.suf_speed, level.suf_pref, level.suf_count = [0.0] * (n + 1), [0.0] * (n + 1), [0.0] * (n + 1)
            level.suf_mid = [(0,) * G] * (n + 1)
            level.suf_gain = [0.0] * (n + 1)
            for j in range(n - 1, -1, -1):
                row = level.rows[j]
                level.suf_speed[j] = level.suf_speed[j + 1] + level.coef * row.max_speed
                level.suf_pref[j] = level.suf_pref[j + 1] + row.max_pref
                level.suf_count[j] = level.suf_count[j + 1] + row.count
                level.suf_mid[j] = tuple(a + b for a, b in zip(level.suf_mid[j + 1], row.max_mid))
                level.suf_gain[j] = level.suf_gain[j + 1] + row.max_gain
            level.best = level.base + level.suf_speed[0]
        order = sorted(range(len(built)), key=lambda i: (built[i].postponed, -built[i].value, built[i].name))
        relaxed = sorted(range(len(built)), key=lambda i: (not built[i].postponed, built[i].value, built[i].name))
        prog = Program(index, pid, name, priority, must_run, may_postpone, rules, built, order, relaxed,
                       cur["level"] if cur else None)
        prog.best = max((lv.best for lv in built if lv.feasible), default=0.0)
        programs.append(prog)

    model = Model(problem, now, horizon, aim, pools, groups, programs, agent_names, agent_info, (), bool(current),
                  [], None, [[] for _ in programs], [], warnings, rates)
    _validate_couplings(problem, model, resolve)
    model.weights = _weights(problem.get("weights"), "weights")
    model.paced = bool(paced)
    n = len(programs)
    model.fut_speed = [0.0] * (n + 1)
    model.fut_mid = [(0,) * G] * (n + 1)
    model.fut_gain = [0.0] * (n + 1)
    model.fut_pref = [None] * (n + 1)
    for i in range(n - 1, -1, -1):
        prog = programs[i]
        model.fut_speed[i] = model.fut_speed[i + 1] + prog.best
        feasible = [lv for lv in prog.levels if lv.feasible]
        most = tuple(max((lv.suf_mid[0][g] for lv in feasible), default=0) for g in range(G))
        model.fut_mid[i] = tuple(a + b for a, b in zip(model.fut_mid[i + 1], most))
        model.fut_gain[i] = model.fut_gain[i + 1] + max((lv.suf_gain[0] for lv in feasible), default=0.0)
        prefs = [o.pref / r.count for lv in feasible for r in lv.rows for o in r.options]
        candidates = [x for x in (model.fut_pref[i + 1], max(prefs) if prefs else None) if x is not None]
        model.fut_pref[i] = max(candidates) if candidates else None
    model.best_total = model.fut_speed[0]
    return model


def _effect(option: Option, g: int) -> tuple:
    for effect in option.effects:
        if effect[0] == g:
            return effect[1:]
    return (0, 0, 0, 0, 0, 0)


def _build_row(kind: str, count: float, allowed: tuple, rates: dict, groups: list, horizon: float) -> Row:
    """Expand one seat row's options (§7.1): singles, split_at_capacity mixes (each agent with the next in preference
    order, whole seats on the first), and a sit-out-peak twin of each option that draws on a pool with a peak clock."""
    mix, kept = allowed
    combos = [((agent, count),) for agent, *_ in kept]
    if mix == "split_at_capacity" and count > 1:
        whole = math.ceil(count - 1e-9)
        for a in range(len(kept) - 1):
            for k in range(whole - 1, 0, -1):
                combos.append(((kept[a][0], float(k)), (kept[a + 1][0], count - k)))
    info = {agent: (prefer, index, group, family) for agent, prefer, index, group, family in kept}
    options = []
    for parts in combos:
        peaky = any(info[a][2].peak_minutes > 0 for a, _ in parts)
        for sitout in ((False, True) if peaky else (False,)):
            options.append(_build_option(kind, parts, sitout, info, rates, horizon))
    rank = {agent: i for i, (agent, *_rest) in enumerate(kept)}
    options.sort(key=lambda o: (-round(o.pref / count, 9), o.sitout, tuple((rank[a], -c) for a, c in o.parts)))
    return Row(kind, count, options)


def _build_option(kind: str, parts: tuple, sitout: bool, info: dict, rates: dict, horizon: float) -> Option:
    total_minutes = horizon * 60.0
    per_group: dict[int, list] = {}
    agent_seats: dict[int, int] = {}
    speed = pref = 0.0
    for agent, count in parts:
        prefer, index, group, _family = info[agent]
        low, mid, high, agent_speed = rates[(agent, kind)]
        quiet = sitout and group.peak_minutes > 0
        hours = (group.off_minutes + (0.0 if quiet else group.multiplier * group.peak_minutes)) / 60.0
        active = group.off_minutes / total_minutes if quiet else 1.0
        seats = math.ceil(count - 1e-9)
        hour_hi = count * high * MICRO
        worst_peak = 0 if quiet else int(round(hour_hi * (group.multiplier if group.peak_minutes > 0 else 1.0)))
        effect = per_group.setdefault(group.index, [0, 0, 0, 0, 0, 0])
        effect[0] += int(round(count * low * hours * MICRO))
        effect[1] += int(round(count * mid * hours * MICRO))
        effect[2] += int(round(count * high * hours * MICRO))
        effect[3] += worst_peak
        effect[4] += int(round(hour_hi))
        effect[5] += seats
        agent_seats[index] = agent_seats.get(index, 0) + seats
        speed += count * agent_speed * active
        pref += count * prefer
    effects = tuple((g, *values) for g, values in sorted(per_group.items()))
    agents = tuple(sorted({a for a, _ in parts}))
    families = frozenset(info[a][3] for a in agents)
    rowkey = tuple(sorted((a, int(round(c * 1000))) for a, c in parts))
    return Option(tuple(parts), sitout, effects, tuple(sorted(agent_seats.items())), speed, pref, agents, families,
                  rowkey)


def _weights(raw, where: str) -> tuple:
    if raw is None:
        values = tuple(DEFAULT_WEIGHTS[t] for t in TERMS)
    else:
        _keys(raw, TERMS, where)
        values = tuple(_number(raw, t, where, DEFAULT_WEIGHTS[t], minimum=0) for t in TERMS)
    total = sum(values)
    if total <= 0:
        raise _fail(where, "at least one weight must be above 0")
    return tuple(v / total for v in values)


def _validate_couplings(problem: dict, model: Model, resolve) -> None:
    raw = problem.get("couplings", [])
    if not isinstance(raw, list):
        raise _fail("couplings", "must be a list")
    index_of = {p.id: p.index for p in model.programs}
    groups = {g.name: g.index for g in model.groups}
    for ci, row in enumerate(raw):
        where = f"couplings[{ci}]"
        if not isinstance(row, dict):
            raise _fail(where, "must be an object")
        kind = row.get("kind")
        if kind not in COUPLING_KINDS:
            raise _fail(f"{where}.kind", f"must be one of {', '.join(COUPLING_KINDS)}, not {_show(kind)}")
        if kind == "max_seats":
            _keys(row, {"kind", "group", "agent", "max"}, where)
            cap = row.get("max")
            if type(cap) is not int or cap < 0:
                raise _fail(f"{where}.max", f"must be a whole number of seats, not {_show(cap)}")
            if ("group" in row) == ("agent" in row):
                raise _fail(where, "give exactly one of group or agent")
            if "group" in row:
                if row["group"] not in groups:
                    raise _fail(f"{where}.group", f"no pool has group {_show(row['group'])}")
                model.seat_couplings.append(("group", groups[row["group"]], cap))
                text = f"at most {cap} {row['group']} seats"
            else:
                agent = _text(row, "agent", where)
                index, _group, _family = resolve(agent, f"{where}.agent")
                model.seat_couplings.append(("agent", index, cap))
                text = f"at most {cap} {agent} seats"
        elif kind in ("different_family", "same_agent"):
            _keys(row, {"kind", "program", "seats"}, where)
            pid = _text(row, "program", where)
            if pid not in index_of:
                raise _fail(f"{where}.program", f"{pid!r} is not a program in this problem")
            prog = model.programs[index_of[pid]]
            seats = row.get("seats")
            if not isinstance(seats, list) or len(seats) != 2 or seats[0] == seats[1]:
                raise _fail(f"{where}.seats", "must name two different seat kinds")
            for si, kind_name in enumerate(seats):
                if not any(r.kind == kind_name for lv in prog.levels for r in lv.rows):
                    raise _fail(f"{where}.seats[{si}]", f"{_show(kind_name)} is not a seat in any level of {prog.name}")
            for level in prog.levels:
                if not level.pairs:
                    level.pairs = [[] for _ in level.rows]
                at = {r.kind: j for j, r in enumerate(level.rows)}
                if seats[0] in at and seats[1] in at:
                    first, second = sorted((at[seats[0]], at[seats[1]]))
                    level.pairs[second].append((first, kind))
            text = f"{prog.name} {seats[0]} and {seats[1]} " + ("on different families" if kind == "different_family"
                                                                 else "on the same agent")
        elif kind == "max_programs_running":
            _keys(row, {"kind", "max"}, where)
            cap = row.get("max")
            if type(cap) is not int or cap < 0:
                raise _fail(f"{where}.max", f"must be a whole number of programs, not {_show(cap)}")
            model.max_running = cap if model.max_running is None else min(model.max_running, cap)
            text = f"at most {cap} programs running"
        else:
            _keys(row, {"kind", "program", "requires"}, where)
            b, a = _text(row, "program", where), _text(row, "requires", where)
            for key, pid in (("program", b), ("requires", a)):
                if pid not in index_of:
                    raise _fail(f"{where}.{key}", f"{pid!r} is not a program in this problem")
            if a == b:
                raise _fail(f"{where}.requires", "a program cannot require itself")
            bi, ai = index_of[b], index_of[a]
            model.requires_at[max(ai, bi)].append((bi, ai))
            text = f"{model.programs[bi].name} runs only if {model.programs[ai].name} does"
        model.couplings.append({"index": ci, "kind": kind, "text": text})
    for prog in model.programs:
        for level in prog.levels:
            if not level.pairs:
                level.pairs = [[] for _ in level.rows]


# ----------------------------------------------------------------------------------------------- the scorer

def _band_score(x: float, low: float, high: float) -> float:
    if x < low:
        return max(0.0, 1.0 - (low - x) / low)
    if x > high:
        return max(0.0, 1.0 - 2.0 * (x - high) / low)
    return 1.0


def route(group: Group, load: int) -> list:
    """Split a group's horizon spend over its logins: earliest reset first to each line, then to each hard cap."""
    out, rest = [], load
    for p in group.pools:
        give = min(rest, p.line_cap)
        out.append(give)
        rest -= give
    for k, p in enumerate(group.pools):
        give = min(rest, p.hard_cap - out[k])
        out[k] += give
        rest -= give
    if rest > 0:
        out[-1] += rest
    return out


# @beacon[
#   id=oc-allocator@Scorer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The four-term score of §5 and its upper bounds: progress (priority × level value × agent speed over the best possible), pacing (each pool's projection at reset against the 80–90% band, twice as steep above, weighted by monthly price), preference and stability.,
# ]
class Scorer:
    """The four terms of a fit (§5): progress, pacing, preference and stability, each from 0 to 1."""

    def __init__(self, model: Model):
        self.m = model
        self.low, self.high = model.aim["low"], model.aim["high"]

    def pacing(self, mids: list) -> float:
        if not self.m.paced:
            return 1.0
        total = 0.0
        for g, group in enumerate(self.m.groups):
            alloc = route(group, mids[g])
            for p, x in zip(group.pools, alloc):
                if p.limit is not None:
                    total += p.weight * _band_score(p.base + x * p.per_micro, self.low, self.high)
        return total

    def pacing_bound(self, mids: list, more: tuple) -> float:
        """The best pacing any completion can reach when each group may still gain up to ``more``."""
        if not self.m.paced:
            return 1.0
        total = 0.0
        for g, group in enumerate(self.m.groups):
            a0, a1 = route(group, mids[g]), route(group, mids[g] + more[g])
            for p, x0, x1 in zip(group.pools, a0, a1):
                if p.limit is None:
                    continue
                y0, y1 = p.base + x0 * p.per_micro, p.base + x1 * p.per_micro
                if y1 < self.low:
                    total += p.weight * _band_score(y1, self.low, self.high)
                elif y0 > self.high:
                    total += p.weight * _band_score(y0, self.low, self.high)
                else:
                    total += p.weight
        return total

    def terms(self, snap) -> tuple:
        """Score one complete fit from scratch, summing in the search's own order so the floats agree."""
        m = self.m
        mids = [0] * len(m.groups)
        prog = pnum = pden = 0.0
        su = st = 0
        for p, (li, choice) in zip(m.programs, snap):
            level = p.levels[li]
            prog += level.base
            su += 1 if p.current_level == level.name else 0
            st += 1
            for row, oi in zip(level.rows, choice):
                opt = row.options[oi]
                prog += level.coef * opt.speed
                pnum += opt.pref
                pden += row.count
                su += 1 if opt.rowkey == row.current else 0
                st += 1
                for effect in opt.effects:
                    mids[effect[0]] += effect[2]
        return self.combine((prog, pnum, pden, su, st), mids)

    def combine(self, acc: tuple, mids: list) -> tuple:
        m = self.m
        progress = acc[0] / m.best_total if m.best_total > 0 else 1.0
        preference = acc[1] / acc[2] if acc[2] > 0 else 0.0
        stability = (acc[3] / acc[4] if acc[4] else 1.0) if m.has_current else 1.0
        return (progress, self.pacing(mids), preference, stability)


def _total(weights: tuple, terms: tuple) -> float:
    return weights[0] * terms[0] + weights[1] * terms[1] + weights[2] * terms[2] + weights[3] * terms[3]


# ----------------------------------------------------------------------------------------------- the search

@dataclass
class _Entry:
    score: float
    seq: int
    key: tuple
    snap: tuple
    terms: tuple


class _TopK:
    """The best K fits under one weighting, distinct by run levels or row agents; ties keep the earlier fit."""

    def __init__(self, k: int):
        self.k = k
        self.items: list[_Entry] = []

    @property
    def threshold(self) -> float:
        return self.items[-1].score if len(self.items) >= self.k else -math.inf

    def offer(self, entry: _Entry) -> None:
        for i, item in enumerate(self.items):
            if item.key == entry.key:
                if entry.score > item.score:
                    self.items[i] = entry
                    self.items.sort(key=lambda e: (-e.score, e.seq))
                return
        if len(self.items) < self.k:
            self.items.append(entry)
        elif entry.score > self.items[-1].score:
            self.items[-1] = entry
        else:
            return
        self.items.sort(key=lambda e: (-e.score, e.seq))


# @beacon[
#   id=oc-allocator@Search,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The exact branch-and-bound of §7: depth-first over programs in priority order (levels fastest first), then each level's seat rows (most preferred option first) with running sums per pool group for the hard cap, the five-hour window and the seat cap; keeps the best K per weighting; the node budget is the limit, the clock a backstop. relaxed=True prices the caps instead (least overage, for no_solution).,
# ]
class Search:
    """One branch-and-bound pass over a model. Exact mode keeps the best fits per weighting; relaxed mode the least
    overage of the caps (couplings and rules stay hard)."""

    def __init__(self, model: Model, weightings: list, keep: list, node_limit: int, deadline: float,
                 relaxed: bool = False, clock=time.monotonic):
        self.m = model
        self.scorer = Scorer(model)
        self.lists = [(w, _TopK(k)) for w, k in zip(weightings, keep)]
        self.relaxed = relaxed
        self.limit, self.deadline, self.clock = node_limit, deadline, clock
        G = len(model.groups)
        self.lo, self.mid, self.hi = [0] * G, [0] * G, [0] * G
        self.ipk, self.ioff, self.seats = [0] * G, [0] * G, [0] * G
        self.agent_seats = [0] * len(model.agent_names)
        self.levels = [None] * len(model.programs)
        self.choice: list = [[] for _ in model.programs]
        self.runs = [False] * len(model.programs)
        self.running = 0
        self.pace_ub = [1.0] * (len(model.programs) + 1)     # per program frame: the per-pool pacing bound
        self.pace_now = [0.0] * (len(model.programs) + 1)    # and the exact pacing when its level was chosen
        self.nodes = 0
        self.leaves = 0
        self.abort: str | None = None
        self.pending = -math.inf
        self.best = None                  # relaxed: (overage, score, snap, terms)

    def run(self) -> "Search":
        self._program(0, (0.0, 0.0, 0.0, 0, 0, 0.0))
        return self

    @property
    def complete(self) -> bool:
        return self.abort is None

    def _tick(self) -> bool:
        if self.abort:
            return True
        if self.nodes >= self.limit:
            self.abort = "node_limit"
            return True
        self.nodes += 1
        if not self.nodes & 1023 and self.clock() > self.deadline:
            self.abort = "time_limit"
            return True
        return False

    # -- state

    def _apply(self, opt: Option, sign: int) -> None:
        for g, lo, mid, hi, ipk, ioff, seats in opt.effects:
            self.lo[g] += sign * lo
            self.mid[g] += sign * mid
            self.hi[g] += sign * hi
            self.ipk[g] += sign * ipk
            self.ioff[g] += sign * ioff
            self.seats[g] += sign * seats
        for a, seats in opt.agent_seats:
            self.agent_seats[a] += sign * seats

    def _fits(self, opt: Option) -> bool:
        if not self.relaxed:
            groups = self.m.groups
            for effect in opt.effects:
                g = effect[0]
                group = groups[g]
                if self.hi[g] > group.hard_cap:
                    return False
                if group.five_room is not None and 5 * max(self.ipk[g], self.ioff[g]) > group.five_room:
                    return False
                if group.seat_cap is not None and self.seats[g] > group.seat_cap:
                    return False
        for kind, index, cap in self.m.seat_couplings:
            if (self.seats[index] if kind == "group" else self.agent_seats[index]) > cap:
                return False
        return True

    def overage(self) -> float:
        """How far the planned seats run past every cap, each as a fraction of what it caps (relaxed mode)."""
        total = 0.0
        for g, group in enumerate(self.m.groups):
            if self.hi[g] > group.hard_cap:
                total += (self.hi[g] - group.hard_cap) / group.over_scale
            if group.five_room is not None:
                worst = 5 * max(self.ipk[g], self.ioff[g])
                if worst > group.five_room:
                    total += (worst - group.five_room) / (group.five_limit * MICRO)
            if group.seat_cap is not None and self.seats[g] > group.seat_cap:
                total += (self.seats[g] - group.seat_cap) / max(1, group.seat_cap)
        return total

    def _pair_ok(self, i: int, level: Level, j: int, opt: Option) -> bool:
        for other, kind in level.pairs[j]:
            prior = level.rows[other].options[self.choice[i][other]]
            if kind == "different_family" and opt.families & prior.families:
                return False
            if kind == "same_agent" and opt.agents != prior.agents:
                return False
        return True

    def _level_ok(self, i: int, level: Level) -> bool:
        runs = not level.postponed
        if runs and self.m.max_running is not None and self.running + 1 > self.m.max_running:
            return False
        for b, a in self.m.requires_at[i]:
            rb = runs if b == i else self.runs[b]
            ra = runs if a == i else self.runs[a]
            if rb and not ra:
                return False
        return True

    # -- bounds

    def _bound(self, i: int, level: Level, j: int, acc: tuple) -> tuple:
        m = self.m
        progress = ((acc[0] + level.suf_speed[j] + m.fut_speed[i + 1]) / m.best_total) if m.best_total > 0 else 1.0
        a, b, future = acc[1] + level.suf_pref[j], acc[2] + level.suf_count[j], m.fut_pref[i + 1]
        if b > 0:
            preference = a / b if future is None else max(a / b, future)
        else:
            preference = future if future is not None else 0.0
        if not m.has_current or i + 1 < len(m.programs):
            stability = 1.0
        else:
            rest = len(level.rows) - j
            stability = (acc[3] + rest) / (acc[4] + rest) if acc[4] + rest else 1.0
        pacing = min(self.pace_ub[i], self.pace_now[i] + acc[5] + level.suf_gain[j] + m.fut_gain[i + 1])
        return (progress, pacing, preference, stability)

    def _worth(self, terms: tuple) -> bool:
        if self.relaxed:
            if self.best is None:
                return True
            over = round(self.overage(), 9)
            if over != self.best[0]:
                return over < self.best[0]
            return _total(self.lists[0][0], terms) > self.best[1] + 1e-9
        for weights, top in self.lists:
            if _total(weights, terms) > top.threshold + 1e-9:
                return True
        return False

    def _probe(self, terms: tuple) -> None:
        """After the budget fires: remember the best an unexplored branch could still reach."""
        if not self.relaxed:
            self.pending = max(self.pending, _total(self.lists[0][0], terms))

    # -- the depth-first search

    def _program(self, i: int, acc: tuple) -> None:
        m = self.m
        if i == len(m.programs):
            self._leaf(acc)
            return
        prog = m.programs[i]
        for li in (prog.relaxed_order if self.relaxed else prog.order):
            level = prog.levels[li]
            if not level.feasible or not self._level_ok(i, level):
                continue
            probing = self._tick()
            runs = not level.postponed
            self.levels[i], self.runs[i] = li, runs
            self.running += runs
            self.choice[i] = [0] * len(level.rows)
            child = (acc[0] + level.base, acc[1], acc[2],
                     acc[3] + (1 if prog.current_level == level.name else 0), acc[4] + 1, 0.0)
            more = tuple(x + y for x, y in zip(level.suf_mid[0], m.fut_mid[i + 1]))
            self.pace_ub[i] = self.scorer.pacing_bound(self.mid, more)
            self.pace_now[i] = self.scorer.pacing(self.mid)
            terms = self._bound(i, level, 0, child)
            if probing:
                self._probe(terms)
            elif self._worth(terms):
                self._row(i, level, 0, child)
            self.running -= runs
            self.levels[i], self.runs[i] = None, False

    def _row(self, i: int, level: Level, j: int, acc: tuple) -> None:
        if j == len(level.rows):
            self._program(i + 1, acc)
            return
        row = level.rows[j]
        choice = self.choice[i]
        for oi, opt in enumerate(row.options):
            if level.pairs[j] and not self._pair_ok(i, level, j, opt):
                continue
            probing = self._tick()
            self._apply(opt, 1)
            if self._fits(opt):
                choice[j] = oi
                child = (acc[0] + level.coef * opt.speed, acc[1] + opt.pref, acc[2] + row.count,
                         acc[3] + (1 if opt.rowkey == row.current else 0), acc[4] + 1, acc[5] + opt.gain)
                terms = self._bound(i, level, j + 1, child)
                if probing:
                    self._probe(terms)
                elif self._worth(terms):
                    self._row(i, level, j + 1, child)
            self._apply(opt, -1)

    def _leaf(self, acc: tuple) -> None:
        self.leaves += 1
        terms = self.scorer.combine(acc, self.mid)
        snap = tuple((li, tuple(ch)) for li, ch in zip(self.levels, self.choice))
        if self.relaxed:
            over = round(self.overage(), 9)
            score = round(_total(self.lists[0][0], terms), 9)
            if self.best is None or over < self.best[0] or (over == self.best[0] and score > self.best[1]):
                self.best = (over, score, snap, terms)
            return
        key = None
        for weights, top in self.lists:
            score = round(_total(weights, terms), 9)
            if score > top.threshold:
                key = key or self.m.key(snap)
                top.offer(_Entry(score, self.leaves, key, snap, terms))


# ----------------------------------------------------------------------------------------------- the answer

_LOADS = ("lo", "mid", "hi", "ipk", "ioff", "seats")


def _add(model: Model, loads: dict, opt: Option, sign: int) -> None:
    for effect in opt.effects:
        for name, value in zip(_LOADS, effect[1:]):
            loads[name][effect[0]] += sign * value
    for a, seats in opt.agent_seats:
        loads["agent"][a] += sign * seats


def _loads(model: Model, snap) -> dict:
    out = {name: [0] * len(model.groups) for name in _LOADS}
    out["agent"] = [0] * len(model.agent_names)
    for prog, (li, choice) in zip(model.programs, snap):
        level = prog.levels[li]
        for row, oi in zip(level.rows, choice):
            _add(model, out, row.options[oi], 1)
    return out


def _blocked(model: Model, loads: dict, opt: Option) -> list:
    """What refuses one more option on top of ``loads``: pool group names, then coupling texts ([] = it fits)."""
    _add(model, loads, opt, 1)
    out = []
    for effect in opt.effects:
        g = effect[0]
        group = model.groups[g]
        if (loads["hi"][g] > group.hard_cap
                or (group.five_room is not None and 5 * max(loads["ipk"][g], loads["ioff"][g]) > group.five_room)
                or (group.seat_cap is not None and loads["seats"][g] > group.seat_cap)):
            out.append(group.name)
    for (kind, index, cap), coupling in zip(model.seat_couplings,
                                            [c for c in model.couplings if c["kind"] == "max_seats"]):
        if (loads["seats"][index] if kind == "group" else loads["agent"][index]) > cap:
            out.append(f"coupling: {coupling['text']}")
    _add(model, loads, opt, -1)
    return out


def _refusals(model: Model, snap, loads: dict) -> tuple[set, list]:
    """Which pool groups refuse a better fit (a faster level, a more preferred agent), and what more room would buy.

    A faster level is tried greedily, each row on the most preferred option that still fits; a level that cannot be
    placed that way names the groups that refused it. The answer is a hint for the agent, not a second search."""
    binding: set = set()
    needs = []
    running = sum(1 for prog, (li, _c) in zip(model.programs, snap) if not prog.levels[li].postponed)
    for i, (prog, (li, choice)) in enumerate(zip(model.programs, snap)):
        level = prog.levels[li]
        for j, (row, oi) in enumerate(zip(level.rows, choice)):
            if oi == 0:
                continue
            _add(model, loads, row.options[oi], -1)
            for better in row.options[:oi]:
                binding.update(g for g in _blocked(model, loads, better) if not g.startswith("coupling"))
            _add(model, loads, row.options[oi], 1)
        faster = prog.order[:prog.order.index(li)]
        for row, oi in zip(level.rows, choice):
            _add(model, loads, row.options[oi], -1)
        for fi in reversed(faster):
            target = prog.levels[fi]
            if not target.feasible:
                continue
            refused, placed = [], []
            if level.postponed and model.max_running is not None and running + 1 > model.max_running:
                refused.append(f"coupling: at most {model.max_running} programs running")
            for row in target.rows:
                chosen = next((opt for opt in row.options if not _blocked(model, loads, opt)), None)
                if chosen is None:
                    for opt in row.options:
                        refused.extend(_blocked(model, loads, opt))
                    continue
                _add(model, loads, chosen, 1)
                placed.append(chosen)
            for opt in placed:
                _add(model, loads, opt, -1)
            pools = sorted({r for r in refused if not r.startswith("coupling")})
            binding.update(pools)
            if pools and model.best_total > 0:
                now = level.base + level.coef * sum(row.options[oi].speed for row, oi in zip(level.rows, choice))
                gain = (target.best - now) / model.best_total
                needs.append(f"{prog.name} to {target.name}: refused by the room on {', '.join(pools)} "
                             f"(+{gain:.2f} progress)")
                break
        for row, oi in zip(level.rows, choice):
            _add(model, loads, row.options[oi], 1)
    return binding, needs


def _units(micro: float) -> float:
    return round(micro / MICRO, 3)


def _pools_out(model: Model, loads: dict, binding: set) -> list:
    aim, out = model.aim, []
    for group in model.groups:
        g = group.index
        routed = {name: route(group, loads[name][g]) for name in ("lo", "mid", "hi")}
        worst = 5 * max(loads["ipk"][g], loads["ioff"][g])
        for k, p in enumerate(group.pools):
            spend = {name: routed[key][k] for name, key in (("low", "lo"), ("mid", "mid"), ("high", "hi"))}
            row = {"id": p.id, "group": group.name, "unit": p.unit,
                   "spend_in_horizon": {name: _units(v) for name, v in spend.items()}}
            if p.limit is not None:
                proj = {name: round(100.0 * (p.base + v * p.per_micro), 1) for name, v in spend.items()}
                row["projected_at_reset"] = proj
                mid = proj["mid"] / 100.0
                row["state"] = "cold" if mid < COLD_BELOW else "hot" if mid > aim["hard"] else "on line"
            else:
                row["budget_used"] = {name: round(100.0 * v / (p.budget * MICRO), 1) if p.budget else 0.0
                                      for name, v in spend.items()}
                row["state"] = "pay as you go"
            # binding: this group's room is what refused a faster level or a more preferred agent
            row["binding"] = group.name in binding and (p.hard_cap > 0 or spend["high"] > 0)
            if p.five:
                row["five_hour"] = {"worst_window": _units(worst), "limit": p.five[0]}
            if p.max_seats is not None:
                row["seats"] = {"planned": loads["seats"][g], "cap": p.max_seats}
            out.append(row)
    return out


def _accounts(model: Model, loads: dict) -> dict:
    """For each group of several logins, the login for new work and when to move on (page 1 §7)."""
    out: dict = {}
    then = []
    for group in model.groups:
        if len(group.pools) < 2:
            continue
        alloc = route(group, loads["mid"][group.index])
        usable = [(p, a) for p, a in zip(group.pools, alloc) if p.hard_cap > 0 or a > 0]
        if not usable or not any(alloc):
            continue
        first = next((k for k, (p, a) in enumerate(usable) if a > 0), 0)
        out[f"{group.name}_new_work"] = usable[first][0].id
        for (prev, absorbed), (nxt, _a) in zip(usable[first:], usable[first + 1:]):
            if prev.limit is None:
                break
            reach = 100.0 * (prev.used + prev.tail * min(model.horizon, prev.hours) + absorbed / MICRO) / prev.limit
            then.append({"to": nxt.id, "when_used_plus_tail_reaches": round(min(reach, 100.0 * model.aim["hard"]), 1)})
    if out:
        out["then"] = then
    return out


def _rows_out(level: Level, choice) -> tuple[dict, list]:
    rows, quiet = {}, []
    for row, oi in zip(level.rows, choice):
        opt = row.options[oi]
        agents: dict = {}
        for agent, count in opt.parts:
            agents[agent] = agents.get(agent, 0.0) + count
        rows[row.kind] = {a: _count(c) for a, c in agents.items()}
        if opt.sitout:
            quiet.append(row.kind)
    return rows, quiet


def _changes(model: Model, snap) -> list:
    if not model.has_current:
        return []
    out = []
    current = {}
    for row in (model.problem.get("current") or {}).get("programs", []):
        current[row["id"]] = row
    for prog, (li, choice) in zip(model.programs, snap):
        level = prog.levels[li]
        old = current.get(prog.id)
        if old is None:
            out.append(f"{prog.name}: not in the allocation in force, now {level.name}")
            continue
        if old.get("level") != level.name:
            out.append(f"{prog.name}: {old.get('level')} → {level.name}")
        new_rows, _quiet = _rows_out(level, choice)
        old_rows = old.get("rows") or {}
        for kind in _seat_sort(set(new_rows) | set(old_rows)):
            new, before = new_rows.get(kind, {}), old_rows.get(kind, {})
            deltas = []
            for agent in sorted(set(new) | set(before)):
                d = round(float(new.get(agent, 0)) - float(before.get(agent, 0)), 3)
                if d:
                    deltas.append(f"{'+' if d > 0 else '-'}{_count(abs(d))} {agent}")
            if deltas:
                out.append(f"{prog.name} {kind}: {', '.join(deltas)}")
    return out


def _scenario(model: Model, name: str, weights: tuple, snap, terms: tuple, same_as: str | None = None) -> dict:
    loads = _loads(model, snap)
    binding, needs = _refusals(model, snap, loads)
    out: dict = {"name": name}
    if same_as:
        out["same_as"] = same_as
    out["score"] = {"total": round(_total(weights, terms), 4),
                    **{t: round(v, 4) for t, v in zip(TERMS, terms)}}
    out["weights"] = {t: round(w, 4) for t, w in zip(TERMS, weights)}
    programs = []
    for prog, (li, choice) in zip(model.programs, snap):
        level = prog.levels[li]
        row = {"id": prog.id, "name": prog.name, "level": level.name}
        if not level.postponed:
            row["rows"], quiet = _rows_out(level, choice)
            if quiet:
                row["off_peak"] = quiet
        programs.append(row)
    out["programs"] = programs
    accounts = _accounts(model, loads)
    if accounts:
        out["accounts"] = accounts
    out["pools"] = _pools_out(model, loads, binding)
    out["changes_from_current"] = _changes(model, snap)
    out["needs_dan"] = needs
    return out


def _scenarios(model: Model, lists: list, wanted: int) -> list:
    names = ("balanced", "fastest", "thrifty")
    picked: dict = {}
    out = []
    balanced = lists[0][1].items
    for index, name in enumerate(names[:wanted]):
        weights, top = lists[index]
        if not top.items:
            continue
        best = top.items[0]
        out.append(_scenario(model, name, weights, best.snap, best.terms, picked.get(best.key)))
        picked.setdefault(best.key, name)
    extra = 2
    for entry in balanced[1:]:
        if len(out) >= wanted:
            break
        if entry.key in picked:
            continue
        name = f"balanced-{extra}"
        extra += 1
        out.append(_scenario(model, name, lists[0][0], entry.snap, entry.terms))
        picked[entry.key] = name
    return out


def _shape(model: Model) -> dict:
    """Where the search spent itself, and what to tighten (§6, too_complex)."""
    rows = [(prog, level, row) for prog in model.programs for level in prog.levels for row in level.rows]
    wide = sorted(((len(r.options), p.index, r.kind, lv.name, p.name) for p, lv, r in rows if len(r.options) > 4),
                  key=lambda x: (-x[0], x[1], x[2], x[3]))
    choosers = [p for p in model.programs if sum(1 for lv in p.levels if lv.feasible) > 1]
    lowest = sorted(choosers, key=lambda p: (p.priority, p.id))[:3]
    levels = max((len(p.levels) for p in model.programs), default=0)
    text = f"{len(model.programs)} programs × {levels} levels, {len(rows)} rows, {len(wide)} rows with more than 4 options"
    fixes = []
    if lowest:
        fixes.append(f"fix the run level of the {len(lowest)} lowest-priority programs ({', '.join(p.name for p in lowest)})")
    if wide:
        named = ", ".join(f"{name} {kind} at {lname} ({n})" for n, _i, kind, lname, name in wide[:4])
        fixes.append(f"cut those rows to 3 options ({named}{', …' if len(wide) > 4 else ''})")
    advice = text + (": " + ", or ".join(fixes) if fixes else "") + "."
    return {"advice": advice, "programs": len(model.programs), "levels": levels, "rows": len(rows),
            "wide_rows": [{"program": name, "seat": kind, "level": lname, "options": n}
                          for n, _i, kind, lname, name in wide]}


def _short(model: Model, snap) -> list:
    """Each cap the relaxed fit overruns, in its own unit (the hard cap at the latest reset of the group)."""
    loads = _loads(model, snap)
    out = []
    for group in model.groups:
        g = group.index
        excess = loads["hi"][g] - group.hard_cap
        if excess > 0:
            last = group.pools[-1]
            if last.limit is not None:
                by = excess / MICRO * last.hours / model.horizon
                pct = 100.0 * by / last.limit
            else:
                by = excess / MICRO
                pct = 100.0 * by / last.budget if last.budget else 100.0
            out.append({"pool": group.name, "what": "hard cap", "by": round(by, 2), "unit": group.unit,
                        "by_percent": round(pct, 1), "in_horizon": _units(excess)})
        if group.five_room is not None:
            worst = 5 * max(loads["ipk"][g], loads["ioff"][g])
            if worst > group.five_room:
                by = (worst - group.five_room) / MICRO
                out.append({"pool": group.name, "what": "five-hour window", "by": round(by, 2), "unit": group.unit,
                            "by_percent": round(100.0 * by / group.five_limit, 1)})
        if group.seat_cap is not None and loads["seats"][g] > group.seat_cap:
            by = loads["seats"][g] - group.seat_cap
            out.append({"pool": group.name, "what": "seat cap", "by": by, "unit": "seats",
                        "by_percent": round(100.0 * by / max(1, group.seat_cap), 1)})
    return out


def _candidates(problem: dict, model: Model, snap, short_groups: set, agents: Agents, families: dict) -> list:
    """Changes the problem forbids today that could close the gap, in a fixed order (§6, no_solution)."""
    out = []
    raw_by_id = {p["id"]: k for k, p in enumerate(problem["programs"])}
    for prog, (li, _choice) in zip(model.programs, snap):
        if prog.may_postpone or prog.levels[li].postponed:
            continue
        k = raw_by_id[prog.id]

        def postpone(p, k=k):
            p["programs"][k].pop("must_run", None)
            p["programs"][k]["may_postpone"] = True
        out.append((f"postpone {prog.name}" + (" (it is must_run)" if prog.must_run else ""), postpone))
    for coupling in model.couplings:
        def drop(p, index=coupling["index"]):
            p["couplings"].pop(index)
        out.append((f"drop the coupling: {coupling['text']}", drop))
    rate_agents: dict[str, list] = {}
    for agent, seat in sorted(model.rates):
        rate_agents.setdefault(seat, []).append(agent)
    prefixes = sorted(((prefix, g) for g in model.groups for prefix in g.families), key=lambda x: -len(x[0]))
    for prog, (li, choice) in zip(model.programs, snap):
        level = prog.levels[li]
        forbidden = frozenset().union(*(RULES[r] for r in prog.rules)) if prog.rules else frozenset()
        raw_seats = problem["programs"][raw_by_id[prog.id]]["seats"]
        for row, oi in zip(level.rows, choice):
            used = {model.groups[e[0]].name for e in row.options[oi].effects}
            if not used & short_groups:
                continue
            listed = {o["agent"] for o in raw_seats[row.kind]["options"]}
            for agent in rate_agents.get(row.kind, []):
                if agent in listed:
                    continue
                agent_model = agents.model(agent, "rates")
                group = next((g for prefix, g in prefixes if agent_model.startswith(prefix)), None)
                if group is None or group.name in short_groups or model_family(agent_model) in forbidden:
                    continue

                def allow(p, k=raw_by_id[prog.id], kind=row.kind, agent=agent):
                    p["programs"][k]["seats"][kind]["options"].append({"agent": agent, "prefer": 0.5})
                out.append((f"allow {agent} for {prog.name} {row.kind} seats", allow))
    return out[:RELAXATION_CANDIDATES]


def _relaxed(model: Model, budget: int, deadline: float, clock) -> Search:
    return Search(model, [model.weights], [1], budget, deadline, relaxed=True, clock=clock).run()


def _diagnose(problem: dict, model: Model, agents: Agents, families: dict, node_limit: int, deadline: float,
              clock, stats: dict) -> dict:
    """no_solution: price the caps, solve again, report what is short and which relaxations would close it."""
    base = _relaxed(model, node_limit, deadline, clock)
    stats["relaxed_nodes"] = base.nodes
    stats["relaxed_complete"] = base.complete
    if base.abort == "time_limit":
        stats["time_fired"] = True
    if base.best is None:
        return _structural(problem, model, agents, families, node_limit, deadline, clock, stats)
    short = _short(model, base.best[2])
    short_groups = {s["pool"] for s in short}
    wanted = {(s["pool"], s["what"]): s["by_percent"] for s in short}
    candidates = _candidates(problem, model, base.best[2], short_groups, agents, families)
    per = max(2_000, node_limit // 40)
    relaxations, spent, approximate = [], 0, not base.complete
    for change, transform in candidates:
        trial = copy.deepcopy(problem)
        transform(trial)
        try:
            tmodel = build_model(trial, agents, families)
        except ProblemError:
            continue
        found = _relaxed(tmodel, per, deadline, clock)
        spent += found.nodes
        approximate = approximate or not found.complete
        if found.abort == "time_limit":
            stats["time_fired"] = True
        if found.best is None:
            continue
        left = {(s["pool"], s["what"]): s["by_percent"] for s in _short(tmodel, found.best[2])}
        closes = sum(max(0.0, pct - left.get(key, 0.0)) for key, pct in wanted.items())
        enough = found.best[0] == 0
        if closes > 0 or enough:
            relaxations.append({"change": change, "closes": round(closes, 1), "enough": enough})
    relaxations.sort(key=lambda r: (not r["enough"], -r["closes"]))
    stats["relaxation_nodes"] = spent
    relaxed_fit = _scenario(model, "relaxed", model.weights, base.best[2], base.best[3])
    out = {"short": short, "relaxations": relaxations, "relaxed_fit": relaxed_fit}
    if approximate:
        out["approximate"] = True
    return out


def _structural(problem, model, agents, families, node_limit, deadline, clock, stats) -> dict:
    """No combination meets the rules and couplings even with the caps priced: say which ones to loosen."""
    short = []
    for prog in model.programs:
        if prog.may_postpone:
            continue
        if not any(lv.feasible for lv in prog.levels):
            empty = sorted({r.kind for lv in prog.levels for r in lv.rows if not r.options})
            short.append({"program": prog.name, "what": "no allowed agent", "seats": empty})
    if model.max_running is not None:
        must = [p.name for p in model.programs if not p.may_postpone]
        if len(must) > model.max_running:
            short.append({"what": "max_programs_running", "by": len(must) - model.max_running,
                          "programs": must})
    if not short:
        short.append({"what": "rules and couplings", "detail": "no combination of the allowed agents meets every coupling"})
    relaxations = []
    per = max(2_000, node_limit // 40)
    empty = tuple((0, ()) for _ in model.programs)
    for change, transform in _candidates(problem, model, empty, set(), agents, families):
        trial = copy.deepcopy(problem)
        transform(trial)
        try:
            tmodel = build_model(trial, agents, families)
        except ProblemError:
            continue
        found = _relaxed(tmodel, per, deadline, clock)
        if found.best is not None:
            relaxations.append({"change": change, "closes": None, "enough": found.best[0] == 0})
    relaxations.sort(key=lambda r: not r["enough"])
    return {"short": short, "relaxations": relaxations}


def problem_sha256(problem: dict) -> str:
    text = json.dumps(problem, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# @beacon[
#   id=oc-allocator@solve,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The whole fit, input to answer: validate and normalise, run the exact branch-and-bound for the balanced, fastest and thrifty weightings, then answer solved (named scenarios), no_solution (relaxed solve, what is short, relaxations that close it) or too_complex (best so far, gap, what to fix). Byte-identical for the same input unless the wall clock fired.,
# ]
def solve(problem: dict, *, scenarios: int = 3, node_limit: int = DEFAULT_NODE_LIMIT,
          time_limit: float = DEFAULT_TIME_LIMIT, agents: Agents | None = None, families: dict | None = None,
          clock=time.monotonic) -> dict:
    """Fit one problem (page 2 §5–§7) and return its ``seat-allocation-solution/1`` answer as a dictionary."""
    if scenarios < 1:
        raise ValueError("scenarios must be at least 1")
    if node_limit < 1:
        raise ValueError("node_limit must be at least 1")
    agents = agents or Agents()
    families = provider_families() if families is None else families
    model = build_model(problem, agents, families)
    deadline = clock() + time_limit
    weightings = [model.weights, FASTEST, THRIFTY]
    # up to three scenarios each weighting's single best suffices; past that, balanced keeps enough distinct fits
    search = Search(model, weightings, [1 if scenarios <= 3 else scenarios, 1, 1], node_limit, deadline,
                    clock=clock).run()
    stats = {"nodes": search.nodes, "node_limit": node_limit, "complete": search.complete,
             "stopped_by": search.abort, "fits_seen": search.leaves}
    found = search.lists[0][1].items
    out = {"schema": SCHEMA_OUT, "input_sha256": problem_sha256(problem), "solver": SOLVER_VERSION,
           "deterministic": True}
    if search.complete and found:
        out["status"] = "solved"
        out["scenarios"] = _scenarios(model, search.lists, scenarios)
    elif search.complete:
        out["status"] = "no_solution"
        out.update(_diagnose(problem, model, agents, families, node_limit, deadline, clock, stats))
    else:
        out["status"] = "too_complex"
        out["scenarios"] = _scenarios(model, search.lists, scenarios) if found else []
        best = found[0].score if found else None
        possible = max(search.pending, best if best is not None else -math.inf)
        out["best_possible"] = round(possible, 4) if possible > -math.inf else None
        out["gap"] = round(possible - best, 4) if best is not None and possible > -math.inf else None
        out.update(_shape(model))
    if search.abort == "time_limit" or stats.pop("time_fired", False):
        out["deterministic"] = False
    out["warnings"] = model.warnings
    out["agents"] = {name: model.agent_info[name] for name in sorted(model.agent_info)}
    out["search"] = stats
    return out


# ----------------------------------------------------------------------------------------------- command line

def _solve_command(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        problem = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"oc.sh allocator: {path}: no such file", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"oc.sh allocator: {path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}",
              file=sys.stderr)
        return 2
    if not isinstance(problem, dict):
        print(f"oc.sh allocator: {path}: the problem must be a JSON object", file=sys.stderr)
        return 2
    try:
        solution = solve(problem, scenarios=args.scenarios, node_limit=args.node_limit, time_limit=args.time_limit,
                         agents=Agents(args.agents_dir))
    except ProblemError as exc:
        print(f"oc.sh allocator: {path}: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(solution, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        names = ", ".join(s["name"] for s in solution.get("scenarios", []))
        print(f"{solution['status']}{': ' + names if names else ''} → {args.out}")
    else:
        sys.stdout.write(text)
    return EXIT[solution["status"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oc.sh allocator",
        description="The seat allocator's deterministic fit (design page 2, [ap:F2VZM6]).",
        epilog="Exit codes: 0 solved, 3 no_solution, 4 too_complex, 2 a malformed problem (the message names the field).")
    verbs = parser.add_subparsers(dest="verb", required=True)
    solve_parser = verbs.add_parser("solve", help="fit one seat-allocation-problem/1 file and print its solution")
    solve_parser.add_argument("--file", required=True, help="the seat-allocation-problem/1 JSON file")
    solve_parser.add_argument("--scenarios", type=int, default=3,
                              help="how many scenarios to return: balanced, fastest, thrifty, then the next-best "
                                   "balanced fits (default 3)")
    solve_parser.add_argument("--node-limit", type=int, default=DEFAULT_NODE_LIMIT,
                              help=f"the search's node budget, the real limit (default {DEFAULT_NODE_LIMIT:,})")
    solve_parser.add_argument("--time-limit", type=float, default=DEFAULT_TIME_LIMIT,
                              help="wall-clock backstop in seconds; if it fires the answer says deterministic: false "
                                   f"(default {DEFAULT_TIME_LIMIT:g})")
    solve_parser.add_argument("--out", help="write the solution JSON here instead of printing it")
    solve_parser.add_argument("--agents-dir", default=str(AGENTS_DIR),
                              help="where the agent files are (default: this repository's agents/agent)")
    args = parser.parse_args(argv)
    if args.scenarios < 1 or args.node_limit < 1 or args.time_limit <= 0:
        parser.error("--scenarios and --node-limit must be at least 1, --time-limit above 0")
    return _solve_command(args)


if __name__ == "__main__":
    sys.exit(main())
