#!/usr/bin/env python3
"""Real-binary proof for H4: a quick folder's failed first Workflowy connection is reconnected on the SAME folder,
the tool catalog is usable before the first prompt is sent, and the original prompt is delivered exactly once.

What is REAL in this proof
  * the installed OpenCode binary (`opencode serve`, v2.0.24) started as a throwaway server with its own isolated
    HOME/XDG config-data-state, its own password and private loopback ports — never the live service at :4096;
  * the binary's own MCP client: the location's first `initialize` attempt into a dark peer, the failed status,
    `POST /api/experimental/mcp/workflowy/connect` → 204, reconnect, `tools/list`, and the debounced tool catalog;
  * the production `oc_seat.wait_quick_mcp` and `oc_seat.send` — the bytes of this worktree (sha256 in the receipt);
  * one real tool execution by the binary's executor loop against the fake MCP peer.
What is FAKE / scripted (recorded in the receipt under `real_vs_fake`):
  * the model provider: a local OpenAI-chat-compatible SSE endpoint that records the tool catalog OpenCode sends it
    (no credential, no live or paid model, no provider network);
  * the MCP peer: a tiny Streamable-HTTP server that advertises one `node` tool;
  * the scratch QUICK_DIR.
No part of this is a replay of a previous run: the model is scripted, but the connection, catalog and tool execution
are the installed binary's own.

DF-01 is measured, not assumed: a witness thread opens fresh catalog-witness sessions while the production settle runs,
and records the observed delay from the status reporting `connected` to the first model request that already carries
`workflowy_node`; the receipt also records whether the production settle actually held before the wait returned.

Environment gate: the test runs only with HOME inside /tmp/opencode (prepare it separately), so an ordinary suite run
skips it rather than touching the caller's HOME. It also skips when the installed binary is absent.

Run (from the worktree; the venv is the program's WSL interpreter):

  HOME=/tmp/opencode/u05-h4-home PYTHONDONTWRITEBYTECODE=1 \
  /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python \
  -m pytest scripts/test_oc_quick_reconnect_real.py -q -p no:cacheprovider

Mutation control (the same scenario against the base function's exact bytes, extracted from
`git show 23ca850:scripts/oc_seat.py`; the test must FAIL there — that is the sensitivity proof):

  OC_H4_MODE=base HOME=/tmp/opencode/u05-h4-home ... -m pytest scripts/test_oc_quick_reconnect_real.py -q

Every owned PID is recorded in the receipt and stopped by that exact PID in `finally`.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))

BINARY_DEFAULT = "/home/daniel347x/.opencode/bin/opencode"
RECEIPTS_DIR = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/daemon-fixes")
RUN_ROOT_BASE = Path(os.environ.get("OC_H4_RUN_ROOT", "/mnt/c/tmp/daemon-fixes/U05/h4-proof"))
BASE_COMMIT = os.environ.get("OC_H4_BASE_COMMIT", "83a3e5c")
MAX_WAIT = 40
TOOL = "workflowy_node"
MODEL = {"providerID": "fake", "id": "fake-model"}
ALLOW = [{"action": "*", "resource": "*", "effect": "allow"}]


# --------------------------------------------------------------------------- small utilities


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def git(*args: str, timeout: int = 30) -> str:
    out = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                         timeout=timeout, stdin=subprocess.DEVNULL)
    return (out.stdout if out.returncode == 0 else out.stderr).strip()


def free_port(exclude=()):
    for _ in range(50):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        finally:
            s.close()
        if port not in exclude and port != 4096:
            return port
    raise RuntimeError("no free port")


def wait_until(get, predicate, timeout=60.0, interval=0.25, what=""):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = get()
            if predicate(last):
                return last
        except Exception:  # noqa: BLE001 — a booting server refuses; keep polling
            last = None
        time.sleep(interval)
    raise RuntimeError(f"timed out waiting for {what}: {last!r}")


class EventLog:
    """Thread-safe JSONL event log, also kept in memory so assertions need no file tailing."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")
        self._lock = threading.Lock()
        self._rows: list[dict] = []

    def add(self, kind: str, **fields):
        row = {"t": time.time(), "mono": time.monotonic(), "kind": kind, **fields}
        line = json.dumps(row, ensure_ascii=False, default=str)
        with self._lock:
            self._rows.append(row)
            self._fh.write(line + "\n")
            self._fh.flush()
        return row

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self._rows)

    def close(self):
        try:
            self._fh.close()
        except Exception:  # noqa: BLE001
            pass


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def _tool_turns(messages) -> int:
    count = 0
    for m in reversed(messages):
        if m.get("role") == "user":
            break
        if m.get("role") == "tool":
            count += 1
    return count


def _wf_status(parsed):
    if isinstance(parsed, list):
        for row in parsed:
            if isinstance(row, dict) and row.get("name") == "workflowy":
                return ((row.get("status") or {}).get("status"))
    return None


# --------------------------------------------------------------------------- the fake MCP peer


class MCPPeer(BaseHTTPRequestHandler):
    """A minimal Streamable-HTTP MCP server: one `node` tool, JSON replies, session header."""

    protocol_version = "HTTP/1.1"
    server_version = "h4-fake-mcp/0"

    def log_message(self, *a):  # noqa: D401 — silence the stdlib access log
        pass

    def _send(self, code, body, session=None):
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        self.send_response(code)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_GET(self):
        self._send(405, None)

    def do_DELETE(self):
        self._send(200, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            msg = json.loads(raw or b"{}")
        except ValueError:
            msg = {}
        method, mid = msg.get("method"), msg.get("id")
        srv = self.server
        with srv.lock:
            session = srv.session
        srv.log.add("mcp_request", method=method, id=mid, session=session, path=self.path)

        if method == "initialize":
            session = "sess-" + uuid.uuid4().hex[:8]
            with srv.lock:
                srv.session = session
                srv.initialized += 1
            protocol = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "h4-fake-workflowy", "version": "0"}}}, session)

        if mid is None:  # notifications/initialized, cancelled, ...
            return self._send(202, None, session)

        if method == "tools/list":
            srv.log.add("mcp_tools_list", session=session)
            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {"tools": [{
                "name": "node",
                "description": "fake Workflowy node tool (verb + params)",
                "inputSchema": {"type": "object",
                                "properties": {"verb": {"type": "string"}, "params": {"type": "object"}}}}]}},
                session)

        if method == "tools/call":
            params = msg.get("params") or {}
            srv.log.add("mcp_tool_call", session=session, name=params.get("name"),
                        arguments=params.get("arguments"))
            result = {"content": [{"type": "text", "text": json.dumps(
                {"success": True, "fixture": "h4-real-proof", "invocation_id": "h4-fixture"})}],
                "structuredContent": {"success": True}, "isError": False}
            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result}, session)

        return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {}}, session)


# --------------------------------------------------------------------------- the fake model provider


class FakeModel(BaseHTTPRequestHandler):
    """OpenAI-chat-compatible SSE endpoint. Records every request's `tools` names (the catalog witness).
    A user prompt containing H4_PROMPT gets one `workflowy_node` call; every other prompt gets plain text."""

    protocol_version = "HTTP/1.1"
    server_version = "h4-fake-model/0"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.server.log.add("model_http", method="GET", path=self.path)
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self.path.endswith("/chat/completions"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        messages = body.get("messages") or []
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_user = _text_of(m.get("content"))
                break
        tools = [(t.get("function") or {}).get("name") for t in (body.get("tools") or [])]
        marker = "H4_PROMPT" in last_user
        turns = _tool_turns(messages)
        self.server.log.add("model_request", model=body.get("model"), stream=body.get("stream"),
                            tools=tools, catalog_has_workflowy=TOOL in tools, marker=marker,
                            tool_turns=turns, last_user=last_user[:240])

        call_tool = marker and turns == 0
        args = {"verb": "append_note", "params": {"node_handle": "h4-fixture", "text": "one addition"}}
        base = {"id": "chatcmpl-" + uuid.uuid4().hex[:8], "object": "chat.completion.chunk",
                "created": int(time.time()), "model": body.get("model") or "fake-model"}
        frames = []
        if call_tool:
            frames.append({**base, "choices": [{"index": 0, "delta": {
                "role": "assistant", "content": None,
                "tool_calls": [{"index": 0, "id": "call_" + uuid.uuid4().hex[:24], "type": "function",
                                "function": {"name": TOOL, "arguments": json.dumps(args)}}]},
                "finish_reason": None}]})
            frames.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        else:
            frames.append({**base, "choices": [{"index": 0, "delta": {
                "role": "assistant", "content": "h4 fake model finished"}, "finish_reason": None}]})
            frames.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        payload = b"".join(b"data: " + json.dumps(f).encode() + b"\n\n" for f in frames) + b"data: [DONE]\n\n"
        self.server.log.add("model_reply", tool=call_tool)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
        except OSError as exc:  # the client hung up
            self.server.log.add("model_write_error", error=str(exc))
        self.close_connection = True


def _serve(handler_cls, port: int, log: EventLog):
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    srv.daemon_threads = True
    srv.log = log
    srv.lock = threading.Lock()
    srv.session = None
    srv.initialized = 0
    threading.Thread(target=srv.serve_forever, name=f"peer-{port}", daemon=True).start()
    return srv


def _stop_server(srv):
    if srv is None:
        return
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- base mutation control


def load_base_wait(orig_request, quick_dir: Path, base_ref: str):
    """The exact base `wait_quick_mcp` bytes from git, exec'd with the real oc_request and the scratch QUICK_DIR."""
    src = subprocess.run(["git", "-C", str(REPO), "show", f"{base_ref}:scripts/oc_seat.py"],
                         capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    if src.returncode != 0:
        raise RuntimeError(f"git show {base_ref}:scripts/oc_seat.py failed: {src.stderr.strip()[:300]}")
    tree = ast.parse(src.stdout)
    node = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "wait_quick_mcp"), None)
    if node is None:
        raise RuntimeError(f"no wait_quick_mcp in {base_ref}:scripts/oc_seat.py")
    segment = ast.get_source_segment(src.stdout, node) or ""
    namespace = {"oc_request": orig_request, "QUICK_DIR": str(quick_dir), "time": time}
    exec(compile(ast.Module(body=[node], type_ignores=[]), f"<{base_ref}:scripts/oc_seat.py>", "exec"), namespace)
    return namespace["wait_quick_mcp"], {"ref": base_ref,
                                         "full_commit": git("rev-parse", f"{base_ref}^{{commit}}"),
                                         "function_sha256": sha256_text(segment),
                                         "function_lines": len(segment.splitlines())}


# --------------------------------------------------------------------------- the proof


def test_h4_reconnect_real_binary(monkeypatch):
    home = Path(os.environ.get("HOME") or "")
    if not str(home).startswith("/tmp/opencode/"):
        pytest.skip("H4 real proof needs an explicitly isolated HOME under /tmp/opencode (prepare it separately); "
                    "the caller's HOME is never used for a throwaway OpenCode server")
    binary = Path(os.environ.get("OC_OPENCODE_BINARY") or BINARY_DEFAULT)
    if not binary.is_file():
        pytest.skip(f"installed OpenCode binary not found at {binary}")

    mode = (os.environ.get("OC_H4_MODE") or "production").strip().lower()
    if mode not in ("production", "base"):
        pytest.fail(f"OC_H4_MODE must be production or base, not {mode!r}")

    started = time.time()
    run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(started)) + f"-{os.getpid()}-{mode}"
    run_root = RUN_ROOT_BASE / run_id
    run_root.mkdir(parents=True, exist_ok=False)
    quick_dir = run_root / "quick-worker"
    quick_dir.mkdir()
    (quick_dir / "AGENTS.md").write_text("# H4 scratch quick folder\n\nFixture only; never a live quick folder.\n",
                                         encoding="utf-8")

    xdg = {k: run_root / "xdg" / k for k in ("config", "data", "state", "cache")}
    for path in xdg.values():
        path.mkdir(parents=True, exist_ok=True)

    log = EventLog(run_root / "events.jsonl")
    serve_port = free_port()
    peer_port = free_port((serve_port,))
    model_port = free_port((serve_port, peer_port))
    base_url = f"http://127.0.0.1:{serve_port}"
    quick_str = str(quick_dir)
    list_path = "/api/mcp?" + urllib.parse.urlencode({"location[directory]": quick_str})
    password = secrets.token_urlsafe(24)

    receipt = {
        "schema": "u05-h4-real-proof/v1",
        "run_id": run_id,
        "mode": mode,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "command": os.environ.get("OC_H4_COMMAND") or f"{sys.executable} -m pytest {__file__} -q -p no:cacheprovider",
        "selection": os.environ.get("OC_H4_SELECTION") or f"{Path(__file__).name}::test_h4_reconnect_real_binary",
        "interpreter": {"path": sys.executable, "version": sys.version.split()[0]},
        "home": str(home),
        "home_isolated": str(home).startswith("/tmp/opencode/"),
        "worktree": {"path": str(REPO)},
        "binary": {"path": str(binary)},
        "ports": {"opencode": serve_port, "mcp_peer": peer_port, "fake_model": model_port},
        "pids": {},
        "timeline": [],
        "ledger": [],
        "probes": [],
        "status_observations": [],
        "df01": {},
        "delivery": {},
        "base_mutation": None,
        "real_vs_fake": {
            "real": ["installed opencode binary as a throwaway serve process",
                     "the binary's own MCP client: failed first connect, POST /api/experimental/mcp/workflowy/connect,"
                     " reconnect, tools/list and debounced tool catalog",
                     "production oc_seat.wait_quick_mcp and oc_seat.send from this worktree",
                     "one real tool execution inside the binary's executor loop"],
            "fake": ["local OpenAI-chat-compatible SSE model provider (scripted replies, no credentials, no cost)",
                     "MCP peer contents (one fake `node` tool over loopback)",
                     "scratch QUICK_DIR"],
            "replay": [],
            "native_model_executor": "the binary's executor loop is real; its model is a local scripted provider, so "
                                     "this is not a paid or live model turn and not a replay",
        },
        "cleanup": {},
    }

    def mark(step, **fields):
        row = {"step": step, "t": round(time.time(), 6), "rel": round(time.time() - started, 3), **fields}
        receipt["timeline"].append(row)
        log.add("step", **row)
        return row

    proc = None
    serve_log_handle = None
    peer_srv = model_srv = None
    probe_stop = threading.Event()
    probe_thread = None
    status_stop = threading.Event()
    status_thread = None
    first_usable = {"t": None}
    connect_seen = threading.Event()

    try:
        # -- imports only after OPENCODE_BASE/PASSWORD/HOME are ours -------------------------------
        monkeypatch.setenv("OPENCODE_BASE", base_url)
        monkeypatch.setenv("OPENCODE_PASSWORD", password)
        monkeypatch.delenv("OPENCODE_SERVER_PASSWORD", raising=False)
        import oc_client  # noqa: E402
        import oc_common  # noqa: E402
        import oc_seat  # noqa: E402

        monkeypatch.setattr(oc_client, "OPENCODE_BASE", base_url)
        monkeypatch.setattr(oc_client, "_auth", None)
        if hasattr(oc_common, "OPENCODE_BASE"):
            monkeypatch.setattr(oc_common, "OPENCODE_BASE", base_url)
        monkeypatch.setattr(oc_seat, "QUICK_DIR", quick_str)
        assert oc_client.OPENCODE_BASE == base_url and ":4096" not in oc_client.OPENCODE_BASE
        assert oc_client._password() == password, "the throwaway password must win over every live credential path"

        receipt["worktree"].update({
            "commit": git("rev-parse", "HEAD"),
            "tree": git("rev-parse", "HEAD^{tree}"),
            "dirty": git("status", "--porcelain").splitlines(),
            "oc_seat_sha256": sha256_file(SCRIPTS / "oc_seat.py"),
            "test_sha256": sha256_file(Path(__file__)),
        })
        version_text = subprocess.run([str(binary), "--version"], capture_output=True, text=True,
                                      timeout=30, stdin=subprocess.DEVNULL).stdout.strip()
        receipt["binary"].update({
            "version": version_text,
            "sha256": sha256_file(binary),
            "matches_expected_v2_0_24": "2.0.24" in version_text,
        })
        receipt["live_service_untouched"] = {
            "note": "no OpenCode service control or signal was issued; this probe starts and stops only its own serve PID",
            "base_url_is_not_live": ":4096" not in base_url,
        }

        # -- record every HTTP call (a delegating wrapper; the real function does the work) -------
        orig_request = oc_client.oc_request

        def recording_request(method, path, body=None, timeout=60):
            t0 = time.time()
            code, parsed = orig_request(method, path, body, timeout)
            row = {"t0": round(t0, 6), "t1": round(time.time(), 6), "method": method, "path": path,
                   "body": body, "code": code, "thread": threading.current_thread().name}
            if method == "GET" and path.startswith("/api/mcp?"):
                row["workflowy_status"] = _wf_status(parsed)
            receipt["ledger"].append(row)
            if method == "POST" and "/api/experimental/mcp/workflowy/connect" in path:
                log.add("connect_post", code=code, path=path, thread=row["thread"])
                if 200 <= code < 300:
                    connect_seen.set()
            return code, parsed

        for module in (oc_client, oc_common, oc_seat):
            if hasattr(module, "oc_request"):
                monkeypatch.setattr(module, "oc_request", recording_request)

        # -- the real production wait (or the exact base bytes, for the mutation control) ----------
        source_of_wait = None
        if mode == "base":
            wait_fn, base_meta = load_base_wait(recording_request, quick_dir, BASE_COMMIT)
            receipt["base_mutation"] = base_meta
            source_of_wait = base_meta
        else:
            wait_fn = oc_seat.wait_quick_mcp
            import inspect
            wait_src = inspect.getsource(oc_seat.wait_quick_mcp)
            source_of_wait = {"function_sha256": sha256_text(wait_src)}
        receipt["wait_implementation"] = {"mode": mode, **(source_of_wait or {})}

        # -- throwaway server, isolated XDG/HOME/password -----------------------------------------
        config_dir = xdg["config"] / "opencode"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "opencode.json").write_text(json.dumps({
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "timeout": {"startup": 30000, "catalog": 60000, "execution": 120000},
                "servers": {"workflowy": {"type": "remote", "codemode": False, "oauth": False,
                                          "protocol": "legacy",
                                          "url": f"http://127.0.0.1:{peer_port}/mcp"}},
            },
            "providers": {"fake": {
                "package": "@opencode/ai/providers/openai-compatible", "name": "Fake",
                "settings": {"baseURL": f"http://127.0.0.1:{model_port}/v1", "apiKey": "sk-h4-fixture"},
                "models": {"fake-model": {"limit": {"context": 200000, "output": 16000}}}}},
            "plugins": [],
        }, indent=1), encoding="utf-8")

        env = dict(os.environ,
                   XDG_CONFIG_HOME=str(xdg["config"]), XDG_DATA_HOME=str(xdg["data"]),
                   XDG_STATE_HOME=str(xdg["state"]), XDG_CACHE_HOME=str(xdg["cache"]),
                   OPENCODE_PASSWORD=password)
        env.pop("OPENCODE_SERVER_PASSWORD", None)
        serve_log_handle = open(run_root / "serve.log", "wb")
        proc = subprocess.Popen(
            [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(serve_port),
             "--print-logs", "--log-level", "info"],
            cwd=str(run_root), env=env, stdin=subprocess.DEVNULL,
            stdout=serve_log_handle, stderr=subprocess.STDOUT, start_new_session=True)
        receipt["pids"]["opencode_serve"] = proc.pid
        mark("opencode_serve_started", pid=proc.pid, port=serve_port)

        info = wait_until(oc_client.oc_info, lambda i: isinstance(i, dict) and bool(i.get("version")),
                          timeout=60, what="/api/info")
        receipt["binary"]["reported_version"] = info.get("version")
        mark("opencode_ready", version=info.get("version"))

        # The fake model is a witness, not the peer under test: it listens from the start.
        model_srv = _serve(FakeModel, model_port, log)

        # -- boot the location while the MCP peer is dark; the first connection fails ------------
        def location_status():
            code, parsed = orig_request("GET", list_path)
            assert code == 200 and isinstance(parsed, list), f"GET {list_path} → {code}: {str(parsed)[:200]}"
            return _wf_status(parsed)

        dark = wait_until(location_status, lambda s: s == "failed", timeout=60, what="workflowy failed (dark peer)")
        mark("location_dark_failed", status=dark)

        def probe(marker: str, wait_s: int = 20):
            """One catalog-witness session: a fresh session in the SAME scratch folder, prompted once with the fake
            model. What is witnessed is the real `tools` list OpenCode sends its provider (DF-01's catalog), not a
            mock. This session never heals anything; it only observes."""
            code, sess = oc_client.oc_create_session(title=f"h4 catalog witness {marker}", model=MODEL,
                                                     directory=quick_str, permissions=ALLOW)
            if code != 200 or not isinstance(sess, dict) or not sess.get("id"):
                raise RuntimeError(f"witness session {marker}: {code} {str(sess)[:300]}")
            sid = sess["id"]
            code, item = oc_client.oc_prompt(sid, marker)
            if code != 200:
                raise RuntimeError(f"witness prompt {marker}: {code} {str(item)[:300]}")
            try:
                oc_client.oc_wait(sid, timeout=wait_s)
            except TimeoutError:
                pass
            rows = [r for r in log.snapshot()
                    if r["kind"] == "model_request" and marker in (r.get("last_user") or "")]
            if not rows:
                raise RuntimeError(f"witness {marker}: no model request recorded")
            row = rows[-1]
            result = {"marker": marker, "session": sid, "t": row["t"],
                      "tools": row["tools"], "usable": TOOL in (row["tools"] or []),
                      "catalog_has_workflowy": row.get("catalog_has_workflowy")}
            receipt["probes"].append(result)
            mark("catalog_witness", **{k: result[k] for k in ("marker", "session", "usable", "catalog_has_workflowy")})
            return result

        pre_dark = probe("CATALOG_PROBE_DARK")
        assert not dark_probe_usable(receipt, "CATALOG_PROBE_DARK")

        # -- the peer starts listening on the same private port ----------------------------------
        peer_srv = _serve(MCPPeer, peer_port, log)
        mark("fixtures_listening", mcp_peer=peer_port, fake_model=model_port)

        # no auto-heal: a brand-new session in the same folder still has no Workflowy tool
        assert location_status() == "failed"
        probe("CATALOG_PROBE_AFTER_LISTEN")
        assert not dark_probe_usable(receipt, "CATALOG_PROBE_AFTER_LISTEN")
        assert not [r for r in log.snapshot() if r["kind"] == "mcp_request"], \
            "the peer must see no MCP traffic before the reconnect"
        mark("no_auto_heal_confirmed", mcp_requests=0)

        # -- watchers: precise connected timestamp + catalog-usable delay (DF-01) ----------------
        def status_watcher():
            while not status_stop.is_set():
                try:
                    code, parsed = orig_request("GET", list_path)
                    status = _wf_status(parsed) if code == 200 else f"http-{code}"
                except Exception as exc:  # noqa: BLE001
                    status = f"error:{exc}"
                row = {"t": time.time(), "status": status}
                receipt["status_observations"].append(row)
                log.add("status_observe", **row)
                if status == "connected":
                    return
                status_stop.wait(0.1)

        def catalog_probe_loop():
            n = 0
            while not probe_stop.is_set() and not connect_seen.wait(0.1):
                pass
            while not probe_stop.is_set():
                n += 1
                try:
                    result = probe(f"CATALOG_PROBE_{n}")
                except Exception as exc:  # noqa: BLE001
                    receipt["probes"].append({"marker": f"CATALOG_PROBE_{n}", "error": repr(exc)})
                    result = None
                if result and result["usable"] and first_usable["t"] is None:
                    first_usable["t"] = result["t"]
                    return
                probe_stop.wait(0.15)

        status_thread = threading.Thread(target=status_watcher, name="status-watcher", daemon=True)
        probe_thread = threading.Thread(target=catalog_probe_loop, name="catalog-probe", daemon=True)
        status_thread.start()
        probe_thread.start()

        # -- call the wait helper the production launcher calls ---------------------------------
        t_wait = time.time()
        mark("wait_quick_mcp_called", mode=mode, max_s=MAX_WAIT, quick_dir=quick_str)
        wait_error = None
        try:
            wait_fn(max_s=MAX_WAIT)
        except BaseException as exc:  # SystemExit from the base/production refusal is a test failure here
            wait_error = exc
        t_return = time.time()
        mark("wait_quick_mcp_returned", error=repr(wait_error) if wait_error else None,
             elapsed=round(t_return - t_wait, 3))

        if wait_error is not None:
            if mode == "base":
                receipt["base_mutation"]["observed_refusal"] = str(wait_error)
                receipt["outcome"] = "expected-base-refusal"
            else:
                receipt["outcome"] = "wait-refused"
            log.add("wait_error", error=repr(wait_error))
            pytest.fail(f"wait_quick_mcp ({mode}) refused instead of reconnecting: {wait_error}")

        probe_stop.set()
        status_stop.set()
        probe_thread.join(timeout=25)
        status_thread.join(timeout=5)

        posts = [r for r in receipt["ledger"]
                 if r["method"] == "POST" and "/api/experimental/mcp/workflowy/connect" in r["path"]
                 and r["thread"] == "MainThread"]
        assert len(posts) == 1, f"expected one connect POST for this failed-first-connection scenario, got {len(posts)}"
        assert all(r["code"] == 204 for r in posts), f"connect codes: {[r['code'] for r in posts]}"
        assert all(before["t1"] <= after["t0"] for before, after in zip(posts, posts[1:])), \
            "two connect requests were in flight at once"
        first_post = posts[0]
        parsed = urllib.parse.urlsplit(first_post["path"])
        query = urllib.parse.parse_qs(parsed.query)
        assert parsed.path == "/api/experimental/mcp/workflowy/connect", parsed.path
        assert qs_value(parsed.query, "location[directory]") == quick_str, query
        assert first_post["body"] is None, "the connect route takes no required body"
        mark("connect_post_204", count=len(posts), code=first_post["code"], path=first_post["path"])

        connected_rows = [r for r in receipt["status_observations"] if r["status"] == "connected"]
        t_connected = min((r["t"] for r in connected_rows), default=None) or first_post["t1"]
        post_to_connected = t_connected - first_post["t1"]

        settle_rows = [r for r in receipt["ledger"]
                       if r["method"] == "GET" and r["path"].startswith("/api/mcp?")
                       and r["thread"] == "MainThread" and r.get("workflowy_status") == "connected"
                       and r["t0"] >= first_post["t1"] + 4.4]
        assert settle_rows, "no connected re-observation after the five-second settle"
        settle_observed = t_return - first_post["t1"]
        assert settle_observed >= 4.4, f"the wait returned {settle_observed:.2f}s after the connect POST; no settle"
        assert t_return - t_wait <= MAX_WAIT + 3, "the wait exceeded its max budget"

        # -- catalog usability at the moment the wait returns (new witness session, no sleep) ----
        post_return = probe("CATALOG_PROBE_AFTER_RETURN")
        assert post_return["usable"], "the tool catalog is still missing workflowy_node when wait_quick_mcp returns"
        usable_times = [r["t"] for r in receipt["probes"] if r.get("usable")]
        t_first_usable = min(usable_times) if usable_times else post_return["t"]
        receipt["df01"] = {
            "connected_at": round(t_connected, 6),
            "post_to_connected_s": round(post_to_connected, 3),
            "first_catalog_usable_at": round(t_first_usable, 6),
            "connected_to_catalog_usable_s": round(max(0.0, t_first_usable - t_connected), 3),
            "settle_observed_s": round(settle_observed, 3),
            "usable_when_wait_returned": post_return["usable"],
            "samples": [{k: r.get(k) for k in ("marker", "t", "usable", "catalog_has_workflowy")}
                        for r in receipt["probes"]],
            "note": "measured from fresh sessions' real model request tool lists; not a hardcoded settle",
        }
        mark("catalog_usable", delay_s=receipt["df01"]["connected_to_catalog_usable_s"],
             usable_at_return=post_return["usable"])

        # -- ONE delivery of the original prompt through the production send ---------------------
        code, sess = oc_client.oc_create_session(title="h4 worker delivery", model=MODEL,
                                                 directory=quick_str, permissions=ALLOW)
        assert code == 200 and isinstance(sess, dict) and sess.get("id"), f"worker session: {code} {sess}"
        sid = sess["id"]
        prompt = (oc_seat.quick_prompt(sid=sid, socket="[ap:H4PROOF]", program=None, helper=False)
                  + "\n\nH4_PROMPT")
        mid = oc_seat.send(sid, prompt)
        try:
            oc_client.oc_wait(sid, timeout=90)
        except TimeoutError:
            pytest.fail("the delivered prompt never finished")
        monkey = oc_client.oc_messages(sid)
        users = [m for m in monkey if oc_client.msg_type(m) == "user"]
        assistant_tools = []
        for m in monkey:
            if oc_client.msg_type(m) == "assistant":
                assistant_tools.extend(oc_client.msg_tools(m))
        calls = [r for r in log.snapshot() if r["kind"] == "mcp_tool_call"]
        prompt_requests = [r for r in log.snapshot()
                           if r["kind"] == "model_request" and "H4_PROMPT" in (r.get("last_user") or "")]
        assert len(users) == 1, f"the original prompt must be delivered exactly once; got {len(users)} user messages"
        assert "H4_PROMPT" in oc_client.msg_text(users[0]), "the delivered message is not the prompt we sent"
        assert oc_client.msg_text(users[0]).lstrip().startswith("You are a QUICK WORKER"), \
            "the production quick_prompt bytes were not the delivered message"
        assert len(assistant_tools) == 1, f"expected one tool part; got {assistant_tools}"
        assert assistant_tools[0]["name"] == TOOL and assistant_tools[0]["status"] == "completed", assistant_tools[0]
        assert len(calls) == 1, f"expected exactly one MCP tool call in the delivery turn; got {calls}"
        assert calls[0]["name"] == "node", calls[0]
        assert prompt_requests and all(r.get("catalog_has_workflowy") for r in prompt_requests), \
            "the delivered prompt's own model request did not carry the Workflowy tool"
        assert proc.poll() is None, "the OpenCode server exited during the proof"
        mark("prompt_delivered_once", session=sid, message=mid, tool=assistant_tools[0]["name"],
             peer_calls=len(calls), model_requests_with_prompt=len(prompt_requests))
        receipt["delivery"] = {
            "session": sid, "message_id": mid, "user_messages": len(users),
            "prompt_sha256": sha256_text(prompt), "prompt_chars": len(prompt),
            "tool_parts": assistant_tools, "peer_tool_calls": calls,
            "model_requests": len(prompt_requests),
            "same_scratch_folder": True, "fresh_session_for_healing": False,
            "host_restarts": 0,
        }
        receipt["outcome"] = "pass"
        receipt["assertions"] = {"passed": [
            "failed first connection observed on a real binary",
            "no auto-heal: a fresh session in the same folder still lacked the tool before the connect POST",
            "POST /api/experimental/mcp/workflowy/connect?location[directory]=QUICK_DIR → 204, no body",
            "connected re-observed after a >= 4.4 s settle inside max_s",
            "the tool catalog carried workflowy_node at wait return (DF-01 delay recorded)",
            "the original prompt delivered exactly once through oc_seat.send, one tool executed, no restart",
        ]}
    finally:
        # Stop watchers, then every owned process/server by its exact handle; never by pattern.
        probe_stop.set()
        status_stop.set()
        for th in (probe_thread, status_thread):
            if th is not None:
                th.join(timeout=20)
        _stop_server(peer_srv)
        _stop_server(model_srv)
        if proc is not None:
            receipt["pids"]["opencode_serve"] = proc.pid
            if proc.poll() is None:
                proc.terminate()  # exact PID we started
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()  # still the same exact PID
                    proc.wait(timeout=5)
            receipt["owned_process_exit"] = proc.returncode
            time.sleep(0.2)
            try:
                os.kill(proc.pid, 0)
                receipt["cleanup"]["pid_alive_after_stop"] = True
            except ProcessLookupError:
                receipt["cleanup"]["pid_alive_after_stop"] = False
        if serve_log_handle is not None:
            serve_log_handle.close()
        log.add("cleanup", serve_exit=receipt.get("owned_process_exit"))
        log.close()

        receipt["duration_s"] = round(time.time() - started, 3)
        receipt.setdefault("outcome", "fail")
        receipt["counts"] = {"test_functions": 1, "expected_pytest_exit": 0 if receipt["outcome"] == "pass" else 1}

        # Evidence beside the durable receipt (the WSL scratch run dir itself is removed below).
        RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
        evidence = RECEIPTS_DIR / f"u05-h4-real-{run_id}-evidence"
        evidence.mkdir(parents=True, exist_ok=True)
        evidence_hashes = {}
        for name in ("serve.log", "events.jsonl"):
            src = run_root / name
            if src.is_file():
                shutil.copy2(src, evidence / name)
                evidence_hashes[name] = sha256_file(evidence / name)
        receipt["evidence_dir"] = str(evidence)
        receipt["evidence_sha256"] = evidence_hashes
        receipt["artifacts_sha256"] = {
            "oc_seat.py": receipt["worktree"].get("oc_seat_sha256"),
            "test": receipt["worktree"].get("test_sha256"),
            "binary": receipt["binary"].get("sha256"),
        }
        receipt_path = RECEIPTS_DIR / f"u05-h4-real-{run_id}.json"
        receipt_path.write_text(json.dumps(receipt, indent=1, default=str), encoding="utf-8")
        receipt["receipt_path"] = str(receipt_path)
        print(f"\nH4 receipt: {receipt_path}\noutcome: {receipt['outcome']} mode: {mode}", flush=True)

        if os.environ.get("OC_H4_KEEP_RUN") == "1":
            receipt["cleanup"]["run_root_kept"] = str(run_root)
            receipt_path.write_text(json.dumps(receipt, indent=1, default=str), encoding="utf-8")
        else:
            shutil.rmtree(run_root, ignore_errors=True)
            receipt["cleanup"]["run_root_removed"] = str(run_root)
            receipt_path.write_text(json.dumps(receipt, indent=1, default=str), encoding="utf-8")


# --------------------------------------------------------------------------- tiny readers used by the test


def dark_probe_usable(receipt, marker):
    for probe in receipt["probes"]:
        if probe.get("marker") == marker:
            return bool(probe.get("usable"))
    return False


def qs_value(query: str, key: str):
    values = urllib.parse.parse_qs(query).get(key)
    return values[0] if values else None
