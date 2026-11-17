"""The refusal log: every provider refusal as one event row in the usage ledger.

A refusal is the truest signal a pool gives: a used-up window, a concurrency cap nobody
published, a provider's risk control. One row per refusal event, loaded incrementally with a
cursor per source:

- ``ingest_proxy_log``: the payload proxy's request log (``requests.jsonl`` and its one rotated
  copy). Every 429/402/401/403 on any route, and every body-read refusal on the kimi, zai and go
  routes — whether the proxy recovered by retrying (``retried`` carries the attempts and total
  wait) or passed the refusal through. Timestamps come from the record's ``observed_at_ms`` (UTC
  epoch ms); the ``ts`` string is local time and only a fallback.
- ``ingest_error_parts``: OpenCode's stored error parts, the same ``session_message`` errors that
  feed ``calls.error_code``. The refusals that reached OpenCode, with the provider's own code read
  from the stored response body.
- ``ingest_guard_journal``: ``oc_backend.quota_guard``'s journal (``seat-refusals.jsonl``) — a
  Claude launch refused for Max quota (exit 6) or the seat cap (exit 7). Rows before the journal
  existed do not exist anywhere; the guard printed its refusal and left no trace.

A refusal both the proxy and OpenCode saw is one row: the later source folds into the earlier
one (matched by session, provider and a 10 s window), keeping the proxy's retry evidence and the
error part's provider code. ``seat_failed`` is re-derived on every build from the calls table:
1 when the session made no further call (a call within 5 s of the refusal is the refused call
itself), 0 when it did, NULL when the session is unknown to the retained sources. Source stores
are never opened writable; a kind is never guessed from a body no source kept.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import time

from oc_backend import GUARD_JOURNAL
from usage_db_store import state_get, state_put, upsert_refusal

PROXY_LOG = (Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
             / "opencode-payload-proxy" / "requests.jsonl")
PROXY_LOG_SCHEMA = 2          # the request-log record schema this loader reads; a greater one resets the cursor
MATCH_WINDOW_S = 10.0         # a refusal the proxy and OpenCode both saw: same session within this many seconds

# The proxy's route names → the provider id stored on calls; single-account Coding Plan routes name
# their own pool. Every other route keeps the account unknown: never today's credential backwards.
ROUTE_PROVIDER = {"anthropic": "anthropic", "openrouter": "openrouter", "google": "google",
                  "moonshotai": "moonshotai", "kimi": "kimi-code-plan-global", "zai": "zai-coding-plan",
                  "go": "opencode-go", "openai": "openai"}
PROVIDER_ROUTE = {v: k for k, v in ROUTE_PROVIDER.items()}
SINGLE_ACCOUNT = {"kimi-code-plan-global": "main", "zai-coding-plan": "main", "opencode-go": "main"}

# The codes to classify (CAST [ap:DDXU5A], the stop signs). Kinds: window_used_up, concurrency,
# risk_control, capacity, auth, claude_guard, other. A code in hand wins; then the provider's
# message; then the proxy's coarse body kind; then the HTTP status.
ZAI_WINDOW_CODES = {"1308", "1310", "1316", "1317", "1318", "1319", "1320", "1321"}   # 5-hour / weekly windows
ZAI_CONCURRENCY_CODES = {"1302"}                                                      # the plan's rate/concurrency limit
ZAI_CAPACITY_CODES = {"1305"}                                                         # overloaded
KIMI_RISK_CONTROL_TEXT = "concurrent request limit"
KIMI_CONCURRENCY_TEXT = "receiving too many requests"
KIMI_CAPACITY_TEXT = "engine is currently overloaded"
GO_WINDOW_TEXT = ("gousagelimiterror", "freeusagelimiterror", "budgetlimiterror", "creditlimitexceeded", "insufficient_quota")
GO_CAPACITY_TEXT = ("at capacity", "prefill_cap_refused", "ttft_admission_refused")
XAI_WINDOW_TEXT = ("quota", "usage limit", "limit exhausted")
CHATGPT_WINDOW_CODES = {"subscription_sharing_usage_limit_exceeded"}
CONTENT_POLICY_TEXT = ("cyber_policy", "content policy", "content filtering", "content_policy", "cybersecurity")
REFUSAL_BODY_MARKERS = GO_WINDOW_TEXT + GO_CAPACITY_TEXT + XAI_WINDOW_TEXT + CONTENT_POLICY_TEXT + (
    KIMI_RISK_CONTROL_TEXT, KIMI_CONCURRENCY_TEXT, KIMI_CAPACITY_TEXT, "fair usage policy",
    "usage limit reached", "subscription_sharing_usage_limit_exceeded", "rate limit", "too many requests")
COARSE_KIND = {"fair_use": "risk_control", "risk_control": "risk_control", "account_limit": "window_used_up",
               "transient": "concurrency", "capacity": "capacity"}

CODE_QUOTED_RE = re.compile(r'"code"\s*:\s*"([^"]+)"')
CODE_NUMBER_RE = re.compile(r'"code"\s*:\s*"?(\d+)')
GO_LABEL_RE = re.compile(r"\[(prefill_cap_refused|ttft_admission_refused)\]")


# @beacon[
#   id=usage-db-refusals@classify_refusal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Classifies one refusal event by the provider's own code (CAST's stop signs: z.ai 1302/1305/1308/1310/1313/1316-1321, Moonshot's messages, Go's typed limits, ChatGPT's usage limit), then its message, then the proxy's coarse body kind, then the HTTP status; unknowns are other, never guessed.,
# ]
def classify_refusal(provider, status=None, code=None, text="", coarse=None):
    """The refusal kind for one refusal event: the provider's own code decides, then its message
    (error parts keep one; proxy lines keep only their coarse kind), then the coarse kind, then
    the HTTP status. ``provider`` takes either spelling (route name or stored provider id)."""
    provider = ROUTE_PROVIDER.get(provider, provider)
    code = str(code) if code is not None else None
    text = (text or "").lower()
    if provider == "zai-coding-plan":
        if code == "1313":
            return "risk_control"
        if code == "1302":
            return "concurrency"
        if code == "1305":
            return "capacity"
        if code in ZAI_WINDOW_CODES:
            return "window_used_up"
        if "fair usage policy" in text:
            return "risk_control"
        if code and re.fullmatch(r"1\d{3}", code):
            return "other"      # z.ai's namespace, not one the CAST classifies: 1113 no balance, 1309/1311/1314/1315 plan
    elif provider in ("kimi-code-plan-global", "moonshotai"):
        if KIMI_RISK_CONTROL_TEXT in text:
            return "risk_control"
        if KIMI_CONCURRENCY_TEXT in text:
            return "concurrency"
        if KIMI_CAPACITY_TEXT in text:
            return "capacity"
    elif provider == "opencode-go":
        marker = (code or "").lower()
        if status == 402 or any(k in marker for k in GO_WINDOW_TEXT) or any(k in text for k in GO_WINDOW_TEXT):
            return "window_used_up"
        if any(k in marker for k in GO_CAPACITY_TEXT) or any(k in text for k in GO_CAPACITY_TEXT):
            return "capacity"
    elif provider == "openai":
        if code in CHATGPT_WINDOW_CODES:
            return "window_used_up"
        if (code and code in CONTENT_POLICY_TEXT) or any(k in text for k in CONTENT_POLICY_TEXT):
            return "risk_control"
        if "usage limit" in text:
            return "window_used_up"
    elif provider == "xai":
        if any(k in text for k in XAI_WINDOW_TEXT):
            return "window_used_up"
    elif provider == "anthropic":
        if "overloaded" in text:
            return "capacity"
    if coarse and coarse in COARSE_KIND:
        return COARSE_KIND[coarse]
    if status == 401 or status == 403:
        return "auth"
    if status == 402:
        return "window_used_up"
    if status == 429:
        return "window_used_up" if code in ZAI_WINDOW_CODES else "concurrency"
    return "other"


def is_refusal_error(error_type, status, body):
    """Whether an OpenCode error part is a provider refusal (the pool said no) and not a bug,
    a dropped connection or an abort: 429/401/402/403 always, other statuses only with a known
    refusal marker in the stored body. Plain 5xx is a provider failure, not a refusal."""
    if error_type in ("aborted", "provider.transport", "provider.internal", "provider.invalid-output"):
        return False
    if status in (429, 401, 402, 403):
        return True
    if status is None:
        return False
    text = (body or "").lower()
    return any(k in text for k in REFUSAL_BODY_MARKERS)


def provider_code_of(body):
    """The provider's own code in a stored response body: its JSON ``code`` field (any error
    object), or Go's typed marker; None when the body names none."""
    text = body or ""
    found = CODE_QUOTED_RE.search(text) or CODE_NUMBER_RE.search(text)
    if found:
        return found.group(1)
    low = text.lower()
    if any(k in low for k in GO_WINDOW_TEXT):
        return "GoUsageLimitError"
    label = GO_LABEL_RE.search(text)
    if label:
        return label.group(1)
    if any(k in low for k in GO_CAPACITY_TEXT):
        return "cell_at_capacity"
    return None


def _log_timestamp(line):
    """One request-log line's UTC epoch seconds: ``observed_at_ms`` when it has one, else the local-time ``ts``."""
    at = line.get("observed_at_ms")
    if isinstance(at, (int, float)) and at > 0:
        return at / 1000
    try:
        return datetime.strptime(line["ts"], "%Y%m%dT%H%M%S%f").astimezone().timestamp()
    except (KeyError, ValueError, TypeError):
        return None


def _proxy_refusal(line):
    """Whether one request-log line is a refusal event, and its coarse evidence: any route's final
    429/402/401/403, or a body kind the proxy read on the kimi/zai/go routes (a recovered transient
    429 included: the pool said no and the proxy's retries are the row's evidence). Returns the
    coarse kind — None when there was none, ``"status"`` when only the final status refused — or
    ``False`` when the line is no refusal event at all."""
    coarse = None
    for field in ("kimi_429", "zai_429"):
        if line.get(field):
            coarse = line[field]
    if line.get("go_refusal"):
        coarse = line["go_refusal"]
    if coarse:
        return coarse
    if line.get("status") in (429, 401, 402, 403):
        return "status"
    return False


def _fold_into(db, row_id, updates, add_source):
    """Fold one observing source's evidence into the row another source already wrote."""
    row = db.execute("SELECT * FROM refusals WHERE id=?", (row_id,)).fetchone()
    if row is None:
        return False
    merged = {k: v for k, v in updates.items() if row[k] is None or k in ("kind", "detail")}
    merged["source"] = row["source"] if add_source in row["source"] else row["source"] + "+" + add_source
    upsert_refusal(db, {**dict(row), **merged})
    return True


def _match_row(db, session_id, provider, at, source_pattern):
    """The one refusal row another source already wrote for this event: same session and provider,
    within the match window; nearest in time."""
    return db.execute("""SELECT * FROM refusals WHERE session_id=? AND provider=? AND source LIKE ?
        AND timestamp BETWEEN ? AND ? ORDER BY ABS(timestamp-?) LIMIT 1""",
                      (session_id, provider, source_pattern, at - MATCH_WINDOW_S, at + MATCH_WINDOW_S, at)).fetchone()


# @beacon[
#   id=usage-db-refusals@ingest_proxy_log,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Streams the payload proxy's request log from byte cursors across its one rotated copy (a renamed file already read as current is not re-read; a greater record schema resets the cursor), stages every new refusal event from its observed_at_ms, and folds into an OpenCode error-part row when one saw the same event first.,
# ]
def ingest_proxy_log(db, path, since, until):
    if not path.exists():
        return {"status": "The proxy request log is unavailable"}
    key = "refusals-proxy:" + str(path)
    stat = path.stat()
    old = state_get(db, key, {})
    cursor = old.get("offset", 0)
    if old.get("inode") != stat.st_ino or cursor > stat.st_size or since < old.get("since", since):
        cursor = 0
    diagnostics = Counter()
    rotated = path.with_suffix(".jsonl.1")
    if rotated.exists():
        rstat = rotated.stat()
        # A rotation renames the file we already read as current: only an inode we have never
        # seen is unread content. The single rotated slot keeps ~40 MB in all.
        if rstat.st_ino not in (old.get("rot_inode"), old.get("inode")):
            _consume_proxy_log(db, rotated, 0, rstat.st_size, since, diagnostics, "rotated_lines")
        old["rot_inode"] = rstat.st_ino
    cursor = _consume_proxy_log(db, path, cursor, stat.st_size, since, diagnostics)
    state = {"offset": cursor, "inode": stat.st_ino, "rot_inode": old.get("rot_inode"),
             "since": min(since, old.get("since", since)), "schema": diagnostics.get("max_schema", old.get("schema", PROXY_LOG_SCHEMA))}
    if diagnostics["max_schema"] > old.get("schema", PROXY_LOG_SCHEMA):
        state["offset"] = 0     # a greater record schema appeared: re-read from the top; upserts dedupe
    state_put(db, key, state)
    return dict(diagnostics)


def _consume_proxy_log(db, path, cursor, size, since, diagnostics, counter="lines"):
    """Read complete request-log lines from ``cursor``, write their refusal events, return the new cursor."""
    with path.open("rb") as stream:
        stream.seek(cursor)
        while stream.tell() < size:
            begin = stream.tell()
            line = stream.readline(size - begin)
            if not line.endswith(b"\n"):
                stream.seek(begin)
                break
            diagnostics[counter] += 1
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
            except ValueError:
                diagnostics["malformed_lines"] += 1
                continue
            schema = row.get("schema", PROXY_LOG_SCHEMA)
            diagnostics["max_schema"] = max(diagnostics.get("max_schema", 0), schema)
            coarse = _proxy_refusal(row)
            if coarse is False:
                continue
            at = _log_timestamp(row)
            if at is None or at < since:
                continue
            route = row.get("route")
            provider = ROUTE_PROVIDER.get(route, route)
            history = row.get("retries") or []
            first_status = next((h.get("status") for h in history if isinstance(h.get("status"), int)), None)
            http_status = first_status or row.get("status")
            kind = classify_refusal(provider, http_status, row.get("refusal_code"), None,
                                    None if coarse == "status" else coarse)
            fields = {"timestamp": at, "provider": provider, "account": SINGLE_ACCOUNT.get(provider),
                      "route": route or None, "http_status": http_status, "provider_code": row.get("refusal_code"),
                      "kind": kind, "session_id": row.get("session") or None, "model": row.get("model"),
                      "retried": int(bool(history)), "retry_attempts": len(history) or None,
                      "retry_wait_s": round(sum(h.get("wait_s") or 0 for h in history), 1) or None,
                      "source": "proxy", "reason": None if coarse == "status" else coarse,
                      "detail": (f"{route or 'unknown route'} "
                                 + (f"body kind {coarse}" if coarse != "status" else f"final status {http_status}")
                                 + (", client hung up" if row.get("client_gone") else ""))[:300]}
            if row.get("exchange_id"):
                fields["id"] = "proxy:" + str(row["exchange_id"])
            else:
                fields["id"] = "proxy:" + hashlib.sha256(line).hexdigest()
            previous = (_match_row(db, fields["session_id"], provider, at, "opencode%")
                        if fields["session_id"] else None)
            if previous is not None:
                # OpenCode stored this event first (its error part carries the code): fold in, keep its row.
                _fold_into(db, previous["id"], {"retried": fields["retried"], "retry_attempts": fields["retry_attempts"],
                                                "retry_wait_s": fields["retry_wait_s"], "route": fields["route"],
                                                "provider_code": fields["provider_code"], "reason": coarse}, "proxy")
                diagnostics["folded_into_opencode"] += 1
                continue
            upsert_refusal(db, fields)
            diagnostics["events"] += 1
        return stream.tell()


# @beacon[
#   id=usage-db-refusals@ingest_error_parts,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Scans OpenCode's stored error parts over the creation-time window with the shared overlap cursor, keeps only provider refusals (429/401/402/403 or a known body marker; transport, aborts and plain 5xx are not refusals), reads the provider's own code from the stored body, and folds into the proxy's row when it saw the same event first.,
# ]
def ingest_error_parts(db, source_path, since, until):
    from usage_db_sources import open_source
    if not Path(source_path).exists():
        return {"status": "The OpenCode source database is unavailable"}
    key = "refusals-errors:" + str(source_path)
    previous = state_get(db, key, {})
    low = max(since, previous.get("until", since) - 300) if previous.get("since", since + 1) <= since else since
    diagnostics = Counter()
    source = open_source(source_path)
    try:
        rows = source.execute("""SELECT id, session_id, time_created,
            json_extract(data,'$.model.providerID') AS provider, json_extract(data,'$.model.id') AS model,
            json_extract(data,'$.error.status') AS status, json_extract(data,'$.error.type') AS error_type,
            json_extract(data,'$.error.message') AS message,
            substr(coalesce(json_extract(data,'$.error.response.body'),''),1,4000) AS body
            FROM session_message WHERE type='assistant' AND json_extract(data,'$.finish')='error'
            AND time_created>=? AND time_created<?""", (int(low * 1000), int(until * 1000))).fetchall()
    finally:
        source.close()
    for row in rows:
        status = row["status"]
        if not isinstance(status, int) or not is_refusal_error(row["error_type"], status, row["body"]):
            continue
        at = row["time_created"] / 1000
        if at < since:
            continue
        provider = row["provider"]
        code = provider_code_of(row["body"])
        kind = classify_refusal(provider, status, code, row["body"])
        fields = {"id": "opencode:" + row["id"], "timestamp": at, "provider": provider,
                  "account": SINGLE_ACCOUNT.get(provider), "route": PROVIDER_ROUTE.get(provider),
                  "http_status": status, "provider_code": code, "kind": kind,
                  "session_id": row["session_id"], "model": row["model"],
                  "retried": None, "retry_attempts": None, "retry_wait_s": None, "source": "opencode",
                  "reason": row["error_type"], "detail": (row["message"] or row["error_type"] or "")[:300]}
        match = _match_row(db, fields["session_id"], provider, at, "proxy%") if fields["session_id"] else None
        if match is not None:
            # The proxy logged this event first (its retries are the evidence): fold in, keep its row.
            _fold_into(db, match["id"], {"provider_code": code, "kind": kind, "http_status": status,
                                         "model": fields["model"],
                                         "detail": (fields["detail"] if not match["detail"]
                                                    else match["detail"] + " · " + fields["detail"])[:300]},
                       "opencode")
            diagnostics["folded_into_proxy"] += 1
            continue
        upsert_refusal(db, fields)
        diagnostics["events"] += 1
    state_put(db, key, {"since": min(since, previous.get("since", since)), "until": max(until, previous.get("until", until))})
    return dict(diagnostics)


# @beacon[
#   id=usage-db-refusals@ingest_guard_journal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Streams oc_backend.quota_guard's refusal journal from a byte cursor, one claude_guard row per refused launch (exit 6 quota, exit 7 seat cap) with the captured account label and the guard's reason; the journal keeps no session because no seat was started.,
# ]
def ingest_guard_journal(db, path, since, until):
    if not path.exists():
        return {"status": "The Claude quota guard has refused no launch since the journal began"}
    key = "refusals-guard:" + str(path)
    stat = path.stat()
    old = state_get(db, key, {})
    cursor = old.get("offset", 0)
    if old.get("inode") != stat.st_ino or cursor > stat.st_size or since < old.get("since", since):
        cursor = 0
    diagnostics = Counter()
    with path.open("rb") as stream:
        stream.seek(cursor)
        while stream.tell() < stat.st_size:
            begin = stream.tell()
            line = stream.readline(stat.st_size - begin)
            if not line.endswith(b"\n"):
                stream.seek(begin)
                break
            try:
                row = json.loads(line)
                at = row["ts"]
                if not isinstance(at, (int, float)):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                diagnostics["malformed_lines"] += 1
                continue
            if at < since:
                continue
            upsert_refusal(db, {"id": "guard:" + hashlib.sha256(line).hexdigest(), "timestamp": at,
                                "provider": "anthropic", "account": row.get("account"), "route": None,
                                "http_status": None, "provider_code": None, "kind": "claude_guard",
                                "session_id": None, "model": None, "retried": None, "retry_attempts": None,
                                "retry_wait_s": None, "seat_failed": None, "source": "claude_guard",
                                "reason": row.get("reason"),
                                "detail": (str(row.get("detail") or "")[:300])})
            diagnostics["events"] += 1
        cursor = stream.tell()
    state_put(db, key, {"offset": cursor, "inode": stat.st_ino, "since": min(since, old.get("since", since))})
    return dict(diagnostics)


# @beacon[
#   id=usage-db-refusals@refresh_seat_failed,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Re-derives seat_failed for every session-bearing refusal from the retained calls: 1 when the session made no further call, 0 when it did, NULL when the session is unknown; runs on every build so a later call that arrived after the refusal was loaded is seen.,
# ]
def refresh_seat_failed(db):
    """Whether the seat then failed: derived, never logged — the session's own calls are the
    evidence. A call within 5 s of the refusal is the refused call itself, not a later one."""
    db.execute("""UPDATE refusals SET seat_failed = CASE
        WHEN NOT EXISTS (SELECT 1 FROM calls c WHERE c.session_id = refusals.session_id) THEN NULL
        WHEN EXISTS (SELECT 1 FROM calls c WHERE c.session_id = refusals.session_id
                     AND c.timestamp > refusals.timestamp + 5) THEN 0
        ELSE 1 END
        WHERE session_id IS NOT NULL""")


# @beacon[
#   id=usage-db-refusals@ingest_refusals,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The build's refusal pass: the proxy request log, the guard journal and OpenCode's error parts, one event row per refusal with cursors per source, then the seat-failed refresh; each source's status is reported on the receipt.,
# ]
def ingest_refusals(db, proxy_log, guard_journal, source_path, since, until):
    receipt = {"proxy": ingest_proxy_log(db, Path(proxy_log), since, until),
               "guard": ingest_guard_journal(db, Path(guard_journal), since, until),
               "opencode_errors": ingest_error_parts(db, source_path, since, until)}
    refresh_seat_failed(db)
    receipt["total"] = db.execute("SELECT count(*) FROM refusals WHERE timestamp>=? AND timestamp<?",
                                  (since, until)).fetchone()[0]
    return receipt
