"""🧬 The runtime-compatibility item's reading (native_status.py): the host's own IPC and OpenCode's own API.

No real host socket, OpenCode server or engine store is read: each source is an injected read. The route
(GET /api/native/status) is C5's.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_status  # noqa: E402


class FakeStore:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeRoom:
    """Stands in for one request's read-only Room: the OpenCode open-session answer."""

    def __init__(self, answer=None, error=None):
        self.answer, self.error = answer, error
        self.calls = []
        self.store = FakeStore()

    def running_sessions(self, *, engine=None):  # §2.2 Room.running_sessions
        self.calls.append(engine)
        if self.error is not None:
            raise self.error
        return self.answer


class Source:
    """One injected live reading, counted so the test can prove every request reads again."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.answer


HOST_OK = {'ok': True, 'health': {'protocol_version': 1, 'seat_interface': 3}, 'latencyMs': 3}
HOST_DOWN = {'ok': False, 'error': 'unreachable: ❌ no Claude host at /fixture/host.sock', 'latencyMs': 4}
OPENCODE_OK = {'ok': True, 'info': {'version': '2.5.1'}, 'latencyMs': 5}
OPENCODE_DOWN = {'ok': False, 'error': 'unreachable: URLError: connection refused', 'latencyMs': 6}


def owner(host=None, opencode=None, room=None):
    return native_status.NativeStatus(host_health=host or Source(HOST_OK),
                                     opencode=opencode or Source(OPENCODE_OK),
                                     room=lambda: room or FakeRoom({'ok': True, 'items': [{}, {}]}),
                                     clock=lambda: 1800000000.0)


def test_both_surfaces_answer_their_own_reads_with_no_review_items():
    room = FakeRoom({'ok': True, 'items': [{}, {}, {}]})
    code, payload = owner(room=room).status()
    assert code == 200 and payload['ok'] is True and payload['readAt'] == 1800000000000
    reading = payload['reading']
    assert reading['schema'] == 1 and reading['at'] == payload['readAt']
    assert reading['items'] == []
    assert reading['claude']['health']['protocol_version'] == 1
    assert reading['opencode']['activeSessions'] == 3 and reading['opencode']['activeError'] is None
    assert room.calls == ['opencode'] and room.store.closed is True


def test_each_unreachable_surface_is_one_named_review_item():
    payload = owner(host=Source(HOST_DOWN), opencode=Source(OPENCODE_DOWN)).status()[1]
    items = payload['reading']['items']
    assert [item['key'] for item in items] == ['claude-host', 'opencode']
    assert items[0]['say'].startswith('unreachable:')
    assert payload['reading']['opencode']['activeSessions'] is None


def test_an_unreadable_active_count_is_a_named_error_beside_the_server_answer():
    room = FakeRoom({'ok': False, 'message': 'unknown_coverage: the store is not built'})
    payload = owner(room=room).status()[1]
    assert payload['reading']['opencode']['ok'] is True
    assert payload['reading']['opencode']['activeError'].startswith('Room.running_sessions(engine="opencode") answered:')  # §2.2
    assert payload['reading']['items'][0]['key'] == 'opencode-sessions'


def test_a_room_that_will_not_open_is_a_named_error_never_a_crash():
    payload = owner(room=FakeRoom(error=OSError('no engine store'))).status()[1]
    assert payload['reading']['opencode']['activeError'].startswith(
        'Room.running_sessions(engine="opencode") could not be read: OSError')  # §2.2
    assert payload['ok'] is True


def test_every_request_reads_both_surfaces_again():
    host, opencode = Source(HOST_OK), Source(OPENCODE_OK)
    reader = owner(host=host, opencode=opencode)
    reader.status()
    reader.status()
    assert host.calls == 2 and opencode.calls == 2


def test_no_active_count_is_read_when_the_opencode_server_did_not_answer():
    room = FakeRoom({'ok': True, 'items': [{}]})
    payload = owner(opencode=Source(OPENCODE_DOWN), room=room).status()[1]
    assert room.calls == [] and room.store.closed is False
    assert payload['reading']['opencode']['activeSessions'] is None


def test_the_production_reads_are_the_owners_own():
    reader = native_status.NativeStatus()
    assert reader.host_health is native_status.claude_host_health
    assert reader.opencode is native_status.opencode_info
