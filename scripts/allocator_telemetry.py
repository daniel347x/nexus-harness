"""Read-only allocator figures, separate from the /1 solver's rate table.

Public readers take a SQLite connection and an inclusive/exclusive UTC window.
They do not set pragmas, migrate, write, read a runtime, or consult today's agent
files. Labels describe evidence, not permission to use a seat. Thin cells remain
visible. API dollars are the ledger's list-price proxy, not subscription bills.

seat_rates(..., cells=[{role, model, level, provider, account, band}]) also prices
requested cells with no history. Fallbacks are always labelled unmeasured.
program_multipliers returns A, the unadjusted fleet forecast F, k and m together.
program_demand reads each compiled demand prior and its exposure timeline on the
caller's snapshot. Only the separate one-off derivation computes word values.
Stage 2 can explicitly store that result in its own allocator database using
store_multiplier_snapshot; none of the CLI paths writes, even to a fixture DB.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from itertools import combinations
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import time

from engine.store import StoreError

from usage_db_report import (
    PRELOAD_REWRITE_AT, RATE_METERS, _pool_fits, iso, quota_fits, rate_band,
)
from usage_db_store import DEFAULT_DB
from engine.meta.rules import program_of_row   # one rule for a ledger row's program (spec VXED27 §5 M11)
# The seven blocks are Meta's one table keyed by codebook row (rules.ROLE_BLOCKS, ruling [ap:72T3YU] item 3): a call's
# block is its session's row (session_rows: the launch stamp's, else the taxonomy's read row), else Meta's one derived
# reading of its ledger role (rules.role_reading); a ladder role word reads through the same reading.
from engine.meta.rules import BLOCKS, role_block, role_reading  # noqa: F401  (BLOCKS: the seven, for the blocks report)

DAY = 86400
HALF_LIFE = 7 * DAY
DECAY = math.log(2) / HALF_LIFE
TOKEN_CLASSES = ("input_uncached", "cache_read", "cache_write", "output", "reasoning")


# @beacon[
#   id=allocator-telemetry@seat_key,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Builds or parses the shared route-free model@level seat key using opaque ledger model ids and explicit thinking levels; Fast remains a separate model.,
# ]
def seat_key(model, level=None):
    """Build model@level, or parse one key to (model, level) when level is omitted.

    Ledger model ids are opaque: no route stripping, aliases, or Fast folding.
    Unknown/default levels remain explicit rather than acquiring a guessed level.
    """
    if level is None:
        model, sep, level = model.rpartition("@")
        if not sep:
            raise ValueError("A seat key must be model@level")
        return seat_key(model, level).rsplit("@", 1)[0], level
    if not model or not level or any(c.isspace() or c == "@" for c in model + level):
        raise ValueError("A seat needs a model id and a thinking level, without spaces or @")
    return f"{model}@{level}"


def _weight(stamp, until):
    return math.exp((stamp - until) * DECAY)


def _weighted_hours(start, end, until):
    return max(0, (_weight(end, until) - _weight(start, until)) / DECAY / 3600)


def _label(values):
    return min(values, key={"unmeasured": 0, "prior": 1, "measured": 2}.get)


def _figure(value, calls=0, seat_hours=0, label=None, **evidence):
    return {"value": value, "label": label or ("measured" if value is not None else "unmeasured"),
            "calls": calls, "seat_hours": seat_hours, **evidence}


def _report(kind, since, until, **contents):
    if since >= until:
        raise ValueError("The start of the window must precede its end")
    return {"schema": f"allocator-telemetry-{kind}/1", "since": iso(since), "until": iso(until),
            **contents}


def _rows(db, since, until):
    if since >= until:
        raise ValueError("The start of the window must precede its end")
    query = """
        SELECT c.*, s.seat_role, s.program_root, s.stamp_program, s.attribution, p.kind AS program_kind,
               s.thinking_level AS session_level, s.model AS session_model, s.agent AS session_agent,
               s.title AS session_title, {code} AS row_code
        FROM calls c LEFT JOIN sessions s ON s.id=c.session_id
        LEFT JOIN programs p ON p.id=s.program_root {join}
        WHERE c.timestamp>=? AND c.timestamp<? ORDER BY c.session_id,c.timestamp,c.id
    """
    try:
        rows = [dict(r) for r in db.execute(query.format(
            code="sr.row_code", join="LEFT JOIN session_rows sr ON sr.session_id=c.session_id"), (since, until))]
    except sqlite3.OperationalError:  # an older ledger without the session_rows view: the launch stamp's row alone
        rows = [dict(r) for r in db.execute(query.format(code="s.stamp_row", join=""), (since, until))]
    defaults = [r["id"] for r in rows if r["thinking_level"] in (None, "", "default")]
    exact = {}
    if defaults:
        # Exact tap matches can retain the request effort when a native row says
        # default. No nearest-time matching or contemporary config inference.
        for r in db.execute("""
            SELECT t.matched_call,t.payload FROM tap_observations t
            JOIN calls c ON c.id=t.matched_call
            WHERE c.timestamp>=? AND c.timestamp<? AND
                  (c.thinking_level IS NULL OR c.thinking_level IN ('','default'))
        """, (since, until)):
            try:
                payload = json.loads(r["payload"])
                effort = (payload.get("reasoning") or {}).get("effort")
            except (TypeError, ValueError, AttributeError):
                continue
            if effort and effort != "default":
                exact.setdefault(r["matched_call"], set()).add(effort)
    ledgers = _ledger_accounts()
    for r in rows:
        level, evidence = r["thinking_level"], "call"
        if level in (None, "", "default"):
            efforts = exact.get(r["id"], set())
            if len(efforts) == 1:
                level, evidence = next(iter(efforts)), "exact tap request"
            elif (not efforts and r["session_model"] == r["model"] and
                  r["session_level"] not in (None, "", "default")):
                level, evidence = r["session_level"], "recorded session level"
            else:
                level, evidence = level or "unknown", "unresolved"
        r["level"], r["level_basis"] = level, evidence
        r["role"] = r["seat_role"] or "unknown"
        # The block is the session's row's (Meta's one table), else Meta's one derived reading of it; the rates stay
        # keyed by the ledger's role word, which the ladders name.
        r["row"], r["derived"] = role_reading(r["row_code"], r["seat_role"], title=r["session_title"],
                                              agent=r["session_agent"])
        r["block"] = role_block(r["row"])
        r["seat"] = seat_key(r["model"] or "unknown", level)
        # program_root is an ownership-group key, NOT necessarily a program.
        # The ledger also puts Manager conversations and direct jobs under
        # manager:..., job:..., session:... and unattributed:... roots.
        root = r["program_root"]
        r["ownership_root"] = root
        r["program"] = program_of_row(r["stamp_program"], root, r["program_kind"])
        r["pool"], r["unit"] = _pool(r["provider"], r["billing_account"], ledgers=ledgers)
    return rows


# @beacon[
#   id=allocator-telemetry@_ledger_accounts,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads only ledger provider and account identities from the validated registry once per row report; no native discovery credential lookup or historical account inference is performed.,
# ]
def _ledger_accounts():
    """Provider to exact ledger labels and ids; registry files only, never credentials."""
    import oc_subscriptions as subscriptions
    try:
        accounts, _ = subscriptions._validate_file(subscriptions.registry_path())
    except (OSError, subscriptions.RegistryError):
        return {}
    providers = {}
    for account in accounts:
        if account.provider == "ledger":
            for provider in account.settings.get("providers", []):
                providers.setdefault(provider, {})[account.label] = account.id
    return providers


def _pool(provider, account, *, ledgers=None):
    ledgers = _ledger_accounts() if ledgers is None else ledgers
    if provider in ledgers or provider == "opencode-go":
        entries = ledgers.get(provider, {})
        identity = entries.get(account)
        identity = identity or (account if account in entries.values() else None)
        # A single current account is not evidence for an old unbound call.
        return identity or f"ledger:{account or 'unknown'}", "usd"
    if provider == "zai-coding-plan":
        return f"zai:{account or 'main'}", "credits"
    if provider == "kimi-code-plan-global":
        return f"kimi:{account or 'main'}", "points"
    names = {"anthropic": "claude", "openai": "chatgpt", "xai": "grok", "openrouter": "openrouter"}
    name = names.get(provider, provider or "unknown")
    return f"{name}:{account or 'unknown'}", "usd" if provider == "openrouter" else "points"


def _money(row, fits):
    api = row["api_proxy_usd"]
    pool = row.get("pool")
    if pool is None:
        pool, _ = _pool(row["provider"], row.get("billing_account"))
    if pool.startswith("ledger:"):
        return api, api
    if row["provider"] == "openrouter":
        return api, row["source_cost_usd"]
    if row["provider"] == "zai-coding-plan":
        return api, row["glm_credits"]
    fit = fits.get((row["provider"], row["billing_account"] or
                    ("main" if row["provider"] == "kimi-code-plan-global" else None)), {})
    slope = fit.get("points_per_api_proxy_usd")
    return api, api * slope if api is not None and slope is not None and slope > 0 else None


def _priced(rows, fits):
    for r in rows:
        r["api"], r["cost"] = _money(r, fits)
    return rows


def _runs(rows, since, until, *, conductor_cut=True):
    """Partition each session at seat/pool changes, never inventing another leg.

    A run's context band is its median call context, as in usage_db rates.
    Idle spans belong to the preceding seat. Final recorded duration is included
    for rates, but not in the separate first-call-to-last-call speed figure.
    """
    sessions = defaultdict(list)
    for r in rows:
        if conductor_cut and r["block"] == "conductor" and r["timestamp"] < PRELOAD_REWRITE_AT:
            continue
        sessions[r["session_id"]].append(r)
    result = []
    for sid, calls in sessions.items():
        parts = []
        for r in calls:
            identity = (r["role"], r["seat"], r["pool"], r["provider"])
            if not parts or parts[-1][0] != identity:
                parts.append((identity, []))
            parts[-1][1].append(r)
        for i, (identity, members) in enumerate(parts):
            start = members[0]["timestamp"]
            end = (parts[i + 1][1][0]["timestamp"] if i + 1 < len(parts) else
                   max(r["timestamp"] + max(0, r["duration_ms"] or 0) / 1000 for r in members))
            start, end = max(since, start), min(until, end)
            contexts = [r["context_tokens"] for r in members if r["context_tokens"] is not None]
            role, seat, pool, provider = identity
            result.append({"session_id": sid, "role": role, "block": members[0]["block"],
                           "seat": seat, "model": members[0]["model"], "level": members[0]["level"],
                           "provider": provider or "unknown", "pool": pool, "unit": members[0]["unit"],
                           "band": rate_band(statistics.median(contexts)) if contexts else "unknown",
                           "start": start, "end": end, "seat_hours": max(0, end - start) / 3600,
                           "weighted_seat_hours": _weighted_hours(start, end, until),
                           "program": members[0]["program"], "members": members})
    return result


def _total(members, field, until=None):
    values = [r[field] for r in members]
    return (sum(v * (_weight(r["timestamp"], until) if until is not None else 1)
                for r, v in zip(members, values)) if values and all(v is not None for v in values) else None)


def _median(values):
    return statistics.median(values) if values else None


def _weighted_median(values):
    if not values:
        return None
    total, cumulative = sum(w for _, w in values), 0
    for value, weight in sorted(values):
        cumulative += weight
        if cumulative >= total / 2:
            return value


def _weighted_quantile(values, fraction):
    """The weighted median's first-reaching rule, at the requested fraction."""
    if not values:
        return None
    total, cumulative = sum(w for _, w in values), 0
    for value, weight in sorted(values):
        cumulative += weight
        if cumulative >= fraction * total:
            return value


def _rate_row(runs, until):
    sample = runs[0]
    row = {k: sample[k] for k in ("role", "block", "seat", "model", "level", "provider", "pool", "unit", "band")}
    row.update(sessions=len({r["session_id"] for r in runs}), runs=len(runs),
               calls=sum(len(r["members"]) for r in runs),
               seat_hours=sum(r["seat_hours"] for r in runs),
               weighted_seat_hours=sum(r["weighted_seat_hours"] for r in runs))
    for field, name in (("api", "api_usd"), ("cost", "pool_units")):
        usable = [(r, _total(r["members"], field), _total(r["members"], field, until))
                  for r in runs if r["seat_hours"] > 0]
        usable = [(r, cost, weighted) for r, cost, weighted in usable if cost is not None]
        hours = sum(r["seat_hours"] for r, _, _ in usable)
        weighted_hours = sum(r["weighted_seat_hours"] for r, _, _ in usable)
        n = sum(len(r["members"]) for r, _, _ in usable)
        sessions = defaultdict(list)
        for run, cost, _ in usable:
            sessions[run["session_id"]].append((run, cost))
        values = [(sum(cost for _, cost in parts) / sum(r["seat_hours"] for r, _ in parts),
                   _weight(max(r["end"] for r, _ in parts), until)) for parts in sessions.values()]
        row[name] = {
            "pooled_mean": _figure(sum(cost for _, _, cost in usable) / weighted_hours
                                   if weighted_hours else None, n, hours,
                                   weighted_seat_hours=weighted_hours),
            "session_median": _figure(_median([v for v, _ in values]), n, hours, sessions=len(values)),
            "recency_weighted_session_median": _figure(_weighted_median(values), n, hours,
                                                       sessions=len(values)),
            "missing_calls": row["calls"] - n,
        }
    row["label"] = _label([row[n]["pooled_mean"]["label"] for n in ("api_usd", "pool_units")])
    row["level_basis"] = sorted({r["level_basis"] for run in runs for r in run["members"]})
    return row


def _key(row):
    return tuple(row[k] for k in ("role", "seat", "provider", "pool", "band"))


def _fallback(db, cell, rate_rows, runs, fits, until):
    role = cell["role"]
    pool, unit = _pool(cell["provider"], cell.get("account"))
    row = {**cell, "block": role_block(role_reading(None, role)[0]), "seat": seat_key(cell["model"], cell["level"]),
           "pool": pool, "unit": unit, "band": cell.get("band", "unknown"),
           "calls": 0, "sessions": 0, "seat_hours": 0, "weighted_seat_hours": 0, "label": "unmeasured"}
    role_runs = [r for r in runs if r["role"] == role and r["seat_hours"] > 0]

    def fleet_rate(target_role):
        selected = [r for r in runs if r["role"] == target_role and r["seat_hours"] > 0 and
                    _total(r["members"], "api") is not None]
        hours = sum(r["weighted_seat_hours"] for r in selected)
        return sum(_total(r["members"], "api", until) for r in selected) / hours if hours else None

    own = fleet_rate(role)
    donors = [r for r in rate_rows if r["seat"] == row["seat"] and r["role"] != role and
              r["api_usd"]["pooled_mean"]["value"] is not None]
    donors.sort(key=lambda r: (r["pool"] != pool, r["band"] != row["band"],
                               -r["weighted_seat_hours"], r["role"]))
    donor = next((r for r in donors if own is not None and fleet_rate(r["role"])), None)
    values = {"api_usd": None, "pool_units": None}
    evidence = {}
    if donor:
        ratio = own / fleet_rate(donor["role"])
        for name in values:
            value = donor[name]["pooled_mean"]["value"]
            values[name] = value * ratio if value is not None else None
        if donor["pool"] != pool:
            # A foreign pool's native units are never copied across currencies.
            # Its API figure can still supply the first fallback, converted by
            # the requested pool's own fit (or list-dollar accounting).
            slope = fits.get((cell["provider"], cell.get("account")), {}).get("points_per_api_proxy_usd")
            values["pool_units"] = (values["api_usd"] if unit == "usd" else
                                    values["api_usd"] * slope if unit == "points" and slope and slope > 0
                                    else None)
        evidence = {"method": "same seat in another role times the fleet role ratio",
                    "source_role": donor["role"], "role_ratio": ratio,
                    "source_pool": donor["pool"], "source_band": donor["band"],
                    "source_seat_hours": donor["seat_hours"], "role_seat_hours": sum(r["seat_hours"] for r in role_runs)}
    else:
        # Price the role's observed token-class mix; no invented tokens per hour.
        complete = [r for r in role_runs if all(c["usage_known"] for c in r["members"])]
        hours = sum(r["weighted_seat_hours"] for r in complete)
        profile = {k: sum((c[k] or 0) * _weight(c["timestamp"], until)
                          for r in complete for c in r["members"]) / hours if hours else None
                   for k in TOKEN_CLASSES}
        prices = [dict(r) for r in db.execute(
            "SELECT * FROM prices WHERE provider=? AND model=? AND context_min=0",
            (cell["provider"], cell["model"]))]

        def price(unit_name, period):
            rates = {r["token_class"]: r["rate"] / r["per_tokens"] for r in prices
                     if r["unit"].lower() == unit_name and r["period"] == period and r["per_tokens"]}
            return (sum((v or 0) * rates.get(k, 0) for k, v in profile.items())
                    if hours and rates and all(not v or k in rates for k, v in profile.items()) else None)

        values["api_usd"] = price("usd", "standard")
        from usage_db_prices import gpt62_cost
        published = [(gpt62_cost(cell["provider"], cell["model"], c), _weight(c["timestamp"], until))
                     for r in complete for c in r["members"]]
        if hours and published and all(value is not None for value, _ in published):
            values["api_usd"] = sum(value * weight for value, weight in published) / hours
        if unit == "usd":
            values["pool_units"] = values["api_usd"]
        elif unit == "credits":
            from usage_db_prices import is_peak
            values["pool_units"] = price("credits", "peak" if is_peak(until) else "off-peak")
        else:
            fit = fits.get((cell["provider"], cell.get("account")), {})
            slope = fit.get("points_per_api_proxy_usd")
            if values["api_usd"] is not None and slope and slope > 0:
                values["pool_units"] = values["api_usd"] * slope
        evidence = {"method": "list price times the role's observed tokens per hour",
                    "role_seat_hours": sum(r["seat_hours"] for r in complete), "tokens_per_hour": profile}
        if cell["provider"] == "opencode-go" and values["api_usd"] is not None:
            from usage_db_prices import GO_PEAK_MODELS, is_go_peak
            factor = 2 if cell["model"] in GO_PEAK_MODELS and is_go_peak(until) else 1
            values = {k: v * factor if v is not None else None for k, v in values.items()}
    row["fallback"] = evidence
    for name, value in values.items():
        row[name] = {"pooled_mean": _figure(value, label="unmeasured", **evidence),
                     "session_median": _figure(None), "recency_weighted_session_median": _figure(None),
                     "missing_calls": 0}
    return row


# @beacon[
#   id=allocator-telemetry@pricing_bootstrap,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Captures list prices and observed role or block token profiles on one read-only snapshot including GPT-6.2 short and long cached-input schedules and context mixes; unused models need no ledger seed and native conversions retain account identity.,
# ]
def pricing_bootstrap(db, runs, fits, until, *, catalog=None):
    """Inputs for unmeasured native rates, not a second measured-rate estimator.

    The local catalog covers admitted models with no calls or seeded price row.
    Ledger prices override it. Explicit GPT-6.2 schedules include cached input
    in both context bands; profiles keep those bands without inventing a token rate.
    Token profiles use complete observed runs only;
    no invented token rate, account assignment or database write is made.
    """
    catalog = catalog or Path.home() / ".cache/opencode/models.json"
    try:
        models = json.loads(Path(catalog).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        models = {}
    from usage_db_prices import LIST_PRICES, is_peak, is_go_peak, GO_PEAK_MODELS
    mapping = {"input_uncached": "input", "cache_read": "cache_read",
               "cache_write": "cache_write", "output": "output", "reasoning": "output"}
    listings, providers = {}, {}
    ledgers = _ledger_accounts()
    for provider, data in models.items():
        for model, item in data.get("models", {}).items():
            cost = item.get("cost") or {}
            if not any(cost.get(k) for k in ("input", "output", "cache_read")):
                continue
            listings.setdefault(provider, {})[model] = {
                "usd": {token: cost[key] / 1e6 for token, key in mapping.items()
                        if cost.get(key) is not None}}
    for (provider, model), (cost, _source) in LIST_PRICES.items():
        multiplier = cost.get("priority_multiplier", 1)
        listings.setdefault(provider, {})[model] = {
            "usd": {token: cost[key] * multiplier / 1e6 for token, key in mapping.items()
                     if cost.get(key) is not None}}
        if cost.get("tiers"):
            listings[provider][model]["usd_tiers"] = [
                {"context_min": tier["tier"]["size"],
                 "rates": {token: tier[key] * multiplier / 1e6 for token, key in mapping.items()
                           if tier.get(key) is not None}}
                for tier in cost["tiers"]]
            listings[provider][model]["source"] = _source
    for row in db.execute("SELECT * FROM prices WHERE context_min=0"):
        unit = row["unit"].lower()
        period = ("peak" if is_peak(until) else "off-peak") if unit == "credits" else "standard"
        if row["period"] == period and row["per_tokens"]:
            explicit = LIST_PRICES.get((row["provider"], row["model"]), ({}, ""))[0]
            multiplier = explicit.get("priority_multiplier", 1) if unit == "usd" else 1
            listings.setdefault(row["provider"], {}).setdefault(row["model"], {}).setdefault(
                unit, {})[row["token_class"]] = row["rate"] * multiplier / row["per_tokens"]
    for provider, by_model in listings.items():
        pool, _ = _pool(provider, None, ledgers=ledgers)
        targets = set(ledgers.get(provider, {}).values()) or {pool.partition(":")[0]}
        for target in sorted(targets):
            providers.setdefault(target, []).append(provider)
        if provider == "opencode-go" and is_go_peak(until):
            for model in GO_PEAK_MODELS:
                for unit, rates in by_model.get(model, {}).items():
                    by_model[model][unit] = {k: v * 2 for k, v in rates.items()}
    groups = defaultdict(list)
    for run in runs:
        if run["seat_hours"] > 0 and all(c["usage_known"] for c in run["members"]):
            role = " ".join(run["role"].replace("_", " ").casefold().split())
            groups[role].append(run)
            if run["block"] != "unknown":
                groups["block:" + run["block"]].append(run)
    profiles, context_profiles = {}, {}
    for role, members in groups.items():
        hours = sum(r["weighted_seat_hours"] for r in members)
        if hours:
            profiles[role] = {token: sum((c[token] or 0) * _weight(c["timestamp"], until)
                                        for r in members for c in r["members"]) / hours
                               for token in TOKEN_CLASSES}
            context_profiles[role] = [
                {"context_min": minimum,
                 "tokens": {token: sum((c[token] or 0) * _weight(c["timestamp"], until)
                                       for r in members for c in r["members"]
                                       if (sum(c[k] or 0 for k in ("input_uncached", "cache_read", "cache_write"))
                                           > 272000) == bool(minimum)) / hours
                            for token in TOKEN_CLASSES}}
                for minimum in (0, 272000)]
    return {"list_prices": listings, "providers": providers, "tokens_per_hour": profiles,
            "tokens_per_hour_by_context": context_profiles,
            "usd_to_native": {f"{_pool(provider, account, ledgers=ledgers)[0]}": {
                "factor": fit["points_per_api_proxy_usd"], "window": fit.get("window")}
                for (provider, account), fit in fits.items()
                if fit.get("points_per_api_proxy_usd") is not None and fit["points_per_api_proxy_usd"] > 0},
            "as_of": until, "label": "unmeasured"}


def _rates(db, rows, since, until, fits, cells=(), *, runs=None):
    runs = _runs(rows, since, until) if runs is None else runs
    grouped = defaultdict(list)
    for run in runs:
        grouped[_key(run)].append(run)
    result = [_rate_row(grouped[k], until) for k in sorted(grouped)]
    measured = list(result)
    keys = {_key(r) for r in result if r["api_usd"]["pooled_mean"]["value"] is not None}
    for cell in cells:
        prior = _fallback(db, cell, measured, runs, fits, until)
        if _key(prior) not in keys:
            result = [r for r in result if _key(r) != _key(prior)]
            result.append(prior)
            keys.add(_key(prior))
    return sorted(result, key=_key), runs


# @beacon[
#   id=allocator-telemetry@prepare_snapshot,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prepares one ordered caller snapshot with the existing overlap-window validation; shares long-window fits rates and both partitions while raw speed rows and reserve pricing remain independent.,
# ]
def prepare_snapshot(db, since, until, *, cells_since, reserve_since):
    """Prepare only this look, on the caller's existing read-only transaction.

    Read the widest required window once. Filtering retains SQL order and exact
    tap resolution per call. Pricing owns copies: raw speed members never gain
    cost fields, and the reserve retains its own interval and quota fit.
    The overlap retains _rows' existing invalid-window error even when the
    shared wider window itself is valid.
    """
    if cells_since >= until:
        raise ValueError("The start of the window must precede its end")
    raw = _rows(db, min(since, cells_since, reserve_since), until)
    fits = _pool_fits(quota_fits(db, since, until))
    long_raw = [r for r in raw if since <= r["timestamp"] < until]
    calls = _priced([dict(r) for r in long_raw], fits)
    raw_runs = _runs(long_raw, since, until, conductor_cut=False)
    by_id = {r["id"]: r for r in calls}
    runs = [{**run, "members": [by_id[r["id"]] for r in run["members"]]} for run in raw_runs]
    rates, rate_runs = _rates(db, calls, since, until, fits)
    long = {"raw": long_raw, "calls": calls, "fits": fits, "rates": rates,
            "rate_runs": rate_runs, "runs": runs, "raw_runs": raw_runs}
    long["multipliers"] = _program_multipliers(calls, rates, since, until, runs=runs)
    reserve_fits = _pool_fits(quota_fits(db, reserve_since, until))
    reserve = {"fits": reserve_fits, "calls": _priced(
        [dict(r) for r in raw if reserve_since <= r["timestamp"] < until], reserve_fits)}
    return {"long": long, "reserve": reserve,
            "priced_cells": _priced([dict(r) for r in raw if cells_since <= r["timestamp"] < until], fits)}


# @beacon[
#   id=allocator-telemetry@seat_rates,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads unchanged recency-weighted rates and the same-snapshot bootstrap using optional look-local prepared fits rows and runs; requested missing cells retain their unmeasured fallbacks.,
# ]
def seat_rates(db, since, until, *, cells=(), prepared=None):
    """Fleet prices with a seven-day half-life and no minimum-sample gate.

    Costs are weighted at call time, hours by the exact exponential integral.
    Session medians are shown both plain and recency-weighted. Pool and API
    denominators include only completely priced positive-duration runs; missing
    calls and all observed hours remain visible beside each result. The bootstrap
    captures fallback inputs for unused admitted seats on this same snapshot.
    Optional prepared inputs belong only to this caller's window and look.
    """
    if prepared is None:
        fits = _pool_fits(quota_fits(db, since, until))
        rows = _priced(_rows(db, since, until), fits)
        rates, runs = _rates(db, rows, since, until, fits, cells)
    else:
        fits, rows = prepared["fits"], prepared["calls"]
        rates, runs = (prepared["rates"], prepared["rate_runs"]) if not cells else _rates(
            db, rows, since, until, fits, cells, runs=prepared["rate_runs"])
    return _report("rates", since, until, rows=rates, half_life_days=7,
                   conductor_since=iso(max(since, PRELOAD_REWRITE_AT)),
                    fits=_fit_evidence(fits), bootstrap=pricing_bootstrap(db, runs, fits, until),
                   unresolved_level_calls=sum(r["level_basis"] == "unresolved" for r in rows))


def _fit_evidence(fits):
    return [{"provider": provider, "account": account, "window": fit["window"],
             "points_per_api_proxy_usd": fit["points_per_api_proxy_usd"],
             "intervals": len(fit["intervals"]), "rmse_points": fit["rmse_points"]}
            for (provider, account), fit in sorted(fits.items())]


# @beacon[
#   id=allocator-telemetry@role_blocks,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Lists every ledger role and codebook row against the seven design blocks with window counts, by Meta's one table keyed by row (rules.ROLE_BLOCKS; a session with no row through Meta's one derived reading of its role, marked derived); a row the table does not name stays unknown.,
# ]
def role_blocks(db, since, until):
    """Inventory every ledger role with its sessions' rows, including pairs with no calls in the window: each row's
    block by Meta's one table (``rules.ROLE_BLOCKS``), a session with none by Meta's derived reading of its role."""
    try:
        known = db.execute("SELECT DISTINCT s.seat_role, sr.row_code, s.agent, s.title FROM sessions s "
                           "LEFT JOIN session_rows sr ON sr.session_id=s.id").fetchall()
    except sqlite3.OperationalError:  # an older ledger without the session_rows view: the launch stamp's row alone
        known = db.execute("SELECT DISTINCT seat_role, stamp_row, agent, title FROM sessions").fetchall()
    calls = _rows(db, since, until)
    grouped = defaultdict(list)
    for r in calls:
        grouped[(r["role"], r["row"], r["derived"])].append(r)
    keys = set(grouped) | {(r[0] or "unknown", *role_reading(r[1], r[0], agent=r[2], title=r[3])) for r in known}
    rows = []
    for role, row, derived in sorted(keys):
        members, block = grouped.get((role, row, derived), []), role_block(row)
        rows.append({"role": role, "row": row, "derived": derived, "block": block, "calls": len(members),
                     "sessions": len({r["session_id"] for r in members}), "label": "measured",
                     "mapping": "unknown" if block == "unknown" else ("derived" if derived else "row")})
    return _report("blocks", since, until, rows=rows, blocks=list(BLOCKS))


# @beacon[
#   id=allocator-telemetry@seat_speed,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reports unchanged leg clocks and matched-hour speed from raw rows and uncut runs optionally prepared for this look; speed members remain unpriced and missing clocks stay explicit.,
# ]
def seat_speed(db, since, until, *, prepared=None):
    """One session is one leg; seat changes split its observations, not its count.

    Pair only the same role, source and provider, in the same dated UTC hour.
    There is deliberately no unmatched window-wide tokens-per-second figure.
    Matched aggregate rates use only common hours; median ratios compare each
    hour first, as in [ap:QLWOJS] F1. Work sizes are not normalised per piece.
    Prepared raw members remain distinct from every priced consumer.
    """
    calls = _rows(db, since, until) if prepared is None else prepared["raw"]
    legs, grouped = [], defaultdict(list)
    runs = (_runs(calls, since, until, conductor_cut=False) if prepared is None else prepared["raw_runs"])
    for run in runs:
        members = run["members"]
        wall = max(r["timestamp"] for r in members) - min(r["timestamp"] for r in members)
        generated = sum((r["output"] or 0) + (r["reasoning"] or 0) for r in members)
        known = sum(bool(r["usage_known"]) for r in members)
        leg = {k: run[k] for k in ("session_id", "role", "block", "seat", "model", "level")}
        leg.update(calls=len(members), wall_seconds=wall, generated_tokens=generated,
                   usage_known_calls=known, label="measured" if known == len(members) else "unmeasured")
        legs.append(leg)
        grouped[(run["role"], run["seat"])].append(leg)
    by_seat = []
    for (role, seat), members in sorted(grouped.items()):
        by_seat.append({"role": role, "seat": seat, "label": _label([m["label"] for m in members]),
                        "legs": len({m["session_id"] for m in members}), "runs": len(members),
                        "calls": sum(m["calls"] for m in members),
                        "wall_seconds": sum(m["wall_seconds"] for m in members),
                        "median_wall_seconds": _median([m["wall_seconds"] for m in members]),
                        "generated_tokens": sum(m["generated_tokens"] for m in members)})
    hours, coverage = {}, {}
    for r in calls:
        cohort = (r["role"], r["source"] or "unknown", r["provider"] or "unknown", r["seat"])
        cov = coverage.setdefault(cohort, {"calls": 0, "timed_calls": 0, "first_output_unknown_calls": 0})
        cov["calls"] += 1
        elapsed = r["streamed_duration_ms"]
        valid = bool(elapsed and elapsed > 0 and r["usage_known"] and not r["error_code"])
        if not valid:
            continue
        cov["timed_calls"] += 1
        cov["first_output_unknown_calls"] += r["first_output_ms"] is None
        hour = int(r["timestamp"] // 3600) * 3600
        h = hours.setdefault((*cohort, hour), {"calls": 0, "all_tok": 0, "all_ms": 0,
                                             "gen_tok": 0, "gen_ms": 0, "context": 0})
        generated = (r["output"] or 0) + (r["reasoning"] or 0)
        h["calls"] += 1
        h["all_tok"] += generated
        h["all_ms"] += elapsed
        stream = elapsed - (r["first_output_ms"] or 0)
        if stream > 0:
            h["gen_tok"] += generated
            h["gen_ms"] += stream
        h["context"] += r["context_tokens"] or 0
    hourly = [{"role": k[0], "source": k[1], "provider": k[2], "seat": k[3], "hour": iso(k[4]),
               "label": "measured", **h,
               "stream_tokens_per_second": h["gen_tok"] * 1000 / h["gen_ms"] if h["gen_ms"] else None,
               "call_tokens_per_second": h["all_tok"] * 1000 / h["all_ms"]}
              for k, h in sorted(hours.items())]
    cohorts = defaultdict(dict)
    for key, h in hours.items():
        if h["calls"] >= 10 and h["gen_ms"] > 0 and h["gen_tok"] > 0:
            cohorts[key[:3]].setdefault(key[3], {})[key[4]] = h
    pairs = []
    for (role, source, provider), seats in sorted(cohorts.items()):
        for left, right in combinations(sorted(seats), 2):
            common = sorted(set(seats[left]) & set(seats[right]))
            if not common:
                continue
            sides = {}
            for side, seat in (("left", left), ("right", right)):
                shared = [seats[seat][h] for h in common]
                sums = {k: sum(h[k] for h in shared) for k in ("calls", "gen_tok", "gen_ms", "all_tok", "all_ms")}
                sides[side] = {"seat": seat, **sums,
                               "stream_tokens_per_second": sums["gen_tok"] * 1000 / sums["gen_ms"],
                               "call_tokens_per_second": sums["all_tok"] * 1000 / sums["all_ms"]}
            ratios = [(seats[right][h]["gen_tok"] / seats[right][h]["gen_ms"]) /
                      (seats[left][h]["gen_tok"] / seats[left][h]["gen_ms"]) for h in common]
            pairs.append({"role": role, "source": source, "provider": provider, "label": "measured",
                          "hours": [iso(h) for h in common], "matched_hours": len(common), **sides,
                          "right_over_left_stream_ratio": _median(ratios),
                          "stream_ratio_range": [min(ratios), max(ratios)],
                          "right_over_left_call_ratio": _median([
                              (seats[right][h]["all_tok"] / seats[right][h]["all_ms"]) /
                              (seats[left][h]["all_tok"] / seats[left][h]["all_ms"]) for h in common])})
    cov_rows = [{"role": k[0], "source": k[1], "provider": k[2], "seat": k[3], **c,
                 "untimed_calls": c["calls"] - c["timed_calls"],
                 "label": "measured" if c["timed_calls"] else "unmeasured"}
                for k, c in sorted(coverage.items())]
    return _report("speed", since, until, legs=legs, by_seat=by_seat, hourly=hourly,
                   pairs=pairs, coverage=cov_rows, minimum_calls_per_seat_hour=10,
                   notes=["Leg wall clock is first call to last call, not CPU time or a claim of equal work.",
                          "Missing first-output clocks use request-to-stream-end time and are counted.",
                          "Only shared dated UTC hours enter a seat comparison; unmatched days are never pooled."])


# @beacon[
#   id=allocator-telemetry@program_multipliers,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Backcasts unchanged program seats and hours with optional look-local shared rates and uncut runs; weighted actual forecast prior and bounded multiplier bytes remain unchanged.,
# ]
def program_multipliers(db, since, until, *, programs=(), pools=(), prepared=None):
    """Seed m from the ledger, preserving the unadjusted forecast for later checks.

    k is one day of the observed fleet-predicted daily cadence: F divided by
    the exponentially weighted evidence span in days, from its first seat start
    to its last seat end. Thus a week supplies about five effective days against
    one prior day, while an hour stays close to one. No evidence gives m=1.
    The backcast uses the current fleet table (program included), not a claim of
    out-of-sample prediction. Stage 2 must store each forecast before its spend.
    The shared calculation also serves the one-off demand derivation, without
    changing this reader's partition or output. With incomplete prices, retain
    independently known A and F and calibrate m
    only on their common completely priced runs; those calibration totals and
    their missing-call counts are explicit, never presented as the whole program.
    A prepared look reuses the same rates and uncut partition, never another look.
    """
    if prepared is not None:
        if not programs and not pools:
            return prepared["multipliers"]
        return _program_multipliers(prepared["calls"], prepared["rates"], since, until,
                                    programs=programs, pools=pools, runs=prepared["runs"])
    fits = _pool_fits(quota_fits(db, since, until))
    calls = _priced(_rows(db, since, until), fits)
    rates, _ = _rates(db, calls, since, until, fits)
    return _program_multipliers(calls, rates, since, until, programs=programs, pools=pools)


def _program_multipliers(calls, rates, since, until, *, programs=(), pools=(), runs=None):
    """The multiplier calculation, shared without changing its historical runs."""
    runs = _runs(calls, since, until, conductor_cut=False) if runs is None else runs
    lookup = {_key(r): r for r in rates}
    grouped = defaultdict(list)
    for run in runs:
        if run["program"]:
            grouped[(run["program"], run["pool"])].append(run)
    for program in programs:
        for pool in pools:
            grouped.setdefault((program, pool), [])
    weighted_days = _weighted_hours(since, until, until) / 24
    result = []
    for (program, pool), members in sorted(grouped.items()):
        actual, forecast, hours, n, missing = 0.0, 0.0, 0.0, 0, 0
        known_actual, known_forecast = 0.0, 0.0
        missing_actual, missing_forecast = 0, 0
        spans = []
        for run in members:
            own = _total(run["members"], "cost", until)
            fleet = lookup.get(_key(run))
            rate = fleet["pool_units"]["pooled_mean"]["value"] if fleet else None
            known_actual += sum(c["cost"] * _weight(c["timestamp"], until)
                                for c in run["members"] if c["cost"] is not None)
            missing_actual += sum(c["cost"] is None for c in run["members"])
            can_forecast = rate is not None and run["weighted_seat_hours"] > 0
            if can_forecast:
                known_forecast += rate * run["weighted_seat_hours"]
            else:
                missing_forecast += len(run["members"])
            if own is None or rate is None or not run["weighted_seat_hours"]:
                missing += len(run["members"])
                continue
            actual += own
            # Exact weighted exposure includes every clock hour in the run,
            # including idle time. No busy-only forecast for Conductors.
            forecast += rate * run["weighted_seat_hours"]
            hours += run["seat_hours"]
            n += len(run["members"])
            spans.append((run["start"], run["end"]))
        evidence_days = (_weighted_hours(min(a for a, _ in spans), max(b for _, b in spans), until) / 24
                         if spans else 0)
        k = forecast / evidence_days if evidence_days else 0
        raw = (actual + k) / (forecast + k) if forecast + k else 1.0
        label = "measured" if n and not missing else "unmeasured" if missing else "prior"
        result.append({"program": program, "pool": pool, "unit": members[0]["unit"] if members else None,
                       "label": label, "calls": n, "seat_hours": hours, "missing_calls": missing,
                       "actual": known_actual if not missing_actual else None,
                       "forecast": known_forecast if not missing_forecast else None,
                       "known_actual": known_actual, "known_forecast": known_forecast,
                       "missing_actual_calls": missing_actual, "missing_forecast_calls": missing_forecast,
                       "calibration_actual": actual, "calibration_forecast": forecast, "k": k,
                       "m": min(4.0, max(0.25, raw)), "unbounded_m": raw,
                       "weighted_window_days": weighted_days, "weighted_evidence_days": evidence_days,
                       "forecast_basis": "unadjusted fleet backcast"})
    return _report("multipliers", since, until, rows=result, half_life_days=7)


def _demand_role(role):
    return " ".join((role or "").replace("_", " ").replace("-", " ").casefold().split())


def _demand_stretches(run, idle_split_hours, until):
    """Remove only long primary idle gaps; retain the original fleet key."""
    members = run["members"]
    groups, current = [], []
    start = run["start"]
    for member in members:
        if current:
            previous = current[-1]
            end = previous["timestamp"] + max(0, previous["duration_ms"] or 0) / 1000
            if member["timestamp"] - end > idle_split_hours * 3600:
                groups.append((start, min(run["end"], end), current))
                start, current = max(run["start"], member["timestamp"]), []
        current.append(member)
    if current:
        last = current[-1]
        end = last["timestamp"] + max(0, last["duration_ms"] or 0) / 1000
        end = min(run["end"], end) if run["end"] - end > idle_split_hours * 3600 else run["end"]
        groups.append((start, end, current))
    return [{**run, "start": a, "end": b, "members": group,
             "seat_hours": max(0, b - a) / 3600,
             "weighted_seat_hours": _weighted_hours(a, b, until)}
            for a, b, group in groups]


def _demand_inputs(db, since, until, *, excluded=(), prepared=None):
    """One native fleet table and the multiplier's own clamped figures."""
    if prepared is not None and not excluded:
        read, calls, rates = prepared["raw"], prepared["calls"], prepared["rates"]
        return calls, prepared["runs"], {
            _key(r): r["pool_units"]["pooled_mean"]["value"] for r in rates}, {
            (r["program"], r["pool"]): r["m"] for r in prepared["multipliers"]["rows"]}, {
            "calls": len(read), "sessions": len({r["session_id"] for r in read}),
            "roots": len({r["program"] for r in read if r["program"]}), "excluded_calls": 0}
    fits = _pool_fits(quota_fits(db, since, until))
    read = _rows(db, since, until)
    calls = _priced([r for r in read if r["program_root"] not in excluded and
                     r["stamp_program"] not in excluded], fits)
    rates, _ = _rates(db, calls, since, until, fits)
    multipliers = _program_multipliers(calls, rates, since, until)["rows"]
    return calls, _runs(calls, since, until, conductor_cut=False), {
        _key(r): r["pool_units"]["pooled_mean"]["value"] for r in rates}, {
        (r["program"], r["pool"]): r["m"] for r in multipliers}, {
        "calls": len(read), "sessions": len({r["session_id"] for r in read}),
        "roots": len({r["program"] for r in read if r["program"]}),
        "excluded_calls": len(read) - len(calls)}


def _demand_equivalents(run, rates, multipliers, until):
    rate = rates.get(_key(run))
    m = multipliers.get((run["program"], run["pool"]), 1.0)
    cost, weighted = _total(run["members"], "cost"), _total(run["members"], "cost", until)
    return {**run,
            "equivalent_hours": weighted / (rate * m) if weighted is not None and rate else
                                run["weighted_seat_hours"],
            "plain_equivalent_hours": cost / (rate * m) if cost is not None and rate else run["seat_hours"]}


def _demand_window_hours(runs, start, end, *, weighted=False):
    field = "equivalent_hours" if weighted else "plain_equivalent_hours"
    return sum(r[field] * max(0, min(r["end"], end) - max(r["start"], start)) /
               (r["end"] - r["start"]) for r in runs if r["end"] > r["start"])


def _demand_peak(runs, start, end):
    events = []
    for run in runs:
        a, b = max(start, run["start"]), min(end, run["end"])
        if b > a:
            events.extend(((a, 1), (b, -1)))
    count, peak = 0, 0
    for _, change in sorted(events):
        count += change
        peak = max(peak, count)
    return peak


# This is the one-off population definition, not a look-time language table.
DEMAND_DERIVATION = {
    "since": "2026-11-03T00:00:00Z", "until": "2026-11-17T00:00:00Z",
    "excluded_programs": ["[ap:SWSMP1]"],
    "primary_roles": ["implementer", "quick worker", "repair leg", "spike"],
    "bands": {"occasional": {"lower": 0, "upper": 0.5, "centre": 0.25},
              "daily": {"lower": 0.5, "upper": 2, "centre": 1.0},
              "working": {"lower": 2, "upper": 12, "centre": 6.0}},
    "thin_band_size": 5,
    "program_days": "UTC days with a primary call; equivalent hours divided by the peak of split primary spans.",
    "windows": "Whole-hour windows wholly inside each UTC day; equal weights for the band's 90th percentile.",
    "quick_life": "First call to last call timestamp over the whole ledger life before the range end.",
}


# @beacon[
#   id=allocator-telemetry@derive_demand_language,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Returns the fixed demand population preserved before any fold, or derives it from full detail when not yet preserved. Duty burst and quick Conductor evidence remain exact; no coarse daily row is substituted for per-call run clocks.,
# ]
def derive_demand_language(db):
    """Read the preserved fixed population, or reproduce it from full detail; never tune to its result."""
    from usage_db_store import state_get
    saved = state_get(db, "allocator:demand_derivation")
    if saved is not None:
        return saved
    from oc_allocator import DEFAULT_REMAINING_HOURS
    from oc_allocator_compile import LANGUAGE
    from oc_usage_db import stamp
    import inspect
    import re
    import subprocess

    definition = json.loads(json.dumps(DEMAND_DERIVATION))
    idle = DEFAULT_REMAINING_HOURS
    window = LANGUAGE["defaults"]["period_grid_hours"][0]
    definition["values_used"] = {"idle_split_hours": idle, "burst_window_hours": window,
                                 "quick_conductor_min": 0.10, "quick_conductor_max": 1,
                                 "word_burst_cap": 1, "half_life_days": HALF_LIFE / DAY,
                                 "fleet_conductor_since": iso(PRELOAD_REWRITE_AT)}
    since, until = stamp(definition["since"], 0), stamp(definition["until"], 0)
    excluded = definition["excluded_programs"]
    calls, runs, rates, multipliers, counts = _demand_inputs(db, since, until, excluded=excluded)
    primary_roles = set(definition["primary_roles"])
    primary = [_demand_equivalents(stretch, rates, multipliers, until)
               for run in runs if run["program"] and _demand_role(run["role"]) in primary_roles
               for stretch in _demand_stretches(run, idle, until)]
    grouped = defaultdict(list)
    for run in primary:
        grouped[run["program"]].append(run)
    days = sorted({(r["program"], int(r["timestamp"] // DAY) * DAY) for r in calls
                   if r["program"] and _demand_role(r["role"]) in primary_roles})
    program_days = []
    for program, day in days:
        own = grouped[program]
        peak = _demand_peak(own, day, day + DAY)
        h = _demand_window_hours(own, day, day + DAY) / max(1, peak)
        h6 = max(_demand_window_hours(own, s, s + window * 3600)
                 for s in range(day, day + DAY - int(window * 3600) + 1, 3600)) / max(1, peak)
        band = next((name for name, bounds in definition["bands"].items()
                     if h > 0 and bounds["lower"] <= h < bounds["upper"]), None)
        program_days.append({"program": program, "day": iso(day)[:10], "h": h, "h6": h6,
                             "peak_count": peak, "band": band})
    words = {"flat_out": {"program_days": 0, "median_h": 24, "p90_h6": window,
                         "d": 1, "d90_uncapped": 1, "d90": 1, "label": "stated"}}
    for word, bounds in sorted(definition["bands"].items()):
        members = [r for r in program_days if r["band"] == word]
        thin = len(members) < definition["thin_band_size"]
        h = bounds["centre"] if thin else _median([r["h"] for r in members])
        h6 = min(window, h) if thin else _weighted_quantile([(r["h6"], 1) for r in members], 0.9)
        d, raw = h / 24, max(h / 24, h6 / window)
        words[word] = {"program_days": len(members), "median_h": h, "p90_h6": h6,
                       "d": d, "d90_uncapped": raw, "d90": min(1, raw),
                       "label": "prior (thin band)" if thin else "stated"}

    # The quick population is selected in P, but its life starts at its first
    # ledger call, not at the beginning of P. The end stays fixed for reproduction.
    first = db.execute("SELECT min(timestamp) FROM calls WHERE timestamp<?", (until,)).fetchone()[0]
    life_calls = _rows(db, min(since, first), until) if first is not None else []
    life_calls = _priced([r for r in life_calls if r["program_root"] not in excluded and
                          r["stamp_program"] not in excluded], _pool_fits(quota_fits(db, since, until)))
    roles = defaultdict(set)
    for r in calls:
        if r["program"]:
            roles[r["program"]].add(_demand_role(r["role"]))
    quick_roots = sorted(p for p, rs in roles.items() if "quick worker" in rs and "implementer" not in rs)
    life_runs = _runs(life_calls, min(since, first) if first is not None else since, until, conductor_cut=False)
    quick = []
    for program in quick_roots:
        own_calls = [r for r in life_calls if r["program"] == program]
        life = (max(r["timestamp"] for r in own_calls) - min(r["timestamp"] for r in own_calls)) / 3600
        conductors = [_demand_equivalents(r, rates, multipliers, until) for r in life_runs
                      if r["program"] == program and _demand_role(r["role"]) == "conductor"]
        hc = sum(r["plain_equivalent_hours"] for r in conductors)
        quick.append({"program": program, "life_hours": life, "conductor_equivalent_hours": hc,
                      "ratio": hc / life if life > 0 else None})
    raw = _median([r["ratio"] for r in quick if r["ratio"] is not None])
    prior = max(0.10, min(1, raw)) if raw is not None else 0.10
    # Capture the actual two SQL texts from their owner rather than maintaining
    # copies that could drift. Other reader queries and fits are recorded too.
    queries = re.findall(r'"""(.*?)"""', inspect.getsource(_rows), re.S)
    # A published runtime snapshot is not a Git checkout: its folder name is the commit.
    from published_source import commit_from_cmdline
    commit = commit_from_cmdline([str(Path(__file__).resolve())]) or subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent, text=True).strip()
    return {"schema": "allocator-demand-derivation/1", "since": definition["since"],
            "until": definition["until"], "code_commit": commit, "definition": definition,
            "queries": {"rows": [q.strip() for q in queries],
                        "range_parameters": [since, until],
                        "quick_life_start": "SELECT min(timestamp) FROM calls WHERE timestamp<?",
                        "quick_life_parameters": [min(since, first) if first is not None else since, until],
                        "quota_fits": "usage_db_report.quota_fits on the same fourteen-day snapshot"},
            "counts": {**counts, "population_calls": len(calls),
                       "population_sessions": len({r["session_id"] for r in calls}),
                       "population_roots": len(roles), "program_days": len(program_days),
                       "primary_calls": sum(_demand_role(r["role"]) in primary_roles and bool(r["program"])
                                            for r in calls),
                       "excluded_primary_role_calls": {
                           role: sum(_demand_role(r["role"]) == role and bool(r["program"]) for r in calls)
                           for role in ("prose worker", "repair")},
                       "quick_life_calls": len(life_calls)},
            "words": words, "program_days": program_days,
            "quick_conductor": {"raw_median": raw, "prior": prior, "population_count": len(quick),
                                "ratio_count": sum(r["ratio"] is not None for r in quick),
                                "note": "The clamped prior is the figure A3 copies; the raw median is evidence.",
                                "population": quick}}


def _demand_exposure(timeline, since, until):
    """Build the allocator's half-hour exposure segments, never filling a gap."""
    entries = sorted(((float(t), float(lines)) for t, lines in timeline), key=lambda pair: pair[0])
    first = next((t for t, lines in entries if lines > 0), None)
    start = max(since, first) if first is not None else until
    segments = []
    for index, (t, lines) in enumerate(entries):
        end = min(until, t + 1800, entries[index + 1][0] if index + 1 < len(entries) else until)
        a, b = max(start, t), end
        if lines > 0 and b > a:
            segments.append((a, b, lines))
    return start, segments, entries[-1][1] if entries else 0


def _demand_exposure_hours(segments, start, end, *, until=None, conductor=False):
    total = 0.0
    for a, b, lines in segments:
        a, b = max(a, start), min(b, end)
        if b > a:
            total += (1 if conductor else lines) * (
                _weighted_hours(a, b, until) if until is not None else (b - a) / 3600)
    return total


# @beacon[
#   id=allocator-telemetry@program_demand,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Measures unchanged demand and guard figures on the caller snapshot using optional look-local fleet rates multipliers and uncut runs; primary idle gaps and unexposed time remain excluded.,
# ]
def program_demand(db, since, until, *, programs, exposure, prepared=None) -> dict:
    """Rev 3 demand figures before the guard, with one exposed day of prior.

    Words and constants come only from each compiled block. Missing program
    inputs leave that program on its prior through the caller, not an exception
    that loses every program's telemetry. No report is cached between looks.
    Prepared inputs reuse only this snapshot's raw fleet calculation.
    """
    selected = {}
    for key in sorted(programs):
        try:
            program = programs[key]
            prior, constants = program["prior"], program["constants"]
            values = {name: float(prior[name]) for name in ("d", "d90", "conductor")}
            values["label"] = prior["label"]
            numbers = {name: float(constants[name]) for name in (
                "burst_floor_hours", "burst_window_hours", "conductor_min",
                "duty_min", "idle_split_hours", "prior_weight_days")}
            primary = {_demand_role(r) for r in program["primary_roles"]}
            conductor = {_demand_role(r) for r in program["conductor_roles"]}
            selected[key] = (program.get("root"), primary, conductor, values, numbers)
        except (KeyError, TypeError, ValueError):
            continue
    if not selected:
        return {}
    _, runs, rates, multipliers, _ = _demand_inputs(db, since, until, prepared=prepared)
    report = {}
    for key, (root, primary_roles, conductor_roles, prior, constants) in selected.items():
        primary = [_demand_equivalents(stretch, rates, multipliers, until)
                   for run in runs if root and run["program"] == root and
                   _demand_role(run["role"]) in primary_roles
                   for stretch in _demand_stretches(run, constants["idle_split_hours"], until)]
        conductors = [_demand_equivalents(run, rates, multipliers, until)
                      for run in runs if root and run["program"] == root and
                      _demand_role(run["role"]) in conductor_roles]
        first, segments, last = _demand_exposure(exposure.get(key, []), since, until)
        e = _demand_exposure_hours(segments, first, until, until=until)
        ec = _demand_exposure_hours(segments, first, until, until=until, conductor=True)
        days = ec / 24
        h = _demand_window_hours(primary, first, until, weighted=True)
        hc = _demand_window_hours(conductors, first, until, weighted=True)
        prior_days = constants["prior_weight_days"]
        e0, ec0 = (prior_days * e / days, prior_days * ec / days) if days else (0, 0)
        duty = min(1, max(constants["duty_min"], (h + prior["d"] * e0) / (e + e0) if e else prior["d"]))
        conductor = min(1, max(constants["conductor_min"],
                              (hc + prior["conductor"] * ec0) / (ec + ec0) if ec else prior["conductor"]))
        window = constants["burst_window_hours"] * 3600
        windows = []
        for s in range(math.ceil(first / 3600) * 3600, math.floor((until - window) / 3600) * 3600 + 1, 3600):
            ew = _demand_exposure_hours(segments, s, s + window)
            if ew >= 1:
                hw = _demand_window_hours(primary, s, s + window)
                windows.append((min(1, hw / ew), _weight(s + window, until)))
        q, n = _weighted_quantile(windows, .9), len(windows)
        burst = min(1, max(duty, (n * (q if q is not None else 0) + 24 * prior_days * prior["d90"]) /
                               (n + 24 * prior_days)))
        g = _demand_window_hours(primary, until - window, until)
        threshold = max(max(burst, duty) * last * constants["burst_window_hours"],
                        constants["burst_floor_hours"] * last)
        label = "measured" if days >= 1 else prior["label"]
        report[key] = {"duty": duty, "duty_label": label, "burst": burst, "burst_label": label,
                       "conductor": conductor, "conductor_label": label,
                       "guard": {"tripped": g > threshold, "last_6h_line_hours": g,
                                 "threshold_line_hours": threshold},
                       "evidence": {"exposure_line_hours": e, "evidence_days": days, "windows": n},
                       "measures": {"H": h, "Hc": hc, "Ec": ec, "q": q, "L_last": last}}
    return report


def _demand_state_inputs(program_filter):
    """Read the latest look's registered problem artifact and typed queue ledgers through Room, never a state file."""
    from engine.alloc import CoverageError
    from engine.room import Room
    programs, exposure = {}, {}
    try:
        room = Room.open()
    except CoverageError:
        raise
    except (OSError, sqlite3.Error, StoreError):
        return {}, {}
    try:
        loop_data = room.allocator_loop_state().get("data") or {}
        look_id = (loop_data.get("look") or {}).get("last_look_id")
        if not look_id:
            return {}, {}
        artifacts = ((room.allocator_artifacts(look_id=look_id, artifact_kind="problem_input",
                                               limit=1).get("data") or {}).get("items") or [])
        if not artifacts:
            return {}, {}
        try:
            problem = json.loads(Path(artifacts[0]["path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CoverageError(f"registered problem_input artifact unreadable: {error}") from error
        queue_items = (room.allocator_queue().get("data") or {}).get("items") or []
    finally:
        room.store.close()
    ledgers = {}
    for row in queue_items:
        exposures = row.get("demand_exposure")
        if not isinstance(exposures, list):
            try:
                exposures = json.loads(row.get("demand_exposure_json") or "[]")
            except (TypeError, ValueError):
                exposures = []
        for key in (row.get("queue_key"), row.get("program")):
            if key:
                ledgers[key] = exposures
    for program in problem.get("programs", []):
        demand = program.get("demand")
        key, root = program.get("key"), program.get("program")
        if not demand or not key or (program_filter and program_filter not in (key, root)):
            continue
        ladders = program.get("ladders", {})
        conductor_roles = next((ladder.get("roles", []) for ladder in ladders.values()
                                if any(_demand_role(r) == "conductor" for r in ladder.get("roles", []))), [])
        programs[key] = {"root": root, "primary_roles": ladders.get("implementers", {}).get("roles", []),
                         "conductor_roles": conductor_roles, "prior": demand.get("prior", {}),
                         "constants": demand.get("constants", {})}
        exposure[key] = ledgers.get(key, ledgers.get(root, []))
    return programs, exposure


def _daily(db, since, until, *, outside=False, prepared=None):
    fits = _pool_fits(quota_fits(db, since, until)) if prepared is None else prepared["fits"]
    calls = _priced(_rows(db, since, until), fits) if prepared is None else prepared["calls"]
    grouped = defaultdict(list)
    for r in calls:
        if outside:
            if r["provider"] != "anthropic" or r["program"]:
                continue
        elif not r["program"]:
            continue
        grouped[(int(r["timestamp"] // DAY) * DAY, r["program"], r["pool"], r["unit"])].append(r)
    result = []
    for (day, program, pool, unit), members in sorted(grouped.items()):
        conductor = [r for r in members if r["block"] == "conductor"]
        row = {"day": iso(day)[:10], "program": program, "pool": pool, "unit": unit, "calls": len(members),
               "sessions": len({r["session_id"] for r in members})}
        for field, name in (("api", "api_usd"), ("cost", "pool_units")):
            total = _total(members, field)
            share = _total(conductor, field) if conductor else 0
            row[name] = _figure(total, len(members),
                                known_subtotal=sum(r[field] or 0 for r in members),
                                missing_calls=sum(r[field] is None for r in members))
            row[f"conductor_{name}"] = _figure(share, len(conductor))
            row[f"conductor_share_{name}"] = _figure(share / total if total and share is not None else
                                                     0 if total == 0 and share == 0 else None,
                                                     len(members))
        row["label"] = _label([row[k]["label"] for k in ("api_usd", "pool_units")])
        row["roles"] = sorted({r["role"] for r in members})
        row["unknown_ownership_calls"] = sum(r["attribution"] in (None, "", "unattributed", "unknown")
                                              for r in members)
        result.append(row)
    return result, fits


# @beacon[
#   id=allocator-telemetry@program_daily_costs,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reports each UTC program day and pool in native units and API dollars including the Conductor total and share; incomplete prices remain explicit.,
# ]
def program_daily_costs(db, since, until):
    """Actual spend, all seats included; no post-rewrite cut on historical costs."""
    rows, fits = _daily(db, since, until)
    return _report("costs", since, until, rows=rows, fits=_fit_evidence(fits), timezone="UTC")


# @beacon[
#   id=allocator-telemetry@daily_reserve,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Compares unchanged outside-program spend with the fleet-wide reserve using its own interval fit and pricing even when raw rows were shared for this look.,
# ]
def daily_reserve(db, since, until, *, prepared=None):
    """Every Claude call without program ownership counts, regardless of role.

    Include Managers, native children, forks, forklift agents and quick workers.
    A program stamp overrides missing inferred ownership. Dollars and points
    retain their own coverage; an unknown fit never manufactures zero points.
    Prepared reserve rows use this interval's fit, never the long-window prices.
    """
    rows, fits = _daily(db, since, until, outside=True, prepared=prepared)
    result = []
    for day in range(int(since // DAY) * DAY, math.ceil(until / DAY) * DAY, DAY):
        members = [r for r in rows if r["day"] == iso(day)[:10]]
        n = sum(r["calls"] for r in members)
        values = {}
        for name in ("api_usd", "pool_units"):
            amounts = [r[name]["value"] for r in members]
            values[name] = _figure(sum(amounts) if all(v is not None for v in amounts) else None, n,
                                   known_subtotal=sum(r[name]["known_subtotal"] for r in members),
                                   missing_calls=sum(r[name]["missing_calls"] for r in members))
        points = values.pop("pool_units")
        result.append({"day": iso(day)[:10], "calls": n, "label": _label([points["label"], values["api_usd"]["label"]]),
                       "points": points, **values, "reserve_points": 10,
                       "points_against_reserve": _figure(points["value"] - 10
                                                         if points["value"] is not None else None, n),
                       "partial_day": since > day or until < day + DAY,
                       "accounts": members})
    return _report("reserve", since, until, rows=result, fits=_fit_evidence(fits), timezone="UTC",
                   reserve_points_per_day=10,
                   notes=["Ten points is fleet-wide, not ten per Claude login.",
                          "API dollars are list-price proxies; points are conditional meter-fit estimates."])


# @beacon[
#   id=allocator-telemetry@store_multiplier_snapshot,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Explicitly creates an additive allocator forecast table and stores A F k and m together in the caller's database; never invoked by the read-only telemetry CLI.,
# ]
def store_multiplier_snapshot(db, report):
    """Opt-in storage for Stage 2's allocator DB; tests use a temporary DB only.

    The caller owns the transaction. Keep this separate from the live usage
    ledger: call before/after a look on allocator state, not during telemetry.
    """
    db.execute("""CREATE TABLE IF NOT EXISTS allocator_multiplier_snapshots (
        since TEXT NOT NULL, until TEXT NOT NULL, program TEXT NOT NULL, pool TEXT NOT NULL,
        actual REAL, forecast REAL, k REAL NOT NULL, m REAL NOT NULL, label TEXT NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY (since,until,program,pool))""")
    before = db.total_changes
    for row in report["rows"]:
        db.execute("""INSERT INTO allocator_multiplier_snapshots VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(since,until,program,pool) DO NOTHING""",
                   (report["since"], report["until"], row["program"], row["pool"],
                    row["actual"], row["forecast"], row["k"], row["m"], row["label"],
                    json.dumps(row, sort_keys=True)))
    return {"stored_rows": db.total_changes - before}


def _render(report, kind):
    lines = [f"ALLOCATOR TELEMETRY · {kind} · {report['since']} to {report['until']}"]
    if kind == "demand":
        for key, row in sorted(report["programs"].items()):
            guard = row["guard"]
            lines.append(
                f"{key} · duty {row['duty']:.4g} ({row['duty_label']}, "
                f"{row['evidence']['evidence_days']:.3g} evidence days) · "
                f"burst {row['burst']:.4g} ({row['burst_label']}) · "
                f"the Conductor figure {row['conductor']:.4g} ({row['conductor_label']})" +
                (f" · the guard tripped: {guard['last_6h_line_hours']:.3g} line-hours in the last "
                 f"six hours exceed {guard['threshold_line_hours']:.3g}; planned as flat_out."
                 if guard["tripped"] else ""))
        if not report["programs"]:
            lines.append("No matching program carries a demand: section." if report.get("program_filter") else
                         "No program carries a demand: section yet.")
    elif kind == "rates":
        lines.append("role | seat | pool | context | label | seat-hours | pooled units/h | median units/h | pooled API USD/h")
        for r in report["rows"]:
            lines.append(" | ".join(map(str, (r["role"], r["seat"], r["pool"], r["band"], r["label"],
                round(r["seat_hours"], 3), r["pool_units"]["pooled_mean"]["value"],
                r["pool_units"]["session_median"]["value"], r["api_usd"]["pooled_mean"]["value"]))))
    elif kind == "speed":
        for r in report["by_seat"]:
            lines.append(f"{r['role']} · {r['seat']} · {r['label']} · {r['legs']} legs · "
                         f"{r['wall_seconds']:.1f} wall seconds · {r['generated_tokens']} generated tokens")
        for r in report["pairs"]:
            lines.append(f"{r['role']} · {r['right']['seat']} / {r['left']['seat']} · measured · "
                         f"{r['matched_hours']} shared UTC hours · streaming {r['right_over_left_stream_ratio']:.3f}× · "
                         f"including first output {r['right_over_left_call_ratio']:.3f}×")
        for c in report["coverage"]:
            lines.append(f"{c['source']} · {c['role']} · {c['seat']} · "
                         f"{c['timed_calls']} timed / {c['calls']} calls · {c['untimed_calls']} untimed")
    elif kind == "blocks":
        lines.extend(f"{r['role']} · {r['row']}{' (derived)' if r['derived'] else ''} → {r['block']} · "
                     f"{r['calls']} calls · {r['sessions']} sessions" for r in report["rows"])
    elif kind == "multipliers":
        lines.extend(f"{r['program']} · {r['pool']} · {r['label']} · {r['calls']} calls · "
                     f"A {r['actual']} · F {r['forecast']} · k {r['k']:.4g} · m {r['m']:.4g}"
                     for r in report["rows"])
    elif kind == "costs":
        lines.extend(f"{r['day']} · {r['program']} · {r['pool']} · {r['label']} · "
                     f"API USD {r['api_usd']['value']} · {r['unit']} {r['pool_units']['value']} · "
                     f"Conductor share {r['conductor_share_api_usd']['value']}" +
                     (f" · known API USD {r['api_usd']['known_subtotal']} · "
                      f"{r['api_usd']['missing_calls']} calls without dollar prices"
                      if r["api_usd"]["missing_calls"] else "")
                     for r in report["rows"])
    elif kind == "reserve":
        lines.extend(f"{r['day']} · {r['label']} · {r['calls']} calls · "
                     f"{r['points']['value']} / 10 points · API USD {r['api_usd']['value']}"
                     + (f" · known points {r['points']['known_subtotal']} · "
                        f"{r['points']['missing_calls']} calls without point prices"
                        if r["points"]["missing_calls"] else "")
                     + (f" · known API USD {r['api_usd']['known_subtotal']} · "
                        f"{r['api_usd']['missing_calls']} calls without dollar prices"
                        if r["api_usd"]["missing_calls"] else "")
                     + (" · partial day" if r["partial_day"] else "") for r in report["rows"])
    lines.extend(report.get("notes", []))
    return "\n".join(lines) + "\n"


def _command(args):
    from engine.alloc import CoverageError
    from oc_usage_db import stamp
    try:
        until = stamp(args.until, time.time()) if args.until else time.time()
        since = stamp(args.since, until)
        if since >= until:
            raise ValueError("--since must precede --until")
        path = Path(args.db).expanduser().resolve()
        # Never usage_db_store.connect: it migrates schema and writes pragmas.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")  # One read snapshot while the ledger builder continues.
            readers = {"rates": seat_rates, "speed": seat_speed, "blocks": role_blocks,
                       "multipliers": program_multipliers, "costs": program_daily_costs, "reserve": daily_reserve}
            if args.figure == "demand":
                if args.derive:
                    report = derive_demand_language(db)
                else:
                    programs, exposure = _demand_state_inputs(args.program)
                    report = program_demand(db, since, until, programs=programs, exposure=exposure)
            else:
                report = readers[args.figure](db, since, until)
    except CoverageError as exc:
        import sys
        print(f"oc.sh allocator telemetry: {exc}", file=sys.stderr)
        return 5
    except (sqlite3.Error, OSError, ValueError) as exc:
        import sys
        print(f"oc.sh allocator telemetry: {exc}", file=sys.stderr)
        return 2
    as_json = args.json or (args.figure == "demand" and args.derive)
    rendered = (_report("demand", since, until, programs=report, program_filter=args.program)
                if args.figure == "demand" and not args.derive else report)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if as_json else
          _render(rendered, args.figure), end="\n" if as_json else "")
    return 0


def add_verb(verbs, read_options):
    """The Stage 1 verb hook; no solver dependency or live read at import time."""
    parser = verbs.add_parser("telemetry", help="read-only prices, speed, program costs, daily reserve and demand")
    parser.add_argument("figure", choices=("rates", "speed", "multipliers", "costs", "reserve", "blocks", "demand"))
    parser.add_argument("--program", help="one program key or root for the demand figure")
    parser.add_argument("--derive", action="store_true", help="derive the fixed demand words and quick Conductor prior as JSON")
    parser.add_argument("--json", action="store_true", help="print labelled figures and their evidence as JSON")
    parser.add_argument("--since", default="14d", help="duration or inclusive ISO timestamp (default 14d)")
    parser.add_argument("--until", help="exclusive ISO timestamp; default now")
    parser.add_argument("--db", default=os.environ.get("OC_USAGE_DB", str(DEFAULT_DB)),
                        help="usage ledger path, opened read-only without migrations")
    parser.set_defaults(handler=_command)
