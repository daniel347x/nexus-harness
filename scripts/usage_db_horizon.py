"""The usage ledger's O(1) order-closed daily detail fold and incremental vacuum.

Source stores are never written. Each session folds strictly rows past the 30-day
horizon that are BOTH final AND order-closed:
- Claude and Neon: per population independently (an earlier still-open row stays in
  detail while later order-closed rows fold; a later-finalized row folds cleanly next pass).
- OpenCode: contiguous prefix strictly before the session's earliest still-open row,
  never folding ingest_sessions.mark_message_id itself, advancing the single O(1)
  fold_anchor_id column in the same transaction.
Window sources thin only rows past both their 45-day horizon and their source until mark.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import time
import uuid

from usage_db_login import BUILD_KEY as LOGIN_UNTIL_KEY
from usage_db_store import (
    DAILY_COLUMNS,
    DAILY_COSTS,
    DAILY_KEYS,
    DAILY_SUMS,
    state_get,
    state_put,
    update_session_bounds,
    upsert_session,
)

DAY = 86400
DETAIL_HORIZON_DAYS = 30
READINGS_HORIZON_DAYS = 45
DEFAULT_USAGE_CONFIG = Path(__file__).resolve().parent.parent / "config" / "usage.json"
METER_BUILD_RETENTION_KEY = "meter_build_retention_days"
ORPHAN = "unattributed:usage"
REFUSALS_UNTIL_KEY = "refusals:until"
QUOTA_UNTIL_KEY = "quota:until"


class UsageConfigError(ValueError):
    """Fail-closed configuration error for config/usage.json (zero code defaults, zero env overrides)."""


def read_meter_build_retention_days(config_path: str | Path | None = None) -> int:
    """Read required positive integer meter_build_retention_days from config/usage.json; fail loudly if absent."""
    cfg_path = DEFAULT_USAGE_CONFIG if config_path is None else Path(config_path)
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise UsageConfigError(f"usage_config_missing: {cfg_path}") from None
    except (OSError, UnicodeDecodeError) as error:
        raise UsageConfigError(f"usage_config_invalid: cannot read {cfg_path}: {error}") from None
    try:
        parsed = json.loads(raw_text)
    except ValueError as error:
        raise UsageConfigError(f"usage_config_invalid: invalid JSON in {cfg_path}: {error}") from None
    if not isinstance(parsed, dict):
        raise UsageConfigError(f"usage_config_invalid: {cfg_path} must be a JSON object")
    if METER_BUILD_RETENTION_KEY not in parsed:
        raise UsageConfigError(f"meter_build_retention_days_missing: {METER_BUILD_RETENTION_KEY} absent from {cfg_path}")
    value = parsed[METER_BUILD_RETENTION_KEY]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise UsageConfigError(
            f"meter_build_retention_days_invalid: {METER_BUILD_RETENTION_KEY} must be a positive integer in {cfg_path}, got {value!r}"
        )
    return value


# @beacon[
#   id=usage-db-horizon@prune_meter_builds,
#   slice_labels=opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Prune N-5 meter_builds rows strictly by their own finished_at under fail-closed meter_build_retention_days from config/usage.json (zero code default, zero sent bit or cursor).,
# ]
def prune_meter_builds(db, *, now: float, config_path: str | Path | None = None) -> int:
    """Delete meter_builds rows whose own finished_at is older than meter_build_retention_days."""
    days = read_meter_build_retention_days(config_path)
    cutoff = float(now) - days * DAY
    return int(db.execute("DELETE FROM meter_builds WHERE finished_at<?", (cutoff,)).rowcount)

CLOCKS = {
    "calls": "timestamp",
    "turns": "at",
    "tool_calls": "started_at",
    "tap_observations": "timestamp",
    "refusals": "timestamp",
}
READINGS = {
    "quota_readings": (
        "observed_at",
        "provider,account,window,status,source,unit,(used_percent IS NULL),(remaining IS NULL)",
        QUOTA_UNTIL_KEY,
    ),
    "chatgpt_login_observations": (
        "observed_at",
        "credential_id,category,model",
        LOGIN_UNTIL_KEY,
    ),
    "quota_samples": (
        "sampled_at",
        "reading_id,source",
        QUOTA_UNTIL_KEY,
    ),
}
SELECTED = {
    "calls": "*",
    "turns": "id,at,message_id,is_final,order_closed",
    "tool_calls": "id,started_at,message_id,is_final,order_closed",
    "tap_observations": "id,timestamp,model,matched_call",
    "refusals": "id,timestamp,provider,model,account,reason,kind",
}


@contextmanager
def build_lock(path):
    """Direct OS blocking per-ledger lock shared by build and applied horizon passes."""
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".build.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _status(db, result, now) -> None:
    db_file = db.execute("PRAGMA database_list").fetchone()[2]
    if not db_file:
        return
    path = Path(db_file).parent / "usage-horizon/status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {
        "ok": result["ok"],
        "folded_sessions": result["folded_sessions"],
        "rows_folded": result["rows_folded"],
        "thinned_rows": result["thinned_rows"],
        "error": result["error"],
        "at": datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(value, separators=(",", ":")) + "\n", encoding="utf-8")
    temp.replace(path)


def _window_cutoff(db, base_cutoff: float, state_key: str) -> float:
    """Never fold or thin window rows past their own source's last committed until mark."""
    until = state_get(db, state_key)
    if isinstance(until, (int, float)):
        return min(base_cutoff, float(until))
    return base_cutoff


def _session_ids(db, cutoff: float, refusals_cutoff: float) -> list[str]:
    queries = []
    args: list = []
    for table, clock in CLOCKS.items():
        limit = refusals_cutoff if table == "refusals" else cutoff
        if table in ("calls", "turns", "tool_calls"):
            queries.append(
                f"SELECT coalesce(session_id,?) FROM {table} "
                f"WHERE {clock}<? AND is_final=1 AND order_closed=1"
            )
        else:
            queries.append(f"SELECT coalesce(session_id,?) FROM {table} WHERE {clock}<?")
        args.extend((ORPHAN, limit))
    return [r[0] for r in db.execute(" UNION ".join(queries) + " ORDER BY 1", args)]


def _opencode_foldable_prefix(db, sid: str, cutoff: float, mark_message_id: str | None) -> tuple[set[str], str | None]:
    """Compute the contiguous prefix of OpenCode message_ids strictly before any open row and != mark_message_id."""
    summary: dict[str, list] = {}  # mid -> [min_clock, max_clock, any_open]
    for table, clock in (("calls", "timestamp"), ("turns", "at"), ("tool_calls", "started_at")):
        for row in db.execute(
            f"SELECT message_id, {clock} AS ts, is_final, order_closed FROM {table} "
            "WHERE session_id=? AND message_id IS NOT NULL",
            (sid,),
        ):
            mid = row["message_id"]
            ts = row["ts"] if row["ts"] is not None else 0.0
            is_open = (row["is_final"] != 1) or (row["order_closed"] != 1)
            entry = summary.get(mid)
            if entry is None:
                summary[mid] = [ts, ts, is_open]
            else:
                if ts < entry[0]:
                    entry[0] = ts
                if ts > entry[1]:
                    entry[1] = ts
                if is_open:
                    entry[2] = True
    ordered = sorted(summary.items(), key=lambda kv: (kv[1][0], kv[0]))
    foldable: list[str] = []
    for mid, (_min_ts, max_ts, any_open) in ordered:
        if mark_message_id is not None and mid == mark_message_id:
            break
        if any_open:
            break
        if max_ts >= cutoff:
            break
        foldable.append(mid)
    if not foldable:
        return set(), None
    return set(foldable), foldable[-1]


def _select_foldable_rows(
    db,
    sid: str,
    cutoff: float,
    refusals_cutoff: float,
    engine: str | None,
    mark_message_id: str | None,
) -> tuple[dict[str, list[dict]], str | None]:
    """Select strictly final & order-closed rows eligible for folding for one session."""
    rows: dict[str, list[dict]] = {table: [] for table in CLOCKS}
    new_fold_anchor: str | None = None

    if engine == "opencode":
        foldable_mids, new_fold_anchor = _opencode_foldable_prefix(db, sid, cutoff, mark_message_id)
        for table, clock in (("calls", "timestamp"), ("turns", "at"), ("tool_calls", "started_at")):
            candidates = [
                dict(r)
                for r in db.execute(
                    f"SELECT {SELECTED[table]} FROM {table} "
                    f"WHERE session_id=? AND {clock}<? AND is_final=1 AND order_closed=1",
                    (sid, cutoff),
                )
            ]
            selected = []
            for r in candidates:
                mid = r.get("message_id")
                if mid is None:
                    # Legacy/message-less OpenCode rows fold only when no open row blocks and strictly aged.
                    selected.append(r)
                elif mid in foldable_mids:
                    selected.append(r)
            rows[table] = selected
    else:
        for table, clock in (("calls", "timestamp"), ("turns", "at"), ("tool_calls", "started_at")):
            rows[table] = [
                dict(r)
                for r in db.execute(
                    f"SELECT {SELECTED[table]} FROM {table} "
                    f"WHERE session_id=? AND {clock}<? AND is_final=1 AND order_closed=1",
                    (sid, cutoff),
                )
            ]

    for table, limit in (("tap_observations", cutoff), ("refusals", refusals_cutoff)):
        clock = CLOCKS[table]
        owner = "(session_id=? OR session_id IS NULL)" if sid == ORPHAN else "session_id=?"
        rows[table] = [
            dict(r)
            for r in db.execute(
                f"SELECT {SELECTED[table]} FROM {table} WHERE {owner} AND {clock}<?",
                (sid, limit),
            )
        ]
    return rows, new_fold_anchor


def _reading_deletes(db, now: float) -> dict[str, list[int]]:
    """Keep six-hour cell edges past 45 days and past each window source's committed until mark."""
    base_cutoff = now - READINGS_HORIZON_DAYS * DAY
    found: dict[str, list[int]] = {}
    for table, (clock, keys, until_key) in READINGS.items():
        cutoff = _window_cutoff(db, base_cutoff, until_key)
        rows = db.execute(
            f"""SELECT rowid FROM (
                SELECT rowid,{clock},
                       row_number() OVER (PARTITION BY {keys},CAST({clock}/21600 AS INTEGER)
                                          ORDER BY {clock},rowid) AS first_n,
                       row_number() OVER (PARTITION BY {keys},CAST({clock}/21600 AS INTEGER)
                                          ORDER BY {clock} DESC,rowid DESC) AS last_n
                FROM {table} WHERE {clock}<?
            ) WHERE first_n>1 AND last_n>1""",
            (cutoff,),
        )
        found[table] = [r[0] for r in rows]
    if found.get("quota_readings"):
        quota_cutoff = _window_cutoff(db, base_cutoff, QUOTA_UNTIL_KEY)
        ids = found["quota_readings"]
        recent = {
            r[0]
            for r in db.execute(
                """SELECT q.rowid FROM quota_readings q JOIN quota_samples s ON s.reading_id=q.id
                   WHERE q.rowid IN (SELECT value FROM json_each(?)) AND s.sampled_at>=?""",
                (json.dumps(ids), quota_cutoff),
            )
        }
        ids = found["quota_readings"] = [rid for rid in ids if rid not in recent]
        samples = {
            r[0]
            for r in db.execute(
                """SELECT rowid FROM quota_samples WHERE sampled_at<?
                   AND reading_id IN (SELECT id FROM quota_readings WHERE rowid IN (SELECT value FROM json_each(?)))""",
                (quota_cutoff, json.dumps(ids)),
            )
        }
        found["quota_samples"] = sorted(samples | set(found["quota_samples"]))
    return found


def _bucket(buckets, session, at, *, provider=None, model=None, account=None):
    key = (
        at // DAY * DAY,
        provider or session.get("provider") or "",
        model or session.get("model") or "",
        session.get("program_root") or "",
        session.get("seat_role") or "",
        account or "",
    )
    if key not in buckets:
        buckets[key] = {
            **dict(zip(DAILY_KEYS, key)),
            **dict.fromkeys(DAILY_SUMS, 0),
            **dict.fromkeys(DAILY_COSTS, None),
            "narrow_calls": [],
            "refusal_counts": {},
        }
    return buckets[key]


def _edge(bucket, key, value, pick) -> None:
    if value is not None:
        bucket[key] = value if bucket.get(key) is None else pick(bucket[key], value)


def _merge_daily(db, bucket) -> None:
    key = tuple(bucket[k] for k in DAILY_KEYS)
    old = db.execute(
        "SELECT * FROM daily WHERE " + " AND ".join(k + "=?" for k in DAILY_KEYS),
        key,
    ).fetchone()
    if old is not None:
        old = dict(old)
        for name in DAILY_SUMS:
            bucket[name] += old[name]
        for name in DAILY_COSTS:
            values = [v for v in (bucket[name], old[name]) if v is not None]
            bucket[name] = sum(values) if values else None
        for name in ("first_call", "first_allowance", "first_at"):
            _edge(bucket, name, old[name], min)
        for name in ("last_call", "last_allowance", "last_at"):
            _edge(bucket, name, old[name], max)
        bucket["narrow_calls"] = json.loads(old["narrow_calls"]) + bucket["narrow_calls"]
        reasons = Counter(json.loads(old["refusal_counts"]))
        reasons.update(bucket["refusal_counts"])
        bucket["refusal_counts"] = dict(reasons)
    for name in ("narrow_calls", "refusal_counts"):
        bucket[name] = json.dumps(bucket[name], separators=(",", ":"))
    columns = list(DAILY_COLUMNS)
    db.execute(
        "INSERT OR REPLACE INTO daily(" + ",".join(columns) + ") VALUES (" + ",".join("?" for _ in columns) + ")",
        [bucket.get(k) for k in columns],
    )


def _session_engine_and_mark(db, sid: str, session_row: dict) -> tuple[str | None, str | None]:
    ingest = db.execute(
        "SELECT engine, mark_message_id FROM ingest_sessions WHERE session_id=?",
        (sid,),
    ).fetchone()
    if ingest is not None:
        return ingest["engine"], ingest["mark_message_id"]
    backend = session_row.get("backend")
    if backend in ("claude", "opencode", "antigravity"):
        return backend, None
    return None, None


def _fold_session(db, sid: str, cutoff: float, refusals_cutoff: float) -> int:
    session = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if session is None:
        upsert_session(db, {"id": sid})
        session = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    session = dict(session)
    engine, mark_message_id = _session_engine_and_mark(db, sid, session)
    rows, new_fold_anchor = _select_foldable_rows(db, sid, cutoff, refusals_cutoff, engine, mark_message_id)
    count = sum(map(len, rows.values()))
    if not count:
        return 0

    buckets: dict = {}
    first = session["folded_first_call"]
    last = session["folded_last_call"]
    calls = session["folded_call_count"] or 0

    for row in rows["calls"]:
        at = row["timestamp"]
        b = _bucket(buckets, session, at, provider=row["provider"], model=row["model"], account=row["billing_account"])
        unknown = row["usage_known"] == 0
        b["calls"] += 1
        b["unknown_usage"] += int(unknown)
        b["reasoning_null"] += int(row["reasoning"] is None)
        b["unpriced_calls"] += int(row["api_proxy_usd"] is None and row["glm_credits"] is None)
        b["call_tools"] += row["tool_count"] or 0
        b["no_start"] += int(row["model_start"] is None)
        span = (
            row["model_end"] - row["model_start"]
            if row["model_start"] is not None and row["model_end"] is not None
            else None
        )
        b["long_calls"] += int(span is not None and span > 900)
        b["model_seconds"] += max(0, span or 0)
        for name in ("input_uncached", "cache_read", "cache_write", "output", "reasoning"):
            b[name] += row[name] or 0
        b["context_tokens"] += row["context_tokens"] or 0
        b["context_count"] += int(row["context_tokens"] is not None)
        for name in DAILY_COSTS:
            value = row[name]
            if value is not None:
                b[name] = (b[name] or 0) + value
        b["narrow_calls"].append(
            [
                at,
                row["api_proxy_usd"],
                row["usage_known"],
                sum(row[k] or 0 for k in ("input_uncached", "cache_read", "cache_write", "output", "reasoning"))
                if row["provider"] == "xai"
                else None,
            ]
        )
        _edge(b, "first_call", at, min)
        _edge(b, "last_call", at, max)
        _edge(b, "first_at", row["model_start"] if row["model_start"] is not None else at, min)
        _edge(b, "last_at", row["model_end"] if row["model_end"] is not None else at, max)
        if row["usage_known"] == 1 and (row["api_proxy_usd"] is None or row["api_proxy_usd"] > 0):
            _edge(b, "first_allowance", at, min)
            _edge(b, "last_allowance", at, max)
        first = at if first is None else min(first, at)
        last = at if last is None else max(last, at)
        calls += 1

    for table in ("turns", "tool_calls", "tap_observations", "refusals"):
        for row in rows[table]:
            ts = row[CLOCKS[table]]
            if ts is None:
                continue
            b = _bucket(
                buckets,
                session,
                ts,
                provider=row.get("provider") or ("openai" if table == "tap_observations" else None),
                model=row.get("model"),
                account=row.get("account"),
            )
            b[table] += 1
            if table == "tap_observations":
                b["unmatched_tap_count"] += int(row["matched_call"] is None)
            if table == "refusals":
                reason = row["reason"] or row["kind"] or "unknown"
                b["refusal_counts"][reason] = b["refusal_counts"].get(reason, 0) + 1

    for bucket in buckets.values():
        _merge_daily(db, bucket)
    for table in CLOCKS:
        ids = [r["id"] for r in rows[table]]
        if ids:
            db.execute(f"DELETE FROM {table} WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))
    db.execute(
        "UPDATE sessions SET folded_first_call=?, folded_last_call=?, folded_call_count=? WHERE id=?",
        (first, last, calls, sid),
    )
    if engine == "opencode" and new_fold_anchor is not None:
        db.execute(
            "UPDATE ingest_sessions SET fold_anchor_id=? WHERE session_id=?",
            (new_fold_anchor, sid),
        )
    update_session_bounds(db, sid)
    return count


def _live_bytes(db) -> int:
    page = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    return max(0, int((pages - free) * page))


# @beacon[
#   id=usage-db-horizon@fold,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=O(1) order-closed 30-day detail fold: folds strictly final+order-closed rows per population (Claude/Neon) or contiguous pre-open prefix advancing ingest_sessions.fold_anchor_id (OpenCode), thins aged readings past each source until mark, prunes N-5 meter_builds by finished_at under fail-closed config/usage.json meter_build_retention_days, and runs PRAGMA incremental_vacuum.,
# ]
def fold(db, *, now=None, apply: bool = False, config_path: str | Path | None = None) -> dict:
    """Plan by default; apply folds one session per transaction, prunes aged meter_builds, and runs PRAGMA incremental_vacuum."""
    now = time.time() if now is None else float(now)
    meter_days = read_meter_build_retention_days(config_path)
    meter_cutoff = now - meter_days * DAY
    cutoff = now - DETAIL_HORIZON_DAYS * DAY
    refusals_cutoff = _window_cutoff(db, cutoff, REFUSALS_UNTIL_KEY)
    counts = Counter(dict.fromkeys(CLOCKS, 0))
    sessions = _session_ids(db, cutoff, refusals_cutoff)

    for sid in sessions:
        row = db.execute("SELECT backend FROM sessions WHERE id=?", (sid,)).fetchone()
        session_info = dict(row) if row is not None else {}
        engine, mark_message_id = _session_engine_and_mark(db, sid, session_info)
        planned, _anchor = _select_foldable_rows(db, sid, cutoff, refusals_cutoff, engine, mark_message_id)
        for table in CLOCKS:
            counts[table] += len(planned[table])

    thin = _reading_deletes(db, now)
    would_prune_meter_builds = int(
        db.execute("SELECT count(*) FROM meter_builds WHERE finished_at<?", (meter_cutoff,)).fetchone()[0]
    )
    result = {
        "ok": True,
        "applied": False,
        "cutoff": cutoff,
        "would_fold": dict(counts),
        "would_thin": {t: len(ids) for t, ids in thin.items()},
        "would_prune_meter_builds": would_prune_meter_builds,
        "folded_sessions": 0,
        "rows_folded": 0,
        "thinned_rows": 0,
        "pruned_meter_builds": 0,
        "live_bytes_before": _live_bytes(db),
        "error": "",
    }
    if not apply:
        return result

    try:
        for sid in sessions:
            with db:
                n = _fold_session(db, sid, cutoff, refusals_cutoff)
            if n:
                result["folded_sessions"] += 1
                result["rows_folded"] += n
        with db:
            for table, ids in thin.items():
                if ids:
                    result["thinned_rows"] += db.execute(
                        f"DELETE FROM {table} WHERE rowid IN (SELECT value FROM json_each(?))",
                        (json.dumps(ids),),
                    ).rowcount
            result["pruned_meter_builds"] = prune_meter_builds(db, now=now, config_path=config_path)
        if db.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("VACUUM")
        db.execute("PRAGMA incremental_vacuum").fetchall()
        result["live_bytes_after"] = _live_bytes(db)
        result["applied"] = True
        state_put(db, "horizon_last_day", datetime.fromtimestamp(now, timezone.utc).date().isoformat())
        db.commit()
        _status(db, result, now)
        return result
    except Exception as error:
        db.rollback()
        result.update(ok=False, error=f"{type(error).__name__}: {error}")
        _status(db, result, now)
        raise


def run_daily(db, *, now=None, config_path: str | Path | None = None):
    """Run the UTC daily fold + meter_builds retention + incremental_vacuum once per UTC day."""
    now = time.time() if now is None else float(now)
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    if state_get(db, "horizon_last_day") == day:
        return None
    if config_path is None:
        return fold(db, now=now, apply=True)
    return fold(db, now=now, apply=True, config_path=config_path)
