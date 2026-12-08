"""Part 1 R4 ([ap:NQ6Z23] §6 R4): the Reader answers stored Neon reads, replies are bounded, and ``resolve``.

- ``reader.reader_bound`` routes: each stored operation reaches the Reader, each mutation and native boundary the core,
  through the core's own front door and through the door process (scratch hosts, started the real way).
- One answer function: the Reader worker's answer (``reader._Reads``, its read-only connection) equals the core path's
  (``Runtime.dispatch``) byte for byte, on one fixture store, error replies included.
- Bounds: ``limit`` and the id lists at most 200 (``limit_too_large``); multi-row pages under 1 MiB with at least one
  row, continued by ``next_after``; a single record (a 2 MB receipt, a 2 MB stored state, a 2 MB ``_hook`` response)
  answered whole.
- ``card`` and ``resolve`` (§5.3): ``resolve`` reads the ``agy_versions`` primary-key range of its prefix, at most two
  rows, in at most 5 ms at 10,000 executions.
- The held ``changes`` (§5.8) on the Reader front's held callers and its one ``data_version`` watcher.
"""
import asyncio
import json
import os
import socket as socket_module
import sqlite3
import statistics
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_reads, reader
from claude_headless.antigravity import Runtime
from claude_headless.errors import error_code, failure_envelope
from claude_headless.store import Store
from test_agy_read_purity import execution
from test_agy_runtime import Harness, publish_cards, until as async_until
from test_claude_reader_kit import (call, exchange, framed, health, read_reply, start_host, stop_host, until)

MB2 = 2 * 1024 * 1024


@pytest.fixture
def store(tmp_path):
    opened = Store(tmp_path / 'routing store')
    try:
        yield opened
    finally:
        opened.db.close()


def _put(store, **values):
    record = execution(**values)
    record.setdefault('run_dir', str(store.root / 'native' / record['host_uuid']))
    store.agy_put('execution', record['host_uuid'], record)
    return record


def _code(call):
    with pytest.raises(ValueError) as raised:
        call()
    return error_code(raised.value)


def neon_fixture(root):
    """One fixture store: executions on two sockets and roles (one with a 2 MB synthetic payload), their cards published but one
    (left pending), a stored receipt and a 2 MB one. Answers the facts the tests ask about."""
    store = Store(root)
    try:
        runtime = Runtime(SimpleNamespace(store=store))
        on_socket = [_put(store, socket='[ap:SOCK]', role='worker') for _ in range(3)]
        manager = _put(store, socket='[ap:ELSE]', role='Manager', program='[ap:OTHER]')
        large = _put(store, socket='[ap:BIG]', labels={'kind': 'seat'}, fixture_payload='x' * MB2)
        sid = on_socket[0]['host_uuid']
        store.agy_put('result', sid, {
            'result_id': 'result-000', 'required': True, 'state': 'delivered',
            'proof': {'accepted': True, 'delivered': True, 'intervening_checkpoint': False},
            'artifact_path': '/unused/result-000',
        }, 'result-000')
        store.agy_put('result', sid, {
            'result_id': 'result-001', 'required': True, 'state': 'retained',
            'proof': {'accepted': True, 'delivered': False, 'intervening_checkpoint': False},
            'artifact_path': '/unused/result-001',
        }, 'result-001')
        publish_cards(runtime, extra_fields=('fixture_payload',))
        pending = _put(store, socket='[ap:SOCK]', role='worker')  # its card not published yet
        mid, big_mid = str(uuid.uuid4()), str(uuid.uuid4())
        store.agy_put('receipt', sid, {'message_uuid': mid, 'generation': 1, 'accepted': True, 'written': True,
                                       'original': 'a stored input', 'submitted': 'a stored input'}, mid)
        store.agy_put('receipt', sid, {'message_uuid': big_mid, 'generation': 1, 'accepted': True, 'written': True,
                                       'original': 'y' * MB2, 'submitted': 'y' * MB2}, big_mid)
        return {'on_socket': on_socket, 'manager': manager, 'large': large, 'pending': pending, 'mid': mid,
                'big_mid': big_mid, 'version': store.agy_version()}
    finally:
        store.db.close()


def _packets(facts):
    """Every stored operation the Reader answers before R3's pages, in answers and refusals."""
    eid, sid = facts['on_socket'][0]['execution_id'], facts['on_socket'][0]['host_uuid']
    unknown = 'agy-' + str(uuid.uuid4())
    ids = [record['execution_id'] for record in facts['on_socket']]
    return [
        {'operation': 'state', 'execution_id': eid},
        {'operation': 'state', 'execution_id': facts['pending']['execution_id']},
        {'operation': 'state', 'execution_id': unknown},
        {'operation': 'state', 'execution_id': 'agy-not-a-uuid'},
        {'operation': 'state'},                                                     # KeyError: the core's envelope
        {'operation': 'card', 'execution_id': eid},
        {'operation': 'card', 'execution_id': facts['pending']['execution_id']},
        {'operation': 'card', 'execution_id': unknown},
        {'operation': 'list', 'execution_ids': ids + [unknown, 'cc-x']},
        {'operation': 'list', 'socket': '[ap:SOCK]'},
        {'operation': 'list', 'socket': '[ap:SOCK]', 'limit': 2},
        {'operation': 'list', 'socket': '[ap:BIG]'},
        {'operation': 'list'},                                                      # unfiltered_list
        {'operation': 'list', 'execution_ids': ids * 70},                           # limit_too_large
        {'operation': 'changes'},
        {'operation': 'changes', 'since': 0, 'limit': 1},
        {'operation': 'changes', 'since': 3, 'ids': ids},
        {'operation': 'changes', 'since': 0, 'limit': 201},                         # limit_too_large
        {'operation': 'changes', 'since': -1},
        {'operation': 'select', 'by': 'role', 'value': 'worker'},
        {'operation': 'select', 'by': 'role', 'value': 'worker', 'limit': 1},
        {'operation': 'select', 'by': 'socket', 'value': 'SOCK', 'after': sid},
        {'operation': 'select', 'by': 'program', 'value': '[ap:OTHER]'},
        {'operation': 'select', 'by': 'execution_id', 'value': eid},
        {'operation': 'select', 'by': 'colour', 'value': 'x'},
        {'operation': 'receipt', 'execution_id': eid, 'message_uuid': facts['mid']},
        {'operation': 'receipt', 'execution_id': eid, 'message_uuid': facts['big_mid']},
        {'operation': 'receipt', 'execution_id': eid, 'message_uuid': str(uuid.uuid4())},
        {'operation': 'resolve', 'prefix': sid[:8]},
        {'operation': 'resolve', 'prefix': '0' * 31 + 'f'},
        {'operation': 'resolve', 'prefix': 'not hex'},
        {'operation': 'context', 'execution_id': eid, 'generation': 1},
        {'operation': 'context', 'execution_id': eid, 'generation': 7},
        {'operation': 'delivery', 'execution_id': eid},
        {'operation': 'delivery', 'execution_id': eid, 'after': 'result-000', 'limit': 1},
        {'operation': 'delivery', 'execution_id': eid, 'limit': 101},                # limit_too_large
        {'operation': 'delivery', 'execution_id': unknown},
        {'operation': 'delivery', 'execution_id': 'agy-not-a-uuid'},
    ]


def _core_bytes(runtime, params):
    """The core path's reply bytes: ``Runtime.dispatch`` (what ``Host.dispatch`` runs) in the core's envelope."""
    try:
        response = {'ok': True, 'result': asyncio.run(runtime.dispatch(**params))}
    except Exception as error:
        response = failure_envelope(error)
    return reader.reply_bytes(response)


# ---------------------------------------------------------------------------------------------------- routing

def test_reader_bound_names_the_stored_reads_and_nothing_else():
    for verb in reader.READER_VERBS:
        assert reader.reader_bound({'method': verb, 'params': {}})
    for operation in reader.NEON_READER_OPERATIONS:
        assert reader.reader_bound({'method': 'antigravity', 'params': {'operation': operation}})
    assert reader.reader_bound({'method': 'antigravity', 'params': {'operation': 'context', 'execution_id': 'x'}})
    for operation in ('context', 'launch', 'send', 'close', 'fork', 'resume', 'load', '_hook', '_hook_emitted',
                      'fork_call', 'export', None, 7, ['state']):
        params = {'operation': operation, **({'binding': 'b'} if operation == 'context' else {})}
        assert not reader.reader_bound({'method': 'antigravity', 'params': params}), operation
    for packet in ({'method': 'antigravity', 'params': 'state'}, {'method': 'antigravity'}, {'method': 'health'},
                   {'method': 'send', 'params': {}}, {}, None, []):
        assert not reader.reader_bound(packet)


def test_the_reader_answers_equal_the_core_path_on_one_fixture_store(tmp_path):
    """One answer function: the Reader worker's code on its read-only connection answers what the core path answers,
    byte for byte, every stored operation, refusals included."""
    root = tmp_path / 'state'
    facts = neon_fixture(root)
    core = Store(root)
    reads = reader._Reads(root, {'root': str(root)})
    try:
        runtime = Runtime(SimpleNamespace(store=core))
        codes = set()
        for params in _packets(facts):
            on_core = _core_bytes(runtime, params)
            on_reader = reader.reply_bytes(reads.answer({'method': 'antigravity', 'params': dict(params)}))
            assert on_reader == on_core, (params, on_reader[:300], on_core[:300])
            codes.add(json.loads(on_core[8:]).get('code'))
        assert {'unfiltered_list', 'limit_too_large', 'prefix_not_found'} <= codes
    finally:
        reads.db.close()
        core.db.close()


def _operations(facts):
    """One packet per stored operation the Reader answers, and per mutation or native boundary the core keeps."""
    eid = facts['on_socket'][0]['execution_id']
    stored = [{'operation': 'state', 'execution_id': eid}, {'operation': 'card', 'execution_id': eid},
              {'operation': 'list', 'socket': '[ap:SOCK]'}, {'operation': 'changes', 'since': 5},
              {'operation': 'changes', 'since': 0}, {'operation': 'select', 'by': 'role', 'value': 'worker'},
              {'operation': 'receipt', 'execution_id': eid, 'message_uuid': facts['mid']},
              {'operation': 'resolve', 'prefix': facts['on_socket'][0]['host_uuid'][:8]},
              {'operation': 'context', 'execution_id': eid, 'generation': 1},
              {'operation': 'inputs', 'execution_id': eid}, {'operation': 'events', 'execution_id': eid},
              {'operation': 'turn_reply', 'execution_id': eid, 'message_uuid': facts['mid']},
              {'operation': 'delivery', 'execution_id': eid}]
    core = [{'operation': 'close', 'execution_id': 'agy-' + str(uuid.uuid4())},
            {'operation': 'send', 'execution_id': 'agy-' + str(uuid.uuid4()), 'message_uuid': str(uuid.uuid4()),
             'original': 'x', 'submitted': 'x'},
            {'operation': 'launch'}, {'operation': 'fork'}, {'operation': 'resume'}, {'operation': 'load'},
            {'operation': '_hook', 'execution_id': eid, 'generation': 1, 'binding': 'wrong', 'raw': '{}',
             'instance_id': 'x'},
            {'operation': '_hook_emitted', 'execution_id': eid, 'generation': 1, 'binding': 'wrong'},
            {'operation': 'context', 'execution_id': eid, 'generation': 1, 'binding': 'wrong'},
            {'operation': 'fork_call', 'execution_id': eid}]
    return stored, core


def _handed(sock):
    return health(sock)['reader']['handed_off']


def test_each_stored_operation_reaches_the_reader_and_each_mutation_the_core(tmp_path):
    """Through the core's own front door (a Reader without its door) and through the door process: every stored
    operation is handed off; no mutation or native boundary is; the Reader counts its answers under §5.2's keys."""
    root = tmp_path / 'state'
    facts = neon_fixture(root)
    stored, core = _operations(facts)
    for door in (False, True):
        sock = tmp_path / f'h{int(door)}.sock'
        start_host(root, sock, door=door, queries=1)
        try:
            for params in stored:
                packet = {'method': 'antigravity', 'params': params, 'caller': 'r4_routing'}
                if door:
                    seen = health(sock)['reader']['door']['to_reader']
                    for _ in range(40):  # the idle core sometimes accepts first: it hands off the same way
                        before = _handed(sock)
                        exchange(sock, packet)
                        assert _handed(sock) == before + 1, params
                        if health(sock)['reader']['door']['to_reader'] > seen:
                            break
                    else:
                        raise AssertionError('the door never took a stored read')
                else:
                    before = _handed(sock)
                    exchange(sock, packet)
                    assert _handed(sock) == before + 1, params
            for params in core:
                before = _handed(sock)
                exchange(sock, {'method': 'antigravity', 'params': params})
                assert _handed(sock) == before, params
            if door:
                to_core = health(sock)['reader']['door']['to_core']
                for _ in range(40):
                    exchange(sock, {'method': 'antigravity', 'params': core[0]})
                    if health(sock)['reader']['door']['to_core'] > to_core:
                        break
                else:
                    raise AssertionError('the door never passed a mutation to the core')
            # The Reader stages its counters out about once a second: wait for the stage holding every stored read,
            # not merely the first one naming this caller.
            link = until(lambda: (lambda r: r if (((r.get('verbs_by_caller') or {}).get('r4_routing') or {})
                                                  .get('count', 0) >= len(stored)) else None)(
                health(sock)['reader']), timeout=10)
            assert link['verbs_by_caller']['r4_routing']['count'] >= len(stored)
            by_operation = link['verbs_by_operation']
            for operation in ('state', 'card', 'list', 'changes', 'select', 'receipt', 'resolve', 'delivery', 'context'):
                assert by_operation[f'antigravity.{operation}']['count'] >= 1, operation
            assert set(by_operation['antigravity.state']) >= {'count', 'errors', 'p99_ms', 'reply_max_bytes'}
            core_ops = health(sock)['verbs_by_operation']
            assert 'antigravity.state' not in core_ops and 'antigravity.close' in core_ops
            assert health(sock)['antigravity']['card_computes_on_read'] == 0  # §7 T3: no read computed a card
        finally:
            stop_host(sock)


def test_the_reader_and_the_core_answer_alike_on_a_scratch_host(tmp_path):
    """The same packets with the Reader off (the core answers) and on (the Reader does): equal bytes."""
    root = tmp_path / 'state'
    facts = neon_fixture(root)
    sock = tmp_path / 'h.sock'
    start_host(root, sock, reader='off')
    try:
        until(lambda: health(sock)['antigravity']['backfill']['cards_pending'] == 0, timeout=30)
        packets = [{'method': 'antigravity', 'params': params} for params in _packets(facts)]
        before = [exchange(sock, packet) for packet in packets]
        call(sock, 'reader_switch', to='on')
        until(lambda: health(sock)['reader']['state'] == 'serving', timeout=10)
        handed = _handed(sock)
        on = [exchange(sock, packet) for packet in packets]
        assert _handed(sock) == handed + len(packets)
        call(sock, 'reader_switch', to='off')
        until(lambda: health(sock)['reader']['state'] == 'off', timeout=10)
        after = [exchange(sock, packet) for packet in packets]
        for packet, off1, with_reader, off2 in zip(packets, before, on, after):
            # H2.1-wire adds answer-time writer age only on the Reader. Old clients ignore that additive metadata.
            def legacy(value):
                if isinstance(value, dict):
                    return {key: legacy(item) for key, item in value.items() if key != 'writer'}
                return [legacy(item) for item in value] if isinstance(value, list) else value
            assert legacy(json.loads(with_reader)) in (legacy(json.loads(off1)), legacy(json.loads(off2))), (
                packet, with_reader[:300], off1[:300])
        receipt = json.loads(on[[p['params'].get('message_uuid') for p in packets].index(facts['big_mid'])])
        assert receipt['ok'] and len(receipt['result']['original']) == MB2  # a 2 MB receipt, whole
    finally:
        stop_host(sock)


# --------------------------------------------------------------------------------------------------- resolve

def test_resolve_exact_ambiguous_and_not_found(store):
    one = _put(store, host_uuid='0a1b2c3d-1111-4111-8111-111111111111',
               execution_id='agy-0a1b2c3d-1111-4111-8111-111111111111')
    _put(store, host_uuid='0a1b2c3e-2222-4222-8222-222222222222',
         execution_id='agy-0a1b2c3e-2222-4222-8222-222222222222')
    _put(store, host_uuid='0a1b2c3e-3333-4333-8333-333333333333',
         execution_id='agy-0a1b2c3e-3333-4333-8333-333333333333')
    answer = lambda prefix: agy_reads.answer(store.db, 'resolve', prefix=prefix)
    assert answer('0a1b2c3d') == {'execution_id': one['execution_id']}
    assert answer('0a1b2c3d-1111') == answer('0a1b2c3d1111') == {'execution_id': one['execution_id']}
    assert answer(one['host_uuid']) == {'execution_id': one['execution_id']}  # the whole UUID, dashed
    assert answer('0a1b2c3e2222') == {'execution_id': 'agy-0a1b2c3e-2222-4222-8222-222222222222'}
    assert _code(lambda: answer('0a1b2c3e')) == agy_reads.PREFIX_AMBIGUOUS
    assert _code(lambda: answer('0a1b2c3f')) == agy_reads.PREFIX_NOT_FOUND
    assert _code(lambda: answer('ffffffff')) == agy_reads.PREFIX_NOT_FOUND
    for bad in ('0a1b2c3', '0A1B2C3D', 'agy-0a1b2c3d', 'zzzzzzzz', 12345678, None, '0' * 33):
        with pytest.raises(ValueError) as raised:
            answer(bad)
        assert error_code(raised.value) is None  # malformed, not a resolution


def test_resolve_range_edges(store):
    """The range's upper bound carries (``…0f`` → ``…10``) and an all-``f`` prefix has none."""
    for sid in ('abcdef0f-0000-4000-8000-000000000000', 'abcdef10-0000-4000-8000-000000000000',
                'ffffffff-ffff-4fff-8fff-ffffffffffff'):
        store.db.execute('INSERT INTO agy_versions(host_uuid, version, updated_at) VALUES (?,?,?)', (sid, 1, 1.0))
    store.db.commit()
    assert agy_reads.resolve(store.db, 'abcdef0f') == {'execution_id': 'agy-abcdef0f-0000-4000-8000-000000000000'}
    assert agy_reads.resolve(store.db, 'abcdef0f0') == {'execution_id': 'agy-abcdef0f-0000-4000-8000-000000000000'}
    assert agy_reads.resolve(store.db, 'abcdef10') == {'execution_id': 'agy-abcdef10-0000-4000-8000-000000000000'}
    assert agy_reads.resolve(store.db, 'ffffffff') == {'execution_id': 'agy-ffffffff-ffff-4fff-8fff-ffffffffffff'}
    assert agy_reads.resolve(store.db, 'ffffffffffff') == {
        'execution_id': 'agy-ffffffff-ffff-4fff-8fff-ffffffffffff'}


def test_resolve_at_ten_thousand_executions_reads_a_range(store):
    """An 8-hex prefix at 10,000 synthetic executions in at most 5 ms, by the primary-key range (no scan)."""
    sids = sorted(str(uuid.uuid4()) for _ in range(10_000))
    store.db.executemany('INSERT INTO agy_versions(host_uuid, version, updated_at) VALUES (?,?,?)',
                         ((sid, n + 1, 1.0 + n) for n, sid in enumerate(sids)))
    store.db.commit()
    plan = ' '.join(str(row[-1]) for row in store.db.execute(
        'EXPLAIN QUERY PLAN SELECT host_uuid FROM agy_versions WHERE host_uuid>=? AND host_uuid<? '
        'ORDER BY host_uuid LIMIT 2', ('abcdef01', 'abcdef02')))
    assert plan.startswith('SEARCH') and 'SCAN' not in plan, plan
    unique = [sid for n, sid in enumerate(sids) if (n == 0 or sids[n - 1][:8] != sid[:8])
              and (n + 1 == len(sids) or sids[n + 1][:8] != sid[:8])][:200]
    timings = []
    for sid in unique:
        started = time.perf_counter()
        answer = agy_reads.answer(store.db, 'resolve', prefix=sid[:8])
        timings.append((time.perf_counter() - started) * 1000)
        assert answer == {'execution_id': 'agy-' + sid}
    timings.sort()
    median, p99 = statistics.median(timings), timings[int(0.99 * (len(timings) - 1))]
    print(f'resolve at 10,000 executions: median {median:.3f} ms, p99 {p99:.3f} ms, max {timings[-1]:.3f} ms')
    assert median <= 5.0 and p99 <= 5.0, timings[-10:]


# ------------------------------------------------------------------------------------------------------ card

def test_card_answers_the_stored_body_with_its_versions(store):
    record = _put(store)
    sid, eid = record['host_uuid'], record['execution_id']
    version, updated_at = agy_reads.version_of(store.db, sid)
    pending = agy_reads.answer(store.db, 'card', execution_id=eid)
    assert pending == {'card': None, 'card_pending': True, 'version': version, 'card_version': None,
                       'updated_at': updated_at, 'store': store.identity}
    body = {'execution_id': eid, 'phase': 'idle', 'card1': {'fixture': True}}
    store.db.execute('INSERT INTO agy_cards(host_uuid, version, body) VALUES (?,?,?)',
                     (sid, version, agy_reads.json.dumps(body)))
    store.db.commit()
    current = agy_reads.answer(store.db, 'card', execution_id=eid)
    assert current == {'card': body, 'version': version, 'card_version': version, 'updated_at': updated_at,
                       'store': store.identity}
    store.db.execute('UPDATE agy_versions SET version=version+5 WHERE host_uuid=?', (sid,))
    store.db.commit()
    stale = agy_reads.answer(store.db, 'card', execution_id=eid)
    assert stale['card'] == body and stale['card_version'] == version and stale['version'] == version + 5
    assert 'card_pending' not in stale  # stale: the caller compares the two versions (session_card.from_neon_body)
    assert agy_reads.answer(store.db, 'card', execution_id='agy-' + str(uuid.uuid4())) is None
    with pytest.raises(ValueError):
        agy_reads.answer(store.db, 'card', execution_id='agy-not-a-uuid')


# ------------------------------------------------------------------------------------------ pages and bounds

def _walk(store, operation, **params):
    """Every page of one paged stored read, by its own continuation: ``after = next_after`` (``select``, ``list``) or
    ``since = version`` (``changes``)."""
    pages, cursor = [], {}
    while True:
        page = agy_reads.answer(store.db, operation, **{**params, **cursor})
        pages.append(page)
        if not page['has_more']:
            return pages
        if operation == 'changes':
            assert page['version'] == page['rows'][-1]['version']
            cursor = {'since': page['version']}
        else:
            assert page['next_after'] == page['rows'][-1]['host_uuid']
            cursor = {'after': page['next_after']}


def test_select_and_list_pages_continue_by_next_after(store):
    runtime = Runtime(SimpleNamespace(store=store))
    records = [_put(store, socket='[ap:MANY]', role='helper') for _ in range(450)]
    publish_cards(runtime)
    expected = sorted(record['execution_id'] for record in records)
    for operation, params in (('select', {'by': 'role', 'value': 'helper'}),
                              ('select', {'by': 'socket', 'value': '[ap:MANY]'}),
                              ('list', {'socket': '[ap:MANY]'}),
                              ('select', {'by': 'role', 'value': 'helper', 'limit': 7})):
        pages = _walk(store, operation, **params)
        rows = [row for page in pages for row in page['rows']]
        assert [row['execution_id'] for row in rows] == expected, operation
        assert len(pages) == (65 if params.get('limit') == 7 else 3)
        assert all(len(page['rows']) <= params.get('limit', 200) for page in pages)
        assert pages[-1]['next_after'] is None and all(page['version'] == store.agy_version() for page in pages)
    changes = _walk(store, 'changes', since=0)
    assert sorted(row['execution_id'] for page in changes for row in page['rows']) == expected and len(changes) == 3
    assert changes[-1]['version'] == store.agy_version()
    ids = expected[:5]
    only = agy_reads.answer(store.db, 'changes', since=0, ids=ids + ['agy-not-an-id'])
    assert sorted(row['execution_id'] for row in only['rows']) == ids and not only['has_more']


def test_pages_stop_before_one_mebibyte_and_one_large_record_is_whole(store):
    runtime = Runtime(SimpleNamespace(store=store))
    heavy = [_put(store, socket='[ap:HEAVY]', role='heavy', fixture_payload='z' * (600 * 1024)) for _ in range(3)]
    huge = _put(store, socket='[ap:HEAVY]', role='heavy', fixture_payload='z' * MB2)
    publish_cards(runtime, extra_fields=('fixture_payload',))
    for operation, params in (('select', {'by': 'role', 'value': 'heavy'}), ('list', {'socket': '[ap:HEAVY]'}),
                              ('changes', {'since': 0})):
        pages = _walk(store, operation, **params)
        for page in pages:
            size = len(json.dumps({'ok': True, 'result': page}, ensure_ascii=False, separators=(',', ':')).encode())
            assert page['rows'] and (size < 1024 * 1024 or len(page['rows']) == 1), (operation, size)
        rows = [row for page in pages for row in page['rows']]
        assert sorted(row['execution_id'] for row in rows) == sorted(r['execution_id'] for r in heavy + [huge])
        whole = next(row for row in rows if row['execution_id'] == huge['execution_id'])
        assert len(whole['fixture_payload']) == MB2  # a row larger than the bound is a page by itself, whole
        assert len(pages) == 4, operation  # 600 KiB + 600 KiB is over the bound: one heavy row a page
    state = agy_reads.answer(store.db, 'state', execution_id=huge['execution_id'])
    assert len(state['fixture_payload']) == MB2  # a single record is never byte-capped
    card = agy_reads.answer(store.db, 'card', execution_id=huge['execution_id'])
    assert len(card['card']['fixture_payload']) == MB2
    assert card['card']['card1']['labels'] == {}  # the large payload is not a launch label or a card1 field


def test_decorated_multi_row_card1_pages_stay_within_one_mebibyte(tmp_path, monkeypatch):
    """P1 §5.8 / §7 T3 regression: up to 200 ``card1``-carrying rows packed right up to ``PAGE_BYTES`` must still
    serialize strictly ``<= 1 MiB`` after production ``reader.decorate_writer`` appends outer and nested ``card1``
    writer fields (plus top-level ``writer`` on ``changes``), both on the unfenced worker path and on the post-fence
    front path (part 1 R8), while a single >1 MiB row is still returned whole."""
    assert not hasattr(reader._Reads, 'with_writer')  # R8 removed _Reads.with_writer; no dead shim
    root = tmp_path / 'state'
    store = Store(root)
    core_page = reader.CorePage()
    core_page.write(tick_mono_ns=1)  # large real tick_age_ms with stalled=True
    reads = None
    try:
        runtime = Runtime(SimpleNamespace(store=store))
        probe = _put(store, socket='[ap:PROBE]', role='probe', fixture_payload='')
        publish_cards(runtime, extra_fields=('fixture_payload',))
        sample_ver, sample_at = agy_reads.version_of(store.db, probe['host_uuid'])
        sample_row = agy_reads.card_row(store.db, probe, sample_ver, sample_at)
        assert isinstance(sample_row.get('card1'), dict)
        # Size 200 raw rows so they fit right below PAGE_BYTES before decorate_writer (and would exceed 1 MiB without
        # per-row writer budgeting).
        pad = (agy_reads.PAGE_BYTES // 200) - agy_reads._encoded(sample_row) - 24
        assert pad > 0
        packed = [_put(store, socket='[ap:PACK]', role='packed', fixture_payload='p' * pad) for _ in range(200)]
        publish_cards(runtime, extra_fields=('fixture_payload',))
        raw_total = sum(
            agy_reads._encoded(agy_reads.card_row(store.db, rec, *agy_reads.version_of(store.db, rec['host_uuid']))) + 1
            for rec in packed)
        assert agy_reads.PAGE_BYTES - 8192 < raw_total <= agy_reads.PAGE_BYTES, raw_total

        reads = reader._Reads(root, {'root': str(root), 'core_page_fd': core_page.fd})
        expected_ids = sorted(rec['execution_id'] for rec in packed)

        def walk_decorated(operation, params, *, writer_override=None):
            if writer_override is not None:
                monkeypatch.setattr(reads.core_page, 'writer', lambda kind, *, now_ns=None: dict(writer_override))
            pages, cursor = [], {}
            while True:
                packet = {'method': 'antigravity', 'params': {'operation': operation, **params, **cursor}}
                envelope = reads.answer(packet)
                assert envelope['ok'], envelope
                page = envelope['result']
                payload = reader.reply_bytes(envelope)[8:]  # exact wire.write_packet payload bytes
                assert page['rows']
                assert len(payload) <= 1024 * 1024, (operation, len(page['rows']), len(payload))
                for row in page['rows']:
                    assert isinstance(row.get('writer'), dict) and isinstance(row['card1'].get('writer'), dict)
                if operation == 'changes':
                    assert isinstance(page.get('writer'), dict)
                pages.append(page)
                if not page['has_more']:
                    return pages
                cursor = ({'since': page['version']} if operation == 'changes' else {'after': page['next_after']})

        # Real CorePage (stalled=True, large float tick_age_ms) and worst-case 23-char max float (stalled=False).
        for override in (None, {'tick_age_ms': 1.7976931348623157e+308, 'stalled': False}):
            for operation, params in (('changes', {'since': sample_ver, 'limit': 200}),
                                      ('select', {'by': 'role', 'value': 'packed', 'limit': 200})):
                pages = walk_decorated(operation, params, writer_override=override)
                assert len(pages) >= 2 and pages[0]['has_more'] is True
                got_ids = sorted(row['execution_id'] for page in pages for row in page['rows'])
                assert got_ids == expected_ids, (operation, len(got_ids))

        # Direct production reader.decorate_writer check (exact call the Reader front runs on fenced release, R8).
        monkeypatch.setattr(core_page, 'writer',
                            lambda kind, *, now_ns=None: {'tick_age_ms': 1.7976931348623157e+308, 'stalled': False})
        for operation, params in (('changes', {'since': sample_ver, 'limit': 200}),
                                  ('select', {'by': 'role', 'value': 'packed', 'limit': 200})):
            packet = {'method': 'antigravity', 'params': {'operation': operation, **params}}
            raw_page = agy_reads.answer(store.db, operation, **params)
            decorated = reader.decorate_writer(core_page, packet, raw_page)
            payload = reader.reply_bytes({'ok': True, 'result': decorated})[8:]
            assert decorated['rows'] and decorated['has_more'] is True
            assert len(payload) <= 1024 * 1024, (operation, len(decorated['rows']), len(payload))
            for row in decorated['rows']:
                assert isinstance(row.get('writer'), dict) and isinstance(row['card1'].get('writer'), dict)
            if operation == 'changes':
                assert isinstance(decorated.get('writer'), dict)

        # A single oversized card1-carrying row still returns 1 row whole with has_more=True when another follows.
        before_huge = store.agy_version()
        huge_id = '00000000-0000-4000-8000-000000000001'
        tail_id = '00000000-0000-4000-8000-000000000002'
        huge = _put(store, host_uuid=huge_id, execution_id='agy-' + huge_id,
                    socket='[ap:HUGE]', role='huge_card', fixture_payload='h' * MB2)
        publish_cards(runtime, extra_fields=('fixture_payload',))
        tail = _put(store, host_uuid=tail_id, execution_id='agy-' + tail_id,
                    socket='[ap:HUGE]', role='huge_card', fixture_payload='t' * 128)
        publish_cards(runtime, extra_fields=('fixture_payload',))
        for operation, params in (('changes', {'since': before_huge, 'limit': 200}),
                                  ('select', {'by': 'role', 'value': 'huge_card', 'limit': 200})):
            first = reads.answer({'method': 'antigravity', 'params': {'operation': operation, **params}})
            assert first['ok'] and len(first['result']['rows']) == 1 and first['result']['has_more'] is True
            assert first['result']['rows'][0]['execution_id'] == huge['execution_id']
            assert len(first['result']['rows'][0]['fixture_payload']) == MB2
            assert isinstance(first['result']['rows'][0]['writer'], dict)
            cursor = ({'since': first['result']['version']} if operation == 'changes'
                      else {'after': first['result']['next_after']})
            second = reads.answer({'method': 'antigravity', 'params': {'operation': operation, **params, **cursor}})
            assert second['ok'] and [r['execution_id'] for r in second['result']['rows']] == [tail['execution_id']]
            assert second['result']['has_more'] is False
    finally:
        if reads is not None:
            reads.db.close()
            if reads.core_page is not None:
                reads.core_page.close()
        core_page.close()
        store.db.close()


def test_limit_too_large(store):
    many = ['agy-' + str(uuid.uuid4()) for _ in range(201)]
    for operation, params in (('changes', {'limit': 201}), ('select', {'by': 'role', 'value': 'x', 'limit': 201}),
                              ('list', {'socket': 'x', 'limit': 201}), ('list', {'execution_ids': many}),
                              ('changes', {'ids': many}), ('state', {'execution_id': many[0], 'limit': 500}),
                              ('delivery', {'execution_id': many[0], 'limit': 101}),
                              ('delivery', {'execution_id': many[0], 'limit': 201})):
        assert _code(lambda: agy_reads.answer(store.db, operation, **params)) == 'limit_too_large', operation
    assert agy_reads.answer(store.db, 'list', execution_ids=many[:200])['rows'] == []
    assert agy_reads.answer(store.db, 'changes', limit=200)['rows'] == []
    for bad in ({'hold_ms': 30_001}, {'hold_ms': -1}, {'hold_ms': 1.5}):
        with pytest.raises(ValueError):
            agy_reads.answer(store.db, 'changes', **bad)
    assert agy_reads.answer(store.db, 'changes', hold_ms=30_000)['rows'] == []  # the core answers it at once


def test_a_two_megabyte_hook_response_is_answered_whole(tmp_path, monkeypatch):
    """``_hook`` is a native boundary, the core's (never the Reader's), and its reply is never capped."""
    assert not reader.reader_bound({'method': 'antigravity', 'params': {'operation': '_hook'}})

    async def large_hook(self, **params):
        return {'decision': 'allow', 'response': 'h' * MB2}
    monkeypatch.setattr(Runtime, 'hook', large_hook)

    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            answer = await rig.client.acall('antigravity', operation='_hook', execution_id='agy-' + str(uuid.uuid4()),
                                            generation=1, binding='b', raw='{}', instance_id='i')
            assert len(answer['response']) == MB2
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_a_receipt_read_right_after_an_acknowledged_send_sees_it(tmp_path):
    """The Reader's answer path (a worker's read-only connection, the durability fence Claude's receipt takes) sees a
    send's receipt the moment the core acknowledged it."""
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid, mid = session.record['execution_id'], str(uuid.uuid4())
            acknowledged = await rig.client.acall(
                'antigravity', operation='send', execution_id=eid, generation=1, message_uuid=mid,
                original='read me back', submitted='read me back', stamp={'v': 1, 'kind': 'fixture'})
            assert acknowledged['accepted']

            def read():
                reads = reader._Reads(rig.host.root, {'root': str(rig.host.root)})
                try:
                    return reads.answer({'method': 'antigravity', 'params': {
                        'operation': 'receipt', 'execution_id': eid, 'message_uuid': mid}})
                finally:
                    reads.db.close()
            seen = await asyncio.to_thread(read)
            assert seen['ok'] and seen['result']['message_uuid'] == mid and seen['result']['accepted']
            assert seen['result']['original'] == 'read me back'
            await async_until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_the_range_reads_and_a_two_megabyte_event_row_through_the_reader(tmp_path):
    """R3's range reads answered on a Reader worker's connection equal the core path's; a 2 MB native event row is
    answered whole, a page by itself, and an events page stops before 1 MiB with at least one row (§5.8), its
    ``next_offset`` the caller's continuation."""
    from test_agy_kept_order import put_native, put_receipt, simple
    root = tmp_path / 'state'
    store = Store(root)
    reads = reader._Reads(root, {'root': str(root)})
    try:
        kept = simple(store)
        for step in range(10, 13):
            put_native(store, kept, step, 'w' * (600 * 1024))
        put_native(store, kept, 13, 'z' * MB2)
        mid = put_receipt(store, kept, accepted_at=40.0, consumption_step=6)
        runtime, eid = Runtime(SimpleNamespace(store=store)), kept['execution_id']
        for params in ({'operation': 'events', 'execution_id': eid},
                       {'operation': 'events', 'execution_id': eid, 'limit': 200},
                       {'operation': 'events', 'execution_id': eid, 'offset': 12, 'limit': 1},
                       {'operation': 'events', 'execution_id': 'agy-' + str(uuid.uuid4())},
                       {'operation': 'events', 'execution_id': eid, 'limit': 201},
                       {'operation': 'inputs', 'execution_id': eid},
                       {'operation': 'inputs', 'execution_id': eid, 'limit': 1},
                       {'operation': 'turn_reply', 'execution_id': eid, 'message_uuid': mid}):
            on_reader = reader.reply_bytes(reads.answer({'method': 'antigravity', 'params': dict(params)}))
            assert on_reader == _core_bytes(runtime, params), params
        whole = agy_reads.events_page(store.db, eid, 0, 200)['rows']  # R3's page, before the byte rule
        found, offset = [], 0
        while True:
            page = reads.answer({'method': 'antigravity', 'params': {
                'operation': 'events', 'execution_id': eid, 'offset': offset, 'limit': 200}})['result']
            size = len(json.dumps({'ok': True, 'result': page}, ensure_ascii=False, separators=(',', ':')).encode())
            assert page['rows'] and (size < 1024 * 1024 or len(page['rows']) == 1), size
            found += page['rows']
            if not page['has_more']:
                break
            offset = page['next_offset']
        assert found == whole and len(found) == 14
        assert any(MB2 <= len(json.dumps(row)) for row in found)  # the 2 MB row, whole
    finally:
        reads.db.close()
        store.db.close()


def test_card_computes_on_read_counts_a_card_computed_under_a_read(store, monkeypatch):
    """§7 T3's ``health.antigravity.card_computes_on_read``: 0 after every stored read; a card computed inside
    ``agy_reads.answer`` (a fault a read must never have) is counted, and the publisher's own computations are not."""
    runtime = Runtime(SimpleNamespace(store=store))
    record = _put(store)
    publish_cards(runtime)  # the publisher computes: not a read
    before = agy_reads.READ_COUNTS['card_computes_on_read']
    for operation, params in (('state', {'execution_id': record['execution_id']}), ('changes', {}),
                              ('select', {'by': 'role', 'value': 'worker'}), ('card', {'execution_id': record['execution_id']})):
        agy_reads.answer(store.db, operation, **params)
    assert runtime.health()['antigravity']['card_computes_on_read'] == before
    real = agy_reads.stored_state

    def computing_state(conn, execution_id):
        agy_reads.card_body(agy_reads.StoredRecords(conn), agy_reads.get(conn, 'execution', record['host_uuid']))
        return real(conn, execution_id)
    monkeypatch.setattr(agy_reads, 'stored_state', computing_state)
    agy_reads.answer(store.db, 'state', execution_id=record['execution_id'])
    assert runtime.health()['antigravity']['card_computes_on_read'] == before + 1


# ---------------------------------------------------------------------------------------------- held changes

def _bump(root, host_uuid):
    """A commit that changes one execution's version (a fixture writer beside the scratch core): its new version."""
    db = sqlite3.connect(root / 'host.sqlite3', timeout=5)
    try:
        with db:
            version = int(db.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0]) + 1
            db.execute("UPDATE agy_meta SET value=? WHERE key='version'", (str(version),))
            db.execute('UPDATE agy_versions SET version=? WHERE host_uuid=?', (version, host_uuid))
        return version
    finally:
        db.close()


def _changes(sock, **params):
    return call(sock, 'antigravity', operation='changes', **params)


def _settled_head(sock):
    since = 0
    while True:
        page = _changes(sock, since=since)
        if not page['has_more']:
            return page['version']
        since = page['version']


def _held(sock, params):
    """A held ``changes`` on its own connection: the open socket, once the Reader front holds it."""
    until(lambda: health(sock)['reader']['held'] == 0, timeout=10)  # the last hold's status has caught up
    held = socket_module.socket(socket_module.AF_UNIX)
    held.connect(str(sock))
    held.settimeout(30)
    held.sendall(framed({'method': 'antigravity', 'params': {'operation': 'changes', **params}}))
    until(lambda: health(sock)['reader']['held'] == 1, timeout=10)
    return held


def test_the_held_changes(tmp_path):
    root = tmp_path / 'state'
    facts = neon_fixture(root)
    sock, sid = tmp_path / 'h.sock', facts['manager']['host_uuid']
    start_host(root, sock, door=False, queries=1)
    try:
        until(lambda: health(sock)['antigravity']['backfill']['cards_pending'] == 0, timeout=30)
        head = _settled_head(sock)

        # Nothing changed: answered at hold_ms, no rows, complete through the store's version.
        started = time.monotonic()
        quiet = _changes(sock, since=head, hold_ms=700)
        assert 0.6 <= time.monotonic() - started < 3.0
        assert {key: value for key, value in quiet.items() if key != 'writer'} == {
            'store': quiet['store'], 'version': head, 'has_more': False, 'rows': []}
        assert set(quiet['writer']) >= {'tick_age_ms', 'stalled'}
        assert quiet['writer']['tick_age_ms'] >= 0 and quiet['writer']['stalled'] is False

        # A commit between the caller's last answer and its hold: answered at once.
        moved = _bump(root, sid)
        started = time.monotonic()
        early = _changes(sock, since=head, hold_ms=20_000)
        assert time.monotonic() - started < 1.5
        assert [row['host_uuid'] for row in early['rows']] == [sid] and early['version'] == moved
        assert not early['has_more']

        # A commit during the hold: the hold holds no worker and no read transaction, then answers that row.
        held = _held(sock, {'since': moved, 'hold_ms': 20_000})
        try:
            link = health(sock)['reader']
            assert link['running'] == 0 and not any(row.get('busy') for row in link['processes'])
            db = sqlite3.connect(root / 'host.sqlite3', timeout=5)
            try:
                assert db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0  # no reader pins the log
            finally:
                db.close()
            other = facts['on_socket'][1]['host_uuid']
            during = _bump(root, other)
            woke = time.monotonic()
            answer = json.loads(read_reply(held))
            assert time.monotonic() - woke < 2.0
            assert answer['ok'] and [row['host_uuid'] for row in answer['result']['rows']] == [other]
            assert answer['result']['version'] == during and not answer['result']['has_more']
        finally:
            held.close()

        # ids restrict what wakes it: a commit to another execution leaves it held until its own one.
        mine = facts['on_socket'][2]
        held = _held(sock, {'since': during, 'hold_ms': 20_000, 'ids': [mine['execution_id']]})
        try:
            _bump(root, sid)
            time.sleep(0.5)
            assert health(sock)['reader']['held'] == 1
            last = _bump(root, mine['host_uuid'])
            answer = json.loads(read_reply(held))
            assert [row['host_uuid'] for row in answer['result']['rows']] == [mine['host_uuid']]
            assert answer['result']['version'] == last
        finally:
            held.close()

        # Dropped on disconnect, by the existing machinery.
        gone = health(sock)['reader']['dropped']['gone']
        held = _held(sock, {'since': last, 'hold_ms': 20_000})
        held.close()
        until(lambda: health(sock)['reader']['held'] == 0 and health(sock)['reader']['dropped']['gone'] == gone + 1,
              timeout=10)
    finally:
        stop_host(sock)


# ------------------------------------------------------------------------- §5.9: the Claude card row's currency

FIVE = {'version', 'record_rowid', 'session_rowid', 'resident', 'settled_at'}


def test_claude_card_rows_carry_their_currency_flat(tmp_path, monkeypatch):
    """§5.9 (rev 13): every Claude card row the Catalog answers as a card (``changes``, ``live`` and ``inventory``
    pages, and ``session``'s stored card) is the stored body with five keys added flat; ``session_rowid`` comes from
    the paging query's join, never a record read per row; an old client reads the row as the body it always was."""
    import test_claude_catalog_v1 as base
    from claude_headless.catalog import v1
    host, _, _ = base.build(tmp_path, 7, n=60)
    try:
        db = host.store.db

        def rowid(sid):
            return db.execute('SELECT rowid FROM sessions WHERE sid=?', (sid,)).fetchone()[0]

        def body(sid):
            return json.loads(db.execute('SELECT card FROM cards WHERE sid=?', (sid,)).fetchone()[0])

        reads, real = [], v1.stored_record
        monkeypatch.setattr(v1, 'stored_record', lambda conn, sid, **kw: reads.append(sid) or real(conn, sid, **kw))
        pages = {'changes': base.ask(host, 'changes', {'since': 0, 'fields': 'card', 'limit': 500})['rows'],
                 'live': base.ask(host, 'live', {'fields': 'card'})['rows'],
                 'inventory': base.ask(host, 'inventory', {'by': 'role', 'value': 'worker'})['rows']}
        assert reads == []  # the card pages read no record per row
        for name, rows in pages.items():
            assert rows, name
            for row in rows:
                sid = row['id'][3:]
                assert FIVE <= set(row) and 'card' not in row, name
                assert row['session_rowid'] == rowid(sid) == row['record_rowid']  # current: the card is its record's
                assert {key: value for key, value in row.items() if key not in FIVE} == body(sid)  # the old reading
                assert not FIVE & set(body(sid))  # added at answer time: the stored body does not change
        sid = pages['changes'][0]['id'][3:]
        session = base.ask(host, 'session', {'id': 'cc-' + sid})['row']
        assert FIVE <= set(session) and session['session_rowid'] == rowid(sid) == session['record_rowid']
        # The record rewritten after its card (a new rowid the card has not seen): behind its record.
        db.execute('UPDATE sessions SET rowid=(SELECT MAX(rowid) + 1 FROM sessions) WHERE sid=?', (sid,))
        db.commit()
        moved = rowid(sid)
        for row in (base.ask(host, 'session', {'id': 'cc-' + sid})['row'],
                    next(r for r in base.ask(host, 'changes', {'since': 0, 'limit': 500})['rows']
                         if r['id'] == 'cc-' + sid)):
            assert row['session_rowid'] == moved != row['record_rowid']
    finally:
        host.store.db.close()
        os.close(host.host_lock)


# ------------------------------------------------------------------ R4 rev 13: delivery & NEON_READER_OPERATIONS pin

def test_every_neon_reader_operation_has_an_agy_reads_answer_branch(tmp_path):
    """WorkOrder [ap:B3ZNMJ] point 3 pin: every member of ``reader.NEON_READER_OPERATIONS`` has a working branch in
    ``agy_reads.answer`` (and core dispatch), so no routed operation can raise ``not a stored Antigravity read``."""
    from test_agy_kept_order import put_native, put_receipt, simple
    assert reader.NEON_READER_OPERATIONS - {'receipt'} <= set(agy_reads.OPERATIONS)
    root = tmp_path / 'pin-state'
    store = Store(root)
    reads = reader._Reads(root, {'root': str(root)})
    try:
        kept = simple(store)
        kept['run_dir'] = str(root / 'native' / kept['host_uuid'])
        store.agy_put('execution', kept['host_uuid'], kept)
        put_native(store, kept, 10, 'step text')
        mid = put_receipt(store, kept, accepted_at=40.0, consumption_step=6)
        sid, eid = kept['host_uuid'], kept['execution_id']
        store.agy_put('result', sid, {'result_id': 'result-001', 'required': True, 'state': 'delivered',
                                      'proof': {'accepted': True, 'delivered': True}}, 'result-001')
        runtime = Runtime(SimpleNamespace(store=store))
        publish_cards(runtime)

        # Even bare calls (empty params) must never fall through to "not a stored Antigravity read".
        for operation in sorted(reader.NEON_READER_OPERATIONS):
            try:
                agy_reads.answer(store.db, operation)
            except Exception as error:
                assert str(error) != 'not a stored Antigravity read', operation

        # Valid calls for every single NEON_READER_OPERATIONS member must work on both Reader and core identically.
        samples = {
            'state': {'execution_id': eid},
            'card': {'execution_id': eid},
            'list': {'execution_ids': [eid]},
            'changes': {'since': 0},
            'select': {'by': 'execution_id', 'value': eid},
            'inputs': {'execution_id': eid},
            'events': {'execution_id': eid},
            'tool_step': {'execution_id': eid, 'native_session_id': kept['native_session_id'],
                          'step_index': 999999, 'block': 0},
            'turn_reply': {'execution_id': eid, 'message_uuid': mid},
            'receipt': {'execution_id': eid, 'message_uuid': mid},
            'resolve': {'prefix': sid[:8]},
            'delivery': {'execution_id': eid},
            'export_original': {'execution_id': eid, 'part': 'records'},
        }
        assert set(samples) == set(reader.NEON_READER_OPERATIONS)
        for operation, params in samples.items():
            full = {'operation': operation, **params}
            on_core = _core_bytes(runtime, full)
            on_reader = reader.reply_bytes(reads.answer({'method': 'antigravity', 'params': dict(full)}))
            assert on_reader == on_core, (operation, on_reader[:300], on_core[:300])
            decoded = json.loads(on_reader[8:])
            assert decoded.get('error') != 'ValueError: not a stored Antigravity read', operation
            if operation != 'tool_step':
                assert decoded['ok'] is True, (operation, decoded)
    finally:
        reads.db.close()
        store.db.close()


def test_delivery_pages_in_result_id_order_and_enforces_bounds(tmp_path, monkeypatch):
    """P1 §5.8 / §6 R4 rev 13: ``delivery`` pages 250 stored ``result`` records 100 at a time in ``result_id`` order
    with exact stored ``{result_id, required, state, proof}`` fields, 1 MiB byte bound (at least one row),
    ``limit > 100`` -> ``limit_too_large``, unknown id -> None, advertised in ``antigravity_operations``,
    Reader == core, zero ``Delivery.report`` / card computation on read, and ``oc_agy.wait_summary`` shows proofs."""
    import oc_agy
    from claude_headless.agy_delivery import Delivery

    root = tmp_path / 'delivery-state'
    store = Store(root)
    reads = reader._Reads(root, {'root': str(root)})
    try:
        runtime = Runtime(SimpleNamespace(store=store))
        assert 'delivery' in runtime.health()['antigravity_operations']

        record = _put(store, socket='[ap:DELIV]', role='worker')
        sid, eid = record['host_uuid'], record['execution_id']
        empty = _put(store, socket='[ap:EMPTY]', role='worker')

        # Insert 250 results in reverse order to prove primary-key result_id ordering.
        expected = []
        for idx in reversed(range(250)):
            rid = f'result-{idx:03d}'
            state = 'retained' if idx >= 200 else 'delivered'
            proof = None if idx == 0 else {
                'accepted': True,
                'delivered': state == 'delivered',
                'intervening_checkpoint': False,
                'next_invocation': {'cursor': f'native:{idx}', 'step_index': idx, 'model': 'gemini-4-neon'},
            }
            item = {
                'result_id': rid,
                'required': idx % 5 != 0 or idx >= 200,
                'state': state,
                'proof': proof,
                'artifact_path': f'/retained/{rid}/original.bin',
                'tool_args': {'secret': 'omitted'},
            }
            if idx == 0:
                item.pop('proof')  # absent proof in stored body reads as None
            store.agy_put('result', sid, item, rid)
        for idx in range(250):
            rid = f'result-{idx:03d}'
            state = 'retained' if idx >= 200 else 'delivered'
            expected.append({
                'result_id': rid,
                'required': idx % 5 != 0 or idx >= 200,
                'state': state,
                'proof': None if idx == 0 else {
                    'accepted': True,
                    'delivered': state == 'delivered',
                    'intervening_checkpoint': False,
                    'next_invocation': {'cursor': f'native:{idx}', 'step_index': idx, 'model': 'gemini-4-neon'},
                },
            })
        publish_cards(runtime)

        # Verify SQLite uses the primary key range (no table scan or temp B-tree).
        plan = ' '.join(str(row[-1]) for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT record_key, body FROM agy_records "
            "WHERE kind='result' AND host_uuid=? AND record_key>? ORDER BY record_key LIMIT ?",
            (sid, 'result-099', 101)))
        assert 'SEARCH' in plan and 'SCAN' not in plan and 'TEMP B-TREE' not in plan, plan

        # N1 / §5.7: Delivery.report and card computation must NEVER run on a delivery read.
        def forbidden_report(self, *args, **kwargs):
            raise AssertionError('N1 violation: delivery read called Delivery.report')
        monkeypatch.setattr(Delivery, 'report', forbidden_report)
        computes_before = agy_reads.READ_COUNTS['card_computes_on_read']

        pages, cursor = [], {}
        while True:
            params = {'operation': 'delivery', 'execution_id': eid, **cursor}
            on_core = _core_bytes(runtime, params)
            on_reader = reader.reply_bytes(reads.answer({'method': 'antigravity', 'params': dict(params)}))
            assert on_reader == on_core
            envelope = json.loads(on_reader[8:])
            assert envelope['ok'] is True
            page = envelope['result']
            pages.append(page)
            if not page['has_more']:
                break
            cursor = {'after': page['next_after']}

        assert [len(p['results']) for p in pages] == [100, 100, 50]
        assert [p['has_more'] for p in pages] == [True, True, False]
        assert [p['next_after'] for p in pages] == ['result-099', 'result-199', None]
        assert all(p['version'] == store.agy_version() for p in pages)
        flat = [row for p in pages for row in p['results']]
        assert flat == expected
        assert all(set(row) == {'result_id', 'required', 'state', 'proof'} for row in flat)
        assert agy_reads.READ_COUNTS['card_computes_on_read'] == computes_before

        # Unknown id -> None; empty execution -> empty page; limit=100 ok; limit>100 -> limit_too_large.
        unknown_id = 'agy-' + str(uuid.uuid4())
        assert agy_reads.answer(store.db, 'delivery', execution_id=unknown_id) is None
        assert _core_bytes(runtime, {'operation': 'delivery', 'execution_id': unknown_id}) == reader.reply_bytes(
            reads.answer({'method': 'antigravity', 'params': {'operation': 'delivery', 'execution_id': unknown_id}}))
        assert agy_reads.answer(store.db, 'delivery', execution_id=empty['execution_id']) == {
            'results': [], 'has_more': False, 'next_after': None, 'version': store.agy_version()}
        assert len(agy_reads.answer(store.db, 'delivery', execution_id=eid, limit=100)['results']) == 100
        for too_large in (101, 200, 201):
            assert _code(lambda lim=too_large: agy_reads.answer(
                store.db, 'delivery', execution_id=eid, limit=lim)) == 'limit_too_large'
            params = {'operation': 'delivery', 'execution_id': eid, 'limit': too_large}
            assert _core_bytes(runtime, params) == reader.reply_bytes(
                reads.answer({'method': 'antigravity', 'params': dict(params)}))
        for bad_limit in (0, -1, True, '10'):
            with pytest.raises(ValueError) as raised:
                agy_reads.answer(store.db, 'delivery', execution_id=eid, limit=bad_limit)
            assert error_code(raised.value) is None
        with pytest.raises(ValueError):
            agy_reads.answer(store.db, 'delivery', execution_id=eid, after=123)

        # 1 MiB byte bound (at least one row): three 600 KiB proofs + one 2 MiB proof.
        big = _put(store, socket='[ap:BIGDELIV]', role='worker')
        bsid, beid = big['host_uuid'], big['execution_id']
        for idx, blob_size in enumerate((600 * 1024, 600 * 1024, MB2, 600 * 1024)):
            rid = f'big-{idx:02d}'
            store.agy_put('result', bsid, {
                'result_id': rid, 'required': True, 'state': 'delivered',
                'proof': {'accepted': True, 'delivered': True, 'blob': 'p' * blob_size},
            }, rid)
        big_pages, cursor = [], {}
        while True:
            page = agy_reads.answer(store.db, 'delivery', execution_id=beid, **cursor)
            size = len(json.dumps({'ok': True, 'result': page}, ensure_ascii=False, separators=(',', ':')).encode())
            assert page['results'] and (size < 1024 * 1024 or len(page['results']) == 1), size
            big_pages.append(page)
            if not page['has_more']:
                break
            cursor = {'after': page['next_after']}
        assert [len(p['results']) for p in big_pages] == [1, 1, 1, 1]
        assert [p['results'][0]['result_id'] for p in big_pages] == ['big-00', 'big-01', 'big-02', 'big-03']
        assert len(big_pages[2]['results'][0]['proof']['blob']) == MB2

        # End-to-end oc_agy.wait_summary against the real advertised host adapter shows per-result proofs.
        class Adapter:
            health = runtime.health()

            def call(self, method, **params):
                env = reads.answer({'method': method, 'params': params})
                assert env['ok'], env
                return env['result']

        state = agy_reads.answer(store.db, 'state', execution_id=eid)
        summary = '\n'.join(oc_agy.wait_summary(state, socket_collection='checked', host=Adapter()))
        assert 'delivery result sample: showing 3 of 250' in summary
        assert 'result_id result-200 · state retained · required true' in summary
        assert 'proof: accepted true · delivered false · intervening_checkpoint false' in summary
        assert 'historical consuming invocation: cursor native:200 · step_index 200 · model gemini-4-neon' in summary
    finally:
        reads.db.close()
        store.db.close()
