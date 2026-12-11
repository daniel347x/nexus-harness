"""Usage-ledger estimate: the meter for a plan whose provider publishes no usage endpoint.

A registry account ``ledger:LABEL`` names the OpenCode provider ids whose calls it
counts, the plan's per-period allowance in list-price dollars by model, and its
windows. The reading sums ``api_proxy_usd`` from the usage database
(``oc.sh usage_db``) over each window, so it is our own calls at list prices, never
the provider's meter: use outside this machine is invisible, prices need rows in
the ``prices`` table, and the data is as fresh as the last database build. It
reads only the local SQLite file (read-only), makes no network call and holds no
credential. A stale reading wakes the call loader once (``oc_usage_wake``: one
claimed start of the build timer's own unit, which systemd never runs twice at
once). Shape: contract [ap:LCTHYT] §3; the recipe [ap:TT2OT8], docs/subscription-providers.md.
"""
from __future__ import annotations

import math
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import oc_usage_api as api
from usage_db_store import totals_source

DEFAULT_DB = Path.home() / ".local/state/opencode-companion/usage.sqlite"
STALE_AFTER = 45 * 60          # the call loader runs every 15 minutes (oc.sh usage_db timers)
BUILD_UNIT = "usage-db-build.service"   # the 15-minute call load (oc_usage_db.TIMERS); its start timeout is 900 s
WAKE_TIMEOUT = 930
KINDS = {18000: ("rolling_5h", "five-hour"), 86400: ("daily", "daily"), 604800: ("weekly", "weekly")}


def db_path() -> Path:
    return Path(os.environ.get("OC_USAGE_DB") or DEFAULT_DB).expanduser()


def _anchor_start(anchor: str, now: float) -> tuple[float, float]:
    """The current billing month's start and end for a plan bought on ``anchor``'s day and time."""
    base = datetime.fromisoformat(anchor.replace("Z", "+00:00"))
    if base.tzinfo is None:
        base = base.astimezone()
    current = datetime.fromtimestamp(now, base.tzinfo)

    def at(year: int, month: int) -> datetime:
        while month > 12:
            year, month = year + 1, month - 12
        while month < 1:
            year, month = year - 1, month + 12
        last = (datetime(year + month // 12, month % 12 + 1, 1) - datetime(year, month, 1)).days
        return base.replace(year=year, month=month, day=min(base.day, last))

    start = at(current.year, current.month)
    if start.timestamp() > now:
        start = at(current.year, current.month - 1)
    end = at(start.year, start.month + 1)
    return start.timestamp(), end.timestamp()


def _spend(db: sqlite3.Connection, providers: list[str], since: float, until: float) -> dict[str, dict]:
    """Priced calls inside one account window through the observation instant."""
    marks = ",".join("?" for _ in providers)
    rows = db.execute(
        f"SELECT model, COALESCE(SUM(api_proxy_usd), 0), COUNT(*), "
        f"SUM(CASE WHEN api_proxy_usd IS NULL AND usage_known = 1 THEN 1 ELSE 0 END) "
        f"FROM {totals_source(db, ledger=True)} WHERE provider IN ({marks}) AND timestamp >= ? AND timestamp <= ? GROUP BY model",
        (*providers, since, until))
    return {str(model): {"usd": float(usd or 0), "calls": int(calls or 0), "unpriced": int(unpriced or 0)}
            for model, usd, calls, unpriced in rows}


def _share_used(spend: dict[str, dict], limits: dict[str, float]) -> tuple[float, int, int]:
    """Fraction of one period's allowance used, plus calls on models with no limit and unpriced calls."""
    used, unlimited, unpriced = 0.0, 0, 0
    for model, row in spend.items():
        limit = limits.get(model, limits.get("*"))
        unpriced += row["unpriced"]
        if not limit:
            unlimited += row["calls"]
            continue
        used += row["usd"] / limit
    return used, unlimited, unpriced


# @beacon[
#   id=oc-usage-ledger@window_bounds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Find one ledger window's bounds with the existing reset rules; the exact first-use walk reads narrow retired accounting witnesses plus live calls through the totals seam, never just a day's first and last times.,
# ]
def window_bounds(db: sqlite3.Connection, providers: list[str], window: dict, now: float) -> tuple[float, float | None]:
    """A ledger estimate's exact lower bound and reset, across both sides of the detail horizon."""
    if window.get("anchor"):
        return _anchor_start(window["anchor"], now)
    seconds = int(window["seconds"])
    mode = window.get("reset", "rolling")
    if mode == "weekly_utc":
        current = datetime.fromtimestamp(now, timezone.utc)
        start = (current - timedelta(days=current.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        return start.timestamp(), start.timestamp() + seconds
    if mode == "first_use":
        marks = ",".join("?" for _ in providers)
        # A free call opens no allowance window. Unpriced usage may have spent
        # allowance, so retain its timing rather than silently skipping it.
        calls = db.execute(
            f"SELECT timestamp FROM {totals_source(db, ledger=True)} WHERE provider IN ({marks}) AND timestamp <= ? "
            f"AND usage_known=1 AND (api_proxy_usd > 0 OR api_proxy_usd IS NULL) ORDER BY timestamp",
            (*providers, now))
        start = None
        for (stamp,) in calls:
            if start is None or stamp >= start + seconds:
                start = stamp
        if start is not None and now < start + seconds:
            return start, start + seconds
        return now, None  # The next allowance-bearing call will open the next window.
    return now - seconds, None


# @beacon[
#   id=oc-usage-ledger@parse_ledger,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Turn the totals seam's exact narrow accounting into estimated account-share points under each existing reset rule, including a window cutting a retired day. Unpriced and unlimited calls remain named; this is not a provider meter.,
# ]
def parse_ledger(db: sqlite3.Connection, settings: dict, now: float) -> dict:
    """Estimate each window from its reset rule and the exact retired-plus-live accounting seam."""
    providers = list(settings["providers"])
    limits = {str(k): float(v) for k, v in settings["limits"].items()}
    windows, notes, spent = [], [], {}
    unlimited_calls = unpriced_calls = 0
    for row in settings["windows"]:
        share = float(row["share"])
        since, resets = window_bounds(db, providers, row, now)
        if row.get("anchor"):
            kind, label, seconds, semantics = "monthly", row.get("label") or "monthly", None, "timestamp"
        else:
            seconds = int(row["seconds"])
            kind, label = KINDS.get(seconds, ("period", f"{seconds // 3600} h"))
            label = row.get("label") or label
            semantics = ("rolling_after_consumption" if row.get("reset") == "first_use" else
                         "timestamp" if resets is not None else "unknown")
        spend = _spend(db, providers, since, now)
        fraction, unlimited, unpriced = _share_used(spend, limits)
        unlimited_calls, unpriced_calls = max(unlimited_calls, unlimited), max(unpriced_calls, unpriced)
        percent = fraction / share * 100
        if percent > 100:
            notes.append(f"{label}: estimate is past the allowance ({percent:.0f}%); the provider decides when it refuses")
        percent = round(min(percent, 100.0), 2)
        spent[row["id"]] = {model: round(item["usd"], 4) for model, item in spend.items()}
        windows.append({"id": row["id"], "label": label, "kind": kind, "seconds": seconds, "unit": "percent",
                        "used": percent, "limit": 100, "remaining": round(100 - percent, 2),
                        "percent_used": percent, "percent_resolution": None, "resets_at": resets,
                        "reset_semantics": semantics, "scope": "account", "model": None})
    if unpriced_calls:
        notes.append(f"{unpriced_calls} call(s) have no price row, so they count as zero: add prices "
                     f"(oc.sh provider_check {providers[0]})")
    if unlimited_calls:
        notes.append(f"{unlimited_calls} call(s) are on models with no allowance in settings.limits, so they are not counted")
    notes.append("estimate from this machine's own calls at list prices, not the provider's meter")
    return {"windows": windows, "balances": [], "plan": None, "notes": notes,
            "provider_data": {"opencode_providers": providers, "spend_usd": spent,
                              "unpriced_calls": unpriced_calls, "unlimited_calls": unlimited_calls}}


# @beacon[
#   id=oc-usage-ledger@ledger_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Read one ledger account read-only with the last database build as its data clock and stale after 45 minutes; failures retain configured provider and unknown window identities so sampled posture never treats a failed read as zero use.,
# ]
def ledger_usage(label: str = "main", settings: dict | None = None, *, now: float | None = None,
                  path: Path | None = None, **_: Any) -> dict:
    """Estimate configured windows, keeping failed reads unknown and tied to their pool."""
    spec = api.PROVIDERS["ledger"]
    account = api._account(label=label, identity=f"ledger:{label}", active=None,
                           binding="usage-ledger estimate (no credential)")

    def unavailable(error: str) -> dict:
        reading = api._base_reading(spec, account, error)
        reading["provider_data"] = {"opencode_providers": list((settings or {}).get("providers") or [])}
        reading["windows"] = [
            api._window({"id": row["id"], "label": row.get("label") or row["id"], "unit": "percent",
                         "kind": "monthly" if row.get("anchor") else KINDS.get(row.get("seconds"), ("period", ""))[0],
                         "seconds": row.get("seconds"), "reset_semantics": "unknown", "scope": "account"})
            for row in (settings or {}).get("windows") or [] if isinstance(row, dict) and row.get("id")
        ]
        return reading

    if not settings or not settings.get("providers"):
        return unavailable("a ledger reading needs a registry account with settings.providers")
    current = time.time() if now is None else now
    where = path or db_path()
    if not where.exists():
        return unavailable("usage database not found: run oc.sh usage_db timers --install")
    try:
        db = sqlite3.connect(f"file:{where}?mode=ro", uri=True, timeout=10)
        try:
            built = db.execute("SELECT MAX(completed_at) FROM builds").fetchone()[0]
            parsed = parse_ledger(db, settings, current)
        finally:
            db.close()
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        return unavailable(f"usage ledger read failed ({type(error).__name__})")
    observed = float(built) if isinstance(built, (int, float)) and math.isfinite(built) else None
    reading = api._success(spec, account, parsed, observed)   # as of the last build; unknown when none is recorded
    reading["age_seconds"] = max(0.0, current - observed) if observed is not None else None
    if observed is None or current - observed > STALE_AFTER:
        reading.update(ok=False, status="stale", stale=True,
                       error="the usage database has not loaded calls recently (oc.sh usage_db timers)")
    return reading


def wake_due(reading: dict, now: float) -> str | None:
    """Only a stale estimate wakes the loader; a missing database or bad settings is unavailable, which a load cannot fix."""
    return "calls not loaded for 45 minutes" if reading.get("status") == "stale" else None


def _last_build(path: Path | None = None) -> float | None:
    try:
        db = sqlite3.connect(f"file:{path or db_path()}?mode=ro", uri=True, timeout=10)
        try:
            built = db.execute("SELECT MAX(completed_at) FROM builds").fetchone()[0]
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return float(built) if isinstance(built, (int, float)) and math.isfinite(built) else None


# @beacon[
#   id=oc-usage-ledger@wake_run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The ledger's meter wake: start the usage database's own call-load unit now and wait for it (systemd never runs it twice at once, so it never doubles the 15-minute timer); success is a build newer than the stale threshold.,
# ]
def wake_run(target: dict, *, run: Callable[..., Any] = subprocess.run, clock: Callable[[], float] = time.time,
             path: Path | None = None) -> dict:
    try:
        done = run(["systemctl", "--user", "start", BUILD_UNIT], capture_output=True, text=True, timeout=WAKE_TIMEOUT)
    except Exception as error:  # noqa: BLE001 - no systemd, or the load outlived its timeout
        return {"ok": False, "detail": f"could not run {BUILD_UNIT} ({type(error).__name__})"}
    if done.returncode != 0:
        return {"ok": False, "detail": f"{BUILD_UNIT} failed (exit {done.returncode}); see oc.sh usage_db timers"}
    built = _last_build(path)
    if built is not None and clock() - built <= STALE_AFTER:
        return {"ok": True, "detail": f"calls loaded (build at {time.strftime('%H:%M', time.localtime(built))})"}
    return {"ok": False, "detail": "the call load ran but recorded no recent build"}


def render_ledger(reading: dict) -> list[str]:
    from oc_usage import when
    data = reading.get("provider_data") or {}
    providers = ", ".join(data.get("opencode_providers") or []) or "no provider"
    title = f"📒 Usage-ledger estimate · {providers}" + api.account_suffix(reading)
    if not reading.get("ok") and not reading.get("stale"):
        return [f"{title}: unavailable: {reading.get('error')}"]
    if reading.get("stale"):
        title += "  ⚠️ STALE — calls not loaded recently"
    lines = [title + api.peak_note(reading), *api.source_lines(reading)]
    for window in reading.get("windows") or []:
        reset = window.get("resets_at")
        reset_text = f"resets {when(reset)}" if reset else "rolling"
        lines.append(f"   {window.get('label') or 'window':<16}{api.fmt_percent(window.get('percent_used'))} used · "
                     f"{api.fmt_percent(window.get('remaining'))} left · {reset_text} (estimated)")
        pace = api.pace_line(window)
        if pace:
            lines.append(f"      {pace}")
    return lines


api.register_provider({
    "id": "ledger",
    "registry_only": True,
    "read": lambda **kwargs: ledger_usage(kwargs.get("account") or "main", None),
    "render": render_ledger,
    "source": "usage ledger estimate · this machine's calls at list prices",
    "cache": "ledger-usage",
    "wake": {"what": "one call load into the usage database now", "due": wake_due, "run": wake_run,
             "ttl": WAKE_TIMEOUT + 30, "cooldown": 900, "scope": "provider"},
    "capabilities": {
        "quota_kind": "windows", "read_usage": True, "renew": "background", "switch_modes": [],
        "running_account_semantics": "unknown", "switch_spends_quota": None, "at_limit": "stop",
        "concurrency_limit": None, "model_families": [],
    },
})
