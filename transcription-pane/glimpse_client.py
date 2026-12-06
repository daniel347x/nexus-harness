"""Request-local, stdlib-only Streamable HTTP transport for NEXUS reads.

Lookup stays in oc_view; this module never constructs its SDK Workflowy client.
The pane server establishes the scripts import path before importing this module.
"""
from contextlib import contextmanager
import contextvars
import http.client
import json
import os
from pathlib import Path
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid

from oc_view import _mcp_url, _token

WIRE_LIMIT = 16 * 1024 * 1024
PROTOCOL_VERSION = "2025-11-25"
_VIEW_TRACE = contextvars.ContextVar("pane View timing", default=None)
_VIEW_TIMINGS = queue.SimpleQueue()
_VIEW_TIMING_LOCK = threading.Lock()
_VIEW_TIMING_THREAD = None


def _write_view_timings(source):
    """The existing bounded diagnostic sink runs only on this log thread."""
    from diagnostic_log import DiagnosticLog

    path = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = path / "opencode-companion/view-latency.jsonl"
    sink = None
    while (row := source.get()) is not None:
        try:
            if sink is None:
                sink = DiagnosticLog(path)
            sink.write(json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n")
        except Exception:
            # Diagnostic storage can fail, but must never affect a View read.
            sink = None


def _view_timing_event(phase, **fields):
    """Enqueue scalar observations only; never headers, bodies or credentials."""
    context = _VIEW_TRACE.get()
    if context is not None:
        try:
            _VIEW_TIMINGS.put({
                **context, "phase": phase, "mono_ns": time.perf_counter_ns(),
                "utc_ns": time.time_ns(), "pid": os.getpid(),
                "thread": threading.get_ident(), **fields,
            })
        except Exception:
            pass


# @beacon[
#   id=opc-pane@view_timing,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Correlate one real View route with its request-local MCP handshake headers and body observations. Producers only enqueue scalar timings; the shared bounded diagnostic file writer runs on a separate thread and never changes a read or its reply.,
# ]
@contextmanager
def view_timing(path):
    """One route identity; the request thread never opens or writes the log."""
    global _VIEW_TIMING_THREAD
    with _VIEW_TIMING_LOCK:
        if _VIEW_TIMING_THREAD is None:
            try:
                thread = threading.Thread(
                    target=_write_view_timings, args=(_VIEW_TIMINGS,),
                    name="pane View timings", daemon=True,
                )
                thread.start()
                _VIEW_TIMING_THREAD = thread
            except Exception:
                pass
    token = _VIEW_TRACE.set({"trace": uuid.uuid4().hex, "path": path})
    _view_timing_event("route start")
    try:
        yield _VIEW_TRACE.get()["trace"]
    finally:
        _view_timing_event("route end")
        _VIEW_TRACE.reset(token)


class GlimpseError(Exception):
    """Credential-free transport or daemon failure suitable for the pane.

    ``error`` keeps a daemon fault's structured ``{code, message}`` (redacted) when the reply carried one.
    """

    def __init__(self, message, error=None):
        super().__init__(message)
        self.error = error


def _fault(reply):
    """A daemon operation fault: ``{"success": false, ...}`` or ``{"status": "error", ...}``."""
    return isinstance(reply, dict) and (reply.get("success") is False or reply.get("status") == "error")


def _row_envelope(reply):
    """glimpse.run / anchor.dock.render's include_rows reply: {markdown, rows, render_spec?}."""
    return (isinstance(reply, dict) and isinstance(reply.get("markdown"), str) and isinstance(reply.get("rows"), list)
            and (reply.get("render_spec") is None or isinstance(reply["render_spec"], dict)))


class _SessionLost(Exception):
    pass


# @beacon[
#   id=opc-pane@GlimpseClient,
#   slice_labels=opc-pane,opc-view,
#   kind=ast,
#   comment=Request-local stdlib MCP JSON/SSE client: each View request or catalog batch owns its session and serial initialize notification and tool calls. Exact replies session-loss replay and existing socket timeouts stay here; scalar timings use the off-thread diagnostic sink. No pool background MCP traffic or independent refresh-status reader.,
# ]
class GlimpseClient:
    """Initialize once per explicit View request/batch; no pool, polling or background traffic."""

    def __init__(self, *, url=None, token=None, timeout=30):
        _view_timing_event("client construction start")
        try:
            self.url = _mcp_url() if url is None else url
            self._secret = _token() if token is None else token
        except (OSError, ValueError):
            raise GlimpseError("Cannot read Workflowy connection settings/token file") from None
        if not self._secret:
            raise GlimpseError("Workflowy bearer token missing; check WORKFLOWY_BROKER_TOKEN or oc_view's broker_token file setting")
        self.timeout = timeout
        self.session = None
        self.protocol = PROTOCOL_VERSION
        self._ready = False
        self._id = 0
        _view_timing_event("client construction end")

    def safe_error(self, message):
        # Daemon errors can quote transport data. Never surface our bearer value.
        return str(message).replace(self._secret, "[redacted]")

    def _safe_value(self, value):
        if isinstance(value, str):
            return self.safe_error(value)
        if isinstance(value, list):
            return [self._safe_value(item) for item in value]
        if isinstance(value, dict):
            return {key: self._safe_value(item) for key, item in value.items()}
        return value

    def _structured_error(self, raw):
        if not isinstance(raw, dict) or not isinstance(raw.get("code"), str) or not raw["code"]:
            return None
        structured = {"code": raw["code"], "message": self.safe_error(raw.get("message", ""))}
        if isinstance(raw.get("extra"), dict):
            structured["extra"] = self._safe_value(raw["extra"])
        return structured

    def _daemon_error(self, message, reply):
        """GlimpseError for a failed tool reply, keeping a structured error code/message/extra when present.

        The error's text is the fault's own message (never a dict's repr, which repeats it inside its legacy result);
        a reply without one keeps the text it came with.
        """
        from workflowy_invocation import tool_error
        raw_err = reply.get("error") if isinstance(reply, dict) else None
        error = tool_error(reply) if isinstance(raw_err, dict) else {}
        if not error and isinstance(message, str) and message.lstrip().startswith("{"):
            try:
                twin = json.loads(message)  # an isError reply's JSON text: its message and code name the fault
            except ValueError:
                twin = None
            if _fault(twin) and isinstance(twin.get("error"), dict):
                error = tool_error(twin)
        structured = self._structured_error(error)
        if isinstance(error, dict) and isinstance(error.get("message"), str) and error["message"].strip():
            message = error["message"]
        elif isinstance(message, dict):
            message = message.get("message") if isinstance(message.get("message"), str) and message["message"].strip() else json.dumps(message)
        return GlimpseError(self.safe_error(message), structured)

    # @beacon[
    #   id=opc-pane@GlimpseClient._rpc,
    #   slice_labels=opc-pane,opc-view,
    #   kind=ast,
    #   comment=One synchronous MCP HTTP request with server-only bearer and request-local session headers: await headers and the matching JSON or SSE reply under the existing socket timeout. Notifications still await their HTTP response; scalar timing and typed session-loss errors do not publish job status.,
    # ]
    def _rpc(self, method, params, *, notification=False):
        self._id += 1
        request_id = self._id
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            body["id"] = request_id
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        tool_params = arguments.get("params")
        render_spec = tool_params.get("render_spec") if isinstance(tool_params, dict) else None
        target = render_spec.get("node") if isinstance(render_spec, dict) else None
        target = target if isinstance(target, str) and re.fullmatch(r"(?:\[ap:[A-Za-z0-9]+\]|[0-9a-fA-F-]{8,36})", target) else None
        _view_timing_event("RPC start", rpc=request_id, method=method,
                           family=params.get("name") if method == "tools/call" else None,
                           verb=arguments.get("verb") if method == "tools/call" else None,
                           target=target)
        headers = {"Authorization": "Bearer " + self._secret,
                   "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self._ready:
            headers["MCP-Protocol-Version"] = self.protocol
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.url, json.dumps(body).encode(), headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                _view_timing_event("response headers", rpc=request_id, status=getattr(response, "status", None))
                if response.headers.get("Mcp-Session-Id"):
                    self.session = response.headers["Mcp-Session-Id"]
                if notification:
                    return None
                if response.headers.get_content_type() == "text/event-stream":
                    result = self._sse(response, request_id)
                else:
                    raw = response.read(WIRE_LIMIT + 1)
                    _view_timing_event("response body received", rpc=request_id, wire_bytes=len(raw))
                    if len(raw) > WIRE_LIMIT:
                        raise GlimpseError("Workflowy reply exceeds 16 MiB wire limit")
                    length = response.headers.get("Content-Length")
                    if length is not None and len(raw) != int(length):
                        raise GlimpseError("Incomplete Workflowy MCP reply")
                    result = self._matching(json.loads(raw), request_id)
                    if result is None:
                        raise GlimpseError("Workflowy reply has no matching JSON-RPC result")
                return result
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 404:
                raise _SessionLost() from None
            raise GlimpseError(f"Workflowy MCP HTTP {code}") from None
        except (socket.timeout, TimeoutError):
            raise GlimpseError("Workflowy MCP timed out") from None
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            raise GlimpseError("Cannot reach Workflowy MCP; check oc_view connection settings") from None
        except (ValueError, UnicodeError):
            raise GlimpseError("Malformed or incomplete Workflowy MCP reply") from None
        finally:
            _view_timing_event("RPC end", rpc=request_id, method=method)

    def _matching(self, message, request_id):
        if not isinstance(message, dict) or message.get("id") != request_id:
            return None
        if "error" in message:
            from workflowy_invocation import tool_error
            error = message["error"]
            text = error.get("message", "JSON-RPC error") if isinstance(error, dict) else "JSON-RPC error"
            data = tool_error(message) if isinstance(error, dict) and isinstance(error.get("data"), dict) else {}
            raise GlimpseError(self.safe_error(text), self._structured_error(data))
        if "result" not in message:
            raise GlimpseError("Workflowy JSON-RPC reply lacks result")
        return message["result"]

    def _sse(self, response, request_id):
        data, total = [], 0
        while True:
            line = response.readline(WIRE_LIMIT + 1)
            if total == 0:
                _view_timing_event("first SSE line received", rpc=request_id, wire_bytes=len(line))
            total += len(line)
            if total > WIRE_LIMIT:
                raise GlimpseError("Workflowy reply exceeds 16 MiB wire limit")
            if not line:
                raise GlimpseError("Workflowy SSE ended before its matching result")
            line = line.decode("utf-8").rstrip("\r\n")
            if not line:
                if data:
                    message = json.loads("\n".join(data))
                    data = []
                    result = self._matching(message, request_id)
                    if result is not None:
                        _view_timing_event("response body received", rpc=request_id, wire_bytes=total)
                        return result  # Do not wait for EOF on an open event stream.
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))

    def _initialize(self):
        result = self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSION,
                           "capabilities": {}, "clientInfo": {"name": "pane-glimpse", "version": "1"}})
        if not isinstance(result, dict) or not isinstance(result.get("protocolVersion"), str):
            raise GlimpseError("Workflowy initialize reply lacks protocolVersion")
        self.protocol = result["protocolVersion"]
        self._ready = True
        self._rpc("notifications/initialized", {}, notification=True)

    # @beacon[
    #   id=opc-pane@GlimpseClient.call,
    #   slice_labels=opc-pane,opc-view,
    #   kind=ast,
    #   comment=Initialize this request-local session then return the chosen tool's exact text or requested row envelope. Preserve structured faults and one session-loss reinitialization; explicit cache refresh never replays. All calls still use the daemon serving path rather than an independent status channel.,
    # ]
    def call(self, family, verb, params):
        """Return literal tool text or structured data; never JSON-quote Markdown.

        Only when ``include_rows`` was asked for is a row envelope returned: the structured content, or
        else its JSON text twin decoded; other text (even JSON-looking Markdown) stays literal.
        Only the Handler selects tools. Cache refresh has no replay, even on 404:
        its reply may have been lost after the daemon completed the attempt.
        """
        rows_asked = isinstance(params, dict) and params.get("include_rows") is True
        for attempt in range(2):
            try:
                if not self._ready:
                    self._initialize()
                result = self._rpc("tools/call", {"name": family, "arguments": {"verb": verb, "params": params}})
                if not isinstance(result, dict):
                    raise GlimpseError("Malformed Workflowy tool result")
                content = result.get("content", [])
                if not isinstance(content, list):
                    raise GlimpseError("Malformed Workflowy tool content")
                texts = [part["text"] for part in content
                         if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)]
                structured = result.get("structuredContent")
                if isinstance(structured, dict) and set(structured) == {"result"}:
                    structured = structured["result"]
                if rows_asked and not isinstance(structured, dict) and texts:
                    try:
                        twin = json.loads("\n".join(texts))
                    except ValueError:
                        twin = None
                    if _row_envelope(twin) or (_fault(twin) and isinstance(twin.get("error"), dict)):
                        structured = twin
                if result.get("isError"):
                    raise self._daemon_error("\n".join(texts) or "Workflowy tool failed", structured)
                if _fault(structured):
                    raise self._daemon_error(structured.get("error") or "Workflowy tool failed", structured)
                if rows_asked and _row_envelope(structured):
                    return structured
                if texts:
                    text = "\n".join(texts)
                    if (family, verb) == ("system", "cache.refresh"):
                        try:
                            status = json.loads(text)
                        except ValueError:
                            status = None
                        if isinstance(status, dict) and (status.get("success") is False or status.get("error")):
                            raise self._daemon_error(status.get("error") or "Workflowy cache refresh failed", status)
                    return text
                if "structuredContent" in result:
                    structured = result["structuredContent"]
                    return structured["result"] if isinstance(structured, dict) and set(structured) == {"result"} else structured
                raise GlimpseError("Workflowy tool reply contains no text or structured result")
            except _SessionLost:
                self.session, self._ready = None, False
                if attempt or (family, verb) == ("system", "cache.refresh"):
                    raise GlimpseError("Workflowy MCP session lost; request not replayed" if verb == "cache.refresh"
                                       else "Workflowy MCP session lost after one reinitialization") from None
