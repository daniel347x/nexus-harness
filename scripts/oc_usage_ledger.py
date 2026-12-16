"""Read-only recorded-spend ledger meter over ``usage.sqlite``.

Sums recorded ``api_proxy_usd`` and call counts directly from ``usage.sqlite``
(opened strictly read-only) over explicit caller bounds or UTC calendar bounds,
alongside the raw ``MAX(completed_at)`` build timestamp. Synthesizes zero quota
windows, zero percentages, zero allowance shares, and zero staleness thresholds.
"""
from __future__ import annotations

import math
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import oc_usage_api as api
from usage_db_store import totals_source

DEFAULT_DB = Path.home() / ".local/state/opencode-companion/usage.sqlite"


def db_path() -> Path:
    """Fixed path to usage.sqlite (zero environment overrides)."""
    return DEFAULT_DB


def _spend(db: sqlite3.Connection, providers: list[str], since: float, until: float) -> dict[str, dict]:
    """Recorded calls and api_proxy_usd inside [since, until] grouped by model."""
    marks = ",".join("?" for _ in providers)
    rows = db.execute(
        f"SELECT model, COALESCE(SUM(api_proxy_usd), 0), COUNT(*), "
        f"SUM(CASE WHEN api_proxy_usd IS NULL AND usage_known = 1 THEN 1 ELSE 0 END) "
        f"FROM {totals_source(db, ledger=True)} "
        f"WHERE provider IN ({marks}) AND timestamp >= ? AND timestamp <= ? GROUP BY model",
        (*providers, since, until),
    )
    return {
        str(model): {"usd": float(usd or 0.0), "calls": int(calls or 0), "unpriced": int(unpriced or 0)}
        for model, usd, calls, unpriced in rows
    }


def _utc_bounds(now: float) -> list[tuple[str, float, float]]:
    """UTC calendar day and UTC calendar month bounds through now."""
    current = datetime.fromtimestamp(now, timezone.utc)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    month_start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    return [("utc_day", day_start, now), ("utc_month", month_start, now)]


def _summarize_period(by_model: dict[str, dict], since: float, until: float) -> dict[str, Any]:
    total_usd = round(sum(row["usd"] for row in by_model.values()), 6)
    total_calls = sum(row["calls"] for row in by_model.values())
    unpriced_calls = sum(row["unpriced"] for row in by_model.values())
    return {
        "since": since,
        "until": until,
        "total_usd": total_usd,
        "total_calls": total_calls,
        "unpriced_calls": unpriced_calls,
        "by_model": {
            model: {"usd": round(row["usd"], 4), "calls": row["calls"], "unpriced": row["unpriced"]}
            for model, row in sorted(by_model.items())
        },
    }


# @beacon[
#   id=oc-usage-ledger@ledger_usage,
#   slice_labels=opc-basic,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Read recorded api_proxy_usd and call counts strictly read-only from usage.sqlite over explicit (since, until) or UTC calendar bounds with raw MAX(completed_at); fails visibly on missing DB or sqlite3.Error, with zero allowance/percent synthesis, staleness thresholds, or wakes.,
# ]
def ledger_usage(label: str | None = None, settings: dict | None = None, *,
                 since: float | None = None, until: float | None = None,
                 now: float | None = None, path: Path | None = None) -> dict:
    """Sum recorded ledger spend read-only over explicit or UTC calendar bounds."""
    spec = api.PROVIDERS["ledger"]
    account = api._account(
        label=label,
        identity=f"ledger:{label}" if isinstance(label, str) and label.strip() else None,
        active=None,
        binding="usage ledger (recorded spend only; no credential)",
    )
    current = time.time() if now is None else now
    providers = [str(p) for p in (settings or {}).get("providers") or [] if isinstance(p, str) and p.strip()]
    if not providers:
        reading = api._base_reading(spec, account, "a ledger reading needs settings.providers",
                                    status="not_known", observed_at=current)
        reading["provider_data"] = {"opencode_providers": []}
        return reading

    if since is not None or until is not None:
        if (type(since) not in (int, float) or not math.isfinite(since)
                or (until is not None and (type(until) not in (int, float) or not math.isfinite(until)))):
            reading = api._base_reading(spec, account, "invalid explicit ledger time bounds",
                                        status="not_known", observed_at=current)
            reading["provider_data"] = {"opencode_providers": providers}
            return reading
        end = current if until is None else float(until)
        start = float(since)
        if start > end:
            reading = api._base_reading(spec, account, "ledger since bound exceeds until bound",
                                        status="not_known", observed_at=current)
            reading["provider_data"] = {"opencode_providers": providers}
            return reading
        bounds = [("range", start, end)]
    else:
        bounds = _utc_bounds(current)

    where = path if path is not None else db_path()
    if not where.exists():
        reading = api._base_reading(spec, account, f"usage database not found: {where}",
                                    status="not_known", observed_at=current)
        reading["provider_data"] = {"opencode_providers": providers}
        return reading

    try:
        db = sqlite3.connect(f"file:{where}?mode=ro", uri=True)
        try:
            db.execute("PRAGMA query_only=ON")
            built = db.execute("SELECT MAX(completed_at) FROM builds").fetchone()[0]
            periods: dict[str, dict[str, Any]] = {}
            spend_usd: dict[str, dict[str, float]] = {}
            for name, p_since, p_until in bounds:
                by_model = _spend(db, providers, p_since, p_until)
                periods[name] = _summarize_period(by_model, p_since, p_until)
                spend_usd[name] = {model: round(row["usd"], 4) for model, row in by_model.items()}
        finally:
            db.close()
    except sqlite3.Error as error:
        reading = api._base_reading(spec, account, f"usage ledger read failed ({type(error).__name__}: {error})",
                                    status="not_known", observed_at=current)
        reading["provider_data"] = {"opencode_providers": providers}
        return reading

    last_build = float(built) if type(built) in (int, float) and math.isfinite(built) else None
    notes = ["recorded spend from this machine's usage.sqlite at list prices, not a provider quota meter"]
    if last_build is None:
        notes.append("last usage.sqlite build timestamp is not recorded")
    total_unpriced = max((p["unpriced_calls"] for p in periods.values()), default=0)
    if total_unpriced:
        notes.append(f"{total_unpriced} recorded call(s) have no price row")

    parsed = {
        "windows": [],
        "balances": [],
        "plan": None,
        "notes": notes,
        "provider_data": {
            "opencode_providers": providers,
            "last_build_at": last_build,
            "periods": periods,
            "spend_usd": spend_usd,
            "unpriced_calls": total_unpriced,
        },
    }
    return api._success(spec, account, parsed, last_build)


def _read_ledger(*, credential_id=None, fetch=None, now=None, credential_get=None,
                 account: str | None = None, settings: dict | None = None,
                 since: float | None = None, until: float | None = None,
                 path: Path | None = None) -> dict:
    del credential_id, fetch, credential_get
    return ledger_usage(account, settings, since=since, until=until, now=now, path=path)


def render_ledger(reading: dict) -> list[str]:
    """Render recorded ledger spend and call counts without synthesizing percentages."""
    data = reading.get("provider_data") or {}
    providers = ", ".join(data.get("opencode_providers") or []) or "no provider"
    title = f"📒 Usage ledger · {providers}" + api.account_suffix(reading)
    if not reading.get("ok"):
        return [f"{title}: {reading.get('status') or 'not_known'}: {reading.get('error')}"]
    lines = [title, *api.source_lines(reading)]
    periods = data.get("periods") if isinstance(data.get("periods"), dict) else {}
    for name, info in periods.items():
        if not isinstance(info, dict):
            continue
        label = {"utc_day": "UTC today", "utc_month": "UTC month", "range": "range"}.get(name, name)
        lines.append(
            f"   {label:<16}{api.fmt_money(info.get('total_usd'))} recorded · "
            f"{api.fmt_count(info.get('total_calls'))} calls"
            + (f" ({info.get('unpriced_calls')} unpriced)" if info.get("unpriced_calls") else "")
        )
    return lines


api.register_provider({
    "id": "ledger",
    "registry_only": True,
    "read": _read_ledger,
    "render": render_ledger,
    "source": "usage.sqlite (read-only) · recorded spend at list prices",
})
