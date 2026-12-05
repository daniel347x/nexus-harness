#!/usr/bin/env python3
"""Passive recorder for the documented Antigravity statusLine callback.

The native runtime supplies stdin. Save only quota bucket fields, its account and
plan, and the callback receipt time. No content, context, cost estimate, credential,
native command or network access is involved. Installation and headless firing
are separate facts; this script does not install itself or start an agent.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import time

import oc_usage_api as api

PATH = api.STATE_DIR.parent / "neon-statusline.json"
QUOTA_FIELDS = ("remaining_fraction", "remaining_amount", "reset_time", "reset_in_seconds", "disabled")


def project(payload, received_at):
    """The documented quota/account allowlist, with unknown data explicit and no payload copying."""
    result = {"schemaVersion": 1, "source": "documented Antigravity statusLine callback",
              "received_at": received_at, "provider_observed_at": None,
              "ok": False, "quota": {}, "email": None, "plan_tier": None, "error": None}
    if not isinstance(payload, dict) or not isinstance(payload.get("quota"), dict) or not payload["quota"]:
        result["error"] = "The native callback supplied no quota buckets"
        return result
    for key in ("email", "plan_tier"):
        if isinstance(payload.get(key), str):
            result[key] = payload[key]
    for name, row in payload["quota"].items():
        if not isinstance(name, str) or not isinstance(row, dict):
            result["error"] = "The native callback quota shape is unknown"
            return result
        clean = {key: row[key] for key in QUOTA_FIELDS if key in row}
        for key, value in clean.items():
            numeric = type(value) in (int, float) and math.isfinite(value)
            valid = ((numeric and 0 <= value <= 1) if key == "remaining_fraction" else
                     (numeric and value >= 0) if key in ("remaining_amount", "reset_in_seconds") else
                     isinstance(value, str) if key == "reset_time" else type(value) is bool)
            if not valid:
                result["error"] = "The native callback supplied an invalid quota field"
                return result
        if not clean or (not any(key in clean for key in ("remaining_fraction", "remaining_amount"))
                         and clean.get("disabled") is not True):
            result["error"] = "The native callback supplied a quota bucket without remaining usage"
            return result
        result["quota"][name] = clean
    result["ok"] = True
    return result


# @beacon[
#   id=oc-neon-statusline@record,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Record only documented native statusLine quota fields account and plan with a separate callback receipt clock; atomic private writes and receipt ordering keep concurrent callbacks whole, malformed callbacks record unknown, and no content credential quota poll or native launch occurs.,
# ]
def record(payload, *, path=PATH, received_at=None):
    """Persist a quota-only callback; its receipt clock is not a provider freshness attestation."""
    snapshot = project(payload, time.time() if received_at is None else received_at)
    path = Path(path)
    with api._locked(path):
        try:
            previous = json.loads(path.read_text())
        except (OSError, ValueError):
            previous = {}
        previous_at = previous.get("received_at") if isinstance(previous, dict) else None
        if type(previous_at) in (int, float) and previous_at > snapshot["received_at"]:
            return snapshot  # A callback received earlier must not replace a later observation.
        from oc_usage import _atomic_private
        _atomic_private(path, (json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
    return snapshot


def main(*, stdin=None, path=PATH, clock=time.time):
    """Consume one supported callback and stay silent, preserving the native/default status display."""
    try:
        payload = json.load(sys.stdin if stdin is None else stdin)
    except (ValueError, UnicodeError):
        payload = None  # Do not print or retain malformed input.
    record(payload, path=path, received_at=clock())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
