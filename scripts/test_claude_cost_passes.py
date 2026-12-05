"""B8, the clock passes (contract rev 1 [ap:HHYXMF] §9, §11): every pass costs the same at 1,000 and 100,000 records.

Each periodic pass of the host runs once, directly, on an in-process ``Host`` (no socket, no session launched) over a
fixture store of N finished records whose journal tables grow with them in the live store's proportion, while the
cost test's ``Meter`` counts SQLite's steps and the host code's Python events, wall time beside them. B8's bound:
the same work at 100,000 as at 1,000 (``test_claude_cost_reads.check``: within 1.2 times plus 1,000, and at most
``b`` at every size). ``start`` measures ``Host(...)`` itself on each store as a later start, once ``hosts`` has built
every card (B7's "independent of history": a first start is owed a whole walk by design): the metered start's Python
events (the store's connection does not exist yet to count steps on) and the least wall of three further starts, taken
on a memory-backed copy when the machine has one (``timed_copies``).

The journal tables, per 5,459 records (read-only census of the live store, 2026-11-28 07:10 EST): ``recoveries`` 7
rows, ``quota_checks`` 63, ``observer_recoveries`` 59; and, for line E's passes and start (asked at [ap:BQKQDF]
item 87, counted at 5,478 records at 09:25 EST and scaled to the same 5,459): ``observations`` 11,356,
``controls`` 10,481, ``receipts`` 3,852. Every row here is in a terminal state
(completed, sent, closed, confirmed, success, raced_completion or stopped; the live store also holds armed
observations, about 39%, kept terminal here so a pass still acts on none), so a pass reads it and acts on nothing;
bodies are a few hundred bytes (live ``observer_recoveries`` rows average 2 MB and receipts 31 KB: SQLite's steps
count rows and filters, not bytes, so the bound is the same and the suite stays small).

**Adding a pass is one line** in ``PASSES``: ``Pass(name, run=lambda host, now: ..., known=...)``. ``run`` is called
inside a running event loop (a pass may create tasks; they are cancelled unrun); ``due(host)`` makes every cadence
due first. Line E adds the agenda's ``due(now)`` and its rewritten passes here, and removes each ``known=`` as that
pass becomes flat. ``CLAUDE_COST_PASS_SIZES`` (``1000,100000``) overrides the two sizes.
"""
import asyncio
import json
import math
import os
import random
import shutil
import sqlite3
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

import test_claude_cost_reads as cost
from claude_headless.host import Host
from claude_headless.store import Store

SIZES = tuple(int(size) for size in os.environ.get('CLAUDE_COST_PASS_SIZES', '1000,100000').split(','))
CENSUS = 5459                                   # the live store's records when its journal tables were counted
JOURNAL = {'recoveries': 7, 'quota_checks': 63, 'observer_recoveries': 59,
           'observations': 11356, 'controls': 10481, 'receipts': 3852}
CONTROLS = (('initialize', 3968), ('mcp_status', 2370), ('get_settings', 1761), ('get_context_usage', 1507),
            ('end_session', 889))  # the live mix of control subtypes (all success)
NOW = 1_800_000_000.0


async def auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}


def builder(run_dir, **kwargs):
    raise AssertionError('no session is launched by the pass meter')


def journal_rows(table, index, sid, rng, cursor=None):
    """One terminal journal row of ``table`` (key, sid, body): read by its pass, acted on by none. ``cursor`` is a
    valid durable cursor of the fixture store (its events are empty)."""
    stamp = NOW - rng.uniform(0, 365 * 86400)
    eid = 'cc-' + sid
    if table == 'observations':
        key = 'obs-' + uuid.UUID(int=rng.getrandbits(128)).hex[:16]
        status = 'raced_completion' if rng.random() < 6217 / 6960 else 'stopped'  # the live split of the terminal two
        return key, '', {'schema': 1, 'observation_id': key, 'status': status, 'kind': 'unclassified',
                         'owner': {'session': eid, 'generation': 1, 'task_id': f'task-{index}', 'run_id': f'run-{index}'},
                         'processes': [], 'detachable': False, 'obligations': [], 'watched_work': [],
                         'terminal_evidence': [{'status': 'completed', 'cursor': cursor, 'run_id': f'run-{index}'}],
                         'outcome': {'task': ['completed'], 'observation_ended': True}, 'created_at': stamp,
                         'updated_at': stamp + 60, 'last_event_cursor': cursor, 'detail': 'x' * 200}
    if table == 'controls':
        key = 'req-' + uuid.UUID(int=rng.getrandbits(128)).hex[:16]
        subtype = rng.choices([name for name, _ in CONTROLS], [weight for _, weight in CONTROLS])[0]
        return key, sid, {'request_id': key, 'subtype': subtype, 'generation': 1, 'status': 'success',
                          'intent_cursor': cursor, 'response': {}, 'response_cursor': cursor, 'response_at': stamp,
                          'detail': 'x' * 200}
    if table == 'receipts':
        mid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        return mid, sid, {'execution_id': eid, 'generation': 1, 'message_uuid': mid, 'status': 'completed',
                          'completed': True, 'durable': True, 'written': True, 'acknowledged': True, 'started': True,
                          'queued': False, 'results': [{'subtype': 'success', 'cursor': cursor}], 'lifecycle': [],
                          'intent_cursor': cursor, 'settlement_cursor': cursor, 'queued_at': stamp,
                          'detail': 'x' * 200}
    if table == 'recoveries':
        rid = 'rec-' + uuid.UUID(int=rng.getrandbits(128)).hex[:12]
        return rid, sid, {'execution_id': 'cc-' + sid, 'recovery_id': rid, 'status': 'completed', 'reason': 'crash',
                          'scheduled_at': stamp, 'completed_at': stamp + 60, 'detail': 'x' * 600}
    if table == 'quota_checks':
        key = f'episode-{index}'
        return key, '', {'episode_id': key, 'status': 'sent', 'due_at': stamp, 'kind': 'quota', 'detected_at': stamp,
                         'detail': 'x' * 600}
    key = f'operation-{index}'
    return key, '', {'operation_id': key, 'publication_enabled': True, 'publication': {'status': 'confirmed'},
                     'conductor_notices': {}, 'started_at': stamp, 'detail': 'x' * 600}


def build(root, n):
    """N finished records (two thirds tombstones) and the journal tables grown with them."""
    rng = random.Random(n)
    store = Store(root)
    sids = []
    with store.batch():
        for index in range(n):
            sid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
            age = rng.uniform(3600, 365 * 86400)
            record = {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1, 'state': 'exited',
                      'owner': 'gone', 'role': rng.choice(('worker', 'worker', 'conductor', 'helper')),
                      'program': f'[ap:P{index % 500:05d}]', 'labels': {'title': f'session {index}'}, 'cwd': '/rig',
                      'last_activity_at': NOW - age, 'first_launched_at': NOW - age - 60,
                      'session_directory_missing': True, 'pending_message_uuids': []}
            if index % 3:
                record['archived'] = {'at': int((NOW - age + 3600) * 1000), 'key': 'claude:' + sid, 'by': 'rig'}
            store.put('sessions', sid, record)
            sids.append(sid)
        cursor = store.cursor(0)
        for table, per_census in JOURNAL.items():
            for index in range(math.ceil(per_census * n / CENSUS)):
                key, sid, body = journal_rows(table, index, sids[index % len(sids)], rng, cursor)
                store.put(table, sid, body, key)
    store.db.close()


def due(host):
    """Every cadence due now: the observer publication, the orphan recheck, collection and the notice scan."""
    host.next_observer_publish = host.next_orphan_check = host.next_collection = 0
    host.supervisor.conductor_notices.next_scan = 0


@dataclass
class Pass:
    name: str
    run: object                  # (host, now) -> None, inside a running loop
    b: float = 50_000            # at most this work at every size, and flat between them
    known: str = None            # today's expected failure, stated (xfail strict)


PASSES = [
    # Line E: every part reads the agenda's due entries, the live sessions and the cards' ownership_unknown index.
    Pass('Supervisor.tick, every part due', lambda host, now: due(host) or host.supervisor.tick()),
    Pass('Host.lifecycle_tick, every part due', lambda host, now: due(host) or host.lifecycle_tick()),
    Pass('Host.recheck_orphans', lambda host, now: host.recheck_orphans()),
    Pass('Host.publish_observer_reports', lambda host, now: host.publish_observer_reports()),  # line E: the agenda
    Pass('QuotaWake.tick', lambda host, now: host.supervisor.quota_wake.tick(now)),  # line E: the agenda
    Pass('ConductorNotices.tick', lambda host, now: due(host) or host.supervisor.conductor_notices.tick(now)),
    Pass('Host.channel_storage_tick', lambda host, now: host.channel_storage_tick()),
    Pass('agenda.due', lambda host, now: host.agenda.due(now, 100)),  # line E: what every clock pass reads
]


def host_on(root):
    return Host(root, root.parent / f'{root.name}.sock', launch_builder=builder, auth_check=auth,
                stdio_proof={'ok': True, 'reason': 'pass meter'})


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


@pytest.fixture(scope='session')
def stores(tmp_path_factory):
    built = {}
    for n in SIZES:
        root = tmp_path_factory.mktemp(f'passes-{n}') / 'state'
        build(root, n)
        built[n] = root
    return built


@pytest.fixture(scope='session')
def hosts(stores):
    opened = {n: host_on(root) for n, root in stores.items()}
    for host in opened.values():
        host.catalog.run_pending(budget=60)  # line E ([ap:BQKQDF] 90(3)): every card built, the steady state measured
    yield opened
    for host in opened.values():
        close(host)


def memory_backed(path):
    """True when ``path`` lies on a tmpfs (``/proc/mounts``), where a file's sync costs no disk latency."""
    try:
        name = os.path.realpath(path)
        mounts = [line.split() for line in Path('/proc/mounts').read_text().splitlines()]
    except (OSError, ValueError):
        return False
    covering = [mount for mount in mounts if len(mount) >= 3
                and (name == mount[1] or name.startswith(mount[1].rstrip('/') + '/'))]
    return bool(covering) and max(covering, key=lambda mount: len(mount[1]))[2] == 'tmpfs'


@pytest.fixture
def timed_copies(tmp_path, stores):
    """A private directory for ``start``'s timed copies: on the machine's memory-backed filesystem when it has one with
    room (Linux ``/dev/shm``, a tmpfs), else ``tmp_path``; never a skip. Its name is this test's own (no shared name
    under ``--parallel``), and teardown removes it, a failure too.

    Why: the test asks whether a start's WORK scales with the store. A start's disk syncs (the commits, the start
    receipt, the directory syncs) are a fixed cost, one the events leg already counts; on a loaded ext4 temp root they
    add 12 to 85 ms of random latency at both sizes, noise for that question and enough to red the wall at one size and
    not the other ([ap:Y2L1BM]). On tmpfs the wall is the start's own work."""
    shared, made = Path('/dev/shm'), None
    try:
        room = os.statvfs(shared)
        need = 3 * max(os.path.getsize(root / 'host.sqlite3') for root in stores.values())  # a copy, its WAL, and room
        if memory_backed(shared) and room.f_bavail * room.f_frsize > need:
            made = Path(tempfile.mkdtemp(prefix='claude-cost-passes-', dir=shared))
    except OSError:
        made = None
    yield made or tmp_path
    if made is not None:
        shutil.rmtree(made, ignore_errors=True)


def inside_loop(work):
    """Run ``work()`` (a coroutine or a plain call) in a fresh loop; tasks it creates are cancelled unrun."""
    async def run():
        result = work()
        if asyncio.iscoroutine(result):
            await result
    asyncio.run(run())


def pass_params():
    return [pytest.param(item, id=item.name, marks=[pytest.mark.xfail(strict=True, raises=AssertionError,
                                                                      reason=item.known)] if item.known else [])
            for item in PASSES]


@pytest.mark.parametrize('item', pass_params())
def test_a_clock_pass_costs_the_same_whatever_is_kept(item, hosts, record_property):
    measured = {}
    for n, host in hosts.items():
        meter = cost.Meter([host.store.db])
        _, work = meter.measure(lambda: inside_loop(lambda: item.run(host, time.time())), walls=0 if item.known else 3)
        measured[n] = (0, work)
    record_property('cost', json.dumps({n: work for n, (_, work) in measured.items()}))
    problems = cost.check(cost.Case(item.name, ask=None, rows=None, a=0, b=item.b), measured)
    assert not problems, f'{item.name}: ' + '; '.join(problems)


# Line E leg 3: no record is held at open, the walk goes by index and reads each record by its key, and the store's open
# reads no history (no requeue, no result-copy scan, no stream-end count): 233 events at 1,000 against 3,443 at 100,000,
# where the cache made 1.7 million. Line E leg 5 ([ap:BQKQDF] 128(2)): the start admission reads the operation rows the
# agenda's transition kind names and those past its position, each by key, never every operation row.
# A later start only: ``hosts`` has opened each store once and built every card, so this start walks by index. A store
# no host has opened is owed its first start, which by design reads every record (a first build is pending, so
# ``Host.walk_at_start`` answers None), and that start's work grows with the store ([ap:4L7C80]).
# Its wall is the least of three further starts on the copy, as every other pass's is (``Meter.measure``: ``walls=3``,
# its ``before`` closing the previous host outside the timer): one sample of this sync-bound start is noise in either
# direction under load ([ap:TQC0PB]). The copies live where ``timed_copies`` puts them, and for the reason it gives
# ([ap:Y2L1BM]).
def test_start_costs_the_same_whatever_is_kept(hosts, stores, timed_copies, record_property):
    measured = {}
    for n, root in stores.items():
        copy = timed_copies / f'start-{n}' / 'state'  # its own copy: the pass meter's hosts hold each store's host lock
        copy.mkdir(parents=True)
        source = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
        target = sqlite3.connect(copy / 'host.sqlite3')
        try:
            source.backup(target)
        finally:
            source.close()
            target.close()
        meter = cost.Meter([])
        opened = []

        def shut():  # the host an earlier run left open holds the copy's host lock: closed outside every timer
            for host in opened:
                close(host)
            opened.clear()

        _, work = meter.measure(lambda: opened.append(host_on(copy)), walls=3, before=shut)
        shut()
        measured[n] = (0, work)
    record_property('cost', json.dumps({n: work for n, (_, work) in measured.items()}))
    problems = cost.check(cost.Case('start', ask=None, rows=None, a=0, b=float('inf')), measured)
    assert not problems, 'start: ' + '; '.join(problems)


def test_the_fixture_holds_the_census_proportions(stores):
    root = stores[max(stores)]
    db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
    try:
        counts = {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] for table in JOURNAL}
        sessions = db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
    finally:
        db.close()
    assert sessions == max(stores)
    assert counts == {table: math.ceil(rows * max(stores) / CENSUS) for table, rows in JOURNAL.items()}


def test_the_host_skips_every_fixture_record_at_start(hosts):
    for n, host in hosts.items():
        assert host.startup['reconstructed'] == 0 and host.sessions == {}, host.startup
        assert host.startup['finished_skipped'] == sum(1 for _, record, _ in host.store.cached_sessions()
                                                        if not record.get('archived'))
