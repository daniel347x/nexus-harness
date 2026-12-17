"""🔖 /api/bookmarks live Class C route over D2 MarkStore + F4 Dan door and History read invariance."""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time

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
from showcase import Showcase  # noqa: E402
from test_history_archive import CHILD, HELPER, LEAD, world  # noqa: E402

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


@pytest.fixture
def pane(tmp_path, monkeypatch):
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    ns_link = tmp_path / 'ns_oc-manager-app'
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to('cgroup:[4026531835]')
    cgroup = tmp_path / 'cg_oc-manager-app'
    cgroup.write_text('0::/system.slice/oc-manager-app.service\n', encoding='utf-8')
    ownership = tmp_path / 'f4_ownership.toml'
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
    monkeypatch.setattr(identity, 'DEFAULT_NS_LINK', ns_link)
    monkeypatch.setattr(identity, 'DEFAULT_CGROUP_FILE', cgroup)
    monkeypatch.setattr(identity, 'DEFAULT_OWNERSHIP_CONFIG', ownership)
    db_path, settings = scenario(tmp_path, monkeypatch)
    hub_fixture.bind(db_path)
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.bookmarks, httpd.session_pins, httpd.showcase = Bookmarks(), SessionPins(), Showcase()
    httpd.history_archive = HistoryArchive()
    httpd.access_verifier = _verifier()
    thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    try:
        yield httpd, settings, db_path, tmp_path
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        httpd.history_archive._close()


def request(pane, route='/api/bookmarks', method='GET', data=None, headers=(), *, door=None):
    httpd = pane[0]
    body = json.dumps(data).encode() if data is not None or method == 'POST' else None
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
    conn.endheaders(body)
    reply = conn.getresponse()
    raw = reply.read()
    assert reply.getheader('Access-Control-Allow-Origin') is None
    conn.close()
    return reply.status, json.loads(raw) if raw else None


def test_bookmark_route_roundtrip_reopen_and_store_separation(pane):
    httpd, _settings, db_path, tmp_path = pane
    assert request(pane) == (200, {'schemaVersion': 1, 'bookmarks': {}})
    _no_legacy_files(tmp_path)
    assert request(pane, '/api/pins', 'POST', {'schemaVersion': 1, 'key': 'program:STAR01', 'pinned': True})[0] == 200
    httpd.showcase.set('program:SHOW01')
    before = (httpd.session_pins.all(), httpd.showcase.all())
    payload = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    status, reply = request(pane, method='POST', data=payload)
    assert status == 200 and set(reply) == {'schemaVersion', 'bookmarks'}
    entry = reply['bookmarks']['program:BOOK01']
    assert type(entry['pinned_at']) is float
    status2, reply2 = request(pane, method='POST', data=payload)
    assert status2 == 200 and set(reply2['bookmarks']) == {'program:BOOK01'}
    assert type(reply2['bookmarks']['program:BOOK01']['pinned_at']) is float
    assert Bookmarks().all() == reply2['bookmarks']
    rows = sql_rows(db_path, "SELECT kind FROM mark_marks WHERE subject='program:[ap:BOOK01]' AND cleared_at IS NULL")
    assert [r['kind'] for r in rows] == ['bookmark']
    assert request(pane, method='POST', data={**payload, 'pinned': False}) == (
        200, {'schemaVersion': 1, 'bookmarks': {}})
    assert Bookmarks().all() == {}
    assert (httpd.session_pins.all(), httpd.showcase.all()) == before
    _no_legacy_files(tmp_path)


def test_bookmark_route_schema_method_and_door_rules(pane):
    assert request(pane)[0] == 200
    good = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    # Class C write requires a verified Dan door (loopback alone is refused 403 dan_door_required).
    status, reply = request(pane, method='POST', data=good, door=False)
    assert status == 403 and reply['status'] == 'dan_door_required'
    bad = [None, [], {**good, 'schemaVersion': True}, {**good, 'pinned': 1},
           {**good, 'mark': 'keep'}, {**good, 'key': 'program:book01'},
           {**good, 'key': 'session:opencode:ses_abcdefgh'}, {k: v for k, v in good.items() if k != 'pinned'}]
    for data in bad:
        assert request(pane, method='POST', data=data)[0] == 400, data
    for route, method, headers, door, code in (
        ('/api/bookmarks?x=1', 'GET', (), False, 400),
        ('/api/bookmarks?x=1', 'POST', (), True, 403),
        ('/api/bookmarks', 'POST', (('Content-Type', 'text/plain'),), True, 403),
        ('/api/bookmarks', 'PUT', (), True, 405),
        ('/api/bookmarks', 'OPTIONS', (), False, 403),
    ):
        assert request(pane, route, method, good if method == 'POST' else None, headers, door=door)[0] == code
    assert Bookmarks().all() == {}


def test_bookmark_route_fresh_writes_preserve_other_marks_and_fail_without_damage(pane, monkeypatch):
    assert request(pane)[0] == 200
    httpd = pane[0]
    # Another store instance represents a mark Dan set after this server's preceding read.
    Bookmarks().set('program:DANSET')
    good = {'schemaVersion': 1, 'key': 'program:BOOK01', 'pinned': True}
    assert set(request(pane, method='POST', data=good)[1]['bookmarks']) == {'program:DANSET', 'program:BOOK01'}
    before = Bookmarks().all()

    def fail(*_):
        raise OSError('fixture write failure')

    monkeypatch.setattr(httpd.bookmarks, 'set', fail)
    status, reply = request(pane, method='POST', data={**good, 'pinned': False})
    assert status == 503 and reply['status'] == 'read-failure'
    assert Bookmarks().all() == before
    monkeypatch.delattr(httpd, 'bookmarks')
    monkeypatch.setattr(server, '_bookmarks', Bookmarks())
    assert set(request(pane)[1]['bookmarks']) == {'program:DANSET', 'program:BOOK01'}


def test_bookmark_and_pin_marks_survive_history_reads_without_live_members(pane):
    """Archived Claude main/subagent + OpenCode main/child keep their live keys; History reads never prune."""
    assert request(pane)[0] == 200
    _httpd, settings, _db_path, tmp_path = pane
    archive = Archive(settings.archive_path)
    world(archive)
    archive.close()
    keys = ['claude:cc-' + LEAD, f'claude:cc-{LEAD}/agent-a1b2c3d4',
            'opencode:' + HELPER, 'opencode:' + CHILD]
    for key in keys:
        assert request(pane, '/api/pins', 'POST', {'schemaVersion': 1, 'key': 'session:' + key, 'pinned': True})[0] == 200
    assert request(pane, method='POST', data={'schemaVersion': 1, 'key': 'program:HISTRY', 'pinned': True})[0] == 200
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
    assert request(pane, '/api/history/sessions?unit=program:HISTRY')[0] == 200
    assert request(pane, '/api/showcase')[1]['showcase'] == {}
    expected = {'session:' + key.partition(':')[2] for key in keys}
    assert set(request(pane, '/api/pins')[1]['pins']) == expected
    assert set(request(pane)[1]['bookmarks']) == {'program:HISTRY'}
    assert set(SessionPins().all()) == expected
    assert set(Bookmarks().all()) == {'program:HISTRY'}
    _no_legacy_files(tmp_path)
