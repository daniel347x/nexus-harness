"""Faithful replay neighbours: unchanged WSL adapters against a private MCP peer.

Portable tests use synthetic drain advice/503 refusal. Native callers reuse the
delegating recorder against their private Windows peer. The explicit H4 cell
uses the installed OpenCode executor with the existing scripted model/MCP peer;
none is signed-in native Claude or a provider inference turn.
"""
import argparse
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from types import SimpleNamespace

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
#   comment=Records delegated adapter attempts structured RPC envelopes and transport classifications under one inherited cap or an explicitly unbounded original call; native callers retain independent sessions and accepted work without replacing replies or framing.,
# ]
async def observe_recovery(factory, handle, cap, *, client=None, initialize=False):
    """Observe actual adapter owners; cap None leaves the original call unbounded.

    A supplied client is already open on the old native generation. Otherwise
    the actual context manager owns initialization and session cleanup. This
    helper records facts only, including structured errors through task wrappers;
    the existing observer signal remains unchanged. It cannot reconstruct errors
    omitted from an earlier native run.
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
                row.update(error_type=type(error).__name__, error=str(error),
                           transport_loss=I.transport_loss(error), not_sent=I.not_sent(error),
                           rpc_errors=[{'type': type(leaf).__module__ + '.' + type(leaf).__name__,
                                        'error': I.as_dict(getattr(leaf, 'error', None))}
                                       for leaf in I._leaves(error)
                                       if I.as_dict(getattr(leaf, 'error', None))])
                raise
            finally:
                row['completed'] = time.monotonic()

        setattr(wf, name, delegated)
    started = time.monotonic()
    budget = I.ObservationBudget(started + cap) if cap is not None else None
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
    return {'cap_s': cap, 'started': started, 'deadline': budget.deadline if budget else None,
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
    """Require original work/successor facts; a late session rejection permits no late reopen."""
    socket = record['socket']
    assert socket['exit'] == 5 and 'UNKNOWN' in '\n'.join(socket['lines'])
    assert 'call `' in '\n'.join(socket['lines']) and socket['context_restored']
    assert record['accepted_work_still_held']
    assert all(record['drain_cleanup'].values())
    lifetimes = record['client_lifetimes']
    assert set(lifetimes['drain'].values()).isdisjoint(lifetimes['outage'].values())
    assert I.tool_error(record['typed_drain_reply']).get('code') == 'restarting'
    for phase in ('drain', 'outage'):
        for kind, row in record[phase].items():
            assert row['outcome'] == 'observer-expired', (phase, kind, row)
            assert row['context_restored'] and row['elapsed_s'] >= row['cap_s']
            assert row['attempts'] and all(item['deadline'] == row['deadline'] for item in row['attempts'])
            # Finite in-flight setup can finish after cap; no NEW attempt may start.
            assert all(item['started'] < row['deadline'] for item in row['attempts'])
            if phase == 'drain':
                assert any(I.tool_error(item.get('reply')).get('code') == 'restarting'
                           or item.get('transport_loss') or item.get('not_sent')
                           for item in row['attempts'])
            else:
                opens = [item for item in row['attempts'] if item['owner'] == '_open_once']
                if not opens and kind == 'sdk-reopen':
                    # The stale-session reply itself can consume the cap. An
                    # ensuing reopen would then violate the observer contract.
                    assert len(row['attempts']) == 1
                    rejected = row['attempts'][0]
                    assert rejected['owner'] == '_send_tool' and rejected.get('not_sent')
                    assert rejected['completed'] >= row['deadline']
                    assert rejected.get('rpc_errors') == [{'type': 'mcp.shared.exceptions.MCPError',
                        'error': {'code': -32600, 'message': 'Session not found'}}]
                else:
                    assert opens and any(item.get('error_type') or item['completed'] >= row['deadline']
                                         for item in opens), (kind, row)
                if kind.endswith('-reopen') and opens:
                    assert any(item['owner'] == '_reopen' for item in row['attempts'])
    assert record['unbounded']['context_unbounded']
    assert record['unbounded']['answer'] and record['unbounded']['completed_after_expiry']
    assert record['unbounded']['completed'] > max(row['deadline'] for row in record['drain'].values())
    assert record['unbounded']['answer'] == record['unbounded']['expected_answer']
    ordinary = record['unbounded']
    assert ordinary['identity']['pid'] == record['old_identity']['pid']
    assert ordinary['identity']['daemon']['instance_id'] == record['old_identity']['instance_id']
    assert record['successor']['pid'] != record['old_identity']['pid']
    assert record['successor']['daemon']['instance_id'] != record['old_identity']['instance_id']
    assert record['successor']['daemon']['commit'] == record['old_identity']['daemon']['commit']
    observation = ordinary['observation']
    assert observation['cap_s'] is observation['deadline'] is None
    assert observation['context_restored'] and observation['outcome'] == 'returned'
    assert observation['value'] == ordinary['answer']
    sends = [row for row in observation['attempts'] if row['owner'] == '_send_tool']
    assert len(sends) == 1 and not I.tool_error(sends[0]['reply'])
    assert I.result_text(sends[0]['reply']) == ordinary['expected_answer']
    assert all(row['deadline'] is None for row in observation['attempts'])
    assert ordinary['context_closed']
    original = record['original_read_witness']
    assert original['pid'] == record['old_identity']['pid']
    assert original['entered_qpc'] < record['old_drain_qpc'] < original['released_qpc']
    assert original['lifecycle_entered']['phase'] == 'running'
    assert original['lifecycle_released']['phase'] == 'draining'
    assert original['lifecycle_released']['active_work'] > 0
    witness = record['outage_witness']
    assert witness.get('connection_refused') or witness.get('connection_timed_out')
    assert record['finalization_witness']
    return record


@pytest.mark.parametrize('framing', ['connect-error', 'late-framing', 'late-session-rejection'])
def test_native_detector_keeps_timeout_and_finite_framing_distinct(framing):
    """Synthetic detector construction; actual native outcomes remain separate."""
    from copy import deepcopy
    deadline = 10.45
    opened = {'owner': '_open_once', 'started': 10.01, 'completed': 11.0, 'deadline': deadline}
    if framing == 'connect-error':
        opened['error_type'] = 'ConnectError'
    row = {'outcome': 'observer-expired', 'context_restored': True, 'elapsed_s': 1.0,
           'cap_s': .45, 'deadline': deadline, 'attempts': [opened]}
    drain = deepcopy(row)
    drain['attempts'] = [{'owner': '_send_tool', 'started': 10.02, 'deadline': deadline,
                         'reply': I.error_result({'code': 'restarting'})}]
    identity = {'pid': 1, 'daemon': {'instance_id': 'old', 'commit': 'product'}}
    original = 'original note'
    observation = {'cap_s': None, 'deadline': None, 'context_restored': True,
                   'outcome': 'returned', 'value': original, 'attempts': [
                       {'owner': '_send_tool', 'deadline': None,
                        'reply': {'content': [{'type': 'text', 'text': original}]}}]}
    record = {'socket': {'exit': 5, 'lines': ['UNKNOWN; call `rearm`'], 'context_restored': True},
              'accepted_work_still_held': True, 'drain': {'http': drain, 'sdk': deepcopy(drain)},
              'outage': {kind: deepcopy(row) for kind in ('http-initialize', 'sdk-initialize', 'http-reopen', 'sdk-reopen')},
              'unbounded': {'context_unbounded': True, 'answer': original, 'expected_answer': original,
                            'completed_after_expiry': True, 'completed': 12.0, 'identity': identity,
                            'context_closed': True, 'observation': observation},
              'old_identity': {'pid': 1, 'instance_id': 'old', 'daemon': identity['daemon']},
              'successor': {'pid': 2, 'daemon': {'instance_id': 'successor', 'commit': 'product'}},
              'old_drain_qpc': 2.0, 'original_read_witness': {'pid': 1, 'entered_qpc': 1.0, 'released_qpc': 3.0,
                  'lifecycle_entered': {'phase': 'running'}, 'lifecycle_released': {'phase': 'draining', 'active_work': 2}},
              'outage_witness': {'connection_timed_out': True},
              'finalization_witness': 'Synthetic atexit path, not an OS-exit witness',
              'drain_cleanup': {'http_closed': True, 'sdk_closed': True},
              'client_lifetimes': {'drain': {'http': 1, 'sdk': 2}, 'outage': {'http': 3, 'sdk': 4}},
              'typed_drain_reply': I.error_result({'code': 'restarting'})}
    for kind in ('http-reopen', 'sdk-reopen'):
        record['outage'][kind]['attempts'].append({'owner': '_reopen', 'started': 10.0, 'deadline': deadline})
    if framing == 'late-session-rejection':
        record['outage']['sdk-reopen']['attempts'] = [{
            'owner': '_send_tool', 'started': 10.0, 'completed': 11.0, 'deadline': deadline,
            'not_sent': True, 'rpc_errors': [{'type': 'mcp.shared.exceptions.MCPError',
                'error': {'code': -32600, 'message': 'Session not found'}}]}]
    verify_native_observers(record)
    if framing == 'late-session-rejection':
        for change in ('late-reopen', 'application-code', 'early-rejection'):
            broken = deepcopy(record)
            rejected = broken['outage']['sdk-reopen']['attempts'][0]
            if change == 'late-reopen':
                broken['outage']['sdk-reopen']['attempts'].append({'owner': '_reopen', 'started': 11.0, 'deadline': deadline})
            elif change == 'application-code':
                rejected['rpc_errors'][0]['error']['code'] = -32602
            else:
                rejected['completed'] = 10.1
            with pytest.raises(AssertionError):
                verify_native_observers(broken)
    broken = deepcopy(record)
    broken['outage']['http-initialize']['attempts'][0].pop('error_type', None)
    broken['outage']['http-initialize']['attempts'][0]['completed'] = 10.1
    with pytest.raises(AssertionError):
        verify_native_observers(broken)
    broken = deepcopy(record)
    broken['drain_cleanup']['http_closed'] = False
    with pytest.raises(AssertionError):
        verify_native_observers(broken)
    broken = deepcopy(record)
    broken['client_lifetimes']['outage']['http'] = broken['client_lifetimes']['drain']['http']
    with pytest.raises(AssertionError):
        verify_native_observers(broken)
    broken = deepcopy(record)
    broken['unbounded']['completed'] = 10.0
    with pytest.raises(AssertionError):
        verify_native_observers(broken)
    for mutate in ('answer', 'resend', 'deadline', 'origin', 'admission', 'release', 'successor'):
        broken = deepcopy(record)
        if mutate == 'answer':
            broken['unbounded']['observation']['value'] = 'replacement answer'
        elif mutate == 'resend':
            broken['unbounded']['observation']['attempts'] *= 2
        elif mutate == 'deadline':
            broken['unbounded']['observation']['deadline'] = 11.0
        elif mutate == 'origin':
            broken['unbounded']['identity'] = deepcopy(broken['successor'])
        elif mutate == 'admission':
            broken['original_read_witness']['entered_qpc'] = 2.5
        elif mutate == 'release':
            broken['original_read_witness']['released_qpc'] = 1.5
        else:
            broken['successor']['daemon']['commit'] = 'wrong product'
        with pytest.raises(AssertionError):
            verify_native_observers(broken)


def test_unbounded_recorder_returns_the_complete_original_answer(monkeypatch):
    """Actual private adapter framing with cap None; not a native acceptance claim."""
    monkeypatch.setattr(oc_view, '_token', lambda: 'private-fixture')
    with private_peer('ordinary') as (url, state):
        monkeypatch.setattr(oc_common, '_mcp_url', lambda: url)
        async def run():
            async with oc_common.WorkflowyHTTP() as peer:
                row = await observe_recovery(None, 'private-root', None, client=peer)
            assert peer._http.sock is None
            return row
        row = asyncio.run(run())
        assert row['value'] == json.dumps({'success': True, 'note': 'working'})
        assert row['deadline'] is row['cap_s'] is None and row['context_restored']
        assert len(row['attempts']) == 1 and row['attempts'][0]['deadline'] is None
        assert state['launches'] == 0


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


def test_broken_pipe_expiry_closes_its_context_before_a_fresh_observer(monkeypatch):
    """Actual HTTP state with one injected send failure; not a native before-proof."""
    monkeypatch.setattr(oc_view, '_token', lambda: 'private-fixture')
    with private_peer('socket') as (url, state):
        monkeypatch.setattr(oc_common, '_mcp_url', lambda: url)
        async def run():
            async with oc_common.WorkflowyHTTP() as peer:
                original = peer._http.send
                def fail(data):
                    raise BrokenPipeError(32, 'controlled private send failure')
                peer._http.send = fail
                try:
                    row = await observe_recovery(None, 'private-root', .05, client=peer)
                finally:
                    peer._http.send = original
                assert row['outcome'] == 'observer-expired' and row['context_restored']
                assert row['attempts'][0]['transport_loss']
                assert peer._http._HTTPConnection__state == 'Request-sent'
            assert peer._http.sock is None
            assert I.current_observation_budget() is None
            async with oc_common.WorkflowyHTTP() as fresh:
                assert json.loads(await fresh.call('system', 'ping'))['success']
            assert I.current_observation_budget() is None
        asyncio.run(run())
        assert sum(request['method'] == 'tools/call' for _, request in state['requests']) == 1


@contextmanager
def private_peer(surface):
    state = {"refuse_until": 0, "faulted": False, "requests": [], "initializes": 0, "refusals": 0,
             "deletes": 0, "launches": 0, "initialize_gate": None, "reply_gate": None}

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
                if state["initializes"] > 1 and state["initialize_gate"] is not None:
                    assert state["initialize_gate"].wait(2), "private initialize was not released"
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
                if surface == 'stale' and not state['faulted'] and (family, args['verb']) == ('node', 'read'):
                    state['faulted'] = True
                    self.answer(404, {'jsonrpc': '2.0', 'id': None,
                                      'error': {'code': -32600, 'message': 'Session not found'}})
                    return
                if state['reply_gate'] is not None and (family, args['verb']) == ('node', 'read'):
                    assert state['reply_gate'].wait(2), "private read response was not released"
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


@pytest.mark.parametrize('kind', ['http', 'sdk', 'fastmcp'])
@pytest.mark.parametrize('seam', ['stale-reopen', 'inflight-read'])
def test_actual_adapter_stale_reopen_and_inflight_framing_keep_observer_only_cap(monkeypatch, kind, seam, record_property):
    """Portable finite HTTP framing, not a Windows restart or a latency claim."""
    monkeypatch.setattr(oc_view, '_token', lambda: 'private-fixture-not-a-credential')
    # Accelerate only the provider's recovery sleep, not the SDK or HTTP framing.
    async def recovery_sleep(delay):
        await asyncio.sleep(0)
    monkeypatch.setattr(I, 'asyncio', SimpleNamespace(sleep=recovery_sleep))
    factory = oc_common.WorkflowyHTTP if kind == 'http' else lambda: oc_view.Workflowy(lightweight=kind == 'sdk')
    expected = json.dumps({'success': True, 'note': 'working'})  # the peer's complete original answer
    with private_peer('stale' if seam == 'stale-reopen' else 'slow-read') as (url, state):
        monkeypatch.setattr(oc_view, '_mcp_url', lambda: url)
        monkeypatch.setattr(oc_common, '_mcp_url', lambda: url)

        async def run():
            async with factory() as wf:
                gate = threading.Event()
                state['initialize_gate' if seam == 'stale-reopen' else 'reply_gate'] = gate
                release = threading.Timer(.6, gate.set)
                release.start()
                try:
                    row = await observe_recovery(None, 'private-root', .25, client=wf)
                finally:
                    gate.set()
                    release.cancel()
                    release.join(timeout=2)
            assert I.current_observation_budget() is None
            # A separate ordinary context remains unbounded and gets real peer data.
            async with factory() as ordinary:
                assert await ordinary.read_note_text('private-root') == expected
            return row

        row = asyncio.run(run())
        assert row['context_restored'] and row['elapsed_s'] >= row['cap_s']
        sends = [item for item in row['attempts'] if item['owner'] == '_send_tool']
        assert len(sends) == 1 and sends[0]['started'] < row['deadline']
        if seam == 'stale-reopen':
            assert row['outcome'] == 'observer-expired' and sends[0]['not_sent']
            opens = [item for item in row['attempts'] if item['owner'] == '_open_once']
            assert len(opens) == 1 and opens[0]['started'] < row['deadline'] <= opens[0]['completed']
            if kind != 'http':
                assert sends[0]['rpc_errors'] == [{'type': 'mcp.shared.exceptions.MCPError',
                                                  'error': {'code': -32600, 'message': 'Session not found'}}]
            assert state['faulted']
        else:
            assert row['outcome'] == 'returned' and row['value'] == expected
            assert sends[0]['completed'] >= row['deadline'] and 'error_type' not in sends[0]
        assert all(item['deadline'] == row['deadline'] for item in row['attempts'])
        assert sum(request['method'] == 'tools/call' for _, request in state['requests']) == 2
        record_property('portable_observation', json.dumps(row))
        record_property('proof_limit', 'Private portable peer; accelerated provider sleep; no native or performance acceptance.')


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


# @beacon[
#   id=observer-budget-real@same-folder-delivery,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Uses the installed isolated OpenCode binary and registered unchanged plugin with the existing scripted MCP/model peer; requires the real same-folder bodyless connect full five-second settle and nonempty catalog on exactly one original session/prompt.,
# ]
def test_same_folder_reconnect_has_catalog_on_its_only_original_delivery(monkeypatch):
    """Actual binary/executor and plugin, scripted peers, one folder/session/prompt."""
    import inspect
    import os
    from pathlib import Path
    import shutil
    import signal
    import subprocess
    import sys
    import urllib.parse
    import test_oc_quick_reconnect_real as H

    base = os.environ.get('C119_H4_ROOT')
    if not base:
        pytest.skip('explicit private H4 evidence root required')
    root = Path(base)
    assert root.is_relative_to(Path('/mnt/c/tmp/daemon-fixes/C119-integrated-qualification'))
    root.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    home, project = root / 'home', root / 'one-folder'
    home.mkdir()
    project.mkdir()
    binary = Path(os.environ.get('OC_OPENCODE_BINARY', H.BINARY_DEFAULT))
    mode = os.environ.get('C119_H4_MODE', 'production')
    assert mode in ('production', 'omit-settle')
    excluded = (4096, 4097, 8765, 8766, 9911)
    serve_port = H.free_port(excluded)
    peer_port = H.free_port((*excluded, serve_port))
    model_port = H.free_port((*excluded, serve_port, peer_port))
    url = f'http://127.0.0.1:{serve_port}'
    xdg = {key: str(home / key) for key in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME')}
    for key, value in {'HOME': str(home), **xdg, 'OPENCODE_BASE': url,
                       'OPENCODE_PASSWORD': 'c119-private-not-a-credential'}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv('OPENCODE_SERVER_PASSWORD', raising=False)
    import oc_client
    import oc_seat
    monkeypatch.setattr(oc_client, 'OPENCODE_BASE', url)
    monkeypatch.setattr(oc_client, '_auth', None)
    monkeypatch.setattr(oc_seat, 'QUICK_DIR', str(project))
    ledger = []
    request = oc_client.oc_request

    def observed_request(method, path, body=None, timeout=60):
        row = {'method': method, 'path': path, 'body': body, 'started': time.monotonic()}
        ledger.append(row)
        code, value = request(method, path, body, timeout)
        row.update(code=code, completed=time.monotonic())
        if method == 'GET' and path.startswith('/api/mcp?'):
            row['state'] = H._wf_status(value)
        return code, value

    monkeypatch.setattr(oc_client, 'oc_request', observed_request)
    monkeypatch.setattr(oc_seat, 'oc_request', observed_request)
    config_dir = Path(xdg['XDG_CONFIG_HOME']) / 'opencode'
    (config_dir / 'plugins').mkdir(parents=True)
    plugin = Path(__file__).resolve().parents[1] / 'plugins/mcp-fetch-timeout.ts'
    installed_plugin = config_dir / 'plugins' / plugin.name
    shutil.copy2(plugin, installed_plugin)
    config = {'mcp': {'timeout': {'startup': 30000, 'catalog': 3600000, 'execution': 3600000},
              'servers': {'workflowy': {'type': 'remote', 'codemode': False, 'oauth': False,
                  'protocol': 'legacy', 'url': f'http://127.0.0.1:{peer_port}/mcp'}}},
              'providers': {'fake': {'package': '@opencode/ai/providers/openai-compatible', 'name': 'Fake',
                  'settings': {'baseURL': f'http://127.0.0.1:{model_port}/v1', 'apiKey': 'c119-inert-token'},
                  'models': {'fake-model': {'limit': {'context': 200000, 'output': 16000}}}}},
              'plugins': []}
    (config_dir / 'opencode.json').write_text(json.dumps(config, indent=2))
    env = {key: value for key, value in os.environ.items()
           if not key.endswith('_API_KEY') and key.lower() not in ('http_proxy', 'https_proxy', 'all_proxy')}
    log = H.EventLog(root / 'events.jsonl')

    class CapablePeer(H.MCPPeer):
        def _send(self, code, body, session=None):
            result = body.get('result') if isinstance(body, dict) else None
            if isinstance(result, dict) and 'protocolVersion' in result:
                result['_meta'] = {I.META_KEY: {'protocol': 1}}
            return super()._send(code, body, session)

    receipt = {'mode': mode, 'ledger': ledger, 'folder': str(project),
               'runtime': {'executable': sys.executable, 'version': sys.version},
               'binary': {'path': str(binary), 'sha256': H.sha256_file(binary)},
               'source': {name: H.sha256_file(Path(__file__).with_name(name)) for name in
                          ('oc_client.py', 'oc_seat.py', 'oc_pack.py', 'test_oc_quick_reconnect_real.py', Path(__file__).name)},
               'plugin_sha256': H.sha256_file(plugin), 'plugin_copy_sha256': H.sha256_file(installed_plugin),
               'real': 'Installed OpenCode serve, own MCP client, registered plugin, wait helper, send and executor',
               'scripted': 'Existing local model and MCP peer; no provider inference, native Claude or live daemon',
               'paid_provider_turns': 0, 'host_restarts': 0, 'extra_catalog_prompts': 0}
    proc, pidfd, servers = None, None, []
    out = (root / 'serve.log').open('w')
    try:
        proc = subprocess.Popen([str(binary), 'serve', '--hostname', '127.0.0.1', '--port', str(serve_port),
                                  '--print-logs', '--log-level', 'info'], cwd=root, env=env,
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
        birth = Path(f'/proc/{proc.pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
        pidfd = os.pidfd_open(proc.pid)
        receipt['process'] = {'pid': proc.pid, 'start_ticks': birth}
        receipt['info'] = H.wait_until(oc_client.oc_info, lambda value: bool(value.get('version')), what='private info')
        query = urllib.parse.urlencode({'location[directory]': str(project)})
        list_path = '/api/mcp?' + query

        def status():
            code, value = observed_request('GET', list_path)
            assert code == 200
            return H._wf_status(value)

        assert H.wait_until(status, lambda value: value == 'failed', what='same folder failed') == 'failed'
        code, session = oc_client.oc_create_session(title='C119 one original delivery', model=H.MODEL,
                                                   directory=str(project), permissions=H.ALLOW)
        assert code == 200
        sid = session['id']
        receipt['session'] = sid
        servers.append(H._serve(H.FakeModel, model_port, log))
        servers.append(H._serve(CapablePeer, peer_port, log))
        assert status() == 'failed'
        wait = oc_seat.wait_quick_mcp
        source = inspect.getsource(wait)
        (root / 'wait-original.py').write_text(source)
        if mode == 'omit-settle':
            omitted = source.replace('time.sleep(pause)', 'time.sleep(0)')
            assert omitted != source
            (root / 'wait-omitted.py').write_text(omitted)
            namespace = dict(vars(oc_seat))
            exec(compile(omitted, '<C119 copied five-second settle omission>', 'exec'), namespace)
            wait = namespace['wait_quick_mcp']
        t0 = time.monotonic()
        wait(max_s=40)
        receipt['wait_elapsed_s'] = time.monotonic() - t0
        posts = [row for row in ledger if row['method'] == 'POST' and '/mcp/workflowy/connect?' in row['path']]
        assert len(posts) == 1 and posts[0]['code'] == 204 and posts[0]['body'] is None
        assert urllib.parse.parse_qs(urllib.parse.urlsplit(posts[0]['path']).query)['location[directory]'] == [str(project)]
        connected = [row for row in ledger if row.get('state') == 'connected' and row['started'] >= posts[0]['completed']]
        assert len(connected) >= 2
        receipt['settle_s'] = connected[-1]['started'] - connected[0]['completed']
        assert receipt['settle_s'] >= 5.0, 'Full existing five-second settle was omitted'
        assert receipt['wait_elapsed_s'] <= 40
        prompt = (oc_seat.quick_prompt(sid=sid, socket='[ap:H4PROOF]', program=None, helper=False, map_handles=[])
                  + '\n\nH4_PROMPT C119 one original delivery, private scripted peer only.')
        mid = oc_seat.send(sid, prompt)
        receipt['message'] = mid
        oc_client.oc_wait(sid, timeout=60)
        messages = oc_client.oc_messages(sid)
        (root / 'messages.json').write_text(json.dumps(messages, indent=2))
        users = [row for row in messages if oc_client.msg_type(row) == 'user']
        assert len(users) == 1 and oc_client.msg_text(users[0]) == prompt
        calls = [row for row in log.snapshot() if row['kind'] == 'mcp_tool_call']
        requests = [row for row in log.snapshot() if row['kind'] == 'model_request']
        assert len(calls) == 1 and calls[0]['name'] == 'node'
        assert requests and all(row['catalog_has_workflowy'] for row in requests)
        carrier = calls[0]['arguments']['params']['_nexus']
        assert carrier['protocol'] == 1 and carrier['intent'] == 'invoke'
        assert carrier['invocation_id'].startswith('nxi1-')
        tools = [tool for row in messages if oc_client.msg_type(row) == 'assistant' for tool in oc_client.msg_tools(row)]
        assert len(tools) == 1 and tools[0]['name'] == H.TOOL and tools[0]['status'] == 'completed'
        assert proc.poll() is None
        receipt.update(outcome='pass', user_messages=1, tool_calls=calls, model_requests=requests, tool_parts=tools)
    finally:
        for server in servers:
            H._stop_server(server)
        if proc is not None and proc.poll() is None:
            current = Path(f'/proc/{proc.pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
            assert current == birth, 'Owned OpenCode birth changed; no signal sent'
            receipt['process']['image_before_stop'] = str(Path(f'/proc/{proc.pid}/exe').resolve())
            signal.pidfd_send_signal(pidfd, signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                proc.wait(timeout=5)
                receipt['forced_test_cleanup'] = True
        if pidfd is not None:
            os.close(pidfd)
        out.close()
        log.close()
        receipt.setdefault('outcome', 'fail')
        receipt['duration_s'] = time.monotonic() - started
        receipt['process_exit'] = proc.returncode if proc else None
        receipt['source_unchanged'] = all(H.sha256_file(Path(__file__).with_name(name)) == digest
                                          for name, digest in receipt['source'].items())
        (root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
