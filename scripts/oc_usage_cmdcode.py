"""Command Code's own billing meter for ``oc.sh usage``, read directly at the act.

``GET /v1/billing/credits`` reports the 5-hour and weekly credit windows plus
remaining monthly credits. ``GET /v1/usage/summary`` reports the monthly credits
used this period (required for the monthly window). ``GET /v1/billing/subscriptions``
reports the period end and is queried directly on every read with zero cache skip.
"""
from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Callable

import oc_usage_api as api

ORIGIN = "https://api.commandcode.ai"
CREDITS_URL = ORIGIN + "/v1/billing/credits"
SUMMARY_URL = ORIGIN + "/v1/usage/summary"
SUBSCRIPTIONS_URL = ORIGIN + "/v1/billing/subscriptions"
USER_AGENT = "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"
SOURCE = "v1/billing/credits + v1/usage/summary + v1/billing/subscriptions · OpenCode saved credential"
WINDOWS = (("fiveHour", "5h", "5-hour", "rolling_5h", 18000), ("weekly", "weekly", "weekly", "weekly", 604800))
MIN_EPOCH_MS = 10 ** 12


def _number(value: Any) -> float | None:
    """A finite, non-boolean, non-negative count; anything else is invalid."""
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _epoch_ms(value: Any) -> float | None:
    """This route's reset clock: epoch milliseconds."""
    return value / 1000 if type(value) is int and value >= MIN_EPOCH_MS else None


def _date(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _optional(fetch: Callable[[str, dict], Any], url: str, headers: dict, result: dict, key: str) -> None:
    """Fetch a secondary endpoint and record any failure explicitly as 'not known (...)'."""
    from oc_usage import UsageHTTPError
    try:
        result[key] = fetch(url, headers)
    except UsageHTTPError as error:
        if error.status in (401, 403):
            raise
        result[key + "_error"] = f"not known ({error})"
    except Exception as error:  # noqa: BLE001 - only fixed status or type name, never a response body
        result[key + "_error"] = f"not known ({api._safe_error(error)})"


def _fetch_billing(fetch: Callable[[str, dict], Any], url: str, headers: dict, _context: dict) -> dict:
    """Query credits, usage summary, and subscriptions directly at the act with zero cache skips."""
    result: dict[str, Any] = {"billing": fetch(url, headers)}
    _optional(fetch, SUMMARY_URL, headers, result, "summary")
    _optional(fetch, SUBSCRIPTIONS_URL, headers, result, "subscription")
    subscription = result.get("subscription")
    data = subscription.get("data") if isinstance(subscription, dict) else None
    end = _date(data.get("currentPeriodEnd")) if isinstance(data, dict) else None
    if end is not None:
        result["period_end"] = end
    return result


# @beacon[
#   id=oc-usage-cmdcode@parse_cmdcode,
#   slice_labels=opc-pool-choice,opc-provider-billing,
#   kind=ast,
#   comment=Fail-closed parser for Command Code: requires all three windows (fiveHour and weekly from /v1/billing/credits with finite non-bool cap > 0, used >= 0, and bool exceeded; plus monthly from monthlyCredits paired with /v1/usage/summary totalMonthlyCredits with sum > 0); any failed summary call or invalid/missing field raises ProviderError (not known).,
# ]
def parse_cmdcode(body: Any) -> dict:
    """Require all three Command Code windows (5h, weekly, monthly); fail closed on any gap."""
    billing = body.get("billing") if isinstance(body, dict) else None
    credits_obj = billing.get("credits") if isinstance(billing, dict) else None
    limits = billing.get("windowLimits") if isinstance(billing, dict) else None
    if not isinstance(credits_obj, dict) or not isinstance(limits, dict):
        raise api.ProviderError("Command Code billing endpoint returned an unknown response")

    windows: list[dict] = []
    notes: list[str] = []
    statuses: dict[str, str] = {}
    for key, identifier, label, kind, seconds in WINDOWS:
        raw = limits.get(key)
        if not isinstance(raw, dict):
            raise api.ProviderError(f"Command Code billing endpoint missing required {label} window")
        used = _number(raw.get("used"))
        cap = _number(raw.get("cap"))
        exceeded = raw.get("exceeded")
        if used is None or cap is None or cap <= 0 or type(exceeded) is not bool:
            raise api.ProviderError(f"Command Code returned an invalid {label} window")
        reset = _epoch_ms(raw.get("resetAt"))
        if reset is None:
            notes.append(f"{label}: reset time was not reported or was invalid")
        statuses[identifier] = "rate-limited" if (exceeded is True or used >= cap) else "ok"
        windows.append({
            "id": identifier, "label": label, "kind": kind, "seconds": seconds, "unit": "credits",
            "used": used, "limit": cap, "remaining": max(0.0, cap - used), "percent_used": used / cap * 100,
            "percent_resolution": None, "resets_at": reset,
            "reset_semantics": "timestamp" if reset is not None else "unknown",
            "scope": "account", "model": None,
        })

    if body.get("summary_error"):
        raise api.ProviderError(f"Command Code usage summary failed: {body['summary_error']}")
    summary = body.get("summary")
    if not isinstance(summary, dict):
        raise api.ProviderError("Command Code usage summary returned no object")
    remaining = _number(credits_obj.get("monthlyCredits"))
    used_month = _number(summary.get("totalMonthlyCredits"))
    if remaining is None or used_month is None or (used_month + remaining) <= 0:
        raise api.ProviderError("Command Code monthly credits are missing or non-positive")

    period = body.get("period_end") if type(body.get("period_end")) in (int, float) else None
    limit = used_month + remaining
    windows.append({
        "id": "monthly", "label": "monthly", "kind": "monthly", "seconds": None, "unit": "credits",
        "used": used_month, "limit": limit, "remaining": remaining,
        "percent_used": used_month / limit * 100,
        "percent_resolution": None, "resets_at": period,
        "reset_semantics": "timestamp" if period is not None else "unknown",
        "scope": "account", "model": None,
    })
    if period is None:
        if body.get("subscription_error"):
            notes.append(f"monthly window period end: {body['subscription_error']}")
        else:
            notes.append("monthly window: period end not reported")

    purchased = _number(credits_obj.get("purchasedCredits"))
    free = _number(credits_obj.get("freeCredits"))
    if purchased or free:
        notes.append(f"{api.fmt_count((purchased or 0) + (free or 0))} extra credits never count toward these windows")

    provider_data: dict[str, Any] = {
        "window_statuses": statuses,
        "period_start": _date(summary.get("periodStart")),
        "period_end": period,
        "purchased_credits": purchased,
        "free_credits": free,
    }
    if body.get("subscription_error"):
        provider_data["subscription_error"] = body["subscription_error"]
    return {
        "windows": windows,
        "balances": [],
        "plan": None,
        "provider_data": provider_data,
        "notes": notes,
    }


def render_cmdcode(reading: dict) -> list[str]:
    """Command Code's live credit windows and month."""
    from oc_usage import when
    title = "🐐 Command Code" + api.account_suffix(reading)
    http_status = (reading.get("provider_data") or {}).get("error_status")
    if http_status is None and isinstance(reading.get("error_status"), int):
        http_status = reading["error_status"]
    refused = ("the saved key was rejected, or Command Code's edge refused this client (Cloudflare 1010)"
               if reading.get("status") == "auth_needed" and http_status == 403 else None)
    if not reading.get("ok"):
        return [f"{title}: {reading.get('status') or 'not_known'}: {reading.get('error')}"
                + (f" ({refused})" if refused else "")]
    lines = [title, *api.source_lines(reading)]
    if refused:
        lines.append(f"   note: {refused}")
    statuses = (reading.get("provider_data") or {}).get("window_statuses") or {}
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = ("resets " + when(reset)) if reset is not None else "reset not reported"
        full = " · limit reached" if statuses.get(window["id"]) == "rate-limited" else ""
        lines.append(f"   {window['label']:<16}{api.fmt_count(window.get('used'))} / "
                     f"{api.fmt_count(window.get('limit'))} credits used "
                     f"({api.fmt_percent(window.get('percent_used'))}) · "
                     f"{api.fmt_count(window.get('remaining'))} credits left · {reset_text}{full}")
    return lines


# @beacon[
#   id=oc-usage-cmdcode@cmdcode_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Direct stateless read of Command Code billing (/v1/billing/credits, /v1/usage/summary, /v1/billing/subscriptions) with the active or named OpenCode key; zero cache skips, backoff, or wake, failing closed on missing 5h/weekly/monthly windows.,
# ]
def cmdcode_usage(**kwargs: Any) -> dict:
    """Read Command Code's meter directly at the act."""
    return api.read_provider("commandcode", **kwargs)


api.register_provider({
    "id": "commandcode",
    "url": CREDITS_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json",
                            "User-Agent": USER_AGENT},
    "fetch": _fetch_billing,
    "parse": parse_cmdcode,
    "render": render_cmdcode,
    "source": SOURCE,
})
