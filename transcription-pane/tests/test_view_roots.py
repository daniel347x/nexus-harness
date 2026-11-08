"""View's recent roots (the outer history): the ViewRoots store's rules on a scratch file, and GET/POST /api/view/roots
through the shared Handler guard on an ephemeral loopback port."""
import scratch_settings
import http.client
import json
import os
import pathlib
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from browser_scratch import scratch_dir

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import server  # noqa: E402
from view_roots import ENTRIES_MAX, LIMITS, NOTED_MAX, Missing, ViewRoots, _target  # noqa: E402


def node(handle, name=None, **extra):
    return {'id': 1, 'root': True, 'kind': 'node', 'handle': handle, 'how': 'node', 'name': name, 'from': 'outside', **extra}


def entry(handle, name=None, i=2):
    return {'id': i, 'handle': handle, 'how': 'node', 'name': name}


def change(op, **fields):
    return {'schemaVersion': 1, 'op': op, **fields}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        self.now += 1
        return self.now


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=scratch_dir('fixtures/view-roots'))
        self.path = pathlib.Path(self.temp.name) / 'state' / 'view-roots.json'
        self.clock = Clock()
        self.store = ViewRoots(self.path, clock=self.clock)

    def tearDown(self):
        self.temp.cleanup()

    def visit(self, key, handle, **extra):
        return self.store.apply(change('visit', key=key, root=node(handle, **extra), device='phone'))

    def test_v1_default_home_and_lock(self):
        from oc_history_settings import load
        settings, store = load(), ViewRoots()
        self.assertEqual(store.path, pathlib.Path(settings.mark_path('view_roots')))
        self.assertEqual(store.lock_path, pathlib.Path(settings.mark_lock('view_roots')))
        self.assertEqual(ViewRoots(self.path).lock_path, store.lock_path)

    def test_v2_interleaved_instances_wait_and_keep_both_roots(self):
        from test_claude_launch import interleaved_writes
        other = ViewRoots(self.path, clock=self.clock)
        interleaved_writes(self, self.path,
            lambda: self.visit('node:ap:ROOT01', '[ap:ROOT01]'),
            lambda: other.apply(change('visit', key='node:ap:ROOT02', root=node('[ap:ROOT02]'))))
        self.assertEqual({r['key'] for r in self.store.read()['roots']}, {'node:ap:ROOT01', 'node:ap:ROOT02'})

    def test_v3_unreadable_apply_raises_with_bytes_unchanged(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        before, read_text = self.path.read_bytes(), pathlib.Path.read_text

        def denied(path, *args, **kwargs):
            if path == self.path:
                raise PermissionError('denied')
            return read_text(path, *args, **kwargs)

        with patch.object(pathlib.Path, 'read_text', denied):
            with self.assertRaises(PermissionError):
                self.store.apply(change('limit', limit=10))
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_file_is_an_empty_list_with_the_default_limit(self):
        reply = self.store.read()
        self.assertEqual(reply['roots'], [])
        self.assertEqual((reply['limit'], reply['limits'], reply['notedMax']), (30, list(LIMITS), NOTED_MAX))
        self.assertFalse(self.path.exists(), 'a read never writes')

    def test_u03_wrong_roots_are_verified_aside_before_replacement(self):
        self.path.parent.mkdir(parents=True)
        for damaged in (b'{broken words\xff', b'["root note words"]', b'null', b'"words"'):
            self.path.write_bytes(damaged)
            reply = self.store.apply(change('limit', limit=10))
            self.assertEqual(reply['roots'], [])
            self.assertEqual(reply['limit'], 10)
            copies = list(self.path.parent.glob(self.path.name + '.unreadable-*'))
            self.assertEqual(copies[-1].parent, self.path.parent)
            self.assertIn(damaged, [p.read_bytes() for p in copies])

    def test_u03_failed_preservation_keeps_original_and_metadata_write_fails(self):
        self.path.parent.mkdir(parents=True)
        read_bytes = pathlib.Path.read_bytes
        for damaged in (b'{recoverable words\xff', b'["root note words"]'):
            for failure in (PermissionError, FileNotFoundError):
                for operation in (lambda: self.store.apply(change('limit', limit=10)),
                                  lambda: self.store.describe(change('describe', keys=['node:ap:ROOT01']),
                                                              lambda *args: ('name', 'description'))):
                    self.path.write_bytes(damaged)
                    def denied(target):
                        if target == self.path:
                            raise failure('copy source unavailable')
                        return read_bytes(target)
                    with self.subTest(damaged=damaged, failure=failure), patch.object(pathlib.Path, 'read_bytes', denied):
                        with self.assertRaises(failure):
                            operation()
                    self.assertEqual(self.path.read_bytes(), damaged)
                    self.assertEqual(list(self.path.parent.glob(self.path.name + '.unreadable-*')), [])

    def test_visit_creates_then_keeps_the_inner_history_and_returns_it(self):
        reply = self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        self.assertEqual([r['key'] for r in reply['roots']], ['node:ap:ROOT01'])
        self.assertEqual(reply['opened']['entries'], [node('[ap:ROOT01]')])
        dug = [node('[ap:ROOT01]', 'Root one #tag'), entry('[ap:LINKA1]', 'A'), entry('[ap:LINKB2]', 'B', 3)]
        self.store.apply(change('save', key='node:ap:ROOT01', entries=dug, cursor=2, device='phone'))
        # Opened again from outside (a newer origin): the root entry is replaced, the digging and its cursor kept.
        again = self.store.apply(change('visit', key='node:ap:ROOT01', root=node('[ap:ROOT01]', where='Chat'), device='desktop'))
        self.assertEqual(again['opened']['entries'][0]['where'], 'Chat')
        self.assertEqual([e['handle'] for e in again['opened']['entries']], ['[ap:ROOT01]', '[ap:LINKA1]', '[ap:LINKB2]'])
        self.assertEqual(again['opened']['cursor'], 2)
        card = again['roots'][0]
        self.assertEqual((card['count'], card['cursor'], card['device']), (3, 2, 'desktop'))
        self.assertEqual(card['at'], {'handle': '[ap:LINKB2]', 'how': 'node', 'name': 'B'})
        self.assertNotIn('entries', card, 'the list carries cards, never whole inner histories')

    def test_the_list_is_most_recently_used_first_and_a_save_counts_as_use(self):
        for i in range(3):
            self.visit(f'node:ap:ROOT0{i}', f'[ap:ROOT0{i}]')
        self.assertEqual([r['key'] for r in self.store.read()['roots']], ['node:ap:ROOT02', 'node:ap:ROOT01', 'node:ap:ROOT00'])
        self.store.apply(change('save', key='node:ap:ROOT00', entries=[node('[ap:ROOT00]'), entry('[ap:X00001]')], cursor=1))
        self.assertEqual(self.store.read()['roots'][0]['key'], 'node:ap:ROOT00', 'digging into a root keeps it near the top')
        self.store.apply(change('open', key='node:ap:ROOT01'))
        self.assertEqual(self.store.read()['roots'][0]['key'], 'node:ap:ROOT01')
        self.store.apply(change('note', key='node:ap:ROOT02', note='why it mattered'))
        self.assertEqual(self.store.read()['roots'][0]['key'], 'node:ap:ROOT01', 'a note does not reorder')

    def test_open_returns_the_whole_inner_history_and_refuses_an_unlisted_root(self):
        dug = [node('[ap:ROOT01]'), entry('[ap:LINKA1]'), entry('[ap:LINKB2]', i=3)]
        self.store.apply(change('save', key='node:ap:ROOT01', entries=dug, cursor=1))
        opened = self.store.apply(change('open', key='node:ap:ROOT01', device='phone'))['opened']
        self.assertEqual((opened['entries'], opened['cursor']), (dug, 1))
        with self.assertRaises(Missing):
            self.store.apply(change('open', key='node:ap:GONE01'))
        with self.assertRaises(Missing):
            self.store.apply(change('note', key='node:ap:GONE01', note='x'))

    def test_read_with_a_key_answers_its_inner_history_and_changes_nothing(self):
        dug = [node('[ap:ROOT01]'), entry('[ap:LINKA1]'), entry('[ap:LINKB2]', i=3)]
        self.store.apply(change('save', key='node:ap:ROOT01', entries=dug, cursor=1, device='phone'))
        self.visit('node:ap:ROOT02', '[ap:ROOT02]')
        before = self.path.read_bytes()
        reply = self.store.read('node:ap:ROOT01')
        self.assertEqual(reply['opened'], {'key': 'node:ap:ROOT01', 'entries': dug, 'cursor': 1, 'note': ''})
        self.assertEqual([r['key'] for r in reply['roots']], ['node:ap:ROOT02', 'node:ap:ROOT01'], 'no visit: the order stays')
        self.assertEqual(self.path.read_bytes(), before, 'a read never writes')
        self.assertNotIn('opened', self.store.read())
        with self.assertRaises(Missing):
            self.store.read('node:ap:GONE01')
        with self.assertRaises(ValueError):
            self.store.read('nope')

    def test_save_creates_a_missing_root(self):
        reply = self.store.apply(change('save', key='node:hex:3f3754e2', entries=[node('3f3754e2')], cursor=0))
        self.assertEqual(reply['roots'][0]['key'], 'node:hex:3f3754e2')

    def test_notes_are_trimmed_cleared_and_keep_a_root_past_the_limit(self):
        self.store.apply(change('limit', limit=10))
        self.visit('node:ap:NOTED1', '[ap:NOTED1]')
        self.store.apply(change('note', key='node:ap:NOTED1', note='  the grouped screenshots  '))
        self.visit('node:ap:PLAIN1', '[ap:PLAIN1]')
        for i in range(12):
            self.visit(f'node:ap:LATER{i:01X}', f'[ap:LATER{i:01X}]')
        keys = [r['key'] for r in self.store.read()['roots']]
        self.assertEqual(len(keys), 11, 'ten most recent, plus the older root with a note')
        self.assertIn('node:ap:NOTED1', keys)
        self.assertNotIn('node:ap:PLAIN1', keys)
        self.assertEqual(next(r for r in self.store.read()['roots'] if r['key'] == 'node:ap:NOTED1')['note'], 'the grouped screenshots')
        self.store.apply(change('note', key='node:ap:NOTED1', note='   '))
        self.assertNotIn('node:ap:NOTED1', [r['key'] for r in self.store.read()['roots']], 'a cleared note no longer keeps it')
        versions = {v['text'] for v in self.store.note_versions('node:ap:NOTED1')['versions']}
        self.assertTrue({'the grouped screenshots', '  the grouped screenshots  ', '   ', ''} <= versions)

    def test_root_note_4001_and_16000_exact(self):
        key = 'node:ap:NOTED1'
        self.visit(key, '[ap:NOTED1]')
        for length in (4001, 16000):
            with self.subTest(length=length):
                text = 'First words\n' + '界' * (length - 23) + '\nLast words'
                self.assertEqual(len(text), length)
                reply = self.store.apply(change('note', key=key, note=text))
                self.assertEqual(reply['roots'][0]['note'], text)
                fresh = ViewRoots(self.path)
                self.assertEqual(fresh.read(key)['opened']['note'], text)
                self.assertEqual(json.loads(self.path.read_text())['roots'][0]['note'], text)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.apply(change('note', key=key, note='x' * 16001))
        self.assertEqual(self.path.read_bytes(), before)

    def noted_fixture(self):
        """Invented older noted roots plus ordinary recent roots, never live Library data."""
        noted = [{'key': f'node:ap:NOTE{i:03}', 'entries': [node(f'[ap:NOTE{i:03}]'), entry('[ap:DIG001]')],
                  'cursor': 1, 'note': f'Words on older root {i}', 'visited': i + 1} for i in range(125)]
        plain = [{'key': f'node:ap:PLAIN{i:03}', 'entries': [node(f'[ap:PLAIN{i:03}]')],
                  'cursor': 0, 'note': '', 'visited': 200 + i} for i in range(15)]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({'schemaVersion': 1, 'limit': 10, 'roots': noted + plain}))
        return {r['key']: r['note'] for r in noted}

    def test_note_equality_and_retry_do_not_trim_an_unpublished_legacy_list(self):
        notes = self.noted_fixture()  # A CLI may have published more unnoted roots than the display limit.
        revision, before = self.store.read(snapshot=True)
        raw = self.path.read_bytes()
        key = next(iter(notes))
        for payload in ({'text': notes[key]}, {'base': 'old', 'text': 'submitted retry', 'retry': True, 'operationId': 'retry'}):
            reply = self.store.apply(change('note', key=key, **payload))
            self.assertEqual(reply['roots'], before['roots'])
            self.assertEqual(reply['snapshotRevision'], revision)
            self.assertEqual(self.path.read_bytes(), raw)
        # Opposite control: an actual changed note still publishes the existing retention rule.
        reply = self.store.apply(change('note', key=key, base=notes[key], text='changed note'))
        self.assertEqual(len(reply['roots']), 135)
        self.assertNotEqual(reply['snapshotRevision'], revision)

    def test_noted_roots_beyond_100_survive_every_apply(self):
        cases = [change('visit', key='node:ap:NEW001', root=node('[ap:NEW001]')),
                 change('visit', key='node:ap:NOTE000', root=node('[ap:NOTE000]')),
                 change('save', key='node:ap:NEW001', entries=[node('[ap:NEW001]')], cursor=0),
                 change('save', key='node:ap:NOTE000', entries=[node('[ap:NOTE000]'), entry('[ap:NEW001]')], cursor=1),
                 change('open', key='node:ap:NOTE000'),
                 change('note', key='node:ap:NOTE000', note='Updated oldest words'),
                 change('remove', key='node:ap:PLAIN014')]
        cases += [change('limit', limit=limit) for limit in LIMITS]
        cases += [change('describe', keys=['node:ap:NOTE000'])]
        for args in cases:
            with self.subTest(op=args):
                expected = self.noted_fixture()
                if args['op'] == 'note':
                    expected[args['key']] = args['note']
                reply = (self.store.describe(args, lambda *_: ('Known name', 'Description')) if args['op'] == 'describe'
                         else self.store.apply(args))
                listed = {r['key']: r for r in reply['roots']}
                self.assertEqual({key: listed.get(key, {}).get('note') for key in expected}, expected)
                fresh = ViewRoots(self.path)
                for key, text in expected.items():
                    self.assertEqual(fresh.read(key)['opened']['note'], text)
                # The first ten most recent still displace ordinary unnoted roots; notes don't change that policy.
                if args['op'] not in ('describe', 'limit'):
                    self.assertNotIn('node:ap:PLAIN000', listed)
                self.assertEqual(reply['notedMax'], None, 'legacy envelope explicitly denotes no noted-root cap')

    def test_noted_roots_failed_publication_and_incomplete_read_never_evict(self):
        expected = self.noted_fixture()
        before = self.path.read_bytes()
        for args in (change('note', key='node:ap:NOTE000', note='x' * 16000),
                     change('visit', key='node:ap:NEW001', root=node('[ap:NEW001]')),
                     change('save', key='node:ap:NOTE000', entries=[node('[ap:NOTE000]')], cursor=0),
                     change('limit', limit=10)):
            with self.subTest(op=args['op']), patch('view_roots.mark_files.publish', side_effect=OSError('publication failed')):
                with self.assertRaisesRegex(OSError, 'publication failed'):
                    self.store.apply(args)
            self.assertEqual(self.path.read_bytes(), before)
        with patch('view_roots.mark_files.read_document', return_value=('unreadable', None, PermissionError('incomplete read'))):
            with self.assertRaisesRegex(PermissionError, 'incomplete read'):
                self.store.apply(change('limit', limit=10))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual({r['key']: r['note'] for r in ViewRoots(self.path).read()['roots'] if r['note']}, expected)

    def test_note_then_other_device_visit_before_refresh_keeps_words_and_older_roots(self):
        expected = self.noted_fixture()
        other = ViewRoots(self.path, clock=self.clock)
        other.read()  # A phone/tab with an older cached list.
        text = 'begin ' + 'n' * 15990 + ' end'
        self.store.apply(change('note', key='node:ap:NOTE000', note=text))
        other.apply(change('visit', key='node:ap:NEW001', root=node('[ap:NEW001]'), device='desktop'))
        expected['node:ap:NOTE000'] = text
        self.assertEqual({r['key']: r['note'] for r in self.store.read()['roots'] if r['note']}, expected)
        from test_claude_launch import interleaved_writes
        interleaved_writes(self, self.path,
            lambda: self.store.apply(change('note', key='node:ap:NOTE001', note=text)),
            lambda: other.apply(change('visit', key='node:ap:NEW002', root=node('[ap:NEW002]'), device='phone')))
        expected['node:ap:NOTE001'] = text
        self.assertEqual({r['key']: r['note'] for r in ViewRoots(self.path).read()['roots'] if r['note']}, expected)

    def test_remove_and_limit(self):
        for i in range(3):
            self.visit(f'node:ap:ROOT0{i}', f'[ap:ROOT0{i}]')
        self.store.apply(change('remove', key='node:ap:ROOT01'))
        self.store.apply(change('remove', key='node:ap:ROOT01'))  # idempotent
        self.assertEqual([r['key'] for r in self.store.read()['roots']], ['node:ap:ROOT02', 'node:ap:ROOT00'])
        self.assertEqual(self.store.apply(change('limit', limit=50))['limit'], 50)
        self.assertEqual(ViewRoots(self.path).read()['limit'], 50, 'the limit is stored with the list')

    def test_picks_and_their_keys(self):
        pick = {'id': 1, 'root': True, 'kind': 'pick', 'pick': 'group', 'selection': {'label': 'Group · opc', 'kind': 'parcel', 'value': {'group': 'grp-1'}}, 'label': 'Group · opc', 'from': 'view'}
        reply = self.store.apply(change('visit', key='pick:group:1a2b3c', root=pick))
        self.assertEqual(reply['roots'][0]['root']['selection']['value'], {'group': 'grp-1'})

    def test_a_card_carries_only_the_active_position_card(self):
        line = lambda i: {'id': f'cc-{i}', 'key': f's:cc-{i}', 'role': 'Helper', 'handle': '[ap:SOCK01]', 'name': 'n', 'status': ''}
        cards = [{'id': f'cc-{i}', 'active': i == 3, 'program': None, 'manager': None, 'chain': [line(j) for j in range(5)]} for i in range(6)]
        root = node('[ap:SOCK01]', kind='socket', position={'kind': 'socket', 'program': None, 'total': 6, 'cards': cards})
        reply = self.store.apply(change('visit', key='node:ap:SOCK01', root=root))
        brief = reply['roots'][0]['root']['position']
        self.assertEqual(([c['id'] for c in brief['cards']], len(brief['cards'][0]['chain']), brief['total']), (['cc-3'], 2, 6))
        self.assertEqual(len(reply['opened']['entries'][0]['position']['cards']), 6, 'visit and open return the whole root')

    def test_malformed_changes_are_refused(self):
        bad = [None, {}, change('visit', key='node:ap:ROOT01'), change('fly', key='node:ap:ROOT01'),
               {'schemaVersion': 2, 'op': 'remove', 'key': 'node:ap:ROOT01'}, change('remove', key='node:ap:ROOT01', extra=1),
               change('remove', key='node:[ap:ROOT01]'), change('remove', key='pick:dock:' + 'x' * 40), change('visit', key='node:ap:ROOT01', root={'handle': ''}),
               change('visit', key='node:ap:ROOT01', root=node('[ap:ROOT01]'), device='watch'),
               change('save', key='node:ap:ROOT01', entries=[], cursor=0),
               change('save', key='node:ap:ROOT01', entries=[node('[ap:ROOT01]'), {'name': 'no handle'}], cursor=0),
               change('save', key='node:ap:ROOT01', entries=[node('[ap:ROOT01]')], cursor=1),
               change('save', key='node:ap:ROOT01', entries=[node('[ap:ROOT01]')] + [entry('[ap:LINKA1]')] * ENTRIES_MAX, cursor=0),
               change('save', key='node:ap:ROOT01', entries=[node('[ap:ROOT01]', 'x' * 100_000)], cursor=0),
               change('note', key='node:ap:ROOT01', note='x' * 16001), change('limit', limit=25)]
        for args in bad:
            with self.subTest(args=str(args)[:80]):
                with self.assertRaises(ValueError):
                    self.store.apply(args)
        self.assertFalse(self.path.exists(), 'nothing malformed was written')

    def test_the_file_is_private_and_an_unreadable_one_is_an_empty_list(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        probe = self.path.parent / 'mode-probe'
        probe.write_text('')
        probe.chmod(0o600)
        if stat.S_IMODE(probe.stat().st_mode) == 0o600:  # a Windows drive (the shared scratch) keeps no modes
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.store.lock_path.parent.stat().st_mode), 0o700)
        probe.unlink()
        self.assertEqual(json.loads(self.path.read_text())['schemaVersion'], 1)
        self.path.write_text('{not json')
        self.assertEqual(ViewRoots(self.path).read()['roots'], [])
        self.path.write_text(json.dumps({'schemaVersion': 1, 'limit': 7, 'roots': [{'key': 'bad'}, {'key': 'node:ap:OK0001', 'entries': [node('[ap:OK0001]')], 'cursor': 9}]}))
        reply = ViewRoots(self.path).read()
        self.assertEqual((reply['limit'], [r['key'] for r in reply['roots']], reply['roots'][0]['cursor']), (30, ['node:ap:OK0001'], 0))

    def test_another_writer_is_kept(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        other = ViewRoots(self.path, clock=self.clock)
        other.apply(change('visit', key='node:ap:ROOT02', root=node('[ap:ROOT02]')))
        self.visit('node:ap:ROOT03', '[ap:ROOT03]')
        self.assertEqual(sorted(r['key'] for r in self.store.read()['roots']), ['node:ap:ROOT01', 'node:ap:ROOT02', 'node:ap:ROOT03'])

    def test_describe_backfills_only_metadata_and_persists_without_reordering_or_changing_history(self):
        dug = [node('[ap:ROOT01]'), entry('[ap:INNER1]', 'Inner node')]
        self.store.apply(change('save', key='node:ap:ROOT01', entries=dug, cursor=1, device='phone'))
        self.store.apply(change('note', key='node:ap:ROOT01', note='Dan wrote this'))
        before = json.loads(self.path.read_text())
        calls = []

        def metadata(kind, handle):
            calls.append((kind, handle))
            return 'Real root ' + 'x' * 2200 + ' trailing #tag', '\n↩ moved from here\n---\n## Task\n\n## Description first\nLater'

        reply = self.store.describe(change('describe', keys=['node:ap:ROOT01']), metadata)
        root = reply['roots'][0]['root']
        self.assertTrue(root['name'].startswith('Real root '))
        self.assertTrue(root['name'].endswith(' trailing #tag'))
        self.assertEqual((len(root['name']), root['description'], root['metadataVersion']), (2048, 'Description first', 1))
        after = json.loads(self.path.read_text())
        for field in ('name', 'description', 'metadataVersion'):
            after['roots'][0]['entries'][0].pop(field, None)
            before['roots'][0]['entries'][0].pop(field, None)
        self.assertEqual(after, before, 'the note, cursor, inner entries, device and all clocks are byte-for-byte values')
        again = ViewRoots(self.path)
        again.describe(change('describe', keys=['node:ap:ROOT01']), metadata)
        self.assertEqual(calls, [('node', '[ap:ROOT01]')], 'success is stored; no second read')

    def test_u03_snapshot_is_optional_alias_shape_and_noop_metadata_stays_unchanged(self):
        revision, visited = self.store.apply(change('visit', key='node:ap:ROOT01', root=node('[ap:ROOT01]')), snapshot=True)
        stat = self.path.stat()
        self.assertEqual(revision, f'{stat.st_mtime_ns}-{stat.st_size}')
        self.assertNotIn('revision', visited)
        self.assertEqual(self.store.read('node:ap:ROOT01'), visited)
        self.assertEqual(self.store.read('node:ap:ROOT01', snapshot=True), (revision, visited))
        revision, described = self.store.describe(change('describe', keys=['node:ap:ROOT01']),
                                                  lambda *_: ('New name', 'Description'), snapshot=True)
        before = self.path.read_bytes()
        self.assertEqual(self.store.describe(change('describe', keys=['node:ap:ROOT01']),
                                             lambda *_: self.fail('already enriched'), snapshot=True),
                         (revision, described))
        self.assertEqual(self.path.read_bytes(), before)

    def test_u03_snapshot_get_failure_retains_last_good_cache_and_never_copies(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        good = self.store.read(snapshot=True)
        cache = self.store._cache
        self.path.write_bytes(b'["wrong root words"]')
        with self.assertRaises(OSError):
            self.store.read(snapshot=True)
        self.assertIs(self.store._cache, cache)
        self.assertEqual(list(self.path.parent.glob(self.path.name + '.unreadable-*')), [])
        self.assertTrue(good[1]['roots'])

    def test_u03_snapshot_stat_failure_is_not_an_empty_success(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        stat = pathlib.Path.stat
        def denied(target, *args, **kwargs):
            if target == self.path:
                raise PermissionError('snapshot stat unavailable')
            return stat(target, *args, **kwargs)
        with patch.object(pathlib.Path, 'stat', denied):
            with self.assertRaises(PermissionError):
                self.store.read(snapshot=True)
            with self.assertRaises(PermissionError):
                self.store.apply(change('limit', limit=10), snapshot=True)
        self.assertTrue(self.store.read()['roots'])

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

    def test_describe_skips_missing_failures_and_generic_specs_without_erasing_old_names(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]', name='Known name')
        self.visit('node:ap:ROOT02', '[ap:ROOT02]')

        def metadata(kind, handle):
            if handle == '[ap:ROOT01]':
                raise RuntimeError('daemon unavailable')
            return 'Second root', ''

        reply = self.store.describe(change('describe', keys=['node:ap:ROOT01', 'node:ap:ROOT02', 'node:ap:GONE01']), metadata)
        by_key = {r['key']: r['root'] for r in reply['roots']}
        self.assertEqual(by_key['node:ap:ROOT01']['name'], 'Known name')
        self.assertNotIn('metadataVersion', by_key['node:ap:ROOT01'])
        self.assertEqual(by_key['node:ap:ROOT02']['description'], '')
        self.assertEqual(by_key['node:ap:ROOT02']['metadataVersion'], 1)

    def test_describe_merges_against_current_store_does_not_hold_lock_or_resurrect_removed_roots(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        self.visit('node:ap:ROOT02', '[ap:ROOT02]')

        def metadata(kind, handle):
            self.store.apply(change('note', key='node:ap:ROOT02', note='written while read was in flight'))
            self.store.apply(change('remove', key='node:ap:ROOT01'))
            return 'Cached root', 'Cached description'

        reply = self.store.describe(change('describe', keys=['node:ap:ROOT01', 'node:ap:ROOT02']), metadata)
        self.assertEqual(len(reply['roots']), 1)
        self.assertEqual(reply['roots'][0]['key'], 'node:ap:ROOT02')
        self.assertEqual(reply['roots'][0]['note'], 'written while read was in flight')
        self.assertEqual(reply['roots'][0]['root']['name'], 'Cached root')

    def test_old_page_visit_and_save_cannot_erase_enriched_metadata(self):
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        self.store.describe(change('describe', keys=['node:ap:ROOT01']), lambda *_: ('Real name', 'Description'))
        self.visit('node:ap:ROOT01', '[ap:ROOT01]', where='new conversation')
        self.store.apply(change('save', key='node:ap:ROOT01', entries=[node('[ap:ROOT01]'), entry('[ap:INNER1]')], cursor=1))
        root = self.store.read()['roots'][0]['root']
        self.assertEqual((root['name'], root['description'], root['metadataVersion']), ('Real name', 'Description', 1))

    def test_describe_validates_batch_and_memoizes_identical_node_reads(self):
        for args in [change('describe', keys=[]), change('describe', keys=['node:ap:ROOT01'] * 2), change('describe', keys=['bad']),
                     change('describe', keys=['node:ap:ROOT' + str(i) for i in range(13)]), change('describe', keys=['node:ap:ROOT01'], extra=1)]:
            with self.assertRaises(ValueError):
                self.store.describe(args, lambda *_: self.fail('invalid batch called daemon'))
        self.visit('node:ap:ROOT01', '[ap:ROOT01]')
        self.visit('subtree:ap:ROOT01', '[ap:ROOT01]')
        calls = []
        self.store.describe(change('describe', keys=['node:ap:ROOT01', 'subtree:ap:ROOT01']), lambda *args: (calls.append(args) or ('Name', 'Description')))
        self.assertEqual(calls, [('node', '[ap:ROOT01]')])


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=scratch_dir('fixtures/view-roots'))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.view_roots = ViewRoots(pathlib.Path(self.temp.name) / 'view-roots.json')
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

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

    def test_get_and_one_change_at_a_time(self):
        self.assertEqual(self.request(), (200, {'schemaVersion': 1, 'limit': 30, 'limits': list(LIMITS), 'notedMax': NOTED_MAX, 'roots': []}))
        code, reply = self.request('POST', change('visit', key='node:ap:ROOT01', root=node('[ap:ROOT01]'), device='desktop'),
                                   headers=[('Origin', f'http://127.0.0.1:{self.port}'), ('Sec-Fetch-Site', 'same-origin')])
        self.assertEqual((code, reply['roots'][0]['key'], reply['opened']['cursor']), (200, 'node:ap:ROOT01', 0))
        code, reply = self.request('POST', change('note', key='node:ap:ROOT01', note='why'))
        self.assertEqual((code, reply['roots'][0]['note']), (200, 'why'))
        self.assertEqual(self.request()[1]['roots'][0]['note'], 'why')

    def test_refusals(self):
        self.assertEqual(self.request('POST', change('fly'))[0], 400)
        code, reply = self.request('POST', change('open', key='node:ap:GONE01'))
        self.assertEqual((code, reply['status'], reply['roots']), (404, 'missing', []), 'a root no longer listed: 404 with the list')
        self.assertEqual(self.request('POST', change('remove', key='node:ap:ROOT01'), content_type='text/plain')[0], 403)
        for route in ('/api/view/roots?x=1', '/api/view/roots?key=nope', '/api/view/roots?key=node:ap:ROOT01&key=node:ap:ROOT02',
                      '/api/view/roots?key=node:ap:ROOT01&x=1', '/api/view/roots?key'):
            self.assertEqual(self.request(route=route)[0], 400, route)
        self.assertEqual(self.request('POST', change('remove', key='node:ap:ROOT01'), route='/api/view/roots?key=node:ap:ROOT01')[0], 400)
        self.assertEqual(self.request('PUT', change('remove', key='node:ap:ROOT01'))[0], 405)
        self.assertEqual(self.request('POST', raw=b'x' * (300 * 1024))[0], 413)
        self.assertEqual(self.request('POST', raw=b'{not json')[0], 400)
        self.assertEqual(self.request(headers=[('Origin', 'https://evil.example')])[0], 403)
        self.assertEqual(self.request(headers=[('Host', 'pane.example.ts.net')])[0], 403, 'no remote origin configured')
        self.assertEqual(self.request(headers=[('Sec-Fetch-Site', 'cross-site')])[0], 403)
        self.assertEqual(self.request('OPTIONS')[0], 403, 'no cross-origin preflight')

    def test_get_with_a_key_answers_that_roots_inner_history_without_a_visit(self):
        dug = [node('[ap:ROOT01]'), entry('[ap:LINKA1]')]
        self.request('POST', change('save', key='node:ap:ROOT01', entries=dug, cursor=1))
        self.request('POST', change('visit', key='node:ap:ROOT02', root=node('[ap:ROOT02]')))
        before = self.httpd.view_roots.path.read_bytes()
        code, reply = self.request(route='/api/view/roots?key=node%3Aap%3AROOT01')
        self.assertEqual((code, reply['opened']['entries'], reply['opened']['cursor']), (200, dug, 1))
        self.assertEqual([r['key'] for r in reply['roots']], ['node:ap:ROOT02', 'node:ap:ROOT01'])
        self.assertEqual(self.httpd.view_roots.path.read_bytes(), before, 'GET changes nothing')
        code, reply = self.request(route='/api/view/roots?key=node:ap:GONE01')
        self.assertEqual((code, reply['status'], len(reply['roots'])), (404, 'missing', 2))

    def test_describe_uses_only_root_cache_scry_or_group_config_and_get_never_calls_daemon(self):
        calls = []

        class Client:
            def call(self, family, verb, params):
                calls.append((family, verb, params))
                if family == 'node':
                    return json.dumps({'success': True, 'root': {'id': 'root', 'name': 'Actual Dock name', 'note': 'Dock description\nNext'}})
                return {'success': True, 'slice_group': {'name': 'Work | Real group', 'description': 'Group description'}}

        self.httpd.glimpse_client_factory = Client
        self.request('POST', change('visit', key='dock:ap:DOCK01', root={'id': 1, 'pick': 'dock', 'selection': {'kind': 'parcel', 'value': {'dock': '[ap:DOCK01]'}, 'label': 'Dock'}}))
        self.request('POST', change('visit', key='pick:group:abc', root={'id': 1, 'pick': 'group', 'selection': {'kind': 'parcel', 'value': {'group': 'grp-1'}, 'label': 'Group'}}))
        self.assertEqual(self.request()[0], 200)
        self.assertEqual(calls, [], 'GET is store-only')
        code, reply = self.request('POST', change('describe', keys=['dock:ap:DOCK01', 'pick:group:abc']))
        self.assertEqual(code, 200)
        by_key = {r['key']: r['root'] for r in reply['roots']}
        self.assertEqual(by_key['dock:ap:DOCK01']['name'], 'Actual Dock name')
        self.assertEqual(by_key['pick:group:abc']['description'], 'Group description')
        self.assertCountEqual(calls, [('node', 'scry', {'root_handle': '[ap:DOCK01]', 'depth': 0, 'size_limit': 1, 'allow_anchor_dock': True}),
                                     ('slice_group', 'get', {'group_handle': 'grp-1'})])
        self.request('POST', change('describe', keys=['dock:ap:DOCK01', 'pick:group:abc']))
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.request('POST', change('describe', keys=['bad']))[0], 400)

    def test_catalog_keeps_description_already_returned_by_each_inventory(self):
        dock = server.glimpse_catalog_rows({'docks': [{'dock_handle': '[ap:DOCK01]', 'name': 'Dock', 'description': 'Dock about'}]}, 'docks')[0]
        group = server.glimpse_catalog_rows({'slice_groups': [{'id': 'grp-1', 'name': 'Group', 'description': 'Group about'}]}, 'groups')[0]
        self.assertEqual((dock['description'], group['description']), ('Dock about', 'Group about'))

    def test_writer_route_is_guarded_read_only_and_uses_injected_clients(self):
        SID = 'ses_e58959c18ffesBEoIZ6wwKXAbS'
        class Client:
            def call(self, family, verb, params):
                self_test.assertEqual((family, verb, params), ('node', 'ancestors', {'node_handle': '[ap:3OXL1Q]', 'uuids': 'every-level'}))
                return '# • [ap:3OXL1Q] Report\n`87c8d44a-4868-4b4b-b2ba-cc063c2a4429`'
        class Sources:
            warnings = []
            def seats(self, node):
                return [{'backend': 'opencode', 'id': SID, 'created': 1, 'title': 'writer'}]
            def writing(self, *args):
                return None
            def turn(self, *args):
                return {'session': {}, 'seq': 1, 'readOnly': True}, 'newest-row'
        self_test = self
        calls = []
        self.httpd.glimpse_client_factory = lambda: calls.append('client') or Client()
        self.httpd.view_writer_sources = Sources
        code, reply = self.request('POST', {'handle': '[ap:3OXL1Q]'}, route='/api/glimpse/writer')
        self.assertEqual((code, reply['chosen']['id'], reply['turn']['readOnly']), (200, SID, True))
        self.assertFalse(self.httpd.view_roots.path.exists(), 'writer never opens a Recent-roots store')
        self.assertNotIn('/api/glimpse/writer', server.MUTATION_PATHS)
        self.assertEqual(self.request(route='/api/glimpse/writer')[0], 405)
        self.assertEqual(self.request('POST', {'handle': '[ap:3OXL1Q]', 'extra': True}, route='/api/glimpse/writer')[0], 400)
        self.assertEqual(self.request('POST', {'handle': 'x\ny'}, route='/api/glimpse/writer')[0], 400)
        self.assertEqual(self.request('POST', {'handle': 'x'}, route='/api/glimpse/writer?x=1')[0], 400)
        self.assertEqual(self.request('POST', {'handle': 'x'}, route='/api/glimpse/writer', headers=[('Origin', 'https://foreign.invalid')])[0], 403)
        self.assertEqual(calls, ['client'], 'invalid/origin requests never read the daemon or inventories')


if __name__ == '__main__':
    unittest.main()
