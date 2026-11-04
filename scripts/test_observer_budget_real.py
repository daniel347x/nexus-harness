"""Faithful replay neighbours: unchanged WSL adapters against a private MCP peer.

Real HTTP/SDK initialization, reconnect, framing and DELETE; synthetic drain
advice/503 refusal, not a Windows-native NEXUS drain or native executor proof.
"""
import argparse
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import pytest

import oc_common
import oc_map_refresh as M
import oc_socket_wait as W
import oc_view
import workflowy_invocation as I


@contextmanager
def private_peer(surface):
    state = {"refuse_until": 0, "faulted": False, "requests": [], "initializes": 0, "refusals": 0,
             "deletes": 0, "launches": 0}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def answer(self, status, value=None, session=False):
            data = json.dumps(value).encode() if value is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if session:
                self.send_header("Mcp-Session-Id", "private-u05-session")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.answer(405)

        def do_DELETE(self):
            state["deletes"] += 1
            self.answer(204)

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append((time.monotonic(), request))
            method = request["method"]
            if method == "initialize":
                state["initializes"] += 1
                if time.monotonic() < state["refuse_until"]:
                    state["refusals"] += 1
                    self.answer(503, {"error": "private successor not ready"})
                    return
                value = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                         "serverInfo": {"name": "u05-private-peer", "version": "1"},
                         "_meta": {I.META_KEY: {"protocol": 1}}}
            elif method.startswith("notifications/"):
                self.answer(202)
                return
            elif method == "server/discover":
                self.answer(200, {"jsonrpc": "2.0", "id": request["id"],
                                  "error": {"code": -32601, "message": "Method not found"}})
                return
            elif method == "tools/list":
                value = {"tools": []}
            else:
                assert method == "tools/call"
                family = request["params"]["name"]
                args = request["params"]["arguments"]
                fault = (family, args["verb"]) == (("node", "read") if surface == "socket" else ("system", "job.status"))
                if fault and not state["faulted"]:
                    state["faulted"] = True
                    state["refuse_until"] = time.monotonic() + .8
                    value = I.error_result({"code": "restarting", "message": "private replay drain",
                                            "outcome": "not_sent", "retryable": True, "retry_after": .01})
                else:
                    payload = {"success": True}
                    if (family, args["verb"]) == ("beacon", "map.refresh"):
                        state["launches"] += 1
                        payload["job_id"] = "carto-refresh-folder-abc12345"
                    elif (family, args["verb"]) == ("node", "read"):
                        payload["note"] = "working"
                    value = {"content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": payload}
            self.answer(200, {"jsonrpc": "2.0", "id": request["id"], "result": value}, session=method == "initialize")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/mcp", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("kind", ["http", "sdk", "fastmcp"])
@pytest.mark.parametrize("surface", ["socket", "map"])
def test_private_peer_observer_unknown_or_jobid_then_unbounded_recovery(monkeypatch, kind, surface, record_property):
    monkeypatch.setattr(oc_view, "_token", lambda: "u05-private-not-a-credential")
    factory = oc_common.WorkflowyHTTP if kind == "http" else lambda: oc_view.Workflowy(lightweight=kind == "sdk")
    with private_peer(surface) as (url, state):
        monkeypatch.setattr(oc_view, "_mcp_url", lambda: url)
        monkeypatch.setattr(oc_common, "_mcp_url", lambda: url)
        # Real initial session and successful reply before the replay outage.
        async def ordinary():
            async with factory() as wf:
                return json.loads(await wf.call("system", "ping"))
        assert asyncio.run(ordinary())["success"]
        started = time.monotonic()
        if surface == "socket":
            def read():
                async def one():
                    async with factory() as wf:
                        return await wf.read_note_text("[ap:PRIVATE]")
                return asyncio.run(one())
            lines = []
            assert W.watch("[ap:PRIVATE]", .35, read=read, holders=lambda: [], out=lines.append) == 5
            assert "UNKNOWN" in "\n".join(lines) and "done ·" not in "\n".join(lines)
        else:
            monkeypatch.setattr(M, "Workflowy", factory)
            args = argparse.Namespace(node="private-root", mode="file", repo_path=None, no_probe=True,
                                      expect_symbol="private-sentinel", timeout=.35, poll=0, dry_run=False)
            assert asyncio.run(M.main(args)) == M.EXIT_TIMEOUT
            assert state["launches"] == 1
        elapsed = time.monotonic() - started
        assert .30 <= elapsed < 2.5  # finite SDK/HTTP cleanup may overrun, no recovery loop may persist
        assert state["faulted"] and state["refusals"] >= 1  # actual nested _reopen -> initialize refusal
        late_initializes = [t for t, request in state["requests"]
                            if request["method"] == "initialize" and t > started + .45]
        assert not late_initializes, "a nested retry began another initialize after the observer cap"
        assert I.current_observation_budget() is None
        assert asyncio.run(ordinary())["success"]  # separate unbounded recovery survives the remaining outage
        assert state["deletes"] >= 2
        record_property("proof_kind", "faithful replay neighbour; real WSL " + kind + " adapter")
        record_property("observer_elapsed_s", elapsed)
        record_property("initialize_refusals", state["refusals"])
        record_property("map_launches", state["launches"])
        record_property("post_cap_initializes", len(late_initializes))
