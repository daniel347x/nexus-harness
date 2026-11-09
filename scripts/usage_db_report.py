"""Deterministic statistics and explicit, conditional seat-budget arithmetic."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import statistics

from usage_db_prices import FAST_MULTIPLIER, glm_cost

TOKENS = ("cache_read", "cache_write", "input_uncached", "output", "reasoning", "context_tokens", "total_tokens")
AXES = ("program_root", "seat_role", "provider", "model", "thinking_level", "service_tier")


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


def where_clause(since, until, program=None, role=None, model=None, level=None, account=None, provider=None):
    where, params = ["timestamp>=?", "timestamp<?"], [since, until]
    for key, value in (("program_root", program), ("seat_role", role), ("thinking_level", level), ("billing_account", account), ("provider", provider)):
        if value:
            where.append(f"{key}=?")
            params.append(value)
    if model:
        where.append("model LIKE ?")
        params.append("%" + model + "%")
    return " AND ".join(where), params


# @beacon[
#   id=usage-db-report@quota_fits,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Fits meter deltas to a fixed public-price proxy only where call-account binding and non-reset intervals are present; retains per-class traffic and rejected intervals without claiming independently measured token weights.,
# ]
def quota_fits(db, since, until):
    groups = defaultdict(list)
    for row in db.execute("SELECT * FROM quota_readings WHERE observed_at>=? AND observed_at<=? AND used_percent IS NOT NULL ORDER BY observed_at", (since, until)):
        groups[(row["provider"], row["account"], row["window"])].append(dict(row))
    providers = {"claude": "anthropic", "chatgpt": "openai", "kimi": "kimi-code-plan-global", "grok": "xai"}
    result = []
    for (provider, account, window), readings in sorted(groups.items()):
        native_provider = providers.get(provider)
        if not native_provider:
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
            if provider == "kimi" and ("5" in window or "hour" in window.lower()) and "month" not in window.lower():
                rejected["Rolling expiry cannot be separated from new use"] += 1
                continue
            calls = [dict(r) for r in db.execute("SELECT * FROM calls WHERE provider=? AND timestamp>=? AND timestamp<?", (native_provider, a["observed_at"], b["observed_at"]))]
            if ":" in window and not (provider == "kimi" and window.endswith(":code")):
                scope = window.split(":", 1)[1]
                calls = [r for r in calls if scope.lower() in (r["model"] or "").lower()]
            own = [r for r in calls if r["billing_account"] == account]
            unbound = sum(r["billing_account"] in (None, "unknown", "") for r in calls)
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
                       "budget_period": "month" if "month" in window.lower() else "week" if "week" in window.lower() or "seven" in window.lower() else "this window",
                       "weekly_budget_points": 100 * 7 / 30.4375 if "month" in window.lower() else 100})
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


# @beacon[
#   id=usage-db-report@make_report,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reports the full program by role by model by level matrix, a forward-only by-phase cut, seat-span drain, recent pool users, context-growth bins and conditional GLM and meter-fit budgets.,
# ]
def make_report(db, since, until, *, hours=168, weekly_credits=140000, **filters):
    where, params = where_clause(since, until, **filters)
    rows = [dict(r) for r in db.execute("SELECT * FROM call_details WHERE " + where + " ORDER BY timestamp,id", params)]
    for row in rows:
        row["total_tokens"] = ((row["context_tokens"] or 0) + (row["output"] or 0) + (row["reasoning"] or 0)
                               if row["usage_known"] else None)
    window_hours = (until - since) / 3600
    matrix = aggregate(rows, window_hours=window_hours)
    role_rows = aggregate(rows, ("seat_role",), window_hours)
    programs = aggregate(rows, ("program_root",), window_hours)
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
        native = {"claude": "anthropic", "chatgpt": "openai", "kimi": "kimi-code-plan-global", "grok": "xai"}[fit["provider"]]
        for pool in aggregate([r for r in rows if r["provider"] == native and r["billing_account"] == fit["account"]], ("seat_role", "model", "thinking_level")):
            rate = pool["api_proxy_usd_per_seat_hour"]
            if rate is not None and rate > 0:
                fitted_targets.append({"provider": fit["provider"], "account": fit["account"], "window": fit["window"],
                    "seat_role": pool["seat_role"], "model": pool["model"], "thinking_level": pool["thinking_level"],
                    "points_per_seat_hour": rate * slope,
                    "parallel_seats_for_budget": fit["weekly_budget_points"] / (rate * slope * hours),
                    "weekly_budget_points": fit["weekly_budget_points"], "budget_period": fit["budget_period"],
                    "hours_per_seat": hours, "condition": fit["status"]})
    phased = phase_cut(rows)
    return {"schema": "usage-db-report/2", "since": iso(since), "until": iso(until), "filters": filters,
            "by_phase": phased, "by_activity": activity_cut(rows),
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
                       "Meter fits fix public-price class ratios and fit one slope per account/window; collinear classes are not independently identified. Five-minute samples over hours and persisted call-account identity would improve them.",
                       "Monthly meter budgets are prorated to a week using a 30.4375-day average month, rather than spending a whole month every week. A continuous Singapore calendar week has 20 peak and 148 off-peak hours."]}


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


def number(value, digits=1):
    return "unknown" if value is None else f"{value:,.{digits}f}"


def render(report, detail=True):
    lines = ["# Where the tokens go", "", f"Window: [{report['since']}, {report['until']}).", "",
             "Seat-hour rates include observed waits and idle gaps; they are budget baselines, not busy-only rates.", "",
             "## Totals by program", "", "| Program | Trips | Cache read M | Cache write M | Fresh M | Output M | Reasoning M | GLM credits |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in report["programs"]:
        lines.append("| " + " | ".join([r["program_root"], str(r["round_trips"]), *[number((r["tokens"][k]["total"] or 0) / 1e6, 3) if r["tokens"][k]["total"] is not None else "unknown" for k in TOKENS[:5]], number(r["glm_credits"])]) + " |")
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
    lines += ["", "## Drain by seat type", "", "| Seat type | Trips | Seat hours | Trips / seat hour | Cache read M | Read M / seat hour | GLM credits / seat hour | API proxy $ / seat hour |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in report["roles"]:
        read = r["tokens"]["cache_read"]["total"]
        lines.append("| " + " | ".join([r["seat_role"], str(r["round_trips"]), number(r["seat_hours"], 2), number(r["round_trips_per_seat_hour"]), number(read / 1e6 if read is not None else None, 3), number(read / 1e6 / r["seat_hours"] if read is not None and r["seat_hours"] else None, 3), number(r["glm_credits_per_seat_hour"]), number(r["api_proxy_usd_per_seat_hour"], 3)]) + " |")
    if detail:
        lines += ["", "## Program × seat type × model × thinking level", "", "Cache read, context and total distributions are min / mean / median / p90 / max, in thousands of tokens. Other token columns are totals in millions. Full per-class distributions are also in JSON.", "", "| Program | Seat type | Provider / model | Level | Tier | Trips | Trips / hour | Cache read KT distribution | Context KT distribution | Total KT distribution | Write M | Fresh M | Output M | Reasoning M |", "|---|---|---|---|---|---:|---:|---|---|---|---:|---:|---:|---:|"]
        for r in report["matrix"]:
            dist = lambda k: " / ".join(number(r["tokens"][k][s] / 1000 if r["tokens"][k][s] is not None else None, 1) for s in ("min", "mean", "median", "p90", "max"))
            lines.append("| " + " | ".join([r["program_root"], r["seat_role"], r["provider"] + "/" + r["model"], r["thinking_level"], r["service_tier"], str(r["round_trips"]), number(r["round_trips_per_seat_hour"]), dist("cache_read"), dist("context_tokens"), dist("total_tokens"), *[number(r["tokens"][k]["total"] / 1e6 if r["tokens"][k]["total"] is not None else None, 3) for k in TOKENS[1:5]]]) + " |")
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
    lines += ["", "## Coverage and method", "", json.dumps(report["coverage"], ensure_ascii=False), ""]
    lines.extend("- " + item for item in report["method"])
    return "\n".join(lines) + "\n"
