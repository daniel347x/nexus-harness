"""The clock-free cost test (contract rev 1 [ap:HHYXMF] §8, §11 B5): the next read that scans fails HERE.

Every read runs on synthetic stores of 5,000, 100,000 and 500,000 session records while a Meter counts its work in
units no busy machine can change: SQLite's own virtual-machine steps (a progress handler) and the host code's own
Python work (function starts and jumps inside ``claude_headless``, through ``sys.monitoring``: sorting keys,
rendering and cursor construction included), with wall time beside them (the least of three runs). Each case states
its bound: ``steps <= a * rows + b`` at every size, and the same answer within 1.2 times its 5,000-record cost at
100,000 and 500,000. A refusal case asserts that a read no index serves is refused, never scanned.

**Adding a case is one line** in ``CASES`` (lines A and B add the six questions and v1 on cards here)::

    Case('session by id', lambda t: catalog.session(t.ro, id=t.fx.live_ids[0]), rows=lambda r: 1, a=200, b=20000),

``t`` is the target at one size: ``t.store`` (the Store), ``t.ro`` (a read-only connection on it), ``t.dispatch``
(today's ``Host.dispatch`` on that store, no process launched) and ``t.fx`` (what the fixture holds: ``live_ids``,
``manager_ids``, ``all_ids``, ``now``). ``known=`` names today's expected failure: such a case is xfail(strict), so
the day a line fixes it the marker must go (a known case is metered once, without the wall-time repeats). Functions in
``PREPARE`` run once on each fixture store after it is written (line A appends its card builder there).
``CLAUDE_COST_SIZES`` (``5000,100000,500000``) narrows the sizes for a quick local look; the ordinary suite runs all
three.

**§8's window shapes: a walk, every page metered** (``WALKS``, checked by ``check_walk``). They run on one more store,
the *window store* (``WINDOW_SIZE`` records, default the largest size: 500,000) with nothing kept (no live, busy or
pending session), holding two populations whose sids interleave with all the rest: ``t.fx.sparse_ids``, the 10
sessions active in the last hour (``t.fx.sparse_days``, 1/24), and ``t.fx.recent_ids``, those 10 plus the 50,000 active
over the last 13 days (``t.fx.large_days``, 14); everything else is older than 15 days, two thirds of it tombstones
archived an hour after their last activity. With W the rows a walk's selection holds (``selected``):

- the **first page** costs at most ``a * W * log2(W) + b`` (it may gather and sort the selection once);
- **every later page** at most ``page_a * rows + page_b`` (the fixed page bound: a slice, never a rebuild);
- **the whole walk** at most ``c * W + c_b``, every selected row returned (one walk returns W rows);
- in wall time (least of 3) each page within ``page_ms`` (50, B5) and the first within ``first_ms`` if a case states
  one (``a_ms * W * log2(W) + page_ms`` otherwise). The first page is timed uncached: each run builds its walk plan,
  as a caller's own first page does (``uncached_plans``); its cached wall is recorded beside it.

A **sparse window** is a walk whose W is 10 (its first page is its whole walk); a **large selection** is one whose W is
50,010. **Line A registers its §8 cases in ``WALKS``, one line each**, beside today's baselines::

    Walk('cards: v1 sparse window', *walk_of(lambda t, p: catalog.list_v1(t.ro, p, cursor_scope='cost-test'),
         window_days=SPARSE_DAYS, summary=True, paged=True), selected=lambda t: len(t.fx.sparse_ids)),

``walk_of(ask, **params)`` turns one page function ``ask(t, params)`` into the walk's ``first(t)`` and
``follow(t, page)`` (the next page from ``page['cursor']``, None once ``has_more`` is false); ``v1_walk(**params)`` is
today's ``list`` through ``t.dispatch``. A page answers ``records`` (v1) or ``rows`` (the questions), with
``cursor`` and ``has_more``. The baselines go through ``t.dispatch``, and every fixture store is built with line A's
cards (``cards``: its ``prepare_cards`` in ``PREPARE`` for that build) on a stand-in core with the Catalog attached,
so they measure v1 as the host answers it now, from the Catalog ([ap:BQKQDF] item 79(1)); the scanning old path they
once measured as strict known failures is line A's oracle, not asked here.
"""
import asyncio
import json
import math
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
WINDOW_SIZE = int(os.environ.get('CLAUDE_COST_WINDOW_SIZE', max(SIZES)))  # the window store's records (§8: 500,000)
SPARSE, LARGE = 10, min(50_000, WINDOW_SIZE // 2)  # §8: a sparse window of 10, a large selection of 50,000
SPARSE_DAYS, LARGE_DAYS = 1 / 24, 14               # the windows that select them (the large one holds the sparse too)
PAGE_MS = 50                                       # B5: any page of up to 100 rows, the first included


class Meter:
    """Clock-free work of one call: SQLite steps (counted per 10 instructions) and the host code's Python events."""

    def __init__(self, connections):
        self.connections = connections

    def measure(self, call, walls=3, before=None):
        """``(answer, work)``: the metered run's steps and events, and the least wall time of ``walls`` more runs (with
        ``walls=0``, the metered run's own wall, monitoring included: enough for a known failure). ``before()`` runs
        ahead of the metered run and of each timed run, outside the timer (a walk's first page: ``uncached_plans``)."""
        steps, events = [0], [0]
        if before is not None:
            before()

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
            started = time.perf_counter()
            result = call()
            metered = time.perf_counter() - started
        finally:
            monitoring.set_events(TOOL, 0)
            monitoring.free_tool_id(TOOL)
            for db in self.connections:
                db.set_progress_handler(None, 0)
        timed = []
        for _ in range(walls):
            if before is not None:
                before()
            started = time.perf_counter()
            call()
            timed.append(time.perf_counter() - started)
        work = {'sql_steps': steps[0] * 10, 'py_events': events[0], 'wall_ms': round(min(timed or [metered]) * 1000, 3)}
        if not timed:
            work['wall_metered'] = True
        return result, work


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


def synthetic_window(n, now, rng, sparse=SPARSE, large=LARGE):
    """The window store's records (§8's shapes): nothing kept, ``sparse`` sessions active in the last hour, ``large``
    more over the last 13 days, the rest older than 15 days; two thirds of the large and older ones tombstones archived
    an hour after their last activity (so no tombstone falls inside the hour, and none older inside the 14 days)."""
    records, programs = [], [f'W{index:05d}' for index in range(500)]
    for index in range(n):
        sid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        if index < sparse:
            age = rng.uniform(60, 3000)
        elif index < sparse + large:
            age = rng.uniform(86400, 13 * 86400)
        else:
            age = rng.uniform(15 * 86400, 365 * 86400)
        record = {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1,
                  'role': rng.choice(('worker', 'worker', 'worker', 'conductor', 'helper')), 'state': 'exited',
                  'owner': 'gone', 'program': f'[ap:{programs[index % len(programs)]}]',
                  'socket': f'[ap:S{index % 99999:05d}]', 'parent': None,
                  'labels': {'title': f'session {index}', 'kind': 'quick'}, 'cwd': '/rig', 'last_activity_at': now - age,
                  'first_launched_at': now - age - 60, 'pending_message_uuids': [],
                  'requested_model': 'claude-opus-5-5', 'context_windows': {'claude-opus-5-5': 1000000}}
        if index >= sparse and index % 3:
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
    sparse_ids: list = field(default_factory=list)   # the window store: active in the last hour (SPARSE_DAYS)
    recent_ids: list = field(default_factory=list)   # the window store: the sparse ones and the large population
    sparse_days: float = SPARSE_DAYS
    large_days: float = LARGE_DAYS


def build(root, n, shape='standard'):
    """One fixture store: ``standard`` (``synthetic``: 200 live and 64 Managers at every size) or ``window``
    (``synthetic_window``: §8's sparse and large populations, nothing kept)."""
    now = 1_800_000_000.0
    records = (synthetic if shape == 'standard' else synthetic_window)(n, now, random.Random(n))
    store = Store(root)
    with store.batch():
        for record in records:
            store.put('sessions', record['native_uuid'], record)
    for prepare in PREPARE:
        prepare(store)
    store.db.close()
    fx = Fixture(root, now)
    fx.all_ids = [r['execution_id'] for r in records]
    if shape == 'standard':
        fx.live_ids = [r['execution_id'] for r in records[:LIVE]]
        fx.manager_ids = [r['execution_id'] for r in records[LIVE:LIVE + MANAGERS]]
    else:
        fx.sparse_ids = fx.all_ids[:SPARSE]
        fx.recent_ids = fx.all_ids[:SPARSE + LARGE]
    return fx


class Target:
    """One size's store, opened the way today's host reads it, and a read-only connection for the questions. The
    stand-in core carries the Catalog attached to it ([ap:BQKQDF] item 79(1)), so on a store with cards (``cards``
    below) ``t.dispatch`` answers v1 the way the host does today: from the Catalog while it serves."""

    def __init__(self, fx):
        self.fx = fx
        self.store = Store(fx.root)
        self.store.cached_sessions()  # what the host fills at open: never part of a read's cost
        self.ro = sqlite3.connect(f'file:{fx.root / "host.sqlite3"}?mode=ro', uri=True)
        self.meter = Meter([self.store.db, self.ro])
        stub = types.SimpleNamespace(store=self.store, sessions={}, stopping=False, list_cursor_scope='cost-test',
                                     monotonic=time.monotonic, collection_threshold=10800, health_parts=[],
                                     serve_parts=[], attention_fields=lambda sid, record: {},
                                     supervisor=types.SimpleNamespace(clock=lambda: fx.now,
                                                                      attention_for=lambda sid: []))
        stub.state = lambda execution_id: Host.state(stub, execution_id)
        from claude_headless import catalog
        previous = catalog._attached  # the process's own attached Catalog is left as it was
        try:
            stub.catalog = catalog.attach(stub)
        finally:
            catalog._attached = previous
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
    if isinstance(answer, dict):
        return len(answer['records'] if 'records' in answer else answer['rows'])
    return len(answer)


@dataclass
class Walk:
    """§8's paged shapes: a walk over one selection of W rows, every page metered (see the module docstring)."""
    name: str
    first: object                # target -> the first page
    follow: object               # (target, page) -> the next page, or None once the walk is complete
    selected: object             # target -> W, the rows the selection holds
    rows: object = page_rows     # page -> rows returned
    a: float = 400               # first page: steps <= a * W * log2(W) + b
    b: float = 50_000
    page_a: float = 400          # every later page: steps <= page_a * rows + page_b
    page_b: float = 50_000
    c: float = 2_000             # the whole walk: steps <= c * W + c_b
    c_b: float = 100_000
    page_ms: float = PAGE_MS     # wall per page (B5)
    first_ms: float = None       # the first page's wall allowance; None: a_ms * W * log2(W) + page_ms
    a_ms: float = 0.0001
    known: str = None            # today's expected failure, stated (xfail strict)


def walk_of(ask, **params):
    """``(first, follow)`` for one selection from a page function ``ask(t, params)``: ``follow`` asks for the page
    after ``page`` with its cursor, and answers None once ``has_more`` is false."""
    def first(t):
        return ask(t, dict(params))

    def follow(t, page):
        return ask(t, {**params, 'cursor': page['cursor']}) if page.get('has_more') else None
    return first, follow


def v1_walk(**params):
    """Today's ``list`` walk, paged, through ``t.dispatch``."""
    return walk_of(lambda t, p: t.dispatch('list', paged=True, **p), **params)


def wlog(w):
    return w * math.log2(max(w, 2))


def wall(work):
    return f"{work['wall_ms']} ms{' (metered)' if work.get('wall_metered') else ''}"


# @beacon[
#   id=opc@cost.check_walk,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=§8's walk bounds for the sparse window and the large selection: first page within a*W*log2(W)+b, every later page within the fixed page bound, the whole walk within c*W with every selected row returned once, and wall per page within B5; pure, so the guard test plants violations. Lines register cases in WALKS.,
# ]
def check_walk(case, selected, pages, complete):
    """The walk's bounds (failures as text): ``pages`` is ``[(rows, work), ...]`` in order and ``complete`` whether
    the walk reached its end. Pure, so the guard's own test can plant a violation."""
    problems = []
    if not pages:
        return ['no page was answered']
    first_rows, first = pages[0]
    for unit in ('sql_steps', 'py_events'):
        if first[unit] > case.a * wlog(selected) + case.b:
            problems.append(f'first page: {unit} {first[unit]} > {case.a}×W·log2W+{case.b} (W={selected})')
    first_ms = case.first_ms if case.first_ms is not None else case.a_ms * wlog(selected) + case.page_ms
    if first['wall_ms'] > first_ms:
        problems.append(f"first page: wall {wall(first)} > {round(first_ms, 1)} ms (W={selected})")
    for number, (rows, work) in enumerate(pages[1:], start=2):
        for unit in ('sql_steps', 'py_events'):
            if work[unit] > case.page_a * rows + case.page_b:
                problems.append(f'page {number}: {unit} {work[unit]} > {case.page_a}×{rows}+{case.page_b}')
        if work['wall_ms'] > case.page_ms:
            problems.append(f"page {number}: wall {wall(work)} > {case.page_ms} ms")
        if rows == 0:
            problems.append(f'page {number}: no rows, yet the walk went on')
    if complete:
        returned = sum(rows for rows, _ in pages)
        if returned != selected:
            problems.append(f'the walk returned {returned} rows of {selected} selected')
        for unit in ('sql_steps', 'py_events'):
            total = sum(work[unit] for _, work in pages)
            if total > case.c * selected + case.c_b:
                problems.append(f'whole walk: {unit} {total} > {case.c}×W+{case.c_b} (W={selected})')
    return problems


CASES = [
    # Today's v1 through the host's dispatch, which answers from the Catalog while it serves (line A; item 79(1)):
    # the scanning old path these five once measured is line A's oracle now, never asked here.
    Case('v1 state by id', lambda t: t.dispatch('state', execution_id=t.fx.live_ids[0]), lambda r: 1),
    Case('v1 list one id, first page', lambda t: t.dispatch('list', execution_ids=[t.fx.live_ids[0]], paged=True),
         page_rows),
    Case('v1 list live, first page', lambda t: t.dispatch('list', live=True, paged=True, summary=True), page_rows),
    Case('v1 list Managers, first page', lambda t: t.dispatch('list', role='Manager', all=True, paged=True,
                                                               summary=True), page_rows),
    # The default 14-day window's first page is not a fixed-size answer here: this store spreads history over a year,
    # so the window selects n·14/365 records (about 400, 4,000 and 19,400 at the three sizes) and its first page
    # gathers and sorts that selection once, linearly (about 16 steps a selected id on the Catalog). That is §8's
    # a·W·log W shape, judged in WALKS on the window store and in line A's STORE_WALKS on this one.
    # Each program it answers carries every member counted, and that count grows with history: it costs what it
    # returns (line A's activity_rows and bound), never a fixed-size answer.
    Case('v1 program_activity, last hour', lambda t: t.dispatch('program_activity', since=int((t.fx.now - 3600) * 1000)),
         lambda r: len(r['programs']) + sum(program['sessions'] for program in r['programs']), a=60),
]
REFUSALS = [
    # (name, a read no index can serve, expected refusal type, today's known failure)
    ('v1 list by a title fragment is refused, never scanned',
     lambda t: t.dispatch('list', all=True, paged=True, title_contains='session 4'), ValueError,
     'today an unknown selection parameter is ignored and the whole store is walked'),
]
WALKS = [
    Walk(f'v1 list sparse window, 10 of {WINDOW_SIZE:,}', *v1_walk(window_days=SPARSE_DAYS, summary=True),
         selected=lambda t: len(t.fx.sparse_ids)),
    Walk(f'v1 list large selection, {SPARSE + LARGE:,} of {WINDOW_SIZE:,}', *v1_walk(window_days=LARGE_DAYS, summary=True),
         selected=lambda t: len(t.fx.recent_ids)),
]


def cards(build_store):
    """Build with line A's card builder in ``PREPARE`` for this one build (item 79(1)): the store holds every card, so
    the Catalog serves from the start. ``PREPARE`` is restored after, since line A's first-build test builds a store
    with none."""
    import test_claude_catalog_cost
    saved = list(PREPARE)
    PREPARE[:] = saved + [test_claude_catalog_cost.prepare_cards]
    try:
        return build_store()
    finally:
        PREPARE[:] = saved


@pytest.fixture(scope='session')
def targets(tmp_path_factory):
    built = {n: Target(cards(lambda: build(tmp_path_factory.mktemp(f'cost-{n}'), n))) for n in SIZES}
    yield built
    for target in built.values():
        target.close()


@pytest.fixture(scope='session')
def window_target(tmp_path_factory):
    target = Target(cards(lambda: build(tmp_path_factory.mktemp(f'cost-window-{WINDOW_SIZE}'), WINDOW_SIZE,
                                        shape='window')))
    yield target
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


def known(case):
    """A stated known failure: strict, and only by its own bound (an error elsewhere is never taken for it)."""
    return [pytest.mark.xfail(strict=True, raises=AssertionError, reason=case.known)] if case.known else []


def case_params():
    return [pytest.param(case, id=case.name, marks=known(case)) for case in CASES]


@pytest.mark.parametrize('case', case_params())
def test_read_costs_what_it_returns(case, targets, record_property):
    measured = {}
    for n, target in targets.items():
        answer, work = target.meter.measure(lambda: case.ask(target), walls=0 if case.known else 3)
        measured[n] = (case.rows(answer), work)
    record_property('cost', json.dumps({n: {'rows': rows, **work} for n, (rows, work) in measured.items()}))
    problems = check(case, measured)
    assert not problems, f'{case.name}: ' + '; '.join(problems)


def uncached_plans():
    """Drop line A's cached walk plans (``catalog.v1``'s 64-plan cache), so the next first page builds its plan as a
    caller's own first page does. Without it the timed repeats of a first page reuse the plan the metered run cached
    under the stand-in's frozen clock, and its wall reads low (leg 4's caveat)."""
    from claude_headless.catalog import v1
    with v1._plans_lock:
        v1._plans.clear()


def walk(case, target):
    """Meter a walk page by page: ``(W, pages, complete)``. The first page is metered and timed uncached (each run
    builds its plan: ``uncached_plans``), its cached wall kept beside it (``wall_cached_ms``); every later page
    slices the plan the walk cached. It stops at the first later page over the fixed page bound (the walk has failed;
    measuring the rest would only repeat it), or after W + 2 pages (a cursor that never ends)."""
    selected, pages, walls = case.selected(target), [], 0 if case.known else 3
    answer, work = target.meter.measure(lambda: case.first(target), walls=walls, before=uncached_plans)
    if walls:
        work['wall_cached_ms'] = target.meter.measure(lambda: case.first(target), walls=walls)[1]['wall_ms']
    pages.append((case.rows(answer), work))
    while len(pages) < selected + 2:
        previous = answer
        answer, work = target.meter.measure(lambda: case.follow(target, previous), walls=walls)
        if answer is None:
            return selected, pages, True
        pages.append((case.rows(answer), work))
        if any(work[unit] > case.page_a * pages[-1][0] + case.page_b for unit in ('sql_steps', 'py_events')):
            break
    return selected, pages, False


def walk_params():
    return [pytest.param(case, id=case.name, marks=known(case)) for case in WALKS]


@pytest.mark.parametrize('case', walk_params())
def test_a_walk_costs_what_it_selects(case, window_target, record_property):
    selected, pages, complete = walk(case, window_target)
    record_property('cost', json.dumps({'selected': selected, 'complete': complete, 'pages': len(pages),
                                        'first': {'rows': pages[0][0], **pages[0][1]},
                                        'later': [{'rows': rows, **work} for rows, work in pages[1:4]]}))
    problems = check_walk(case, selected, pages, complete)
    assert not problems, f'{case.name}: ' + '; '.join(problems)


@pytest.mark.parametrize('name, ask, refused, known', [
    pytest.param(*item, id=item[0], marks=[pytest.mark.xfail(strict=True, reason=item[3])] if item[3] else [])
    for item in REFUSALS])
def test_a_read_no_index_serves_is_refused(name, ask, refused, known, targets):
    target = targets[max(targets)]
    with pytest.raises(refused):
        ask(target)
