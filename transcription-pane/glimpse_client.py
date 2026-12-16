"""Request-local, stdlib-only Streamable HTTP transport for NEXUS reads.

Lookup stays in oc_view; this module never constructs its SDK Workflowy client.
The pane server establishes the scripts import path before importing this module.
Its MCP URL and bearer token, and the broker's refresh endpoint, come from the one Workflowy
endpoint reader (scripts/workflowy_endpoint.py); nothing here reads an environment variable.
It also owns the discriminated render_request contract and the typed view_resolution
normalization that the App's render route shares.
"""
from contextlib import contextmanager
import contextvars
from datetime import datetime
import http.client
import json
import math
import os
from pathlib import Path
import queue
import re
import socket
import threading
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

try:  # the one Workflowy endpoint reader (Unit 9 9c's scripts/workflowy_endpoint.py, Desk D-479)
    from workflowy_endpoint import WorkflowyEndpointError, broker_url, mcp_url, token
    _ENDPOINT_IMPORT_ERROR = None
except ImportError as error:  # not built yet: every endpoint use refuses by name, never a fallback
    WorkflowyEndpointError = None
    _ENDPOINT_IMPORT_ERROR = error

    def _endpoint_refusal(name):
        def refuse():
            raise GlimpseError(f"the one Workflowy endpoint reader is not installed (scripts/workflowy_endpoint.py "
                               f"gives {name}); the App cannot reach Workflowy until it lands")
        return refuse

    mcp_url, token, broker_url = (_endpoint_refusal(name) for name in ("mcp_url", "token", "broker_url"))

# The endpoint reader's own refusal and the settings files' read errors are the same plain GlimpseError to a route.
_ENDPOINT_ERRORS = (OSError, ValueError) + ((WorkflowyEndpointError,) if WorkflowyEndpointError is not None else ())
_BROKER_ERRORS = (WorkflowyEndpointError,) if WorkflowyEndpointError is not None else ()

WIRE_LIMIT = 16 * 1024 * 1024
PROTOCOL_VERSION = "2025-11-25"
_VIEW_TRACE = contextvars.ContextVar("pane View timing", default=None)
_VIEW_TIMINGS = queue.SimpleQueue()
_VIEW_TIMING_LOCK = threading.Lock()
_VIEW_TIMING_THREAD = None


def unavailable_refresh_activity(reason="read_failed", broker_instance=None):
    """Unavailable is not idle; no connection input or private error is returned.

    The broker's own freshness window is unknown while it is unavailable, so it reads None (not known) rather than
    a second copy of the broker's policy."""
    return {"schemaVersion": 1, "brokerInstance": broker_instance, "availability": "unavailable",
            "source": None, "receivedAt": None, "ageMsUpperBound": None,
            "freshForMs": None, "facts": None, "reason": reason}


def _refresh_activity_url():
    """The broker's own declared endpoint, read whole: scheme, host, port and path, never composed from another
    entry's parts (Unit 9 9c's scripts/workflowy_endpoint.py)."""
    return broker_url()


def _refresh_activity_payload(value):
    """Validate the external v1 envelope, without repeating producer or registry policy: the broker's own sample,
    its `observedAt` and its `freshForMs` travel back exactly as it sent them."""
    if (not isinstance(value, dict) or type(value.get("schemaVersion")) is not int
            or value["schemaVersion"] != 1 or type(value.get("freshForMs")) is not int or value["freshForMs"] <= 0
            or value.get("availability") not in ("recent", "old", "unavailable")
            or not (value.get("brokerInstance") is None or isinstance(value["brokerInstance"], str))):
        raise ValueError("Invalid observation envelope")
    broker = value.get("brokerInstance")
    if value["availability"] == "unavailable":
        reason = value.get("reason")
        if reason not in ("no_producer", "disconnected", "unsupported", "clock_unknown", "read_failed", "bad_payload"):
            raise ValueError("Invalid observation availability")
        return unavailable_refresh_activity(reason, broker)
    source, facts, age = value.get("source"), value.get("facts"), value.get("ageMsUpperBound")
    if (not broker or not isinstance(source, dict) or not isinstance(source.get("producerInstance"), str)
            or not source["producerInstance"] or type(source.get("sequence")) is not int
            or not 0 < source["sequence"] <= 2**53 - 1
            or not isinstance(facts, dict) or type(facts.get("mapJobs")) is not int or facts["mapJobs"] < 0
            or facts.get("cache") not in ("idle", "queued", "running")
            or type(facts.get("finalCachePending")) is not bool
            or type(age) not in (int, float) or not math.isfinite(age) or age < 0):
        raise ValueError("Invalid observation sample")
    for stamp in (source.get("observedAt"), value.get("receivedAt")):
        if not isinstance(stamp, str):
            raise ValueError("Missing observation clock")
        clock = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if clock.utcoffset() is None or clock.utcoffset().total_seconds() != 0:
            raise ValueError("Invalid observation clock")
    return {"schemaVersion": 1, "brokerInstance": broker, "availability": value["availability"],
            "source": {k: source[k] for k in ("producerInstance", "sequence", "observedAt")},
            "receivedAt": value["receivedAt"], "ageMsUpperBound": age,
            "freshForMs": value["freshForMs"],
            "facts": {k: facts[k] for k in ("mapJobs", "cache", "finalCachePending")}}


def _write_view_timings(source):
    """The existing bounded diagnostic sink runs only on this log thread."""
    from diagnostic_log import DiagnosticLog

    path = Path.home() / ".local" / "state" / "opencode-companion" / "view-latency.jsonl"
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


RENDER_REQUEST_KINDS = ("node", "subtree", "dock", "group", "tags", "symbols", "estate", "modal")
_REF_RENDER_KINDS = frozenset(("node", "subtree", "dock", "group", "estate"))
_NAMED_RENDER_KINDS = frozenset(("tags", "symbols"))
_RENDER_REQUEST_FIELDS = frozenset(("kind", "ref", "tags", "symbols", "root", "options"))


def _render_text(render_request, field):
    value = render_request.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("render_request kind " + render_request["kind"] + " needs a nonempty text " + field)
    return value.strip()


def _render_names(render_request, field):
    value = render_request.get(field)
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError("render_request " + field + " needs a list of nonempty names")
    return [item.strip() for item in value]


# @beacon[
#   id=opc-pane@validate_render_request,
#   slice_labels=opc-pane,opc-app-surface,
#   kind=ast,
#   comment=The discriminated render_request contract the App's render route and GlimpseClient.validate_render_request share: one closed kind set, the exact fields each kind carries, and a normalized copy back. Unknown kinds or fields and malformed shapes raise ValueError; no cap or extra gate is added.,
# ]
def validate_render_request(render_request: Any) -> dict[str, Any]:
    """Return a normalized copy of one discriminated render_request, or raise ValueError.

    Kinds and their fields: node, subtree, dock, group and estate carry a nonempty text ``ref``;
    tags and symbols carry a list of names plus a nonempty text ``root``; modal carries
    neither (it reads the docked modal's current view). An ``options`` object may accompany any
    kind; what an option means is the render surface's own grammar. A field that does not belong
    to the request's kind is refused rather than dropped, so a typo never silently changes a read.
    """
    if not isinstance(render_request, dict):
        raise ValueError("render_request must be a JSON object")
    unknown = sorted(set(render_request) - _RENDER_REQUEST_FIELDS)
    if unknown:
        raise ValueError("unknown render_request field(s): " + ", ".join(unknown))
    kind = render_request.get("kind")
    if not isinstance(kind, str) or kind not in RENDER_REQUEST_KINDS:
        raise ValueError("render_request needs a kind in " + ", ".join(RENDER_REQUEST_KINDS))
    applicable = {"kind", "options"}
    if kind in _REF_RENDER_KINDS:
        applicable.add("ref")
    elif kind in _NAMED_RENDER_KINDS:
        applicable |= {kind, "root"}
    stray = sorted(set(render_request) - applicable)
    if stray:
        raise ValueError("render_request kind " + kind + " does not take: " + ", ".join(stray))
    request = {"kind": kind}
    if kind in _REF_RENDER_KINDS:
        request["ref"] = _render_text(render_request, "ref")
    elif kind in _NAMED_RENDER_KINDS:
        request[kind] = _render_names(render_request, kind)
        request["root"] = _render_text(render_request, "root")
    if "options" in render_request:
        if not isinstance(render_request["options"], dict):
            raise ValueError("render_request options must be a JSON object")
        request["options"] = dict(render_request["options"])
    return request


def _render_reply_parts(reply):
    """The (markdown, rows, effective spec) of a render reply; the reply itself is only read."""
    if reply is None:
        return None, None, None
    if isinstance(reply, str):
        return reply, None, None
    if _row_envelope(reply):
        spec = reply.get("render_spec")
        return reply["markdown"], reply["rows"], spec if isinstance(spec, dict) else None
    raise ValueError("render reply must be the daemon's row envelope, its Markdown text, or None")


def _view_title(rows, spec, markdown):
    """The resolved root's own name: the first row's, then the group's, then the leading heading."""
    if rows and isinstance(rows[0], dict) and isinstance(rows[0].get("name"), str) and rows[0]["name"].strip():
        return rows[0]["name"]
    if isinstance(spec, dict) and isinstance(spec.get("group_name"), str) and spec["group_name"].strip():
        return spec["group_name"]
    for line in markdown.splitlines() if isinstance(markdown, str) else ():
        text = line.strip()
        if not text:
            continue
        if text.startswith("#"):
            return text.lstrip("#").strip() or None
        break
    return None


def _view_description(markdown):
    """The root's first meaningful body line below the render's leading heading; None when a child heading follows.

    Decoration a note can open with (a Cartographer moved-from trail, a fence, a horizontal rule) is
    passed over the way View's own root description passes it over.
    """
    if not isinstance(markdown, str):
        return None
    lines = markdown.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines) and lines[index].lstrip().startswith("#"):
        index += 1
    while True:
        while index < len(lines) and not lines[index].strip():
            index += 1
        if index >= len(lines):
            return None
        text = lines[index].strip()
        index += 1
        if text.startswith("#"):
            return None
        if text.startswith(("↩", "```", "~~~")) or re.fullmatch(r"[-*_]{3,}", text):
            continue
        return text.removeprefix(">").strip() or None


def _view_handle(request, rows, spec):
    """The identity the render resolved: the effective spec's, then its first row's, then the request's."""
    if request["kind"] == "modal":
        return None
    if isinstance(spec, dict):
        keys = ("group_id", "group_name", "root_uuid") if request["kind"] == "group" else ("root_uuid",)
        for key in keys:
            value = spec.get(key)
            if isinstance(value, str) and value.strip():
                return value
        lightning = spec.get("lightning")
        roots = lightning.get("root_uuids") if isinstance(lightning, dict) else None
        if isinstance(roots, list) and roots and isinstance(roots[0], str) and roots[0].strip():
            return roots[0]
    if rows and isinstance(rows[0], dict) and isinstance(rows[0].get("uuid"), str) and rows[0]["uuid"].strip():
        return rows[0]["uuid"]
    return request.get("ref") or request.get("root")


# @beacon[
#   id=opc-pane@normalize_view_resolution,
#   slice_labels=opc-pane,opc-app-surface,
#   kind=ast,
#   comment=Builds the typed view_resolution for one resolved render from the daemon's effective spec, its first row and its leading Markdown block, never rewriting markdown, rows or notices. kind stays the request's discriminated kind; the resolved handle, title, description and the effective spec travel beside it.,
# ]
def normalize_view_resolution(render_request: dict[str, Any], reply: Any = None) -> dict[str, Any]:
    """The typed view_resolution for one resolved render, read from what the render itself returned.

    ``render_request`` is the discriminated request (validated here). ``reply`` is the daemon's
    include_rows envelope ``{markdown, rows, render_spec?}``, its plain Markdown text, or None
    before any reply exists; the reply is only read, so markdown, rows and the server's notices
    stay exactly as they came.

    Returns ``{kind, canonical_handle, title, description, render_scope}``: kind is the request's
    discriminated kind (the effective spec keeps its own raw_root/slice/lightning_rod kind inside
    render_scope); canonical_handle is the identity the render resolved (a group's id/name, else
    the effective spec's root, else the first row's uuid, else the request's own ref/root; None
    for modal); title is the first row's name, the group's name, then the leading heading;
    description is the root's first meaningful body line below that heading; render_scope is the
    effective spec the daemon echoed, or the request's own selection when it echoed none.
    """
    request = validate_render_request(render_request)
    markdown, rows, spec = _render_reply_parts(reply)
    if isinstance(spec, dict):
        scope = dict(spec)
    else:
        scope = {"kind": request["kind"]}
        scope.update({key: request[key] for key in ("ref", "tags", "symbols", "root", "options") if key in request})
    return {"kind": request["kind"], "canonical_handle": _view_handle(request, rows, spec),
            "title": _view_title(rows, spec, markdown), "description": _view_description(markdown),
            "render_scope": scope}



class _SessionLost(Exception):
    pass


# @beacon[
#   id=opc-pane@GlimpseClient,
#   slice_labels=opc-pane,opc-view,opc-app-surface,
#   kind=ast,
#   comment=Request-local stdlib MCP client retains serial handshake exact replies replay; its endpoint and token come from the one Workflowy endpoint reader (scripts/workflowy_endpoint.py), never an environment read or default. read_refresh_activity GETs the broker's own declared URL and forwards its latest sample whole, age and observedAt included. It carries the discriminated render_request validator beside the calls it serves. No pool, background sampler, per-call deadline or cross-request status cache.,
# ]
class GlimpseClient:
    """Own one explicit transport request/batch and expose the pure render-request validator without MCP."""

    # The discriminated render_request contract, usable without owning a transport.
    validate_render_request = staticmethod(validate_render_request)

    def __init__(self, *, url=None, token=None):
        _view_timing_event("client construction start")
        try:
            self.url = mcp_url() if url is None else url
            reader = globals()["token"]
            self._secret = reader() if token is None else token
        except GlimpseError:
            raise
        except _ENDPOINT_ERRORS as error:
            raise GlimpseError(str(error) or "Cannot read the Workflowy connection settings/token") from None
        if not self._secret:
            raise GlimpseError("the Workflowy endpoint reader returned no bearer token")
        self.session = None
        self.protocol = PROTOCOL_VERSION
        self._ready = False
        self._id = 0
        _view_timing_event("client construction end")

    # @beacon[
    #   id=opc-view@read-refresh-activity,
    #   slice_labels=opc-pane,opc-view,
    #   kind=ast,
    #   comment=Reads the broker's latest refresh sample directly from the one declared broker URL with the one bearer token, validating the wire and forwarding source, observedAt, receivedAt, freshForMs and ageMsUpperBound exactly as the broker sent them. No local age advance, TTL reclassification, fallback, cache authority or cross-request state; failures mean unavailable.,
    # ]
    def read_refresh_activity(self):
        """The broker's own v1 projection for this route, whole."""
        try:
            request = urllib.request.Request(_refresh_activity_url(), headers={
                "Authorization": "Bearer " + self._secret, "Accept": "application/json",
            }, method="GET")
            with urllib.request.urlopen(request) as response:
                raw = response.read(WIRE_LIMIT + 1)
                if len(raw) > WIRE_LIMIT:
                    raise ValueError("Invalid observation envelope")
                payload = _refresh_activity_payload(json.loads(raw))
            return payload
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            return unavailable_refresh_activity("unsupported" if status == 404 else "read_failed")
        except GlimpseError:
            raise
        except _BROKER_ERRORS as error:
            raise GlimpseError(f"the Workflowy broker endpoint is not declared: {error}") from None
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            return unavailable_refresh_activity()
        except (ValueError, TypeError, UnicodeError, OverflowError):
            return unavailable_refresh_activity("bad_payload")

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
    #   comment=One synchronous MCP HTTP request with server-only bearer and request-local session headers: await headers and the matching JSON or SSE reply, the call ending by its own answer or transport error, never by a deadline. Notifications still await their HTTP response; scalar timing and typed session-loss errors do not publish job status.,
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
            with urllib.request.urlopen(req) as response:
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
