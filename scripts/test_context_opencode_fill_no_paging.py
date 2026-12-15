"""Phase 2 OpenCode context-fill no-paging check (Design §6.4 (b) · Unit 9 U9-P2 / T1U9-7).

Proves that OpenCode's `GET /api/session/:id/message?order=desc&type=assistant&limit=2`
returns the newest assistant messages in ONE HTTP request with zero cursor paging across
multi-page history, verifies Design §6.4's one fill formula (`input + cache.read + cache.write`,
excluding `output`/`reasoning`) against live exact `(providerID, id)` from `GET /api/model`
(`limit.input` when smaller than `limit.context`, else `limit.context`, never `1_000_000`), and
confirms that the installed OpenCode v2.5.1 binary accepts the exact query grammar on an
isolated throwaway server under `tmp_path`.
"""
from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_client  # noqa: E402
import opencode_server  # noqa: E402
import transport_routes  # noqa: E402


def _context_fill_from_opencode(
    messages_desc: list[dict[str, Any]],
    models: list[dict[str, Any]],
) -> tuple[int, int] | None:
    """Design §6.4 (b) one fill formula over newest-first assistant messages and live GET /api/model.

    Returns `(context_tokens, context_window)` or `None` (`not known`) — never `0` and never `1_000_000`.
    """
    completed: dict[str, Any] | None = None
    for msg in messages_desc:
        if msg.get("type") != "assistant":
            continue
        timing = msg.get("time")
        if not isinstance(timing, dict) or timing.get("completed") is None:
            continue
        tokens = msg.get("tokens")
        if not isinstance(tokens, dict):
            continue
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        inp = tokens.get("input")
        c_read = cache.get("read", 0)
        c_write = cache.get("write", 0)
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (inp, c_read, c_write)):
            continue
        completed = msg
        break

    if completed is None:
        return None

    tokens = completed["tokens"]
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    context_tokens = int(tokens["input"]) + int(cache.get("read", 0)) + int(cache.get("write", 0))

    model = completed.get("model")
    if not isinstance(model, dict):
        return None
    provider_id = model.get("providerID")
    model_id = model.get("id")
    if not isinstance(provider_id, str) or not provider_id or not isinstance(model_id, str) or not model_id:
        return None

    hit: dict[str, Any] | None = None
    for row in models:
        if not isinstance(row, dict):
            continue
        if row.get("providerID") == provider_id and row.get("id") == model_id:
            hit = row
            break
    if hit is None:
        return None

    limit = hit.get("limit")
    if not isinstance(limit, dict):
        return None
    ctx_limit = limit.get("context")
    inp_limit = limit.get("input")
    ctx_ok = isinstance(ctx_limit, int) and not isinstance(ctx_limit, bool) and ctx_limit > 0
    inp_ok = isinstance(inp_limit, int) and not isinstance(inp_limit, bool) and inp_limit > 0
    if inp_ok and (not ctx_ok or inp_limit < ctx_limit):
        window = int(inp_limit)
    elif ctx_ok:
        window = int(ctx_limit)
    else:
        return None

    return context_tokens, window


class _FakeOpenCodeServer:
    """Local multi-page HTTP fixture implementing OpenCode v2.5.1 message & model routes."""

    def __init__(
        self,
        *,
        sessions: dict[str, list[dict[str, Any]]],
        models: list[dict[str, Any]],
        password: str,
    ) -> None:
        self.sessions = sessions
        self.models = models
        self.expected_auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send(self, status: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != owner.expected_auth:
                    self._send(401, {"_tag": "Unauthorized", "message": "bad auth"})
                    return
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                with owner._lock:
                    owner.requests.append({"method": "GET", "path": parsed.path, "query": query})

                if parsed.path == "/api/model":
                    self._send(200, {"data": owner.models})
                    return

                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "session" and parts[3] == "message":
                    sid = parts[2]
                    if sid not in owner.sessions:
                        self._send(404, {"_tag": "SessionNotFoundError", "message": f"missing {sid}"})
                        return
                    all_msgs = list(owner.sessions[sid])
                    msg_type = query.get("type", [None])[0]
                    if msg_type is not None:
                        all_msgs = [m for m in all_msgs if m.get("type") == msg_type]

                    cursor_raw = query.get("cursor", [None])[0]
                    order_raw = query.get("order", [None])[0]
                    if cursor_raw is not None and order_raw is not None:
                        self._send(400, {"_tag": "InvalidCursorError", "message": "cannot combine cursor and order"})
                        return

                    if cursor_raw is not None:
                        order_mode, offset_str = cursor_raw.split(":", 1)
                        offset = int(offset_str)
                    else:
                        order_mode = order_raw or "asc"
                        offset = 0

                    ordered = list(reversed(all_msgs)) if order_mode == "desc" else all_msgs
                    limit = int(query.get("limit", ["200"])[0])
                    page = ordered[offset : offset + limit]
                    next_offset = offset + len(page)
                    cursor: dict[str, str] = {}
                    if offset > 0:
                        cursor["previous"] = f"{order_mode}:{max(0, offset - limit)}"
                    if next_offset < len(ordered):
                        cursor["next"] = f"{order_mode}:{next_offset}"
                    self._send(200, {"data": page, "cursor": cursor})
                    return

                self._send(404, {"_tag": "NotFound", "message": parsed.path})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = self._httpd.server_address
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _FakeOpenCodeServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_newest_message_without_paging(monkeypatch: pytest.MonkeyPatch) -> None:
    """oc_recent_messages(sid, n=2, type='assistant') reads newest completed fill in ONE HTTP request with zero paging."""
    sid = "ses_multipage_fill_01"
    history: list[dict[str, Any]] = []
    # Build 30 earlier user+assistant+shell turns (90 messages total across multiple pages).
    for idx in range(30):
        t0 = 1_790_000_000 + idx * 60
        history.append({"id": f"msg_u_{idx:03d}", "type": "user", "time": {"created": t0}})
        history.append(
            {
                "id": f"msg_a_{idx:03d}",
                "type": "assistant",
                "time": {"created": t0 + 1, "completed": t0 + 5},
                "finish": "end_turn",
                "model": {"providerID": "openai", "id": "gpt-6.2-sol"},
                "tokens": {
                    "input": 10_000 + idx * 1_000,
                    "output": 500,
                    "reasoning": 100,
                    "cache": {"read": 5_000, "write": 500},
                },
            }
        )
        history.append({"id": f"msg_s_{idx:03d}", "type": "shell", "time": {"created": t0 + 6}})

    # Newest completed assistant message + newer in-flight assistant message (uncompleted, zero tokens).
    history.append(
        {
            "id": "msg_newest_completed",
            "type": "assistant",
            "time": {"created": 1_790_010_000, "completed": 1_790_010_012},
            "finish": "end_turn",
            "model": {"providerID": "openai", "id": "gpt-6.2-sol"},
            "tokens": {
                "input": 180_000,
                "output": 4_200,
                "reasoning": 950,
                "cache": {"read": 220_000, "write": 15_000},
            },
        }
    )
    history.append(
        {
            "id": "msg_inflight",
            "type": "assistant",
            "time": {"created": 1_790_010_020},
            "finish": None,
            "model": {"providerID": "openai", "id": "gpt-6.2-sol"},
            "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        }
    )

    # Second session using a model whose limit only specifies limit.context (no limit.input).
    sid_ctx_only = "ses_ctx_only_02"
    ctx_only_history = [
        {
            "id": "msg_ds_done",
            "type": "assistant",
            "time": {"created": 1_790_020_000, "completed": 1_790_020_004},
            "finish": "end_turn",
            "model": {"providerID": "deepseek", "id": "deepseek-v4.1-flash"},
            "tokens": {"input": 25_000, "output": 800, "reasoning": 300, "cache": {"read": 40_000, "write": 0}},
        }
    ]

    models = [
        {
            "providerID": "openai",
            "id": "gpt-6.2-sol",
            "limit": {"context": 1_000_000, "input": 872_000, "output": 128_000},
        },
        {
            "providerID": "deepseek",
            "id": "deepseek-v4.1-flash",
            "limit": {"context": 131_072, "output": 16_384},
        },
    ]
    password = secrets.token_urlsafe(16)

    with _FakeOpenCodeServer(
        sessions={sid: history, sid_ctx_only: ctx_only_history},
        models=models,
        password=password,
    ) as srv:
        monkeypatch.setattr(transport_routes, "opencode_base", lambda: srv.base_url)
        monkeypatch.setattr(oc_client, "_password", lambda *, password=None: password or srv_pw)
        srv_pw = password

        msgs = oc_client.oc_recent_messages(sid, n=2, type="assistant")

        msg_reqs = [r for r in srv.requests if r["path"] == f"/api/session/{sid}/message"]
        assert len(msg_reqs) == 1, f"expected 1 bounded request with zero paging, saw {msg_reqs}"
        assert msg_reqs[0]["query"] == {"order": ["desc"], "type": ["assistant"], "limit": ["2"]}
        assert "cursor" not in msg_reqs[0]["query"]

        assert [m["id"] for m in msgs] == ["msg_inflight", "msg_newest_completed"]

        live_models = oc_client.oc_models()
        model_reqs = [r for r in srv.requests if r["path"] == "/api/model"]
        assert len(model_reqs) == 1

        # Design §6.4: input (180_000) + cache.read (220_000) + cache.write (15_000) = 415_000 (excludes output/reasoning).
        # Window uses limit.input (872_000) because 872_000 < limit.context (1_000_000), never a 1M default.
        assert _context_fill_from_opencode(msgs, live_models) == (415_000, 872_000)

        # Model without limit.input uses its exact limit.context (131_072), never 1_000_000.
        ds_msgs = oc_client.oc_recent_messages(sid_ctx_only, n=2, type="assistant")
        assert _context_fill_from_opencode(ds_msgs, live_models) == (65_000, 131_072)


def test_throwaway_opencode_binary_accepts_desc_assistant_limit_2(tmp_path: Path) -> None:
    """Real throwaway OpenCode v2.5.1 binary accepts GET /api/session/<sid>/message?order=desc&type=assistant&limit=2."""
    binary = opencode_server.BINARY
    if not binary.is_file():
        pytest.skip(f"OpenCode binary not installed at {binary}")

    cfg_root = tmp_path / "oc-no-paging-probe"
    oc_cfg = cfg_root / "config" / "opencode"
    oc_cfg.mkdir(parents=True)
    fake_home = cfg_root / "home"
    fake_home.mkdir(parents=True)
    (oc_cfg / "opencode.json").write_text("{}\n", encoding="utf-8")

    port = _free_port()
    password = secrets.token_urlsafe(24)
    env = dict(
        os.environ,
        HOME=str(fake_home),
        XDG_CONFIG_HOME=str(cfg_root / "config"),
        XDG_DATA_HOME=str(cfg_root / "data"),
        XDG_STATE_HOME=str(cfg_root / "state"),
        OPENCODE_PASSWORD=password,
    )
    env.pop("OPENCODE_SERVER_PASSWORD", None)
    log_path = cfg_root / "probe.log"
    with log_path.open("wb") as out:
        proc = subprocess.Popen(
            [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(port), "--print-logs", "--log-level", "warn"],
            cwd=str(cfg_root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 45.0
        while True:
            if proc.poll() is not None:
                pytest.fail(
                    f"throwaway OpenCode exited {proc.returncode}: {log_path.read_text(errors='replace')[-2000:]}"
                )
            try:
                info = opencode_server.http_get(base, "/api/info", password, timeout=2.0)
                if info.get("version"):
                    break
            except (OSError, ValueError, RuntimeError):
                pass
            if time.monotonic() >= deadline:
                pytest.fail(
                    f"throwaway OpenCode never answered /api/info: {log_path.read_text(errors='replace')[-2000:]}"
                )
            time.sleep(0.25)

        status_create, created = oc_client.oc_request(
            "POST",
            "/api/session",
            {"title": "u9-9f no-paging contract probe", "location": {"directory": str(cfg_root)}},
            timeout=30,
            password=password,
            base_url=base,
        )
        assert status_create in (200, 201), f"session create failed ({status_create}): {created}"
        sid = created["id"] if isinstance(created, dict) else None
        assert isinstance(sid, str) and sid.startswith("ses_"), f"unexpected session id: {created}"

        status_msgs, body_msgs = oc_client.oc_raw(
            "GET",
            f"/api/session/{sid}/message?order=desc&type=assistant&limit=2",
            None,
            timeout=30,
            password=password,
            base_url=base,
        )
        assert status_msgs == 200, f"expected 200 from desc+assistant+limit=2 route, got {status_msgs}: {body_msgs}"
        assert isinstance(body_msgs, dict)
        assert isinstance(body_msgs.get("data"), list)
        assert isinstance(body_msgs.get("cursor"), dict)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_missing_model_or_completed_assistant_stays_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing completed assistant message or uncatalogued (providerID, id) stays None (not known), never 0 or 1M."""
    sid_inflight_only = "ses_inflight_only"
    sid_unknown_model = "ses_unknown_model"
    sessions = {
        sid_inflight_only: [
            {
                "id": "msg_only_inflight",
                "type": "assistant",
                "time": {"created": 1_790_030_000},
                "finish": None,
                "model": {"providerID": "openai", "id": "gpt-6.2-sol"},
                "tokens": {"input": 0, "output": 0, "cache": {"read": 0, "write": 0}},
            }
        ],
        sid_unknown_model: [
            {
                "id": "msg_wrong_provider",
                "type": "assistant",
                "time": {"created": 1_790_030_010, "completed": 1_790_030_020},
                "finish": "end_turn",
                "model": {"providerID": "other-provider", "id": "gpt-6.2-sol"},
                "tokens": {"input": 100_000, "output": 1_000, "cache": {"read": 50_000, "write": 0}},
            }
        ],
    }
    models = [
        {
            "providerID": "openai",
            "id": "gpt-6.2-sol",
            "limit": {"context": 1_000_000, "input": 872_000, "output": 128_000},
        }
    ]
    password = secrets.token_urlsafe(16)

    with _FakeOpenCodeServer(sessions=sessions, models=models, password=password) as srv:
        monkeypatch.setattr(transport_routes, "opencode_base", lambda: srv.base_url)
        monkeypatch.setattr(oc_client, "_password", lambda *, password=None: password or srv_pw)
        srv_pw = password

        live_models = oc_client.oc_models()
        # Only in-flight assistant message -> None (not known), never 0.
        inflight_msgs = oc_client.oc_recent_messages(sid_inflight_only, n=2, type="assistant")
        assert _context_fill_from_opencode(inflight_msgs, live_models) is None

        # Wrong providerID (even though bare model id matches openai's row) -> None (not known), never 1M fallback.
        unknown_msgs = oc_client.oc_recent_messages(sid_unknown_model, n=2, type="assistant")
        assert _context_fill_from_opencode(unknown_msgs, live_models) is None
