#!/usr/bin/env python3
"""Current-binary H4 proof on OpenCode 2.2.6: one folder, one worker session and one original prompt.

REAL: the selected 2.2.6 binary as an isolated `opencode serve`, its failed first MCP connection, the bodyless
connect POST/204 with the identical location query, `tools/list`, the full five-second settle and connected
re-observation, the copied registered plugin, production wait/send, and one tool execution in the binary's executor.
SCRIPTED: the local OpenAI-compatible model and the one-tool MCP peer, both credential-free and wholly private.
There are no catalog-witness sessions, paid/provider calls, native Claude claims, old 2.0.24 receipts or replayed
executor observations. The original worker model request itself is the useful-catalog witness.

The test requires an explicitly prepared HOME below /tmp/opencode/daemon-fixes-h4-c145 and skips otherwise. Inherited
credential/config/endpoint/provider/proxy/CC/MCP/context-host/socket/token/URL and desktop/runtime channel names are
cleared before project imports; names only are recorded, never values. Every owned server PID is recorded with its
birth/image/handle and stopped only by that exact identity.

Run from the worktree with the program interpreter and a fresh HOME, for example:

  HOME=/tmp/opencode/daemon-fixes-h4-c145/home-production PYTHONDONTWRITEBYTECODE=1 \
  /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python \
  -m pytest scripts/test_oc_quick_reconnect_real.py::test_h4_reconnect_real_binary -q -p no:cacheprovider

OC_H4_MODE=base substitutes the exact pre-H4 wait function from Git and must FAIL, proving behavioral sensitivity.
Receipts distinguish actual binary/executor observations from scripted content and forced test cleanup from product
natural-exit proof.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import secrets
import shutil
import signal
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
RUN_ROOT_BASE = Path(os.environ.get("OC_H4_RUN_ROOT", "/tmp/opencode/daemon-fixes-h4-c145/runs"))
EVIDENCE_ROOT = Path(os.environ.get(
    "OC_H4_EVIDENCE_ROOT", "/mnt/c/tmp/daemon-fixes/C145-h4-reconciliation/real-binary"))
BASE_COMMIT = os.environ.get("OC_H4_BASE_COMMIT", "83a3e5c")
PRODUCTION_PORTS = (4096, 4097, 8765, 8766, 9911)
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


TEST_INPUT_NAMES = {
    "OC_H4_RUN_ROOT", "OC_H4_EVIDENCE_ROOT", "OC_H4_BASE_COMMIT", "OC_H4_MODE", "OC_H4_COMMAND",
    "OC_H4_SELECTION", "OC_H4_KEEP_RUN", "OC_OPENCODE_BINARY",
}
CLEAR_EXACT = {
    "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
    "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "PULSE_SERVER", "XAUTHORITY", "DESKTOP_SESSION",
    "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "XDG_SESSION_DESKTOP", "WINDOWID", "SSH_AUTH_SOCK", "SSH_AGENT_PID",
    "VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "NODE_PATH", "WSLENV", "TMPDIR", "TMP", "TEMP",
}
CLEAR_PREFIXES = ("WORKFLOWY_", "OPENCODE_", "CC_", "CLAUDE", "MCP_", "OC_CLAUDE", "OC_MCP", "OC_CONTEXT", "OC_PROXY")
CLEAR_MARKERS = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH", "PROXY", "SOCKET", "_URL", "BASEURL", "ENDPOINT")


def isolate_environment(home: Path, runtime: Path, tmp: Path) -> list[str]:
    """Clear inherited channels by name only, then inject only fixture-owned paths; no values are inspected."""
    cleared = []
    for name in list(os.environ):
        upper = name.upper()
        if name in TEST_INPUT_NAMES:
            continue
        if (upper in CLEAR_EXACT or upper.startswith(CLEAR_PREFIXES)
                or any(marker in upper for marker in CLEAR_MARKERS)):
            os.environ.pop(name, None)
            cleared.append(name)
    runtime.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(home)
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    os.environ["TMPDIR"] = os.environ["TMP"] = os.environ["TEMP"] = str(tmp)
    return sorted(cleared)


def process_identity(pid: int) -> dict:
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return {"pid": pid, "start_ticks": stat[19], "image": str(Path(f"/proc/{pid}/exe").resolve())}


def process_alive(identity: dict) -> bool:
    try:
        fields = Path(f"/proc/{identity['pid']}/stat").read_text().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return fields[19] == identity["start_ticks"] and fields[2] != "Z"


def descendant_identities(pid: int) -> list[dict]:
    rows = []
    try:
        children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    except FileNotFoundError:
        return rows
    for child in children:
        child_pid = int(child)
        try:
            rows.append(process_identity(child_pid))
            rows.extend(descendant_identities(child_pid))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return rows


def signal_identity(identity: dict, sig: int) -> None:
    if not process_alive(identity):
        return
    pidfd = os.pidfd_open(identity["pid"])
    try:
        signal.pidfd_send_signal(pidfd, sig)
    finally:
        os.close(pidfd)


def git(*args: str, timeout: int = 30) -> str:
    out = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                         timeout=timeout, stdin=subprocess.DEVNULL)
    return (out.stdout if out.returncode == 0 else out.stderr).strip()


def free_port(exclude=()):
    blocked = set(PRODUCTION_PORTS) | set(exclude)
    for _ in range(50):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        finally:
            s.close()
        if port not in blocked:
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


class CapableMCPPeer(MCPPeer):
    """The same scripted peer with protocol-1 metadata; 2.2's active key carriage is proved at execute.before."""

    def _send(self, code, body, session=None):
        result = body.get("result") if isinstance(body, dict) else None
        if isinstance(result, dict) and "protocolVersion" in result:
            result["_meta"] = {"workflowy-nexus/invocation": {"protocol": 1}}
        return super()._send(code, body, session)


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
    if not str(home).startswith("/tmp/opencode/daemon-fixes-h4-c145/"):
        pytest.skip("H4 real proof needs an explicitly isolated HOME under /tmp/opencode/daemon-fixes-h4-c145; "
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
    cleared_environment = isolate_environment(home, run_root / "runtime", run_root / "tmp")

    log = EventLog(run_root / "events.jsonl")
    serve_port = free_port()
    peer_port = free_port((serve_port,))
    model_port = free_port((serve_port, peer_port))
    base_url = f"http://127.0.0.1:{serve_port}"
    quick_str = str(quick_dir)
    list_path = "/api/mcp?" + urllib.parse.urlencode({"location[directory]": quick_str})
    password = secrets.token_urlsafe(24)

    receipt = {
        "schema": "leg10-h4-real-proof/v2",
        "run_id": run_id,
        "mode": mode,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "command": os.environ.get("OC_H4_COMMAND") or f"{sys.executable} -m pytest {__file__} -q -p no:cacheprovider",
        "selection": os.environ.get("OC_H4_SELECTION") or f"{Path(__file__).name}::test_h4_reconnect_real_binary",
        "interpreter": {"path": sys.executable, "version": sys.version.split()[0]},
        "home": str(home),
        "home_isolated": str(home).startswith("/tmp/opencode/daemon-fixes-h4-c145/"),
        "environment": {"cleared_channel_names_before_project_imports": cleared_environment,
                        "injected_fixture_names": ["HOME", "XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP",
                                                   "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                                                   "XDG_CACHE_HOME", "OPENCODE_BASE", "OPENCODE_PASSWORD"]},
        "worktree": {"path": str(REPO)},
        "binary": {"path": str(binary)},
        "plugin": {},
        "ports": {"opencode": serve_port, "mcp_peer": peer_port, "fake_model": model_port},
        "pids": {},
        "timeline": [],
        "ledger": [],
        "status_observations": [],
        "df01": {},
        "delivery": {},
        "base_mutation": None,
        "real_vs_fake": {
            "real": ["selected OpenCode 2.2.6 binary as a throwaway serve process",
                     "the binary's own MCP client: failed first connect, bodyless POST/204, reconnect and tools/list",
                     "the copied registered plugin, production oc_seat.wait_quick_mcp and oc_seat.send",
                     "one real tool execution inside the binary's executor loop",
                     "the original worker model request's actual tool catalog"],
            "fake": ["local OpenAI-chat-compatible SSE model provider (scripted replies, no credentials, no cost)",
                     "MCP peer contents (one fake `node` tool over loopback)",
                     "scratch QUICK_DIR"],
            "replay": [],
            "native_model_executor": "the actual OpenCode executor runs against a scripted local model, not a replay; "
                                     "this is not signed-in native Claude or paid inference",
        },
        "cleanup": {},
    }

    def mark(step, **fields):
        row = {"step": step, "t": round(time.time(), 6), "rel": round(time.time() - started, 3), **fields}
        receipt["timeline"].append(row)
        log.add("step", **row)
        return row

    proc = None
    pidfd = None
    serve_log_handle = None
    peer_srv = model_srv = None
    status_stop = threading.Event()
    status_thread = None
    created_sessions = []
    owned_descendants = []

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
            "dirty": git("status", "--porcelain=v1", "--untracked-files=all").splitlines(),
            "oc_seat_sha256": sha256_file(SCRIPTS / "oc_seat.py"),
            "test_sha256": sha256_file(Path(__file__)),
        })
        version_text = subprocess.run([str(binary), "--version"], capture_output=True, text=True,
                                      timeout=30, stdin=subprocess.DEVNULL).stdout.strip()
        receipt["binary"].update({
            "version": version_text,
            "sha256": sha256_file(binary),
            "matches_expected_v2_2_6": "2.2.6" in version_text,
        })
        assert "2.2.6" in version_text, f"the selected binary is not 2.2.6: {version_text!r}"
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
            return code, parsed

        for module in (oc_client, oc_common, oc_seat):
            if hasattr(module, "oc_request"):
                monkeypatch.setattr(module, "oc_request", recording_request)
        original_create_session = oc_client.oc_create_session

        def recording_create_session(*args, **kwargs):
            code, session = original_create_session(*args, **kwargs)
            created_sessions.append({"code": code, "id": session.get("id") if isinstance(session, dict) else None})
            return code, session

        monkeypatch.setattr(oc_client, "oc_create_session", recording_create_session)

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
        plugin_source = REPO / "plugins" / "mcp-fetch-timeout.ts"
        installed_plugin = config_dir / "plugins" / plugin_source.name
        installed_plugin.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plugin_source, installed_plugin)
        receipt["plugin"] = {"source": str(plugin_source), "copied": str(installed_plugin),
                             "source_sha256": sha256_file(plugin_source),
                             "copied_sha256": sha256_file(installed_plugin)}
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
        receipt["pids"]["opencode_serve"] = process_identity(proc.pid) | {"handle": "pidfd"}
        pidfd = os.pidfd_open(proc.pid)
        mark("opencode_serve_started", pid=proc.pid, port=serve_port)

        info = wait_until(oc_client.oc_info, lambda i: isinstance(i, dict) and bool(i.get("version")),
                          timeout=60, what="/api/info")
        receipt["binary"]["reported_version"] = info.get("version")
        assert info.get("version") == "2.2.6", f"the isolated server reports {info.get('version')!r}, not 2.2.6"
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

        # -- the peer starts listening on the same private port ----------------------------------
        peer_srv = _serve(CapableMCPPeer, peer_port, log)
        mark("fixtures_listening", mcp_peer=peer_port, fake_model=model_port)

        # Listening alone does not heal this failed folder or produce any MCP request.
        assert location_status() == "failed"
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

        status_thread = threading.Thread(target=status_watcher, name="status-watcher", daemon=True)
        status_thread.start()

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

        status_stop.set()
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
                       and r["t0"] >= first_post["t1"] + 5.0]
        assert settle_rows, "no connected re-observation after the full five-second settle"
        settle_observed = t_return - first_post["t1"]
        assert settle_observed >= 5.0, f"the wait returned {settle_observed:.2f}s after the connect POST; no full settle"
        assert t_return - t_wait <= MAX_WAIT, "the wait exceeded its existing max budget"
        tools_list = [r for r in log.snapshot() if r["kind"] == "mcp_tools_list"]
        assert tools_list, "the real binary never requested tools/list after the same-folder reconnect"
        receipt["df01"] = {
            "connected_at": round(t_connected, 6),
            "post_to_connected_s": round(post_to_connected, 3),
            "settle_observed_s": round(settle_observed, 3),
            "tools_list_count": len(tools_list),
            "catalog_witness": "MCP tools/list plus the one original worker model request below",
            "extra_catalog_sessions": 0,
            "note": "full settle and connected re-observation are measured; no immediate-miss or old replay is imported",
        }
        mark("catalog_tools_list", count=len(tools_list), extra_catalog_sessions=0)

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
        (run_root / "messages.json").write_text(json.dumps(monkey, indent=2, default=str), encoding="utf-8")
        users = [m for m in monkey if oc_client.msg_type(m) == "user"]
        assistant_tools = []
        for m in monkey:
            if oc_client.msg_type(m) == "assistant":
                assistant_tools.extend(oc_client.msg_tools(m))
        calls = [r for r in log.snapshot() if r["kind"] == "mcp_tool_call"]
        model_requests = [r for r in log.snapshot() if r["kind"] == "model_request"]
        assert len(created_sessions) == 1 and created_sessions[0]["id"] == sid, \
            f"exactly one original worker session is required, got {created_sessions}"
        assert len(users) == 1, f"the original prompt must be delivered exactly once; got {len(users)} user messages"
        assert "H4_PROMPT" in oc_client.msg_text(users[0]), "the delivered message is not the prompt we sent"
        assert oc_client.msg_text(users[0]).lstrip().startswith("You are a QUICK WORKER"), \
            "the production quick_prompt bytes were not the delivered message"
        assert len(assistant_tools) == 1, f"expected one tool part; got {assistant_tools}"
        assert assistant_tools[0]["name"] == TOOL and assistant_tools[0]["status"] == "completed", assistant_tools[0]
        assert len(calls) == 1, f"expected exactly one MCP tool call in the delivery turn; got {calls}"
        assert calls[0]["name"] == "node", calls[0]
        assert model_requests and all(r.get("catalog_has_workflowy") for r in model_requests), \
            "the original worker's own model request did not carry a useful Workflowy catalog"
        assert min(r["t"] for r in tools_list) <= min(r["t"] for r in model_requests), \
            "the model request preceded the real tools/list catalog"
        carrier = calls[0]["arguments"]["params"]["_nexus"]
        assert carrier["protocol"] == 1 and carrier["intent"] == "invoke"
        assert carrier["invocation_id"].startswith("nxi1-"), "the copied registered plugin did not inject the key"
        assert proc.poll() is None, "the OpenCode server exited during the proof"
        mark("prompt_delivered_once", session=sid, message=mid, tool=assistant_tools[0]["name"],
             peer_calls=len(calls), model_requests=len(model_requests))
        receipt["delivery"] = {
            "session": sid, "message_id": mid, "user_messages": len(users),
            "prompt_sha256": sha256_text(prompt), "prompt_chars": len(prompt),
            "tool_parts": assistant_tools, "peer_tool_calls": calls,
            "model_requests": len(model_requests), "created_sessions": created_sessions,
            "same_scratch_folder": True, "session_created_for_healing": False, "extra_catalog_sessions": 0,
            "host_restarts": 0,
        }
        receipt["outcome"] = "pass"
        receipt["assertions"] = {"passed": [
            "failed first connection observed on the actual 2.2.6 binary",
            "listening alone did not heal the failed folder or produce MCP traffic",
            "one bodyless POST /api/experimental/mcp/workflowy/connect with the identical location query → 204",
            "full five-second settle and connected re-observation inside the existing max_s",
            "actual tools/list and the original worker model request carried workflowy_node",
            "one original session/prompt through oc_seat.send, one tool executed, no restart or replay",
        ]}
    finally:
        # Stop watchers, then every owned process/server by exact recorded birth/image/handle; never by pattern.
        status_stop.set()
        if status_thread is not None:
            status_thread.join(timeout=20)
        _stop_server(peer_srv)
        _stop_server(model_srv)
        if proc is not None:
            identity = receipt["pids"]["opencode_serve"]
            owned_descendants = descendant_identities(proc.pid)
            receipt["owned_descendants"] = owned_descendants
            if proc.poll() is None:
                signal_identity(identity, signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    receipt["cleanup"]["forced_test_cleanup"] = True
                    signal_identity(identity, signal.SIGKILL)
                    proc.wait(timeout=5)
            for child in reversed(owned_descendants):
                if process_alive(child):
                    signal_identity(child, signal.SIGTERM)
            time.sleep(0.2)
            for child in reversed(owned_descendants):
                if process_alive(child):
                    receipt["cleanup"]["forced_test_cleanup"] = True
                    signal_identity(child, signal.SIGKILL)
            receipt["owned_process_exit"] = proc.returncode
            survivors = [row for row in [identity, *owned_descendants] if process_alive(row)]
            receipt["cleanup"]["survivors"] = survivors
            receipt["cleanup"]["pid_alive_after_stop"] = bool(survivors)
        if pidfd is not None:
            os.close(pidfd)
        if serve_log_handle is not None:
            serve_log_handle.close()
        log.add("cleanup", serve_exit=receipt.get("owned_process_exit"))
        log.close()

        receipt["duration_s"] = round(time.time() - started, 3)
        receipt.setdefault("outcome", "fail")
        receipt["counts"] = {"test_functions": 1, "expected_pytest_exit": 0 if receipt["outcome"] == "pass" else 1}

        # Evidence beside the uniquely named durable receipt (the short private run dir is removed below).
        RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
        EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
        evidence = EVIDENCE_ROOT / f"leg10-h4-real-{run_id}-evidence"
        evidence.mkdir(parents=True, exist_ok=True)
        evidence_hashes = {}
        for name in ("serve.log", "events.jsonl", "messages.json"):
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
            "plugin_source": receipt["plugin"].get("source_sha256"),
            "plugin_copied": receipt["plugin"].get("copied_sha256"),
        }
        receipt_path = RECEIPTS_DIR / f"leg10-h4-real-{run_id}.json"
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
        receipt_path.with_suffix(".json.sha256").write_text(
            sha256_file(receipt_path) + "  " + receipt_path.name + "\n", encoding="utf-8")
        if receipt["cleanup"].get("survivors"):
            raise RuntimeError(f"owned fixture processes survived exact-identity cleanup: {receipt['cleanup']['survivors']}")


# --------------------------------------------------------------------------- tiny readers used by the test


def qs_value(query: str, key: str):
    values = urllib.parse.parse_qs(query).get(key)
    return values[0] if values else None
