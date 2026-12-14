"""Per-turn and per-tool-call rows: the usage ledger's `turns` and `tool_calls`, and History's compact copy.

One reader for every source. A session's facts are computed whole from its transcript (a Claude JSONL, live or in a
full original), its OpenCode messages (the live database, the API, or a full original) or, last, a History body; the
ledger writes them as rows, History keeps the same rows in its `facts` side table, and `rows_from_facts` turns that
copy back into ledger rows with no transcript at all.

- **Kinds** come from the host receipt's promoted mail columns (`mail_kind`, `mail_origin`, `author_kind`, mail_id), else
  the send stamp (`oc_stamp.read_send_stamp`: a Claude host receipt's `stamp`, an OpenCode message's
  `metadata.stamp`), else a host receipt fact (`stamp_row`, `recovery_id`), else the runtime (a Claude task
  notification, an OpenCode synthetic notice), else today's wording (the label grammar of oc_steer and oc_ask, lifted
  from leg 3's legs_wakes.py). `kind_source` says which. Once the message store has flipped live
  (the engine store's `msg_counters`, `cutover_state='live'` with `cutover_flipped_at` in epoch seconds), a live turn at or
  after the flip takes its kind from structure alone: no wording is read for it.
- **Legs** are drawn exactly as `calls.segment_id` draws them (oc_telemetry `own_steps` + `segment_bounds` over the
  same steps), united with stamped `launch` / `follow-up` turns; `leg_check` flags a start only one side marks.
- **Tool calls** keep the whole input (a shell command whole; any other string value over INPUT_STRING_CAP
  characters keeps its head and tail), start and end, the background run id and its completion notice, the class
  (`ToolClasses`, `config/tool_taxonomy.toml`, TT_VERSION), what a wait waits on (`waits_of`, WAITS_VERSION),
  edited paths and exit status.

Nothing refuses: an unknown or missing value is stored as given and counted in `warnings`. Times: the ledger stores
UTC epoch seconds; facts carry epoch milliseconds (History's rule) and the ledger rows divide by 1000.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import tomllib

from oc_claude_view import queued_message
from oc_telemetry import FOLLOWUP_RX, HEREDOC_RX, own_steps, result_text, segment_bounds
from opencode_parts import has_parts, message_parts, parts_signature, with_parts
from usage_db_store import (READ_COLUMNS, TURN_TABLE_SQL, count_fold_skip, ensure_turn_columns,
                            folded_mark, fold_skip_counts)

try:  # the shared module Piece A owns; without it every kind falls back to wording
    import oc_stamp
except ImportError:  # pragma: no cover - only before oc_stamp.py lands
    oc_stamp = None

FACTS_VERSION = 1
# The tool-time rules have one TOML owner (stdlib, no PyYAML or second path): its rules_version supplies TT_VERSION
# and the default classifier version; changing config/tool_taxonomy.toml makes later builds reclass stored rows.
TOOL_TAXONOMY_PATH = Path(__file__).resolve().parent.parent / "config" / "tool_taxonomy.toml"
# The keys ToolClasses refuses to run without: a malformed taxonomy is an error, never a silent fallback.
TOOL_TAXONOMY_KEYS = ("shell_tools", "classes", "prefix_strip", "link_classes")
_UNSET = object()   # ingest_turns' "read the flip from the engine store yourself" marker
# What a wait waits on (waits_on): its own derivation, versioned like the class; bump it when waits_of changes and
# the next builds (or `usage_db reclass`) re-derive every stored row from its stored input.
WAITS_VERSION = "w1"
INPUT_STRING_CAP = 8000      # characters of one non-command string value kept whole in a tool input
OLD_FILE_MARGIN = 3600.0     # a never-seen source older than the build window by more than this waits for backfill
SHELL_COMMAND_KEYS = ("command", "cmd")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write", "multiedit", "patch", "apply_patch"}
PATCH_RX = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M)
BG_RX = re.compile(r"running in background with ID: (\w+)|moved to the background \(shell ID: (\w+)\)|\b(sh_[0-9A-Za-z]{16,})",
                   re.I)
EXIT_RX = re.compile(r"\(exit code (-?\d+)\)|^Exit code (-?\d+)", re.M)
TAG = lambda name, text: (re.search(rf"<{name}>([^<]*)</{name}>", text or "") or [None, None])[1]  # noqa: E731
# An OpenCode shell notice's opening tag: `<shell id=…>` through 2.3, `<background-result kind="shell" id=…>` from 2.4.
OC_NOTICE_ID = re.compile(r'^<(?:shell|background-result kind="shell") id="([^"]+)"(?:[^>]*\bstate="([^"]*)")?')

# The label grammar the sending scripts write (oc_steer LABEL_HEAD / LABEL_TAIL, oc_ask) and the host's own texts,
# lifted from leg 3's legs_wakes.py; read only for sends that carry no stamp.
SENDER = (r"Manager-Session-\d{3,4}(?:-[a-z])?|Conductor -\d{3,} of \[ap:[A-Z0-9]+\]"
          r"|(?:worker|lead seat|helper) on \[ap:[A-Z0-9]+\]|session [0-9A-Za-z_-]+|Seat allocator"
          r"|Sentinel tripwire|Inbox-\d{3,}")
LABEL_RX = re.compile(rf"^(?:(?P<sender>{SENDER}) (?P<verb>writes|asks|rules)(?:, under \[ap:[A-Z0-9]+\])?"
                      r"|Dan (?P<dan>writes|asks|rules)): ")
RELAY_TAIL = re.compile(r"\(relayed by (Manager-Session-\d{3,4}(?:-[a-z])?)")
QUESTION_FROM = re.compile(r"^Question from (.+?) \(not Dan\)")
DAN_QUESTION = re.compile(r"^Dan's question \(relayed by (Manager-Session-[\w-]+)\)")
RECOVERY_RX = re.compile(r"^continue\nThe previous native turn ended|^continue\s*$|Transport recovery|"
                         r"session was interrupted|Continue where you left off", re.I)
RESTART_RX = re.compile(r"^\s*🔁 ACCOUNT SWITCH NOTICE|^\s*(?:The (?:Claude )?host restarted)", re.I)
QUOTA_RX = re.compile(r"^\s*(?:⏳|🔋)?\s*(?:QUOTA|Quota) (?:reset|wake|WAKE)")
NOTICE_RX = re.compile(r"^\s*<task-notification>")
VERB_KIND = {"rules": "relay", "writes": "steer", "asks": "question"}
TURN_COLUMNS = ("id", "session_id", "at", "input_id", "kind", "kind_source", "sender", "sender_kind", "absorbed",
                "leg", "leg_source", "leg_check", "stamp_row", "source", "socket", "line")
TOOL_COLUMNS = ("id", "session_id", "call_id", "call_row", "tool", "input", "started_at", "ended_at", "background",
                "run_id", "notice_at", "class", "class_rules", "edited_paths", "exit_status", "exit_code", "source",
                "waits_on_kind", "waits_on")
def ensure_tables(db):
    for statement in TURN_TABLE_SQL:
        db.execute(statement)
    ensure_turn_columns(db)


# ------------------------------------------------------------------------------------------------ tool classes


def _load_tool_taxonomy(path: Path | None = None) -> dict:
    """The tool-time taxonomy (`config/tool_taxonomy.toml` unless `path`), validated fail-closed: schema version 1, a
    rules version, its classes and strip patterns, and no retired `cli_event_classes`. Never a fallback file."""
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
#   comment=Loads the one tool-time taxonomy (config/tool_taxonomy.toml) with stdlib tomllib, taking its version from rules_version unless explicitly overridden, and classifies stored tool calls in array order, splitting a wait into waiting_agent and a process wait linked to the work its own text names.,
# ]
class ToolClasses:
    """One rules version by name, read from the taxonomy TOML. Classes are tried in array order (first match wins); a
    shell command the first pass leaves in `other` is tried again with its wrappers stripped, then on the class's own
    `extra_shell` patterns. `waiting` splits per row into waiting_agent (idle) and a process wait classed by what its
    own text runs."""

    def __init__(self, version: str | None = None, *, path: Path | None = None):
        rules = _load_tool_taxonomy(path)
        self.version = version or rules["rules_version"]
        self.shell_tools = set(rules["shell_tools"])
        self.classes = [(c["id"], set(c.get("tools") or ()), [re.compile(p) for p in c.get("tool_patterns") or ()],
                         [re.compile(p, re.I) for p in c.get("shell") or ()]) for c in rules["classes"]]
        self.added = [(c["id"], [re.compile(p, re.I | re.S) for p in c.get("extra_shell") or ()]) for c in rules["classes"]]
        self.strip = [re.compile(p, re.I | re.S) for p in rules.get("prefix_strip") or ()]
        # `waiting` splits into waiting_agent (idle) and a process wait classed by what its own text runs.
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
        """The waiting split, per row: an agent wait is `waiting_agent`; a process wait takes the work class its own
        text names (`link_classes`), else `waiting_process` (the cross-row links of a polled task or a shared directory
        are a reader's join, never a row's class)."""
        if name in self.agent_tools or name not in self.shell_tools:
            return "waiting_agent"
        process = any(p.search(cmd) for p in self.process) or (
            self.watch is not None and self.watch.search(cmd) and not (self.names_session and self.names_session.search(cmd)))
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


_CLASSES = {}


def tool_classes(version=None):
    if not version:
        if None not in _CLASSES:
            classes = ToolClasses()
            _CLASSES[None] = _CLASSES.setdefault(classes.version, classes)
        return _CLASSES[None]
    if version not in _CLASSES:
        _CLASSES[version] = ToolClasses(version)
    return _CLASSES[version]


def class_of(tool, stored_input, version=None):
    """The class of one stored tool call under one rules version: a pure function of its tool name and its stored
    input (a shell command is stored whole, and every other tool is classed by its name alone)."""
    version = version or tool_classes().version
    try:
        value = json.loads(stored_input) if isinstance(stored_input, str) else stored_input
    except ValueError:
        value = stored_input
    return tool_classes(version).classify(tool, command_of(tool, value))


SID = r"(?:ses_[0-9A-Za-z]{20,40}|cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
SEAT = r"(?:oc_seat\.sh|oc_seat\.py|oc\.sh\s+seat|oc\.sh\s+claude|oc_claude\.py)['\"]?"
SEAT_WAIT = re.compile(rf"{SEAT}\s+(?:--\S+\s+\S+\s+)*wait\b([^;&|\n]*)")
SEAT_RESUME = re.compile(rf"{SEAT}\s+(?:--\S+\s+\S+\s+)*resume\s+({SID})")
WAIT_ON = re.compile(rf"--wait-on[= ]\s*({SID})")
SOCKET_ARG = re.compile(r"--socket[= ]\s*['\"]?(\[ap:[A-Za-z0-9]{6}\]|[0-9a-f]{8})")
LOOP = re.compile(r"\b(?:until|while)\b(.*?)(?:;|\n)\s*do\b", re.S)
SHELL_WAIT = re.compile(r"(?:^|[;&|(\n]|\bdo|\bthen)\s*wait\s+(\$\{?\w+\}?|\$!|\d+)")
LOOP_PID = re.compile(r"kill\s+-0\s+(\$\{?\w+\}?|\d+)|/proc/(\$\{?\w+\}?|\d+)\b|ps\s+-p\s+(\$\{?\w+\}?|\d+)")
LOOP_PATH = re.compile(r"(?:\[\[?|\btest)\s+(?:!\s+)?-[efsdr]\s+(['\"]?)([^\s'\"\]]+)\1|\bls\s+(?:-\w+\s+)*(['\"]?)([^\s'\";|&>]+)\3")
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
    """(waits_on_kind, waits_on) for one stored tool call, or (None, None): what the command itself names as the thing
    it waits on (a session id, a pid, a polled marker path, a tmux target, an ssh host), in that order of precedence.
    A pure function of the stored row: shell commands only, wrappers stripped as `prefix_strip` names them, heredoc bodies
    ignored; nothing is inferred beyond the command's own words (a bare sleep names nothing)."""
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
#   comment=Re-derives stored tool_calls when config/tool_taxonomy.toml rules_version or the wait derivation (WAITS_VERSION) changes: class and waits_on come from each row's stored tool name and input alone (class_of, waits_of), walking by rowid from the ledger's state cursor; an explicit version still overrides the TOML, calls can be bounded, and a completed derivation is free.,
# ]
def reclass(db, version=None, limit=None, waits=WAITS_VERSION):
    """Bring stored rows to the TOML's rules_version (or an explicit override) and wait derivation; return rows
    visited. `limit` bounds one call (None: all). Rows written meanwhile are already current."""
    from usage_db_store import state_get, state_put
    version = version or tool_classes().version
    target = {"rules": version, "waits": waits}
    state = state_get(db, "tool_calls_derivation") or {}
    if {k: state.get(k) for k in target} == target and state.get("done"):
        return 0
    after = state.get("after", 0) if {k: state.get(k) for k in target} == target else 0
    rows = db.execute("SELECT rowid, id, tool, input FROM tool_calls WHERE rowid>? ORDER BY rowid" +
                      (" LIMIT ?" if limit else ""), (after, limit) if limit else (after,)).fetchall()
    db.executemany("UPDATE tool_calls SET class=?, class_rules=?, waits_on_kind=?, waits_on=? WHERE id=?",
                   [(class_of(tool, stored, version), version, *waits_of(tool, stored), ident)
                    for _rowid, ident, tool, stored in rows])
    state_put(db, "tool_calls_derivation", {**target, "after": rows[-1][0] if rows else after,
                                            "done": not limit or len(rows) < limit})
    return len(rows)


# ------------------------------------------------------------------------------------------------ small readers

def iso_ms(value):
    if not isinstance(value, str):
        return None
    try:
        return int(round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000))
    except (ValueError, OverflowError):
        return None


def _ms(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def capped(value):
    """A tool input as JSON text: shell commands whole, any other long string value as head … tail."""
    def walk(item, key=None):
        if isinstance(item, dict):
            return {k: walk(v, k) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v) for v in item]
        if isinstance(item, str) and key not in SHELL_COMMAND_KEYS and len(item) > INPUT_STRING_CAP:
            return item[:INPUT_STRING_CAP - 1000] + f"…[{len(item) - INPUT_STRING_CAP + 1000} chars cut]…" + item[-1000:]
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
    return {"step": step, "call_id": str(call_id), "call_row": call_row, "tool": str(name or "unknown"),
            "raw": value, "started_at": started, "ended_at": None,
            "background": 1 if isinstance(value, dict) and (value.get("run_in_background") or value.get("background")) else 0,
            "run_id": None, "notice_at": None, "exit_status": "unknown", "exit_code": None}


# ------------------------------------------------------------------------------------------------ parsers

def claude_items(records, *, subagent=False):
    """Claude records → (steps, turns, calls, notices). Steps are oc_telemetry.ClaudeParser's (so legs agree with
    calls.segment_id); turns are its user and synthetic steps with their native input ids; calls are tool_use blocks
    completed by their tool_result; notices are task notifications with their task and tool-use ids."""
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
                    text = result_text(b.get("content"))
                    call["ended_at"] = at
                    call["exit_status"] = "error" if b.get("is_error") else "ok"
                    call["exit_code"] = _exit_code(text[:400]) if b.get("is_error") else None
                    run = use.get("backgroundTaskId") if len(results) == 1 else None
                    found = BG_RX.search(text[:600]) if call["background"] or run else None
                    call["run_id"] = run or (next(g for g in found.groups() if g) if found else None)
                    if call["run_id"]:
                        call["background"] = 1
                continue
            text = content if isinstance(content, str) else result_text(blocks)
            origin = r.get("origin") if isinstance(r.get("origin"), dict) else {}
            notice = origin.get("kind") == "task-notification" or r.get("turnOrigin") == "task_notification"
            steps.append({"i": len(steps), "k": "synthetic" if notice else "user", "t": at or 0, "text": (text or "")[:2000]})
            turns.append({"step": steps[-1], "at": at, "input_id": r.get("uuid"), "text": text or "",
                          "runtime": notice, "absorbed": "after-turn"})
            if notice or NOTICE_RX.match(text or ""):
                notices.append(_claude_notice(text, at))
        else:
            queued = queued_message(r)
            if queued:
                notice = queued["origin"] == "task-notification"
                steps.append({"i": len(steps), "k": "synthetic" if notice else "user", "t": at or 0,
                              "text": queued["text"][:2000]})
                turns.append({"step": steps[-1], "at": at, "input_id": queued["source_uuid"] or r.get("uuid"),
                              "text": queued["text"], "runtime": notice, "absorbed": "mid-turn", "queued": True})
                if notice:
                    notices.append(_claude_notice(queued["text"], at))
    return steps, turns, calls, notices


def _claude_notice(text, at):
    status = (TAG("status", text) or "").strip() or None
    return {"at": at, "tool_use_id": (TAG("tool-use-id", text) or "").strip() or None,
            "run_id": (TAG("task-id", text) or "").strip() or None, "status": status, "exit_code": _exit_code(text)}


def opencode_message(row_id, row_type, created, data, parts=None):
    """One OpenCode database row in the API's message shape (the data column carries neither id nor type). An
    assistant row's split parts (OpenCode 2.4.2's `session_part`, in ordinal order) go into its content as the API
    puts them (opencode_parts.with_parts), so a 2.4.2 row and an older inline row read alike."""
    message = with_parts(row_type, dict(data) if isinstance(data, dict) else {}, parts)
    message["id"], message["type"] = row_id, row_type
    message.setdefault("time", {}).setdefault("created", created)
    return message


def opencode_items(messages):
    """OpenCode messages (database rows, the API or a full original) → (steps, turns, calls, notices)."""
    steps, turns, calls, notices, prev_end = [], [], [], [], True
    for m in messages:
        if not isinstance(m, dict):
            continue
        typ, clock = str(m.get("type") or "?"), m.get("time") if isinstance(m.get("time"), dict) else {}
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
                call = _new_call(pos, part.get("id") or part.get("callID") or f"{m.get('id')}:{len(calls)}",
                                 "opencode:" + str(m.get("id")), part.get("name") or part.get("tool"),
                                 state.get("input"), started)
                status = state.get("status")
                call["exit_status"] = {"completed": "ok", "error": "error"}.get(status, "unknown")
                call["ended_at"] = _ms(times.get("completed")) or (_ms(clock.get("completed")) if status in ("completed", "error") else None)
                if isinstance(meta.get("exit"), int) and not isinstance(meta.get("exit"), bool):
                    call["exit_code"] = meta["exit"]
                if meta.get("shellID"):
                    call["background"], call["run_id"] = 1, str(meta["shellID"])
                calls.append(call)
            prev_end = m.get("finish") not in ("tool-calls",)
            continue
        text = m.get("command") if typ == "shell" else m.get("text")
        text = text if isinstance(text, str) else ""
        steps.append({"i": len(steps), "id": m.get("id"), "k": typ,
                      "t": created or 0, "text": (m.get("text") if isinstance(m.get("text"), str) else "")[:2000]})
        if typ in ("user", "synthetic", "shell"):
            turns.append({"step": steps[-1], "at": created, "input_id": m.get("id"), "text": text,
                          "runtime": typ == "synthetic", "absorbed": "after-turn" if prev_end else "mid-turn",
                          "message": {k: m[k] for k in ("metadata", "info") if k in m}})
            if typ == "synthetic":
                meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
                found = OC_NOTICE_ID.match(text)
                notices.append({"at": created, "tool_use_id": meta.get("callID"),
                                "run_id": meta.get("shellID") or meta.get("jobID") or (found.group(1) if found else None),
                                "status": meta.get("state") or (found.group(2) if found else None),
                                "exit_code": meta.get("exit") if isinstance(meta.get("exit"), int) else None})
        elif typ == "idle":
            prev_end = True
    return steps, turns, calls, notices


def body_items(backend, body):
    """A History body (V1–V3 turns) → the same items: the weakest source (120-character input previews, no clocks
    but each turn's own, notices only as their kept text)."""
    steps, turns, calls, notices = [], [], [], []
    for value in body if isinstance(body, list) else ():
        if not isinstance(value, dict):
            continue
        at = value.get("ts") if isinstance(value.get("ts"), int) else None
        if value.get("role") == "assistant":
            pos = len(steps)
            steps.append({"i": pos, "id": value.get("id"), "k": "assistant", "t": at or 0})
            for n, tool in enumerate(value.get("tools") or ()):
                call = _new_call(pos, tool.get("id") or f"{value.get('id') or value.get('seq')}:{n}",
                                 f"{backend}:{value['id']}" if value.get("id") else None, tool.get("name"),
                                 {"preview": tool.get("preview")}, at)
                call["exit_status"] = tool.get("status") if tool.get("status") in ("ok", "error") else "unknown"
                calls.append(call)
            continue
        origin, text = value.get("origin"), value.get("text") or ""
        runtime = origin in ("task-notification", "synthetic")
        steps.append({"i": len(steps), "id": value.get("id"),
                      "k": "synthetic" if runtime else "shell" if origin == "shell" else "user",
                      "t": at or 0, "text": text[:2000]})
        turns.append({"step": steps[-1], "at": at, "input_id": value.get("id"), "text": text, "runtime": runtime,
                      "absorbed": "mid-turn" if origin in ("queued", "steer", "relay") else "after-turn"})
        if runtime:
            found = OC_NOTICE_ID.match(text)
            notices.append(_claude_notice(text, at) if not found else
                           {"at": at, "tool_use_id": None, "run_id": found.group(1), "status": found.group(2), "exit_code": None})
    return steps, turns, calls, notices


# ------------------------------------------------------------------------------------------------ kinds and legs

# @beacon[
#   id=usage-db-turns@wording_kind,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Fallback prose regex classifier for unstamped pre-cutover turns: first-turn launch, NOTICE_RX, LABEL_RX (with RELAY_TAIL check), DAN_QUESTION, QUESTION_FROM, FOLLOWUP_RX, RECOVERY_RX/RESTART_RX/QUOTA_RX, then manager==True defaulting to ('human','dan','human') last, else unknown.,
# ]
def wording_kind(text, *, first, manager):
    """(kind, sender, sender_kind) from today's wording, for a send that carries no stamp."""
    text = text or ""
    if first:
        return "launch", None, None
    if NOTICE_RX.match(text):
        return "notice", "runtime", "runtime"
    label = LABEL_RX.match(text)
    if label:
        if label.group("dan"):
            relay = RELAY_TAIL.search(text[-400:])
            sender = relay.group(1) if relay else "Dan"
            return VERB_KIND[label.group("dan")], sender, "manager" if relay else "human"
        sender = label.group("sender")
        return VERB_KIND[label.group("verb")], sender, "unknown"
    asked = DAN_QUESTION.match(text)
    if asked:
        return "relay", asked.group(1), "manager"
    asked = QUESTION_FROM.match(text)
    if asked:
        return "question", asked.group(1), "unknown"
    if FOLLOWUP_RX.search(text[:2000]):
        return "follow-up", None, None
    if RECOVERY_RX.search(text[:400]):
        return "recovery", "host", "host"
    if RESTART_RX.search(text[:400]):
        return "restart", "host", "host"
    if QUOTA_RX.search(text[:400]):
        return "quota", "host", "host"
    if manager:
        return "human", "dan", "human"
    return "unknown", None, None


def _send_stamp(source, warnings):
    if oc_stamp is None or not isinstance(source, dict):
        return None
    try:
        stamp = oc_stamp.read_send_stamp(source)
    except Exception:  # noqa: BLE001 - a stamp the reader cannot take is counted, never fatal
        warnings["send_stamp_unreadable"] += 1
        return None
    if stamp:
        for _warning in stamp.get("warnings") or ():
            warnings["send_stamp_warnings"] += 1
    return stamp if stamp and stamp.get("kind") else None


def launch_stamp(source, warnings=None):
    """The launch stamp of a host record, labels, OpenCode session or metadata (oc_stamp's reader), or None."""
    if oc_stamp is None or not isinstance(source, dict):
        return None
    try:
        stamp = oc_stamp.read_launch_stamp(source)
    except Exception:  # noqa: BLE001
        if warnings is not None:
            warnings["launch_stamp_unreadable"] += 1
        return None
    if stamp and warnings is not None and stamp.get("warnings"):
        warnings["launch_stamp_warnings"] += len(stamp["warnings"])
    return stamp


# @beacon[
#   id=usage-db-turns@build_facts,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Build turn, call and leg rows for one session via the 9-step attribution ladder (host receipt mail_id -> send stamp -> host receipt stamp_row -> recovery_id -> runtime notice -> post-cutover structural launch/manager/unknown gated on cutover_flipped_at -> pre-cutover wording_kind prose fallback) plus segment_bounds FOLLOWUP_RX leg splits.,
# ]
def build_facts(items, *, session, receipts=None, manager=False, launch=None, source="live", cutover_flipped_at=None):
    """The rows of one session from its parsed items. `session` is the dict oc_telemetry.own_steps reads (sid,
    record, created, kind, forked_from); `receipts` maps a Claude input id to its host receipt facts. `source` is the
    ledger's own name for where they come from ("live", "original", "history"); `cutover_flipped_at` (epoch seconds)
    is the message store's flip, past which a live turn's kind is structural and no wording is read."""
    steps, turns, calls, notices = items
    warnings, receipts = Counter(), receipts or {}
    owned = own_steps(session, steps) if steps else []
    position = {id(step): n for n, step in enumerate(owned)}
    worded = [a for a, _ in segment_bounds(owned)]
    rows, stamped_starts, session_stamped = [], set(), False
    mine = [t for t in turns if id(t["step"]) in position]
    for ordinal, t in enumerate(mine):
        pos = position[id(t["step"])]
        receipt = receipts.get(t["input_id"]) if t["input_id"] else None
        stamp = _send_stamp(t.get("message") if t.get("message") is not None else receipt, warnings)
        row = {"ordinal": ordinal, "pos": pos, "at": t["at"], "input_id": t["input_id"],
               "absorbed": "first" if ordinal == 0 else t["absorbed"], "stamp_row": None}
        # Past the live flip (production units: msg_counters.value in epoch seconds, a fact's at in milliseconds) the
        # runtime's own structure says what a turn was; no prose is read for it.
        post_cutover = (source == "live" and cutover_flipped_at is not None
                        and isinstance(t["at"], (int, float)) and not isinstance(t["at"], bool)
                        and t["at"] >= int(cutover_flipped_at) * 1000)
        if isinstance(receipt, dict) and receipt.get("mail_id") is not None:
            kind = receipt.get("mail_kind") or "steer"
            row.update(kind=kind, kind_source="mail", sender=receipt.get("mail_origin"),
                       sender_kind=receipt.get("author_kind"), stamp_row=receipt.get("stamp_row"))
            if kind in ("launch", "follow-up"):
                stamped_starts.add(0 if kind == "launch" else pos)
        elif stamp:
            session_stamped = True
            kind = stamp["kind"]
            if oc_stamp is not None:
                _value, problem = oc_stamp.check_kind(kind)
                if problem:
                    warnings["unknown_kind"] += 1
            row.update(kind=kind, kind_source="stamp", sender=stamp.get("sender"), sender_kind=stamp.get("sender_kind"),
                       stamp_row=stamp.get("row"), stamp_leg=stamp.get("leg"))
            if stamp.get("socket") or stamp.get("line"):   # a launch's or a follow-up's: the socket and line it serves
                row.update(socket=stamp.get("socket"), line=stamp.get("line"))
            if kind in ("launch", "follow-up"):
                stamped_starts.add(0 if kind == "launch" else pos)
        elif isinstance(receipt, dict) and receipt.get("stamp_row"):
            kind = "launch" if ordinal == 0 else ("human" if receipt.get("author_kind") == "human" else "follow-up")
            row.update(kind=kind, kind_source="host_receipt", sender=receipt.get("mail_origin"),
                       sender_kind=receipt.get("author_kind"), stamp_row=receipt.get("stamp_row"))
        elif isinstance(receipt, dict) and receipt.get("recovery_id"):
            row.update(kind="recovery", kind_source="receipt", sender="host", sender_kind="host")
        elif t["runtime"]:
            row.update(kind="notice", kind_source="runtime", sender="runtime", sender_kind="runtime")
        elif post_cutover and ordinal == 0:
            row.update(kind="launch", kind_source="structural", sender=None, sender_kind=None)
        elif post_cutover and manager:
            kind_source = "host_receipt" if isinstance(receipt, dict) and receipt.get("author_kind") == "human" \
                else "structural"
            row.update(kind="human", kind_source=kind_source, sender="dan", sender_kind="human")
        elif post_cutover:
            row.update(kind="unknown", kind_source="runtime", sender=None, sender_kind=None)
            warnings["unknown_kind"] += 1
        else:
            kind, sender, sender_kind = wording_kind(t["text"], first=ordinal == 0, manager=manager)
            row.update(kind=kind, kind_source="wording", sender=sender, sender_kind=sender_kind)
            if kind == "unknown":
                warnings["unknown_kind"] += 1
            if sender_kind == "unknown":
                warnings["unknown_sender_kind"] += 1
        if row["at"] is None:
            warnings["turn_without_time"] += 1
        rows.append(row)
    starts = sorted(set(worded) | stamped_starts)
    worded = set(worded)
    for row in rows:
        leg = bisect_right(starts, row["pos"])
        start = starts[leg - 1] if leg else None
        row["leg"] = leg or None
        row["leg_source"] = (None if start is None else "both" if start in worded and start in stamped_starts
                             else "stamp" if start in stamped_starts else "wording")
        row["leg_check"] = None
        if session_stamped and row["pos"] in starts and row["pos"] > 0:
            row["leg_check"] = ("agree" if row["pos"] in worded and row["pos"] in stamped_starts
                                else "stamp-only" if row["pos"] in stamped_starts else "wording-only")
            if row["leg_check"] != "agree":
                warnings["leg_" + row["leg_check"].replace("-", "_")] += 1
        elif session_stamped and row["pos"] == 0 and row["kind_source"] == "stamp" and row["kind"] == "launch":
            row["leg_check"] = "agree"
        if row.get("stamp_leg") is not None and row["stamp_leg"] != row["leg"]:
            warnings["leg_stamp_mismatch"] += 1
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
            exit_status = ("error" if status in ("failed", "error", "killed", "timeout") or (code not in (None, 0))
                           else "ok" if status in ("completed", "succeeded") else exit_status)
        tool_rows.append({"call_id": call["call_id"], "call_row": call["call_row"], "tool": call["tool"],
                          "input": capped(call["raw"]), "started_at": call["started_at"], "ended_at": call["ended_at"],
                          "background": call["background"], "run_id": call["run_id"],
                          "notice_at": notice["at"] if notice else None,
                          "class": classes.classify(call["tool"], command_of(call["tool"], call["raw"])),
                          # the row's class_rules names the rules that classed it; reclass() moves old rows on
                          "class_rules": classes.version, "edited_paths": edited_paths(call["tool"], call["raw"]),
                          "exit_status": exit_status, "exit_code": exit_code,
                          **dict(zip(("waits_on_kind", "waits_on"), waits_of(call["tool"], call["raw"])))})
        if call["background"] and not notice:
            warnings["background_without_notice"] += 1
    for row in rows:
        for key in ("pos", "stamp_leg"):
            row.pop(key, None)
    return {"v": FACTS_VERSION, "stamp": _plain_stamp(launch), "turns": rows, "tool_calls": tool_rows,
            "waits_rules": WAITS_VERSION, "warnings": dict(warnings)}


def _plain_stamp(stamp):
    return {k: stamp.get(k) for k in ("v", "row", "row_by", "leg", "socket", "launcher", "program")} if stamp else None


# ------------------------------------------------------------------------------------------------ sources

def claude_records(lines):
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
        if isinstance(record, dict):
            yield record


def claude_session(sid, record, *, subagent=False):
    """The dict own_steps reads for a Claude session (forks drop their copied base history)."""
    record = record if isinstance(record, dict) else {}
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    launched = record.get("first_launched_at")
    return {"sid": sid, "backend": "claude", "record": {} if subagent else record,
            "kind": labels.get("kind") or record.get("role"), "forked_from": None if subagent else record.get("forked_from"),
            "created": int(launched * 1000) if isinstance(launched, (int, float)) and not subagent else 0}


def opencode_session(sid, info):
    info = info if isinstance(info, dict) else {}
    md = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
    created = (info.get("time") or {}).get("created") if isinstance(info.get("time"), dict) else info.get("time_created")
    return {"sid": sid, "backend": "opencode", "kind": md.get("kind"),
            "forked_from": md.get("forked_from") or md.get("warm_sid"), "created": _ms(created) or 0}


def is_manager(backend, record_or_info):
    """Whether a ledger session is a Manager conversation (spec [ap:VXED27] §5 "is it a Manager"): an OpenCode session
    by the one test, ``oc_running.is_manager_session`` (a root Manager agent with no ownership stamp); a Claude record by
    the host's own role, the authority for a Claude session (its record carries no OpenCode agent or metadata)."""
    value = record_or_info if isinstance(record_or_info, dict) else {}
    if backend == "claude":
        return value.get("role") == "Manager"
    from oc_running import is_manager_session
    return is_manager_session(value)


def claude_facts(lines, sid, record=None, receipts=None, *, subagent=False, source="live", cutover_flipped_at=None):
    """Facts of one Claude transcript (an iterable of JSONL lines, live or from a full original)."""
    record = record if isinstance(record, dict) else {}
    items = claude_items(claude_records(lines), subagent=subagent)
    return build_facts(items, session=claude_session(sid, record, subagent=subagent), receipts=receipts,
                       manager=not subagent and is_manager("claude", record),
                       launch=None if subagent else launch_stamp(record),
                       source=source, cutover_flipped_at=cutover_flipped_at)


def opencode_facts(sid, info, messages, *, source="live", cutover_flipped_at=None):
    return build_facts(opencode_items(messages), session=opencode_session(sid, info),
                       manager=is_manager("opencode", info), launch=launch_stamp(info),
                       source=source, cutover_flipped_at=cutover_flipped_at)


# @beacon[
#   id=usage-db-turns@host_receipts,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Reads Claude host.sqlite3 receipts read-only (mode=ro, 30s) for promoted columns (mail_id, mail_kind, mail_origin, author_kind, stamp_row, recovery_id) with no SQL JSON path; runs Python json.loads(body) on every non-empty body column to extract any legacy nested send stamp.,
# ]
def host_receipts(host_db, natives):
    """{native uuid: {input id: receipt facts}} from the host database, read-only; only the facts the turns read."""
    found = {}
    natives = sorted({n for n in natives if n})
    if not natives or host_db is None or not Path(host_db).exists():
        return found
    with closing(sqlite3.connect(Path(host_db).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
        db.execute("PRAGMA query_only=ON")
        for offset in range(0, len(natives), 400):
            chunk = natives[offset:offset + 400]
            for sid, mid, mail_id, mail_kind, mail_origin, author_kind, stamp_row, recovery_id, body in db.execute(
                    "SELECT sid, mid, mail_id, mail_kind, mail_origin, author_kind, stamp_row, recovery_id, body "
                    "FROM receipts WHERE sid IN (" + ",".join("?" for _ in chunk) + ")", chunk):
                rec = {}
                if body:   # a legacy receipt's nested send stamp: read whole, never a SQL JSON path
                    try:
                        parsed = json.loads(body)
                    except (ValueError, TypeError):
                        parsed = None
                    if isinstance(parsed, dict) and isinstance(parsed.get("stamp"), dict):
                        rec["stamp"] = parsed["stamp"]
                for key, value in (("mail_id", mail_id), ("mail_kind", mail_kind), ("mail_origin", mail_origin),
                                   ("author_kind", author_kind), ("stamp_row", stamp_row),
                                   ("recovery_id", recovery_id)):
                    if value is not None:
                        rec[key] = value
                found.setdefault(sid, {})[mid] = rec
    return found


# ------------------------------------------------------------------------------------------------ ledger rows

def ledger_rows(session_id, facts, source):
    """Ledger rows in seconds from any source's facts, with tool classes updated to the loaded TOML version."""
    version = tool_classes().version
    seconds = lambda ms: ms / 1000 if isinstance(ms, (int, float)) else None  # noqa: E731
    turns, used = [], set()
    previous = 0.0
    for t in facts.get("turns") or ():
        ident = f"{session_id}:{t['input_id']}" if t.get("input_id") else None
        if ident is None or ident in used:
            ident = f"{session_id}#{t.get('ordinal')}"
        used.add(ident)
        at = seconds(t.get("at"))
        previous = at if at is not None else previous
        turns.append({"id": ident, "session_id": session_id, "at": previous, "input_id": t.get("input_id"),
                      "kind": t.get("kind") or "unknown", "kind_source": t.get("kind_source") or "wording",
                      "sender": t.get("sender"), "sender_kind": t.get("sender_kind"),
                      "absorbed": t.get("absorbed") or "after-turn", "leg": t.get("leg"),
                      "leg_source": t.get("leg_source"), "leg_check": t.get("leg_check"),
                      "stamp_row": t.get("stamp_row"), "source": source,
                      # the socket and line its send stamp names: a follow-up that resumed the session onto another
                      "socket": t.get("socket"), "line": t.get("line")})
    calls = []
    for c in facts.get("tool_calls") or ():
        if c.get("class_rules") != version:   # a copy classed under older rules: the ledger holds the current ones
            c = {**c, "class": class_of(c.get("tool") or "unknown", c.get("input"), version), "class_rules": version}
        if facts.get("waits_rules") != WAITS_VERSION:   # an older copy (or none): derive what each wait waits on
            c = {**c, **dict(zip(("waits_on_kind", "waits_on"), waits_of(c.get("tool") or "unknown", c.get("input"))))}
        calls.append({"id": f"{session_id}:{c['call_id']}", "session_id": session_id, "call_id": c["call_id"],
                      "call_row": c.get("call_row"), "tool": c.get("tool") or "unknown", "input": c.get("input"),
                      "started_at": seconds(c.get("started_at")), "ended_at": seconds(c.get("ended_at")),
                      "background": c.get("background"), "run_id": c.get("run_id"),
                      "notice_at": seconds(c.get("notice_at")), "class": c.get("class"),
                      "class_rules": c.get("class_rules"), "edited_paths": c.get("edited_paths"),
                      "exit_status": c.get("exit_status"), "exit_code": c.get("exit_code"), "source": source,
                      "waits_on_kind": c.get("waits_on_kind"), "waits_on": c.get("waits_on")})
    return turns, calls


rows_from_facts = ledger_rows


# @beacon[
#   id=usage-db-turns@write_rows,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Replaces only one session's turns and tool calls at or after its fold mark, on at and started_at respectively. Replayed prefix rows and protected ids stay untouched and are counted; source signatures describe the written suffix.,
# ]
def write_rows(db, session_id, facts, source, signature=None):
    """Replace the mutable suffix; the fold alone owns everything before its session mark."""
    turns, calls = ledger_rows(session_id, facts, source)
    mark = folded_mark(db, session_id)
    for table, rows, clock in (("turns", turns, "at"), ("tool_calls", calls, "started_at")):
        if mark is None:
            db.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))
            continue
        protected = {r[0] for r in db.execute(
            f"SELECT id FROM {table} WHERE session_id=? AND {clock}<?", (session_id, mark))}
        keep = [r for r in rows if r["id"] not in protected and (r[clock] is None or r[clock] >= mark)]
        count_fold_skip(db, table, len(rows) - len(keep))
        rows[:] = keep
        # An undated tool call stays mutable; it is not before any time mark.
        db.execute(f"DELETE FROM {table} WHERE session_id=? AND ({clock}>=? OR {clock} IS NULL)",
                   (session_id, mark))
    db.executemany(f"INSERT OR REPLACE INTO turns({','.join(TURN_COLUMNS)}) VALUES ({','.join('?' * len(TURN_COLUMNS))})",
                   [tuple(r[c] for c in TURN_COLUMNS) for r in turns])
    db.executemany(f"INSERT OR REPLACE INTO tool_calls({','.join(TOOL_COLUMNS)}) VALUES ({','.join('?' * len(TOOL_COLUMNS))})",
                   [tuple(r[c] for c in TOOL_COLUMNS) for r in calls])
    db.execute("INSERT INTO turns_ingest_state VALUES (?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
               "source=excluded.source, signature=excluded.signature, built_at=excluded.built_at, "
               "turns=excluded.turns, tool_calls=excluded.tool_calls",
               (session_id, source, signature, time.time(), len(turns), len(calls)))
    return len(turns), len(calls)


def _read_cutover_flipped_at():
    """The live message store's flip, in epoch seconds, read strictly read-only through Store.reader() and
    engine.msg.cutover.cutover_flipped_at_epoch; None when the store is missing, not flipped live, or unreadable."""
    try:
        from engine.msg.cutover import cutover_flipped_at_epoch
        from engine.store import Store, StoreError
    except Exception:  # noqa: BLE001 - no engine module: the flip is simply unknown
        return None
    try:
        with Store.reader() as store:
            return cutover_flipped_at_epoch(store)
    except (StoreError, sqlite3.Error, OSError):
        return None


# @beacon[
#   id=usage-db-turns@ingest_turns,
#   slice_labels=opc-basic,opc-stores,opc-data-map,opc-usage-store,
#   kind=ast,
#   comment=Fills turns and tool_calls for changed live sources through write_rows, preserving each session's folded prefix and counting skipped replays. Reads the Mail live flip once per pass through Store.reader() and engine.msg.cutover.cutover_flipped_at_epoch (cutover_state='live', cutover_flipped_at in epoch seconds) and hands it to the live factories, so a post-flip turn is classed structurally; retains stamp and runtime kinds, leg evidence, split OpenCode parts, tool clocks and classes, wait targets and source signatures; a bad session is counted, never fatal.,
# ]
def ingest_turns(db, source, records, projects, host_db, since, until, *, everything=False, commit_every=None,
                 cutover_flipped_at=_UNSET):
    """One incremental pass over live sources; `everything` (the backfill) also takes sessions older than the window.
    The caller owns the transaction, unless `commit_every` (the backfill) commits after that many sessions so a
    long pass never holds the ledger's write lock from the timer's build. Returns counts; warnings summed by name.
    `cutover_flipped_at` is read once from the live engine store unless the caller supplies it (or None)."""
    ensure_tables(db)
    if cutover_flipped_at is _UNSET:
        cutover_flipped_at = _read_cutover_flipped_at()
    started = time.perf_counter()
    skipped_before = fold_skip_counts(db)
    receipt, warnings = Counter(), Counter()
    state = {row[0]: row[1] for row in db.execute("SELECT session_id, signature FROM turns_ingest_state")}
    floor = None if everything else since - OLD_FILE_MARGIN
    projects = Path(projects)
    by_native = records or {}
    todo = []
    if projects.is_dir():
        files = sorted(set(projects.glob("*/*.jsonl")) | set(projects.glob("*/*/subagents/agent-*.jsonl")))
        for path in files:
            child = path.parent.name == "subagents"
            native = path.parents[1].name if child else path.stem
            session_id = f"cc-{native}" + (f"/agent-{path.stem.removeprefix('agent-')}" if child else "")
            try:
                stat = path.stat()
            except OSError:
                warnings["unreadable_sources"] += 1
                continue
            signature = f"claude:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"
            if state.get(session_id) == signature or (session_id not in state and floor is not None
                                                       and stat.st_mtime < floor):
                continue
            todo.append((path, child, native, session_id, signature))
    receipts = host_receipts(host_db, {native for _p, child, native, _s, _g in todo if not child}) if todo else {}
    for path, child, native, session_id, signature in todo:
        try:
            with path.open("rb") as stream:
                facts = claude_facts(stream, session_id, by_native.get(native), receipts.get(native), subagent=child,
                                     source="live", cutover_flipped_at=cutover_flipped_at)
            counted = write_rows(db, session_id, facts, "live", signature)
            receipt["claude_sessions"] += 1
            if commit_every and receipt["claude_sessions"] % commit_every == 0:
                db.commit()
            receipt["turns"] += counted[0]
            receipt["tool_calls"] += counted[1]
            warnings.update(facts["warnings"])
        except Exception as error:  # noqa: BLE001 - one odd session never stops the build
            warnings["session_failures"] += 1
            receipt["last_failure"] = f"{session_id}: {type(error).__name__}"
    if source is not None:
        low = 0 if everything else int((since - OLD_FILE_MARGIN) * 1000)
        split = has_parts(source)   # OpenCode 2.4.2 on: an assistant row's parts live in session_part
        for sid, raw_md, agent, created, updated in source.execute(
                "SELECT id, metadata, agent, time_created, time_updated FROM session_v2 WHERE time_updated>=?", (low,)):
            try:
                count, max_seq, max_tu = source.execute(
                    "SELECT count(*), coalesce(max(seq),-1), coalesce(max(time_updated),0) FROM session_message "
                    "WHERE session_id=?", (sid,)).fetchone()
                signature = f"opencode:{count}:{max_seq}:{max_tu}"
                parts = parts_signature(source, sid) if split else None
                if parts:   # only a session with split parts signs them: an older session keeps its signature
                    signature += f":{parts[0]}:{parts[1]}"
                if not count or state.get(sid) == signature:
                    continue
                try:
                    md = json.loads(raw_md) if raw_md else {}
                except ValueError:
                    md = {}
                info = {"id": sid, "agent": agent, "metadata": md if isinstance(md, dict) else {},
                        "time": {"created": created, "updated": updated}}
                messages = (opencode_message(mid, typ, tc, json.loads(data),
                                             message_parts(source, mid) if parts and typ == "assistant" else None)
                            for mid, typ, tc, data in source.execute(
                                "SELECT id, type, time_created, data FROM session_message WHERE session_id=? "
                                "ORDER BY seq, time_created, id", (sid,)))
                facts = opencode_facts(sid, info, messages, source="live", cutover_flipped_at=cutover_flipped_at)
                counted = write_rows(db, sid, facts, "live", signature)
                receipt["opencode_sessions"] += 1
                if commit_every and receipt["opencode_sessions"] % commit_every == 0:
                    db.commit()
                receipt["turns"] += counted[0]
                receipt["tool_calls"] += counted[1]
                warnings.update(facts["warnings"])
            except Exception as error:  # noqa: BLE001
                warnings["session_failures"] += 1
                receipt["last_failure"] = f"{sid}: {type(error).__name__}"
    receipt = dict(receipt)
    skipped = fold_skip_counts(db) - skipped_before
    if skipped:
        receipt["skipped_folded_rows"] = dict(skipped)
    if warnings:
        receipt["warnings"] = dict(warnings)
    if receipt:
        receipt["seconds"] = round(time.perf_counter() - started, 2)
    return receipt


# ------------------------------------------------------------------------------------------------ the backfill

def fill_model_clocks(db):
    """Past calls' model_start / model_end from what the ledger already holds (OpenCode's own clocks; Claude's
    call-timing lines); only NULLs are written."""
    from usage_db_claude import TIMING_COLUMNS, _clocks
    filled = db.execute("UPDATE calls SET model_start=timestamp, model_end=timestamp+coalesce(streamed_duration_ms,"
                        "duration_ms)/1000.0 WHERE source='opencode' AND model_start IS NULL").rowcount
    try:
        timings = db.execute("SELECT mid," + ",".join(TIMING_COLUMNS) + " FROM claude_ingest_timings").fetchall()
    except sqlite3.OperationalError:
        timings = []
    for mid, *values in timings:
        clocks = _clocks(*values)
        if clocks:
            filled += db.execute("UPDATE calls SET model_start=?, model_end=? WHERE id=? AND model_start IS NULL",
                                 (clocks["model_start"], clocks["model_end"], "claude:" + mid)).rowcount
    return filled


def original_facts(path):
    """{session id: facts} from one full original (oc_history.read_original): a Claude original's main and subagent
    transcripts with its host record, or an OpenCode original's session and messages."""
    from oc_history import read_original
    data = read_original(path)
    manifest = data["manifest"]
    if manifest["backend"] == "opencode":
        info = data["info"]
        return {info["id"]: opencode_facts(info["id"], info, data["messages"], source="original", cutover_flipped_at=None)}
    record, out = data["record"], {}
    main = manifest["key"].removeprefix("claude:")
    for name, _witness in data["transcripts"].items():
        parts = name.split("/")
        child = "subagents" in parts
        session_id = main + (f"/agent-{Path(name).stem.removeprefix('agent-')}" if child else "")
        out[session_id] = claude_facts(data["members"][name].splitlines(), session_id, record, subagent=child,
                                       source="original", cutover_flipped_at=None)
    return out


def history_facts(con, key, row):
    """One archived session's facts: its compact copy when History kept one, else read from its body."""
    try:
        stored = con.execute("SELECT version, codec, body, sha256 FROM facts WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        stored = None
    if stored is not None:
        import hashlib
        import zlib
        raw = zlib.decompress(stored["body"])
        if hashlib.sha256(raw).hexdigest() == stored["sha256"]:
            return json.loads(raw), "history"
    from oc_history import stored_turns
    _row, body = stored_turns(con, key, _row=row)
    backend = row["backend"]
    try:
        source = json.loads(row["source_json"]) if row["source_json"] else {}
    except ValueError:
        source = {}
    sid = key.split(":", 1)[1]
    if backend == "claude":
        session = claude_session(sid, source, subagent="/agent-" in sid)
        launch, manager = (None if "/agent-" in sid else launch_stamp(source)), is_manager("claude", source)
    else:
        session, launch, manager = opencode_session(sid, source), launch_stamp(source), is_manager("opencode", source)
    return build_facts(body_items(backend, body), session=session, manager=manager, launch=launch,
                       source="history", cutover_flipped_at=None), "history-body"


# @beacon[
#   id=usage-db-turns@backfill_turns,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=The one-time (re-runnable, idempotent) backfill of turns and tool_calls for past sessions: every live transcript and OpenCode session, then the full originals of sessions with no live source, then History (its compact copy, else its body); source says which. Also fills past calls' model_start/model_end. A session already built is never overwritten by a weaker source; a bad source is counted and skipped.,
# ]
def backfill_turns(db, source, records, projects, host_db, *, originals_dir=None, archive_path=None, progress=None):
    receipt = {"live": ingest_turns(db, source, records, projects, host_db, 0, time.time(), everything=True,
                                    commit_every=20)}
    db.commit()
    done = {row[0] for row in db.execute("SELECT session_id FROM turns_ingest_state")}
    counts, warnings = Counter(), Counter()
    if originals_dir and Path(originals_dir).is_dir():
        for number, path in enumerate(sorted(Path(originals_dir).glob("*/*.tar.gz")), 1):
            key = path.name.removesuffix(".tar.gz")
            main = key.split("-", 1)[1] if "-" in key else key
            if main in done:
                continue
            try:
                for session_id, facts in original_facts(path).items():
                    if session_id in done:
                        continue
                    counted = write_rows(db, session_id, facts, "original", "original:" + path.name)
                    done.add(session_id)
                    counts["original_sessions"] += 1
                    counts["turns"] += counted[0]
                    counts["tool_calls"] += counted[1]
                    warnings.update(facts["warnings"])
            except Exception as error:  # noqa: BLE001 - a damaged original is counted, never fatal
                warnings["original_failures"] += 1
                counts["last_original_failure"] = f"{path.name}: {type(error).__name__}"
            if number % 10 == 0:
                db.commit()   # short write transactions: the timer's build must never wait on the lock
                if progress:
                    progress("originals", number)
    db.commit()
    if archive_path and Path(archive_path).exists():
        from oc_history import open_archive
        con = open_archive(archive_path, readonly=True)
        try:
            rows = con.execute("SELECT * FROM sessions ORDER BY key").fetchall()
            for number, row in enumerate(rows, 1):
                session_id = row["key"].split(":", 1)[1]
                if session_id in done:
                    continue
                try:
                    facts, how = history_facts(con, row["key"], row)
                    counted = write_rows(db, session_id, facts, "history", "history:" + str(row["archived_at"]))
                    done.add(session_id)
                    counts[how.replace("-", "_") + "_sessions"] += 1
                    counts["turns"] += counted[0]
                    counts["tool_calls"] += counted[1]
                    warnings.update(facts.get("warnings") or {})
                except Exception as error:  # noqa: BLE001
                    warnings["history_failures"] += 1
                    counts["last_history_failure"] = f"{row['key']}: {type(error).__name__}"
                if number % 50 == 0:
                    db.commit()
                    if progress:
                        progress("history", number)
        finally:
            con.close()
    counts["model_clocks_filled"] = fill_model_clocks(db)
    db.commit()
    receipt.update(dict(counts))
    if warnings:
        receipt["warnings"] = dict(warnings)
    return receipt


# ------------------------------------------------------------------------------------------------ the read rows

# Taxonomy codes whose stamped name differs (contract Amendment 3): the raw values stay in t3_row_code / t3_sub_code.
# A helper needs none: its t3 sub-code is the parent's row name, which oc_stamp.ROWS holds as HELPER.<name>.
CODE_ALIASES = {"NO_NODE.usage_tap": "NO_NODE.tap"}


def normal_code(row_code, sub_code):
    """(code, basis): the taxonomy's family and sub-row codes in oc_stamp's FAMILY.sub form (a helper's sub-code, its
    parent's t3 row name, verbatim; CODE_ALIASES applied). `exact` when oc_stamp knows the code, `family` when only
    its family is known (the sub-row kept raw beside it), `unmapped` when neither is (the code stored as given)."""
    family = str(row_code or "").strip()
    sub = str(sub_code or "").strip()
    if not family:
        return None, "unmapped"
    candidate = family + ("." + sub if sub and sub != "-" else "")
    candidate = CODE_ALIASES.get(candidate, candidate)
    rows = getattr(oc_stamp, "ROWS", {}) if oc_stamp is not None else {}
    if candidate in rows:
        return candidate, "exact"
    if family in rows:
        return family, "family"
    return candidate, "unmapped"


# @beacon[
#   id=usage-db-turns@import_read_rows,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=The one-shot, idempotent import of the taxonomy's session_rows_t3 (codebook t3) from the path it is given, read-only, into session_rows_read: every source column as t3_<name> plus the code normalized to oc_stamp's FAMILY.sub form (helpers by their parent's t3 row name, usage-tap as NO_NODE.tap) and its basis; a re-run after oc_stamp gains codes updates only the changed rows; never touches sessions or a launch stamp, short transactions, a re-run changes nothing. The session_rows view joins it under the stamp.,
# ]
def import_read_rows(db, path, *, codebook="t3", batch=500):
    """Import `session_rows_t3` from the taxonomy database at `path`; returns the counts."""
    path = Path(path).expanduser().resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)) as source:
        source.execute("PRAGMA query_only=ON")
        have = [row[1] for row in source.execute("PRAGMA table_info(session_rows_t3)")]
        if "session_id" not in have:
            raise ValueError(f"{path}: no session_rows_t3 table with a session_id")
        taken = [c for c in READ_COLUMNS if c in have]
        rows = source.execute("SELECT session_id," + ",".join(taken) + " FROM session_rows_t3").fetchall()
    data = ["codebook", "code", "code_basis", *(f"t3_{c}" for c in READ_COLUMNS)]
    columns = ["session_id", *data, "imported_from", "imported_at"]
    sql = (f"INSERT INTO session_rows_read({','.join(columns)}) VALUES ({','.join('?' * len(columns))}) "
           "ON CONFLICT(session_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in columns[1:]) +
           " WHERE " + " OR ".join(f"session_rows_read.{c} IS NOT excluded.{c}" for c in data))
    existing = {row[0] for row in db.execute("SELECT session_id FROM session_rows_read")}
    counts, bases, now = Counter(), Counter(), time.time()
    for offset in range(0, len(rows), batch):
        for row in rows[offset:offset + batch]:
            values = dict(zip(["session_id", *taken], row))
            if not values["session_id"]:
                counts["without_session_id"] += 1
                continue
            code, basis = normal_code(values.get("row_code"), values.get("sub_code"))
            bases[basis] += 1
            changed = db.execute(sql, (values["session_id"], codebook, code, basis,
                                       *(values.get(c) for c in READ_COLUMNS), str(path), now)).rowcount
            counts["inserted" if values["session_id"] not in existing else "updated" if changed else "unchanged"] += 1
        db.commit()   # short transactions: builds and backfills write beside this
    counts["rows"] = len(rows)
    counts["matched"] = db.execute("SELECT count(*) FROM session_rows_read r JOIN sessions s ON s.id=r.session_id "
                                   "WHERE r.codebook=?", (codebook,)).fetchone()[0]
    counts["unmatched"] = db.execute("SELECT count(*) FROM session_rows_read WHERE codebook=?",
                                     (codebook,)).fetchone()[0] - counts["matched"]
    result = {**dict(counts), "code_basis": dict(bases)}
    missing = [c for c in READ_COLUMNS if c not in have]
    extra = [c for c in have if c not in READ_COLUMNS and c != "session_id"]
    if missing or extra:
        result["columns"] = {"missing": missing, "not_kept": extra}
    return result
