#!/usr/bin/env python3
"""oc_payload_proxy.py — local rewriting proxy between OpenCode and model providers.

Stdlib only (runs on WSL's python3). Docs: [ap:NN279Q].

Modes:
  supervise  Resident main process for oc-payload-proxy.service (Type=notify-reload).
             Binds the listening socket once, spawns worker generations through
             published_source.stable_entry('proxy/oc_payload_proxy.py') passing the
             listener and cmd/ack pipes via pass_fds, handles SIGHUP warm handoff
             (ready -> go -> accepting -> stop predecessor -> stopped -> READY=1; a
             successor that fails before accepting leaves the predecessor serving,
             records not_handed_over, and sends READY=1), and writes supervisor.json
             atomically with INVOCATION_ID and whole I-9 process witnesses.
  worker     One worker generation serving HTTP/SSE traffic on its inherited listener,
             closing its listener copy before writing stopped and draining admitted
             streams/backoffs on its own condition with no deadline.
  report-reload
             Evaluate systemd InvocationID + supervisor.json before/after a reload and
             print each worker's recorded state beside I-9 read_process liveness.

Both supervise and worker keep SIGTERM's default action (SIG_DFL). Route config and
Anthropic prompt-cache TTLs come solely from tracked config/transport_routes.json and
config/proxy_wire_contract.json (unreadable config fails start loudly).
"""
from __future__ import annotations

import argparse
import email.utils
import errno
import hashlib
import json
import os
import secrets
import select
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import uuid
import zlib
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parent / "scripts"
for _path in (str(HERE), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import allocator_providers as provider_table
import published_source
import transport_routes
from engine.proxy.store import ProxyStore, utc_now_iso
from engine.state import StateRefused
from engine.state.process import capture_witness, read_process
from engine.store import Store, StoreError, default_path as default_engine_store_path
from stream_observation import ObservationStore, observation_header

CONFIG_DIR = HERE.parent / "config"
UNIT_NAME = "oc-payload-proxy.service"
SUPERVISOR_RECORD_NAME = "supervisor.json"

# Explicit --upstream overrides the default route's origin for tests only; None uses config/transport_routes.json.
DEFAULT_UPSTREAM: str | None = None

STATE_DIR = Path.home() / ".local" / "state" / "opencode-payload-proxy"
LOG_PATH = STATE_DIR / "requests.jsonl"
DUMP_DIR = STATE_DIR / "dumps"
LOG_ROTATE_BYTES = 20 * 1024 * 1024


def _load_wire_contract(path: Path) -> dict[str, Any]:
    """Read the commit-pinned wire contract; a missing or wrong file stops startup loudly."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"[proxy] {path}: no proxy wire contract") from None
    except OSError as exc:
        raise SystemExit(f"[proxy] {path}: unreadable proxy wire contract ({exc})") from None
    except ValueError as exc:
        raise SystemExit(f"[proxy] {path}: not JSON ({exc})") from None
    if not isinstance(data, dict) or data.get("schema") != "proxy-wire-contract/1":
        got = data.get("schema") if isinstance(data, dict) else type(data).__name__
        raise SystemExit(f"[proxy] {path}: schema must be 'proxy-wire-contract/1', not {got!r}")
    agent_header = data.get("agent_header")
    if not isinstance(agent_header, str) or not agent_header.strip():
        raise SystemExit(f"[proxy] {path}: agent_header must be a non-empty string")
    ttl_cfg = data.get("anthropic_cache_ttl")
    if not isinstance(ttl_cfg, dict):
        raise SystemExit(f"[proxy] {path}: missing anthropic_cache_ttl object")
    valid_ttls = ttl_cfg.get("valid_ttls")
    if not isinstance(valid_ttls, list) or not valid_ttls or not all(isinstance(t, str) and t for t in valid_ttls):
        raise SystemExit(f"[proxy] {path}: anthropic_cache_ttl.valid_ttls must be a non-empty list of strings")
    default_ttl = str(ttl_cfg.get("default", ""))
    if default_ttl not in valid_ttls:
        raise SystemExit(f"[proxy] {path}: anthropic_cache_ttl.default must be one of {'|'.join(valid_ttls)}")
    overrides = ttl_cfg.get("overrides")
    if not isinstance(overrides, dict):
        raise SystemExit(f"[proxy] {path}: anthropic_cache_ttl.overrides must be an object")
    for agent_name, ttl_val in overrides.items():
        if not isinstance(agent_name, str) or not agent_name or str(ttl_val) not in valid_ttls:
            raise SystemExit(
                f"[proxy] {path}: anthropic_cache_ttl.overrides[{agent_name!r}]={ttl_val!r} invalid"
            )
    return data


def _readable(sock: socket.socket, timeout_s: float) -> bool:
    """Poll one socket without select()'s FD_SETSIZE limit; never consume bytes."""
    poller = select.poll()
    poller.register(sock, select.POLLIN)
    return bool(poller.poll(timeout_s * 1000))


def _feature_defaults(wire: dict[str, Any]) -> dict[str, Any]:
    """Static feature values loaded solely from tracked wire and transport-route configs."""
    ttl_cfg = wire["anthropic_cache_ttl"]
    return {
        "cache_ttl": str(ttl_cfg["default"]),
        "ttl_overrides": {str(k): str(v) for k, v in ttl_cfg["overrides"].items()},
        "log_summary": True,
        "dump_bodies": False,
        "raw_arguments": False,
        "fold_effort_updates": True,
        "retry": transport_routes.retry_defaults_dict(),
    }


def _load_tracked_config(
    wire_path: Path | None = None,
    routes_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load tracked wire and route contracts; raise/exit loudly on unreadable or malformed files."""
    wire = _load_wire_contract(wire_path or (CONFIG_DIR / "proxy_wire_contract.json"))
    try:
        retry = transport_routes.retry_defaults_dict(path=routes_path)
    except Exception as exc:
        raise SystemExit(f"[proxy] transport routes unreadable: {exc}") from None
    ttl_cfg = wire["anthropic_cache_ttl"]
    features = {
        "cache_ttl": str(ttl_cfg["default"]),
        "ttl_overrides": {str(k): str(v) for k, v in ttl_cfg["overrides"].items()},
        "log_summary": True,
        "dump_bodies": False,
        "raw_arguments": False,
        "fold_effort_updates": True,
        "retry": retry,
    }
    return wire, features


WIRE, FEATURES = _load_tracked_config()
VALID_TTLS = tuple(str(t) for t in WIRE["anthropic_cache_ttl"]["valid_ttls"])
AGENT_HEADER = str(WIRE["agent_header"]).strip().lower()
LEGACY_STRIP_HEADERS = frozenset(str(h).strip().lower() for h in WIRE.get("legacy_strip_headers") or ())
PRIVATE_HEADER_PREFIXES = tuple(str(p).strip().lower() for p in WIRE.get("private_header_prefixes") or ())

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
    "transfer-encoding", "upgrade", "host", "content-length",
}
UPSTREAM_TIMEOUT_S = 3600      # socket read timeout; hidden-thinking models can be silent for many minutes
UPSTREAM_KEEPALIVE = (60, 10, 6)
KIMI_429_PEEK = 65536


# @beacon[
#   id=opc-proxy@route,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Maps an incoming proxy path to (route id, upstream origin, upstream path) by delegating to config/transport_routes.json through transport_routes.route_for_path: the first path segment names the route and is stripped, any unmatched prefix goes to the declared default upstream, and --upstream overrides that default route's origin only.,
# ]
def route(path: str) -> tuple[str, str, str]:
    """(route name, upstream origin, upstream path) for an incoming request path, from config/transport_routes.json."""
    name, origin, up_path = transport_routes.route_for_path(path)
    if DEFAULT_UPSTREAM and name == transport_routes.load_routes()["default_upstream"]["route_id"]:
        return name, DEFAULT_UPSTREAM, up_path
    return name, origin, up_path


def _route_refusal_mode(name: str) -> str | None:
    """How config/transport_routes.json classifies this route's error replies: '429_only', 'all_errors' or None."""
    for row in transport_routes.load_routes()["routes"]:
        if row["route_id"] == name:
            return row.get("proxy_refusal_mode")
    return None


# @beacon[
#   id=opc-proxy@backoff_s,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Computes exponential pre-byte retry backoff from config/transport_routes.json retry defaults capped by max_wait_s and server Retry-After up to max_retry_after_s.,
# ]
def backoff_s(retry_no: int, cfg: dict, retry_after) -> float:
    """Wait before retry number `retry_no` (1-based): initial * factor^(n-1), capped; server retry-after wins when longer."""
    w = min(float(cfg["initial_s"]) * float(cfg["factor"]) ** (retry_no - 1), float(cfg["max_wait_s"]))
    if retry_after is not None:
        w = max(w, min(retry_after, float(cfg["max_retry_after_s"])))
    return w


def parse_retry_after(headers) -> float | None:
    """Seconds from retry-after-ms / retry-after (seconds or HTTP date); None when absent or unreadable."""
    h = {k.lower(): v for k, v in headers}
    try:
        if h.get("retry-after-ms"):
            return max(0.0, float(h["retry-after-ms"]) / 1000)
        ra = h.get("retry-after")
        if ra:
            try:
                return max(0.0, float(ra))
            except ValueError:
                dt = email.utils.parsedate_to_datetime(ra)
                return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None
    return None


# @beacon[
#   id=opc@upstream_socket,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Every upstream connection's TCP socket, made through http.client's own connect hook (conn._create_connection) with keepalive armed (UPSTREAM_KEEPALIVE 60 s idle, 6 probes 10 s apart) before TLS: a far end that dies while its model is silent fails the read in about two minutes instead of the one-hour read timeout; a live far end answers every probe, so a silent model is never cut. Data the far end never acknowledges is bounded by the kernel's tcp_retries2 (oc.sh net_sysctl).,
# ]
def upstream_socket(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """socket.create_connection with TCP keepalive armed (UPSTREAM_KEEPALIVE): probes a live far end always answers."""
    sock = socket.create_connection(address, timeout, source_address)
    idle, interval, probes = UPSTREAM_KEEPALIVE
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, idle)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, interval)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, probes)
    return sock


# @beacon[
#   id=opc@kimi_429_kind,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Kimi Code's 429 rule read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: provider code first, table words only when no decisive code exists; only transient 429s retry on the short budget while risk-control and account/unrecognized 429s pass at once with x-should-retry false.,
# ]
def kimi_429_kind(body: bytes, encoding: str | None) -> str:
    """Classify a Kimi Code 429 from the shared provider refusal table."""
    return provider_table.proxy_refusal_kind("kimi", 429, _error_text(body, encoding))


# @beacon[
#   id=opc@zai_429_kind,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Z.AI GLM Coding Plan's 429 rule read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: numeric error code first (1302/1305 retry, 1313 fair_use, others account_limit), table words only when no code can be read.,
# ]
def zai_429_kind(body: bytes, encoding: str | None) -> str:
    """Classify a Z.AI GLM Coding Plan 429 from the shared provider refusal table."""
    return provider_table.proxy_refusal_kind("zai", 429, _error_text(body, encoding))


# @beacon[
#   id=opc@go_refusal_kind,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=OpenCode Go's refusal rule read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: typed error/bracket code first, table words when absent; account limits pass at once and capacity retries on the 150-second budget.,
# ]
def go_refusal_kind(status: int, body: bytes, encoding: str | None) -> str:
    """Classify an OpenCode Go error reply from the shared provider refusal table."""
    return provider_table.proxy_refusal_kind("go", status, _error_text(body, encoding))


# @beacon[
#   id=opc@ollama_refusal_kind,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Ollama Cloud errors read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: payment or monthly allowance limits pass at once; queued-slot and capacity refusals retry within 150 seconds; other errors retain status-based handling.,
# ]
def ollama_refusal_kind(status: int, body: bytes, encoding: str | None) -> str:
    """Classify every Ollama error from the shared provider refusal table."""
    return provider_table.proxy_refusal_kind("ollama", status, _error_text(body, encoding))


# @beacon[
#   id=opc@cmdcode_refusal_kind,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Command Code errors read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: provider code first, table words when ambiguous or absent; spent account windows win over upstream throttles.,
# ]
def cmdcode_refusal_kind(status: int, body: bytes, encoding: str | None) -> str:
    """Classify every Command Code error from the shared provider refusal table."""
    return provider_table.proxy_refusal_kind("cmdcode", status, _error_text(body, encoding))


# @beacon[
#   id=opc@opendesign_refusal_kind,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Open Design errors read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: provider code first, table words when absent; spent model windows pass at once and tier capacity retries within 150 seconds.,
# ]
def opendesign_refusal_kind(status: int, body: bytes, encoding: str | None) -> str:
    """Classify Open Design error envelopes from the shared provider refusal table."""
    return provider_table.proxy_refusal_kind("opendesign", status, _error_text(body, encoding))


def body_retry_after(body: bytes, encoding: str | None) -> float | None:
    """Seconds from a provider's declared body retry hint when Retry-After headers were absent."""
    return provider_table.body_retry_after_seconds(_error_text(body, encoding), now=time.time())


def _error_text(body: bytes, encoding: str | None) -> str:
    """An error body's first bytes as lower-case text, decoded by its content-encoding ('' when unreadable)."""
    enc = (encoding or "").strip().lower()
    try:
        if enc in ("", "identity"):
            raw = body
        elif enc in ("gzip", "x-gzip"):
            raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body)
        elif enc == "deflate":
            raw = zlib.decompressobj(zlib.MAX_WBITS if body[:1] == b"\x78" else -zlib.MAX_WBITS).decompress(body)
        else:
            raw = b""
        return raw.decode("utf-8", "replace").lower()
    except zlib.error:
        return ""


def zai_code_of(body: bytes, encoding: str | None) -> str | None:
    """A Z.AI refusal body's own numeric code ('1308' ...), via the shared provider table."""
    return provider_table.extract_provider_code(_error_text(body, encoding), provider="zai", proxy_markers=True)


def go_code_of(status: int, body: bytes, encoding: str | None) -> str | None:
    """The typed marker in an OpenCode Go refusal, via the shared provider table."""
    return provider_table.extract_provider_code(_error_text(body, encoding), provider="go", status=status, proxy_markers=True)


def ollama_code_of(status: int, body: bytes, encoding: str | None) -> str | None:
    """Ollama's own code or table marker, via the shared provider table."""
    return provider_table.extract_provider_code(_error_text(body, encoding), provider="ollama", status=status, proxy_markers=True)


def cmdcode_code_of(status: int, body: bytes, encoding: str | None) -> str | None:
    """Command Code's error code/type or table marker, via the shared provider table."""
    return provider_table.extract_provider_code(_error_text(body, encoding), provider="cmdcode", status=status, proxy_markers=True)


def opendesign_code_of(status: int, body: bytes, encoding: str | None) -> str | None:
    """Open Design's own flat or nested code/type or table marker, via the shared provider table."""
    return provider_table.extract_provider_code(_error_text(body, encoding), provider="opendesign", status=status, proxy_markers=True)


def classify_code(name: str, kind: str | None, status: int | None, body: bytes, encoding: str | None) -> str | None:
    """The provider's own refusal code or typed marker on routes whose body is read."""
    if _route_refusal_mode(name) is not None:
        return provider_table.extract_provider_code(_error_text(body, encoding), provider=name, status=status, proxy_markers=True)
    return None


STOP_SIGN_NOTE = {
    "risk_control": " (concurrent request limit: RISK CONTROL, Dan's stop sign)",
    "fair_use": " (Fair Usage Policy restriction 1313: RISK CONTROL, Dan's stop sign)",
    "gave_up": " (the route's short retry budget is spent: the seat's fallback takes over)",
}


class _Prefixed:
    """A response body whose first bytes were already read (to classify it): those first, then the rest."""

    def __init__(self, head: bytes, resp):
        self.head, self.resp = head, resp

    def read1(self, n: int) -> bytes:
        if self.head:
            out, self.head = self.head, b""
            return out
        return self.resp.read1(n) if hasattr(self.resp, "read1") else self.resp.read(n)


# ------------------------------------------------------------------------------------ retry state

OBSERVATION: ObservationStore | None = None
LISTENER_INODE = None
SOURCE = None


def set_state(witness, **fields) -> None:
    """Retry metadata belongs to this exact exchange/attempt, never a mutable session slot."""
    witness.retry(**fields)


# @beacon[
#   id=opc-proxy@status_payload,
#   slice_labels=opc-opencode-sessions,opc-proxy-plugins,
#   kind=ast,
#   comment=Project published retry, relay, R11 write-error count, missing-owner hold alerts, and observer-coverage facts with this process, listener identity and the three commit-pinned contract versions; status neither reads native files nor waits for enrichment, and an empty stream list is not session-deletion evidence.,
# ]
def status_payload(session: str | None, store=None) -> dict:
    """Cheap process/listener identity, contract versions and published facts, never a disk read or observer join."""
    store = store or OBSERVATION
    state = store.snapshot(session) if store else {
        "schema": 2,
        "streams": [],
        "sessions": {},
        "observation": {"worker_state": "unavailable", "coverage": ["observation_unavailable"]},
    }
    obs = state.get("observation") if isinstance(state.get("observation"), dict) else {}
    return {
        "now": time.time(),
        "pid": os.getpid(),
        "listener_inode": LISTENER_INODE,
        "retry": FEATURES["retry"],
        "schema_versions": schema_versions(),
        "proxy_exchange_write_error": int(obs.get("proxy_exchange_write_error", 0)),
        "held_missing_owner": list(obs.get("held_missing_owner") or []),
        **state,
        "source": SOURCE,
    }


def _new_epoch_id() -> str:
    """Mint one unique proxy worker epoch token (single form only; never carries ':')."""
    return f"e-{uuid.uuid4().hex}"


def _catalog_requested_model(route_name: str, raw_model: Any) -> str | None:
    """Resolve exact '<provider>/<body.model>' catalog form from route + request body JSON model."""
    if not isinstance(raw_model, str) or not raw_model.strip():
        return None
    model_text = raw_model.strip()
    provider = transport_routes.route_providers().get(route_name)
    if provider:
        if model_text.startswith(f"{provider}/"):
            return model_text
        return f"{provider}/{model_text}"
    return model_text


def _extract_wire_account(route_name: str, headers) -> tuple[str | None, str | None]:
    """Read non-secret wire identity from chatgpt-account-id (openai) or x-opencode-credential-id only."""
    if not headers:
        return None, None
    items = headers.items() if hasattr(headers, "items") else headers
    chatgpt_id: str | None = None
    opencode_cred_id: str | None = None
    for key, value in items:
        if not isinstance(value, str):
            continue
        cleaned = value.strip()
        if not cleaned:
            continue
        low = str(key).strip().lower()
        if low == "chatgpt-account-id" and chatgpt_id is None:
            chatgpt_id = cleaned
        elif low == "x-opencode-credential-id" and opencode_cred_id is None:
            opencode_cred_id = cleaned
    if route_name == "openai" and chatgpt_id is not None:
        return chatgpt_id, "chatgpt_account_id"
    if opencode_cred_id is not None:
        return opencode_cred_id, "opencode_credential_id"
    return None, None


def _extract_model_from_obj(obj: Any) -> str | None:
    """Extract first non-empty scalar model string from a JSON response or SSE event object."""
    if not isinstance(obj, dict):
        return None
    for candidate in (
        obj.get("model"),
        (obj.get("response") or {}).get("model") if isinstance(obj.get("response"), dict) else None,
        (obj.get("message") or {}).get("model") if isinstance(obj.get("message"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


class _ResponseModelSniffer:
    """Lightweight non-blocking streaming JSON/SSE extractor for upstream response_model."""

    _MAX_JSON_BYTES = 262144
    _MAX_SSE_LINE_BYTES = 65536

    def __init__(self, content_type: str | None, content_encoding: str | None) -> None:
        self.model: str | None = None
        self._done = False
        ctype = (content_type or "").lower()
        self._sse = "text/event-stream" in ctype
        enc = (content_encoding or "").strip().lower()
        if enc == "gzip":
            self._decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif enc == "deflate":
            self._decoder = zlib.decompressobj()
        else:
            self._decoder = None
        self._buf = bytearray()

    def _consume_sse_line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]" or not payload.startswith(b"{"):
            return
        try:
            obj = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        found = _extract_model_from_obj(obj)
        if found is not None:
            self.model = found
            self._done = True

    def _consume_decoded(self, data: bytes) -> None:
        if not data or self._done:
            return
        if self._sse:
            self._buf.extend(data)
            while True:
                nl = self._buf.find(b"\n")
                if nl < 0:
                    if len(self._buf) > self._MAX_SSE_LINE_BYTES:
                        self._buf.clear()
                    break
                line = bytes(self._buf[:nl]).rstrip(b"\r")
                del self._buf[: nl + 1]
                self._consume_sse_line(line)
                if self._done:
                    self._buf.clear()
                    return
        else:
            remaining = self._MAX_JSON_BYTES - len(self._buf)
            if remaining > 0:
                self._buf.extend(data[:remaining])
            else:
                self._done = True

    def feed(self, chunk: bytes) -> None:
        if self._done or not chunk:
            return
        if self._decoder is not None:
            try:
                data = self._decoder.decompress(chunk, self._MAX_JSON_BYTES)
            except zlib.error:
                self._done = True
                return
        else:
            data = chunk
        self._consume_decoded(data)

    def finish(self) -> None:
        if self._done:
            return
        if self._decoder is not None:
            try:
                tail = self._decoder.flush()
            except zlib.error:
                tail = b""
            if tail:
                self._consume_decoded(tail)
        if self._done or not self._buf:
            return
        if self._sse:
            self._consume_sse_line(bytes(self._buf).rstrip(b"\r"))
        else:
            try:
                obj = json.loads(self._buf.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return
            found = _extract_model_from_obj(obj)
            if found is not None:
                self.model = found
        self._done = True
        self._buf.clear()


def schema_versions() -> dict:
    """The three commit-pinned config contracts this process reads every route, TTL and wire fact from."""
    return {
        "allocator_providers": provider_table.load_provider_data()["schema"],
        "transport_routes": transport_routes.load_routes()["schema"],
        "proxy_wire_contract": WIRE["schema"],
    }


# ------------------------------------------------------------------------------------ transforms

# @beacon[
#   id=auto-beacon@_walk_cache_control-n2is,
#   role=_walk_cache_control,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def _walk_cache_control(obj, path: str, found: list[dict], rewrite) -> None:
    """Find every cache_control dict; when `rewrite` is a TTL string ('5m' | '1h') set it explicitly."""
    if isinstance(obj, dict):
        cc = obj.get("cache_control")
        if isinstance(cc, dict) and cc.get("type") == "ephemeral":
            if rewrite:
                cc["ttl"] = rewrite
            found.append({"where": path, "ttl": cc.get("ttl", "5m")})
        for k, v in obj.items():
            if k != "cache_control":
                _walk_cache_control(v, f"{path}.{k}", found, rewrite)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk_cache_control(v, f"{path}[{i}]", found, rewrite)


def _request_agent(headers) -> str | None:
    """The OpenCode agent header named by config/proxy_wire_contract.json's agent_header (stripped before forwarding)."""
    if not headers:
        return None
    items = headers.items() if hasattr(headers, "items") else headers
    for key, value in items:
        if value is not None and str(key).strip().lower() == AGENT_HEADER:
            cleaned = str(value).strip()
            if cleaned:
                return cleaned
    return None


# @beacon[
#   id=auto-beacon@transform_messages_body-zd5o,
#   role=transform_messages_body,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Rewrites Anthropic /v1/messages cache_control TTLs from config/proxy_wire_contract.json's agent_header (x-oc-agent) and static anthropic_cache_ttl default/overrides; 'off' leaves blocks untouched.,
# ]
def transform_messages_body(body: bytes, headers=None) -> tuple[bytes, dict]:
    """Returns (new_body, summary). Only for /v1/messages JSON. Never raises to the caller."""
    try:
        j = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return body, {"parse": "not-json"}
    if not isinstance(j, dict):
        return body, {"parse": "not-object"}
    agent = _request_agent(headers)
    overrides = FEATURES.get("ttl_overrides") or {}
    effective = overrides[agent] if (agent is not None and agent in overrides) else FEATURES.get("cache_ttl", "5m")
    rewrite = effective if effective in ("5m", "1h") else None
    sysv = j.get("system")
    breakpoints: list[dict] = []
    _walk_cache_control(j.get("system"), "system", breakpoints, rewrite)
    _walk_cache_control(j.get("tools"), "tools", breakpoints, rewrite)
    _walk_cache_control(j.get("messages"), "messages", breakpoints, rewrite)
    msgs = j.get("messages") or []
    last_user = next((m for m in reversed(msgs) if isinstance(m, dict) and m.get("role") == "user"), None)

    def block_sizes(m):
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            return [{"type": "text", "chars": len(c)}]
        out = []
        for b in c or []:
            if isinstance(b, dict):
                t = b.get("type")
                s = b.get("text") if t == "text" else json.dumps(b.get("input") or b.get("content") or "", ensure_ascii=False)
                out.append({"type": t, "chars": len(s) if isinstance(s, str) else 0, "cc": "cache_control" in b})
        return out

    summary = {
        "model": j.get("model"),
        "stream": bool(j.get("stream")),
        "max_tokens": j.get("max_tokens"),
        "system_blocks": (len(sysv) if isinstance(sysv, list) else (1 if sysv else 0)),
        "system_chars": (
            sum(len(b.get("text", "")) for b in sysv if isinstance(b, dict))
            if isinstance(sysv, list)
            else len(sysv or "")
        ),
        "tools": len(j.get("tools") or []),
        "messages": len(msgs),
        "breakpoints": breakpoints,
        "ttl_rewritten": rewrite or False,
        "agent": agent,
        "manager": agent == "manager",
        "conductor": agent == "conductor",
        "last_user_blocks": block_sizes(last_user) if last_user else [],
        "top_level_keys": list(j.keys()),
    }
    if rewrite and breakpoints:
        body = json.dumps(j, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return body, summary


# @beacon[
#   id=auto-beacon@transform_responses_body-k3e7,
#   role=transform_responses_body,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=ChatGPT plan: fold OpenCode V2's configuration_update input items into top-level reasoning.effort,
# ]
def transform_responses_body(body: bytes) -> tuple[bytes, dict]:
    """OpenAI /v1/responses: fold `configuration_update` input items into the top-level `reasoning.effort`."""
    if b"configuration_update" not in body:
        return body, {}
    try:
        j = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return body, {"parse": "not-json"}
    items = j.get("input") if isinstance(j, dict) else None
    if not isinstance(items, list):
        return body, {}
    updates = [it for it in items if isinstance(it, dict) and it.get("type") == "configuration_update"]
    if not updates:
        return body, {}
    effort = next(
        (
            u["reasoning"]["effort"]
            for u in reversed(updates)
            if isinstance(u.get("reasoning"), dict) and isinstance(u["reasoning"].get("effort"), str)
        ),
        None,
    )
    j["input"] = [it for it in items if not (isinstance(it, dict) and it.get("type") == "configuration_update")]
    before = (j.get("reasoning") or {}).get("effort") if isinstance(j.get("reasoning"), dict) else None
    if effort is not None:
        reasoning = j.get("reasoning") if isinstance(j.get("reasoning"), dict) else {}
        reasoning["effort"] = effort
        j["reasoning"] = reasoning
    summary = {"effort_updates_folded": len(updates), "effort_before": before, "effort_after": effort}
    return json.dumps(j, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), summary


# ------------------------------------------------------------------------------------ logging

_log_lock = threading.Lock()


def log_line(rec: dict) -> None:
    if not FEATURES.get("log_summary"):
        return
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with _log_lock:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_ROTATE_BYTES:
                LOG_PATH.replace(LOG_PATH.with_suffix(".jsonl.1"))
            with LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[proxy] log failed: {e}", file=sys.stderr)


def dump_body(ts: str, body: bytes) -> None:
    if not FEATURES.get("dump_bodies"):
        return
    try:
        DUMP_DIR.mkdir(parents=True, exist_ok=True)
        (DUMP_DIR / f"{ts}.json").write_bytes(body)
    except OSError as e:
        print(f"[proxy] dump failed: {e}", file=sys.stderr)


# ------------------------------------------------------------------------------------ the relay

# @beacon[
#   id=auto-beacon@Relay-8h6p,
#   role=Relay,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The sole model-response reader and retry owner forwards unchanged bytes then hands them off; actual relay endings publish independently of parsing or native progress. Kimi and Z.AI classify 429s; Go Ollama Command Code and Open Design classify every error: account limits pass at once and capacity retries within each route's budget then passes with x-should-retry false. Each read body's own code or marker lands in refusal_code for the usage database. Upstream sockets carry TCP keepalive (upstream_socket).,
# ]
class Relay(BaseHTTPRequestHandler):
    """Own transport/retries only; accounting is an unawaited hand-off after each write attempt."""
    protocol_version = "HTTP/1.1"
    server_version = "oc-payload-proxy/2.0"

    def log_message(self, fmt, *args):
        pass

    def _client_gone(self) -> bool:
        """Poll even high descriptors; OpenCode has hung up when a readable socket peeks EOF."""
        try:
            if not _readable(self.connection, 0):
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _send_plain(self, code: int, reason: str, payload: bytes, ctype: str = "text/plain") -> None:
        self.send_response(code, reason)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def _status_endpoint(self) -> None:
        q = parse_qs(urlsplit(self.path).query)
        payload = json.dumps(
            status_payload((q.get("session") or [None])[0], self.server.observation_store),
            ensure_ascii=False,
        ).encode("utf-8")
        self._send_plain(200, "OK", payload, "application/json")
        self.close_connection = True

    def _r11_report_error(self, observer, op: str, exchange_id: str, exc: BaseException) -> None:
        if observer is not None and hasattr(observer, "record_proxy_exchange_write_error"):
            observer.record_proxy_exchange_write_error()
        print(
            f"[proxy] R11 proxy_exchanges {op} failed for {exchange_id}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )

    def _r11_record_forwarded(
        self,
        observer,
        *,
        exchange_id: str,
        session_id: str | None,
        route: str,
        requested_model: str | None,
        wire_account_id: str | None,
        wire_account_kind: str | None,
    ) -> bool:
        store = getattr(self.server, "proxy_exchange_store", None)
        if store is None:
            if getattr(self.server, "proxy_exchange_store_required", False):
                self._r11_report_error(
                    observer,
                    "record_forwarded",
                    exchange_id,
                    StoreError("engine store unavailable on worker"),
                )
            return False
        try:
            ProxyStore.record_forwarded(
                store,
                exchange_id=exchange_id,
                session_id=session_id,
                route=route,
                requested_model=requested_model,
                wire_account_id=wire_account_id,
                wire_account_kind=wire_account_kind,
            )
            return True
        except (OSError, sqlite3.Error, StoreError, StateRefused, LookupError, ValueError) as exc:
            self._r11_report_error(observer, "record_forwarded", exchange_id, exc)
            return False

    def _r11_complete_exchange(
        self,
        observer,
        *,
        exchange_id: str,
        http_status: int,
        stream_outcome: str,
        response_model: str | None,
    ) -> None:
        store = getattr(self.server, "proxy_exchange_store", None)
        if store is None:
            return
        try:
            ProxyStore.complete_exchange(
                store,
                exchange_id=exchange_id,
                http_status=http_status,
                stream_outcome=stream_outcome,
                response_model=response_model,
            )
        except (OSError, sqlite3.Error, StoreError, StateRefused, LookupError, ValueError) as exc:
            self._r11_report_error(observer, "complete_exchange", exchange_id, exc)

    def _r11_fail_exchange(self, observer, *, exchange_id: str, error_type: str) -> None:
        store = getattr(self.server, "proxy_exchange_store", None)
        if store is None:
            return
        try:
            ProxyStore.fail_exchange(
                store,
                exchange_id=exchange_id,
                error_type=error_type,
            )
        except (OSError, sqlite3.Error, StoreError, StateRefused, LookupError, ValueError) as exc:
            self._r11_report_error(observer, "fail_exchange", exchange_id, exc)

    # @beacon[
    #   id=opc-proxy@Relay._forward,
    #   slice_labels=opc-opencode-sessions,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Attribute each exchange by x-opencode-session-id (NULL in R11 proxy_exchanges when absent) while forwarding cache-affinity session-id unchanged; write one R11 proxy_exchanges row per upstream attempt (<epoch>:<seq>:<attempt>) with non-blocking response_model sniffing and loud stderr+status counter on write error without blocking relay; strip hop-by-hop, agent_header, legacy headers, and private prefixes (including x-opencode-credential-id) before forwarding.,
    # ]
    def _forward(self):
        """Existing pre-byte retry loop and transparent relay, with per-attempt R11 exchange records and transport witnesses."""
        if self.command == "GET" and self.path.split("?")[0] == "/_proxy/status":
            return self._status_endpoint()
        t0 = time.time()
        ts = time.strftime("%Y%m%dT%H%M%S") + f"{int((t0 % 1) * 1000):03d}"
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        original_body = body
        name, origin, up_path = route(self.path)
        upstream = urlsplit(origin)
        refusal_mode = _route_refusal_mode(name)
        summary: dict = {"route": name}
        if name == "anthropic" and self.command == "POST" and up_path.startswith("/v1/messages") and body:
            dump_body(ts, body)
            body, more = transform_messages_body(body, self.headers)
            summary.update(more)
        elif (
            name == "openai"
            and self.command == "POST"
            and up_path.startswith("/v1/responses")
            and body
            and FEATURES.get("fold_effort_updates")
            and not self.headers.get("Content-Encoding")
        ):
            body, more = transform_responses_body(body)
            summary.update(more)
        if body and "model" not in summary:
            try:
                j = json.loads(body.decode("utf-8"))
                summary["model"] = j.get("model")
                if refusal_mode is not None:
                    summary["reasoning_effort"] = j.get("reasoning_effort")
                    summary["prompt_cache_key"] = bool(j.get("prompt_cache_key"))
                    if name == "zai":
                        summary["thinking"] = j.get("thinking")
            except (UnicodeDecodeError, ValueError, AttributeError):
                pass
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP
            and k.lower() != AGENT_HEADER
            and k.lower() not in LEGACY_STRIP_HEADERS
            and not k.lower().startswith(PRIVATE_HEADER_PREFIXES)
            and not observation_header(k)
        }
        headers["Host"] = upstream.netloc
        if body:
            headers["Content-Length"] = str(len(body))
        summary["user_agent"] = next((v for k, v in headers.items() if k.lower() == "user-agent"), None)
        raw_sess = self.headers.get("x-opencode-session-id")
        exchange_session = (
            raw_sess.strip()
            if isinstance(raw_sess, str) and raw_sess.strip() and raw_sess.strip() != "-"
            else None
        )
        sess = exchange_session or "-"
        requested_model = _catalog_requested_model(name, summary.get("model"))
        wire_account_id, wire_account_kind = _extract_wire_account(name, self.headers)
        observer = self.server.observation_store
        witness = observer.open_exchange(
            headers=self.headers,
            session=sess,
            route=name,
            model=summary.get("model"),
            original_body=original_body,
            started_at_ms=int(t0 * 1000),
            path=self.path.split("?")[0],
        )
        cfg = FEATURES["retry"]
        retryable = {int(s) for s in cfg.get("statuses") or []}
        max_retries = int(cfg.get("max_retries", 0)) if cfg.get("enabled") else 0
        status_retries = min(max_retries, int((cfg.get("route_max_retries") or {}).get(name, max_retries)))
        budget_s = (cfg.get("route_retry_budget_s") or {}).get(name)
        conn_cls = HTTPSConnection if upstream.scheme == "https" else HTTPConnection
        status = None
        attempt_status = None
        attempt = 0
        attempt_exchange_id: str | None = None
        attempt_recorded = False
        attempt_closed = False
        sniffer: _ResponseModelSniffer | None = None
        conn = None
        history: list = []
        head = b""
        stop = None
        edge = "connect"
        upstream_eof = False
        terminator_written = False
        try:
            while True:
                attempt += 1
                witness.attempt(attempt)
                attempt_exchange_id = f"{witness.base['exchange_id']}:{attempt}"
                attempt_status = None
                attempt_closed = False
                sniffer = None
                attempt_recorded = self._r11_record_forwarded(
                    observer,
                    exchange_id=attempt_exchange_id,
                    session_id=exchange_session,
                    route=name,
                    requested_model=requested_model,
                    wire_account_id=wire_account_id,
                    wire_account_kind=wire_account_kind,
                )
                conn = conn_cls(
                    upstream.hostname,
                    upstream.port,
                    timeout=UPSTREAM_TIMEOUT_S,
                    **({"context": ssl.create_default_context()} if upstream.scheme == "https" else {}),
                )
                conn._create_connection = upstream_socket
                err = None
                resp = None
                head = b""
                stop = None
                kind = None
                try:
                    conn.request(self.command, up_path, body=body or None, headers=headers)
                    resp = conn.getresponse()
                except Exception as e:  # noqa: BLE001
                    err = e
                code = resp.status if resp is not None else None
                attempt_status = code
                encoding = None
                resp_ctype = None
                if resp is not None:
                    witness.response(code, resp.getheaders())
                    resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                    encoding = resp_hdrs.get("content-encoding")
                    resp_ctype = resp_hdrs.get("content-type")
                if err is not None and attempt_recorded and not attempt_closed:
                    self._r11_fail_exchange(
                        observer,
                        exchange_id=attempt_exchange_id,
                        error_type=type(err).__name__,
                    )
                    attempt_closed = True
                if refusal_mode == "429_only" and code == 429:
                    head = resp.read(KIMI_429_PEEK)
                    kind = provider_table.proxy_refusal_kind(name, 429, _error_text(head, encoding))
                    summary[f"{name}_429"] = kind
                    refusal_code = classify_code(name, kind, code, head, encoding)
                    if refusal_code:
                        summary["refusal_code"] = refusal_code
                    if kind != "transient":
                        stop = kind
                elif refusal_mode == "all_errors" and code is not None and code >= 400:
                    head = resp.read(KIMI_429_PEEK)
                    kind = provider_table.proxy_refusal_kind(name, code, _error_text(head, encoding))
                    summary[f"{name}_refusal"] = kind
                    refusal_code = classify_code(name, kind, code, head, encoding)
                    if refusal_code:
                        summary["refusal_code"] = refusal_code
                    if kind == "account_limit":
                        stop = kind
                failed = err is not None or (stop is None and (code in retryable or kind == "capacity"))
                retry_after = None
                if failed and resp is not None:
                    retry_after = parse_retry_after(resp.getheaders())
                    if retry_after is None and head and refusal_mode == "all_errors":
                        retry_after = body_retry_after(head, encoding)
                wait = backoff_s(attempt, cfg, retry_after) if failed else 0.0
                limit = max_retries if err is not None else status_retries
                in_budget = err is not None or budget_s is None or time.time() - t0 + wait <= float(budget_s)
                if failed and attempt <= limit and in_budget:
                    if resp is not None:
                        tail = b""
                        eof_clean = False
                        try:
                            tail = resp.read(2000)
                            if resp.isclosed():
                                eof_clean = True
                            elif len(tail) < 2000:
                                eof_clean = resp.read(1) == b""
                        except OSError:
                            eof_clean = False
                        retried_sniffer = _ResponseModelSniffer(resp_ctype, encoding)
                        if head:
                            retried_sniffer.feed(head)
                        if tail:
                            retried_sniffer.feed(tail)
                        retried_sniffer.finish()
                        if attempt_recorded and not attempt_closed:
                            self._r11_complete_exchange(
                                observer,
                                exchange_id=attempt_exchange_id,
                                http_status=code,
                                stream_outcome="normal_end" if eof_clean else "unknown",
                                response_model=retried_sniffer.model,
                            )
                            attempt_closed = True
                    conn.close()
                    history.append({
                        "status": code,
                        "error": repr(err) if err else None,
                        "wait_s": round(wait, 1),
                        "exchange_id": witness.base["exchange_id"],
                        "proxy_attempt": attempt,
                    })
                    set_state(
                        witness,
                        phase="backoff",
                        route=name,
                        model=summary.get("model"),
                        attempt=attempt,
                        max_retries=limit,
                        last_status=code,
                        last_error=(type(err).__name__ if err else "upstream_status"),
                        next_try_at=time.time() + wait,
                        started_at=t0,
                    )
                    print(
                        f"[proxy] {name} {summary.get('model')} session={sess} -> {code or repr(err)}; retry "
                        f"{attempt}/{limit} in {wait:.0f}s",
                        flush=True,
                    )
                    deadline = time.time() + wait
                    while time.time() < deadline:
                        if self._client_gone():
                            summary["client_gone"] = True
                            set_state(witness, phase="abandoned", next_try_at=None)
                            witness.end("unknown", delivery="not_forwarded")
                            return
                        time.sleep(min(1.0, max(0.0, deadline - time.time())))
                    continue
                if err is not None:
                    raise err
                if failed and refusal_mode == "all_errors":
                    stop = "gave_up"
                break
            status = resp.status
            sniffer = _ResponseModelSniffer(resp_ctype, encoding)
            if history:
                set_state(
                    witness,
                    phase=("gave_up" if status in retryable or stop else "recovered"),
                    route=name,
                    model=summary.get("model"),
                    attempt=attempt,
                    max_retries=status_retries,
                    last_status=status,
                    next_try_at=None,
                )
            if refusal_mode == "429_only":
                summary[f"{name}_headers"] = {
                    k.lower(): v
                    for k, v in resp.getheaders()
                    if any(w in k.lower() for w in ("limit", "quota", "usage", "remaining", "reset"))
                }
                summary[f"{name}_header_names"] = sorted({k.lower() for k, _ in resp.getheaders()})
            if stop:
                print(
                    f"[proxy] {name} {summary.get('model')} session={sess} -> {status} {stop}{STOP_SIGN_NOTE.get(stop, '')}; "
                    f"passed to OpenCode at once, not retried (x-should-retry: false)",
                    flush=True,
                )
            reader = _Prefixed(head, resp) if head else resp
            edge = "headers"
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() in HOP_BY_HOP or k.lower() == "content-length" or (stop and k.lower() == "x-should-retry"):
                    continue
                self.send_header(k, v)
            if stop:
                self.send_header("x-should-retry", "false")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                edge = "read"
                chunk = reader.read1(65536) if hasattr(reader, "read1") else reader.read(4096)
                if not chunk:
                    upstream_eof = True
                    break
                sniffer.feed(chunk)
                edge = "write"
                try:
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
                except Exception:
                    witness.chunk(chunk, False)
                    raise
                witness.chunk(chunk, True)
            edge = "terminator_write"
            self.wfile.write(b"0\r\n\r\n")
            terminator_written = True
            edge = "terminator_flush"
            self.wfile.flush()
            witness.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
            sniffer.finish()
            if attempt_recorded and not attempt_closed and attempt_exchange_id is not None:
                self._r11_complete_exchange(
                    observer,
                    exchange_id=attempt_exchange_id,
                    http_status=status,
                    stream_outcome="normal_end",
                    response_model=sniffer.model,
                )
                attempt_closed = True
        except Exception as e:  # noqa: BLE001
            if attempt_recorded and not attempt_closed and attempt_exchange_id is not None:
                seen_status = status if status is not None else attempt_status
                if seen_status is not None:
                    if sniffer is not None:
                        sniffer.finish()
                    outcome = (
                        "read_error"
                        if edge in ("read", "connect")
                        else (
                            "write_error"
                            if edge in ("headers", "write", "terminator_write", "terminator_flush")
                            else "unknown"
                        )
                    )
                    self._r11_complete_exchange(
                        observer,
                        exchange_id=attempt_exchange_id,
                        http_status=seen_status,
                        stream_outcome=outcome,
                        response_model=sniffer.model if sniffer is not None else None,
                    )
                else:
                    self._r11_fail_exchange(
                        observer,
                        exchange_id=attempt_exchange_id,
                        error_type=type(e).__name__,
                    )
                attempt_closed = True
            witness.end(
                "read_error" if edge in ("read", "connect") else "write_error",
                upstream_eof=upstream_eof,
                read_error=type(e).__name__ if edge in ("read", "connect") else None,
                write_error=type(e).__name__ if edge not in ("read", "connect") else None,
                terminator_written=terminator_written,
                terminator_flushed=False,
                delivery="unknown" if edge not in ("read", "connect") else witness.cell["delivery"],
            )
            summary["relay_error"] = repr(e)
            if history:
                set_state(witness, phase="gave_up", last_error=type(e).__name__, next_try_at=None)
            try:
                if status is None:
                    self._send_plain(502, "proxy relay failed", f"oc_payload_proxy: upstream relay failed: {e!r}".encode())
            except OSError:
                pass
        finally:
            if conn is not None:
                conn.close()
            self.close_connection = True
            rec = {
                "ts": ts,
                "method": self.command,
                "path": self.path.split("?")[0],
                "status": status,
                "ms": int((time.time() - t0) * 1000),
                "req_bytes": len(body),
                "session": sess,
                "schema": 2,
                "exchange_id": witness.base["exchange_id"],
                "proxy_attempt": attempt,
                "call_id": witness.base["call_id"],
                "proxy_epoch": observer.epoch,
                "source": "proxy",
                "observation_seq": witness.cell["observation_seq"],
                "observed_at_ms": witness.cell["observed_at_ms"],
            }
            if history:
                rec["retries"] = history
            rec.update(summary)
            log_line(rec)

    do_POST = _forward
    do_GET = _forward
    do_DELETE = _forward
    do_PUT = _forward


# @beacon[
#   id=opc-proxy@HandoffServer,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-proxy-plugins,
#   kind=ast,
#   comment=Accepts on a supervisor-inherited listener socket, counts admitted connections before dispatch, closes its listener copy first on stop, and drains admitted handlers on its own condition with no quiet glance or deadline.,
# ]
class HandoffServer(ThreadingHTTPServer):
    """Accepted sockets outlive listener retirement; drain closes listener first and waits with no deadline."""
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler, *, listener=None):
        self.drain_condition = threading.Condition()
        self.active_connections = 0
        if listener is None:
            super().__init__(address, handler)
        else:
            super().__init__(address, handler, bind_and_activate=False)
            self.socket.close()
            self.socket = listener
            self.server_address = listener.getsockname()
            self.server_name, self.server_port = self.server_address[:2]
        self.socket.setblocking(False)

    def get_request(self):
        request, address = self.socket.accept()
        request.setblocking(True)
        return request, address

    def process_request(self, request, client_address):
        with self.drain_condition:
            self.active_connections += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_done()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_done()

    def _connection_done(self):
        with self.drain_condition:
            self.active_connections -= 1
            self.drain_condition.notify_all()

    def close_listener(self):
        """Close this worker's copy of the listening socket; never call accept again."""
        self.server_close()

    def drain(self):
        """Close listener copy if still open, then wait on drain_condition until every admitted handler finishes."""
        self.close_listener()
        with self.drain_condition:
            while self.active_connections > 0:
                self.drain_condition.wait()


# ------------------------------------------------------------------------------------ supervisor record & systemd helpers

def sd_notify(message: str, *, notify_socket: str | None = None) -> bool:
    """Send one systemd readiness/reload datagram to NOTIFY_SOCKET; returns False when unset."""
    addr = os.environ.get("NOTIFY_SOCKET") if notify_socket is None else notify_socket
    if not addr:
        return False
    target = "\0" + addr[1:] if addr.startswith("@") else addr
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(message.encode("utf-8"), target)
    return True


def _monotonic_usec() -> int:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1000


def write_supervisor_record(state_dir: Path, payload: dict[str, Any]) -> Path:
    """Write supervisor.json atomically (temp file, flush, fsync, os.replace)."""
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = root / SUPERVISOR_RECORD_NAME
    tmp = root / f".{SUPERVISOR_RECORD_NAME}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def systemd_invocation_id(*, unit: str = UNIT_NAME, run=subprocess.run) -> str | None:
    """Read systemd's current InvocationID for oc-payload-proxy.service; None when inactive or unreadable."""
    try:
        completed = run(
            ["systemctl", "show", "-p", "InvocationID", "--value", unit],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    value = (completed.stdout or "").strip()
    if not value or set(value) == {"0"}:
        return None
    return value


def read_current_supervisor_record(
    state_dir: Path,
    *,
    current_invocation_id: str | None = None,
    invocation_reader=None,
) -> tuple[str, dict[str, Any] | None]:
    """Read supervisor.json ONLY when it matches systemd's current InvocationID; else ('record_not_current', None)."""
    inv = current_invocation_id
    if inv is None:
        inv = (invocation_reader or systemd_invocation_id)()
    if not isinstance(inv, str) or not inv.strip():
        return ("record_not_current", None)
    path = Path(state_dir) / SUPERVISOR_RECORD_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ("record_not_current", None)
    if not isinstance(data, dict) or data.get("invocation_id") != inv.strip():
        return ("record_not_current", None)
    return ("current", data)


def worker_liveness_rows(record: dict[str, Any], *, process_reader=read_process) -> list[dict[str, Any]]:
    """Pair each recorded worker in supervisor.json with I-9 read_process liveness at the read."""
    rows: list[dict[str, Any]] = []
    for worker in record.get("workers") or []:
        if not isinstance(worker, dict):
            continue
        witness = worker.get("witness") if isinstance(worker.get("witness"), dict) else {}
        liveness = process_reader(witness.get("pid"), witness.get("pid_start"), witness.get("boot_id"))
        rows.append({
            "epoch": worker.get("epoch"),
            "pid": witness.get("pid"),
            "commit": worker.get("commit"),
            "started_for": worker.get("started_for"),
            "recorded_state": worker.get("state"),
            "liveness": liveness,
        })
    return rows


def evaluate_reload_report(
    *,
    invocation_before: str | None,
    record_before: dict[str, Any] | None,
    reload_returncode: int,
    reload_detail: str = "",
    invocation_after: str | None,
    state_dir: Path,
    process_reader=read_process,
) -> tuple[int, dict[str, Any], list[str]]:
    """Evaluate one `systemctl reload oc-payload-proxy.service` from systemd facts + current supervisor.json."""
    if reload_returncode != 0:
        msg = f"systemctl reload failed (exit {reload_returncode})"
        if reload_detail:
            msg = f"{msg}: {reload_detail}"
        return reload_returncode, {"outcome": "systemd_reload_failed", "workers": []}, [msg]
    if invocation_before and invocation_after != invocation_before:
        return (
            1,
            {
                "outcome": "cold_restart",
                "invocation_before": invocation_before,
                "invocation_after": invocation_after,
                "workers": [],
            },
            [f"cold restart: admitted streams lost (invocation {invocation_before} -> {invocation_after or 'none'})"],
        )
    status, record_after = read_current_supervisor_record(state_dir, current_invocation_id=invocation_after)
    if status != "current" or record_after is None:
        return (
            1,
            {"outcome": "record_not_current", "invocation_after": invocation_after, "workers": []},
            [f"record_not_current: supervisor.json does not match systemd InvocationID {invocation_after or '(none)'}"],
        )
    workers = worker_liveness_rows(record_after, process_reader=process_reader)
    r0 = record_before.get("reload_seq") if isinstance(record_before, dict) else None
    r1 = record_after.get("reload_seq")
    last_reload = record_after.get("last_reload") if isinstance(record_after.get("last_reload"), dict) else None
    lines: list[str] = []
    if isinstance(r1, int) and (r0 is None or r1 > r0) and last_reload is not None:
        rstate = last_reload.get("state")
        if rstate == "handed_over":
            rc = 0
            outcome = "handed_over"
            commit = last_reload.get("commit") or "unbound"
            lines.append(f"handed over to epoch {last_reload.get('epoch')}, commit {commit}")
        elif rstate == "not_handed_over":
            rc = 1
            outcome = "not_handed_over"
            reason = last_reload.get("reason") or "successor_failed"
            lines.append(f"not_handed_over: {reason}")
        else:
            rc = 1
            outcome = "not_known"
            lines.append(f"reload outcome not known (state={rstate!r})")
    else:
        rc = 1
        outcome = "not_known"
        lines.append(f"reload outcome not known (reload_seq {r0!r} -> {r1!r})")
    for row in workers:
        lines.append(
            f"  worker epoch={row['epoch']} pid={row['pid']} recorded={row['recorded_state']} "
            f"liveness={row['liveness']} commit={row['commit'] or 'unbound'}"
        )
    return rc, {"outcome": outcome, "reload": last_reload, "workers": workers}, lines


# ------------------------------------------------------------------------------------ simple supervisor & worker

def _write_pipe_message(stream, payload: dict[str, Any]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    stream.flush()


def _read_pipe_message(stream) -> dict[str, Any] | None:
    line = stream.readline()
    if not line:
        return None
    try:
        parsed = json.loads(line)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _bind_listener(bind: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind, port))
    sock.listen(128)
    sock.setblocking(False)
    return sock


def _default_entry_resolver(relative_path: str) -> Path:
    return published_source.stable_entry(relative_path, origin=__file__)


def _worker_argv(
    entry_path: Path,
    worker_args: list[str],
    *,
    use_source_entry: bool = True,
) -> list[str]:
    source_entry = entry_path.parent.parent / "scripts" / "source_entry.sh"
    if (
        use_source_entry
        and entry_path.name == "oc_payload_proxy.py"
        and entry_path.parent.name == "proxy"
        and source_entry.is_file()
    ):
        return ["/bin/bash", str(source_entry), "--python-isolated", "proxy/oc_payload_proxy.py", "--", *worker_args]
    return [sys.executable, str(entry_path), *worker_args]


def _close_quiet(obj) -> None:
    if obj is None:
        return
    try:
        obj.close()
    except OSError:
        pass


class _WorkerHandle:
    def __init__(self, *, epoch: str, proc: subprocess.Popen, witness: dict[str, Any] | None,
                 started_for: str, cmd_w, ack_r, state: str = "starting", commit: str | None = None,
                 created_at: str | None = None):
        self.epoch = epoch
        self.proc = proc
        self.witness = witness
        self.started_for = started_for
        self.cmd_w = cmd_w
        self.ack_r = ack_r
        self.state = state
        self.commit = commit
        self.created_at = created_at or utc_now_iso()

    def to_record(self) -> dict[str, Any]:
        return {
            "epoch": self.epoch,
            "created_at": self.created_at,
            "witness": self.witness,
            "commit": self.commit,
            "started_for": self.started_for,
            "state": self.state,
        }

    def close_pipes(self) -> None:
        _close_quiet(self.cmd_w)
        _close_quiet(self.ack_r)
        self.cmd_w = None
        self.ack_r = None


class _ProxyControl:
    """Resident listener owner and simple SIGHUP warm-handoff loop (no crash state machine)."""

    def __init__(
        self,
        *,
        bind: str,
        port: int,
        state_dir: Path,
        upstream: str | None = None,
        engine_db: Path | None = None,
        invocation_id: str | None = None,
        notify=None,
        entry_resolver=None,
        spawn_worker=None,
        use_source_entry: bool = True,
        listener: socket.socket | None = None,
    ) -> None:
        self.bind = bind
        self.port = port
        self.state_dir = Path(state_dir)
        self.upstream = upstream
        self.engine_db = Path(engine_db) if engine_db is not None else None
        self.invocation_id = (
            os.environ.get("INVOCATION_ID") or f"local-{os.getpid()}"
            if invocation_id is None
            else invocation_id
        )
        self.notify = sd_notify if notify is None else notify
        self.entry_resolver = _default_entry_resolver if entry_resolver is None else entry_resolver
        self.spawn_worker = spawn_worker
        self.use_source_entry = use_source_entry
        self.listener = listener if listener is not None else _bind_listener(bind, port)
        self.port = self.listener.getsockname()[1]
        self.supervisor_witness = capture_witness(os.getpid())
        self.epoch_seq = 0
        self.reload_seq = 0
        self.reloads: dict[str, dict[str, Any]] = {}
        self.last_reload: dict[str, Any] | None = None
        self.active: _WorkerHandle | None = None
        self.starting: _WorkerHandle | None = None
        self.draining: list[_WorkerHandle] = []

    def _record_payload(self) -> dict[str, Any]:
        workers: list[dict[str, Any]] = []
        if self.active is not None:
            workers.append(self.active.to_record())
        if self.starting is not None:
            workers.append(self.starting.to_record())
        for drainer in self.draining:
            workers.append(drainer.to_record())
        return {
            "schema": 1,
            "invocation_id": self.invocation_id,
            "supervisor": self.supervisor_witness,
            "bind": self.bind,
            "port": self.port,
            "reload_seq": self.reload_seq,
            "last_reload": self.last_reload,
            "reloads": self.reloads,
            "workers": workers,
        }

    def persist_record(self) -> Path:
        return write_supervisor_record(self.state_dir, self._record_payload())

    def _spawn(self, *, started_for: str) -> _WorkerHandle:
        self.epoch_seq += 1
        epoch = _new_epoch_id()
        created_at = utc_now_iso()
        cmd_r, cmd_w = os.pipe()
        ack_r, ack_w = os.pipe()
        listener_fd = self.listener.fileno()
        entry_path = Path(self.entry_resolver("proxy/oc_payload_proxy.py"))
        worker_args = [
            "worker",
            "--listener-fd", str(listener_fd),
            "--cmd-fd", str(cmd_r),
            "--ack-fd", str(ack_w),
            "--epoch", epoch,
            "--started-for", started_for,
            "--bind", self.bind,
            "--port", str(self.port),
            "--state-dir", str(self.state_dir),
            # The invocation this worker serves, the value supervisor.json carries: an activation keeps it across
            # reloads, so the worker's observation never re-reads it from systemctl.
            "--invocation-id", self.invocation_id,
        ]
        if self.upstream:
            worker_args.extend(["--upstream", self.upstream])
        if self.engine_db is not None:
            worker_args.extend(["--engine-db", str(self.engine_db)])
        argv = _worker_argv(entry_path, worker_args, use_source_entry=self.use_source_entry)
        try:
            if self.spawn_worker is not None:
                proc = self.spawn_worker(
                    entry_path=entry_path,
                    argv=argv,
                    pass_fds=(listener_fd, cmd_r, ack_w),
                    epoch=epoch,
                    started_for=started_for,
                )
            else:
                proc = subprocess.Popen(
                    argv,
                    pass_fds=(listener_fd, cmd_r, ack_w),
                    close_fds=True,
                )
        except Exception:
            os.close(cmd_r)
            os.close(cmd_w)
            os.close(ack_r)
            os.close(ack_w)
            raise
        os.close(cmd_r)
        os.close(ack_w)
        cmd_stream = os.fdopen(cmd_w, "w", encoding="utf-8", buffering=1)
        ack_stream = os.fdopen(ack_r, "r", encoding="utf-8", buffering=1)
        witness = capture_witness(proc.pid)
        return _WorkerHandle(
            epoch=epoch,
            proc=proc,
            witness=witness,
            started_for=started_for,
            cmd_w=cmd_stream,
            ack_r=ack_stream,
            state="starting",
            created_at=created_at,
        )

    def start(self) -> bool:
        """Spawn the initial worker generation, wait for ready -> go -> accepting, then send READY=1."""
        worker = self._spawn(started_for="start")
        self.starting = worker
        self.persist_record()
        ready = _read_pipe_message(worker.ack_r)
        if not ready or ready.get("type") != "ready":
            worker.close_pipes()
            worker.proc.wait()
            self.starting = None
            self.persist_record()
            return False
        worker.commit = ready.get("commit") if isinstance(ready.get("commit"), str) else None
        try:
            _write_pipe_message(worker.cmd_w, {"type": "go"})
        except OSError:
            worker.close_pipes()
            worker.proc.wait()
            self.starting = None
            self.persist_record()
            return False
        accepting = _read_pipe_message(worker.ack_r)
        if not accepting or accepting.get("type") != "accepting":
            worker.close_pipes()
            worker.proc.wait()
            self.starting = None
            self.persist_record()
            return False
        worker.state = "accepting"
        self.starting = None
        self.active = worker
        self.persist_record()
        self.notify("READY=1")
        return True

    def reap_drainers(self) -> bool:
        """Reap any exited draining workers and update supervisor.json if the list changed."""
        kept: list[_WorkerHandle] = []
        changed = False
        for drainer in self.draining:
            if drainer.proc.poll() is not None:
                drainer.close_pipes()
                changed = True
            else:
                kept.append(drainer)
        if changed:
            self.draining = kept
            self.persist_record()
        return changed

    def reload(self) -> bool:
        """Simple SIGHUP warm handoff: failed successor leaves predecessor serving and records not_handed_over."""
        self.reap_drainers()
        self.reload_seq += 1
        seq = self.reload_seq
        entry: dict[str, Any] = {
            "seq": seq,
            "state": "pending",
            "epoch": None,
            "commit": None,
            "reason": None,
        }
        self.reloads[str(seq)] = entry
        self.last_reload = entry
        self.persist_record()
        self.notify(f"RELOADING=1\nMONOTONIC_USEC={_monotonic_usec()}")

        try:
            successor = self._spawn(started_for=f"reload:{seq}")
        except OSError as exc:
            entry["state"] = "not_handed_over"
            entry["reason"] = f"spawn_failed:{type(exc).__name__}"
            self.persist_record()
            self.notify("READY=1")
            return False

        self.starting = successor
        self.persist_record()

        ready = _read_pipe_message(successor.ack_r)
        if not ready or ready.get("type") != "ready":
            successor.close_pipes()
            successor.proc.wait()
            self.starting = None
            entry["state"] = "not_handed_over"
            entry["reason"] = "successor_exited_before_ready"
            self.persist_record()
            self.notify("READY=1")
            return False

        successor.commit = ready.get("commit") if isinstance(ready.get("commit"), str) else None
        try:
            _write_pipe_message(successor.cmd_w, {"type": "go"})
        except OSError:
            successor.close_pipes()
            successor.proc.wait()
            self.starting = None
            entry["state"] = "not_handed_over"
            entry["reason"] = "successor_cmd_write_failed"
            self.persist_record()
            self.notify("READY=1")
            return False

        accepting = _read_pipe_message(successor.ack_r)
        if not accepting or accepting.get("type") != "accepting":
            successor.close_pipes()
            successor.proc.wait()
            self.starting = None
            entry["state"] = "not_handed_over"
            entry["reason"] = "successor_exited_before_accepting"
            self.persist_record()
            self.notify("READY=1")
            return False

        # Successor is accepting: hand over from predecessor (which closes its listener copy before draining).
        predecessor = self.active
        successor.state = "accepting"
        self.starting = None
        self.active = successor
        if predecessor is not None:
            try:
                _write_pipe_message(predecessor.cmd_w, {"type": "stop"})
            except OSError:
                pass
            _read_pipe_message(predecessor.ack_r)  # expects {"type": "stopped"} or EOF if already exited
            predecessor.close_pipes()
            if predecessor.proc.poll() is None:
                predecessor.state = "draining"
                self.draining.append(predecessor)

        entry["state"] = "handed_over"
        entry["epoch"] = successor.epoch
        entry["commit"] = successor.commit
        entry["reason"] = None
        self.persist_record()
        self.notify("READY=1")
        return True

    def close(self) -> None:
        if self.active is not None:
            self.active.close_pipes()
        if self.starting is not None:
            self.starting.close_pipes()
        for drainer in self.draining:
            drainer.close_pipes()
        try:
            self.listener.close()
        except OSError:
            pass


# @beacon[
#   id=opc-proxy@supervise,
#   slice_labels=opc-proxy-plugins,opc-opencode-sessions,
#   kind=ast,
#   comment=Resident main process for oc-payload-proxy.service (Type=notify-reload): binds the listening socket once, spawns worker generations through published_source.stable_entry('proxy/oc_payload_proxy.py') via pass_fds, runs simple SIGHUP warm handoff (failed successor leaves predecessor serving and records not_handed_over), writes atomic supervisor.json with INVOCATION_ID and whole I-9 witnesses, and keeps SIGTERM default action.,
# ]
def supervise(
    *,
    bind: str = "127.0.0.1",
    port: int | None = None,
    state_dir: Path | None = None,
    upstream: str | None = None,
    engine_db: Path | None = None,
    invocation_id: str | None = None,
    notify=None,
    entry_resolver=None,
    spawn_worker=None,
    use_source_entry: bool = True,
) -> int:
    """Run the resident payload-proxy supervisor until stopped (SIGTERM SIG_DFL) or active worker death."""
    resolved_port = transport_routes.load_routes()["proxy_port"] if port is None else int(port)
    resolved_state = STATE_DIR if state_dir is None else Path(state_dir)
    control = _ProxyControl(
        bind=bind,
        port=resolved_port,
        state_dir=resolved_state,
        upstream=upstream,
        engine_db=engine_db,
        invocation_id=invocation_id,
        notify=notify,
        entry_resolver=entry_resolver,
        spawn_worker=spawn_worker,
        use_source_entry=use_source_entry,
    )
    if not control.start():
        control.close()
        return 1

    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    reload_pending = False

    def _wake() -> None:
        try:
            os.write(wake_w, b"1")
        except OSError:
            pass

    def _on_sighup(_signum, _frame) -> None:
        nonlocal reload_pending
        reload_pending = True
        _wake()

    def _on_sigchld(_signum, _frame) -> None:
        _wake()

    # Keep SIGTERM at SIG_DFL so `systemctl stop` ends the cgroup immediately without escalation.
    signal.signal(signal.SIGHUP, _on_sighup)
    signal.signal(signal.SIGCHLD, _on_sigchld)
    try:
        while True:
            try:
                select.select([wake_r], [], [])
            except InterruptedError:
                continue
            while True:
                try:
                    if not os.read(wake_r, 1024):
                        break
                except BlockingIOError:
                    break
            control.reap_drainers()
            if reload_pending:
                reload_pending = False
                control.reload()
                continue
            if control.active is not None and control.active.proc.poll() is not None:
                control.active.close_pipes()
                control.active = None
                control.persist_record()
                return 1
    finally:
        os.close(wake_r)
        os.close(wake_w)
        control.close()


def run_worker(
    *,
    listener_fd: int | None,
    cmd_fd: int | None,
    ack_fd: int | None,
    epoch: str,
    started_for: str,
    bind: str,
    port: int,
    state_dir: Path,
    upstream: str | None = None,
    engine_db: Path | None = None,
    proxy_store: Store | None = None,
    invocation_id: str | None = None,
) -> int:
    """Run one worker generation on an inherited listener (or bound port in standalone mode); SIGTERM stays SIG_DFL.

    `invocation_id` is the unit invocation the supervisor handed over (`--invocation-id`); the observation store
    gates supervisor.json on it instead of asking systemctl every tick. A standalone worker run without it reads
    systemd's current InvocationID as before.
    """
    global DEFAULT_UPSTREAM, OBSERVATION, LISTENER_INODE, SOURCE, STATE_DIR, LOG_PATH, DUMP_DIR
    STATE_DIR = Path(state_dir)
    LOG_PATH = STATE_DIR / "requests.jsonl"
    DUMP_DIR = STATE_DIR / "dumps"
    SOURCE = published_source.identity_from_file(__file__)
    DEFAULT_UPSTREAM = upstream.rstrip("/") if upstream else None

    listener = None
    if listener_fd is not None:
        os.set_inheritable(listener_fd, False)
        listener = socket.socket(fileno=listener_fd)
    try:
        srv = HandoffServer((bind, port), Relay, listener=listener)
    except OSError as exc:
        if listener is not None:
            listener.close()
        if exc.errno == errno.EADDRINUSE:
            print("[proxy] address already in use", file=sys.stderr, flush=True)
            return errno.EADDRINUSE
        raise

    LISTENER_INODE = os.fstat(srv.socket.fileno()).st_ino
    code_hash = hashlib.sha256(
        Path(__file__).read_bytes()
        + (HERE / "stream_observation.py").read_bytes()
        + (HERE / "raw_argument_recorder.py").read_bytes()
    ).hexdigest()
    OBSERVATION = ObservationStore(
        STATE_DIR,
        proxy_hash=code_hash,
        raw_arguments=FEATURES.get("raw_arguments"),
        current_invocation_id=invocation_id,
    )
    OBSERVATION.epoch = epoch
    OBSERVATION.persist_path = OBSERVATION.epoch_dir / (epoch + ".json")
    OBSERVATION.start()
    srv.observation_store = OBSERVATION
    srv.proxy_exchange_store_required = True
    owned_store: Store | None = None
    if proxy_store is not None:
        srv.proxy_exchange_store = proxy_store
    else:
        try:
            target_db = Path(engine_db) if engine_db is not None else default_engine_store_path()
            owned_store = Store.open(target_db)
            srv.proxy_exchange_store = owned_store
        except (OSError, sqlite3.Error, StoreError) as exc:
            srv.proxy_exchange_store = None
            print(
                f"[proxy] R11 proxy_exchanges store open failed ({exc}); upstream forwarding continues",
                file=sys.stderr,
                flush=True,
            )

    commit = SOURCE.get("commit") if isinstance(SOURCE, dict) else None
    if cmd_fd is None or ack_fd is None:
        try:
            print(
                f"[proxy] oc_payload_proxy worker pid={os.getpid()} epoch={epoch} listening on "
                f"http://{bind}:{srv.server_port} started_for={started_for}",
                flush=True,
            )
            srv.serve_forever(poll_interval=0.05)
            OBSERVATION.retire()
            srv.drain()
            OBSERVATION.finish()
            return 0
        finally:
            if owned_store is not None:
                owned_store.close()

    os.set_inheritable(cmd_fd, False)
    os.set_inheritable(ack_fd, False)
    cmd_stream = os.fdopen(cmd_fd, "r", encoding="utf-8", buffering=1)
    ack_stream = os.fdopen(ack_fd, "w", encoding="utf-8", buffering=1)
    try:
        _write_pipe_message(ack_stream, {"type": "ready", "epoch": epoch, "commit": commit})
        msg = _read_pipe_message(cmd_stream)
        if not msg or msg.get("type") != "go":
            OBSERVATION.retire()
            srv.close_listener()
            OBSERVATION.finish()
            return 0
        serve_thread = threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.05},
            name=f"proxy-serve-{epoch}",
            daemon=True,
        )
        serve_thread.start()
        _write_pipe_message(ack_stream, {"type": "accepting", "epoch": epoch})

        while True:
            cmd = _read_pipe_message(cmd_stream)
            if cmd is None or cmd.get("type") == "stop":
                break
        srv.shutdown()
        serve_thread.join()
        srv.close_listener()
        OBSERVATION.retire()
        try:
            _write_pipe_message(ack_stream, {"type": "stopped", "epoch": epoch})
        except OSError:
            pass
        srv.drain()
        OBSERVATION.finish()
        return 0
    finally:
        _close_quiet(cmd_stream)
        _close_quiet(ack_stream)
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=auto-beacon@main-8x8g,
#   role=main,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,opc-proxy-plugins,
#   kind=ast,
#   comment=CLI entrypoint for oc_payload_proxy.py: supervise (resident Type=notify-reload supervisor), worker (one inherited-listener generation closing its listener before draining with no deadline), and report-reload (systemd InvocationID + supervisor.json + I-9 liveness report).,
# ]
def main(argv: list[str] | None = None) -> int:
    """Entry point for supervise, worker, and report-reload subcommands."""
    routes_cfg = transport_routes.load_routes()
    default_port = int(routes_cfg["proxy_port"])
    default_upstream = str(routes_cfg["default_upstream"]["upstream_base"])

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)

    sup = sub.add_parser("supervise", help="run the resident Type=notify-reload supervisor")
    sup.add_argument("--bind", default="127.0.0.1")
    sup.add_argument("--port", type=int, default=default_port)
    sup.add_argument("--upstream", default=None)
    sup.add_argument("--state-dir", default=str(STATE_DIR))
    sup.add_argument("--engine-db", default=None)
    sup.add_argument("--direct-worker", action="store_true", help="tests only: invoke worker entry directly")

    wrk = sub.add_parser("worker", help="run one worker generation over an inherited listener")
    wrk.add_argument("--listener-fd", type=int, default=None)
    wrk.add_argument("--cmd-fd", type=int, default=None)
    wrk.add_argument("--ack-fd", type=int, default=None)
    wrk.add_argument("--epoch", default=None)
    wrk.add_argument("--started-for", default="start")
    wrk.add_argument("--bind", default="127.0.0.1")
    wrk.add_argument("--port", type=int, default=default_port)
    wrk.add_argument("--upstream", default=default_upstream)
    wrk.add_argument("--state-dir", default=str(STATE_DIR))
    wrk.add_argument("--engine-db", default=None)
    wrk.add_argument("--invocation-id", default=None, help="the unit invocation the supervisor serves (supervisor.json)")

    rep = sub.add_parser("report-reload", help="report one systemctl reload from systemd facts + supervisor.json")
    rep.add_argument("--state-dir", default=str(STATE_DIR))
    rep.add_argument("--invocation-before", default="")
    rep.add_argument("--record-before-json", default="")
    rep.add_argument("--reload-rc", type=int, required=True)
    rep.add_argument("--reload-detail", default="")
    rep.add_argument("--invocation-after", default="")

    st = sub.add_parser("report-status", help="print supervisor.json workers beside I-9 liveness for current invocation")
    st.add_argument("--state-dir", default=str(STATE_DIR))
    st.add_argument("--invocation-id", default="")

    args = parser.parse_args(argv)
    if args.mode == "supervise":
        return supervise(
            bind=args.bind,
            port=args.port,
            state_dir=Path(args.state_dir),
            upstream=args.upstream,
            engine_db=Path(args.engine_db) if args.engine_db else None,
            use_source_entry=not args.direct_worker,
        )
    if args.mode == "worker":
        return run_worker(
            listener_fd=args.listener_fd,
            cmd_fd=args.cmd_fd,
            ack_fd=args.ack_fd,
            epoch=args.epoch or _new_epoch_id(),
            started_for=args.started_for,
            bind=args.bind,
            port=args.port,
            state_dir=Path(args.state_dir),
            upstream=args.upstream,
            engine_db=Path(args.engine_db) if args.engine_db else None,
            invocation_id=args.invocation_id or None,
        )
    if args.mode == "report-reload":
        rec_before = None
        if args.record_before_json:
            try:
                parsed = json.loads(args.record_before_json)
                rec_before = parsed if isinstance(parsed, dict) else None
            except ValueError:
                rec_before = None
        rc, _, lines = evaluate_reload_report(
            invocation_before=args.invocation_before or None,
            record_before=rec_before,
            reload_returncode=args.reload_rc,
            reload_detail=args.reload_detail,
            invocation_after=args.invocation_after or None,
            state_dir=Path(args.state_dir),
        )
        for line in lines:
            print(line, flush=True)
        return rc
    if args.mode == "report-status":
        inv = args.invocation_id or None
        status, record = read_current_supervisor_record(Path(args.state_dir), current_invocation_id=inv)
        if status != "current" or record is None:
            print("record_not_current", flush=True)
            return 1
        print(f"invocation={record['invocation_id']} reload_seq={record.get('reload_seq', 0)}", flush=True)
        for row in worker_liveness_rows(record):
            print(
                f"  worker epoch={row['epoch']} pid={row['pid']} recorded={row['recorded_state']} "
                f"liveness={row['liveness']} commit={row['commit'] or 'unbound'}",
                flush=True,
            )
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
