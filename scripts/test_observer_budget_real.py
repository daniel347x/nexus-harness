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


# @beacon[
#   id=observer-budget-real@native-observation,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Records delegated real adapter initialize reopen and send attempts under one inherited observer cap without changing transport replies or framing; native callers supply their private endpoint and independent accepted work.,
# ]
async def observe_recovery(factory, handle, cap, *, client=None, initialize=False):
    """Observe actual adapter owners; no outer timeout or replacement response.

    A supplied client is already open on the old native generation. Otherwise
    the actual context manager owns initialization and session cleanup. This
    helper records facts only; the existing observer signal remains unchanged.
    """
    wf = client or factory()
    rows, originals = [], {}
    for name in ('_open_once', '_reopen', '_send_tool'):
        original = getattr(wf, name)
        originals[name] = original

        async def delegated(*args, _name=name, _original=original, **kwargs):
            budget = I.current_observation_budget()
            row = {'owner': _name, 'started': time.monotonic(),
                   'deadline': budget.deadline if budget else None}
            if _name == '_send_tool':
                row.update(family=args[0], arguments=args[1])
            rows.append(row)
            try:
                value = await _original(*args, **kwargs)
                if _name == '_send_tool':
                    row['reply'] = I.as_dict(value)
                return value
            except BaseException as error:
                row.update(error_type=type(error).__name__, error=str(error))
                raise
            finally:
                row['completed'] = time.monotonic()

        setattr(wf, name, delegated)
    started = time.monotonic()
    budget = I.ObservationBudget(started + cap)
    prior = I.current_observation_budget()
    outcome, value = None, None
    try:
        with I.observer_recovery_budget(budget):
            # Nest deliberately under the same absolute deadline, not cap + cap.
            with I.observer_recovery_budget(I.current_observation_budget()):
                if client is None:
                    async with wf:
                        value = await wf.read_note_text(handle)
                elif initialize:
                    await I.connect_with_retry(wf._open_once)
                else:
                    value = await wf.read_note_text(handle)
        outcome = 'returned'
    except I.ObservationBudgetExpired:
        outcome = 'observer-expired'
    finally:
        for name, original in originals.items():
            setattr(wf, name, original)
    return {'cap_s': cap, 'started': started, 'deadline': budget.deadline,
            'elapsed_s': time.monotonic() - started, 'outcome': outcome,
            'value': value, 'attempts': rows,
            'context_restored': I.current_observation_budget() is prior}


def socket_observation(handle, cap):
    """The real watch/read_socket consumer; holders are explicitly inert here."""
    lines = []
    started = time.monotonic()
    prior = I.current_observation_budget()
    code = W.watch(handle, cap, read=lambda: W.read_socket(handle), holders=lambda: [], out=lines.append)
    return {'exit': code, 'lines': lines, 'elapsed_s': time.monotonic() - started,
            'context_restored': I.current_observation_budget() is prior,
            'holders': 'Inert empty fixture, not a native host observation'}


def verify_native_observers(record):
    """Require real refusals/reopens and UNKNOWN separately from work/exit proof."""
    socket = record['socket']
    assert socket['exit'] == 5 and 'UNKNOWN' in '\n'.join(socket['lines'])
    assert 'call `' in '\n'.join(socket['lines']) and socket['context_restored']
    assert record['accepted_work_still_held']
    for phase in ('drain', 'outage'):
        for kind, row in record[phase].items():
            assert row['outcome'] == 'observer-expired', (phase, kind, row)
            assert row['context_restored'] and row['elapsed_s'] >= row['cap_s']
            assert row['attempts'] and all(item['deadline'] == row['deadline'] for item in row['attempts'])
            # Finite in-flight setup can finish after cap; no NEW attempt may start.
            assert all(item['started'] < row['deadline'] for item in row['attempts'])
            if phase == 'drain':
                assert any(I.tool_error(item.get('reply')).get('code') == 'restarting'
                           for item in row['attempts'])
            else:
                assert any(item['owner'] == '_open_once' and item.get('error_type')
                           for item in row['attempts']), (kind, row)
                if kind.endswith('-reopen'):
                    assert any(item['owner'] == '_reopen' for item in row['attempts'])
    assert record['unbounded']['context_unbounded']
    assert record['unbounded']['answer'] and record['unbounded']['completed_after_expiry']
    assert record['unbounded']['answer'] == record['unbounded']['expected_answer']
    assert record['unbounded']['identity']['pid'] == record['successor']['pid']
    assert record['unbounded']['identity']['daemon']['instance_id'] == record['successor']['daemon']['instance_id']
    assert record['outage_witness']['connection_refused']
    return record


@pytest.mark.parametrize('kind', ['http', 'sdk'])
def test_recorded_adapter_observation_expires_without_replacing_transport(monkeypatch, kind):
    """Replay construction for the native recorder, not native drain evidence."""
    monkeypatch.setattr(oc_view, '_token', lambda: 'private-fixture')
    factory = oc_common.WorkflowyHTTP if kind == 'http' else lambda: oc_view.Workflowy(lightweight=True)
    with private_peer('socket') as (url, state):
        monkeypatch.setattr(oc_common, '_mcp_url', lambda: url)
        monkeypatch.setattr(oc_view, '_mcp_url', lambda: url)
        async def run():
            # This control targets an already-open session's recovery. Lazy SDK
            # import/setup can truthfully consume the entire short cap instead.
            async with factory() as peer:
                return await observe_recovery(None, 'private-root', .3, client=peer)
        row = asyncio.run(run())
        assert row['outcome'] == 'observer-expired' and row['context_restored']
        assert row['elapsed_s'] >= row['cap_s']
        assert all(item['deadline'] == row['deadline'] and item['started'] < row['deadline']
                   for item in row['attempts'])
        assert sum(item['owner'] == '_send_tool' for item in row['attempts']) == 1
        assert state['faulted'] and state['launches'] == 0
        assert I.current_observation_budget() is None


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
