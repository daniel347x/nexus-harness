"""Neon reads never write: part 1 of the destination build ([ap:NQ6Z23]), its N1, N6 and N7.

R1: ``Store.agy_put`` writes only on change, and the host refuses an unfiltered ``list`` while a filtered one reads only
its own rows. R2: ``state`` and the stored feed reads (``changes``, ``select``, ``list``, unbound ``context``) write
nothing and compute no card and no report; they answer the stored card (§5.5, §5.7)."""
import ast
import asyncio
import inspect
import json
import textwrap
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_context, agy_reads, antigravity
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery
from claude_headless.antigravity import Native, Runtime
from claude_headless.errors import error_code, failure_envelope
from claude_headless.host import Host
from claude_headless.store import Store
from test_agy_runtime import observation_owner  # noqa: F401  (the U2 fixture)
from test_session_lifecycle_neon_reads import settle

WRITING_SQL = ('INSERT ', 'UPDATE ', 'DELETE ', 'REPLACE ', 'COMMIT', 'BEGIN', 'SAVEPOINT', 'RELEASE')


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
    """N6: an equal typed control body commits nothing, advances no version and syncs nothing; a changed one still
    writes once and advances both versions. Equality is the canonical public text of the typed row."""
    store = Store(tmp_path / 'store')
    real = store.db
    try:
        sid = str(uuid.uuid4())
        body = execution(host_uuid=sid, execution_id='agy-' + sid, first_launched_at=10.0) if kind == 'execution' else {
            'message_uuid': key, 'generation': 1, 'nested': {'b': 2, 'a': [1.5, None, 'ü']}}
        store.agy_put(kind, sid, body, key)
        syncs = []
        store.sync_hook = syncs.append
        double = store.db = CountingDb(real)

        def facts():
            row = real.execute('SELECT version, updated_at, program, socket, parent FROM agy_versions '
                               'WHERE host_uuid=?', (sid,)).fetchone()
            head = real.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0]
            stored = store.agy_get(kind, sid, key)
            return int(head), row, stored, store.commit_seq

        before = facts()
        double.statements.clear()
        store.agy_put(kind, sid, json.loads(json.dumps(body)), key)  # an equal body, as a fresh object
        assert double.statements and all(sql.lstrip().split()[0] in ('SELECT', 'PRAGMA')
                                         for sql in double.statements)
        assert double.commits == 0 and syncs == [] and not real.in_transaction
        assert facts() == before

        # Inside a caller's open batch the equal put adds nothing to that transaction either.
        double.statements.clear()
        with store.batch():
            store.agy_put(kind, sid, json.loads(json.dumps(body)), key)
        # Non-execution puts also read the typed execution's generation; neither lookup writes.
        assert [sql.split()[0] for sql in double.statements] == ['SELECT'] * (1 if kind == 'execution' else 2)
        commits = double.commits
        assert facts()[:3] == before[:3]

        # A changed body still writes once and advances the store head and the owner's version together.
        changed = {**body, 'changed': True}
        double.statements.clear()
        store.agy_put(kind, sid, changed, key)
        assert double.commits == commits + 1 and syncs[-1] is True  # part 1 R5: deferred, the group round's
        assert sum(sql.startswith('INSERT OR REPLACE INTO agy_') for sql in double.statements) == 1
        head, row, stored, _ = facts()
        assert head == before[0] + 1 and row[0] == head and stored.get('changed') is True

        # The canonical public text is order-independent: the same content in another key order is a no-op.
        store.agy_put(kind, sid, dict(reversed(list(changed.items()))), key)
        assert double.commits == commits + 1 and facts()[0] == before[0] + 1
    finally:
        store.db = real
        real.close()


def test_unfiltered_list_is_refused(feed, monkeypatch):
    """N7: a list naming neither execution_ids nor socket is refused with the coded error within 50 ms; no state runs
    and no record is read."""
    with feed.store.batch():
        for _ in range(300):
            put(feed, execution())
    for name in ('stored_state', 'records', 'get', 'socket_members', 'selected'):
        monkeypatch.setattr(agy_reads, name, lambda *args, **kwargs: pytest.fail('an unfiltered list read'))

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
    the stored state (R2), at most 200 a page, paged by next_after (R4, §5.8); no whole-kind walk of execution
    records."""
    sock = [execution(socket='[ap:SOCK]') for _ in range(3)] + [execution(socket='Label [ap:SOCK] text')]
    other = [execution(socket='[ap:ELSE]') for _ in range(5)]
    big = [execution(socket='[ap:BIG]') for _ in range(201)]
    with feed.store.batch():
        for record in sock + other + big:
            put(feed, record)
    walks, states = [], []
    records, state = agy_reads.records, agy_reads.stored_state
    monkeypatch.setattr(agy_reads, 'records',
                        lambda conn, kind, host_uuid=None: walks.append((kind, host_uuid)) or records(conn, kind, host_uuid))
    monkeypatch.setattr(agy_reads, 'stored_state',
                        lambda conn, execution_id: states.append(execution_id) or state(conn, execution_id))

    def page(**params):
        return asyncio.run(feed.dispatch('list', **params))

    def listed(**params):
        answer = page(**params)
        assert set(answer) == {'rows', 'has_more', 'next_after', 'version'} and not answer['has_more']
        return answer['rows']

    missing = 'agy-' + str(uuid.uuid4())
    wanted = [other[1]['execution_id'], sock[0]['execution_id'], missing, 'cc-' + str(uuid.uuid4()),
              sock[0]['execution_id']]
    rows = listed(execution_ids=wanted)
    expected = sorted([other[1], sock[0]], key=lambda record: record['host_uuid'])
    assert [row['execution_id'] for row in rows] == [record['execution_id'] for record in expected]
    assert all({'work', 'context', 'delivery', 'usage', 'version', 'card_version'} <= set(row) for row in rows)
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

    # At most 200 ids (R4, §5.3): more is refused before any state runs. A socket holding more pages (§5.8).
    states.clear()
    with pytest.raises(ValueError) as caught:
        listed(execution_ids=[record['execution_id'] for record in big])
    assert error_code(caught.value) == 'limit_too_large'
    assert states == []
    assert len(listed(execution_ids=[record['execution_id'] for record in big[:200]])) == 200
    first = page(socket='[ap:BIG]')
    assert len(first['rows']) == 200 and first['has_more'] and first['next_after'] == first['rows'][-1]['host_uuid']
    rest = page(socket='[ap:BIG]', after=first['next_after'])
    assert len(rest['rows']) == 1 and not rest['has_more'] and rest['next_after'] is None
    assert sorted(row['execution_id'] for row in first['rows'] + rest['rows']) == sorted(
        record['execution_id'] for record in big)

    assert all(host_uuid is not None for _, host_uuid in walks), walks  # never a whole-kind walk
    # N7, read from the code: no list comprehension (or generator) over executions is left in Runtime.dispatch.
    tree = ast.parse(textwrap.dedent(inspect.getsource(Runtime.dispatch)))
    assert not [node for node in ast.walk(tree) if isinstance(node, (ast.ListComp, ast.GeneratorExp))]


def forbid_observation_and_cards(patch, store):
    """N1, and §5.7's work bound: a Neon read calls none of the observe-and-reconcile steps, writes no record and
    computes no card or report."""
    def forbidden(*args, **kwargs):
        raise AssertionError('a Neon read observed, reconciled, wrote or computed a card or report')
    for owner, name in ((Transcript, 'observe'), (Transcript, 'rows'), (Delivery, 'reconcile'), (Delivery, 'report'),
                        (Native, 'reconcile_receipts'), (Native, 'reconcile_background_tasks'),
                        (Runtime, 'missing_hooks'), (Runtime, 'reconcile_owned'), (agy_reads, 'card_body'),
                        (agy_context, 'context_report'), (antigravity, 'context_report'), (store, 'agy_put')):
        patch.setattr(owner, name, forbidden)


def test_state_writes_nothing(observation_owner, monkeypatch):
    """§6 R2 (N1): the U2 fixture's ``state``, through ``Runtime.dispatch`` (the stored-read route on the core), with
    its card current, then stale, then absent: no record write, no commit, no sync, no version change, and nothing
    observed, reconciled or computed. A stale or absent card answers phase unknown (``card_stale`` or
    ``card_pending``) with ``delivery.complete`` null, never a card computed for the read."""
    owner = observation_owner
    settle(owner)
    runtime, store, eid = owner.runtime, owner.runtime.store, owner.record['execution_id']

    def read_purely(execution_id):
        syncs, statements = [], []
        before = (store.agy_version(), store.commit_seq, store.db.total_changes, list(store.db.iterdump()))
        with monkeypatch.context() as blocked:
            forbid_observation_and_cards(blocked, store)
            blocked.setattr(store, 'sync_hook', syncs.append)
            store.db.set_trace_callback(statements.append)
            try:
                state = asyncio.run(runtime.dispatch('state', execution_id=execution_id))
            finally:
                store.db.set_trace_callback(None)
        assert syncs == [] and not store.db.in_transaction
        assert not [sql for sql in statements if sql.lstrip().upper().startswith(WRITING_SQL)], statements
        assert (store.agy_version(), store.commit_seq, store.db.total_changes, list(store.db.iterdump())) == before
        return state

    state = read_purely(eid)
    assert state['phase'] == 'done' and state['delivery']['complete'] and state['card_version'] == state['version']
    assert state['context']['generation'] == 1 and state['pending_message_uuids'] == []

    # A record write after the publication leaves the card stale: the read still only reads.
    owner.record['labels'] = {**owner.record['labels'], 'note': 'a later boundary wrote this'}
    owner.session.save()
    stale = read_purely(eid)
    assert stale['phase'] == 'unknown' and stale['reasons'] == ['card_stale']
    assert stale['delivery']['complete'] is None and stale['card_version'] < stale['version']
    assert stale['labels']['note'] == 'a later boundary wrote this'  # the record itself is current

    # An execution whose card was never published answers card_pending.
    fresh = execution()
    put(SimpleNamespace(store=store), fresh)
    pending = read_purely(fresh['execution_id'])
    assert pending['phase'] == 'unknown' and pending['reasons'] == ['card_pending'] and pending['card_pending']
    assert pending['card_version'] is None and pending['delivery']['complete'] is None
    assert pending['context'] == agy_reads.CONTEXT_PENDING


def test_select_and_changes_build_no_report(observation_owner, monkeypatch):
    """§6 R2 (§5.7's work bound): with the execution's card stored, ``changes``, ``select``, a filtered ``list`` and
    the unbound ``context``, through ``Runtime.dispatch``, never build a delivery report, a card or a context report:
    a ``Delivery.report`` spy sees no call, and each row is the stored card at its version."""
    owner = observation_owner
    settle(owner)
    runtime, store, record = owner.runtime, owner.runtime.store, owner.record
    eid = record['execution_id']
    calls = []
    for owner_, name in ((Delivery, 'report'), (agy_reads, 'card_body'), (agy_context, 'context_report'),
                         (antigravity, 'context_report')):
        original = getattr(owner_, name)
        monkeypatch.setattr(owner_, name, lambda *args, _name=name, _original=original, **kwargs: (
            calls.append(_name), _original(*args, **kwargs))[1])
    _, stored_body = agy_reads.stored_card(store.db, record['host_uuid'])

    def dispatch(operation, **params):
        return asyncio.run(runtime.dispatch(operation, **params))

    for answer in (dispatch('changes'), dispatch('changes', since=0, limit=1),
                   dispatch('select', by='execution_id', value=eid), dispatch('select', by='socket', value=record['socket'])):
        row, = answer['rows']
        assert row['card_version'] == row['version'] and row['phase'] == 'done' and row['delivery']['complete']
        assert {key: row[key] for key in stored_body} == stored_body  # the stored card, as written
    listed, = dispatch('list', execution_ids=[eid])['rows']
    assert listed['phase'] == 'done' and listed['card_version'] == listed['version']
    assert dispatch('context', execution_id=eid, generation=1) == stored_body['context']
    assert calls == []
