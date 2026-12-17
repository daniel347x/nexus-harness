"""U2: the marks that predate the layer as kinds on /api/marks/<kind> (stars, showcase, bookmarks, session-notes,
view-roots) over the one migrated engine store.

Each test seeds a private, migrated ``engine.sqlite3`` through ``_mark_store_fixture`` and compares the old
route with its kind on the same store instances: every change goes through both routes, a GET changes nothing,
and there is no Library document, byte identity or lock file left to assert.
"""
import sys
import http.client
import json
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
import unittest
from pathlib import Path
from urllib.parse import quote

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import T0, scenario, sql_rows  # noqa: E402  (also sets the pane and scripts paths)

from engine import identity  # noqa: E402
from engine.mark.addresses import to_canonical, to_wire  # noqa: E402
import marks  # noqa: E402
import server  # noqa: E402
from bookmarks import Bookmarks  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from session_notes import SessionNotes  # noqa: E402
from showcase import Showcase  # noqa: E402
from view_roots import ViewRoots  # noqa: E402

PROGRAM, OTHER = 'program:ABC123', 'program:XYZ789'
SESSION = 'session:claude:cc-11111111-2222-4333-8444-555555555555'
WIRE_SESSION = to_wire(to_canonical(SESSION))
SUBAGENT = SESSION + '/agent-a1bc_2-x'
OPENCODE = 'session:opencode:ses_abcdef123456'
WIRE_OPENCODE = to_wire(to_canonical(OPENCODE))
OLD = {'stars': ('/api/pins', 'pins'), 'showcase': ('/api/showcase', 'showcase'),
       'bookmarks': ('/api/bookmarks', 'bookmarks'), 'session-notes': ('/api/session-notes', 'notes')}

TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = 'fixture-kid-1'


def _access_token():
    now = int(time.time())
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'iat': now, 'nbf': now,
               'exp': now + 600, 'type': 'app', 'sub': 'fixture-user'}
    return jwt.encode(payload, RSA_KEY, algorithm='RS256', headers={'kid': KID})


def _verifier():
    from cloudflare_access import AccessVerifier
    jwks = {'keys': [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), 'kid': KID,
                      'alg': 'RS256', 'use': 'sig'}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def _dan_door():
    return {'Cf-Access-Jwt-Assertion': _access_token()}


def test_metadata_descriptors_are_fresh_and_never_construct_a_mark_store(monkeypatch):
    def unexpected_store(*args, **kwargs):
        raise AssertionError('metadata must not construct a mark store')

    for kind in marks.KINDS.values():
        monkeypatch.setattr(kind, '__init__', unexpected_store)
    registry = marks.Registry()
    first = registry.descriptors()
    assert list(first['kinds']) == list(marks.KINDS)
    for name, kind in marks.KINDS.items():
        assert first['kinds'][name] == kind.descriptor()
        assert tuple(first['kinds'][name]['entity_kinds']) == kind.entity_kinds
        assert first['kinds'][name]['storage_key'] == kind.storage_key
    assert first['entity_patterns']['program'] == r'^program:[A-Z0-9]{6}$'
    assert all(r'\Z' not in value for value in first['entity_patterns'].values())
    first['kinds']['stars']['prefixes'].clear()
    first['kinds']['view-roots']['what'] = 'Changed only in this caller'
    assert registry.descriptors()['kinds']['stars']['prefixes'] == ['program:', 'session:']
    assert registry.descriptors()['kinds']['view-roots']['what'] == 'Recent roots change'
    assert registry._made == {}


@pytest.mark.parametrize('filename', [
    'models.json', 'allocator-providers.json', 'seat_roles.toml', 'actors.toml',
    'standing_roles.toml', 'workflowy_pointers.toml', 'native_surface.toml',
])
@pytest.mark.parametrize('damage', ['missing', 'corrupt', 'invalid'])
def test_metadata_sources_fail_closed_after_a_warm_read(tmp_path, filename, damage):
    import app_metadata

    config = tmp_path / 'config'
    config.mkdir()
    for name in ('models.json', 'allocator-providers.json', 'seat_roles.toml', 'actors.toml',
                 'standing_roles.toml', 'workflowy_pointers.toml', 'native_surface.toml'):
        (config / name).write_bytes((app_metadata.REPO / 'config' / name).read_bytes())
    before = app_metadata.build_metadata(config_dir=config, commit='a' * 40)
    source = config / filename
    original = source.read_bytes()
    if damage == 'missing':
        source.unlink()
    elif damage == 'corrupt':
        source.write_text('{not JSON' if source.suffix == '.json' else '[[[not TOML', encoding='utf-8')
    else:
        source.write_text('{}' if source.suffix == '.json' else 'schema_version = 999', encoding='utf-8')
    with pytest.raises(app_metadata.MetadataUnavailableError) as caught:
        app_metadata.build_metadata(config_dir=config, commit='a' * 40)
    assert Path(caught.value.source).name == filename
    assert caught.value.reason
    source.write_bytes(original)
    assert app_metadata.build_metadata(config_dir=config, commit='a' * 40) == before


def test_metadata_etag_covers_canonical_payload_and_commit():
    import hashlib
    import app_metadata

    payload = app_metadata.build_metadata(commit='0123456789abcdef' * 2)
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    expected = '"app-meta-v1-0123456789ab-' + hashlib.sha256(encoded).hexdigest()[:12] + '"'
    assert app_metadata.etag_for(payload) == expected
    assert app_metadata.etag_for(dict(reversed(list(payload.items())))) == expected
    assert app_metadata.etag_for({**payload, 'commit': 'f' * 40}) != expected
    assert app_metadata.etag_for({**payload, 'semantic_kinds': ['custom']}) != expected


class Clock:
    def __init__(self, now=1700000000.0, step=1.0):
        self.now, self.step = float(now), float(step)

    def __call__(self):
        self.now += self.step
        return self.now


def stores(clock):
    """Every legacy store over the one private migrated engine store, sharing one clock."""
    return {'stars': SessionPins(clock=clock), 'showcase': Showcase(clock=clock),
            'bookmarks': Bookmarks(clock=clock), 'session-notes': SessionNotes(clock=clock),
            'view-roots': ViewRoots(clock=clock)}


def kind_set(changes):
    return {'schemaVersion': 1, 'set': changes}


def root(handle, **extra):
    return {'id': 1, 'root': True, 'kind': 'node', 'handle': handle, 'how': 'node', 'name': None, 'from': 'outside', **extra}


def op(name, **fields):
    return {'schemaVersion': 1, 'op': name, **fields}


class Pane:
    """One ephemeral pane server: the old routes over `stores`, and the marks route's kinds over the same instances."""

    def __init__(self, case, tmp_path, monkeypatch, metadata=None):
        tmp_path = Path(tmp_path)
        tmp_path.mkdir(parents=True, exist_ok=True)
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
        self.path, self.settings = scenario(tmp_path, monkeypatch)
        self.clock = Clock()
        self.stores = stores(self.clock)
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        s = self.stores
        httpd.session_pins, httpd.showcase, httpd.bookmarks = s['stars'], s['showcase'], s['bookmarks']
        httpd.session_notes, httpd.view_roots = s['session-notes'], s['view-roots']
        httpd.access_verifier = _verifier()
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

    def request(self, route, method='GET', data=None, raw=None, *, door=None):
        payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        conn.putrequest(method, route)
        if method != 'GET' if door is None else door:
            for name, value in _dan_door().items():
                conn.putheader(name, value)
        if payload is not None:
            conn.putheader('Content-Type', 'application/json')
            conn.putheader('Content-Length', str(len(payload)))
        conn.endheaders(payload)
        reply = conn.getresponse()
        read = reply.read()
        conn.close()
        return reply.status, json.loads(read) if read else None

    def kind(self, kind, rev=None):
        route = f'/api/marks/{kind}' + (f'?rev={quote(rev, safe="")}' if rev is not None else '')
        return self.request(route)


class PaneCase(unittest.TestCase):
    def setUp(self):
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        patch_ = pytest.MonkeyPatch()
        self.addCleanup(patch_.undo)
        self._patch = patch_
        self.tmp = Path(self._folder.name)
        self.pane = self.make_pane()

    def make_pane(self, name='pane', metadata=None):
        return Pane(self, self.tmp / name, self._patch, metadata=metadata)


class PinKinds(PaneCase):
    def drive(self, steps, route='/api/pins', kind='stars', payload='pins'):
        for old_body, change in steps:
            assert self.pane.request(route, 'POST', {'schemaVersion': 1, **old_body})[0] == 200
            status, written = self.pane.request(f'/api/marks/{kind}', 'POST', kind_set(change))
            assert status == 200, written
            assert written['entries'] == self.pane.request(route)[1][payload], change

    def test_stars_read_as_the_old_route_and_round_trip(self):
        stores = self.pane.stores['stars']
        stores.set(PROGRAM, attested_actor=True)
        stores.mark(PROGRAM, 'keep', attested_actor=True)
        stores.set(SESSION, attested_actor=True)
        stores.set(OTHER, attested_actor=True)
        stores.set(OTHER, False, attested_actor=True)  # a retained program entry, back whole on a re-star
        status, reply = self.pane.kind('stars')
        old = self.pane.request('/api/pins')[1]
        assert status == 200 and reply == {'schemaVersion': 1, 'kind': 'stars', 'revision': reply['revision'],
                                           'entries': old['pins']}
        assert set(reply['entries']) == {PROGRAM, WIRE_SESSION} and reply['entries'][PROGRAM]['mark'] == 'keep'
        self.drive([
            ({'key': OTHER, 'pinned': True}, {OTHER: {}}),                 # retained entry back whole
            ({'key': OTHER, 'pinned': False}, {OTHER: None}),              # retained again
            ({'key': SUBAGENT, 'pinned': True}, {SUBAGENT: {}}),           # a new session star
            ({'key': SUBAGENT, 'pinned': False}, {SUBAGENT: None}),        # session off deletes outright
            ({'key': PROGRAM, 'pinned': True}, {PROGRAM: {}}),             # repeated star keeps every field
            ({'key': PROGRAM, 'mark': None}, {PROGRAM: {'mark': None}}),
            ({'key': PROGRAM, 'mark': 'keep'}, {PROGRAM: {'mark': 'keep'}}),  # server fields ignored
            ({'key': OTHER, 'mark': 'keep'}, {OTHER: {'mark': 'keep'}}),   # retained: Keep invents no star
            ({'key': OTHER, 'pinned': True}, {OTHER: {}}),
            ({'key': OTHER, 'mark': None}, {OTHER: {'mark': None}}),
            ({'key': OTHER, 'pinned': False}, {OTHER: None}),
        ])
        assert set(self.pane.stores['stars'].all()) == {PROGRAM, WIRE_SESSION}
        retained_rows = sql_rows(self.pane.path, "SELECT set_at, cleared_at FROM mark_marks WHERE subject=? AND kind='star'",
                                 (to_canonical(OTHER),))
        assert retained_rows and retained_rows[0]['cleared_at'] is not None  # the program entry kept whole on unstar

    def test_keep_never_invents_a_star_and_a_plain_value_keeps_keep(self):
        stores = self.pane.stores['stars']
        stores.set(PROGRAM, attested_actor=True)
        stores.mark(PROGRAM, 'keep', attested_actor=True)
        reply = self.pane.request('/api/marks/stars', 'POST', kind_set({OTHER: {'mark': 'keep'}}))[1]
        assert OTHER not in reply['entries']  # not active: Keep is not a star
        reply = self.pane.request('/api/marks/stars', 'POST', kind_set({OPENCODE: {'mark': 'keep'}}))[1]
        assert WIRE_OPENCODE not in reply['entries']
        reply = self.pane.request('/api/marks/stars', 'POST', kind_set({PROGRAM: {}}))[1]
        assert reply['entries'][PROGRAM]['mark'] == 'keep'  # {} on an active star changes nothing
        reply = self.pane.request('/api/marks/stars', 'POST', kind_set({PROGRAM: {'mark': None}, OPENCODE: {}}))[1]
        assert 'mark' not in reply['entries'][PROGRAM] and WIRE_OPENCODE in reply['entries']
        assert not hasattr(stores, 'standing') and set(stores.all()) == {PROGRAM, WIRE_OPENCODE}

    def test_showcase_bookmarks_and_notes_round_trip(self):
        self.pane.stores['showcase'].set(PROGRAM)
        self.pane.stores['bookmarks'].set(PROGRAM)
        self.pane.stores['session-notes'].set_note(SESSION, 'Line one\nline two')
        cases = {
            'showcase': [({'key': SESSION, 'pinned': True}, {SESSION: {}}),
                         ({'key': PROGRAM, 'pinned': True}, {PROGRAM: {}}),
                         ({'key': SESSION, 'pinned': False}, {SESSION: None})],
            'bookmarks': [({'key': OTHER, 'pinned': True}, {OTHER: {}}),
                          ({'key': PROGRAM, 'pinned': True}, {PROGRAM: {'pinned_at': 5}}),
                          ({'key': OTHER, 'pinned': False}, {OTHER: None})],
            'session-notes': [({'key': OPENCODE, 'note': '  New\r\nnote  '}, {OPENCODE: {'note': '  New\r\nnote  '}}),
                              ({'key': SESSION, 'note': 'Line one\nline two'}, {SESSION: {'note': 'Line one\nline two', 'pinned_at': 1}}),
                              ({'key': OPENCODE, 'note': ''}, {OPENCODE: None})],
        }
        for kind, steps in cases.items():
            with self.subTest(kind=kind):
                route, payload = OLD[kind]
                status, reply = self.pane.kind(kind)
                assert status == 200 and reply['entries'] == self.pane.request(route)[1][payload]
                self.drive(steps, route=route, kind=kind, payload=payload)

    def test_a_note_set_to_empty_removes_it_and_an_edit_keeps_the_first_time(self):
        reply = self.pane.request('/api/marks/session-notes', 'POST', kind_set({SESSION: {'note': 'a'}}))[1]
        first = reply['entries'][WIRE_SESSION]['pinned_at']
        reply = self.pane.request('/api/marks/session-notes', 'POST', kind_set({SESSION: {'note': 'b'}}))[1]
        noted = reply['entries'][WIRE_SESSION].pop('noted')  # when the text last changed: stamped by the store, additive
        assert reply['entries'][WIRE_SESSION] == {'pinned_at': first, 'note': 'b'} and noted > first
        reply = self.pane.request('/api/marks/session-notes', 'POST', kind_set({SESSION: {'note': '   '}}))[1]
        assert reply['entries'] == {}

    def test_session_notes_accepts_emitted_wire_key_and_set_note_returns_entry(self):
        status, reply = self.pane.request('/api/marks/session-notes', 'POST', kind_set({SESSION: {'note': 'first'}}))
        assert status == 200 and WIRE_SESSION in reply['entries']
        emitted_key = next(iter(reply['entries']))
        status2, reply2 = self.pane.request('/api/marks/session-notes', 'POST', kind_set({emitted_key: {'note': 'second'}}))
        assert status2 == 200 and reply2['entries'][WIRE_SESSION]['note'] == 'second', reply2
        returned = self.pane.stores['session-notes'].set_note(SESSION, 'third')
        assert returned is not None and returned['note'] == 'third'

    def test_keys_values_and_bodies_are_checked_before_anything_is_written(self):
        stores = self.pane.stores
        stores['stars'].set(PROGRAM, attested_actor=True)
        before = {kind: store.all() for kind, store in stores.items() if kind != 'view-roots'}
        bad = {
            'stars': [{'program:abc': {}}, {'item:' + SESSION[8:] + '@msg': {}}, {'view:node:ap:ABC': {}}, {PROGRAM: 1},
                      {PROGRAM: {'mark': 'other'}}, {'session:claude:cc-nope': {}}, {OPENCODE: {}, 'program:x': None}],
            'showcase': [{'view:node:ap:ABC': {}}, {PROGRAM: []}, {'program:abc': {}}],
            'bookmarks': [{SESSION: {}}, {'program:abc': {}}, {PROGRAM: 'yes'}],
            'session-notes': [{PROGRAM: {'note': 'x'}}, {SESSION: {}}, {SESSION: {'note': 1}}, {SESSION: {'note': 'x' * 16001}}],
        }
        for kind, sets in bad.items():
            for change in sets:
                status, reply = self.pane.request(f'/api/marks/{kind}', 'POST', kind_set(change))
                assert (status, reply['status']) == (400, 'schema'), (kind, change, reply)
            for body in ({'schemaVersion': 1, 'set': {}}, {'schemaVersion': 2, 'set': {PROGRAM: {}}}, {'set': {PROGRAM: {}}},
                         {'schemaVersion': 1, 'set': {PROGRAM: {}}, 'key': PROGRAM}, {'schemaVersion': 1, 'key': PROGRAM, 'pinned': True},
                         {'schemaVersion': 1, 'set': {f'program:A{n:05d}': {} for n in range(101)}}):
                status, reply = self.pane.request(f'/api/marks/{kind}', 'POST', body)
                assert (status, reply['status']) == (400, 'schema'), (kind, body)
            assert self.pane.request(f'/api/marks/{kind}?x=1')[0] == 400
            assert stores[kind].all() == before[kind], kind  # nothing was written

    def test_rev_answers_unchanged_until_any_writer_changes_the_store(self):
        self.pane.stores['stars'].set(PROGRAM, attested_actor=True)
        first = self.pane.kind('stars')[1]
        assert self.pane.kind('stars', first['revision']) == (200, {'schemaVersion': 1, 'kind': 'stars',
                                                                    'revision': first['revision'], 'unchanged': True})
        # Another SessionPins writer mutating the same store moves the revision; the next read sees it.
        SessionPins(clock=Clock(1800000000)).set(OPENCODE, attested_actor=True)
        status, reply = self.pane.kind('stars', first['revision'])
        assert status == 200 and WIRE_OPENCODE in reply['entries'] and reply['revision'] != first['revision']
        absent = self.pane.kind('bookmarks')[1]
        assert absent == {'schemaVersion': 1, 'kind': 'bookmarks', 'revision': '0', 'entries': {}}

    def test_the_server_registry_wraps_the_very_stores_the_old_routes_use(self):
        registry = server._marks
        assert isinstance(registry.kind('stars').store, SessionPins)
        assert registry.kind('showcase').store is server._showcase
        assert registry.kind('bookmarks').store is server._bookmarks
        assert registry.kind('session-notes').store is server._session_notes
        assert registry.kind('view-roots').store is server._view_roots
        assert registry.kind('view-roots').metadata is not None
        assert set(marks.KINDS) == {'round-reads', 'view-saved', 'model-choices', 'item-tags', 'stars', 'showcase',
                                    'bookmarks', 'session-notes', 'view-roots', 'item-favorites'}


class PromisedBatches(PaneCase):
    """U16: one POST set over a PinsKind store is one promised batch — every key validated first,
    one MarkStore transaction, an operation receipt with per-key prior and result values."""

    def batch_set(self, changes, operationId='op-1', kind='stars'):
        body = {'schemaVersion': 1, 'set': changes}
        if operationId is not None:
            body['operationId'] = operationId
        return self.pane.request(f'/api/marks/{kind}', 'POST', body)

    def seed_batch(self):
        stores = self.pane.stores['stars']
        stores.set('program:BATCH1', attested_actor=True)
        stores.mark('program:BATCH1', 'keep', attested_actor=True)
        stores.set(SESSION, attested_actor=True)
        stores.set('program:GONE01', attested_actor=True)
        stores.set('program:GONE01', False, attested_actor=True)

    def _retained_row(self, key):
        rows = sql_rows(self.pane.path, "SELECT set_at, cleared_at, meta_json FROM mark_marks WHERE subject=? AND kind='star'",
                        (to_canonical(key),))
        assert rows and rows[0]['cleared_at'] is not None
        return rows[0]

    def test_a_multi_key_set_publishes_one_receipt_and_the_committed_entries(self):
        self.seed_batch()
        prior = self.pane.stores['stars'].get('program:BATCH1')
        status, reply = self.batch_set({'program:BATCH2': {}, 'program:GONE01': {}, 'program:BATCH1': None})
        assert status == 200, reply
        receipt = reply['operation']
        assert (receipt['id'], receipt['kind'], receipt['entity'], receipt['status']) == ('op-1', 'stars', None, 'confirmed')
        assert 'error' not in receipt and list(receipt['keys']) == ['program:BATCH2', 'program:GONE01', 'program:BATCH1']
        fresh = reply['entries']['program:BATCH2']['pinned_at']
        assert receipt['keys']['program:BATCH2'] == {'prior': None, 'result': {'pinned_at': fresh}, 'status': 'confirmed'}
        assert receipt['keys']['program:GONE01']['prior'] is None
        assert receipt['keys']['program:GONE01']['result'] == {'pinned_at': self.pane.stores['stars'].get('program:GONE01')['pinned_at']}
        assert receipt['keys']['program:BATCH1']['prior'] == prior
        assert receipt['keys']['program:BATCH1']['result'] is None
        # The reply's entries and revision are the batch's own committed witness.
        assert reply['entries'] == self.pane.stores['stars'].all()
        retained = self._retained_row('program:BATCH1')
        assert retained['set_at'] is not None and json.loads(retained['meta_json']).get('retained_keep') is True

    def test_a_receipt_without_a_client_id_gets_a_server_id_and_per_key_kinds_stay_exact(self):
        self.seed_batch()
        status, reply = self.batch_set({'program:BATCH2': {}}, operationId=None)
        assert status == 200 and isinstance(reply['operation']['id'], str) and reply['operation']['id']
        for bad in ('', 7, 'x' * 4097):
            assert self.batch_set({'program:BATCH2': {}}, operationId=bad)[1]['status'] == 'schema'
        # U04's note path and U03's view-roots keep their exact body grammar: no operationId.
        for kind, changes in (('session-notes', {SESSION: {'note': 'x'}}), ('view-roots', {'view:vw_0123456789abcdef': {'note': 'x'}})):
            status, reply = self.pane.request(f'/api/marks/{kind}', 'POST', {'schemaVersion': 1, 'operationId': 'op-1', 'set': changes})
            assert (status, reply['status']) == (400, 'schema'), (kind, reply)

    def test_showcase_and_bookmarks_sets_answer_the_same_receipt(self):
        for kind, key in (('showcase', SESSION), ('bookmarks', OTHER)):
            with self.subTest(kind=kind):
                status, reply = self.batch_set({key: {}}, kind=kind)
                assert status == 200, reply
                assert reply['operation']['status'] == 'confirmed'
                assert reply['operation']['keys'][key] == {'prior': None, 'result': reply['entries'][to_wire(to_canonical(key))], 'status': 'confirmed'}

    def test_a_later_key_validation_failure_refuses_the_whole_batch(self):
        self.seed_batch()
        before = self.pane.stores['stars'].all()
        status, reply = self.batch_set({'program:BATCH2': {}, 'program:oops': {}})
        assert (status, reply['status']) == (400, 'schema')
        assert self.pane.stores['stars'].all() == before

    def test_a_resent_operation_reconciles_against_what_committed(self):
        self.seed_batch()
        body = {'schemaVersion': 1, 'operationId': 'op-9', 'set': {'program:BATCH2': {}, 'program:BATCH1': None}}
        first = self.pane.request('/api/marks/stars', 'POST', body)[1]
        again = self.pane.request('/api/marks/stars', 'POST', body)[1]  # the first reply was lost
        assert again['operation']['id'] == 'op-9' and again['operation']['status'] == 'confirmed'
        assert again['operation']['keys']['program:BATCH1']['prior'] is None  # already unstarred
        assert again['operation']['keys']['program:BATCH2']['prior'] == first['operation']['keys']['program:BATCH2']['result']
        # The resent receipt still carries the whole retained entry as evidence for an exact Undo.
        assert self._retained_row('program:BATCH1')['set_at'] is not None

    def test_a_restarted_server_reads_exactly_what_the_receipt_confirmed(self):
        self.seed_batch()
        status, reply = self.batch_set({'program:BATCH2': {}, 'program:BATCH1': None})
        assert status == 200
        fresh = SessionPins()  # what a restarted pane server would construct
        assert fresh.all() == reply['entries']
        assert self._retained_row('program:BATCH1')['set_at'] is not None

    def test_a_no_effect_set_on_a_healthy_store_answers_the_same_revision(self):
        self.seed_batch()
        before = self.pane.kind('stars')[1]
        status, reply = self.batch_set({'program:CCCCCC': None})
        assert status == 200, reply
        assert reply['operation']['status'] == 'confirmed'
        assert reply['entries'] == before['entries']
        assert reply['revision'] == before['revision']  # a no-effect set moves nothing

    def test_a_no_effect_set_on_an_absent_store_answers_confirmed_empty(self):
        status, reply = self.batch_set({'program:CCCCCC': None})
        assert status == 200, reply
        assert reply['entries'] == {} and reply['operation']['status'] == 'confirmed'
        # U7-P13 Room.mark_revisions never synthesizes '0' when no rev:stars row was written yet.
        assert reply['revision'] is None
        assert self.pane.stores['stars'].all() == {}


class RecentRoots(PaneCase):
    def envelope_of(self, old):
        """The old route's list as the kind's envelope (entries keyed view:<root key>, in its order)."""
        return {'entries': {'view:' + c['key']: {k: v for k, v in c.items() if k != 'key'} for c in old['roots']},
                'limit': old['limit'], 'limits': old['limits'], 'notedMax': old['notedMax']}

    def op(self, args):
        return self.pane.request('/api/marks/view-roots', 'POST', args)

    def visit(self, key='node:ap:ROOTA1', handle='[ap:ROOTA1]', **extra):
        _status, reply = self.op(op('visit', key=key, root=root(handle), device='phone', **extra))
        return reply['opened']['key']

    def test_the_history_ops_answer_the_envelope(self):
        first = self.visit()
        status, reply = self.op(op('visit', key='node:ap:ROOTB2', root=root('[ap:ROOTB2]'), device='desktop'))
        assert status == 200 and {k: reply[k] for k in ('entries', 'limit', 'limits', 'notedMax')} == self.envelope_of(
            self.pane.request('/api/view/roots')[1])
        second = reply['opened']['key']
        opened = self.op(op('open', key=first, device='desktop'))[1]['opened']
        assert opened['key'] == first and opened['device'] == 'desktop'
        status, reply = self.op(op('note', key=second, note='Why it matters\n**bold**'))
        assert status == 200 and reply['entries']['view:' + second]['note'] == 'Why it matters\n**bold**'
        assert self.op(op('limit', limit=10))[1]['limit'] == 10
        assert self.op(op('remove', key=first))[0] == 200
        missing = self.op(op('open', key='vw_0000000000000000'))
        assert missing[0] == 404 and missing[1]['status'] == 'missing'
        reply = self.op(op('note', key='vw_0000000000000000', note='x'))
        assert reply[0] == 404 and reply[1]['status'] == 'missing'
        assert self.op(op('fly', key=second))[1]['status'] == 'schema'

    def test_the_list_reads_as_the_old_route_in_its_order_and_a_key_opens_one_root(self):
        keys = [self.visit(key=f'node:ap:ROOTA{i}', handle=f'[ap:ROOTA{i}]') for i in range(3)]
        status, reply = self.pane.kind('view-roots')
        old = self.pane.request('/api/view/roots')[1]
        assert status == 200 and {k: reply[k] for k in ('entries', 'limit', 'limits', 'notedMax')} == self.envelope_of(old)
        assert list(reply['entries']) == ['view:' + key for key in reversed(keys)]
        status, one = self.pane.request('/api/marks/view-roots?key=' + quote(keys[0], safe=''))
        assert status == 200 and one['opened']['key'] == keys[0]
        assert list(one['entries']) == list(reply['entries'])  # nothing was visited or reordered
        assert self.pane.request('/api/marks/view-roots?key=vw_0000000000000000')[0] == 404
        assert self.pane.request('/api/marks/view-roots?key=nope')[0] == 400
        assert self.pane.kind('view-roots', reply['revision'])[1]['unchanged'] is True

    def test_set_notes_or_removes_a_root(self):
        first = self.visit()
        second = self.visit(key='node:ap:ROOTB2', handle='[ap:ROOTB2]')
        self.op(op('note', key=first, note='kept'))
        self.op(op('remove', key=second))
        written = self.op(kind_set({'view:' + first: {'note': 'kept', 'count': 99}, 'view:' + second: None}))[1]
        assert list(written['entries']) == ['view:' + first] and written['entries']['view:' + first]['note'] == 'kept'
        for change in ({'view:nope': None}, {'program:ABC123': None}, {'view:' + first: {'note': 'x' * 16001}},
                       {'view:' + first: {}}, {'view:' + first: 'x'}):
            assert self.op(kind_set(change))[0] == 400, change
        assert self.op(kind_set({'view:vw_0000000000000000': {'note': 'x'}}))[0] == 404

    def test_root_note_4001_and_16000_exact_through_both_aliases_and_set(self):
        key = self.visit()
        vkey = 'view:' + key
        for length in (4001, 16000):
            text = 'first ' + '界' * (length - 11) + ' last'
            reply = self.op(op('note', key=key, note=text))[1]
            assert reply['entries'][vkey]['note'] == text
            assert self.pane.request('/api/view/roots?key=' + quote(key))[1]['opened']['note'] == text
            changed = text.replace('first', 'FIRST', 1)
            assert self.pane.request('/api/view/roots', 'POST', op('note', key=key, note=changed))[0] == 200
            status, reply = self.op(kind_set({vkey: {'note': changed}}))
            assert status == 200 and reply['entries'][vkey]['note'] == changed
        assert self.op(kind_set({vkey: {'note': 'x' * 16001}}))[0] == 400

    def test_describe_goes_through_the_kind_with_the_servers_reader(self):
        asked = []

        def metadata():
            def read(kind, handle):
                asked.append((kind, handle))
                return 'Root name', 'First line\nsecond'
            return read
        pane = self.make_pane('describe', metadata=metadata)
        pane.request('/api/marks/view-roots', 'POST', op('visit', key='node:ap:ROOTA1', root=root('[ap:ROOTA1]')))
        key = list(pane.request('/api/marks/view-roots')[1]['entries'])[0][len('view:'):]
        status, reply = pane.request('/api/marks/view-roots', 'POST', op('describe', keys=[key]))
        assert status == 200 and asked == [('node', '[ap:ROOTA1]')]
        assert reply['entries']['view:' + key]['rootTitle'] == 'Root name'
        assert self.pane.request('/api/marks/view-roots', 'POST', op('describe', keys=[key]))[0] == 400


if __name__ == '__main__':
    unittest.main()
