"""U2: the marks that predate the layer as kinds on /api/marks/<kind> (stars, showcase, bookmarks, session-notes,
view-roots), each over its existing store with no change to its file. Twin pane servers over twin scratch Libraries:
every change goes through the old route on one and the kind on the other, and the two files must stay byte-identical,
while a GET never changes a byte and the old routes answer as before."""
import scratch_settings  # Must precede every project import (including server's lazy stores).
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
import unittest
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import marks
import mark_document
import mark_files
import server
from bookmarks import Bookmarks
from oc_pins import SessionPins
from session_notes import SessionNotes
from showcase import Showcase
from view_roots import ViewRoots


class Clock:
    def __init__(self, now=1700000000.0):
        self.now = now

    def __call__(self):
        self.now += 1
        return self.now


PROGRAM, OTHER = 'program:ABC123', 'program:XYZ789'
SESSION = 'session:claude:cc-11111111-2222-4333-8444-555555555555'
SUBAGENT = SESSION + '/agent-a1bc_2-x'
OPENCODE = 'session:opencode:ses_abcdef123456'
FILES = {'stars': 'session-pins.json', 'showcase': 'sidebar-showcase.json', 'bookmarks': 'program-bookmarks.json',
         'session-notes': 'session-notes.json', 'view-roots': 'view-roots.json'}
OLD = {'stars': ('/api/pins', 'pins'), 'showcase': ('/api/showcase', 'showcase'),
       'bookmarks': ('/api/bookmarks', 'bookmarks'), 'session-notes': ('/api/session-notes', 'notes')}


def stores(home, clock):
    """Every legacy store over one scratch Library (home/library/app-marks) and lock home (home/locks)."""
    marks_dir, locks = home / 'library' / 'app-marks', home / 'locks'
    made = {}
    for name, cls in (('stars', SessionPins), ('showcase', Showcase), ('bookmarks', Bookmarks),
                      ('session-notes', SessionNotes)):
        made[name] = cls(marks_dir / FILES[name], locks / (FILES[name] + '.lock'), clock=clock)
    made['view-roots'] = ViewRoots(marks_dir / FILES['view-roots'], locks / 'view-roots.json.lock', clock=clock)
    return made


class Pane:
    """One ephemeral pane server: the old routes over `stores`, and the marks route's kinds over the same instances."""

    def __init__(self, case, home, clock, metadata=None):
        self.home, self.stores = home, stores(home, clock)
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        s = self.stores
        httpd.session_pins, httpd.showcase, httpd.bookmarks = s['stars'], s['showcase'], s['bookmarks']
        httpd.session_notes, httpd.view_roots = s['session-notes'], s['view-roots']
        httpd.marks = marks.Registry({
            'stars': marks.StarsKind(s['stars']), 'showcase': marks.ShowcaseKind(s['showcase']),
            'bookmarks': marks.BookmarksKind(s['bookmarks']), 'session-notes': marks.SessionNotesKind(s['session-notes']),
            'view-roots': marks.ViewRootsKind(s['view-roots'], metadata=metadata)})
        self.httpd = httpd
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
        case.addCleanup(stop)

    def path(self, kind):
        return self.stores[kind].path

    def bytes(self, kind):
        path = self.path(kind)
        return path.read_bytes() if path.exists() else None

    def request(self, route, method='GET', data=None, raw=None):
        payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        conn.putrequest(method, route)
        if payload is not None:
            conn.putheader('Content-Type', 'application/json')
            conn.putheader('Content-Length', str(len(payload)))
        conn.endheaders(payload)
        reply = conn.getresponse()
        read = reply.read()
        conn.close()
        return reply.status, json.loads(read) if read else None


def kind_set(changes):
    return {'schemaVersion': 1, 'set': changes}


class Twins(unittest.TestCase):
    """Twin panes: `old` driven through the old routes, `new` through /api/marks/<kind>, same clock readings."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir='/tmp/opencode'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.old = Pane(self, self.tmp / 'old', Clock())
        self.new = Pane(self, self.tmp / 'new', Clock())

    def seed(self, kind, document):
        """The same legacy file in both Libraries, written as its store writes it (json, indent 1, UTF-8)."""
        body = json.dumps(document, ensure_ascii=False, indent=1).encode('utf-8')
        for pane in (self.old, self.new):
            pane.path(kind).parent.mkdir(parents=True, exist_ok=True)
            pane.path(kind).write_bytes(body)
        return body

    def same(self, kind):
        self.assertEqual(self.old.bytes(kind), self.new.bytes(kind), f'{kind}: the kind wrote other bytes than the old route')

    def kind(self, kind, rev=None, pane=None):
        route = f'/api/marks/{kind}' + (f'?rev={quote(rev, safe="")}' if rev is not None else '')
        return (pane or self.new).request(route)


class CoherentViewRootSnapshots(unittest.TestCase):
    """A second real store writer starts inside publish/read, never as two sequential API calls."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'view-roots.json'
        self.lock = Path(folder.name) / 'locks' / 'view-roots.json.lock'
        self.store = ViewRoots(self.path, self.lock, clock=lambda: 1000.0)
        self.other = ViewRoots(self.path, self.lock, clock=lambda: 2000.0)
        self.kind = marks.ViewRootsKind(self.store, metadata=lambda: lambda *args: ('New name', 'Description'))
        self.key = 'node:ap:ROOTA1'
        self.store.apply(op('visit', key=self.key, root=root('[ap:ROOTA1]')))

    def interleave_write(self, body):
        locked, publish = mark_files.locked, mark_files.publish
        main, started, done, failures, committed = threading.get_ident(), [False], threading.Event(), [], []
        def second():
            try:
                self.other.apply(op('note', key=self.key, note='B words after A committed'))
            except BaseException as error:
                failures.append(error)
            finally:
                done.set()
        worker = threading.Thread(target=second)
        @contextmanager
        def scheduled(lock):
            with locked(lock):
                yield
            if threading.get_ident() == main and started[0]:
                assert done.wait(3), 'B should finish after A releases its existing flock'
        def publishing(target, body):
            publish(target, body)
            if target == self.path and threading.get_ident() == main:
                committed.append((marks.mark_document._stamp(self.path), json.loads(self.path.read_bytes())))
                if not started[0]:
                    started[0] = True
                    worker.start()
        with patch.object(mark_files, 'locked', scheduled), patch.object(mark_files, 'publish', publishing):
            reply = self.kind.write(None, body)
        worker.join(3)
        assert done.is_set() and not failures
        revision, document = committed[0]
        expected = self.kind.envelope(revision, self.store._reply(document))
        assert {k: v for k, v in reply.items() if k not in marks.note_saves.RESULT_FIELDS} == expected
        if body.get('op') == 'note' or 'set' in body:
            assert reply['current'] == 'A words' and reply['snapshotRevision'] == revision
        final = self.kind.read(None, None)
        assert final['revision'] != reply['revision']
        assert final['entries']['view:' + self.key]['note'] == 'B words after A committed'

    def test_u03_direct_op_reply_captures_its_own_committed_witness(self):
        self.interleave_write(op('note', key=self.key, note='A words'))

    def test_u03_set_reply_captures_the_last_ops_locked_snapshot(self):
        self.interleave_write(kind_set({'view:' + self.key: {'note': 'A words'}}))

    def test_u03_describe_reply_captures_its_own_committed_witness(self):
        self.interleave_write(op('describe', keys=[self.key]))

    def test_u03_get_entries_and_revision_are_one_locked_snapshot(self):
        first = self.kind.read(None, None)
        locked, read_document = mark_files.locked, mark_files.read_document
        main, depth, started, done, failures = threading.get_ident(), [0], [False], threading.Event(), []
        def second():
            try:
                self.other.apply(op('note', key=self.key, note='B words'))
            except BaseException as error:
                failures.append(error)
            finally:
                done.set()
        worker = threading.Thread(target=second)
        @contextmanager
        def scheduled(lock):
            if threading.get_ident() != main:
                with locked(lock):
                    yield
                return
            with locked(lock):
                depth[0] += 1
                try:
                    yield
                finally:
                    depth[0] -= 1
            if started[0] and depth[0] == 0:
                assert done.wait(3)
        def reading(target):
            if target == self.path and threading.get_ident() == main and not started[0]:
                started[0] = True
                worker.start()
                if depth[0] == 0:  # The old facade's revision was already taken, without its store flock.
                    assert done.wait(3)
            return read_document(target)
        with patch.object(mark_files, 'locked', scheduled), patch.object(mark_files, 'read_document', reading):
            reply = self.kind.read(None, None)
        worker.join(3)
        assert done.is_set() and not failures
        assert reply == first
        assert self.kind.read(None, None)['entries']['view:' + self.key]['note'] == 'B words'

    def test_u03_conditional_get_does_not_hide_damage_or_copy_it(self):
        for damaged in (b'{broken words', b'["wrong root words"]'):
            self.path.write_bytes(damaged)
            with self.assertRaises(marks.MarkError) as failure:
                self.kind.read(None, marks.mark_document._stamp(self.path))
            assert (failure.exception.code, failure.exception.status) == (502, 'read-failure')
            assert self.path.read_bytes() == damaged
            assert not list(self.path.parent.glob(self.path.name + '.unreadable-*'))


class PinKinds(Twins):
    STARS = {'schemaVersion': 1,
             'pins': {PROGRAM: {'pinned_at': 1600000000.5, 'mark': 'keep', 'note': 'kept field'},
                      SESSION: {'pinned_at': 1600000001}},
             'lineage': {'from': 'cut-over 2026-10-31', 'at': 1600000002},
             'retained': {OTHER: {'pinned_at': 1500000000, 'mark': 'keep', 'extra': [1, 2]}}}

    def test_stars_read_as_the_old_route_and_round_trip_byte_identical(self):
        original = self.seed('stars', self.STARS)
        status, reply = self.kind('stars')
        old = self.old.request('/api/pins')[1]
        assert status == 200 and reply == {'schemaVersion': 1, 'kind': 'stars', 'revision': reply['revision'],
                                           'entries': old['pins']}
        assert set(reply['entries']) == {PROGRAM, SESSION} and reply['entries'][PROGRAM]['note'] == 'kept field'
        assert self.new.bytes('stars') == original  # a GET never writes
        steps = [  # (old route body, kind set)
            ({'key': OTHER, 'pinned': True}, {OTHER: {}}),                 # retained entry back whole
            ({'key': OTHER, 'pinned': False}, {OTHER: None}),              # retained again
            ({'key': SUBAGENT, 'pinned': True}, {SUBAGENT: {}}),           # a new session star
            ({'key': SUBAGENT, 'pinned': False}, {SUBAGENT: None}),        # session off deletes outright
            ({'key': PROGRAM, 'pinned': True}, {PROGRAM: {}}),             # repeated star keeps every field
        ]
        self.drive(steps)
        assert self.new.bytes('stars') == original  # the round trip came back to the very bytes it started from
        self.drive([  # Keep through both, byte for byte (an entry's field order follows the store's own edits)
            ({'key': PROGRAM, 'mark': None}, {PROGRAM: {'mark': None}}),
            ({'key': PROGRAM, 'mark': 'keep'}, {PROGRAM: {'pinned_at': 1, 'mark': 'keep'}}),  # server fields ignored
            ({'key': OTHER, 'mark': 'keep'}, {OTHER: {'mark': 'keep'}}),  # retained: Keep invents no star
            ({'key': OTHER, 'pinned': True}, {OTHER: {}}),
            ({'key': OTHER, 'mark': None}, {OTHER: {'mark': None}}),
            ({'key': OTHER, 'pinned': False}, {OTHER: None}),
        ])
        assert json.loads(original)['lineage'] == json.loads(self.new.bytes('stars'))['lineage']

    def drive(self, steps):
        for old_body, change in steps:
            assert self.old.request('/api/pins', 'POST', {'schemaVersion': 1, **old_body})[0] == 200
            status, written = self.new.request('/api/marks/stars', 'POST', kind_set(change))
            assert status == 200, written
            assert written['entries'] == self.old.request('/api/pins')[1]['pins'], change
            self.same('stars')

    def test_keep_never_invents_a_star_and_a_plain_value_keeps_keep(self):
        self.seed('stars', self.STARS)
        reply = self.new.request('/api/marks/stars', 'POST', kind_set({OTHER: {'mark': 'keep'}}))[1]
        assert OTHER not in reply['entries']  # retained, not active: Keep is not a star
        reply = self.new.request('/api/marks/stars', 'POST', kind_set({OPENCODE: {'mark': 'keep'}}))[1]
        assert OPENCODE not in reply['entries']
        reply = self.new.request('/api/marks/stars', 'POST', kind_set({PROGRAM: {}}))[1]
        assert reply['entries'][PROGRAM]['mark'] == 'keep'  # {} on an active star changes nothing
        reply = self.new.request('/api/marks/stars', 'POST', kind_set({PROGRAM: {'mark': None}, OPENCODE: {}}))[1]
        assert 'mark' not in reply['entries'][PROGRAM] and OPENCODE in reply['entries']
        assert self.new.stores['stars'].standing()['state'] == 'ok'  # the lineage R4 trusts is still there

    def test_showcase_bookmarks_and_notes_round_trip_byte_identical(self):
        cases = {
            'showcase': ({'schemaVersion': 1, 'showcase': {PROGRAM: {'pinned_at': 1600000000}}},
                         [({'key': SESSION, 'pinned': True}, {SESSION: {}}), ({'key': PROGRAM, 'pinned': True}, {PROGRAM: {}}),
                          ({'key': SESSION, 'pinned': False}, {SESSION: None})]),
            'bookmarks': ({'schemaVersion': 1, 'bookmarks': {PROGRAM: {'pinned_at': 1600000000}}},
                          [({'key': OTHER, 'pinned': True}, {OTHER: {}}), ({'key': PROGRAM, 'pinned': True}, {PROGRAM: {'pinned_at': 5}}),
                           ({'key': OTHER, 'pinned': False}, {OTHER: None})]),
            'session-notes': ({'schemaVersion': 1, 'notes': {SESSION: {'pinned_at': 1600000000, 'note': 'Line one\nline two'}}},
                              [({'key': OPENCODE, 'note': '  New\r\nnote  '}, {OPENCODE: {'note': '  New\r\nnote  '}}),
                               ({'key': SESSION, 'note': 'Line one\nline two'}, {SESSION: {'note': 'Line one\nline two', 'pinned_at': 1}}),
                               ({'key': OPENCODE, 'note': ''}, {OPENCODE: None})]),
        }
        for kind, (document, steps) in cases.items():
            with self.subTest(kind=kind):
                original = self.seed(kind, document)
                route, payload = OLD[kind]
                status, reply = self.kind(kind)
                assert status == 200 and reply['entries'] == self.old.request(route)[1][payload]
                assert self.new.bytes(kind) == original
                for old_body, change in steps:
                    assert self.old.request(route, 'POST', {'schemaVersion': 1, **old_body})[0] == 200
                    status, written = self.new.request(f'/api/marks/{kind}', 'POST', kind_set(change))
                    assert status == 200, written
                    assert written['entries'] == self.old.request(route)[1][payload]
                    self.same(kind)
                assert self.new.bytes(kind) == original

    def test_a_note_set_to_empty_removes_it_and_an_edit_keeps_the_first_time(self):
        self.seed('session-notes', {'schemaVersion': 1, 'notes': {SESSION: {'pinned_at': 1600000000, 'note': 'a'}}})
        reply = self.new.request('/api/marks/session-notes', 'POST', kind_set({SESSION: {'note': 'b'}}))[1]
        noted = reply['entries'][SESSION].pop('noted')  # when the text last changed: stamped by the store, additive
        assert reply['entries'][SESSION] == {'pinned_at': 1600000000, 'note': 'b'} and noted > 1600000000
        reply = self.new.request('/api/marks/session-notes', 'POST', kind_set({SESSION: {'note': '   '}}))[1]
        assert reply['entries'] == {}

    def test_keys_values_and_bodies_are_checked_before_anything_is_written(self):
        original = self.seed('stars', self.STARS)
        bad = {
            'stars': [{'program:abc': {}}, {'item:' + SESSION[8:] + '@msg': {}}, {'view:node:ap:ABC': {}}, {PROGRAM: 1},
                      {PROGRAM: {'mark': 'other'}}, {'session:claude:cc-nope': {}}, {OPENCODE: {}, 'program:x': None}],
            'showcase': [{'view:node:ap:ABC': {}}, {PROGRAM: []}, {'program:abc': {}}],
            'bookmarks': [{SESSION: {}}, {'program:abc': {}}, {PROGRAM: 'yes'}],
            'session-notes': [{PROGRAM: {'note': 'x'}}, {SESSION: {}}, {SESSION: {'note': 1}}, {SESSION: {'note': 'x' * 16001}}],
        }
        for kind, sets in bad.items():
            for change in sets:
                status, reply = self.new.request(f'/api/marks/{kind}', 'POST', kind_set(change))
                assert (status, reply['status']) == (400, 'schema'), (kind, change, reply)
            for body in ({'schemaVersion': 1, 'set': {}}, {'schemaVersion': 2, 'set': {PROGRAM: {}}}, {'set': {PROGRAM: {}}},
                         {'schemaVersion': 1, 'set': {PROGRAM: {}}, 'key': PROGRAM}, {'schemaVersion': 1, 'key': PROGRAM, 'pinned': True},
                         {'schemaVersion': 1, 'set': {f'program:A{n:05d}': {} for n in range(101)}}):
                status, reply = self.new.request(f'/api/marks/{kind}', 'POST', body)
                assert (status, reply['status']) == (400, 'schema'), (kind, body)
            assert self.new.request(f'/api/marks/{kind}?x=1')[0] == 400
        assert self.new.bytes('stars') == original
        for kind in ('showcase', 'bookmarks', 'session-notes'):
            assert self.new.bytes(kind) is None  # nothing was created

    def test_rev_answers_unchanged_until_any_writer_changes_the_file(self):
        self.seed('stars', self.STARS)
        first = self.kind('stars')[1]
        assert self.kind('stars', first['revision']) == (200, {'schemaVersion': 1, 'kind': 'stars',
                                                                'revision': first['revision'], 'unchanged': True})
        # A script (oc.sh starred, star_new_program) writes the same file through its own SessionPins: seen by the next read.
        store = self.new.stores['stars']
        SessionPins(store.path, store.lock_path, clock=Clock(1800000000)).set(OPENCODE)
        status, reply = self.kind('stars', first['revision'])
        assert status == 200 and OPENCODE in reply['entries'] and reply['revision'] != first['revision']
        absent = self.kind('bookmarks')[1]
        assert absent == {'schemaVersion': 1, 'kind': 'bookmarks', 'revision': '0', 'entries': {}}

    def test_an_unreadable_or_unparseable_file_answers_502_and_keeps_its_bytes(self):
        for kind in ('stars', 'showcase', 'bookmarks', 'session-notes'):
            with self.subTest(kind=kind):
                path = self.new.path(kind)
                path.parent.mkdir(parents=True, exist_ok=True)
                for junk in (b'{not json', b'[1, 2]'):
                    path.write_bytes(junk)
                    status, reply = self.kind(kind)
                    assert (status, reply['status'], reply['schemaVersion']) == (502, 'read-failure', 1), (kind, junk)
                    assert path.read_bytes() == junk  # a GET never copies aside
                    assert self.new.request(OLD[kind][0])[1][OLD[kind][1]] == {}  # the old route: as before, empty
                path.unlink()
                path.mkdir()  # unreadable as a file
                assert self.kind(kind)[0] == 502
                assert self.new.request(f'/api/marks/{kind}', 'POST', kind_set({SESSION if kind == 'session-notes' else PROGRAM:
                                                                                 {'note': 'x'} if kind == 'session-notes' else {}}))[0] == 502
                path.rmdir()

    def test_the_server_registry_wraps_the_very_stores_the_old_routes_use(self):
        registry = server._marks
        assert registry.kind('stars').store is server._session_universe.pins
        assert registry.kind('showcase').store is server._showcase
        assert registry.kind('bookmarks').store is server._bookmarks
        assert registry.kind('session-notes').store is server._session_notes
        assert registry.kind('view-roots').store is server._view_roots
        assert registry.kind('view-roots').metadata is not None
        assert set(marks.KINDS) == {'round-reads', 'view-saved', 'model-choices', 'item-tags', 'stars', 'showcase',
                                    'bookmarks', 'session-notes', 'view-roots', 'item-favorites'}


BATCH = {'schemaVersion': 1,
         'pins': {'program:BATCH1': {'pinned_at': 1600000000.5, 'mark': 'keep', 'note': 'kept'},
                  SESSION: {'pinned_at': 1600000001}},
         'lineage': {'from': 'cut-over 2026-10-31', 'at': 1600000002},
         'retained': {'program:GONE01': {'pinned_at': 1500000000, 'extra': [1, 2]}}}


class PromisedBatches(Twins):
    """U16: one POST set over a PinsKind store is one promised batch — every key validated first,
    one publication under the store's existing locks, an operation receipt with per-key prior and
    result values, and 502 unconfirmed (the uncertain receipt, never a partial commit, never an
    invented success) when the one publication itself fails. A no-effect set on a damaged file
    answers 502 read-failure, as a GET does, and publishes nothing."""

    def batch_set(self, changes, operationId='op-1', kind='stars'):
        body = {'schemaVersion': 1, 'set': changes}
        if operationId is not None:
            body['operationId'] = operationId
        return self.new.request(f'/api/marks/{kind}', 'POST', body)

    def test_a_multi_key_set_publishes_once_and_answers_a_confirmed_receipt(self):
        self.seed('stars', BATCH)
        real, calls = mark_files.publish, []
        path = self.new.path('stars')

        def counting(target, body):
            calls.append(target)
            return real(target, body)
        with patch.object(mark_files, 'publish', counting):
            status, reply = self.batch_set({'program:BATCH2': {}, 'program:GONE01': {}, 'program:BATCH1': None})
        assert status == 200, reply
        assert calls == [path], 'one promised batch publishes exactly once'
        receipt = reply['operation']
        assert (receipt['id'], receipt['kind'], receipt['entity'], receipt['status']) == ('op-1', 'stars', None, 'confirmed')
        assert 'error' not in receipt and list(receipt['keys']) == ['program:BATCH2', 'program:GONE01', 'program:BATCH1']
        fresh = reply['entries']['program:BATCH2']['pinned_at']
        assert receipt['keys']['program:BATCH2'] == {'prior': None, 'result': {'pinned_at': fresh}, 'status': 'confirmed'}
        assert receipt['keys']['program:GONE01']['prior'] is None
        assert receipt['keys']['program:GONE01']['result'] == {'pinned_at': 1500000000, 'extra': [1, 2]}
        assert receipt['keys']['program:BATCH1']['prior'] == {'pinned_at': 1600000000.5, 'mark': 'keep', 'note': 'kept'}
        assert receipt['keys']['program:BATCH1']['result'] is None
        # The reply's entries and revision are the batch's own committed witness.
        assert reply['entries'] == json.loads(self.new.bytes('stars'))['pins']
        assert reply['revision'] == marks.mark_document._stamp(path)
        assert json.loads(self.new.bytes('stars'))['retained']['program:BATCH1']['note'] == 'kept'

    def test_a_receipt_without_a_client_id_gets_a_server_id_and_per_key_kinds_stay_exact(self):
        self.seed('stars', BATCH)
        status, reply = self.batch_set({'program:BATCH2': {}}, operationId=None)
        assert status == 200 and isinstance(reply['operation']['id'], str) and reply['operation']['id']
        for bad in ('', 7, 'x' * 4097):
            assert self.batch_set({'program:BATCH2': {}}, operationId=bad)[1]['status'] == 'schema'
        # U04's note path and U03's view-roots keep their exact body grammar: no operationId.
        for kind, changes in (('session-notes', {SESSION: {'note': 'x'}}), ('view-roots', {'view:node:ap:ROOTA1': {'note': 'x'}})):
            status, reply = self.new.request(f'/api/marks/{kind}', 'POST', {'schemaVersion': 1, 'operationId': 'op-1', 'set': changes})
            assert (status, reply['status']) == (400, 'schema'), (kind, reply)

    def test_showcase_and_bookmarks_sets_answer_the_same_receipt(self):
        for kind, key in (('showcase', SESSION), ('bookmarks', OTHER)):
            with self.subTest(kind=kind):
                status, reply = self.batch_set({key: {}}, kind=kind)
                assert status == 200, reply
                assert reply['operation']['status'] == 'confirmed'
                assert reply['operation']['keys'][key] == {'prior': None, 'result': reply['entries'][key], 'status': 'confirmed'}

    def test_a_later_key_validation_failure_refuses_the_whole_batch_before_any_lock(self):
        self.seed('stars', BATCH)
        before = self.new.bytes('stars')

        def refused(target, body):
            raise AssertionError('a refused batch must not publish')
        with patch.object(mark_files, 'publish', refused):
            status, reply = self.batch_set({'program:BATCH2': {}, 'program:oops': {}})
        assert (status, reply['status']) == (400, 'schema')
        assert self.new.bytes('stars') == before

    def test_a_failed_publication_answers_uncertain_with_no_partial_commit(self):
        self.seed('stars', BATCH)
        before = self.new.bytes('stars')

        def failing(target, body):
            raise OSError('publication refused')
        with patch.object(mark_files, 'publish', failing):
            status, reply = self.batch_set({'program:BATCH2': {}, 'program:BATCH1': None})
        # Today's client reads only the HTTP status: 200 let the press look saved. Base answered 502.
        assert status == 502, reply
        assert (reply['schemaVersion'], reply['status'], reply['kind']) == (1, 'unconfirmed', 'stars')
        assert reply['error'] == 'the store could not confirm the save; nothing was half-applied'
        receipt = reply['operation']
        assert (receipt['id'], receipt['kind'], receipt['entity'], receipt['status']) == ('op-1', 'stars', None, 'uncertain')
        assert 'OSError' in receipt['error']
        assert receipt['keys']['program:BATCH2']['prior'] is None
        assert receipt['keys']['program:BATCH1']['prior'] == {'pinned_at': 1600000000.5, 'mark': 'keep', 'note': 'kept'}
        for key in ('program:BATCH2', 'program:BATCH1'):
            assert receipt['keys'][key]['status'] == 'uncertain' and 'result' not in receipt['keys'][key]
        assert self.new.bytes('stars') == before  # nothing was half-applied
        assert reply['entries'] == json.loads(before)['pins']  # an honest fresh read, never a guess
        assert 'revision' in reply

    def test_a_failed_publication_whose_fresh_read_fails_invents_no_entries(self):
        """Publication fails, then the one fresh read fails: 502 and the receipt, with no invented entries."""
        self.seed('stars', BATCH)
        before = self.new.bytes('stars')

        def failing(target, body):
            raise OSError('publication refused')

        real = marks.PinsKind.current

        def fail_once(kind):
            fail_once.calls += 1
            if fail_once.calls == 1:
                raise mark_document.ReadFailure('stars cannot be read: injected one-time read failure')
            return real(kind)
        fail_once.calls = 0

        with patch.object(mark_files, 'publish', failing), patch.object(marks.PinsKind, 'current', fail_once):
            status, reply = self.batch_set({'program:BATCH2': {}})
        assert status == 502, reply
        assert reply['status'] == 'unconfirmed'
        assert reply['error'] == 'the store could not confirm the save; nothing was half-applied'
        receipt = reply['operation']
        assert (receipt['id'], receipt['kind'], receipt['entity'], receipt['status']) == ('op-1', 'stars', None, 'uncertain')
        assert 'OSError' in receipt['error']
        assert receipt['keys']['program:BATCH2']['prior'] is None and 'result' not in receipt['keys']['program:BATCH2']
        assert 'entries' not in reply and 'revision' not in reply
        assert reply['kind'] == 'stars'
        assert self.new.bytes('stars') == before
        assert fail_once.calls == 1  # the one injected read is the failure branch's fresh read, not a second guess

    def test_a_failed_publication_that_a_fresh_read_proves_committed_answers_confirmed(self):
        """The file was replaced and the raise was after that: a fresh read of every result answers 200 confirmed."""
        self.seed('stars', BATCH)
        real = mark_files.publish

        def wrote_then_failed(target, body):
            real(target, body)
            raise OSError('read-back refused')

        with patch.object(mark_files, 'publish', wrote_then_failed):
            status, reply = self.batch_set({'program:BATCH2': {}, 'program:BATCH1': None})
        assert status == 200, reply
        receipt = reply['operation']
        assert receipt['status'] == 'confirmed' and 'error' not in receipt and receipt['id'] == 'op-1'
        assert receipt['keys']['program:BATCH2']['result'] == reply['entries']['program:BATCH2']
        assert receipt['keys']['program:BATCH1']['result'] is None
        assert 'program:BATCH1' not in reply['entries'] and 'program:BATCH2' in reply['entries']
        on_disk = json.loads(self.new.bytes('stars'))['pins']
        assert 'program:BATCH2' in on_disk and 'program:BATCH1' not in on_disk

    def test_a_resent_operation_reconciles_against_what_committed(self):
        self.seed('stars', BATCH)
        body = {'schemaVersion': 1, 'operationId': 'op-9', 'set': {'program:BATCH2': {}, 'program:BATCH1': None}}
        first = self.new.request('/api/marks/stars', 'POST', body)[1]
        again = self.new.request('/api/marks/stars', 'POST', body)[1]  # the first reply was lost
        assert again['operation']['id'] == 'op-9' and again['operation']['status'] == 'confirmed'
        assert again['operation']['keys']['program:BATCH1']['prior'] is None  # already unstarred
        assert again['operation']['keys']['program:BATCH2']['prior'] == first['operation']['keys']['program:BATCH2']['result']
        # The resent receipt still carries the whole retained entry as evidence for an exact Undo.
        assert json.loads(self.new.bytes('stars'))['retained']['program:BATCH1']['note'] == 'kept'

    def test_the_batch_reply_is_its_own_committed_witness_not_a_post_lock_reread(self):
        self.seed('stars', BATCH)
        store = self.new.stores['stars']
        other = SessionPins(store.path, store.lock_path, clock=Clock(1800000000))
        locked, real_publish = mark_files.locked, mark_files.publish
        started, done, failures, worker = [False], threading.Event(), [], [None]
        who = threading.local()  # the request thread versus the second writer it schedules

        def second():
            who.later = True
            try:
                other.set('program:LATER1')
            except BaseException as error:
                failures.append(error)
            finally:
                done.set()

        @contextmanager
        def scheduled(lock):
            with locked(lock):
                yield
            if not getattr(who, 'later', False) and started[0]:
                assert done.wait(3), 'the second writer finishes after the batch releases its flock'

        def publishing(target, body):
            real_publish(target, body)
            if target == store.path and not getattr(who, 'later', False) and not started[0]:
                started[0] = True
                worker[0] = threading.Thread(target=second)
                worker[0].start()

        with patch.object(mark_files, 'locked', scheduled), patch.object(mark_files, 'publish', publishing):
            status, reply = self.batch_set({'program:BATCH2': {}})
        worker[0].join(3)
        assert done.is_set() and not failures
        assert status == 200
        assert 'program:BATCH2' in reply['entries'] and 'program:LATER1' not in reply['entries']
        assert reply['operation']['keys']['program:BATCH2']['result'] == reply['entries']['program:BATCH2']
        assert reply['revision'] != marks.mark_document._stamp(store.path)  # a later writer moved the file on
        assert 'program:LATER1' in json.loads(self.new.bytes('stars'))['pins']  # it did commit, after the witness


    def test_a_restarted_server_reads_exactly_what_the_receipt_confirmed(self):
        self.seed('stars', BATCH)
        status, reply = self.batch_set({'program:BATCH2': {}, 'program:BATCH1': None})
        assert status == 200
        store = self.new.stores['stars']
        fresh = SessionPins(store.path, store.lock_path)  # what a restarted pane server would construct
        assert fresh.all() == reply['entries']
        standing = fresh.standing()
        assert standing['state'] == 'ok'  # the lineage R4 trusts survived the batch
        assert json.loads(self.new.bytes('stars'))['lineage'] == BATCH['lineage']
        assert json.loads(self.new.bytes('stars'))['retained']['program:BATCH1'] == {
            'pinned_at': 1600000000.5, 'mark': 'keep', 'note': 'kept'}

    def test_a_no_effect_set_on_a_damaged_file_answers_read_failure(self):
        """Four no-effect sets × two damage shapes: 502 read-failure, file untouched, one copy, no canonical publish.

        Red before the fix (the route confirms an empty document). Green after.
        """
        cases = (
            ('stars', 'truncated', None),
            ('stars', 'non-object', None),
            ('stars', 'truncated', {'mark': 'keep'}),
            ('stars', 'non-object', {'mark': 'keep'}),
            ('showcase', 'truncated', None),
            ('showcase', 'non-object', None),
            ('bookmarks', 'truncated', None),
            ('bookmarks', 'non-object', None),
        )
        for kind, shape, value in cases:
            with self.subTest(kind=kind, shape=shape, value=value):
                payload = self.new.stores[kind]._payload
                document = {'schemaVersion': 1, payload: {PROGRAM: {'pinned_at': 1}, OTHER: {'pinned_at': 2}}}
                self.seed(kind, document)
                status, initial = self.kind(kind)
                assert status == 200 and PROGRAM in initial['entries'] and OTHER in initial['entries'], initial
                path = self.new.path(kind)
                healthy = path.read_bytes()
                damaged = healthy[:-1] if shape == 'truncated' else b'[1, 2]'
                for stale in path.parent.glob(path.name + '.unreadable-*'):
                    stale.unlink()
                path.write_bytes(damaged)
                calls = []
                real = mark_files.publish

                def recording(target, body):
                    calls.append(Path(target))
                    return real(target, body)

                with patch.object(mark_files, 'publish', recording):
                    status, reply = self.batch_set({PROGRAM: value}, kind=kind)
                copies = list(path.parent.glob(path.name + '.unreadable-*'))
                assert status == 502, reply
                assert reply['schemaVersion'] == 1 and reply['status'] == 'read-failure', reply
                assert 'entries' not in reply and 'operation' not in reply and 'revision' not in reply, reply
                assert reply['error'].startswith(f'{kind} cannot be read: '), reply['error']
                if shape == 'non-object':
                    assert reply['error'] == f'{kind} cannot be read: expected a JSON object', reply['error']
                assert path.read_bytes() == damaged
                assert len(copies) == 1 and copies[0].read_bytes() == damaged
                assert path not in calls, calls

    def test_a_no_effect_set_on_a_healthy_file_answers_the_in_lock_witness(self):
        """Control: a no-effect set on a healthy file stays 200 confirmed, from the file, and publishes nothing."""
        self.seed('stars', {'schemaVersion': 1, 'pins': {PROGRAM: {'pinned_at': 1}, OTHER: {'pinned_at': 2}}})
        path = self.new.path('stars')
        before = path.read_bytes()

        def refused(target, body):
            raise AssertionError('a no-effect set on a healthy file publishes nothing')

        with patch.object(mark_files, 'publish', refused):
            status, reply = self.batch_set({'program:CCCCCC': None})
        assert status == 200, reply
        assert reply['operation']['status'] == 'confirmed'
        assert reply['entries'] == json.loads(before)['pins']
        assert reply['revision'] == marks.mark_document._stamp(path)
        assert path.read_bytes() == before

    def test_a_no_effect_set_on_an_absent_file_answers_confirmed_empty(self):
        """Control: a no-effect set on an absent file stays 200 confirmed, entries {}, and creates nothing."""
        path = self.new.path('stars')
        assert not path.exists()

        def refused(target, body):
            raise AssertionError('a no-effect set on an absent file publishes nothing')

        with patch.object(mark_files, 'publish', refused):
            status, reply = self.batch_set({'program:CCCCCC': None})
        assert status == 200, reply
        assert reply['entries'] == {} and reply['operation']['status'] == 'confirmed'
        assert reply['revision'] == '0'
        assert not path.exists()

    def test_a_changing_set_on_a_damaged_file_preserves_then_publishes(self):
        """Control: a changing ★ on a damaged file stays U03's preserve-then-replace, 200 confirmed."""
        self.seed('stars', {'schemaVersion': 1, 'pins': {PROGRAM: {'pinned_at': 1}, OTHER: {'pinned_at': 2}}})
        path = self.new.path('stars')
        damaged = path.read_bytes()[:-1]
        for stale in path.parent.glob(path.name + '.unreadable-*'):
            stale.unlink()
        path.write_bytes(damaged)
        calls = []
        real = mark_files.publish

        def recording(target, body):
            calls.append(Path(target))
            return real(target, body)

        with patch.object(mark_files, 'publish', recording):
            status, reply = self.batch_set({'program:CCCCCC': {}})
        copies = list(path.parent.glob(path.name + '.unreadable-*'))
        assert status == 200, reply
        assert reply['operation']['status'] == 'confirmed'
        assert 'program:CCCCCC' in reply['entries']
        assert reply['entries'] == json.loads(path.read_bytes())['pins']
        assert reply['revision'] == marks.mark_document._stamp(path)
        assert path.read_bytes() != damaged
        assert len(copies) == 1 and copies[0].read_bytes() == damaged
        assert path in calls


def root(handle, **extra):
    return {'id': 1, 'root': True, 'kind': 'node', 'handle': handle, 'how': 'node', 'name': None, 'from': 'outside', **extra}


def op(name, **fields):
    return {'schemaVersion': 1, 'op': name, **fields}


class RecentRoots(Twins):
    def envelope_of(self, old):
        """The old route's list as the kind's envelope (entries keyed view:<root key>, in its order)."""
        return {'entries': {'view:' + c['key']: {k: v for k, v in c.items() if k != 'key'} for c in old['roots']},
                'limit': old['limit'], 'limits': old['limits'], 'notedMax': old['notedMax']}

    def both(self, change):
        status_old, old = self.old.request('/api/view/roots', 'POST', change)
        status_new, new = self.new.request('/api/marks/view-roots', 'POST', change)
        assert status_old == status_new, (change, old, new)
        if status_old == 200:
            assert {k: new[k] for k in ('entries', 'limit', 'limits', 'notedMax')} == self.envelope_of(old), change
            assert new.get('opened') == old.get('opened')
            assert (new['schemaVersion'], new['kind']) == (1, 'view-roots')
        self.same('view-roots')
        return new

    def test_the_history_ops_answer_the_envelope_and_write_the_same_bytes(self):
        self.both(op('visit', key='node:ap:ROOTA1', root=root('[ap:ROOTA1]'), device='phone'))
        self.both(op('save', key='node:ap:ROOTA1', entries=[root('[ap:ROOTA1]'), {'id': 2, 'handle': '[ap:DIG001]', 'how': 'node'}],
                     cursor=1, device='phone'))
        self.both(op('visit', key='node:ap:ROOTB2', root=root('[ap:ROOTB2]'), device='desktop'))
        opened = self.both(op('open', key='node:ap:ROOTA1', device='desktop'))['opened']
        assert opened['key'] == 'node:ap:ROOTA1' and len(opened['entries']) == 2
        self.both(op('note', key='node:ap:ROOTB2', note='Why it matters\n**bold**'))
        self.both(op('limit', limit=10))
        self.both(op('remove', key='node:ap:ROOTA1'))
        missing = self.both(op('open', key='node:ap:ROOTA1'))
        assert missing is not None
        reply = self.new.request('/api/marks/view-roots', 'POST', op('note', key='node:ap:NOPE11', note='x'))
        assert reply[0] == 404 and reply[1]['status'] == 'missing'
        assert self.new.request('/api/marks/view-roots', 'POST', op('fly', key='node:ap:ROOTB2'))[1]['status'] == 'schema'

    def test_the_list_reads_as_the_old_route_in_its_order_and_a_key_opens_one_root_unchanged(self):
        for i, key in enumerate(('node:ap:ROOTA1', 'node:ap:ROOTB2', 'dock:ap:DOCK01')):
            self.old.request('/api/view/roots', 'POST', op('visit', key=key, root=root('[ap:%s]' % key.split(':')[-1])))
        self.new.path('view-roots').parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.old.path('view-roots'), self.new.path('view-roots'))
        before = self.new.bytes('view-roots')
        status, reply = self.kind('view-roots')
        old = self.old.request('/api/view/roots')[1]
        assert status == 200 and {k: reply[k] for k in ('entries', 'limit', 'limits', 'notedMax')} == self.envelope_of(old)
        assert list(reply['entries']) == ['view:dock:ap:DOCK01', 'view:node:ap:ROOTB2', 'view:node:ap:ROOTA1']
        status, one = self.new.request('/api/marks/view-roots?key=' + quote('node:ap:ROOTA1', safe=''))
        assert status == 200 and one['opened'] == self.old.request('/api/view/roots?key=node%3Aap%3AROOTA1')[1]['opened']
        assert list(one['entries']) == list(reply['entries'])  # nothing was visited or reordered
        assert self.new.request('/api/marks/view-roots?key=node%3Aap%3ANOPE11')[0] == 404
        assert self.new.request('/api/marks/view-roots?key=nope')[0] == 400
        assert self.new.bytes('view-roots') == before
        assert self.kind('view-roots', reply['revision'])[1]['unchanged'] is True

    def test_set_notes_or_removes_a_root(self):
        for key in ('node:ap:ROOTA1', 'node:ap:ROOTB2'):
            self.both(op('visit', key=key, root=root('[ap:%s]' % key.split(':')[-1])))
        self.old.request('/api/view/roots', 'POST', op('note', key='node:ap:ROOTA1', note='kept'))
        self.old.request('/api/view/roots', 'POST', op('remove', key='node:ap:ROOTB2'))
        written = self.new.request('/api/marks/view-roots', 'POST',
                                   kind_set({'view:node:ap:ROOTA1': {'note': 'kept', 'count': 99}, 'view:node:ap:ROOTB2': None}))[1]
        assert list(written['entries']) == ['view:node:ap:ROOTA1'] and written['entries']['view:node:ap:ROOTA1']['note'] == 'kept'
        self.same('view-roots')
        for change in ({'view:nope': None}, {'program:ABC123': None}, {'view:node:ap:ROOTA1': {'note': 'x' * 16001}},
                       {'view:node:ap:ROOTA1': {}}, {'view:node:ap:ROOTA1': 'x'}):
            assert self.new.request('/api/marks/view-roots', 'POST', kind_set(change))[0] == 400, change
        assert self.new.request('/api/marks/view-roots', 'POST', kind_set({'view:node:ap:NOPE11': {'note': 'x'}}))[0] == 404

    def test_root_note_4001_and_16000_exact_through_both_aliases_and_set(self):
        key, vkey = 'node:ap:ROOTA1', 'view:node:ap:ROOTA1'
        self.both(op('visit', key=key, root=root('[ap:ROOTA1]')))
        for length in (4001, 16000):
            text = 'first ' + '界' * (length - 11) + ' last'
            reply = self.both(op('note', key=key, note=text))
            assert reply['entries'][vkey]['note'] == text
            assert self.old.request('/api/view/roots?key=' + quote(key))[1]['opened']['note'] == text
            changed = text.replace('first', 'FIRST', 1)
            assert self.old.request('/api/view/roots', 'POST', op('note', key=key, note=changed))[0] == 200
            status, reply = self.new.request('/api/marks/view-roots', 'POST', kind_set({vkey: {'note': changed}}))
            assert status == 200 and reply['entries'][vkey]['note'] == changed
            self.same('view-roots')
        before = self.new.bytes('view-roots')
        assert self.new.request('/api/marks/view-roots', 'POST', kind_set({vkey: {'note': 'x' * 16001}}))[0] == 400
        assert self.new.bytes('view-roots') == before

    def test_describe_goes_through_the_kind_with_the_servers_reader(self):
        asked = []

        def metadata():
            def read(kind, handle):
                asked.append((kind, handle))
                return 'Root name', 'First line\nsecond'
            return read
        pane = Pane(self, self.tmp / 'describe', Clock(), metadata=metadata)
        pane.request('/api/marks/view-roots', 'POST', op('visit', key='node:ap:ROOTA1', root=root('[ap:ROOTA1]')))
        status, reply = pane.request('/api/marks/view-roots', 'POST', op('describe', keys=['node:ap:ROOTA1']))
        assert status == 200 and asked == [('node', '[ap:ROOTA1]')]
        assert reply['entries']['view:node:ap:ROOTA1']['root']['name'] == 'Root name'
        assert self.new.request('/api/marks/view-roots', 'POST', op('describe', keys=['node:ap:ROOTA1']))[0] == 400

    def test_an_unparseable_list_answers_502_and_keeps_its_bytes(self):
        path = self.new.path('view-roots')
        path.parent.mkdir(parents=True, exist_ok=True)
        for junk in (b'{not json', b'[]'):
            path.write_bytes(junk)
            assert self.kind('view-roots')[0] == 502 and path.read_bytes() == junk
            assert self.new.request('/api/view/roots')[1]['roots'] == []  # the old route: as before


class UncachedRead(Twins):
    """U17: uncached=1 re-reads a same-stamp restore; a pins GET pairs entries with the in-lock witness."""

    def test_stars_uncached_sees_a_same_stamp_restore_and_a_rev_poll_does_not(self):
        status, written = self.new.request('/api/marks/stars', 'POST', kind_set({PROGRAM: {}}))
        assert status == 200
        rev = written['revision']
        assert self.new.request('/api/marks/stars?rev=' + quote(rev, safe=''))[1]['unchanged'] is True
        path = self.new.path('stars')
        stat = path.stat()
        raw = path.read_bytes()
        restored = raw.replace(b'1700000001.0', b'1700000002.0', 1)
        assert restored != raw and len(restored) == len(raw)
        path.write_bytes(restored)
        os.utime(path, ns=(stat.st_mtime_ns, stat.st_mtime_ns))
        assert self.new.request('/api/marks/stars?rev=' + quote(rev, safe=''))[1]['unchanged'] is True
        status, fresh = self.new.request('/api/marks/stars?uncached=1&rev=' + quote(rev, safe=''))
        assert status == 200 and fresh.get('unchanged') is not True
        assert fresh['entries'][PROGRAM]['pinned_at'] == 1700000002.0

    def test_view_roots_uncached_sees_a_same_stamp_restore(self):
        status, written = self.new.request('/api/marks/view-roots', 'POST', {
            'schemaVersion': 1, 'op': 'visit', 'key': 'node:ap:ROOTA1',
            'root': {'id': 1, 'root': True, 'handle': '[ap:ROOTA1]', 'how': 'node', 'name': 'Root one'}})
        assert status == 200
        rev = written['revision']
        path = self.new.path('view-roots')
        stat = path.stat()
        raw = path.read_bytes()
        restored = raw.replace(b'Root one', b'Root two', 1)
        assert restored != raw and len(restored) == len(raw)
        path.write_bytes(restored)
        os.utime(path, ns=(stat.st_mtime_ns, stat.st_mtime_ns))
        assert self.new.request('/api/marks/view-roots?rev=' + quote(rev, safe=''))[1]['unchanged'] is True
        status, fresh = self.new.request('/api/marks/view-roots?uncached=1')
        assert status == 200 and fresh['entries']['view:node:ap:ROOTA1']['root']['name'] == 'Root two'

    def test_pins_full_read_pairs_entries_with_the_in_lock_witness(self):
        self.new.request('/api/marks/stars', 'POST', kind_set({PROGRAM: {}}))
        with patch('marks.mark_document._stamp', return_value='stale-outside-stamp'):
            status, reply = self.new.request('/api/marks/stars')
        assert status == 200 and reply['revision'] != 'stale-outside-stamp'
        assert PROGRAM in reply['entries']
        shot = self.new.stores['stars'].snapshot()
        assert shot['revision'] == reply['revision']
        assert shot['pins'] == reply['entries']


if __name__ == '__main__':
    unittest.main()
