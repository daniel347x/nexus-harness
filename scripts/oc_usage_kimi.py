"""Kimi Code subscription quota adapter for ``oc.sh usage`` (contract [ap:LCTHYT] §3)."""
from __future__ import annotations

import math
from typing import Any

import oc_usage_api as api

KIMI_USAGE_URL = "https://api.kimi.ai/coding/v1/usages"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _epoch(value: Any) -> float | None:
    from oc_usage import _epoch as epoch
    return epoch(value)


def _percent_window(identifier: str, percent: float, resets_at: float | None, *, legacy: bool = False) -> dict:
    percent = round(percent, 2)
    labels = {
        "5h": ("five-hour", "rolling_5h", 18000, "account"),
        "weekly": ("weekly", "weekly", 604800, "account"),
        "monthly": ("month", "monthly", None, "account"),
        "monthly:code": ("month (code)", "monthly", None, "product"),
    }
    label, kind, seconds, scope = labels[identifier]
    return {
        "id": identifier,
        "label": label,
        "kind": kind,
        "seconds": seconds,
        "unit": "percent",
        "used": percent,
        "limit": 100,
        "remaining": round(100 - percent, 2),
        "percent_used": percent,
        "percent_resolution": 1 if legacy else None,
        "resets_at": resets_at,
        "reset_semantics": "timestamp",
        "scope": scope,
        "model": None,
    }


def _ratio_window(identifier: str, raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise api.ProviderError(f"Kimi quota entry {identifier} is malformed")
    ratio = _number(raw.get("used_ratio"))
    if ratio is None or ratio < 0:
        raise api.ProviderError(f"Kimi quota entry {identifier} has no valid used_ratio")
    return _percent_window(identifier, ratio * 100, _epoch(raw.get("reset_time") or raw.get("resetAt")))


def _legacy_window(raw: Any, fallback_five_hour: bool = False) -> tuple[dict, dict] | None:
    if not isinstance(raw, dict):
        return None
    window = raw.get("window") if isinstance(raw.get("window"), dict) else {}
    detail = raw.get("detail") if isinstance(raw.get("detail"), dict) else raw
    duration = _number(window.get("duration"))
    unit = window.get("timeUnit")
    minutes = duration if unit == "TIME_UNIT_MINUTE" else (duration or 0) * 60 if unit == "TIME_UNIT_HOUR" else None
    if minutes is None and fallback_five_hour:
        minutes = 300
    identifier = "5h" if minutes == 300 else "weekly" if minutes == 10080 else "monthly" if minutes in (43200, 44640) else None
    if identifier is None:
        return None
    percent = _number(detail.get("used"))
    if percent is None:
        return None
    row = _percent_window(identifier, percent, _epoch(detail.get("resetTime") or detail.get("reset_time")), legacy=True)
    return row, {key: detail.get(key) for key in ("limit", "used", "remaining")}


def _money(raw: Any) -> tuple[float | None, str | None]:
    if not isinstance(raw, dict):
        return None, None
    cents = _number(raw.get("priceInCents"))
    return (cents / 100 if cents is not None else None), raw.get("currency") if isinstance(raw.get("currency"), str) else None


def _wallet(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    monthly_used, used_currency = _money(raw.get("monthlyUsed"))
    monthly_limit, limit_currency = _money(raw.get("monthlyChargeLimit"))
    status = raw.get("status")
    enabled = (status == "STATUS_ENABLED" if isinstance(status, str)
               else raw.get("monthlyChargeLimitEnabled") is True)
    return {
        "id": "wallet",
        "label": "Extra Usage wallet",
        "kind": "wallet",
        "scope": "account",
        "currency": limit_currency or used_currency or "USD",
        "total": monthly_limit,
        "used": monthly_used,
        "remaining": max(0.0, monthly_limit - monthly_used) if monthly_limit is not None and monthly_used is not None else None,
        "period": "monthly",
        "resets_at": None,
        "reset_semantics": "unknown",
        "enabled": enabled,
        "warn_below": None,
        "low": None,
    }


def parse_kimi(body: Any) -> dict:
    """Normalize ratio windows, legacy percentage rows and the separate Extra Usage wallet."""
    if not isinstance(body, dict):
        raise api.ProviderError("Kimi usage endpoint returned no object")
    usages = body.get("usages")
    if usages is not None and not isinstance(usages, dict):
        raise api.ProviderError("Kimi usage endpoint returned a malformed usages block")
    identifiers = {"limit_5h": "5h", "limit_7d": "weekly", "limit_month_total": "monthly", "limit_month_code": "monthly:code"}
    windows, ratios = [], {}
    for raw_name, identifier in identifiers.items():
        raw = (usages or {}).get(raw_name)
        if raw is not None:
            row = _ratio_window(identifier, raw)
            windows.append(row)
            ratios[identifier] = _number(raw.get("used_ratio"))
    present = {row["id"] for row in windows}
    candidates = list(body.get("limits") or []) if isinstance(body.get("limits"), list) else []
    if body.get("usage") is not None:
        candidates.append(body.get("usage"))
    legacy = None
    for raw in candidates:
        parsed = _legacy_window(raw, fallback_five_hour=raw is body.get("usage"))
        if parsed is None:
            continue
        row, legacy = parsed
        if row["id"] not in present:
            present.add(row["id"])
            windows.append(row)
    if not windows:
        raise api.ProviderError("Kimi usage endpoint returned no recognizable quota windows")
    user = body.get("user") if isinstance(body.get("user"), dict) else {}
    membership = user.get("membership") if isinstance(user.get("membership"), dict) else {}
    level = user.get("user_level_name") or membership.get("level")
    if isinstance(level, str):
        level = level.removeprefix("LEVEL_").replace("_", " ").title()
    else:
        level = None
    parallel = body.get("parallel") if isinstance(body.get("parallel"), dict) else {}
    wallet = _wallet(body.get("booster_wallet") or body.get("boosterWallet"))
    return {
        "windows": windows,
        "balances": [wallet] if wallet else [],
        "plan": level,
        "wallet_enabled": bool(wallet and wallet["enabled"]),
        "provider_data": {
            "user_level_name": level,
            "windows_ratio": ratios,
            "legacy_window": legacy,
            "parallel_limit": parallel.get("limit") if isinstance(parallel.get("limit"), int) else None,
        },
    }


def render_kimi(reading: dict) -> list[str]:
    """Kimi's human block; ratio-only counts stay honest, the wallet stays separate, and windows carry pace."""
    from oc_usage import when
    title = "🌙 Kimi Code subscription" + api.account_suffix(reading)
    if not reading.get("ok") and not reading.get("stale"):
        lines = [f"{title}: unavailable: {reading.get('error')}"]
        if reading.get("retry_at"):
            lines.append(f"   provider retry after {when(reading['retry_at'])}")
        return lines
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    lines = [title, *api.source_lines(reading)]
    account = reading.get("account") or {}
    lines.append(f"   account: {account.get('label') or 'main'} — {account.get('binding') or 'binding unknown'}")
    for window in reading.get("windows") or []:
        percent, left = window.get("percent_used"), window.get("remaining")
        reset = window.get("resets_at")
        reset_text = (("recorded reset " if reading.get("stale") else "resets ") + when(reset)) if reset else "reset not reported"
        lines.append(f"   {window.get('label') or 'window':<16}{api.fmt_percent(percent):>8} used · "
                     f"{api.fmt_percent(left)} left · {reset_text}")
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    for balance in reading.get("balances") or []:
        currency = balance.get("currency") or "USD"
        lines.append("   Extra Usage wallet (separate from subscription windows): "
                     f"{'enabled' if balance.get('enabled') else 'disabled'} · monthly used "
                     f"{api.fmt_money(balance.get('used'), currency)} · monthly charge limit "
                     f"{api.fmt_money(balance.get('total'), currency)}")
    return lines


# @beacon[
#   id=oc-usage-kimi@kimi_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read Kimi Code /coding/v1/usages through an active or credential_id-selected OpenCode key with an honest harness User-Agent; emit locked ratio windows and the separate Extra Usage wallet, retaining identity-matched stale/rate-limited state without exposing keys.,
# ]
def kimi_usage(**kwargs: Any) -> dict:
    return api.read_provider("kimi", **kwargs)


api.register_provider({
    "id": "kimi",
    "integration_id": "kimi-code-plan-global",
    "url": KIMI_USAGE_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT},
    "parse": parse_kimi,
    "render": render_kimi,
    "source": "coding/v1/usages · OpenCode saved credential",
    "cache": "kimi-usage",
    "capabilities": {
        "quota_kind": "both", "read_usage": True, "renew": "none", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "stop",
        "concurrency_limit": 4, "model_families": ["kimi-code-plan-global/"],
    },
})
