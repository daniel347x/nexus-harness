"""The clock-free cost test (contract rev 1 [ap:HHYXMF] §8, §11 B5): the next read that scans fails HERE.

Every read runs on synthetic stores of 5,000, 100,000 and 500,000 session records while a Meter counts its work in
units no busy machine can change: SQLite's own virtual-machine steps (a progress handler) and the host code's own
Python work (function starts and jumps inside ``claude_headless``, through ``sys.monitoring``), with wall time beside
them (the least of three runs). Each case states its bound: ``steps <= a * rows + b`` at every size, and the same
answer within 1.2 times its 5,000-record cost at 100,000 and 500,000. A refusal case asserts that a read no index
serves is refused, never scanned.

**Adding a case is one line** in ``CASES`` (lines A and B add the six questions and v1 on cards here)::

    Case('session by id', lambda t: catalog.session(t.ro, id=t.fx.live_ids[0]), rows=lambda r: 1, a=200, b=20000),

``t`` is the target at one size: ``t.store`` (the Store), ``t.ro`` (a read-only connection on it), ``t.dispatch``
(today's ``Host.dispatch`` on that store, no process launched) and ``t.fx`` (what the fixture holds: ``live_ids``,
``manager_ids``, ``all_ids``, ``window_ids``, ``now``). ``known=`` names today's expected failure: such a case is
xfail(strict), so the day a line fixes it the marker must go. Functions in ``PREPARE`` run once on each fixture store
after it is written (line A appends its card builder there). ``CLAUDE_COST_SIZES`` (``5000,100000,500000``) narrows
the sizes for a quick local look; the ordinary suite runs all three.
"""
import asyncio
import json
import os
import random
import sqlite3
import sys
import time
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from claude_headless.host import Host
from claude_headless.store import Store

SIZES = tuple(int(size) for size in os.environ.get('CLAUDE_COST_SIZES', '5000,100000,500000').split(','))
FLAT = 1.2                  # the same answer may cost at most 1.2 times its smallest-store cost (§8, B5)
LIVE, MANAGERS = 200, 64    # fixed at every size: the answers stay the same while history grows
WATCHED = str(Path(__file__).resolve().parent / 'claude_headless')
PREPARE = []                # fixture-store builders lines add (line A: the cards)
TOOL = 4                    # a sys.monitoring tool id none of the standard tools use


class Meter:
    """Clock-free work of one call: SQLite steps (counted per 10 instructions) and the host code's Python events."""

    def __init__(self, connections):
        self.connections = connections

    def measure(self, call):
        steps, events = [0], [0]

        def progress():
            steps[0] += 1
            return 0

        def event(code, *args):
            if code.co_filename.startswith(WATCHED):
                events[0] += 1
                return None
            return sys.monitoring.DISABLE
        for db in self.connections:
            db.set_progress_handler(progress, 10)
        monitoring = sys.monitoring
        monitoring.use_tool_id(TOOL, 'claude-cost')
        try:
            monitoring.register_callback(TOOL, monitoring.events.PY_START, event)
            monitoring.register_callback(TOOL, monitoring.events.JUMP, event)
            monitoring.set_events(TOOL, monitoring.events.PY_START | monitoring.events.JUMP)
            monitoring.restart_events()
            result = call()
        finally:
            monitoring.set_events(TOOL, 0)
            monitoring.free_tool_id(TOOL)
            for db in self.connections:
                db.set_progress_handler(None, 0)
        walls = []
        for _ in range(3):
            started = time.perf_counter()
            call()
            walls.append(time.perf_counter() - started)
        return result, {'sql_steps': steps[0] * 10, 'py_events': events[0], 'wall_ms': round(min(walls) * 1000, 3)}


def synthetic(n, now, rng):
    """One store's records: LIVE live sessions and MANAGERS Manager sessions at every size, the rest history spread
    over a year (two thirds tombstones), in today's role and label proportions."""
    records, programs = [], [f'P{index:05d}' for index in range(500)]  # fixed: a program answer stays the same
    for index in range(n):
        sid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        live, manager = index < LIVE, LIVE <= index < LIVE + MANAGERS
        age = rng.uniform(0, 3600) if live else rng.uniform(0, 365 * 86400)
        record = {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1,
                  'role': 'Manager' if manager else rng.choice(('worker', 'worker', 'worker', 'conductor', 'helper')),
                  'state': 'ready' if live else 'exited', 'owner': 'host' if live else 'gone',
                  'program': f'[ap:{programs[index % len(programs)]}]', 'socket': f'[ap:S{index % 99999:05d}]', 'parent': None,
                  'labels': {'title': f'session {index}', 'kind': 'quick'}, 'cwd': '/rig',
                  'last_activity_at': now - age, 'first_launched_at': now - age - 60, 'pending_message_uuids': [],
                  'requested_model': 'claude-opus-5-5', 'context_windows': {'claude-opus-5-5': 1000000}}
        if not live and index % 3:
            record['archived'] = {'at': int((now - age + 3600) * 1000), 'key': 'claude:' + sid, 'by': 'rig'}
        records.append(record)
    return records


@dataclass
class Fixture:
    root: Path
    now: float
    live_ids: list = field(default_factory=list)
    manager_ids: list = field(default_factory=list)
    all_ids: list = field(default_factory=list)


def build(root, n):
    now = 1_800_000_000.0
    records = synthetic(n, now, random.Random(n))
    store = Store(root)
    with store.batch():
        for record in records:
            store.put('sessions', record['native_uuid'], record)
    for prepare in PREPARE:
        prepare(store)
    store.db.close()
    fx = Fixture(root, now)
    fx.live_ids = [r['execution_id'] for r in records[:LIVE]]
    fx.manager_ids = [r['execution_id'] for r in records[LIVE:LIVE + MANAGERS]]
    fx.all_ids = [r['execution_id'] for r in records]
    return fx


class Target:
    """One size's store, opened the way today's host reads it, and a read-only connection for the questions."""

    def __init__(self, fx):
        self.fx = fx
        self.store = Store(fx.root)
        self.store.cached_sessions()  # what the host fills at open: never part of a read's cost
        self.ro = sqlite3.connect(f'file:{fx.root / "host.sqlite3"}?mode=ro', uri=True)
        self.meter = Meter([self.store.db, self.ro])
        stub = types.SimpleNamespace(store=self.store, sessions={}, stopping=False, list_cursor_scope='cost-test',
                                     supervisor=types.SimpleNamespace(clock=lambda: fx.now),
                                     attention_fields=lambda sid, record: {})
        stub.state = lambda execution_id: Host.state(stub, execution_id)
        self.stub = stub

    def dispatch(self, method, **params):
        return asyncio.run(Host.dispatch(self.stub, {'method': method, 'params': params}))

    def close(self):
        self.store.db.close()
        self.ro.close()


@dataclass
class Case:
    name: str
    ask: object                  # target -> answer
    rows: object                 # answer -> rows returned
    a: float = 400               # per-row allowance, in steps and in Python events
    b: float = 50_000            # fixed allowance
    known: str = None            # today's expected failure, stated (xfail strict)


def page_rows(answer):
    return len(answer['records']) if isinstance(answer, dict) and 'records' in answer else len(answer)


CASES = [
    Case('v1 state by id', lambda t: t.dispatch('state', execution_id=t.fx.live_ids[0]), lambda r: 1),
    Case('v1 list one id, first page', lambda t: t.dispatch('list', execution_ids=[t.fx.live_ids[0]], paged=True),
         page_rows, known='today a list page sorts and filters every record in memory'),
    Case('v1 list live, first page', lambda t: t.dispatch('list', live=True, paged=True, summary=True), page_rows,
         known='today live=True walks every record'),
    Case('v1 list Managers, first page', lambda t: t.dispatch('list', role='Manager', all=True, paged=True,
                                                               summary=True),
         page_rows, known='today role narrows after sorting every record'),
    Case('v1 list 14-day window, first page', lambda t: t.dispatch('list', paged=True, summary=True), page_rows,
         known='today a window is a pass over every record per page'),
    Case('v1 program_activity, last hour', lambda t: t.dispatch('program_activity', since=int((t.fx.now - 3600) * 1000)),
         lambda r: len(r['programs']), known='today program_activity passes over every record'),
]
REFUSALS = [
    # (name, a read no index can serve, expected refusal type, today's known failure)
    ('v1 list by a title fragment is refused, never scanned',
     lambda t: t.dispatch('list', all=True, paged=True, title_contains='session 4'), ValueError,
     'today an unknown selection parameter is ignored and the whole store is walked'),
]


@pytest.fixture(scope='session')
def targets(tmp_path_factory):
    built = {n: Target(build(tmp_path_factory.mktemp(f'cost-{n}'), n)) for n in SIZES}
    yield built
    for target in built.values():
        target.close()


def check(case, measured):
    """The bound over every size: (failures as text). Pure, so the guard's own test can plant a violation."""
    problems = []
    smallest = measured[min(measured)]
    for n, (rows, work) in sorted(measured.items()):
        for unit in ('sql_steps', 'py_events'):
            if work[unit] > case.a * rows + case.b:
                problems.append(f'{n}: {unit} {work[unit]} > {case.a}×{rows}+{case.b}')
            if n != min(measured) and rows == smallest[0] and work[unit] > FLAT * max(smallest[1][unit], 1) + 1000:
                problems.append(f'{n}: {unit} {work[unit]} > {FLAT}× its {min(measured)}-record {smallest[1][unit]}')
        if n != min(measured) and rows == smallest[0] and work['wall_ms'] > FLAT * smallest[1]['wall_ms'] + 2:
            problems.append(f"{n}: wall {work['wall_ms']} ms > {FLAT}× {smallest[1]['wall_ms']} ms")
    return problems


def case_params():
    return [pytest.param(case, id=case.name, marks=[pytest.mark.xfail(strict=True, reason=case.known)] if case.known
                         else []) for case in CASES]


@pytest.mark.parametrize('case', case_params())
def test_read_costs_what_it_returns(case, targets, record_property):
    measured = {}
    for n, target in targets.items():
        answer, work = target.meter.measure(lambda: case.ask(target))
        measured[n] = (case.rows(answer), work)
    record_property('cost', json.dumps({n: {'rows': rows, **work} for n, (rows, work) in measured.items()}))
    problems = check(case, measured)
    assert not problems, f'{case.name}: ' + '; '.join(problems)


@pytest.mark.parametrize('name, ask, refused, known', [
    pytest.param(*item, id=item[0], marks=[pytest.mark.xfail(strict=True, reason=item[3])] if item[3] else [])
    for item in REFUSALS])
def test_a_read_no_index_serves_is_refused(name, ask, refused, known, targets):
    target = targets[max(targets)]
    with pytest.raises(refused):
        ask(target)
