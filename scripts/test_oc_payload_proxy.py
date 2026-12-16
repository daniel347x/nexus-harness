"""Tests for proxy/oc_payload_proxy.py: multi-provider routing and the 429 backoff (Manager-Session-110, [ap:F29OSR]).

Stdlib + pytest only. A fake upstream on localhost plays the provider; the proxy runs in-process with tiny backoff
timings, so the whole file takes a few seconds.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import socket
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from email.message import Message
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("oc_payload_proxy", ROOT / "proxy" / "oc_payload_proxy.py")
proxy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(proxy)


class Upstream:
    """A fake provider: answers `script` statuses in order (repeating the last), then streams an SSE body on 200."""

    def __init__(self, script: list[int], retry_after: str | None = None, error_body: bytes = b'{"error":"rate limited"}',
                 error_headers: dict | None = None):
        self.script = list(script); self.calls: list[str] = []; self.retry_after = retry_after
        self.error_body = error_body; self.error_headers = error_headers or {}; self.seen_headers: list[list] = []
        up = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                up.calls.append(self.path); up.seen_headers.append(list(self.headers.items()))
                code = up.script[min(len(up.calls) - 1, len(up.script) - 1)]
                if code == 200:
                    self.send_response(200); self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
                    for part in (b"data: one\n\n", b"data: two\n\n"):
                        self.wfile.write(f"{len(part):X}\r\n".encode() + part + b"\r\n"); self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    msg = up.error_body
                    self.send_response(code)
                    if up.retry_after is not None:
                        self.send_header("retry-after", up.retry_after)
                    for k, v in up.error_headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(msg))); self.end_headers(); self.wfile.write(msg)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()


def _patch_route(monkeypatch, route_name: str, origin: str):
    """Point one route at a fake upstream. Routes are data now (config/transport_routes.json), so a test redirects
    route() for one route id instead of mutating a dict the proxy no longer has."""
    real = proxy.route

    def patched(path: str):
        name, real_origin, upstream_path = real(path)
        return (name, origin, upstream_path) if name == route_name else (name, real_origin, upstream_path)

    monkeypatch.setattr(proxy, "route", patched)


def _refusal_kind_fn(route: str):
    """The per-provider kind function for a route config/transport_routes.json marks `all_errors` (every error read)."""
    assert proxy._route_refusal_mode(route) == "all_errors", route
    return {"go": proxy.go_refusal_kind, "ollama": proxy.ollama_refusal_kind,
            "cmdcode": proxy.cmdcode_refusal_kind, "opendesign": proxy.opendesign_refusal_kind}[route]


@pytest.fixture()
def run_proxy(monkeypatch, tmp_path):
    servers = []
    stores = []

    def start(origin: str, **retry):
        _patch_route(monkeypatch, "openrouter", origin)
        _patch_route(monkeypatch, "anthropic", origin)
        cfg = dict(proxy.FEATURES["retry"], initial_s=0.05, max_wait_s=0.2, max_retry_after_s=0.3)
        cfg.update(retry)
        monkeypatch.setitem(proxy.FEATURES, "retry", cfg)
        monkeypatch.setitem(proxy.FEATURES, "log_summary", False)
        store = proxy.ObservationStore(tmp_path / str(len(servers))).start()
        stores.append(store)
        monkeypatch.setattr(proxy, "OBSERVATION", store)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), proxy.Relay)
        srv.observation_store = store
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()
    for store in stores:
        store.stop()
        store.worker.join(2)


def post(base: str, path: str, session: str = "ses_test"):
    req = urllib.request.Request(base + path, data=json.dumps({"model": "z-ai/glm-5.3-flashx"}).encode(),
                                 headers={"Content-Type": "application/json", "x-opencode-session-id": session}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_manager_sessions_get_the_1h_ttl_everything_else_keeps_cache_ttl():
    def body(system_first_line):
        return json.dumps({"model": "claude-opus-5-5", "max_tokens": 10,
                           "system": [{"type": "text", "text": system_first_line + "\nmore prompt",
                                       "cache_control": {"type": "ephemeral"}}],
                           "messages": [{"role": "user", "content": [{"type": "text", "text": "hi",
                                                                     "cache_control": {"type": "ephemeral"}}]}]}).encode()
    saved = dict(proxy.FEATURES)
    try:
        proxy.FEATURES.update({"cache_ttl": "5m", "ttl_by_lifetime_class": {"manager": "1h", "conductor": "1h"}})
        new, summary = proxy.transform_messages_body(body("Arbitrary reworded prompt"), {"x-oc-lifetime-class": "manager"})
        assert summary["manager"] is True and summary["conductor"] is False and summary["lifetime_class"] == "manager"
        assert summary["ttl_rewritten"] == "1h"
        assert {b["ttl"] for b in summary["breakpoints"]} == {"1h"}
        assert all(b["cache_control"]["ttl"] == "1h" for b in json.loads(new)["system"])
        # System text alone never grants manager/conductor 1h TTL without the typed lifetime-class header.
        new, summary = proxy.transform_messages_body(body("# CONVERSATION CONTINUITY AGENT"), {"x-oc-lifetime-class": "job"})
        assert summary["manager"] is False and summary["conductor"] is False
        assert {b["ttl"] for b in summary["breakpoints"]} == {"5m"}
        proxy.FEATURES["ttl_by_lifetime_class"] = {"manager": "5m", "conductor": "1h"}
        new, summary = proxy.transform_messages_body(body("reworded"), {"x-oc-lifetime-class": "manager"})
        assert {b["ttl"] for b in summary["breakpoints"]} == {"5m"}
        # Conductors wait on workers for many minutes: their own 1h exception, keyed on typed lifetime class.
        new, summary = proxy.transform_messages_body(body("Any conductor prompt"), {"x-oc-lifetime-class": "conductor"})
        assert summary["conductor"] is True and summary["manager"] is False
        assert {b["ttl"] for b in summary["breakpoints"]} == {"1h"}
        proxy.FEATURES["ttl_by_lifetime_class"] = {"manager": "1h"}   # a class with no override keeps cache_ttl
        new, summary = proxy.transform_messages_body(body("Any conductor prompt"), {"x-oc-lifetime-class": "conductor"})
        assert {b["ttl"] for b in summary["breakpoints"]} == {"5m"}
        # The retired private agent header is logged and stripped, never TTL authority.
        new, summary = proxy.transform_messages_body(body("reworded"), {"x-oc-agent": "manager"})
        assert summary["agent"] == "manager" and summary["lifetime_class"] is None
        assert {b["ttl"] for b in summary["breakpoints"]} == {"5m"}
    finally:
        proxy.FEATURES.clear(); proxy.FEATURES.update(saved)


def test_private_headers_drive_ttl_and_are_stripped_before_upstream(run_proxy):
    seen = []

    class Capture(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a):
            pass
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append({"headers": list(self.headers.items()), "body": self.rfile.read(n)})
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Capture)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = run_proxy(f"http://127.0.0.1:{srv.server_address[1]}")
        payload = json.dumps({"model": "claude-opus-5-5", "max_tokens": 10,
                              "system": [{"type": "text", "text": "prompt", "cache_control": {"type": "ephemeral"}}],
                              "messages": [{"role": "user", "content": "hi"}]}).encode()
        req = urllib.request.Request(
            base + "/v1/messages", data=payload, method="POST",
            headers={"Content-Type": "application/json", "x-oc-lifetime-class": "manager", "x-oc-agent": "manager"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
        assert len(seen) == 1
        sent_headers = {k.lower() for k, _ in seen[0]["headers"]}
        assert "x-oc-lifetime-class" not in sent_headers and "x-oc-agent" not in sent_headers
        sent = json.loads(seen[0]["body"])
        assert sent["system"][0]["cache_control"]["ttl"] == "1h"
    finally:
        srv.shutdown()


def test_route_mapping():
    assert proxy.route("/openrouter/api/v1/chat/completions")[0] == "openrouter"
    assert proxy.route("/openrouter/api/v1/chat/completions")[2] == "/api/v1/chat/completions"
    assert proxy.route("/openai/v1/responses")[1] == "https://api.openai.com"
    assert proxy.route("/kimi/coding/v1/chat/completions") == ("kimi", "https://api.kimi.ai", "/coding/v1/chat/completions")
    assert proxy.route("/zai/api/coding/paas/v4/chat/completions") == ("zai", "https://api.z.ai",
                                                                      "/api/coding/paas/v4/chat/completions")
    assert proxy.route("/go/zen/go/v1/chat/completions") == ("go", "https://opencode.ai", "/zen/go/v1/chat/completions")
    assert proxy.route("/ollama/v1/chat/completions") == ("ollama", "https://ollama.com", "/v1/chat/completions")
    assert proxy.route("/cmdcode/provider/v1/chat/completions") == ("cmdcode", "https://api.commandcode.ai",
                                                                             "/provider/v1/chat/completions")
    assert proxy.route("/opendesign/v1/chat/completions") == ("opendesign", "https://amr-link.open-design.ai",
                                                                         "/v1/chat/completions")
    assert proxy.route("/v1/messages") == ("anthropic", "https://api.anthropic.com", "/v1/messages")


def test_every_proxied_provider_in_the_config_has_its_route():
    """A new provider needs both halves: its config baseURL through the proxy and a route row for its prefix.
    xai is direct by design: on Dan's Grok subscription OAuth, a quota 429 must reach OpenCode at once, not after the
    proxy's ~25-minute backoff, and OpenCode's own xAI WebSocket transport cannot pass through the proxy."""
    config = json.loads((ROOT / "config" / "opencode.json").read_text(encoding="utf-8"))
    for provider, block in config["providers"].items():
        if provider == "xai":
            assert "baseURL" not in block["settings"], "xai goes direct to OpenCode's own api.x.ai endpoint"
            assert block["settings"]["headerTimeout"] == block["settings"]["chunkTimeout"] == 3600000
            continue
        url = block["settings"]["baseURL"]
        assert url.startswith("http://127.0.0.1:4097/"), provider
        assert block["settings"]["headerTimeout"] == block["settings"]["chunkTimeout"] == 3600000, provider
        name, origin, _ = proxy.route(url.split("4097", 1)[1])
        assert name == ("anthropic" if provider == "anthropic" else url.split("/")[3]), provider
    assert config["providers"]["kimi-code-plan-global"]["settings"]["baseURL"] == "http://127.0.0.1:4097/kimi/coding/v1"
    # The GLM Coding Plan's own chat-completions endpoint, not the metered API's /api/paas/v4.
    assert config["providers"]["zai-coding-plan"]["settings"]["baseURL"] == "http://127.0.0.1:4097/zai/api/coding/paas/v4"
    # OpenCode Go's own path, as its catalog entry gives it (https://opencode.ai/zen/go/v1).
    assert config["providers"]["opencode-go"]["settings"]["baseURL"] == "http://127.0.0.1:4097/go/zen/go/v1"


KIMI_RISK = (b'{"error":{"message":"You\'ve reached your concurrent request limit. Please wait for your ongoing requests '
             b'to finish and try again.","type":"rate_limit_reached_error"}}')
KIMI_QUOTA = (b'{"error":{"message":"You\'ve reached your 5-hour usage limit. Your quota will reset when the current '
              b'5-hour window ends.","type":"rate_limit_reached_error"}}')
KIMI_BUSY = b'{"error":{"message":"We\'re receiving too many requests at the moment. Please wait a moment and try again."}}'
KIMI_OVERLOAD = b'{"error":{"message":"The engine is currently overloaded, please try again later"}}'
OPENCODE_UA = "opencode/latest/2.2.6/opencode"


def post_kimi(base: str, session: str = "ses_kimi"):
    req = urllib.request.Request(base + "/kimi/coding/v1/chat/completions",
                                 data=json.dumps({"model": "k3.1-pro", "reasoning_effort": "max",
                                                  "prompt_cache_key": "ses_kimi"}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "x-opencode-session-id": session,
                                          "User-Agent": OPENCODE_UA, "Authorization": "Bearer synthetic-key"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_kimi_429_kinds():
    import gzip
    k = proxy.kimi_429_kind
    assert k(KIMI_RISK, None) == "risk_control"
    assert k(gzip.compress(KIMI_RISK), "gzip") == "risk_control"
    assert k(gzip.compress(KIMI_RISK)[:40], "gzip") in ("risk_control", "account_limit", "unreadable")   # cut: never transient
    assert k(zlib_deflate(KIMI_RISK), "deflate") == "risk_control"
    assert k(KIMI_QUOTA, "identity") == "account_limit"
    assert k(b'{"error":{"message":"Your credit balance is insufficient."}}', None) == "account_limit"
    assert k(KIMI_BUSY, None) == "transient" and k(gzip.compress(KIMI_OVERLOAD), "gzip") == "transient"
    assert k(b"", None) == "unreadable" and k(b"\x00garbage", "br") == "unreadable"
    assert k(b"not gzip", "gzip") == "unreadable"


def zlib_deflate(data: bytes) -> bytes:
    import zlib
    return zlib.compress(data)


@pytest.mark.parametrize("body,kind", [(KIMI_RISK, "risk_control"), (KIMI_QUOTA, "account_limit"), (b"", "unreadable")])
def test_kimi_stop_429_reaches_opencode_at_once_unchanged_with_should_retry_false(run_proxy, monkeypatch, body, kind):
    """Dan's stop sign (and every other non-transient Kimi 429): one upstream call, the body unchanged, and
    x-should-retry: false so OpenCode's own retry does not send it again either."""
    up = Upstream([429], retry_after="0", error_body=body, error_headers={"x-should-retry": "true"})
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "kimi", up.origin)
        code, headers, got = post_kimi(base)
        assert code == 429 and len(up.calls) == 1 and got == body
        assert headers.get_all("x-should-retry") == ["false"]                      # the upstream's "true" replaced
        assert "ses_kimi" not in proxy.status_payload("ses_kimi")["sessions"]          # never entered a backoff
    finally:
        up.close()


@pytest.mark.parametrize("body", [KIMI_BUSY, KIMI_OVERLOAD])
def test_kimi_transient_429_keeps_a_short_backoff_then_passes_unchanged(run_proxy, monkeypatch, body):
    up = Upstream([429], retry_after="0", error_body=body)
    try:
        base = run_proxy(up.origin, route_max_retries={"kimi": 2})
        _patch_route(monkeypatch, "kimi", up.origin)
        code, headers, got = post_kimi(base, session="ses_kimi_busy")
        assert code == 429 and len(up.calls) == 3 and got == body                 # 2 retries, not the general 10
        assert headers.get_all("x-should-retry") is None
        s = proxy.status_payload("ses_kimi_busy")["sessions"]["ses_kimi_busy"]
        assert s["phase"] == "gave_up" and s["max_retries"] == 2
    finally:
        up.close()


def test_kimi_transient_429_then_success_and_opencodes_user_agent_reaches_moonshot_unchanged(run_proxy, monkeypatch):
    up = Upstream([429, 200], retry_after="0", error_body=KIMI_OVERLOAD)
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "kimi", up.origin)
        code, _, got = post_kimi(base)
        assert code == 200 and b"data: one" in got and up.calls == ["/coding/v1/chat/completions"] * 2
        for seen in up.seen_headers:
            assert [v for k, v in seen if k.lower() == "user-agent"] == [OPENCODE_UA]   # one, byte-identical
            assert [v for k, v in seen if k.lower() == "authorization"] == ["Bearer synthetic-key"]
    finally:
        up.close()


def test_kimi_reply_headers_about_quota_are_logged(run_proxy, monkeypatch):
    up = Upstream([429], error_body=KIMI_QUOTA, error_headers={"X-RateLimit-Remaining": "0", "X-Request-Id": "r1"})
    records = []
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "kimi", up.origin)
        monkeypatch.setattr(proxy, "log_line", records.append)
        assert post_kimi(base)[0] == 429
        deadline = time.time() + 5
        while not records and time.time() < deadline:   # the record is written just after the reply's last byte
            time.sleep(0.02)
        rec = records[0]
        assert rec["kimi_429"] == "account_limit" and rec["kimi_headers"] == {"x-ratelimit-remaining": "0"}
        assert "x-request-id" in rec["kimi_header_names"] and rec["user_agent"] == OPENCODE_UA
        assert rec["model"] == "k3.1-pro" and rec["reasoning_effort"] == "max" and rec["prompt_cache_key"] is True
    finally:
        up.close()


def zai_error(code: str, message: str) -> bytes:
    return json.dumps({"error": {"code": code, "message": message}}).encode()


ZAI_RATE = zai_error("1302", "Rate limit reached for requests")
ZAI_OVERLOAD = zai_error("1305", "The service may be temporarily overloaded, please try again later")
ZAI_FAIR_USE = zai_error("1313", "Your account's current usage pattern does not comply with the Fair Usage Policy and your "
                                 "request frequency has been limited.")
ZAI_WINDOW = zai_error("1308", "Usage limit reached for 5 hour. Your limit will reset at 2026-11-09 03:00:00")
ZAI_WEEKLY = zai_error("1310", "Weekly/Monthly Limit Exhausted. Your limit will reset at 2026-11-15 00:00:00")


def post_zai(base: str, session: str = "ses_zai"):
    req = urllib.request.Request(base + "/zai/api/coding/paas/v4/chat/completions",
                                 data=json.dumps({"model": "glm-5.3", "reasoning_effort": "max",
                                                  "thinking": {"type": "enabled", "clear_thinking": False}}).encode(),
                                 method="POST",
                                 headers={"Content-Type": "application/json", "x-opencode-session-id": session,
                                          "User-Agent": OPENCODE_UA, "Authorization": "Bearer synthetic-key"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_zai_429_kinds():
    import gzip
    k = proxy.zai_429_kind
    assert k(ZAI_RATE, None) == "transient" and k(gzip.compress(ZAI_OVERLOAD), "gzip") == "transient"
    assert k(ZAI_FAIR_USE, None) == "fair_use" and k(zlib_deflate(ZAI_FAIR_USE), "deflate") == "fair_use"
    assert k(b'{"error":{"code":1313,"message":"limited"}}', None) == "fair_use"           # a numeric code too
    for code in ("1113", "1308", "1309", "1310", "1311", "1314", "1315", "1316", "1317", "1318", "1319", "1320", "1321"):
        assert k(zai_error(code, "anything"), "identity") == "account_limit", code
    assert k(zai_error("1399", "Rate limit reached for requests"), None) == "account_limit"   # an unknown code: stop
    assert k(b"Rate limit reached for requests", None) == "transient"                      # no code: the message
    assert k(b'{"error":{"message":"something new"}}', None) == "account_limit"
    assert k(b"", None) == "unreadable" and k(b"\x00garbage", "br") == "unreadable"
    assert k(gzip.compress(ZAI_FAIR_USE)[:30], "gzip") != "transient"                        # cut: never transient
    # the code the request log carries beside the kind (the usage database's refusals table stores it)
    assert proxy.zai_code_of(ZAI_WINDOW, None) == "1308" and proxy.zai_code_of(ZAI_FAIR_USE, None) == "1313"
    assert proxy.zai_code_of(b"", None) is None and proxy.zai_code_of(b'{"error":{"message":"x"}}', None) is None


def test_go_code_of_names_the_typed_marker():
    assert proxy.go_code_of(400, GO_LIMIT, None) == "GoUsageLimitError"
    assert proxy.go_code_of(402, b"{}", None) == "GoUsageLimitError"        # a 402 is a used-up window here too
    assert proxy.go_code_of(400, GO_CAPACITY, None) == "prefill_cap_refused"   # the gateway's own [label]
    assert proxy.go_code_of(400, b"the cell is at capacity; retry shortly (after 5 s)", None) == "cell_at_capacity"
    assert proxy.go_code_of(500, b"internal", None) is None


@pytest.mark.parametrize("body,kind,code", [(ZAI_FAIR_USE, "fair_use", "1313"), (ZAI_WINDOW, "account_limit", "1308"),
                                            (ZAI_WEEKLY, "account_limit", "1310"), (b"", "unreadable", None)])
def test_zai_stop_429_reaches_opencode_at_once_unchanged_with_should_retry_false(run_proxy, monkeypatch, body, kind, code):
    """The Fair Usage restriction (Dan's stop sign) and every used-up window, balance or plan: one upstream call, the
    body unchanged, and x-should-retry: false so OpenCode's own retry does not send it again either."""
    up = Upstream([429], retry_after="0", error_body=body, error_headers={"x-should-retry": "true"})
    records = []
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "zai", up.origin)
        monkeypatch.setitem(proxy.FEATURES, "log_summary", True)
        monkeypatch.setattr(proxy, "log_line", records.append)
        code_status, headers, got = post_zai(base)
        assert code_status == 429 and len(up.calls) == 1 and got == body
        assert headers.get_all("x-should-retry") == ["false"]
        assert "ses_zai" not in proxy.status_payload("ses_zai")["sessions"]
        deadline = time.time() + 5
        while not records and time.time() < deadline:
            time.sleep(0.02)
        assert records[0]["zai_429"] == kind
        assert records[0].get("refusal_code") == code   # the body's own code, for the usage database's refusals table
    finally:
        up.close()


@pytest.mark.parametrize("body", [ZAI_RATE, ZAI_OVERLOAD])
def test_zai_transient_429_keeps_a_short_backoff_then_passes_unchanged(run_proxy, monkeypatch, body):
    up = Upstream([429], retry_after="0", error_body=body)
    try:
        base = run_proxy(up.origin, route_max_retries={"zai": 2})
        _patch_route(monkeypatch, "zai", up.origin)
        code, headers, got = post_zai(base, session="ses_zai_busy")
        assert code == 429 and len(up.calls) == 3 and got == body                 # 2 retries, not the general 10
        assert headers.get_all("x-should-retry") is None
        s = proxy.status_payload("ses_zai_busy")["sessions"]["ses_zai_busy"]
        assert s["phase"] == "gave_up" and s["max_retries"] == 2
    finally:
        up.close()


def test_zai_default_budget_is_short():
    assert proxy.FEATURES["retry"]["route_max_retries"]["zai"] == 5


def test_zai_transient_429_then_success_and_opencodes_user_agent_reaches_zai_unchanged(run_proxy, monkeypatch):
    up = Upstream([429, 200], retry_after="0", error_body=ZAI_RATE,
                  error_headers={"X-RateLimit-Remaining": "0", "X-Request-Id": "r1"})
    records = []
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "zai", up.origin)
        monkeypatch.setitem(proxy.FEATURES, "log_summary", True)
        monkeypatch.setattr(proxy, "log_line", records.append)
        code, _, got = post_zai(base)
        assert code == 200 and b"data: one" in got and up.calls == ["/api/coding/paas/v4/chat/completions"] * 2
        for seen in up.seen_headers:
            assert [v for k, v in seen if k.lower() == "user-agent"] == [OPENCODE_UA]   # one, byte-identical
            assert [v for k, v in seen if k.lower() == "authorization"] == ["Bearer synthetic-key"]
        deadline = time.time() + 5
        while not records and time.time() < deadline:
            time.sleep(0.02)
        rec = records[0]
        assert rec["model"] == "glm-5.3" and rec["reasoning_effort"] == "max" and rec["user_agent"] == OPENCODE_UA
        assert rec["thinking"] == {"type": "enabled", "clear_thinking": False} and "zai_header_names" in rec
    finally:
        up.close()


GO_CAPACITY = (b'{"error":{"type":"server_error","message":"Upstream request failed: [prefill_cap_refused] the cell is '
               b'at capacity; retry shortly (after 5 s)"}}')
GO_TTFT = (b'{"error":{"type":"server_error","message":"Upstream request failed: [ttft_admission_refused] the cell is '
           b'at capacity; retry shortly (after 14 s)"}}')
GO_LIMIT = (b'{"type":"error","error":{"type":"GoUsageLimitError","message":"Subscription quota exceeded",'
            b'"metadata":{"limitName":"5 hour"}}}')
GO_BAD_REQUEST = b'{"error":{"type":"invalid_request_error","message":"messages: at least one message is required"}}'


def post_go(base: str, session: str = "ses_go"):
    req = urllib.request.Request(base + "/go/zen/go/v1/chat/completions",
                                 data=json.dumps({"model": "deepseek-v4.1-flash", "reasoning_effort": "max"}).encode(),
                                 method="POST",
                                 headers={"Content-Type": "application/json", "x-opencode-session-id": session,
                                          "User-Agent": OPENCODE_UA, "Authorization": "Bearer synthetic-key"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_go_refusal_kinds_and_hint():
    import gzip
    k = proxy.go_refusal_kind
    assert k(400, GO_CAPACITY, None) == "capacity" and k(400, gzip.compress(GO_TTFT), "gzip") == "capacity"
    assert k(429, GO_CAPACITY, None) == "capacity" and k(503, GO_TTFT, "identity") == "capacity"   # any status
    assert k(429, GO_LIMIT, None) == "account_limit" and k(402, b"", None) == "account_limit"
    assert k(429, b'{"error":{"type":"FreeUsageLimitError","message":"Rate limit exceeded."}}', None) == "account_limit"
    assert k(429, b'{"error":{"type":"BudgetLimitError","metadata":{"coverage":"models"}}}', None) == "account_limit"
    assert k(400, GO_BAD_REQUEST, None) == "other" and k(500, b"", None) == "other" and k(429, b"", None) == "other"
    assert proxy.body_retry_after(GO_CAPACITY, None) == 5 and proxy.body_retry_after(gzip.compress(GO_TTFT), "gzip") == 14
    assert proxy.body_retry_after(GO_LIMIT, None) is None


def test_go_capacity_400_is_retried_like_a_429_then_succeeds(run_proxy, monkeypatch):
    """The cell's HTTP 400 is no rejected request: retried here (OpenCode never would), then the stream relayed."""
    up = Upstream([400, 400, 200], error_body=GO_CAPACITY.replace(b"after 5 s", b"after 0 s"))
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "go", up.origin)
        code, headers, got = post_go(base, session="ses_go_ok")
        assert code == 200 and b"data: one" in got and up.calls == ["/zen/go/v1/chat/completions"] * 3
        assert headers.get_all("x-should-retry") is None
        for seen in up.seen_headers:
            assert [v for k, v in seen if k.lower() == "user-agent"] == [OPENCODE_UA]
        assert proxy.status_payload("ses_go_ok")["sessions"]["ses_go_ok"]["phase"] == "recovered"
    finally:
        up.close()


@pytest.mark.parametrize("status,body", [(400, GO_CAPACITY), (503, b"upstream connect error")])
def test_go_refusal_stops_at_the_time_budget_then_passes_with_should_retry_false(run_proxy, monkeypatch, status, body):
    """A couple of minutes at most (here 0.6 s), however many retries the count allows; then x-should-retry: false,
    so OpenCode does not start the same budget over and the helper's fallback takes over."""
    up = Upstream([status], error_body=body)
    records = []
    try:
        base = run_proxy(up.origin, route_max_retries={"go": 50}, route_retry_budget_s={"go": 0.6})
        _patch_route(monkeypatch, "go", up.origin)
        monkeypatch.setitem(proxy.FEATURES, "log_summary", True)
        monkeypatch.setattr(proxy, "log_line", records.append)
        t0 = time.time()
        code, headers, got = post_go(base, session="ses_go_full")
        assert code == status and got == body and time.time() - t0 < 2
        assert 2 <= len(up.calls) < 50                                    # retried, and stopped by time, not count
        assert headers.get_all("x-should-retry") == ["false"]
        assert proxy.status_payload("ses_go_full")["sessions"]["ses_go_full"]["phase"] == "gave_up"
        deadline = time.time() + 5
        while not records and time.time() < deadline:
            time.sleep(0.02)
        assert records[0]["go_refusal"] == ("capacity" if status == 400 else "other")
        assert records[0].get("refusal_code") == ("prefill_cap_refused" if status == 400 else None)
        assert records[0]["reasoning_effort"] == "max"
    finally:
        up.close()


def test_go_usage_limit_reaches_opencode_at_once_with_should_retry_false(run_proxy, monkeypatch):
    up = Upstream([429], retry_after="0", error_body=GO_LIMIT)
    records = []
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "go", up.origin)
        monkeypatch.setitem(proxy.FEATURES, "log_summary", True)
        monkeypatch.setattr(proxy, "log_line", records.append)
        code, headers, got = post_go(base, session="ses_go_limit")
        assert code == 429 and len(up.calls) == 1 and got == GO_LIMIT
        assert headers.get_all("x-should-retry") == ["false"]
        assert "ses_go_limit" not in proxy.status_payload("ses_go_limit")["sessions"]
        deadline = time.time() + 5
        while not records and time.time() < deadline:
            time.sleep(0.02)
        assert records[0]["refusal_code"] == "GoUsageLimitError"   # the typed marker, for the refusals table
    finally:
        up.close()


def test_go_other_400_is_not_retried_and_passes_unchanged(run_proxy, monkeypatch):
    up = Upstream([400], error_body=GO_BAD_REQUEST)
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, "go", up.origin)
        code, headers, got = post_go(base, session="ses_go_bad")
        assert code == 400 and len(up.calls) == 1 and got == GO_BAD_REQUEST
        assert headers.get_all("x-should-retry") is None
    finally:
        up.close()


def test_go_default_budget_is_about_two_minutes():
    """The defaults on the evidence (#62306): refusals arrive ~10 s after sending and suggest 2-59 s; retrying at 5 s
    cannot win while the cell is busy, so the waits grow. With 10-second refusals the last retry starts by ~115 s."""
    cfg = proxy.FEATURES["retry"]
    assert cfg["route_max_retries"]["go"] == 6 and cfg["route_retry_budget_s"]["go"] == 150
    elapsed, retries = 10.0, 0
    while retries < cfg["route_max_retries"]["go"]:
        wait = proxy.backoff_s(retries + 1, cfg, 5)
        if elapsed + wait > cfg["route_retry_budget_s"]["go"]:
            break
        elapsed += wait + 10.0; retries += 1
    assert retries == 4 and 110 < elapsed < 150


# Documented and reported refusal bodies from the research [ap:TBZQ6O], not a live provider probe.
OLLAMA_LIMIT = b'{"error":"you have reached your monthly usage limit, upgrade or add usage credits"}'
OLLAMA_QUEUE = b'{"error":"timed out waiting for a concurrent request slot"}'
CMDCODE_LIMIT = b'{"error":{"message":"You\'ve reached your 5-hour usage limit. Resets in 2h 41m (3:00 PM).","type":"rate_limit_error"}}'
CMDCODE_RATE = b'{"error":{"code":"rate_limit_error","message":"Rate-limited by the upstream. Retry with backoff."}}'
CMDCODE_UNAVAILABLE = b'{"error":{"code":"model_temporarily_unavailable","message":"Temporarily unavailable"}}'
OPENDESIGN_RPM = b'{"code":"tier_limit_exceeded","message":"membership rpm limit exceeded: 101/100 resets 2026-11-18T18:00:30Z"}'
OPENDESIGN_LIMIT = b'{"error":{"code":"model_limit_exceeded","message":"You have reached the 5-hour usage limit for deepseek-v4.1-flash. Try again after 2026-11-18T19:00:00Z"}}'
OPENDESIGN_EMPTY = b'{"error":{"code":"insufficient_balance","message":"Insufficient balance"}}'


@pytest.mark.parametrize("route,status,body,kind,code", [
    ("ollama", 429, OLLAMA_LIMIT, "account_limit", "monthly_usage_limit"),
    ("ollama", 402, b'{"error":"this model uses extra usage only; add extra usage or turn on auto reload"}',
     "account_limit", "extra_usage"),
    ("ollama", 429, OLLAMA_QUEUE, "capacity", "concurrent_request_slot"),
    ("cmdcode", 429, CMDCODE_LIMIT, "account_limit", "rate_limit_error"),
    ("cmdcode", 429, CMDCODE_RATE, "capacity", "rate_limit_error"),
    ("cmdcode", 502, CMDCODE_UNAVAILABLE, "capacity", "model_temporarily_unavailable"),
    ("cmdcode", 403, b'{"error":{"code":"upgrade_required"}}', "account_limit", "upgrade_required"),
    ("cmdcode", 422, b'{"error":{"code":"cmd_zdr_no_providers"}}', "other", "cmd_zdr_no_providers"),
    ("opendesign", 400, OPENDESIGN_RPM, "capacity", "tier_limit_exceeded"),
    ("opendesign", 400, OPENDESIGN_LIMIT, "account_limit", "model_limit_exceeded"),
    ("opendesign", 429, OPENDESIGN_EMPTY, "account_limit", "insufficient_balance"),
    ("opendesign", 500, b'{"code":"internal_error","message":"failed to evaluate membership entitlement"}',
     "account_limit", "internal_error"),
    ("opendesign", 503, b'{"error":{"code":"workspace_billing_scope_unavailable"}}',
     "capacity", "workspace_billing_scope_unavailable"),
    ("opendesign", 401, b'{"code":"invalid_api_key"}', "other", "invalid_api_key"),
    ("opendesign", 403, b'{"error":{"code":"tier_model_not_entitled"}}', "other", "tier_model_not_entitled"),
])
def test_new_plan_refusal_kinds_and_codes(route, status, body, kind, code):
    import gzip
    classify = _refusal_kind_fn(route)
    assert classify(status, body, None) == kind
    assert classify(status, gzip.compress(body), "gzip") == kind
    assert proxy.classify_code(route, kind, status, body, None) == code


@pytest.mark.parametrize("route", ["ollama", "cmdcode", "opendesign"])
def test_new_plan_unknown_errors_do_not_invent_account_refusals(route):
    classify = _refusal_kind_fn(route)
    for body, encoding in ((b"", None), (b"bad gzip", "gzip"), (b"opaque", "br"), (b'{"message":"something new"}', None)):
        assert classify(429, body, encoding) == "other"
        assert proxy.classify_code(route, "other", 429, body, encoding) is None
    assert classify(402, b"", None) == "account_limit"
    assert proxy._route_refusal_mode(route) != "429_only"
    assert proxy.FEATURES["retry"]["route_max_retries"][route] == 6
    assert proxy.FEATURES["retry"]["route_retry_budget_s"][route] == 150


def test_opendesign_reset_hint_supports_both_envelopes_offsets_and_bad_dates(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(proxy.time, "time", lambda: datetime(2026, 11, 18, 18, tzinfo=timezone.utc).timestamp())
    assert proxy.body_retry_after(OPENDESIGN_RPM, None) == 30
    assert proxy.body_retry_after(OPENDESIGN_RPM.replace(b"18:00:30Z", b"13:00:30-05:00"), None) == 30
    assert proxy.body_retry_after(OPENDESIGN_RPM.replace(b"18:00:30Z", b"17:59:30Z"), None) == 0
    assert proxy.body_retry_after(OPENDESIGN_RPM.replace(b"2026-11-18", b"2026-99-18"), None) is None
    assert proxy.body_retry_after(b'{"error":{"message":"membership concurrency limit exceeded; resets 2026-11-18T18:00:30Z"}}',
                                  None) == 30
    assert proxy.body_retry_after(OPENDESIGN_LIMIT, None) is None  # an account window passes at once


NEW_PLAN_PATHS = {"ollama": "/ollama/v1/chat/completions", "cmdcode": "/cmdcode/provider/v1/chat/completions",
                  "opendesign": "/opendesign/v1/chat/completions"}


def post_plan(base, route):
    req = urllib.request.Request(base + NEW_PLAN_PATHS[route],
        data=json.dumps({"model": "deepseek-v4.1-flash", "reasoning_effort": "max", "max_tokens": 90000}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": OPENCODE_UA,
                 "Authorization": "Bearer synthetic-key", "x-opencode-session-id": "ses_plan"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


@pytest.mark.parametrize("route,status,body", [
    ("ollama", 429, OLLAMA_LIMIT), ("cmdcode", 429, CMDCODE_LIMIT), ("opendesign", 400, OPENDESIGN_LIMIT),
    ("opendesign", 500, b'{"code":"internal_error","message":"failed to evaluate membership entitlement"}'),
])
def test_new_plan_account_limits_pass_once_unchanged(run_proxy, monkeypatch, route, status, body):
    up = Upstream([status], error_body=body, error_headers={"x-should-retry": "true"})
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, route, up.origin)
        code, headers, got = post_plan(base, route)
        assert code == status and got == body and len(up.calls) == 1
        assert headers.get_all("x-should-retry") == ["false"]
    finally:
        up.close()


@pytest.mark.parametrize("route,status,body", [
    ("ollama", 429, OLLAMA_QUEUE), ("cmdcode", 502, CMDCODE_UNAVAILABLE), ("opendesign", 400, OPENDESIGN_RPM),
])
def test_new_plan_capacity_retries_then_relays_and_logs_code(run_proxy, monkeypatch, route, status, body):
    up = Upstream([status, 200], error_body=body)
    records = []
    try:
        base = run_proxy(up.origin)
        _patch_route(monkeypatch, route, up.origin)
        monkeypatch.setattr(proxy, "log_line", records.append)
        code, _, got = post_plan(base, route)
        assert code == 200 and b"data: one" in got and len(up.calls) == 2
        assert up.calls == [NEW_PLAN_PATHS[route].removeprefix("/" + route)] * 2
        assert all(dict((k.lower(), v) for k, v in seen)["user-agent"] == OPENCODE_UA for seen in up.seen_headers)
        deadline = time.time() + 5
        while not records and time.time() < deadline:
            time.sleep(0.02)
        assert records[0]["refusal_code"] == proxy.classify_code(route, "capacity", status, body, None)
        assert records[0]["reasoning_effort"] == "max"
    finally:
        up.close()


@pytest.mark.parametrize("route,status,body", [
    ("ollama", 429, OLLAMA_QUEUE), ("cmdcode", 429, CMDCODE_RATE), ("opendesign", 400, OPENDESIGN_RPM),
])
def test_new_plan_spent_retry_budget_passes_with_no_second_budget(run_proxy, monkeypatch, route, status, body):
    up = Upstream([status], error_body=body)
    try:
        base = run_proxy(up.origin, route_max_retries={route: 6}, route_retry_budget_s={route: 0})
        _patch_route(monkeypatch, route, up.origin)
        code, headers, got = post_plan(base, route)
        assert code == status and got == body and len(up.calls) == 1
        assert headers.get_all("x-should-retry") == ["false"]  # also covers an Ollama reply queued past 150 seconds
    finally:
        up.close()


def test_new_plan_config_limits_and_zdr_are_model_scoped():
    providers = json.loads((ROOT / "config" / "opencode.json").read_text())["providers"]
    assert set(providers["ollama-cloud"]) == {"settings"}
    cmd = providers["commandcode"]
    assert cmd["models"] == {"deepseek/deepseek-v4.1-flash": {"headers": {"x-cmd-zdr": "1"}}}
    assert "headers" not in cmd["settings"]  # Fast refuses this header; it must never inherit it
    model = providers["opendesign"]["models"]["deepseek-v4.1-flash"]
    assert providers["opendesign"]["package"] == "@ai-sdk/openai-compatible"
    assert model["limit"] == {"context": 1048000, "output": 65536}
    assert model["cost"] == {"input": 0.30, "output": 1.20, "cache": {"read": 0.006}}
    assert model["capabilities"]["tools"] is True  # OpenCode 2.3 takes a Boolean, not {"supported": true}
    december = providers["opendesign"]["models"]["deepseek-v4.1-flash-1214"]
    assert december["limit"] == {"context": 1048000, "output": 32000}
    assert december["cost"] == model["cost"] and december["capabilities"] == model["capabilities"]
    routing = providers["openrouter"]["models"]["deepseek/deepseek-v4.1-flash-1214"]["body"]["provider"]
    assert routing == {"order": ["together", "modal"], "allow_fallbacks": True, "ignore": ["fireworks"]}


def test_backoff_schedule_and_retry_after():
    cfg = proxy.FEATURES["retry"]
    waits = [proxy.backoff_s(n, cfg, None) for n in range(1, 11)]
    assert waits[:4] == [5, 10, 20, 40] and max(waits) == 300
    assert 1400 < sum(waits) < 1600                      # ≈ 25 minutes in all, well under the one-hour headerTimeout
    assert proxy.backoff_s(1, cfg, 120) == 120           # a longer retry-after wins
    assert proxy.backoff_s(1, cfg, 99999) == 900         # …capped
    assert proxy.parse_retry_after([("Retry-After", "7")]) == 7
    assert proxy.parse_retry_after([("retry-after-ms", "1500")]) == 1.5


def test_429s_are_retried_then_stream_relayed(run_proxy):
    up = Upstream([429, 429, 200], retry_after="0")
    try:
        base = run_proxy(up.origin)
        code, body = post(base, "/openrouter/api/v1/chat/completions")
        assert code == 200 and b"data: one" in body and b"data: two" in body
        assert up.calls == ["/api/v1/chat/completions"] * 3     # prefix stripped, three attempts
        st = json.loads(urllib.request.urlopen(base + "/_proxy/status?session=ses_test", timeout=5).read())
        s = st["sessions"]["ses_test"]
        assert s["phase"] == "recovered" and s["attempt"] == 3 and s["model"] == "z-ai/glm-5.3-flashx"
    finally:
        up.close()


def test_gives_up_after_max_retries_and_passes_the_429_on(run_proxy):
    up = Upstream([429])
    try:
        base = run_proxy(up.origin, max_retries=2)
        code, _ = post(base, "/openrouter/api/v1/chat/completions", session="ses_b")
        assert code == 429 and len(up.calls) == 3
        assert proxy.status_payload("ses_b")["sessions"]["ses_b"]["phase"] == "gave_up"
    finally:
        up.close()


def test_non_retryable_status_is_not_retried(run_proxy):
    up = Upstream([400])
    try:
        base = run_proxy(up.origin)
        code, _ = post(base, "/v1/messages", session="ses_c")     # unprefixed → default (Anthropic) route
        assert code == 400 and len(up.calls) == 1 and "ses_c" not in proxy.status_payload("ses_c")["sessions"]
    finally:
        up.close()


def test_oc_seat_wait_reporting_lines():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import oc_seat
    msgs = [{"type": "assistant"},
            {"type": "assistant", "retry": {"attempt": 3, "at": 1, "error": {"type": "api", "message": "x"}},
             "error": {"type": "api", "status": 429, "message": "rate limited upstream"}}]
    assert oc_seat._last_api_error(msgs) == "api 429 (after retry 3): rate limited upstream"
    assert oc_seat._last_api_error([{"type": "assistant"}]) is None
    line = oc_seat.fmt_retry_state({"phase": "backoff", "last_status": 429, "route": "openrouter",
                                    "model": "z-ai/glm-5.3-flashx", "attempt": 4, "max_retries": 10, "next_in_s": 80})
    assert "retry 4/10" in line and "not hung" in line


def test_client_hangup_stops_the_retries(run_proxy):
    up = Upstream([429])
    try:
        base = run_proxy(up.origin, initial_s=0.5, max_wait_s=0.5, max_retries=50)
        port = int(base.rsplit(":", 1)[1])
        body = b'{"model":"m"}'
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(b"POST /openrouter/x HTTP/1.1\r\nHost: x\r\nx-opencode-session-id: ses_d\r\nContent-Length: "
                  + str(len(body)).encode() + b"\r\n\r\n" + body)
        time.sleep(1.2)
        s.close()
        time.sleep(1.5)
        n = len(up.calls)
        time.sleep(1.5)
        assert len(up.calls) == n and n < 6
        assert proxy.status_payload("ses_d")["sessions"]["ses_d"]["phase"] == "abandoned"
    finally:
        up.close()


def test_effort_updates_folded_last_wins_and_untouched_without_them():
    f = proxy.transform_responses_body
    plain = json.dumps({"reasoning": {"effort": "medium"}, "input": [{"type": "message", "content": "configuration_update"}]}).encode()
    assert f(plain)[0] is plain                                   # no item (the word only in text): original bytes
    body = json.dumps({"reasoning": {"summary": "auto"}, "input": [
        {"type": "configuration_update", "reasoning": {"effort": "xhigh"}}, {"type": "message"},
        {"type": "configuration_update", "reasoning": {"effort": "medium"}}, {"type": "message"}]}).encode()
    out, summary = f(body)
    j = json.loads(out)
    assert j["reasoning"] == {"summary": "auto", "effort": "medium"}
    assert [i["type"] for i in j["input"]] == ["message", "message"]
    assert summary["effort_updates_folded"] == 2


def memory_relay(monkeypatch, store, *, chunks=None, write_fail=None, flush_fail=None, read_fail=False, headers=None):
    """Run the actual Relay._forward with controlled transport edges, no service or timeout policy."""
    upstream = SimpleNamespace(requests=[], closed=False)
    chunks = iter(chunks or [b'data: {"type":"response.completed"}\n\n'])
    class Response:
        status = 200
        reason = "OK"
        def getheaders(self):
            return [("content-type", "text/event-stream"), ("x-test-end-to-end", "unchanged"), ("x-oc-observe-response", "not-hop-by-hop")]
        def read1(self, n):
            if read_fail:
                raise ConnectionResetError("SENTINEL_SECRET")
            return next(chunks, b"")
    class Connection:
        def __init__(self, *args, **kwargs):
            pass
        def request(self, *args, **kwargs):
            upstream.requests.append((args, kwargs))
        def getresponse(self):
            return Response()
        def close(self):
            upstream.closed = True
    class Writer:
        def __init__(self):
            self.writes = []; self.flushes = 0
        def write(self, data):
            self.writes.append(data)
            if write_fail == len(self.writes):
                raise BrokenPipeError("SENTINEL_SECRET")
            return len(data)
        def flush(self):
            self.flushes += 1
            if flush_fail == self.flushes:
                raise ConnectionResetError("SENTINEL_SECRET")
    monkeypatch.setattr(proxy, "HTTPConnection", Connection)
    _patch_route(monkeypatch, "openai", "http://127.0.0.1:1")
    monkeypatch.setitem(proxy.FEATURES, "log_summary", False)
    relay = object.__new__(proxy.Relay)
    relay.command = "POST"; relay.path = "/openai/v1/responses"
    relay.headers = Message()
    for k, v in {"Content-Length": "2", "x-opencode-session-id": "ses_memory", **(headers or {})}.items():
        relay.headers[k] = v
    relay.rfile = io.BytesIO(b"{}")
    relay.wfile = Writer()
    relay.server = SimpleNamespace(observation_store=store)
    relay.sent_headers = []
    relay.send_response = lambda *args: None
    relay.send_header = lambda *args: relay.sent_headers.append(args)
    relay.end_headers = lambda: None
    records = []
    monkeypatch.setattr(proxy, "log_line", records.append)
    return relay, upstream, records


@pytest.mark.parametrize("block", ["parser", "native_read", "usage_write", "persistence", "cleanup", "argument_capture"])
def test_relay_end_and_return_visible_while_observer_is_blocked(monkeypatch, tmp_path, block):
    """T07: explicit interleaving barriers, including the actual first/next/final writes and return."""
    from stream_observation import ObservationStore, ResponseObserver
    store = ObservationStore(tmp_path / "proxy")
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    def hold(*args, **kwargs):
        entered.set()
        assert release.wait(10)
    if block == "parser":
        original = ResponseObserver.feed
        def feed(self, chunk):
            hold(); return original(self, chunk)
        monkeypatch.setattr(ResponseObserver, "feed", feed)
    elif block == "native_read":
        monkeypatch.setattr(store, "_tail_native", hold)
    elif block == "usage_write":
        monkeypatch.setattr(store, "_write_usage", hold)
    elif block == "persistence":
        monkeypatch.setattr(store, "_persist", hold)
    elif block == "argument_capture":
        # Even a blocked diagnostic writer is strictly off the relay/return path.
        monkeypatch.setattr(store.raw_arguments, "finish", hold)
    else:
        # Cleanup is independently held by its own caller. The relay never calls/joins it.
        monkeypatch.setattr(store, "stop", hold)
    store.start()
    cleanup = threading.Thread(target=store.stop) if block == "cleanup" else None
    if cleanup:
        cleanup.start()
    if block in ("native_read", "persistence", "cleanup"):
        assert entered.wait(5)
    prefix = b'data: {"type":"response.in_progress"}\n\n'
    terminal = b'data: {"type":"response.completed"}\n\n'
    relay, upstream, records = memory_relay(monkeypatch, store, chunks=[prefix, terminal])
    writer = relay.wfile
    def run():
        relay._forward(); returned.set()
    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert entered.wait(5) and returned.wait(5), "forwarding/return must not join the observer"
        relay.wfile = io.BytesIO()
        relay.path = "/_proxy/status?session=ses_memory"
        relay._status_endpoint()  # real endpoint while the actual observer is held, not a parser-side replica
        state = json.loads(relay.wfile.getvalue())
        assert len(state.get("streams", [])) == 1
        fact = state["streams"][0]
        assert fact["relay_phase"] == "normal_end" and fact["upstream_eof"]
        assert fact["terminator_written"] and fact["terminator_flushed"] and fact["unresolved"]
        assert fact["exchange_id"] == records[0]["exchange_id"] and fact["proxy_attempt"] == 1
        assert writer.writes == [f"{len(b):X}\r\n".encode() + b + b"\r\n" for b in (prefix, terminal)] + [b"0\r\n\r\n"]
        assert upstream.closed and writer.flushes == 3
    finally:
        release.set(); thread.join(5)
        if cleanup:
            cleanup.join(5)
        store.stop_event.set(); store.offer("stop", None); store.worker.join(5)
    assert not thread.is_alive() and not store.worker.is_alive()


@pytest.mark.parametrize("edge", ["read", "chunk_write", "chunk_flush", "terminator_write", "terminator_flush"])
def test_actual_error_edges_never_become_normal_end(monkeypatch, tmp_path, edge):
    store = proxy.ObservationStore(tmp_path)
    relay, _, _ = memory_relay(monkeypatch, store, read_fail=edge == "read", write_fail={"chunk_write": 1, "terminator_write": 2}.get(edge),
                               flush_fail={"chunk_flush": 1, "terminator_flush": 2}.get(edge))
    relay._forward()
    fact = store.snapshot()["streams"][0]
    assert fact["relay_phase"] == ("read_error" if edge == "read" else "write_error")
    assert fact["upstream_eof"] == edge.startswith("terminator")
    assert not fact["terminator_flushed"]
    if edge in ("chunk_write", "chunk_flush"):
        assert fact["upstream_bytes"] > 0 and fact["downstream_bytes"] == 0 and fact["delivery"] == "unknown"
        jobs = []
        while not store.jobs.empty():
            jobs.append(store.jobs.get())
        assert any(k == "chunk" for k, _ in jobs), "even a failed downstream write hands off actual upstream bytes"
    assert "SENTINEL_SECRET" not in json.dumps(fact)


def test_private_request_headers_stripped_without_polluting_response_headers(monkeypatch, tmp_path):
    import uuid
    store = proxy.ObservationStore(tmp_path)
    headers = {"x-oc-observe-schema": "2", "x-oc-observe-call-id": str(uuid.uuid4()),
               "x-oc-observe-native-epoch": str(uuid.uuid4()), "x-oc-observe-plugin-generation": str(uuid.uuid4()),
               "x-oc-observe-kind": "primary", "x-oc-observe-future-private": "must-not-escape",
               "session-id": "ses_cache_affinity", "Authorization": "synthetic-key"}
    relay, upstream, records = memory_relay(monkeypatch, store, headers=headers)
    relay._forward()
    sent = upstream.requests[0][1]["headers"]
    assert not any(k.lower().startswith("x-oc-observe-") for k in sent)
    assert sent["session-id"] == "ses_cache_affinity" and sent["Authorization"] == "synthetic-key"
    assert ("x-oc-observe-response", "not-hop-by-hop") in relay.sent_headers
    assert "x-oc-observe-schema" not in proxy.HOP_BY_HOP
    assert records[0]["call_id"] == headers["x-oc-observe-call-id"]


def test_the_forwarded_user_agent_is_logged_exactly_as_sent(monkeypatch, tmp_path):
    store = proxy.ObservationStore(tmp_path)
    relay, upstream, records = memory_relay(monkeypatch, store, headers={"user-agent": OPENCODE_UA})
    relay._forward()
    assert upstream.requests[0][1]["headers"]["user-agent"] == OPENCODE_UA == records[0]["user_agent"]


def test_usage_log_independent_of_summary_switch_original_effort_and_no_usage_invention(monkeypatch, tmp_path):
    store = proxy.ObservationStore(tmp_path / "proxy", usage_dir=tmp_path / "usage")
    monkeypatch.setitem(proxy.FEATURES, "log_summary", False)
    relay, _, records = memory_relay(monkeypatch, store)
    original = b'{"model":"m","reasoning":{"effort":"medium"},"input":[{"type":"configuration_update","reasoning":{"effort":"xhigh"}}]}'
    relay.rfile = io.BytesIO(original); relay.headers.replace_header("Content-Length", str(len(original)))
    relay._forward()
    while not store.jobs.empty():
        store._consume(*store.jobs.get())
    usage = json.loads((tmp_path / "usage" / "openai-usage.jsonl").read_text())
    assert usage["schema"] == 2 and usage["exchange_id"] == records[0]["exchange_id"]
    assert usage["status"] == 200 and usage["time"].endswith("Z") and usage["reasoning"] == {"effort": "medium"}
    assert records[0]["effort_after"] == "xhigh" and records[0]["effort_before"] == "medium"
    assert "usage" not in usage and "cancelled_before_end" not in usage and "body_head" not in usage


def test_real_worker_death_discards_offers_without_changing_relay_bytes_or_end(monkeypatch, tmp_path, capsys):
    """OS-15: kill the actual _run loop, not just a synchronous drain helper."""
    store = proxy.ObservationStore(tmp_path / "proxy")
    entered, release = threading.Event(), threading.Event()
    def fatal_tick():
        entered.set()
        assert release.wait(5)
        raise RuntimeError("SENTINEL_SECRET arbitrary exception/body/native-event text")
    monkeypatch.setattr(store, "_tail_native", fatal_tick)
    store.start()
    try:
        assert entered.wait(5)
        store.offer("request", ("pending", b"ephemeral request", {}, "/openai/v1/responses"))
        store.offer("chunk", (("pending", 1), b"ephemeral forwarded bytes"))
        assert store.jobs.qsize() == 2
        release.set(); store.worker.join(5)
        assert not store.worker.is_alive() and store.health["worker_state"] == "failed"
        chunks = [b'data: {"type":"response.in_progress"}\n\n'] * 4096 + [b'data: {"type":"response.completed"}\n\n']
        relay, upstream, records = memory_relay(monkeypatch, store, chunks=chunks)
        relay._forward()
        assert relay.wfile.writes == [f"{len(b):X}\r\n".encode() + b + b"\r\n" for b in chunks] + [b"0\r\n\r\n"]
        assert relay.wfile.flushes == len(chunks) + 1 and upstream.closed
        assert store.jobs.qsize() == 0 and not store.parsers
        state = store.snapshot("ses_memory")
        fact = state["streams"][0]
        assert fact["relay_phase"] == "normal_end" and fact["upstream_eof"] and fact["terminator_flushed"]
        assert fact["upstream_bytes"] == fact["downstream_bytes"] == sum(map(len, chunks))
        assert fact["exchange_id"] == records[0]["exchange_id"] and fact["unresolved"]
        assert "observer_worker_error" in fact["coverage"] and state["observation"]["worker_state"] == "failed"
        failure = store.health["worker_failure"]
        assert failure["exception_type"] == "RuntimeError" and failure["location"] == "_run.native_read"
        assert isinstance(failure["failed_at_ms"], int)
        logged = json.loads(capsys.readouterr().err)
        assert logged["coverage_code"] == "observer_worker_error" and logged["proxy_epoch"] == store.epoch
        assert logged["exception_type"] == "RuntimeError" and logged["location"] == "_run.native_read"
        assert "SENTINEL_SECRET" not in json.dumps(logged) and "traceback" not in logged
        assert state["observation"]["worker_failure"] == failure
        # A later invocation is accepted normally too; only enrichment offers stop.
        later, _, _ = memory_relay(monkeypatch, store)
        later._forward()
        assert len(store.snapshot()["streams"]) == 2 and store.jobs.qsize() == 0
    finally:
        release.set(); store.stop(); store.worker.join(5)


def test_pre_failure_offer_cannot_repopulate_the_replacement_dead_queue(monkeypatch, tmp_path, capsys):
    store = proxy.ObservationStore(tmp_path / "proxy")
    in_tick, fail, saw_health, resume = (threading.Event() for _ in range(4))
    def fatal():
        in_tick.set(); assert fail.wait(5)
        raise RuntimeError("SENTINEL_SECRET")
    monkeypatch.setattr(store, "_tail_native", fatal)
    class PausedHealth(dict):
        def __getitem__(self, key):
            value = super().__getitem__(key)
            if key == "worker_state" and threading.current_thread().name == "offer-producer":
                saw_health.set(); assert resume.wait(5)
            return value
    store.start(); assert in_tick.wait(5)
    store.health = PausedHealth(store.health)
    producer = threading.Thread(target=lambda: store.offer("chunk", (("owned", 1), b"ephemeral")), name="offer-producer")
    producer.start(); assert saw_health.wait(5)
    try:
        fail.set(); store.worker.join(5)
        assert not store.worker.is_alive() and store.health["worker_state"] == "failed"
        resume.set(); producer.join(5)
        assert not producer.is_alive() and store.jobs.qsize() == 0
        assert "SENTINEL_SECRET" not in capsys.readouterr().err
    finally:
        fail.set(); resume.set(); producer.join(5); store.finish()


@pytest.mark.parametrize("method,location", [("_load", "_run.load"), ("_reduce", "_run.native_reduce"),
    ("_persist", "_run.persist"), ("_prune", "_run.prune")])
def test_worker_failure_reports_content_free_type_location_and_clock(monkeypatch, tmp_path, capsys, method, location):
    store = proxy.ObservationStore(tmp_path / "proxy")
    def fatal(*args):
        raise TypeError("SENTINEL_SECRET body/event/exception text must not be logged")
    monkeypatch.setattr(store, method, fatal)
    store.start(); store.worker.join(5)
    assert not store.worker.is_alive() and store.health["worker_state"] == "failed"
    failure = store.snapshot()["observation"]["worker_failure"]
    assert failure["exception_type"] == "TypeError" and failure["location"] == location
    assert isinstance(failure["failed_at_ms"], int)
    captured = capsys.readouterr()
    assert captured.out == "" and "SENTINEL_SECRET" not in captured.err
    logged = json.loads(captured.err)
    assert set(logged) == {"schema", "source", "proxy_epoch", "proxy_pid", "coverage_code",
                           "exception_type", "location", "failed_at_ms"}
    for _ in range(100):
        store.offer("chunk", (("failed", 1), b"ephemeral"))
    assert store.jobs.qsize() == 0


def test_retention_reader_lease_never_holds_up_relay_or_physical_status(monkeypatch, tmp_path):
    import fcntl
    store = proxy.ObservationStore(tmp_path / "proxy")
    store.native_root.mkdir(parents=True)
    lease = (store.native_root / ".observation-readers.lock").open("a+b")
    original = fcntl.flock
    original(lease, fcntl.LOCK_EX)
    entered, returned = threading.Event(), threading.Event()
    def observed_lock(file, operation):
        if operation == fcntl.LOCK_SH:
            entered.set()
        return original(file, operation)
    monkeypatch.setattr(fcntl, "flock", observed_lock)
    store.start()
    assert entered.wait(5), "hold the actual worker at the collector's exclusion lease"
    relay, upstream, _ = memory_relay(monkeypatch, store)
    writer = relay.wfile
    def forward():
        relay._forward(); returned.set()
    thread = threading.Thread(target=forward)
    thread.start()
    try:
        assert returned.wait(5), "neither completion nor status may join a cleanup/reader lease"
        fact = store.snapshot("ses_memory")["streams"][0]
        assert fact["relay_phase"] == "normal_end" and fact["upstream_eof"] and fact["terminator_flushed"]
        assert fact["unresolved"] and store.health["worker_state"] == "starting"
        assert writer.writes[-1] == b"0\r\n\r\n" and upstream.closed
    finally:
        store.stop(); lease.close(); thread.join(5); store.worker.join(5)
    assert not thread.is_alive() and not store.worker.is_alive()


def test_normal_observer_start_tick_and_stop_print_nothing(monkeypatch, tmp_path, capsys):
    store = proxy.ObservationStore(tmp_path / "proxy")
    ticked = threading.Event()
    original = store._tail_native
    def tick():
        original(); ticked.set()
    monkeypatch.setattr(store, "_tail_native", tick)
    store.start()
    try:
        assert ticked.wait(5)
    finally:
        store.stop(); store.worker.join(5)
    captured = capsys.readouterr()
    assert captured.out == captured.err == "" and store.health["worker_state"] == "retired"


def test_fd_handoff_keeps_accept_queue_alive_across_eagain_to_old_close(monkeypatch, tmp_path):
    """Deterministically put a fresh connection in the original prototype's close race."""
    from test_proxy_handoff import free_port
    address = ("127.0.0.1", free_port())
    old = proxy.HandoffServer(address, proxy.Relay)
    old.observation_store = proxy.ObservationStore(tmp_path / "old")
    shared = socket.socket(fileno=os.dup(old.socket.fileno()))
    new = proxy.HandoffServer(address, proxy.Relay, listener=shared)
    new.observation_store = proxy.ObservationStore(tmp_path / "new")
    assert os.fstat(old.socket.fileno()).st_ino == os.fstat(new.socket.fileno()).st_ino
    empty, release = threading.Event(), threading.Event()
    original = old.get_request
    def after_empty():
        try:
            return original()
        except BlockingIOError:
            empty.set(); assert release.wait(5)
            raise
    monkeypatch.setattr(old, "get_request", after_empty)
    drainer = threading.Thread(target=old.drain)
    drainer.start(); assert empty.wait(5)
    client = socket.create_connection(address, timeout=5)
    client.sendall(b"GET /_proxy/status HTTP/1.1\r\nHost: private\r\nConnection: close\r\n\r\n")
    server_thread = None
    try:
        # No acceptor is running. The connection is now queued AFTER old EAGAIN.
        # Old close must leave it alive, because B holds the same kernel socket.
        release.set()
        until = time.monotonic() + 5
        while old.socket.fileno() != -1 and time.monotonic() < until:
            time.sleep(.01)
        assert old.socket.fileno() == -1
        server_thread = threading.Thread(target=lambda: new.serve_forever(poll_interval=.01))
        server_thread.start()
        from http.client import HTTPResponse
        response = HTTPResponse(client); response.begin()
        assert response.status == 200
        assert json.loads(response.read())["observation"]["proxy_epoch"] == new.observation_store.epoch
        response.close()
    finally:
        release.set(); client.close(); drainer.join(5)
        if server_thread is not None:
            new.shutdown(); server_thread.join(5)
        new.server_close()
        old.observation_store.finish(); new.observation_store.finish()
    assert not drainer.is_alive()


def test_accepted_socket_is_counted_before_delayed_handler_dispatch(monkeypatch, tmp_path):
    from test_proxy_handoff import free_port
    server = proxy.HandoffServer(("127.0.0.1", free_port()), proxy.Relay)
    server.observation_store = proxy.ObservationStore(tmp_path / "state")
    client = socket.create_connection(server.server_address, timeout=5)
    client.sendall(b"GET /_proxy/status HTTP/1.1\r\nHost: private\r\nConnection: close\r\n\r\n")
    request, address = server.get_request()
    entered, release, drained = threading.Event(), threading.Event(), threading.Event()
    original = server.process_request_thread
    def delayed(request, address):
        entered.set(); assert release.wait(5)
        original(request, address)
    monkeypatch.setattr(server, "process_request_thread", delayed)
    server.process_request(request, address)
    assert entered.wait(5) and server.active_connections == 1
    def drain():
        server.drain(); drained.set()
    thread = threading.Thread(target=drain)
    thread.start()
    try:
        assert not drained.wait(.35), "neither an empty accept queue nor the quiet glance can erase an admitted socket"
        release.set()
        from http.client import HTTPResponse
        response = HTTPResponse(client); response.begin()
        assert response.status == 200; response.read(); response.close()
        assert drained.wait(5)
    finally:
        release.set(); client.close(); thread.join(5); server.server_close(); server.observation_store.finish()
    assert server.active_connections == 0


def test_dispatch_start_failure_releases_the_accepted_connection_count(monkeypatch):
    from test_proxy_handoff import free_port
    server = proxy.HandoffServer(("127.0.0.1", free_port()), proxy.Relay)
    client = socket.create_connection(server.server_address, timeout=5)
    request, address = server.get_request()
    def cannot_start(self):
        raise RuntimeError("injected dispatch failure")
    monkeypatch.setattr(threading.Thread, "start", cannot_start)
    try:
        with pytest.raises(RuntimeError):
            server.process_request(request, address)
        assert server.active_connections == 0
    finally:
        request.close(); client.close(); server.server_close()


def test_listener_broker_transfers_the_exact_live_kernel_socket(monkeypatch, tmp_path):
    from test_proxy_handoff import free_port
    monkeypatch.setattr(proxy, "STATE_DIR", tmp_path / "state")
    server = proxy.HandoffServer(("127.0.0.1", free_port()), proxy.Relay)
    broker = proxy.ListenerBroker(server).start()
    received = None
    try:
        received = proxy.receive_listener(os.getpid(), *server.server_address)
        assert os.fstat(received.fileno()).st_ino == os.fstat(server.socket.fileno()).st_ino
        assert received.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT)
    finally:
        if received is not None:
            received.close()
        broker.stop(); server.server_close()


def test_upstream_socket_arms_tcp_keepalive():
    """[ap:OKUCEJ] A far end that dies while its model is silent is found by keepalive probes in about two minutes."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    try:
        conn = proxy.HTTPConnection("127.0.0.1", srv.getsockname()[1], timeout=5)
        conn._create_connection = proxy.upstream_socket
        conn.connect()
        s = conn.sock
        assert s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
        assert (s.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE), s.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL),
                s.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT)) == proxy.UPSTREAM_KEEPALIVE == (60, 10, 6)
        assert s.gettimeout() == 5          # the read timeout stays the caller's (UPSTREAM_TIMEOUT_S in the relay)
        conn.close()
    finally:
        srv.close()


def test_every_relayed_upstream_connection_carries_keepalive(run_proxy, monkeypatch):
    """The relay's own upstream connections (each attempt) go through upstream_socket; the answer is unchanged."""
    made = []

    def recording(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        sock = proxy.socket.create_connection(address, timeout, source_address)
        made.append(sock)
        idle, interval, probes = proxy.UPSTREAM_KEEPALIVE
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, idle)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, interval)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, probes)
        return sock

    monkeypatch.setattr(proxy, "upstream_socket", recording)
    up = Upstream([503, 200])
    try:
        base = run_proxy(up.origin)
        status, body = post(base, "/openrouter/api/v1/chat/completions")
        assert status == 200 and b"data: two" in body
        assert len(made) == 2 == len(up.calls)      # the first attempt and its retry, each on a fresh socket
    finally:
        up.close()
