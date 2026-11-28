"""The client's side of the Reader (line B, contract rev 1 §6, clarification 22, rulings 55 and 56): the exact
``ReaderUnavailable`` envelope and its type, a required call that asks again under the connect-wait rules while an
observer makes one attempt, and the question helpers' fast path (the question first; an older host's exact unknown-method
refusal alone sends a helper the old way). Offline: a scripted host on a private socket.
"""
import json
import socket
import struct
import threading

import pytest

import oc_backend
from claude_headless import client
from claude_headless.catalog import QuestionRefused
from claude_headless.client import Client, HostError, HostReplyLost, ReaderUnavailable, required_call, unpack

UNAVAILABLE = {'ok': False, 'error': 'ReaderUnavailable', 'message': 'busy'}
UNKNOWN = {'ok': False, 'error': 'ValueError', 'message': 'unknown method'}


class ScriptedHost:
    """A host on a private socket that answers each request from ``answer(packet)`` and keeps what it was sent."""
    def __init__(self, path, answer):
        self.path, self.answer, self.seen = str(path), answer, []
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(self.path)
        self.listener.listen(16)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            with conn:
                length = struct.unpack('!Q', conn.recv(8, socket.MSG_WAITALL))[0]
                packet = json.loads(conn.recv(length, socket.MSG_WAITALL))
                self.seen.append(packet)
                body = json.dumps(self.answer(packet)).encode()
                conn.sendall(struct.pack('!Q', len(body)) + body)

    def close(self):
        self.listener.close()


@pytest.fixture
def scripted(tmp_path):
    hosts = []

    def make(answer):
        host = ScriptedHost(tmp_path / f'h{len(hosts)}.sock', answer)
        hosts.append(host)
        return host
    yield make
    for host in hosts:
        host.close()


def test_only_the_exact_envelope_is_reader_unavailable():
    for envelope in ({'ok': False, 'error': 'ReaderUnavailable'}, UNAVAILABLE):
        with pytest.raises(ReaderUnavailable) as raised:
            unpack(envelope)
        assert str(raised.value).startswith('ReaderUnavailable: ')
    assert issubclass(ReaderUnavailable, HostReplyLost)  # an unchanged caller already reports UNKNOWN
    for envelope in ({'ok': False, 'error': 'ReaderUnavailable', 'message': 3},
                     {'ok': False, 'error': 'ReaderUnavailable', 'message': 'busy', 'result': None}):
        with pytest.raises(HostError) as raised:
            unpack(envelope)
        assert not isinstance(raised.value, ReaderUnavailable)
    with pytest.raises(HostReplyLost) as raised:
        unpack({'ok': False})                               # malformed stays "response lost", never "nothing read"
    assert not isinstance(raised.value, ReaderUnavailable)


def test_a_required_call_asks_again_and_an_observer_makes_one_attempt(scripted):
    replies = iter([UNAVAILABLE, {'ok': True, 'result': {'events': []}}])
    host = scripted(lambda packet: next(replies))
    assert required_call(Client(host.path), 'replay', limit=1) == {'events': []}
    assert [p['method'] for p in host.seen] == ['replay', 'replay']
    refusing = scripted(lambda packet: UNAVAILABLE)
    with pytest.raises(ReaderUnavailable):
        Client(refusing.path).call('replay')                # an observer: one attempt
    assert len(refusing.seen) == 1
    with pytest.raises(ReaderUnavailable):
        Client(refusing.path).request('replay', connect_wait=True, deadline=__import__('time').monotonic() + 1.0)
    assert 2 <= len(refusing.seen) <= 6                      # asked again until the caller's own deadline
    observer = oc_backend.HostConnection(refusing.path, wait=False)
    with pytest.raises(oc_backend.SeatError) as raised:
        observer.call('replay')
    assert raised.value.exit_code == oc_backend.EXIT_UNKNOWN  # a host gap, as before the type existed


def test_the_helpers_ask_the_question_first_and_pass_its_answer_through(scripted):
    answer = {'row': {'id': 'cc-1'}, 'version': 42, 'store': 'token-1'}
    host = scripted(lambda packet: {'ok': True, 'result': answer})
    assert client.ask_session(Client(host.path).call, 'cc-1', include=('recovery',)) == answer
    assert host.seen == [{'method': 'session', 'params': {'id': 'cc-1', 'fields': 'card', 'include': ['recovery']}}]
    page = {'rows': [], 'cursor': None, 'has_more': False, 'version': 7, 'store': 'token-1'}
    host.answer = lambda packet: {'ok': True, 'result': page}
    assert client.ask_inventory(Client(host.path).call, 'program', 'PROG01', limit=5) == page
    assert host.seen[-1] == {'method': 'inventory',
                             'params': {'by': 'program', 'value': 'PROG01', 'fields': 'card', 'limit': 5}}
    assert client.ask_changes(Client(host.path).call, 3, program='PROG01') == page
    assert host.seen[-1] == {'method': 'changes', 'params': {'since': 3, 'fields': 'card', 'program': 'PROG01'}}
    assert client.ask_inventory(Client(host.path).call, 'fault') == page          # item 66: reaches the question
    assert host.seen[-1] == {'method': 'inventory', 'params': {'by': 'fault', 'fields': 'card'}}


def test_a_new_hosts_refusal_and_a_reader_gap_never_fall_back(scripted):
    refusal = {'ok': False, 'error': 'QuestionRefused', 'message': 'inventory is by exactly one key'}
    host = scripted(lambda packet: refusal)
    with pytest.raises(QuestionRefused, match='inventory is by exactly one key'):
        client.ask_inventory(Client(host.path).call, 'program', 'PROG01')
    assert [p['method'] for p in host.seen] == ['inventory']    # no list_all after a new host's refusal
    gap = scripted(lambda packet: UNAVAILABLE)
    with pytest.raises(ReaderUnavailable):
        client.ask_live(Client(gap.path).call)                  # an observer's gap: reported, never the old way
    assert [p['method'] for p in gap.seen] == ['live']
    once = iter([UNAVAILABLE, {'ok': True, 'result': {'rows': [], 'cursor': None, 'has_more': False, 'version': 9}}])
    retried = scripted(lambda packet: next(once))
    required = Client(retried.path)
    answer = client.ask_live(lambda method, **params: required.request(method, connect_wait=True, **params))
    assert answer['version'] == 9 and [p['method'] for p in retried.seen] == ['live', 'live']


def test_an_old_hosts_unknown_method_answers_the_old_way_through_either_adapter(scripted):
    record = {'execution_id': 'cc-00000000-0000-4000-8000-000000000001',
              'native_uuid': '00000000-0000-4000-8000-000000000001', 'role': 'worker', 'state': 'exited',
              'owner': 'gone', 'labels': {}, 'generation': 1}

    def old(packet):
        if packet['method'] in client.QUESTIONS:
            return UNKNOWN
        if packet['method'] == 'state':
            return {'ok': True, 'result': {**record, 'last_synthetic_result': None}}
        return {'ok': True, 'result': {'records': [record], 'cursor': None, 'has_more': False}}
    host = scripted(old)
    plain = client.ask_session(Client(host.path).call, record['execution_id'], fields='record')
    assert plain['row']['native_uuid'] == record['native_uuid'] and plain['version'] is None and plain['fallback']
    assert 'store' not in plain
    connection = oc_backend.HostConnection(host.path, wait=False)   # its SeatError carries the same exact text
    seats = client.ask_live(connection.call, fields='record')
    assert seats['fallback'] and seats['version'] is None
    assert [p['method'] for p in host.seen] == ['session', 'state', 'live', 'list']
    with pytest.raises(QuestionRefused, match='fault needs a host'):   # an old host has no fault key to select by
        client.ask_inventory(Client(host.path).call, 'fault')
