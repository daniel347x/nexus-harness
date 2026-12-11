"""Z.AI GLM Coding Plan quota adapter for ``oc.sh usage`` (contract [ap:LCTHYT] §3)."""
from __future__ import annotations

import math
from typing import Any

import oc_usage_api as api

ZAI_USAGE_URL = "https://api.z.ai/api/monitor/usage/quota/limit"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _window(raw: dict, index: int) -> dict:
    limit_type = raw.get("type") if isinstance(raw.get("type"), str) else "UNKNOWN_LIMIT"
    unit, number = raw.get("unit"), raw.get("number")
    if unit == 3 and number == 5:
        identifier, label, kind, seconds, semantics = "5h", "five-hour", "rolling_5h", 18000, "rolling_after_consumption"
    elif unit == 6 and number == 1:
        identifier, label, kind, seconds, semantics = "weekly", "weekly", "weekly", 604800, "timestamp"
    elif limit_type == "TIME_LIMIT" or (unit == 5 and number == 1):
        identifier, label, kind, seconds, semantics = "monthly:mcp", "MCP monthly", "monthly", None, "timestamp"
    else:
        identifier, label, kind, seconds, semantics = f"period:{index}", limit_type.replace("_", " ").lower(), "period", None, "unknown"
    measure = "credits" if limit_type == "CREDIT_LIMIT" else "tokens" if limit_type == "TOKENS_LIMIT" else "requests" if limit_type == "TIME_LIMIT" else None
    used, remaining, limit = (_number(raw.get(field)) for field in ("currentValue", "remaining", "usage"))
    reported = _number(raw.get("percentage"))
    percent = used / limit * 100 if used is not None and limit is not None and limit > 0 else reported
    percent = round(percent, 2) if percent is not None else None
    reset_ms = _number(raw.get("nextResetTime"))
    return {
        "id": identifier,
        "label": label,
        "kind": kind,
        "seconds": seconds,
        "unit": measure,
        "used": used,
        "limit": limit,
        "remaining": remaining,
        "percent_used": percent,
        "percent_resolution": None,
        "resets_at": reset_ms / 1000 if reset_ms is not None else None,
        "reset_semantics": semantics,
        "scope": "account",
        "model": None,
        "_detail": {
            "type": limit_type,
            "unit": unit,
            "number": number,
            "window_id": identifier,
            "first_use_reset_absent": reset_ms is None and kind == "rolling_5h",
        },
    }


def parse_zai(body: Any) -> dict:
    """Normalize the Coding Plan monitor's credit windows without trusting rounded percentages."""
    if not isinstance(body, dict):
        raise api.ProviderError("z.ai usage endpoint returned no object")
    if body.get("code") != 200 or body.get("success") is not True:
        code = body.get("code") if isinstance(body.get("code"), int) else "unknown"
        raise api.ProviderError(f"z.ai usage endpoint returned business code {code}")
    data = body.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("limits"), list):
        raise api.ProviderError("z.ai usage endpoint returned no limits list")
    windows, details, notes, mcp = [], [], [], None
    for index, raw in enumerate(data["limits"]):
        if not isinstance(raw, dict):
            continue
        row = _window(raw, index)
        detail = row.pop("_detail")
        details.append({key: detail[key] for key in ("type", "unit", "number", "window_id")})
        if detail["first_use_reset_absent"]:
            notes.append("five-hour nextResetTime is absent before first use")
        if detail["type"] == "TIME_LIMIT":
            mcp = {key: row[key] for key in ("used", "limit", "remaining", "resets_at")}
        windows.append(row)
    if not windows:
        raise api.ProviderError("z.ai usage endpoint returned no recognizable quota windows")
    level = data.get("level") if isinstance(data.get("level"), str) else None
    return {
        "windows": windows,
        "balances": [],
        "plan": level,
        "provider_data": {"level": level, "limit_rows": details, "mcp_monthly": mcp},
        "notes": notes,
    }


def render_zai(reading: dict) -> list[str]:
    """Z.AI's human block, with exact counts, a truthful first-use reset unknown, and the pool's pace."""
    from oc_usage import when
    level = (reading.get("provider_data") or {}).get("level")
    title = f"🔷 z.ai GLM Coding Plan ({level or 'plan unknown'})" + api.account_suffix(reading, include_plan=False)
    if not reading.get("ok") and not reading.get("stale"):
        lines = [f"{title}: unavailable: {reading.get('error')}"]
        if reading.get("retry_at"):
            lines.append(f"   provider retry after {when(reading['retry_at'])}")
        return lines
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    lines = [title + api.peak_note(reading), *api.source_lines(reading)]
    account = reading.get("account") or {}
    lines.append(f"   account: {account.get('label') or 'main'} — {account.get('binding') or 'binding unknown'}")
    for window in reading.get("windows") or []:
        measure = window.get("unit") or "units"
        used, remaining = api.fmt_count(window.get("used")), api.fmt_count(window.get("remaining"))
        reset = window.get("resets_at")
        if reset:
            reset_text = ("recorded reset " if reading.get("stale") else "resets ") + when(reset)
        else:
            reset_text = "reset not reported yet" if window.get("kind") == "rolling_5h" else "reset not reported"
        lines.append(f"   {window.get('label') or 'window':<16}{used} / {api.fmt_count(window.get('limit'))} {measure} used "
                     f"({api.fmt_percent(window.get('percent_used'))}) · {remaining} left · {reset_text}")
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    return lines


# @beacon[
#   id=oc-usage-zai@zai_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read the Z.AI Coding Plan quota/limit monitor with an active or credential_id-selected OpenCode raw key (no Bearer) and English locale; emit locked 5h/weekly credit windows, exact percentages and honest reset absence with identity-matched stale/rate-limited state.,
# ]
def zai_usage(**kwargs: Any) -> dict:
    return api.read_provider("zai", **kwargs)


api.register_provider({
    "id": "zai",
    "integration_id": "zai-coding-plan",
    "url": ZAI_USAGE_URL,
    "headers": lambda key: {"Authorization": key, "Accept": "application/json",
                            "Accept-Language": "en-US,en", "User-Agent": USER_AGENT},
    "parse": parse_zai,
    "render": render_zai,
    "source": "api/monitor/usage/quota/limit · OpenCode saved credential",
    "cache": "zai-usage",
    "capabilities": {
        "quota_kind": "windows", "read_usage": True, "renew": "none", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "stop",
        "concurrency_limit": None, "model_families": ["zai-coding-plan/"],
    },
})
