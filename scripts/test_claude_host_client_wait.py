"""C4-L: real private sockets, connect-only waits, one semantic packet after lost replies."""
import errno
import json
import socket
import struct
import threading
import time
from pathlib import Path

import pytest

import oc_backend as B
import oc_claude as C
from claude_headless import client as IPC
from test_oc_claude import FakeHost, ForkStartClock, live, eid_of


class WireServer:
    """A private concurrent endpoint: capability refresh may precede an already connected packet."""
    def __init__(self, path, reply):
        self.path, self.reply, self.calls, self.errors = path, reply, [], []
        self.stop = threading.Event()
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.bind(str(path))
        self.socket.listen(16)
        self.socket.settimeout(.05)
        self.clients = []
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                connection, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            thread = threading.Thread(target=self.handle, args=(connection,), daemon=True)
            self.clients.append(thread)
            thread.start()

    def handle(self, connection):
        try:
            with connection:
                connection.settimeout(3)
                def exact(length):
                    body = bytearray()
                    while len(body) < length:
                        chunk = connection.recv(length - len(body))
                        if not chunk:
                            return None
                        body.extend(chunk)
                    return body
                header = exact(8)
                if header is None:
                    return
                request = json.loads(exact(struct.unpack('!Q', header)[0]))
                self.calls.append(request)
                response = self.reply(request['method'], request['params'])
                if response is not None:
                    body = json.dumps({'ok': True, 'result': response}).encode()
                    connection.sendall(struct.pack('!Q', len(body)) + body)
        except BaseException as error:
            self.errors.append(error)

    def close(self):
        self.stop.set()
        self.socket.close()
        self.thread.join(4)
        for thread in self.clients:
            thread.join(4)
        self.path.unlink(missing_ok=True)
        assert not self.errors, self.errors


HEALTH = {'protocol_version': 1, 'seat_interface': 1, 'implemented': ['send', 'steer', 'receipt']}


def test_required_connect_wait_has_no_elapsed_cutoff_and_reports_five_then_thirty(monkeypatch):
    clock, attempts, notices = ForkStartClock(), [], []
    class Connection:
        closed = False
        def connect(self, path):
            if clock() < 131:
                raise OSError(errno.ENOENT if len(attempts) % 2 else errno.ECONNREFUSED, 'gap')
        def close(self):
            self.closed = True
    def factory(*args):
        result = Connection()
        attempts.append(result)
        return result
    monkeypatch.setattr(IPC.socket, 'socket', factory)
    connection, gap = IPC.connect_host_socket('/private/host.sock', wait=True, clock=clock,
        sleep=clock.sleep, on_wait=lambda path, elapsed: notices.append(elapsed))
    assert gap and connection is attempts[-1] and not connection.closed
    assert all(item.closed for item in attempts[:-1])
    assert notices == [5, 35, 65, 95, 125] and clock() == 131


@pytest.mark.parametrize('number', [errno.ENOENT, errno.ECONNREFUSED, errno.EACCES, errno.ECONNRESET])
def test_fast_connect_is_one_not_sent_attempt_and_non_gap_errors_never_retry(monkeypatch, number):
    attempts = []
    class Connection:
        def connect(self, path):
            attempts.append(path)
            raise OSError(number, 'no connection')
        def close(self):
            attempts.append('closed')
    monkeypatch.setattr(IPC.socket, 'socket', lambda *args: Connection())
    with pytest.raises(IPC.HostNotSent) as error:
        IPC.connect_host_socket('/private/host.sock', wait=number not in (errno.ENOENT, errno.ECONNREFUSED))
    assert error.value.cause.errno == number and attempts == ['/private/host.sock', 'closed']


def test_ctrl_c_ends_only_the_connect_wait(tmp_path):
    def interrupt(_):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        IPC.connect_host_socket(tmp_path / 'missing.sock', wait=True, sleep=interrupt)


def test_required_operator_call_preserves_call_only_adapters_and_selects_the_existing_raw_transport(tmp_path):
    calls = []
    class PaneAdapter:
        def call(self, method, **params):
            calls.append((method, params))
            return {'owned': 'pane'}
    assert IPC.required_call(PaneAdapter(), 'launch', native_uuid='same-id') == {'owned': 'pane'}
    assert calls == [('launch', {'native_uuid': 'same-id'})]  # transport policy never leaks to host params
    client = IPC.Client(tmp_path / 'unused.sock')
    client.request = lambda method, **params: calls.append((method, params)) or {'owned': 'raw'}
    assert IPC.required_call(client, 'launch', native_uuid='same-id') == {'owned': 'raw'}
    assert calls[-1] == ('launch', {'connect_wait': True, 'native_uuid': 'same-id'})


@pytest.mark.parametrize('reply', [{}, {'ok': True}, {'ok': False}, {'ok': 1, 'result': 'x'}, []])
def test_malformed_reply_never_becomes_a_definite_no_effect_refusal(reply):
    with pytest.raises(IPC.HostReplyLost, match='invalid host envelope'):
        IPC.unpack(reply)


def test_even_enoent_after_a_possible_write_is_lost_not_unsent(tmp_path, monkeypatch):
    class Connection:
        def connect(self, path):
            pass
        def sendall(self, packet):
            # A partial write can fail with any OSError subclass. Its class must not
            # accidentally put it back through the connect retry or 'nothing sent'.
            raise FileNotFoundError(errno.ENOENT, 'failed after partial write')
        def close(self):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.close()
    monkeypatch.setattr(IPC.socket, 'socket', lambda *args: Connection())
    with pytest.raises(B.SeatError) as error:
        B.HostConnection(tmp_path / 'h.sock').call('send', mid='one-original-id')
    assert error.value.lost and error.value.exit_code == B.EXIT_UNKNOWN


def test_healthy_connection_has_only_existing_health_check_and_no_transport_params(tmp_path):
    server = WireServer(tmp_path / 'h.sock', lambda method, params: HEALTH if method == 'health' else params)
    try:
        host = B.connect(server.path)
        assert host.call('state', execution_id='cc-test') == {'execution_id': 'cc-test'}
        assert host.call('state', execution_id='cc-test', wait=False) == {'execution_id': 'cc-test'}
        assert [r['method'] for r in server.calls] == ['health', 'state', 'state']
    finally:
        server.close()


def test_health_refresh_after_gap_precedes_the_one_command(tmp_path):
    path, opened = tmp_path / 'h.sock', []
    host = B.HostConnection(path, wait=True)
    host.health = {'protocol_version': 1, 'implemented': []}
    def start():
        opened.append(WireServer(path, lambda method, params: HEALTH if method == 'health' else {'sent': True}))
    timer = threading.Timer(.03, start)
    timer.start()
    try:
        assert host.call('send', mid='same-id') == {'sent': True}
        assert host.health == HEALTH
        assert [r['method'] for r in opened[0].calls] == ['health', 'send']
    finally:
        timer.join(2)
        for server in opened:
            server.close()


@pytest.mark.parametrize('lost_launch,lost_send', [(False, False), (True, False), (False, True)])
def test_start_waits_through_gap_and_recovers_exact_uuid_or_receipt_without_replay(tmp_path, lost_launch, lost_send):
    path, opened, rows, receipts, frames = tmp_path / 'h.sock', [], {}, {}, []
    def reply(method, params):
        if method == 'health':
            return HEALTH
        if method == 'launch':
            eid = 'cc-' + params['native_uuid']
            rows[eid] = live(execution_id=eid, native_uuid=params['native_uuid'])
            return None if lost_launch else rows[eid]
        if method == 'state':
            return rows[params['execution_id']]
        if method == 'send':
            frames.append(dict(params))  # stand-in native user frame, not an IPC attempt count
            receipt = {'message_uuid': params['mid'], 'acknowledged': True, 'completed': False, 'durable': True}
            receipts[params['mid']] = receipt
            return None if lost_send else receipt
        if method == 'receipt':
            return receipts.get(params['message_uuid'])
        raise AssertionError(method)
    timer = threading.Timer(.03, lambda: opened.append(WireServer(path, reply)))
    timer.start()
    try:
        host = B.connect(path)
        result = C.start(model='claude-opus-5-5', effort='high', role='worker', cwd=str(tmp_path),
                         system_prompt='SYSTEM', prompt='one instruction', host=host, enforce_quota=False,
                         out=lambda line: None)
        assert result['acknowledged'] and len(frames) == 1
        assert frames[0]['mid'] == result['message_uuid']
        methods = [r['method'] for r in opened[0].calls]
        assert methods.count('launch') == methods.count('send') == 1
        if not lost_launch and not lost_send:
            assert methods == ['health', 'launch', 'state', 'send']
    finally:
        timer.join(2)
        for server in opened:
            server.close()


def test_steer_lost_after_native_write_reads_same_receipt_once(tmp_path):
    frames, receipt = [], {}
    def reply(method, params):
        if method == 'health':
            return HEALTH
        if method == 'steer':
            frames.append(params)
            receipt.update(message_uuid=params['mid'], acknowledged=True, delivered=True)
            return None
        assert method == 'receipt' and params['message_uuid'] == receipt['message_uuid']
        return receipt
    server = WireServer(tmp_path / 'h.sock', reply)
    try:
        result = C.steer(B.connect(server.path), eid_of(), 1, 'steer once', out=lambda line: None)
        assert result['delivered'] and len(frames) == 1
        assert [r['method'] for r in server.calls].count('steer') == 1
    finally:
        server.close()


def test_real_host_lost_send_reply_and_socket_gap_leave_exactly_one_native_user_frame(tmp_path):
    from test_oc_claude import ThreadHost
    native = ThreadHost(tmp_path)
    path, servers, timers, dropped = tmp_path / 'proxy.sock', [], [], []
    upstream = IPC.Client(native.host.socket_path)
    def reply(method, params):
        answer = upstream.call(method, **params)
        if method == 'send' and not dropped:
            dropped.append(params['mid'])
            old = servers[-1]
            old.stop.set()
            old.socket.close()
            path.unlink()
            timer = threading.Timer(.05, lambda: servers.append(WireServer(path, reply)))
            timers.append(timer)
            timer.start()
            return None  # the REAL host accepted/wrote; this downstream reply is actually lost
        return answer
    servers.append(WireServer(path, reply))
    try:
        host = B.connect(path)
        result = C.start(model='claude-haiku-5-5', effort='low', system_prompt='fixture', prompt='one native frame',
                         role='worker', cwd=str(tmp_path), host=host, enforce_quota=False, poll=.02,
                         out=lambda line: None)
        assert result['acknowledged'] and dropped == [result['message_uuid']]
        row = host.call('state', execution_id=result['execution_id'])
        frames = [json.loads(line) for line in (Path(row['run_dir']) / 'stdin.bin').read_bytes().splitlines()]
        users = [frame for frame in frames if frame.get('type') == 'user']
        assert len(users) == 1 and users[0]['uuid'] == result['message_uuid']
        assert users[0]['message']['content'] == 'one native frame'
        assert sum(request['method'] == 'send' for server in servers for request in server.calls) == 1
    finally:
        for timer in timers:
            timer.join(2)
        for server in reversed(servers):
            server.close()
        native.stop()


@pytest.mark.parametrize('operation', [C.deliver, C.steer])
@pytest.mark.parametrize('gap_to_end', [False, True])
def test_accepted_ack_watch_retains_receipt_through_gap_with_its_original_budget(tmp_path, operation, gap_to_end):
    host, clock, lines = FakeHost(tmp_path, live()), ForkStartClock(), []
    host.auto_ack = host.deliver_steers = False
    original = host.m_receipt
    polls = []
    def receipt(**params):
        polls.append(clock())
        if gap_to_end or len(polls) == 1:
            raise B.SeatError('host restart gap', B.EXIT_NO_HOST)
        host.auto_ack = host.deliver_steers = True
        return original(**params)
    host.m_receipt = receipt
    result = operation(host, eid_of(), 1, 'one', budget=3, poll=1, sleep=clock.sleep, clock=clock, out=lines.append)
    assert clock() <= 3 and len(host.sent + host.steered) == 1
    assert result['message_uuid'] and bool(result.get('acknowledged')) != gap_to_end
    assert any('UNKNOWN' in line and 'retained' in line for line in lines)


def test_ready_gap_is_pending_and_fixed_background_fork_still_needs_no_startup_turn(tmp_path):
    host, clock = FakeHost(tmp_path, live(labels={'fork_mode': 'background'}, fork_notice={'state': 'on'})), ForkStartClock()
    host.fail['state'] = B.SeatError('host gap', B.EXIT_NO_HOST)
    result = C.wait_ready(host, eid_of(), fork_start=True, budget=10, clock=clock, sleep=clock.sleep)
    assert result['state'] == 'ready' and clock() == .5
    assert not host.sent and not result.get('last_result_cursor')


def test_fork_readiness_gap_never_writes_the_failure_marker(tmp_path):
    host, clock = FakeHost(tmp_path, live()), ForkStartClock()
    def absent(**params):
        raise B.SeatError('host gap', B.EXIT_NO_HOST)
    host.m_state = absent
    with pytest.raises(B.SeatError) as error:
        C._start_manager_fork_input(host, eid_of(), 'one', ready_budget=2, ack_budget=1,
                                   out=lambda line: None, poll=.5, sleep=clock.sleep, clock=clock)
    assert error.value.exit_code == B.EXIT_UNKNOWN
    assert not C._fork_input_failure(host, eid_of()).exists() and not host.sent


def test_wait_observer_on_missing_host_keeps_max_and_says_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(tmp_path / 'missing.sock'))
    lines, clock = [], ForkStartClock()
    assert C.wait(eid_of(), max_s=2, poll=.5, clock=clock, sleep=clock.sleep, out=lines.append) == B.EXIT_UNKNOWN
    assert clock() == 2 and 'UNKNOWN' in lines[-1] and 'Never treat it as done' in lines[-1]
