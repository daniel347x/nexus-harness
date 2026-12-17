"""/api/session-notes live Class C route over D2 MarkStore + F4 Dan door and History read invariance."""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

TESTS = Path(__file__).resolve().parent
PANE = TESTS.parent
ROOT = PANE.parent
for _path in (str(TESTS), str(PANE), str(ROOT / 'scripts')):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from _mark_store_fixture import scenario, sql_rows  # noqa: E402
from engine import identity  # noqa: E402
import hub_fixture  # noqa: E402
import server  # noqa: E402
from bookmarks import Bookmarks  # noqa: E402
from history_archive import HistoryArchive  # noqa: E402
from history_fixture import Archive  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from session_notes import NOTE_LIMIT, SessionNotes  # noqa: E402
from showcase import Showcase  # noqa: E402
from test_history_archive import CHILD, HELPER, LEAD, world  # noqa: E402

ROUTE = '/api/session-notes'
KEY = 'session:opencode:ses_abcdefgh'
WIRE_KEY = 'session:ses_abcdefgh'

TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = 'fixture-kid-1'


def _access_token() -> str:
    now = int(time.time())
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'iat': now, 'nbf': now,
               'exp': now + 600, 'type': 'app', 'sub': 'fixture-user'}
    return jwt.encode(payload, RSA_KEY, algorithm='RS256', headers={'kid': KID})


def _verifier():
    from cloudflare_access import AccessVerifier
    jwks = {'keys': [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), 'kid': KID,
                      'alg': 'RS256', 'use': 'sig'}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def _dan_door() -> list[tuple[str, str]]:
    return [('Cf-Access-Jwt-Assertion', _access_token())]


def _no_legacy_files(tmp_path: Path) -> None:
    library = tmp_path / 'library'
    for root in (library / 'app-marks', library / 'item-favorites'):
        files = [p for p in root.rglob('*') if p.is_file()] if root.exists() else []
        assert not files, f'unexpected legacy mark files under {root}: {files}'


def request(pane, route=ROUTE, method='GET', data=None, headers=(), raw=None, *, door=None):
    httpd = pane[0]
    body = raw if raw is not None else json.dumps(data, ensure_ascii=False).encode() if data is not None or method == 'POST' else None
    conn = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=15)
    fields = list(headers)
    if method != 'GET' if door is None else door:
        fields.extend(_dan_door())
    conn.putrequest(method, route, skip_host=any(k.lower() == 'host' for k, _ in fields))
    for name, value in fields:
        conn.putheader(name, value)
    if body is not None:
        if not any(k.lower() == 'content-type' for k, _ in fields):
            conn.putheader('Content-Type', 'application/json')
        conn.putheader('Content-Length', str(len(body)))
    send_error = None
    try:
        conn.endheaders(body)
    except (BrokenPipeError, ConnectionResetError) as error:
        send_error = error
    reply = conn.getresponse()
    if send_error is not None and reply.status != 413:
        conn.close()
        raise send_error
    read = reply.read()
    assert reply.getheader('Access-Control-Allow-Origin') is None
    conn.close()
    return reply.status, json.loads(read) if read else None


def note(key=KEY, text='why this matters'):
    return {'schemaVersion': 1, 'key': key, 'note': text}


class SessionNoteRoutes(unittest.TestCase):
    def setUp(self):
        base = Path('/tmp/opencode')
        base.mkdir(parents=True, exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=str(base))
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        mp = pytest.MonkeyPatch()
        self.addCleanup(mp.undo)
        for var in identity.SESSION_ENV_VARS:
            mp.delenv(var, raising=False)
        ns_link = self.tmp / 'ns_oc-manager-app'
        if not ns_link.exists() and not ns_link.is_symlink():
            ns_link.symlink_to('cgroup:[4026531835]')
        cgroup = self.tmp / 'cg_oc-manager-app'
        cgroup.write_text('0::/system.slice/oc-manager-app.service\n', encoding='utf-8')
        ownership = self.tmp / 'f4_ownership.toml'
        ownership.write_text(
            'message_key_families = []\n\n'
            '[[extension_fillers]]\n'
            'piece = "F4"\n'
            'factory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\n'
            'store_modules = []\n\n'
            '[[non_session_actors]]\n'
            'id = "app:oc-manager-app"\n'
            'kind = "app"\n'
            'unit = "oc-manager-app.service"\n'
            'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\n',
            encoding='utf-8',
        )
        mp.setattr(identity, 'DEFAULT_NS_LINK', ns_link)
        mp.setattr(identity, 'DEFAULT_CGROUP_FILE', cgroup)
        mp.setattr(identity, 'DEFAULT_OWNERSHIP_CONFIG', ownership)
        self.db_path, settings = scenario(self.tmp, mp)
        hub_fixture.bind(self.db_path)
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.session_notes, httpd.bookmarks, httpd.session_pins, httpd.showcase = (
            SessionNotes(), Bookmarks(), SessionPins(), Showcase()
        )
        httpd.history_archive = HistoryArchive()
        httpd.access_verifier = _verifier()
        thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            httpd.history_archive._close()

        self.addCleanup(stop)
        self.pane = httpd, settings

    def test_roundtrip_reopen_clear_and_store_separation(self):
        pane = self.pane
        httpd, _settings = pane
        assert request(pane) == (200, {'schemaVersion': 1, 'notes': {}})
        _no_legacy_files(self.tmp)
        assert request(pane, '/api/pins', 'POST', {'schemaVersion': 1, 'key': 'program:STAR01', 'pinned': True})[0] == 200
        httpd.showcase.set('program:SHOW01')
        httpd.bookmarks.set('program:BOOK01')
        before = (httpd.session_pins.all(), httpd.showcase.all(), httpd.bookmarks.all())
        text = 'first line\n\nthird line 📝'
        status, reply = request(pane, method='POST', data=note(text=text))
        assert status == 200 and {'schemaVersion', 'notes', 'outcome', 'current', 'snapshotRevision'} <= set(reply)
        entry = reply['notes'][WIRE_KEY]
        assert entry['note'] == text and type(entry['pinned_at']) is float
        again = request(pane, method='POST', data=note(text=text))[1]
        assert again['notes'] == reply['notes'] and again['outcome'] == 'applied'
        assert again['snapshotRevision'] == reply['snapshotRevision']
        assert request(pane) == (200, {'schemaVersion': 1, 'notes': reply['notes']})
        assert SessionNotes().all() == {WIRE_KEY: entry}  # What a restarted server would read.
        rows = sql_rows(self.db_path, "SELECT text FROM mark_notes WHERE subject_kind='session' AND subject_id='ses_abcdefgh'")
        assert [r['text'] for r in rows] == [text]
        status, cleared = request(pane, method='POST', data=note(text=''))
        assert status == 200 and cleared['notes'] == {} and cleared['current'] == ''
        assert SessionNotes().all() == {}
        assert (httpd.session_pins.all(), httpd.showcase.all(), httpd.bookmarks.all()) == before
        _no_legacy_files(self.tmp)

    def test_schema_method_and_door_rules(self):
        pane = self.pane
        assert request(pane)[0] == 200
        good = note()
        status, reply = request(pane, method='POST', data=good, door=False)
        assert status == 403 and reply['status'] == 'dan_door_required'
        bad = [None, [], {**good, 'schemaVersion': True}, {**good, 'schemaVersion': 2}, {**good, 'note': None}, {**good, 'note': 3},
               {**good, 'pinned': True}, {**good, 'key': 'program:BOOK01'}, {**good, 'key': 'session:opencode:nope'}, {**good, 'key': 7},
               {k: v for k, v in good.items() if k != 'note'}, {k: v for k, v in good.items() if k != 'key'},
               {**good, 'note': 'x' * (NOTE_LIMIT + 1)}]
        for data in bad:
            assert request(pane, method='POST', data=data)[0] == 400, data
        for route, method, headers, door, code in (
            (ROUTE + '?x=1', 'GET', (), False, 400),
            (ROUTE + '?x=1', 'POST', (), True, 403),
            (ROUTE, 'POST', (('Content-Type', 'text/plain'),), True, 403),
            (ROUTE, 'PUT', (), True, 405),
            (ROUTE, 'OPTIONS', (), False, 403),
        ):
            assert request(pane, route, method, good if method == 'POST' else None, headers, door=door)[0] == code
        assert SessionNotes().all() == {}

    def test_the_body_limit_carries_a_full_note_and_refuses_more(self):
        pane = self.pane
        assert request(pane, method='POST', data=note(text='📝' * NOTE_LIMIT))[0] == 200
        assert request(pane)[1]['notes'][WIRE_KEY]['note'] == '📝' * NOTE_LIMIT
        status, reply = request(pane, method='POST', raw=json.dumps(note(text='x' * (128 * 1024))).encode())
        assert status == 413 and reply['status'] == 'body-limit'
        assert request(pane)[1]['notes'][WIRE_KEY]['note'] == '📝' * NOTE_LIMIT

    def test_fresh_writes_preserve_other_notes_and_fail_without_damage(self):
        pane = self.pane
        assert request(pane)[0] == 200
        httpd, _ = pane
        SessionNotes().set_note('session:opencode:ses_dansetnote', 'set after this server last read')
        assert set(request(pane, method='POST', data=note())[1]['notes']) == {'session:ses_dansetnote', WIRE_KEY}
        before = SessionNotes().all()

        def fail(*_):
            raise OSError('fixture write failure')

        with mock.patch.object(httpd.session_notes, 'save_note', fail):
            status, reply = request(pane, method='POST', data=note(text='lost'))
        assert status == 503 and reply['status'] == 'read-failure'
        assert SessionNotes().all() == before
        del httpd.session_notes
        with mock.patch.object(server, '_session_notes', SessionNotes()):
            assert set(request(pane)[1]['notes']) == {'session:ses_dansetnote', WIRE_KEY}

    def test_a_note_outlives_unstar_and_re_star_through_the_real_routes(self):
        """Life cycle: Unstar, re-star. The star routes never reach the session note."""
        pane = self.pane
        star = {'schemaVersion': 1, 'key': KEY, 'pinned': True}
        assert request(pane, '/api/pins', 'POST', star)[0] == 200
        assert request(pane, method='POST', data=note())[0] == 200
        before_entry = SessionNotes().all()[WIRE_KEY]
        assert 'note' not in request(pane, '/api/pins')[1]['pins'][WIRE_KEY]
        assert request(pane, '/api/pins', 'POST', {**star, 'pinned': False})[0] == 200
        assert WIRE_KEY not in request(pane, '/api/pins')[1]['pins']
        assert request(pane)[1]['notes'][WIRE_KEY]['note'] == 'why this matters'
        assert request(pane, '/api/pins', 'POST', star)[0] == 200
        assert WIRE_KEY in request(pane, '/api/pins')[1]['pins']
        assert request(pane)[1]['notes'][WIRE_KEY] == before_entry
        assert SessionNotes().all()[WIRE_KEY] == before_entry

    def test_session_notes_survive_history_reads_without_live_members(self):
        """Life cycle: History reads on archived-only sessions keep one key and never prune notes."""
        pane = self.pane
        assert request(pane)[0] == 200
        _httpd, settings = pane
        archive = Archive(settings.archive_path)
        world(archive)
        archive.close()
        keys = ['claude:cc-' + LEAD, f'claude:cc-{LEAD}/agent-a1b2c3d4', 'opencode:' + HELPER, 'opencode:' + CHILD]
        for key in keys:
            assert request(pane, method='POST', data=note('session:' + key, 'note on ' + key))[0] == 200
        page = request(pane, '/api/history/programs')[1]
        by_key = {r['archived']['key']: r for r in page['claude'] + page['opencode']}
        notes = request(pane)[1]['notes']
        for key in keys:
            row = by_key[key]
            live_key = ('claude:cc-' + row['parentUuid'] + '/agent-' + row['agentId'] if row.get('role') == 'subagent'
                        else 'opencode:' + row['id'] if 'id' in row else 'claude:cc-' + row['uuid'])
            assert live_key == key == row['archived']['key']  # The live row and the History row find one note.
            wire = 'session:' + key.partition(':')[2]
            assert notes[wire]['note'] == 'note on ' + key
            for route in ('/api/history/sessions?keys=' + key, '/api/history/glance?key=' + key, '/api/history/events?key=' + key):
                assert request(pane, route)[0] == 200
        assert request(pane, '/api/pins')[1]['pins'] == {}
        assert request(pane, '/api/showcase')[1]['showcase'] == {}
        assert set(SessionNotes().all()) == {'session:' + key.partition(':')[2] for key in keys}
        _no_legacy_files(self.tmp)


if __name__ == '__main__':
    unittest.main()
