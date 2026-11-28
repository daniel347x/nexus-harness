"""Line A's cost proofs (contract rev 1 [ap:HHYXMF] §8, §11 B3-B7): the Catalog's answers cost what they return.

They run on line F's leg-1 harness, ``test_claude_cost_reads``: its record generator ``synthetic``, its fixture writer
``build``, its clock-free ``Meter`` and its bound ``check``. The sizes are ``cost.SIZES``: 5,000, 100,000 and 500,000
records (``CLAUDE_COST_SIZES`` narrows them for a quick look). Every answer is measured in SQLite steps and in the
host code's Python events, the Meter's two clock-free units, with wall time beside them (the least of three runs). The
measured call is the whole answer, from its parameters to the reply, so sorting, rendering and cursor construction
are counted.

- **Fixed-size answers against growing history** (``FIXED``): the same rows at every size. Each costs at most 1.2
  times its 5,000-record cost (line F's ``check``), and at most ``a`` per row plus ``b``.
- **A sparse window** (``SPARSE_CASES``): line F's records re-aged so that exactly 10 of n fall inside every window and
  none is kept. The first page and the unpaged answer cost the same at 500,000 as at 5,000.
- **Large selections and the legacy window walk** (``STORE_WALKS``, on the standard store at every size): a window
  selecting W rows (the 14-day default, and 36.5 days: about 50,000 of 500,000). The first page stays within a·W·log W
  (its clock-free units are linear in W, its wall within W·log W). Every later page stays within the fixed page bound,
  the same at every size. The whole walk stays within c·W.
- **The same shapes on line F's window store** (``CARD_WALKS``, line F's leg 2: 500,000 records, 10 active in the last
  hour, 50,010 in the 14-day window, nothing kept), every page metered and judged by line F's own ``check_walk``. The
  list is empty until line F's leg 2 is on this branch (``WINDOW_STORE``).
- **A union of keys** (``UNION_WALKS``, [ap:BQKQDF] 107): a fixed-size ``programs`` union (``build_union``: 367
  programs of 12, the shape of line D's Programs week, the same at every size), alone and with ``live`` and one id,
  every page metered: line F's ``check_walk`` at each size (later pages within the fixed page bound, the whole walk
  within c·W) and its ``check`` across sizes (the first page, page 2 and a middle page within 1.2 times).
- **A record write** adds the same few steps at every size and no commit. **The first full build at 100,000** runs in
  bounded background steps (B6), and its attach does no build on the start-up path (B7).
- **Item 78** ([ap:BQKQDF] 65, 78): ``quota`` answers by login, never refused; its bytes and cost at 28, 64 and 500
  quota groups, and ``oc_backend.quota_snapshot``'s answer unchanged on every selection.

**How another line runs these cases.** Each case is ``ask(t) -> answer`` on a target with ``t.ro`` (any read-only
connection on the fixture store), ``t.fx`` (line F's ``Fixture``) and ``t.head`` (the store's card version, for
``changes``). Line F: ``PREPARE.append(prepare_cards)`` gives every fixture store its cards. ``FIXED`` and
``SPARSE_CASES`` are ``cost.Case`` objects its ``check`` judges as they stand, and ``CARD_WALKS`` and ``UNION_WALKS``
are its own ``Walk`` objects (``UNION_WALKS`` on ``build_union``'s store). ``STORE_WALKS`` are judged by ``check_store_walk`` here, and the sparse shape is ``build_sparse``. Line B: the
same cases, with ``t.ro`` a Reader worker's connection; the functions they call (``catalog.list_v1`` and the six
questions) are the Reader's code, unchanged. ``CLAUDE_CATALOG_COST_REPORT=/path.json`` writes every measurement into
one JSON file. No test reads ``cards``: every answer comes through the Catalog's entry points.
"""
import asyncio
import json
import math
import os
import random
import sqlite3
import time
import types
from dataclasses import dataclass

import pytest

import test_claude_cost_reads as cost
from claude_headless import catalog
from claude_headless.catalog import cards as card_writer, questions, v1
from claude_headless.host import Host
from claude_headless.store import Store

SIZES = cost.SIZES
NOW = 1_800_000_000.0          # line F's fixture instant (cost.build)
SPARSE = 10                    # rows a sparse window selects, at every size
PAGE = 100                     # v1 list's default page
WRITES = 100                   # record writes per measured block
REPORT = os.environ.get('CLAUDE_CATALOG_COST_REPORT')
MEASURED = {}                  # every measurement, by case name and size, for REPORT


def stand_in(store, now=NOW):
    """The least core the Catalog's writer needs: its store, clocks, collection threshold and parts lists (no process,
    no event loop, nothing resident). ``Host.dispatch`` runs on it too."""
    return types.SimpleNamespace(
        store=store, sessions={}, stopping=False, monotonic=time.monotonic, collection_threshold=10800,
        health_parts=[], serve_parts=[], list_cursor_scope='cost-test',
        supervisor=types.SimpleNamespace(clock=lambda: now, attention_for=lambda sid: []))


def attach(store, now=NOW):
    """The Catalog attached to a stand-in core on ``store``; the process's own attached Catalog is left as it was."""
    previous = catalog._attached
    try:
        return catalog.attach(stand_in(store, now))
    finally:
        catalog._attached = previous


def prepare_cards(store, now=NOW, budget=1.0):
    """Line F's ``PREPARE`` hook: the Catalog's own first build on a written fixture store. It uses the core's code,
    with steps of ``budget`` seconds (the core's are 12 ms) so a 500,000-record fixture builds in one pass; the hooks
    are removed afterwards."""
    attached = attach(store, now)
    try:
        assert attached.run_pending(budget=budget), attached.health()
    finally:
        store.record_hook = store.commit_hook = None


def write_store(root, records, now=NOW, cards=True):
    """Line F's ``build`` for records of another shape: one batch, then the cards."""
    store = Store(root)
    with store.batch():
        for record in records:
            store.put('sessions', record['native_uuid'], record)
    if cards:
        prepare_cards(store, now)
    store.db.close()
    fx = cost.Fixture(root, now)
    fx.all_ids = [record['execution_id'] for record in records]
    return fx


def build_standard(root, n):
    """Line F's fixture store, exactly (``cost.build``), with the Catalog's cards through its ``PREPARE`` seam."""
    saved = list(cost.PREPARE)
    cost.PREPARE[:] = saved + [prepare_cards]
    try:
        return cost.build(root, n)
    finally:
        cost.PREPARE[:] = saved


def build_sparse(root, n):
    """Line F's records (``cost.synthetic``), re-aged: every record is finished and nothing is kept, the first SPARSE
    are active in the last hour, and every other is at least 30 days old (tombstones archived as old). Every window
    of 1 to 29 days selects exactly SPARSE of n."""
    rng = random.Random(n)
    records = cost.synthetic(n, NOW, rng)
    for index, record in enumerate(records):
        record.update(state='exited', owner='gone', pending_message_uuids=[])
        record.pop('archived', None)
        age = rng.uniform(60, 3600) if index < SPARSE else 30 * 86400 + rng.uniform(0, 335 * 86400)
        record['last_activity_at'], record['first_launched_at'] = NOW - age, NOW - age - 60
        if index >= SPARSE and index % 3:
            record['archived'] = {'at': int((NOW - age + 3600) * 1000), 'key': 'claude:' + record['native_uuid'],
                                  'by': 'rig'}
    fx = write_store(root, records)
    fx.live_ids = fx.all_ids[:SPARSE]  # the selected ones
    return fx


class Reader:
    """One fixture store as a reader sees it: a read-only connection and line F's Meter on it."""

    def __init__(self, fx):
        self.fx = fx
        self.ro = sqlite3.connect(f'file:{fx.root / "host.sqlite3"}?mode=ro', uri=True, isolation_level=None)
        self.ro.execute('PRAGMA query_only=1')
        self.meter = cost.Meter([self.ro])
        self.head = catalog.session(asked(self), id=fx.all_ids[0])['version']

    def close(self):
        self.ro.close()


def clocks(t):
    """An answer's clocks: the fixture's own instant (its records are aged from it) and the cursor scope."""
    return {'now': t.fx.now, 'settled_now': t.fx.now, 'cursor_scope': 'cost-test'}


def asked(t):
    """A question's connection with the fixture's clock (a bare connection would read the real one)."""
    return v1.Context(t.ro, **clocks(t))


def first_page(params):
    """v1 list's first page of a selection, its walk plan built afresh, never one cached by an earlier call."""
    def ask(t):
        v1._plans.clear()
        return catalog.list_v1(t.ro, {**params(t), 'paged': True}, **clocks(t))
    return ask


def unpaged(params):
    def ask(t):
        v1._plans.clear()
        return catalog.list_v1(t.ro, params(t), **clocks(t))
    return ask


def one(answer):
    return 1


def rows(answer):
    """Rows an answer returns: a question's rows, a v1 page's records, a v1 array."""
    if isinstance(answer, list):
        return len(answer)
    return len(answer['records'] if 'records' in answer else answer['rows'])


def seat_rows(answer):
    return len(answer['busy_on_socket']) + len(answer['title_taken']) + len(answer['quota']['stored']) + 1


def activity_rows(answer):
    """program_activity's work: each program answered and every member it counted off ``(program, sid)``."""
    return len(answer['programs']) + sum(program['sessions'] for program in answer['programs'])


Case = cost.Case
FIXED = [
    Case('session by id', lambda t: catalog.session(asked(t), id=t.fx.live_ids[0]), one),
    Case('session by id: record row, every include, window_for', lambda t: catalog.session(
        asked(t), id=t.fx.live_ids[1], fields='record', include=['recovery', 'last_receipt', 'synthetic'],
        window_for='claude-sonnet-5-5'), one),
    Case('live: cards (200 of n)', lambda t: catalog.live(asked(t)), rows),
    Case('live: summary, first page', lambda t: catalog.live(asked(t), fields='summary'), rows),
    Case('inventory by role Manager: summary (64 of n)',
         lambda t: catalog.inventory(asked(t), by='role', value='Manager', fields='summary'), rows),
    Case('inventory by ids: 5 live', lambda t: catalog.inventory(asked(t), by='ids', value=t.fx.live_ids[:5]), rows),
    Case('changes: the last 10', lambda t: catalog.changes(asked(t), since=t.head - 10), rows),
    Case('seat_facts: a live socket and title', lambda t: catalog.seat_facts(
        asked(t), socket='[ap:S00000]', title='session 0'), seat_rows),
    Case('v1 state by id', lambda t: catalog.state_v1(t.ro, {'execution_id': t.fx.live_ids[0]}, **clocks(t)), one),
    Case('v1 list one id: first page', first_page(lambda t: {'execution_ids': [t.fx.live_ids[0]]}), rows),
    Case('v1 list live: first page, summary', first_page(lambda t: {'live': True, 'summary': True}), rows),
    Case("v1 list Managers in the default window (the App's list): first page, summary",
         first_page(lambda t: {'role': 'Manager', 'summary': True}), rows),
    Case('v1 list Managers, all: first page, summary', first_page(lambda t: {'role': 'Manager', 'all': True,
                                                                              'summary': True}), rows),
    Case('v1 list Managers, all: unpaged', unpaged(lambda t: {'role': 'Manager', 'all': True}), rows),
    Case('v1 program_activity: last hour', lambda t: catalog.program_activity_v1(
        t.ro, {'since': int((t.fx.now - 3600) * 1000)}, **clocks(t)), activity_rows, a=60),
]
"""Fixed-size answers on line F's standard store (200 live, 64 Managers at every size)."""

SPARSE_CASES = [
    Case('sparse: v1 list default window, first page', first_page(lambda t: {}), rows),
    Case('sparse: v1 list default window, first page, summary', first_page(lambda t: {'summary': True}), rows),
    Case('sparse: v1 list one day, first page', first_page(lambda t: {'window_days': 1}), rows),
    Case('sparse: v1 list default window, unpaged', unpaged(lambda t: {}), rows),
    Case('sparse: inventory by window, one day', lambda t: (v1._plans.clear(), catalog.inventory(
        asked(t), by='window', value=86400))[1], rows),
    Case('sparse: inventory by window, newest 5', lambda t: (v1._plans.clear(), catalog.inventory(
        asked(t), by='window', value=86400, newest=5))[1], rows),
]
"""A window selecting exactly 10 of n, on ``build_sparse``'s store."""


@dataclass
class StoreWalk:
    """A paged window walk on the standard store at every size, and its bounds. The first page's steps and events
    stay within ``first_a``·W + ``b`` (linear, so within a·W·log W), and its wall within ``wall_a``·W·log2 W +
    ``wall_b`` ms. Every later page stays within the page bound and costs the same at every size (line F's ``check``).
    The whole walk stays within ``whole_c``·W + ``b``."""
    name: str
    params: dict
    first_a: float = 40
    whole_c: float = 1500
    b: float = 300_000
    wall_a: float = 0.0005
    wall_b: float = 40


STORE_WALKS = [
    StoreWalk('the legacy window walk: 14 days, summary', {'summary': True}),
    StoreWalk('the legacy window walk: 14 days, full rows', {}),
    StoreWalk('a large selection: 36.5 days (about 50,000 of 500,000), summary', {'window_days': 36.5,
                                                                                   'summary': True}),
]


def cards_page(t, params):
    """One v1 list page from the cards. A first page builds its walk plan afresh, never one an earlier run cached."""
    if params.get('cursor') is None:
        v1._plans.clear()
    return catalog.list_v1(t.ro, params, **clocks(t))


def window_page(t, params):
    """One ``inventory by window`` page, its plan built afresh on the first page."""
    if params.get('cursor') is None:
        v1._plans.clear()
    return catalog.inventory(asked(t), **params)


WINDOW_STORE = hasattr(cost, 'synthetic_window') and hasattr(cost, 'check_walk')
"""Line F's leg-2 window store and page-by-page walk check (``origin/host-architecture-f`` 4f0856db): the cards'
walks below run on it as soon as it is on this branch; until then the list is empty."""
CARD_WALKS = [] if not WINDOW_STORE else [
    cost.Walk('cards: v1 list sparse window (one hour), summary',
              *cost.walk_of(cards_page, window_days=cost.SPARSE_DAYS, summary=True, paged=True),
              selected=lambda t: len(t.fx.sparse_ids)),
    cost.Walk('cards: v1 list large selection (the 14-day window), summary',
              *cost.walk_of(cards_page, window_days=cost.LARGE_DAYS, summary=True, paged=True),
              selected=lambda t: len(t.fx.recent_ids)),
    cost.Walk('cards: v1 list large selection (the default window), full rows', *cost.walk_of(cards_page, paged=True),
              selected=lambda t: len(t.fx.recent_ids)),
    cost.Walk('cards: inventory by window, sparse (one hour)', *cost.walk_of(window_page, by='window', value=3600),
              selected=lambda t: len(t.fx.sparse_ids)),
]
"""§8's sparse window and large selection on line F's window store, judged by its ``check_walk`` (every page)."""

UNION_PROGRAMS, UNION_MEMBERS = 367, 12   # line D's Programs week: the 367 programs the pane asks for, a dozen each
UNION_W = UNION_PROGRAMS * UNION_MEMBERS  # 4,404 rows at every size
UNION_CORES = [f'U{index:05d}' for index in range(UNION_PROGRAMS)]


def build_union(root, n):
    """Line F's records (``cost.synthetic``) with UNION_W of the history moved into UNION_PROGRAMS programs of
    UNION_MEMBERS each, the same at every size, their ids scattered through the table among all the rest (whose 500
    programs grow with history): a fixed-size ``programs`` union."""
    rng = random.Random(n)
    records = cost.synthetic(n, NOW, rng)
    for index, record in enumerate(records[cost.LIVE + cost.MANAGERS:][:UNION_W]):
        record['program'] = f'[ap:{UNION_CORES[index % UNION_PROGRAMS]}]'
    fx = write_store(root, records)
    fx.live_ids = fx.all_ids[:cost.LIVE]
    return fx


def union_page(t, params):
    """One page of a union that also names the store's last id (neither in the union's programs nor live)."""
    return cards_page(t, {**params, 'execution_ids': [t.fx.all_ids[-1]]})


UNION_WALKS = [
    cost.Walk(f'cards: v1 list a programs union ({UNION_PROGRAMS} programs of {UNION_MEMBERS}), summary',
              *cost.walk_of(cards_page, programs=UNION_CORES, summary=True, paged=True), selected=lambda t: UNION_W),
    cost.Walk('cards: v1 list a programs union with live and one id, full rows',
              *cost.walk_of(union_page, programs=UNION_CORES, live=True, paged=True),
              selected=lambda t: UNION_W + cost.LIVE + 1),
]
"""§8's large-selection clause for a union of keys ([ap:BQKQDF] 107), on ``build_union``'s store at every size."""


def walk_pages(t, params):
    """Every page of one paged selection, as the client walks it, from a fresh plan: (rows, pages, cursors)."""
    v1._plans.clear()
    total, pages, cursors, cursor = 0, 0, [], None
    while True:
        page = catalog.list_v1(t.ro, {**params, 'paged': True, 'cursor': cursor}, **clocks(t))
        total, pages = total + len(page['records']), pages + 1
        if not page['has_more']:
            return total, pages, cursors
        cursor = page['cursor']
        cursors.append(cursor)


def check_store_walk(walk, measured):
    """The walk's bounds at every size: (failures as text). ``measured``: {n: {W, first, later: [work], whole}}."""
    problems = []
    for n, found in sorted(measured.items()):
        selected = found['W']
        for unit in ('sql_steps', 'py_events'):
            if found['first'][unit] > walk.first_a * selected + walk.b:
                problems.append(f"{n}: first page {unit} {found['first'][unit]} > {walk.first_a}×{selected}+{walk.b}")
            if found['whole'][unit] > walk.whole_c * selected + walk.b:
                problems.append(f"{n}: whole walk {unit} {found['whole'][unit]} > {walk.whole_c}×{selected}+{walk.b}")
        allowed = walk.wall_a * selected * math.log2(selected + 2) + walk.wall_b
        if found['first']['wall_ms'] > allowed:
            problems.append(f"{n}: first page wall {found['first']['wall_ms']} ms > {allowed:.1f} ms (W·log W)")
    for index in range(min(len(found['later']) for found in measured.values())):
        later = {n: (PAGE, found['later'][index]) for n, found in measured.items()}
        problems += [f'later page {index + 1}: {problem}' for problem in
                     cost.check(Case('page', None, None, a=600, b=60_000), later)]
    return problems


def note(name, measured):
    MEASURED[name] = {str(n): value for n, value in measured.items()}


@pytest.fixture(scope='module', autouse=True)
def report():
    yield
    if REPORT:
        with open(REPORT, 'w', encoding='utf-8') as handle:
            json.dump({'sizes': list(SIZES), 'measured': MEASURED}, handle, indent=1, sort_keys=True)


@pytest.fixture(scope='module')
def standard(tmp_path_factory):
    built = {n: Reader(build_standard(tmp_path_factory.mktemp(f'catalog-cost-{n}'), n)) for n in SIZES}
    yield built
    for target in built.values():
        target.close()


@pytest.fixture(scope='module')
def sparse(tmp_path_factory):
    built = {n: Reader(build_sparse(tmp_path_factory.mktemp(f'catalog-sparse-{n}'), n)) for n in SIZES}
    yield built
    for target in built.values():
        target.close()


def judge(case, targets):
    measured = {}
    for n, target in targets.items():
        answer, work = target.meter.measure(lambda: case.ask(target))
        measured[n] = (case.rows(answer), work)
    note(case.name, {n: {'rows': found, **work} for n, (found, work) in measured.items()})
    return measured


@pytest.mark.parametrize('case', FIXED, ids=[case.name for case in FIXED])
def test_a_fixed_answer_costs_the_same_however_much_history_is_kept(case, standard):
    measured = judge(case, standard)
    problems = cost.check(case, measured)
    assert not problems, f'{case.name}: ' + '; '.join(problems)


@pytest.mark.parametrize('case', SPARSE_CASES, ids=[case.name for case in SPARSE_CASES])
def test_a_sparse_window_costs_its_rows(case, sparse):
    measured = judge(case, sparse)
    assert {found for found, _ in measured.values()} == {SPARSE} or 'newest' in case.name, measured
    problems = cost.check(case, measured)
    assert not problems, f'{case.name}: ' + '; '.join(problems)


@pytest.fixture(scope='module')
def window(tmp_path_factory):
    """Line F's window store (leg 2: nothing kept, 10 active in the last hour, 50,000 more over 13 days), with cards."""
    saved = list(cost.PREPARE)
    cost.PREPARE[:] = saved + [prepare_cards]
    try:
        fx = cost.build(tmp_path_factory.mktemp(f'catalog-window-{cost.WINDOW_SIZE}'), cost.WINDOW_SIZE,
                        shape='window')
    finally:
        cost.PREPARE[:] = saved
    target = Reader(fx)
    yield target
    target.close()


@pytest.mark.parametrize('case', CARD_WALKS, ids=[case.name for case in CARD_WALKS])
def test_the_cards_walk_line_f_window_store_at_its_selection_cost(case, window):
    selected, pages, complete = cost.walk(case, window)
    note(case.name, {cost.WINDOW_SIZE: {
        'W': selected, 'pages': len(pages), 'complete': complete, 'first': {'rows': pages[0][0], **pages[0][1]},
        'later_max': {unit: max((work[unit] for _, work in pages[1:]), default=0)
                      for unit in ('sql_steps', 'py_events', 'wall_ms')},
        'whole': {unit: round(sum(work[unit] for _, work in pages), 3) for unit in ('sql_steps', 'py_events',
                                                                                   'wall_ms')}}})
    problems = cost.check_walk(case, selected, pages, complete)
    assert not problems, f'{case.name}: ' + '; '.join(problems)


@pytest.mark.parametrize('walk', STORE_WALKS, ids=[walk.name for walk in STORE_WALKS])
def test_a_window_walk_costs_its_selection(walk, standard):
    measured = {}
    for n, t in standard.items():
        (selected, pages, cursors), whole = t.meter.measure(lambda: walk_pages(t, walk.params))
        _, first = t.meter.measure(lambda: first_page(lambda _t: walk.params)(t))
        later = []
        full = cursors[:-1]  # the cursors to full pages: page 2 and a middle one, never the last
        for cursor in ([full[0], full[(len(full) - 1) // 2]] if full else []):
            first_page(lambda _t: walk.params)(t)  # the plan built, as the client's first page left it
            page, work = t.meter.measure(lambda: catalog.list_v1(t.ro, {**walk.params, 'paged': True,
                                                                       'cursor': cursor}, **clocks(t)))
            assert len(page['records']) == PAGE
            later.append(work)
        measured[n] = {'W': selected, 'pages': pages, 'first': first, 'later': later, 'whole': whole}
    note(walk.name, measured)
    problems = check_store_walk(walk, measured)
    assert not problems, f'{walk.name}: ' + '; '.join(problems)


@pytest.fixture(scope='module')
def union(tmp_path_factory):
    built = {n: Reader(build_union(tmp_path_factory.mktemp(f'catalog-union-{n}'), n)) for n in SIZES}
    yield built
    for target in built.values():
        target.close()


@pytest.mark.parametrize('case', UNION_WALKS, ids=[case.name for case in UNION_WALKS])
def test_a_union_of_keys_walks_a_plan_at_its_selection_cost(case, union):
    """A fixed-size union of programs ([ap:BQKQDF] 107) at every size. At each, line F's ``check_walk``: the first page
    within a·W·log W, every later page within the fixed page bound, the whole walk within c·W with every selected row
    returned once, and wall per page within B5. Across sizes, line F's ``check``: the first page, page 2 and a middle
    page each within 1.2 times its smallest-store cost. Before line A2 every page reopened one keyset per program and
    re-read what remained of each, so page 2 cost about the whole selection."""
    measured, problems = {}, []
    for n, t in union.items():
        selected, pages, complete = cost.walk(case, t)
        problems += [f'{n}: {problem}' for problem in cost.check_walk(case, selected, pages, complete)]
        measured[n] = (selected, pages, complete)
    note(case.name, {n: {
        'W': selected, 'pages': len(pages), 'complete': complete, 'first': {'rows': pages[0][0], **pages[0][1]},
        'later_max': {unit: max((work[unit] for _, work in pages[1:]), default=0)
                      for unit in ('sql_steps', 'py_events', 'wall_ms')},
        'whole': {unit: round(sum(work[unit] for _, work in pages), 3) for unit in ('sql_steps', 'py_events',
                                                                                   'wall_ms')}}
        for n, (selected, pages, complete) in measured.items()})
    selected, shortest = measured[min(measured)][0], min(len(pages) for _, pages, _ in measured.values())
    for index, bound in ((0, Case('first page', None, None, a=0, b=case.a * cost.wlog(selected) + case.b)),
                         (1, Case('page 2', None, None, a=case.page_a, b=case.page_b)),
                         (shortest // 2, Case('a middle page', None, None, a=case.page_a, b=case.page_b))):
        if index < shortest:
            problems += [f'{bound.name}: {problem}' for problem in
                         cost.check(bound, {n: pages[index] for n, (_, pages, _) in measured.items()})]
    assert not problems, f'{case.name}: ' + '; '.join(problems)


def test_the_core_answers_from_cards_at_the_same_cost(standard):
    """The same answers through ``Host.dispatch`` with the Reader off (§6): the core's Catalog answers them itself."""
    for name, method, params, expect in (
            ('core: v1 list Managers, all: first page, summary', 'list',
             lambda t: {'role': 'Manager', 'all': True, 'summary': True, 'paged': True}, 64),
            ('core: v1 state by id', 'state', lambda t: {'execution_id': t.fx.live_ids[0]}, 1),
            ('core: live', 'live', lambda t: {}, cost.LIVE)):
        measured = {}
        for n, t in standard.items():
            store = Store(t.fx.root)
            try:
                core = stand_in(store, t.fx.now)
                core.catalog = attach(store, t.fx.now)
                assert core.catalog.serving()
                meter = cost.Meter([store.db])
                answer, work = meter.measure(lambda: asyncio.run(Host.dispatch(
                    core, {'method': method, 'params': params(t)})))
                found = 1 if method == 'state' else rows(answer)
                assert found == expect, (name, found)
                measured[n] = (found, work)
            finally:
                store.db.close()
        note(name, {n: {'rows': found, **work} for n, (found, work) in measured.items()})
        problems = cost.check(Case(name, None, None), measured)
        assert not problems, f'{name}: ' + '; '.join(problems)


def test_a_record_write_adds_the_same_few_steps_and_no_commit(standard):
    """The added cost of the card a record write stages, at every size: steps and Python events per write with the
    Catalog attached and without (alternating blocks), unbatched (one commit each) and in one batch."""
    measured = {}
    for n, t in standard.items():
        store = Store(t.fx.root)
        try:
            attached = attach(store, t.fx.now)
            sids = [eid[3:] for eid in t.fx.all_ids[cost.LIVE + cost.MANAGERS:][:WRITES]]
            records = {sid: store.get('sessions', sid) for sid in sids}
            stamp = [0]

            def block(batched):
                stamp[0] += 1
                if batched:
                    with store.batch():
                        for sid in sids:
                            store.put('sessions', sid, dict(records[sid], close_reason=f'cost {stamp[0]}'))
                else:
                    for sid in sids:
                        store.put('sessions', sid, dict(records[sid], close_reason=f'cost {stamp[0]}'))
            found = {}
            for batched in (False, True):
                for hooked in (True, False, True, False):
                    store.record_hook, store.commit_hook = ((attached.record_hook, attached.commit_hook) if hooked
                                                            else (None, None))
                    statements = []
                    store.db.set_trace_callback(statements.append)
                    block(batched)
                    store.db.set_trace_callback(None)
                    commits = sum(text.strip().upper() == 'COMMIT' for text in statements)
                    _, work = cost.Meter([store.db]).measure(lambda: block(batched))
                    key = ('batch' if batched else 'unbatched', 'card' if hooked else 'bare')
                    previous = found.get(key)
                    work = {unit: work[unit] / WRITES for unit in work}
                    found[key] = work if previous is None else {u: min(previous[u], work[u]) for u in work}
                    assert commits == (1 if batched else WRITES), (key, commits)  # the card adds no commit
            store.record_hook = store.commit_hook = None
            measured[n] = {f'{mode} {kind}': found[(mode, kind)] for mode, kind in found}
            for mode in ('unbatched', 'batch'):
                measured[n][f'{mode} added'] = {unit: round(found[(mode, 'card')][unit] - found[(mode, 'bare')][unit], 4)
                                                for unit in ('sql_steps', 'py_events', 'wall_ms')}
        finally:
            store.db.close()
    note('a record write: per write, with the card and without', measured)
    smallest = measured[min(measured)]
    for n, found in measured.items():
        for mode in ('unbatched', 'batch'):
            added = found[f'{mode} added']
            assert added['sql_steps'] < 20_000 and added['py_events'] < 20_000, (n, mode, added)
            assert added['sql_steps'] <= cost.FLAT * smallest[f'{mode} added']['sql_steps'] + 1000, (n, mode, added)
            assert added['py_events'] <= cost.FLAT * smallest[f'{mode} added']['py_events'] + 1000, (n, mode, added)


def test_the_first_full_build_at_100000_runs_in_bounded_background_steps(tmp_path_factory):
    """A store with no cards: attach plans the build without doing it (B7), then the core's own 12 ms steps build
    every card, each step's own work well inside B6's 50 ms (its commit's sync reported beside it)."""
    n = 100_000 if 100_000 in SIZES else max(SIZES)
    fx = cost.build(tmp_path_factory.mktemp('catalog-first-build'), n)  # line F's fixture, no PREPARE: no cards
    store = Store(fx.root)
    try:
        started = time.perf_counter()
        attached = attach(store, fx.now)
        attach_ms = (time.perf_counter() - started) * 1000
        assert not attached.ready and not attached.serving()
        steps, works, commits, committing = [], [], [], []
        store.db.set_trace_callback(  # the moment each step's COMMIT starts: the step's work before, its sync after
            lambda text: committing.append(time.perf_counter()) if text.strip().upper() == 'COMMIT' else None)
        while attached.has_work():
            committing.clear()
            began = time.perf_counter()
            assert attached.step()
            ended = time.perf_counter()
            steps.append(ended - began)
            works.append((committing[-1] if committing else ended) - began)
            commits.append(ended - committing[-1] if committing else 0.0)
        store.db.set_trace_callback(None)

        def ms(values, at):
            return round(sorted(values)[min(len(values) - 1, int(len(values) * at))] * 1000, 2)
        found = {'records': n, 'attach_ms': round(attach_ms, 2), 'steps': len(steps), 'total_s': round(sum(steps), 3),
                 'longest_step_ms': round(max(steps) * 1000, 2), 'p99_step_ms': ms(steps, 0.99),
                 'median_step_ms': ms(steps, 0.5), 'longest_work_ms': round(max(works) * 1000, 2),
                 'p99_work_ms': ms(works, 0.99), 'longest_commit_ms': round(max(commits) * 1000, 2),
                 'p99_commit_ms': ms(commits, 0.99), 'median_commit_ms': ms(commits, 0.5),
                 'step_budget_ms': card_writer.STEP_SECONDS * 1000}
        note('the first full build', {n: found})
        assert attached.ready and attached.serving()
        assert attach_ms < 500, found              # never a build on the start-up path (B7)
        # The step's own work: its 12 ms budget and one row fetch. Its commit's sync (the store's synchronous=FULL)
        # is reported beside it; the whole step's B6 is the rig's and R2's ([ap:BQKQDF] 75).
        assert found['longest_work_ms'] < 35, found
        reader = Reader(fx)
        try:
            assert rows(catalog.live(asked(reader))) == cost.LIVE  # every record has its card
        finally:
            reader.close()
    finally:
        store.db.close()


# ------------------------------------------------------------------------------------------------------- item 78

LOGINS = (('personal', '2d6902ef'), ('third', 'bdf51fd6'), ('work', '451788ce'))
FRAMES = 6  # framed records per group


def frame(record, at, rng, account, generation):
    """A stored-lane rate-limit frame shaped like the live store's (about 900 bytes as a quota row)."""
    reset = int(at + rng.uniform(600, 18000))
    record.update(
        generation=generation, account=account, last_rate_limit_account=account, last_rate_limit_generation=generation,
        last_rate_limit_at=at, last_rate_limit_cursor=f"{record['native_uuid']}:{rng.randrange(1, 4000)}",
        credential_binding={'mode': 'oauth', 'label': (account or {}).get('label') or 'default',
                            'config_dir': '/home/rig/.claude-' + ((account or {}).get('label') or 'default')},
        last_rate_limit_info={
            'status': 'allowed', 'rateLimitType': 'five_hour', 'resetsAt': reset, 'utilization': round(rng.random(), 3),
            'isUsingOverage': False, 'overageStatus': 'allowed', 'overageResetsAt': reset + 86400,
            'unifiedWindows': {'five_hour': {'utilization': round(rng.random(), 3), 'resetsAt': reset,
                                             'scope': 'account'},
                               'seven_day': {'utilization': round(rng.random(), 3), 'resetsAt': reset + 5 * 86400,
                                             'scope': 'account'}}})


def grouped(n, groups, rng):
    """Line F's records with stored-lane frames over ``groups`` quota groups: the legacy unattributed one, then the
    three logins' epochs in turn (the live store's groups grow one per account switch), FRAMES records each, older
    epochs older, except that the oldest epoch of the first login keeps the freshest frame of all (as personal's
    epoch 0 does on the live store), so dropping old epochs would change that login's answer."""
    records = cost.synthetic(n, NOW, rng)
    history = records[cost.LIVE + cost.MANAGERS:]
    plan = [None] + [(label, identity, epoch) for epoch in range(groups) for label, identity in LOGINS][:groups - 1]
    accounts = []
    for index, login in enumerate(plan):
        account = None if login is None else {'label': login[0], 'epoch': login[2],
                                              'identity': login[1] + '0' * 56, 'config_dir': '/home/rig/' + login[0]}
        accounts.append(account)
        for slot in range(FRAMES):
            record = history[index * FRAMES + slot]
            at = NOW - 86400 * (groups - index) / max(groups, 1) * 30 + slot
            if login is not None and login[2] == 0 and login[0] == LOGINS[0][0]:
                at = NOW - 60 + slot  # the freshest frame of its login, on its oldest epoch
            frame(record, at, rng, account, 1)
    return records, accounts


def answer_bytes(answer):
    return len(json.dumps(answer, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def per_login(stored):
    """The narrowing that leaves quota_snapshot's answer unchanged: a frame with an identity counts for exactly the
    selections with that identity (``oc_backend._frame_belongs_to``), any epoch, so per identity only its 4 newest
    frames across epochs; identity-less groups and the legacy group keep their own 4 newest."""
    import oc_backend
    by_login = {}
    for row in stored:
        account = oc_backend._frame_account(row) or {}
        key = ('identity', account['identity']) if account.get('identity') else (
            'group', json.dumps(account, sort_keys=True))
        by_login.setdefault(key, []).append(row)
    return [row for found in by_login.values() for row in sorted(
        found, key=lambda r: (r['last_rate_limit_at'], oc_backend.cursor_seq(r.get('last_rate_limit_cursor'))),
        reverse=True)[:4]]


def group_rows(records):
    """Every stored-lane group's 4 newest timed frames, read from the records themselves (the per-group answer item
    78 replaced), as quota rows: the independent oracle for the per-login answer."""
    import oc_backend
    from claude_headless.catalog import rules
    by_group = {}
    for record in records:
        group = rules.quota_group(record)
        at = record.get('last_rate_limit_at')
        if group is None or json.loads(group)['annual'] is not None or type(at) not in (int, float) \
                or not math.isfinite(at):
            continue
        by_group.setdefault(group, []).append(record)
    return [{key: r[key] for key in questions.QUOTA_FIELDS if key in r} for rows in by_group.values() for r in sorted(
        rows, key=lambda r: (r['last_rate_limit_at'], oc_backend.cursor_seq(r.get('last_rate_limit_cursor'))),
        reverse=True)[:4]]


def test_item_78_quota_answers_by_login_and_is_never_refused(tmp_path_factory):
    """Item 78 (§4's quota row, item 65's c-prime): for each login identity the 4 newest frames across all its epochs'
    groups, each identity-less group and the legacy one its own 4 newest; never refused for group count, and
    seat_facts embeds it unchanged. At 28, 64 and 500 groups: its bytes and cost; its rows are exactly the per-login
    narrowing of every group's 4 newest (read from the records); quota_snapshot answers on it as on every record for
    every selection, identity-scoped too; and narrowing by newest epoch instead (item 65's c) would change answers."""
    import oc_backend
    found = {}
    for groups in (28, 64, 500):
        rng = random.Random(groups)
        records, accounts = grouped(max(5000, (groups + 1) * FRAMES + cost.LIVE + cost.MANAGERS), groups, rng)
        fx = write_store(tmp_path_factory.mktemp(f'catalog-quota-{groups}'), records)
        fx.live_ids = fx.all_ids[:cost.LIVE]
        t = Reader(fx)
        try:
            answer, work = t.meter.measure(lambda: catalog.quota(asked(t)))
            facts, facts_work = t.meter.measure(lambda: catalog.seat_facts(asked(t), socket='[ap:S00000]'))
            assert facts['quota'] == answer  # embedded unchanged
            every = [Store.decode_session(raw) for (raw,) in t.ro.execute('SELECT CAST(record AS BLOB) FROM sessions')]
            per_group = group_rows(every)
            expected = per_login(per_group)
            assert sorted(r['native_uuid'] for r in answer['stored']) == sorted(r['native_uuid'] for r in expected)
            assert len(answer['stored']) <= 4 * (len(LOGINS) + 1)  # bounded by logins, never by epochs
            top = {}  # item 65's option (c): each login's newest epoch only (identity-less groups kept)
            for row in per_group:
                account = oc_backend._frame_account(row) or {}
                if account.get('identity'):
                    top[account['identity']] = max(top.get(account['identity'], -1), account['epoch'])
            epochs_only = [row for row in per_group if not (oc_backend._frame_account(row) or {}).get('identity')
                           or oc_backend._frame_account(row)['epoch'] == top[oc_backend._frame_account(row)['identity']]]
            selections = [dict(oc_backend.DEFAULT_ACCOUNT)] + [account for account in accounts if account] + [
                {'label': 'personal', 'epoch': 3, 'identity': None, 'config_dir': '/home/rig/personal'}]
            scoped = {identity: catalog.quota(asked(t), identity=identity)['stored']
                      for identity in {a['identity'] for a in selections if a.get('identity')}}
            changed = {'quota': 0, 'identity-scoped': 0, 'c: newest epochs only': 0}
            for selection in selections:
                def snap(rows):
                    return oc_backend.quota_snapshot(rows, now=NOW, login_at=0, account=selection)
                truth = snap(every)
                changed['quota'] += snap(answer['stored']) != truth
                if selection.get('identity'):
                    changed['identity-scoped'] += snap(scoped[selection['identity']]) != truth
                changed['c: newest epochs only'] += snap(epochs_only) != truth
            found[groups] = {'groups': groups, 'records': len(records), 'selections': len(selections),
                             'quota': {'bytes': answer_bytes(answer), 'rows': len(answer['stored']), **work},
                             'seat_facts': {'bytes': answer_bytes(facts), **facts_work},
                             'per-group answer before item 78': {'bytes': answer_bytes({'stored': per_group}),
                                                                 'rows': len(per_group)},
                             'answers changed': changed}
            assert changed['quota'] == 0 and changed['identity-scoped'] == 0, found[groups]
            assert changed['c: newest epochs only'] > 0, found[groups]  # an older epoch's freshest frame decides
        finally:
            t.close()
    note('item 78: quota by login', found)
