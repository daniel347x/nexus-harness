#!/usr/bin/env python3
"""oc_common.py — shared plumbing for the Manager CLI (oc_steer · oc_launch · oc_preflight · oc_peek).

Reuses oc_view.py (the boom) for everything it already does — the Workflowy MCP daemon client
(resolved strictly via workflowy_endpoint from OpenCode's declared mcp.servers.workflowy entry), OpenCode GETs, the YAML-block
extractor and the `ago()` formatter — and adds only what the boom deliberately lacks: HTTP
methods that SEND (POST / PATCH), the program registry helpers, session resolution, the small
Manager config file, and text-argument loading. The boom itself stays observation-only.

Nothing in here decides anything. Contract: [ap:VQSHUJ]; brief: [ap:SBDNUT].
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

_T = TypeVar("_T")

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252 (Manager-Session-021 lesson)
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_client import (  # noqa: E402  — the one OpenCode client
    OpenCodeError,
    model_ref_str,
    msg_cost,
    msg_created,
    msg_text,
    msg_tokens,
    msg_tools,
    msg_type,
    oc_call,
    oc_children,
    oc_create_session,
    oc_delete,
    oc_fork,
    oc_get,
    oc_inbox,
    oc_interrupt,
    oc_messages,
    oc_prompt,
    oc_recent_messages,
    oc_request,
    oc_session,
    oc_sessions,
    oc_status,
    oc_switch_model,
    oc_update_session,
    oc_wait,
    parse_model_ref,
    who,
)
from oc_view import (  # noqa: E402  — the boom is the reference Workflowy plumbing
    AP_RE,
    Workflowy,
    WorkflowyHTTP as _ViewWorkflowyHTTP,
    ago,
    extract_yaml_block as _extract_yaml_block,
)
from workflowy_invocation import (  # noqa: E402
    RPCFailure,
    TransportFailure,
    WorkflowyToolError,
    call_with_recovery,
    capable,
    result_text,
    tool_error,
)
import workflowy_endpoint  # noqa: E402  — the one declared Workflowy endpoint reader
import anchor_ids  # noqa: E402  — the one AP codec
from manager_session_ids import (  # noqa: E402  — the one Manager-Session codec
    ManagerSessionId,
    extract_from_dock_name,
    find_manager_sessions,
    format_short_stamp,
    parse_manager_session,
)

__all__ = [
    "AP_RE", "Workflowy", "WorkflowyHTTP", "cached_children", "cached_note", "ago", "extract_yaml_block", "oc_get", "oc_sessions", "oc_status",
    "oc_request", "oc_call", "oc_messages", "oc_recent_messages", "oc_inbox", "oc_session", "oc_children",
    "oc_create_session", "oc_update_session", "oc_switch_model",
    "oc_prompt", "oc_wait", "oc_interrupt", "oc_fork", "oc_delete", "OpenCodeError",
    "msg_type", "msg_text", "msg_tools", "msg_cost", "msg_tokens", "msg_created", "who",
    "parse_model_ref", "model_ref_str",
    "split_session_turns",
    "ap_core", "map_arguments", "QUICK_PAGE",
    "program_short_name", "today", "hms", "read_text_source", "prose_flag", "parse_model",
    "cap_line", "cap_list",
    "CONFIG_PATH", "IGNITION_ROOT", "load_config", "save_config", "note_json", "captured_ap", "find_yaml_key",
    "newest_session_index",
    "parse_session_id", "format_session_id", "normalize_session_id",
]

CONFIG_PATH = Path(__file__).resolve().parent / ".oc_config.json"   # decision 3: home of `manager_session`
IGNITION_ROOT = "[ap:QE4RXD]"
# ⚡ QUICK PROGRAM: the one page a quick program's Manager and Conductor read instead of INIT and the seeding reads.
# A root whose `policy:` block says `profile: quick` is run from it; oc_launch composes the quick ignition for such a root.
QUICK_PAGE = "[ap:XUWU84]"
# The ONE worker clause code may name (Dan, Manager-Session-069): every worker's one-line prompt names it, and so does
# every fork message. Every other clause reaches a worker through its dispatch, chosen by the conductor.
PRIMARY_WORKER_CLAUSE = "[ap:6EKDRI]"


# ----------------------------------------------------------------------------- OpenCode (session history)


# @beacon[
#   id=oc_common@split_session_turns,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Partition assistant turns into new spend and copied history using the session creation boundary; shared by seat/ask reporting and snapshot rollups.,
# ]
def split_session_turns(session: dict, messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (own assistant turns, inherited assistant turns), without mutating either input.

    A fork copies the source's messages, with their time and cost, into a NEW session whose own `cost` starts at 0.
    A turn created BEFORE that session is copied history, not a new charge, so summing message costs must skip it.
    This covers multi-turn bases and fork-of-fork history and needs no surviving source session.
    Unknown timestamps are NOT permission to guess: callers must withhold corrected accounting.
    """
    created = (session.get("time") or {}).get("created")
    if type(created) is not int or created <= 0:
        raise ValueError("session creation timestamp unavailable; cannot separate inherited cost")
    own, inherited = [], []
    for message in messages:
        if msg_type(message) != "assistant":
            continue
        at = msg_created(message)
        if at <= 0:
            raise ValueError("assistant creation timestamp unavailable; cannot separate inherited cost")
        (inherited if at < created else own).append(message)
    return own, inherited


# ----------------------------------------------------------------------------- program registry

# @beacon[
#   id=oc-common@extract_yaml_block,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Plain raw YAML-block parsing by key: exactly the block the note carries, never a registry-history projection and never an archive read.,
# ]
def extract_yaml_block(note: str, key: str) -> dict | None:
    """The raw YAML block named by ``key`` in ``note``: no history projection and no archive read."""
    return _extract_yaml_block(note, key)


def ap_core(handle: str) -> str | None:
    """The uppercase AP core of a handle, through the one AP codec (an explicit `[ap:CORE]` or `ap:CORE`)."""
    return anchor_ids.ap_core(handle)


def map_arguments(values: str | list[str] | None) -> list[str]:
    """Expand repeatable/multi-value --map arguments, including comma lists, in first-seen order."""
    if isinstance(values, str):
        values = [values]
    return list(dict.fromkeys(part.strip() for value in (values or []) for part in value.split(",") if part.strip()))


# @beacon[
#   id=opc@program_short_name,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Derive the program label from its root title without a character crop: remove AP-ID/tags/leading decoration and PROGRAM colon prefix, then stop only at a spaced dash boundary. Shared by Conductor launch, steer, seal and snapshot.,
# ]
def program_short_name(root_name_line: str, handle: str) -> str:
    """The complete human label before a spaced dash, with no character limit, e.g.
    '[ap:Y3DWY2] 🧰 PROGRAM: Manager CLI (boom …) — oc_steer …' → 'Manager CLI (boom …)'."""
    s = root_name_line or ""
    s = re.sub(r"^\[name: not editable\]\s*", "", s)
    s = AP_RE.sub("", s).strip()
    s = re.sub(r"\s#[\w\-]+", "", s).strip()                       # trailing tags
    s = re.sub(r"^[^\w\[]+", "", s)                                 # leading emoji run
    m = re.search(r"PROGRAM\s*:\s*(.+)", s)
    if m:
        s = m.group(1)
    s = re.split(r"\s+[—–-]{1,2}\s+", s, maxsplit=1)[0].strip()
    return s or (ap_core(handle) or handle)


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def hms(ms: int | None, seconds: bool = False) -> str:
    if not ms:
        return "--:--" + (":--" if seconds else "")
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S" if seconds else "%H:%M")


# ----------------------------------------------------------------------------- arguments


def read_text_source(path: str | None, *, strip: bool = True, allow_empty: bool = False) -> str:
    """Read literal UTF-8 from a path or stdin (-); refuse empty input.

    Existing message callers trim their outer whitespace. A caller with its own
    normalization, such as the boom's question keys, can retain it with strip=False.
    allow_empty preserves fields whose existing grammar uses a blank value.
    """
    if not path:
        raise SystemExit("give the text with --file PATH (or --file - for stdin)")
    if path == "-":
        source = getattr(sys.stdin, "buffer", sys.stdin).read()
        data = source.decode("utf-8-sig", "replace") if isinstance(source, bytes) else source
    else:
        p = Path(path)
        if not p.exists():
            raise SystemExit(f"--file {path}: not found")
        data = p.read_text(encoding="utf-8-sig")
    if not allow_empty and not data.strip():
        raise SystemExit(f"--file {path}: empty")
    return data.strip() if strip else data


# @beacon[
#   id=oc-common@prose_flag,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Register one prose flag and its file/stdin twin over read_text_source, preserving the destination, defaults, repeat action, exclusivity and meaningful empty values. Existing file spellings remain aliases; short argv text stays available without a second reader.,
# ]
def prose_flag(parser, flag, *, file_flags=(), group=None, required=False, strip=True, allow_empty=False, **kwargs):
    """Add --X TEXT / --X-file PATH (- is stdin), preserving argparse semantics.

    Pass group= for an existing cross-field exclusive group, otherwise this pair
    gets its own. Repeatable flags use action='append' on either form. A call
    chooses one form per flag; several file flags can each name a different file.
    file_flags replaces the generated spelling, for compatibility aliases.
    An existing positional prose input may use its name instead of --X; it stays
    positional and gains --X-file without a second parser or reader.
    """
    positional = not flag.startswith("-")
    files = file_flags or (("--" if positional else "") + flag.replace("_", "-") + "-file",)
    if positional:
        kwargs.update(nargs="?", default=argparse.SUPPRESS)

    def from_file(path):
        try:
            return read_text_source(path, strip=strip, allow_empty=allow_empty)
        except (OSError, UnicodeError, SystemExit) as error:
            parser.exit(2, f"{parser.prog}: error: {files[0]} {path!r}: {error}\n")

    target = group if group is not None else parser.add_mutually_exclusive_group(required=required)
    inline = target.add_argument(flag, **kwargs)
    file_options = dict(kwargs)
    file_options.pop("nargs", None)
    file_options.update(dest=inline.dest, default=argparse.SUPPRESS, metavar="PATH",
                        type=from_file,
                        help=f"{kwargs.get('help', 'the same text')}; UTF-8 file, or - for stdin. "
                             "Use a file or a quoted heredoc for long prose or $, backticks and quotes.")
    target.add_argument(*files, **file_options)
    return inline


def parse_model(spec: str) -> tuple[str, str]:
    """'openrouter/deepseek/deepseek-v4.1-flash' → ('openrouter', 'deepseek/deepseek-v4.1-flash');
    'anthropic/claude-fable-5-1' → ('anthropic', 'claude-fable-5-1'). Split at the FIRST slash."""
    if "/" not in spec:
        raise SystemExit(f"--model must be providerID/modelID (got '{spec}')")
    provider, model = spec.split("/", 1)
    if not provider or not model:
        raise SystemExit(f"--model must be providerID/modelID (got '{spec}')")
    return provider, model


# ----------------------------------------------------------------------------- output


# @beacon[
#   id=oc-common@cap_line,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Format the one trailing cap line for omitted list rows (e.g. '+70 more finished · --all'), returning None when nothing was omitted.,
# ]
def cap_line(omitted: int, *, flag: str = "--all", noun: str = "") -> str | None:
    """One trailing line naming how many rows were left out and the flag that shows them.

    Returns None when omitted <= 0.
    Exact wording:
      - without noun: '+70 more · --all'
      - with noun:    '+70 more finished · --all'
    """
    if isinstance(omitted, bool):
        raise ValueError(f"omitted must be an int, not bool (got {omitted!r})")
    if omitted <= 0:
        return None
    noun_text = (noun or "").strip()
    flag_text = (flag or "").strip()
    head = f"+{omitted} more {noun_text}" if noun_text else f"+{omitted} more"
    return f"{head} · {flag_text}" if flag_text else head


# @beacon[
#   id=oc-common@cap_list,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Cap a list to at most limit items (head by default, or last limit when tail=True; limit=None disables capping and limit=0 hides all) and return (shown, cap_line).,
# ]
def cap_list(
    items: Iterable[_T],
    limit: int | None,
    *,
    flag: str = "--all",
    noun: str = "",
    tail: bool = False,
) -> tuple[list[_T], str | None]:
    """Slice `items` to at most `limit` rows and build the trailing cap line via `cap_line`.

    - `limit=None` disables capping and returns `(list(items), None)`.
    - `limit=0` hides every row and returns `([], cap_line(len(items), ...))` (or `([], None)` when empty).
    - `tail=True` keeps the last `limit` items (chronological turns/logs); default keeps the first `limit`.
    - Raises ValueError when `limit < 0` or a bool is passed by mistake.
    """
    rows = list(items)
    if limit is None:
        return rows, None
    if isinstance(limit, bool) or limit < 0:
        raise ValueError(f"limit must be >= 0 or None (got {limit!r})")
    if len(rows) <= limit:
        return rows, None
    shown = [] if limit == 0 else (rows[-limit:] if tail else rows[:limit])
    return shown, cap_line(len(rows) - len(shown), flag=flag, noun=noun)


# ----------------------------------------------------------------------------- config


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            d = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))   # -sig: tolerate a BOM (PowerShell 5's Set-Content -Encoding utf8 writes one)
            return d if isinstance(d, dict) else {}
        except Exception as e:  # noqa: BLE001
            print(f"(note: {CONFIG_PATH} unreadable: {e})", file=sys.stderr)
    return {}


def save_config(d: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------- Manager-session id helpers


def parse_session_id(raw: Any) -> tuple[str, str | None]:
    """'84' → ('084', None) · '084-b' / '84b' / '084.B' → ('084', 'b'). Raises ValueError on anything else."""
    try:
        msid = parse_manager_session(raw, allow_bare=True)
    except ValueError as error:
        raise ValueError(f"not a Manager session number: {raw!r} (expected NNN or NNN-x, e.g. 084 or 084-b)") from error
    return f"{msid.ordinal:03d}", (msid.sub_ordinal or None)


def format_session_id(nnn: str, letter: str | None) -> str:
    """The canonical stamp for a Manager-Session number and its sub-session letter ('084', '084-b')."""
    return format_short_stamp(parse_manager_session(f"{nnn}{letter or ''}", allow_bare=True))


def normalize_session_id(raw: Any) -> str:
    """The canonical stamp: '084' for a primary session, '084-b' for a sub-session."""
    return format_session_id(*parse_session_id(raw))


def newest_session_index(names: Any) -> int | None:
    """Highest NNN among names that START with `Manager-Session-NNN` (an AP-ID prefix is tolerated;
    ARCHIVES, Residue, the Board and the canonicals never match). None when there is none."""
    parsed = [msid.ordinal for msid in (extract_from_dock_name(n or "") for n in names) if msid is not None]
    return max(parsed) if parsed else None


# ----------------------------------------------------------------------------- Workflowy helpers


# @beacon[
#   id=oc-common@WorkflowyHTTP,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Stdlib Streamable-HTTP Workflowy MCP client wired strictly onto workflowy_endpoint.endpoint(config_path) with serialized _call_lock + JSON/SSE framing, invocation recovery, and zero keeper pass deadlines or env/glob fallbacks.,
# ]
class WorkflowyHTTP(_ViewWorkflowyHTTP):
    """The Workflowy call interface without importing FastMCP's server stack on every short command.

    Requests share one HTTP connection and MCP session resolved strictly via ``workflowy_endpoint.endpoint``.
    The locks serialize HTTP framing and recovery, not Workflowy writes; the daemon remains the sole
    write/governance authority. Lost keyed replies recover receipts, never fresh writes.
    """
    def __init__(self, *, config_path: str | Path | None = None) -> None:
        Workflowy.__init__(self, lightweight=True, config_path=config_path)
        self._request_id = 0
        self._headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self._lock = asyncio.Lock()
        self._pending: set[asyncio.Task] = set()
        self._http: Any = None
        self._path: str = "/"

    async def _open_once(self) -> None:
        import http.client
        from urllib.parse import urlsplit

        url_str, tok = workflowy_endpoint.endpoint(self._config_path)
        self._endpoint_url = url_str
        self._auth_headers = {"Authorization": f"Bearer {tok}"}
        self._headers = {
            **self._auth_headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        parsed = urlsplit(url_str)
        connection = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        self._http = connection(parsed.hostname, parsed.port)
        self._path = parsed.path or "/"
        if parsed.query:
            self._path += "?" + parsed.query
        try:
            result = await self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                                    "clientInfo": {"name": "oc-ledgers", "version": "1"}})
            self._headers["MCP-Protocol-Version"] = result["protocolVersion"]
            self._invocation_capable = capable(result)
            await self._rpc("notifications/initialized", {}, notification=True)
            self._session_generation += 1
        except BaseException:
            if self._http is not None:
                self._http.close()
            raise

    async def _close_session(self) -> None:
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        if self._http is not None:
            self._http.close()
        self._invocation_capable = False

    def _post(self, body):
        had_session = "Mcp-Session-Id" in self._headers
        self._http.request("POST", self._path, json.dumps(body).encode("utf-8"), self._headers)
        response = self._http.getresponse()
        session = response.getheader("Mcp-Session-Id")
        if session:
            self._headers["Mcp-Session-Id"] = session
        raw = response.read().decode("utf-8")
        if response.status not in (200, 202, 204):
            message = f"Workflowy MCP HTTP {response.status}: {raw[:300]}"
            if response.status == 404 and had_session:
                raise TransportFailure(message, not_sent=True)
            if response.status >= 500:
                raise TransportFailure(message)
            raise RuntimeError(message)
        if "id" not in body:
            return None
        try:
            if response.getheader("Content-Type", "").split(";", 1)[0] == "text/event-stream":
                # MCP SSE events can carry progress before the reply and multi-line data fields.
                messages = []
                for event in raw.replace("\r\n", "\n").split("\n\n"):
                    data = "\n".join(line[5:].lstrip(" ") for line in event.splitlines() if line.startswith("data:"))
                    if data:
                        messages.append(json.loads(data))
            else:
                messages = [json.loads(raw)] if raw else []
        except ValueError as error:
            raise TransportFailure(f"Workflowy MCP malformed reply: {error}") from error
        for message in messages:
            if message.get("id") == body["id"]:
                if "error" in message:
                    raise RPCFailure(message["error"])
                if isinstance(message.get("result"), dict):
                    return message["result"]
        raise TransportFailure("Workflowy MCP response ended without the request's reply")

    async def _rpc(self, method, params, notification=False):
        async def send():
            async with self._lock:
                body = {"jsonrpc": "2.0", "method": method, "params": params}
                if not notification:
                    self._request_id += 1
                    body["id"] = self._request_id
                return await asyncio.to_thread(self._post, body)
        # wait_for (the 20s stamp check) may cancel its waiter, but cannot stop a socket-reading thread.
        # Keep that transaction and lock alive so a later append cannot corrupt its response framing.
        task = asyncio.create_task(send())
        self._pending.add(task)
        def done(future):
            self._pending.discard(future)
            if not future.cancelled():
                future.exception()  # retrieve failures even when the original waiter timed out
        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _send_tool(self, family, arguments):
        return await self._rpc("tools/call", {"name": family, "arguments": arguments})

    async def call(self, family, verb, params=None, *, invocation_id=None):
        # This adapter has one HTTP framing stream. Its recovery must finish
        # before a queued call can borrow a replacement connection/session.
        async with self._call_lock:
            self.calls += 1
            return result_text(await call_with_recovery(self, family, verb, params, invocation_id=invocation_id))

    async def __aexit__(self, *exc):
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        def close():
            if self._http is None:
                return
            try:
                if "Mcp-Session-Id" in self._headers:
                    self._http.request("DELETE", self._path, headers=self._headers)
                    self._http.getresponse().read()
            except Exception:
                pass  # best-effort MCP session cleanup must not mask a tool's result or error
            finally:
                self._http.close()
        await asyncio.to_thread(close)


def run_bounded(work: Any, seconds: float) -> Any:
    """asyncio.run(work()) for at most `seconds` → its result, or TimeoutError. A WorkflowyHTTP socket read cannot be
    cancelled (wait_for abandons only its waiter, and the client's exit waits for the read), so the work runs on a
    daemon thread and a late reply finishes behind the caller."""
    import threading
    box: dict = {}

    def run():
        try:
            box["value"] = asyncio.run(work())
        except BaseException as e:  # noqa: BLE001 — re-raised in the caller's thread
            box["error"] = e
    thread = threading.Thread(target=run, daemon=True, name="workflowy-bounded")
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"no reply within {seconds:.0f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# @beacon[
#   id=oc-common@call_bounded,
#   slice_labels=opc-basic,opc-optimizer-clock,
#   kind=ast,
#   comment=Runs synchronous fn() on a daemon thread for at most seconds and raises TimeoutError without letting a late call hold the process open at atexit.,
# ]
def call_bounded(fn, seconds: float):
    """Execute synchronous fn() on a daemon thread for at most `seconds`, raising TimeoutError without blocking atexit."""
    import threading
    box: dict = {}
    done = threading.Event()

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 — re-raised on caller thread
            box["error"] = e
        finally:
            done.set()
    thread = threading.Thread(target=run, daemon=True, name="call-bounded")
    thread.start()
    if not done.wait(seconds):
        raise TimeoutError(f"no reply within {seconds:.0f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# @beacon[
#   id=oc-common@cached_children,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Root name and uncompleted direct-child identities from a depth-capped, headings-only raw cache render. No API, tab or Dock vocabulary; no notes, so the reply stays small (a notes render of the Manager Sessions Dock is over 1 MB).,
# ]
async def cached_children(wf: Workflowy, handle: str) -> tuple[str, list[dict]]:
    """Cache-only (root name, direct children), in document order; completed children are excluded.

    include_rows preserves exact names/UUIDs without parsing a rendered outline. headings_only=True leaves the notes
    out, which keeps a large Dock's reply small and fast (the notes are never used). allow_anchor_dock=True and
    descend_policy=all bypass both live Dock-vocabulary reads.
    """
    txt = await wf.call("glimpse", "run", {"root_handle": handle, "recursive": False, "descend_policy": "all",
                                          "allow_anchor_dock": True, "headings_only": True, "include_rows": True})
    j = note_json(txt)
    if not j or j.get("error") or j.get("success") is False or not isinstance(j.get("rows"), list):
        raise RuntimeError(f"cache child inventory of {handle} failed: {txt[:200]}")
    rows = j["rows"]
    roots = [r for r in rows if r.get("depth") == 0]
    if len(roots) != 1 or not roots[0].get("uuid"):
        raise RuntimeError(f"cache child inventory of {handle} has no unique root")
    return roots[0]["name"], [r for r in rows if r.get("depth") == 1]


# @beacon[
#   id=oc-common@cached_note,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Exact semantic name/note from cache-only SCRY with only the requested root retained; bypasses the browser Dock guard. Never calls node.read or refreshes.,
# ]
async def cached_note(wf: Workflowy, handle: str) -> tuple[str, str]:
    """An exact cached note, not rendered Markdown. SCRY's legacy `_source: api` label is not its read provenance."""
    txt = await wf.call("node", "scry", {"root_handle": handle, "depth": 0, "size_limit": 1,
                                        "allow_anchor_dock": True})
    j = note_json(txt)
    root = j.get("root") if j else None
    if not j or j.get("error") or j.get("success") is False or not isinstance(root, dict) or not root.get("id"):
        raise RuntimeError(f"cache note read of {handle} failed: {txt[:200]}")
    return root.get("name") or "", root.get("note") or ""


def note_json(txt: str) -> dict | None:
    """Parse a Workflowy tool's text reply as JSON if it is JSON, else None."""
    try:
        j = json.loads(txt)
    except (json.JSONDecodeError, TypeError):
        return None
    return j if isinstance(j, dict) else None


# @beacon[
#   id=oc-common@captured_ap,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one anchor.point.capture handle reader: returns the canonical detail.ap_id of an acknowledged mutation ack (success is True); raises WorkflowyToolError on an unreadable reply, a missing or false success, or a missing or non-AP detail.ap_id; never scans the reply text and never falls back to a top-level ap_id or uuid.,
# ]
def captured_ap(reply: str) -> str:
    """Return only an acknowledged capture's canonical detail.ap_id, never a prose citation."""
    data = note_json(reply) if isinstance(reply, str) else None
    if data is None:
        raise WorkflowyToolError(f"point.capture: unreadable reply: {str(reply)[:200]}")
    if data.get("success") is not True:
        raise WorkflowyToolError(
            f"point.capture not acknowledged: {str(reply)[:200]}",
            error=tool_error(data) or None,
        )
    detail = data.get("detail")
    ap_id = detail.get("ap_id") if isinstance(detail, dict) else None
    try:
        parsed = anchor_ids.parse_handle(ap_id) if isinstance(ap_id, str) else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.kind != "ap":
        raise WorkflowyToolError(
            "point.capture acknowledged without detail.ap_id; whether a page was created is not known: "
            f"{str(reply)[:200]}"
        )
    return parsed.canonical


def find_yaml_key(obj: Any, key: str) -> Any:
    """Depth-first search for `key` anywhere inside parsed YAML (StageConfiguration nests its fields)."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            hit = find_yaml_key(v, key)
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = find_yaml_key(v, key)
            if hit is not None:
                return hit
    return None


def _unused() -> None:  # keep static checkers quiet about the re-exported names
    _ = (ago, oc_status, time)


# ----------------------------------------------------------------------------- context profiles

CONTEXT_PROFILE_FILE = Path(__file__).resolve().parent.parent / "config" / "context_profiles.json"


# @beacon[
#   id=oc-common@context_profiles,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Read context-profiles/1 afresh for Python helpers and validate each row's optional refuse as absent/null or a number in (0, 1]; context_profile permits exact ids then regex/fallback and profile_target has its own defaults. G7 uses load_strict_context_profile and the plugin uses its cached exact-ids mirror instead; missing, invalid or corrupt JSON raises.,
# ]
def context_profiles() -> list[dict]:
    """Read policy for Python helpers, not G7's strict lookup or the plugin's cached mirror.

    Read on every call, never cached, so an edited file is followed immediately; a missing, corrupt,
    wrong-schema file or a non-null refuse outside (0, 1] raises instead of yielding an empty table.
    """
    try:
        data = json.loads(CONTEXT_PROFILE_FILE.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"cannot read {CONTEXT_PROFILE_FILE}: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError(f"{CONTEXT_PROFILE_FILE} is not JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != "context-profiles/1":
        raise RuntimeError(f"{CONTEXT_PROFILE_FILE}: schema must be 'context-profiles/1'")
    profiles = data.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise RuntimeError(f"{CONTEXT_PROFILE_FILE}: profiles must be a non-empty list")
    for index, row in enumerate(profiles):
        if isinstance(row, dict) and "refuse" in row and row["refuse"] is not None:
            refuse = row["refuse"]
            if type(refuse) not in (int, float) or not (0 < refuse <= 1):
                raise RuntimeError(
                    f"{CONTEXT_PROFILE_FILE}: profiles[{index}].refuse must be null or a number in (0, 1]")
    return profiles


def match_context_profile(rows: list[dict], model_id: str, provider: str | None = None) -> dict | None:
    """Match a model against the profiles table: exact `ids` first, then case-insensitive `match` fallback."""
    model = (model_id or "").strip()
    full = f"{provider}/{model}" if provider and model else model
    candidates = {c.lower() for c in (full, model) if c}
    if candidates:
        for p in rows:
            if p.get("fallback"):
                continue
            exact = {str(item).lower() for item in (p.get("ids") or ())}
            if exact and candidates & exact:
                return p
    target = full or model
    for p in rows:
        pattern = p.get("match")
        if pattern and re.search(pattern, target, re.I):
            return p
    return None


def context_profile(model_id: str) -> dict:
    """The matching profile (exact `ids` first, then `match` regex); the last row is the fallback."""
    rows = context_profiles()
    return match_context_profile(rows, model_id or "") or rows[-1]


def catalog_window(provider_id: str | None, model_id: str | None) -> int:
    """Python catalog helper: return `limit.input` when it is smaller than `limit.context`, else `limit.context`.

    Missing models or failed reads return 0. This is not the context_status denominator:
    that tool reads the session's measured or stored window through Room, with an explicit argument override.
    A catalog value is not an observation of a session's actual native window.
    """
    if not model_id:
        return 0
    try:
        from oc_client import oc_models
        for m in oc_models():
            if (m.get("id") == model_id or m.get("modelID") == model_id) and (not provider_id or m.get("providerID") == provider_id):
                lim = m.get("limit") or {}
                ctx, inp = int(lim.get("context") or 0), int(lim.get("input") or 0)
                return inp if inp and (not ctx or inp < ctx) else ctx
    except Exception:  # noqa: BLE001
        return 0
    return 0


# @beacon[
#   id=opc@context_role,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Classify context roles from native identity and registered work or seat traits; workers and legacy non-Conductor forks win over an inherited Conductor agent while the context-profile mapping stays unchanged.,
# ]
def context_role(session: dict) -> str:
    """The context profile role, from native host role or OpenCode metadata/parentage/agent."""
    role = str(session.get("role") or "").lower()
    md = session.get("metadata") or {}
    from session_kinds import has_trait
    kind = md.get("kind")
    if (role in ("worker", "helper", "base") or session.get("parentID")
            or has_trait(kind, "is_work") or has_trait(kind, "is_seat")
            or (kind == "fork" and md.get("fork_source") != "conductor")):
        return "worker"
    if role == "conductor" or md.get("kind") == "conductor" or session.get("agent") == "conductor":
        return "conductor"
    return "primary"


# @beacon[
#   id=opc@profile_target,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Computes a Python caller's selected role target from a supplied profile and window, retaining its conductor and primary/worker defaults; this helper is not the Room-backed context_status tool's exact-id matching or unknown-fact policy.,
# ]
def profile_target(prof: dict, window: int, worker: bool = True, *, role: str | None = None) -> float:
    """Compute a Python caller's target from its supplied profile and window.

    `worker` retains the existing caller API; an explicit role selects conductor,
    primary or worker. Conductor fractions are optional and otherwise use
    max(0.70, the primary handoff). Primary/worker token targets divide by the
    supplied window; missing fractions retain 0.60/0.65 respectively.
    These are this helper's rules, not parity with the Room-backed context_status tool,
    whose exact-id profile selection, stored target and unknown-fact handling are separate.
    """
    if role == "conductor":
        conductor = prof.get("conductor")
        return float(conductor) if conductor is not None else max(0.70, profile_target(prof, window, worker=False))
    if role is not None:
        worker = role == "worker"
    key = "land_by" if worker else "handoff"
    tokens = prof.get(f"{key}_tokens")
    if tokens:
        return float(tokens) / max(1, window)
    return float(prof.get(key) or (0.65 if worker else 0.60))
