"""The marks layer's `model-choices` kind: Dan's shared pinned and recently used OpenCode models in one Library
document, with a scratch Library and WSL lock home only."""
import scratch_settings  # Must precede every project import.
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
import marks
import server
from mark_document import MarkDocument
from oc_history_settings import load

KEY = 'model:opencode/gpt-5.1-codex'
OTHER = 'model:openrouter/anthropic/claude-3.5-sonnet'
PINNED = 'model:z-ai/glm-5.3-flash'
ROUTE = '/api/marks/model-choices'


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class ScratchCase(unittest.TestCase):
    """An isolated Library/lock home (scratch_settings) and a clocked model-choices kind."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        self.tmp = tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({name: str(tmp / value) for name, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.settings = load()
        self.clock = Clock()
        self.store = MarkDocument('model-choices', 'model_choices', clock=self.clock)
        self.kind = marks.ModelChoicesKind(self.store)

    def write(self, changes, store=None, kind=None):
        return (store or self.store).write(changes, (kind or self.kind).check)

    def entries(self, kind=None):
        return (kind or self.kind).read(None, None)['entries']


class Declaration(ScratchCase):
    def test_the_kind_its_paths_and_the_loader_entry(self):
        assert marks.KINDS['model-choices'] is marks.ModelChoicesKind
        assert (self.kind.name, self.kind.mark, self.kind.forms) == ('model-choices', 'model_choices',
                                                                     frozenset({'model'}))
        assert self.store.path == Path(self.settings.app_marks_dir) / 'model-choices.json'
        assert self.store.lock_path == Path(self.settings.lock_dir) / 'model-choices.json.lock'
        assert self.store.path.is_relative_to(self.tmp)  # a scratch Library: the production store is never touched
        written = self.write({KEY: {'pinned': True}})
        assert written == {'schemaVersion': 1, 'kind': 'model-choices', 'revision': written['revision'],
                           'entries': {KEY: {'pinned': True}}}
        assert json.loads(self.store.path.read_text()) == {'schemaVersion': 1, 'kind': 'model-choices',
                                                           'entries': {KEY: {'pinned': True}}}
        assert [p.name for p in Path(self.settings.lock_dir).rglob('*') if p.is_file()] == ['model-choices.json.lock']
        assert not list(Path(self.settings.library_dir).rglob('*.lock'))

    def test_an_independent_instance_reads_the_same_document(self):
        self.write({KEY: {'pinned': True}})
        self.clock.now = 2000.0
        self.write({KEY: {'used': True}})
        fresh = marks.ModelChoicesKind()  # what a restarted server makes: the loader's paths, the real clock
        assert fresh.read(None, None)['entries'] == {KEY: {'pinned': True, 'usedAt': 2000.0}}


class Merge(ScratchCase):
    def test_a_pin_and_a_use_from_two_devices_keep_each_others_fields(self):
        device = marks.ModelChoicesKind(MarkDocument('model-choices', 'model_choices', clock=self.clock))
        assert self.write({KEY: {'pinned': True}})['entries'] == {KEY: {'pinned': True}}
        self.clock.now = 2000.0
        assert self.write({KEY: {'used': True, 'variant': 'high'}}, device.store, device)['entries'] == {
            KEY: {'pinned': True, 'usedAt': 2000.0, 'variant': 'high'}}  # its fresh read saw the pin
        self.clock.now = 3000.0
        assert self.write({KEY: {'pinned': False}})['entries'] == {
            KEY: {'pinned': False, 'usedAt': 2000.0, 'variant': 'high'}}  # unpin preserves the use
        self.clock.now = 4000.0
        assert self.write({KEY: {'pinned': True}}, device.store, device)['entries'] == {
            KEY: {'pinned': True, 'usedAt': 2000.0, 'variant': 'high'}}  # the return pin preserves both

    def test_each_use_stamps_the_server_time_including_a_repeat(self):
        self.write({KEY: {'pinned': True}})
        for now, variant in ((2000.0, 'high'), (3000.0, 'max'), (4000.0, 'high')):
            self.clock.now = now
            assert self.write({KEY: {'used': True, 'variant': variant}})['entries'][KEY] == {
                'pinned': True, 'usedAt': now, 'variant': variant}
        assert self.entries()[KEY]['usedAt'] == 4000.0

    def test_a_default_use_clears_an_old_variant_and_keeps_the_pin(self):
        self.write({KEY: {'pinned': True}})
        self.clock.now = 2000.0
        self.write({KEY: {'used': True, 'variant': 'high'}})
        self.clock.now = 3000.0
        assert self.write({KEY: {'used': True}})['entries'][KEY] == {'pinned': True, 'usedAt': 3000.0}
        self.clock.now = 4000.0
        assert self.write({KEY: {'pinned': False}})['entries'][KEY] == {'pinned': False, 'usedAt': 3000.0}

    def test_a_pin_never_invents_a_use_and_never_touches_used_at_or_variant(self):
        self.clock.now = 500.0
        assert self.write({KEY: {'used': True, 'variant': 'high'}})['entries'][KEY] == {
            'pinned': False, 'usedAt': 500.0, 'variant': 'high'}
        self.clock.now = 900.0
        assert self.write({KEY: {'pinned': True}})['entries'][KEY] == {
            'pinned': True, 'usedAt': 500.0, 'variant': 'high'}

    def test_null_removes_and_repin_starts_fresh(self):
        self.write({KEY: {'used': True, 'variant': 'high'}})
        assert self.write({KEY: None})['entries'] == {}
        self.clock.now = 5000.0
        assert self.write({KEY: {'pinned': True}})['entries'][KEY] == {'pinned': True}


class Lifetime(ScratchCase):
    def test_nothing_expires_even_after_a_very_old_use(self):
        self.clock.now = 1.0
        self.write({KEY: {'used': True}})
        self.clock.now = 10 ** 12
        self.write({OTHER: {'pinned': True}})
        entries = marks.ModelChoicesKind().read(None, None)['entries']
        assert entries == {KEY: {'pinned': False, 'usedAt': 1.0}, OTHER: {'pinned': True}}

    def test_more_pins_than_one_batch_all_stay(self):
        keys = [f'model:opencode/gpt-5.{n}' for n in range(121)]
        for start in range(0, len(keys), 100):
            batch = {key: {'pinned': True} for key in keys[start:start + 100]}
            assert len(self.write(batch)['entries']) == min(start + 100, len(keys))
        assert set(marks.ModelChoicesKind().read(None, None)['entries']) == set(keys)


class ReadAdmission(ScratchCase):
    def test_a_read_keeps_only_canonical_values(self):
        good = {KEY: {'pinned': True},
                OTHER: {'pinned': False, 'usedAt': 0.0, 'variant': 'high'},
                PINNED: {'pinned': True, 'usedAt': 5}}
        bad = {
            'model:opencode/int-pin': {'pinned': 1},
            'model:opencode/no-pin': {'usedAt': 5},
            'model:opencode/negative': {'pinned': True, 'usedAt': -1},
            'model:opencode/text-time': {'pinned': True, 'usedAt': 'x'},
            'model:opencode/bool-time': {'pinned': True, 'usedAt': True},
            'model:opencode/infinite': {'pinned': True, 'usedAt': float('inf')},
            'model:opencode/nan': {'pinned': True, 'usedAt': float('nan')},
            'model:opencode/empty-variant': {'pinned': True, 'usedAt': 1, 'variant': ''},
            'model:opencode/number-variant': {'pinned': True, 'usedAt': 1, 'variant': 7},
            'model:opencode/extra': {'pinned': True, 'usedAt': 1, 'extra': 1},
            'model:opencode': {'pinned': True},
            'model:/no-provider': {'pinned': True},
            'model:open code/model': {'pinned': True},
            'model:opencode/model name': {'pinned': True},
            'program:K8FSEV': {'pinned': True},
        }
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(json.dumps({'schemaVersion': 1, 'kind': 'model-choices',
                                               'entries': {**good, **bad}}))
        assert self.kind.read(None, None)['entries'] == good


class Commands(ScratchCase):
    def test_malformed_commands_are_refused_before_any_publication(self):
        self.write({KEY: {'pinned': True}})
        before = self.store.path.read_bytes()
        for value in ({}, {'pinned': 1}, {'pinned': 0}, {'pinned': 'true'}, {'pinned': None},
                      {'used': False}, {'used': 1}, {'used': 'true'}, {'variant': 'high'},
                      {'pinned': True, 'variant': 'high'}, {'used': True, 'variant': ''},
                      {'used': True, 'variant': 7},
                      {'pinned': True, 'used': True, 'extra': 1}, [], 'pinned', {'pinned'}):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.write({KEY: value})
                assert self.store.path.read_bytes() == before
        with self.assertRaises(ValueError):  # one bad value refuses the whole batch, valid keys included
            self.write({KEY: {'used': True}, OTHER: {'pinned': 'yes'}})
        assert self.store.path.read_bytes() == before

    def test_valid_commands_accept_the_three_partial_forms(self):
        assert self.write({KEY: {'pinned': True}})['entries'][KEY] == {'pinned': True}
        self.clock.now = 2000.0
        assert self.write({KEY: {'used': True}})['entries'][KEY] == {'pinned': True, 'usedAt': 2000.0}
        self.clock.now = 3000.0
        assert self.write({KEY: {'pinned': False, 'used': True, 'variant': 'max'}})['entries'][KEY] == {
            'pinned': False, 'usedAt': 3000.0, 'variant': 'max'}
        assert self.write({KEY: {'used': True, 'variant': 'x' * 257}})['entries'][KEY]['variant'] == 'x' * 257


class Grammar(unittest.TestCase):
    def test_valid_model_keys(self):
        for key in ('model:opencode/gpt-5.1-codex', 'model:openrouter/anthropic/claude-3.5-sonnet',
                    'model:z-ai/glm-5.3-flash', 'model:command-code/goat', 'model:foo/bar:baz.v2-x_y',
                    'model:opencode/some:thing/with/slashes'):
            assert marks.entity(key) == 'model', key
        assert marks.entity('program:K8FSEV') == 'program'
        assert marks.entity('view:node:ap:ROOT01') == 'view'

    def test_invalid_model_keys(self):
        for key in ('model:opencode', 'model:/gpt', 'model:opencode/', 'model:open code/gpt',
                    'model:opencode/gpt code', 'model:opencode/gpt\n', 'model:open\tcode/gpt',
                    'model:opencode/gpt\x7f', 'model:opencode/gpt\x00', 'Model:opencode/gpt',
                    'model:opencode/gpt ', ' model:opencode/gpt', 'model:' + 'p' * 600 + '/m'):
            with self.assertRaises(ValueError):
                marks.entity(key)

    def test_form_routing_and_body_schema(self):
        kind = marks.ModelChoicesKind(MarkDocument('model-choices', 'model_choices'))
        assert kind.shard_of(marks.Query({})) is None
        assert kind.shard_of(marks.Query({'rev': '1'})) is None
        with self.assertRaises(marks.MarkError):
            kind.shard_of(marks.Query({'of': KEY}))
        assert kind.shard_of({'schemaVersion': 1, 'set': {KEY: {'pinned': True}}}) is None
        for bad in ({'schemaVersion': 2, 'set': {KEY: {'pinned': True}}},
                    {'schemaVersion': True, 'set': {KEY: {'pinned': True}}},
                    {'schemaVersion': 1, 'set': {}},
                    {'schemaVersion': 1, 'set': {'program:K8FSEV': {'pinned': True}}},
                    {'schemaVersion': 1, 'set': {'model:opencode': {'pinned': True}}},
                    {'schemaVersion': 1, 'set': {KEY: {'pinned': True}}, 'of': KEY}):
            with self.assertRaises(marks.MarkError) as caught:
                kind.shard_of(bad)
            assert caught.exception.code == 400
        with self.assertRaises(marks.MarkError):
            kind.shard_of({'schemaVersion': 1,
                           'set': {f'model:opencode/m{n}': {'pinned': True} for n in range(101)}})


class RegistryExposure(unittest.TestCase):
    def test_the_registry_makes_the_kind_from_the_loader(self):
        registry = marks.Registry()
        kind = registry.kind('model-choices')
        assert kind is registry.kind('model-choices') and isinstance(kind, marks.ModelChoicesKind)
        assert kind.store.path == Path(load().mark_path('model_choices'))
        assert kind.store.lock_path == Path(load().mark_lock('model_choices'))


class Route(ScratchCase):
    def setUp(self):
        super().setUp()
        self.httpd = httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.marks = marks.Registry()  # the server's own registry: model-choices is made on its first request
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
        self.addCleanup(stop)

    def request(self, route=ROUTE, method='GET', data=None):
        payload = json.dumps(data).encode() if data is not None else None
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

    def test_the_route_serves_the_kind_its_schema_and_persistence(self):
        assert self.request() == (200, {'schemaVersion': 1, 'kind': 'model-choices', 'revision': '0', 'entries': {}})
        status, written = self.request(method='POST', data={'schemaVersion': 1, 'set': {KEY: {'pinned': True}}})
        assert status == 200 and written['entries'] == {KEY: {'pinned': True}}
        assert self.request(ROUTE + '?rev=' + written['revision'])[1]['unchanged'] is True
        status, used = self.request(method='POST',
                                    data={'schemaVersion': 1, 'set': {KEY: {'used': True, 'variant': 'high'}}})
        assert status == 200
        entry = used['entries'][KEY]
        assert entry['pinned'] is True and entry['variant'] == 'high' and entry['usedAt'] > 0
        assert self.request()[1]['entries'] == used['entries']
        assert json.loads(Path(self.settings.mark_path('model_choices')).read_text())['kind'] == 'model-choices'
        assert marks.ModelChoicesKind().read(None, None)['entries'] == used['entries']
        for data in ({'schemaVersion': 1, 'set': {KEY: {'pinned': 1}}},
                     {'schemaVersion': 1, 'set': {KEY: {'used': False}}},
                     {'schemaVersion': 1, 'set': {'program:K8FSEV': {'pinned': True}}},
                     {'schemaVersion': 2, 'set': {KEY: {'pinned': True}}},
                     {'schemaVersion': 1, 'set': {}}):
            status, reply = self.request(method='POST', data=data)
            assert (status, reply['status']) == (400, 'schema'), data
        assert marks.ModelChoicesKind().read(None, None)['entries'] == used['entries']
        assert self.request('/api/marks/nope')[0] == 404


if __name__ == '__main__':
    unittest.main()
