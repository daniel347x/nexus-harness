"""The programs pane's role line, server side (server.LaunchRows): each listed session's launch row, read-only, from
its own launch stamp (a Claude host record's labels, an OpenCode session's metadata), else the usage ledger's
session_rows view (a stamped or backfilled read row), never a guess; the two listings gain launchRow additively and
change nothing else. Scratch databases only: no live host, OpenCode, ledger or History store is opened."""
import scratch_settings  # noqa: F401  (a scratch Library and lock home before any pane import)
import http.client
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server  # noqa: E402
import usage_db_store  # noqa: E402

STAMPED = 'cc-11111111-2222-4333-8444-555555555555'   # a Claude worker launched with a stamp
READ = 'cc-22222222-2222-4333-8444-555555555555'      # an older Claude seat: no stamp, a backfilled read row
OC_STAMPED = 'ses_stampedopencode01'                  # an OpenCode helper launched with a stamp
NEON_STAMPED = 'agy-44444444-2222-4333-8444-555555555555'  # a Neon execution launched with a stamp
NOTHING = 'ses_nothingrecorded01'                      # an OpenCode session nothing records a row for
LATER = 'cc-33333333-2222-4333-8444-555555555555'     # gains a ledger row after its first lookup


def stamp(row):
    return {'stamp_v': 1, 'row': row, 'row_by': 'default', 'leg': 1, 'launcher': 'oc_seat.quick'}


class Sources:
    """Scratch copies of the three sources in their real shapes (the host's sessions table, OpenCode's session_v2,
    the ledger through its own connect, which builds the session_rows view)."""

    def __init__(self, root):
        self.root = Path(root)
        self.host, self.opencode, self.usage = self.root / 'host.sqlite3', self.root / 'opencode.db', self.root / 'usage.sqlite'
        db = sqlite3.connect(self.host)
        db.execute('CREATE TABLE sessions(sid TEXT PRIMARY KEY, record TEXT NOT NULL)')
        db.executemany('INSERT INTO sessions VALUES (?, ?)', [
            (STAMPED[3:], json.dumps({'role': 'worker', 'labels': {'kind': 'seat', **stamp('IMPL.primary')}})),
            (READ[3:], json.dumps({'role': 'worker', 'labels': {'kind': 'seat'}}))])
        db.execute('CREATE TABLE agy_sessions(host_uuid TEXT PRIMARY KEY, labels_json TEXT NOT NULL)')
        db.execute('INSERT INTO agy_sessions VALUES (?, ?)', (NEON_STAMPED[4:], json.dumps(stamp('IMPL.repair'))))
        db.commit()
        db.close()
        db = sqlite3.connect(self.opencode)
        db.execute('CREATE TABLE session_v2(id TEXT PRIMARY KEY, metadata TEXT)')
        db.executemany('INSERT INTO session_v2 VALUES (?, ?)', [
            (OC_STAMPED, json.dumps({'kind': 'helper', **stamp('HELPER.quick')})), (NOTHING, json.dumps({'kind': 'seat'}))])
        db.commit()
        db.close()
        db = usage_db_store.connect(self.usage)
        db.execute("INSERT INTO sessions(id, backend) VALUES (?, 'claude')", (READ,))
        db.execute("INSERT INTO session_rows_read(session_id, codebook, code) VALUES (?, 't3', 'PROSE.docs')", (READ,))
        db.commit()
        db.close()

    def ledger_row(self, sid, code):
        db = sqlite3.connect(self.usage)
        db.execute("INSERT INTO sessions(id, backend, stamp_row) VALUES (?, 'claude', ?)", (sid, code))
        db.commit()
        db.close()

    def rows(self, clock=lambda: 0.0):
        return server.LaunchRows(host_db=self.host, opencode_db=self.opencode, usage_db=self.usage, clock=clock)


class LaunchRows(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='launch-rows-')
        self.addCleanup(shutil.rmtree, self.root, True)
        self.sources = Sources(self.root)

    def test_own_stamp_first_then_the_ledger_and_nothing_without_a_record(self):
        found = self.sources.rows().rows([STAMPED, READ, OC_STAMPED, NOTHING, 'not-an-id', None])
        self.assertEqual(found, {
            STAMPED: {'code': 'IMPL.primary', 'label': 'builds something new', 'source': 'stamp'},
            READ: {'code': 'PROSE.docs', 'label': 'documentation', 'source': 'read'},
            OC_STAMPED: {'code': 'HELPER.quick', 'label': 'helper of a quick worker', 'source': 'stamp'}})

    def test_a_neon_execution_stamp_is_read_from_its_typed_labels(self):
        found = self.sources.rows().rows([NEON_STAMPED])
        self.assertEqual(found, {NEON_STAMPED: {'code': 'IMPL.repair', 'label': 'fixes a defect, outside a chain',
                                                'source': 'stamp'}})

    def test_the_session_s_own_stamp_wins_over_the_ledger(self):
        self.sources.ledger_row(STAMPED, 'RESEARCH.measure')
        self.assertEqual(self.sources.rows().rows([STAMPED])[STAMPED]['code'], 'IMPL.primary')

    def test_attach_is_additive_and_leaves_rows_without_a_row_untouched(self):
        rows = [{'executionId': STAMPED, 'title': 'w', 'lineage': {'kind': 'seat'}}, {'executionId': None, 'title': 'native'},
                {'executionId': READ, 'title': 'r'}, 'not a row']
        out = self.sources.rows().attach(rows, 'executionId')
        self.assertEqual(out[0], {**rows[0], 'launchRow': {'code': 'IMPL.primary', 'label': 'builds something new', 'source': 'stamp'}})
        self.assertNotIn('launchRow', rows[0], 'the listed row itself is not changed')
        self.assertIs(out[1], rows[1])
        self.assertEqual(out[2]['launchRow']['source'], 'read')
        self.assertEqual(out[3], 'not a row')
        self.assertEqual(self.sources.rows().attach({'not': 'a list'}, 'id'), {'not': 'a list'})

    def test_missing_or_broken_sources_add_nothing_and_never_raise(self):
        empty = server.LaunchRows(host_db=Path(self.root) / 'absent', opencode_db=Path(self.root) / 'absent',
                                  usage_db=Path(self.root) / 'absent')
        self.assertEqual(empty.rows([STAMPED, OC_STAMPED]), {})
        broken = Path(self.root) / 'broken.sqlite3'
        broken.write_bytes(b'not a database at all' * 64)
        bad = server.LaunchRows(host_db=broken, opencode_db=broken, usage_db=broken)
        rows = [{'id': OC_STAMPED}]
        self.assertIs(bad.attach(rows, 'id')[0], rows[0])
        self.assertEqual(bad.missed, {}, 'a failed read caches no miss')

    def test_known_rows_are_kept_and_misses_are_read_again_after_their_wait(self):
        now = [100.0]
        launch = self.sources.rows(clock=lambda: now[0])
        self.assertEqual(launch.rows([LATER]), {})
        self.sources.ledger_row(LATER, 'IMPL.repair')
        now[0] += launch.MISS_SECONDS - 1
        self.assertEqual(launch.rows([LATER]), {}, 'a miss waits before it is read again')
        now[0] += 2
        self.assertEqual(launch.rows([LATER])[LATER], {'code': 'IMPL.repair', 'label': 'fixes a defect, outside a chain', 'source': 'stamp'})
        Path(self.sources.usage).unlink()
        self.assertEqual(launch.rows([LATER])[LATER]['code'], 'IMPL.repair', 'a known row is kept')

    def test_a_read_never_writes_its_sources(self):
        before = {path: path.read_bytes() for path in (self.sources.host, self.sources.opencode)}
        self.sources.rows().rows([STAMPED, OC_STAMPED, READ])
        self.assertEqual({path: path.read_bytes() for path in before}, before)


class Programs:
    def programs(self, **_):
        return {'schemaVersion': 1, 'backend': 'opencode', 'status': 'complete',
                'sessions': [{'id': OC_STAMPED, 'kind': 'helper', 'program': 'UHZREM', 'title': 'h'},
                             {'id': NOTHING, 'kind': 'seat', 'program': 'UHZREM', 'title': 's'}]}


class Routes(unittest.TestCase):
    """The OpenCode programs listing through the real handler: launchRow added, every other key as it was."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='launch-rows-routes-')
        self.addCleanup(shutil.rmtree, self.root, True)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.opencode_programs = Programs()
        self.httpd.launch_rows = Sources(self.root).rows()
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def test_the_programs_listing_gains_launch_row_and_keeps_its_shape(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        connection.request('GET', '/api/opencode/programs?view=week')
        response = connection.getresponse()
        reply = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, 200)
        expected = Programs().programs()
        self.assertEqual(set(reply) - {'launchRow'}, set(expected))
        helper, seat = reply['sessions']
        self.assertEqual(helper, {**expected['sessions'][0],
                                  'launchRow': {'code': 'HELPER.quick', 'label': 'helper of a quick worker', 'source': 'stamp'}})
        self.assertEqual(seat, expected['sessions'][1])


if __name__ == '__main__':
    unittest.main()
