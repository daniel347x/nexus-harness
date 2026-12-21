#!/usr/bin/env python3
"""Quota readings and pure read-only display pace for the permanent usage database.

Records one row per account and window in ``quota_readings`` and appends repeated
observations to ``quota_samples``. All schema enforcement lives in ``usage_db_store``
(the declared version checked once via PRAGMA user_version); no runtime schema probes, legacy file
importers, environment-variable path overrides, or process-local series memos exist here.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from typing import Any

from allocator_providers import normalize_window_identity
from usage_db_prices import PEAK_CLOCKS, peak_clock
from usage_db_store import DEFAULT_DB, classify_quota_window, connect as store_connect, state_get, state_put

SCRIPT_DIR = Path(__file__).resolve().parent
OC_SH = SCRIPT_DIR / "oc.sh"
QUOTA_UNTIL_KEY = "quota:until"

_QUOTA_COLUMNS = (
    "id", "sampled_at", "observed_at", "provider", "account", "window", "unit", "used",
    "limit_value", "remaining", "used_percent", "resets_at", "age_seconds", "status",
    "source", "raw", "meter_kind", "window_kind", "parent_window", "rollup_kind",
    "window_scope_model", "budget_period_kind",
)


def default_db() -> Path:
    """Fixed path to the usage ledger (no environment-variable override)."""
    return DEFAULT_DB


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


def _connect(db: Any, *, readonly: bool = False) -> tuple[sqlite3.Connection, bool]:
    if isinstance(db, sqlite3.Connection):
        return db, False
    return store_connect(db, readonly=readonly), True


def _status_of(reading: dict) -> str:
    status = reading.get("status")
    if isinstance(status, str) and status:
        return status
    if reading.get("stale") is True:
        return "stale"
    return "ok" if reading.get("ok") is True else "unavailable"


def _window_percent(unit: str, used: float | None,
                    remaining: float | None, percent: float | None) -> tuple[float | None, float | None]:
    """Apply the normalized percent rule: an out-of-range percent is unknown."""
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
        **classify_quota_window(provider, window, raw),
    }


# @beacon[
#   id=usage-db-quota@rows_from_reading,
#   slice_labels=opc-basic,opc-neon-usage,opc-usage-store,
#   kind=ast,
#   comment=Serialize normalized readings with original clocks and typed Neon provenance, every row carrying its declared typed window reading from usage_db_store.classify_quota_window; skip signed-out Neon projections and exclude local-only validation_url.,
# ]
def _rows_from_reading(reading: dict, source: str, sampled_at: float | None = None, *,
                       account_override: str | None = None, provider_override: str | None = None,
                       window_id: Any = None) -> list[dict]:
    """Serialize source observations and typed provenance, never a signed-out Neon projection."""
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
    base_raw: dict[str, Any] = {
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
        for key in ("native_quota", "native_overage"):
            if isinstance(data.get(key), dict):
                base_raw[key] = data[key]
    if estimated:
        data = reading.get("provider_data") or {}
        base_raw.update(estimated=True, provider_data={
            "opencode_providers": list(data.get("opencode_providers") or []),
        })
        observed_at = sampled_at if sampled_at is not None else observed_at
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
        bal_window = "balance:" + str(balance.get("id") or _slug(balance.get("label") or "balance"))
        raw = dict(base_raw)
        raw["row_kind"] = "balance"
        raw["balance"] = balance
        rows.append(_row(provider=provider, account=account, window=bal_window, unit=unit,
                         used=used, limit_value=total, remaining=remaining,
                         used_percent=percent, resets_at=_epoch(balance.get("resets_at")),
                         observed_at=observed_at, age_seconds=age, status=status,
                         source=source, sampled_at=row_sampled_at, raw=raw))
    return rows


def _subscription_readings(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [reading for reading in payload if isinstance(reading, dict)]
    if not isinstance(payload, dict):
        return []
    wrapper = payload.get("subscriptions")
    if isinstance(wrapper, dict) and isinstance(wrapper.get("accounts"), list):
        return [reading for reading in wrapper["accounts"] if isinstance(reading, dict)]
    if isinstance(payload.get("accounts"), list) and isinstance(payload.get("providers"), list):
        return [reading for reading in payload["accounts"] if isinstance(reading, dict)]
    if isinstance(payload.get("subscription"), dict):
        return [payload["subscription"]]
    if payload.get("provider") and (isinstance(payload.get("windows"), list) or isinstance(payload.get("balances"), list)):
        return [payload]
    return []


def _rows_from_payload(payload: Any, source: str, sampled_at: float | None = None) -> list[dict]:
    rows: list[dict] = []
    for reading in _subscription_readings(payload):
        rows.extend(_rows_from_reading(reading, source, sampled_at))
    return rows


def _persist(conn: sqlite3.Connection, rows: list[dict], default_sampled_at: float | None = None) -> dict:
    inserted = repeated = samples = 0
    providers: dict[str, int] = {}
    sources: dict[str, int] = {}
    accounts: set[str] = set()
    now = time.time()
    insert_sql = (
        f"INSERT OR IGNORE INTO quota_readings ({', '.join(_QUOTA_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in _QUOTA_COLUMNS)})"
    )
    max_at: float | None = None
    for row in rows:
        provider = str(row.get("provider") or "unknown")
        account = str(row.get("account") or "unknown")
        window = str(row.get("window") or "window")
        observed_at = _num(row.get("observed_at"))
        sampled_at = _num(row.get("sampled_at"))
        if sampled_at is None:
            sampled_at = default_sampled_at if default_sampled_at is not None else (observed_at if observed_at is not None else now)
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
        reading_id = _reading_id(provider, account, window, observed_at, content)
        values = (
            reading_id, sampled_at, observed_at, provider, account, window, unit, used,
            limit_value, remaining, used_percent, resets_at, _num(row.get("age_seconds")),
            status, source, _dump(row.get("raw") or {}),
            row.get("meter_kind"), row.get("window_kind"), row.get("parent_window"),
            row.get("rollup_kind"), row.get("window_scope_model"), row.get("budget_period_kind"),
        )
        cursor = conn.execute(insert_sql, values)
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
        mark_at = sampled_at if observed_at is None else max(sampled_at, observed_at)
        max_at = mark_at if max_at is None else max(max_at, mark_at)
    if max_at is not None:
        prev = state_get(conn, QUOTA_UNTIL_KEY, 0.0)
        prev_val = float(prev) if isinstance(prev, (int, float)) else 0.0
        state_put(conn, QUOTA_UNTIL_KEY, max(max_at, prev_val))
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


# @beacon[
#   id=usage-db@sample,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,opc-pool-choice,
#   kind=ast,
#   comment=One quota reading (every 5 minutes from the usage timer): runs oc.sh subscriptions snapshot, the one normalized reading of every account (oc.sh usage --json prints per-provider blocks since Unit 6), without an unapproved subprocess timeout, and stores each subscription window's normalized reading (Antigravity live fractions included) in the declared usage ledger.,
# ]
def sample(db: Any, source: str = "oc.sh subscriptions snapshot", *, launcher: Any = None) -> dict:
    """Read normalized subscriptions through the launcher and persist their recorded windows."""
    sampled_at = time.time()
    launcher_path = Path(launcher).expanduser() if launcher is not None else OC_SH
    if not launcher_path.is_file():
        return {"ok": False, "source": source, "sampled_at": sampled_at,
                "error": "launcher not found: " + str(launcher_path)}
    try:
        completed = subprocess.run(
            ["bash", str(launcher_path), "subscriptions", "snapshot"],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False,
        )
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
#   id=usage-db@import_reading,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Persist an externally supplied normalized usage payload into the declared ledger's quota_readings and quota_samples tables and return the number of new quota reading rows.,
# ]
def import_reading(db: Any, payload: Any, source: str, sampled_at: Any = None) -> int:
    """Persist supplied normalized readings in the declared ledger; return new reading rows."""
    default_sampled_at = _epoch(sampled_at)
    rows = _rows_from_payload(payload, source, default_sampled_at)
    conn, owns = _connect(db)
    try:
        stats = _persist(conn, rows, default_sampled_at)
        conn.commit()
    finally:
        if owns:
            conn.close()
    return int(stats["inserted"])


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
#   id=usage-db-quota@display_pace,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Pure read-only display-only H7 pace over each window's latest provider-reported used_percent and resets_at (showing not known whenever either is absent; zero 40-day curve synthesis, zero series memos, zero writes).,
# ]
def display_pace(
    db: Any,
    *,
    aim: float | None = None,
    now: float | None = None,
    until: float | None = None,
) -> list[dict[str, Any]]:
    """Pure read-only display-only pace from each window's latest provider-reported used_percent and resets_at."""
    if aim is not None and not (0 < float(aim) <= 100):
        raise ValueError("aim must be in (0, 100]")
    clock = time.time() if now is None else float(now)
    conn, owns = _connect(db, readonly=True)
    try:
        where = "WHERE observed_at <= ?" if until is not None else ""
        params: tuple[Any, ...] = (float(until),) if until is not None else ()
        sql = f"""
            SELECT provider, account, window, unit, used, limit_value, remaining,
                   used_percent, resets_at, observed_at, status, raw, meter_kind
            FROM (
                SELECT provider, account, window, unit, used, limit_value, remaining,
                       used_percent, resets_at, observed_at, status, raw, meter_kind,
                       row_number() OVER (
                           PARTITION BY provider, account, window
                           ORDER BY observed_at DESC, sampled_at DESC, rowid DESC
                       ) AS rn
                FROM quota_readings
                {where}
            )
            WHERE rn = 1
            ORDER BY provider, account, window
        """
        rows: list[dict[str, Any]] = []
        for rec in conn.execute(sql, params).fetchall():
            provider = str(rec[0] or "unknown")
            account = str(rec[1] or "unknown")
            window = str(rec[2] or "window")
            unit = str(rec[3] or "")
            used = _num(rec[4])
            limit_value = _num(rec[5])
            remaining = _num(rec[6])
            used_percent = _num(rec[7])
            resets_at = _num(rec[8])
            observed_at = _num(rec[9])
            status = str(rec[10] or "")
            raw_text = rec[11]
            meter_kind = rec[12] or "window"
            raw = json.loads(raw_text) if raw_text else {}
            data = raw.get("provider_data") if isinstance(raw.get("provider_data"), dict) else {}
            peak = peak_for_reading({"provider": provider, "provider_data": data}, clock)

            if meter_kind == "balance":
                rows.append({
                    "provider": provider,
                    "account": account,
                    "window": window,
                    "unit": unit or "usd",
                    "kind": "balance",
                    "remaining": remaining,
                    "used": used,
                    "limit_value": limit_value,
                    "observed_at": observed_at,
                    "status": status,
                    "pace": {"status": "not known", "hours_left": None, "line_per_hour": None},
                    "peak": peak,
                })
                continue

            raw_window = raw.get("window") if isinstance(raw.get("window"), dict) else {}
            window_meta = normalize_window_identity(provider, {**raw_window, "id": raw_window.get("id") or window})
            if used_percent is None or resets_at is None:
                pace: dict[str, Any] = {
                    "status": "not known",
                    "aim": aim,
                    "used_percent": used_percent,
                    "resets_at": resets_at,
                    "hours_left": None,
                    "remaining_percent": None,
                    "line_per_hour": None,
                }
            else:
                hours_left = max(0.0, (resets_at - clock) / 3600.0)
                target = float(aim) if aim is not None else 100.0
                remaining_percent = max(0.0, target - used_percent)
                line_per_hour = (remaining_percent / hours_left) if hours_left > 0 else 0.0
                pace = {
                    "status": "known",
                    "aim": aim,
                    "used_percent": used_percent,
                    "resets_at": resets_at,
                    "hours_left": round(hours_left, 3),
                    "remaining_percent": round(remaining_percent, 3),
                    "line_per_hour": round(line_per_hour, 4),
                }
            rows.append({
                "provider": provider,
                "account": account,
                "window": window,
                "window_scope": window_meta["scope"],
                "window_kind": window_meta["kind"],
                "window_seconds": window_meta["seconds"],
                "unit": unit or "percent",
                "kind": "window",
                "used_percent": used_percent,
                "resets_at": resets_at,
                "observed_at": observed_at,
                "status": status,
                "pace": pace,
                "peak": peak,
            })
        return rows
    finally:
        if owns:
            conn.close()
