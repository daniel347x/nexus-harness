"""P3 W2.6, the lookup lane ([ap:Y1I5DT] §5 W2.6, D6, FA Q11 branch A).

An exact-row read of a session missing from the App's list snapshot is answered by the asking request itself, with
one stored read, never by a wait on the follower's lap: one read per id at a time, at most four in flight across the
App, into a locked table that list answers read and the follower drains into a build whose row for that id is
older; a table row leaves only once a published snapshot holds that id at that version or later. Offline fixtures
only: no port, process, host or provider.
"""
import scratch_settings  # noqa: F401
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import threading
import time
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_live import ClaudeFacade
from claude_reader import ClaudeReader
from claude_headless.catalog.rules import in_window, program_of
from oc_history_settings import load
from universe import UniverseEvidence


NOW = 1_800_000_000.0
HELD_PROBE = 1 << 60


def claude(number, *, manager=False, label=None):
    native = str(uuid.UUID(int=number + 1))
    return {'execution_id': 'cc-' + native, 'native_uuid': native, 'generation': 1,
            'role': 'Manager' if manager else 'worker', 'cwd': '/fixture',
            'state': 'ready' if manager else 'exited', 'owner': 'host' if manager else 'gone',
            'initialized': True, 'exit_code': None if manager else 0,
            'first_launched_at': NOW - 60 - number, 'last_activity_at': NOW - 60,
            'pending_message_uuids': [], 'labels': {'title': f'Fixture row {number}'},
            **({'label': label} if label else {})}


def neon(number, *, label):
    host_uuid = str(uuid.UUID(int=(7 << 64) + number))
    return {'backend': 'antigravity', 'execution_id': 'agy-' + host_uuid, 'host_uuid': host_uuid, 'generation': 1,
            'role': 'Manager', 'agent': 'manager-neon-xhigh', 'model': 'gemini-4-neon', 'effort': 'xhigh',
            'state': 'ready', 'owner': 'owned', 'durability': 'verified', 'ready': True, 'phase': 'idle',
            'busy': False, 'native_session_id': None, 'workspace': '/fixture/agy', 'labels': {},
            'program': None, 'socket': None, 'parent': None, 'pending_inputs': [], 'last_input_uuid': None,
            'first_launched_at': NOW - 60 - number, 'last_activity_at': NOW - 60, 'label': label}


class Gate:
    """Holds one kind of host call: the answer is taken when the call arrives, returned only once released."""
    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()
        self.lock, self.in_flight, self.most = threading.Lock(), 0, 0

    def hold(self, answer):
        with self.lock:
            self.in_flight += 1
            self.most = max(self.most, self.in_flight)
        self.entered.set()
        try:
            assert self.release.wait(20), 'a held host call was never released'
            return answer
        finally:
            with self.lock:
                self.in_flight -= 1


class Host:
    """A stored-read host: Claude catalog changes and list, Neon select and changes, each Neon card versioned."""
    def __init__(self, rows, *, neon_cards=()):
        self.rows = {r['execution_id']: deepcopy(r) for r in rows}
        self.version, self.store, self.changed = 1, 'fixture', []
        self.agy, self.agy_version, self.agy_log = {}, 1, []
        for card in neon_cards:
            self.put_neon(card)
        self.calls, self.calls_lock, self.gates = [], threading.Lock(), {}

    def put(self, record):
        self.version += 1
        self.rows[record['execution_id']] = deepcopy(record)
        self.changed.append((self.version, deepcopy(record)))

    def put_neon(self, card):
        self.agy_version += 1
        self.agy[card['execution_id']] = {**deepcopy(card), 'version': self.agy_version}
        self.agy_log.append((self.agy_version, card['execution_id']))

    def gate(self, kind):
        self.gates[kind] = Gate()
        return self.gates[kind]

    def _held(self, kind, answer):
        gate = self.gates.get(kind)
        return gate.hold(answer) if gate is not None else answer

    def reads(self, method, **match):
        with self.calls_lock:
            return [p for m, p in self.calls if m == method and all(p.get(k) == v for k, v in match.items())]

    def call(self, method, **params):
        with self.calls_lock:
            self.calls.append((method, deepcopy(params)))
        if method == 'health':
            return {'questions': 1, 'process_witness': 1, 'list_window_days': 7, 'implemented': ['program_activity'],
                    'antigravity_operations': ['select', 'changes'], 'load': {'rows_behind_sets': 0}}
        if method == 'program_activity':
            return {'programs': [], 'as_of': NOW * 1000}
        if method == 'changes':
            changed = [(n, r) for n, r in self.changed if n > params['since']]
            part = changed[:params.get('limit', 100)]
            answer = {'store': self.store, 'version': part[-1][0] if len(part) < len(changed) else self.version,
                      'rows': deepcopy([r for _, r in part]), 'has_more': len(part) < len(changed)}
            return answer if params['since'] >= HELD_PROBE else self._held('claude-changes', answer)
        if method == 'list':
            rows = list(self.rows.values())
            if params.get('role'):
                rows = [r for r in rows if r['role'] == params['role']]
            elif params.get('execution_ids') is not None or params.get('programs') is not None:
                rows = [r for r in rows if r['execution_id'] in params.get('execution_ids', ()) or
                        program_of(r) in params.get('programs', ())]
            elif params.get('window_days'):
                rows = [r for r in rows if in_window(r, NOW - params['window_days'] * 86400)]
            answer = deepcopy(sorted(rows, key=lambda r: r['execution_id']))
            return self._held('exact-list', answer) if params.get('execution_ids') is not None else answer
        if method == 'antigravity':
            operation = params['operation']
            if operation == 'select':
                cards = [deepcopy(c) for c in self.agy.values()
                         if (params['by'] == 'role' and c['role'] == params['value'])
                         or (params['by'] == 'execution_id' and c['execution_id'] == params['value'])]
                answer = {'store': 'agy-fixture', 'rows': cards}
                return self._held('agy-select', answer) if params['by'] == 'execution_id' else answer
            if operation == 'changes':
                since = params['since']
                if since >= HELD_PROBE:
                    return {'store': 'agy-fixture', 'version': self.agy_version, 'rows': [], 'has_more': False}
                ids = []
                for version, eid in self.agy_log:
                    if version > since and eid not in ids:
                        ids.append(eid)
                answer = {'store': 'agy-fixture', 'version': self.agy_version,
                          'rows': [deepcopy(self.agy[eid]) for eid in ids], 'has_more': False}
                return self._held('agy-changes', answer)
        raise AssertionError((method, params))


@pytest.fixture
def lane(tmp_path):
    made = []

    def create(rows, *, neon_cards=()):
        host = Host(rows, neon_cards=neon_cards)
        settings = replace(load(), library_dir=str(tmp_path / 'library'), lock_dir=str(tmp_path / 'locks'))
        universe = UniverseEvidence(settings=settings, ledger=lambda: {})
        facade = ClaudeFacade(ClaudeReader([]), host, universe_state=universe, clock=lambda: NOW)
        store = facade.claude_list
        store.autostart = False
        store.follow()
        assert store.snapshot is not None
        made.append((host, store))
        return facade, host, store

    yield create
    for host, store in made:
        for gate in host.gates.values():
            gate.release.set()
        store.autostart = False
        store.close()


def ask(facade, execution, answers, errors=None):
    def run():
        try:
            answers.append(facade.sessions(executionId=execution))
        except Exception as error:  # noqa: BLE001 — the test reads it
            (errors if errors is not None else answers).append(error)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def ids(answer):
    return [r['executionId'] for r in answer['sessions']]


def lap(store):
    thread = threading.Thread(target=store.follow, daemon=True)
    thread.start()
    return thread


def test_exact_row_answered_while_a_lap_is_held(lane):
    """The 2026-12-06 incident's shape: the follower is held inside one step of its lap (its changes drain) and a
    just-launched Manager, missing from the snapshot, is asked for. Its exact read answers within a second."""
    facade, host, store = lane([claude(1, manager=True), claude(2)])
    manager = claude(3, manager=True)
    host.rows[manager['execution_id']] = deepcopy(manager)  # launched after the last lap drained the changes
    held = host.gate('claude-changes')
    follower = lap(store)
    assert held.entered.wait(5), 'the follower never reached its changes drain'
    store.thread, store.autostart, store.sleeping = follower, True, False  # this held lap is the follower
    answers = []
    started = time.monotonic()
    asker = ask(facade, manager['execution_id'], answers)
    asker.join(1.0)
    took = time.monotonic() - started
    try:
        assert answers and not isinstance(answers[0], Exception), \
            f'the exact read did not answer within 1 s while the lap was held ({answers!r})'
        assert ids(answers[0]) == [manager['execution_id']]
        assert follower.is_alive(), 'answered while the lap was still held'
        print(f'lookup lane: a new id\'s exact read answered in {took * 1000:.0f} ms with the lap held')
    finally:
        store.autostart = False
        held.release.set()
        follower.join(15)
        asker.join(15)
    assert not follower.is_alive()


def test_one_read_per_id(lane):
    facade, host, store = lane([claude(1, manager=True)])
    manager = claude(3, manager=True)
    host.rows[manager['execution_id']] = deepcopy(manager)
    held = host.gate('exact-list')
    answers = []
    askers = [ask(facade, manager['execution_id'], answers)]
    assert held.entered.wait(5), 'the first ask made no read of its own'
    askers += [ask(facade, manager['execution_id'], answers) for _ in range(4)]
    time.sleep(0.3)  # the later asks arrive while the first read is in the host
    assert len(host.reads('list', execution_ids=[manager['execution_id']])) == 1
    held.release.set()
    for asker in askers:
        asker.join(5)
    assert len(answers) == 5 and all(ids(a) == [manager['execution_id']] for a in answers)
    assert len(host.reads('list', execution_ids=[manager['execution_id']])) == 1, 'a second read of the same id'


def test_at_most_four_in_flight(lane):
    facade, host, store = lane([claude(1, manager=True)])
    managers = [claude(10 + n, manager=True) for n in range(8)]
    for manager in managers:
        host.rows[manager['execution_id']] = deepcopy(manager)
    held = host.gate('exact-list')
    answers = []
    askers = [ask(facade, m['execution_id'], answers) for m in managers]
    deadline = time.monotonic() + 5
    while held.in_flight < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.3)  # time for a fifth read to enter, were it allowed to
    assert held.in_flight == 4 and held.most == 4, (held.in_flight, held.most)
    held.release.set()
    for asker in askers:
        asker.join(5)
    assert held.most == 4
    assert sorted(i for a in answers for i in ids(a)) == sorted(m['execution_id'] for m in managers)


def test_never_writes_the_follower_snapshot(lane):
    facade, host, store = lane([claude(1, manager=True), claude(2)])
    manager = claude(3, manager=True)
    host.rows[manager['execution_id']] = deepcopy(manager)
    snapshot, status, seq = store.snapshot, dict(store.host), store.seq
    rows, one_rows, dirty = dict(store.rows), dict(store.one_rows), set(store.dirty)
    answer = facade.sessions(executionId=manager['execution_id'])
    assert ids(answer) == [manager['execution_id']]
    assert answer['version'] == snapshot.version
    assert store.snapshot is snapshot and store.seq == seq
    assert store.host == status and store.rows == rows and store.one_rows == one_rows and store.dirty == dirty
    store.follow()  # the follower's next build takes the table's row in
    assert store.snapshot is not snapshot
    assert store.snapshot.rows.get(manager['execution_id']) is not None


def test_stale_lookup_never_overwrites_a_newer_row(lane):
    """A Neon Manager's lookup reads its card at one version while the follower publishes a newer one: the answer
    serves the newer row, and the follower's next build keeps it rather than the stale lookup row."""
    facade, host, store = lane([claude(1, manager=True)])
    card = neon(5, label='Neon Manager, older card')
    execution = card['execution_id']
    host.put_neon(card)
    held = host.gate('agy-select')
    answers = []
    asker = ask(facade, execution, answers)
    assert held.entered.wait(5), 'the ask made no read of its own'  # the read took the older card
    host.put_neon({**card, 'label': 'Neon Manager, newer card'})
    newer = host.agy[execution]['version']
    store.follow()  # the follower's own changes drain publishes the newer card
    assert store.snapshot.records.get(execution)['version'] == newer
    held.release.set()
    asker.join(5)
    assert answers and [r['title'] for r in answers[0]['sessions']] == ['Neon Manager, newer card']
    later = facade.sessions(executionId=execution)
    assert [r['title'] for r in later['sessions']] == ['Neon Manager, newer card']
    store.follow()
    assert store.snapshot.records.get(execution)['version'] == newer
    assert store.snapshot.rows.get(execution)['title'] == 'Neon Manager, newer card'


def test_row_stays_until_a_snapshot_holds_it(lane):
    """The follower publishes a Neon Manager at an older version than the table's lookup row: the table row stays and
    is served until a published snapshot holds that id at the lookup's version or later, then leaves."""
    facade, host, store = lane([claude(1, manager=True)])
    card = neon(6, label='Neon Manager, first card')
    execution = card['execution_id']
    host.put_neon(card)
    older = host.agy[execution]['version']
    held = host.gate('agy-changes')
    follower = lap(store)
    assert held.entered.wait(5), 'the follower never reached its Neon drain'  # it took the first card
    host.put_neon({**card, 'label': 'Neon Manager, second card'})
    newer = host.agy[execution]['version']
    answer = facade.sessions(executionId=execution)  # missing from the snapshot: the lane reads the second card
    assert [r['title'] for r in answer['sessions']] == ['Neon Manager, second card']
    held.release.set()
    follower.join(10)
    assert not follower.is_alive()
    assert store.snapshot.records.get(execution)['version'] == older  # the lap published the first card
    reads = len(host.reads('antigravity', operation='select', by='execution_id'))
    answer = facade.sessions(executionId=execution)
    assert [r['title'] for r in answer['sessions']] == ['Neon Manager, second card'], 'the older snapshot row won'
    assert len(host.reads('antigravity', operation='select', by='execution_id')) == reads, 'a held row was re-read'
    assert execution in store.lookup_rows, 'the row left before a snapshot held its version'
    del host.gates['agy-changes']
    store.follow()
    assert store.snapshot.records.get(execution)['version'] >= newer
    assert store.snapshot.rows.get(execution)['title'] == 'Neon Manager, second card'
    assert execution not in store.lookup_rows


def test_claude_row_never_overwrites_a_held_row(lane):
    """An unversioned Claude lookup fills an absent id, but cannot replace the follower's own held record."""
    facade, host, store = lane([claude(1, manager=True)])
    manager = claude(7, manager=True, label='Claude Manager, lookup row')
    execution = manager['execution_id']
    host.rows[execution] = deepcopy(manager)
    assert ids(facade.sessions(executionId=execution)) == [execution]
    assert store.lookup_rows[execution].version is None
    assert execution not in store.rows

    held = {**manager, 'label': 'Claude Manager, follower row'}
    touched = set()
    store._hold([held], touched)  # the follower acquired its own row before the lookup drain
    reads = len(host.calls)
    store._drain_lookups(touched)

    assert store.rows[execution] == held, 'the unversioned lookup overwrote the held record'
    assert store.snapshot.records.get(execution) == held
    assert store.snapshot.rows.get(execution)['title'] == 'Claude Manager, follower row'
    assert execution in touched and execution in store.one_rows
    assert len(host.calls) == reads, 'draining a lookup made another host read'


def test_answer_serves_the_snapshot_row_over_an_unversioned_lookup(lane):
    """The lookup returns after a follower publish: both rows exist, and exact answers must use the snapshot."""
    facade, host, store = lane([claude(1, manager=True)])
    manager = claude(8, manager=True, label='Claude Manager, lookup row')
    execution = manager['execution_id']
    host.rows[execution] = deepcopy(manager)
    held = host.gate('exact-list')
    answers = []
    asker = ask(facade, execution, answers)
    try:
        assert held.entered.wait(5), 'the ask made no read of its own'
        host.put({**manager, 'label': 'Claude Manager, snapshot row'})
        store.follow()
        assert store.snapshot.rows.get(execution)['title'] == 'Claude Manager, snapshot row'
    finally:
        held.release.set()
        asker.join(5)
    assert not asker.is_alive()
    entry = store.lookup_rows[execution]
    assert entry.version is None and entry.row['title'] == 'Claude Manager, lookup row'
    assert answers and [r['title'] for r in answers[0]['sessions']] == ['Claude Manager, snapshot row']

    reads = len(host.calls)
    answer = facade.sessions(executionId=execution)
    assert [r['title'] for r in answer['sessions']] == ['Claude Manager, snapshot row']
    assert len(host.calls) == reads, 'an already held exact row was read again'


def test_claude_row_leaves_once_a_snapshot_holds_it(lane):
    """An unversioned row stays in the table while absent from the snapshot, then retires on publication."""
    facade, host, store = lane([claude(1, manager=True)])
    manager = claude(9, manager=True, label='Claude Manager, lookup row')
    execution = manager['execution_id']
    host.rows[execution] = deepcopy(manager)  # no changes event: the next lap must drain the lookup table
    snapshot = store.snapshot
    assert ids(facade.sessions(executionId=execution)) == [execution]
    assert store.snapshot is snapshot and snapshot.rows.get(execution) is None
    assert store.lookup_rows[execution].version is None

    store.follow()

    assert store.snapshot.rows.get(execution)['title'] == 'Claude Manager, lookup row'
    assert store.snapshot.records.get(execution).get('version') is None
    assert execution not in store.lookup_rows, 'the published unversioned row did not retire its lookup'
    reads = len(host.reads('list', execution_ids=[execution]))
    assert reads == 1
    assert ids(facade.sessions(executionId=execution)) == [execution]
    assert len(host.reads('list', execution_ids=[execution])) == reads
