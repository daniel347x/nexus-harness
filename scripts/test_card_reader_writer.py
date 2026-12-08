"""H2.1-wire of P2 [ap:DSXMTG]: Catalog card1, flat currency and the Reader's shared core tick.

Only fixture stores and scratch hosts are used. The stalled-core control stops the exact scratch core, not its
door or Readers: their answers must continue, with a writer older than ten seconds, without a store write.
"""
import copy
import json
import os
import signal
import time
from types import SimpleNamespace

import pytest

import session_card as sc
from claude_headless import card_writer, reader
from claude_headless.catalog import cards, questions, rules, v1
from claude_headless.host import Host
from claude_headless.store import Store
from test_card_writer import BASE, CC
from test_claude_catalog_v1 import auth, builder
from test_claude_reader_kit import call, descriptors, exchange, start_host, stop_host, until


def _host(root):
    return Host(root, root.parent / 'card.sock', launch_builder=builder, auth_check=auth)


def _close(host):
    host.store.db.close()
    os.close(host.host_lock)


def _record():
    return {**copy.deepcopy(BASE), 'native_uuid': CC[3:], 'owner': 'gone', 'state': 'exited'}


def _neon_fixture(root):
    from claude_headless.antigravity import Runtime
    from test_agy_feed import execution
    from test_agy_runtime import publish_cards
    store = Store(root)
    try:
        records = [execution(socket='[ap:SOCK]', last_input_uuid='fixture input') for _ in range(3)]
        for record in records:
            record['run_dir'] = str(root / 'native' / record['host_uuid'])
            store.agy_put('execution', record['host_uuid'], record)
        publish_cards(Runtime(SimpleNamespace(store=store)))
        return {'on_socket': records, 'version': store.agy_version()}
    finally:
        store.db.close()


def test_core_page_is_memory_only_and_uses_the_store_stall_bound():
    page = reader.CorePage()
    other = reader.CorePage(page.fd)
    try:
        page.write(tick_mono_ns=1_000_000_000, tick_wall_ms=1234)
        assert other.read() == {'tick_mono_ns': 1_000_000_000, 'tick_wall_ms': 1234, 'ticks': 1}
        assert other.writer('host_claude', now_ns=11_000_000_000) == {
            'tick_age_ms': 10000.0, 'stalled': False}
        assert other.writer('host_neon', now_ns=11_001_000_000) == {
            'tick_age_ms': 10001.0, 'stalled': True}
        assert other.writer('engine', now_ns=11_001_000_000)['stalled'] is False
        assert other.writer('engine', now_ns=31_001_000_000)['stalled'] is True
        page.write(tick_mono_ns=32_000_000_000, tick_wall_ms=3333)
        assert other.read()['ticks'] == 2
        assert other.writer('host_neon', now_ns=32_000_000_000)['tick_age_ms'] == 0
        assert os.fstat(page.fd).st_size == reader.PAGE_BYTES
    finally:
        other.close()
        page.close()


def test_catalog_flat_currency_and_stored_adapter_are_the_same_card(tmp_path, monkeypatch):
    host = _host(tmp_path / 'state')
    try:
        record = _record()
        host.store.put('sessions', CC[3:], record)
        head = host.catalog.answer('changes', {'since': 0, 'fields': 'card'})
        flat = head['rows'][0]
        assert cards.CARD_FORMAT == 3
        assert flat['card1']['format'] == 'card/1'
        stored = dict(host.store.db.execute(
            'SELECT c.*, s.rowid AS session_rowid FROM cards c JOIN sessions s ON s.sid=c.sid').fetchone())
        assert set(questions.CURRENCY) <= flat.keys() and 'card' not in flat
        assert flat['session_rowid'] == stored['session_rowid'] == flat['record_rowid']
        assert sc.from_claude_row(flat, store_identity=head['store']) == sc.from_claude_row(
            stored, store_identity=head['store'])
        assert host.catalog.answer('session', {'id': CC})['row'] == flat
        # The old resident client still reads a body, never a card wrapper. Unknown additive fields are ignored.
        assert {key: flat[key] for key in rules.card_of(record)} == rules.card_of(record)

        def no_record_read(*args, **kwargs):
            raise AssertionError('a card page read a session record per row')

        monkeypatch.setattr(v1, 'stored_record', no_record_read)
        assert host.catalog.answer('changes', {'since': 0})['rows'] == [flat]
        host.catalog.answer('live', {})
        monkeypatch.undo()
        # An external writer rewrites the record without staging its card. The join must see the current rowid.
        host.store.db.execute('INSERT OR REPLACE INTO sessions(sid,record) VALUES (?,?)',
                              (CC[3:], json.dumps({**record, 'last_activity_at': 12345})))
        host.store.db.commit()
        stale = host.catalog.answer('changes', {'since': 0})['rows'][0]
        assert stale['record_rowid'] != stale['session_rowid']
        read = sc.from_claude_row(stale, store_identity=head['store'])
        assert read['writer']['behind'] is True and sc.phase(read) == 'unknown'
    finally:
        _close(host)


def test_activity_only_updates_publish_one_card_each(tmp_path):
    """P2 §3.5 maps last activity into the card's boundary fact; quantify the cost without a coalescing change."""
    host = _host(tmp_path / 'state')
    try:
        record = {**copy.deepcopy(BASE), 'native_uuid': CC[3:]}
        host.store.put('sessions', CC[3:], record)
        before = host.catalog.version
        for number in range(10):
            host.store.put('sessions', CC[3:], {**record, 'last_activity_at': 1796610001.0 + number})
        assert host.catalog.version - before == 10
        print('Activity-only fixture: 10 updates, 10 card writes; 1 card write per update')
    finally:
        _close(host)


def test_format_three_restages_once_in_background(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    old_derive = cards.derive

    def open_catalog():
        # Isolate a format restage from Host's independent adoption and migration record writes.
        store = Store(root)
        host = SimpleNamespace(store=store, sessions={}, monotonic=time.monotonic, collection_threshold=10800,
                               list_cursor_scope='fixture', health_parts=[], serve_parts=[],
                               supervisor=SimpleNamespace(clock=time.time, attention_for=lambda sid: []))
        host.catalog = cards.Cards(host)
        return host

    def legacy_derive(record, live):
        columns, body = old_derive(record, live)
        body.pop('card1', None)
        return columns, body

    with monkeypatch.context() as old:
        old.setattr(cards, 'DERIVATION', f'{rules.RULES_VERSION}.2')
        old.setattr(cards, 'derive', legacy_derive)
        host = open_catalog()
        try:
            for index in range(17):
                record = _record()
                sid = f'00000000-0000-4000-8000-{index:012x}'
                record.update(native_uuid=sid, execution_id='cc-' + sid)
                host.store.put('sessions', sid, record)
            host.catalog.run_pending()
        finally:
            host.store.db.close()
    host = open_catalog()
    try:
        assert host.catalog.serving()
        assert [work['kind'] for work in host.catalog.work] == ['restage']
        assert all('card1' not in json.loads(row[0]) for row in host.store.db.execute('SELECT card FROM cards'))
        assert host.catalog.run_pending()
        assert sum('card1' in json.loads(row[0]) for row in host.store.db.execute('SELECT card FROM cards')) == 17
    finally:
        host.store.db.close()
    host = open_catalog()
    try:
        assert not host.catalog.work
    finally:
        host.store.db.close()


def test_reader_adds_writer_after_the_durability_fence(tmp_path, monkeypatch):
    from claude_headless import syncer
    root = tmp_path / 'state'
    facts = _neon_fixture(root)
    page = reader.CorePage()
    reads = reader._Reads(root, {'core_page_fd': page.fd})
    try:
        page.write()
        fake_fence = ('run-42', (1, 4096, b'\x00' * 8))
        monkeypatch.setattr(syncer, 'reader_fence', lambda *args: fake_fence)
        card_packet = {'method': 'antigravity', 'params': {
            'operation': 'card', 'execution_id': facts['on_socket'][0]['execution_id']}}
        response, fence = reads.answer(card_packet, with_fence=True)
        assert response['ok'] and fence == fake_fence and not reads.db.in_transaction
        assert 'writer' not in response['result']['card']
        assert 'writer' not in response['result']['card']['card1']
        # Core stalls after the worker answered and before the Reader front releases the fence (part 1 R8).
        page.write(tick_mono_ns=time.monotonic_ns() - 10_100_000_000)
        decorated = reader.decorate_writer(page, card_packet, response['result'])
        body = decorated['card']
        assert body['writer']['stalled'] is True
        assert body['card1']['writer'] == body['writer']
        adapted = sc.from_neon_body(body, version=decorated['version'],
                                   card_version=decorated['card_version'], card_pending=False,
                                   store_identity=decorated['store'])
        assert adapted['writer']['stalled'] is True and sc.phase(adapted) == 'unknown'
        changes_packet = {'method': 'antigravity', 'params': {'operation': 'changes', 'since': facts['version']}}
        empty_resp, empty_fence = reads.answer(changes_packet, with_fence=True)
        assert empty_resp['ok'] and empty_fence == fake_fence and 'writer' not in empty_resp['result']
        empty = reader.decorate_writer(page, changes_packet, empty_resp['result'])
        assert empty['rows'] == [] and empty['writer']['stalled'] is True
    finally:
        reads.db.close()
        page.close()


@pytest.mark.parametrize('runtime', ['claude', 'neon'])
def test_every_reader_card_surface_carries_writer(tmp_path, runtime):
    root = tmp_path / 'state'
    if runtime == 'neon':
        facts = _neon_fixture(root)
        packets = [{'method': 'antigravity', 'params': params} for params in (
            {'operation': 'card', 'execution_id': facts['on_socket'][0]['execution_id']},
            {'operation': 'changes', 'since': 0},
            {'operation': 'select', 'by': 'role', 'value': 'worker'},
            {'operation': 'list', 'socket': '[ap:SOCK]'})]
    else:
        host = _host(root)
        try:
            host.store.put('sessions', CC[3:], _record())
        finally:
            _close(host)
        packets = [{'method': method, 'params': params} for method, params in (
            ('session', {'id': CC}), ('live', {}), ('inventory', {'by': 'ids', 'value': [CC]}),
            ('changes', {'since': 0, 'fields': 'card'}))]
    page = reader.CorePage()
    reads = reader._Reads(root, {'core_page_fd': page.fd})
    page.write()
    try:
        for packet in packets:
            result = reads.answer(packet)
            assert result['ok'], result
            result = result['result']
            bodies = ([result['card']] if runtime == 'neon' and 'card' in result else
                      [result['row']] if 'row' in result else result['rows'])
            for body in bodies:
                if 'card1' in body:
                    assert body['writer']['stalled'] is False
                    assert body['card1']['writer'] == body['writer']
                else:
                    assert 'writer' not in body
            if packet['params'].get('operation', packet['method']) == 'changes':
                assert result['writer']['stalled'] is False
        # Answer decoration is never persisted.
        assert all('writer' not in json.loads(row[0]) for row in reads.db.execute(
            'SELECT body FROM agy_cards' if runtime == 'neon' else 'SELECT card FROM cards'))
    finally:
        reads.db.close()
        page.close()


def test_a_paused_scratch_core_reads_stalled_within_eleven_seconds(tmp_path, monkeypatch):
    # Scratch host isolation includes caller identity, not just a separate socket and store.
    for name in list(os.environ):
        if name.startswith(('CLAUDE', 'CC_CONTEXT_', 'AGY_CONTEXT_')):
            monkeypatch.delenv(name)
    root, sock = tmp_path / 'state', tmp_path / 'host.sock'
    store = Store(root)
    store.put('sessions', CC[3:], _record())
    store.db.close()
    status = start_host(root, sock, queries=1, door=True)
    pid = status['host_pid']
    stopped = False
    try:
        initial = call(sock, 'session', id=CC)['row']
        assert initial['writer']['stalled'] is False
        # The shared descriptor reaches every Reader child, even though its fork parent predates serve.
        for process in status['reader']['processes']:
            assert any('claude-core-page' in target for target in descriptors(process['pid']).values())
        os.kill(pid, signal.SIGSTOP)
        stopped = True
        started = time.monotonic()

        def stalled():
            response = json.loads(exchange(sock, {'method': 'session', 'params': {'id': CC}}, timeout=2))
            assert response['ok'], response
            row = response['result']['row']
            return row if row['writer']['stalled'] else None

        row = until(stalled, timeout=11, every=0.1)
        elapsed = time.monotonic() - started
        assert elapsed <= 11 and row['writer']['tick_age_ms'] > 10000
        assert sc.phase(sc.from_claude_row(row, store_identity='scratch')) == 'unknown'
        empty = call(sock, 'changes', since=2 ** 60)
        assert empty['rows'] == [] and empty['writer']['stalled'] is True
    finally:
        if stopped:
            os.kill(pid, signal.SIGCONT)
        stop_host(sock)
