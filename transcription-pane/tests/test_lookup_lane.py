"""P3 W2.6 + W2.1, the lookup lane on seat_turn.card ([ap:Y1I5DT] §5 W2.6, W2.1, D6).

An exact-row read of a session missing from the App's list snapshot is answered by the asking request itself, with
one stored seat_turn.card read (Claude `session(fields='card')`, Neon `antigravity(operation='card')`), never by a
wait on the follower's lap: one read per id at a time, at most four in flight across the App, into a locked table
that list answers read and the follower drains into a build whose row for that id is older; both Claude and Neon
lookup rows carry integer card/1 versions, W2.6's version rule applies identically to both, and a table row leaves
only once a published snapshot holds that id at that version or later. Offline fixtures only: no port, process,
host or provider.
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
from claude_headless import card_writer
from claude_headless.catalog.rules import in_window, program_of
from oc_history_settings import load
from universe import UniverseEvidence


NOW = 1_800_000_000.0
HELD_PROBE = 1 << 60


def claude(number, *, manager=False, label=None):
    native = str(uuid.UUID(int=number + 1))
    labels = {'title': label or f'Fixture row {number}'}
    return {'execution_id': 'cc-' + native, 'native_uuid': native, 'generation': 1,
            'role': 'Manager' if manager else 'worker', 'cwd': '/fixture',
            'state': 'ready' if manager else 'exited', 'owner': 'host' if manager else 'gone',
            'initialized': True, 'exit_code': None if manager else 0,
            'native_session_state': 'idle', 'background_level_known': True,
            'first_launched_at': NOW - 60 - number, 'last_activity_at': NOW - 60,
            'pending_message_uuids': [], 'labels': labels,
            **({'label': label} if label else {})}


def neon(number, *, label):
    host_uuid = str(uuid.UUID(int=(7 << 64) + number))
    return {'backend': 'antigravity', 'execution_id': 'agy-' + host_uuid, 'host_uuid': host_uuid, 'generation': 1,
            'role': 'Manager', 'agent': 'manager-neon-xhigh', 'model': 'gemini-4-neon', 'effort': 'xhigh',
            'state': 'ready', 'owner': 'owned', 'durability': 'verified', 'ready': True, 'setup_complete': True,
            'choices': {'verified': True, 'model': 'gemini-4-neon', 'effort': 'xhigh'},
            'phase': 'idle', 'own_turn': 'idle', 'fully_idle': True, 'wake_pending': False,
            'busy': False, 'native_session_id': None, 'workspace': '/fixture/agy', 'labels': {'title': label},
            'program': None, 'socket': None, 'parent': None, 'pending_inputs': [], 'last_input_uuid': None,
            'first_launched_at': NOW - 60 - number, 'last_activity_at': NOW - 60, 'label': label,
            'tasks': {'coverage': 'complete', 'items': []},
            'schedule_denied': [], 'schedule_scan': {'prefix_through': 0, 'live_from': 1, 'requests': {}, 'lost': []}}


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
    """A stored-read host with card/1 on Claude (`session`, `changes`) and Neon (`card`, `select`, `changes`)."""
    def __init__(self, rows, *, neon_cards=()):
        self.rows, self.row_versions = {}, {}
        self.version, self.store, self.changed = 1, 'fixture', []
        for r in rows:
            eid = r['execution_id']
            self.rows[eid] = deepcopy(r)
            self.row_versions[eid] = self.version
        self.agy, self.agy_version, self.agy_log = {}, 1, []
        for card in neon_cards:
            self.put_neon(card)
        self.calls, self.calls_lock, self.gates = [], threading.Lock(), {}

    def _claude_card_row(self, rec, version):
        rec = deepcopy(rec)
        if rec.get('label'):
            rec['labels'] = {**(rec.get('labels') or {}), 'title': rec['label']}
        resident = 1 if rec.get('owner') == 'host' else 0
        c1 = card_writer.claude_card(rec, live=(resident, NOW - 30))
        return {
            'id': rec['execution_id'], 'native_uuid': rec['native_uuid'], 'generation': rec['generation'],
            'role': rec.get('role'), 'labels': deepcopy(rec.get('labels') or {}), 'card1': c1,
            'version': version, 'record_rowid': version, 'session_rowid': version,
            'resident': resident, 'settled_at': NOW - 30, 'writer': {'tick_age_ms': 10, 'stalled': False},
        }

    def _neon_card_row(self, card, version):
        card = deepcopy(card)
        if card.get('label'):
            card['labels'] = {**(card.get('labels') or {}), 'title': card['label']}
        c1 = card_writer.neon_card(
            card,
            source={'offset': 1, 'last_step': 0, 'pending': False, 'prefix_ok': True, 'reconciled': True},
            delivery={'results': [], 'observation_pending': False},
        )
        return {**card, 'version': version, 'card_version': version, 'card_pending': False,
                'card1': c1, 'writer': {'tick_age_ms': 10, 'stalled': False}}

    def put_unlogged(self, record):
        """Place a Claude row in the store without a changes entry (e.g. launched after last drain or old row)."""
        self.version += 1
        rec = deepcopy(record)
        self.rows[rec['execution_id']] = rec
        self.row_versions[rec['execution_id']] = self.version
        return self.version

    def put(self, record):
        self.version += 1
        rec = deepcopy(record)
        self.rows[rec['execution_id']] = rec
        self.row_versions[rec['execution_id']] = self.version
        self.changed.append((self.version, rec))
        return self.version

    def put_neon(self, card):
        self.agy_version += 1
        self.agy[card['execution_id']] = self._neon_card_row(card, self.agy_version)
        self.agy_log.append((self.agy_version, card['execution_id']))
        return self.agy_version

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
        if method == 'state' or (method == 'antigravity' and params.get('operation') == 'state'):
            raise AssertionError(('unexpected state poll', method, params))
        if method == 'health':
            return {'questions': 1, 'process_witness': 1, 'list_window_days': 7, 'implemented': ['program_activity'],
                    'antigravity_operations': ['select', 'changes', 'card'], 'load': {'rows_behind_sets': 0}}
        if method == 'program_activity':
            return {'programs': [], 'as_of': NOW * 1000}
        if method == 'session':
            eid = params['id']
            rec = self.rows.get(eid)
            row = self._claude_card_row(rec, self.row_versions.get(eid, self.version)) if rec is not None else None
            answer = {'store': self.store, 'version': self.version, 'row': row,
                      'writer': {'tick_age_ms': 10, 'stalled': False}}
            return self._held('session', answer)
        if method == 'changes':
            if params['since'] >= HELD_PROBE:
                return {'store': self.store, 'version': self.version, 'rows': [], 'has_more': False,
                        'writer': {'tick_age_ms': 10, 'stalled': False}}
            wanted_ids = set(params['ids']) if params.get('ids') is not None else None
            changed = [(n, r) for n, r in self.changed
                       if n > params['since'] and (wanted_ids is None or r['execution_id'] in wanted_ids)]
            part = changed[:params.get('limit', 100)]
            if params.get('fields') == 'card':
                out_rows = [self._claude_card_row(r, n) for n, r in part]
                answer = {'store': self.store, 'version': part[-1][0] if len(part) < len(changed) else self.version,
                          'rows': out_rows, 'has_more': len(part) < len(changed),
                          'writer': {'tick_age_ms': 10, 'stalled': False}}
                return self._held('claude-card-changes', answer)
            answer = {'store': self.store, 'version': part[-1][0] if len(part) < len(changed) else self.version,
                      'rows': deepcopy([r for _, r in part]), 'has_more': len(part) < len(changed),
                      'writer': {'tick_age_ms': 10, 'stalled': False}}
            return self._held('claude-changes', answer)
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
            if operation == 'card':
                eid = params['execution_id']
                card_row = self.agy.get(eid)
                answer = (None if card_row is None else
                          {'store': 'agy-fixture', 'version': card_row['version'],
                           'card_version': card_row['card_version'], 'card_pending': False,
                           'card': deepcopy(card_row), 'writer': {'tick_age_ms': 10, 'stalled': False}})
                return self._held('agy-card', answer)
            if operation == 'select':
                cards = [deepcopy(c) for c in self.agy.values()
                         if (params['by'] == 'role' and c['role'] == params['value'])
                         or (params['by'] == 'execution_id' and c['execution_id'] == params['value'])]
                answer = {'store': 'agy-fixture', 'version': self.agy_version, 'rows': cards, 'has_more': False,
                          'writer': {'tick_age_ms': 10, 'stalled': False}}
                return self._held('agy-select', answer) if params['by'] == 'execution_id' else answer
            if operation == 'changes':
                since = params['since']
                if since >= HELD_PROBE:
                    return {'store': 'agy-fixture', 'version': self.agy_version, 'rows': [], 'has_more': False,
                            'writer': {'tick_age_ms': 10, 'stalled': False}}
                wanted_ids = set(params['ids']) if params.get('ids') is not None else None
                ids = []
                for version, eid in self.agy_log:
                    if version > since and (wanted_ids is None or eid in wanted_ids) and eid not in ids:
                        ids.append(eid)
                answer = {'store': 'agy-fixture', 'version': self.agy_version,
                          'rows': [deepcopy(self.agy[eid]) for eid in ids], 'has_more': False,
                          'writer': {'tick_age_ms': 10, 'stalled': False}}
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
    host.put_unlogged(manager)  # launched after the last lap drained the changes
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
    host.put_unlogged(manager)
    held = host.gate('session')
    answers = []
    askers = [ask(facade, manager['execution_id'], answers)]
    assert held.entered.wait(5), 'the first ask made no read of its own'
    askers += [ask(facade, manager['execution_id'], answers) for _ in range(4)]
    time.sleep(0.3)  # the later asks arrive while the first read is in the host
    assert len(host.reads('session', id=manager['execution_id'], fields='card')) == 1
    held.release.set()
    for asker in askers:
        asker.join(5)
    assert len(answers) == 5 and all(ids(a) == [manager['execution_id']] for a in answers)
    assert len(host.reads('session', id=manager['execution_id'], fields='card')) == 1, 'a second read of the same id'


def test_at_most_four_in_flight(lane):
    facade, host, store = lane([claude(1, manager=True)])
    managers = [claude(10 + n, manager=True) for n in range(8)]
    for manager in managers:
        host.put_unlogged(manager)
    held = host.gate('session')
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
    host.put_unlogged(manager)
    snapshot, status, seq = store.snapshot, dict(store.host), store.seq
    rows, one_rows, dirty = dict(store.rows), dict(store.one_rows), set(store.dirty)
    cards = dict(store.cards)
    answer = facade.sessions(executionId=manager['execution_id'])
    assert ids(answer) == [manager['execution_id']]
    assert answer['version'] == snapshot.version
    assert store.snapshot is snapshot and store.seq == seq
    assert store.host == status and store.rows == rows and store.one_rows == one_rows and store.dirty == dirty
    assert store.cards == cards
    store.follow()  # the follower's next build takes the table's row and card in
    assert store.snapshot is not snapshot
    assert store.snapshot.rows.get(manager['execution_id']) is not None
    assert store.snapshot.cards.get(manager['execution_id']) is not None


def test_stale_lookup_never_overwrites_a_newer_row(lane):
    """A Neon Manager's lookup reads its card at one version while the follower publishes a newer one: the answer
    serves the newer row, and the follower's next build keeps it rather than the stale lookup row."""
    facade, host, store = lane([claude(1, manager=True)])
    card = neon(5, label='Neon Manager, older card')
    execution = card['execution_id']
    host.put_neon(card)
    held = host.gate('agy-card')
    answers = []
    asker = ask(facade, execution, answers)
    assert held.entered.wait(5), 'the ask made no read of its own'  # the read took the older card
    host.put_neon({**card, 'label': 'Neon Manager, newer card'})
    newer = host.agy[execution]['version']
    store.follow()  # the follower's own changes drain publishes the newer card
    assert store.snapshot.records.get(execution)['version'] == newer
    assert store.snapshot.cards.get(execution)['version'] == newer
    held.release.set()
    asker.join(5)
    assert answers and [r['title'] for r in answers[0]['sessions']] == ['Neon Manager, newer card']
    later = facade.sessions(executionId=execution)
    assert [r['title'] for r in later['sessions']] == ['Neon Manager, newer card']
    store.follow()
    assert store.snapshot.records.get(execution)['version'] == newer
    assert store.snapshot.rows.get(execution)['title'] == 'Neon Manager, newer card'
    assert execution not in store.lookup_rows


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
    reads = len(host.reads('antigravity', operation='card'))
    answer = facade.sessions(executionId=execution)
    assert [r['title'] for r in answer['sessions']] == ['Neon Manager, second card'], 'the older snapshot row won'
    assert len(host.reads('antigravity', operation='card')) == reads, 'a held row was re-read'
    assert execution in store.lookup_rows, 'the row left before a snapshot held its version'
    del host.gates['agy-changes']
    store.follow()
    assert store.snapshot.records.get(execution)['version'] >= newer
    assert store.snapshot.cards.get(execution)['version'] >= newer
    assert store.snapshot.rows.get(execution)['title'] == 'Neon Manager, second card'
    assert execution not in store.lookup_rows


def test_claude_row_is_versioned_after_w2_1(lane):
    """P3 §5 W2.1 acceptance (rev 2.3+): the lookup lane moves onto seat_turn.card, so Claude lookup rows carry
    integer card/1 versions and W2.6's version rule applies identically to Claude and Neon (the pre-W2.1
    unversioned presence-only rule is deleted)."""
    # 1. Newer lookup row wins over an older published snapshot row (no re-read) until follower publishes its version.
    facade, host, store = lane([claude(1, manager=True)])
    manager = claude(7, manager=True, label='Claude Manager, first card')
    execution = manager['execution_id']
    host.put(manager)
    held = host.gate('claude-changes')
    follower = lap(store)
    assert held.entered.wait(5), 'the follower never reached its Claude drain'
    newer = host.put({**manager, 'label': 'Claude Manager, second card'})
    answer = facade.sessions(executionId=execution)  # lookup lane reads seat_turn.card at `newer`
    assert [r['title'] for r in answer['sessions']] == ['Claude Manager, second card']
    assert store.lookup_rows[execution].version == newer and type(store.lookup_rows[execution].version) is int
    assert len(host.reads('list', execution_ids=[execution])) == 0, 'lookup lane must use seat_turn.card, not list'
    held.release.set()
    follower.join(10)
    assert not follower.is_alive()
    # The held lap published the first card; the versioned lookup row stays and wins without a re-read.
    reads = len(host.reads('session', id=execution, fields='card'))
    assert reads == 1
    answer = facade.sessions(executionId=execution)
    assert [r['title'] for r in answer['sessions']] == ['Claude Manager, second card'], 'older snapshot overwrote lookup'
    assert len(host.reads('session', id=execution, fields='card')) == reads, 'a held row was re-read'
    assert execution in store.lookup_rows, 'versioned Claude lookup left before a snapshot held its version'
    del host.gates['claude-changes']
    store.follow()
    assert store.snapshot.cards.get(execution)['version'] >= newer
    assert store.snapshot.rows.get(execution)['title'] == 'Claude Manager, second card'
    assert execution not in store.lookup_rows

    # 2. Stale Claude lookup never overwrites a newer published snapshot row or card.
    manager2 = claude(8, manager=True, label='Claude Manager 2, older card')
    ex2 = manager2['execution_id']
    older2 = host.put_unlogged(manager2)
    held_session = host.gate('session')
    answers = []
    asker = ask(facade, ex2, answers)
    assert held_session.entered.wait(5), 'the ask made no seat_turn.card read'
    newer2 = host.put({**manager2, 'label': 'Claude Manager 2, newer card'})
    store.follow()
    assert store.snapshot.cards.get(ex2)['version'] == newer2
    assert store.snapshot.rows.get(ex2)['title'] == 'Claude Manager 2, newer card'
    held_session.release.set()
    asker.join(5)
    assert answers and [r['title'] for r in answers[0]['sessions']] == ['Claude Manager 2, newer card']
    assert store.lookup_rows[ex2].version == older2
    later = facade.sessions(executionId=ex2)
    assert [r['title'] for r in later['sessions']] == ['Claude Manager 2, newer card']
    store.follow()
    assert store.snapshot.cards.get(ex2)['version'] == newer2
    assert store.snapshot.rows.get(ex2)['title'] == 'Claude Manager 2, newer card'
    assert ex2 not in store.lookup_rows
