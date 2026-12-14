#!/usr/bin/env python3
"""Quota readings for the permanent usage database.

This module is the quota half of ``scripts/oc_usage_db.py``. It records one row
per account and window for every reading it sees, in ``quota_readings`` (created
here if the main store has not created it), and it appends every repeated
observation to ``quota_samples``, so a meter value read twice is not lost.

Public entry points
-------------------
``sample(db, source='oc.sh usage --json') -> dict``
    Run the existing launcher (``bash scripts/oc.sh usage --json``) with a
    timeout, normalize its ``subscriptions`` envelope, and persist every
    account and window it carries. No provider reader lives here; the launcher
    owns them. A normal success prints nothing and returns a summary dict.

``import_history(db) -> dict``
    Load the historical points that exist on disk: the latest per-account quota
    caches, the small meter receipts of the earlier conductor-telemetry job,
    its calibration points, and the explicit manual series quoted in Workflowy
    [ap:ELONRW], [ap:MN3H5Z] and [ap:JJS65Y]. Every row keeps its source;
    approximate clocks and label-only account bindings are written into
    ``raw``. No whole prose message is imported, only the listed points.

``import_reading(db, payload, source, sampled_at=None) -> int``
    Persist an externally supplied usage payload: a full
    ``oc.sh usage --json`` object, a normalized ``subscriptions`` snapshot, a
    single normalized reading, a legacy provider payload (``chatgpt`` or
    ``claude``), a ``subscription`` wrapper, or a list of readings. Returns the
    number of new ``quota_readings`` rows.

``attach_pace(reading, db=None, aim=PACE_AIM_DEFAULT, now=None) -> dict``
    Attach pacing to one normalized reading in place: ``pace`` on every window
    (burn over the last 1, 6 and 24 hours, reset-aware; ``hours_left``;
    ``line_per_hour``, the pace that lands the window on the aim;
    ``projected_percent_at_reset``; a ``cold`` / ``on_line`` / ``hot`` / ``dry``
    state; ``estimated`` with our-own-calls estimate for a stale Grok meter) and
    ``pace`` on every balance (OpenRouter's dollars a day over the last 1 and 7
    days), plus the reading's ``peak`` clock. Everything is additive: None when
    the database is missing, and a reading never fails for lack of pace.

``pace_report(db, aim=PACE_AIM_DEFAULT, now=None) -> list[dict]``
    The same pace straight from the database for every window and balance that
    has readings — the ``oc.sh usage_db pace`` surface, no live reading.
    Repeated reads on one caller-supplied, never-written connection reuse that
    connection's in-memory series memo (no file, table or store), validated
    against every commit by another connection.

``peak_for_reading(reading, now=None) -> dict | None``
    The reading's pool peak clock ``{now, next_start, next_end, multiplier}``
    from the one table in ``usage_db_prices``, or None.

``db`` is either a filesystem path or an open ``sqlite3.Connection``. The
public helpers create their tables when missing and commit their own writes.

Row conventions
---------------
* ``window`` is the normalized window id (``5h``, ``weekly``, ``monthly``,
  ``weekly:fable`` and so on). A balance row uses ``balance:<id>`` so a balance
  can never collide with a window of the same name.
* ``unit`` is the meter's own unit: ``percent``, ``credits``, ``usd``.
* ``used`` is the used value in that unit; for percent windows it is the percent
  point value, matching ``oc_subscriptions`` normalization. ``limit_value`` is
  the window limit, ``remaining`` the remaining value, and ``used_percent`` the
  normalized percent when the envelope supplies a valid one (an over-limit
  percentage is not invented; a null percent stays null, with ``used`` and
  ``remaining`` still carrying the real numbers for credit windows).
* ``resets_at`` is epoch seconds. ``observed_at`` is the provider observation
  time; ``sampled_at`` is when this database saw the reading; ``age_seconds`` is
  the provider's reported age.
* ``raw`` is a compact JSON envelope holding the original window or balance
  object, the reading-level source, the account object, and, where relevant,
  the cache file, the clock note and the account binding.

Identity
--------
A reading id is the SHA-256 of provider, account, window, observed_at and the
row content (unit, used, limit, remaining, used_percent, resets_at). Status is
provenance metadata, not content: the same observation saved by two sources
deduplicates, and the first row keeps its status.
It never includes the build clock, so re-importing the same reading is a no-op.
A repeated observation at a later instant is recorded in ``quota_samples``.

What the historical load can and cannot support
----------------------------------------------
The manual series covers roughly 01:34 to 05:00 EST on 2026-11-09, at whole
points for Claude, ChatGPT, Kimi and Grok and in credits for GLM. The ChatGPT
points from 2026-11-06 belong to a different reset anchor than the 2026-11-09
points; both anchors are kept in ``resets_at`` and must be segmented by a fit.
The caches contribute one current point per account. Any meter fit needs many
more points over hours; this module records them, it does not manufacture them.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import threading
import time
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

from allocator_providers import load_provider_data, normalize_window_identity
from usage_db_prices import PEAK_CLOCKS, peak_clock
from usage_db_store import classify_quota_window

SCRIPT_DIR = Path(__file__).resolve().parent
OC_SH = SCRIPT_DIR / "oc.sh"
STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion")
CHATGPT_ACCOUNTS_FILE = Path.home() / ".config" / "opencode-companion" / "chatgpt-accounts.json"

# The earlier telemetry job kept its receipts and calibration files here. The
# absolute path is the evidence location tonight; the sibling form covers the
# same repository layout when the checkout lives under __repos.
TELEMETRY_CANDIDATES = (
    Path(os.environ.get("OC_TELEMETRY_DIR", "")).expanduser() if os.environ.get("OC_TELEMETRY_DIR") else None,
    SCRIPT_DIR.parent.parent / "oc-scratch" / "opencode-companion" / "conductor-telemetry",
    Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-telemetry"),
)

# The weekly reset that governed the 2026-11-06 ChatGPT personal points. It is
# the resets_at in receipts/chatgpt-personal-2.json (2026-11-13 04:11:07 EST).
CHATGPT_PERSONAL_OLD_RESET = 1794561067.0

RECEIPT_FILES = (
    "chatgpt-personal-2.json",
    "leg2-meter-start.json",
    "leg2-meter-end.json",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS quota_readings (
    id TEXT PRIMARY KEY,
    sampled_at REAL,
    observed_at REAL,
    provider TEXT,
    account TEXT,
    window TEXT,
    unit TEXT,
    used REAL,
    limit_value REAL,
    remaining REAL,
    used_percent REAL,
    resets_at REAL,
    age_seconds REAL,
    status TEXT,
    source TEXT,
    raw TEXT,
    meter_kind TEXT CHECK(meter_kind IS NULL OR meter_kind IN ('window','balance')),
    window_kind TEXT,
    parent_window TEXT,
    rollup_kind TEXT CHECK(rollup_kind IS NULL OR rollup_kind IN ('general','model_scoped','product_alias','balance')),
    window_scope_model TEXT,
    budget_period_kind TEXT CHECK(budget_period_kind IS NULL OR budget_period_kind IN ('5h','daily','weekly','monthly','lifetime','unknown'))
);
CREATE INDEX IF NOT EXISTS quota_window_time
    ON quota_readings (provider, account, window, observed_at);
CREATE INDEX IF NOT EXISTS quota_readings__sampled_at
    ON quota_readings (sampled_at);
CREATE TABLE IF NOT EXISTS quota_samples (
    reading_id TEXT NOT NULL,
    sampled_at REAL NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (reading_id, sampled_at, source)
);
CREATE INDEX IF NOT EXISTS quota_samples__sampled_at
    ON quota_samples (sampled_at);
"""

# Explicit manual points, in chronological order per pool. Each point carries
# its source handle, its stated clock, a clock precision in seconds and a note.
# Percent points use used as percent points; credit points use used/limit_value.
# A balance point sets row_kind to balance and gives limit_value/remaining.
MANUAL_POINTS = (
    # Claude third, weekly percent.
    dict(provider="claude", account="third", window="weekly", unit="percent", used=21,
         resets_at="2026-11-15T02:00:00-05:00", observed_at="2026-11-09T01:34:00-05:00",
         source="Workflowy [ap:ELONRW] Known (seat allocator)", precision=60,
         note="Claude third 21 percent at 01:34 EST, from the seat allocator's first readings."),
    dict(provider="claude", account="third", window="weekly", unit="percent", used=22,
         resets_at="2026-11-15T02:00:00-05:00", observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="Claude third 22 percent at the watch baseline, 02:31 EST."),
    dict(provider="claude", account="third", window="weekly", unit="percent", used=28,
         resets_at="2026-11-15T02:00:00-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="Claude third 28 percent at 03:41 EST."),
    dict(provider="claude", account="third", window="weekly", unit="percent", used=29,
         resets_at="2026-11-15T02:00:00-05:00", observed_at="2026-11-09T03:50:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:50 EST", precision=60,
         note="Claude third 29 percent at 03:50 EST."),
    dict(provider="claude", account="third", window="weekly", unit="percent", used=30,
         resets_at="2026-11-15T02:00:00-05:00", observed_at="2026-11-09T03:59:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:59 EST", precision=60,
         note="Claude third 30 percent at 03:59 EST."),
    # Claude personal, weekly percent.
    dict(provider="claude", account="personal", window="weekly", unit="percent", used=0,
         resets_at="2026-11-15T16:00:00-05:00", observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="Claude personal 0 percent at the watch baseline, 02:31 EST."),
    dict(provider="claude", account="personal", window="weekly", unit="percent", used=0,
         resets_at="2026-11-15T16:00:00-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="Claude personal 0 percent at 03:41 EST."),
    # Claude work, weekly percent.
    dict(provider="claude", account="work", window="weekly", unit="percent", used=97,
         resets_at="2026-11-09T11:00:00-05:00", observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="Claude work 97 percent at the watch baseline, 02:31 EST; resets Monday 11:00 EST."),
    dict(provider="claude", account="work", window="weekly", unit="percent", used=97,
         resets_at="2026-11-09T11:00:00-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="Claude work 97 percent at 03:41 EST."),
    # ChatGPT personal, weekly percent, 2026-11-09 segment.
    dict(provider="chatgpt", account="personal", window="weekly", unit="percent", used=81,
         resets_at="2026-11-14T00:43:55-05:00", observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         reset_note=("Reset anchor for the 2026-11-09 segment, taken from the 04:51 EST "
                     "per-account cache; the source states only the percent."),
         note="ChatGPT personal 81 percent at the watch baseline, 02:31 EST."),
    dict(provider="chatgpt", account="personal", window="weekly", unit="percent", used=84,
         resets_at="2026-11-14T00:43:55-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         reset_note="Same 2026-11-09 segment anchor as the 02:31 point.",
         note="ChatGPT personal 84 percent at 03:41 EST."),
    # ChatGPT work, weekly percent.
    dict(provider="chatgpt", account="work", window="weekly", unit="percent", used=92,
         resets_at="2026-11-14T21:17:54-05:00", observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="ChatGPT work 92 percent at the watch baseline, 02:31 EST."),
    dict(provider="chatgpt", account="work", window="weekly", unit="percent", used=92,
         resets_at="2026-11-14T21:17:54-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="ChatGPT work 92 percent at 03:41 EST."),
    # Kimi five-hour, rolling percent.
    dict(provider="kimi", account="main", window="5h", unit="percent", used=26,
         observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="Kimi five-hour 26 percent at the watch baseline, 02:31 EST; the rolling reset time was not stated."),
    dict(provider="kimi", account="main", window="5h", unit="percent", used=33.99,
         resets_at="2026-11-09T03:58:00-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="Kimi five-hour 33.99 percent at 03:41 EST; the window resets at 03:58 EST."),
    dict(provider="kimi", account="main", window="5h", unit="percent", used=35.14,
         resets_at="2026-11-09T03:58:00-05:00", observed_at="2026-11-09T03:50:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:50 EST", precision=60,
         note="Kimi five-hour 35.14 percent at 03:50 EST."),
    dict(provider="kimi", account="main", window="5h", unit="percent", used=35.69,
         resets_at="2026-11-09T03:58:00-05:00", observed_at="2026-11-09T03:55:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:55 EST", precision=60,
         note="Kimi five-hour 35.69 percent at 03:55 EST."),
    # Kimi monthly, percent.
    dict(provider="kimi", account="main", window="monthly", unit="percent", used=9.02,
         resets_at="2026-12-08T19:00:00-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         reset_note="The source states the date 12-08; the exact 19:00 EST anchor comes from the per-account cache.",
         note="Kimi month 9.02 percent at 03:41 EST."),
    dict(provider="kimi", account="main", window="monthly", unit="percent", used=9.09,
         resets_at="2026-12-08T19:00:00-05:00", observed_at="2026-11-09T03:50:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:50 EST", precision=60,
         note="Kimi month 9.09 percent at 03:50 EST."),
    dict(provider="kimi", account="main", window="monthly", unit="percent", used=9.13,
         resets_at="2026-12-08T19:00:00-05:00", observed_at="2026-11-09T03:55:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:55 EST", precision=60,
         note="Kimi month 9.13 percent at 03:55 EST."),
    # GLM five-hour and weekly, credits.
    dict(provider="zai", account="main", window="5h", unit="credits", used=4496, limit_value=28000,
         resets_at="2026-11-09T08:10:45.634-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="GLM five-hour 4,496 of 28,000 credits at 03:41 EST."),
    dict(provider="zai", account="main", window="weekly", unit="credits", used=4647, limit_value=140000,
         resets_at="2026-11-15T18:24:56.998-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="GLM weekly 4,647 of 140,000 credits at 03:41 EST."),
    dict(provider="zai", account="main", window="5h", unit="credits", used=8315, limit_value=28000,
         resets_at="2026-11-09T08:10:45.634-05:00", observed_at="2026-11-09T03:50:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:50 EST", precision=60,
         note="GLM five-hour 8,315 of 28,000 credits at 03:50 EST."),
    dict(provider="zai", account="main", window="weekly", unit="credits", used=8466, limit_value=140000,
         resets_at="2026-11-15T18:24:56.998-05:00", observed_at="2026-11-09T03:50:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:50 EST", precision=60,
         note="GLM weekly 8,466 of 140,000 credits at 03:50 EST."),
    dict(provider="zai", account="main", window="5h", unit="credits", used=12218, limit_value=28000,
         resets_at="2026-11-09T08:10:45.634-05:00", observed_at="2026-11-09T03:55:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:55 EST", precision=60,
         note="GLM five-hour 12,218 of 28,000 credits at 03:55 EST."),
    dict(provider="zai", account="main", window="weekly", unit="credits", used=12369, limit_value=140000,
         resets_at="2026-11-15T18:24:56.998-05:00", observed_at="2026-11-09T03:55:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:55 EST", precision=60,
         note="GLM weekly 12,369 of 140,000 credits at 03:55 EST."),
    dict(provider="zai", account="main", window="5h", unit="credits", used=28397, limit_value=28000,
         remaining=0, resets_at="2026-11-09T08:10:45.634-05:00",
         observed_at="2026-11-09T04:14:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 04:14 EST; confirmed by [ap:JJS65Y]", precision=60,
         note=("GLM five-hour 28,397 of 28,000 credits at 04:14 EST; the window is exhausted and "
               "[ap:JJS65Y] reports remaining 0.")),
    dict(provider="zai", account="main", window="weekly", unit="credits", used=28548, limit_value=140000,
         resets_at="2026-11-15T18:24:56.998-05:00", observed_at="2026-11-09T04:14:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 04:14 EST; confirmed by [ap:JJS65Y]", precision=60,
         note="GLM weekly 28,548 of 140,000 credits at 04:14 EST."),
    # Grok weekly pool, percent.
    dict(provider="grok", account="main", window="weekly", unit="percent", used=10,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T02:23:00-05:00",
         source="Workflowy [ap:ELONRW] Known (seat allocator)", precision=60,
         note="Grok weekly pool 10 percent at 02:23 EST."),
    dict(provider="grok", account="main", window="weekly", unit="percent", used=10,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="Grok weekly pool 10 percent at the watch baseline, 02:31 EST."),
    dict(provider="grok", account="main", window="weekly", unit="percent", used=11,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T02:40:00-05:00",
         source="Workflowy [ap:ELONRW] Known (seat allocator)", precision=120,
         clock_note="The source says about 02:40; the minute is approximate.",
         note="Grok weekly pool 11 percent at about 02:40 EST."),
    dict(provider="grok", account="main", window="weekly", unit="percent", used=15,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T03:24:00-05:00",
         source="Workflowy [ap:ELONRW] Known (seat allocator)", precision=60,
         note="Grok weekly pool 15 percent by 03:24 EST."),
    dict(provider="grok", account="main", window="weekly", unit="percent", used=16,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T03:41:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:41 EST", precision=60,
         note="Grok weekly pool 16 percent at 03:41 EST."),
    dict(provider="grok", account="main", window="weekly", unit="percent", used=16,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T03:50:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:50 EST", precision=60,
         note="Grok weekly pool 16 percent at 03:50 EST."),
    dict(provider="grok", account="main", window="weekly", unit="percent", used=16,
         resets_at="2026-11-15T08:53:11.043-05:00", observed_at="2026-11-09T03:55:00-05:00",
         source="Workflowy [ap:ELONRW] ## Log 2026-11-09 03:55 EST", precision=60,
         note="Grok weekly pool 16 percent at 03:55 EST."),
    # OpenRouter prepaid balance, dollars.
    dict(provider="openrouter", account="main", window="balance:credits", row_kind="balance",
         unit="usd", used=None, limit_value=26500.0, remaining=413.0,
         observed_at="2026-11-09T02:31:00-05:00",
         source="Workflowy [ap:MN3H5Z] Baseline (watch)", precision=60,
         note="OpenRouter prepaid credit remaining 413 dollars at 02:31 EST; the source rounds to whole dollars."),
)

# Fallback copy of the earlier job's ChatGPT personal calibration points, used
# only when conductor-telemetry/meter-calibration.json is absent. Each entry is
# (ISO clock, percent point, provenance label). They belong to the 2026-11-06
# weekly segment, whose reset is CHATGPT_PERSONAL_OLD_RESET.
WOQB45_POINTS = (
    {"observed_at": "2026-11-06T09:10:00+00:00", "percent": 0, "label": "Approximate reset", "precision": 300, "synthetic_reset": True},
    {"observed_at": "2026-11-06T10:36:00+00:00", "percent": 12, "label": "Manager log, approximate", "precision": 300, "synthetic_reset": False},
    {"observed_at": "2026-11-06T16:19:00+00:00", "percent": 36, "label": "Manager log, approximate", "precision": 300, "synthetic_reset": False},
    {"observed_at": "2026-11-06T19:13:00+00:00", "percent": 46, "label": "Manager log, approximate", "precision": 300, "synthetic_reset": False},
    {"observed_at": "2026-11-06T19:52:00+00:00", "percent": 49, "label": "Manager log, approximate", "precision": 300, "synthetic_reset": False},
    {"observed_at": "2026-11-06T20:05:00+00:00", "percent": 50, "label": "Manager log, approximate", "precision": 300, "synthetic_reset": False},
    {"observed_at": "2026-11-06T20:11:04+00:00", "percent": 50, "label": "Own usage tool", "precision": 1, "synthetic_reset": False},
    {"observed_at": "2026-11-06T20:26:52.052320+00:00", "percent": 51, "label": "Own usage tool", "precision": 1, "synthetic_reset": False},
)


def _num(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def _epoch(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        number = float(value)
        return number / 1000.0 if abs(number) > 1e12 else number
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        try:
            return float(text)
        except (TypeError, ValueError):
            return None


def _slug(value: Any) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return text or "window"


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _reading_id(provider: str, account: str, window: str, observed_at: float | None,
                content: dict[str, Any]) -> str:
    payload = _dump([provider, account, window, observed_at, content])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _connect(db: Any) -> tuple[sqlite3.Connection, bool]:
    if isinstance(db, sqlite3.Connection):
        return db, False
    if isinstance(db, str) and db == ":memory:":
        conn = sqlite3.connect(":memory:")
        conn.execute("PRAGMA busy_timeout=60000")
        return conn, True
    path = Path(db).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA busy_timeout=60000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    return conn, True


def _ensure_schema(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


# @beacon[
#   id=usage-db@ensure_schema,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Create the quota_readings and quota_samples tables and their indexes when missing, without changing an existing main-store table.,
# ]
def ensure_schema(db: Any) -> None:
    """Create the quota tables and indexes if the main store has not done it."""
    conn, owns = _connect(db)
    try:
        _ensure_schema(conn)
        conn.commit()
    finally:
        if owns:
            conn.close()


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _status_of(reading: dict) -> str:
    status = reading.get("status")
    if isinstance(status, str) and status:
        return status
    if reading.get("stale") is True:
        return "stale"
    return "ok" if reading.get("ok") is True else "unavailable"


def _window_percent(unit: str, used: float | None,
                    remaining: float | None, percent: float | None) -> tuple[float | None, float | None]:
    """Apply the oc_subscriptions percent rule: an out-of-range percent is unknown."""
    value = _num(percent)
    if value is not None and not 0 <= value <= 100:
        value = None
        if unit == "percent":
            used = remaining = None
    if value is not None:
        value = round(value, 2)
    return value, used


def _row(*, provider: str, account: str, window: str, unit: str, used: float | None,
         limit_value: float | None, remaining: float | None, used_percent: float | None,
         resets_at: float | None, observed_at: float | None, age_seconds: float | None,
         status: str, source: str, sampled_at: float | None, raw: dict) -> dict:
    return {
        "provider": provider,
        "account": account,
        "window": window,
        "unit": unit,
        "used": used,
        "limit_value": limit_value,
        "remaining": remaining,
        "used_percent": used_percent,
        "resets_at": resets_at,
        "observed_at": observed_at,
        "age_seconds": age_seconds,
        "status": status,
        "source": source,
        "sampled_at": sampled_at,
        "raw": raw,
        # The v6 typed reading: the same classifier the migration backfill uses, never a caller's own slicing.
        **classify_quota_window(provider, window, raw),
    }


# @beacon[
#   id=usage-db-quota@rows_from_reading,
#   slice_labels=opc-basic,opc-neon-usage,opc-usage-store,
#   kind=ast,
#   comment=Serialize normalized readings with original clocks and typed Neon provenance, every row carrying its v6 typed window reading (meter kind, window kind, parent window, rollup kind, scoped model, budget period) from the store's one classifier; skip signed-out Neon projections (never a reading) and exclude local-only validation_url from persisted quota_readings rows.,
# ]
def _rows_from_reading(reading: dict, source: str, sampled_at: float | None = None, *,
                       account_override: str | None = None, binding: str | None = None,
                       extra_raw: dict | None = None, provider_override: str | None = None,
                       window_id: Any = None) -> list[dict]:
    """Persist source observations and typed provenance, never a signed-out Neon projection or validation_url."""
    if not isinstance(reading, dict):
        return []
    provider = str(provider_override or reading.get("provider") or "unknown")
    estimated = provider == "ledger"
    account_obj = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    account = account_override or str(account_obj.get("label") or reading.get("id") or "unknown")
    observed_at = _epoch(reading.get("observed_at"))
    age = _num(reading.get("age_seconds"))
    status = _status_of(reading)
    reading_source = reading.get("source")
    base_raw = {
        "reading_source": reading_source,
        "account": account_obj or {"label": account},
        "observed_at": observed_at,
        "age_seconds": age,
        "status": status,
        "source_reading_id": reading.get("id"),
    }
    if provider == "neon":
        data = reading.get("provider_data") or {}
        if data.get("signed_in") is False:
            return []
        base_raw.update(estimated=bool(data.get("estimated")), provider_data={
            key: data[key] for key in ("measurement", "observation_state", "account_identity", "attribution",
                                       "account_state", "validation_required", "validation_since",
                                       "last_read_status", "last_skipped_at", "last_skip_reason",
                                       "expired_windows", "observed_windows", "next_read_at", "last_attempt_at",
                                       "last_read_error")
            if key in data})
    if provider == "claude":
        data = reading.get("provider_data") or {}
        for key in ("credential_binding", "native_quota", "native_overage"):
            if isinstance(data.get(key), dict):
                base_raw[key] = data[key]
    if estimated:
        data = reading.get("provider_data") or {}
        base_raw.update(estimated=True, provider_data={
            "opencode_providers": list(data.get("opencode_providers") or []),
        })
        # The estimate is evaluated at this sample, using calls loaded as of the
        # source observation. Keep that data clock in raw, so resampling never
        # makes an old or failed call load look current. Provider stays "ledger":
        # these points are pacing evidence, never independent calibration meters.
        observed_at = sampled_at if sampled_at is not None else observed_at
    if binding:
        base_raw["account_binding"] = binding
    if extra_raw:
        base_raw.update(extra_raw)
    row_sampled_at = sampled_at if sampled_at is not None else observed_at
    rows: list[dict] = []
    for window in reading.get("windows") or []:
        if not isinstance(window, dict):
            continue
        unit = str(window.get("unit") or "percent")
        used = _num(window.get("used"))
        limit_value = _num(window.get("limit"))
        remaining = _num(window.get("remaining"))
        percent = _num(window.get("percent_used"))
        raw_percent = _num(window.get("percent"))
        if percent is None and raw_percent is not None:
            percent = raw_percent
            if unit == "percent" and used is None:
                used = raw_percent
                limit_value = 100.0 if limit_value is None else limit_value
                remaining = round(100 - raw_percent, 2) if remaining is None else remaining
        percent, used = _window_percent(unit, used, remaining, percent)
        if window_id is not None:
            window_name = str(window_id(window))
        else:
            window_name = str(window.get("id") or _slug(window.get("label") or "window"))
        raw = dict(base_raw)
        raw["row_kind"] = "window"
        raw["window"] = window
        rows.append(_row(provider=provider, account=account, window=window_name, unit=unit,
                         used=used, limit_value=limit_value, remaining=remaining,
                         used_percent=percent, resets_at=_epoch(window.get("resets_at")),
                         observed_at=observed_at, age_seconds=age, status=status,
                         source=source, sampled_at=row_sampled_at, raw=raw))
    for balance in reading.get("balances") or []:
        if not isinstance(balance, dict) or balance.get("enabled") is False:
            continue
        total = _num(balance.get("total"))
        used = _num(balance.get("used"))
        remaining = _num(balance.get("remaining"))
        if total is None and remaining is None:
            continue
        unit = str(balance.get("currency") or balance.get("kind") or "credits").lower()
        percent = round(used / total * 100, 2) if used is not None and total is not None and total > 0 else None
        window_id = "balance:" + str(balance.get("id") or _slug(balance.get("label") or "balance"))
        raw = dict(base_raw)
        raw["row_kind"] = "balance"
        raw["balance"] = balance
        rows.append(_row(provider=provider, account=account, window=window_id, unit=unit,
                         used=used, limit_value=total, remaining=remaining,
                         used_percent=percent, resets_at=_epoch(balance.get("resets_at")),
                         observed_at=observed_at, age_seconds=age, status=status,
                         source=source, sampled_at=row_sampled_at, raw=raw))
    return rows


def _claude_window_id(window: dict) -> str:
    return normalize_window_identity("claude", window)["id"]


def _chatgpt_window_id(window: dict) -> str:
    return normalize_window_identity("chatgpt", window)["id"]


def _rows_from_legacy_chatgpt(payload: dict, source: str, sampled_at: float | None = None) -> list[dict]:
    raw_reading = payload.get("chatgpt")
    if not isinstance(raw_reading, dict):
        raw_reading = payload if isinstance(payload.get("windows"), list) else {}
    if not raw_reading:
        return []
    account_obj = raw_reading.get("account") if isinstance(raw_reading.get("account"), dict) else {}
    account = str(payload.get("account_requested") or account_obj.get("label") or "personal")
    observed_at = _epoch(raw_reading.get("observed_at"))
    age = _num(raw_reading.get("age_seconds"))
    status = _status_of(raw_reading)
    row_sampled_at = sampled_at if sampled_at is not None else observed_at
    base_raw = {
        "reading_source": raw_reading.get("source"),
        "account": account_obj or {"label": account},
        "account_binding": "label from the receipt's account_requested or account stamp; not a credential identity",
        "observed_at": observed_at,
        "age_seconds": age,
        "status": status,
        "plan": raw_reading.get("plan"),
        "account_key": raw_reading.get("account_key"),
        "limit_reached": raw_reading.get("limit_reached"),
    }
    rows = []
    for window in raw_reading.get("windows") or []:
        if not isinstance(window, dict):
            continue
        percent = _num(window.get("percent"))
        unit = "percent"
        used = percent
        limit_value = 100.0 if percent is not None else None
        remaining = round(100 - percent, 2) if percent is not None else None
        raw = dict(base_raw)
        raw["row_kind"] = "window"
        raw["window"] = window
        rows.append(_row(provider="chatgpt", account=account, window=_chatgpt_window_id(window),
                         unit=unit, used=used, limit_value=limit_value, remaining=remaining,
                         used_percent=percent, resets_at=_epoch(window.get("resets_at")),
                         observed_at=observed_at, age_seconds=age, status=status,
                         source=source, sampled_at=row_sampled_at, raw=raw))
    return rows


def _rows_from_legacy_claude(payload: dict, source: str, sampled_at: float | None = None) -> list[dict]:
    raw_reading = payload.get("claude")
    if not isinstance(raw_reading, dict):
        raw_reading = payload if isinstance(payload.get("windows"), list) else {}
    if not raw_reading:
        return []
    account_obj = raw_reading.get("account") if isinstance(raw_reading.get("account"), dict) else {}
    account = str(account_obj.get("label") or payload.get("account_requested") or "default")
    observed_at = _epoch(raw_reading.get("observed_at"))
    age = _num(raw_reading.get("age_seconds"))
    status = _status_of(raw_reading)
    row_sampled_at = sampled_at if sampled_at is not None else observed_at
    base_raw = {
        "reading_source": raw_reading.get("source"),
        "account": account_obj or {"label": account},
        "account_binding": "label from the receipt's account stamp or account_requested; not a credential identity",
        "observed_at": observed_at,
        "age_seconds": age,
        "status": status,
        "plan": raw_reading.get("plan"),
    }
    rows = []
    for window in raw_reading.get("windows") or []:
        if not isinstance(window, dict):
            continue
        percent = _num(window.get("percent"))
        used = percent
        limit_value = 100.0 if percent is not None else None
        remaining = round(100 - percent, 2) if percent is not None else None
        raw = dict(base_raw)
        raw["row_kind"] = "window"
        raw["window"] = window
        rows.append(_row(provider="claude", account=account, window=_claude_window_id(window),
                         unit="percent", used=used, limit_value=limit_value, remaining=remaining,
                         used_percent=percent, resets_at=_epoch(window.get("resets_at")),
                         observed_at=observed_at, age_seconds=age, status=status,
                         source=source, sampled_at=row_sampled_at, raw=raw))
    return rows


def _rows_from_payload(payload: Any, source: str, sampled_at: float | None = None) -> list[dict]:
    if isinstance(payload, list):
        rows: list[dict] = []
        for item in payload:
            rows.extend(_rows_from_payload(item, source, sampled_at))
        return rows
    if not isinstance(payload, dict):
        return []
    subscriptions = payload.get("subscriptions")
    if isinstance(subscriptions, dict):
        accounts = subscriptions.get("accounts")
        if isinstance(accounts, list):
            rows = []
            for reading in accounts:
                rows.extend(_rows_from_reading(reading, source, sampled_at))
            return rows
    accounts = payload.get("accounts")
    if isinstance(accounts, list) and isinstance(payload.get("providers"), list):
        rows = []
        for reading in accounts:
            rows.extend(_rows_from_reading(reading, source, sampled_at))
        return rows
    if isinstance(payload.get("subscription"), dict):
        return _rows_from_reading(payload["subscription"], source, sampled_at)
    if str(payload.get("provider") or "") == "chatgpt" and isinstance(payload.get("chatgpt"), dict):
        return _rows_from_legacy_chatgpt(payload, source, sampled_at)
    if str(payload.get("provider") or "") == "claude" and isinstance(payload.get("claude"), dict):
        return _rows_from_legacy_claude(payload, source, sampled_at)
    if payload.get("provider") and (isinstance(payload.get("windows"), list)
                                    or isinstance(payload.get("balances"), list)):
        return _rows_from_reading(payload, source, sampled_at)
    return []


def _rows_from_manual(point: dict) -> list[dict]:
    unit = str(point.get("unit") or "percent")
    used = _num(point.get("used"))
    limit_value = _num(point.get("limit_value"))
    remaining = _num(point.get("remaining"))
    percent = _num(point.get("used_percent"))
    if unit == "percent":
        if limit_value is None and used is not None:
            limit_value = 100.0
        if percent is None and used is not None and 0 <= used <= 100:
            percent = used
        if remaining is None and used is not None and 0 <= used <= 100:
            remaining = round(100 - used, 2)
    elif percent is None and used is not None and limit_value is not None and limit_value > 0:
        percent = round(used / limit_value * 100, 2)
    if unit != "percent" and remaining is None and used is not None and limit_value is not None:
        remaining = round(limit_value - used, 6)
    window = str(point["window"])
    observed_at = _epoch(point.get("observed_at"))
    raw = {
        "row_kind": point.get("row_kind", "window"),
        "reading_source": point.get("source"),
        "account": {"label": point["account"]},
        "account_binding": "label only: the source states the account label, not a credential identity",
        "clock": {
            "stated": point.get("observed_at"),
            "precision_seconds": point.get("precision", 60),
            "note": point.get("clock_note") or "stated or approximate source clock",
        },
        "observed_at": observed_at,
        "status": "manual",
        "note": point.get("note"),
        "reset_note": point.get("reset_note"),
        "window": {
            "id": window,
            "unit": unit,
            "used": used,
            "limit": limit_value,
            "remaining": remaining,
            "percent_used": percent,
            "resets_at": _epoch(point.get("resets_at")),
        },
    }
    return [_row(provider=point["provider"], account=point["account"], window=window,
                 unit=unit, used=used, limit_value=limit_value, remaining=remaining,
                 used_percent=percent, resets_at=_epoch(point.get("resets_at")),
                 observed_at=observed_at, age_seconds=0.0, status="manual",
                 source=point["source"], sampled_at=observed_at, raw=raw)]


def _rows_from_calibration(points: list, source: str) -> list[dict]:
    rows = []
    for index, entry in enumerate(points, 1):
        if isinstance(entry, dict):
            stated, percent = entry.get("observed_at"), _num(entry.get("percent"))
            label = str(entry.get("label") or "")
            raw_prec = _num(entry.get("precision"))
            precision = int(raw_prec) if raw_prec is not None else 60
            synthetic_reset = bool(entry.get("synthetic_reset"))
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            stated, percent = entry[0], _num(entry[1])
            label = str(entry[2]) if len(entry) > 2 else ""
            raw_prec = _num(entry[3]) if len(entry) > 3 else None
            precision = int(raw_prec) if raw_prec is not None else 60
            synthetic_reset = bool(entry[4]) if len(entry) > 4 else False
        else:
            continue
        if percent is None:
            continue
        note = ("Synthetic zero at the approximate weekly reset; not an observed meter reading."
                if synthetic_reset and percent == 0 else "ChatGPT personal weekly point, " + label + ".")
        observed_at = _epoch(stated)
        point = dict(provider="chatgpt", account="personal", window="weekly", unit="percent",
                     used=percent, resets_at=CHATGPT_PERSONAL_OLD_RESET, observed_at=stated,
                     source=source, precision=precision, note=note,
                     reset_note="2026-11-06 weekly segment, reset 2026-11-13 04:11:07 EST.")
        row = _rows_from_manual(point)[0]
        row["raw"]["calibration_point"] = index
        rows.append(row)
    return rows


def _pick_cache_reading(wrapper: dict) -> tuple[dict | None, str | None]:
    if isinstance(wrapper.get("windows"), list) or isinstance(wrapper.get("balances"), list):
        return wrapper, "top"
    candidates = []
    for key in ("latest", "last_good"):
        value = wrapper.get(key)
        if isinstance(value, dict):
            candidates.append((key, value))
    for key, value in candidates:
        if value.get("windows") or value.get("balances"):
            return value, key
    return (candidates[0][1], candidates[0][0]) if candidates else (None, None)


def _chatgpt_cache_labels() -> dict[str, str]:
    data = _load_json(CHATGPT_ACCOUNTS_FILE)
    if not isinstance(data, dict):
        return {}
    labels = {}
    for label in data:
        if isinstance(label, str):
            labels[hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]] = label
    return labels


def _cache_points() -> tuple[list[dict], list[dict]]:
    entries: list[dict] = []
    skipped: list[dict] = []
    claude_dir = STATE_DIR / "claude-usage"
    if claude_dir.is_dir():
        for path in sorted(claude_dir.glob("*.json")):
            wrapper = _load_json(path)
            if not isinstance(wrapper, dict):
                skipped.append({"path": path.name, "reason": "unreadable cache"})
                continue
            reading, key = _pick_cache_reading(wrapper)
            if reading is None:
                skipped.append({"path": path.name, "reason": "no usable reading"})
                continue
            account_obj = reading.get("account") if isinstance(reading.get("account"), dict) else {}
            entries.append({
                "reading": reading,
                "source": "cache:claude:" + str(account_obj.get("label") or path.stem[:8]),
                "account": account_obj.get("label"),
                "provider": "claude",
                "window_map": _claude_window_id,
                "binding": "enrolled Claude login; label and identity from the cache's account stamp",
                "extra": {"cache_file": path.name, "cache_key": key,
                          "cache_account_epoch": account_obj.get("epoch"),
                          "cache_account_identity": account_obj.get("identity")},
            })
    labels = _chatgpt_cache_labels()
    for path in sorted(STATE_DIR.glob("chatgpt-usage-*.json")):
        if path.stem == "chatgpt-usage":
            skipped.append({"path": path.name,
                            "reason": "legacy unlabelled cache; the per-account caches carry the current bindings"})
            continue
        reading = _load_json(path)
        if not isinstance(reading, dict):
            skipped.append({"path": path.name, "reason": "unreadable cache"})
            continue
        digest = path.stem[len("chatgpt-usage-"):]
        label = labels.get(digest)
        entries.append({
            "reading": reading,
            "source": "cache:chatgpt:" + (label or digest[:8]),
            "account": label,
            "provider": "chatgpt",
            "window_map": _chatgpt_window_id,
            "binding": ("label from the configured chatgpt-accounts registry, whose filename is "
                        "sha256(label)[:16]; native identity is the account_key hash, not a "
                        "cryptographic provider check"),
            "extra": {"cache_file": path.name, "cache_key": "top",
                      "account_key": reading.get("account_key"),
                      "cache_tag": reading.get("cache_tag")},
        })
    api_dir = STATE_DIR / "api-key-usage"
    for provider in ("zai", "kimi", "grok", "openrouter"):
        for path in sorted(api_dir.glob(provider + "-usage-*.json")):
            wrapper = _load_json(path)
            if not isinstance(wrapper, dict):
                skipped.append({"path": path.name, "reason": "unreadable cache"})
                continue
            reading, key = _pick_cache_reading(wrapper)
            if reading is None:
                skipped.append({"path": path.name, "reason": "no usable reading"})
                continue
            account_obj = reading.get("account") if isinstance(reading.get("account"), dict) else {}
            entries.append({
                "reading": reading,
                "source": "cache:" + provider + ":" + str(account_obj.get("label") or "main"),
                "account": account_obj.get("label"),
                "provider": provider,
                "window_map": None,
                "binding": "OpenCode saved credential; label from the normalized reading",
                "extra": {"cache_file": path.name, "cache_key": key,
                          "identity": wrapper.get("identity")},
            })
    return entries, skipped


def _telemetry_dir() -> Path | None:
    for candidate in TELEMETRY_CANDIDATES:
        if candidate is not None and candidate.is_dir():
            return candidate
    return None


def _persist(conn: sqlite3.Connection, rows: list[dict], default_sampled_at: float | None = None) -> dict:
    inserted = repeated = samples = 0
    providers: dict[str, int] = {}
    sources: dict[str, int] = {}
    accounts: set[str] = set()
    now = time.time()
    # A pre-v6 store (never migrated) keeps the original 16 columns; a v6 store also takes the typed reading.
    have = {r[1] for r in conn.execute("PRAGMA table_info(quota_readings)")}
    typed = tuple(name for name in ("meter_kind", "window_kind", "parent_window", "rollup_kind",
                                    "window_scope_model", "budget_period_kind") if name in have)
    base_columns = ("id", "sampled_at", "observed_at", "provider", "account", "window", "unit", "used",
                    "limit_value", "remaining", "used_percent", "resets_at", "age_seconds", "status",
                    "source", "raw")
    columns = base_columns + typed
    insert_sql = (f"INSERT OR IGNORE INTO quota_readings ({', '.join(columns)}) "
                  f"VALUES ({', '.join('?' for _ in columns)})")
    for row in rows:
        provider = str(row.get("provider") or "unknown")
        account = str(row.get("account") or "unknown")
        window = str(row.get("window") or "window")
        observed_at = _num(row.get("observed_at"))
        sampled_at = _num(row.get("sampled_at"))
        if sampled_at is None:
            sampled_at = default_sampled_at
        if sampled_at is None:
            sampled_at = observed_at
        if sampled_at is None:
            sampled_at = now
        unit = str(row.get("unit") or "")
        used = _num(row.get("used"))
        limit_value = _num(row.get("limit_value"))
        remaining = _num(row.get("remaining"))
        used_percent = _num(row.get("used_percent"))
        resets_at = _num(row.get("resets_at"))
        status = str(row.get("status") or "")
        source = str(row.get("source") or "")
        content = {"unit": unit, "used": used, "limit": limit_value, "remaining": remaining,
                   "used_percent": used_percent, "resets_at": resets_at}
        raw = row.get("raw") or {}
        if provider == "claude" and (raw.get("account") or {}).get("binding") == "annual OAuth (exact generation revision)":
            content["credential_binding"] = raw.get("credential_binding")
        reading_id = _reading_id(provider, account, window, observed_at, content)
        values = (reading_id, sampled_at, observed_at, provider, account, window, unit, used,
                  limit_value, remaining, used_percent, resets_at, _num(row.get("age_seconds")),
                  status, source, _dump(row.get("raw") or {}))
        cursor = conn.execute(insert_sql, values + tuple(row.get(name) for name in typed))
        if cursor.rowcount:
            inserted += 1
        else:
            repeated += 1
        sample_cursor = conn.execute(
            "INSERT OR IGNORE INTO quota_samples (reading_id, sampled_at, source) VALUES (?, ?, ?)",
            (reading_id, sampled_at, source),
        )
        if sample_cursor.rowcount:
            samples += 1
        providers[provider] = providers.get(provider, 0) + 1
        sources[source] = sources.get(source, 0) + 1
        accounts.add(provider + ":" + account)
    return {"rows": len(rows), "inserted": inserted, "repeated": repeated,
            "samples": samples, "providers": providers, "sources": sources,
            "accounts": sorted(accounts)}


def _parse_json_stdout(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        raise ValueError("empty output")
    try:
        return json.loads(text)
    except ValueError:
        start = text.find("{")
        if start < 0:
            raise
        return json.JSONDecoder().raw_decode(text[start:])[0]


def _subscription_readings(payload: Any) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    for key in ("subscriptions",):
        wrapper = payload.get(key)
        if isinstance(wrapper, dict) and isinstance(wrapper.get("accounts"), list):
            return [reading for reading in wrapper["accounts"] if isinstance(reading, dict)]
    if isinstance(payload.get("accounts"), list) and isinstance(payload.get("providers"), list):
        return [reading for reading in payload["accounts"] if isinstance(reading, dict)]
    if isinstance(payload.get("subscription"), dict):
        return [payload["subscription"]]
    if payload.get("provider") and isinstance(payload.get("windows"), list):
        return [payload]
    return []


# @beacon[
#   id=usage-db@sample,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,opc-pool-choice,
#   kind=ast,
#   comment=One quota reading (every 5 minutes from the usage timer): runs oc.sh usage --json and stores each subscription window's normalized reading in the ledger, keeping the ledger's source clock apart from the sample time; it never invents a reading.,
# ]
def sample(db: Any, source: str = "oc.sh usage --json", *, launcher: Any = None,
           timeout: float = 180.0) -> dict:
    """Take one live quota reading through the launcher and persist it.

    The launcher owns every provider reader, cache and credential; this function
    only parses the normalized ``subscriptions`` envelope and stores it, including
    explicitly estimated ledger windows with their original data clock. It
    never prints, never switches an account and never renews a login itself. A
    provider failure is kept as that reading's ``status``; a launcher failure is
    returned as ``ok: False`` with the error, and nothing is written.
    """
    sampled_at = time.time()
    launcher_path = Path(launcher).expanduser() if launcher is not None else OC_SH
    if not launcher_path.is_file():
        return {"ok": False, "source": source, "sampled_at": sampled_at,
                "error": "launcher not found: " + str(launcher_path)}
    try:
        completed = subprocess.run(
            ["bash", str(launcher_path), "usage", "--json"],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "source": source, "sampled_at": sampled_at,
                "error": "launcher timed out after " + str(timeout) + " seconds"}
    except OSError as error:
        return {"ok": False, "source": source, "sampled_at": sampled_at,
                "error": "launcher failed to start (" + type(error).__name__ + ")"}
    sampled_at = time.time()
    try:
        payload = _parse_json_stdout(completed.stdout)
    except ValueError:
        return {"ok": False, "source": source, "sampled_at": sampled_at,
                "returncode": completed.returncode,
                "error": "launcher output was not JSON",
                "stdout_head": completed.stdout.strip()[:200],
                "stderr_tail": completed.stderr.strip()[-2000:]}
    readings = _subscription_readings(payload)
    if not readings:
        return {"ok": False, "source": source, "sampled_at": sampled_at,
                "returncode": completed.returncode,
                "error": "payload carried no subscriptions readings",
                "stderr_tail": completed.stderr.strip()[-2000:]}
    rows: list[dict] = []
    for reading in readings:
        rows.extend(_rows_from_reading(reading, source, sampled_at))
    conn, owns = _connect(db)
    try:
        _ensure_schema(conn)
        stats = _persist(conn, rows, sampled_at)
        conn.commit()
    finally:
        if owns:
            conn.close()
    result = {"ok": True, "source": source, "sampled_at": sampled_at,
              "returncode": completed.returncode, "readings": len(readings)}
    result.update(stats)
    if completed.returncode:
        result["stderr_tail"] = completed.stderr.strip()[-2000:]
    return result


# @beacon[
#   id=usage-db@import_history,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Load the latest quota caches, the earlier meter receipts and calibration points and the explicit Workflowy manual series, keeping each row's source, clock note and account binding.,
# ]
def import_history(db: Any) -> dict:
    """Load every historical quota point this module knows how to source."""
    rows: list[dict] = []
    skipped: list[dict] = []
    cache_entries, cache_skipped = _cache_points()
    skipped.extend(cache_skipped)
    for entry in cache_entries:
        reading = entry["reading"]
        observed_at = _epoch(reading.get("observed_at"))
        rows.extend(_rows_from_reading(reading, entry["source"], observed_at,
                                      account_override=entry["account"],
                                      binding=entry["binding"],
                                      extra_raw=entry["extra"],
                                      provider_override=entry.get("provider"),
                                      window_id=entry.get("window_map")))
    telemetry = _telemetry_dir()
    if telemetry is None:
        skipped.append({"path": "conductor-telemetry", "reason": "not found; receipts and calibration not loaded"})
    else:
        for name in RECEIPT_FILES:
            path = telemetry / "receipts" / name
            payload = _load_json(path)
            if payload is None:
                skipped.append({"path": name, "reason": "missing or unreadable receipt"})
                continue
            rows.extend(_rows_from_payload(payload, "receipt:" + name))
        calibration = _load_json(telemetry / "meter-calibration.json")
        if isinstance(calibration, dict) and isinstance(calibration.get("points"), list):
            rows.extend(_rows_from_calibration(calibration["points"],
                                               "receipt:meter-calibration.json"))
        else:
            skipped.append({"path": "meter-calibration.json",
                            "reason": "missing; using the module's WOQB45 fallback points"})
            rows.extend(_rows_from_calibration(list(WOQB45_POINTS),
                                               "Workflowy [ap:WOQB45] Known (fallback list)"))
    for point in MANUAL_POINTS:
        rows.extend(_rows_from_manual(point))
    conn, owns = _connect(db)
    try:
        _ensure_schema(conn)
        stats = _persist(conn, rows)
        conn.commit()
    finally:
        if owns:
            conn.close()
    result = {"ok": True, "telemetry_dir": str(telemetry) if telemetry is not None else None}
    result.update(stats)
    result["skipped"] = skipped
    return result


# @beacon[
#   id=usage-db@import_reading,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Persist an externally supplied usage payload in any supported envelope including explicitly estimated ledger snapshots and return the number of new quota reading rows.,
# ]
def import_reading(db: Any, payload: Any, source: str, sampled_at: Any = None) -> int:
    """Persist supplied meter or estimated ledger windows; return new reading rows."""
    default_sampled_at = _epoch(sampled_at)
    rows = _rows_from_payload(payload, source, default_sampled_at)
    conn, owns = _connect(db)
    try:
        _ensure_schema(conn)
        stats = _persist(conn, rows, default_sampled_at)
        conn.commit()
    finally:
        if owns:
            conn.close()
    return int(stats["inserted"])


# =============================================================================
# PACE · each window's line, burn, projection and state, and each reading's
# peak clock, computed from the quota_readings series (one reading of every
# meter every 5 minutes). The seat allocator's pacing arithmetic (design
# [ap:A0F8WX] §3, §6): burn over the last 1, 6 and 24 hours, reset-aware;
# the pace that lands the window on the aim; where each burn lands at the
# reset; cold / on_line / hot / dry. Additive only: every field becomes None
# when the database is missing, and a reading never fails for lack of pace.
# =============================================================================

PACE_AIM_DEFAULT = 100.0 * load_provider_data()["defaults"]["landing_aim"]  # the shared aim, in percent
PACE_ENV = "OC_USAGE_PACE"              # set to 0 to keep readings free of pace and peak fields
PACE_SERIES_DAYS = 40                   # how far back a window's series is read
BURN_LOOKBACKS = (("h1", 3600), ("h6", 21600), ("h24", 86400))
BALANCE_LOOKBACKS = (("d1", 86400), ("d7", 604800))
# Meters that go stale while their pool sits idle (Grok's token expires): the
# estimate from our own calls since the last good reading, at the meter's
# tokens per percent point.
STALE_METERS = {"grok": {"calls_provider": "xai", "tokens_per_point": 15_600_000}}
STATE_COLD_BELOW = 70.0                 # projection under this: cold
STATE_DRY_AT = 95.0                     # percent at or over this: dry
STATE_HOT_OVER = 95.0                   # projection over this: hot


def default_db() -> Path:
    """The usage database behind pace: OC_USAGE_DB, else the state dir's usage.sqlite."""
    return Path(os.environ.get("OC_USAGE_DB") or (STATE_DIR / "usage.sqlite")).expanduser()


def _until_clause(column: str, until: float | None, *, inclusive: bool = True) -> tuple[str, tuple]:
    """A replay's upper bound (`oc.sh posture --at`): nothing after ``until`` is read. None adds
    nothing, so the default query is byte-identical to the unbounded one."""
    if until is None:
        return "", ()
    return f" AND {column}{'<=' if inclusive else '<'}?", (float(until),)


# Remember exact SQL rows per connection identity and PRAGMA data_version.
# A strong reference prevents id reuse; only two caller-owned connections stay.
# Connections that have written bypass the memo: own commits do not advance
# data_version, and total_changes cannot distinguish tentative rows from rollback.
# Self-opened one-shot connections also bypass it, so usage refreshes cannot evict
# the Tokens worker. Entries are unbounded above: since/until are bisect filters,
# and only a lower since or a changed database requires another series read.
# No file, table, writer or timer is introduced.

_MEMO_CONNECTIONS = 2          # newest N connections kept; one pane worker uses one
_MEMOS: "OrderedDict[int, _SeriesMemo]" = OrderedDict()
_MEMO_LOCK = threading.Lock()


class _SeriesEntry:
    """One read's remembered rows and the floor it was read from."""

    __slots__ = ("floor", "rows", "times", "tail")

    def __init__(self, floor: float, rows: list[tuple]) -> None:
        self.floor, self.rows = floor, rows
        self.times = [row[0] for row in rows]   # the same float objects, for bisect
        self.tail: int | None = None            # start of the last period, once found


class _SeriesMemo:
    """One connection's memo: the generation it stands for and its entries by exact key."""

    __slots__ = ("conn", "pid", "generation", "entries")

    def __init__(self, conn: sqlite3.Connection, generation: tuple[int, int]) -> None:
        self.conn, self.pid, self.generation, self.entries = conn, os.getpid(), generation, {}


def _generation(conn: sqlite3.Connection) -> tuple[int, int] | None:
    """(this connection's writes, other connections' commits); None when it cannot be read."""
    try:
        return conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0]
    except (sqlite3.Error, AttributeError):
        return None


def _memo_snapshot(conn: sqlite3.Connection, key: tuple) -> tuple[_SeriesMemo | None, tuple | None, _SeriesEntry | None]:
    """(the memo, its generation, the entry for ``key``) under the one lock, refreshed or emptied on a change.

    None for the memo when the connection cannot be watched or has ever written:
    an own write advances total_changes only, and a rollback reverts the rows
    without changing it or data_version, so no generation can tell the two
    apart exactly — a writer's reads must stay SQL."""
    generation = _generation(conn)
    if generation is None or generation[0]:
        with _MEMO_LOCK:
            _MEMOS.pop(id(conn), None)
        return None, None, None
    with _MEMO_LOCK:
        memo = _MEMOS.get(id(conn))
        if memo is None or memo.conn is not conn or memo.pid != os.getpid():
            memo = _SeriesMemo(conn, generation)
            _MEMOS[id(conn)] = memo
        _MEMOS.move_to_end(id(conn))
        while len(_MEMOS) > _MEMO_CONNECTIONS:
            _MEMOS.popitem(last=False)
        if memo.generation != generation:
            memo.generation, memo.entries = generation, {}
        return memo, generation, memo.entries.get(key)


def _read_series(conn: sqlite3.Connection, kind: str, provider: str, account: str,
                 window: str, floor: float) -> list[tuple]:
    """Read one window's series, unbounded above, with the exact SQL the memo must reproduce."""
    if kind == "balance":
        rows = conn.execute(
            "SELECT observed_at, remaining FROM quota_readings "
            "WHERE provider=? AND account=? AND window=? AND remaining IS NOT NULL "
            "AND observed_at IS NOT NULL AND observed_at>=? ORDER BY observed_at",
            (provider, account, window, floor)).fetchall()
        return [(float(row[0]), float(row[1])) for row in rows]
    rows = conn.execute(
        "SELECT observed_at, used_percent, resets_at FROM quota_readings "
        "WHERE provider=? AND account=? AND window=? AND used_percent IS NOT NULL "
        "AND observed_at IS NOT NULL AND observed_at>=? ORDER BY observed_at",
        (provider, account, window, floor)).fetchall()
    return [(float(row[0]), float(row[1]), _num(row[2])) for row in rows]


# @beacon[
#   id=usage-db@_series_entry,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The process-local series memo: one exact unbounded-above query's rows remembered per connection identity and data_version, reused when the remembered floor covers a caller's since and sliced for since/until by the same float comparisons, so sliding now, historical until and other connections' inserts, updates and deletes read exactly as fresh SQL; writers and self-opened connections are never memoized.,
# ]
def _series_entry(conn: sqlite3.Connection, kind: str, provider: str, account: str,
                  window: str, since: float, until: float | None, *, memo: bool = True) -> _SeriesEntry:
    """One series read, remembered per connection identity and content generation."""
    if not memo or since != since or (until is not None and until != until):
        # NaN binds as SQL NULL in a comparison (no rows). ±inf are real numeric
        # bounds: a -inf floor reads and remembers every row, and the bisect
        # filters below keep >= -inf (all), >= +inf (none), <= +inf (all) and
        # <= -inf (none) exactly as SQL compares them.
        return _SeriesEntry(since, _read_series(conn, kind, provider, account, window, since))
    key = (kind, provider, account, window)
    memo_state, generation, old = _memo_snapshot(conn, key)
    if old is not None and old.floor <= since:
        return old
    floor = since if old is None else min(old.floor, since)
    rows = _read_series(conn, kind, provider, account, window, floor)
    entry = _SeriesEntry(floor, rows)
    if memo_state is not None and _generation(conn) == generation:
        with _MEMO_LOCK:
            if memo_state.conn is conn and memo_state.generation == generation:
                memo_state.entries[key] = entry
    return entry


def _window(entry: _SeriesEntry, since: float, until: float | None) -> list[tuple]:
    """The entry's rows at or after ``since`` and, when ``until`` is given, at or before it."""
    if since != since or (until is not None and until != until):
        return []                                # NaN binds as SQL NULL: no rows (±inf are bounds)
    lo = bisect_left(entry.times, since)
    hi = len(entry.rows) if until is None else bisect_right(entry.times, until, lo)
    return entry.rows[lo:hi] if lo < hi else []


def _series_points(conn: sqlite3.Connection, provider: str, account: str, window: str,
                   since: float, until: float | None = None, *, memo: bool = True,
                   ) -> list[tuple[float, float, float | None]]:
    """One window's (observed_at, percent, resets_at) series, oldest first; ``until`` cuts a replay.

    Served from the connection's series memo; the rows and their order are the
    query's own (see ``_series_entry``)."""
    entry = _series_entry(conn, "percent", provider, account, window, since, until, memo=memo)
    return _window(entry, since, until)


def _balance_points(conn: sqlite3.Connection, provider: str, account: str, balance_id: str,
                    since: float, until: float | None = None, *, memo: bool = True,
                    ) -> list[tuple[float, float]]:
    """One balance's (observed_at, remaining) series, oldest first; ``until`` cuts a replay.

    Served from the connection's series memo (see ``_series_entry``)."""
    window = "balance:" + balance_id
    entry = _series_entry(conn, "balance", provider, account, window, since, until, memo=memo)
    return _window(entry, since, until)


WOBBLE_TOLERANCE_POINTS = 5.0  # minor downward reconciliation inside one unchanged billing period


def _reset_moved(later: float | None, earlier: float | None) -> bool:
    return (later is not None and earlier is not None and abs(later - earlier) > 21600)


def _splits(earlier: tuple[float, float, float | None], later: tuple[float, float, float | None]) -> bool:
    """Whether ``later`` starts a new period after ``earlier`` under the meter segmentation rules."""
    expired = earlier[2] is not None and later[0] > earlier[2]
    moved = _reset_moved(later[2], earlier[2])
    same_anchor = earlier[2] is not None and later[2] is not None and not expired and not moved
    dropped = (earlier[1] - later[1] >= WOBBLE_TOLERANCE_POINTS) if same_anchor else (later[1] < earlier[1])
    return dropped or expired or moved


def _segments(points: list[tuple[float, float, float | None]]) -> list[list[tuple[float, float, float | None]]]:
    """Split a meter series into periods: a falling reading, a reset anchor that moves by more than
    six hours (a banked reset, or a provider correcting its anchor — sub-second jitter is drift,
    not a new period), or a reset that passed before the reading starts a new period. A rolling
    window's anchor drifts by minutes inside one period, which is not a new period. When both
    points share an unchanged, unexpired reset anchor, a minor downward wobble under
    WOBBLE_TOLERANCE_POINTS stays in the same period so server-side reconciliation does not wipe burns."""
    segments: list[list[tuple[float, float, float | None]]] = []
    for point in points:
        if segments and _splits(segments[-1][-1], point):
            segments.append([])
        elif not segments:
            segments.append([])
        segments[-1].append(point)
    return segments


def _last_segment(entry: _SeriesEntry, since: float, until: float | None, splits) -> list[tuple]:
    """The last period of the entry's rows between ``since`` and ``until``, as a fresh list.

    A boundary is a property of the adjacent pair before it, so filtering the
    remembered rows to a higher ``since`` or a lower ``until`` keeps every later
    boundary: the last period of the filtered rows is the tail of the remembered
    last period, cut at ``since``. The last period's start is remembered on the
    entry, and any cut at or after it is that period (O(1)); only a cut before
    it scans back, once per such call."""
    if since != since or (until is not None and until != until):
        return []                                # NaN binds as SQL NULL: no rows (±inf are bounds)
    times = entry.times
    hi = len(times) if until is None else bisect_right(times, until)
    if not hi:
        return []
    if entry.tail is None:
        start = len(times) - 1
        while start and not splits(entry.rows[start - 1], entry.rows[start]):
            start -= 1
        entry.tail = start
    if hi - 1 >= entry.tail:
        start = entry.tail
    else:
        start = hi - 1
        while start and not splits(entry.rows[start - 1], entry.rows[start]):
            start -= 1
    lo = bisect_left(times, since, 0, hi)
    if start < lo:
        start = lo
    return entry.rows[start:hi] if start < hi else []


def _series_last_segment(conn: sqlite3.Connection, provider: str, account: str, window: str,
                         since: float, until: float | None = None, *, memo: bool = True) -> list[tuple]:
    """One window's live period (the newest one at ``until``), without the rows before it."""
    entry = _series_entry(conn, "percent", provider, account, window, since, until, memo=memo)
    return _last_segment(entry, since, until, _splits)


def _append_point(segment: list[tuple], point: tuple) -> list[tuple]:
    """``segment`` plus one later point, split off when that point starts a new period."""
    if segment and _splits(segment[-1], point):
        return [point]
    return segment + [point]


def _burns(segment: list[tuple[float, float, float | None]], now: float | None = None,
           lookbacks=BURN_LOOKBACKS, *, unit_scale: float = 1.0) -> dict[str, dict[str, float] | None]:
    """Movement per hour over each lookback, scaled to native units before rounding. The baseline
    is the last reading at or before ``now - lookback``; a period younger than the lookback measures
    over the whole period. Stored percentages use ``limit / 100`` native units per point; percent
    meters and callers measuring points keep the default scale of one."""
    t_now, pct_now = segment[-1][0], segment[-1][1]
    wall_now = t_now if now is None else now
    result: dict[str, dict[str, float] | None] = {}
    for key, seconds in lookbacks:
        boundary = wall_now - seconds
        baseline = None
        for point in segment:
            if point[0] <= boundary:
                baseline = point
            else:
                break
        if baseline is None:
            baseline = segment[0]
        hours = (t_now - baseline[0]) / 3600.0
        result[key] = (None if hours <= 0 else
                       {"rate": round(max(0.0, pct_now - baseline[1]) * unit_scale / hours, 3),
                         "measured_over_hours": round(hours, 2)})
    return result


# @beacon[
#   id=usage-db@_pace_from_segment,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Converts stored percentage movement to native burn before rounding (clamping minor in-period downward wobble to zero burn) and shares that unit with the line and percent landing; lookbacks and state rules stay unchanged.,
# ]
def _pace_from_segment(segment, *, now: float, resets_at: float | None, percent_now: float,
                       limit_value: float | None, aim: float, estimated: bool = False) -> dict:
    """One period's native-unit burn and line, percent projections and unchanged state rules.

    The series is always in percentage points, including credit meters. Convert
    its movement once, before rate rounding; the projection converts native burn
    back to percent. A missing limit retains point burn and unknown projections.
    """
    unit_scale = limit_value / 100.0 if limit_value is not None and limit_value > 0 else 1.0
    burns = _burns(segment, now=now, unit_scale=unit_scale)
    hours_left = round((resets_at - now) / 3600.0, 2) if resets_at is not None and resets_at > now else None
    line = None
    if hours_left and limit_value and limit_value > 0:
        left = aim / 100.0 * limit_value - percent_now / 100.0 * limit_value
        line = round(left / hours_left, 3)
    projections: dict[str, float | None] = {}
    for key, burn in burns.items():
        projections[key] = (None if not burn or not hours_left or not limit_value else
                            round(percent_now + burn["rate"] / limit_value * 100.0 * hours_left, 1))
    state = None
    if percent_now is not None:
        if percent_now >= STATE_DRY_AT:
            state = "dry"
        else:
            trend = projections["h24"]
            first = burns.get("h1")
            if ((trend is not None and trend > STATE_HOT_OVER) or
                    (line is not None and line > 0 and first is not None and first["rate"] > 2 * line)):
                state = "hot"
            elif trend is not None:
                state = "on_line" if trend >= STATE_COLD_BELOW else "cold"
    return {"burn_per_hour": burns, "hours_left": hours_left, "line_per_hour": line,
            "projected_percent_at_reset": projections, "state": state, "estimated": bool(estimated)}


def _balance_splits(earlier: tuple[float, float], later: tuple[float, float]) -> bool:
    """Whether ``later`` starts a new balance period: a rise is a top-up."""
    return later[1] > earlier[1]


def _balance_segments(points: list[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    """Split a balance series into periods; a rise (a top-up) starts a new period."""
    segments: list[list[tuple[float, float]]] = []
    for point in points:
        if segments and _balance_splits(segments[-1][-1], point):
            segments.append([])
        elif not segments:
            segments.append([])
        segments[-1].append(point)
    return segments


def _balance_rates(segment: list[tuple[float, float]], now: float) -> dict:
    """Dollars a day over the last 1 and 7 days from one balance period; positive is spending,
    negative a net top-up."""
    t_now, remaining_now = segment[-1]
    rates: dict[str, dict[str, float] | None] = {}
    for key, seconds in BALANCE_LOOKBACKS:
        boundary = now - seconds
        baseline = None
        for point in segment:
            if point[0] <= boundary:
                baseline = point
            else:
                break
        if baseline is None:
            baseline = segment[0]
        days = (t_now - baseline[0]) / 86400.0
        rates[key] = (None if days <= 0 else
                      {"rate": round((baseline[1] - remaining_now) / days, 2),
                       "measured_over_hours": round(days * 24.0, 2)})
    return {"burn_per_day": rates, "estimated": False}


def _stored_typing(conn: sqlite3.Connection, provider: str, account: str, window: str,
                   since: float, cut: str, cut_args: tuple) -> dict:
    """A row group's typed reading from its newest stored raw envelope through the store's one classifier (the
    fallback for a row written before the typed columns, or by a fixture that bypasses _persist)."""
    row = conn.execute(
        "SELECT raw FROM quota_readings WHERE provider=? AND account=? AND window=? AND observed_at>=?" + cut + " "
        "ORDER BY observed_at DESC LIMIT 1", (provider, account, window, since) + cut_args).fetchone()
    try:
        raw = json.loads(row[0] or "{}") if row is not None else {}
    except ValueError:
        raw = {}
    return classify_quota_window(provider, window, raw if isinstance(raw, dict) else {})


def _balance_last_segment(conn: sqlite3.Connection, provider: str, account: str, balance_id: str,
                          since: float, until: float | None = None, *, memo: bool = True,
                          ) -> list[tuple[float, float]]:
    """One balance's newest period at ``until``, without the rows before it."""
    window = "balance:" + balance_id
    entry = _series_entry(conn, "balance", provider, account, window, since, until, memo=memo)
    return _last_segment(entry, since, until, _balance_splits)


def _balance_pace(points: list[tuple[float, float]], now: float) -> dict | None:
    """Dollars a day over the last 1 and 7 days from a balance's remaining series; positive is
    spending, negative a net top-up, and a rise (a top-up) starts a new period."""
    if not points:
        return None
    return _balance_rates(_balance_segments(points)[-1], now)


def _estimated_series(conn: sqlite3.Connection, provider: str, account: str, window: str,
                      spec: dict, now: float, until: float | None = None) -> dict | None:
    """The last good reading plus our own calls since it: two synthetic points and the estimate.
    ``until`` (a replay) bounds both: the reading at or before it, the calls before it."""
    cut, cut_args = _until_clause("observed_at", until)
    row = conn.execute(
        "SELECT observed_at, used_percent, resets_at FROM quota_readings "
        "WHERE provider=? AND account=? AND window=? AND status='ok' AND used_percent IS NOT NULL "
        "AND observed_at IS NOT NULL" + cut + " ORDER BY observed_at DESC LIMIT 1",
        (provider, account, window) + cut_args).fetchone()
    if row is None or row[1] is None:
        return None
    started = float(row[0])
    spent, spent_args = _until_clause("timestamp", until, inclusive=False)
    from usage_db_store import totals_source
    source = totals_source(conn, ledger=True)
    tokens_sql = ("tokens" if source != "calls" else
                  "COALESCE(input_uncached,0)+COALESCE(cache_read,0)+COALESCE(cache_write,0)"
                  "+COALESCE(output,0)+COALESCE(reasoning,0)")
    tokens = conn.execute(
        f"SELECT SUM({tokens_sql}) FROM {source} WHERE provider=? AND timestamp>=?" + spent,
        (spec["calls_provider"], started) + spent_args).fetchone()[0]
    tokens = float(tokens or 0.0)
    estimated_percent = float(row[1]) + tokens / spec["tokens_per_point"]
    return {"percent": float(row[1]), "estimated_percent": estimated_percent,
            "resets_at": _num(row[2]),
            "points": [(started, float(row[1]), _num(row[2])), (now, estimated_percent, _num(row[2]))]}


def _window_pace(conn: sqlite3.Connection, provider: str, account: str, window: dict, *,
                 now: float, aim: float, status: str, observed_at: float | None, since: float,
                 memo: bool = True) -> dict | None:
    """One window's pace: the live series, or, for a stale meter with an estimate spec, the estimate."""
    window_id = str(window.get("id") or "window")
    percent_now = _num(window.get("percent_used"))
    resets_at = _epoch(window.get("resets_at"))
    limit_value = _num(window.get("limit"))
    if limit_value is None and str(window.get("unit") or "percent") == "percent":
        limit_value = 100.0
    segment = _series_last_segment(conn, provider, account, window_id, since, memo=memo)
    if percent_now is not None and observed_at is not None and (not segment or observed_at > segment[-1][0]):
        segment = _append_point(segment, (observed_at, percent_now, resets_at))
    stale_spec = STALE_METERS.get(provider) if status != "ok" else None
    if stale_spec is not None:
        estimate = _estimated_series(conn, provider, account, window_id, stale_spec, now)
        if estimate is not None:
            pace = _pace_from_segment(_segments(estimate["points"])[-1], now=now,
                                      resets_at=resets_at if resets_at is not None else estimate["resets_at"],
                                      percent_now=estimate["estimated_percent"], limit_value=limit_value,
                                      aim=aim, estimated=True)
            pace["estimated_percent_used"] = round(estimate["estimated_percent"], 2)
            return pace
    if not segment:
        return None
    return _pace_from_segment(segment, now=now,
                              resets_at=resets_at if resets_at is not None else segment[-1][2],
                              percent_now=segment[-1][1], limit_value=limit_value, aim=aim)


def peak_key(reading: dict) -> str | None:
    """The reading's key in the one peak-clock table: its provider, or a ledger account's OpenCode provider."""
    provider = str(reading.get("provider") or "")
    if provider in PEAK_CLOCKS:
        return provider
    if provider == "ledger":
        data = reading.get("provider_data") if isinstance(reading.get("provider_data"), dict) else {}
        for name in data.get("opencode_providers") or []:
            if str(name) in PEAK_CLOCKS:
                return str(name)
    return None


# @beacon[
#   id=usage-db@peak_for_reading,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Maps one reading to its pool's peak clock (zai's Singapore weekday table, a ledger account through its provider_data's opencode providers, both by peak_key) and returns {now, next_start, next_end, multiplier}, or None when the pool has no clock.,
# ]
def peak_for_reading(reading: dict, now: float | None = None) -> dict | None:
    """The reading's peak clock from the one table in usage_db_prices, or None when it has none."""
    key = peak_key(reading)
    return None if key is None else peak_clock(key, now)


# @beacon[
#   id=usage-db@attach_pace,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Attaches pacing from the full 40-day reading series retained inside the 45-day horizon, skipping live pace attachment for signed-out Neon accounts. Series come through the process-local memo only on a caller-supplied, never-written connection; stale token estimates use exact narrow retired witnesses through the totals seam; ledger and pooled Neon estimates remain marked.,
# ]
def attach_pace(reading: dict, *, db: Any = None, aim: float = PACE_AIM_DEFAULT,
                now: float | None = None) -> dict:
    """Fill `pace` on every window and balance and `peak` on the reading, in place, and return it.

    ``pace`` is None per window when the database has no series for it, and the whole
    attachment is skipped quietly when the database is missing or ``OC_USAGE_PACE=0``.
    Signed-out Neon accounts also keep ``pace`` None so historical series never print live pace tags.
    ``db`` accepts a path or an open connection (tests pass their own). The default
    aim is the provider data's landing aim, converted to percent. Ledger-derived
    pace and pooled Neon pace remain explicitly estimated even when their source database is current.
    A caller-supplied connection shares its series memo (see ``_series_entry``) with
    ``pace_report``; a path opens a connection here that is closed before return and is
    never memoized, so a one-shot refresh cannot displace a caller's memo.
    """
    now = time.time() if now is None else now
    reading["peak"] = peak_for_reading(reading, now)
    for window in reading.get("windows") or []:
        if isinstance(window, dict):
            window["pace"] = None
    for balance in reading.get("balances") or []:
        if isinstance(balance, dict):
            balance["pace"] = None
    if os.environ.get(PACE_ENV, "").strip().lower() in {"0", "off", "false"}:
        return reading
    provider = str(reading.get("provider") or "unknown")
    if provider == "neon" and (reading.get("provider_data") or {}).get("signed_in") is False:
        return reading
    account_obj = reading.get("account") if isinstance(reading.get("account"), dict) else {}
    account = str(account_obj.get("label") or reading.get("id") or "unknown")
    status = _status_of(reading)
    observed_at = _epoch(reading.get("observed_at"))
    target = default_db() if db is None else db
    if not isinstance(target, sqlite3.Connection) and not Path(target).expanduser().exists():
        return reading  # the database is missing: pace stays None, the reading is untouched
    conn = None
    owns = False
    try:
        conn, owns = _connect(target)
        _ensure_schema(conn)
        since = now - PACE_SERIES_DAYS * 86400
        use_memo = not owns          # a connection opened and closed here can never be reused
        for window in reading.get("windows") or []:
            if isinstance(window, dict):
                window["pace"] = _window_pace(conn, provider, account, window, now=now, aim=aim,
                                              status=status, observed_at=observed_at, since=since,
                                              memo=use_memo)
                if (provider == "ledger" or (reading.get("provider_data") or {}).get("estimated")) and isinstance(window["pace"], dict):
                    window["pace"]["estimated"] = True
        for balance in reading.get("balances") or []:
            if not isinstance(balance, dict) or not balance.get("id"):
                continue
            segment = _balance_last_segment(conn, provider, account, str(balance["id"]), since,
                                            memo=use_memo)
            balance["pace"] = _balance_rates(segment, now) if segment else None
    except Exception:  # noqa: BLE001 - pace is additive; any database problem leaves the Nones in place
        pass
    finally:
        if conn is not None and owns:
            conn.close()
    return reading


# @beacon[
#   id=usage-db@pace_report,
#   slice_labels=opc-basic,opc-usage-store,opc-pool-choice,
#   kind=ast,
#   comment=Reads the 40-day windows and balances series through the process-local connection memo (a caller-supplied, never-written connection only) — exact remembered rows re-filtered for sliding now and a historical until — with exact stale token estimates through the totals seam and typed Neon provenance. A balance is read from the typed meter_kind (or a pre-v6 row's raw envelope), never the window's string prefix; a replay keeps its moment cut and never promotes an estimate to an independent meter.,
# ]
def pace_report(db: Any, aim: float = PACE_AIM_DEFAULT, now: float | None = None,
                until: float | None = None, *, read_only: bool = False) -> list[dict]:
    """Every window's pace from the database, defaulting to the data-owned aim, with no live reading.

    ``until`` replays a past moment (``oc.sh posture --at``; pass ``now=until``): every reading
    observed after it, and every call after it in a stale meter's estimate, is left out, so the
    newest reading is the newest one at that moment. None, the default, reads everything as before.
    Ledger snapshots use their sample clock for the series and retain the call
    database's original observation clock for freshness, even after a failed read.
    Native, hand and pooled Neon readings retain their typed attribution and estimate marker.
    A read-only caller supplies an existing connection and skips schema setup.
    Repeated reads on one caller-supplied, never-written connection reuse that connection's
    series memo (see ``_series_entry``): a fresh query's rows, generation-checked against
    every commit by another connection, with ``until`` applied only as a filter, so a
    sliding ``now`` and a historical ``until`` still read as they would fresh. A writer's
    reads, and a path's own one-shot connection, always go to SQL.
    """
    now = time.time() if now is None else now
    conn, owns = _connect(db)
    try:
        if not read_only:
            # A query_only connection may be a chmod 0444 file: it can never take a CREATE, so skip schema setup.
            read_only = read_only or conn.execute("PRAGMA query_only").fetchone()[0] == 1
        if not read_only:
            _ensure_schema(conn)
        use_memo = not owns          # a connection opened and closed here can never be reused
        since = now - PACE_SERIES_DAYS * 86400
        cut, cut_args = _until_clause("observed_at", until)
        has_v6 = "meter_kind" in {r[1] for r in conn.execute("PRAGMA table_info(quota_readings)")}
        columns = ("provider, account, window, max(meter_kind) AS meter_kind, max(window_kind) AS window_kind"
                   if has_v6 else "provider, account, window")
        groups = conn.execute(
            f"SELECT {columns} FROM quota_readings WHERE observed_at>=?" + cut + " "
            "GROUP BY provider, account, window ORDER BY provider, account, window",
            (since,) + cut_args).fetchall()
        rows = []
        for group in groups:
            provider, account, window = str(group[0]), str(group[1]), str(group[2])
            meter_kind = group[3] if has_v6 else None
            window_kind = group[4] if has_v6 else None
            peak = peak_clock(provider, now) if provider in PEAK_CLOCKS else None
            if meter_kind in ("balance", "window"):
                balance, balance_id = meter_kind == "balance", (window_kind or "")
            else:
                # Untyped rows (written before the typed columns, or by a fixture): the store's one classifier.
                typed = _stored_typing(conn, provider, account, window, since, cut, cut_args)
                balance, balance_id = typed["meter_kind"] == "balance", typed["window_kind"]
            if balance:
                balance_id = balance_id or window.partition(":")[2] or "balance"
                segment = _balance_last_segment(conn, provider, account, balance_id,
                                                since, until, memo=use_memo)
                if not segment:
                    continue
                rows.append({"provider": provider, "account": account, "window": window,
                             "unit": "usd", "kind": "balance",
                             "remaining": segment[-1][1], "pace": _balance_rates(segment, now),
                             "peak": peak})
                continue
            newest = conn.execute(
                "SELECT unit, used_percent, limit_value, resets_at, status, observed_at, raw FROM quota_readings "
                "WHERE provider=? AND account=? AND window=? AND observed_at>=?" + cut + " "
                "ORDER BY observed_at DESC LIMIT 1", (provider, account, window, since) + cut_args).fetchone()
            if newest is None:
                continue
            unit, used_percent, limit_value, resets_at, status, observed_at, raw_text = newest
            ledger = provider == "ledger"
            raw = json.loads(raw_text or "{}") if raw_text else {}
            data = raw.get("provider_data") or {}
            raw_window = raw.get("window") if isinstance(raw.get("window"), dict) else {}
            window_meta = normalize_window_identity(provider, {**raw_window, "id": raw_window.get("id") or window})
            if ledger:
                peak = peak_for_reading({"provider": provider, "provider_data": data}, now)
            segment = _series_last_segment(conn, provider, account, window, since, until, memo=use_memo)
            if not segment and not ledger:
                continue
            limit = _num(limit_value)
            if limit is None and str(unit or "percent") == "percent":
                limit = 100.0
            stale_spec = STALE_METERS.get(provider) if str(status or "") != "ok" else None
            estimate = (_estimated_series(conn, provider, account, window, stale_spec, now, until)
                        if stale_spec is not None else None)
            if estimate is not None:
                pace = _pace_from_segment(_segments(estimate["points"])[-1], now=now,
                                          resets_at=_num(resets_at) if resets_at is not None else estimate["resets_at"],
                                          percent_now=estimate["estimated_percent"], limit_value=limit,
                                          aim=aim, estimated=True)
                pace["estimated_percent_used"] = round(estimate["estimated_percent"], 2)
            elif segment:
                pace = _pace_from_segment(segment, now=now,
                                          resets_at=_num(resets_at), percent_now=segment[-1][1],
                                          limit_value=limit, aim=aim, estimated=ledger or bool(raw.get("estimated")))
            else:
                pace = None
            row = {"provider": provider, "account": account, "window": window,
                          "window_scope": window_meta["scope"], "window_kind": window_meta["kind"],
                          "window_seconds": window_meta["seconds"],
                          "unit": str(unit or ""), "kind": "window",
                          "used_percent": _num(used_percent), "resets_at": _num(resets_at),
                          "observed_at": _num(raw.get("observed_at")) if ledger else _num(observed_at),
                          "status": str(status or ""), "pace": pace, "peak": peak}
            if ledger:
                row.update(estimated=True, provider_data=data)
            elif provider == "neon":
                row.update(estimated=bool(raw.get("estimated")), provider_data=data,
                           reading_source=raw.get("reading_source"))
            elif provider == "claude":
                row.update(reading_source=raw.get("reading_source"), credential_binding=raw.get("credential_binding"),
                           native_quota=raw.get("native_quota"), native_overage=raw.get("native_overage"))
            rows.append(row)
        return rows
    finally:
        if owns:
            conn.close()
