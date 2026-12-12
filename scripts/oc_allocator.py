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

Two verbs read the world and change nothing: ``pools`` writes the pools-and-rates half of a problem from
``oc.sh usage --json``, ``oc.sh usage_db rates --json --detail`` and ``oc.sh view --running --json`` (``--merge`` adds
the agent's half from a standing file), and ``check --allocation FILE`` re-projects the allocation in force (the
file's ``current``) against them: exit 0 nothing to do, 10 look (the reasons on stdout), 2 unreadable inputs.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import subprocess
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

from allocator_providers import load_provider_data, model_family as _shared_model_family, resolve_pool_group
import agent_catalog

_PROVIDERS = load_provider_data()

SCHEMA_IN = "seat-allocation-problem/1"
SCHEMA_OUT = "seat-allocation-solution/1"
SOLVER_VERSION = "1.0"
AGENTS_DIR = agent_catalog.DEFAULT_PATH
DEFAULT_NODE_LIMIT = 2_000_000
DEFAULT_TIME_LIMIT = 20.0
DEFAULT_HORIZON = 24.0
DEFAULT_AIM = {"low": 0.80, "target": _PROVIDERS["defaults"]["landing_aim"],
               "high": _PROVIDERS["defaults"]["landing_aim"], "hard": _PROVIDERS["defaults"]["hard_cap"]}
COLD_BELOW = 0.70                     # page 1 §3: a pool projected under 70% is cold
TERMS = ("progress", "pacing", "preference", "stability")
DEFAULT_WEIGHTS = {"progress": 0.50, "pacing": 0.30, "preference": 0.15, "stability": 0.05}
FASTEST = (0.80, 0.10, 0.05, 0.05)
THRIFTY = (0.20, 0.50, 0.25, 0.05)
SEAT_ORDER = ("conductor", "deciding", "exhaustive", "implementer", "recon", "consolidator", "navigator",
              "test_analyst", "helper")
# Provider policy is data: config/allocator-providers.json, read by allocator_providers. The rules, the maker
# families and the standing seat caps are that file's; the names here are the aliases the rest of this module reads.
RULES = {rule: frozenset(families) for rule, families in _PROVIDERS["rules"].items()}
FAMILY_KEYS = tuple((row["family"], tuple(row["keys"])) for row in _PROVIDERS["families"])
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

_AGENT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


# @beacon[
#   id=oc-allocator@Agents,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Read live agent-to-model routing from agent_catalog and the native quick projection without stale model caches; preserve cached frontmatter reads only for an explicitly supplied legacy fixture directory.,
# ]
class Agents:
    """Agent name → catalog model, or a cached model from an explicit legacy fixture."""

    def __init__(self, directory: Path | str | None = None):
        self.directory = Path(directory) if directory is not None else None
        self.live = self.directory is None or self.directory == AGENTS_DIR
        self._models: dict[str, str] = {}

    def model(self, name, where: str) -> str:
        if not self.live and isinstance(name, str) and name in self._models:
            return self._models[name]
        if not isinstance(name, str) or not _AGENT_NAME.fullmatch(name):
            raise _fail(where, f"{_show(name)} is not an agent name")
        from oc_backend import native_quick_worker
        native = native_quick_worker(name)
        if native:
            model = f"{native['backend']}/{native['model']}"
            if not self.live:
                self._models[name] = model
            return model
        if self.live:
            spec = agent_catalog.get_agent(name)
            if spec is None:
                raise _fail(where, f"unknown agent {name!r}: there is no catalog entry")
            if not spec.model:
                raise _fail(where, f"agent {name!r} has no model: in the catalog")
            return spec.model
        path = self.directory / f"{name}.md"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise _fail(where, f"unknown agent {name!r}: there is no {path}") from None
        front = text
        if text.startswith("---"):
            end = text.find("\n---", 3)
            front = text[3:end] if end > 0 else text
        ref = next((line.partition(":")[2].strip().strip("'\"") for line in front.splitlines()
                    if line.startswith("model:")), None)
        if not ref:
            raise _fail(where, f"agent {name!r} has no model: line in {path}")
        self._models[name] = ref.split("#", 1)[0]
        return self._models[name]


def model_family(model: str) -> str:
    """The model's maker family (claude, gpt, deepseek, glm, kimi, qwen, grok, gemini), whatever route it takes."""
    return _shared_model_family(model)


def provider_families() -> dict[str, tuple[str, ...]]:
    """Provider model prefixes and native quick family identities; this does not invent quota or a provider route."""
    import oc_subscriptions as subs
    from oc_backend import native_quick_workers
    families = {provider: tuple(subs._static_capabilities(provider, None)["model_families"])
                for provider in subs.PROVIDERS if provider != "ledger"}
    for native in native_quick_workers().values():
        if native.get("family"):
            ref = f"{native['backend']}/{native['model']}"
            if ref not in families.get(native["family"], ()):     # two aliases of one model list it once
                families[native["family"]] = (*families.get(native["family"], ()), ref)
    return families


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
    """{(agent, seat kind): (low, mid, high, speed)}; a row with no ``seat`` is keyed (agent, None): the agent's rate
    in any seat kind that has no row of its own."""
    raw = problem.get("rates")
    if not isinstance(raw, list):
        raise _fail("rates", "must be a list")
    rates = {}
    for index, row in enumerate(raw):
        where = f"rates[{index}]"
        _keys(row, {"agent", "seat", "per_hour", "speed"}, where)
        agent = _text(row, "agent", where)
        agents.model(agent, f"{where}.agent")
        seat = _text(row, "seat", where) if "seat" in row else None
        if "per_hour" not in row:
            raise _fail(f"{where}.per_hour", "missing")
        per = _keys(row["per_hour"], {"low", "mid", "high"}, f"{where}.per_hour")
        low, mid, high = (_number(per, k, f"{where}.per_hour", minimum=0) for k in ("low", "mid", "high"))
        if not low <= mid <= high:
            raise _fail(f"{where}.per_hour", "needs low ≤ mid ≤ high")
        speed = _number(row, "speed", where, 1.0, above=0)
        if (agent, seat) in rates:
            raise _fail(where, f"a second rate for {agent} as {seat}" if seat else f"a second seatless rate for {agent}")
        rates[(agent, seat)] = (low, mid, high, speed)
    return rates


def _rate(rates: dict, agent: str, kind: str):
    """The agent's rate in this seat kind: its own row, else the agent's seatless row, else None."""
    return rates.get((agent, kind)) or rates.get((agent, None))


def _prefix_table(groups: list) -> list:
    return sorted(((prefix, g) for g in groups for prefix in g.families), key=lambda x: -len(x[0]))


def _group_of(table: list, model: str):
    """The pool group an agent's model draws on, via the shared provider/model resolver."""
    return resolve_pool_group(table, model)


def _pool_side(problem: dict, families: dict) -> tuple:
    """The problem's clock, horizon, aim, pools and pool groups: everything the fit needs that is not a program."""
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
    return now, horizon, aim, pools, paced, groups


def _seat_sort(kinds) -> list:
    rank = {kind: i for i, kind in enumerate(SEAT_ORDER)}
    return sorted(kinds, key=lambda k: (rank.get(k, len(SEAT_ORDER)), k))


# @beacon[
#   id=oc-allocator@build_model,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Validate a seat-allocation-problem/1 file loudly (each error names its field) and normalise it: agents to pools through their model line, rates (a seat's own row, else the agent's seatless row) to integer horizon spends with peak and sit-out-peak options, canonical orders and the bound tables.,
# ]
def build_model(problem: dict, agents: Agents | None = None, families: dict | None = None) -> Model:
    """Validate the problem and normalise it into the canonical, integer form the search runs on (§7.1–7.2)."""
    agents = agents or Agents()
    families = provider_families() if families is None else families
    _keys(problem, {"schema", "now", "horizon_hours", "aim", "pools", "rates", "programs", "couplings", "weights",
                    "current"}, "problem")
    now, horizon, aim, pools, paced, groups = _pool_side(problem, families)
    by_prefix = _prefix_table(groups)
    rates = _validate_rates(problem, agents)

    agent_names: list[str] = []
    agent_info: dict[str, dict] = {}

    def resolve(name: str, where: str) -> tuple[int, Group, str]:
        model = agents.model(name, where)
        group = _group_of(by_prefix, model)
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
                if _rate(rates, agent, kind) is None:
                    raise _fail(f"{owhere}.agent", f"no rate for {agent} as {kind}: add it to rates (a row with this "
                                "seat, or one with no seat)")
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
                            "weights", "same_as", "applies_from"}, "current")
        if "applies_from" in current_raw:
            _when(current_raw["applies_from"], "current.applies_from")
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
        low, mid, high, agent_speed = _rate(rates, agent, kind)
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


# ----------------------------------------------------------------------------------------------- the meters (T8)
#
# `pools` writes the pools-and-rates half of a problem from three reads (oc.sh usage --json, usage_db rates
# --json --detail, view --running --json); `check` re-projects the allocation in force against them. Both read
# and print only: they send nothing and switch nothing.

class InputError(RuntimeError):
    """An input ``pools`` or ``check`` needs could not be read; the message says which (exit 2)."""


LAUNCHER = Path(__file__).resolve().parent / "oc.sh"
CHECK_SCHEMA = "seat-allocation-check/1"
EXIT_QUIET, EXIT_LOOK, EXIT_UNREADABLE = 0, 10, 2
DEFAULT_RATES_SINCE = "14d"
DEFAULT_REMAINING_HOURS = 2.0         # a running quick job or helper's remaining life: Dan's "a couple hours"
DEFAULT_EVENT_WINDOW = 1.0            # check names the clock events of the next hour
READ_TIMEOUT = 300.0
MIN_SEAT_HOURS = 0.5                  # a measured rate stands on at least this many seat hours (a seconds-long
                                      # session divides its cost by almost nothing)
STANDING_SEAT_CAPS = dict(_PROVIDERS["seat_caps"])  # page 1 §11: each pool group's standing in-flight cap
POOL_WINDOWS = ("monthly", "weekly")  # the window a pool paces against: the longest with a dated reset
UNITS = {"percent": "points", "points": "points", "credits": "credits", "USD": "usd", "usd": "usd"}
POLICY_KEYS = ("budget", "max_seats", "monthly_price", "model_families")   # what --merge keeps from the agent's file
# The usage database's seat roles (usage_db rates) → the solver's seat kinds (page 1 §4). Unmapped roles (Manager,
# fork / forklift) count only in an agent's seatless rate (Manager not even there) and in the tail.
SEAT_KINDS = {
    "Conductor": "conductor", "Conductor fork": "conductor",   # a Conductor's fork of itself is Conductor demand
    "adjudicator": "deciding", "strictness pass": "deciding", "prompt author": "deciding", "planner": "deciding",
    "focused auditor": "deciding", "consolidation auditor": "deciding",
    "spec author": "exhaustive", "findings auditor": "exhaustive",
    "implementer": "implementer", "prose worker": "implementer",
    "RECON": "recon", "pre-pass / base": "recon", "pre-pass fork": "recon",
    "consolidator": "consolidator", "navigator": "navigator", "test analyst": "test_analyst", "helper": "helper",
    "wall-clock optimizer": "test_analyst", "fleet optimizer": "test_analyst",   # the test analyst's successor
    "quick worker": "quick_worker",
}


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hm(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%a %H:%MZ")


def _sig(value: float, digits: int = 4) -> float:
    """A few significant digits, so the file stays readable in points and credits alike."""
    if not value:
        return 0.0
    return round(value, max(0, digits - 1 - int(math.floor(math.log10(abs(value))))))


def _launch(args: list, timeout: float):
    """Run one oc.sh command and parse its JSON; any failure is an InputError naming the command."""
    command = "oc.sh " + " ".join(args)
    try:
        done = subprocess.run(["bash", str(LAUNCHER), *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise InputError(f"{command}: no answer in {timeout:g} s") from None
    except OSError as exc:
        raise InputError(f"{command}: {exc}") from None
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-1:]
        raise InputError(f"{command}: exit {done.returncode}" + (f": {tail[0][:200]}" if tail else ""))
    try:
        return json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise InputError(f"{command}: not JSON ({exc.msg} at line {exc.lineno})") from None


def _load_json(path, what: str):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InputError(f"{what} {path}: no such file") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"{what} {path}: {exc}") from None


# @beacon[
#   id=oc-allocator@observed_running,
#   slice_labels=opc-allocator,opc-room-api,
#   kind=ast,
#   comment=Read current execution from paged Room sessions and programs for allocator tail accounting; keep paused and retired program members out and preserve unknown observation notes without launching a boom.,
# ]
def observed_running():
    """The allocator's running-input shape from Room, without a private phase or process classifier."""
    from engine.room import Room
    room, programs, sessions, notes = Room.open(), {}, [], []
    for method, options, target in ((room.programs, {"include_sealed": True}, programs),
                                    (room.sessions, {"running": True}, sessions)):
        cursor = None
        while True:
            answer = method(limit=200, cursor=cursor, **options)
            notes.extend(answer.get("stale") or ())
            if answer.get("error"):
                notes.append(answer["error"]["message"])
            for row in answer.get("items") or ():
                if isinstance(target, dict):
                    target[row["program"]] = row
                else:
                    target.append(row)
            if not answer.get("has_more"):
                break
            cursor = answer["next_cursor"]
    projected = []
    for row in sessions:
        program = programs.get(row.get("program"))
        if program and (program.get("paused") or row["id"] not in program.get("active_sessions", ())):
            continue
        identity = (row.get("assessment") or {}).get("identity") or {}
        projected.append({**row, "sid": row["id"], "agent": identity.get("agent"),
                          "owner_kind": "program" if row.get("program") else "session",
                          "owner_id": row.get("program") or row["id"],
                          "owner_title": (program or {}).get("name") or row.get("title")})
    return {"status": "partial" if notes else "ok", "sessions": projected, "notes": list(dict.fromkeys(notes))}


def read_inputs(*, usage=None, rates=None, running=None, since: str = DEFAULT_RATES_SINCE,
                timeout: float = READ_TIMEOUT) -> dict:
    """Read meters and rates through their launcher, execution through Room, or explicit replay files."""
    from concurrent.futures import ThreadPoolExecutor
    jobs = {"usage": (usage, ["usage", "--json"]),
            "rates": (rates, ["usage_db", "rates", "--json", "--detail", "--since", since]),
            "running": (running, ["view", "--running", "--json"])}
    out, notes = {}, []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {name: pool.submit(_load_json, path, f"--{name}") if path else
                   pool.submit(observed_running) if name == "running" else pool.submit(_launch, args, timeout)
                   for name, (path, args) in jobs.items()}
        for name, future in futures.items():
            try:
                out[name] = future.result()
            except InputError as exc:
                if name != "running":
                    raise
                out[name] = None
                notes.append(f"running sessions unread ({exc}): no tail is counted and no compliance checked")
    running_doc = out.get("running")
    if isinstance(running_doc, dict) and running_doc.get("status") not in (None, "ok"):
        notes.append(f"view --running is {running_doc.get('status')}: " + "; ".join(map(str, running_doc.get("notes") or [])))
    out["notes"] = notes
    return out


def _ledger_settings() -> dict:
    """{account id: settings} for the registry's ledger accounts (allowances and windows); {} when unreadable."""
    try:
        import oc_subscriptions as subs
        registry = subs.load()
    except Exception:  # noqa: BLE001 — an unreadable registry leaves the ledger pools out, with a note
        return {}
    return {f"{a.provider}:{a.label}": dict(a.settings or {}) for a in registry.accounts if a.provider == "ledger"}


def _peak_text(key: str, moment: datetime) -> str | None:
    """One data-owned clock in the legacy solver's UTC grammar, or None when its days or UTC midnight crossing
    cannot be represented without changing the calendar."""
    from usage_db_prices import PEAK_CLOCKS
    clock = PEAK_CLOCKS[key]
    days = next((name for name, values in _DAYS.items() if set(values) == set(clock["days"])), None)
    if days is None:
        return None
    offset = int(moment.astimezone(clock["tz"]).utcoffset().total_seconds() // 60)
    spans = []
    for start, end in clock["windows"]:
        a, b = start * 60 - offset, end * 60 - offset
        if a < 0 or b > 1440:
            return None
        spans.append(f"{a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d}")
    return f"{days} {', '.join(spans)} UTC"


def _ledger_dollars(acc: dict, window: dict, five: dict | None, settings: dict | None,
                    agent_models: list) -> tuple:
    """A ledger account's windows in list-price dollars: the limit is the registry's allowance (of the model it spends
    on most, else the smallest among the models its agents use) × the window's share; used is its own percent of that.
    Returns (limit, used, five_hour or None, note or None); limit None when it cannot be priced."""
    if not settings or not isinstance(settings.get("limits"), dict):
        return None, None, None, "no allowance for it in the subscriptions registry"
    limits = {str(k): float(v) for k, v in settings["limits"].items() if _is_num(v)}
    shares = {str(row.get("id")): float(row["share"]) for row in settings.get("windows") or []
              if isinstance(row, dict) and _is_num(row.get("share"))}
    spend = ((acc.get("provider_data") or {}).get("spend_usd") or {}).get(window.get("id")) or {}
    spent = sorted((m for m in spend if _is_num(spend[m]) and limits.get(m, limits.get("*"))),
                   key=lambda m: (-spend[m], m))
    if spent:
        allowance, note = limits.get(spent[0], limits.get("*")), None
    else:
        own = sorted({limits.get(m, limits.get("*")) for m in agent_models} - {None})
        if not own:
            return None, None, None, "no spend yet and no agent whose model has an allowance"
        allowance = own[0]
        note = None if len(own) == 1 else "no spend yet: priced at the smallest allowance its agents' models have"
    share = shares.get(str(window.get("id")))
    if not share or not _is_num(window.get("used")):
        return None, None, None, f"no share for its {window.get('id')} window in the registry"
    limit = allowance * share
    used = float(window["used"]) / 100.0 * limit
    five_hour = None
    if five and _is_num(five.get("used")) and shares.get(str(five.get("id"))):
        five_limit = allowance * shares[str(five["id"])]
        five_hour = {"limit": _sig(five_limit), "used": _sig(float(five["used"]) / 100.0 * five_limit)}
    return _sig(limit), _sig(used), five_hour, note


# @beacon[
#   id=oc-allocator@_agent_models,
#   slice_labels=opc-agents-prompts,opc-allocator,
#   kind=ast,
#   comment=Enumerate catalog agents for live ledger allowance models through the existing Agents reader, preserving explicit legacy-directory enumeration and skipping only agents without a routable model.,
# ]
def _agent_models(agents: Agents) -> dict:
    """Return allowance model identities from the catalog or an explicit legacy directory."""
    out = {}
    names = (sorted(agent_catalog.load_catalog()) if agents.live else
             sorted(path.stem for path in agents.directory.glob("*.md")))
    for name in names:
        try:
            out[name] = agents.model(name, "agents")
        except ProblemError:
            continue
    return out


def meter_pools(usage: dict, now: float, families: dict, ledger: dict | None = None,
                agents: Agents | None = None) -> tuple[list, dict, list]:
    """The pools half from one ``oc.sh usage --json``: one pool per account in the solver's form (its pacing window,
    five-hour window, peak clock, standing seat cap), beside what check needs of each reading; a reading it cannot
    use is a note, and a stale one is carried forward, never zeroed."""
    try:
        accounts = usage["subscriptions"]["accounts"]
    except (KeyError, TypeError):
        raise InputError("oc.sh usage --json: no subscriptions.accounts") from None
    from usage_db_prices import PEAK_CLOCKS
    from usage_db_quota import peak_key
    moment = datetime.fromtimestamp(now, timezone.utc)
    ledger = _ledger_settings() if ledger is None else ledger
    models = None
    pools, meters, notes = [], {}, []
    for acc in sorted((a for a in accounts if isinstance(a, dict)), key=lambda a: str(a.get("id"))):
        pid, provider = str(acc.get("id")), str(acc.get("provider") or "")
        label = (acc.get("account") or {}).get("label") or pid.split(":", 1)[-1]
        group = label if provider == "ledger" else provider
        caps = acc.get("capabilities") or {}
        if provider == "claude" and isinstance((acc.get("provider_data") or {}).get("monthly"), dict):
            from oc_usage import claude_observation_current

            if not acc.get("ok") or not claude_observation_current(acc.get("observed_at"), now):
                notes.append(f"{pid}: no current annual window for a numeric pool; quota unknown")
                continue
        stale = None if acc.get("ok") else (f"reading {acc.get('status') or 'not ok'}"
                                            + (f" ({str(acc.get('error'))[:100]})" if acc.get("error") else "")
                                            + ": last values carried forward")
        meter = {"reading": acc, "group": group, "window": None, "stale": stale}
        if caps.get("quota_kind") == "balance":
            balance = next((b for b in acc.get("balances") or [] if isinstance(b, dict) and _is_num(b.get("remaining"))),
                           None)
            if balance is None:
                notes.append(f"{pid}: no balance to read; left out")
                continue
            pool = {"id": pid, "group": group, "unit": UNITS.get(str(balance.get("currency")), "usd"),
                    "budget": round(float(balance["remaining"]), 2)}
            meter["balance"] = balance
        else:
            windows = [w for w in acc.get("windows") or [] if isinstance(w, dict) and w.get("scope", "account") == "account"]
            dated = [w for w in windows if w.get("kind") in POOL_WINDOWS and _is_num(w.get("resets_at"))]
            if not dated:
                notes.append(f"{pid}: no window with a dated reset{f' ({stale})' if stale else ''}; left out")
                continue
            window = min(dated, key=lambda w: POOL_WINDOWS.index(w["kind"]))
            five = next((w for w in windows if w.get("kind") == "rolling_5h"), None)
            if window["resets_at"] <= now:
                notes.append(f"{pid}: its {window.get('id')} reset ({_iso(window['resets_at'])}) passed after the "
                             "reading; left out until the meters are read again")
                continue
            if provider == "ledger":
                if models is None:
                    models = _agent_models(agents or Agents())
                prefixes = tuple(caps.get("model_families") or ())
                served = [m.split("/", 1)[1] for m in models.values() if prefixes and m.startswith(prefixes)]
                limit, used, five_hour, note = _ledger_dollars(acc, window, five, ledger.get(pid), served)
                if limit is None:
                    notes.append(f"{pid}: {note}; left out")
                    continue
                if note:
                    notes.append(f"{pid}: {note}")
                unit = "usd"
            else:
                unit = UNITS.get(str(window.get("unit")))
                if unit is None or not _is_num(window.get("limit")) or not _is_num(window.get("used")):
                    notes.append(f"{pid}: its {window.get('id')} window has no usable unit, limit or used; left out")
                    continue
                limit, used = window["limit"], window["used"]
                pace = window.get("pace") or {}
                if pace.get("estimated") and _is_num(pace.get("estimated_percent_used")):
                    used = max(used, pace["estimated_percent_used"])
                five_hour = None
                if (five and unit != "points" and five.get("unit") == window.get("unit")
                        and _is_num(five.get("limit")) and _is_num(five.get("used"))):
                    five_hour = {"limit": five["limit"], "used": five["used"]}
            pool = {"id": pid, "group": group, "unit": unit, "limit": limit, "used": used,
                    "resets_at": _iso(window["resets_at"])}
            if five_hour:
                pool["five_hour"] = five_hour
            key = peak_key(acc)
            if key:
                text = _peak_text(key, moment)
                if text:
                    pool["peak"] = {"clock": text, "multiplier": PEAK_CLOCKS[key]["multiplier"]}
                else:
                    notes.append(f"{pid}: its peak calendar cannot be expressed in the legacy UTC clock; no peak given")
            meter["window"] = window
        if group in STANDING_SEAT_CAPS:
            pool["max_seats"] = STANDING_SEAT_CAPS[group]
        if group not in families:
            prefixes = [str(f) for f in caps.get("model_families") or []]
            if not prefixes:
                notes.append(f"{pid}: no model families to tie agents to it; left out")
                continue
            pool["model_families"] = prefixes
        if stale:
            pool["note"] = stale
        pools.append(pool)
        meters[pid] = meter
    return pools, meters, notes


# @beacon[
#   id=oc-allocator@RateTable,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=usage_db rates (agent × seat role × context band, with seat hours from --detail) turned into the solver's rates: one row per agent and seat kind (roles mapped by SEAT_KINDS) and one seatless row per agent, each band-blended by seat hours because a planned seat lives through its bands; a running session is priced at its own band for the tail. Rows without an agent file, a pool or a matching unit are left out and counted.,
# ]
class RateTable:
    """``usage_db rates`` turned into solver rates and running-session rates, in each pool's own unit.

    A planned seat lives through its context bands, so its rate is the seat-hour-weighted blend of its band rows (equal
    weights when the plain list, without seat hours, is given). A running session is priced at the band its current
    context is in, falling back to the blend."""

    def __init__(self, report, agents: Agents, table: list, units: dict, *, speed: bool = True):
        self.weighted = isinstance(report, dict) and isinstance(report.get("rows"), list)
        self.since, self.until = (report.get("since"), report.get("until")) if isinstance(report, dict) else (None, None)
        self.preload: list = []
        if self.weighted:
            # The detail rows are the solver list's own source (priced in a pool unit, at least one priced session).
            # A Conductor is priced from the rows since the preload rewrite (11-10) where usage_db has them.
            entries = [self._detail(r) for r in report["rows"]]
            post = [e for e in (self._detail(r) for r in (report.get("conductor_since_preload") or {}).get("rows") or [])
                    if e]
            self.preload = sorted({e[0] for e in post})
            entries = [e for e in entries if e and not (e[1] == "Conductor" and e[0] in self.preload)] + post
        else:
            rows = report.get("rates") if isinstance(report, dict) else report
            if not isinstance(rows, list):
                raise InputError("usage_db rates: no list of rates")
            entries = [self._plain(index, row) for index, row in enumerate(rows)]
        self.cells: dict = {}
        self.left_out: dict = {}
        for entry in entries:
            if entry is None:
                continue
            agent, role, band, low, mid, high, rate_speed, hours, sessions, unit = entry
            # A solver row needs the agent's file, a pool for its model and that pool's unit. A running session is
            # priced on its own pool instead (the Claude Manager's rows are not its agent file's GPT pool), so a cell
            # stays for the tail whatever its agent file says.
            reason = None
            try:
                group = _group_of(table, agents.model(agent, "rates"))
            except ProblemError:
                group, reason = None, "no agent file"
            if reason is None and group is None:
                reason = "no pool read for its provider"
            elif reason is None and unit is not None and UNITS.get(str(unit)) != units.get(group):
                reason = f"unit {unit} is not its pool's"
            if reason and role != "Manager":
                self.left_out.setdefault(reason, set()).add(agent)
            self.cells[(agent, role, band)] = {
                "low": low, "mid": max(low, mid), "high": max(low, mid, high),
                "speed": rate_speed if speed and rate_speed > 0 else 1.0, "hours": hours, "sessions": sessions,
                "band": band, "unit": UNITS.get(str(unit)) if unit is not None else None, "solver": reason is None}

    @staticmethod
    def _detail(row) -> tuple | None:
        cost = row.get("cost_per_seat_hour") if isinstance(row, dict) else None
        if not isinstance(cost, dict) or row.get("unit") in (None, "api_proxy_usd") or not cost.get("n") \
                or not all(_is_num(cost.get(k)) for k in ("low", "mid", "high")):
            return None
        return (str(row.get("agent")), str(row.get("seat")), str(row.get("band")), float(cost["low"]),
                float(cost["mid"]), float(cost["high"]), float(row["speed"]) if _is_num(row.get("speed")) else 1.0,
                float(row["seat_hours"]) if _is_num(row.get("seat_hours")) else 0.0,
                int(row["sessions"]) if _is_num(row.get("sessions")) else 0, row.get("unit"))

    @staticmethod
    def _plain(index: int, row) -> tuple:
        try:
            per = row["per_hour"]
            return (str(row["agent"]), str(row["seat"]), str(row["band"]), float(per["low"]), float(per["mid"]),
                    float(per["high"]), float(row.get("speed", 1.0)), 0.0, 0, None)
        except (KeyError, TypeError, ValueError):
            raise InputError(f"usage_db rates: row {index} is not {{agent, seat, band, per_hour, speed}}") from None

    def _enough(self, blend: dict | None) -> bool:
        """A blend stands as a rate only on enough seat hours (unweighted lists cannot tell, so they always do)."""
        return blend is not None and (not self.weighted or blend["hours"] >= MIN_SEAT_HOURS)

    def _blend(self, cells: list) -> dict | None:
        if not cells:
            return None
        weights = [c["hours"] for c in cells]
        if not sum(weights) > 0:
            weights = [1.0] * len(cells)
        total = sum(weights)
        out = {k: sum(w * c[k] for w, c in zip(weights, cells)) / total for k in ("low", "mid", "high", "speed")}
        out["hours"] = sum(c["hours"] for c in cells)
        out["sessions"] = sum(c["sessions"] for c in cells)
        out["bands"] = {}
        for w, c in zip(weights, cells):
            out["bands"][c["band"]] = out["bands"].get(c["band"], 0.0) + w / total
        return out

    def _select(self, agent: str, role=None, kind=None, unit=None) -> list:
        """An agent's cells (Manager rows only by role): solver cells, or with ``unit`` the cells priced in it."""
        return [c for (a, r, _b), c in sorted(self.cells.items())
                if a == agent and (r == role if role is not None else r != "Manager")
                and (kind is None or SEAT_KINDS.get(r) == kind)
                and (c["solver"] if unit is None else c["unit"] in (None, unit))]

    def _row(self, agent: str, kind, cells: list) -> dict:
        b = self._blend(cells)
        low, mid, high = _sig(b["low"]), _sig(b["mid"]), _sig(b["high"])
        row = {"agent": agent}
        if kind:
            row["seat"] = kind
        row["per_hour"] = {"low": min(low, mid), "mid": mid, "high": max(mid, high)}
        speed = _sig(b["speed"], 3)
        if speed != 1.0:
            row["speed"] = speed
        note = f"measured: {b['sessions']} sessions" if self.weighted else f"measured: {len(cells)} band rows"
        if self.weighted:
            from usage_db_report import RATE_BANDS
            shares = "/".join(f"{100 * b['bands'].get(band, 0.0):.0f}" for band in RATE_BANDS)
            note += f" · {b['hours']:.1f} seat-h · bands {shares}%"
            if kind == "conductor" and agent in self.preload:
                note += " · since the preload rewrite"
        row["note"] = note
        return row

    def problem_rows(self) -> tuple[list, list]:
        """The solver's rates: per agent, a row for each seat kind its roles map to, then its seatless row. Returns
        (rows, the agent/seat pairs left out for too few seat hours)."""
        rows, thin = [], []
        for agent in sorted({a for (a, _r, _b), c in self.cells.items() if c["solver"]}):
            kinds = sorted({SEAT_KINDS[r] for (a, r, _b), c in self.cells.items()
                            if a == agent and r in SEAT_KINDS and c["solver"]})
            for kind in [*_seat_sort(kinds), None]:
                cells = self._select(agent, kind=kind)
                if not cells:
                    continue
                if self._enough(self._blend(cells)):
                    rows.append(self._row(agent, kind, cells))
                else:
                    thin.append(f"{agent} as {kind}" if kind else f"{agent} (any seat)")
        return rows, thin

    def running(self, agent: str, role, band, unit: str) -> float | None:
        """A running session's spend per hour (middle) in its pool's ``unit``: its own band row, else its role blended
        over bands, else its seat kind's blend, else the agent's seatless blend (a Manager only ever its own rows),
        each only on enough seat hours; None when unmeasured."""
        cell = self.cells.get((agent, role, band))
        if cell and cell["unit"] in (None, unit) and (not self.weighted or cell["hours"] >= MIN_SEAT_HOURS):
            return cell["mid"]
        candidates = [self._select(agent, role=role, unit=unit)] if role else []
        if role != "Manager":
            if SEAT_KINDS.get(role):
                candidates.append(self._select(agent, kind=SEAT_KINDS[role], unit=unit))
            candidates.append(self._select(agent, unit=unit))
        for cells in candidates:
            blend = self._blend(cells)
            if self._enough(blend):
                return blend["mid"]
        return None


def _session_agent(session: dict) -> str | None:
    """A running session's agent in the rate table's names (an OpenCode or Claude Conductor by its model)."""
    agent = session.get("agent")
    if agent == "conductor":
        model = session.get("model") if isinstance(session.get("model"), dict) else {}
        from usage_db_report import _rate_agent
        found = _rate_agent({"agent": "conductor", "provider": model.get("providerID"), "model": model.get("id"),
                             "thinking_level": model.get("variant")}, [{}])
        return None if found == "unknown" else found
    return str(agent) if agent else None


def _session_role(session: dict) -> str | None:
    return session.get("seat_role") or ("Manager" if session.get("manager") else None)


def _pool_named(name, pools: list) -> str | None:
    """The problem pool a running session's pool name means: the same id, or a group with one pool (``go``)."""
    if not name:
        return None
    ids = {p["id"] for p in pools}
    if name in ids:
        return name
    members = [p["id"] for p in pools if p.get("group") == name]
    return members[0] if len(members) == 1 else None


def running_tail(running, pools: list, rates: RateTable, hand: dict, planned, known, now: float, horizon: float,
                 remaining: float) -> tuple[dict, list]:
    """Each pool's spend from sessions already running on it outside the allocation (page 1 §3's tail).

    An always-on session (a Manager, or a program the allocation does not name) spends at its rate until the reset; any
    other (a quick job, a helper, a seat of a postponed program) for ``remaining`` more hours. Both are spread over
    the hours to the reset as ``tail_per_hour``, the solver's reading of a tail. Sessions of ``planned`` programs are
    the allocation's own seats and are left out (``planned`` None: every program's). Returns ({pool id: {per_hour,
    steady, lump, now, sessions}}, notes); ``now`` is each pool's spend per hour this moment, for check's burn test."""
    out, notes = {}, []
    if not isinstance(running, dict):
        return out, notes
    hours = {}
    for p in pools:
        if "resets_at" in p:
            hours[p["id"]] = max((_when(p["resets_at"], "resets_at").timestamp() - now) / 3600.0, 1e-9)
        else:
            hours[p["id"]] = horizon
    unpriced, unpooled = [], 0
    for s in sorted((s for s in running.get("sessions") or [] if isinstance(s, dict)), key=lambda s: str(s.get("sid"))):
        program = s.get("program") if s.get("owner_kind") == "program" else None
        if program and (planned is None or program in planned):
            continue
        pid = _pool_named(s.get("pool"), pools)
        if pid is None:
            unpooled += 1
            continue
        agent, role = _session_agent(s), _session_role(s)
        band = None
        if _is_num(s.get("context_tokens")):
            from usage_db_report import rate_band
            band = rate_band(s["context_tokens"])
        unit = next(p.get("unit") for p in pools if p["id"] == pid)
        rate = rates.running(agent, role, band, unit) if agent else None
        if rate is None and agent:
            kind = SEAT_KINDS.get(role)
            rate = hand.get((agent, kind)) if kind else None
            rate = rate if rate is not None else hand.get((agent, None))
        if rate is None:
            unpriced.append(f"{agent or '?'} ({role or 'role unknown'}) on {pid}")
            continue
        steady = bool(s.get("manager")) or bool(program and known is not None and program not in known)
        cell = out.setdefault(pid, {"per_hour": 0.0, "steady": 0.0, "lump": 0.0, "now": 0.0, "sessions": 0})
        cell["now"] += rate
        cell["sessions"] += 1
        if steady:
            cell["steady"] += rate
        else:
            cell["lump"] += rate * min(remaining, hours[pid])
    for pid, cell in out.items():
        cell["per_hour"] = cell["steady"] + cell["lump"] / hours[pid]
    if unpriced:
        notes.append(f"{len(unpriced)} running session(s) have no rate, so their tail is not counted: "
                     + ", ".join(sorted(set(unpriced))[:6]))
    if unpooled:
        notes.append(f"{unpooled} running session(s) sit on no pool of this problem")
    return out, notes


# @beacon[
#   id=oc-allocator@make_pools,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=allocator pools: the pools and rates half of a seat-allocation-problem/1 from oc.sh usage --json (pacing window, five-hour window, peak clock, Kimi's standing 4 seats), usage_db rates --detail (band-blended rates per agent and seat kind, plus seatless rows) and view --running (each pool's tail_per_hour); --merge keeps the agent's programs, couplings, weights, current, its policy fields on pools and its hand rates where nothing was measured.,
# ]
def make_pools(inputs: dict, *, horizon=None, merge: dict | None = None, planned=None, known=None,
               remaining_hours: float = DEFAULT_REMAINING_HOURS, speed: bool = True, agents: Agents | None = None,
               families: dict | None = None, ledger: dict | None = None) -> tuple[dict, dict]:
    """The pools-and-rates half of a problem (a whole problem with ``merge``), and the context check reads."""
    agents = agents or Agents()
    families = provider_families() if families is None else families
    usage = inputs.get("usage")
    try:
        now = float(usage["subscriptions"]["generated_at"])
    except (KeyError, TypeError, ValueError):
        raise InputError("oc.sh usage --json: no subscriptions.generated_at") from None
    merge = merge or {}
    horizon = float(horizon or merge.get("horizon_hours") or DEFAULT_HORIZON)
    pools, meters, notes = meter_pools(usage, now, families, ledger, agents)
    read = {p["id"] for p in pools}
    standing = {p.get("id"): p for p in merge.get("pools") or [] if isinstance(p, dict)}
    for pool in pools:
        old = standing.get(pool["id"]) or {}
        for key in POLICY_KEYS:
            if key in old and (key != "budget" or "budget" in pool):
                pool[key] = old[key]
    for pid in sorted(set(standing) - read, key=str):
        old = standing[pid]
        try:
            alive = "budget" in old or _when(old.get("resets_at"), "resets_at").timestamp() > now
        except ProblemError:
            alive = False
        if alive:
            pools.append(dict(old))
            notes.append(f"{pid}: not in the meters; kept from the merged file as it stands")
        else:
            notes.append(f"{pid}: not in the meters and its reset has passed; dropped")
    units = {p["group"]: p.get("unit") for p in pools}
    table = sorted(((prefix, p["group"]) for p in pools
                    for prefix in (p.get("model_families") or families.get(p["group"], ()))), key=lambda x: -len(x[0]))
    rates = RateTable(inputs.get("rates"), agents, table, units, speed=speed)
    rows, thin = rates.problem_rows()
    rate_notes = []
    if thin:
        rate_notes.append(f"measured rates on under {MIN_SEAT_HOURS:g} seat-h left out: {', '.join(thin)}")
    if rates.preload:
        rate_notes.append(f"Conductor rates since the preload rewrite (usage_db's own cut) for {', '.join(rates.preload)}")
    measured = {(r["agent"], r.get("seat")) for r in rows}
    kept = [dict(r) for r in merge.get("rates") or [] if isinstance(r, dict) and (r.get("agent"), r.get("seat")) not in measured]
    hand = {}
    for r in kept:
        per = r.get("per_hour") if isinstance(r.get("per_hour"), dict) else {}
        if _is_num(per.get("mid")):
            hand[(r.get("agent"), r.get("seat"))] = float(per["mid"])
    for reason, names in sorted(rates.left_out.items()):
        rate_notes.append(f"rates left out ({reason}): {', '.join(sorted(names))}")
    if planned is None and merge.get("programs"):
        planned = {p.get("id") for p in merge["programs"] if isinstance(p, dict)}
    if known is None and planned is not None:
        known = set(planned)
    tails, tail_notes = running_tail(inputs.get("running"), pools, rates, hand, planned, known, now, horizon,
                                     remaining_hours)
    for pool in pools:
        cell = tails.get(pool["id"])
        if cell and cell["per_hour"] > 0:
            pool["tail_per_hour"] = _sig(cell["per_hour"])
            parts = []
            if cell["steady"]:
                parts.append(f"{_sig(cell['steady'], 3)}/h always on")
            if cell["lump"]:
                parts.append(f"{_sig(cell['lump'], 3)} more over ≤{remaining_hours:g} h")
            text = f"tail from {cell['sessions']} running session(s): " + ", ".join(parts)
            pool["note"] = f"{pool['note']}; {text}" if pool.get("note") else text
    problem = {"schema": SCHEMA_IN, "now": _iso(now), "horizon_hours": _count(horizon)}
    if "aim" in merge:
        problem["aim"] = merge["aim"]
    problem["pools"] = pools
    problem["rates"] = rows + kept
    for key in ("programs", "couplings", "weights", "current"):
        if key in merge:
            problem[key] = merge[key]
    window = f"{rates.since} to {rates.until}" if rates.since else "as given"
    all_notes = list(inputs.get("notes") or []) + notes + tail_notes
    problem["note"] = (f"pools and rates by oc.sh allocator pools: meters from oc.sh usage --json at {_iso(now)}, "
                       f"rates from usage_db rates ({window}; {len(rows)} measured, {len(kept)} kept by hand), tails "
                       "from view --running" + (": " + "; ".join(all_notes + rate_notes) if all_notes + rate_notes else ""))
    context = {"now": now, "meters": meters, "tails": tails, "rates": rates, "notes": all_notes,
               "rate_notes": rate_notes, "kept": len(kept)}
    return problem, context


def _in_force(current: dict) -> list:
    """The allocation in force, validated: [(id, name, level, {kind: {agent: count}}, off_peak kinds)]."""
    out = []
    for index, row in enumerate(current.get("programs") or []):
        where = f"current.programs[{index}]"
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise InputError(f"{where}: needs an id")
        rows = row.get("rows") or {}
        if not isinstance(rows, dict) or not all(isinstance(m, dict) and all(_is_num(v) for v in m.values())
                                                 for m in rows.values()):
            raise InputError(f"{where}.rows: must map seat kinds to {{agent: seats}}")
        out.append((row["id"], str(row.get("name") or row["id"]), str(row.get("level") or "postponed"),
                    {k: {a: float(v) for a, v in m.items() if v} for k, m in rows.items()},
                    set(row.get("off_peak") or [])))
    return out


def _project(model: Model, agents: Agents, programs: list) -> tuple[dict, list]:
    """The allocation's planned spend per pool group, exactly as the solver prices a scenario (peak and sit-out
    included). Returns (loads, rows it could not price as (agent, kind, program name))."""
    table = _prefix_table(model.groups)
    loads = {name: [0] * len(model.groups) for name in _LOADS}
    info, missing = {}, []
    for _pid, name, level, rows, off in programs:
        if level == "postponed":
            continue
        for kind in _seat_sort(rows):
            parts = []
            for agent, count in sorted(rows[kind].items()):
                if agent not in info:
                    try:
                        model_id = agents.model(agent, "current")
                    except ProblemError:
                        missing.append((agent, kind, name))
                        continue
                    group = _group_of(table, model_id)
                    if group is None:
                        missing.append((agent, kind, name))
                        continue
                    info[agent] = (0.0, len(info), group, model_family(model_id))
                if _rate(model.rates, agent, kind) is None:
                    missing.append((agent, kind, name))
                    continue
                parts.append((agent, count))
            if parts:
                option = _build_option(kind, tuple(parts), kind in off, info, model.rates, model.horizon)
                for effect in option.effects:
                    for load, value in zip(_LOADS, effect[1:]):
                        loads[load][effect[0]] += value
    return loads, missing


def _compliance(programs: list, running, applies_from: float | None) -> tuple[list, list]:
    """Each program of the allocation against its running sessions (page 1 §9): a session launched since the
    allocation applied must run an allocated agent (its own seat kind's row when the program has one); a postponed
    program launches nothing. Sessions from before the allocation are finishing their legs. Returns (rows, notes)."""
    sessions = [s for s in (running or {}).get("sessions") or [] if isinstance(s, dict) and s.get("owner_kind") == "program"]
    rows, notes = [], []
    named = {pid for pid, *_ in programs}

    def since_allocation(s) -> bool:
        started = s.get("started_at")
        return applies_from is None or not _is_num(started) or started / 1000.0 >= applies_from

    for pid, name, level, alloc, _off in programs:
        mine = [s for s in sessions if s.get("program") == pid]
        judged = [s for s in mine if since_allocation(s)]
        every = {a for agents_map in alloc.values() for a in agents_map}
        off = []
        for s in judged:
            agent, role = _session_agent(s), _session_role(s)
            if level == "postponed":
                off.append({"sid": s.get("sid"), "agent": agent, "seat_role": role, "why": "the program is postponed"})
                continue
            if agent is None:
                notes.append(f"{name}: session {s.get('sid')} has no agent to compare")
                continue
            kind = SEAT_KINDS.get(role)
            allowed = set(alloc[kind]) if kind in alloc else every
            if agent not in allowed:
                off.append({"sid": s.get("sid"), "agent": agent, "seat_role": role,
                            "why": f"allocated {', '.join(sorted(allowed)) or 'nothing'}"
                                   + (f" as {kind}" if kind in alloc else "")})
        status = ("off-allocation" if off else "postponed" if level == "postponed"
                  else "launching as allocated" if judged else "allocated; nothing launched since")
        rows.append({"id": pid, "name": name, "level": level, "status": status, "running": len(mine),
                     "from_before": len(mine) - len(judged), "off_allocation": off})
    strays = {}
    for s in sessions:
        if s.get("program") not in named and since_allocation(s):
            strays.setdefault(s.get("program"), []).append(s)
    for pid in sorted(strays, key=str):
        rows.append({"id": pid, "name": pid, "level": None, "status": "not in the allocation",
                     "running": len(strays[pid]), "from_before": 0,
                     "off_allocation": [{"sid": s.get("sid"), "agent": _session_agent(s), "seat_role": _session_role(s),
                                         "why": "its program is not in the allocation"} for s in strays[pid]]})
    return rows, notes


def _burn(window: dict | None) -> tuple:
    """(one-hour burn, line) from a reading's pace, or Nones when unmeasured, estimated or measured too briefly."""
    pace = (window or {}).get("pace") or {}
    h1 = (pace.get("burn_per_hour") or {}).get("h1") or {}
    line = pace.get("line_per_hour")
    if pace.get("estimated") or not _is_num(h1.get("rate")) or not _is_num(line) or (h1.get("measured_over_hours") or 0) < 0.75:
        return None, line if _is_num(line) else None
    return float(h1["rate"]), float(line)


# @beacon[
#   id=oc-allocator@check_allocation,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=allocator check: re-projects the allocation in force (a problem file whose current is the chosen scenario) against fresh meters, rates and running sessions with no model call; one row per pool (cold, on line, hot, dry; hot also when the last hour burned over twice both its line and what the plan and running sessions explain), per program (as allocated, or which session is off-allocation) and per clock event in the next hour (peak, reset, banked reset expiring); any reason makes the status look (exit 10).,
# ]
def check_allocation(allocation: dict, inputs: dict, *, window: float = DEFAULT_EVENT_WINDOW,
                     remaining_hours: float = DEFAULT_REMAINING_HOURS, agents: Agents | None = None,
                     families: dict | None = None, ledger: dict | None = None) -> dict:
    """Re-project ``allocation['current']`` on fresh inputs and say whether the allocator needs to look."""
    agents = agents or Agents()
    families = provider_families() if families is None else families
    current = allocation.get("current") if isinstance(allocation, dict) else None
    if not isinstance(current, dict) or not isinstance(current.get("programs"), list):
        raise InputError("the allocation file has no current: the scenario in force, with its programs")
    programs = _in_force(current)
    applies_from = None
    if current.get("applies_from") is not None:
        try:
            applies_from = _when(current["applies_from"], "current.applies_from").timestamp()
        except ProblemError as exc:
            raise InputError(str(exc)) from None
    planned = {pid for pid, _n, level, _r, _o in programs if level != "postponed"}
    known = {pid for pid, *_ in programs} | {p.get("id") for p in allocation.get("programs") or [] if isinstance(p, dict)}
    problem, ctx = make_pools(inputs, merge=allocation, planned=planned, known=known,
                              remaining_hours=remaining_hours, agents=agents, families=families, ledger=ledger)
    try:
        now_dt, horizon, aim, pools, _paced, groups = _pool_side(problem, families)
        rates = _validate_rates(problem, agents)
    except ProblemError as exc:
        raise InputError(f"the re-projected problem: {exc}") from None
    model = Model(problem, now_dt, horizon, aim, pools, groups, [], [], {}, (), False, [], None, [], [], [], rates)
    loads, missing = _project(model, agents, programs)
    now = ctx["now"]
    reasons, notes = [], list(ctx["notes"])
    allocated = {p.get("id"): p.get("state") for p in current.get("pools") or [] if isinstance(p, dict)}
    pool_rows = []
    by_id = {p.id: p for p in pools}
    for row in _pools_out(model, loads, set()):
        p, meter = by_id[row["id"]], ctx["meters"].get(row["id"]) or {}
        tail = ctx["tails"].get(row["id"]) or {}
        state, why = row["state"], None
        out = {"id": p.id, "group": p.group, "unit": p.unit, "state": state}
        if p.limit is not None:
            proj = row["projected_at_reset"]
            planned_hour = row["spend_in_horizon"]["mid"] / horizon
            burn, line = _burn(meter.get("window"))
            explained = planned_hour + tail.get("now", 0.0)
            out.update({"used": p.used, "limit": p.limit, "resets_at": _iso(p.reset.timestamp()),
                        "projected_at_reset": proj, "planned_per_hour": _sig(planned_hour),
                        "running_per_hour": _sig(tail.get("now", 0.0)), "tail_per_hour": _sig(p.tail),
                        "line_per_hour": line, "burn_per_hour": burn})
            if p.used >= aim["hard"] * p.limit:
                state, why = "dry", f"{_sig(100.0 * p.used / p.limit)}% used, at its {100 * aim['hard']:.0f}% hard cap"
            elif proj["mid"] > 100.0 * aim["hard"]:
                state, why = "hot", f"lands {proj['mid']}% at its reset ({_hm(p.reset.timestamp())})"
            elif burn is not None and line is not None and burn > 2.0 * max(line, explained):
                state, why = "hot", (f"burned {_sig(burn, 3)}/h in the last hour: over twice its line "
                                     f"({_sig(line, 3)}/h) and what the plan and running sessions explain "
                                     f"({_sig(explained, 3)}/h)")
            elif state == "cold":
                why = f"lands {proj['mid']}% at its reset"
            elif state == "on line":
                why = f"lands {proj['mid']}% at its reset"
        else:
            out.update({"budget": p.budget, "budget_used": row.get("budget_used"),
                        "running_per_hour": _sig(tail.get("now", 0.0))})
        if meter.get("stale"):
            out["stale"] = meter["stale"]
        out["state"], out["allocated_state"] = state, allocated.get(p.id)
        if why:
            out["why"] = why
        pool_rows.append(out)
        if state in ("hot", "dry") or (out["allocated_state"] and state != out["allocated_state"]
                                       and state != "pay as you go"):
            was = f" (allocated: {out['allocated_state']})" if out["allocated_state"] else ""
            reasons.append({"key": f"pool:{p.id}:{state}", "text": f"pool {p.id} is {state}{was}: {why or state}"})
    for agent, kind, name in missing:
        reasons.append({"key": f"rate-missing:{agent}:{kind}",
                        "text": f"{name} {kind}: no rate for {agent}, so its spend is not projected (add a hand rate "
                                "to the allocation file's rates)"})
    program_rows, compliance_notes = _compliance(programs, inputs.get("running"), applies_from)
    notes.extend(compliance_notes)
    for row in program_rows:
        for s in row["off_allocation"]:
            reasons.append({"key": f"program:{row['id']}:off-allocation:{s['sid']}",
                            "text": f"{row['name']}: {s['sid']} runs {s['agent']} ({s['seat_role'] or 'role unknown'})"
                                    f", off-allocation: {s['why']}"})
    events = []
    end = now + window * 3600.0
    seats = {g.name: loads["seats"][g.index] for g in groups}
    for pid in sorted(ctx["meters"]):
        meter = ctx["meters"][pid]
        acc, group = meter["reading"], meter["group"]
        peak = acc.get("peak") if isinstance(acc.get("peak"), dict) else None
        found = []
        if peak:
            if peak.get("now") and _is_num(peak.get("next_end")) and now < peak["next_end"] <= end:
                found.append(("peak_end", peak["next_end"], f"{pid} peak ends {_hm(peak['next_end'])}",
                              seats.get(group, 0) > 0))
            if not peak.get("now") and _is_num(peak.get("next_start")) and now < peak["next_start"] <= end:
                found.append(("peak_start", peak["next_start"],
                              f"{pid} peak starts {_hm(peak['next_start'])} (×{peak.get('multiplier')})",
                              seats.get(group, 0) > 0))
        if pid in by_id and by_id[pid].reset is not None and now < by_id[pid].reset.timestamp() <= end:
            at = by_id[pid].reset.timestamp()
            found.append(("reset", at, f"{pid} resets {_hm(at)}", True))
        for banked in acc.get("banked_resets") or []:
            if isinstance(banked, dict) and _is_num(banked.get("expires_at")) and now < banked["expires_at"] <= end \
                    and banked.get("usable_now") is not False:
                found.append(("banked_expiry", banked["expires_at"],
                              f"{pid}: a banked reset expires {_hm(banked['expires_at'])} ({banked.get('title') or 'reset'})",
                              True))
        for kind, at, text, trips in found:
            minutes = max(0, int(round((at - now) / 60.0)))
            event = {"kind": kind, "pool": pid, "at": _iso(at), "in_minutes": minutes, "text": f"{text}, in {minutes} min",
                     "trips": trips}
            events.append(event)
            if trips:
                reasons.append({"key": f"event:{kind}:{pid}:{_iso(at)}", "text": event["text"]})
    events.sort(key=lambda e: (e["at"], e["pool"], e["kind"]))
    status = "look" if reasons else "quiet"
    return {"schema": CHECK_SCHEMA, "now": _iso(now), "status": status,
            "exit": EXIT_LOOK if reasons else EXIT_QUIET,
            "allocation": {"name": current.get("name"), "applies_from": current.get("applies_from")},
            "reasons": reasons, "pools": pool_rows, "programs": program_rows, "events": events,
            "event_window_hours": window, "notes": notes, "rate_notes": ctx["rate_notes"]}


def render_check(report: dict) -> str:
    """The check as text: a line per pool, per program and per clock event, then the reasons (or nothing to do)."""
    alloc = report.get("allocation") or {}
    head = f"oc.sh allocator check · {report['now']} · allocation {alloc.get('name') or '(unnamed)'}"
    if alloc.get("applies_from"):
        head += f", applies from {alloc['applies_from']}"
    lines = [head, "pools"]
    width = max((len(p["id"]) for p in report["pools"]), default=8)
    for p in report["pools"]:
        if "projected_at_reset" in p:
            proj = p["projected_at_reset"]
            text = (f"lands {proj['mid']}% ({proj['low']}–{proj['high']}) at its reset {p['resets_at'][5:16]}Z · "
                    f"planned {p['planned_per_hour']}/h · running {p['running_per_hour']}/h")
            if p.get("burn_per_hour") is not None:
                text += f" · burn {_sig(p['burn_per_hour'], 3)}/h"
            if p.get("line_per_hour") is not None:
                text += f" · line {_sig(p['line_per_hour'], 3)}/h"
        else:
            text = f"budget ${p.get('budget')} · running {p['running_per_hour']}/h"
        if p.get("allocated_state") and p["allocated_state"] != p["state"]:
            text += f" · allocated: {p['allocated_state']}"
        if p.get("stale"):
            text += f" · {p['stale']}"
        lines.append(f"  {p['id']:<{width}}  {p['state']:<12} {text}")
    lines.append("programs")
    width = max((len(str(p["name"])) for p in report["programs"]), default=8)
    for p in report["programs"]:
        text = p["status"]
        if p["running"]:
            text += f" · {p['running']} running" + (f" ({p['from_before']} from before the allocation)"
                                                    if p["from_before"] else "")
        for s in p["off_allocation"]:
            text += f" · {s['sid']} {s['agent']} ({s['seat_role'] or '?'}): {s['why']}"
        lines.append(f"  {str(p['name']):<{width}}  {str(p['level'] or '—'):<10} {text}")
    hours = report.get("event_window_hours", DEFAULT_EVENT_WINDOW)
    lines.append(f"clock events, next {hours:g} h" + ("" if report["events"] else ": none"))
    for e in report["events"]:
        lines.append(f"  {e['text']}" + ("" if e["trips"] else " (no seats planned there)"))
    for note in report.get("notes") or []:
        lines.append(f"note: {note}")
    if report["reasons"]:
        lines.append(f"look: {len(report['reasons'])} reason(s)")
        lines.extend(f"  - {r['text']}" for r in report["reasons"])
    else:
        lines.append("quiet: nothing to do")
    return "\n".join(lines) + "\n"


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


def _inputs(args: argparse.Namespace) -> dict:
    return read_inputs(usage=args.usage, rates=args.rates, running=args.running, since=args.since)


def _pools_command(args: argparse.Namespace) -> int:
    try:
        merge = _load_json(args.merge, "--merge") if args.merge else None
        if merge is not None and not isinstance(merge, dict):
            raise InputError(f"--merge {args.merge}: not a problem object")
        problem, ctx = make_pools(_inputs(args), horizon=args.horizon, merge=merge,
                                  remaining_hours=args.remaining_hours, speed=not args.no_speed,
                                  agents=Agents(args.agents_dir))
    except InputError as exc:
        print(f"oc.sh allocator pools: {exc}", file=sys.stderr)
        return EXIT_UNREADABLE
    text = json.dumps(problem, indent=2, ensure_ascii=False) + "\n"
    summary = (f"{len(problem['pools'])} pools, {len(problem['rates'])} rates ({ctx['kept']} kept by hand), "
               f"{sum(1 for p in problem['pools'] if p.get('tail_per_hour'))} with a tail")
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"{summary} → {args.out}")
        for note in ctx["notes"] + ctx["rate_notes"]:
            print(f"note: {note}")
    else:
        sys.stdout.write(text)
        for note in ctx["notes"] + ctx["rate_notes"]:
            print(f"note: {note}", file=sys.stderr)
    return 0


def _check_command(args: argparse.Namespace) -> int:
    try:
        allocation = _load_json(args.allocation, "--allocation")
        report = check_allocation(allocation, _inputs(args), window=args.window,
                                  remaining_hours=args.remaining_hours, agents=Agents(args.agents_dir))
    except InputError as exc:
        if args.json:
            print(json.dumps({"schema": CHECK_SCHEMA, "status": "unreadable", "exit": EXIT_UNREADABLE,
                              "error": str(exc)}, ensure_ascii=False))
        print(f"oc.sh allocator check: {exc}", file=sys.stderr)
        return EXIT_UNREADABLE
    sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n" if args.json else render_check(report))
    return report["exit"]


def _read_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", default=DEFAULT_RATES_SINCE,
                        help=f"the rate table's window, passed to usage_db rates (default {DEFAULT_RATES_SINCE})")
    parser.add_argument("--remaining-hours", type=float, default=DEFAULT_REMAINING_HOURS,
                        help="how much longer a running quick job or helper is expected to spend, for the tail "
                             f"(default {DEFAULT_REMAINING_HOURS:g})")
    parser.add_argument("--usage", help="read the meters from this oc.sh usage --json file instead of the command")
    parser.add_argument("--rates", help="read the rates from this usage_db rates --json [--detail] file instead")
    parser.add_argument("--running", help="read the running sessions from this view --running --json file instead")
    parser.add_argument("--agents-dir", default=str(AGENTS_DIR),
                        help="where the agent files are (default: this repository's agents/agent)")


# @beacon[
#   id=oc-allocator@main,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Routes original verbs and lazy Stage 2 handlers with a useful description for each verb; top-level help imports no optional gate and status retains its legacy fallback when needed.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Describe each allocator verb without eagerly importing its optional owner."""
    import importlib
    import importlib.util

    argv = list(sys.argv[1:] if argv is None else argv)
    dispatch = {
        "programs": ("oc_allocator_compile", "main", "G2"),
        "price": ("oc_allocator_price", "main", "G2"),
        "run": ("oc_allocator_loop", "main_run", "G1"),
        "setup": ("oc_allocator_plan", "setup", "G3"),
        "replay": ("oc_allocator_replay", "main", "G4"),
        **{verb: ("oc_allocator_loop", None, "G1") for verb in ("act", "freeze", "go", "undo", "timer")},
        **{verb: ("oc_allocator_cockpit", None, "G4") for verb in
           ("status", "why", "what-if", "pin", "never", "hold", "set")},
    }
    descriptions = {
        "programs": "read saved statements and show compiled programs",
        "price": "price a program plan or compare alternatives",
        "run": "take one look in the current allocator mode",
        "setup": "set up the optional plan solver",
        "replay": "reproduce allocator benchmarks from recorded history",
        "act": "act on these queue roots or words, or all",
        "freeze": "keep looking; only login recommendations may go to the Manager",
        "go": "return to the mode before freeze",
        "undo": "restore the previous allocation and pin it six hours",
        "timer": "install, remove or inspect the fifteen-minute user timer",
        "status": "the latest decision, every pool and what changes next",
        "why": "the setting, rule, reading and break-even of a recorded choice",
        "what-if": "re-solve the recorded problem; change nothing anywhere",
        "pin": "keep one program ladder or role on its cast",
        "never": "remove a seat from a ladder, group or role on the ladders page",
        "hold": "fix one program's lines, or lift the hold with off",
        "set": "change just one program's class or care",
    }

    def handoff(verb, arguments, row=None):
        module_name, handler, gate = row or dispatch[verb]
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name != module_name:
                raise
            if "--help" in arguments or "-h" in arguments:
                print(f"usage: oc.sh allocator {verb} [options]\n\n"
                      f"{descriptions.get(verb, verb)}\n\n{verb}: not built yet ({gate})")
                return 0
            print(f"{verb}: not built yet ({gate})")
            return 2
        if ("--help" in arguments or "-h" in arguments) and module_name != "oc_allocator_cockpit":
            print(descriptions.get(verb, verb) + "\n")
        return getattr(module, handler or "main")(arguments if handler else [verb, *arguments])

    status_fallback = (importlib.util.find_spec("oc_allocator_cockpit") is None and
                       importlib.util.find_spec("allocator_status") is not None)
    if argv and argv[0] in dispatch and not (argv[0] == "status" and status_fallback):
        return handoff(argv[0], argv[1:])
    if argv and argv[0] == "solve":
        file_arg = next((value.split("=", 1)[1] for value in argv if value.startswith("--file=")), None)
        if "--file" in argv and argv.index("--file") + 1 < len(argv):
            file_arg = argv[argv.index("--file") + 1]
        if file_arg:
            try:
                schema = _load_json(file_arg, "--file").get("schema")
            except InputError:
                schema = None          # The original handler keeps its existing error.
            if schema == "seat-allocation-problem/2":
                return handoff("solve", argv[1:], ("oc_allocator_plan", "main", "G3"))
    parser = argparse.ArgumentParser(
        prog="oc.sh allocator",
        description="The seat allocator's deterministic fit and its meters (design page 2, [ap:F2VZM6]).",
        epilog="Exit codes: solve 0 solved, 3 no_solution, 4 too_complex, 2 a malformed problem (the message names the "
               "field); pools 0 written, 2 inputs unreadable; check 0 nothing to do, 10 look (reasons on stdout), "
               "2 inputs unreadable.")
    verbs = parser.add_subparsers(dest="verb", required=True)
    import allocator_actuation
    allocator_actuation.add_verb(verbs, _read_options)
    for verb in dispatch:
        if verb != "status" or not status_fallback:
            verbs.add_parser(verb, add_help=False, help=descriptions[verb])
    pools_parser = verbs.add_parser(
        "pools", help="write the pools and rates half of a problem from the meters, the rate table and the running "
                      "sessions")
    pools_parser.add_argument("--horizon", type=float, help="horizon_hours (default: the merged file's, else 24)")
    pools_parser.add_argument("--merge", help="a problem file whose programs, couplings, weights, current, pool policy "
                                              "(budget, max_seats, monthly_price) and hand rates to keep: the output is "
                                              "then a whole problem")
    pools_parser.add_argument("--out", help="write the JSON here instead of printing it")
    pools_parser.add_argument("--no-speed", action="store_true",
                              help="write no speed (every agent 1.0) instead of usage_db's relative tokens a second")
    _read_options(pools_parser)
    if status_fallback:
        import allocator_status
        allocator_status.add_verb(verbs, _read_options)
    check_parser = verbs.add_parser(
        "check", help="re-project the allocation in force against fresh meters and running sessions (no model call)")
    check_parser.add_argument("--allocation", required=True,
                              help="a problem file whose current is the scenario in force (current.applies_from: "
                                   "when it was sent)")
    check_parser.add_argument("--json", action="store_true", help="print the seat-allocation-check/1 JSON")
    check_parser.add_argument("--window", type=float, default=DEFAULT_EVENT_WINDOW,
                              help=f"hours ahead for clock events (default {DEFAULT_EVENT_WINDOW:g})")
    _read_options(check_parser)
    import allocator_telemetry
    allocator_telemetry.add_verb(verbs, _read_options)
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
    if getattr(args, "handler", None) is not None:
        return args.handler(args)
    if args.verb == "pools":
        if (args.horizon is not None and args.horizon <= 0) or args.remaining_hours < 0:
            parser.error("--horizon must be above 0 and --remaining-hours at least 0")
        return _pools_command(args)
    if args.verb == "check":
        if args.window <= 0 or args.remaining_hours < 0:
            parser.error("--window must be above 0 and --remaining-hours at least 0")
        return _check_command(args)
    if args.scenarios < 1 or args.node_limit < 1 or args.time_limit <= 0:
        parser.error("--scenarios and --node-limit must be at least 1, --time-limit above 0")
    return _solve_command(args)


if __name__ == "__main__":
    sys.exit(main())
