"""C8 through the real migrated owning stores and the real Handler routes.

Every test seeds a private, migrated ``engine.sqlite3`` through ``_mark_store_fixture`` and drives the actual
store methods and HTTP routes: item stars, session notes, saved views and View's recent roots. The C8 protocol
(two actors, retry, merge, kept versions) is unchanged; the JSON document, its recovery sidecars and its
publication boundaries are gone, so a save is one MarkStore transaction.
"""
import sys
import http.client
import json
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
import hashlib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import T0, scenario, seed_view  # noqa: E402  (also sets the pane and scripts paths)

import marks  # noqa: E402
import note_saves  # noqa: E402
import server  # noqa: E402
from item_stars import ItemStars  # noqa: E402
from mark_document import MarkDocument  # noqa: E402
from session_notes import SessionNotes  # noqa: E402
from view_roots import ViewRoots  # noqa: E402

KINDS = ('item', 'session', 'view-saved', 'view-roots')
CHANNELS = ('item', 'session-alias', 'session-marks', 'saved', 'roots-alias', 'roots-marks', 'roots-set')
KIND_OF = {'item': 'item', 'session-alias': 'session', 'session-marks': 'session', 'saved': 'view-saved',
           'roots-alias': 'view-roots', 'roots-marks': 'view-roots', 'roots-set': 'view-roots'}
A = 'first\nsecond\nthird\n'
B = 'FIRST\nsecond\nthird\n'
C = 'first\nsecond\nTHIRD\n'
JOINED = 'FIRST\nsecond\nTHIRD\n'


def view_id(suffix):
    return 'vw_' + hashlib.sha256(('w5a-p6b-' + suffix).encode()).hexdigest()[:16]


class Backend:
    """The real migrated stores of one kind over a private engine store; no files are read or written."""

    def __init__(self, path, kind):
        self.path, self.kind = Path(path), kind
        self.now = 100.0
        clock = lambda: self.now
        if kind == 'item':
            self.store = ItemStars(clock=clock)
        elif kind == 'session':
            self.store = SessionNotes(clock=clock)
        elif kind == 'view-roots':
            self.store = ViewRoots(clock=clock)
        else:
            self.store = None
        self.adapter = (marks.ViewSavedKind(MarkDocument('view-saved', 'view_saved', clock=clock))
                        if kind == 'view-saved' else
                        marks.ViewRootsKind(self.store) if kind == 'view-roots' else None)
        self.key = self.key_for('X')

    def key_for(self, suffix):
        if self.kind == 'item':
            return 'item:opencode:ses_notes000' + suffix + '@msg_note'
        if self.kind == 'session':
            return 'session:opencode:ses_notes000' + suffix
        return 'view:' + view_id(suffix)

    def create(self, key=None):
        key = key or self.key
        if self.kind == 'item':
            self.store.star(key, lambda: ({'kind': 'message', 'session': 'opencode:ses_notes000' + key[-8:],
                                           'role': 'assistant', 'label': {'title': 'captured item'}},
                                          {'key': key, 'text': 'saved body'}))
        elif self.kind == 'view-saved':
            seed_view(self.path, ref=self.root_ref(key), view_id=key[len('view:'):])
        elif self.kind == 'view-roots':
            seed_view(self.path, ref=self.root_ref(key), view_id=key[len('view:'):])

    @staticmethod
    def root_ref(key):
        return '[ap:N' + key[len('view:'):][-10:].upper() + ']'

    def save(self, payload, key=None):
        key = key or self.key
        if self.kind in ('item', 'session'):
            return self.store.save_note(key, payload)
        if self.kind == 'view-saved':
            return self.adapter.write(None, {'set': {key: payload}})
        return self.store.apply({'schemaVersion': 1, 'op': 'note', 'key': key[len('view:'):], **payload})

    def legacy(self, text, key=None):
        key = key or self.key
        if self.kind == 'item':
            return self.store.note(key, text)
        if self.kind == 'session':
            return self.store.set_note(key, text)
        return self.save({'note': text}, key)

    def entry(self, key=None):
        key = key or self.key
        if self.kind == 'item':
            return self.store.get(key)[0] or {}
        if self.kind == 'session':
            return self.store.get(key) or {}
        if self.kind == 'view-saved':
            return self.adapter.store.read()['entries'].get(key, {})
        return next((card for card in self.store.read()['roots'] if card['key'] == key[len('view:'):]), {})

    def current(self, key=None):
        return self.entry(key).get('note') or ''

    def versions(self, key=None):
        key = key or self.key
        if self.kind == 'view-roots':
            return self.store.note_versions(key[len('view:'):])
        if self.kind == 'view-saved':
            return self.adapter.store.note_versions(key)
        return self.store.note_versions(key)

    def seed(self, text=A, key=None):
        self.create(key)
        return self.save({'base': '', 'text': text, 'operationId': 'seed'}, key)

    def restart(self):
        return Backend(self.path, self.kind)


@pytest.fixture(params=KINDS)
def backend(tmp_path, monkeypatch, request):
    path, _settings = scenario(tmp_path, monkeypatch)
    result = Backend(path, request.param)
    result.seed()
    return result


class Pane:
    def __init__(self, backend, channel):
        self.channel, self.backend = channel, backend
        backend.seed()
        backend.seed('Y stays', backend.key_for('Y'))
        store = backend.store
        kind = backend.kind
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.item_stars = store if kind == 'item' else None
        self.httpd.session_notes = store if kind == 'session' else None
        self.httpd.view_roots = store if kind == 'view-roots' else None
        adapter = (marks.SessionNotesKind(store) if kind == 'session' else
                   marks.ViewRootsKind(store) if kind == 'view-roots' else
                   backend.adapter if kind == 'view-saved' else None)
        self.httpd.marks = marks.Registry({adapter.name: adapter} if adapter else {})
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    def route(self):
        return {'item': '/api/item-stars', 'session-alias': '/api/session-notes',
                'session-marks': '/api/marks/session-notes', 'saved': '/api/marks/view-saved',
                'roots-alias': '/api/view/roots', 'roots-marks': '/api/marks/view-roots',
                'roots-set': '/api/marks/view-roots'}[self.channel]

    def body(self, payload, key=None):
        key = key or self.backend.key
        if self.channel in ('item', 'session-alias'):
            return {'schemaVersion': 1, 'key': key, **payload}
        if self.channel in ('roots-alias', 'roots-marks'):
            return {'schemaVersion': 1, 'op': 'note', 'key': key[len('view:'):], **payload}
        return {'schemaVersion': 1, 'set': {key: payload}}

    def versions_route(self, key=None):
        key = key or self.backend.key
        route = self.route()
        if self.channel in ('roots-alias', 'roots-marks', 'roots-set'):
            key = key[len('view:'):]
        return route + '?key=' + key + '&versions=1'

    def versions(self, key=None):
        """The kind's exact note versions: through its ?versions=1 route when it serves one, else its owning store."""
        if self.channel == 'saved':  # ViewSavedKind serves note versions only through its store, not the route
            return 200, self.backend.versions(key)
        return self.request(versions=True, key=key)

    def request(self, payload=None, *, key=None, actor='read', versions=False, raw_body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        route = self.versions_route(key) if versions else self.route()
        body = raw_body if raw_body is not None else self.body(payload, key) if payload is not None else None
        conn.request('GET' if body is None else 'POST', route,
                     json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None,
                     {'Content-Type': 'application/json', 'X-U04-Actor': actor, **(headers or {})})
        reply = conn.getresponse()
        result = reply.status, json.loads(reply.read())
        conn.close()
        return result


@pytest.fixture(params=CHANNELS)
def pane(tmp_path, monkeypatch, request):
    path, _settings = scenario(tmp_path, monkeypatch)
    result = Pane(Backend(path, KIND_OF[request.param]), request.param)
    yield result
    result.close()


def exact_versions(query):
    return {entry['text'] for entry in query['versions']}


def start(action):
    result = {}

    def run():
        try:
            result['value'] = action()
        except BaseException as error:
            result['error'] = error
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


def finish(thread, result):
    thread.join(10)
    assert not thread.is_alive(), 'scheduled actor did not finish'
    if 'error' in result:
        raise result['error']
    return result['value']


@pytest.mark.parametrize('incoming,expected,outcome', [(C, JOINED, 'merged'), ('another first\nsecond\nthird\n', 'another first\nsecond\nthird\n', 'keptBoth'), ('', '', 'keptBoth')], ids=['N1-disjoint', 'N2-overlap', 'N4-delete'])
def test_N1_N2_N4_real_two_actor_held_ACK(pane, incoming, expected, outcome):
    """A's real canonical write is committed but its Handler ACK is held while B writes through the real route."""
    held, release = threading.Event(), threading.Event()
    original = server.Handler._json

    def reply(handler, status, data):
        if handler.server is pane.httpd and handler.headers.get('X-U04-Actor') == 'A' and status == 200:
            held.set()
            assert release.wait(10)
        return original(handler, status, data)
    with patch.object(server.Handler, '_json', reply):
        thread, first = start(lambda: pane.request({'base': A, 'text': B, 'operationId': 'desktop'}, actor='A'))
        try:
            assert held.wait(5), first
            assert pane.backend.current() == B
            status, second = pane.request({'base': A, 'text': incoming, 'operationId': 'phone'}, actor='B')
            assert status == 200 and second['outcome'] == outcome and second['current'] == expected
            assert pane.backend.current() == expected
            status, versions = pane.versions()
            assert status == 200 and {B, incoming, A, expected} <= exact_versions(versions)
            assert second['snapshotRevision'] == versions['snapshotRevision']
            assert pane.backend.current(pane.backend.key_for('Y')) == 'Y stays'
        finally:
            release.set()
        status, first = finish(thread, first)
        assert status == 200 and first['current'] == B
        assert first['snapshotRevision'] != second['snapshotRevision']


def test_N3_N11_captured_X_waits_while_Y_and_X_history_move(pane):
    held, release = threading.Event(), threading.Event()
    original = server.Handler._bounded_json
    key = pane.backend.key

    def read(handler, limit):
        body = original(handler, limit)
        if handler.server is pane.httpd and handler.headers.get('X-U04-Actor') == 'captured-X':
            held.set()
            assert release.wait(10)
        return body
    with patch.object(server.Handler, '_bounded_json', read):
        thread, pending = start(lambda: pane.request({'base': A, 'text': B, 'operationId': 'captured-X'}, actor='captured-X'))
        try:
            assert held.wait(5)
            assert pane.request({'base': 'Y stays', 'text': 'Y opened and saved', 'operationId': 'Y'}, key=pane.backend.key_for('Y'))[0] == 200
            if pane.backend.kind == 'view-saved':
                pane.backend.adapter.write(None, {'set': {key: {'root_kind': 'node', 'root_ref': '[ap:NOTEX2]',
                                                                'renderSpec': {'root': '[ap:NOTEX2]'}, 'whole': True}}})
            elif pane.backend.kind == 'view-roots':
                pane.backend.store.apply({'schemaVersion': 1, 'op': 'open', 'key': key[len('view:'):], 'device': 'desktop'})
            elif pane.backend.kind == 'item':
                pane.backend.store.unstar(key)  # A captured note still belongs to the retained X, never opened Y.
        finally:
            release.set()
        status, result = finish(thread, pending)
    assert status == 200 and result['current'] == B and pane.backend.current() == B
    assert pane.backend.current(pane.backend.key_for('Y')) == 'Y opened and saved'


def test_N5_N6_N7_legacy_replacement_retry_and_later_based_writer(pane):
    legacy = 'legacy submitted words'
    status, first = pane.request({'note': legacy})
    assert status == 200 and first['current'] == legacy and first['outcome'] == 'applied'
    assert A in exact_versions(pane.versions()[1])
    status, applied = pane.request({'base': legacy, 'text': 'operation words', 'operationId': 'lost-ACK'})
    assert status == 200 and applied['outcome'] == 'applied'
    assert pane.request({'base': 'operation words', 'text': 'later words', 'operationId': 'later'})[0] == 200
    status, retry = pane.request({'base': legacy, 'text': 'operation words', 'operationId': 'lost-ACK', 'retry': True})
    assert status == 200 and retry['outcome'] == 'keptBoth' and retry['current'] == 'later words'
    assert pane.backend.current() == 'later words'
    assert {'operation words', 'later words'} <= exact_versions(pane.versions()[1])


def test_N8_K3_restart_reads_the_committed_note(backend):
    request = {'base': 'old base', 'text': B, 'operationId': 'lost-reply'}
    backend.save(request)  # Deliberately discard the ACK, then recreate every store object.
    restarted = backend.restart()
    assert restarted.current() == B
    assert {A, B} <= exact_versions(restarted.versions())
    retry = restarted.save({**request, 'retry': True})
    assert retry['outcome'] == 'applied' and retry['current'] == B
    assert B in exact_versions(restarted.versions())


@pytest.mark.parametrize('schedule', ['K4-based', 'K6-lost-original', 'K7-original-after-retry', 'K8-no-id-duplicate'])
def test_K4_K6_K7_K8_later_writers(backend, schedule):
    request = {'base': A, 'text': B, 'operationId': 'same-operation'}
    if schedule not in ('K6-lost-original', 'K7-original-after-retry'):
        backend.save(request)
    if schedule == 'K4-based':
        backend.save({'base': B, 'text': 'later based', 'operationId': 'later'})
    elif schedule in ('K6-lost-original', 'K7-original-after-retry'):
        backend.save({'base': A, 'text': 'intervening words', 'operationId': 'intervening'})
    else:
        backend.legacy('old client words')
        backend.legacy('newer legacy words')
        backend.legacy('old client words')
        assert {'old client words', 'newer legacy words'} <= exact_versions(backend.versions())
        before = backend.current()
        backend.legacy('old client words')
        assert backend.current() == before
        return
    current = backend.current()
    restarted = backend.restart()
    reply = restarted.save({**request, 'retry': True})
    assert reply['outcome'] == 'keptBoth' and reply['current'] == current
    assert B in exact_versions(restarted.versions())
    if schedule == 'K7-original-after-retry':
        reply = restarted.save(request)
        assert reply['current'] == B and current in exact_versions(restarted.versions())
        assert restarted.save({**request, 'retry': True})['outcome'] == 'applied'


def test_ordered_equality_base_retry_no_sidecar_authority(backend):
    # An unchanged base precedes retry. No stored evidence for this ID authorizes or blocks another write.
    reply = backend.save({'base': A, 'text': B, 'operationId': 'same', 'retry': True})
    assert reply['outcome'] == 'applied' and backend.current() == B
    backend.save({'base': 'stale', 'text': C, 'operationId': 'same', 'retry': True})
    assert backend.current() == B
    reply = backend.save({'base': B, 'text': 'based despite evidence', 'operationId': 'same'})
    assert reply['outcome'] == 'applied' and backend.current() == 'based despite evidence'


def test_16000_exact_normalization_and_uncropped_merge_overflow(backend):
    current = 'a' * 6000 + '\n' + 'b' * 6000
    left = 'a' * 9000 + '\n' + 'b' * 6000
    right = 'a' * 6000 + '\n' + 'b' * 9000
    backend.save({'base': A, 'text': current, 'operationId': 'long-base'})
    backend.save({'base': current, 'text': left, 'operationId': 'long-left'})
    reply = backend.save({'base': current, 'text': right, 'operationId': 'long-right'})
    assert reply['outcome'] == 'keptBoth' and backend.current() == right
    assert {left, right} <= exact_versions(backend.versions())
    exact = ' \r\n' + '界' * 15994 + '\r\n '
    assert len(exact) == 16000
    backend.save({'base': right, 'text': exact, 'operationId': 'modern-exact'})
    assert backend.current() == exact
    raw = '  legacy\r\nwords\r  '
    backend.legacy(raw)
    expected = raw if backend.kind == 'view-saved' else raw.strip() if backend.kind == 'view-roots' else note_saves.normalized(raw)
    assert backend.current() == expected
    # Versions are the stored (normalized where the owning store normalizes) text, not the raw submission.
    assert {expected, exact} <= exact_versions(backend.versions())
    with pytest.raises((ValueError, marks.MarkError)):
        backend.save({'text': 'x' * 16001})


def test_ambiguous_line_alignment_keeps_exact_versions(backend):
    base = 'same\nsame\nlast\n'
    backend.save({'base': A, 'text': base})
    backend.save({'base': base, 'text': 'same\nlast\n'})
    reply = backend.save({'base': base, 'text': 'same\nsame\nLAST\n'})
    assert reply['outcome'] == 'keptBoth'
    assert {'same\nlast\n', 'same\nsame\nLAST\n'} <= exact_versions(backend.versions())


def test_K3_N6_actual_lost_HTTP_reply_then_later_writer_and_retry(pane):
    original = server.Handler._json
    lost = threading.Event()

    def reply(handler, code, value):
        if handler.server is pane.httpd and handler.headers.get('X-U04-Actor') == 'lose-ACK' and code == 200:
            lost.set()
            handler.close_connection = True
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.connection.close()
            return
        return original(handler, code, value)
    payload = {'base': A, 'text': B, 'operationId': 'lost-HTTP'}
    with patch.object(server.Handler, '_json', reply), pytest.raises(http.client.RemoteDisconnected):
        pane.request(payload, actor='lose-ACK')
    assert lost.is_set() and pane.backend.current() == B
    assert pane.request({'base': B, 'text': 'later current', 'operationId': 'later'})[0] == 200
    status, retry = pane.request({**payload, 'retry': True})
    assert status == 200 and retry['current'] == 'later current' and retry['outcome'] == 'keptBoth'
    assert B in exact_versions(pane.versions()[1])


def test_K7_original_request_arrives_after_its_retry_in_real_Handler_window(pane):
    original = server.Handler._bounded_json
    held, release = threading.Event(), threading.Event()
    payload = {'base': 'unseen base', 'text': B, 'operationId': 'delayed-original'}

    def read(handler, limit):
        body = original(handler, limit)
        if handler.server is pane.httpd and handler.headers.get('X-U04-Actor') == 'original':
            held.set()
            assert release.wait(10)
        return body
    with patch.object(server.Handler, '_bounded_json', read):
        thread, pending = start(lambda: pane.request(payload, actor='original'))
        try:
            assert held.wait(5)
            status, retry = pane.request({**payload, 'retry': True})
            assert status == 200 and retry['outcome'] == 'keptBoth' and retry['current'] == A
        finally:
            release.set()
        assert finish(thread, pending)[1]['current'] == B
    assert {A, B} <= exact_versions(pane.versions()[1])
    assert pane.request({**payload, 'retry': True})[1]['outcome'] == 'applied'


def test_exact_query_schema_origin_and_note_versions(pane):
    for payload in ({'text': B, 'base': 1}, {'text': B, 'retry': 'yes'}, {'text': B, 'operationId': ''},
                    {'text': B, 'note': B}, {'text': B, 'extra': True}):
        assert pane.request(payload)[0] == 400
    assert pane.request({'text': B}, headers={'Origin': 'http://foreign.invalid'})[0] == 403
    assert pane.request(versions=True, headers={'Origin': 'http://foreign.invalid'})[0] == 403
    before = pane.backend.current()
    assert pane.versions()[0] == 200 and pane.backend.current() == before
    status, saved = pane.request({'base': 'a base longer than the current allowance ' * 500,
                                  'text': B, 'operationId': '../opaque operation / 🌱'})
    assert status == 200 and saved['current'] == B
    status, query = pane.versions()
    assert status == 200 and query['versionCount'] == len(exact_versions(query))
    assert B in exact_versions(query)
