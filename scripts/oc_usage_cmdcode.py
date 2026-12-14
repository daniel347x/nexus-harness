"""Command Code's own billing meter for ``oc.sh usage``: the plan's credit windows and the month.

``GET /v1/billing/credits`` reports the first-use 5-hour and weekly windows in plan credits with
exact resets, and the monthly credits remaining. ``GET /v1/usage/summary`` reports the credits
used this billing period, so the monthly allowance is that used plus the remaining, taken from
one read together or not at all. ``GET /v1/billing/subscriptions`` reports the period end; it is
read only while the last good one is missing or has passed, about once a month. A later read
that fails, is refused or has an unknown shape makes its own window unknown with a note and
leaves the earlier ones fresh. The saved OpenCode key is read in memory and never printed; the
edge refuses library-default User-Agents, so the reader names itself. No login, model call or
provider mutation happens here.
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
# (route key, window id, label, kind, seconds): the two rolling windows the plan paces.
WINDOWS = (("fiveHour", "5h", "5-hour", "rolling_5h", 18000), ("weekly", "weekly", "weekly", "weekly", 604800))
MIN_EPOCH_MS = 10 ** 12   # epoch milliseconds from late 2001 on; a bare epoch second is not this route's clock


def _number(value: Any) -> float | None:
    """A finite, non-negative count; anything else is unknown, never zero."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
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
    """A later read: its failure is recorded beside the earlier ones, except a 429, which the seam must see so
    the reader backs off instead of polling a meter that just refused it."""
    from oc_usage import UsageHTTPError
    try:
        result[key] = fetch(url, headers)
    except UsageHTTPError as error:
        if error.status == 429:
            raise
        result[key + "_error"] = str(error)
    except Exception as error:  # noqa: BLE001 - only a fixed status or type name, never a response body
        result[key + "_error"] = api._safe_error(error)


def _fetch_billing(fetch: Callable[[str, dict], Any], url: str, headers: dict, context: dict) -> dict:
    """The windows and remaining credits, then this period's used credits, then the period end only while
    the last good one is missing or has passed. A failed later read never discards an earlier one."""
    result = {"billing": fetch(url, headers)}
    _optional(fetch, SUMMARY_URL, headers, result, "summary")
    if "summary" not in result:
        return result
    summary = result["summary"] if isinstance(result["summary"], dict) else {}
    start, now = _date(summary.get("periodStart")), context.get("now")
    period_end = (context.get("previous") or {}).get("period_end")
    if (isinstance(period_end, (int, float)) and isinstance(now, (int, float)) and period_end > now
            and (start is None or period_end > start)):
        result["period_end"] = period_end
        return result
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
#   comment=Normalize Command Code's own numbers: the five-hour and weekly credit windows with their used, cap and reset, and a monthly window only from this read's used and remaining together; nothing is guessed or carried over, and a later read's failure leaves the earlier windows fresh.,
# ]
def parse_cmdcode(body: Any) -> dict:
    """Normalize the provider's own numbers: credit windows with exact resets, and a monthly window only
    from this read's used and remaining together. Nothing is guessed and nothing is carried over."""
    billing = body.get("billing") if isinstance(body, dict) else None
    credits = billing.get("credits") if isinstance(billing, dict) else None
    limits = billing.get("windowLimits") if isinstance(billing, dict) else None
    if not isinstance(credits, dict) or not isinstance(limits, dict):
        raise api.ProviderError("Command Code billing endpoint returned an unknown response")
    windows, notes, statuses = [], [], {}
    for key, identifier, label, kind, seconds in WINDOWS:
        raw = limits.get(key)
        if raw is None:
            notes.append(f"{label}: usage window not reported")
            continue
        used, cap = (_number(raw.get(field)) if isinstance(raw, dict) else None for field in ("used", "cap"))
        if used is None or cap is None or cap <= 0:
            raise api.ProviderError(f"Command Code returned an invalid {label} window")
        reset = _epoch_ms(raw.get("resetAt"))
        if reset is None:
            notes.append(f"{label}: reset time was not reported or was invalid")
        statuses[identifier] = "rate-limited" if raw.get("exceeded") is True else "ok"
        windows.append({
            "id": identifier, "label": label, "kind": kind, "seconds": seconds, "unit": "credits",
            "used": used, "limit": cap, "remaining": max(0.0, cap - used), "percent_used": used / cap * 100,
            "percent_resolution": None, "resets_at": reset,
            "reset_semantics": "timestamp" if reset is not None else "unknown",
            "scope": "account", "model": None,
        })
    if not windows:
        raise api.ProviderError("Command Code billing endpoint returned no usage windows")
    remaining = _number(credits.get("monthlyCredits"))
    summary = body.get("summary") if isinstance(body.get("summary"), dict) else {}
    used = _number(summary.get("totalMonthlyCredits"))
    if body.get("summary_error"):
        notes.append(f"monthly window unknown: usage summary unavailable ({body['summary_error']})")
    elif used is None:
        notes.append("monthly window unknown: usage summary returned no monthly credits used")
    if remaining is None:
        notes.append("monthly window unknown: billing endpoint returned no remaining monthly credits")
    period = body.get("period_end") if isinstance(body.get("period_end"), (int, float)) else None
    if used is not None and remaining is not None:
        limit = used + remaining
        windows.append({
            "id": "monthly", "label": "monthly", "kind": "monthly", "seconds": None, "unit": "credits",
            "used": used, "limit": limit, "remaining": remaining,
            "percent_used": used / limit * 100 if limit > 0 else None,
            "percent_resolution": None, "resets_at": period,
            "reset_semantics": "timestamp" if period is not None else "unknown",
            "scope": "account", "model": None,
        })
        if period is None:
            notes.append("monthly window: period end not reported"
                         + (f" ({body['subscription_error']})" if body.get("subscription_error") else ""))
    purchased, free = _number(credits.get("purchasedCredits")), _number(credits.get("freeCredits"))
    if purchased or free:
        notes.append(f"{api.fmt_count((purchased or 0) + (free or 0))} extra credits never count toward these windows")
    return {
        "windows": windows, "balances": [], "plan": None,
        "provider_data": {
            "window_statuses": statuses, "period_start": _date(summary.get("periodStart")),
            "period_end": period, "purchased_credits": purchased, "free_credits": free,
        },
        "notes": notes,
    }


def render_cmdcode(reading: dict) -> list[str]:
    """Command Code's credit windows and the month, with the shared cache age, pace and stale reasons."""
    from oc_usage import when
    title = "🐐 Command Code" + api.account_suffix(reading)
    # An HTTP 403 from this edge is either a rejected key or its refusal of the client (Cloudflare 1010).
    http_status = (reading.get("provider_data") or {}).get("error_status")
    if http_status is None and isinstance(reading.get("error_status"), int):
        http_status = reading["error_status"]
    refused = ("the saved key was rejected, or Command Code's edge refused this client (Cloudflare 1010)"
               if reading.get("status") == "auth_needed" and http_status == 403 else None)
    if not reading.get("ok") and not reading.get("stale"):
        return [f"{title}: {reading.get('status') or 'unavailable'}: {reading.get('error')}"
                + (f" ({refused})" if refused else "")]
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    lines = [title, *api.source_lines(reading)]
    if refused:
        lines.append(f"   note: {refused}")
    statuses = (reading.get("provider_data") or {}).get("window_statuses") or {}
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = ("recorded reset " if reading.get("stale") else "resets ") + when(reset) \
            if reset is not None else "reset not reported"
        full = " · limit reached" if statuses.get(window["id"]) == "rate-limited" else ""
        lines.append(f"   {window['label']:<16}{api.fmt_count(window.get('used'))} / "
                     f"{api.fmt_count(window.get('limit'))} credits used "
                     f"({api.fmt_percent(window.get('percent_used'))}) · "
                     f"{api.fmt_count(window.get('remaining'))} credits left · {reset_text}{full}")
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    return lines


# @beacon[
#   id=oc-usage-cmdcode@cmdcode_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Read Command Code's own billing meter with the active or credential_id-selected saved OpenCode key: the 5-hour and weekly credit windows with exact resets and the monthly window from this read's used plus remaining credits, never a constant or an old value; the period end is reread only once it has passed, a failed later read leaves the earlier windows fresh, and every read runs under the shared identity cache and backoff. Replaces the ledger estimate that read 2x high on the windows and 7x low on the month.,
# ]
def cmdcode_usage(**kwargs: Any) -> dict:
    """Read Command Code's real meter through the shared saved-key and identity-cache seam."""
    return api.read_provider("commandcode", **kwargs)


api.register_provider({
    "id": "commandcode", "url": CREDITS_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json",
                            "User-Agent": USER_AGENT},
    "fetch": _fetch_billing, "parse": parse_cmdcode, "render": render_cmdcode,
    "source": SOURCE, "cache": "cmdcode-usage",
})
