"""Every subscription limit, without picking a winning window or taking action.

Stage 1's provisional shape uses ``size``, ``reset`` and ``width``. ``source_kind``
and ``source_id`` preserve the normalized meter vocabulary for Stage 2's adapter.
Points always belong to ONE allowance. In particular Fable's 100 points are not
100 general Claude points: its explicit parent conversion is data, not more room.
"""
from __future__ import annotations

import copy
import math
import time
from datetime import datetime, timedelta, timezone

from allocator_providers import load_provider_data


def number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


# @beacon[
#   id=allocator-windows@has_paced_line,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Identifies account and scoped dated pace lines in either window vocabulary; scoped lines constrain their own work without creating another share and short-window watches stay separate.,
# ]
def has_paced_line(window):
    """A scoped dated allowance has pace too, but only account windows own buckets."""
    kind = window.get("source_kind") or window.get("kind")
    dated_kind = kind in {"weekly", "monthly", "daily", "period", "cash_day"} or (
        kind == "cash" and window.get("period") == "daily")
    return (dated_kind and
            not window.get("opens_at_first_use") and not window.get("rolling") and
             number(window.get("resets_at", window.get("reset"))) is not None)


# @beacon[
#   id=allocator-windows@model_available,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads explicit model unavailability from the existing account windows; missing unknown stale or expired readings keep the route open without inventing a gate.,
# ]
def model_available(window, seat, *, now=None):
    """Only a current explicit false removes this model's route."""
    from oc_allocator_price import window_stale
    if (window.get("basis") == "stale" or window.get("stale") is True or
            now is not None and window_stale(window, now)):
        return True
    model = str(seat or "").partition("@")[0].rsplit("/", 1)[-1]
    return (window.get("models") or {}).get(model, {}).get("available") is not False


def _reset(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def _basis(account):
    if account.get("stale") or account.get("status") not in (None, "ok"):
        return "stale"
    return "estimate" if account.get("provider") == "ledger" else "measured"


def _reserve_shares(accounts, total, weights, selected):
    """Hold the fleet reserve on this look's new-work login; old weights are ignored."""
    claude = [a for a in accounts if a.get("provider") == "claude"]
    chosen = next((a for a in claude if selected in (a["id"], (a.get("account") or {}).get("label"))), None)
    chosen = chosen or next((a for a in claude if (a.get("account") or {}).get("active") is True), None)
    if chosen is None and claude:
        chosen = min(claude, key=lambda a: (min((_reset(w.get("resets_at")) or float("inf")
                                                for w in a.get("windows") or []), default=float("inf")), a["id"]))
    basis = f"new-work login {chosen['id']}" if chosen else "new-work login unavailable"
    return {a["id"]: total if a is chosen else 0 for a in claude}, basis


def _conversion(account, raw, data):
    provider, aid = account.get("provider"), account["id"]
    if provider == "kimi" and raw.get("kind") == "rolling_5h":
        parent = next((w for w in account.get("windows") or []
                       if w.get("kind") == "monthly" and w.get("scope", "account") == "account"), None)
        spec = data.get("conversions", {}).get("kimi", {})
        ratio = number(spec.get("five_hour_to_monthly"))
    elif provider == "claude" and raw.get("scope") == "model" and "fable" in str(raw.get("model")).lower():
        parent = next((w for w in account.get("windows") or []
                       if w.get("kind") == "weekly" and w.get("scope", "account") == "account"), None)
        spec = data.get("conversions", {}).get("claude", {})
        ratio = number(spec.get("fable_to_weekly"))
    else:
        return None
    if not parent or not ratio or ratio <= 0:
        return None
    return {"parent": f"{aid}/{parent['id']}", "ratio": ratio,
            "direction": "window_points_per_parent_point", "basis": spec.get("basis", "estimate"),
            "source": spec.get("source")}


def _ledger_units(row, account, settings):
    """Exact dollar display only when all observed spend has one allowance.

    Mixed Go models keep normalized account-share points; model dollar allowances
    remain beside that shared meter. Never pick a dominant model's denominator.
    """
    spec = settings or {}
    limits = {m: float(v) for m, v in (spec.get("limits") or {}).items() if number(v) is not None}
    shares = {str(w.get("id")): number(w.get("share")) for w in spec.get("windows") or []}
    share = shares.get(row["source_id"])
    if share is None:
        row["notes"].append("No registry share available; the normalized account-share meter is shown.")
        return
    row["model_limits_usd"] = {m: value * share for m, value in limits.items()}
    spent = (account.get("provider_data") or {}).get("spend_usd") or {}
    observed_models = {m for amounts in spent.values() if isinstance(amounts, dict)
                       for m, value in amounts.items() if number(value) is not None and value > 0}
    denominators = {limits.get(m, limits.get("*")) for m in observed_models} if observed_models else set(limits.values())
    if len(denominators) != 1 or None in denominators:
        return
    allowance = next(iter(denominators)) * share
    row["share_meter"] = {"unit": row["unit"], "size": row["size"], "used": row["used"],
                         "percent_used": row["percent_used"]}
    row["unit"], row["size"] = "usd", allowance
    amounts = spent.get(row["source_id"]) or {}
    if amounts and all(number(v) is not None for v in amounts.values()):
        row["used"] = sum(float(v) for v in amounts.values())
    elif row["used"] is not None:
        row["used"] = row["used"] / 100 * allowance
    row["meter_used"] = row["used"]


def _apply_estimates(row, calls, now):
    if row["used"] is None:
        return
    pace = row.get("pace") or {}
    estimate = number(pace.get("estimated_percent_used"))
    covered = row["observed_at"]
    if pace.get("estimated") and estimate is not None and row["size"] is not None:
        row["used"] = estimate / 100 * row["size"]  # replacement, never meter + estimate
        covered = now  # attach_pace already includes own calls through this look
    if covered is None:
        return  # without a meter watermark there is no sound additive baseline
    extra = 0
    for call in calls:
        stamp, amount = number(call.get("at")), number(call.get("amount"))
        if (call.get("window") != row["id"] or call.get("unit") != row["unit"] or stamp is None
                or amount is None or not covered < stamp <= now):
            continue
        if row["reset"] is not None and stamp >= row["reset"]:
            continue  # these calls belong to the next period, not this old reading
        if row["rolling"] and row["width"] and stamp <= now - row["width"]:
            continue
        extra += amount
    row["used"] += extra
    if extra and row["basis"] == "measured":
        row["basis"] = "estimate"


# @beacon[
#   id=allocator-windows@paced_room,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Returns a dated window's cumulative room at the data-owned landing aim after the once-assigned reserve; five-hour rolling and disabled wallet windows have no paced room and no reset is borrowed.,
# ]
def paced_room(window: dict, end: float, *, now: float) -> float | None:
    """Room in this period only. Rebuild from a new reading for the next period.

    Cash follows its whole daily line, not the subscription landing aim. A
    negative result is real debt, not silently clipped to zero.
    """
    reset = window.get("reset")
    if (not window.get("counts_as_room") or window.get("kind") == "five_hour" or window.get("rolling")
            or reset is None or reset <= now or window.get("size") is None or window.get("used") is None):
        return None
    room = window["aim"] * window["size"] - window["used"] - window.get("reserve", 0)
    return room * max(0, min(end, reset) - now) / (reset - now)


def _finish(row, now):
    if row["size"] is not None and row["used"] is not None:
        row["remaining"] = row["size"] - row["used"]
        row["percent_used"] = row["used"] / row["size"] * 100 if row["size"] else None
    row["reserve"] = row["reserve_per_day"] * max(0, (row["reset"] or now) - now) / 86400
    row["line"] = row["size"] * row["aim"] if row["size"] is not None else None
    row["paced_room"] = paced_room(row, row["reset"] or now, now=now)
    row["line_per_hour"] = (row["paced_room"] / ((row["reset"] - now) / 3600)
                            if row["paced_room"] is not None else None)
    row["would_hold_new_launches"] = bool(row["counts_as_room"] and row["period"] != "lifetime"
                                          and not has_paced_line(row)
                                          and row["percent_used"] is not None and row["percent_used"] >= 90)
    return row


# @beacon[
#   id=allocator-windows@build_windows,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Build every independent window, retain annual Claude revision and age, and keep sparse explicit unavailability and meter-owned first-use resets. The Claude reserve follows the new-work login.,
# ]
def build_windows(usage: dict, *, now: float | None = None, ledger_settings: dict | None = None,
                  provider_data: dict | None = None, reserve_weights: dict | None = None,
                  reserve_account: str | None = None, estimated_calls=(), cash_spend: dict | None = None) -> list[dict]:
    """Return the Stage 1 window list. No I/O except the one versioned data loader.

    ``estimated_calls`` are incremental native-unit rows: window id, unit, at
    (epoch seconds) and amount. A newer meter watermark replaces covered calls.
    ``cash_spend`` is today's account-bound ledger spend; missing stays unknown.
    The Claude reserve follows the login selected when the look starts. A
    switch moves it on the next look; historical routing weights are ignored.
    """
    now = time.time() if now is None else now
    data = load_provider_data() if provider_data is None else provider_data
    defaults = data["defaults"]
    accounts = (usage.get("subscriptions") or usage).get("accounts") or []
    accounts = [a for a in accounts if isinstance(a, dict)]
    reserves, reserve_basis = _reserve_shares(accounts, defaults["claude_reserve_points_a_day"],
                                              reserve_weights, reserve_account)
    result = []
    for account in accounts:
        provider, aid = account.get("provider"), str(account["id"])
        basis = _basis(account)
        evidence = account.get("provider_data") or {}
        annual = provider == "claude" and isinstance(evidence.get("monthly"), dict)
        if annual:
            from oc_usage import claude_observation_current

            if not claude_observation_current(account.get("observed_at"), now):
                basis = "stale"
        extra_on = provider == "claude" and any(b.get("enabled") for b in account.get("balances") or [])
        base = {"schema": "allocator-window/1", "account": aid, "provider": provider,
                "pool": aid.split(":", 1)[-1] if provider == "ledger" else provider,
                "basis": basis, "observed_at": number(account.get("observed_at")),
                "status": account.get("status"), "conversion": None, "peak": copy.deepcopy(account.get("peak")),
                "reserve_per_day": 0, "reserve_basis": None, "aim": defaults["landing_aim"],
                "subscription_ceiling": 100 if extra_on else None, "counts_as_room": True,
                "enabled": True, "provider_enabled": None, "notes": []}
        if annual:
            base.update(credential_binding=copy.deepcopy(evidence.get("credential_binding")), source=account.get("source"))
        if any(isinstance(fact, dict) and fact.get("available") is False
               for fact in (account.get("models") or {}).values()):
            base["models"] = copy.deepcopy(account["models"])
        reserve_window = next((w.get("id") for w in account.get("windows") or []
                               if w.get("kind") == "weekly" and w.get("scope", "account") == "account"), None)
        for raw in account.get("windows") or []:
            source_kind = raw.get("kind")
            scope = raw.get("scope") or "account"
            kind = ("five_hour" if source_kind == "rolling_5h" else
                    "model_allowance" if scope == "model" else "product" if scope == "product" else source_kind)
            row = {**copy.deepcopy(base), "id": f"{aid}/{raw['id']}", "source_id": raw["id"],
                   "label": raw.get("label") or raw["id"], "source_kind": source_kind, "kind": kind,
                   "scope": f"model:{raw.get('model') or 'unknown'}" if scope == "model" else scope,
                   "model": raw.get("model"), "unit": "points" if raw.get("unit") == "percent" else raw.get("unit"),
                   "size": number(raw.get("limit")), "used": number(raw.get("used")),
                   "meter_used": number(raw.get("used")), "percent_used": number(raw.get("percent_used")),
                   "remaining": number(raw.get("remaining")), "reset": _reset(raw.get("resets_at")),
                   "width": number(raw.get("seconds")), "period": source_kind,
                   "opens_at_first_use": (raw.get("reset_semantics") == "rolling_after_consumption" or
                                          provider == "zai" and source_kind == "rolling_5h"),
                   "pace": copy.deepcopy(raw.get("pace")), "percent_resolution": raw.get("percent_resolution")}
            row["rolling"] = (not row["opens_at_first_use"]
                              and (source_kind == "rolling_5h" or (row["reset"] is None and bool(row["width"]))))
            row["conversion"] = _conversion(account, raw, data)
            if raw["id"] == reserve_window and provider == "claude":
                row.update(reserve_per_day=reserves.get(aid, 0), reserve_basis=reserve_basis)
            if provider == "ledger":
                _ledger_units(row, account, (ledger_settings or {}).get(aid))
                row["estimate_source"] = "Own calls at list price; never checked against the provider."
            _apply_estimates(row, estimated_calls, now)
            if row["reset"] is not None and row["reset"] <= now:
                row["basis"] = "stale"
                row["notes"].append("The recorded reset has passed; this reading belongs to the old period.")
            if annual and row["basis"] == "stale":
                row.update(used=None, meter_used=None, remaining=None, percent_used=None)
            result.append(_finish(row, now))
        for raw in account.get("balances") or []:
            wallet = provider in {"claude", "kimi"} or raw.get("kind") == "wallet"
            row = {**copy.deepcopy(base), "id": f"{aid}/balance:{raw['id']}", "source_id": "balance:" + raw["id"],
                   "label": raw.get("label") or raw["id"], "source_kind": raw.get("kind"),
                   "kind": "wallet" if wallet else "cash", "scope": raw.get("scope") or "account", "model": None,
                   "unit": str(raw.get("currency") or "usd").lower(), "size": number(raw.get("total")),
                   "used": number(raw.get("used")), "meter_used": number(raw.get("used")),
                   "remaining": number(raw.get("remaining")), "percent_used": None,
                   "reset": _reset(raw.get("resets_at")), "width": None, "period": raw.get("period", "lifetime"),
                   "opens_at_first_use": False, "rolling": False, "pace": copy.deepcopy(raw.get("pace")),
                   "enabled": not wallet, "counts_as_room": not wallet, "provider_enabled": raw.get("enabled"), "aim": 1}
            result.append(_finish(row, now))
        if provider == "openrouter":
            cash_pace = next((copy.deepcopy(b["pace"]) for b in account.get("balances") or []
                              if isinstance(b.get("pace"), dict) and b["pace"].get("burn_per_day")), None)
            tomorrow = (datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0,
                                                                          microsecond=0) + timedelta(days=1)).timestamp()
            row = {**copy.deepcopy(base), "id": f"{aid}/cash_day", "source_id": "cash_day", "label": "cash day",
                   "source_kind": "daily", "kind": "cash", "scope": "account", "model": None, "unit": "usd",
                   "size": defaults["openrouter_dollars_a_day"], "used": number((cash_spend or {}).get(aid)),
                   "meter_used": None, "remaining": None, "percent_used": None, "reset": tomorrow, "width": 86400,
                   "period": "daily", "opens_at_first_use": False, "rolling": False, "pace": cash_pace, "aim": 1,
                   "basis": "measured" if number((cash_spend or {}).get(aid)) is not None else "estimate"}
            result.append(_finish(row, now))
    return result
