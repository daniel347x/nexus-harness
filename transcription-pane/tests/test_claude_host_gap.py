"""A host restart gap on real scratch Unix sockets: required Send and control wait, observers do not.

The scratch host speaks the host's framing on a temporary socket and can come up late or drop a
reply. No production socket, process, store or inference.
"""
import scratch_settings
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_live as live
from claude_headless.client import HostNotSent
from claude_reader import ClaudeReader, ReaderError

NATIVE = '12345678-1234-4234-8234-123456789abc'
EX = 'cc-' + NATIVE
MID = '11111111-1111-4111-8111-111111111111'
RID = '22222222-2222-4222-8222-222222222222'


class ScratchHost:
    """One real listening socket with the host's frames; effects land even when a reply is lost."""

    def __init__(self, path, *, record=None, receipts=None, lose=(), hold=(), on_request=None, answers=None,
                 unavailable=(), refuse=None):
        self.path, self.lose, self.hold = str(path), list(lose), set(hold)
        # Answered once each, before the request has any effect: the core's ReaderUnavailable (its
        # Reader gone or full, nothing run) and other error replies, {method: (error, message)}.
        self.unavailable, self.refuse = list(unavailable), dict(refuse or {})
        self.record = record or {'execution_id': EX, 'native_uuid': NATIVE, 'role': 'Manager', 'generation': 1,
                                 'initialized': True, 'owner': 'host', 'state': 'ready'}
        self.receipts = {} if receipts is None else receipts
        self.requests, self.on_request, self.answers = [], on_request, answers or {}
        self.released = threading.Event()
        self.server = self.thread = None

    def start(self):
        self.server = socket.socket(socket.AF_UNIX)
        if os.path.exists(self.path):
            os.unlink(self.path)
        self.server.bind(self.path)
        self.server.listen(16)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.released.set()
        self.server.shutdown(socket.SHUT_RDWR)
        self.server.close()
        self.thread.join(5)
        os.unlink(self.path)

    def exact(self, connection, length):
        data = b''
        while len(data) < length:
            chunk = connection.recv(length - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                head = self.exact(connection, 8)
                if head is None:
                    continue  # a connect-only wait sent nothing
                request = json.loads(self.exact(connection, struct.unpack('!Q', head)[0]))
                method, params = request['method'], request['params']
                self.requests.append((method, params))
                if self.on_request:
                    self.on_request(method)
                refusal = (('ReaderUnavailable', 'busy') if method in self.unavailable else
                           self.refuse.pop(method, None))
                if refusal is not None:
                    if method in self.unavailable:
                        self.unavailable.remove(method)
                    body = json.dumps({'ok': False, 'error': refusal[0], 'message': refusal[1]}).encode()
                    connection.sendall(struct.pack('!Q', len(body)) + body)
                    continue
                result = self.apply(method, params)
                if method in self.hold:
                    self.released.wait(10)
                    continue
                if method in self.lose:
                    self.lose.remove(method)
                    continue
                body = json.dumps({'ok': True, 'result': result}).encode()
                connection.sendall(struct.pack('!Q', len(body)) + body)

    def apply(self, method, params):
        if method in self.answers:
            return self.answers[method](params)
        if method in ('state', 'reconnect'):
            return self.record
        if method == 'health':
            return {'protocol_version': 1}
        if method == 'receipt':
            return self.receipts.get(params['message_uuid'])
        if method in ('send', 'steer'):
            return self.receipts.setdefault(params['mid'], {
                'execution_id': params['execution_id'], 'generation': params['generation'], 'durable': True,
                'original': params['original'], 'submitted': params['submitted'], 'status': 'pending'})
        if method == 'begin_control':
            return {'generation': params['generation'], 'request_id': params['request_id'], 'state': 'pending'}
        if method == 'resolve_incident':
            return {'disposition': params['disposition']}
        raise AssertionError('unexpected host method ' + method)

    def count(self, *methods):
        return sum(method in methods for method, _ in self.requests)


class Lap:
    """One operation on its own thread, so the test can stand in the gap beside it."""

    def __init__(self, operation):
        self.value = self.error = None
        self.thread = threading.Thread(target=self.run, args=(operation,), daemon=True)
        self.thread.start()

    def run(self, operation):
        try:
            self.value = operation()
        except BaseException as error:  # noqa: BLE001 - reported to the test
            self.error = error

    def finish(self):
        self.thread.join(10)
        if self.thread.is_alive():
            raise AssertionError('operation still waiting')
        if self.error is not None:
            raise self.error
        return self.value


class GapCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'host.sock'
        self.reader = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(self.path),
                                        command_client=live.PaneManagerClient(self.path))
        self.reader.claude_list.autostart = False
        self.addCleanup(self.reader.claude_list.close)
        self.target = self.reader._ref('target', (EX, 1))
        self.hosts = []

    def host(self, **fields):
        host = ScratchHost(self.path, **fields).start()
        self.hosts.append(host)
        self.addCleanup(lambda: host.server.fileno() != -1 and host.stop())
        return host

    def send(self, steer=False):
        return self.reader.manager_operation('send', self.target, EX, 1, messageUuid=MID, original='hello',
                                             submitted='hello', **({'steer': True} if steer else {}))

    def stale_socket(self):
        """A dead host's file: connect answers ECONNREFUSED rather than ENOENT."""
        left = socket.socket(socket.AF_UNIX)
        left.bind(str(self.path))
        left.close()

    def assert_waiting(self, lap):
        lap.thread.join(.4)
        self.assertTrue(lap.thread.is_alive(), 'required operation gave up in the gap')


class RequiredCallers(GapCase):
    def test_send_waits_with_no_host_then_lands_exactly_once(self):
        for gap in ('absent', 'refused'):
            with self.subTest(gap=gap):
                if gap == 'refused':
                    self.stale_socket()
                lap = Lap(self.send)
                self.assert_waiting(lap)
                host = self.host()
                self.assertEqual(lap.finish()['status'], 'accepted')
                self.assertEqual(host.count('send'), 1)
                self.assertEqual([p['mid'] for m, p in host.requests if m == 'send'], [MID])
                host.stop()

    def test_steer_waits_and_goes_out_as_one_steer_with_its_id(self):
        lap = Lap(lambda: self.send(steer=True))
        self.assert_waiting(lap)
        host = self.host()
        self.assertEqual(lap.finish()['receipt']['durable'], True)
        self.assertEqual((host.count('steer'), host.count('send')), (1, 0))

    def test_the_wait_holds_no_lane_so_receipts_answer_during_it(self):
        lap = Lap(self.send)
        self.assert_waiting(lap)
        receipt = Lap(lambda: self.reader.manager_operation('receipt', self.target, EX, 1, messageUuid=MID))
        receipt.thread.join(2)
        lane_free = not receipt.thread.is_alive()
        self.assertTrue(lap.thread.is_alive())
        self.host()
        lap.finish()
        self.assertTrue(lane_free, 'a receipt read queued behind the waiting Send')
        self.assertEqual((receipt.error.code, receipt.error.status), (502, 'read-failure'))

    def test_a_gap_longer_than_any_observer_budget_still_lands(self):
        now, offset = time.monotonic, [0]
        host = ScratchHost(self.path)
        self.hosts.append(host)
        self.addCleanup(lambda: host.server.fileno() != -1 and host.stop())

        class LongGap(live.PaneManagerClient):
            def wait_for_host(self, *, deadline=None):
                offset[0] += 3600
                host.start()
                super().wait_for_host(deadline=deadline)

        self.reader.command_client = LongGap(self.path)
        with patch.object(live.time, 'monotonic', lambda: now() + offset[0]):
            self.assertEqual(self.send()['status'], 'accepted')
        self.assertEqual(host.count('send'), 1)

    def test_host_lost_between_preflight_and_send_waits_again_with_the_same_id(self):
        host = self.host()
        real = live.PaneManagerClient.call
        attempts = []

        def not_sent_once(client, method, **params):
            attempts.append(method)
            if len(attempts) == 1:
                raise HostNotSent(ConnectionRefusedError(111, 'refused'))
            return real(client, method, **params)

        with patch.object(self.reader.command_client, 'call', not_sent_once.__get__(self.reader.command_client)), \
                patch.object(live.ClaudeFacade, '_client_call', staticmethod(
                    lambda client, method, *, deadline=None, **params:
                    client.call(method, reader_deadline=deadline, **params))):
            self.assertEqual(self.send()['status'], 'accepted')
        self.assertEqual(attempts, ['send', 'send'])
        self.assertEqual(host.count('send'), 1)

    def test_a_dropped_preflight_read_runs_the_preflight_again_and_sends_once(self):
        host = self.host(lose=['state'])
        self.assertEqual(self.send()['status'], 'accepted')
        self.assertEqual((host.count('state') >= 2, host.count('send')), (True, 1))

    def test_control_reconnect_and_disposition_wait_with_their_ids(self):
        record = {'execution_id': EX, 'native_uuid': NATIVE, 'role': 'Manager', 'generation': 1,
                  'initialized': True, 'owner': 'host', 'state': 'ready', 'pending_escalations': ['incident-1']}
        operations = {
            'begin_control': lambda: self.reader.manager_operation(
                'control', self.target, EX, 1, requestId=RID, operation='interrupt', reason='stop'),
            'reconnect': lambda: self.reader.reconnect(self.target, EX, 1),
            'resolve_incident': lambda: self.reader.manager_operation(
                'resolve-incident', self.target, EX, 1, incidentId='incident-1', disposition='handled')}
        for method, operation in operations.items():
            with self.subTest(method=method):
                lap = Lap(operation)
                self.assert_waiting(lap)
                host = self.host(record=record)
                lap.finish()
                self.assertEqual(host.count(method), 1)
                host.stop()
        self.assertEqual(self.hosts[0].requests[-1][1]['request_id'], RID)


class PossibleSend(GapCase):
    def test_lost_reply_is_uncertain_and_only_the_original_receipt_answers(self):
        host = self.host(lose=['send'])
        with self.assertRaises(ReaderError) as caught:
            self.send()
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'uncertain'))
        self.assertEqual(host.count('send'), 1)
        receipts = host.receipts
        host.stop()
        successor = self.host(receipts=receipts)
        receipt = self.reader.manager_operation('receipt', self.target, EX, 1, messageUuid=MID)
        self.assertEqual(receipt['receipt']['original'], 'hello')
        self.assertEqual(self.send()['status'], 'accepted')  # the browser's same UUID finds its receipt
        self.assertEqual(successor.count('send'), 0)

    def test_a_receipt_the_successor_withheld_is_not_accepted_and_one_it_cannot_vouch_for_stays_uncertain(self):
        """Item 108: the restarted host marks a never-written Send ``withheld`` (nothing reached the agent) and the one it
        may have been writing ``uncertain``. The facade says so plainly: withheld is neither accepted nor uncertain, also
        while the session still carries the storage failure that withheld it; uncertain stays accepted and uncertain; an
        ordinary receipt reads as before. The browser's same UUID finds that receipt; nothing is sent."""
        failed = {'execution_id': EX, 'native_uuid': NATIVE, 'role': 'Manager', 'generation': 1, 'initialized': True,
                  'owner': 'host', 'state': 'ready', 'infrastructure_error': 'stdin journal write failed'}
        for status, record, flags in (('withheld', None, (False, True, False)), ('withheld', failed, (False, True, False)),
                                      ('uncertain', None, (True, False, True)), ('accepted', None, (True, False, False))):
            with self.subTest(status=status, infrastructure_error=record is not None):
                receipt = {'execution_id': EX, 'generation': 1, 'message_uuid': MID, 'durable': True, 'original': 'hello',
                           'submitted': 'hello', 'written': False, 'status': status,
                           **({'withheld': True} if status == 'withheld' else {})}
                host = self.host(receipts={MID: receipt}, **({'record': record} if record else {}))
                try:
                    answers = [self.reader.manager_operation('receipt', self.target, EX, 1, messageUuid=MID)]
                    if record is None:
                        answers.append(self.send())
                    for answer in answers:
                        got = answer['receipt']
                        self.assertEqual((got['accepted'], got.get('withheld', False), got['uncertain']), flags)
                        self.assertEqual(got['status'], status)
                    self.assertEqual(host.count('send', 'steer'), 0)
                finally:
                    host.stop()

    def test_control_reply_lost_is_uncertain_and_never_reissued(self):
        host = self.host(lose=['begin_control'])
        with self.assertRaises(ReaderError) as caught:
            self.reader.manager_operation('control', self.target, EX, 1, requestId=RID, operation='interrupt',
                                          reason='stop')
        self.assertEqual(caught.exception.status, 'uncertain')
        self.assertEqual(host.count('begin_control'), 1)

    def test_reply_past_the_observer_budget_is_pending_not_cancelled_or_repeated(self):
        host = self.host(hold=['send'])
        self.addCleanup(host.released.set)
        self.reader._deadline = time.monotonic() + .5  # the existing seam for this operation's 12 s observer
        started = time.monotonic()
        with self.assertRaises(ReaderError) as caught:
            self.send()
        self.assertEqual(caught.exception.code, 502)
        self.assertIn('the App did not answer in 12 s', str(caught.exception))
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(host.count('send'), 1)


class Observers(GapCase):
    def test_reads_fail_fast_and_never_wait(self):
        for action, fields in (('state', {}), ('receipt', {'messageUuid': MID}),
                               ('control-receipt', {'requestId': RID})):
            with self.subTest(action=action), \
                    patch.object(live.PaneHostClient, 'wait_for_host', side_effect=AssertionError('observer waited')):
                started = time.monotonic()
                with self.assertRaises(ReaderError) as caught:
                    self.reader.manager_operation(action, self.target, EX, 1, **fields)
                self.assertEqual((caught.exception.code, caught.exception.status), (502, 'read-failure'))
                self.assertLess(time.monotonic() - started, 1)

    def test_plain_read_call_is_one_connect_attempt_and_says_not_sent(self):
        real = live.connect_host_socket
        with patch.object(live, 'connect_host_socket', side_effect=real) as connect:
            with self.assertRaises(HostNotSent):
                live.PaneHostClient(self.path).call('health')
        self.assertEqual(connect.call_count, 1)
        self.assertFalse(connect.call_args.kwargs.get('wait'))


ROW = {'execution_id': EX, 'native_uuid': NATIVE, 'role': 'Manager', 'generation': 1, 'initialized': True,
       'owner': 'host', 'state': 'ready', 'summary': True, 'labels': {'title': 'Manager-Session-1'}}


class ReaderUnavailableCases(GapCase):
    """The core's ReaderUnavailable (contract §6: its Reader gone or its queue full) is a host gap."""

    def test_inventory_reads_answer_unavailable_then_rows_never_an_empty_list(self):
        page = {'records': [ROW], 'cursor': None, 'has_more': False}
        for mode in ('live', 'Manager'):
            with self.subTest(read=mode):
                host = self.host(unavailable=['list'], answers={'list': lambda params: page})
                reader = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(self.path))
                reader.claude_list.autostart = False
                try:
                    reader.claude_list.request_view(mode)
                    with patch.object(live.PaneHostClient, 'wait_for_host', side_effect=AssertionError('observer waited')):
                        reader.claude_list.follow()
                        with self.assertRaises(ReaderError) as caught:
                            reader.sessions(**({'live': True} if mode == 'live' else {'role': 'Manager'}))
                    self.assertEqual((caught.exception.code, caught.exception.status), (502, 'read-failure'))
                    reader.claude_list.follow()
                    read = lambda: reader.sessions(**({'live': True} if mode == 'live' else {'role': 'Manager'}))['sessions']
                    self.assertEqual([r['executionId'] for r in read()], [EX])
                    self.assertEqual(host.count('list'), 3)  # failed Manager fill, then Manager and week
                    read()
                    self.assertEqual(host.count('list'), 3, 'requests never start another host read')
                finally:
                    reader.claude_list.close()
                    host.stop()

    def test_exact_non_list_consumers_keep_their_own_bounded_reader_gap(self):
        page = {'records': [ROW], 'cursor': None, 'has_more': False}
        host = self.host(unavailable=['list'], answers={'list': lambda params: page})
        with self.assertRaises(ReaderError) as caught:
            self.reader._inventory_call('list', execution_ids=[EX], summary=True)
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'read-failure'))
        rows = self.reader._inventory_call('list', execution_ids=[EX], summary=True)
        self.assertEqual([r['execution_id'] for r in rows], [EX])
        self.assertEqual(host.count('list'), 2)

    def test_required_send_and_control_wait_it_out_and_act_once_with_their_ids(self):
        for refused in ('state', 'receipt'):
            with self.subTest(refused=refused):
                host = self.host(unavailable=[refused])
                self.assertEqual(self.send()['status'], 'accepted')
                self.assertEqual([p['mid'] for m, p in host.requests if m == 'send'], [MID])
                methods = [m for m, _ in host.requests]
                second = methods[methods.index(refused) + 1:]
                self.assertLess(second.index('receipt'), second.index('send'))  # receipt first, on the second lap
                host.stop()
        host = self.host(unavailable=['state'])
        self.reader.manager_operation('control', self.target, EX, 1, requestId=RID, operation='interrupt', reason='stop')
        self.assertEqual([p['request_id'] for m, p in host.requests if m == 'begin_control'], [RID])

    def test_it_never_reads_as_no_receipt_so_a_landed_send_is_not_sent_again(self):
        landed = {MID: {'execution_id': EX, 'generation': 1, 'durable': True, 'original': 'hello',
                        'submitted': 'hello', 'status': 'pending'}}
        host = self.host(receipts=landed, unavailable=['receipt'])
        reply = self.send()  # the browser's retry of a Send whose reply was lost
        self.assertEqual((reply['status'], reply['receipt']['original']), ('accepted', 'hello'))
        self.assertEqual((host.count('receipt'), host.count('send', 'steer')), (2, 0))

    def test_other_refusals_keep_their_mapping(self):
        cases = {('ReaderUnavailable', 'busy'): (live.HostGap, 502, 'read-failure'),
                 ('ValueError', 'unknown exact execution ID'): (ReaderError, 409, 'refused'),
                 ('HostError', 'invalid or stale list cursor'): (ReaderError, 409, 'gap'),
                 ('KeyError', 'boom'): (ReaderError, 502, 'read-failure')}
        for (error, message), (kind, code, status) in cases.items():
            with self.subTest(error=error):
                host = self.host(refuse={'list': (error, message)})
                with self.assertRaises(ReaderError) as caught:
                    live.PaneHostClient(self.path).call('list')
                self.assertIs(type(caught.exception), kind)
                self.assertEqual((caught.exception.code, caught.exception.status), (code, status))
                host.stop()
        host = self.host(refuse={'receipt': ('ValueError', 'refused for a reason')})
        with self.assertRaises(ReaderError) as caught:
            self.send()  # a refusal is not a gap: no wait, no Send
        self.assertEqual((caught.exception.status, host.count('send')), ('refused', 0))


OTHER = '33333333-3333-4333-8333-333333333333'
ENDED = {'execution_id': EX, 'native_uuid': NATIVE, 'role': 'Manager', 'generation': 1, 'initialized': True,
         'owner': 'gone', 'state': 'exited', 'cwd': '/fixture/work', 'summary': True}
SUCCESSOR = {'execution_id': 'cc-' + OTHER, 'native_uuid': OTHER, 'role': 'Manager', 'generation': 1,
             'initialized': True, 'owner': 'host', 'state': 'ready', 'cwd': '/fixture/work',
             'label': 'Manager-Session-9', 'summary': True}


class SuccessorCannotSay(GapCase):
    """The Manager snapshot stays known through every host state; only its first fill cannot say [ap:XQDG8S]."""

    CANNOT = ('The App is still reading its Manager list, so the live Manager cannot be named yet; '
              'the list refreshes automatically.')
    NONE = 'No live Manager in this workspace is ready yet; the list refreshes automatically.'

    def test_successor_metadata_uses_the_last_good_manager_snapshot_without_host_list_reads(self):
        def page(*rows):
            return lambda params: {'records': [dict(row) for row in rows], 'cursor': None, 'has_more': False}
        named = 'The live Manager is Manager-Session-9.'
        cases = [('before first fill', None, False, self.CANNOT, False),
                 ('filled with none ready', 'ok', False, self.NONE, False)]
        cases += [(state, state, True, named, True) for state in ('ok', 'not-answering', 'filling', 'stalled')]
        for name, state, include_successor, words, has_successor in cases:
            with self.subTest(case=name):
                host = self.host(record=dict(ENDED), answers={'list': page(
                    ENDED, *([SUCCESSOR] if include_successor else []))})
                reader = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(self.path),
                                          command_client=live.PaneManagerClient(self.path))
                reader.claude_list.autostart = False
                archive = reader._ref('archive', (EX, 1))
                try:
                    if state is not None:
                        reader.claude_list.follow()
                        reader.claude_list._state(state)
                    reads = (host.count('list'), host.count('health'))
                    info = reader.target_authority(targetRef=archive)['targetInfo']
                    with self.assertRaises(ReaderError) as caught:
                        reader.manager_operation('send', archive, EX, 1, messageUuid=MID, original='hello',
                                                 submitted='hello')
                    self.assertEqual((host.count('list'), host.count('health')), reads)
                finally:
                    reader.claude_list.close()
                    host.stop()
                self.assertEqual((caught.exception.code, caught.exception.status), (409, 'exit'))
                message = str(caught.exception)
                self.assertIn('This Manager has ended. ' + words, message)
                if words == self.CANNOT:
                    self.assertNotIn(self.NONE, message)
                    self.assertIs(info['successorUnknown'], True)
                else:
                    self.assertNotIn('successorUnknown', info)  # absent: today's targetInfo, key for key
                self.assertEqual(info['successor'] is not None, has_successor)
                if has_successor:
                    self.assertEqual(info['successor']['executionId'], 'cc-' + OTHER)
                self.assertEqual(host.count('send', 'steer'), 0)


class Transport(GapCase):
    def test_default_socket_stays_the_live_path_and_scratch_is_injected(self):
        self.assertEqual(live.PaneHostClient()._path(), f'/tmp/opencode/cc-{os.getuid()}/host.sock')
        self.assertEqual(live.PaneManagerClient(self.path)._path(), self.path)
        host = self.host()
        self.assertEqual(live.PaneHostClient(self.path).call('health'), {'protocol_version': 1})
        self.assertEqual(host.count('health'), 1)

    def test_a_connect_failure_no_wait_can_outlast_answers_not_sent(self):
        denied = HostNotSent(PermissionError(13, 'denied'))
        with patch.object(live, 'connect_host_socket', side_effect=denied):
            with self.assertRaises(ReaderError) as caught:
                self.send()
        self.assertEqual((caught.exception.code, caught.exception.status), (409, 'not-sent'))

    def test_an_injected_client_without_the_wait_keeps_its_read_failure(self):
        class Inert:
            def call(self, method, **params):
                raise ConnectionRefusedError(111, 'refused')

        reader = live.ClaudeFacade(ClaudeReader([]), Inert())
        target = reader._ref('target', (EX, 1))
        with self.assertRaises(ReaderError) as caught:
            reader.manager_operation('send', target, EX, 1, messageUuid=MID, original='a', submitted='a')
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'read-failure'))


if __name__ == '__main__':
    unittest.main()
