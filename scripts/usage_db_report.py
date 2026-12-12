"""Deterministic statistics and explicit, conditional seat-budget arithmetic."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import statistics

from usage_db_prices import FAST_MULTIPLIER, glm_cost
from usage_db_store import classify_quota_window
import allocator_providers as ap
from engine.meta.rules import program_of_row

TOKENS = ("cache_read", "cache_write", "input_uncached", "output", "reasoning", "context_tokens", "total_tokens")
# the matrix's axes: "program" is each row's program by Meta's one rule (make_report fills it: program_of_row)
AXES = ("program", "seat_role", "provider", "model", "thinking_level", "service_tier")


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def stats(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return {"n": 0, "total": None, "min": None, "mean": None, "median": None, "p90": None, "max": None}
    return {"n": len(values), "total": sum(values), "min": values[0], "mean": statistics.mean(values),
            "median": statistics.median(values), "p90": values[max(0, math.ceil(0.9 * len(values)) - 1)], "max": values[-1]}


def exposure(rows):
    # Span exposure includes waiting and idle gaps inside each observed leg.
    # No arbitrary idle cutoff or assumed work schedule is imposed.
    sessions = defaultdict(list)
    for row in rows:
        sessions[row["session_id"]].append(row)
    return sum(max(r["timestamp"] + (r["duration_ms"] or 0) / 1000 for r in calls) -
               min(r["timestamp"] for r in calls) for calls in sessions.values()) / 3600


def aggregate(rows, axes=AXES, window_hours=None):
    grouped = defaultdict(list)
    for row in rows:
        grouped[tuple(row.get(k) if row.get(k) not in (None, "") else "unknown" for k in axes)].append(row)
    out = []
    for key, calls in grouped.items():
        hours = exposure(calls)
        totals = {k: stats([r.get(k) for r in calls]) for k in TOKENS}
        credits = sum(r["glm_credits"] or 0 for r in calls)
        priced = [r for r in calls if r["api_proxy_usd"] is not None]
        proxy = sum(r["api_proxy_usd"] for r in priced) if priced else None
        out.append({**dict(zip(axes, key)), "sessions": len({r["session_id"] for r in calls}),
                    "round_trips": len(calls), "usage_known": sum(r["usage_known"] or 0 for r in calls),
                    "tool_calls": sum(r["tool_count"] or 0 for r in calls), "seat_hours": hours,
                    "round_trips_per_seat_hour": len(calls) / hours if hours else None,
                    "round_trips_per_window_hour": len(calls) / window_hours if window_hours else None,
                    "tokens": totals, "glm_credits": credits,
                    "glm_credits_per_seat_hour": credits / hours if hours else None,
                    "api_proxy_usd": proxy, "api_proxy_priced_calls": len(priced),
                    "api_proxy_usd_per_seat_hour": proxy / hours if proxy is not None and hours else None})
    return sorted(out, key=lambda r: -(r["tokens"]["cache_read"]["total"] or 0))


# @beacon[
#   id=usage-db-report@account_terms,
#   slice_labels=opc-basic,opc-usage-store,opc-provider-billing,
#   kind=ast,
#   comment=Parses --account filters into v6 billing terms — billing_provider and billing_account_label — through the one provider catalog (allocator_providers.parse_account_filter), with a ledger account selecting its label alone and an env key kept whole.,
# ]
def account_terms(account):
    """--account: a stored billing label (``personal``, ``main``, a credential ID) or a registry account
    (``chatgpt:personal``, ``grok:main``, ``ledger:go``), which also selects its subscription's billing provider."""
    if not account:
        return []
    text = str(account).strip()
    if not text:
        return []
    meter, sep, label = text.partition(":")
    if sep and label and meter == "ledger":   # a ledger estimate has no call provider of its own
        return [("billing_account_label", label)]
    if sep and label and meter == "env":      # an env-key call stores its whole env: label as its label
        return [("billing_account_label", text)]
    return ap.parse_account_filter(text)


# @beacon[
#   id=usage-db-report@program_sessions,
#   slice_labels=opc-basic,opc-engine,opc-usage-store,
#   kind=ast,
#   comment=The ledger sessions one program owns, by Meta's one rule for a ledger row (engine.meta.rules.program_of_row: the launch stamp's program first, then a real root), so --program counts what posture and the allocator count; the SQL only narrows to the sessions either key could name.,
# ]
def program_sessions(db, program) -> list[str]:
    """The ids of the ledger sessions ``program`` owns (``rules.program_of_row``); [] when none."""
    rows = db.execute("SELECT s.id, s.program_root, s.stamp_program, p.kind FROM sessions s "
                      "LEFT JOIN programs p ON p.id=s.program_root WHERE s.program_root=? OR s.stamp_program=?",
                      (program, program)).fetchall()
    return sorted(r[0] for r in rows if program_of_row(r[2], r[1], r[3]) == program)


def _sessions_term(where, params, sessions):
    """A program's sessions (``program_sessions``) as one bound JSON list, whatever their number."""
    if sessions is not None:
        where.append("session_id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(list(sessions)))


def _stamps(db, rows) -> dict:
    """{session id: its launch stamp's program} for the sessions these call rows name (one bound JSON list)."""
    ids = sorted({r["session_id"] for r in rows})
    return dict(db.execute("SELECT id, stamp_program FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
                           (json.dumps(ids),)).fetchall()) if ids else {}


def row_program(row, stamps) -> str | None:
    """A call row's program by Meta's one rule for a ledger row (``rules.program_of_row``: the stamp, then a real root),
    as --program, posture and the allocator count; a row outside any program keeps its own root. Every table of this
    report that names a program names it so."""
    return program_of_row(stamps.get(row["session_id"]), row["program_root"], row.get("program_kind")) \
        or row["program_root"]


def where_clause(since, until, program=None, role=None, model=None, level=None, account=None, provider=None,
                 sessions=None):
    """The report's filters. ``--program`` arrives as ``sessions`` (``program_sessions``, resolved once by
    make_report): the ledger's program_root alone is never the rule."""
    where, params = ["timestamp>=?", "timestamp<?"], [since, until]
    _sessions_term(where, params, sessions)
    for key, value in (("seat_role", role), ("thinking_level", level), ("provider", provider), *account_terms(account)):
        if value:
            where.append(f"{key}=?")
            params.append(value)
    if model:
        where.append("model LIKE ?")
        params.append("%" + model + "%")
    return " AND ".join(where), params


def _quota_shape(reading):
    """(meter_kind, rollup_kind, window_scope_model, budget_period_kind) of one reading: its typed v6 columns when a
    build wrote them, else its window classified once through the store's one reader."""
    if reading.get("meter_kind") is not None:
        return (reading.get("meter_kind"), reading.get("rollup_kind"), reading.get("window_scope_model"),
                reading.get("budget_period_kind"))
    try:
        raw = json.loads(reading.get("raw") or "{}")
    except (ValueError, TypeError):
        raw = {}
    typed = classify_quota_window(reading.get("provider"), reading.get("window"), raw if isinstance(raw, dict) else {})
    return (typed["meter_kind"], typed["rollup_kind"], typed["window_scope_model"], typed["budget_period_kind"])


def _call_account(row):
    """A call's account label: its v6 billing label when one was written, else its pre-v6 stored account."""
    return row.get("billing_account_label") or row.get("billing_account")


# @beacon[
#   id=usage-db-report@quota_fits,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Fits meter deltas to a fixed public-price proxy only where call-account binding and non-reset intervals are present; reads the newest reading's typed quota columns (meter_kind, rollup_kind, window_scope_model, budget_period_kind), classifies an untyped pre-v6 row once through usage_db_store.classify_quota_window, never slices a window name; retains per-class traffic and rejected intervals without claiming independently measured token weights.,
# ]
def quota_fits(db, since, until):
    groups = defaultdict(list)
    for row in db.execute("SELECT * FROM quota_readings WHERE observed_at>=? AND observed_at<=? AND used_percent IS NOT NULL ORDER BY observed_at", (since, until)):
        groups[(row["provider"], row["account"], row["window"])].append(dict(row))
    providers = {meter: native for native, (meter, _window) in ap.rate_meters().items()}
    result = []
    for (provider, account, window), readings in sorted(groups.items()):
        native_provider = providers.get(provider)
        if not native_provider:
            continue
        meter_kind, rollup, scope_model, period_kind = _quota_shape(readings[-1])
        if meter_kind == "balance":
            continue
        intervals, rejected = [], defaultdict(int)
        # Multiple receipts of the same underlying observation are not evidence
        # of another independent quota change.
        by_time = {r["observed_at"]: r for r in readings if r["status"] in ("ok", "manual", "stale")}
        readings = [by_time[t] for t in sorted(by_time)]
        for a, b in zip(readings, readings[1:]):
            delta = b["used_percent"] - a["used_percent"]
            if delta < 0 or (a["resets_at"] and a["resets_at"] <= b["observed_at"]) or (a["resets_at"] and b["resets_at"] and abs(a["resets_at"] - b["resets_at"]) > 120):
                rejected["Reset or declining window"] += 1
                continue
            if provider == "kimi" and period_kind == "5h":
                rejected["Rolling expiry cannot be separated from new use"] += 1
                continue
            calls = [dict(r) for r in db.execute(
                "SELECT * FROM calls WHERE coalesce(billing_provider, provider)=? AND timestamp>=? AND timestamp<?",
                (native_provider, a["observed_at"], b["observed_at"]))]
            if rollup == "model_scoped" and scope_model:
                calls = [r for r in calls if scope_model.lower() in (r["model"] or "").lower()]
            own = [r for r in calls if _call_account(r) == account]
            unbound = sum(_call_account(r) in (None, "unknown", "") for r in calls)
            if unbound:
                rejected["Historical call account is unknown"] += 1
                continue
            if not own or any(r["api_proxy_usd"] is None for r in own):
                rejected["No complete priced traffic for this account"] += 1
                continue
            proxy = sum(r["api_proxy_usd"] for r in own)
            if proxy <= 0:
                continue
            intervals.append({"from": a["observed_at"], "to": b["observed_at"], "delta_points": delta,
                              "api_proxy_usd": proxy, "round_trips": len(own),
                              "tokens": {k: sum(r[k] or 0 for r in own) for k in TOKENS[:5]}})
        denom = sum(i["api_proxy_usd"] ** 2 for i in intervals)
        slope = sum(i["api_proxy_usd"] * i["delta_points"] for i in intervals) / denom if denom else None
        rmse = math.sqrt(statistics.mean((i["delta_points"] - slope * i["api_proxy_usd"]) ** 2 for i in intervals)) if intervals else None
        result.append({"provider": provider, "account": account, "window": window,
                       "readings": len(readings), "intervals": intervals, "rejected_intervals": dict(rejected),
                       "points_per_api_proxy_usd": slope, "rmse_points": rmse,
                       "status": "Conditional public-price fit; token classes are not separately identified" if intervals else "Insufficient attributable observations",
                       "budget_points": 100,
                       "budget_period": "month" if period_kind == "monthly" else "week" if period_kind == "weekly" else "this window",
                       "weekly_budget_points": 100 * 7 / 30.4375 if period_kind == "monthly" else 100})
    return result


def targets(rows, hours, weekly_credits):
    cohorts = defaultdict(list)
    for row in rows:
        if row["usage_known"] and row["seat_role"] in ("Conductor", "implementer", "findings auditor", "adjudicator", "adjudicator / verdict"):
            cohorts[(row["seat_role"], row["provider"], row["model"], row["thinking_level"] or "unknown")].append(row)
    out = []
    for key, calls in cohorts.items():
        span = exposure(calls)
        if not span:
            continue
        peak = sum(glm_cost(r, peak=True) for r in calls) / span
        off = peak / 2
        out.append({"seat_role": key[0], "source_provider": key[1], "source_model": key[2], "thinking_level": key[3],
                    "sample_calls": len(calls), "sample_sessions": len({r["session_id"] for r in calls}), "seat_hours": span,
                    "flash_peak_credits_per_seat_hour": peak, "flash_offpeak_credits_per_seat_hour": off,
                    "parallel_seats_peak": weekly_credits / (peak * hours) if peak else None,
                    "parallel_seats_offpeak": weekly_credits / (off * hours) if off else None,
                    "single_seat_hours_peak": weekly_credits / peak if peak else None,
                    "parallel_seats_calendar_week": weekly_credits / (peak * 94) if peak and hours == 168 else None,
                    "condition": "Exact repricing of observed tokens and cadence, not a measured Flash productivity or level effect"})
    return sorted(out, key=lambda r: (r["seat_role"], r["source_provider"] != "zai-coding-plan", -r["sample_calls"]))


_BACKEND_LABELS = {"claude": "Claude Code", "opencode": "OpenCode", "unknown": "Unknown"}
_BACKEND_ORDER = {"claude": 0, "opencode": 1}
LOADING_PARTS = (
    ("loading_own", "Loading calls' own"),
    ("base_in_loading", "· base inside them"),
    ("load_above_base", "· load above the base"),
    ("base_carry", "Base carry"),
    ("above_base_carry", "Loaded-above-base carry"),
    ("carry_active", "· active"),
    ("carry_wrap_up", "· wrap-up"),
    ("carry_post_handoff", "· post-handoff"),
    ("growth", "Growth after loading"),
    ("loading_above_base", "Loading, both aspects, above the base"),
)
_LOADING_RAW = ("sessions", "conductor_input", "loading_own", "base_in_loading", "base_carry",
                "above_base_carry", "carry_active", "carry_wrap_up", "carry_post_handoff",
                "carry_other", "growth")
# Base is the session's first call, so the window is applied after first_value, not inside it.
_RANKED_CONDUCTOR = """
    SELECT c.session_id, c.phase, c.context_tokens AS ctx, c.timestamp,
           c.provider, c.model, c.thinking_level, c.billing_account,
           c.billing_provider, c.billing_account_label,
           s.loaded_context AS L, coalesce(s.backend, 'unknown') AS backend,
           s.program_root, s.seat_role,
           first_value(c.context_tokens) OVER (
               PARTITION BY c.session_id
               ORDER BY c.timestamp, c.step_index, c.id) AS base
    FROM calls c
    JOIN sessions s ON s.id = c.session_id
    WHERE s.seat_role = 'Conductor' AND s.loaded_context IS NOT NULL
"""


def _loading_where(since, until, filters):
    clauses, params = ["timestamp>=?", "timestamp<?"], [since, until]
    _sessions_term(clauses, params, filters.get("sessions"))
    for column, value in (("seat_role", filters.get("role")),
                          ("thinking_level", filters.get("level")), ("provider", filters.get("provider")),
                          *account_terms(filters.get("account"))):
        if value:
            clauses.append(column + "=?")
            params.append(value)
    if filters.get("model"):
        clauses.append("model LIKE ?")
        params.append("%" + filters["model"] + "%")
    return " AND ".join(clauses), params


def _loading_shares(row, denominators):
    keys = [key for key, _label in LOADING_PARTS] + ["carry_other"]
    return {key: {name: (row[key] / whole if whole else None) for name, whole in denominators.items()}
            for key in keys}


def _loading_rereads(load_above, carry, loaded):
    if not loaded:
        return {"rereads_loading": None, "rereads_after": None, "rereads": None}
    return {"rereads_loading": load_above / loaded, "rereads_after": carry / loaded,
            "rereads": (load_above + carry) / loaded}


def _pack_loading(raw, loaded_tokens, denominators, backend=None):
    load_above = raw["loading_own"] - raw["base_in_loading"]
    carry = raw["above_base_carry"]
    packed = {"sessions": raw["sessions"], "loaded_tokens": loaded_tokens,
              "conductor_input": raw["conductor_input"], "loading_own": raw["loading_own"],
              "base_in_loading": raw["base_in_loading"], "load_above_base": load_above,
              "base_carry": raw["base_carry"], "above_base_carry": carry,
              "carry_active": raw["carry_active"], "carry_wrap_up": raw["carry_wrap_up"],
              "carry_post_handoff": raw["carry_post_handoff"], "carry_other": raw["carry_other"],
              "growth": raw["growth"], "loading_above_base": load_above + carry}
    packed.update(_loading_rereads(load_above, carry, loaded_tokens))
    packed["shares"] = _loading_shares(packed, denominators)
    if backend is not None:
        packed["backend"] = backend
        packed["label"] = _BACKEND_LABELS.get(backend, backend)
    return packed


# @beacon[
#   id=usage-db-report@conductor_loading,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Decomposes Conductor input for sessions with a loaded context into loading calls, the base, the carry above the base by phase and growth, and reports loading above the base as a share of Conductor, fleet and subscription-only input plus re-reads per loaded token.,
# ]
def conductor_loading(db, since, until, **filters):
    """Input-token Conductor loading. The base is the session's first call, even when it falls outside the window.

    Sums honour the report filters. A call with no phase matches neither the loading sums nor the carry.
    A call with no recorded context is skipped by the sums that need it and still counted in the carry.
    """
    where, params = _loading_where(since, until, filters)
    grouped = f"""
        WITH ranked AS ({_RANKED_CONDUCTOR}),
        windowed AS (SELECT * FROM ranked WHERE {where})
        SELECT backend,
               count(DISTINCT session_id) AS sessions,
               coalesce(sum(ctx), 0) AS conductor_input,
               coalesce(sum(CASE WHEN phase = 'loading' THEN ctx END), 0) AS loading_own,
               coalesce(sum(CASE WHEN phase = 'loading' THEN base END), 0) AS base_in_loading,
               coalesce(sum(CASE WHEN phase != 'loading' THEN base END), 0) AS base_carry,
               coalesce(sum(CASE WHEN phase != 'loading' THEN L - base END), 0) AS above_base_carry,
               coalesce(sum(CASE WHEN phase = 'active' THEN L - base END), 0) AS carry_active,
               coalesce(sum(CASE WHEN phase = 'wrap-up' THEN L - base END), 0) AS carry_wrap_up,
               coalesce(sum(CASE WHEN phase = 'post-handoff' THEN L - base END), 0) AS carry_post_handoff,
               coalesce(sum(CASE WHEN phase IS NOT NULL AND phase != 'loading'
                                  AND phase NOT IN ('active', 'wrap-up', 'post-handoff')
                             THEN L - base END), 0) AS carry_other,
               coalesce(sum(CASE WHEN phase != 'loading' THEN ctx - L END), 0) AS growth
        FROM windowed GROUP BY backend
    """
    loaded_sql = f"""
        WITH ranked AS ({_RANKED_CONDUCTOR}),
        windowed AS (SELECT * FROM ranked WHERE {where})
        SELECT max(backend) AS backend, max(L) AS L, max(base) AS base
        FROM windowed GROUP BY session_id
    """
    raw_rows = [{key: int(row[key]) for key in _LOADING_RAW} | {"backend": row["backend"]}
                for row in db.execute(grouped, params)]
    loaded = defaultdict(int)
    for row in db.execute(loaded_sql, params):
        if row["L"] is not None and row["base"] is not None:
            loaded[row["backend"]] += int(row["L"]) - int(row["base"])
    fleet_where, fleet_params = where_clause(since, until, **filters)
    fleet_row = db.execute(
        "SELECT coalesce(sum(context_tokens), 0) AS fleet, "
        "coalesce(sum(CASE WHEN provider != 'openrouter' THEN context_tokens END), 0) AS subscription "
        "FROM call_details WHERE " + fleet_where, fleet_params).fetchone()
    denominators = {"conductor": sum(row["conductor_input"] for row in raw_rows),
                    "fleet": int(fleet_row["fleet"]), "subscription": int(fleet_row["subscription"])}
    backends = [_pack_loading(raw, loaded[raw["backend"]], denominators, raw["backend"]) for raw in raw_rows]
    backends.sort(key=lambda row: (_BACKEND_ORDER.get(row["backend"], 9), row["backend"]))
    total_raw = {key: sum(row[key] for row in backends) for key in _LOADING_RAW}
    return {"basis": "context_tokens", "subscription_excludes": "openrouter",
            "denominators": denominators, "backends": backends,
            "total": _pack_loading(total_raw, sum(row["loaded_tokens"] for row in backends), denominators)}


# @beacon[
#   id=usage-db-report@make_report,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Reports the full program by role by model by level matrix, a forward-only by-phase cut, the refusal events by pool, kind and hour, the Conductor loading breakdown, seat-span drain, recent pool users, context-growth bins and conditional GLM and meter-fit budgets; every account filter and rate meter comes from the one provider catalog (allocator_providers) onto the v6 billing_provider/billing_account_label columns, and the per-program totals and the program by role by model matrix are keyed by Meta's one rule for a ledger row (engine.meta.rules.program_of_row: the stamp, then a real root; a row outside any program keeps its own root), as --program, posture and the allocator count.,
# ]
def make_report(db, since, until, *, hours=168, weekly_credits=140000, **filters):
    asked = dict(filters)          # what the report says it was filtered by: never the resolved session list
    if filters.get("program"):   # --program: the program's sessions by Meta's one rule, resolved once for every query
        filters = {**filters, "sessions": program_sessions(db, filters["program"])}
    where, params = where_clause(since, until, **filters)
    rows = [dict(r) for r in db.execute("SELECT * FROM call_details WHERE " + where + " ORDER BY timestamp,id", params)]
    stamps = _stamps(db, rows)
    for row in rows:
        row["total_tokens"] = ((row["context_tokens"] or 0) + (row["output"] or 0) + (row["reasoning"] or 0)
                               if row["usage_known"] else None)
        row["program"] = row_program(row, stamps)
    window_hours = (until - since) / 3600
    matrix = aggregate(rows, window_hours=window_hours)
    role_rows = aggregate(rows, ("seat_role",), window_hours)
    programs = aggregate(rows, ("program",), window_hours)
    by_pool = aggregate(rows, ("provider", "billing_account", "service_tier"), window_hours)
    recent = []
    sessions = defaultdict(list)
    for row in rows:
        if row["timestamp"] >= until - 3000:
            sessions[row["session_id"]].append(row)
    for sid, calls in sessions.items():
        last = calls[-1]
        recent.append({"session_id": sid, "program_root": last["program_root"], "seat_role": last["seat_role"],
                       "provider": last["provider"], "model": last["model"], "thinking_level": last["thinking_level"],
                       "billing_account": last["billing_account"], "context_tokens": last["context_tokens"],
                       "last_call": last["timestamp"], "calls_in_50_minutes": len(calls),
                       "round_trips_per_window_hour": len(calls) * 1.2})
    growth = defaultdict(list)
    for r in rows:
        first = r["session_first_call"] or r["timestamp"]
        age_bin = int(max(0, r["timestamp"] - first) // 600) * 10
        growth[(r["seat_role"], r["model"], r["thinking_level"], age_bin)].append(r["context_tokens"])
    fits = quota_fits(db, since, until)
    fitted_targets = []
    for fit in fits:
        slope = fit["points_per_api_proxy_usd"]
        if slope is None or slope <= 0:
            continue
        native = ap.provider_spec(fit["provider"])["call_provider"]
        for pool in aggregate([r for r in rows
                               if (r.get("billing_provider") or r["provider"]) == native
                               and (r.get("billing_account_label") or r["billing_account"]) == fit["account"]],
                              ("seat_role", "model", "thinking_level")):
            rate = pool["api_proxy_usd_per_seat_hour"]
            if rate is not None and rate > 0:
                fitted_targets.append({"provider": fit["provider"], "account": fit["account"], "window": fit["window"],
                    "seat_role": pool["seat_role"], "model": pool["model"], "thinking_level": pool["thinking_level"],
                    "points_per_seat_hour": rate * slope,
                    "parallel_seats_for_budget": fit["weekly_budget_points"] / (rate * slope * hours),
                    "weekly_budget_points": fit["weekly_budget_points"], "budget_period": fit["budget_period"],
                    "hours_per_seat": hours, "condition": fit["status"]})
    phased = phase_cut(rows)
    return {"schema": "usage-db-report/2", "since": iso(since), "until": iso(until), "filters": asked,
            "by_phase": phased, "by_activity": activity_cut(rows),
            "refusals": refusals_cut(db, since, until, **filters),
            "conductor_loading": conductor_loading(db, since, until, **filters),
            "total": aggregate(rows, (), window_hours)[0] if rows else {}, "programs": programs, "roles": role_rows,
            "pools": by_pool, "matrix": matrix, "glm_targets": targets(rows, hours, weekly_credits),
            "glm_by_period": aggregate([r for r in rows if r["provider"] == "zai-coding-plan"], ("seat_role", "model", "thinking_level", "peak"), window_hours),
            "hours_per_seat": hours, "weekly_glm_credits": weekly_credits, "quota_fits": fits,
            "fitted_targets": fitted_targets, "recent_50_minutes": sorted(recent, key=lambda r: r["last_call"], reverse=True),
            "context_growth": [{"seat_role": k[0], "model": k[1], "thinking_level": k[2], "minutes_into_leg_bin": k[3], "context_tokens": stats(v)} for k, v in sorted(growth.items(), key=lambda kv: str(kv[0]))],
            "coverage": {"unknown_usage_calls": sum(not r["usage_known"] for r in rows),
                         "unknown_role_calls": sum(r["seat_role"] in (None, "unknown") for r in rows),
                         "unknown_billing_calls": sum(not r["billing_account"] or r["billing_account"] == "unknown" for r in rows),
                         "unmatched_tap_observations": db.execute("SELECT count(*) FROM tap_observations WHERE matched_call IS NULL").fetchone()[0]},
            "method": ["One native logical response or native Claude provider message id is one round trip; copied fork history is excluded.",
                       "Usage-bearing direct OpenAI responses absent from native sessions are included from the tap under an explicit unattributed group. Their tool names and historical account can be unknown.",
                       "OpenCode retry attempts without separate persisted usage are not observable as additional round trips.",
                       "Seat hours are summed per-session observed first-to-last spans including waits and idle gaps, plus recorded final call duration. They are not CPU hours or proof of constant activity.",
                       "Cache read is cumulative consumption. Context size is prompt occupancy per call, not the sum over calls.",
                       "Native Claude output includes thinking; its reasoning split and provider duration are unknown. Do not add reasoning again.",
                       "Public API dollars are a no-long-context subscription proxy, not charges or published quota weights. Claude cache-write proxy uses the catalog's default TTL; actual TTL may cost more.",
                       f"GPT priority is weighted by {FAST_MULTIPLIER} as the supplied subscription-use proxy; it is not an independently fitted multiplier.",
                       "GLM Flash targets reprice observed workloads at 2.3 fresh, 0.56 cached and 8 output credits per 10,000 tokens at peak, half off-peak. Reasoning is charged once as output.",
                       "Level comparisons are observational workload cohorts, not controlled evidence that changing thinking level causes the measured difference.",
                        "Phase is forward-only within a job segment: a call's phase is the latest boundary already crossed, and a later read does not move it back. Activity is what that call did.",
                        "An absent boundary is not guessed. Helpers, Managers and roles without a phase reading have activity only; phase stays NULL. Unreadable sessions stay NULL. A Conductor's loading ends at its first ACT; loaded_context and act_kind are stored on the session.",
                        "Phase wall time is the span of that phase's calls inside each segment, including gaps between them, plus a recorded final duration. It is not CPU time. Context growth is last context minus first inside that segment-phase.",
                        "Conductor loading is input tokens for sessions with a loaded_context. The base is the first call. Loading calls and the later carry add; only the part above the base is caused by loading. Shares use this report's filters. Subscription-only input excludes provider openrouter.",
                       "Meter fits fix public-price class ratios and fit one slope per account/window; collinear classes are not independently identified. Five-minute samples over hours improve them. ChatGPT and Grok calls carry an account only from the billing-identity hook's record of their own request; earlier calls stay unknown and block the intervals they fall in.",
                       "Monthly meter budgets are prorated to a week using a 30.4375-day average month, rather than spending a whole month every week. A continuous Singapore calendar week has 20 peak and 148 off-peak hours.",
                       "A refusal is one event, loaded from the proxy's request log, OpenCode's stored error parts and the Claude quota guard's journal; a refusal two sources saw is one row. A session that makes no further call afterwards counts as a seat failed. Plain 5xx provider failures are not refusals.",
                      ]}


RATE_BANDS = ("under 150K", "150–300K", "over 300K")
RATE_MODEL_AGENTS = {
    ("anthropic", "claude-opus-5-5"): "opus55",
    ("openai", "gpt-6.1-sol"): "sol61",
    ("openai", "gpt-6.1-sol-fast"): "sol61-fast",
    ("openai", "gpt-6.2-sol"): "sol62",
    ("openai", "gpt-6.2-sol-fast"): "sol62-fast",
    ("openai", "gpt-6.2-astra"): "astra62",
    ("xai", "grok-4.7"): "grok47sub",
    ("zai-coding-plan", "glm-5.3"): "glm53sub",
    ("zai-coding-plan", "glm-5.4"): "glm54sub",
    ("zai-coding-plan", "glm-5.3-flash"): "glm53sub-flash",
    ("kimi-code-plan-global", "k3.1-pro"): "kimi31",
}
PRELOAD_REWRITE_AT = datetime(2026, 11, 10, tzinfo=timezone.utc).timestamp()


def rate_band(tokens):
    """The rate table's context band for one context size in tokens: under 150K, 150–300K or over 300K."""
    return RATE_BANDS[0] if tokens < 150000 else RATE_BANDS[1] if tokens <= 300000 else RATE_BANDS[2]


def rate_quartiles(values):
    """Session p25 / median / p75, with linear (inclusive) quartiles."""
    values = sorted(value for value in values if value is not None)
    if not values:
        return {"low": None, "mid": None, "high": None, "n": 0}
    cuts = [values[0]] * 3 if len(values) == 1 else statistics.quantiles(values, n=4, method="inclusive")
    return {"low": cuts[0], "mid": cuts[1], "high": cuts[2], "n": len(values)}


def busy_exposure(rows):
    """Hours with a call in flight: the union of call intervals, not their sum."""
    intervals = []
    complete = True
    for row in rows:
        duration = row.get("duration_ms")
        if duration is None or duration < 0:
            complete = False
            continue
        intervals.append((row["timestamp"], row["timestamp"] + duration / 1000))
    if not intervals:
        return None, complete
    union = 0.0
    start = end = None
    for left, right in sorted(intervals):
        if end is None:
            start, end = left, right
        elif left <= end:
            end = max(end, right)
        else:
            union += end - start
            start, end = left, right
    union += end - start
    return union / 3600, complete


def _rate_agent(session, calls):
    agent = session.get("agent") or (calls[0].get("agent") if calls else None)
    if agent != "conductor":
        return agent or "unknown"
    # Both backends call their Conductor agent simply "conductor". Recover the
    # cast-style model identity so Claude and GPT Conductors never share a unit.
    first = calls[0]
    provider = session.get("provider") or first.get("provider")
    model = session.get("model") or first.get("model")
    level = session.get("thinking_level") or first.get("thinking_level") or "unknown"
    base = RATE_MODEL_AGENTS.get((provider, model))
    if not base:
        return "unknown"
    if provider == "xai" and model == "grok-4.7" and level == "xhigh":
        return "grok47"
    if level == "high" and base in ("opus55", "sol61", "sol62", "astra62"):
        return base
    return base + "-" + level


def _pool_fits(fits):
    """The general weekly/monthly fit for each native provider/account pool."""
    selected = {}
    for native, (meter, window) in ap.rate_meters().items():
        for fit in fits:
            if fit["provider"] == meter and fit["window"] == window:
                selected[(native, fit["account"])] = fit
    return selected


def _session_prices(calls, fits):
    """Read the ledger's existing GLM, API-proxy and source-cost fields; add only the fit conversion."""
    providers = {row.get("provider") for row in calls}
    api_values = [row["api_proxy_usd"] for row in calls if row.get("api_proxy_usd") is not None]
    api = sum(api_values) if api_values else None
    result = {"api": api, "cost": api, "unit": "api_proxy_usd", "fit_accounts": set()}
    if providers == {"zai-coding-plan"}:
        values = [row["glm_credits"] for row in calls if row.get("glm_credits") is not None]
        result.update(cost=sum(values) if values else None, unit="credits")
        return result
    if providers == {"opencode-go"}:
        result.update(cost=api, unit="USD")
        return result
    if providers == {"openrouter"}:
        values = [row["source_cost_usd"] for row in calls if row.get("source_cost_usd") is not None]
        result.update(cost=sum(values) if values else None, unit="USD")
        return result
    if len(providers) != 1 or next(iter(providers)) not in ap.rate_meters():
        return result
    provider = next(iter(providers))
    points = 0.0
    priced = 0
    convertible = True
    for row in calls:
        proxy = row.get("api_proxy_usd")
        if proxy is None:
            continue
        priced += 1
        account = _call_account(row)
        fit = fits.get((provider, account))
        slope = fit.get("points_per_api_proxy_usd") if fit else None
        if slope is None or slope <= 0:
            convertible = False
            continue
        points += proxy * slope
        result["fit_accounts"].add(account)
    if priced and convertible:
        result.update(cost=points, unit="points")
    return result


def _rate_sessions(rows, sessions, fits):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["session_id"]].append(row)
    infos = []
    coverage = {"unknown_agent_sessions": 0, "unknown_seat_sessions": 0, "unknown_context_sessions": 0}
    for sid, calls in grouped.items():
        session = sessions.get(sid, {})
        agent = _rate_agent(session, calls)
        seat = session.get("seat_role") or calls[0].get("seat_role") or "unknown"
        contexts = [row["context_tokens"] for row in calls if row.get("context_tokens") is not None]
        if agent == "unknown":
            coverage["unknown_agent_sessions"] += 1
        if seat == "unknown":
            coverage["unknown_seat_sessions"] += 1
        if not contexts:
            coverage["unknown_context_sessions"] += 1
        if agent == "unknown" or seat == "unknown" or not contexts:
            continue
        band = rate_band(statistics.median(contexts))
        busy_hours, busy_complete = busy_exposure(calls)
        prices = _session_prices(calls, fits)
        infos.append({"session_id": sid, "agent": agent, "seat": seat, "band": band, "calls": calls,
                      "seat_hours": exposure(calls), "busy_hours": busy_hours, "busy_complete": busy_complete,
                      "tokens": sum((row["context_tokens"] or 0) + (row["output"] or 0) + (row["reasoning"] or 0)
                                    for row in calls if row.get("usage_known")),
                      **prices})
    return infos, coverage


def _speeds(infos):
    samples = defaultdict(list)
    for info in infos:
        for row in info["calls"]:
            streamed = row.get("streamed_duration_ms")
            first = row.get("first_output_ms")
            tokens = (row.get("output") or 0) + (row.get("reasoning") or 0)
            stream_ms = streamed - (first or 0) if streamed is not None else None
            if stream_ms is None or stream_ms <= 0 or tokens <= 0:
                continue
            samples[(info["agent"], info["seat"])].append(tokens / (stream_ms / 1000))
    medians = {key: statistics.median(values) for key, values in samples.items()}
    by_seat = defaultdict(list)
    for (agent, seat), median in medians.items():
        by_seat[seat].append(median)
    baselines = {seat: statistics.median(values) for seat, values in by_seat.items()}
    return {key: (median / baselines[key[1]] if baselines[key[1]] > 0 else 1.0)
            for key, median in medians.items()}


def _distribution(infos, hours_key, *, require_complete_busy=False):
    values = []
    for info in infos:
        hours = info[hours_key]
        if info["cost"] is None or not hours:
            continue
        if require_complete_busy and not info["busy_complete"]:
            continue
        values.append(info["cost"] / hours)
    return rate_quartiles(values)


def _fit_rows(providers, fits):
    rows = []
    for (native, account), fit in fits.items():
        if native not in providers:
            continue
        rows.append({"provider": fit["provider"], "account": account, "window": fit["window"],
                     "intervals": len(fit["intervals"]), "rmse_points": fit["rmse_points"],
                     "points_per_api_proxy_usd": fit["points_per_api_proxy_usd"]})
    return sorted(rows, key=lambda row: (row["provider"], row["account"], row["window"]))


def _build_rate_rows(infos, fits):
    speeds = _speeds(infos)
    grouped = defaultdict(list)
    for info in infos:
        grouped[(info["agent"], info["seat"], info["band"])].append(info)
    rows, solver = [], []
    for (agent, seat, band), members in grouped.items():
        calls = [call for info in members for call in info["calls"]]
        providers = {call.get("provider") for call in calls}
        seat_hours = sum(info["seat_hours"] for info in members)
        busy_values = [info["busy_hours"] for info in members if info["busy_hours"] is not None]
        non_api = {info["unit"] for info in members if info["cost"] is not None and info["unit"] != "api_proxy_usd"}
        unit = next(iter(non_api)) if len(non_api) == 1 else "api_proxy_usd"
        priced = [info for info in members if info["unit"] == unit and info["cost"] is not None]
        per_seat = _distribution(priced, "seat_hours")
        per_busy = _distribution(priced, "busy_hours", require_complete_busy=True)
        speed = speeds.get((agent, seat), 1.0)
        fit_rows = _fit_rows(providers, fits)
        row = {"agent": agent, "seat": seat, "band": band, "providers": sorted(str(p) for p in providers),
               "sessions": len(members), "seat_hours": seat_hours,
               "busy_hours": sum(busy_values) if busy_values else None,
               "busy_complete_sessions": sum(info["busy_complete"] and info["busy_hours"] is not None for info in members),
               "unit": unit, "cost_per_seat_hour": per_seat, "cost_per_busy_hour": per_busy,
               "tokens_per_seat_hour": sum(info["tokens"] for info in members) / seat_hours if seat_hours else None,
               "calls_per_seat_hour": len(calls) / seat_hours if seat_hours else None,
               "fit_sessions": sum(info["unit"] == "points" and info["cost"] is not None for info in members),
               "fits": fit_rows, "speed": speed}
        rows.append(row)
        if unit != "api_proxy_usd" and per_seat["n"]:
            solver.append({"agent": agent, "seat": seat, "band": band,
                           "per_hour": {key: per_seat[key] for key in ("low", "mid", "high")}, "speed": speed})
    order = {band: index for index, band in enumerate(RATE_BANDS)}
    rows.sort(key=lambda row: (row["agent"], row["seat"], order[row["band"]]))
    solver.sort(key=lambda row: (row["agent"], row["seat"], order[row["band"]]))
    return rows, solver


# @beacon[
#   id=usage-db-report@make_rates,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Builds agent by seat by median-context-band session rate quartiles in pool units, reusing report seat spans and meter fits plus ledger GLM/API/source prices; unions call intervals for busy hours, computes relative stream speed, and separates post-preload Conductors.,
# ]
def make_rates(db, since, until):
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM call_details WHERE timestamp>=? AND timestamp<? ORDER BY timestamp,id", (since, until))]
    sessions = {row["id"]: dict(row) for row in db.execute(
        "SELECT * FROM sessions WHERE id IN (SELECT DISTINCT session_id FROM calls WHERE timestamp>=? AND timestamp<?)",
        (since, until))}
    fits = _pool_fits(quota_fits(db, since, until))
    infos, coverage = _rate_sessions(rows, sessions, fits)
    detail, solver = _build_rate_rows(infos, fits)
    post = []
    post_since = max(since, PRELOAD_REWRITE_AT)
    if since < PRELOAD_REWRITE_AT < until:
        post_infos, _coverage = _rate_sessions([row for row in rows if row["timestamp"] >= PRELOAD_REWRITE_AT], sessions, fits)
        post, _post_solver = _build_rate_rows(post_infos, fits)
        post = [row for row in post if row["seat"] == "Conductor" and row["sessions"] >= 3]
    return {"schema": "usage-db-rates/1", "since": iso(since), "until": iso(until),
            "rows": detail, "rates": solver, "coverage": coverage,
            "conductor_since_preload": {"since": iso(post_since), "minimum_sessions": 3, "rows": post}}


def _rate_number(value):
    if value is None:
        return "—"
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    if abs(value) >= 100:
        return f"{value:.1f}"
    if abs(value) >= 1:
        return f"{value:.2f}"
    return f"{value:.3f}"


def _rate_cost(distribution):
    if not distribution["n"]:
        return "—"
    return " / ".join(_rate_number(distribution[key]) for key in ("low", "mid", "high")) + f" · n={distribution['n']}"


def _rate_unit(row):
    if row["unit"] == "api_proxy_usd":
        return "API-proxy USD (no fit)"
    if row["unit"] == "credits":
        return "GLM credits"
    if row["unit"] == "USD":
        if row["providers"] == ["openrouter"]:
            return "OpenRouter USD"
        if row["providers"] == ["opencode-go"]:
            return "Go list USD"
        return "USD"
    try:
        family = ap.provider_spec(row["providers"][0]).get("subscription_family")
    except (KeyError, ap.ProviderDataError):
        family = None
    return ap.subscription_family_display().get(family, {}).get("display_name", "Meter") + " points"


def _rate_fit(row):
    if not row["fits"]:
        return "—"
    fits = "; ".join(f"{fit['account']}: {fit['intervals']} intervals, RMSE {_rate_number(fit['rmse_points'])}"
                     for fit in row["fits"])
    prefix = f"{row['fit_sessions']}/{row['sessions']} fitted sessions" if row["unit"] == "points" else "no usable fit; API dollars only"
    return prefix + "; " + fits


def _rate_table(rows):
    lines = ["| Agent | Seat | Context band | Unit | Sessions | Seat h | Busy h | Cost / seat h p25 / p50 / p75 | Cost / busy h p25 / p50 / p75 | Tokens M / seat h | Calls / seat h | Fit |",
             "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for row in rows:
        tokens = row["tokens_per_seat_hour"] / 1e6 if row["tokens_per_seat_hour"] is not None else None
        busy = _rate_number(row["busy_hours"])
        if row["busy_hours"] is not None and row["busy_complete_sessions"] < row["sessions"]:
            busy = "≥" + busy
        lines.append("| " + " | ".join([
            row["agent"], row["seat"], row["band"], _rate_unit(row), str(row["sessions"]),
            _rate_number(row["seat_hours"]), busy,
            _rate_cost(row["cost_per_seat_hour"]), _rate_cost(row["cost_per_busy_hour"]),
            _rate_number(tokens), _rate_number(row["calls_per_seat_hour"]), _rate_fit(row)]) + " |")
    return lines


def render_rates(report):
    lines = ["# Seat rates", "", f"Window: [{report['since']}, {report['until']}).", "",
             "Each session is assigned to its median call's context band. Costs are session p25 / median / p75. "
             "Seat hours reuse the report's first-to-last span, idle included; busy hours are the union of call-in-flight intervals "
             "(≥ when some calls have no duration). Cost distributions show their session n; busy-hour costs use complete-duration sessions. "
             "Token and call rates are totals per seat hour; tokens are context + output + reasoning.", "",
             "Meter points use the report's general weekly/monthly points-per-API-dollar fit. "
             "A row without a usable fit shows API-proxy dollars only and is omitted from the solver JSON, which never mixes units. "
             "Calls without recorded duration or stream clocks (including older native Claude rows) have no busy-hour rate; "
             "without any stream timing an agent's relative speed is 1.0.", ""]
    lines += _rate_table(report["rows"])
    post = report["conductor_since_preload"]
    lines += ["", "## Conductors since the preload rewrite", "",
              f"From {post['since']}; rows with at least {post['minimum_sessions']} sessions. The pool fits remain those of the full requested window.", ""]
    if post["rows"]:
        lines += _rate_table(post["rows"])
    else:
        lines.append("No post-rewrite Conductor row has enough sessions.")
    coverage = report["coverage"]
    lines += ["", "Unknown agent, seat or median-context sessions are not guessed into solver rows: "
              f"{coverage['unknown_agent_sessions']} unknown agent, {coverage['unknown_seat_sessions']} unknown seat, "
              f"{coverage['unknown_context_sessions']} without context. Thinking-level comparisons are observational cohort effects, not causes.", ""]
    return "\n".join(lines)


def _segment_span(calls):
    wall = growth = 0
    growth_known = False
    segments = defaultdict(list)
    for call in calls:
        segments[call.get("segment_id") or call["session_id"]].append(call)
    for grouped in segments.values():
        wall += max(call["timestamp"] + (call["duration_ms"] or 0) / 1000 for call in grouped) - min(call["timestamp"] for call in grouped)
        ordered = [call["context_tokens"] for call in sorted(grouped, key=lambda call: (call["timestamp"], call["id"])) if call["context_tokens"] is not None]
        if ordered:
            growth += ordered[-1] - ordered[0]
            growth_known = True
    return wall / 3600, growth if growth_known else None


def phase_cut(rows):
    """Tokens, calls, wall hours and context growth by seat role and forward-only phase. NULL phase is its own row."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row.get("seat_role") or "unknown", row.get("phase_n"), row.get("phase"))].append(row)
    role_reads = defaultdict(int)
    for row in rows:
        role_reads[row.get("seat_role") or "unknown"] += row["cache_read"] or 0
    out = []
    for (role, number, phase), calls in grouped.items():
        wall, growth = _segment_span(calls)
        reads = sum(call["cache_read"] or 0 for call in calls)
        out.append({"seat_role": role, "phase_n": number, "phase": phase or "unplaced",
                    "round_trips": len(calls), "sessions": len({call["session_id"] for call in calls}),
                    "cache_read": reads, "cache_write": sum(call["cache_write"] or 0 for call in calls),
                    "input_uncached": sum(call["input_uncached"] or 0 for call in calls),
                    "output": sum(call["output"] or 0 for call in calls),
                    "reasoning": sum(call["reasoning"] or 0 for call in calls),
                    "share_of_role_cache_read": reads / role_reads[role] if role_reads[role] else None,
                    "wall_hours": wall, "context_growth": growth})
    return sorted(out, key=lambda row: (row["seat_role"], row["phase_n"] is None, row["phase_n"] or 0, row["phase"]))


def activity_cut(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row.get("seat_role") or "unknown", row.get("activity") or "unplaced")].append(row)
    out = []
    for (role, activity), calls in grouped.items():
        out.append({"seat_role": role, "activity": activity, "round_trips": len(calls),
                    "cache_read": sum(call["cache_read"] or 0 for call in calls)})
    return sorted(out, key=lambda row: (row["seat_role"], -row["cache_read"]))


# @beacon[
#   id=usage-db-report@refusals_cut,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Cuts the refusals table over the report window by pool (provider and account), kind and UTC hour, with retried and seat-failed counts per pool; honours the report's provider, account (its v6 billing terms mapped onto the view's provider and account columns), program (its sessions by Meta's rule, program_sessions), role and model filters through the refusal_details view.,
# ]
def refusals_cut(db, since, until, **filters):
    """Which pool said no, when, and to whom: one row per refusal event, by pool, kind and hour."""
    where, params = ["timestamp>=?", "timestamp<?"], [since, until]
    sessions = filters.get("sessions")
    if sessions is None and filters.get("program"):
        sessions = program_sessions(db, filters["program"])
    _sessions_term(where, params, sessions)
    account_columns = {"billing_provider": "provider", "billing_account_label": "account", "billing_account": "account"}
    for column, value in (("provider", filters.get("provider")),
                          ("seat_role", filters.get("role")),
                          *[(account_columns.get(key, key), value)
                            for key, value in account_terms(filters.get("account"))]):
        if value:
            where.append(f"{column}=?")
            params.append(value)
    if filters.get("model"):
        where.append("model LIKE ?")
        params.append("%" + filters["model"] + "%")
    rows = [dict(r) for r in db.execute("SELECT * FROM refusal_details WHERE " + " AND ".join(where), params)]
    pools, kinds, hours = defaultdict(Counter), Counter(), Counter()
    for row in rows:
        pool = (row.get("provider") or "unknown", row.get("account") or "unknown")
        pools[pool][row.get("kind") or "other"] += 1
        pools[pool]["_total"] += 1
        pools[pool]["_retried"] += bool(row.get("retried"))
        pools[pool]["_seat_failed"] += row.get("seat_failed") == 1
        kinds[row.get("kind") or "other"] += 1
        hour = datetime.fromtimestamp((row["timestamp"] // 3600) * 3600, timezone.utc)
        hours[hour.strftime("%Y-%m-%d %H:00")] += 1
    by_pool = [{"provider": pool[0], "account": pool[1], "refusals": counts["_total"],
                "by_kind": {kind: n for kind, n in sorted(counts.items()) if not kind.startswith("_")},
                "retried": counts["_retried"], "seat_failed": counts["_seat_failed"]}
               for pool, counts in sorted(pools.items())]
    return {"total": len(rows), "by_pool": by_pool, "by_kind": dict(sorted(kinds.items())),
            "by_hour": [{"hour": hour, "refusals": n} for hour, n in sorted(hours.items())]}


def number(value, digits=1):
    return "unknown" if value is None else f"{value:,.{digits}f}"


def _token_cell(value, unit, digits, suffix):
    return "unknown" if value is None else f"{value / unit:.{digits}f}{suffix}"


def _pct(fraction):
    return "—" if fraction is None else f"{100 * fraction:.1f}%"


def _reads(value):
    return "—" if value is None else f"{value:.1f}"


def _conductor_loading_lines(loading):
    backends = loading["backends"]
    total = loading["total"]
    if not backends:
        return ["", "## Conductor loading", "",
                "No Conductor session with a loaded context matches this report."]
    den = loading["denominators"]
    peak = max([abs(total[key]) for key, _label in LOADING_PARTS] + [abs(v) for v in den.values()])
    if peak >= 1e9:
        unit, digits, suffix, unit_name = 1e9, 2, "B", "billions"
    elif peak >= 1e6:
        unit, digits, suffix, unit_name = 1e6, 2, "M", "millions"
    elif peak >= 1e3:
        unit, digits, suffix, unit_name = 1e3, 1, "K", "thousands"
    else:
        unit, digits, suffix, unit_name = 1, 0, "", "tokens"
    parts = []
    show_other = any(row["carry_other"] for row in backends)
    for key, label in LOADING_PARTS:
        if key == "growth" and show_other:
            parts.append(("carry_other", "· other phase"))
        parts.append((key, label))
    headers = ["Part", *[row["label"] for row in backends], "Total", "of Conductor", "of fleet", "of subscription"]
    lines = ["", "## Conductor loading", "",
             "Input tokens (fresh + cache read + cache write) for Conductor sessions with a loaded context. "
             "The base is the first call (system prompt, tool schemas and ignition) and would be there with no loading. "
             "Loading calls and the later carry are different calls, so they add; only the part above the base is caused by loading.",
             "",
             "Token columns are " + unit_name + ". Shares use Conductor "
             + _token_cell(den["conductor"], unit, digits, suffix) + ", fleet "
             + _token_cell(den["fleet"], unit, digits, suffix) + ", subscription-only "
             + _token_cell(den["subscription"], unit, digits, suffix) + " (not openrouter).",
             "",
             "| " + " | ".join(headers) + " |",
             "| " + " | ".join(["---"] + ["---:"] * (len(headers) - 1)) + " |"]
    for key, label in parts:
        cells = [label, *[_token_cell(row[key], unit, digits, suffix) for row in backends],
                 _token_cell(total[key], unit, digits, suffix),
                 _pct(total["shares"][key]["conductor"]), _pct(total["shares"][key]["fleet"]),
                 _pct(total["shares"][key]["subscription"])]
        lines.append("| " + " | ".join(cells) + " |")
    session_bits = ", ".join(f"{row['label']} {row['sessions']:,}" for row in backends)
    read_bits = "; ".join(
        f"{row['label']} {_reads(row['rereads_loading'])} + {_reads(row['rereads_after'])}" for row in backends)
    fleet_bits = ", ".join(
        f"{row['label']} {_pct(row['shares']['loading_above_base']['fleet'])}" for row in backends)
    lines += ["",
              f"Sessions with a loaded context: {session_bits} ({total['sessions']:,}).",
              "Re-reads per loaded token: " + _reads(total["rereads"]) + " ("
              + _reads(total["rereads_loading"]) + " while loading + "
              + _reads(total["rereads_after"]) + " after); " + read_bits + ".",
              "Loading above the base, of the fleet: " + fleet_bits + "."]
    return lines


def render(report, detail=True):
    lines = ["# Where the tokens go", "", f"Window: [{report['since']}, {report['until']}).", "",
             "Seat-hour rates include observed waits and idle gaps; they are budget baselines, not busy-only rates.", "",
             "## Totals by program", "", "| Program | Trips | Cache read M | Cache write M | Fresh M | Output M | Reasoning M | GLM credits |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in report["programs"]:
        lines.append("| " + " | ".join([r["program"], str(r["round_trips"]), *[number((r["tokens"][k]["total"] or 0) / 1e6, 3) if r["tokens"][k]["total"] is not None else "unknown" for k in TOKENS[:5]], number(r["glm_credits"])]) + " |")
    lines += ["", "## By phase", "",
              "Phase is forward-only inside a job segment. Activity is what that call did. Unplaced means the phase could not be determined.",
              "Wall hours are the span of the phase's calls in each segment, including gaps. Context growth is last context minus first, in millions of tokens.",
              "", "| Seat type | Phase | Trips | Cache read M | Share of role's reads | Wall hours | Context growth M |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for row in report.get("by_phase") or []:
        lines.append("| " + " | ".join([
            row["seat_role"], f"{row['phase_n'] or '—'} {row['phase']}", str(row["round_trips"]),
            number(row["cache_read"] / 1e6, 3),
            number(None if row["share_of_role_cache_read"] is None else 100 * row["share_of_role_cache_read"], 1),
            number(row["wall_hours"], 2),
            number(None if row["context_growth"] is None else row["context_growth"] / 1e6, 3)]) + " |")
    if report.get("conductor_loading"):
        lines += _conductor_loading_lines(report["conductor_loading"])
    lines += ["", "## Drain by seat type", "", "| Seat type | Trips | Seat hours | Trips / seat hour | Cache read M | Read M / seat hour | GLM credits / seat hour | API proxy $ / seat hour |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in report["roles"]:
        read = r["tokens"]["cache_read"]["total"]
        lines.append("| " + " | ".join([r["seat_role"], str(r["round_trips"]), number(r["seat_hours"], 2), number(r["round_trips_per_seat_hour"]), number(read / 1e6 if read is not None else None, 3), number(read / 1e6 / r["seat_hours"] if read is not None and r["seat_hours"] else None, 3), number(r["glm_credits_per_seat_hour"]), number(r["api_proxy_usd_per_seat_hour"], 3)]) + " |")
    if detail:
        lines += ["", "## Program × seat type × model × thinking level", "", "Cache read, context and total distributions are min / mean / median / p90 / max, in thousands of tokens. Other token columns are totals in millions. Full per-class distributions are also in JSON.", "", "| Program | Seat type | Provider / model | Level | Tier | Trips | Trips / hour | Cache read KT distribution | Context KT distribution | Total KT distribution | Write M | Fresh M | Output M | Reasoning M |", "|---|---|---|---|---|---:|---:|---|---|---|---:|---:|---:|---:|"]
        for r in report["matrix"]:
            dist = lambda k: " / ".join(number(r["tokens"][k][s] / 1000 if r["tokens"][k][s] is not None else None, 1) for s in ("min", "mean", "median", "p90", "max"))
            lines.append("| " + " | ".join([r["program"], r["seat_role"], r["provider"] + "/" + r["model"], r["thinking_level"], r["service_tier"], str(r["round_trips"]), number(r["round_trips_per_seat_hour"]), dist("cache_read"), dist("context_tokens"), dist("total_tokens"), *[number(r["tokens"][k]["total"] / 1e6 if r["tokens"][k]["total"] is not None else None, 3) for k in TOKENS[1:5]]]) + " |")
    lines += ["", "## GLM Flash targets", "", f"A {report['weekly_glm_credits']:,.0f}-credit week, each seat running {report['hours_per_seat']:g} hours per week. Fractional seats are duty cycle: 0.1 means one seat for one tenth of those hours. Prices are exact; unchanged workload and cadence are conditional. Calendar-week seats use 20 peak and 148 off-peak hours when each seat runs all 168 hours.", "", "| Seat type | Observed source model | Level | Calls | Flash credits / hour, peak | Off-peak | Parallel seats, peak | Off-peak | Calendar-week seats |", "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in report["glm_targets"]:
        lines.append("| " + " | ".join([r["seat_role"], r["source_provider"] + "/" + r["source_model"], r["thinking_level"], str(r["sample_calls"]), number(r["flash_peak_credits_per_seat_hour"]), number(r["flash_offpeak_credits_per_seat_hour"]), number(r["parallel_seats_peak"], 3), number(r["parallel_seats_offpeak"], 3), number(r["parallel_seats_calendar_week"], 3)]) + " |")
    lines += ["", "## Quota calibration", ""]
    for fit in report["quota_fits"]:
        lines.append(f"- {fit['provider']} / {fit['account']} / {fit['window']}: {len(fit['intervals'])} usable intervals, {fit['readings']} readings; {fit['status']}. Points per API-proxy dollar: {number(fit['points_per_api_proxy_usd'], 4)}; RMSE: {number(fit['rmse_points'], 3)} points. Exclusions: {json.dumps(fit['rejected_intervals'], ensure_ascii=False)}.")
    if not report["quota_fits"]:
        lines.append("No meter series in this window. Run `oc.sh usage_db sample` to accumulate observations.")
    if report["fitted_targets"]:
        lines += ["", "Conditional meter targets:"]
        for r in report["fitted_targets"]:
            lines.append(f"- {r['provider']} / {r['account']} / {r['window']} · {r['seat_role']} · {r['model']} · {r['thinking_level']}: {number(r['points_per_seat_hour'], 3)} points per seat hour; {number(r['parallel_seats_for_budget'], 3)} seats at {r['hours_per_seat']:g} hours each per week for {number(r['weekly_budget_points'], 2)} points per week.")
    refusals = report.get("refusals") or {}
    lines += ["", "## Refusals", "",
              "One row per refusal event: the pool said no — a used-up window, a concurrency cap, a risk "
              "control, a full cell — whether the proxy recovered by retrying or the seat fell back. "
              "`seat failed` counts events whose session made no further call afterwards.",
              "", "| Pool | Refusals | Retried | Seat failed | By kind |", "|---|---:|---:|---:|---|"]
    pools = refusals.get("by_pool") or []
    for r in pools:
        kinds = ", ".join(f"{kind} {n}" for kind, n in r["by_kind"].items()) or "—"
        lines.append("| " + " | ".join([f"{r['provider']} / {r['account']}", str(r["refusals"]),
                                        str(r["retried"]), str(r["seat_failed"]), kinds]) + " |")
    if not pools:
        lines.append("No refusal event in this window.")
    if refusals.get("by_hour"):
        window_hours = refusals["by_hour"]
        shown = window_hours[-24:]
        lines += ["", "Refusals per UTC hour" + (f" (last {len(shown)} hours of the window; all hours in JSON):" if len(window_hours) > len(shown) else ":"),
                  "", "| Hour (UTC) | Refusals |", "|---|---:|"]
        for r in shown:
            lines.append(f"| {r['hour']} | {r['refusals']} |")
    lines += ["", "## Coverage and method", "", json.dumps(report["coverage"], ensure_ascii=False), ""]
    lines.extend("- " + item for item in report["method"])
    return "\n".join(lines) + "\n"


def context_band(tokens):
    """A call's context band from its own context_tokens; unknown when not recorded."""
    if tokens is None:
        return "unknown"
    if tokens < 100_000:
        return "under 100K"
    if tokens <= 250_000:
        return "100–250K"
    return "over 250K"


try:
    from zoneinfo import ZoneInfo
    EASTERN = ZoneInfo("America/New_York")
except Exception:  # no system time-zone database: fixed Eastern Standard Time
    EASTERN = timezone(timedelta(hours=-5), "EST")

EASTERN_BLOCKS = tuple((hour, f"{hour:02d}–{hour + 3:02d} ET") for hour in range(0, 24, 3))


def eastern_block(stamp):
    """(three-hour block label, 'weekday' or 'weekend') in America/New_York local time."""
    local = datetime.fromtimestamp(stamp, timezone.utc).astimezone(EASTERN)
    label = next(name for start, name in EASTERN_BLOCKS if start == (local.hour // 3) * 3)
    return label, "weekend" if local.weekday() >= 5 else "weekday"


def _filled(value):
    return value if value not in (None, "") else "unknown"


_SPEED_COLUMNS = ("session_id", "timestamp", "provider", "model", "thinking_level", "context_tokens",
                  "output", "reasoning", "streamed_duration_ms", "first_output_ms", "duration_ms",
                  "program_root", "program_kind", "seat_role", "agent")


def _speed_calls(db, since, until):
    rows = []
    for row in db.execute("SELECT " + ", ".join(_SPEED_COLUMNS) +
                          " FROM call_details WHERE timestamp>=? AND timestamp<?", (since, until)):
        call = dict(zip(_SPEED_COLUMNS, row))
        stream = call["streamed_duration_ms"]
        call["timed"] = stream is not None
        call["stream_ms"] = stream - (call["first_output_ms"] or 0) if call["timed"] else None
        if call["timed"]:
            tokens = (call["output"] or 0) + (call["reasoning"] or 0)
            call["tokens"] = tokens
            call["tokens_per_second"] = tokens * 1000.0 / call["stream_ms"] if call["stream_ms"] > 0 else None
        else:
            call["tokens"] = None
            call["tokens_per_second"] = None
        call["context_band"] = context_band(call["context_tokens"])
        call["eastern_block"], call["day_kind"] = eastern_block(call["timestamp"])
        rows.append(call)
    return rows


def _speed_groups(calls, axes):
    grouped = defaultdict(list)
    for call in calls:
        grouped[tuple(_filled(call[axis]) for axis in axes)].append(call)
    return grouped


def _speed_row(key, calls, axes):
    timed = [call for call in calls if call["timed"]]
    waits = [call["first_output_ms"] for call in timed if call["first_output_ms"] is not None]
    per_call = [call["tokens_per_second"] for call in timed if call["tokens_per_second"] is not None]
    stream_total = sum(call["stream_ms"] for call in timed)
    hours = exposure(calls)
    row = dict(zip(axes, key))
    row.update({"sessions": len({call["session_id"] for call in calls}),
                "calls": len(calls), "timed_calls": len(timed), "no_timing_calls": len(calls) - len(timed),
                "tokens_per_second": sum(call["tokens"] for call in timed) * 1000.0 / stream_total if stream_total else None,
                "median_call_tokens_per_second": statistics.median(per_call) if per_call else None,
                "first_output": stats(waits),
                "calls_per_seat_hour": len(calls) / hours if hours else None})
    return row


def _speed_references(calls):
    """Median per-call tokens a second by provider × model × context band: the slow-today baseline."""
    grouped = defaultdict(list)
    for call in calls:
        if call["tokens_per_second"] is not None:
            grouped[(_filled(call["provider"]), _filled(call["model"]), call["context_band"])].append(call["tokens_per_second"])
    return {key: statistics.median(values) for key, values in grouped.items()}


def _speed_running(calls, until, references, stamps=None):
    """The running seats of the last hour, each labelled with its program by the report's one rule (``row_program``:
    the stamp first, then a real root), as every other table of the report is."""
    grouped = defaultdict(list)
    cutoff = until - 3600
    for call in calls:
        if call["timestamp"] >= cutoff:
            grouped[call["session_id"]].append(call)
    rows = []
    for session_id, group in grouped.items():
        last = max(group, key=lambda call: call["timestamp"])
        timed = [call for call in group if call["timed"]]
        waits = [call["first_output_ms"] for call in timed if call["first_output_ms"] is not None]
        stream_total = sum(call["stream_ms"] for call in timed)
        contexts = [call["context_tokens"] for call in group if call["context_tokens"] is not None]
        band = context_band(max(contexts) if contexts else None)
        tokens_per_second = sum(call["tokens"] for call in timed) * 1000.0 / stream_total if stream_total else None
        reference = references.get((_filled(last["provider"]), _filled(last["model"]), band))
        rows.append({"session_id": session_id,
                     "program": _filled(row_program(last, stamps or {})), "seat_role": _filled(last["seat_role"]),
                     "agent": _filled(last["agent"]), "provider": _filled(last["provider"]),
                     "model": _filled(last["model"]), "thinking_level": _filled(last["thinking_level"]),
                     "context_band": band, "context_tokens": max(contexts) if contexts else None,
                     "calls_last_hour": len(group), "timed_calls": len(timed),
                     "tokens_per_second": tokens_per_second,
                     "first_output_s": statistics.mean(waits) / 1000.0 if waits else None,
                     "minutes_since_last_call": (until - last["timestamp"]) / 60.0,
                     "reference_tokens_per_second": reference,
                     "flag": ("slow_today" if tokens_per_second < 0.5 * reference else "ok")
                             if tokens_per_second is not None and reference is not None else None})
    rows.sort(key=lambda row: (row["flag"] != "slow_today", row["minutes_since_last_call"]))
    return rows


# @beacon[
#   id=usage-db-report@make_speed_report,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Computes effective tokens per second — output plus reasoning over stream time after first output, summed over timed calls — by provider, model, thinking level and context band with waits to first output, optionally split by Eastern-time three-hour block and weekday, plus the running-seats view flagged against each model's own window median, each seat labelled with its program by the report's one rule (row_program: Meta's program_of_row).,
# ]
def make_speed_report(db, since, until, *, by_hour=False, running=False):
    calls = _speed_calls(db, since, until)
    axes = ("provider", "model", "thinking_level", "context_band")
    rows = [_speed_row(key, group, axes) for key, group in _speed_groups(calls, axes).items()]
    rows.sort(key=lambda row: (row["tokens_per_second"] is None, -(row["tokens_per_second"] or 0.0)))
    timed = [call for call in calls if call["timed"]]
    stream_total = sum(call["stream_ms"] for call in timed)
    report = {"schema": "usage-db-speed/1", "since": iso(since), "until": iso(until),
              "definition": ("Effective tokens a second = (output + reasoning) * 1000 / "
                             "(streamed_duration_ms - coalesce(first_output_ms, 0)), summed over the window's calls. "
                             "A call with no stream timing is excluded from every rate and counted."),
              "totals": {"calls": len(calls), "timed_calls": len(timed),
                         "no_timing_calls": len(calls) - len(timed),
                         "sessions": len({call["session_id"] for call in calls}),
                         "tokens_per_second": sum(call["tokens"] for call in timed) * 1000.0 / stream_total
                         if stream_total else None},
              "rows": rows, "by_hour": None, "running": None,
              "method": [
                  "Stream time after the first output is streamed_duration_ms - first_output_ms; a call whose first output was not recorded streams from its request start.",
                  "Calls whose native rows carry no stream timing (native Claude today) are excluded from every rate and counted in no_timing_calls.",
                  "Context bands come from each call's own context_tokens: under 100K, 100–250K, over 250K, unknown when not recorded.",
                  "Calls per seat hour divides a group's calls by summed per-session observed first-to-last spans (the report's seat hours), including waits and idle gaps.",
                  "Eastern-time blocks are America/New_York local three-hour blocks; weekday is Monday–Friday there, weekend Saturday–Sunday. Without a system time-zone database the zone falls back to fixed EST.",
                  "The running view compares a session's last-hour tokens a second with the median per-call tokens a second of its model and context band over this window; under half is slow_today. No timing in the hour, or no baseline: no flag."]}
    if by_hour:
        hour_axes = axes + ("day_kind", "eastern_block")
        hour_rows = [_speed_row(key, group, hour_axes)
                     for key, group in _speed_groups(calls, hour_axes).items()]
        hour_rows.sort(key=lambda row: (row["day_kind"], row["eastern_block"],
                                        row["tokens_per_second"] is None, -(row["tokens_per_second"] or 0.0)))
        report["by_hour"] = hour_rows
    if running:
        recent = [call for call in calls if call["timestamp"] >= until - 3600]
        report["running"] = _speed_running(calls, until, _speed_references(calls), _stamps(db, recent))
    return report


def render_speed(report):
    totals = report["totals"]
    lines = ["# Speed: tokens a second", "",
             f"Window: [{report['since']}, {report['until']}). {totals['calls']:,} calls, "
             f"{totals['timed_calls']:,} timed, {totals['no_timing_calls']:,} with no timing; "
             f"{totals['sessions']:,} sessions; {number(totals['tokens_per_second'])} tokens a second overall.",
             report["definition"], "",
             "## Tokens a second by model and context band", "",
             "Tokens a second sums output plus reasoning over stream time after each call's first output. "
             "The wait columns are the median and 90th-percentile time to first output over timed calls that recorded one, in seconds. "
             "Calls per seat hour uses the report's seat hours (observed spans, waits included).",
             "", "| Provider / model | Level | Context | Calls | No timing | Tokens/s | Call median | First out s | First out p90 s | Calls / seat hour | Sessions |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in report["rows"]:
        wait, wait_p90 = row["first_output"]["median"], row["first_output"]["p90"]
        lines.append("| " + " | ".join([
            f"{row['provider']}/{row['model']}", row["thinking_level"], row["context_band"],
            f"{row['calls']:,}", str(row["no_timing_calls"]),
            number(row["tokens_per_second"]), number(row["median_call_tokens_per_second"]),
            number(wait / 1000.0 if wait is not None else None, 1),
            number(wait_p90 / 1000.0 if wait_p90 is not None else None, 1),
            number(row["calls_per_seat_hour"], 2), f"{row['sessions']:,}"]) + " |")
    if report["by_hour"] is not None:
        lines += ["", "## Tokens a second by Eastern-time block", "",
                  "Three-hour blocks in America/New_York local time; weekday is Monday–Friday there, weekend Saturday–Sunday. "
                  "This is where a fast variant can be compared against its ordinary twin by time of day.",
                  "", "| Provider / model | Level | Context | Day | Block | Calls | Tokens/s | First out s | Calls / seat hour |",
                  "|---|---|---|---|---|---:|---:|---:|---:|"]
        for row in report["by_hour"]:
            wait = row["first_output"]["median"]
            lines.append("| " + " | ".join([
                f"{row['provider']}/{row['model']}", row["thinking_level"], row["context_band"],
                row["day_kind"], row["eastern_block"], f"{row['calls']:,}",
                number(row["tokens_per_second"]),
                number(wait / 1000.0 if wait is not None else None, 1),
                number(row["calls_per_seat_hour"], 2)]) + " |")
    if report["running"] is not None:
        lines += ["", "## Running seats, last hour", "",
                  "Every session with a call in the window's last hour. Tokens a second is that hour's effective rate; "
                  "the model median is the per-call median of its model and context band over the whole window; "
                  "under half of it is slow_today. Sessions whose calls carry no timing (native Claude today) show calls and idle time only.",
                  "", "| Program | Role | Agent | Provider / model | Level | Band | Calls 1h | Tokens/s | First out s | Model median | Idle min | Flag |",
                  "|---|---|---|---|---|---|---:|---:|---:|---:|---:|---|"]
        for row in report["running"]:
            lines.append("| " + " | ".join([
                row["program"], row["seat_role"], row["agent"],
                f"{row['provider']}/{row['model']}", row["thinking_level"], row["context_band"],
                str(row["calls_last_hour"]), number(row["tokens_per_second"]),
                number(row["first_output_s"], 1), number(row["reference_tokens_per_second"]),
                number(row["minutes_since_last_call"], 0), row["flag"] or "—"]) + " |")
    return "\n".join(lines) + "\n"
