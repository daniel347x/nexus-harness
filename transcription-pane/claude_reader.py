"""The App's Claude conversation projection over the one Claude decoder.

Every read opens exactly the transcript path a caller took from the recorded session facts
(``Room.session(S).transcript_path``, or ``Room.trim_facts(S)``): there is no root, no directory
scan, no cwd encoding and no discovery here. ``scripts/claude_records.py`` owns the complete
position, merge, ordering and failure rules (``read_records``, ``merge_answer``,
``queued_delivery``, ``list_subagents``, ``read_subagent_label``); this module only projects its
items onto the App's conversation rows, its Refine history and its call snapshots. Nothing is
cached, no index is kept, and no wall clock bounds a read: a page is one whole read of the one
recorded file.

Live versus historical is the caller's one recorded decision (``history_archive.select_copy``).
A historical page is labelled ``copy = 'historical'`` and its rows come from the History reader;
a live read error never falls back to it, it fails by name.

Display labels (models, effort, times) come from each record's own fields, read per request.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import threading
from collections import OrderedDict
from pathlib import Path

import conversation_rows
import item_keys
from tool_diff import claude_diff

_SCRIPTS = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
import claude_records  # noqa: E402
from claude_headless.lexical import (  # noqa: E402 -- constants, the shared error type, and the one
    BODY_LIMIT, SOURCE_LIMIT, ReaderError, parse_record, preview_data,  # descriptor builder's lexical input
)
import anchor_ids  # noqa: E402
import manager_session_ids  # noqa: E402
import session_ids  # noqa: E402

PAGE_LIMIT = 8 * 1024 * 1024
PAGE_EVENTS = 100
HANDLE_LIMIT = 50_000
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
OPAQUE = re.compile(r"[A-Za-z0-9_-]{24,64}\Z")
# A record's `version` names the Claude Code release that wrote it (e.g. 2.1.300), or our own
# synthetic policy shape. It is diagnosis only: nothing here gates on WHICH release wrote a record.
# Each record is admitted by its own shape (identity fields and types, known record and block
# kinds, provenance fields), so a Claude Code update never silently switches history, prose or
# Refine context off; only a missing or malformed version string is refused, per record.
SYNTHETIC_VERSION = "synthetic-v1"
VERSION_SHAPE = re.compile(r"\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.-]{1,64})?\Z")


def well_formed_version(value):
    """A transcript `version` of the recorded shape: any release number, or synthetic-v1."""
    return isinstance(value, str) and (value == SYNTHETIC_VERSION or VERSION_SHAPE.fullmatch(value) is not None)


_SHORT_AP_PREFIX = re.compile(r"^\s*(\[ap:[A-Za-z0-9]+\])(?:-\d{3})?\s*(?:·|▸)?\s*")
_SHORT_MGR_PREFIX = re.compile(r"^\s*(Manager-Session-\d{1,6}(?:-[A-Za-z])?)\s*(?=▸)")
_SHORT_FORK_PREFIX = re.compile(r"^(?:🚜\s*forklift|(?:⚡\s*)?(?:quick\s+)?fork worker)\s*·\s*([\s\S]*)$", re.IGNORECASE)
_SHORT_ROLE_PREFIX = re.compile(r"^(?:🍴\s*Conductor fork|(?:⚡\s*)?(?:quick\s+)?(?:worker|helper|seat))\s*·\s*", re.IGNORECASE)
_SHELL_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_SHELL_SHORT_C = re.compile(r"^-[a-z]*c[a-z]*$")
_WAIT_TOKEN_BODY = re.compile(r"^[A-Za-z0-9_-]{2,}$")
_MAP_FOLDER_TOKEN = re.compile(r"^[0-9A-Fa-f-]{8,36}$")
_WAIT_EXECUTABLES = frozenset({"oc.sh", "oc_seat.sh", "oc_seat.py", "oc_map_refresh.sh"})
_TERMINAL_TASK_STATES = frozenset({"completed", "done", "failed", "stopped", "cancelled", "canceled", "error"})


def _shell_segments(command: str) -> list[list[str]]:
    """Split a shell command string into simple command argv segments without evaluating shell syntax."""
    segments: list[list[str]] = []
    words: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    started = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and quote != "'" and i + 1 < n:
            buf.append(command[i + 1])
            started = True
            i += 2
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            started = True
            i += 1
            continue
        if ch == "#" and not started:
            while i < n and command[i] != "\n":
                i += 1
            if started:
                words.append("".join(buf))
                buf.clear()
                started = False
            if words:
                segments.append(words)
                words = []
            continue
        if ch in ";|&()\n":
            if started:
                words.append("".join(buf))
                buf.clear()
                started = False
            if words:
                segments.append(words)
                words = []
            i += 1
            continue
        if ch.isspace():
            if started:
                words.append("".join(buf))
                buf.clear()
                started = False
            i += 1
            continue
        buf.append(ch)
        started = True
        i += 1
    if started:
        words.append("".join(buf))
    if words:
        segments.append(words)
    return segments


def _wait_session_target(token: str) -> str | None:
    """Validate a recorded wait target through the one session-id grammar, without a fixture fallback."""
    if not isinstance(token, str):
        return None
    cleaned = token.strip().strip("'\"")
    if not cleaned:
        return None
    try:
        return session_ids.parse_session_id(cleaned).canonical_id
    except ValueError:
        return None


# @beacon[
#   id=opc-pane@project_short_title,
#   slice_labels=opc-app-surface,opc-pane,opc-programs,
#   kind=ast,
#   comment=Server-side display.shortTitle projection (V1 sessions.js browser consumer retired; still attached on /api/claude/sessions rows): strips script-written AP, Manager-Session, forklift and worker/helper/seat prefixes while leaving chosen names untouched.,
# ]
def project_short_title(title, *, launched: bool = False, name_source=None) -> str | None:
    """Project a clean short display title for script-titled session summaries; chosen names return None."""
    if name_source == "chosen" or not isinstance(title, str):
        return None
    raw = title.strip()
    if not raw:
        return None
    tail = raw
    m_ap = _SHORT_AP_PREFIX.match(tail)
    if m_ap and anchor_ids.canonical_ap(m_ap.group(1)):
        tail = tail[m_ap.end():]
    m_mgr = _SHORT_MGR_PREFIX.match(tail)
    if m_mgr:
        try:
            manager_session_ids.parse_manager_session(m_mgr.group(1))
            tail = tail[m_mgr.end():]
        except ValueError:
            pass
    tail = re.sub(r"^\s*▸\s*", "", tail)
    m_fork = _SHORT_FORK_PREFIX.match(tail)
    if m_fork:
        rest = m_fork.group(1).strip()
        if rest:
            return ("🚜 " if launched else "🍴 ") + rest
        return raw
    short = _SHORT_ROLE_PREFIX.sub("", tail).strip()
    return short or raw


def attach_display_projection(row, *, launched: bool = False):
    """Attach server-projected display.shortTitle onto a session summary row; chosen names stay verbatim."""
    if not isinstance(row, dict):
        return row
    if row.get("nameSource") == "chosen":
        disp = row.get("display")
        if isinstance(disp, dict) and "shortTitle" in disp:
            next_disp = {k: v for k, v in disp.items() if k != "shortTitle"}
            if next_disp:
                row["display"] = next_disp
            else:
                row.pop("display", None)
        return row
    short = project_short_title(row.get("title"), launched=launched, name_source=row.get("nameSource"))
    if short is not None:
        disp = dict(row.get("display")) if isinstance(row.get("display"), dict) else {}
        disp["shortTitle"] = short
        row["display"] = disp
    return row


# @beacon[
#   id=opc-pane@project_command_waits,
#   slice_labels=opc-app-surface,opc-pane,opc-programs,
#   kind=ast,
#   comment=Server-side typed row.wait projection (V1 sessions.js browser consumer retired; still attached on /api/claude/sessions rows): parses shell argv segments (unwrapping env, timeout and bash/sh -c) to emit typed doorbell (cc-/ses_/agy- via session_ids) and map-refresh waits with blocking, folder, started_at and wake.,
# ]
def project_command_waits(command, *, blocking: bool = False, started_at=None, wake=None, _depth: int = 0) -> list[dict]:
    """Recognize owned seat-wait (cc-, ses_, agy-) and map-refresh invocations as typed row.wait entries."""
    if not isinstance(command, str) or not command.strip() or _depth > 3:
        return []
    found: list[dict] = []
    seen: set[tuple] = set()

    def _base(token: str) -> str:
        return re.split(r"[\\/]", token)[-1]

    for seg in _shell_segments(command):
        args = list(seg)
        while args and (_SHELL_ASSIGNMENT.match(args[0]) or args[0] in ("do", "then", "exec", "command")):
            args.pop(0)
        if not args:
            continue
        if _base(args[0]) == "env":
            args.pop(0)
            while args and (args[0].startswith("-") or _SHELL_ASSIGNMENT.match(args[0])):
                flag = args.pop(0)
                if flag in ("-u", "--unset", "-C", "--chdir") and args:
                    args.pop(0)
        if args and _base(args[0]) == "timeout":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-s", "--signal", "-k", "--kill-after") and args:
                    args.pop(0)
            if args and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", args[0]):
                args.pop(0)
        if args and _base(args[0]) in ("bash", "sh", "zsh", "python", "python3"):
            shell_name = _base(args[0])
            args.pop(0)
            nested = False
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if shell_name in ("bash", "sh", "zsh") and _SHELL_SHORT_C.fullmatch(flag):
                    nested = True
                    break
            if nested:
                if args and args[0] != command:
                    for item in project_command_waits(args[0], blocking=blocking, started_at=started_at,
                                                      wake=wake, _depth=_depth + 1):
                        key = (item.get("kind"), item.get("target_session_id"), item.get("folder"), item.get("blocking"))
                        if key not in seen:
                            seen.add(key)
                            found.append(item)
                continue
        if not args:
            continue
        exe = _base(args[0])
        if exe not in _WAIT_EXECUTABLES:
            continue
        wait_obj: dict | None = None
        if exe in ("oc_seat.sh", "oc_seat.py") and len(args) >= 3 and args[1] == "wait":
            target = _wait_session_target(args[2])
            if target:
                wait_obj = {"kind": "doorbell", "target_session_id": target, "blocking": bool(blocking),
                            "folder": None, "started_at": started_at}
        elif exe == "oc.sh" and len(args) >= 4 and args[1] == "seat" and args[2] == "wait":
            target = _wait_session_target(args[3])
            if target:
                wait_obj = {"kind": "doorbell", "target_session_id": target, "blocking": bool(blocking),
                            "folder": None, "started_at": started_at}
        elif exe == "oc_map_refresh.sh" and len(args) >= 2:
            folder_raw = args[1].strip().strip("'\"")
            if _MAP_FOLDER_TOKEN.fullmatch(folder_raw):
                wait_obj = {"kind": "map-refresh", "target_session_id": None, "blocking": bool(blocking),
                            "folder": folder_raw, "started_at": started_at}
        if wait_obj is not None:
            if wake is not None:
                wait_obj["wake"] = wake
            key = (wait_obj["kind"], wait_obj["target_session_id"], wait_obj["folder"], wait_obj["blocking"])
            if key not in seen:
                seen.add(key)
                found.append(wait_obj)
    return found


def project_row_wake(source):
    """Extract an explicit display wake fact (dict or non-enum text) without turning completed wakes into waits."""
    if not isinstance(source, dict):
        return None
    wake = source.get("wake")
    if isinstance(wake, dict) and wake:
        return dict(wake)
    if isinstance(wake, str) and wake.strip() and wake.strip().lower() not in ("none", "pending", "unknown"):
        return wake.strip()
    return None


def project_host_waits(live_state, *, wake=None) -> list[dict]:
    """Project typed non-blocking row.wait entries from host background_tasks (Claude and Antigravity)."""
    if not isinstance(live_state, dict):
        return []
    tasks = live_state.get("background_tasks")
    if not isinstance(tasks, dict) or tasks.get("status"):
        return []
    waits: list[dict] = []
    seen: set[tuple] = set()
    for task in tasks.values():
        if not isinstance(task, dict):
            continue
        status = str(task.get("status") or "").strip().lower()
        if status in _TERMINAL_TASK_STATES:
            continue
        tool_input = task.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        started = task.get("started_at")
        for item in project_command_waits(command, blocking=False, started_at=started, wake=wake):
            key = (item.get("kind"), item.get("target_session_id"), item.get("folder"), item.get("blocking"))
            if key not in seen:
                seen.add(key)
                waits.append(item)
    return waits


def project_opencode_waits(shells=(), calls=(), *, wake=None) -> list[dict]:
    """Project typed row.wait entries from OpenCode running shells (background) and running calls (blocking)."""
    waits: list[dict] = []
    seen: set[tuple] = set()
    for shell in shells or ():
        if not isinstance(shell, dict):
            continue
        for item in project_command_waits(shell.get("command"), blocking=False, started_at=shell.get("time"), wake=wake):
            key = (item.get("kind"), item.get("target_session_id"), item.get("folder"), item.get("blocking"))
            if key not in seen:
                seen.add(key)
                waits.append(item)
    for call in calls or ():
        if not isinstance(call, dict):
            continue
        for item in project_command_waits(call.get("command"), blocking=True, started_at=call.get("time"), wake=wake):
            key = (item.get("kind"), item.get("target_session_id"), item.get("folder"), item.get("blocking"))
            if key not in seen:
                seen.add(key)
                waits.append(item)
    return waits
def envelope(**values):
    return {"schemaVersion": 1, "backend": "claude", **values}


def check_from_seq(from_seq, target_ref, leaf_ref, cursor):
    """fromSeq starts a first page at a row position (seq); it never mixes with a cursor, a leaf or a target."""
    if from_seq is None:
        return
    if type(from_seq) is not int or not 0 <= from_seq <= 2**53 - 1:
        raise ReaderError(400, "schema", "fromSeq must be a non-negative integer")
    if target_ref or leaf_ref or cursor:
        raise ReaderError(400, "schema", "fromSeq starts a first page; it cannot be combined with cursor, leafRef or targetRef")


def folder_role(cwd, manager_label=False):
    """A transcript with no host record: its role from its working folder (display only).

    The quick-worker folder holds quick workers and helpers. The manager-sessions folder also
    holds probes and smokes, so only a transcript whose first messages carry a Manager-Session
    label counts as a Manager there. Anything else stays unknown-role history."""
    leaf = re.split(r"[\\/]", str(cwd or "").rstrip("/\\"))[-1].lower()
    if leaf == "quick-worker":
        return "quick-worker"
    if leaf == "manager-sessions" and manager_label:
        return "manager"
    return None
def utf8_tail(text, size):
    return text.encode("utf-8")[-size:].decode("utf-8", errors="ignore") if size > 0 else ""


# Refine history scope. "budgeted" is the long-standing newest-first byte budget;
# "whole" is the same eligible rows with no budget and no crop, so the provider's
# cached prefix can grow instead of restarting at a ~50 KiB tail.
HISTORY_MODES = ("budgeted", "whole")
HISTORY_SEPARATOR = "\n\n---\n\n"


def check_history_mode(value):
    if type(value) is not str or value not in HISTORY_MODES:
        raise ReaderError(400, "schema", "historyMode must be 'budgeted' or 'whole'")
    return value


def utf16_units(text):
    """Length in UTF-16 code units, the unit JavaScript `String.length` and slice use."""
    return len(text.encode("utf-16-le")) // 2


# @beacon[
#   id=opc-pane@HistoryBlocks,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Shared newest-first eligible-prose accumulator: preserve the legacy UTF8 tail crop when budgeted or serialize every whole-history block, with stable IDs and UTF16 boundaries without duplicating prose in the response.,
# ]
class HistoryBlocks:
    """One exact Refine history serialization from newest-first eligible prose blocks.

    Budgeted preserves the existing accounting byte for byte: newest first,
    7-byte separators between blocks, and at most one UTF-8-safe tail of the
    oldest block that does not fit. Whole takes every eligible block, ignoring the
    budget. `finish` renders the historical `[USER]\\nprose\\n\\n---\\n\\n[ASSISTANT]\\nprose`
    text plus one cumulative UTF-16 end boundary per included block (the separator
    after a block is excluded, so `text.slice(previousEnd, end)` is exactly that block,
    with its leading separator for every block after the first).
    """

    def __init__(self, mode, budget_bytes):
        self.mode = check_history_mode(mode)
        self.budget_bytes = budget_bytes
        self.blocks = []  # (stable id, formatted block), newest first
        self.users = 0
        self._bytes = 0

    def add(self, block_id, label, prose):
        """Admit one block newest-first: 'fits', 'truncated' (oldest crop) or 'dropped'."""
        block = label + "\n" + prose
        if self.mode == "whole":
            self.blocks.append((block_id, block))
            return "fits"
        separator = len(HISTORY_SEPARATOR.encode("utf-8")) if self.blocks else 0
        room = self.budget_bytes - self._bytes - separator
        size = len(block.encode("utf-8"))
        if size > room:
            remaining = room - len((label + "\n…").encode("utf-8"))
            if remaining > 0:
                self.blocks.append((block_id, label + "\n…" + utf8_tail(prose, remaining)))
                return "truncated"
            return "dropped"
        self.blocks.append((block_id, block))
        self._bytes += separator + size
        return "fits"

    def finish(self):
        ordered = list(reversed(self.blocks))
        text = HISTORY_SEPARATOR.join(block for _, block in ordered)
        boundaries, end = [], 0
        for index, (block_id, block) in enumerate(ordered):
            end += (utf16_units(HISTORY_SEPARATOR) if index else 0) + utf16_units(block)
            boundaries.append({"id": block_id, "end": end})
        return text, boundaries
def stamp_seconds(value):
    """Native ISO-8601 record timestamp -> epoch seconds for display; anything else None."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None

# ------------------------------------------------------------------ recorded facts


_AGENT_ID = re.compile(r"[A-Za-z0-9_-]{1,256}\Z")


def _subagent_id(session_id):
    """Canonical subagent id from ``<parent>/agent-<agent_id>``, or None for a main session."""
    parent, sep, agent = session_id.partition("/agent-")
    if not sep:
        return None
    if not parent or not _AGENT_ID.fullmatch(agent):
        raise ReaderError(400, "schema", "malformed subagent session id")
    return agent


def recorded_session(session):
    """Normalize the recorded facts one read is addressed by.

    The caller passes Room's own row data (`Room.session(S)`'s data, or `trim_facts`): the recorded ``id``
    (Room's session id, or ``<parent>/agent-<agent_id>`` for a subagent), the engine's exact bare session UUID in
    ``engine_session_id`` (for stable item keys), the engine's recorded ``transcript_path``, and the one
    recorded ``copy`` decision ('live' | 'historical', `history_archive.select_copy`). Every one of them is a
    recorded fact: a missing id or engine session id is named as missing, and nothing here is derived from a
    file name, a cwd or a prefix. There is no root and no discovery; a missing path is the decoder's own
    ``copy_unavailable``. A historical session is read through the History archive, never through this module.
    """
    if not isinstance(session, dict):
        raise ReaderError(400, "schema", "session facts are required")
    copy = session.get("copy")
    if copy not in ("live", "historical"):
        raise ReaderError(400, "schema", "session copy must be 'live' or 'historical'")
    if copy == "historical":
        raise ReaderError(409, "historical_copy", "a historical session is read through the History archive")
    session_id = session.get("id")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ReaderError(400, "schema", "the recorded session id is required")
    clean_id = session_id.strip()
    agent_id = _subagent_id(clean_id)
    native = session.get("engine_session_id")
    if not isinstance(native, str) or not UUID.fullmatch(native):
        raise ReaderError(400, "schema", "the recorded engine_session_id must be the engine's exact session UUID")
    path = session.get("transcript_path")
    if path is not None and (not isinstance(path, str) or not path.strip()):
        raise ReaderError(400, "schema", "transcript_path must be the recorded file path or null")
    sender = session.get("sender")
    if sender is not None and not callable(sender):
        raise ReaderError(400, "schema", "sender must be a callable or None")
    return {"id": clean_id, "native_id": native, "transcript_path": path, "copy": "live",
            "sender": sender, "agent_id": agent_id}


def _read_items(facts):
    """The session's whole conversation through the one decoder: (records, merged items)."""
    records = claude_records.read_records(facts["transcript_path"])
    agent_id = facts["agent_id"] if "agent_id" in facts else _subagent_id(facts["id"])
    return records, claude_records.merge_answer(records, include_sidechain=agent_id is not None)


def _epoch(records):
    """A witness of exactly what was read: every record's identity, kind, provider id, timestamp and body length.

    It is not state and not a cache: every read is whole, so this only lets a browser refuse a cursor minted against
    a different read, and any record a rewrite adds, removes, renames or resizes changes it.
    """
    witness = hashlib.sha256()
    for record in records:
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        content = message.get("content")
        for part in (record.get("uuid"), record.get("type"), message.get("id"), record.get("timestamp")):
            witness.update(b"\x00" + str(part).encode("utf-8", "surrogatepass"))
        witness.update(b"\x00" + str(len(content) if isinstance(content, (list, str)) else 0).encode("ascii"))
    return witness.hexdigest()[:16]


def _json_bytes(value):
    """The recorded value's own UTF-8 byte count for display, or None when it records no value."""
    if value is None:
        return None
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return None


def call_preview(value):
    """The one preview descriptor over a call's own recorded input value (built here, never parsed from a transcript)."""
    if value is None:
        return {"schemaVersion": 1, "status": "unavailable", "reason": "input not recorded"}
    try:
        raw = json.dumps({"input": value}, ensure_ascii=False, allow_nan=False).encode("utf-8")
        text, root = parse_record(raw)
        return preview_data(text, root.members()["input"])
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        return {"schemaVersion": 1, "status": "unavailable", "reason": "input not describable"}


def call_status(call):
    """The status the call's own records state: its result's error flag, a stored result, or no result yet."""
    if call.get("status") == "error" or call.get("is_error") is True:
        return "error"
    if call.get("result") is not None or call.get("status") == "completed":
        return "stored"
    return "pending-or-missing"


def item_text(item):
    """One merged item's readable prose: an assistant message's text blocks, or the item's own text."""
    if item.get("kind") == "assistant":
        return "\n\n".join(block["text"] for block in item.get("text_blocks") or []
                           if isinstance(block, dict) and isinstance(block.get("text"), str) and block["text"])
    return item.get("text") if isinstance(item.get("text"), str) else ""


def _saved_artifact(records, call):
    """(relativePath, completeness) a synthetic-v1 tool_result recorded, read from the decoded record itself."""
    result_uuid = call.get("result_record_uuid")
    call_id = call.get("tool_use_id")
    if not isinstance(result_uuid, str) or not isinstance(call_id, str):
        return None
    for record in records:
        if record.get("uuid") != result_uuid or record.get("version") != SYNTHETIC_VERSION:
            continue
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict) or block.get("type") != "tool_result" or block.get("tool_use_id") != call_id:
                continue
            saved = block.get("savedArtifact")
            if not isinstance(saved, dict):
                return None
            rel, completeness = saved.get("relativePath"), saved.get("completeness")
            if isinstance(rel, str) and rel and completeness in ("full", "limited"):
                return rel, completeness
            return None
    return None


def _turn_facts(items, fork_at):
    """Per-call model/thinking labels and first/last turn times, from the merged items' own recorded fields."""
    models, levels = OrderedDict(), OrderedDict()
    records = unknown_models = unknown_levels = 0
    first = last = None
    for item in items:
        if item.get("kind") not in ("user", "assistant"):
            continue
        stamp = stamp_seconds(item.get("timestamp"))
        if fork_at is not None and (stamp is None or stamp < fork_at):
            continue
        if stamp is not None:
            first = stamp if first is None else min(first, stamp)
            last = stamp if last is None else max(last, stamp)
        if item.get("kind") != "assistant":
            continue
        records += 1
        model = item.get("model") if isinstance(item.get("model"), str) and item.get("model") else None
        level = item.get("effort") if isinstance(item.get("effort"), str) and item.get("effort") else None
        if model is None:
            unknown_models += 1
        else:
            models[model] = models.get(model, 0) + 1
        if level is None:
            unknown_levels += 1
        else:
            levels[level] = levels.get(level, 0) + 1
    out = {"status": "complete", "records": records, "models": list(models), "levels": list(levels),
           "modelsComplete": records > 0 and not unknown_models,
           "levelsComplete": records > 0 and not unknown_models and not unknown_levels}
    if first is not None:
        out["firstAt"] = first
    if last is not None:
        out["lastAt"] = last
    return out


# @beacon[
#   id=opc-pane@ClaudeReader,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The App's Claude conversation projection over the one decoder: every page is a whole read of the one recorded transcript path (no root, scan, cwd guess, index or cache), each row carries its own record's model/effort/time, a delivered mid-turn input renders as the sender's user row by source uuid with the delivery id as alias, and a live read error fails by name rather than falling back to History.,
# ]
class ClaudeReader:
    """Read one recorded Claude transcript, projected onto the App's conversation rows."""

    def __init__(self):
        self.lock = threading.RLock()
        self.handles, self.reverse = OrderedDict(), {}

    # -- opaque refs: a recorded path never reaches a browser

    def _ref(self, kind, identity):
        with self.lock:
            key = (kind, identity)
            existing = self.reverse.get(key)
            if existing is not None and existing in self.handles:
                self.handles.move_to_end(existing)
                return existing
            ref = secrets.token_urlsafe(24)
            self.handles[ref] = key
            self.reverse[key] = ref
            while len(self.handles) > HANDLE_LIMIT:
                old, value = self.handles.popitem(last=False)
                self.reverse.pop(value, None)
            return ref

    def _get(self, ref, kind):
        if not isinstance(ref, str) or not OPAQUE.fullmatch(ref):
            raise ReaderError(400, "schema", "invalid opaque " + kind + " handle")
        with self.lock:
            value = self.handles.get(ref)
        if value is None:
            raise ReaderError(409, "stale", "handle expired; reselect")
        if value[0] != kind:
            raise ReaderError(400, "schema", "wrong handle kind")
        return value[1]

    @staticmethod
    def _identity(facts):
        return (facts["id"], facts["native_id"], facts["transcript_path"])

    @staticmethod
    def _facts_of(recorded):
        return {"id": recorded[0], "native_id": recorded[1], "transcript_path": recorded[2],
                "copy": "live", "sender": None, "agent_id": _subagent_id(recorded[0])}

    # -- the one projection

    def _row(self, facts, item, epoch, session_key):
        """One merged item as the App's conversation row (the item's own facts, never a second parse)."""
        kind = item.get("kind")
        uid = item.get("id")
        queued = bool(item.get("queued"))
        delivery = item.get("delivery_id") if isinstance(item.get("delivery_id"), str) else None
        stamp = stamp_seconds(item.get("timestamp"))
        row = {"recordRef": self._ref("record", (self._identity(facts), epoch, uid)),
               "uuid": uid, "kind": kind, "scope": "main", "status": "stored",
               "text": None, "textBytes": 0, "partial": False, "time": stamp,
               "thinking": [], "calls": [], "orphanResults": [], "toolResults": 0,
               "isMeta": kind not in ("user", "assistant"), "originKind": None,
               "model": item.get("model"), "effort": item.get("effort")}
        if kind == "assistant":
            text = item_text(item)
            row["text"], row["textBytes"] = text, len(text.encode("utf-8"))
            for index, block in enumerate(item.get("thinking_blocks") or []):
                redacted = not isinstance(block.get("thinking"), str)
                row["thinking"].append({"blockIndex": index,
                                        "availability": "redacted" if redacted else "stored",
                                        "streaming": False,
                                        "text": None if redacted else block["thinking"],
                                        "textBytes": None if redacted else len(block["thinking"].encode("utf-8"))})
            for index, call in enumerate(item.get("tool_calls") or []):
                status = call_status(call)
                row["calls"].append({
                    "callRef": self._ref("call", (self._identity(facts), epoch, uid, call.get("tool_use_id"))),
                    "block": index, "id": call.get("tool_use_id"), "name": call.get("name"),
                    "status": status, "previewData": call_preview(call.get("input")),
                    "inputBytes": _json_bytes(call.get("input")),
                    "outputBytes": len(call["result"].encode("utf-8")) if isinstance(call.get("result"), str) else None,
                    "time": stamp, "resultTime": stamp_seconds(call.get("result_timestamp")),
                })
        elif kind == "orphan_tool_result":
            # A tool result whose call is not in the transcript: the record's own result text, never a fabricated call.
            text = item.get("result") if isinstance(item.get("result"), str) else ""
            row.update(kind="user", status="error" if item.get("is_error") else "stored",
                       text=text, textBytes=len(text.encode("utf-8")), toolResults=1,
                       orphanResults=[item["tool_use_id"]] if isinstance(item.get("tool_use_id"), str) else [],
                       originKind="orphan-tool-result")
        else:
            text = item.get("text") if isinstance(item.get("text"), str) else ""
            row["text"], row["textBytes"] = text, len(text.encode("utf-8"))
            if queued:
                # The typed origin, or `queued` when the record states none; the sender is a recorded lookup or not recorded.
                # The row keeps the decoder's own kind: a task notification stays a notice (meta), never Dan's words.
                origin = item.get("origin") if item.get("origin") in ("task-notification", "relay") else "queued"
                row.update(originKind=origin, queued=True, deliveryId=delivery)
                sender = None
                if facts["sender"] is not None and isinstance(item.get("source_uuid"), str):
                    sender = facts["sender"](item["source_uuid"])
                row["sender"] = sender if isinstance(sender, str) and sender.strip() else "not recorded"
            elif kind == "user":
                if facts["sender"] is not None and isinstance(uid, str):
                    sender = facts["sender"](uid)
                    row["sender"] = sender if isinstance(sender, str) and sender.strip() else "not recorded"
            elif kind not in ("user", "assistant"):
                row["originKind"] = item.get("origin") if isinstance(item.get("origin"), str) else kind
        message_id = None
        if kind == "assistant":
            message_id = item.get("message_id") if isinstance(item.get("message_id"), str) else uid
        elif kind in ("user", "orphan_tool_result"):
            message_id = uid
        if session_key and isinstance(message_id, str) and message_id:
            item_keys.stamp_row(row, session_key, message_id)
        row.update(conversation_rows.make_row_record(row, alias=delivery if (queued and delivery) else None))
        return row

    def _rows(self, facts, items, epoch):
        agent_id = facts["agent_id"] if "agent_id" in facts else _subagent_id(facts["id"])
        session_key = item_keys.claude_session(facts["native_id"], agent_id) if facts["native_id"] else None
        rows = []
        for item in items:
            row = self._row(facts, item, epoch, session_key)
            if row is None:
                continue
            row["seq"] = len(rows)
            rows.append(row)
        return rows

    @staticmethod
    def _address(facts):
        """The item-ref address the pages carry: the recorded session id, never a path and never a derived id."""
        return [facts["id"]]

    # -- pages

    # @beacon[
    #   id=opc-pane@ClaudeReader.events,
    #   slice_labels=opc-pane,opc-conversation,
    #   kind=ast,
    #   comment=One whole read of the recorded transcript (with include_sidechain=True and targetRef=None for /agent-<id> subagent sessions), projected onto the App's conversation rows and paged from fromSeq or the cursor's position; rows carry each record's own model/effort/time, calls carry their stored results, mid-turn queued inputs are the sender's user rows, and the page names its copy (live) and its own opaque refs. No index, cache, discovery or wall clock.,
    # ]
    def events(self, session, *, scope=None, cursor=None, from_seq=None, leaf=None, target=None, settle=False):
        """The session's conversation page; `settle` is accepted because every read here is already whole."""
        facts = recorded_session(session)
        if scope not in (None, "main"):
            raise ReaderError(409, "ambiguous",
                              "a Claude transcript is one main conversation; a subagent is its own session")
        check_from_seq(from_seq, target, leaf, cursor)
        records, items = _read_items(facts)
        epoch = _epoch(records)
        identity = self._identity(facts)
        rows = self._rows(facts, items, epoch)
        if leaf is not None:
            recorded, uid = self._get(leaf, "leaf")
            if recorded != identity:
                raise ReaderError(409, "stale-epoch", "leaf identity changed; reselect")
            if not any(row["uuid"] == uid for row in rows):
                raise ReaderError(409, "ambiguous", "leaf identity changed; reselect")
        if target is not None:
            recorded, target_epoch, target_uid = self._get(target, "target")
            if recorded != identity or target_epoch != epoch:
                raise ReaderError(409, "stale-epoch", "target epoch changed; reselect")
            if target_uid is not None and not any(row["uuid"] == target_uid for row in rows):
                raise ReaderError(409, "ambiguous", "target identity changed; reselect")
        start = 0
        if cursor is not None:
            recorded, position, cursor_epoch = self._get(cursor, "event-cursor")
            if recorded != identity or cursor_epoch != epoch:
                raise ReaderError(409, "stale-epoch", "cursor scope/epoch changed")
            start = position
        elif from_seq is not None:
            start = from_seq
        start = min(start, len(rows))
        selected, used, end = [], 0, start
        for number in range(start, len(rows)):
            row = rows[number]
            size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
            if size > PAGE_LIMIT - 32 * 1024:
                row = conversation_rows.limit_row(row, body_bytes=size, limit_bytes=PAGE_LIMIT)
                size = len(json.dumps(row).encode("utf-8"))
            if selected and (len(selected) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 32 * 1024):
                break
            selected.append(row)
            used += size
            end = number + 1
        more = end < len(rows)
        last_uuid = rows[-1]["uuid"] if rows else None
        page = envelope(
            sessionRef=self._ref("session", identity),
            scopeRef=self._ref("scope", identity + ("main",)),
            fileEpoch=epoch, copy="live", events=selected, branches=[], traces=[], diagnostics=[],
            indexRevision=len(records), snapshotRevision=len(rows), status="complete",
            hasMore=more,
            nextCursor=self._ref("event-cursor", (identity, end, epoch)) if more else None,
            deltaCursor=self._ref("event-cursor", (identity, len(rows), epoch)) if rows else None,
            change="snapshot",
            leafRef=self._ref("leaf", (identity, last_uuid)) if last_uuid else None,
            targetRef=self._ref("target", (identity, epoch, last_uuid)) if last_uuid and not facts["agent_id"] else None,
            rowsAhead=len(rows) - end,
            sourceProgress={"status": "complete", "kind": "native-transcript", "indexedRecords": len(records)},
        )
        return item_keys.stamp_refs(page, "claude", self._address(facts))

    # @beacon[
    #   id=opc-pane@ClaudeReader.subagents,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The one session's own subagent transcripts from claude_records.list_subagents beside its recorded path, normalized through recorded_session with canonical /agent-<id> session ids and labelled by the engine's own .meta.json sidecar (an unreadable one reads label not known); no folder search, no glob and no process or Send authority.,
    # ]
    def subagents(self, session, *, parent_title=None):
        """The one session's own subagent transcripts, labelled by their engine sidecars (never a search)."""
        facts = recorded_session(session)
        entries = ([] if (facts["agent_id"] or not facts["transcript_path"])
                   else claude_records.list_subagents(facts["transcript_path"]))
        heading = parent_title
        if not heading:
            for key in ("label", "title"):
                candidate = session.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    heading = candidate.strip()
                    break
        heading = heading or facts["native_id"] or "session"
        rows = []
        for entry in entries:
            agent = entry.get("agent_file_id")
            # The child's address is the parent's recorded id plus the engine's own agent id from the decoder's listing;
            # its transcript path is that listing's path, never a derived one.
            child = recorded_session({
                "id": facts["id"] + "/agent-" + str(agent),
                "engine_session_id": facts["native_id"],
                "transcript_path": entry.get("path"),
                "copy": "live",
                "sender": None,
            })
            identity = self._identity(child)
            label = entry.get("label") if isinstance(entry.get("label"), str) else ("agent-" + str(agent))
            rows.append({
                "id": child["id"],
                "sessionRef": self._ref("session", identity),
                "scopeRef": self._ref("scope", identity + ("main",)),
                "uuid": facts["native_id"], "copy": "live",
                "title": heading + " ▸ " + label,
                "status": "complete", "source": "native", "state": "transcript-observed",
                "agentId": agent, "agentType": entry.get("agent_type"), "description": entry.get("description"),
                "labelStatus": entry.get("status"), "labelError": entry.get("error"),
                "capabilities": {"history": True, "live": True, "inspect": True, "nativeInput": False,
                                 "controls": False, "context": False, "subagents": False},
            })
        return envelope(sessions=rows, diagnostics=[], hasMore=False, nextCursor=None,
                        status="complete", copy="live")

    # @beacon[
    #   id=opc-pane@ClaudeReader.turn_facts,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Per-call model/thinking labels and first/last turn times from one whole transcript read: each assistant item's own model and effort, user and assistant timestamps, a labelled fork counting only turns at or after its recorded boundary, and honest incompleteness when a call states no model or level.,
    # ]
    def turn_facts(self, session, *, fork_at=None):
        """Per-call model/thinking labels and first/last turn times, from the transcript's own records."""
        facts = recorded_session(session)
        _records, items = _read_items(facts)
        boundary = (float(fork_at) if isinstance(fork_at, (int, float)) and not isinstance(fork_at, bool) else None)
        return _turn_facts(items, boundary)

    # @beacon[
    #   id=opc-pane@ClaudeReader.context,
    #   slice_labels=opc-pane,opc-conversation,
    #   kind=ast,
    #   comment=Frozen Refine history, admitted through conversation_rows.context_prose from the rows' own facts (genuine user/assistant prose, settled and stored), newest first back from the pinned leaf with whole/budgeted HistoryBlocks; subagent targets are refused as read-only, a target older than the current read answers stale-epoch, and a message not on the path answers missing.,
    # ]
    def context(self, target, target_revision, budget_bytes=50 * 1024, history_mode="budgeted", before=None):
        """Build the pinned conversation's frozen history for Refine from the same one whole read."""
        mode = check_history_mode(history_mode)
        if mode == "budgeted" and (type(budget_bytes) is not int or not 5 * 1024 <= budget_bytes <= 400 * 1024):
            raise ReaderError(400, "schema", "native context budget must be 5–400 KiB")
        if type(target_revision) is not int or not 0 <= target_revision <= 2**53 - 1:
            raise ReaderError(400, "schema", "invalid targetRevision")
        recorded, epoch, leaf_uuid = self._get(target, "target")
        facts = self._facts_of(recorded)
        if facts["agent_id"] is not None:
            raise ReaderError(409, "ambiguous", "subagents are read-only and never a Refine context target")
        records, items = _read_items(facts)
        if _epoch(records) != epoch:
            raise ReaderError(409, "stale-epoch", "target epoch changed; reselect")
        rows = self._rows(facts, items, epoch)
        positions = {row["uuid"]: index for index, row in enumerate(rows)}
        if leaf_uuid not in positions:
            raise ReaderError(409, "ambiguous", "that message is not on this conversation")
        history, diagnostics = HistoryBlocks(mode, budget_bytes), []
        found = before is None
        for row in reversed(rows[:positions[leaf_uuid] + 1]):
            if not found:
                found = row["uuid"] == before
                continue
            if row["kind"] not in ("user", "assistant"):
                diagnostics.append({"uuid": row["uuid"], "reason": "control-or-metadata"})
                continue
            admitted = conversation_rows.context_prose(row)
            if admitted is None:
                diagnostics.append({"uuid": row["uuid"], "reason": "excluded-or-body-limit"})
                continue
            label, prose = admitted
            status = history.add(row["uuid"] or "row:" + str(row["seq"]), label, prose)
            if status != "fits":
                if status == "truncated":
                    history.users += row["kind"] == "user"
                break
            history.users += row["kind"] == "user"
        if not found:
            raise ReaderError(409, "missing", "that message is not on this conversation's main path")
        result, boundaries = history.finish()
        return envelope(targetRef=target, targetRevision=target_revision, copy="live",
                        leafRef=self._ref("leaf", (recorded, leaf_uuid)),
                        sessionRef=self._ref("session", recorded),
                        scopeRef=self._ref("scope", recorded + ("main",)),
                        fileEpoch=epoch, leafUuid=leaf_uuid, indexRevision=len(records),
                        text=result, bytes=len(result.encode("utf-8")), turns=len(boundaries),
                        users=history.users, historyMode=mode, historyBoundaries=boundaries,
                        exclusions=diagnostics[:100], status="stored")

    def validate_target(self, target):
        """Whether a pinned target is still exactly the conversation this read names."""
        recorded, epoch, leaf_uuid = self._get(target, "target")
        facts = self._facts_of(recorded)
        if facts["agent_id"] is not None:
            raise ReaderError(409, "ambiguous", "subagents are read-only and never a Refine context target")
        records, items = _read_items(facts)
        if _epoch(records) != epoch:
            raise ReaderError(409, "stale-epoch", "target epoch changed; reselect")
        if leaf_uuid is not None and not any(row["uuid"] == leaf_uuid for row in self._rows(facts, items, epoch)):
            raise ReaderError(409, "ambiguous", "target identity changed; reselect")
        return envelope(targetRef=target, fileEpoch=epoch, copy="live", leafUuid=leaf_uuid,
                        scopeRef=self._ref("scope", recorded + ("main",)),
                        indexRevision=len(records), status="valid")

    # @beacon[
    #   id=opc-pane@ClaudeReader.snapshot,
    #   slice_labels=opc-pane,opc-conversation,
    #   kind=ast,
    #   comment=One tool call's stored snapshot from the same whole read: its recorded input, its stored result, the recorded diff evidence, its own status and times, and a labelled artifact handle for a synthetic-v1 saved artifact; a changed conversation answers stale-epoch and an oversized snapshot is refused, never cropped.,
    # ]
    def snapshot(self, call_ref, file_epoch):
        """The exact call's stored input/output/diff, from the transcript's own record for that call."""
        recorded, epoch, item_id, call_id = self._get(call_ref, "call")
        if file_epoch != epoch:
            raise ReaderError(409, "stale-epoch", "call witness changed; reselect")
        facts = self._facts_of(recorded)
        records, items = _read_items(facts)
        if _epoch(records) != epoch:
            raise ReaderError(409, "stale-epoch", "call witness changed; reselect")
        item = next((item for item in items if item.get("id") == item_id), None)
        if item is None:
            raise ReaderError(409, "stale", "the call's message is no longer in this conversation")
        call = next((call for call in item.get("tool_calls") or [] if call.get("tool_use_id") == call_id), None)
        if call is None:
            raise ReaderError(409, "stale", "that tool call is no longer in this conversation")
        status = call_status(call)
        input_text = (json.dumps(call.get("input"), ensure_ascii=False) if call.get("input") is not None else None)
        output = call.get("result") if isinstance(call.get("result"), str) else None
        counts = [len(value.encode("utf-8")) if isinstance(value, str) else None for value in (input_text, output)]
        if sum(value or 0 for value in counts) > BODY_LIMIT:
            raise ReaderError(413, "body-limit", "combined stored snapshot exceeds 8 MiB; not cropped")
        artifact = None
        saved = _saved_artifact(records, call)
        if saved is not None:
            artifact = self._ref("artifact", (call_ref, epoch, recorded, saved[0], saved[1]))
        return envelope(callRef=call_ref, fileEpoch=epoch, copy="live",
                        input=input_text, output=output,
                        diff=claude_diff(call.get("name"), call.get("input"), call.get("tool_use_result"), status),
                        inputBytes=counts[0], outputBytes=counts[1], status=status,
                        inputAvailability="stored" if input_text is not None else "missing",
                        outputAvailability="stored" if output is not None else status,
                        caption="stored", artifactRef=artifact, provenance="recorded-jsonl",
                        time=stamp_seconds(item.get("timestamp")),
                        resultTime=stamp_seconds(call.get("result_timestamp")))

    def artifact(self, artifact_ref, call_ref, file_epoch):
        """One recorded synthetic-v1 saved artifact, read only from its own tool-results file."""
        expected, epoch, recorded, rel, completeness = self._get(artifact_ref, "artifact")
        if (expected, epoch) != (call_ref, file_epoch):
            raise ReaderError(409, "ambiguous", "artifact call/epoch witness mismatch")
        self.snapshot(call_ref, file_epoch)
        facts = self._facts_of(recorded)
        base = Path(facts["transcript_path"]).parent / "tool-results"
        source = base / rel
        try:
            approved, resolved = base.resolve(), source.resolve()
        except OSError as error:
            raise ReaderError(404, "missing", "artifact path cannot be resolved: " + str(error)[:120]) from None
        if approved not in resolved.parents:
            raise ReaderError(403, "containment", "artifact outside approved tool-results")
        try:
            size = resolved.stat().st_size
        except OSError as error:
            raise ReaderError(404, "missing", "artifact missing: " + str(error)[:120]) from None
        if size > SOURCE_LIMIT:
            raise ReaderError(413, "source-limit", "artifact source exceeds 16 MiB")
        try:
            raw = resolved.read_bytes()
        except OSError as error:
            raise ReaderError(404, "missing", "artifact unreadable: " + str(error)[:120]) from None
        if len(raw) > BODY_LIMIT:
            raise ReaderError(413, "body-limit", "saved artifact exceeds 8 MiB; not cropped")
        try:
            text = raw.decode("utf-8")
        except UnicodeError as error:
            raise ReaderError(409, "unsupported", "artifact is not UTF-8 text") from error
        return envelope(artifactRef=artifact_ref, callRef=call_ref, fileEpoch=file_epoch, copy="live",
                        text=text, bytes=len(raw), availability="stored", completeness=completeness,
                        caption="saved " + completeness + " artifact; recorded snapshot unchanged")
