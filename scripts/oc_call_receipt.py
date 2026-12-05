#!/usr/bin/env python3
"""oc_call_receipt.py — has the Manager actually got a background call's completion notice?

A Manager's background call (a forklift's `--fork-self` call, or its `seat wait --forklift` re-arm) prints and ends,
and its runtime then puts a completion notice into the Manager's conversation. Only that notice, durably in the
conversation, is a Manager-side receipt: an inbox transaction, flushed output or a clean exit is not
(oc_inbox_agent.settle_claims settles a forklift's claimed stop on it, [ap:WGIWSZ]).

  Claude Code. The call is a background Bash task, and its stdout IS its task file
      (…/‹the Manager's native uuid›/tasks/‹task id›.output), so the call knows its own task id (own_call). The
      receipt is a model-facing record of the Manager's native transcript whose `<task-notification>` names that task
      id: a `user` record whose origin is task-notification (the notice opened a turn), or a `queued_command`
      attachment (absorbed mid-turn). The transcript is the conversation `--resume` reloads; Claude Code itself
      ignores its `queue-operation` lines when it rebuilds one. An `enqueue` line for the task means the notice is
      queued in the live Manager process (pending); that process gone without the record, the notice removed unread,
      or no notice queued at all NOTICE_GRACE after the call ended (a stopped or killed task queues none) is lost.
  OpenCode. The call is a background shell (its Shell.Info id, found by pid ancestry: oc_manager_fork.own_shell).
      The receipt is the Manager session's `synthetic` history message for that shell (metadata source shell, its
      shellID) with state completed, whose text carries the output; a notice still in the session inbox, or a shell
      still settling, is pending; a cancelled or failed notice is lost (it carries no output).

receipt(call, marker=…) → {verdict: received · pending · lost · unknown, why, evidence}. A notice is not the stop:
a Claude notice carries only a summary and a pointer into /tmp. So `received` means the stop's own text (`marker`,
which opens and closes the report) is in a durable model-facing record of the Manager's conversation: on Claude a
tool result in which the Manager read the call's output (or a notice that carries it); on OpenCode the completed
shell notice's own text. A Claude notice not yet read is pending while its output file exists and lost once it is gone;
an OpenCode notice without the marker is lost. Only received settles a stop; lost returns it to the inbox's batch;
pending and unknown wait, bounded by the caller. Nothing here writes anything.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_claude_view import queued_message

NOTICE_GRACE = 120.0
"""After a call ends, how long its runtime may take to queue its notice before none is coming (a stopped or killed
Claude task queues none)."""

PROBE_TAIL = 262144
"""Bytes of the Manager's transcript tail the capability probe reads to check its form."""

TASK_FILE = re.compile(r"/(?P<session>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/tasks/"
                       r"(?P<task>[A-Za-z0-9_-]+)\.output$")
"""A Claude Code background task's own output file: its stdout and stderr, named by the session and the task id."""


def _verdict(verdict: str, why: str, **evidence) -> dict:
    return {"verdict": verdict, "why": why, "evidence": evidence}


# ----------------------------------------------------------------------------- the call's own identity

def _proc_start(pid: int) -> str | None:
    from oc_doorbell import proc_start
    return proc_start(pid)


# @beacon[
#   id=oc-call-receipt@own_call,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The calling background call's own identity, for its Manager-side receipt: on Claude its task id read from its own stdout (the Manager's tasks/‹id›.output file), the Manager's transcript and Claude Code process witness; on OpenCode its shell id by pid ancestry. A foreground call, another session's task or anything unreadable is refused with the reason: the doorbell then behaves as before.,
# ]
def own_call(env: dict | None = None, *, readlink: Callable[[str], str] = os.readlink,
             runtime: str | None = None, transcript_of: Callable | None = None,
             shell_of: Callable | None = None) -> tuple[dict | None, str]:
    """→ (call, "") or (None, why not). `runtime` defaults to the caller's nearest runtime ancestor."""
    env = os.environ if env is None else env
    if runtime is None:
        import oc_doorbell
        runtime = oc_doorbell.nearest_runtime(env)
    if runtime == "claude":
        return _claude_call(env, readlink=readlink, transcript_of=transcript_of)
    if runtime == "opencode":
        return _opencode_call(env, shell_of=shell_of)
    return None, "this call runs under neither a Claude Code nor an OpenCode Manager"


def _claude_call(env, *, readlink, transcript_of) -> tuple[dict | None, str]:
    eid = str(env.get("CC_CONTEXT_EXECUTION_ID") or "")
    native = eid[3:] if eid.startswith("cc-") else ""
    try:
        out = readlink(f"/proc/{os.getpid()}/fd/1")
    except OSError as e:
        return None, f"its own output cannot be read ({e.strerror or e})"
    found = TASK_FILE.search(out or "")
    if not native or not found or found.group("session") != native:
        return None, "it is not a background task of this Manager (its output is not the Manager's task file)"
    try:
        pid = int(env.get("CLAUDE_PID") or 0)
    except ValueError:
        pid = 0
    start = _proc_start(pid) if pid > 0 else None
    if not start:
        return None, "the Manager's Claude Code process cannot be identified (CLAUDE_PID)"
    try:
        if transcript_of is None:
            import oc_claude_view
            transcript_of = oc_claude_view.transcript_path
        path = transcript_of(eid)
        size = Path(path).stat().st_size if path else None
    except OSError as e:
        return None, f"the Manager's transcript cannot be read ({e.strerror or e})"
    if size is None:
        return None, "the Manager's transcript is not on disk"
    return {"runtime": "claude", "manager": eid, "task_id": found.group("task"), "output_file": out,
            "transcript": str(path), "offset": size, "manager_pid": pid, "manager_start": start}, ""


def _opencode_call(env, *, shell_of) -> tuple[dict | None, str]:
    sid = str(env.get("OPENCODE_SESSION_ID") or "")
    if not sid.startswith("ses_"):
        return None, "this OpenCode call names no session (OPENCODE_SESSION_ID)"
    try:
        if shell_of is None:
            from oc_client import oc_get
            from oc_manager_fork import own_shell
            session = oc_get(f"/api/session/{sid}", timeout=20)
            shell = own_shell(session)
            directory = ((session or {}).get("location") or {}).get("directory")
        else:
            shell, directory = shell_of(sid)
    except Exception as e:  # noqa: BLE001 — unreadable: no receipt can be promised, so the doorbell stays as before
        return None, f"its OpenCode shell cannot be read ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__})"
    if not shell or not shell.get("id"):
        return None, "it is not a background shell of this Manager's session"
    return {"runtime": "opencode", "manager": sid, "shell_id": str(shell["id"]), "directory": directory,
            "output_file": shell.get("file")}, ""


# ----------------------------------------------------------------------------- can its receipt be read now?

def probe(call: dict) -> str | None:
    """None when this call's receipt can be read now; otherwise why not (the doorbell then rings as before)."""
    try:
        if call.get("runtime") == "claude":
            if _proc_start(int(call["manager_pid"])) != call.get("manager_start"):
                return "the Manager's Claude Code process is not the one this call runs under"
            return _claude_form(Path(call["transcript"]), call["manager"][3:])
        if call.get("runtime") == "opencode":
            from oc_client import oc_inbox, oc_messages
            oc_messages(call["manager"], type="synthetic")
            oc_inbox(call["manager"])
            return None
    except Exception as e:  # noqa: BLE001
        return f"its receipt cannot be read ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__})"
    return "unknown runtime"


TASK_ID_TAG = re.compile(r"<task-id>([^<]+)</task-id>")


def _notice_task_id(record: dict | None, text: str | None = None) -> str | None:
    """One reader for a Claude task notice's task id: typed record field first, else <task-id> in text.

    Claude Code transcripts carry origin.runId (distinct from the task output filename's task_id) on
    user task-notification records and no taskId field on queue-operation records; this is the one
    fallback reader for Claude Code's text-only XML tag.
    """
    if isinstance(record, dict):
        for key in ("taskId", "task_id"):
            val = record.get(key)
            if isinstance(val, str) and val:
                return val
    if isinstance(text, str):
        match = TASK_ID_TAG.search(text)
        if match:
            return match.group(1)
    return None


def _claude_form(path: Path, native: str) -> str | None:
    """The transcript is in the form receipt() reads: its tail parses, names this session, and every model-facing
    task notice in it names its task id where this script looks."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        fh.seek(max(0, size - PROBE_TAIL))
        lines = fh.read().split(b"\n")
    records = [r for r in map(_parse, lines[1:] if size > PROBE_TAIL else lines) if r is not None]
    if not any(r.get("sessionId") == native for r in records):
        return "the Manager's transcript is not in the form this script reads (no record of this session in its tail)"
    for r in records:
        text = _notice_text(r)
        if text is not None and _notice_task_id(r, text) is None and "<task-notification>" in text:
            return "this Claude Code's task notices are not in the form this script reads"
    return None


# ----------------------------------------------------------------------------- the receipt

def _parse(raw: bytes) -> dict | None:
    try:
        record = json.loads(raw)
    except ValueError:
        return None   # blank, cut at the window's start, or a line still being written
    return record if isinstance(record, dict) else None


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in value)
    return ""


def _said(record: dict) -> str:
    """Main-chain user text and tool results, or a delivered queued prompt recognized by the shared reader."""
    if record.get("isSidechain") is True or record.get("type") not in ("user", "attachment"):
        return ""
    if record["type"] == "attachment":
        queued = queued_message(record)
        return queued["text"] if queued else ""
    content = (record.get("message") if isinstance(record.get("message"), dict) else {}).get("content")
    if not isinstance(content, list):
        return _text(content)
    return "\n".join(_text(b.get("content")) if isinstance(b, dict) and b.get("type") == "tool_result"
                     else _text([b]) for b in content)


def _notice_text(record: dict) -> str | None:
    """Read a main-chain task notice from a user record or from the shared delivered-command reader."""
    if record.get("isSidechain") is True:
        return None
    if record.get("type") == "user":
        origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
        if origin.get("kind") == "task-notification" or record.get("turnOrigin") == "task_notification":
            message = record.get("message") if isinstance(record.get("message"), dict) else {}
            return _text(message.get("content"))
        return None
    queued = queued_message(record)
    return queued["text"] if queued and queued["origin"] == "task-notification" else None


# @beacon[
#   id=oc-call-receipt@receipt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read-only Manager-side receipt for one ended call. Claude requires the stop marker in main-chain user text or a tool result or a queued prompt recognized by the shared reader; other attachments and bare notices do not prove delivery. A notice alone is pending while its output exists. A dropped notice or gone output is lost. OpenCode requires its completed synthetic shell notice with the marker. Unreadable is unknown. Never writes.,
# ]
def receipt(call: dict, *, ended_for: float | None = None, now: float | None = None, marker: str = "") -> dict:
    """The receipt verdict for `call` (own_call's identity), whose process ended `ended_for` seconds ago (None: not
    known to have ended; then nothing is called lost for want of a notice); `marker` is the stop's own text.
    A Claude attachment counts only when the shared transcript reader recognizes a delivered queued prompt."""
    now = time.time() if now is None else now
    if not marker:
        return _verdict("unknown", "no stop text to look for: a bare notice is never a receipt")
    try:
        if call.get("runtime") == "claude":
            return _claude_receipt(call, ended_for, marker)
        if call.get("runtime") == "opencode":
            return _opencode_receipt(call, ended_for, marker)
    except Exception as e:  # noqa: BLE001 — never a guess: the caller waits, bounded, then the batch carries it
        return _verdict("unknown", f"its receipt could not be read ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__})")
    return _verdict("unknown", "this call names no runtime whose receipt this script reads")


def _claude_receipt(call: dict, ended_for: float | None, marker: str) -> dict:
    path, task = Path(call["transcript"]), str(call["task_id"])
    task_bytes = task.encode()
    probe = marker.split("(")[0].encode()     # ASCII: the transcript may escape the marker's emoji
    try:
        size = path.stat().st_size
    except OSError as e:
        return _verdict("unknown", f"the Manager's transcript cannot be read ({e.strerror or e})")
    start = int(call.get("offset") or 0)
    if size < start:
        start = 0    # rewritten under us: read it all
    with path.open("rb") as fh:
        fh.seek(start)
        lines = fh.read(size - start).split(b"\n")
    queued, dropped, noticed = False, None, None
    for raw in lines:
        if task_bytes not in raw and probe not in raw:
            continue
        record = _parse(raw)
        if record is None:
            continue
        if marker in _said(record):
            return _verdict("received", "its stop is in the Manager's conversation", uuid=record.get("uuid"),
                            at=record.get("timestamp"), record=record.get("type"))
        text = _notice_text(record)
        if text is not None and _notice_task_id(record, text) == task:
            noticed = record.get("uuid") or "?"
            continue
        if record.get("type") == "queue-operation" and _notice_task_id(record, _text(record.get("content"))) == task:
            # In file order: a notice removed unread and then queued again (a requeue) is queued.
            if record.get("operation") == "enqueue":
                queued, dropped = True, None
            elif record.get("operation") == "remove" and record.get("reason") != "absorbed_mid_turn":
                queued, dropped = False, record.get("reason") or "removed"
    if noticed:     # the notice is only a pointer: the stop is the Manager's once it has read the report
        if call.get("output_file") and Path(call["output_file"]).is_file():
            return _verdict("pending", "its notice is in the Manager's conversation; the report it points to is "
                                       "not read yet", notice=noticed)
        return _verdict("lost", "its notice reached the Manager, but the report it points to is gone, never read",
                        notice=noticed)
    if dropped:
        return _verdict("lost", f"its notice was removed from the Manager's queue unread ({dropped})")
    if _proc_start(int(call.get("manager_pid") or 0)) != call.get("manager_start"):
        return _verdict("lost", "the Manager's Claude Code process ended before its notice reached the conversation")
    if queued:
        return _verdict("pending", "its notice is queued in the live Manager")
    if ended_for is not None and ended_for >= NOTICE_GRACE:
        return _verdict("lost", "no notice was queued for it (a stopped or killed call queues none)")
    return _verdict("pending", "its notice is not queued yet")


def _opencode_receipt(call: dict, ended_for: float | None, marker: str) -> dict:
    from oc_client import oc_get, oc_inbox, oc_messages
    sid, shell = call["manager"], str(call["shell_id"])
    for m in reversed(oc_messages(sid, type="synthetic")):
        md = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
        if md.get("source") != "shell" or shell not in (md.get("shellID"), md.get("jobID")):
            continue
        if md.get("state") == "completed" and marker in str(m.get("text") or ""):
            return _verdict("received", "its stop is in the Manager's session history", message=m.get("id"),
                            state="completed", exit=md.get("exit"))
        if md.get("state") == "completed":
            return _verdict("lost", "its notice reached the Manager without the stop's text", message=m.get("id"))
        return _verdict("lost", f"its notice reached the Manager as {md.get('state') or 'unknown'}, without its output",
                        message=m.get("id"), state=md.get("state"))
    if any(shell in json.dumps(item, default=str) for item in oc_inbox(sid) or []):
        return _verdict("pending", "its notice waits in the Manager session's inbox")
    query = f"?location[directory]={call['directory']}" if call.get("directory") else ""
    try:
        info = oc_get(f"/api/shell/{shell}{query}", timeout=20) or {}
    except Exception:  # noqa: BLE001 — a shell forgotten after its notice: the history above decides
        info = {}
    if info.get("status") == "running":
        return _verdict("pending", "its shell has not settled yet")
    if ended_for is not None and ended_for >= NOTICE_GRACE:
        return _verdict("lost", "no notice for its shell reached the Manager's session")
    return _verdict("pending", "its notice has not been admitted yet")
