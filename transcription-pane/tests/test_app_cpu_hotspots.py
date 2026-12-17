"""Per-request token reads over a private ledger, without retired follower or builder tests."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import time
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "scripts", ROOT / "transcription-pane"):
    sys.path.insert(0, str(path))

oc_view_usage = pytest.importorskip(
    "oc_view_usage", reason="Unit 9 telemetry and usage owner is not integrated at this base",
    exc_type=ImportError)
oc_view_find = pytest.importorskip(
    "oc_view_find", reason="Unit 9 CLI owner is not integrated at this base",
    exc_type=ImportError)
import pane_tokens
from usage_db_store import SCHEMA_VERSION, SCHEMA_VERSION_KEY, connect, state_put, update_session_bounds

def _build_realistic_ledger(path: Path, *, num_calls: int = 12_000, num_programs: int = 30):
    t0 = 1_800_000_000.0
    db = connect(path)
    for i in range(num_programs):
        handle = f'[ap:PRG{i:03d}]'
        db.execute('INSERT INTO programs(id, name, unit_kind) VALUES (?,?,?)', (handle, f'Program {i}', 'program'))
        for role, suffix in (('Conductor', 'c'), ('implementer', 'i'), ('helper', 'h')):
            sid = f'cc-{i:03d}-{suffix}'
            db.execute(
                'INSERT INTO sessions(id, backend, program_root, seat_role, title, model) VALUES (?,?,?,?,?,?)',
                (sid, 'claude', handle, role, f'{handle}-001 · {role}', 'claude-opus-5-5'),
            )
    # Spread calls across 14 days so 24h windows and 14 distinct finished windows all have realistic traffic.
    span = 14 * 86400.0
    providers = ('anthropic', 'openai', 'opencode-go')
    models = ('claude-opus-5-5', 'gpt-6.2-sol', 'deepseek-v4.1-flash')
    rows = []
    for n in range(num_calls):
        p_idx = n % num_programs
        suffix = ('c', 'i', 'h')[n % 3]
        sid = f'cc-{p_idx:03d}-{suffix}'
        at = t0 + (n / num_calls) * span
        prov = providers[n % 3]
        model = models[n % 3]
        rows.append((f'call-{n}', sid, at, prov, model, 'high', 'personal',
                     100, 10_000, 500, 200, 50, 10_600, 1, 1, 0.05, None, at - 5, at + 1))
    db.executemany(
        'INSERT INTO calls(id, session_id, timestamp, provider, model, thinking_level, billing_account, '
        'input_uncached, cache_read, cache_write, output, reasoning, context_tokens, tool_count, usage_known, '
        'api_proxy_usd, glm_credits, model_start, model_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        rows,
    )
    update_session_bounds(db)
    asof = t0 + span + 60.0
    db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (1, ?, ?, ?, ?)',
               (asof - 30, asof, t0, asof))
    state_put(db, SCHEMA_VERSION_KEY, SCHEMA_VERSION)      # a v7-shaped fixture, as the build stamps it
    db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
    db.commit()
    db.close()
    return path, t0, asof


def test_pane_tokens_reads_the_ledger_fresh_at_every_request(tmp_path):
    path, _t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=2000, num_programs=10)
    tokens = pane_tokens.PaneTokens(path=path)
    probe = {'schemaVersion': 1, 'last': 3600, 'bucket': 'auto', 'mode': 'window',
             'programs': 'all', 'groupBy': ['family'], 'measure': 'tokens', 'top': 1}
    code, first = tokens.answer(probe)
    assert code == 200 and first['cacheHit'] is False and tokens.reads == 1 and first['asOf'] == asof
    frontier_runs = []
    real = pane_tokens._frontier
    with patch.object(pane_tokens, '_frontier', side_effect=lambda conn: (frontier_runs.append(1), real(conn))[1]):
        code, again = tokens.answer(probe)
    assert code == 200 and again['cacheHit'] is False and again['asOf'] == asof and tokens.reads == 2
    assert frontier_runs == [1], 'a request reads its own frontier: nothing is kept between requests'
    assert not hasattr(tokens, '_conn') and not hasattr(tokens, 'kept') and not hasattr(tokens, 'cache')

    # A new build in the DB is visible to the very next request.
    new_asof = asof + 900.0
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO calls(id, session_id, timestamp, provider, model, input_uncached, output, usage_known) "
                   "VALUES ('fresh', 'cc-000-c', ?, 'anthropic', 'claude-opus-5-5', 500, 100, 1)", (new_asof - 10,))
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (2, ?, ?, ?, ?)',
                   (new_asof - 5, new_asof, asof, new_asof))
        db.commit()
    code, second = tokens.answer(probe)
    assert code == 200 and second['cacheHit'] is False and second['asOf'] == new_asof and tokens.reads == 3


def test_pane_tokens_frontier_point_rates_and_program_titles_are_per_request(tmp_path, monkeypatch):
    path, t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=4000, num_programs=15)

    # 1. _frontier matches full usage_totals max(last_call) identically.
    with closing(pane_tokens.open_ledger(path)) as conn:
        fast_frontier = pane_tokens._frontier(conn)
        full_max = conn.execute('SELECT max(last_call) FROM usage_totals').fetchone()[0]
        assert fast_frontier[3] == full_max

    # 2. Under v7 there is no point_rates lookup; spend projection and Room title resolution run fresh per request.
    assert not hasattr(oc_view_usage, 'point_rates')
    project_calls = []
    real_project = oc_view_usage._project
    def spy_project(buckets):
        project_calls.append(frozenset(buckets))
        return real_project(buckets)
    monkeypatch.setattr(oc_view_usage, '_project', spy_project)
    name_calls = []
    real_names = pane_tokens._names
    def spy_names(handles):
        name_calls.append(frozenset(handles))
        return real_names(handles)
    monkeypatch.setattr(pane_tokens, '_names', spy_names)

    # 3. Program titles come from Room at the request: no oc_view_find index, card or history ladder.
    tokens = pane_tokens.PaneTokens(path=path)
    with patch.object(oc_view_find, 'program_index', side_effect=AssertionError('program_index/meta.overview called!')):
        code1, a1 = tokens.answer({'schemaVersion': 1, 'last': 3600, 'groupBy': ['family']})
        after_first = len(project_calls)
        code2, a2 = tokens.answer({'schemaVersion': 1, 'last': 86400, 'groupBy': ['program']})
    assert code1 == 200 and code2 == 200
    assert a1['rates'] == {} and a2['rates'] == {}
    assert a1['windowTotals']['cost']['total']['points'] is None
    assert a1['windowTotals']['cost']['total']['api_proxy_usd'] > 0
    assert after_first > 0 and len(project_calls) > after_first, 'expected fresh _project calls on every request'
    assert len(name_calls) == 2, f'expected one _names call per request, got {len(name_calls)}'
    by_key = {row['key']: row['label'] for row in a2['rows']}
    # This fixture has no engine store: Room cannot title the handles, so they read not-known, never a second index.
    assert by_key['[ap:PRG000]'] == 'Title unavailable' and by_key['[ap:PRG001]'] == 'Title unavailable'
    assert not hasattr(pane_tokens, '_names_conn') and not hasattr(pane_tokens, 'NAMES_SECONDS')


def test_pane_tokens_gauges_burst_and_targeted_life_benchmark(tmp_path):
    """Realistic 12k-call fixture: 14 sequential finished gauges + a running gauge, each read fresh at its request."""
    path, t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=12_000, num_programs=30)

    # Verify targeted Directory.life matches full Directory.life identically.
    with closing(pane_tokens.open_ledger(path)) as conn:
        lib = pane_tokens._Lib()
        d_full = pane_tokens.Directory(conn, lib, asof)
        d_part = pane_tokens.Directory(conn, lib, asof)
        full_life = d_full.life(conn)
        subset = {'[ap:PRG000]', '[ap:PRG001]', '[ap:PRG002]'}
        part_life = d_part.life(conn, subset)
        for key in subset:
            assert part_life[key] == full_life[key]

    tokens = pane_tokens.PaneTokens(path=path)
    # Cold running gauges + 14 distinct historical finished-gauge windows (the live burst pattern).
    started = time.perf_counter()
    code, run_g = tokens.answer({'schemaVersion': 1, 'last': 86400, 'bucket': 3600, 'gauges': True})
    assert code == 200 and run_g['gauges']['total']['trips'] > 0
    for i in range(14):
        end = asof - (i + 1) * 21600
        code, fin_g = tokens.answer({'schemaVersion': 1, 'from': end - 86400, 'to': end, 'bucket': 3600, 'gauges': True})
        assert code == 200 and fin_g['gauges']['total']['trips'] > 0
    burst_ms = (time.perf_counter() - started) * 1000
    assert burst_ms < 15000.0, f'15 fresh gauges on 12k calls should complete, got {burst_ms:.1f} ms'
    print(f'15-gauge burst on 12k calls (each read at its request): {burst_ms:.1f} ms (avg {burst_ms / 15:.1f} ms/call)')
