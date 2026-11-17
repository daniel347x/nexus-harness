"""C8 through real owning stores, Handler routes, locks and publication boundaries; no live Library or providers."""
import scratch_settings  # Must precede server and every project import.
from contextlib import contextmanager
import copy
import fcntl
from http.server import ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import item_stars
from item_stars import ItemStars
from session_notes import SessionNotes
from mark_document import MarkDocument
import mark_files
import marks
import note_saves
import server
from view_roots import ViewRoots

KINDS = ('item', 'session', 'view-saved', 'view-roots')
CHANNELS = ('item', 'session-alias', 'session-marks', 'saved', 'roots-alias', 'roots-marks', 'roots-set')
A = 'first\nsecond\nthird\n'
B = 'FIRST\nsecond\nthird\n'
C = 'first\nsecond\nTHIRD\n'
JOINED = 'FIRST\nsecond\nTHIRD\n'


class Backend:
    """Only fixtures/adapters: every save below reaches a production method and its actual existing lock."""
    def __init__(self, home, kind):
        self.home, self.kind = Path(home), kind
        self.now = 100.0
        library, locks = self.home / 'library', self.home / 'locks'
        clock = lambda: self.now
        if kind == 'item':
            self.store = ItemStars(library / 'item-favorites', locks / 'item.lock', clock=clock)
            self.path = self.store.index_path
        elif kind == 'session':
            self.store = SessionNotes(library / 'app-marks/session-notes.json', locks / 'session.lock', clock=clock)
            self.path = self.store.path
        elif kind == 'view-saved':
            self.store = MarkDocument(kind, 'view_saved', library / 'app-marks/view-saved.json', locks / 'saved.lock', clock=clock)
            self.adapter = marks.ViewSavedKind(self.store)
            self.path = self.store.path
        else:
            self.store = ViewRoots(library / 'app-marks/view-roots.json', locks / 'roots.lock', clock=clock)
            self.path = self.store.path
        self.recovery = library / 'app-marks/recovery'
        self.key = self.key_for('X')

    def key_for(self, suffix):
        if self.kind == 'item':
            return 'item:opencode:ses_notes000' + suffix + '@msg_note'
        if self.kind == 'session':
            return 'session:opencode:ses_notes000' + suffix
        return 'view:node:ap:NOTE' + suffix + '1'

    def create(self, key=None):
        key = key or self.key
        if self.kind == 'item':
            self.store.star(key, lambda: ({'kind': 'message', 'session': 'opencode:ses_notes000X', 'role': 'assistant',
                                          'label': {'title': 'captured item'}}, {'key': key, 'text': 'saved body'}))
        elif self.kind == 'view-saved':
            self.adapter.write(None, {'set': {key: {'entries': [{'handle': '[ap:NOTEX1]', 'how': 'node'}],
                                                   'cursor': 0, 'note': '', 'device': 'phone'}}})
        elif self.kind == 'view-roots':
            self.store.apply({'schemaVersion': 1, 'op': 'visit', 'key': key[5:],
                              'root': {'handle': '[ap:NOTEX1]', 'how': 'node'}, 'device': 'phone'})

    def save(self, payload, key=None):
        key = key or self.key
        if self.kind in ('item', 'session'):
            return self.store.save_note(key, payload)
        if self.kind == 'view-saved':
            return self.adapter.write(None, {'set': {key: payload}})
        return self.store.apply({'schemaVersion': 1, 'op': 'note', 'key': key[5:], **payload})

    def legacy(self, text, key=None):
        key = key or self.key
        if self.kind == 'item':
            return self.store.note(key, text)
        if self.kind == 'session':
            return self.store.set_note(key, text)
        return self.save({'note': text}, key)

    def current(self, key=None):
        key = key or self.key
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        if self.kind == 'item':
            entry = (data.get('stars') or {}).get(key, (data.get('retained') or {}).get(key, {}))
        elif self.kind == 'session':
            entry = (data.get('notes') or {}).get(key, {})
        elif self.kind == 'view-saved':
            entry = (data.get('entries') or {}).get(key, {})
        else:
            entry = next((r for r in data.get('roots', []) if r['key'] == key[5:]), {})
        return entry.get('note') or ''

    def versions(self, key=None):
        key = key or self.key
        return self.store.note_versions(key[5:] if self.kind == 'view-roots' else key)

    def seed(self, text=A, key=None):
        self.create(key)
        return self.save({'base': '', 'text': text, 'operationId': 'seed'}, key)

    def restart(self):
        return Backend(self.home, self.kind)


@pytest.fixture(params=KINDS)
def backend(tmp_path, request):
    result = Backend(tmp_path, request.param)
    result.seed()
    return result


class Pane:
    def __init__(self, home, channel):
        self.channel = channel
        kind = 'session' if channel.startswith('session') else 'view-roots' if channel.startswith('roots') else 'view-saved' if channel == 'saved' else 'item'
        self.backend = Backend(home, kind)
        self.backend.seed()
        self.backend.seed('Y stays', self.backend.key_for('Y'))
        store = self.backend.store
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.item_stars = store if kind == 'item' else None
        self.httpd.session_notes = store if kind == 'session' else None
        self.httpd.view_roots = store if kind == 'view-roots' else None
        adapter = marks.SessionNotesKind(store) if kind == 'session' else marks.ViewRootsKind(store) if kind == 'view-roots' else self.backend.adapter if kind == 'view-saved' else None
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
            return {'schemaVersion': 1, 'op': 'note', 'key': key[5:], **payload}
        return {'schemaVersion': 1, 'set': {key: payload}}

    def request(self, payload=None, *, key=None, actor='read', versions=False, raw_body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        route = self.route()
        if versions:
            value = key or self.backend.key
            if self.backend.kind == 'view-roots':
                value = value[5:]
            route += '?' + urlencode({'key': value, 'versions': '1'})
        body = raw_body if raw_body is not None else self.body(payload, key) if payload is not None else None
        conn.request('POST' if body is not None else 'GET', route,
                     json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None,
                     {'Content-Type': 'application/json', 'X-U04-Actor': actor, **(headers or {})})
        reply = conn.getresponse()
        result = reply.status, json.loads(reply.read())
        conn.close()
        return result


@pytest.fixture(params=CHANNELS)
def pane(tmp_path, request):
    result = Pane(tmp_path, request.param)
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
            status, versions = pane.request(versions=True)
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
    before = copy.deepcopy(json.loads(pane.backend.path.read_text()))
    with patch.object(server.Handler, '_bounded_json', read):
        thread, pending = start(lambda: pane.request({'base': A, 'text': B, 'operationId': 'captured-X'}, actor='captured-X'))
        try:
            assert held.wait(5)
            assert pane.request({'base': 'Y stays', 'text': 'Y opened and saved', 'operationId': 'Y'}, key=pane.backend.key_for('Y'))[0] == 200
            if pane.backend.kind == 'view-saved':
                moved = {'entries': [{'handle': '[ap:NOTEX1]', 'how': 'node'}, {'handle': '[ap:NOTEX2]'}],
                         'cursor': 1, 'device': 'desktop', 'note': A, 'whole': True}
                pane.backend.now = 200.0
                pane.backend.adapter.write(None, {'set': {key: moved}})
            elif pane.backend.kind == 'view-roots':
                pane.backend.now = 200.0
                pane.backend.store.apply({'schemaVersion': 1, 'op': 'save', 'key': key[5:],
                                          'entries': [{'handle': '[ap:NOTEX1]', 'how': 'node'}, {'handle': '[ap:NOTEX2]'}],
                                          'cursor': 1, 'device': 'desktop'})
            elif pane.backend.kind == 'item':
                pane.backend.store.unstar(key)  # A captured note still belongs to the retained X, never opened Y.
            moved_state = json.loads(pane.backend.path.read_text())
        finally:
            release.set()
        status, result = finish(thread, pending)
    assert status == 200 and result['current'] == B and pane.backend.current() == B
    assert pane.backend.current(pane.backend.key_for('Y')) == 'Y opened and saved'
    after = json.loads(pane.backend.path.read_text())
    def without_notes(value):
        if isinstance(value, dict):
            return {k: without_notes(v) for k, v in value.items() if k not in ('note', 'noted')}
        if isinstance(value, list):
            return [without_notes(v) for v in value]
        return value
    assert without_notes(after) == without_notes(moved_state)
    assert before != after


def test_N5_N6_N7_legacy_replacement_retry_and_later_based_writer(pane):
    legacy = 'legacy submitted words'
    status, first = pane.request({'note': legacy})
    assert status == 200 and first['current'] == legacy and first['outcome'] == 'keptBoth'
    assert A in exact_versions(pane.request(versions=True)[1])
    status, applied = pane.request({'base': legacy, 'text': 'operation words', 'operationId': 'lost-ACK'})
    assert status == 200 and applied['outcome'] == 'applied'
    assert pane.request({'base': 'operation words', 'text': 'later words', 'operationId': 'later'})[0] == 200
    before = pane.backend.path.read_bytes()
    status, retry = pane.request({'base': legacy, 'text': 'operation words', 'operationId': 'lost-ACK', 'retry': True})
    assert status == 200 and retry['outcome'] == 'keptBoth' and retry['current'] == 'later words'
    assert pane.backend.path.read_bytes() == before
    assert {'operation words', 'later words'} <= exact_versions(pane.request(versions=True)[1])


class Crash(BaseException):
    pass


@pytest.mark.parametrize('boundary', ['K1-before-sidecar', 'K2-after-sidecar', 'K3-after-canonical'])
def test_N8_K1_K2_K3_restart_boundaries(backend, boundary):
    request = {'base': 'old base', 'text': B, 'operationId': 'lost-reply'}
    publish = mark_files.publish
    def crash(path, data):
        recovery = backend.recovery in Path(path).parents
        if recovery and boundary == 'K1-before-sidecar':
            raise Crash()
        publish(path, data)
        if recovery and boundary == 'K2-after-sidecar':
            raise Crash()
    if boundary == 'K3-after-canonical':
        backend.save(request)  # Deliberately discard the ACK, then recreate every store object.
    else:
        with patch.object(mark_files, 'publish', crash), pytest.raises(Crash):
            backend.save(request)
    restarted = backend.restart()
    assert restarted.current() == (B if boundary == 'K3-after-canonical' else A)
    if boundary == 'K1-before-sidecar':
        assert not list(backend.recovery.rglob('*.json'))
    else:
        assert {A, B} <= exact_versions(restarted.versions())
    before = backend.path.read_bytes()
    retry = restarted.save({**request, 'retry': True})
    assert retry['outcome'] == ('applied' if boundary == 'K3-after-canonical' else 'keptBoth')
    assert restarted.path.read_bytes() == before
    assert B in exact_versions(restarted.versions())


@pytest.mark.parametrize('schedule', ['K4-based', 'K5-legacy-CLI', 'K6-lost-original', 'K7-original-after-retry', 'K8-no-id-duplicate'])
def test_K4_K5_K6_K7_K8_later_writers(backend, schedule):
    request = {'base': A, 'text': B, 'operationId': 'same-operation'}
    if schedule not in ('K6-lost-original', 'K7-original-after-retry'):
        backend.save(request)
    if schedule == 'K4-based':
        backend.save({'base': B, 'text': 'later based', 'operationId': 'later'})
    elif schedule == 'K5-legacy-CLI':
        if backend.kind == 'view-roots':
            # The actual cutover CLI supports Recent roots, not the newer item/session/saved-view stores.
            from oc_marks import _json_step, _relative
            source_root, cutover = backend.home / 'legacy-state', backend.home / 'cutover'
            relative = _relative('view_roots')
            source, base = source_root / relative, cutover / 'base' / relative
            source.parent.mkdir(parents=True)
            base.parent.mkdir(parents=True)
            base.write_bytes(backend.path.read_bytes())
            document = json.loads(backend.path.read_text())
            document['roots'][0]['note'] = 'CLI current'
            source.write_text(json.dumps(document))
            settings = SimpleNamespace(mark_path=lambda name: str(backend.path),
                                       mark_lock=lambda name: str(backend.store.lock_path), cutover_dir=str(cutover))
            row = {}
            _json_step('view_roots', settings, source_root, row, no_lineage=True, clock=lambda: 200.0)
            assert row['status'] == 'merged' and backend.current() == 'CLI current'
        else:
            backend.legacy('legacy method current')  # Actual pre-C8 direct-store API for kinds with no CLI writer.
    elif schedule in ('K6-lost-original', 'K7-original-after-retry'):
        backend.save({'base': A, 'text': 'intervening words', 'operationId': 'intervening'})
    else:
        backend.legacy('old client words')
        backend.legacy('newer legacy words')
        backend.legacy('old client words')
        assert {'old client words', 'newer legacy words'} <= exact_versions(backend.versions())
        before_files = list(backend.recovery.rglob('*.json'))
        before = backend.path.read_bytes()
        backend.legacy('old client words')
        assert backend.path.read_bytes() == before and list(backend.recovery.rglob('*.json')) == before_files
        return
    current, before = backend.current(), backend.path.read_bytes()
    restarted = backend.restart()
    reply = restarted.save({**request, 'retry': True})
    assert reply['outcome'] == 'keptBoth' and reply['current'] == current
    assert restarted.path.read_bytes() == before and B in exact_versions(restarted.versions())
    if schedule == 'K7-original-after-retry':
        reply = restarted.save(request)
        assert reply['current'] == B and current in exact_versions(restarted.versions())
        before = restarted.path.read_bytes()
        assert restarted.save({**request, 'retry': True})['outcome'] == 'applied'
        assert restarted.path.read_bytes() == before


@pytest.mark.parametrize('fault', ['sidecar-read', 'sidecar-fsync', 'sidecar-replace', 'sidecar-readback'])
def test_K9_N9_sidecar_IO_failure_never_touches_canonical(backend, fault):
    request = {'base': 'unseen base', 'text': B, 'operationId': 'failing'}
    before = backend.path.read_bytes()
    original_read, original_sync, original_replace = Path.read_bytes, os.fsync, os.replace
    def read(path):
        if backend.recovery in path.parents and fault == 'sidecar-readback':
            raise OSError('injected recovery read-back failure')
        return original_read(path)
    def sync(fd):
        if str(backend.recovery) in os.readlink(f'/proc/self/fd/{fd}') and fault == 'sidecar-fsync':
            raise OSError('injected recovery fsync failure')
        return original_sync(fd)
    def replace(source, target):
        if backend.recovery in Path(target).parents and fault == 'sidecar-replace':
            raise OSError('injected recovery replace failure')
        return original_replace(source, target)
    original_document = mark_files.read_document
    def document(path):
        if backend.recovery in Path(path).parents and fault == 'sidecar-read':
            return 'unreadable', None, OSError('injected evidence read failure')
        return original_document(path)
    with patch.object(Path, 'read_bytes', read), patch.object(os, 'fsync', sync), patch.object(os, 'replace', replace), patch.object(mark_files, 'read_document', document):
        with pytest.raises(OSError):
            backend.save(request)
    assert backend.path.read_bytes() == before
    assert backend.restart().save({**request, 'retry': True})['current'] == A
    assert B in exact_versions(backend.versions())


@pytest.mark.parametrize('fault', ['before-replace', 'after-replace', 'readback'])
def test_N10_canonical_failure_reports_502_and_retry_follows_actual_bytes(pane, fault):
    backend = pane.backend
    original_replace, original_read = os.replace, Path.read_bytes
    landed = threading.Event()
    def replace(source, target):
        if Path(target) == backend.path and fault == 'before-replace':
            raise OSError('injected canonical publication failure')
        original_replace(source, target)
        if Path(target) == backend.path:
            landed.set()
            if fault == 'after-replace':
                raise OSError('injected failure after canonical replace')
    def read(path):
        if path == backend.path and landed.is_set() and fault == 'readback':
            raise OSError('injected canonical read-back failure')
        return original_read(path)
    payload = {'base': 'divergent base', 'text': B, 'operationId': 'canonical-fault'}
    with patch.object(os, 'replace', replace), patch.object(Path, 'read_bytes', read):
        status, failed = pane.request(payload)
    assert status == 502 and 'outcome' not in failed
    expected = A if fault == 'before-replace' else B
    assert backend.current() == expected and {A, B} <= exact_versions(pane.request(versions=True)[1])
    before = backend.path.read_bytes()
    status, retried = pane.request({**payload, 'retry': True})
    assert status == 200 and retried['current'] == expected and backend.path.read_bytes() == before


def test_ordered_equality_base_retry_no_sidecar_authority(backend):
    # An unchanged base precedes retry. A sidecar for this ID neither authorizes nor blocks another write.
    reply = backend.save({'base': A, 'text': B, 'operationId': 'same', 'retry': True})
    assert reply['outcome'] == 'applied' and backend.current() == B
    assert not list(backend.recovery.rglob('*.json'))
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
    assert backend.current() == expected and {raw, exact} <= exact_versions(backend.versions())
    with pytest.raises((ValueError, marks.MarkError)):
        backend.save({'text': 'x' * 16001})


def test_ambiguous_line_alignment_keeps_exact_versions(backend):
    base = 'same\nsame\nlast\n'
    backend.save({'base': A, 'text': base})
    backend.save({'base': base, 'text': 'same\nlast\n'})
    reply = backend.save({'base': base, 'text': 'same\nsame\nLAST\n'})
    assert reply['outcome'] == 'keptBoth'
    assert {'same\nlast\n', 'same\nsame\nLAST\n'} <= exact_versions(backend.versions())


def test_real_existing_flock_serializes_second_store_inside_publication_window(backend):
    second = backend.restart()
    held, release, attempting = threading.Event(), threading.Event(), threading.Event()
    publish = item_stars.ItemStars._publish if backend.kind == 'item' else mark_files.publish
    flock = fcntl.flock
    def hold(path, data):
        if Path(path) == backend.path and threading.current_thread().name == 'first-store':
            held.set()
            assert release.wait(10)
        return publish(path, data)
    def lock(fd, operation):
        if threading.current_thread().name == 'second-store' and operation == fcntl.LOCK_EX:
            attempting.set()
        return flock(fd, operation)
    owner = item_stars.ItemStars if backend.kind == 'item' else mark_files
    attr = '_publish' if backend.kind == 'item' else 'publish'
    def actor(store, text, name):
        threading.current_thread().name = name
        return store.save({'base': A, 'text': text, 'operationId': name})
    with patch.object(owner, attr, staticmethod(hold) if backend.kind == 'item' else hold), patch.object(fcntl, 'flock', lock):
        first_thread, first = start(lambda: actor(backend, B, 'first-store'))
        second_thread = None
        try:
            assert held.wait(5)
            second_thread, other = start(lambda: actor(second, C, 'second-store'))
            assert attempting.wait(5)
            assert backend.current() == A and second_thread.is_alive()
        finally:
            release.set()
        assert finish(first_thread, first)['current'] == B
        assert finish(second_thread, other)['current'] == JOINED
    assert backend.current() == JOINED and {B, C} <= exact_versions(backend.versions())


@pytest.fixture
def saved_pane(tmp_path):
    result = Pane(tmp_path, 'saved')
    yield result
    result.close()


@pytest.mark.parametrize('intent', ['modern-note', 'legacy-stamped-note', 'old-ambiguous-Save-again', 'explicit-whole'])
def test_saved_view_intent_race_keeps_latest_trail_or_explicitly_replaces_it(saved_pane, intent):
    pane, backend = saved_pane, saved_pane.backend
    key = backend.key
    cached = copy.deepcopy(json.loads(backend.path.read_text())['entries'][key])
    incoming = {'text': B} if intent == 'modern-note' else {**cached, 'note': B}
    if intent == 'explicit-whole':
        incoming['whole'] = True
    held, release = threading.Event(), threading.Event()
    original = server.Handler._bounded_json
    def read(handler, limit):
        body = original(handler, limit)
        if handler.server is pane.httpd and handler.headers.get('X-U04-Actor') == 'stale-note':
            held.set()
            assert release.wait(10)
        return body
    with patch.object(server.Handler, '_bounded_json', read):
        thread, pending = start(lambda: pane.request(incoming, actor='stale-note'))
        try:
            assert held.wait(5)
            backend.now = 200.0
            moved = {**cached, 'entries': cached['entries'] + [{'handle': '[ap:NEWTR1]'}],
                     'cursor': 1, 'device': 'desktop', 'note': C, 'whole': True}
            assert pane.request(moved)[0] == 200
            newest = json.loads(backend.path.read_text())['entries'][key]
            backend.now = 300.0
        finally:
            release.set()
        status, result = finish(thread, pending)
    assert status == 200 and result['outcome'] == 'keptBoth' and result['current'] == B
    final = json.loads(backend.path.read_text())['entries'][key]
    expected = cached if intent == 'explicit-whole' else newest
    assert {f: final[f] for f in ('entries', 'cursor', 'device')} == {f: expected[f] for f in ('entries', 'cursor', 'device')}
    assert final['saved'] == (300.0 if intent == 'explicit-whole' else 200.0)
    assert final['noted'] == 300.0 and {B, C} <= exact_versions(pane.request(versions=True)[1])
    assert 'whole' not in final


def test_saved_view_whole_remove_and_Undo_preserve_note_and_original_times(saved_pane):
    pane, backend = saved_pane, saved_pane.backend
    was = copy.deepcopy(json.loads(backend.path.read_text())['entries'][backend.key])
    backend.now = 900.0
    status, removed = pane.request(raw_body={'schemaVersion': 1, 'set': {backend.key: None}})
    assert status == 200 and removed['entries'].get(backend.key) is None
    assert A in exact_versions(pane.request(versions=True)[1])
    status, restored = pane.request({**was, 'whole': True})
    assert status == 200 and restored['entries'][backend.key] == was
    # A deliberate whole Undo while another copy exists is not mistaken for a note edit.
    backend.now = 1000.0
    assert pane.request({**was, 'entries': was['entries'] + [{'handle': '[ap:LATER1]'}], 'cursor': 1, 'whole': True})[0] == 200
    status, again = pane.request({**was, 'whole': True})
    assert status == 200 and again['entries'][backend.key]['entries'] == was['entries']


@pytest.mark.parametrize('via', ['route', 'direct-document'])
@pytest.mark.parametrize('text', [A, B], ids=['equal-note', 'changed-note'])
def test_saved_stamped_legacy_precedence_includes_equality_and_old_Save_again_cost(saved_pane, via, text):
    """Identical old Note Save / deliberate Save again bytes cannot reveal intent, including equal note text."""
    pane, backend = saved_pane, saved_pane.backend
    key, other = backend.key, backend.key_for('Y')
    initial = pane.request()[1]['entries']
    cached = copy.deepcopy(initial[key])
    legacy = {**cached, 'note': text}

    def write(value):
        if via == 'route':
            status, reply = pane.request(value, actor='old-note')
            assert status == 200
            return reply
        return backend.store.write({key: value}, backend.adapter.check)

    held, release = threading.Event(), threading.Event()
    original = server.Handler._bounded_json
    def read(handler, limit):
        body = original(handler, limit)
        if handler.server is pane.httpd and handler.headers.get('X-U04-Actor') == 'old-note':
            held.set()
            assert release.wait(10)
        return body

    with patch.object(server.Handler, '_bounded_json', read):
        thread = pending = None
        if via == 'route':
            thread, pending = start(lambda: write(legacy))
        try:
            if thread is not None:
                assert held.wait(5), 'the old request must be captured before the independently saved trail'
            backend.now = 200.0
            moved = {**cached, 'entries': cached['entries'] + [{'handle': '[ap:NEWT21]'}],
                     'cursor': 1, 'device': 'desktop', 'whole': True}
            status, newest = pane.request(moved)
            assert status == 200
            before, witness = backend.path.read_bytes(), newest['snapshotRevision']
            # The modern field-only equality is the opposite control on both real owning paths.
            modern = write({'text': A}) if via == 'direct-document' else pane.request({'text': A})[1]
            assert modern['entries'] == newest['entries']
            assert modern['snapshotRevision'] == witness and backend.path.read_bytes() == before
            backend.now = 300.0
        finally:
            release.set()
        result = finish(thread, pending) if thread is not None else write(legacy)

    final = result['entries'][key]
    assert result['outcome'] == ('applied' if text == A else 'keptBoth') and result['current'] == text
    assert final == {**newest['entries'][key], 'note': text, 'noted': 100.0 if text == A else 300.0}
    assert result['entries'][other] == initial[other]
    if text == A:
        assert backend.path.read_bytes() == before and result['snapshotRevision'] == witness
    # Compatibility cost: this exact successful old deliberate Save again does NOT recapture its cached trail,
    # even on equality. A 200/applied response is not proof of a legacy trail update; no intent is reconstructed.
    assert final['entries'] != legacy['entries'] and final['saved'] == 200.0 and final['device'] == 'desktop'
    assert {A, text} <= exact_versions(backend.versions())
    if text == A:
        assert backend.versions()['evidence'] == []

    # Explicit current whole intent still recaptures that very same old trail, through either owner.
    backend.now = 400.0
    explicit = write({**legacy, 'whole': True})
    restored = explicit['entries'][key]
    assert restored == {**cached, 'note': text, 'saved': 400.0, 'noted': final['noted']}
    assert explicit['entries'][other] == initial[other]
    assert not (set(restored) & {'text', 'base', 'operationId', 'retry', 'whole'})
    # Removal and missing-entry legacy creation/Undo retain their whole meanings and supplied timestamps.
    if via == 'route':
        assert pane.request(raw_body={'schemaVersion': 1, 'set': {key: None}})[0] == 200
    else:
        backend.store.write({key: None}, backend.adapter.check)
    backend.now = 500.0
    undone = write(restored)
    assert undone['entries'][key] == restored and undone['entries'][other] == initial[other]


@pytest.mark.parametrize('mode', ['save-again', 'undo', 'queued-note', 'note-failure'])
def test_saved_pending_note_actual_client_preserves_complete_actions(saved_pane, tmp_path, mode):
    """Actual marks + View callers, real HTTP Handler/store; the successful note ACK is held after publication."""
    pane, backend = saved_pane, saved_pane.backend
    backend.now = 500.0
    publish = mark_files.publish
    def fail_note(path, body):
        if mode == 'note-failure' and Path(path) == backend.path and b'client submitted words' in body:
            raise OSError('injected saved-note publication failure')
        return publish(path, body)
    with patch.object(mark_files, 'publish', fail_note):
        process = subprocess.run(['node', str(Path(__file__).parent / 'fixtures/view-saved-pending.cjs'),
                                  f'http://127.0.0.1:{pane.httpd.server_address[1]}', mode],
                                 cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=25)
    assert process.returncode == 0, process.stderr + process.stdout
    line = next(line for line in process.stdout.splitlines() if line.startswith('SAVED_PENDING_RESULT '))
    result = json.loads(line.removeprefix('SAVED_PENDING_RESULT '))
    # Kept in pytest's owned temporary data for a failing assertion; receipts retain the native JSON in stdout.
    (tmp_path / f'pending-{mode}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print('SAVED_PENDING_RESULT ' + json.dumps(result, ensure_ascii=False))
    assert result['initialCards'] == 2
    assert result['pending'] == {**result['initial'], 'note': 'client submitted words 🌱'}
    assert result['pendingCards'] == 2 and result['otherPending'] == result['otherInitial']
    assert result['pendingCard']['count'] == len(result['initial']['entries'])
    assert result['pendingCard']['note'] == 'client submitted words 🌱'
    assert result['pendingCard']['cursor'] == result['initial']['cursor']
    assert result['pendingCard']['saved'] == result['initial']['saved']
    published = result['publishedWhileHeld']['entries'][backend.key]
    assert published == (result['initial'] if mode == 'note-failure' else
                         {**result['initial'], 'note': 'client submitted words 🌱', 'noted': 500.0})
    assert result['pendingAfterRefresh'] == {**result['publishedLatest']['entries'][backend.key],
                                             'note': 'client submitted words 🌱'}
    if mode == 'queued-note':
        assert result['pendingAfterRefresh']['device'] == 'desktop'
        assert result['pendingAfterRefresh']['entries'][-1]['handle'] == '[ap:DESK21]'
    assert result['busy'] == [], 'the background note did not disable the existing whole actions'
    final = json.loads(backend.path.read_text())['entries']
    assert final == result['current']['entries'] and final[backend.key_for('Y')] == result['otherInitial']
    assert not (set(final[backend.key]) & {'text', 'base', 'operationId', 'retry', 'whole'})
    posts = [r for r in result['records'] if r['method'] == 'POST']
    def modern_note(body, text, base):
        assert body['text'] == text and body['base'] == base
        assert isinstance(body.get('operationId'), str) and body['operationId']
        assert 'note' not in body and body.get('retry') is not True
        return body
    if mode == 'note-failure':
        assert result['noteOk'] is False and result['intentOk'] is None
        observed = result['noteResult']
        assert observed['ok'] is False and observed['current'] is None
        assert observed['error']['message'] == 'view-saved store write failed'
        assert observed['sent']['text'] == 'client submitted words 🌱' and observed['sent']['base'] == A
        assert [r['status'] for r in posts] == [502]
        assert final[backend.key] == result['initial']
        assert result['settledProjection'] == result['initial'] and result['settledCard']['note'] == A
        assert result['error'] == 'view-saved store write failed', 'the actual route reports an honest public I/O error'
        assert any('not saved' in message for message in result['notices'])
        return
    observed = result['noteResult']
    assert result['noteOk'] is True and observed['ok'] is True and observed['current'] == 'client submitted words 🌱'
    assert observed['outcome'] in {'applied', 'merged', 'keptBoth'} and observed['target'] == backend.key
    assert observed['snapshotRevision'] is not None and observed['error'] is None
    modern_note(observed['sent'], 'client submitted words 🌱', A)
    assert result['intentOk'] is True
    assert all(r['status'] == 200 for r in posts)
    # An equal-base later note replaces the first submitted words without keeping them as a version.
    # save-again and undo leave those words as current or displaced evidence.
    versions = exact_versions(backend.versions())
    if mode == 'queued-note':
        assert 'later queued note 🌿' in versions
        assert 'client submitted words 🌱' not in versions
    else:
        assert 'client submitted words 🌱' in versions
    if mode == 'undo':
        assert result['removedImmediately'] is True and result['capturedUndo']['value'] == result['pendingAfterRefresh']
        assert posts[0]['body']['set'][backend.key]['text'] == 'client submitted words 🌱'
        modern_note(posts[0]['body']['set'][backend.key], 'client submitted words 🌱', A)
        assert posts[1]['body']['set'][backend.key] is None
        assert posts[2]['body']['set'][backend.key] == {**result['pendingAfterRefresh'], 'whole': True}
        assert final[backend.key] == result['pendingAfterRefresh'], 'Undo restores its complete captured copy and supplied times'
    else:
        expected_note = 'later queued note 🌿' if mode == 'queued-note' else 'client submitted words 🌱'
        assert [entry['handle'] for entry in result['intendedTrail']] == ['[ap:NOTEX1]', '[ap:CLIENT2]']
        assert final[backend.key]['entries'] == result['intendedTrail']
        assert final[backend.key]['cursor'] == 1 and final[backend.key]['note'] == expected_note
        assert final[backend.key]['saved'] == 500.0 and final[backend.key]['noted'] == 500.0
        whole = posts[1]['body']['set'][backend.key]
        assert whole['whole'] is True and not (set(whole) & {'text', 'base', 'operationId', 'retry'})
        assert result['queuedProjection']['entries'] == result['intendedTrail']
        assert result['queuedAfterRefresh'] == result['queuedProjection']
        if mode == 'queued-note':
            later = result['laterNoteResult']
            assert result['laterNoteOk'] is True and later['ok'] is True and later['current'] == expected_note
            assert later['outcome'] in {'applied', 'merged', 'keptBoth'} and later['target'] == backend.key
            assert len(posts) == 3
            modern_note(posts[2]['body']['set'][backend.key], expected_note, 'client submitted words 🌱')
            assert result['queuedProjection']['note'] == expected_note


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
    before = pane.backend.path.read_bytes()
    status, retry = pane.request({**payload, 'retry': True})
    assert status == 200 and retry['current'] == 'later current' and retry['outcome'] == 'keptBoth'
    assert pane.backend.path.read_bytes() == before and B in exact_versions(pane.request(versions=True)[1])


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
            before = pane.backend.path.read_bytes()
            status, retry = pane.request({**payload, 'retry': True})
            assert status == 200 and retry['outcome'] == 'keptBoth' and retry['current'] == A
            assert pane.backend.path.read_bytes() == before
        finally:
            release.set()
        assert finish(thread, pending)[1]['current'] == B
    assert {A, B} <= exact_versions(pane.request(versions=True)[1])
    before = pane.backend.path.read_bytes()
    assert pane.request({**payload, 'retry': True})[1]['outcome'] == 'applied'
    assert pane.backend.path.read_bytes() == before


def test_N9_real_route_returns_failure_before_canonical_on_recovery_error(pane):
    before = pane.backend.path.read_bytes()
    publish = mark_files.publish
    def fail(path, data):
        if pane.backend.recovery in Path(path).parents:
            raise OSError('injected recovery publication failure')
        return publish(path, data)
    with patch.object(mark_files, 'publish', fail):
        status, reply = pane.request({'base': 'stale', 'text': B, 'operationId': 'failed'})
    assert status == 502 and 'outcome' not in reply and pane.backend.path.read_bytes() == before


def test_exact_query_schema_origin_and_recovery_has_no_canonical_fields(pane):
    for payload in ({'text': B, 'base': 1}, {'text': B, 'retry': 'yes'}, {'text': B, 'operationId': ''},
                    {'text': B, 'note': B}, {'text': B, 'extra': True}):
        assert pane.request(payload)[0] == 400
    assert pane.request({'text': B}, headers={'Origin': 'http://foreign.invalid'})[0] == 403
    assert pane.request(versions=True, headers={'Origin': 'http://foreign.invalid'})[0] == 403
    before = pane.backend.path.read_bytes()
    assert pane.request(versions=True)[0] == 200 and pane.backend.path.read_bytes() == before
    status, saved = pane.request({'base': 'a base longer than the current allowance ' * 500,
                                  'text': B, 'operationId': '../opaque operation / 🌱'})
    assert status == 200 and saved['current'] == B
    status, query = pane.request(versions=True)
    assert status == 200 and query['versionCount'] == len(exact_versions(query))
    assert max(map(len, exact_versions(query))) > 16000
    canonical = json.loads(pane.backend.path.read_text())
    def no_metadata(value):
        if isinstance(value, dict):
            assert not ({'operationId', 'base', 'retry', 'snapshotRevision', 'outcome', 'whole'} & set(value))
            for child in value.values():
                no_metadata(child)
        elif isinstance(value, list):
            for child in value:
                no_metadata(child)
    no_metadata(canonical)
    files = list(pane.backend.recovery.rglob('*.json'))
    assert len(files) == 1 and files[0].parent.parent.name == pane.backend.kind
