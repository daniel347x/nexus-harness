#!/usr/bin/env python3
"""Prove the GPT writing rule, reminder and medium verbosity on the wire, without a real model call."""

import argparse
import base64
import json
import os
import queue
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins/readable-prose.ts"
PROMPT_RULES = REPO / "config/prompt_rules.json"
# Every config file the plugin reads through companion-schema: the rule and reminder, and GPT membership.
PLUGIN_CONFIG = (PROMPT_RULES, REPO / "config/models.json")
HOST = "127.0.0.1"
MODEL = "gpt-6.1-sol"
PROMPT = "Reply with the single word ok."
# readable-prose's applyGptVerbosity sets this on GPT primary requests; without the plugin OpenCode's own verbosity
# plugin sends "low" (core/src/plugin/verbosity.ts), so "low" on the wire means the plugin's setting was lost.
VERBOSITY = "medium"


class ProbeError(RuntimeError):
    """The probe could not establish the expected wire evidence."""


def load_prompt_rules(path: Path = PROMPT_RULES) -> tuple[str, str]:
    """The rule and its late reminder from config/prompt_rules.json; a gpt_match key is refused."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProbeError(f"cannot read {path}: {exc}") from exc
    except ValueError as exc:
        raise ProbeError(f"{path} is not JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != "prompt-rules/1":
        raise ProbeError(f"{path}: schema must be 'prompt-rules/1'")

    def walk(value, prefix=""):
        if isinstance(value, dict):
            for key, item in value.items():
                here = f"{prefix}.{key}" if prefix else key
                if key == "gpt_match":
                    raise ProbeError(f"{path}: forbidden key {here} (prompt-rules owns no model match)")
                walk(item, here)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{prefix}[{index}]")

    walk(data)
    prose = data.get("readable_prose")
    rule = prose.get("rule") if isinstance(prose, dict) else None
    reminder = prose.get("reminder") if isinstance(prose, dict) else None
    if not isinstance(rule, str) or not rule or not isinstance(reminder, str) or not reminder:
        raise ProbeError(f"{path}: readable_prose.rule and readable_prose.reminder must be non-empty strings")
    return rule, reminder


def message_texts(item):
    content = item.get("content")
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [part.get("text") if isinstance(part, dict) else None for part in content]
    return []


def check_body(body, rule, reminder):
    """Return the rule's wire location; fail if either exact text or the plugin's medium verbosity is missing."""
    items = body.get("input") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise ProbeError("the Responses body did not contain an input list")
    instructions = body.get("instructions")
    if isinstance(instructions, str) and rule in instructions:
        location = "top-level instructions"
    else:
        location = next(
            (f"a {item['role']} message" for item in items if isinstance(item, dict)
             and item.get("role") in ("developer", "system")
             and any(isinstance(text, str) and rule in text for text in message_texts(item))),
            None,
        )
    if location is None:
        raise ProbeError("the full writing rule was missing from instructions and developer/system messages")

    users = [i for i, item in enumerate(items) if isinstance(item, dict) and item.get("role") == "user"]
    if not users or PROMPT not in message_texts(items[users[-1]]):
        raise ProbeError("the probe prompt was missing from the last user message")
    if len(users) < 2 or users[-2] != users[-1] - 1 or message_texts(items[users[-2]]) != [reminder]:
        raise ProbeError("the exact reminder was missing as a separate user message immediately before the prompt")
    text = body.get("text")
    verbosity = text.get("verbosity") if isinstance(text, dict) else None
    if verbosity != VERBOSITY:
        raise ProbeError(f"the request's text.verbosity was {verbosity!r}, not readable-prose's {VERBOSITY!r}")
    return location


class CaptureHandler(BaseHTTPRequestHandler):
    """Save Responses POSTs and return a deliberate non-retryable error."""

    def log_message(self, *_args):
        pass

    def read_body(self):
        if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length", "0")))
        parts = []
        while size := int(self.rfile.readline().split(b";", 1)[0].strip(), 16):
            parts.append(self.rfile.read(size))
            self.rfile.readline()
        return b"".join(parts)

    def do_POST(self):
        body = self.read_body()
        if self.path.split("?", 1)[0].endswith("/responses"):
            self.server.captures.put(body)
        reply = b'{"error":{"message":"capture only","type":"invalid_request_error"}}'
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.send_header("x-should-retry", "false")
        self.end_headers()
        with suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(reply)


def isolated_api(port, password, path, body=None, timeout=5):
    # A direct connection with a fresh password: no proxy, redirects or live client defaults.
    auth = base64.b64encode(f"opencode:{password}".encode()).decode()
    method = "GET" if body is None else "POST"
    with closing(HTTPConnection(HOST, port, timeout=timeout)) as conn:
        conn.request(method, path, None if body is None else json.dumps(body), {
            "Authorization": f"Basic {auth}", "Content-Type": "application/json",
        })
        reply = conn.getresponse()
        if not 200 <= reply.status < 300:
            raise ProbeError(f"{method} {path} returned HTTP {reply.status}")
        raw = reply.read()
    data = json.loads(raw) if raw else {}
    return data.get("data", data) if isinstance(data, dict) else data


def wait_for_server(proc, port, password):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ProbeError(f"the isolated server exited with status {proc.returncode}; use --keep for its log")
        try:
            info = isolated_api(port, password, "/api/info", timeout=2)
        except (OSError, HTTPException):
            time.sleep(0.25)
            continue
        if not isinstance(info, dict) or info.get("pid") != proc.pid:
            raise ProbeError(f"port {port} did not answer as the isolated server")
        if not isinstance(version := info.get("version"), str):
            raise ProbeError("the isolated server did not report its version")
        return version
    raise ProbeError("the isolated server did not become ready; use --keep for its log")


def capture_turn(root, args, capture):
    cfg = root / "config/opencode"
    (cfg / "plugins").mkdir(parents=True)
    for name in (PLUGIN.name, "companion-schema.ts", "source-context.ts"):
        shutil.copyfile(REPO / "plugins" / name, cfg / "plugins" / name)
    # The companion plugins bind their source identity from ../.published-source.json (source-context.ts), whose root
    # must be the folder holding plugins/: the copy carries the published snapshot's own identity at the copy's root.
    from published_source import identity_from_file
    identity = identity_from_file(PLUGIN)
    if identity is None:
        raise ProbeError(f"{PLUGIN} is not inside a published snapshot; run the probe through oc.sh")
    (cfg / ".published-source.json").write_text(json.dumps({**identity, "root": str(cfg)}), encoding="utf-8")
    (cfg / "config").mkdir(parents=True)
    for source in PLUGIN_CONFIG:
        shutil.copyfile(source, cfg / "config" / source.name)
    repo_config = json.loads((REPO / "config/opencode.json").read_text(encoding="utf-8"))
    model = repo_config["providers"]["openai"]["models"][MODEL]
    base_url = f"http://{HOST}:{capture.server_port}/openai/v1"
    (cfg / "opencode.json").write_text(json.dumps({
        "model": f"openai/{MODEL}",
        "providers": {"openai": {"settings": {"baseURL": base_url}, "models": {MODEL: model}}},
        "plugins": [],
    }), encoding="utf-8")

    # A standalone `opencode serve` adopts its password from OPENCODE_PASSWORD in its own environment (cli/src/env.ts);
    # service.json is read only by `opencode service` commands, so without it the throwaway answered every call 401.
    password = secrets.token_urlsafe(24)
    env = {
        "OPENCODE_PASSWORD": password,
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_RUNTIME_DIR": str(root / "run"),
        "TMPDIR": str(root / "tmp"),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENAI_API_KEY": "sk-capture-dummy",
    }
    for path in (root / "run", root / "tmp"):
        path.mkdir(mode=0o700)
    with (root / "serve.log").open("wb") as log:
        proc = subprocess.Popen(
            [str(Path(args.binary).expanduser().resolve()), "serve", "--hostname", HOST,
             "--port", str(args.port), "--print-logs", "--log-level", "info"],
            cwd=root, env=env, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            version = wait_for_server(proc, args.port, password)
            session = isolated_api(args.port, password, "/api/session", {
                "title": "Writing rule probe", "model": {"providerID": "openai", "id": MODEL, "variant": "high"},
            }, timeout=30)
            if not isinstance(session, dict) or not isinstance(session.get("id"), str):
                raise ProbeError("the isolated server did not return a session ID")
            isolated_api(args.port, password, f"/api/session/{session['id']}/prompt", {"text": PROMPT}, timeout=30)
            try:
                raw = capture.captures.get(timeout=120)
            except queue.Empty:
                raise ProbeError("no Responses request reached the capture server; use --keep for the log") from None
            (root / "request-body.json").write_bytes(raw)
            return version, json.loads(raw)
        finally:
            if proc.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


# @beacon[
#   id=oc-prose-probe@main,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Runs a throwaway OpenCode GPT turn into a loopback recorder, reading the rule and reminder from config/prompt_rules.json, and checks both supported wire locations for that rule, the late user reminder and readable-prose's medium text.verbosity without using the live service or any login.,
# ]
def main():
    """Report one pass or failure line and clean up unless captures were requested."""
    parser = argparse.ArgumentParser(description=__doc__, prog="oc.sh prose_probe")
    parser.add_argument("--binary", default=os.environ.get("OPENCODE_BIN") or "~/.opencode/bin/opencode",
                        help="OpenCode binary path (default: OPENCODE_BIN or %(default)s)")
    parser.add_argument("--port", type=int, default=4199, help="isolated OpenCode port (default: %(default)s)")
    parser.add_argument("--capture-port", type=int, default=18931, help="capture port (default: %(default)s)")
    parser.add_argument("--keep", action="store_true", help="keep the temporary capture directory and server log")
    args = parser.parse_args()
    root = None
    try:
        ports = (args.port, args.capture_port)
        if any(not 1 <= port <= 65535 for port in ports):
            raise ProbeError("ports must be between 1 and 65535")
        if args.port == args.capture_port or set(ports) & {4096, 4097}:
            raise ProbeError("use distinct probe ports, not the live service or proxy ports (4096 and 4097)")
        with socket.socket() as sock:
            sock.bind((HOST, args.port))  # Do not send even a readiness request to a port already in use.

        rule, reminder = load_prompt_rules()
        root = Path(tempfile.mkdtemp(prefix="oc-prose-"))
        with ThreadingHTTPServer((HOST, args.capture_port), CaptureHandler) as capture:
            capture.captures = queue.Queue()
            threading.Thread(target=capture.serve_forever, daemon=True).start()
            try:
                version, body = capture_turn(root, args, capture)
                location = check_body(body, rule, reminder)
            finally:
                capture.shutdown()
        result = (f"PASS: OpenCode {version} sent the full rule in {location}, the separate reminder immediately before "
                  f"the prompt, and text.verbosity {VERBOSITY}.")
        code = 0
    except (ProbeError, OSError, HTTPException, ValueError, KeyError, KeyboardInterrupt) as exc:
        reason = " ".join(str(exc).splitlines()) or "interrupted"
        result, code = f"FAIL: {reason}", 1
    if root is not None:
        if args.keep:
            result += f" Captures kept in {root}."
        else:
            shutil.rmtree(root)
    print(result)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
