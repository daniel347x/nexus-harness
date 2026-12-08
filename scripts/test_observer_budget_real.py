"""Faithful replay neighbours: unchanged WSL adapters against a private MCP peer.

Portable tests use synthetic drain advice/503 refusal. Native callers reuse the
delegating recorder against their private Windows peer. The explicit H4 cell
uses the installed OpenCode executor with the existing scripted model/MCP peer;
none is signed-in native Claude or a provider inference turn.
"""
import argparse
import asyncio
from contextvars import ContextVar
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


@pytest.fixture(autouse=True)
def _private_map_cache(monkeypatch):
    """Observer tests use their private peer, not the live daemon's disk snapshot."""
    monkeypatch.setattr(M, '_cache_records', lambda: [])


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


# @beacon[
#   id=observer-budget-real@semantic-map-observations,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Drives the map consumer and adapters against private folder Cartographer jobs with supplied or automatic-probe sentinels; preserves lost-answer recovery and active-list adoption while folder cases use one launch real status finalizers and cache publication without replacing job bodies.,
# ]
class SemanticMapObservations:
    """A recording and delivery-fault fixture, never a semantic launch substitute."""
    def __init__(self):
        self.case = ContextVar('semantic_map_case', default=None)
        self.rows, self.tasks = {}, {}

    def __enter__(self):
        from contextlib import ExitStack
        from unittest.mock import patch
        owner = self

        class Peer(oc_common.WorkflowyHTTP):
            def __init__(self):
                super().__init__()
                self.case = owner.case.get()

            async def _send_tool(self, family, arguments):
                row = owner.rows[self.case]
                budget = I.current_observation_budget()
                attempt = {'family': family, 'arguments': arguments, 'started': time.monotonic(),
                           'deadline': budget.deadline if budget else None}
                row['wire_attempts'].append(attempt)
                try:
                    reply = await super()._send_tool(family, arguments)
                    attempt['reply'] = I.as_dict(reply)
                    if (self.case == 'lost' and family == 'beacon' and arguments['verb'] == 'map.refresh'
                            and not row.get('discarded_answer')):
                        # Deliberate delivery loss AFTER actual adapter framing.
                        # This is not an unobserved TCP reset or an unparsed reply.
                        row['discarded_answer'] = I.as_dict(reply)
                        attempt['discarded_before_recovery_owner'] = True
                        raise ConnectionResetError('C143 deliberate launch-answer delivery loss after framing')
                    return reply
                except BaseException as error:
                    attempt.update(error_type=type(error).__name__, transport_loss=I.transport_loss(error))
                    raise
                finally:
                    attempt['completed'] = time.monotonic()

            async def call(self, family, verb, params=None, **kwargs):
                row = owner.rows[self.case]
                budget = I.current_observation_budget()
                item = {'family': family, 'verb': verb, 'params': params,
                        'deadline': budget.deadline if budget else None, 'started': time.monotonic()}
                row['calls'].append(item)
                try:
                    text = await super().call(family, verb, params, **kwargs)
                    item['reply'] = text
                    if (family, verb) == ('beacon', 'map.refresh'):
                        row['launches'] += 1
                        row['invocation_id'] = kwargs['invocation_id']
                        row['launch_reply'] = text
                        row['job_id'] = M._find_job_id(M._j(text))
                        if self.case == 'adopt':
                            row['unparsed_delivery'] = 'C143 deliberately unparsed launch delivery'
                            return row['unparsed_delivery']
                    if family == 'system' and verb == 'job.status' and params.get('job_id'):
                        if M._j(text).get('status') not in M.TERMINAL_OK | M.TERMINAL_BAD:
                            row['_ready'].set()
                    return text
                finally:
                    item['completed'] = time.monotonic()

        def output(*args, **kwargs):
            owner.rows[owner.case.get()]['lines'].append(' '.join(map(str, args)))

        self.patches = ExitStack()
        self.patches.enter_context(patch.object(M, 'Workflowy', Peer))
        self.patches.enter_context(patch.object(M, 'print', output, create=True))
        self.patches.enter_context(patch.object(M, 'SENTINEL_POLL_S', .1))
        # Deterministic probe name only: the real file write, refresh and cache
        # sentinel path remain unchanged, and the pre-launch resolve is testable.
        self.patches.enter_context(patch.object(M.secrets, 'token_hex', lambda count: 'c157c157'))
        return self

    def __exit__(self, *args):
        self.patches.close()

    async def run(self, case, handle, symbol, cap, *, mode='folder', no_probe=True, repo_path=None):
        token = self.case.set(case)
        row = self.rows[case]
        row.update(mode=mode, no_probe=no_probe, repo_path=repo_path)
        prior = I.current_observation_budget()
        started = time.monotonic()
        try:
            row['exit'] = await M.main(argparse.Namespace(node=handle, mode=mode, repo_path=repo_path,
                no_probe=no_probe, expect_symbol=symbol, timeout=cap, poll=.1, dry_run=False))
            row.update(context_restored=I.current_observation_budget() is prior,
                       elapsed_s=time.monotonic() - started, cap_s=cap)
            return row
        finally:
            self.case.reset(token)

    async def start(self, case, handle, symbol, cap=180, *, mode='folder', no_probe=True, repo_path=None):
        self.rows[case] = dict(handle=handle, symbol=symbol, launches=0, lines=[], calls=[],
                               wire_attempts=[], _ready=asyncio.Event())
        task = self.tasks[case] = asyncio.create_task(self.run(
            case, handle, symbol, cap, mode=mode, no_probe=no_probe, repo_path=repo_path))
        ready = asyncio.create_task(self.rows[case]['_ready'].wait())
        try:
            await asyncio.wait((ready, task), return_when=asyncio.FIRST_COMPLETED)
            assert ready.done(), ('real job did not remain active', case, task.result())
        finally:
            if not ready.done():
                ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)
        return self.rows[case]

    async def finish(self, case):
        await self.tasks[case]
        return {key: value for key, value in self.rows[case].items() if not key.startswith('_')}


def verify_semantic_map_observations(rows):
    """Verify folder recovery and probe jobs without conflating their observation stages."""
    if set(rows) == {'lost', 'adopt', 'failed'}:
        for case, row in rows.items():
            assert row['launches'] == 1 and row['job_id'] and row['context_restored']
            sends = [item for item in row['wire_attempts']
                     if item['family'] == 'beacon' and item['arguments']['verb'] == 'map.refresh']
            carriers = [item['arguments']['params']['_nexus'] for item in sends]
            assert all(item['invocation_id'] == row['invocation_id'] for item in carriers)
            assert all(item['deadline'] is None for item in sends)
            assert [item['intent'] for item in carriers] == (['invoke', 'recover'] if case == 'lost' else ['invoke'])
            text = '\n'.join(row['lines'])
            if case == 'lost':
                assert sends[0]['discarded_before_recovery_owner'] and sends[0]['transport_loss']
                assert M._find_job_id(row['discarded_answer']) == row['job_id']
                assert M._find_job_id(M._j(row['launch_reply'])) == row['job_id']
                meta = sends[-1]['reply']['_meta']['workflowy-nexus/invocation']
                assert meta['replayed'] and meta['retained']
            elif case == 'adopt':
                assert 'ADOPTED the active job ' + row['job_id'] in text
                listed = [M._j(item['reply']) for item in row['calls']
                          if item['verb'] == 'job.status' and not item['params'].get('job_id')]
                assert any(candidate.get('job_id') == row['job_id'] and candidate.get('root_uuid') == row['handle']
                           for reply in listed for key in ('detached_jobs', 'in_memory_jobs') for candidate in reply.get(key, []))
            if case != 'failed':
                assert row['exit'] == 0 and 'sentinel resolved yes' in text
                assert any(item['verb'] == 'resolve' and M._j(item.get('reply', '')).get('match_count', 0) >= 1
                           for item in row['calls'])
            else:
                assert row['exit'] == M.EXIT_FAILED and 'FAILED' in text and row['job_id'] in text
                assert any(item['verb'] == 'job.status' and M._j(item.get('reply', '')).get('status') == 'failed'
                           for item in row['calls'])
        return rows
    assert set(rows) in ({'folder', 'probe', 'folder-failed'}, {'folder'})
    for case, row in rows.items():
        assert row['launches'] == 1 and row['job_id'] and row['context_restored']
        assert row['mode'] == 'folder' and row['no_probe'] is (case != 'probe')
        sends = [item for item in row['wire_attempts']
                 if item['family'] == 'beacon' and item['arguments']['verb'] == 'map.refresh']
        assert len(sends) == 1
        carrier = sends[0]['arguments']['params']['_nexus']
        assert carrier['invocation_id'] == row['invocation_id'] and carrier['intent'] == 'invoke'
        assert sends[0]['deadline'] is None
        text = '\n'.join(row['lines'])
        if case == 'folder-failed':
            assert row['exit'] == M.EXIT_FAILED and 'FAILED' in text and row['job_id'] in text
            assert any(item['verb'] == 'job.status' and M._j(item.get('reply', '')).get('status') == 'failed'
                       for item in row['calls'])
            continue
        assert row['exit'] == 0 and 'sentinel resolved yes' in text
        assert any(item['verb'] == 'resolve' and M._j(item.get('reply', '')).get('match_count', 0) >= 1
                   for item in row['calls'])
        if case == 'probe':
            assert row['symbol'] == 'oc_map_refresh_probe_c157c157'
            assert 'probe written: zz_oc_map_refresh_probe.py · sentinel oc_map_refresh_probe_c157c157' in text
    return rows


# @beacon[
#   id=observer-budget-real@consumer-observations,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Drives unchanged consumers on private adapters with inert launches and independent caller budgets; finishes sentinel framing before arming known-job observation whose selected native cap includes unchanged CIM controller construction. Retains raw status replies and causal drain identity without cancelling framing or work.,
# ]
class NativeConsumerObservations:
    """Original consumer seams and raw wire evidence, not another recovery or job implementation."""
    def __init__(self, handle):
        self.handle = handle
        self.case = ContextVar('native_consumer_case', default='unselected')
        self.rows, self.tasks = {}, {}

    def __enter__(self):
        from contextlib import ExitStack
        from unittest.mock import patch
        owner = self

        class Peer(oc_common.WorkflowyHTTP):
            def __init__(self):
                super().__init__()
                self.case = owner.case.get()

            async def _send_tool(self, family, arguments):
                budget = I.current_observation_budget()
                attempt = {'family': family, 'arguments': arguments, 'started': time.monotonic(),
                           'deadline': budget.deadline if budget else None}
                owner.rows[self.case]['wire_attempts'].append(attempt)
                try:
                    reply = await super()._send_tool(family, arguments)
                    attempt['reply'] = I.as_dict(reply)
                    return reply
                except BaseException as error:
                    attempt.update(error_type=type(error).__name__, transport_loss=I.transport_loss(error))
                    raise
                finally:
                    attempt['completed'] = time.monotonic()

            async def call(self, family, verb, params=None, **kwargs):
                row = owner.rows[self.case]
                if (family, verb) == ('beacon', 'map.refresh'):
                    assert I.current_observation_budget() is None
                    row['launches'] += 1
                    row['invocation_id'] = kwargs['invocation_id']
                    reply = await self._rpc('tools/call', {'name': 'd2_observer_job', 'arguments': {
                        'mode': 'completed' if self.case == 'sentinel' else 'held'}})
                    text = I.result_text(reply)
                    row['launch_reply'] = text
                    row['job_id'] = json.loads(text)['job_id']
                    return text
                budget = I.current_observation_budget()
                attempt = {'family': family, 'verb': verb, 'params': params,
                           'started': time.monotonic(), 'deadline': budget.deadline if budget else None}
                row['attempts'].append(attempt)
                try:
                    text = await super().call(family, verb, params, **kwargs)
                    attempt['reply'] = text
                    if ((self.case == 'known-job' and verb == 'job.status')
                            or (self.case == 'sentinel' and verb == 'resolve')):
                        row['_ready'].set()
                    return text
                except I.ObservationBudgetExpired:
                    attempt['expired'] = True
                    raise
                finally:
                    attempt['completed'] = time.monotonic()

        def output(*args, **kwargs):
            owner.rows[owner.case.get()]['lines'].append(' '.join(str(arg) for arg in args))

        self.patches = ExitStack()
        self.patches.enter_context(patch.object(M, 'Workflowy', Peer))
        self.patches.enter_context(patch.object(M, 'print', output, create=True))
        # Test observation frequency only; the actual consumer still owns its one budget.
        self.patches.enter_context(patch.object(M, 'SENTINEL_POLL_S', .05))
        return self

    def __exit__(self, *args):
        self.patches.close()

    async def run_map(self, case, cap):
        token = self.case.set(case)
        row = self.rows.setdefault(case, {'launches': 0, 'lines': [], 'attempts': [], 'wire_attempts': [], '_ready': asyncio.Event()})
        started = time.monotonic()
        prior = I.current_observation_budget()
        try:
            row['exit'] = await M.main(argparse.Namespace(
                node=self.handle, mode='folder', repo_path=None, no_probe=True,
                expect_symbol='c137_private_absent_sentinel', timeout=cap, poll=.05, dry_run=False))
            row.update(elapsed_s=time.monotonic() - started, cap_s=cap,
                       context_restored=I.current_observation_budget() is prior)
            return row
        finally:
            self.case.reset(token)

    async def start(self, cap=3.0, known_cap=None):
        """Independent caller caps include their real preludes; no running budget is renewed."""
        for case in ('sentinel', 'known-job'):
            self.rows[case] = {'launches': 0, 'lines': [], 'attempts': [], 'wire_attempts': [], '_ready': asyncio.Event()}
            selected_cap = known_cap if case == 'known-job' and known_cap is not None else cap
            self.tasks[case] = asyncio.create_task(self.run_map(case, selected_cap))
            task = self.tasks[case]
            if case == 'sentinel':
                await task
                continue
            ready = asyncio.create_task(self.rows[case]['_ready'].wait())
            try:
                await asyncio.wait((ready, task), return_when=asyncio.FIRST_COMPLETED)
                assert ready.done(), (case, task.result())
            finally:
                if not ready.done():
                    ready.cancel()
                await asyncio.gather(ready, return_exceptions=True)

    async def finish(self):
        await asyncio.gather(*self.tasks.values())
        await self.run_map('pre-launch', .35)
        return {case: {key: value for key, value in row.items() if not key.startswith('_')}
                for case, row in self.rows.items()}

    def socket_cases(self):
        """Inert session listing and note prelude; real SDK metadata/recheck recovery."""
        import oc_seat
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        records = {}
        for case in ('metadata', 'recheck'):
            attempts, reads, lines = [], [], []
            prior = I.current_observation_budget()
            started = time.monotonic()
            budget = I.ObservationBudget(started + .35)

            class Peer(oc_view.Workflowy):
                def __init__(self, **kwargs):
                    super().__init__(lightweight=True)

                async def _send_tool(self, family, arguments):
                    current = I.current_observation_budget()
                    attempts.append({'family': family, 'arguments': arguments, 'started': time.monotonic(),
                                     'deadline': current.deadline if current else None})
                    return await super()._send_tool(family, arguments)

            def recheck(remaining):
                reads.append({'remaining': remaining, 'deadline': I.current_observation_budget().deadline})
                W.socket_created(self.handle)

            output = StringIO()
            with patch.object(oc_common, 'Workflowy', Peer), I.observer_recovery_budget(budget):
                if case == 'metadata':
                    with patch.object(oc_seat, '_socket_sessions', return_value=([], True, {}, 'Inert listing')):
                        with patch.object(oc_seat, '_socket_pick', return_value=None), redirect_stdout(output):
                            code = oc_seat.socket_wait(self.handle, .35)
                    lines = output.getvalue().splitlines()
                else:
                    code = W.watch(self.handle, .35, read=lambda: 'Inert working note prelude',
                                   holders=lambda: [], poll=.01, recheck=recheck, out=lines.append)
            records[case] = {'exit': code, 'lines': lines, 'attempts': attempts, 'rechecks': reads,
                             'deadline': budget.deadline, 'cap_s': .35, 'elapsed_s': time.monotonic() - started,
                             'context_restored': I.current_observation_budget() is prior}
        return records


def verify_native_consumer_extensions(record):
    """Require completed SDK recovery and raw known-job refusal for the exact actual drain ID."""
    complete = record['sdk_completion']
    row = complete['observation']
    assert row['outcome'] == 'returned' and row['context_restored']
    assert row['value'] == complete['expected_answer'] and complete['context_closed']
    assert complete['after_generation'] > complete['before_generation']
    assert complete['identity']['daemon']['instance_id'] == record['successor']['daemon']['instance_id']
    assert complete['identity']['pid'] == record['successor']['pid']
    assert any(item['owner'] == '_reopen' and 'error_type' not in item for item in row['attempts'])
    assert any(item['owner'] == '_open_once' and 'error_type' not in item for item in row['attempts'])
    sends = [item for item in row['attempts'] if item['owner'] == '_send_tool']
    assert len(sends) >= 2 and any(item.get('not_sent') or item.get('transport_loss') for item in sends[:-1])
    assert I.result_text(sends[-1]['reply']) == complete['expected_answer']
    keys = [item['arguments']['params']['_nexus']['invocation_id'] for item in sends]
    assert len(set(keys)) == 1
    assert all(item['deadline'] == row['deadline'] and item['started'] < row['deadline'] for item in row['attempts'])
    maps = record['maps']
    for case, data in maps.items():
        text = '\n'.join(data['lines'])
        assert data['context_restored'] and data['elapsed_s'] >= data['cap_s']
        assert data['launches'] == (0 if case == 'pre-launch' else 1)
        assert all(item['deadline'] and item['started'] < item['deadline'] for item in data['attempts'])
        if case == 'known-job':
            assert data['exit'] == M.EXIT_TIMEOUT and data['job_id'] in text
            assert 'still running detached' in text and 'do NOT re-fire' in text and 'FAILED' not in text
            assert any(json.loads(item.get('reply', '{}')).get('status') == 'running'
                       for item in data['attempts'] if item['verb'] == 'job.status')
            assert record['expected_restart_id']
            # A request can enter just before admission closes and return typed
            # refusal before the WSL file poll notices the cut. The daemon's
            # matching restart ID, not that later poll, is the causal witness.
            assert any(item['arguments']['verb'] == 'job.status'
                       and I.tool_error(item.get('reply')).get('code') == 'restarting'
                       and I.tool_error(item.get('reply')).get('outcome') == 'not_sent'
                       and I.tool_error(item.get('reply')).get('restart_id') == record['expected_restart_id']
                       for item in data['wire_attempts'])
            assert all(item['started'] < item['deadline'] for item in data['wire_attempts'])
        elif case == 'sentinel':
            assert data['exit'] == 0 and 'WARNING' in text and 'FAILED' not in text
            assert 'the refresh completed and its cache observation is still pending' in text  # 7f5b23ca
            assert any(json.loads(item.get('reply', '{}')).get('status') == 'completed'
                       for item in data['attempts'] if item['verb'] == 'job.status')
            assert any(item['verb'] == 'resolve' for item in data['attempts'])
        else:
            assert case == 'pre-launch' and data['exit'] == M.EXIT_TIMEOUT and 'no launch occurred' in text
    for case, data in record['sockets'].items():
        assert data['exit'] == 5 and 'UNKNOWN' in '\n'.join(data['lines']) and data['context_restored']
        assert data['elapsed_s'] >= data['cap_s'] and data['attempts']
        assert all(item['deadline'] == data['deadline'] and item['started'] < data['deadline']
                   for item in data['attempts'])
        # The socket observer's own reads only: the creation header (anchor/point.read, size_only) and the
        # byte-exact note read (node/read via read_socket; boom publication is checked first by design).
        # Never a write, and every attempt already carries the one inherited deadline above.
        assert all(item['arguments']['verb'] in ('point.read', 'read') for item in data['attempts'])
        if case == 'recheck':
            assert len(data['rechecks']) == 1 and data['rechecks'][0]['deadline'] == data['deadline']
    return record


def verify_native_observers(record):
    """Require original work; optional extended consumers need an actual completed SDK reopen."""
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
    if 'consumer_extensions' in record:
        assert record['consumer_extensions']['expected_restart_id'] == I.tool_error(record['typed_drain_reply'])['restart_id']
        verify_native_consumer_extensions(record['consumer_extensions'])
    return record


@pytest.mark.parametrize('framing', ['connect-error', 'late-framing', 'late-session-rejection', 'consumer-completion'])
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
    if framing == 'consumer-completion':
        record['consumer_extensions'] = consumer_extension_fixture()
        record['typed_drain_reply'] = I.error_result({'code': 'restarting', 'restart_id': 'synthetic-drain'})
    verify_native_observers(record)
    if framing == 'consumer-completion':
        for change in ('missing-reopen', 'late-attempt', 'new-key', 'wrong-successor', 'expiry-is-failure',
                       'second-launch', 'sentinel-is-failure', 'pre-launch-refire', 'metadata-done', 'recheck-deadline',
                       'no-drain-status', 'wrong-restart'):
            broken = deepcopy(record)
            extension = broken['consumer_extensions']
            complete = extension['sdk_completion']['observation']
            if change == 'missing-reopen':
                complete['attempts'] = [row for row in complete['attempts'] if row['owner'] != '_reopen']
            elif change == 'late-attempt':
                complete['attempts'][-1]['started'] = complete['deadline'] + 1
            elif change == 'new-key':
                complete['attempts'][-1]['arguments']['params']['_nexus']['invocation_id'] = 'wrong-key'
            elif change == 'wrong-successor':
                extension['sdk_completion']['identity']['pid'] = 99
            elif change == 'expiry-is-failure':
                extension['maps']['known-job']['exit'] = M.EXIT_FAILED
            elif change == 'second-launch':
                extension['maps']['known-job']['launches'] = 2
            elif change == 'sentinel-is-failure':
                extension['maps']['sentinel']['exit'] = M.EXIT_FAILED
            elif change == 'pre-launch-refire':
                extension['maps']['pre-launch']['launches'] = 1
            elif change == 'metadata-done':
                extension['sockets']['metadata']['exit'] = 0
            elif change == 'recheck-deadline':
                extension['sockets']['recheck']['rechecks'][0]['deadline'] += 1
            elif change == 'no-drain-status':
                extension['maps']['known-job']['wire_attempts'] = []
            else:
                extension['expected_restart_id'] = 'unrelated-drain'
            with pytest.raises(AssertionError):
                verify_native_observers(broken)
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
             "deletes": 0, "launches": 0, "initialize_gate": None, "reply_gate": None,
             'consumer_draining': False, 'fixture_jobs': {}, 'sdk_stale_once': False, 'resolve_delay': 0,
             'semantic_receipts': {}, 'semantic_release': set()}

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
                if surface == 'semantic-consumer':
                    # Scripted receipt peer only. Native qualification uses
                    # actual Cartographer admission, work and durable answers.
                    params, verb = args.get('params', {}), args['verb']
                    payload = {'success': True}
                    meta = None
                    if (family, verb) == ('beacon', 'map.refresh'):
                        carrier = params['_nexus']
                        key = carrier['invocation_id']
                        if key not in state['semantic_receipts']:
                            assert carrier['intent'] == 'invoke'
                            state['launches'] += 1
                            state['semantic_receipts'][key] = {
                                'job_id': 'carto-refresh-file-' + str(state['launches']).zfill(8),
                                'root_uuid': params['node_handle'], 'created_at': __import__('datetime').datetime.now(
                                    __import__('datetime').timezone.utc).isoformat()}
                        payload.update(state['semantic_receipts'][key])
                        meta = {I.META_KEY: {'protocol': 1, 'invocation_id': key, 'state': 'completed',
                            'replayed': carrier['intent'] == 'recover', 'retained': True}}
                    elif (family, verb) == ('system', 'job.status'):
                        if params.get('job_id'):
                            job = next(row for row in state['semantic_receipts'].values() if row['job_id'] == params['job_id'])
                            case = job['root_uuid']
                            payload.update(job, status=('failed' if case == 'failed' else 'completed')
                                if case in state['semantic_release'] else 'running')
                        else:
                            payload['detached_jobs'] = list(state['semantic_receipts'].values())
                    elif (family, verb) == ('beacon', 'resolve'):
                        payload['match_count'] = 1
                    elif (family, verb) == ('node', 'read'):
                        payload['note'] = 'Private observer fixture'
                    value = {'content': [{'type': 'text', 'text': json.dumps(payload)}], 'structuredContent': payload}
                    if meta:
                        value['_meta'] = meta
                    self.answer(200, {'jsonrpc': '2.0', 'id': request['id'], 'result': value})
                    return
                if family == 'd2_observer_job':
                    job_id = 'observer-fixture-' + ('a' if args['mode'] == 'held' else 'b') * 32
                    payload = {'success': True, 'job_id': job_id,
                               'status': 'running' if args['mode'] == 'held' else 'completed'}
                    state['fixture_jobs'][job_id] = payload
                    self.answer(200, {'jsonrpc': '2.0', 'id': request['id'], 'result': {
                        'content': [{'type': 'text', 'text': json.dumps(payload)}]}})
                    return
                if state['consumer_draining']:
                    self.answer(200, {'jsonrpc': '2.0', 'id': request['id'], 'result': I.error_result({
                        'code': 'restarting', 'outcome': 'not_sent', 'retryable': True, 'retry_after': .01,
                        'restart_id': 'private-scripted-drain'})})
                    return
                if state['sdk_stale_once'] and (family, args['verb']) == ('node', 'read'):
                    state['sdk_stale_once'] = False
                    self.answer(404, {'jsonrpc': '2.0', 'id': None,
                                     'error': {'code': -32600, 'message': 'Session not found'}})
                    return
                if surface == 'stale' and not state['faulted'] and (family, args['verb']) == ('node', 'read'):
                    state['faulted'] = True
                    self.answer(404, {'jsonrpc': '2.0', 'id': None,
                                      'error': {'code': -32600, 'message': 'Session not found'}})
                    return
                if state['reply_gate'] is not None and (family, args['verb']) == ('node', 'read'):
                    assert state['reply_gate'].wait(2), "private read response was not released"
                fault = surface in ('socket', 'map') and (family, args["verb"]) == (("node", "read") if surface == "socket" else ("system", "job.status"))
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
                    elif surface == 'consumer' and args['verb'] == 'job.status':
                        payload = state['fixture_jobs'][args['params']['job_id']]
                    elif surface == 'consumer' and args['verb'] == 'resolve':
                        time.sleep(state['resolve_delay'])
                        payload['match_count'] = 0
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


def consumer_extension_fixture():
    """Synthetic detector input, never native completion evidence."""
    from copy import deepcopy
    identity = {'pid': 2, 'daemon': {'instance_id': 'successor'}}
    answer = 'complete original note'
    attempts = [
        {'owner': '_send_tool', 'started': 1.0, 'deadline': 90.0, 'not_sent': True,
         'arguments': {'params': {'_nexus': {'invocation_id': 'one-key'}}}},
        {'owner': '_reopen', 'started': 2.0, 'deadline': 90.0},
        {'owner': '_open_once', 'started': 2.1, 'deadline': 90.0},
        {'owner': '_send_tool', 'started': 3.0, 'deadline': 90.0,
         'arguments': {'params': {'_nexus': {'invocation_id': 'one-key'}}},
         'reply': {'content': [{'type': 'text', 'text': answer}]}}]
    def mapped(case):
        return {'exit': 0 if case == 'sentinel' else 5, 'cap_s': .35, 'elapsed_s': .36,
                'context_restored': True, 'launches': 0 if case == 'pre-launch' else 1,
                'job_id': 'fixture-job', 'lines': [
                    'no launch occurred' if case == 'pre-launch' else
                    'WARNING: the refresh completed and its cache observation is still pending' if case == 'sentinel' else
                    'fixture-job still running detached; do NOT re-fire'],
                'wire_attempts': [{'started': 1.5, 'deadline': 2.0, 'arguments': {'verb': 'job.status'},
                                   'reply': I.error_result({'code': 'restarting', 'outcome': 'not_sent', 'restart_id': 'synthetic-drain'})}],
                'attempts': [{'family': 'system', 'verb': 'job.status', 'started': 1.0, 'deadline': 2.0,
                              'reply': json.dumps({'status': 'completed' if case == 'sentinel' else 'running'})},
                             {'family': 'beacon', 'verb': 'resolve', 'started': 1.1, 'deadline': 2.0}]}
    socket = {'exit': 5, 'lines': ['UNKNOWN; call rearm'], 'cap_s': .35, 'elapsed_s': .36,
              'context_restored': True, 'deadline': 2.0, 'attempts': [{
                  'started': 1.0, 'deadline': 2.0, 'arguments': {'verb': 'point.read'}}],
              'rechecks': [{'deadline': 2.0}]}
    return {'drain_observed_monotonic': 1.4, 'expected_restart_id': 'synthetic-drain',
            'sdk_completion': {'observation': {'outcome': 'returned', 'context_restored': True,
                    'value': answer, 'deadline': 90.0, 'attempts': attempts},
                'expected_answer': answer, 'context_closed': True, 'before_generation': 1,
                'after_generation': 2, 'identity': deepcopy(identity)}, 'successor': identity,
            'maps': {case: mapped(case) for case in ('known-job', 'sentinel', 'pre-launch')},
            'sockets': {case: deepcopy(socket) for case in ('metadata', 'recheck')}}


@pytest.mark.parametrize('slow_sentinel', [False, True])
def test_native_consumer_seams_delegate_private_adapter_frames(monkeypatch, record_property, slow_sentinel):
    """Real private frames; slow sentinel setup cannot consume the independent known-job cap."""
    monkeypatch.setattr(oc_view, '_token', lambda: 'private-consumer-fixture')
    with private_peer('consumer') as (url, state):
        state['resolve_delay'] = .6 if slow_sentinel else 0
        monkeypatch.setattr(oc_view, '_mcp_url', lambda: url)
        monkeypatch.setattr(oc_common, '_mcp_url', lambda: url)
        async def run():
            # Target metadata recovery rather than lazy SDK import overrun. The
            # native scenario already has independent SDK sessions open here.
            async with oc_view.Workflowy(lightweight=True):
                pass
            with NativeConsumerObservations('private-root') as owner:
                await owner.start(cap=.25 if slow_sentinel else 3.0)
                cut = time.monotonic()
                state['consumer_draining'] = True
                maps, sockets = await asyncio.gather(owner.finish(), asyncio.to_thread(owner.socket_cases))
            state['consumer_draining'] = False
            async with oc_view.Workflowy(lightweight=True) as peer:
                expected = await peer.read_note_text('private-root')
                before = peer._session_generation
                state['sdk_stale_once'] = True
                observation = await observe_recovery(None, 'private-root', 5.0, client=peer)
                after = peer._session_generation
            result = consumer_extension_fixture()
            result.update(maps=maps, sockets=sockets, drain_observed_monotonic=cut,
                          expected_restart_id='private-scripted-drain')
            result['sdk_completion'].update(observation=observation, expected_answer=expected,
                before_generation=before, after_generation=after, context_closed=peer._client is None)
            return verify_native_consumer_extensions(result)
        result = asyncio.run(run())
        assert state['launches'] == 0 and len(state['fixture_jobs']) == 2
        record_property('consumer_construction', json.dumps(result))
        record_property('scope', 'Portable scripted peer and real adapters; native job storage and successor identity remain separate.')


def test_semantic_map_consumer_delegates_keyed_recovery_adoption_and_terminal_failure(monkeypatch, record_property):
    """Real adapters and consumer, but a scripted peer, not semantic job execution."""
    monkeypatch.setattr(oc_view, '_token', lambda: 'private-semantic-fixture')
    with private_peer('semantic-consumer') as (url, state):
        monkeypatch.setattr(oc_view, '_mcp_url', lambda: url)
        monkeypatch.setattr(oc_common, '_mcp_url', lambda: url)
        async def run():
            rows = {}
            with SemanticMapObservations() as owner:
                for case in ('lost', 'adopt', 'failed'):
                    await owner.start(case, case, 'private_' + case, cap=10)
                    state['semantic_release'].add(case)
                    rows[case] = await owner.finish(case)
            return verify_semantic_map_observations(rows)
        rows = asyncio.run(run())
        assert state['launches'] == 3 and len(state['semantic_receipts']) == 3
        record_property('semantic_consumer_record', json.dumps(rows))
        record_property('scope', 'Scripted receipt peer and actual adapter recovery; actual semantic bodies are qualified separately.')


def test_semantic_map_observations_forwards_folder_and_automatic_probe(monkeypatch):
    """Construction red: the old file-only owner cannot represent this call."""
    seen = {}

    async def exercise():
        async def fake_main(arguments):
            seen.update(vars(arguments))
            owner.rows['probe']['_ready'].set()
            return 0

        monkeypatch.setattr(M, 'main', fake_main)
        with SemanticMapObservations() as owner:
            await owner.start('probe', 'folder-id', 'oc_map_refresh_probe_c157c157',
                              cap=10, mode='folder', no_probe=False)
            return await owner.finish('probe')

    row = asyncio.run(exercise())
    assert seen['mode'] == 'folder' and seen['no_probe'] is False
    assert seen['node'] == 'folder-id' and seen['expect_symbol'] == 'oc_map_refresh_probe_c157c157'
    assert row['mode'] == 'folder' and row['no_probe'] is False and row['exit'] == 0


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
            args = argparse.Namespace(node="private-root", mode="folder", repo_path=None, no_probe=True,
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
