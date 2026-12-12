"""New Manager from the pane: one named fresh conversation through the host's own launch path.

Inert transport only: a recording fake host client, a fake launcher built on the operator
launcher's exact request builder, temporary name stores. No production socket, process, prompt
publication or inference.

Names are display-only rows in the engine store's ``mark_marks(kind='name')``, read from the process
``AppRoomHub`` (``hub_fixture`` binds one over this test's private store): the first-failure tests below
exercise the real adapter, not a Library JSON file, which no longer exists.
"""
import scratch_settings
import argparse
import fcntl
import http.client
import json
import os
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hub_fixture  # noqa: E402  (one real Hub over this test's private engine store)
import server
import claude_launch
from claude_launch import DEFAULT_FIRST_MESSAGES, FirstMessages, SessionNames, launch_manager, next_session_name
from claude_reader import ClaudeReader, ReaderError
from claude_live import ClaudeFacade
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from claude_manager_headless import MANAGER_CWD, build_launch_params, launch_labels
from test_claude_host_gap import ScratchHost

NEW = '12345678-1234-4234-8234-123456789abc'
OLD = '87654321-4321-4321-8321-cba987654321'
PRIMARY_SID = 'cc-00000000-0000-4000-8000-000000000381'


@pytest.fixture(autouse=True)
def migrated_hub(_private_engine_store):
    """Every SessionNames read answers from a real Hub over this test's private engine store.

    ``_private_engine_store`` (the pane conftest's autouse fixture) has already pointed ``OC_ENGINE_DIR`` at a
    fresh folder; ``bind`` admits the program-records and mark gates and runs the one cold lap before the test.
    """
    yield hub_fixture.bind()


def seed_primary_holder(number):
    """Room's primary standing holder is the one source of the next Manager number (W4-A's seats_tenures
    authority); the retired ``.oc_config.json`` pointer is never read.

    A standing role's tenure writes no journal event, so an incremental lap cannot see it: a fresh Hub makes
    the cold lap that reads the holder."""
    from engine.seats import tenures
    from engine.seats.roles import load
    from engine.store import Store
    store = Store.open()
    try:
        tenures.bind(store, load(), scope='', role='primary', to=PRIMARY_SID,
                     title=f'Manager-Session-{number}', number=number, expect=0, source='backfill')
    finally:
        store.close()
    hub_fixture.bind()


class FakeHost:
    def __init__(self, *, down=0, registered=False):
        self.calls, self.down, self.registered = [], down, registered
        self.records = {}

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == 'health':
            if self.down:
                self.down -= 1
                raise ConnectionRefusedError('host socket refused')
            return {'protocol_version': 1}
        if method == 'launch':
            if self.registered or params['native_uuid'] in self.records:
                from claude_headless.errors import EXECUTION_EXISTS, error_object
                raise ReaderError(409, 'refused', 'UUID already registered; explicit resume required',
                                  error=error_object(EXECUTION_EXISTS, 'UUID already registered; explicit resume required'))
            record = {'execution_id': 'cc-' + params['native_uuid'], 'native_uuid': params['native_uuid'],
                      'generation': 1, 'role': params['role'], 'state': 'initializing', 'owner': 'host',
                      'cwd': params['cwd']}
            self.records[params['native_uuid']] = record
            return record
        if method == 'state':
            uuid = params['execution_id'][3:]
            return self.records.get(uuid) or {'execution_id': params['execution_id'], 'native_uuid': uuid,
                                              'generation': 1, 'role': 'Manager', 'state': 'ready'}
        raise AssertionError('unexpected host method ' + method)


def fake_run_launch(names, seen):
    """The launcher's exact launch request (role Manager, resume false, default CWD), no prompt I/O."""
    def run(client, args):
        seen.append({'name_at_launch': names.get(args.uuid),
                     'manager_session_at_launch': names.manager_session(args.uuid),
                     'args': vars(args)})
        labels = launch_labels({'drifted': []}, getattr(args, 'manager_session', None))
        record = client.call('launch', **build_launch_params(
            'COMPOSED MANAGER PROMPT', native_uuid=args.uuid, cwd=args.cwd or MANAGER_CWD,
            model=args.model, effort=args.effort, labels=labels))
        return {'status': 'launch_requested', 'sent': False, 'warnings': [], 'record': record}
    return run


def interleaved_writes(case, path, first, second):
    """Pause the first publish while the second instance must wait on the same flock."""
    ready, release, attempted = threading.Event(), threading.Event(), threading.Event()
    errors = []
    replace = os.replace

    def pause(source, target):
        if threading.current_thread().name == 'mark-first' and Path(target) == path:
            ready.set()
            if not release.wait(5):
                raise AssertionError('first publish was not released')
        return replace(source, target)

    def work(change, signal=False):
        if signal:
            attempted.set()
        try:
            change()
        except BaseException as error:
            errors.append(error)

    one = threading.Thread(target=work, args=(first,), name='mark-first')
    two = threading.Thread(target=work, args=(second, True), name='mark-second')
    with patch.object(os, 'replace', side_effect=pause):
        try:
            one.start()
            case.assertTrue(ready.wait(5), repr(errors))
            two.start()
            case.assertTrue(attempted.wait(5))
            two.join(.2)
            blocked = two.is_alive()
        finally:
            release.set()
            one.join(5)
            if two.ident is not None:
                two.join(5)
    case.assertTrue(blocked, 'second writer did not wait for the first read/publish')
    case.assertFalse(one.is_alive() or two.is_alive())
    case.assertEqual(errors, [])


class LibraryStores(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = self.root / 'history.json'
        config.write_text(json.dumps({key: str(self.root / value) for key, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        env = patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        env.start()
        self.addCleanup(env.stop)

    def test_nm3_first_messages_home_lock_and_unreadable_write(self):
        from oc_history_settings import load
        settings, messages = load(), FirstMessages()
        self.assertEqual(messages.path, Path(settings.mark_path('first_messages')))
        self.assertEqual(messages.lock_path, Path(settings.mark_lock('first_messages')))
        messages.set({'manager': 'Saved'})
        before, read_text = messages.path.read_bytes(), Path.read_text

        def denied(path, *args, **kwargs):
            if path == messages.path:
                raise PermissionError('denied')
            return read_text(path, *args, **kwargs)

        with patch.object(Path, 'read_text', denied):
            self.assertEqual(messages.get()['manager'], DEFAULT_FIRST_MESSAGES['manager'])
            with self.assertRaises(PermissionError):
                messages.set({'subSession': 'Changed'})
        self.assertEqual(messages.path.read_bytes(), before)

    def test_nm4_first_messages_interleaved_instances_keep_both_changes(self):
        path = self.root / 'messages.json'
        first, second = FirstMessages(path), FirstMessages(path)
        interleaved_writes(self, path, lambda: first.set({'manager': 'First'}),
                           lambda: second.set({'subSession': 'Second'}))
        self.assertEqual(first.get()['manager'], 'First')
        self.assertEqual(first.get()['subSession'], 'Second')

    def test_first_message_mutations_preserve_damaged_bytes(self):
        """FirstMessages still owns its Library file: a strict mutation keeps the exact damaged bytes aside."""
        messages = FirstMessages(self.root / 'broken-messages.json')
        messages.path.write_bytes(b'{broken')
        messages.set({'manager': 'New'})
        self.assertEqual(next(self.root.glob('broken-messages.json.unreadable-*')).read_bytes(), b'{broken')

    def test_nm6_first_messages_preserve_copy_failure_propagates_and_display_is_fail_soft(self):
        for copy_error in (PermissionError, FileNotFoundError):
            with self.subTest(copy_error=copy_error.__name__):
                path = self.root / f'messages-{copy_error.__name__}.json'
                messages = FirstMessages(path)
                before = b'{broken'
                path.write_bytes(before)
                self.assertEqual(messages.get()['manager'], DEFAULT_FIRST_MESSAGES['manager'])
                self.assertEqual(list(path.parent.glob(path.name + '.unreadable-*')), [])
                read_bytes = Path.read_bytes

                def refuse(target, *args, **kwargs):
                    if target == path:
                        raise copy_error('copy denied')
                    return read_bytes(target, *args, **kwargs)

                with patch.object(Path, 'read_bytes', refuse):
                    with self.assertRaises(copy_error):
                        messages.set({'manager': 'Changed'})
                self.assertEqual(read_bytes(path), before)
                self.assertEqual(list(path.parent.glob(path.name + '.unreadable-*')), [])
                messages.set({'manager': 'Changed'})  # The opposite control copies the exact bytes.
                saved = list(path.parent.glob(path.name + '.unreadable-*'))
                self.assertEqual((len(saved), saved[0].read_bytes()), (1, before))
                self.assertEqual(messages.get()['manager'], 'Changed')


class NamesAndDefaults(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # A Library path a caller still passes: `SessionNames` accepts it and never reads or writes it.
        self.legacy_path = Path(self.temp.name) / 'state' / 'session-names.json'

    def tearDown(self):
        self.temp.cleanup()

    def test_names_are_durable_validated_and_shared_through_the_engine_store(self):
        names = SessionNames(self.legacy_path)
        self.assertIsNone(names.get(NEW))
        self.assertEqual(names.set(NEW, '  Manager-Session-183  '), 'Manager-Session-183')
        self.assertEqual(SessionNames(self.legacy_path).get(NEW), 'Manager-Session-183')
        # Two instances share the one engine store: each sees the other's committed change, and no file is made.
        other = SessionNames()
        other.set(OLD, 'Second')
        self.assertEqual(names.all(), {NEW: 'Manager-Session-183', OLD: 'Second'})
        other.forget(NEW)
        self.assertEqual(names.all(), {OLD: 'Second'})
        self.assertFalse(self.legacy_path.exists())
        for bad in ('', ' ', 'x' * 81, 'tab\tname', 'line\nbreak'):
            with self.assertRaises(ValueError):
                names.set(OLD, bad)
        with self.assertRaises(ValueError):
            names.set('not-a-uuid', 'Manager-Session-9')

    def test_typed_manager_session_is_stored_preserved_across_renames_and_never_parsed_from_names(self):
        names = SessionNames(self.legacy_path)
        names.set(OLD, 'Manager-Session-999')  # display name only, no typed stamp
        self.assertIsNone(names.manager_session(OLD))
        self.assertEqual(names.manager_sessions(), {})
        names.set(NEW, 'Manager-Session-364', manager_session='0364')
        self.assertEqual(names.manager_session(NEW), '364')
        self.assertEqual(SessionNames(self.legacy_path).manager_sessions(), {NEW: '364'})
        # Sidebar rename preserves the typed manager_session stamp.
        names.set(NEW, 'Custom topic title')
        self.assertEqual((names.get(NEW), names.manager_session(NEW)), ('Custom topic title', '364'))
        # Forgetting the display name preserves the typed manager_session stamp.
        names.forget(NEW)
        self.assertIsNone(names.get(NEW))
        self.assertEqual(SessionNames(self.legacy_path).manager_session(NEW), '364')
        # Direct set_manager_session updates or clears without disturbing an existing display name.
        names.set(OLD, 'Keep me')
        self.assertEqual(names.set_manager_session(OLD, '364-A'), '364-a')
        self.assertEqual((names.get(OLD), names.manager_session(OLD)), ('Keep me', '364-a'))
        self.assertIsNone(names.set_manager_session(OLD, None))
        self.assertEqual((names.get(OLD), names.manager_session(OLD)), ('Keep me', None))

    def test_next_name_is_one_above_the_highest_known_session(self):
        config = Path(self.temp.name) / '.oc_config.json'
        config.write_text(json.dumps({'manager_session': '182'}))
        # W4-A: the number comes from Room's primary standing holder; the retired .oc_config.json pointer is never
        # read, so with no holder the default is 1 even while that file still says 182.
        self.assertEqual(next_session_name([], [], config), 'Manager-Session-1')
        self.assertEqual(next_session_name([], [], Path(self.temp.name) / 'missing.json'), 'Manager-Session-1')
        # Room's primary holder -182 is the one source; typed stamps only raise it further.
        seed_primary_holder(182)
        self.assertEqual(next_session_name([], [], config), 'Manager-Session-183')
        # Free-text names and transcript labels are never regex-parsed; only typed stamps count.
        self.assertEqual(next_session_name(['Manager-Session-183'], ['Manager-Session-190-a'], config), 'Manager-Session-183')
        self.assertEqual(next_session_name([], [], config, stamped=['183']), 'Manager-Session-184')
        self.assertEqual(next_session_name([], [], config, stamped=['190']), 'Manager-Session-191')

    def test_first_messages_default_to_dans_opener_save_privately_and_restore(self):
        store = FirstMessages(Path(self.temp.name) / 'state' / 'first-messages.json')
        got = store.get()
        self.assertEqual((got['manager'], got['subSession']), (DEFAULT_FIRST_MESSAGES['manager'], DEFAULT_FIRST_MESSAGES['subSession']))
        self.assertEqual(got['custom'], {'manager': False, 'subSession': False})
        self.assertTrue(got['manager'].startswith('Greetings! Please node.read the description of this Anchor Dock:'))
        self.assertTrue(got['manager'].endswith("then this is going to be Manager-Session-{N}."))
        self.assertIn('sub-session {N}-{letter} of Manager-Session-{N}. You are a sub-session: read [ap:M8T0EO] first', got['subSession'])
        self.assertIn('oc.sh session sub --parent {N} --letter {letter}', got['subSession'])
        self.assertTrue(got['subSession'].endswith('\n\nReason for this sub-session: '))
        saved = store.set({'manager': 'Hi {N}'})
        self.assertEqual((saved['manager'], saved['custom']['manager']), ('Hi {N}', True))
        self.assertEqual(saved['subSession'], DEFAULT_FIRST_MESSAGES['subSession'])
        self.assertEqual(FirstMessages(store.path).get()['manager'], 'Hi {N}')  # durable, read by every page
        self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)
        for restore in ('', '   ', DEFAULT_FIRST_MESSAGES['manager']):
            store.set({'manager': 'Hi {N}'})
            self.assertEqual(store.set({'manager': restore})['custom']['manager'], False, repr(restore[:10]))
        for bad in ({}, {'other': 'x'}, {'manager': 5}, {'manager': 'x' * (claude_launch.FIRST_MESSAGE_LIMIT + 1)}):
            with self.assertRaises(ValueError):
                store.set(bad)
        store.path.write_text('{not json')
        self.assertEqual(store.get()['manager'], DEFAULT_FIRST_MESSAGES['manager'])  # a damaged file reads as the defaults


class LaunchObserverBudgetTests(unittest.TestCase):
    def assert_observer_budget(self, budget=None):
        calls = []

        class RecordingTransport:
            def call(self, method, *, reader_deadline=None, **params):
                # Like PaneHostClient, a missing per-call deadline defaults to 12 s;
                # a transport.reader_deadline attribute deliberately has no effect.
                deadline = reader_deadline if reader_deadline is not None else claude_launch.time.monotonic() + 12
                calls.append((method, deadline, params))
                return {'inert': True}

        transport = RecordingTransport()
        with patch('claude_live.PaneHostClient', return_value=transport), \
                patch.object(claude_launch.time, 'monotonic', return_value=1000):
            client = claude_launch.PaneLaunchClient() if budget is None else claude_launch.PaneLaunchClient(budget)
            for method in ('health', 'launch', 'state', 'launch'):
                self.assertEqual(client.call(method, native_uuid=NEW), {'inert': True})
        launch_budget = 120.0 if budget is None else budget
        self.assertEqual(calls, [(method, 1000 + (launch_budget if method == 'launch' else 12),
                                 {'native_uuid': NEW}) for method in ('health', 'launch', 'state', 'launch')])
        self.assertNotIn('reader_deadline', transport.__dict__)

    def test_lb1_launch_uses_120_seconds_and_other_methods_use_12(self):
        self.assert_observer_budget()

    def test_lb1_launch_uses_its_custom_budget_per_call(self):
        self.assert_observer_budget(45.5)


class JoiningHost(FakeHost):
    """A host someone else owns: down until the wait laps run out, and joined rather than started."""

    def __init__(self, *, owned=(), **fields):
        super().__init__(**fields)
        self.owned, self.laps = list(owned), 0

    def host_owned(self):
        return self.owned.pop(0) if self.owned else False

    def wait_host(self):
        self.laps += 1


class LaunchJoin(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.names, self.seen, self.starts = SessionNames(self.root / 'names.json'), [], []

    def launch(self, host, **fields):
        return launch_manager(native_uuid=NEW, name='Manager-Session-9', model='claude-opus-5-5', effort='xhigh',
                              names=self.names, client=host, start_host=lambda: self.starts.append(1),
                              run_launch=fake_run_launch(self.names, self.seen), sleep=lambda _: None, **fields)

    def test_a_recorded_or_locked_owner_is_joined_and_never_started(self):
        host = JoiningHost(down=3, owned=[True, True, True])
        result = self.launch(host)
        self.assertEqual((self.starts, host.laps), ([], 3))
        self.assertEqual((result['uuid'], result['hostStarted'], len(self.seen)), (NEW, False, 1))
        self.assertEqual(self.seen[0]['name_at_launch'], 'Manager-Session-9')

    def test_a_cold_host_nobody_owns_starts_once(self):
        host = JoiningHost(down=1, owned=[False])
        result = self.launch(host)
        self.assertEqual((self.starts, host.laps, result['hostStarted']), ([1], 0, True))

    def test_owner_gone_during_the_wait_falls_to_the_cold_start(self):
        host = JoiningHost(down=2, owned=[True, False])
        result = self.launch(host)
        self.assertEqual((self.starts, host.laps, result['hostStarted']), ([1], 1, True))

    def test_a_start_that_loses_to_an_owner_joins_it(self):
        host = JoiningHost(down=1, owned=[False, True])
        starts = []

        def lost():
            starts.append(1)
            raise RuntimeError('native UUID already owned (owner lock held)')

        result = launch_manager(native_uuid=NEW, name='Lost', model='claude-opus-5-5', effort='xhigh', names=self.names,
                                client=host, start_host=lost, run_launch=fake_run_launch(self.names, self.seen),
                                sleep=lambda _: None)
        self.assertEqual((starts, host.laps, result['hostStarted']), ([1], 1, False))

    def test_a_launch_that_never_connected_rejoins_with_its_uuid(self):
        from claude_headless.client import HostNotSent

        class GapBeforeLaunch(JoiningHost):
            gap = True

            def call(self, method, **params):
                if method == 'launch' and self.gap:
                    self.gap = False
                    raise HostNotSent(ConnectionRefusedError(111, 'refused'))
                return super().call(method, **params)

        host = GapBeforeLaunch()
        result = self.launch(host)
        self.assertEqual((result['uuid'], result['alreadyLaunched'], len(host.records)), (NEW, False, 1))
        self.assertEqual(len(self.seen), 2)

    def test_a_live_host_shut_by_a_transition_is_waited_out(self):
        class Shut(JoiningHost):
            refusals = 2

            def call(self, method, **params):
                if method == 'launch' and self.refusals:
                    self.refusals -= 1
                    from claude_headless.errors import TRANSITION_IN_PROGRESS, error_object
                    raise ReaderError(409, 'refused', 'Claude account/host transition in progress; retry after it settles',
                                      error=error_object(TRANSITION_IN_PROGRESS,
                                                         'Claude account/host transition in progress; retry after it settles'))
                return super().call(method, **params)

        pauses = []
        host = Shut()
        result = launch_manager(native_uuid=NEW, name='Shut', model='claude-opus-5-5', effort='xhigh', names=self.names,
                                client=host, start_host=None, run_launch=fake_run_launch(self.names, self.seen),
                                sleep=pauses.append)
        self.assertEqual(pauses, [claude_launch.HOST_TRANSITION_PAUSE_SECONDS] * 2)
        self.assertEqual((result['uuid'], len(host.records)), (NEW, 1))

    def test_a_join_holds_no_launch_lock(self):
        release, waiting = threading.Event(), threading.Event()

        class Parked(JoiningHost):
            def wait_host(self):
                waiting.set()
                release.wait(5)
                super().wait_host()

        host, outcome = Parked(down=1, owned=[True]), {}
        thread = threading.Thread(target=lambda: outcome.update(self.launch(host)), daemon=True)
        thread.start()
        self.assertTrue(waiting.wait(5))
        self.assertTrue(claude_launch._launch_lock.acquire(blocking=False))
        claude_launch._launch_lock.release()
        release.set()
        thread.join(5)
        self.assertEqual(outcome['uuid'], NEW)


class RealHostOwnership(unittest.TestCase):
    """The pane's own client over a scratch state root, lock and socket: only the file evidence is real."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'host.sock'
        self.client = claude_launch.PaneLaunchClient(socket_path=self.path, state_root=self.root)
        self.names, self.seen, self.starts = SessionNames(self.root / 'names.json'), [], []

    def host(self):
        def launched(params):
            return {'execution_id': 'cc-' + params['native_uuid'], 'native_uuid': params['native_uuid'], 'generation': 1,
                    'role': params['role'], 'state': 'initializing', 'owner': 'host'}

        host = ScratchHost(self.path, answers={'launch': launched}).start()
        self.addCleanup(lambda: host.server.fileno() != -1 and host.stop())
        return host

    def launch(self, start_host):
        return launch_manager(native_uuid=NEW, name='Real', model='claude-opus-5-5', effort='xhigh', names=self.names,
                              client=self.client, start_host=start_host,
                              run_launch=fake_run_launch(self.names, self.seen))

    def journal(self, transition):
        with sqlite3.connect(self.root / 'host.sqlite3') as db:
            db.execute('CREATE TABLE IF NOT EXISTS observer_recoveries (sid TEXT, rid TEXT, body TEXT)')
            db.execute('DELETE FROM observer_recoveries')
            db.execute('INSERT INTO observer_recoveries VALUES (?, ?, ?)',
                       ('', 'op', json.dumps({'operation_id': 'op', 'transition': transition})))

    def test_ownership_evidence(self):
        self.assertFalse(self.client.host_owned())
        fd = os.open(self.root / 'host.lock', os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertTrue(self.client.host_owned())
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertFalse(self.client.host_owned())
        self.journal({'host_stop_intended': True, 'service': {}, 'request': {}})
        self.assertTrue(self.client.host_owned())
        self.journal({'host_stop_intended': True, 'service': {'state': 'ready'}, 'request': {}})
        self.assertFalse(self.client.host_owned())
        (self.root / 'host.sqlite3').write_bytes(b'not a database')
        self.assertTrue(self.client.host_owned())

    def test_a_live_lock_owner_is_joined_over_the_real_socket(self):
        fd = os.open(self.root / 'host.lock', os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        result = {}
        thread = threading.Thread(target=lambda: result.update(self.launch(lambda: self.starts.append(1))), daemon=True)
        thread.start()
        thread.join(.4)
        self.assertTrue(thread.is_alive())
        host = self.host()
        fcntl.flock(fd, fcntl.LOCK_UN)
        thread.join(10)
        self.assertEqual((result['uuid'], self.starts, host.count('launch')), (NEW, [], 1))

    def test_a_recorded_transition_is_joined_over_the_real_socket(self):
        self.journal({'host_stop_intended': True, 'service': {}, 'request': {}})
        result = {}
        thread = threading.Thread(target=lambda: result.update(self.launch(lambda: self.starts.append(1))), daemon=True)
        thread.start()
        thread.join(.4)
        self.assertTrue(thread.is_alive())
        host = self.host()
        thread.join(10)
        self.assertEqual((result['uuid'], self.starts, host.count('launch')), (NEW, [], 1))

    def test_genuinely_cold_starts_exactly_once(self):
        hosts = []
        result = self.launch(lambda: (self.starts.append(1), hosts.append(self.host())))
        self.assertEqual((result['hostStarted'], self.starts, hosts[0].count('launch')), (True, [1], 1))


class LaunchFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.names = SessionNames(Path(self.temp.name) / 'names.json')

    def tearDown(self):
        self.temp.cleanup()

    def launch(self, host, **fields):
        seen = []
        values = dict(native_uuid=NEW, name='Manager-Session-183', model='claude-opus-5-5', effort='high')
        values.update(fields)
        result = launch_manager(names=self.names, client=host, run_launch=fake_run_launch(self.names, seen),
                                start_host=fields.pop('start_host', None) or self.starter, sleep=lambda s: None,
                                **{k: v for k, v in values.items() if k != 'start_host'})
        return result, seen

    def starter(self):
        self.started = getattr(self, 'started', 0) + 1

    def test_one_fresh_named_manager_launch_never_touches_another_session(self):
        host = FakeHost()
        result, seen = self.launch(host)
        launches = [p for m, p in host.calls if m == 'launch']
        self.assertEqual(len(launches), 1)
        # every Manager also carries its lifetime class (E7O4O0 §3.1, U05 Job 2)
        self.assertEqual(launches[0], build_launch_params('COMPOSED MANAGER PROMPT', native_uuid=NEW,
            cwd=MANAGER_CWD, model='claude-opus-5-5', effort='high',
            labels={'kind': 'manager', 'lifetime_class': 'manager', 'accounting_owner': 'manager'}))
        self.assertEqual((launches[0]['role'], launches[0]['resume']), ('Manager', False))
        self.assertEqual(seen[0]['name_at_launch'], 'Manager-Session-183')  # named before the launch
        self.assertEqual(result['executionId'], 'cc-' + NEW)
        self.assertEqual((result['name'], result['sent'], result['hostStarted']), ('Manager-Session-183', False, False))
        self.assertTrue(all(m in ('health', 'launch') for m, _ in host.calls))
        self.assertFalse(any(p.get('native_uuid') == OLD or p.get('execution_id') == 'cc-' + OLD for _, p in host.calls))

    def test_a_repeated_request_answers_the_first_launch_never_a_second_process(self):
        host = FakeHost()
        self.launch(host)
        again, _ = self.launch(host)
        self.assertTrue(again['alreadyLaunched'])
        self.assertEqual(len(host.records), 1)

    def test_a_stopped_host_is_started_first(self):
        host = FakeHost(down=2)
        result, _ = self.launch(host)
        self.assertEqual(self.started, 1)
        self.assertTrue(result['hostStarted'])
        self.assertEqual([m for m, _ in host.calls].count('launch'), 1)

    def test_a_host_that_cannot_start_launches_nothing_and_says_so(self):
        host = FakeHost(down=1)

        def broken():
            raise RuntimeError('claude_host.py start failed (exit 1): endpoint owned')
        with self.assertRaises(ReaderError) as caught:
            self.launch(host, start_host=broken)
        self.assertEqual(caught.exception.code, 502)
        self.assertIn('endpoint owned', str(caught.exception))
        self.assertNotIn('launch', [m for m, _ in host.calls])

    def test_bad_names_models_and_uuids_refuse_before_any_host_call(self):
        for fields in ({'name': ''}, {'name': 'a\nb'}, {'model': 'gpt-5'}, {'model': 'claude-opus-5-5[1m]'},
                       {'effort': 'turbo'}, {'native_uuid': NEW.upper()}, {'native_uuid': 'abc'}):
            host = FakeHost()
            with self.assertRaises(ReaderError) as caught:
                self.launch(host, **fields)
            self.assertEqual(caught.exception.code, 400, fields)
            self.assertEqual(host.calls, [], fields)

    def test_one_launch_at_a_time(self):
        host = FakeHost()
        claude_launch._launch_lock.acquire()
        try:
            with self.assertRaises(ReaderError) as caught:
                self.launch(host)
            self.assertEqual(caught.exception.code, 409)
        finally:
            claude_launch._launch_lock.release()
        self.assertEqual(host.calls, [])


class LaunchRoutes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.names = SessionNames(Path(self.temp.name) / 'names.json')
        self.host = FakeHost()
        self.reader = ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.temp.name}]), self.host, names=self.names)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.httpd.claude_launch_client = self.host
        self.httpd.claude_host_starter = lambda: None
        self.seen = []
        self.httpd.claude_run_launch = fake_run_launch(self.names, self.seen)
        self.httpd.first_messages = FirstMessages(Path(self.temp.name) / 'first-messages.json')
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()
        self.temp.cleanup()

    def request(self, route, method='GET', data=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        extra = dict(headers or {})
        if data is not None:
            data = json.dumps(data).encode()
            extra.setdefault('Content-Type', 'application/json')
        connection.request(method, route, body=data, headers=extra)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        return response.status, body

    def body(self, **fields):
        return {'schemaVersion': 1, 'backend': 'claude', 'nativeUuid': NEW, 'name': 'Manager-Session-183',
                'model': 'claude-opus-5-5', 'effort': 'high', **fields}

    def test_defaults_and_a_named_launch_show_up_as_the_row_title(self):
        status, defaults = self.request('/api/claude/launch-defaults')
        self.assertEqual(status, 200, defaults)
        self.assertEqual((defaults['model'], defaults['effort']), ('claude-opus-5-5', 'xhigh'))
        self.assertLess(defaults['models'].index('claude-fable-5-1'), defaults['models'].index('claude-fable-5-2'))
        self.assertTrue(defaults['name'].startswith('Manager-Session-'))
        status, body = self.request('/api/claude/launch-manager', 'POST', self.body())
        self.assertEqual(status, 200, body)
        self.assertEqual((body['uuid'], body['name'], body['sent']), (NEW, 'Manager-Session-183', False))
        # The route's new default never overrides an explicit choice in the launch request.
        self.assertEqual(next(args for method, args in self.host.calls if method == 'launch')['effort'], 'high')
        state = self.reader._call('state', execution_id='cc-' + NEW)
        self.assertEqual(self.reader._label(state), 'Manager-Session-183')
        self.assertEqual(self.reader._inventory_record(state)['sessionLabel'], 'Manager-Session-183')

    def test_launch_route_stamps_typed_manager_session_in_host_labels_and_session_names(self):
        self.names.set(OLD, 'Prior Manager', manager_session='363')
        status, defaults = self.request('/api/claude/launch-defaults')
        self.assertEqual(status, 200, defaults)
        self.assertEqual((defaults['name'], defaults['managerSession']), ('Manager-Session-364', '364'))
        status, body = self.request('/api/claude/launch-manager', 'POST',
                                    self.body(name='Manager-Session-364', managerSession='364'))
        self.assertEqual(status, 200, body)
        self.assertEqual(body['managerSession'], '364')
        launch_params = next(args for method, args in self.host.calls if method == 'launch')
        # every Manager also carries its lifetime class (E7O4O0 §3.1, U05 Job 2)
        self.assertEqual(launch_params['labels'], {'kind': 'manager', 'manager_session': '364',
                                                  'lifetime_class': 'manager', 'accounting_owner': 'manager'})
        self.assertEqual(self.names.manager_session(NEW), '364')
        self.assertEqual(self.seen[-1]['manager_session_at_launch'], '364')
        # Sidebar rename through /api/claude/rename preserves the typed stamp.
        status, _ = self.request('/api/claude/rename', 'POST',
                                 {'schemaVersion': 1, 'backend': 'claude', 'uuid': NEW, 'name': 'Renamed 364'})
        self.assertEqual(status, 200)
        self.assertEqual((self.names.get(NEW), self.names.manager_session(NEW)), ('Renamed 364', '364'))

    def test_the_route_accepts_no_paths_prompts_or_extra_fields(self):
        for body in (self.body(cwd='/tmp'), self.body(system_prompt='x'), self.body(schemaVersion=2),
                     {k: v for k, v in self.body().items() if k != 'name'}):
            status, reply = self.request('/api/claude/launch-manager', 'POST', body)
            self.assertEqual(status, 400, reply)
        status, _ = self.request('/api/claude/launch-manager', 'GET')
        self.assertEqual(status, 403)
        status, _ = self.request('/api/claude/launch-manager', 'POST', self.body(), {'Origin': 'http://evil.example'})
        self.assertEqual(status, 403)
        self.assertNotIn('launch', [m for m, _ in self.host.calls])

    def test_the_first_messages_route_reads_and_saves_one_shared_copy(self):
        status, got = self.request('/api/claude/first-messages')
        self.assertEqual(status, 200, got)
        self.assertEqual((got['schemaVersion'], got['backend'], got['manager']), (1, 'claude', DEFAULT_FIRST_MESSAGES['manager']))
        status, got = self.request('/api/claude/first-messages', 'POST', {'schemaVersion': 1, 'backend': 'claude', 'subSession': 'Sub {N}-{letter}'})
        self.assertEqual((status, got['subSession'], got['custom']['subSession']), (200, 'Sub {N}-{letter}', True), got)
        self.assertEqual(self.request('/api/claude/first-messages')[1]['subSession'], 'Sub {N}-{letter}')
        for body in ({'schemaVersion': 1, 'backend': 'claude'}, {'schemaVersion': 1, 'backend': 'claude', 'prompt': 'x'},
                     {'schemaVersion': 2, 'backend': 'claude', 'manager': 'x'}, {'schemaVersion': 1, 'backend': 'claude', 'manager': 3}):
            self.assertEqual(self.request('/api/claude/first-messages', 'POST', body)[0], 400, body)
        self.assertEqual(self.request('/api/claude/first-messages?x=1')[0], 403)
        self.assertEqual(self.request('/api/claude/first-messages', 'POST', {'schemaVersion': 1, 'backend': 'claude', 'manager': 'x'},
                                      {'Origin': 'http://evil.example'})[0], 403)
        self.assertEqual(self.request('/api/claude/first-messages')[1]['manager'], DEFAULT_FIRST_MESSAGES['manager'])
        self.assertEqual(self.host.calls, [])  # config only: no host call, launch or Send


class ListingHost(FakeHost):
    """FakeHost plus the host inventory, so a fresh launch can be read back from the list."""
    def call(self, method, **params):
        if method == 'list':
            self.calls.append((method, params))
            return [dict(record) for record in self.records.values()]
        return super().call(method, **params)


class PhoneLaunchRoute(LaunchRoutes):
    """The phone's ＋ New Manager reaches the desktop's own routes under /m's remote-origin policy."""
    ORIGIN, AUTHORITY, LOGIN = 'https://pane.example.ts.net', 'pane.example.ts.net', 'dan@example.test'  # fixture only

    def setUp(self):
        super().setUp()
        self.host = ListingHost()
        self.reader.client = self.httpd.claude_launch_client = self.host

    def phone(self, **extra):
        return {'Host': self.AUTHORITY, 'Origin': self.ORIGIN, 'Tailscale-User-Login': self.LOGIN,
                'Sec-Fetch-Site': 'same-origin', **extra}

    def test_the_phone_origin_launches_through_the_desktop_route_and_lists_the_new_manager_before_any_message(self):
        # Remote OFF: the Serve origin is refused like every other guarded route, nothing launches.
        self.assertEqual(self.request('/api/claude/launch-defaults', headers=self.phone())[0], 403)
        self.assertEqual(self.request('/api/claude/launch-manager', 'POST', self.body(), self.phone())[0], 403)
        self.assertEqual(self.host.calls, [])
        config = Path(self.temp.name) / 'pane-remote.json'
        config.write_text(json.dumps({'origin': self.ORIGIN, 'login': self.LOGIN}), encoding='utf-8')
        self.httpd.remote_origin_policy = server.load_remote_policy(config)
        # Remote ON: the same policy as /m and its Send, wrong identity still refused.
        self.assertEqual(self.request('/api/claude/launch-manager', 'POST', self.body(),
                                      self.phone(**{'Tailscale-User-Login': 'someone@else.test'}))[0], 403)
        status, defaults = self.request('/api/claude/launch-defaults', headers=self.phone())
        self.assertEqual(status, 200, defaults)
        self.assertEqual((defaults['model'], defaults['effort']), ('claude-opus-5-5', 'xhigh'))
        self.assertTrue(defaults['name'].startswith('Manager-Session-'))
        status, body = self.request('/api/claude/launch-manager', 'POST', self.body(), self.phone())
        self.assertEqual(status, 200, body)
        self.assertEqual((body['executionId'], body['name'], body['sent']), ('cc-' + NEW, 'Manager-Session-183', False))
        self.assertEqual([m for m, _ in self.host.calls].count('launch'), 1)
        # The keeper indexes the launch before any message. The unified App list
        # consumes that canonical publication, never a native-only cold fallback.
        import time
        from engine.store import Store
        from engine.meta import Meta
        from engine.meta.feeds import (HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory,
                                       MemoryJournal, MemoryOpenCode, MemoryRecords)
        from app_room_hub import get_hub
        feed = MemoryClaude()
        now = time.time()
        feed.put({"id": "cc-" + NEW, "role": "Manager", "state": "ready", "busy": False,
                  "labels": {"kind": "manager", "title": "Manager-Session-183",
                             "manager_session": "183", "lifetime_class": "manager"},
                  "created": now, "recency": now})
        with Store.open() as store:
            meta = Meta(store, feeds={"claude": feed, "opencode": MemoryOpenCode(),
                                     "antigravity": HostAntigravity(MemoryAntigravity()),
                                     "history": MemoryHistory(), "journal": MemoryJournal(),
                                     "records": MemoryRecords()},
                        watched=lambda: set(), snapshot=lambda: ("fixture", []))
            assert meta.step(now)["errors"] == []
            event_id = int(store.read("SELECT MAX(id) AS head FROM engine_events")[0]["head"])
            from engine.meta import index
            indexed_row = index.session(store, "cc-" + NEW)
            event_rows = [dict(row) for row in store.read("SELECT id, kind, session FROM engine_events")]
            assert indexed_row is not None, (store.path, event_rows)
        self.reader.claude_list.hub.refresh_domain_sync(event_id)
        indexed = self.reader.claude_list.hub.snapshot().sessions_by_id.get("cc-" + NEW)
        assert indexed is not None and indexed["kind"] == "manager", (
            indexed, indexed_row, event_rows, self.reader.claude_list.hub.path,
            self.reader.claude_list.hub.snapshot().cursor)
        self.reader.claude_list.request_view("Manager")
        self.reader.claude_list.follow()
        # The phone can select and send to it without a transcript or first message.
        status, listed = self.request('/api/claude/sessions?role=Manager', headers=self.phone())
        self.assertEqual(status, 200, listed)
        selected = [r for r in listed['sessions'] if r['executionId'] == 'cc-' + NEW]
        assert selected, (listed, self.reader.claude_list._room_items, self.reader.claude_list.last_error)
        row, = selected
        self.assertEqual((row['source'], row['role'], row['uuid'], row['generation'], row['title']),
                         ('host', 'Manager', NEW, 1, 'Manager-Session-183'))
        self.assertTrue(row['targetRef'] and row['sessionRef'])
        self.assertEqual([s['label'] for s in row['scopes']], ['main'])


if __name__ == '__main__':
    unittest.main()
