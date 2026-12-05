#!/usr/bin/env python3
"""Ingest native Claude Code transcript usage into the shared usage ledger.

One provider response is one call, keyed ``claude:<provider message id>``.
Claude repeats a response over several content-block rows, and a fork's
transcript carries its base's conversation above the fork message. This module
therefore reuses ``oc_claude_usage``'s rules unchanged: repeated blocks merge
to each counter's maximum, a response belongs to the session whose own region
made the call, and copied history is charged to its base, never to the fork.
Monthly and admitted annual Max calls use the same ledger. Non-Max routes and
unbound OAuth tokens are skipped; other auth-unverified records stay marked.

Transcripts are streamed from a persisted byte offset, so an unchanged file
costs one stat and only appended bytes are parsed; a partially written last
line waits for its newline. Response maxima and fork boundaries persist across
builds, which makes incremental runs idempotent. Helper tables are prefixed
``claude_ingest_`` and live beside the shared ledger schema.

The host's call-timing sidecar (``claude_headless/call_timing.py``: one line
per primary call, keyed by the same provider message id) is read the same way
and fills a call's ``first_output_ms``, ``streamed_duration_ms`` and
``duration_ms``; a call without a line keeps them NULL.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import time

from oc_claude_usage import (FIELDS, auth_kind, classify, fork_base,
                              fork_message_base, short_title, timestamp, usage_generation)
from usage_db_store import state_get, state_put, upsert_call, upsert_session

# A transcript file older than the requested window by more than this margin
# cannot hold a response inside it; mtimes and row timestamps are written
# together by the host.
OLD_FILE_MARGIN = 3600.0

TABLE_SQL = (
    """CREATE TABLE IF NOT EXISTS claude_ingest_files (
        path TEXT PRIMARY KEY, size INTEGER NOT NULL DEFAULT 0,
        mtime_ns INTEGER NOT NULL DEFAULT 0, offset INTEGER NOT NULL DEFAULT 0,
        lines INTEGER NOT NULL DEFAULT 0, boundary_line INTEGER,
        boundary_base TEXT, base TEXT, last_seen REAL)""",
    """CREATE TABLE IF NOT EXISTS claude_ingest_responses (
        mid TEXT PRIMARY KEY, at REAL, first_sid TEXT, first_agent TEXT,
        model TEXT, effort TEXT, request_id TEXT, response_id TEXT,
        finish TEXT, service_tier TEXT, error_code TEXT,
        input_uncached INTEGER, cache_read INTEGER, cache_write INTEGER,
        output INTEGER, usage_known INTEGER NOT NULL DEFAULT 0,
        tool_ids TEXT, tool_names TEXT, step_index INTEGER,
        first_file TEXT, first_line INTEGER, emitted_at REAL)""",
    """CREATE TABLE IF NOT EXISTS claude_ingest_claims (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, mid TEXT NOT NULL,
        sid TEXT NOT NULL, agent TEXT NOT NULL DEFAULT '',
        copied_base TEXT NOT NULL DEFAULT '', file TEXT NOT NULL DEFAULT '',
        UNIQUE(mid, sid, agent, copied_base, file))""",
    """CREATE TABLE IF NOT EXISTS claude_ingest_session_calls (
        session_id TEXT NOT NULL, call_id TEXT NOT NULL, at REAL NOT NULL,
        PRIMARY KEY (session_id, call_id))""",
    """CREATE TABLE IF NOT EXISTS claude_ingest_sessions (
        session_id TEXT PRIMARY KEY, sid TEXT NOT NULL,
        agent TEXT NOT NULL DEFAULT '', agent_type TEXT, title TEXT)""",
    """CREATE TABLE IF NOT EXISTS claude_ingest_timings (
        mid TEXT PRIMARY KEY, sid TEXT, generation INTEGER,
        requested_at REAL, started_at REAL, ttft_ms REAL,
        first_output_at REAL, stopped_at REAL,
        applied INTEGER NOT NULL DEFAULT 0)""",
)
TIMING_COLUMNS = ("requested_at", "started_at", "ttft_ms", "first_output_at", "stopped_at")

RESPONSE_COLUMNS = (
    "mid", "at", "first_sid", "first_agent", "model", "effort", "request_id",
    "response_id", "finish", "service_tier", "error_code", "input_uncached",
    "cache_read", "cache_write", "output", "usage_known", "tool_ids",
    "tool_names", "step_index", "first_file", "first_line", "emitted_at",
)

PROGRAM_CORE = re.compile(r"\[?ap:([0-9A-Za-z]{6})\]?", re.IGNORECASE)


def _program_root(value):
    """Normalise a recorded program label to the canonical ``[ap:CORE]`` form."""
    if not value:
        return None
    text = str(value).strip()
    found = PROGRAM_CORE.fullmatch(text)
    return f"[ap:{found.group(1).upper()}]" if found else text


def _counts_from(row):
    """Map stored columns back to the source field names used in the merge."""
    return {"input_tokens": row["input_uncached"],
            "cache_read_input_tokens": row["cache_read"],
            "cache_creation_input_tokens": row["cache_write"],
            "output_tokens": row["output"]}


def _load_json_list(value):
    try:
        parsed = json.loads(value) if value else []
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clocks(requested_at, started_at, ttft_ms, first_output_at, stopped_at):
    """A timed call's ledger clocks in ms from its request start.

    The start is the host's arrival of the CLI's ``requesting`` frame, else
    ``message_start``'s arrival less the CLI's own ``ttft_ms`` (a retry after a
    broken stream sends no new ``requesting``). Tools run between calls, so the
    call's completion is its stream end. Anything inconsistent stays unknown.
    The same start and stream end are kept as ``model_start`` / ``model_end``
    (UTC seconds): ``calls.timestamp`` is the response's own clock, not its start.
    """
    start = (requested_at if _number(requested_at) else
             started_at - ttft_ms / 1000 if _number(started_at) and _number(ttft_ms) else None)
    if start is None or not _number(stopped_at) or stopped_at < start:
        return {}
    streamed = round((stopped_at - start) * 1000)
    clocks = {"streamed_duration_ms": streamed, "duration_ms": streamed,
              "model_start": start, "model_end": stopped_at}
    if _number(first_output_at) and start <= first_output_at <= stopped_at:
        clocks["first_output_ms"] = round((first_output_at - start) * 1000)
    return clocks


class _ClaudeIngest:
    """One incremental pass over the native transcript tree."""

    def __init__(self, db, projects, records, since, until, timings=None):
        self.db = db
        self.projects = Path(projects)
        self.timings = Path(timings) if timings is not None else None
        self.timing_pending = set()
        self.records = records or {}
        self.since = float(since)
        self.until = float(until)
        self.diagnostics = Counter()
        self.files = {}
        self.responses = {}
        self.claims = {}
        self.affected = set()
        self.new_claims = []
        self.meta_cache = {}
        self.titles = {}
        self.session_latest = {}
        self._tables()

    # ------------------------------------------------------------------ storage

    def _tables(self):
        for statement in TABLE_SQL:
            self.db.execute(statement)
        self.db.execute("CREATE INDEX IF NOT EXISTS claude_ingest_claims_mid "
                        "ON claude_ingest_claims(mid)")
        self.db.execute("CREATE INDEX IF NOT EXISTS claude_ingest_timings_pending "
                        "ON claude_ingest_timings(applied, stopped_at)")

    def _load_files(self):
        self.files = {
            row[0]: {"size": row[1], "mtime_ns": row[2], "offset": row[3],
                     "lines": row[4], "boundary_line": row[5],
                     "boundary_base": row[6], "base": row[7]}
            for row in self.db.execute(
                "SELECT path,size,mtime_ns,offset,lines,boundary_line,"
                "boundary_base,base FROM claude_ingest_files")
        }

    def _save_file(self, path, state):
        values = [path, state["size"], state["mtime_ns"], state["offset"],
                  state["lines"], state["boundary_line"],
                  state["boundary_base"], state["base"], time.time()]
        self.db.execute(
            "INSERT INTO claude_ingest_files(path,size,mtime_ns,offset,lines,"
            "boundary_line,boundary_base,base,last_seen) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET size=excluded.size,"
            "mtime_ns=excluded.mtime_ns,offset=excluded.offset,"
            "lines=excluded.lines,boundary_line=excluded.boundary_line,"
            "boundary_base=excluded.boundary_base,base=excluded.base,"
            "last_seen=excluded.last_seen", values)

    def _load_response(self, mid):
        row = self.db.execute(
            "SELECT " + ",".join(RESPONSE_COLUMNS) +
            " FROM claude_ingest_responses WHERE mid=?", (mid,)).fetchone()
        if row is None:
            return None
        response = dict(zip(RESPONSE_COLUMNS, row))
        response["tool_ids"] = _load_json_list(response["tool_ids"])
        response["tool_names"] = _load_json_list(response["tool_names"])
        complete = all(response[key] is not None for key in
                       ("input_uncached", "cache_read", "cache_write", "output"))
        if response["usage_known"] and complete:
            response["counts"] = _counts_from(response)
        else:
            response["usage_known"] = 0
            response["counts"] = None
        self.responses[mid] = response
        return response

    def _new_response(self, mid, block):
        response = {key: None for key in RESPONSE_COLUMNS}
        response.update(mid=mid, first_sid=block["sid"],
                        first_agent=block["agent"], first_file=block["file"],
                        first_line=block["line"], tool_ids=[], tool_names=[],
                        usage_known=0, counts=None)
        self.responses[mid] = response
        return response

    def _load_claims(self, mid):
        self.claims[mid] = [
            (row[0], row[1], row[2], row[3]) for row in self.db.execute(
                "SELECT sid,agent,copied_base,file FROM claude_ingest_claims "
                "WHERE mid=? ORDER BY seq", (mid,))
        ]
        return self.claims[mid]

    # ------------------------------------------------------------------- reading

    def _meta_for(self, sid, agent, path, child):
        key = (sid, agent)
        if key in self.meta_cache:
            return self.meta_cache[key]
        meta = {}
        candidates = []
        if agent:
            if child:
                candidates.append(path.with_suffix(".meta.json"))
            else:
                candidates.append(path.parent / path.stem / "subagents" /
                                  f"agent-{agent}.meta.json")
        for candidate in candidates:
            try:
                meta = json.loads(candidate.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
                break
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                self.diagnostics["unreadable_agent_metadata"] += 1
                break
        if agent and not meta:
            self.diagnostics["missing_agent_metadata"] += 1
        self.meta_cache[key] = meta
        return meta

    def _remember_session_text(self, session_id, sid, agent, title, agent_type=None):
        if not title and not agent_type:
            return
        if title:
            self.titles[session_id] = title
        self.db.execute(
            "INSERT INTO claude_ingest_sessions(session_id,sid,agent,agent_type,title) "
            "VALUES (?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
            "agent_type=coalesce(excluded.agent_type,agent_type),"
            "title=coalesce(excluded.title,title)",
            (session_id, sid, agent, agent_type, title))

    def scan_file(self, path, retry=False):
        key = str(path)
        try:
            stat = path.stat()
        except OSError:
            self.diagnostics["unreadable_transcript_files"] += 1
            return
        old = self.files.get(key)
        if old is not None:
            if stat.st_size == old["size"] and old["offset"] == old["size"]:
                self.diagnostics["files_skipped_unchanged"] += 1
                return
        elif stat.st_mtime < self.since - OLD_FILE_MARGIN:
            self.diagnostics["files_skipped_old"] += 1
            return

        child = path.parent.name == "subagents"
        file_sid = path.parents[1].name if child else path.stem
        file_agent = path.stem.removeprefix("agent-") if child else ""
        record = self.records.get(file_sid) or {}
        base = fork_base(record) or (old or {}).get("base")
        launch = record.get("first_launched_at")
        launched = (launch if base and isinstance(launch, (int, float))
                    and not isinstance(launch, bool) else None)
        boundary = None
        boundary_base = (old or {}).get("boundary_base")
        if old is not None and old["boundary_line"] is not None:
            boundary = old["boundary_line"]
            base = base or boundary_base
        offset = old["offset"] if old else 0
        line_no = old["lines"] if old else 0
        if old is not None and stat.st_size < offset:
            self._forget_claims(key)
            offset, line_no = 0, 0
            boundary, boundary_base = None, None
            self.diagnostics["files_reset"] += 1

        meta = self._meta_for(file_sid, file_agent, path, child) if child else {}
        pending = []
        boundary_found = False
        start_offset, start_line = offset, line_no
        try:
            with path.open("rb") as stream:
                stream.seek(offset)
                while stream.tell() < stat.st_size:
                    raw = stream.readline(stat.st_size - stream.tell())
                    if not raw:
                        break
                    if not raw.endswith(b"\n"):
                        break  # a writer's unfinished last line: leave it for next time
                    line_no += 1
                    offset += len(raw)
                    interesting = (b'"assistant"' in raw or
                                   b'"custom-title"' in raw or
                                   (b'"user"' in raw and b"You are a FORK" in raw))
                    if not interesting:
                        continue
                    try:
                        row = json.loads(raw)
                    except (ValueError, UnicodeDecodeError):
                        self.diagnostics["malformed_json_lines"] += 1
                        continue
                    if not isinstance(row, dict):
                        self.diagnostics["non_object_lines"] += 1
                        continue
                    sid = row.get("sessionId") or file_sid
                    kind = row.get("type")
                    if kind == "custom-title":
                        title = short_title(row.get("customTitle"))
                        self._remember_session_text(f"cc-{sid}", sid, "", title)
                        continue
                    if kind == "user" and boundary is None and not child:
                        own = fork_message_base(row, file_sid)
                        if own:
                            boundary, boundary_found = line_no, True
                            base = base or own
                        continue
                    if kind != "assistant":
                        continue
                    message = row.get("message") or {}
                    from allocator_providers import model_family_known
                    model = message.get("model") or ""
                    if model_family_known(model) != "claude":
                        self.diagnostics["non_claude_assistant_lines"] += 1
                        continue
                    at = timestamp(row.get("timestamp"))
                    if at is None:
                        self.diagnostics["assistant_lines_without_timestamp"] += 1
                        continue
                    agent = row.get("agentId") or file_agent
                    if row.get("isSidechain") and not agent:
                        agent = "unknown-sidechain"
                    if agent and (file_sid, agent) not in self.meta_cache:
                        self._meta_for(file_sid, agent, path, child)
                    mid = message.get("id") or row.get("requestId") or row.get("uuid")
                    if not mid:
                        self.diagnostics["assistant_lines_without_identity"] += 1
                        continue
                    usage = message.get("usage")
                    valid = (isinstance(usage, dict) and all(
                        isinstance(usage.get(k), int) and
                        not isinstance(usage[k], bool) and usage[k] >= 0
                        for k in FIELDS))
                    tools, seen = [], set()
                    content = message.get("content")
                    for index, part in enumerate(content if isinstance(content, list) else ()):
                        if not isinstance(part, dict) or part.get("type") != "tool_use":
                            continue
                        tool_id = part.get("id") or f"{row.get('uuid') or mid}:{index}"
                        if tool_id in seen:
                            continue
                        seen.add(tool_id)
                        tools.append((tool_id, part.get("name") or "unknown"))
                    pending.append({
                        "mid": mid, "sid": sid, "agent": agent,
                        "at": at.timestamp(), "request": row.get("requestId"),
                        "response_id": message.get("id"),
                        "counts": {k: usage[k] for k in FIELDS} if valid else None,
                        "model": model,
                        "effort": row.get("effort") or row.get("perTurnEffort"),
                        "finish": message.get("stop_reason"),
                        "tier": usage.get("service_tier") if valid else None,
                        "error": self._error_code(row, message),
                        "tools": tools, "line": line_no, "file": key,
                        "child": child,
                    })
        except OSError:
            self.diagnostics["unreadable_transcript_files"] += 1
            return

        if boundary_found and old is not None and old["offset"] > 0 \
                and old["boundary_line"] is None and not retry:
            # The fork message arrived after we had already consumed the copied
            # head. Rebuild this file's claims from zero with the boundary known.
            self._forget_claims(key)
            self.files.pop(key, None)
            self.diagnostics["late_fork_rescans"] += 1
            return self.scan_file(path, retry=True)

        for block in pending:
            copied = None
            if base and (block["line"] < boundary if boundary is not None else
                         launched is not None and block["at"] < launched):
                copied = base
                self.diagnostics["copied_response_blocks"] += 1
            self._merge(block, copied)
        if base and (boundary is not None or launched is not None):
            self.diagnostics["fork_boundaries"] += 1

        self.files[key] = {
            "size": offset, "mtime_ns": stat.st_mtime_ns, "offset": offset,
            "lines": line_no, "boundary_line": boundary,
            "boundary_base": boundary_base, "base": base,
        }
        self._save_file(key, self.files[key])
        self.diagnostics["files_scanned"] += 1
        self.diagnostics["bytes_read"] += offset - start_offset
        self.diagnostics["lines_read"] += line_no - start_line

    @staticmethod
    def _error_code(row, message):
        if row.get("isApiErrorMessage"):
            return "api_error"
        if message.get("stop_reason") == "refusal":
            return "refusal"
        error = row.get("error")
        return str(error)[:120] if isinstance(error, str) and error else None

    def _forget_claims(self, file_key):
        mids = {row[0] for row in self.db.execute(
            "SELECT DISTINCT mid FROM claude_ingest_claims WHERE file=?", (file_key,))}
        self.affected |= mids
        self.db.execute("DELETE FROM claude_ingest_claims WHERE file=?", (file_key,))
        for mid in mids:
            self.claims.pop(mid, None)

    def load_timings(self):
        """Read the host's daily call-timing files from persisted byte offsets.

        The first line for a message id wins (the host writes one per live
        call). Lines not yet applied to a call row are revisited until their
        response is loaded, so a timing that arrives before or after its
        transcript row lands either way.
        """
        if self.timings is None or not self.timings.is_dir():
            return
        first_day = time.strftime("%Y-%m-%d", time.gmtime(self.since - 86400))
        for path in sorted(self.timings.glob("*.jsonl")):
            if path.stem < first_day:
                continue
            key = "claude-timings:" + str(path)
            old = state_get(self.db, key, {})
            try:
                stat = path.stat()
                offset = old.get("offset", 0)
                if old.get("inode") != stat.st_ino or offset > stat.st_size:
                    offset = 0
                if offset == stat.st_size:
                    continue
                with path.open("rb") as stream:
                    stream.seek(offset)
                    while stream.tell() < stat.st_size:
                        begin = stream.tell()
                        raw = stream.readline(stat.st_size - begin)
                        if not raw.endswith(b"\n"):
                            stream.seek(begin)  # the host's unfinished last line
                            break
                        try:
                            line = json.loads(raw)
                            mid = line["mid"]
                            if not isinstance(mid, str) or not mid:
                                raise ValueError
                            values = [line.get(column) for column in TIMING_COLUMNS]
                            values = [value if _number(value) else None for value in values]
                        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                            self.diagnostics["malformed_timing_lines"] += 1
                            continue
                        self.diagnostics["timing_lines"] += self.db.execute(
                            "INSERT OR IGNORE INTO claude_ingest_timings(mid,sid,generation," +
                            ",".join(TIMING_COLUMNS) + ") VALUES (?,?,?,?,?,?,?,?)",
                            (mid, line.get("sid"), line.get("generation"), *values)).rowcount
                    offset = stream.tell()
            except OSError:
                self.diagnostics["unreadable_timing_files"] += 1
                continue
            state_put(self.db, key, {"offset": offset, "inode": stat.st_ino})
        self.timing_pending = {row[0] for row in self.db.execute(
            "SELECT mid FROM claude_ingest_timings WHERE applied=0 AND stopped_at>=?",
            (self.since - OLD_FILE_MARGIN,))}

    def _timing(self, mid):
        row = self.db.execute("SELECT " + ",".join(TIMING_COLUMNS) +
                              " FROM claude_ingest_timings WHERE mid=?", (mid,)).fetchone()
        return None if row is None else _clocks(*row)

    # -------------------------------------------------------------------- merge

    def _merge(self, block, copied):
        mid = block["mid"]
        response = self.responses.get(mid)
        if response is None:
            response = self._load_response(mid)
        if response is not None:
            self.diagnostics["duplicate_response_blocks"] += 1
        else:
            response = self._new_response(mid, block)
        if block["at"] < (response["at"] if response["at"] is not None else block["at"] + 1):
            response["at"] = block["at"]
        if response["model"] and block["model"] != response["model"]:
            self.diagnostics["response_model_conflicts"] += 1
        response["model"] = response["model"] or block["model"]
        response["effort"] = response["effort"] or block["effort"]
        if block["request"]:
            response["request_id"] = block["request"]
        if block["response_id"]:
            response["response_id"] = block["response_id"]
        if block["finish"]:
            response["finish"] = block["finish"]
        if block["tier"]:
            response["service_tier"] = block["tier"]
        if block["error"]:
            response["error_code"] = block["error"]
        if block["counts"] is not None:
            if response["counts"] is None:
                response["counts"] = dict(block["counts"])
            else:
                response["counts"] = {
                    key: max(response["counts"][key], block["counts"][key])
                    for key in FIELDS}
            response["usage_known"] = 1
        if block["tools"]:
            known = set(response["tool_ids"])
            for tool_id, name in block["tools"]:
                if tool_id not in known:
                    known.add(tool_id)
                    response["tool_ids"].append(tool_id)
                    response["tool_names"].append(name)
        if (block["sid"], block["agent"]) != (response["first_sid"],
                                              response["first_agent"]):
            self.diagnostics["response_identity_conflicts"] += 1
        claims = self.claims[mid] if mid in self.claims else self._load_claims(mid)
        signature = (block["sid"], block["agent"], copied or "", block["file"])
        if signature not in claims:
            claims.append(signature)
            self.new_claims.append((mid, *signature))
        self.affected.add(mid)

    def _flush(self):
        for mid in self.affected:
            response = self.responses.get(mid) or self._load_response(mid)
            if response is None:
                continue
            counts = response["counts"] or {}
            values = [
                response["mid"], response["at"], response["first_sid"],
                response["first_agent"], response["model"], response["effort"],
                response["request_id"], response["response_id"],
                response["finish"], response["service_tier"],
                response["error_code"], counts.get("input_tokens"),
                counts.get("cache_read_input_tokens"),
                counts.get("cache_creation_input_tokens"),
                counts.get("output_tokens"), int(bool(response["usage_known"])),
                json.dumps(response["tool_ids"]),
                json.dumps(response["tool_names"]), response["step_index"],
                response["first_file"], response["first_line"],
                response["emitted_at"],
            ]
            self.db.execute(
                "INSERT INTO claude_ingest_responses(" + ",".join(RESPONSE_COLUMNS) +
                ") VALUES (" + ",".join("?" for _ in RESPONSE_COLUMNS) +
                ") ON CONFLICT(mid) DO UPDATE SET " +
                ",".join(f"{column}=excluded.{column}"
                         for column in RESPONSE_COLUMNS if column != "mid"),
                values)
        for claim in self.new_claims:
            self.db.execute(
                "INSERT OR IGNORE INTO claude_ingest_claims"
                "(mid,sid,agent,copied_base,file) VALUES (?,?,?,?,?)", claim)
        self.new_claims.clear()

    # --------------------------------------------------------------------- emit

    @staticmethod
    def _owner(claims):
        """The session that made the call: its own region wins over any copy."""
        own = next((claim for claim in claims if not claim[2]), None)
        if own is not None:
            return own[0], own[1]
        if not claims:
            return None, ""
        seen, origin = set(), claims[0][2]
        while origin and origin not in seen:
            seen.add(origin)
            upward = next((claim[2] for claim in claims
                           if claim[0] == origin and claim[2]), None)
            if upward is None:
                break
            origin = upward
        return origin, ""

    def _emit(self):
        self._flush()
        mids = []
        for mid, emitted in self.db.execute(
                "SELECT mid,emitted_at FROM claude_ingest_responses "
                "WHERE at>=? AND at<?", (self.since, self.until)):
            if emitted is None or mid in self.affected or mid in self.timing_pending:
                mids.append(mid)
        mids.sort(key=lambda mid: ((self.responses.get(mid) or
                                    self._load_response(mid) or {}).get("at") or 0,
                                   mid))
        sessions, emitted = {}, []
        for mid in mids:
            response = self.responses.get(mid) or self._load_response(mid)
            if response is None or response["at"] is None:
                continue
            if not self.since <= response["at"] < self.until:
                continue
            claims = self.claims[mid] if mid in self.claims else self._load_claims(mid)
            sid, agent = self._owner(claims)
            if not sid:
                continue
            record = self.records.get(sid) or {}
            billed = usage_generation(record, response["at"])
            auth = auth_kind(billed)
            if auth == "non_max":
                self.diagnostics["excluded_non_max_calls"] += 1
                continue
            if auth == "unverified":
                self.diagnostics["auth_unverified_calls"] += 1
            session_id = f"cc-{sid}" + (f"/agent-{agent}" if agent else "")
            call_id = "claude:" + mid
            if response["step_index"] is None:
                response["step_index"] = self.db.execute(
                    "SELECT count(*) FROM claude_ingest_session_calls "
                    "WHERE session_id=? AND (at<? OR (at=? AND call_id<?))",
                    (session_id, response["at"], response["at"],
                     call_id)).fetchone()[0]
            self.db.execute(
                "INSERT OR IGNORE INTO claude_ingest_session_calls"
                "(session_id,call_id,at) VALUES (?,?,?)",
                (session_id, call_id, response["at"]))
            generation = billed.get("generation") or 1
            launch = billed.get("launch") or {}
            effort = response["effort"]
            if effort is None:
                effort = launch.get("effort") or billed.get("requested_effort")
                agent_type = (self.meta_cache.get((sid, agent)) or {}).get("agentType") or ""
                if agent and agent_type.rsplit("-", 1)[-1] in ("low", "medium", "high", "xhigh", "max"):
                    effort = agent_type.rsplit("-", 1)[-1]
            row = {
                "id": call_id, "session_id": session_id,
                "timestamp": response["at"],
                "step_index": response["step_index"],
                "provider": "anthropic", "model": response["model"],
                "thinking_level": effort,
                "tool_count": len(response["tool_ids"]),
                "tool_names": json.dumps(response["tool_names"]),
                "source": "claude", "response_id": response["response_id"] or mid,
                "finish": response["finish"], "reasoning": None,
                "usage_known": int(bool(response["usage_known"])),
            }
            if response["usage_known"]:
                counts = response["counts"]
                row["input_uncached"] = counts["input_tokens"]
                row["cache_read"] = counts["cache_read_input_tokens"]
                row["cache_write"] = counts["cache_creation_input_tokens"]
                row["output"] = counts["output_tokens"]
                row["context_tokens"] = (counts["input_tokens"] +
                                         counts["cache_read_input_tokens"] +
                                         counts["cache_creation_input_tokens"])
            accounting = billed.get("account") if isinstance(billed.get("account"), dict) else {}
            if accounting.get("label"):
                row["billing_account"] = accounting["label"]
                epoch = accounting.get("epoch")
                row["billing_epoch"] = str(epoch) if epoch is not None else None
                annual = (billed.get("auth") or {}).get("authMethod") == "oauth_token"
                row["billing_evidence"] = (f"Recorded host account {accounting['label']} at epoch {accounting.get('epoch')}; "
                                           f"{'current' if billed is record else 'retained'} generation {generation}; "
                                           f"auth {auth}" + ("; annual OAuth" if annual else ""))
            elif not self.db.execute(
                    "SELECT 1 FROM calls WHERE id=? AND session_id=? AND billing_account IS NOT NULL",
                    (call_id, session_id)).fetchone():
                # Losing a generation's source later cannot erase an account already proven for this call.
                row["billing_account"] = None
                row["billing_epoch"] = None
                row["billing_evidence"] = f"Host account is unrecorded for this response; auth {auth}"
            if response["service_tier"]:
                row["service_tier"] = response["service_tier"]
            if response["error_code"]:
                row["error_code"] = response["error_code"]
            clocks = self._timing(mid)
            if clocks is not None:
                row.update(clocks)
                self.db.execute("UPDATE claude_ingest_timings SET applied=1 WHERE mid=?", (mid,))
                self.diagnostics["timed_calls"] += 1
            self.diagnostics["changed_calls"] += upsert_call(self.db, row)
            self.diagnostics["calls_upserted"] += 1
            if not response["usage_known"]:
                self.diagnostics["responses_without_valid_usage_in_window"] += 1
            sessions[session_id] = (sid, agent)
            latest = self.session_latest.get(session_id)
            if latest is None or response["at"] >= latest[0]:
                self.session_latest[session_id] = (
                    response["at"], response["model"], response["effort"])
            emitted.append((response["step_index"], self.until, mid))
        self._upsert_sessions(sessions)
        for step_index, emitted_at, mid in emitted:
            self.db.execute(
                "UPDATE claude_ingest_responses SET step_index=?,emitted_at=? "
                "WHERE mid=?", (step_index, emitted_at, mid))

    # ----------------------------------------------------------------- sessions

    def _upsert_sessions(self, sessions):
        if not sessions:
            return
        for session_id, (sid, agent) in sorted(sessions.items()):
            record = self.records.get(sid) or {}
            labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
            persisted = self.db.execute(
                "SELECT agent_type,title FROM claude_ingest_sessions "
                "WHERE session_id=?", (session_id,)).fetchone()
            meta = self.meta_cache.get((sid, agent)) or {}
            agent_type = meta.get("agentType") or (persisted[0] if persisted else None)
            if agent:
                title = (short_title(meta.get("description") or meta.get("name")) or
                         (persisted[1] if persisted else None))
            else:
                title = ((persisted[1] if persisted else None) or labels.get("title") or
                         record.get("title") or self.titles.get(sid) or
                         self.titles.get(session_id))
            self._remember_session_text(session_id, sid, agent, title, agent_type)
            bounds = self.db.execute(
                "SELECT min(at),max(at) FROM claude_ingest_session_calls "
                "WHERE session_id=?", (session_id,)).fetchone()
            latest = self.session_latest.get(session_id) or (None, None, None)
            account = record.get("account") if isinstance(record.get("account"), dict) else {}
            program = _program_root(record.get("program") or
                                    (f"[ap:{labels['program_core']}]"
                                     if labels.get("program_core") else None))
            row = {
                "id": session_id, "backend": "claude",
                "title": title, "seat_role": agent_type or record.get("role"),
                "agent": record.get("agent") or ("manager" if record.get("role") == "Manager" else None),
                "provider": "anthropic",
                "model": latest[1] or record.get("actual_model") or record.get("requested_model"),
                "thinking_level": latest[2] or record.get("actual_effort") or
                record.get("requested_effort"),
                "first_call": bounds[0] if bounds else None,
                "last_call": bounds[1] if bounds else None,
            }
            if program:
                row["program_root"] = program
            conductor = labels.get("conductor_n") or labels.get("registry_n")
            if conductor is not None:
                try:
                    row["conductor_number"] = int(conductor)
                except (TypeError, ValueError):
                    pass
            parent = f"cc-{sid}" if agent else (record.get("parent") or
                                                labels.get("parent_seat"))
            if parent:
                row["parent_session"] = parent
            if record.get("socket"):
                row["socket"] = record["socket"]
            fork_parent = record.get("forked_from") or labels.get("seat_base")
            if fork_parent and not agent:
                row["fork_parent"] = fork_parent
                first = record.get("fork_first_call")
                first = first if isinstance(first, dict) else {}
                row["fork_point"] = (labels.get("fork_entry") or
                                     first.get("message_id") or
                                     labels.get("fork_call"))
            if account.get("label"):
                row["billing_account"] = account["label"]
                if account.get("epoch") is not None:
                    row["billing_epoch"] = str(account["epoch"])
            row["attribution"] = ("Host session record program" if program else
                                  "Host session record without program" if record else
                                  "No host session record")
            category = classify(record, agent, agent_type or "")
            evidence = ("Native subagent metadata" if agent and agent_type
                        else "Native subagent id" if agent
                        else "Host session record role" if record.get("role")
                        else "No host session record")
            row["role_evidence"] = f"{category}; {evidence}"
            metadata = {
                "backend": "claude", "program": record.get("program"),
                "socket": record.get("socket"),
                "kind": labels.get("kind") or (record.get("role")
                                               if record.get("role") in ("helper", "base")
                                               else None),
                "quick": labels.get("quick"),
                "parent_seat": record.get("parent") or labels.get("parent_seat"),
                "conductor_sid": labels.get("conductor_id") or record.get("owning_conductor"),
                "conductor_n": labels.get("conductor_n"),
                "manager_session": labels.get("manager_session"),
                "seat_role": labels.get("seat_role"),
                "pre_pass": labels.get("pre_pass"),
                "seat_base": labels.get("seat_base"),
                "variant": record.get("requested_effort"),
                "forked_from": record.get("forked_from"),
                "agent_type": agent_type, "agent_id": agent or None,
                "auth": auth_kind(record),
                "account": {k: account[k] for k in ("label", "epoch", "identity")
                            if account.get(k) is not None},
                "title": labels.get("title"),
            }
            row["metadata"] = json.dumps(
                {k: v for k, v in metadata.items() if v not in (None, "", {})},
                separators=(",", ":"), sort_keys=True)
            row = {k: v for k, v in row.items() if v is not None}
            upsert_session(self.db, row)
            self.diagnostics["sessions_upserted"] += 1

    # --------------------------------------------------------------------- run

    def run(self):
        """Continue the last successful source interval before advancing its durable cursor."""
        started = time.perf_counter()
        if not self.projects.is_dir():
            return {"status": "Native Claude projects root is unavailable"}
        key = "claude:" + str(self.projects)
        requested_since = self.since
        previous = state_get(self.db, key, {})
        if previous.get("since", self.since + 1) <= self.since and previous.get("until", self.until + 1) < self.until:
            self.since = max(previous["since"], previous["until"] - 300)
        self._load_files()
        files = sorted(set(self.projects.glob("*/*.jsonl")) |
                       set(self.projects.glob("*/*/subagents/*.jsonl")))
        self.diagnostics["transcript_files"] = len(files)
        for path in files:
            try:
                self.scan_file(path)
            except Exception as error:  # one malformed file never hides the rest
                self.diagnostics["file_failures"] += 1
                self.diagnostics["last_file_error"] = type(error).__name__
        try:
            self.load_timings()
        except Exception as error:  # the clocks are optional; never the calls
            self.timing_pending = set()
            self.diagnostics["timing_failure"] = type(error).__name__
        self._emit()
        state_put(self.db, key, {"since": min(requested_since, previous.get("since", requested_since)),
                                "until": max(self.until, previous.get("until", self.until))})
        self.diagnostics["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        return dict(self.diagnostics)


# @beacon[
#   id=usage-db-claude@ingest_claude,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Streams native transcripts from byte offsets across timer gaps. Merges response counters and fork claims, recovers monthly and annual attribution from the response's own generation, and joins optional call clocks.,
# ]
def ingest_claude(db, projects, records, since, until, timings=None):
    """Upsert native Claude responses and sessions, continuing any intervening build gap.

    ``projects`` is the native projects root, ``records`` is
    ``oc_claude_usage.read_host`` keyed by native UUID, ``timings`` the host's
    ``call-timings`` folder (None: no clocks), and all times are epoch
    seconds. A prior successful cursor continues through a later requested
    lookback; an explicitly wider historical start still backfills that window.
    Returns a diagnostics dictionary; a missing projects root returns
    a status instead of raising. The caller owns the transaction.
    """
    return _ClaudeIngest(db, projects, records, since, until, timings).run()
