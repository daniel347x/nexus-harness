"""OpenCode Go's own quota counters, read directly at the act with its saved inference key."""
from __future__ import annotations

from datetime import datetime
import math
from typing import Any

import oc_usage_api as api

GO_USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
SOURCE = "inference/go/v1/usage · OpenCode saved credential"
WINDOWS = (
    ("rolling", "5h", "five-hour", "rolling_5h", 18000, "rolling_after_consumption"),
    ("weekly", "weekly", "weekly", "weekly", 604800, "timestamp"),
    ("monthly", "monthly", "monthly", "monthly", None, "timestamp"),
)


def _percent(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100:
        return float(value)
    return None


def _reset(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


# @beacon[
#   id=oc-usage-go@parse_go,
#   slice_labels=opc-basic,opc-pool-choice,
#   kind=ast,
#   comment=Fail-closed parser for OpenCode Go's usage object: requires all three windows (rolling, weekly, monthly), each with a finite non-boolean percent in [0, 100] and a recognized status ('ok' or 'rate-limited'); any missing window, invalid percent, or absent/null/unrecognized status raises ProviderError (not known).,
# ]
def parse_go(body: Any) -> dict:
    """Require all three Go windows with valid percents and recognized statuses; fail closed."""
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        raise api.ProviderError("OpenCode Go usage endpoint returned no usage object")
    windows, statuses, notes = [], {}, []
    for name, identifier, label, kind, seconds, semantics in WINDOWS:
        raw = usage.get(name)
        if not isinstance(raw, dict):
            raise api.ProviderError(f"OpenCode Go usage missing required window {name}")
        percent = _percent(raw.get("percent"))
        if percent is None:
            raise api.ProviderError(f"OpenCode Go {label} percent is missing or out of range")
        status = raw.get("status")
        if status not in ("ok", "rate-limited"):
            raise api.ProviderError(f"OpenCode Go {label} status is missing or unrecognized ({status!r})")
        statuses[identifier] = status
        reset = _reset(raw.get("resetsAt"))
        if reset is None:
            notes.append(f"{label}: reset time was not reported or was invalid")
        windows.append(api._window({
            "id": identifier, "label": label, "kind": kind, "seconds": seconds,
            "unit": "percent", "used": percent, "limit": 100,
            "remaining": 100 - percent, "percent_used": percent,
            "percent_resolution": 1, "resets_at": reset,
            "reset_semantics": semantics if reset is not None else "unknown",
            "scope": "account", "model": None,
        }))
    return {"windows": windows, "balances": [], "plan": None,
            "provider_data": {"window_statuses": statuses}, "notes": notes}


def render_go(reading: dict) -> list[str]:
    """Show OpenCode Go's live counters and resets."""
    from oc_usage import when
    title = "🔋 OpenCode Go" + api.account_suffix(reading)
    if not reading.get("ok"):
        return [f"{title}: {reading.get('status') or 'not_known'}: {reading.get('error')}"]
    lines = [title, *api.source_lines(reading)]
    statuses = (reading.get("provider_data") or {}).get("window_statuses") or {}
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = ("resets " + when(reset)) if reset else "reset unknown"
        full = " · limit reached" if statuses.get(window["id"]) == "rate-limited" else ""
        lines.append(f"   {window['label']:<16}{api.fmt_percent(window.get('percent_used'))} used · "
                     f"{api.fmt_percent(window.get('remaining'))} left · {reset_text}{full}")
    return lines


# @beacon[
#   id=oc-usage-go@go_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Direct stateless read of OpenCode Go's inference/go/v1/usage with the active or explicitly named saved opencode-go Bearer key; fail-closed parsing with zero cache, backoff, or wake.,
# ]
def go_usage(**kwargs: Any) -> dict:
    return api.read_provider("opencode-go", **kwargs)


api.register_provider({
    "id": "opencode-go",
    "url": GO_USAGE_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json",
                            "User-Agent": "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"},
    "parse": parse_go,
    "render": render_go,
    "source": SOURCE,
})
