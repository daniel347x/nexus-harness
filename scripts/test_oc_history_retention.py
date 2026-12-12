"""Bounded stdout and trim-enabled sole-writer plan retention, synthetic only."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import socket
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest
import history_trim as t
import oc_history as h

BASE_MS = 1_800_000_000_000


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch, _scratch_history_settings):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps({key: str(tmp_path / name) for key, name in (
        ('archive_path', 'history/archive.sqlite3'), ('export_dir', 'exports'),
        ('library_dir', 'library'), ('lock_dir', 'locks'), ('measure_dir', 'measure'))}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('OC_TELEMETRY_DIR', str(tmp_path / 'telemetry'))
    def forbidden(*args, **kwargs):
        raise AssertionError('no real transport or host in gate-b fixtures')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(h.oc_client, 'oc_request', forbidden)
    monkeypatch.setattr(h.oc_client, 'oc_raw', forbidden)
    monkeypatch.setattr(h, '_send_keep_plan', lambda plan: True, raising=False)


def settings(*, enabled=True, keep=3):
    return replace(h.oc_history_settings.load(), trim_enabled=enabled,
                   retention_rules_enabled=False, trim_plans_keep=keep)


def plan(number):
    return {'created_at': BASE_MS + number, 'programs': [{'sessions': [], 'note': 'unchanged é'}],
            'freestanding': [], 'source_failures': [], 'number': number}


def plan_name(number):
    stamp = datetime.fromtimestamp((BASE_MS + number) / 1000, timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    return f'prune-plan-{stamp}.json'


def seed(folder, numbers=range(6)):
    folder.mkdir(parents=True, exist_ok=True)
    for number in numbers:
        (folder / plan_name(number)).write_text(h.compact(plan(number)) + '\n')


def owned(folder):
    return sorted(p.name for p in folder.iterdir() if h.TRIM_PLAN_RE.fullmatch(p.name) and p.is_file())


def evidence_files(folder):
    files = {'history.log': b'diagnostics\n', 'history.log.1': b'old diagnostic\n',
             'history-operations.log': b'valuable old receipt\n',
             'history-operations-legacy.log.gz': gzip.compress(b'original mixed log\n'),
             'prune-plan-keep.json': b'unrelated', 'prune-plan-20270115T080000.000000Z.json.bak': b'not owned',
             '.prune-plan-20270115T080000.000000Z.json.tmp': b'not owned either'}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return files


def full_result(n=10, failed=False):
    return {'archived': 11, 'unchanged': 12, 'failed': int(failed), 'skipped': 2, 'duration_seconds': 1.25,
        'seal_units_updated': ['unit-a', 'unit-b'], 'failures': [], 'source_failures': [],
        'written': [f'key-{i}' for i in range(n)], 'programs': {f'P{i}': i for i in range(n)},
        'forks': [{'key': str(i)} for i in range(n)], 'metrics': {'host_calls': [{'ids': [str(i)]} for i in range(n)]},
        'exports': {'exported': [{'period': '2026-10'}, {'period': '2026-11'}], 'failures': []},
        'seals': {'cores': 4, 'sealed': 2, 'workflowy_reads': 8, 'workflowy_seconds': .25,
                  'fallbacks': ['ABC'], 'failures': [], 'duration_seconds': .5},
        'trim': {'plan': {'programs': [{'id': i} for i in range(n)]}, 'plan_path': '/synthetic/prune-plan.json',
                 'deleted': ['a'], 'skipped': ['b', 'c'], 'pending': [], 'waiting': ['d'],
                 'originals': [{'bytes': 17}, {'bytes': 19}], 'failures': [{'key': 'x', 'reason': 'failed'}] if failed else []}}


class ClosedConnection:
    def __init__(self):
        self.closed = False
    def close(self):
        self.closed = True


def fake_sweep(monkeypatch, result):
    con = ClosedConnection()
    monkeypatch.setattr(h, 'seed_missing', lambda *_: None)
    monkeypatch.setattr(h, 'open_archive', lambda *a, **k: con)
    monkeypatch.setattr(h, 'sweep', lambda *a: result)
    return con


@pytest.mark.parametrize('failed', [False, True])
def test_sweep_acknowledgement_identical_n10_n20000_and_full_exit_unchanged(monkeypatch, capsys, failed):
    outputs = []
    for n in (10, 20000):
        result = full_result(n, failed)
        before = deepcopy(result)
        con = fake_sweep(monkeypatch, result)
        assert h.main(['sweep']) == int(failed)
        raw = capsys.readouterr().out
        value = json.loads(raw)
        assert len(raw.encode()) <= 8 * 1024 and len(raw.splitlines()) == 1
        assert not {'written', 'programs', 'forks', 'metrics'} & value.keys()
        assert 'plan' not in value['trim']
        assert value['trim']['plan_path'] == result['trim']['plan_path']
        assert value['trim']['deleted'] == 1 and value['trim']['skipped'] == 2
        assert value['trim']['originals'] == 2 and value['trim']['originals_bytes'] == 36
        assert value['seal_units_updated'] == 2 and value['exports']['exported'] == 2
        assert value['seals']['fallbacks'] == 1
        assert result == before and result['trim']['plan']['programs'] == before['trim']['plan']['programs']
        assert con.closed
        outputs.append(raw)
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize('text', ['雪🧪' * 2000, '\0\n\\"\t' * 2000, '\ud800' * 2000])
def test_five_nested_failure_lists_have_full_counts_and_constant_serialized_bound(text):
    result = full_result(10, True)
    failure = {'reason': text, 'execution_ids': [text] * 207, 'payload': {'nested': [[text] * 200] * 4}}
    lists = [result['failures'], result['source_failures'], result['exports']['failures'],
             result['seals']['failures'], result['trim']['failures']]
    for values in lists:
        values[:] = [failure] * 27
    result['trim']['plan_path'] = text
    before = deepcopy(result)
    summary = h.sweep_summary(result)
    projected = [summary['failures'], summary['source_failures'], summary['exports']['failures'],
                 summary['seals']['failures'], summary['trim']['failures']]
    counts = [summary['failures_count'], summary['source_failures_count'], summary['exports']['failures_count'],
              summary['seals']['failures_count'], summary['trim']['failures_count']]
    assert counts == [27] * 5
    for items in projected:
        assert len(items) == 20
        for item in items:
            assert set(item) == {'reason', 'ids_count', 'ids'}
            assert item['ids_count'] == 207 and len(item['ids']) == 3
            assert len(item['reason']) <= 200
            assert len(h.compact(item['reason']).encode()) <= h.SWEEP_REASON_JSON_BYTES
            assert all(len(h.compact(i).encode()) <= h.SWEEP_ID_JSON_BYTES for i in item['ids'])
    assert len(h.compact(summary['trim']['plan_path']).encode()) <= h.SWEEP_PATH_JSON_BYTES
    assert len(h.compact(summary).encode()) <= h.SWEEP_SUMMARY_MAX_BYTES <= 40 * 1024
    assert result == before


def test_nontext_failure_fields_are_not_stringified_wholesale():
    values, count = h._sweep_failures([{'reason': {'secret': 'x' * 100000}, 'ids': [{'secret': ['x'] * 200}] * 205}])
    assert count == 1 and values == [{'reason': '<dict>', 'ids_count': 205, 'ids': ['<dict>'] * 3}]
    assert 'secret' not in h.compact(values)


def test_exit_uses_full_result_even_if_projected_failures_are_empty(monkeypatch, capsys):
    result = full_result(failed=True)
    fake_sweep(monkeypatch, result)
    monkeypatch.setattr(h, 'sweep_summary', lambda _: {'failed': 0, 'failures': []})
    assert h.main(['sweep']) == 1
    assert json.loads(capsys.readouterr().out) == {'failed': 0, 'failures': []}


def test_optional_sections_and_full_sweep_meta_return_stay_unchanged(monkeypatch):
    cfg = replace(settings(enabled=False), trim_enabled=True)
    con = h.open_archive(':memory:')
    data = full_result()
    trim = data.pop('trim')
    monkeypatch.setattr(h, 'archive', lambda *a, **k: data)
    monkeypatch.setattr(h, 'finish_archive_run', lambda *a, **k: None)
    monkeypatch.setattr(t, 'run', lambda *a, **k: trim)
    try:
        result = h.sweep(con, cfg, sources=object(), telemetry=object())
        before = deepcopy(result)
        meta = h.meta_get(con, 'last_sweep')
        assert json.loads(meta) == {key: result[key] for key in ('archived', 'unchanged', 'failed', 'duration_seconds')}
        assert h.meta_get(con, 'last_sweep_at')
        h.sweep_summary(result)
        assert result == before and result['trim']['plan'] == trim['plan'] and h.meta_get(con, 'last_sweep') == meta
        small = h.sweep_summary({'archived': 1, 'unchanged': 2, 'failed': 0, 'skipped': 0, 'duration_seconds': 1})
        assert 'seals' not in small and 'trim' not in small
    finally:
        con.close()


@pytest.mark.parametrize('verb', ['status', 'export', 'seals', 'verify', 'rebuild', 'archive'])
def test_other_verb_stdout_keeps_full_baseline_shape(monkeypatch, capsys, verb, tmp_path):
    result = {'failures': [], 'failed': 0, 'written': ['x'] * 31, 'payload': 'preserve me', 'sessions': [{'ok': True}]}
    expected = deepcopy(result)
    monkeypatch.setattr(h, 'seed_missing', lambda *_: None)
    monkeypatch.setattr(h, 'open_archive', lambda *a, **k: ClosedConnection())
    monkeypatch.setattr(h, 'status', lambda *a: result)
    monkeypatch.setattr(h, 'export_archive', lambda *a, **k: result)
    monkeypatch.setattr(h, 'verify_archive', lambda *a, **k: result)
    monkeypatch.setattr(h, 'rebuild', lambda *a: result)
    monkeypatch.setattr(h, 'backfill_seals', lambda *a, **k: result)
    monkeypatch.setattr(h, 'refresh_seals', lambda *a: ['u'])
    monkeypatch.setattr(h, 'archive', lambda *a, **k: result)
    monkeypatch.setattr(h, 'finish_archive_run', lambda *a, **k: None)
    monkeypatch.setattr(h, 'Sources', lambda: object())
    argv = {'seals': ['seals', '--backfill'], 'archive': ['archive', '--all'],
            'rebuild': ['rebuild', '--from-exports', str(tmp_path / 'exports'), '--to', str(tmp_path / 'db')]}.get(verb, [verb])
    if verb == 'status':
        # e3c623e5 added the timer field; the assertion is independent of the actual system timer.
        monkeypatch.setattr(h.history_capture_units, 'timer_status', lambda: 'enabled')
        expected['capture_timer'] = 'enabled'
    elif verb == 'seals':
        # main historically adds these before printing; avoid a self-referential stub.
        exports = {'exported': [], 'failures': []}
        monkeypatch.setattr(h, 'export_archive', lambda *a, **k: exports)
        expected.update(seal_units_updated=['u'], exports=exports)
    assert h.main(argv) == 0
    assert capsys.readouterr().out == h.compact(expected) + '\n'


@pytest.mark.parametrize('enabled,keep,expected', [(False, 3, 7), (True, 3, 3), (True, 0, 1), (True, -5, 1)])
def test_plan_trim_switch_exact_grammar_keep_zero_and_unchanged_bytes(enabled, keep, expected):
    cfg = settings(enabled=enabled, keep=keep)
    folder = Path(cfg.archive_path).parent
    seed(folder)
    evidence = evidence_files(folder)
    (folder / 'prune-plan-20270115T080000.999999Z.json').mkdir()  # not a regular plan
    target = folder / 'target'
    target.write_bytes(b'symlink target')
    (folder / 'prune-plan-20270115T080000.888888Z.json').symlink_to(target)
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    new = plan(10)
    path = t._write_plan(new, cfg)
    # owned() follows symlinks; the writer deliberately never treats one as its emitted file.
    names = [name for name in owned(folder) if not (folder / name).is_symlink()]
    assert len(names) == expected and Path(path).name in names
    assert Path(path).read_bytes() == (h.compact(new) + '\n').encode()
    if enabled:
        assert names == [plan_name(i) for i in ([4, 5, 10] if keep == 3 else [10])]
    assert all((folder / name).read_bytes() == before[name] for name in names if name in before)
    assert all((folder / name).read_bytes() == data for name, data in evidence.items())
    assert target.read_bytes() == b'symlink target'


def test_off_uses_baseline_writer_without_listing_or_new_settings_fields(monkeypatch):
    cfg = settings(enabled=False)
    def forbidden(*args, **kwargs):
        raise AssertionError('disabled trim must not enumerate')
    monkeypatch.setattr(h.os, 'scandir', forbidden)
    old = SimpleNamespace(archive_path=cfg.archive_path)
    path = t._write_plan(plan(0), old)
    assert Path(path).read_text() == h.compact(plan(0)) + '\n'


@pytest.mark.parametrize('entry', ['prune_dry', 'main_prune_dry', 'sessions_dry'])
def test_all_dry_run_routes_reach_the_same_enabled_writer(monkeypatch, capsys, entry):
    cfg = settings()
    monkeypatch.setattr(h.oc_history_settings, 'load', lambda: cfg)
    folder = Path(cfg.archive_path).parent
    seed(folder)
    new = plan(10)
    actual = t.run
    monkeypatch.setattr(t, 'plan', lambda **kw: new)
    monkeypatch.setattr(h, 'ExportIndex', lambda *_: object())
    def run(**kw):
        return actual(con=object(), settings=kw.pop('settings', cfg), sources=object(), host=object(), pins=object(),
                      print_report=False, **kw)
    if entry == 'prune_dry':
        result = run(dry_run=True)
        assert result['plan'] is new and result['plan_path'] == str(folder / plan_name(10))
    elif entry == 'main_prune_dry':
        monkeypatch.setattr(t, 'run', run)
        assert h.main(['prune', '--dry-run']) == 0
    else:
        import oc_sessions
        monkeypatch.setattr(t, 'run', run)
        assert oc_sessions.run_prune(dry_run=True) == (0, 0)
    assert owned(folder) == [plan_name(i) for i in (4, 5, 10)]
    assert not (folder / 'history-operations.log').exists()
    capsys.readouterr()


def test_failed_base_write_never_runs_cleanup_or_changes_prior_evidence(monkeypatch):
    cfg = settings()
    folder = Path(cfg.archive_path).parent
    seed(folder)
    evidence_files(folder)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    real_open = h.os.open
    def denied(path, flags, *args, **kw):
        if Path(path).name == plan_name(10):
            raise PermissionError('base write denied')
        return real_open(path, flags, *args, **kw)
    monkeypatch.setattr(h.os, 'open', denied)
    monkeypatch.setattr(h.os, 'scandir', lambda *a: pytest.fail('retention before successful write'))
    with pytest.raises(PermissionError, match='base write denied'):
        t._write_plan(plan(10), cfg)
    monkeypatch.undo()
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_listing_error_is_receipted_but_successful_plan_and_old_prefix_survive(monkeypatch):
    cfg = settings()
    folder = Path(cfg.archive_path).parent
    seed(folder)
    evidence = evidence_files(folder)
    def denied(*args):
        raise PermissionError('listing denied')
    monkeypatch.setattr(h.os, 'scandir', denied)
    path = t._write_plan(plan(10), cfg)
    assert Path(path).read_text() == h.compact(plan(10)) + '\n'
    receipt = (folder / 'history-operations.log').read_bytes()
    assert receipt.startswith(evidence['history-operations.log'])
    assert b'history: trim plan retention: could not list ' in receipt and b'listing denied' in receipt
    assert (folder / 'history-operations-legacy.log.gz').read_bytes() == evidence['history-operations-legacy.log.gz']


def test_partial_removal_missing_race_and_next_quiescent_pass_converge(monkeypatch):
    cfg = settings()
    folder = Path(cfg.archive_path).parent
    seed(folder)
    evidence = evidence_files(folder)
    original = Path.unlink
    attempted = []
    def failing(path, *args, **kw):
        attempted.append(path.name)
        if path.name == plan_name(1):
            original(path)
            raise FileNotFoundError('other writer already removed it')
        if path.name == plan_name(2):
            raise PermissionError('remove denied')
        return original(path, *args, **kw)
    monkeypatch.setattr(Path, 'unlink', failing)
    path = t._write_plan(plan(10), cfg)
    assert Path(path).exists() and attempted == [plan_name(i) for i in range(4)]
    assert owned(folder) == [plan_name(i) for i in (2, 4, 5, 10)]  # honestly partial, not three
    receipt = (folder / 'history-operations.log').read_bytes()
    assert receipt.startswith(evidence['history-operations.log'])
    assert f'history: trim plan retention: could not remove {plan_name(2)}: remove denied'.encode() in receipt
    assert b'already removed' not in receipt
    monkeypatch.setattr(Path, 'unlink', original)
    t._write_plan(plan(11), cfg)
    assert owned(folder) == [plan_name(i) for i in (5, 10, 11)]
    for name, data in evidence.items():
        assert (folder / name).read_bytes().startswith(data) if name == 'history-operations.log' else (folder / name).read_bytes() == data


class Interrupted(BaseException):
    pass


def test_interruption_leaves_only_old_eligible_deletions_then_converges(monkeypatch):
    cfg = settings()
    folder = Path(cfg.archive_path).parent
    seed(folder)
    evidence = evidence_files(folder)
    original = Path.unlink
    def interrupted(path, *args, **kwargs):
        if path.name == plan_name(1):
            raise Interrupted('synthetic killed cleanup')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', interrupted)
    with pytest.raises(Interrupted):
        t._write_plan(plan(10), cfg)
    assert (folder / plan_name(10)).read_text() == h.compact(plan(10)) + '\n'
    assert owned(folder) == [plan_name(i) for i in (1, 2, 3, 4, 5, 10)]
    assert all((folder / name).read_bytes() == value for name, value in evidence.items())
    monkeypatch.setattr(Path, 'unlink', original)
    t._write_plan(plan(11), cfg)
    assert owned(folder) == [plan_name(i) for i in (5, 10, 11)]


@pytest.mark.parametrize('keep', [1, 3])
def test_overlapping_writer_windows_protect_own_plan_ignore_gone_and_converge(monkeypatch, keep):
    cfg = settings(keep=keep)
    folder = Path(cfg.archive_path).parent
    seed(folder)
    evidence = evidence_files(folder)
    original_scan, original_unlink = os.scandir, Path.unlink
    a_at_scan, b_at_scan, allow_a, a_finished = [threading.Event() for _ in range(4)]
    snapshots, removals, missing = {}, {}, []
    class Scan:
        def __init__(self, values):
            self.values = values
        def __enter__(self):
            return iter(self.values)
        def __exit__(self, *args):
            pass
    def scan(path):
        name = threading.current_thread().name
        if name == 'writer-A':
            a_at_scan.set()
            assert b_at_scan.wait(10)
        with original_scan(path) as values:
            items = list(values)
        snapshots[name] = sorted(e.name for e in items if h.TRIM_PLAN_RE.fullmatch(e.name))
        if name == 'writer-A':
            assert allow_a.wait(10)
        elif name == 'writer-B':
            b_at_scan.set()
            allow_a.set()
            assert a_finished.wait(10)
        return Scan(items)
    def unlink(path, *args, **kwargs):
        name = threading.current_thread().name
        removals.setdefault(name, []).append(path.name)
        try:
            return original_unlink(path, *args, **kwargs)
        except FileNotFoundError:
            missing.append(path.name)
            raise
    def run(number, name):
        threading.current_thread().name = name
        try:
            return t._write_plan(plan(number), cfg)
        finally:
            if name == 'writer-A':
                a_finished.set()
    monkeypatch.setattr(os, 'scandir', scan)
    monkeypatch.setattr(Path, 'unlink', unlink)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(run, 10, 'writer-A')
        assert a_at_scan.wait(10)
        b = pool.submit(run, 11, 'writer-B')
        pa, pb = a.result(timeout=15), b.result(timeout=15)
    assert plan_name(11) in snapshots['writer-A'] and plan_name(10) in snapshots['writer-B']
    for name, own in (('writer-A', plan_name(10)), ('writer-B', plan_name(11))):
        assert own not in removals.get(name, [])
        assert set(removals.get(name, [])) <= set(snapshots[name][:-keep])
    assert missing  # both passes actually attempted a candidate the other removed
    assert Path(pb).read_text() == h.compact(plan(11)) + '\n'
    if Path(pa).exists():
        assert Path(pa).read_text() == h.compact(plan(10)) + '\n'
    assert all((folder / name).read_bytes() == value for name, value in evidence.items())
    monkeypatch.setattr(os, 'scandir', original_scan)
    monkeypatch.setattr(Path, 'unlink', original_unlink)
    t._write_plan(plan(12), cfg)
    assert owned(folder) == [plan_name(i) for i in ((12,) if keep == 1 else (10, 11, 12))]
