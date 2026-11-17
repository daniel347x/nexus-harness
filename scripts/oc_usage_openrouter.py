"""OpenRouter lifetime prepaid credit and per-key usage for ``oc.sh usage`` (contract [ap:LCTHYT] §3)."""
from __future__ import annotations

import math
import threading
from typing import Any, Callable

import oc_usage_api as api

KEY_URL = "https://openrouter.ai/api/v1/key"
CREDITS_URL = "https://openrouter.ai/api/v1/credits"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"
DEFAULT_WARN_BELOW_USD = 50.0
_INJECTED = threading.local()


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT}


def _error_detail(error: BaseException) -> tuple[int | None, str]:
    status = getattr(error, "status", None)
    if isinstance(status, int) and not isinstance(status, bool):
        return status, f"HTTP {status}"
    return None, api._safe_error(error)


def _read_endpoints(fetch: Callable[[str, dict], Any], headers: dict) -> dict:
    """Read /key first; a /credits failure never hides its independent per-key facts."""
    key_body = fetch(KEY_URL, headers)
    try:
        credits_body = fetch(CREDITS_URL, headers)
    except Exception as error:  # noqa: BLE001 - publish only status/type, never response bodies or headers
        status, detail = _error_detail(error)
        return {"key": key_body, "credits": None, "credits_error": {"status": status, "detail": detail}}
    return {"key": key_body, "credits": credits_body, "credits_error": None}


def _fetch_openrouter(_url: str, headers: dict) -> dict:
    """The registry's composite-fetch entry; an injected fetch is local to this calling thread."""
    fetch = getattr(_INJECTED, "fetch", None)
    if fetch is None:
        from oc_usage import http_json
        fetch = lambda url, request_headers: http_json(url, request_headers, timeout=api.API_TIMEOUT)
    return _read_endpoints(fetch, headers)


def _data(body: Any, endpoint: str) -> dict:
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        raise api.ProviderError(f"OpenRouter {endpoint} endpoint returned no data object")
    return body["data"]


def _key_name(data: dict) -> str:
    name = data.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    label = data.get("label")
    # Current docs sometimes return a masked sk- label; never reproduce any part of a key.
    if isinstance(label, str) and label.strip() and not label.strip().startswith("sk-"):
        return label.strip()
    return "current"


def _key_row(data: dict) -> dict:
    return {
        "name": _key_name(data),
        "usage": _number(data.get("usage")),
        "usage_daily": _number(data.get("usage_daily")),
        "usage_weekly": _number(data.get("usage_weekly")),
        "usage_monthly": _number(data.get("usage_monthly")),
        "byok_usage": _number(data.get("byok_usage")),
        "limit": _number(data.get("limit")),
        "limit_remaining": _number(data.get("limit_remaining")),
        "limit_reset": data.get("limit_reset") if data.get("limit_reset") in {"daily", "weekly", "monthly"} else None,
        "is_free_tier": data.get("is_free_tier") if isinstance(data.get("is_free_tier"), bool) else None,
    }


def _key_limit(row: dict) -> dict | None:
    if row["limit"] is None:
        return None
    remaining = row["limit_remaining"]
    used = row["limit"] - remaining if remaining is not None else None
    period = row["limit_reset"] or "lifetime"
    return {
        "id": f"key:{row['name']}",
        "label": f"key {row['name']} spending limit",
        "kind": "key_limit",
        "scope": "key",
        "currency": "USD",
        "total": row["limit"],
        "used": used,
        "remaining": remaining,
        "period": period,
        "resets_at": None,
        "reset_semantics": "unknown" if row["limit_reset"] else "never",
        "enabled": True,
        "warn_below": None,
        "low": None,
    }


def _warn_threshold(value: Any) -> float:
    threshold = _number(value)
    return DEFAULT_WARN_BELOW_USD if threshold is None or threshold < 0 else threshold


def _apply_warning(reading: dict, warn_below_usd: Any) -> None:
    """Apply the current setting even when the numeric balance came from a fresh cache."""
    threshold = _warn_threshold(warn_below_usd)
    for balance in reading.get("balances") or []:
        if balance.get("kind") != "prepaid" or balance.get("scope") != "account":
            continue
        remaining = balance.get("remaining")
        balance["warn_below"] = threshold
        balance["low"] = remaining < threshold if isinstance(remaining, (int, float)) and not isinstance(remaining, bool) else None


def parse_openrouter(body: Any) -> dict:
    """Normalize lifetime credit arithmetic and the allowlisted current-key usage, never raw provider detail."""
    if not isinstance(body, dict) or "key" not in body:
        raise api.ProviderError("OpenRouter adapter returned no endpoint bundle")
    key = _key_row(_data(body.get("key"), "key"))
    balances = []
    credits_error = body.get("credits_error")
    notes = []
    if credits_error:
        endpoint = "forbidden" if credits_error.get("status") == 403 else "failed"
        if endpoint == "forbidden":
            notes.append("lifetime balance is not readable with this key: /credits returned HTTP 403; per-key usage remains available")
        else:
            notes.append(f"lifetime balance is unavailable ({credits_error.get('detail') or 'read failed'}); per-key usage remains available")
    else:
        credits = _data(body.get("credits"), "credits")
        total = _number(credits.get("total_credits"))
        used = _number(credits.get("total_usage"))
        if total is None or used is None:
            raise api.ProviderError("OpenRouter credits endpoint returned no valid lifetime totals")
        remaining = total - used  # settlement may legitimately make this negative
        balances.append({
            "id": "credits",
            "label": "prepaid credit",
            "kind": "prepaid",
            "scope": "account",
            "currency": "USD",
            "total": total,
            "used": used,
            "remaining": remaining,
            "period": "lifetime",
            "resets_at": None,
            "reset_semantics": "never",
            "enabled": None,
            "warn_below": DEFAULT_WARN_BELOW_USD,
            "low": remaining < DEFAULT_WARN_BELOW_USD,
        })
        endpoint = "ok"
    key_limit = _key_limit(key)
    if key_limit:
        balances.append(key_limit)
    return {
        "windows": [],
        "balances": balances,
        "plan": None,
        "provider_data": {"keys": [key], "credits_endpoint": endpoint},
        "notes": notes,
    }


def _balance_money(value: Any, currency: str) -> str:
    return api.fmt_money(value, "$" if currency == "USD" else currency)


def _money_threshold(value: float) -> str:
    return "$" + api.fmt_count(value)


def render_openrouter(reading: dict) -> list[str]:
    """Render the lifetime allotment and independent key usage; never squeeze the balance into a window."""
    from oc_usage import when
    title = "🔋 OpenRouter prepaid credit" + api.account_suffix(reading)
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
    for balance in reading.get("balances") or []:
        currency = balance.get("currency") or "USD"
        if balance.get("kind") == "prepaid":
            line = (f"   balance {_balance_money(balance.get('remaining'), currency)} of "
                    f"{_balance_money(balance.get('total'), currency)} lifetime credit · no reset")
            if balance.get("low"):
                threshold = balance.get("warn_below")
                line += f" · ⚠️ below {_money_threshold(DEFAULT_WARN_BELOW_USD if threshold is None else threshold)}"
            lines.append(line)
            pace = api.balance_pace_line(balance)
            if pace:
                lines.append(f"      {pace}")
        elif balance.get("kind") == "key_limit":
            period = balance.get("period") or "lifetime"
            reset = "no reset" if period == "lifetime" else f"resets {period}"
            lines.append(f"   {balance.get('label') or 'key limit'}: {_balance_money(balance.get('remaining'), currency)} left of "
                         f"{_balance_money(balance.get('total'), currency)} · {reset}")
    for key in (reading.get("provider_data") or {}).get("keys") or []:
        line = (f"   key {key.get('name') or 'current'} usage: {api.fmt_money(key.get('usage'))} lifetime · "
                f"{api.fmt_money(key.get('usage_daily'))} today · {api.fmt_money(key.get('usage_weekly'))} this week · "
                f"{api.fmt_money(key.get('usage_monthly'))} this month")
        if key.get("byok_usage") is not None:
            line += f" · BYOK {api.fmt_money(key.get('byok_usage'))}"
        lines.append(line)
    return lines


# @beacon[
#   id=oc-usage-openrouter@openrouter_usage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read OpenRouter /key and /credits with an active or credential_id-selected OpenCode Bearer key; emit lifetime prepaid arithmetic, allowlisted per-key usage and optional key-limit balances, preserve key facts on credits 403/failure, and apply warn_below_usd (default 50) without exposing secrets.,
# ]
def openrouter_usage(**kwargs: Any) -> dict:
    """Read OpenRouter through the shared cache/backoff seam, with a configurable low-balance warning."""
    warn_below = kwargs.pop("warn_below_usd", DEFAULT_WARN_BELOW_USD)
    injected = kwargs.pop("fetch", None)
    previous = getattr(_INJECTED, "fetch", None)
    _INJECTED.fetch = injected
    try:
        reading = api.read_provider("openrouter", **kwargs)
    finally:
        if previous is None:
            try:
                del _INJECTED.fetch
            except AttributeError:
                pass
        else:
            _INJECTED.fetch = previous
    _apply_warning(reading, warn_below)
    return reading


api.register_provider({
    "id": "openrouter",
    "integration_id": "openrouter",
    "url": KEY_URL,
    "headers": _headers,
    "fetch": _fetch_openrouter,
    "parse": parse_openrouter,
    "render": render_openrouter,
    "source": "api/v1/key + api/v1/credits · OpenCode saved credential",
    "cache": "openrouter-usage",
    "allow_empty": True,
    "capabilities": {
        "quota_kind": "balance", "read_usage": True, "renew": "none", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "stop",
        "concurrency_limit": None, "model_families": ["openrouter/"],
    },
})
