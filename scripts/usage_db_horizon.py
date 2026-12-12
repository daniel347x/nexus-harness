"""The usage ledger's daily detail fold. Source stores are never written.

Each session's aggregates, deletes and folded_through mark commit together.
The first live pass waits for the App's reader commit, then latches that proof.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.request import urlopen
import uuid

from usage_db_store import (DAILY_COLUMNS, DAILY_COSTS, DAILY_KEYS, DAILY_SUMS,
                            state_get, state_put, update_session_bounds, upsert_session)

DAY = 86400
READER_SEAM_COMMIT = "dc0212d95dcb2c02d9be31ac23aa0b1ed6f50c9d"
ORPHAN = "unattributed:usage"
CLOCKS = {"calls": "timestamp", "turns": "at", "tool_calls": "started_at",
          "tap_observations": "timestamp", "refusals": "timestamp"}
READINGS = {
    "quota_readings": ("observed_at", "provider,account,window,status,source,unit,"
                       "(used_percent IS NULL),(remaining IS NULL)"),
    "chatgpt_login_observations": ("observed_at", "credential_id,category,model"),
    "quota_samples": ("sampled_at", "reading_id,source"),
}
SELECTED = {
    "calls": "*", "turns": "id,at", "tool_calls": "id,started_at",
    "tap_observations": "id,timestamp,model,matched_call",
    "refusals": "id,timestamp,provider,model,account,reason,kind",
}


@contextmanager
def build_lock(path):
    """The same per-ledger lock for the build and an explicit applied horizon."""
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".build.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _app_has_readers():
    """Only the first live pass asks the App which published commit it loaded."""
    from published_source import stable_entry
    try:
        with urlopen("http://127.0.0.1:9911/api/pane-quiet", timeout=5) as response:
            payload = json.load(response)
        commit = (payload.get("companion_source") or {}).get("commit")
        if not isinstance(commit, str) or len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
            return False
        root = Path(stable_entry("scripts/oc.sh", origin=__file__)).parent.parent
        result = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor",
                                 READER_SEAM_COMMIT, commit], capture_output=True, timeout=10)
        return result.returncode == 0
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return False


def _status(db, result, now):
    # The canonical ledger's sibling is the census contract path. A copy or
    # fixture has its own sibling, so it never publishes into live census state.
    path = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent / "usage-horizon/status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {key: result[key] for key in ("ok", "folded_sessions", "folded_rows", "thinned_rows", "error")}
    value["at"] = datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z")
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(value, separators=(",", ":")) + "\n", encoding="utf-8")
    temp.replace(path)


def _have(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _session_ids(db, cutoff):
    query = " UNION ".join(f"SELECT coalesce(session_id,?) FROM {table} WHERE {clock}<?"
                           for table, clock in CLOCKS.items())
    args = tuple(value for _ in CLOCKS for value in (ORPHAN, cutoff))
    return [r[0] for r in db.execute(query + " ORDER BY 1", args)]


def _session_rows(db, table, sid, mark, cutoff):
    clock = CLOCKS[table]
    # A parameterized false OR prevents SQLite from using the session index
    # on NOT NULL tables. Only the two nullable stores need the orphan branch.
    owner = "(session_id=? OR session_id IS NULL)" if (
        sid == ORPHAN and table in ("tap_observations", "refusals")) else "session_id=?"
    where = owner + " AND " + clock + "<?"
    args = [sid, cutoff]
    if mark is not None:
        where += f" AND {clock}>=?"
        args.append(mark)
    return [dict(r) for r in db.execute(f"SELECT {SELECTED[table]} FROM {table} WHERE {where}", args)]


def _reading_deletes(db, now):
    """Keep cell edges per reading identity, validity and source, including the last valid stale-meter anchor."""
    found = {}
    for table, (clock, keys) in READINGS.items():
        if not _have(db, table):
            found[table] = []
            continue
        rows = db.execute(f"""SELECT rowid FROM (
            SELECT rowid,{clock},
                   row_number() OVER (PARTITION BY {keys},CAST({clock}/21600 AS INTEGER)
                                      ORDER BY {clock},rowid) AS first_n,
                   row_number() OVER (PARTITION BY {keys},CAST({clock}/21600 AS INTEGER)
                                      ORDER BY {clock} DESC,rowid DESC) AS last_n
            FROM {table} WHERE {clock}<?
        ) WHERE first_n>1 AND last_n>1""", (now - 45 * DAY,))
        found[table] = [r[0] for r in rows]
    if _have(db, "quota_samples") and found.get("quota_readings"):
        ids = found["quota_readings"]
        recent = {r[0] for r in db.execute("""
            SELECT q.rowid FROM quota_readings q JOIN quota_samples s ON s.reading_id=q.id
            WHERE q.rowid IN (SELECT value FROM json_each(?)) AND s.sampled_at>=?""",
            (json.dumps(ids), now - 45 * DAY))}
        ids = found["quota_readings"] = [rid for rid in ids if rid not in recent]
        samples = {r[0] for r in db.execute("""
            SELECT rowid FROM quota_samples WHERE sampled_at<?
            AND reading_id IN (SELECT id FROM quota_readings WHERE rowid IN (SELECT value FROM json_each(?)))""",
            (now - 45 * DAY, json.dumps(ids)))}
        found["quota_samples"] = sorted(samples | set(found["quota_samples"]))
    return found


def _claude_prune(db, cutoff, *, apply=False):
    """Only proven-gone, old transcript files authorize bookkeeping removal."""
    counts = Counter()
    if not _have(db, "claude_ingest_files"):
        return counts
    files = [r[0] for r in db.execute("SELECT path FROM claude_ingest_files WHERE mtime_ns<?",
                                     (cutoff * 1_000_000_000,)) if not Path(r[0]).exists()]
    if not files:
        return counts
    # File lists and response ids are bound through JSON rather than SQL's
    # variable ceiling. A live or younger copy keeps all of its shared responses.
    encoded = json.dumps(files)
    mids = [r[0] for r in db.execute("""
        SELECT mid FROM claude_ingest_responses r WHERE at<?
        AND first_file IN (SELECT value FROM json_each(?))
        AND NOT EXISTS (SELECT 1 FROM claude_ingest_claims c WHERE c.mid=r.mid
                        AND c.file NOT IN (SELECT value FROM json_each(?)))""", (cutoff, encoded, encoded))]
    operations = [
        ("claude_ingest_claims", "file IN (SELECT value FROM json_each(?))", encoded),
        ("claude_ingest_responses", "mid IN (SELECT value FROM json_each(?))", json.dumps(mids)),
        ("claude_ingest_timings", "mid IN (SELECT value FROM json_each(?))", json.dumps(mids)),
        ("claude_ingest_session_calls", "call_id IN (SELECT 'claude:'||value FROM json_each(?))", json.dumps(mids)),
        ("claude_ingest_files", "path IN (SELECT value FROM json_each(?))", encoded),
    ]
    for table, where, arg in operations:
        counts[table] = db.execute(f"SELECT count(*) FROM {table} WHERE {where}", (arg,)).fetchone()[0]
        if apply:
            db.execute(f"DELETE FROM {table} WHERE {where}", (arg,))
    return counts


def _bucket(buckets, session, at, *, provider=None, model=None, account=None):
    key = (at // DAY * DAY, provider or session.get("provider") or "",
           model or session.get("model") or "", session.get("program_root") or "",
           session.get("seat_role") or "", account or "")
    if key not in buckets:
        buckets[key] = {**dict(zip(DAILY_KEYS, key)), **dict.fromkeys(DAILY_SUMS, 0),
                        **dict.fromkeys(DAILY_COSTS, None), "narrow_calls": [], "refusal_counts": {}}
    return buckets[key]


def _edge(bucket, key, value, pick):
    if value is not None:
        bucket[key] = value if bucket.get(key) is None else pick(bucket[key], value)


def _merge_daily(db, bucket):
    key = tuple(bucket[k] for k in DAILY_KEYS)
    old = db.execute("SELECT * FROM daily WHERE " + " AND ".join(k + "=?" for k in DAILY_KEYS), key).fetchone()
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
    db.execute("INSERT OR REPLACE INTO daily(" + ",".join(columns) + ") VALUES (" +
               ",".join("?" for _ in columns) + ")", [bucket.get(k) for k in columns])


def _fold_session(db, sid, cutoff):
    session = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if session is None:
        upsert_session(db, {"id": sid})
        session = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    session = dict(session)
    mark = session["folded_through"]
    rows = {table: _session_rows(db, table, sid, mark, cutoff) for table in CLOCKS}
    count = sum(map(len, rows.values()))
    if not count:
        return 0
    buckets = {}
    first, last, calls = session["folded_first_call"], session["folded_last_call"], session["folded_call_count"]
    for row in rows["calls"]:
        at = row["timestamp"]
        b = _bucket(buckets, session, at, provider=row["provider"], model=row["model"], account=row["billing_account"])
        unknown = (row["usage_known"] == 0
                   or (row["source"] == "opencode" and (row["finish"] is None or row["duration_ms"] is None))
                   or (row["source"] == "claude" and row["finish"] is None))
        b["calls"] += 1
        b["unknown_usage"] += int(unknown)
        b["reasoning_null"] += int(row["reasoning"] is None)
        b["unpriced_calls"] += int(row["api_proxy_usd"] is None and row["glm_credits"] is None)
        b["call_tools"] += row["tool_count"] or 0
        b["no_start"] += int(row["model_start"] is None)
        span = (row["model_end"] - row["model_start"]
                if row["model_start"] is not None and row["model_end"] is not None else None)
        b["long_calls"] += int(span is not None and span > 900)
        b["model_seconds"] += max(0, span or 0)
        # Preserve reported scalars without promoting an unfinished call to
        # final usage. Its unknown count is separate from its recorded values.
        for name in ("input_uncached", "cache_read", "cache_write", "output", "reasoning"):
            b[name] += row[name] or 0
        b["context_tokens"] += row["context_tokens"] or 0
        b["context_count"] += int(row["context_tokens"] is not None)
        for name in DAILY_COSTS:
            value = row[name]
            if value is not None:
                b[name] = (b[name] or 0) + value
        b["narrow_calls"].append([at, row["api_proxy_usd"], row["usage_known"],
                                  sum(row[k] or 0 for k in ("input_uncached", "cache_read", "cache_write", "output", "reasoning"))
                                  if row["provider"] == "xai" else None])
        _edge(b, "first_call", at, min)
        _edge(b, "last_call", at, max)
        _edge(b, "first_at", row["model_start"] if row["model_start"] is not None else at, min)
        _edge(b, "last_at", row["model_end"] if row["model_end"] is not None else at, max)
        if row["usage_known"] == 1 and (row["api_proxy_usd"] is None or row["api_proxy_usd"] > 0):
            _edge(b, "first_allowance", at, min)
            _edge(b, "last_allowance", at, max)
        first, last, calls = at if first is None else min(first, at), at if last is None else max(last, at), calls + 1
    for table in ("turns", "tool_calls", "tap_observations", "refusals"):
        for row in rows[table]:
            b = _bucket(buckets, session, row[CLOCKS[table]],
                        provider=row.get("provider") or ("openai" if table == "tap_observations" else None),
                        model=row.get("model"), account=row.get("account"))
            b[table] += 1
            if table == "tap_observations":
                b["unmatched_tap_count"] += int(row["matched_call"] is None)
            if table == "refusals":
                reason = row["reason"] or row["kind"] or "unknown"
                b["refusal_counts"][reason] = b["refusal_counts"].get(reason, 0) + 1
    for bucket in buckets.values():
        _merge_daily(db, bucket)
    for table, clock in CLOCKS.items():
        ids = [r["id"] for r in rows[table]]
        db.execute(f"DELETE FROM {table} WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))
    db.execute("""UPDATE sessions SET folded_through=?,folded_first_call=?,folded_last_call=?,folded_call_count=?
                  WHERE id=?""", (cutoff, first, last, calls, sid))
    update_session_bounds(db, sid)
    return count


def _estimate(db, counts):
    page = db.execute("PRAGMA page_size").fetchone()[0]
    live = (db.execute("PRAGMA page_count").fetchone()[0] - db.execute("PRAGMA freelist_count").fetchone()[0]) * page
    saving = 0
    try:
        for table, n in counts.items():
            total = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            size = db.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN "
                              "(SELECT name FROM sqlite_master WHERE tbl_name=?)", (table,)).fetchone()[0]
            if total:
                saving += size * n / total
    except sqlite3.OperationalError:
        pass
    return max(0, int(live - saving))


# @beacon[
#   id=usage-db-horizon@fold,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Daily 30-day detail fold: one session transaction adds daily totals, deletes detail and advances its sole mark. Preserves exact quota witnesses and the fixed demand derivation, thins old readings to six-hour cell edges, publishes census status and reclaims pages; only the first live pass waits for the App's loaded reader commit.,
# ]
def fold(db, *, now=None, apply=False):
    """Plan by default; callers of an applied pass hold the build's per-ledger lock."""
    now = time.time() if now is None else now
    cutoff = now - 30 * DAY
    counts = Counter(dict.fromkeys(CLOCKS, 0))
    sessions = _session_ids(db, cutoff)
    for sid in sessions:
        row = db.execute("SELECT folded_through FROM sessions WHERE id=?", (sid,)).fetchone()
        for table in CLOCKS:
            counts[table] += len(_session_rows(db, table, sid, row[0] if row else None, cutoff))
    thin = _reading_deletes(db, now)
    prune = _claude_prune(db, cutoff)
    result = {"ok": True, "applied": False, "cutoff": cutoff, "would_fold": dict(counts),
              "would_thin": {t: len(ids) for t, ids in thin.items()}, "would_prune": dict(prune),
              "folded_sessions": 0, "folded_rows": 0, "thinned_rows": 0, "error": "",
              "expected_live_bytes_after": _estimate(db, counts + Counter({t: len(ids) for t, ids in thin.items()})),
              "bytes_estimate": "Current live pages less proportional retired table and index pages; new daily cells are additional"}
    if not apply:
        return result
    try:
        if state_get(db, "horizon_live_at") is None:
            if not _app_has_readers():
                result["waiting_for"] = "The App has not loaded the reader seam commit"
                _status(db, result, now)
                return result
            # The fixed derivation must be captured before the first row leaves.
            if state_get(db, "allocator:demand_derivation") is None:
                from allocator_telemetry import derive_demand_language
                state_put(db, "allocator:demand_derivation", derive_demand_language(db))
            state_put(db, "horizon_live_at", datetime.fromtimestamp(now, timezone.utc).isoformat())
            db.commit()
        for sid in sessions:
            with db:
                n = _fold_session(db, sid, cutoff)
            if n:
                result["folded_sessions"] += 1
                result["folded_rows"] += n
        with db:
            for table, ids in thin.items():
                if ids:
                    result["thinned_rows"] += db.execute(
                        f"DELETE FROM {table} WHERE rowid IN (SELECT value FROM json_each(?))", (json.dumps(ids),)).rowcount
            result["pruned_rows"] = dict(_claude_prune(db, cutoff, apply=True))
        if state_get(db, "horizon_compacted_at") is None:
            # Conversion to mode 2 is itself durable evidence of the one
            # completed VACUUM if a crash preceded its bookkeeping commit.
            if db.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
                db.execute("VACUUM")
            state_put(db, "horizon_compacted_at", datetime.fromtimestamp(now, timezone.utc).isoformat())
            db.commit()
        db.execute("PRAGMA incremental_vacuum").fetchall()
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


def run_daily(db, *, now=None):
    """The build's UTC daily cadence; fold marks remain the only retirement progress."""
    now = time.time() if now is None else now
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    if state_get(db, "horizon_last_day") == day:
        return None
    result = fold(db, now=now, apply=True)
    state_put(db, "horizon_last_day", day)
    db.commit()
    return result
