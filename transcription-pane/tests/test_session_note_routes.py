"""/api/session-notes and the session-note life cycle, with scratch stores and inert readers only."""
import scratch_settings  # Must precede every project import (including server's lazy stores).
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server
from bookmarks import Bookmarks
from history_archive import HistoryArchive
from history_fixture import Archive
from oc_history_settings import load
from oc_pins import SessionPins
from program_cards import ProgramCards
from session_notes import NOTE_LIMIT, SessionNotes
from showcase import Showcase
from test_history_archive import CHILD, HELPER, LEAD, world
from test_universe_routes import RecordingFacade, RecordingPrograms
from universe import UniverseEvidence

ROUTE = '/api/session-notes'
KEY = 'session:opencode:ses_abcdefgh'


def request(pane, route=ROUTE, method='GET', data=None, headers=(), raw=None):
    httpd, _ = pane
    body = raw if raw is not None else json.dumps(data, ensure_ascii=False).encode() if data is not None or method == 'POST' else None
    conn = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=15)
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
    read = reply.read()
    assert reply.getheader('Access-Control-Allow-Origin') is None
    conn.close()
    return reply.status, json.loads(read) if read else None


def note(key=KEY, text='why this matters'):
    return {'schemaVersion': 1, 'key': key, 'note': text}


class SessionNoteRoutes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({key: str(tmp / value) for key, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        settings = load()
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.session_notes, httpd.bookmarks, httpd.session_pins, httpd.showcase = SessionNotes(), Bookmarks(), SessionPins(), Showcase()
        httpd.session_universe = UniverseEvidence(settings=settings, pins=httpd.session_pins,
                                                 showcase=httpd.showcase, ledger=lambda: {})
        httpd.program_cards, httpd.history_archive = ProgramCards(), HistoryArchive()
        httpd.claude_reader, httpd.opencode_programs = RecordingFacade(), RecordingPrograms()
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
            httpd.history_archive._close()
        self.addCleanup(stop)
        self.pane = httpd, settings

    def test_roundtrip_reopen_clear_and_store_separation(self):
        pane = self.pane
        httpd, settings = pane
        assert request(pane) == (200, {'schemaVersion': 1, 'notes': {}})
        assert not httpd.session_notes.path.exists()  # A read creates neither file nor lock.
        assert not httpd.session_notes.lock_path.exists()
        httpd.session_pins.set('program:STAR01')
        httpd.showcase.set('program:SHOW01')
        httpd.bookmarks.set('program:BOOK01')
        before = httpd.session_pins.path.read_bytes(), httpd.showcase.path.read_bytes(), httpd.bookmarks.path.read_bytes()
        text = 'first line\n\nthird line 📝'
        status, reply = request(pane, method='POST', data=note(text=text))
        assert status == 200 and {'schemaVersion', 'notes', 'outcome', 'current', 'snapshotRevision'} <= set(reply)
        entry = reply['notes'][KEY]
        assert entry['note'] == text and type(entry['pinned_at']) is float
        again = request(pane, method='POST', data=note(text=text))[1]
        assert again['notes'] == reply['notes'] and again['outcome'] == 'applied'
        assert again['snapshotRevision'] == reply['snapshotRevision']
        assert request(pane) == (200, {'schemaVersion': 1, 'notes': reply['notes']})
        assert httpd.session_notes.path == Path(settings.mark_path('session_notes'))
        assert httpd.session_notes.path.name == 'session-notes.json'
        assert SessionNotes().all() == {KEY: entry}  # What a restarted server would read.
        status, cleared = request(pane, method='POST', data=note(text=''))
        assert status == 200 and cleared['notes'] == {} and cleared['current'] == ''
        assert json.loads(httpd.session_notes.path.read_text()) == {'schemaVersion': 1, 'notes': {}}
        assert (httpd.session_pins.path.read_bytes(), httpd.showcase.path.read_bytes(), httpd.bookmarks.path.read_bytes()) == before


    def test_schema_and_existing_origin_rules(self):
        pane = self.pane
        assert request(pane)[0] == 200
        good = note()
        bad = [None, [], {**good, 'schemaVersion': True}, {**good, 'schemaVersion': 2}, {**good, 'note': None}, {**good, 'note': 3},
               {**good, 'pinned': True}, {**good, 'key': 'program:BOOK01'}, {**good, 'key': 'session:opencode:nope'}, {**good, 'key': 7},
               {k: v for k, v in good.items() if k != 'note'}, {k: v for k, v in good.items() if k != 'key'},
               {**good, 'note': 'x' * (NOTE_LIMIT + 1)}]
        for data in bad:
            assert request(pane, method='POST', data=data)[0] == 400, data
        for route, method, headers, code in (
            (ROUTE + '?x=1', 'GET', (), 400),
            (ROUTE + '?x=1', 'POST', (), 403),
            (ROUTE, 'POST', (('Content-Type', 'text/plain'),), 403),
            (ROUTE, 'GET', (('Origin', 'http://foreign.invalid'),), 403),
            (ROUTE, 'POST', (('Origin', 'http://foreign.invalid'),), 403),
            (ROUTE, 'PUT', (), 405), (ROUTE, 'OPTIONS', (), 403)):
            assert request(pane, route, method, good if method == 'POST' else None, headers)[0] == code
        assert not pane[0].session_notes.path.exists()


    def test_the_body_limit_carries_a_full_note_and_refuses_more(self):
        pane = self.pane
        assert request(pane, method='POST', data=note(text='📝' * NOTE_LIMIT))[0] == 200
        assert request(pane)[1]['notes'][KEY]['note'] == '📝' * NOTE_LIMIT
        status, reply = request(pane, method='POST', raw=json.dumps(note(text='x' * (128 * 1024))).encode())
        assert status == 413 and reply['status'] == 'body-limit'
        assert request(pane)[1]['notes'][KEY]['note'] == '📝' * NOTE_LIMIT


    def test_uses_the_phone_serve_policy(self):
        pane = self.pane
        assert request(pane)[0] == 200
        httpd, _ = pane
        origin, login = 'https://pane.example.ts.net', 'dan@example.test'
        headers = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
        assert request(pane, headers=headers)[0] == 403
        config = self.tmp / 'pane-remote.json'
        config.write_text(json.dumps({'origin': origin, 'login': login}))
        httpd.remote_origin_policy = server.load_remote_policy(config)
        assert request(pane, method='POST', data=note(), headers=headers)[0] == 200
        for extra in [('Origin', origin), ('Sec-Fetch-Site', 'cross-site')]:
            for method in ('GET', 'POST'):
                assert request(pane, method=method, data=note() if method == 'POST' else None, headers=headers + [extra])[0] == 403
        assert list(request(pane, headers=headers)[1]['notes']) == [KEY]


    def test_fresh_writes_preserve_other_notes_and_fail_without_damage(self):
        pane = self.pane
        assert request(pane)[0] == 200
        httpd, _ = pane
        SessionNotes().set_note('session:opencode:ses_dansetnote', 'set after this server last read')
        assert set(request(pane, method='POST', data=note())[1]['notes']) == {'session:opencode:ses_dansetnote', KEY}
        before = httpd.session_notes.path.read_bytes()
        def fail(*_):
            raise OSError('fixture write failure')
        with mock.patch.object(httpd.session_notes, '_write', fail):
            assert request(pane, method='POST', data=note(text='lost'))[0] == 502
        assert httpd.session_notes.path.read_bytes() == before
        del httpd.session_notes
        with mock.patch.object(server, '_session_notes', SessionNotes()):
            assert set(request(pane)[1]['notes']) == {'session:opencode:ses_dansetnote', KEY}


    def test_a_note_outlives_unstar_and_re_star_through_the_real_routes(self):
        """Life cycle: Unstar, re-star. The star routes never reach the note's file."""
        pane = self.pane
        httpd, _ = pane
        star = {'schemaVersion': 1, 'key': KEY, 'pinned': True}
        assert request(pane, '/api/pins', 'POST', star)[0] == 200
        assert request(pane, method='POST', data=note())[0] == 200
        before = httpd.session_notes.path.read_bytes(), httpd.session_notes.path.stat().st_mtime_ns
        assert 'note' not in request(pane, '/api/pins')[1]['pins'][KEY]
        assert request(pane, '/api/pins', 'POST', {**star, 'pinned': False})[0] == 200
        assert KEY not in request(pane, '/api/pins')[1]['pins']
        assert request(pane)[1]['notes'][KEY]['note'] == 'why this matters'
        assert request(pane, '/api/pins', 'POST', star)[0] == 200
        assert KEY in request(pane, '/api/pins')[1]['pins']
        assert request(pane)[1]['notes'][KEY]['note'] == 'why this matters'
        assert (httpd.session_notes.path.read_bytes(), httpd.session_notes.path.stat().st_mtime_ns) == before


    def test_one_conversation_one_note_survives_every_read_path_without_live_members(self):
        """Life cycle: History vs normal view, and trimmed. One key per conversation; reads never prune."""
        pane = self.pane
        assert request(pane)[0] == 200
        httpd, settings = pane
        archive = Archive(settings.archive_path)
        world(archive)
        archive.close()
        keys = ['claude:cc-' + LEAD, f'claude:cc-{LEAD}/agent-a1b2c3d4', 'opencode:' + HELPER, 'opencode:' + CHILD]
        # There is deliberately no live copy of ANY fixture conversation.
        httpd.session_universe.publish('claude', [])
        httpd.session_universe.publish('opencode', [])
        for key in keys:
            assert request(pane, method='POST', data=note('session:' + key, 'note on ' + key))[0] == 200
        before = httpd.session_notes.path.read_bytes()
        page = request(pane, '/api/history/programs')[1]
        by_key = {r['archived']['key']: r for r in page['claude'] + page['opencode']}
        notes = request(pane)[1]['notes']
        for key in keys:
            row = by_key[key]
            live_key = ('claude:cc-' + row['parentUuid'] + '/agent-' + row['agentId'] if row.get('role') == 'subagent'
                        else 'opencode:' + row['id'] if 'id' in row else 'claude:cc-' + row['uuid'])
            assert live_key == key == row['archived']['key']  # The live row and the History row find one note.
            assert notes['session:' + key]['note'] == 'note on ' + key
            for route in ('/api/history/sessions?keys=' + key, '/api/history/glance?key=' + key, '/api/history/events?key=' + key):
                assert request(pane, route)[0] == 200
        for view in ('week', 'month', 'all'):
            assert request(pane, '/api/claude/sessions?view=' + view)[0] == 200
            assert request(pane, '/api/opencode/programs?view=' + view)[0] == 200
        # A note admits nothing to the live universe, stars nothing and cards nothing.
        for view in ('week', 'month', 'all'):
            assert httpd.session_universe.project(view, 2_000_000_000_000) == (set(), {})
        assert request(pane, '/api/pins')[1]['pins'] == {}
        assert request(pane, '/api/showcase')[1]['showcase'] == {}
        assert httpd.session_notes.path.read_bytes() == before
        assert set(SessionNotes().all()) == {'session:' + key for key in keys}


if __name__ == '__main__':
    unittest.main()
