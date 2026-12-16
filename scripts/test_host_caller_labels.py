"""Plain RPC packets carry explicit arguments, never environment or argv attribution."""
import asyncio
import json
from pathlib import Path
import struct
import sys

import pytest

from claude_headless import client as host_client, metrics
import oc_backend


@pytest.mark.parametrize('argv', [['/scripts/oc_seat.py'], [''], []])
def test_host_packet_has_no_ambient_label(monkeypatch, argv):
    monkeypatch.setenv('OC_HOST_CALLER', 'ambient')
    monkeypatch.setattr(sys, 'argv', argv)
    assert host_client.host_packet('health', {}) == {'method': 'health', 'params': {}}


@pytest.mark.parametrize('backend', ['native', 'seat'])
def test_sync_packet_is_explicit_only(tmp_path, monkeypatch, backend):
    sent = []
    body = json.dumps({'ok': True, 'result': {'ready': True}}).encode()

    class Connection:
        data = struct.pack('!Q', len(body)) + body
        def connect(self, path):
            assert path == str(tmp_path / 'host.sock')
        def sendall(self, data):
            sent.append(json.loads(data[8:]))
        def recv(self, length):
            out, self.data = self.data[:length], self.data[length:]
            return out
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    monkeypatch.setenv('OC_HOST_CALLER', 'ambient')
    monkeypatch.setattr(sys, 'argv', ['/scripts/guessed.py'])
    monkeypatch.setattr(host_client.socket, 'socket', lambda *args: Connection())
    client = (host_client.Client(tmp_path / 'host.sock') if backend == 'native'
              else oc_backend._UnixSocketClient(tmp_path / 'host.sock'))
    assert client.request('health', connect_wait=True) == {'ready': True}
    assert sent == [{'method': 'health', 'params': {}}]


def test_async_packet_is_explicit_only(tmp_path, monkeypatch):
    async def run():
        reader = asyncio.StreamReader()
        body = json.dumps({'ok': True, 'result': 'ready'}).encode()
        reader.feed_data(struct.pack('!Q', len(body)) + body)
        output = bytearray()

        class Writer:
            def write(self, data):
                output.extend(data)
            async def drain(self):
                pass
            def close(self):
                pass
            async def wait_closed(self):
                pass

        async def connect(path):
            assert path == str(tmp_path / 'host.sock')
            return reader, Writer()

        monkeypatch.setattr(host_client.asyncio, 'open_unix_connection', connect)
        assert await host_client.Client(tmp_path / 'host.sock').acall('health') == 'ready'
        assert json.loads(output[8:]) == {'method': 'health', 'params': {}}

    monkeypatch.setenv('OC_HOST_CALLER', 'ambient')
    monkeypatch.setattr(sys, 'argv', ['/scripts/guessed.py'])
    asyncio.run(run())


def test_explicit_and_missing_metric_labels_remain_distinct():
    assert metrics.caller_key({'method': 'health'}) == '(unlabelled)'
    assert metrics.caller_key({'method': 'health', 'caller': 'app'}) == 'app'
    for bad in ('Bad Label', '', 7, ['app']):
        assert metrics.caller_key({'method': 'health', 'caller': bad}) == '(invalid)'


def test_counters_keep_explicit_attribution_without_inference():
    meter = metrics.Metrics(operations=lambda: ['state'])

    async def run():
        for packet in ({'method': 'health', 'params': {}},
                       {'method': 'antigravity', 'params': {'operation': 'state'}, 'caller': 'app'}):
            meter.end(meter.begin(packet, peer_pid=42), 100, True)
    asyncio.run(run())
    health = meter.health()
    assert {k: v['count'] for k, v in health['verbs_by_caller'].items()} == {'(unlabelled)': 1, 'app': 1}
    assert health['verbs_by_operation']['antigravity.state']['count'] == 1
