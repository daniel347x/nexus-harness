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


def counted(packets, operations=('state', 'list', 'changes')):
    meter = metrics.Metrics(operations=lambda: list(operations))

    async def run():
        for packet in packets:
            meter.end(meter.begin(packet, peer_pid=42), 100, True)
    asyncio.run(run())
    return meter


def test_counters_by_operation_and_by_caller_beside_the_verbs():
    meter = counted([{'method': 'antigravity', 'params': {'operation': 'state'}, 'caller': 'oc_seat'},
                     {'method': 'antigravity', 'params': {'operation': 'state'}, 'caller': 'oc_seat'},
                     {'method': 'antigravity', 'params': {'operation': 'list'}, 'caller': 'oc_desk'},
                     {'method': 'antigravity', 'params': {'operation': 'resolve'}, 'caller': 'Bad Label'},
                     {'method': 'antigravity', 'params': {'operation': ['x']}},
                     {'method': 'antigravity', 'params': []},
                     {'method': 'health', 'params': {}}])
    health = meter.health()
    assert {k: v['count'] for k, v in health['verbs_by_operation'].items()} == {
        'antigravity.state': 2, 'antigravity.list': 1, 'antigravity.(other)': 3, 'health': 1}
    assert {k: v['count'] for k, v in health['verbs_by_caller'].items()} == {
        'oc_seat': 2, 'oc_desk': 1, '(invalid)': 1, '(unlabelled)': 3}
    rows = {row['verb']: row for row in health['verbs']['rows']}
    assert rows['antigravity']['count'] == 6 and rows['health']['count'] == 1
    assert all(set(entry) == set(rows['health']) for entry in [
        *health['verbs_by_operation'].values(), *health['verbs_by_caller'].values()])
    assert set(health) == {'verbs', 'verbs_by_operation', 'verbs_by_caller', 'slow_steps'}


def test_each_map_holds_at_most_64_keys():
    meter = counted([{'method': f'made-up-{i}', 'params': {}, 'caller': f'caller-{i}'} for i in range(100)])
    by_operation, by_caller = meter.health()['verbs_by_operation'], meter.health()['verbs_by_caller']
    for table in (by_operation, by_caller):
        assert len(table) == 64 and table['(other)']['count'] == 100 - 63
        assert sum(row['count'] for row in table.values()) == 100
    assert len(meter.verbs.verbs) == 100


def test_operations_are_checked_against_the_advertised_list_read_once():
    asked = []

    def advertised():
        asked.append(1)
        if len(asked) == 1:
            raise RuntimeError('not ready yet')
        return ['state']
    meter = metrics.Metrics(operations=advertised)

    async def run():
        for _ in range(3):
            meter.end(meter.begin({'method': 'antigravity', 'params': {'operation': 'state'}}), 1, True)
    asyncio.run(run())
    assert {k: v['count'] for k, v in meter.health()['verbs_by_operation'].items()} == {
        'antigravity.(other)': 1, 'antigravity.state': 2}
    assert len(asked) == 2
