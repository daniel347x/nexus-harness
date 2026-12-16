"""Opt-in, credential-free probes of the installed native Bash and shell tool paths."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import threading

import pytest

from claude_headless import launch
import memory_cap_exec as cap
import oc_memory_cap as installer


pytestmark = pytest.mark.skipif(not os.environ.get("OC_MEMORY_CAP_NATIVE_TEST"),
                                reason="requires both installed runtimes and a disposable systemd namespace")
CLAUDE_ID = "19af6ea4-a832-4270-a76a-c544b51cd644"


def openai(tool, calls):
    common = {"id": "chatcmpl-local", "object": "chat.completion.chunk", "created": 1700000000, "model": "fixture"}
    delta = {"role": "assistant"}
    if calls:
        delta["tool_calls"] = [{"index": i, "id": f"call_fixture_{i}", "type": "function",
                               "function": {"name": tool, "arguments": json.dumps(args)}}
                               for i, args in enumerate(calls)]
    else:
        delta["content"] = "Fixture finished."
    chunks = [{**common, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
              {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]}]
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


def anthropic(tool, calls):
    start = {"id": "msg_fixture_native", "type": "message", "role": "assistant", "model": "claude-haiku-4-5",
             "content": [], "stop_reason": None, "stop_sequence": None,
             "usage": {"input_tokens": 50, "output_tokens": 1}}
    frames = [{"type": "message_start", "message": start}]
    if calls:
        for i, args in enumerate(calls):
            frames.extend([{"type": "content_block_start", "index": i,
                            "content_block": {"type": "tool_use", "id": f"toolu_fixture_{i}", "name": tool, "input": {}}},
                           {"type": "content_block_delta", "index": i,
                            "delta": {"type": "input_json_delta", "partial_json": json.dumps(args)}},
                           {"type": "content_block_stop", "index": i}])
    else:
        frames.extend([{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                       {"type": "content_block_delta", "index": 0,
                        "delta": {"type": "text_delta", "text": "Fixture finished."}},
                       {"type": "content_block_stop", "index": 0}])
    frames.extend([{"type": "message_delta", "delta": {"stop_reason": "tool_use" if calls else "end_turn",
                                                       "stop_sequence": None}, "usage": {"output_tokens": 50}},
                   {"type": "message_stop"}])
    return "".join(f"event: {row['type']}\ndata: {json.dumps(row)}\n\n" for row in frames)


@contextmanager
def model_stub(backend, calls):
    requests = []
    tool_call_sent = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            nonlocal tool_call_sent
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            if self.path.startswith("/v1/messages/count_tokens"):
                reply, kind = '{"input_tokens":50}', "application/json"
            else:
                tool = "Bash" if backend == "claude" else "shell"
                advertised = {t.get("name") or (t.get("function") or {}).get("name") for t in body.get("tools", [])}
                first = tool in advertised and not tool_call_sent
                tool_call_sent |= first
                render = anthropic if backend == "claude" else openai
                reply, kind = render(tool, calls if first else []), "text/event-stream"
            buf = reply.encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(buf)))
            self.end_headers()
            self.wfile.write(buf)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def clean_env(home):
    home.mkdir()
    return {"HOME": str(home), "SHELL": "/bin/bash", "TERM": "dumb", "LANG": "C.UTF-8",
            "USER": os.environ["USER"], "PATH": os.environ["PATH"],
            **{f"XDG_{part}_HOME": str(home / part.lower()) for part in ("CONFIG", "DATA", "STATE", "CACHE")},
            "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1", "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def stop_own_pty(home):
    for pid in Path("/proc").iterdir():
        try:
            if not pid.name.isdecimal() or (pid / "comm").read_text().strip() != "opencode-pty":
                continue
            if f"HOME={home}".encode() in (pid / "environ").read_bytes().split(b"\0"):
                os.kill(int(pid.name), signal.SIGTERM)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_native_foreground_background_share_one_session_budget(tmp_path, backend):
    binary = shutil.which(backend)
    assert binary, f"Install {backend} before running this opt-in test"
    root = tmp_path / "lab"
    home = tmp_path / "home"
    env = clean_env(home)
    (tmp_path / "build.c").write_text("int main(void) { return 0; }\n")
    with installer.lab(root) as (config, _):
        def witness(target):
            output = shlex.quote(str(tmp_path / target))
            return (
                '{ printf "%s\\n" "$$"; cat /proc/$$/cgroup; '
                'leaf="$(cut -d: -f3 /proc/$$/cgroup)"; '
                'cat "/sys/fs/cgroup$leaf/memory.events.local"; } > ' + output
            )

        bg_path = shlex.quote(str(tmp_path / "background"))
        bg = witness("background") + "; sleep 1"
        fg = witness("foreground") + "; " + (
            f"for attempt in $(seq 1 25); do [ ! -s {bg_path} ] || break; sleep .2; done; "
            "/usr/bin/cc build.c -o built && ./built"
        )
        calls = [{"command": bg, "background": True}, {"command": fg}]
        if backend == "claude":
            calls = [{"command": bg, "run_in_background": True, "description": "Read the background cgroup"},
                     {"command": fg, "description": "Read the foreground cgroup and compile a small program"}]
        with model_stub(backend, calls) as (address, requests):
            if backend == "opencode":
                conf = Path(env["XDG_CONFIG_HOME"]) / "opencode"
                plugin_dir = conf / "plugins"
                plugin_dir.mkdir(parents=True)
                plugin = (installer.HERE.parent / "plugins/command-memory-cap.ts").read_text()
                (plugin_dir / "command-memory-cap.ts").write_text(
                    plugin.replace(str(cap.INSTALL_DIR), str(root)))
                (conf / "opencode.json").write_text(json.dumps({
                    "warming": False, "model": "fixture/fixture",
                    "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
                    "providers": {"fixture": {"name": "Local test", "package": "@ai-sdk/openai-compatible",
                        "settings": {"baseURL": address + "/v1", "apiKey": "local-fixture"},
                        "models": {"fixture": {"name": "Local test", "limit": {"context": 100000, "output": 8192},
                                               "capabilities": {"tools": True}}}}}
                }))
                command = [binary, "--standalone", "run", "--format", "json", "--model", "fixture/fixture",
                           "Run the fixture's two shell calls once."]
            else:
                env.update({
                    "ANTHROPIC_BASE_URL": address,
                    "ANTHROPIC_API_KEY": "local-fixture",
                    "CC_CONTEXT_EXECUTION_ID": "cc-" + CLAUDE_ID,
                })
                launch.command_memory_environment(env, CLAUDE_ID, install=root)
                command = [binary, "-p", "--setting-sources", "", "--strict-mcp-config", "--tools", "Bash",
                           "--allowedTools", "Bash", "--permission-mode", "dontAsk", "--model", "claude-haiku-4-5",
                           "--session-id", CLAUDE_ID, "--output-format", "stream-json", "--verbose",
                           "Run the fixture's two shell calls once."]
            try:
                done = subprocess.run(command, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=45)
            finally:
                if backend == "opencode":
                    stop_own_pty(home)
            print(f"{backend}: native requests {[p for p, _ in requests]} · exit {done.returncode}")
            if done.returncode or not (tmp_path / "built").is_file():
                advertised = [[t.get("name") or (t.get("function") or {}).get("name") for t in body.get("tools", [])]
                              for _, body in requests]
                print(f"Advertised tools: {advertised}\n{done.stdout[-7500:]}\n{done.stderr[-4500:]}")
                pytest.fail("The native build did not complete")
        paths = []
        for kind in ("foreground", "background"):
            pid, membership, *events = (tmp_path / kind).read_text().splitlines()
            assert pid.isdecimal() and membership.startswith("0::" + config.parent + "/")
            assert "oom_kill 0" in events
            print(f"{backend} {kind}: PID {pid} · {membership} · {', '.join(events)}")
            paths.append(Path(membership[3:]))
        assert paths[0] != paths[1] and paths[0].parent == paths[1].parent
        if backend == "claude":
            assert paths[0].parent.name.endswith(cap.session_slice_key("cc-" + CLAUDE_ID) + ".slice")
