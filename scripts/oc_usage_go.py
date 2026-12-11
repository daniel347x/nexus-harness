"""OpenCode Go's own quota counters, using its existing saved inference key."""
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


def _percent(value):
    return (value if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100 else None)


def _reset(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


# @beacon[
#   id=oc-usage-go@parse_go,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Normalize Go's reported rolling weekly and monthly integer percentages and exact ISO resets; retain missing fields as unknown and allowlisted window statuses without inventing a plan billing anchor or extra-usage setting.,
# ]
def parse_go(body: Any) -> dict:
    """Read the documented usage object; missing counters are unknown, not zero."""
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict) or not any(isinstance(usage.get(name), dict) for name, *_ in WINDOWS):
        raise api.ProviderError("OpenCode Go usage endpoint returned no quota meters")
    windows, statuses, notes = [], {}, []
    for name, identifier, label, kind, seconds, semantics in WINDOWS:
        raw = usage.get(name) if isinstance(usage.get(name), dict) else {}
        percent, reset = _percent(raw.get("percent")), _reset(raw.get("resetsAt"))
        status = raw.get("status")
        statuses[identifier] = status if status in ("ok", "rate-limited") else None
        if percent is None:
            notes.append(f"{label}: usage percentage was not reported or was invalid")
        if reset is None:
            notes.append(f"{label}: reset time was not reported or was invalid")
        windows.append(api._window({
            "id": identifier, "label": label, "kind": kind, "seconds": seconds,
            "unit": "percent", "used": percent, "limit": 100,
            "remaining": None if percent is None else 100 - percent, "percent_used": percent,
            "percent_resolution": 1, "resets_at": reset,
            "reset_semantics": semantics if reset is not None else "unknown", "scope": "account", "model": None,
        }))
    return {"windows": windows, "balances": [], "plan": None,
            "provider_data": {"window_statuses": statuses}, "notes": notes}


def render_go(reading: dict) -> list[str]:
    """Show the provider's counters and resets, with the shared cache age and pace."""
    from oc_usage import when
    title = "🔋 OpenCode Go" + api.account_suffix(reading)
    if not reading.get("ok") and not reading.get("stale"):
        return [f"{title}: unavailable: {reading.get('error')}"]
    if reading.get("stale"):
        title += "  ⚠️ STALE — historical reading, NOT current quota"
    lines = [title + api.peak_note(reading), *api.source_lines(reading)]
    statuses = (reading.get("provider_data") or {}).get("window_statuses") or {}
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = ("recorded reset " if reading.get("stale") else "resets ") + when(reset) if reset else "reset unknown"
        full = " · limit reached" if statuses.get(window["id"]) == "rate-limited" else ""
        lines.append(f"   {window['label']:<16}{api.fmt_percent(window.get('percent_used'))} used · "
                     f"{api.fmt_percent(window.get('remaining'))} left · {reset_text}{full}")
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    lines.extend(f"   note: {note}" for note in reading.get("notes") or [])
    return lines


# @beacon[
#   id=oc-usage-go@go_usage,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=Read Go's actual account counters from inference/go/v1/usage with the active or explicitly referenced saved opencode-go Bearer key through the shared identity-bound cache and backoff; no model call credential write or estimated allowance.,
# ]
def go_usage(**kwargs: Any) -> dict:
    return api.read_provider("opencode-go", **kwargs)


api.register_provider({
    "id": "opencode-go", "integration_id": "opencode-go", "url": GO_USAGE_URL,
    "headers": lambda key: {"Authorization": f"Bearer {key}", "Accept": "application/json",
                            "User-Agent": "NEXUS-Harness-Usage/1.0 (opencode-companion; read-only quota)"},
    "parse": parse_go, "render": render_go, "source": SOURCE, "cache": "go-usage",
    "capabilities": {
        "quota_kind": "windows", "read_usage": True, "renew": "none", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None,
        "at_limit": "unknown", "concurrency_limit": None, "model_families": ["opencode-go/"],
    },
})
