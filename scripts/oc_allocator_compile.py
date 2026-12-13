"""Dan's words and lists into allocator-programs/1, without Workflowy or a solver.

Contract [ap:1J8RYL] rev 1, §5.4 and §6.2–§6.5. The page owns every
ladder name and role mapping. LANGUAGE owns the existing vocabulary and numbers;
DEMAND_LANGUAGE separately owns the opt-in demand words and fixed priors.
Unknown page keys are text; unresolved seats are reported, not guessed.
"""
from __future__ import annotations

import argparse
import copy
from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from oc_allocator import Agents, AGENTS_DIR, RULES, model_family, provider_families, _group_of, _ledger_settings
import seat_roles   # config/launch_modes.toml's launch-mode authority, read by the one stdlib registry loader


# @beacon[
#   id=oc-allocator-compile@LANGUAGE,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=The allocator's one language table: ordinal classes tiers care audit levels and derived defaults including Dan's five minute solve budget.,
# ]
LANGUAGE = {
    "classes": {
        "critical": {"share": 1.0, "patience_hours": 12, "acceptable_after_hours": 4, "last_resort_after_hours": 12},
        "important": {"share": 1 / 2, "patience_hours": 36, "acceptable_after_hours": 12, "last_resort_after_hours": 36},
        "ordinary": {"share": 1 / 3, "patience_hours": 72, "acceptable_after_hours": 23, "last_resort_after_hours": 72},
        "background": {"share": 1 / 4, "patience_hours": 168, "acceptable_after_hours": 54, "last_resort_after_hours": 168},
    },
    "tiers": {
        "preferred": {"rating_band": [1, 3], "rating": 1, "q": 1.0},
        "acceptable": {"rating_band": [4, 6], "rating": 4, "q": 0.8},
        "last_resort": {"rating_band": [7, 9], "rating": 7, "q": 0.5},
    },
    "care": {
        "strict": {"importance": 10, "band": [10, 10]},
        "careful": {"importance": 8, "band": [8, 9]},
        "flexible": {"importance": 5, "band": [5, 7]},
        "open": {"importance": 2, "band": [1, 4]},
    },
    "audit_levels": {
        "thorough": {"each": "dual", "repair_rounds": 2, "wave": False},
        "standard": {"each": "single", "repair_rounds": 1, "wave": False},
        "light": {"each": None, "repair_rounds": 1, "wave": True},
    },
    "audit_add_on": "final",
    "defaults": {
        "class": "ordinary", "care": "strict", "queue_decay": 0.9,
        "aim": 0.95, "hard_cap": 1.0, "window_watch": 0.9, "unfilled": 0.9,
        "throttle_hours": 4, "wait_hours": 3, "credit_hours": 24,
        "seat_stand_hours": 6, "dwell_minutes": 45, "kappa_line_hours": 0.25,
        "near_tie": 0.01, "max_lines": 3, "look_minutes": 15, "solve_seconds": 600,
        "period_grid_hours": [6, 12, 18, 24, 36, 48, 72, 96, 120, 144, 168],
    },
}


# @beacon[
#   id=oc-allocator-compile@DEMAND_LANGUAGE,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=The separate opt-in demand table owns fixed cadence meanings, shape priors and constants; its derived values are committed with the table and never recomputed at a look.,
# ]
DEMAND_LANGUAGE = {
    "words": {
        "flat_out": {"d": 1, "d90": 1, "label": "stated",
                     "meaning": "every allowed line, every hour (today's assumption; by definition, no derivation)"},
        "working": {
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.working.d.
            "d": 0.14481110456782853,
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.working.d90, capped.
            "d90": 1,
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.working.label.
            "label": "stated",
            "meaning": "a program in its working stretch",
        },
        "daily": {
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.daily.d.
            "d": 0.03708820625760462,
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.daily.d90, capped.
            "d90": 0.23715936633748994,
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.daily.label.
            "label": "stated",
            "meaning": "about an hour a day on each line (Dan's example)",
        },
        "occasional": {
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.occasional.d.
            "d": 0.012741388888270767,
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.occasional.d90, capped.
            "d90": 0.07489212963316176,
            # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): words.occasional.label.
            "label": "stated",
            "meaning": "less than half an hour a day on each line",
        },
    },
    "shapes": {
        "full": {"d": 1, "d90": 1, "conductor": 1.0, "lines_possible": None, "label": "prior"},
        # derivation-2026-11-03-2026-11-17.json [2026-11-03T00:00:00Z, 2026-11-17T00:00:00Z): quick_conductor.prior, already max(0.10, min(1, raw_median)).
        "quick": {"d": 1, "d90": 1, "conductor": 1, "lines_possible": 1, "label": "prior"},
        "relay_series": {"d": 1, "d90": 1, "conductor": 1.0, "lines_possible": None,
                         "label": "prior (no relay population yet)"},
    },
    "constants": {
        "burst_floor_hours": 2.25, "burst_window_hours": 6,
        "conductor_min": 0.10, "support_min": 0.01, "duty_min": 0.01,
        "idle_split_hours": 2.0, "prior_weight_days": 1,
    },
}


# @beacon[
#   id=oc-allocator-compile@resolve_demand,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Resolves the one policy demand home (then a rooted queue entry) with exact grammar and fixed table priors; the retired stage_configuration split home is never consulted, and unreadable sections return one named note without fallback or a compile refusal.,
# ]
def resolve_demand(data, entry, words):
    """Resolve A0 §4 into (block, error), neither deriving nor changing inputs.

    Presence is key existence, not truthiness. Policy's demand is the one
    authoritative home; the retired stage_configuration split home is never
    consulted. Rooted queue entries are not homes, even when the ordinary
    policy inheritance uses the queue entry. A malformed first home keeps
    today's plan, never a later home's section.
    """
    if isinstance(entry, dict) and "policy" in entry and (not isinstance(data, dict) or "policy" not in data):
        data, entry = entry, data
    policy = (data.get("policy") if isinstance(data, dict) else None) or {}
    if "demand" in policy:
        source, section, home = "policy", policy["demand"], "program policy"
    elif isinstance(entry, dict) and not entry.get("program") and "demand" in entry:
        source, section, home = "queue_entry", entry["demand"], "queue entry"
    else:
        return None, None

    error = None
    if not isinstance(section, dict):
        error = "use a mapping with shape and optional cadence, lines, work_left"
    elif section.keys() - {"shape", "cadence", "lines", "work_left"}:
        extra = ", ".join(repr(key) for key in section
                          if key not in {"shape", "cadence", "lines", "work_left"})
        error = f"unknown demand key {extra}"
    elif "shape" not in section:
        error = f"shape is required ({', '.join(DEMAND_LANGUAGE['shapes'])})"
    elif not isinstance(section["shape"], str) or section["shape"] not in DEMAND_LANGUAGE["shapes"]:
        error = f"shape {section['shape']!r} is not a demand shape ({', '.join(DEMAND_LANGUAGE['shapes'])})"
    elif "cadence" in section and (
            not isinstance(section["cadence"], str) or section["cadence"] not in DEMAND_LANGUAGE["words"]):
        error = f"cadence {section['cadence']!r} is not a demand word ({', '.join(DEMAND_LANGUAGE['words'])})"
    else:
        for field, key, minimum in (("lines", "possible_now", 1), ("work_left", "pieces", 0)):
            if field not in section:
                continue
            value = section[field]
            if not isinstance(value, dict) or value.keys() != {key}:
                error = f"{field} must be a mapping with only {key}"
            elif type(value[key]) is not int or value[key] < minimum:
                error = f"{field}.{key} must be a whole number at least {minimum}"
            if error:
                break
    if error:
        return None, f"{words}: demand section in its {home} is unreadable: {error}; planned as today"

    shape = DEMAND_LANGUAGE["shapes"][section["shape"]]
    cadence = section.get("cadence")
    prior = DEMAND_LANGUAGE["words"][cadence] if cadence is not None else shape
    return {
        "schema": "program-demand/1", "source": source, "shape": section["shape"], "cadence": cadence,
        "lines_possible": section["lines"]["possible_now"] if "lines" in section else shape["lines_possible"],
        "work_left": copy.deepcopy(section.get("work_left")),
        "prior": {"d": prior["d"], "d90": prior["d90"], "conductor": shape["conductor"], "label": prior["label"]},
        "constants": copy.deepcopy(DEMAND_LANGUAGE["constants"]),
    }, None


def state_dir() -> Path:
    return Path(os.environ.get("OC_ALLOCATOR_STATE", "~/.local/state/opencode-companion/allocator")).expanduser()


def _jsonable(value):
    """Keep extra YAML scalars as deterministic JSON data, not parse refusals."""
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_jsonable(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def care_value(value, where="care") -> tuple[str, int]:
    if isinstance(value, str) and value in LANGUAGE["care"]:
        return value, LANGUAGE["care"][value]["importance"]
    if type(value) is int and 1 <= value <= 10:
        return next((name, value) for name, row in LANGUAGE["care"].items()
                    if row["band"][0] <= value <= row["band"][1])
    raise ValueError(f"{where}: use strict, careful, flexible, open, or an importance from 1 to 10")


def rating_tier(rating) -> str | None:
    if type(rating) is not int or not 1 <= rating <= 10:
        raise ValueError("ratings: use a rating from 1 to 10")
    return next((name for name, row in LANGUAGE["tiers"].items()
                 if row["rating_band"][0] <= rating <= row["rating_band"][1]), None)


def _role(value) -> str:
    # StageConfiguration identifiers use underscores; ledger labels use spaces.
    return " ".join(str(value).replace("_", " ").casefold().split())


# @beacon[
#   id=oc-allocator-compile@_launch_modes,
#   slice_labels=opc-allocator,opc-fork-lane,
#   kind=ast,
#   comment=Normalize native route launch-mode declarations through config/launch_modes.toml (seat_roles.normalize_launch_modes), rejecting an empty declaration, beside the _ladder_launch_mode and _cast_launch_mode delegates to the same registry.,
# ]
def _launch_modes(value) -> tuple[str, ...]:
    """Normalize a native entry's launch declaration through config/launch_modes.toml (the registry authority):
    None takes its default native mode, a bare string is one mode, only declared modes pass (duplicates dropped in
    first-seen order), and an empty list or tuple names none."""
    if isinstance(value, (list, tuple)) and not value:
        raise ValueError("native launch must name at least one launch mode")
    return seat_roles.normalize_launch_modes(value)


def _route_launch(value, mode: str | None = None):
    """Project a native route's declared launch modes for an optional requested launch mode.

    With mode=None, returns the catalog declaration (a scalar string for one mode, a list of
    strings for multiple modes). With a mode (such as 'conductor' or 'quick'), returns that
    mode when the entry declares it, else the entry's declared launch unchanged.
    """
    modes = _launch_modes(value)
    if mode is not None and mode in modes:
        return mode
    return modes[0] if len(modes) == 1 else list(modes)


def _ladder_launch_mode(ladder_name: str, mapped_roles: list[str]) -> str:
    """A ladder's launch mode by config/launch_modes.toml (seat_roles.ladder_launch_mode): its Conductor mode when
    the ladder or a mapped role is a Conductor one, else the default native mode."""
    return seat_roles.ladder_launch_mode(ladder_name, mapped_roles)


def _cast_launch_mode(row: dict, roles: dict | None = None) -> str:
    """A cast row's launch mode by config/launch_modes.toml (seat_roles.cast_launch_mode): its Conductor mode for a
    Conductor role or Conductor-ladder mapping, else the default native mode."""
    return seat_roles.cast_launch_mode(row, roles)


def role_ladder(role: str | None, roles: dict[str, str], ladders: dict | None = None) -> str | None:
    """Resolve one role word through the allocator's normalized `roles:` map (hyphen-folded too); None if unmapped."""
    if not role or not isinstance(roles, dict):
        return None
    key = _role(role)
    folded = " ".join(key.replace("-", " ").split())
    target = roles.get(key) or roles.get(folded)
    if target is None:
        for raw_key, candidate in roles.items():
            rk = _role(raw_key)
            if rk in (key, folded) or " ".join(rk.replace("-", " ").split()) == folded:
                target = candidate
                break
    if not isinstance(target, str) or not target.strip():
        return None
    target = target.strip()
    if ladders is not None and target not in ladders:
        return None
    return target


def is_chinese_model(model: str | None) -> bool:
    """Whether `model`'s maker family is in the allocator's RULES['no_chinese'] exclusion table."""
    return bool(model) and model_family(model) in RULES["no_chinese"]


# @beacon[
#   id=oc-allocator-compile@ladder_policy,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Export one seat-ladders/1 block's ladders, normalized role-to-ladder map, RULES['no_chinese'] exclusion, and effective openrouter cash_routes (empty when pools.openrouter_dollars_a_day is 0 or rules.cash_routes is omitted), sharing the compile's own role and SeatCatalog rules.,
# ]
def ladder_policy(block: dict | None, *, agents_dir: str | Path = AGENTS_DIR) -> dict:
    """Read ladders, normalized roles, RULES['no_chinese'], and standing OpenRouter cash_routes from one ladders block.

    Accepts either a full seat-ladders/1 block (`seat_ladders`, `roles`, `rules`, `pools`) or a bare `seat_ladders`
    dict (legacy callers/mocks). Standing OpenRouter cash is open only when `rules.cash_routes` names the route AND
    `pools.openrouter_dollars_a_day` is not zero or disabled.
    """
    block = block if isinstance(block, dict) else {}
    ladders = block["seat_ladders"] if isinstance(block.get("seat_ladders"), dict) else block
    raw_roles = block.get("roles") if isinstance(block.get("roles"), dict) else {}
    rules = block.get("rules") if isinstance(block.get("rules"), dict) else {}
    pools = block.get("pools") if isinstance(block.get("pools"), dict) else {}
    roles: dict[str, str] = {}
    for role_name, ladder_name in raw_roles.items():
        if not isinstance(ladder_name, str) or not ladder_name.strip():
            continue
        target = ladder_name.strip()
        key = _role(role_name)
        if key:
            roles[key] = target
            folded = " ".join(key.replace("-", " ").split())
            if folded and folded != key:
                roles.setdefault(folded, target)
    budget = pools.get("openrouter_dollars_a_day")
    cash_open = (budget is None
                 or (isinstance(budget, (int, float)) and not isinstance(budget, bool) and budget > 0))
    raw_cash = rules.get("cash_routes")
    cash_routes: set[str] = set()
    if cash_open and isinstance(raw_cash, (list, tuple)):
        catalog = SeatCatalog(agents_dir)
        for entry in raw_cash:
            if not isinstance(entry, str) or not entry.strip():
                continue
            for route in catalog.resolve(entry.strip()):
                agent = str(route["agent"])
                cash_routes.add(agent)
                cash_routes.add(agent.removeprefix("quick-"))
    return {
        "ladders": ladders,
        "roles": roles,
        "no_chinese": RULES["no_chinese"],
        "cash_routes": frozenset(cash_routes),
    }


# @beacon[
#   id=oc-allocator-compile@SeatCatalog,
#   slice_labels=opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Resolve agent names, quick twins and model@level routes directly from agent_catalog and its native quick projection, including declared launch modes and role-specific launch projection; explicit legacy fixture directories retain their own model frontmatter reader.,
# ]
class SeatCatalog:
    """Resolve names exactly, then quick-NAME, or every route of model@level.

    Agents owns the model reader and the allocator's existing provider-prefix
    mapping owns the pools, including registry-defined ledger providers.
    Host-only native entries read their eligible launch modes from the catalog
    projection instead of hard-coding quick-only.
    """

    def __init__(self, directory: Path | str | None = None):
        import agent_catalog
        self.directory = Path(directory) if directory is not None else None
        self.live = (self.directory is None or self.directory == agent_catalog.DEFAULT_PATH
                     or not self.directory.is_dir() or not any(self.directory.glob("*.md")))
        if self.live:
            self.directory = None
        self.agents = Agents(self.directory)
        families = provider_families()
        for account, settings in _ledger_settings().items():
            families[account.split(":", 1)[-1]] = tuple(f"{p}/" for p in settings.get("providers", []))
        self.table = sorted(((prefix, pool) for pool, prefixes in families.items()
                             for prefix in prefixes), key=lambda item: (-len(item[0]), item))
        self.cache = {}

    def route(self, name, *, launch=None):
        import agent_catalog
        catalog = agent_catalog.load_catalog() if self.live else None
        if not self.live and name in self.cache:
            cached = self.cache[name]
        else:
            from oc_backend import native_quick_worker
            native = native_quick_worker(name)
            if native:
                cached = {"agent": name, "seat": f"{native['model']}@{native['effort']}",
                          "model": f"{native['backend']}/{native['model']}", "pool": native["family"],
                          "launch": _route_launch(native.get("launch"))}
            else:
                model = self.agents.model(name, "seat")
                if self.live:
                    ref = catalog[name].model_ref
                else:
                    text = (self.directory / f"{name}.md").read_text(encoding="utf-8")
                    front = text.split("\n---", 1)[0] if text.startswith("---") else text
                    ref = next(line.partition(":")[2].strip().strip("'\"")
                               for line in front.splitlines() if line.startswith("model:"))
                level = ref.partition("#")[2] or "default"
                cached = {"agent": name, "seat": f"{model.partition('/')[2] or model}@{level}",
                          "model": model, "pool": _group_of(self.table, model)}
            self.cache[name] = cached
        result = dict(cached)
        if "launch" in result:
            result["launch"] = _route_launch(result["launch"], launch)
        return result

    def resolve(self, entry, *, launch=None):
        if not isinstance(entry, str):
            return []
        import agent_catalog
        import model_catalog
        catalog = agent_catalog.load_catalog() if self.live else None
        if "@" in entry:
            routes = []
            from oc_backend import native_quick_workers
            names = sorted((set(catalog) if self.live else
                            {file.stem for file in self.directory.glob("*.md")}) | native_quick_workers().keys())
            for name in names:
                try:
                    route = self.route(name, launch=launch)
                except (agent_catalog.InvalidAgentCatalogError, model_catalog.InvalidModelsConfig):
                    raise
                except (ValueError, OSError):
                    continue
                if route["seat"] == entry:
                    routes.append(route)
            return routes
        for name in (entry, f"quick-{entry}"):
            try:
                return [self.route(name, launch=launch)]
            except (agent_catalog.InvalidAgentCatalogError, model_catalog.InvalidModelsConfig):
                raise
            except (ValueError, OSError):
                continue
        return []


def _listed(block, catalog, unresolved, where, *, launch=None):
    """Canonical seats, with ratings overriding tiers even across route aliases."""
    rows = {}
    for tier, language in LANGUAGE["tiers"].items():
        entries = block.get(tier, [])
        entries = [entries] if isinstance(entries, str) else entries or []
        for entry in entries:
            _enter(rows, entry, language["rating"], catalog, unresolved, where, "ladder", launch=launch)
    for entry, rating in (block.get("ratings") or {}).items():
        rating_tier(rating)
        routes = catalog.resolve(entry, launch=launch)
        if not routes:
            unresolved.append({"entry": entry, "where": where})
        for route in routes:
            old = rows.get(route["seat"])
            if old:
                old["rating"] = rating
                _add_route(old, route)
            else:
                _enter(rows, entry, rating, catalog, unresolved, where, "ladder", launch=launch)
    return rows


def _add_route(row, route):
    out = {key: route[key] for key in ("agent", "pool")}
    if route.get("launch"):
        out["launch"] = route["launch"]
    if out not in row["routes"]:
        row["routes"].append(out)


def _enter(rows, entry, rating, catalog, unresolved, where, source, *, launch=None):
    routes = catalog.resolve(entry, launch=launch)
    if not routes:
        unresolved.append({"entry": entry, "where": where})
    for route in routes:
        seat = route["seat"]
        if seat not in rows:
            rows[seat] = {"agent": entry, "seat": seat, "rating": rating,
                          "routes": [], "source": source, "family": model_family(route["model"])}
        _add_route(rows[seat], route)


def _keys(entries, catalog, unresolved, where):
    result = set()
    for entry in entries or []:
        routes = catalog.resolve(entry)
        if not routes:
            unresolved.append({"entry": entry, "where": where})
        result.update(route["seat"] for route in routes)
    return result


def _cast_rows(data, supplied):
    if isinstance(supplied, dict):
        supplied = supplied.get("cast")
    rows = supplied if supplied is not None else data.get("cast", [])
    if not rows:
        rows = [{**row, "role": row.get("seat_role") or row.get("role")}
                for row in data.get("running_sessions", [])]
    return rows if isinstance(rows, list) else []


def _cast_identity(row, catalog, *, launch=None, roles=None):
    row = copy.deepcopy(row)
    mode = launch if launch is not None else _cast_launch_mode(row, roles)
    resolved = catalog.resolve(row["agent"], launch=mode) if row.get("agent") else []
    model = row.get("model")
    if model:
        level = row.get("variant") or row.get("level") or model.partition("#")[2]
        level = level or (resolved[0]["seat"].rpartition("@")[2] if resolved else "default")
        model = model.partition("#")[0]
        row["seat"] = f"{model.partition('/')[2] or model}@{level}"
        row["routes"] = [{"agent": row.get("agent"), "pool": _group_of(catalog.table, model)}]
    elif resolved:
        row["seat"] = resolved[0]["seat"]
        if row.get("variant"):
            row["seat"] = row["seat"].rpartition("@")[0] + "@" + row["variant"]
        row["routes"] = [{k: r[k] for k in ("agent", "pool", "launch") if k in r} for r in resolved]
    return row


def _strict_seats(rows, roles, catalog, unresolved, where, fallback, *, launch=None):
    result = {}
    for row in rows:
        if not isinstance(row, dict) or _role(row.get("role")) not in {_role(r) for r in roles}:
            continue
        row = _cast_identity(row, catalog, launch=launch)
        if row.get("seat"):
            result[row["seat"]] = {"agent": row.get("agent"), "seat": row["seat"], "rating": 1,
                                   "routes": row.get("routes", []), "source": "cast",
                                   "family": model_family(row.get("model") or row["seat"])}
        elif row.get("agent"):
            unresolved.append({"entry": row["agent"], "where": where})
    if not result:
        # A price prior, not permission to send a different seat.
        result = copy.deepcopy({k: v for k, v in fallback.items() if rating_tier(v["rating"]) == "preferred"})
        for row in result.values():
            row.update(source="cast", label="prior")
    return result


def _exceptions(policy, block, roles, groups):
    result = {}
    exceptions = policy.get("exceptions") or {}
    for group, members in groups.items():
        if block in members:
            result.update(exceptions.get(group) or {})
    result.update(exceptions.get(block) or {})
    for role in roles:
        for key, value in exceptions.items():
            if _role(key) == _role(role):
                result.update(value or {})
    return result


# @beacon[
#   id=oc-allocator-compile@admit,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=A named only list overrides care including strict and carries that fact to the fit check; never entries and standing rules still filter it while unnamed blocks retain their exact output and native routes project their declared launch mode for the block.,
# ]
def _admit(base, exception, importance, strict_rows, roles, catalog, unresolved,
           where, company, deciding, cash_routes, sensitive=False, *, notes=None, program_words=None,
           launch=None):
    """A named list binds under every care word; never and standing rules still win."""
    care, importance = care_value(exception.get("care", importance), where)
    strict = importance == 10 and "only" not in exception
    if sensitive:
        strict = False
        care, importance = "careful", LANGUAGE["care"]["careful"]["importance"]
        exception = {}
    if strict:
        seats = _strict_seats(strict_rows, roles, catalog, unresolved, where, base, launch=launch)
    else:
        seats = copy.deepcopy(base)
        lowest = max((row["rating"] for row in base.values()
                      if row["rating"] < 10 and row["rating"] + importance <= 11), default=1)
        if "only" in exception:
            only = {}
            for entry in exception["only"] or []:
                _enter(only, entry, lowest, catalog, unresolved, where, "exception", launch=launch)
            for key, row in only.items():
                if key in base:
                    row.update(rating=base[key]["rating"])
            seats = only
        never = _keys(exception.get("never"), catalog, unresolved, where)
        for entry in exception.get("add") or []:
            additions = {}
            _enter(additions, entry, lowest, catalog, unresolved, where, "exception", launch=launch)
            for key, row in additions.items():
                if "only" not in exception or key in seats:
                    seats.setdefault(key, row)
        seats = {key: row for key, row in seats.items() if key not in never}
        seats = {key: row for key, row in seats.items()
                 if row["rating"] < 10 and ("only" in exception or row["rating"] + importance <= 11)}
        if sensitive:
            seats = {key: row for key, row in seats.items() if rating_tier(row["rating"]) == "preferred"}
    out, removed = [], []
    for seat, row in seats.items():
        rule = None
        if company and row["family"] in RULES["no_chinese"]:
            rule = "rule:company_facing"
        elif deciding and row["family"] != "claude" and seat not in base:
            rule = "rule:deciding"
        if rule:
            removed.append({"seat": seat, "rule": rule})
            continue
        row = copy.deepcopy(row)
        if cash_routes is not None:
            row["routes"] = [r for r in row["routes"] if r["pool"] != "openrouter" or r["agent"] in cash_routes]
            if not row["routes"] and row["source"] != "cast":
                continue
        tier = rating_tier(row["rating"]) or "preferred"
        row.update(tier=tier, q=LANGUAGE["tiers"][tier]["q"])
        out.append(row)
    out.sort(key=lambda row: row["rating"])  # stable: page order wins inside a tier
    return {"roles": list(roles), "care": care, "importance": importance,
            "strict": strict, "seats": out, "removed": removed,
            **({"named_only": True} if "only" in exception else {})}


def _cap_row(raw):
    """One typed cap as the compiler's JSON-safe mapping, from a Cap, a mapping, legacy percentage text or a number."""
    if raw is None:
        return None
    from engine.alloc.models import parse_cap
    cap = parse_cap(raw)
    return {"kind": cap.kind, "value": cap.value, "unit": cap.unit}


# @beacon[
#   id=oc-allocator-compile@compile_programs,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Compiles unchanged cast and label rules plus an optional resolved demand block and role-aware native launch modes from SeatCatalog, and normalizes any non-None policy cap through engine.alloc.models.parse_cap into its JSON mapping (a typed Cap, a mapping, legacy percentage text or a number alike); unreadable first-home sections add one note and error marker while absent sections and LANGUAGE keep today's bytes.,
# ]
def compile_programs(statements: dict, cast: dict, agents_dir: str) -> dict:
    """Compile §6.5.2. No clock read: compiled_at is the statements' read_at.

    Family separation is an allocation constraint, emitted as a rule rather than
    deleting valid alternatives prematurely. Role exceptions stay role-local
    (Conductor ruling [ap:SD8G8S]), never the union of their admitted seats.
    Explicit cast model and variant fields win over the wrapper's defaults.
    Only program care or an explicit audits exception sets audit_strict; a
    strict findings or deciding ladder does not freeze the audit level.
    Rootless entries keep their identity when Dan changes their queue order.
    Extra YAML dates and sets remain printable JSON text or data, never a
    reason to reject an otherwise readable page.
    Class and care inherit independently: root key, queue key, then default.
    A correction's new fence never discards the queue's other label. A named
    only list overrides its block's care, including strict, but never entries
    and standing rules still remove seats.
    Demand resolves independently of policy inheritance, from its first present
    home only. Unreadable demand adds a note and demand_error, never a refusal;
    no section adds no demand key and LANGUAGE remains unchanged.
    """
    statements = _jsonable(statements)
    block = statements.get("ladders", {}).get("block") or {}
    ladders = block.get("seat_ladders") or {}
    roles = block.get("roles") or {}
    groups = block.get("groups") or {}
    rules = block.get("rules") or {}
    deciding = rules.get("deciding_ladders") or []
    catalog = SeatCatalog(agents_dir)
    unresolved, programs = [], []
    cash = rules.get("cash_routes")
    cash_routes = None
    if cash is not None:
        cash_routes = set()
        for entry in cash:
            routes = catalog.resolve(entry)
            if not routes:
                unresolved.append({"entry": entry, "where": "rules.cash_routes"})
            cash_routes.update(r["agent"] for r in routes)
    for place, entry in enumerate(statements.get("queue", {}).get("entries") or [], 1):
        root = entry.get("program")
        key = root or entry.get("key")
        if not key:
            identity = json.dumps({"words": entry.get("words"), "start": entry.get("start")},
                                  ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            key = "queue:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        data = statements.get("programs", {}).get(root) or {}
        policy = data.get("policy")
        policy = (policy or {}) if data.get("policy_present", bool(policy)) else entry
        class_name = policy.get("class", entry.get("class", LANGUAGE["defaults"]["class"]))
        if class_name not in LANGUAGE["classes"]:
            raise ValueError(f"{key}.policy.class: use critical, important, ordinary, or background")
        class_row = LANGUAGE["classes"][class_name]
        care, importance = care_value(
            policy.get("care", entry.get("care", LANGUAGE["defaults"]["care"])), f"{key}.policy.care")
        if not roles:
            care, importance = care_value("strict")
        audit_exception = (policy.get("exceptions") or {}).get("audits") or {}
        audit_strict = importance == 10 or (
            "care" in audit_exception and care_value(audit_exception["care"], f"{key}.exceptions.audits.care")[1] == 10
        )
        notes = []
        if not roles:
            notes.append("No roles mapping: every program keeps its cast as written (strict).")
        if not deciding:
            notes.append("No rules.deciding_ladders designation; no ladder is inferred from a role name.")
        rows = [_cast_identity(row, catalog, roles=roles) for row in _cast_rows(data, (cast or {}).get(root))]
        company = bool(data.get("company_facing"))
        program = {
            "key": key, "program": root, "words": entry.get("words") or data.get("title") or key,
            "queue_place": place, "queue_weight": LANGUAGE["defaults"]["queue_decay"] ** (place - 1),
            "class": class_name, "share": class_row["share"], "patience_hours": class_row["patience_hours"],
            "care": care, "importance": importance, "company_facing": company,
            "hard": bool(policy.get("hard", False)), "cap": _cap_row((policy.get("bucket") or {}).get("cap")),
            "hold": bool(entry.get("hold", False)), "hold_lines": policy.get("hold_lines"),
            "max_lines": policy.get("max_lines", LANGUAGE["defaults"]["max_lines"]),
            "sensitive": policy.get("sensitive") or [], "start": entry.get("start"),
            "audit_levels": [], "audit_level_fixed": policy.get("audit_level"),
            "audit_strict": audit_strict, "final_audit": bool(policy.get("final_audit", False)),
            "ladders": {}, "role_overrides": {}, "sensitive_ladders": {},
            "cast": copy.deepcopy(rows), "unmapped_roles": [], "notes": notes,
            "rules": {"company_facing": True, "deciding_ladders": deciding, "different_families": True},
        }
        share = (policy.get("bucket") or {}).get("share", class_row["share"])
        if isinstance(share, str) and "/" in share:
            numerator, denominator = share.split("/", 1)
            share = float(numerator) / float(denominator)
        program["share"] = float(share)
        for tier, language in LANGUAGE["tiers"].items():
            level = (block.get("audit_levels") or {}).get(tier)
            levels = [level] if isinstance(level, str) else level or []
            for level in levels:
                if level in LANGUAGE["audit_levels"] and (importance == 10 or language["rating"] + importance <= 11):
                    program["audit_levels"].append({"level": level, "tier": tier, "q": language["q"]})
        for name, raw in ladders.items():
            definition = raw or {}
            mapped = [role for role, ladder in roles.items() if ladder == name]
            launch = _ladder_launch_mode(name, mapped)
            tiers = definition
            if company:
                facing = definition.get("company_facing")
                # The store keeps company_facing as one ordered list: read it as that ladder's one tier.
                tiers = ({"preferred": [facing] if isinstance(facing, str) else facing}
                         if isinstance(facing, (list, str)) and facing else facing or definition)
            base = _listed(tiers or {}, catalog, unresolved, f"seat_ladders.{name}", launch=launch)
            exception = _exceptions(policy, name, [], groups)
            if not roles or not mapped:
                exception = {**exception, "care": "strict"}
            args = (rows, mapped, catalog, unresolved, f"{key}.{name}",
                    company, name in deciding, cash_routes)
            admitted = _admit(base, exception, importance, *args, notes=notes, program_words=program["words"],
                              launch=launch)
            admitted["exposure"] = definition.get("exposure", 1.0)
            admitted["text"] = {k: copy.deepcopy(v) for k, v in definition.items()
                                if k not in {*LANGUAGE["tiers"], "ratings", "company_facing", "exposure"}}
            program["ladders"][name] = admitted
            if program["sensitive"]:
                program["sensitive_ladders"][name] = {
                    **_admit(base, {}, importance, *args, sensitive=True, launch=launch),
                    "exposure": admitted["exposure"],
                }
            for role in mapped:
                specific = _exceptions(policy, name, [role], groups)
                if specific != exception:
                    role_args = (rows, [role], catalog, unresolved, f"{key}.{role}",
                                 company, name in deciding, cash_routes)
                    program["role_overrides"][role] = {
                        **_admit(base, specific, importance, *role_args,
                                 notes=notes, program_words=program["words"],
                                 launch=_ladder_launch_mode(name, [role])), "ladder": name,
                        "exposure": admitted["exposure"],
                    }
        for row in rows:
            role = row.get("role", "")
            if not any(_role(role) == _role(r) and target in ladders for r, target in roles.items()):
                program["unmapped_roles"].append(role)
                notes.append(f"Unmapped role {role}: keeps its cast as written (strict).")
        if program["sensitive"]:
            program["sensitive_audit_level"] = "thorough"
        demand, demand_error = resolve_demand(data, entry, program["words"])
        if demand is not None:
            program["demand"] = demand
        elif demand_error is not None:
            program["demand_error"] = demand_error
            notes.append(demand_error)
        programs.append(program)
    unique = {json.dumps(row, sort_keys=True): row for row in unresolved}
    return {
        "schema": "allocator-programs/1", "compiled_at": statements.get("read_at"),
        "statements_read_at": statements.get("read_at"), "programs": programs,
        "unresolved": list(unique.values()), "language": copy.deepcopy(LANGUAGE),
        "roles": copy.deepcopy(roles), "groups": copy.deepcopy(groups),
        "rules": copy.deepcopy(rules), "pools": copy.deepcopy(block.get("pools") or {}),
        "text": {key: copy.deepcopy(value) for key, value in block.items()
                 if key not in {"seat_ladders", "roles", "groups", "audit_levels", "rules", "pools"}},
    }


def _alloc_items(answer) -> list[dict]:
    """One Room answer's rows, or nothing when the read itself is in doubt."""
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        return []
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    items = data.get("items") or answer.get("items") or []
    return [row for row in items if isinstance(row, dict)]


def _ladder_block(raw: dict, resolved: dict) -> dict:
    """One seat-ladders/1 block from the typed rows: every enabled global ladder with its ordered tiers, the
    caller-scoped roles map, and the open cash routes as the compiler's own rules read them."""
    seat_ladders: dict[str, dict] = {}
    for row in _alloc_items(raw):
        if row.get("scope_kind") != "global" or not row.get("enabled"):
            continue
        name = row.get("ladder_name") or row.get("ladder_id")
        tiers = {tier: [] for tier in LANGUAGE["tiers"]}
        for rung in row.get("rungs") or ():
            tier = rung.get("tier")
            if tier in tiers and isinstance(rung.get("agent"), str) and rung["agent"].strip():
                tiers[tier].append(rung["agent"].strip())
        seat_ladders[str(name)] = tiers
    data = resolved.get("data") if isinstance(resolved, dict) and isinstance(resolved.get("data"), dict) else {}
    roles = data.get("roles") if isinstance(data.get("roles"), dict) else {}
    return {"seat_ladders": seat_ladders, "roles": dict(roles),
            "rules": {"cash_routes": list(data.get("cash_routes") or ())}}


def _queue_entry(row: dict, hold: dict) -> dict:
    """One typed queue row in the shape the compiler reads, with its typed cap and its one active hold."""
    entry = {"program": row.get("program"), "key": row.get("queue_key"), "words": row.get("words"),
             "class": row.get("class"), "care": row.get("care"), "hold": bool(hold),
             "unlined": bool(row.get("unlined")), "start": row.get("start_cmd")}
    kind, value = row.get("cap_kind"), row.get("cap_value")
    if kind is not None and value is not None:
        entry["bucket"] = {"cap": {"kind": kind, "value": float(value),
                                   "unit": row.get("cap_unit") or "fraction"}}
    return entry


# @beacon[
#   id=oc-allocator-compile@compile_from_room,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Compile allocator-programs/1 straight from engine.sqlite3 behind Room: the committed queue and its active holds, every enabled global ladder with its ordered tiers, the caller-scoped roles map, the open cash routes and the loop state, normalized into the statements shape and handed to compile_programs. The engine import is lazy so the fast path still imports no Workflowy client.,
# ]
def compile_from_room(room=None, cast=None, agents_dir=AGENTS_DIR) -> dict:
    """The fast path's default input: one Room read of engine.sqlite3, then the unchanged compiler."""
    from engine.room import Room
    own = room is None
    if own:
        room = Room.open()
    try:
        queue = room.allocator_queue()
        holds = room.allocator_holds(active_only=True)
        raw = room.allocator_ladders(overlay_scope=None, resolved=False)
        resolved = room.allocator_ladders(overlay_scope=None, resolved=True)
    finally:
        if own:
            room.store.close()
    active = {row.get("program") or row.get("queue_key"): row for row in _alloc_items(holds)}
    entries = [_queue_entry(row, active.get(row.get("program")) or active.get(row.get("queue_key")) or {})
               for row in _alloc_items(queue)]
    statements = {"schema": "allocator-statements/1", "read_at": time.time(),
                  "ladders": {"handle": "engine.sqlite3", "block": _ladder_block(raw, resolved)},
                  "queue": {"handle": "engine.sqlite3", "entries": entries},
                  "programs": {}, "errors": []}
    return compile_programs(statements, cast or {}, str(agents_dir))


# @beacon[
#   id=oc-allocator-compile@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=The programs verb compiles allocator-programs/1 on the fast path without Workflowy: an explicit --statements file when given, else one Room read of engine.sqlite3 through compile_from_room.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh allocator programs", description=__doc__)
    parser.add_argument("--statements", "--file", default=None,
                        help="saved statements JSON; omitted, the typed engine is compiled directly")
    parser.add_argument("--cast", help="optional JSON mapping from program to cast rows")
    parser.add_argument("--agents-dir", default=str(AGENTS_DIR))
    parser.add_argument("--out")
    parser.add_argument("--json", action="store_true", help="emit allocator-programs/1 (also the default)")
    args = parser.parse_args(argv)
    try:
        cast = json.loads(Path(args.cast).read_text(encoding="utf-8")) if args.cast else {}
        result = (compile_programs(json.loads(Path(args.statements).read_text(encoding="utf-8")), cast,
                                   args.agents_dir)
                  if args.statements else compile_from_room(cast=cast, agents_dir=args.agents_dir))
        text = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            print(text, end="")
        return 0
    except (OSError, ValueError, TypeError, RuntimeError) as error:
        print(f"programs: {error}", file=sys.stderr)
        return 2
