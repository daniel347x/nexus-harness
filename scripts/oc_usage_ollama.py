"""Ollama Cloud balance adapter for ``oc.sh usage``, read directly at the act."""
from __future__ import annotations

import copy
import math
from typing import Any

import oc_usage_api as api

OLLAMA_BALANCE_URL = "https://ollama.com/api/balance"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"


def _number(value: Any) -> float | None:
    """Finite non-boolean int/float only; bool, str, None, NaN, and Inf are rejected."""
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def _iso(value: Any) -> float | None:
    from oc_usage import _epoch
    return _epoch(value)


def _monthly_window(allowance: float, left: float, period: dict) -> dict:
    """One plan-wide dollar allowance for the billing month; unused credit does not roll over."""
    used = max(0.0, allowance - left)
    return {
        "id": "monthly",
        "label": "monthly",
        "kind": "monthly",
        "seconds": None,
        "unit": "usd",
        "used": round(used, 4),
        "limit": allowance,
        "remaining": left,
        "percent_used": round(min(100.0, used / allowance * 100), 2) if allowance > 0 else None,
        "percent_resolution": None,
        "resets_at": _iso(period.get("until")),
        "reset_semantics": "timestamp",
        "scope": "account",
        "model": None,
    }


def _legacy_window(key: str, row: dict, left: float) -> dict:
    """A pre-2026-08-31 plan's validated session/weekly percentage window."""
    identifier, kind, seconds = (("5h", "rolling_5h", 18000) if key == "session"
                                 else ("weekly", "weekly", 604800))
    used = round(max(0.0, 100.0 - min(100.0, left)), 2)
    return {
        "id": identifier,
        "label": key,
        "kind": kind,
        "seconds": seconds,
        "unit": "percent",
        "used": used,
        "limit": 100,
        "remaining": left,
        "percent_used": used,
        "percent_resolution": None,
        "resets_at": _iso(row.get("resets_at")),
        "reset_semantics": "timestamp",
        "scope": "account",
        "model": None,
    }


# @beacon[
#   id=oc-usage-ollama@parse_ollama,
#   slice_labels=opc-pool-choice,opc-provider-billing,
#   kind=ast,
#   comment=Fail-closed parser for Ollama Cloud /api/balance: requires complete included shapes (monthly allowance_usd > 0 with finite non-bool balance_usd <= allowance_usd, and/or paired legacy session+weekly objects with finite non-bool remaining_percent in [0, 100]); rejects booleans, nulls, partial legacy shapes, and out-of-range values; keeps purchased credits separate from subscription room.,
# ]
def parse_ollama(body: Any) -> dict:
    """Normalize Ollama's included allowance and legacy windows fail-closed; purchased credits stay separate."""
    if not isinstance(body, dict):
        raise api.ProviderError("Ollama balance endpoint returned no object")
    included = body.get("included")
    if not isinstance(included, dict):
        raise api.ProviderError("Ollama balance endpoint returned no included allowance")

    windows: list[dict] = []
    notes: list[str] = []
    allowance: float | None = None
    period = included.get("period") if isinstance(included.get("period"), dict) else {}

    if "allowance_usd" in included or "balance_usd" in included:
        allowance = _number(included.get("allowance_usd"))
        left = _number(included.get("balance_usd"))
        if allowance is None or allowance <= 0.0 or left is None or left > allowance:
            raise api.ProviderError("Ollama balance endpoint returned invalid monthly allowance_usd or balance_usd")
        windows.append(_monthly_window(allowance, left, period))

    has_session = "session" in included
    has_weekly = "weekly" in included
    if has_session != has_weekly:
        raise api.ProviderError("Ollama balance endpoint returned partial legacy session/weekly windows")
    if has_session:
        for key in ("session", "weekly"):
            row = included.get(key)
            if not isinstance(row, dict):
                raise api.ProviderError(f"Ollama balance endpoint included.{key} is null or not an object")
            rp = _number(row.get("remaining_percent"))
            if rp is None or rp < 0.0 or rp > 100.0:
                raise api.ProviderError(f"Ollama balance endpoint included.{key}.remaining_percent is invalid or out of range")
            windows.append(_legacy_window(key, row, rp))
        notes.append("legacy Ollama plan: session and weekly windows, not the monthly dollar allowance")

    if not windows:
        raise api.ProviderError("Ollama balance endpoint returned no recognizable allowance")

    purchased_raw = body.get("purchased")
    purchased = _number(purchased_raw.get("balance_usd")) if isinstance(purchased_raw, dict) else None
    balances = [] if purchased is None else [{
        "id": "purchased", "label": "purchased credits", "kind": "prepaid", "scope": "account",
        "currency": "USD", "remaining": purchased, "enabled": purchased > 0,
    }]
    raw_included = copy.deepcopy(included)
    return {
        "windows": windows,
        "balances": balances,
        "plan": None,
        "wallet_enabled": bool(purchased and purchased > 0),
        "provider_data": {
            "allowance_usd": allowance,
            "purchased_usd": purchased,
            "period": period,
            "included": raw_included,
            "raw_included": copy.deepcopy(raw_included),
        },
        "notes": notes,
    }


def _no_credential(reading: dict) -> bool:
    """A saved-key gap reads as 'no credential saved', not as an opaque HTTP failure."""
    return reading.get("status") == "auth_needed" and any(
        marker in str(reading.get("error") or "")
        for marker in ("no saved credentials", "credential is missing"))


def render_ollama(reading: dict) -> list[str]:
    """Ollama's live block: monthly dollar allowance, purchased credits kept separate, legacy plans honest."""
    from oc_usage import when
    account = reading.get("account") or {}
    plan = account.get("plan") or reading.get("plan")
    title = f"🦙 Ollama Cloud{f' ({plan})' if plan else ''}" + api.account_suffix(reading, include_plan=False)
    if not reading.get("ok"):
        if _no_credential(reading):
            return [f"{title}: no credential saved — save it with `opencode auth login ollama-cloud`"]
        return [f"{title}: {reading.get('status') or 'not_known'}: {reading.get('error')}"]
    lines = [title, *api.source_lines(reading)]
    lines.append(f"   account: {api.account_label(account)} — {account.get('binding') or 'binding unknown'}")
    for window in reading.get("windows") or []:
        unit = window.get("unit") or "units"
        label = window.get("label") or "window"
        reset = window.get("resets_at")
        reset_text = ("resets " + when(reset)) if reset else "reset not reported"
        if unit == "percent":
            lines.append(f"   {label:<16}{api.fmt_count(window.get('used'))}% used · "
                         f"{api.fmt_count(window.get('remaining'))}% left · {reset_text}")
        else:
            money = unit == "usd"
            used = api.fmt_money(window.get("used")) if money else api.fmt_count(window.get("used"))
            limit = api.fmt_money(window.get("limit")) if money else api.fmt_count(window.get("limit"))
            left = api.fmt_money(window.get("remaining")) if money else api.fmt_count(window.get("remaining"))
            measure = "" if money else f" {unit}"
            lines.append(f"   {label:<16}{used} / {limit}{measure} used "
                         f"({api.fmt_percent(window.get('percent_used'))}) · {left} left · {reset_text}")
    for balance in reading.get("balances") or []:
        enabled = balance.get("enabled") is True
        lines.append(f"   purchased credits: {api.fmt_money(balance.get('remaining'), balance.get('currency') or 'USD')} "
                     f"available · extra usage {'enabled' if enabled else 'off'}")
    return lines


# @beacon[
#   id=oc-usage-ollama@ollama_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Direct stateless read of Ollama Cloud /api/balance with an active or credential_id-selected OpenCode Bearer key; fail-closed parsing with zero cache, backoff, or wake.,
# ]
def ollama_usage(**kwargs: Any) -> dict:
    """Read Ollama's balance directly at the act; never caches or mutates credentials."""
    return api.read_provider("ollama", **kwargs)


api.register_provider({
    "id": "ollama",
    "url": OLLAMA_BALANCE_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json",
                            "User-Agent": USER_AGENT},
    "parse": parse_ollama,
    "render": render_ollama,
    "source": "api/balance · OpenCode saved credential",
})
