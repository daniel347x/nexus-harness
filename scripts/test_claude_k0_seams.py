"""K0, the seams commit (contract rev 1 [ap:HHYXMF] §10): behaviour-neutral hooks every line builds on.

The moved rules are the old names' own objects; the store's two hooks run inside the record's transaction and after
its commit or rollback; health merges health_parts; serve starts and stops serve_parts; the front door and the
metrics hooks sit around dispatch; launch calls catalog.check_launch once; the client's question helpers answer the
old way through v1. Offline: in-process hosts on private sockets, no session launched.
"""
import asyncio
import json
import os
import sqlite3
import time

import pytest

from claude_headless import agenda, catalog, client, frontdoor, metrics, reader
from claude_headless import collection, host as host_module
from claude_headless.catalog import QuestionRefused, rules
from claude_headless.client import Client
from claude_headless.host import Host, list_view
from claude_headless.store import Store


async def auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}


def builder(run_dir, **kwargs):
    raise AssertionError('no session is launched in these tests')


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(.01)
    await asyncio.wait_for(poll(), 30)  # fixture budget only


async def serving(tmp_path, before_serve=None):
    host = Host(tmp_path / 'state', tmp_path / 'h.sock', launch_builder=builder, auth_check=auth)
    if before_serve:
        before_serve(host)
    task = asyncio.create_task(host.serve())
    await until(lambda: host.socket_path.exists())
    return host, task


async def stop(host, task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    host.store.db.close()
    os.close(host.host_lock)


def test_moved_rules_are_the_old_names():
    import oc_backend
    assert host_module.list_live is rules.is_live and host_module.list_kept_regardless_of_age is rules.is_kept
    assert host_module.list_recency is rules.recency and host_module.list_program is rules.program_of
    import oc_claude
    assert oc_backend.seat_busy is rules.is_busy and oc_claude.session_row is rules.card_of

    class Session:
        record = {'generation': 2, 'launch': {'collector_envelope': {'eligible': True}},
                  'native_effective_settings': {}, 'native_effective_settings_generation': 1}
        generation = 3
    # The session's own generation decides, exactly as before the move.
    assert collection.collection_refusal(Session()) == rules.collection_refusal(Session.record, 3)
    assert 'no native effective-settings readback' in collection.collection_refusal(Session())
    # Every K0 stub is written (line A socket_core, model_key, quota_group, summary_of; line E start_settled): a
    # record whose owner is not proved gone is unsettled, a plain exited one settled.
    assert rules.start_settled({}) is False and rules.start_settled({'owner': 'gone', 'state': 'exited'}) is True


def test_catalog_stubs_and_empty_modules():
    assert catalog.attach(object()) is None and catalog.check_launch(object(), {}) is None
    for module in (metrics, frontdoor, reader, agenda):
        assert callable(module.attach)  # each line fills its own module; K0 only fixes the seam
    # Line A wrote the questions and v1 (test_claude_catalog_*.py prove them); a stand-in host still attaches nothing.
    assert issubclass(QuestionRefused, ValueError)


def test_store_hooks_run_inside_the_transaction_and_after_commit_or_rollback(tmp_path):
    store = Store(tmp_path / 'state')
    calls = []
    store.record_hook = lambda sid, record, text: calls.append(('record', sid, store.db.in_transaction,
                                                                json.loads(text) == record))
    store.commit_hook = lambda committed: calls.append(('commit', committed, store.db.in_transaction))
    store.put('sessions', 'a', {'native_uuid': 'a', 'n': 1})          # the unbatched record write
    with store.batch():
        store.put('sessions', 'b', {'native_uuid': 'b', 'n': 2})      # the batch's commit loop
    with pytest.raises(RuntimeError):
        with store.batch():
            store.put('sessions', 'c', {'native_uuid': 'c'})
            raise RuntimeError('rolled back')
    assert calls == [('record', 'a', True, True), ('commit', True, False),
                     ('record', 'b', True, True), ('commit', True, False), ('commit', False, False)]
    assert store.get('sessions', 'c') is None
    store.record_hook = store.commit_hook = None
    store.put('sessions', 'd', {'native_uuid': 'd'})  # no hook: exactly as before
    store.db.close()


def test_host_hooks_health_parts_serve_parts_metrics_and_front_door(tmp_path):
    events = []

    class Part:
        async def start(self):
            events.append('start')

        async def stop(self):
            events.append('stop')

    class Metrics:
        def begin(self, packet):
            events.append(('begin', packet.get('method')))
            return packet.get('method')

        def end(self, token, reply, ok):
            events.append(('end', token, type(reply) is int and reply > 0, ok))

        def release(self):
            events.append('release')

    class Door:
        def take(self, packet, reader_, writer):
            if packet.get('method') != 'taken':
                return False
            writer.write(b'\x00' * 8)  # an empty, valid-length packet: the door answered it itself
            return True

    def attach(host):
        host.health_parts.clear(), host.serve_parts.clear()  # only this test's doubles, whatever lines attached
        host.health_parts.append(lambda: {'k0_part': 1})
        host.serve_parts.append(Part())
        host.metrics, host.frontdoor = Metrics(), Door()

    async def run():
        host, task = await serving(tmp_path, attach)
        try:
            assert events == ['start']
            health = await Client(host.socket_path).acall('health')
            assert health['k0_part'] == 1 and health['protocol_version'] == 1
            with pytest.raises(Exception):
                await Client(host.socket_path).acall('no-such-verb')
            with pytest.raises(Exception):
                await Client(host.socket_path).acall('taken')  # zero-length reply: not a JSON envelope
        finally:
            await stop(host, task)
    asyncio.run(run())
    assert events[:5] == ['start', ('begin', 'health'), ('end', 'health', True, True), 'release',
                          ('begin', 'no-such-verb')]
    assert ('end', 'no-such-verb', True, False) in events and 'stop' in events
    assert ('begin', 'taken') not in events  # the door took it before any timing or dispatch


def test_launch_calls_check_launch_once_inside_the_launch_lock(tmp_path, monkeypatch):
    seen = []

    def check(host, params):
        seen.append((host.launch_lock.locked(), params))
        raise RuntimeError('refused by the test before any write')
    monkeypatch.setattr(catalog, 'check_launch', check)

    async def run():
        host = Host(tmp_path / 'state', tmp_path / 'h.sock', launch_builder=builder, auth_check=auth)
        try:
            with pytest.raises(RuntimeError, match='refused by the test'):
                await host.launch(native_uuid='0' * 8 + '-0000-4000-8000-' + '0' * 12, cwd=str(tmp_path),
                                  model='haiku', effort='low', system_prompt='x', role='worker',
                                  socket_handle='[ap:ABCDEF]', preconditions={'socket_idle': '[ap:ABCDEF]'})
            assert host.store.get('sessions', '00000000-0000-4000-8000-000000000000') is None
        finally:
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(run())
    assert len(seen) == 1 and seen[0][0] is True
    assert seen[0][1]['preconditions'] == {'socket_idle': '[ap:ABCDEF]'} and seen[0][1]['role'] == 'worker'


def fake_host(records):
    """A v1 call adapter over records: the host's own list_view, state and the small reads."""
    from claude_headless.errors import EXECUTION_NOT_FOUND, UNKNOWN_METHOD
    by_id = {r['execution_id']: r for r in records}

    def call(method, **params):
        if method == 'list':
            return list_view(records, params, now=time.time())
        if method == 'state':
            if params['execution_id'] not in by_id:
                raise client.HostError('ValueError: unknown exact execution ID', code=EXECUTION_NOT_FOUND)
            return {**by_id[params['execution_id']], 'last_synthetic_result': None}
        if method == 'recoveries':
            return [{'recovery_id': 'r1', 'status': 'scheduled'}]
        if method == 'receipt':
            return {'mid': params['message_uuid'], 'status': 'accepted'}
        if method in client.QUESTIONS:
            raise client.HostError('ValueError: unknown method', code=UNKNOWN_METHOD)  # an old host's exact refusal (ruling 56)
        raise AssertionError(method)
    return call


def record(n, **fields):
    sid = f'{n:08x}-0000-4000-8000-000000000000'
    now = time.time()
    return {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'role': 'worker', 'state': 'exited', 'owner': 'gone',
            'program': '[ap:PROG01]', 'socket': '[ap:SOCK01]', 'parent': None, 'labels': {'title': f't{n}'},
            'last_activity_at': now - n * 3600, 'generation': 1, **fields}


def test_client_question_helpers_answer_the_old_way():
    rows = [record(1, owner='host', state='ready', native_session_state='running', pending_recovery='r1',
                   last_input_uuid='m1'),
            record(2, role='Manager', owner='host', state='ready'),
            record(3, socket='[ap:OTHER1]', archived={'at': 1}),
            record(400, labels={'title': 'old'})]
    call = fake_host(rows)
    one = client.ask_session(call, rows[0]['execution_id'], fields='record', include=('recovery', 'last_receipt'))
    assert one['row']['native_uuid'] == rows[0]['native_uuid'] and one['version'] is None and one['fallback']
    assert one['recovery']['recovery_id'] == 'r1' and one['last_receipt']['mid'] == 'm1'
    assert client.ask_session(call, 'cc-' + 'f' * 8 + '-0000-4000-8000-000000000000', fields='record')['row'] is None
    live = client.ask_live(call, fields='record')
    assert {r['execution_id'] for r in live['rows']} == {rows[0]['execution_id'], rows[1]['execution_id']}
    assert [r['role'] for r in client.ask_live(call, fields='summary', role='Manager')['rows']] == ['Manager']
    assert all(r.get('summary') for r in client.ask_live(call, fields='summary')['rows'])
    by_socket = client.ask_inventory(call, 'socket', '[ap:OTHER1]', fields='record')['rows']
    assert [r['native_uuid'] for r in by_socket] == [rows[2]['native_uuid']]
    assert len(client.ask_inventory(call, 'program', 'PROG01', fields='record')['rows']) == 4
    assert [r['native_uuid'] for r in client.ask_inventory(call, 'title', 'old', fields='record')['rows']] == [
        rows[3]['native_uuid']]
    window = client.ask_inventory(call, 'window', 2 * 86400, fields='record')['rows']
    assert {r['native_uuid'] for r in window} == {rows[0]['native_uuid'], rows[1]['native_uuid']}  # no tombstone
    newest = client.ask_inventory(call, 'program', 'PROG01', fields='record', newest=2)['rows']
    assert [r['native_uuid'] for r in newest] == [rows[0]['native_uuid'], rows[1]['native_uuid']]
    prefix = client.ask_inventory(call, 'prefix', rows[2]['native_uuid'][:8], fields='record')['rows']
    assert [r['native_uuid'] for r in prefix] == [rows[2]['native_uuid']]
    assert len(client.ask_changes(call, 0, fields='record')['rows']) == 4
    assert client.ask_quota(call)['stored'] and client.ask_quota(call)['annual'] is None
    cards = client.ask_live(call)['rows']  # the default: card rows, the same rule line A's cards use
    assert cards == sorted((rules.card_of(r) for r in rows[:2]), key=lambda row: row['id'])
    assert cards[0]['busy'] is True and cards[0]['backend'] == 'claude'
    facts = client.ask_seat_facts(call, '[ap:SOCK01]', title='old')
    assert [row['id'] for row in facts['busy_on_socket']] == [rows[0]['execution_id']]  # the Manager never counts
    assert facts['seats_busy'] == 1 and [row['id'] for row in facts['title_taken']] == [rows[3]['execution_id']]
    assert facts['version'] is None and facts['fallback'] and facts['quota']['stored']


@pytest.mark.parametrize('ask, args, kwargs', [
    (client.ask_session, ('cc-x',), {'fields': 'everything'}),
    (client.ask_session, ('cc-x',), {'include': ('all',)}),
    (client.ask_live, (), {'cursor': 'next'}),
    (client.ask_inventory, ('colour', 'red'), {}),
    (client.ask_inventory, ('all',), {}),
    (client.ask_inventory, ('ids', []), {}),
    (client.ask_inventory, ('prefix', 'abc'), {}),
    (client.ask_inventory, ('role', 'worker'), {'newest': 501}),
    (client.ask_changes, ('7',), {}),
    (client.ask_changes, (0,), {'role': 'worker', 'socket': 'x'}),
    (client.ask_quota, (), {'annual': {'label': 'x'}}),
    (client.ask_seat_facts, ('',), {}),
])
def test_client_question_helpers_refuse_what_the_question_refuses(ask, args, kwargs):
    from claude_headless.errors import UNKNOWN_METHOD

    def old_host(method, **params):  # an old host refuses the question verb itself (ruling 56); no v1 read happens
        if method in client.QUESTIONS:
            raise client.HostError('ValueError: unknown method', code=UNKNOWN_METHOD)
        pytest.fail('a refusal reads nothing')
    with pytest.raises(QuestionRefused):
        ask(old_host, *args, **kwargs)


def test_serve_parts_start_before_the_socket_binds_and_stop_after_it_closes(tmp_path):
    """Clarification 20 of [ap:BQKQDF]: the Reader must already answer when the start's readiness proof asks `list`."""
    seen = []

    class Part:
        def __init__(self, host):
            self.host = host

        async def start(self):
            seen.append(('start', self.host.server is None and not self.host.socket_path.exists()))

        async def stop(self):
            seen.append(('stop', self.host.server is not None and not self.host.server.is_serving()))

    def attach(host):
        host.serve_parts.append(Part(host))

    async def run():
        host, task = await serving(tmp_path, attach)
        await stop(host, task)
    asyncio.run(run())
    assert ('start', True) in seen and ('stop', True) in seen
