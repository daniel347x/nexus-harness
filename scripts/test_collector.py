"""P2 H2.4: one collector over Claude and Neon, holds/release, typed deciders & binding attestation,
stalled/final bounds, owner re-read, health.lifecycle, and negative postconditions N3/N4/N8/N9."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import os
import secrets
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

import oc_agy
from session_card import (
    CLASSES,
    FINAL_S,
    GRACE,
    PAST_GRACE_SLACK,
    QUIET,
    STALL_BUSY,
    decider,
    stalled_bound,
)
from claude_headless import census, close_task, collector as collector_mod
from claude_headless.antigravity import Delivery, Native, Runtime
from claude_headless.agy_context import Transcript
from claude_headless.collector import (
    BOOT_ID,
    Collector,
    EPOCH_META_KEY,
    MAX_CLOSES_IN_FLIGHT,
    MAX_JUDGEMENTS_PER_TICK,
    resolve_close_decider,
)
from claude_headless.host import Host, NativeSession, SendBusy, witness
from claude_headless.store import Store
from test_agy_feed import execution, put
from test_neon_close_task import PROOF, Process


class FakeClock:
    def __init__(self, mono: float = 1000.0, wall: float = 1_800_000_000.0):
        self.mono = mono
        self.wall = wall

    def monotonic(self) -> float:
        return self.mono

    def clock(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


def _real_proof(pid: int = 424242) -> dict:
    return {'pid': pid, 'start_ticks': '12345', 'boot_id': BOOT_ID}


def _make_harness(tmp_path: Path, *, grace_override=None, clock: FakeClock | None = None):
    """Lightweight Host + Runtime harness on a real Store, with deterministic clocks and no subprocesses."""
    clk = clock or FakeClock()
    store = Store(tmp_path / 'state')
    host_obj = SimpleNamespace(
        root=tmp_path / 'state',
        socket_path=tmp_path / 'host.sock',
        store=store,
        sessions={},
        warm={'uncertain': [], 'pipe': []},
        changed=asyncio.Event(),
        syncer=None,
        catalog=None,
        stopping=False,
        server=SimpleNamespace(),
        monotonic=clk.monotonic,
        supervisor=SimpleNamespace(clock=clk.clock, session_failure=lambda *a: None),
        _hold_locks={},
        close_tasks={},
        release_tasks={},
        releasing={},
        defunct_children=[],
    )
    runtime = Runtime(host_obj)
    host_obj.antigravity = runtime
    col = Collector(host_obj, grace_override=grace_override)
    host_obj.collector = col
    return host_obj, runtime, col, clk


def _make_neon_session(
    host_obj,
    runtime: Runtime,
    tmp_path: Path,
    *,
    sid: str | None = None,
    labels: dict | None = None,
    role: str = 'worker',
    settled_since_mono: float | None = 1000.0,
    episode_closed: bool = True,
    owner: str = 'owned',
    extra_record: dict | None = None,
    source: dict | None = None,
    attach: bool = True,
    binding: str | None = None,
):
    sid = sid or str(uuid.uuid4())
    run_dir = tmp_path / f'agy-{sid[:8]}'
    run_dir.mkdir(parents=True, exist_ok=True)
    proof = _real_proof(400000 + (abs(hash(sid)) % 100000))
    settled_obj = (
        {'mono': settled_since_mono, 'boot_id': BOOT_ID, 'at': host_obj.supervisor.clock()}
        if settled_since_mono is not None else None
    )
    record = execution(
        host_uuid=sid,
        execution_id='agy-' + sid,
        generation=1,
        owner=owner,
        state='ready',
        setup_complete=True,
        choices={'verified': True},
        own_turn='idle',
        fully_idle=True,
        wake_pending=False,
        tasks={'coverage': 'complete', 'items': []},
        schedule_denied=[],
        schedule_scan={'prefix_through': 0, 'live_from': 1, 'requests': {}, 'lost': []},
        native_schedules=[],
        labels={} if labels is None else dict(labels),
        role=role,
        run_dir=str(run_dir),
        pid=proof['pid'],
        process_witness=proof,
        settled_since=settled_obj,
        boundary_at={'mono': host_obj.monotonic(), 'boot_id': BOOT_ID, 'at': host_obj.supervisor.clock()},
        last_input_uuid=str(uuid.uuid4()) if episode_closed else None,
        final_response={'stopReason': 'end_turn'} if episode_closed else None,
        turned_generation=1 if episode_closed else None,
    )
    if binding is not None:
        record['context_binding_hash'] = hashlib.sha256(binding.encode()).hexdigest()
    if extra_record:
        record.update(extra_record)
    put(runtime, record)
    runtime.store.agy_put('source', sid, source if source is not None else {'last_step': 0, 'offset': 0}, 1)
    if not attach:
        return None, record
    session = Native(runtime, record, binding, None)
    session.process = Process()
    session.process.pid = proof['pid']
    session.ready.set()

    async def fake_rpc(method, params):
        session.process.exit()
        return {}

    async def fake_durable():
        return None

    session.rpc = fake_rpc
    session.durable = fake_durable
    runtime.sessions[sid] = session
    return session, record


def _make_claude_session(
    host_obj,
    tmp_path: Path,
    *,
    sid: str | None = None,
    labels: dict | None = None,
    role: str = 'worker',
    settled_since_mono: float | None = 1000.0,
    episode_closed: bool = True,
    owner: str = 'host',
    extra_record: dict | None = None,
    attach: bool = True,
    binding: str | None = None,
):
    sid = sid or str(uuid.uuid4())
    proof = _real_proof(500000 + (abs(hash(sid)) % 100000))
    record = {
        'execution_id': 'cc-' + sid,
        'native_uuid': sid,
        'generation': 1,
        'owner': owner,
        'state': 'ready',
        'initialized': True,
        'role': role,
        'labels': {} if labels is None else dict(labels),
        'pid': proof['pid'],
        'process_witness': proof,
        'native_session_state': 'idle',
        'native_state_required': True,
        'background_level_known': True,
        'background_tasks': {},
        'background_unsettled': False,
        'primary_turn_open': False,
        'last_input_uuid': str(uuid.uuid4()) if episode_closed else None,
        'last_outcome': None,
        'settled_since': settled_since_mono,
        'launch': {'collector_envelope': {'eligible': True}},
        'native_effective_settings_generation': 1,
        'native_effective_settings': {
            'autoCompactEnabled': False, 'idleCompaction': False,
            'autoMemoryEnabled': False, 'fastMode': False,
            'env': {'DISABLE_CRON': '1', 'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS': '1'},
        },
        'native_state_pushes': 1 if episode_closed else 0,
        'pending_message_uuids': [],
        'pending_control_requests': [],
        'pending_native_requests': {},
    }
    if binding is not None:
        record['context_binding_sha256'] = hashlib.sha256(binding.encode()).hexdigest()
    if extra_record:
        record.update(extra_record)
    host_obj.store.put('sessions', sid, record)
    if not attach:
        return None, record
    proc = Process()
    proc.pid = proof['pid']
    session = SimpleNamespace(
        sid=sid,
        generation=1,
        host=host_obj,
        store=host_obj.store,
        record=record,
        process=proc,
        command_lock=asyncio.Lock(),
        collection_in_progress=False,
        settled_since=settled_since_mono,
        boundary_mono=host_obj.monotonic(),
        tasks=[],
        lock_fd=None,
        work_revision=1,
        writes=asyncio.Queue(),
        input_ended=asyncio.Event(),
    )

    def update(**values):
        record.update(values)
        host_obj.store.put('sessions', sid, record)
        host_obj.collector.note(record['execution_id'])

    def event(kind, detail=None, **raw):
        return host_obj.store.event(sid, 1, kind, detail, **raw)

    session.update = update
    session.event = event
    host_obj.sessions[sid] = session
    return session, record


async def _drain_collector_tasks(col: Collector, runtime: Runtime) -> None:
    for _ in range(10):
        tasks = [t for t in [*col.tasks.values(), *getattr(runtime, 'close_tasks', {}).values()] if not t.done()]
        if not tasks:
            break
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)


# ---------------------------------------------------------------------------------- 1. Class graces & K1 unknown (§4.2)


@pytest.mark.parametrize('cls,labels,role,grace_s', [
    ('job', {'kind': 'seat'}, 'worker', 10),
    ('job', {'kind': 'desk', 'memory_role': 'desk'}, 'worker', 10),
    ('base', {'kind': 'warm'}, 'worker', 12),
    ('conductor', {'kind': 'conductor'}, 'worker', 20),
    ('manager', {}, 'Manager', 25),
    ('standing', {'standing_role': 'allocator'}, 'worker', 22),
    ('unknown', {}, 'worker', 30),
])
def test_every_class_closes_at_its_grace_and_not_before(tmp_path, monkeypatch, cls, labels, role, grace_s):
    """§6 H2.4: one session per class row of §4.2 closes at its grace and not before; unknown raises class_unknown once."""
    async def scenario():
        overrides = {'job': 10, 'base': 12, 'conductor': 20, 'manager': 25, 'standing': 22, 'unknown': 30}
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override=overrides)
        closed = []

        async def fake_neon_close(eid, generation, decider_obj, mode):
            closed.append((eid, generation, decider_obj, mode))
            sid = eid[4:]
            rec = runtime.sessions[sid].record
            rec['close'] = {'state': 'closed', 'decider': decider_obj, 'generation': generation}
            rec['owner'] = 'gone'
            runtime.sessions.pop(sid, None)

        monkeypatch.setattr(col, '_run_neon_close', fake_neon_close)
        session, rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels=labels, role=role, settled_since_mono=clk.mono)
        try:
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert closed == []
            if cls == 'unknown':
                # K1: class_unknown raised once on first settled judgement
                items = [i for i in rec.get('items', []) if i['reason'] == 'class_unknown']
                assert len(items) == 1
            else:
                assert not any(i['reason'] == 'class_unknown' for i in rec.get('items', []))
            clk.advance(grace_s - 0.5)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert closed == []
            if cls == 'unknown':
                # Still only one class_unknown item, never duplicated
                col.note(rec['execution_id'])
                col.tick()
                assert len([i for i in rec.get('items', []) if i['reason'] == 'class_unknown']) == 1
            clk.advance(0.6)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert len(closed) == 1
            eid, gen, dec, mode = closed[0]
            assert eid == rec['execution_id'] and gen == 1 and mode == 'automatic'
            assert dec == {'kind': 'collector', 'ref': f'grace:{cls}:{grace_s}', 'attested': True}
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


def test_legacy_desk_card_is_a_job_and_clears_its_class_unknown_item(tmp_path):
    """A pre-stamp Claude Desk run uses the job grace and ends its old classification cause on judgement."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path)
        session, rec = _make_claude_session(
            host_obj, tmp_path, labels={'kind': 'desk', 'memory_role': 'desk'}, settled_since_mono=clk.mono)
        collector_mod.write_item(rec, 'class_unknown', raised_at=clk.wall - 60)
        try:
            card = col._load_candidate(rec['execution_id'])[-1]
            assert card['class'] == 'job'
            gate = col.check_automatic(card, clk.mono)
            assert gate['code'] == 'grace' and gate['eligible_at'] == clk.mono + GRACE['job']
            assert GRACE['job'] == 900
            col.tick()
            assert len(rec['items']) == 1
            assert rec['items'][0]['disposed'] == {
                'by': decider('collector', 'cause_gone', attested=True), 'how': 'cause_gone', 'at': clk.wall}
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


def test_standing_and_base_without_holds_close_at_grace_for_claude_and_neon(tmp_path, monkeypatch):
    """§6 H2.4: a standing and a base session with no hold close at their grace on both runtimes."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override={'base': 5, 'standing': 8})
        claude_closed, neon_closed = [], []

        async def fake_claude_collect(session, dec):
            claude_closed.append((session.record['execution_id'], dec))
            session.record['close'] = {'state': 'closed', 'decider': dec, 'generation': 1}
            session.record['owner'] = 'gone'
            host_obj.sessions.pop(session.sid, None)

        async def fake_neon_close(eid, generation, dec, mode):
            neon_closed.append((eid, dec, mode))
            rec = runtime.sessions[eid[4:]].record
            rec['close'] = {'state': 'closed', 'decider': dec, 'generation': 1}
            rec['owner'] = 'gone'
            runtime.sessions.pop(eid[4:], None)

        monkeypatch.setattr(col, '_run_claude_collect', fake_claude_collect)
        monkeypatch.setattr(col, '_run_neon_close', fake_neon_close)

        _make_claude_session(host_obj, tmp_path, labels={'kind': 'warm'}, settled_since_mono=clk.mono)
        _make_neon_session(host_obj, runtime, tmp_path, labels={'standing_role': 'watcher'}, settled_since_mono=clk.mono)
        try:
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert not claude_closed and not neon_closed
            clk.advance(5.1)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert len(claude_closed) == 1 and claude_closed[0][1]['ref'] == 'grace:base:5'
            assert not neon_closed
            clk.advance(3.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert len(neon_closed) == 1 and neon_closed[0][1]['ref'] == 'grace:standing:8'
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 2. Holds, release, expiry (§4.11)


def test_standing_hold_blocks_release_starts_grace_and_stays_expiry_releases(tmp_path, monkeypatch):
    """§6 H2.4: standing hold blocks, release starts grace, expired stays hold is released by collector."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override={'standing': 10, 'job': 10})
        closed = []

        async def fake_neon_close(eid, generation, dec, mode):
            closed.append((eid, dec))
            sid = eid[4:]
            rec = runtime.sessions[sid].record
            rec['close'] = {'state': 'closed', 'decider': dec, 'generation': 1}
            rec['owner'] = 'gone'
            runtime.store.agy_put('execution', sid, rec)
            runtime.sessions.pop(sid, None)

        monkeypatch.setattr(col, '_run_neon_close', fake_neon_close)
        s_tenure, r_tenure = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'standing_role': 'allocator'}, settled_since_mono=clk.mono)
        s_stays, r_stays = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)
        try:
            # Admit tenure hold -> clears settled_since, blocks collection past grace.
            res = await runtime.hold(**{
                'execution_id': r_tenure['execution_id'], 'class': 'tenure', 'ref': 'allocator:main',
                'decider': decider('keeper', 'claim:1'),
            })
            assert res['hold']['class'] == 'tenure' and r_tenure['settled_since'] is None

            # Validation: bad class, past expiry, unknown param (N9).
            with pytest.raises(ValueError):
                await runtime.hold(**{'execution_id': r_tenure['execution_id'], 'class': 'bogus', 'ref': 'x'})
            with pytest.raises(ValueError):
                await runtime.hold(**{
                    'execution_id': r_tenure['execution_id'], 'class': 'stays', 'ref': 'item:1',
                    'expiry': clk.wall - 1,
                })
            with pytest.raises(ValueError):
                await runtime.dispatch('hold', execution_id=r_tenure['execution_id'],
                                       **{'class': 'tenure', 'ref': 'x', 'item': 1})

            # Admit stays hold expiring in 20 s.
            await runtime.hold(**{
                'execution_id': r_stays['execution_id'], 'class': 'stays', 'ref': 'item:1',
                'expiry': clk.wall + 20.0, 'decider': decider('watch_seat', 'item:1'),
            })

            # Advance 15 s (past 10 s grace, before 20 s stays expiry): neither closes.
            col.tick()
            clk.advance(15.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert closed == []

            # Release tenure hold: restarts settled clock at now (t=1015), closes at t=1025, not at t=1024.
            rel = await runtime.release(
                execution_id=r_tenure['execution_id'], ref='allocator:main', decider=decider('keeper', 'end:1'))
            assert rel['released'] is True and r_tenure['settled_since']['mono'] == clk.mono

            # No-such-hold returns released=False cleanly.
            missing = await runtime.release(
                execution_id=r_tenure['execution_id'], ref='nonexistent', decider=decider('keeper', 'end:2'))
            assert missing['released'] is False and missing['reason'] == 'no such hold'

            # Advance 6 s (t=1021): stays hold expired at t=1020 -> collector releases it with collector/expiry!
            clk.advance(6.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert r_stays['holds'][0]['released']['decider'] == {'kind': 'collector', 'ref': 'expiry', 'attested': True}
            assert r_stays['settled_since']['mono'] == clk.mono
            assert closed == []  # neither reached grace yet

            # Advance 4.5 s (t=1025.5): tenure reaches grace (1015 + 10); stays still needs until 1031.
            clk.advance(4.5)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert [c[0] for c in closed] == [r_tenure['execution_id']]

            # Advance 6 s (t=1031.5): stays closes after grace from its expiry release.
            clk.advance(6.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert [c[0] for c in closed] == [r_tenure['execution_id'], r_stays['execution_id']]
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


def test_hold_on_closing_closed_and_forgotten_sessions(tmp_path):
    """§4.11: hold is admitted on closing/closed (resumable) sessions, refused 'forgotten' on tombstones."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path)
        _, rec_closed = _make_neon_session(
            host_obj, runtime, tmp_path, owner='gone',
            extra_record={'state': 'closed', 'close': {'state': 'closed', 'generation': 1}}, attach=False)
        _, rec_forgotten = _make_neon_session(
            host_obj, runtime, tmp_path, owner='gone',
            extra_record={'archived': {'at': 1000, 'decider': decider('history', 'trim:1')}}, attach=False)
        try:
            ans = await runtime.hold(**{
                'execution_id': rec_closed['execution_id'], 'class': 'base', 'ref': 'warm:1',
                'decider': decider('keeper', 'claim'),
            })
            assert ans['hold']['ref'] == 'warm:1'
            stored = host_obj.store.agy_get('execution', rec_closed['host_uuid'])
            assert len(stored['holds']) == 1

            with pytest.raises(RuntimeError, match='forgotten') as exc_info:
                await runtime.hold(**{
                    'execution_id': rec_forgotten['execution_id'], 'class': 'base', 'ref': 'warm:2',
                })
            assert getattr(exc_info.value, 'code', None) == 'forgotten'
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 3. Pacing & no timer re-judge (§4.1)


def test_pacing_caps_judgements_at_16_and_closes_in_flight_at_4(tmp_path, monkeypatch):
    """§6 H2.4: at most 16 judgements per tick and 4 closes in flight across Claude and Neon."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override=5)
        gates = []
        started = []

        async def slow_neon_close(eid, gen, dec, mode):
            started.append(eid)
            ev = asyncio.Event()
            gates.append(ev)
            await ev.wait()
            runtime.sessions[eid[4:]].record['close'] = {'state': 'closed', 'decider': dec, 'generation': 1}
            runtime.sessions[eid[4:]].record['owner'] = 'gone'
            runtime.sessions.pop(eid[4:], None)

        async def slow_claude_collect(session, dec):
            started.append(session.record['execution_id'])
            ev = asyncio.Event()
            gates.append(ev)
            await ev.wait()
            session.record['close'] = {'state': 'closed', 'decider': dec, 'generation': 1}
            session.record['owner'] = 'gone'
            host_obj.sessions.pop(session.sid, None)

        monkeypatch.setattr(col, '_run_neon_close', slow_neon_close)
        monkeypatch.setattr(col, '_run_claude_collect', slow_claude_collect)

        for i in range(20):
            _make_neon_session(host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)
        for i in range(5):
            _make_claude_session(host_obj, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)
        try:
            # Initial tick seeds 25 sessions but judges at most 16.
            assert col.tick() == MAX_JUDGEMENTS_PER_TICK
            assert col.tick() == 25 - MAX_JUDGEMENTS_PER_TICK
            assert col.tick() == 0  # no timer re-judge without card change or deadline

            # Advance past grace: all 25 deadlines fire, but closes in flight are capped at 4.
            clk.advance(6.0)
            col.tick()
            await asyncio.sleep(0)
            assert len(started) == MAX_CLOSES_IN_FLIGHT
            assert col.closes_in_flight() == MAX_CLOSES_IN_FLIGHT

            # Release the 4 in-flight closes -> next tick admits up to 4 more.
            for ev in list(gates):
                ev.set()
            gates.clear()
            await _drain_collector_tasks(col, runtime)
            clk.advance(1.5)
            col.tick()
            await asyncio.sleep(0)
            assert len(started) == MAX_CLOSES_IN_FLIGHT * 2
            for ev in list(gates):
                ev.set()
            await _drain_collector_tasks(col, runtime)
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


def test_refusal_is_rejudged_only_on_card_change_or_deadline(tmp_path):
    """§6 H2.4: a refused session is never re-judged on a timer between card changes and deadlines."""
    host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override=10)
    _, rec = _make_neon_session(
        host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
        extra_record={'own_turn': 'running'})
    try:
        assert col.tick() == 1
        # Advance 10 s (well below STALL_BUSY=1800) across 10 ticks: zero re-judgements!
        for _ in range(10):
            clk.advance(1.0)
            assert col.tick() == 0
        # Card change enqueues one judgement.
        col.note(rec['execution_id'])
        assert col.tick() == 1
        assert col.tick() == 0
    finally:
        host_obj.store.db.close()


# ---------------------------------------------------------------------------------- 4. Epoch across restart (FA-1)


def test_collector_epoch_protects_restored_spans_and_persists_across_same_boot_restart(tmp_path, monkeypatch):
    """§6 H2.4: restored settled span older than grace waits until epoch + grace; second start on same boot keeps epoch."""
    async def scenario():
        clk = FakeClock(mono=5000.0)
        host_obj, runtime, col, _ = _make_harness(tmp_path, grace_override={'job': 30}, clock=clk)
        closed = []

        async def fake_neon_close(eid, gen, dec, mode):
            closed.append(eid)
            runtime.sessions.pop(eid[4:], None)

        monkeypatch.setattr(col, '_run_neon_close', fake_neon_close)
        # Restored settled_since from long before this collector's first start on this boot.
        _, rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=100.0)
        try:
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert closed == []  # protected by epoch=5000!
            stored_epoch = host_obj.store.meta_get(EPOCH_META_KEY)
            assert stored_epoch == {'boot_id': BOOT_ID, 'mono': 5000.0}

            clk.advance(29.0)  # 5029 < 5000 + 30
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert closed == []

            # Simulate warm restart on same boot at t=5031: second Collector reads stored epoch=5000.0!
            clk.advance(2.0)  # 5031 >= 5000 + 30
            col2 = Collector(host_obj, grace_override={'job': 30})
            monkeypatch.setattr(col2, '_run_neon_close', fake_neon_close)
            assert col2.ensure_epoch() == 5000.0
            col2.tick()
            await _drain_collector_tasks(col2, runtime)
            assert closed == [rec['execution_id']]
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 5. never_started & items (§4.8)


def test_never_started_job_raises_item_while_never_started_manager_closes_at_grace(tmp_path, monkeypatch):
    """§6 H2.4: a never-started job raises never_started at QUIET; a never-started manager closes at its grace."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override={'job': 10, 'manager': 15})
        closed = []

        async def fake_neon_close(eid, gen, dec, mode):
            closed.append(eid)
            runtime.sessions.pop(eid[4:], None)

        monkeypatch.setattr(col, '_run_neon_close', fake_neon_close)
        _, r_job = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono, episode_closed=False)
        _, r_mgr = _make_neon_session(
            host_obj, runtime, tmp_path, role='Manager', labels={}, settled_since_mono=clk.mono, episode_closed=False)
        try:
            col.tick()
            clk.advance(20.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert closed == [r_mgr['execution_id']]  # manager closes at grace=15
            assert not r_job.get('items')  # QUIET=600 not reached yet

            clk.advance(QUIET - 19.0)
            col.tick()
            open_items = [i for i in r_job.get('items', []) if i['disposed'] is None]
            assert [i['reason'] for i in open_items] == ['never_started']

            # Item uniqueness: re-judging never adds a second open never_started.
            col.note(r_job['execution_id'])
            col.tick()
            assert len([i for i in r_job['items'] if i['disposed'] is None and i['reason'] == 'never_started']) == 1

            # Cause gone ends the item; cause returning raises a fresh one.
            r_job['last_input_uuid'] = str(uuid.uuid4())
            col.note(r_job['execution_id'])
            col.tick()
            assert r_job['items'][0]['disposed']['how'] == 'cause_gone'

            r_job['last_input_uuid'] = None
            col.note(r_job['execution_id'])
            col.tick()
            assert len(r_job['items']) == 2
            assert r_job['items'][1]['disposed'] is None and r_job['items'][1]['reason'] == 'never_started'
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 6. Deciders, binding, N8 & N9


def test_binding_attestation_forced_close_refusals_and_oc_agy_close(tmp_path, monkeypatch):
    """§6 H2.4: verified binding attests manager/session; force refuses unknown/collector/keeper; authority/item refused."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path)
        mgr_binding = secrets.token_urlsafe(32)
        job_binding = secrets.token_urlsafe(32)
        mgr_sess, mgr_rec = _make_claude_session(host_obj, tmp_path, role='Manager', binding=mgr_binding)
        job_sess, job_rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, binding=job_binding)
        target_sess, target_rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, extra_record={'own_turn': 'running'})
        try:
            # Verified Manager binding overrides caller-supplied decider and sets attested=True.
            d_mgr = resolve_close_decider(
                host_obj, decider('dan', 'ignored', attested=True), binding=mgr_binding, force=True)
            assert d_mgr == {'kind': 'manager', 'ref': mgr_rec['execution_id'], 'attested': True}

            # Verified non-Manager Neon binding sets kind='session', attested=True.
            d_job = resolve_close_decider(host_obj, None, binding=job_binding, force=True)
            assert d_job == {'kind': 'session', 'ref': job_rec['execution_id'], 'attested': True}

            # External caller cannot self-attest without a valid live binding.
            d_ext = resolve_close_decider(host_obj, {'kind': 'dan', 'ref': 'cli', 'attested': True}, force=True)
            assert d_ext == {'kind': 'dan', 'ref': 'cli', 'attested': False}

            # Forced operator close refuses unknown, collector and keeper (even with attested=True passed).
            for forbidden in (None, decider('unknown'), decider('collector', 'x', attested=True), decider('keeper')):
                with pytest.raises(ValueError):
                    resolve_close_decider(host_obj, forbidden, force=True)
                with pytest.raises(ValueError):
                    await runtime.dispatch(
                        'close', execution_id=target_rec['execution_id'], force=True, decider=forbidden)

            # authority and item (N9) are refused by both Runtime.dispatch/close and oc_agy.close.
            with pytest.raises(ValueError, match='authority is replaced by decider'):
                await runtime.dispatch('close', execution_id=target_rec['execution_id'], authority='legacy')
            with pytest.raises(ValueError, match='authority is replaced by decider'):
                await runtime.close(target_rec['execution_id'], authority='legacy')
            with pytest.raises(ValueError, match='unexpected close parameters'):
                await runtime.dispatch('close', execution_id=target_rec['execution_id'], item='item:1')
            with pytest.raises(ValueError, match='unexpected close parameters'):
                await runtime.dispatch('close', execution_id=target_rec['execution_id'], _internal_mode='final')

            # N9: dispose_item does not exist on Host or Runtime.
            assert not hasattr(Host, 'dispose_item') and not hasattr(Runtime, 'dispose_item')

            # oc_agy.close thin client: refuses authority, omits decider/binding when None (mixed-version safe).
            seen_calls = []

            class StubHost:
                def call(self, method, **params):
                    seen_calls.append((method, params))
                    return {'closed': True}

            with pytest.raises(ValueError, match='authority is replaced by decider'):
                oc_agy.close(StubHost(), target_rec['execution_id'], force=True, authority='old')
            oc_agy.close(StubHost(), target_rec['execution_id'])
            assert seen_calls[-1] == ('antigravity', {
                'operation': 'close', 'execution_id': target_rec['execution_id'],
                'only_if_idle': True, 'force': False, 'timeout': 30.0,
            })
            oc_agy.close(StubHost(), target_rec['execution_id'], force=True,
                         decider=decider('dan', 'ok'), binding='tok')
            assert seen_calls[-1][1]['decider'] == decider('dan', 'ok')
            assert seen_calls[-1][1]['binding'] == 'tok'

            # Forced Neon close with verified Manager binding succeeds on busy target and records attested decider (N8).
            monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (target_sess.process.exit() or True))
            monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
                'processes': [], 'defunct_children': [], 'lock_holders': []})
            monkeypatch.setattr(census, 'end_orphans', lambda record: [])
            monkeypatch.setattr(census, 'frontend_alive', lambda record: target_sess.process.returncode is None)
            ans = await runtime.dispatch(
                'close', execution_id=target_rec['execution_id'], force=True, binding=mgr_binding)
            assert ans['closed'] is True
            assert ans['close']['decider'] == {'kind': 'manager', 'ref': mgr_rec['execution_id'], 'attested': True}
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 7. N4 spy test (no observing calls)


def test_n4_collector_never_calls_state_observe_reconcile_or_agy_records_walk(tmp_path, monkeypatch):
    """§4.13 N4: collector makes zero calls to Runtime.state, Transcript.observe, Delivery.reconcile, or agy_records."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override=10)
        _make_neon_session(host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)
        _make_neon_session(host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
                           extra_record={'own_turn': 'running'})
        _make_claude_session(host_obj, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)

        def forbidden(name):
            def boom(*args, **kwargs):
                pytest.fail(f'N4 violation: collector called {name}')
            return boom

        from claude_headless import agy_reads
        monkeypatch.setattr(agy_reads, 'answer', forbidden('agy_reads.answer'))
        monkeypatch.setattr(Runtime, 'reconcile_owned', forbidden('Runtime.reconcile_owned'))
        monkeypatch.setattr(Transcript, 'observe', forbidden('Transcript.observe'))
        monkeypatch.setattr(Delivery, 'reconcile', forbidden('Delivery.reconcile'))
        monkeypatch.setattr(host_obj.store, 'agy_records', forbidden('Store.agy_records'))
        monkeypatch.setattr(col, '_run_neon_close', lambda *a: asyncio.sleep(0))
        monkeypatch.setattr(col, '_run_claude_collect', lambda *a: asyncio.sleep(0))
        try:
            col.tick()
            clk.advance(5.0)
            col.tick()
            health = col.health()
            assert health['resident']['job'] == 3
            clk.advance(6.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 8. Stalled deadlines & K5 (§4.1)


@pytest.mark.parametrize('code,extra,expected_bound', [
    ('own_turn', {'own_turn': 'running'}, STALL_BUSY),
    ('pending_input', {'pending_inputs': ['m-1'], 'own_turn': 'idle', 'last_input_uuid': None}, QUIET),
    ('wake_due', {'wake_pending': True}, STALL_BUSY),
    ('retry', {'native_retry_active': True}, STALL_BUSY),
    ('not_ready', {'state': 'starting', 'setup_complete': False}, QUIET),
])
def test_stalled_deadlines_raise_at_bound_move_on_boundary_and_end_when_clear(
        tmp_path, code, extra, expected_bound):
    """§6 H2.4 rev 2.4: stalled:<code> raises at stalled_bound and not before, boundary moves it, clear ends it."""
    host_obj, runtime, col, clk = _make_harness(tmp_path)
    # Note: for pending_input with empty active_response, episode is open -> card.turn idle, episode open -> own_turn!
    # So test pending_input via Claude (or Neon record with closed episode and recovery/pending).
    if code == 'pending_input':
        sess, rec = _make_claude_session(
            host_obj, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
            extra_record={'pending_message_uuids': ['m-1'], 'primary_turn_open': False})
        is_claude = True
    else:
        sess, rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None, extra_record=extra)
        is_claude = False
    try:
        col.tick()
        clk.advance(expected_bound - 1.0)
        col.tick()
        assert not [i for i in rec.get('items', []) if i['reason'] == f'stalled:{code}']

        # A new native boundary moves the deadline forward!
        if is_claude:
            sess.boundary_mono = clk.mono
        else:
            rec['boundary_at'] = {'mono': clk.mono, 'boot_id': BOOT_ID, 'at': clk.wall}
        col.note(rec['execution_id'])
        col.tick()
        clk.advance(expected_bound - 1.0)
        col.tick()
        assert not [i for i in rec.get('items', []) if i['reason'] == f'stalled:{code}']

        # Crossing the moved bound raises stalled:<code>.
        clk.advance(2.0)
        col.tick()
        opened = [i for i in rec.get('items', []) if i['disposed'] is None and i['reason'] == f'stalled:{code}']
        assert len(opened) == 1

        # Clearing the code ends the item with cause_gone.
        if is_claude:
            rec['pending_message_uuids'] = []
            rec['settled_since'] = clk.mono
        else:
            rec.update(own_turn='idle', wake_pending=False, native_retry_active=False,
                       state='ready', setup_complete=True,
                       settled_since={'mono': clk.mono, 'boot_id': BOOT_ID, 'at': clk.wall})
        col.note(rec['execution_id'])
        col.tick()
        assert rec['items'][0]['disposed']['how'] == 'cause_gone'
    finally:
        host_obj.store.db.close()


def test_stalled_advisory_bound_and_recon_class_5_ignores_polling_reader_k5(tmp_path):
    """§6 H2.4 rev 2.4: advisory stalls at grace; RECON class 5 (Stop seen, pending input, no reply) stalls at QUIET
    even while a polling reader moves updated_at with no native boundary (K5)."""
    host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override={'job': 45})
    # 1. Advisory on Claude: setting_control_pending -> advisory code -> stalled_bound == grace (45 s).
    _, r_adv = _make_claude_session(
        host_obj, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
        extra_record={'setting_control_pending': True})
    # 2. RECON class 5: Neon turn idle (Stop seen), pending input still open (no reply) -> own_turn with turn idle -> QUIET!
    _, r_c5 = _make_neon_session(
        host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
        extra_record={'own_turn': 'idle', 'pending_inputs': ['mid-stuck']})
    try:
        col.tick()
        clk.advance(44.0)
        col.tick()
        assert not r_adv.get('items')
        clk.advance(2.0)
        col.tick()
        assert [i['reason'] for i in r_adv['items'] if i['disposed'] is None] == ['stalled:advisory']

        # K5: simulate a polling reader rewriting updated_at without moving boundary_at.
        for _ in range(5):
            clk.advance(150.0)
            r_c5['updated_at'] = clk.wall
            col.note(r_c5['execution_id'])
            col.tick()
        assert not [i for i in r_c5.get('items', []) if i['reason'] == 'stalled:own_turn']
        clk.advance(QUIET - 750.0 + 10.0)  # crosses QUIET (900 s) since initial boundary
        col.tick()
        assert [i['reason'] for i in r_c5['items'] if i['disposed'] is None] == ['stalled:own_turn']
    finally:
        host_obj.store.db.close()


# ---------------------------------------------------------------------------------- 9. Final bound (48 h, mode='final')


def test_final_bound_closes_unheld_non_manager_and_respects_all_protections(tmp_path, monkeypatch):
    """§6 H2.4 rev 2.4: mode='final' at 48 h with collector ref final:<reason>:item:<n>; prevented by boundary,
    any hold, settled card, Manager, or absent frontend."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path)
        neon_finals, claude_finals = [], []

        async def fake_neon_close(eid, gen, dec, mode):
            neon_finals.append((eid, dec, mode))
            runtime.sessions.pop(eid[4:], None)

        async def fake_claude_final(sid, gen, dec):
            claude_finals.append(('cc-' + sid, dec))
            host_obj.sessions.pop(sid, None)

        monkeypatch.setattr(col, '_run_neon_close', fake_neon_close)
        monkeypatch.setattr(col, '_run_claude_final_close', fake_claude_final)

        # (a) Eligible Neon job stuck in own_turn -> stalled:own_turn -> final after 48 h.
        _, r_job = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
            extra_record={'own_turn': 'running'})
        # (b) Manager stuck in own_turn -> NEVER final-closed.
        _, r_mgr = _make_neon_session(
            host_obj, runtime, tmp_path, role='Manager', labels={}, settled_since_mono=None,
            extra_record={'own_turn': 'running'})
        # (c) Held job stuck in own_turn -> NEVER final-closed while held.
        _, r_held = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
            extra_record={'own_turn': 'running'})
        await runtime.hold(**{'execution_id': r_held['execution_id'], 'class': 'stays', 'ref': 'item:1'})
        # (d) Active boundary job -> boundary within 48 h resets final clock.
        _, r_active = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
            extra_record={'own_turn': 'running'})
        # (e) Absent frontend owner_uncertain -> NEVER final-closed.
        _, r_absent = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None, owner='unknown',
            extra_record={'owner_evidence': {'frontend': 'absent', 'process_absent': True, 'lock_held': True}},
            attach=False)
        host_obj.antigravity.warm['uncertain'].append(r_absent['execution_id'])
        # (f) Eligible Claude job with collection_refused -> final after 48 h.
        _, r_cc = _make_claude_session(
            host_obj, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono,
            extra_record={'native_effective_settings': None})
        try:
            col.tick()
            # Raise stalled:own_turn at STALL_BUSY (1800 s).
            clk.advance(STALL_BUSY + 1.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert neon_finals == [] and claude_finals == []

            # Advance 40 h: bump r_active's boundary at 40 h.
            clk.advance(40 * 3600)
            r_active['boundary_at'] = {'mono': clk.mono, 'boot_id': BOOT_ID, 'at': clk.wall}
            col.note(r_active['execution_id'])
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert neon_finals == [] and claude_finals == []

            # Advance 9 h (total 49 h past item raising for job/mgr/held/absent/cc; only 9 h since r_active boundary).
            clk.advance(9 * 3600)
            col.tick()
            await _drain_collector_tasks(col, runtime)

            assert len(neon_finals) == 1
            eid, dec, mode = neon_finals[0]
            assert eid == r_job['execution_id'] and mode == 'final'
            assert dec == {'kind': 'collector', 'ref': 'final:stalled:own_turn:item:1', 'attested': True}

            assert len(claude_finals) == 1
            ceid, cdec = claude_finals[0]
            assert ceid == r_cc['execution_id']
            assert cdec['kind'] == 'collector' and cdec['attested'] is True
            assert cdec['ref'].startswith('final:collection_refused:no_settings_readback:item:')

            # Manager, held job, active-boundary job, and absent frontend all untouched!
            assert r_mgr['host_uuid'] in runtime.sessions
            assert r_held['host_uuid'] in runtime.sessions
            assert r_active['host_uuid'] in runtime.sessions
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 10. Claude boundary_mono & close_input


def test_claude_boundary_mono_moves_only_on_native_frames_never_control_traffic(tmp_path):
    """§6 H2.4 rev 2.4: NativeSession.boundary_mono moves on native frames only, never on control traffic."""
    clk = FakeClock(mono=200.0)
    store = Store(tmp_path / 'state')
    try:
        host_obj = SimpleNamespace(
            store=store,
            monotonic=clk.monotonic,
            supervisor=SimpleNamespace(clock=clk.clock, clear_silence=lambda sid: None,
                                       quota_wake=SimpleNamespace(observe=lambda *a: None)),
            changed=asyncio.Event(),
            catalog=None,
            collector=SimpleNamespace(note=lambda eid: None),
            sessions={},
        )
        sid = str(uuid.uuid4())
        rec = {
            'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1,
            'owner': 'host', 'state': 'ready', 'initialized': True,
            'pending_message_uuids': [], 'pending_control_requests': [], 'pending_native_requests': {},
            'items': [{'key': ['cc-' + sid, 1, 'stalled:own_turn'], 'reason': 'stalled:own_turn',
                       'raised_at': 100.0, 'detail': {}, 'disposed': None}],
        }
        (tmp_path / 'state' / sid / 'g000001').mkdir(parents=True, exist_ok=True)
        store.put('sessions', sid, rec)
        proc = SimpleNamespace(pid=999999, returncode=None, stdin=None)
        session = NativeSession(host_obj, rec, proc, None)
        assert session.boundary_mono is None

        # Control response does NOT advance boundary_mono or end stalled:* item!
        clk.advance(50.0)
        ctrl = b'{"type":"control_response","response":{"subtype":"success","request_id":"r1","response":{}}}\n'
        off = store.append_bytes(sid, 1, 'stdout', ctrl)
        session.frame(ctrl, off, len(ctrl))
        assert session.boundary_mono is None
        assert session.record['items'][0]['disposed'] is None

        # Native assistant frame DOES advance boundary_mono and ends open stalled:* item!
        clk.advance(10.0)
        asst = b'{"type":"assistant","uuid":"u1","message":{"id":"m1","role":"assistant","content":[]}}\n'
        off = store.append_bytes(sid, 1, 'stdout', asst)
        session.frame(asst, off, len(asst))
        assert session.boundary_mono == clk.mono
        assert session.record['items'][0]['disposed']['how'] == 'cause_gone'
    finally:
        store.db.close()


def test_claude_force_close_input_and_unknown_owner_witness_close(tmp_path, monkeypatch):
    """§4.3 / §4.11: Claude close_input supports decider, binding, force=True (skipping blockers & witness terminate)."""
    async def scenario():
        clk = FakeClock()
        async def auth():
            return {'subscriptionType': 'max', 'cli_version': '2.1.300'}
        host_obj = Host(tmp_path / 'state', tmp_path / 'h.sock', auth_check=auth,
                        monotonic=clk.monotonic, clock=clk.clock)
        host_obj.server = SimpleNamespace()
        try:
            # 1. Live busy Claude session: normal close_input fails blockers; force=True with operator decider succeeds.
            sid = str(uuid.uuid4())
            rec = {
                'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1,
                'owner': 'host', 'state': 'ready', 'initialized': True, 'primary_turn_open': True,
                'pending_message_uuids': ['m1'], 'pending_control_requests': [], 'pending_native_requests': {},
                'pid': PROOF['pid'], 'process_witness': _real_proof(),
            }
            host_obj.store.put('sessions', sid, rec)
            proc = Process()
            session = NativeSession(host_obj, rec, proc, None)
            host_obj.sessions[sid] = session

            with pytest.raises(RuntimeError, match='unsettled work'):
                await host_obj.dispatch({'method': 'close_input', 'params': {'execution_id': 'cc-' + sid, 'generation': 1}})
            with pytest.raises(ValueError):
                await host_obj.dispatch({'method': 'close_input', 'params': {
                    'execution_id': 'cc-' + sid, 'generation': 1, 'force': True, 'decider': decider('collector')}})
            with pytest.raises(ValueError, match='unexpected close_input'):
                await host_obj.dispatch({'method': 'close_input', 'params': {
                    'execution_id': 'cc-' + sid, 'generation': 1, 'item': 'item:1'}})

            res = await host_obj.dispatch({'method': 'close_input', 'params': {
                'execution_id': 'cc-' + sid, 'generation': 1, 'force': True,
                'decider': decider('dan', 'emergency')}})
            assert res == {'status': 'input_close_queued', 'settlement': 'not_claimed',
                           'decider': {'kind': 'dan', 'ref': 'emergency', 'attested': False}}
            assert session.record['close']['decider']['kind'] == 'dan'
            assert session.record['close_reason'] == 'forced'

            # 2. Unattached owner='unknown' Claude record: alive frontend terminates by witness; absent frontend refused.
            u_sid = str(uuid.uuid4())
            u_rec = {
                'execution_id': 'cc-' + u_sid, 'native_uuid': u_sid, 'generation': 1,
                'owner': 'unknown', 'state': 'ownership_unknown', 'pid': PROOF['pid'],
                'process_witness': _real_proof(),
            }
            host_obj.store.put('sessions', u_sid, u_rec)
            monkeypatch.setattr(close_task, '_alive', lambda r: False)
            with pytest.raises(SendBusy, match='absent'):
                await host_obj.dispatch({'method': 'close_input', 'params': {
                    'execution_id': 'cc-' + u_sid, 'generation': 1, 'force': True,
                    'decider': decider('dan', 'by-hand')}})

            alive_flag = [True]
            signals = []
            monkeypatch.setattr(close_task, '_alive', lambda r: alive_flag[0])
            monkeypatch.setattr(census, 'frontend_alive', lambda r: alive_flag[0])
            monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (signals.append(sig) or alive_flag.__setitem__(0, False) or True))
            monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
                'processes': [], 'defunct_children': [], 'lock_holders': []})
            monkeypatch.setattr(census, 'end_orphans', lambda r: [])

            ans = await host_obj.dispatch({'method': 'close_input', 'params': {
                'execution_id': 'cc-' + u_sid, 'generation': 1, 'force': True,
                'decider': decider('watch_seat', 'item:3')}})
            assert ans['decider'] == {'kind': 'watch_seat', 'ref': 'item:3', 'attested': False}
            task = host_obj.close_tasks.get(u_sid)
            assert task is not None
            await asyncio.wait_for(asyncio.shield(task), 5)
            stored = host_obj.store.get('sessions', u_sid)
            assert stored['owner'] == 'gone' and stored['close']['state'] == 'closed'
            assert stored['close']['decider']['ref'] == 'item:3'
            assert signals
        finally:
            host_obj.store.db.close()
            os.close(host_obj.host_lock)
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 11. Owner re-read (L3 / G1-Q4)


def test_unknown_owner_reread_ends_absent_orphans_and_marks_gone(tmp_path, monkeypatch):
    """§6 H2.4 rev 2.4: owner_uncertain whose frontend is absent re-reads via worker thread, ends binding orphans,
    transitions to gone, ends owner_uncertain, and runs terminal checklist."""
    async def scenario():
        host_obj, runtime, col, clk = _make_harness(tmp_path)
        _, rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'seat'}, owner='unknown',
            settled_since_mono=None, attach=False)
        runtime.warm['uncertain'].append(rec['execution_id'])

        orphan_alive = [True]

        def fake_owner_evidence(r):
            return {
                'generation': r['generation'], 'run_dir': r['run_dir'],
                'process_witness': r['process_witness'], 'process_checked': True,
                'process_absent': True, 'lock_held': orphan_alive[0],
            }

        def fake_snapshot(r):
            return {
                'processes': [{'pid': 777, 'start_ticks': '9', 'state': 'S'}] if orphan_alive[0] else [],
                'lock_holders': [{'pid': 777, 'binding': True}] if orphan_alive[0] else [],
                'defunct_children': [],
            }

        def fake_end_orphans(r):
            orphan_alive[0] = False
            return [{'pid': 777, 'start_ticks': '9', 'outcome': 'ended'}]

        import claude_headless.antigravity as agy_mod
        monkeypatch.setattr(agy_mod, 'owner_evidence', fake_owner_evidence)
        monkeypatch.setattr(census, 'snapshot', fake_snapshot)
        monkeypatch.setattr(census, 'end_orphans', fake_end_orphans)
        monkeypatch.setattr(census, 'frontend_alive', lambda r: False)
        try:
            col.tick()
            assert not rec.get('items')  # QUIET not reached
            clk.advance(QUIET + 1.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            stored = host_obj.store.agy_get('execution', rec['host_uuid'])
            assert stored['owner'] == 'gone'
            assert stored['owner_evidence']['process_absent'] is True
            assert stored['owner_evidence']['lock_held'] is False
            assert stored['owner_evidence']['binding_processes'] == 0
            assert all(i['disposed']['how'] == 'cause_gone'
                       for i in stored.get('items', []) if i['reason'] == 'owner_uncertain')
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------------------------- 12. health.lifecycle & past_grace


def test_health_lifecycle_past_grace_without_item_and_zero_store_reads(tmp_path, monkeypatch):
    """§6 H2.4 rev 2.4: past_grace.without_item counts settled past grace+slack and stuck past deadline with no item,
    and nothing else; health.lifecycle performs zero store reads."""
    host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override={'job': 20})
    # 1. Settled job: enters past_grace after 20 + PAST_GRACE_SLACK (80 s).
    _, r_settled = _make_neon_session(
        host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)
    # 2. Held settled job: never past_grace.
    _, r_held = _make_neon_session(
        host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=clk.mono)
    r_held['holds'] = [{'class': 'stays', 'ref': 'item:1', 'expiry': None,
                        'admitted_at': clk.wall, 'admitted_by': decider('watch_seat', 'item:1'), 'released': None}]
    # 3. Stuck job (own_turn): enters past_grace once past STALL_BUSY (1800 s).
    _, r_stuck = _make_neon_session(
        host_obj, runtime, tmp_path, labels={'kind': 'seat'}, settled_since_mono=None,
        extra_record={'own_turn': 'running'})
    try:
        col.tick()
        # Forbid store reads during col.health().
        monkeypatch.setattr(host_obj.store, 'agy_get', lambda *a, **k: pytest.fail('health.lifecycle read store'))
        monkeypatch.setattr(host_obj.store, 'get', lambda *a, **k: pytest.fail('health.lifecycle read store'))

        h0 = col.health()
        assert h0['resident']['job'] == 3
        assert h0['past_grace'] == {'count': 0, 'by_class': {}, 'without_item': 0}

        # Inside grace + slack (79 s): still 0.
        clk.advance(20 + PAST_GRACE_SLACK - 1)
        assert col.health()['past_grace']['count'] == 0

        # Past grace + slack (81 s): r_settled has no open item -> without_item == 1.
        clk.advance(2)
        h1 = col.health()
        assert h1['past_grace'] == {'count': 1, 'by_class': {'job': 1}, 'without_item': 1}

        # Advance past STALL_BUSY without ticking (simulating missed stalled item): r_stuck also counts in without_item!
        clk.advance(STALL_BUSY)
        h2 = col.health()
        assert h2['past_grace'] == {'count': 2, 'by_class': {'job': 2}, 'without_item': 2}

        # Once r_stuck has an open item, count stays 2 while without_item drops to 1.
        r_stuck['items'] = [{'key': [r_stuck['execution_id'], 1, 'stalled:own_turn'],
                             'reason': 'stalled:own_turn', 'raised_at': clk.wall, 'detail': {}, 'disposed': None}]
        h3 = col.health()
        assert h3['past_grace'] == {'count': 2, 'by_class': {'job': 2}, 'without_item': 1}
        assert h3['causes_open'] == 1
    finally:
        host_obj.store.db.close()


# ---------------------------------------------------------------------------------- 13. N3 negative postcondition


def test_n3_host_init_and_lifecycle_tick_have_no_legacy_threshold_cadence_or_sweep():
    """§4.13 N3: collection_threshold and collection_cadence are gone from Host.__init__; grace_override stays;
    Host.lifecycle_tick does not launch collect_session directly."""
    params = inspect.signature(Host.__init__).parameters
    assert 'collection_threshold' not in params
    assert 'collection_cadence' not in params
    assert 'grace_override' in params
    src = inspect.getsource(Host.lifecycle_tick)
    assert 'collect_session' not in src and 'next_collection' not in src
    assert 'collector.tick()' in src


def test_claude_never_tasked_seed_only_readback_fires_on_advisory_and_does_not_spin_on_skip(tmp_path, monkeypatch):
    """P2 §4.3 (M4 regression): a never-tasked Claude seat maps background_level_unknown to work.advisories
    (may_close code == 'advisory'), so Collector queues one immediate seed-only readback without waiting for
    a 180 s sweep, does not retry-spin on a skipped readback at the same work_revision, and seeds cleanly once
    work_revision advances."""
    async def scenario():
        from claude_headless.card_writer import claude_card
        host_obj, runtime, col, clk = _make_harness(tmp_path, grace_override={'job': 30})
        sess, rec = _make_claude_session(
            host_obj, tmp_path, labels={'kind': 'seat', 'quick': True}, settled_since_mono=None,
            extra_record={'background_level_known': False})
        card = claude_card(rec, live=(True, None, False, None))
        assert card['work']['advisories'] == ['background_level_unknown']
        assert col.check_automatic(card, clk.mono)['code'] == 'advisory'

        calls = []

        async def fake_collect(h, s, *, decider_obj=None):
            calls.append((s.sid, decider_obj, s.work_revision))
            if len(calls) == 2:
                s.record['background_level_known'] = True
                s.settled_since = clk.mono
                s.record['settled_since'] = clk.mono
                h.store.put('sessions', s.sid, s.record)
            return False

        import claude_headless.collection as collection_mod
        monkeypatch.setattr(collection_mod, 'collect_session', fake_collect)
        try:
            # 1. First tick immediately launches seed-only readback (decider_obj=None).
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert calls == [(sess.sid, None, 1)]

            # 2. Because the first readback skipped without setting background_level_known and work_revision
            #    did not advance, the next tick does NOT spin-retry; it schedules stalled:advisory instead.
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert calls == [(sess.sid, None, 1)]
            assert col.deadlines[rec['execution_id']][1] == 'stalled:advisory'

            # 3. After new work advances work_revision and settles, one fresh seed readback runs and seeds the span.
            sess.work_revision = 2
            col.note(rec['execution_id'])
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert calls == [(sess.sid, None, 1), (sess.sid, None, 2)]
            assert rec['background_level_known'] is True
            assert rec['settled_since'] == clk.mono

            # 4. Next tick sees settled card in grace and schedules the 30 s grace deadline.
            col.tick()
            assert col.deadlines[rec['execution_id']][1] == 'grace'
            assert col.deadlines[rec['execution_id']][0] == pytest.approx(clk.mono + 30.0)
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())


def test_retired_conductor_stuck_pending_input_follows_p2_4_8_1_contract(tmp_path, monkeypatch):
    """P2 rev 2.6 §3.3, §4.1, §4.8.1 (Desk-423 / agy-52c487ec regression): a retired Conductor holding one
    undeliverable pending_input after a gen-2 resume step gap is NEVER silently auto-closed by settled automatic
    close; instead it raises stalled:own_turn (Neon) / stalled:pending_input (Claude) at QUIET (900 s), routes
    to its responsible owner (never auto-closed by watch_seat), and ends through EITHER its responsible owner's
    forced close OR the collector's FINAL_S (48 h) final close."""
    async def scenario():
        from claude_headless import host as host_mod
        from claude_headless.card_writer import claude_card, neon_card
        from engine.seats import watch as engine_watch
        from session_card import may_close

        host_obj, runtime, col, clk = _make_harness(tmp_path)
        monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
            'processes': [], 'defunct_children': [], 'lock_holders': []})
        monkeypatch.setattr(census, 'end_orphans', lambda record: [])

        # Live successor Conductor (responsible owner) with attested binding.
        owner_binding = secrets.token_urlsafe(24)
        _, owner_rec = _make_neon_session(
            host_obj, runtime, tmp_path, labels={'kind': 'conductor'},
            binding=owner_binding, settled_since_mono=clk.mono)

        def make_retired_neon():
            released_tenure = [{
                'class': 'tenure', 'ref': 'prog:[ap:KAGHVA]', 'expiry': None,
                'admitted_at': clk.wall - 3600, 'admitted_by': decider('keeper', 'tenure'),
                'released': {'at': clk.wall - 60, 'decider': decider('keeper', 'retired')},
            }]
            gen2_source = {
                'generation': 2, 'ok': False, 'prefix_ok': False, 'continuity_lost': True,
                'pending': False, 'reconciled': True, 'reason': 'step gap after gen-2 resume',
            }
            sess, rec = _make_neon_session(
                host_obj, runtime, tmp_path,
                labels={'kind': 'conductor'},
                settled_since_mono=None,
                episode_closed=False,
                extra_record={
                    'generation': 2,
                    'own_turn': 'idle',
                    'fully_idle': True,
                    'active_response': None,
                    'pending_inputs': ['00000000-0000-4000-8000-000000000423'],
                    'holds': released_tenure,
                    'generation_history': [{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000001'}],
                    'turned_generation': 1,
                },
            )
            runtime.store.agy_put('source', sess.sid, gen2_source, 2)
            return sess, rec, gen2_source

        s_forced, r_forced, src_forced = make_retired_neon()
        s_final, r_final, src_final = make_retired_neon()

        # Claude retired-Conductor twin whose blocker is Rule 7 pending_input directly.
        _, r_cc = _make_claude_session(
            host_obj, tmp_path, labels={'kind': 'conductor'}, settled_since_mono=None,
            extra_record={'pending_message_uuids': ['m-stuck-423'], 'primary_turn_open': False})
        claude_finals = []

        async def fake_claude_final(sid, gen, dec):
            claude_finals.append(('cc-' + sid, gen, dec))
            host_obj.sessions.pop(sid, None)

        monkeypatch.setattr(col, '_run_claude_final_close', fake_claude_final)

        live_sessions = {s_forced.process.pid: s_forced, s_final.process.pid: s_final}
        monkeypatch.setattr(
            host_mod, 'witness',
            lambda pid: (live_sessions[pid].record['process_witness']
                         if pid in live_sessions and live_sessions[pid].process.returncode is None else None),
        )
        monkeypatch.setattr(
            census, 'frontend_alive',
            lambda rec: (rec.get('pid') in live_sessions
                         and live_sessions[rec['pid']].process.returncode is None),
        )
        monkeypatch.setattr(
            close_task, '_signal',
            lambda proof, sig: (live_sessions[proof['pid']].process.exit() or True)
            if proof and proof.get('pid') in live_sessions else False,
        )

        try:
            # 1. Ordinary automatic and operator gates refuse (never silently kill undeliverable input).
            card_forced = neon_card(r_forced, source=src_forced)
            assert card_forced['class'] == 'conductor'
            assert card_forced['work']['pending_inputs'] == 1
            assert card_forced['work']['coverage'] == 'unknown'
            assert col.check_automatic(card_forced, clk.mono)['code'] == 'own_turn'
            assert may_close(card_forced, mode='operator')['code'] == 'own_turn'
            assert may_close(card_forced, mode='forced')['ok'] is True
            assert may_close(card_forced, mode='final')['ok'] is True
            assert stalled_bound(card_forced, 'own_turn') == QUIET

            card_cc = claude_card(r_cc, live=(True, None, False, None))
            assert col.check_automatic(card_cc, clk.mono)['code'] == 'pending_input'
            assert may_close(card_cc, mode='operator')['code'] == 'pending_input'
            assert may_close(card_cc, mode='forced')['ok'] is True
            assert may_close(card_cc, mode='final')['ok'] is True
            assert stalled_bound(card_cc, 'pending_input') == QUIET

            with pytest.raises(SendBusy, match='own_turn'):
                await runtime.dispatch('close', execution_id=r_forced['execution_id'])

            # 2. Collector does NOT raise before QUIET (900 s), then raises stalled:own_turn / stalled:pending_input.
            col.tick()
            clk.advance(QUIET - 1.0)
            col.tick()
            assert not [i for i in r_forced.get('items', []) if i['reason'] == 'stalled:own_turn']
            assert not [i for i in r_final.get('items', []) if i['reason'] == 'stalled:own_turn']
            assert not [i for i in r_cc.get('items', []) if i['reason'] == 'stalled:pending_input']

            clk.advance(2.0)
            col.tick()
            forced_items = [i for i in r_forced.get('items', []) if i['disposed'] is None]
            final_items = [i for i in r_final.get('items', []) if i['disposed'] is None]
            cc_items = [i for i in r_cc.get('items', []) if i['disposed'] is None]
            assert [i['reason'] for i in forced_items] == ['stalled:own_turn']
            assert [i['reason'] for i in final_items] == ['stalled:own_turn']
            assert [i['reason'] for i in cc_items] == ['stalled:pending_input']

            # 3. Watch routing hands retired Conductor's stalled item to its responsible owner (not watch auto-close).
            assert engine_watch.default_for(
                forced_items[0], source='card',
                facts={'class': 'conductor', 'program': '[ap:KAGHVA]', 'program_status': 'running'},
            ) == {'how': 'owner'}
            assert engine_watch.default_for(
                cc_items[0], source='card',
                facts={'class': 'conductor', 'program': '[ap:KAGHVA]', 'program_status': 'running'},
            ) == {'how': 'owner'}

            # 4. Responsible owner's forced close succeeds with attested session decider and closes cleanly.
            ans = await runtime.dispatch(
                'close', execution_id=r_forced['execution_id'], force=True, binding=owner_binding)
            assert ans['closed'] is True
            assert ans['close']['state'] == 'closed'
            assert ans['close']['decider'] == {'kind': 'session', 'ref': owner_rec['execution_id'], 'attested': True}
            assert ans['card']['process']['state'] == 'absent'
            assert ans['card']['process']['absence_proved'] is True
            assert s_forced.sid not in runtime.sessions

            # 5. If nobody acts, collector runs real mode='final' close at FINAL_S (48 h) on the retired Conductor.
            clk.advance(FINAL_S - 10.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            assert s_final.sid in runtime.sessions and not claude_finals

            clk.advance(11.0)
            col.tick()
            await _drain_collector_tasks(col, runtime)
            stored_final = host_obj.store.agy_get('execution', s_final.sid)
            assert s_final.sid not in runtime.sessions
            assert stored_final['owner'] == 'gone'
            assert stored_final['close']['state'] == 'closed'
            assert stored_final['close']['decider'] == {
                'kind': 'collector', 'ref': 'final:stalled:own_turn:item:1', 'attested': True}
            assert neon_card(stored_final, source=src_final)['process']['absence_proved'] is True

            assert claude_finals == [(
                r_cc['execution_id'], 1,
                {'kind': 'collector', 'ref': 'final:stalled:pending_input:item:1', 'attested': True},
            )]
        finally:
            host_obj.store.db.close()
    asyncio.run(scenario())
