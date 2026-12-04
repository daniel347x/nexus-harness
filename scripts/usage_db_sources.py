"""Read-only OpenCode extraction, shared ownership classification, usage-tap and billing-identity enrichment."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

from oc_claude_usage import read_host
from engine.meta.rules import session_of
from oc_running import program_handle
# The title's role words are Meta's one parser (rules.title_role / label_role); the ledger's reading this file writes
# (role) is the word Meta's derived role reading starts from (rules.role_reading, ruling [ap:72T3YU] item 3).
from engine.meta.rules import label_role as role_of_label, title_role as role_of_title
from engine.meta.rules import ViewEntries
from opencode_parts import has_parts
from usage_db_login import record_native_login_failure, record_sampled_login_success, record_unscoped_authorizations
from usage_db_store import state_get, state_put, upsert_call, upsert_session

OC_DB = Path.home() / ".local/share/opencode/opencode.db"
# An assistant row's split parts (OpenCode 2.4.2's session_part), read in SQL like its inline content: the tools in
# ordinal order, and the first reasoning/tool/text part's start wrapped in an array (NULL: no such part). OpenCode
# reads the parts back ahead of any inline content (opencode_parts.with_parts); only a database with the table.
PART_COLUMNS = """,
        (SELECT json_group_array(json_object('name',json_extract(p.data,'$.name'),
                  'parallel',json_extract(p.data,'$.state.input.tool_uses')))
         FROM (SELECT data FROM session_part WHERE message_id=session_message.id AND type='tool'
               AND session_message.type='assistant' ORDER BY ordinal) p) AS part_tools,
        (SELECT json_array(json_extract(data,'$.time.created')) FROM session_part
         WHERE message_id=session_message.id AND type IN ('reasoning','tool','text')
         AND session_message.type='assistant' ORDER BY ordinal LIMIT 1) AS part_first"""
HOST_DB = Path.home() / ".local/state/opencode-companion/claude-headless/host.sqlite3"
TAP = Path.home() / ".local/state/opencode-companion/openai-usage.jsonl"
BILLING = Path.home() / ".local/state/opencode-companion/billing-identity"
# Credential-dependent routes: the billing-identity plugin records the active credential on each request.
BILLED_PROVIDERS = ("openai", "xai", "opencode-go", "openrouter")
NOT_PERSISTED = "Provider credential is not persisted on this source call"


def open_source(path):
    db = sqlite3.connect(Path(path).expanduser().resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def decoded(value, default=None):
    if value is None:
        return default
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return default


def model_parts(model):
    model = decoded(model, model)
    if isinstance(model, dict):
        return model.get("providerID"), model.get("id"), model.get("variant")
    ref, _, level = str(model or "").partition("#")
    provider, _, name = ref.partition("/")
    return provider or None, name or None, level or None


NO_ROLE_SLOTS = {"QUICK", "WORKER"}  # oc_seat's own words when a socket declares no role
# The standing agents run as quick workers; their launch row, else their own name, gives each a seat of its own.
STANDING_ROWS = {"MGR_TOOL.allocator": "allocator", "MGR_TOOL.inbox": "inbox agent"}
STANDING_TITLE = re.compile(r"^\s*(?:▸\s*⚡?\s*quick worker\s*·\s*)?(Allocator|Inbox)-\d+\b")


def own_role_slot(title):
    """The launcher's role slot: the segment right after the socket in ``… ▸ kind · [ap:S] · ROLE · detail``."""
    m = re.search(r"▸[^·]*·\s*(?:\[ap:[A-Za-z0-9]{6}\]|\b[0-9a-f]{8}\b)\s*·\s*([^·]+?)\s*(?:·|$)", title or "")
    return m[1] if m else None


def role(session, conductor=False, forked=False, forked_by=0, row=None):
    """One session's ledger role and the evidence for it, first match wins.

    ``forked`` says the session is itself a fork (it has a fork parent);
    ``forked_by`` counts the non-quick sessions forked from it. A pre-pass is
    a seat other seats fork, so its own reading is ``pre-pass / base`` whatever
    role its dispatch named; a fork whose socket names no role is a
    ``pre-pass fork`` (a seat-base fork too), not an unknown. ``row`` is the
    launch stamp's codebook row: the allocator and the inbox agent
    (``MGR_TOOL.allocator`` / ``MGR_TOOL.inbox``) are ``allocator`` and
    ``inbox agent``, not ``quick worker``.
    """
    md = session.get("metadata") or {}
    title = session.get("title") or ""
    # A Conductor's fork of itself (oc_seat.sh fork --self) is the Conductor at work for one return: a slice of its
    # own beside "Conductor", ahead of the rules that would take it for a Conductor (an OpenCode fork keeps the
    # conductor agent) or a pre-pass fork (a Claude fork is kind fork).
    if md.get("fork_source") == "conductor":
        return "Conductor fork", "Stored Conductor fork metadata"
    if conductor or session.get("agent") == "conductor":
        return "Conductor", "Shared view classification"
    if md.get("kind") == "helper":
        return "helper", "Stored helper metadata"
    if md.get("pre_pass") or md.get("kind") in ("base", "warm"):
        return "pre-pass / base", "Stored base metadata"
    # A Manager's fork or forklift has no seat role; its title is free task
    # text ("… recon of beacon errors"), never a role word.
    if md.get("forked_from") and md.get("quick"):
        return "fork / forklift", "Stored quick fork metadata"
    if row in STANDING_ROWS:
        return STANDING_ROWS[row], "Launch row"
    if (standing := STANDING_TITLE.match(title)):
        return {"Allocator": "allocator", "Inbox": "inbox agent"}[standing[1]], "Standing agent's name"
    raw = str(md.get("seat_role") or "")
    # A worker's task can mention a Conductor without becoming a Conductor.
    # Prefer its explicit role, then the launcher's own role slot (the segment
    # after the socket); the shared title parser remains the fallback, except
    # when that slot says the launcher found no role (QUICK, WORKER) or a quick
    # job's title has no slot: task words such as "recon" are not a role.
    slot = own_role_slot(title)
    existing = role_of_label(raw) or (role_of_label(slot) if slot else None)
    if not existing and not (slot and slot.upper() in NO_ROLE_SLOTS) \
            and not (slot is None and (md.get("quick") or "quick worker" in title.lower())):
        existing = role_of_title(title)
    if existing:
        return {"CONDUCTOR": "Conductor", "RECON": "RECON"}.get(existing, existing.lower()), "Shared telemetry role parser"
    # These roles are not yet in telemetry's vocabulary. Inspect only the own
    # role slot after the socket, not task words such as an implementer's audit.
    own = raw.replace("_", " ").lower()
    tail = re.split(r"\[ap:[A-Z0-9]+\]", title)[-1].lower()
    for label, pattern in (
        ("pre-pass / base", r"pre[ -]pass|\bbase\b"),
        ("adjudicator / verdict", r"adjudicat|\bverdict\b"),
        ("Navigator", r"\bnavigator\b"),
        ("wall-clock optimizer", r"\bwall-?clock optimizer\b"),
        ("test analyst", r"\btest analyst\b"),
        ("planner", r"\bplanner\b"),
        ("findings auditor", r"\bauditor\b|\bfindings\b"),
        ("prose worker", r"\bprose worker\b"),
    ):
        if re.search(pattern, own) or re.match(r"\s*[· ▸⚡]*(?:" + pattern + ")", tail):
            return label, "Stored role or leading title role"
    if session.get("agent") in ("manager", "manager-gpt") and not md.get("quick"):
        return "Manager", "Stored Manager agent"
    if md.get("quick") or "quick worker" in title.lower():
        return "quick worker", "Stored quick metadata"
    if forked_by:
        return "pre-pass / base", f"Forked by {forked_by} seat(s); no own role"
    if forked or md.get("kind") == "fork" or md.get("seat_base"):
        return "pre-pass fork", "Fork of a pre-pass or seat base; its socket names no role"
    return "unknown", "No supported own role evidence"


# @beacon[
#   id=usage-db-sources@classify_sessions,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reuses Meta's ownership grouping (rules.ViewEntries) and its Claude adapter (rules.session_of) for program and Manager-job ownership and Meta's title role parsers for normalized seat labels; the allocator and inbox agent get seats of their own from their launch row (else their Allocator-NNN / Inbox-NNN name); copies each session's launch stamp (the host record's labels, OpenCode metadata) into sessions.stamp_*; carries the host's pre_pass, seat_base and fork_source labels (fork_source conductor: the Conductor fork role), counts each seat's non-quick forks so a forked seat with no own role is a pre-pass and a role-less fork a pre-pass fork; unknowns retain their evidence.,
# ]
def classify_sessions(db, source, records):
    from usage_db_turns import launch_stamp
    sessions = []
    forks = {}
    stamps, warnings = {}, Counter()
    for row in source.execute("SELECT id,parent_id,title,agent,model,metadata,time_created,time_updated,fork_session_id,fork_boundary FROM session_v2"):
        md = decoded(row["metadata"], {}) or {}
        sessions.append({"id": row["id"], "parentID": row["parent_id"], "title": row["title"] or "",
                         "agent": row["agent"], "model": decoded(row["model"], {}), "metadata": md,
                         "time": {"created": row["time_created"], "updated": row["time_updated"]}})
        forks[row["id"]] = (row["fork_session_id"], row["fork_boundary"])
        if isinstance(md, dict) and "stamp_v" in md:
            stamps[row["id"]] = launch_stamp(md, warnings)
    for record in records.values():
        s = session_of(record)
        if s.get("id"):
            sessions.append(s)
            # The launch stamp is in the record's labels, which session_of's projection drops.
            if "stamp_v" in (record.get("labels") or {}):
                stamps[s["id"]] = launch_stamp(record, warnings)
            labels = record.get("labels") or {}
            # The shared view projection drops these labels; the role ladder needs them.
            for key in ("pre_pass", "seat_base", "fork_source"):
                if labels.get(key):
                    s.setdefault("metadata", {})[key] = labels[key]
            first = record.get("fork_first_call") or {}
            forks[s["id"]] = (record.get("forked_from") or labels.get("seat_base"),
                               labels.get("fork_entry") or first.get("message_id") or labels.get("fork_call"))
    # Already ingested native children are real jobs, not part of a Manager's
    # conversation. Supply their parent link to the same shared grouping owner.
    known = {s["id"] for s in sessions}
    for row in db.execute("SELECT * FROM sessions WHERE backend='claude' AND id LIKE '%/agent-%'"):
        if row["id"] not in known:
            md = decoded(row["metadata"], {}) or {}
            md["quick"] = True
            md.pop("forked_from", None)
            sessions.append({"id": row["id"], "parentID": row["parent_session"],
                             "title": row["title"] or "", "agent": md.get("agent_type") or "native subagent",
                             "model": {"providerID": row["provider"], "id": row["model"]},
                             "backend": "claude", "metadata": md, "time": {}})
    view = ViewEntries(sessions)
    conductors = {s["id"]: e.numbers.get(s["id"]) for e in view.groups.values() for s in e.conductors}
    # A seat that non-quick seats fork is a pre-pass; a Manager's quick forks do not make it one.
    quick = {s["id"] for s in sessions if (s.get("metadata") or {}).get("quick")}
    forked_by = Counter(parent for child, (parent, _point) in forks.items()
                        if parent and child not in quick)
    for s in sessions:
        sid = s["id"]
        previous = db.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
        md = {**(decoded(previous[0], {}) or {} if previous else {}), **(s.get("metadata") or {})}
        s["metadata"] = md
        owner = view.owners.owner(sid)
        key = view.keys.get(sid, ("session", sid))
        entry = view.groups.get(key)
        root = owner.identity if owner.kind == "program" else ":".join(str(x) for x in key)
        name = view.owners.program_names.get(root) if owner.kind == "program" else None
        name = name or (entry.label if entry else root)
        db.execute("INSERT INTO programs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,kind=excluded.kind,attribution=excluded.attribution",
                   (root, name, key[0], owner.evidence + ("; " + owner.problem if owner.problem else "")))
        provider, model, level = model_parts(s.get("model"))
        fork_parent, fork_point = forks.get(sid, (None, None))
        seat_role, role_evidence = role(s, sid in conductors, forked=bool(fork_parent),
                                        forked_by=forked_by.get(sid, 0), row=(stamps.get(sid) or {}).get("row"))
        upsert_session(db, {"id": sid, "backend": s.get("backend") or "opencode", "program_root": root,
            "conductor_number": conductors.get(sid) or md.get("conductor_n"), "seat_role": seat_role,
            "agent": s.get("agent") or md.get("agent"), "provider": provider, "model": model,
            "thinking_level": level or md.get("variant"),
            "parent_session": s.get("parentID") or md.get("parent_seat") or md.get("conductor_sid"),
            "socket": md.get("socket"), "fork_parent": fork_parent or md.get("forked_from"),
            "fork_point": fork_point, "title": s.get("title"), "metadata": json.dumps(md),
            "attribution": owner.evidence + ("; " + owner.problem if owner.problem else ""),
            "role_evidence": role_evidence, **_stamp_columns(stamps.get(sid))})
    result = {"sessions_classified": len(sessions), "groups": len(view.groups)}
    if stamps:
        result["stamped_sessions"] = sum(1 for stamp in stamps.values() if stamp)
    if warnings:
        result["stamp_warnings"] = dict(warnings)
    return result


def _stamp_columns(stamp):
    """sessions.stamp_* from a launch stamp read by oc_stamp; none when the session is unstamped (columns stay NULL)."""
    if not stamp:
        return {}
    return {"stamp_v": stamp.get("v"), "stamp_row": stamp.get("row"), "stamp_row_by": stamp.get("row_by"),
            "stamp_launcher": stamp.get("launcher"), "stamp_program": stamp.get("program"),
            "stamp_socket": stamp.get("socket")}


# @beacon[
#   id=usage-db-sources@ingest_opencode,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Continues the creation-time cursor across gaps and revisits unsettled calls. Tool names and first output come from the inline content and from OpenCode 2.4.2's split parts (session_part); the first build that reads parts re-reads, once, every call since the first part. Excludes fork copies and projects native failure clocks and unscoped execution authorization without assigning a saved login.,
# ]
def ingest_opencode(db, source, since, until):
    """Continue the source cursor and observe native, unattributed ChatGPT failures."""
    path = str(source.execute("PRAGMA database_list").fetchone()[2])
    key = "opencode:" + path
    previous = state_get(db, key, {})
    # The index is on creation, not update. Revisit recent starts plus every
    # unfinished row already in the ledger; delayed tool settlement is not lost.
    low = since
    if previous.get("since", since + 1) <= since and previous.get("until", until + 1) < until:
        low = max(previous["since"], previous["until"] - 300)
    split = has_parts(source)
    # Calls loaded before this reader saw split parts carry no tools and no first output: re-read them once.
    parts_key = "opencode-parts:" + path
    catch_up = split and state_get(db, parts_key) is None
    first_part = source.execute("SELECT min(time_created) FROM session_part").fetchone()[0] if catch_up else None
    reread = min(low, first_part / 1000) if first_part is not None else low
    pending = [r[0].removeprefix("opencode:") for r in db.execute(
        "SELECT id FROM calls WHERE source='opencode' AND (usage_known=0 OR finish IS NULL OR duration_ms IS NULL)")]
    query = """SELECT id,session_id,seq,time_created,time_updated,
        json_extract(data,'$.model','$.tokens','$.time','$.providerState','$.finish','$.error','$.cost') AS fields,
        (SELECT json_group_array(json_object('name',json_extract(t.value,'$.name'),
                  'parallel',json_extract(t.value,'$.state.input.tool_uses')))
         FROM json_each(data,'$.content') t WHERE json_extract(t.value,'$.type')='tool') AS tools,
        (SELECT json_extract(t.value,'$.time.created') FROM json_each(data,'$.content') t
         WHERE json_extract(t.value,'$.type') IN ('reasoning','tool','text') ORDER BY t.key LIMIT 1) AS first_output""" + (
        PART_COLUMNS if split else "") + """
        FROM session_message WHERE {where}
        AND type IN ('assistant','compaction')
        AND length(id)-length(replace(id,'_',''))=1"""
    diagnostics = Counter()
    def consume(rows, lower=reread):
        for row in rows:
            created = row["time_created"] / 1000
            if created >= until or (lower is not None and created < lower):
                continue
            model, tokens, clock, provider_state, finish, error, cost = json.loads(row["fields"])
            model, clock, provider_state = model or {}, clock or {}, provider_state or {}
            tools, first = json.loads(row["tools"] or "[]"), row["first_output"]
            if split:   # the parts come first, then any inline content, as OpenCode reads them back
                tools = json.loads(row["part_tools"] or "[]") + tools
                if row["part_first"] is not None:
                    first = json.loads(row["part_first"])[0]
            names = []
            for tool in tools:
                parallel = decoded(tool.get("parallel"), [])
                if parallel and "parallel" in str(tool.get("name")):
                    names.extend(str(p.get("recipient_name") or p.get("name") or "unknown") for p in parallel)
                else:
                    names.append(tool.get("name") or "unknown")
            usage = tokens or {}
            cache = usage.get("cache") or {}
            known = isinstance(tokens, dict)
            start = (clock.get("created") or row["time_created"]) / 1000
            def duration(field):
                value = clock.get(field)
                return max(0, value - start * 1000) if value is not None else None
            # Time to first output, as telemetry measures it: the first reasoning/tool/text item's
            # stored start (`first`, above). A text item usually has none, so the call keeps NULL, never a guess.
            completed = clock.get("completed")
            first_output_ms = (first - start * 1000 if isinstance(first, (int, float)) and first >= start * 1000
                               and (completed is None or first <= completed) else None)
            error_code = None
            if error:
                text = json.dumps(error)
                found = re.search(r'\b(1308|1310|1313|1311|1302|429|QuotaExceeded)\b', text)
                error_code = found.group(0) if found else (error.get("name") or "provider error" if isinstance(error, dict) else str(error)[:120])
            tier = provider_state.get("serviceTier") or ("priority" if str(model.get("id", "")).endswith("-fast") else None)
            call = {"id": "opencode:" + row["id"], "session_id": row["session_id"], "timestamp": start,
                "step_index": row["seq"], "provider": model.get("providerID"), "model": model.get("id"),
                "thinking_level": model.get("variant"), "input_uncached": usage.get("input"),
                "cache_read": cache.get("read"), "cache_write": cache.get("write"),
                "output": usage.get("output"), "reasoning": usage.get("reasoning"),
                "context_tokens": sum((usage.get("input") or 0, cache.get("read") or 0, cache.get("write") or 0)) if known else None,
                "tool_count": len(names), "tool_names": json.dumps(names), "duration_ms": duration("completed"),
                "streamed_duration_ms": duration("streamed"), "first_output_ms": first_output_ms, "source": "opencode",
                "response_id": provider_state.get("responseId"), "service_tier": tier,
                "finish": finish, "error_code": error_code, "source_cost_usd": cost,
                "usage_known": int(known), "source_updated_at": row["time_updated"] / 1000,
                # The round trip's request start and stream end (model work; tools run after the stream).
                "model_start": start, "model_end": (clock.get("streamed") or completed) / 1000
                if isinstance(clock.get("streamed") or completed, (int, float)) else None}
            # Billing account and evidence are the build's (ingest_billing), never reset by a revisit.
            # Do not erase service-tier/response enrichment on a later native update.
            if call["response_id"] is None:
                call.pop("response_id")
            if call["service_tier"] is None:
                call.pop("service_tier")
            diagnostics["changed_calls"] += upsert_call(db, call)
            record_native_login_failure(db, call, error, completed)
            diagnostics["rows_selected"] += 1
    consume(source.execute(query.format(where="time_created>=? AND time_created<?"), (int(reread * 1000), int(until * 1000))))
    for offset in range(0, len(pending), 400):
        ids = pending[offset:offset + 400]
        consume(source.execute(query.format(where="id IN (" + ",".join("?" for _ in ids) + ")"), ids), lower=None)
    record_unscoped_authorizations(db, source, low, until)
    state_put(db, key, {"since": min(since, previous.get("since", since)), "until": max(until, previous.get("until", until))})
    if catch_up:
        state_put(db, parts_key, {"since": first_part / 1000 if first_part is not None else None})
        diagnostics["parts_reread_since"] = first_part / 1000 if first_part is not None else None
    return dict(diagnostics)


# @beacon[
#   id=usage-db-sources@ingest_tap,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Streams the OpenAI tap from a persisted byte offset, enriches exact native responses, and counts usage-bearing direct responses absent from native sessions under an explicit unattributed group without duplicating native calls.,
# ]
def ingest_tap(db, path, since, until):
    if not path.exists():
        return {"status": "Usage tap is unavailable"}
    key = "tap:" + str(path)
    stat = path.stat()
    old = state_get(db, key, {})
    cursor = old.get("offset", 0)
    if old.get("inode") != stat.st_ino or cursor > stat.st_size or since < old.get("since", since) or old.get("schema") != 3:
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
                at = datetime.fromisoformat(row["time"].replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError):
                diagnostics["malformed_lines"] += 1
                continue
            # Stage later observations too: a historical --until must not move
            # the byte cursor past observations a future build still needs.
            if at < since:
                continue
            usage = row.get("usage")
            # Retain scalar accounting only; old body_head/request text never lands.
            payload = {k: row.get(k) for k in ("session", "model", "response_id", "response_service_tier", "usage", "ms", "status", "call_id", "agent", "kind", "reasoning", "response_model", "event_counts")}
            rid = row.get("response_id")
            identity = "response:" + rid if rid else hashlib.sha256(line).hexdigest()
            db.execute("INSERT INTO tap_observations VALUES (?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,service_tier=excluded.service_tier",
                       (identity, row.get("session"), at, rid, row.get("response_service_tier"), row.get("model"), json.dumps(payload)))
            diagnostics["observations"] += 1
        cursor = stream.tell()
    state_put(db, key, {"offset": cursor, "inode": stat.st_ino, "since": min(since, old.get("since", since)), "schema": 3})
    # New native rows may arrive after the tap, so revisit unmatched witnesses.
    observations = db.execute("SELECT * FROM tap_observations WHERE timestamp>=? AND timestamp<? AND (matched_call IS NULL OR matched_call LIKE 'tap:%')", (since, until)).fetchall()
    for row in observations:
        candidates = db.execute("SELECT id FROM calls WHERE response_id=? AND source='opencode'", (row["response_id"],)).fetchall() if row["response_id"] else []
        payload = json.loads(row["payload"])
        usage = payload.get("usage") or {}
        if not candidates and all(isinstance(usage.get(k), int) for k in ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")):
            # Exact usage tuple in one session, close in time; no closest-row guess.
            candidates = db.execute("""SELECT id FROM calls WHERE source='opencode' AND session_id=? AND timestamp BETWEEN ? AND ?
                AND context_tokens=? AND cache_read=? AND output+reasoning=? AND reasoning=?""",
                (row["session_id"], row["timestamp"] - 3600, row["timestamp"] + 5,
                 usage["input_tokens"], usage["cached_tokens"], usage["output_tokens"], usage["reasoning_tokens"])).fetchall()
        if len(candidates) == 1:
            cid = candidates[0][0]
            db.execute("UPDATE calls SET response_id=coalesce(response_id,?), service_tier=coalesce(?,service_tier) WHERE id=?",
                       (row["response_id"], row["service_tier"], cid))
            db.execute("UPDATE tap_observations SET matched_call=? WHERE id=?", (cid, row["id"]))
            if row["matched_call"] and row["matched_call"].startswith("tap:"):
                db.execute("DELETE FROM calls WHERE id=?", (row["matched_call"],))
            diagnostics["matched"] += 1
        elif not candidates and row["response_id"] and usage and row["session_id"] and not db.execute(
                "SELECT 1 FROM calls WHERE session_id=? AND source='opencode' LIMIT 1", (row["session_id"],)).fetchone():
            fields = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")
            if not all(isinstance(usage.get(k), int) for k in fields):
                continue
            sid = row["session_id"]
            existing = db.execute("SELECT id FROM sessions WHERE id=?", (sid,)).fetchone()
            if not existing:
                root = "unattributed:openai-tap"
                db.execute("INSERT OR IGNORE INTO programs VALUES (?,?,?,?)", (root,
                    "Unattributed direct OpenAI traffic", "unattributed", "Provider response is recorded; program ownership is unavailable"))
                upsert_session(db, {"id": sid, "backend": "proxy", "program_root": root,
                    "seat_role": "unknown", "agent": payload.get("agent"), "title": sid,
                    "attribution": "Usage-tap identity without a native session record",
                    "role_evidence": "No native seat role is recorded",
                    "metadata": json.dumps({"kind": payload.get("kind"), "source": "OpenAI usage tap"})})
            provider, model, level = model_parts(payload.get("model"))
            if model is None:
                model, provider = provider, "openai"
            cid = "tap:" + row["response_id"]
            write = usage.get("cache_write_tokens") or 0
            read = usage["cached_tokens"]
            reasoning = usage["reasoning_tokens"]
            events = payload.get("event_counts") or {}
            tool_count = events.get("response.function_call_arguments.done")
            upsert_call(db, {"id": cid, "session_id": sid, "timestamp": row["timestamp"],
                "provider": provider or "openai", "model": model or payload.get("response_model"),
                "thinking_level": level or (payload.get("reasoning") or {}).get("effort"),
                "input_uncached": usage["input_tokens"] - read - write, "cache_read": read,
                "cache_write": write, "output": usage["output_tokens"] - reasoning, "reasoning": reasoning,
                "context_tokens": usage["input_tokens"], "tool_count": tool_count, "tool_names": None,
                "duration_ms": payload.get("ms"), "streamed_duration_ms": payload.get("ms"),
                "source": "tap", "response_id": row["response_id"], "service_tier": row["service_tier"],
                "usage_known": 1, "finish": "provider response recorded",
                "billing_evidence": "Historical account is absent from the usage tap"})
            db.execute("UPDATE tap_observations SET matched_call=? WHERE id=?", (cid, row["id"]))
            diagnostics["supplemental_direct_calls"] += 1
    diagnostics["unmatched"] = db.execute("SELECT count(*) FROM tap_observations WHERE matched_call IS NULL").fetchone()[0]
    return dict(diagnostics)


def _billing_records(root, since, until, sessions):
    """These sessions' step requests (primary, compaction) from every day file that can hold them, oldest first."""
    found, incomplete = defaultdict(list), 0
    day = datetime.fromtimestamp(since, timezone.utc).date() - timedelta(days=1)
    last = datetime.fromtimestamp(until, timezone.utc).date()
    while day <= last:
        path = root / f"{day.isoformat()}.jsonl"
        day += timedelta(days=1)
        try:
            lines = path.read_bytes().splitlines()
        except FileNotFoundError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                incomplete += 1  # a line still being appended, or a damaged one
                continue
            if (isinstance(row, dict) and row.get("session_id") in sessions and row.get("kind") in ("primary", "compaction")
                    and type(row.get("observed_at_ms")) is int):
                found[row["session_id"]].append(row)
    for rows in found.values():
        rows.sort(key=lambda r: r["observed_at_ms"])
    return found, incomplete


# @beacon[
#   id=usage-db-sources@ingest_billing,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Keeps legacy last-attempt billing attribution and separately projects qualified GPT success from an unambiguous OAuth sample. Never treats a sample as ownership of a failed request.,
# ]
def ingest_billing(db, root, since, until):
    """Join billing as before; use stricter, separate evidence for passive login status."""
    diagnostics = Counter()
    marks = ",".join("?" for _ in BILLED_PROVIDERS)
    calls = db.execute(f"""WITH candidates AS (
        SELECT id, session_id, timestamp, provider, model, model_end, duration_ms, billing_account,
               provider='openai' AND finish IN ('stop','tool-calls') AND error_code IS NULL
               AND usage_known=1 AND (output>0 OR reasoning>0) AND duration_ms IS NOT NULL
               AND model_end IS NOT NULL AS login_success
        FROM calls WHERE source='opencode' AND provider IN ({marks}) AND timestamp>=? AND timestamp<?
        ) SELECT * FROM candidates WHERE billing_account IS NULL OR login_success""",
                       (*BILLED_PROVIDERS, since, until)).fetchall()
    if not calls:
        return dict(diagnostics)
    sessions = sorted({c["session_id"] for c in calls})
    try:
        records, diagnostics["incomplete_lines"] = (_billing_records(root, since, until, set(sessions))
                                                     if root.is_dir() else ({}, 0))
    except OSError:
        if any(call["billing_account"] is None for call in calls):
            raise  # Preserve the legacy billing failure when it too needed this input.
        return {}  # Optional evidence alone did not make this an input to a legacy build.
    times = {sid: [r["observed_at_ms"] for r in rows] for sid, rows in records.items()}
    # Every native step of a session, whatever its provider, closes the window of the step after it.
    # OpenCode stamps a step's start after its model.request hook, and again on each retry.
    starts = defaultdict(list)
    ends = defaultdict(dict)
    for offset in range(0, len(sessions), 400):
        chunk = sessions[offset:offset + 400]
        for sid, at, end in db.execute("SELECT session_id, timestamp, coalesce(model_end, timestamp + duration_ms/1000) FROM calls "
                                       "WHERE source='opencode' AND session_id IN ("
                                       + ",".join("?" for _ in chunk) + ") ORDER BY session_id,timestamp", chunk):
            stamp = round(at * 1000)
            starts[sid].append(stamp)
            # Keep the latest preceding stream end, including a long call spanning several starts.
            this_end = round(end * 1000) if end is not None else (float("inf") if at >= since else 0)
            ends[sid][stamp] = max(ends[sid].get(stamp, 0), this_end)
    for values in starts.values():
        values.sort()
    for sid, by_start in ends.items():
        end = 0
        for stamp, this_end in by_start.items():
            by_start[stamp] = end
            end = max(end, this_end)
    accounts = {}
    for call in calls:
        sid, provider, at = call["session_id"], call["provider"], round(call["timestamp"] * 1000)
        earlier = bisect_left(starts[sid], at)
        low = bisect_right(times.get(sid, []), starts[sid][earlier - 1]) if earlier else 0
        window = records.get(sid, [])[low:bisect_right(times.get(sid, []), at)]
        if call["login_success"]:
            next_start = earlier + 1
            overlaps = (
                (window and ends[sid][at] > window[0]["observed_at_ms"])
                or (next_start < len(starts[sid])
                    and starts[sid][next_start] <= round(call["model_end"] * 1000))
            )
            record_sampled_login_success(db, call, window, overlaps)
        if call["billing_account"] is not None:
            continue
        account = None
        if not window:
            evidence = "No billing-identity record for this step (the hook was not active, or its line was not written)"
            diagnostics["unrecorded"] += 1
            db.execute("UPDATE calls SET billing_evidence=? WHERE id=? AND billing_account IS NULL", (evidence, call["id"]))
            continue
        row = window[-1]  # the step's last attempt: its start is the call's timestamp
        connections = {(r.get("connection"), r.get("credential_id")) for r in window}
        tail = (f"; billing-identity hook, {len(window)} request(s) in the step"
                + ("" if len(connections) == 1 else ", an earlier attempt on another connection"))
        cid = row.get("credential_id")
        if row.get("provider") != provider:
            evidence = f"The step's billing-identity record names {row.get('provider')}, not {provider}"
            diagnostics["conflicts"] += 1
        elif row.get("connection") == "credential" and isinstance(cid, str) and cid:
            if (provider, cid) not in accounts:
                try:
                    from oc_subscriptions import billing_account
                    accounts[provider, cid] = (billing_account(provider, cid), None)
                except Exception as exc:  # noqa: BLE001 - an unreadable registry leaves the call for a later build
                    accounts[provider, cid] = (None, type(exc).__name__)
            registry, error = accounts[provider, cid]
            method = f" ({row['method']})" if row.get("method") else ""
            if error:
                evidence = f"Credential {cid}{method} was active for {provider} at the request; the subscription registry is unreadable ({error})"
                diagnostics["registry_unreadable"] += 1
            else:
                # The bare label, as quota readings and Claude's calls store it; the evidence keeps the full account.
                account = registry.split(":", 1)[1] if registry else cid
                evidence = (f"Credential {cid}{method} was active for {provider} at the request; "
                            + (f"registry account {registry}" if registry else "no subscription-registry account names it") + tail)
                diagnostics["attributed"] += 1
        elif row.get("connection") == "env":
            account = "env:" + row["env_name"] if isinstance(row.get("env_name"), str) else "env"
            evidence = f"An environment key was {provider}'s active connection at the request" + tail
            diagnostics["attributed"] += 1
        else:
            evidence = f"No usable {provider} connection at the request ({row.get('connection')})" + tail
            diagnostics["unattributed"] += 1
        db.execute("UPDATE calls SET billing_account=?, billing_evidence=? WHERE id=? AND billing_account IS NULL",
                   (account, evidence, call["id"]))
    return dict(diagnostics)
