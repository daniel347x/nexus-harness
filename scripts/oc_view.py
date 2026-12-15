#!/usr/bin/env python3
"""oc_view.py — "one boom": view conductor programs and sessions strictly through Room and Workflowy.

State across all three engines (OpenCode, Claude Code, Antigravity/Neon) comes strictly from
Room (I-4: `Room.program`, `Room.program_kind`, `Room.seat`, `Room.reports`, `Room.open_sessions`,
`Room.sessions_born`, `Room.session`, `Room.session_by_prefix`). Conversation bodies come through
each engine's single native reader (`opencode_records`, `claude_records`, `agy_records`).
Workflowy connections read the single declared endpoint from `scripts/workflowy_endpoint.py`
(`~/.config/opencode/opencode.json`).

Observation only: this script never sends a message to any session.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import html
import io
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; the tails are UTF-8 prose
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from oc_client import (  # noqa: E402  — message projection helpers
    msg_created,
    msg_text,
    msg_tools,
    msg_type,
    who,
)
from oc_claude_view import phase_note  # noqa: E402
from oc_ledger import counts as ledger_counts  # noqa: E402
from workflowy_invocation import (  # noqa: E402
    REPLY_TOO_LARGE,
    RPCFailure,
    TransportFailure,
    call_with_recovery,
    capable,
    connect_with_retry,
    reply_too_large_message,
    result_text,
)

AP_RE = re.compile(r"\[ap:([A-Za-z0-9]+)\]")
OPERATION_ID = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
RULE = "=" * 96
THIN = "-" * 96
RECENT_DEFAULT = 15


# ----------------------------------------------------------------------------- Conversation history


def history(sid: str, *, room: Any = None, session: dict[str, Any] | None = None) -> list[dict]:
    """One session's whole history, oldest first, routed strictly by Room.session(sid).engine."""
    from oc_view_reports import report_messages

    return report_messages(sid, room=room, session=session)


def ago(ms: int | None) -> str:
    if not ms:
        return "?"
    s = max(0, int(time.time() - ms / 1000))
    if s < 90:
        return f"{s}s ago"
    if s < 5400:
        return f"{s // 60}m ago"
    if s < 172800:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


# @beacon[
#   id=auto-beacon@tail_text-4hb1,
#   role=tail_text,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def tail_text(sid: str, budget: int, show_tools: bool) -> tuple[list[str], int]:
    """Return (lines, total_messages): the most recent message TEXT up to `budget` bytes, oldest first."""
    msgs = history(sid)
    chunks: list[str] = []
    used = 0
    for m in reversed(msgs):
        if msg_type(m) not in ("user", "assistant", "synthetic", "shell", "compaction"):
            continue
        text = msg_text(m).strip()
        tools = msg_tools(m) if show_tools else []
        if not text and not tools:
            continue
        block_lines = [f"[{who(m)}]"]
        for t in tools:
            block_lines.append(f"  · tool {t['name']} [{t['status']}]")
        if text:
            block_lines.append(text)
        block = "\n".join(block_lines)
        if used + len(block) > budget and chunks:
            break
        if len(block) > budget:
            block = "…" + block[-(budget - 1):]
        chunks.append(block)
        used += len(block) + 2
        if used >= budget:
            break
    chunks.reverse()
    return chunks, len(msgs)


# ----------------------------------------------------------------------------- Workflowy MCP


def _workflowy_endpoint(config_path: str | Path | None = None) -> tuple[str, str]:
    """Read the one declared Workflowy MCP endpoint (url, bearer_token) from workflowy_endpoint.py."""
    import workflowy_endpoint

    return workflowy_endpoint.endpoint(config_path)


def _result_text(res: Any) -> str:
    """Flatten an MCP CallToolResult to text (tools here return text or JSON)."""
    data = getattr(res, "data", None)
    if isinstance(data, (dict, list)):
        return json.dumps(data)
    parts = []
    for c in getattr(res, "content", []) or []:
        t = getattr(c, "text", None)
        if t:
            parts.append(t)
    if parts:
        return "\n".join(parts)
    return str(data) if data is not None else ""


def _is_forbidden_parameter(txt: str) -> bool:
    """True when a tool-result text is the registry's forbidden_parameter envelope.

    The read-guard opt-out (``max_lines: 0``) trips this on a daemon that
    predates the parameter; callers retry the read without it.
    """
    try:
        j = json.loads(txt)
    except (TypeError, ValueError):
        return False
    err = j.get("error") if isinstance(j, dict) else None
    return isinstance(err, dict) and err.get("code") == "forbidden_parameter"


# Per-event limit for the SDK clients' SSE replies; httpx2's own default is 1 MiB.
SSE_EVENT_LIMIT = 16 * 1024 * 1024


# @beacon[
#   id=oc-view@_lift_sse_limit,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Rebinds the SDK transport's EventSource (no venv edit): replies up to SSE_EVENT_LIMIT read, and one past it becomes a reply_too_large JSON-RPC error that call_with_recovery raises at once, instead of the SDK's lost reply that retried forever.,
# ]
def _lift_sse_limit() -> None:
    """Give the SDK's Streamable-HTTP reply parser SSE_EVENT_LIMIT and a definite over-limit error.

    mcp.client.streamable_http parses each POST reply with httpx2.EventSource(response) at the 1 MiB default and
    reports an event past it as "SSE stream ended without a response", a lost reply to call_with_recovery. Both SDK
    adapters (FastMCP's and the lightweight one) use that module, so rebinding its EventSource covers both. An SDK
    without this seam keeps its parser; call_with_recovery's stream-ended cap still stops the retries.
    """
    try:
        import importlib
        import httpx2
        transport = importlib.import_module("mcp.client.streamable_http")
    except ImportError:
        return
    if getattr(transport, "EventSource", None) is not httpx2.EventSource:
        return  # already lifted, or an SDK without this seam

    class EventSource(httpx2.EventSource):
        def __init__(self, response, max_event_size=None):
            super().__init__(response, max_event_size=max_event_size or SSE_EVENT_LIMIT)

        async def __aiter__(self):
            # httpx2._sse raises SSEError in exactly two places: _check_content_type() before
            # streaming and _SSEEventDecoder._check_size() when an event exceeds _max_event_size.
            # Run the content-type check outside the catch so only an over-limit SSEError converts.
            if hasattr(self, "_check_content_type"):
                self._check_content_type()
            try:
                async for event in super().__aiter__():
                    yield event
            except httpx2.SSEError:
                if self._max_event_size is None:
                    raise
                # The SDK gives a reply its request's id, so this ends the call as an MCP error, not a lost reply.
                message = reply_too_large_message(self._max_event_size)
                failure = {"code": -32603, "message": message, "data": {"code": REPLY_TOO_LARGE, "message": message}}
                yield httpx2.ServerSentEvent(data=json.dumps({"jsonrpc": "2.0", "id": 0, "error": failure}))

    transport.EventSource = EventSource


# @beacon[
#   id=auto-beacon@Workflowy-f9wv,
#   role=Workflowy,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared SDK Workflowy client reading the single declared endpoint via workflowy_endpoint.endpoint(config_path) with invocation recovery, 16 MiB SSE limit, and zero caller-imposed pass deadlines or environment/glob fallbacks.,
# ]
class Workflowy:
    def __init__(self, lightweight: bool = False, *, config_path: str | Path | None = None) -> None:
        self._config_path = config_path
        self._endpoint_url: str | None = None
        self._auth_headers: dict[str, str] = {}
        self._lightweight = lightweight
        self._client = None
        self._session_task = None
        self._invocation_capable = False
        self._call_lock = asyncio.Lock()
        self._reconnect_lock = asyncio.Lock()
        self._session_generation = 0
        self.calls = 0

    async def __aenter__(self) -> "Workflowy":
        await connect_with_retry(self._open_once, client=self)
        return self

    async def _open_once(self) -> None:
        # Resolve the single declared endpoint lazily at connection time.
        url, tok = _workflowy_endpoint(self._config_path)
        self._endpoint_url = url
        self._auth_headers = {"Authorization": f"Bearer {tok}"}
        _lift_sse_limit()
        if not self._lightweight:
            import inspect
            from fastmcp import Client
            handshake = {"mode": "legacy"} if "mode" in inspect.signature(Client).parameters else {}
            self._client = Client(url, auth=tok, **handshake)
            try:
                await self._client.__aenter__()
                self._invocation_capable = capable(self._client.initialize_result)
                self._session_generation += 1
            except BaseException:
                await self._close_session()
                raise
            return
        try:
            from contextlib import AsyncExitStack
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
            from mcp.shared._httpx_utils import create_mcp_http_client
        except ImportError:
            self._lightweight = False
            await self._open_once()
            return

        ready = asyncio.get_running_loop().create_future()
        self._session_stop = asyncio.Event()

        async def runner():
            try:
                async with AsyncExitStack() as stack:
                    http = await stack.enter_async_context(create_mcp_http_client(headers=self._auth_headers))
                    streams = await stack.enter_async_context(streamable_http_client(url, http_client=http))
                    self._client = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
                    self._invocation_capable = capable(await self._client.initialize())
                    ready.set_result(None)
                    await self._session_stop.wait()
            except BaseException as error:
                if not ready.done():
                    ready.set_exception(error)
                raise

        self._session_task = asyncio.create_task(runner())
        try:
            await ready
            self._session_generation += 1
        except BaseException:
            await self._close_session()
            raise

    async def _close_session(self) -> None:
        try:
            if self._lightweight and self._session_task:
                self._session_stop.set()
                await self._session_task
            elif self._client:
                await self._client.__aexit__(None, None, None)
        finally:
            self._client, self._session_task = None, None
            self._invocation_capable = False

    async def _wait_connected(self):
        async with self._reconnect_lock:
            pass

    async def _reopen(self, generation=None, *, until=None) -> None:
        async with self._reconnect_lock:
            if generation is not None and generation != self._session_generation:
                return
            await self._close_session()
            await connect_with_retry(self._open_once, client=self, until=until)

    async def __aexit__(self, *exc: Any) -> None:
        await self._close_session()

    async def _send_tool(self, family, arguments):
        client, session_task = self._client, self._session_task
        if not self._lightweight:
            return await client.call_tool_mcp(family, arguments)
        call = asyncio.create_task(client.call_tool(family, arguments))
        winner = asyncio.get_running_loop().create_future()

        def _done_call(_fut: asyncio.Future) -> None:
            if not winner.done():
                winner.set_result("call")

        def _done_session(_fut: asyncio.Future) -> None:
            if not winner.done():
                winner.set_result("session")

        call.add_done_callback(_done_call)
        session_task.add_done_callback(_done_session)
        try:
            first = await winner
            if first == "call":
                return call.result()
            error = session_task.exception()
            if error:
                raise error
            raise TransportFailure("Workflowy SDK session closed before its reply")
        finally:
            session_task.remove_done_callback(_done_session)
            if not call.done():
                call.cancel()
            await asyncio.gather(call, return_exceptions=True)


# @beacon[
#   id=oc-view@WorkflowyHTTP,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Stdlib Streamable-HTTP Workflowy MCP client wired onto workflowy_endpoint.endpoint(config_path) with serialized JSON/SSE framing, invocation recovery, and zero caller-imposed deadlines or env fallbacks.,
# ]
class WorkflowyHTTP(Workflowy):
    """Stdlib Streamable-HTTP MCP client avoiding FastMCP import overhead on short CLI calls."""

    def __init__(self, *, config_path: str | Path | None = None) -> None:
        super().__init__(lightweight=True, config_path=config_path)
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

        url_str, tok = _workflowy_endpoint(self._config_path)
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
            result = await self._rpc(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "oc-view", "version": "1"},
                },
            )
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

    def _post(self, body: dict[str, Any]) -> dict[str, Any] | None:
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

    async def _rpc(self, method: str, params: dict[str, Any], notification: bool = False) -> Any:
        async def send():
            async with self._lock:
                body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
                if not notification:
                    self._request_id += 1
                    body["id"] = self._request_id
                return await asyncio.to_thread(self._post, body)

        task = asyncio.create_task(send())
        self._pending.add(task)

        def done(future: asyncio.Future) -> None:
            self._pending.discard(future)
            if not future.cancelled():
                future.exception()

        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _send_tool(self, family, arguments):
        return await self._rpc("tools/call", {"name": family, "arguments": arguments})

    async def call(self, family: str, verb: str, params: dict | None = None, *, invocation_id=None) -> str:
        async with self._call_lock:
            return await super().call(family, verb, params, invocation_id=invocation_id)

    async def __aexit__(self, *exc: Any) -> None:
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

        def close() -> None:
            if self._http is None:
                return
            try:
                if "Mcp-Session-Id" in self._headers:
                    self._http.request("DELETE", self._path, headers=self._headers)
                    self._http.getresponse().read()
            except OSError:
                pass
            finally:
                self._http.close()

        await asyncio.to_thread(close)

    async def call(self, family: str, verb: str, params: dict | None = None, *, invocation_id=None) -> str:
        self.calls += 1
        return result_text(await call_with_recovery(self, family, verb, params, invocation_id=invocation_id))

    async def read_note_text(self, handle: str) -> str:
        """One exact whole-note node.read.

        Passes the server's read-guard opt-out (``max_lines: 0``, the guarded
        read's whole-note escape) so the note comes back byte-exact even when
        the daemon clamps long notes; on a daemon that predates the flag the
        opt-out is rejected with ``forbidden_parameter`` and the read is
        retried without it, so this is safe on both sides of the rollout.
        """
        plain: dict = {"node_handle": handle}
        txt = await self.call("node", "read", {**plain, "max_lines": 0})
        if _is_forbidden_parameter(txt):
            txt = await self.call("node", "read", plain)
        return txt

    async def read_note(self, handle: str) -> tuple[str, str]:
        """(name_line, note_body), with only recognized leading daemon banners removed."""
        from workflowy_invocation import WorkflowyToolError, tool_error
        from workflowy_read import split_node_read

        txt = await self.read_note_text(handle)
        try:
            j = json.loads(txt)
            if isinstance(j, dict) and j.get("error"):
                raise WorkflowyToolError(json.dumps(j["error"])[:300], error=tool_error(j))
        except json.JSONDecodeError:
            pass
        _, first, rest = split_node_read(txt)
        return first, rest

    async def children(self, handle: str) -> list[dict]:
        """Direct children as [{uuid,name}], whether the node is a Dock or a plain node."""
        txt = await self.call("anchor", "dock.peek", {"dock_handle": handle, "detail": "full"})
        try:
            j = json.loads(txt)
        except json.JSONDecodeError:
            j = {}
        if isinstance(j, dict) and j.get("success") and "rows" in j:
            return [{"uuid": r.get("uuid"), "name": r.get("name", "")} for r in j["rows"]]
        # not a Dock: fall back to a headings-only glimpse and parse "## [uuid] name" lines
        txt = await self.call(
            "glimpse", "run",
            {"root_handle": handle, "headings_only": True, "descend_policy": "stop_at_child_anchors"},
        )
        rows = []
        for line in txt.splitlines():
            # Heading ids are SHORT by default ([ap:0M6VP8]): 8-hex, lengthened
            # just enough to be unique; full_uuids renders print the full 36.
            # Accept 8-36 hex (never 8-only literals), pass back as a handle.
            m = re.match(r"^##\s+\[([0-9a-f-]{8,36})\]\s+(.*)$", line)
            if m:
                rows.append({"uuid": m.group(1), "name": m.group(2)})
        return rows


def extract_yaml_block_status(note: str, key: str) -> tuple[str, dict | None]:
    """Find a fenced ```yaml block (or bare block) containing ``key:`` and parse it.

    Returns ``('ok', parsed_dict)``, ``('unparseable', None)`` when a block declares ``key:`` but cannot be parsed
    as a mapping containing ``key``, or ``('absent', None)`` when the note carries no such block.
    """
    import yaml

    text = note or ""
    key_rx = re.compile(rf"^\s*{re.escape(key)}\s*:", flags=re.M)
    fences = re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", text, flags=re.S)
    candidates = [f for f in fences if key_rx.search(f)]
    saw_key = bool(candidates)
    if not candidates:
        # bare: take from the key line to the end of the contiguous indented block
        m = re.search(rf"^{re.escape(key)}\s*:\s*\n((?:[ \t]+.*\n?)+)", text, flags=re.M)
        if m:
            candidates = [key + ":\n" + m.group(1)]
            saw_key = True
        elif key_rx.search(text):
            saw_key = True
    for c in candidates:
        try:
            d = yaml.safe_load(c)
            if isinstance(d, dict) and key in d:
                return "ok", d
        except Exception:  # noqa: BLE001
            continue
    return ("unparseable", None) if saw_key else ("absent", None)


def extract_yaml_block(note: str, key: str) -> dict | None:
    """Find a fenced ```yaml block (or bare block) containing `key:` and parse it."""
    _status, parsed = extract_yaml_block_status(note, key)
    return parsed


def summarize_state(note: str, width: int = 160) -> list[str]:
    """Compact ConductorState header lines from whatever YAML/Markdown is in the note."""
    lines: list[str] = []
    for k in ("version", "stage", "pending_halt", "next_step", "last_decision", "cost_so_far", "stage_configuration"):
        m = re.search(rf"^\s*{k}\s*:\s*(.+?)\s*$", note, flags=re.M)
        if m:
            bare = m.group(1).split("#", 1)[0].strip().strip('"')
            if bare not in ("", "null", "~", "[]"):
                lines.append(f"{k}: {m.group(1)[:width]}")
    inflight = re.search(r"^\s*in_flight\s*:\s*\n((?:[ \t]+.*\n?)+)", note, flags=re.M)
    if inflight:
        items = [l.strip() for l in inflight.group(1).splitlines() if l.strip()]
        if items and items != ["[]"]:
            lines.append(f"in_flight ({len(items)} lines): " + " | ".join(i[:80] for i in items[:4]))
    if re.search(r"^\s*in_flight\s*:\s*\[\]\s*$", note, flags=re.M):
        lines.append("in_flight: []")
    if re.search(r"^\s*handoff\s*:\s*(?!null)\S", note, flags=re.M) or re.search(r"^\s*handoff\s*:\s*\n\s+\S", note, flags=re.M):
        rs = re.search(r"^\s*resume_sentence\s*:\s*(.+?)\s*$", note, flags=re.M)
        lines.append("handoff: PRESENT" + (f" → {rs.group(1)[:140]}" if rs else ""))
    return lines


# ----------------------------------------------------------------------------- program records (--records)

RECORDS_LIMIT = 32
RECORDS_BRIEFS = 3
RECORDS_UNKNOWN = "records: unknown"
PROGRAM_HEADER_RE = re.compile(r"^(?:Program|Group) (\S+) · ")


def _record_handle(value) -> str:
    """One handle normalized to house style ([ap:XXXXXX], else UUID first 8 hex), or '' when absent."""
    if isinstance(value, dict):
        value = value.get("handle")
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
        value = value[0]
    if not isinstance(value, str):
        return ""
    text = value.strip()
    ap = AP_RE.search(text)
    if ap:
        return f"[ap:{ap.group(1).upper()}]"
    bare = re.fullmatch(r"ap:([A-Za-z0-9]+)", text, re.I)
    if bare:
        return f"[ap:{bare.group(1).upper()}]"
    uuid = re.match(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", text, re.I)
    return uuid.group(0)[:8] if uuid else ""


def _record_number(row) -> int:
    try:
        return int(row.get("number"))
    except (TypeError, ValueError, AttributeError):
        return -1


def _record_briefs(row) -> list[str]:
    """The Brief handles a row names: a list, one string, or nothing."""
    raw = row.get("briefs") if isinstance(row, dict) else None
    values = [raw] if isinstance(raw, str) else (raw if isinstance(raw, list) else [])
    return [handle for handle in (_record_handle(v) for v in values) if handle]


def registry_pointer(interface) -> str:
    """Retired archive pointer symbol kept returning '' for story readers."""
    return ""


def _room_error_code(answer: Any) -> str | None:
    if not isinstance(answer, dict):
        return None
    err = answer.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        return str(code) if code else None
    return None


def _require_room_ok(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise RuntimeError(f"{verb} failed: {err}")
    return answer


# @beacon[
#   id=oc-view@program_records,
#   slice_labels=opc-basic,opc-addressing,opc-boom,
#   kind=ast,
#   comment=Build one program's --records pointer line strictly from Room (Room.program skyview/brief/kind/lifecycle/shows, Room.seat, Room.reports), ignoring root-note YAML blocks and failing visibly on Room errors.,
# ]
def program_records(
    note: str | dict[str, Any] | None = None,
    *,
    program: str | None = None,
    program_data: dict[str, Any] | None = None,
    seat: dict[str, Any] | None = None,
    reports: list[dict[str, Any]] | None = None,
    room: Any = None,
) -> str:
    """Build the records pointer line strictly from Room facts (zero YAML scraping).

    `SkyView` and `Brief` come from `Room.program(P).skyview` and `.brief` (`not recorded` when null).
    Any string `note` argument is ignored.
    """
    data = program_data if isinstance(program_data, dict) else (note if isinstance(note, dict) else None)
    seat_data = seat if isinstance(seat, dict) else None
    report_rows = reports if isinstance(reports, list) else None

    if data is None:
        if not program:
            return "records: not recorded"
        from engine.room import Room

        owned = room is None
        active_room = Room.open() if owned else room
        try:
            p_ans = active_room.program(program, live=False)
            if _room_error_code(p_ans) in ("not_found", "invalid_argument"):
                return "records: not recorded"
            _require_room_ok(p_ans, f"Room.program({program})")
            data = p_ans.get("data") if isinstance(p_ans.get("data"), dict) else {}
            if seat_data is None:
                s_ans = _require_room_ok(active_room.seat(f"program:{program}"), f"Room.seat(program:{program})")
                seat_data = s_ans.get("data") if isinstance(s_ans.get("data"), dict) else {}
            if report_rows is None:
                r_ans = _require_room_ok(
                    active_room.reports(program=program, limit=5),
                    f"Room.reports({program})",
                )
                report_rows = list(r_ans.get("items") or [])
        finally:
            if owned:
                active_room.store.close()

    skyview = _record_handle(data.get("skyview")) or "not recorded"
    brief_ptr = _record_handle(data.get("brief")) or "not recorded"
    kind = str(data.get("kind") or "").strip() or "not recorded"
    lifecycle = str(data.get("lifecycle") or "").strip() or "not recorded"
    shows = str(data.get("shows") or "").strip() or "not known"
    parts = [
        f"SkyView {skyview}",
        f"Brief {brief_ptr}",
        f"kind {kind}",
        f"lifecycle {lifecycle}",
        f"shows {shows}",
    ]
    notes_ap = _record_handle(data.get("notes_ap"))
    if notes_ap:
        parts.append(f"notes {notes_ap}")
    ledger_ap = _record_handle(data.get("ledger"))
    if ledger_ap:
        parts.append(f"ledger {ledger_ap}")
    holder = (seat_data or {}).get("holder") or data.get("lead")
    if isinstance(holder, str) and holder.strip():
        parts.append(f"lead {holder.strip()}")
    latest_report = next(
        (str(r.get("report_ap")) for r in (report_rows or ()) if isinstance(r, dict) and r.get("report_ap")),
        None,
    )
    if latest_report:
        parts.append(f"report {latest_report}")
    return "records: " + " · ".join(parts)


def record_handles(handles) -> list[str]:
    """Distinct program roots in first-seen order: AP-IDs uppercased, UUIDs lowercase."""
    from oc_running import program_handle

    out: list[str] = []
    for handle in handles or []:
        if not isinstance(handle, str) or not handle.strip():
            continue
        key = program_handle(handle) or handle.strip()
        if key not in out:
            out.append(key)
    return out


def record_for(records: dict[str, str], handle: str) -> str:
    """The records line this run holds for one program handle ('' when it holds none)."""
    return records.get(record_handles([handle])[0], "") if handle else ""


# @beacon[
#   id=oc-view@all_room_tenures,
#   slice_labels=opc-basic,opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Project one program's Conductor/lead history strictly from Room (Room.program, Room.seat, Room.reports, Room.open_sessions, PK Room.session), oldest seat number first, failing visibly on any Room error.,
# ]
def _all_room_tenures(program: str, *, room: Any = None) -> list[dict]:
    """Conductor/lead rows for one program from Room.seat, Room.reports, and Room.open_sessions."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        p_ans = active_room.program(program, live=False)
        pdata: dict[str, Any] = {}
        if _room_error_code(p_ans) not in ("not_found", "invalid_argument"):
            _require_room_ok(p_ans, f"Room.program({program})")
            pdata = p_ans.get("data") if isinstance(p_ans.get("data"), dict) else {}
        s_ans = _require_room_ok(active_room.seat(f"program:{program}"), f"Room.seat(program:{program})")
        seat_data = s_ans.get("data") if isinstance(s_ans.get("data"), dict) else {}
        r_ans = _require_room_ok(active_room.reports(program=program, limit=200), f"Room.reports({program})")
        report_items = [r for r in (r_ans.get("items") or ()) if isinstance(r, dict)]
        o_ans = _require_room_ok(active_room.open_sessions(program=program), f"Room.open_sessions({program})")
        open_items = [s for s in (o_ans.get("items") or ()) if isinstance(s, dict)]

        by_key: dict[tuple[int, str], dict[str, Any]] = {}
        by_sid: dict[str, dict[str, Any]] = {}

        def _add_row(
            *,
            number: int,
            session: str | None,
            report: str | None = None,
            state: str = "stopped",
            engine: str | None = None,
            model: str | None = None,
            briefs: list[str] | None = None,
        ) -> dict[str, Any]:
            if session and session in by_sid:
                row = by_sid[session]
                if number and not row.get("number"):
                    row["number"] = number
                if report and not row.get("report"):
                    row["report"] = report
                if briefs:
                    row["briefs"] = list(dict.fromkeys([*(row.get("briefs") or []), *briefs]))
                if state == "running":
                    row["state"] = "running"
                return row
            key = (number, session or report or "")
            row = {
                "number": number,
                "session": session,
                "session_id": session,
                "report": report,
                "briefs": list(briefs or []),
                "authority": None,
                "entry_action": None,
                "human_present": None,
                "state": state,
                "execution": ({"engine": engine, "id": session, "model": model} if session else None),
            }
            by_key[key] = row
            if session:
                by_sid[session] = row
            return row

        for item in open_items:
            if item.get("role") != "conductor" and item.get("seat") != f"program:{program}":
                continue
            sid = item.get("id")
            if not isinstance(sid, str) or not sid:
                continue
            num = item.get("seat_number") if isinstance(item.get("seat_number"), int) else 0
            shows = str(item.get("shows") or "not known")
            _add_row(
                number=num,
                session=sid,
                state="running" if shows == "running" else shows,
                engine=item.get("engine"),
                model=item.get("model"),
            )

        holder = seat_data.get("holder")
        if seat_data.get("status") == "held" and isinstance(holder, str) and holder:
            h_num = seat_data.get("seat_number") if isinstance(seat_data.get("seat_number"), int) else 0
            h_engine = seat_data.get("engine")
            h_model = None
            h_state = "running"
            if holder not in by_sid:
                pk = active_room.session(holder, live=False)
                if _room_error_code(pk) != "not_found":
                    _require_room_ok(pk, f"Room.session({holder})")
                    pk_data = pk.get("data") if isinstance(pk.get("data"), dict) else {}
                    h_engine = pk_data.get("engine") or h_engine
                    h_model = pk_data.get("model")
                    h_state = str(pk_data.get("shows") or "running")
            _add_row(number=h_num, session=holder, state=h_state, engine=h_engine, model=h_model)

        for rep in report_items:
            rep_ap = rep.get("report_ap") if isinstance(rep.get("report_ap"), str) else None
            rep_sid = rep.get("session_id") or rep.get("writer_session_id")
            rep_sid = rep_sid if isinstance(rep_sid, str) and rep_sid else None
            raw_num = rep.get("seat_number") if isinstance(rep.get("seat_number"), int) else rep.get("conductor_n")
            rep_num = raw_num if isinstance(raw_num, int) else 0
            _add_row(
                number=rep_num,
                session=rep_sid,
                report=rep_ap,
                state=str(rep.get("state") or "landed"),
            )

        ordered = sorted(by_key.values(), key=lambda row: (int(row.get("number") or 0), str(row.get("session") or "")))
        prog_brief = _record_handle(pdata.get("brief"))
        if prog_brief:
            if ordered:
                ordered[-1]["briefs"] = list(dict.fromkeys([*(ordered[-1].get("briefs") or []), prog_brief]))
            else:
                ordered.append({
                    "number": 0,
                    "session": None,
                    "session_id": None,
                    "report": None,
                    "briefs": [prog_brief],
                    "authority": None,
                    "entry_action": None,
                    "human_present": None,
                    "state": "not recorded",
                    "execution": None,
                })
        return ordered
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-view@read_program_records,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read --records pointer lines for requested program roots strictly from Room (Room.program, Room.seat, Room.reports) with zero Workflowy YAML scraping, zero subprocess/wall-clock deadlines, and zero error swallows.,
# ]
async def read_program_records(handles, *, room: Any = None) -> tuple[dict[str, str], list[str]]:
    """{root: records line} strictly from Room (`Room.program`, `Room.seat`, `Room.reports`), failing visibly."""
    wanted = record_handles(handles)[:RECORDS_LIMIT]
    if not wanted:
        return {}, []
    from engine.room import Room

    def _collect() -> dict[str, str]:
        owned = room is None
        active_room = Room.open() if owned else room
        try:
            return {handle: program_records(program=handle, room=active_room) for handle in wanted}
        finally:
            if owned:
                active_room.store.close()

    result = await asyncio.to_thread(_collect)
    return result, []


# @beacon[
#   id=oc-view@read_program_records_bounded,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Cap --records handles at RECORDS_LIMIT and delegate directly to read_program_records over Room with zero subprocess wrapper, zero wall-clock deadline, and zero silent swallows.,
# ]
async def read_program_records_bounded(handles, *, room: Any = None) -> tuple[dict[str, str], list[str]]:
    """Read Room records pointer lines for up to RECORDS_LIMIT distinct handles, failing visibly on Room error."""
    wanted = record_handles(handles)
    notes: list[str] = []
    if len(wanted) > RECORDS_LIMIT:
        notes.append(f"records read for the first {RECORDS_LIMIT} of {len(wanted)} program roots (--records cap)")
        wanted = wanted[:RECORDS_LIMIT]
    if not wanted:
        return {}, notes
    found, extra = await read_program_records(wanted, room=room)
    notes.extend(extra)
    return found, list(dict.fromkeys(notes))


def insert_records(lines: list[str], records: dict[str, str]) -> list[str]:
    """`lines` with one indented records line under each program header that has one; all else unchanged."""
    out: list[str] = []
    for line in lines:
        out.append(line)
        header = PROGRAM_HEADER_RE.match(line)
        record = record_for(records, header.group(1)) if header else ""
        if record:
            out.append("  " + record)
    return out


# @beacon[
#   id=oc-view@run_running_records,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=--running --records: render running sessions via oc_running.run_running and insert one Room-backed records line under each program header.,
# ]
async def run_running_records(args: argparse.Namespace, *, room: Any = None) -> int:
    """--running --records: oc_running.run_running plus one Room-backed records line per program header."""
    from oc_running import brief, run_running

    verify_requested = bool(getattr(args, "verify_programs", False))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = await run_running(no_workflowy=args.no_workflowy, verify_programs=False, room=room)
    lines = buffer.getvalue().splitlines()
    handles = []
    for line in lines:
        header = PROGRAM_HEADER_RE.match(line)
        if header:
            handles.append(header.group(1))
    records, notes = await read_program_records_bounded(handles, room=room)
    if verify_requested:
        notes.insert(0, "--verify-programs not entered: --records reads program metadata from Room")
    lines = insert_records(lines, records)
    if notes:
        index = 1
        while index < len(lines) and (
            lines[index].startswith("note: ") or lines[index].endswith("their jobs remain eligible.")
        ):
            index += 1
        lines[index:index] = [f"note: {brief(note, 200)}" for note in notes]
    print("\n".join(lines))
    return code


_HEAD_RE = re.compile(r"^(#+)\s+\[([0-9a-f-]{8,36})\]\s+(.*)$")


def _clean_title(t: str, width: int = 110) -> str:
    """A heading's title without its trailing metrics and #tags, cropped."""
    t = re.split(r"\s+▸", t, maxsplit=1)[0]
    t = re.sub(r"(\s+#[^\s#]+)+\s*$", "", t).strip()
    return t if len(t) <= width else t[: width - 1] + "…"


def _handle_of(short: str, title: str) -> str:
    m = AP_RE.search(title)
    return f"[ap:{m.group(1)}]" if m and title.startswith("[ap:") else short


async def newest_tagged(wf: Workflowy, program: str, tag: str, n: int, want: str, exclude: str = "") -> list[str]:
    """The n newest-created nodes tagged `tag` under the program root, newest first, as pointer lines:
    handle · title  ← parent title (which says who wrote it: a DECISION is the conductor's, a RESULT a worker's).
    `want` filters the heading titles (e.g. 'For the human'); ancestors in the render are context only."""
    txt = await wf.call("lightning_rod", "render_tags", {
        "root_handle": program, "tags": [tag], "postfix_policy": "slice", "match_scope": "name",
        "descend_policy": "all", "headings_only": True, "recent": f"last {n}", "recent_by": "created",
        "sort_by": "created", "sort_direction": "desc",
    })
    out: list[str] = []
    stack: dict[int, str] = {}
    for line in txt.splitlines():
        m = _HEAD_RE.match(line)
        if not m:
            continue
        level, short, title = len(m.group(1)), m.group(2), m.group(3)
        stack[level] = title
        if want.lower() in title.lower() and not (exclude and exclude.lower() in title.lower()):
            parent = _clean_title(stack.get(level - 1, ""), 70) if level > 2 else ""   # level 1 is the program root itself
            bare = re.sub(r"^\[ap:[A-Z0-9]+\]\s*", "", title)
            out.append(f"{_handle_of(short, title)} · {_clean_title(bare)}" + (f"  ← {parent}" if parent else ""))
    return [html.unescape(o) for o in out]


def recent_lines(sid: str, n: int, width: int, purpose: bool = False) -> tuple[list[str], int]:
    """Recent text-message first lines, oldest first; optional first purpose line stays within n, never duplicated."""
    msgs = history(sid)
    out: list[str] = []
    for m in msgs:
        if msg_type(m) not in ("user", "assistant"):
            continue
        text = msg_text(m)
        first = next((l.strip() for l in text.splitlines() if l.strip()), "")
        if not first:
            continue
        tag = "user" if msg_type(m) == "user" else "asst"
        first = first if len(first) <= width else first[: width - 1] + "…"
        out.append(f"[{tag}] {first}")
    chosen = out[-n:] if n > 0 else []
    if purpose and n > 0 and out and out[0] not in chosen:
        chosen = [out[0], *chosen[-max(0, n - 1):]] if n > 1 else [out[0]]
    return chosen, len(msgs)


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=auto-beacon@load_program-f5h2,
#   role=load_program,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Read one program's state, kind, seat holder, reports, and declared Ledger handle strictly from Room (Room.program, Room.program_kind, Room.seat, Room.reports), failing visibly on Room/Workflowy errors with zero YAML/tag/seal-ledger discovery.,
# ]
async def load_program(
    wf: Workflowy | None,
    program: str,
    compact: bool = False,
    pointers: bool = True,
    *,
    room: Any = None,
) -> dict[str, Any]:
    """Read one program's Room state and optional Workflowy pointers without pushing the modal."""
    from engine.room import Room

    ap_match = AP_RE.search(program)
    info: dict[str, Any] = {
        "handle": program,
        "ap_core": (ap_match.group(1).upper() if ap_match else None),
        "root_name": "",
        "kind": "not recorded",
        "quick": False,
        "registry": [],
        "state_lines": [],
        "pointers": [],
        "error": "",
    }

    def _read_room() -> tuple[dict[str, Any], str | None, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        owned = room is None
        active_room = Room.open() if owned else room
        try:
            p_ans = active_room.program(program, live=False)
            if _room_error_code(p_ans) == "not_found":
                raise RuntimeError(f"program not recorded in Room: {program}")
            _require_room_ok(p_ans, f"Room.program({program})")
            pdata = p_ans.get("data") if isinstance(p_ans.get("data"), dict) else {}
            k_ans = active_room.program_kind(program)
            k_code = _room_error_code(k_ans)
            if k_code in ("not_recorded", "no_program"):
                kind_val = None
            else:
                _require_room_ok(k_ans, f"Room.program_kind({program})")
                kdata = k_ans.get("data")
                kind_val = kdata.get("kind") if isinstance(kdata, dict) else (kdata if isinstance(kdata, str) else None)
            s_ans = _require_room_ok(active_room.seat(f"program:{program}"), f"Room.seat(program:{program})")
            seat_data = s_ans.get("data") if isinstance(s_ans.get("data"), dict) else {}
            r_ans = _require_room_ok(active_room.reports(program=program, limit=20), f"Room.reports({program})")
            report_rows = [r for r in (r_ans.get("items") or ()) if isinstance(r, dict)]
            tenures = _all_room_tenures(program, room=active_room)
            return pdata, kind_val, seat_data, report_rows, tenures
        finally:
            if owned:
                active_room.store.close()

    pdata, kind_val, seat_data, report_rows, tenures = await asyncio.to_thread(_read_room)
    info["root_name"] = str(pdata.get("title") or "")
    info["kind"] = kind_val or "not recorded"
    info["quick"] = kind_val == "quick"
    info["registry"] = tenures
    info["program_data"] = pdata

    lifecycle = str(pdata.get("lifecycle") or "not recorded")
    shows = str(pdata.get("shows") or "not known")
    info["state_lines"].append(
        f"program: kind={info['kind']} · lifecycle={lifecycle} · shows={shows}"
    )
    info["state_lines"].append(
        program_records(program_data=pdata, seat=seat_data, reports=report_rows)
    )
    if pdata.get("sealed_at"):
        info["state_lines"].append(
            f"sealed: at={pdata['sealed_at']} · by={pdata.get('sealed_by') or 'not recorded'}"
        )
    if pdata.get("paused_until"):
        info["state_lines"].append(
            f"paused: until={pdata['paused_until']} · why={pdata.get('pause_why') or 'not recorded'}"
        )
    if pdata.get("stance"):
        note_s = f" ({pdata['stance_note']})" if pdata.get("stance_note") else ""
        info["state_lines"].append(f"stance: {pdata['stance']}{note_s}")
    if seat_data.get("status") == "held" and seat_data.get("holder"):
        seat_num = seat_data.get("seat_number")
        num_s = f" (-{seat_num:03d})" if isinstance(seat_num, int) else ""
        info["state_lines"].append(
            f"seat program:{program}: holder={seat_data['holder']}{num_s} · "
            f"engine={seat_data.get('engine') or 'not recorded'}"
        )
    else:
        info["state_lines"].append(f"seat program:{program}: no_holder")
    if report_rows:
        top = report_rows[0]
        info["state_lines"].append(
            f"latest report: {top.get('report_ap') or 'not recorded'} (state={top.get('state') or 'not recorded'})"
        )

    if compact:
        led_handle = _record_handle(pdata.get("ledger"))
        if led_handle and wf is not None:
            read_name, led_note = await wf.read_note(led_handle)
            total, held, need = ledger_counts(led_note)
            shown = _handle_of(led_handle[:8], read_name or led_handle)
            info["pointers"].append(f"Ledger {shown}: {total} items, {held} held, {need} need a fate")
        elif not led_handle:
            info["pointers"].append(
                f"Ledger: not recorded (declare with oc.sh room program-meta set {program} --ledger [ap:L])"
            )
    if compact and pointers and wf is not None:
        for tag, want, excl, n, label in (
            ("prog-report", "Conductor Report", "For the human", 1, "newest Conductor Report"),
            ("prog-human", "For the human", "", 6, "newest 'For the human' accounts (newest first)"),
        ):
            rows = await newest_tagged(wf, program, tag, n, want, excl)
            info["pointers"].append(f"{label}:" + ("" if rows else " none"))
            info["pointers"].extend("  " + r for r in rows)
    return info


CHRONO = {"sort_by": "created", "sort_direction": "asc"}   # Dan, Manager-Session-035: the order the program ran


def _nav_lens(handle: str) -> dict:
    """The Navigator's human accounts under one program root: #prog-navigator ∩ #prog-human.

    Catches both forms: the Navigator's `🗣️ For the human` CHILD (pulled into the prog-navigator side by the
    socket's `--expand`, verified 2026-09-22 on the DECISION → 🗣️ child shape) and an older Navigator socket
    that carries both tags itself."""
    return {
        "kind": "merge", "operation": "intersection",
        "inputs": [
            {"kind": "tags", "root_handle": handle, "tags": ["prog-navigator"]},
            {"kind": "tags", "root_handle": handle, "tags": ["prog-human"]},
        ],
    }


def _human_lens(handle: str) -> dict:
    return {"kind": "tags", "root_handle": handle, "tags": ["prog-human"]}


async def _lens(wf: Workflowy, lens: dict, *, push: bool, tab: str | None, sort_by: str = "created") -> dict:
    """Render one lens oldest first; push=False probes headings only, without pushing."""
    params: dict[str, Any] = {"lens": lens, "as_markdown": False, **CHRONO, "sort_by": sort_by}
    if push:
        params.update({"push_to_modal": True, **({"target_tab": tab} if tab else {})})
    else:
        params["headings_only"] = True
    txt = await wf.call("slice_group", "render", params)
    try:
        j = json.loads(txt)
    except json.JSONDecodeError:
        return {"raw": txt}
    if isinstance(j, dict) and j.get("success") is False:
        raise RuntimeError(json.dumps(j.get("error") or j)[:300])
    return j if isinstance(j, dict) else {"raw": txt}


# @beacon[
#   id=auto-beacon@push_modal-sozh,
#   role=push_modal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Push the existing Navigator/human/tag slice oldest first (created by default, modified for oc_human), or the whole program in document order; an omitted tab uses the daemon default. Navigator fallback and multi-program unions share the same renderer; single-tag pushes report daemon failures.,
# ]
async def push_modal(wf: Workflowy, handles: list[str], tags: list[str], tab: str | None, mode: str = "navigator", *, sort_by: str = "created") -> str:
    """One modal push. navigator / human / tags render oldest first (created by default;
    oc_human requests modified to match PROGRAMS); `all` stays in document order.
    An omitted tab uses the daemon's connected/default tab; a supplied alias/id stays explicit.

    mode='navigator' (default): only the Navigator's human accounts ([ap:SO7YTU]; #prog-navigator ∩ #prog-human).
        Each program is probed first (headings-only, nothing pushed); a program with NO Navigator account yet
        falls back to all its human accounts, and the returned note says so — the modal is never empty.
    mode='human': the program's human view — every `🗣️ For the human` node (#prog-human,
        [ap:ZLKE2H] §Where it lives) rendered as a slice at the program root, so each account arrives
        with its full ancestry (unit → implementation → RESULT → 🗣️) as context.
    mode='all': a raw GLIMPSE of the whole program root — the root is an Anchor Dock, so allow_anchor_dock,
        and descend_policy='all' so nested local Docks (Working notes, Implementation, Audit) are entered.
    mode='tags': the tag-family slice (default family `prog`) — the pre-2026-09-21 view.
    """
    destination = f"tab '{tab}'" if tab else "connected/default tab"
    if mode == "navigator":
        with_nav: list[str] = []
        without: list[str] = []
        for h in handles:
            probe = await _lens(wf, _nav_lens(h), push=False, tab=tab, sort_by=sort_by)
            (without if probe.get("empty_selection") else with_nav).append(h)
        inputs = [_nav_lens(h) for h in with_nav] + [_human_lens(h) for h in without]
        lens = inputs[0] if len(inputs) == 1 else {"kind": "merge", "operation": "union", "inputs": inputs}
        await _lens(wf, lens, push=True, tab=tab, sort_by=sort_by)
        if not with_nav:
            who = handles[0] if len(handles) == 1 else f"any of {len(handles)} programs"
            return (f"modal ← ⚠️ NO NAVIGATOR ACCOUNT YET under {who} — showing EVERY human account instead "
                    f"(#prog-human, chronological) → {destination}")
        note = f"modal ← NAVIGATOR accounts under {', '.join(with_nav)} (chronological) → {destination}"
        if without:
            note += (f"\n        ⚠️ no Navigator account yet under {', '.join(without)} — "
                     f"its human accounts are shown instead")
        return note
    if mode == "human":
        tags = ["prog-human"]
    if mode == "all":
        if len(handles) == 1:
            await wf.call(
                "glimpse", "run",
                {
                    "root_handle": handles[0], "allow_anchor_dock": True, "descend_policy": "all",
                    "sort_by": "none", "push_to_modal": True, **({"target_tab": tab} if tab else {}),
                },
            )
            return f"modal ← EVERYTHING under {handles[0]} (raw GLIMPSE, Docks descended, document order) → {destination}"
        lens = {
            "kind": "merge",
            "operation": "union",
            "inputs": [{"kind": "subtree", "root_handle": h} for h in handles],
        }
        await wf.call(
            "slice_group", "render",
            {"lens": lens, "sort_by": "none", "push_to_modal": True, **({"target_tab": tab} if tab else {})},
        )
        shown = ", ".join(handles)
        return f"modal ← EVERYTHING under {len(handles)} programs (subtree union, document order) → {destination} [{shown}]"
    label = "HUMAN VIEW" if mode == "human" else "tags"
    if len(handles) == 1:
        reply = await wf.call(
            "lightning_rod", "render_tags",
            {
                "root_handle": handles[0], "tags": tags, "postfix_policy": "slice",
                **CHRONO, "sort_by": sort_by,
                "push_to_modal": True, **({"target_tab": tab} if tab else {}),
            },
        )
        try:
            result = json.loads(reply)
        except json.JSONDecodeError:
            result = {}
        if isinstance(result, dict) and (result.get("success") is False or result.get("error")):
            raise RuntimeError(json.dumps(result.get("error") or result))
        return f"modal ← {label} {tags} under {handles[0]} (chronological) → {destination}"
    lens = {
        "kind": "merge",
        "operation": "union",
        "inputs": [{"kind": "tags", "root_handle": h, "tags": tags} for h in handles],
    }
    await _lens(wf, lens, push=True, tab=tab, sort_by=sort_by)
    shown = ", ".join(handles)
    return f"modal ← {label} union {tags} under {len(handles)} programs (chronological) → {destination} [{shown}]"


def _fork_sockets_from_room_and_history(*, room: Any = None) -> set[str]:
    """Recorded manager_fork sockets from Room.open_sessions / Room.sessions_born (+ History labelled historical)."""
    from engine.room import Room
    from oc_running import program_handle

    sockets: set[str] = set()
    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = _require_room_ok(
            active_room.open_sessions(role="manager_fork"),
            "Room.open_sessions(role='manager_fork')",
        )
        for row in ans.get("items") or ():
            if isinstance(row, dict):
                sock = program_handle(row.get("socket"))
                if sock:
                    sockets.add(sock)
        if hasattr(active_room, "sessions_born"):
            now_s = time.time()
            cursor: str | None = None
            seen: set[str] = set()
            while True:
                page = _require_room_ok(
                    active_room.sessions_born(0.0, now_s + 60.0, limit=500, cursor=cursor),
                    "Room.sessions_born",
                )
                for row in page.get("items") or ():
                    if isinstance(row, dict) and row.get("role") == "manager_fork":
                        sock = program_handle(row.get("socket"))
                        if sock:
                            sockets.add(sock)
                if not page.get("has_more"):
                    break
                nxt = page.get("next_cursor")
                if not isinstance(nxt, str) or not nxt or nxt in seen:
                    break
                seen.add(nxt)
                cursor = nxt
    finally:
        if owned:
            active_room.store.close()

    # Historical manager_fork sockets from History archive (read visibly; never swallow errors).
    pane = Path(__file__).resolve().parents[1] / "transcription-pane"
    if str(pane) not in sys.path:
        sys.path.append(str(pane))
    import history_archive

    db_path = history_archive.DEFAULT_DB
    if db_path.exists():
        import sqlite3

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT socket FROM sessions WHERE role = 'manager_fork' AND socket IS NOT NULL"):
                sock = program_handle(row["socket"])
                if sock:
                    sockets.add(sock)
        finally:
            conn.close()
    return sockets


# @beacon[
#   id=oc-view@result_view_targets,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Classify named handles strictly from Room.program(handle) vs recorded manager_fork sockets in Room.open_sessions/Room.sessions_born (+ History), with zero sift disk caches or error swallows.,
# ]
async def result_view_targets(
    handles: list[str],
    *,
    no_workflowy: bool = False,
    room: Any = None,
) -> list[str]:
    """Handles matching a recorded manager_fork socket (and not a Room program), failing visibly on Room/History error."""
    del no_workflowy
    if not handles:
        return []
    from engine.room import Room
    from oc_running import program_handle

    def _classify() -> list[str]:
        owned = room is None
        active_room = Room.open() if owned else room
        try:
            non_programs: list[tuple[str, str]] = []
            for handle in handles:
                canon = program_handle(handle)
                if not canon:
                    continue
                ans = active_room.program(canon, live=False)
                code = _room_error_code(ans)
                if code in ("not_found", "invalid_argument"):
                    non_programs.append((handle, canon))
                else:
                    _require_room_ok(ans, f"Room.program({canon})")
            if not non_programs:
                return []
            fork_sockets = _fork_sockets_from_room_and_history(room=active_room)
            return [handle for handle, canon in non_programs if canon in fork_sockets]
        finally:
            if owned:
                active_room.store.close()

    return await asyncio.to_thread(_classify)


def _indent(text: str, prefix: str = "   ") -> list[str]:
    return [prefix + line if line.strip() else "" for line in str(text or "").splitlines()]


def last_words(sid: str | None, budget: int = 1500, *, room: Any = None) -> tuple[str | None, int | None]:
    """A fork's final assistant text and its timestamp via Room-routed history (never swallows read errors)."""
    if not sid:
        return None, None
    for message in reversed(history(sid, room=room)):
        if msg_type(message) == "assistant" and msg_text(message).strip():
            text = msg_text(message).strip()
            return (text if len(text) <= budget else text[:budget].rstrip() + " …"), msg_created(message) or None
    return None, None


# @beacon[
#   id=oc-view@run_result_pages,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render named manager_fork result pages from Workflowy, History dates, and Room-routed conversation history, surfacing every Workflowy/History/conversation read error visibly by name with zero silent swallows.,
# ]
async def run_result_pages(args: argparse.Namespace, handles: list[str], *, room: Any = None) -> int:
    """Print each named result page's view (or JSON) -> 0; 2 when no page reads."""
    from datetime import datetime
    from oc_view_cache import effective_hint
    from oc_view_find import EASTERN, human_text, page_facts, page_title, read_fork_dates
    from oc_view_now import activity_text

    views = []
    async with Workflowy(lightweight=True) as wf:
        for handle in handles:
            try:
                name, note = await wf.read_note(handle)
            except Exception as error:
                views.append({"handle": handle, "error": f"{type(error).__name__}: {str(error)[:200]}"})
                continue
            name = re.sub(r"^\[name:[^\]]*\]\s*", "", name)
            note = re.sub(r"^\s*\[note:[^\]\n]*\]\n", "", note.lstrip("\n"))
            _, kind, title, archived = page_title(name) or ("", "fork", _clean_title(name), "📦" in name)
            ap = re.match(r"\[ap:([A-Za-z0-9]{6})\]", name)
            view: dict[str, Any] = {
                "handle": f"[ap:{ap.group(1).upper()}]" if ap else handle,
                "kind": kind,
                "title": title,
                "archived": archived,
                **page_facts(note),
                "human": None,
                "humanError": None,
                "lastWords": None,
                "lastWordsAt": None,
                "lastWordsError": None,
            }
            if view["humanHandle"]:
                try:
                    view["human"] = human_text((await wf.read_note(view["humanHandle"]))[1])
                except Exception as error:
                    view["humanError"] = f"{type(error).__name__}: {str(error)[:200]}"
            views.append(view)
    dates = await asyncio.to_thread(read_fork_dates, [v.get("fork") for v in views])
    for view in views:
        if view.get("error"):
            continue
        fork = view.get("fork")
        if fork:
            try:
                words, at = last_words(fork, room=room)
                view["lastWords"], view["lastWordsAt"] = words, at
            except Exception as error:
                view["lastWordsError"] = f"{type(error).__name__}: {str(error)[:200]}"
    question = effective_hint(getattr(args, "hint", None)) is not None
    if getattr(args, "json", False):
        for view in views:
            view["first"], view["last"] = dates.get(view.get("fork") or "", (None, None))
        print(json.dumps({"resultPages": views}, ensure_ascii=False))
        return 0 if any("error" not in v for v in views) else 2
    lines = []
    for view in views:
        if view.get("error"):
            lines.append(f"{view['handle']} · unreadable: {view['error']}")
            continue
        fork, handle = view.get("fork"), view["handle"]
        first, last = dates.get(fork or "", (None, None))
        lines.append(f"{'🚜 Forklift' if view['kind'] == 'forklift' else '🍴 Fork'} result {handle} · {view['title']}")
        lines.append("   " + " · ".join(part for part in (
            f"fork {fork}" if fork else "fork id not recorded",
            f"Manager-Session-{view['ms']}" if view.get("ms") else None,
            activity_text(first, last, compact=True) if first or last else "dates not recorded (not in History)",
            "page 📦 archived" if view["archived"] else "page live") if part))
        if view.get("route"):
            lines.append(f"   ROUTE: {view['route']}")
        if not view.get("reported"):
            lines.append("   No report: the page holds only its stub, so the fork ended before writing one.")
        lines.append("   Programs:" + ("" if view["programs"] else " none listed (no report or before Programs block)"))
        lines += [f"   - {line}" for line in view["programs"]]
        if view.get("human"):
            lines.append(f"🗣️ For the human {view['humanHandle']}:")
            lines += _indent(view["human"])
        elif view.get("humanError"):
            lines.append(f"🗣️ For the human {view['humanHandle']}: unreadable ({view['humanError']})")
        else:
            lines.append("🗣️ For the human: none recorded")
        if view.get("lastWords"):
            at = view["lastWordsAt"]
            when = datetime.fromtimestamp(at / 1000, EASTERN).strftime("%Y-%m-%d %H:%M ET") if at else None
            lines.append(f"Its last words ({fork}" + (f", {when}" if when else "") + "):")
            lines += _indent(view["lastWords"])
        elif view.get("lastWordsError"):
            lines.append(f"Its last words ({fork}): unreadable ({view['lastWordsError']})")
        else:
            lines.append("Its last words: none recorded in conversation.")
        looks = [f"oc.sh human \"{handle}\""]
        if fork:
            looks.append(f"oc.sh ask {fork} (the fork still holds its context)")
        looks.append(f"node read \"{handle}\" for the whole report")
        lines.append("Look closer: " + " · ".join(looks))
        if question and fork:
            from published_source import stable_entry

            lines.append(
                f"A question about a fork's result goes to the fork itself, not the boom (it answers about "
                f"programs): bash {stable_entry('scripts/oc.sh', origin=__file__)} ask {fork} --max 540 "
                f"--when-idle 300 <<'EOF' … EOF"
            )
    print("\n".join(lines))
    return 0 if any("error" not in v for v in views) else 2


async def run(args: argparse.Namespace, *, room: Any = None) -> int:
    if getattr(args, "running", False):
        from oc_running import run_running

        if getattr(args, "json", False):
            from oc_running import run_running_json

            return await run_running_json(
                no_workflowy=args.no_workflowy,
                verify_programs=getattr(args, "verify_programs", False),
                room=room,
            )
        if not getattr(args, "records", False):
            return await run_running(
                no_workflowy=args.no_workflowy,
                verify_programs=getattr(args, "verify_programs", False),
                room=room,
            )
        return await run_running_records(args, room=room)
    from contextlib import AsyncExitStack

    async with AsyncExitStack() as stack:
        wf, error = None, ""
        if args.program and not args.no_workflowy:
            try:
                wf = await stack.enter_async_context(Workflowy(lightweight=True))
            except Exception as exc:
                error = f"Workflowy unavailable ({type(exc).__name__}: {str(exc)[:180]})"
        return await run_selected(args, wf, error, room=room)


def _session_activity_ms(session: dict[str, Any]) -> float:
    t = session.get("time") or {}
    for val in (t.get("updated"), t.get("created"), session.get("updated_at"), session.get("started_at")):
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val * 1000 if val < 1e11 else val)
    return 0.0


def _row_sid(row: dict[str, Any]) -> str | None:
    for key in ("session_id", "session", "holder", "id"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


class _RoomViewEntry:
    def __init__(self, key: tuple[str, str], label: str, members: list[dict[str, Any]],
                 conductors: list[dict[str, Any]], numbers: dict[str, int | None]):
        self.key = key
        self.label = label
        self.members = members
        self.conductors = conductors
        self.leads = conductors[:1] if conductors else members[:1]
        self.numbers = numbers
        self.updated = max((_session_activity_ms(s) for s in members), default=0.0)


class _RoomViewInventory:
    def __init__(self, sessions: list[dict[str, Any]], titles: dict[str, str]):
        from oc_running import program_handle

        self.by_id: dict[str, dict[str, Any]] = {s["id"]: s for s in sessions if isinstance(s, dict) and s.get("id")}
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for s in self.by_id.values():
            prog = program_handle(s.get("program"))
            if prog:
                grouped.setdefault(("program", prog), []).append(s)
            else:
                grouped.setdefault(("session", s["id"]), []).append(s)
        self.groups: dict[tuple[str, str], _RoomViewEntry] = {}
        self.keys: dict[str, tuple[str, str]] = {}
        for key, members in grouped.items():
            ordered = sorted(members, key=lambda s: (-_session_activity_ms(s), s["id"]))
            conductors = [s for s in ordered if str(s.get("role") or "").lower() == "conductor"]
            conductors.sort(key=lambda s: (s.get("number") if isinstance(s.get("number"), int) else 0, s["id"]))
            numbers = {
                s["id"]: (s.get("number") if isinstance(s.get("number"), int) else s.get("seat_number"))
                for s in conductors
            }
            kind, ident = key
            if kind == "program":
                t = titles.get(ident) or ""
                label = f"Program {ident}" + (f" · {t}" if t else "")
            else:
                label = f"Session {ident[:12]} · {ordered[0].get('title') or '(unlabelled)'}"
            entry = _RoomViewEntry(key, label, ordered, conductors, numbers)
            self.groups[key] = entry
            for s in ordered:
                self.keys[s["id"]] = key
        self.recent = sorted(self.groups.values(), key=lambda e: (-e.updated, e.key))
        self.job_recent = [
            e for e in self.recent
            if not (e.key[0] == "session" and all(str(s.get("role") or "").lower() == "manager" for s in e.members))
        ]

    def workers(self, entry: _RoomViewEntry, conductor_sid: str | None = None) -> list[dict[str, Any]]:
        conductor_ids = {c["id"] for c in entry.conductors}
        out = [s for s in entry.members if s["id"] not in conductor_ids]
        if conductor_sid is not None:
            return [s for s in out if (s.get("parent") or s.get("parentID")) == conductor_sid]
        return out


# @beacon[
#   id=oc-view@run_selected,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Room-only selector view for named programs, --title, --sid (resolved via Room.session/Room.session_by_prefix with zero prefix heuristics), and --recent N; renders via oc_running.render_lean_entry and oc_view_reports.program_reports.,
# ]
async def run_selected(args: argparse.Namespace, wf=None, workflowy_err="", *, room: Any = None) -> int:
    """Project selected programs/sessions strictly from Room (zero host stores, zero prefix routing)."""
    from engine.room import Room
    from oc_running import brief, live_children, program_handle, render_lean_entry, short_ids
    from oc_view_now import (
        activity_text,
        cap_line,
        display_status,
        first_activity,
        history_sources,
        window_inventory,
    )

    programs: list[str] = list(args.program or [])
    modal_note = ""
    program_infos: list[dict[str, Any]] = []

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        if programs:
            for handle in programs:
                if getattr(args, "detail", False) or args.full:
                    program_infos.append(await load_program(wf, handle, compact=not args.full, room=active_room))
                else:
                    program_infos.append(await load_program(wf, handle, compact=True, pointers=False, room=active_room))
            if wf is not None and not args.no_modal:
                ok_handles = [p["handle"] for p in program_infos if not p.get("error")]
                if ok_handles:
                    try:
                        modal_note = await push_modal(wf, ok_handles, args.tags or ["prog"], args.tab, args.modal)
                    except Exception as e:
                        modal_note = f"modal push FAILED ({type(e).__name__}: {str(e)[:200]})"
                else:
                    modal_note = "modal skipped: no program root readable"

        window = window_inventory(0.0, programs=programs, room=active_room)
        sessions = list(window.sessions)
        status = display_status(window)
        status_ok = not window.failed

        raw_sids = list(getattr(args, "sid", None) or [])
        explicit_sids: list[str] = []
        sid_failure_rc = 0
        by_id: dict[str, dict[str, Any]] = {s["id"]: s for s in sessions if isinstance(s, dict) and s.get("id")}
        from oc_view_now import _session_from_room

        for raw_sid in raw_sids:
            sid_text = str(raw_sid or "").strip()
            if not sid_text:
                continue
            exact = active_room.session(sid_text, live=False)
            code = _room_error_code(exact)
            if code is None and isinstance(exact.get("data"), dict):
                row = _session_from_room(exact["data"])
                by_id[row["id"]] = row
                if row.get("shows"):
                    status[row["id"]] = str(row["shows"])
                explicit_sids.append(row["id"])
                continue
            if code != "not_found":
                print(f"  (note: --sid {raw_sid}: Room.session failed: {exact.get('error')})")
                sid_failure_rc = max(sid_failure_rc, 2)
                continue
            pref = active_room.session_by_prefix(sid_text)
            p_code = _room_error_code(pref)
            if p_code is not None:
                print(f"  (note: --sid {raw_sid}: {pref.get('error')})")
                sid_failure_rc = max(sid_failure_rc, 1 if p_code in ("not_found", "ambiguous", "invalid_argument") else 2)
                continue
            pdata = pref.get("data")
            pitems = pref.get("items") or ([pdata] if isinstance(pdata, dict) else [])
            if len(pitems) == 1 and isinstance(pitems[0], dict) and pitems[0].get("id"):
                row = _session_from_room(pitems[0])
                by_id[row["id"]] = row
                if row.get("shows"):
                    status[row["id"]] = str(row["shows"])
                explicit_sids.append(row["id"])
            else:
                print(f"  (note: --sid {raw_sid}: no unique session match ({len(pitems)} candidates))")
                sid_failure_rc = max(sid_failure_rc, 1)

        sessions = list(by_id.values())
        titles: dict[str, str] = {}
        for info in program_infos:
            canon = program_handle(info.get("ap_core")) or program_handle(info["handle"]) or info["handle"]
            if info.get("root_name"):
                titles[canon] = info["root_name"]
        inventory = _RoomViewInventory(sessions, titles)
        history_map, _, _ = history_sources(room=active_room) if programs else ({}, {}, None)

        records: dict[str, str] = {}
        record_notes: list[str] = []
        if args.recent and getattr(args, "records", False):
            candidates = [e.key[1] for e in inventory.job_recent[:args.recent] if e.key[0] == "program"]
            records, record_notes = await read_program_records_bounded(candidates, room=active_room)

        def st_of(sid: str) -> str:
            return status.get(sid, "not known") if status_ok else "not known"

        kids_of: dict[str, list[dict]] = {}
        for s in sessions:
            p = s.get("parent") or s.get("parentID")
            if p:
                kids_of.setdefault(p, []).append(s)

        emitted_histories: set[str] = set()

        def emit_workers(workers, indent=""):
            if not workers:
                return

            def emit(text):
                print(indent + text)

            workers = sorted(workers, key=lambda w: (-_session_activity_ms(w), w["id"]))
            live = [w for w in workers if status_ok and st_of(w["id"]) not in ("idle", "gone", "not known")]
            emit(f"  workers/helpers: {len(workers)} total, {len(live) if status_ok else 'not known'} live")
            if args.workers == "all" or args.full:
                chosen = workers
            elif args.workers == "current":
                chosen = (live or workers)[:1]
            elif args.workers:
                try:
                    chosen = workers[:max(0, int(args.workers))]
                except ValueError:
                    chosen = workers[:6]
                    emit("    note: --workers expects current | all | N; showing up to 6")
            else:
                chosen = live + [w for w in workers if w not in live][:max(0, 6 - len(live))]
            for w in chosen:
                parent = w.get("parent") or w.get("parentID")
                emit(
                    f"    · {w['id']} · {st_of(w['id']):7} · {ago((w.get('time') or {}).get('updated')):>8} · "
                    f"{brief(w.get('role') or 'worker', 20)}/{brief(w.get('agent') or 'not recorded', 35)} · "
                    f"{brief(w.get('title'), 180)}"
                    + (f" ← {brief(parent, 36)}" if parent else "")
                    + (f" · {brief(phase_note(w), 80)}" if phase_note(w) else "")
                )
            if len(chosen) < len(workers):
                emit("    " + cap_line(len(workers) - len(chosen), flag="--workers all", noun="older workers"))

        def emit_session(sid: str, s: dict, why: str, n_lines: int | None = None, workers=None, purpose=False,
                         indent="", gap=True) -> None:
            def emit(text=""):
                for line in text.split("\n"):
                    print(indent + line if line else "")

            t = s.get("time") or {}
            st = st_of(sid)
            if workers is None:
                entry = inventory.groups.get(inventory.keys.get(sid))
                workers = inventory.workers(entry, sid) if entry else kids_of.get(sid, [])
            if gap:
                emit()
            emit(f"▶ {brief(s.get('title') or '(unlabelled)', 180)}")
            emit(
                f"  sid={sid}  engine={s.get('engine') or 'not recorded'}  status={st}  "
                f"updated={ago(t.get('updated'))}  created={ago(t.get('created'))}  [{why}]"
            )
            if phase_note(s):
                emit(f"  {brief(phase_note(s), 180)}")
            emit_workers(workers, indent)
            emit(THIN)
            if not args.full:
                try:
                    emitted_histories.add(sid)
                    lines, total = recent_lines(sid, args.lines if n_lines is None else n_lines, 220, purpose=purpose)
                    emit(
                        f"  first-line message summary: up to {len(lines)} messages (of {total}"
                        + ("; includes first purpose/ignition line" if purpose else "")
                        + f"; --full for the {args.bytes}-byte tail):"
                    )
                    for line in lines:
                        emit(f"    {line}")
                except Exception as e:
                    emit(f"  messages unavailable ({type(e).__name__}: {e})")
                return
            try:
                emitted_histories.add(sid)
                chunks, total = tail_text(sid, args.bytes, args.show_tools)
                emit(f"  tail: last ≤{args.bytes} bytes of text parts (of {total} messages)")
                emit()
                for c in chunks:
                    emit(c)
                    emit()
            except Exception as e:
                emit(f"  tail unavailable ({type(e).__name__}: {e})")

        def emit_registry(registry: list[dict]) -> None:
            if not registry:
                return
            ordered = sorted(registry, key=lambda r: int(r.get("number") or 0))
            if getattr(args, "all", False) or args.full:
                shown = ordered
            else:
                keep = max(3, getattr(args, "conductors", 3))
                tail_ids = {id(r) for r in ordered[-keep:]}
                shown = [
                    r for r in ordered
                    if id(r) in tail_ids
                    or str(r.get("state") or "").strip().lower() not in ("", "stopped", "closed", "done", "landed")
                ]
            omitted = len(ordered) - len(shown)
            print(f"registry ({len(ordered)} sessions):")
            if omitted:
                print("  " + cap_line(omitted, flag="--all", noun="earlier registry rows"))
            for row in shown:
                sid = _row_sid(row)
                live = "live" if sid and sid in by_id else ("closed/absent" if sid else "unbound")
                report = f" report={row['report']}" if row.get("report") else ""
                print(
                    f"  -{int(row.get('number', 0)):03d} state={row.get('state', 'not recorded')} "
                    f"sid={sid or 'null'} [{live}]{report}"
                )

        selected: dict[tuple[str, str], str] = {}
        info_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for info in program_infos:
            h = program_handle(info["handle"]) or info["handle"]
            info_by_key[("program", h)] = info
        for handle in programs:
            h = program_handle(handle) or handle
            selected[("program", h)] = "explicit program"
        for sub in args.title or []:
            for e in inventory.recent:
                if any(sub.lower() in (s.get("title") or "").lower() for s in e.members):
                    selected.setdefault(e.key, f"title contains '{sub}'")
        if args.recent:
            for e in inventory.job_recent[:args.recent]:
                selected.setdefault(e.key, "recent activity")

        banner = "ONE BOOM" if len(programs) <= 1 else f"ONE BOOM × {len(programs)} PROGRAMS"
        if programs:
            banner += " · " + " · ".join(programs)
        if args.recent and not programs and not args.title and not args.sid:
            print(f"RECENT · {min(args.recent, len(inventory.job_recent))} of {len(inventory.job_recent)} logical entries")
        else:
            print(banner)
            if args.recent:
                print(f"Recent: {min(args.recent, len(inventory.job_recent))} of {len(inventory.job_recent)} logical entries")
        for note in window.notes:
            print(f"note: {note}")
        for note in record_notes:
            print(f"note: {note}")
        if workflowy_err:
            print(workflowy_err)
        if modal_note:
            print(modal_note)

        proxy = None
        lean_lines: list[str] = []
        if any(why == "recent activity" for why in selected.values()) and not args.full and not getattr(args, "detail", False):
            from oc_running import proxy_states

            proxy = proxy_states()
        ids = short_ids(by_id)
        active_set = {sid for sid, st in status.items() if st not in ("idle", "gone")}
        children_map = live_children(by_id, active_set)

        for idx, (key, why) in enumerate(selected.items()):
            e = inventory.groups.get(key)
            info = info_by_key.get(key)
            lean_recent = bool(e and why == "recent activity" and not args.full and not getattr(args, "detail", False))
            if idx > 0 and not lean_recent:
                print()
            if lean_recent:
                lines = render_lean_entry(e.label, e.members, ids, children_map, proxy=proxy)
                lean_lines.extend(lines)
                print(lines[0])
                record = record_for(records, key[1]) if key[0] == "program" else ""
                if record:
                    print("  " + record)
                for line in lines[1:]:
                    print(line)
                continue
            print(e.label if e else f"Program {key[-1]}")
            if key[0] == "program":
                record = record_for(records, key[1])
                if record:
                    print("  " + record)
            if e:
                print(f"  {len(e.members)} observed sessions · latest activity {ago(e.updated)} · [{why}]")
            if why == "explicit program":
                ap = AP_RE.fullmatch(key[-1])
                core = ap[1].upper() if ap else None
                prior = history_map.get(core) or {}
                kind = info.get("kind") if info and info.get("kind") != "not recorded" else None
                first = first_activity(e.members if e else (), prior.get("first"))
                last = (e.updated if e else None) or prior.get("last")
                print(f"  {kind + ' program' if kind else 'program kind not recorded'} · {activity_text(first, last)}")
            if info:
                if info.get("error"):
                    print(f"Workflowy: {info['error']}")
                for line in info.get("state_lines") or []:
                    print(line)
                emit_registry(info.get("registry") or [])
                for line in info.get("pointers") or []:
                    print(line)
            if not e:
                print("  No matching observed sessions.")
                continue
            if key in info_by_key or why == "explicit program":
                if not args.full and not getattr(args, "detail", False):
                    from oc_view_reports import program_reports, report_messages

                    lines, emitted = await program_reports(
                        inventory, e, info, args, status_ok, status, report_messages, ago, wf=wf, room=active_room
                    )
                    emitted_histories.update(emitted)
                    for line in lines:
                        print(line)
                    continue
            if e.conductors:
                rows = e.conductors
                shown = (
                    rows
                    if args.full
                    else [s for s in rows if s in rows[:1] + rows[-5:] or (status_ok and st_of(s["id"]) != "idle")]
                )
                omitted = [s for s in rows if s not in shown]
                print(f"  conductors: {len(rows)} observed, {len(shown)} message summaries; ascending seat order")
                if omitted:
                    print(f"  … {len(omitted)} older conductor summaries omitted (--full for every tail):")
                    for s in omitted[:6]:
                        print(
                            f"    -{e.numbers.get(s['id']) or '?'} · {s['id']} · {st_of(s['id'])} · "
                            f"updated={ago(_session_activity_ms(s))} · {len(inventory.workers(e, s['id']))} workers/helpers"
                        )
                    if len(omitted) > 6:
                        print(f"    … {len(omitted) - 6} additional older conductors counted, not listed")
                assigned: set[str] = set()
                for index, s in enumerate(shown):
                    workers = inventory.workers(e, s["id"])
                    assigned.update(w["id"] for w in workers)
                    n = args.lines if getattr(args, "lines_explicit", False) or s == rows[-1] else (5 if len(rows) == 2 else 3)
                    number = e.numbers.get(s["id"])
                    emit_session(
                        s["id"],
                        s,
                        f"conductor #{number:03d}" if number is not None else "conductor; seat number not recorded",
                        n,
                        workers=workers,
                        purpose=s != rows[-1] and not getattr(args, "lines_explicit", False),
                        indent="  ",
                        gap=index > 0,
                    )
                remaining = [w for w in inventory.workers(e) if w["id"] not in assigned]
                if remaining:
                    print("  Other program workers/helpers:")
                    emit_workers(remaining, indent="  ")
            elif e.key[0] == "program":
                print("  No conductor session observed; ownership group retained.")
                emit_workers(inventory.workers(e), indent="  ")
            else:
                lead = (e.leads or e.members)[0]
                emit_session(
                    lead["id"],
                    lead,
                    why,
                    workers=[s for s in e.members if s != lead],
                    indent="  ",
                    gap=False,
                )
            if args.full:
                for s in e.members:
                    if s["id"] not in emitted_histories:
                        emit_session(s["id"], s, "owned worker/helper history", workers=[], indent="  ")

        for sid in dict.fromkeys(explicit_sids):
            if sid not in emitted_histories:
                emit_session(sid, by_id[sid], "explicit --sid")
            else:
                print(f"explicit --sid {sid}: already shown above")
        if args.recent and len(inventory.job_recent) > args.recent:
            print(cap_line(len(inventory.job_recent) - args.recent, flag="--recent N", noun="older entries"))
        if proxy is not None:
            from oc_relay_marker import relay_footer

            for line in relay_footer(lean_lines, proxy):
                print(line)
        if not selected and not explicit_sids:
            if sid_failure_rc:
                return sid_failure_rc
            print("No sessions selected. Give a program handle, or --title / --sid / --recent.")
            return 0 if status_ok else 2
        return sid_failure_rc if sid_failure_rc else (0 if status_ok else 2)
    finally:
        if owned:
            active_room.store.close()


FIND_FLAGS = {"--find", "--find-file", "--find-agent", "--since", "--wait", "--wait-on", "--refresh"}


def _read_text_source(source: str, *, strip: bool = True) -> str:
    text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    return text.strip() if strip else text


def _prose_flag(
    ap: argparse.ArgumentParser,
    flag: str,
    *,
    metavar: str = "TEXT",
    default: Any = None,
    strip: bool = True,
    allow_empty: bool = False,
    action: str | None = None,
    help: str = "",
) -> None:
    """Register --flag and its --flag-file UTF-8/stdin twin locally."""
    dest = flag.lstrip("-").replace("-", "_")
    if action == "append":
        class _AppendFile(argparse.Action):
            def __call__(self, parser, namespace, values, option_string=None):
                cur = list(getattr(namespace, dest, None) or [])
                text = _read_text_source(values, strip=strip)
                if not allow_empty and not text:
                    parser.error(f"{option_string}: empty text")
                cur.append(text)
                setattr(namespace, dest, cur)

        ap.add_argument(flag, metavar=metavar, action="append", default=default, help=help)
        ap.add_argument(f"{flag}-file", metavar="PATH", action=_AppendFile, dest=dest,
                        help=f"UTF-8 file or - (stdin) for {flag}")
        return

    class _StoreFile(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            text = _read_text_source(values, strip=strip)
            if not allow_empty and not text:
                parser.error(f"{option_string}: empty text")
            setattr(namespace, dest, text)

    ap.add_argument(flag, metavar=metavar, default=default, help=help)
    ap.add_argument(f"{flag}-file", metavar="PATH", action=_StoreFile, dest=dest,
                    help=f"UTF-8 file or - (stdin) for {flag}")


def route_find(ap: argparse.ArgumentParser, args: argparse.Namespace, argv: list[str], finds: list[str]) -> None:
    """--find QUESTION, or --wait-on find-…: program search (oc_view_find.run_find)."""
    if finds and len(finds) != len(args.wait_on or []):
        ap.error("--wait-on mixes program searches (find-…) and boom builds: wait on each separately")
    if finds and args.find is not None:
        ap.error("--wait-on resumes an earlier search's wait: give no new --find question")
    stray = [
        arg.split("=", 1)[0]
        for arg in argv
        if arg.startswith("-") and arg != "-" and arg != args.find and arg.split("=", 1)[0] not in FIND_FLAGS
    ]
    if stray:
        ap.error(
            f"{stray[0]} does not combine with --find; it takes only "
            + ", ".join(sorted(FIND_FLAGS - {"--find"}))
        )
    if args.program:
        ap.error("--find takes one question: use --find-file PATH, or --find-file - with a quoted heredoc")
    if args.wait is not None and args.wait < 0:
        ap.error("--wait expects a nonnegative number of seconds")
    if args.since:
        from oc_view_now import window_seconds

        try:
            window_seconds(args.since)
        except ValueError as error:
            ap.error(str(error))
    if args.find is not None:
        from oc_view_cache import normalize_hint

        question = _read_text_source("-", strip=False) if args.find == "-" else args.find
        args.find = normalize_hint(question)
        if not (args.find or "").strip():
            ap.error("--find needs a question: what Dan remembers about the program")
    from oc_view_find import run_find

    sys.exit(run_find(args))


HISTORY_FLAGS = {"--asked": {"--since", "--limit", "--all", "--json"}, "--answer": {"--json", "--keep-under"}}
KEEP_UNDER = re.compile(r"\[ap:[A-Za-z0-9]+\]|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[0-9a-fA-F]{8,32}")


def route_history(ap: argparse.ArgumentParser, args: argparse.Namespace, argv: list[str]) -> None:
    """--asked and --answer RUN: read Boom history without starting any build."""
    if args.asked and args.answer is not None:
        ap.error("--asked lists a program's questions and --answer RUN reads one: give one of them")
    verb = "--asked" if args.asked else "--answer"
    allowed = HISTORY_FLAGS[verb] | {verb, "--standalone", "-v", "--verbose"}
    stray = [
        arg.split("=", 1)[0]
        for arg in argv
        if arg.startswith("-") and arg.split("=", 1)[0] not in allowed and arg not in (args.answer, args.since)
    ]
    if stray:
        ap.error(
            f"{stray[0]} does not combine with {verb}, which only looks; it takes "
            + ", ".join(sorted(HISTORY_FLAGS[verb]))
        )
    from oc_view_run import show_answer, show_asked

    if args.answer is not None:
        if len(args.program) > 1:
            ap.error("--answer RUN reads one stored answer: name at most its program")
        for handle in args.keep_under or []:
            if not KEEP_UNDER.fullmatch(handle.strip()):
                ap.error(f"--keep-under {handle!r}: give a Workflowy handle, [ap:CORE], a UUID or its 8-hex segment")
        sys.exit(
            show_answer(
                args.answer.strip(),
                program=(args.program or [None])[0],
                keep_under=args.keep_under,
                json_mode=args.json,
            )
        )
    if len(args.program) != 1:
        ap.error('--asked lists one program\'s questions: name it, e.g. oc.sh view "[ap:PROG]" --asked')
    if args.limit is not None and args.limit < 0:
        ap.error("--limit expects 0 (every question) or a positive number")
    since = None
    if args.since:
        from oc_view_cache import since_epoch

        try:
            since = since_epoch(args.since)
        except ValueError as error:
            ap.error(str(error))
    limit = 0 if args.all else args.limit
    sys.exit(show_asked(args.program[0], since=since, limit=limit, json_mode=args.json))


BOOM_SEAT_LAUNCHERS = ("oc_view.answer", "oc_view.research", "boom_answerer", "boom_gatherer", "boom_finder")


def boom_seat_caller(env=None, *, room: Any = None) -> str | None:
    """Identify whether the calling process is a Boom seat strictly via I-3 session_identity + Room.session(S)."""
    from engine.identity import session_identity
    from engine.room import Room

    identity = session_identity(env=os.environ if env is None else env)
    if identity is None or not identity.session_id:
        return None
    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = active_room.session(identity.session_id, live=False)
        if _room_error_code(ans) == "not_found":
            return None
        _require_room_ok(ans, f"Room.session({identity.session_id})")
        data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
    finally:
        if owned:
            active_room.store.close()
    for candidate in (data.get("launcher"), data.get("role")):
        if isinstance(candidate, str) and candidate in BOOM_SEAT_LAUNCHERS:
            return candidate
    return None


def _tool_size(value):
    """--tools SIZE -> oc_view_cache.tool_numbers dict."""
    from oc_view_cache import tool_numbers

    try:
        return tool_numbers(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _combiner_model(value):
    """--combiner-model MODEL[:EFFORT] -> 'model:effort'."""
    from oc_view_summary import combiner_choice

    try:
        if not str(value or "").strip():
            raise ValueError("a Claude model id is required, e.g. claude-opus-5-5:xhigh")
        return ":".join(combiner_choice(value))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _default_check_model() -> str:
    """Read --check-model's default from model_catalog.claude_launch_descriptor (zero oc_ask dependency)."""
    import model_catalog

    desc = model_catalog.claude_launch_descriptor()
    choice = desc.get("launch_default") or desc.get("default")
    if isinstance(choice, dict) and choice.get("model"):
        effort = choice.get("effort")
        return f"{choice['model']}:{effort}" if effort else str(choice["model"])
    if isinstance(choice, str) and choice.strip():
        return choice.strip()
    raise RuntimeError("check_model_not_declared: claude_launch_descriptor missing launch_default")


def _check_model(value):
    """--check-model MODEL[:EFFORT] -> 'model:effort' via shared sealed_choice (zero oc_ask dependency)."""
    from oc_view_summary import sealed_choice

    if not str(value or "").strip():
        raise argparse.ArgumentTypeError("a Claude model id is required, e.g. claude-opus-5-5:xhigh")
    try:
        return ":".join(sealed_choice(value, "xhigh"))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _sealed_model(ap, value, parse, default):
    """Sealed call model: explicit flag or declared default (zero environment twins)."""
    if value is not None:
        return value
    try:
        return parse(default)
    except argparse.ArgumentTypeError as error:
        ap.error(f"default model {default!r}: {error}")


# @beacon[
#   id=oc-view@main,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=CLI entry point for oc.sh view: routes usage, history, find, NOW, running, recent, and named views strictly over Room with --programless/--exclusions Boom scope flags, model_catalog --check-model default, and zero legacy env overrides or pre-cutover gates.,
# ]
def main(argv: list[str] | None = None) -> None:
    """Route usage, selectors and accounts through Room and Boom's declared contracts."""
    argv = list(sys.argv[1:] if argv is None else argv)
    flags = argv[:argv.index("--")] if "--" in argv else argv
    if "--usage" in flags:
        from oc_view_usage import run_usage

        sys.exit(run_usage(argv))

    from oc_view_cache import TOOL_DEFAULT_SIZE, TOOL_MAX_TOKENS, TOOL_MIN_TOKENS, TOOL_SIZES, tool_numbers
    from oc_view_summary import DEFAULT_MODEL, TOOL_COMBINER_MODEL

    ap = argparse.ArgumentParser(
        usage="oc.sh view [program ...] [-v] [--running | --recent [N] | --find Q | --asked | --answer RUN | --usage] [options]",
        description="One boom: NOW (48h), -v rich/accounts, --running, --recent [N], named, --usage.",
        epilog="Docs: docs/REFERENCE.md (The boom).",
    )
    ap.add_argument("--since", metavar="SPAN", help="NOW/--asked/--find window (default 48h)")
    ap.add_argument("--json", action="store_true", help="JSON (NOW, --running, --asked/--answer, named -v)")
    ap.add_argument("-v", "--verbose", action="store_true", help="rich view: card, messages and standing account")
    ap.add_argument("--all", action="store_true", help="include all capped rows (NOW, named registry, --asked)")
    ap.add_argument("--no-summary", dest="summary", action="store_false",
                    help="omit account; no model/agent (beats --tools/--hint)")
    ap.add_argument("--refresh", action="store_true", help="force full rebuild")
    sizes = ", ".join(
        f"{name} ({tokens // 1000}K{', default' if name == TOOL_DEFAULT_SIZE else ''})"
        for name, tokens in TOOL_SIZES.items()
    )
    ap.add_argument(
        "--tools", metavar="SIZE", nargs="?", type=_tool_size, const=tool_numbers(None), default=None,
        help=f"tool budget (-v): {sizes}; {TOOL_MIN_TOKENS // 1000}K-{TOOL_MAX_TOKENS // 1000}K",
    )
    ap.add_argument("--answer-agent", metavar="AGENT", default=None, help="answering agent override")
    ap.add_argument("--research-agent", metavar="AGENT", default=None, help="gatherer agent override")
    ap.add_argument("--helper-agent", metavar="AGENT", default=None, help="gatherer helper override")
    ap.add_argument("--combiner-model", metavar="MODEL[:EFFORT]", type=_combiner_model, default=None,
                    help=f"question selector (default {TOOL_COMBINER_MODEL})")
    ap.add_argument("--check-model", metavar="MODEL[:EFFORT]", type=_check_model, default=None,
                    help="ask checker (default from model_catalog)")
    ap.add_argument("--programless", action="store_true",
                    help="explicitly declare a programless Boom/research run")
    ap.add_argument("--exclusions", metavar="FAMILIES", default=None,
                    help="comma-separated excluded model families for a --programless run")
    ap.add_argument("--wait", metavar="SECONDS", type=int, default=None, help="wait for build completion")
    ap.add_argument("--wait-on", metavar="RUN", action="append", default=None,
                    help="resume waiting on RUN and show account")
    ap.add_argument("--operation-id", metavar="ID", default=None,
                    help="stable operation id for Boom rebuild/ask dedup")
    ap.add_argument("--summary-model", metavar="MODEL", default=None,
                    help=f"-v standing writer (default {DEFAULT_MODEL})")
    _prose_flag(ap, "--find", metavar="QUESTION", default=None, strip=False, help="find programs")
    ap.add_argument("--find-agent", metavar="AGENT", default=None, help="--find seat agent")
    _prose_flag(ap, "--hint", metavar="TEXT", default=None, strip=False, allow_empty=True,
                help="question for one program (tool mode, cached)")
    ap.add_argument("--standalone", action="store_true",
                    help="accepted and ignored (all questions share history)")
    ap.add_argument("--asked", action="store_true", help="list stored questions for one program (free)")
    ap.add_argument("--answer", metavar="RUN", default=None,
                    help="print stored question and answer verbatim (free)")
    ap.add_argument("--limit", metavar="N", type=int, default=None, help="--asked row limit (default 10; 0 or --all)")
    ap.add_argument("--keep-under", metavar="HANDLE", action="append", default=None,
                    help="save 🧾 Answer node under HANDLE (repeatable)")
    ap.add_argument("--prompt-author", action="store_true", help="mark question as prompt author's (never asked)")
    ap.add_argument("--running", action="store_true", help="active sessions server-wide (no histories/modal)")
    ap.add_argument("--verify-programs", action="store_true", help="--running: Room program verification")
    ap.add_argument("--records", action="store_true", help="NOW/--running/--recent: Room records pointer line")
    ap.add_argument("program", nargs="*", help="program handle(s), e.g. [ap:K7M2QF]")
    _prose_flag(ap, "--title", action="append", help="select sessions matching title (repeatable)")
    ap.add_argument("--sid", action="append", help="select explicit session id or unique prefix (repeatable)")
    ap.add_argument("--recent", "--r", metavar="N", nargs="?", const=RECENT_DEFAULT, type=int, default=0,
                    help=f"lean N logical entries by recent activity (def {RECENT_DEFAULT})")
    ap.add_argument("--bytes", metavar="N", type=int, default=5000, help="--full: tail budget per session")
    ap.add_argument("--full", action="store_true", help="exhaustive --bytes tail for every owned session")
    ap.add_argument("--detail", action="store_true", help="detailed blocks/rosters for recent or named views")
    ap.add_argument("--conductors", metavar="N", type=int, default=3, help="named: last N conductors (default 3)")
    ap.add_argument("--finished", metavar="N", type=int, default=5,
                    help="named: N newest finished + all live workers (def 5)")
    ap.add_argument("--lines", metavar="N", type=int, default=10,
                    help="current conductor recent first-line msgs (def 10)")
    ap.add_argument("--tab", metavar="NAME", default="BOOM", help="target Workflowy tab for modal (default BOOM)")
    ap.add_argument("--modal", metavar="MODE", choices=["navigator", "human", "all", "tags"], default="navigator",
                    help="modal: navigator (default) | human | all | tags")
    ap.add_argument("--tags", metavar="TAG", nargs="+", default=None, help="tag families for --modal tags")
    ap.add_argument("--workers", metavar="W", default=None, help="named/--detail workers: current | all | N")
    ap.add_argument("--no-modal", action="store_true", help="skip Workflowy modal push")
    ap.add_argument("--no-workflowy", action="store_true", help="skip Workflowy entirely")
    ap.add_argument("--show-tools", action="store_true", help="include one-line tool-call markers in tails")
    if any(arg == "--research" for arg in argv):
        ap.error("unrecognized arguments: --research")
    args = ap.parse_args(argv)
    if args.operation_id is not None and not OPERATION_ID.fullmatch(args.operation_id):
        ap.error(f"--operation-id {args.operation_id!r}: expected 8..128 of [A-Za-z0-9._-]")
    if args.standalone:
        print("--standalone is ignored: every question joins the program's shared history.", file=sys.stderr)
        args.standalone = False
    if args.asked or args.answer is not None:
        route_history(ap, args, argv)
    if args.limit is not None:
        ap.error("--limit belongs to --asked")
    for handle in args.keep_under or []:
        if not KEEP_UNDER.fullmatch(handle.strip()):
            ap.error(f"--keep-under {handle!r}: give a Workflowy handle, [ap:CORE], a UUID or its 8-hex segment")
    finds = [run_id for run_id in args.wait_on or [] if str(run_id).startswith("find-")]
    if args.find is not None or finds:
        route_find(ap, args, argv, finds)
    if args.find_agent is not None:
        ap.error("--find-agent belongs to --find")
    if args.tools is not None:
        args.verbose = True
    from oc_view_cache import normalize_hint

    args.hint = normalize_hint(args.hint)
    if args.wait is not None and args.wait < 0:
        ap.error("--wait expects a nonnegative number of seconds")
    args.wait_on_runs = []
    if args.wait_on:
        if args.program or args.hint is not None or args.refresh:
            ap.error("--wait-on resumes an earlier build's wait: give no program, question or --refresh")
        from oc_view_run import find_run

        runs = [find_run(run_id) for run_id in args.wait_on]
        missing = [run_id for run_id, run in zip(args.wait_on, runs) if not run]
        if missing:
            ap.error(f"--wait-on {missing[0]}: no such boom build receipt")
        if len({(run.get("hint"), bool(run.get("standalone")), isinstance(run.get("tools"), dict)) for run in runs}) > 1:
            ap.error("--wait-on builds for different questions: wait on each separately")
        args.program = list(dict.fromkeys(run["target"] for run in runs))
        args.hint, args.verbose = runs[0].get("hint"), True
        args.standalone = bool(runs[0].get("standalone"))
        args.prompt_author = bool(runs[0].get("promptAuthor"))
        args.tools = runs[0]["tools"] if isinstance(runs[0].get("tools"), dict) else None
        if args.tools:
            args.research_agent = runs[0].get("researchAgent")
            args.answer_agent, args.helper_agent = runs[0].get("answerAgent"), runs[0].get("helperAgent")
            args.check_model, args.combiner_model = runs[0].get("checkModel"), runs[0].get("combinerModel")
        args.wait_on_runs = [(run["program"], run["runId"]) for run in runs]
    from oc_view_cache import effective_hint

    question = effective_hint(args.hint) is not None
    if args.keep_under and not question:
        ap.error(
            "--keep-under keeps a question's answer: ask one (-v with --hint or --hint-file), or name a stored "
            "one with --answer RUN"
        )
    if question and args.verbose and args.summary and not args.wait_on and args.tools is None:
        args.tools = tool_numbers(None)
    overrides = [
        flag
        for flag, given in (
            ("--answer-agent", args.answer_agent),
            ("--helper-agent", args.helper_agent),
            ("--combiner-model", args.combiner_model),
            ("--check-model", args.check_model),
        )
        if given is not None
    ]
    if overrides and args.tools is None:
        ap.error(f"{overrides[0]} belongs to a question (tool mode)")
    if args.tools is not None and args.summary and not args.wait_on:
        if not question:
            ap.error("--tools answers a question: the standing account needs no tools")
        if len(args.program) != 1 and not args.programless:
            ap.error("a question goes to one program: name it (or declare --programless)")
        if args.summary_model is not None:
            ap.error(
                "--summary-model names the standing account's writer, which a question never calls: the combiner "
                "has --combiner-model"
            )
        args.combiner_model = _sealed_model(ap, args.combiner_model, _combiner_model, TOOL_COMBINER_MODEL)
        args.check_model = _sealed_model(ap, args.check_model, _check_model, _default_check_model())
    args.lines_explicit = any(a == "--lines" or a.startswith("--lines=") for a in argv)
    if args.recent < 0 or args.lines < 1 or args.conductors < 1 or args.finished < 0:
        ap.error("--recent/--finished must be nonnegative and --lines/--conductors must be positive")
    if args.workers not in (None, "current", "all") and not (args.workers.isdigit()):
        ap.error("--workers expects current | all | nonnegative N")
    if args.tags and args.modal in ("navigator", "human"):
        args.modal = "tags"
    now_flags = [
        flag
        for flag, given in (
            ("--since", args.since),
            ("--tools", args.tools is not None),
            ("-v", args.verbose),
            ("--all", args.all and not args.program),
            ("--no-summary", not args.summary),
            ("--summary-model", args.summary_model),
            ("--research-agent", args.research_agent),
            ("--programless", args.programless),
            ("--exclusions", args.exclusions),
            ("--hint", args.hint),
            ("--keep-under", args.keep_under),
            ("--prompt-author", args.prompt_author),
            ("--refresh", args.refresh),
            ("--wait", args.wait is not None),
            ("--wait-on", args.wait_on),
        )
        if given
    ]
    now = (
        not args.running
        and not (args.title or args.sid or args.recent)
        and (not args.program or args.verbose)
        and not args.verify_programs
    )
    if args.program and not (args.wait_on or args.title or args.sid or args.recent or args.running or args.programless):
        pages = asyncio.run(result_view_targets(args.program, no_workflowy=args.no_workflowy))
        if pages:
            if len(pages) != len(args.program):
                ap.error("a fork's result page is viewed on its own: name it without programs beside it")
            sys.exit(asyncio.run(run_result_pages(args, pages)))
    if args.json:
        if args.program and not args.verbose:
            ap.error("--json with a named program requires -v")
        if not args.running:
            selectors = {"--running", "--recent", "--r", "--title", "--sid", "--verify-programs"}
            if not now or any(arg.split("=", 1)[0] in selectors for arg in argv):
                ap.error(
                    "--json is NOW-only unless --running; it cannot be combined with "
                    "recent/title/sid/verify-programs selectors"
                )
        from oc_view_now import WINDOW, window_seconds

        try:
            window_seconds(args.since or WINDOW)
        except ValueError as error:
            ap.error(str(error))
    if now:
        classic = [
            arg
            for arg in argv
            if arg.split("=", 1)[0]
            in (
                "--full", "--detail", "--bytes", "--conductors", "--finished", "--lines",
                "--tab", "--modal", "--tags", "--workers", "--show-tools",
            )
        ]
        if classic:
            ap.error(
                f"{classic[0]} belongs to the named-program/--recent views; the NOW view takes --since, -v, --all, "
                "--json, --records, --no-summary, --summary-model, --tools, --answer-agent, --research-agent, "
                "--helper-agent, --combiner-model, --check-model, --programless, --exclusions, --hint, --hint-file, "
                "--keep-under, --prompt-author, --refresh, --wait, --wait-on and --no-workflowy"
            )
        if args.verbose and args.summary:
            seat = boom_seat_caller()
            if seat:
                ap.error(
                    f"this session is the boom's own seat ({seat}): it never starts a summary build (-v without "
                    "--no-summary, --hint, --tools, --refresh); look with -v --no-summary"
                )
        from oc_view_now import run_now

        sys.exit(asyncio.run(run_now(args)))
    if now_flags:
        ap.error(f"{now_flags[0]} belongs to the NOW view (bare oc.sh view, or a named program with -v)")
    selected = bool(args.program or args.title or args.sid or args.recent)
    if args.running and selected:
        ap.error("--running cannot be combined with program / --title / --sid / --recent selectors")
    args.running = args.running or not selected
    if args.verify_programs and (not args.running or args.no_workflowy):
        ap.error("--verify-programs requires running mode and cannot be combined with --no-workflowy")
    if args.records:
        if not (args.running or args.recent):
            ap.error("--records applies to --running or --recent N")
        if args.json and args.running:
            ap.error("--records is a text-view decoration; the running JSON has no records block")
    if args.running:
        allowed_flags = {"--running", "--verify-programs", "--no-workflowy", "--no-modal", "--records", "--json"}
        if any(arg not in allowed_flags for arg in argv):
            ap.error("running mode has no detail/modal options; give an explicit program/title/sid/recent selector for those")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
