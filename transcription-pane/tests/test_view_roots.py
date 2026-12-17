"""View's recent roots on the migrated engine store: the ViewRoots rules and GET/POST /api/view/roots.

A root is one ``mark_views`` row with an opaque ``vw_…`` id, its note is ``mark_notes('view_recent')`` and the
list limit is ``mark_meta['view_roots_limit']``. Every test seeds a private, migrated ``engine.sqlite3``
through ``_mark_store_fixture``; there is no Library document, inner-history trail or lock file.
"""
import sys
import pathlib
import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _mark_store_fixture import scenario, seed_rows, sql_rows  # noqa: E402  (also sets the pane and scripts paths)

import server  # noqa: E402
import marks  # noqa: E402
from view_roots import LIMITS, NOTED_MAX, Missing, ViewRoots, _target  # noqa: E402


def node(handle, name=None, **extra):
    return {'id': 1, 'root': True, 'kind': 'node', 'handle': handle, 'how': 'node', 'name': name, 'from': 'outside', **extra}


def change(op, **fields):
    return {'schemaVersion': 1, 'op': op, **fields}


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = pathlib.Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        self.tmp = pathlib.Path(self._folder.name)
        patch_ = pytest.MonkeyPatch()
        self.addCleanup(patch_.undo)
        self.path, self.settings = scenario(self.tmp, patch_)
        self.now = 1000.0
        self.store = ViewRoots(clock=lambda: self.now)

    def visit(self, handle, **extra):
        """Visit one node root and answer (its opaque key, the reply)."""
        self.now += 1  # a distinct last_opened_at, so 'most recently used' has a real order
        reply = self.store.apply(change('visit', key='node:ap:' + handle.strip('[]')[-6:], root=node(handle, **extra),
                                        device='phone'))
        return reply['opened']['key'], reply


class StoreTests(StoreCase):
    def test_missing_store_is_an_empty_list_with_the_default_limit(self):
        reply = self.store.read()
        self.assertEqual(reply['roots'], [])
        self.assertEqual((reply['limit'], reply['limits'], reply['notedMax']), (30, list(LIMITS), NOTED_MAX))
        self.assertEqual(sql_rows(self.path, 'SELECT * FROM mark_views'), [])

    def test_visit_creates_a_card_and_a_second_visit_keeps_the_same_opaque_id(self):
        key, reply = self.visit('[ap:ROOT01]', name='Root one')
        self.assertEqual([card['key'] for card in reply['roots']], [key])
        self.assertEqual(key, reply['opened']['key'])
        self.assertTrue(key.startswith('vw_'))
        self.assertEqual((reply['opened']['root_kind'], reply['opened']['root_ref']), ('node', '[ap:ROOT01]'))
        self.now = 2000.0
        again = self.store.apply(change('visit', key='node:ap:ROOT01', root=node('[ap:ROOT01]', name='Root one'), device='desktop'))
        self.assertEqual([card['key'] for card in again['roots']], [key])  # one root, one row
        self.assertEqual(again['opened']['device'], 'desktop')
        self.assertEqual(len(sql_rows(self.path, 'SELECT * FROM mark_views')), 1)

    def test_the_list_is_most_recently_used_first_and_an_open_counts_as_use(self):
        keys = [self.visit(f'[ap:ROOT0{i}]')[0] for i in range(3)]
        self.assertEqual([r['key'] for r in self.store.read()['roots']], [keys[2], keys[1], keys[0]])
        self.now += 1
        self.store.apply(change('open', key=keys[0]))
        self.assertEqual(self.store.read()['roots'][0]['key'], keys[0], 'opening a root keeps it near the top')
        self.now += 1
        self.store.apply(change('note', key=keys[2], note='why it mattered'))
        self.assertEqual(self.store.read()['roots'][0]['key'], keys[0], 'a note does not reorder')

    def test_open_answers_the_card_and_refuses_an_unlisted_root(self):
        key, _ = self.visit('[ap:ROOT01]')
        opened = self.store.apply(change('open', key=key, device='phone'))['opened']
        self.assertEqual((opened['key'], opened['root_ref']), (key, '[ap:ROOT01]'))
        with self.assertRaises(Missing):
            self.store.apply(change('open', key='vw_0000000000000000'))
        with self.assertRaises(Missing):
            self.store.apply(change('note', key='vw_0000000000000000', note='x'))

    def test_read_with_a_key_answers_that_roots_card_and_changes_nothing(self):
        first, _ = self.visit('[ap:ROOT01]')
        second, _ = self.visit('[ap:ROOT02]')
        self.store.apply(change('note', key=first, note='kept words'))
        before = sql_rows(self.path, 'SELECT * FROM mark_views ORDER BY view_id')
        reply = self.store.read(first)
        self.assertEqual(reply['opened']['key'], first)
        self.assertEqual(reply['opened']['note'], 'kept words')
        self.assertEqual([r['key'] for r in reply['roots']], [second, first], 'no visit: the order stays')
        self.assertNotIn('opened', self.store.read())
        self.assertEqual(sql_rows(self.path, 'SELECT * FROM mark_views ORDER BY view_id'), before, 'a read never writes')
        with self.assertRaises(Missing):
            self.store.read('vw_0000000000000000')
        with self.assertRaises(ValueError):
            self.store.read('nope')

    def test_notes_are_trimmed_cleared_and_keep_a_root_past_the_limit(self):
        self.store.apply(change('limit', limit=10))
        noted, _ = self.visit('[ap:NOTED1]')
        self.store.apply(change('note', key=noted, note='  the grouped screenshots  '))
        plain, _ = self.visit('[ap:PLAIN1]')
        for i in range(12):
            self.visit(f'[ap:LATER{i:01X}]')
        keys = [r['key'] for r in self.store.read()['roots']]
        self.assertEqual(len(keys), 11, 'ten most recent, plus the older root with a note')
        self.assertIn(noted, keys)
        self.assertNotIn(plain, keys)
        self.assertEqual(next(r for r in self.store.read()['roots'] if r['key'] == noted)['note'], 'the grouped screenshots')
        self.store.apply(change('note', key=noted, note='   '))
        # The cleared note row remains, so the older root stays listed and reads an empty note (row-based retention).
        self.assertEqual(next(r for r in self.store.read()['roots'] if r['key'] == noted)['note'], '')
        versions = {v['text'] for v in self.store.note_versions(noted)['versions']}
        self.assertTrue({'the grouped screenshots', ''} <= versions)

    def test_root_note_4001_and_16000_exact(self):
        key, _ = self.visit('[ap:NOTED1]')
        for length in (4001, 16000):
            with self.subTest(length=length):
                text = 'First words\n' + '界' * (length - 23) + '\nLast words'
                self.assertEqual(len(text), length)
                reply = self.store.apply(change('note', key=key, note=text))
                self.assertEqual(reply['roots'][0]['note'], text)
                fresh = ViewRoots()
                self.assertEqual(fresh.read(key)['opened']['note'], text)
                self.assertEqual(sql_rows(self.path, 'SELECT text FROM mark_notes WHERE subject_kind=? AND subject_id=?',
                                          ('view_recent', key))[0]['text'], text)
        with self.assertRaises(ValueError):
            self.store.apply(change('note', key=key, note='x' * 16001))
        self.assertEqual(self.store.read(key)['opened']['note'], text)

    def test_remove_and_limit(self):
        keys = [self.visit(f'[ap:ROOT0{i}]')[0] for i in range(3)]
        self.store.apply(change('remove', key=keys[1]))
        self.store.apply(change('remove', key=keys[1]))  # idempotent
        self.assertEqual([r['key'] for r in self.store.read()['roots']], [keys[2], keys[0]])
        self.assertEqual(self.store.apply(change('limit', limit=50))['limit'], 50)
        self.assertEqual(ViewRoots().read()['limit'], 50, 'the limit is stored in the one store')

    def test_picks_keep_their_render_spec(self):
        pick = {'id': 1, 'root': True, 'kind': 'pick', 'pick': 'group',
                'selection': {'label': 'Group · opc', 'kind': 'parcel', 'value': {'group': 'grp-1'}},
                'label': 'Group · opc', 'from': 'view'}
        reply = self.store.apply(change('visit', key='pick:group:1a2b3c', root=pick))
        card = reply['roots'][0]
        self.assertEqual(card['renderSpec']['selection']['value'], {'group': 'grp-1'})
        self.assertEqual((card['root_kind'], card['root_ref']), ('group', 'grp-1'))

    def test_malformed_changes_are_refused(self):
        bad = [None, {}, change('visit', key='node:ap:ROOT01'), change('fly', key='node:ap:ROOT01'),
               {'schemaVersion': 2, 'op': 'remove', 'key': 'node:ap:ROOT01'}, change('remove', key='node:ap:ROOT01', extra=1),
               change('remove', key='node:[ap:ROOT01]'), change('remove', key='pick:dock:' + 'x' * 40),
               change('visit', key='node:ap:ROOT01', root={'handle': ''}),
               change('visit', key='node:ap:ROOT01', root=node('[ap:ROOT01]'), device='watch'),
               change('save', key='node:ap:ROOT01', entries=[node('[ap:ROOT01]')], cursor=0),
               change('note', key='node:ap:ROOT01', note='x' * 16001), change('limit', limit=25)]
        for args in bad:
            with self.subTest(args=str(args)[:80]):
                with self.assertRaises(ValueError):
                    self.store.apply(args)
        self.assertEqual(sql_rows(self.path, 'SELECT * FROM mark_views'), [], 'nothing malformed was written')

    def test_an_old_page_visit_keeps_a_stored_title(self):
        key, _ = self.visit('[ap:ROOT01]')
        self.store.apply(change('visit', key=key, root=node('[ap:ROOT01]', name='Real name'), root_title='Real name'))
        self.assertEqual(self.store.read(key)['opened']['rootTitle'], 'Real name')
        self.store.apply(change('visit', key=key, root=node('[ap:ROOT01]'), device='desktop'))
        root = self.store.read(key)['opened']
        self.assertEqual((root['rootTitle'], root['device']), ('Real name', 'desktop'))

    def test_metadata_targets_node_uuid_dock_group_estate_and_other_parcels(self):
        uuid = '3f3754e2-1111-4222-8333-444455556666'
        pick = lambda value, kind='parcel': {'selection': {'value': value, 'kind': kind}}
        for value, wanted in [
                (node('[ap:ROOT01]'), ('node', '[ap:ROOT01]')),
                (node(uuid), ('node', uuid)), (node('3f3754e2'), ('node', '3f3754e2')),
                (pick({'dock': '[ap:DOCK01]'}), ('node', '[ap:DOCK01]')),
                (pick({'group': 'grp-1234'}), ('group', 'grp-1234')),
                (pick('[ap:ESTAT1]', 'estate'), ('node', '[ap:ESTAT1]')),
                (pick('Work | Group'), ('group', 'Work | Group')),
                (pick({'ref': '[ap:ROOT01]', 'kind': 'node'}), ('node', '[ap:ROOT01]')),
                (pick({'kind': 'raw_root', 'root_uuid': uuid}), ('node', uuid)),
                (pick({'tags': ['views'], 'root': uuid}), None),
                (pick({'symbols': ['paint'], 'root': uuid}), None),
                (pick({'lens': {'kind': 'merge', 'operation': 'union'}}), None)]:
            with self.subTest(value=value):
                self.assertEqual(_target(value), wanted)

    def test_describe_backfills_only_the_answer_and_never_writes(self):
        first, _ = self.visit('[ap:ROOT01]')
        second, _ = self.visit('[ap:ROOT02]')
        self.store.apply(change('note', key=first, note='Dan wrote this'))
        before = (sql_rows(self.path, 'SELECT * FROM mark_views ORDER BY view_id'),
                  sql_rows(self.path, 'SELECT * FROM mark_notes ORDER BY id'))
        calls = []

        def metadata(kind, handle):
            calls.append((kind, handle))
            return 'Real root ' + 'x' * 2200 + ' trailing #tag', '\n↩ moved from here\n---\n## Task\n\n## Description first\nLater'

        reply = self.store.describe(change('describe', keys=[first, second]), metadata)
        by_key = {card['key']: card for card in reply['roots']}
        self.assertTrue(by_key[first]['rootTitle'].startswith('Real root '))
        self.assertTrue(by_key[first]['rootTitle'].endswith(' trailing #tag'))
        self.assertEqual((len(by_key[first]['rootTitle']), by_key[first]['rootDescription']), (2048, 'Description first'))
        self.assertEqual([card['key'] for card in reply['roots']], [second, first], 'describe never reorders')
        self.assertEqual((sql_rows(self.path, 'SELECT * FROM mark_views ORDER BY view_id'),
                          sql_rows(self.path, 'SELECT * FROM mark_notes ORDER BY id')), before)
        self.store.describe(change('describe', keys=[first, second]), metadata)
        self.assertEqual(len(calls), 4, 'describe is read-only: an unstored title is read again')

    def test_describe_skips_missing_failures_and_generic_specs_without_erasing_old_names(self):
        named, _ = self.visit('[ap:ROOT01]')
        self.store.apply(change('visit', key=named, root=node('[ap:ROOT01]'), root_title='Known name'))
        other, _ = self.visit('[ap:ROOT02]')

        def metadata(kind, handle):
            if handle == '[ap:ROOT01]':
                raise RuntimeError('daemon unavailable')
            return 'Second root', ''

        reply = self.store.describe(change('describe', keys=[named, other, 'vw_0000000000000000']), metadata)
        by_key = {card['key']: card for card in reply['roots']}
        self.assertEqual(by_key[named]['rootTitle'], 'Known name')
        self.assertEqual(by_key[other]['rootDescription'], '')
        self.assertEqual(by_key[other]['rootTitle'], 'Second root')

    def test_describe_does_not_resurrect_a_root_removed_while_it_reads(self):
        first, _ = self.visit('[ap:ROOT01]')
        second, _ = self.visit('[ap:ROOT02]')

        def metadata(kind, handle):
            self.store.apply(change('note', key=second, note='written while read was in flight'))
            self.store.apply(change('remove', key=first))
            return 'Cached root', 'Cached description'

        reply = self.store.describe(change('describe', keys=[first, second]), metadata)
        # describe answers its one coherent read; nothing it filled in was ever stored, and the removed root stays removed.
        self.assertEqual([card['key'] for card in reply['roots']], [second, first])
        self.assertEqual([card['key'] for card in self.store.read()['roots']], [second])
        self.assertEqual(self.store.read()['roots'][0]['note'], 'written while read was in flight')
        self.assertEqual(self.store.read()['roots'][0]['rootTitle'], None)  # the answer's metadata was never stored

    def test_describe_validates_batch_and_memoizes_identical_node_reads(self):
        for args in [change('describe', keys=[]), change('describe', keys=[('vw_' + '0' * 16)] * 2),
                     change('describe', keys=['bad']),
                     change('describe', keys=['vw_' + f'{i:016x}' for i in range(13)]),
                     change('describe', keys=['vw_' + '0' * 16], extra=1)]:
            with self.assertRaises(ValueError):
                self.store.describe(args, lambda *_: self.fail('invalid batch called daemon'))
        key, _ = self.visit('[ap:ROOT01]')
        calls = []
        self.store.describe(change('describe', keys=[key]), lambda *args: (calls.append(args) or ('Name', 'Description')))
        self.assertEqual(calls, [('node', '[ap:ROOT01]')])

    def test_describe_accepts_view_prefixed_keys_and_fills_both_card_shapes_read_only(self):
        first, _ = self.visit('[ap:ROOT01]')
        second, _ = self.visit('[ap:ROOT02]')
        self.store.apply(change('note', key=first, note='Dan wrote this'))
        before = (sql_rows(self.path, 'SELECT * FROM mark_views ORDER BY view_id'),
                  sql_rows(self.path, 'SELECT * FROM mark_notes ORDER BY id'))

        def metadata(kind, handle):
            return 'Real ' + handle, 'First useful line.\nLater'

        reply = self.store.describe(change('describe', keys=['view:' + first, second]), metadata)
        self.assertEqual([card['key'] for card in reply['roots']], [second, first], 'describe never reorders')
        by_key = {card['key']: card for card in reply['roots']}
        for key, handle in ((first, '[ap:ROOT01]'), (second, '[ap:ROOT02]')):
            card = by_key[key]
            self.assertEqual((card['rootTitle'], card['rootDescription']), ('Real ' + handle, 'First useful line.'))
            self.assertEqual((card['root']['name'], card['root']['description'], card['root']['metadataVersion']),
                             ('Real ' + handle, 'First useful line.', 1),
                             'view-history.js mergeMetadata adopts card.root only at metadataVersion 1')
        self.assertEqual((sql_rows(self.path, 'SELECT * FROM mark_views ORDER BY view_id'),
                          sql_rows(self.path, 'SELECT * FROM mark_notes ORDER BY id')), before,
                         'describe fills the answer only: zero SQLite writes')
        for bad in ([first, 'view:' + first], ['view:bad'], ['view:' + first, 'view:' + first], ['vw_bad']):
            with self.subTest(keys=bad):
                with self.assertRaises(ValueError):
                    self.store.describe(change('describe', keys=bad), metadata)


def mark_note(path, view_id, text, at):
    seed_rows(path, "INSERT INTO mark_notes(subject,subject_kind,subject_id,text,created_at,updated_at,noted_at,"
                    "state,version) VALUES (?,?,?,?,?,?,?,'live',1)",
               ('view:' + view_id, 'view_recent', view_id, text, at, at, at))


def noted_fixture(path, noted=125, plain=15):
    """Invented older noted roots plus ordinary recent roots, never live Library data."""
    for i in range(noted):
        view_id = 'vw_' + f'{i:016x}'
        at = float(i + 1)
        seed_rows(path, "INSERT INTO mark_views(view_id,root_kind,root_ref,render_spec_json,last_opened_at,"
                        "created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                   (view_id, 'node', f'[ap:N{i:04d}]', json.dumps({'root': f'[ap:N{i:04d}]'}), at, at, at))
        mark_note(path, view_id, f'Words on older root {i}', at)
    for i in range(plain):
        view_id = 'vw_' + f'{i + 1000:016x}'
        at = float(200 + i)
        seed_rows(path, "INSERT INTO mark_views(view_id,root_kind,root_ref,render_spec_json,last_opened_at,"
                        "created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                   (view_id, 'node', f'[ap:P{i:04d}]', json.dumps({'root': f'[ap:P{i:04d}]'}), at, at, at))
    return {f'vw_{i:016x}': f'Words on older root {i}' for i in range(noted)}


class RetentionTests(StoreCase):
    def test_noted_roots_beyond_100_survive_every_change(self):
        expected = noted_fixture(self.path)
        self.store.apply(change('limit', limit=10))
        new, _ = self.visit('[ap:NEW001]')
        cases = [change('visit', key='node:ap:NEW001', root=node('[ap:NEW001]')),
                 change('open', key=new),
                 change('note', key='vw_' + f'{0:016x}', note='Updated oldest words'),
                 change('note', key=new, note='Updated newest words'),
                 change('remove', key='vw_' + f'{1014:016x}')]  # one of the ordinary unnoted roots
        cases += [change('limit', limit=limit) for limit in LIMITS]
        for args in cases:
            with self.subTest(op=args['op'], limit=args.get('limit')):
                if args['op'] == 'note':
                    expected[args['key']] = args['note']
                reply = self.store.apply(args)
                listed = {r['key']: r for r in reply['roots']}
                self.assertEqual({key: listed.get(key, {}).get('note') for key in expected}, expected)
                self.assertEqual(reply['notedMax'], None, 'legacy envelope explicitly denotes no noted-root cap')
                if args['op'] in ('visit', 'open', 'note'):
                    self.assertNotIn('vw_' + f'{1000:016x}', listed)  # ordinary unnoted roots still drop
        fresh = ViewRoots()
        for key, text in expected.items():
            self.assertEqual(fresh.read(key)['opened']['note'], text)

    def test_a_legacy_key_read_opens_an_existing_root_only(self):
        noted_fixture(self.path, noted=1, plain=0)  # a pre-cutover page still names node:ap: keys
        with self.assertRaises(Missing):
            self.store.read('node:ap:NOTEX1')
        self.assertEqual(self.store.read()['limit'], 30)


class RouteTests(unittest.TestCase):
    def setUp(self):
        folder = pathlib.Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        patch_ = pytest.MonkeyPatch()
        self.addCleanup(patch_.undo)
        self.path, self.settings = scenario(pathlib.Path(self._folder.name), patch_)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.view_roots = ViewRoots()
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self._folder.cleanup()

    def request(self, method='GET', data=None, route='/api/view/roots', headers=(), content_type='application/json', raw=None):
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        connection.putrequest(method, route, skip_host=True)
        connection.putheader('Host', dict(headers).get('Host', f'127.0.0.1:{self.port}'))
        for name, value in headers:
            if name != 'Host':
                connection.putheader(name, value)
        if body is not None:
            connection.putheader('Content-Type', content_type)
            connection.putheader('Content-Length', str(len(body)))
        connection.endheaders(body)
        response = connection.getresponse()
        result = response.status, json.loads(response.read() or b'null')
        connection.close()
        return result

    def test_catalog_keeps_description_already_returned_by_each_inventory(self):
        dock = server.glimpse_catalog_rows({'docks': [{'dock_handle': '[ap:DOCK01]', 'name': 'Dock', 'description': 'Dock about'}]}, 'docks')[0]
        group = server.glimpse_catalog_rows({'slice_groups': [{'id': 'grp-1', 'name': 'Group', 'description': 'Group about'}]}, 'groups')[0]
        self.assertEqual((dock['description'], group['description']), ('Dock about', 'Group about'))


if __name__ == '__main__':
    unittest.main()
