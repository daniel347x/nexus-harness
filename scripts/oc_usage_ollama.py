"""Ollama Cloud balance adapter for ``oc.sh usage`` (contract [ap:LCTHYT] §3)."""
from __future__ import annotations

import math
from typing import Any

import oc_usage_api as api

OLLAMA_BALANCE_URL = "https://ollama.com/api/balance"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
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
        "percent_used": round(used / allowance * 100, 2) if allowance > 0 else None,
        "percent_resolution": None,
        "resets_at": _iso(period.get("until")),
        "reset_semantics": "timestamp",
        "scope": "account",
        "model": None,
    }


def _legacy_window(key: str, row: dict) -> dict | None:
    """A pre-2026-08-31 plan's session/weekly percentage; only a reported percentage is a window."""
    left = _number(row.get("remaining_percent"))
    if left is None:
        return None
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
#   comment=Normalize Ollama Cloud's balance endpoint: the monthly dollar allowance and its period, a legacy plan's session and weekly windows, and purchased credits as a prepaid balance.,
# ]
def parse_ollama(body: Any) -> dict:
    """Normalize the balance endpoint's monthly dollar allowance, legacy windows and purchased credits."""
    if not isinstance(body, dict):
        raise api.ProviderError("Ollama balance endpoint returned no object")
    included = body.get("included")
    if not isinstance(included, dict):
        raise api.ProviderError("Ollama balance endpoint returned no included allowance")
    windows, notes = [], []
    allowance, left = _number(included.get("allowance_usd")), _number(included.get("balance_usd"))
    period = included.get("period") if isinstance(included.get("period"), dict) else {}
    if allowance is not None and left is not None:
        windows.append(_monthly_window(allowance, left, period))
    legacy = 0
    for key in ("session", "weekly"):
        row = included.get(key)
        if isinstance(row, dict):
            window = _legacy_window(key, row)
            if window is not None:
                windows.append(window)
                legacy += 1
    if legacy:
        notes.append("legacy Ollama plan: session and weekly windows, not the monthly dollar allowance")
    if not windows:
        raise api.ProviderError("Ollama balance endpoint returned no recognizable allowance")
    purchased = _number((body.get("purchased") or {}).get("balance_usd")) \
        if isinstance(body.get("purchased"), dict) else None
    balances = [] if purchased is None else [{
        "id": "purchased", "label": "purchased credits", "kind": "prepaid", "scope": "account",
        "currency": "USD", "remaining": purchased, "enabled": purchased > 0,
    }]
    return {
        "windows": windows,
        "balances": balances,
        "plan": None,
        "wallet_enabled": bool(purchased),
        "provider_data": {"allowance_usd": allowance, "purchased_usd": purchased, "period": period},
        "notes": notes,
    }


def _no_credential(reading: dict) -> bool:
    """A saved-key gap reads as 'no credential saved', not as an opaque HTTP failure."""
    return reading.get("status") == "auth_needed" and any(
        marker in str(reading.get("error") or "")
        for marker in ("no saved credentials", "credential is missing"))


def render_ollama(reading: dict) -> list[str]:
    """Ollama's block: one monthly dollar allowance, purchased credits kept separate, legacy plans honest."""
    from oc_usage import when
    account = reading.get("account") or {}
    plan = account.get("plan") or reading.get("plan")
    title = f"🦙 Ollama Cloud{f' ({plan})' if plan else ''}" + api.account_suffix(reading, include_plan=False)
    if not reading.get("ok") and not reading.get("stale"):
        if _no_credential(reading):
            return [f"{title}: no credential saved — save it with `opencode auth login ollama-cloud`"]
        lines = [f"{title}: unavailable: {reading.get('error')}"]
        if reading.get("retry_at"):
            lines.append(f"   provider retry after {when(reading['retry_at'])}")
        return lines
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    lines = [title, *api.source_lines(reading)]
    lines.append(f"   account: {account.get('label') or 'main'} — {account.get('binding') or 'binding unknown'}")
    for window in reading.get("windows") or []:
        unit = window.get("unit") or "units"
        label = window.get("label") or "window"
        reset = window.get("resets_at")
        reset_text = (("recorded reset " if reading.get("stale") else "resets ") + when(reset)) \
            if reset else "reset not reported"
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
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    for balance in reading.get("balances") or []:
        enabled = balance.get("enabled") is True
        lines.append(f"   purchased credits: {api.fmt_money(balance.get('remaining'), balance.get('currency') or 'USD')} "
                     f"available · extra usage {'enabled' if enabled else 'off'}")
    return lines


# @beacon[
#   id=oc-usage-ollama@ollama_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Read Ollama Cloud's documented /api/balance with an active or credential_id-selected OpenCode Bearer key; emit monthly dollars legacy percentages and separate purchased credits; report missing keys plainly while unreadable credentials remain unavailable and cached readings stay identity-matched.,
# ]
def ollama_usage(**kwargs: Any) -> dict:
    """Read Ollama's balance through the shared saved-key and identity-cache seam; never mutate credentials."""
    return api.read_provider("ollama", **kwargs)


api.register_provider({
    "id": "ollama",
    "url": OLLAMA_BALANCE_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json",
                            "User-Agent": USER_AGENT},
    "parse": parse_ollama,
    "render": render_ollama,
    "source": "api/balance · OpenCode saved credential",
    "cache": "ollama-usage",
})
