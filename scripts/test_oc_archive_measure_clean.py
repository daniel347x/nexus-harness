"""Clean Unit 7 (7a) synthetic contract tests for oc_archive; zero live-store touches."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import pytest

from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_archive as a
import oc_history_settings


UTC = timezone.utc
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def put(path: Path, value: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else value.encode('utf-8'))
    return path


def json_file(path: Path, value) -> Path:
    return put(path, json.dumps(value, ensure_ascii=False))


def make_settings(tmp_path: Path, home: Path) -> oc_history_settings.Settings:
    state = home / '.local/state/opencode-companion'
    cfg = tmp_path / 'settings.json'
    json_file(
        cfg,
        {
            'archive_path': str(state / 'history/archive.sqlite3'),
            'export_dir': str(tmp_path / 'exports'),
            'library_dir': str(tmp_path / 'library'),
            'lock_dir': str(tmp_path / 'locks'),
            'measure_dir': str(state / 'archive/measure'),
            'measure_keep': 3,
        },
    )
    return oc_history_settings.load(path=cfg)


def make_runtime_snapshot(tmp_path: Path, nodes: list[dict], *, epoch: int = 7) -> Path:
    runtime = tmp_path / 'runtime'
    account = runtime / 'cartographer_jobs/.coherence' / ('a' * 32)
    snapshot = runtime / 'nodes_export_cache/20261215_nodes_export_snapshot.json'
    json_file(
        snapshot,
        {
            'snapshot_schema_version': 1,
            'epoch_number': epoch,
            'snapshot_timestamp': '2026-12-15T11:59:00Z',
            'nodes_export': {'nodes': nodes},
        },
    )
    json_file(
        account / 'manifest.json',
        {
            'schema_version': 1,
            'base_snapshot_path': str(snapshot),
            'epoch_number': epoch,
            'updated_at': '2026-12-15T11:59:01Z',
        },
    )
    put(account / 'journal/00000000000000000001.json', b'journal-bytes')
    return runtime


def make_engine_store(path: Path, programs: list[tuple[str, str, str | None, str | None]]) -> Store:
    store = Store.open(path, create=True)
    state_schema.ensure(store)
    with store.write('state') as tx:
        for pid, kind, lifecycle, stance in programs:
            tx.execute(
                'INSERT INTO programs (id, kind, title, lifecycle, stance) VALUES (?, ?, ?, ?, ?)',
                (pid, kind, f'Title {pid}', lifecycle, stance),
            )
    return store


def make_archive_db(path: Path, sessions: list[tuple], *, include_turns: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute(
            'CREATE TABLE sessions (key TEXT PRIMARY KEY, backend TEXT NOT NULL, id TEXT NOT NULL,'
            ' raw_bytes INTEGER NOT NULL, pruned_at INTEGER)'
        )
        db.execute('CREATE TABLE bodies (key TEXT PRIMARY KEY, body BLOB NOT NULL)')
        db.execute('CREATE TABLE facts (key TEXT PRIMARY KEY, body BLOB NOT NULL)')
        db.execute('CREATE TABLE units (unit_key TEXT PRIMARY KEY)')
        if include_turns:
            db.execute('CREATE TABLE session_turns (key TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(key, seq))')
            db.execute("INSERT INTO session_turns VALUES ('claude:c1', 0)")
        db.executemany('INSERT INTO sessions VALUES (?, ?, ?, ?, ?)', sessions)
        db.execute("INSERT INTO bodies VALUES ('claude:c1', X'010203')")
        db.execute("INSERT INTO units VALUES ('u1')")


def make_host_db(path: Path, *, include_quota: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE restart_operations (id TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE restart_drained_streams (id TEXT PRIMARY KEY)')
        db.execute("INSERT INTO restart_operations VALUES ('op1')")
        if include_quota:
            db.execute('CREATE TABLE quota_frames (id TEXT PRIMARY KEY)')
            db.execute("INSERT INTO quota_frames VALUES ('q1')")


def test_per_table_retained_stores_breakdown_no_host_sessions_probe(tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    settings = make_settings(tmp_path, home)
    eng_path = tmp_path / 'store' / 'test-engine.sqlite3'
    eng_path.parent.mkdir(parents=True, exist_ok=True)
    store = make_engine_store(eng_path, [('[ap:PROG01]', 'full', 'open', None)])
    store.close()

    archive_path = Path(settings.archive_path)
    make_archive_db(
        archive_path,
        [
            ('claude:c1', 'claude', 'c1', 1200, None),
            ('claude:c2', 'claude', 'c2', 800, 1700000000000),
            ('opencode:o1', 'opencode', 'o1', 3500, 1700000000000),
            ('antigravity:a1', 'antigravity', 'a1', 5000, None),
        ],
        include_turns=True,
    )

    host_root = tmp_path / 'host-root'
    # Intentionally NO host.sqlite3 `sessions` table and NO `quota_frames` table
    make_host_db(host_root / 'host.sqlite3', include_quota=False)

    # Three native engine store directories (including Antigravity native store)
    put(home / '.claude/projects/repo/c1.jsonl', b'x' * 111)
    opencode_db = home / '.local/share/opencode/opencode.db'
    put(opencode_db, b'y' * 222)
    put(home / '.gemini/antigravity-cli/brain/conv1/data.bin', b'z' * 333)

    trim = a.measure_trimming(settings, host_root, engine_path=eng_path, opencode_db=opencode_db, home=home)
    assert trim['status'] == 'ok'
    assert set(trim) >= {'engine_db', 'archive_db', 'host_db', 'native_stores'}
    assert 'forget_check' not in trim and 'managers' not in trim

    # engine_db: kept core tables measured via dbstat + count(*); absent subsystem tables marked absent, never 0
    edb = trim['engine_db']
    assert edb['status'] == 'ok' and edb['file_bytes'] > 0 and edb['page_size'] > 0
    assert edb['tables']['programs']['rows'] == 1 and edb['tables']['programs']['bytes'] >= edb['page_size']
    assert edb['tables']['sessions']['rows'] == 0 and edb['tables']['sessions']['bytes'] >= edb['page_size']
    assert edb['tables']['messages']['rows'] == 0
    assert edb['tables']['alloc_queue'] == {'rows': None, 'bytes': None, 'status': 'absent'}
    assert 'prog_records' in edb['tables'] and 'prog_reports' in edb['tables']
    assert 'desk_deliveries' not in edb['tables']
    assert edb['other_btree_bytes'] >= 0

    # archive_db: all 3 engines + archival-legacy session_turns
    adb = trim['archive_db']
    assert adb['status'] == 'ok'
    assert adb['archival_legacy_tables'] == ['session_turns']
    assert adb['tables']['sessions']['rows'] == 4 and adb['tables']['sessions']['bytes'] > 0
    assert adb['tables']['session_turns']['rows'] == 1 and adb['tables']['session_turns']['bytes'] > 0
    assert adb['tables']['bodies']['rows'] == 1
    assert adb['tables']['facts']['rows'] == 0
    assert adb['tables']['units']['rows'] == 1
    assert adb['conversations'] == 4
    assert adb['by_backend'] == {
        'claude': {'conversations': 2, 'trimmed': 1, 'raw_bytes': 2000},
        'opencode': {'conversations': 1, 'trimmed': 1, 'raw_bytes': 3500},
        'antigravity': {'conversations': 1, 'trimmed': 0, 'raw_bytes': 5000},
    }

    # host_db: remaining Unit 3 tables only; absent quota_frames reported as None/absent, never 0
    hdb = trim['host_db']
    assert hdb['status'] == 'ok'
    assert hdb['tables']['restart_operations']['rows'] == 1 and hdb['tables']['restart_operations']['bytes'] > 0
    assert hdb['tables']['restart_drained_streams']['rows'] == 0
    assert hdb['tables']['quota_frames'] == {'rows': None, 'bytes': None, 'status': 'absent'}
    assert 'sessions' not in hdb['tables']

    # native_stores: Claude, OpenCode, and Antigravity
    ns = trim['native_stores']
    assert ns['status'] == 'ok'
    assert ns['stores']['claude']['bytes'] == 111
    assert ns['stores']['opencode']['bytes'] == 222
    assert ns['stores']['antigravity']['bytes'] == 333
    assert ns['total_bytes'] == 666

    # Reject unknown backend in archive_db (unexpected_format, never silently counted)
    bad_archive = tmp_path / 'bad-archive.sqlite3'
    make_archive_db(bad_archive, [('mystery:m1', 'mystery', 'm1', 10, None)])
    bad_cfg = tmp_path / 'bad-settings.json'
    json_file(bad_cfg, {'archive_path': str(bad_archive), 'measure_dir': str(tmp_path / 'm')})
    bad_trim = a.measure_trimming(
        oc_history_settings.load(path=bad_cfg), host_root, engine_path=eng_path, opencode_db=opencode_db, home=home
    )
    assert bad_trim['archive_db']['status'] == 'unexpected_format'
    assert bad_trim['archive_db']['conversations'] is None

    # WAL-aware RO open failure falls back explicitly to main_file_only=True with status='partial'
    wal_dir = tmp_path / 'ro-wal-dir'
    wal_dir.mkdir()
    wal_db = wal_dir / 'host.sqlite3'
    make_host_db(wal_db, include_quota=True)
    with sqlite3.connect(wal_db) as db:
        db.execute('PRAGMA journal_mode=WAL')
    # Remove -shm/-wal if present and lock directory read-only so WAL-aware RO open cannot create -shm
    for suffix in ('-shm', '-wal'):
        p = Path(str(wal_db) + suffix)
        if p.exists():
            p.unlink()
    wal_dir.chmod(0o555)
    try:
        ro_res = a.read_db_part(
            wal_db,
            lambda con: a._measure_sqlite_tables(con, wal_db, a.HOST_DECLARED_TABLES),
            dict(a._SQLITE_DEFAULTS),
        )
        assert ro_res['status'] == 'partial'
        assert ro_res['main_file_only'] is True
        assert 'main-file-only fallback' in ro_res['detail']
        assert ro_res['tables']['quota_frames']['rows'] == 1
    finally:
        wal_dir.chmod(0o755)

    # Unreadable / malformed DB never fabricates zeroes
    corrupt = put(tmp_path / 'corrupt.sqlite3', b'not a sqlite database at all')
    corrupt_res = a.read_db_part(
        corrupt,
        lambda con: a._measure_sqlite_tables(con, corrupt, a.HOST_DECLARED_TABLES),
        dict(a._SQLITE_DEFAULTS),
    )
    assert corrupt_res['status'] == 'malformed'
    assert corrupt_res['file_bytes'] is None and corrupt_res['tables'] is None

    missing_res = a.read_db_part(
        tmp_path / 'missing.sqlite3',
        lambda con: a._measure_sqlite_tables(con, tmp_path / 'missing.sqlite3', a.HOST_DECLARED_TABLES),
        dict(a._SQLITE_DEFAULTS),
    )
    assert missing_res['status'] == 'missing' and missing_res['file_bytes'] is None


def test_cleanup_results_count_only_no_mtime_sweep(tmp_path):
    folder = tmp_path / 'measure'
    folder.mkdir()
    published = [
        put(folder / f'measure-2026121{i}T000000.000000Z.json', '{}')
        for i in range(1, 6)
    ]
    current = published[-1]
    # Create an ancient .tmp file (older than 1 hour) and a fresh .tmp file — NEITHER may be swept by st_mtime
    ancient_tmp = put(folder / '.measure-20261211T000000.000000Z.json.deadbeef01234567.tmp', 'in-progress')
    old_time = time.time() - 7200
    os.utime(ancient_tmp, (old_time, old_time))
    unrelated = put(folder / 'notes.txt', 'keep me')

    a.cleanup_results(folder, current, keep=3)

    remaining_published = sorted(p.name for p in folder.glob('measure-*.json'))
    assert remaining_published == [p.name for p in published[2:]]
    assert ancient_tmp.exists(), 'cleanup_results must never sweep .tmp files by st_mtime'
    assert unrelated.exists()


def test_owner_paths_reads_surviving_owners_and_drops_retired_telemetry_cache(tmp_path, monkeypatch):
    from claude_headless import host

    home = tmp_path / 'home'
    state = home / '.local/state/opencode-companion'
    expected_host = tmp_path / 'host'
    expected_opencode_root = home / '.local/share/opencode'
    expected_db = expected_opencode_root / 'opencode.db'
    monkeypatch.setattr(host, 'STATE_ROOT', expected_host)
    monkeypatch.setattr(a.Path, 'home', classmethod(lambda cls: home))

    assert a.owner_paths(home=home) == (expected_host, expected_db)
    assert a.owner_paths() == (expected_host, expected_db)

    source_text = Path(a.__file__).read_text(encoding='utf-8')
    assert re.findall(r'oc_telemetry|CACHE_DIR|telemetry-cache|oc_search', source_text) == []
    assert source_text.count('.local/share/opencode') == 1
    assert source_text.count('opencode.db') == 1

    settings = make_settings(tmp_path, home)
    # Non-SQLite bytes prove watch and trimming only stat opencode.db and never open it as a DB.
    put(expected_db, b'not-a-sqlite-db-12345')
    put(expected_opencode_root / 'tool-output/out.txt', b't' * 13)
    put(state / 'telemetry-cache/pre-c7-leftover.json.gz', b'z' * 42)
    monkeypatch.setattr(a, 'SCRY_DIR', tmp_path / 'scry')
    monkeypatch.setattr(a, 'CLAUDE_TASK_OUTPUT_ROOT', tmp_path / 'tasks')

    watch = a.measure_watch(settings, None, (state / 'claude-headless', expected_db), home=home)
    by_name = {row['name']: row for row in watch['entries']}
    assert len(watch['entries']) == 23
    assert 'telemetry' not in by_name
    assert '23 fixed locations' in watch['method']['text']
    assert by_name['opencode_db']['owner'] == 'OpenCode native store'
    assert by_name['opencode_db']['bytes'] == 21
    assert by_name['opencode_tool_output']['bytes'] == 13
    assert by_name['companion_state_other']['bytes'] == 42

    trimming = a.measure_trimming(
        settings, expected_host, engine_path=tmp_path / 'no-eng.sqlite3', opencode_db=None, home=home
    )
    opencode_store = trimming['native_stores']['stores']['opencode']
    assert opencode_store['status'] == 'ok'
    assert opencode_store['path'] == str(expected_opencode_root)
    assert opencode_store['bytes'] == 21 + 13
    assert opencode_store['files'] == 2


def test_git_head_has_no_subprocess_timeout(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    settings = make_settings(tmp_path, home)
    seen_calls = []

    def fake_run(argv, **kwargs):
        seen_calls.append((tuple(argv), dict(kwargs)))
        return subprocess.CompletedProcess(argv, 0, 'abcdef1234567890\n', '')

    monkeypatch.setattr(a.subprocess, 'run', fake_run)
    monkeypatch.setattr(a, 'owner_paths', lambda *_a, **_kw: (tmp_path / 'h', tmp_path / 'oc/opencode.db'))
    monkeypatch.setattr(a, 'SCRY_DIR', tmp_path / 'scry')
    monkeypatch.setattr(a, 'CLAUDE_TASK_OUTPUT_ROOT', tmp_path / 'tasks')

    res = a.measure(settings, runtime_dir=tmp_path / 'no-runtime', now=NOW, engine_path=tmp_path / 'no-eng.sqlite3', home=home)
    assert len(seen_calls) == 1
    argv, kwargs = seen_calls[0]
    assert argv[-2:] == ('rev-parse', 'HEAD')
    assert 'timeout' not in kwargs
    assert res['code']['companion_commit'] == 'abcdef1234567890'

    # Failure records code unreadable loudly in problems
    def fail_run(argv, **kwargs):
        assert 'timeout' not in kwargs
        raise subprocess.CalledProcessError(128, argv, stderr='not a git repo')

    monkeypatch.setattr(a.subprocess, 'run', fail_run)
    res_fail = a.measure(settings, runtime_dir=tmp_path / 'no-runtime', now=NOW, engine_path=tmp_path / 'no-eng.sqlite3', home=home)
    assert res_fail['code']['companion_commit'] is None
    assert any(p['section'] == 'code' and p['status'] == 'unreadable' for p in res_fail['problems'])


def test_measure_cache_identifies_programs_from_room_programs_no_prog_root_tag_and_reports_room_failure(tmp_path):
    nodes = [
        {'id': '00000001-root', 'name': 'Root', 'parent_id': None},
        {'id': a.MANAGER_SESSIONS_DOCK, 'name': 'Manager Sessions', 'parent_id': '00000001-root'},
        {'id': '00000002-session', 'name': '[ap:MS1000] Manager-Session-001 #wfy-ns--local', 'parent_id': a.MANAGER_SESSIONS_DOCK},
        # Real programs known to Room (open, halted, sealed) WITHOUT any #prog-root tag!
        {'id': '00000003-prog-open', 'name': '[ap:PRG001] Open Program', 'parent_id': '00000002-session'},
        {'id': '00000004-open-child', 'name': 'Open Child Note', 'parent_id': '00000003-prog-open'},
        {'id': '00000005-prog-halted', 'name': '🧭 [ap:PRG002] Halted Program', 'parent_id': '00000002-session'},
        {'id': '00000006-prog-sealed', 'name': '[ap:PRG003] Sealed Program', 'parent_id': '00000002-session'},
        # Tagged with #prog-root in Workflowy, NOT in Room.programs -> MUST NOT be counted as a program!
        {'id': '00000007-fake-tag', 'name': '[ap:FAKE01] Fake #prog-root', 'parent_id': '00000002-session'},
        {'id': a.SOURCE_MAPS_ROOT, 'name': 'SOURCE MAPS', 'parent_id': '00000001-root'},
        {'id': '00000008-mapped', 'name': 'Mapped File', 'parent_id': a.SOURCE_MAPS_ROOT},
        {'id': '00000009-static', 'name': 'Static Node #prog-root', 'parent_id': '00000001-root'},
    ]
    runtime = make_runtime_snapshot(tmp_path, nodes)

    eng_path = tmp_path / 'room-programs-test.sqlite3'
    store = make_engine_store(
        eng_path,
        [
            ('[ap:PRG001]', 'full', 'open', None),
            ('[ap:PRG002]', 'full', 'open', 'halted'),
            ('[ap:PRG003]', 'quick', 'sealed', 'done'),
            ('[ap:ARCH04]', 'quick', 'sealed', 'done'),  # already archived, absent from live snapshot
        ],
    )
    try:
        real_room = Room.over(store)
        page_calls = []

        class PagedRoom:
            def programs(self, *, include_sealed=False, live=True, cursor=None):
                assert include_sealed is True and live is False
                page_calls.append(cursor)
                return real_room.programs(include_sealed=include_sealed, live=live, limit=2, cursor=cursor)

        cache = a.measure_cache(runtime, include_nodes=True, room=PagedRoom())
        assert len(page_calls) >= 2  # 4 programs paged 2+2
        assert cache['status'] == 'ok'
        assert cache['kinds']['programs']['roots'] == 3
        # PRG001 + open-child + PRG002 + PRG003 = 4 nodes (NOT FAKE01 or Static Node!)
        assert cache['kinds']['programs']['nodes'] == 4
        assert {p['ap_id'] for p in cache['largest']['programs']} == {'PRG001', 'PRG002', 'PRG003'}
        assert 'FAKE01' not in {p['ap_id'] for p in cache['largest']['programs']}
        # FAKE01 stays under manager_sessions (Manager Sessions + MS1000 + FAKE01 = 3)
        assert cache['kinds']['manager_sessions']['nodes'] == 3
        assert [m['ap_id'] for m in cache['largest']['manager_sessions']] == ['MS1000']
        # Maps: SOURCE_MAPS_ROOT + Mapped File = 2; Static: Root + Static Node = 2
        assert cache['kinds']['maps']['nodes'] == 2
        assert cache['kinds']['static']['nodes'] == 2
        assert len(cache['node_records']) == len(nodes)
    finally:
        store.close()

    # Room failure: status='partial', kinds['programs']/manager_sessions/static unknown (None),
    # kinds_detail names Room error, zero #prog-root fallback, include_nodes=True STILL returns node_records!
    class FailingRoom:
        def programs(self, *, include_sealed=False, live=True, cursor=None):
            return {'ok': False, 'code': 'store_error', 'message': 'synthetic room unavailable'}

    failed = a.measure_cache(runtime, include_nodes=True, room=FailingRoom())
    assert failed['status'] == 'partial'
    assert 'synthetic room unavailable' in (failed['detail'] or '')
    assert 'synthetic room unavailable' in (failed['kinds_detail'] or '')
    assert failed['kinds']['programs'] == {'nodes': None, 'record_bytes': None, 'roots': None}
    assert failed['kinds']['manager_sessions'] == {'nodes': None, 'record_bytes': None}
    assert failed['kinds']['static'] == {'nodes': None, 'record_bytes': None}
    assert failed['kinds']['maps']['nodes'] == 2
    assert failed['largest']['programs'] == []
    assert failed['largest']['manager_sessions'] == []
    assert len(failed['largest']['top_level']) > 0
    assert failed['nodes'] == len(nodes)
    assert failed['epoch_number'] == 7
    assert 'node_records' in failed and len(failed['node_records']) == len(nodes)


def test_measure_watch_observes_archive_paths_without_double_count_or_scry_env(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    state = home / '.local/state/opencode-companion'
    settings = make_settings(tmp_path, home)

    # Populate all four Unit 7 archive paths plus an uncovered file inside companion state
    put(state / 'archive/daily/2026-12-14.json', b'a' * 100)
    put(state / 'archive/carry/2026-12-14.json', b'b' * 200)
    put(state / 'archive/cuts.jsonl', b'c' * 300)
    put(state / 'archive/measure/measure-20261214T000000.000000Z.json', b'd' * 400)
    put(state / 'archive/extra-other.txt', b'e' * 50)

    # Set ambient OC_ARCHIVE_CUT_SCRY_DIR to prove it is ignored
    real_scry = tmp_path / 'scry-real'
    env_scry = tmp_path / 'scry-env-ignored'
    put(real_scry / 'oc-archive-cut-1/file.json', b'r' * 77)
    put(env_scry / 'oc-archive-cut-2/file.json', b'x' * 999)
    monkeypatch.setattr(a, 'SCRY_DIR', real_scry)
    monkeypatch.setenv('OC_ARCHIVE_CUT_SCRY_DIR', str(env_scry))
    monkeypatch.setattr(a, 'CLAUDE_TASK_OUTPUT_ROOT', tmp_path / 'tasks')

    owners = (state / 'claude-headless', home / '.local/share/opencode/opencode.db')
    watch = a.measure_watch(settings, None, owners, home=home)
    by_name = {row['name']: row for row in watch['entries']}
    assert 'telemetry' not in by_name
    assert len(watch['entries']) == 23
    assert by_name['archive_daily']['bytes'] == 100
    assert by_name['archive_carry']['bytes'] == 200
    assert by_name['archive_cuts_ledger']['bytes'] == 300
    assert by_name['measure_results']['bytes'] == 400
    # companion_state_other counts ONLY the uncovered 50-byte file, never double-counting archive/*
    assert by_name['companion_state_other']['bytes'] == 50
    assert by_name['cut_scry']['bytes'] == 77


def test_write_result_atomic_publish_and_main_measure_end_to_end(tmp_path, monkeypatch, capsys):
    home = tmp_path / 'home'
    state = home / '.local/state/opencode-companion'
    settings = make_settings(tmp_path, home)
    eng_path = tmp_path / 'e2e-engine.sqlite3'
    store = make_engine_store(eng_path, [('[ap:PRG100]', 'full', 'open', None)])
    store.close()
    make_archive_db(Path(settings.archive_path), [('claude:c1', 'claude', 'c1', 100, None)])
    make_host_db(state / 'claude-headless/host.sqlite3', include_quota=True)
    runtime = make_runtime_snapshot(
        tmp_path,
        [
            {'id': '00000001-root', 'name': 'Root', 'parent_id': None},
            {'id': a.MANAGER_SESSIONS_DOCK, 'name': 'Manager Sessions', 'parent_id': '00000001-root'},
            {'id': '00000002-prog', 'name': '[ap:PRG100] Prog', 'parent_id': a.MANAGER_SESSIONS_DOCK},
            {'id': a.SOURCE_MAPS_ROOT, 'name': 'Maps', 'parent_id': '00000001-root'},
        ],
    )

    monkeypatch.setattr(a.oc_history_settings, 'load', lambda: settings)
    monkeypatch.setattr(a, 'runtime_path', lambda: runtime)
    monkeypatch.setattr(a, 'owner_paths', lambda *_a, **_kw: (state / 'claude-headless', home / '.local/share/opencode/opencode.db'))
    monkeypatch.setattr(a, 'default_engine_path', lambda: eng_path)
    monkeypatch.setattr(a, 'SCRY_DIR', tmp_path / 'scry')
    monkeypatch.setattr(a, 'CLAUDE_TASK_OUTPUT_ROOT', tmp_path / 'tasks')
    real_room_open = Room.open
    monkeypatch.setattr(a.Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(a.Room, 'open', classmethod(lambda cls, path=None: real_room_open(eng_path)))

    assert a.main(['measure']) == 0
    out = capsys.readouterr().out
    assert out.startswith('📏 cache ')
    published = list(Path(settings.measure_dir).glob('measure-*.json'))
    assert len(published) == 1
    raw = published[0].read_bytes()
    assert len(raw) <= 65536
    payload = json.loads(raw.decode('utf-8'))
    assert payload['schema'] == a.RESULT_SCHEMA
    assert payload['cache']['status'] == 'ok'
    assert payload['cache']['kinds']['programs']['roots'] == 1
    assert payload['trimming']['engine_db']['tables']['programs']['rows'] == 1
    assert payload['trimming']['archive_db']['conversations'] == 1
    # No lingering .tmp files
    assert not list(Path(settings.measure_dir).glob('*.tmp'))

    # allow_abbrev=False rejects abbreviated subcommand or flags
    with pytest.raises(SystemExit) as exc:
        a.main(['meas'])
    assert exc.value.code == 2
