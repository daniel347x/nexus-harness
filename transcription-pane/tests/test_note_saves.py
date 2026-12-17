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


def exact_versions(query):
    return {entry['text'] for entry in query['versions']}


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
