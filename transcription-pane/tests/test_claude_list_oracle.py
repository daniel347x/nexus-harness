"""The Claude list store against today's code (design [ap:K2BBKL] §11.4, review [ap:GJ7LXY] change 8a).

One scripted sequence over a real core's Catalog (the Reader off: the core answers v1 and ``changes`` from its
cards, as :mod:`test_claude_held_rows` does): fill, then record changes, a new Manager in an ended Manager's cwd,
a star on an old program, OpenCode evidence admitting a shared unit, the clock crossing the window's edge, a
refill after a warm host restart, and ``view=all`` asked for then swept. After every follow the store's complete
full answer — every page, in order — must equal today's ``_sessions`` answer row for row, plus the current no-
``since`` server attachments (``label_sessions``, ``apply_names``, ``launch_rows.attach``). Handles, ``observedAt``
and elapsed-time fields are normalized: handles are per-process tokens, ``observedAt`` is the store's own
observation time, and elapsed fields are measurements as of that time, never changes.
"""
import scratch_settings  # noqa: F401  (first: the pane's tests never read live settings)
import copy
import os
from dataclasses import replace
from pathlib import Path
import random
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_live import HELD_IDLE_SECONDS, HELD_SWEEP_SECONDS, ClaudeFacade  # noqa: E402  (puts scripts/ on the path)
from claude_reader import ClaudeReader  # noqa: E402
from claude_list_oracle import OracleFacade, oracle_walk  # noqa: E402
from oc_history_settings import load  # noqa: E402
from universe import UniverseEvidence  # noqa: E402
import claude_launch  # noqa: E402

from test_claude_held_rows import CatalogClient, Clock, DAY, MONO, NOW, fixture, open_host, record  # noqa: E402

OLD_CORE = 'ZZZZZZ'
SHARED_CORE = 'YYYYYY'
ENDED_CWD = '/tmp/oracle-ended-manager'
ELAPSED = ('settled_age_seconds', 'collected_settled_age_seconds')


def oracle_fixture(seed=7, n=260):
    """The usual Programs fixture, with the three rows the scripted steps need planted before the host opens."""
    rng, records = fixture(seed=seed, n=n)
    managers = [r for r in records if r.get('role') == 'Manager' and not r.get('archived')]
    ended = next((r for r in managers if r.get('state') in ('exited', 'collected', 'launch_failed')), None)
    if ended is None:  # the seeded fixture should always have one; keep the test independent of the seed's luck
        ended = managers[0]
        ended.update(state='exited', owner='gone', exit_code=0, initialized=True)
    ended['cwd'] = ENDED_CWD                     # alone in its cwd, so its successor starts as None
    ended['last_activity_at'] = NOW - 6 * DAY    # inside the 7-day week now, outside it after the clock moves
    ended['first_launched_at'] = NOW - 6 * DAY - 60
    records.append(record(rng, 9001, age=200 * DAY, core=OLD_CORE, role='worker'))
    records.append(record(rng, 9002, age=200 * DAY, core=SHARED_CORE, role='worker'))
    return rng, records, ended


def _normalize_refs(row):
    """Handles are per-process tokens: assert they exist, name them by identity for the comparison."""
    execution = row.get('executionId')
    if 'storeRef' in row:
        row['storeRef'] = '<store>'
    if 'sessionRef' in row:
        row['sessionRef'] = f'<session:{execution}>'
    if 'targetRef' in row:
        row['targetRef'] = f'<target:{execution}>'
    for scope in row.get('scopes') or ():
        if isinstance(scope, dict) and 'scopeRef' in scope:
            scope['scopeRef'] = f"<scope:{execution}:{scope.get('label')}>"
    successor = row.get('successor')
    if isinstance(successor, dict):
        _normalize_refs(successor)


def normalize_rows(rows):
    """The answer's rows without what is legitimately per-process or per-observation."""
    rows = copy.deepcopy(rows)
    for row in rows:
        row.pop('observedAt', None)
        for key in ELAPSED:
            if key in row:
                row[key] = '<elapsed>'
        for key in ('silence', 'silence_observation'):
            value = row.get(key)
            if isinstance(value, dict):
                for field in value:
                    if 'age' in field or 'elapsed' in field or field == 'seconds':
                        value[field] = '<elapsed>'
        _normalize_refs(row)
    return rows


def walk_store(facade, *, view='week', role=None, since=None):
    """The actual public path: a full walk over one snapshot, or one delta. Returns (rows, first, last)."""
    kwargs = {'storeRef': facade.store_ref, **({'view': view} if role is None else {'role': role})}
    if since is not None:
        kwargs['since'] = since
    answer = facade.sessions(**kwargs)
    first, rows, cursor = answer, list(answer['sessions']), answer.get('nextCursor')
    while cursor:
        answer = facade.sessions(**{**kwargs, 'cursor': cursor})
        rows.extend(answer['sessions'])
        cursor = answer.get('nextCursor')
    return rows, first, answer


class ClaudeListOracleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'state'
        self.clock, self.mono = Clock(NOW), Clock(MONO)
        self.rng, self.records, self.ended = oracle_fixture()
        # The current no-since server attachments' two inputs, chosen before the host opens: one row carries a
        # launch stamp (launch_rows.attach) and one a chosen display name (apply_names).
        self.launch_source = next(r for r in self.records if not r.get('archived')
                                  and r.get('last_activity_at', 0) > NOW - 7 * DAY and r.get('owner') == 'gone')
        self.launch_source['labels'] = {'stamp_v': 1, 'row': 'MGR_TOOL', 'row_by': 'default', 'leg': 1}
        self.named = next(r for r in self.records if not r.get('archived')
                          and r.get('last_activity_at', 0) > NOW - 7 * DAY and r is not self.launch_source)
        self.host = open_host(self.root, self.records, self.clock, self.mono)
        self.addCleanup(lambda: (self.host.store.db.close(), os.close(self.host.host_lock)))
        self.settings = replace(load(), library_dir=str(Path(self.temp.name) / 'library'),
                                lock_dir=str(Path(self.temp.name) / 'locks'))
        self.evidence = UniverseEvidence(settings=self.settings, ledger=lambda: {})
        self.client = CatalogClient(self.host)
        self.reader = ClaudeReader([])
        self.names = claude_launch.SessionNames(path=Path(self.temp.name) / 'names.json',
                                                lock_path=Path(self.temp.name) / 'names.lock')
        self.names.set(self.named['native_uuid'], 'Oracle Named Row')
        self.oracle = OracleFacade(self.reader, self.client, universe_state=self.evidence, clock=self.clock,
                                   spawn=lambda work: work(), names=self.names)
        self.facade = ClaudeFacade(self.reader, self.client, universe_state=self.evidence, clock=self.clock,
                                   spawn=lambda work: work(), names=self.names)
        self.oracle.claude_list.autostart = False
        self.facade.claude_list.autostart = False
        # The fixture asks for the Programs week and the Manager list, as the pane does at load.
        self.facade.claude_list.request_view('week')
        self.facade.claude_list.request_view('Manager')
        # The current no-since server attachments, as `_claude_route` applies them to today's answer.
        import server as pane_server
        self.launch_rows = pane_server.LaunchRows(host_db=self.root / 'host.sqlite3',
                                                  opencode_db=self.root / 'absent-opencode.db',
                                                  usage_db=self.root / 'absent-usage.db')
        self.facade.list_launch_rows = self.launch_rows  # the store applies the launch row itself at row build

    def put(self, value):
        self.host.store.put('sessions', value['native_uuid'], value)

    def stored(self, value):
        return self.host.store.get('sessions', value['native_uuid'])

    def follow(self, *views):
        """One synchronous follow with the desired views registered first, as the prompt's test seam asks."""
        for view in ('week',) + views:
            self.facade.claude_list.request_view(view)
        self.facade.claude_list.follow()

    def expected(self, *, view='week', role=None):
        """Today's full answer, then the current no-since server attachments, as one list."""
        rows, answer, host_load = oracle_walk(self.oracle, view=view, role=role)
        self.reader.label_sessions(rows)
        claude_launch.apply_names(rows, self.names.all())
        rows = self.launch_rows.attach(rows, 'executionId')
        return rows, answer, host_load

    def assert_same(self, *, view='week', role=None):
        """One instant's comparison: the store's complete full answer equals today's, row for row and in order."""
        self.clock.value += 0.001  # as between two real requests; v1's walk plan is cached under its first page
        want, oracle_answer, host_load = self.expected(view=view, role=role)
        got, first, last = walk_store(self.facade, view=view, role=role)
        label = f'{role or view}'
        self.assertIs(first.get('delta'), False, label)
        self.assertEqual(first.get('removed') or [], [], label)
        normal_got, normal_want = normalize_rows(got), normalize_rows(want)
        self.assertEqual(sorted(row['executionId'] for row in normal_got),
                         sorted(row['executionId'] for row in normal_want), label)
        # Ties inside one priority/creation key have no order the contract promises: today's is an artifact of the
        # old _host_list's window-then-extras grouping, and the browser places rows itself. Content is compared row
        # by row by id (below), and each answer must be ordered by today's _order_records priority.
        self.assertEqual(sorted(normal_got, key=lambda row: row['executionId']),
                         sorted(normal_want, key=lambda row: row['executionId']), label)
        for rows in (normal_got, normal_want):
            self.assertEqual([row['executionId'] for row in self.facade._order_records([dict(row) for row in rows])],
                             [row['executionId'] for row in rows], label)
        for row in got:
            self.assertIsInstance(row.get('observedAt'), (int, float), label)
        self.assertEqual(last.get('listWindowDays'), oracle_answer.get('listWindowDays'), label)
        self.assertEqual(first.get('hostLoad'), host_load, label)
        self.assertTrue(isinstance(last.get('version'), str) and last.get('version'), label)
        return got

    def test_the_full_answers_match_the_oracle_through_the_scripted_sequence(self):
        # 1. Fill, then changes: a finished record's record-only write, answered by a delta and by the next full.
        self.follow()
        rows = self.assert_same()
        self.follow()
        self.assert_same()
        version = walk_store(self.facade, view='week')[2]['version']
        target = next(r for r in rows if r.get('lifecycle') == 'ended' and not r.get('trimmed'))
        value = self.stored(next(v for v in self.records if v['execution_id'] == target['executionId']))
        value['pending_escalations'] = [{'id': 'oracle-change', 'resolved': True}]
        self.put(value)
        self.follow()
        delta, delta_first, _ = walk_store(self.facade, view='week', since=version)
        self.assertTrue(delta_first['delta'])
        self.assertIn(target['executionId'], [row['executionId'] for row in delta])
        self.assert_same()

        # 2. A new Manager in the ended Manager's cwd: the ended row's successor moves to it, in both views.
        successor = record(random.Random(99), 9100, age=60, core=None, live=True, role='Manager')
        successor['cwd'] = ENDED_CWD
        self.put(successor)
        self.follow()
        rows = self.assert_same()
        ended = next(r for r in rows if r['executionId'] == self.ended['execution_id'])
        self.assertEqual(ended['successor']['executionId'], successor['execution_id'])
        self.assert_same(role='Manager')

        # 3. A star on an old program: its old member enters the week view.
        self.evidence.pins.set('program:' + OLD_CORE)
        self.follow()
        rows = self.assert_same()
        old_member = next(r['execution_id'] for r in self.records
                          if r.get('program') == f'[ap:{OLD_CORE}]')
        self.assertIn(old_member, [row['executionId'] for row in rows])

        # 4. OpenCode evidence admitting a shared unit: an old member enters through its program's unit.
        self.evidence.publish('opencode', [{'key': 'opencode:ses_oracleevidence', 'program': SHARED_CORE,
                                           'manager': False, 'live': False,
                                           'last_at': int((NOW - 60) * 1000)}])
        self.follow()
        rows = self.assert_same()
        shared_member = next(r['execution_id'] for r in self.records
                             if r.get('program') == f'[ap:{SHARED_CORE}]')
        self.assertIn(shared_member, [row['executionId'] for row in rows])

        # 5. The clock crosses the window's edge: the ended Manager leaves the week view, the pinned and shared stay,
        #    and a delta since the previous version names it as removed.
        before = walk_store(self.facade, view='week')[2]['version']
        self.clock.value += 3 * DAY
        self.mono.value += 3 * DAY
        self.follow()
        delta_rows, delta_first, _ = walk_store(self.facade, view='week', since=before)
        self.assertIn(self.ended['execution_id'], delta_first.get('removed') or [])
        self.assertTrue(delta_first.get('delta'))
        rows = self.assert_same()
        self.assertNotIn(self.ended['execution_id'], [row['executionId'] for row in rows])
        self.assertIn(shared_member, [row['executionId'] for row in rows])
        self.assert_same(role='Manager')

        # 6. A warm host restart: a new process_witness (the health read is due after ten seconds) serves the
        #    held snapshot, then refills and diffs.
        self.clock.value += 11
        self.mono.value += 11
        self.client.edit = lambda method, params, answer: (
            {**answer, 'process_witness': {'pid': 424242, 'start_ticks': 777}} if method == 'health' else answer)
        self.follow()
        self.assert_same()

        # 7. view=all asked for, then swept: the wider snapshot answers as today, and the week still does after
        #    the store lets the rows no asked-for view selects go.
        self.follow('all')
        self.assert_same(view='all')
        self.clock.value += HELD_IDLE_SECONDS + HELD_SWEEP_SECONDS + 5
        self.mono.value += HELD_IDLE_SECONDS + HELD_SWEEP_SECONDS + 5
        self.follow()
        self.assert_same()
        self.assert_same(role='Manager')


if __name__ == '__main__':
    unittest.main()
