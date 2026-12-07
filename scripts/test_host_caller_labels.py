"""Caller labels and the host's counters by operation and by caller (P1 [ap:NQ6Z23] §5.1, §5.2; leg R0).

Every packet writer names its caller: ``claude_headless.client`` from ``OC_HOST_CALLER`` or its entry script's stem,
and the adapter-only writers outside it by a fixed label (the App ``app``, ``oc_vitals``, ``oc_tripwire``, the rig's
``callers``), each packet otherwise unchanged. The host counts every core request by operation and by caller, each map
capped, and names the operation, caller and peer pid of every slow step. A label refuses nothing."""
import asyncio
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import tempfile
import threading
import time

import pytest

from claude_headless import client as host_client
from claude_headless import metrics

SCRIPTS = Path(__file__).resolve().parent


class FakeHost:
    """A Unix socket that answers every framed packet ``{ok: true, result: {...}}`` and keeps what it was sent."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix='hcl', dir='/tmp')  # AF_UNIX paths stay short
        self.path = os.path.join(self.dir, 'h.sock')
        self.seen = []
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(self.path)
        self.sock.listen(16)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                head = conn.recv(8, socket.MSG_WAITALL)
                if len(head) < 8:
                    continue
                packet = json.loads(conn.recv(struct.unpack('!Q', head)[0], socket.MSG_WAITALL))
                self.seen.append(packet)
                body = json.dumps({'ok': True, 'result': {'host_pid': 1, 'records': [], 'has_more': False}}).encode()
                conn.sendall(struct.pack('!Q', len(body)) + body)

    def close(self):
        self.sock.close()
        try:
            os.unlink(self.path)
            os.rmdir(self.dir)
        except OSError:
            pass


@pytest.fixture
def fake_host():
    host = FakeHost()
    yield host
    host.close()


# ------------------------------------------------------------------------------------ §5.1: who sets the label

def test_the_label_is_oc_host_caller_else_the_entry_script_stem(monkeypatch):
    monkeypatch.setenv('OC_HOST_CALLER', 'oc_probe')
    monkeypatch.setattr(sys, 'argv', ['/x/scripts/oc_seat.py'])
    assert host_client.caller_label() == 'oc_probe'
    monkeypatch.delenv('OC_HOST_CALLER')
    assert host_client.caller_label() == 'oc_seat'
    monkeypatch.setattr(sys, 'argv', [''])
    assert host_client.caller_label() is None
    assert host_client.host_packet('health', {}) == {'method': 'health', 'params': {}}


@pytest.mark.parametrize('argv0, label', [
    ('/run/agy/7/generation-3/hook.py', 'hook'),                 # a Neon hook as deployed (agy_hooks.py)
    ('/run/agy/7/generation-3/context_mcp.py', 'context_mcp'),   # a Neon context helper as deployed
    ('/repo/scripts/oc_history.py', 'oc_history'),               # History and its runs
    ('/repo/scripts/oc_desk.py', 'oc_desk'),
])
def test_the_table_of_section_5_1(monkeypatch, argv0, label):
    monkeypatch.delenv('OC_HOST_CALLER', raising=False)
    monkeypatch.setattr(sys, 'argv', [argv0])
    assert host_client.caller_label() == label


def test_the_engine_keeper_label_is_its_entry_script_stem(monkeypatch):
    """The keeper is `oc.sh engine run` (its systemd unit), so its entry script is oc_engine.py: label oc_engine."""
    unit = (SCRIPTS / 'systemd' / 'oc-engine.service').read_text()
    command = re.search(r'^ExecStart=.*"@OC_SH@" (\w+) run\b', unit, re.M).group(1)
    entry = SCRIPTS / f'oc_{command}.py'
    assert entry.exists() and 'Keeper(' in entry.read_text()
    monkeypatch.delenv('OC_HOST_CALLER', raising=False)
    monkeypatch.setattr(sys, 'argv', [str(entry)])
    assert host_client.caller_label() == 'oc_engine'


def test_the_client_sends_the_label_from_call_and_acall(fake_host, monkeypatch):
    monkeypatch.setenv('OC_HOST_CALLER', 'oc_probe')
    c = host_client.Client(fake_host.path)
    c.call('antigravity', operation='changes', since=0, limit=200)
    asyncio.run(c.acall('health'))
    assert fake_host.seen == [
        {'method': 'antigravity', 'params': {'operation': 'changes', 'since': 0, 'limit': 200}, 'caller': 'oc_probe'},
        {'method': 'health', 'params': {}, 'caller': 'oc_probe'}]


def test_the_app_writer_sends_app(fake_host):
    sys.path.insert(0, str(SCRIPTS.parent / 'transcription-pane'))
    from claude_live import PaneHostClient
    PaneHostClient(fake_host.path).call('health')
    PaneHostClient(fake_host.path).call('antigravity', operation='state', execution_id='agy-x')
    assert fake_host.seen == [
        {'method': 'health', 'params': {}, 'caller': 'app'},
        {'method': 'antigravity', 'params': {'operation': 'state', 'execution_id': 'agy-x'}, 'caller': 'app'}]


def test_vitals_sends_oc_vitals(fake_host):
    import oc_vitals
    answer, size, _ = oc_vitals.host_health(fake_host.path, wait=5)
    assert answer == {'host_pid': 1, 'records': [], 'has_more': False} and size > 0
    assert fake_host.seen == [{'method': 'health', 'params': {}, 'caller': 'oc_vitals'}]


def test_tripwire_sends_oc_tripwire(fake_host):
    import oc_tripwire
    oc_tripwire.host_call(fake_host.path, 'list', timeout=5, live=True)
    assert fake_host.seen == [{'method': 'list', 'params': {'live': True}, 'caller': 'oc_tripwire'}]


def test_the_rig_writer_sends_its_stem(fake_host):
    from claude_rig import callers
    reply, _, _ = callers.exchange(fake_host.path, {'method': 'health', 'params': {}})
    assert reply['ok'] and fake_host.seen == [{'method': 'health', 'params': {}, 'caller': 'callers'}]


# ------------------------------------------------------------------------------------ §5.2: the host's counters

def test_a_missing_label_is_unlabelled_and_a_malformed_one_invalid():
    assert metrics.caller_key({'method': 'health'}) == '(unlabelled)'
    assert metrics.caller_key({'method': 'health', 'caller': 'oc_seat'}) == 'oc_seat'
    assert metrics.caller_key({'method': 'health', 'caller': 'a.b-c_1'}) == 'a.b-c_1'
    for bad in ('Oc_Seat', 'x' * 33, '', 'oc seat', 7, ['oc_seat'], 'ünï'):
        assert metrics.caller_key({'method': 'health', 'caller': bad}) == '(invalid)', bad


def counted(packets, operations=('state', 'list', 'changes')):
    m = metrics.Metrics(operations=lambda: list(operations))

    async def run():
        for packet in packets:
            m.end(m.begin(packet, peer_pid=42), 100, True)
    asyncio.run(run())
    return m


def test_counters_by_operation_and_by_caller_beside_the_verbs():
    m = counted([{'method': 'antigravity', 'params': {'operation': 'state'}, 'caller': 'oc_seat'},
                 {'method': 'antigravity', 'params': {'operation': 'state'}, 'caller': 'oc_seat'},
                 {'method': 'antigravity', 'params': {'operation': 'list'}, 'caller': 'oc_desk'},
                 {'method': 'antigravity', 'params': {'operation': 'resolve'}, 'caller': 'Bad Label'},
                 {'method': 'antigravity', 'params': {'operation': ['x']}},
                 {'method': 'antigravity', 'params': []},
                 {'method': 'health', 'params': {}}])
    health = m.health()
    by_operation, by_caller = health['verbs_by_operation'], health['verbs_by_caller']
    assert {k: v['count'] for k, v in by_operation.items()} == {
        'antigravity.state': 2, 'antigravity.list': 1, 'antigravity.(other)': 3, 'health': 1}
    assert {k: v['count'] for k, v in by_caller.items()} == {
        'oc_seat': 2, 'oc_desk': 1, '(invalid)': 1, '(unlabelled)': 3}
    rows = {row['verb']: row for row in health['verbs']['rows']}
    assert rows['antigravity']['count'] == 6 and rows['health']['count'] == 1  # today's per-method rows unchanged
    fields = set(rows['health'])
    assert all(set(entry) == fields for entry in [*by_operation.values(), *by_caller.values()])
    assert set(health) == {'verbs', 'verbs_by_operation', 'verbs_by_caller', 'slow_steps'}


def test_each_map_holds_at_most_64_keys():
    m = counted([{'method': f'made-up-{i}', 'params': {}, 'caller': f'caller-{i}'} for i in range(100)])
    by_operation, by_caller = m.health()['verbs_by_operation'], m.health()['verbs_by_caller']
    for table in (by_operation, by_caller):
        assert len(table) == 64 and table['(other)']['count'] == 100 - 63
        assert sum(row['count'] for row in table.values()) == 100
    assert len(m.verbs.verbs) == 100  # the per-method rows keep today's own cap (128)


def test_operations_are_checked_against_the_advertised_list_read_once():
    asked = []

    def advertised():
        asked.append(1)
        if len(asked) == 1:
            raise RuntimeError('not ready yet')
        return ['state']
    m = metrics.Metrics(operations=advertised)

    async def run():
        for _ in range(3):
            m.end(m.begin({'method': 'antigravity', 'params': {'operation': 'state'}}), 1, True)
    asyncio.run(run())
    assert {k: v['count'] for k, v in m.health()['verbs_by_operation'].items()} == {
        'antigravity.(other)': 1, 'antigravity.state': 2}
    assert len(asked) == 2  # a failed read is asked again; a good one is kept


def test_a_slow_step_names_its_operation_caller_and_peer_pid(tmp_path, monkeypatch):
    """Through a real in-process host: Host.connection passes the packet and the peer's pid to begin, and the step a
    stored Neon read holds the loop for is named by operation, caller and pid; a plain step names none."""
    from claude_headless.host import Host
    from claude_headless import agy_reads

    async def auth():
        return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}

    def builder(run_dir, **kwargs):
        raise AssertionError('no session is launched here')

    real = agy_reads.answer  # the stored-read route on the core since part 1 R2 ([ap:NQ6Z23]; Runtime.changes is gone)

    def slow_answer(*args, **kwargs):
        time.sleep(.06)  # one stored read holding the thread for about 60 ms
        return real(*args, **kwargs)

    async def run():
        host = Host(tmp_path / 'state', tmp_path / 'host.sock', launch_builder=builder, auth_check=auth)
        serving = asyncio.create_task(host.serve())
        try:
            while not host.socket_path.exists():
                await asyncio.sleep(.01)
            monkeypatch.setenv('OC_HOST_CALLER', 'oc_probe')
            client = host_client.Client(host.socket_path)
            await client.acall('health')
            monkeypatch.setattr(agy_reads, 'answer', slow_answer)
            await client.acall('antigravity', operation='changes', since=0, limit=10)
            monkeypatch.delenv('OC_HOST_CALLER')
            monkeypatch.setattr(sys, 'argv', [''])
            return await client.acall('health')
        finally:
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
            host.store.db.close()
            os.close(host.host_lock)
    health = asyncio.run(run())
    assert health['verbs_by_operation']['antigravity.changes']['count'] == 1
    assert health['verbs_by_caller']['oc_probe']['count'] == 2
    assert health['verbs_by_caller']['(unlabelled)']['count'] >= 0  # the last health is counted after it answers
    stalls = [e for e in health['slow_steps']['recent'] if e.get('verb') == 'antigravity']
    assert stalls and stalls[-1]['ms'] >= 55, health['slow_steps']['recent']
    assert (stalls[-1]['operation'], stalls[-1]['caller'], stalls[-1]['peer_pid']) == (
        'antigravity.changes', 'oc_probe', os.getpid())
    assert all({'operation', 'caller', 'peer_pid'} <= set(e) for e in health['slow_steps']['recent'])
