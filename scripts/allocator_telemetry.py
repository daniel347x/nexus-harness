"""Read-only allocator telemetry over declared usage.sqlite ledger facts on schema version 9.

Public readers take a read-only SQLite connection and an inclusive/exclusive UTC
window. They never migrate, write, create private tables, consult ambient caches
or environment overrides, infer effort or accounts, or synthesize missing rates.
Absent recorded fields report ``"not recorded"`` and missing computed figures
report ``value=None`` with ``label="not known"``.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from itertools import combinations
import json
import math
from pathlib import Path
import sqlite3
import statistics
import sys
import time

from usage_db_report import (
    PRELOAD_REWRITE_AT,
    _pool_fits,
    iso,
    quota_fits,
    rate_band,
)
from usage_db_store import DEFAULT_DB

DAY = 86400
HALF_LIFE = 7 * DAY
DECAY = math.log(2) / HALF_LIFE
NOT_RECORDED = "not recorded"
NOT_KNOWN = "not known"
CONDUCTOR_ROLES = frozenset({"Conductor", "conductor"})


# @beacon[
#   id=allocator-telemetry@seat_key,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Builds or parses the shared route-free model@level seat key using opaque ledger model ids and explicit thinking levels; Fast remains a separate model.,
# ]
def seat_key(model, level=None):
    """Build model@level, or parse one key to (model, level) when level is omitted.

    Ledger model ids are opaque: no route stripping, aliases, or Fast folding.
    """
    if level is None:
        model, sep, level = model.rpartition("@")
        if not sep:
            raise ValueError("A seat key must be model@level")
        return seat_key(model, level).rsplit("@", 1)[0], level
    if not model or not level or any(c.isspace() or c == "@" for c in model + level):
        raise ValueError("A seat needs a model id and a thinking level, without spaces or @")
    return f"{model}@{level}"


def _clean_text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _seat_from_recorded(raw_model: str | None, raw_level: str | None) -> str:
    if (
        raw_model is not None
        and raw_level is not None
        and not any(c.isspace() or c == "@" for c in raw_model + raw_level)
    ):
        return seat_key(raw_model, raw_level)
    return f"{raw_model or NOT_RECORDED}@{raw_level or NOT_RECORDED}"


def _is_conductor(row: dict) -> bool:
    return row["role"] in CONDUCTOR_ROLES


def _weight(stamp, until):
    return math.exp((stamp - until) * DECAY)


def _weighted_hours(start, end, until):
    return max(0, (_weight(end, until) - _weight(start, until)) / DECAY / 3600)


def _label(values):
    order = {NOT_KNOWN: 0, "prior": 1, "measured": 2}
    return min(values, key=lambda v: order.get(v, 0))


def _figure(value, calls=0, seat_hours=0, label=None, **evidence):
    return {
        "value": value,
        "label": label or ("measured" if value is not None else NOT_KNOWN),
        "calls": calls,
        "seat_hours": seat_hours,
        **evidence,
    }


def _report(kind, since, until, **contents):
    if since >= until:
        raise ValueError("The start of the window must precede its end")
    return {
        "schema": f"allocator-telemetry-{kind}/1",
        "since": iso(since),
        "until": iso(until),
        **contents,
    }


# @beacon[
#   id=allocator-telemetry@_ledger_accounts,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads ledger provider and account identities from the validated fixed-path subscriptions registry, returning ({}, "no_registry") when absent and raising RegistryError or OSError loudly on malformed or unreadable files.,
# ]
def _ledger_accounts(path=None) -> tuple[dict[str, dict[str, str]], str]:
    """Provider to exact ledger labels and ids; fixed registry file only, never credentials."""
    import oc_subscriptions as subscriptions

    target = subscriptions.registry_path(path)
    try:
        accounts, present = subscriptions._validate_file(target)
    except FileNotFoundError:
        return {}, "no_registry"
    if not present:
        return {}, "no_registry"
    providers: dict[str, dict[str, str]] = {}
    for account in accounts:
        if account.provider == "ledger":
            for provider in account.settings.get("providers", []):
                providers.setdefault(provider, {})[account.label] = account.id
    return providers, "ok"


def _pool(provider, account, *, ledgers=None):
    if ledgers is None:
        ledgers, _ = _ledger_accounts()
    clean_provider = _clean_text(provider)
    clean_account = _clean_text(account)
    label = clean_account if clean_account is not None else NOT_RECORDED
    if clean_provider in ledgers or clean_provider == "opencode-go":
        entries = ledgers.get(clean_provider, {})
        identity = entries.get(clean_account) if clean_account is not None else None
        identity = identity or (clean_account if clean_account in entries.values() else None)
        return identity or f"ledger:{label}", "usd"
    if clean_provider == "zai-coding-plan":
        return f"zai:{label}", "credits"
    if clean_provider == "kimi-code-plan-global":
        return f"kimi:{label}", "points"
    names = {
        "anthropic": "claude",
        "openai": "chatgpt",
        "xai": "grok",
        "openrouter": "openrouter",
    }
    name = names.get(clean_provider, clean_provider or NOT_RECORDED)
    return f"{name}:{label}", "usd" if clean_provider == "openrouter" else "points"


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
    account = _clean_text(row.get("billing_account"))
    if account is None:
        return api, None
    fit = fits.get((row["provider"], account), {})
    slope = fit.get("points_per_api_proxy_usd")
    return api, api * slope if api is not None and slope is not None and slope > 0 else None


def _rows(db, since, until, *, ledgers=None):
    if since >= until:
        raise ValueError("The start of the window must precede its end")
    query = """
        SELECT c.*, s.seat_role, s.program_root, s.attribution, s.attribution_kind,
               sr.row_code AS row_code
        FROM calls c
        LEFT JOIN sessions s ON s.id = c.session_id
        LEFT JOIN session_rows sr ON sr.session_id = c.session_id
        WHERE c.timestamp >= ? AND c.timestamp < ?
        ORDER BY c.session_id, c.timestamp, c.id
    """
    rows = [dict(r) for r in db.execute(query, (since, until))]
    if ledgers is None:
        ledgers, _ = _ledger_accounts()
    for r in rows:
        raw_model = _clean_text(r["model"])
        raw_level = _clean_text(r["thinking_level"])
        r["model"] = raw_model or NOT_RECORDED
        r["level"] = raw_level or NOT_RECORDED
        r["level_basis"] = "call" if raw_level is not None else NOT_RECORDED
        r["seat"] = _seat_from_recorded(raw_model, raw_level)
        r["role"] = _clean_text(r["seat_role"]) or NOT_RECORDED
        r["row_code"] = _clean_text(r["row_code"]) or NOT_RECORDED
        raw_program = _clean_text(r["program_root"])
        attr_kind = _clean_text(r["attribution_kind"])
        r["ownership_root"] = raw_program or NOT_RECORDED
        if raw_program is not None and (attr_kind is None or attr_kind == "program"):
            r["program"] = raw_program
        else:
            r["program"] = NOT_RECORDED
        r["pool"], r["unit"] = _pool(r["provider"], r["billing_account"], ledgers=ledgers)
    return rows


def _priced(rows, fits):
    for r in rows:
        r["api"], r["cost"] = _money(r, fits)
    return rows


def _runs(rows, since, until, *, conductor_cut=True):
    """Partition each session at seat/pool changes without inventing legs.

    A run's context band is its median call context, as in usage_db_report.
    Idle spans belong to the preceding seat. Final recorded duration is included
    for rates, but not in the separate first-call-to-last-call speed figure.
    """
    sessions = defaultdict(list)
    for r in rows:
        if conductor_cut and _is_conductor(r) and r["timestamp"] < PRELOAD_REWRITE_AT:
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
            end = (
                parts[i + 1][1][0]["timestamp"]
                if i + 1 < len(parts)
                else max(r["timestamp"] + max(0, r["duration_ms"] or 0) / 1000 for r in members)
            )
            start, end = max(since, start), min(until, end)
            contexts = [r["context_tokens"] for r in members if r["context_tokens"] is not None]
            role, seat, pool, provider = identity
            result.append({
                "session_id": sid,
                "role": role,
                "row_code": members[0]["row_code"],
                "seat": seat,
                "model": members[0]["model"],
                "level": members[0]["level"],
                "provider": _clean_text(provider) or NOT_RECORDED,
                "pool": pool,
                "unit": members[0]["unit"],
                "band": rate_band(statistics.median(contexts)) if contexts else NOT_RECORDED,
                "start": start,
                "end": end,
                "seat_hours": max(0, end - start) / 3600,
                "weighted_seat_hours": _weighted_hours(start, end, until),
                "program": members[0]["program"],
                "members": members,
            })
    return result


def _total(members, field, until=None):
    values = [r[field] for r in members]
    return (
        sum(
            v * (_weight(r["timestamp"], until) if until is not None else 1)
            for r, v in zip(members, values)
        )
        if values and all(v is not None for v in values)
        else None
    )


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
    return None


def _rate_row(runs, until):
    sample = runs[0]
    row = {
        k: sample[k]
        for k in ("role", "row_code", "seat", "model", "level", "provider", "pool", "unit", "band")
    }
    row.update(
        sessions=len({r["session_id"] for r in runs}),
        runs=len(runs),
        calls=sum(len(r["members"]) for r in runs),
        seat_hours=sum(r["seat_hours"] for r in runs),
        weighted_seat_hours=sum(r["weighted_seat_hours"] for r in runs),
    )
    for field, name in (("api", "api_usd"), ("cost", "pool_units")):
        usable = [
            (r, _total(r["members"], field), _total(r["members"], field, until))
            for r in runs
            if r["seat_hours"] > 0
        ]
        usable = [(r, cost, weighted) for r, cost, weighted in usable if cost is not None]
        hours = sum(r["seat_hours"] for r, _, _ in usable)
        weighted_hours = sum(r["weighted_seat_hours"] for r, _, _ in usable)
        n = sum(len(r["members"]) for r, _, _ in usable)
        sessions = defaultdict(list)
        for run, cost, _ in usable:
            sessions[run["session_id"]].append((run, cost))
        values = [
            (
                sum(cost for _, cost in parts) / sum(r["seat_hours"] for r, _ in parts),
                _weight(max(r["end"] for r, _ in parts), until),
            )
            for parts in sessions.values()
        ]
        row[name] = {
            "pooled_mean": _figure(
                sum(cost for _, _, cost in usable) / weighted_hours if weighted_hours else None,
                n,
                hours,
                weighted_seat_hours=weighted_hours,
            ),
            "session_median": _figure(_median([v for v, _ in values]), n, hours, sessions=len(values)),
            "recency_weighted_session_median": _figure(
                _weighted_median(values), n, hours, sessions=len(values)
            ),
            "missing_calls": row["calls"] - n,
        }
    row["label"] = _label([row[n]["pooled_mean"]["label"] for n in ("api_usd", "pool_units")])
    row["level_basis"] = sorted({r["level_basis"] for run in runs for r in run["members"]})
    return row


def _missing_rate_row(cell, *, ledgers):
    role = _clean_text(cell.get("role")) or NOT_RECORDED
    raw_model = _clean_text(cell.get("model"))
    raw_level = _clean_text(cell.get("level"))
    provider = _clean_text(cell.get("provider")) or NOT_RECORDED
    pool, unit = _pool(cell.get("provider"), cell.get("account"), ledgers=ledgers)
    band = _clean_text(cell.get("band")) or NOT_RECORDED

    def _empty_metrics():
        return {
            "pooled_mean": _figure(None, label=NOT_KNOWN),
            "session_median": _figure(None, label=NOT_KNOWN),
            "recency_weighted_session_median": _figure(None, label=NOT_KNOWN),
            "missing_calls": 0,
        }

    return {
        "role": role,
        "row_code": NOT_RECORDED,
        "seat": _seat_from_recorded(raw_model, raw_level),
        "model": raw_model or NOT_RECORDED,
        "level": raw_level or NOT_RECORDED,
        "provider": provider,
        "pool": pool,
        "unit": unit,
        "band": band,
        "sessions": 0,
        "runs": 0,
        "calls": 0,
        "seat_hours": 0,
        "weighted_seat_hours": 0,
        "api_usd": _empty_metrics(),
        "pool_units": _empty_metrics(),
        "label": NOT_KNOWN,
        "level_basis": [],
    }


def _key(row):
    return tuple(row[k] for k in ("role", "seat", "provider", "pool", "band"))


def _rates(rows, since, until, cells=(), *, ledgers=None):
    runs = _runs(rows, since, until)
    grouped = defaultdict(list)
    for run in runs:
        grouped[_key(run)].append(run)
    result = [_rate_row(grouped[k], until) for k in sorted(grouped)]
    keys = {_key(r) for r in result}
    for cell in cells:
        missing = _missing_rate_row(cell, ledgers=ledgers)
        if _key(missing) not in keys:
            result.append(missing)
            keys.add(_key(missing))
    return sorted(result, key=_key), runs


def _fit_evidence(fits):
    return [
        {
            "provider": provider,
            "account": account,
            "window": fit["window"],
            "points_per_api_proxy_usd": fit["points_per_api_proxy_usd"],
            "intervals": len(fit["intervals"]),
            "rmse_points": fit["rmse_points"],
        }
        for (provider, account), fit in sorted(fits.items())
    ]


# @beacon[
#   id=allocator-telemetry@seat_rates,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read-only recency-weighted fleet seat rates over recorded ledger calls and quota fits; requested cells without history report label="not known" and value=None with zero donor-role, list-price, or cache synthesis.,
# ]
def seat_rates(db, since, until, *, cells=()):
    """Fleet rates with a seven-day half-life and no minimum-sample gate.

    Costs are weighted at call time, hours by the exact exponential integral.
    Session medians are shown both plain and recency-weighted. Requested cells
    without measured history stay visible as ``not known`` (``value=None``).
    """
    ledgers, registry_status = _ledger_accounts()
    fits = _pool_fits(quota_fits(db, since, until))
    rows = _priced(_rows(db, since, until, ledgers=ledgers), fits)
    rates, _ = _rates(rows, since, until, cells, ledgers=ledgers)
    return _report(
        "rates",
        since,
        until,
        rows=rates,
        half_life_days=7,
        conductor_since=iso(max(since, PRELOAD_REWRITE_AT)),
        fits=_fit_evidence(fits),
        registry_status=registry_status,
        unresolved_level_calls=sum(r["level_basis"] != "call" for r in rows),
    )


# @beacon[
#   id=allocator-telemetry@role_blocks,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read-only inventory of raw recorded (seat_role, row_code) session and call counts directly from declared ledger sessions and session_rows with absent values labelled "not recorded" and zero Meta or schema-fallback inference.,
# ]
def role_blocks(db, since, until):
    """Inventory every recorded (seat_role, row_code) pair and its window call/session counts."""
    if since >= until:
        raise ValueError("The start of the window must precede its end")
    known = db.execute(
        "SELECT DISTINCT s.seat_role, sr.row_code FROM sessions s "
        "LEFT JOIN session_rows sr ON sr.session_id = s.id"
    ).fetchall()
    calls = _rows(db, since, until)
    grouped = defaultdict(list)
    for r in calls:
        grouped[(r["role"], r["row_code"])].append(r)
    keys = set(grouped) | {
        (_clean_text(r[0]) or NOT_RECORDED, _clean_text(r[1]) or NOT_RECORDED)
        for r in known
    }
    rows = []
    for role, row_code in sorted(keys):
        members = grouped.get((role, row_code), [])
        rows.append({
            "role": role,
            "row_code": row_code,
            "calls": len(members),
            "sessions": len({r["session_id"] for r in members}),
            "label": "measured",
        })
    return _report("blocks", since, until, rows=rows)


# @beacon[
#   id=allocator-telemetry@seat_speed,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read-only leg wall clocks, generated tokens, timing coverage, and matched dated-UTC-hour seat speed pairs directly from recorded ledger calls; missing timing stays explicit as not known.,
# ]
def seat_speed(db, since, until):
    """One session is one leg; seat changes split its observations, not its count.

    Pair only the same role, source, and provider in the same dated UTC hour.
    Matched aggregate rates use only common hours; median ratios compare each
    hour first.
    """
    calls = _rows(db, since, until)
    legs, grouped = [], defaultdict(list)
    runs = _runs(calls, since, until, conductor_cut=False)
    for run in runs:
        members = run["members"]
        wall = max(r["timestamp"] for r in members) - min(r["timestamp"] for r in members)
        generated = sum((r["output"] or 0) + (r["reasoning"] or 0) for r in members)
        known = sum(bool(r["usage_known"]) for r in members)
        leg = {k: run[k] for k in ("session_id", "role", "row_code", "seat", "model", "level")}
        leg.update(
            calls=len(members),
            wall_seconds=wall,
            generated_tokens=generated,
            usage_known_calls=known,
            label="measured" if known == len(members) else NOT_KNOWN,
        )
        legs.append(leg)
        grouped[(run["role"], run["seat"])].append(leg)
    by_seat = []
    for (role, seat), members in sorted(grouped.items()):
        by_seat.append({
            "role": role,
            "seat": seat,
            "label": _label([m["label"] for m in members]),
            "legs": len({m["session_id"] for m in members}),
            "runs": len(members),
            "calls": sum(m["calls"] for m in members),
            "wall_seconds": sum(m["wall_seconds"] for m in members),
            "median_wall_seconds": _median([m["wall_seconds"] for m in members]),
            "generated_tokens": sum(m["generated_tokens"] for m in members),
        })
    hours, coverage = {}, {}
    for r in calls:
        cohort = (
            r["role"],
            _clean_text(r["source"]) or NOT_RECORDED,
            _clean_text(r["provider"]) or NOT_RECORDED,
            r["seat"],
        )
        cov = coverage.setdefault(
            cohort, {"calls": 0, "timed_calls": 0, "first_output_unknown_calls": 0}
        )
        cov["calls"] += 1
        elapsed = r["streamed_duration_ms"]
        valid = bool(elapsed and elapsed > 0 and r["usage_known"] and not r["error_code"])
        if not valid:
            continue
        cov["timed_calls"] += 1
        cov["first_output_unknown_calls"] += r["first_output_ms"] is None
        hour = int(r["timestamp"] // 3600) * 3600
        h = hours.setdefault(
            (*cohort, hour),
            {"calls": 0, "all_tok": 0, "all_ms": 0, "gen_tok": 0, "gen_ms": 0, "context": 0},
        )
        generated = (r["output"] or 0) + (r["reasoning"] or 0)
        h["calls"] += 1
        h["all_tok"] += generated
        h["all_ms"] += elapsed
        stream = elapsed - (r["first_output_ms"] or 0)
        if stream > 0:
            h["gen_tok"] += generated
            h["gen_ms"] += stream
        h["context"] += r["context_tokens"] or 0
    hourly = [
        {
            "role": k[0],
            "source": k[1],
            "provider": k[2],
            "seat": k[3],
            "hour": iso(k[4]),
            "label": "measured",
            **h,
            "stream_tokens_per_second": h["gen_tok"] * 1000 / h["gen_ms"] if h["gen_ms"] else None,
            "call_tokens_per_second": h["all_tok"] * 1000 / h["all_ms"],
        }
        for k, h in sorted(hours.items())
    ]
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
                sums = {
                    k: sum(h[k] for h in shared)
                    for k in ("calls", "gen_tok", "gen_ms", "all_tok", "all_ms")
                }
                sides[side] = {
                    "seat": seat,
                    **sums,
                    "stream_tokens_per_second": sums["gen_tok"] * 1000 / sums["gen_ms"],
                    "call_tokens_per_second": sums["all_tok"] * 1000 / sums["all_ms"],
                }
            ratios = [
                (seats[right][h]["gen_tok"] / seats[right][h]["gen_ms"])
                / (seats[left][h]["gen_tok"] / seats[left][h]["gen_ms"])
                for h in common
            ]
            pairs.append({
                "role": role,
                "source": source,
                "provider": provider,
                "label": "measured",
                "hours": [iso(h) for h in common],
                "matched_hours": len(common),
                **sides,
                "right_over_left_stream_ratio": _median(ratios),
                "stream_ratio_range": [min(ratios), max(ratios)],
                "right_over_left_call_ratio": _median([
                    (seats[right][h]["all_tok"] / seats[right][h]["all_ms"])
                    / (seats[left][h]["all_tok"] / seats[left][h]["all_ms"])
                    for h in common
                ]),
            })
    cov_rows = [
        {
            "role": k[0],
            "source": k[1],
            "provider": k[2],
            "seat": k[3],
            **c,
            "untimed_calls": c["calls"] - c["timed_calls"],
            "label": "measured" if c["timed_calls"] else NOT_KNOWN,
        }
        for k, c in sorted(coverage.items())
    ]
    return _report(
        "speed",
        since,
        until,
        legs=legs,
        by_seat=by_seat,
        hourly=hourly,
        pairs=pairs,
        coverage=cov_rows,
        minimum_calls_per_seat_hour=10,
        notes=[
            "Leg wall clock is first call to last call, not CPU time or a claim of equal work.",
            "Missing first-output clocks use request-to-stream-end time and are counted.",
            "Only shared dated UTC hours enter a seat comparison; unmatched days are never pooled.",
        ],
    )


# @beacon[
#   id=allocator-telemetry@program_multipliers,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read-only recency-weighted backcast of recorded program calls against fleet rates returning A, F, k, and bounded m; incomplete pricing stays explicit as not known with zero database writes.,
# ]
def program_multipliers(db, since, until, *, programs=(), pools=()):
    """Backcast recorded program seats against fleet rates without writing any table."""
    ledgers, registry_status = _ledger_accounts()
    fits = _pool_fits(quota_fits(db, since, until))
    calls = _priced(_rows(db, since, until, ledgers=ledgers), fits)
    rates, _ = _rates(calls, since, until, ledgers=ledgers)
    return _program_multipliers(
        calls,
        rates,
        since,
        until,
        programs=programs,
        pools=pools,
        registry_status=registry_status,
    )


def _program_multipliers(
    calls, rates, since, until, *, programs=(), pools=(), registry_status="ok"
):
    runs = _runs(calls, since, until, conductor_cut=False)
    lookup = {_key(r): r for r in rates}
    grouped = defaultdict(list)
    for run in runs:
        if run["program"] != NOT_RECORDED:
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
            known_actual += sum(
                c["cost"] * _weight(c["timestamp"], until)
                for c in run["members"]
                if c["cost"] is not None
            )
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
            forecast += rate * run["weighted_seat_hours"]
            hours += run["seat_hours"]
            n += len(run["members"])
            spans.append((run["start"], run["end"]))
        evidence_days = (
            _weighted_hours(min(a for a, _ in spans), max(b for _, b in spans), until) / 24
            if spans
            else 0
        )
        k = forecast / evidence_days if evidence_days else 0
        raw = (actual + k) / (forecast + k) if forecast + k else 1.0
        label = "measured" if n and not missing else NOT_KNOWN if missing else "prior"
        result.append({
            "program": program,
            "pool": pool,
            "unit": members[0]["unit"] if members else None,
            "label": label,
            "calls": n,
            "seat_hours": hours,
            "missing_calls": missing,
            "actual": known_actual if not missing_actual else None,
            "forecast": known_forecast if not missing_forecast else None,
            "known_actual": known_actual,
            "known_forecast": known_forecast,
            "missing_actual_calls": missing_actual,
            "missing_forecast_calls": missing_forecast,
            "calibration_actual": actual,
            "calibration_forecast": forecast,
            "k": k,
            "m": min(4.0, max(0.25, raw)),
            "unbounded_m": raw,
            "weighted_window_days": weighted_days,
            "weighted_evidence_days": evidence_days,
            "forecast_basis": "unadjusted fleet backcast",
        })
    return _report(
        "multipliers",
        since,
        until,
        rows=result,
        half_life_days=7,
        registry_status=registry_status,
    )


# @beacon[
#   id=allocator-telemetry@program_daily_costs,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read-only UTC daily program spend in native units and API dollars with recorded Conductor share directly from usage.sqlite; incomplete prices stay explicit as not known.,
# ]
def program_daily_costs(db, since, until):
    """Actual recorded program spend per UTC day and pool; no post-rewrite cut on historical costs."""
    ledgers, registry_status = _ledger_accounts()
    fits = _pool_fits(quota_fits(db, since, until))
    calls = _priced(_rows(db, since, until, ledgers=ledgers), fits)
    grouped = defaultdict(list)
    for r in calls:
        if r["program"] == NOT_RECORDED:
            continue
        grouped[(int(r["timestamp"] // DAY) * DAY, r["program"], r["pool"], r["unit"])].append(r)
    result = []
    for (day, program, pool, unit), members in sorted(grouped.items()):
        conductor = [r for r in members if _is_conductor(r)]
        row = {
            "day": iso(day)[:10],
            "program": program,
            "pool": pool,
            "unit": unit,
            "calls": len(members),
            "sessions": len({r["session_id"] for r in members}),
        }
        for field, name in (("api", "api_usd"), ("cost", "pool_units")):
            total = _total(members, field)
            share = _total(conductor, field) if conductor else 0
            row[name] = _figure(
                total,
                len(members),
                known_subtotal=sum(r[field] or 0 for r in members),
                missing_calls=sum(r[field] is None for r in members),
            )
            row[f"conductor_{name}"] = _figure(share, len(conductor))
            row[f"conductor_share_{name}"] = _figure(
                share / total
                if total and share is not None
                else 0
                if total == 0 and share == 0
                else None,
                len(members),
            )
        row["label"] = _label([row[k]["label"] for k in ("api_usd", "pool_units")])
        row["roles"] = sorted({r["role"] for r in members})
        row["unknown_ownership_calls"] = sum(
            r["attribution"] in (None, "", "unattributed", "unknown", NOT_RECORDED)
            for r in members
        )
        result.append(row)
    return _report(
        "costs",
        since,
        until,
        rows=result,
        fits=_fit_evidence(fits),
        timezone="UTC",
        registry_status=registry_status,
    )


def _render(report, kind):
    lines = [f"ALLOCATOR TELEMETRY · {kind} · {report['since']} to {report['until']}"]
    if kind == "rates":
        lines.append(
            "role | seat | pool | context | label | seat-hours | pooled units/h | median units/h | pooled API USD/h"
        )
        for r in report["rows"]:
            lines.append(
                " | ".join(
                    map(
                        str,
                        (
                            r["role"],
                            r["seat"],
                            r["pool"],
                            r["band"],
                            r["label"],
                            round(r["seat_hours"], 3),
                            r["pool_units"]["pooled_mean"]["value"],
                            r["pool_units"]["session_median"]["value"],
                            r["api_usd"]["pooled_mean"]["value"],
                        ),
                    )
                )
            )
    elif kind == "speed":
        for r in report["by_seat"]:
            lines.append(
                f"{r['role']} · {r['seat']} · {r['label']} · {r['legs']} legs · "
                f"{r['wall_seconds']:.1f} wall seconds · {r['generated_tokens']} generated tokens"
            )
        for r in report["pairs"]:
            lines.append(
                f"{r['role']} · {r['right']['seat']} / {r['left']['seat']} · measured · "
                f"{r['matched_hours']} shared UTC hours · streaming {r['right_over_left_stream_ratio']:.3f}× · "
                f"including first output {r['right_over_left_call_ratio']:.3f}×"
            )
        for c in report["coverage"]:
            lines.append(
                f"{c['source']} · {c['role']} · {c['seat']} · "
                f"{c['timed_calls']} timed / {c['calls']} calls · {c['untimed_calls']} untimed"
            )
    elif kind == "blocks":
        lines.extend(
            f"{r['role']} · {r['row_code']} · {r['calls']} calls · {r['sessions']} sessions"
            for r in report["rows"]
        )
    elif kind == "multipliers":
        lines.extend(
            f"{r['program']} · {r['pool']} · {r['label']} · {r['calls']} calls · "
            f"A {r['actual']} · F {r['forecast']} · k {r['k']:.4g} · m {r['m']:.4g}"
            for r in report["rows"]
        )
    elif kind == "costs":
        lines.extend(
            f"{r['day']} · {r['program']} · {r['pool']} · {r['label']} · "
            f"API USD {r['api_usd']['value']} · {r['unit']} {r['pool_units']['value']} · "
            f"Conductor share {r['conductor_share_api_usd']['value']}"
            + (
                f" · known API USD {r['api_usd']['known_subtotal']} · "
                f"{r['api_usd']['missing_calls']} calls without dollar prices"
                if r["api_usd"]["missing_calls"]
                else ""
            )
            for r in report["rows"]
        )
    lines.extend(report.get("notes", []))
    return "\n".join(lines) + "\n"


def _command(args):
    from oc_usage_db import stamp

    try:
        until = stamp(args.until, time.time()) if args.until else time.time()
        since = stamp(args.since, until)
        if since >= until:
            raise ValueError("--since must precede --until")
        path = Path(args.db).expanduser().resolve()
        # This reader opens an explicit mode=ro snapshot; migration belongs to usage_db migrate.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            readers = {
                "rates": seat_rates,
                "speed": seat_speed,
                "blocks": role_blocks,
                "multipliers": program_multipliers,
                "costs": program_daily_costs,
            }
            report = readers[args.figure](db, since, until)
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"oc.sh allocator telemetry: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_render(report, args.figure), end="")
    return 0


def add_verb(verbs, read_options):
    """Wire the read-only telemetry subcommand into oc_allocator."""
    parser = verbs.add_parser(
        "telemetry",
        help="read-only ledger rates, speed, multipliers, costs, and role blocks",
    )
    parser.add_argument(
        "figure",
        choices=("rates", "speed", "multipliers", "costs", "blocks"),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print labelled figures and their evidence as JSON",
    )
    parser.add_argument(
        "--since",
        default="14d",
        help="duration or inclusive ISO timestamp (default 14d)",
    )
    parser.add_argument(
        "--until",
        help="exclusive ISO timestamp; default now",
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB),
        help="usage ledger path, opened read-only without migrations",
    )
    parser.set_defaults(handler=_command)
