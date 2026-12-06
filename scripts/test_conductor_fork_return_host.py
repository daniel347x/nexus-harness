"""Return-triggered Conductor forks in the host, offline (U3 P2, spec [ap:1AJIEE] §6.3): Host.launch(fork_from,
fork_return_proof) forks the idle Conductor's stored snapshot into a worker carrying the return identity, with the
proof verified outside the launch lock and by fork_base's third branch under it. A changed generation, a wrong
source, a mismatched registry number, a non-Conductor base, an archived base, a missing snapshot and a
self-binding-plus-proof call are all refused before anything registers; a real input that wins the idle race
refuses the fork without interrupting the base and leaves no attempt spent; the same retained UUID is never given
a second native owner. The real build_launch (its argv swapped for the inert fixture CLI), the real Host and its
client gate. No real CLI, no network, never the live host."""
import asyncio
import sys
import uuid
from pathlib import Path

import pytest

from claude_headless.client import Client, HostError
from claude_headless.host import Host
from test_claude_fork_host import files, launch_base, ready, real_builder, started, turn  # noqa: F401
from test_claude_headless_host import auth, send, teardown, until
from test_switchboard_conductor_forks import base_input_race_half, env  # noqa: F401  (P3's half)

RETURN_LABELS = {'kind': 'fork', 'fork_source': 'conductor', 'fork_point': 'return', 'fork_action': 'rf_host01',
                 'fork_attempt': 1, 'fork_creation_key': 'cand-h1', 'fork_return_ids': '["ep-22dd-1"]',
                 'program': '[ap:PROGRM]', 'program_core': 'PROGRM', 'conductor_n': 2, 'conductor_id': None}


def proof(base_row, **over):
    facts = {'schema_version': 1, 'action': 'rf_host01', 'attempt': 1, 'candidate': 'cand-h1',
             'program': '[ap:PROGRM]', 'returns': ['ep-22dd-1'],
             'base': {'id': base_row['execution_id'], 'number': 2, 'generation': base_row['generation']}}
    facts.update(over)
    return facts


async def conductor_idle(client, host, tmp_path):
    """A Claude Conductor on the fixture CLI with one completed turn, now idle: the return fork's base."""
    sid = str(uuid.uuid4())
    row = await client.acall('launch', native_uuid=sid, cwd=str(tmp_path), model='haiku', effort='low',
                             system_prompt='CONDUCTOR PERSONA', role='conductor', agent='conductor',
                             program='[ap:PROGRM]', labels={'kind': 'conductor', 'registry_n': 2,
                                                            'program_core': 'PROGRM'})
    await until(lambda: ready(host, sid))
    await turn(client, host, row, 'a worker returned')
    return row


def test_health_advertises_return_forks(tmp_path):
    async def scenario():
        host, serving, client = await started(tmp_path)
        try:
            health = await client.acall('health')
            assert health['return_fork'] == 1 and health['conductor_fork'] == 1
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_idle_conductor_return_forks_to_worker_with_snapshot(tmp_path, real_builder):
    """The valid proof yields a worker with no socket and no registry row, in the base's cwd, on its model and
    Conductor target, with the return identity labels; the snapshot is byte-identical and the base untouched."""
    async def scenario():
        host, serving, client = await started(tmp_path)
        try:
            base = await conductor_idle(client, host, tmp_path)
            before = files(base['run_dir'])
            sid = str(uuid.uuid4())
            row = await client.acall('launch', native_uuid=sid, cwd=str(tmp_path), model='haiku', effort='low',
                                     role='worker', fork_from=base['execution_id'],
                                     fork_return_proof=proof(base), socket_handle=None, program='[ap:PROGRM]',
                                     context_target=0.7,
                                     labels={**RETURN_LABELS, 'conductor_id': base['execution_id']})
            await until(lambda: ready(host, sid))
            assert row['role'] == 'worker' and row['forked_from'] == base['execution_id']
            assert row['socket'] is None and row['program'] == '[ap:PROGRM]' and row['context_target'] == 0.7
            assert row['labels'] == {**RETURN_LABELS, 'conductor_id': base['execution_id']}
            argv = row['launch']['argv']
            assert argv[-5:] == ['--resume', base['native_uuid'], '--fork-session', '--session-id', sid]
            assert files(row['run_dir']) == before                      # the cache hit needs byte-identical bytes
            assert row['cwd'] == base['cwd'] and row['requested_model'] == base['requested_model']
            after = host.state(base['native_uuid'])
            assert after['role'] == 'conductor' and after['generation'] == base['generation']
            assert after['primary_turn_open'] is not True and files(base['run_dir']) == before
            assert len(host.store.receipts(base['native_uuid'])) == 1    # nothing reached the base
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_what_is_not_this_actions_return_fork_is_refused_before_anything_registers(tmp_path, real_builder):
    async def scenario():
        host, serving, client = await started(tmp_path)
        try:
            base = await conductor_idle(client, host, tmp_path)
            fresh = await launch_base(client, host, tmp_path)            # a worker, no completed turn yet
            await turn(client, host, fresh, 'worker reading')
            other = str(uuid.uuid4())
            sid = str(uuid.uuid4())

            async def refused(match, **kw):
                params = dict(native_uuid=sid, cwd=str(tmp_path), model='haiku', effort='low', role='worker',
                              fork_from=base['execution_id'], fork_return_proof=proof(base))
                params.update(kw)
                with pytest.raises(HostError, match=match):
                    await client.acall('launch', **params)
                assert host.store.get('sessions', sid) is None

            await refused('names base .* not cc-', fork_return_proof=proof(base, base={
                'id': 'cc-' + other, 'number': 2, 'generation': base['generation']}))
            await refused('generation .* is stale', fork_return_proof=proof(base, base={
                'id': base['execution_id'], 'number': 2, 'generation': 99}))
            await refused('registry number', fork_return_proof=proof(base, base={
                'id': base['execution_id'], 'number': 9, 'generation': base['generation']}))
            await refused('is of a Conductor', fork_from=fresh['execution_id'],
                          fork_return_proof=proof(fresh))
            await refused('never a conductor', role='conductor')
            await refused('distinct proofs', fork_self_binding='some-binding')
            await refused('belongs to a return fork', fork_from=None, system_prompt='X')
            await refused('schema version 1', fork_return_proof={'base': {'id': base['execution_id']}})
            session = host.sessions[base['native_uuid']]
            session.update(pending_message_uuids=['held'])
            await refused('cannot be forked now: the base has an input awaiting its result')
            session.update(pending_message_uuids=[], primary_turn_open=True)
            await refused('cannot be forked now: the base is working on its own turn')
            session.update(primary_turn_open=False, archived={'at': 1_000, 'key': 'History/1'})
            await refused('archived on ')
            session.update(archived=None)
            missing = Path(base['run_dir']).rename(tmp_path / 'run_dir_aside')
            await refused("stored run directory is gone")
            missing.rename(base['run_dir'])
            valid = await client.acall('launch', native_uuid=sid, cwd=str(tmp_path), model='haiku', effort='low',
                                       role='worker', fork_from=base['execution_id'], fork_return_proof=proof(base),
                                       labels={**RETURN_LABELS, 'conductor_id': base['execution_id']})
            await until(lambda: ready(host, sid))
            assert valid['role'] == 'worker' and valid['forked_from'] == base['execution_id']
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_base_input_race_and_unknown_launch(tmp_path, real_builder, env):
    """A real input that wins the idle race (the fixture CLI's held input: a genuinely delivered, never-completed
    turn) leaves the fork refused — nothing registered, no attempt consumed — and the base's own input stays exactly
    as it was, never interrupted or released; the retained candidate's UUID never gets a second native owner, and
    the first fork stays whole."""
    async def scenario():
        host, serving, client = await started(tmp_path)
        try:
            base = await conductor_idle(client, host, tmp_path)
            sid = str(uuid.uuid4())

            # the real input wins: held by the fixture CLI, acknowledged, its turn open — as a delivered input is
            mid, _ = await send(client, base, 'hold')
            session = host.sessions[base['native_uuid']]
            await until(lambda: (host.store.get('receipts', base['native_uuid'], mid) or {}).get('acknowledged'))
            with pytest.raises(HostError, match='cannot be forked now'):
                await client.acall('launch', native_uuid=sid, cwd=str(tmp_path), model='haiku', effort='low',
                                   role='worker', fork_from=base['execution_id'], fork_return_proof=proof(base),
                                   labels=RETURN_LABELS)
            assert host.store.get('sessions', sid) is None                 # nothing started, no id registered
            # not interrupted and never released: the input is still pending on the open turn, the process alive
            assert mid in session.record['pending_message_uuids']
            assert not (host.store.get('receipts', base['native_uuid'], mid) or {}).get('completed')
            assert session.process.returncode is None
        finally:
            await teardown(host, serving)

        # once the base is settled, the same retained UUID admits no second native owner; the first fork stays whole
        again = tmp_path / 'settled'
        again.mkdir()
        host, serving, client = await started(again)
        try:
            base = await conductor_idle(client, host, again)
            sid = str(uuid.uuid4())
            row = await client.acall('launch', native_uuid=sid, cwd=str(again), model='haiku', effort='low',
                                     role='worker', fork_from=base['execution_id'], fork_return_proof=proof(base),
                                     labels=RETURN_LABELS)
            await until(lambda: ready(host, sid))
            with pytest.raises(HostError, match='UUID already registered; explicit resume required'):
                await client.acall('launch', native_uuid=sid, cwd=str(again), model='haiku', effort='low',
                                   role='worker', fork_from=base['execution_id'], fork_return_proof=proof(base),
                                   labels=RETURN_LABELS)
            assert host.state(sid)['state'] == 'ready'                     # the first fork is untouched
            await turn(client, host, row, 'the fork handles the return')
            assert host.state(sid)['fork_first_call'] is not None
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())
    base_input_race_half(env)                                   # P3's half: the engine's pending action
