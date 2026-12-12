"""Gate-a synthetic contract proof; original stores/endpoints are never test inputs."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import builtins
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import time
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

UTC = timezone.utc
NOW = datetime(2026, 11, 5, 18, tzinfo=UTC)
WATCH_NAMES = ['history_log', 'trim_plans', 'history_db', 'history_backups', 'cut_scry',
    'nexus_backups', 'cache_snapshots', 'daemon_logs', 'host_store', 'claude_projects',
    'opencode_db', 'opencode_tool_output', 'telemetry', 'openai_usage_log', 'measure_results',
    'companion_state_other', 'daemon_invocations', 'daemon_generic_jobs', 'claude_session_env',
    'claude_task_outputs', 'claude_tool_results']
STATUSES = {'ok', 'partial', 'missing', 'unreadable', 'malformed', 'unexpected_format',
            'changed_during_read', 'not_observed'}
TOP_KEYS = {'schema', 'version', 'measured_at', 'finished_at', 'line', 'code', 'zone', 'cost',
            'settings', 'problems', 'cache', 'downloads', 'archive', 'watch', 'trimming'}


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else value.encode('utf-8'))
    return path


def json_file(path, value):
    return put(path, json.dumps(value, ensure_ascii=False))


def text_tables(a):
    """How many payload columns the fixture fills with the same two probe values, across surviving FORGET_TABLES."""
    return sum(len(a.PAYLOAD_COLUMNS.get(table, ('body',))) for table in a.FORGET_TABLES)


def log_line(when, text, *, category='CACHE_SYNC'):
    return f'[{when:%Y-%m-%d %H:%M:%S}] daemon [{category}] {text}\n'


def start(when, reason='ordinary'):
    return log_line(when, f'Starting /nodes-export cache refresh (reasons={reason})')


def end(when, which='quiescent'):
    text = {'quiescent': '/nodes-export cache refresh quiescent; continuing (caller)',
            'requeue': 'Re-queueing /nodes-export cache refresh due to coalesced request(s)',
            'failed': '/nodes-export cache refresh failed: synthetic failure'}[which]
    return log_line(when, text)


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / 'h'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('TZ', 'UTC')
    time.tzset()
    monkeypatch.setenv('OC_TELEMETRY_DIR', str(home / '.local/state/opencode-companion/telemetry'))
    monkeypatch.setenv('OPENCODE_PASSWORD', 'synthetic-not-a-live-credential')
    config = tmp_path / 'settings.json'
    state = home / '.local/state/opencode-companion'
    json_file(config, {'archive_path': str(state / 'history/archive.sqlite3'),
        'export_dir': str(tmp_path / 'exports'), 'library_dir': str(tmp_path / 'library'),
        'lock_dir': str(tmp_path / 'locks'), 'measure_dir': str(state / 'archive/measure')})
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    a = importlib.import_module('oc_archive')
    from claude_headless import host
    import oc_search
    import oc_telemetry
    monkeypatch.setattr(host, 'STATE_ROOT', state / 'claude-headless')
    monkeypatch.setattr(oc_search, 'DB', home / '.local/share/opencode/opencode.db')
    monkeypatch.setattr(oc_telemetry, 'CACHE_DIR', Path(os.environ['OC_TELEMETRY_DIR']))
    monkeypatch.setattr(a, 'SCRY_DIR', tmp_path / 'scry')
    monkeypatch.setattr(a, 'CLAUDE_TASK_OUTPUT_ROOT', tmp_path / 'task-output')
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    original_runtime_path = a.runtime_path
    monkeypatch.setattr(a, 'runtime_path', lambda: runtime)
    # The measured running source is also synthetic, so *all* measured opens,
    # stats and scans can be guarded to tmp_path, including code hashing.
    script = put(tmp_path / 'repo/scripts/oc_archive.py', b'# synthetic running script\n')
    monkeypatch.setattr(a, '__file__', str(script))
    settings = a.oc_history_settings.load()
    account = runtime / 'cartographer_jobs/.coherence' / ('a' * 32)
    snapshot = runtime / 'nodes_export_cache/20261105_nodes_export_snapshot.json'
    nodes = [
        {'id': '00000001-root', 'name': 'Root', 'parent_id': None},
        {'id': a.MANAGER_SESSIONS_DOCK, 'name': 'Manager Sessions', 'parent_id': '00000001-root'},
        {'id': '00000002-session', 'name': '[ap:MS1] Manager-Session-001', 'parent_id': a.MANAGER_SESSIONS_DOCK},
        {'id': '00000003-program', 'name': '[ap:PR1] Program é #prog-root', 'parent_id': '00000002-session'},
        {'id': '00000004-note', 'name': 'Note 🧪', 'parent_id': '00000003-program'},
        {'id': '00000005-program', 'name': 'Nested #prog-root', 'parent_id': '00000003-program'},
        {'id': a.SOURCE_MAPS_ROOT, 'name': 'Maps', 'parent_id': '00000001-root'},
        {'id': '00000006-code', 'name': 'Mapped code', 'parent_id': a.SOURCE_MAPS_ROOT},
        {'id': '00000007-static', 'name': 'Not #prog-root--old', 'parent_id': '00000001-root'},
        {'id': '00000008-cycle', 'name': 'Cycle A', 'parent_id': '00000009-cycle'},
        {'id': '00000009-cycle', 'name': 'Cycle B', 'parent_id': '00000008-cycle'},
        {'id': '00000010-cyclechild', 'name': 'Unreachable #prog-root', 'parent_id': '00000008-cycle'},
        {'id': '00000011-orphan', 'name': 'Orphan', 'parent_id': 'absent-parent'},
    ]
    json_file(snapshot, {'snapshot_schema_version': 1, 'epoch_number': 7, 'snapshot_timestamp': '2026-11-05T17:59:00Z', 'nodes_export': {'nodes': nodes}})
    manifest = json_file(account / 'manifest.json', {'schema_version': 1, 'base_snapshot_path': str(snapshot), 'epoch_number': 7, 'updated_at': '2026-11-05T17:59:01Z'})
    put(account / 'journal/00000000000000000001.json', b'do not parse this journal')
    put(account / 'writer.lock', b'do not open lock')
    put(account / 'external_dirt.json', b'do not open dirt')
    log = put(runtime / 'logs/workflowy-mcp-server-123.log',
              start(NOW - timedelta(hours=2)) + end(NOW - timedelta(hours=2) + timedelta(seconds=10), 'requeue') +
              start(NOW - timedelta(hours=1), 'joined') + end(NOW - timedelta(hours=1) + timedelta(seconds=20)))
    archive = tmp_path / 'archives'
    for name, data in [('a.json', b'aa'), ('b.JSON', b'bbb'), ('.hidden.json', b'hhh'),
                       ('other.txt', b'xxxx'), ('deep/other.json', b'yyyyy')]:
        put(archive / name, data)
    json_file(runtime / 'archive_folder.json', {'archive_folder': str(archive)})
    host.STATE_ROOT.mkdir(parents=True)
    records = []
    for sid, role, sizes in [('m1', 'Manager', (5, 7, 3)), ('m2', 'manager', (9, 11, 4)), ('gone', 'worker', (1, 2, 1))]:
        transcript = home / '.claude/projects/cwd' / (sid + '.jsonl')
        record = {'native_uuid': sid, 'role': role, 'native_transcript_path_expected': str(transcript)}
        if sid == 'gone':
            record.update(archived={'at': 1}, forget_pending=True)
        put(host.STATE_ROOT / sid / 'g000001/prompt.md', b'r' * sizes[0])
        put(transcript, b't' * sizes[1])
        put(transcript.parent / sid / 'subagents/agent.jsonl', b's' * sizes[2])
        records.append((sid, record))
    host_db = host.STATE_ROOT / 'host.sqlite3'
    with sqlite3.connect(host_db) as con:
        con.execute('CREATE TABLE sessions(sid TEXT PRIMARY KEY, record TEXT)')
        con.executemany('INSERT INTO sessions VALUES (?,?)', [(sid, json.dumps(r)) for sid, r in records])
        for table in a.FORGET_TABLES:
            cols = a.PAYLOAD_COLUMNS.get(table, ('body',))
            extra = ''.join(f', {col} TEXT' for col in cols)
            con.execute(f'CREATE TABLE {table}(sid TEXT{extra})')
            con.execute(f'CREATE INDEX {table}_sid ON {table}(sid)')
            names = ''.join(f',{col}' for col in cols)
            marks = ''.join(',?' for _ in cols)
            con.executemany(f'INSERT INTO {table}(sid{names}) VALUES (?{marks})',
                            [('m1', *['é'] * len(cols)), ('m2', *['🧪'] * len(cols)), ('gone', *['z'] * len(cols))])
    history = Path(settings.archive_path)
    history.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(history) as con:
        con.execute('CREATE TABLE sessions(backend TEXT, role TEXT, raw_bytes INTEGER, pruned_at INTEGER)')
        con.executemany('INSERT INTO sessions VALUES (?,?,?,?)',
                        [('claude', 'Manager', 10, None), ('opencode', 'manager', 20, 1),
                         ('claude', 'worker', 30, 1), ('opencode', 'worker', 40, None)])
    put(history.parent / 'history.log', b'log')
    put(history.parent / 'history.log.12', b'old')
    put(history.parent / 'prune-plan-20261105T160000.000000Z.json', b'plan')
    put(history.parent / 'history-operations.log', b'permanent receipt')
    put(history.parent / 'history.log.01', b'not a generation')
    put(Path(settings.export_dir) / 'full-originals/2026-11/original.gz', b'backup')
    put(a.SCRY_DIR / 'oc-archive-cut-fixture/scry/data.json', b'scry')
    put(runtime / 'nexus_backups/one.json', b'backup')
    put(oc_search.DB, b'opencode database stat only')
    put(oc_search.DB.parent / 'tool-output/tool.txt', b'output')
    put(oc_telemetry.CACHE_DIR / 'one.json', b'telemetry')
    put(state / 'openai-usage.jsonl', b'usage')
    Path(settings.measure_dir).mkdir(parents=True)
    put(state / 'uncovered/data', b'uncovered')
    put(runtime / 'cartographer_jobs/.invocations/a/invocation.json', b'invocation')
    put(runtime / 'cartographer_jobs/.generic-jobs/job.json', b'job')
    (home / '.claude/session-env/empty').mkdir(parents=True)
    put(home / '.claude/session-env/nonempty/deep/var', b'env')
    put(a.CLAUDE_TASK_OUTPUT_ROOT / 'nested/task.output', b'task')
    put(a.CLAUDE_TASK_OUTPUT_ROOT / 'ancillary.json', b'not counted')
    tool = put(home / '.claude/projects/cwd/m1/tool-results/res.txt', b'tool-result')
    real_run = subprocess.run

    def fake_git(args, **kwargs):
        assert args == ['git', '-C', str(script.parents[1]), 'rev-parse', 'HEAD']
        assert kwargs['timeout'] == 10
        return SimpleNamespace(stdout='f' * 40 + '\n')

    monkeypatch.setattr(a.subprocess, 'run', fake_git)

    @contextmanager
    def guard():
        """Trip on an escaping measured path, service call or non-git process."""
        def check(path):
            if isinstance(path, int):
                return
            value = os.fsdecode(path)
            if Path(os.path.abspath(value)) == Path(os.path.abspath(a.record_kinds.DEFAULT_PATH)):
                return  # the record-kind registry is configuration, never a measured source
            assert Path(os.path.abspath(value)).is_relative_to(tmp_path), f'escaped synthetic root: {value}'
        with monkeypatch.context() as m:
            # These synthetic absolute paths have no symlink ancestors. Avoid
            # pathlib's implementation probing / and /tmp merely to resolve
            # them; all actual measured stat/open/scan calls remain guarded.
            def resolve(path, strict=False):
                check(path)
                return Path(os.path.abspath(path))
            m.setattr(Path, 'resolve', resolve)
            for module, attr in ((builtins, 'open'), (io, 'open'), (os, 'open'),
                                 (os, 'stat'), (os, 'lstat')):
                original = getattr(module, attr)
                def guarded(path, *args, _original=original, **kwargs):
                    check(path)
                    return _original(path, *args, **kwargs)
                m.setattr(module, attr, guarded)
            original_scandir = os.scandir
            class Entry:
                def __init__(self, entry):
                    self.entry, self.name, self.path = entry, entry.name, entry.path
                def is_dir(self, *, follow_symlinks=True):
                    check(self.path)
                    return self.entry.is_dir(follow_symlinks=follow_symlinks)
                def is_symlink(self):
                    check(self.path)
                    return self.entry.is_symlink()
                def stat(self, *, follow_symlinks=True):
                    check(self.path)
                    return Path(self.path).stat() if follow_symlinks else Path(self.path).lstat()
            class Scan:
                def __init__(self, path):
                    self.stream = original_scandir(path)
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    self.stream.close()
                def __iter__(self):
                    return self
                def __next__(self):
                    return Entry(next(self.stream))
                def close(self):
                    self.stream.close()
            def scandir(path):
                check(path)
                return Scan(path)
            m.setattr(os, 'scandir', scandir)
            def forbidden(*args, **kwargs):
                pytest.fail('network/service/non-git subprocess forbidden')
            m.setattr(socket, 'create_connection', forbidden)
            m.setattr(socket.socket, 'connect', forbidden)
            m.setattr(subprocess, 'Popen', forbidden)
            original_connect = sqlite3.connect
            def guarded_connect(database, *args, **kwargs):
                value = str(database)
                check(unquote(urlsplit(value).path) if value.startswith('file:') else value)
                return original_connect(database, *args, **kwargs)
            m.setattr(sqlite3, 'connect', guarded_connect)
            yield

    def measure():
        # Load History's required owner before the path guard; importing source
        # modules is not a measured data access and is separately side-effect checked.
        import oc_history
        with guard():
            return a.measure(settings, runtime_dir=runtime, now=NOW)

    obj = SimpleNamespace(a=a, root=tmp_path, home=home, state=state, runtime=runtime, account=account,
        snapshot=snapshot, manifest=manifest, nodes=nodes, log=log, archive=archive, host=host,
        host_db=host_db, history=history, records=records, settings=settings, measure=measure,
        guard=guard, tool=tool, monkeypatch=monkeypatch, real_run=real_run, original_runtime_path=original_runtime_path)
    yield obj
    time.tzset()  # monkeypatch restores TZ after fixture; UTC is the test process's starting zone


def test_whole_fixture_schema_kinds_largest_watch_trimming_publication(env, capsys):
    e, a = env, env.a
    result = e.measure()
    assert TOP_KEYS <= result.keys()
    assert result['schema'] == 'oc-archive-measure' and result['version'] == 1
    assert result['code'] == {'companion_commit': 'f' * 40, 'script': 'scripts/oc_archive.py',
        'script_sha256': hashlib.sha256(b'# synthetic running script\n').hexdigest()}
    assert result['zone'] == {'name': 'UTC', 'utc_offset_seconds': 0}
    assert result['cost']['seconds'] >= 0 and result['cost']['max_rss_bytes'] > 0
    cache = result['cache']
    # Hand partition of all thirteen records (the cycle's tagged node is static).
    groups = {'programs': [3, 4, 5], 'manager_sessions': [1, 2], 'maps': [6, 7], 'static': [0, 8, 9, 10, 11, 12]}
    size = lambda indices: sum(len(json.dumps(e.nodes[i], ensure_ascii=False, separators=(',', ':')).encode()) for i in indices)
    for kind, indices in groups.items():
        assert cache['kinds'][kind]['nodes'] == len(indices)
        assert cache['kinds'][kind]['record_bytes'] == size(indices)
    assert cache['status'] == 'ok'
    assert cache['nodes'] == 13 and cache['unreachable_nodes'] == 3
    assert cache['kinds']['programs']['roots'] == 3
    assert cache['record_bytes_total'] == size(range(13)) == sum(k['record_bytes'] for k in cache['kinds'].values())
    assert cache['file_bytes'] == e.snapshot.stat().st_size and cache['epoch_number'] == 7
    assert cache['journal'] == {'files': 1, 'bytes': len(b'do not parse this journal')}
    p = next(p for p in cache['largest']['programs'] if p['uuid8'] == '00000003')
    assert p == {'uuid8': '00000003', 'ap_id': 'PR1', 'name': '[ap:PR1] Program é #prog-root', 'nodes': 3, 'record_bytes': size([3, 4, 5])}
    ms = cache['largest']['manager_sessions'][0]
    assert ms['ap_id'] == 'MS1' and ms['nodes'] == 1 and ms['record_bytes'] == size([2])
    assert {v['uuid8'] for v in cache['largest']['top_level']} == {'00000001', '00000011'}
    assert result['downloads']['count'] == result['downloads']['timed'] == 2
    assert result['downloads']['seconds'] == {'min': 10, 'p50': 15, 'max': 20, 'last': 20}
    archive = result['archive']
    assert {k: archive[k] for k in ('files', 'bytes', 'other_files', 'other_bytes')} == {'files': 2, 'bytes': 5, 'other_files': 3, 'other_bytes': 12}
    assert archive['memory']['estimate_bytes'] == 14 and archive['memory']['status'] == 'not_observed'
    assert 'estimate, not a measurement' in archive['memory']['estimate_method']
    watch = result['watch']
    assert watch['method']['id'] == 'watch.v2'
    assert [v['name'] for v in watch['entries']] == WATCH_NAMES
    assert len(watch['entries']) == 21
    rows = {v['name']: v for v in watch['entries']}
    assert all(v['status'] == 'ok' for v in rows.values())
    assert rows['history_log']['bytes'] == 6 and rows['trim_plans']['bytes'] == 4
    assert rows['history_backups']['bytes'] == 6 and rows['cut_scry']['bytes'] == 4
    assert rows['companion_state_other']['bytes'] == len(b'permanent receiptnot a generationuncovered')
    assert rows['claude_session_env']['directories'] == 2 and rows['claude_session_env']['empty_directories'] == 1
    assert rows['claude_task_outputs']['files'] == 1 and rows['claude_task_outputs']['bytes'] == 4
    assert rows['claude_tool_results']['bytes'] == len(b'tool-result')
    assert rows['claude_tool_results']['included_in'] == 'claude_projects'
    assert watch['total_bytes'] == sum(v['bytes'] for v in watch['entries'][:20])
    biggest = max(watch['entries'][:20], key=lambda r: r['bytes'])
    assert watch['largest'] == {'name': biggest['name'], 'bytes': biggest['bytes']}
    trim = result['trimming']
    assert trim['status'] == 'ok'
    host = trim['host_db']
    assert host['auto_vacuum'] == 0 and host['free_bytes'] == host['freelist_count'] * host['page_size']
    assert host['file_bytes'] == e.host_db.stat().st_size
    forget = trim['forget_check']
    # One 'gone' row per table; m1's 'é' (2 bytes) and m2's '🧪' (4 bytes) in each text table.
    assert forget['tombstoned'] == forget['forget_pending'] == 1 and forget['residual_rows'] == len(a.FORGET_TABLES)
    assert all(forget[k] == 1 for k in ('residual_run_dirs', 'residual_transcripts', 'residual_subagent_dirs'))
    assert forget['tables'] == {table: 1 for table in a.FORGET_TABLES}
    managers = trim['managers']
    assert managers['conversations'] == 2 and managers['db_bytes_total'] == 6 * text_tables(a)
    assert managers['db_bytes']['background_task_inputs'] == {'rows': 2, 'bytes': 6}
    assert managers['db_bytes']['stream_ends'] == {'rows': 2, 'bytes': None}
    # Host.remove_forget_files' native folder also contains m1's tool-results.
    assert (managers['run_dir_bytes'], managers['transcript_bytes'], managers['subagent_bytes']) == (14, 18, 18)
    assert managers['total_bytes'] == 6 * text_tables(a) + 14 + 18 + 18
    history = trim['history']
    assert history['conversations'] == 4 and history['trimmed'] == {'claude': 1, 'opencode': 1}
    assert history['managers'] == {'by_backend': {'claude': 1, 'opencode': 1},
        'raw_bytes_by_backend': {'claude': 10, 'opencode': 20}, 'trimmed': {'claude': 0, 'opencode': 1}}
    assert all(trim[k]['main_file_only'] is False for k in ('host_db', 'forget_check', 'managers', 'history'))
    with e.guard():
        path = a.write_result(result, e.settings)
    raw = path.read_bytes()
    assert len(raw) <= 65536 and raw.endswith(b'\n') and b'\n' not in raw[:-1]
    assert json.loads(raw) == result
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert path.name == 'measure-20261105T180000.000000Z.json'
    line = a.summary_line(result, path)
    assert re.fullmatch(r'📏 cache 0\.0 MB · 13 nodes \(programs 0\.0 · sessions 0\.0 · maps 0\.0 · static 0\.0 MB\) · downloads 2/24h, median 15\.0 s \(2 timed\) · archive 2 files 0\.0 MB · watch 0\.0 GB, largest host_store 0\.0 GB · 1 problems · .+', line)
    assert len(line.encode('utf-8')) <= 600 and '\n' not in line
    assert result['line'] == line.rsplit(' · ', 1)[0]
    e.monkeypatch.setattr(a, 'measure', lambda settings: result)
    assert a.main(['measure']) == 0
    assert capsys.readouterr().out == line + '\n'


def test_log_pairing_complete_days_reason_mix_half_lines_and_offsets(env):
    e, a = env, env.a
    # The oldest UTC day is incomplete and must be excluded, even though it has a cycle.
    text = start(NOW - timedelta(days=20)) + end(NOW - timedelta(days=20) + timedelta(seconds=99))
    text += start(NOW - timedelta(days=2), 'old') + end(NOW - timedelta(days=2) + timedelta(seconds=12))
    t = NOW - timedelta(hours=6)
    uuid = '12345678-1234-5678-abcd-123456789abc'
    text += start(t, 'governed ' + uuid) + log_line(t + timedelta(seconds=2), 'Waiting for /nodes-export cache refresh quiescence before continuing (caller)')
    text += end(t + timedelta(seconds=30), 'requeue')
    text += start(t + timedelta(minutes=1), 'carto-refresh-folder-abcd1234') + end(t + timedelta(minutes=1, seconds=10))
    text += start(t + timedelta(minutes=2), 'failed') + end(t + timedelta(minutes=2, seconds=5), 'failed')
    text += start(t + timedelta(minutes=3), 'unended') + start(t + timedelta(minutes=4), 'last') + end(t + timedelta(minutes=4, seconds=20))
    text += start(t + timedelta(minutes=5), 'unfinished-tail').rstrip('\n')
    put(e.log, text)
    with e.guard():
        value = a.measure_downloads(e.runtime, NOW)
    assert value['status'] == 'ok'
    assert (value['count'], value['timed'], value['failed'], value['unended'], value['zone_transition']) == (5, 4, 1, 1, 0)
    assert value['seconds'] == {'min': 5, 'p50': 15, 'max': 30, 'last': 20}
    assert value['by_reason'] == {'failed': 1, 'governed ‹id›': 1, 'last': 1, 'unended': 1, '‹job›': 1}
    assert value['timed_by_reason'] == {key: n for key, n in value['by_reason'].items() if key != 'unended'}
    assert len(value['per_utc_day']) == 14
    assert value['per_utc_day'][0]['day'] == (NOW - timedelta(days=14)).date().isoformat()
    assert value['per_utc_day'][-1] == {'day': '2026-11-04', 'count': 0, 'timed': 0, 'p50_seconds': None}
    assert next(d for d in value['per_utc_day'] if d['day'] == '2026-11-03')['p50_seconds'] == 12
    # Pairing never crosses a file boundary. Newest file's name, not a process call, supplies pid.
    put(e.log, start(t))
    newer = put(e.runtime / 'logs/workflowy-mcp-server-456.log', end(t + timedelta(seconds=50)))
    os.utime(newer, (time.time() + 1, time.time() + 1))
    with e.guard():
        value = a.measure_downloads(e.runtime, NOW)
    assert value['unended'] == 1 and value['timed'] == 0 and value['evidence']['daemon_pid'] == 456
    # A genuine spring-forward pair has distinct local offsets and is never timed.
    newer.unlink()
    e.monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    t = datetime(2026, 3, 8, 1, 59, 50)
    put(e.log, start(t) + end(datetime(2026, 3, 8, 3, 0, 10)))
    with e.guard():
        value = a.measure_downloads(e.runtime, datetime(2026, 3, 8, 8, tzinfo=UTC))
    assert (value['count'], value['timed'], value['zone_transition']) == (1, 0, 1)
    assert all(v is None for v in value['seconds'].values())
    e.monkeypatch.setenv('TZ', 'UTC')
    time.tzset()


@pytest.mark.parametrize('section,kind,expected', [
    ('cache', 'missing', 'missing'), ('cache', 'unreadable', 'unreadable'),
    ('cache', 'bad_json', 'malformed'), ('cache', 'truncated', 'malformed'),
    ('cache', 'shape', 'malformed'), ('cache', 'accounts', 'malformed'),
    ('cache', 'snapshot_shape', 'unexpected_format'),
    ('downloads', 'missing', 'missing'), ('downloads', 'unreadable', 'unreadable'),
    ('downloads', 'shape', 'unexpected_format'), ('downloads', 'scheduled', 'unexpected_format'),
    ('archive', 'missing', 'missing'), ('archive', 'unreadable', 'unreadable'),
    ('archive', 'bad_json', 'malformed'), ('archive', 'truncated', 'malformed'),
    ('archive', 'shape', 'unexpected_format'), ('archive', 'folder_missing', 'missing'),
    ('host', 'missing', 'missing'), ('host', 'unreadable', 'unreadable'),
    ('host', 'bad_json', 'malformed'), ('host', 'shape', 'unexpected_format'),
    ('host', 'table_missing', 'partial'), ('host', 'record_bad', 'malformed'),
    ('history', 'missing', 'missing'), ('history', 'unreadable', 'unreadable'),
    ('history', 'bad_json', 'malformed'), ('history', 'shape', 'unexpected_format'),
    ('watch', 'unreadable', 'unreadable'), ('git', 'unavailable', 'unreadable'),
])
def test_source_fault_matrix_independent_and_publishable(env, capsys, section, kind, expected):
    e, a = env, env.a
    path = {'cache': e.manifest, 'downloads': e.log, 'archive': e.runtime / 'archive_folder.json',
            'host': e.host_db, 'history': e.history, 'watch': e.home / '.claude/session-env', 'git': None}[section]
    if kind == 'missing':
        path.unlink()
    elif kind == 'bad_json':
        put(path, b'{not JSON or SQLite')
    elif kind == 'truncated':
        put(path, b'{"a":')
    elif kind == 'shape':
        if section in ('host', 'history'):
            with sqlite3.connect(path) as con:
                con.execute('ALTER TABLE sessions RENAME TO wrong_sessions')
        else:
            put(path, b'[]' if section != 'downloads' else b'new format without timestamp\n')
    elif kind == 'accounts':
        (e.account.parent / ('b' * 32)).mkdir()
    elif kind == 'snapshot_shape':
        json_file(e.snapshot, {'snapshot_schema_version': 1, 'epoch_number': 7, 'nodes_export': {'nodes': {}}})
    elif kind == 'scheduled':
        put(path, log_line(NOW, 'Scheduled /nodes-export cache refresh (reason=synthetic, source=test)'))
    elif kind == 'folder_missing':
        json_file(path, {'archive_folder': str(e.root / 'absent-archive')})
    elif kind == 'table_missing':
        with sqlite3.connect(path) as con:
            con.execute('DROP TABLE results')
    elif kind == 'record_bad':
        with sqlite3.connect(path) as con:
            con.execute("UPDATE sessions SET record='{' WHERE sid='m1'")
    elif kind == 'unreadable':
        if section in ('host', 'history'):
            original = a.sqlite3.connect
            def denied(database, *args, **kwargs):
                if str(path) in str(database):
                    raise sqlite3.OperationalError('synthetic permission denied')
                return original(database, *args, **kwargs)
            e.monkeypatch.setattr(a.sqlite3, 'connect', denied)
        elif section == 'watch':
            original = os.scandir
            def denied(directory):
                if Path(directory) == path:
                    raise PermissionError('synthetic permission denied')
                return original(directory)
            e.monkeypatch.setattr(os, 'scandir', denied)
        else:
            original = Path.open
            def denied(target, *args, **kwargs):
                if target == path:
                    raise PermissionError('synthetic permission denied')
                return original(target, *args, **kwargs)
            e.monkeypatch.setattr(Path, 'open', denied)
    elif section == 'git':
        def failed(*args, **kwargs):
            raise subprocess.TimeoutExpired('git', 10)
        e.monkeypatch.setattr(a.subprocess, 'run', failed)
    result = e.measure()
    part = (result['trimming']['forget_check' if kind in ('record_bad', 'table_missing', 'shape') else 'host_db'] if section == 'host' else
            result['trimming']['history'] if section == 'history' else
            next(v for v in result['watch']['entries'] if v['name'] == 'claude_session_env') if section == 'watch' else
            next(p for p in result['problems'] if p['section'] == 'code') if section == 'git' else result[section])
    assert part['status'] == expected
    if expected not in ('ok', 'partial'):
        for key in ('file_bytes', 'nodes', 'count', 'files', 'bytes', 'conversations', 'tombstoned'):
            if key in part:
                assert part[key] is None
    if section != 'cache':
        assert result['cache']['status'] == 'ok'
    if section != 'downloads':
        assert result['downloads']['count'] == 2
    if section != 'archive':
        assert result['archive']['files'] == 2
    if section == 'host' and kind == 'table_missing':
        assert result['trimming']['forget_check']['tables']['results'] is None
        assert result['trimming']['managers']['db_bytes']['results'] is None
        assert result['trimming']['managers']['db_bytes_total'] is None
    e.monkeypatch.setattr(a, 'measure', lambda settings: result)
    assert a.main(['measure']) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1
    assert json.loads(next(Path(e.settings.measure_dir).glob('measure-*.json')).read_text()) == result


def test_manifest_reread_path_and_epoch_never_opens_another_snapshot(env):
    e, a = env, env.a
    import dataclasses
    import nexus_adapter
    e.snapshot.unlink()
    original = nexus_adapter._parse_manifest_file
    reads = []
    def changing(manifest_path, account_id):
        reads.append(manifest_path)
        manifest = original(manifest_path, account_id)
        if reads.count(e.manifest) == 2:
            return dataclasses.replace(manifest, snapshot_path=e.root / 'not-to-be-opened.json')
        return manifest
    e.monkeypatch.setattr(nexus_adapter, '_parse_manifest_file', changing)
    result = e.measure()
    assert result['cache']['status'] == 'changed_during_read'
    assert reads.count(e.manifest) == 2 and e.root / 'not-to-be-opened.json' not in reads
    e.monkeypatch.setattr(nexus_adapter, '_parse_manifest_file', original)
    assert e.measure()['cache']['status'] == 'missing'
    json_file(e.snapshot, {'snapshot_schema_version': 1, 'epoch_number': 8, 'nodes_export': {'nodes': []}})
    assert e.measure()['cache']['status'] == 'changed_during_read'
    # An absent named base never licenses opening a newer guessed file.
    other = put(e.snapshot.parent / '99999999_nodes_export_snapshot.json', b'not JSON')
    e.snapshot.unlink()
    assert e.measure()['cache']['status'] == 'missing' and other.read_bytes() == b'not JSON'


def fingerprints(root):
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_size, p.stat().st_mtime_ns)
            for p in root.rglob('*') if p.is_file() and not p.is_symlink() and not p.name.endswith('-shm')}


def test_all_source_bytes_size_mtime_unchanged_and_no_processes_or_connections(env):
    e, a = env, env.a
    import oc_history
    before = fingerprints(e.root)
    original_open = Path.open
    opened = []
    def record(path, *args, **kwargs):
        opened.append(path)
        return original_open(path, *args, **kwargs)
    e.monkeypatch.setattr(Path, 'open', record)
    original_os_open = os.open
    opened_os = []
    def record_os(path, *args, **kwargs):
        opened_os.append(Path(path))
        return original_os_open(path, *args, **kwargs)
    e.monkeypatch.setattr(os, 'open', record_os)
    with e.guard():
        result = a.measure(e.settings, runtime_dir=e.runtime, now=NOW)
    measured_opens = list(opened) + opened_os
    assert fingerprints(e.root) == before
    assert not any(e.account in p.parents and p.name != 'manifest.json' for p in measured_opens)
    assert not any(e.archive == p or e.archive in p.parents for p in measured_opens)
    assert e.snapshot in measured_opens and measured_opens.count(e.snapshot) == 1
    assert not list(e.root.rglob('*-journal'))
    with e.guard():
        path = a.write_result(result, e.settings)
    after = fingerprints(e.root)
    assert {k: v for k, v in after.items() if not Path(k).is_relative_to(Path(e.settings.measure_dir).relative_to(e.root))} == before
    assert path.exists()


def test_measure_output_retention_exact_grammars_keep_zero_and_failed_write(env, capsys):
    e, a = env, env.a
    folder = Path(e.settings.measure_dir)
    for day in range(1, 33):
        put(folder / f'measure-202610{day:02d}T000000.000000Z.json', b'old')
    unrelated = {name: b'unrelated' for name in ('readme.txt', 'measure-no.json', 'measure-20261105.json',
                 '.measure-20261105T000000.000000Z.json.nothex.tmp', 'measure-20261105T000000.000000Z.json.bak')}
    for name, data in unrelated.items():
        put(folder / name, data)
    old_temp = put(folder / '.measure-20261101T000000.000000Z.json.a123.tmp', b'old temp')
    fresh_temp = put(folder / '.measure-20261105T000000.000000Z.json.abcd.tmp', b'fresh temp')
    os.utime(old_temp, (time.time() - 3601, time.time() - 3601))
    result = e.measure()
    with e.guard():
        path = a.write_result(result, e.settings)
    owned = sorted(p for p in folder.iterdir() if a.RESULT_RE.fullmatch(p.name))
    assert len(owned) == 30 and path in owned
    assert owned[0].name == 'measure-20261004T000000.000000Z.json'
    assert not old_temp.exists() and fresh_temp.exists()
    assert all((folder / n).read_bytes() == data for n, data in unrelated.items())
    with e.guard():
        assert a.write_result(result, replace(e.settings, measure_keep=0)) == path
    assert [p for p in folder.iterdir() if a.RESULT_RE.fullmatch(p.name)] == [path]
    # A failed pre-replace publication removes its own exclusive temp, but
    # performs no retention; the synthetic denial works even under root CI.
    result['measured_at'] = '2026-11-05T19:00:00.000000Z'
    original = os.replace
    def denied(*args):
        raise PermissionError('synthetic unwritable result folder')
    e.monkeypatch.setattr(os, 'replace', denied)
    e.monkeypatch.setattr(a, 'measure', lambda settings: result)
    assert a.main(['measure']) == 1
    output = capsys.readouterr().out
    assert output == '📏 measure: no result written (synthetic unwritable result folder); nothing else was changed\n'
    assert len([p for p in folder.iterdir() if a.TEMP_RE.fullmatch(p.name)]) == 1  # only the pre-existing fresh temp
    assert not (folder / 'measure-20261105T190000.000000Z.json').exists()
    e.monkeypatch.setattr(os, 'replace', original)


def test_unwritable_folder_and_readback_failure_never_claim_success(env, capsys):
    e, a = env, env.a
    result = e.measure()
    e.monkeypatch.setattr(a, 'measure', lambda settings: result)
    original = os.open
    def denied(path, *args, **kwargs):
        if Path(path).parent == Path(e.settings.measure_dir):
            raise PermissionError('folder unwritable')
        return original(path, *args, **kwargs)
    e.monkeypatch.setattr(os, 'open', denied)
    assert a.main(['measure']) == 1
    assert not list(Path(e.settings.measure_dir).iterdir())
    assert 'no result written' in capsys.readouterr().out
    e.monkeypatch.setattr(os, 'open', original)
    original_load = json.load
    def mismatch(stream, *args, **kwargs):
        if a.RESULT_RE.fullmatch(Path(stream.name).name):
            return {'not': 'the written result'}
        return original_load(stream, *args, **kwargs)
    e.monkeypatch.setattr(json, 'load', mismatch)
    assert a.main(['measure']) == 1
    assert 'no result written' in capsys.readouterr().out
    assert not list(Path(e.settings.measure_dir).iterdir())


def test_cleanup_failure_warns_once_but_success_and_current_result_stay(env, capsys):
    e, a = env, env.a
    folder = Path(e.settings.measure_dir)
    old = put(folder / 'measure-20200101T000000.000000Z.json', b'old')
    original = Path.unlink
    def denied(path, *args, **kwargs):
        if path == old:
            raise PermissionError('denied cleanup')
        return original(path, *args, **kwargs)
    e.monkeypatch.setattr(Path, 'unlink', denied)
    with e.guard():
        path = a.write_result(e.measure(), replace(e.settings, measure_keep=0))
    output = capsys.readouterr()
    assert len(output.err.splitlines()) == 1 and path.exists() and old.exists()


def test_scale_5000_programs_1000_log_days_3000_managers_and_large_new_roots(env):
    e, a = env, env.a
    nodes = e.nodes + [{'id': f'scale-{i}', 'parent_id': '00000001-root', 'name': f'[ap:S{i:04d}] Program {i} #prog-root'} for i in range(5000)]
    json_file(e.snapshot, {'snapshot_schema_version': 1, 'epoch_number': 7, 'snapshot_timestamp': 'scale', 'nodes_export': {'nodes': nodes}})
    text = ''
    for day in range(1000):
        when = NOW - timedelta(days=day, hours=1)
        text += start(when, 'same') + end(when + timedelta(seconds=10))
    for i in range(20):
        when = NOW - timedelta(minutes=i)
        text += start(when, f'reason {i}') + end(when + timedelta(seconds=3))
    put(e.log, text)
    with sqlite3.connect(e.host_db) as con:
        con.executemany('INSERT INTO sessions VALUES (?,?)', [(f'scale{i}', json.dumps({'role': 'manager', 'native_uuid': f'scale{i}'})) for i in range(3000)])
        con.executemany('INSERT INTO receipts VALUES (?,?)', [(f'scale{i}', 'é') for i in range(3000)])
    roots = [e.runtime / 'cartographer_jobs/.invocations', e.runtime / 'cartographer_jobs/.generic-jobs',
             e.home / '.claude/session-env', a.CLAUDE_TASK_OUTPUT_ROOT, e.home / '.claude/projects/cwd/scale/tool-results']
    for root in roots:
        for i in range(200):
            put(root / f'child-{i}' / (f'{i}.output' if root == a.CLAUDE_TASK_OUTPUT_ROOT else 'data'), b'x')
    result = e.measure()
    assert result['cache']['kinds']['programs']['roots'] == 5003
    assert result['trimming']['managers']['conversations'] == 3002
    assert result['trimming']['managers']['db_bytes_total'] == 3000 * 2 + 6 * text_tables(a)  # 3,000 scale 'é' events
    assert len(result['cache']['largest']['programs']) == 10
    assert len(result['cache']['largest']['top_level']) == 2  # two roots, so no sole-root child expansion
    assert len(result['cache']['largest']['manager_sessions']) <= 5
    assert len(result['downloads']['by_reason']) == 9 and len(result['downloads']['timed_by_reason']) == 9
    assert len(result['downloads']['per_utc_day']) == 14
    assert len(result['problems']) <= 40
    for row in result['watch']['entries'][16:]:
        assert len(row['paths']) <= 2 and all('child-' not in p for p in row['paths'])
    with e.guard():
        path = a.write_result(result, e.settings)
    assert path.stat().st_size <= 65536 and len(a.summary_line(result, path).encode()) <= 600


@pytest.fixture
def wal_sources(env):
    e = env
    writers = [sqlite3.connect(e.host_db), sqlite3.connect(e.history)]
    for con in writers:
        assert con.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
        con.execute('PRAGMA wal_autocheckpoint=0')
        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    host, history = writers
    e.main_host_pages = host.execute('PRAGMA page_count').fetchone()[0]
    # Grow committed pages in WAL without changing the counted session payloads.
    host.execute('CREATE TABLE padding(data BLOB)')
    host.execute('INSERT INTO padding VALUES (zeroblob(100000))')
    host.execute('INSERT INTO sessions VALUES (?,?)', ('new', json.dumps({'role': 'Manager', 'native_uuid': 'new', 'archived': True})))
    for table in e.a.FORGET_TABLES:
        cols = e.a.PAYLOAD_COLUMNS.get(table, ('body',))
        names = ''.join(f',{col}' for col in cols)
        marks = ''.join(',?' for _ in cols)
        host.execute(f'INSERT INTO {table}(sid{names}) VALUES (?{marks})', ('new', *['é'] * len(cols)))
    host.commit()
    history.execute('INSERT INTO sessions VALUES (?,?,?,?)', ('claude', 'manager', 123, 1))
    history.commit()
    yield e, writers
    for con in writers:
        con.close()


def test_wal_committed_not_checkpointed_all_four_parts_independent_no_checkpoint(wal_sources):
    e, writers = wal_sources
    before = fingerprints(e.root)
    original = sqlite3.connect
    connections, statements = [], []
    def tracked(database, *args, **kwargs):
        assert '?mode=ro' in str(database) and 'immutable' not in str(database)
        con = original(database, *args, **kwargs)
        # Before a subsequent part opens, every prior transaction must be closed.
        for prior in connections:
            with pytest.raises(sqlite3.ProgrammingError):
                prior.execute('SELECT 1')
        con.set_trace_callback(statements.append)
        connections.append(con)
        return con
    e.monkeypatch.setattr(sqlite3, 'connect', tracked)
    result = e.measure()['trimming']
    assert len(connections) == 4
    assert all(result[k]['status'] == 'ok' and not result[k]['main_file_only'] and result[k]['wal_bytes'] > 0
               for k in ('host_db', 'forget_check', 'managers', 'history'))
    # 'gone' and the archived 'new' Manager each keep one row per table; 'new' adds an 'é' (2 bytes) per text table.
    tables = len(e.a.FORGET_TABLES)
    assert result['forget_check']['tombstoned'] == 2 and result['forget_check']['residual_rows'] == 2 * tables
    assert result['managers']['conversations'] == 3 and result['managers']['db_bytes_total'] == 8 * text_tables(e.a)
    assert result['history']['conversations'] == 5 and result['history']['trimmed']['claude'] == 2
    assert result['host_db']['page_count'] == writers[0].execute('PRAGMA page_count').fetchone()[0]
    assert result['host_db']['page_count'] > e.main_host_pages
    assert sum(s == 'BEGIN' for s in statements) == 4
    assert not any(re.search(r'checkpoint|^VACUUM\b|^INSERT\b|^UPDATE\b|^DELETE\b|^CREATE\b', s, re.I) for s in statements)
    assert fingerprints(e.root) == before and not list(e.root.rglob('*-journal'))


def test_wal_open_failure_immutable_fallback_reports_main_file_only_and_wal_size(wal_sources):
    e, writers = wal_sources
    original = sqlite3.connect
    calls = []
    def fail_wal(database, *args, **kwargs):
        calls.append(str(database))
        if 'immutable=1' not in str(database):
            raise sqlite3.OperationalError('cannot open WAL index')
        return original(database, *args, **kwargs)
    e.monkeypatch.setattr(sqlite3, 'connect', fail_wal)
    value = e.measure()['trimming']
    assert len(calls) == 8
    for name in ('host_db', 'forget_check', 'managers', 'history'):
        assert value[name]['status'] == 'partial' and value[name]['main_file_only'] is True
        assert value[name]['wal_bytes'] > 0 and 'main-file-only' in value[name]['detail']
    assert value['forget_check']['tombstoned'] == 1 and value['managers']['conversations'] == 2
    assert value['history']['conversations'] == 4


def test_watch_independent_roots_directory_scalars_outputs_subset_and_no_follow(env):
    e, a = env, env.a
    env_root = e.home / '.claude/session-env'
    # A deeper directory is nonempty; symlink entries also make a child nonempty.
    (env_root / 'has-deep/empty').mkdir(parents=True)
    (env_root / 'has-link').mkdir()
    (env_root / 'has-link/link').symlink_to(e.root / 'does-not-exist')
    (env_root / 'linked-dir').symlink_to(env_root / 'empty', target_is_directory=True)
    outside = put(e.root / 'not-watched/source.output', b'do-not-follow')
    (a.CLAUDE_TASK_OUTPUT_ROOT / 'link.output').symlink_to(outside)
    (a.CLAUDE_TASK_OUTPUT_ROOT / 'linked-dir').symlink_to(outside.parent, target_is_directory=True)
    put(a.CLAUDE_TASK_OUTPUT_ROOT / 'caps.OUTPUT', b'excluded')
    put(a.CLAUDE_TASK_OUTPUT_ROOT / 'nested/next.output', b'12345')
    os.utime(a.CLAUDE_TASK_OUTPUT_ROOT / 'nested/next.output', (100, 100))
    os.utime(a.CLAUDE_TASK_OUTPUT_ROOT / 'nested/task.output', (200, 200))
    os.utime(a.CLAUDE_TASK_OUTPUT_ROOT / 'ancillary.json', (999, 999))
    # A large tool-result stays a subset; make it the largest projects component.
    put(e.tool, b'x' * 300000)
    result = e.measure()['watch']
    rows = {r['name']: r for r in result['entries']}
    row = rows['claude_session_env']
    assert row['directories'] == 4 and row['empty_directories'] == 1
    assert row['files'] == 1 and row['bytes'] == 3
    row = rows['claude_task_outputs']
    assert row['files'] == 2 and row['bytes'] == 9 and row['newest_mtime'] == 200
    assert rows['claude_tool_results']['bytes'] == 300000
    assert result['largest']['name'] == 'claude_projects'
    assert result['total_bytes'] == sum(r['bytes'] or 0 for r in result['entries'][:20])
    shutil.rmtree(e.runtime / 'cartographer_jobs/.generic-jobs')
    (e.runtime / 'cartographer_jobs/.invocations' / 'link').symlink_to(outside.parent, target_is_directory=True)
    value = e.measure()['watch']
    assert value['entries'][16]['bytes'] == len(b'invocation')
    assert value['entries'][17]['status'] == 'missing' and value['entries'][17]['bytes'] is None
    assert value['total_bytes'] is None and value['largest'] == {'name': None, 'bytes': None}
    assert value['observed_bytes'] == sum(r['bytes'] or 0 for r in value['entries'][:20])
    shutil.rmtree(env_root)
    assert e.measure()['watch']['entries'][18]['directories'] is None
    env_root.mkdir()
    empty = e.measure()['watch']['entries'][18]
    assert (empty['directories'], empty['empty_directories'], empty['files'], empty['newest_mtime']) == (0, 0, 0, None)


def test_usage_has_no_runtime_or_now_flags(env):
    for argv in ([], ['measure', '--runtime-dir', '/not-allowed'], ['measure', '--now', 'today'], ['trim']):
        with pytest.raises(SystemExit) as error:
            env.a.main(argv)
        assert error.value.code == 2


def test_runtime_uses_existing_candidate_parent_never_token_contents(env):
    import oc_view
    candidate = put(env.root / 'token-runtime/broker_token', b'must not be read')
    env.monkeypatch.setattr(oc_view, '_token_candidates', lambda: [str(env.root / 'absent-token'), str(candidate)])
    original = Path.open
    def never_token(path, *args, **kwargs):
        assert path != candidate
        return original(path, *args, **kwargs)
    env.monkeypatch.setattr(Path, 'open', never_token)
    with env.guard():
        assert env.original_runtime_path() == candidate.parent


def test_exclusive_temp_collision_never_removes_another_runs_file(env):
    e, a = env, env.a
    e.monkeypatch.setattr(a.secrets, 'token_hex', lambda n: 'ab12')
    temp = put(Path(e.settings.measure_dir) / '.measure-20261105T180000.000000Z.json.ab12.tmp', b'other active run')
    with e.guard(), pytest.raises(FileExistsError):
        a.write_result(e.measure(), e.settings)
    assert temp.read_bytes() == b'other active run'
    assert not list(Path(e.settings.measure_dir).glob('measure-*.json'))


def test_archive_admission_matches_daemon_stat_but_watch_never_follows_symlinks(env):
    e, a = env, env.a
    target = put(e.root / 'external-file', b'1234567')
    (e.archive / 'link.JSON').symlink_to(target)
    (e.archive / 'dangling.json').symlink_to(e.root / 'absent')
    (e.archive / 'directory.json').mkdir()
    put(e.archive / 'directory.json/inner.json', b'other')
    with e.guard():
        value = a.measure_archive(e.runtime)
    assert value['status'] == 'ok' and value['files'] == 3 and value['bytes'] == 12
    assert value['other_files'] == 4 and value['other_bytes'] == 17
    # A selector root must not be traversed if that root itself is a symlink.
    link = e.root / 'linked-scry'
    link.symlink_to(a.SCRY_DIR, target_is_directory=True)
    e.monkeypatch.setenv('OC_ARCHIVE_CUT_SCRY_DIR', str(link))
    assert e.measure()['watch']['entries'][4]['status'] == 'missing'
    original_projects = e.home / '.claude/projects'
    moved = e.home / '.claude/moved-projects'
    original_projects.rename(moved)
    original_projects.symlink_to(moved, target_is_directory=True)
    value = e.measure()['watch']['entries']
    assert value[9]['bytes'] is None and value[20]['bytes'] is None


def test_some_unreadable_logs_partial_and_evidenced_zero_not_guessed(env):
    e, a = env, env.a
    other = put(e.log.parent / 'workflowy-mcp-server-222.log', b'will be unreadable')
    original = Path.open
    def denied(path, *args, **kwargs):
        if path == other:
            raise PermissionError('222 log denied')
        return original(path, *args, **kwargs)
    e.monkeypatch.setattr(Path, 'open', denied)
    value = e.measure()['downloads']
    assert value['status'] == 'partial' and value['count'] == 2 and '222 log denied' in value['detail']
    other.unlink()
    put(e.log, log_line(NOW, 'unrelated daemon line', category='READ'))
    value = e.measure()['downloads']
    assert value['status'] == 'ok' and value['count'] == 0 and value['timed'] == 0
    assert value['evidence']['lines'] == 1 and value['evidence']['cache_sync_lines'] == 0
    e.monkeypatch.setattr(Path, 'open', original)
    put(other, b'an old file with a changed timestamp format\n')
    assert e.measure()['downloads']['status'] == 'unexpected_format'


def test_missing_runtime_and_containers_and_malformed_utf8_still_independent(env):
    e, a = env, env.a
    e.monkeypatch.setattr(a, 'runtime_path', lambda: None)
    import oc_history
    with e.guard():
        value = a.measure(e.settings, now=NOW)
    assert all(value[k]['status'] == 'missing' for k in ('cache', 'downloads', 'archive'))
    assert value['trimming']['host_db']['status'] == 'ok'
    e.monkeypatch.setattr(a, 'runtime_path', lambda: e.runtime)
    json_file(e.snapshot, {'snapshot_schema_version': 1, 'epoch_number': 7, 'nodes_export': {'nodes': [{'id': 'root', 'name': 'R'}]}})
    value = e.measure()['cache']
    assert value['status'] == 'partial' and 'Manager Sessions' in value['kinds_detail'] and 'SOURCE MAPS' in value['kinds_detail']
    assert value['kinds']['static']['nodes'] == 1
    put(e.snapshot, b'\xff')
    assert e.measure()['cache']['status'] == 'malformed'


def test_wal_mid_query_failure_is_unreadable_not_partial_or_immutable_retry(env):
    e, a = env, env.a
    original = sqlite3.connect
    calls = []
    class Proxy:
        def __init__(self, con):
            self.con = con
            self.row_factory = None
        def execute(self, sql, *args):
            if sql == 'SELECT sid, record FROM sessions':
                raise sqlite3.DatabaseError('mid-query synthetic failure')
            return self.con.execute(sql, *args)
        def close(self):
            self.con.close()
    def connect(database, *args, **kwargs):
        calls.append(str(database))
        con = original(database, *args, **kwargs)
        return Proxy(con) if str(e.host_db) in str(database) else con
    e.monkeypatch.setattr(sqlite3, 'connect', connect)
    value = e.measure()['trimming']
    assert len(calls) == 4 and not any('immutable' in p for p in calls)
    assert value['host_db']['status'] == value['history']['status'] == 'ok'
    for name in ('forget_check', 'managers'):
        assert value[name]['status'] == 'unreadable' and value[name]['wal_bytes'] is None
    assert value['forget_check']['tombstoned'] is None and value['managers']['conversations'] is None


def test_watch_permission_partial_and_disappearing_stat_targets_are_skipped(env):
    e, a = env, env.a
    bad = e.home / '.claude/session-env/nonempty/deep'
    original = os.scandir
    def denied(path):
        if Path(path) == bad:
            raise PermissionError('deep directory denied')
        return original(path)
    e.monkeypatch.setattr(os, 'scandir', denied)
    value = e.measure()['watch']['entries'][18]
    assert value['status'] == 'partial' and value['bytes'] == 0 and value['directories'] == 2
    e.monkeypatch.setattr(os, 'scandir', original)
    original_stat = Path.lstat
    vanished = e.root / 'task-output/nested/task.output'
    def disappear(path, *args, **kwargs):
        if path == vanished:
            raise FileNotFoundError(str(path))
        return original_stat(path, *args, **kwargs)
    e.monkeypatch.setattr(Path, 'lstat', disappear)
    row = e.measure()['watch']['entries'][19]
    assert row['status'] == 'ok' and row['bytes'] == row['files'] == 0 and row['newest_mtime'] is None


def test_reason_normalization_preserves_text_and_other_bucket_count(env):
    from collections import Counter
    a = env.a
    reason = 'a long reason ' + 'x' * 250
    assert a.reason_key(reason) == reason
    values = Counter({'other': 100, **{f'reason-{i}': 10 for i in range(12)}})
    capped = a.reason_counts(values)
    assert len(capped) == 8 and sum(capped.values()) == 220 and capped['other'] == 150


def test_publish_modes_ignore_restrictive_umask_and_tool_results_match_dirs_only(env):
    e, a = env, env.a
    fake = put(e.home / '.claude/projects/cwd/m2/tool-results', b'not a matched directory')
    value = e.measure()
    assert value['watch']['entries'][20]['bytes'] == len(b'tool-result')
    old = os.umask(0o777)
    try:
        with e.guard():
            path = a.write_result(value, e.settings)
    finally:
        os.umask(old)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize('fault', ['native_uuid', 'transcript', 'backend', 'raw_bytes'])
def test_needed_record_values_wrong_shape_are_not_invented_zeroes(env, fault):
    e = env
    if fault in ('native_uuid', 'transcript'):
        record = dict(e.records[0][1])
        if fault == 'native_uuid':
            record.pop('native_uuid')
        else:
            record['native_transcript_path_expected'] = 123
        with sqlite3.connect(e.host_db) as con:
            con.execute('UPDATE sessions SET record=? WHERE sid=?', (json.dumps(record), 'm1'))
        value = e.measure()['trimming']
        assert value['managers']['status'] == 'unexpected_format'
        assert value['managers']['total_bytes'] is None and value['managers']['conversations'] is None
        assert value['host_db']['status'] == value['forget_check']['status'] == value['history']['status'] == 'ok'
    else:
        with sqlite3.connect(e.history) as con:
            con.execute(f'UPDATE sessions SET {fault}=?', ('unknown' if fault == 'backend' else 'bad size',))
        value = e.measure()['trimming']
        assert value['history']['status'] == 'unexpected_format' and value['history']['conversations'] is None
        assert value['managers']['status'] == 'ok'


def test_uncovered_watch_and_largest_children_share_one_walk_and_costs_are_observed(env):
    e = env
    original = os.scandir
    scans = []
    def counted(path):
        scans.append(Path(path))
        return original(path)
    e.monkeypatch.setattr(os, 'scandir', counted)
    value = e.measure()
    assert scans.count(e.state / 'uncovered') == 1
    assert set(value['cost']['sections_seconds']) == {'cache', 'downloads', 'archive', 'watch', 'trimming'}
    assert all(v >= 0 for v in value['cost']['sections_seconds'].values())
    assert sum(value['cost']['sections_seconds'].values()) <= value['cost']['seconds']
    assert all('finished_at' in value['trimming'][key]['source'] for key in ('host_db', 'forget_check', 'managers', 'history'))


def test_long_output_path_uses_result_name_relative_to_recorded_measure_dir(env):
    value = env.measure()
    path = Path('/' + 'long-directory/' * 100 + 'measure-20261105T180000.000000Z.json')
    line = env.a.summary_line(value, path)
    assert line.endswith(' · ' + path.name) and len(line.encode('utf-8')) <= 600


def test_payload_physical_order_matches_without_rowid_tables_and_uses_no_temp_store(env):
    e, a = env, env.a
    # Equivalent owner-shaped payload tables, including the uncommon WITHOUT
    # ROWID spelling: no new schema constraint or extra read transaction.
    with sqlite3.connect(e.host_db) as con:
        con.execute('DROP TABLE receipts')
        con.execute('CREATE TABLE receipts(sid TEXT PRIMARY KEY, body TEXT) WITHOUT ROWID')
        con.executemany('INSERT INTO receipts VALUES (?,?)', [('m1', 'é'), ('m2', '🧪'), ('gone', 'z')])
    statements = []
    original = sqlite3.connect
    def traced(*args, **kwargs):
        con = original(*args, **kwargs)
        con.set_trace_callback(statements.append)
        return con
    e.monkeypatch.setattr(sqlite3, 'connect', traced)
    value = e.measure()['trimming']['managers']
    assert value['db_bytes_total'] == 6 * text_tables(a) and value['db_bytes']['receipts'] == {'rows': 2, 'bytes': 6}
    assert any('SELECT _rowid_' in sql for sql in statements)
    assert not any('temp_store' in sql.lower() or 'order by' in sql.lower() for sql in statements)


def test_watch_does_not_lstat_every_directory_when_scandir_knows_its_type(env):
    e, a = env, env.a
    import oc_history
    # Guarded DirEntry.stat is also routed through this hook, so regular files
    # are proven lstat'ed while already-typed nested directories are not.
    original = Path.lstat
    calls = []
    def tracked(path, *args, **kwargs):
        calls.append(path)
        return original(path, *args, **kwargs)
    e.monkeypatch.setattr(Path, 'lstat', tracked)
    value = e.measure()
    assert e.state / 'uncovered/data' in calls
    assert e.host.STATE_ROOT / 'm1/g000001' not in calls
    assert 'row_seconds' in value['watch']['source']
    assert value['watch']['entries'][0]['bytes'] == 6
