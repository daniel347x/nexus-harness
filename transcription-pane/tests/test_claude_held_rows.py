"""The single App follower over a real Catalog, with the old walk as a test-only oracle.

The original fixture helpers remain shared with the full display-row oracle. These checks retain the
host-write sequence, version-before-fill rule and indexed window rule, while replacing the deleted
per-request HeldRows behavior with snapshot publication, last-good answers and diffing refills.
"""
import scratch_settings  # noqa: F401  (first: the pane's tests never read live settings)
import asyncio
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import types
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_live  # noqa: E402  (puts scripts/ on the path)
from claude_live import HELD_PROBE_SINCE, ClaudeFacade  # noqa: E402
from claude_reader import ClaudeReader, ReaderError  # noqa: E402
from oc_history_settings import load  # noqa: E402
from universe import UniverseEvidence  # noqa: E402
from claude_list_oracle import OracleFacade  # noqa: E402

from claude_headless.catalog import rules  # noqa: E402
from claude_headless.host import Host, list_view  # noqa: E402
from claude_headless.store import Store  # noqa: E402

NOW = 1_800_000_000.0
MONO = 5_000.0
DAY = 86400
CORES = ('AAAAAA', 'BBBBBB', 'CCCCCC', 'DDDDDD', 'EEEEEE', 'FFFFFF')


class Clock:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value


async def _auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}


def _builder(run_dir, **kwargs):
    raise AssertionError('no session is launched in these tests')


def record(rng, n, *, age='any', core='any', live=False, role=None):
    """One host record shaped like the Programs list's: programs with members of every age, helpers with parents,
    Managers, a few live, tombstones and records with no moment at all."""
    sid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
    if age == 'any':
        age = rng.choice([None, 600, 3 * 3600, 2 * DAY, 5 * DAY, 6 * DAY + 3600, 8 * DAY, 20 * DAY, 60 * DAY,
                          400 * DAY])
    if core == 'any':
        core = rng.choice(CORES + (None, None))
    value = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1 + n % 3,
             'role': role or rng.choice(['worker', 'worker', 'Conductor', 'helper', 'Manager', 'quick']),
             'state': 'ready' if live else rng.choice(['exited', 'exited', 'launch_failed', 'collected']),
             'owner': 'host' if live else 'gone', 'exit_code': None if live else 0, 'initialized': True,
             'cwd': '/w', 'labels': {'title': f'session {n}'}, 'launch': {'argv': ['claude']},
             'model': 'claude-opus-5-5', 'pending_message_uuids': []}
    if core:
        value['program'] = f'[ap:{core}]'
    if age is not None:
        value['last_activity_at'] = NOW - age
        value['first_launched_at'] = NOW - age - 60
    return value


def fixture(seed=7, n=260):
    rng = random.Random(seed)
    records = [record(rng, i) for i in range(n)]
    records += [record(rng, n + i, age=rng.choice([60, 3600]), live=True) for i in range(6)]
    for value in rng.sample(records[:n], 40):
        if value.get('role') == 'helper' or rng.random() < 0.3:
            parent = rng.choice(records[:n])
            if parent is not value:
                value['parent'] = parent['execution_id']
    for value in rng.sample(records[:n], 25):
        at = NOW - rng.choice([3600, 3 * DAY, 30 * DAY])
        value['archived'] = rng.choice([{'at': int(at * 1000), 'key': 'claude:' + value['execution_id'], 'by': 'forget'},
                                        {'key': 'claude:' + value['execution_id'], 'by': 'forget'}])
    for value in rng.sample(records[:n], 6):
        value['pending_message_uuids'] = ['m']  # kept regardless of age
    return rng, records


def open_host(root, records, clock, mono):
    """A real core on a scratch store of ``records`` (written before it opens), its Catalog's first build run."""
    Store(root).db.close()
    db = sqlite3.connect(root / 'host.sqlite3')
    for value in records:
        db.execute('INSERT INTO sessions VALUES (?,?)', (value['native_uuid'], json.dumps(value)))
    db.commit()
    db.close()
    host = Host(root, root.parent / 'h.sock', launch_builder=_builder, auth_check=_auth, clock=clock, monotonic=mono)
    assert host.catalog.run_pending(budget=60) and host.catalog.serving()
    return host


class CatalogClient:
    """The pane's host client over the core's own dispatch, every answer through JSON as on the wire. ``METHODS`` is
    the allowlist the pane checks: without ``changes`` the facade keeps today's walk. ``before(method, params)`` runs
    ahead of each call and ``edit(method, params, answer)`` may rewrite an answer."""

    def __init__(self, host, *, follows=True):
        self.host, self.calls, self.before, self.edit = host, [], None, None
        self.METHODS = frozenset(('list', 'state', 'health', 'program_activity', 'antigravity') + (('changes',) if follows else ()))

    def call(self, method, **params):
        if method not in self.METHODS:
            raise ValueError('read-only pane host client')
        self.calls.append((method, copy.deepcopy(params)))
        if self.before is not None:
            self.before(method, params)
        answer = json.loads(json.dumps(asyncio.run(self.host.dispatch({'method': method, 'params': params}))))
        return self.edit(method, params, answer) if self.edit is not None else answer


class ClaudeListFollowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name) / 'state'
        self.clock, self.mono = Clock(NOW), Clock(MONO)
        self.rng, self.records = fixture()
        self.host = open_host(root, self.records, self.clock, self.mono)
        self.addCleanup(lambda: (self.host.store.db.close(), os.close(self.host.host_lock)))
        self.settings = replace(load(), library_dir=str(Path(self.temp.name) / 'library'),
                                lock_dir=str(Path(self.temp.name) / 'locks'))
        self.held_client, self.walk_client = CatalogClient(self.host), CatalogClient(self.host, follows=False)
        self.held, self.walk = self.facade(self.held_client), self.facade(self.walk_client, oracle=True)

    def facade(self, client, oracle=False):
        evidence = UniverseEvidence(settings=self.settings, ledger=lambda: {})
        facade = (OracleFacade if oracle else ClaudeFacade)(ClaudeReader([]), client,
                    universe_state=evidence, clock=self.clock, spawn=lambda work: work())
        facade.claude_list.autostart = False
        self.addCleanup(facade.claude_list.close)
        return facade

    def put(self, value):
        self.host.store.put('sessions', value['native_uuid'], value)

    def stored(self, value):
        return self.host.store.get('sessions', value['native_uuid'])

    def same(self, view='week'):
        """The held answer and today's walk at this instant: the same rows, the same order. The clock moves a
        millisecond first, as between two real requests: v1 caches a window's walk plan under its first page's clock,
        so a frozen clock would let today's walk reuse an earlier request's plan."""
        self.clock.value += 0.001
        store = self.held.claude_list
        store.request_view(view)
        store.follow()
        walked = self.walk._host_list(view=view)
        executions = store.snapshot.members[view]
        held = [store.rows[r['execution_id']] for r in walked if r['execution_id'] in executions]
        self.assertTrue(walked)
        self.assertEqual(sorted(executions), sorted(r['execution_id'] for r in walked))
        self.assertEqual([store._bytes(r) for r in held], [store._bytes(r) for r in walked])
        return held

    def whole_reads(self):
        """The follower's whole window or program selections, separate from its changes feed."""
        return [p for m, p in self.held_client.calls if m == 'list' and not p.get('cursor')
                and ('window_days' in p or 'programs' in p)]

    def steady(self, view='week'):
        """One more follow reads no broad selector and remains equal to the old walk."""
        before = len(self.whole_reads())
        rows = self.same(view)
        self.assertEqual(len(self.whole_reads()), before)
        return rows

    def test_the_held_answer_is_the_walk_through_every_kind_of_write(self):
        rows = self.same()
        self.assertIsNotNone(self.held.claude_list.host_store)
        self.assertGreater(len(rows), 100)  # the week window is read whole in several pages, once
        self.steady()
        selected = {rules.program_of(r) for r in rows} - {None}
        windowed = [r for r in self.records if not r.get('archived') and r['owner'] == 'gone'
                    and r.get('last_activity_at', 0) > NOW - 5 * DAY]
        # Old records of programs the week already selects (so no new program core is read whole meanwhile).
        old = [r for r in self.records if not r.get('archived') and r['owner'] == 'gone'
               and r.get('last_activity_at', NOW) < NOW - 30 * DAY and not r['pending_message_uuids']
               and rules.program_of(r) in selected]
        # A finished record's record-only change (an escalation resolved on an ended session): no card body key moves.
        value = self.stored(windowed[0])
        value['pending_escalations'] = [{'id': 'e1', 'resolved': True}]
        self.put(value)
        self.steady()
        # A tombstone inside the window, and an old record active again (entering the window).
        value = self.stored(windowed[1])
        value['archived'] = {'at': int(NOW * 1000), 'key': 'claude:' + value['execution_id'], 'by': 'forget'}
        self.put(value)
        value = self.stored(old[0])
        value['last_activity_at'] = NOW - 60
        self.put(value)
        self.steady()
        # A live record finishes; a finished one starts again (live); an old record becomes kept.
        live = next(r for r in self.records if r['owner'] == 'host')
        value = self.stored(live)
        value.update(owner='gone', state='exited', exit_code=0)
        self.put(value)
        value = self.stored(windowed[2])
        value.update(owner='host', state='ready', exit_code=None, last_activity_at=NOW - 5)
        self.put(value)
        value = self.stored(old[1])
        value['pending_message_uuids'] = ['m2']
        self.put(value)
        self.steady()
        # A program the week selects gains a member from long ago; a member moves to another selected program.
        core, other = sorted(selected)[:2]
        rng = random.Random(11)
        newcomer = record(rng, 999, age=200 * DAY, core=core)
        self.put(newcomer)
        moving = next(r for r in rows if rules.program_of(r) == core)
        value = self.stored(moving)
        value['program'] = '[ap:' + other + ']'
        self.put(value)
        rows = self.steady()
        self.assertIn(newcomer['execution_id'], {r['execution_id'] for r in rows})
        # Time passes: rows age out of the window, on both sides alike (the idle scan may select other programs).
        self.clock.value += 2 * DAY
        self.mono.value += 2 * DAY
        self.same()
        self.steady()
        # A wider view: its window is read whole once, then followed like the week.
        before = len(self.whole_reads())
        self.same('month')
        self.assertGreater(len(self.whole_reads()), before)
        self.steady('month')
        self.same('week')
        self.steady('week')

    def test_resident_elapsed_ages_are_as_of_the_row_observation_not_a_change(self):
        shown = {r['execution_id'] for r in self.same()}
        value = next(r for r in self.records if not r.get('archived') and r['owner'] == 'gone'
                     and r.get('last_activity_at', 0) > NOW - 5 * DAY and not r['pending_message_uuids']
                     and r['execution_id'] in shown)
        session = types.SimpleNamespace(sid=value['native_uuid'], record=self.stored(value), generation=value['generation'],
                                        collection_in_progress=False, settled_since=MONO - 30)
        self.host.sessions[session.sid] = session
        self.put(session.record)  # its card is resident now, and the record is still proved gone (not kept)
        self.steady()
        snapshot = self.held.claude_list.snapshot
        mine = snapshot.rows.get(value['execution_id'])
        age, observed, version = mine['liveState']['settled_age_seconds'], mine['observedAt'], snapshot.version
        self.mono.value += 45  # its settled age is a measurement: a fresh read sees it grow, with no card write
        self.steady()
        snapshot = self.held.claude_list.snapshot
        mine = snapshot.rows.get(value['execution_id'])
        self.assertEqual((mine['liveState']['settled_age_seconds'], mine['observedAt'], snapshot.version),
                         (age, observed, version))
        self.assertFalse(any(m == 'list' and p.get('live') for m, p in self.held_client.calls))
        del self.host.sessions[session.sid]
        self.host.catalog.touch(session.sid)
        rows = self.steady()
        self.assertNotIn('settled_age_seconds', next(r for r in rows if r['execution_id'] == value['execution_id']))

    def test_the_version_comes_first_and_a_write_during_a_whole_read_comes_back(self):
        written = []
        # The first id of the week's window (so on its first page), in no program (so no later whole read sees it).
        target = min((r for r in self.records if not r.get('archived') and r['owner'] == 'gone' and not r.get('program')
                      and r.get('last_activity_at', 0) > NOW - 5 * DAY and not r['pending_message_uuids']),
                     key=lambda r: r['native_uuid'])
        window = sorted(r['native_uuid'] for r in self.records
                        if rules.in_window(r, NOW - self.settings.view_window_days * DAY))
        self.assertGreater(len(window), 100)  # two pages at least
        self.assertLess(window.index(target['native_uuid']), 50)  # on the first page

        def write_mid_walk(method, params):
            if method == 'list' and 'window_days' in params and params.get('cursor') and not written:
                value = self.stored(target)
                value['pending_escalations'] = [{'id': 'late'}]
                self.put(value)
                written.append(True)
        self.held_client.before = write_mid_walk
        self.held.claude_list.request_view('week')
        self.held.claude_list.follow()
        self.assertTrue(written)
        calls = self.held_client.calls
        probe = next(i for i, (m, p) in enumerate(calls) if m == 'changes')
        self.assertEqual(calls[probe][1], {'since': HELD_PROBE_SINCE, 'fields': 'card', 'limit': 1})
        first_window = next(i for i, (m, p) in enumerate(calls) if m == 'list' and 'window_days' in p)
        self.assertLess(probe, first_window)  # the version is taken before the window is read whole
        held = self.held.claude_list.rows[target['execution_id']]
        self.assertNotIn('pending_escalations', held)  # read on the first page, before the write
        self.held_client.before = None
        self.steady()
        held = self.held.claude_list.rows[target['execution_id']]
        self.assertEqual(held['pending_escalations'], [{'id': 'late'}])  # and back by the next changes

    def test_the_host_answers_a_since_above_its_version_with_its_own_version(self):
        head = self.held_client.call('changes', since=0, fields='card', limit=1)
        answer = self.held_client.call('changes', since=HELD_PROBE_SINCE, fields='card', limit=1)
        self.assertEqual(answer['rows'], [])
        self.assertIs(answer['has_more'], False)
        self.assertEqual(answer['store'], head['store'])
        self.assertIsInstance(answer['version'], int)
        self.assertGreaterEqual(answer['version'], head['version'])
        self.assertEqual(answer['version'], self.held_client.call('changes', since=answer['version'])['version'])

    def test_store_and_reversed_version_reset_but_a_warm_process_only_refills(self):
        self.same()
        baseline = len(self.whole_reads())

        def store(method, params, answer):
            if method == 'changes':
                answer['store'] = 'a rebuilt catalog'
            return answer
        for kind, edit in (('store', store),
                     ('version', lambda method, params, answer: ({**answer, 'version': params['since'] - 1}
                                                      if method == 'changes' and params['since'] != HELD_PROBE_SINCE
                                                      else answer)),
                     ('process', lambda method, params, answer: ({**answer, 'process_witness': {'pid': 1, 'start_ticks': 2}}
                                                      if method == 'health' else answer))):
            with self.subTest(edit=edit):
                previous = self.held.claude_list.instance
                self.held_client.edit = edit
                if kind == 'process':
                    self.clock.value += 11
                self.same()
                self.assertGreater(len(self.whole_reads()), baseline)
                if kind == 'process':
                    self.assertEqual(self.held.claude_list.instance, previous)
                else:
                    self.assertNotEqual(self.held.claude_list.instance, previous)
                baseline = len(self.whole_reads())
                self.held_client.edit = None
                if kind == 'process':
                    self.clock.value += 11
                self.same()  # and back: each change of identity refills once more
                baseline = len(self.whole_reads())
                self.steady()

    def test_a_failed_follow_serves_the_last_good_list_then_follows_on(self):
        self.same()
        value = self.stored(next(r for r in self.records if r['owner'] == 'gone'
                                 and r.get('last_activity_at', 0) > NOW - 5 * DAY))
        value['pending_escalations'] = [{'id': 'during the gap'}]
        self.put(value)

        def fail(method, params):
            if method == 'changes':
                raise OSError('host gone')
        self.held_client.before = fail
        version = self.held.claude_list.snapshot.version
        self.held.claude_list.follow()
        answer = self.held.sessions(storeRef=self.held.store_ref, since=version)
        self.assertEqual(answer['version'], version)
        self.assertEqual(answer['sessions'], [])
        self.assertEqual(answer['host']['state'], 'not-answering')
        self.held_client.before = None
        self.steady()

    def test_a_host_without_questions_refills_on_the_follower_cadence(self):
        self.held_client.edit = lambda method, params, answer: (
            {k: v for k, v in answer.items() if k != 'questions'} if method == 'health' else answer)
        self.same()
        self.assertFalse(any(m == 'changes' for m, _ in self.held_client.calls))
        self.assertIsNone(self.held.claude_list.host_store)
        before = len(self.whole_reads())
        self.steady()
        self.assertEqual(len(self.whole_reads()), before)
        self.clock.value += 11
        self.same()
        self.assertGreater(len(self.whole_reads()), before)


class WindowRuleTests(unittest.TestCase):
    def test_in_window_is_list_views_window_on_summary_rows(self):
        rng, records = fixture(seed=3, n=400)
        for value in rng.sample(records, 20):
            value.pop('last_activity_at', None)
            value.pop('first_launched_at', None)
        for days in (0.5, 1, 7, 14, 30, 90):
            cutoff = NOW - days * DAY
            chosen = {r['execution_id'] for r in list_view(records, {'summary': True, 'window_days': days}, now=NOW)}
            self.assertEqual({r['execution_id'] for r in records if rules.in_window(rules.summary_of(r), cutoff)},
                             chosen, days)

    def test_the_card_writer_reads_the_archive_time_through_rules(self):
        from claude_headless.catalog import cards
        self.assertIs(cards.archived_at, rules.archived_ms)
        for archived, expected in (({'at': 5}, 5.0), ({'key': 'k'}, 0.0), ({}, None), ({'at': True}, None),
                                   ({'at': 'x'}, None), (None, None), (False, None), ('legacy', None),
                                   ({'at': float('nan')}, None)):
            self.assertEqual(rules.archived_ms(archived), expected, archived)


if __name__ == '__main__':
    unittest.main()
