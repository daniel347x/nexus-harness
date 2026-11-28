"""Line A2 (contract rev 1 [ap:HHYXMF] §8; DECISION [ap:CV8PWD]; clarification 107 [ap:BQKQDF]): a v1 ``list``
selection that is a union of two or more keys walks a plan, as a window does, and answers exactly what the keyset
walk it replaced answered.

- **Byte for byte against the keyset walk.** ``keyset_candidates`` is ``catalog.v1.candidates``'s selectors branch as
  it stood at 3817ded8 (one stream per key, reopened from the cursor on every page and merged), kept here verbatim as
  the oracle. On line D's Programs-week store (``synthetic_records``, copied from line D's four-tab proof: 5,400
  records, 3,400 of them in the week, 25 live), each union in ``SHAPES`` is walked page by page through the Reader's
  own worker path, and every page's reply frame and the unpaged array's are compared byte for byte: the Programs
  refresh's union of every program the pane selects (367), 50 of them plus one id (summary and full rows), ids named
  twice, absent or malformed with ``live``, and a role narrowing at seven rows a page. Each walk builds its plan once.
- **Mid-walk semantics** (ruled in 107). On line A's random store (``test_claude_catalog_v1.build``) with every
  record in one of three programs, a union of two is walked four rows a page while, after the first page, one record
  joins a selected program beyond the cursor, one selected record not yet reached leaves, and one is rewritten in
  place. Every continuously present selected record is returned exactly once and the one that left is not returned.
  The one that joined is not returned, as in a window, where the keyset walk it replaced did return it. A plan that
  expired, or that was evicted from the cache, is rebuilt from the cursor alone on every later page and still returns
  each continuously present record exactly once.

No test reads ``cards``: every answer comes through ``Host.dispatch`` or the Reader's worker path.
"""
import collections
import heapq
import json
import os
import random
import time
import types
import uuid
from pathlib import Path

import pytest

import test_claude_catalog_cost as catalog_cost
import test_claude_catalog_v1 as v1_tests
from claude_headless import reader
from claude_headless.catalog import rules, v1
from claude_headless.store import Store

NOW = 1_800_000_000.0
SCOPE = 'union-test'
CONTEXT = {'now': NOW, 'settled_now': NOW, 'cursor_scope': SCOPE}
WEEK_DAYS, IDLE_DAYS = 7, 90   # oc_history_settings defaults: the pane's view_window_days and idle_unsealed_days
CANDIDATES = v1.candidates     # today's candidates, for every selection the keyset walk does not answer itself


# ----------------------------------------------------------------------------- the keyset walk, as it stood

def _merged(streams):
    """One sid-ordered stream from several, each card once (``catalog.v1._merged`` at 3817ded8, verbatim)."""
    last = None
    for entry in heapq.merge(*streams, key=lambda entry: entry['sid']):
        if entry['sid'] != last:
            last = entry['sid']
            yield entry


def keyset_candidates(context, selection, after, upper, plan_key=None):
    """``catalog.v1.candidates`` at 3817ded8 for every selectors selection, verbatim: one stream per key (the named
    ids, each program, the kept rows), reopened from the cursor on every page and merged. Every other selection goes
    to today's ``candidates``, which line A2 left as it was."""
    if upper is None or not selection.selectors:
        return CANDIDATES(context, selection, after, upper, plan_key)
    db = context.db
    streams = []
    if selection.wanted is not None:
        streams.append(v1._listed(db, sorted(w[3:] for w in selection.wanted if w.startswith('cc-')), after, upper))
    for program in sorted(selection.programs or ()):
        streams.append(v1._keyset(db, 'cards_by_program', 'program=? AND', (program,), after, upper))
    if selection.live:
        streams.append(v1._keyset(db, 'cards_kept', 'kept=1 AND', (), after, upper))
    return (entry for entry in _merged(streams) if selection.admits(entry))


@pytest.fixture
def builds(monkeypatch):
    """How many times a union's plan is built (``v1.union_ids`` called), counted in ``builds[0]``."""
    count, real = [0], v1.union_ids

    def counted(*args):
        count[0] += 1
        return real(*args)
    monkeypatch.setattr(v1, 'union_ids', counted)
    return count


# ---------------------------------- line D's Programs-week store (test_four_tab_proof.py, origin/host-architecture-d)

ROW_BYTES = 8192  # a summary row's size on the wire, today's measured shape


def _core(n):
    digits, value = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ', n
    text = ''
    for _ in range(5):
        value, rest = divmod(value, 36)
        text = digits[rest] + text
    return 'P' + text


def synthetic_records(kept, windowed, *, now=None, seed=20261128, managers=360, live=25):
    """Line D's generator, verbatim: programs of about a dozen sessions (a Conductor, workers, helpers with parents),
    Managers numbered Manager-Session-N, a few live sessions, the rest ended and proved gone. ``windowed`` of them
    were active within the last 6.5 days; a band of 1,000 is 8 to 85 days old, the rest 95 days to 3 years. Every
    summary row is about ROW_BYTES on the wire; the padding is one shared string."""
    rng, now = random.Random(seed), time.time() if now is None else now
    pad = 'x' * 64
    records = []
    windowed = min(windowed, kept)
    band = min(1000, kept - windowed)
    recent_managers = min(12, managers, max(1, windowed // 12))
    numbers = {7 + k * max(1, windowed // recent_managers): managers - k for k in range(recent_managers)}
    older = max(0, kept - windowed - 5)
    step = max(1, older // max(1, managers - recent_managers))
    numbers.update({windowed + 5 + k * step: managers - recent_managers - k
                    for k in range(min(managers - recent_managers, older // step if older else 0))})
    for i in range(kept):
        native = str(uuid.UUID(int=(seed << 64) + i * 2654435761 % (1 << 64), version=4))
        recent = i < windowed
        is_live = i < live
        stamp = (now - rng.uniform(5, 300) if is_live else now - rng.uniform(120, 6.5 * 86400) if recent else
                 now - rng.uniform(8, 85) * 86400 if i < windowed + band else now - rng.uniform(95, 3 * 365) * 86400)
        manager_number = numbers.get(i)
        program = (i // 12) if manager_number is None else None
        role = ('Manager' if manager_number is not None else
                'Conductor' if i % 12 == 1 else 'helper' if i % 12 in (5, 9) else 'quick' if i % 12 == 3 else 'worker')
        core = _core(program) if program is not None else None
        labels = {'title': (f'Manager-Session-{manager_number}' if manager_number else
                            f'⚖️ Conductor · program {core}' if role == 'Conductor' else f'⚡ {role} · job {i}'),
                  'kind': role.lower()}
        if core:
            labels['program_core'] = core
        if manager_number:
            labels['manager_session'] = str(manager_number)
        record = {'execution_id': 'cc-' + native, 'native_uuid': native, 'role': role, 'generation': 1 + i % 3,
                  'state': ('running' if i % 2 else 'ready') if is_live else 'exited',
                  'owner': 'host' if is_live else 'gone', 'exit_code': None if is_live else 0,
                  'initialized': True, 'cwd': '/home/synthetic/project', 'model': 'claude-opus-5-5', 'effort': 'max',
                  'first_launched_at': stamp - 3600, 'last_input_at': stamp - 60, 'last_activity_at': stamp,
                  'context_generation_started_at': stamp - 1800, 'labels': labels,
                  'program': f'[ap:{core}]' if core else None, 'socket': f'[ap:S{_core(i)[1:]}]',
                  'parent': ('cc-' + records[-1]['native_uuid']) if role == 'helper' and records else None,
                  'account': {'label': 'max-1', 'epoch': 3, 'identity': 'synthetic-account'},
                  'native_session_state': 'running' if is_live and i % 2 else 'idle', 'primary_turn_open': False,
                  'pending_message_uuids': [], 'launch': {'argv': ['claude', '--print']}, 'padding': pad}
        records.append(record)
    size = len(json.dumps(summary_row(records[0]), ensure_ascii=False, separators=(',', ':')).encode())
    pad = 'x' * max(0, ROW_BYTES - size + 64)
    for record in records:
        record['padding'] = pad
    return records


def summary_row(record):
    return {**{k: v for k, v in record.items() if k not in rules.LIST_SUMMARY_OMITS}, 'summary': True}


def build_programs_week(root, kept=5400, windowed=3400, live=25):
    """Line D's ``build_store`` (batches of 5,000 through this tree's ``Store``; ``live=0`` there, its rig adopts no
    process), then the Catalog's own first build (line A's ``prepare_cards``). Answers the records."""
    records = synthetic_records(kept, windowed, now=NOW, live=live)
    store = Store(Path(root))
    for start in range(0, len(records), 5000):
        with store.batch():
            for record in records[start:start + 5000]:
                store.put('sessions', record['native_uuid'], record)
    catalog_cost.prepare_cards(store, NOW)
    store.db.close()
    return records


def answer(reads, params, context=CONTEXT):
    """One ``list`` answer through the Reader's worker path (``_Reads.answer``: its read-only connection, the core's
    dispatch and the Catalog's ``list_v1``), as an envelope."""
    envelope = reads.answer({'method': 'list', 'params': dict(params)}, dict(context))
    assert envelope['ok'], envelope
    return envelope


def frames(reads, params, context=CONTEXT):
    """Every page of one paged selection as the Reader replies (each page's frame, its wire bytes), from a fresh plan,
    as ``client.list_all`` asks for it."""
    v1._plans.clear()
    out, cursor = [], None
    while True:
        envelope = answer(reads, {**params, 'paged': True, 'cursor': cursor}, context)
        out.append(reader.reply_bytes(envelope))
        if not envelope['result']['has_more']:
            return out
        cursor = envelope['result']['cursor']


def walk_rows(reads, params, context=CONTEXT):
    """Every row of one paged selection."""
    v1._plans.clear()
    rows, cursor = [], None
    while True:
        result = answer(reads, {**params, 'paged': True, 'cursor': cursor}, context)['result']
        rows += result['records']
        if not result['has_more']:
            return rows
        cursor = result['cursor']


def programs_week(reads, now=NOW, context=CONTEXT):
    """The program cores the pane's Programs list asks for in view week (``universe.universe``, as the RECON
    [ap:7TN4TZ] reproduced it, no pins, no live rows, an empty seal ledger): the program of every non-Manager row active
    in the week window, plus every program ``program_activity`` saw in the 90-day idle scan; and the window's rows."""
    cutoff = (now - WEEK_DAYS * 86400) * 1000
    window = walk_rows(reads, {'summary': True, 'window_days': WEEK_DAYS}, context)
    activity = reads.answer({'method': 'program_activity', 'params': {'since': int((now - IDLE_DAYS * 86400) * 1000)}},
                            dict(context))['result']
    cores = {rules.program_of(row) for row in window if row.get('role') != 'Manager' and rules.program_of(row)
             and (rules.recency(row) or 0) * 1000 >= cutoff}
    idle = {program['core'] for program in activity['programs']
            if program['last_at'] >= activity['as_of'] - IDLE_DAYS * 86_400_000}
    return sorted(cores | idle), window


SHAPES = {
    "line D's Programs week: every program the pane selects, summary": lambda cores, ids: {
        'summary': True, 'programs': cores},
    '50 programs plus one id, summary': lambda cores, ids: {
        'summary': True, 'programs': cores[:50], 'execution_ids': ids[:1]},
    '50 programs plus one id, full rows': lambda cores, ids: {'programs': cores[:50], 'execution_ids': ids[:1]},
    '50 programs, ids named twice, absent or malformed, and live, summary': lambda cores, ids: {
        'summary': True, 'programs': cores[:50], 'execution_ids': ids, 'live': True},
    'every program the pane selects, helpers only, seven a page': lambda cores, ids: {
        'summary': True, 'programs': cores, 'role': 'helper', 'limit': 7},
}
"""The unions compared: ``ids`` is the store's newest id, a member of the first selected program (named twice), an
absent id, a malformed one and a non-string."""


@pytest.fixture(scope='module')
def week(tmp_path_factory):
    root = tmp_path_factory.mktemp('union-programs-week')
    records = build_programs_week(root)
    reads = reader._Reads(root, {'cursor_scope': SCOPE})
    try:
        cores, _ = programs_week(reads)
        member = next(record for record in records if rules.program_of(record) == cores[0])
        ids = ['cc-' + max(record['native_uuid'] for record in records), member['execution_id'],
               'cc-' + str(uuid.UUID(int=1, version=4)), 'nope', 7]
        yield reads, cores, ids
    finally:
        reads.db.close()


@pytest.mark.parametrize('shape', list(SHAPES))
def test_every_page_frame_and_the_unpaged_array_equal_the_keyset_walk(week, shape, builds, monkeypatch):
    reads, cores, ids = week
    assert len(cores) == 367  # the pane's Programs-week selection on this store (the RECON's count)
    params = SHAPES[shape](cores, ids)
    new = frames(reads, params)
    assert builds[0] == 1  # the union's plan is built on the first page; every later page is a slice of it
    whole = reader.reply_bytes(answer(reads, params))
    assert whole != reader.reply_bytes(reader.OVERSIZE)
    with monkeypatch.context() as patched:
        patched.setattr(v1, 'candidates', keyset_candidates)
        old = frames(reads, params)
        old_whole = reader.reply_bytes(answer(reads, params))
    assert builds[0] == 2  # the oracle walked its keysets and built no plan (only the new unpaged answer did)
    assert len(new) > 1 and len(new) == len(old), (shape, len(new), len(old))
    assert new == old, shape          # every page's reply frame: rows, cursor and has_more, byte for byte
    assert whole == old_whole, shape  # the unpaged array, in table order


# ----------------------------------------------------------------------------------------- mid-walk semantics

UNION = {'programs': ['AAAAAA', 'BBBBBB'], 'summary': True}
PAGE = 4


def by_program(records, rng):
    """Every record in one of three programs by its place, with no launch label, so each one's program is known."""
    for index, value in enumerate(records):
        value['program'] = f'[ap:{v1_tests.PROGRAMS[index % 3]}]'
        value['labels'].pop('program_core', None)


def mid_walk(host, records, between=None):
    """Walk UNION PAGE rows a page through ``Host.dispatch``. After the first page one record joins a selected program
    beyond the cursor (inside the fence), one selected record not yet reached leaves the selection, and one is
    rewritten in place, still selected; ``between()`` runs before every later page. Answers the ids returned in order,
    the page count, the three records' ids, and the selection (the unpaged answer) at the first page and at the end."""
    def selected():
        return {row['execution_id'] for row in v1_tests.ask(host, 'list', dict(UNION))}
    start = selected()
    page = v1_tests.ask(host, 'list', {**UNION, 'paged': True, 'limit': PAGE})
    returned, pages = [row['execution_id'] for row in page['records']], 1
    after, upper = page['records'][-1]['execution_id'][3:], max(record['native_uuid'] for record in records)
    later = sorted((record for record in records if after < record['native_uuid'] < upper),
                   key=lambda record: record['native_uuid'])
    joiner = next(record for record in later if record['program'] == '[ap:CCCCCC]')
    leaver = next(record for record in later if record['program'] == '[ap:AAAAAA]')
    rewritten = next(record for record in later if record['program'] == '[ap:BBBBBB]')
    host.store.put('sessions', joiner['native_uuid'], dict(joiner, program='[ap:AAAAAA]'))
    host.store.put('sessions', leaver['native_uuid'], dict(leaver, program='[ap:CCCCCC]'))
    host.store.put('sessions', rewritten['native_uuid'], dict(rewritten, close_reason='rewritten mid-walk'))
    while page['has_more']:
        if between is not None:
            between()
        page = v1_tests.ask(host, 'list', {**UNION, 'paged': True, 'limit': PAGE, 'cursor': page['cursor']})
        returned += [row['execution_id'] for row in page['records']]
        pages += 1
    return types.SimpleNamespace(returned=returned, pages=pages, joiner=joiner['execution_id'],
                                 leaver=leaver['execution_id'], rewritten=rewritten['execution_id'],
                                 start=start, end=selected())


def exactly_once(walk):
    """§8's cursor guarantee on one walk: each continuously present selected record returned exactly once, nothing
    twice, nothing outside the selection, and the record that left before its page never returned. Answers the
    counts."""
    counts = collections.Counter(walk.returned)
    continuous = walk.start & walk.end
    assert walk.rewritten in continuous and walk.leaver not in walk.end and walk.joiner not in walk.start
    assert len(continuous) > 3 * PAGE
    assert {sid: counts[sid] for sid in continuous if counts[sid] != 1} == {}
    assert max(counts.values()) == 1
    assert set(counts) <= walk.start | walk.end
    assert walk.leaver not in counts
    return counts


@pytest.mark.parametrize('plan', ['cached', 'expired', 'evicted'])
def test_a_union_walk_returns_each_continuously_present_record_exactly_once(tmp_path, monkeypatch, builds, plan):
    """The plan fixed at the first page (``cached``): the record that joined mid-walk is not returned, as in a window.
    A plan past its 120 s (``expired``) or dropped from the cache (``evicted``) is rebuilt from the cursor alone at
    every later page, and each continuously present record still comes back exactly once (a record that joined beyond
    the cursor may then be returned, as a window's rebuilt plan returns it)."""
    host, _, records = v1_tests.build(tmp_path, 41, n=80, enrich=by_program)
    try:
        if plan == 'expired':
            monkeypatch.setattr(v1, 'PLAN_SECONDS', -1.0)  # every cached plan is past its time at the next page
        walk = mid_walk(host, records, between=v1._plans.clear if plan == 'evicted' else None)
        counts = exactly_once(walk)
        assert walk.pages > 3
        # Two unpaged answers (the selection at the start and at the end) build their own plan each; the walk builds
        # one on its first page, then either slices it or rebuilds it at every later page.
        assert builds[0] == 2 + (1 if plan == 'cached' else walk.pages), (plan, builds[0], walk.pages)
        if plan == 'cached':
            assert walk.joiner not in counts
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_the_keyset_walk_it_replaced_returned_a_record_that_joined_mid_walk(tmp_path, monkeypatch, builds):
    """The ruled difference (107), seen by the same walk: each page reopened every key from the cursor, so a record
    that joined a selected program beyond the cursor was returned. Its other guarantees were the same."""
    host, _, records = v1_tests.build(tmp_path, 41, n=80, enrich=by_program)
    try:
        monkeypatch.setattr(v1, 'candidates', keyset_candidates)
        walk = mid_walk(host, records)
        counts = exactly_once(walk)
        assert counts[walk.joiner] == 1 and builds[0] == 0
    finally:
        host.store.db.close()
        os.close(host.host_lock)
