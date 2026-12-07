"""🔖 routes and the live/History mark invariant, with scratch stores and inert readers only."""
import scratch_settings  # Must precede every project import (including server's lazy stores).
import http.client
import json
from pathlib import Path
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server
from bookmarks import Bookmarks
from history_archive import HistoryArchive
from history_fixture import Archive
from oc_history_settings import load
from oc_pins import SessionPins
from program_cards import ProgramCards
from showcase import Showcase
from test_history_archive import CHILD, HELPER, LEAD, world
from test_universe_routes import RecordingFacade, RecordingPrograms
from universe import UniverseEvidence


@pytest.fixture
def pane(tmp_path, monkeypatch):
    config = tmp_path / 'history.json'
    config.write_text(json.dumps({key: str(tmp_path / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'),
        ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    settings = load()
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.bookmarks, httpd.session_pins, httpd.showcase = Bookmarks(), SessionPins(), Showcase()
    httpd.session_universe = UniverseEvidence(settings=settings, pins=httpd.session_pins,
                                             showcase=httpd.showcase, ledger=lambda: {})
    httpd.program_cards, httpd.history_archive = ProgramCards(), HistoryArchive()
    httpd.claude_reader, httpd.opencode_programs = RecordingFacade(), RecordingPrograms()
    httpd.program_card_snapshot = server.pane_program_cards.SnapshotBuilder(
        httpd.program_cards, httpd.session_pins, httpd.session_universe, interval=3600,
        pauses=lambda cores: server.pane_program_cards.pauses(
            httpd, httpd.program_cards, httpd.session_pins, httpd.session_universe),
        seals=lambda: server.pane_program_cards.seal_block(httpd)).start()
    httpd.program_card_snapshot.refresh(wait=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, settings
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        httpd.program_card_snapshot.close()
        httpd.history_archive._close()


def request(pane, route='/api/bookmarks', method='GET', data=None, headers=()):
    httpd, _ = pane
    if route.split('?', 1)[0] == '/api/program-cards':
        httpd.program_card_snapshot.refresh(wait=True)
    body = json.dumps(data).encode() if data is not None or method == 'POST' else None
    conn = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=15)
    # Keep duplicate fields intact to exercise the shared phone-origin guard.
    fields = list(headers)
    conn.putrequest(method, route, skip_host=any(k.lower() == 'host' for k, _ in fields))
    for name, value in fields:
        conn.putheader(name, value)
    if body is not None:
        if not any(k.lower() == 'content-type' for k, _ in fields):
            conn.putheader('Content-Type', 'application/json')
        conn.putheader('Content-Length', str(len(body)))
    conn.endheaders(body)
    reply = conn.getresponse()
    raw = reply.read()
    assert reply.getheader('Access-Control-Allow-Origin') is None
    conn.close()
    return reply.status, json.loads(raw) if raw else None


def test_bookmark_route_roundtrip_reopen_and_store_separation(pane):
    httpd, settings = pane
    assert request(pane) == (200, {'schemaVersion': 1, 'bookmarks': {}})
    assert not httpd.bookmarks.path.exists()  # A read creates neither file nor lock.
    assert not httpd.bookmarks.lock_path.exists()
    httpd.session_pins.set('program:STAR01')
    httpd.showcase.set('program:SHOW01')
    before = httpd.session_pins.path.read_bytes(), httpd.showcase.path.read_bytes()
    payload = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    status, reply = request(pane, method='POST', data=payload)
    assert status == 200 and set(reply) == {'schemaVersion', 'bookmarks'}
    entry = reply['bookmarks']['program:BOOK01']
    assert type(entry['pinned_at']) is float
    assert request(pane, method='POST', data=payload)[1] == reply  # Idempotent timestamp.
    assert httpd.bookmarks.path == Path(settings.mark_path('bookmarks'))
    assert httpd.bookmarks.path.name == 'program-bookmarks.json'
    assert Bookmarks().all() == {'program:BOOK01': entry}
    assert request(pane, method='POST', data={**payload, 'pinned': False}) == (
        200, {'schemaVersion': 1, 'bookmarks': {}})
    assert json.loads(httpd.bookmarks.path.read_text()) == {'schemaVersion': 1, 'bookmarks': {}}
    assert (httpd.session_pins.path.read_bytes(), httpd.showcase.path.read_bytes()) == before


def test_bookmark_route_schema_and_existing_origin_rules(pane):
    assert request(pane)[0] == 200
    good = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    bad = [None, [], {**good, 'schemaVersion': True}, {**good, 'pinned': 1},
           {**good, 'mark': 'keep'}, {**good, 'key': 'program:book01'},
           {**good, 'key': 'session:opencode:ses_abcdefgh'}, {k: v for k, v in good.items() if k != 'pinned'}]
    for data in bad:
        assert request(pane, method='POST', data=data)[0] == 400, data
    for route, method, headers, code in (
        ('/api/bookmarks?x=1', 'GET', (), 400),
        ('/api/bookmarks?x=1', 'POST', (), 403),
        ('/api/bookmarks', 'POST', (('Content-Type', 'text/plain'),), 403),
        ('/api/bookmarks', 'GET', (('Origin', 'http://foreign.invalid'),), 403),
        ('/api/bookmarks', 'POST', (('Origin', 'http://foreign.invalid'),), 403),
        ('/api/bookmarks', 'PUT', (), 405), ('/api/bookmarks', 'OPTIONS', (), 403)):
        assert request(pane, route, method, good if method == 'POST' else None, headers)[0] == code
    assert not pane[0].bookmarks.path.exists()


def test_bookmark_route_uses_the_phone_serve_policy(pane, tmp_path):
    assert request(pane)[0] == 200
    httpd, _ = pane
    origin, login = 'https://pane.example.ts.net', 'dan@example.test'
    headers = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
    assert request(pane, headers=headers)[0] == 403
    config = tmp_path / 'pane-remote.json'
    config.write_text(json.dumps({'origin': origin, 'login': login}))
    httpd.remote_origin_policy = server.load_remote_policy(config)
    good = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    assert request(pane, method='POST', data=good, headers=headers)[0] == 200
    for extra in [('Origin', origin), ('Host', 'pane.example.ts.net'), ('Tailscale-User-Login', login),
                  ('Sec-Fetch-Site', 'cross-site')]:
        for method in ('GET', 'POST'):
            assert request(pane, method=method, data=good if method == 'POST' else None,
                           headers=headers + [extra])[0] == 403
    assert list(request(pane, headers=headers)[1]['bookmarks']) == ['program:BOOK01']


def test_bookmark_route_fresh_writes_preserve_other_marks_and_fail_without_damage(pane, monkeypatch):
    assert request(pane)[0] == 200
    httpd, _ = pane
    # Another store instance represents a mark Dan set after this server's preceding read.
    Bookmarks().set('program:DANSET')
    good = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    assert set(request(pane, method='POST', data=good)[1]['bookmarks']) == {'program:DANSET', 'program:BOOK01'}
    before = httpd.bookmarks.path.read_bytes()
    def fail(*_):
        raise OSError('fixture write failure')
    monkeypatch.setattr(httpd.bookmarks, 'set', fail)
    assert request(pane, method='POST', data={**good, 'pinned': False})[0] == 502
    assert httpd.bookmarks.path.read_bytes() == before
    monkeypatch.delattr(httpd, 'bookmarks')
    monkeypatch.setattr(server, '_bookmarks', Bookmarks())
    assert set(request(pane)[1]['bookmarks']) == {'program:DANSET', 'program:BOOK01'}


def test_one_conversation_one_mark_survives_every_read_path_without_live_members(pane):
    """Archived Claude main/subagent + OpenCode main/child keep their live keys; reads never prune."""
    assert request(pane)[0] == 200  # The old History implementation has no bookmark read path.
    httpd, settings = pane
    archive = Archive(settings.archive_path)
    world(archive)
    archive.close()
    keys = ['claude:cc-' + LEAD, f'claude:cc-{LEAD}/agent-a1b2c3d4',
            'opencode:' + HELPER, 'opencode:' + CHILD]
    # There is deliberately no live copy of ANY fixture conversation/program.
    httpd.session_universe.publish('claude', [])
    httpd.session_universe.publish('opencode', [])
    for key in keys:
        assert request(pane, '/api/pins', 'POST', {'schemaVersion': 1, 'key': 'session:' + key, 'pinned': True})[0] == 200
    assert request(pane, method='POST', data={'schemaVersion': 1, 'key': 'program:HISTRY', 'pinned': True})[0] == 200
    star_bytes, bookmark_bytes = httpd.session_pins.path.read_bytes(), httpd.bookmarks.path.read_bytes()
    page = request(pane, '/api/history/programs')[1]
    by_key = {r['archived']['key']: r for r in page['claude'] + page['opencode']}
    for key in keys:
        row = by_key[key]
        live_key = ('claude:cc-' + row['parentUuid'] + '/agent-' + row['agentId'] if row.get('role') == 'subagent'
                    else 'opencode:' + row['id'] if 'id' in row else 'claude:cc-' + row['uuid'])
        assert live_key == key == row['archived']['key']
        for route in ('/api/history/sessions?keys=' + key, '/api/history/glance?key=' + key,
                      '/api/history/events?key=' + key):
            assert request(pane, route)[0] == 200
    for view in ('week', 'month', 'all'):
        assert httpd.session_universe.project(view, 2_000_000_000_000) == (set(), {})
        assert request(pane, '/api/claude/sessions?view=' + view)[0] == 200
        assert request(pane, '/api/opencode/programs?view=' + view)[0] == 200
    assert request(pane, '/api/history/sessions?unit=program:HISTRY')[0] == 200
    cards = request(pane, '/api/program-cards')[1]
    assert all(not g['programs'] for g in cards['groups'])  # A 🔖 is never a program ★.
    assert request(pane, '/api/program-cards?core=HISTRY')[0] == 200
    assert request(pane, '/api/showcase')[1]['showcase'] == {}
    expected = {'session:' + key for key in keys}
    assert set(request(pane, '/api/pins')[1]['pins']) == expected
    assert set(request(pane)[1]['bookmarks']) == {'program:HISTRY'}
    assert set(SessionPins().all()) == expected
    assert set(Bookmarks().all()) == {'program:HISTRY'}
    assert (httpd.session_pins.path.read_bytes(), httpd.bookmarks.path.read_bytes()) == (star_bytes, bookmark_bytes)
