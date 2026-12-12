"""One deterministic price tag for a plan, and common-random-number sweeps.

Contract [ap:1J8RYL] §6.1, §6.6 and §6.11. The activity network is the
evaluator.py prototype's model, not a copy of its unlabelled constants.
Event and defect priors are gathered in PRIORS with their sources. Native
window currencies are never added together. No Workflowy imports or writes.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import itertools
import json
import math
from pathlib import Path
import random
import re
import statistics
import sys

from oc_allocator import MIN_SEAT_HOURS, RULES, model_family, AGENTS_DIR, _is_num
from oc_allocator_compile import LANGUAGE, SeatCatalog, care_value, state_dir, compile_programs, compile_from_room
from allocator_windows import has_paced_line
from engine.alloc.models import Cap, Lookback, PriceCell, cap_limit_amount, parse_cap


PRIORS = {
    "source": "[ap:7LJ0ML] §E1–§E2 and allocator-math-ZWZOY2/evaluator.py",
    "label": "prior",
    # The role is an event's semantic role, not a role-to-ladder registry.
    "events": {
        "prompt": {"hours": 0.21, "usd": 3.36, "log_sd": 0.5, "role": "prompt author"},
        "implementation": {"hours": 1.54, "usd": 7.75, "log_sd": 1.0, "role": "implementer"},
        "single": {"hours": 0.35, "usd": 3.75, "log_sd": 0.5, "role": "single auditor"},
        "findings": {"hours": 0.45, "usd": 3.19, "log_sd": 0.5, "role": "findings auditor"},
        "adjudication": {"hours": 0.47, "usd": 4.88, "log_sd": 0.5, "role": "adjudicator"},
        "repair": {"hours": 1.10, "usd": 6.00, "log_sd": 0.8, "role": "repair leg"},
        "recheck": {"hours": 0.45, "usd": 3.25, "log_sd": 0.5, "role": "focused auditor"},
    },
    "legs_per_piece": 2.7, "leg_trials": 6, "repair_legs": 2,
    "repair_chain_rate": 0.34, "defect_first_choice": 0.40,
    "catch": {"single": 0.65, "dual": 0.85, "wave": 0.60, "recheck": 0.80},
    "defect_after_repair": 0.25, "rating_retention": 0.93,
    "wave_growth": 0.5, "dependent_escalation": 0.5,
    # Calibration when neither a piece list nor a backlog is known. This does
    # not pretend the program has five pieces, or supply a finish date.
    "calibration_pieces": 5,
    "calibration_source": "[ap:7LJ0ML] §E2 five-piece wave benchmark",
}
LABEL_ORDER = {"unmeasured": 0, "prior": 1, "measured": 2}
P90_Z = 1.28  # The kernel's specified normal approximation, §6.11.3.
NEAR_TERM_SECONDS = 12 * 3600  # [ap:QKP393] R1: rolling and first-use p90 horizon.


def weakest(*labels):
    return min(labels or ("unmeasured",), key=lambda label: LABEL_ORDER.get(label, 0))


def _sig(value):
    return float(f"{value:.4g}") if isinstance(value, float) and math.isfinite(value) else value


def _rounded(value):
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_rounded(v) for v in value]
    return _sig(value)


def _figure(value, label):
    return {"value": value, "label": label}


def _canonical(value):
    """Canonical text for hashes and ordering; typed codecs and tuple keys render deterministically."""
    return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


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


def _role(value):
    return " ".join(str(value).replace("_", " ").casefold().split())


def _program(plan, context):
    """Resolve compiled settings and the selected row's period-local Extras grant."""
    program = context.get("program")
    if isinstance(program, dict):
        result = program
    else:
        programs = context.get("programs") or {}
        key = plan.get("program", program)
        result = next((p for p in programs if p.get("key") == key), {}) if isinstance(programs, list) else programs.get(key, {})
    variant_key = _canonical([plan.get("class", result.get("class")), plan.get("care", result.get("care"))])
    if variant_key in context.get("program_variants", {}):
        result = context["program_variants"][variant_key]
    elif "class" in plan or "care" in plan:
        result = copy.deepcopy(result)
        if "class" in plan:
            row = LANGUAGE["classes"][plan["class"]]
            result.update({"class": plan["class"], "share": row["share"], "patience_hours": row["patience_hours"]})
        if "care" in plan:
            word, importance = care_value(plan["care"])
            result.update(care=word, importance=importance)
    if "extras" in plan:
        result = {**result, "extras": copy.deepcopy(plan["extras"])}
    return result


def _ladder(program, role):
    return next((name for name, ladder in program.get("ladders", {}).items()
                 if any(_role(r) == _role(role) for r in ladder.get("roles", []))), None)


def _choices(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _selected(plan, program, role, line=0):
    ladder = _ladder(program, role)
    override_key = next((r for r in program.get("role_overrides", {}) if _role(r) == _role(role)), None)
    key = override_key if override_key in plan.get("seats", {}) else ladder
    role_key = next((r for r in plan.get("role_seats", {}) if _role(r) == _role(role)), None)
    rows = _choices(plan.get("role_seats", {}).get(role_key)) or _choices(plan.get("seats", {}).get(key))
    if not rows:
        definition = program.get("role_overrides", {}).get(override_key) or program.get("ladders", {}).get(ladder) or {}
        rows = definition.get("seats", [])[:1]
    if not rows:
        rows = [row for row in program.get("cast", []) if _role(row.get("role")) == _role(role) and row.get("seat")][:1]
    if not rows:
        return {"seat": None, "agent": None, "rating": 1}, ladder
    definition = program.get("role_overrides", {}).get(override_key) or program.get("ladders", {}).get(ladder) or {}

    def enriched(row):
        known = next((r for r in definition.get("seats", []) if r["seat"] == row.get("seat")), {})
        return {**known, **row}

    remaining = line
    for row in rows:
        if remaining < row.get("lines", 1):
            return enriched(row), ladder
        remaining -= row.get("lines", 1)
    return enriched(rows[-1]), ladder


def _seat_record(plan, program, role, seat, ladder):
    known = list((program.get("ladders", {}).get(ladder) or {}).get("seats", []))
    explicit = list(_choices(plan.get("seats", {}).get(ladder)))
    for role_name, override in program.get("role_overrides", {}).items():
        if _role(role_name) == _role(role):
            known.extend(override.get("seats", []))
            explicit.extend(_choices(plan.get("role_seats", {}).get(role_name)))
    result = {"seat": seat}
    for row in [*program.get("cast", []), *known, *explicit]:
        if row.get("seat") == seat:
            result.update(row)
    return result


def _rate_rows(context):
    rates = context.get("rates") or []
    return rates.get("rows", []) if isinstance(rates, dict) else rates


def _mean(row):
    value = row.get("mean")
    if value is None:
        value = ((row.get("pool_units") or {}).get("pooled_mean") or {}).get("value")
    if value is None:
        value = (row.get("per_hour") or {}).get("mean", (row.get("per_hour") or {}).get("mid"))
    return value


def _label(row):
    label = ((row.get("pool_units") or {}).get("pooled_mean") or {}).get("label", row.get("label", "unmeasured"))
    return weakest(label, "measured" if row.get("seat_hours", 0) >= MIN_SEAT_HOURS else "prior")


def _row_seat(row):
    return row.get("seat") or f"{row.get('model')}@{row.get('level')}"


def _matches_account(row, window):
    account = row.get("account", row.get("pool"))
    return account in (window.get("account"), window.get("pool")) and row.get("unit", window["unit"]) == window["unit"]


def _window_ref(ref, identifier):
    return bool(identifier) and ref is not None and ref in (identifier, identifier.rsplit("/", 1)[-1])


# @beacon[
#   id=oc-allocator-price@window_scope_matches,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Matches model allowances by canonical seat id including line A's Fable display alias; product windows keep their existing route coverage without new meter fields.,
# ]
def window_scope_matches(window, seat):
    """Match the meter's model scope to a canonical seat id, not its display name.

    Line A's existing Fable display alias names the allowance Dan identified as
    claude-fable-5-2. Product windows without a model cover their product route;
    route and account matching remain the caller's responsibility.
    """
    scope = str(window.get("scope", "account"))
    model = scope.partition(":")[2] if scope.startswith("model:") else window.get("model")
    if not model:
        return True
    model = str(model).casefold().replace(" ", "-").replace(".", "-")
    model = {"fable": "claude-fable-5-2", "fable-5-2": "claude-fable-5-2"}.get(model, model)
    return model == str(seat or "").partition("@")[0].rsplit("/", 1)[-1].casefold()


def window_stale(window, now):
    """Use meter-owned staleness or an expired reset, never an invented age."""
    reset = window.get("resets_at", window.get("reset"))
    return (window.get("basis") == "stale" or window.get("stale") is True or
            _is_num(reset) and reset <= now)


def _readable_window(window, now=None):
    return (_is_num(window.get("limit")) and _is_num(window.get("used")) and
            (now is None or not window_stale(window, now)))


def _profile_basis(window, now=None):
    if not _readable_window(window, now):
        return "unmeasured"
    if window.get("kind") == "rolling_5h" and not window.get("opens_at_first_use") and window["used"] > 0:
        meter = window.get("meter_at")
        meter = meter if _is_num(meter) else math.inf
        known = sum(c["amount"] for c in window.get("calls", [])
                    if not c.get("estimated") and c["at"] <= meter)
        if known < window["used"]:
            return "estimate"
    return window.get("basis", "estimate")


def _multiplier(program, window, context):
    # Typed ``(program, account)`` joins first; a pre-P5 caller may still carry the text form.
    key = (program.get('key', program.get('program')), window['account'])
    multipliers = context.get("multipliers") or {}
    value = multipliers.get(key)
    if value is None:
        value = multipliers.get(f"{key[0]}|{key[1]}")
    if value is None:
        value = (program.get("multiplier") or {}).get(window["account"])
    if value is None:
        return 1.0, "prior"
    return (value.get("value", 1.0), value.get("label", "prior")) if isinstance(value, dict) else (value, "measured")


# @beacon[
#   id=oc-allocator-price@list_rate,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prices missing cells from native schedules before dollar aliases including GPT-6.2 context-banded cached input from observed profiles; borrowed profiles and unknown context or subscription multipliers stay explicit.,
# ]
def _list_rate(seat, role, ladder, window, context):
    """Prefer native schedules and name approved profile or cache substitutions."""
    rates = context.get("rates") or {}
    bootstrap = rates.get("bootstrap", {}) if isinstance(rates, dict) else {}
    listing = (context.get("list_prices") or {}).get(seat) or {}
    profiles = context.get("tokens_per_hour") or bootstrap.get("tokens_per_hour", {})
    tokens = profiles.get(role) or profiles.get(_role(role))
    profile_key = role if profiles.get(role) else _role(role)
    substitutions = []
    if not tokens and _role(role) == "documentation maintainer":
        tokens = profiles.get("prose worker") or profiles.get("block:implementers")
        if tokens:
            profile_key = "prose worker" if profiles.get("prose worker") else "block:implementers"
            substitutions.append("profile borrowed from the prose worker block "
                                 "(documentation maintainer has no profile of its own)")
    if not tokens and bootstrap:
        # the ladder role's block: Meta's one table keyed by row, over Meta's one derived reading of the role word
        from engine.meta.rules import role_block, role_reading
        profile_key = "block:" + role_block(role_reading(None, _role(role))[0])
        tokens = profiles.get(profile_key)
    if not listing:
        providers = bootstrap.get("providers", {})
        candidates = providers.get(window["account"], providers.get(window["pool"], []))
        model = str(seat or "").rpartition("@")[0]
        listings = [bootstrap["list_prices"][provider][model] for provider in candidates
                    if model in bootstrap.get("list_prices", {}).get(provider, {})]
        listing = next((item for item in listings if item.get(window["unit"])), {})
        if not listing and window["unit"] == "points":
            listing = next((item for item in listings if item.get("usd")), {})
    context_profiles = (context.get("tokens_per_hour_by_context") or
                        (bootstrap.get("tokens_per_hour_by_context", {})
                         if not context.get("tokens_per_hour") else {})).get(profile_key)
    use_api_tiers = listing.get("usd_tiers") and (
        window["unit"] == "usd" or (window["unit"] == "points" and not listing.get("points")))
    if use_api_tiers and context_profiles:
        factor = (1 if window["unit"] == "usd" else
                  bootstrap.get("usd_to_native", {}).get(window["account"], {}).get("factor"))
        if factor:
            total = 0.0
            for profile in context_profiles:
                prices = dict(listing.get("usd", {}))
                for tier in listing["usd_tiers"]:
                    if profile["context_min"] >= tier["context_min"]:
                        prices.update(tier["rates"])
                if not all(key in prices for key, value in profile["tokens"].items() if value):
                    return None, []
                total += sum(value * prices.get(key, 0) for key, value in profile["tokens"].items())
            substitutions.append("published short and long API cache rates applied to the observed context mix; "
                                 "subscription-point conversion is a prior, not a measured new-model multiplier")
            return total * factor, substitutions
    if use_api_tiers and not context_profiles:
        substitutions.append("context mix unavailable; short API schedule used as an unmeasured prior")
    native = dict(listing.get(window["unit"]) or {})
    if not native and window["unit"] == "points":
        factor = bootstrap.get("usd_to_native", {}).get(window["account"], {}).get("factor")
        if factor:
            native = {key: value * factor for key, value in listing.get("usd", {}).items()}
    if tokens and "input_uncached" in native:
        for key, noun in (("cache_write", "cache writes"), ("cache_read", "cache reads")):
            if tokens.get(key) and key not in native:
                native[key] = native["input_uncached"]
                substitutions.append(f"{noun} priced at the input rate (no published {key.replace('_', '-')} rate)")
    if tokens and native and all(key in native for key, value in tokens.items() if value):
        return sum(value * native.get(key, 0) for key, value in tokens.items()), substitutions
    return None, []


def _prior_p90(mean):
    spread = PRIORS["events"]["implementation"]["log_sd"]
    return mean * math.exp(P90_Z * spread - spread ** 2 / 2)


def _rate(seat, role, ladder, window, program, context):
    """Keep measured and prior cells; bootstrap missing cells in native units."""
    rows = [r for r in _rate_rows(context) if _row_seat(r) == seat and _matches_account(r, window)
            and _mean(r) is not None]
    conversion = window.get("conversion") or {}
    direct = [r for r in rows if _window_ref(r.get("window"), window["id"])]
    parent = [r for r in rows if _window_ref(r.get("window"), conversion.get("to", ""))]
    rows = direct or parent or [r for r in rows if not r.get("window")]
    own = [r for r in rows if _role(r.get("role")) == _role(role)
           or (not r.get("role") and r.get("block") == ladder)]
    candidates = own or rows
    if candidates:
        weights = [r.get("weighted_seat_hours", r.get("seat_hours", 0)) for r in candidates]
        weights = weights if sum(weights) > 0 else [1.0] * len(candidates)
        mean = sum(w * _mean(r) for w, r in zip(weights, candidates)) / sum(weights)
        labels = [_label(r) for r in candidates]
        label = weakest(*labels, "measured" if own else "prior")
        p90s = [r.get("p90") for r in candidates]
        p90 = (sum(w * p for w, p in zip(weights, p90s)) / sum(weights)
               if all(p is not None for p in p90s) else None)
        fallback = None if own else f"{seat} in {role}: priced from the same model in another role"
    else:
        # Line B's requested fallback rows normally supply this calculation.
        # Direct fixture inputs can supply the same list-price/token profile.
        mean, substitutions = _list_rate(seat, role, ladder, window, context)
        p90, label = None, "unmeasured"
        fallback = f"{seat or 'Unknown seat'} in {role}: list price times block tokens per hour; unmeasured"
        if substitutions:
            fallback += "; " + "; ".join(substitutions)
    if candidates and not own:
        ratios = context.get("role_ratios") or {}
        ratio = ratios.get(role)
        if ratio is None:
            fleet = [r for r in _rate_rows(context) if _matches_account(r, window) and _mean(r) is not None]
            target = [r for r in fleet if _role(r.get("role")) == _role(role)]
            source_roles = {_role(r.get("role")) for r in candidates}
            source = [r for r in fleet if _role(r.get("role")) in source_roles]
            target_mean = statistics.fmean(_mean(r) for r in target) if target else None
            source_mean = statistics.fmean(_mean(r) for r in source) if source else None
            ratio = target_mean / source_mean if target_mean is not None and source_mean else 1.0
        mean *= ratio
        p90 = p90 * ratio if p90 is not None else None
    multiplier, multiplier_label = _multiplier(program, window, context)
    if mean is not None:
        mean *= multiplier
    if p90 is not None:
        p90 *= multiplier
    if conversion.get("to") and not direct:
        # Line A declares window_points_per_parent_point. The account-native
        # history is in parent points; a child allowance is a different unit,
        # even though both meters call that unit "points".
        ratio = conversion["ratio"]
        mean = mean * ratio if mean is not None else None
        p90 = p90 * ratio if p90 is not None else None
        if conversion.get("basis") not in ("measured", "representation"):
            label = weakest(label, "prior")
    elif window.get("unit") == "points" and not direct and (
        window.get("kind") == "rolling_5h" or window.get("scope", "account") != "account"
    ):
        mean, p90, label = None, None, "unmeasured"
        fallback = f"{window['id']}: no target-native rate or declared point conversion; window watch only"
    return {"mean": mean, "p90": p90, "label": weakest(label, multiplier_label), "fallback": fallback}


def aggregate_p90(components, rho=0.5):
    """§6.11.3: p90 of a sum, with explicit within/across-program correlation."""
    mean = sum(row.get("mean", 0) for row in components)
    sigma = [max(0, row.get("p90", row.get("mean", 0)) - row.get("mean", 0)) / P90_Z for row in components]
    return mean + P90_Z * math.sqrt((1 - rho) * sum(s * s for s in sigma) + rho * sum(sigma) ** 2)


def _integral(profile, start, end, key="mean"):
    return sum(row.get(key, row.get("mean", 0)) *
               max(0, min(end, row["end"]) - max(start, row["start"])) / (row["end"] - row["start"])
               for row in profile if row["end"] > row["start"])


def _components(profile, start, end):
    components = []
    for row in profile:
        duration = row["end"] - row["start"]
        overlap = max(0, min(end, row["end"]) - max(start, row["start"]))
        if duration > 0 and overlap:
            components.append({"mean": row["mean"] * overlap / duration, "p90": row["p90"] * overlap / duration})
    return components


def _profile_spend(profile, start, end, risk, cache=None):
    """Reuse a fixed history during bisection, preserving summation order.

    Only the last candidate row varies. Cache its prefix's exact components,
    not a rounded subtotal: Python's compensated sum must still see the same
    sequence. Prefix components may advance with one window's append-only
    envelope history; candidate checks remain local to one interval.
    """
    if cache is None:
        parts = _components(profile, start, end)
        mean = sum(row["mean"] for row in parts)
        return mean, aggregate_p90(parts) if risk else mean, any(r["mean"] or r["p90"] for r in parts)
    key = start, end
    prefixes = cache.setdefault("prefix_components", {})
    count, parts, means, active = prefixes.get(key, (0, [], [], False))
    if key not in prefixes or count < len(profile) - 1:
        added = _components(profile[count:-1], start, end)
        parts = parts + added
        means = means + [row["mean"] for row in added]
        active = active or any(row["mean"] or row["p90"] for row in added)
        prefixes[key] = len(profile) - 1, parts, means, active
    bounds = cache.setdefault("candidate_bounds", {})
    row = profile[-1]
    if key not in bounds:
        duration = row["end"] - row["start"]
        overlap = max(0, min(end, row["end"]) - max(start, row["start"]))
        bounds[key] = duration, overlap
    duration, overlap = bounds[key]
    if duration > 0 and overlap:
        candidate = {"mean": row["mean"] * overlap / duration, "p90": row["p90"] * overlap / duration}
        mean = sum(means + [candidate["mean"]])
        active = active or bool(candidate["mean"] or candidate["p90"])
        if risk:
            parts = parts + [candidate]
    else:
        mean = sum(means)
    return mean, aggregate_p90(parts) if risk else mean, active


def _rolling_existing(window, now, at):
    width = window["seconds"]
    meter_at = window.get("meter_at")
    meter_at = meter_at if _is_num(meter_at) else now
    calls = [c for c in window.get("calls", []) if not c.get("estimated") or c["at"] > meter_at]
    known = sum(c["amount"] for c in calls if c["at"] <= meter_at)
    residual = max(0, window.get("used", 0) - known)
    aged = residual if window.get("opens_at_first_use") else residual * max(0, 1 - (at - now) / width)
    return aged + sum(c["amount"] for c in calls if at - width < c["at"] <= at)


def _refusal(window, rule, amount, until=None):
    return {"fits": False, "refused_by": window.get("id") if window else None,
            "rule": rule, "until": until,
            "short_by": {"amount": max(0, amount), "unit": window.get("unit") if window else "seats",
                         "label": "prior"}}


# @beacon[
#   id=oc-allocator-price@_seat_rules,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Checks compiled membership and standing rules for every choice; a named-only block bypasses only the redundant care inequality while unflagged and legacy blocks retain their existing checks.,
# ]
def _seat_rules(plan, program):
    """Apply compiled care except for binding named lists; membership and rules always stand."""
    deciding = program.get("rules", {}).get("deciding_ladders", [])
    chosen = {**plan.get("seats", {}), **plan.get("role_seats", {})}
    for role, override in program.get("role_overrides", {}).items():
        if any(_role(key) == _role(role) for key in chosen):
            continue
        allowed = {row["seat"] for row in override.get("seats", [])}
        inherited = _choices(plan.get("seats", {}).get(override.get("ladder")))
        if any(row.get("seat") not in allowed for row in inherited):
            return _refusal(None, "care", 1)
    for name, selected in chosen.items():
        definition = program.get("role_overrides", {}).get(name) or program.get("ladders", {}).get(name) or {}
        importance = definition.get("importance", program.get("importance", 0))
        admitted = {row["seat"] for row in definition.get("seats", [])}
        for row in _choices(selected):
            family = model_family(row.get("seat", "").partition("@")[0])
            if program.get("company_facing") and family in RULES["no_chinese"]:
                return _refusal(None, "rule:company_facing", 1)
            if not definition and program.get("ladders"):
                unchanged = any(_role(cast.get("role")) == _role(name) and cast.get("seat") == row.get("seat")
                                for cast in program.get("cast", []))
                if not unchanged:
                    return _refusal(None, "care", 1)
            if definition and row.get("seat") not in admitted:
                listed = definition.get("ladder", name) in deciding and family != "claude"
                return _refusal(None, "rule:deciding" if listed else "care", 1)
            rating = next((r["rating"] for r in definition.get("seats", []) if r["seat"] == row.get("seat")), row.get("rating", 1))
            if not definition.get("named_only") and importance != 10 and rating + importance > 11:
                return _refusal(None, "care", 1)
    makers = set()
    for event in ("implementation", "repair"):
        for line in range(plan.get("lines", 1)):
            row, _ = _selected(plan, program, PRIORS["events"][event]["role"], line)
            if row.get("seat"):
                makers.add(model_family(row["seat"].partition("@")[0]))
    level = LANGUAGE["audit_levels"].get(plan.get("audit_level", "thorough"), {})
    events = ["findings", "adjudication", "recheck"] if level.get("each") == "dual" else ["single", "recheck"]
    if plan.get("final_audit") and "single" not in events:
        events.append("single")
    for event in events:
        row, ladder = _selected(plan, program, PRIORS["events"][event]["role"])
        if ladder in deciding and row.get("seat") and model_family(row["seat"].partition("@")[0]) in makers:
            return _refusal(None, "rule:families", 1)
    return None


def _uses_window(selected, seat, window, plan, context):
    """One event uses one route/account, but every limit on that account."""
    routes = selected.get("routes") or []
    matching = next((r for r in routes if r.get("agent") == selected.get("agent")), None)
    pool = selected.get("pool") or (matching or (routes[0] if routes else {})).get("pool")
    if pool is not None and pool != window["pool"]:
        return False
    chosen = selected.get("account") or (plan.get("accounts") or {}).get(window["pool"])
    if chosen is None:
        login = (plan.get("logins") or {}).get(window["pool"])
        if login:
            chosen = login if ":" in login else f"{window['pool']}:{login}"
    if chosen is None and pool is not None:
        accounts = {}
        for candidate in context.get("windows", []):
            if candidate["pool"] == pool:
                reset = candidate.get("resets_at") or math.inf
                accounts[candidate["account"]] = min(accounts.get(candidate["account"], math.inf), reset)
        if accounts:
            chosen = min(accounts, key=lambda account: (accounts[account], account))
    if chosen is not None and chosen != window["account"]:
        return False
    if not window_scope_matches(window, seat):
        return False
    return True


# @beacon[
#   id=oc-allocator-price@fits_now,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Checks native limits and role choices with shared reset-local ChatGPT fleet funding; one-account and other-provider windows keep their original kernel and exact rolling breakpoints, and a program cap is measured through the typed Cap codec.,
# ]
def fits_now(plan, context, profiles=None):
    """Apply the contract's native-window kernel to a proposed spend profile.

    Profiles are window-id → [{start, end, mean, p90}]. A caller may supply
    event breakpoints directly; rolling maxima are not sampled on a grid.
    P90 aggregation uses rho 0.5 inside a program and 0.25 across programs.
    Paced buckets always compare mean spend. Dated hard caps compare p90 only
    in period zero; later allowances compare mean spend. Rolling and first-use
    windows compare p90 through twelve hours, then mean, at every breakpoint.
    Family checks use the event's effective role seats, never their union
    with unused ladder defaults.
    A window the plan does not debit cannot refuse this plan. Model allowances
    use canonical ids, including line A's Fable display alias.
    Omitting role_seats does not waive a role's admission constraint.
    Unknown native prices still allow the measured window watch; an unreadable
    meter supplies no made-up used amount or cap refusal.
    Unknown prices are not a reason to refuse a plan or pause a program.
    Meter-owned staleness or a past reset makes a reading unmeasured; it warns
    without supplying a watch, a wall or a pacing refusal.
    """
    program = _program(plan, context)
    rule = _seat_rules(plan, program)
    if rule:
        return rule
    profiles = profiles if profiles is not None else context.get("profiles", {})
    from oc_allocator_loop import ChatGPTFleet
    fleet = ChatGPTFleet(context)
    if fleet.enabled:
        program = {**program, "_chatgpt_fleet": fleet, "_chatgpt_profiles": profiles}
    cuts = _cuts(context)
    warnings = [f"{w['id']}: stale or past-reset reading; unmeasured, no decision uses it"
                for w in context.get("windows", []) if window_stale(w, context["now"])]
    for window in context.get("windows", []):
        chosen = [r for value in [*plan.get("seats", {}).values(), *plan.get("role_seats", {}).values()]
                  for r in _choices(value)]
        if window.get("scope", "account") != "account" and chosen and not any(
                _uses_window(r, r.get("seat"), window, plan, context) for r in chosen):
            continue
        refusal = _window_refusal(window, profiles.get(window["id"], []), program, context["now"], cuts)
        if refusal:
            return {**refusal, **({"warnings": warnings} if warnings else {})}
    return {"fits": True, "refused_by": None, "rule": None, "until": None, "short_by": None,
            **({"warnings": warnings} if warnings else {})}


# @beacon[
#   id=oc-allocator-price@_window_refusal,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Owns native refusals and exact near-term p90 walls before fleet funding; multiple ChatGPT accounts share reset-local funding while each physical 95% line hard cap and short window still binds.,
# ]
def _window_refusal(window, proposed, program, now, period_cuts, _cache=None):
    """Keep native walls first, with reset-local fleet funding and fixed-prefix reuse."""
    if not proposed or all(r.get("p90") == 0 and r.get("mean") == 0 for r in proposed):
        return None
    if not (_cache is not None and _cache.get("prices_known")) and not _readable_window(window, now):
        return None
    limit, used = window["limit"], window["used"]
    fleet = program.get("_chatgpt_fleet")
    fleet_window = fleet is not None and fleet.applies(window)
    if fleet_window:
        funding = fleet.check({**program.get("_chatgpt_profiles", {}), window["id"]: proposed}, program)
    reset, width = window.get("resets_at"), window.get("seconds")
    if not has_paced_line(window) and LANGUAGE["defaults"]["window_watch"] * limit <= used < limit:
        return _refusal(window, "window_watch", used - LANGUAGE["defaults"]["window_watch"] * limit,
                        reset or now + (width or 0) or None)
    profile = proposed if _cache is not None and _cache.get("prices_known") else \
        [r for r in proposed if r.get("p90") is not None]
    if not profile:
        return None
    if _cache is not None and "checks" in _cache:
        checks = _cache["checks"]
    else:
        checks = list(_window_checks(window, profile, now, max(r["end"] for r in proposed), period_cuts))
        if _cache is not None:
            _cache["checks"] = checks
    if _cache is not None and _cache.get("prefix_fits"):
        if "moving_checks" not in _cache:
            candidate = profile[-1]
            _cache["moving_checks"] = [check for check in checks
                                      if min(check["at"], candidate["end"]) >
                                      max(check["start"], candidate["start"])]
        checks = _cache["moving_checks"]
    for check in checks:
        start, at, risk = check["start"], check["at"], check["risk"]
        mean, commitment, active = _profile_spend(profile, start, at, risk, _cache)
        if not active:
            continue
        until = check["until"]
        if check["rolling"]:
            excess = commitment + check["base"] + window.get("in_flight_p90", 0) - limit
            if excess > 1e-9:
                return _refusal(window, "five_hour", excess, until)
            continue
        first_use = check["first_use"]
        fleet_external, fleet_other = (fleet.standing_for(window, program, period_cuts[1])
                                       if fleet_window and risk and not first_use else (0, []))
        if risk and not first_use:
            commitment = aggregate_p90([{"mean": mean, "p90": commitment},
                                        *(fleet_other if fleet_window else
                                          window.get("other_commitments") or [])], rho=0.25)
        initial, base, reserve = check["initial"], check["base"], check["reserve"]
        flying = window.get("in_flight_p90", 0) if initial and (risk or first_use) else 0
        external = window.get("committed_p90", 0) if risk and not first_use else 0
        if fleet_window and risk and not first_use:
            external = fleet_external
        excess = base + reserve + flying + external + commitment - limit
        if excess > 1e-9:
            return _refusal(window, "hard_cap", excess, until)
        if fleet_window:
            excess = base + reserve + flying + external + commitment - LANGUAGE["defaults"]["aim"] * limit
            if excess > 1e-9:
                return _refusal(window, "bucket", excess, until)
            cap = (program.get("cap") or {}).get(window["pool"])
            if cap is not None:
                amount = cap_limit_amount(parse_cap(cap), limit)
                if mean > amount + 1e-9:
                    return _refusal(window, "bucket", mean - amount, until)
            if not funding["fits"]:
                return _refusal(window, "bucket", funding["short_by"], funding["until"])
        elif check["paced"] and "share" in program:
            if "allowed" not in check:
                room = max(0, LANGUAGE["defaults"]["aim"] * limit - base - reserve)
                fraction = min(1, (at - start) / max(1, (until or at) - start))
                credit_hours = (program.get("credit_hours") or {}).get(window["id"], 0) if initial else 0
                credit = credit_hours * program["share"] * room / max(1 / 3600, ((until or at) - start) / 3600)
                allowed = program["share"] * room * fraction + credit
                if initial:
                    allowed += (program.get("extras") or {}).get(window["id"], 0)
                cap = (program.get("cap") or {}).get(window["pool"])
                if cap is not None:
                    amount = cap_limit_amount(parse_cap(cap), limit)
                    allowed = min(allowed, amount)
                check["allowed"] = allowed
            if mean - check["allowed"] > 1e-9:
                return _refusal(window, "bucket", mean - check["allowed"], until)
    return None


# @beacon[
#   id=oc-allocator-price@_window_checks,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prepares the shared kernel's exact breakpoint bounds once per profile geometry; preserves resets reserve first-use openings the twelve-hour risk switch and typed Cap allowances.,
# ]
def _window_checks(window, profile, now, end, period_cuts):
    """Separate invariant native bounds from the candidate's changing spend."""
    used = window["used"]
    reset, width = window.get("resets_at"), window.get("seconds")
    first_use = bool(window.get("opens_at_first_use"))
    rolling = window.get("kind") == "rolling_5h" or first_use or (reset is None and width)
    paced = window.get("scope", "account") == "account" and not rolling \
        and window.get("kind") != "wallet" and reset is not None
    near = now + NEAR_TERM_SECONDS
    cuts = {now, end, *(t for t in period_cuts if now < t < end)}
    for row in profile:
        cuts.update((row["start"], row["end"]))
    if rolling and not first_use:
        breaks = {*cuts, near, *(t + width for t in cuts)}
        for call in window.get("calls", []):
            breaks.update((call["at"], call["at"] + width))
        for at in sorted(t for t in breaks if now <= t <= end + width):
            yield {"start": at - width, "at": at, "risk": at <= near, "rolling": True,
                   "base": _rolling_existing(window, now, at), "until": at + width}
        return
    if first_use:
        # A first-use allowance never ages evenly. With no measured reset,
        # only an unused allowance can acquire a projected opening.
        reset = reset if reset is not None and reset > now else None
        if reset is None and not used:
            starts = [r["start"] for r in profile if r["mean"] or r["p90"]]
            reset = min(starts) + width if starts else None
        cuts.add(near)
    if reset is not None and now < reset < end:
        period = width or reset - now
        cuts.update(reset + i * period for i in range(1 + int((end - reset) / period)))
    for at in sorted(t for t in cuts if now < t <= end):
        initial = reset is None or at <= reset
        if not initial:
            span = width or reset - now
            start = reset + math.floor((at - reset - 1e-9) / span) * span
            base, until = 0, start + span
        else:
            start, base, until = now, used, reset
        reserve = 0 if first_use else window.get("reserve_per_day", 0) * max(0, (until or end) - start) / 86400
        risk = at <= near if first_use else at <= period_cuts[1]
        yield {"start": start, "at": at, "risk": risk, "rolling": False, "first_use": first_use,
               "initial": initial, "base": base, "reserve": reserve, "paced": paced, "until": until}


class _Draws:
    """Per-call common draws, indexed by run/piece/event, independent of branches."""
    def __init__(self, seed):
        self.seed, self.values = seed, {}

    def piece(self, run, piece):
        key = run, piece
        if key not in self.values:
            rng = random.Random(_canonical([self.seed, run, piece]))
            # Draw the complete event bank even when one plan does not use it.
            uniforms = [rng.random() for _ in range(20)]
            slots = PRIORS["leg_trials"] + 1 + (max(r["repair_rounds"] for r in LANGUAGE["audit_levels"].values()) + 1) * PRIORS["repair_legs"]
            durations = [math.exp(rng.gauss(-sd * sd / 2, sd))
                         for _ in range(slots) for event in PRIORS["events"].values()
                         for sd in [event["log_sd"]]]
            self.values[key] = uniforms, durations
        return self.values[key]


def _simulation(plan, program, context, shared):
    count = plan.get("n_pieces", context.get("n_pieces"))
    if count is None and isinstance(context.get("pieces"), list):
        count = len(context["pieces"])
    count = PRIORS["calibration_pieces"] if count is None else count
    lines = plan.get("lines", 1)
    if type(lines) is not int or lines < 1:
        raise ValueError("plan.lines: use a positive whole number")
    level = plan.get("audit_level", "thorough")
    if level not in LANGUAGE["audit_levels"]:
        raise ValueError("plan.audit_level: use thorough, standard, or light")
    policy = LANGUAGE["audit_levels"][level]
    keys = []
    for role in [*(r["role"] for r in PRIORS["events"].values()), *(program.get("overhead_seat_hours_per_hour") or {})]:
        for line in range(lines if role in ("implementer", "repair leg") else 1):
            seat, ladder = _selected(plan, program, role, line)
            speed = (context.get("speed") or program.get("speed") or {}).get(seat.get("seat"), 1.0)
            speed = speed.get("value", 1.0) if isinstance(speed, dict) else speed
            keys.append((role, line, seat.get("seat"), seat.get("rating", 1), speed, ladder))
    key = (count, lines, level, bool(plan.get("final_audit")), bool(context.get("chained")),
           context.get("runs", 200), tuple(keys),
           _canonical(program.get("overhead_seat_hours_per_hour") or {}))
    if key in shared["simulations"]:
        return shared["simulations"][key]
    selected = {(role, line): (seat, rating, speed, ladder) for role, line, seat, rating, speed, ladder in keys}
    results = []
    for run in range(context.get("runs", 200)):
        free = [0.0] * lines
        ready, defects, passed, work = [], [], [], []
        totals, rounds = {}, 0

        def event(name, t, draws, slot=0, line=0, scale=1.0):
            row = PRIORS["events"][name]
            seat, rating, speed, ladder = selected[(row["role"], line if name in ("implementation", "repair") else 0)]
            index = list(PRIORS["events"]).index(name) + slot * len(PRIORS["events"])
            duration = row["hours"] * draws[index] * scale / max(speed, 1e-12)
            identity = row["role"], seat, ladder
            totals[identity] = totals.get(identity, 0) + duration
            return t + duration, duration

        for piece in range(count):
            uniforms, draws = shared["draws"].piece(run, piece)
            line = min(range(lines), key=free.__getitem__)
            t = max(free[line], ready[-1] if ready and context.get("chained") else 0)
            legs = 1 + sum(u < (PRIORS["legs_per_piece"] - 1) / PRIORS["leg_trials"]
                           for u in uniforms[:PRIORS["leg_trials"]])
            primary = 0
            for leg in range(legs):
                t, _ = event("prompt", t, draws, slot=leg)
                t, duration = event("implementation", t, draws, slot=leg, line=line)
                primary += duration
            maker_rating = selected[("implementer", line)][1]
            defect = uniforms[6] < 1 - (1 - PRIORS["defect_first_choice"]) * PRIORS["rating_retention"] ** (maker_rating - 1)
            accepted, caught = True, False
            if policy["each"]:
                kind = policy["each"]
                for repair_round in range(policy["repair_rounds"] + 1):
                    names = ("findings", "adjudication") if kind == "dual" else ("single",) if kind == "single" else ("recheck",)
                    for name in names:
                        t, _ = event(name, t, draws, slot=repair_round)
                    checker_rating = max(selected[(PRIORS["events"][name]["role"], 0)][1] for name in names)
                    caught = defect and uniforms[7 + repair_round] < PRIORS["catch"][kind] * PRIORS["rating_retention"] ** (checker_rating - 1)
                    if not caught:
                        break
                    if repair_round == policy["repair_rounds"]:
                        accepted = False
                        break
                    for repair_leg in range(PRIORS["repair_legs"]):
                        slot = PRIORS["leg_trials"] + 1 + repair_round * PRIORS["repair_legs"] + repair_leg
                        t, _ = event("prompt", t, draws, slot=slot)
                        t, _ = event("repair", t, draws, slot=slot, line=line)
                    rounds += 1
                    defect = uniforms[11 + repair_round] < PRIORS["defect_after_repair"]
                    kind = "recheck"
            free[line] = t
            ready.append(t)
            defects.append(defect)
            passed.append(accepted)
            work.append(primary)
        end = max(free)
        if policy["wave"] or plan.get("final_audit"):
            uniforms, draws = shared["draws"].piece(run, "wave")
            end, _ = event("single", end, draws, scale=1 + PRIORS["wave_growth"] * (count - 1))
            repairs = [0.0] * lines
            for piece in range(count):
                uniforms, draws = shared["draws"].piece(run, piece)
                checker_rating = selected[("single auditor", 0)][1]
                catch = PRIORS["catch"]["wave"] * PRIORS["rating_retention"] ** (checker_rating - 1)
                if defects[piece] and uniforms[14] < catch:
                    line = min(range(lines), key=repairs.__getitem__)
                    t = repairs[line]
                    scale = 1 + PRIORS["dependent_escalation"] * (count - 1 - piece) if context.get("chained") else 1
                    for repair_leg in range(PRIORS["repair_legs"]):
                        slot = PRIORS["leg_trials"] + 1 + (max(r["repair_rounds"] for r in LANGUAGE["audit_levels"].values()) * PRIORS["repair_legs"]) + repair_leg
                        t, _ = event("prompt", t, draws, slot=slot)
                        t, _ = event("repair", t, draws, slot=slot, line=line, scale=scale)
                    repairs[line] = t
                    rounds += 1
                    defects[piece] = uniforms[15] < PRIORS["defect_after_repair"]
                    passed[piece] = not (defects[piece] and uniforms[16] < PRIORS["catch"]["recheck"])
            if max(repairs) > 0:
                end += max(repairs)
                end, _ = event("recheck", end, draws)
        for role, ratio in (program.get("overhead_seat_hours_per_hour") or {}).items():
            seat, ladder = _selected(plan, program, role)
            identity = role, seat.get("seat"), ladder
            totals[identity] = totals.get(identity, 0) + ratio * end
        results.append({"hours": end, "primary": sum(work),
                        "accepted": sum(w for w, accepted in zip(work, passed) if accepted),
                        "defects": sum(defects) / count if count else 0, "rounds": rounds, "roles": totals})
    shared["simulations"][key] = results
    return results


def _cuts(context):
    """Keep the solver's explicit period grid, or the default, cut at resets."""
    now, horizon = context["now"], context.get("horizon_hours", 168) * 3600
    end = now + horizon
    periods = context.get("periods")
    cuts = {now, end}
    if periods:
        for period in periods:
            cuts.update(t for t in (period["start"], period["end"]) if now < t < end)
    else:
        cuts.update(now + h * 3600 for h in LANGUAGE["defaults"]["period_grid_hours"] if h * 3600 < horizon)
    for window in context.get("windows", []):
        reset = window.get("resets_at")
        if reset is not None:
            width = window.get("seconds") or reset - now
            if width > 0:
                cuts.update(reset + n * width for n in range(max(0, 1 + int((end - reset) / width)))
                            if now < reset + n * width < end)
        elif window.get("seconds"):
            cuts.add(min(end, now + window["seconds"]))
    return sorted(cuts)


def _quantile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


# @beacon[
#   id=oc-allocator-price@_capacity,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Defers work through the native kernel with exact component caches and local ChatGPT fleet history; records actual limiting windows separately from the requested plan refusal.,
# ]
def _capacity(plan, program, context, rate_by_window, throughput, target, work_limits=None):
    """Price the work envelope across resets; do not solve for different seats.

    Activity-network draws supply this plan's support ratios and throughput.
    This deterministic envelope moves refused work to later periods, reports
    what remains lost at the horizon, and keeps native limits separate. The
    shared kernel check clips each period, so the price cannot apply a second,
    stricter p90 policy to a bucket or a later dated allowance. Each window's
    bisection reuses exact prefix components as its history grows, with native
    bounds certified per interval and no cache retained for another call.
    Optional work_limits receives only limits that reduce the work actually
    available in an interval, not the first refusal of an oversized request.
    """
    cuts = _cuts(context)
    kernel_cuts = cuts
    now = context["now"]
    wait = max(now, plan.get("wait_until") or now)
    cuts = sorted({*cuts, *(t for t in (wait, now + NEAR_TERM_SECONDS) if now < t < cuts[-1])})
    spent, histories = {}, {w["id"]: [] for w in context.get("windows", [])}
    from oc_allocator_loop import ChatGPTFleet
    fleet = ChatGPTFleet(context)
    if fleet.enabled:
        # Context only: the native envelope and its bisection are unchanged.
        program = {**program, "_chatgpt_fleet": fleet, "_chatgpt_profiles": histories}
    prefix_components = {w["id"]: {} for w in context.get("windows", [])}
    pending = done = deferred = arrived = 0.0
    finish, opens = None, []
    finite = program.get("backlog_line_hours", context.get("backlog_line_hours")) is not None
    if target == 0:
        return 0, 0, 0, now, histories, []
    for start, end in zip(cuts, cuts[1:]):
        hours = (end - start) / 3600
        fresh = min(max(0, target - arrived), throughput * hours)
        arrived += fresh
        old_pending = pending
        pending += fresh
        capacity = throughput * hours if start >= wait else 0.0
        offered, binding = capacity, None
        for window in context.get("windows", []):
            if not _readable_window(window, now):
                continue
            price_row = rate_by_window[window["id"]]
            per_work = price_row["mean"]
            if per_work is None or per_work <= 0:
                continue
            reset, width = window.get("resets_at"), window.get("seconds")
            after = reset is not None and start >= reset
            period = math.floor((start - reset) / (width or reset - now)) + 1 if after else 0
            key = window["id"], period
            room = math.inf
            cap = (program.get("cap") or {}).get(window["pool"])
            if cap is not None:
                amount = cap_limit_amount(parse_cap(cap), window["limit"])
                room = min(room, amount - spent.get(key, 0))
            capped = min(capacity, max(0, room) / per_work)
            if capped < capacity:
                binding = window["id"], "cap"
            capacity = capped
            if price_row["p90"] is None or capacity <= 0:
                continue
            profile = histories[window["id"]]
            check_cache = {"prefix_components": prefix_components[window["id"]], "prices_known": True}

            def refusal(work):
                candidate = {"start": start, "end": end, "mean": work * per_work,
                             "p90": work * price_row["p90"]}
                return _window_refusal(window, [*profile, candidate], program, now, kernel_cuts, check_cache)

            # Certify the fixed prefix once. Every later candidate has zero
            # overlap with its past checks, so only the moving checks need
            # evaluation during the same forty bisection steps.
            prefix_refusal = refusal(0)
            prefix_fits = prefix_refusal is None
            check_cache["prefix_fits"] = prefix_fits
            rejected = refusal(capacity)
            if rejected:
                if not prefix_fits:
                    capacity = 0.0
                    rejected = prefix_refusal
                else:
                    low, high = 0.0, capacity
                    for _ in range(40):
                        middle = (low + high) / 2
                        current_refusal = refusal(middle)
                        if current_refusal is None:
                            low = middle
                        else:
                            high = middle
                            rejected = current_refusal
                    capacity = low
                binding = window["id"], rejected["rule"]
        take = min(pending, capacity)
        if work_limits is not None and binding is not None and take < min(pending, offered):
            work_limits.add(binding)
        if take > 0:
            if not opens:
                opens.append({"from": int(start), "lines": plan.get("lines", 1)})
            done += take
            deferred += min(old_pending, take)
            pending -= take
            if finite and done >= target - 1e-9 and finish is None:
                finish = start + hours * 3600 * take / max(capacity, 1e-12)
        for window in context.get("windows", []):
            row = rate_by_window[window["id"]]
            reset, width = window.get("resets_at"), window.get("seconds")
            period = math.floor((start - reset) / (width or reset - now)) + 1 \
                if _readable_window(window, now) and reset is not None and start >= reset else 0
            if row["mean"] is not None:
                spent[(window["id"], period)] = spent.get((window["id"], period), 0) + take * row["mean"]
            histories[window["id"]].append({"start": start, "end": end,
                                            "mean": take * row["mean"] if row["mean"] is not None else None,
                                            "p90": take * row["p90"] if row["p90"] is not None else None})
    return done, deferred, max(0, target - done), finish, histories, opens


# @beacon[
#   id=oc-allocator-price@demand_label,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Labels continuous-use prices with the recorded plan duty Conductor demand figure and any guard trip; changes no input or price figure and adds nothing for an unadapted program.,
# ]
def _demand_label(program):
    """Describe the price tag's assumptions, not a demand-adjusted simulation."""
    if "demand" not in program:
        return None
    from oc_allocator_cockpit import _demand_value
    from oc_allocator_demand import applied_duty
    block = program["demand"]
    block = block if isinstance(block, dict) else {}
    guard = block.get("guard", {})
    guard = guard if isinstance(guard, dict) else {}
    recorded = isinstance(program["demand"], dict) and isinstance(block.get("guard", {}), dict)
    duty = (applied_duty(program) if recorded and
            (guard.get("tripped") or block.get("duty") is not None) else None)
    label = "priced as continuous use; the plan uses duty d = " + _demand_value(duty)
    conductor = block.get("conductor")
    if type(conductor) not in (int, float):
        label += "; the Conductor figure " + _demand_value(conductor)
    elif conductor < 1:
        label += "; the Conductor at its demand figure " + _demand_value(conductor)
    if guard.get("tripped"):
        label += (" (the guard tripped: flat out this look; measured " +
                  _demand_value(block.get("duty")) + ")")
    return label


def _price(plan, context, shared):
    """Build the unchanged seeded figures plus the recorded demand display label."""
    program = _program(plan, context)
    runs = context.get("runs", 200)
    if type(runs) is not int or runs < 1:
        raise ValueError("context.runs: use a positive whole number")
    simulations = _simulation(plan, program, context, shared)
    mean_hours = statistics.fmean(r["hours"] for r in simulations)
    primary = statistics.fmean(r["primary"] for r in simulations)
    accepted = statistics.fmean(r["accepted"] for r in simulations)
    throughput = primary / mean_hours if mean_hours else 0
    acceptance = accepted / primary if primary else 0
    native, fallbacks = {}, set()
    all_labels = ["prior"]  # Event durations, catch rates and repair rates are priors.
    identities = sorted({key for simulation in simulations for key in simulation["roles"]}, key=str)
    # Retain the definition as well as its identity: ad hoc care/class variants
    # may be temporary dictionaries, whose ids must not be recycled in a sweep.
    rate_cache = shared.setdefault("rates", {}).setdefault(id(program), (program, {}))[1]
    for window in context.get("windows", []):
        costs, labels = [], []
        rates = {}
        for role, seat, ladder in identities:
            # A seat billed to another pool does not need a price in this one.
            selected = _seat_record(plan, program, role, seat, ladder)
            if not _uses_window(selected, seat, window, plan, context):
                rate = {"mean": 0, "p90": 0, "label": "measured", "fallback": None}
            else:
                # The context and compiled definitions are fixed for this call.
                # Route applicability is still checked for each supplied plan.
                key = role, seat, ladder, window["id"]
                if key not in rate_cache:
                    rate_cache[key] = _rate(seat, role, ladder, window, program, context)
                rate = rate_cache[key]
            rates[(role, seat, ladder)] = rate
            labels.append(rate["label"])
            if rate["fallback"]:
                fallbacks.add(rate["fallback"])
        unknown = any(r["mean"] is None for r in rates.values())
        for simulation in simulations:
            costs.append(sum(hours * rates[key]["mean"] for key, hours in simulation["roles"].items())
                         if not unknown else None)
        label = weakest("prior", *labels)
        native[window["id"]] = {
            "mean": statistics.fmean(costs) / primary if not unknown and primary else None,
            "p90": _quantile(costs, 0.9) / primary if not unknown and primary else None,
            "label": label,
        }
        all_labels.append(label)
        if window_stale(window, context["now"]):
            all_labels.append("unmeasured")
            fallbacks.add(f"{window['id']}: stale or past-reset reading; room is unmeasured and no decision uses it")
        elif not _readable_window(window, context["now"]) and (
            native[window["id"]]["mean"] is None or native[window["id"]]["p90"] is None
            or native[window["id"]]["mean"] > 0 or native[window["id"]]["p90"] > 0
        ):
            all_labels.append("unmeasured")
            fallbacks.add(f"{window['id']}: meter reading is missing; room is unmeasured and no refusal is inferred")
    backlog = program.get("backlog_line_hours", context.get("backlog_line_hours"))
    backlog_label = context.get("backlog_label", "measured") if backlog is not None else "unmeasured"
    explicit_pieces = plan.get("n_pieces", context.get("n_pieces"))
    if backlog is None and explicit_pieces is not None:
        backlog = primary
        backlog_label = "prior"
    if backlog is not None and "backlog_line_hours" not in program:
        program = {**program, "backlog_line_hours": backlog}
    target = backlog if backlog is not None \
        else throughput * context.get("horizon_hours", 168)
    work_limits = set()
    done, deferred, lost, finish, histories, opens = _capacity(
        plan, program, context, native, throughput, target, work_limits)
    cuts = _cuts(context)
    immediate = {}
    for window in context.get("windows", []):
        row = native[window["id"]]
        # The plan as requested, before the envelope defers any of its work.
        hours = min(context.get("horizon_hours", 168), target / max(throughput, 1e-12))
        begin = max(context["now"], plan.get("wait_until") or context["now"])
        immediate[window["id"]] = [{
            "start": begin, "end": begin + max(1, hours * 3600),
            "mean": row["mean"] * target if row["mean"] is not None else None,
            "p90": row["p90"] * target if row["p90"] is not None else None,
        }]
    windows = []
    allocation_label = weakest(*all_labels)
    for window in context.get("windows", []):
        row = native[window["id"]]
        unused = row["mean"] == 0 and row["p90"] == 0
        reserve = window.get("reserve_per_day", 0) * max(0, (window.get("resets_at") or cuts[-1]) - context["now"]) / 86400
        room = max(0, LANGUAGE["defaults"]["aim"] * window["limit"] - window["used"] - reserve) \
            if _readable_window(window, context["now"]) else None
        mean = done * row["mean"] if row["mean"] is not None else None
        p90 = done * row["p90"] if row["p90"] is not None else None
        share_spend = _integral(histories[window["id"]], context["now"], window.get("resets_at") or cuts[-1]) \
            if row["mean"] is not None else None
        windows.append({
            "window": window["id"], "unit": window["unit"],
            "spend": {"mean": mean, "p90": p90, "label": weakest(row["label"], allocation_label)},
            "share_of_room": 0.0 if unused else (
                (share_spend / room if share_spend is not None and room else
                  0.0 if share_spend == 0 else None) if _readable_window(window, context["now"]) else None),
            "share_of_room_label": weakest(row["label"], allocation_label,
                                           ("measured" if window.get("basis") == "measured" else "prior")
                                            if _readable_window(window, context["now"]) else "prior" if unused else "unmeasured"),
            "profile_basis": _profile_basis(window, context["now"]),
            "periods": [{**r, "label": weakest(row["label"], allocation_label)} for r in histories[window["id"]]],
        })
    label = weakest(*all_labels, backlog_label) if backlog is not None else weakest(*all_labels)
    finish_label = label if backlog is not None else "unmeasured"
    # An unknown backlog is unbounded inside the horizon, not a guessed date.
    median = int(round(finish)) if finish is not None and backlog is not None and done >= backlog - 1e-9 else None
    begin = max(context["now"], plan.get("wait_until") or context["now"])
    p90_finish = int(round(begin + (median - begin) *
                           _quantile([r["hours"] for r in simulations], 0.9) / mean_hours)) if median is not None else None
    elapsed = min(context.get("horizon_hours", 168), (median - context["now"]) / 3600) if median is not None else context.get("horizon_hours", 168)
    if "input_hash_prefix" not in shared:
        shared["input_hash_prefix"] = hashlib.sha256(
            ('{"context":' + _canonical(context) + ',"plan":').encode())
    input_hash = shared["input_hash_prefix"].copy()
    input_hash.update((_canonical(plan) + "}").encode())
    result = {
        "schema": "allocator-price-tag/1", "program": plan.get("program", program.get("program", program.get("key"))),
        "as_of": int(context["now"]), "seed": context.get("seed", 1), "runs": runs,
        "inputs_sha256": input_hash.hexdigest(),
        "plan": copy.deepcopy(plan),
        "figures": {
            "finish": {"median": median, "p90": p90_finish, "label": finish_label},
            "accepted_line_hours_per_day": _figure(done * acceptance / max(1e-12, elapsed) * 24, label),
            "backlog_line_hours": _figure(backlog, backlog_label),
            "repair_rounds": _figure(statistics.fmean(r["rounds"] for r in simulations) * done / max(primary, 1e-12), weakest("prior", label)),
            "defects_left": _figure(statistics.fmean(r["defects"] for r in simulations), "prior"),
            "work": {"done_line_hours": _figure(done * acceptance, label),
                     "deferred_line_hours": _figure(deferred, label),
                     "lost_line_hours": _figure(lost, label)},
        },
        "windows": windows, "lines_open": opens,
        "work_limits": [{"window": identifier, "rule": rule, "label": allocation_label}
                        for identifier, rule in sorted(work_limits)],
        "fits_now": fits_now(plan, {**context, "program": program}, immediate),
        "efficient": True, "fallbacks": sorted(fallbacks),
    }
    if (label := _demand_label(program)) is not None:
        result["demand_label"] = label
    return _rounded(result)


_CANONICAL_PROGRAM = re.compile(r"\[ap:[A-Za-z0-9]{6}\]")


# @beacon[
#   id=oc-allocator-price@price,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prices one unchanged plan with labelled activity priors and native rates; names actual envelope limits separately from fits_now without changing a figure or inventing a finish date, and an optional Allocator channel records the same run plus opaque-id typed cells without ever importing Room.,
# ]
def price(plan: dict, context: dict, *, allocator=None, run_id: str | None = None,
          look_id: str | None = None) -> dict:
    """§6.1: one deterministic tag with work limits, not a solve or an action.

    ``allocator`` is the optional W6 persistence channel: when supplied, the same figures
    are recorded as one ``alloc_price_runs`` header plus one ``alloc_price_cells`` row per
    priced ladder/seat/window through ``Allocator.record_price_run`` only. The default
    ``None`` keeps this call pure, deterministic and byte-identical.
    """
    result = _price(plan, context, {"draws": _Draws(context.get("seed", 1)), "simulations": {}})
    if allocator is not None:
        _record_price_run(allocator, plan, context, result, run_id=run_id, look_id=look_id)
    return result


def _speed_cell(context, seat):
    """One seat's measured speed factor, or the honest prior when nothing was measured."""
    measured = (context.get("speed") or {}).get(seat)
    if isinstance(measured, dict):
        value, label = measured.get("value"), measured.get("label", "prior")
    elif isinstance(measured, (int, float)) and not isinstance(measured, bool):
        value, label = measured, "measured"
    else:
        value, label = 1.0, "prior"
    return (float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 1.0,
            label if label in ("measured", "prior", "unmeasured") else "prior")


def _record_price_run(allocator, plan, context, result, *, run_id=None, look_id=None):
    """Build opaque-id typed cells from the same priced ladders and record one run."""
    program = _program(plan, context)
    raw_program = str(plan.get("program") or (context.get("program") or {}).get("program") or "")
    record_program = raw_program if _CANONICAL_PROGRAM.fullmatch(raw_program) else None
    fingerprint = str(result.get("inputs_sha256") or "")
    resolved_run_id = run_id or f"price-{fingerprint[:16]}"
    basis = fingerprint or hashlib.sha256(_canonical([plan, context]).encode()).hexdigest()
    cells, seen = [], set()
    for ladder_name, ladder in sorted((program.get("ladders") or {}).items()):
        roles = ladder.get("roles") or []
        role = roles[0] if roles else ladder_name
        for seat in ladder.get("seats") or ():
            agent = str(seat.get("agent") or seat.get("seat") or "")
            for window in context.get("windows") or []:
                identity = ladder_name, role, agent, window["id"]
                if identity in seen:
                    continue
                seen.add(identity)
                rate = _rate(seat.get("seat"), role, ladder_name, window, program, context)
                routes = seat.get("routes") or ()
                route = next((r for r in routes if window.get("pool") in (r.get("pool"), r.get("account")) or
                              window.get("account") in (r.get("pool"), r.get("account"))),
                             routes[0] if routes else {})
                account = str(route.get("account") or window.get("account") or "")
                speed_value, speed_label = _speed_cell(context, seat.get("seat"))
                label = rate.get("label") or "unmeasured"
                cell_id = hashlib.sha256("\0".join((
                    resolved_run_id, raw_program, ladder_name, role, agent, account,
                    window["id"])).encode()).hexdigest()[:32]
                cells.append(PriceCell(
                    cell_id=cell_id, run_id=resolved_run_id, program=raw_program, ladder=ladder_name,
                    role=role, agent=agent, model=str(seat.get("model") or ""),
                    effort=str(seat.get("effort") or ""), account=account,
                    pool=str(route.get("pool") or window.get("pool") or ""),
                    window_id=window["id"], mean_rate=rate.get("mean"), p90_rate=rate.get("p90"),
                    evidence_label=label if label in ("measured", "prior", "unmeasured") else "unmeasured",
                    speed_value=speed_value, speed_label=speed_label,
                    fallback_code=str(rate.get("fallback") or "")))
    allocator.record_price_run(
        run_id=resolved_run_id, look_id=look_id, program=record_program,
        seed=int(context.get("seed", 1)), basis_fingerprint=basis,
        created_at=context.get("now"), cells=cells)
    return resolved_run_id


# @beacon[
#   id=oc-allocator-price@sweep,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prices every supplied plan with common draws and call-local native rate and input caches; marks nondominated rows without a sweep-size cap or reduced evaluation.,
# ]
def sweep(plans: list, context: dict) -> dict:
    """Evaluate every row and run; reuse only the call's unchanged inputs."""
    shared = {"draws": _Draws(context.get("seed", 1)), "simulations": {}}
    rows = [_price(plan, context, shared) for plan in plans]

    def dimensions(row):
        return (row["figures"]["finish"]["p90"] or math.inf,
                max((w["share_of_room"] if w["share_of_room"] is not None else math.inf for w in row["windows"]), default=0),
                row["figures"]["defects_left"]["value"])

    values = [dimensions(row) for row in rows]
    for index, row in enumerate(rows):
        row["efficient"] = not any(all(a <= b for a, b in zip(other, values[index]))
                                   and any(a < b for a, b in zip(other, values[index]))
                                   for other in values)
    rows.sort(key=lambda row: (not row["efficient"], dimensions(row)[0], _canonical(row["plan"])))
    axes = {}
    for key in ("lines", "audit_level", "implementers", "care", "class"):
        values_for_axis = []
        for plan in plans:
            value = plan.get(key) if key != "implementers" else plan.get("seats", {}).get(key)
            if value is not None and value not in values_for_axis:
                values_for_axis.append(value)
        if values_for_axis:
            axes[key] = values_for_axis
    return {"schema": "allocator-sweep/1", "program": rows[0]["program"] if rows else None, "axes": axes, "rows": rows}


# @beacon[
#   id=oc-allocator-price@option_ratios,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Supplies unchanged audit shares and support eta with native list-price fallbacks on pool or explicit account routes; measured and prior rates retain their bytes and canonical model scope keeps each allowance local.,
# ]
def option_ratios(program: dict, context: dict) -> dict:
    """Price pool and account routes with unmeasured native list-price fallbacks."""
    options, prices, speed, fallbacks = [], {}, {}, set()
    shared = {"draws": _Draws(context.get("seed", 1)), "simulations": {}}
    for level in program.get("audit_levels", []):
        plan = {"program": program.get("key"), "lines": 1, "audit_level": level["level"],
                "final_audit": program.get("final_audit", False), "seats": {}}
        simulations = _simulation(plan, program, context, shared)
        primary = statistics.fmean(r["primary"] for r in simulations)
        eta = {}
        for simulation in simulations:
            for (role, seat, ladder), hours in simulation["roles"].items():
                if role != "implementer" and ladder:
                    overhead = program.get("overhead_seat_hours_per_hour", {})
                    fixed = overhead.get(role, overhead.get(ladder, 0)) * simulation["hours"]
                    scaled = max(0, hours - fixed)
                    if scaled > 1e-12:
                        eta[ladder] = eta.get(ladder, 0) + scaled / len(simulations) / primary
        options.append({"audit_level": level["level"], "q": level["q"],
                        "accepted_per_line_hour": statistics.fmean(r["accepted"] for r in simulations) /
                        max(1e-12, statistics.fmean(r["hours"] for r in simulations)),
                        "label": "prior", "eta": eta, "eta_label": "prior"})
    for name, ladder in program.get("ladders", {}).items():
        for seat in ladder.get("seats", []):
            cell = {}
            roles = ladder.get("roles", [])
            role = roles[0] if roles else name
            for window in context.get("windows", []):
                rate = _rate(seat["seat"], role, name, window, program, context)
                pools = {r.get("pool") for r in seat.get("routes", [])}
                if pools and not pools & {window["pool"], window["account"]} or not window_scope_matches(window, seat["seat"]):
                    rate.update(mean=0.0, p90=0.0, label="measured", fallback=None)
                if rate["mean"] is not None and rate["p90"] is None:
                    # Telemetry without a dispersion has no measured p90.
                    rate["p90"] = _prior_p90(rate["mean"])
                    rate["label"] = weakest(rate["label"], "prior")
                cell[window["id"]] = {k: rate[k] for k in ("mean", "p90", "label")}
                if rate["fallback"]:
                    fallbacks.add(rate["fallback"])
            prices[(seat["seat"], name)] = cell
            measured = (context.get("speed") or {}).get(seat["seat"])
            speed[seat["seat"]] = measured if measured is not None else {"value": 1.0, "label": "prior"}
    return _rounded({"options": options, "prices": prices, "speed": speed, "fallbacks": sorted(fallbacks)})


def _work_limits_text(limits):
    """Explain the priced work ceiling, not the requested plan's first refusal."""
    names = {"bucket": "paced share", "hard_cap": "100% wall", "five_hour": "five-hour window",
             "window_watch": "window watch", "cap": "program cap"}
    return ("; work limited by " + ", ".join(
        {"measured": "", "prior": "~", "unmeasured": "?"}[row["label"]] +
        f"{row['window']} ({names.get(row['rule'], row['rule'])})" for row in limits)) if limits else ""


def _text(tag, *, all_windows=False):
    """Show price assumptions and round display figures, never changing machine data."""
    from oc_allocator_cockpit import _when
    def moment(value):
        return _when(value)

    def show(figure, key="value"):
        prefix = {"measured": "", "prior": "~", "unmeasured": "?"}[figure["label"]]
        value = figure.get(key)
        if value is not None and key in ("median", "p90"):
            value = moment(value)
        if value is None and key in ("median", "p90") and figure["label"] != "unmeasured":
            return prefix + "beyond horizon"
        return prefix + (f"{value:.1f}" if isinstance(value, (int, float)) else
                         str(value) if value is not None else "unmeasured")
    rows = tag.get("rows", [tag])
    lines = ["Lines · audit level · seats | finishes (median–90th) | pool share | accepted work/day | repairs | defects left (estimate) | fits now? | efficient"]
    for row in rows:
        plan, figures = row["plan"], row["figures"]
        fits = row["fits_now"]
        fit = "yes" if fits["fits"] else (
            f"{fits['rule']} at {fits['refused_by'] or 'the seat rule'}" +
            (f" until {moment(fits['until'])}" if fits["until"] is not None else "; no timed end")
        )
        fit += _work_limits_text(row.get("work_limits", []))
        zeros, visible = {}, []
        for window in row["windows"]:
            spend = window.get("spend") or {}
            zero = (window["share_of_room"] == 0 and spend.get("mean") == 0 and spend.get("p90") == 0 and
                    all(p.get("mean") == 0 and p.get("p90") == 0 for p in window.get("periods", [])))
            if zero and not all_windows:
                zeros.setdefault(window["share_of_room_label"], []).append(window["window"])
            else:
                visible.append(window)
        pools = ", ".join(
            f"{w['window']}: {show({'value': w['share_of_room'] * 100 if w['share_of_room'] is not None else None, 'label': w['share_of_room_label']})}% of room"
            for w in visible) or "no projected window spend"
        choices = {**plan.get("seats", {}), **plan.get("role_seats", {})}
        seats = "; ".join(
            f"{name}: " + " then ".join(
                f"{seat.get('agent') or seat.get('seat')}" + (f" × {seat['lines']}" if "lines" in seat else "")
                for seat in _choices(selected)
            ) for name, selected in choices.items()
        )
        lines.append(f"{plan.get('lines', 1)} · {plan.get('audit_level', 'thorough')} · {seats} | "
                     f"{show(figures['finish'], 'median')}–{show(figures['finish'], 'p90')} | {pools} | "
                     f"{show(figures['accepted_line_hours_per_day'])} | {show(figures['repair_rounds'])} | "
                      f"{show(figures['defects_left'])} | {fit} | {'✓' if row['efficient'] else ''}")
        if zeros:
            lines.append("  Zero projected spend: " + "; ".join(
                f"{', '.join(names)} (0.0% of room; {label} basis)" for label, names in zeros.items()))
        if row.get("demand_label") is not None:
            lines.append("  " + row["demand_label"])
    lines.append("Full figures and period detail: add --json; every window share inline: add --all-windows.")
    return "\n".join(lines)


def _saved_look():
    """The newest committed look's evaluator context and record, strictly from Room and its artifact rows."""
    from engine.room import Room
    missing = "No saved evaluator look exists yet; use allocator run or an explicit --context FILE."
    try:
        room = Room.open()
    except Exception as error:  # no store, no schema, no admission: the same honest refusal
        raise ValueError(missing) from error
    try:
        answer = room.allocator_report()
        report = answer.get("data") or {}
        rows = ((room.allocator_artifacts(look_id=report.get("look_id"), artifact_kind="look_snapshot",
                                         limit=1).get("data") or {}).get("items") or [])
        if not rows:
            rows = ((room.allocator_artifacts(artifact_kind="look_snapshot", limit=1).get("data") or {})
                    .get("items") or [])
    finally:
        room.store.close()
    if not rows:
        raise ValueError(missing)
    path = Path(rows[0]["path"])
    try:
        look = json.loads(path.read_text(encoding="utf-8"))
        context = look["evaluator_context"]
    except (OSError, ValueError, KeyError) as error:
        raise ValueError(missing) from error
    return context, look, path


def _statements_document():
    """The live allocator statements through their one launcher owner; no stored statements file is read."""
    from allocator_actuation import _invoke
    result = _invoke(["allocator_statements", "read"])
    if result.get("exit_code") not in (0, None):
        raise ValueError((result.get("stderr") or result.get("stdout") or result.get("error")
                          or "the allocator statements are unreadable").strip())
    return json.loads(result.get("stdout") or "{}")


# @beacon[
#   id=oc-allocator-price@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prices recorded seats from the newest committed look read through Room and its look_snapshot artifact, never a state or statements sidecar; a program absent from the context compiles from Room, class and care sweeps take the recorded statements or read the live ones through their launcher owner, and explicit plans plus the complete local text or JSON stay unchanged.,
# ]
def main(argv=None):
    """Price recorded choices and their resolved sidecars, preserving explicit plans and the evaluator."""
    parser = argparse.ArgumentParser(prog="oc.sh allocator price", description=__doc__)
    parser.add_argument("--program", required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--plan")
    group.add_argument("--vary", nargs="+", metavar="KEY=VALUES")
    parser.add_argument("--context", help="saved evaluator context JSON; otherwise the latest local look inputs")
    parser.add_argument("--runs", type=int, default=200)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--all-windows", action="store_true", help="show every window share inline, including zero spend")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    try:
        look, path = None, None
        if args.context:
            context = json.loads(Path(args.context).read_text(encoding="utf-8"))
        else:
            context, look, path = _saved_look()
        context.update(runs=args.runs, seed=args.seed)
        program = _program({"program": args.program}, context)
        if not program:
            compiled = compile_from_room()
            program = next(p for p in compiled["programs"] if p["key"] == args.program)
            context["program"] = program
        plan, plan_label = None, None
        if args.plan:
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        elif look:
            from oc_allocator_cockpit import _find_program, _plan, _problem, _program_index, _when
            allocation = look.get("allocation") or {}
            row = _find_program(args.program, allocation)
            if row:
                saved = _program_index(_problem(look, path) or look.get("compiled_programs") or
                                       look.get("programs") or {}).get(row.get("key") or row.get("program"), program)
                candidate = _plan(row, saved)
                if any(s.get("seat") or s.get("agent") for choices in
                       [*(candidate.get("seats") or {}).values(), *(candidate.get("role_seats") or {}).values()]
                       for s in _choices(choices)):
                    plan = candidate
                    plan_label = "plan: as running at " + _when(allocation.get("look", look.get("look")))
                    if allocation.get("mode") == "dry_run":
                        plan_label += " (recorded dry-run proposal; not an observed change)"
        if plan is None:
            plan = {
                "program": args.program, "lines": program.get("hold_lines") or 1,
                "audit_level": program.get("audit_level_fixed") or
                               (program.get("audit_levels") or [{"level": "thorough"}])[0]["level"],
                "final_audit": program.get("final_audit", False),
                "seats": {name: copy.deepcopy(ladder["seats"][0]) for name, ladder in program.get("ladders", {}).items() if ladder.get("seats")},
                "role_seats": {role: copy.deepcopy(override["seats"][0]) for role, override in program.get("role_overrides", {}).items() if override.get("seats")},
            }
            plan_label = "default plan: each ladder's first seat"
        plan.setdefault("program", args.program)
        if args.vary:
            axes = {}
            for axis in args.vary:
                key, separator, values = axis.partition("=")
                if not separator:
                    raise ValueError(f"--vary {axis}: use KEY=VALUES")
                axes[key] = values.split(",")
            plans = []
            catalog = SeatCatalog(AGENTS_DIR)
            for combination in itertools.product(*axes.values()):
                variant = copy.deepcopy(plan)
                for key, value in zip(axes, combination):
                    if key == "lines":
                        variant[key] = int(value)
                    elif key == "implementers":
                        routes = catalog.resolve(value)
                        name = _ladder(program, "implementer") or _ladder(program, "quick worker") or key
                        variant["seats"][name] = [{"agent": value, "seat": routes[0]["seat"] if routes else value}]
                    elif key == "care":
                        variant[key] = int(value) if value.isdecimal() else value
                    else:
                        variant[key] = value
                plans.append(variant)
            if "care" in axes or "class" in axes:
                source = context.get("statements")
                if source is None:
                    source = _statements_document()
                if source is not None:
                    variants = {}
                    for variant in plans:
                        key = _canonical([variant.get("class", program.get("class")), variant.get("care", program.get("care"))])
                        if key in variants:
                            continue
                        changed = copy.deepcopy(source)
                        policy = changed["programs"].setdefault(args.program, {}).setdefault("policy", {})
                        for field in ("class", "care"):
                            if field in variant:
                                policy[field] = variant[field]
                        variants[key] = next(p for p in compile_programs(changed, {}, str(AGENTS_DIR))["programs"]
                                             if p["key"] == args.program)
                    context["program_variants"] = variants
            result = sweep(plans, context)
        else:
            result = price(plan, context)
        text = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) if args.json else
                _text(result, all_windows=args.all_windows))
        if plan_label and not args.json:
            text = (("base " if args.vary else "") + plan_label +
                    ("; the listed axes replace those fields" if args.vary else "") + "\n" + text)
        if args.out:
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        else:
            print(text)
        return 0
    except (OSError, ValueError, KeyError, StopIteration) as error:
        print(f"price: {error}", file=sys.stderr)
        return 2
