"""Neon reads never write: part 1 of the destination build ([ap:NQ6Z23]), its N6 and N7.

R1: ``Store.agy_put`` writes only on change, and the host refuses an unfiltered ``list`` while a filtered one reads only
its own rows. R2 adds the stored-card and stored-``state`` checks to this file."""
import ast
import asyncio
import inspect
import json
import textwrap
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless.antigravity import Runtime
from claude_headless.errors import error_code, failure_envelope
from claude_headless.host import Host
from claude_headless.store import Store


def execution(**values):
    sid = str(uuid.uuid4())
    return {
        'host_uuid': sid, 'execution_id': 'agy-' + sid, 'backend': 'antigravity',
        'generation': 1, 'owner': 'gone', 'durability': 'verified', 'state': 'ready',
        'role': 'worker', 'agent': 'quick-neon-xhigh', 'model': 'gemini-4-neon', 'effort': 'xhigh',
        'native_session_id': str(uuid.uuid4()), 'first_launched_at': 10,
        'setup_complete': True, 'choices': {'verified': True}, 'own_turn': 'idle',
        'tasks': {'coverage': 'complete', 'items': []}, 'wake_pending': False,
        'fully_idle': True, 'pending_inputs': [], 'active_response': None,
        'final_response': {'stopReason': 'end_turn'}, 'program': '[ap:PROG]', 'socket': '[ap:SOCK]',
        'parent': 'cc-parent', 'hook_coverage': {'state': 'observed', 'counts': {}}, **values,
    }


@pytest.fixture
def feed(tmp_path):
    store = Store(tmp_path / 'feed store')
    runtime = Runtime(SimpleNamespace(store=store))
    try:
        yield runtime
    finally:
        store.db.close()


def put(feed, record):
    record.setdefault('run_dir', str(feed.store.root / 'native' / record['host_uuid']))
    feed.store.agy_put('execution', record['host_uuid'], record)
    return record['execution_id']


class CountingDb:
    """The store double: the store's own connection, with every statement seen and every commit counted."""

    def __init__(self, db):
        self.real, self.statements, self.commits = db, [], 0

    def execute(self, sql, *args):
        self.statements.append(' '.join(sql.split()))
        return self.real.execute(sql, *args)

    def commit(self):
        self.commits += 1
        return self.real.commit()

    def __getattr__(self, name):
        return getattr(self.real, name)


@pytest.mark.parametrize('kind, key', [('execution', ''), ('receipt', 'message one'), ('result', 'result one')])
def test_unchanged_put_writes_nothing(tmp_path, kind, key):
    """N6: an equal JSON text commits nothing, advances no version and syncs nothing; a changed one still writes once
    and advances both versions, as today. Equality is the stored JSON text, not a normalized form."""
    store = Store(tmp_path / 'store')
    real = store.db
    try:
        sid = str(uuid.uuid4())
        body = execution(host_uuid=sid, execution_id='agy-' + sid) if kind == 'execution' else {
            'message_uuid': key, 'generation': 1, 'nested': {'b': 2, 'a': [1.5, None, 'ü']}}
        store.agy_put(kind, sid, body, key)
        syncs = []
        store.sync_hook = syncs.append
        double = store.db = CountingDb(real)

        def facts():
            row = real.execute('SELECT version, updated_at, program, socket, parent FROM agy_versions '
                               'WHERE host_uuid=?', (sid,)).fetchone()
            head = real.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0]
            stored = real.execute('SELECT rowid, body FROM agy_records WHERE kind=? AND host_uuid=? AND record_key=?',
                                  (kind, sid, key)).fetchone()
            return int(head), row, stored, store.commit_seq

        before = facts()
        store.agy_put(kind, sid, json.loads(json.dumps(body)), key)  # an equal body, as a fresh object
        assert double.statements == ['SELECT body FROM agy_records WHERE kind=? AND host_uuid=? AND record_key=?']
        assert double.commits == 0 and syncs == [] and not real.in_transaction
        assert facts() == before

        # Inside a caller's open batch the equal put adds nothing to that transaction either.
        double.statements.clear()
        with store.batch():
            store.agy_put(kind, sid, json.loads(json.dumps(body)), key)
        assert [sql.split()[0] for sql in double.statements] == ['SELECT']
        commits = double.commits
        assert facts()[:3] == before[:3]

        # A changed body still writes once and advances the store head and the owner's version together.
        changed = {**body, 'changed': True}
        double.statements.clear()
        store.agy_put(kind, sid, changed, key)
        assert double.commits == commits + 1 and syncs[-1] is False
        assert sum(sql.startswith('INSERT OR REPLACE INTO agy_records') for sql in double.statements) == 1
        head, row, stored, _ = facts()
        assert head == before[0] + 1 and row[0] == head and json.loads(stored[1]) == changed

        # JSON text, not a normalized comparison: the same content in another key order is a write.
        store.agy_put(kind, sid, dict(reversed(list(changed.items()))), key)
        assert double.commits == commits + 2 and facts()[0] == before[0] + 2
    finally:
        store.db = real
        real.close()


def test_unfiltered_list_is_refused(feed, monkeypatch):
    """N7: a list naming neither execution_ids nor socket is refused with the coded error within 50 ms; no state runs
    and no record is read."""
    with feed.store.batch():
        for _ in range(300):
            put(feed, execution())
    monkeypatch.setattr(feed, 'state', lambda *args, **kwargs: pytest.fail('an unfiltered list ran state'))
    monkeypatch.setattr(feed.store, 'agy_records', lambda *args, **kwargs: pytest.fail('an unfiltered list read records'))
    monkeypatch.setattr(feed.store, 'agy_select', lambda *args, **kwargs: pytest.fail('an unfiltered list selected'))

    async def refused(params):
        started = time.perf_counter()
        with pytest.raises(ValueError) as caught:
            await feed.dispatch('list', **params)
        return caught.value, time.perf_counter() - started

    for params in ({}, {'execution_ids': None}, {'socket': None}, {'execution_ids': None, 'socket': None}):
        error, elapsed = asyncio.run(refused(params))
        assert error_code(error) == 'unfiltered_list' and elapsed < .05

    # What a caller receives on the wire, through the host's own dispatch and failure envelope.
    host = SimpleNamespace(stopping=False, antigravity=feed)
    with pytest.raises(ValueError) as caught:
        asyncio.run(Host.dispatch(host, {'method': 'antigravity', 'params': {'operation': 'list'}}))
    envelope = failure_envelope(caught.value)
    assert envelope == {'ok': False, 'error': 'ValueError', 'message': envelope['message'], 'code': 'unfiltered_list'}
    assert 'execution_ids' in envelope['message'] and 'socket' in envelope['message']


def test_filtered_list_reads_only_its_rows(feed, monkeypatch):
    """N7: execution_ids by key and socket by the agy_versions_by_socket index with Catalog normalization; each row is
    still today's state until R2, at most 200 of them; no whole-kind walk of execution records."""
    sock = [execution(socket='[ap:SOCK]') for _ in range(3)] + [execution(socket='Label [ap:SOCK] text')]
    other = [execution(socket='[ap:ELSE]') for _ in range(5)]
    big = [execution(socket='[ap:BIG]') for _ in range(201)]
    with feed.store.batch():
        for record in sock + other + big:
            put(feed, record)
    walks, states = [], []
    records, state = feed.store.agy_records, feed.state
    monkeypatch.setattr(feed.store, 'agy_records',
                        lambda kind, host_uuid=None: walks.append((kind, host_uuid)) or records(kind, host_uuid))
    monkeypatch.setattr(feed, 'state', lambda execution_id: states.append(execution_id) or state(execution_id))

    def listed(**params):
        return asyncio.run(feed.dispatch('list', **params))

    missing = 'agy-' + str(uuid.uuid4())
    wanted = [other[1]['execution_id'], sock[0]['execution_id'], missing, 'cc-' + str(uuid.uuid4()),
              sock[0]['execution_id']]
    rows = listed(execution_ids=wanted)
    expected = sorted([other[1], sock[0]], key=lambda record: record['host_uuid'])
    assert [row['execution_id'] for row in rows] == [record['execution_id'] for record in expected]
    assert all({'work', 'context', 'delivery', 'usage'} <= set(row) for row in rows)  # today's state, until R2
    assert set(states) <= set(wanted) and len(states) == 3  # keyed: the two rows and the one missing id

    states.clear()
    rows = listed(socket='[ap:SOCK]')
    expected = sorted(record['execution_id'] for record in sock)
    assert sorted(row['execution_id'] for row in rows) == expected
    assert [row['host_uuid'] for row in rows] == sorted(row['host_uuid'] for row in rows)
    assert sorted(states) == expected

    states.clear()
    assert [row['execution_id'] for row in listed(execution_ids=wanted, socket='SOCK')] == [sock[0]['execution_id']]
    assert listed(execution_ids=[]) == [] and listed(socket='[ap:NONE]') == []
    assert states == [sock[0]['execution_id']]

    # At most 200 rows until R2: more ids, or a socket holding more, is refused before any state runs.
    states.clear()
    for params in ({'execution_ids': [record['execution_id'] for record in big]}, {'socket': '[ap:BIG]'}):
        with pytest.raises(ValueError) as caught:
            listed(**params)
        assert error_code(caught.value) == 'limit_too_large'
    assert states == []
    assert len(listed(execution_ids=[record['execution_id'] for record in big[:200]])) == 200

    assert all(host_uuid is not None for _, host_uuid in walks), walks  # never a whole-kind walk
    # N7, read from the code: no list comprehension (or generator) over executions is left in Runtime.dispatch.
    tree = ast.parse(textwrap.dedent(inspect.getsource(Runtime.dispatch)))
    assert not [node for node in ast.walk(tree) if isinstance(node, (ast.ListComp, ast.GeneratorExp))]
