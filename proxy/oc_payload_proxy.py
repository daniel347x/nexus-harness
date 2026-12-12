#!/usr/bin/env python3
"""oc_payload_proxy.py — the PAYLOAD EXTENSION FOR OPENCODE: a local, transparent, rewriting proxy
between OpenCode and EVERY model provider (Anthropic, OpenRouter, OpenAI, Google, xAI, Moonshot, Kimi Code, Z.AI's GLM
Coding Plan, OpenCode Go, Ollama Cloud, Command Code, Open Design). Stdlib only (runs
on WSL's python3). Docs: [ap:NN279Q] (this proxy) ·
[ap:MCC7MG] (the package manager it serves). ⚠️ When something misbehaves, check Dan's TypingMind Payload Extension
(docs + source) first — it has solved the same class of problems (key order, cache hygiene, headers, keep-alive).

Why it exists: OpenCode hardcodes parts of the request it sends to Anthropic that its plugin hooks cannot
change (first case: `cache_control: {type:"ephemeral"}` with no `ttl`, assigned AFTER conversion, so the
1-hour prompt-cache TTL the package system [ap:AOHAS5] needs could not be requested from a plugin —
verified 2026-09-25 05:17: a base expired between 5 and 12 minutes with the plugin installed). A proxy is
the one place that sees the FINAL bytes. It is also the instrument: every request's shape (blocks,
breakpoints, sizes, key order) is logged, so no more guessing at what OpenCode sends.

Wire-up: each provider's V2 `settings.baseURL` in config/opencode.json (installed by the restart script) points here.
Anthropic is unprefixed (http://127.0.0.1:4097/v1, the original wiring); every other provider carries its ROUTES
prefix, which the proxy strips before forwarding (openrouter → http://127.0.0.1:4097/openrouter/api/v1, openai →
…/openai/v1, google → …/google/v1beta, xai → …/xai/v1, moonshotai → …/moonshotai/v1, kimi-code-plan-global →
…/kimi/coding/v1, zai-coding-plan → …/zai/api/coding/paas/v4, opencode-go → …/go/zen/go/v1,
ollama-cloud → …/ollama/v1, commandcode → …/cmdcode/provider/v1, opendesign → …/opendesign/v1).
xAI currently goes direct; its proxy route remains available. Headers (API keys, OpenCode's own User-Agent etc.) pass through untouched; responses, including SSE
streams, are relayed byte-for-byte.

REAL 429 HANDLING (Manager-Session-110, Dan's ruling in [ap:F29OSR]): native core/src/session/runner/retry.ts allows
10 retries, 2 s exponential with jitter and a 10 s per-gap cap, Retry-After up to 15 min, at most 3 timeout retries.
This proxy retries BEFORE OpenCode sees anything: a
retryable status (429, 408, 502, 503, 504, 529) or a connection failure, arriving before any response byte has been
relayed, is retried with exponential backoff (5 s, doubling, each wait capped at 5 min, 10 retries ≈ 25 minutes;
retry-after / retry-after-ms honoured). Only after the last retry does the error reach OpenCode. Safe because no byte
has been sent to the client yet; the request body is buffered. OpenCode's headerTimeout must exceed the total backoff
(config/opencode.json sets one hour for every provider). If OpenCode hangs up mid-wait, the retries stop.
KIMI CODE and Z.AI'S GLM CODING PLAN (routes `kimi` and `zai`, Dan's subscriptions) are the exceptions: their 429
body is read first (ROUTE_429_KIND: kimi_429_kind, zai_429_kind). Only the provider's transient 429s (Moonshot's "We're
receiving too many requests" and "The engine is currently overloaded"; Z.AI's codes 1302, the plan's rate/concurrency
limit, and 1305, overloaded) and 5xx are retried, on a short budget (`route_max_retries`, 5 retries ≈ 2.5 min); a
refused connection keeps the full one. Every other such 429 — Moonshot's risk-control "concurrent request limit" and
Z.AI's Fair Usage Policy restriction (1313), each Dan's stop sign; a used-up window, quota, balance or plan; anything
unrecognized — is passed to OpenCode at once, unchanged but for an added `x-should-retry: false`, so OpenCode does not
retry it either and the seat's fallback takes over; nobody hammers an account under review.
OPENCODE GO (route `go`, Dan's Go Plus) reads the body of every error reply (ROUTE_ERROR_KIND: go_refusal_kind), because
its DeepSeek cell refuses "at capacity" with an HTTP 400 that OpenCode never retries. Such a refusal, and any other
retryable status, is retried like a 429 (its "retry shortly (after N s)" honoured) but only within
`route_retry_budget_s` (150 s from the request's arrival); then it passes to OpenCode with `x-should-retry: false`, so
the helper's next outage fallback takes over instead of a 25-minute wait. A used-up Go window (GoUsageLimitError) and
the other typed account limits pass at once the same way.
OLLAMA CLOUD, COMMAND CODE and OPEN DESIGN use the same every-error mechanism and 150 s / 6-retry budgets.
Account limits pass at once; capacity refusals (Open Design's HTTP 400 included) retry on that budget.
Open Design's "resets <ISO>" hint is honoured. Unrecognized errors retain their status-based handling.
Exact exchange/attempt retry state and relay-ending facts are served at GET /_proxy/status[?session=ses_…], with a
legacy sessions retry projection. The sole relay hands already-forwarded bytes off to stream_observation.py for
Responses accounting and exact native-event observation. Observation never owns or controls a model connection.

Proxy-code restart, after the one installing legacy stop/start, shares the SAME
SO_REUSEPORT-enabled listening socket with its successor through a local Unix FD
handoff. Keeping that socket alive preserves its accept queue even in the
accept-EAGAIN/old-close race; two separately bound reuse-port queues do not.
Retirement freezes new foreign observation obligations, but the original process
finishes every accepted stream/backoff without a deadline, then its finite FIFO
and an honest final snapshot. Unfinished foreign recovery can transfer without
certifying it or waiting for a successor to stop admitting work. Its content-free
observation endpoint keeps current retry/physical facts visible through the
successor even if enrichment blocks or dies; status never joins that reader.
Queue/progress/lag and fixed-location job errors qualify enrichment, independently
of physical ending publication. No model timeout changes.

FEATURES (each independently switchable; defaults in FEATURES below, overridden by proxy/features.json):
  cache_ttl           "5m" (default since Manager-Session-064) | "1h" | "off": every cache_control block in
                      /v1/messages bodies gets that explicit "ttl" (uniform, so Anthropic's mixed-TTL ordering rule never
                      applies; OUR setting, not OpenCode's). 5m writes cost 1.25× base input, 1h writes 2×; reads are the
                      same. "1h" served the talk-to-a-warm-seat idea (Manager-Session-054); Dan returned it to 5 minutes
                      once runs became sequenced seats (Manager-Session-064). "off" forwards OpenCode's blocks untouched.
                      Legacy key `cache_ttl_1h: true|false` is still honoured (= "1h" | "5m"). The package scripts read
                      the same file (oc_pack.proxy_cache_ttl) to price cache writes.
  manager_cache_ttl   "1h" (default) | "5m" | "off": the exception to cache_ttl for MANAGER SESSIONS. A request whose
                      private `x-oc-agent` header (stamped by plugins/anthropic-cache-role.ts and stripped before
                      forwarding) names an agent in `manager_agents` (default ["manager"]) gets this TTL instead. Dan
                      steps away from a Manager Session for minutes or an hour; five minutes would make every break a
                      full cache miss. Programs call constantly, so they keep cache_ttl. "off" = no exception.
  conductor_cache_ttl "1h" (default) | "5m" | "off": the same exception for CONDUCTORS on Anthropic models. A request
                      whose `x-oc-agent` header names an agent in `conductor_agents` (default ["conductor"]) gets this
                      TTL. A conductor waits 10-60 minutes for each worker, so at 5 minutes every worker return would
                      rewrite its whole cache; workers and seats keep cache_ttl. Manager takes manager_cache_ttl first.
  log_summary         one JSON line per request in $XDG_STATE/opencode-payload-proxy/requests.jsonl:
                      time, path, model, stream, system/tools/messages counts, every breakpoint (where, ttl),
                      per-block char sizes of the LAST user message, status, latency, the forwarded User-Agent,
                       and on the body-read routes (kimi, zai, go, ollama, cmdcode, opendesign) the refusal's own code or typed marker
                      (`refusal_code`, e.g. a Z.AI numeric code or GoUsageLimitError). Rotates at 20 MB.
  dump_bodies         (off) also write each full request body to dumps/<ts>.json — for deep debugging only.
  raw_arguments       (off) opt-in session-selected raw function-argument event ring, off-path only;
                      docs/raw-argument-capture.md documents configuration, exact bytes and the disk bound.
  fold_effort_updates (on) OpenAI /v1/responses: remove OpenCode V2's `configuration_update` input items (a mid-session
                      thinking-level change, which the ChatGPT plan rejects with a 400 that breaks the session for good)
                      and set the top-level reasoning.effort to the last one's level (transform_responses_body).
  retry               {enabled, max_retries, initial_s, factor, max_wait_s, max_retry_after_s, statuses,
                      route_max_retries, route_retry_budget_s}: the 429 backoff above; route_max_retries caps the
                       retries of an upstream status per route (kimi/zai: 5; go/ollama/cmdcode/opendesign: 6), and
                      route_retry_budget_s caps their total time in seconds from the request's arrival (default
                       go/ollama/cmdcode/opendesign: 150). features.json may override any key (e.g. {"retry": {"max_retries": 12}}).

Never modifies a body it cannot parse; on any transform error the ORIGINAL bytes are forwarded. If the proxy
is down, Anthropic calls fail loudly in OpenCode (connection refused) — nothing silent.

Run:   python3 proxy/oc_payload_proxy.py [--port 4097] [--upstream https://api.anthropic.com]   (--upstream = the
       unprefixed route; tests also override ROUTES)
       (normally via proxy/oc_payload_proxy.sh start|stop|status|log — detached, pid file, log file)
"""
from __future__ import annotations

import argparse, array, email.utils, errno, hashlib, json, os, re, select, signal, socket, ssl, struct, sys, threading, time, zlib
from datetime import datetime
from http.client import HTTPSConnection, HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parent / "scripts"
for _path in (str(HERE), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import allocator_providers as provider_table
from stream_observation import ObservationStore, observation_header, process_start_ticks


def _readable(sock: socket.socket, timeout_s: float) -> bool:
    """Poll one socket without select()'s FD_SETSIZE limit; never consume bytes."""
    poller = select.poll()
    poller.register(sock, select.POLLIN)
    return bool(poller.poll(timeout_s * 1000))


STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "opencode-payload-proxy"
LOG_PATH = STATE_DIR / "requests.jsonl"
DUMP_DIR = STATE_DIR / "dumps"
LOG_ROTATE_BYTES = 20 * 1024 * 1024

RETRY_DEFAULTS = {"enabled": True, "max_retries": 10, "initial_s": 5.0, "factor": 2.0, "max_wait_s": 300.0,
                  "max_retry_after_s": 900.0, "statuses": [408, 429, 502, 503, 504, 529],
                  "route_max_retries": {"kimi": 5, "zai": 5, "go": 6, "ollama": 6, "cmdcode": 6, "opendesign": 6},
                  "route_retry_budget_s": {"go": 150.0, "ollama": 150.0, "cmdcode": 150.0, "opendesign": 150.0}}
FEATURES = {"cache_ttl": "5m", "manager_cache_ttl": "1h", "manager_agents": ["manager"],
            "conductor_cache_ttl": "1h", "conductor_agents": ["conductor"],
            "log_summary": True, "dump_bodies": False, "raw_arguments": False,
            "fold_effort_updates": True, "retry": dict(RETRY_DEFAULTS)}
try:
    _loaded = json.loads((HERE / "features.json").read_text(encoding="utf-8"))
    if "cache_ttl_1h" in _loaded and "cache_ttl" not in _loaded:      # legacy switch
        _loaded["cache_ttl"] = "1h" if _loaded.pop("cache_ttl_1h") else "5m"
    _retry = _loaded.pop("retry", None)
    FEATURES.update(_loaded)
    if isinstance(_retry, dict):
        FEATURES["retry"].update(_retry)
except FileNotFoundError:
    pass
except Exception as e:  # noqa: BLE001
    print(f"[proxy] features.json unreadable ({e}); using defaults", file=sys.stderr)
if FEATURES.get("cache_ttl") not in ("5m", "1h", "off"):
    print(f"[proxy] cache_ttl {FEATURES.get('cache_ttl')!r} not one of 5m|1h|off; using 5m", file=sys.stderr)
    FEATURES["cache_ttl"] = "5m"
if FEATURES.get("manager_cache_ttl") not in ("5m", "1h", "off"):
    print(f"[proxy] manager_cache_ttl {FEATURES.get('manager_cache_ttl')!r} not one of 5m|1h|off; using 1h", file=sys.stderr)
    FEATURES["manager_cache_ttl"] = "1h"
if FEATURES.get("conductor_cache_ttl") not in ("5m", "1h", "off"):
    print(f"[proxy] conductor_cache_ttl {FEATURES.get('conductor_cache_ttl')!r} not one of 5m|1h|off; using 1h", file=sys.stderr)
    FEATURES["conductor_cache_ttl"] = "1h"

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "host", "content-length"}
PRIVATE_REQUEST_HEADERS = {"x-oc-agent"}

# Path prefix → upstream origin. A request to /<prefix>/rest is forwarded to <origin>/rest; any other path goes to
# DEFAULT_UPSTREAM (Anthropic, the original unprefixed wiring). Keep in step with the baseURLs in config/opencode.json.
ROUTES = {
    "anthropic": "https://api.anthropic.com",
    "openrouter": "https://openrouter.ai",
    "openai": "https://api.openai.com",
    "google": "https://generativelanguage.googleapis.com",
    "xai": "https://api.x.ai",
    "moonshotai": "https://api.moonshot.ai",
    "kimi": "https://api.kimi.ai",           # Kimi Code (provider kimi-code-plan-global), Dan's subscription
    "zai": "https://api.z.ai",               # Z.AI's GLM Coding Plan (provider zai-coding-plan), Dan's subscription
    "go": "https://opencode.ai",             # OpenCode Go (provider opencode-go), Dan's Go Plus
    "ollama": "https://ollama.com",          # Ollama Cloud (provider ollama-cloud), Dan's Max
    "cmdcode": "https://api.commandcode.ai",  # Command Code (provider commandcode), Dan's GOAT
    "opendesign": "https://amr-link.open-design.ai",  # Open Design Cloud API (provider opendesign), Dan's Go Max
}
DEFAULT_UPSTREAM = "https://api.anthropic.com"
UPSTREAM_TIMEOUT_S = 3600      # socket read timeout; hidden-thinking models can be silent for many minutes
# TCP keepalive on every upstream socket (idle s, probe interval s, probes): a far end that dies while its model is
# silent and nothing of ours is unacknowledged fails the read in about two minutes (60 + 6 x 10 s), not an hour. A live
# far end's kernel answers every probe whatever its model is doing, so a silent model is never cut ([ap:OKUCEJ]).
UPSTREAM_KEEPALIVE = (60, 10, 6)

KIMI_429_PEEK = 65536          # an error body is small; the rest, if any, is still relayed


# @beacon[
#   id=opc-proxy@route,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Maps incoming proxy path prefixes against the 12 hardcoded ROUTES (including moonshotai) and sends any unmatched prefix to DEFAULT_UPSTREAM (Anthropic).,
# ]
def route(path: str) -> tuple[str, str, str]:
    """(route name, upstream origin, upstream path) for an incoming request path."""
    seg = path.lstrip("/").split("/", 1)
    if seg and seg[0] in ROUTES:
        rest = "/" + (seg[1] if len(seg) > 1 else "")
        return seg[0], ROUTES[seg[0]], rest
    return "anthropic", DEFAULT_UPSTREAM, path


# @beacon[
#   id=opc-proxy@backoff_s,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Computes exponential pre-byte retry backoff from RETRY_DEFAULTS capped by max_wait_s and server Retry-After up to max_retry_after_s.,
# ]
def backoff_s(retry_no: int, cfg: dict, retry_after) -> float:
    """Wait before retry number `retry_no` (1-based): initial × factor^(n-1), capped; a server retry-after wins when
    longer (itself capped at max_retry_after_s)."""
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
    except Exception:  # noqa: BLE001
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
#   comment=OpenCode Go's refusal rule read from config/allocator-providers.json through allocator_providers.proxy_refusal_kind: typed error/bracket code first, table words only when absent; account limits pass at once and capacity retries on the 150-second budget.,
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
    """An error body's first bytes as lower-case text, decoded by its content-encoding ('' when we cannot)."""
    enc = (encoding or "").strip().lower()
    try:
        if enc in ("", "identity"):
            raw = body
        elif enc in ("gzip", "x-gzip"):
            raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body)   # tolerates a body cut at the peek
        elif enc == "deflate":
            raw = zlib.decompressobj(zlib.MAX_WBITS if body[:1] == b"\x78" else -zlib.MAX_WBITS).decompress(body)
        else:
            raw = b""                                                       # br / zstd: not in the stdlib
        return raw.decode("utf-8", "replace").lower()
    except Exception:  # noqa: BLE001  (a corrupt body)
        return ""


# Routes whose 429 body decides retry or stop; every other route retries a 429 on the general budget.
ROUTE_429_KIND = {"kimi": kimi_429_kind, "zai": zai_429_kind}
# Routes whose every error body is read (status, body, encoding); a retryable reply spent on the route's short budget
# then passes with x-should-retry: false, so OpenCode does not start the same budget over.
ROUTE_ERROR_KIND = {"go": go_refusal_kind, "ollama": ollama_refusal_kind,
                    "cmdcode": cmdcode_refusal_kind, "opendesign": opendesign_refusal_kind}


def zai_code_of(body: bytes, encoding: str | None) -> str | None:
    """A Z.AI refusal body's own numeric code ('1308' …), via the shared provider table."""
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
    """The provider's own refusal code or typed marker, on the routes whose body is read, for the request log's
    `refusal_code` field (the usage database's refusals table stores it per event)."""
    if name in ROUTE_429_KIND or name in ROUTE_ERROR_KIND:
        return provider_table.extract_provider_code(_error_text(body, encoding), provider=name, status=status, proxy_markers=True)
    return None

STOP_SIGN_NOTE = {"risk_control": " (concurrent request limit: RISK CONTROL, Dan’s stop sign)",
                  "fair_use": " (Fair Usage Policy restriction 1313: RISK CONTROL, Dan’s stop sign)",
                  "gave_up": " (the route's short retry budget is spent: the seat's fallback takes over)"}


class _Prefixed:
    """A response body whose first bytes were already read (to classify it): those first, then the rest."""

    def __init__(self, head: bytes, resp):
        self.head, self.resp = head, resp

    def read1(self, n: int) -> bytes:
        if self.head:
            out, self.head = self.head, b""
            return out
        return self.resp.read1(n) if hasattr(self.resp, "read1") else self.resp.read(n)


# ------------------------------------------------------------------------------------ retry state (for oc_seat wait)

OBSERVATION: ObservationStore | None = None   # main owns startup; imports never start a worker or touch state files
LISTENER_INODE = None
SOURCE = None          # captured once in main(): this process's immutable published identity, or None outside a snapshot


def set_state(witness, **fields) -> None:
    """Retry metadata belongs to this exact exchange/attempt, never a mutable session slot."""
    witness.retry(**fields)


# @beacon[
#   id=opc-proxy@status_payload,
#   slice_labels=opc-opencode-sessions,opc-proxy-plugins,
#   kind=ast,
#   comment=Project published retry relay and observer-coverage facts with this process and listener identity; status neither reads native files nor waits for enrichment, and an empty stream list is not session-deletion evidence.,
# ]
def status_payload(session: str | None, store=None) -> dict:
    """Cheap process/listener identity and published facts, never a disk read or observer join."""
    store = store or OBSERVATION
    state = store.snapshot(session) if store else {"schema": 2, "streams": [], "sessions": {},
                                                  "observation": {"worker_state": "unavailable", "coverage": ["observation_unavailable"]}}
    return {"now": time.time(), "pid": os.getpid(), "listener_inode": LISTENER_INODE, "retry": FEATURES["retry"],
            **state, "source": SOURCE}

# ------------------------------------------------------------------------------------ transforms

# @beacon[
#   id=auto-beacon@_walk_cache_control-n2is,
#   role=_walk_cache_control,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def _walk_cache_control(obj, path: str, found: list[dict], rewrite) -> None:
    """Find every cache_control dict; when `rewrite` is a TTL string ("5m" | "1h") set it explicitly. Records (where,
    ttl) for the log."""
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
    """Read the typed OpenCode agent name sent to the local proxy (stripped before forwarding)."""
    if not headers:
        return None
    items = headers.items() if hasattr(headers, "items") else headers
    lower = {str(k).lower(): str(v).strip() for k, v in items if v is not None}
    for name in ("x-oc-agent", "x-oc-observe-agent"):
        if lower.get(name):
            return lower[name]
    return None


# @beacon[
#   id=auto-beacon@transform_messages_body-zd5o,
#   role=transform_messages_body,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Rewrites Anthropic /v1/messages cache_control TTLs using the typed x-oc-agent request header (manager_agents/conductor_agents) rather than scanning prompt text; records request summary metadata.,
# ]
def transform_messages_body(body: bytes, headers=None) -> tuple[bytes, dict]:
    """Returns (new_body, summary). Only for /v1/messages JSON. Never raises to the caller."""
    summary: dict = {}
    try:
        j = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return body, {"parse": "not-json"}
    if not isinstance(j, dict):
        return body, {"parse": "not-object"}
    rewrite = FEATURES.get("cache_ttl") if FEATURES.get("cache_ttl") in ("5m", "1h") else None
    sysv = j.get("system")
    agent = _request_agent(headers)
    agent_key = agent.lower() if agent else ""
    manager_agents = {str(a).strip().lower() for a in (FEATURES.get("manager_agents") or ()) if str(a).strip()}
    conductor_agents = {str(a).strip().lower() for a in (FEATURES.get("conductor_agents") or ()) if str(a).strip()}
    is_manager = bool(agent_key) and agent_key in manager_agents
    if is_manager and FEATURES.get("manager_cache_ttl") in ("5m", "1h"):
        rewrite = FEATURES["manager_cache_ttl"]
    is_conductor = not is_manager and bool(agent_key) and agent_key in conductor_agents
    if is_conductor and FEATURES.get("conductor_cache_ttl") in ("5m", "1h"):
        rewrite = FEATURES["conductor_cache_ttl"]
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
                t = b.get("type"); s = b.get("text") if t == "text" else json.dumps(b.get("input") or b.get("content") or "", ensure_ascii=False)
                out.append({"type": t, "chars": len(s) if isinstance(s, str) else 0, "cc": "cache_control" in b})
        return out
    summary = {
        "model": j.get("model"), "stream": bool(j.get("stream")), "max_tokens": j.get("max_tokens"),
        "system_blocks": (len(sysv) if isinstance(sysv, list) else (1 if sysv else 0)),
        "system_chars": (sum(len(b.get("text", "")) for b in sysv if isinstance(b, dict)) if isinstance(sysv, list) else len(sysv or "")),
        "tools": len(j.get("tools") or []), "messages": len(msgs),
        "breakpoints": breakpoints, "ttl_rewritten": rewrite or False,
        "agent": agent, "manager": is_manager, "conductor": is_conductor,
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
    """OpenAI /v1/responses: fold `configuration_update` input items into the top-level `reasoning.effort`.

    Why: OpenCode V2 turns a same-model thinking-level change (a `model-switched` history event where only the
    variant differs) into an input item `{"type": "configuration_update", "reasoning": {"effort": …}}` and sets the
    top-level effort to the level BEFORE the change, to keep the prompt cache frozen. The ChatGPT plan's token-sharing
    route rejects that item (HTTP 400 `subscription_sharing_unsupported_capability`), and since the event stays in the
    history, every later turn re-sends it and the session is broken for good. Here every such item is removed and the
    top-level effort becomes the LAST item's effort, which is the session's current level (V2 already drops all the
    items itself whenever the last one disagrees with the requested level). Cost: one cache miss on the turn where the
    level changes. No item → the body is forwarded byte-for-byte; OpenCode sets the effort, never this proxy.
    Never raises to the caller."""
    if b"configuration_update" not in body:          # the common case: no parse, no change
        return body, {}
    try:
        j = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return body, {"parse": "not-json"}
    items = j.get("input") if isinstance(j, dict) else None
    if not isinstance(items, list):
        return body, {}
    updates = [it for it in items if isinstance(it, dict) and it.get("type") == "configuration_update"]
    if not updates:
        return body, {}
    effort = next((u["reasoning"]["effort"] for u in reversed(updates)
                   if isinstance(u.get("reasoning"), dict) and isinstance(u["reasoning"].get("effort"), str)), None)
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
    except Exception as e:  # noqa: BLE001
        print(f"[proxy] log failed: {e}", file=sys.stderr)

def dump_body(ts: str, body: bytes) -> None:
    if not FEATURES.get("dump_bodies"):
        return
    try:
        DUMP_DIR.mkdir(parents=True, exist_ok=True)
        (DUMP_DIR / f"{ts}.json").write_bytes(body)
    except Exception as e:  # noqa: BLE001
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

    def log_message(self, fmt, *args):  # quiet the default stderr access log; we keep our own
        pass

    # -- helpers ------------------------------------------------------------------------------------------------

    def _client_gone(self) -> bool:
        """Poll even high descriptors; OpenCode has hung up when a readable socket peeks EOF."""
        try:
            if not _readable(self.connection, 0):
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except Exception:  # noqa: BLE001
            return True

    def _send_plain(self, code: int, reason: str, payload: bytes, ctype: str = "text/plain") -> None:
        self.send_response(code, reason); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload))); self.send_header("Connection", "close")
        self.end_headers(); self.wfile.write(payload)

    def _status_endpoint(self) -> None:
        q = parse_qs(urlsplit(self.path).query)
        payload = json.dumps(status_payload((q.get("session") or [None])[0], self.server.observation_store), ensure_ascii=False).encode("utf-8")
        self._send_plain(200, "OK", payload, "application/json")
        self.close_connection = True

    # -- the forward, with backoff --------------------------------------------------------------------------------

    # @beacon[
    #   id=opc-proxy@Relay._forward,
    #   slice_labels=opc-opencode-sessions,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Attribute each exchange by x-opencode-session-id while forwarding cache-affinity session-id unchanged; retry eligible failures only before response bytes and relay streams before off-path observation. Physical EOF and flush facts do not close a native step or session.,
    # ]
    def _forward(self):
        """Existing pre-byte retry loop and transparent relay, with exact memory-only transport witnesses."""
        if self.command == "GET" and self.path.split("?")[0] == "/_proxy/status":
            return self._status_endpoint()
        t0 = time.time(); ts = time.strftime("%Y%m%dT%H%M%S") + f"{int((t0 % 1) * 1000):03d}"
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        original_body = body  # immutable reference, before any transform; no new parse/hash/clone on the relay path
        name, origin, up_path = route(self.path)
        upstream = urlsplit(origin)
        summary: dict = {"route": name}
        if name == "anthropic" and self.command == "POST" and up_path.startswith("/v1/messages") and body:
            dump_body(ts, body)
            body, more = transform_messages_body(body, self.headers)
            summary.update(more)
        elif (name == "openai" and self.command == "POST" and up_path.startswith("/v1/responses") and body
              and FEATURES.get("fold_effort_updates") and not self.headers.get("Content-Encoding")):
            body, more = transform_responses_body(body)
            summary.update(more)
        if body and "model" not in summary:
            try:
                j = json.loads(body.decode("utf-8"))
                summary["model"] = j.get("model")
                if name in ROUTE_429_KIND or name in ROUTE_ERROR_KIND:   # the thinking level and the cache key as sent (read, never changed)
                    summary["reasoning_effort"] = j.get("reasoning_effort")
                    summary["prompt_cache_key"] = bool(j.get("prompt_cache_key"))
                    if name == "zai":
                        summary["thinking"] = j.get("thinking")
            except Exception:  # noqa: BLE001
                pass
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP_BY_HOP and k.lower() not in PRIVATE_REQUEST_HEADERS and not observation_header(k)}
        headers["Host"] = upstream.netloc
        if body:
            headers["Content-Length"] = str(len(body))
        # The client identity exactly as forwarded (Moonshot treats a changed one as a violation): logged, never altered.
        summary["user_agent"] = next((v for k, v in headers.items() if k.lower() == "user-agent"), None)
        sess = self.headers.get("x-opencode-session-id") or "-"
        observer = self.server.observation_store
        witness = observer.open_exchange(headers=self.headers, session=sess, route=name, model=summary.get("model"),
                                         original_body=original_body, started_at_ms=int(t0 * 1000), path=self.path.split("?")[0])
        cfg = FEATURES["retry"]
        retryable = set(int(s) for s in cfg.get("statuses") or [])
        max_retries = int(cfg.get("max_retries", 0)) if cfg.get("enabled") else 0
        status_retries = min(max_retries, int((cfg.get("route_max_retries") or {}).get(name, max_retries)))
        budget_s = (cfg.get("route_retry_budget_s") or {}).get(name)   # a status retry's total time, from arrival
        conn_cls = HTTPSConnection if upstream.scheme == "https" else HTTPConnection
        status = None; attempt = 0; conn = None; history: list = []; head = b""; stop = None
        edge = "connect"; upstream_eof = False; terminator_written = False
        try:
            while True:
                attempt += 1
                witness.attempt(attempt)
                conn = conn_cls(upstream.hostname, upstream.port, timeout=UPSTREAM_TIMEOUT_S,
                                **({"context": ssl.create_default_context()} if upstream.scheme == "https" else {}))
                conn._create_connection = upstream_socket   # http.client's own connect hook: keepalive before TLS
                err = None; resp = None; head = b""; stop = None; kind = None
                try:
                    conn.request(self.command, up_path, body=body or None, headers=headers)
                    resp = conn.getresponse()
                except Exception as e:  # noqa: BLE001  (connection refused / reset / DNS / TLS, before any byte)
                    err = e
                code = resp.status if resp is not None else None
                encoding = None
                if resp is not None:
                    witness.response(code, resp.getheaders())
                    encoding = dict((k.lower(), v) for k, v in resp.getheaders()).get("content-encoding")
                if name in ROUTE_429_KIND and code == 429:
                    head = resp.read(KIMI_429_PEEK)
                    kind = ROUTE_429_KIND[name](head, encoding)
                    summary[f"{name}_429"] = kind
                    refusal_code = classify_code(name, kind, code, head, encoding)
                    if refusal_code:
                        summary["refusal_code"] = refusal_code
                    if kind != "transient":
                        stop = kind
                elif name in ROUTE_ERROR_KIND and code is not None and code >= 400:
                    head = resp.read(KIMI_429_PEEK)
                    kind = ROUTE_ERROR_KIND[name](code, head, encoding)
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
                    if retry_after is None and head and name in ROUTE_ERROR_KIND:
                        retry_after = body_retry_after(head, encoding)
                wait = backoff_s(attempt, cfg, retry_after) if failed else 0.0
                limit = max_retries if err is not None else status_retries
                in_budget = err is not None or budget_s is None or time.time() - t0 + wait <= float(budget_s)
                if failed and attempt <= limit and in_budget:
                    detail = repr(err) if err is not None else (resp.read(2000).decode("utf-8", "replace") if resp else "")
                    conn.close()
                    history.append({"status": code, "error": repr(err) if err else None, "wait_s": round(wait, 1),
                                    "exchange_id": witness.base["exchange_id"], "proxy_attempt": attempt})
                    set_state(witness, phase="backoff", route=name, model=summary.get("model"), attempt=attempt,
                              max_retries=limit, last_status=code, last_error=(type(err).__name__ if err else "upstream_status"),
                              next_try_at=time.time() + wait, started_at=t0)
                    print(f"[proxy] {name} {summary.get('model')} session={sess} → {code or repr(err)}; retry "
                          f"{attempt}/{limit} in {wait:.0f}s", flush=True)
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
                if failed and name in ROUTE_ERROR_KIND:
                    stop = "gave_up"     # the route's short budget is spent: OpenCode must not start it over
                break
            status = resp.status
            if history:
                set_state(witness, phase=("gave_up" if status in retryable or stop else "recovered"), route=name,
                          model=summary.get("model"), attempt=attempt, max_retries=status_retries,
                          last_status=status, next_try_at=None)
            if name in ROUTE_429_KIND:   # keep what replies say about the plan's quota, beside oc.sh usage's own reading
                summary[f"{name}_headers"] = {k.lower(): v for k, v in resp.getheaders()
                                              if any(w in k.lower() for w in ("limit", "quota", "usage", "remaining", "reset"))}
                summary[f"{name}_header_names"] = sorted({k.lower() for k, _ in resp.getheaders()})
            if stop:
                print(f"[proxy] {name} {summary.get('model')} session={sess} → {status} {stop}{STOP_SIGN_NOTE.get(stop, '')}; "
                      f"passed to OpenCode at once, not retried (x-should-retry: false)", flush=True)
            reader = _Prefixed(head, resp) if head else resp
            edge = "headers"
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() in HOP_BY_HOP or k.lower() == "content-length" or (stop and k.lower() == "x-should-retry"):
                    continue
                self.send_header(k, v)
            if stop:
                self.send_header("x-should-retry", "false")     # OpenCode's own retry honours it (AIError.isRetryable)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                edge = "read"
                chunk = reader.read1(65536) if hasattr(reader, "read1") else reader.read(4096)   # as data arrives → SSE flows
                if not chunk:
                    upstream_eof = True
                    break
                edge = "write"
                try:
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
                except Exception:
                    witness.chunk(chunk, False)  # upstream bytes read are real; a partial failed write is unknown
                    raise
                witness.chunk(chunk, True)       # no observer/parser/disk operation before write + flush
            edge = "terminator_write"
            self.wfile.write(b"0\r\n\r\n")
            terminator_written = True
            edge = "terminator_flush"
            self.wfile.flush()
            witness.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        except Exception as e:  # noqa: BLE001
            witness.end("read_error" if edge in ("read", "connect") else "write_error", upstream_eof=upstream_eof,
                        read_error=type(e).__name__ if edge in ("read", "connect") else None,
                        write_error=type(e).__name__ if edge not in ("read", "connect") else None,
                        terminator_written=terminator_written, terminator_flushed=False,
                        delivery="unknown" if edge not in ("read", "connect") else witness.cell["delivery"])
            summary["relay_error"] = repr(e)
            if history:
                set_state(witness, phase="gave_up", last_error=type(e).__name__, next_try_at=None)
            try:
                if status is None:
                    self._send_plain(502, "proxy relay failed", f"oc_payload_proxy: upstream relay failed: {e!r}".encode())
            except Exception:  # noqa: BLE001
                pass
        finally:
            if conn is not None:
                conn.close()
            self.close_connection = True
            rec = {"ts": ts, "method": self.command, "path": self.path.split("?")[0], "status": status,
                   "ms": int((time.time() - t0) * 1000), "req_bytes": len(body), "session": sess,
                   "schema": 2, "exchange_id": witness.base["exchange_id"], "proxy_attempt": attempt,
                   "call_id": witness.base["call_id"], "proxy_epoch": observer.epoch, "source": "proxy",
                   "observation_seq": witness.cell["observation_seq"], "observed_at_ms": witness.cell["observed_at_ms"]}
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
#   comment=Count admitted proxy connections before handler dispatch and drain them without a deadline while a successor retains the same listener and accept queue. Streams and backoffs can keep retired generations alive independently of persistent OpenCode sessions.,
# ]
class HandoffServer(ThreadingHTTPServer):
    """Accepted sockets outlive listener retirement and other connections' accept/dispatch faults."""
    allow_reuse_port = True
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
        # SCM_RIGHTS shares the file description, including O_NONBLOCK. Use it
        # consistently in every accepting process; accepted model sockets remain
        # blocking, with the relay's established upstream timeout unchanged.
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

    def drain(self):
        """Contain aborted accepts/failed dispatch, then finish every admitted handler.

        As in the serving loop, a failed dispatch cleans only that request. Its
        admission count was already released by process_request; unrelated work
        still belongs here until its actual handler returns and main can flush
        the observer FIFO. An aborted connection does not exhaust the queue.
        """
        while True:
            try:
                request, address = self.get_request()
            except (InterruptedError, ConnectionAbortedError):
                continue
            except BlockingIOError:
                break
            try:
                self.process_request(request, address)
            except Exception:
                self.shutdown_request(request)
        # During handoff the successor owns this SAME socket. A connection that
        # arrives after EAGAIN but before close stays queued for the successor,
        # rather than being reset by closing a distinct reuse-port accept queue.
        self.server_close()
        while True:
            with self.drain_condition:
                while self.active_connections:
                    self.drain_condition.wait()
            time.sleep(.25)  # quiet glance, never a stream/backoff drain deadline
            with self.drain_condition:
                if not self.active_connections:
                    return


def listener_address(pid, port):
    identity = hashlib.sha256((str(STATE_DIR.resolve()) + ":" + str(port)).encode()).hexdigest()
    return "\0oc-proxy/" + identity + "/" + str(pid) + "/" + str(process_start_ticks(pid))


# @beacon[
#   id=opc-proxy@ListenerBroker,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Local same-user FD transfer polls without a descriptor ceiling and keeps one kernel listener and accept queue alive across proxy generations; no model socket is read closed replayed or timed out by this control thread.,
# ]
class ListenerBroker:
    """One process-local AF_UNIX control endpoint; no HTTP/admin or model-work path."""
    def __init__(self, server):
        self.listener = server.socket
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.bind(listener_address(os.getpid(), server.server_port))
        self.socket.listen()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name="proxy-listener-fd", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        while not self.stopped.is_set():
            try:
                if not _readable(self.socket, .05):
                    continue
                connection, _ = self.socket.accept()
                with connection:
                    _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid == os.getuid():
                        connection.sendmsg([b"L"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [self.listener.fileno()]))])
            except OSError:
                if self.stopped.is_set():
                    break

    def stop(self):
        self.stopped.set()
        self.thread.join()  # only a tiny local control sender/poll, never a model/observer join
        self.socket.close()


# @beacon[
#   id=opc-proxy@receive_listener,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Before observer construction a successor verifies the exact old peer and receives its live listening FD; failed or legacy capability probes leave the old owner and observation state untouched.,
# ]
def receive_listener(pid, bind, port):
    fds = array.array("i")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.connect(listener_address(pid, port))
            peer, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if peer != pid or uid != os.getuid():
                raise OSError("listener_peer_identity")
            message, controls, _, _ = channel.recvmsg(1, socket.CMSG_SPACE(fds.itemsize))
            for level, kind, data in controls:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    fds.frombytes(data[:len(data) - len(data) % fds.itemsize])
            if message != b"L" or len(fds) != 1:
                raise OSError("listener_descriptor_unavailable")
        os.set_inheritable(fds[0], False)
        listener = socket.socket(fileno=fds.pop())
        if listener.getsockname() != (bind, port) or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
            listener.close()
            raise OSError("listener_address")
        return listener
    finally:
        for fd in fds:
            os.close(fd)


# @beacon[
#   id=auto-beacon@main-8x8g,
#   role=main,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,opc-proxy-plugins,
#   kind=ast,
#   comment=Start one source-bound proxy generation and its shared or cold listener plus observer; on retirement stop intake then drain admitted relays and the finite observer FIFO without a cutoff. Status reports startup source and code hash; replacement does not reap native conversations.,
# ]
def main() -> int:
    """Bind first; freeze foreign obligations on retirement, drain admitted work and finish its FIFO."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=int(os.environ.get("OC_PROXY_PORT", "4097")))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--upstream", default=os.environ.get("OC_PROXY_UPSTREAM", "https://api.anthropic.com"))
    ap.add_argument("--handoff-pid", type=int)
    a = ap.parse_args()
    global DEFAULT_UPSTREAM, OBSERVATION, LISTENER_INODE, SOURCE
    try:
        from published_source import identity_from_file   # lazy: an isolated copy (a test) carries no snapshot helper
    except ImportError:
        identity_from_file = None
    SOURCE = identity_from_file(__file__) if identity_from_file is not None else None
    DEFAULT_UPSTREAM = a.upstream.rstrip("/")
    listener = None
    if a.handoff_pid is not None:
        try:
            listener = receive_listener(a.handoff_pid, a.bind, a.port)
        except OSError:
            # Capability, not tool/version, detection for the one installing
            # transition. A modern listener without its FD broker is NOT silently
            # replaced by a second independent reuse-port queue.
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                try:
                    probe.bind((a.bind, a.port))
                except OSError as exc:
                    if exc.errno == errno.EADDRINUSE:
                        return errno.EADDRINUSE
                    raise
            print("[proxy] listener handoff unavailable; existing listener unchanged", file=sys.stderr, flush=True)
            return 75
    try:
        srv = HandoffServer((a.bind, a.port), Relay, listener=listener)
    except OSError as exc:
        if listener is not None:
            listener.close()
        if exc.errno != errno.EADDRINUSE:
            raise
        print("[proxy] address already in use", file=sys.stderr, flush=True)
        return errno.EADDRINUSE
    LISTENER_INODE = os.fstat(srv.socket.fileno()).st_ino
    broker = ListenerBroker(srv).start()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    def watch_stop():
        stop.wait(); srv.shutdown()
    threading.Thread(target=watch_stop, name="proxy-shutdown", daemon=True).start()
    code_hash = hashlib.sha256(Path(__file__).read_bytes() + (HERE / "stream_observation.py").read_bytes()
                               + (HERE / "raw_argument_recorder.py").read_bytes()).hexdigest()
    OBSERVATION = ObservationStore(STATE_DIR, proxy_hash=code_hash, raw_arguments=FEATURES.get("raw_arguments")).start()
    srv.observation_store = OBSERVATION
    print(f"[proxy] oc_payload_proxy pid={os.getpid()} listening on http://{a.bind}:{a.port} → default {DEFAULT_UPSTREAM} + routes "
          f"{sorted(ROUTES)}  features={FEATURES}  log={LOG_PATH}", flush=True)
    if ready := os.environ.get("OC_PROXY_READY_FILE"):
        Path(ready).write_text(str(os.getpid()), encoding="ascii")
    srv.serve_forever(poll_interval=.05)  # main thread must remain responsive to process-directed TERM
    OBSERVATION.retire()
    broker.stop()
    srv.drain()
    OBSERVATION.finish()  # only process retirement, after every accepted relay returned; no cutoff
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
