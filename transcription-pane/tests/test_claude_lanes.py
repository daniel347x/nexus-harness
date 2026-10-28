"""U4.4: operation-local observers and history-independent Manager controls; inert hosts only."""
import json
import struct
import threading
import time
import unittest
from unittest.mock import patch

from test_claude_live import EX
from test_claude_slow_host import SlowClock, seeded
from test_claude_rows_pane import CheckedClient
import claude_live as live
from claude_reader import ClaudeReader


class OperationStateTests(unittest.TestCase):
    def test_all_observer_fields_are_thread_local_and_leave_the_callers_override_alone(self):
        reader = live.ClaudeFacade(ClaudeReader([]), object())
        reader._deadline = float('inf')  # existing offline comparison-tool seam
        barrier = threading.Barrier(2)
        results, errors = [], []

        def observe(number):
            try:
                reader._deadline, reader._read_depth = number, number
                reader._row_reads, reader._rows_failed = {number: number}, {number}
                reader._row_origins, reader._frames = {number: number}, {str(number): b'frame'}
                reader._host_methods = frozenset({str(number)})
                barrier.wait(timeout=3)
                results.append((number, reader._deadline, reader._read_depth,
                    dict(reader._row_reads), set(reader._rows_failed), dict(reader._row_origins),
                    dict(reader._frames), reader._host_methods))
            except BaseException as error:
                errors.append(error)

        threads = [threading.Thread(target=observe, args=(n,)) for n in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=4)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [(n, n, n, {n: n}, {n}, {n: n},
            {str(n): b'frame'}, frozenset({str(n)})) for n in (1, 2)])
        self.assertEqual(reader._deadline, float('inf'))
        self.assertEqual((reader._read_depth, reader._row_reads, reader._rows_failed,
            reader._row_origins, reader._frames, reader._host_methods), (0, {}, set(), {}, {}, None))
        self.assertTrue(all(name not in reader.__dict__ for name in (
            '_deadline', '_read_depth', '_row_reads', '_rows_failed', '_row_origins', '_frames', '_host_methods')))

    def test_nested_operations_share_the_outer_staging_and_restore_it_on_error(self):
        reader = live.ClaudeFacade(ClaudeReader([]), object())
        reader._deadline = float('inf')

        @live.reader_operation
        def inner(owner):
            self.assertEqual(owner._read_depth, 2)
            self.assertEqual(owner._frames, {'one': b'raw'})
            self.assertEqual(owner._host_methods, frozenset({'raw_frames'}))
            owner._row_reads['nested'] = 'staged'
            raise ValueError('inert observation failure')

        @live.reader_operation
        def outer(owner):
            owner._frames['one'] = b'raw'
            owner._host_methods = frozenset({'raw_frames'})
            with self.assertRaisesRegex(ValueError, 'inert observation failure'):
                inner(owner)
            self.assertEqual(owner._read_depth, 1)
            self.assertEqual(owner._row_reads, {'nested': 'staged'})
            return {}

        outer(reader)
        self.assertEqual((reader._deadline, reader._read_depth, reader._frames,
            reader._host_methods, reader._row_reads), (float('inf'), 0, {}, None, {}))

    def test_transport_deadline_is_per_call_and_never_part_of_host_params(self):
        class InertSocket:
            def __init__(self):
                body = json.dumps({'ok': True, 'result': {'inert': True}}).encode()
                self.data = struct.pack('!Q', len(body)) + body
                self.sent, self.timeouts = b'', []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, path):
                pass  # Never connects, even though production chooses its fixed socket path.

            def sendall(self, data):
                self.sent = data

            def recv(self, length):
                data, self.data = self.data[:length], self.data[length:]
                return data

        client, connection = live.PaneHostClient(), InertSocket()
        with patch.object(live.socket, 'socket', return_value=connection):
            value = client.call('state', reader_deadline=time.monotonic() + 2, execution_id='inert')
        self.assertEqual(value, {'inert': True})
        self.assertEqual(json.loads(connection.sent[8:]), {'method': 'state', 'params': {'execution_id': 'inert'}})
        self.assertNotIn('reader_deadline', client.__dict__)
        self.assertTrue(all(0 < timeout <= 2 for timeout in connection.timeouts[1:]))

    def test_injected_adapters_receive_only_their_original_host_parameters(self):
        class Adapter(live.PaneHostClient):
            def call(self, method, **params):
                return method, params

        reader = live.ClaudeFacade(ClaudeReader([]), Adapter())
        reader._deadline = time.monotonic() + 3
        self.assertEqual(reader._call('state', execution_id='inert'), ('state', {'execution_id': 'inert'}))
        self.assertEqual(reader._command('send', mid='inert'), ('send', {'mid': 'inert'}))


class LaneTests(unittest.TestCase):
    def facade(self):
        host = seeded(SlowClock(), rows=3, per_call=0)
        host.record['pending_escalations'] = []
        reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(host))
        row = reader.sessions()['sessions'][0]
        return host, reader, row

    def test_history_lock_does_not_own_state_selection_or_host_validation(self):
        host, reader, row = self.facade()
        entered, release, answered = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def history():
            with reader.history.lock:
                entered.set()
                release.wait(3)

        def controls():
            try:
                reader.manager_operation('state', row['targetRef'], EX, 1)
                reader.target_authority(targetRef=row['targetRef'])
                reader.validate_target(row['targetRef'])
            except BaseException as error:
                errors.append(error)
            finally:
                answered.set()

        history_thread = threading.Thread(target=history)
        control_thread = threading.Thread(target=controls)
        history_thread.start()
        try:
            self.assertTrue(entered.wait(1))
            control_thread.start()
            self.assertTrue(answered.wait(.2), 'Manager state/selection/validation queued behind history')
            self.assertEqual(errors, [])
        finally:
            release.set()
            history_thread.join(4)
            if control_thread.ident is not None:
                control_thread.join(4)
        self.assertFalse(history_thread.is_alive() or control_thread.is_alive())

    def test_inventory_host_reads_hold_no_lane_and_all_host_reads_release_maps(self):
        host, reader, row = self.facade()
        original = host.call
        inventory = [True]
        observations = []

        def call(method, **params):
            locks = [reader.history.lock, reader.lock] if inventory[0] else []
            if hasattr(reader, 'maps_lock'):
                locks.append(reader.maps_lock)
            acquired = []

            def probe():
                for lock in locks:
                    available = lock.acquire(timeout=.05)
                    acquired.append(available)
                    if available:
                        lock.release()

            thread = threading.Thread(target=probe)
            thread.start()
            thread.join(1)
            observations.append((method, acquired))
            self.assertFalse(thread.is_alive())
            self.assertTrue(all(acquired), 'a host call held a lane/maps lock: ' + str(observations[-1]))
            return original(method, **params)

        host.call = call
        reader.sessions(role='Manager')  # includes _sessions' formerly locked health read
        inventory[0] = False
        page = reader.events(targetRef=row['targetRef'])
        reader.target_info(page)  # rechecks host state without taking either lane
        reader.target_authority(targetRef=row['targetRef'])
        reader.manager_operation('state', row['targetRef'], EX, 1)
        self.assertTrue(observations)


if __name__ == '__main__':
    unittest.main()
