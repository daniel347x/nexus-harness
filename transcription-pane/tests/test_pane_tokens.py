"""📊 Tokens (pane_tokens.py) and its route (POST /api/tokens): a synthetic ledger only, never the live usage.sqlite.

The ledger is built in tmp_path with usage_db_store.connect and labelled with usage_db_lines.label_lines, as the builds
do; HOME and the XDG folders point at tmp_path too. The pane itself opens it read-only.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import hashlib
import http.client
import json
import math
import os
import pathlib
import sqlite3
import sys
import threading
from contextlib import closing
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / 'scripts'))
import oc_view_usage  # noqa: E402
import pane_tokens  # noqa: E402
import server  # noqa: E402
import usage_db_lines  # noqa: E402
import usage_db_quota  # noqa: E402
import usage_db_sources  # noqa: E402
from usage_db_store import connect, update_session_bounds  # noqa: E402

T0, H = 1_800_000_000.0, 3600.0          # 2027-01-15T08:00:00Z, on every bucket's grid
FULL, QUICK = '[ap:FULLAA]', '[ap:QUICKA]'
MANAGER, FORK, JOB, BOOM = 'manager:cc-mgr', 'job:manager:cc-mgr:cc-fork1', 'job:manager-label:255:[ap:JOBAAA]', 'job:manager-label:255:[ap:BOOMAA]'
A, B, C, ALL = (T0, T0 + H), (T0 + H, T0 + 2 * H), (T0 + 2 * H, T0 + 3 * H), (T0, T0 + 3 * H)
N_ALL = 23                                # the round trips in ALL; four more came before it

# (id, root, program kind, seat role, stamp row, parent, title, metadata)
SESSIONS = [
    ('cond', FULL, 'program', 'Conductor', 'CONDUCTOR', None, f'{FULL}-001 · PROGRAM · the full fixture', {'quick_program': False}),
    ('impl21', FULL, 'program', 'implementer', 'IMPL.primary', 'cond', '▸ ⚡ quick worker · [ap:X2S49S] · IMPLEMENTER · U21 · Leg 1', {}),
    ('help21', FULL, 'program', 'helper', 'HELPER.Implementer', 'impl21', '▸ ⚡ quick helper · [ap:RAZEIA] · helper · U99 rig', {}),
    ('rem', FULL, 'program', 'implementer', None, 'cond', '▸ ⚡ quick worker · [ap:L3FQHB] · REMEDIATION · IMPLEMENTER · implementer · U21 Chain 1 r1', {}),
    ('impl24', FULL, 'program', 'implementer', 'IMPL.primary', 'cond', '▸ ⚡ quick worker · [ap:92MMKI] · IMPLEMENTER · U24 · stage 0', {}),
    ('ta', FULL, 'program', 'test analyst', 'ANALYST.test_analyst', 'cond', '▸ ⚡ quick worker · [ap:02TBTY] · TEST ANALYST · U21 A/B/repair + U24 stage 0', {}),
    ('recon', FULL, 'program', 'RECON', 'RECON_FALLBACK', 'cond', '▸ ⚡ quick worker · [ap:77X4AZ] · RECON · recon · a measured profile', {}),
    ('odd', FULL, 'program', 'quick worker', None, 'cond', 'Quick worker · socket XKICP0', {}),
    ('qcond', QUICK, 'program', 'Conductor', 'CONDUCTOR', None, f'{QUICK}-001 · PROGRAM · the quick fixture', {'quick_program': True, 'launched_by': 'cc-fork1'}),
    ('qw', QUICK, 'program', 'quick worker', 'RESEARCH.design', 'qcond', '▸ ⚡ quick worker · [ap:QW1AAA] · QUICK · design · Leg 2', {}),
    ('mgr', MANAGER, 'manager', 'Manager', 'MANAGER', None, 'Manager-Session-255', {}),
    ('cc-fork1', FORK, 'job', 'fork / forklift', 'FORKLIFT.seed_launch', None, 'Manager-Session-255 ▸ 🚜 forklift · the quick fixture', {}),
    ('job', JOB, 'job', 'quick worker', None, None, '▸ ⚡ quick worker · a small job', {}),
    ('boom', BOOM, 'job', 'quick worker', None, None, '▸ ⚡ quick worker · Boom answer · what is running', {}),
    ('tap', None, None, 'unknown', None, None, 'probe', {}),
]
CLAUDE = dict(provider='anthropic', model='claude-opus-5-5', level='max', account='personal', reasoning=None)
GPT = dict(provider='openai', model='gpt-6.2-sol', level='xhigh', account='work', reasoning=500)
GLM = dict(provider='zai-coding-plan', model='glm-5.3', level='high', account='main', reasoning=40, usd=None, credits=3.5)
GO = dict(provider='opencode-go', model='deepseek-v4.1-flash', level=None, account='go', reasoning=20)
# (id, session, timestamp, seconds from the start to the timestamp (None = no start recorded), the family's columns)
CALLS = [
    ('c1', 'cond', T0 - 6 * H + 10, 8, CLAUDE), ('c2', 'cond', T0 + 600, 8, CLAUDE),
    ('c3', 'cond', T0 + H + 5, 35, CLAUDE),                       # starts 30 s before B, answered inside it
    ('c4', 'cond', T0 + 2 * H + 100, 8, CLAUDE), ('c5', 'cond', T0 + 2 * H + 1500, 1000, CLAUDE),   # a 1,002 s round trip
    ('i1', 'impl21', T0 - 5 * H, 12, CLAUDE), ('i2', 'impl21', T0 + 1200, 12, CLAUDE), ('i3', 'impl21', T0 + 2 * H + 700, 12, CLAUDE),
    ('h1', 'help21', T0 + 1300, 0, GLM), ('r1', 'rem', T0 + H + 900, 20, CLAUDE),
    ('j1', 'impl24', T0 - 4 * H, 0, GPT), ('j2', 'impl24', T0 + 2000, 0, GPT), ('j3', 'impl24', T0 + H + 1800, 0, GPT),
    ('a1', 'ta', T0 + H + 2400, 0, GPT),
    ('n1', 'recon', T0 + 3000, 0, GO), ('n2', 'recon', T0 + 2 * H + 3000, 0, GO),
    ('o1', 'odd', T0 + H + 3300, 0, dict(provider='openrouter', model='google/gemini-4-carbon', level=None, account=None,
                                         reasoning=None, usd=None, known=0)),
    ('q1', 'qcond', T0 - H, 5, {**CLAUDE, 'model': 'claude-haiku-5-5', 'level': 'high'}),
    ('q2', 'qcond', T0 + 2 * H + 200, 5, {**CLAUDE, 'model': 'claude-haiku-5-5', 'level': 'high'}),
    ('w1', 'qw', T0 + 2 * H + 900, None, GO),                      # no start recorded: filed at its recorded time
    ('m1', 'mgr', T0 + 100, 6, {**CLAUDE, 'model': 'claude-fable-5-2'}), ('m2', 'mgr', T0 + 2 * H + 3500, 6, {**CLAUDE, 'model': 'claude-fable-5-2'}),
    ('f1', 'cc-fork1', T0 + 50, 4, CLAUDE), ('b1', 'job', T0 + H + 100, 0, GPT), ('x1', 'boom', T0 + H + 200, 4, CLAUDE),
    ('t1', 'tap', T0 + 2 * H + 50, 0, GPT), ('g1', 'ghost', T0 + 10, 3, CLAUDE),                  # no session row at all
]


def tokens_of(index):
    """Deterministic, distinct token counts for the call at `index` (fresh, cache read, cache write, output)."""
    return 100 + index, 100_000 + 1000 * index, 2000 + 10 * index, 300 + index


def build_ledger(path):
    db = connect(path)
    for root, name, kind in ((FULL, 'The full fixture', 'program'), (QUICK, 'The quick fixture', 'program'),
                             (MANAGER, 'Manager cc-mgr · conversation', 'manager'), (FORK, 'Quick job · forklift', 'job'),
                             (JOB, 'Quick job · a small job', 'job'), (BOOM, 'Quick job · boom', 'job')):
        db.execute('INSERT INTO programs(id, name, kind) VALUES (?,?,?)', (root, name, kind))
    for sid, root, _kind, role, row, parent, title, meta in SESSIONS:
        db.execute('INSERT INTO sessions(id, backend, program_root, conductor_number, seat_role, stamp_row, parent_session, '
                   'title, metadata, model) VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (sid, 'proxy' if sid == 'tap' else 'claude', root, 1 if role == 'Conductor' else None, role, row, parent,
                    title, json.dumps(meta), 'claude-opus-5-5'))
    for index, (cid, sid, at, lead, cols) in enumerate(CALLS):
        fresh, read, write, output = tokens_of(index)
        known = cols.get('known', 1)
        start = None if lead is None else at - lead
        db.execute(
            'INSERT INTO calls(id, session_id, timestamp, provider, model, thinking_level, billing_account, input_uncached, '
            'cache_read, cache_write, output, reasoning, context_tokens, tool_count, usage_known, api_proxy_usd, glm_credits, '
            'phase, segment_id, model_start, model_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (cid, sid, at, cols['provider'], cols['model'], cols['level'], cols['account'],
             fresh if known else None, read if known else None, write if known else None, output if known else None,
             cols['reasoning'], (fresh + read + write) if known else None, 2, known,
             cols.get('usd', 0.5 + index / 100), cols.get('credits'), 'active' if sid == 'cond' else None,
             f'{sid}#{0 if index % 2 else 1}', start, None if start is None else at + 2))
    update_session_bounds(db)
    usage_db_lines.label_lines(db)
    db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (1, ?, ?, ?, ?)',
               (T0 + 3 * H, T0 + 3 * H + 30, T0 - 8 * H, T0 + 3 * H))
    db.commit()
    db.close()
    return path


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    path = build_ledger(tmp_path / 'usage.sqlite')
    monkeypatch.setenv('OC_USAGE_DB', str(path))
    return path


def ask(path, window=ALL, **body):
    return pane_tokens.read({'schemaVersion': 1, 'from': window[0], 'to': window[1], **body}, path)


def members(window, pick=lambda sid: True):
    return [(i, c) for i, c in enumerate(CALLS) if window[0] <= c[2] < window[1] and pick(c[1])]


def expected_tokens(calls, cache=True):
    total = 0
    for index, (_cid, _sid, _at, _lead, cols) in calls:
        if cols.get('known', 1):
            fresh, read, write, output = tokens_of(index)
            total += fresh + write + output + (read if cache else 0) + (cols['reasoning'] or 0)
    return total


def cli(path, window, program=None):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
        conn.execute('BEGIN')
        return oc_view_usage.build_usage(conn, window[0], window[1], program)


def close_to(a, b):
    return (a is None and b is None) or (a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9))


def same_cost(mine, theirs):
    assert set(mine) == set(theirs)
    for key, value in theirs.items():
        assert (close_to(mine[key], value) if isinstance(value, float) or value is None else mine[key] == value), key


RATES = {'claude': {'basis': 'api_proxy_usd', 'points_per_unit': 0.05}, 'glm': {'basis': 'glm_credits', 'points_per_unit': 0.001}}


# ------------------------------------------------------------------------------------------------ the numbers

@pytest.mark.parametrize('window', [A, B, C, ALL, (T0 - 7 * H, T0 + 3 * H)])
def test_totals_and_every_row_equal_oc_view_usage_on_the_same_window(ledger, monkeypatch, window):
    # The independent CLI oracle now fails closed rather than substituting a
    # memory store. Give that oracle its own empty, admitted engine fixture.
    from engine.store import Store
    from engine.meta import index
    from engine.prog import ProgRecords
    with Store.open() as store:
        index.ensure(store)
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated()
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, families: {f: r for f, r in RATES.items() if f in families})
    report, answer = cli(ledger, window), ask(ledger, window)
    same_cost(answer['windowTotals']['cost']['total'], report['window_total']['total'])
    assert set(answer['windowTotals']['cost']['families']) == set(report['window_total']['families'])
    for family, cost in report['window_total']['families'].items():
        same_cost(answer['windowTotals']['cost']['families'][family], cost)
    rows = {row['key']: row for row in answer['rows']}
    assert len(rows) == len(report['rows'])
    for theirs in report['rows']:
        mine = rows[theirs['program'] or 'lane:' + theirs['lane']]
        assert mine['label'] == theirs['title'] and mine['trips'] == theirs['total']['calls']
        same_cost(mine['cost']['total'], theirs['total'])
        for family, cost in theirs['families'].items():
            same_cost(mine['cost']['families'][family], cost)
    assert answer['totals']['trips'] == report['window_total']['total']['calls'] == len(members(window))
    assert answer['totals']['tokens'] == expected_tokens(members(window))
    assert answer['totals']['tokensNoCache'] == expected_tokens(members(window), cache=False)


def test_a_forklifts_sessions_count_in_the_program_it_launched_and_outside_traffic_has_a_lane(ledger):
    rows = {row['key']: row for row in ask(ledger, A)['rows']}
    assert rows[QUICK]['trips'] == 1 and rows[QUICK]['label'] == 'The quick fixture'       # f1, the forklift's own call
    assert rows['lane:managers']['trips'] == 1 and rows['lane:unattributed']['trips'] == 1  # m1; g1 has no session row
    rows = {row['key']: row for row in ask(ledger, B)['rows']}
    assert rows['lane:unattributed']['label'] == 'Unattributed' and rows['lane:unattributed']['trips'] == 2   # the plain job and the boom job: no birth-stamped owner, no typed standing row


@pytest.mark.parametrize('bucket', ['auto', 30, 300, 3600])
def test_adjacent_windows_add_up_exactly_and_buckets_sum_to_the_totals(ledger, bucket):
    parts = [ask(ledger, window, bucket=bucket) for window in (A, B, C)]
    whole = ask(ledger, ALL, bucket=bucket)
    for name in ('trips', 'toolCalls', 'tokens', 'tokensNoCache', 'fresh', 'cacheRead', 'cacheWrite', 'output', 'reasoning',
                 'reasoningInOutput', 'unpriced', 'usageUnknown', 'filedByRecordedTime', 'longTrips'):
        assert sum(part['totals'][name] for part in parts) == whole['totals'][name], name
    assert math.isclose(sum(part['totals']['usd'] for part in parts), whole['totals']['usd'])
    assert sum(part['totals']['credits'] or 0 for part in parts) == whole['totals']['credits'] == 3.5
    for answer in parts + [whole]:
        for name, total in (('trips', 'trips'), ('fresh', 'fresh'), ('cacheRead', 'cacheRead'), ('output', 'output')):
            assert sum(sum(series['values'][name]) for series in answer['series']) == answer['totals'][total]
        assert all(len(series['values']['trips']) == answer['bucket']['count'] for series in answer['series'])


def test_a_round_trip_is_filed_whole_in_the_bucket_of_its_start_clamped_to_the_window(ledger):
    answer = ask(ledger, B, bucket=300, groupBy=['session'])
    cond = next(series for series in answer['series'] if series['key'] == 'cond')
    assert cond['values']['trips'][0] == 1 and sum(cond['values']['trips']) == 1     # c3 began before B: its first bucket
    assert answer['totals']['filedAtEdge'] == 1
    whole = ask(ledger, ALL, bucket=300, groupBy=['session'])
    cond = next(series for series in whole['series'] if series['key'] == 'cond')
    assert [i for i, n in enumerate(cond['values']['trips']) if n] == [1, 11, 24, 25]   # c2 · c3 at its start · c4 · c5 at its start
    assert whole['totals']['filedAtEdge'] == 0 and whole['totals']['filedByRecordedTime'] == 1   # w1 has no start
    assert whole['totals']['longTrips'] == 1 and whole['flags'] == [[25, 1]]            # ⚑ c5, at its start, never smeared
    assert whole['bucket'] == {'seconds': 300, 'count': 36, 't0': T0, 'auto': False, 'adjusted': False, 'asked': 300}
    first = whole['peakSessions'][whole['peaks'][11][0][0]]
    assert first['id'] == 'cond' and first['kind'] == 'conductor'                       # the bucket's top contributor


def test_claudes_reasoning_is_in_its_output_and_unknown_usage_and_unpriced_trips_are_counted(ledger):
    families = {row['key']: row for row in ask(ledger, ALL, groupBy=['family'])['rows']}
    claude = families['claude']
    assert claude['reasoning'] == 0 and claude['reasoningInOutput'] == claude['trips'] == 13
    assert families['chatgpt']['reasoning'] == 500 * families['chatgpt']['trips'] and families['chatgpt']['reasoningInOutput'] == 0
    assert families['openrouter']['unpriced'] == 1 and families['openrouter']['usageUnknown'] == 1
    assert families['openrouter']['tokens'] == 0 and families['openrouter']['usd'] is None
    assert families['glm']['credits'] == 3.5 and families['glm']['usd'] is None


def test_points_never_mix_dollar_only_families(ledger, monkeypatch):
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, families: {f: r for f, r in RATES.items() if f in families})
    answer = ask(ledger, ALL, groupBy=['family'], measure='points:claude')
    rows = {row['key']: row for row in answer['rows']}
    claude_usd = math.fsum(0.5 + i / 100 for i, c in members(ALL) if c[4]['provider'] == 'anthropic')
    assert math.isclose(rows['claude']['cost']['total']['points'], claude_usd * 0.05)
    assert rows['claude']['cost']['total']['usd_without_points'] is None
    assert math.isclose(rows['glm']['cost']['total']['points'], 3.5 * 0.001) and rows['glm']['cost']['total']['credits_without_points'] is None
    for family in ('chatgpt', 'go'):                              # no rate: dollars, never points
        cost = rows[family]['cost']['total']
        assert cost['points'] is None and math.isclose(cost['usd_without_points'], rows[family]['usd'])
    total = answer['totals']['cost']['total']
    assert math.isclose(total['points'], claude_usd * 0.05 + 3.5 * 0.001)
    assert math.isclose(total['usd_without_points'], rows['chatgpt']['usd'] + rows['go']['usd'])
    points = {series['key']: sum(series['values']['points']) for series in answer['series']}
    assert math.isclose(points['claude'], claude_usd * 0.05, rel_tol=1e-5) and points['chatgpt'] == 0 and points['go'] == 0
    assert 'points' not in ask(ledger, ALL, groupBy=['family'])['series'][0]['values']


# ------------------------------------------------------------------------------------------------ selection and dimensions

def test_programs_quick_full_and_named_select_and_filters_narrow(ledger):
    full, quick = ask(ledger, ALL, programs='full'), ask(ledger, ALL, programs='quick')
    assert full['totals']['trips'] == len(members(ALL, lambda sid: sid in ('cond', 'impl21', 'help21', 'rem', 'impl24', 'ta', 'recon', 'odd')))
    assert quick['totals']['trips'] == len(members(ALL, lambda sid: sid in ('qcond', 'qw', 'cc-fork1')))
    assert [row['key'] for row in quick['rows']] == [QUICK]
    assert full['windowTotals']['trips'] == len(members(ALL)) and full['windowTotals']['outsideSelection'] == len(members(ALL)) - full['totals']['trips']
    named = ask(ledger, ALL, programs=[FULL, 'lane:managers'], groupBy=['kind'])
    assert {row['key']: row['trips'] for row in named['rows']} == {
        'conductor': 4, 'implementation': 6, 'sidecar': 3, 'manager': 2, 'unknown': 1}
    assert next(row for row in named['rows'] if row['key'] == 'unknown')['tag'] == 'missing'
    audit = ask(ledger, ALL, programs=[FULL], filters={'kind': ['implementation'], 'family': ['chatgpt']}, groupBy=['model'])
    assert [(row['key'], row['trips']) for row in audit['rows']] == [('gpt-6.2-sol', 2)]
    picker = {row['key']: row for row in ask(ledger, C, programs=[FULL])['programs']}
    assert picker[FULL]['shape'] == 'full' and picker[QUICK]['shape'] == 'quick' and picker['lane:managers']['lane']
    assert picker[FULL]['life']['trips'] == 17 and picker[FULL]['trips'] == 4 and picker[FULL]['life']['first'] == T0 - 6 * H + 10


def add_lane_session(path, sid, root, owner, at=T0 + 800):
    """One session and one known round trip, then the labels a build would write: a birth-stamped accounting_owner."""
    with closing(connect(path)) as db:
        db.execute('INSERT INTO sessions(id, backend, program_root, seat_role, title, metadata) VALUES (?,?,?,?,?,?)',
                   (sid, 'claude', root, 'desk', 'Desk-007 · wake', json.dumps({'accounting_owner': owner})))
        db.execute('INSERT INTO calls(id, session_id, timestamp, provider, model, input_uncached, cache_read, cache_write, '
                   'output, usage_known, model_start, model_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                   (sid + '-1', sid, at, 'anthropic', 'claude-opus-5-5', 10, 20, 30, 40, 1, at - 2, at))
        update_session_bounds(db)
        usage_db_lines.label_lines(db)
        db.commit()


def test_a_birth_stamped_accounting_owner_files_its_session_under_that_lane(ledger):
    """The directory passes the session's metadata accounting_owner into oc_view_usage._lane: a job-shaped root whose birth
    stamp names a lane (desk, engine, memory, proxy …) renders under that lane, not as unattributed."""
    add_lane_session(ledger, 'desk7', 'job:manager-label:255:[ap:DESKAA]', 'desk')
    answer = ask(ledger, ALL)
    rows = {row['key']: row for row in answer['rows']}
    assert rows['lane:desk']['trips'] == 1 and rows['lane:desk']['label'] == 'Desk'
    assert 'lane:desk' in {program['key'] for program in answer['programs']}
    picker = {program['key']: program for program in answer['programs']}
    assert picker['lane:desk']['lane'] is True and picker['lane:desk']['life']['trips'] == 1
    assert ask(ledger, ALL, programs=['lane:desk'])['totals']['trips'] == 1            # a birth-stamped lane is a planned lane


def test_a_lane_program_takes_the_lane_shape_label(ledger):
    """A program the ledger labels `lane` (a birth-stamped standing or duty owner) is its own shape: label, one line, own row."""
    with closing(connect(ledger)) as db:
        db.execute("INSERT INTO programs(id, name, kind) VALUES ('lane:desk', 'Desk', 'lane')")
        db.commit()
    add_lane_session(ledger, 'desk8', 'lane:desk', 'desk', at=T0 + 900)
    shapes = {row['key']: row for row in ask(ledger, ALL, groupBy=['shape'])['rows']}
    assert shapes['lane']['label'] == 'lanes' and shapes['lane']['trips'] == 1 and shapes['lane']['tag'] == 'value'
    one = ask(ledger, ALL, programs=['lane:desk'])
    assert one['totals']['trips'] == 1 and one['rows'][0]['label'] == 'Desk' and one['rows'][0]['shape'] == 'lane'
    line = {row['key']: row for row in ask(ledger, ALL, groupBy=['line'])['rows']}
    assert line['lane:desk' + pane_tokens.SEP + 'lane:desk']['label'] == 'Desk'           # a lane is one line: itself


def test_lines_keep_program_wide_several_and_unplaced_as_their_own_rows(ledger):
    answer = ask(ledger, ALL, programs=[FULL], groupBy=['line'])
    rows = {row['label'] + ('' if not row['detail'] or row['tag'] == 'value' else ' · ' + row['detail']): row for row in answer['rows']}
    # Rules l1 no longer read unit names out of titles: a session carries the line its start stamped, and none does here.
    assert rows['program-wide · Conductors and pre-pass bases: they serve the whole program']['tag'] == 'whole'
    assert rows['program-wide · Conductors and pre-pass bases: they serve the whole program']['trips'] == 4
    assert rows['unplaced · no line stamped']['tag'] == 'missing' and rows['unplaced · no line stamped']['trips'] == 9
    assert rows['unplaced · helper of unplaced work']['trips'] == 1
    one_line = {row['key']: row for row in ask(ledger, ALL, groupBy=['line'])['rows']}
    assert one_line[QUICK + pane_tokens.SEP + QUICK]['label'] == 'The quick fixture' and one_line[QUICK + pane_tokens.SEP + QUICK]['oneLine']
    assert one_line['~unplaced' + pane_tokens.SEP + 'no program']['trips'] == 1      # the tap
    assert one_line['~unplaced' + pane_tokens.SEP + 'no session row in the ledger']['trips'] == 1
    components = {row['label']: row for row in ask(ledger, ALL, programs=[FULL], groupBy=['component'])['rows']}
    assert components['Chain 1 · r1']['detail'] == 'implementation · unplaced · The full fixture'
    assert components['Leg 1']['trips'] == 3 and components['(unnamed)']['tag'] == 'missing'    # the helper sits in Leg 1


def test_unplaced_unknown_program_wide_and_several_survive_the_top_n_fold(ledger):
    answer = ask(ledger, ALL, programs=[FULL], groupBy=['line'], top=1)
    tags = [series['tag'] for series in answer['series']]
    # No session in this ledger stamped a line, so there is no named line to fold: program-wide and unplaced stay, never folded away.
    assert tags.count('value') == 0 and {'whole', 'missing'} <= set(tags)
    assert answer['seriesFolded'] == 0 and answer['series'][0]['tag'] == 'missing'
    assert sum(sum(series['values']['trips']) for series in answer['series']) == answer['totals']['trips'] == 14
    assert answer['rowsFolded'] == 0 and sum(row['trips'] for row in answer['rows']) == 14
    kinds = ask(ledger, ALL, groupBy=['kind'], top=1)
    assert [s['key'] for s in kinds['series'] if s['tag'] == 'missing'] == ['unknown']
    rows = ask(ledger, ALL, groupBy=['row'], top=1)
    assert next(series for series in rows['series'] if series['key'] == '~none')['label'] == 'no row'


def test_call_dimensions_pivot_and_missing_labels(ledger):
    answer = ask(ledger, ALL, groupBy=['family', 'level'])
    pivot = answer['pivot']
    assert pivot['dimension'] == 'level' and {c['label'] for c in pivot['columns']} == {'max', 'xhigh', 'high', 'level unknown'}
    cells = {(c['row'], c['column']): c['trips'] for c in pivot['cells']}
    assert cells['claude', 'max'] == 12 and cells['claude', 'high'] == 1 and cells['go', '~none'] == 3
    assert sum(cells.values()) == answer['totals']['trips'] and sum(c['trips'] for c in pivot['columns']) == answer['totals']['trips']
    accounts = {row['label']: row['tag'] for row in ask(ledger, ALL, groupBy=['account'])['rows']}
    assert accounts['Claude · personal'] == 'value' and accounts['OpenRouter · account unknown'] == 'missing'
    phases = {row['label']: row['trips'] for row in ask(ledger, ALL, groupBy=['phase'])['rows']}
    assert phases == {'active': 4, 'no phase reading': N_ALL - 4}
    legs = {row['label'] for row in ask(ledger, ALL, groupBy=['leg'])['rows']}
    assert legs == {'leg 1', 'leg 2'}
    hours = {row['label']: row['trips'] for row in ask(ledger, ALL, groupBy=['hour'])['rows']}
    # 08:00Z is 03:00 in New York; c3 started at 03:59:35 and was answered at 04:00:05
    assert hours == {'03:00': len(members(A)) + 1, '04:00': len(members(B)) - 1, '05:00': len(members(C))}
    assert sum(hours.values()) == N_ALL


# ------------------------------------------------------------------------------------------------ whole pieces

def split_checks(answer):
    """The pivot's per-bucket split against the answer's own pivot cells and timeline series; the columns it saw."""
    pivot, split = answer['pivot'], answer['pivot']['split']
    points = split['fields'][-1] == 'points'
    assert pivot['splitNote'] is None and split['fields'] == ['bucket', 'column', 'trips', 'tokens', 'cacheRead', 'usd'] + (['points'] if points else [])
    keys, cells = [c['key'] for c in pivot['columns']], {(c['row'], c['column']): c for c in pivot['cells']}
    assert len(split['more']) == pivot['folded'] and all(set(c) == {'key', 'label', 'detail', 'tag'} for c in split['more'])
    assert not {c['key'] for c in split['more']} & set(keys)          # the columns the pivot table folds away, each named once
    series = {s['key']: s for s in answer['series']}
    assert set(split['series']) <= set(series)
    covered, columns = set(), set()
    for key, entries in split['series'].items():
        assert entries == sorted(entries) and len({(e[0], e[1]) for e in entries}) == len(entries)
        whole, bars = {}, {}
        for bucket, column, trips, tokens, cache_read, usd, *rest in entries:
            assert 0 <= bucket < answer['bucket']['count'] and 0 <= column < len(keys) + len(split['more']) and trips > 0
            columns.add(column)
            sums = whole.setdefault(column, [0, 0, 0, 0.0])
            bar = bars.setdefault(bucket, [0, 0, 0.0, 0.0])
            for target, values in ((sums, (trips, tokens, cache_read, usd)), (bar, (trips, tokens, usd, rest[0] if rest else 0.0))):
                for i, value in enumerate(values):
                    target[i] += value
        if key != '~other':                                           # summed over the buckets: the pivot's own cells
            for column, (trips, tokens, cache_read, usd) in whole.items():
                if column < len(keys):
                    cell = cells[key, keys[column]]
                    assert (cell['trips'], cell['tokens'], cell['tokensNoCache']) == (trips, tokens, tokens - cache_read)
                    assert close_to(cell['usd'] or 0.0, usd)
                    covered.add((key, keys[column]))
        values = series[key]['values']                                # in each bucket: that series' own piece of the bar
        for i in range(answer['bucket']['count']):
            trips, tokens, usd, pts = bars.get(i, (0, 0, 0.0, 0.0))
            assert trips == values['trips'][i] and close_to(usd, values['usd'][i])
            assert tokens == sum(values[name][i] for name in ('fresh', 'cacheRead', 'cacheWrite', 'output', 'reasoning'))
            if points:
                assert close_to(pts, values['points'][i])
    assert covered == {k for k in cells if k[0] in series and k[0] != '~other'}
    return columns


def test_the_pivot_carries_its_split_bucket_by_bucket_for_the_timelines_pop_up(ledger, monkeypatch):
    """pivot.split: every timeline series in every bucket by the pivot's columns. Summed over the buckets it is the
    pivot's cells; in one bucket it is that series' piece of the bar."""
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, families: {f: r for f, r in RATES.items() if f in families})
    assert ask(ledger, ALL)['pivot'] is None                          # one dimension: no pivot, so no split
    for window, body in ((ALL, {'groupBy': ['kind', 'family']}), (ALL, {'groupBy': ['kind', 'program'], 'bucket': 3600}),
                         (ALL, {'groupBy': ['family', 'kind'], 'measure': 'points:claude'}), (C, {'groupBy': ['kind', 'session'], 'mode': 'pieces'}),
                         (ALL, {'groupBy': ['program', 'model'], 'programs': [FULL], 'filters': {'kind': ['implementation']}})):
        split_checks(ask(ledger, window, **body))
    folded = ask(ledger, ALL, groupBy=['model', 'program'], top=1, bucket=3600)       # the timeline keeps one series: the rest are "~other"
    assert folded['seriesFolded'] > 0 and '~other' in folded['pivot']['split']['series']
    split_checks(folded)
    monkeypatch.setattr(pane_tokens, 'PIVOT_COLUMNS', 2)              # the pivot table keeps two columns; a bar still names its own
    narrow = ask(ledger, ALL, groupBy=['kind', 'program'], bucket=3600)
    whole = {c['label'] for c in ask(ledger, ALL, groupBy=['program', 'kind'])['rows']}
    assert narrow['pivot']['folded'] > 0 and len(narrow['pivot']['columns']) == 2 and max(split_checks(narrow)) >= 2
    assert {c['label'] for c in narrow['pivot']['columns']} | {c['label'] for c in narrow['pivot']['split']['more']} == whole
    monkeypatch.setattr(pane_tokens, 'SPLIT_LIMIT', 3)                # too many values to send: left out, and said so
    huge = ask(ledger, ALL, groupBy=['kind', 'family'])
    assert huge['pivot']['split'] is None and 'too many to send' in huge['pivot']['splitNote'] and huge['pivot']['cells']


def test_whole_pieces_go_back_to_a_lines_first_round_trip_and_never_further(ledger):
    window, pieces = ask(ledger, C, programs=[FULL]), ask(ledger, C, programs=[FULL], mode='pieces', groupBy=['session'])
    # C holds the Conductor (program-wide: its own session), the implementer and the RECON; with no line stamped, unplaced work
    # is its own session, never a line: the test analyst, the second implementer and the remediation were not touched, and the
    # helper's own earlier call belongs to no line the window touched.
    expected = [c for c in CALLS if c[1] in ('cond', 'impl21', 'recon') and c[2] < C[1]]
    assert pieces['totals']['trips'] == len(expected) == 10 and window['totals']['trips'] == 4
    assert {row['key'] for row in pieces['rows']} == {'cond', 'impl21', 'recon'}
    assert pieces['window']['pieces'] == {'lines': 0, 'sessions': 3, 'from': T0 - 6 * H + 10, 'windowTrips': 4,
                                          'windowTokens': window['totals']['tokens']}
    assert pieces['before'] == {'trips': 6, 'tokens': pieces['totals']['tokens'] - window['totals']['tokens']}
    assert pieces['window']['from'] == C[0] and pieces['bucket']['t0'] <= T0 - 6 * H + 10 - 8     # the chart starts at the first start
    rows = {row['key']: row for row in pieces['rows']}
    assert rows['impl21']['first'] == T0 - 5 * H - 12 and rows['impl21']['before']['trips'] == 2
    assert sum(sum(s['values']['trips']) for s in pieces['series']) == 10
    one_line = ask(ledger, C, programs='quick', mode='pieces')
    assert one_line['totals']['trips'] == 3 and one_line['window']['pieces']['lines'] == 1       # q1 q2 w1: a quick program is one line
    assert ask(ledger, C, mode='pieces')['windowTotals']['trips'] == len(members(C))             # the window's own total is unchanged


# ------------------------------------------------------------------------------------------------ one program's lines

def test_the_lines_of_one_program_are_coverages_numbers_with_each_sessions_bar(ledger):
    answer = ask(ledger, C, programs=[FULL], lines=True, bucket=300)
    lines = answer['lines']
    with closing(pane_tokens.open_ledger(ledger)) as conn:
        cov = usage_db_lines.coverage(conn, FULL)
    assert lines['tokens'] == cov['tokens'] and lines['rules'] == 'l1' and lines['basis'] == cov['full_line_basis']
    assert [lane['label'] for lane in lines['lanes']] == ['program-wide', 'unplaced']
    by_line = {entry['line']: entry for entry in cov['lines']}
    for lane in lines['lanes']:
        theirs = by_line[lane['line']]
        assert (lane['sessions'], lane['tokens'], lane['first'], lane['last']) == (theirs['sessions'], theirs['tokens'], theirs['first_at'], theirs['last_at'])
        assert [(c['kind'], c['component'], c['sessions'], c['tokens'], c['first'], c['last']) for c in lane['components']] == [
            (c['kind'], c['component'], c['sessions'], c['tokens'], c['first_at'], c['last_at']) for c in theirs['components']]
        for part in lane['components']:
            assert sum(m['tokens'] for m in part['members']) == part['tokens'] and len(part['members']) == part['sessions']
    unplaced = next(lane for lane in lines['lanes'] if lane['label'] == 'unplaced')
    leg = next(part for part in unplaced['components'] if part['component'] == 'Leg 1')
    assert (leg['kind'], [m['id'] for m in leg['members']]) == ('implementation', ['impl21', 'help21'])
    assert leg['members'][1]['parent'] == 'impl21' and (leg['startSession'], leg['endSession']) == ('impl21', 'impl21')
    assert leg['window']['trips'] == 1 and leg['spark'] == [[2, leg['window']['tokens']]]       # i3 began 688 s into the window
    chain = next(part for part in unplaced['components'] if part['component'] == 'Chain 1 · r1')
    assert (chain['kind'], chain['window']['trips']) == ('implementation', 0)                    # no line stamped: its work is unplaced
    placed = lines['placed']
    assert placed['tokens'] + placed['unplaced'] == placed['workers'] == cov['tokens'] - placed['whole']
    assert placed['share'] == 0 and unplaced['basis'] == ["helper: its parent is unplaced", 'unplaced: no line stamped']
    assert ask(ledger, C, programs=[FULL, QUICK], lines=True)['lines'] is None                   # one program only
    quick = ask(ledger, ALL, programs=[QUICK], lines=True)['lines']
    assert [lane['label'] for lane in quick['lanes']] == ['The quick fixture'] and quick['lanes'][0]['basis'] == ['quick program: one line']


def test_histograms_count_every_selected_round_trip_once(ledger):
    answer = ask(ledger, ALL, hist='kind')
    hist = answer['hist']
    per_trip = sum(count for stack in hist['tokensPerTrip'] for _bin, count in stack['bins'])
    assert per_trip == answer['totals']['trips'] == N_ALL
    context = {stack['key']: dict(stack['bins']) for stack in hist['contextPerTrip']}
    assert context['unknown'][-1] == 1 and sum(context['unknown'].values()) == 5   # no context reading: its own bin
    assert sum(count for stack in hist['tokensPerSession'] for _bin, count in stack['bins']) == answer['totals']['sessions']
    assert {stack['key'] for stack in ask(ledger, ALL, hist='model')['hist']['tokensPerTrip']} >= {'claude-opus-5-5', 'gpt-6.2-sol'}


# ------------------------------------------------------------------------------------------------ honesty about the ledger

def test_a_ledger_without_line_labels_still_shows_programs_and_kinds_and_says_so(ledger):
    with closing(sqlite3.connect(ledger)) as db:
        db.execute('DROP TABLE session_lines')
        db.commit()
    answer = ask(ledger, ALL, groupBy=['kind'])
    assert answer['linesAvailable'] is False and answer['rules'] is None and 'no line labels' in answer['linesNote']
    assert {row['key']: row['trips'] for row in answer['rows']}['conductor'] == 5 and answer['totals']['trips'] == N_ALL
    lines = ask(ledger, ALL, programs=[FULL], groupBy=['line'], lines=True)
    assert lines['unavailable'] == ['line'] and [row['label'] for row in lines['rows']] == ['not labelled']
    assert lines['lines'] == {'program': FULL, 'available': False, 'note': answer['linesNote'], 'lanes': []}
    assert ask(ledger, ALL, programs='quick')['totals']['trips'] == 0            # no shape without the labels: nothing guessed


def test_labels_under_other_rules_are_not_read_as_lines(ledger):
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("UPDATE session_lines SET rules = 'l0'")
        db.commit()
    answer = ask(ledger, ALL)
    assert answer['linesAvailable'] is False and 'carry rules l0' in answer['linesNote'] and answer['totals']['trips'] == N_ALL


def test_last_ends_at_the_newest_completed_build_and_says_as_of(ledger):
    answer = pane_tokens.read({'schemaVersion': 1, 'last': 3600}, ledger)
    assert (answer['window']['from'], answer['window']['to']) == C and answer['asOf'] == T0 + 3 * H
    assert answer['asOfSource'] == 'build' and answer['builtAt'] == T0 + 3 * H + 30 and answer['window']['toIso'] == '2027-01-15T11:00:00Z'
    assert answer['bucket']['seconds'] == 30 and answer['bucket']['auto'] is True and answer['totals']['trips'] == len(members(C))
    with closing(sqlite3.connect(ledger)) as db:
        db.execute('DELETE FROM builds')
        db.commit()
    bare = pane_tokens.read({'schemaVersion': 1, 'last': 3600}, ledger)
    assert bare['asOfSource'].startswith('newest round trip') and bare['asOf'] == max(c[2] for c in CALLS)


def test_every_answer_carries_the_measured_pace_of_the_newest_builds(ledger):
    """buildSeconds: the median gap between the ends of the newest completed builds, for a page that follows the ledger."""
    assert ask(ledger, ALL)['buildSeconds'] is None                   # one build: nothing to measure
    end, rows = T0 + 3 * H + 30, []
    for number, gap in enumerate((930, 905, 2700, 955), start=2):     # seconds from one end to the next; one build was missed
        end += gap
        rows.append((number, end - 27, end, end - 27 - 2 * H, end - 27))
    with closing(sqlite3.connect(ledger)) as db:
        db.executemany('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (?,?,?,?,?)', rows[:1])
        db.commit()
    assert pane_tokens.read({'schemaVersion': 1, 'last': 3600}, ledger)['buildSeconds'] is None      # two builds: one gap is not a pace
    with closing(sqlite3.connect(ledger)) as db:
        db.executemany('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (?,?,?,?,?)', rows[1:])
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (9, ?, NULL, ?, ?)', (end + 900, end, end + 900))
        db.commit()
    answer = pane_tokens.read({'schemaVersion': 1, 'last': 3600}, ledger)
    assert answer['buildSeconds'] == 942.5 and answer['buildMinutes'] == 15      # the median: the missed build does not stretch it
    assert answer['builtAt'] == end and answer['asOf'] == end - 27               # the unfinished build is no frontier and no gap
    with closing(sqlite3.connect(ledger)) as db:                      # only the newest PACE_BUILDS ends count
        db.execute('DELETE FROM builds')
        db.executemany('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (?,?,?,?,?)',
                       [(n, T0 + n * 100 - 5, T0 + n * 100, T0, T0 + n * 100 - 5) for n in range(1, 5)]
                       + [(n, T0 + 1000 + n * 600 - 5, T0 + 1000 + n * 600, T0, T0 + 1000 + n * 600 - 5) for n in range(5, 5 + pane_tokens.PACE_BUILDS)])
        db.commit()
    assert pane_tokens.read({'schemaVersion': 1, 'last': 3600}, ledger)['buildSeconds'] == 600.0
    with closing(sqlite3.connect(ledger)) as db:
        db.execute('DROP TABLE builds')
        db.commit()
    bare = pane_tokens.read({'schemaVersion': 1, 'last': 3600}, ledger)
    assert bare['buildSeconds'] is None and bare['builtAt'] is None


def test_the_ledger_is_opened_read_only_and_never_changes(ledger):
    before = hashlib.sha256(ledger.read_bytes()).hexdigest()
    for body in ({}, {'mode': 'pieces'}, {'programs': [FULL], 'lines': True, 'hist': 'kind', 'groupBy': ['line', 'kind']}):
        ask(ledger, ALL, **body)
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == before
    wal = ledger.with_name(ledger.name + '-wal')                  # a WAL ledger's reader may create its empty log, never fill it
    assert not wal.exists() or wal.stat().st_size == 0
    with closing(pane_tokens.open_ledger(ledger)) as conn:
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            conn.execute("UPDATE calls SET model = 'x'")


@pytest.mark.parametrize('span, want, expected', [
    (3600, 0, (30, False)), (6 * 3600, 0, (60, False)), (86400, 0, (300, False)), (7 * 86400, 0, (3600, False)),
    (30 * 86400, 0, (21600, False)), (400 * 86400, 0, (86400, False)), (86400, 30, (30, False)), (7 * 86400, 30, (300, True)),
    (3600, 86400, (86400, False))])
def test_bucket_choice(span, want, expected):
    assert pane_tokens.choose_bucket(span, want) == expected


@pytest.mark.parametrize('body', [
    None, [], {}, {'schemaVersion': 2, 'last': 3600}, {'schemaVersion': True, 'last': 3600}, {'schemaVersion': 1},
    {'schemaVersion': 1, 'last': 3600, 'from': 1, 'to': 2}, {'schemaVersion': 1, 'last': 5}, {'schemaVersion': 1, 'last': '6h'},
    {'schemaVersion': 1, 'from': 10, 'to': 5}, {'schemaVersion': 1, 'from': 0, 'to': float('inf')},
    {'schemaVersion': 1, 'last': 3600, 'bucket': 45}, {'schemaVersion': 1, 'last': 3600, 'mode': 'programs'},
    {'schemaVersion': 1, 'last': 3600, 'programs': 'rm -rf /'}, {'schemaVersion': 1, 'last': 3600, 'programs': []},
    {'schemaVersion': 1, 'last': 3600, 'programs': ['job:x']}, {'schemaVersion': 1, 'last': 3600, 'programs': [FULL, FULL]},
    {'schemaVersion': 1, 'last': 3600, 'groupBy': ['title']}, {'schemaVersion': 1, 'last': 3600, 'groupBy': ['kind', 'kind']},
    {'schemaVersion': 1, 'last': 3600, 'groupBy': []}, {'schemaVersion': 1, 'last': 3600, 'filters': {'sql': ['x']}},
    {'schemaVersion': 1, 'last': 3600, 'filters': {'kind': 'audit'}}, {'schemaVersion': 1, 'last': 3600, 'measure': 'dollars'},
    {'schemaVersion': 1, 'last': 3600, 'top': 0}, {'schemaVersion': 1, 'last': 3600, 'hist': True},
    {'schemaVersion': 1, 'last': 3600, 'lines': 1}, {'schemaVersion': 1, 'last': 3600, 'db': '/etc/passwd'},
    {'schemaVersion': 1, 'last': 3600, 'burn': 1}, {'schemaVersion': 1, 'last': 3600, 'burn': 'weekly'}])
def test_bad_bodies_are_refused_before_any_read(body):
    with pytest.raises(pane_tokens.TokensError) as refused:
        pane_tokens.plan(body)
    assert refused.value.code == 400


def test_a_plan_is_canonical_whatever_order_the_browser_sent():
    one = pane_tokens.plan({'schemaVersion': 1, 'last': 3600, 'programs': ['[ap:fullaa]', 'lane:managers'], 'filters': {'kind': ['b', 'a']}})
    two = pane_tokens.plan({'filters': {'kind': ['a', 'b', 'a']}, 'programs': ['lane:managers', 'FULLAA'], 'last': 3600.0, 'schemaVersion': 1, 'refresh': True})
    assert one['key'] == two['key'] and one['programs'] == ['[ap:FULLAA]', 'lane:managers'] and two['refresh'] is True
    burning = pane_tokens.plan({'schemaVersion': 1, 'last': 3600, 'programs': ['[ap:fullaa]', 'lane:managers'], 'filters': {'kind': ['b', 'a']}, 'burn': True})
    assert burning['burn'] is True and one['burn'] is False and burning['key'] != one['key']     # a view with its burn is another kept answer


def test_a_lane_key_is_the_ledgers_own_or_a_registered_standing_role(ledger, pane):
    """A lane:<key> is neither a fixed allowlist nor free text: the read keeps the lanes this ledger holds (a birth-stamped
    owner's included) and the registered standing roles' lanes, in the producer's own spelling; any other lane is HTTP 400."""
    assert ask(ledger, ALL, programs=['lane:managers'])['totals']['trips'] == 2       # the Manager conversation's lane
    assert ask(ledger, ALL, programs=['lane:inbox'])['totals']['trips'] == 0         # a registered standing role, no traffic here
    assert pane_tokens.plan({'schemaVersion': 1, 'last': 3600,
                             'programs': ['lane:managers', 'lane:inbox']})['programs'] == ['lane:inbox', 'lane:managers']
    assert pane_tokens.plan({'schemaVersion': 1, 'last': 3600,
                             'programs': ['lane:standing:allocator']})['programs'] == ['lane:allocator']   # the owner's spelling
    for bad in ('lane:bogus', 'lane:', 'lane:not a lane'):
        with pytest.raises(pane_tokens.TokensError) as refused:
            ask(ledger, ALL, programs=[bad])
        assert refused.value.code == 400 and bad in str(refused.value)
    code, _, payload = request(pane, {'schemaVersion': 1, 'last': 3600, 'programs': ['lane:bogus']})
    assert code == 400 and 'lane:bogus' in payload['error']                          # the route's own HTTP 400


# ------------------------------------------------------------------------------------------------ the owner

def inline(work):
    threading.Thread(target=work, daemon=True).start()


def owner(path, clock=lambda: 1_800_100_000.0):
    return pane_tokens.PaneTokens(path=path, clock=clock)


BODY = {'schemaVersion': 1, 'from': ALL[0], 'to': ALL[1]}


def test_an_answer_is_kept_until_a_new_build_lands_or_refresh_asks(ledger):
    tokens = owner(ledger)
    code, first = tokens.answer(BODY)
    assert code == 200 and first['cacheHit'] is False and first['servedAt'] == 1_800_100_000_000 and first['totals']['trips'] == N_ALL
    assert tokens.answer(dict(BODY))[1]['cacheHit'] is True and tokens.reads == 1
    assert tokens.answer({**BODY, 'groupBy': ['kind']})[1]['cacheHit'] is False and tokens.reads == 2
    assert tokens.answer({**BODY, 'refresh': True})[1]['cacheHit'] is False and tokens.reads == 3
    with closing(sqlite3.connect(ledger)) as db:                  # a new build lands: one more call, a newer frontier
        db.execute("INSERT INTO calls(id, session_id, timestamp, provider, usage_known) VALUES ('new', 'cond', ?, 'anthropic', 1)", (T0 + 3 * H - 1,))
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (2, ?, ?, ?, ?)', (T0 + 4 * H, T0 + 4 * H + 30, T0, T0 + 4 * H))
        db.commit()
    code, later = tokens.answer(BODY)
    assert later['cacheHit'] is False and later['asOf'] == T0 + 4 * H and later['totals']['trips'] == N_ALL + 1 and tokens.reads == 4
    assert len(tokens.kept) == 1                                  # the older build's answers are gone


def test_a_failed_read_is_a_plain_502_and_is_never_kept(ledger, tmp_path):
    missing = owner(tmp_path / 'nowhere.sqlite')
    code, payload = missing.answer(BODY)
    assert code == 502 and payload['status'] == 'error' and 'no usage ledger at' in payload['error'] and payload['cacheHit'] is False
    broken = tmp_path / 'broken.sqlite'
    broken.write_bytes(b'not a database at all' * 100)
    code, payload = owner(broken).answer(BODY)
    assert code == 502 and payload['error'].startswith('cannot read the usage ledger')
    tokens = owner(ledger)
    assert tokens.answer(BODY)[0] == 200
    with pytest.raises(pane_tokens.TokensError):
        tokens.answer({'schemaVersion': 1})


def test_identical_requests_share_one_read_and_a_gone_page_stops_waiting(ledger, monkeypatch):
    tokens, gate, real = owner(ledger), threading.Event(), pane_tokens.compute

    def held(*args, **kwargs):
        gate.wait(5)
        return real(*args, **kwargs)
    monkeypatch.setattr(pane_tokens, 'compute', held)
    replies = []
    threads = [threading.Thread(target=lambda: replies.append(tokens.answer(BODY, wait=0.02))) for _ in range(3)]
    for thread in threads:
        thread.start()
    assert tokens.answer(BODY, gone=lambda: True, wait=0.02) is None      # the page left: no answer, the read goes on
    gate.set()
    for thread in threads:
        thread.join(5)
    assert len(replies) == 3 and {code for code, _ in replies} == {200} and tokens.reads == 1
    assert tokens.answer(BODY)[1]['cacheHit'] is True


# ------------------------------------------------------------------------------------------------ the route

@pytest.fixture
def pane(ledger):
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.tokens = owner(ledger)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(httpd, data=None, method='POST', headers=(), path='/api/tokens', raw=None):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    sent = dict(headers)
    if 'Host' not in sent:
        connection.putheader('Host', f'127.0.0.1:{httpd.server_port}')
    for key, value in headers:
        connection.putheader(key, value)
    if body is not None:
        if 'Content-Type' not in sent:
            connection.putheader('Content-Type', 'application/json')
        connection.putheader('Content-Length', str(len(body)))
    connection.endheaders(body)
    response = connection.getresponse()
    raw_reply = response.read()
    code, reply_headers = response.status, dict(response.getheaders())
    connection.close()
    try:
        return code, reply_headers, json.loads(raw_reply)
    except ValueError:
        return code, reply_headers, raw_reply


def test_route_answers_the_ledger_with_served_at_and_cache_hit(pane):
    code, headers, payload = request(pane, BODY)
    assert code == 200 and headers['Cache-Control'] == 'no-store' and 'Access-Control-Allow-Origin' not in headers
    assert payload['status'] == 'ok' and payload['cacheHit'] is False and payload['totals']['trips'] == N_ALL
    assert payload['asOf'] == T0 + 3 * H and payload['window']['mode'] == 'window' and payload['rules'] == 'l1'
    assert request(pane, BODY)[2]['cacheHit'] is True


def test_route_refuses_bad_methods_types_queries_bodies_and_preflight(pane):
    assert request(pane, method='GET', data=None)[0] == 405
    assert request(pane, BODY, headers=[('Content-Type', 'text/plain')])[0] == 403
    assert request(pane, BODY, path='/api/tokens?last=3600')[0] == 403
    assert request(pane, raw=b'{"schemaVersion":1,"last":')[0] == 400
    assert request(pane, raw=b'{"schemaVersion":1,"last":3600,"pad":"' + b'x' * 20000 + b'"}')[0] == 413
    code, _, payload = request(pane, {'schemaVersion': 1, 'last': 3600, 'programs': ['rm -rf /']})
    assert code == 400 and payload['status'] == 'error' and 'a program is a handle' in payload['error']
    assert request(pane, method='OPTIONS', data=None)[0] == 403
    assert request(pane, method='OPTIONS', data=None, path='/tokens.html')[0] == 403
    assert pane.tokens.reads == 0


def test_route_keeps_the_loopback_and_configured_serve_origin_policy(pane, tmp_path):
    for extra in ([('Origin', 'http://foreign.invalid')], [('Sec-Fetch-Site', 'cross-site')], [('Host', 'evil.example')],
                  [('Origin', 'http://localhost:1')]):
        assert request(pane, BODY, headers=extra)[0] == 403, extra
    assert request(pane, BODY, headers=[('Origin', f'http://127.0.0.1:{pane.server_port}'), ('Sec-Fetch-Site', 'same-origin')])[0] == 200
    origin, login = 'https://pane.example.ts.net', 'dan@example.test'
    serve = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
    assert request(pane, BODY, headers=serve)[0] == 403           # no remote policy configured: refused
    config = tmp_path / 'pane-remote.json'
    config.write_text(json.dumps({'origin': origin, 'login': login}))
    pane.remote_origin_policy = server.load_remote_policy(config)
    assert request(pane, BODY, headers=serve)[0] == 200
    assert request(pane, BODY, headers=serve + [('Sec-Fetch-Site', 'cross-site')])[0] == 403


def test_the_existing_telemetry_route_is_untouched_and_the_page_is_a_guarded_page(pane):
    code, _, payload = request(pane, method='GET', path='/api/telemetry')
    assert code == 400 and payload['backend'] == 'telemetry'      # GET /api/telemetry is still PaneTelemetry's
    assert request(pane, method='GET', path='/tokens.html', headers=[('Origin', 'http://foreign.invalid')])[0] == 403
    assert request(pane, method='GET', path='/tokens', headers=[('Sec-Fetch-Site', 'cross-site')])[0] == 403
    assert {'tokens', 'tokens.html'} <= server.NAVIGATION_PAGES and {'tokens', 'tokens.html'}.issubset(server.TOKENS_PAGES) \
        and 'tokens.js' in server.GUARDED_COMPANION_ASSETS
    assert isinstance(server._tokens, pane_tokens.PaneTokens) and server._tokens.path is None    # production: the default ledger path


# ------------------------------------------------------------------------------------------------ the browser's fixture

FIXTURE = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'tokens' / 'answers.json'


def test_the_browser_fixture_is_this_modules_own_answers(ledger, monkeypatch):
    """tests/tokens-view.html paints these answers: they are pane_tokens' own for the synthetic ledger, never hand-made.
    OC_WRITE_TOKENS_FIXTURE=1 writes the file again after a deliberate change to the answer."""
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, families: {f: r for f, r in RATES.items() if f in families})
    answers = json.loads(json.dumps({
        'all': ask(ledger, ALL), 'full': ask(ledger, ALL, programs=[FULL], groupBy=['line'], lines=True),
        'pieces': ask(ledger, C, mode='pieces'), 'pivot': ask(ledger, ALL, groupBy=['kind', 'family']),
        'pivotNames': ask(ledger, ALL, groupBy=['kind', 'program']),    # columns with long names: the pane's short codes
        'pivotHour': ask(ledger, ALL, groupBy=['kind', 'family'], bucket=3600),   # three bars of many colours: the pop-up by colour
        'earlier': ask(ledger, (T0 - 3 * H, T0)), 'hist': ask(ledger, ALL, hist='kind')}))
    if os.environ.get('OC_WRITE_TOKENS_FIXTURE'):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(answers, sort_keys=True, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    assert json.loads(FIXTURE.read_text(encoding='utf-8')) == answers


# ------------------------------------------------------------------------------------------------ subscription burn

M = 60.0
BURN_FIXTURE = FIXTURE.with_name('burn.json')


def described(window, *, label='main', origin='file', seconds=604800, model=None, scope='account', resolution=None,
              sources=None, balance=None):
    """A stored reading's raw, in the shape `oc.sh usage --json` writes (the part the pane reads)."""
    what = ({'id': window.split(':', 1)[1], 'kind': balance, 'label': 'prepaid credit'} if balance
            else {'id': window, 'label': window, 'seconds': seconds, 'model': model, 'scope': scope, 'percent_resolution': resolution})
    raw = {'account': {'label': label, 'origin': origin, 'plan': 'Max'}, 'balance' if balance else 'window': what}
    if sources:
        raw.update(estimated=True, provider_data={'opencode_providers': sources})
    return raw


def meter(db, provider, account, window, series, *, resets=None, raw=None, status='ok', source=pane_tokens.NORMALIZED, **shape):
    """Readings of one window: `series` is [(moment, percent)], or [(moment, dollars left)] for a balance."""
    balance = window.startswith('balance:')
    raw = raw if raw is not None else described(window, label=account, balance='prepaid' if balance else None, **shape)
    for at, value in series:
        db.execute('INSERT INTO quota_readings(id, sampled_at, observed_at, provider, account, window, unit, used, limit_value, remaining, '
                   'used_percent, resets_at, age_seconds, status, source, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (f'{provider}:{account}:{window}:{at}:{source}:{status}', at, at, provider, account, window, 'usd' if balance else 'percent',
                    None if balance else value, None if balance else 100.0, value if balance else None, None if balance else value,
                    resets(at) if callable(resets) else resets, 0.0, status, source, json.dumps(raw)))


def trip(db, cid, at, provider, account, usd, *, model='m-1', credits=None, cost=None):
    db.execute('INSERT INTO calls(id, session_id, timestamp, provider, model, billing_account, api_proxy_usd, glm_credits, source_cost_usd, '
               'model_start, usage_known) VALUES (?,?,?,?,?,?,?,?,?,?,1)', (cid, 's-' + cid, at + 5, provider, model, account, usd, credits, cost, at))


@pytest.fixture
def meters(tmp_path, monkeypatch):
    """An empty ledger with the quota tables: each test writes its own calls and readings; `burn()` reads T0 … T0 + 3 h."""
    for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    path = tmp_path / 'meters.sqlite'
    db = connect(path)
    usage_db_quota._ensure_schema(db)
    db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (1, ?, ?, ?, ?)', (T0 + 3 * H, T0 + 3 * H + 30, T0 - 30 * H, T0 + 3 * H))
    db.commit()
    return db, path


def burn(path, window=ALL, **body):
    return pane_tokens.read({'schemaVersion': 1, 'from': window[0], 'to': window[1], 'bucket': 900, 'burn': True, **body}, path)['burn']


def pill(answer, key):
    return next(p for p in answer['pills'] if p['key'] == key)


def cells_of(answer, period, column=None):
    """{seconds from T0: value}: a period's cells by their start, one column (1 metered, 2 provisional, 3 outside) or all."""
    at = lambda index: answer['t0'] + index * answer['cell'] - T0  # noqa: E731
    return {at(c[0]): (sum(c[1:]) if column is None else c[column]) for c in period['cells'] if column is None or c[column]}


def test_a_periods_cells_add_up_to_the_meters_own_movement(meters):
    db, path = meters
    whole = [(T0 - 2 * H + n * 300, 10 + n // 5) for n in range(61)]                    # a whole-percent meter: a point every 25 minutes
    fine = [(T0 - 2 * H + n * 300, round(40 + 0.07 * n + (0.03 if n % 3 == 0 else 0), 2)) for n in range(61)]
    meter(db, 'grok', 'main', 'weekly', whole, resets=T0 + 100 * H, resolution=1)
    meter(db, 'kimi', 'main', 'monthly', fine, resets=T0 + 400 * H, seconds=None)
    for n in range(40):
        trip(db, f'x{n}', T0 - 2 * H + 30 + n * 431, 'xai', 'main', 0.5 + n % 7)
        if n % 4:
            trip(db, f'k{n}', T0 - 2 * H + 90 + n * 433, 'kimi-code-plan-global', 'main', 1.0 + n % 3)
    db.commit()
    answer = burn(path)
    assert (answer['cell'], answer['step'], answer['lead'], answer['t0'], answer['over'], answer['cold']) == (900, 60, 96, T0 - 24 * H, 100.0, 70.0)
    for key, series in (('grok', whole), ('kimi', fine)):
        (window,) = pill(answer, key)['windows']
        (period,) = window['periods']
        assert period['from'] == series[0][0] and period['usedAtStart'] == series[0][1]
        assert math.isclose(sum(cells_of(answer, period).values()), series[-1][1] - series[0][1], abs_tol=1e-3)
        assert all(value >= 0 for cell in period['cells'] for value in cell[1:])
        assert window['reading'] == {'at': series[-1][0], 'used': series[-1][1], 'resetsAt': period['resetsAt'], 'stale': False}
    assert pill(answer, 'grok')['windows'][0]['step'] == 1 and math.isclose(pill(answer, 'kimi')['windows'][0]['step'], 0.04, abs_tol=1e-9)   # the smallest movements seen
    assert pill(answer, 'kimi')['windows'][0]['seconds'] == 720 * 3600                  # a monthly window: its length off its name


def test_a_step_is_split_between_cells_by_the_calls_value_and_a_gap_without_calls_is_outside(meters):
    db, path = meters
    meter(db, 'grok', 'main', 'weekly', [(T0, 10), (T0 + 30 * M, 11), (T0 + 60 * M, 11), (T0 + 90 * M, 13)], resets=T0 + 100 * H)
    trip(db, 'a', T0 + 10 * M, 'xai', 'main', 1.0)
    trip(db, 'b', T0 + 20 * M, 'xai', 'main', 3.0)
    db.commit()
    (period,) = pill(burn(path), 'grok')['windows'][0]['periods']
    assert cells_of(burn(path), period, 1) == {0: 0.25, 900: 0.75}                      # one point, by value: a quarter and three quarters
    outside = cells_of(burn(path), period, 3)        # two points and no call since the meter last moved: minutes 31 … 90, by time
    assert outside == {1800: round(2 * 14 / 60, 5), 2700: 0.5, 3600: 0.5, 4500: 0.5, 5400: round(2 / 60, 5)} and not cells_of(burn(path), period, 2)


def test_calls_since_the_newest_movement_are_provisional_capped_at_one_step_or_pending_without_a_rate(meters):
    db, path = meters
    meter(db, 'grok', 'main', 'weekly', [(T0 - H, 9), (T0, 10), (T0 + 30 * M, 13), (T0 + 60 * M, 13)], resets=T0 + 100 * H)
    trip(db, 'a', T0 - 30 * M, 'xai', 'main', 1.0)
    trip(db, 'b', T0 + 10 * M, 'xai', 'main', 3.0)
    trip(db, 'c', T0 + 40 * M, 'xai', 'main', 4.0)                                       # after the newest movement
    trip(db, 'd', T0 + 100 * M, 'xai', 'main', 1.0)
    meter(db, 'kimi', 'main', 'monthly', [(T0, 5.0), (T0 + 30 * M, 5.5), (T0 + 60 * M, 5.5)], resets=T0 + 400 * H, seconds=None)
    trip(db, 'e', T0 + 10 * M, 'kimi-code-plan-global', 'main', 2.0)
    trip(db, 'f', T0 + 50 * M, 'kimi-code-plan-global', 'main', 6.0)
    trip(db, 'g', T0 + 70 * M, 'kimi-code-plan-global', 'main', 1.0)
    db.commit()
    answer = burn(path)
    grok = pill(answer, 'grok')['windows'][0]
    assert grok['step'] == 1 and grok['rate'] == {'pointsPerUnit': 1.0, 'unit': 'usd'} and grok['pending'] is None   # 4 points by $4 in the last day
    provisional = cells_of(answer, grok['periods'][0], 2)
    assert provisional == {1800: 0.8, 5400: 0.2} and math.isclose(sum(provisional.values()), grok['step'])     # $5 at the rate, capped at one step
    kimi = pill(answer, 'kimi')['windows'][0]                                           # one movement only: no rate, so no number
    assert kimi['rate'] is None and kimi['pending'] == {'trips': 2, 'value': 7.0} and not cells_of(answer, kimi['periods'][0], 2)


def test_a_reset_starts_a_new_period_and_nothing_is_carried_or_negative(meters):
    db, path = meters
    resets = lambda at: T0 + 62 * M if at < T0 + 62 * M else T0 + 62 * M + 7 * 86400  # noqa: E731
    meter(db, 'grok', 'main', 'weekly', [(T0, 60), (T0 + 30 * M, 62), (T0 + 60 * M, 62), (T0 + 65 * M, 0), (T0 + 95 * M, 3)], resets=resets)
    for n, at in enumerate((10, 20, 70, 80)):
        trip(db, f't{n}', T0 + at * M, 'xai', 'main', 1.0)
    db.commit()
    answer = burn(path)
    old, new = pill(answer, 'grok')['windows'][0]['periods']
    assert (old['from'], old['usedAtStart'], old['resetsAt']) == (T0, 60, T0 + 62 * M)
    assert (new['from'], new['usedAtStart'], new['resetsAt']) == (T0 + 65 * M, 0, T0 + 62 * M + 7 * 86400)
    assert math.isclose(sum(cells_of(answer, old).values()), 2) and math.isclose(sum(cells_of(answer, new).values()), 3)
    assert min(value for period in (old, new) for cell in period['cells'] for value in cell[1:]) >= 0
    segments = usage_db_quota._segments                              # the pane leans on this private function: its rules, pinned
    assert len(segments([(0, 50, 1000), (10, 4, 1000)])) == 2        # a falling reading starts a new period
    assert len(segments([(0, 5, 1000), (10, 4, 1000)])) == 1         # a wobble under the tolerance stays in its period
    assert len(segments([(0, 5, 1000), (2000, 5, 1000)])) == 2       # a reset that passed before the reading
    assert len(segments([(0, 5, 1000), (10, 5, 30000)])) == 2        # a reset moved by more than six hours
    assert len(segments([(0, 5, 1000), (10, 6, 1900), (20, 6, None)])) == 1   # a rolling window's drift, and a missing reset time


def test_default_merges_with_one_other_label_never_with_two_and_never_for_enrolled_logins(meters):
    db, path = meters
    flat = lambda value: [(T0 + n * 300, value) for n in range(37)]  # noqa: E731
    meter(db, 'kimi', 'main', 'monthly', flat(10)[::2], resets=T0 + 400 * H, source='cache:kimi:main')
    meter(db, 'kimi', 'default', 'monthly', flat(10)[1::2], resets=T0 + 400 * H, origin='discovered')
    meter(db, 'kimi', 'default', 'monthly:code', flat(10), resets=T0 + 400 * H, origin='discovered', scope='product')
    for label in ('main', 'second', 'default'):
        meter(db, 'zai', label, 'weekly', flat(20), resets=T0 + 100 * H)
    meter(db, 'claude', 'personal', 'weekly', flat(30), resets=T0 + 100 * H, origin='enrolled')
    meter(db, 'claude', 'default', 'weekly', flat(31), resets=T0 + 100 * H, origin='discovered')
    meter(db, 'claude', 'personal', 'balance:extra_usage', flat(94.0), raw=described('balance:extra_usage', label='personal', origin='enrolled', balance='spend_cap'))
    trip(db, 'k', T0 + 10 * M, 'kimi-code-plan-global', '', 1.0)     # one pill: its provider's calls are its own, whatever their label
    trip(db, 'z', T0 + 10 * M, 'zai-coding-plan', 'second', None, credits=5.0)
    db.commit()
    answer = burn(path)
    assert [p['key'] for p in answer['pills']] == ['claude:personal', 'claude:default', 'kimi', 'glm:main', 'glm:default', 'glm:second']
    kimi = pill(answer, 'kimi')
    assert kimi['labels'] == ['default', 'main'] and kimi['account'] == 'main' and kimi['name'] == 'Kimi' and kimi['trips'] == 1
    assert [w['id'] for w in kimi['windows']] == ['monthly'] and len(kimi['windows'][0]['periods']) == 1
    assert kimi['windows'][0]['seconds'] == 604800                   # the normalized reading describes it, not the cache's row
    assert answer['merged'] == [{'provider': 'kimi', 'labels': ['default', 'main'], 'as': 'main', 'why': 'the same meter under two labels'}]
    assert {(s['provider'], s['window']): s['why'] for s in answer['skipped']} == {
        ('kimi', 'monthly:code'): 'the same meter as monthly', ('claude', 'balance:extra_usage'): 'a spend cap beside its windows'}
    assert pill(answer, 'glm:second')['trips'] == 1 and pill(answer, 'glm:main')['trips'] == 0 and pill(answer, 'glm:second')['name'] == 'GLM second'
    assert pill(answer, 'claude:personal')['name'] == 'Claude personal' and 'balance' not in pill(answer, 'claude:personal')


def test_a_model_scoped_window_is_a_pill_of_its_own_fed_by_that_models_calls_only(meters):
    db, path = meters
    for window, values, shape in (('weekly', (10, 15), {}), ('weekly:fable', (2, 4), {'model': 'Fable', 'scope': 'model'})):
        meter(db, 'claude', 'personal', window, [(T0, values[0]), (T0 + 50 * M, values[1])], resets=T0 + 100 * H, origin='enrolled', **shape)
    trip(db, 'opus', T0 + 10 * M, 'anthropic', 'personal', 4.0, model='claude-opus-5-5')
    trip(db, 'fable', T0 + 40 * M, 'anthropic', 'personal', 1.0, model='claude-fable-5-2')
    trip(db, 'other', T0 + 20 * M, 'anthropic', 'default', 9.0)                          # a label no login carries
    trip(db, 'blank', T0 + 20 * M, 'anthropic', '', 2.0)
    db.commit()
    answer = burn(path)
    assert [(p['key'], p['name'], p['model'], p['trips']) for p in answer['pills']] == [
        ('claude:personal', 'Claude personal', None, 2), ('claude:personal/fable', 'Fable personal', 'Fable', 1)]
    login, fable = (p['windows'][0]['periods'][0] for p in answer['pills'])
    assert cells_of(answer, login, 1) == {0: 4.0, 1800: 1.0}        # the login's week: every call of that login, the Fable one too
    assert cells_of(answer, fable, 1) == {1800: 2.0}                 # Fable's week: the Fable call alone; nothing is summed across pills
    assert answer['unmatched'] == [{'provider': 'anthropic', 'account': '', 'trips': 1, 'usd': 2.0},
                                   {'provider': 'anthropic', 'account': 'default', 'trips': 1, 'usd': 9.0}]


def test_readings_after_as_of_change_nothing_and_the_ledger_is_never_written(meters):
    db, path = meters
    meter(db, 'grok', 'main', 'weekly', [(T0 + n * 300, 10 + n // 4) for n in range(37)], resets=T0 + 100 * H)
    trip(db, 'a', T0 + 50 * M, 'xai', 'main', 1.0)
    db.execute('UPDATE builds SET until = ?', (T0 + 2 * H,))        # the ledger's edge: an hour before the window's end
    db.commit()
    db.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    first = burn(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert first['asOf'] == T0 + 2 * H and pill(first, 'grok')['windows'][0]['reading']['at'] == T0 + 2 * H
    with closing(sqlite3.connect(path)) as writer:
        writer.execute('DELETE FROM quota_readings WHERE observed_at > ?', (T0 + 2 * H,))
        writer.commit()
    assert burn(path) == first                                       # the readings past the edge were never used
    with closing(pane_tokens.open_ledger(path)) as conn:
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            conn.execute('DELETE FROM quota_readings')


def test_a_family_with_calls_and_no_reading_is_a_pill_without_a_meter_and_dollars_only(meters):
    db, path = meters
    trip(db, 'a', T0 + 10 * M, 'opencode-go', 'cred_x', 0.25)
    trip(db, 'b', T0 + 100 * M, 'opencode-go', 'cred_x', 0.5)
    trip(db, 'c', T0 - 2 * H, 'opencode-go', 'cred_x', 8.0)          # in the lead, not in the view
    trip(db, 'd', T0 + 20 * M, 'commandcode', '', 0.75)
    db.commit()
    answer = burn(path)
    go, command = pill(answer, 'go'), pill(answer, 'cmdcode')
    assert (go['name'], go['windows'], go['noMeter'], go['trips']) == ('Go', [], {'since': None}, 2) and 'balance' not in go
    view = {at: usd for at, usd in ((answer['t0'] + c[0] * answer['cell'] - T0, c[1]) for c in go['usd']) if at >= 0}
    assert view == {0: 0.25, 5400: 0.5} and command['name'] == 'Command Code' and command['usd'][0][1] == 0.75
    meter(db, 'ledger', 'go', 'weekly', [(T0 - 60 * H, 1.0), (T0 - 50 * H, 1.5)], resets=T0 + 100 * H, sources=['opencode-go'])
    db.execute('UPDATE builds SET until = until + 1')                # another build: nothing kept stands in the way
    db.commit()
    assert pill(burn(path), 'go')['noMeter'] == {'since': T0 - 50 * H}                 # read once, two days before this span
    meter(db, 'ledger', 'go', 'weekly', [(T0 - 2 * H, 2.0), (T0 + 30 * M, 2.4)], resets=T0 + 100 * H, sources=['opencode-go'])
    db.commit()
    metered = pill(burn(path, (T0, T0 + 3 * H + 1)), 'go')            # read in the span: an estimate, stale at the edge, dollars kept
    assert 'noMeter' not in metered and metered['windows'][0]['estimated'] is True and metered['windows'][0]['reading']['stale'] is True
    assert metered['windows'][0]['pending'] == {'trips': 1, 'value': 0.5} and sum(c[1] for c in metered['usd']) == 8.75


def test_a_balance_is_dollars_spent_and_a_top_up_starts_a_new_stretch(meters):
    db, path = meters
    meter(db, 'openrouter', 'default', 'balance:credits', [(T0, 100.0), (T0 + 30 * M, 96.0), (T0 + 60 * M, 200.0), (T0 + 90 * M, 199.0), (T0 + 120 * M, 197.5)], origin='discovered')
    trip(db, 'a', T0 + 10 * M, 'openrouter', 'cred_y', 9.0, cost=3.0)                    # its recorded dollars weigh, not the list price
    trip(db, 'b', T0 + 20 * M, 'openrouter', 'cred_y', 9.0, cost=1.0)
    trip(db, 'c', T0 + 70 * M, 'openrouter', 'cred_y', 1.0, cost=1.0)
    db.commit()
    answer = burn(path)
    router = pill(answer, 'openrouter')
    assert router['windows'] == [] and router['name'] == 'OpenRouter' and router['balance']['id'] == 'credits' and router['balance']['unit'] == 'usd'
    assert router['balance']['reading'] == {'at': T0 + 120 * M, 'remaining': 197.5, 'stale': True}
    first, second = router['balance']['periods']
    assert cells_of(answer, first, 1) == {0: 3.0, 900: 1.0} and second['from'] == T0 + 60 * M     # $4 spent, by its calls; the top-up is no burn
    assert cells_of(answer, second, 1) == {3600: 1.0} and math.isclose(sum(cells_of(answer, second, 3).values()), 1.5)   # $1.50 no call of ours explains


def test_every_pill_carries_its_meter_at_the_ledgers_edge_whatever_window_the_view_shows(meters):
    """`now` is the line under a pill: the subscription's meter at the ledger's edge (T0 + 3 h here), the same in a view
    that ends there and in one that ended a day earlier, where each window's own `reading` is of that view's end. Only
    what was read in the day before the edge is a reading now; otherwise it says since when."""
    db, path = meters
    EARLY, EDGE = (T0 - 30 * H, T0 - 28 * H), T0 + 3 * H
    login = dict(origin='enrolled', resets=lambda at: T0 - 10 * H if at < T0 - 10 * H else T0 + 158 * H)   # its week reset in between
    meter(db, 'claude', 'personal', 'weekly', [(T0 - 30 * H, 60), (T0 - 29 * H, 61), (T0 - 28 * H - 300, 62), (T0 - 9 * H, 1), (EDGE - 600, 4), (EDGE, 5)], **login)
    meter(db, 'claude', 'personal', 'weekly:fable', [(T0 - 29 * H, 3), (EDGE - 60, 7)], model='Fable', scope='model', **login)
    meter(db, 'openrouter', 'default', 'balance:credits', [(T0 - 30 * H, 100.0), (T0 - 29 * H, 95.0), (EDGE - 300, 42.5)], origin='discovered')
    meter(db, 'kimi', 'main', 'monthly', [(T0 - 40 * H, 50.0), (T0 - 29 * H, 50.5), (EDGE - 5 * H, 51.25)], resets=T0 + 400 * H, seconds=None)   # last read five hours before the edge
    meter(db, 'kimi', 'main', 'monthly', [(EDGE - 2 * H, 51.9), (EDGE - 60, 52.0)], resets=T0 + 400 * H, seconds=None, status='auth_needed')
    meter(db, 'grok', 'main', 'weekly', [(T0 - 40 * H, 13), (T0 - 29 * H, 14), (T0 - 24 * H, 16)], resets=T0 + 80 * H)   # last read 27 hours before the edge
    meter(db, 'grok', 'main', 'weekly', [(T0 - 10 * H, 17), (EDGE - 120, 17)], resets=T0 + 80 * H, status='stale')
    meter(db, 'ledger', 'go', 'weekly', [(T0 + H, 2.0), (EDGE - 300, 2.4)], resets=T0 + 100 * H, sources=['opencode-go'])  # no meter then, an estimate now
    trip(db, 'g1', T0 - 29 * H, 'opencode-go', 'cred_x', 0.25)
    trip(db, 'c1', T0 - 29 * H, 'commandcode', '', 0.75)             # calls then; no meter then or now, and no call now
    trip(db, 'o1', T0 - 29 * H, 'ollama-cloud', '', 0.5)             # calls then and now, never a meter
    trip(db, 'o2', T0 + H, 'ollama-cloud', '', 0.5)
    trip(db, 'x1', T0 + H, 'xai', 'main', 1.0)                       # Grok is called now and has no reading in the edge's day
    trip(db, 'a1', T0 - 60 * H, 'anthropic', 'personal', 2.0)        # two days before any Claude reading: one pill for the family
    db.commit()
    edge, early, long = burn(path), burn(path, EARLY), burn(path, (EDGE - 4 * 86400, EDGE))
    assert (edge['asOf'], edge['edge'], early['asOf'], early['edge'], long['edge']) == (EDGE, EDGE, T0 - 28 * H, EDGE, EDGE)
    week = {'id': 'weekly', 'label': 'weekly', 'seconds': 604800, 'unit': 'percent', 'limit': 100.0, 'model': None, 'estimated': False}
    assert pill(edge, 'claude:personal')['now'] == {'windows': [{**week, 'at': EDGE, 'used': 5, 'resetsAt': T0 + 158 * H, 'stale': False}]}
    assert pill(edge, 'openrouter')['now'] == {'balance': {'id': 'credits', 'label': 'prepaid credit', 'kind': 'prepaid', 'at': EDGE - 300, 'remaining': 42.5, 'stale': False}}
    for p in edge['pills']:                                          # a view ending at the edge: its own newest readings
        assert [(w['at'], w['used'], w['resetsAt'], w['stale']) for w in p['now'].get('windows', [])] == [
            tuple(w['reading'][k] for k in ('at', 'used', 'resetsAt', 'stale')) for w in p['windows'] if EDGE - w['reading']['at'] <= 86400], p['key']
    then = pill(early, 'claude:personal')
    assert then['windows'][0]['reading'] == {'at': T0 - 28 * H - 300, 'used': 62, 'resetsAt': T0 - 10 * H, 'stale': False}   # the view's own end
    assert pill(early, 'openrouter')['balance']['reading']['remaining'] == 95.0 and pill(early, 'kimi')['windows'][0]['reading']['used'] == 50.5
    for view in (early, long):                                       # the same line under the pill in every view
        for key in ('claude:personal', 'claude:personal/fable', 'openrouter', 'kimi', 'grok', 'go'):
            assert pill(view, key)['now'] == pill(edge, key)['now'], key
    assert pill(early, 'claude:personal/fable')['now']['windows'][0]['used'] == 7 and pill(early, 'claude:personal/fable')['now']['windows'][0]['model'] == 'Fable'
    assert [(w['id'], w['at'], w['used'], w['stale']) for w in pill(edge, 'kimi')['now']['windows']] == [('monthly', EDGE - 5 * H, 51.25, True)]   # old: it says how old
    go = pill(early, 'go')                                           # without a meter in that view, read at the edge: the estimate, said as one
    assert go['noMeter'] == {'since': None} and go['windows'] == [] and [(w['id'], w['used'], w['estimated'], w['stale']) for w in go['now']['windows']] == [('weekly', 2.4, True, False)]
    grok = pill(early, 'grok')                                       # not read in the edge's day: since when, never that old percent
    assert grok['windows'][0]['reading']['at'] == T0 - 29 * H and grok['now'] == {'since': T0 - 24 * H}
    assert pill(long, 'grok')['windows'][0]['reading'] == {'at': T0 - 24 * H, 'used': 16, 'resetsAt': T0 + 80 * H, 'stale': True}   # a long view holds the reading itself
    assert 'noMeter' in pill(burn(path, (EDGE - 900, EDGE)), 'grok') and pill(burn(path, (EDGE - 900, EDGE)), 'grok')['now'] == {'since': T0 - 24 * H}
    assert pill(early, 'cmdcode')['now'] == {'since': None} and pill(early, 'ollama')['now'] == {'since': None}   # no meter then, none now
    assert 'cmdcode' not in [p['key'] for p in edge['pills']] and pill(edge, 'ollama')['now'] == {'since': None}
    older = burn(path, (T0 - 62 * H, T0 - 58 * H))                   # before any Claude reading: the family is one pill there, three logins' now
    assert pill(older, 'claude')['noMeter'] == {'since': None} and pill(older, 'claude')['now'] == {'split': ['Claude personal', 'Fable personal']}
    meter(db, 'claude', 'personal', 'weekly', [(EDGE + 60, 99)], **login)            # a reading past the edge is never used
    meter(db, 'grok', 'main', 'weekly', [(EDGE + 60, 99)], resets=T0 + 80 * H)
    db.commit()
    assert burn(path, EARLY) == early and burn(path) == edge
    tokens = owner(path)                                             # the edge's own pills are read once per build and shared
    body = {'schemaVersion': 1, 'bucket': 900, 'burn': True}
    one, two = (tokens.answer({**body, 'from': f, 'to': t})[1]['burn'] for f, t in (EARLY, (T0 - 20 * H, T0 - 19 * H)))
    assert len(tokens.cache.burns) == 3 and pill(one, 'claude:personal')['now'] is pill(two, 'claude:personal')['now']
    kept = next(b for b in tokens.cache.burns.values() if b['asOf'] == EDGE)
    assert pill(kept, 'claude:personal')['now'] is pill(one, 'claude:personal')['now'] and tokens.answer({**body, 'from': T0, 'to': EDGE})[1]['burn']['edge'] == EDGE


def test_the_burn_is_kept_while_a_build_stands_and_an_answer_without_it_is_as_it_was(ledger):
    with closing(sqlite3.connect(ledger)) as db:
        usage_db_quota._ensure_schema(db)
        meter(db, 'claude', 'personal', 'weekly', [(T0 + n * 300, 10 + n // 3) for n in range(37)], resets=T0 + 100 * H, origin='enrolled')
        db.commit()
    plain, burning = ask(ledger, ALL), ask(ledger, ALL, burn=True)
    assert 'burn' not in plain and {k: v for k, v in burning.items() if k != 'burn'} == plain
    assert json.dumps(plain, sort_keys=True) == json.dumps({k: v for k, v in burning.items() if k != 'burn'}, sort_keys=True)
    tokens = owner(ledger)
    one, two = tokens.answer({**BODY, 'burn': True})[1], tokens.answer({**BODY, 'burn': True, 'groupBy': ['kind']})[1]
    assert two['cacheHit'] is False and one['burn'] is two['burn'] and len(tokens.cache.burns) == 1     # another split, the same grid: reused
    assert 'burn' not in tokens.answer(BODY)[1] and tokens.answer({**BODY, 'burn': True})[1]['cacheHit'] is True
    with closing(sqlite3.connect(ledger)) as db:
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (2, ?, ?, ?, ?)', (T0 + 4 * H, T0 + 4 * H + 30, T0, T0 + 4 * H))
        db.commit()
    later = tokens.answer({**BODY, 'burn': True})[1]
    assert later['burn'] is not one['burn'] and later['burn']['asOf'] == T0 + 3 * H and later['burn']['edge'] == T0 + 4 * H
    assert len(tokens.cache.burns) == 2                             # the view now ends before the edge: its own burn, and the edge's for `now`
    with closing(sqlite3.connect(ledger)) as db:                    # a ledger without the meter table: every family a pill without a meter
        db.execute('DROP TABLE quota_readings')
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (3, ?, ?, ?, ?)', (T0 + 5 * H, T0 + 5 * H + 30, T0, T0 + 5 * H))
        db.commit()
    bare = ask(ledger, ALL, burn=True)['burn']
    assert bare['pills'] and all(p['windows'] == [] and p['noMeter'] == {'since': None} for p in bare['pills'])


# ------------------------------------------------------------------------------------------------ the browser's burn fixture

def add_meters(path):
    """Meter readings for the synthetic ledger, every five minutes from 26 hours before T0 to its end: logins that burn
    fast, one near its reset, idle ones, a merged pair of labels, a five-hour window that expires, a balance with a
    top-up, a meter moving with none of our calls, one gone stale, and a subscription with no reading in the span."""
    grid = [T0 - 26 * H + n * 300 for n in range(29 * 12 + 1)]

    def sampled(changes, keep=lambda at: True):
        return [(at, [value for since, value in changes if since <= at][-1]) for at in grid if keep(at)]
    start = T0 - 26 * H
    with closing(sqlite3.connect(path)) as db:
        usage_db_quota._ensure_schema(db)
        week = dict(resets=T0 + 96 * H, origin='enrolled')
        meter(db, 'claude', 'personal', 'weekly', sampled([(start, 18), (T0 - 5 * H, 19), (T0 - 4 * H, 20)] + [(T0 + 600 * n, 20 + n) for n in range(1, 7)]
                                                           + [(T0 + 2 * H + 1800, 27)]), **week)
        meter(db, 'claude', 'personal', 'weekly:fable', sampled([(start, 3), (T0 + 300, 4), (T0 + 3 * H, 5)]), model='Fable', scope='model', **week)
        meter(db, 'claude', 'work', 'weekly', sampled([(start, 5)]), resets=T0 + 48 * H, origin='enrolled')
        meter(db, 'chatgpt', 'work', 'weekly', sampled([(start, 40), (T0 + 2400, 41), (T0 + H + 2700, 43)]), resets=T0 + 6 * H, origin='enrolled')
        meter(db, 'zai', 'main', 'weekly', sampled([(start, 26.40), (T0 + 1500, 26.41)], lambda at: at % 600 == 0), resets=T0 + 90 * H, source='cache:zai:main')
        meter(db, 'zai', 'default', 'weekly', sampled([(start, 26.40), (T0 + 1500, 26.41)], lambda at: at % 600), resets=T0 + 90 * H, origin='discovered')
        meter(db, 'zai', 'default', '5h', sampled([(start, 3.00), (T0 + 1500, 3.05), (T0 + 2 * H + 300, 0.0)], lambda at: at >= T0 - 3 * H),
              resets=lambda at: T0 + 2 * H if at <= T0 + 2 * H else T0 + 7 * H, origin='discovered', seconds=18000)
        meter(db, 'openrouter', 'default', 'balance:credits', sampled([(start, 300.0), (T0 + H + 3000, 299.99), (T0 + 2 * H, 298.5), (T0 + 2 * H + 1800, 400.0)]), origin='discovered')
        meter(db, 'kimi', 'main', 'monthly', sampled([(start, 51.0)] + [(T0 + 1800 * n, round(51.0 + 0.3 * n, 2)) for n in range(1, 7)]), resets=T0 + 312 * H, seconds=None)
        meter(db, 'kimi', 'main', 'monthly:code', sampled([(start, 51.0)]), resets=T0 + 312 * H, seconds=None, scope='product')
        meter(db, 'grok', 'main', 'weekly', sampled([(start, 13)], lambda at: at <= T0 + H), resets=T0 + 80 * H, resolution=1)
        meter(db, 'grok', 'main', 'weekly', sampled([(start, 13)], lambda at: at > T0 + H), resets=T0 + 80 * H, resolution=1, status='stale')
        meter(db, 'ledger', 'go', 'weekly', [(T0 - 72 * H, 0.45)], resets=T0 + 100 * H, sources=['opencode-go'])
        db.commit()
    return path


def test_the_browser_burn_fixture_is_this_modules_own_answers(ledger, monkeypatch):
    """tests/tokens-view.html paints the ribbon, the shade and the strip from these: pane_tokens' own answers for the
    synthetic ledger with add_meters' readings, never hand-made. OC_WRITE_TOKENS_FIXTURE=1 writes the file again."""
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, families: {f: r for f, r in RATES.items() if f in families})
    add_meters(ledger)
    day, fine = ask(ledger, ALL, bucket=900, burn=True), ask(ledger, ALL, burn=True)
    assert fine['bucket']['seconds'] == 30 and fine['burn'] == day['burn']               # the burn is the grid's, whatever the bars' bucket
    wide = ask(ledger, (T0 + 3 * H - 9 * 86400, T0 + 3 * H), burn=True)
    assert (day['burn']['cell'], wide['burn']['cell'], wide['burn']['lead']) == (900, 3600, 24)
    keys = [p['key'] for p in day['burn']['pills']]
    assert keys == ['claude:personal', 'claude:personal/fable', 'claude:work', 'chatgpt:work', 'kimi', 'glm', 'grok', 'openrouter', 'go']
    by = {p['key']: p for p in day['burn']['pills']}
    assert by['go']['noMeter'] == {'since': T0 - 72 * H} and by['grok']['windows'][0]['reading']['stale'] is True
    assert [w['id'] for w in by['glm']['windows']] == ['5h', 'weekly'] and len(by['glm']['windows'][0]['periods']) == 2
    assert by['glm']['labels'] == ['default', 'main'] and len(by['openrouter']['balance']['periods']) == 2
    assert day['burn']['unmatched'] == [{'provider': 'openai', 'account': 'work', 'trips': 0, 'usd': 0.0}][:0]   # every login's calls carry its label here
    assert day['burn']['edge'] == wide['burn']['edge'] == T0 + 3 * H             # the line under each pill: the meter at the edge,
    assert {p['key']: p['now'] for p in wide['burn']['pills']} == {p['key']: p['now'] for p in day['burn']['pills']}   # the same in both views
    assert by['go']['now'] == {'since': T0 - 72 * H} and by['openrouter']['now']['balance']['remaining'] == 400.0
    assert [(w['id'], w['used'], w['stale']) for w in by['grok']['now']['windows']] == [('weekly', 13, True)]         # read two hours before the edge
    assert [w['id'] for w in by['glm']['now']['windows']] == ['5h', 'weekly'] and by['kimi']['now']['windows'][0]['resetsAt'] == T0 + 312 * H
    answers = json.loads(json.dumps({'day': day, 'wide': wide}))
    if os.environ.get('OC_WRITE_TOKENS_FIXTURE'):
        BURN_FIXTURE.write_text(json.dumps(answers, sort_keys=True, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    assert json.loads(BURN_FIXTURE.read_text(encoding='utf-8')) == answers


# ------------------------------------------------------------------------------------------------ the Running list's gauges

GAUGES_FIXTURE = FIXTURE.with_name('gauges.json')
D = 86400.0
INBOX19, INBOX18, ALLOC, HELPJOB, QUIET, ANCIENT = 'ses_inbox19', 'ses_inbox18', 'cc-alloc13', 'ses_helpjob', 'cc-quiet', 'cc-ancient'
OLD_PROGRAM, ANCIENT_PROGRAM = '[ap:OLDPRG]', '[ap:ANCNTP]'
# (id, root, program kind, seat role, stamp row, title): what a Running list holds beside programs
RUNNING_SESSIONS = [
    (INBOX19, 'job:manager-label:255:[ap:INBX19]', 'job', 'inbox agent', 'MGR_TOOL.inbox', '▸ ⚡ quick worker · Inbox-019'),
    (INBOX18, 'job:manager-label:255:[ap:INBX18]', 'job', 'inbox agent', 'MGR_TOOL.inbox', '▸ ⚡ quick worker · Inbox-018'),
    (ALLOC, 'job:manager-label:255:[ap:ALLC13]', 'job', 'allocator', 'MGR_TOOL.allocator', '▸ ⚡ quick worker · Allocator-013'),
    (HELPJOB, 'job:manager-label:255:[ap:HLPJOB]', 'job', 'helper', 'HELPER.Implementer', '▸ ⚡ quick helper · [ap:HLPJOB] · helper · a sweep'),
    (QUIET, 'job:manager-label:255:[ap:QUIETJ]', 'job', 'quick worker', None, '▸ ⚡ quick worker · a job gone quiet'),
    (ANCIENT, 'job:manager-label:200:[ap:ANCNTJ]', 'job', 'quick worker', None, '▸ ⚡ quick worker · long ago'),
    ('oldcond', OLD_PROGRAM, 'program', 'Conductor', 'CONDUCTOR', f'{OLD_PROGRAM}-001 · PROGRAM · two days ago'),
    ('ancientcond', ANCIENT_PROGRAM, 'program', 'Conductor', 'CONDUCTOR', f'{ANCIENT_PROGRAM}-001 · PROGRAM · twenty days ago'),
]
# (id, session, timestamp): each a Claude round trip, numbered after CALLS for its tokens
RUNNING_CALLS = [
    ('k1', INBOX19, T0 + 1800), ('k2', INBOX19, T0 + 2 * H + 1800), ('k3', INBOX18, T0 - 2 * H), ('k4', INBOX18, T0 + 700),
    ('k5', ALLOC, T0 + H + 1900), ('k6', HELPJOB, T0 + H + 400), ('k7', HELPJOB, T0 + 2 * H + 2500),
    ('k8', QUIET, T0 - 30 * H), ('k9', ANCIENT, T0 - 10 * D), ('k10', 'oldcond', T0 - 2 * D), ('k11', 'ancientcond', T0 - 20 * D),
]
RUNNING_AT = {cid: (len(CALLS) + n, sid, at) for n, (cid, sid, at) in enumerate(RUNNING_CALLS)}


def add_running(path):
    """What a Running list shows beside the two programs: two inbox agents and an allocator (standing agents, each its own
    quick worker), a quick job's helper, a job with no round trip since 30 hours before the window, another ten days
    ago, and two programs last heard two and twenty days ago. Labelled and bounded again, as a build does."""
    db = connect(path)
    for sid, root, kind, role, row, title in RUNNING_SESSIONS:
        db.execute('INSERT OR IGNORE INTO programs(id, name, kind) VALUES (?,?,?)', (root, title, kind))
        db.execute('INSERT INTO sessions(id, backend, program_root, conductor_number, seat_role, stamp_row, parent_session, title, '
                   'metadata, model) VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (sid, 'opencode' if sid.startswith('ses_') else 'claude', root, 1 if role == 'Conductor' else None, role, row, None,
                    title, '{}', 'claude-opus-5-5'))
    for cid, (index, sid, at) in RUNNING_AT.items():
        fresh, read, write, output = tokens_of(index)
        db.execute('INSERT INTO calls(id, session_id, timestamp, provider, model, thinking_level, billing_account, input_uncached, '
                   'cache_read, cache_write, output, reasoning, context_tokens, tool_count, usage_known, api_proxy_usd, model_start, '
                   'model_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (cid, sid, at, 'anthropic', 'claude-opus-5-5', 'max', 'personal', fresh, read, write, output, None,
                    fresh + read + write, 1, 1, 0.25, at - 5, at + 2))
    update_session_bounds(db)
    usage_db_lines.label_lines(db)
    db.commit()
    db.close()
    return path


def running_tokens(*cids):
    return sum(sum(tokens_of(RUNNING_AT[cid][0])) for cid in cids)


def gauges(path, last=3 * H, bucket=3600, **body):
    return pane_tokens.read({'schemaVersion': 1, 'last': last, 'bucket': bucket, 'gauges': True, **body}, path)


def test_gauges_are_the_views_own_fold_by_program_and_seat_role_given_whole(ledger):
    """One answer for every gauge: each program's and lane's tokens, by seat role and by bucket, are the Tokens view's own
    for the same window (its rows, its pivot's cells and its timeline's series)."""
    add_running(ledger)
    answer = gauges(ledger)
    view = pane_tokens.read({'schemaVersion': 1, 'last': 3 * H, 'bucket': 3600, 'groupBy': ['program', 'role'], 'top': 40}, ledger)
    g, count = answer['gauges'], answer['bucket']['count']
    assert answer['window'] == view['window'] and answer['bucket'] == view['bucket'] and answer['asOf'] == view['asOf'] == T0 + 3 * H
    assert answer['builtAt'] == view['builtAt'] and answer['buildSeconds'] == view['buildSeconds'] and g['measure'] == 'tokens'
    rows = {row['key']: row for row in view['rows']}
    assert set(g['programs']) == set(rows) and FULL in rows and 'lane:inbox' in rows
    for key, program in g['programs'].items():
        assert (program['tokens'], program['trips']) == (rows[key]['tokens'], rows[key]['trips']), key
        assert sum(cell[2] for cell in program['cells']) == program['tokens'] and program['cells'] == sorted(program['cells'])
        assert all(0 <= cell[0] < count and cell[2] > 0 for cell in program['cells'])
        assert program['lane'] is key.startswith('lane:') and (program['label'] is None) is not program['lane']
    assert g['total'] == {'tokens': view['totals']['tokens'], 'trips': view['totals']['trips'], 'sessions': view['totals']['sessions']}
    names = [role['key'] for role in g['roles']]
    assert names == [column['key'] for column in view['pivot']['columns']]          # largest first, as the view orders them
    assert [role['tokens'] for role in g['roles']] == [column['tokens'] for column in view['pivot']['columns']]
    assert {role['key']: role['tag'] for role in g['roles']}['unknown'] == 'missing' and {'Conductor', 'implementer', 'helper', 'inbox agent', 'allocator'} <= set(names)
    by_role, by_bucket = {}, {key: [0] * count for key in g['programs']}
    for key, program in g['programs'].items():
        for bucket, role, tokens in program['cells']:
            by_role[key, names[role]] = by_role.get((key, names[role]), 0) + tokens
            by_bucket[key][bucket] += tokens
    assert by_role == {(cell['row'], cell['column']): cell['tokens'] for cell in view['pivot']['cells'] if cell['tokens']}
    for series in view['series']:
        values = series['values']
        assert by_bucket[series['key']] == [sum(values[name][i] for name in ('fresh', 'cacheRead', 'cacheWrite', 'output', 'reasoning'))
                                            for i in range(count)], series['key']
    assert g['programs'][FULL]['usageUnknown'] == 1                      # the round trip of unknown usage is counted, never a token
    by_model = pane_tokens.read({'schemaVersion': 1, 'last': 3 * H, 'bucket': 3600, 'groupBy': ['program', 'model'], 'top': 40}, ledger)
    models = [model['key'] for model in g['models']]       # every model in the window, largest first, as the view orders them
    assert models == [column['key'] for column in by_model['pivot']['columns']] and {'claude-opus-5-5', 'gpt-6.2-sol', 'deepseek-v4.1-flash'} <= set(models)
    split = {}
    for key, program in g['programs'].items():             # each role's tokens split exactly into the models that spent them
        assert program['models'] == sorted(program['models']) and all(part[2] > 0 for part in program['models'])
        assert {part[0] for part in program['models']} == {cell[1] for cell in program['cells']}, key
        for role in {cell[1] for cell in program['cells']}:
            assert sum(p[2] for p in program['models'] if p[0] == role) == sum(c[2] for c in program['cells'] if c[1] == role), (key, names[role])
        for _, model, tokens in program['models']:
            split[key, models[model]] = split.get((key, models[model]), 0) + tokens
    assert split == {(cell['row'], cell['column']): cell['tokens'] for cell in by_model['pivot']['cells'] if cell['tokens'] and cell['row'] in g['programs']}


def test_gauges_give_the_sessions_outside_a_program_one_by_one_with_the_ledgers_own_key(ledger):
    """A Running entry that is a session tree (a quick worker with its helpers, a fork) is matched by its sessions: the
    answer lists every session outside a program of its own, and only those; a standing agent's lane is named."""
    add_running(ledger)
    g = gauges(ledger)['gauges']
    names = [role['key'] for role in g['roles']]
    assert set(g['sessions']) == {'mgr', 'cc-fork1', 'job', 'boom', 'tap', 'ghost', INBOX19, INBOX18, ALLOC, HELPJOB}
    assert not {'cond', 'impl21', 'qcond', 'qw', QUIET, ANCIENT} & set(g['sessions'])     # a program's own sessions are its program's
    for sid, session in g['sessions'].items():
        assert sum(cell[1] for cell in session['cells']) == session['tokens'] > 0 and session['cells'] == sorted(session['cells'])
        assert sum(part[1] for part in session['models']) == session['tokens'] and session['models'] == sorted(session['models'])
    by = {sid: (session['program'], session['via'], names[session['role']]) for sid, session in g['sessions'].items()}
    assert by[INBOX19] == by[INBOX18] == ('lane:inbox', None, 'inbox agent') and by[ALLOC] == ('lane:allocator', None, 'allocator')
    assert by[HELPJOB] == ('lane:unattributed', None, 'helper') and by['job'] == ('lane:unattributed', None, 'quick worker')
    assert by['cc-fork1'] == (QUICK, 'forklift', 'fork / forklift') and by['mgr'] == ('lane:managers', None, 'Manager')
    assert by['ghost'] == ('lane:unattributed', None, 'unknown')                         # round trips with no session row at all
    assert g['standing'] == {'lane:allocator': 'Allocator agent', 'lane:inbox': 'Inbox agent'}
    assert 'claude-fable-5-2' in {g['models'][part[0]]['key'] for part in g['sessions']['mgr']['models']}   # the Manager's own model
    assert g['sessions'][INBOX19]['tokens'] == running_tokens('k1', 'k2') and g['sessions'][INBOX19]['cells'] == [
        [0, running_tokens('k1')], [2, running_tokens('k2')]]
    assert g['programs']['lane:inbox']['tokens'] == running_tokens('k1', 'k2', 'k4') and g['programs']['lane:inbox']['label'] == 'Inbox agent'
    fork = expected_tokens(members(ALL, lambda sid: sid == 'cc-fork1'))
    assert g['sessions']['cc-fork1']['tokens'] == fork                                   # the forklift's own tokens, session by session
    assert g['programs'][QUICK]['tokens'] == expected_tokens(members(ALL, lambda sid: sid in ('qcond', 'qw', 'cc-fork1')))   # and in the program it launched


def test_gauges_tell_no_tokens_in_the_range_from_what_the_ledger_does_not_hold(ledger):
    """known: the recent keys without a round trip in this window, each with its newest one. A key in neither place has
    no round trip in the ledger since the cut (seven days for a program or lane, three for an outside session)."""
    add_running(ledger)
    g = gauges(ledger)['gauges']
    known = g['known']
    assert (known['programDays'], known['sessionDays'], known['olderPrograms']) == (7, 3, 0)
    assert known['programs'] == {OLD_PROGRAM: int(T0 - 2 * D)} and ANCIENT_PROGRAM not in g['programs']
    assert known['sessions'] == {QUIET: [int(T0 - 30 * H), 'lane:unattributed']} and ANCIENT not in g['sessions']
    hour = gauges(ledger, last=H, bucket=300)['gauges']                                  # the window's last hour only
    assert set(hour['programs']) == {FULL, QUICK, 'lane:managers', 'lane:unattributed', 'lane:inbox'}
    assert hour['known']['programs'] == {OLD_PROGRAM: int(T0 - 2 * D), 'lane:allocator': int(T0 + H + 1900)}
    assert hour['known']['sessions'][ALLOC] == [int(T0 + H + 1900), 'lane:allocator'] and hour['known']['sessions']['cc-fork1'] == [int(T0 + 50), QUICK]
    assert set(hour['sessions']) == {'mgr', 'tap', INBOX19, HELPJOB} and INBOX18 in hour['known']['sessions']
    month = gauges(ledger, last=30 * D, bucket=86400)                                    # a long range stays a small answer
    wide = month['gauges']
    assert month['bucket']['count'] == 31 and wide['known'] == {'programs': {}, 'sessions': {}, 'programDays': 7, 'sessionDays': 3, 'olderPrograms': 1}
    assert OLD_PROGRAM in wide['programs'] and ANCIENT_PROGRAM not in wide['programs']   # nothing of it in the last seven days: it cannot be running
    assert QUIET in wide['sessions'] and ANCIENT not in wide['sessions']
    assert wide['total']['tokens'] > sum(program['tokens'] for program in wide['programs'].values())   # the window's own total stays whole


def test_standing_lanes_are_the_registered_held_roles(ledger, monkeypatch):
    """gauges.standing is usage_db_sources.standing_roles() through lane_title: the declarations file, never the frozen
    pre-cutover socket map and never a title. A new held role appears with no code change here."""
    assert gauges(ledger)['gauges']['standing'] == {'lane:allocator': 'Allocator agent', 'lane:inbox': 'Inbox agent'}

    class Held:
        title, how, row = 'Memory', 'held', 'MGR_TOOL.memory'

    monkeypatch.setattr(usage_db_sources, 'standing_roles', lambda: {})
    assert gauges(ledger)['gauges']['standing'] == {}                     # the legacy STANDING_ROOTS sockets are not a source
    monkeypatch.setattr(usage_db_sources, 'standing_roles', lambda: {'memory': Held()})
    assert gauges(ledger)['gauges']['standing'] == {'lane:memory': 'Memory agent'}


def test_gauges_take_a_window_and_a_bucket_only_and_are_kept_by_build_like_any_answer(ledger, pane):
    for body in ({'groupBy': ['kind']}, {'programs': 'quick'}, {'burn': True}, {'mode': 'window'}, {'measure': 'tokens'}, {'top': 3}):
        with pytest.raises(pane_tokens.TokensError) as refused:
            pane_tokens.plan({'schemaVersion': 1, 'last': 3600, 'gauges': True, **body})
        assert refused.value.code == 400 and 'gauges takes a window and a bucket only' in str(refused.value)
    for bad in (1, 'yes', None):
        with pytest.raises(pane_tokens.TokensError):
            pane_tokens.plan({'schemaVersion': 1, 'last': 3600, 'gauges': bad})
    plain, asked = pane_tokens.plan({'schemaVersion': 1, 'last': 3600}), pane_tokens.plan({'schemaVersion': 1, 'last': 3600, 'gauges': True})
    assert plain['gauges'] is False and asked['gauges'] is True and plain['key'] != asked['key']
    before = hashlib.sha256(ledger.read_bytes()).hexdigest()
    body = {'schemaVersion': 1, 'last': 3 * H, 'bucket': 3600, 'gauges': True}
    tokens = owner(ledger)
    code, first = tokens.answer(body)
    assert code == 200 and first['cacheHit'] is False and first['status'] == 'ok' and 'series' not in first and 'rows' not in first
    assert tokens.answer(dict(body))[1]['cacheHit'] is True and tokens.reads == 1
    assert tokens.answer({**body, 'bucket': 900})[1]['bucket']['count'] == 12 and tokens.reads == 2
    assert tokens.answer(BODY)[1]['totals']['trips'] == N_ALL and tokens.reads == 3      # a view beside it is as it always was
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == before
    code, _, payload = request(pane, body)                                              # through the route, behind its guard
    assert code == 200 and payload['gauges']['programs'][FULL]['tokens'] == first['gauges']['programs'][FULL]['tokens']
    assert request(pane, body, headers=[('Origin', 'http://foreign.invalid')])[0] == 403
    code, _, payload = request(pane, {**body, 'filters': {'kind': ['audit']}})
    assert code == 400 and 'gauges takes a window and a bucket only' in payload['error']


def test_the_browser_gauges_fixture_is_this_modules_own_answers(ledger):
    """tests/running-gauges.html and running-gauges.test.cjs draw from these: pane_tokens' own gauges answers for the
    synthetic ledger with add_running's sessions, one per range the list offers, and the day's again after another build.
    OC_WRITE_TOKENS_FIXTURE=1 writes the file again."""
    add_running(ledger)
    ranges = {'1h': (H, 300), '6h': (6 * H, 900), '24h': (D, 3600), '7d': (7 * D, 21600), '30d': (30 * D, 86400)}
    answers = {name: gauges(ledger, last=last, bucket=bucket) for name, (last, bucket) in ranges.items()}
    assert [answers[name]['bucket']['count'] for name in ranges] == [12, 24, 24, 28, 31]
    with closing(sqlite3.connect(ledger)) as db:                  # another build lands: one more round trip of the full program's Conductor
        db.execute("INSERT INTO calls(id, session_id, timestamp, provider, model, input_uncached, cache_read, cache_write, output, usage_known, "
                   "model_start, model_end) VALUES ('later', 'cond', ?, 'anthropic', 'claude-opus-5-5', 500, 900000, 4000, 700, 1, ?, ?)",
                   (T0 + 3 * H + 600, T0 + 3 * H + 590, T0 + 3 * H + 602))
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (2, ?, ?, ?, ?)',
                   (T0 + 3 * H + 900, T0 + 3 * H + 930, T0, T0 + 3 * H + 900))
        db.commit()
    answers['24h-next'] = gauges(ledger, last=D, bucket=3600)
    assert answers['24h-next']['asOf'] == T0 + 3 * H + 900 and answers['24h-next']['gauges']['programs'][FULL]['tokens'] == answers['24h']['gauges']['programs'][FULL]['tokens'] + 905200
    answers = json.loads(json.dumps(answers))
    if os.environ.get('OC_WRITE_TOKENS_FIXTURE'):
        GAUGES_FIXTURE.write_text(json.dumps(answers, sort_keys=True, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    assert json.loads(GAUGES_FIXTURE.read_text(encoding='utf-8')) == answers


# ------------------------------------------------------------------------------------------------ a finished program's ranges

# The Running list's finished entries carry when each program stopped (endedAt), and a gauge for one asks for the fixed
# window [endedAt - range, endedAt] with the range's bucket, never for a window ending at the build's asOf. FULL stopped
# at T0 + 2 H and QUICK an hour earlier; both stopped well before the build's edge (T0 + 3 H).
FINISHED_ENDS = {'full': (FULL, T0 + 2 * H), 'quick': (QUICK, T0 + H)}
GAUGE_RANGES = {'1h': (H, 300), '6h': (6 * H, 900), '24h': (D, 3600), '7d': (7 * D, 21600), '30d': (30 * D, 86400)}
PROGRAM_SESSIONS = {FULL: {'cond', 'impl21', 'help21', 'rem', 'impl24', 'ta', 'recon', 'odd'},
                    QUICK: {'qcond', 'qw', 'cc-fork1'}}
FINISHED_FIXTURE = FIXTURE.with_name('gauges-finished.json')


def gauge_calls(window):
    """The round trips the gauges fold counts in a window: the fixture's calls and add_running's."""
    return len(members(window)) + sum(1 for _cid, _sid, at in RUNNING_CALLS if window[0] <= at < window[1])


def finished_gauges(path, end, span, bucket):
    """One gauges answer for a finished program's range: the fixed window ending at its endedAt, never at asOf."""
    return ask(path, (end - span, end), bucket=bucket, gauges=True)


def test_finished_programs_gauges_end_at_their_ended_at_and_leave_later_calls_out(ledger):
    """A finished program's gauge is the exact window it names: from/to end at its endedAt rather than the build's asOf,
    the range's own bucket is kept, and round trips at or after that end are out although the ledger holds them."""
    add_running(ledger)
    ends = {key: end for key, (_program, end) in FINISHED_ENDS.items()}
    assert (ends['full'], ends['quick']) == (T0 + 2 * H, T0 + H) and ends['full'] != ends['quick']
    assert all(end < T0 + 3 * H for end in ends.values())                 # both stopped before the build's edge
    counts = {}
    for name, (span, bucket) in GAUGE_RANGES.items():
        for key, (program, end) in FINISHED_ENDS.items():
            window = (end - span, end)
            answer = finished_gauges(ledger, end, span, bucket)
            g = answer['gauges']
            assert (answer['window']['from'], answer['window']['to']) == window
            assert answer['window']['mode'] == 'window' and answer['window']['last'] is None
            assert answer['window']['to'] == end < answer['asOf'] == T0 + 3 * H       # the window, not the answer, is historical
            assert (answer['bucket']['seconds'], answer['bucket']['asked'], answer['bucket']['auto']) == (bucket, bucket, False)
            assert answer['bucket']['count'] > 0
            counts.setdefault(name, set()).add(answer['bucket']['count'])
            assert g['total']['trips'] == gauge_calls(window)     # no round trip from after the end, nor from before the start
            expected = members(window, lambda sid: sid in PROGRAM_SESSIONS[program])
            program_entry = g['programs'][program]
            assert (program_entry['tokens'], program_entry['trips']) == (expected_tokens(expected), len(expected))
            assert program_entry['usageUnknown'] == sum(1 for _index, call in expected if not call[4].get('known', 1))
            later = members((end, T0 + 3 * H), lambda sid: sid in PROGRAM_SESSIONS[program])
            assert later and program_entry['trips'] < len(expected) + len(later)   # a window run on to asOf would add them
            assert sum(role['tokens'] for role in g['roles']) == g['total']['tokens']
            assert sum(model['tokens'] for model in g['models']) == g['total']['tokens']
    assert [counts[name] for name in GAUGE_RANGES] == [{12}, {24}, {24}, {29}, {31}]


def test_finished_gauges_keep_the_views_role_and_model_totals(ledger):
    """The role and model totals of a finished program's fixed window are the Tokens view's own for that same window:
    every program's cells add up to its tokens, and each role's cells split exactly into the models that spent them."""
    add_running(ledger)
    for key, (program, end) in FINISHED_ENDS.items():
        window, span, bucket = (end - D, end), D, 3600
        answer = finished_gauges(ledger, end, span, bucket)
        g = answer['gauges']
        view = ask(ledger, window, bucket=bucket, groupBy=['program', 'role'], top=40)
        rows = {row['key']: row for row in view['rows']}
        assert set(g['programs']) == set(rows) and program in rows
        assert g['total'] == {'tokens': view['totals']['tokens'], 'trips': view['totals']['trips'],
                              'sessions': view['totals']['sessions']}
        names = [role['key'] for role in g['roles']]
        assert names == [column['key'] for column in view['pivot']['columns']]
        assert [role['tokens'] for role in g['roles']] == [column['tokens'] for column in view['pivot']['columns']]
        by_role = {}
        for program_key, block in g['programs'].items():
            assert (block['tokens'], block['trips']) == (rows[program_key]['tokens'], rows[program_key]['trips'])
            assert block['cells'] == sorted(block['cells'])
            for bucket_index, role, tokens in block['cells']:
                assert 0 <= bucket_index < answer['bucket']['count'] and 0 <= role < len(names) and tokens > 0
                by_role[program_key, names[role]] = by_role.get((program_key, names[role]), 0) + tokens
            assert sum(part[2] for part in block['models']) == block['tokens']
            for role in {cell[1] for cell in block['cells']}:
                assert (sum(part[2] for part in block['models'] if part[0] == role)
                        == sum(cell[2] for cell in block['cells'] if cell[1] == role))
        assert by_role == {(cell['row'], cell['column']): cell['tokens'] for cell in view['pivot']['cells'] if cell['tokens']}
        models_view = ask(ledger, window, bucket=bucket, groupBy=['program', 'model'], top=40)
        models = [model['key'] for model in g['models']]
        assert models == [column['key'] for column in models_view['pivot']['columns']]
        assert [model['tokens'] for model in g['models']] == [column['tokens'] for column in models_view['pivot']['columns']]
        split = {}
        for program_key, block in g['programs'].items():
            for role, model, tokens in block['models']:
                split[program_key, models[model]] = split.get((program_key, models[model]), 0) + tokens
        assert split == {(cell['row'], cell['column']): cell['tokens'] for cell in models_view['pivot']['cells']
                         if cell['tokens'] and cell['row'] in g['programs']}
        for sid, session in g['sessions'].items():
            assert sum(cell[1] for cell in session['cells']) == session['tokens'] == sum(part[1] for part in session['models'])


def test_fixed_gauges_windows_are_kept_apart_and_the_running_answer_is_unchanged(ledger):
    """Each fixed window is its own kept answer: the two programs' ranges are read once and reused by their exact from/to,
    the running request keeps its own answer, and asking for it again after them returns it unchanged."""
    add_running(ledger)
    tokens = owner(ledger)
    live_body = {'schemaVersion': 1, 'last': 3 * H, 'bucket': 3600, 'gauges': True}
    code, live = tokens.answer(live_body)
    assert code == 200 and live['cacheHit'] is False and tokens.reads == 1
    assert (live['window']['from'], live['window']['to'], live['window']['last']) == (T0, T0 + 3 * H, 3 * H)
    assert live['window']['to'] == live['asOf'] == T0 + 3 * H
    full_body = {'schemaVersion': 1, 'from': T0 + H, 'to': T0 + 2 * H, 'bucket': 300, 'gauges': True}
    quick_body = {'schemaVersion': 1, 'from': T0, 'to': T0 + H, 'bucket': 300, 'gauges': True}
    code, full = tokens.answer(full_body)
    assert code == 200 and full['cacheHit'] is False and tokens.reads == 2
    code, quick = tokens.answer(quick_body)
    assert code == 200 and quick['cacheHit'] is False and tokens.reads == 3
    assert full['window']['to'] == T0 + 2 * H and quick['window']['to'] == T0 + H
    assert full['asOf'] == quick['asOf'] == T0 + 3 * H and full['window'] != quick['window']
    assert tokens.answer(dict(full_body))[1]['cacheHit'] is True and tokens.reads == 3
    assert tokens.answer(dict(quick_body))[1]['cacheHit'] is True and tokens.reads == 3
    code, again = tokens.answer(dict(live_body))
    assert code == 200 and again['cacheHit'] is True and tokens.reads == 3
    assert again['window'] == live['window'] and again['gauges'] == live['gauges'] and again['asOf'] == live['asOf']
    assert again['gauges']['programs'][FULL]['tokens'] == expected_tokens(members(ALL, lambda sid: sid in PROGRAM_SESSIONS[FULL]))
    assert again['gauges']['total']['trips'] == gauge_calls(ALL)
    assert full['gauges']['programs'][FULL]['trips'] < again['gauges']['programs'][FULL]['trips']   # c4, c5, i3 and n2 come later
    assert quick['gauges']['programs'][QUICK]['trips'] < again['gauges']['programs'][QUICK]['trips']   # q2 and w1 come later


def test_the_browser_finished_gauges_fixture_is_this_modules_own_answers(ledger):
    """tests/running-gauges.test.cjs draws a finished program's ranges from this: pane_tokens' own gauges answers for the
    synthetic ledger with add_running's sessions, one set per program, each window ending at that program's endedAt, not
    at the build's asOf, and before another build lands. OC_WRITE_TOKENS_FIXTURE=1 writes the file again."""
    add_running(ledger)
    fixture = {key: {'program': program, 'end': end,
                     'answers': {name: finished_gauges(ledger, end, span, bucket)
                                 for name, (span, bucket) in GAUGE_RANGES.items()}}
               for key, (program, end) in FINISHED_ENDS.items()}
    assert (fixture['full']['end'], fixture['quick']['end']) == (T0 + 2 * H, T0 + H)
    assert all(answer['window']['to'] == entry['end'] < answer['asOf'] == T0 + 3 * H
               for entry in fixture.values() for answer in entry['answers'].values())
    assert fixture['full']['answers']['1h']['gauges']['programs'][FULL]['trips'] == 5     # i3, c4, c5 and n2 come later
    assert fixture['quick']['answers']['1h']['gauges']['programs'][QUICK]['trips'] == 1    # q2 and w1 come later
    fixture = json.loads(json.dumps(fixture))
    if os.environ.get('OC_WRITE_TOKENS_FIXTURE'):
        FINISHED_FIXTURE.write_text(json.dumps(fixture, sort_keys=True, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    assert json.loads(FINISHED_FIXTURE.read_text(encoding='utf-8')) == fixture
