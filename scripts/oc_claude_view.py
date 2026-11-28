#!/usr/bin/env python3
"""oc_claude_view.py — Claude Code sessions for the observers (the boom, oc_peek, oc_search), read-only.

The observers read three things from OpenCode's server: the session list, the live status map and one session's
message history. This module gives them the same three for Claude Code sessions (`cc-…`, run by the local headless
host on Dan's Max subscription), in OpenCode's own shapes, so one renderer serves both backends:

  inventory()          the host records asked for (bare: every one, today's any-age read; with selectors only the live set,
                       a v1 window, programs, ids or the durability failures, through the contract's questions) as
                       OpenCode-shaped session dicts: title, agent, model,
                       times and metadata from the host's immutable launch labels (program, socket, kind, quick,
                       parent_seat, conductor_sid …), plus the status of the live ones, computed by oc_claude.seat_phase
                       from the same record: busy · bg-wait (only background tasks, or a wake-up turn due) · starting ·
                       recovering · unknown. A session that is not live is absent from the map (= idle, as OpenCode's).
  messages(cc-…)       the history from the session's native Claude Code transcript (the path the host records as
                       `native_transcript_path_expected`), as OpenCode-shaped messages, oldest first: one `assistant`
                       message per model response (text · reasoning · tool parts, each tool call carrying its result),
                       prompts and steers as `user`, background-task notifications as `synthetic`. The transcript is
                       append-only, so a message index is a stable pin within that copy, as in OpenCode.
  conversation()       either backend, live first then History's reduced copy; --original tries the verified full
                       original before History when no live copy can be read. Every result names its copy and limits.

Observation only: nothing here sends, launches, resumes or writes. The host is never started (no host socket file at
all = no Claude session exists); a host that does not answer is said loudly, never read as "no Claude sessions".
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROJECTS = Path.home() / ".claude" / "projects"
_CANONICAL = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
FINISH = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool-calls", "max_tokens": "length"}
BACKGROUND_REASONS = ("background task", "wake-up turn is due")
STEER_PREFIXES = ('Dan rules: ', 'Dan writes: ', 'Dan asks: ')
# The current oc_steer sender vocabulary, moved from History without relabelling stored turns.
STEER_HEAD = re.compile(r"^(?:(?:Manager-Session-\d{3,4}(?:-[a-z])?|Conductor -\d{3,} of \[ap:[A-Z0-9]+\]"
                        r"|(?:worker|lead seat|helper) on \[ap:[A-Z0-9]+\]|session [0-9A-Za-z_-]+|Seat allocator"
                        r"|Sentinel tripwire|Inbox-\d{3,}) (?:writes|asks|rules)"
                        r"(?:, under \[ap:[A-Z0-9]+\])?|Dan (?:writes|asks|rules)): ")

_records: dict[str, dict] = {}   # the newest inventory's host records by id, for messages() and phase notes


def is_claude_id(sid) -> bool:
    return isinstance(sid, str) and sid.startswith("cc-")


def _ms(epoch) -> int:
    return int(epoch * 1000) if isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and epoch > 0 else 0


# ------------------------------------------------------------------------------------ sessions and status

def session_of(record: dict) -> dict:
    """One host record → an OpenCode-shaped session dict, including the Conductor's program kind stamp."""
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    role = record.get("role")
    program = record.get("program") or (f"[ap:{labels['program_core']}]" if labels.get("program_core") else None)
    md = {
        "backend": "claude", "program": program, "socket": record.get("socket"),
        "kind": labels.get("kind") or (role if role in ("helper", "base") else None), "quick": labels.get("quick"),
        "quick_program": labels.get("quick_program"),
        "parent_seat": record.get("parent") or labels.get("parent_seat"),
        "conductor_sid": labels.get("conductor_id") or record.get("owning_conductor"),
        "conductor_n": labels.get("conductor_n"), "manager_session": labels.get("manager_session"),
        "seat_role": labels.get("seat_role"), "variant": record.get("requested_effort"),
        # A fork's base: a Manager's quick fork worker is grouped under that Manager (oc_running, "fork source").
        "forked_from": record.get("forked_from"),
    }
    created = _ms(record.get("first_launched_at") or record.get("context_generation_started_at"))
    model = {"providerID": "anthropic", "id": record.get("requested_model") or "?"}
    if record.get("requested_effort"):
        model["variant"] = record["requested_effort"]
    return {
        "id": record.get("execution_id"), "backend": "claude",
        "title": labels.get("title") or ("Claude Manager conversation" if role == "Manager" else ""),
        "agent": record.get("agent") or ("manager" if role == "Manager" else None), "model": model,
        "time": {"created": created, "updated": _ms(record.get("last_activity_at")) or created},
        "metadata": {k: v for k, v in md.items() if v not in (None, "")},
    }


def phase_of(record: dict) -> tuple[str, list[str]]:
    """oc_claude.seat_phase on the list record alone (no receipt/recovery reads): the phase `oc.sh seat wait` uses."""
    from oc_claude import seat_phase
    try:
        return seat_phase(record)
    except Exception as e:  # noqa: BLE001 — one malformed record never hides the others
        return "unknown", [f"phase unreadable ({type(e).__name__})"]


def status_token(phase: str, reasons: list[str]) -> str | None:
    """The status-map value for a live phase (None = not live, i.e. idle): busy · bg-wait · starting · recovering ·
    unknown. bg-wait = running only because of background tasks (a Conductor waiting on its workers)."""
    if phase == "running":
        background = reasons and all(any(b in r for b in BACKGROUND_REASONS) for r in reasons)
        return "bg-wait" if background else "busy"
    return phase if phase in ("starting", "recovering", "unknown") else None


# ------------------------------------------------------------------------------------ asking the host (contract rev 1 §4)

def observer_call(host):
    """The one call adapter the observers hand the question helpers: a view's single fast attempt (`wait=False`, never
    a restart's wait); HostConnection turns every host refusal into a SeatError, which each caller reads as UNKNOWN."""
    return lambda method, **params: host.call(method, wait=False, **params)


def pages(ask, call, *args, **kw) -> list[dict]:
    """Every row of one question, following its opaque cursor (§4: pages of at most 100 summaries, in id order). An old
    host answers in one page (the client's fallback)."""
    from claude_headless.client import HostError
    rows, seen, cursor = [], set(), None
    while True:
        page = ask(call, *args, **kw) if cursor is None else ask(call, *args, cursor=cursor, **kw)
        rows.extend(row for row in page.get("rows") or [] if isinstance(row, dict))
        if not page.get("has_more"):
            return rows
        cursor = page.get("cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise HostError("a question's cursor made no progress")
        seen.add(cursor)


def program_core(handle) -> str | None:
    """`[ap:CORE]` or a bare six-character core → CORE; anything else None."""
    text = str(handle or "").strip()
    found = re.search(r"\[ap:([A-Z0-9]{6})\]", text)
    return found.group(1) if found else text if re.fullmatch(r"[A-Z0-9]{6}", text) else None


def asked_rows(call, by, values, *, fields="summary") -> list[dict]:
    """The sessions `inventory by ‹by›` selects for each value (ids in batches of 500; a window in seconds back), every
    page, de-duplicated by id in the order first answered. Each row is checked against the key it was asked by, so a transport that answers
    more than it was asked (an old host ignoring a selector) never widens the answer."""
    from claude_headless.catalog import rules
    from claude_headless.client import ask_inventory
    values = [v for v in dict.fromkeys(values or ()) if (isinstance(v, str) and v) or (
        by == "window" and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0)]
    keep = {"program": lambda row, value: rules.program_of(row) == value,
            "parent": lambda row, value: row.get("parent") == value,
            "role": lambda row, value: row.get("role") == value,
            "launched_by": lambda row, value: ((row.get("labels") if isinstance(row.get("labels"), dict) else {})
                                               .get("launched_by") == value),
            "prefix": lambda row, value: str(row.get("native_uuid") or "").replace("-", "").startswith(value)}.get(by)
    found: dict[str, dict] = {}
    batches = ([values[i:i + 500] for i in range(0, len(values), 500)] if by == "ids" else values)
    for value in batches:
        for row in pages(ask_inventory, call, by, value, fields=fields):
            eid = row.get("execution_id")
            if not isinstance(eid, str) or eid in found:
                continue
            if (eid in value) if by == "ids" else (keep is None or keep(row, value)):
                found[eid] = row
    return list(found.values())


# @beacon[
#   id=oc-claude-view@program_members,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=One program's Claude members at any age, asked not scanned: inventory by program for its core, then inventory by parent for every session already known or found (registry rows, their OpenCode children and forks, each member) until nothing new; Managers are never members. Seal and freeze both read it.,
# ]
def program_members(call, core, known=()) -> dict[str, dict]:
    """{execution_id: summary row} of every non-Manager Claude session of program `core`: the sessions whose program is
    that core (rules.program_of), then every session whose parent is one of `known` (the caller's own sessions) or a
    member found so far, until nothing new (a helper's parent may itself be a seat found in the pass)."""
    mine: dict[str, dict] = {}
    frontier = [k for k in dict.fromkeys(known or ()) if isinstance(k, str) and k]

    def admit(rows):
        for row in rows:
            eid = row.get("execution_id")
            if isinstance(eid, str) and eid not in mine and row.get("role") != "Manager":
                mine[eid] = row
                frontier.append(eid)

    admit(asked_rows(call, "program", [core]) if core else [])
    asked: set = set()
    while frontier:
        parent = frontier.pop(0)
        if parent not in asked:
            asked.add(parent)
            admit(asked_rows(call, "parent", [parent]))
    return mine


def fault_rows(call) -> list[dict]:
    """The sessions with a host durability failure, at any age, through `inventory by fault` (Conductor ruling 51: line
    A's card fact `fault`, set exactly when oc_claude.seat_phase calls the record `unknown` for its
    `infrastructure_error`, with its partial index), every page, so a durability failure stays visible however old, as
    a full read showed it.

    A host that does not answer the questions (an older host, or a new one still building its cards: the client
    helper's old way, clarifications 55 and 88(4)) keeps no fault key, so the helper refuses `by fault` there and the
    host is sent only the question it could not answer. That one refusal reads as ruling 51's interim, none read, and
    a durability failure then shows while its session is inside the window. A refusal from a host that answers the
    question is the host's own and is raised as a HostError, so inventory() reads it as UNKNOWN, never as no
    failures."""
    from claude_headless.catalog import QuestionRefused
    from claude_headless.client import HostError, ask_inventory
    answers: list[Exception] = []

    def asking(method, **params):
        try:
            return call(method, **params)
        except Exception as error:   # remembered, then raised as it came: the helper decides what it means
            answers.append(error)
            raise

    try:
        return pages(ask_inventory, asking, "fault", fields="summary")
    except QuestionRefused as refusal:
        if any("QuestionRefused: " in str(error) for error in answers):
            raise HostError(f"inventory by fault refused by the host: {refusal}") from refusal
        return []


def claude_handle(handle) -> tuple[str | None, str | None]:
    """A Claude handle as the observers take it → (exact `cc-<uuid>`, None) for `cc-<uuid>` or a bare canonical UUID;
    (None, the first 8 hex) for `cc-` plus a prefix of at least 8 hex (the question's key; the caller's resolver then
    applies the whole prefix); (None, None) for anything else (an OpenCode id, a short or fuzzy handle)."""
    h = str(handle or "").strip().strip("`'\"")
    body = (h[3:] if h.startswith("cc-") else h).lower()
    if _CANONICAL.fullmatch(body):
        return "cc-" + body, None
    flat = body.replace("-", "")
    return (None, flat[:8]) if h.startswith("cc-") and len(flat) >= 8 and re.fullmatch(r"[0-9a-f]+", flat) else (None, None)


def selected_rows(call, *, live=False, window_days=None, programs=(), ids=(), faults=False, prefixes=(),
                  families=()) -> list[dict]:
    """The summary rows the selectors name, their union in id order: `live` v1 `list live` (every record v1 calls live,
    a kept tombstone included: Conductor ruling 39), `window_days` v1's window (recency since then, plus kept records
    and tombstones archived inside it: ruling 46; callers re-filter it to what they show), `programs` every session of
    those program cores at any age, `ids` exactly those sessions, `faults` every durability failure (fault_rows),
    `prefixes` every session whose id starts with that hex (8 or more), and `families` (True, or seed ids of either
    backend) the selected sessions' program-mates (a worker linked to its Conductor by owning_conductor carries its
    program) and every session beneath them and the seeds, by parent until nothing new (a helper's roster)."""
    from claude_headless.client import list_all
    rows: dict[str, dict] = {}

    def add(found):
        for row in found or []:
            if isinstance(row, dict) and is_claude_id(row.get("execution_id")):
                rows.setdefault(row["execution_id"], row)

    if live:
        add(list_all(call, live=True, summary=True))
    if window_days is not None:
        if not (isinstance(window_days, (int, float)) and not isinstance(window_days, bool) and 0 < window_days < 1e6):
            raise ValueError("window_days is a positive number of days")
        add(list_all(call, window_days=window_days, summary=True))
    add(asked_rows(call, "program", [c for c in map(program_core, programs or ()) if c]))
    add(asked_rows(call, "ids", [i for i in ids or () if is_claude_id(i)]))
    if faults:
        add(fault_rows(call))
    add(asked_rows(call, "prefix", [p for p in prefixes or () if isinstance(p, str) and len(p) >= 8]))
    if families:   # a roster's links: the seeds' program-mates (owning_conductor rides with the program), then parents
        from claude_headless.catalog import rules
        add(asked_rows(call, "program", [c for c in {rules.program_of(r) for r in rows.values()} if c]))
        frontier = list(dict.fromkeys([*rows, *(families if not isinstance(families, bool) else ())]))
        asked: set = set()
        while frontier:
            parent = frontier.pop(0)
            if parent in asked or not isinstance(parent, str):
                continue
            asked.add(parent)
            new = [r for r in asked_rows(call, "parent", [parent]) if r["execution_id"] not in rows]
            add(new)
            frontier.extend(r["execution_id"] for r in new)
    return [rows[eid] for eid in sorted(rows)]


# @beacon[
#   id=oc-claude-view@inventory,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Claude sessions as OpenCode-shaped sessions plus the live-status map of those same records. Bare it keeps today's any-age read (v1 list all) for the callers no line owns; with selectors it asks only what they name (v1 live, v1 window_days, inventory by program, inventory by ids). An unreachable or missing host is ok False with a note, never "no Claude sessions" — a live generation can outlive its host.,
# ]
def inventory(host=None, *, live=False, window_days=None, programs=(), ids=(), faults=False, prefixes=(),
              families=()) -> dict:
    """{"ok", "sessions", "status", "note"} for the Claude sessions asked for.

    Called bare: every Claude session the host knows (any age), today's meaning. With selectors, only the sessions they
    name (selected_rows: `live`, `window_days`, `programs`, `ids`, `faults`, `prefixes`, their union, and with
    `families` every session beneath them). ok False = the host did not answer: its
    sessions are UNKNOWN, not absent. That holds for a missing socket too — a live generation can outlive its host
    (§10.3). Each session dict also carries `claude: {phase, reasons}`; host_record() keeps each row read."""
    import oc_backend
    from claude_headless.client import HostError, list_all
    try:
        host = host or oc_backend.connect(require_seats=False, wait=False)   # a view: one fast attempt, never a wait
        call = observer_call(host)
        if live or window_days is not None or programs or ids or faults or prefixes or families:
            rows = selected_rows(call, live=live, window_days=window_days, programs=programs, ids=ids, faults=faults,
                                 prefixes=prefixes, families=families)
        else:
            rows = list_all(call, all=True, summary=True)
    except (oc_backend.SeatError, HostError) as e:
        return {"ok": False, "sessions": [], "status": {},
                "note": f"Claude host unavailable ({str(e).splitlines()[0][:160]}); Claude sessions UNKNOWN"}
    sessions, status = [], {}
    for record in rows if isinstance(rows, list) else []:
        if not isinstance(record, dict) or not is_claude_id(record.get("execution_id")):
            continue
        _records[record["execution_id"]] = record
        s = session_of(record)
        phase, reasons = phase_of(record)
        s["claude"] = {"phase": phase, "reasons": list(reasons)}
        token = status_token(phase, reasons)
        if token:
            status[s["id"]] = token
        sessions.append(s)
    return {"ok": True, "sessions": sessions, "status": status, "note": ""}


def host_record(sid: str) -> dict | None:
    """The newest inventory's host record for a Claude session id (account, labels, phase inputs);
    None when the last inventory did not carry it. Read-only: the record is the host's own word."""
    return _records.get(sid)


def phase_note(session: dict) -> str:
    """'' for an OpenCode session or a done Claude one; else the host's plain reasons, e.g.
    'claude: 2 background task(s)' or '⚠ needs attention: 1 pending escalation(s) …'."""
    info = (session or {}).get("claude") if isinstance(session, dict) else None
    if not isinstance(info, dict) or info.get("phase") in (None, "done"):
        return ""
    reasons = "; ".join(info.get("reasons") or []) or info["phase"]
    return ("⚠ needs attention: " if info["phase"] == "attention" else "claude: ") + reasons


def resolve_claude_session(handle: str, sessions: list[dict]) -> dict:
    """`cc-<uuid>`, a bare canonical UUID, or `cc-` + a unique ≥8-hex prefix among the listed Claude sessions → the
    session dict. Never fuzzy (oc_backend's cc- rule); SystemExit on no or several matches."""
    h = (handle or "").strip().strip("`'\"")
    body = (h[3:] if h.startswith("cc-") else h).lower()
    claude = {s["id"]: s for s in sessions if is_claude_id(s.get("id"))}
    if _CANONICAL.fullmatch(body) and "cc-" + body in claude:
        return claude["cc-" + body]
    flat = body.replace("-", "")
    if h.startswith("cc-") and len(flat) >= 8 and re.fullmatch(r"[0-9a-f]+", flat):
        hits = [s for sid, s in claude.items() if sid[3:].replace("-", "").startswith(flat)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise SystemExit(f"❌ {handle!r} is ambiguous ({len(hits)} Claude sessions start with it); give more "
                             "characters:\n" + "\n".join(f"  {s['id']}  {(s.get('title') or '')[:70]}" for s in hits[:8]))
    raise SystemExit(f"❌ no Claude session on the host matches {handle!r} (exact cc-… id, a bare UUID, or cc- plus at "
                     "least 8 hex characters). Copy the id from the tool output rather than retyping it.")


# ------------------------------------------------------------------------------------ history

def _stamp_ms(stamp) -> int:
    if not isinstance(stamp, str):
        return 0
    try:
        return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


# @beacon[
#   id=oc-claude-view@transcript_messages,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Native transcript records to OpenCode-shaped messages: split assistant blocks stay at their first position and tool results attach to their calls; prompts and delivered mid-turn words use the one queued_message recognition, task notifications are synthetic, and meta/sidechain/bookkeeping records stay skipped.,
# ]
def transcript_messages(records, agent: str | None = None) -> list[dict]:
    """Parsed transcript records (oldest first) → OpenCode-shaped messages that oc_client's msg_* helpers read.

    Claude Code writes one record per content block; blocks of one model response share `message.id` and may be
    interleaved with the results of tools already running, so they are merged by id at the response's first position.
    A tool_result record is not a message of its own (OpenCode keeps a tool's output in its call): it completes its
    call. A user record that is not a tool result is a prompt or a steer (`user`), or a background-task notification
    (`synthetic`: an incoming return, like a worker's in OpenCode). Delivered queued attachments are conversation;
    other attachments, API request records, queue bookkeeping, meta and sidechain records are not."""
    out: list[dict] = []
    responses: dict[str, dict] = {}
    calls: dict[str, dict] = {}
    for r in records:
        if not isinstance(r, dict) or r.get("isSidechain") or r.get("isMeta"):
            continue
        kind, at = r.get("type"), _stamp_ms(r.get("timestamp"))
        msg = r.get("message") if isinstance(r.get("message"), dict) else {}
        content = msg.get("content")
        if kind == "assistant":
            mid = str(msg.get("id") or r.get("uuid") or len(out))
            m = responses.get(mid)
            if m is None:
                m = {"id": mid, "type": "assistant", "time": {"created": at}, "content": [],
                     "model": {"providerID": "anthropic", "id": msg.get("model") or "?"}}
                if agent:
                    m["agent"] = agent
                responses[mid] = m
                out.append(m)
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    m["content"].append({"type": "text", "text": b.get("text") or ""})
                elif b.get("type") == "thinking":
                    m["content"].append({"type": "reasoning", "text": b.get("thinking") or ""})
                elif b.get("type") == "tool_use":
                    part = {"type": "tool", "name": b.get("name") or "?", "callID": b.get("id"),
                            "state": {"status": "running", "input": b.get("input")}}
                    m["content"].append(part)
                    if b.get("id"):
                        calls[b["id"]] = part
            stop = msg.get("stop_reason")
            if stop:
                m["finish"] = FINISH.get(stop, stop)
                if m["finish"] == "stop":
                    m["time"]["completed"] = at
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            if usage:
                m["tokens"] = {"input": usage.get("input_tokens") or 0, "output": usage.get("output_tokens") or 0,
                               "reasoning": 0, "cache": {"read": usage.get("cache_read_input_tokens") or 0,
                                                         "write": usage.get("cache_creation_input_tokens") or 0}}
        elif kind == "user":
            blocks = content if isinstance(content, list) else []
            results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            for b in results:
                part = calls.get(b.get("tool_use_id"))
                if part is None:
                    continue
                text = _result_text(b.get("content"))
                part["state"].update(status="error" if b.get("is_error") else "completed",
                                     content=[{"type": "text", "text": text}])
                if b.get("is_error"):
                    part["state"]["error"] = text[:2000]
            if results:
                continue
            text = content if isinstance(content, str) else _result_text(blocks)
            origin = r.get("origin") if isinstance(r.get("origin"), dict) else {}
            notice = origin.get("kind") == "task-notification" or r.get("turnOrigin") == "task_notification"
            out.append({"id": r.get("uuid"), "type": "synthetic" if notice else "user", "time": {"created": at},
                        "text": text})
        else:
            queued = queued_message(r)
            if queued:
                out.append({"id": queued['source_uuid'] or r.get('uuid'),
                            "type": "synthetic" if queued['origin'] == 'task-notification' else "user",
                            "time": {"created": at}, "text": queued['text'], "origin": queued['origin']})
    return out


# @beacon[
#   id=oc-claude-view@queued_message,
#   slice_labels=opc-basic,opc-claude-seats,opc-history,
#   kind=ast,
#   comment=The one scripts-side recognition of a delivered queued attachment: text and native input id with History's unchanged task-notification then relay then steer then queued origin precedence; no queue bookkeeping.,
# ]
def queued_message(record):
    """A delivered Claude attachment → {text, origin, source_uuid}, else None.

    History, the live reader and telemetry share this exact pre-U5 recognition and sender vocabulary.
    Filtering meta and sidechain records remains each caller's existing responsibility.
    """
    if not isinstance(record, dict) or record.get('type') != 'attachment':
        return None
    queued = record.get('attachment')
    if not isinstance(queued, dict) or queued.get('type') != 'queued_command':
        return None
    text = _result_text(queued.get('prompt'))
    if not text:
        return None
    origin = queued.get('origin') if isinstance(queued.get('origin'), dict) else {}
    if queued.get('commandMode') == 'task-notification' or origin.get('kind') == 'task-notification':
        kind = 'task-notification'
    elif origin.get('kind'):
        kind = 'relay'
    else:
        kind = 'steer' if text.startswith(STEER_PREFIXES) or STEER_HEAD.match(text) else 'queued'
    source = queued.get('source_uuid')
    return {'text': text, 'origin': kind,
            'source_uuid': source if isinstance(source, str) and 0 < len(source) <= 256 else None}


def transcript_path(execution_id: str, record: dict | None = None) -> Path | None:
    """The session's native transcript: the host record's expected path, else <uuid>.jsonl under one project folder."""
    expected = (record or {}).get("native_transcript_path_expected")
    if expected and Path(expected).is_file():
        return Path(expected)
    uuid = execution_id[3:] if is_claude_id(execution_id) else ""
    if not _CANONICAL.fullmatch(uuid):
        return None
    try:
        for folder in PROJECTS.iterdir():
            candidate = folder / (uuid + ".jsonl")
            if candidate.is_file():
                return candidate
    except OSError:
        return None
    return None


def _record(execution_id: str) -> dict | None:
    if execution_id in _records:
        return _records[execution_id]
    try:
        import oc_backend
        record = oc_backend.connect(require_seats=False, wait=False).call(  # a viewer read: one fast attempt
            "state", execution_id=execution_id, wait=False)
    except Exception:  # noqa: BLE001 — the transcript may still be found without the record
        return None
    if isinstance(record, dict):
        _records[execution_id] = record
        return record
    return None


class LiveCopyGone(RuntimeError):
    """This conversation's live transcript is absent (still a RuntimeError for existing observers)."""


class CopyUnavailable(RuntimeError):
    """No requested copy is readable; the reason names the copies tried."""


def _parse_transcript(lines):
    """The same line parser for a live transcript and a verified original's main transcript member."""
    records, unreadable = [], 0
    for line in lines:
        if not line.strip():
            continue
        try:
            value = json.loads(line)
            if not isinstance(value, dict):
                unreadable += 1
                continue
            records.append(value)
        except (ValueError, UnicodeError, RecursionError):
            unreadable += 1
    return records, unreadable


def _live_claude(execution_id):
    record = _record(execution_id)
    path = transcript_path(execution_id, record)
    if path is None:
        raise LiveCopyGone(f"{execution_id}: native transcript not found (expected "
                           f"{(record or {}).get('native_transcript_path_expected') or 'under ~/.claude/projects'})")
    try:
        with open(path, 'rb') as source:
            records, unreadable = _parse_transcript(source)
    except FileNotFoundError as error:
        raise LiveCopyGone(str(error)) from None
    return transcript_messages(records, agent=(record or {}).get('agent')), unreadable


def messages(execution_id: str) -> list[dict]:
    """One live Claude history, oldest first; absence raises LiveCopyGone, never a false empty history."""
    return _live_claude(execution_id)[0]


def history_messages(turns):
    """Exactly one OpenCode-shaped message per validated History turn; #N remains its seq."""
    out = []
    for turn in turns:
        origin = turn.get('origin')
        kind = ('assistant' if turn['role'] == 'assistant' else 'synthetic'
                if origin in ('task-notification', 'synthetic') else 'shell' if origin == 'shell' else 'user')
        message = {'type': kind, 'time': {'created': turn['ts'] or 0}}
        if 'id' in turn:
            message['id'] = turn['id']
        if 'end' in turn:
            message['finish'] = turn['end']
        if kind == 'assistant':
            message['content'] = ([{'type': 'text', 'text': turn['text']}] if turn['text'] else []) + [
                {'type': 'tool', 'name': stub['name'], 'callID': stub.get('id'), 'state': {
                    'status': {'ok': 'completed', 'error': 'error', 'unknown': 'unknown'}[stub['status']],
                    'input': stub['preview']}} for stub in turn.get('tools', [])]
            if 'model' in turn or 'effort' in turn:
                message['model'] = {key: turn[field] for key, field in (('id', 'model'), ('variant', 'effort'))
                                    if field in turn}
        else:
            message['command' if kind == 'shell' else 'text'] = turn['text']
            if kind == 'user' and origin:
                message['origin'] = origin
        out.append(message)
    return out


def _object_json(raw):
    try:
        value = json.loads(raw or '{}')
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError, RecursionError):
        return {}


def _date(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d') if ms else '?'


def _history_missing(settings):
    return (f"History's database is missing at {settings.archive_path}; "
            'oc.sh history rebuild recreates it from the monthly images')


_UNSET = object()


# @beacon[
#   id=oc-claude-view@conversation,
#   slice_labels=opc-basic,opc-claude-seats,opc-history,
#   kind=ast,
#   comment=The one read-only copy router: live first then verified History or --original's verified in-memory original. Literal search hands snapshot-acquired bytes and needed columns to the same History continuation in bounded transient workers, retaining the complete row on the reader for the returned result. All validation and ordered accounting remain; proven misses skip only unrendered mapping and label stats. No persistent store index or cache.,
# ]
def conversation(sid, *, original=False, _history=_UNSET, _settings=None, _live=True, _prefilter=None, _submit=None):
    """Read {sid, key, copy, messages, label, notes, row} without restoring, extracting or writing.

    Search supplies its one read-only History connection and skips OpenCode's API for SQL-live sessions.
    Ordinary callers use only sid and original. A failed partial live read is discarded, never merged.
    Its private literal-miss path returns no matches, but only after full body validation; no block can
    use that path's unrendered label. Regex, case-sensitive, original and ordinary reads keep the full path.
    A private submitter can finish a literal search read off-reader, after this reader acquires its row/body
    from the same snapshot. Only validation/label columns cross the worker boundary; the submitter restores
    the complete acquired row on its result. Ordinary callers still receive the complete synchronous result.
    """
    sid = sid.split(':', 1)[1] if sid.startswith(('claude:', 'opencode:')) else sid
    key = ('claude:' if is_claude_id(sid) else 'opencode:') + sid
    if '/agent-' in sid:
        raise CopyUnavailable(f'{key}: Claude subagent transcripts are not read by these tools')
    notes = []
    if _live:
        try:
            if is_claude_id(sid):
                msgs, unreadable = _live_claude(sid)
            else:
                from oc_client import oc_messages
                msgs, unreadable = oc_messages(sid), 0
            label = 'live' + (' (--original applies only to a conversation that is no longer live)' if original else '')
            if unreadable:
                label += f' · {unreadable} unreadable line(s) skipped'
            return {'sid': sid, 'key': key, 'copy': 'live', 'messages': msgs, 'label': label, 'notes': [], 'row': None}
        except Exception as error:
            notes.append(f'live unavailable: {error}')
    else:
        notes.append('live unavailable: not live-listed')
    import oc_history as history
    import oc_history_settings
    settings = _settings or oc_history_settings.load()
    owned = _history is _UNSET
    con = None
    try:
        con = history.open_archive(settings.archive_path, readonly=True) if owned else _history
        if con is None:
            raise CopyUnavailable('not live, and ' + _history_missing(settings))
        if owned:
            con.execute('BEGIN')
        row = con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
        if row is None:
            raise CopyUnavailable('; '.join(notes + [f'History: {key}: not-archived', 'full original: no History row']))
        if _submit is not None and not original:
            stored = con.execute('SELECT codec,body FROM bodies WHERE key=?', (key,)).fetchone()
            complete = dict(row)
            needed = {k: complete[k] for k in ('key', 'backend', 'created_at', 'pruned_at', 'archive_version',
                                               'notes_json', 'body_sha256', 'turns')}
            return _submit(_history_copy, sid, key, needed, settings, notes, _prefilter=_prefilter,
                           _stored=dict(stored) if stored is not None else None, _complete_row=complete)
        return _history_copy(sid, key, row, settings, notes, original=original, _prefilter=_prefilter, _history=con)
    except CopyUnavailable:
        raise
    except Exception as error:
        raise CopyUnavailable('; '.join(notes + [f'History unavailable: {error}'])) from None
    finally:
        if owned and con is not None:
            con.close()


def _history_copy(sid, key, row, settings, notes, *, original=False, _prefilter=None, _history=None, _stored=_UNSET):
    """The router's one History continuation, synchronous or handed off with snapshot-acquired bytes.

    Workers receive only ordinary row/body values, never a SQLite connection. stored_turns remains the
    only decoder and validator; full originals and all ordinary readers keep the synchronous route.
    """
    import oc_history as history
    body_args = {} if _stored is _UNSET else {'_stored': _stored}
    try:
        turns, body_error, misses = None, None, []
        def inspect_text(raw):
            """Prove only safe JSON-text misses; all body validation still follows in stored_turns."""
            # Escapes can hide a literal character, and JSON's other accepted encodings contain NULs.
            if '\\u' in _prefilter or b'\\u' in raw or b'\x00' in raw:
                misses.append(False)
                return
            if _prefilter.isascii():
                if _prefilter.encode('ascii').lower() in raw.lower():
                    misses.append(False)
                    return
                # These are the four non-ASCII equivalents of ASCII letters under Python IGNORECASE.
                # Other UTF-8 text cannot turn an ASCII literal miss into a match.
                if not any(c in raw for c in (b'\xc4\xb0', b'\xc4\xb1', b'\xc5\xbf', b'\xe2\x84\xaa')):
                    misses.append(True)
                    return
            try:
                misses.append(re.search(re.escape(_prefilter), raw.decode('utf-8'), re.IGNORECASE) is None)
            except UnicodeError:
                misses.append(False)
        if not original:
            try:
                row, turns = history.stored_turns(_history, key, _row=row,
                    _inspect_text=inspect_text if _prefilter is not None else None, **body_args)
            except history.BodyUnreadable as error:
                body_error = error
            if body_error is None and misses and misses[0]:
                return {'sid': sid, 'key': key, 'copy': 'History', 'messages': [],
                        'label': 'History', 'notes': notes, 'row': dict(row)}
        path = history.original_path(settings, row)
        exists = path.is_file()
        unavailable = None
        if original:
            if exists:
                try:
                    full = history.read_original(path)
                    unreadable = 0
                    if row['backend'] == 'opencode':
                        msgs = full['messages']
                    else:
                        member = next(n for n in full['transcripts'] if n.endswith('/' + sid[3:] + '.jsonl'))
                        records, unreadable = _parse_transcript(full['members'][member].splitlines())
                        msgs = transcript_messages(records, agent=full['record'].get('agent'))
                    label = f"full original · {path} · written {_date(full['manifest'].get('written_at'))}"
                    if unreadable:
                        label += f' · {unreadable} unreadable line(s) skipped'
                    return {'sid': sid, 'key': key, 'copy': 'full original', 'messages': msgs,
                            'label': label, 'notes': notes, 'row': dict(row)}
                except (history.OriginalUnusable, OSError, StopIteration, ValueError) as error:
                    unavailable = f'damaged: {error}'
            else:
                unavailable = 'none on disk'
            notes.append('full original unavailable: ' + unavailable)
        try:
            if body_error is not None:
                raise body_error
            if original:
                row, turns = history.stored_turns(_history, key, _row=row)
        except history.BodyUnreadable as error:
            raise CopyUnavailable('; '.join(notes + [f'History: {key}: {error.reason}',
                                  'full original: ' + ('on disk (--original)' if exists else 'none')])) from None
        label = "History's reduced copy" + (f' (full original unavailable: {unavailable})' if unavailable else '')
        label += (' · trimmed ' + _date(row['pruned_at']) if row['pruned_at'] else ' · not trimmed: its live copy is missing')
        label += ' · no thinking or tool outputs (tool inputs as 120-character previews)'
        if row['archive_version'] < 3:
            label += f" · archive version {row['archive_version']}: messages delivered mid-turn are missing (the full original has them)"
        unreadable = _object_json(row['notes_json']).get('unparsable_lines', 0)
        if unreadable:
            label += f' · {unreadable} source line(s) were unreadable when archived'
        label += ' · full original: ' + ('on disk (--original)' if exists else 'none')
        return {'sid': sid, 'key': key, 'copy': 'History', 'messages': history_messages(turns),
                'label': label, 'notes': notes, 'row': dict(row)}
    except CopyUnavailable:
        raise
    except Exception as error:
        raise CopyUnavailable('; '.join(notes + [f'History unavailable: {error}'])) from None


def archived_sessions(live_ids, *, _history=_UNSET, _settings=None, _sid=None, _prefix=False):
    """History-only main conversations in existing shapes; narrow ids before source-record hydration.

    Peek may try an exact id before its unchanged full-inventory resolver fallback. Search may push its
    literal id-prefix filter into the metadata query. Both remain metadata only, with no body decoding.
    """
    import oc_history as history
    import oc_history_settings
    settings = _settings or oc_history_settings.load()
    owned = _history is _UNSET
    con = history.open_archive(settings.archive_path, readonly=True) if owned else _history
    if con is None:
        raise CopyUnavailable(_history_missing(settings))
    try:
        out = []
        if _sid is not None and not _prefix and is_claude_id(_sid) and not _CANONICAL.fullmatch(_sid[3:]):
            return out  # Noncanonical Claude handles still need the ordinary prefix/ambiguity resolver.
        for row in history.conversation_rows(con, sid=_sid, prefix=_prefix):
            if row['id'] in live_ids:
                continue
            source = _object_json(row['source_json'])
            if row['backend'] == 'opencode':
                session = dict(source)
                if row['parent_key']:
                    session['parentID'] = row['parent_key'].split(':', 1)[-1]
            elif source.get('execution_id'):
                session = session_of(source)
            else:
                session = {}
            session['id'] = row['id']
            session.setdefault('title', row['title'])
            session.setdefault('time', {'created': row['created_at'], 'updated': row['last_at']})
            session['history'] = {k: row[k] for k in ('key', 'pruned_at', 'archived_at', 'archive_version')}
            out.append(session)
        return out
    finally:
        if owned:
            con.close()
