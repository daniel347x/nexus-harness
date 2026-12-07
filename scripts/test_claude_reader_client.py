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
UNKNOWN = {'ok': False, 'error': 'ValueError', 'message': 'unknown method', 'code': 'unknown_method'}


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
    assert host.seen == [client.host_packet('session', {'id': 'cc-1', 'fields': 'card', 'include': ['recovery']})]
    page = {'rows': [], 'cursor': None, 'has_more': False, 'version': 7, 'store': 'token-1'}
    host.answer = lambda packet: {'ok': True, 'result': page}
    assert client.ask_inventory(Client(host.path).call, 'program', 'PROG01', limit=5) == page
    assert host.seen[-1] == client.host_packet('inventory',
                                               {'by': 'program', 'value': 'PROG01', 'fields': 'card', 'limit': 5})
    assert client.ask_changes(Client(host.path).call, 3, program='PROG01') == page
    assert host.seen[-1] == client.host_packet('changes', {'since': 3, 'fields': 'card', 'program': 'PROG01'})
    assert client.ask_inventory(Client(host.path).call, 'fault') == page          # item 66: reaches the question
    assert host.seen[-1] == client.host_packet('inventory', {'by': 'fault', 'fields': 'card'})


def test_a_new_hosts_refusal_and_a_reader_gap_never_fall_back(scripted):
    refusal = {'ok': False, 'error': 'QuestionRefused', 'message': 'inventory is by exactly one key',
               'code': 'question_refused'}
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


BUILDING = {'ok': False, 'error': 'RuntimeError',
            'message': 'the Catalog is still building its cards: questions are not announced yet',
            'code': 'questions_not_ready'}


def test_a_host_still_building_its_cards_sends_the_helpers_the_old_way(scripted):
    """Item 24: until every record has its card a new host announces no questions and refuses them with code
    ``questions_not_ready``; the helpers answer the old way there, as on an older host (and on nothing else)."""
    record = {'execution_id': 'cc-00000000-0000-4000-8000-000000000002',
              'native_uuid': '00000000-0000-4000-8000-000000000002', 'role': 'worker', 'state': 'exited',
              'owner': 'gone', 'labels': {}, 'generation': 1}
    host = scripted(lambda packet: BUILDING if packet['method'] in client.QUESTIONS else
                    {'ok': True, 'result': {'records': [record], 'cursor': None, 'has_more': False}})
    answer = client.ask_live(Client(host.path).call, fields='record')
    assert answer['fallback'] and answer['rows'] == [record]
    assert [p['method'] for p in host.seen] == ['live', 'list']
    other = scripted(lambda packet: {**BUILDING, 'code': 'operation_failed', 'message': 'the Catalog is still building'})
    with pytest.raises(HostError):
        client.ask_live(Client(other.path).call)
    assert [p['method'] for p in other.seen] == ['live']


def _asked_store(tmp_path, monkeypatch):
    import test_claude_catalog_questions as q
    host, rng, records, held = q.store(tmp_path, 5, monkeypatch)
    return q, host, records


def test_newest_cards_order_by_the_records_recency(tmp_path, monkeypatch):
    """Item 79(2): a card body carries one of the four stamps recency reads, so the fallback orders the records (the
    card's own recency column) and renders cards after; it then equals the question's newest page."""
    q, host, records = _asked_store(tmp_path, monkeypatch)
    try:
        old = q.old_call(host)  # its question verbs are refused as a host still building (ready False): the old way
        for by, value in (('role', 'worker'), ('socket', '[ap:SOCK01]'), ('all', None)):
            params = {'purpose': 'maintenance'} if by == 'all' else {}
            fallback = client.ask_inventory(old, by, value, newest=7, fields='card', **params)
            asked = q.asked(host, 'inventory', by=by, **({'value': value} if value else {}), newest=7, fields='card',
                            **params)
            assert fallback['fallback'] and [row['id'] for row in fallback['rows']] == [row['id'] for row in asked['rows']]
            assert fallback['rows'] == asked['rows']
    finally:
        q.close(host)


def test_the_annual_fallback_has_section_4s_shape(tmp_path, monkeypatch):
    """Item 79(2): an old host's annual lane is §4's {bindings, any_ready, frames}, by the cards' own derivation; over
    the same records it equals the question's (the fallback reads the default window: here every record)."""
    q, host, records = _asked_store(tmp_path, monkeypatch)
    try:
        old = q.old_call(host)

        def every_record(method, **params):
            return old(method, **({**params, 'all': True} if method == 'list' else params))
        lane = {'label': 'personal', 'revision': q.REVISION}
        fallback = client.ask_quota(every_record, annual=lane)['annual']
        asked = q.asked(host, 'quota', annual=lane)['annual']
        assert set(fallback) == {'bindings', 'any_ready', 'frames'} == set(asked)
        assert fallback['bindings'] == asked['bindings'] and asked['bindings']
        assert fallback['any_ready'] == asked['any_ready']
        assert [row['execution_id'] for row in fallback['frames']] == [row['execution_id'] for row in asked['frames']]
        assert asked['frames'] and client.ask_quota(every_record)['annual'] is None
    finally:
        q.close(host)
