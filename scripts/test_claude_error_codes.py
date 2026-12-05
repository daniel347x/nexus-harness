"""Contract C §1 (amended [ap:S1WYLR]) tests: Claude host error codes, wire decoder, readers, and live transition."""
import asyncio
import json
import socket
import struct
import sys
import threading
import types
from pathlib import Path
from unittest import mock

import pytest

SCRIPTS = Path(__file__).resolve().parent
PANE = SCRIPTS.parent / 'transcription-pane'
for entry in (str(SCRIPTS), str(PANE)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from claude_headless import accounts, catalog, client, controls, errors, host as host_mod, reader, restart
from claude_headless.catalog import QuestionRefused
from claude_headless.catalog.launch import LaunchRefused
from claude_headless.lexical import ReaderError
import oc_backend
import oc_claude
import oc_claude_view
import oc_doorbell
import oc_standing
import oc_steer
import oc_tripwire
import oc_usage


def _old_unpack(response):
    """Exact pre-L3a client.py:92-109 unpack, to prove running old waiters keep working against new host replies."""
    is_ru = (isinstance(response, dict) and response.get('ok') is False
             and response.get('error') == 'ReaderUnavailable'
             and set(response) <= {'ok', 'error', 'message'}
             and isinstance(response.get('message', ''), str))
    if (not isinstance(response, dict) or type(response.get('ok')) is not bool
            or (response['ok'] and 'result' not in response)
            or (not response['ok'] and not isinstance(response.get('error'), str))):
        raise client.HostReplyLost('IPC response lost: invalid host envelope')
    if is_ru:
        raise client.ReaderUnavailable(f"ReaderUnavailable: {response.get('message') or 'the read process is not running'}")
    if not response.get('ok'):
        raise client.HostError(f"{response.get('error')}: {response.get('message')}")
    return response['result']


def _old_pane_decode(reply):
    """Exact pre-L3a transcription-pane/claude_live.py:1013-1025 error branch."""
    assert not reply.get('ok')
    message = str(reply.get('message', 'host read refused'))
    if reply.get('error') == 'ReaderUnavailable':
        return ('HostGap', 502, 'read-failure', message)
    if reply.get('error') in ('ValueError', 'RuntimeError'):
        return ('ReaderError', 409, 'refused', message)
    status = 'gap' if 'cursor' in message or 'gap' in message else 'read-failure'
    return ('ReaderError', 409 if status == 'gap' else 502, status, message)


# -------------------------------------------------------------------------------- envelope, decoder & live transition

def test_failure_envelope_attaches_code_extra_and_keeps_legacy_wire_fields():
    err = errors.coded(ValueError('custom text'), errors.EXECUTION_NOT_FOUND)
    env = errors.failure_envelope(err)
    assert env == {'ok': False, 'error': 'ValueError', 'message': 'custom text', 'code': 'execution_not_found'}

    sb = host_mod.SendBusy('wake_due', 'wake pending')
    env_sb = errors.failure_envelope(sb)
    assert env_sb == {'ok': False, 'error': 'SendBusy', 'message': 'busy: wake_due: wake pending',
                      'code': 'send_busy', 'extra': {'reason': 'wake_due'}}

    lr = LaunchRefused('socket_busy: cc-111 still running', code=errors.SOCKET_BUSY, sessions=['cc-111'])
    env_lr = errors.failure_envelope(lr)
    assert env_lr == {'ok': False, 'error': 'LaunchRefused', 'message': 'socket_busy: cc-111 still running',
                      'code': 'socket_busy', 'extra': {'sessions': ['cc-111']}}

    qr = QuestionRefused('bad filter')
    assert errors.failure_envelope(qr) == {
        'ok': False, 'error': 'QuestionRefused', 'message': 'bad filter', 'code': 'question_refused',
    }

    # Non-public exception stays generic operation_failed and never leaks private detail/extra.
    secret = OSError('/private/secret/path')
    secret.code = 'should_not_leak'
    secret.extra = {'token': 'secret'}
    env_priv = errors.failure_envelope(secret)
    assert env_priv == {'ok': False, 'error': 'OSError',
                        'message': 'infrastructure failure; inspect state/private records',
                        'code': 'operation_failed'}


def test_reader_unavailable_wire_and_decoder_shapes():
    wire = reader.unavailable('busy')
    assert wire == {'ok': False, 'error': 'ReaderUnavailable', 'message': 'busy'}
    assert set(wire) == {'ok', 'error', 'message'}

    # All three valid forms decode to ReaderUnavailable with canonical code.
    for shape in (
        wire,
        {'ok': False, 'error': {'code': 'reader_unavailable', 'message': 'stopped'}},
        {'ok': False, 'error': 'ReaderUnavailable', 'message': 'restarting', 'code': 'reader_unavailable'},
    ):
        assert client.reader_unavailable(shape) is True
        with pytest.raises(client.ReaderUnavailable) as exc:
            client.unpack(shape)
        assert exc.value.code == errors.READER_UNAVAILABLE
        assert exc.value.error['code'] == errors.READER_UNAVAILABLE

    # Malformed shapes are never generalized into ReaderUnavailable.
    extra_key = {'ok': False, 'error': 'ReaderUnavailable', 'message': 'busy', 'bogus': 1}
    assert client.reader_unavailable(extra_key) is False
    with pytest.raises(client.HostError) as exc:
        client.unpack(extra_key)
    assert not isinstance(exc.value, client.ReaderUnavailable)
    assert exc.value.code == errors.OPERATION_FAILED

    malformed_dict = {'ok': False, 'error': {'code': 'reader_unavailable', 'message': 'busy'}, 'unexpected': 1}
    assert client.reader_unavailable(malformed_dict) is False
    with pytest.raises(client.HostReplyLost) as exc:
        client.unpack(malformed_dict)
    assert not isinstance(exc.value, client.ReaderUnavailable)


def test_unpack_handles_canonical_dict_additive_legacy_and_malformed():
    # Canonical Contract C dict error
    with pytest.raises(client.HostError) as exc:
        client.unpack({'ok': False, 'error': {'code': 'seat_cap', 'message': 'full', 'extra': {'sessions': ['cc-a']}}})
    assert exc.value.code == 'seat_cap'
    assert exc.value.extra == {'sessions': ['cc-a']}
    assert exc.value.error == {'code': 'seat_cap', 'message': 'full', 'extra': {'sessions': ['cc-a']}}

    # Additive Contract C §1 ([ap:S1WYLR]) error
    with pytest.raises(client.HostError) as exc:
        client.unpack({'ok': False, 'error': 'ValueError', 'message': 'reworded', 'code': 'execution_not_found'})
    assert exc.value.code == 'execution_not_found'
    assert str(exc.value) == 'ValueError: reworded'

    # Uncoded legacy host error -> generic operation_failed (no prose guessing)
    with pytest.raises(client.HostError) as exc:
        client.unpack({'ok': False, 'error': 'ValueError', 'message': 'unknown exact execution ID'})
    assert exc.value.code == 'operation_failed'

    # Malformed error payloads -> HostReplyLost
    for bad in (
        {'ok': False, 'error': 123, 'message': 'bad'},
        {'ok': False, 'error': {'message': 'missing code'}},
        {'ok': False, 'error': 'ValueError', 'message': 'ok', 'code': 42},
        {'ok': False, 'error': 'ValueError', 'message': 'ok', 'code': 'x', 'extra': 'not-dict'},
    ):
        with pytest.raises(client.HostReplyLost):
            client.unpack(bad)


def test_live_transition_old_waiters_and_old_app_survive_new_host_envelopes():
    # ReaderUnavailable keeps exact 3-key shape: old unpack retries it, old App raises HostGap.
    ru = reader.unavailable('the read process is not running')
    with pytest.raises(client.ReaderUnavailable):
        _old_unpack(ru)
    assert _old_pane_decode(ru) == ('HostGap', 502, 'read-failure', 'the read process is not running')

    # Ordinary coded ValueError / RuntimeError keep legacy error name + top-level message:
    # old unpack raises HostError (never HostReplyLost), old App keeps 409 refused + real text.
    for exc_obj, expected_text in (
        (errors.coded(ValueError('unknown exact execution ID'), errors.EXECUTION_NOT_FOUND), 'unknown exact execution ID'),
        (errors.coded(RuntimeError('Claude account/host transition in progress; retry after it settles'),
                      errors.TRANSITION_IN_PROGRESS), 'Claude account/host transition in progress; retry after it settles'),
        (errors.coded(RuntimeError('UUID already registered; explicit resume required'),
                      errors.EXECUTION_EXISTS), 'UUID already registered; explicit resume required'),
        (errors.coded(ValueError('unknown method'), errors.UNKNOWN_METHOD), 'unknown method'),
    ):
        wire = reader.envelope(exc_obj)
        with pytest.raises(client.HostError) as caught:
            _old_unpack(wire)
        assert not isinstance(caught.value, client.HostReplyLost)
        assert expected_text in str(caught.value)
        assert _old_pane_decode(wire) == ('ReaderError', 409, 'refused', expected_text)


# -------------------------------------------------------------------------------- oc_backend & client readers

def test_oc_backend_call_once_typed_send_busy_and_no_prose_lost_reply():
    class FakeClient:
        def __init__(self, err):
            self.err = err

        def call(self, method, **params):
            raise self.err

    # send_busy uses extra.reason, never parses the message.
    conn = oc_backend.HostConnection(Path('/tmp/fake.sock'),
        FakeClient(client.HostError('reworded busy text', code=errors.SEND_BUSY, extra={'reason': 'wake_due'})))
    with pytest.raises(oc_backend.SeatBusy) as caught:
        conn.call('send', wait=False)
    assert caught.value.code == errors.SEND_BUSY
    assert caught.value.reason == 'wake_due'

    # Uncoded "SendBusy: busy: own_turn: ..." is NOT turned into SeatBusy by text matching.
    conn_legacy = oc_backend.HostConnection(Path('/tmp/fake.sock'),
        FakeClient(client.HostError('SendBusy: busy: own_turn: working')))
    with pytest.raises(oc_backend.SeatError) as caught:
        conn_legacy.call('send', wait=False)
    assert not isinstance(caught.value, oc_backend.SeatBusy)
    assert caught.value.code == errors.OPERATION_FAILED

    # A HostError whose message contains "IPC response lost" is NOT transport loss (lost=False).
    conn_msg = oc_backend.HostConnection(Path('/tmp/fake.sock'),
        FakeClient(client.HostError('ValueError: prompt mentioned IPC response lost')))
    with pytest.raises(oc_backend.SeatError) as caught:
        conn_msg.call('send', wait=False)
    assert caught.value.lost is False
    assert caught.value.exit_code == oc_backend.EXIT_ERROR

    # Only HostReplyLost (or OSError) sets lost=True.
    conn_lost = oc_backend.HostConnection(Path('/tmp/fake.sock'),
        FakeClient(client.HostReplyLost('connection truncated')))
    with pytest.raises(oc_backend.SeatError) as caught:
        conn_lost.call('send', wait=False)
    assert caught.value.lost is True
    assert caught.value.exit_code == oc_backend.EXIT_UNKNOWN

    # ReaderUnavailable uses code/type, not str().startswith('ReaderUnavailable').
    conn_ru_text = oc_backend.HostConnection(Path('/tmp/fake.sock'),
        FakeClient(client.HostError('ReaderUnavailable: fake text only', code=errors.OPERATION_FAILED)))
    with pytest.raises(oc_backend.SeatError) as caught:
        conn_ru_text.call('list', wait=False)
    assert caught.value.exit_code == oc_backend.EXIT_ERROR

    conn_ru_code = oc_backend.HostConnection(Path('/tmp/fake.sock'),
        FakeClient(client.HostError('reworded gap', code=errors.READER_UNAVAILABLE)))
    with pytest.raises(oc_backend.SeatError) as caught:
        conn_ru_code.call('list', wait=False)
    assert caught.value.exit_code == oc_backend.EXIT_UNKNOWN


def test_client_ask_list_and_session_use_codes_not_words():
    # _ask: unknown_method / questions_not_ready -> _OLD_HOST despite reworded text
    for code in (errors.UNKNOWN_METHOD, errors.QUESTIONS_NOT_READY):
        def call_old(method, **params):
            raise client.HostError('totally reworded', code=code)
        assert client._ask(call_old, 'live') is client._OLD_HOST

    # _ask: uncoded legacy prose does NOT fall back
    def call_prose_only(method, **params):
        raise client.HostError('ValueError: unknown method')
    with pytest.raises(client.HostError):
        client._ask(call_prose_only, 'live')

    # _ask: question_refused raises QuestionRefused using error['message']
    def call_refused(method, **params):
        raise client.HostError('Wrapper: reworded', error={'code': errors.QUESTION_REFUSED, 'message': 'bad key', 'extra': {}})
    with pytest.raises(QuestionRefused, match='bad key'):
        client._ask(call_refused, 'inventory')

    # _list_requests: invalid_list_cursor restarts once despite reworded text
    calls = []
    def paged_call(method, **params):
        calls.append(params.get('cursor'))
        if len(calls) == 1:
            return {'records': [{'native_uuid': '1'}], 'cursor': 'c1', 'has_more': True}
        if len(calls) == 2:
            raise client.HostError('cursor expired (reworded)', code=errors.INVALID_LIST_CURSOR)
        return {'records': [{'native_uuid': '2'}], 'cursor': None, 'has_more': False}
    assert client.list_all(paged_call) == [{'native_uuid': '2'}]
    assert calls == [None, 'c1', None]

    # _list_requests: uncoded prose matching old words raises instead of restarting
    calls.clear()
    def paged_prose(method, **params):
        calls.append(params.get('cursor'))
        if len(calls) == 1:
            return {'records': [{'native_uuid': '1'}], 'cursor': 'c1', 'has_more': True}
        raise client.HostError('ValueError: invalid or stale list cursor')
    with pytest.raises(client.HostError):
        client.list_all(paged_prose)

    # ask_session: execution_not_found -> row None despite reworded message
    def old_host_missing(method, **params):
        if method == 'session':
            raise client.HostError('reworded', code=errors.UNKNOWN_METHOD)
        raise client.HostError('gone (reworded)', code=errors.EXECUTION_NOT_FOUND)
    assert client.ask_session(old_host_missing, 'cc-00000000-0000-0000-0000-000000000001')['row'] is None


def test_oc_claude_view_fault_rows_uses_question_refused_code():
    def host_refuses(method, **params):
        raise client.HostError('reworded refusal', error={'code': errors.QUESTION_REFUSED, 'message': 'not allowed', 'extra': {}})
    with pytest.raises(client.HostError):
        oc_claude_view.fault_rows(host_refuses)

    def old_host(method, **params):
        raise client.HostError('reworded old host', code=errors.UNKNOWN_METHOD)
    assert oc_claude_view.fault_rows(old_host) == []


def test_execution_not_found_readers_ignore_words_and_use_code():
    eid = 'cc-11111111-1111-1111-1111-111111111111'
    reworded = oc_backend.SeatError('totally reworded missing', code=errors.EXECUTION_NOT_FOUND)
    uncoded = oc_backend.SeatError('❌ Claude host state: ValueError: unknown exact execution ID')

    class DummyHost:
        socket_path = Path('/tmp/fake.sock')
        def __init__(self, err):
            self.err = err
        def call(self, method, **params):
            raise self.err

    # oc_backend.resolve_claude_id
    with pytest.raises(oc_backend.SeatError) as exc:
        oc_backend.resolve_claude_id(eid, DummyHost(reworded))
    assert exc.value.code == errors.EXECUTION_NOT_FOUND and 'no Claude session' in str(exc.value)
    with pytest.raises(oc_backend.SeatError) as exc:
        oc_backend.resolve_claude_id(eid, DummyHost(uncoded))
    assert 'no Claude session' not in str(exc.value)

    # oc_backend.resolve_claude_id prefix zero-match carries execution_not_found locally
    with pytest.raises(oc_backend.SeatError) as exc:
        oc_backend.resolve_claude_id('cc-11111111', DummyHost(reworded), records=[])
    assert exc.value.code == errors.EXECUTION_NOT_FOUND

    # oc_claude._turn_end
    assert oc_claude._turn_end(eid, host=DummyHost(reworded)).phase == 'gone'
    assert oc_claude._turn_end(eid, host=DummyHost(uncoded)).phase == 'unknown'

    # oc_doorbell.identify_caller
    env = {'CC_CONTEXT_EXECUTION_ID': eid}
    assert oc_doorbell.identify_caller('lbl', env=env, runtime='claude',
                                       claude_state=lambda _id: (_ for _ in ()).throw(reworded)) == (None, None)
    caller, note = oc_doorbell.identify_caller('lbl', env=env, runtime='claude',
                                               claude_state=lambda _id: (_ for _ in ()).throw(uncoded))
    assert caller is None and note and 'doorbell registry skipped' in note

    # oc_standing.read_session
    with mock.patch('oc_backend.connect', return_value=DummyHost(reworded)):
        assert oc_standing.read_session(eid).alive is False
    with mock.patch('oc_backend.connect', return_value=DummyHost(uncoded)):
        assert oc_standing.read_session(eid).alive is None

    # engine.meta.feeds.HostClaude.session
    from engine.meta.feeds import HostClaude
    feed_missing = HostClaude()
    feed_missing._call = lambda m, **kw: (_ for _ in ()).throw(
        client.HostError('reworded', code=errors.EXECUTION_NOT_FOUND))
    assert feed_missing.session(eid) is None
    feed_uncoded = HostClaude()
    feed_uncoded._call = lambda m, **kw: (_ for _ in ()).throw(
        client.HostError('unknown ownership error'))
    with pytest.raises(client.HostError):
        feed_uncoded.session(eid)


def test_oc_claude_launch_refusal_admission_gap_and_fork_preadmission():
    # launch_refusal uses seat_cap / socket_busy + extra.sessions, never prose
    class DummyHost:
        def call(self, method, **params):
            return []
    err_sock = oc_backend.SeatError('reworded socket error',
        error={'code': errors.SOCKET_BUSY, 'message': 'reworded', 'extra': {'sessions': ['cc-abc123']}})
    with mock.patch.object(oc_claude, 'busy_on_socket', return_value=(None, [])):
        refused = oc_claude.launch_refusal(DummyHost(), err_sock, socket='[ap:S]', role='worker',
                                           settings={'claude_max_seats': 5}, account=None)
    assert 'cc-abc123' in str(refused) and refused.code == errors.SOCKET_BUSY

    # Uncoded prose matching "LaunchRefused: socket_busy" passes through unchanged
    err_prose = oc_backend.SeatError('LaunchRefused: socket_busy: cc-abc123 still running')
    assert oc_claude.launch_refusal(DummyHost(), err_prose, socket='[ap:S]', role='worker',
                                    settings={'claude_max_seats': 5}, account=None) is err_prose

    # _admission_after_gap uses admission_missing + execution_not_found
    attempts = []
    def attempt():
        attempts.append(1)
        if len(attempts) == 1:
            raise oc_backend.SeatError('reworded ticket error', code=errors.ADMISSION_MISSING)
        return {'execution_id': 'cc-1', 'generation': 1}
    class StateMissingHost:
        def call(self, method, **params):
            raise oc_backend.SeatError('reworded missing', code=errors.EXECUTION_NOT_FOUND)
    assert oc_claude._admission_after_gap(StateMissingHost(), 'cc-1', 'launch', attempt) == {
        'execution_id': 'cc-1', 'generation': 1}
    assert len(attempts) == 2

    # _host_refused_busy uses BUSY_CODES, never "busy" substring
    for code in errors.BUSY_CODES:
        assert oc_steer._host_refused_busy(oc_backend.SeatError('reworded', code=code)) is True
        assert oc_steer._host_refused_busy(oc_backend.SeatError('reworded', lost=True, code=code)) is False
    assert oc_steer._host_refused_busy(oc_backend.SeatError('the text says busy but uncoded')) is False


def test_native_login_missing_local_adapter_and_pane_usage():
    # oc_backend.account_for_label preserves native_login_missing without any host RPC
    fake_mod = types.SimpleNamespace(
        resolve_account=lambda label: (_ for _ in ()).throw(
            errors.coded(ValueError(f'reworded missing login for {label}'), errors.NATIVE_LOGIN_MISSING)))
    with mock.patch.object(oc_backend, '_accounts_module', return_value=fake_mod):
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_backend.account_for_label('work')
    assert exc.value.code == errors.NATIVE_LOGIN_MISSING

    # oc_usage.account_usage reads code == native_login_missing
    with mock.patch.object(oc_backend, 'account_for_label',
                           side_effect=oc_backend.SeatError('reworded', code=errors.NATIVE_LOGIN_MISSING)):
        reading, _ = oc_usage.account_usage('work', rows=[], stored_only=True)
    assert reading['ok'] is False and reading.get('needs_login') is True

    with mock.patch.object(oc_backend, 'account_for_label',
                           side_effect=oc_backend.SeatError('no enrolled native Max login currently holds work')):
        reading_uncoded, _ = oc_usage.account_usage('work', rows=[], stored_only=True)
    assert reading_uncoded['ok'] is False and not reading_uncoded.get('needs_login')


def test_oc_tripwire_host_call_uses_decode_error_for_reader_unavailable(tmp_path):
    sock_path = str(tmp_path / 'h.sock')
    replies = [
        {'ok': False, 'error': {'code': 'reader_unavailable', 'message': 'warming up'}},
        {'ok': False, 'error': 'ReaderUnavailable', 'message': 'still busy'},
        {'ok': True, 'result': {'alive': True}},
    ]
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(sock_path)
    srv.listen(4)

    def serve():
        for reply in replies:
            conn, _ = srv.accept()
            with conn:
                hdr = conn.recv(8)
                size = struct.unpack('!Q', hdr)[0]
                _ = conn.recv(size)
                payload = json.dumps(reply).encode()
                conn.sendall(struct.pack('!Q', len(payload)) + payload)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        assert oc_tripwire.host_call(sock_path, 'health', timeout=5.0) == {'alive': True}
    finally:
        t.join(timeout=2)
        srv.close()


def test_pane_host_client_claude_launch_and_steer_unknown_method(tmp_path):
    import claude_launch
    import claude_live

    # PaneHostClient decodes canonical dict, additive, and legacy ReaderUnavailable into ReaderError.error
    sock_path = str(tmp_path / 'p.sock')
    cases = [
        {'ok': False, 'error': 'RuntimeError', 'message': 'reworded transition', 'code': errors.TRANSITION_IN_PROGRESS},
        {'ok': False, 'error': {'code': errors.EXECUTION_EXISTS, 'message': 'reworded dup'}},
        {'ok': False, 'error': {'code': errors.READER_UNAVAILABLE, 'message': 'busy'}},
    ]
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(sock_path)
    srv.listen(4)

    def serve():
        for reply in cases:
            conn, _ = srv.accept()
            with conn:
                hdr = conn.recv(8)
                size = struct.unpack('!Q', hdr)[0]
                _ = conn.recv(size)
                payload = json.dumps(reply).encode()
                conn.sendall(struct.pack('!Q', len(payload)) + payload)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        pc = claude_live.PaneHostClient(sock_path)
        with pytest.raises(ReaderError) as exc1:
            pc.call('health')
        assert exc1.value.code == 409 and errors.error_code(exc1.value) == errors.TRANSITION_IN_PROGRESS

        with pytest.raises(ReaderError) as exc2:
            pc.call('health')
        assert exc2.value.code == 409 and errors.error_code(exc2.value) == errors.EXECUTION_EXISTS

        with pytest.raises(claude_live.HostGap) as exc3:
            pc.call('health')
        assert errors.error_code(exc3.value) == errors.READER_UNAVAILABLE
    finally:
        t.join(timeout=2)
        srv.close()

    # claude_launch._request_launch reacts to transition_in_progress & execution_exists by code, not text
    slept = []
    uid = '22222222-2222-2222-2222-222222222222'
    class FakeLaunchClient:
        def call(self, method, **params):
            return {'native_uuid': uid, 'role': 'Manager', 'generation': 1, 'state': 'ready'}
    assert claude_launch._request_launch(
        FakeLaunchClient(),
        lambda c, a: (_ for _ in ()).throw(ReaderError(409, 'refused', 'reworded',
            error=errors.error_object(errors.TRANSITION_IN_PROGRESS, 'reworded'))),
        uid, 'M', 'opus', 'xhigh', False, slept.append) is None
    assert len(slept) == 1

    res = claude_launch._request_launch(
        FakeLaunchClient(),
        lambda c, a: (_ for _ in ()).throw(ReaderError(409, 'refused', 'reworded',
            error=errors.error_object(errors.EXECUTION_EXISTS, 'reworded'))),
        uid, 'M', 'opus', 'xhigh', False, slept.append)
    assert res['alreadyLaunched'] is True

    # Uncoded prose "transition in progress" raises instead of sleeping
    with pytest.raises(ReaderError):
        claude_launch._request_launch(
            FakeLaunchClient(),
            lambda c, a: (_ for _ in ()).throw(ReaderError(409, 'refused', 'transition in progress')),
            uid, 'M', 'opus', 'xhigh', False, slept.append)


def test_restart_transition_lock_classified_by_code():
    # Local transition_lock exception carries transition_in_progress code -> safe_pre_stop_retry=True
    with mock.patch.object(accounts, 'transition_lock', side_effect=lambda **kw: (_ for _ in ()).throw(
            errors.coded(RuntimeError('reworded lock error'), errors.TRANSITION_IN_PROGRESS))):
        with pytest.raises(restart.RestartRefused) as caught:
            restart.guarded_restart(mock.Mock(call=lambda m, **kw: {'state_root': '/tmp/r'}), state_root='/tmp/r')
    assert caught.value.classification == 'transition_lock' and caught.value.safe_pre_stop_retry is True

    # Uncoded RuntimeError whose text says "transition in progress" is permanent (not transition_lock)
    with mock.patch.object(accounts, 'transition_lock', side_effect=lambda **kw: (_ for _ in ()).throw(
            RuntimeError('transition in progress (uncoded)'))):
        with pytest.raises(restart.RestartRefused) as caught:
            restart.guarded_restart(mock.Mock(call=lambda m, **kw: {'state_root': '/tmp/r'}), state_root='/tmp/r')
    assert caught.value.classification == 'permanent' and caught.value.safe_pre_stop_retry is False
