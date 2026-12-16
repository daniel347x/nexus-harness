"""Offline regressions for the scoped retired bodies and transport changes."""
from pathlib import Path
import json

import pytest

from claude_headless import root_search


def test_root_setting_ignores_ambient_override(tmp_path, monkeypatch):
    config = tmp_path / 'roots.json'
    config.write_text(json.dumps({'extra_roots': ['/tracked']}))
    monkeypatch.setenv('ROOT_SEARCH_GUARD_ROOTS', '/ambient')
    assert root_search.configured_roots(config=config) == ['/tracked']


def test_explicit_roots_and_syntactic_doubt_remain_supported():
    env = root_search.Env(home='/home/test', extra_roots=['/tracked'], is_repo=lambda p: False, listdir=lambda p: [])
    assert root_search.judge('shell', {'command': 'grep -r needle /tracked'}, '/work', env=env)
    assert root_search.judge('shell', {'command': 'grep -r needle "$UNKNOWN"'}, '/work', env=env) is None


def test_retired_pack_bodies_are_absent():
    import oc_pack
    for name in ('send', 'run_ended', 'wait_idle', 'warm'):
        assert not hasattr(oc_pack, name)


def test_retired_native_state_and_polling_are_absent():
    from claude_headless import controls
    for name in ('dispatch_control', 'await_control', 'mcp_control', 'ensure_workflowy_ready',
                 'open_unverified', 'escalate_control_incident', '_deferred', '_durable', '_record', '_record_update'):
        assert not hasattr(controls, name)


@pytest.mark.parametrize('wait', [False, True])
def test_native_connect_is_one_attempt_even_for_legacy_wait(tmp_path, monkeypatch, wait):
    from claude_headless import client
    attempts, closed = [], []

    class Socket:
        def connect(self, path):
            attempts.append(path)
            raise ConnectionRefusedError(path)
        def close(self):
            closed.append(True)

    monkeypatch.setattr(client.socket, 'socket', lambda *args: Socket())
    with pytest.raises(client.HostNotSent):
        client.Client(tmp_path / 'absent.sock').request('health', connect_wait=wait)
    assert len(attempts) == 1 and closed == [True]


def test_native_possible_write_loss_is_not_replayed(tmp_path, monkeypatch):
    from claude_headless import client
    attempts, sent = [], []

    class Socket:
        def connect(self, path):
            attempts.append(path)
        def sendall(self, data):
            sent.append(data)
        def recv(self, length):
            return b''
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    monkeypatch.setattr(client.socket, 'socket', lambda *args: Socket())
    with pytest.raises(client.HostReplyLost):
        client.Client(tmp_path / 'host.sock').request('send', connect_wait=True, text='one message')
    assert len(attempts) == len(sent) == 1


def test_native_named_refusal_is_not_retried(tmp_path, monkeypatch):
    from claude_headless import client
    import struct

    reply = json.dumps({'ok': False, 'error': {'code': 'reader_unavailable', 'message': 'unavailable', 'extra': None}}).encode()
    attempts, sent = [], []

    class Socket:
        data = struct.pack('!Q', len(reply)) + reply
        def connect(self, path):
            attempts.append(path)
        def sendall(self, data):
            sent.append(data)
        def recv(self, length):
            out, self.data = self.data[:length], self.data[length:]
            return out
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    monkeypatch.setattr(client.socket, 'socket', lambda *args: Socket())
    with pytest.raises(client.HostError) as error:
        client.Client(tmp_path / 'host.sock').request('state', connect_wait=True)
    assert error.value.code == 'reader_unavailable'
    assert len(attempts) == len(sent) == 1
