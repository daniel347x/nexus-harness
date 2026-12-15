"""Per-turn and per-tool-call extraction, tool-time taxonomy classification, and History fact projection.

Reads strictly from engine-native records (Claude JSONL via claude_records, OpenCode messages
via opencode_records/History originals, or stored History bodies). Zero host_receipts, zero
wording_kind prose classification, zero oc_stamp, zero engine.meta, zero ~/.claude/projects scans,
zero backfill_turns globs, and zero runtime PRAGMA table_info probes.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import tomllib
import zlib

import claude_records as claude_dec
from usage_db_store import READ_COLUMNS, upsert_tool_call, upsert_turn

FACTS_VERSION = 1
TOOL_TAXONOMY_PATH = Path(__file__).resolve().parent.parent / "config" / "tool_taxonomy.toml"
TOOL_TAXONOMY_KEYS = ("shell_tools", "classes", "prefix_strip", "link_classes")
WAITS_VERSION = "w1"
INPUT_STRING_CAP = 8000
SHELL_COMMAND_KEYS = ("command", "cmd")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write", "multiedit", "patch", "apply_patch"}
PATCH_RX = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M)
BG_RX = re.compile(
    r"running in background with ID: (\w+)|moved to the background \(shell ID: (\w+)\)|\b(sh_[0-9A-Za-z]{16,})",
    re.I,
)
EXIT_RX = re.compile(r"\(exit code (-?\d+)\)|^Exit code (-?\d+)", re.M)
HEREDOC_RX = re.compile(r"(<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2([^\n]*)\n)(.*?\n\3(?:\n|\Z))", re.S)
TAG = lambda name, text: (re.search(rf"<{name}>([^<]*)</{name}>", text or "") or [None, None])[1]  # noqa: E731
OC_NOTICE_ID = re.compile(r'^<(?:shell|background-result kind="shell") id="([^"]+)"(?:[^>]*\bstate="([^"]*)")?')
NOTICE_RX = re.compile(r"^\s*<task-notification>")

# Kept public for 9e (scripts/memory/l1_history.py).
RECOVERY_RX = re.compile(
    r"^continue\nThe previous native turn ended|^continue\s*$|Transport recovery|"
    r"session was interrupted|Continue where you left off",
    re.I,
)

TURN_COLUMNS = (
    "id", "session_id", "at", "input_id", "kind", "kind_source", "sender", "sender_kind", "absorbed",
    "leg", "leg_source", "leg_check", "stamp_row", "source", "socket", "line",
)
TOOL_COLUMNS = (
    "id", "session_id", "call_id", "call_row", "tool", "input", "started_at", "ended_at", "background",
    "run_id", "notice_at", "class", "class_rules", "edited_paths", "exit_status", "exit_code", "source",
    "waits_on_kind", "waits_on",
)


# ------------------------------------------------------------------------------------------------ tool classes


def _load_tool_taxonomy(path: Path | None = None) -> dict:
    """Load and validate config/tool_taxonomy.toml fail-closed."""
    source = Path(path) if path is not None else TOOL_TAXONOMY_PATH
    rules = tomllib.loads(source.read_text(encoding="utf-8"))
    problems = []
    if rules.get("schema_version") != 1:
        problems.append(f"{source}: schema_version is not 1")
    if not str(rules.get("rules_version") or "").strip():
        problems.append(f"{source}: no rules_version")
    if "cli_event_classes" in rules:
        problems.append(f"{source}: cli_event_classes is retired (PB-Q3)")
    problems += [f"{source}: missing {key}" for key in TOOL_TAXONOMY_KEYS if not rules.get(key)]
    if problems:
        raise ValueError("; ".join(problems))
    return rules


TT_VERSION = _load_tool_taxonomy()["rules_version"]


# @beacon[
#   id=usage-db-turns@ToolClasses,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Loads config/tool_taxonomy.toml with stdlib tomllib and classifies stored tool calls in array order, splitting waiting into waiting_agent and process waits.,
# ]
class ToolClasses:
    """Deterministic tool-time classifier over config/tool_taxonomy.toml."""

    def __init__(self, version: str | None = None, *, path: Path | None = None):
        rules = _load_tool_taxonomy(path)
        self.version = version or rules["rules_version"]
        self.shell_tools = set(rules["shell_tools"])
        self.classes = [
            (
                c["id"],
                set(c.get("tools") or ()),
                [re.compile(p) for p in c.get("tool_patterns") or ()],
                [re.compile(p, re.I) for p in c.get("shell") or ()],
            )
            for c in rules["classes"]
        ]
        self.added = [
            (c["id"], [re.compile(p, re.I | re.S) for p in c.get("extra_shell") or ()])
            for c in rules["classes"]
        ]
        self.strip = [re.compile(p, re.I | re.S) for p in rules.get("prefix_strip") or ()]
        split = rules.get("waiting_split") or {}
        self.process = [re.compile(p, re.I | re.S) for p in (split.get("process") or {}).values()]
        self.watch = re.compile(split["watch_script"], re.I) if split.get("watch_script") else None
        self.names_session = re.compile(split["names_a_session"]) if split.get("names_a_session") else None
        self.agent_tools = set(split.get("agent_tools") or ())
        self.link = [cid for cid in rules.get("link_classes") or () if any(c[0] == cid for c in self.classes)]

    def _tt03(self, name, cmd):
        shell = name in self.shell_tools
        for cid, tools, patterns, shells in self.classes:
            if name in tools or any(p.search(name) for p in patterns):
                return cid
            if shell and any(p.search(cmd) for p in shells):
                return cid
        return "other"

    def classify(self, name, cmd):
        found = self._tt04(name or "", cmd or "")
        return self._split(name or "", cmd or "") if found == "waiting" and self.process else found

    def _split(self, name, cmd):
        if name in self.agent_tools or name not in self.shell_tools:
            return "waiting_agent"
        process = any(p.search(cmd) for p in self.process) or (
            self.watch is not None
            and self.watch.search(cmd)
            and not (self.names_session and self.names_session.search(cmd))
        )
        if not process:
            return "waiting_agent"
        stripped = self._stripped(cmd)
        for cid, _tools, _patterns, shells in self.classes:
            if cid in self.link and any(p.search(text) for p in shells for text in (cmd, stripped)):
                return cid
        for cid, patterns in self.added:
            if cid in self.link and any(p.search(cmd) for p in patterns):
                return cid
        return "waiting_process"

    def _stripped(self, cmd):
        stripped, previous = cmd, None
        while previous != stripped:
            previous = stripped
            for pattern in self.strip:
                stripped = pattern.sub("", stripped, count=1)
        return stripped

    def _tt04(self, name, cmd):
        first = self._tt03(name, cmd)
        if first != "other" or name not in self.shell_tools:
            return first
        stripped = self._stripped(cmd)
        second = self._tt03(name, stripped)
        if second != "other":
            return second
        return next((cid for cid, patterns in self.added if any(p.search(cmd) for p in patterns)), "other")


_CLASSES: dict[str | None, ToolClasses] = {}


def tool_classes(version=None) -> ToolClasses:
    if not version:
        if None not in _CLASSES:
            classes = ToolClasses()
            _CLASSES[None] = _CLASSES.setdefault(classes.version, classes)
        return _CLASSES[None]
    if version not in _CLASSES:
        _CLASSES[version] = ToolClasses(version)
    return _CLASSES[version]


def class_of(tool, stored_input, version=None):
    version = version or tool_classes().version
    try:
        value = json.loads(stored_input) if isinstance(stored_input, str) else stored_input
    except ValueError:
        value = stored_input
    return tool_classes(version).classify(tool, command_of(tool, value))


SID = r"(?:ses_[0-9A-Za-z]{20,40}|cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|agy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
SEAT = r"(?:oc_seat\.sh|oc_seat\.py|oc\.sh\s+seat|oc\.sh\s+claude|oc_claude\.py)['\"]?"
SEAT_WAIT = re.compile(rf"{SEAT}\s+(?:--\S+\s+\S+\s+)*wait\b([^;&|\n]*)")
SEAT_RESUME = re.compile(rf"{SEAT}\s+(?:--\S+\s+\S+\s+)*resume\s+({SID})")
WAIT_ON = re.compile(rf"--wait-on[= ]\s*({SID})")
SOCKET_ARG = re.compile(r"--socket[= ]\s*['\"]?(\[ap:[A-Za-z0-9]{6}\]|[0-9a-f]{8})")
LOOP = re.compile(r"\b(?:until|while)\b(.*?)(?:;|\n)\s*do\b", re.S)
SHELL_WAIT = re.compile(r"(?:^|[;&|(\n]|\bdo|\bthen)\s*wait\s+(\$\{?\w+\}?|\$!|\d+)")
LOOP_PID = re.compile(r"kill\s+-0\s+(\$\{?\w+\}?|\d+)|/proc/(\$\{?\w+\}?|\d+)\b|ps\s+-p\s+(\$\{?\w+\}?|\d+)")
LOOP_PATH = re.compile(
    r"(?:\[\[?|\btest)\s+(?:!\s+)?-[efsdr]\s+(['\"]?)([^\s'\"\]]+)\1|\bls\s+(?:-\w+\s+)*(['\"]?)([^\s'\";|&>]+)\3"
)
TMUX_TARGET = re.compile(r"\btmux\s+(?:wait-for\s+(?:-\w\s+)?([^\s'\";|&]+)|[^;&|\n]*?\s-t\s*(['\"]?)([^\s'\";|&]+)\2)")
SSH = re.compile(r"(?:^|[\s;&|(])ssh\s+([^;&|\n]*)")
SSH_ARG_OPTIONS = set("bcDEeFIiJLlmOopQRSWw")


def _ssh_host(rest):
    words = rest.split()
    skip = False
    for word in words:
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            skip = len(word) == 2 and word[1] in SSH_ARG_OPTIONS
            continue
        return word.strip("'\"")
    return None


def waits_of(tool, stored_input):
    """(waits_on_kind, waits_on) named explicitly by one stored shell tool call, else (None, None)."""
    if tool not in tool_classes().shell_tools:
        return None, None
    try:
        value = json.loads(stored_input) if isinstance(stored_input, str) else stored_input
    except ValueError:
        value = stored_input
    command = command_of(tool, value)
    if not isinstance(command, str) or not command.strip():
        return None, None
    bare = HEREDOC_RX.sub(lambda m: m[1] + " " + m[4], command)
    stripped, previous = bare, None
    while previous != stripped:
        previous = stripped
        for pattern in tool_classes().strip:
            stripped = pattern.sub("", stripped, count=1)
    for text in (stripped, bare):
        wait = SEAT_WAIT.search(text)
        if wait:
            ids = re.findall(SID, wait.group(1))
            if ids:
                return "session", ",".join(dict.fromkeys(ids))
            socket = SOCKET_ARG.search(wait.group(1))
            if socket:
                return "session", socket.group(1)
        found = WAIT_ON.search(text) or (SEAT_RESUME.search(text) if "--no-wait" not in text else None)
        if found:
            return "session", found.group(1)
        found = SHELL_WAIT.search(text)
        if found:
            return "pid", found.group(1)
        for loop in LOOP.finditer(text):
            found = LOOP_PID.search(loop.group(1))
            if found:
                return "pid", next(g for g in found.groups() if g)
            found = LOOP_PATH.search(loop.group(1))
            if found:
                return "path", found.group(2) or found.group(4)
        found = TMUX_TARGET.search(text)
        if found:
            return "tmux", found.group(1) or found.group(3)
        found = SSH.search(text)
        if found:
            host = _ssh_host(found.group(1))
            if host:
                return "host", host
    return None, None


# @beacon[
#   id=usage-db-turns@reclass,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Re-derives stored tool_calls when config/tool_taxonomy.toml rules_version or WAITS_VERSION changes using stored tool name and input alone.,
# ]
def reclass(db, version=None, limit=None, waits=WAITS_VERSION):
    """Re-classify stored tool_calls rows when rules_version or waits derivation advances."""
    from usage_db_store import state_get, state_put

    version = version or tool_classes().version
    target = {"rules": version, "waits": waits}
    state = state_get(db, "tool_calls_derivation") or {}
    if {k: state.get(k) for k in target} == target and state.get("done"):
        return 0
    after = state.get("after", 0) if {k: state.get(k) for k in target} == target else 0
    rows = db.execute(
        "SELECT rowid, id, tool, input FROM tool_calls WHERE rowid>? ORDER BY rowid"
        + (" LIMIT ?" if limit else ""),
        (after, limit) if limit else (after,),
    ).fetchall()
    db.executemany(
        "UPDATE tool_calls SET class=?, class_rules=?, waits_on_kind=?, waits_on=? WHERE id=?",
        [(class_of(tool, stored, version), version, *waits_of(tool, stored), ident) for _rowid, ident, tool, stored in rows],
    )
    state_put(
        db,
        "tool_calls_derivation",
        {**target, "after": rows[-1][0] if rows else after, "done": not limit or len(rows) < limit},
    )
    return len(rows)


# ------------------------------------------------------------------------------------------------ pure helpers


def iso_ms(value):
    if not isinstance(value, str):
        return None
    try:
        return int(round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000))
    except (ValueError, OverflowError):
        return None


def _ms(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    return ""


def capped(value):
    """Serialize tool input JSON keeping shell commands whole and capping other long strings."""
    def walk(item, key=None):
        if isinstance(item, dict):
            return {k: walk(v, k) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v) for v in item]
        if isinstance(item, str) and key not in SHELL_COMMAND_KEYS and len(item) > INPUT_STRING_CAP:
            return item[: INPUT_STRING_CAP - 1000] + f"…[{len(item) - INPUT_STRING_CAP + 1000} chars cut]…" + item[-1000:]
        return item

    try:
        return json.dumps(walk(value), ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError, RecursionError):
        return json.dumps(str(value)[:INPUT_STRING_CAP])


def command_of(name, value):
    if isinstance(value, dict):
        for key in SHELL_COMMAND_KEYS:
            if isinstance(value.get(key), str):
                return value[key]
    return json.dumps(value, ensure_ascii=False, default=str) if value is not None else ""


def edited_paths(name, value):
    if name not in EDIT_TOOLS or not isinstance(value, dict):
        return None
    paths = [value[k] for k in ("file_path", "filePath", "notebook_path", "path") if isinstance(value.get(k), str)]
    for key in ("patchText", "patch_text", "patch", "input"):
        if isinstance(value.get(key), str):
            paths += [a or b for a, b in PATCH_RX.findall(value[key])]
    paths = list(dict.fromkeys(p.strip() for p in paths if p and p.strip()))
    return json.dumps(paths, ensure_ascii=False) if paths else None


def _exit_code(text):
    found = EXIT_RX.search(text or "")
    return int(next(g for g in found.groups() if g is not None)) if found else None


def _new_call(step, call_id, call_row, name, value, started):
    return {
        "step": step,
        "call_id": str(call_id),
        "call_row": call_row,
        "tool": str(name or "unknown"),
        "raw": value,
        "started_at": started,
        "ended_at": None,
        "background": 1 if isinstance(value, dict) and (value.get("run_in_background") or value.get("background")) else 0,
        "run_id": None,
        "notice_at": None,
        "exit_status": "unknown",
        "exit_code": None,
    }


# ------------------------------------------------------------------------------------------------ engine-record parsers


def claude_items(records, *, subagent: bool = False):
    """Parse native Claude transcript records into (steps, turns, calls, notices) via claude_records.queued_delivery."""
    steps, turns, calls, notices, mids, by_id = [], [], [], [], {}, {}
    for r in records:
        if not isinstance(r, dict) or r.get("isMeta") or (r.get("isSidechain") and not subagent):
            continue
        kind, at = r.get("type"), iso_ms(r.get("timestamp"))
        msg = r.get("message") if isinstance(r.get("message"), dict) else {}
        content = msg.get("content")
        if kind == "assistant":
            mid = str(msg.get("id") or r.get("uuid") or len(steps))
            pos = mids.get(mid)
            if pos is None:
                pos = mids[mid] = len(steps)
                steps.append({"i": pos, "id": mid, "k": "assistant", "t": at or 0})
            for index, b in enumerate(content if isinstance(content, list) else ()):
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    ident = b.get("id") or f"{r.get('uuid') or mid}:{index}"
                    if ident not in by_id:
                        by_id[ident] = _new_call(pos, ident, "claude:" + mid, b.get("name"), b.get("input"), at)
                        calls.append(by_id[ident])
        elif kind == "user":
            blocks = content if isinstance(content, list) else []
            results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            if results:
                use = r.get("toolUseResult") if isinstance(r.get("toolUseResult"), dict) else {}
                for b in results:
                    call = by_id.get(b.get("tool_use_id"))
                    if call is None or call["ended_at"] is not None:
                        continue
                    text = _result_text(b.get("content"))
                    call["ended_at"] = at
                    call["exit_status"] = "error" if b.get("is_error") else "ok"
                    call["exit_code"] = _exit_code(text[:400]) if b.get("is_error") else None
                    run = use.get("backgroundTaskId") if len(results) == 1 else None
                    found = BG_RX.search(text[:600]) if call["background"] or run else None
                    call["run_id"] = run or (next(g for g in found.groups() if g) if found else None)
                    if call["run_id"]:
                        call["background"] = 1
                continue
            text = content if isinstance(content, str) else _result_text(blocks)
            origin = r.get("origin") if isinstance(r.get("origin"), dict) else {}
            notice = origin.get("kind") == "task-notification" or r.get("turnOrigin") == "task_notification"
            steps.append({"i": len(steps), "k": "synthetic" if notice else "user", "t": at or 0, "text": (text or "")[:2000]})
            turns.append(
                {
                    "step": steps[-1],
                    "at": at,
                    "input_id": r.get("uuid"),
                    "text": text or "",
                    "runtime": notice,
                    "absorbed": "after-turn",
                }
            )
            if notice or NOTICE_RX.match(text or ""):
                notices.append(_claude_notice(text, at))
        else:
            queued = claude_dec.queued_delivery(r)
            if queued:
                notice = queued["origin"] == "task-notification"
                steps.append(
                    {"i": len(steps), "k": "synthetic" if notice else "user", "t": at or 0, "text": queued["text"][:2000]}
                )
                turns.append(
                    {
                        "step": steps[-1],
                        "at": at,
                        "input_id": queued["source_uuid"] or r.get("uuid"),
                        "text": queued["text"],
                        "runtime": notice,
                        "absorbed": "mid-turn",
                        "queued": True,
                    }
                )
                if notice:
                    notices.append(_claude_notice(queued["text"], at))
    return steps, turns, calls, notices


def _claude_notice(text, at):
    status = (TAG("status", text) or "").strip() or None
    return {
        "at": at,
        "tool_use_id": (TAG("tool-use-id", text) or "").strip() or None,
        "run_id": (TAG("task-id", text) or "").strip() or None,
        "status": status,
        "exit_code": _exit_code(text),
    }


def opencode_items(messages):
    """Parse native OpenCode API/original messages into (steps, turns, calls, notices)."""
    steps, turns, calls, notices, prev_end = [], [], [], [], True
    for m in messages:
        if not isinstance(m, dict):
            continue
        typ = str(m.get("type") or "?")
        clock = m.get("time") if isinstance(m.get("time"), dict) else {}
        created = _ms(clock.get("created"))
        if typ == "assistant":
            pos = len(steps)
            steps.append({"i": pos, "id": m.get("id"), "k": "assistant", "t": created or 0})
            for part in m.get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "tool":
                    continue
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                times = state.get("time") if isinstance(state.get("time"), dict) else {}
                meta = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
                started = _ms(times.get("ran")) or _ms(times.get("created")) or _ms(clock.get("streamed")) or created
                call = _new_call(
                    pos,
                    part.get("id") or part.get("callID") or f"{m.get('id')}:{len(calls)}",
                    "opencode:" + str(m.get("id")),
                    part.get("name") or part.get("tool"),
                    state.get("input"),
                    started,
                )
                status = state.get("status")
                call["exit_status"] = {"completed": "ok", "error": "error"}.get(status, "unknown")
                call["ended_at"] = _ms(times.get("completed")) or (
                    _ms(clock.get("completed")) if status in ("completed", "error") else None
                )
                if isinstance(meta.get("exit"), int) and not isinstance(meta.get("exit"), bool):
                    call["exit_code"] = meta["exit"]
                if meta.get("shellID"):
                    call["background"], call["run_id"] = 1, str(meta["shellID"])
                calls.append(call)
            prev_end = m.get("finish") not in ("tool-calls",)
            continue
        text = m.get("command") if typ == "shell" else m.get("text")
        text = text if isinstance(text, str) else ""
        steps.append(
            {
                "i": len(steps),
                "id": m.get("id"),
                "k": typ,
                "t": created or 0,
                "text": (m.get("text") if isinstance(m.get("text"), str) else "")[:2000],
            }
        )
        if typ in ("user", "synthetic", "shell"):
            turns.append(
                {
                    "step": steps[-1],
                    "at": created,
                    "input_id": m.get("id"),
                    "text": text,
                    "runtime": typ == "synthetic",
                    "absorbed": "after-turn" if prev_end else "mid-turn",
                    "message": {k: m[k] for k in ("metadata", "info") if k in m},
                }
            )
            if typ == "synthetic":
                meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
                found = OC_NOTICE_ID.match(text)
                notices.append(
                    {
                        "at": created,
                        "tool_use_id": meta.get("callID"),
                        "run_id": meta.get("shellID") or meta.get("jobID") or (found.group(1) if found else None),
                        "status": meta.get("state") or (found.group(2) if found else None),
                        "exit_code": meta.get("exit") if isinstance(meta.get("exit"), int) else None,
                    }
                )
        elif typ == "idle":
            prev_end = True
    return steps, turns, calls, notices


def body_items(backend, body):
    """Parse a History body into (steps, turns, calls, notices)."""
    steps, turns, calls, notices = [], [], [], []
    for value in body if isinstance(body, list) else ():
        if not isinstance(value, dict):
            continue
        at = value.get("ts") if isinstance(value.get("ts"), int) else None
        if value.get("role") == "assistant":
            pos = len(steps)
            steps.append({"i": pos, "id": value.get("id"), "k": "assistant", "t": at or 0})
            for n, tool in enumerate(value.get("tools") or ()):
                call = _new_call(
                    pos,
                    tool.get("id") or f"{value.get('id') or value.get('seq')}:{n}",
                    f"{backend}:{value['id']}" if value.get("id") else None,
                    tool.get("name"),
                    {"preview": tool.get("preview")},
                    at,
                )
                call["exit_status"] = tool.get("status") if tool.get("status") in ("ok", "error") else "unknown"
                calls.append(call)
            continue
        origin, text = value.get("origin"), value.get("text") or ""
        runtime = origin in ("task-notification", "synthetic")
        steps.append(
            {
                "i": len(steps),
                "id": value.get("id"),
                "k": "synthetic" if runtime else "shell" if origin == "shell" else "user",
                "t": at or 0,
                "text": text[:2000],
            }
        )
        turns.append(
            {
                "step": steps[-1],
                "at": at,
                "input_id": value.get("id"),
                "text": text,
                "runtime": runtime,
                "absorbed": "mid-turn" if origin in ("queued", "steer", "relay") else "after-turn",
            }
        )
        if runtime:
            found = OC_NOTICE_ID.match(text)
            notices.append(
                _claude_notice(text, at)
                if not found
                else {"at": at, "tool_use_id": None, "run_id": found.group(1), "status": found.group(2), "exit_code": None}
            )
    return steps, turns, calls, notices


# ------------------------------------------------------------------------------------------------ structural facts (zero wording_kind, zero host_receipts)


def _filter_own_steps(session: dict, steps: list[dict]) -> list[dict]:
    forked = bool(session.get("forked_from") or session.get("kind") == "fork")
    created = session.get("created") or 0
    if forked and created > 0:
        return [s for s in steps if not s.get("t") or s["t"] >= created]
    return steps


# @beacon[
#   id=usage-db-turns@build_facts,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Builds structural turn and tool_call facts strictly from engine-native records (zero host_receipts, zero wording_kind prose classification, zero oc_stamp).,
# ]
def build_facts(items, *, session: dict, manager: bool = False, source: str = "live") -> dict:
    """Build structural turn and tool_call facts solely from engine records."""
    steps, turns, calls, notices = items
    warnings = Counter()
    owned = _filter_own_steps(session, steps) if steps else []
    position = {id(step): n for n, step in enumerate(owned)}
    rows = []
    mine = [t for t in turns if id(t["step"]) in position]
    for ordinal, t in enumerate(mine):
        row = {
            "ordinal": ordinal,
            "at": t["at"],
            "input_id": t["input_id"],
            "absorbed": "first" if ordinal == 0 else t["absorbed"],
            "stamp_row": None,
            "leg": 1,
            "leg_source": "session",
            "leg_check": None,
        }
        if t["runtime"]:
            row.update(kind="notice", kind_source="runtime", sender="runtime", sender_kind="runtime")
        elif ordinal == 0:
            row.update(kind="launch", kind_source="structural", sender=None, sender_kind=None)
        elif manager:
            row.update(kind="user", kind_source="structural", sender=None, sender_kind=None)
        else:
            row.update(kind="unknown", kind_source="structural", sender=None, sender_kind=None)
            warnings["unknown_kind"] += 1
        if row["at"] is None:
            warnings["turn_without_time"] += 1
        rows.append(row)

    owned_steps = {id(step) for step in owned}
    by_tool, by_run = {}, {}
    for notice in notices:
        if notice["tool_use_id"]:
            by_tool.setdefault(notice["tool_use_id"], notice)
        if notice["run_id"]:
            by_run.setdefault(notice["run_id"], notice)

    classes = tool_classes()
    tool_rows = []
    for call in calls:
        if not 0 <= call["step"] < len(steps) or id(steps[call["step"]]) not in owned_steps:
            continue
        notice = by_tool.get(call["call_id"]) or (by_run.get(call["run_id"]) if call["run_id"] else None)
        exit_status, exit_code = call["exit_status"], call["exit_code"]
        if notice and call["background"]:
            code = notice.get("exit_code")
            exit_code = code if code is not None else exit_code
            status = (notice.get("status") or "").lower()
            exit_status = (
                "error"
                if status in ("failed", "error", "killed", "timeout") or (code not in (None, 0))
                else "ok"
                if status in ("completed", "succeeded")
                else exit_status
            )
        stored_input = capped(call["raw"])
        wk, wo = waits_of(call["tool"], stored_input)
        tool_rows.append(
            {
                "call_id": call["call_id"],
                "call_row": call["call_row"],
                "tool": call["tool"],
                "input": stored_input,
                "started_at": call["started_at"],
                "ended_at": call["ended_at"],
                "background": call["background"],
                "run_id": call["run_id"],
                "notice_at": notice["at"] if notice else None,
                "class": classes.classify(call["tool"], command_of(call["tool"], call["raw"])),
                "class_rules": classes.version,
                "edited_paths": edited_paths(call["tool"], call["raw"]),
                "exit_status": exit_status,
                "exit_code": exit_code,
                "waits_on_kind": wk,
                "waits_on": wo,
            }
        )
        if call["background"] and not notice:
            warnings["background_without_notice"] += 1

    return {
        "v": FACTS_VERSION,
        "stamp": None,
        "turns": rows,
        "tool_calls": tool_rows,
        "waits_rules": WAITS_VERSION,
        "warnings": dict(warnings),
    }


def _iter_jsonl_dicts(lines):
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8")
        if not line.strip():
            continue
        record = json.loads(line)
        if isinstance(record, dict):
            yield record


def claude_session(sid, record, *, subagent: bool = False):
    record = record if isinstance(record, dict) else {}
    launched = record.get("started_at") or record.get("first_launched_at")
    return {
        "sid": sid,
        "backend": "claude",
        "kind": record.get("role"),
        "forked_from": None if subagent else record.get("forked_from") or record.get("fork_parent"),
        "created": int(launched * 1000) if isinstance(launched, (int, float)) and not subagent else 0,
    }


def opencode_session(sid, info):
    info = info if isinstance(info, dict) else {}
    md = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
    created = (info.get("time") or {}).get("created") if isinstance(info.get("time"), dict) else info.get("time_created")
    return {
        "sid": sid,
        "backend": "opencode",
        "kind": md.get("kind"),
        "forked_from": info.get("fork") or md.get("forked_from"),
        "created": _ms(created) or 0,
    }


def claude_facts(lines, sid, record=None, *, subagent: bool = False, source: str = "live") -> dict:
    """Compute structural turn and tool_call facts from native Claude JSONL lines (kept for Unit 7 oc_history)."""
    record = record if isinstance(record, dict) else {}
    items = claude_items(_iter_jsonl_dicts(lines), subagent=subagent)
    is_mgr = (record.get("role") or "").lower() == "manager"
    return build_facts(items, session=claude_session(sid, record, subagent=subagent), manager=not subagent and is_mgr, source=source)


def opencode_facts(sid, info, messages, *, source: str = "live") -> dict:
    """Compute structural turn and tool_call facts from native OpenCode messages (kept for Unit 7 oc_history)."""
    info = info if isinstance(info, dict) else {}
    is_mgr = (info.get("role") or "").lower() == "manager"
    return build_facts(opencode_items(messages), session=opencode_session(sid, info), manager=is_mgr, source=source)


def original_facts(path):
    """{session_id: facts} from one full original archive (kept for Unit 7 oc_history)."""
    from oc_history import read_original

    data = read_original(path)
    manifest = data["manifest"]
    if manifest["backend"] == "opencode":
        info = data["info"]
        return {info["id"]: opencode_facts(info["id"], info, data["messages"], source="original")}
    record, out = data["record"], {}
    main = manifest["key"].removeprefix("claude:")
    for name, _witness in data["transcripts"].items():
        parts = name.split("/")
        child = "subagents" in parts
        session_id = main + (f"/agent-{Path(name).stem.removeprefix('agent-')}" if child else "")
        out[session_id] = claude_facts(
            data["members"][name].splitlines(),
            session_id,
            record,
            subagent=child,
            source="original",
        )
    return out


def history_facts(con, key, row):
    """One archived session's facts from History's stored compact facts or stored turns body."""
    stored = None
    try:
        stored = con.execute("SELECT version, codec, body, sha256 FROM facts WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        stored = None
    if stored is not None:
        raw = zlib.decompress(stored["body"])
        if hashlib.sha256(raw).hexdigest() == stored["sha256"]:
            return json.loads(raw), "history"
    from oc_history import stored_turns

    _row, body = stored_turns(con, key, _row=row)
    backend = row["backend"]
    source = json.loads(row["source_json"]) if row["source_json"] else {}
    sid = key.split(":", 1)[1]
    is_mgr = (source.get("role") or "").lower() == "manager"
    session = claude_session(sid, source, subagent="/agent-" in sid) if backend == "claude" else opencode_session(sid, source)
    return build_facts(body_items(backend, body), session=session, manager=is_mgr, source="history"), "history-body"


# ------------------------------------------------------------------------------------------------ ledger projection & query


def ledger_rows(session_id: str, facts: dict, source: str) -> tuple[list[dict], list[dict]]:
    """Turn a facts dict into v7 turns and tool_calls row dicts (epoch seconds)."""
    turn_rows = []
    for row in facts.get("turns") or ():
        at = (row["at"] / 1000.0) if isinstance(row.get("at"), (int, float)) else 0.0
        turn_rows.append(
            {
                "id": f"{session_id}:turn:{row['ordinal']}",
                "session_id": session_id,
                "at": at,
                "input_id": row.get("input_id"),
                "kind": row["kind"],
                "kind_source": row["kind_source"],
                "sender": row.get("sender"),
                "sender_kind": row.get("sender_kind"),
                "absorbed": row["absorbed"],
                "leg": row.get("leg"),
                "leg_source": row.get("leg_source"),
                "leg_check": row.get("leg_check"),
                "stamp_row": row.get("stamp_row"),
                "source": source,
                "socket": row.get("socket"),
                "line": row.get("line"),
                "is_final": 1,
                "order_closed": 1,
            }
        )
    tool_rows = []
    for row in facts.get("tool_calls") or ():
        tool_rows.append(
            {
                "id": f"{session_id}:tool:{row['call_id']}",
                "session_id": session_id,
                "call_id": row["call_id"],
                "call_row": row.get("call_row"),
                "tool": row["tool"],
                "input": row.get("input"),
                "started_at": (row["started_at"] / 1000.0) if isinstance(row.get("started_at"), (int, float)) else None,
                "ended_at": (row["ended_at"] / 1000.0) if isinstance(row.get("ended_at"), (int, float)) else None,
                "background": row.get("background", 0),
                "run_id": row.get("run_id"),
                "notice_at": (row["notice_at"] / 1000.0) if isinstance(row.get("notice_at"), (int, float)) else None,
                "class": row.get("class"),
                "class_rules": row.get("class_rules"),
                "edited_paths": row.get("edited_paths"),
                "exit_status": row.get("exit_status"),
                "exit_code": row.get("exit_code"),
                "source": source,
                "waits_on_kind": row.get("waits_on_kind"),
                "waits_on": row.get("waits_on"),
                "is_final": 1,
                "order_closed": 1,
            }
        )
    return turn_rows, tool_rows


# @beacon[
#   id=usage-db-turns@write_rows,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Writes engine-derived turn and tool_call rows directly into v7 tables via idempotent upserts.,
# ]
def write_rows(db, session_id: str, facts: dict, source: str) -> dict:
    turn_rows, tool_rows = ledger_rows(session_id, facts, source)
    t_changed = sum(upsert_turn(db, row) for row in turn_rows)
    c_changed = sum(upsert_tool_call(db, row) for row in tool_rows)
    return {"turns": len(turn_rows), "tool_calls": len(tool_rows), "changed": t_changed + c_changed}


def query_claude_turn(db, session_id: str, file_path: str, message_id: str) -> dict:
    """Assemble one Claude turn as a read-only query over the three distinct native population tables."""
    call_row = db.execute(
        "SELECT * FROM calls WHERE session_id=? AND file_path=? AND message_id=?",
        (session_id, file_path, message_id),
    ).fetchone()
    text_rows = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM turns WHERE session_id=? AND file_path=? AND message_id=? ORDER BY at, rowid",
            (session_id, file_path, message_id),
        )
    ]
    tool_rows = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM tool_calls WHERE session_id=? AND file_path=? AND message_id=? ORDER BY started_at, rowid",
            (session_id, file_path, message_id),
        )
    ]
    return {
        "call": dict(call_row) if call_row is not None else None,
        "record_texts": text_rows,
        "tool_calls": tool_rows,
    }


def normal_code(row_code, sub_code):
    code = (row_code or "").strip()
    sub = (sub_code or "").strip()
    return f"{code}.{sub}" if code and sub and "." not in code else (code or None)


# @beacon[
#   id=usage-db-turns@import_read_rows,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Imports pre-cutover taxonomy read rows from an explicit SQLite source into session_rows_read without PRAGMA table_info probes.,
# ]
def import_read_rows(db, path: Path, *, codebook: str = "t3", batch: int = 500) -> dict:
    src = sqlite3.connect(Path(path).expanduser().resolve().as_uri() + "?mode=ro", uri=True, timeout=60)
    src.row_factory = sqlite3.Row
    try:
        cur = src.execute("SELECT * FROM session_rows_t3 LIMIT 0")
        have = {col[0] for col in (cur.description or ())}
        selected = [c for c in READ_COLUMNS if c in have]
        cols = ["session_id"] + selected
        rows = src.execute("SELECT " + ",".join(cols) + " FROM session_rows_t3").fetchall()
    finally:
        src.close()
    now = time.time()
    target_cols = ["session_id", "codebook", "code", "code_basis"] + [f"t3_{c}" for c in selected] + ["imported_from", "imported_at"]
    sql = (
        f"INSERT OR REPLACE INTO session_rows_read ({','.join(target_cols)}) "
        f"VALUES ({','.join('?' for _ in target_cols)})"
    )
    payload = []
    for row in rows:
        code = normal_code(row["row_code"] if "row_code" in have else None, row["sub_code"] if "sub_code" in have else None)
        basis = row["rule"] if "rule" in have else None
        payload.append(
            [row["session_id"], codebook, code, basis]
            + [row[c] for c in selected]
            + [str(path), now]
        )
    for idx in range(0, len(payload), batch):
        with db:
            db.executemany(sql, payload[idx : idx + batch])
    return {"imported": len(payload), "codebook": codebook, "source": str(path)}
